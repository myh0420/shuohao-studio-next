#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""模板库：一套模板 = 骨架 × 视觉包 × 节奏，而不是一百个手写 JSON。

为什么这么做
------------
「上百套模板」如果靠手写，最后一定是 90 套同一个版式换配色——那种东西用户点两次就看出来了。
这里把模板拆成三个正交维度：
    * 骨架（skeleton）：镜头序列，决定「先说什么、后说什么」，是内容的修辞结构；
    * 视觉包（visual）：底色/前景/强调/纹样，决定「看起来像哪一类片子」；
    * 节奏（pace）：每镜秒数区间，决定「快剪还是慢叙」。
三者相乘就是套数（12×6×3 = 216）。加一套骨架只加一条，加一套配色只加一条，
新增的组合立刻全部成立——这是模型能扩张、手写不能扩张的地方。

校验是硬要求
------------
骨架里写的 board 必须在 scenes/manifest.json 里真的存在，否则渲染时静默退回论点板，
片子里就多出一块「说不清是什么」的画面。validate() 就是拦这件事。
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
MANIFEST = ROOT / "scenes" / "manifest.json"

# ── 骨架：镜头序列 ──────────────────────────────────────────────────────
# 第二列是这一镜在修辞里干什么（开场/主张/证据/对照/收束），第三列 weight 决定时长占比。
# 第一列必须是 scenes/manifest.json 里真实存在的 **board id**（hook-title / claim-board …），
# 不是 prop 短名（hook / claim）。两者差一个校验器就会静默退回论点板——validate() 就是干这个。
SKELETONS = [
    {"id": "suspense-open", "name": "悬念开场", "family": "叙事", "mood": "先抛一个没答案的问题",
     "beats": [("three-intro", "片头", 0.10), ("hook-title", "钩子", 0.20),
               ("claim-board", "主张", 0.22), ("data-card", "证据", 0.24),
               ("quote-card", "收束", 0.24)]},
    {"id": "three-step", "name": "三段递进", "family": "论证", "mood": "一步一步推到结论",
     "beats": [("hook-title", "钩子", 0.16), ("claim-board", "主张", 0.20),
               ("flow-steps", "流程", 0.24), ("claim-board", "复述", 0.20),
               ("data-card", "证据", 0.20)]},
    {"id": "dossier", "name": "档案卷宗", "family": "叙事", "mood": "翻卷宗一样一件件摆",
     "beats": [("chapter-card", "章节", 0.14), ("quote-card", "引文", 0.20),
               ("claim-board", "主张", 0.22), ("timeline-rail", "时间", 0.24),
               ("data-card", "证据", 0.20)]},
    {"id": "time-chase", "name": "时间线追凶", "family": "叙事", "mood": "把时间轴压出来",
     "beats": [("hook-title", "钩子", 0.16), ("timeline-rail", "时间", 0.30),
               ("place-map", "地点", 0.20), ("data-card", "证据", 0.20),
               ("quote-card", "收束", 0.14)]},
    {"id": "portrait", "name": "人物侧写", "family": "人物", "mood": "围绕一个人展开",
     "beats": [("hook-title", "钩子", 0.16), ("person-card", "人物", 0.26),
               ("quote-card", "引文", 0.20), ("compare-panel", "对照", 0.22),
               ("claim-board", "主张", 0.16)]},
    {"id": "data-query", "name": "数据质询", "family": "论证", "mood": "拿数字压场面",
     "beats": [("hook-title", "钩子", 0.14), ("data-card", "数据", 0.24),
               ("stat-grid", "指标", 0.26), ("compare-panel", "对照", 0.20),
               ("claim-board", "主张", 0.16)]},
    {"id": "flow-teardown", "name": "流程拆解", "family": "论证", "mood": "拆成可复现的步骤",
     "beats": [("hook-title", "钩子", 0.14), ("flow-steps", "流程", 0.30),
               ("claim-board", "主张", 0.18), ("data-card", "证据", 0.20),
               ("claim-board", "复述", 0.18)]},
    {"id": "place-restore", "name": "地点还原", "family": "叙事", "mood": "把人放回现场",
     "beats": [("hook-title", "钩子", 0.14), ("place-map", "地点", 0.24),
               ("route-map", "动线", 0.26), ("timeline-rail", "时间", 0.20),
               ("claim-board", "主张", 0.16)]},
    {"id": "verdict", "name": "对比审判", "family": "论证", "mood": "两样东西摆在一起看",
     "beats": [("hook-title", "钩子", 0.16), ("compare-panel", "对照", 0.30),
               ("data-card", "证据", 0.20), ("quote-card", "引文", 0.18),
               ("claim-board", "主张", 0.16)]},
    {"id": "chapter-long", "name": "章节长叙", "family": "叙事", "mood": "分章慢慢讲",
     "beats": [("chapter-card", "章节", 0.12), ("claim-board", "主张", 0.16),
               ("person-card", "人物", 0.20), ("timeline-rail", "时间", 0.20),
               ("quote-card", "引文", 0.18), ("data-card", "证据", 0.14)]},
    {"id": "number-volley", "name": "数字轰炸", "family": "论证", "mood": "连着甩三组数",
     "beats": [("hook-title", "钩子", 0.14), ("stat-grid", "指标", 0.26),
               ("stat-grid", "指标", 0.24), ("data-card", "数据", 0.22),
               ("claim-board", "主张", 0.14)]},
    {"id": "short-punch", "name": "收束短打", "family": "短版", "mood": "三镜说完，不留台阶",
     "beats": [("hook-title", "钩子", 0.30), ("claim-board", "主张", 0.36),
               ("quote-card", "收束", 0.34)]},
]

