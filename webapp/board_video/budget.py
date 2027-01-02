#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P187 从 board_video.py 拆出的预算与节流口径：轮次上限、冷却、等待/轮询预算、已有视频复用

拆出原因：board_video.py 到 1909 行、41 个顶层符号，其中 generate_videos_for_board 一个函数
就占 994 行；② 视频段的预算/参考图/进度/清单/异步结算五件事全挤在同一个文件里，
每加一种兜底都要在 1900 行里找落点。按函数级依赖图切成 budget / probe / refs / progress /
catalog / asyncflow / generate 七块（组级 DAG 无环），本文件是 budget 块。
函数体与原文件逐字一致，只是搬了位置。

依赖 （无：本模块是底座）。对外统一由 board_video.py 门面 re-export，`import board_video` 一行不用改。

打桩纪律（P187）：本包所有对 time / job_runtime / grade_concat 的访问都走 `deps.xxx`
（`from . import deps as _deps`），不要在子模块里各自 import 这几个名字 ——
否则拆包后同一个名字会有好几份副本，测试打一处只改到一份，桩静默失效。
"""

import json
import re
import subprocess
import sys
import time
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

from job_runtime import (
    _PipelineCancelled, _check_cancelled, _current_job_id, run_checked,
    _beat_job,
)
from grade_concat import _find_ffmpeg, _find_ffprobe, _grade_single_clip


_WEBAPP_DIR = Path(__file__).resolve().parents[1]


VIDEO_COOLDOWN_SEC = 20 * 60


VIDEO_FAIL_MAX_ROUNDS = 12


def _video_max_rounds(cfg):
    """最大冷却轮数：cfg.video_fail_max_rounds 可覆盖；0 = 不设上限（一直重试）；
    非法/缺省回落 12。"""
    raw = (cfg or {}).get("video_fail_max_rounds", None)
    if raw is None or raw == "":
        return VIDEO_FAIL_MAX_ROUNDS
    try:
        n = int(raw)
        return n if n >= 0 else VIDEO_FAIL_MAX_ROUNDS
    except (TypeError, ValueError):
        return VIDEO_FAIL_MAX_ROUNDS


def reuse_existing_video(cfg, out_video, explicit_targets=False):
    """⑨ 续跑语义：这段已有非空 mp4 时是否直接沿用、不再提交生成。

    2026-12-17 教训：中断后从 videos 阶段续跑，⑨ 把 111 段全量重投（49 段早已
    出片），既烧配额，也可能把已合格的一段换成更差的。默认改为「已有就跳过」；
    只有两种情况重跑：① 调用方点名要重出这段/这集（only_segs / only_eps），
    ② 显式设 video_skip_existing=false 做全量重烧。
    """
    if explicit_targets:
        return False
    raw = str((cfg or {}).get("video_skip_existing", True)).strip().lower()
    if raw in ("0", "false", "off", "no"):
        return False
    try:
        p = Path(out_video)
        return p.exists() and p.stat().st_size > 0
    except Exception:
        return False


def _video_cooldown_sec(cfg):
    """冷却时长：cfg.video_fail_cooldown_sec 可覆盖；非法/<=0 回落 20 分钟。"""
    try:
        n = int((cfg or {}).get("video_fail_cooldown_sec") or 0)
        if n > 0:
            return n
    except (TypeError, ValueError):
        pass
    return VIDEO_COOLDOWN_SEC


VIDEO_MAX_WAIT_DEFAULT = 360
VIDEO_POLL_WAIT_DEFAULT = 900


def _seg_wait_budget(cfg):
    """单段「提交阶段」预算（秒）：cfg.video_max_wait 可覆盖，默认 360，夹在 60~1800。

    这段预算管的是「排队 / 503 退避 / 换备用模型」：队满时它必须短，失败段立刻
    重排队尾，等冷却后整轮再来，而不是在一段上白等十几分钟。

    千万不要把它当成「出片总时长」——实测（2026-12-10）上游队列有积压时单段出片要
    4~7 分钟，历史上把它和出片时间挤在同一个 240s 里，结果网关卡上排满「✓ 完成」，
    本地 0 个 mp4。已提交之后的收片预算见 `_seg_poll_budget`。

    2026-12-18 竖屏试跑把默认 240 提到 360：直连 agnes 队列满时会先等 2 轮 45s 再
    放弃，240s 里留给备用通道的只剩不到 200s，本地网关那条能出片的通道常被判
    「预算不足：timed out」而整段 warn 掉（E01-02 实测）。360 让队满段仍有 ≥300s
    走 fallback，同时不至于在一段上白等十几分钟。
    """
    try:
        n = int((cfg or {}).get("video_max_wait") or VIDEO_MAX_WAIT_DEFAULT)
    except (TypeError, ValueError):
        n = VIDEO_MAX_WAIT_DEFAULT
    return max(60, min(1800, n))


def _seg_poll_budget(cfg):
    """单段「已提交后收片」预算（秒）：cfg.video_poll_wait 可覆盖，默认 900。

    任务一旦被上游受理，成品就在路上，此时按提交预算掐断等于白丢成品。900 与网关
    `task_max_wait_sec=900` 对齐；外层子进程硬超时 = 提交预算 + 收片预算 + 余量。
    """
    try:
        n = int((cfg or {}).get("video_poll_wait") or VIDEO_POLL_WAIT_DEFAULT)
    except (TypeError, ValueError):
        n = VIDEO_POLL_WAIT_DEFAULT
    return max(60, min(3600, n))
