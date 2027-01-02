#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P186 从 board.py 拆出的生成主链：⑦ Agnes 分镜、⑨ 关键帧

拆出原因：board.py 到 2031 行、44 个函数，⑦ 分镜一步就横跨装配、洗提示词、校验、落盘四件事。
按函数级依赖图（0 个多节点强连通分量）切成 core / plan / shots / episodes / checks / report /
generate 七块，本文件是 generate 块。函数体与原文件逐字一致，只是搬了位置。

依赖 `core`、`shots`、`episodes`、`checks`。对外统一由 board.py 门面 re-export，`from board import xxx` 一行不用改。
"""

import json
import math as _math
import os
import re
import subprocess
import sys
import time
import uuid
import threading
from pathlib import Path

_WEBAPP_DIR = Path(__file__).resolve().parents[1]
if str(_WEBAPP_DIR) not in sys.path:
    sys.path.insert(0, str(_WEBAPP_DIR))

from app_state import NODE, PROJECT_ROOT, SCRIPTS_DIR, SKILLS_DIR, JOBS_DIR, CONFIG_FILE
# P5 增强名字解析检查发现：_generate_storyboard_agnes 的嵌套修复闭包会用到
# _llm_chat / _loads_llm，generate_videos_for_board 用 time.strftime 记步骤时间；
# P4 搬运时漏了这三个 import（只在特定分支运行时才 NameError）。
from text_utils import _loads_llm
from llm import _llm_chat, llm_concurrency, parallel_map
from qc_loop import parse_qc_results, pick_first_frame
from runlock import _safe_unlink

# grade_concat 在 scripts/ 下；server.py 启动时插过，独立 import 时这里补上。
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from job_runtime import (
    _PipelineCancelled, _check_cancelled, _current_job_id, _job_cancelled, run_checked,
    _beat_job,
)
from story_bible import build_bible, generic_look
from cast_anchor import looks_group as _looks_group_char
from grade_concat import _find_ffmpeg, _find_ffprobe, _grade_single_clip
# 引擎族判定：与 provider_gen 共用，确保提示词协议与底层引擎一致
from model_manifest import resolve_engine_family
# 告警 sidecar：报告页顶部的「执行告警」面板读它（run_warnings 零依赖）
from run_warnings import write_run_warnings
from upstream_health import write_upstream_health

from board_video import _wait_keyframe_async  # noqa: F401


from .core import (  # noqa: F401  P186 拆分后按依赖图引用
    _ep_cut_count,
    _recipe_assign_enabled,
    _recipe_index,
    _shot_recipes_dir,
)
from .shots import (  # noqa: F401  P186 拆分后按依赖图引用
    _merge_staging_blocking,
)
from .episodes import (  # noqa: F401  P186 拆分后按依赖图引用
    _assemble_episode,
    _creative_prompt,
    _enrich_agnes_prompts,
    _parse_script_beats,
    _script_line_beats,
)
from .checks import (  # noqa: F401  P186 拆分后按依赖图引用
    _board_hard_check,
    _check_style_lock,
    _failed_eps_from_problems,
    _lock_delivery_spec,
    _record_change_set,
    _validate_board,
)

def _generate_storyboard_agnes(script_file, outline_file, cast_file, art_file, board_file,
                               cfg, llm_spec, steps, _notify, seg_duration=10, only_ep=None,
                               bible=None):
    board_path = Path(board_file)
    if not board_path.exists():
        steps.append({"name": "⑦分镜(切镜)", "status": "skip", "stderr": "board.json 不存在（seed 失败）"})
        _notify(); return
    # 设定锚兜底：单集重跑等入口没传 bible 时按 cfg 现推一份，避免角色 look 变空串后模型乱画
    if not bible:
        try:
            _o = json.loads(Path(outline_file).read_text(encoding="utf-8"))
            _g = ((_o.get("params") or {}).get("genre") or cfg.get("genre") or "仙侠古风")
        except Exception:
            _g = cfg.get("genre") or "仙侠古风"
        bible = build_bible(genre=_g, look=cfg.get("look") or "")
    board = json.loads(board_path.read_text(encoding="utf-8"))
    # 本轮开始前的段指纹（变更集的基准）：必须在任何 board_path.write_text 之前取。
    try:
        try:
            from change_set import load_hashes as _load_hashes
        except ImportError:
            from webapp.change_set import load_hashes as _load_hashes
        prev_hashes = _load_hashes(board_path.parent)
    except Exception:
        prev_hashes = {}

    # 镜头配方（可选生产端）：配置页 recipe_assign 关掉、卡库没装、或索引读不到时
    # 下面四个入口全部走旧路径，行为零扰动。索引只含机器字段，卡片正文不进 prompt。
    cards_dir = _shot_recipes_dir() if _recipe_assign_enabled(cfg) else None
    recipe_idx = _recipe_index(cards_dir) if cards_dir else []
    recipe_cards = {c['id']: c for c in recipe_idx}
    fix_dir = cards_dir if recipe_idx else None

    cast_info = {}
    try:
        cd = json.loads(Path(cast_file).read_text(encoding="utf-8"))
        for c in cd.get("characters", []):
            look = ((c.get("persona", {}) or {}).get("appearance")
                    or (c.get("image", {}) or {}).get("prompt") or "")
            if not look.strip():
                # 空外貌 = 模型完全自由发挥（历史事故：分镜里人物造型跳变）
                look = generic_look(bible, c.get("name", ""))
            # 群体角色（宗门众弟子…）在分镜里必须是「多人」，不能写成单人特写；
            # 这类角色没有十视图参考图，靠这句话防止模型画成一个主角。
            if bool(c.get("isGroup")) or _looks_group_char(c.get("name") or ""):
                look = (look + "（群体角色：画面必须出现多名装束一致的成员，"
                               "不可画成单人特写或英雄式构图）").strip()
            cast_info[c.get("id")] = {"name": c.get("name", c.get("id")), "look": look}
    except Exception:
        pass

    art_info = {}
    try:
        ad = json.loads(Path(art_file).read_text(encoding="utf-8"))
        for sc in ad.get("scenes", []):
            lit = sc.get("lighting")
            if isinstance(lit, list):
                lit = lit[0] if lit else ""
            _anch = sc.get("anchors") or []
            if isinstance(_anch, str):
                _anch = [_anch]
            # 锚点只取前 3 条：太多会把提示词塞满，模型反而抓不住重点。
            # 锚点元素既可能是纯字符串，也可能是 {'name':..,'desc':..} dict（art 阶段产物）。
            # dict 必须渲染成自然语言（取 desc 优先、name 兜底），否则 str() 会把
            # "{'name': ...}" 这种 Python 字面量泄漏进提示词，模型无法据此摆站位。
            def _anchor_text(a):
                if isinstance(a, dict):
                    return str(a.get("desc") or a.get("name") or "").strip()
                return str(a).strip()
            _anchor = "、".join(_anchor_text(a) for a in _anch[:3] if _anchor_text(a))
            art_info[sc.get("id")] = {"name": sc.get("name", ""), "lighting": lit or "",
                                      "summary": sc.get("summary", ""), "anchor": _anchor}
    except Exception:
        pass

    banned = set()
    ep_warnings = {}
    try:
        od = json.loads(Path(outline_file).read_text(encoding="utf-8"))
        for c in od.get("characters", []):
            if c.get("name"):
                banned.add(c["name"])
            for a in c.get("aliases", []):
                banned.add(a)
        # 按集取出预警清单，供 _creative_prompt 注入切镜约束
        for e in od.get("episodes", []):
            if not isinstance(e, dict) or not isinstance(e.get("warnings"), list):
                continue
            try:
                ep_warnings[int(e.get("ep"))] = [str(w) for w in e["warnings"] if w]
            except (TypeError, ValueError):
                pass
    except Exception:
        pass
    for c in cast_info.values():
        banned.add(c["name"])

    line_beats = _script_line_beats(script_file)
    sb = _parse_script_beats(script_file)

    # 把 seed 阶段算好的 staging 开场走位句并入剧本场景，供切镜时取用
    _blk_warn = _merge_staging_blocking(sb, board, cast_info)
    if _blk_warn:
        steps.append({"name": "⑦走位(已纠正)", "status": "warn",
                      "stderr": "；".join(_blk_warn[:4])})
        _notify()

    if not llm_spec:
        steps.append({"name": "⑦分镜(切镜)", "status": "warn",
                      "stderr": "未配置对话模型（llm_profile），跳过切镜，board 仅有骨架"})
        _notify(); return
    if not board.get("episodes"):
        steps.append({"name": "⑦分镜(切镜)", "status": "warn", "stderr": "board 没有 episodes（seed 失败）"})
        _notify(); return

    def _warn_of(epno):
        try:
            return ep_warnings.get(int(epno)) or []
        except (TypeError, ValueError):
            return ep_warnings.get(epno) or []

    def _cut_episode(epno, sbep):
        """单集切镜 worker：只碰局部变量，返回 (segments, error)。

        并发下不能在这里 append steps / 调 _notify —— 那两个是主线程独占的
        共享状态；失败信息由主线程统一汇总成一条告警。
        """
        N = _ep_cut_count(sbep, avg_sec=seg_duration)
        prompt = _creative_prompt(epno, sbep["scenes"], N, cast_info, art_info,
                                  _warn_of(epno), recipe_index=recipe_idx)
        try:
            content = _llm_chat(prompt, cfg, llm_spec, max_tokens=12000, temperature=0.7, tries=3)
        except Exception as e:
            return None, f"E{epno:02d} LLM 调用失败：{e}"
        creative = _loads_llm(content)
        if isinstance(creative, dict):
            creative = creative.get("cuts") or creative.get("cuts_flat") or []
        if not isinstance(creative, list):
            creative = []
        return _assemble_episode(epno, sbep, creative, cast_info, line_beats, art_info, banned,
                                 seg_sec=seg_duration, recipe_cards=recipe_cards), ""

    last_problems = None

    # ── 单集重切模式（regen-episode）：只重切目标集，保留其他集的 segments ──
    if only_ep is not None:
        all_segments = {ep.get("ep"): ep.get("segments") or [] for ep in board.get("episodes") or []}
        target = next((e for e in board.get("episodes") or [] if e.get("ep") == only_ep), None)
        if target and sb.get(only_ep):
            segs, cut_err = _cut_episode(only_ep, sb[only_ep])
            if segs is not None:
                all_segments[only_ep] = segs
            else:
                steps.append({"name": f"⑦分镜(单集重切 E{only_ep:02d})", "status": "warn",
                              "stderr": cut_err or "LLM 切镜失败，保留原 segments"})
        else:
            steps.append({"name": f"⑦分镜(单集重切 E{only_ep:02d})", "status": "warn",
                          "stderr": "board 无该集或剧本无对应场景，跳过"})
        for ep in board.get("episodes") or []:
            ep["segments"] = all_segments.get(ep.get("ep"), ep.get("segments") or [])
        board["promptLang"] = "zh"
        _enrich_agnes_prompts(board, sb, cfg=cfg)
        board_path.write_text(json.dumps(board, ensure_ascii=False, indent=2), encoding="utf-8")
        _record_change_set(board, board_path, prev_hashes, steps, _notify,
                           label=f"⑦变更集(E{only_ep:02d})")
        _check_style_lock(board, board_path, cfg, steps, _notify, outline_file=outline_file)
        _lock_delivery_spec(board, board_path, cfg, steps, _notify)
        problems = _validate_board(board_file, script_file, outline_file, cast_file,
                                   recipe_cards_dir=fix_dir, cfg=cfg)
        _hard = _board_hard_check(board_file, script_file, cast_file, art_file,
                                  steps, _notify, cfg=cfg)
        if problems:
            steps.append({"name": f"⑦分镜(单集重切 E{only_ep:02d})", "status": "warn",
                          "stderr": "校验提示：" + "；".join(problems[:6])})
        elif _hard:
            steps.append({"name": f"⑦分镜(单集重切 E{only_ep:02d})", "status": "error",
                          "stderr": "硬校验未过：" + "；".join(_hard[:6])})
        else:
            n = len(all_segments.get(only_ep, []))
            steps.append({"name": f"⑦分镜(单集重切 E{only_ep:02d})", "status": "ok",
                          "stdout": f"已重切 E{only_ep:02d}，{n} 段"})
        _notify()
        return

    _conc = llm_concurrency(cfg)
    _all_ep_nos = []
    for _ep in board.get("episodes") or []:
        try:
            _all_ep_nos.append(int(_ep.get("ep")))
        except (TypeError, ValueError):
            continue
    retry_eps = None
    # 「重切失败集」的实时 running 行必须在本轮收尾时回翻状态。
    # 旧实现只 append running、收尾只写「第N轮」那条，running 原行永久留在 steps 里；
    # 前端 core.js 的 _jobProgressParts() 只看 steps 有没有 running、不看 job.status，
    # 于是任务已完成仍在列表/详情显示「正在执行」（2026-12-19 报障 run-1797644660-711a6773）。
    _open_rounds = []

    def _close_rounds(final, note=""):
        for _s in _open_rounds:
            if _s.get("status") == "running":
                _s["status"] = final
                if note and not _s.get("stderr"):
                    _s["stderr"] = note
                _s["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _open_rounds.clear()

    for attempt in range(3):
        # 各集切镜互不依赖（单集 prompt 只吃该集剧本场景 + 静态角色/美术字典），
        # 按 llm_concurrency 并发；结果按集号回填，与旧串行版本顺序一致。
        # 第 2/3 轮只重切 validate 点名的失败集；解析不出集号才退回全量重切。
        if attempt == 0:
            retry_eps = None
        else:
            retry_eps = _failed_eps_from_problems(last_problems or [], _all_ep_nos)
            if not retry_eps:
                steps.append({"name": "⑦分镜(切镜)", "status": "warn",
                              "stderr": "上一轮校验失败但无法定位失败集，退回全量重切"})
                _notify()
                retry_eps = None
            else:
                _round_st = {"name": "⑦分镜(切镜)", "status": "running",
                             "stdout": "只重切失败集：" + ", ".join(f"E{x:02d}" for x in sorted(retry_eps))}
                steps.append(_round_st)
                _open_rounds.append(_round_st)
                _notify()
        all_segments = {}
        todo = []
        for ep in board.get("episodes") or []:
            epno = ep.get("ep")
            all_segments[epno] = ep.get("segments") or []
            sbep = sb.get(epno)
            if sbep and (retry_eps is None or epno in retry_eps):
                todo.append((epno, sbep))
        results = parallel_map(todo, lambda pair: _cut_episode(pair[0], pair[1]), _conc)
        cut_errs = []
        for (epno, _sbep), r in zip(todo, results):
            if r is None:
                if retry_eps is None:
                    all_segments[epno] = None
                cut_errs.append(f"E{epno:02d} 并发调度异常")
            else:
                all_segments[epno] = r[0]
                if r[1]:
                    cut_errs.append(str(r[1])[:160])
        # 汇总告警只由主线程写 steps / 调 _notify（保留非目标集上一轮 segments）
        if cut_errs:
            steps.append({"name": "⑦分镜(切镜)", "status": "warn",
                          "stderr": "；".join(cut_errs[:4])})
            _notify()

        for ep in board.get("episodes") or []:
            ep["segments"] = all_segments.get(ep.get("ep"), ep.get("segments") or [])
        board["promptLang"] = "zh"
        _enrich_agnes_prompts(board, sb, cfg=cfg)
        board_path.write_text(json.dumps(board, ensure_ascii=False, indent=2), encoding="utf-8")
        _record_change_set(board, board_path, prev_hashes, steps, _notify)
        _check_style_lock(board, board_path, cfg, steps, _notify, outline_file=outline_file)
        _lock_delivery_spec(board, board_path, cfg, steps, _notify)

        problems = _validate_board(board_file, script_file, outline_file, cast_file,
                                   recipe_cards_dir=fix_dir, cfg=cfg)
        if not problems:
            # 四类结构性硬校验（重复镜号/缺失引用/时长合计/前后镜出入点）只在
            # 内容门全过之后跑：它查的是「JSON 结构对不对」，不是「这段该怎么切」。
            # 不过就整轮收口（error 状态 + 看板照渲），不再触发下一轮重切——
            # 结构错误重切也不一定修得好，且会把「只重切失败集」拖成全量重切。
            _hard = _board_hard_check(board_file, script_file, cast_file, art_file,
                                      steps, _notify, cfg=cfg)
            if not _hard:
                nseg = sum(len(e.get("segments") or []) for e in board.get("episodes") or [])
                ncut = sum(len(s.get("cuts", [])) for e in board.get("episodes") or [] for s in e.get("segments") or [])
                _close_rounds("ok", "本轮切镜成功，校验通过")
                steps.append({"name": "⑦分镜(切镜)", "status": "ok",
                              "stdout": f"切镜成功，{nseg} 段 / {ncut} 个分镜，校验通过"})
                _notify(); return
            _close_rounds("error", "本轮分镜硬校验未过，详见下一行")
            steps.append({"name": "⑦分镜(切镜)", "status": "error",
                          "stderr": f"分镜硬校验未过（{len(_hard)} 项），已保留本次结果供修："
                                    + "；".join(_hard[:6])})
            _notify(); return
        last_problems = problems
        # 本轮结束（还要继续重切）：先收掉本轮的 running 行，再进下一轮，
        # 否则每多跑一轮就多一条永久 running，前端会一直显示「正在执行」。
        _close_rounds("warn", "本轮校验未过，已进入下一轮重切")
        steps.append({"name": f"⑦分镜(切镜) 第{attempt + 1}轮", "status": "warn",
                      "stderr": "校验未完全通过：" + "；".join(last_problems[:6])})
        _notify()

    total_segs = sum(len(e.get("segments") or []) for e in board.get("episodes") or [])
    # 三轮都没走到上面的 return：这里兜底收掉可能残留的 running 行（异常/取消路径
    # 由接口层 _fix_zombie_steps 再兜一层，保证前端不会挂「正在执行」）。
    _close_rounds("warn", "已到重切上限，详见下方校验项")
    if total_segs:
        steps.append({"name": "⑦分镜(切镜)", "status": "ok",
                      "stderr": f"已生成 {total_segs} 段，但仍有 {len(last_problems or [])} 项校验未过（已尽力修正，render 继续）："
                                + "；".join((last_problems or [])[:6])})
    else:
        steps.append({"name": "⑦分镜(切镜)", "status": "warn", "stderr": "切镜失败：模型未产出 segments"})
    _notify()
def _generate_keyframes(board_file, cast_dir, scene_props_dir, frames_dir, cfg, agnes_pool, env, steps, _notify, only_eps=None, job_id=None):
    """关键帧生成（图片）：把 board.json 每个 cut 落成一张关键帧，供分镜/视频参考。

    独立于 ⑨ 视频：即使 skip_video_generation，关键帧仍生成（它们是图片，不是成片 mp4）。
    依赖：agnes 图片 key、cast/<角色>/asset.json（定妆图）、可选 scene-props（场景图，缺失则跳过）。
    """
    kf = SKILLS_DIR / "character-refs" / "scripts" / "agnes_keyframes.py"
    if not kf.exists():
        steps.append({"name": "⑧关键帧", "status": "skip", "stderr": "agnes_keyframes.py 不存在"})
        _notify()
        return
    frames_dir = Path(frames_dir)
    # 画风锁：⑦ 发现画风设定变了（style-stale.json 未处理）且 style_lock_enforce 打开时，
    # 给每集加 --force——否则脚本按「帧内容没变就 skip」复用旧画风的图，新设定永远进不来。
    _force_style = False
    try:
        try:
            import style_lock as _SL
        except ImportError:
            from webapp import style_lock as _SL
        _force_style = _SL.should_force(Path(board_file).parent, cfg)
    except Exception:
        _force_style = False
    _style_failed = False
    if _force_style:
        steps.append({"name": "⑧画风锁", "status": "warn",
                      "stderr": "画风设定已变：本次强制重出关键帧（style_lock_enforce）"})
        _notify()
    try:
        _b = json.loads(Path(board_file).read_text(encoding="utf-8"))
        eps = only_eps or [e.get("ep") for e in _b.get("episodes") or []]
    except Exception:
        return
    # 画幅：以 board.json 为准（⑦ 按本次口径切的分镜），缺省再退配置/16:9。
    # 关键帧尺寸必须跟分镜同口径——竖屏分镜若仍出 1280×720 关键帧，
    # ⑨ 视频会把横图塞进竖画幅，主体直接被裁掉两侧。
    try:
        import aspect_util as _AU
        _aspect = _AU.from_board(_b, _AU.norm((cfg or {}).get("aspect_ratio") or "16:9"))
        _kf_size = _AU.size_str(_aspect, (cfg or {}).get("default_resolution") or "720P")
    except Exception:
        _aspect, _kf_size = "16:9", "1280x720"
    for ep in eps:
        if not ep:
            continue
        _check_cancelled(job_id or _current_job_id(), f"⑧关键帧-E{ep}")
        outdir = frames_dir / f"E{int(ep):02d}"
        args = [sys.executable, str(kf),
                "--storyboard", str(board_file),
                "--refs", str(cast_dir),
                "--scenes", str(scene_props_dir),
                "--outdir", str(outdir),
                "--ep", str(ep),
                "--size", _kf_size,
                "--aspect", _aspect]
        if _force_style:
            args.append("--force")
        # 同一集内各 cut 互不依赖 → 并发出图。默认 4（脚本侧硬上限 8，网关有
        # queue_full / rate_limited 冷却），设 1 即回到逐张串行。可用配置
        # cfg.keyframe_concurrency 或环境变量 SHUOHAO_KEYFRAME_CONCURRENCY 调整。
        # 注意：脚本默认仍是 1，只有本调用侧显式传参才开启 —— 老版本 server 进程
        # 拉起的子进程不会突然改变行为，正在跑的任务零扰动。
        try:
            kf_conc = int(os.environ.get("SHUOHAO_KEYFRAME_CONCURRENCY")
                          or (cfg or {}).get("keyframe_concurrency") or 4)
        except (TypeError, ValueError):
            kf_conc = 4
        args += ["--concurrency", str(max(1, min(8, kf_conc)))]
        # 角色参考图来源开关：classic（旧行为，face-front/front-full）| tenview
        # （十视图派生的单人参考图，合并成 1 张、少传图防漂移）。
        # 优先级 cfg.keyframe_ref_source > env SHUOHAO_KEYFRAME_REF_SOURCE > 默认 classic。
        # 脚本默认仍是 classic，只有本调用侧显式传参才切换 → 老任务零扰动。
        try:
            _rf_src = str(os.environ.get("SHUOHAO_KEYFRAME_REF_SOURCE")
                          or (cfg or {}).get("keyframe_ref_source") or "classic").strip().lower()
        except Exception:
            _rf_src = "classic"
        if _rf_src not in ("classic", "tenview"):
            _rf_src = "classic"
        args += ["--ref-source", _rf_src]
        # 可选：把每镜头 task 记录写入 SQLite（供「重试失败」使用）。库不可用时自动跳过。
        if job_id:
            args += ["--jobdb", str(JOBS_DIR / "jobs.db"), "--job-id", str(job_id)]
        env["AGNES_API_KEY"] = agnes_pool.pick() if agnes_pool else (os.environ.get("AGNES_API_KEY") or "")
        # 异步兜底（P10 契约）：网关一张图 8~9 分钟，同步会超时断连、图白烧。
        # 传回调参数后超预算的帧由网关 202 + 回调直写目标 png；本集跑完在这里等收口，
        # 晚到的帧再跑一遍同一命令补缩略图/manifest（已存在的帧自动 skip，很便宜）。
        try:
            import img_cb
            _ka_args, _ka_dir = img_cb.cli_args_for(frames_dir.parent)
        except Exception:
            _ka_args, _ka_dir = [], None
        if _ka_args:
            args = args + _ka_args
        # 本集出图可能十几分钟（16 张 / 并发 4，单张 20~140s）。旧版把「⑧关键帧-E01」
        # 这一行**放到 run_checked 返回之后**才 append —— 整个出图期间步骤表里没有
        # 任何该步骤的记录，界面只剩上一行 ⑦，看着像「关键帧没有步骤信息、卡住了」
        # （2026-12-17 报障）。这里先挂 running 行，结束后就地翻状态，不新增重复行。
        _st_name = f"⑧关键帧-E{int(ep):02d}"
        _st = {"name": _st_name, "status": "running",
               "started_at": time.strftime("%Y-%m-%d %H:%M:%S")}
        steps.append(_st)
        _notify()
        try:
            r = run_checked(job_id, args, timeout=1800,
                            cwd=str(PROJECT_ROOT), env=env,
                            # 脚本逐张打 `[done/total]`，交给前端进度条 + ETA
                            progress_label=_st_name,
                            # 慢帧（网关排队可达数分钟）不该被固定 1800s 预算误杀
                            progress_idle_timeout=900)
            _st["status"] = "ok" if r.returncode == 0 else "warn"
            if r.returncode != 0:
                _style_failed = True
            _st["stdout"] = (r.stdout or "")[-600:]
            _st["stderr"] = (r.stderr or "")[-600:]
        except subprocess.TimeoutExpired:
            _st["status"] = "timeout"
            _st["stderr"] = "超过 1800s 未结束"
        except _PipelineCancelled:
            _st["status"] = "cancelled"
            _st["stderr"] = "任务已取消"
            _st["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            _notify()
            raise
        except Exception as e:
            _st["status"] = "error"
            _st["stderr"] = str(e)[:300]
        _st["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _notify()

        # ── 异步收口：等本集被 202 的帧落盘，再补一遍缩略图/manifest ──────────
        if _ka_dir is not None:
            _ep_pref = "E%02d-" % int(ep)
            _kf_match = lambda rec, p=_ep_pref: str(rec.get("asset_id") or "").startswith(p)
            if any(True for _r in img_cb.list_records(frames_dir.parent)
                   if _kf_match(_r) and _r.get("status") not in ("done", "failed")):
                _done_n, _left = _wait_keyframe_async(frames_dir, int(ep), 1800, steps, _notify, job_id)
                if _done_n:
                    # 晚到的帧：再跑一遍（已存在的 skip → 只补 thumb/manifest）
                    try:
                        # 补登记用强制同步：收口已结束，若再撞 202 就没人等第二轮回调了。
                        r2 = run_checked(job_id, args + ["--async-mode", "sync"],
                                         timeout=900, cwd=str(PROJECT_ROOT), env=env)
                        steps.append({"name": f"⑧关键帧-E{int(ep):02d}·补登记",
                                      "status": "ok" if r2.returncode == 0 else "warn",
                                      "stdout": (r2.stdout or "")[-600:]})
                    except Exception as e:
                        steps.append({"name": f"⑧关键帧-E{int(ep):02d}·补登记",
                                      "status": "warn", "stderr": str(e)[:200]})
                    _notify()

    # 强制重出全部成功才把失效记录标成已处理：中途失败时保留，下次 ⑧ 继续强制。
    if _force_style and not _style_failed:
        try:
            try:
                import style_lock as _SL2
            except ImportError:
                from webapp import style_lock as _SL2
            _SL2.mark_handled(Path(board_file).parent)
            steps.append({"name": "⑧画风锁", "status": "ok",
                          "stdout": "画风失效记录已处理，后续 ⑧ 恢复按帧内容复用"})
            _notify()
        except Exception:
            pass
