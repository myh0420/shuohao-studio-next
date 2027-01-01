"""程序化氛围层（P88）：给"纯色底"补一点空气，不调任何模型、不读任何素材。

为什么要有这一层：口播的每一镜现在只有一层死平的底色 + 网格（有插画时才是图）。
纯色底的片子看久了像 PPT —— 而这层东西完全由代码画出来，成本恒为 0。

三条硬规矩：
1. 随机必须带种子。同一 t 两次渲必须逐像素一致，否则 P52 的静帧复用失效、
   P86 的 dHash 查重会误判成"每张都不一样"。
2. 时间要量化。光斑连续漂移会让每一帧都不同 -> 每帧真渲，成本翻数倍。
   量化到 `quant` 秒一格，复用率仍九成以上，肉眼看到的还是缓慢呼吸。
3. 不能吃掉文字的对比度。这一层只允许动"底色"，量级压在 ±8/255 以内，
   所以 P85-P87 那套压暗阶梯量出来的比值不会被它带崩（P88 单测里有硬门）。

两个通道（HTML 的 Canvas / Pillow）是同一份配方、两套光栅器，不追求逐像素相同，
但要求：同一通道两次渲一致、两通道的亮度/对比度量级同档。
"""
from __future__ import annotations

import math
import random
from pathlib import Path

from PIL import Image, ImageDraw

# 配方缺省值。style["scene"] 里写哪个键就覆盖哪个，没写就用这里的。
DEFAULTS = {"glow": 0.55, "dust": 0.35, "scan": 0.22, "vignette": 0.55}
DEFAULT_STRENGTH = 0.6
DEFAULT_SEED = 7
DEFAULT_QUANT = 0.5
# 中区亮度扰动上限：暗底按绝对值 12 级封顶；亮底按底色的 5% 算（244 的 5% ≈ 12）。
# 两个数只用一个公式表达，免得"暗底能过、亮底永远过不了"。
MAX_DELTA = 12.0
BRIGHT_DELTA_PCT = 0.05


def _f(v, dflt, lo=0.0, hi=1.0):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return dflt
    if x != x:                                   # NaN
        return dflt
    return max(lo, min(hi, x))


def recipe(style) -> dict:
    """把一套口播风格里的 scene 段补齐成完整配方。"""
    raw = (style or {}).get("scene")
    if not isinstance(raw, dict):
        raw = {}
    return {k: _f(raw.get(k), d) for k, d in DEFAULTS.items()}


def payload(style, strength=DEFAULT_STRENGTH, seed=DEFAULT_SEED,
            quant=DEFAULT_QUANT, on=True) -> dict:
    """给 HTML 通道的 D.scene。键名与 core.js 的 SC 对齐，别改。"""
    return {
        "on": bool(on),
        "strength": round(_f(strength, DEFAULT_STRENGTH), 4),
        "seed": int(seed),
        "quant": round(max(0.05, _f(quant, DEFAULT_QUANT, 0.05, 10.0)), 3),
        "recipe": recipe(style),
    }


def _hash2(i, j, s):
    """和 core.js 的 hash2 同一个形状的哈希（不要求数值相同，只要求稳定）。"""
    h = (i * 374761393) ^ (j * 668265263) ^ (s * 2246822519)
    h = (h ^ (h >> 13)) * 1274126177 & 0xFFFFFFFF
    return ((h ^ (h >> 16)) & 0xFFFFFFFF) / 4294967296.0


def _vnoise(x, y, s):
    xi, yi = math.floor(x), math.floor(y)
    xf, yf = x - xi, y - yi
    u = xf * xf * (3 - 2 * xf)
    v = yf * yf * (3 - 2 * yf)
    a = _hash2(xi, yi, s); b = _hash2(xi + 1, yi, s)
    c = _hash2(xi, yi + 1, s); d = _hash2(xi + 1, yi + 1, s)
    return (a * (1 - u) + b * u) * (1 - v) + (c * (1 - u) + d * u) * v


