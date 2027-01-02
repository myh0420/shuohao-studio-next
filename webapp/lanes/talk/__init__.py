#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""lane=talk 门面：图形口播支路的 6 个 Step（T1..T6 + T35）。

P185 拆成 9 个模块后，这里只剩管线清单、自检与显式 re-export：

  talk/core.py        常量、_cfg/_json、HUD 口径、chrome/clip 信号量、voice_status
  talk/view.py        只读视图：从盘上还原一条记录的 steps / 分镜 / 成片账
  talk/beats.py       步骤节拍：begin/attach/beat_done/end、force/skip、快照刷写
  talk/probe.py       视频时长探针与进程内缓存
  talk/finalcache.py  验片结论落盘缓存（键 / 读写 / 清理）
  talk/steps_text.py  T1 旁白 → T2 配音 → T3 排期 → T35 稿声对齐
  talk/steps_board.py T4 图板：HTML 探针、逐板出图
  talk/motion.py      PIL 摇移/缩放、动效指纹、响度归一
  talk/finalize.py    T5 合成 → T6 质检

组级依赖是 DAG（core ← view ← beats ← … ← finalize），无环。对外契约不变：
原来 `from lanes.talk import xxx` 与 `talk.xxx` 的调用一行都不用改。
这里显式列名 re-export —— 64 个函数大部分以下划线开头，`import *` 导不出来。

注意（P185）：门面上的名字都是 import 时的一份副本。测试里 `tk._xxx = fake` 这种
赋值打桩打到门面是**无效**的，必须打到真身所在的那个子模块；判据 R10 会把这类
打桩列成红项（`scripts/check_layout.py` 的 FACADES 里已登记本文件）。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import talk_core
import check_talk
import publish                       # P57：产物发布契约（临时文件 → 校验 → 原子换名）
from pipeline import Step
from job_runtime import _PipelineCancelled

from lanes import snapshot as _snap
from lanes import media_bridge as _mb   # P36：P30 原语层接线（失败自动退回旧实现）
from lanes import heartbeat as _hb      # P60：阶段心跳（"第几帧/多久没动"，失败静默）


from .core import (  # noqa: F401
    SCRIPTS_DIR,
    _CHROME_SEM,
    _CHROME_SEM_N,
    _CHROME_SEM_LOCK,
    _CLIP_SEM,
    _CLIP_SEM_N,
    _CLIP_SEM_LOCK,
    _chrome_sem,
    _clip_sem,
    _cfg,
    _json,
    _hud_bar_h,
    _hud_cfg,
    voice_status,
    _STEP_KEY,
)
from .view import (  # noqa: F401
    _shot_image,
    _view_from_disk,
    step_marks,
    load_talk_view,
)
from .beats import (  # noqa: F401
    _BEATS,
    _STEP_KEYS,
    _SNAP_ROWS,
    _beat_note_files,
    _begin,
    _attach,
    _beat_done,
    _end,
    _force_step,
    _force,
    _skip,
    _t2_dead,
    _fresh,
    _step_durs,
    _snap_flush,
    _REQ_TEXT_MAX,
)
from .probe import (  # noqa: F401
    _VIDEO_PROBE_CACHE,
    _VIDEO_PROBE_LOCK,
    _VIDEO_PROBE_CACHE_CAP,
    _probe_video_cached,
    _FFPROBE_EXE,
    _ffprobe_exe,
    _probe_video,
    _probe_video_uncached,
    _clip_ok,
    _stat_key,
)
from .finalcache import (  # noqa: F401
    _FINAL_CACHE_DIR,
    _FINAL_CACHE_VER,
    _FINAL_CACHE_CAP,
    _final_cache_dir,
    _witness_ok,
    _final_cache_key,
    key_env,
    _final_cache_read,
    _final_cache_write,
    clear_final_cache,
    _final_ok,
    _final_ok_uncached,
    final_verdict_cached,
)
from .steps_text import (  # noqa: F401
    _t1_narration,
    _guess_title,
    baseline_file,
    _voice_reusable,
    _t2_voice,
    _t3_plan,
    _t35_align,
)
from .steps_board import (  # noqa: F401
    _PROBE_CACHE,
    _PROBE_LOCK,
    _PROBE_STAT,
    PROBE_TTL_OK,
    PROBE_TTL_BAD,
    _probe_key,
    _html_probe_ok,
    _write_t4,
    _finish_t4,
    _art_args,
    _scene_args,
    _t4_boards,
)
from .motion import (  # noqa: F401
    _PIL_ZOOM,
    _PIL_SUPER,
    _PIL_CRF,
    _PIL_PRESET,
    _PIL_TUNE,
    _MOTION_DIR,
    _motion_dir,
    _dir_mode_of,
    _zoom_of,
    _motion_sig,
    _pil_motion,
    _motion_stale,
    _loudnorm_af,
)
from .finalize import (  # noqa: F401
    _sub_coverage,
    _t5_assemble,
    _t6_check,
)

