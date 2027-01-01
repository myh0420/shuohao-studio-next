#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T4 图板渲染：把 shot_plan.json 渲成一张一镜的 PNG（Pillow，无网络）。

P0 的板是"能看、能发"的最低限度：统一栅格 + 一套色板 + 九类命题的排版差异。
P2 再上真正的杂志级排版（分栏、引文装饰、地图、时间线动画拆帧）。

用法：
  python talk_render.py --plan run/shot_plan.json --out run/frames \
      --style-file webapp/lanes/styles_talk.json --style mystery-dossier --ar 16:9
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time as _time
from pathlib import Path

# P51：这个脚本永远是**子进程**（`lanes.talk` 用 sys.executable 起），所以服务端启动
# 预热里导入过的 numpy/PIL 在这边一点用没有——它得自己再付一次。把这一笔量下来写进
# `<out>/timing.json`，页面上那行 T4 才说得清"这几十毫秒花在哪"。
_T_IMP0 = _time.perf_counter()

from PIL import Image, ImageDraw, ImageFont

import talk_core
import talk_art

_T_IMP1 = _time.perf_counter()
IMPORT_MS = round((_T_IMP1 - _T_IMP0) * 1000, 1)
_T_T0 = _T_IMP0          # "模块开始"那一刻，算整段耗时用（解释器自身启动量不到，另算）


def _write_timing(out_dir, channel, frames=0, t0=None, **extra):
    """P51：把子进程自己的账落成 `<out>/timing.json`。

    字段刻意分三层，别混着看：
      * `import_ms`：模块开跑到导入完成——服务端预热永远够不着的一笔，任务跑在
        子进程里就得现付（P50 把 numpy/PIL 搬进预热，对这条支路无效，原因在此）；
      * `work_ms`：导入完成到收尾，真正干活的时间；
      * `proc_ms`：模块开始到结束（≈ 子进程墙钟减去解释器启动）。父进程另量一个
        含解释器启动的墙钟，两个数差多少就是"起个进程"本身的钱。
    """
    d = Path(out_dir)
    try:
        d.mkdir(parents=True, exist_ok=True)
        now = _time.perf_counter()
        rec = {"channel": channel, "frames": frames, "import_ms": IMPORT_MS,
               "work_ms": round((now - _T_IMP1) * 1000, 1),
               "per_frame_ms": round((now - _T_IMP1) * 1000 / frames, 1) if frames else None,
               "proc_ms": round((now - (t0 or _T_T0)) * 1000, 1),
               "at": _time.strftime("%Y-%m-%d %H:%M:%S")}
        # P86：channel 之外的附加口径（插画几镜/压暗清单/自适应开关）一起落进
        # timing.json —— 父进程 _finish_t4 是从这里按名取键的，不到这里报，
        # T4 账上永远是 null，任务详情就只能退回去翻 frames.json。
        for k, v in extra.items():
            rec[k] = v
        (d / "timing.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1),
                                       encoding="utf-8")
        return rec
    except Exception:
        return {}

# ── 三套内置色板（对应 explainer-video 的 mystery-dossier / editorial-halftone /
#    isometric-crime；P4 再由 styles_talk.json 覆盖/扩展）──────────────────────
BUILTIN_STYLES = {
    "mystery-dossier": {
        "bg": "#0d0f13", "fg": "#e8e6e1", "dim": "#8b8f96",
        "accent": "#c9a227", "panel": "#161a21", "rule": "#2a303a",
        # P88：氛围配方（与 lanes/styles_talk.json 同名同值，两边不能各写一份）
        "scene": {"glow": 0.75, "dust": 0.45, "scan": 0.30, "vignette": 0.55},
    },
    "editorial-halftone": {
        "bg": "#f4f1ea", "fg": "#141414", "dim": "#6b6b6b",
        "accent": "#c0392b", "panel": "#e7e2d6", "rule": "#cfc7b5",
        "scene": {"glow": 0.14, "dust": 0.18, "scan": 0.06, "vignette": 0.10},
    },
    "isometric-crime": {
        "bg": "#0b1520", "fg": "#e6f0f7", "dim": "#7d94a6",
        "accent": "#39c2d7", "panel": "#132333", "rule": "#1f3a4d",
        "scene": {"glow": 0.70, "dust": 0.40, "scan": 0.26, "vignette": 0.50},
    },
}

SIZE = {"16:9": (1920, 1080), "9:16": (1080, 1920), "1:1": (1080, 1080)}

# 文字块只允许用到版心的 96%：`_fit_font` 会一路缩到"刚好塞进 W-2*pad"，
# 一行的长标题就会左右顶到边线，看着像出血。留 4% 才有页边距。
_FIT_W = 0.96

_FONT_CANDIDATES = [
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    "/System/Library/Fonts/PingFang.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
]


def _font(size):
    for p in _FONT_CANDIDATES:
        if Path(p).exists():
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                continue
    return ImageFont.load_default()


def _wrap(draw, text, font, max_w):
    """按像素宽度折行；中英混排逐字符累加，英文单词不硬断。"""
    lines, cur = [], ""
    for ch in text:
        trial = cur + ch
        if draw.textlength(trial, font=font) <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = ch
    if cur:
        lines.append(cur)
    return lines


def _fit_font(draw, text, max_w, max_h, start=92, min_size=34):
    size = start
    while size > min_size:
        f = _font(size)
        lines = _wrap(draw, text, f, max_w)
        line_h = int(size * 1.42)
        if len(lines) * line_h <= max_h and all(draw.textlength(l, font=f) <= max_w for l in lines):
            return f, lines
        size -= 4
    f = _font(min_size)
    return f, _wrap(draw, text, f, max_w)


