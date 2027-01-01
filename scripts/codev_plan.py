#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""C1 剪辑表：把一份"要画面说什么"的表校验、归一、排成时间轴（P89）。

这是 `codev` 支路的入口。它**不读素材、不调模型、不碰网络**，只做三件事：

1. 认表：JSON（`{"title":…, "shots":[…]}`）。**只吃结构化这一档**——
   "一句话生成"和"简报生成"要先把话变成镜头，那是 C0 的事，P89 不做，
   免得"看不懂的表"被悄悄当成默认片子渲出来。
2. 验表：镜数、单镜时长、总时长、类型、每类必备字段。**整表拒收，不半截开跑**。
   这条和轻剪辑同一口径：坏单在提交那一刻就该被退，而不是渲到第 4 镜才报错。
3. 排轴：每镜算出 `t0/t1`，总时长对齐到帧（`round(total*fps)/fps`），
   顺手给出"要渲多少帧、大约多久"的预估——预估值只用来给提交页看，
   不参与判据（P31 那批已经证明"估得准"和"跑得对"是两件事）。

镜头类型（P89 只有六种，够撑住一条 15–60s 的信息片）：

    title  开场题卡：kicker / title / sub
    kpi    单个大数字：label / num / unit / cap
    bars   条形对比：title / items[{k, v}]（v 是 0–1 的占比）
    line   折线走势：title / points[0–1 或任意数，按最大最小值归一] / labels
    steps  流程节点：title / items[文字]
    quote  引语：text / by

刻意不做的事：不做字幕（字幕要走 C5 音频的时间轴）、不做配色参数
（配色是支路级的三套配方，按 `codev_style` 选，不让每张表自己带色）。

