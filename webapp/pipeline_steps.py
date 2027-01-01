#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""流水线 Step 实现（P5 从 server.py::run_pipeline 抽出）。

16 个 Step = 11 个 stage_plan 门控阶段 + 5 个无条件步骤。
每个 ``_step_*(ctx)`` 的函数体与 P5 前对应源码区间**逐字一致**，
只在首尾加了「从 PipelineContext 解包共享状态 / 回写共享状态」两行。

依赖方向：infra + creative/board → 本模块 → server。不 import server，
因此每个 Step 都能脱离 HTTP、脱离 Runner 单独调用与单测。
"""
import sys
from pathlib import Path

_WEBAPP_DIR = Path(__file__).parent.resolve()
if str(_WEBAPP_DIR) not in sys.path:
    sys.path.insert(0, str(_WEBAPP_DIR))
from app_state import SCRIPTS_DIR
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from app_state import (
    CAST_INTAKES_DIR, PROJECT_ROOT, SCRIPTS_DIR, SKILLS_DIR,
)
from text_utils import _normalize_outline, _strip_cjk_from_en
from llm import _diagnose_img_failure, _vision_chat_base, _vision_spec, _vision_specs
from job_runtime import (
    _PipelineCancelled, _check_cancelled, _current_job_id, run_checked,
    safe_name as _safe_name,
)
from creative import (
    _episode_seconds, _extend_script_agnes, _fix_script_gates, _generate_outline_agnes, _generate_script_agnes, _outline_gen_shape_error, _parse_dialogue_short, _parse_overrun, _parse_shortfall, _redensify_script_agnes, _script_validate, _slim_script_agnes, _trim_script_agnes)
from creative_flow import _apply_brief_top_to_outline  # noqa: E402
from creative_cast import _ensure_en_text, _fill_cast_persona, _gen_intake_agnes, _gen_mob_members, _normalize_intake, _repair_intake_costume  # noqa: E402
from creative_art import _fill_art_scenes  # noqa: E402
from grade_concat import concatenate_episode_videos
from story_bible import build_bible
from board import (
    _generate_keyframes, _generate_storyboard_agnes, _render_run_reports, _staging_has_manual_placements)
from board_video import generate_videos_for_board  # noqa: E402
from cast_anchor import looks_group as _looks_group_char, resolve_and_remember as _resolve_cast_spec
# P68：同因熔断（纯标准库，无 IO）
from lanes.circuit import CircuitBreaker, SingleBreakerView, register_scope
from anchor_spec import repair_anchor as _repair_cast_anchor

from provider_gen import comfy_local_ready
from pipeline import Step
from qc_loop import (
    build_qc_manifest, parse_qc_results, plan_regen, write_recheck_manifest,
    merge_results, gate_decision, scan_argv, regen_argv,
)
from qc_layers import score_file as _score_layers, layer_decision as _layer_decision


def _write_tv_meta_to_cast(cast_dir, cast_file, cast_data):
    """把十视图产物状态回写进 cast.json（每个角色加 tenView / tenViewDirect 两个键）。

    背景（历史遗留缺陷）：⑥ 生成的 ten-view.v1.png 与 ten-view-direct.json 落在
    run/cast/<角色>/default/，但 cast.json 里从没有任何字段记录它们的状态 →
    下游质检/报告/续跑断点只能靠"猜文件在不在"，且补跑成功后没有任何持久化痕迹。

    口径：
    - tenView.ok 以 ten-view.v1.png 实际存在为准（权威产物，不看日志、不看 direct 记录）；
    - tenViewDirect.ok 以 ten-view-direct.json 的 records 中任一子模式 ok=True 为准
      （该文件可能来自更早的失败尝试——例如 composite 补跑成功但 direct 记录仍是 429——
       故只作过程记录，不覆盖 tenView 的权威结论）。

    幂等：重复调用结果一致；只新增这两个键，不动其它字段；写盘失败不影响主流程。
    """
    try:
        cast_dir = Path(cast_dir)
        chars = (cast_data or {}).get("characters") or []
        if not chars:
            return False
        for ch in chars:
            name = ch.get("name") or ch.get("id") or ""
            if not name:
                continue
            d = cast_dir / _safe_name(name) / "default"
            tv = d / "ten-view.v1.png"
            ok = tv.exists()
            ch["tenView"] = {
                "version": "v1" if ok else None,
                "ok": bool(ok),
                "file": "cast/%s/default/%s" % (_safe_name(name), tv.name),
                "bytes": (tv.stat().st_size if ok else 0),
            }
            dj = d / "ten-view-direct.json"
            direct = {"ok": False, "submodes": []}
            if dj.exists():
                try:
                    j = json.loads(dj.read_text(encoding="utf-8"))
                except Exception:
                    j = {}
                if isinstance(j, dict):
                    subs = []
                    for r in (j.get("records") or []):
                        if not isinstance(r, dict):
                            continue
                        subs.append({
                            "mode": r.get("mode"),
                            "ok": bool(r.get("ok")),
                            "via": r.get("via"),
                            "width": r.get("width"),
                            "height": r.get("height"),
                            "attempt": r.get("attempt"),
                            "problems": [str(x)[:120] for x in (r.get("problems") or [])][:3],
                        })
                    direct = {
                        "generator": j.get("generator"),
                        "finalMode": j.get("final_mode"),
                        "priority": j.get("priority"),
                        "ok": any(s["ok"] for s in subs),
                        "submodes": subs,
                    }
            ch["tenViewDirect"] = direct
        cast_file = Path(cast_file)
        cast_file.parent.mkdir(parents=True, exist_ok=True)
        cast_file.write_text(json.dumps(cast_data, ensure_ascii=False, indent=1), encoding="utf-8")
        return True
    except Exception as e:
        sys.stderr.write("[cast-meta] 十视图状态回写失败（不影响主流程）：%s\n" % e)
        return False


def _repair_art_gates(ctx, tag, refill=False):
    """美术质量门「确定性修补 → 复检 → 不过就阻断」。

    checkup 只诊断、render 只展示：以前报告挂 4 项，点多少次「重跑本步」还是同样 4 项。
    根因是 ③ seed 每次从大纲重建 art.json、LLM 填充只补 image.prompt，从不补 sheet /
    中文残留 / 尺度短语 / 禁人词；④b 又把 sheet 覆写成图片路径。所以重跑 = 同样的坏输入。

    本钩子在 **④b 出图之前**跑：图才会按修好的提示词生成，而不是事后把报告刷绿。
    ⑤剧本的 _fix_script_gates 会往 art.json 补登空道具 / 中文光照状态，故在那里再跑一次
    （refill=True 先让 LLM 只补这些空提示词）。复检仍有未过项直接抛错 → 任务判 error，
    绝不带着废资产进下一步。步进「重跑本步」与「一键成片」共用这一条路径。
    """
    art_file = Path(ctx.art_file)
    if not art_file.exists():
        return
    if refill:
        try:
            _fill_art_scenes(art_file, ctx.outline_file, getattr(ctx, "bible", {}), ctx.cfg,
                             ctx.llm_spec, ctx.steps, ctx.notify,
                             should_stop=ctx.is_cancelled)
        except _PipelineCancelled:
            raise
        except Exception as e:
            ctx.steps.append({"name": tag + "(补登道具提示词)", "status": "warn",
                              "stderr": str(e)[:200]})
            ctx.notify()
    cast_file = ctx.output_path / "characters" / "cast.json"
    cmd = [ctx.NODE, str(SKILLS_DIR / "novel-art" / "scripts" / "novel-art.mjs"),
           "fix-gates", str(art_file)]
    if cast_file.exists():
        cmd += ["--cast", str(cast_file)]
    ctx.run(tag, cmd, strict=False, timeout=120)
    st = ctx.steps[-1]
    if st.get("status") == "cancelled":
        raise _PipelineCancelled("用户取消（美术质量门修补）")
    if st.get("status") != "ok":
        detail = ((st.get("stdout") or "") + "\n" + (st.get("stderr") or "")).strip()
        raise RuntimeError(
            "美术质量门修补后仍有未过项，已阻断下游（不会拿这些提示词出图、也不会进下一步）：\n"
            + detail[:1500])


def _S1_outline(ctx):
    NODE = ctx.NODE
    _notify = ctx.notify
    cfg = ctx.cfg
    episodes_n = ctx.episodes_n
    errors = ctx.errors
    has_agnes = ctx.has_agnes
    llm_spec = ctx.llm_spec
    novel_file = ctx.novel_file
    novel_text = ctx.novel_text
    outline_data = ctx.outline_data
    outline_file = ctx.outline_file
    output_path = ctx.output_path
    run = ctx.run
    steps = ctx.steps
    warnings = ctx.warnings
    # ① outline：必须由调用方提供（AI 技能产出 / 前端上传）
    outline_file = output_path / "outline" / "outline.json"
    _mjs = SKILLS_DIR / "novel-outline" / "scripts" / "novel-outline.mjs"
    # 「按新参数重生成大纲」由前端显式请求。阶段运行不传小说正文，原文从
    # input.txt 恢复；旧大纲先备份，生成失败就原样恢复，不把任务判死。
    _regen = bool(cfg.get("_regen_outline")) and not outline_data and outline_file.exists()
    if outline_data:
        try:
            parsed = json.loads(outline_data) if isinstance(outline_data, str) else outline_data
            # 单集时长以新建任务页填的秒数为唯一口径，写回大纲 params。
            # 否则 ④seed（读 minutesPerEpisode×60）、④LLM（读 secondsPerEpisode）、
            # ⑥站位 / ⑦分镜（读 targetSeconds）会各算各的，秒数对不上。
            if isinstance(parsed, dict):
                _ep_sec = _episode_seconds(cfg, parsed)
                _p = parsed.get("params")
                if not isinstance(_p, dict):
                    _p = {}
                    parsed["params"] = _p
                _p["secondsPerEpisode"] = _ep_sec
                _p["minutesPerEpisode"] = round(_ep_sec / 60, 6)
            outline_file.write_text(json.dumps(parsed, ensure_ascii=False, indent=2), encoding="utf-8")
            steps.append({"name": "①大纲(上传)", "status": "running"})
            _notify()
            steps[-1]["status"] = "ok"
            _notify()
            ep = (parsed.get("params") or {}).get("episodes")
            if isinstance(ep, int) and ep > 0:
                episodes_n = ep
        except Exception as e:
            steps.append({"name": "①大纲", "status": "fail", "stderr": str(e)[:300]})
            _notify()
            errors.append("①大纲: outline.json 解析失败 - " + str(e)[:300])
            return {"steps": steps, "errors": errors, "warnings": warnings,
                    "output_dir": str(output_path)}
    elif _regen:
        _bak = output_path / "outline" / ("outline.prev-%s.json" % time.strftime("%Y%m%d-%H%M%S"))
        try:
            _old_raw = outline_file.read_text(encoding="utf-8")
            _bak.write_text(_old_raw, encoding="utf-8")
        except Exception:
            _old_raw = ""
            _bak = None
        _src = novel_text or (novel_file.read_text(encoding="utf-8") if novel_file.exists() else "")
        _ok, _why = False, ""
        if has_agnes and _src.strip():
            try:
                _ok, _err = _generate_outline_agnes(_src, cfg, outline_file, llm_spec)
                _why = _err or ""
            except Exception as e:
                _why = str(e)
        else:
            _why = "目录里没有小说原文或未配置对话模型"
        if not _ok and _old_raw:
            try:
                outline_file.write_text(_old_raw, encoding="utf-8")
            except Exception:
                pass
        steps.append({
            "name": "①大纲(按新参数重生成)",
            "status": "ok" if _ok else "warn",
            "stdout": (f"单集 {_episode_seconds(cfg)}s × {cfg.get('default_episodes') or '?'} 集；旧稿 {_bak.name}"
                       if _ok and _bak else ""),
            "stderr": ("" if _ok else f"重生成未成功，已沿用原大纲：{_why[:200]}"),
        })
        _notify()
        if not _ok:
            warnings.append("①大纲: 按新参数重生成未成功，已沿用原大纲（见步骤输出）")
        try:
            ep = (json.loads(outline_file.read_text(encoding="utf-8")).get("params") or {}).get("episodes")
            if isinstance(ep, int) and ep > 0:
                episodes_n = ep
        except Exception:
            pass
    elif outline_file.exists():
        # 沿用剧情，但把当前任务的单集时长写回 params：④seed / ④LLM / ⑥站位 /
        # ⑦分镜 各自读 secondsPerEpisode 或 minutesPerEpisode，不回写就继续按旧秒数算。
        # ★ 先过形态门：此前形态门只挂在 AGNES 生成路径，「沿用」会把骨架态残稿
        #（有 characters/scenes、没有 episodes）原样带下去 → ①校验连挂 5 项、
        # ⑧报告崩在 episodes.map。期望集数取大纲自身 params.episodes，只查结构
        # 完整性，不误伤「用户改了表单集数但仍想沿用剧情」的场景。
        _changed = None
        _shape_why = None
        _ol = None
        try:
            _parsed = json.loads(outline_file.read_text(encoding="utf-8"))
            if isinstance(_parsed, dict):
                _ol = _parsed
            else:
                _shape_why = "顶层不是对象"
        except Exception as e:
            _shape_why = "outline.json 无法解析：" + str(e)[:120]
        if _shape_why is None:
            _p0 = _ol.get("params")
            _want = _p0.get("episodes") if isinstance(_p0, dict) else None
            if not isinstance(_want, int) or _want <= 0:
                _shape_why = "params.episodes 缺失或非法"
            else:
                _shape_why = _outline_gen_shape_error(_ol, _want)
        if _shape_why:
            steps.append({
                "name": "①大纲(沿用)",
                "status": "fail",
                "stderr": (f"大纲形态不合格，无法沿用：{_shape_why}。"
                           "请点「按新参数重生成大纲」重新生成（旧稿会先备份，不会被覆盖）。"),
            })
            _notify()
            errors.append("①大纲: 沿用的大纲形态不合格 - " + _shape_why)
            return {"steps": steps, "errors": errors, "warnings": warnings,
                    "output_dir": str(output_path)}
        try:
            _p = _ol.get("params")
            if not isinstance(_p, dict):
                _p = {}
                _ol["params"] = _p
            _new_sec = _episode_seconds(cfg, _ol)
            _old_sec = _p.get("secondsPerEpisode")
            if _new_sec != _old_sec:
                _p["secondsPerEpisode"] = _new_sec
                _p["minutesPerEpisode"] = round(_new_sec / 60, 6)
                outline_file.write_text(json.dumps(_ol, ensure_ascii=False, indent=2), encoding="utf-8")
                _changed = (_old_sec, _new_sec)
            ep = _p.get("episodes")
            if isinstance(ep, int) and ep > 0:
                episodes_n = ep
        except Exception:
            pass
        steps.append({
            "name": ("①大纲(沿用)" if not _changed
                     else "①大纲(沿用·单集时长 %s→%ss 已同步)" % (_changed[0], _changed[1])),
            "status": "ok",
            "stdout": (f"已写回 outline.params，下游剧本/分镜按 {_changed[1]}s 计算" if _changed else ""),
        })
        _notify()
    else:
        if novel_text.strip():
            run("①切分章节", [NODE, str(SKILLS_DIR / "novel-outline" / "scripts" / "novel-outline.mjs"), "chunk", str(novel_file), str(output_path / "volumes")], strict=False)
            # 尝试用 agnes API 生成大纲
            if has_agnes:
                outline_gen, outline_err = _generate_outline_agnes(novel_text, cfg, outline_file, llm_spec)
                if outline_gen:
                    steps.append({"name": "①大纲(AGNES生成)", "status": "ok"})
                    _notify()
                else:
                    errors.append(f"①大纲: AGNES 生成大纲失败 — {outline_err or '未知错误'}")
            else:
                errors.append("①大纲: 未提供 outline.json，且未配置 AGNES API Key，无法自动生成。"
                              "请先在「上传 outline.json」处上传由 AI 生成的大纲，或在配置页配置 AGNES Key。")
        else:
            errors.append("①大纲: 未提供小说原文或 outline.json，无法开始")
        if errors:
            return {"steps": steps, "errors": errors, "warnings": warnings,
                    "output_dir": str(output_path)}

    # ── 用户任务设定顶层覆盖（书名/题材）：必须早于 ①b 世界观锚，
    #    让 build_bible 拿到用户写死的题材（如「都市现实悬疑」而非 LLM 猜的「都市悬疑」），
    #    题材锁/服制约束方向才正确。②b 里还有一次幂等覆盖，兜住单跑 ② 的场景。
    if outline_file.exists() and (ctx.novel_text or '').strip():
        try:
            _top_note = _apply_brief_top_to_outline(outline_file, ctx.novel_text)
            if _top_note:
                steps.append({"name": "①采用用户设定(书名/题材)", "status": "ok",
                              "stdout": _top_note})
                _notify()
        except Exception as _te:
            steps.append({"name": "①采用用户设定(书名/题材)", "status": "warn",
                          "stderr": str(_te)[:160]})
            _notify()

    # ── 统一收尾：三条分支都做「自动补登生成难点 → 修两门标注 → 体检」。
    #    关键词规则由 novel-outline.mjs 的 RISK_PATTERNS 单一维护，Python 不复刻；
    #    fix-gates 幂等纠正「一次性场景误标 primary / 多人群集漏写 crowdPlan」（确定性标注错误，
    #    不放宽阈值、不造变体、不碰剧情），避免带病一路跑到分镜才在报告里看到红叉；
    #    checkup 有未过项时 run(strict=False) 记 warn，任务详情的告警里能看见。
    if outline_file.exists():
        run("①生成难点预警", [NODE, str(_mjs), "fix-warnings", str(outline_file)], strict=False)
        run("①大纲标注修复", [NODE, str(_mjs), "fix-gates", str(outline_file)], strict=False)
        run("①大纲校验", [NODE, str(_mjs), "checkup", str(outline_file)], strict=False)
        # 反派四层（L1 小 / L2 中 / L3 大 / L4 隐藏）：结构问题在这里就暴露，
        # 不要等到 ② 写完剧本才发现全剧没有一次「主角真的吃亏」。
        # 旧大纲没有 【L1】~【L4】 标注时脚本只出一条 info，不会刷告警。
        _cv = SCRIPTS_DIR / "check_villains.py"
        if _cv.exists():
            run("①反派四层校验", [sys.executable, str(_cv), "--run", str(outline_file.parent.parent)],
                strict=False, timeout=60)

    ctx.episodes_n = episodes_n
    ctx.outline_file = outline_file


def _S2_bible(ctx):
    _notify = ctx.notify
    cfg = ctx.cfg
    look = ctx.look
    outline_file = ctx.outline_file
    steps = ctx.steps
    # ①b 世界观设定锚（story bible）：从大纲 params.genre + 当前 look 推导一次，
    # 之后 ②角色档案 / ③圣经卡 / ⑦分镜 全部注入同一份，避免各环节各写一套约束。
    try:
        _ol_bible = json.loads(outline_file.read_text(encoding="utf-8"))
    except Exception:
        _ol_bible = {}
    _genre_bible = ((_ol_bible.get("params") or {}).get("genre")
                    or cfg.get("genre") or "仙侠古风")
    bible = build_bible(genre=_genre_bible, look=cfg.get("look") or look)
    steps.append({"name": f"①设定锚({bible['genre']}→{bible['profile']})", "status": "ok",
                  "stdout": f"服制规范 {len(bible['costume_rules'])} 条 / 禁项 {len(bible['forbidden'])} 条"})
    _notify()

    ctx.bible = bible


def _S3_parity(ctx):
    _notify = ctx.notify
    steps = ctx.steps
    warnings = ctx.warnings
    # ⓪ 三端编排一致性自检：.ps1 / .sh / webapp 的参数与步骤是否漂移。
    # 之所以放在最前面，是因为历史事故几乎都是「改了一处忘另两处」：
    # .sh 没有 --resolution 静默丢参数、.sh 没有 ⑪ 合集永不生成、新开关只在 webapp 生效。
    # 静态比对成本 0.2 秒，比事后从成片倒推便宜得多。
    try:
        _cp = run_checked(_current_job_id(),
                          [sys.executable, str(SCRIPTS_DIR / "check_parity.py"), "--json"],
                          timeout=60, cwd=str(PROJECT_ROOT))
        _cprep = json.loads(_cp.stdout or "{}")
        _cpi = _cprep.get("issues") or []
        if _cpi:
            _msg = "；".join(i.get("msg", "") for i in _cpi[:6])
            steps.append({"name": "⓪编排自检", "status": "warn",
                          "stderr": f"三端漂移 {len(_cpi)} 处：{_msg}"})
            warnings.append(f"⓪编排自检: 三端漂移 {len(_cpi)} 处（{_msg}）")
        else:
            steps.append({"name": "⓪编排自检", "status": "ok",
                          "stdout": "三端参数无漂移，①~⑪ 步骤齐全"})
    except Exception as e:
        steps.append({"name": "⓪编排自检", "status": "warn",
                      "stderr": f"自检未执行（{str(e)[:120]}）"})
    _notify()


def _S4_normalize(ctx):
    outline_file = ctx.outline_file
    _normalize_outline(outline_file)


def _S5_characters(ctx):
    NODE = ctx.NODE
    _is_cancelled = ctx.is_cancelled
    _notify = ctx.notify
    _stage_on = ctx.stage_on
    _stage_skip = ctx.stage_skip
    bible = ctx.bible
    cast_file = ctx.cast_file
    cfg = ctx.cfg
    llm_spec = ctx.llm_spec
    outline_file = ctx.outline_file
    output_path = ctx.output_path
    run = ctx.run
    steps = ctx.steps

    # P3-4.1：导入资产带 cast.lock.json 时，普通全量/续跑不再 seed 覆盖；
    # 只有 stage_plan 明确点名 characters 才按“用户要求重做角色”处理。
    if ((output_path / "cast.lock.json").exists() and cast_file.is_file()
            and not ctx.stage_requested("characters")):
        steps.append({"name": "②角色(复用导入)", "status": "skip",
                      "stderr": "本 run 使用导入的 cast；显式 stage_plan=characters 或删除 cast.lock.json 才会重做"})
        _notify()
        ctx.cast_file = cast_file
        return

    if _stage_on("characters"):
        # ② characters：seed 直接产出 cast.json 骨架（完整填充需 LLM，见 novel-characters 技能）
        # 先纠正大纲里被模型输出成字符串的数组字段（如 characters[].from），避免 seed 崩溃
        _normalize_outline(outline_file)
        cast_file = output_path / "characters" / "cast.json"
        run("②角色", [NODE, str(SKILLS_DIR / "novel-characters" / "scripts" / "novel-characters.mjs"), "seed", str(outline_file)], out_file=str(cast_file))
        # ②b 角色档案 LLM 填充：seed 只写 seedNote，persona.identity/appearance 全空。
        # 不补这一步，⑥intake 只能靠名字瞎猜（死士首领被画成现代刺客），⑦分镜的 look 也是空串。
        # 先在列表里挂一个 running 步骤，覆盖整个 LLM 填充期，
        # 否则填充期间没有 step 处于 running，前端会一直显示「启动中…」
        _fill_step = {"name": "②角色档案(LLM填充)", "status": "running",
                      "started_at": time.strftime("%Y-%m-%d %H:%M:%S")}
        steps.append(_fill_step)
        _notify()
        try:
            # 把用户提供的原文（含「任务设定 / 人物档案」区）传给 ②b：
            # 设定里写死的样貌/穿着/声音/小动作/随身物由纯代码解析优先回填，
            # 不被 LLM 凭空推断覆盖；只有设定没写到的角色/字段才走分批 LLM 提取。
            _n_fill, _fill_note = _fill_cast_persona(cast_file, outline_file, bible, cfg, llm_spec,
                                                     steps, _notify, should_stop=_is_cancelled,
                                                     novel_text=ctx.novel_text)
            _fill_step["status"] = "ok" if _n_fill else "warn"
            _fill_step["stdout"] = _fill_note
        except _PipelineCancelled as _pc:
            _fill_step["status"] = "cancelled"
            _fill_step["stderr"] = str(_pc)
            _fill_step["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            _notify()
            raise
        except Exception as e:
            _fill_step["status"] = "warn"
            _fill_step["stderr"] = str(e)[:200]
        _fill_step["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _notify()
    else:
        _stage_skip("②角色", "characters")

    ctx.cast_file = cast_file


def _img_async_args(output_path):
    """④b 的异步兜底参数（委托 img_cb；③/⑧ 用同一套，保证四处口径一致）。"""
    try:
        import img_cb
        return img_cb.cli_args_for(output_path)
    except Exception:
        return [], None


def _img_backfill_sheet(art_file, props_dir):
    """给「异步晚到」的图补回 image.sheetImage（gen_images_from_art 只补同步出的那批）。

    不补的话 novel-art 的「设定图提示词」门与报告里的图片引用会缺这几张。
    返回补登数量。
    """
    try:
        art = json.loads(Path(art_file).read_text(encoding="utf-8"))
    except Exception:
        return 0
    n = 0
    base = Path(art_file).parent.resolve()
    for key in ("scenes", "props"):
        for item in art.get(key) or []:
            img = item.get("image")
            if not isinstance(img, dict):
                continue
            if (img.get("sheetImage") or "").strip():
                continue
            sid = str(item.get("id") or "").strip()
            if not sid:
                continue
            p = Path(props_dir) / ("%s.png" % sid)
            if not p.exists():
                continue
            try:
                rel = os.path.relpath(str(p.resolve()), str(base)).replace("\\", "/")
            except Exception:
                continue
            img["sheetImage"] = rel
            n += 1
    if n:
        try:
            Path(art_file).write_text(json.dumps(art, ensure_ascii=False, indent=2),
                                      encoding="utf-8")
        except Exception:
            return 0
    return n


def _wait_async_images(run_dir, async_dir, budget_s, steps, notify, job_id="", kinds=None,
                       match=None, label="异步出图等待"):
    """等网关回调把异步提交的图写完，全部终态或预算耗尽才放行。

    「直到这一步的所有都完成了再允许进行下一步」就落在这里：出图子进程提交完就退，
    真正阻塞点从「卡子进程」换成「卡回调收口」，于是最慢的一张不会再被看门狗 kill。
    具体轮询/poll_url 兜底在 `img_cb.wait_pending()` 里，④b/③/⑧ 共用同一份实现。

    返回 (完成数, 剩余 pending 的 asset 列表)。
    """
    try:
        import img_cb
        recs = img_cb.list_records(run_dir)
    except Exception:
        return 0, []
    if match:
        recs = [r for r in recs if match(r)]
    if not recs or all(r.get("status") in ("done", "failed") for r in recs):
        return 0, []

    step = {"name": label, "status": "running",
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "stdout": "等待网关回调落盘（预算 %ds）" % budget_s}
    steps.append(step)
    notify()

    def _tick(done, total, left):
        step["stdout"] = "异步出图：已完成 %d/%d，仍等 %d 张（%s）" % (
            done, total, len(left), "、".join(sorted(left)[:12]))

    def _stop():
        if not job_id:
            return False
        try:
            _check_cancelled(job_id, "异步出图等待")
        except _PipelineCancelled:
            raise
        return False

    try:
        done, left = img_cb.wait_pending(run_dir, budget_s, on_tick=_tick,
                                         should_stop=_stop, kinds=kinds, match=match)
    except _PipelineCancelled:
        step["status"] = "cancelled"
        step["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        notify()
        raise

    if left:
        step["status"] = "warn"
        step["stderr"] = ("预算耗尽，仍有 %d 张未回调落盘：%s\n"
                          "【怎么处理】图可能仍在网关队列；稍后单步重跑本步（已出图不会重出）"
                          % (len(left), "、".join(sorted(left))))
    else:
        step["status"] = "ok"
        step["stdout"] = "异步出图全部落盘（%d 张，经网关回调）" % done
    step["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    notify()
    return done, left


def _tenview_async_settle(output_path, char_dir_name, tv_args, run, steps, notify, job_id="",
                          direct=False, asset_path=None):
    """⑥ 本角色异步收口：等网关回调把 202 的格子写进 parts-studio/，再重跑一遍。

    重跑是必须的：十视图的成卡是**拼贴**出来的，晚到的那格不进拼贴就白出了。
    gen-studio 天然支持这个语义（已有格全部 skip，只画缺的、最后重拼成卡）。

    direct（整卡模式）例外：studio_direct **恒重出整卡**，没有「已有就 skip」语义，
    重跑等于再烧 1~3 次出图请求；而且整卡只有一张、回调已经直接写到
    ten-view.v1.png 了。所以 direct 走 `--settle`：只补同步成功路径里做的那几件事
    （重采样 1920×1080 / 副本 / meta / 派生参考图），不生成。

    返回 (完成数, 剩余格列表)；无异步记录时原样返回 (0, [])，零副作用。
    """
    try:
        import img_cb
        pref = "%s-" % char_dir_name
        match = lambda rec, p=pref: str(rec.get("asset_id") or "").startswith(p)
        if not any(match(r) and r.get("status") not in ("done", "failed")
                   for r in img_cb.list_records(output_path)):
            return 0, []
        done, left = _wait_async_images(output_path, img_cb.async_dir(output_path), 2400,
                                        steps, notify, job_id=job_id, kinds=("十视图",),
                                        match=match, label="③异步等待-%s" % char_dir_name)
        if done:
            if direct and asset_path:
                _sd = SKILLS_DIR / "character-refs" / "scripts" / "studio_direct.py"
                run("③ten-view-%s(直接生成·收口)" % char_dir_name,
                    [sys.executable, str(_sd), str(asset_path), "--settle"],
                    strict=False, timeout=600)
                # settle 的退出码语义：1=回调还没到（不算错），2=落了但图不可用。
                # run() 只回 stdout，故看步骤状态 + 明确提示，让报告里能定位。
                if steps and steps[-1].get("status") not in ("ok", None):
                    steps.append({"name": "③ten-view-%s(异步落盘校验)" % char_dir_name,
                                  "status": "warn",
                                  "stdout": "异步整卡已落盘但未通过后处理（详见上一步输出）；"
                                            "下游尺寸门/质检会定位"})
                    notify()
            elif tv_args:
                # 收口已结束，补拼贴强制同步；否则若还有格撞 202，就没有第二轮等待了。
                run("③ten-view-%s(补拼贴)" % char_dir_name,
                    tv_args + ["--async-mode", "sync"], strict=False, timeout=1800)
        return done, left
    except Exception:
        return 0, []


def _S6_art(ctx):
    NODE = ctx.NODE
    _is_cancelled = ctx.is_cancelled
    _notify = ctx.notify
    _stage_on = ctx.stage_on
    _stage_skip = ctx.stage_skip
    art_file = ctx.art_file
    bible = ctx.bible
    cfg = ctx.cfg
    has_img = ctx.has_img
    img_fb = ctx.img_fb
    img_profile = ctx.img_profile
    llm_spec = ctx.llm_spec
    outline_file = ctx.outline_file
    output_path = ctx.output_path
    run = ctx.run
    steps = ctx.steps

    # P3-4.1：导入资产带 art.lock.json 时，普通全量/续跑不再 seed + 全量重出；
    # 场景/道具图已随 art/ 与 scene-props/ 一起复制，直接进入后续步骤。
    if ((output_path / "art.lock.json").exists() and art_file.is_file()
            and not ctx.stage_requested("art")):
        steps.append({"name": "④美术(复用导入)", "status": "skip",
                      "stderr": "本 run 使用导入的 art；显式 stage_plan=art 或删除 art.lock.json 才会重做"})
        _notify()
        ctx.art_file = art_file
        return

    if _stage_on("art"):
        # ③ art：seed 直接产出 art.json 骨架
        art_file = output_path / "art" / "art.json"
        run("④美术", [NODE, str(SKILLS_DIR / "novel-art" / "scripts" / "novel-art.mjs"), "seed", str(outline_file)], out_file=str(art_file))
        # ④a 美术设定 LLM 填充：seed 只给场景名，summary/lighting/image.prompt 全空；
        # 不补这一步，④b 出图会因「无提示词」静默跳过（步骤还显示 ok），场景图 0 张。
        # 先挂 running 步骤覆盖整个 LLM 填充期（否则期间前端显示「启动中…」）
        _fill_step = {"name": "④美术设定(LLM填充)", "status": "running",
                      "started_at": time.strftime("%Y-%m-%d %H:%M:%S")}
        steps.append(_fill_step)
        _notify()
        try:
            _n_art, _art_note = _fill_art_scenes(art_file, outline_file, bible, cfg, llm_spec,
                                                steps, _notify, should_stop=_is_cancelled)
            _fill_step["status"] = "ok" if _n_art else "warn"
            _fill_step["stdout"] = _art_note
        except _PipelineCancelled as _pc:
            _fill_step["status"] = "cancelled"
            _fill_step["stderr"] = str(_pc)
            _fill_step["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            _notify()
            raise
        except Exception as e:
            _fill_step["status"] = "warn"
            _fill_step["stderr"] = str(e)[:200]
        _fill_step["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _notify()

        # ④a′ 质量门自动修补 + 复检：必须在 ④b 出图「之前」。
        # 否则场景/道具图已经按缺禁人词、混中文、缺尺度短语的提示词生成了，
        # 事后改 art.json 只是把报告刷绿，图还是废的（关键帧会拿它当参考图）。
        # refill=True：④a 的 LLM 填充是逐场景调用，偶发失败会把某个场景（尤其
        # primary 主场景）的 image.prompt 留空；④b 遇到空提示词只写 stderr 后
        # continue、退出码仍是 0 → 步骤假 ✓、该张图永久缺失（c7450189 实测 S01）。
        # 这里在 fix-gates 之前再补登一次空项：_fill_art_scenes 只补空 prompt，
        # 正常任务零额外 LLM 调用；补登失败仍由下面 ④b 缺图检测兜底告警。
        _repair_art_gates(ctx, "④a′美术质检自动修补", refill=True)

        # ④b 场景/道具出图（按配置的图像 profile 多 key 随机；默认 agnes）
        if has_img and not cfg.get("skip_scene_props", False):
            # 每张图 agnes 约 50~60s，排队/SSL 抖动还会重试；旧版沿用 run() 默认 300s，
            # 4 张场景图必然被打满 → 子进程被 kill、只落盘前 2 张，后面报「(缺图)」。
            # 按待出图数量动态给超时（每张 150s + 下限 600s），避免无谓中断。
            _want_pre = 0
            try:
                _art_pre = json.loads(art_file.read_text(encoding="utf-8"))
                for _s in (_art_pre.get("scenes") or []) + (_art_pre.get("props") or []):
                    if ((_s.get("image") or {}).get("prompt") or "").strip():
                        _want_pre += 1
            except Exception:
                _want_pre = 0
            _img_timeout = max(600, _want_pre * 150)
            _b_step_idx = len(steps)
            # 异步兜底：网关一张图 8~9 分钟，同步请求会在 300s 先断、总预算又会被看门狗
            # kill。给了回调地址后，超预算的图由网关 202 + 回调落盘，④b 子进程提交完即退。
            _async_args, _async_dir = _img_async_args(output_path)
            run("④b场景道具", [sys.executable, str(SCRIPTS_DIR / "provider_gen.py"), "image",
                                "--profile", img_profile, "--art", str(art_file),
                                "--outdir", str(output_path / "scene-props"),
                                "--fallback-profiles", img_fb] + _async_args,
                timeout=_img_timeout,
                # ④b 一张图几十秒起，步骤表只有一个「运行中」时界面看着像卡死
                # （2026-12-16 报障）。provider_gen 现在逐张打 `[done/total]`，
                # 这里把进度交给 run_checked → job["progress"] → 前端进度条 + ETA。
                progress_label="④b场景道具",
                # 每出一张就算一次前进；单张慢到 9 分钟也不该被固定预算误杀。
                progress_idle_timeout=max(1200, _img_timeout))
            # 收口：等异步提交的图全部落盘（或预算耗尽）再让 ④c 归位/下游继续
            if _async_dir is not None:
                _wait_async_images(output_path, _async_dir, _img_timeout,
                                   steps, _notify, job_id=getattr(ctx, "job_id", "") or "",
                                   kinds=("场景", "道具"))
                # 晚到的图不入 art.json（gen_images_from_art 早已返回），这里补登 sheetImage
                try:
                    _n_bf = _img_backfill_sheet(art_file, output_path / "scene-props")
                    if _n_bf:
                        steps.append({"name": "④b补登图片引用", "status": "ok",
                                      "stdout": "为 %d 张异步晚到的图补登 image.sheetImage" % _n_bf})
                        _notify()
                except Exception:
                    pass
            # 静默跳过检测：provider_gen 遇到空提示词只写 stderr、退出码仍是 0，
            # 不检查就会出现「步骤 ok、实际 0 张图」的假成功（实测踩过）。
            # ⚠ 分母必须数「全部 scenes+props 条目」，不能只数「有 prompt 的条目」：
            # 后者恰好把因无提示词被跳过的那一项从分母里剔掉，于是
            # want=10 / got=10 不报警，主场景 S01 缺图却仍显示 ✓（c7450189 实测）。
            try:
                _art_now = json.loads(art_file.read_text(encoding="utf-8"))
                _all_items = list(_art_now.get("scenes") or []) + list(_art_now.get("props") or [])
                _want = len(_all_items)
                _no_prompt = [str(_s.get("id") or "?") for _s in _all_items
                              if not ((_s.get("image") or {}).get("prompt") or "").strip()]
                _got = len(list((output_path / "scene-props").glob("*.png"))) \
                    if (output_path / "scene-props").exists() else 0
                if _want and _got < _want:
                    # 把 ④b 子进程里记录的真实失败原因透传出来。以前只写
                    # 「出图接口失败或提示词为空」，把 429 配额耗尽 / 401 凭据失效 /
                    # 400 工作流占位符全埋了 —— 用户看到 ✗ 却完全不知道该修哪里。
                    _b_err = ""
                    for _s in steps[_b_step_idx:]:
                        if _s.get("name") == "④b场景道具":
                            _b_err = ((_s.get("stderr") or "") + "\n" + (_s.get("stdout") or "")).strip()
                            break
                    _brief = _b_err.replace("\n", " | ")
                    if len(_brief) > 900:
                        _brief = _brief[:900] + "…"
                    _hint = _diagnose_img_failure(_b_err)
                    steps.append({"name": "④b场景道具(缺图)", "status": "warn",
                                  "stderr": (f"应出 {_want} 张，实出 {_got} 张。\n"
                                             f"【无提示词条目】{'、'.join(_no_prompt) if _no_prompt else '（无，属出图失败）'}\n"
                                             f"【原因】{_brief or '（子进程未输出错误）'}\n"
                                             f"【怎么处理】{_hint}")})
                    _notify()
            except Exception:
                pass

            # 场景图双写到 frames/scenes/<场景名>.png。
            # provider_gen 只写 scene-props/（按 id 命名 S01.png），而下游都在找 frames/scenes/：
            # scripts/gen_frames_v3.py、agnes_keyframes.py（--scenes）与报告页的图引用路径各不相同，
            # 结果就是「美术出了图，谁也没用上」。这里统一落一份，两条链都能拿到。
            # 文件名要按 novel-art / novel-storyboard 的 slug() 同规则清洗：实测场景名
            # 「青阳城上空/失衡虚空」带斜杠，直接当文件名会让 copyfile 抛 FileNotFoundError，
            # 且整批循环当场中断——第四张及之后的场景图全丢，美术页就少一张图。
            try:
                import re as _re
                import shutil as _sh
                _art_copy = json.loads(art_file.read_text(encoding="utf-8"))
                _scenes_out = output_path / "frames" / "scenes"
                _scenes_out.mkdir(parents=True, exist_ok=True)
                _copied = 0
                for _sc in _art_copy.get("scenes") or []:
                    _id = str(_sc.get("id") or "").strip()
                    _nm = str(_sc.get("name") or _id).strip()
                    if not _id or not _nm:
                        continue
                    _safe = _re.sub(r'[\s/\\:*?"<>|·]+', '-', _nm).strip('-') or _id
                    try:
                        for _src in ((output_path / "scene-props" / f"{_id}.png"),
                                     (output_path / "scene-props" / f"{_nm}.png"),
                                     (output_path / "scene-props" / f"{_safe}.png")):
                            if _src.exists():
                                _sh.copyfile(_src, _scenes_out / f"{_safe}.png")
                                _copied += 1
                                break
                    except OSError as _e:
                        # 单张失败不能拖累其余场景
                        steps.append({"name": "④c场景图归位", "status": "warn",
                                      "stderr": f"{_nm}: {str(_e)[:120]}"})
                        _notify()
                if _copied:
                    steps.append({"name": "④c场景图归位", "status": "ok",
                                  "stdout": f"已同步 {_copied} 张场景图到 frames/scenes/（供关键帧与报告引用）"})
                    _notify()
            except Exception as e:
                steps.append({"name": "④c场景图归位", "status": "warn", "stderr": str(e)[:160]})
                _notify()

    else:
        _stage_skip("④美术", "art")

    ctx.art_file = art_file


def _S7_script(ctx):
    NODE = ctx.NODE
    _is_cancelled = ctx.is_cancelled
    _notify = ctx.notify
    _stage_on = ctx.stage_on
    _stage_skip = ctx.stage_skip
    art_file = ctx.art_file
    cfg = ctx.cfg
    episodes_n = ctx.episodes_n
    errors = ctx.errors
    has_agnes = ctx.has_agnes
    llm_spec = ctx.llm_spec
    outline_file = ctx.outline_file
    output_path = ctx.output_path
    run = ctx.run
    script_file = ctx.script_file
    steps = ctx.steps
    if _stage_on("script"):
        # ④ script：seed 直接产出 script.json 骨架，再用 agnes LLM 填充完整 scenes/beats
        script_file = output_path / "script" / "script.json"
        run("⑤剧本", [NODE, str(SKILLS_DIR / "novel-script" / "scripts" / "novel-script.mjs"), "seed", str(outline_file), "--eps", f"1-{episodes_n}"], out_file=str(script_file))
        if has_agnes and script_file.exists():
            # 先挂 running 步骤，覆盖整个逐集 LLM 填充期（否则 10 分钟填充期间
            # 没有 step 处于 running，前端会一直显示「启动中…」，但实际 LLM 在反复调用）
            _fill_step = {"name": "⑤剧本(LLM填充)", "status": "running",
                          "started_at": time.strftime("%Y-%m-%d %H:%M:%S")}
            steps.append(_fill_step)
            _notify()
            try:
                script_gen, script_err = _generate_script_agnes(outline_file, script_file, cfg, llm_spec,
                                                                should_stop=_is_cancelled)
            except _PipelineCancelled as _pc:
                _fill_step["status"] = "cancelled"
                _fill_step["stderr"] = str(_pc)
                _fill_step["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                _notify()
                raise
            if script_gen:
                # 先把「说话人不在本场」「缺 hookBeat 认领」这类可确定性修的质量门本地对齐掉
                try:
                    _init_script = json.loads(Path(script_file).read_text(encoding="utf-8"))
                    if _fix_script_gates(_init_script, outline_file, art_file):
                        Path(script_file).write_text(
                            json.dumps(_init_script, ensure_ascii=False, indent=2), encoding="utf-8")
                except Exception:
                    pass

                def _run_fix_prose(tag):
                    """④ 叙述体门（action-prose）的确定性修复端。
                    把混进动作描述里的引号台词原样搬进 dialogue 字段——不改写、不猜说话人：
                    说话人判不出来就如实报未修（exit 1 → strict=False 记 warn），交回 LLM 重写。
                    skill 侧 .mjs 是子进程现读，改完不用重启就能生效。"""
                    if not Path(script_file).exists():
                        return
                    cmd = [NODE, str(SKILLS_DIR / "novel-script" / "scripts" / "novel-script.mjs"),
                           "fix-prose", str(script_file), "--write"]
                    if Path(outline_file).exists():
                        cmd += ["--outline", str(outline_file)]
                    if Path(art_file).exists():
                        cmd += ["--art", str(art_file)]
                    run(tag, cmd, strict=False)

                # 先搬一轮：搬完估时会变（动作拍 → 台词拍），让后面的时长闭环按新估时再平衡
                _run_fix_prose("⑤剧本叙述体修复")

                def _run_fix_lines(tag):
                    """④ 台词长度门（line-length）的确定性修复端。
                    超长台词按句读拆成几句（一个字不改、说话人不变）——
                    无句读可切的如实报未修（exit 1 → strict=False 记 warn），交回 LLM 重写。
                    skill 侧 .mjs 是子进程现读，改完不用重启就能生效。"""
                    if not Path(script_file).exists():
                        return
                    cmd = [NODE, str(SKILLS_DIR / "novel-script" / "scripts" / "novel-script.mjs"),
                           "fix-lines", str(script_file), "--write"]
                    run(tag, cmd, strict=False)

                _run_fix_lines("⑤剧本台词长度修复")
                if script_err:
                    # 逐集生成下，个别集失败只 warn 不判失败（其余集已正常产出）
                    steps.append({"name": "⑤剧本(部分集用骨架)", "status": "warn",
                                  "stderr": str(script_err)[:300]})
                _fill_step["status"] = "ok"
                _notify()
                # 时长闭环：④的 LLM 产出长度波动很大（实测同一份输入在 75s~157s 之间跳），
                # 单靠提示词里的节拍下限治不了——把 validate 实测出的差额喂回去定向补拍 / 裁剪。
                #
                # 一轮内两侧都处理（2026-11-17 改）：旧版是 if under / elif over，一轮只修一侧。
                # mixed 场景（既有超上限的集、又有欠时长的集）下 3 轮预算根本不够用——
                # 超的集一直没裁干净，最后落到下面的 fix-gates 硬删；fix-gates 只删不补，
                # 一旦删过头就掉进「欠时长」，而欠时长它按红线不修 → 死锁卡在门上
                # （实测第 1 集 est 211.8s 被裁到 99.3s，欠 2.7s，无人能救）。
                # 现在先裁超、再补欠，两侧各自带护栏（裁剪不跌破下限、补拍不超上限）。
                for attempt in range(4):
                    ok_v, val_txt = _script_validate(script_file, SKILLS_DIR, outline_file, art_file)
                    if ok_v:
                        break
                    under = _parse_shortfall(val_txt)
                    over = _parse_overrun(val_txt)
                    dshort = _parse_dialogue_short(val_txt)
                    if not under and not over and not dshort:
                        break  # 不是时长/台词密度问题，交给下面的正式校验记录
                    # 台词密度不够（动作占满半集、台词只说了几十字）：补台词，不是补拍。
                    # 补拍会把画面塞得更满、信息更少——这正是要治的病。
                    if not under and not over and dshort:
                        try:
                            _dfx, _dnote = _redensify_script_agnes(script_file, dshort, cfg, llm_spec)
                        except Exception as _e:
                            _dfx, _dnote = False, f"{type(_e).__name__}: {_e}"[:300]
                        _dstep = {"name": f"⑤剧本补台词(第{attempt + 1}轮)",
                                  "status": "ok" if _dfx else "warn"}
                        _dstep["stdout" if _dfx else "stderr"] = str(_dnote)[:300]
                        steps.append(_dstep)
                        _notify()
                        if not _dfx:
                            break
                        continue
                    progressed = False
                    # 先裁超（超时的集会连锁影响分镜时长与素材产出），再补欠
                    for label, problems, fn in (("裁剪", over, _trim_script_agnes),
                                               ("补拍", under, _extend_script_agnes)):
                        if not problems:
                            continue
                        try:
                            fixed, note = fn(script_file, problems, cfg, llm_spec)
                        except Exception as e:
                            fixed, note = False, f"{type(e).__name__}: {e}"[:300]
                        if not fixed:
                            steps.append({"name": f"⑤剧本{label}(第{attempt + 1}轮)",
                                          "status": "warn", "stderr": str(note)[:300]})
                            _notify()
                            continue
                        progressed = True
                        # 增删节拍后，hookBeat 与说话人名单可能失效，再对齐一次
                        try:
                            _s1 = json.loads(Path(script_file).read_text(encoding="utf-8"))
                            if _fix_script_gates(_s1, outline_file, art_file):
                                Path(script_file).write_text(
                                    json.dumps(_s1, ensure_ascii=False, indent=2), encoding="utf-8")
                        except Exception:
                            pass
                        steps.append({"name": f"⑤剧本{label}(第{attempt + 1}轮)", "status": "ok",
                                      "stdout": str(note)[:300]})
                        _notify()
                    if not progressed:
                        break  # 两侧都修不动 → 交回下面的 fix-gates / 正式校验
                # ④时长门确定性兜底：LLM 补拍/裁剪跑满 3 轮仍可能残留一两个超标集
                #（实测 86 拍删错集、没命中最省事的集）。这里按 skill 层 fixGates 逐集删
                #「安全可删」动作拍，每删一拍全门复检零退化才保留；欠时/高密度不伪造，
                # 报 unresolved（exit 1→run strict=False 记 warn），交回 LLM 重切。与 ① fix-gates、
                # ⑦ fix-recipes 同构。--write 才原子写回；带上游让对账门参与退化比对。
                if script_file.exists():
                    _fix_gates_cmd = [NODE, str(SKILLS_DIR / "novel-script" / "scripts" / "novel-script.mjs"),
                                      "fix-gates", str(script_file), "--write"]
                    if Path(outline_file).exists():
                        _fix_gates_cmd += ["--outline", str(outline_file)]
                    if Path(art_file).exists():
                        _fix_gates_cmd += ["--art", str(art_file)]
                    run("⑤剧本时长修复", _fix_gates_cmd, strict=False)
                    # 收尾兜底（2026-11-17 新增）：fix-gates 只删不补（欠时长的集按红线不修），
                    # 若它把某集删到下限之下、或前面几轮补拍都被护栏回滚了，这里再定向补一次。
                    # 补拍带上限护栏，补过头会整集回滚，不会把「欠」修成「超」。
                    try:
                        _ok2, _val2 = _script_validate(script_file, SKILLS_DIR, outline_file, art_file)
                        if not _ok2:
                            _under2 = _parse_shortfall(_val2)
                            if _under2:
                                _fx, _note2 = _extend_script_agnes(script_file, _under2, cfg, llm_spec)
                                if _fx:
                                    try:
                                        _s2 = json.loads(Path(script_file).read_text(encoding="utf-8"))
                                        if _fix_script_gates(_s2, outline_file, art_file):
                                            Path(script_file).write_text(
                                                json.dumps(_s2, ensure_ascii=False, indent=2), encoding="utf-8")
                                    except Exception:
                                        pass
                                    steps.append({"name": "⑤剧本补拍(收尾)", "status": "ok",
                                                  "stdout": str(_note2)[:300]})
                                    _notify()
                    except Exception:
                        pass
                    # 台词型超时长（2026-11-25 新增修复端）：上面 fix-gates 只删动作拍，
                    # 遇到「话太多」的集必然修不动——实测第 2 集 30 句台词、动作拍删到每场
                    # 只剩 1 拍，仍超 1.8 秒，它只能报「交回 LLM 精简台词」，而那一环从来没实现。
                    # 这里补上：LLM 只改台词文字（不删拍、不换说话人），本地复检不过整集回滚。
                    try:
                        _ok3, _val3 = _script_validate(script_file, SKILLS_DIR, outline_file, art_file)
                        if not _ok3:
                            _over3 = _parse_overrun(_val3)
                            if _over3:
                                _sl, _note3 = _slim_script_agnes(script_file, _over3, cfg, llm_spec)
                                if _sl:
                                    _ok4, _val4 = _script_validate(
                                        script_file, SKILLS_DIR, outline_file, art_file)
                                    _left = _parse_overrun(_val4) if not _ok4 else []
                                    steps.append({
                                        "name": "⑤剧本台词精简(超时长)",
                                        "status": "ok" if not _left else "warn",
                                        "stdout": str(_note3)[:300],
                                        "stderr": "" if not _left else
                                        "精简后台词仍超：" + "；".join(
                                            f"第 {p['ep']} 集超 {p['over']} 秒" for p in _left)[:200],
                                    })
                                    _notify()
                    except Exception:
                        pass
                # 终检前再搬一轮：上面的时长补拍／裁剪是 LLM 重写出来的，可能又混进引号台词。
                # 这一轮在正式 validate 之前，保证「动作叙述体」这道门是最后一道闸。
                _run_fix_prose("⑤剧本叙述体修复(校验前)")
                # 台词长度门同样在终检前再收一道：LLM 重写也可能写出超长台词。
                _run_fix_lines("⑤剧本台词长度修复(校验前)")
                # 终检前再跑一次确定性修补：LLM 补拍／裁剪可能又写出「动作+台词同拍」
                # （schema 要求二选一，validate 会报「有节拍既不是动作也不是台词」）。
                # _fix_script_gates 里含同拍拆分 + hookBeat 顺延，这里补上最后一次。
                try:
                    _s3 = json.loads(Path(script_file).read_text(encoding="utf-8"))
                    if _fix_script_gates(_s3, outline_file, art_file):
                        Path(script_file).write_text(
                            json.dumps(_s3, ensure_ascii=False, indent=2), encoding="utf-8")
                except Exception:
                    pass
                # 角色串味门（flow-cast）的确定性修复端：LLM 写戏时会把两个角色名
                # 焊成一个人（实测出现过「执法长老玄衡叟」——C04 与 C03 是两个角色），
                # 也会把本场没登记的角色写进动作里。粘连这种能判定的就地删掉多余名字；
                # 判不出该是谁的如实报未修（strict=False 记 warn），交回 LLM。
                _flowcast_cmd = [NODE, str(SKILLS_DIR / "novel-script" / "scripts" / "novel-script.mjs"),
                                 "fix-flow-cast", str(script_file), "--write"]
                if Path(outline_file).exists():
                    _flowcast_cmd += ["--outline", str(outline_file)]
                run("⑤剧本角色串味修复", _flowcast_cmd, strict=False)
                # 正文里的角色 id 归一（prose-char-id）：生成模型会在动作里混写
                # 「C01与C02背靠背」，同一场又写「如意咬紧牙关」——同一个人一会叫
                # 人名一会叫编号。下游分镜/生图提示词里出现 C01，模型认不出是谁，
                # 出图人物就飘。id→人名是登记表里的查表替换，一个字不改。
                _charids_cmd = [NODE, str(SKILLS_DIR / "novel-script" / "scripts" / "novel-script.mjs"),
                                "fix-char-ids", str(script_file), "--write"]
                if Path(outline_file).exists():
                    _charids_cmd += ["--outline", str(outline_file)]
                _cast_file = output_path / "characters" / "cast.json"
                if _cast_file.exists():
                    _charids_cmd += ["--cast", str(_cast_file)]
                run("⑤剧本角色ID归一", _charids_cmd, strict=False)
                # 重新校验填充（含补拍）后的剧本
                _validate_cmd = [NODE, str(SKILLS_DIR / "novel-script" / "scripts" / "novel-script.mjs"), "validate", str(script_file)]
                if Path(outline_file).exists():
                    _validate_cmd += ["--outline", str(outline_file)]
                if Path(art_file).exists():
                    _validate_cmd += ["--art", str(art_file)]
                run("⑤剧本校验", _validate_cmd, strict=False)
            else:
                _fill_step["status"] = "warn"
                _fill_step["stderr"] = f"LLM 填充失败 — {script_err or '未知错误'}，使用骨架继续"
                _notify()
                errors.append(f"⑤剧本: LLM 填充失败 — {script_err or '未知错误'}，使用骨架继续")

        # ④b′ _fix_script_gates() 刚往 art.json 补登过「剧本引用但美术没登记的道具」
        # （prompt/sheet/scale 全空）和中文光照状态——它们会把 ③ 刚修好的道具门重新打挂。
        # 先用 LLM 只补这些空提示词，再跑一次确定性修补 + 复检，保证 ⑧报告不会又变红。
        _repair_art_gates(ctx, "④b′美术质检复修补", refill=True)

    else:
        _stage_skip("⑤剧本", "script")

    ctx.script_file = script_file


def _render_staging_report_quiet(ctx, staging_file):
    """第⑤步产出 staging.json 后即时渲染可交互站位报告（staging-report.html）。

    以前这份报告只在 ⑧报告 步骤才生成：步进/单步模式跑完⑤想打开站位报告
    拖拽调整时，报告还不存在、前端也没有入口可点。这里在⑤就地静默渲染一份，
    让「⑤完成 → 立刻能看能调」成立。⑧报告步骤仍会再渲染一次（幂等覆盖）。

    刻意用 run_checked 而不是 ctx.run：ctx.run 会往 steps 追加一条，渲染失败
    （strict=False）会记 warn，把「报告告警清零」倒退。这里失败只留诊断、不记 step、
    不阻断流水线；报告文件缺失时前端按钮显示「未生成」即可。
    """
    try:
        sf = Path(staging_file)
        if not sf.exists():
            return False
        report = sf.parent / "staging-report.html"
        mjs = str(SKILLS_DIR / "novel-staging" / "scripts" / "novel-staging.mjs")
        env = getattr(ctx, "env", None)
        job_id = getattr(ctx, "job_id", None)
        r = run_checked(job_id,
                        [ctx.NODE, mjs, "render", str(sf), "--html"],
                        timeout=120, cwd=str(PROJECT_ROOT), env=env)
        if r.returncode == 0 and r.stdout.strip():
            report.parent.mkdir(parents=True, exist_ok=True)
            report.write_text(r.stdout, encoding="utf-8")
            return True
    except Exception:
        pass
    return False


def _S8_staging(ctx):
    NODE = ctx.NODE
    _notify = ctx.notify
    _stage_on = ctx.stage_on
    _stage_requested = ctx.stage_requested
    _stage_skip = ctx.stage_skip
    art_file = ctx.art_file
    cfg = ctx.cfg
    outline_file = ctx.outline_file
    output_path = ctx.output_path
    resume = ctx.resume
    run = ctx.run
    script_file = ctx.script_file
    staging_file = ctx.staging_file
    steps = ctx.steps
    if _stage_on("storyboard_pre"):
        # ⑤ staging：seed 产出骨架 → autofill 补一版确定性默认站位（用 art 锚点认图+排位，
        # 不调模型/不花额度）。这样站位报告打开就有可拖、可调的起点，而不是空表。
        # 已存在且已摆位（手动或上轮 autofill）则跳过以保留编辑（除非 force_restage）。
        staging_file = output_path / "staging" / "staging.json"
        if ((resume and not _stage_requested("storyboard_pre") and staging_file.exists())
                or (staging_file.exists() and _staging_has_manual_placements(staging_file)
                    and not cfg.get("force_restage"))):
            steps.append({"name": "⑥站位", "status": "skip",
                          "stderr": "existing staging has placements, kept as-is (force_restage rebuilds)"})
            _notify()
        else:
            staging_mjs = str(SKILLS_DIR / "novel-staging" / "scripts" / "novel-staging.mjs")
            run("⑥站位seed", [NODE, staging_mjs, "seed", str(script_file),
                              "--art", str(art_file), "--outline", str(outline_file)],
                out_file=str(staging_file))
            # autofill 读到的是 seed 骨架、stdout 是补全版；写临时文件再原子替换，
            # 避免读到一半 / 中断留半截 json。autofill 失败不致命：保留 seed 骨架，走兜底走位句。
            if staging_file.exists():
                tmp = staging_file.with_name(staging_file.name + ".autofill.tmp")
                r = run("⑥站位默认位", [NODE, staging_mjs, "autofill", str(staging_file),
                                        "--art", str(art_file)], out_file=str(tmp))
                if r and tmp.exists():
                    try:
                        os.replace(str(tmp), str(staging_file))
                    except OSError:
                        pass  # 换机权限异常时保留 seed 骨架，不阻断流水线
                        # 失败时 tmp 留作诊断，不调 unlink（WorkBuddy safe-delete 守卫会 raise SystemExit）

        # ⑤ 就地渲染可交互站位报告：跑完本步就能打开拖拽调整，不必等 ⑧报告。
        # 跳过分支（沿用已有 staging）若旧 run 没有报告也在这里补上；失败静默不记告警。
        report = staging_file.parent / "staging-report.html"
        if staging_file.exists() and not report.exists():
            _render_staging_report_quiet(ctx, staging_file)

    else:
        _stage_skip("⑥站位", "storyboard_pre")

    ctx.staging_file = staging_file


def _S9_cast(ctx):
    NODE = ctx.NODE
    _notify = ctx.notify
    _stage_on = ctx.stage_on
    _stage_requested = ctx.stage_requested
    _stage_skip = ctx.stage_skip
    agnes_pool = ctx.agnes_pool
    bible = ctx.bible
    cast_dir = ctx.cast_dir
    cast_file = ctx.cast_file
    cfg = ctx.cfg
    env = ctx.env
    has_agnes = ctx.has_agnes
    img_profile = ctx.img_profile
    llm_spec = ctx.llm_spec
    look = ctx.look
    output_path = ctx.output_path
    resume = ctx.resume
    run = ctx.run
    steps = ctx.steps
    warnings = ctx.warnings
    if _stage_on("assets_chars"):
        # ⑥ character-refs 十视图圣经卡（需要 agnes key）
        # 十视图模式：composite=代码拼接(默认，稳、可单格补跑)；direct=直接生成(自动档，
        #   两个子模式按 ten_view_direct_priority 排序[默认图生图优先→纯文本兜底]，
        #   脚本内自动回退 composite，省请求 18→1~3)。
        #   direct 由 studio_direct.py 内部保证失败回退，上层命令链与补跑契约完全不变。
        _tv_mode = str(cfg.get("ten_view_mode") or "composite").strip().lower()
        if _tv_mode not in ("composite", "direct"):
            _tv_mode = "composite"
        _tv_cmd = "gen-direct" if _tv_mode == "direct" else "gen-studio"
        # ⑥ direct 内部子模式优先级（仅 direct 生效）：图生图优先 / 纯文本优先。
        # 非法值归一到 img2img（与 studio_direct.resolve_priority 同规则，双保险）。
        _tv_priority = str(cfg.get("ten_view_direct_priority") or "img2img").strip().lower()
        if _tv_priority not in ("img2img", "txtonly"):
            _tv_priority = "img2img"
        # ⑥ composite 分格并发出图数：旧版 pipeline 未透传 → 恒用 studio_tenview.py 脚本默认 3。
        # 现在从 config 读并透传，默认仍是 3 → 旧任务零扰动；direct 整卡不消费此项（回退 composite 时用）。
        try:
            _tv_conc = max(1, min(8, int(cfg.get("tenview_concurrency") or 3)))
        except (TypeError, ValueError):
            _tv_conc = 3
        cast_dir = output_path / "cast"
        # P68：出图熔断器。真实代价：5 个角色 × 每个 5 次重试全部撞在同一个
        # 「WinError 10060 连不上 api.agnes.ai」，44 分钟烧完 0 张图。
        # 判据只看"同因"——同一指纹（异常类型 + 主机）连续 image_circuit_n 次就开闸，
        # 之后所有出图调用直接 skip，把结论写成一条 warn，而不是继续撞超时。
        # image_circuit=off 时把阈值抬到不可能达到，等价于永不熔断（不引入分支）。
        _cb_on = str(cfg.get("image_circuit", "on")).strip().lower() not in ("0", "off", "false", "no")
        _breaker = CircuitBreaker(
            n=(int(cfg.get("image_circuit_n") or 3) if _cb_on else 10 ** 9),
            window=float(cfg.get("image_circuit_window") or 900),
        )
        # 登记进 run 级「上游健康表」（P71）：出图与对话共用一个视图，
        # 报告与任务详情页直接读它，不用翻两处日志拼时间线。
        try:
            register_scope("③出图", SingleBreakerView(_breaker, enabled=_cb_on))
        except Exception:
            pass

        def _img(name, argv, timeout=900):
            """出图子进程的唯一入口：闸门开着就跳过并记账，否则跑完把结果喂给熔断器。

            「退出码 3 = 网关 202 已受理」不是失败，统一在这里纠正成 ok 再喂，
            免得异步受理的格子把计数推高、把闸门误开。
            """
            if _breaker.opened:
                _breaker.block()
                steps.append({"name": name, "status": "skip",
                              "stdout": "出图已熔断：%s；不再起子进程" % _breaker.reason})
                _notify()
                return
            run(name, argv, strict=False, timeout=timeout)
            _last = steps[-1] if steps else {}
            if (_last.get("status") == "warn"
                    and "已提交异步生成" in (_last.get("stdout") or "")):
                _last["status"] = "ok"
                _last["async"] = True
                _notify()
            _txt = "%s\n%s" % (_last.get("stderr") or "", _last.get("stdout") or "")
            if _breaker.feed(_last.get("status") in ("ok", "skip"), _txt):
                steps.append({"name": "③出图熔断", "status": "warn",
                              "stdout": _breaker.reason + "；后续角色的出图不再起子进程"})
                _notify()

        if has_agnes:
            cast_dir.mkdir(parents=True, exist_ok=True)
            try:
                cast_data = json.loads(cast_file.read_text(encoding="utf-8"))
                for ch in cast_data.get("characters", []):
                    char_name = ch.get("name") or ch.get("id") or "角色"
                    # 取消检查点：点取消后立刻停止处理后续角色（不再往后扫），避免内联的
                    # 服化道校验/圣经卡在已取消的任务上继续跑。当前角色会走完其 run() 步
                    # （步首 _is_cancelled 会跳过），但下一个角色从这里直接 break。
                    if ctx.is_cancelled():
                        steps.append({"name": "③角色生成已取消", "status": "cancelled",
                                      "stdout": f"取消请求已生效，停止处理后续角色（已处理至：{char_name}）"})
                        _notify()
                        break
                    # P68：闸门已开 → 跳过该角色全部出图（连 intake/圣经卡也不再跑：
                    # 图出不来，后续本地步骤只会制造"看着跑完了其实没图"的假象）。
                    # 步骤表里留一条 skip，不静默消失。
                    if _breaker.opened:
                        steps.append({"name": f"③出图-{char_name}", "status": "skip",
                                      "stdout": "出图已熔断：%s；跳过该角色" % _breaker.reason})
                        _notify()
                        continue
                    # 重启续跑：该角色十视图拼贴已完成（ten-view.v1.png 存在即拼贴成功）则跳过整段，
                    # 避免重做出图 —— Agnes 常 503，重跑既耗时又易再次中断
                    # 跨 run 复用（cast.lock.json）同样跳过：复制来的十视图视为已完成，
                    # 否则新 run 首次全量跑 ③ 会把导入图全部重出，复用就失去了意义。
                    # 群体角色只出 front-full 群像、没有 ten-view，完成标记要按 is_group 换，
                    # 否则复用来的群体角色会被整段重出。
                    # 阶段重跑（六步向导点名 assets）时不跳过：用户明确要重出角色卡
                    is_group = bool(ch.get("isGroup")) or _looks_group_char(char_name)
                    _done_view = "front-full" if is_group else "ten-view"
                    _done_dir = cast_dir / _safe_name(char_name) / "default"
                    _done_ok = (_done_dir / f"{_done_view}.v1.png").exists()
                    if is_group:
                        # 兼容旧群像目录：历史上也可能留下 ten-view，存在即可视为已完成。
                        _done_ok = _done_ok or (_done_dir / "ten-view.v1.png").exists()
                    _assets_reused = ((output_path / "cast.lock.json").exists()
                                     and cast_file.is_file())
                    if ((resume or _assets_reused) and not _stage_requested("assets_chars")
                            and _done_ok):
                        steps.append({"name": f"③ten-view-{char_name}", "status": "skip",
                                      "stdout": "已完成（复用/续跑跳过）"})
                        _notify()
                        continue
                    intake_file = cast_dir / f"{char_name}-intake.json"
                    # 群体角色（「宗门众弟子」「黑衣人群」）：十视图对一群人没有意义，
                    # 硬按单人画会得到「一个穿弟子服的年轻人」，与分镜里的「一群弟子」对不上。
                    # 策略：intake 改写为群体描述 + 只出 front-full 群像，跳过十视图（省 15 张图）。

                    # 造型设定优先级：用户权威设定 > 本次已有的 intake > LLM 推断。
                    # 必须保留这个顺序——LLM 会凭空造配饰，一旦覆盖就再也回不到设定。
                    #
                    # 【名字稳定化】LLM 每次跑给同一个角色起的名可能不同（死士统领 / 死士首领 /
                    # 夺念死士），按文件名精确查会让手写设定静默失效 → 造型漂移。
                    # 改走 cast_anchor 五级解析（精确名 → 别名表 → 文件内 aliases → characterId →
                    # 核心词相似），命中非精确级时自动把「本次名 → 权威文件」写进 _aliases.json。
                    intake = None
                    try:
                        _spec_file, _spec, _spec_why = _resolve_cast_spec(
                            CAST_INTAKES_DIR, char_name, ch.get("id"))
                    except Exception as e:
                        _spec_file, _spec, _spec_why = None, None, ""
                        steps.append({"name": f"③设定-{char_name}", "status": "warn",
                                      "stderr": f"权威设定解析异常（{str(e)[:120]}），回退到 LLM 推断"})
                        _notify()
                    if _spec_file is not None:
                        try:
                            if isinstance(_spec, dict) and any(
                                    k in _spec for k in ("identity", "outfit", "outfits", "layers")):
                                # 手写的设定同样过一遍规范化，避免格式细节导致校验失败
                                intake = _normalize_intake(_spec)
                                steps.append({"name": f"③设定-{char_name}", "status": "ok",
                                              "stdout": f"采用 config/cast-intakes/{_spec_file.name}"
                                                        f"（{_spec_why}）"})
                                _notify()
                        except Exception as e:
                            steps.append({"name": f"③设定-{char_name}", "status": "warn",
                                          "stderr": f"读取权威设定失败（{e}），回退到 LLM 推断"})
                            _notify()
                    if intake is None and intake_file.exists():
                        try:
                            intake = _normalize_intake(
                                json.loads(intake_file.read_text(encoding="utf-8")))
                        except Exception:
                            intake = None
                    if intake is None:
                        # 用 LLM 从角色基本信息生成 intake（identity/face/hair/outfit），
                        # 注入世界观设定锚：否则模型按"刺客"的现代刻板印象编出露肩皮靴（死士首领事故）
                        # 同样是内联 LLM（单角色可达数十秒）：先挂 running 步骤覆盖空窗，
                        # 否则期间前端只会显示「启动中…」（用户会误判为卡死）。
                        _gi_step = {"name": f"③intake-{char_name}", "status": "running",
                                    "started_at": time.strftime("%Y-%m-%d %H:%M:%S")}
                        steps.append(_gi_step)
                        _notify()
                        try:
                            intake = _gen_intake_agnes(ch, char_name, look, cfg, llm_spec, bible=bible)
                        finally:
                            _gi_step["status"] = "ok" if intake else "warn"
                            _gi_step["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                            _notify()
                    if not intake:
                        warnings.append(f"③圣经卡-{char_name}: LLM 生成 intake 失败，已跳过该角色的出图")
                        continue
                    intake["name"] = char_name
                    if is_group:
                        # 群体角色：把单人描述改写成「一群同款装束的人」，并打标供下游识别。
                        intake["group"] = True
                        _id_block = intake.get("identity")
                        if isinstance(_id_block, dict):
                            _id_en = str(_id_block.get("en") or "").strip()
                            _id_tx = str(_id_block.get("text") or "").strip()
                            # 旧文案写的是 "identically dressed ... same hairstyle"，等于主动要求
                            # 模型把同一张脸复制 7 份（用户实测 front-full.v2.png 一眼假）。
                            # 现在：服制必须统一，但每个人的脸/年龄/发型/身材必须不同。
                            _stale = any(k in _id_en.lower() for k in
                                         ("identically dressed", "same hairstyle", "no single hero"))
                            if "group of" not in _id_en.lower() or _stale:
                                _id_block["en"] = (
                                    f"a disciplined group of 6 to 8 members of the same unit "
                                    f"({_id_en or char_name}), standing shoulder to shoulder, "
                                    f"wearing the IDENTICAL sect uniform and color palette, "
                                    f"but every member is a clearly DIFFERENT individual: distinct "
                                    f"face shapes and facial features, different ages from early "
                                    f"twenties to late forties, different hairstyles and hair "
                                    f"lengths, different heights and builds. Absolutely NO cloned "
                                    f"or repeated faces, NO copy-pasted identical person, "
                                    f"NO single hero figure in focus")
                            if "群" not in _id_tx or _stale:
                                _id_block["text"] = (
                                    f"同一支队伍中 6-8 名成员并列而立（{_id_tx or char_name}），"
                                    f"同款服制、同色系，但每人面貌、年龄、发型、高矮胖瘦各不相同，"
                                    f"严禁同一张脸复制多份，画面不以某一人为主角")
                        steps.append({"name": f"⑥群体-{char_name}", "status": "ok",
                                      "stdout": "识别为群体角色：出群像、跳过十视图（对一群人生成表情九宫格无意义）"})
                        _notify()
                    # 取消检查点（内联校验前）：已取消则不再执行本角色的服化道校验，直接跳出循环
                    if ctx.is_cancelled():
                        steps.append({"name": f"③角色生成已取消-{char_name}", "status": "cancelled",
                                      "stdout": "取消请求已生效，跳过本角色后续步骤"})
                        _notify()
                        break
                    # 服化道闸门：拦现代/西式元素（无袖紧身、系带皮靴、拉链、战术装备…）
                    # 服化道闸门会调 LLM 改写越界项（单角色常 10–40s）。先挂 running 步骤覆盖这段，
                    # 否则期间 steps 里没有任何 running 项 → 前端一直显示「启动中…」，
                    # 用户以为任务卡死（实际后端正在调 LLM 网关）。收尾必须落到 ok/warn，
                    # 不能留在 running，否则前端会永远显示「正在执行」。
                    _cs_step = {"name": f"⑥服化道校验-{char_name}", "status": "running",
                                "started_at": time.strftime("%Y-%m-%d %H:%M:%S")}
                    steps.append(_cs_step)
                    _notify()
                    try:
                        _c_ok, _c_note = _repair_intake_costume(intake, bible, cfg, llm_spec, char_name)
                        _cs_step["status"] = "ok" if _c_ok else "warn"
                        _cs_step["stdout"] = _c_note or "无需改写"
                        _cs_step["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                        _notify()
                    except Exception as e:
                        _cs_step["status"] = "warn"
                        _cs_step["stderr"] = str(e)[:160]
                        _cs_step["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                        _notify()
                    _strip_cjk_from_en(intake)  # 兜底：清掉英文穿搭字段残留的中日韩字符，避免③圣经卡 new 校验失败→asset.json 缺失
                    # 清中文会把「本来就是纯中文的 en」清成空串 → new 报「outfit.bottom 缺英文」
                    # → 不写 asset.json → 后面 gen / 十视图 / 补跑全部 ENOENT
                    # （执法长老 7 连 warn 的根因）。清空之后必须立刻补英文兜底，顺序不能反。
                    _ensure_en_text(intake)
                    # P0 锚点串：40–80 字 / 四槽位 / 恰好三处面部特征 / 禁高频无效词。
                    # 只新增 anchorSlots / anchor / anchorVersion 三个字段，英文 en 出图提示词
                    # 一个字不动（中文锚点绝不进英文提示词，避免两段描述打架）。
                    # 修复端是确定性幂等的，跑在写盘之前；旧 run 不追溯修改。
                    try:
                        intake, _anchor_changes = _repair_cast_anchor(intake, char_name)
                        if _anchor_changes:
                            steps.append({"name": f"⑥锚点串-{char_name}", "status": "ok",
                                          "stdout": f"{len(_anchor_changes)} 处：" + "；".join(_anchor_changes[:5])})
                            _notify()
                    except Exception as e:
                        steps.append({"name": f"⑥锚点串-{char_name}", "status": "warn",
                                      "stderr": f"锚点串修复失败（不阻断出图）：{str(e)[:140]}"})
                        _notify()
                    intake_file.write_text(json.dumps(intake, ensure_ascii=False, indent=2), encoding="utf-8")
                    env["AGNES_API_KEY"] = agnes_pool.pick()
                    # ③圣经卡 = 用 intake 建/更新 asset.json（图的元数据来源）。
                    # 显式重跑 ⑥（assets_chars 被点名）时传 --force：用新 intake 重建元数据，
                    # 让改动后的设定（服化道校验/权威设定/LLM 推断）真正进 asset.json，
                    # 下游 gen 用新提示词重出图 → 解决「改了设定重跑图片不变」。
                    # 普通重启顺带跑到的（stage 未被点名）则不强制，保留已有资产与手动编辑。
                    _new_args = [NODE, str(SKILLS_DIR / "character-refs" / "scripts" / "character-refs.mjs"),
                                 "new", str(intake_file), "--out", str(cast_dir), "--look", look]
                    if _stage_requested("assets_chars"):
                        _new_args.append("--force")
                    run(f"③圣经卡-{char_name}", _new_args, strict=False)
                    # 出图：先生成锚点+第二档（front-full/face-front/side-full/back-full），
                    # 十视图圣经卡依赖锚点，必须在锚点就绪后再出，否则会报“还没有锚点”。
                    # 出图逐视图分步跑：一次 gen 出 4 张时，任一视图卡住（或 agnes 排队重试）
                    # 就会把整步拖到超时，且进度完全不可见。拆开后每步一张图、独立超时预算。
                    mjs = str(SKILLS_DIR / "character-refs" / "scripts" / "character-refs.mjs")
                    asset_path = str(cast_dir / _safe_name(char_name) / "asset.json")
                    # side-full / back-full 只用于角色卡页面的「转身展示」那一排图，
                    # 分镜与视频都不消费它们（ten-view 只依赖 front-full + face-front）。
                    # 默认跳过省 2 次出图；需要时在 config.json 设 character_full_turn_views: true。
                    # 用本次任务的配置快照（cfg）而不是重新读盘：既省一次 IO，
                    # 也避免「运行途中改了 config.json → 同批次角色表现不一致」。
                    turn_views = ("side-full", "back-full") if cfg.get("character_full_turn_views") else ()
                    for view in ("front-full", "face-front", *turn_views):
                        env["AGNES_API_KEY"] = agnes_pool.pick()  # 仍保留：profile=agnes 时 single 走此 key；media-gateway 等由脚本自行按 profile 解析
                        # ⑥ 正/侧脸出图也走配置模型（image_profile）：--profile 透传，与 gen-studio（十视图）同源
                        _img(f"③gen-{char_name}({view})", [NODE, mjs, "gen", asset_path, view, "--profile", img_profile],
                             timeout=900)
                    env["AGNES_API_KEY"] = agnes_pool.pick()
                    # 十视图参考图模式透传给 character-refs（TEN_VIEW_REFS 环境变量优先于 skill 自己的配置）
                    env["TEN_VIEW_REFS"] = str(cfg.get("ten_view_refs") or "both")
                    # direct 内部子模式优先级透传（studio_direct.py 读 env 作兜底）；
                    # composite 模式不消费此项，注入也无害，故不分支。
                    env["TEN_VIEW_DIRECT_PRIORITY"] = _tv_priority
                    # 十视图走「成功逻辑版」gen-studio（分格生成+代码拼贴+锚图驱动；右区六格统一正面只换表情）。
                    # 出图引擎跟随当前 image_profile（前端选的）：--profile 透传给 studio_tenview.py，
                    # 它按 profile 走对应 API（agnes / ark 火山 / openai / comfyui_local），成功逻辑引擎无关。
                    # 旧版为单图一次性生成（gen ten-view）；若 gen-studio 不可用（缺 studio_tenview.py
                    # 或该 profile 无 key），自动回退旧的 gen ten-view。
                    _studio_tv = SKILLS_DIR / "character-refs" / "scripts" / "studio_tenview.py"
                    # 该 image_profile 是否有可用 key。comfyui_local 免 key，但**必须 8188 真的在跑**：
                    # 以前只凭 profile 名就放行，服务没起时仍白烧一整轮 ⑥ 出图才失败。
                    _img_ok = bool(agnes_pool) or bool(os.environ.get("AGNES_API_KEY"))
                    if img_profile == "comfyui_local":
                        _comfy_ok, _comfy_why = comfy_local_ready(timeout=3)
                        _img_ok = _comfy_ok
                        if not _comfy_ok:
                            steps.append({"name": "⑥出图引擎自检", "status": "warn",
                                          "stdout": "%s；⑥ 回退旧 ten-view，不白烧 15 张出图" % _comfy_why})
                            _notify()
                    if is_group:
                        # 群体角色：不画十视图（对某一个人的六种表情对群体无意义，还会白烧 15 张图）。
                        # 改为生成 N 个面貌各异的成员定妆图，再**合成成单张**带编号 contact sheet
                        # （mob-sheet.v1.png）——参考图有硬上限（Qwen 工作流最多 3 张/镜头），
                        # 群演只占 1 张额度；差异靠 sheet 编号 + 关键帧按镜头哈希指定「本镜第 k 张脸为主」。
                        _gen_mob_members(cast_dir, char_name, asset_path, mjs, agnes_pool, env, run, cfg, steps, _notify)
                        steps.append({"name": f"③ten-view-{char_name}", "status": "skip",
                                      "stdout": "群体角色不需要十视图：改用单张成员表 mob-sheet 作参考图（仅占 1 张额度）"})
                        _notify()
                    elif _studio_tv.exists() and _img_ok:
                        # 仍保留 agnes key 兜底（studio_tenview.py 回退 agnes 时需要）
                        env["AGNES_API_KEY"] = agnes_pool.pick()
                        # 显式重跑 ⑥（assets_chars 被点名）时传 --force：重出全部十视图格子
                        # （含表情区 expr1-6 / 左区 / 微距），解决「改了设定或旧图错，重跑 ⑥ 但
                        # 格子已被差量跳过 → 表情区域还是原来的错图」。普通重启顺带跑到则不加，
                        # 保留已有成卡（避免无谓重出）。
                        _tv_args = [NODE, mjs, _tv_cmd, asset_path, "--profile", img_profile]
                        # ⑥ composite 分格并发数（从 config 读，默认 3 零扰动）；
                        # gen-studio 直接消费，gen-direct 整卡不消费但接受该参数以透传给回退 composite。
                        _tv_args += ["--concurrency", str(_tv_conc)]
                        if _stage_requested("assets_chars"):
                            _tv_args.append("--force")
                        # 退出码 3 = 网关 202 已受理（direct 整卡在队列里），**不是失败**。
                        # 这条纠正已收进 _img()：先纠成 ok 再喂熔断器，免得异步受理把闸门误开。
                        _img(f"③ten-view-{char_name}", _tv_args, timeout=2400)
                        # 异步收口：等本角色被 202 的格子落盘 → 重跑同命令（已有格 skip，重拼贴）
                        # direct 例外：整卡不能重跑（恒重出），只做 --settle 后处理。
                        _tenview_async_settle(output_path, _safe_name(char_name), _tv_args,
                                              run, steps, _notify,
                                              job_id=getattr(ctx, "job_id", "") or "",
                                              direct=(_tv_cmd == "gen-direct"),
                                              asset_path=asset_path)
                    else:
                        # 回退：直接 gen ten-view（让模型一次生成完整十视图，预算给到 1800s）
                        _img(f"③ten-view-{char_name}", [NODE, mjs, "gen", asset_path, "ten-view"],
                             timeout=1800)
                    env.pop("TEN_VIEW_REFS", None)
                    env.pop("TEN_VIEW_DIRECT_PRIORITY", None)
                    # ⑥ 失败补跑：agnes 偶发 503（image queue is full），gen 内部重试耗尽仍可能缺图。
                    # 检测本角色必需视图是否齐全，缺失则退避后补跑。
                    # 【重要】ten-view 的补跑必须走 gen-studio（分格生成：只补缺失格 → 重新拼贴），
                    # 绝不能用旧 gen ten-view（模型一次画整张卡）覆盖 —— 实测（c0601fc2/执法长老）：
                    # expr4 缺格 → 拼贴跳过 → 补跑用 gen ten-view 画了两遍整张卡，扭头背面/红脸/换人全出来。
                    # 另：旧逻辑 for 循环 + if 会把 ten-view 补跑跑两遍（v1/v2 双版本），已合并为一次。
                    # 群体角色只要求 front-full（群像），不追十视图，否则会陷入永远补不齐的补跑循环。
                    _req_views = ["front-full", "face-front"] if is_group else \
                        ["front-full", "face-front", "ten-view"]
                    _missing = [v for v in _req_views
                                if not (cast_dir / _safe_name(char_name) / "default" / f"{v}.v1.png").exists()]
                    if _missing:
                        env["AGNES_API_KEY"] = agnes_pool.pick()
                        time.sleep(30)
                        # 先补 front-full / face-front（锚点与参照，studio 拼贴依赖它们）
                        for _v in ("front-full", "face-front"):
                            if _v in _missing:
                                env["AGNES_API_KEY"] = agnes_pool.pick()
                                _img(f"③补跑-{char_name}({_v})", [NODE, mjs, "gen", asset_path, _v, "--profile", img_profile],
                                     timeout=900)
                        if "ten-view" in _missing or "face-front" in _missing:
                            env["AGNES_API_KEY"] = agnes_pool.pick()
                            env["TEN_VIEW_REFS"] = str(cfg.get("ten_view_refs") or "both")
                            env["TEN_VIEW_DIRECT_PRIORITY"] = _tv_priority
                            time.sleep(20)
                            if _studio_tv.exists() and _img_ok:
                                # gen-studio 不带 --force：已有格全部 skip，只画缺失格，最后重拼成卡。
                                # direct 模式下这里走 gen-direct：整卡重出（无分格概念，脚本内部按
                                # ten_view_direct_priority 排的子模式顺序尝试→回退 composite），
                                # 补跑检测仍只看 ten-view.v1.png。
                                _rerun_args = [NODE, mjs, _tv_cmd, asset_path, "--profile", img_profile,
                                               "--concurrency", str(_tv_conc)]
                                _img(f"③补跑-{char_name}(ten-view·{'direct' if _tv_mode == 'direct' else 'studio'})",
                                     _rerun_args, timeout=2400)
                                # 补跑同样可能撞上 202（网关已受理、图在队列里）：_img 已把
                                # 「退出码 3」纠成 ok 并打上 async 标记，这里只顺着做一次收口等待 ——
                                # 否则下面的「补跑后仍缺 ten-view」硬门会误报 error。
                                if (steps and steps[-1].get("status") == "ok"
                                        and steps[-1].get("async")):
                                    _tenview_async_settle(
                                        output_path, _safe_name(char_name), _rerun_args,
                                        run, steps, _notify,
                                        job_id=getattr(ctx, "job_id", "") or "",
                                        direct=(_tv_cmd == "gen-direct"),
                                        asset_path=asset_path)
                            else:
                                # studio 不可用才退回旧单图生成（只跑一次）
                                _img(f"③补跑-{char_name}(ten-view)", [NODE, mjs, "gen", asset_path, "ten-view"],
                                     timeout=1800)
                            env.pop("TEN_VIEW_REFS", None)
                            env.pop("TEN_VIEW_DIRECT_PRIORITY", None)
                        # 【硬门】补跑后仍缺 ten-view：生成本角色 error 步骤并登记 ctx.tv_incomplete。
                        # 下游关键帧会读取该集合并在汇总时告警（详见 _S11_keyframes）。
                        # 不阻断任务——429 瞬时抖动不应废掉整 run；但必须让下游感知风险。
                        _tv_fp = cast_dir / _safe_name(char_name) / "default" / "ten-view.v1.png"
                        if not _tv_fp.exists():
                            steps.append({
                                "name": f"③十视图补跑后自检-{char_name}",
                                "status": "error",
                                "stderr": (
                                    "十视图 ten-view.v1.png 未生成（direct 两子模式均失败且 composite 素材不齐），"
                                    "关键帧将跳过本角色参考图注入，下游一致性受损"
                                )
                            })
                            _notify()
                            ctx.tv_incomplete.add(char_name)
                # meta 回写：循环结束后统一跑一次（避免每角色重复整份 cast.json 读写）。
                # 把各角色 ten-view 的 version/ok/mode 回写进 cast.json，供下游质检/报告/续跑断点消费。
                _write_tv_meta_to_cast(cast_dir, cast_file, cast_data)
            except Exception as e:
                steps.append({"name": "③圣经卡", "status": "skip", "stderr": str(e)[:200]})
                _notify()

    else:
        _stage_skip("③圣经卡", "assets_chars")

    ctx.cast_dir = cast_dir


def _S10_storyboard(ctx):
    NODE = ctx.NODE
    _notify = ctx.notify
    _stage_on = ctx.stage_on
    _stage_requested = ctx.stage_requested
    _stage_skip = ctx.stage_skip
    art_file = ctx.art_file
    bible = ctx.bible
    board_file = ctx.board_file
    cast_dir = ctx.cast_dir
    cast_file = ctx.cast_file
    cfg = ctx.cfg
    episodes_n = ctx.episodes_n
    llm_spec = ctx.llm_spec
    outline_file = ctx.outline_file
    output_path = ctx.output_path
    resume = ctx.resume
    run = ctx.run
    script_file = ctx.script_file
    seg_duration = ctx.seg_duration
    staging_file = ctx.staging_file
    steps = ctx.steps
    if _stage_on("storyboard"):
        # ⑦ storyboard：seed 直接产出 board.json；若已生成圣经卡则注入 --char-refs
        board_file = output_path / "storyboard" / "board.json"
        # 画幅：分镜是整条链的源头，⑦ 定 16:9 还是 9:16，⑧ 关键帧尺寸、⑨ 视频
        # aspect_ratio、⑫ 画幅核对全跟着它走。缺省 16:9（老配置零变动）。
        try:
            import aspect_util as _AU
            _sb_aspect = _AU.norm(cfg.get("aspect_ratio") or "16:9")
        except Exception:
            _sb_aspect = "16:9"
        sb_args = [NODE, str(SKILLS_DIR / "novel-storyboard" / "scripts" / "novel-storyboard.mjs"), "seed", str(script_file), "--staging", str(staging_file), "--aspect", _sb_aspect, "--eps", f"1-{episodes_n}", "--outline", str(outline_file), "--art", str(art_file), "--cast", str(cast_file)]
        if cast_dir.exists():
            sb_args += ["--char-refs", str(cast_dir)]
        # 画幅变更标记（2026-12-18）：⑦ 会把 board.json 整个重写成新画幅，而 ⑧ 的关键帧、
        # ⑨ 的段视频还在旧画幅上。⑨ 默认「已有非空 mp4 就沿用」，不标出来的后果是
        # 「竖屏分镜 + 横屏段视频」混进同一条片子：上下黑边、人物被裁，还查不出是哪一步。
        # 这里只写一个事实（from/to），是否强制重出由 ⑨ 读标记决定，跑完全量重出后清掉。
        try:
            _prev_aspect = ""
            if board_file.exists():
                _prev_aspect = str(json.loads(
                    board_file.read_text(encoding="utf-8")).get("aspectRatio") or "")
        except Exception:
            _prev_aspect = ""
        _should_reseed = not (resume and not _stage_requested("storyboard") and board_file.exists())
        if _should_reseed and _prev_aspect and _prev_aspect != _sb_aspect:
            try:
                (output_path / "storyboard").mkdir(parents=True, exist_ok=True)
                (output_path / "storyboard" / "aspect-changed.json").write_text(
                    json.dumps({"from": _prev_aspect, "to": _sb_aspect,
                                "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                                "note": "⑦ 重切画幅：旧关键帧/段视频不可沿用"},
                               ensure_ascii=False, indent=2), encoding="utf-8")
                steps.append({"name": "⑦画幅变更", "status": "warn",
                              "stdout": "%s → %s：⑦ 会重写分镜，⑨ 将强制重出全部段视频"
                                        "（旧画幅片段不再沿用）" % (_prev_aspect, _sb_aspect)})
                ctx.warnings.append("画幅变更 %s → %s：旧关键帧/段视频作废，⑨ 全量重出"
                                    % (_prev_aspect, _sb_aspect))
                _notify()
            except Exception as _e:
                steps.append({"name": "⑦画幅变更", "status": "warn",
                              "stderr": "标记写入失败（不影响重切）：%s" % str(_e)[:120]})
        if resume and not _stage_requested("storyboard") and board_file.exists():
            steps.append({"name": "⑦分镜(沿用)", "status": "skip",
                          "stdout": "board.json 已存在（重启续跑跳过）"})
            _notify()
        else:
            run("⑦分镜", sb_args, out_file=str(board_file))
            # ⑦ 切镜：把 seed 骨架交给 LLM 切成 segments/cuts，再确定性构造 h3Prompt 并跑 validate 闭环
            _generate_storyboard_agnes(str(script_file), str(outline_file), str(cast_file), str(art_file),
                                       str(board_file), cfg, llm_spec, steps, _notify, seg_duration=seg_duration,
                                       bible=bible)

    else:
        _stage_skip("⑦分镜", "storyboard")

    # 分镜.md 单向导出：⑨ 开工前就要能读到人审版，所以放在 ⑦ 末尾而不是 ⑩。
    # 只写 storyboard/分镜.md，不读回、不改 board.json；失败只 warn，不阻断。
    try:
        _exp_md = SCRIPTS_DIR / "export_board_md.py"
        if _exp_md.exists() and Path(board_file).exists():
            run("⑦分镜表导出", [sys.executable, str(_exp_md),
                             "--run", str(Path(board_file).parent.parent)],
                strict=False, timeout=120)
        else:
            steps.append({"name": "⑦分镜表导出", "status": "skip",
                          "stderr": "export_board_md.py 或 board.json 不存在，跳过"})
            _notify()
    except Exception as _e:
        steps.append({"name": "⑦分镜表导出", "status": "warn",
                      "stderr": "导出失败（不阻断）：%s" % str(_e)[:120]})
        _notify()

    ctx.board_file = board_file


def _collect_missing_refs(frames_dir):
    """汇总关键帧 manifest 里的「缺参考图」告警（_missingRefs）。

    数据源：agnes_keyframes.py 在每集 frames/E##/manifest.json 里写的 _missingRefs
    {missingCharRefs: {角色名: 镜数}, missingSceneRefs: {场景名: 镜数}}。
    同名角色跨集累加。返回 {"chars": {...}, "scenes": {...}}，全空则返回 {}。
    """
    out = {"chars": {}, "scenes": {}}
    try:
        frames_dir = Path(frames_dir)
        if not frames_dir.exists():
            return {}
        for mf in sorted(frames_dir.glob("E*/manifest.json")):
            try:
                data = json.loads(mf.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not isinstance(data, dict):
                continue
            mr = data.get("_missingRefs")
            if not isinstance(mr, dict):
                continue
            for src, dst in (("missingCharRefs", "chars"), ("missingSceneRefs", "scenes")):
                for nm, cnt in (mr.get(src) or {}).items():
                    try:
                        c = int(cnt)
                    except (TypeError, ValueError):
                        c = 1
                    out[dst][str(nm)] = out[dst].get(str(nm), 0) + c
    except Exception as e:
        sys.stderr.write("[keyframes] 缺参考图汇总失败：%s\n" % e)
        return {}
    if not out["chars"] and not out["scenes"]:
        return {}
    return out


def _make_animatic(output_path, steps, notify, env, job_id, tag="⑧后"):
    """⑧ 出完首帧顺手拼一条分镜动态预览（Animatic）。

    为什么放在 ⑧ 之后、⑨ 之前：⑨ 一开烧就是上百段视频、几十上百元额度，
    而「这 90 秒节奏对不对、钩子有没有落在前 3 秒」此前只能盯着静态首帧脑补。
    Animatic 用已落盘的逐镜首帧 + 分镜秒数拼成无声片（10 集约 1 分钟、零模型调用），
    节奏不对就在这一刻重切分镜，而不是等视频全出完再返工。

    失败只记 warn，绝不阻断主链路；用户取消照常向上抛。
    """
    import time as _t
    t0 = _t.time()
    try:
        r = run_checked(job_id,
                        [sys.executable, str(PROJECT_ROOT / "scripts" / "animatic.py"),
                         str(output_path), "--audio"],
                        timeout=1800, cwd=str(PROJECT_ROOT))
        if r.returncode != 0:
            raise RuntimeError(((r.stderr or r.stdout or "").strip()[-300:]) or "退出码非 0")
        idx = Path(output_path) / "animatic" / "index.html"
        if not idx.is_file():
            raise RuntimeError("未生成 animatic/index.html")
        _n = 0
        try:
            _aj = json.loads((Path(output_path) / "animatic" / "animatic.json")
                             .read_text(encoding="utf-8"))
            _n = int(_aj.get("ok_count") or 0)
        except Exception:
            _n = 0
        steps.append({"name": "⑧后动态预览（Animatic）", "status": "ok",
                      "stdout": "%d 集预览片已生成（%.0fs）→ animatic/index.html"
                                % (_n, _t.time() - t0)})
    except _PipelineCancelled:
        raise
    except Exception as e:
        steps.append({"name": "⑧后动态预览（Animatic）", "status": "warn",
                      "stderr": "预览片未生成（不影响后续，可稍后在详情页手动生成）：%s"
                                % str(e)[:300]})
    notify()


def _S11_keyframes(ctx):
    _notify = ctx.notify
    _stage_on = ctx.stage_on
    _stage_skip = ctx.stage_skip
    agnes_pool = ctx.agnes_pool
    board_file = ctx.board_file
    cast_dir = ctx.cast_dir
    cfg = ctx.cfg
    env = ctx.env
    has_agnes = ctx.has_agnes
    job_id = ctx.job_id
    output_path = ctx.output_path
    steps = ctx.steps
    if _stage_on("keyframes"):
        # ⑧关键帧（图片）：独立于视频，skip_video 也生成（分镜参考图，非成片）
        if has_agnes:
            _generate_keyframes(str(board_file), cast_dir, output_path / "scene-props",
                                output_path / "frames", cfg, agnes_pool, env, steps, _notify, job_id=job_id)
            # 【十视图缺失下浮告警】⑥ 补跑后仍缺 ten-view 的角色登记在 ctx.tv_incomplete，
            # 这里显式在关键帧步骤后告警一次——下游漂移检测只比对「已有的」圣经卡，
            # 缺参考图的角色不会被它发现，必须在关键帧这一层把风险说清楚。
            _tv_missing = sorted(getattr(ctx, "tv_incomplete", None) or [])
            if _tv_missing:
                steps.append({
                    "name": "⑧关键帧(十视图缺失影响)",
                    "status": "warn",
                    "stderr": ("以下角色缺十视图圣经卡，其镜头未受身份约束，跨镜头一致性存疑："
                               + "、".join(_tv_missing)
                               + "。建议补出十视图后重跑本集关键帧。")
                })
                _notify()
            # 【缺参考图上浮】关键帧脚本把「角色定妆照缺失 / 场景图缺失」写进
            # frames/E*/manifest.json 的 _missingRefs，这里汇总成一条告警步骤，
            # 避免告警只躺在 stdout 里看不见。
            _mf = _collect_missing_refs(output_path / "frames")
            if _mf:
                parts = []
                for nm, cnt in _mf["chars"].items():
                    parts.append("角色「%s」缺定妆参考图(%d 镜)" % (nm, cnt))
                for nm, cnt in _mf["scenes"].items():
                    parts.append("场景「%s」缺场景参考图(%d 镜)" % (nm, cnt))
                steps.append({
                    "name": "⑧关键帧(缺参考图告警)",
                    "status": "warn",
                    "stderr": ("；".join(parts)
                               + "。这些镜头身份/场景不受约束，跨镜头一致性无法保证；"
                                 "请补齐对应资产后重跑本集。")
                })
                _notify()
            _render_run_reports(output_path, steps, tag="⑧报告·补渲染（关键帧后）", env=env, job_id=job_id)
            # 首帧齐了就地拼动态预览：花 1 分钟换「烧 ⑨ 之前先看一遍节奏」。
            _make_animatic(output_path, steps, _notify, env, job_id)

    else:
        _stage_skip("⑧关键帧", "keyframes")


def _S12_report(ctx):
    env = ctx.env
    job_id = ctx.job_id
    output_path = ctx.output_path
    steps = ctx.steps
    # ⑧ report：分镜 + 角色 + 美术 + 站位四份报告（cwd=run 目录，图相对路径才对）
    _render_run_reports(output_path, steps, tag="⑧报告", env=env, job_id=job_id)


def _S13_videos(ctx):
    _notify = ctx.notify
    _stage_on = ctx.stage_on
    _stage_skip = ctx.stage_skip
    board_file = ctx.board_file
    cast_dir = ctx.cast_dir
    cfg = ctx.cfg
    env = ctx.env
    has_vid = ctx.has_vid
    job_id = ctx.job_id
    output_path = ctx.output_path
    script_file = ctx.script_file
    steps = ctx.steps
    vid_fb = ctx.vid_fb
    vid_profile = ctx.vid_profile
    if _stage_on("videos"):
        if getattr(ctx, "qc_blocked", False):
            steps.append({"name": "⑨视频(QC阻断)", "status": "skip",
                          "stderr": "⑩ 漂移检测复检后仍有未通过帧且 qc_fail_action=block，本步未执行"})
            _notify()
            return
        # ⑨ 视频生成（按配置的视频 profile 多 key 随机；默认 agnes）
        # 抽出为独立函数，供全量重跑与「单集重跑」共用
        if has_vid:
            generate_videos_for_board(str(board_file), output_path / "frames", str(script_file),
                                      cast_dir, cfg, vid_profile, env, steps, _notify,
                                      vid_fb=vid_fb, only_eps=None, job_id=job_id)
            # 关键帧/视频落地后补渲染全部报告，把「未生成」占位换成真图
            if (output_path / "frames").exists() and any((output_path / "frames").glob("*/*.png")):
                _render_run_reports(output_path, steps, tag="⑧报告·补渲染（出图后）", env=env, job_id=job_id)

    else:
        _stage_skip("⑨视频", "videos")


def _S14_concat(ctx):
    _notify = ctx.notify
    _stage_on = ctx.stage_on
    _stage_skip = ctx.stage_skip
    board_file = ctx.board_file
    cfg = ctx.cfg
    has_vid = ctx.has_vid
    job_id = ctx.job_id
    output_path = ctx.output_path
    steps = ctx.steps
    if _stage_on("concat"):
        if getattr(ctx, "qc_blocked", False):
            steps.append({"name": "⑪合集(QC阻断)", "status": "skip",
                          "stderr": "⑩ 漂移检测复检后仍有未通过帧且 qc_fail_action=block，本步未执行"})
            _notify()
            return
        # ⑪ 合集视频：把每集的 segment 视频拼成一条完整 mp4（frames/episodes/E0x.mp4 + 播放页）
        _check_cancelled(job_id or _current_job_id(), "⑪合集视频")
        if has_vid:
            concatenate_episode_videos(str(board_file), output_path / "frames", cfg, steps, _notify)
            # 合集视频落地后补渲染汇总报告：report.html 的「合集视频」面板读 frames/episodes.json，
            # 而它此时才刚生成（⑧报告 渲染时还没有它）；补渲染一次让视频面板带上数据。
            _render_run_reports(output_path, steps, tag="⑧报告·补渲染（合集后）",
                                env=ctx.env, job_id=job_id)

    else:
        _stage_skip("⑪合集", "concat")


def _S15_qc(ctx):
    NODE = ctx.NODE
    _notify = ctx.notify
    _stage_on = ctx.stage_on
    _stage_skip = ctx.stage_skip
    cast_dir = ctx.cast_dir
    cfg = ctx.cfg
    env = ctx.env
    job_id = ctx.job_id
    output_path = ctx.output_path
    run = ctx.run
    steps = ctx.steps
    if _stage_on("qc"):
        _check_cancelled(job_id or _current_job_id(), "⑩漂移检测")
        # ⑩ 漂移检测：复用「多模型配置中心」的 vision_profile（默认回退 llm_profile → agnes）。
        # 不再硬绑 agnes——可在配置中心「模型选择」里把漂移检测单独指定到任意 OpenAI 兼容视觉模型。
        # 本函数内没有现成的 frames 变量，
        # 之前误用 frames_dir（那是 generate_videos_for_board 的入参名）→ 走到这里必 NameError。
        frames = output_path / "frames"
        # ⑩ 走整条视觉后端链（配置页「故障转移 → 漂移检测」的顺序）；
        # vision_spec 仍是链首，用于兼容原有的 CQ_API_* 与单任务覆盖逻辑。
        vision_specs = _vision_specs()
        vision_spec = vision_specs[0] if vision_specs else _vision_spec()
        # ⑩ 的真实依赖：⑧ 关键帧分集 manifest + ③ 十视图身份圣经卡。
        # 旧版拿 ⑨ export 产出的 seedance-manifest.json 当「存在性开关」，
        # 把 QC 硬绑在视频/合集之后；现在按真实依赖判定，⑩ 已前移到 ⑧ 之后。
        qc_map, total_checks = build_qc_manifest(frames)
        cards_ready = bool(cast_dir.exists() and any(cast_dir.glob("*/default/ten-view.v*.png")))
        qc_ready = bool(vision_spec and not cfg.get("skip_drift_qc", False) and qc_map and cards_ready)
        if qc_ready:
            qc_script = SKILLS_DIR / "character-qc" / "scripts" / "character-qc.mjs"
            qc_results = output_path / "qc-results.json"
            qc_manifest_path = frames / "qc-manifest.json"
            qc_manifest_path.write_text(json.dumps(qc_map, ensure_ascii=False, indent=1), encoding="utf-8")
            qc_args = [NODE, str(qc_script), "scan", str(frames),
                       "--manifest", str(qc_manifest_path), "--manifest-only",
                       "--out", str(qc_results)]
            if cast_dir.exists():
                qc_args += ["--char-refs", str(cast_dir)]
            # 串行 vision 比对每组 15~60s，固定 300s 看门狗必杀 → 按任务规模动态算超时。
            drift_conc = max(1, int(cfg.get("drift_qc_concurrency", 3)))
            per_check = max(10, int(cfg.get("drift_qc_per_check_timeout", 60)))
            drift_timeout = int(cfg.get("drift_qc_timeout") or max(900, (total_checks or 40) * per_check // drift_conc + 300))
            # 只有当「连续这么久没有新结果」才判超时：VLM 偶发慢到 300s/组时，
            # 固定 3810s 预算会把还在前进的扫描误杀。每次 done 前进都会重置截止时间。
            idle_timeout = max(60, int(cfg.get("drift_qc_idle_timeout", 900)))
            qc_args += ["--concurrency", str(drift_conc)]
            # 上次被超时/用户中断时 .complete 标记不存在、结果文件是半截的：接着跑，不重烧。
            qc_done_marker = qc_results.parent / (qc_results.name + ".complete")
            _resume = bool(qc_results.exists() and not qc_done_marker.exists())
            if _resume:
                qc_args += ["--resume"]
            # 接通 vision 后端：按配置页「故障转移 → 漂移检测」的顺序把整条链注入，
            # backends.mjs 会在主模型失败时自动切下一个（旧版只写死单个 CQ_API_*）。
            # backends.mjs 只认 CQ_* 环境变量；drift_qc_api_base/model 仍可作单任务覆盖，
            # 一旦显式覆盖就不启用链，避免用户指定的后端被悄悄换掉。
            override_base = cfg.get("drift_qc_api_base")
            override_model = cfg.get("drift_qc_model")
            env["CQ_API_BASE"] = str(override_base or _vision_chat_base(vision_spec))
            env["CQ_API_MODEL"] = str(override_model or vision_spec["model_id"])
            env["CQ_API_KEY"] = vision_spec["pool"].pick()
            if not (override_base or override_model) and len(vision_specs) > 1:
                env["CQ_BACKENDS"] = json.dumps([
                    {"label": sp["name"], "baseUrl": _vision_chat_base(sp),
                     "model": sp["model_id"], "key": sp["pool"].pick()}
                    for sp in vision_specs
                ], ensure_ascii=False)
                chain_txt = " → ".join(sp["name"] for sp in vision_specs)
            else:
                env.pop("CQ_BACKENDS", None)
                chain_txt = vision_spec["name"]
            # progress_label 让 run_checked 逐行读 character-qc.mjs 的 "[done/total]" 行，
            # 实时回填 job["progress"]（百分比 + ETA）给前端进度条；不影响 stdout 落盘。
            qc_out = run("⑩漂移检测", qc_args, timeout=drift_timeout,
                         progress_label="⑩漂移检测",
                         progress_idle_timeout=idle_timeout)
            steps[-1]["stdout"] = (steps[-1].get("stdout") or "") + (
                f"\n（后端 {chain_txt} / 初始预算 {drift_timeout}s：{total_checks or '?'} 组比对 ÷ 并发 "
                f"{drift_conc} × {per_check}s/组 + 冗余；每完成一组续期 {idle_timeout}s"
                + ("；上次未完成，已续跑" if _resume else "") + "）")
            if qc_out is None or not qc_results.exists():
                # 旧版超时后继续跑四层/结论并标 ok：qc-results.json 根本不存在，
                # 等于把「没检」报成「检过没问题」，报告步骤再跟着报缺文件。
                _why = "漂移检测超时/失败，没有可用的 qc-results.json"
                for _nm in ("⑩QC四层验收", "⑩QC结论", "⑩QC报告"):
                    steps.append({"name": _nm, "status": "skip", "stderr": _why})
                ctx.qc_state = {}
                ctx.qc_blocked = False
                ctx.warnings.append("⑩漂移检测未完成：" + _why +
                                    "；已落盘的结果会保留，重跑本步自动续检")
                _notify()
                _render_run_reports(output_path, steps, tag="⑧报告·QC未完成补渲染",
                                    env=env, job_id=job_id)
                return
            # ── 闭环 A：fail 帧按定妆图重出 → 只复检这些帧 → 合并回主结果 ──
            try:
                regen_rounds = max(0, min(3, int(cfg.get("qc_regen_rounds", 1))))
            except (TypeError, ValueError):
                regen_rounds = 1
            by_frame, fail_frames, warn_frames = parse_qc_results(qc_results)
            regen_total = 0
            _kf = SKILLS_DIR / "character-refs" / "scripts" / "agnes_keyframes.py"
            try:
                _kf_conc = max(1, min(8, int(cfg.get("keyframe_concurrency") or 4)))
            except (TypeError, ValueError):
                _kf_conc = 4
            for _rnd in range(1, regen_rounds + 1):
                if not fail_frames:
                    break
                _plan = plan_regen(fail_frames, frames)
                if not _plan:
                    break
                _check_cancelled(job_id or _current_job_id(), f"⑩QC重出-第{_rnd}轮")
                if not _kf.exists():
                    steps.append({"name": f"⑩QC重出-第{_rnd}轮", "status": "skip",
                                  "stderr": "agnes_keyframes.py 不存在，跳过自动重出"})
                    _notify()
                    break
                for _ep, _specs in _plan.items():
                    _argv = regen_argv(sys.executable, str(_kf), str(ctx.board_file),
                                       str(cast_dir), str(output_path / "scene-props"),
                                       str(frames), _ep, _specs, concurrency=_kf_conc)
                    run(f"⑩QC重出-第{_rnd}轮-E{_ep:02d}", _argv, timeout=1800)
                    regen_total += len(_specs)
                # 只复检重出帧：临时 manifest + --manifest-only，避免把全部帧重新烧一遍
                _rm = frames / f"qc-recheck-manifest-r{_rnd}.json"
                write_recheck_manifest(qc_map, fail_frames, _rm)
                _ro = output_path / f"qc-recheck-r{_rnd}.json"
                _rargv = scan_argv(NODE, str(qc_script), str(frames), str(_rm), str(_ro), drift_conc)
                # scan 必须带 --char-refs，否则 loadBibleCards 为空 → 直接 bad() 退出
                _rargv += ["--char-refs", str(cast_dir)]
                run(f"⑩QC复检-第{_rnd}轮", _rargv,
                    timeout=max(300, len(fail_frames) * per_check // drift_conc + 180))
                merge_results(qc_results, _ro)
                by_frame, fail_frames, warn_frames = parse_qc_results(qc_results)
                steps.append({"name": f"⑩QC闭环-第{_rnd}轮", "status": "ok",
                              "stdout": f"重出 {sum(len(s) for s in _plan.values())} 帧并复检；"
                                        f"剩余未通过 {len(fail_frames)} 帧"})
                _notify()
            if regen_total:
                # 重出后补渲染报告，否则报告里看到的还是旧关键帧缩略图
                _render_run_reports(output_path, steps, tag="⑧报告·QC重出后补渲染",
                                    env=env, job_id=job_id)
            # ── P1 四层验收：L1 硬伤 30 / L2 一致性 30 / L3 连续性 20 / L4 情绪 20 ──
            # 默认只落诊断产物（qc-layers.json + 相邻帧计划），不改 fail/pass、不重出帧、不烧 VLM。
            # cfg.qc_l3_pair_scan=true 时才把相邻帧计划逐对交给 VLM 并回吃结果；
            # cfg.qc_layer_min_score>0 且 qc_fail_action=block 才启用分层硬门禁。
            _layers_path = output_path / "qc-layers.json"
            _pairs_path = output_path / "qc-l3-pairs.json"
            _pairs_result = output_path / "qc-l3-pairs.result.json"
            try:
                _lsummary = _score_layers(str(qc_results), str(frames), str(_layers_path),
                                          pairs_out=str(_pairs_path), manifest=qc_map,
                                          board=str(ctx.board_file))
                if cfg.get("qc_l3_pair_scan") and _pairs_path.exists():
                    run("⑩QC-L3相邻帧成对检查", [NODE, str(qc_script), "pair-scan",
                                            str(_pairs_path), "--frames", str(frames),
                                            "--concurrency", str(drift_conc),
                                            "--out", str(_pairs_result)],
                        strict=False, timeout=max(300, int(_lsummary.get("pairs") or 0) * per_check))
                    if _pairs_result.exists():
                        _lsummary = _score_layers(str(qc_results), str(frames), str(_layers_path),
                                                  pairs_out=str(_pairs_path),
                                                  l3_path=str(_pairs_result), manifest=qc_map,
                                                  board=str(ctx.board_file))
                steps.append({"name": "⑩QC四层验收", "status": "ok",
                              "stdout": _lsummary["text"] + "；产物 qc-layers.json / qc-l3-pairs.json"})
                _notify()
                _lay = json.loads(_layers_path.read_text(encoding="utf-8"))
                _budget = (_lay.get("budget") or {}).get("total")
                if _budget:
                    steps[-1]["stdout"] += f"；抽卡预算 {_budget} 次（单人 3 / 双人 5 / 群像 12 / 大场面 20 / 特写 4）"
                _ld = _layer_decision(_lay, cfg)
                if _ld["block"]:
                    ctx.qc_blocked = True
                    steps.append({"name": "⑩QC分层阻断", "status": "error",
                                  "stderr": _ld["summary"] + "，已阻断 ⑨视频 / ⑪合集"})
                    ctx.warnings.append("⑩QC分层阻断：" + _ld["summary"])
                    _notify()
            except Exception as e:
                steps.append({"name": "⑩QC四层验收", "status": "warn",
                              "stderr": f"分层报告生成失败（不阻断原 QC 结论）：{str(e)[:160]}"})
                _notify()
            # ── 剧集级五维评分 + 台词去 AI 味（2026-12-19，只出报告、不阻断）──
            # 帧级 qc-layers 只能回答「画面有没有硬伤」，回答不了「这一集成不成」。
            # 两个脚本都是零依赖确定性规则，读 script/script.json 写 qc/story-score.json；
            # 失败只记 warn，不改 QC 结论、不参与门禁，16 步顺序与 API 契约不变。
            for _nm, _sc in (("⑩剧集五维评分", "score_story.py"),
                             ("⑩台词去AI味", "humanize_dialogue.py"),
                             ("⑩反派落点检查", "check_villain_beats.py")):
                _sp = SCRIPTS_DIR / _sc
                if not _sp.exists():
                    steps.append({"name": _nm, "status": "skip",
                                  "stderr": f"{_sc} 不存在，跳过"})
                    _notify()
                    continue
                run(_nm, [sys.executable, str(_sp), "--run", str(output_path)],
                    strict=False, timeout=180)
            # ── 闭环 B：门禁决策；block 模式阻断 ⑨/⑪（ctx 同一对象，跨 Step 传递）──
            decision = gate_decision(by_frame, cfg)
            ctx.qc_state = by_frame
            ctx.qc_blocked = bool(decision["block"])
            steps.append({"name": "⑩QC结论",
                          "status": "warn" if fail_frames else "ok",
                          "stdout": f"{decision['summary']}；自动重出 {regen_total} 帧 / "
                                    f"{regen_rounds} 轮；告警 {len(warn_frames)} 帧"})
            _notify()
            if decision["block"]:
                steps.append({"name": "⑩QC阻断", "status": "error",
                              "stderr": "⑩ 复检后仍有未通过帧且 qc_fail_action=block，"
                                        "已阻断 ⑨视频 / ⑪合集；请修关键帧后重跑"})
                ctx.warnings.append("⑩QC阻断：" + decision["summary"])
                _notify()
            run("⑩QC报告", [NODE, str(qc_script), "report", str(qc_results),
                            "--out", str(output_path / "qc-report.html")])
            # ⑩ 是 ⑧报告 之后才跑的：总报告那一轮渲染时 qc-results.json 还不存在。
            # 以前只有「重出过帧」才补渲染，纯 QC 无 fail 帧时总报告永远缺 QC 面板；
            # 这里无条件补一次（幂等，重渲染 7 个面板），把 QC 面板 + 比对图带进总报告。
            _render_run_reports(output_path, steps, tag="⑧报告·QC后补渲染",
                                env=env, job_id=job_id)
        else:
            if cfg.get("skip_drift_qc", False):
                _why = "skip_drift_qc=true，已跳过"
            elif not vision_spec:
                _why = "配置中心没有可用的视觉模型（vision_profile）"
            elif not cards_ready:
                _why = "cast/*/default/ten-view.v*.png 缺失：请先跑 ③圣经卡"
            else:
                _why = "frames/E*/manifest.json 缺失：请先跑 ⑧关键帧（⑩ 不再依赖 ⑨ 的 seedance-manifest）"
            steps.append({"name": "⑩漂移检测", "status": "skip", "stderr": _why})
            _notify()

    else:
        _stage_skip("⑩漂移检测", "qc")


def _final_audio_stats(expected_stems, final_dir):
    """统计 final/ 下预期成片中有音轨的集数。

    返回 ``(total, with_audio, probe_ok)``：
    - total：预期集数（不是目录里所有 mp4，避免旧文件冒充本次结果）
    - with_audio：ffprobe 确认为 audio 流的集数
    - probe_ok：ffprobe 是否可用且所有探测都成功；False 时不能把「无音轨」当结论
    """
    stems = [str(s) for s in expected_stems if str(s)]
    if not stems:
        return 0, 0, True
    try:
        from runtime_deps import find_ffprobe
        probe = find_ffprobe()
    except Exception:
        probe = None
    if not probe:
        return len(stems), 0, False

    with_audio = 0
    probe_ok = True
    for stem in stems:
        path = Path(final_dir) / (stem + "_final.mp4")
        if not path.exists():
            probe_ok = False
            continue
        try:
            r = subprocess.run(
                [probe, "-v", "error", "-select_streams", "a:0",
                 "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(path)],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=20)
            if r.returncode == 0 and "audio" in (r.stdout or "").lower():
                with_audio += 1
            elif r.returncode != 0:
                probe_ok = False
        except Exception:
            probe_ok = False
    return len(stems), with_audio, probe_ok


def _tts_profile_settings():
    """⑫ 从配置中心 defaults.tts_profile 解析 finalize.py 所需参数。

    配置页「模型选择 → TTS 模型」写的是 config/models.json 的 defaults.tts_profile；
    profile 的 `tts` 段给 engine / model_id / voice / endpoint / env_key，
    api_base 取 profile 顶层（gateway 引擎用作 --gateway-base）。
    找不到 / 未配置时返回 {}，调用方回落旧的 cfg.tts_engine（零扰动兼容）。
    """
    try:
        from creds import load_models, resolve_profile_keys
        cfg = load_models()
        name = (cfg.get("defaults") or {}).get("tts_profile") or ""
        p = (cfg.get("profiles") or {}).get(name) or {}
        t = p.get("tts")
        if not isinstance(t, dict) or not t.get("engine"):
            return {}
        key = ""
        if t.get("env_key"):
            key = os.environ.get(t["env_key"], "") or ""
        if not key:
            try:
                pool = resolve_profile_keys(name)
                key = pool.pick() if pool else ""
            except Exception:
                key = ""
        return {
            "profile": name,
            "engine": str(t.get("engine") or "edge-tts"),
            "voice": str(t.get("voice") or ""),
            "key": key or "",
            "gateway_base": str(p.get("api_base") or ""),
            "model": str(t.get("model_id") or ""),
        }
    except Exception:
        return {}


def _kokoro_ready(base="http://127.0.0.1:8880"):
    """本机 Kokoro 是否可用。用于 ⑫ 优先走「按角色选音色」的 TTS。"""
    try:
        import urllib.request
        with urllib.request.urlopen(base.rstrip("/") + "/v1/audio/voices", timeout=2) as r:
            return getattr(r, "status", 200) < 500
    except Exception:
        return False


def _edge_ready():
    """edge-tts 是否已安装。它比 Kokoro 中文小模型清晰，默认优先。"""
    import importlib.util
    return importlib.util.find_spec("edge_tts") is not None


def _resolve_tts_engine(cfg, tts_settings, edge_ready=None, kokoro_ready=None):
    """⑫ 决定 TTS 引擎与 base，返回 (engine, tts_base)。纯函数便于自测。

    规则：
      - 用户显式选的引擎（任务级 cfg.tts_engine > 配置页 tts_profile.engine）一律尊重；
        kokoro 设 base=8880，edge/gateway 按各自默认。
      - 只有完全没显式指定时，才按可用性与音质自动优选：edge 装了用 edge，
        否则本机 Kokoro 可用则用 kokoro（8880）。
      - tts-gateway 别名归一为 gateway（8796）。
    """
    explicit = str((cfg or {}).get("tts_engine") or "") or str((tts_settings or {}).get("engine") or "")
    engine = explicit or "edge-tts"
    if engine == "tts-gateway":
        engine = "gateway"
    base = ""
    if engine in ("kokoro", "kokoro-local"):
        base = "http://127.0.0.1:8880"
    elif not explicit:
        _edge_chk = edge_ready if edge_ready is not None else _edge_ready
        _kok_chk = kokoro_ready if kokoro_ready is not None else _kokoro_ready
        if _edge_chk():
            engine = "edge-tts"
        elif _kok_chk():
            engine = "kokoro"
            base = "http://127.0.0.1:8880"
    return engine, base


def _S16_finalize(ctx):
    _notify = ctx.notify
    _stage_on = ctx.stage_on
    _stage_skip = ctx.stage_skip
    board_file = ctx.board_file
    cfg = ctx.cfg
    has_vid = ctx.has_vid
    output_path = ctx.output_path
    run = ctx.run
    script_file = ctx.script_file
    steps = ctx.steps
    job_id = ctx.job_id
    if _stage_on("finalize"):
        # ⑫ 成片(finalize)：TTS 配音 + 字幕烧录 + 音轨混流 → 有声成片。
        # 放在所有视觉步骤之后；无 TTS 引擎时自动降级为「仅字幕烧录」静默成片。
        # TTS 引擎以配置页「模型选择 → TTS 模型」(defaults.tts_profile) 为准；
        # 旧 cfg.tts_engine / tts_voice / tts_key 仍作单任务级显式覆盖，优先级更高。
        _tts = _tts_profile_settings()
        # 用户显式选的引擎一律尊重（kokoro→8880），没显式指定才按可用性自动优选。
        # 判定抽成纯函数 _resolve_tts_engine，自测可直接覆盖，避免内联逻辑回归。
        _engine, _tts_base = _resolve_tts_engine(cfg, _tts)
        _cast_file = output_path / "characters" / "cast.json"
        _fin_args = [sys.executable, str(SCRIPTS_DIR / "finalize.py"),
                     "--board", str(board_file), "--script", str(script_file),
                     "--frames", str(output_path / "frames"),
                     "--out", str(output_path / "final"),
                     "--tts", _engine]
        if _cast_file.exists():
            _fin_args += ["--cast", str(_cast_file)]
        if _tts_base:
            _fin_args += ["--tts-base", _tts_base]
        _voice = str(cfg.get("tts_voice") or "") or _tts.get("voice") or ""
        if _voice:
            _fin_args += ["--voice", _voice]
        _tts_key = str(cfg.get("tts_key") or "") or _tts.get("key") or ""
        if _tts_key:
            _fin_args += ["--tts-key", _tts_key]
        if _engine == "gateway" and _tts.get("gateway_base"):
            _fin_args += ["--gateway-base", _tts["gateway_base"]]
        if _tts.get("model"):
            _fin_args += ["--tts-model", _tts["model"]]
        # 音轨来源：auto（默认）=⑪合集带 ⑨ 模型原声就沿用、没音轨才退回 TTS；
        # model=强制原声；tts=旧行为（TTS 覆盖）。⑨ 提示词里带「台词：…」，
        # 模型出片时已念过对白，再叠 TTS 会重复且与口型不同步。
        _audio_src = str(cfg.get("final_audio_source") or "auto").strip().lower()
        if _audio_src not in ("auto", "model", "tts", "none"):
            _audio_src = "auto"
        _fin_args += ["--audio-source", _audio_src]
        # 口型：auto（默认）=只在「合集没原声、被迫用 TTS 重配」时才跑 MuseTalk；
        # 有 ⑨ 模型原声时一律不跑——模型出片时嘴形已经对好了，再套一遍是负收益。
        _lip = str(cfg.get("final_lipsync") or "auto").strip().lower()
        if _lip not in ("auto", "none", "musetalk"):
            _lip = "auto"
        _fin_args += ["--lipsync", _lip]
        _tts_desc = "TTS: %s（%s）%s" % (
            _tts.get("profile") or "cfg.tts_engine", _engine,
            " / " + _tts["model"] if _tts.get("model") else "")
        if cfg.get("skip_finalize_audio"):
            _fin_args += ["--no-audio"]
        _audio_note = ("音轨：沿用 ⑨ 模型原声（不跑 TTS/口型）"
                       if _audio_src in ("auto", "model")
                       else ("音轨：只烧字幕" if _audio_src == "none" else "音轨：TTS 重配"))
        # AIGC 隐式标识默认写入（国标 GB 45438-2025）；显式关掉才跳过
        if cfg.get("skip_aigc_label"):
            _fin_args += ["--no-aigc-label"]
        if cfg.get("aigc_producer"):
            _fin_args += ["--aigc-producer", str(cfg["aigc_producer"])]
        _eps_dir = output_path / "frames" / "episodes"
        _have_eps = list(_eps_dir.glob("E*.mp4")) if _eps_dir.exists() else []
        if has_vid and _have_eps:
            _fin_res = run("⑫成片(finalize)", _fin_args, timeout=1800)
            if _fin_res is None:
                return
            _final_dir = output_path / "final"
            _stems = sorted(p.stem for p in _have_eps)
            _present = [p for p in _stems if (_final_dir / (p + "_final.mp4")).exists()]
            if not _present:
                steps.append({"name": "⑫成片(finalize)", "status": "warn",
                              "stderr": "finalize.py 未产出 mp4（%s；可能 TTS/字幕均不可用，已降级跳过音频）" % _tts_desc})
                _notify()
                return
            _total, _with_audio, _probe_ok = _final_audio_stats(_stems, _final_dir)
            _skip_audio = bool(cfg.get("skip_finalize_audio"))
            if _skip_audio:
                steps.append({"name": "⑫成片", "status": "ok",
                              "stdout": "已生成仅字幕成品到 final/（配置已跳过配音，共 %d 集；详见 final/final.log）" % _total})
            elif not _probe_ok:
                steps.append({"name": "⑫成片", "status": "warn",
                              "stderr": "已生成成品，但 ffprobe 不可用或部分文件缺失，无法确认配音（%s；%s；详见 final/final.log）" % (_audio_note, _tts_desc)})
            elif _with_audio >= _total:
                steps.append({"name": "⑫成片", "status": "ok",
                              "stdout": "已生成带字幕/配音的成品到 final/（%d/%d 集有音轨；%s；%s；详见 final/final.log）"
                                        % (_with_audio, _total, _audio_note, _tts_desc)})
            elif _with_audio == 0:
                steps.append({"name": "⑫成片", "status": "warn",
                              "stderr": "已生成 %d 集字幕版成品，但未检测到音轨（TTS 未成功；%s；详见 final/final.log）" % (_total, _tts_desc)})
            else:
                steps.append({"name": "⑫成片", "status": "warn",
                              "stderr": "已生成 %d 集成品，但仅 %d 集有音轨（TTS 部分失败；%s；详见 final/final.log）" % (_total, _with_audio, _tts_desc)})
            _notify()
            # ⑫ 结束后补渲染主报告：report.html 的「成片」面板读 final/episodes.json，
            # 而它在 ⑧报告 渲染时还不存在。失败只留诊断，不影响已经生成的成片。
            _render_run_reports(output_path, steps, tag="⑧报告·补渲染（成片后）",
                                env=ctx.env, job_id=job_id)
            # 交付规格对账：⑦ 锁的「几集/几段/画幅/时长」vs 实际成片（有 ffprobe 才实测）。
            try:
                import delivery_spec
                _vr = delivery_spec.verify(output_path)
                steps.append({"name": "⑫规格锁", "status": "warn" if _vr["issues"] else "ok",
                              "stdout" if not _vr["issues"] else "stderr":
                                  delivery_spec.describe_verify(_vr)})
            except Exception as _e:
                steps.append({"name": "⑫规格锁", "status": "warn",
                              "stderr": "规格对账失败（成片不受影响）：%s" % _e})
            _notify()
            # 成片交付页：只讲结果的单文件页面（分集播放 / 规格核验 / 下载 / 缺件），
            # 与 report.html（制作台）分工不同；生成失败只留 warn，不影响成片。
            try:
                import delivery_page
                _dp = delivery_page.render(output_path)
                steps.append({"name": "⑫交付页", "status": "ok",
                              "stdout": "成片交付页：%s（%d 集有整集成片，%d 集未合成，规格差异 %d 项）"
                                        % (_dp["path"], _dp["have_full"], len(_dp["missing"]),
                                           len(_dp["issues"]))})
            except Exception as _e:
                steps.append({"name": "⑫交付页", "status": "warn",
                              "stderr": "交付页生成失败（成片不受影响）：%s" % _e})
            _notify()
            # 投稿包：成片 + 封面 + 标题/简介/标签 + 平台规格核对，几秒、零模型调用。
            # 规格不符（横屏 vs 竖屏）在这里就摆出来，别等上传被驳回才发现。
            try:
                import submission as _sub
                _plat = str(cfg.get("submission_platform") or "douyin")
                # 上采样默认关：720p 竖屏本身就能投，转 1080×1920 只是容器达标，
                # 要花几十秒重编码且画质不变好——用户开了才做。
                _up = str(cfg.get("submission_upscale") or "").strip().lower() in (
                    "1", "true", "on", "yes")
                _sr = _sub.build(output_path, _plat, upscale=_up, log=lambda _s: None)
                if not _sr.get("ok"):
                    raise RuntimeError(_sr.get("msg") or "未知原因")
                _tail = ("规格与平台一致" if not _sr["issues"] else "；".join(_sr["issues"])[:200])
                if _sr.get("notes"):
                    _tail += "（提示：%s）" % "；".join(_sr["notes"])[:120]
                steps.append({"name": "⑫投稿包", "status": "ok",
                              "stdout": "投稿包已生成：submission/（%d 集，%s）%s"
                                        % (len(_sr["rows"]), _tail, "")})
            except Exception as _e:
                steps.append({"name": "⑫投稿包", "status": "warn",
                              "stderr": "投稿包生成失败（成片不受影响）：%s" % str(_e)[:200]})
            _notify()
        else:
            steps.append({"name": "⑫成片(finalize)", "status": "skip",
                          "stderr": "没有可用的合集视频（需先跑 ⑨视频 + ⑪合集），跳过 finalize"})
            _notify()
    else:
        _stage_skip("⑫成片", "finalize")


PIPELINE = [
    Step('①大纲', _S1_outline),
    Step('①b 世界观设定锚', _S2_bible),
    Step('⓪ 三端编排自检', _S3_parity),
    Step('① 大纲数组规范化', _S4_normalize),
    Step('②角色', _S5_characters, gate='characters', label='②角色'),
    # ⑥ 前移到 ② 之后、③ 之前：真实输入只有 cast.json（②产出）+ bible（①b产出）
    # + look（cfg 常量），不读 art/script/staging；④美术对角色卡零引用，不反向依赖。
    # 消费 ten-view 的 ⑧关键帧 / ⑩漂移检测仍在后面，前移只让它们的依赖更早满足。
    Step('③圣经卡', _S9_cast, gate='assets_chars', label='③圣经卡'),
    Step('④美术', _S6_art, gate='art', label='④美术'),
    Step('⑤剧本', _S7_script, gate='script', label='⑤剧本'),
    Step('⑥站位', _S8_staging, gate='storyboard_pre', label='⑥站位'),
    Step('⑦分镜', _S10_storyboard, gate='storyboard', label='⑦分镜'),
    Step('⑧关键帧', _S11_keyframes, gate='keyframes', label='⑧关键帧'),
    Step('⑧报告', _S12_report),
    # ⑩ 前移到 ⑨ 之前：QC 只依赖 ⑧ 关键帧 + ③ 圣经卡，先体检再投产；
    # 重出/门禁的结果才能被 ⑨ 的首帧选择消费（不再等视频全做完才出报告）。
    Step('⑩漂移检测', _S15_qc, gate='qc', label='⑩漂移检测'),
    Step('⑨视频', _S13_videos, gate='videos', label='⑨视频'),
    Step('⑪合集', _S14_concat, gate='concat', label='⑪合集'),
    Step('⑫成片', _S16_finalize, gate='finalize', label='⑫成片'),
]