_NUM_RX = re.compile(r"(\d[\d,\.]*\s*(?:%|％|万|亿|千|倍|分钟|小时|秒|年|月|日|元|块|人|次)?)")
# 中文数字也要能当"大数字"用：口播稿里"百分之四十七"比"47%"更常见，
# 不认它，数据卡就退化成普通文本板（P0 冒烟时实测踩到）。
_CN_NUM_RX = re.compile(r"(百分之[零〇一二三四五六七八九十百0-9]+|"
                        r"[零〇一二三四五六七八九十百千]{2,}(?:万|亿|倍|分钟|小时|秒|年|月|日|人|次|段|个)?)")


def _big_number(text):
    """挑一个"值得放大"的数。优先级：百分比 > 阿拉伯数字 > 中文数字。"""
    m = _CN_NUM_RX.search(text or "")
    if m and "百分之" in m.group(1):
        return m.group(1).strip()
    m = _NUM_RX.search(text or "")
    if m:
        return m.group(1).strip()
    m = _CN_NUM_RX.search(text or "")
    return m.group(1).strip() if m else ""


def _plain(text, limit=26):
    """三类新板的标题是"整句概括"，不走 headline（headline 取最短分句会压成半句）。"""
    t = str(text or "").strip().rstrip("。！？!?…；;，,")
    return t if len(t) <= limit else t[:limit] + "…"


_NO_LINE_START = "，,、；;：:。！？!?…—）》」』】”’"


def _rebalance(d, text, font, max_w, lines):
    """末行明显短于最宽行时按宽度均分重切（与 HTML 侧 balancedLines 同判据）。

    优先在标点后断开，避免把"第四分十二秒"这种数量短语劈成两半；
    没有可用标点才退回逐字均分。
    """
    if len(lines) != 2:
        return lines
    widest = max(d.textlength(l, font=font) for l in lines)
    if widest <= 0 or d.textlength(lines[-1], font=font) >= 0.35 * widest:
        return lines
    punct = [i + 1 for i, ch in enumerate(text[:-1]) if ch in "，,、；;：:。！？!? "]
    cands = [c for c in punct if d.textlength(text[:c], font=font) <= max_w]
    cuts = cands or range(2, len(text) - 1)
    best = None
    for cut in cuts:
        a, b = text[:cut], text[cut:]
        if not b or b[0] in _NO_LINE_START:
            continue
        wa, wb = d.textlength(a, font=font), d.textlength(b, font=font)
        if wa <= max_w and wb <= max_w:
            score = abs(wa - wb)
            if best is None or score < best[0]:
                best = (score, [a.rstrip(), b])
    return best[1] if best else lines


def _draw_title(d, text, style, W, H, pad, ratio=0.046, max_h=0.22, min_size=34):
    """左上标题块，返回块底 y（卡片区从它下面开始，避免标题压卡）。

    先在"字号 × 行数"里找到放得下的最大字号，再做末行均衡：
    均衡会把两行宽度重新分配，可能超出上一轮的字号，所以要回到循环里复验。
    """
    max_w = int((W - 2 * pad) * _FIT_W)
    size = int(W * ratio)
    chosen = None
    # 横屏宽度富余：宁可用小一号的字排成一行，也不要"前长后短"的两行
    if H < W:
        s = size
        while s >= max(min_size, int(size * 0.66)):
            f = _font(s)
            if d.textlength(text, font=f) <= max_w and int(s * 1.42) <= H * max_h:
                chosen = (f, [text])
                break
            s -= 2
    while chosen is None and size >= min_size:
        f = _font(size)
        lines = _wrap(d, text, f, max_w)
        line_h = int(size * 1.42)
        if len(lines) * line_h <= H * max_h and all(d.textlength(l, font=f) <= max_w for l in lines):
            bal = _rebalance(d, text, f, max_w, lines)
            if len(bal) == len(lines) and all(d.textlength(l, font=f) <= max_w for l in bal):
                chosen = (f, bal)
                break
        size -= 4
    if chosen is None:
        f, lines = _fit_font(d, text, max_w, H * max_h, start=min_size, min_size=min_size)
        chosen = (f, lines)
    f, lines = chosen
    # 标题必须落在 kicker 的金线下面：横屏 H*0.105 只有 113px，会压住 ROUTE 标签
    y = max(int(H * 0.105), pad + int(W * 0.032) + int(H * 0.02))
    for ln in lines[:3]:
        d.text((pad, y), ln, font=f, fill=style["fg"])
        y += int(f.size * 1.3)
    return y


def _rgb(hexstr):
    h = str(hexstr or "").lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def _mix(fg, bg, a):
    """在 RGB 上模拟 alpha：PIL 往 RGB 画布写字没有透明度，只能先混色。"""
    f, b = _rgb(fg), _rgb(bg)
    return tuple(int(b[i] + (f[i] - b[i]) * a) for i in range(3))


def _K(W, H):
    """竖屏字号系数：同一条 1080×1920，宽度只有横屏的一半多，按 W 定字号会明显偏小。"""
    return 1.55 if H > W else 1.0


def _panel_text(d, text, box, color, start_ratio=0.105, min_size=26, k=1.0):
    """把一段文字居中铺进一个方框（对照板的 A/B 格用它）。"""
    x0, y0, x1, y1 = box
    bw, bh = x1 - x0, y1 - y0
    f, lines = _fit_font(d, text, bw - int(bw * 0.14), bh * 0.72,
                         start=max(min_size, int(min(bw, bh) * start_ratio * k)),
                         min_size=min_size)
    lines = lines[:3]
    lh = int(f.size * 1.36)
    y = y0 + (bh - lh * len(lines)) // 2
    for ln in lines:
        w = d.textlength(ln, font=f)
        d.text((x0 + (bw - w) / 2, y), ln, font=f, fill=color)
        y += lh