TALK_PIPELINE = [
    # 支路不使用 gate：stage_plan 对它无意义，Step.should_run 恒真
    Step("T1 口播稿", _t1_narration),
    Step("T2 语音轨", _t2_voice),
    Step("T3 图形编排", _t3_plan),
    Step("T3.5 稿声对齐", _t35_align),
    Step("T4 图板渲染", _t4_boards),
    Step("T5 合成", _t5_assemble),
    Step("T6 自检", _t6_check),
]


# ── 交付自检（替代 drama 的 artifact_checks，避免"缺 board"误报）────────────
def checks_talk(steps, output_path, include_delivery=False):
    out = Path(output_path)
    # 取消/失败的任务不该再被"交付不完整"追着骂：那不是缺陷，是用户按了停止
    if any(s.get("status") in ("cancelled", "timeout") for s in (steps or [])):
        steps.append({"name": "交付自检(口播)", "status": "skip",
                      "stderr": "任务已取消，不判交付完整度"})
        return
    # P29：全静音主动停在 T2，后面本来就没烧——这时再报"缺成片/缺 frames"是复读失败原因
    if any(str(s.get("name") or "").startswith("T2") and s.get("status") == "fail"
           for s in (steps or [])):
        steps.append({"name": "交付自检(口播)", "status": "skip",
                      "stderr": "T2 一句都没出声，后面没烧，不判交付完整度（原因见 T2）"})
        return
    problems = []
    mp4 = out / "final" / "E01.mp4"
    if not mp4.exists():
        problems.append("缺 final/E01.mp4")
    for f in ("narration.json", "voice.json", "shot_plan.json"):
        if not (out / f).exists():
            problems.append("缺 %s" % f)
    # P59：对齐是增强项，缺了不算缺产物；但"对齐跑过且失败"必须说出来——
    # 否则字幕会静悄悄回落到按字数断行，用户只看到"这版字幕又变难看了"。
    try:
        _adoc = _json(out / "align.json") if (out / "align.json").exists() else None
        if isinstance(_adoc, dict) and _adoc.get("ok") is False:
            problems.append("稿声对齐没成：%s" % str(_adoc.get("why") or "")[:80])
    except Exception:
        pass
    # 产物齐了不等于片子能用：T6 的硬指标不通过时，交付结论必须跟着降级，
    # 否则"字幕没烧进画面/成片没声音"会被一行"产物齐全"盖过去。
    rep = {}
    try:
        rep = _json(out / "talk_report.json")
    except Exception:
        rep = {}
    if rep.get("ok") is False:
        bad = rep.get("problems") or []
        problems.append("质检未通过：" + ("；".join(str(x) for x in bad[:3]) or "见 talk_report.json"))
    if problems:
        steps.append({"name": "交付自检(口播)", "status": "warn",
                      "stderr": "；".join(problems)})
    else:
        steps.append({"name": "交付自检(口播)", "status": "ok",
                      "stdout": "口播产物齐全"})