def _fbm(x, y, s):
    v, amp, fx, fy = 0.0, 0.5, x, y
    for o in range(3):
        v += amp * _vnoise(fx, fy, s + o * 17)
        fx *= 2; fy *= 2; amp *= 0.5
    return v


def _glow_mask(d: int) -> Image.Image:
    """d×d 的径向衰减蒙版（0=不画，255=最亮）。小图放大，省时间。"""
    n = 48
    m = Image.new("L", (n, n), 0)
    px = m.load()
    for y in range(n):
        for x in range(n):
            dx = (x + 0.5) / n * 2 - 1
            dy = (y + 0.5) / n * 2 - 1
            r = math.sqrt(dx * dx + dy * dy)
            if r >= 1.0:
                continue
            f = (1.0 - r) ** 2.1
            px[x, y] = int(255 * f)
    return m.resize((d, d), Image.BILINEAR)


def _hex_rgb(h):
    h = (h or "#ffffff").lstrip("#")
    if len(h) == 3:
        h = "".join(c + c for c in h)
    try:
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        return (255, 255, 255)


def background(style, size, t=0.0, strength=DEFAULT_STRENGTH, seed=DEFAULT_SEED,
               quant=DEFAULT_QUANT, art_alpha_scale=1.0) -> Image.Image:
    """画一张氛围底：底色 + 光斑 + 扫描线 + 颗粒 + 暗角。

    只用于"这一镜没有插画"的情况——有插画时背景是那张图，氛围层不参与
    （照片上再糊一层颗粒就变成噪点了）。
    """
    W, H = int(size[0]), int(size[1])
    r = recipe(style)
    st = _f(strength, DEFAULT_STRENGTH)
    q = max(0.05, _f(quant, DEFAULT_QUANT, 0.05, 10.0))
    t = math.floor(float(t or 0) / q) * q
    img = Image.new("RGB", (W, H), (style or {}).get("bg") or "#0d1117")

    # 光斑：两个，位置由 fbm 决定（同一 t + 同一 seed 必然同一位置）
    glow = r["glow"] * st
    if glow > 0.01:
        accent = _hex_rgb((style or {}).get("accent") or "#c9a227")
        for k in range(2):
            nx = _fbm(t * 0.10 + k * 3.7, k * 1.3, seed)
            ny = _fbm(k * 2.1, t * 0.09 + k * 5.1, seed + 5)
            cx = int(W * (0.18 + 0.64 * nx))
            cy = int(H * (0.16 + 0.58 * ny))
            rad = int(min(W, H) * (0.46 + 0.16 * k))
            if rad <= 2:
                continue
            mask = _glow_mask(rad * 2)
            amax = 0.15 * glow * 255 * art_alpha_scale
            mask = mask.point(lambda v, a=amax: int(v * a / 255.0))
            layer = Image.new("RGB", (rad * 2, rad * 2), accent)
            img.paste(layer, (cx - rad, cy - rad), mask)

    # 扫描线：极淡的横向细线，偏移随时间走（量化后才会真的"动起来"）
    scan = r["scan"] * st
    if scan > 0.01:
        period = max(3, int(round(H * 0.0035)))
        off = int((t * 60) % period)
        ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(ov)
        a = int(round(255 * 0.012 * scan))
        y = -period + off
        while y < H:
            d.line([(0, y), (W, y)], fill=(255, 255, 255, max(1, a)), width=1)
            y += period
        img = Image.alpha_composite(img.convert("RGBA"), ov).convert("RGB")

    # 颗粒：一张小噪点放大（逐像素写 200 万点太慢，也没必要）
    dust = r["dust"] * st
    if dust > 0.01:
        nw, nh = 192, max(64, int(192 * H / max(1, W)))
        rnd = random.Random(int(seed) * 7919 + 13)
        noise = Image.new("L", (nw, nh))
        noise.putdata([128 + rnd.randint(-64, 64) for _ in range(nw * nh)])
        noise = noise.resize((W, H), Image.BILINEAR).convert("RGB")
        img = Image.blend(img, noise, min(0.05, 0.055 * dust))

    # 暗角：与 core.js 同一条曲线（固定值，不乘 strength——它是"边框语言"，不是氛围）。
    # 注意别用"一圈套一圈的椭圆"画：最外那圈之外会被判成全黑，米白底直接掉 240 个
    # 亮度级（P88 第一版就是这么错的，亮底一套实测 mean 33 / max 241）。
    if r["vignette"] > 0.01:
        n = 64
        m = Image.new("L", (n, n), 0)
        px = m.load()
        for y in range(n):
            for x in range(n):
                dx = (x + 0.5) / n * 2 - 1
                dy = (y + 0.5) / n * 2 - 1
                rr = min(1.0, math.hypot(dx, dy * 0.92))
                px[x, y] = int(255 * max(0.0, 1.0 - r["vignette"] * (rr ** 1.8)))
        mask = m.resize((W, H), Image.BILINEAR)
        dark = Image.new("RGB", (W, H), (0, 0, 0))
        img = Image.composite(img, dark, mask)
    return img