def _text_top(d, text, style, W, H, pad, ratio, max_h_ratio=0.36, top=0.30, max_lines=3):
    """左上文字块（地点/人物/时间轴等"字 + 图形"共用），返回文字块底部 y。"""
    f, lines = _fit_font(d, text, int((W - 2 * pad) * _FIT_W), H * max_h_ratio,
                         start=int(W * ratio * _K(W, H)), min_size=32)
    y = int(H * top)
    for ln in lines[:max_lines]:
        d.text((pad, y), ln, font=f, fill=style["fg"])
        y += int(f.size * 1.4)
    return y


def _draw_hook(d, text, style, W, H, pad):
    f, lines = _fit_font(d, text, int((W - 2 * pad) * _FIT_W), H * 0.36,
                         start=int(W * 0.058 * _K(W, H)), min_size=34)
    y = int(H * 0.34)
    for ln in lines[:3]:
        d.text((pad, y), ln, font=f, fill=style["fg"])
        y += int(f.size * 1.38)
    # 钩子下面一道短金线：与 HTML 版 textBlock 的下划线同位置
    d.line([(pad, y + int(H * 0.02)), (pad + int(W * 0.16), y + int(H * 0.02))],
           fill=style["accent"], width=max(4, int(W * 0.0026)))


def _draw_claim(d, text, style, W, H, pad):
    _text_top(d, text, style, W, H, pad, 0.044, max_h_ratio=0.44, top=0.34, max_lines=9)


def _draw_quote(d, text, style, W, H, pad):
    f, lines = _fit_font(d, text, int(W * 0.72), H * 0.5, start=int(W * 0.044 * _K(W, H)), min_size=32)
    lh = int(f.size * 1.5)
    y0 = (H - lh * len(lines)) // 2
    d.rectangle([pad, y0, pad + max(5, int(W * 0.0034)), y0 + lh * len(lines)],
                fill=style["accent"])
    qf = _font(int(W * 0.16))
    d.text((pad - int(W * 0.008), y0 - f.size * 1.15), "\u201C", font=qf,
           fill=_mix(style["accent"], style["bg"], 0.22))
    y = y0
    for ln in lines:
        d.text((pad + int(W * 0.048), y), ln, font=f, fill=style["fg"])
        y += lh


def _draw_compare(d, full, text, style, W, H, pad):
    a, b = talk_core.compare_split(full)
    if not b:
        a, b = text, ""          # 抽不出反差：只放整句，不硬造 B 格
    if H > W:                    # 竖屏上下叠（左右各只剩 400px，放不下两个词）
        bh, gap = int(H * 0.21), int(H * 0.055)
        top_a = int(H * 0.225)
        top_b = top_a + bh + gap
        box_a = (pad, top_a, W - pad, top_a + bh)
        box_b = (pad, top_b, W - pad, top_b + bh)
    else:
        half, top, bot = W // 2, int(H * 0.26), int(H * 0.74)
        box_a = (pad, top, half - int(pad * 0.75), bot)
        box_b = (half + int(pad * 0.5), top, W - pad, bot)
    d.rectangle(box_a, fill=style["panel"])
    d.rectangle(box_b, outline=style["accent"], width=3)
    _panel_text(d, a, box_a, style["dim"], k=_K(W, H))
    if b:
        _panel_text(d, b, box_b, style["fg"], k=_K(W, H))
    if H > W:
        vf = _font(int(W * 0.030))
        v = "VS"
        d.text(((W - d.textlength(v, font=vf)) / 2, top_a + bh + gap // 2 - vf.size * 0.55),
               v, font=vf, fill=_mix(style["accent"], style["bg"], 0.85))


def _draw_timeline(d, text, style, W, H, pad):
    _text_top(d, text, style, W, H, pad, 0.036, top=0.28)
    rail_y = int(H * (0.58 if H > W else 0.56))
    lw = max(3, int(W * (0.004 if H > W else 0.0022)))
    d.line([(pad, rail_y), (W - pad, rail_y)], fill=style["rule"], width=lw)
    r = max(7, int(min(W, H) * (0.013 if H > W else 0.0047)))
    for i in range(6):
        cx = pad + int((W - 2 * pad) * i / 5.0)
        d.ellipse([cx - r, rail_y - r, cx + r, rail_y + r], fill=style["accent"])


def _radar(d, style, W, H, pad, ring_ratio, r_ratio, cx_ratio, cy_ratio, scan=True):
    cx = W - pad - int(min(W, H) * cx_ratio)
    cy = int(H * cy_ratio)
    R = int(min(W, H) * r_ratio)
    lw = max(2, int(W * 0.0016))
    col = _mix(style["accent"], style["bg"], 0.55)
    for i in (1, 2, 3):
        rr = R * i // 3
        d.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], outline=col, width=lw)
    if scan:
        # 静帧也留一条扫描线，位置固定在 45°，看起来像"雷达在扫"
        d.line([(cx, cy), (int(cx + R * 0.707), int(cy - R * 0.707))],
               fill=style["accent"], width=max(3, int(W * 0.0026)))
    d.ellipse([cx - max(4, int(W * 0.0026)), cy - max(4, int(W * 0.0026)),
               cx + max(4, int(W * 0.0026)), cy + max(4, int(W * 0.0026))],
              fill=style["accent"])
    return cx, cy, R


def _draw_place(d, text, style, W, H, pad):
    _text_top(d, text, style, W, H, pad, 0.038, top=0.30)
    _radar(d, style, W, H, pad, 3,
           0.20 if H > W else 0.11, 0.22 if H > W else 0.11,
           0.62 if H > W else 0.70)


