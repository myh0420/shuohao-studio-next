#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P183 从 creative.py 拆出的公共底座：imports + 剧本估时口径常量 + _episode_seconds。

拆出原因：creative.py 到 3200 行、39 个函数。这套常量（字/秒、动作秒、容差、四条
诊断正则）与 _episode_seconds 被 outline / script / script_trim 三块共用，单独放这里，
三块只 import 本模块、彼此不互相 import，因此无环。

口径只认这一处：任何地方要算「台词几秒」都必须引用 SCRIPT_CPS / SCRIPT_ACTION_SEC /
SCRIPT_TOL，不要再写字面量。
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

# P183：LLM 调用改成走 llm.xxx 而不是 from llm import xxx。
# 原因：本文件要按 creative_core / outline / script / script_trim 拆开，而测试用
# `mod._call_agnes_text = fake` 打桩（全库 46 处）。拆开后每个新模块各有一份
# `from llm import _call_agnes_text` 的副本，patch 任何一个都只影响那一个模块 ——
# 桩静默失效、测试假绿。改成 `llm._call_agnes_text(...)` 之后，打桩点收敛成 llm 一处，
# 拆到几个文件都同时生效。
# 下面仍保留 from llm import ... 的绑定，只为 `from creative import _call_agnes_text`
# 这类 re-export（humanize_dialogue 在用），不再参与本文件内的调用。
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


_DUR_EPS = 0.05

# ── 剧本估时口径（全文件唯一来源，2026-12-19 按实测校准）──────────────────────
# 旧值 4.5 字/秒比这批成片的实测快 40%（实测全剧 885 字 / 817 秒 = 0.98 字/秒，
# 单集最快段 3.38），导致「允许写的台词念不完」+「写少了又判欠时长去加动作」两个连锁错误。
# 3.2 落在「实测最快 3.38」与「printfilm 口径 3.0」之间。
# 任何地方要算「台词几秒」都必须引用这三个常量，不要再写字面量——曾经因为
# script.json 继承旧 run 的 params、提示词另写一套 4.5，两套口径同时生效互相拆台。
SCRIPT_CPS = 3.2
SCRIPT_ACTION_SEC = 2.5
SCRIPT_TOL = 0.15


_SHORTFALL_RE = re.compile(
    r'第\s*(\d+)\s*集欠\s*([\d.]+)\s*秒\s*[（(]\s*估\s*([\d.]+)s\s*/\s*目标\s*(\d+)s', re.I)


_OVERRUN_RE = re.compile(
    r'第\s*(\d+)\s*集超\s*([\d.]+)\s*秒\s*[（(]\s*估\s*([\d.]+)s\s*/\s*目标\s*(\d+)s', re.I)

# 台词密度门的诊断文案（skills/novel-script 的 dialogue-density 门）：
#   「第 1 集台词只有 116 字，下限 171 字」
_DIALOGUE_SHORT_RE = re.compile(
    r'第\s*(\d+)\s*集台词只有\s*(\d+)\s*字，下限\s*(\d+)\s*字')


_ACTION_EMBEDDED_SPEECH_RE = re.compile(
    r'(低声|高声|大声|小声|沉声|冷声|厉声|哑声|颤声|怒声|失声|'
    r'淡淡|冷冷|平淡|沙哑|缓缓|慢慢|忽然|突然|冷笑|苦笑|大笑|笑着|'
    r'惊呼|质问|回应|喃喃|嘟囔|嘀咕|怒吼|低吼|尖叫|惨叫|自言自语|'
    r'说|道|喊|叫|问|答|念|哼|骂|斥|吼|劝|嚷|叹|开口|出言|接话|'
    r'发声|张口|张嘴|吐出|抛出|声音|嗓音|语气)'
    r'[^：:。！？]{0,6}[：:]\s*\S{2,}'
)


def _episode_seconds(cfg=None, outline=None):
    """单集时长（秒）—— 全链路唯一口径；任何调用点都不许再自己 ×60。

    优先级（秒优先、旧分钟字段兜底）：
      1. cfg["default_episode_seconds"]   新建任务页填的秒数（唯一真相源）
      2. outline.params.secondsPerEpisode 上传/沿用大纲自带的秒数
      3. outline.params.minutesPerEpisode skills 传统字段，秒化
      4. outline["minutesPerEpisode"]     极老格式（根级）
      5. cfg["default_duration"]          旧任务 / 旧 config.json 的分钟数
      6. 120                              默认 2 分钟
    ⚠ 大纲时长字段在 `params` 里，不在根级。旧代码只读根级导致这一路恒回退到 cfg。
    """
    cfg = cfg or {}
    outline = outline or {}
    p = outline.get("params") or {}
    candidates = (
        (cfg.get("default_episode_seconds"), 1),
        (p.get("secondsPerEpisode"), 1),
        (p.get("minutesPerEpisode"), 60),
        (outline.get("minutesPerEpisode"), 60),
        (cfg.get("default_duration"), 60),
    )
    for v, mul in candidates:
        if v in (None, "", 0):
            continue
        try:
            n = int(round(float(v) * mul))
        except (TypeError, ValueError):
            continue
        if n > 0:
            return n
    return 120
