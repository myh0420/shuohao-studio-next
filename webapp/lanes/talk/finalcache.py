#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P185 从 talk.py 拆出的验片结论落盘缓存：键、读写、清理、证人探测

拆出原因：talk.py 到 2284 行、64 个函数，T5 一个函数就 239 行，改一处要翻半本书。
按函数级依赖图（0 个多节点强连通分量）切成 core / view / beats / probe / finalcache /
steps_text / steps_board / motion / finalize 九块，本文件是 finalcache 块。
函数体与原文件逐字一致，只是搬了位置。

依赖 `probe`。对外统一由 talk.py 门面 re-export，`from lanes.talk import xxx` 一行不用改。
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


from .probe import (  # noqa: F401  P185 拆分后按依赖图引用
    _ffprobe_exe,
    _probe_video,
    _probe_video_cached,
    _stat_key,
)
from app_state import safe_unlink  # noqa: F401  P187 运行期安全删除

# ── P169：验片结论落盘 ────────────────────────────────────────────────────
# 进程内那份（`_PROBE_CACHE`）只管"这次运行"。可"重启之后再打开同一条记录"是
# 最常见的情形：服务一起来第一次点「沿用几步」，还是要现场起 ffprobe（890ms）
# 加黑帧检测（3.2 秒，19 秒 1080p 在机械盘上解码一遍）。
#
# 结论本身是"这份文件 + 这个期望时长"的属性，只要文件没动，重启也不该重算。
# 键里必须带 ffprobe 路径与证人是否可用（P166 的教训：缺工具时量出来的 None 不能
# 拿去判"文件在就算"）。
_FINAL_CACHE_DIR = None
_FINAL_CACHE_VER = 1
_FINAL_CACHE_CAP = 2000


def _final_cache_dir():
    """放项目内的 .cache 下，不写进 out 产物目录（那目录会被质检和用户翻）。

    P169：路径直接由本文件位置推（webapp/lanes/talk.py → 上两级是项目根），
    不再 import media.base 去借它的位置 —— 那会让 media 的接线点变成两处。
    """
    global _FINAL_CACHE_DIR
    if _FINAL_CACHE_DIR is None:
        root = Path(__file__).resolve().parents[3]
        _FINAL_CACHE_DIR = root / "webapp" / ".cache" / "final-ok"
    return _FINAL_CACHE_DIR


def _witness_ok():
    """证人（mediacheck）现在能不能跑 —— 它能不能跑会改变结论，必须进键。

    P169：这里**只复用模块级那个 `_mb`**（talk.py 是 media_bridge 的唯一接线点，
    单测按这句断言守着）；再 import 一次就成两处了。
    """
    try:
        ok, _ = _mb.available()
        return "1" if ok else "0"
    except Exception:                    # noqa: BLE001
        return "?"


# 验片账的"环境那半"（P171）：ffprobe 路径 + 证人可用性。这一段首调实测
# **1500 ms**（`which` 在 Windows 上要把 PATH 每个目录 × 每个 PATHEXT 都 exists 一遍，
# 项目又在机械盘）。`_ffprobe_exe()` 自己已经有进程级缓存，所以算键本身不贵——
# 贵的是"进程起来后谁第一个来问"。这里只提供一次**提前付**的入口，由启动预热调用；
# 键本身仍照直算，不做额外 memo（否则工具装/卸在进程内会看不见，判据就带了旧环境）。
def key_env():
    """把首调那 1500 ms 付掉，返回 (ffprobe 路径, 证人可用性)。预热用。"""
    return (_ffprobe_exe() or "", _witness_ok())


def _final_cache_key(path, total):
    try:
        st = Path(path).stat()
        return "%s|%d|%d|%.3f|%s|%s" % (Path(path).as_posix(), st.st_size, st.st_mtime_ns,
                                        round(float(total or 0), 3),
                                        _ffprobe_exe() or "", _witness_ok())
    except OSError:
        return None


def _final_cache_read(key):
    if not key:
        return None
    try:
        import hashlib
        f = _final_cache_dir() / (hashlib.sha1(key.encode("utf-8")).hexdigest()[:20] + ".json")
        if not f.is_file():
            return None
        doc = json.loads(f.read_text(encoding="utf-8"))
        if int(doc.get("ver") or 0) != _FINAL_CACHE_VER or doc.get("key") != key:
            return None                       # 版本或身份不符，当作没缓存
        ok = doc.get("ok")
        if ok is True or ok is False or ok is None:
            return (ok, str(doc.get("note") or ""))
        return None
    except Exception:                        # noqa: BLE001  缓存坏掉只当没缓存
        return None