def _draw_person(d, text, style, W, H, pad):
    _text_top(d, text, style, W, H, pad, 0.040, top=0.30)
    cx = W - pad - int(min(W, H) * (0.15 if H > W else 0.10))
    cy = int(H * (0.62 if H > W else 0.66))
    R = int(min(W, H) * (0.16 if H > W else 0.085))
    d.ellipse([cx - R, cy - R, cx + R, cy + R], outline=style["accent"],
              width=max(3, int(W * 0.002)))
    R2 = int(R * 1.35)
    d.ellipse([cx - R2, cy - R2, cx + R2, cy + R2],
              outline=_mix(style["accent"], style["bg"], 0.25), width=max(2, int(W * 0.0014)))
    # 剪影：头 0.22R、肩 0.42R，整体落在内环里（不留脸，只留"有个人"）
    hr = int(R * 0.22)
    d.ellipse([cx - hr, cy - int(R * 0.24) - hr, cx + hr, cy - int(R * 0.24) + hr],
              fill=style["accent"])
    sr = int(R * 0.42)
    d.pieslice([cx - sr, cy + int(R * 0.46) - sr, cx + sr, cy + int(R * 0.46) + sr],
               180, 360, fill=style["accent"])


def _draw_big_text(d, text, style, W, H, pad, board):
    """未知板的兜底（残留的旧通用版式）。"""
    _text_top(d, text, style, W, H, pad, 0.044, max_h_ratio=0.44, top=0.34, max_lines=9)


