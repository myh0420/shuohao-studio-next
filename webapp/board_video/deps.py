#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""board_video 子包的唯一外部依赖入口（P187）。

被打桩的外部名字只在这里 import 一次：

  time                                        —— 假时钟（测试把 `deps.time` 换成 FakeClock）
  _beat_job / _check_cancelled / run_checked  —— job_runtime 的进度心跳与取消检查
  _find_ffmpeg / _find_ffprobe                —— grade_concat 的二进制定位

子模块一律 `from . import deps as _deps`，然后写 `_deps.time.sleep(...)` / `_deps._beat_job(...)`。

**为什么不能各自 import**：拆包后同一个名字在每个子模块里各有一份副本，测试打门面只改到门面
那一份，桩静默失效。P186 在 board 包里踩过一次（`_ep_cut_count` 自己定义的函数被 episodes 与
generate 各持一份）；外部名字的表现完全一样。判据 R11 会把「多副本名字 + 测试只打一处」列红。

新增依赖请加在这里，不要在子模块里另起一份 —— 这一层的全部价值就是「只有一份」。
"""
import sys
import time
from pathlib import Path

_WEBAPP_DIR = Path(__file__).resolve().parents[1]
if str(_WEBAPP_DIR) not in sys.path:
    sys.path.insert(0, str(_WEBAPP_DIR))

from app_state import SCRIPTS_DIR  # noqa: F401

# grade_concat 在 scripts/ 下；独立 import 本包时这里补上 sys.path
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from job_runtime import (  # noqa: F401
    _beat_job,
    _check_cancelled,
    run_checked,
)
from grade_concat import (  # noqa: F401
    _find_ffmpeg,
    _find_ffprobe,
)
