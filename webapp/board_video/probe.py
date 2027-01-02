#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P187 从 board_video.py 拆出的探针落盘：video_probe.json sidecar

拆出原因：board_video.py 到 1909 行、41 个顶层符号，其中 generate_videos_for_board 一个函数
就占 994 行；② 视频段的预算/参考图/进度/清单/异步结算五件事全挤在同一个文件里，
每加一种兜底都要在 1900 行里找落点。按函数级依赖图切成 budget / probe / refs / progress /
catalog / asyncflow / generate 七块（组级 DAG 无环），本文件是 probe 块。
函数体与原文件逐字一致，只是搬了位置。

依赖 （无）。对外统一由 board_video.py 门面 re-export，`import board_video` 一行不用改。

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
from . import deps as _deps  # noqa: F401  P187 打桩入口



# P75 复查段的结局要能被"不在这个函数里的人"看到（健康表、列表小标），
# 所以落成一个几百字节的 sidecar，而不是只活在局部变量里。
PROBE_STATE_NAME = "video_probe.json"


def _write_video_probe(run_dir, seg, ok, why=""):
    """把复查段的结果写进 <run>/video_probe.json（原子替换，失败静默）。

    ok=True  → 闸开时放出去的那一段真出片了，闸当场解开；
    ok=False → 放出去的那一段还是失败，"这次不是误拦"。
    只记最后一条：复查段被重排后重试成功，后写的成功覆盖前面的失败，正是想要的。
    """
    try:
        p = Path(run_dir) / PROBE_STATE_NAME
        tmp = p.with_name(PROBE_STATE_NAME + ".tmp")
        tmp.write_text(json.dumps({
            "seg": str(seg or "")[:24],
            "ok": bool(ok),
            "why": str(why or "")[:200],
            "at": _deps.time.strftime("%Y-%m-%d %H:%M:%S"),
        }, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)          # 原子替换：读的人要么读到旧的，要么读到新的
        return True
    except Exception:
        return False