# ── 视觉包：底色/前景/强调/纹样 ──────────────────────────────────────────
VISUALS = [
    {"id": "cold-file", "name": "冷档案", "bg": "#0d0f13", "fg": "#e8e6e1", "dim": "#8b8f96",
     "accent": "#c9a227", "panel": "#161a21", "rule": "#2a303a", "texture": "grid"},
    {"id": "argue-white", "name": "论证白", "bg": "#f4f1ea", "fg": "#141414", "dim": "#6b6b6b",
     "accent": "#c0392b", "panel": "#e7e2d6", "rule": "#cfc7b5", "texture": "none"},
    {"id": "scene-cyan", "name": "现场青", "bg": "#0b1520", "fg": "#e6f0f7", "dim": "#7d94a6",
     "accent": "#39c2d7", "panel": "#132333", "rule": "#1f3a4d", "texture": "halftone"},
    {"id": "paper-ink", "name": "纸面墨", "bg": "#efe9dd", "fg": "#1d2521", "dim": "#5c665f",
     "accent": "#2f6b4f", "panel": "#e2dacb", "rule": "#cbc1ad", "texture": "ruled"},
    {"id": "night-violet", "name": "夜紫", "bg": "#120b1c", "fg": "#eee6f7", "dim": "#9a86b3",
     "accent": "#c46bd0", "panel": "#1b1229", "rule": "#2e2242", "texture": "diagonal"},
    {"id": "iron-grey", "name": "铁灰", "bg": "#15171a", "fg": "#dfe2e6", "dim": "#8b9099",
     "accent": "#9aa4b2", "panel": "#1d2126", "rule": "#2c3238", "texture": "vertical"},
]

# ── 节奏：每镜秒数区间 ─────────────────────────────────────────────────
PACES = [
    {"id": "fast", "name": "快剪", "sec": (3.0, 5.0), "note": "信息密度高，适合短平台"},
    {"id": "mid", "name": "中速", "sec": (5.0, 7.0), "note": "默认，听得清也跟得上"},
    {"id": "slow", "name": "慢叙", "sec": (7.0, 10.0), "note": "一句一镜，重点在留白"},
]

BY = {"skeleton": {s["id"]: s for s in SKELETONS},
      "visual": {v["id"]: v for v in VISUALS},
      "pace": {p["id"]: p for p in PACES}}


def board_ids():
    m = json.loads(MANIFEST.read_text(encoding="utf-8"))
    return {b["id"] for b in m.get("boards") or []}


def combos():
    return len(SKELETONS) * len(VISUALS) * len(PACES)


def library():
    """给界面/接口的清单（一眼能看出套数是怎么来的）。"""
    return {"skeletons": len(SKELETONS), "visuals": len(VISUALS), "paces": len(PACES),
            "combos": combos(),
            "note": "套数 = 骨架 × 视觉包 × 节奏，不是手写那么多份",
            "families": sorted({s["family"] for s in SKELETONS}),
            "textures": sorted({v["texture"] for v in VISUALS}),
            "items": [{"id": s["id"], "name": s["name"], "family": s["family"],
                       "mood": s["mood"], "shots": len(s["beats"])} for s in SKELETONS]}