def _draw_structured(d, board, full, style, W, H, pad):
    """flow-steps / route-map / stat-grid 的 Pillow 版。

    返回 False 表示"这句话拆不出该板要的元素"（步骤不足 2 步、地点不足 2 处、
    没有数字），调用方退回大字版式——比硬画一张空卡片诚实。
    """
    top_line = H - pad - int(W * 0.05)
    # 两条底边都得让：① 页脚进度（横屏 pad 按 W 算，这条线在 0.78H，比竖屏的 0.93H 高得多）；
    # ② 字幕带（竖屏 T5 margin_v 0.104H + 字号 0.104H，字幕顶边约 0.86H）。
    # 结构化板取两者更靠上的一条——否则卡片会压住页脚（横屏实测）或压住字幕（竖屏实测）。
    safe_bot = min(top_line, int(H * (0.84 if H > W else 0.94)))

    if board == "flow-steps":
        steps = talk_core.flow_steps(full)
        if not steps:
            return False
        y = _draw_title(d, _plain(full), style, W, H, pad)
        top = y + int(H * 0.035)
        gap = max(10, int(H * 0.018))
        avail = safe_bot - top - gap * (len(steps) - 1)
        # 卡片高度封顶 + 整块垂直居中：不封顶时 3 步卡会各撑到 440px，
        # 卡里只有一行字，看着像三个空抽屉
        ch = min(avail // len(steps), int(H * 0.19))
        if ch < H * 0.06:
            return False
        block_h = ch * len(steps) + gap * (len(steps) - 1)
        top += max(0, (avail - block_h) // 2)
        # 字号跟卡片高、屏宽都挂钩：只按卡片高算，竖屏 3 步时会膨胀到 150px
        fsize = max(26, min(int(ch * 0.30), int(W * 0.052)))
        badge = max(28, min(int(ch * 0.42), int(W * 0.058)))
        nf = _font(max(18, int(badge * 0.52)))
        for i, s in enumerate(steps):
            y0 = top + i * (ch + gap)
            cy = y0 + ch // 2
            d.rectangle([pad, y0, W - pad, y0 + ch], fill=style["panel"],
                        outline=style["accent"] if i == len(steps) - 1 else style["rule"],
                        width=3 if i == len(steps) - 1 else 1)
            cx = pad + int(badge * 0.95)
            r = badge // 2
            d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=style["accent"], width=3)
            num = str(i + 1)
            d.text((cx, cy), num, font=nf, fill=style["accent"], anchor="mm")
            tw_max = W - 2 * pad - badge * 2 - int(W * 0.02)
            tf, lines = _fit_font(d, s, tw_max, ch * 0.62, start=fsize, min_size=26)
            tx = cx + badge
            if len(lines) == 1:
                d.text((tx, cy), lines[0], font=tf, fill=style["fg"], anchor="lm")
            else:
                lh = int(tf.size * 1.3)
                ty = cy - lh * len(lines) // 2 + int(tf.size * 0.55)
                for ln in lines[:2]:
                    d.text((tx, ty), ln, font=tf, fill=style["fg"], anchor="lm")
                    ty += lh
        return True

    if board == "route-map":
        places = talk_core.route_places(full)
        if len(places) < 2:
            return False
        y = _draw_title(d, _plain(full), style, W, H, pad)
        top = y + int(H * 0.05)
        bot = min(safe_bot - int(H * 0.03), int(H * (0.74 if H > W else 0.86)))
        n = len(places)
        left, right = pad + int(W * 0.10), W - pad - int(W * 0.22)
        # 之字形排布：首点左上、中点右上、末点回到左侧（竖屏上下错落更明显）
        pts = []
        for i in range(n):
            frac = i / float(n - 1)
            px = left if i % 2 == 0 else right
            py = int(top + (bot - top) * frac)
            pts.append((px, py))
        for i in range(n - 1):
            (x1, y1), (x2, y2) = pts[i], pts[i + 1]
            # 折线走直角（先横后竖），像地图上的路径，不像两点连线
            hot = i == n - 2
            d.line([(x1, y1), (x2, y1)], fill=style["accent"] if hot else style["rule"],
                   width=5 if hot else 3)
            d.line([(x2, y1), (x2, y2)], fill=style["accent"] if hot else style["rule"],
                   width=5 if hot else 3)
        dr = max(10, int(W * 0.012))
        lf = _font(max(24, int(W * 0.028)))
        for i, (px, py) in enumerate(pts):
            last = i == n - 1
            if last:
                d.ellipse([px - dr * 1.8, py - dr * 1.8, px + dr * 1.8, py + dr * 1.8],
                          outline=style["accent"], width=3)
            d.ellipse([px - dr, py - dr, px + dr, py + dr],
                      fill=style["accent"] if last else style["panel"],
                      outline=style["accent"], width=3)
            label = places[i]
            # 标签避线的规矩（折线是"先横后竖"）：
            #  · 中间点：横线从脚下往右走，所以标签放**右下**——放右上会顶到标题（横屏实测）；
            #  · 末点：竖线从上方落下来，标签放**右上**（下方就是页脚/字幕带）。
            # 右边贴边就翻到左边：右侧那列点离版心只有 0.22W，不翻会被裁掉。
            tw = d.textlength(label, font=lf)
            above = last
            lx, anchor = px + dr * 2.8, "ls"
            if lx + tw > W - pad:
                lx, anchor = px - dr * 2.8, "rs"
            # 下方标签的 y 是"文字底边"，必须再让开整行高度，否则横线会从字头穿过去
            ly = (py - dr * 1.6) if above else (py + dr * 1.6 + int(lf.size * 1.05))
            d.text((lx, ly), label, font=lf,
                   fill=style["fg"] if last else style["dim"], anchor=anchor)
        return True

    if board == "stat-grid":
        stats = talk_core.num_tokens(full)
        if not stats:
            return False
        y = _draw_title(d, _plain(full), style, W, H, pad)
        top = y + int(H * 0.035)
        n = len(stats)
        portrait = H > W
        # 竖屏两三个数堆成一列会拉满整屏，卡片高度封顶、整块垂直居中
        cols = 1 if portrait or n == 1 else 2
        rows = (n + cols - 1) // cols
        gap = max(14, int(min(W, H) * 0.026))
        cw = (W - 2 * pad - gap * (cols - 1)) // cols
        avail = safe_bot - top - gap * (rows - 1)
        ch = min(int(avail / rows), int(H * (0.26 if rows <= 2 else 0.18)))
        if ch < H * 0.07:
            return False
        block_h = rows * ch + gap * (rows - 1)
        start_y = top + max(0, (avail - block_h) // 2)
        for i, s in enumerate(stats):
            r, c = divmod(i, cols)
            x0 = pad + c * (cw + gap)
            y0 = start_y + r * (ch + gap)
            d.rectangle([x0, y0, x0 + cw, y0 + ch], fill=style["panel"],
                        outline=style["rule"], width=1)
            nf, _ = _fit_font(d, s, cw - int(cw * 0.14), ch * 0.56,
                              start=int(min(ch * 0.46, W * 0.10)), min_size=28)
            d.text((x0 + cw // 2, y0 + int(ch * 0.42)), s, font=nf,
                   fill=style["accent"], anchor="mm")
            rule_w = int(cw * 0.16)
            ry = y0 + int(ch * 0.76)
            d.line([(x0 + (cw - rule_w) // 2, ry), (x0 + (cw + rule_w) // 2, ry)],
                   fill=style["accent"], width=3)
        return True

    return False


def render_one(shot, sent_text, style, size, idx, total, out_path, art=None,
               art_scrim=None, base=None, save=True, scene=None):
    """渲一镜。`art` 给了路径就把它铺成背景层（P83），版面一行不动。

    P85 增两个入口参数，给"自适应压暗"复用同一套排版：
    - `base`：已经合成好的背景图（再由调用方决定要不要抬压暗重画）；
    - `save=False`：只画不落盘（`out_path` 允许为 None），把图交回去量对比度。
    这样"量一次再决定"不必复制一份排版代码——复制一份，迟早两边长得不一样。

    P88：`scene` 给了就开程序化氛围层（只在这一镜**没有插画**时生效）。
    有插画的镜不走氛围层——照片上再糊一层颗粒只会变成噪点。
    """
    W, H = size
    img = None
    if base is not None:
        img = base.copy()
        art = art or "auto"                 # 有底图就等于有插画：不画网格
    elif art:
        try:
            import talk_art
            img = talk_art.compose_base(art, (W, H), style.get("bg") or "#0d1117",
                                        scrim=(talk_art.DEFAULT_SCRIM if art_scrim is None
                                               else art_scrim))
        except Exception:
            img = None                       # 背景层失败就退回纯色，绝不拖垮这一镜
    if img is None:
        art = None                           # 回落纯色底时，网格也要跟着回来
        if scene and scene.get("on"):
            try:
                import talk_scene
                img = talk_scene.background(
                    style, (W, H), t=float(shot.get("in") or 0),
                    strength=scene.get("strength"), seed=scene.get("seed"),
                    quant=scene.get("quant"))
            except Exception as e:
                sys.stderr.write("[render] 氛围层画不出来，这一镜退回死平底色：%s\n" % e)
                img = None
    if img is None:
        img = Image.new("RGB", (W, H), style["bg"])
    d = ImageDraw.Draw(img)

    # 底纹：极细网格，让纯色底不至于"PPT 味"。
    # 有插画时不画网格：照片上再叠一层线，会变成"施工图贴照片"的怪味道。
    if not art:
        grid = max(60, W // 24)
        for x in range(0, W, grid):
            d.line([(x, 0), (x, H)], fill=style["panel"], width=1)
        for y in range(0, H, grid):
            d.line([(0, y), (W, y)], fill=style["panel"], width=1)

    pad = int(W * 0.075)
    label = (shot.get("prop") or "").upper()
    lab_f = _font(int(W * 0.016))
    d.text((pad, pad), label, font=lab_f, fill=style["accent"])
    d.line([(pad, pad + int(W * 0.032)), (pad + W * 0.09, pad + int(W * 0.032))],
           fill=style["accent"], width=3)

    board = shot.get("board") or "claim-board"
    full = sent_text or ""
    # 大字印「核心短语」，整句留给底部字幕：否则同一句话会在画面里出现两次
    # （大字 + 字幕），是 P2 验收时最刺眼的一处。chapter-card 例外，那是整章标题。
    text = full if board == "chapter-card" else talk_core.headline(full, board)

    if board == "chapter-card":
        # 章节板是"整章标题"，但句末标点不该画上去；字号也别顶到版心边线
        f, lines = _fit_font(d, _plain(text), int((W - 2 * pad) * _FIT_W), H * 0.4,
                             start=int(W * 0.062))
        y = (H - len(lines) * int(f.size * 1.4)) // 2
        for ln in lines:
            d.text(((W - d.textlength(ln, font=f)) // 2, y), ln, font=f, fill=style["fg"])
            y += int(f.size * 1.4)

    elif board == "data-card":
        # 巨号数字从整句里找（短语可能已经把数字切掉）。
        # 有数字就只画数字：语境句已经由底部字幕在念，副行再写一遍只会让
        # 同一条信息在画面里出现三次（数字 / 副行 / 字幕）。
        num = _big_number(full)
        text = talk_core.caption_no_number(full) or text
        if num:
            nf, _ = _fit_font(d, num, int((W - 2 * pad) * _FIT_W), H * 0.27,
                              start=int(W * 0.095), min_size=76)
            d.text((pad, int(H * 0.215)), num, font=nf, fill=style["accent"])
            lines, f = [], _font(28)
        else:
            # 句子里没有可放大的数：退化成"论点板"版式，不硬凑
            f, lines = _fit_font(d, text, W - 2 * pad, H * 0.40,
                                 start=int(W * 0.040), min_size=30)
            y = int(H * 0.34)
        for ln in lines[:3]:
            d.text((pad, y), ln, font=f, fill=style["fg"])
            y += int(f.size * 1.4)

    elif board == "quote-card":
        _draw_quote(d, text, style, W, H, pad)

    elif board == "compare-panel":
        _draw_compare(d, full, text, style, W, H, pad)

    elif board == "timeline-rail":
        _draw_timeline(d, text, style, W, H, pad)

    elif board == "place-map":
        _draw_place(d, text, style, W, H, pad)

    elif board == "person-card":
        _draw_person(d, text, style, W, H, pad)

    elif board == "hook-title":
        _draw_hook(d, text, style, W, H, pad)

    elif board == "claim-board":
        _draw_claim(d, text, style, W, H, pad)

    elif board in ("flow-steps", "route-map", "stat-grid"):
        # 三类结构化板：拆得出元素就画真版式，拆不出退回大字版式
        if not _draw_structured(d, board, full, style, W, H, pad):
            _draw_big_text(d, text, style, W, H, pad, board)

    else:  # 未知板型：通用兜底
        _draw_big_text(d, text, style, W, H, pad, board)

    # 页脚：镜号 + 总镜数（口播片的行业惯例，方便返修定位）
    ff = _font(int(W * 0.014))
    foot = "%02d / %02d" % (idx, total)
    d.text((pad, H - pad - int(W * 0.014)), foot, font=ff, fill=style["dim"])
    d.line([(pad, H - pad), (W - pad, H - pad)], fill=style["rule"], width=2)

    if not save or out_path is None:
        return img
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, "PNG")
    return out_path


# ── 自适应压暗（P85 起，P86 把阶梯搬进 talk_art 与 html 通道共用）──────────
# 真机量出来的事实：同一张亮底插画，1920×1080 上 0.55 只有 4.11:1、0.65 是 4.29:1，
# 要 0.75 才过 AA 的 4.5。也就是说"固定 0.55"在亮素材上必然不达标。
# 但又不能把默认一抬到 0.75：暗素材会被压成一块黑（P83 的 s0001 本来就 15:1，压了纯亏）。
# 所以改成"先按 0.55 画，量一次，不达标就抬一档再画"——只在该抬的素材上抬。
# 阶梯常量本体在 talk_art（两条通道共用），这里只留别名，免得老代码/老单测引用断掉。
ART_SCRIM_LADDER = talk_art.ART_SCRIM_LADDER
ART_RATIO_MIN = talk_art.ART_RATIO_MIN


def render_shot(shot, sent_text, style, size, idx, total, out_path, art=None,
                art_scrim=None, auto=None, band=(0.22, 0.98), art_fallback=True,
                scene=None):
    """渲一镜并（有插画时）保证文字对比度达标。返回 (path, meta)。

    meta 里记 `scrim`（实际用的那档）与 `ratio`（量到的对比度），
    两个数都要落进 frames.json —— 复查时"为什么这一镜这么暗"得有据可查。
    P87：降级成纯色底时 `scrim` 仍写"试到的最后一档"（那是下次该往哪调的依据），
    用 `fallback: True` 标明"这一档没用上"。把 scrim 写成 None 会让 P85 那条
    "显式给 0.55 就别擅自抬"的契约读不出来。

    P86：阶梯与"合成 → 量 → 抬"的循环都收进 `talk_art.resolve_scrim`，
    这里只提供"怎么量"——把版式画上去再量（量的必须是人眼看到的那一帧）。
    """
    if not art:
        p = render_one(shot, sent_text, style, size, idx, total, out_path, scene=scene)
        return p, {"scrim": None, "ratio": None, "tries": 0}
    try:
        import talk_art as _ta
    except Exception:
        p = render_one(shot, sent_text, style, size, idx, total, out_path, art=art,
                       art_scrim=art_scrim, scene=scene)
        return p, {"scrim": art_scrim, "ratio": None, "tries": 1}

    def _measure(base_img):
        r = _ta.text_contrast_multi(
            render_one(shot, sent_text, style, size, idx, total, None,
                       art=art, base=base_img, save=False))
        if r:
            return r
        # P86：这一镜框不到可识别的字（小字板 / 数据板）→ 退回量底色，并换算成量帧口径。
        # 以前这种情况会"量不到就停"，结果同一镜 html 通道抬到 0.75、pil 停 0.55，
        # 两条通道给两个画面 —— 量不到字不等于不用管对比度。
        rb = _ta.band_contrast(base_img)
        if rb and rb.get("ratio") is not None:
            return dict(rb, ratio_raw=rb["ratio"],
                        ratio=round(rb["ratio"] / _ta.BASE_RATIO_SCALE, 2),
                        fallback="band")
        return None

    got = _ta.resolve_scrim(art, size, style_bg=style.get("bg") or "#0d1117",
                            scrim=art_scrim, auto=(auto is not False),
                            measure=_measure)
    if got.get("base") is None:
        p = render_one(shot, sent_text, style, size, idx, total, out_path, scene=scene)
        return p, {"scrim": None, "ratio": None, "tries": 0, "why": "合成失败，回落纯色底"}
    if got.get("fallback") and art_fallback:
        # P87：抬到 0.85 还过不了 4.5 的素材，贴着它就是"观众看不清字"。
        # 与其出一帧糊字再写一行警告，不如退回纯色底——画面朴素，但读得清楚。
        # 账上必须写明（不然下次看片会以为插画没配上）。
        p = render_one(shot, sent_text, style, size, idx, total, out_path, scene=scene)
        return p, {"scrim": got.get("scrim"), "ratio": got.get("ratio"),
                   "tries": got.get("tries") or 0,
                   "fallback": True, "need": got.get("need"),
                   "why": "压到最暗仍不过 %.1f:1，降级纯色底" % float(got.get("need") or 0)}
    p = render_one(shot, sent_text, style, size, idx, total, out_path, art=art,
                   base=got["base"])
    return p, {"scrim": got.get("scrim"), "ratio": got.get("ratio"),
               "tries": got.get("tries") or 0, "band": list(band),
               "fallback": bool(got.get("fallback"))}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", required=True)
    ap.add_argument("--voice", default="", help="voice.json，用于取每镜的句子文本")
    ap.add_argument("--out", required=True)
    ap.add_argument("--style-file", default="")
    ap.add_argument("--style", default="mystery-dossier")
    ap.add_argument("--ar", default="16:9")
    # P83：插画背景层。默认不给 = 与以前逐像素一致；给了目录就只读查图，找不到照旧出图板。
    ap.add_argument("--art-dir", default="", help="插画目录（<镜号>.png）；缺图自动回落")
    ap.add_argument("--art-scrim", type=float, default=None,
                    help="底部压暗强度 0~1（默认 0.55）")
    ap.add_argument("--no-art", default="0", help="1 = 这次不贴插画（对照实验 / 复查老片用）")
    # P85：自适应压暗。默认开（不达标就抬一档）；关掉就固定用 --art-scrim 那一档。
    ap.add_argument("--no-auto-scrim", default="0",
                    help="1 = 不自动抬压暗（固定用 --art-scrim 或默认 0.55）")
    # P86：进度条归谁画。pil 是静帧通道，条要逐帧变长，画布画不出来 —— 所以这里
    # 永远如实报 hud_bar=false（交给 T5 合成层），只把条高收下来传给 T5 对齐。
    # 以前这两个键根本没定义，frames.json 里也没有 hud_bar，T5 的判据
    # `meta.get("hud_bar") is False` 永远不成立 → 成片底部一条都没有。
    ap.add_argument("--hud-bar", default="0", help="1 = 想让画布画（pil 画不了，仍交给 T5）")
    ap.add_argument("--hud-bar-h", type=int, default=0, help="条高 px（0 = 交给 T5 按帧高推）")
    # P87：压到最暗仍不过 AA → 这一镜降级纯色底（默认开；`--no-art-fallback` 关掉）
    ap.add_argument("--no-art-fallback", default="0",
                    help="1 = 即使不够也照贴（只要画面，不管字读不读得清）")
    # P88：程序化氛围层（纯色底时的光斑/颗粒/扫描线）。默认开 —— 它替代的是"死平底色"，
    # 关掉才要显式 --no-scene 1。quant 是成本闸门：连续漂移会让每帧都不同、静帧复用失效。
    ap.add_argument("--no-scene", default="0", help="1 = 关掉氛围层（退回死平底色）")
    ap.add_argument("--scene-strength", type=float, default=None, help="0~1，默认 0.6")
    ap.add_argument("--scene-seed", type=int, default=None, help="随机种子（同种子同画面）")
    ap.add_argument("--scene-quant", type=float, default=None, help="画面跳格秒数，默认 0.5")
    a = ap.parse_args(argv)

    plan = json.loads(Path(a.plan).read_text(encoding="utf-8"))
    voice = {}
    if a.voice and Path(a.voice).exists():
        voice = json.loads(Path(a.voice).read_text(encoding="utf-8"))

    styles = dict(BUILTIN_STYLES)
    if a.style_file and Path(a.style_file).exists():
        try:
            extra = json.loads(Path(a.style_file).read_text(encoding="utf-8"))
            for k, v in (extra.get("styles") or {}).items():
                styles.setdefault(k, {}).update(v)
        except Exception as e:
            sys.stderr.write("[render] styles_talk.json 解析失败，用内置色板：%s\n" % e)
    style = styles.get(plan.get("style_set") or a.style) or styles["mystery-dossier"]

    ar = plan.get("ar") or a.ar
    size = SIZE.get(ar, SIZE["16:9"])
    shots = plan.get("shots") or []
    sents = {s["i"]: s.get("text", "") for s in (voice.get("sentences") or [])}

    out_dir = Path(a.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    arts = {}
    if a.art_dir:
        # 防"自食"：插画目录和产出目录同一个，就等于把上一版的帧当插画贴回去
        # （P83 实测踩过：八镜全变成"上一版自己"，art=8）。
        try:
            if Path(a.art_dir).resolve() == out_dir.resolve():
                sys.stderr.write("[render] 插画目录与产出目录相同，已忽略（会自食旧帧）\n")
                a.art_dir = ""
        except Exception:
            pass
    # P84：不再要求显式给 --art-dir。`<run>/art`、`<run>/.art-cache` 里有图就贴，
    # 与 html 通道同一个入口（art_map），免得"一条通道贴、另一条不贴"。`--no-art` 关掉。
    if str(a.no_art) not in ("1", "true", "yes", "on"):
        try:
            import talk_art
            arts = talk_art.art_map(Path(a.plan).parent, art_dir=(a.art_dir or None),
                                    style=plan.get("style_set") or a.style,
                                    ids=[sh["id"] for sh in shots])
        except Exception as e:
            sys.stderr.write("[render] 插画目录读不了，本批全走图板：%s\n" % e)
            arts = {}
    made = []
    n_art = 0
    n_fb = 0
    scrims = []
    # P88：氛围层的账。开关/强度/种子/跳格都要落盘 —— 复查时"这张底色为什么和上次
    # 不一样"必须能追到某一项参数变了，而不是靠猜。
    scene = None
    try:
        import talk_scene as _ts
        scene = _ts.payload(style,
                            on=str(a.no_scene) not in ("1", "true", "yes", "on"),
                            strength=(_ts.DEFAULT_STRENGTH if a.scene_strength is None
                                      else a.scene_strength),
                            seed=(_ts.DEFAULT_SEED if a.scene_seed is None else a.scene_seed),
                            quant=(_ts.DEFAULT_QUANT if a.scene_quant is None else a.scene_quant))
    except Exception as e:
        sys.stderr.write("[render] 氛围层参数读不出来，本批退回死平底色：%s\n" % e)
        scene = None
    _fb_on = str(a.no_art_fallback) not in ("1", "true", "yes", "on")
    # P110：这一片最多配几张插画（`visual_plan.json` 的 `max_n`，0/没有 = 不限）。
    # `art_map` 已经按它截过，这里只是把它记进账——"3 镜插画"到底是全部还是被上限砍过，
    # 只看张数看不出来。
    try:
        _art_max = int((plan or {}).get("max_n") or 0)
    except (TypeError, ValueError):
        _art_max = 0
    for k, sh in enumerate(shots, start=1):
        ids = range(int(sh["from_sentence"]), int(sh["to_sentence"]) + 1)
        text = "".join(sents.get(i, "") for i in ids)
        fp = out_dir / ("%s.png" % sh["id"])
        art = arts.get(sh["id"])
        _auto = False if str(a.no_auto_scrim) in ("1", "true", "yes", "on") else None
        _p, _m = render_shot(sh, text, style, size, k, len(shots), fp, art=art,
                             art_scrim=a.art_scrim, auto=_auto, art_fallback=_fb_on,
                             scene=scene)
        if art:
            n_art += 1
            scrims.append(_m.get("scrim"))
            if _m.get("fallback"):
                n_fb += 1
        made.append({"id": sh["id"], "file": str(fp).replace("\\", "/"),
                     "dur": sh["dur"], "board": sh.get("board"),
                     # P87：`art` 记的是"这一镜成片里到底有没有插画"——
                     # 降级成纯色底的那镜，art 必须是 false，否则账上说它有图、
                     # 画面里却是纯色，复查的人会怀疑自己眼睛。
                     "art": bool(art) and not (_m.get("fallback") and _fb_on),
                     "art_fallback": bool(_m.get("fallback")) if art else False,
                     # P85：这一镜实际用的压暗值 / 量到的对比度（复查要有据可查）
                     "scrim": _m.get("scrim"), "ratio": _m.get("ratio")})

    # 注意：`not a.no_auto_scrim` 是**字符串**取反 —— argparse 默认 "0" 也是非空串，
    # 于是自适应明明开着、账上却写 auto=false（P86 真机在任务详情里看到的就是这个）。
    _auto_on = str(a.no_auto_scrim) not in ("1", "true", "yes", "on")
    _scrim = a.art_scrim
    if n_art and _scrim is None:
        _vals = sorted([s for s in scrims if s is not None])
        _scrim = _vals[len(_vals) // 2] if _vals else None
    (out_dir / "frames.json").write_text(
        json.dumps({"ar": ar, "size": list(size), "mode": "pil", "frames": made,
                    # P85：与 html 通道同名同义，check_talk 才能用一把尺量两条通道
                    "art_n": n_art,
                    # P110：张数上限（0 = 不限）。张数一样时，"上限 6、配了 6 张"和
                    # "没设上限、正好 6 镜有图"是两件事。
                    "art_max": _art_max,
                    "art": {"has": bool(n_art), "n": n_art, "scrim": _scrim,
                            "auto": _auto_on, "fallback_n": n_fb,
                            "max": _art_max,
                            "scrims": [s for s in scrims if s is not None]},
                    # P86：如实说"画布没画条"，T5 才会把条补上（见 argparse 处注释）
                    "hud_bar": False, "hud_bar_h": int(a.hud_bar_h or 0),
                    # P88：氛围层账（on=false 时 strength/seed 仍照记，那是"下次开回来用什么"）
                    "scene": scene or {"on": False}},
                   ensure_ascii=False, indent=1), encoding="utf-8")
    _write_timing(out_dir, channel="pil", frames=len(made), t0=_T_T0,
                  art_n=n_art, art_auto=_auto_on, art_fallback_n=n_fb,
                  hud_bar=False,
                  hud_bar_h=int(a.hud_bar_h or 0),
                  art_scrims=[s for s in scrims if s is not None],
                  scene=scene)
    print(json.dumps({"frames": len(made), "ar": ar, "art": n_art,
                      "art_fallback": n_fb}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
