#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P185 从 talk.py 拆出的视频时长探针：ffprobe 调用与进程内缓存

拆出原因：talk.py 到 2284 行、64 个函数，T5 一个函数就 239 行，改一处要翻半本书。
按函数级依赖图（0 个多节点强连通分量）切成 core / view / beats / probe / finalcache /
steps_text / steps_board / motion / finalize 九块，本文件是 probe 块。
函数体与原文件逐字一致，只是搬了位置。

依赖 （无）。对外统一由 talk.py 门面 re-export，`from lanes.talk import xxx` 一行不用改。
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



# ── 「文件在」≠「文件能用」────────────────────────────────────────────────
# 续跑的跳过判断如果只看 mtime + 非空，就会把上次中断留下的半截视频当成品。
# 2026-12-21 实测：T5 跑到一半被停，留下 002.mp4 / 003.mp4 两条没有 moov 的
# 半截片段；续跑时它们"比图板新"，被直接沿用，concat 时 ffmpeg 只打一行
# "moov atom not found" 就跳过这两镜、**仍然 exit 0** —— 结果是 19.3s 的成片
# 里只有 3.4s 有画面（视频包只到 3.43s），而 T5 / T6 / 交付自检全报 ok。
# 所以这里统一用 ffprobe 数视频包：读不出来 = 截断，帧数不够 = 半截。
_FFPROBE_EXE = None


def _ffprobe_exe():
    """P169：走共享的 which 缓存。

    P166 量过：`shutil.which` 在 Windows 上要把 PATH 每个目录 × 每个 PATHEXT 都 exists
    一遍，项目又在机械盘，**首调 915 毫秒**。P166 只把这条缓存铺到了 media/base 与
    reverse.py，talk 这里漏了——于是进程起来后第一次点「预测」，光找 ffprobe 就 0.9 秒。
    """
    global _FFPROBE_EXE
    if _FFPROBE_EXE is None:
        try:
            from media.base import which_cached as _which_cached
            _FFPROBE_EXE = _which_cached("ffprobe") or ""
        except Exception:                    # noqa: BLE001  拿不到就退回原生
            _FFPROBE_EXE = shutil.which("ffprobe") or ""
    return _FFPROBE_EXE or None


# P166：验片结果按 (路径, 字节数, mtime_ns) 记在进程里。
#
# 为什么：一次 ffprobe 要 1.6 秒（`-count_packets` 得把 19 秒 1080p 的包索引走一遍，
# 项目还在机械盘）。而"这条成片能不能沿用"这件事，详情页要问一次、预测要问一次、
# 提交前体检又要问一次，点开一条记录就要起 3 个 ffprobe 子进程 ≈ 4.9 秒。
# 键里带 size+mtime：文件一改键就变，不存在"拿旧结论判新文件"。
# 量不出来（None）也照缓存 —— 缺 ffprobe 这件事不会在一分钟内变。
#
# P185 改名（原名 `_PROBE_CACHE` / `_PROBE_LOCK`）：本文件 L958 还有一组同名定义，
# 服务 HTML 探针缓存，**后定义的那组把这一组的 dict 整个顶掉了**，于是
#   · `_probe_video_cached` 写进去的 (ts, res) 元组会被 `_html_probe_ok` 的
#     LRU 裁剪按 ["at"] 取值 → TypeError；
#   · 视频缓存超过 400 条时 `clear()` 会把 HTML 探针缓存一起清掉（每个 T4 白重算）。
# 两组共用一张表是历史事故，不是设计。拆成子包前必须先分开（各回各家），
# 否则拆完两份真源各自独立，反而会让"清缓存"变成清错地方 —— 见 P185 报告第二节。
_VIDEO_PROBE_CACHE: dict = {}
_VIDEO_PROBE_LOCK = threading.Lock()
_VIDEO_PROBE_CACHE_CAP = 400