def validate():
    """静态校验：返回问题清单，空表 = 这套模板模型自洽。"""
    bad = []
    have = board_ids()
    for s in SKELETONS:
        if not s["beats"]:
            bad.append("骨架 %s 没有镜头" % s["id"])
            continue
        w = sum(b[2] for b in s["beats"])
        if abs(w - 1.0) > 0.02:
            bad.append("骨架 %s 权重和 %.3f（应≈1）" % (s["id"], w))
        for b in s["beats"]:
            if b[0] not in have:
                bad.append("骨架 %s 引用了不存在的画板 %s" % (s["id"], b[0]))
            if b[2] <= 0:
                bad.append("骨架 %s 的 %s 权重非正" % (s["id"], b[0]))
    for v in VISUALS:
        for k in ("bg", "fg", "dim", "accent", "panel", "rule"):
            val = v.get(k) or ""
            if not (isinstance(val, str) and len(val) == 7 and val.startswith("#")):
                bad.append("视觉包 %s 的 %s 不是六位色值（%r）" % (v["id"], k, val))
        if v["texture"] not in ("grid", "none", "halftone", "ruled", "diagonal", "vertical"):
            bad.append("视觉包 %s 的纹样不在允许集合内" % v["id"])
    for p in PACES:
        lo, hi = p["sec"]
        if not (0 < lo < hi):
            bad.append("节奏 %s 的秒数区间不合法" % p["id"])
    seen = set()
    for s in SKELETONS:
        if s["id"] in seen:
            bad.append("骨架 id 重复：%s" % s["id"])
        seen.add(s["id"])
    return bad


def _split_sentences(text, n):
    """把稿子切成 n 段：先按标点断句，再按 n 均摊；多出来的并到前一段。"""
    import re
    parts = [p for p in re.split(r"(?<=[。！？!?；;…])", str(text or "")) if p.strip()]
    if not parts:
        parts = [str(text or "").strip() or "（空稿）"]
    groups = [[] for _ in range(n)]
    for i, p in enumerate(parts):
        groups[min(n - 1, int(i * n / max(1, len(parts))))].append(p)
    out = ["".join(g).strip() for g in groups]
    # 某段空着就往前借一句，绝不留下空镜（空镜在片子里就是一块白）
    for i in range(1, n):
        if not out[i] and out[i - 1]:
            out[i] = out[i - 1]
    return out


def build(skeleton, visual, pace, text, total_sec=None, sentences=None):
    """按 骨架×视觉×节奏 生成一份 shot 计划（可直接喂渲染）。

    返回 (plan, meta)。plan 里的 shots 与 talk 支路的 shot_plan 同名字段一致；
    sentences 给了就按句子切，不给就按传入的整段稿切。
    """
    sk = BY["skeleton"].get(skeleton)
    vi = BY["visual"].get(visual)
    pa = BY["pace"].get(pace)
    if not sk or not vi or not pa:
        raise KeyError("模板三元组不存在：%s/%s/%s" % (skeleton, visual, pace))
    n = len(sk["beats"])
    if sentences:
        segs = [str(s) for s in sentences][:n]
        while len(segs) < n:
            segs.append(segs[-1] if segs else "")
    else:
        segs = _split_sentences(text, n)
    lo, hi = pa["sec"]
    per = total_sec / float(n) if total_sec else (lo + hi) / 2.0
    plan_shots, t = [], 0.0
    for i, (board, role, w) in enumerate(sk["beats"]):
        dur = round(max(lo, min(hi, per * (w * n))), 2)
        plan_shots.append({"id": "s%04d" % (i + 1), "board": board, "role": role,
                           "text": segs[i], "in": round(t, 3), "out": round(t + dur, 3),
                           "dur": dur, "weight": w})
        t += dur
    plan = {"skeleton": skeleton, "visual": visual, "pace": pace,
            "title": sk["name"], "total_sec": round(t, 3), "shots": plan_shots}
    meta = {"name": "%s · %s · %s" % (sk["name"], vi["name"], pa["name"]),
            "style": {k: vi[k] for k in ("bg", "fg", "dim", "accent", "panel", "rule")},
            "texture": vi["texture"], "mood": sk["mood"], "pace_note": pa["note"],
            "shots": len(plan_shots), "seconds": round(t, 2)}
    return plan, meta
