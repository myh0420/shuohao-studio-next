#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P35：把「读一遍」的建议切点变成一份**剪辑单文本**（只出字，不写盘、不提交）。

为什么单独一层：切点建议（P33）回答「哪里可以切」，剪辑单回答「这条片子切成几段」。
两者之间差三件事，都得有明确规则、都得能被单测钉住：

  1. **最短段**：建议切点常常挨得很近（一次换气、一句短台词），照单全收会剪成机关枪。
     这里给 min_shot（默认 1.0s），不够就把那个切点**撤掉**，并记下撤了哪一条、为什么。
  2. **不许悄悄丢**：撤掉的切点写在 `merged` 里，页面上逐条列出来——用户看到的是
     "机器改了你的单子"，不是"单子本来就这样"。
  3. **conf=mid 要带进成片**：P33 标了「可能切在句中」的点，如果照用，`marks` 里会
     跟着标出来；页面必须提示"这几刀可能切在句中"。

本模块不碰 ffmpeg、不碰文件系统，纯函数：输入 read.json 的 doc，输出剪辑单。
"""
from __future__ import annotations

MIN_SHOT_DEFAULT = 1.0     # 一段至少多长（秒）：低于这个数就是"机关枪剪辑"
MAX_CUTS_DEFAULT = 8       # 与 P33 的建议上限一致
EDGE_KEEP = 0.4            # 离片头片尾太近的切点不要（黑场/淡入淡出）

_CONF_RANK = {"high": 2, "mid": 1, "low": 0}


def _fmt(x):
    return "%.2f" % float(x)


def _points(doc, max_cuts):
    """取出可用的切点：只要 0.4s 之后、片尾 0.4s 之前，且彼此不重复。"""
    dur = float((doc.get("media") or {}).get("dur") or 0)
    if dur <= 0:
        return None, [], "读不到片长：不知道这条片子有多长，没法排剪辑单"
    lo, hi = EDGE_KEEP, max(EDGE_KEEP, dur - EDGE_KEEP)
    rows, seen = [], []
    for c in (doc.get("suggestions") or []):
        try:
            t = round(float(c.get("t")), 2)
        except (TypeError, ValueError):
            continue
        if not (lo <= t <= hi):
            continue
        if any(abs(t - s) < 0.30 for s in seen):
            continue
        seen.append(t)
        rows.append({"t": t, "kind": c.get("kind") or "", "conf": c.get("conf") or "mid",
                     "why": c.get("why") or "", "sil_dur": c.get("sil_dur"),
                     "sentence_end": c.get("sentence_end")})
    rows.sort(key=lambda x: x["t"])
    if max_cuts and len(rows) > max_cuts:
        # 超上限时优先留 high（留白够、压在句号后），再按时间补满
        keep = sorted(rows, key=lambda x: (-_CONF_RANK.get(x["conf"], 1), x["t"]))[:max_cuts]
        keep.sort(key=lambda x: x["t"])
        rows = keep
    return dur, rows, ""


def build(doc, min_shot=MIN_SHOT_DEFAULT, max_cuts=MAX_CUTS_DEFAULT):
    """read.json → 剪辑单。

    返回：
      ok       : 能不能出单（不能就给 why，别给一份假单）
      text     : 直接可粘进剪辑框的多行文本（0-3.20 这种，与 cut 支路解析器同口径）
      ranges   : [{i,start,end,dur,from_cut}]
      marks    : 保留的切点（含 conf/why，给页面标"可能切在句中"）
      merged   : 被撤掉的切点（含为什么）
      stats    : 段数 / 总长 / 最短段 / 最长段 / mid 条数
      note     : 一句人话（这份单是机器提的，人还能改）
    """
    dur, cuts, why = _points(doc, max_cuts)
    if dur is None:
        return {"ok": False, "why": why, "text": "", "ranges": [], "marks": [],
                "merged": [], "stats": {}, "note": ""}
    if not cuts:
        return {"ok": False, "why": "这条片子没有可用切点（几乎不留白，或者没跑出建议）",
                "text": "", "ranges": [], "marks": [], "merged": [],
                "stats": {}, "note": ""}

    try:
        min_shot = max(0.2, float(min_shot))
    except (TypeError, ValueError):
        min_shot = MIN_SHOT_DEFAULT

    kept = list(cuts)
    merged = []
    # 撤切点：每次找当前最短的一段，撤掉它两端里"更不值得留"的那个切点。
    # 低 conf（可能切在句中）先撤；同 conf 时撤左侧（保证片头那段先长起来）。
    while True:
        bounds = [0.0] + [c["t"] for c in kept] + [dur]
        segs = [(bounds[i], bounds[i + 1]) for i in range(len(bounds) - 1)]
        if not segs:
            break
        short = [(b - a, i) for i, (a, b) in enumerate(segs) if (b - a) < min_shot - 1e-9]
        if not short or not kept:
            break
        _, si = min(short)
        # 这一段的两端：左边界是 kept[si-1]，右边界是 kept[si]（不存在就只能是右）
        left = kept[si - 1] if si - 1 >= 0 else None
        right = kept[si] if si < len(kept) else None
        pick = None
        if left and right:
            lr = _CONF_RANK.get(left["conf"], 1)
            rr = _CONF_RANK.get(right["conf"], 1)
            pick = left if lr <= rr else right
        else:
            pick = left or right
        if pick is None:
            break
        kept = [c for c in kept if c is not pick]
        merged.append({"t": pick["t"], "conf": pick["conf"], "kind": pick["kind"],
                       "why": pick["why"],
                       "reason": "切出来只有 %.2fs（最短要 %.2fs），这一刀撤掉" % (
                           min(b - a for a, b in segs), min_shot)})

    bounds = [0.0] + [c["t"] for c in kept] + [dur]
    ranges = []
    for i in range(len(bounds) - 1):
        a, b = bounds[i], bounds[i + 1]
        ranges.append({"i": i + 1, "start": round(a, 2), "end": round(b, 2),
                       "dur": round(b - a, 2),
                       "from_cut": kept[i - 1]["t"] if i - 1 >= 0 else None})
    text = "\n".join("%s-%s" % (_fmt(r["start"]), _fmt(r["end"])) for r in ranges)

    durs = [r["dur"] for r in ranges]
    mid = [c for c in kept if c["conf"] == "mid"]
    stats = {
        "dur": round(dur, 2),
        "cuts_kept": len(kept),
        "cuts_offered": len(cuts) + len(merged),
        "cuts_dropped": len(merged),
        "ranges": len(ranges),
        "sum_dur": round(sum(durs), 2),
        "min_shot": round(min(durs), 2) if durs else 0,
        "max_shot": round(max(durs), 2) if durs else 0,
        "mid_marks": len(mid),
        "min_shot_rule": round(min_shot, 2),
        "transcribed": bool((doc.get("stats") or {}).get("transcribed")),
    }
    notes = ["这份剪辑单是机器按留白和建议切点排的，点「开始剪」之前你可以随便改"]
    if not stats["transcribed"]:
        notes.append("⚠ 这条没转录成功：切点只按留白挑，挡不住句中的换气")
    if mid:
        notes.append("⚠ 有 %d 个切点标着「可能切在句中」——照用就会切在字上，建议逐条看" % len(mid))
    if merged:
        notes.append("撤掉了 %d 个切点（切出来不足 %.2f 秒）" % (len(merged), min_shot))
    return {"ok": True, "why": "", "text": text, "ranges": ranges,
            "marks": kept, "merged": merged, "stats": stats,
            "note": "；".join(notes)}


def summarize(res):
    """一行字，给提交回执/日志用（不要多于 60 字）。"""
    if not res.get("ok"):
        return "没出单：%s" % (res.get("why") or "")
    st = res.get("stats") or {}
    return "%d 段 / 共 %.2fs / 最短 %.2fs / 撤 %d 刀 / 可能切句中 %d 刀" % (
        st.get("ranges") or 0, st.get("sum_dur") or 0, st.get("min_shot") or 0,
        st.get("cuts_dropped") or 0, st.get("mid_marks") or 0)


def parse_back(text):
    """反向自检：出的单必须能被 cut 支路的解析器原样读懂（口径一致的证明）。"""
    from lanes.cut import parse_edits
    return parse_edits(text, 10 ** 6)
