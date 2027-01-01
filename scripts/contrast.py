# -*- coding: utf-8 -*-
"""文字对比度判据（WCAG 2.1 AA）。

为什么要有这个模块：页面是深色底，弱化层级一直靠"把灰调暗"。调着调着就调过头了——
卡片底 #12161b 上放 #6b7683 的 12px 说明字，实测对比度 3.85:1，低于小字要的 4.5:1。
人眼在 1080p 上还能勉强读，13 寸本子上就是"看不清写的是什么"。

所以把这件事从"审美"变成"可量"：
  - parse_color：认 #rgb / #rrggbb / #rrggbbaa / rgb() / rgba()
  - rel_lum / ratio：WCAG 的相对亮度与对比度
  - need_ratio：按字号给门槛（小字 4.5，大字 3.0）
  - verdict：给一句人话，说清差多少、要提多亮

注意：这里只算"色块对色块"，不认识透明度叠加（半透明前景会先与背景合成，见 blend）。
"""

import re

# WCAG 2.1：正文（<18.66px 非粗体 / <24px 粗体）要 4.5:1，大字号要 3.0:1
AA_SMALL = 4.5
AA_LARGE = 3.0
# 我们自己加的一道：说明性小字（≤13px）提到 6.0，给"看得清"留余量
COMFORT_SMALL = 6.0

_C_HEX3 = re.compile(r"^#([0-9a-fA-F]{3})$")
_C_HEX6 = re.compile(r"^#([0-9a-fA-F]{6})([0-9a-fA-F]{2})?$")
_C_RGB = re.compile(r"^rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)\s*(?:,\s*([\d.]+)\s*)?\)$")


def parse_color(s):
    """把 CSS 颜色解析成 (r, g, b, a)，分量 0–255，a 是 0–1。认不出返回 None。"""
    if not s:
        return None
    v = str(s).strip().lower()
    if v in ("transparent", "none", ""):
        return None
    m = _C_HEX3.match(v)
    if m:
        h = m.group(1)
        return (int(h[0] * 2, 16), int(h[1] * 2, 16), int(h[2] * 2, 16), 1.0)
    m = _C_HEX6.match(v)
    if m:
        h = m.group(1)
        a = int(m.group(2), 16) / 255.0 if m.group(2) else 1.0
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), a)
    m = _C_RGB.match(v)
    if m:
        r, g, b = (float(m.group(i)) for i in (1, 2, 3))
        a = float(m.group(4)) if m.group(4) else 1.0
        return (int(round(r)), int(round(g)), int(round(b)), a)
    return None


def blend(fg, bg):
    """半透明前景先和背景合成，再算对比度——不合成会高估可读性。"""
    if not fg:
        return bg
    if not bg:
        return fg
    r, g, b, a = fg
    if a >= 0.999:
        return (r, g, b, 1.0)
    br, bg_, bb = bg[0], bg[1], bg[2]
    return (int(round(r * a + br * (1 - a))),
            int(round(g * a + bg_ * (1 - a))),
            int(round(b * a + bb * (1 - a))), 1.0)


def _lin(c):
    c = c / 255.0
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def rel_lum(rgb):
    """WCAG 相对亮度。参数是 (r,g,b[,a])。"""
    r, g, b = rgb[0], rgb[1], rgb[2]
    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def ratio(fg, bg):
    """两个颜色的对比度，1.0–21.0。前景半透明会自动合成。"""
    f = blend(parse_color(fg) if isinstance(fg, str) else fg,
              parse_color(bg) if isinstance(bg, str) else bg)
    b2 = parse_color(bg) if isinstance(bg, str) else bg
    l1, l2 = rel_lum(f), rel_lum(b2)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def need_ratio(font_px, bold=False):
    """按字号给门槛：大字号 3.0，其余 4.5。"""
    px = float(font_px or 12)
    if px >= 24 or (bold and px >= 18.66):
        return AA_LARGE
    return AA_SMALL


def verdict(fg, bg, font_px, bold=False, comfort=False):
    """返回 (是否达标, 一句人话)。

    comfort=True 时对小字用 6.0（说明性文字），这是本项目的自定标准。
    """
    r = ratio(fg, bg)
    need = need_ratio(font_px, bold)
    if comfort and float(font_px or 12) <= 13:
        need = COMFORT_SMALL
    ok = r >= need - 1e-9
    if ok:
        return True, "%.2f:1（要 %.1f，够）" % (r, need)
    # 差多少、要提多亮：按"往白里走"估一个够用的亮度
    return False, "%.2f:1（要 %.1f，差 %.2f）" % (r, need, need - r)


def suggest_lighter(bg, font_px, comfort=True, step=1):
    """给定背景与字号，往白里找一个刚好达标的灰阶，返回 #rrggbb。

    只调亮度、不改色相：深色底上的可读性主要靠亮度差，改色相会破坏配色的统一。
    """
    b = parse_color(bg)
    if not b:
        return None
    need = COMFORT_SMALL if (comfort and float(font_px or 12) <= 13) else need_ratio(font_px)
    lo, hi = 0, 255
    best = None
    for _ in range(24):
        mid = (lo + hi) // 2
        cand = (mid, mid, mid, 1.0)
        if ratio(cand, b) >= need - 1e-9:
            best = mid
            hi = mid
        else:
            lo = mid
    return "#%02x%02x%02x" % (best, best, best) if best is not None else None