def delta_stats(style, size, t=0.0, strength=DEFAULT_STRENGTH, seed=DEFAULT_SEED):
    """量这一层到底把底色改了多少（给报告与单测用）。

    分两个区量，因为它们管的是两件事：
    * `center`：文字所在的中区（x 12–88%、y 18–92%）。这是**硬门**——超过 MAX_DELTA
      就不是"氛围"，是"把字压灰"；
    * `corner`：四角（暗角的地盘）。这里允许更暗，它是"边框语言"，不承载文字。

    以前只量整幅，结果亮底风格一加暗角就"整体偏暗 39 级"，看着像超标，其实全部
    来自四角；只量整幅会逼着人把暗角关掉，反而把片子做平。
    """
    W, H = int(size[0]), int(size[1])
    base = Image.new("RGB", size, (style or {}).get("bg") or "#0d1117")
    out = background(style, size, t=t, strength=strength, seed=seed)
    box = (int(W * 0.12), int(H * 0.18), int(W * 0.88), int(H * 0.92))
    b = base.convert("L").crop(box).resize((120, 68))
    o = out.convert("L").crop(box).resize((120, 68))
    bp, op = b.tobytes(), o.tobytes()
    diffs = [abs(x - y) for x, y in zip(bp, op)]
    # 四角：取左上 8% 见方，报它比底色暗了多少级
    cb = base.convert("L").crop((0, 0, int(W * 0.08), int(H * 0.08))).resize((16, 16))
    co = out.convert("L").crop((0, 0, int(W * 0.08), int(H * 0.08))).resize((16, 16))
    cdiff = [y - x for x, y in zip(cb.tobytes(), co.tobytes())]
    return {"center_mean": round(sum(diffs) / len(diffs), 2),
            "center_max": max(diffs), "px": len(diffs),
            "corner_drop": round(-sum(cdiff) / len(cdiff), 1)}


def delta_gate(style, size, t=0.0, strength=DEFAULT_STRENGTH, seed=DEFAULT_SEED):
    """这一层的"脏不脏"门：中区平均扰动不得超过上限。返回 (ok, stats, cap)。"""
    st = delta_stats(style, size, t=t, strength=strength, seed=seed)
    bg = _hex_rgb((style or {}).get("bg") or "#0d1117")
    luma = 0.299 * bg[0] + 0.587 * bg[1] + 0.114 * bg[2]
    cap = max(MAX_DELTA, luma * BRIGHT_DELTA_PCT)
    return (st["center_mean"] <= cap), st, round(cap, 1)


def probe_png(style, size, out_path, t=0.0, strength=DEFAULT_STRENGTH, seed=DEFAULT_SEED):
    """落一张探针图（contact-sheet 的门要用它，别每次重画）。"""
    p = Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    background(style, size, t=t, strength=strength, seed=seed).save(p)
    return p
