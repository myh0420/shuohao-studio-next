#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P185 从 talk.py 拆出的公共底座：常量、ctx 配置、HUD 口径、chrome/clip 信号量、TTS 引擎状态

拆出原因：talk.py 到 2284 行、64 个函数，T5 一个函数就 239 行，改一处要翻半本书。
按函数级依赖图（0 个多节点强连通分量）切成 core / view / beats / probe / finalcache /
steps_text / steps_board / motion / finalize 九块，本文件是 core 块。
函数体与原文件逐字一致，只是搬了位置。

依赖 （无：本模块是底座）。对外统一由 talk.py 门面 re-export，`from lanes.talk import xxx` 一行不用改。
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


SCRIPTS_DIR = Path(__file__).resolve().parents[3] / "scripts"


def voice_status(engine=None, voice=None):
    """edge-tts 到底能不能出声（提交前检查用，P27）。返回 (ok, 说明)。

    为什么不自己 try-import：`scripts/voice_track.py::_ensure_edge_tts` 里有一段
    "补用户级 site-packages 再试一次"的兼容逻辑（`PYTHONNOUSERSITE=1` 的控制台里
    会漏掉用户级包）。判据必须和真跑同源，否则会出现"检查说没事、跑起来静音"。
    """
    eng = str(engine or "").strip().lower()
    if eng in ("edge", "edge_tts"):
        eng = "edge-tts"          # 白名单里的别名也会走到这里
    if eng != "edge-tts":
        return True, "engine=%s（不需要 edge-tts）" % (eng or "auto")
    try:
        import voice_track
    except Exception as e:                       # scripts 不在 sys.path 时不该拦提交
        return True, "voice_track 不可导入（%s），跳过检查" % e
    try:
        mod = voice_track._ensure_edge_tts()
    except Exception as e:
        return False, ("edge-tts 不可用（%s）—— 装上它（python -m pip install edge-tts），"
                       "或把语音引擎切到 stub（会没有声音）" % e)
    # 包在，但音色名不认，照样是“每句 Invalid voice → 静音出片”（P27 实测那个坑）
    if voice is not None and str(voice).strip():
        vok, vid = voice_track.voice_ok(voice)
        if not vok:
            # P120：说清"你填的是什么、该长什么样"，别只说"不是 voice id"。
            # 现场那条 `zh-CN-liaoning-XiaobeiNeural` 其实是**下拉里给的真 id**，
            # 错的是判据不是人——所以文案要先举地域段这种写法。
            why = ""
            try:
                why = voice_track.voice_why(voice)
            except Exception:
                why = ""
            return False, (why or ("音色 %r 不是 edge-tts 的 voice id（形如 "
                                   "zh-CN-YunjianNeural，或带地域的 "
                                   "zh-CN-liaoning-XiaobeiNeural）；用下拉里的音色，或直接填 id"
                                   % str(voice)))
    ver = getattr(mod, "__version__", "") or ""
    return True, "edge_tts %s" % (ver or "已安装")

# Chrome 实例池：进程内信号量（任务都跑在同一个 webapp 进程的线程里）。
# html 通道每条任务起一个 headless Chrome 逐帧截图，开多了只会互相抢 CPU；
# 池大小取 chrome_pool（默认 2），改池大小时按值重建——不同大小的信号量不能混用。
_CHROME_SEM = None
_CHROME_SEM_N = None
_CHROME_SEM_LOCK = threading.Lock()


def _chrome_sem(pool):
    global _CHROME_SEM, _CHROME_SEM_N
    try:
        n = int(pool or 0)
    except (TypeError, ValueError):
        n = 0
    if n <= 0:
        return None            # 0 = 不限
    with _CHROME_SEM_LOCK:
        if _CHROME_SEM is None or _CHROME_SEM_N != n:
            _CHROME_SEM = threading.Semaphore(n)
            _CHROME_SEM_N = n
        return _CHROME_SEM


# 片段编码名额：T5 的 13 个镜头片段彼此独立，顺序编时 6 核只用到 1 个多线程 x264。
# 实测 13 镜（ultrafast/c18+still）顺序 25.4s → 2 路 16.7s → 3 路 15.4s → 4 路 16.1s，
# 3 路是甜点。和 Chrome 池同一个思路：**进程内共享**一个信号量，两条口播并行时
# 共用这 3 个名额，而不是各自开 3 路把机器塞满（会跟支路并发抢核，反而变慢）。
_CLIP_SEM = None
_CLIP_SEM_N = None
_CLIP_SEM_LOCK = threading.Lock()


