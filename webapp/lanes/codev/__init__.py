#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""支路 codev（代码视频）门面：C1 剪辑表 → C2 场景 → C4 逐帧 → C3 接触表 → C5 配乐 → C6 合成质检。

P184 拆成 7 个模块后，这里只剩汇总 + 管线清单 + 自检：

  codev_core.py     常量、_cfg/_flag/_aborted、缩放/降噪口径、gate 日志
  codev_gate.py     门禁与版本：gate open/prev/rotate/rounds、versions、补丁最小镜数
  codev_edit.py     应用补丁：changed items、字段比对、v00 目标、编辑日志
  codev_render.py   render_plan、高清混排、版本停靠、SSIM、时长探针
  codev_prev.py     上一版与钉住、重混音频
  codev_cost.py     成本账
  codev_steps.py    六步管线 C1..C6

组级依赖是 DAG（core ← gate ← edit/render ← steps），无环。对外契约不变：
原来 `from lanes.codev import xxx` 与 `codev.xxx` 的调用一行都不用改。
这里显式列名 re-export —— 68 个函数大部分以下划线开头，`import *` 导不出来。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

import codev_plan
import codev_render
import publish
from pipeline import Step

from .core import (  # noqa: F401
    SCRIPTS_DIR,
    CODEV_RENEW_MAX,
    CODEV_SAMPLE_KEEP,
    CODEV_PROBE_GRAD_MIN,
    _GATE_LOCK,
    _cfg,
    _flag,
    _aborted,
    _scale_of,
    _denoise_of,
    _edit_raw,
    _gate_log,
)
from .gate import (  # noqa: F401
    gate_open,
    _gate_by,
    gate_prev,
    gate_rounds,
    gate_rotate,
    versions,
    versions_any,
    reopen_count,
    edit_shots,
    patch_min_shot,
    prefix_missing,
    _short_table,
    _nosplit_block,
)
from .edit import (  # noqa: F401
    apply_patch,
    _changed_items,
    _item_same,
    _same_field,
    _item_val,
    _item_label,
    _item_deltas,
    _frames_ext,
    _save_v00,
    _v00_targets,
    _log_edit,
    read_edit_log,
    _log_migrations,
)
from .render import (  # noqa: F401
    render_plan,
    _render_hi_mixed,
    _park_versions,
    _unpark_versions,
    _ssim_of,
    _ssim_by_shot,
    _ssim_by_shot_timed,
    _probe_dur,
    SSIM_BUDGET_SEC_DEFAULT,
)
from .prev import (  # noqa: F401
    _sibling_prev,
    _prev_clean,
    _prev_trim,
    prev_keep_sec,
    _pinned_names,
    _pin_path,
    prev_pin_read,
    prev_pin_write,
    prev_dir_stat,
    stash_prev,
    remix_voice_only,
    PREV_KEEP_MODES,
    PREV_KEEP_DEFAULT,
    PREV_KEEP_FILES,
    PREV_PIN_DEFAULT_DAYS,
    PREV_PIN_MAX_DAYS,
)
from .cost import (  # noqa: F401
    cost_kind,
    _cost_path,
    cost_append,
    cost_bucket,
    cost_merge_plan,
    cost_merge_apply,
    cost_merge_undo,
    _COST_KEEP,
    _TRY_SEC,
)
from .steps import (  # noqa: F401
    _c1_edit,
    _c2_scene,
    _c3_contact,
    _c3s_sample,
    _c3b_gate,
    _c4_frames,
    _c5_music,
    _c6_final,
)

CODEV_PIPELINE = [
    Step("C1 剪辑表", _c1_edit),
    Step("C2 场景", _c2_scene),
    # P93：门往前挪一层——先采样（每镜 1 帧）拼表，人点头了才渲整段。
    # 门没开时这两步都是空转，顺序上等价于 P92 的 C1→C2→C4→C3→C5→C6。
    Step("C3s 采样表", _c3s_sample),
    Step("C3b 确认门", _c3b_gate),
    Step("C4 逐帧", _c4_frames),
    Step("C3 接触表", _c3_contact),
    Step("C5 配乐", _c5_music),
    Step("C6 合成质检", _c6_final),
]


def checks_codev(steps, output_path, include_delivery=False):
    """交付自检（复用 drama/talk 的那套形状：只补一行，不重复失败原因）。"""
    out = Path(output_path)
    if any(s.get("status") in ("cancelled", "timeout") for s in (steps or [])):
        steps.append({"name": "交付自检(代码视频)", "status": "skip",
                      "stderr": "任务已取消，不判交付完整度"})
        return
    if any(s.get("status") == "fail" for s in (steps or [])):
        # 上游已经失败：再报"缺成片"是复读，不提供任何信息
        return
    rep = None
    try:
        rep = json.loads((out / "codev_report.json").read_text(encoding="utf-8"))
    except Exception:
        rep = None
    if not rep:
        steps.append({"name": "交付自检(代码视频)", "status": "warn",
                      "stderr": "缺 codev_report.json（C6 没跑完）"})
        return
    info = rep.get("info") or {}
    # P91：试片的成片叫 preview.mp4，整段叫 E01.mp4。报告里记的只是**文件名**，
    # 落盘位置永远在 final/ 下——自检要把这两段拼起来找，否则每条试片都会挂
    # 一条"缺产物：preview.mp4"（盘上有，找的地方不对）。
    fin = "final/" + (info.get("final") or "E01.mp4")
    pv = float(info.get("preview_sec") or 0)
    need = ["edit.json", "frames/frames.json", fin]
    miss = [p for p in need if not (out / p).is_file()]
    if miss:
        steps.append({"name": "交付自检(代码视频)", "status": "warn",
                      "stderr": "缺产物：%s" % "、".join(miss)})
        return
    # 只报"该有却没有"的：报告里写了 music 账却找不到 wav，或写了接触表却找不到图。
    # 不开这两个门（codev_music=0 / codev_contact=0）时报告里是 null，不会误报。
    lost = []
    if info.get("music") and not (out / "audio" / "music.wav").is_file():
        lost.append("audio/music.wav")
    if info.get("contact") and not (out / "contact.jpg").is_file():
        lost.append("contact.jpg")
    if lost:
        steps.append({"name": "交付自检(代码视频)", "status": "warn",
                      "stderr": "账上有、盘上没有：%s" % "、".join(lost)})
        return
    extra = "，含接触表与配乐" if (info.get("contact") and info.get("music")) else ""
    if pv:
        extra += "，这是 %.2fs 试片（整段 %.2fs，还没渲）" % (pv, float(info.get("preview_of") or 0))
    steps.append({"name": "交付自检(代码视频)", "status": "ok",
                  "stdout": "edit.json + 帧序列 + %s 齐全（%d 镜 / %.2fs）%s"
                            % (fin, info.get("shots") or 0, info.get("total_sec") or 0, extra)})