def _probe_video_cached(key, fn):
    """注意：`_probe_video` 是热路径，缓存放在它外面，判据一个字节都不改。"""
    if key is not None:
        hit = _VIDEO_PROBE_CACHE.get(key)
        if hit is not None:
            return dict(hit[1]) if isinstance(hit[1], dict) else hit[1]
    res = fn()
    if key is not None:
        with _VIDEO_PROBE_LOCK:
            if len(_VIDEO_PROBE_CACHE) >= _VIDEO_PROBE_CACHE_CAP:
                _VIDEO_PROBE_CACHE.clear()
            _VIDEO_PROBE_CACHE[key] = (time.time(), res)
    return res


def _stat_key(path):
    """验片缓存的键：文件身份 + **量片工具还在不在**。

    带 `_ffprobe_exe()` 不是多余：缓存里存的是"有 ffprobe 时量出来的结论"，
    装工具/丢工具之后这个结论就不成立了（缺 ffprobe 必须回 None，让调用方退回
    "文件在就算"，而不是拿旧的包数去判）。单测 `selftest_talk_resume.py` 里那两条
    "伪装成没装 ffprobe"的用例，靠的就是这一位把缓存顶开。
    """
    try:
        st = Path(path).stat()
        return (str(path), st.st_size, st.st_mtime_ns, _ffprobe_exe() or "")
    except OSError:
        return None


def _probe_video(path):
    """量一条视频（结果带缓存，判据与三态语义不变），返回 {"packets", "dur", "sec"}。"""
    return _probe_video_cached(_stat_key(path), lambda: _probe_video_uncached(path))


def _probe_video_uncached(path):
    """量一条视频，返回 {"packets", "dur", "sec"}。

    三种"量不出来"必须分开，否则会把坏文件当好的：
      * 没装 ffprobe          → 返回 None（调用方退回"文件在就算"）
      * 文件读不出来（无 moov / 无视频流）→ 返回 {"broken": True}（调用方判坏）
      * 正常                  → 返回真实包数
    第一版把"读不出来"也当成 None，结果续跑照样沿用了那两条截断片段，
    成片依旧只有 3.4s 画面（2026-12-21 实测，等于没修）。
    """
    exe = _ffprobe_exe()
    p = str(path)
    if not exe:
        return None
    # P36：先走原语层（scripts/media/probe），三态语义与下面这段逐条对齐；
    # 原语不可用/没装 ffprobe 时返回 None，原样落到旧实现，不改变任何判据。
    _via = _mb.probe_clip(p)
    if _via is not None:
        return _via
    if not Path(p).is_file():
        return {"packets": 0, "dur": 0.0, "sec": 0.0, "broken": True}
    try:
        r = subprocess.run(
            [exe, "-v", "error", "-select_streams", "v:0", "-count_packets",
             "-show_entries", "stream=nb_read_packets",
             "-show_entries", "format=duration", "-of", "json", p],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=60)
    except Exception:
        return {"packets": 0, "dur": 0.0, "sec": 0.0, "broken": True}
    if r.returncode != 0:
        return {"packets": 0, "dur": 0.0, "sec": 0.0, "broken": True}
    try:
        d = json.loads(r.stdout or "{}")
        st = (d.get("streams") or [None])[0]
        if not st:
            return {"packets": 0, "dur": 0.0, "sec": 0.0, "broken": True}
        n = int(st.get("nb_read_packets") or 0)
        dur = float((d.get("format") or {}).get("duration") or 0)
    except Exception:
        return {"packets": 0, "dur": 0.0, "sec": 0.0, "broken": True}
    if n <= 0:
        return {"packets": 0, "dur": 0.0, "sec": 0.0, "broken": True}
    return {"packets": n, "dur": dur, "sec": n / 30.0}


def _clip_ok(path, want_dur):
    """中间片段能不能用：能读出视频流、且帧数够（留 10% 余量）。

    量不出来（没装 ffprobe）时退回"文件在就算"：宁可放过一条可疑片段，
    也不要在缺 ffprobe 的机器上把每次续跑都变成全量重编。
    """
    p = Path(path)
    if not p.is_file() or p.stat().st_size <= 0:
        return False
    info = _probe_video(p)
    if info is None:
        return True
    if info.get("broken"):
        return False
    return info["packets"] >= max(2, int(round(float(want_dur or 0) * 30 * 0.9)))