def _clip_sem(pool):
    global _CLIP_SEM, _CLIP_SEM_N
    try:
        n = int(pool or 0)
    except (TypeError, ValueError):
        n = 0
    if n <= 0:
        return None            # 0 = 不限
    with _CLIP_SEM_LOCK:
        if _CLIP_SEM is None or _CLIP_SEM_N != n:
            _CLIP_SEM = threading.Semaphore(n)
            _CLIP_SEM_N = n
        return _CLIP_SEM


# ── 小工具 ────────────────────────────────────────────────────────────────
def _cfg(ctx, key, default=None):
    # getattr：单测里的假 ctx 只实现"这一支真正用到的那几样"，没有 cfg 很正常
    v = (getattr(ctx, "cfg", None) or {}).get(key)
    return default if v in (None, "") else v


def _json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _hud_bar_h(ctx, height=None):
    """P55：进度条高度（px）。0/自动 = 按帧高 0.0035 算（1080→4、1920→7）。

    为什么不再一刀切 4px：4px 在 1080 高里占 0.37%，在 1920 高里只占 0.21%——手机上
    平台二次编码最容易抹掉的就是这种一像素级细线。比例取 0.0035，横屏 1080 正好还是
    4px（老片口径不变），竖屏 1920 变成 7px。想回到"一律 4px"就设 `talk_bar_h=4`。
    """
    try:
        bh = int(_cfg(ctx, "talk_bar_h", 0) or 0)
    except (TypeError, ValueError):
        bh = 0
    if bh > 0:
        return bh
    h = height
    if h is None:
        h = 1920 if str(_cfg(ctx, "aspect_ratio", "16:9")) == "9:16" else 1080
    try:
        import hud_overlay as _hud
        return int(_hud.bar_height(int(h)))
    except Exception:
        return 4


def _hud_cfg(ctx):
    """P54：底部进度条归谁画 + 连续复制上限，这两个开关必须一起判。

    * `talk_hud_bar`：1 = 画布画（老行为）/ 0 = 交给 T5 的 ffmpeg 画（默认）。
    * `talk_max_copy`：连续复制上限（帧）。-1 = 不限（默认），0 = 按 0.2s×fps 自动，
      给正数就是写死的帧数。

    互锁：只要进度条还在画布里，就**不能**放开不限长——那条 4px 线每帧都在动，而
    32×18 的灰度指纹看不见它，P52 实测因此把进度条冻住过 121 帧（4.0s，末端一次性跳）。
    所以画布画条时把 -1 强行压回 0.2s 上限，并留一句 warning，别让配置组合悄悄毁画面。

    P55：多返回一个条高（`talk_bar_h`，0 = 按帧高自动）。画布和 T5 必须用同一个数，
    否则"画布画的条"与"合成叠的条"一厚一薄，T6 量出来的跳变会当成画面噪声。

    返回 (hud_bar: bool, max_copy: int, bar_h: int, note: str)。
    """
    hb = str(_cfg(ctx, "talk_hud_bar", 0)) not in ("0", "False", "false", "")
    raw = _cfg(ctx, "talk_max_copy", -1)
    try:
        mc = int(raw)
    except (TypeError, ValueError):
        mc = -1
    note = ""
    if hb and mc < 0:
        mc = 0
        note = "画布里画进度条时不能放开不限长复用（会冻住），已按 0.2s 上限处理"
    return hb, mc, _hud_bar_h(ctx), note


# ── 运行快照（P14）────────────────────────────────────────────────────────
# 详情页原来直接读 voice.json / shot_plan.json / talk_report.json —— 那是"目录当前状态"。
# 续跑/复用是同一个目录接着写，于是打开上一条任务会看到后来那次的句子和时长。
# 每步跑完把"这一次的数"写进 <out>/.snapshots/<jid>.json，详情优先读它。
_STEP_KEY = {"T1": "t1", "T2": "t2", "T3": "t3", "T3.5": "t35",
             "T4": "t4", "T5": "t5", "T6": "t6"}
