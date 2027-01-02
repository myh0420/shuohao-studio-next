#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P187 从 board_video.py 拆出的生成主链：⑨ 视频一段一段渲（本模块只放这一个函数）

拆出原因：board_video.py 到 1909 行、41 个顶层符号，其中 generate_videos_for_board 一个函数
就占 994 行；② 视频段的预算/参考图/进度/清单/异步结算五件事全挤在同一个文件里，
每加一种兜底都要在 1900 行里找落点。按函数级依赖图切成 budget / probe / refs / progress /
catalog / asyncflow / generate 七块（组级 DAG 无环），本文件是 generate 块。
函数体与原文件逐字一致，只是搬了位置。

依赖 `budget`、`probe`、`refs`、`progress`、`catalog`、`asyncflow`。对外统一由 board_video.py 门面 re-export，`import board_video` 一行不用改。

打桩纪律（P187）：本包所有对 time / job_runtime / grade_concat 的访问都走 `deps.xxx`
（`from . import deps as _deps`），不要在子模块里各自 import 这几个名字 ——
否则拆包后同一个名字会有好几份副本，测试打一处只改到一份，桩静默失效。
"""

import json
import re
import subprocess
import sys
from pathlib import Path

_WEBAPP_DIR = Path(__file__).resolve().parents[1]
if str(_WEBAPP_DIR) not in sys.path:
    sys.path.insert(0, str(_WEBAPP_DIR))

from app_state import PROJECT_ROOT, SCRIPTS_DIR, SKILLS_DIR
# P5 增强名字解析检查发现：_generate_storyboard_agnes 的嵌套修复闭包会用到
# _llm_chat / _loads_llm，generate_videos_for_board 用 time.strftime 记步骤时间；
# P4 搬运时漏了这三个 import（只在特定分支运行时才 NameError）。
from qc_loop import parse_qc_results, pick_first_frame

# grade_concat 在 scripts/ 下；server.py 启动时插过，独立 import 时这里补上。
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from job_runtime import _PipelineCancelled, _current_job_id  # noqa: F401
from grade_concat import _grade_single_clip  # noqa: F401


from .budget import (  # noqa: F401  P187 拆分后按依赖图引用
    _seg_poll_budget,
    _seg_wait_budget,
    _video_cooldown_sec,
    _video_max_rounds,
    reuse_existing_video,
)
from .probe import (  # noqa: F401  P187 拆分后按依赖图引用
    _write_video_probe,
)
from .refs import (  # noqa: F401  P187 拆分后按依赖图引用
    VIDEO_REF_HARD_CAP,
    _REF_IMAGE_HINT,
    _REF_IMAGE_HINT_NO_KF,
    _REF_IMAGE_HINT_SCENE,
    _assemble_ref_list,
    _pick_split_prompt,
    _pj_set_prompt,
    _pj_update_refs,
    _refs_from_args,
)
from .progress import (  # noqa: F401  P187 拆分后按依赖图引用
    VIDEO_FAIL_STREAK,
    _merge_step_stdout,
    _video_cooldown,
    _video_retry_on_result,
)
from .catalog import (  # noqa: F401  P187 拆分后按依赖图引用
    _check_confirmed_segments,
    quarantine_old_aspect_videos,
)
from .asyncflow import (  # noqa: F401  P187 拆分后按依赖图引用
    _build_tail_prev,
    _extract_tail_frame,
    _inflight_drain,
    _recover_pending_async,
    _settle_video_async,
    scene_map_from_board,
)
from . import deps as _deps  # noqa: F401  P187 打桩入口

def generate_videos_for_board(board_file, frames_dir, script_file, cast_dir, cfg, vid_profile, env, steps, _notify, vid_fb="", only_eps=None, job_id=None, only_segs=None):
    """⑨ 视频生成：把 board 的 segments 导出 seedance manifest，再逐段出视频。
    only_eps 非空时只重出指定集的视频（用于单集重跑），其余集不动。
    only_segs 非空时只重出指定段 id（如 ['E01-01','E03-02']，用于「只补未生成」/
    单段重出），优先级高于 only_eps；两者都不传才全量。"""
    # 单段硬超时 vs provider 内部预算：硬超时只作兜底，实际收尾由 provider_gen
    # 在预算内完成（含把机会让给备用模型）。
    # 两段预算：提交阶段（排队/退避/换模型）+ 已提交后的收片阶段。收片预算通过
    # 环境变量下发给子进程（provider_gen 的 SHUOHAO_VIDEO_POLL_WAIT），保证
    # 「子进程愿意等多久」与「父进程什么时候强杀」用同一份口径。
    VIDEO_MAX_WAIT = _seg_wait_budget(cfg)
    VIDEO_POLL_WAIT = _seg_poll_budget(cfg)
    VIDEO_SEG_TIMEOUT = VIDEO_MAX_WAIT + VIDEO_POLL_WAIT + 120
    env = dict(env or {})
    env["SHUOHAO_VIDEO_POLL_WAIT"] = str(VIDEO_POLL_WAIT)
    # 画幅：board.json 是 ⑦ 定的口径（16:9 横屏 / 9:16 竖屏），缺省回配置/16:9。
    # 不传 --aspect 时 provider_gen 吃默认 16:9，竖屏分镜会被出成横屏视频，
    # 关键帧与成片宽高对不上，比赛就被压扁或裁掉两侧。
    try:
        import aspect_util as _AU
        _bd = json.loads(Path(board_file).read_text(encoding="utf-8"))
        VIDEO_ASPECT = _AU.from_board(_bd, _AU.norm(cfg.get("aspect_ratio") or "16:9"))
    except Exception:
        VIDEO_ASPECT = "16:9"
    # 上游配额耗尽时「90 段串行逐段空等」曾白烧约 100 分钟、产出 0 个 mp4。
    # 2026-11-26 起不再熔断跳过：失败段重排队，连败 5 段冷却 20 分钟再重试，
    # 直到队列清空。冷却时长可由 cfg.video_fail_cooldown_sec 覆盖，随时可点停止。
    frames_dir = Path(frames_dir)
    frames_dir.mkdir(parents=True, exist_ok=True)
    if cfg.get("skip_video_generation", False):
        return

    # ⑨ 投产确认漂移：切镜后段数超过用户在清单里确认的值就停，一段都不提交。
    if _check_confirmed_segments(board_file, steps, _notify,
                                 only_eps=only_eps, only_segs=only_segs):
        return

    # ⑦ 画幅变更（标记由 pipeline_steps 在重切分镜时写）：旧段视频是旧画幅，与本次
    # 分镜不符。⑨ 默认「已有非空 mp4 就沿用」，不处理就会把竖屏分镜配上横屏片段，
    # 成片上下黑边、人物被裁。这里把旧段视频**改名隔离**（不删，留证据）：
    # 文件名一换，沿用判定自然失效，全部按新画幅重出；⑪ 也看不到旧文件，拼不进去。
    # 隔离完立刻删标记：即便本次中途停止，续跑时旧段已不在原名上，不会误沿用。
    _aspect_mark = Path(board_file).parent / "aspect-changed.json"
    if _aspect_mark.is_file():
        try:
            _mk = json.loads(_aspect_mark.read_text(encoding="utf-8"))
        except Exception:
            _mk = {}
        if str(_mk.get("to") or "") == VIDEO_ASPECT and not _mk.get("done"):
            _moved = quarantine_old_aspect_videos(frames_dir)
            # P187：这里原来是 `_aspect_mark.unlink()`。运行期裸 unlink 会撞 sitecustomize
            # 的 safe-delete 计数（「保存即删除」是这个项目踩过的雷，见
            # tests/webapp/selftest_safe_delete_guard.py）。改成写回 done 标记：
            # 覆盖写不触发删除，语义等价（本次已隔离完，下次不再提示）。
            try:
                _mk["done"] = True
                _aspect_mark.write_text(
                    json.dumps(_mk, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception:
                pass
            steps.append({"name": "⑨画幅变更", "status": "warn",
                          "stdout": ("⑦ 把画幅改成了 %s：%d 段旧画幅视频已改名为 "
                                     "*.old-aspect.mp4 隔离，本次全部按新画幅重出"
                                     % (VIDEO_ASPECT, _moved))})
            _notify()

    # ⑨ 视频异步（与 ④b/⑧ 同一套 P10 回调）：启用后每段「提交即释放」，网关出完直接
    # POST 回调写 frames/<seg>.mp4；不再用一条连接死等 5~10 分钟被自己的预算/看门狗切断。
    # 取不到 key 或 SHUOHAO_IMG_ASYNC=0 时参数为空 → provider_gen 走原来那条轮询路，
    # payload 与行为逐字不变（本地 ComfyUI / 直连 agnes 等不支持回调的引擎会自然跳过）。
    _async_args = []
    _submit_mode = str(cfg.get("video_submit_mode") or "auto").lower()
    if _submit_mode not in ("auto", "sync", "async"):
        _submit_mode = "auto"
    # B：异步最大在途窗口（0=不限，保持现状「全提完再统一 settle」）。
    # 仅异步提交路径（段 rc=3）会用；同步/直连本来就一段一段提，自动忽略。
    try:
        _inflight_limit = int(cfg.get("video_max_inflight") or 0)
    except (TypeError, ValueError):
        _inflight_limit = 0
    if _inflight_limit < 0:
        _inflight_limit = 0
    try:
        import img_cb as _img_cb
        _ca, _async_dir = _img_cb.cli_args_for(frames_dir.parent)
        if _ca:
            # 有网关回调可用。auto/async 走「提交即释放、等推送落盘」；
            # sync 走「一段出完再提交下一段」的原同步串行（不附加回调参数，
            # provider_gen 便回到原地轮询出片的旧行为）。
            if _submit_mode == "sync":
                _async_args = []
                steps.append({"name": "⑨视频提交模式", "status": "ok",
                              "stdout": "video_submit_mode=sync：强制同步串行（一段出完再提交下一段）；"
                                         "尾帧续接可用"})
                _notify()
            else:
                _async_args = list(_ca) + ["--async-mode", "async"]
                _tag = "强制多线程异步" if _submit_mode == "async" else "自动（配了回调→异步提交）"
                steps.append({"name": "⑨视频提交模式", "status": "ok",
                              "stdout": "video_submit_mode=%s：%s；提交即释放，等网关回调落盘（%s）"
                                         "；尾帧续接在异步提交下不生效"
                                         % (_submit_mode, _tag, _async_dir or "-")})
                _notify()
        else:
            # 直连上游（无 8799 回调）：天然同步串行，与 video_submit_mode 无关。
            if _submit_mode == "async":
                steps.append({"name": "⑨视频提交模式", "status": "warn",
                              "stdout": "video_submit_mode=async 但当前无网关回调（直连上游）→"
                                         "回落同步串行；尾帧续接可用"})
                _notify()
    except Exception:
        _async_args = []
    _pending_async = []     # [(seg_id, out_mp4)]：已提交、等回调的段

    def _step(name, args, out_file=None, timeout=300):
        # ⑨ 视频循环此前完全不查取消标记：任务被标 cancelled 后仍一段接一段出视频，
        # 每段还卡满 300s 超时，能继续烧几小时。启动前 + 运行中都查一次。
        _deps._check_cancelled(job_id or _current_job_id(), name)
        steps.append({"name": name, "status": "running",
                      "started_at": _deps.time.strftime("%Y-%m-%d %H:%M:%S")})
        _notify()
        try:
            r = _deps.run_checked(job_id, args, timeout=timeout,
                            cwd=str(PROJECT_ROOT), env=env)
            # 退出码 3 = 「已提交异步」（provider_gen video 专用约定），不是失败：
            # 既不能算成功（文件还没来，质感/合集不能跑），也不能触发连续失败冷却。
            ok = r.returncode in (0, 3)
            steps[-1]["status"] = "ok" if ok else "warn"
            if r.returncode == 3:
                steps[-1]["queued"] = True
                steps[-1]["stdout"] = ((r.stdout or "")
                                       + "\n（退出码 3：已提交异步，等网关回调落盘）")[:2000]
            steps[-1]["finished_at"] = _deps.time.strftime("%Y-%m-%d %H:%M:%S")
            steps[-1]["stdout"] = _merge_step_stdout(steps[-1], r.stdout)
            steps[-1]["stderr"] = (r.stderr or "")[:2000]
            if out_file and r.stdout:
                Path(out_file).parent.mkdir(parents=True, exist_ok=True)
                Path(out_file).write_text(r.stdout, encoding="utf-8")
            _notify()
            return r.stdout
        except subprocess.TimeoutExpired:
            steps[-1]["status"] = "timeout"
            steps[-1]["finished_at"] = _deps.time.strftime("%Y-%m-%d %H:%M:%S")
            steps[-1]["stderr"] = f"超过 {timeout}s 未结束"
            _notify()
            return None
        except _PipelineCancelled:
            # 必须继续冒泡：若在这里吞掉，外层 for 循环会接着出下一段视频。
            steps[-1]["status"] = "cancelled"
            steps[-1]["finished_at"] = _deps.time.strftime("%Y-%m-%d %H:%M:%S")
            steps[-1]["stderr"] = "任务已取消"
            _notify()
            raise
        except Exception as e:
            steps[-1]["status"] = "error"
            steps[-1]["stderr"] = str(e)[:500]
            _notify()
            return None

    export_args = ["node", str(SKILLS_DIR / "novel-storyboard" / "scripts" / "novel-storyboard.mjs"),
                   "export", str(board_file), "--script", str(script_file), "--protocol", "seedance"]
    if cast_dir and Path(cast_dir).exists():
        export_args += ["--char-refs", str(cast_dir)]
    export_args += ["--out", str(frames_dir)]
    _step("⑨导出seedance", export_args)
    manifest_file = frames_dir / "seedance-manifest.json"
    if not manifest_file.exists():
        return

    # 按模型族选提示词源：agnes/media-gateway 沿用 agnesPrompt（零扰动）；
    # minimax_h3 用 ⑦ 内联的 h3Prompt（含 <Picture k> 对齐指令与切点时刻）；
    # seedance 族用 ⑨ export 出的 seedance.md（【镜头N】结构化字段表，不写秒数）。
    from board import _video_profile_family, _video_prompt_kind, _video_ref_capable  # noqa: F401
    _vid_family = _video_profile_family(vid_profile)
    _prompt_kind = _video_prompt_kind(_vid_family)
    _ref_ok, _ref_why = _video_ref_capable(vid_profile, _vid_family)
    _ref_cap_warned = False
    _board_agnes = {}   # agnesPrompt（原路径，零扰动）
    _board_split = {}   # 双段提示词：{段: {"first_frame":…, "motion":…}}
    _board_h3 = {}      # h3Prompt（H3 用）
    _board_segs = {}    # segment 原对象（H3 多图要读 cuts[].frame）
    try:
        _b = json.loads(Path(board_file).read_text(encoding="utf-8"))
        for _ep in _b.get("episodes") or []:
            for _sg in _ep.get("segments") or []:
                _sid = _sg.get("id")
                if not _sid:
                    continue
                _board_segs[_sid] = _sg
                if _sg.get("agnesPrompt"):
                    _board_agnes[_sid] = _sg["agnesPrompt"]
                if _sg.get("agnesMotionPrompt") or _sg.get("agnesFirstFramePrompt"):
                    _board_split[_sid] = {
                        "first_frame": _sg.get("agnesFirstFramePrompt") or "",
                        "motion": _sg.get("agnesMotionPrompt") or "",
                    }
                if _sg.get("h3Prompt"):
                    _board_h3[_sid] = _sg["h3Prompt"]
    except Exception:
        pass
    # 把「选的模型 → 最终提示词协议」摊开给用户看，便于核对是否跟随选择。
    try:
        _vmc = ((json.loads((PROJECT_ROOT / "config" / "models.json").read_text(encoding="utf-8"))
                 .get("profiles") or {}).get(vid_profile) or {}).get("video") or {}
        _vmid = _vmc.get("model_id") or "(未配置 model_id)"
    except Exception:
        _vmid = "(读取失败)"
    steps.append({"name": "⑨提示词协议", "status": "ok",
                  "stdout": ("模型=%s（model_id=%s）→ 引擎族=%s → 提示词=%s；"
                             "每段按此协议生成，协议文件=frames/<段>/%s-prompt.json"
                             % (vid_profile, _vmid, _vid_family or "(未识别)",
                                _prompt_kind, _prompt_kind))})
    _notify()

    # P1-5 尾帧续接：cfg.video_tail_frame（默认 False）→ 段 N+1 优先用同场景段 N 的
    # 尾帧作首帧（比场景图/关键帧连贯）。默认关闭=与现有行为一字不差。
    # 注意：开关必须在「建映射」之前求值，否则映射块读到未定义名直接 NameError。
    _tail_frame_on = bool(cfg.get("video_tail_frame"))
    _tail_used = 0

    # P1-5 尾帧续接：建「段 → 同场景前一段」映射（只跨同 sceneIndex、同集），
    # 以及「段 → 尾帧落点」frames/<seg>/tail-frame.png。只在开关开启时构建。
    _tail_prev = {}
    if _tail_frame_on:
        try:
            _tail_prev = _build_tail_prev(
                json.loads(Path(board_file).read_text(encoding="utf-8")))
        except Exception:
            _tail_prev = {}

    # sceneIndex → 场景名：⑨ 可选把场景图作为首帧（config.video_first_frame）
    _scene_name_by_idx = {}
    # 角色 id → 名字：reference 多图参考模式要用定妆图目录 cast/<名字>/default/
    _cast_id2name = {}
    try:
        _art = json.loads((Path(frames_dir).parent / "art" / "art.json").read_text(encoding="utf-8"))
        _bp = json.loads(Path(board_file).read_text(encoding="utf-8"))
        _scene_name_by_idx = scene_map_from_board(_bp, _art)
        _cast_json = Path(frames_dir).parent / "characters" / "cast.json"
        if _cast_json.exists():
            _cdata = json.loads(_cast_json.read_text(encoding="utf-8"))
            _cast_id2name = {str(c.get("id")): str(c.get("name") or c.get("id"))
                             for c in (_cdata.get("characters") or []) if c.get("id")}
    except Exception:
        _scene_name_by_idx = {}

    # ⑨ 首帧模式（⑩ 前移后才可能生效）：
    #   off/False      纯文生视频（默认，兼容旧行为）
    #   scene/True     ④b 场景图作首帧（旧 video_first_frame=true）
    #   keyframe       ⑧ 关键帧作首帧；若 ⑩ 出过报告，只取 pass/warn 的帧
    #   qc_passed      严格模式：没有 QC 结果或该段帧未通过，就不给首帧（回退文生视频）
    _vff = cfg.get("video_first_frame")
    _vff_s = str(_vff).lower() if _vff not in (None, False) else ""
    _vff_mode = ("scene" if _vff is True or _vff_s in ("true", "scene", "1") else
                 "qc_passed" if _vff_s in ("qc_passed", "qc", "pass") else
                 "keyframe" if _vff_s in ("keyframe", "frame") else "off")
    # ⑨ 多图参考模式（config.video_ref_mode=reference）：文字提示词 + 人物定妆图 +
    # 场景图当参考，不锁首帧。首帧模式让输出「续拍」输入图、人物一动就崩；reference
    # 把图当身份/场景参考，画面按提示词重画，一致性更好。默认 off=零扰动。
    _ref_mode_s = str(cfg.get("video_ref_mode") or "").strip().lower()
    # 只有这些族的契约真吃「多图数组」：agnes 直连=images、H3=ref_field。<Picture k>。
    # 8799 网关要按上游厂商指定字段（实测 agnes 上游拒绝 reference_images、网关又不转发
    # images），所以网关只有 profile 显式配了 video.ref_images_field 才算支持。
    # ark/seedance 只吃单图，强开 reference 会让图被静默丢掉、退化成纯文生视频。
    # 这些事实现在只在 scripts/video_caps.py 写一遍：这里读表，profile 可覆盖。
    try:
        _vprof = ((json.loads((PROJECT_ROOT / "config" / "models.json").read_text(encoding="utf-8"))
                   .get("profiles") or {}).get(vid_profile) or {}).get("video") or {}
    except Exception:
        _vprof = {}
    try:
        from video_caps import video_caps as _video_caps, describe as _caps_describe
    except ImportError:
        def _video_caps(fam, prof=None):
            return {"multi_ref": fam in ("agnes", "minimax_h3"), "max_ref_images": VIDEO_REF_HARD_CAP,
                    "family": fam or "(unknown)", "keyframe": "exclusive", "split_prompt": True}

        def _caps_describe(fam, prof=None):
            return ""
    _vc = _video_caps(_vid_family, _vprof)
    _ref_multi_ok = bool(_vc.get("multi_ref"))
    _ref_mode_want = _ref_mode_s in ("reference", "multi", "refs")
    _ref_mode_on = _ref_mode_want and _ref_multi_ok
    # 参考模式里是否把 ⑧ 关键帧排在 images 第一位（锁首帧构图）。默认开：
    # 只传人物+场景时，构图完全交给提示词，跨镜头容易跳；video_ref_keyframe=0 可退回旧行为。
    _ref_kf_on = str(cfg.get("video_ref_keyframe", "1")).strip().lower() not in ("0", "false", "off", "no")
    # 单段参考图上限：按引擎能力表的数字为准（agnes 视频 /v1/videos 只收 5 张，第 6 张
    # 整段 400；图片链路的 6 张不是同一预算）。配置只能往下调，不能越过能力表。
    try:
        _vc_max = int(_vc.get("max_ref_images") or VIDEO_REF_HARD_CAP)
    except (TypeError, ValueError):
        _vc_max = VIDEO_REF_HARD_CAP
    try:
        _ref_max = int(cfg.get("video_ref_max") or _vc_max)
    except (TypeError, ValueError):
        _ref_max = _vc_max
    _ref_max = min(_vc_max, max(2, _ref_max))
    if _ref_mode_want:
        steps.append({"name": "⑨参考图预算", "status": "ok" if _ref_mode_on else "warn",
                      "stdout": _caps_describe(_vid_family, _vprof)
                                + ("；本次上限 %d 张" % _ref_max if _ref_mode_on else "")})
        _notify()
    # 是否在 prompt 首行说明「图1=首帧构图，其余=人物/场景」；默认开，video_ref_hint=0 可关。
    _ref_hint_on = str(cfg.get("video_ref_hint", "1")).strip().lower() not in ("0", "false", "off", "no")
    if _ref_mode_want and not _ref_mode_on:
        steps.append({"name": "⑨多图参考(已关闭)", "status": "warn",
                      "stderr": ("video_ref_mode=reference 但引擎族 %s 不支持多图参考"
                                 "（agnes 需直连 profile；8799 网关要配 ref_images_field），"
                                 "请改用视频首帧模式" % (_vid_family or "(未识别)"))})
        _notify()
    _ref_used = 0
    _ref_kf_used = 0
    # 双段提示词命中数：关键帧已进参考图的段只发「运动段」文本
    _split_motion_used = 0
    _ref_trim_warned = False
    _ref_kf_missing = 0
    # 关键帧因「人物+场景吃满预算」未入选的段数（优先级让位，不算缺失）
    _ref_kf_dropped = 0
    _ref_kf_drop_warned = False
    # 本段参考图里是否含人物定妆图（决定用哪版图序说明）
    _ref_has_chars = False
    _qc_state = {}
    if _vff_mode in ("keyframe", "qc_passed") or (_ref_mode_on and _ref_kf_on):
        try:
            _qc_state, _, _ = parse_qc_results(frames_dir.parent / "qc-results.json")
        except Exception:
            _qc_state = {}
    _ff_used, _ff_skipped = 0, 0
    _ff_skipped_segs = []  # 回退文生视频的段 ID：终态 warn 里点名，不再只留一个计数
    _empty_prompt_segs = []  # prompt 为空、根本没提交生成的段：不能静默消失
    _reused_existing = []  # 已有 mp4、本轮按续跑语义跳过重烧的段

    # only_segs 优先（精确到段，用于只补未生成 / 单段重出）；否则 only_eps 按集过滤。
    # 两者都不传时 allowed=None → 全量。
    allowed = None
    # 显式点名要重出的段/集：这些段即使已有 mp4 也要重跑（重出 = 覆盖意图）。
    _explicit_targets = bool(only_segs or only_eps)
    if only_segs:
        allowed = set(str(x) for x in only_segs)
    elif only_eps:
        allowed = set()
        try:
            _b = json.loads(Path(board_file).read_text(encoding="utf-8"))
            for _ep in _b.get("episodes") or []:
                if _ep.get("ep") in only_eps:
                    for _sg in _ep.get("segments") or []:
                        allowed.add(_sg.get("id"))
        except Exception:
            allowed = None
    # 只跑变更段（config.video_only_changed）：⑦ 写下的 change-set.json 里有
    # 新增/改动段；没有变更集（旧 run）或显式给了 only_segs/only_eps 时都不覆盖。
    # 明确「无变化」时 allowed 为空集 —— 不提交任何段，比默默全量重烧省钱。
    if allowed is None and str(cfg.get("video_only_changed", "")).strip().lower() in ("1", "true", "on", "yes"):
        try:
            try:
                from change_set import changed_segments as _changed_segments
            except ImportError:
                from webapp.change_set import changed_segments as _changed_segments
            _chg = _changed_segments(Path(board_file).parent)
        except Exception:
            _chg = None
        if _chg is None:
            steps.append({"name": "⑨只跑变更段(跳过)", "status": "warn",
                          "stderr": "未找到 storyboard/change-set.json（旧 run 或 ⑦ 未跑），本轮仍全量"})
        else:
            allowed = set(_chg)
            steps.append({"name": "⑨只跑变更段", "status": "ok" if _chg else "skip",
                          "stdout": (f"变更集 {len(_chg)} 段：" + ", ".join(sorted(_chg)[:12])
                                     + (" …" if len(_chg) > 12 else "")) if _chg
                                    else "⑦ 之后没有段内容变化，本轮不提交视频生成"})
        _notify()

    def _grade_one(seg_id, out_video, vstat):
        """单段电影质感（三层：eq + vignette + noise）。

        从主循环里抽出来是为了**异步段也能补做**：回调落盘时视频早已不在本轮
        生成窗口内，不抽出来就只能给同步生成的段做质感。
        前置门：只有 mp4 真的存在且非空才跑 ffmpeg（上游失败/预算耗尽时绝不启动）。
        """
        if not cfg.get("video_grade", True):
            return
        _p = Path(out_video)
        if vstat == "ok" and _p.exists() and _p.stat().st_size > 0:
            vid_path = _p.resolve()
            _ffmpeg = _deps._find_ffmpeg()
            if _ffmpeg:
                # 不用 _step(..., [])：空 argv 交给 run_checked → subprocess 在 Windows
                # 抛 [WinError 87]，凭空多一条 error step。这里手动插占位再回填状态。
                _qname = f"⑨质感-{seg_id}"
                _qstep = {"name": _qname, "status": "running",
                          "started_at": _deps.time.strftime("%Y-%m-%d %H:%M:%S")}
                steps.append(_qstep)
                _notify()
                _qok = _grade_single_clip(_ffmpeg, vid_path, vid_path, steps, _qname, True)
                _qstep["status"] = "ok" if _qok else "warn"
                _qstep["finished_at"] = _deps.time.strftime("%Y-%m-%d %H:%M:%S")
                _notify()
            else:
                steps.append({"name": f"⑨质感-{seg_id}", "status": "warn",
                              "stderr": "未找到 ffmpeg，跳过单段重编码"})
        else:
            steps.append({"name": f"⑨质感-{seg_id}", "status": "skip",
                          "stderr": "视频未产出（上游失败/预算耗尽），跳过质感，待修好上游后续跑"})
            _notify()

    try:
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
        # 失败段重新入队，连败 5 段冷却 20 分钟再来一轮，直到队列清空。
        # 队满/配额耗尽是暂时性的，直接熔断会把本次任务后面几十段全丢掉。
        from collections import deque as _deque
        _queue = _deque(seg for seg in manifest
                        if allowed is None or seg.get("segment") in allowed)
        _consec_fail = 0
        _cool_round = 0
        _cooldown_sec = _video_cooldown_sec(cfg)
        _max_rounds = _video_max_rounds(cfg)
        _give_up = False        # 到上限后：不再重排失败段，但剩余未试过的段照常跑
        _limit_notified = False  # 上限告警只写一次，避免后续失败刷屏
        _failed_segs = []       # 最终放弃的段（写进收尾告警）
        # P73：派发前读子进程流水账。上一段撞开闸之后，后面几段没必要再各起一个
        # 进程去撞同一个必败原因 —— 那已经不是"看得见"，而是"拦得住"。
        # 默认开；video_circuit_skip=off 可退回"每段都去试"的老行为。
        _gate_on = str(cfg.get("video_circuit_skip", "on")).strip().lower() \
            not in ("0", "off", "false", "no")
        try:
            _gate_window = float(cfg.get("video_circuit_skip_window") or 900)
        except Exception:
            _gate_window = 900.0
        _gate_journal = Path(frames_dir).parent / ".circuit.jsonl"
        # P74：跨 run 记忆。本 run 的流水账只能管到这一步跑完；隔天重跑同一份稿子，
        # 还会再白撞三次同一个必败上游。记忆文件是"上一次 run 刚撞开"的短名单，
        # 默认 6 小时，video_circuit_memory_hours=0 可关掉。
        try:
            _gate_mem_h = float(cfg.get("video_circuit_memory_hours", 6) or 6)
        except Exception:
            _gate_mem_h = 6.0
        _gate_mem_ttl = max(0.0, _gate_mem_h) * 3600.0
        _gate_skipped = []      # 被闸跳过的段（收尾统一告警，绝不静默丢段）
        _gate_reason = ""
        _gate_fp = ""           # 命中的指纹（收尾写进跨 run 记忆）
        _gate_host = ""         # 命中指纹的主机（复查与成功记账用）
        # P75：闸开了不等于"后面全都不许试"。第一段被拦时**放一段真的去跑**，
        # 它才是探针：跑通了说明上游已恢复，写一条成功记录把闸当场解开，
        # 后面的段落照常跑；跑不通就保持开闸，剩下的照样跳过。
        # 代价固定为"最多白跑一段"，收益是"上游恢复后不必人工重跑整步"。
        _gate_probe_on = str(cfg.get("video_circuit_probe", "on")).strip().lower() \
            not in ("0", "off", "false", "no")
        _gate_probe_used = False
        _gate_probe_seg = ""
        # P78：复查段的结局只写一次。此前只有「撞到重试上限」才写 sidecar，
        # 而默认路径下复查段失败一次后，下一轮就被仍然开着的闸拦下（跳过），
        # 永远到不了上限 → 「复查未过」这条小标实际上不可达。现在补在跳过那一刻记。
        _gate_probe_wrote = False
        # 上一次进程崩了/被取消，上游却可能还在出片：先找回这些任务去收口，不要当新任务重提。
        _rec_segs = []
        _recovered = _recover_pending_async(frames_dir.parent)
        if _recovered:
            _rec_segs = sorted(s for s, _ in _recovered)
            steps.append({"name": "⑨视频·找回未完成", "status": "running",
                          "started_at": _deps.time.strftime("%Y-%m-%d %H:%M:%S"),
                          "stdout": "上次进程已提交但未落盘 %d 段：%s（本轮不重提，等回调）"
                                    % (len(_rec_segs), "、".join(_rec_segs))})
            _notify()
            _pending_async.extend(_recovered)
        while _queue:
            seg = _queue.popleft()
            seg_id = seg.get("segment", "")
            if seg_id in _rec_segs:
                steps.append({"name": f"⑨视频-{seg_id}", "status": "ok",
                              "stdout": "上游已在出片（上次进程遗留任务），跳过重提"})
                _notify()
                continue
            # 每段的显式检查点：即使某一步的异常被吞掉，也不会继续往下一段烧钱
            _deps._check_cancelled(job_id or _current_job_id(), f"⑨视频-{seg_id}")
            # P73 派发前闸门：跳过不是丢弃 —— 段名照写进步骤、状态 skip、
            # 收尾再汇总一条 warn，让人一眼前知道"这些段没试，原因是上游开着闸"。
            if _gate_on:
                try:
                    from circuit_journal import gate_decision as _gate_dec
                    _gd = _gate_dec("⑨视频", path=_gate_journal, window=_gate_window,
                                    memory_ttl=_gate_mem_ttl)
                except Exception:
                    _gd = {"skip": False, "reason": ""}
                if _gd.get("skip"):
                    _gate_reason = _gd.get("reason") or _gate_reason
                    _gate_fp = _gd.get("fp") or _gate_fp
                    _gate_host = _gd.get("host") or _gate_host
                    # P75 复查：第一次被拦时放这一段真跑，成功即解闸（见上面 _gate_probe_on）
                    if _gate_probe_on and not _gate_probe_used:
                        _gate_probe_used = True
                        _gate_probe_seg = seg_id
                        steps.append({"name": f"⑨视频·开闸复查-{seg_id}", "status": "running",
                                      "started_at": _deps.time.strftime("%Y-%m-%d %H:%M:%S"),
                                      "stdout": "闸开着，但放这一段真跑去验一次上游：%s" % _gate_reason})
                        _notify()
                    else:
                        # P78：这一段就是刚验失败的复查段 —— 闸还开着，它不会再跑了，
                        # 就在这里把「复查未过」记下来，否则列表/报告上永远是"开闸中"，
                        # 没人知道到底验过没有。
                        if _gate_probe_seg == seg_id and not _gate_probe_wrote:
                            _write_video_probe(
                                frames_dir.parent, seg_id, False,
                                "复查段已试过仍失败，闸未解除：%s" % (
                                    _gate_reason or "同因开闸")[:120])
                            _gate_probe_wrote = True
                        _gate_skipped.append(seg_id)
                        steps.append({"name": f"⑨视频-{seg_id}", "status": "skip",
                                      "started_at": _deps.time.strftime("%Y-%m-%d %H:%M:%S"),
                                      "finished_at": _deps.time.strftime("%Y-%m-%d %H:%M:%S"),
                                      "stdout": "上游同因开闸，本次不再起子进程：%s" % _gate_reason})
                        _notify()
                        continue
            seedance_md = frames_dir / seg_id / "seedance.md"
            prompt_json = frames_dir / seg_id / ("%s-prompt.json" % _prompt_kind)
            prompt_text = ""
            _spl = _board_split.get(seg_id) or {}
            if _prompt_kind == "agnes":
                # 原路径逐字保留：优先 ⑦ 内联 agnesPrompt，否则 seedance.md 转 agnes
                _pj_payload = {"prompt": _board_agnes.get(seg_id) or "", "refs": {}}
                if _spl.get("first_frame"):
                    _pj_payload["first_frame_prompt"] = _spl["first_frame"]
                if _spl.get("motion"):
                    _pj_payload["motion_prompt"] = _spl["motion"]
                if _board_agnes.get(seg_id):
                    prompt_json.write_text(json.dumps(_pj_payload, ensure_ascii=False, indent=2), encoding="utf-8")
                elif seedance_md.exists():
                    _conv_args = [sys.executable, str(SCRIPTS_DIR / "convert-to-agnes.py"),
                                  "--seedance", str(seedance_md), "--out", str(prompt_json)]
                    # 与 ⑦ 内联生成同一题材来源：CLI 兜底路径不能退回写死的古装前缀。
                    _genre = ((cfg or {}).get("default_genre") or (cfg or {}).get("genre") or "")
                    _look = ((cfg or {}).get("look") or (cfg or {}).get("default_look") or "")
                    if _genre or _look:
                        _conv_args += ["--genre", _genre, "--look", _look]
                    _deps.run_checked(job_id, _conv_args,
                                timeout=60, env=env, cwd=str(PROJECT_ROOT))
                if prompt_json.exists():
                    try:
                        _pj_data = json.loads(prompt_json.read_text(encoding="utf-8"))
                        prompt_text = _pj_data.get("prompt", "")
                        # CLI 兜底出来的 json 只有 prompt：把 ⑦ 已算好的双段提示词补写进去，
                        # 保证「文件=实发」在两条路径上口径一致。
                        if _spl and (_spl.get("first_frame") or _spl.get("motion")):
                            if _spl.get("first_frame"):
                                _pj_data["first_frame_prompt"] = _spl["first_frame"]
                            if _spl.get("motion"):
                                _pj_data["motion_prompt"] = _spl["motion"]
                            prompt_json.write_text(json.dumps(_pj_data, ensure_ascii=False, indent=2),
                                                   encoding="utf-8")
                    except Exception:
                        prompt_text = ""
            elif _prompt_kind == "h3":
                # H3 官方协议：正文手写 h3Prompt（含 <Picture k> 对齐与切点时刻）。
                # 未生成时回落 agnesPrompt 并显式告警，不静默用错协议。
                prompt_text = _board_h3.get(seg_id) or ""
                if not prompt_text:
                    prompt_text = _board_agnes.get(seg_id) or ""
                    steps.append({"name": "⑨提示词回落", "status": "warn",
                                  "stderr": "%s 缺 h3Prompt，已回落 agnesPrompt（H3 对齐指令不可用）" % seg_id})
                    _notify()
                prompt_json.write_text(json.dumps({"prompt": prompt_text, "refs": {}}, ensure_ascii=False, indent=2), encoding="utf-8")
                # 兼容旧 CLI（resume_videos / run-full-pipeline）硬编码读 agnes-prompt.json
                (frames_dir / seg_id / "agnes-prompt.json").write_text(
                    json.dumps({"prompt": prompt_text, "refs": {}}, ensure_ascii=False, indent=2), encoding="utf-8")
            else:  # seedance 族：直接发 export 出的结构化镜头表，不写秒数
                if seedance_md.exists():
                    prompt_text = seedance_md.read_text(encoding="utf-8")
                elif _board_segs.get(seg_id, {}).get("blocking"):
                    # 兜底：从 board 段字段拼一份最小结构化文本（无 seedance.md 时）
                    _sg = _board_segs[seg_id]
                    prompt_text = "【人物关系与构图逻辑】%s\n%s" % (
                        _sg.get("blocking") or "", (seg.get("prompt") or ""))
                else:
                    prompt_text = _board_agnes.get(seg_id) or ""
                    steps.append({"name": "⑨提示词回落", "status": "warn",
                                  "stderr": "%s 缺 seedance.md，已回落 agnesPrompt" % seg_id})
                    _notify()
                prompt_json.write_text(json.dumps({"prompt": prompt_text, "refs": {}}, ensure_ascii=False, indent=2), encoding="utf-8")
                (frames_dir / seg_id / "agnes-prompt.json").write_text(
                    json.dumps({"prompt": prompt_text, "refs": {}}, ensure_ascii=False, indent=2), encoding="utf-8")
            if prompt_text:
                dur = min(max(int(seg.get("seconds", 10)), 4), 12)
                out_video = frames_dir / f"{seg_id}.mp4"
                # 续跑不重烧已有的段：这是「续跑」与本意「重出」的分界线。
                # 2026-12-17 实测教训：中断后从 videos 阶段续跑，⑨ 把 111 段全部
                # 重新提交（其中 49 段早已出片），既烧配额又可能把已合格的一段换成
                # 更差的。默认「已有非空 mp4 就跳过」，只有显式点名重出（only_segs/
                # only_eps）或 cfg.video_skip_existing=false 才重新提交。
                if reuse_existing_video(cfg, out_video, _explicit_targets):
                    _reused_existing.append(str(seg_id))
                    continue
                # provider_gen 内部对每个片段随机挑一个 key
                # 首帧参考图：scene=④b 场景图；keyframe/qc_passed=⑧ 关键帧（⑩ 通过后）。
                # 部分模型不支持 image 模式，provider_gen 内部会自动回落文生视频。
                _ref_args = []
                _refs = []
                _kf_ref = ""
                _ref_has_chars = False
                _ref_kf_ref_first = False
                # reference 多图参考模式：关键帧（锁构图）+ 出场角色定妆图 + 本段场景图。
                # 与首帧/尾帧互斥——开了 reference 就不走下面的 keyframe/scene/尾帧分支。
                if _ref_mode_on and _ref_ok:
                    # ① 关键帧：与 ⑧ 同一张，⑩ 有结论时跳过明确 fail/error 的帧
                    if _ref_kf_on:
                        _rkfp = pick_first_frame(frames_dir, seg_id, _qc_state or None,
                                                 require_pass=bool(_qc_state), allow_unknown=True)
                        if _rkfp:
                            _kf_ref = str(_rkfp)
                        else:
                            _ref_kf_missing += 1
                    # ② 该段所有 cut 的出场角色（去重、保序）→ cast/<名字>/default/front-full.v*.png
                    # 注意：这里的 seg 是 ⑨ export 出的 seedance-manifest 条目（cuts 是**数字**），
                    # 角色/场景索引在 board 段对象里，必须从 _board_segs 取（2026-12-16 修：
                    # 原来直接迭代 seg["cuts"] 会 TypeError 'int' object is not iterable）。
                    _bseg = _board_segs.get(seg_id) or {}
                    _cuts = _bseg.get("cuts")
                    if not isinstance(_cuts, list):
                        _cuts = []
                    _seen_chars = []
                    for _cut in _cuts:
                        for _cid in ((_cut or {}).get("characters") or []):
                            _cname = _cast_id2name.get(str(_cid))
                            if _cname and _cname not in _seen_chars:
                                _seen_chars.append(_cname)
                    _char_refs = []
                    for _cname in _seen_chars:
                        _cdir = Path(frames_dir).parent / "cast" / _cname / "default"
                        if not _cdir.is_dir():
                            _cdir = Path(frames_dir).parent / "cast" / _cname
                        _full = sorted(_cdir.glob("front-full.v*.png"))
                        if not _full:
                            _full = sorted(_cdir.glob("front-full*.png"))
                        if _full:
                            _char_refs.append(str(_full[-1]))  # 取最高版本定妆图
                    # ③ 本段场景图（场景索引同样以 board 段为准）
                    _scene_ref = ""
                    _sidx = _bseg.get("sceneIndex") or seg.get("sceneIndex")
                    _sname = _scene_name_by_idx.get(_sidx)
                    if _sname:
                        _scp = Path(frames_dir) / "scenes" / f"{_sname}.png"
                        if _scp.exists():
                            _scene_ref = str(_scp)
                    _refs = _assemble_ref_list(_kf_ref, _char_refs, _scene_ref, _ref_max)
                    _ref_has_chars = any(str(c) in _refs for c in _char_refs)
                    _ref_kf_ref_first = bool(_ref_hint_on and _kf_ref and _refs
                                             and _refs[0] == _kf_ref)
                    # 关键帧因「人物+场景已吃满上限」没进本次参考图：单独记一条，
                    # 报告里能直接看出这段是有构图锚但挤不进去，而不是关键帧缺失。
                    if _kf_ref and _refs and _kf_ref not in _refs:
                        _ref_kf_dropped += 1
                        if not _ref_kf_drop_warned:
                            steps.append({"name": "⑨参考图(关键帧未入)", "status": "ok",
                                          "stdout": ("人物+场景已达 video_ref_max=%d，"
                                                     "关键帧按优先级让位、不入参考图"
                                                     "（人物/场景一致性优先，首段即 %s）"
                                                     % (_ref_max, seg_id))})
                            _ref_kf_drop_warned = True
                            _notify()
                    if len(_refs) < ((1 if _kf_ref else 0) + len(_char_refs) + (1 if _scene_ref else 0)):
                        if not _ref_trim_warned:
                            steps.append({"name": "⑨多图参考(超上限截断)", "status": "warn",
                                          "stderr": ("单段参考图超过 video_ref_max=%d，已按"
                                                     "「人物+场景优先、关键帧只在余量时加入」"
                                                     "截掉部分图" % _ref_max)})
                            _ref_trim_warned = True
                            _notify()
                    if _refs:
                        _ref_args = ["--ref-images", ",".join(_refs)]
                        _ref_used += 1
                        if _kf_ref and _refs[0] == _kf_ref:
                            _ref_kf_used += 1
                    elif not _ref_cap_warned:
                        steps.append({"name": "⑨多图参考(无可用图)", "status": "warn",
                                      "stderr": "video_ref_mode=reference 但该段未找到关键帧/角色定妆图/场景图，回落纯文生视频"})
                        _ref_cap_warned = True
                        _notify()
                # P1-5 尾帧续接：同场景上一段的末帧（若已落盘）优先作首帧，
                # 比场景图/关键帧更连贯。仅当开关开、引擎支持参考图、尾帧确在才命中。
                _tail_hit = ""
                if _ref_mode_on and _ref_ok:
                    pass  # reference 模式已决定参考图，跳过首帧/尾帧分支
                elif _tail_frame_on and _ref_ok:
                    _prev = _tail_prev.get(seg_id)
                    if _prev:
                        _tp = Path(frames_dir) / _prev / "tail-frame.png"
                        if _tp.exists() and _tp.stat().st_size > 0:
                            _tail_hit = str(_tp)
                            _ref_args = ["--ref-image", str(_tp)]
                            _tail_used += 1
                if not _tail_hit and not (_ref_mode_on and _ref_ok):
                    # reference 模式已用 --ref-images 决定参考图，不再叠加首帧逻辑。
                    if _vff_mode != "off" and not _ref_ok:
                        # 首帧模式开着但引擎不支持：明确记一条，不再假装生效。
                        # provider_gen 也会在 set_ref_image 时打 [warn] 到步骤 stderr；
                        # 这里再加一条汇总级步骤，报告顶部告警面板能直接看到。
                        if not _ref_cap_warned:
                            steps.append({"name": "⑨首帧参考图(不可用)", "status": "warn",
                                          "stderr": _ref_why + "；本次按纯文生视频生成"})
                            _ref_cap_warned = True
                            _notify()
                    elif _vff_mode == "scene":
                        _sname = _scene_name_by_idx.get(seg.get("sceneIndex"))
                        if _sname:
                            _scp = Path(frames_dir) / "scenes" / f"{_sname}.png"
                            if _scp.exists():
                                _ref_args = ["--ref-image", str(_scp)]
                    elif _vff_mode in ("keyframe", "qc_passed"):
                        if _vff_mode == "qc_passed":
                            # 严格模式：没有 QC 结果或该段帧未通过，就不给首帧。
                            _kfp = pick_first_frame(frames_dir, seg_id, _qc_state,
                                                    require_pass=True, allow_unknown=False)
                        else:
                            # keyframe 模式：有 QC 结果时跳过明确 fail/error 的帧，
                            # 但“还没检过”的新帧要放行——单集重切后新段没跑 ⑩，
                            # 不能因为不在旧 qc-results.json 里就退化成纯文生视频。
                            _kfp = pick_first_frame(frames_dir, seg_id, _qc_state or None,
                                                    require_pass=bool(_qc_state),
                                                    allow_unknown=True)
                        if _kfp:
                            _ref_args = ["--ref-image", _kfp]
                            _ff_used += 1
                        else:
                            _ff_skipped += 1
                            _ff_skipped_segs.append(str(seg_id))
                # H3 的 h3Prompt 用 <Picture k> 对齐每段各 cut；按 cut 序号把该段
                # 所有关键帧按序传入，让对齐指令有实际图片可指。仅在 ref_field
                # 已配置（provider 真支持多图）时才传，否则上面已记「不可用」告警。
                if _prompt_kind == "h3" and _ref_ok and not _ref_mode_on and _vff_mode in ("keyframe", "qc_passed"):
                    # seg_id 形如 E01-01 → 帧在 frames/E01/E01-01-cN.png
                    _ep_dir = Path(frames_dir) / seg_id.split("-")[0] if "-" in seg_id else Path(frames_dir)
                    _seg_frames = sorted(_ep_dir.glob(f"{seg_id}-c*.png"))
                    if len(_seg_frames) > 1:
                        _ref_args += ["--ref-images", ",".join(str(p) for p in _seg_frames)]
                # 参考图定下来之后再回填 refs：原来这里写死 `refs: {}`，于是
                # agnes-prompt.json 永远看不出这段到底挂了哪张首帧（用户 2026-12-14 报障）。
                # 现在 refs 记录真正传给引擎的路径（相对 run 根），纯文生视频才留空 {}。
                _refs_actual = _refs_from_args(_ref_args, frames_dir.parent)
                for _pj in (prompt_json, frames_dir / seg_id / "agnes-prompt.json"):
                    _pj_update_refs(_pj, _refs_actual)
                # 图序说明：多图参考时告诉模型「第一张是首帧构图、其余是人物/场景」。
                # 不加这句，参考图只是一堆无标注的输入，模型可能按提示词重画而丢掉构图。
                # 关键帧没进参考图时改用「依次为人物与场景」版，绝不能把人物图说成首帧。
                _send_prompt = prompt_text
                # 双段提示词（首帧/运动）：关键帧已作第 1 张参考图时，第 0 秒构图由图片
                # 锁住，文本只发运动段；否则仍发整段（首帧描述 + 运动都写在里面）。
                prompt_text, _split_hit = _pick_split_prompt(
                    _prompt_kind, _ref_kf_ref_first, _spl, prompt_text)
                if _split_hit:
                    _send_prompt = prompt_text
                    _split_motion_used += 1
                if _ref_kf_ref_first:
                    _send_prompt = _REF_IMAGE_HINT + prompt_text
                elif _refs and _ref_hint_on:
                    _send_prompt = (_REF_IMAGE_HINT_NO_KF if _ref_has_chars
                                    else _REF_IMAGE_HINT_SCENE) + prompt_text
                if _send_prompt != prompt_text:
                    for _pj in (prompt_json, frames_dir / seg_id / "agnes-prompt.json"):
                        _pj_set_prompt(_pj, _send_prompt)
                # 画幅由 board.json 统一决定（见函数开头 VIDEO_ASPECT）
                _v_aspect = VIDEO_ASPECT
                _step(f"⑨视频-{seg_id}", [sys.executable, str(SCRIPTS_DIR / "provider_gen.py"), "video",
                                          "--profile", vid_profile, "--prompt", _send_prompt,
                                          "--out", str(out_video), "--duration", str(dur),
                                          "--resolution", cfg.get("default_resolution", "720P"),
                                          "--aspect", _v_aspect,
                                          "--fallback-profiles", vid_fb,
                                          "--max-wait", str(VIDEO_MAX_WAIT),
                                          *_async_args,
                                          *_ref_args], timeout=VIDEO_SEG_TIMEOUT)
                # 失败调度：段重新入队到队尾，连败到阈值就冷却一轮再来。
                # 必须在 ⑨质感 step 插入之前读 steps[-1]，否则读到的是质感步骤。
                _vstat = steps[-1].get("status")
                _queued = bool(steps[-1].get("queued"))
                # P75：这一段真出片了 → 给闸门写一条成功记录（"开闸之后又成功了"），
                # 并把跨 run 记忆改成"成功"。闸是单向阀的话，上游恢复了也要等满窗口，
                # 这里补上解除的那一半。
                if _vstat == "ok":
                    try:
                        from circuit_journal import note_ok as _note_ok
                        _note_ok("⑨视频", fp=_gate_fp, host=_gate_host,
                                 path=_gate_journal)
                    except Exception:
                        pass
                    if _gate_fp and _gate_mem_ttl > 0:
                        try:
                            from circuit_journal import remember as _remember_ok
                            _remember_ok("⑨视频", _gate_fp, host=_gate_host,
                                         ok=True)
                        except Exception:
                            pass
                    if _gate_probe_seg == seg_id:
                        _write_video_probe(frames_dir.parent, seg_id, True)
                        steps.append({
                            "name": "⑨视频·开闸解除",
                            "status": "ok",
                            "stdout": ("复查段 %s 出片成功，上游已恢复：闸当场解开，"
                                       "后面未跑的段照常提交（此前被拦下的段 %d 个）"
                                       % (seg_id, len(_gate_skipped))),
                        })
                        _notify()
                        _gate_reason = ""
                        _gate_fp = ""
                        _gate_probe_seg = ""
                _consec_fail, _requeue, _cool = _video_retry_on_result(
                    _consec_fail, VIDEO_FAIL_STREAK, _vstat == "ok")
                # 先判上限再决定要不要重排：到上限的那一段本身也要记为放弃，
                # 不能先 append 再关闭重试（否则它会永远留在队列里转）。
                _hit_limit = bool(_cool and _max_rounds and _cool_round >= _max_rounds)
                if _hit_limit:
                    _give_up = True
                if _requeue and not _give_up:
                    _queue.append(seg)      # 失败段留到下一轮，不跳过、不丢段
                elif _requeue:
                    _failed_segs.append(seg_id)
                    # 复查段放弃了 → 记下"这次不是误拦"，让列表小标能说清是白跑还是救回来了
                    if _gate_probe_seg == seg_id and not _gate_probe_wrote:
                        _write_video_probe(
                            frames_dir.parent, seg_id, False,
                            (steps[-1].get("stderr") or steps[-1].get("stdout") or "")[:160])
                        _gate_probe_wrote = True
                if _cool:
                    _verr = (steps[-1].get("stderr") or steps[-1].get("stdout") or "")[:220]
                    if _hit_limit:
                        if not _limit_notified:
                            steps.append({
                                "name": "⑨视频·重试上限",
                                "status": "warn",
                                "stderr": ("已冷却重试 %d 轮（约 %.1f 小时）仍有段失败：%s。"
                                           "按 cfg.video_fail_max_rounds=%d 停止重试；"
                                           "放弃的段不再重排，队列剩余 %d 段仍会各尝试一次。"
                                           "若上游需要更久，调大该值；设 0 则无限重试。"
                                           % (_cool_round,
                                              _cool_round * _cooldown_sec / 3600.0,
                                              _verr, _max_rounds, len(_queue))),
                            })
                            _notify()
                            _limit_notified = True
                        continue
                    _cool_round += 1
                    _video_cooldown(
                        _cooldown_sec, job_id, steps, _notify,
                        reason=("连续 %d 段视频失败，最后一因：%s；上游多半是队列满/配额耗尽"
                                % (VIDEO_FAIL_STREAK, _verr)),
                        pending=[s.get("segment", "") for s in _queue],
                        round_no=_cool_round)
                    continue
                # 已提交异步：文件还在网关队列里，本轮不做质感；收口阶段等回调落盘后
                # 由 `_settle_video_async` 统一补做（否则会报「未产出」的假 skip）。
                if _queued:
                    _pending_async.append((seg_id, out_video))
                    # B：异步最大在途窗口（_inflight_limit>0 才启用；0=现状「全提完再统一 settle」）。
                    # 本段已提交、已计入在途；达到上限就原地等到任一回调/轮询落盘
                    # （在途数回落到 < 上限）才放行下一段，避免上百段一次性打爆上游。
                    # 预算耗尽仍未腾出名额则照常继续提交（退化为全量提交，不丢段、不死等）。
                    if _inflight_limit > 0:
                        _inflight_drain(frames_dir.parent, _inflight_limit,
                                        job_id, _notify)
                    continue
                # ⑨后加：若 video_grade 开，则对单段再叠加电影质感（_GRADE 三层：eq + vignette + noise）
                # 前置门：只有视频真正产出 mp4 才叠加质感。上游配额耗尽/队列满时 out_video
                # 根本不存在，旧代码无条件跑 ffmpeg 降级阶梯 → 3 条 "No such file" 噪声。
                # 失败段已重排队，此处不再记 skip（20 分钟一轮会刷屏且误导）。
                _grade_one(seg_id, out_video, _vstat)
                # P1-5：段同步出片成功（含质感重编码后的最终 mp4）→ 抽末帧备给
                # 同场景下一段作首帧。抽不出静默回落，不影响出片。
                if _tail_frame_on and _vstat == "ok":
                    _extract_tail_frame(frames_dir, seg_id, out_video)
            else:
                # prompt 为空不是“已完成”：不提交生成、不占视频预算，但必须留痕。
                _empty_prompt_segs.append(str(seg_id))
                steps.append({"name": "⑨视频·空提示词", "status": "warn",
                              "stderr": "%s 的提示词为空，已跳过（未提交视频生成）" % seg_id})
                _notify()
        if _gate_skipped:
            # P74：把这次命中的指纹写进跨 run 记忆。跳过只解决了"本 run 后面几段"，
            # 记忆解决的是"过一会儿/明天再跑一次又白撞三次"。
            if _gate_fp and _gate_mem_ttl > 0:
                try:
                    from circuit_journal import remember as _remember
                    _remember("⑨视频", _gate_fp, host=_gate_host)
                except Exception:
                    pass
            _probe_note = ""
            if _gate_probe_used:
                _probe_note = ("已放 %s 先去验一次，仍失败 —— 这次不是误拦；"
                               % (_gate_probe_seg or "第一段"))
            steps.append({
                "name": "⑨视频·上游开闸跳过",
                "status": "warn",
                "stderr": ("%d 段没有尝试生成（不是失败，是被同因熔断拦下）：%s。%s原因：%s。"
                           "上游恢复后重跑本步即可补；不想跳过就把 video_circuit_skip 设 off"
                           "（跨 run 记忆用 video_circuit_memory_hours 调，设 0 关记忆；"
                           "复查段用 video_circuit_probe 关）。"
                           % (len(_gate_skipped), "、".join(_gate_skipped[:20]),
                              _probe_note, _gate_reason or "同因开闸")),
            })
            _notify()
        if _failed_segs:
            steps.append({
                "name": "⑨视频·未完成段",
                "status": "warn",
                "stderr": ("重试上限后仍有 %d 段未产出：%s。"
                           "可用「单集重跑」补跑，或调大 cfg.video_fail_max_rounds 后重跑本步。"
                           % (len(_failed_segs), "、".join(_failed_segs[:20]))),
            })
            _notify()
        # ⑨ 异步收口：所有段都提交完后一次性等回调（不是每段等），
        # 于是总耗时≈最慢一段，而不是「段数 × 超时」。
        if _pending_async:
            _settle_video_async(frames_dir, _pending_async, cfg, steps, _notify,
                                job_id=job_id, grade_one=_grade_one,
                                tail_frame_on=_tail_frame_on)
        # 异步是否真生效：参数下发 ≠ 上游接受。直连 agnes 会忽略/400 回调字段，
        # 表面「提交即释放」，实际一段一段同步等，总耗时=段数×出片时间。
        # 收尾做一次事实核对，下次别再把这件事当配置问题排查。
        if _async_args and not _pending_async:
            _adir = frames_dir.parent / ".img-async"
            _has_rec = _adir.exists() and any(_adir.glob("*.json"))
            if not _has_rec:
                steps.append({"name": "⑨异步提交·未生效", "status": "warn",
                              "stderr": ("已下发异步参数（video_submit_mode=%s），但本 run 没有任何"
                                         "异步提交记录：上游未接受回调字段，全部回落同步串行。"
                                         "总耗时≈段数×出片时间，这是 provider 能力限制，不是配置问题。"
                                         % _submit_mode)})
                _notify()
        # 参考模式优先生效时，首帧/尾帧分支本来就不执行，别再报「0 段用首帧」误导。
        if _ref_mode_on and _ref_ok:
            steps.append({"name": "⑨多图参考",
                          "status": "warn" if (_ref_kf_missing and _ref_kf_on) else "ok",
                          "stdout": (f"video_ref_mode=reference：{_ref_used} 段带参考图"
                                     f"（其中 {_ref_kf_used} 段含关键帧，{_ref_kf_dropped} 段因"
                                     f"人物+场景达上限未加关键帧），"
                                     f"{_split_motion_used} 段关键帧已锁首帧、提示词只发运动段；"
                                     f"优先级 人物/场景→有余量再加关键帧，单段上限 {_ref_max} 张"),
                          **({"stderr": "%d 段无可用关键帧（只传人物/场景）" % _ref_kf_missing}
                             if (_ref_kf_missing and _ref_kf_on) else {})})
            _notify()
        elif _vff_mode != "off":
            steps.append({"name": "⑨首帧模式",
                          "status": "warn" if _ff_skipped_segs else "ok",
                          "stdout": (f"video_first_frame={_vff_mode}：{_ff_used} 段使用首帧参考图，"
                                     f"{_ff_skipped} 段回退文生视频；⑩ 结论覆盖 {len(_qc_state)} 帧"),
                          **({"stderr": "以下段无可用首帧，已回退文生视频：" + "、".join(_ff_skipped_segs[:30])}
                             if _ff_skipped_segs else {})})
            _notify()
        if _tail_frame_on:
            steps.append({"name": "⑨尾帧续接", "status": "ok",
                          "stdout": (f"video_tail_frame=on：{_tail_used} 段以同场景上段尾帧作首帧"
                                     f"（比场景图/关键帧连贯）；其余段回落 {_vff_mode or '纯文'}")})
            _notify()
        if _reused_existing:
            steps.append({"name": "⑨续跑沿用", "status": "skip",
                          "stdout": (f"已有成片 {len(_reused_existing)} 段未重烧（续跑语义）："
                                     + "、".join(_reused_existing[:12])
                                     + (" …" if len(_reused_existing) > 12 else "")
                                     + "；要重出请点名段/集，或设 video_skip_existing=false")})
            _notify()

        # 交付完整度：状态仍可以是 done，但详情必须明确写“缺 N 段”，不能只靠日志。
        _expected_ids = [str(_s.get("segment")) for _s in manifest
                         if _s.get("segment") and (allowed is None or _s.get("segment") in allowed)]
        _produced_set = set()
        for _sid in _expected_ids:
            _vp = frames_dir / f"{_sid}.mp4"
            try:
                if _vp.exists() and _vp.stat().st_size > 0:
                    _produced_set.add(_sid)
            except Exception:
                pass
        _missing_ids = [_sid for _sid in _expected_ids if _sid not in _produced_set]
        if _expected_ids:
            _stderr_parts = []
            if _missing_ids:
                _stderr_parts.append("缺 %d 段：%s" % (len(_missing_ids), "、".join(_missing_ids[:30])))
            if _empty_prompt_segs:
                _stderr_parts.append("空提示词 %d 段：%s"
                                     % (len(_empty_prompt_segs), "、".join(_empty_prompt_segs[:30])))
            steps.append({
                "name": "⑨视频·交付完整性",
                "status": "warn" if (_missing_ids or _empty_prompt_segs) else "ok",
                "stdout": ("预期 %d 段，已产出 %d 段，缺 %d 段；空提示词 %d 段"
                           % (len(_expected_ids), len(_produced_set), len(_missing_ids),
                              len(_empty_prompt_segs))),
                **({"stderr": "；".join(_stderr_parts)} if _stderr_parts else {}),
            })
            _notify()
    except _PipelineCancelled:
        steps.append({"name": "⑨视频生成", "status": "cancelled", "stderr": "任务已取消"})
        _notify()
        raise
    except Exception as e:
        # 只把 str(e) 写进步骤时，「'int' object is not iterable」这类内部 bug 完全
        # 没有行号可查（2026-12-16 实测）。整段栈打到 stderr，步骤里仍只留一行摘要。
        try:
            import traceback as _tb
            sys.stderr.write("[⑨视频生成异常] %s\n%s\n" % (e, _tb.format_exc()[-2000:]))
            sys.stderr.flush()
        except Exception:
            pass
        steps.append({"name": "⑨视频生成", "status": "error", "stderr": str(e)[:300]})
        _notify()
