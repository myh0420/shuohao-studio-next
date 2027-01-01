#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""创作域门面（P4 从 server.py 抽出；P183 拆成 4 个模块后这里只剩汇总）。

真正的实现在：
  creative_core.py         imports + 剧本估时口径常量 + _episode_seconds
  creative_outline.py      大纲 / 角色 / 章节抽提
  creative_script.py       剧本生成
  creative_script_trim.py  剧本裁剪 / 扩写 / 加密 / 时长校验

对外契约不变：原来 `from creative import xxx` / `creative.xxx` 的地方一行都不用改。
这里必须显式列名 re-export —— 39 个函数绝大多数以下划线开头，`import *` 导不出来。
"""

import json
import math
import os
import re
import sys
import time
import uuid
import threading
import urllib.request
import urllib.error
from pathlib import Path

_WEBAPP_DIR = Path(__file__).parent.resolve()
if str(_WEBAPP_DIR) not in sys.path:
    sys.path.insert(0, str(_WEBAPP_DIR))

# P183：LLM 调用一律走 llm.xxx(...)，打桩点收敛到 llm 一处（说明见 creative.py 门面顶部）。
import llm
from app_state import NODE, PROJECT_ROOT
from text_utils import (_repair_json, _loads_llm, _sanitize_en,
                         rescue_scenes_from_broken_json)
from llm import (_llm_chat, _llm_spec, _call_agnes_text,
                 llm_concurrency, parallel_map)
from job_runtime import _PipelineCancelled, _current_job_id, run_checked
from story_bible import bible_block, lint_costume, apply_fixes, fallback_rewrite
from runlock import _safe_unlink

from creative_flow import ensure_scene_action, dedupe_scene_flow, merge_new_beats, split_oversize_scenes, remap_hook_beat  # noqa: F401

from creative_core import (  # noqa: F401
    SCRIPT_CPS,
    SCRIPT_ACTION_SEC,
    SCRIPT_TOL,
    _DUR_EPS,
    _SHORTFALL_RE,
    _OVERRUN_RE,
    _DIALOGUE_SHORT_RE,
    _ACTION_EMBEDDED_SPEECH_RE,
    _episode_seconds,
)
from creative_outline import (  # noqa: F401
    CHAPTER_RE,
    DIGEST_BATCH_CHARS,
    DIGEST_MAX_BATCHES,
    _STAGED_BATCH,
    _VILLAIN_BRIEF,
    _drop_orphan_scenes,
    _drop_orphan_props,
    _fix_orphan_characters,
    _outline_gen_shape_error,
    _outline_token_budget,
    _split_chapters,
    _batch_chapters,
    _digest_chapters,
    _novel_digest,
    _staged_episodes_prompt,
    _struct_villain_errors,
    _rewrite_characters,
    _parse_episodes_array,
    _fill_episodes_staged,
    _generate_outline_agnes,
)
from creative_script import (  # noqa: F401
    _villain_plan,
    _ep_villain_requirements,
    _ep_has_substance,
    _generate_script_agnes,
    _episode_structure_problem,
)
from creative_script_trim import (  # noqa: F401
    _r1,
    _dur_params,
    _episode_est,
    _over_by,
    _episode_band,
    _script_validate,
    _parse_dialogue_short,
    _parse_shortfall,
    _parse_overrun,
    _match_scene_by_idx,
    _with_scene_index,
    _trim_script_agnes,
    _slim_script_agnes,
    _split_mixed_beats,
    _sync_scene_characters,
    _fix_script_gates,
    _extend_script_agnes,
    _redensify_script_agnes,
)