P90 加了一个字段：每镜可以带 `trans`（进入这一镜的转场）——
`dissolve`（默认，0.25s 交叉溶解）/ `cut`（硬切）/ `wipe`（从左擦过去）。
**为什么必须给"硬切"这一档**：多条同构镜头（比如连着三个 kpi）用交叉溶解，
两个数字会在 0.25s 里叠成一个"两个数都看得见"的错帧，做成片会被当成花屏；
硬切不会。转场是逐镜属性，不是全局属性，所以它在表里，不在配置里。
"""
from __future__ import annotations

import json
import math
import re
import time
from pathlib import Path

# 六种镜头：type -> 必备字段 / 可选字段
SHOT_TYPES = {
    "title": {"req": ("title",), "opt": ("kicker", "sub")},
    "kpi": {"req": ("num",), "opt": ("label", "unit", "cap")},
    "bars": {"req": ("items",), "opt": ("title",)},
    "line": {"req": ("points",), "opt": ("title", "labels")},
    "steps": {"req": ("items",), "opt": ("title",)},
    "quote": {"req": ("text",), "opt": ("by",)},
}

TOTAL_MIN = 15.0
TOTAL_MAX = 60.0
SHOT_MIN = 1.0
SHOT_MAX = 12.0
SHOTS_MAX = 30
TRANSITION = 0.25           # 交叉溶解，和 html 通道同一个数
# 逐镜转场（P90）：表里写 `trans`。同义词在这里就吃掉，别让 "hard" 一路传到
# scenes/codev.js 才被当成"不认识 → 当溶解"，那等于选了没生效。
TRANSITIONS = {
    "dissolve": ("dissolve", "cross", "fade", "x", ""),
    "cut": ("cut", "hard", "none", "off"),
    "wipe": ("wipe", "slide", "sweep"),
}
TRANS_DEFAULT = "dissolve"
FPS_DEFAULT = 30

# 三套配色。和口播那三套是同一族语言，但**不复用** styles_talk.json：
# 口播的配方里有"压暗/插画/网格密度"，代码视频一样都不需要，混用只会让
# 谁都不敢改其中一份。
STYLES = {
    "signal": {          # 默认：深蓝黑 + 青 + 琥珀
        "bg": "#0b1015", "bg2": "#070a0e", "fg": "#eaf1f8", "dim": "#8b98a5",
        "accent": "#5fd39a", "accent2": "#e0a63a", "grid": "rgba(255,255,255,0.035)",
        "glow": "rgba(95,211,154,0.16)",
    },
    "archive": {         # 档案纸：暗棕 + 暖金
        "bg": "#12100c", "bg2": "#0a0908", "fg": "#f2ece0", "dim": "#9a8f7d",
        "accent": "#e0b062", "accent2": "#c9713f", "grid": "rgba(255,255,255,0.03)",
        "glow": "rgba(224,176,98,0.14)",
    },
    "cold": {            # 冷报告：近黑 + 冰蓝
        "bg": "#0a0d12", "bg2": "#05070a", "fg": "#e6eef7", "dim": "#7f8b99",
        "accent": "#6aa8e0", "accent2": "#a98bdc", "grid": "rgba(255,255,255,0.032)",
        "glow": "rgba(106,168,224,0.16)",
    },
}
STYLE_DEFAULT = "signal"

SIZES = {"9:16": (1080, 1920), "16:9": (1920, 1080), "1:1": (1080, 1080)}
# P117：宽高比到这儿就建议"按短边"算条高。21:9 是 2.37、2.35:1 是 2.35，都在线上；
# 16:9 是 1.78、4:3 是 1.33，仍走按画面高——那两种幅面按高算出来的厚薄是实测过的。
HUD_SIDE_MIN_RATIO = 2.2


class EditError(ValueError):
    """表本身不成立。带一份 `problems`，前端要原样显示。"""

    def __init__(self, problems):
        self.problems = list(problems or [])
        super().__init__("剪辑表不成立：%s" % ("；".join(self.problems[:6]) or "未知原因"))


def _f(v, d=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def _clip_text(s, n):
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    return s if len(s) <= n else s[:n - 1] + "…"


def norm_size(ar):
    ar = str(ar or "").strip()
    return SIZES.get(ar, SIZES["9:16"])


def style_of(name):
    k = str(name or "").strip().lower()
    return k if k in STYLES else STYLE_DEFAULT


def trans_of(name):
    """转场名 → 三档之一；不认识返回 None（由 parse 决定是拒表还是退回默认）。"""
    k = str(name if name is not None else "").strip().lower()
    for canon, names in TRANSITIONS.items():
        if k in names:
            return canon
    return None


def parse(raw):
    """认表：JSON 文本或已解析的 dict。返回 (dict, []) 或 (None, [问题...])。"""
    problems = []
    doc = raw
    if isinstance(raw, str):
        txt = raw.strip()
        if not txt:
            return None, ["剪辑表是空的"]
        try:
            doc = json.loads(txt)
        except Exception as e:
            # 一句话/中文 DSL 在这里被明确拒掉，并说清"只收 JSON"
            return None, ["不是合法 JSON（%s）。P89 只收结构化剪辑表：{\"shots\":[…]}" % str(e)[:80]]
    if not isinstance(doc, dict):
        return None, ["剪辑表的顶层必须是对象：{\"title\":…, \"shots\":[…]}"]

    shots = doc.get("shots")
    if not isinstance(shots, list) or not shots:
        return None, ["缺 shots：给一个至少 1 条镜头的数组"]
    if len(shots) > SHOTS_MAX:
        problems.append("镜头 %d 条，超过上限 %d" % (len(shots), SHOTS_MAX))

    out = []
    for i, sh in enumerate(shots):
        n = i + 1
        if not isinstance(sh, dict):
            problems.append("第 %d 镜不是对象" % n)
            continue
        typ = str(sh.get("type") or "").strip().lower()
        if typ not in SHOT_TYPES:
            problems.append("第 %d 镜类型 %r 不认识（可选：%s）"
                            % (n, typ, "、".join(SHOT_TYPES)))
            continue
        spec = SHOT_TYPES[typ]
        miss = [k for k in spec["req"] if sh.get(k) in (None, "", [], {})]
        if miss:
            problems.append("第 %d 镜（%s）缺字段：%s" % (n, typ, "、".join(miss)))
            continue
        dur = _f(sh.get("dur"), 0.0)
        if dur <= 0:
            # dur 省略时按类型给一个能看的默认值：宁可给默认，也不让人为了"跑起来"
            # 去猜每个类型该多长。
            dur = {"title": 3.0, "kpi": 4.0, "bars": 4.5, "line": 4.5,
                   "steps": 4.0, "quote": 3.5}[typ]
        if dur < SHOT_MIN or dur > SHOT_MAX:
            problems.append("第 %d 镜时长 %.2fs 越界（%.1f–%.1f）"
                            % (n, dur, SHOT_MIN, SHOT_MAX))
            continue
        one = {"type": typ, "dur": round(dur, 3)}
        # 转场：省略 = dissolve（老表不用改）；写了不认识的名字**拒表**，
        # 而不是退回默认——"我写了 slide 但看起来还是溶解"比报错难查得多。
        raw_tr = sh.get("trans")
        if raw_tr in (None, ""):
            one["trans"] = TRANS_DEFAULT
        else:
            tr = trans_of(raw_tr)
            if tr is None:
                problems.append("第 %d 镜 trans=%r 不认识（可选：%s）"
                                % (n, raw_tr, "、".join(TRANSITIONS)))
                continue
            one["trans"] = tr
        if typ == "title":
            one["title"] = _clip_text(sh.get("title"), 26)
            one["kicker"] = _clip_text(sh.get("kicker"), 22)
            one["sub"] = _clip_text(sh.get("sub"), 42)
        elif typ == "kpi":
            try:
                one["num"] = float(sh.get("num"))
            except (TypeError, ValueError):
                problems.append("第 %d 镜 num 不是数字：%r" % (n, sh.get("num")))
                continue
            one["label"] = _clip_text(sh.get("label"), 18)
            one["unit"] = _clip_text(sh.get("unit"), 6)
            one["cap"] = _clip_text(sh.get("cap"), 48)
        elif typ == "bars":
            items = sh.get("items")
            if not isinstance(items, list) or not (2 <= len(items) <= 8):
                problems.append("第 %d 镜 items 要 2–8 条" % n)
                continue
            rows = []
            for it in items:
                if not isinstance(it, dict):
                    problems.append("第 %d 镜 items 里有一条不是 {k,v}" % n)
                    rows = []
                    break
                k = _clip_text(it.get("k"), 14)
                v = _f(it.get("v"), -1.0)
                if not k or v < 0:
                    problems.append("第 %d 镜 items 里 %r 的 k/v 不成立" % (n, it))
                    rows = []
                    break
                # P100：越界不再静默夹断。P99 真机撞到的"改了却没改"就是 `min(1.0, v)`
                # 把 64 夹成 1.0 造成的：接口回成功、账写改了一处、渲染说内容没变。
                # 现在写错就拒，让人当场看见"柱子量的是占比，不是百分数"。
                if v > 1.0:
                    problems.append("第 %d 镜 items 里 %r 的 v=%.4g 越界"
                                    "（柱子量的是占比，要 0–1，不是 0–100）" % (n, k, v))
                    rows = []
                    break
                rows.append({"k": k, "v": round(v, 4)})
            if not rows:
                continue
            one["items"] = rows
            one["title"] = _clip_text(sh.get("title"), 32)
        elif typ == "line":
            pts = sh.get("points")
            if not isinstance(pts, list) or not (2 <= len(pts) <= 12):
                problems.append("第 %d 镜 points 要 2–12 个点" % n)
                continue
            try:
                vals = [float(x) for x in pts]
            except (TypeError, ValueError):
                problems.append("第 %d 镜 points 里有非数字" % n)
                continue
            lo, hi = min(vals), max(vals)
            span = (hi - lo) or 1.0
            one["points"] = [round((v - lo) / span, 4) for v in vals]
            one["raw"] = [round(v, 4) for v in vals]
            one["labels"] = [_clip_text(x, 8) for x in (sh.get("labels") or [])][:len(vals)]
            one["title"] = _clip_text(sh.get("title"), 32)
        elif typ == "steps":
            items = sh.get("items")
            if not isinstance(items, list) or not (2 <= len(items) <= 5):
                problems.append("第 %d 镜 items 要 2–5 步" % n)
                continue
            one["items"] = [_clip_text(x, 16) for x in items]
            one["title"] = _clip_text(sh.get("title"), 32)
        elif typ == "quote":
            one["text"] = _clip_text(sh.get("text"), 60)
            one["by"] = _clip_text(sh.get("by"), 16)
        out.append(one)

    if problems:
        return None, problems
    if not out:
        return None, ["表里一条能用的镜头都没有"]
    total = sum(s["dur"] for s in out)
    if total < TOTAL_MIN or total > TOTAL_MAX:
        return None, ["总时长 %.2fs 越界（%.0f–%.0f 秒）" % (total, TOTAL_MIN, TOTAL_MAX)]
    return {"title": _clip_text(doc.get("title"), 40), "shots": out,
            "ar": str(doc.get("ar") or "").strip()}, []


def hud_h_mode_for(w, h, want="auto"):
    """P117：条高口径在这里收口，返回 (mode, 是否自动选的)。

    `want`：`"h"` / `"side"` / `"auto"`（空也算 auto）。
    auto 的规则只有一条：宽高比 ≥ 2.2:1 就用"按短边"。理由不是审美，
    是超宽幅按画面高算出来的条会细到 6px 甚至 4px——P116 在 21:9 上量过：
    6px 那条照样能量（98.9% 填充、0 冻帧），但人看着像一根头发丝。
    竖屏、16:9、4:3 这一路按高算的厚薄是 P114/P115 实测过的，不动。
    """
    key = str(want or "").strip().lower()
    mode = "side" if key == "side" else ("h" if key == "h" else "auto")
    if mode != "auto":
        return mode, False
    try:
        ratio = float(w) / float(h)
    except (TypeError, ValueError, ZeroDivisionError):
        return "h", True
    return ("side" if ratio >= HUD_SIDE_MIN_RATIO else "h"), True


def build(raw, ar="9:16", fps=FPS_DEFAULT, style=None, preview=0.0, hud_h=None,
          scale=1):
    """parse + 排轴。返回归一后的 edit dict；表不成立抛 EditError。

    `preview`（P91）：>0 时只保留前 N 秒，产出一条"试片"用的时间轴。
    截断发生在**这里**、而不是渲染器里，理由是：C2/C4/C3/C5/C6 五步都读
    `edit.json`，只要表被截短了，它们不需要知道"这是试片"也照样跑对。
    如果改在渲染器里截，就得让渲染器、接触表、配乐、合成各自判一次"试片到哪儿停"，
    迟早有一处忘了判，出一段"视频 3 秒、音轨 25 秒"的怪片。

    `hud_h`（P116）：进度条条高的口径，`"h"`（按画面高）、`"side"`（按短边）或
    `"auto"`（P117 新增、默认：按画幅自己选，见 `hud_h_mode_for`）。
    这个字段只是**写进 edit 交给场景**，具体像素仍由 `scenes/codev.js` 一处算——
    条高必须在"画"和"量"两边是同一个数，不能在 Python 也算一遍。

    `scale`（P123）：整数放大倍率，只收 1 和 2（2 = 4K 档）。为什么不直接给 w/h：
    场景里所有尺寸都是 `W*比例` 写死的（`scenes/codev.js`），乘一次基座宽高就能让
    版式、安全区、条高整条链自动跟上；换成让调用方传绝对像素，等于要求二十多个
    比例常量各改一遍，必然漏。代价是帧数不变、像素翻四倍——渲染时间约 4 倍。
    """
    doc, problems = parse(raw)
    if problems:
        raise EditError(problems)
    ar = str(ar or doc.get("ar") or "9:16").strip() or "9:16"
    w, h = norm_size(ar)
    try:
        sc = int(scale or 1)
    except (TypeError, ValueError):
        sc = 1
    if sc not in (1, 2):
        sc = 1
    if sc > 1:
        w, h = w * sc, h * sc
    try:
        fps = int(fps or FPS_DEFAULT)
    except (TypeError, ValueError):
        fps = FPS_DEFAULT
    # 帧率只收 12–60：12 是"先看一眼"的预览档（P89 单测与手工试表都用它），
    # 越界的值一律退回 30，而不是让一条 300fps 的表把逐帧器拖死。
    if not (12 <= fps <= 60):
        fps = FPS_DEFAULT
    t = 0.0
    shots = []
    for i, sh in enumerate(doc["shots"]):
        one = dict(sh)
        one["i"] = i + 1
        one["t0"] = round(t, 4)
        t = round(t + sh["dur"], 4)
        one["t1"] = t
        shots.append(one)
    # 总时长对齐到整帧：否则 ffmpeg 给最后一帧凑不满，成片比账短一帧
    frames = int(round(t * fps))
    total = round(frames / float(fps), 4)
    # P117：auto 在这一层就落成实际值（"h"/"side"），同时记一笔"这是自动选的"。
    # 为什么不在场景里判：场景只认 h/side 两个值，把"按画幅挑"放在 Python 一处，
    # 账（edit.json）里看到的就是最终用的那一种，回看不用再算一遍比例。
    _hud, _hud_auto = hud_h_mode_for(w, h, hud_h)
    edit = {
        "v": 1,
        "title": doc.get("title") or "",
        "ar": ar, "w": w, "h": h, "fps": fps,
        "scale": sc,
        "style": style_of(style),
        "transition": TRANSITION,
        "total_sec": total,
        "frames": frames,
        "hud_h_mode": _hud,
        "hud_h_auto": _hud_auto,
        "shots": shots,
    }
    pv = _f(preview, 0.0)
    if pv > 0:
        edit = clip(edit, pv)
    return edit


# ── 试片（P91）：把时间轴截到前 N 秒 ─────────────────────────────────────
PREVIEW_MIN = 1.0
PREVIEW_MAX = 6.0
PREVIEW_MIN_SHOT = 0.6      # 截出来的半镜短于这秒数就整镜丢掉：半秒的黑场比没有更坏


def clip(edit, sec):
    """把 edit 截到前 `sec` 秒，返回新 edit（不改入参）。

    三条规矩：
    1. **至少留一镜**。sec 比第一镜还短时，就把第一镜截短，而不是交一条空片子。
    2. 截出来的半镜短于 `PREVIEW_MIN_SHOT` 就整镜丢掉——那是"一闪而过"，
       试片里看到的一帧半帧说明不了版式。
    3. `preview_sec` 与 `preview_of` 都写进表：前者是"这条只有几秒"，
       后者是"整段本来多长"。账上必须两个数都有，否则日后分不清
       "片长 25 秒"与"被截成 3 秒的 25 秒"。
    """
    sec = max(0.0, _f(sec, 0.0))
    shots = list(edit.get("shots") or [])
    if not shots:
        return dict(edit)
    fps = int(edit.get("fps") or FPS_DEFAULT)
    cut, t = [], 0.0
    for sh in shots:
        d = float(sh.get("dur") or 0.0)
        if t >= sec - 1e-6:
            break
        room = sec - t
        if room >= d - 1e-6:
            one = dict(sh)
            one["t0"] = round(t, 4)
            t = round(t + d, 4)
            one["t1"] = t
            cut.append(one)
            continue
        # 剩的不满一镜：够 0.6s 就截短，不够就丢掉这一镜
        if room >= PREVIEW_MIN_SHOT:
            one = dict(sh)
            one["dur"] = round(room, 3)
            one["t0"] = round(t, 4)
            t = round(t + one["dur"], 4)
            one["t1"] = t
            one["cut"] = True
            cut.append(one)
        break
    if not cut:
        one = dict(shots[0])
        one["dur"] = round(min(max(PREVIEW_MIN_SHOT, sec), float(one.get("dur") or sec)), 3)
        one["t0"] = 0.0
        one["t1"] = one["dur"]
        one["cut"] = True
        cut = [one]
        t = one["dur"]
    frames = int(round(t * fps))
    out = dict(edit)
    out["shots"] = cut
    out["frames"] = frames
    out["total_sec"] = round(frames / float(fps), 4)
    out["preview_sec"] = out["total_sec"]
    out["preview_of"] = edit.get("total_sec")
    return out


def estimate(edit):
    """给提交页与"采样值不值"看的预估。

    口径修正（P94）：P88 那会儿写的是每帧 60–90ms，P93 真机实测是
    **756 帧 259.7 秒 = 0.344 秒/帧**（含逐帧截图与编码），差了近四倍。
    这个数一直被拿去给提交页显示"预计 73 秒"，而它实际要 260 秒——
    预估不准不是小事：门上的那句"采样占整段几成"全靠它，估低了就会
    把"采样贵不贵"这个判断整个带偏。
    """
    try:
        frames = int(edit.get("frames") or 0)
    except Exception:
        frames = 0
    per = PER_FRAME_SEC
    sec = int(math.ceil(frames * per)) + 12
    return {"frames": frames, "est_sec": sec,
            "per_frame_ms": int(round(per * 1000)),
            "est_text": "约 %d 帧，渲 + 合成预计 %d 秒（%dx%d / %d fps / %.1fs，按实测 %.2f 秒/帧）"
                        % (frames, sec, edit.get("w") or 0, edit.get("h") or 0,
                           edit.get("fps") or 30, edit.get("total_sec") or 0, per)}


# ── 就地改一镜（P94）────────────────────────────────────────────────────
# 门停下来的价值在于"人看出这一镜不对"。只能取消重提的话，这道门就只是看板：
# 看出来了也只能把整张表重贴一遍。这一节让改一处变成一次接口调用。
#
# 两条约束是刻意的：
# 1. **改的是源表，不是 edit.json**。edit.json 是算出来的（t0/t1/帧数/归一化后的
#    points 都在里面），改它等于绕开校验器手工拼时间轴；改源表再跑一遍 `build`，
#    时长、总长、帧数的规矩还是一条不少。
# 2. **能改哪些字段由镜头类型决定**。给 quote 塞 `num`、给 title 塞 `points` 都是
#    "写进去了但画不出来"的典型——那比拒收难查得多。
PATCHABLE = {
    "title": ("kicker", "title", "sub"),
    "kpi": ("label", "num", "unit", "cap"),
    "bars": ("title", "items"),
    "line": ("title", "points", "labels"),
    "steps": ("title", "items"),
    "quote": ("text", "by"),
}
PATCHABLE_ALWAYS = ("dur", "trans")

# 每类镜头"人一眼认出的那一句话"是哪个字段（P95）。改表时拿它跟相邻镜比一遍：
# 改完才发现"第 3 镜和第 2 镜写的是同一句话"，比改之前拦下来难受得多。
# 这里刻意与页面 `KEY_FIELD` 一一对应——两套映射各写一遍，页面改 A、查重查 B，
# 人就会看到"明明一样却没提示"。
PRIMARY_TEXT = {"title": "title", "kpi": "cap", "bars": "title",
                "line": "title", "steps": "title", "quote": "text"}

# 比对前要抹掉的字符：标点、空白、引号。人改一句标题时多一个逗号，
# 画面上是"看起来重复"，但字符串不等——按字面比就会漏掉。
_TEXT_NOISE = "，。、；：！？（）「」『』“”‘’…·,.;:!?()[]{}<>\"'-—_~ \t\r\n"


def primary_text(shot):
    """这一镜"画面上最显眼的那句话"；没有就返回空串。"""
    typ = str((shot or {}).get("type") or "").strip().lower()
    k = PRIMARY_TEXT.get(typ)
    if not k:
        return ""
    v = (shot or {}).get(k)
    if v is None:
        return ""
    return str(v)


def norm_text(s):
    """查重用的归一化：抹掉标点空白，全角半角不折腾（中文标题没有大小写问题）。"""
    return "".join(ch for ch in str(s or "") if ch not in _TEXT_NOISE)


def text_dupes(edit, shot_no, window=1):
    """改动位这一镜与左右 `window` 镜里，哪几镜的主文字跟它一模一样（P95/P96）。

    返回 `[{"shot": 2, "text": "…", "dist": 1, "level": "same"}, …]`。
    `dist` 是隔了几镜；`level` 分两级（P96）：相邻写 `same`（画面上像卡带），
    隔一镜写 `near`（连着读像在重复）。**只提示，不拒改**：重复是人的判断
    （有些片子就是故意的排比），工具只负责在他点头之前把这件事说出来。
    """
    shots = list((edit or {}).get("shots") or [])
    try:
        n = int(shot_no)
    except (TypeError, ValueError):
        return []
    if not (1 <= n <= len(shots)):
        return []
    mine = norm_text(primary_text(shots[n - 1]))
    if not mine:
        return []
    out = []
    for j in range(max(1, n - window), min(len(shots), n + window) + 1):
        if j == n:
            continue
        if norm_text(primary_text(shots[j - 1])) == mine:
            d = abs(j - n)
            out.append({"shot": j, "text": primary_text(shots[j - 1]), "dist": d,
                        "level": "same" if d == 1 else "near"})
    out.sort(key=lambda x: (x["dist"], x["shot"]))
    return out


def impact(edit, shot_no):
    """改这一镜会连带动几镜（P96）。

    镜头在时间轴上首尾相接：改了第 n 镜，第 n 镜往后的 `t0/t1` 全都会移，
    所以重采范围是「第 n 镜到最后一镜」；前面的镜绝对时间没动，只是复用。
    这个数不写出来，人就只能靠猜"先改哪一镜最省"——而答案是"越靠前越贵"。
    """
    shots = list((edit or {}).get("shots") or [])
    try:
        n = int(shot_no)
    except (TypeError, ValueError):
        return None
    if not (1 <= n <= len(shots)):
        return None
    rest = shots[n - 1:]
    return {"shot": n, "total": len(shots), "downstream": len(shots) - n,
            "resampled": len(rest),
            "sec_after": round(sum(_f(s.get("dur"), 0.0) for s in rest), 3)}


def impact_table(edit):
    """每一镜"改了会动几镜"，给页面把按钮旁边那个数标出来。"""
    shots = list((edit or {}).get("shots") or [])
    return [impact(edit, i + 1) for i in range(len(shots))]


def patchable_of(typ):
    return tuple(PATCHABLE.get(str(typ or "").strip().lower(), ())) + PATCHABLE_ALWAYS


def migrate_src(doc):
    """把源表里越界的柱子值一次性写回 1.0（P100），返回 `(新表, [迁移说明...])`。

    为什么要有这一步：P100 起 `build` 对 v>1 直接拒。历史任务的 `edit_src.json` 里
    可能还躺着被旧逻辑夹过的原始值（比如 `"64"`），不迁移的话这些任务重开就跑不动了。
    迁移是**显式记账**的：说明里写清哪一镜、哪根柱、从什么改成什么，写进 C1 的步骤账，
    不静默改数——静默改数正是 P99 那个"改了却没改"的病根。
    """
    if not isinstance(doc, dict):
        return doc, []
    shots = doc.get("shots")
    if not isinstance(shots, list):
        return doc, []
    notes = []
    changed = False
    try:
        total_sec = float(doc.get("total_sec") or 0)
    except (TypeError, ValueError):
        total_sec = 0.0
    for i, sh in enumerate(shots):
        if not isinstance(sh, dict):
            continue
        # P102：镜长。负数、0、非数字都画不出东西——但它不该被写成某个"就近值"：
        # 第 27 轮真机就是这么翻的，migrate 把它写成 0.5，C1 又按 1.0–12.0 拒表，
        # 于是"自愈"变成了"当场报错"。这里改成删掉这个键，让 build 用该镜类型的
        # 默认镜长（title 3.0 / quote 3.5 …）；超过整段的则夹到 1 秒与整段之间。
        if "dur" in sh:
            try:
                fd = float(sh.get("dur"))
            except (TypeError, ValueError):
                fd = None
            if fd is None or fd <= 0 or fd < SHOT_MIN:
                notes.append("第 %d 镜 dur=%r→改用该类型默认镜长（镜长要 ≥%.1fs）"
                             % (i + 1, sh.get("dur"), SHOT_MIN))
                sh.pop("dur", None)
                changed = True
            elif total_sec > 0 and fd > total_sec + 1e-6:
                to = round(max(SHOT_MIN, min(total_sec, SHOT_MAX)), 2)
                notes.append("第 %d 镜 dur=%s→%s（不能超过整段，也不超过单镜上限）"
                             % (i + 1, fd, to))
                sh["dur"] = to
                changed = True
            elif fd > SHOT_MAX:
                notes.append("第 %d 镜 dur=%s→%s（单镜上限 %.1fs）"
                             % (i + 1, fd, SHOT_MAX, SHOT_MAX))
                sh["dur"] = float(SHOT_MAX)
                changed = True
        # P102：该写字的地方写成了数/空/list。画的时候会被当字符串拼，
        # 拼出 "None" 或 "123" 上屏，人看到的是糊的，账上也看不出来。
        # P103：光"写成空串"不算迁完——`title` 是 C1 的必填字段，空串照样被拒，
        # 于是"自愈"又变成"当场报错"（P102 第 27 轮的同一个病，只是换了字段）。
        # 现在：list/dict 非空就拼成一句话保住内容，`title` 拼空了给占位。
        for k in ("text", "title", "sub", "kicker", "by"):
            v = sh.get(k)
            if v is None or isinstance(v, str):
                continue
            if isinstance(v, list):
                new = "、".join(str(x) for x in v)
            elif isinstance(v, dict):
                new = "、".join("%s %s" % (kk, v[kk]) for kk in v)
            else:
                new = str(v)
            if k == "title" and not new.strip():
                new = "（未命名）"
            notes.append("第 %d 镜 %s=%r→%r（这一栏要文字）" % (i + 1, k, v, new))
            sh[k] = new
            changed = True
        items = sh.get("items")
        if not isinstance(items, list):
            continue
        for it in items:
            if not isinstance(it, dict):
                continue
            v = it.get("v")
            try:
                fv = float(v)
            except (TypeError, ValueError):
                # P102：柱子值写成了文字，这根柱就画不出来，别的柱还照画——最像"画漏了"。
                it["v"] = 0.0
                changed = True
                notes.append("第 %d 镜 items「%s」v=%r→0.0（不是数字）"
                             % (i + 1, it.get("k") or "?", v))
                continue
            if fv > 1.0:
                it["v"] = 1.0
                changed = True
                notes.append("第 %d 镜 items「%s」v=%s→1.0"
                             % (i + 1, it.get("k") or "?", v))
            elif fv < 0.0:
                it["v"] = 0.0
                changed = True
                notes.append("第 %d 镜 items「%s」v=%s→0.0"
                             % (i + 1, it.get("k") or "?", v))
    return (doc, notes) if changed else (doc, [])


def patch_source(doc, shot_no, fields):
    """把 `fields` 合进源表第 shot_no 镜（1 起算）。

    返回 `(新源表 或 None, 实际改掉的 {键: 值}, [问题...])`。
    只改不校验内容的合法性——标题太长、items 不是 2–8 条，这些由 `build` 统一拒，
    错误文案只有一套，免得"接口报一套、C1 报另一套"。
    """
    problems = []
    try:
        n = int(shot_no)
    except (TypeError, ValueError):
        return None, {}, ["shot 要写镜号（从 1 开始）"]
    shots = list((doc or {}).get("shots") or [])
    if not shots:
        return None, {}, ["源表里没有 shots"]
    if not (1 <= n <= len(shots)):
        return None, {}, ["镜号 %d 越界（这张表 %d 镜）" % (n, len(shots))]
    sh = dict(shots[n - 1])
    typ = str(sh.get("type") or "").strip().lower()
    allow = patchable_of(typ)
    applied = {}
    for k, v in (fields or {}).items():
        if k not in allow:
            problems.append("第 %d 镜（%s）不能改 %s（可改：%s）"
                            % (n, typ, k, "、".join(allow)))
            continue
        if k == "dur":
            try:
                d = float(v)
            except (TypeError, ValueError):
                problems.append("第 %d 镜 dur 不是数字：%r" % (n, v))
                continue
            if not (SHOT_MIN <= d <= SHOT_MAX):
                problems.append("第 %d 镜时长 %.2fs 越界（%.1f–%.1f 秒）"
                                % (n, d, SHOT_MIN, SHOT_MAX))
                continue
            sh[k] = round(d, 3)
        elif k == "trans":
            tr = trans_of(v)
            if tr is None:
                problems.append("第 %d 镜 trans=%r 不认识（可选：%s）"
                                % (n, v, "、".join(TRANSITIONS)))
                continue
            sh[k] = tr
        elif k == "items":
            # P99 真机撞出来的：柱子的 v 是**占比**（0–1），`build` 里有一句
            # `min(1.0, v)`。于是把 v 写成 "64" 会静默变成 1.0——接口回"改成功"、
            # 账上写"改 1 处"，渲的时候指纹一比"内容没变"、一帧不渲。
            # 三处都对，合起来却在骗人。所以越界必须当场拒，别让人以为改成了。
            if not isinstance(v, list):
                problems.append("第 %d 镜 items 要是列表" % n)
                continue
            bad = None
            for it in v:
                if not isinstance(it, dict):
                    bad = ("不是 {k,v}：%r" % (it,))
                    break
                try:
                    fv = float(it.get("v"))
                except (TypeError, ValueError):
                    bad = ("v 不是数字：%r" % (it.get("v"),))
                    break
                if not (0.0 <= fv <= 1.0):
                    bad = ("v=%.4g 越界（柱子量的是占比，要 0–1，不是 0–100）" % fv)
                    break
            if bad:
                problems.append("第 %d 镜 items 里 %s" % (n, bad))
                continue
            sh[k] = v
        else:
            sh[k] = v
        applied[k] = sh[k]
    if not applied:
        return None, {}, problems or ["这一镜没有可改的内容"]
    shots[n - 1] = sh
    out = dict(doc or {})
    out["shots"] = shots
    return out, applied, problems


# ── 采样点（P94）：每镜取"真的说完了"的那一帧 ────────────────────────────
# P93 一律取"收尾前 2 帧"。问题是这一条对开场题卡不友好：题头动画 0.65 秒就走完了，
# 后面两秒多的画面一模一样，取最后一帧只是"碰巧也看得懂"，不是"取在了对的地方"。
#
# 这一批按镜头类型算"动画走完"的那一刻，取它后面一点点：题卡不必等到最后一帧，
# kpi 的数字滚动也不必让人盯着一个还在跳的数点头。两条护栏不变：
#   * 不超过 `round(t1*fps) - 2`（尾部留 2 帧，免得取到切下一镜那一帧）；
#   * 不小于这一镜的起点帧。
# **采样与整段接触表必须用同一个函数**（`pick_index`）：门给看的是 A、渲出来的是 B，
# 这道门就又变回摆设了。P93 的这条硬要求，在这一批是靠"只有一处实现"来保证的。
SAMPLE_TAIL = 2
# 每帧要多久：P93 真机 756 帧 259.7 秒（9:16 / 1080×1920 / 30fps / 静帧复用开）→
# 0.344 秒/帧，含截图与编码。取 0.34 并往上不进位，宁可说"约 269 秒"。
PER_FRAME_SEC = 0.344
# 每类镜头"动画走完"要多久——数是从 `scenes/codev.js` 里逐条读出来的，不是猜的：
#   title：字高 `(lt-0.10)/0.55` 淡入、副题 `lt/0.4` 起 → 0.65s 定住，取 0.75 留余量
#   kpi  ：数字滚动 `(lt-0.10)/0.55`、单位与说明 `(lt-0.55)/0.5` → 1.05s，取 1.15
#   bars ：条形 `(lt-0.4)/0.7`、行说明 `(lt-0.8)/0.6` → 1.4s，取 1.55
#   quote：引语 `(lt-0.10)/0.7`、落款 `(lt-0.8)/0.6` → 1.4s，取 1.55
#   line ：折线 `(lt-0.30)/max(0.4, dur*0.55)` → 0.30 + 0.55·dur
#   steps：连线 `(lt-0.20)/max(0.5, dur*0.5)`、节点 i `0.25+0.16·i+0.45`
SETTLE_SEC = {"title": 0.75, "kpi": 1.15, "bars": 1.55, "quote": 1.55}

# ── 实测停留（P96）──────────────────────────────────────────────────────
# 上面那四个数是**读场景代码读出来的**：字高从哪算、几秒淡完。读得再细也是推的，
# 一旦场景改动（缓动换了、延迟调了），这份经验就悄悄过期——而过期的后果不是报错，
# 是"采样取在动画还没走完的那一帧"，人看到一张糊着的表，还以为片子就这样。
#
# 所以加一条实测：采样时顺手多截两帧（settle 那一刻 / 稍后一点 / 收尾帧），
# 用 dHash 看它们是不是同一张图。同一张 → settle 那一刻真的定住了；
# 不同 → 这镜的动画比经验值长，把实测值记进缓存，下次直接用实测值挑帧。
#
# 缓存按"镜头类型"存一个中位数，不按单镜存：同一类型的动画是同一段代码，
# 逐镜各存一份反而会把"这一镜文字特别长"的个别情况当成规律。
SETTLE_CACHE = Path(__file__).resolve().parent.parent / "cache" / "codev_settle.json"
SETTLE_MIN, SETTLE_MAX = 0.2, 6.0
# 缓存只在"和常量差得不多"时采信：差太多说明场景改过一轮，这时宁可信常量，
# 也别让一份旧缓存把所有片子都带偏。
SETTLE_TRUST = 0.6
# P97：采信实测的门槛之一——同一类型至少测过这么多次。一次就采信等于把
# 某一镜的运气当成全片的规律；三次才够看见"这一类型是否稳定"。
SETTLE_MIN_N = 3


def settle_cache(path=None):
    """读实测缓存。读不到、坏了都当空的——这份缓存是"更好的经验"，不是必需品。"""
    p = Path(path or SETTLE_CACHE)
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
        types = doc.get("types") if isinstance(doc, dict) else None
        return types if isinstance(types, dict) else {}
    except Exception:
        return {}


def remember_settle(typ, sec, path=None, samples=1):
    """记一条实测：同类型按样本数加权平均，写回缓存。返回写后的那一条。"""
    typ = str(typ or "").strip().lower()
    try:
        v = float(sec)
    except (TypeError, ValueError):
        return None
    if not typ or not (SETTLE_MIN <= v <= SETTLE_MAX):
        return None
    p = Path(path or SETTLE_CACHE)
    types = settle_cache(p)
    old = types.get(typ) if isinstance(types.get(typ), dict) else {}
    n0 = int(old.get("n") or 0)
    s0 = float(old.get("sec") or 0.0) * n0
    n1 = max(1, int(samples or 1))
    rec = {"sec": round((s0 + v * n1) / (n0 + n1), 3), "n": n0 + n1,
           "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    types[typ] = rec
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".part")
        tmp.write_text(json.dumps({"v": 1, "types": types}, ensure_ascii=False, indent=1),
                       encoding="utf-8")
        tmp.replace(p)
    except Exception:
        return rec
    return rec


def settle_sec(shot):
    """这一镜的动画到第几秒走完；不认识的类型返回 None（走旧的收尾前 2 帧）。"""
    typ = str(shot.get("type") or "").strip().lower()
    dur = _f(shot.get("dur"), max(0.0, _f(shot.get("t1"), 0.0) - _f(shot.get("t0"), 0.0)))
    if typ in SETTLE_SEC:
        s = SETTLE_SEC[typ]
    elif typ == "line":
        s = 0.35 + 0.55 * dur
    elif typ == "steps":
        n = len(shot.get("items") or [])
        s = 0.28 + 0.16 * max(0, n - 1) + 0.50
    else:
        return None
    # P96：有实测就先用实测。只在"和常量差得不算离谱"时采信（见 SETTLE_TRUST），
    # 差太多说明场景代码动过，这份缓存该重新测了。
    meas = settle_cache().get(typ)
    if isinstance(meas, dict):
        try:
            ms = float(meas.get("sec"))
        except (TypeError, ValueError):
            ms = None
        # P97：样本不足就不采信。测一次就长期当真，等于用一镜的运气改全片的挑帧；
        # 同类型攒够 SETTLE_MIN_N 次再改口径，之前继续按常量走（并在缓存里看得出 n）。
        try:
            mn = int(meas.get("n") or 0)
        except (TypeError, ValueError):
            mn = 0
        if (ms is not None and mn >= SETTLE_MIN_N
                and abs(ms - s) <= SETTLE_TRUST and SETTLE_MIN <= ms <= SETTLE_MAX):
            s = ms
    # 留 0.12s 给"定住之后那一瞬"：刚走完的那一帧常常是动画的最后一帧，
    # 再退一点更接近"人眼看到的完成态"。
    return min(s, max(0.0, dur - 0.12))


def pick_index(shot, fps):
    """这一镜取第几帧（绝对帧号）。`shot` 要有 t0/t1/dur/type 四个键。"""
    fps = int(fps or FPS_DEFAULT)
    t0 = _f(shot.get("t0"), 0.0)
    dur = _f(shot.get("dur"), max(0.0, _f(shot.get("t1"), 0.0) - t0))
    idx_end = int(round(_f(shot.get("t1"), t0 + dur) * fps)) - SAMPLE_TAIL
    idx_lo = int(round(t0 * fps))
    s = settle_sec(shot)
    if s is None or s >= max(0.0, dur - 0.12):
        # 不认识的类型，或者"这一镜短到动画根本走不完"（1 秒的 steps 就是）：
        # 没有更好的选择，取收尾前 2 帧——那是"最接近走完"的一帧。
        return max(0, idx_end)
    idx = int(round((t0 + s) * fps))
    return max(idx_lo, min(idx_end, idx)) if idx_end >= idx_lo else max(0, idx_end)


# ── P99：这一镜"画出来的东西"变了没有 ────────────────────────────────────
# 续渲要回答"从第几帧起必须重造"。P98 的答案是"这一轮改过的最早一镜"，
# 它有一条明显的漏洞：**上一轮改了却没渲**（门超时、任务被停），
# 盘上那几帧还是老的，这一轮只改第 3 镜就会从第 3 镜续渲，
# 于是第 2 镜的旧内容被原样留在片子里——省了时间，做出坏片。
#
# 改成"按内容比对"：每次渲完把每一镜的指纹存进 frames.json，
# 下次渲之前逐镜比，第一处不一样的那一镜就是起点。
# 这比记账更硬：不管中间是超时、停服、还是人手改了 edit.json，都看得出来。
_SIG_SKIP = ("i", "idx")


def shot_sig(shot):
    """一镜的指纹：除序号外所有字段参与（多算几个字段只会多渲，不会渲错）。"""
    import hashlib
    d = {k: v for k, v in (shot or {}).items() if k not in _SIG_SKIP}
    raw = json.dumps(d, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.md5(raw.encode("utf-8")).hexdigest()[:10]


def shot_sigs(edit):
    return [shot_sig(s) for s in (edit.get("shots") or [])]


def first_changed_shot(edit, prev_sigs):
    """第一处内容变了的镜（1 起）；没变、或没法比，返回 0。"""
    shots = edit.get("shots") or []
    if not isinstance(prev_sigs, list) or len(prev_sigs) != len(shots) or not shots:
        return 0
    for i, s in enumerate(shots):
        if shot_sig(s) != prev_sigs[i]:
            return i + 1
    return 0


def frame_of_shot(edit, shot_no):
    """这一镜从第几帧开始（0 起）。全片 1 帧都没有时返回 0。"""
    shots = edit.get("shots") or []
    if not (1 <= int(shot_no or 0) <= len(shots)):
        return 0
    fps = int(edit.get("fps") or FPS_DEFAULT)
    t0 = _f((shots[int(shot_no) - 1] or {}).get("t0"), 0.0)
    return max(0, int(round(t0 * fps)))


def patch_digest(fields, shot, n, old=None):
    """改表事件的 40 字摘要（P99）：事后翻账，不打开 edit_src.json 也知道改成了什么。

    P100：带上"改之前"的值。只写"时长=6.0"看不出是从 5 改成 6 还是从 9 改回 6；
    改表最常做的就是"多一点/少一点"，前后两个数才是这件事的全部信息。
    """
    bits = []
    old = old if isinstance(old, dict) else {}

    def _pair(f, fmt="%s→%s"):
        now_v = shot.get(f)
        was_v = old.get(f)
        if now_v in (None, ""):
            return None
        if was_v in (None, "") or _same_digest(was_v, now_v):
            return "%s=%s" % (f, now_v)
        return fmt % (was_v, now_v)

    for f in sorted(fields or []):
        one = None
        if f == "items":
            items = shot.get("items") or []
            vals = []
            for it in items[:4]:
                if not isinstance(it, dict):
                    continue
                lab = next((str(it.get(k)) for k in ("k", "label", "name", "text")
                            if it.get(k) not in (None, "")), "")
                # P99：值也要带上。只写"柱=采样"的话，事后翻账看不出改成了 42 还是 43，
                # 而这正是改表最常动的地方。
                val = next((str(it.get(k)) for k in ("value", "v", "pct")
                            if it.get(k) not in (None, "")), "")
                one2 = ("%s=%s" % (lab, val)) if (lab and val) else (lab or val)
                if one2:
                    vals.append(one2)
            one = "柱=" + "/".join(vals)
        elif f == "dur":
            one = _pair("dur", "时长 %s→%ss")
        elif f == "trans":
            one = _pair("trans", "转场 %s→%s")
        else:
            v = shot.get(f)
            if isinstance(v, (list, tuple)):
                v = "、".join(str(x) for x in v[:3])
            if v is not None and str(v) != "":
                one = "%s=%s" % (f, str(v))
        if one:
            bits.append(one)
    s = "第%d镜 " % int(n or 0) + "；".join(bits)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:40]


def _same_digest(a, b):
    try:
        return abs(float(a) - float(b)) < 1e-9
    except (TypeError, ValueError):
        return str(a) == str(b)

