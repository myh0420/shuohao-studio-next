#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P184 从 codev.py 拆出的公共底座：常量、ctx 配置读取、中止判定、缩放/降噪口径、gate 日志

拆出原因：codev.py 到 3457 行、68 个函数，改一处要翻半本书；C6 一个函数就 561 行。
按函数级依赖图（0 个强连通分量）切成 core / gate / edit / render / prev / cost / steps
七块，本文件是 core 块。函数体与原文件逐字一致，只是搬了位置。

依赖 （无：本模块是底座）。对外统一由 codev.py 门面 re-export，`from lanes.codev import xxx` 一行不用改。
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

SCRIPTS_DIR = Path(__file__).resolve().parents[3] / "scripts"

# 改表最多给门续期几次（P95）。门是一段"人不在场就不会过去"的时间，改表说明
# 人在场——但"人在场"不能变成"门永不关门"：续期有上限，账上有次数。
CODEV_RENEW_MAX = 3
# 采样表留档保留几份（P99）。留 6 份：够"现在 / 上一版 / 上上版 / 上上上版"，
# 再多就只是把没人翻的旧图堆在产出目录里。
CODEV_SAMPLE_KEEP = 6
# 结构度低于这个值的帧，dHash 算两次都可能不同（P102）。实测本项目片子里正常画帧
# 1.8–6.5、几乎纯色 0.5，所以 0.8 只抓"基本没有可比结构"的那一类。
CODEV_PROBE_GRAD_MIN = 0.8

# gate.json 的读—改—写锁（P95）：改表线程与等门线程会同时写这份账。
_GATE_LOCK = threading.RLock()


def _cfg(ctx, key, default=None):
    v = (getattr(ctx, "cfg", None) or {}).get(key)
    return default if v in (None, "") else v


def _flag(ctx, key, default=True):
    v = str(_cfg(ctx, key, "1" if default else "0")).strip().lower()
    return v not in ("0", "false", "off", "no")


def _scale_of(ctx):
    """P123：输出倍率。1 = 原档（1080 系），2 = 4K 档。

    只认 1/2：3 倍以上是 3240×5760，逐帧截图与 x264 veryfast 都会退化成"等一夜"，
    而这条支路的定位是"当天交片"。认不出的值一律回 1，并让 C1 账里照实写。
    """
    try:
        sc = int(float(_cfg(ctx, "codev_scale", 1) or 1))
    except (TypeError, ValueError):
        sc = 1
    return sc if sc in (1, 2) else 1


def _denoise_of(ctx):
    """P129：4K 档的去噪档位。`light`（默认）/ `off`。

    为什么要给开关：P128 起 4K 档（放大倍率 ≥2）自动加 hqdn3d，账上写了降 82%、SSIM 差
    0.0012——那是"插值振铃"材质的结论。但素材是实拍纹理（石材、布料、纸张扫描）时，
    轻降噪也会把纹理抹平一点，这时候该关。**默认开着**：绝大多数片子是版面 + 字，噪点
    是放大带出来的假东西，去掉不吃亏。
    只认两个值，认不出的（拼错、空）一律回 light，账里照实写最终生效的是哪一档。
    """
    v = str(_cfg(ctx, "codev_denoise", "light") or "light").strip().lower()
    return "off" if v in ("off", "0", "false", "no", "关", "不降噪") else "light"


def _edit_raw(ctx):
    """剪辑表从哪来：`codev_edit` 优先，其次落到 ctx.text（续跑时两者都可能空）。"""
    raw = _cfg(ctx, "codev_edit", "")
    if not str(raw).strip():
        raw = getattr(ctx, "text", "") or ""
    return raw


# ── 确认门的账（P94）──────────────────────────────────────────────────
# 门是一段"人不在场就不会过去"的时间，它必须有账：几点开的、中间改过几次表、
# 谁把它推过去的、等了多久。只知道"最终 ok"等于把这段等待当成不存在。
#
# 账落在产出目录的 `gate.json`（跟着 run 走、跟着任务删），不写进 .beat.jsonl：
# 心跳账是逐秒的流水，门是一段有始有终的状态机，两者的读法不一样。
def _gate_log(out_dir, ev, **kw):
    """往 gate.json 里追加一条门的事件。读不到就新建；写不进去不该拦主链。

    P95：这里必须加锁。写这份账的有两条腿——改表的那条（HTTP 线程）和等门的那条
    （管线线程），P95 真机连改六次时撞上了：两边各自"读—改—写"，后写的把先写的
    整段盖掉，`opened_at` 变成空、事件只剩最近几条。这不是"少记一条"，
    是**门的账在关键时刻自己消失**——P93 的 `.beat.jsonl` 撕裂是同一种错误的另一面。
    """
    with _GATE_LOCK:
        p = Path(out_dir) / "gate.json"
        doc = {}
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(doc, dict):
                doc = {}
        except Exception:
            doc = {}
        doc.setdefault("v", 1)
        doc.setdefault("events", [])
        one = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "ev": ev}
        one.update(kw)
        doc["events"].append(one)
        # reopen 的累计次数要落在顶层：gate_rotate 换了新账之后，事件里只剩这一轮，
        # 累计值只能靠这个键接着数（P97-1c）。
        if ev == "reopen" and kw.get("reopens_total") is not None:
            try:
                doc["reopens_total"] = int(kw["reopens_total"])
            except Exception:
                pass
        if not doc.get("opened_at") and ev == "open":
            doc["opened_at"] = one["at"]
        if ev in ("confirm", "timeout", "cancel"):
            doc["closed_at"] = one["at"]
            doc["exit"] = ev
            if "waited" in kw:
                doc["waited"] = kw["waited"]
            # P99：把"一共等了多久"也落到顶层。只写在事件里的话，
            # 后面再追加一条 render 事件，取"最后一条事件的 waited_total"就落空了——
            # 第 7/8 轮的账里"一共 0 秒"就是这么来的。
            if kw.get("waited_total") is not None:
                doc["waited_total"] = kw["waited_total"]
        try:
            publish.atomic_write_json(p, doc)
        except Exception:
            pass
        return doc


# ── C3b 确认门（P92）─────────────────────────────────────────────────────
def _aborted(ctx):
    """确认门没过 → 后面的合成不该继续烧。"""
    return bool(getattr(ctx, "_gate_abort", False))