def _final_cache_write(key, res):
    if not key:
        return
    try:
        import hashlib
        d = _final_cache_dir()
        d.mkdir(parents=True, exist_ok=True)
        h = hashlib.sha1(key.encode("utf-8")).hexdigest()[:20]
        f = d / (h + ".json")
        doc = {"ver": _FINAL_CACHE_VER, "key": key, "ok": res[0], "note": res[1],
               "at": time.strftime("%Y-%m-%d %H:%M:%S")}
        # P57 的契约：产物一律走 publish 的原子写，不许裸 write_text
        publish.atomic_write_json(f, doc)
        # 上限：文件太多就按 mtime 从旧到新清（机械盘上目录项多也会慢）
        try:
            fs = sorted(d.glob("*.json"), key=lambda p: p.stat().st_mtime)
            for old in fs[:max(0, len(fs) - _FINAL_CACHE_CAP)]:
                safe_unlink(old)
        except Exception:                    # noqa: BLE001
            pass
    except Exception:                        # noqa: BLE001
        pass


def clear_final_cache():
    """给单测用：清空验片结论的盘上缓存。"""
    try:
        for f in _final_cache_dir().glob("*.json"):
            safe_unlink(f)
    except Exception:                        # noqa: BLE001
        pass


def final_verdict_cached(path, total):
    """只查账、不测量（P171）。

    明细页那一行「照上次再跑一次会怎样」要先知道"成片验过没有"。以前是直接调
    `_final_ok` —— 账上没有就现起 ffprobe + 黑帧检测，**3.5 秒**卡在用户点开
    一条没点过的片的时候。现在调用方先问这一句：
    - 有结论 → 拿结论算预测（毫秒级）；
    - 没结论（None）→ 先回"正在后台验"，把测量挪到后台，结果照旧落盘。
    语义与 `_final_ok` 完全一致，只是不触发测量。
    """
    return _final_cache_read(_final_cache_key(path, total))


def _final_ok(path, total):
    """成片能不能交付：返回 (ok, 说明)。ok 为 None 表示量不了（无 ffprobe）。

    P166：整个结论按 (路径, 字节数, mtime_ns, 期望时长) 缓存 —— 一次调用里含
    `_probe_video` 与 `_mb.cross_check` 两个子进程（各 1.6 秒级），而同一份成片
    在一次浏览里会被问两遍（详情 + 预测）。判据本身没动，只是同一状态不重复量。
    P169：除了进程内那份，结论还落一份到盘上（`webapp/.cache/final-ok`）。
    理由很实：重启服务之后第一次点「沿用几步」仍要现起 ffprobe（890ms）+ 黑帧
    检测（3.2 秒），而这时候文件根本没变过。键含 ffprobe 路径与证人可用性，
    工具来回装也不会拿旧结论判新情况。
    """
    key = _stat_key(path)
    if key is not None:
        key = key + (round(float(total or 0), 3),)
    _dkey = _final_cache_key(path, total)
    _hit = _final_cache_read(_dkey)
    if _hit is not None:
        return _hit
    res = _probe_video_cached(key, lambda: _final_ok_uncached(path, total))
    _final_cache_write(_dkey, res)
    return res


def _final_ok_uncached(path, total):
    p = Path(path)
    if not p.is_file() or p.stat().st_size <= 0:
        return False, "没有成片文件"
    info = _probe_video(p)
    if info is None:
        return None, "读不出时长（ffprobe 不可用）"
    if info.get("broken"):
        return False, "文件读不出来（没有 moov，多半是写到一半被中断）"
    want = float(total or 0)
    if want > 0 and info["sec"] < want - 0.5:
        return False, ("画面只到 %.1fs（应为 %.1fs），中间片段被截断或 concat 丢片"
                       % (info["sec"], want))
    # P36：第二名证人。不动上面这套判据，只在原语层给出**硬失败**时改判
    # （黑帧过半 / 没视频流 / 时长差 >1s）。证人缺席（None）就当没说过话。
    _verdict, _why = _mb.cross_check(p, want_dur=want or None)
    if _verdict == "bad":
        return False, "第二名证人不同意：%s" % _why
    if _verdict == "warn" and _why:
        return True, "%.1fs / %d 帧（证人：%s）" % (info["sec"], info["packets"], _why[:120])
    return True, "%.1fs / %d 帧" % (info["sec"], info["packets"])
