#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""分镜域门面（P186 由 2031 行单文件拆成 7 个模块）。

原 docstring 保留在这里：

    分镜域（P4 从 server.py 抽出，定义与原处逐字一致）：
    ⑦ 分镜切镜 / 调度与站位 / ⑨ 关键帧 / ⑨ 视频 / ⑧ 报告。

    依赖方向：app_state + job_runtime + story_bible + cast_anchor + grade_concat
              → 本模块 → server。本模块不 import server，可独立 import 单测。

P186 拆成 7 个模块后，这里只剩引导 import 与显式 re-export：

  board/core.py      常量口径（机位/景别/禁令/视频族）+ recipe 索引 + roll-call 参数
  board/plan.py      秒数分配、beat 分发、recipe 归一、镜头分段
  board/shots.py     清洗、fix_cut、H3 中文提示词、blocking 合并
  board/episodes.py  分集装配、剧创提示词、剧本 beat 解析
  board/checks.py    board 校验、硬检查、交付锁、风格锁、变更集
  board/report.py    board.html 渲染与 ⑧ 运行报告
  board/generate.py  ⑦ Agnes 分镜、⑨ 关键帧

组级依赖是 DAG（core ← plan/shots/checks/report ← episodes ← generate），无环。对外契约不变：
原来 `from board import xxx` 与 `board.xxx` 的调用一行都不用改。这里显式列名 re-export ——
44 个函数大部分以下划线开头，`import *` 导不出来。

注意（P186）：门面上的名字都是 import 时的一份副本。测试里 `B._xxx = fake` 这种赋值打桩
打到门面是**无效**的，必须打到真身所在的那个子模块；判据 R10 会把这类打桩列成红项
（`scripts/check_layout.py` 的 FACADES 里已登记本文件）。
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


from .core import (  # noqa: F401
    _WEBAPP_DIR,
    _CAMERA_MOVES_JSCAM,
    SHOT_SIZES_ZH,
    CAMERA_MOVES_ZH,
    CUT_CONTINUITY_LINE,
    _SHOT_SIZES,
    _STABILITY,
    _BANNED_FOR_SHOT,
    _VIDEO_NO_REF_FAMILIES,
    _VIDEO_PROMPT_BY_FAMILY,
    _SB_MJS,
    _shot_recipes_dir,
    _recipe_index,
    _recipe_assign_enabled,
    _roll_call_assign_enabled,
    _shots_args,
    _render_roll_call_args,
    _video_profile_family,
    _video_prompt_kind,
    _video_ref_capable,
    _staging_has_manual_placements,
    _h3_time,
    _as_int_pair,
    _line_chars,
    _is_offscreen_line,
    _ep_no,
    _ep_cut_count,
)
from .plan import (  # noqa: F401
    _assign_seconds,
    _normalize_recipes,
    _group_segments,
    _distribute_beats,
)
from .shots import (  # noqa: F401
    _sanitize_shot,
    _sanitize_shot_names,
    _sanitize_blocking_for_h3,
    _fix_cut,
    _build_h3_zh,
    _build_blocking,
    _blocking_strangers,
    _merge_staging_blocking,
)
from .episodes import (  # noqa: F401
    _assemble_episode,
    _enrich_agnes_prompts,
    _creative_prompt,
    _script_line_beats,
    _parse_script_beats,
    _refresh_board_blocking_from_staging,
)
from .checks import (  # noqa: F401
    _validate_board,
    _board_hard_check,
    _lock_delivery_spec,
    _check_style_lock,
    _record_change_set,
    _failed_eps_from_problems,
)
from .report import (  # noqa: F401
    render_board_html,
    _render_run_reports,
)
from .generate import (  # noqa: F401
    _generate_storyboard_agnes,
    _generate_keyframes,
)

