# -*- coding: utf-8 -*-
"""P83：把插画合成成「背景层」，并量一次文字区对比度。

只做两件事，都很克制：
1. `compose_base()`：把插画缩放铺满画幅、压暗、去饱和，再叠一层自下而上的压暗渐变。
   版式（标题、数字、步骤）一个字都不动 —— 所以最坏情况只是"背景不好看"，不会"字看不清"。
2. `text_contrast()`：在文字带里把"接近文字色的像素"当字、其余当背景，算 WCAG 对比度。
   这是把"字看不清"从肉眼判断变成数字的第一步。

不做：不调模型、不下载、不缓存写盘（缓存由 `art_map()` 只读查找）。
"""
from __future__ import annotations

import json
from pathlib import Path

try:
    from PIL import Image, ImageEnhance, ImageDraw
except Exception:                                   # pragma: no cover
    Image = None

DEFAULT_SCRIM = 0.55
FG = (242, 239, 230)      # 版式里的正文色（styles_talk 的 fg 就是这个量级）

# ── 压暗阶梯（P85 起，P86 收成两条通道共用的一份）──────────────────────────
# 0.55 是默认；亮素材按 0.65/0.75/0.85 往上抬才是 AA 达标。阶梯必须**只有一份**：
# P85 时 Pillow 通道自己写了一份，html 通道没有，于是同一条片子在两条通道上
# 一个会自动抬、一个永远 0.55，T6 量出来的对比度差一大截，还没法解释。
ART_SCRIM_LADDER = (0.55, 0.65, 0.75, 0.85)
ART_RATIO_MIN = 4.5       # WCAG AA 正文线
# P86：渲前量底色比渲后量帧**系统性偏高**（真机同一条片子：暗素材 16.87 对 15.43、
# 亮平涂 5.15 对 0.75 档的 4.84、极亮 5.17 对 4.72，比值都在 +9%~+15%）。
# 原因是量帧时字本身和它周围被混色的抗锯齿边被剔出了"背景"，而量底色时它们还在，
# 于是底色显得"更暗、更好看"。两条通道若共用 4.5 这个门槛，同一条片子会一个抬档、
# 一个不抬（真机第一次就是 pil 0.75 / html 0.65）。所以量底色时把门槛按上限放大 15%
# 抵掉这块虚高：宁可多压一点点，也不要两条通道给出两个答案。
BASE_RATIO_SCALE = 1.15
# 分区量：上段罩大标题（口播大字从 0.32H 起排）、下段罩副行与落款，取最差的一段
ART_BANDS = ((0.22, 0.48), (0.48, 0.98))


def _rgb(hexstr, fallback=(13, 17, 23)):
    s = str(hexstr or "").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    try:
        return tuple(int(s[i:i + 2], 16) for i in (0, 2, 4))
    except Exception:
        return fallback


def cover_resize(img, size):
    """等比放大到铺满，再居中裁切（不拉伸，不出现黑边）。"""
    W, H = int(size[0]), int(size[1])
    w, h = img.size
    scale = max(W / float(w), H / float(h))
    nw, nh = max(W, int(round(w * scale))), max(H, int(round(h * scale)))
    img = img.resize((nw, nh), Image.LANCZOS)
    left = (nw - W) // 2
    top = (nh - H) // 2
    return img.crop((left, top, left + W, top + H))


def _prep(art_path, size, brightness=0.62, saturation=0.85):
    """插画 → 缩放铺满 + 压亮度 + 去饱和（不含压暗渐变）。

    P86 把这一步与压暗分开，只为一件事：自适应压暗要在同一张底上试 2–4 档，
    旧写法每试一档就重开文件、重做一次 LANCZOS 缩放（一张 2048 宽的图约 30–60ms），
    八镜四档就是几十次白缩放。分开之后缩放只做一次，抬压暗只是重叠一层渐变。
    """
    try:
        art = Image.open(str(art_path)).convert("RGB")
    except Exception:
        return None
    W, H = int(size[0]), int(size[1])
    base = cover_resize(art, (W, H))
    base = ImageEnhance.Brightness(base).enhance(float(brightness))
    return ImageEnhance.Color(base).enhance(float(saturation))


def _apply_scrim(base, style_bg="#0d1117", scrim=DEFAULT_SCRIM):
    """在底图上叠"自下而上"的压暗渐变。返回新图（不改入参）。

    P85 把起点从 0.42 提到 0.22，并且改成分两段：
    旧版只压下半页，而口播的大标题从 0.32 起排 —— 抬 scrim 对大标题**一点用都没有**
    （真机实测：0.55/0.75/0.85 三档在标题带量出来全是 2.84，一模一样）。
    现在 0.22–0.50 线性走到满强度（正好罩住标题带），0.50 以下保持满强度。
    """
    if base is None:
        return None
    W, H = base.size
    grad = Image.new("L", (W, H), 0)
    gd = ImageDraw.Draw(grad)
    start = int(H * 0.22)
    mid = int(H * 0.50)
    span_a = max(1, mid - start)
    strength = int(255 * max(0.0, min(1.0, float(scrim))))
    for y in range(start, H):
        k = min(1.0, (y - start) / span_a)
        gd.line([(0, y), (W, y)], fill=int(k * strength))
    dark = Image.new("RGB", (W, H), _rgb(style_bg, (8, 10, 14)))
    return Image.composite(dark, base, grad)


def compose_base(art_path, size, style_bg="#0d1117", scrim=DEFAULT_SCRIM,
                 brightness=0.62, saturation=0.85):
    """插画 → 背景层。返回 RGB；失败返回 None（调用方退回纯色底）。"""
    return _apply_scrim(_prep(art_path, size, brightness, saturation),
                        style_bg=style_bg, scrim=scrim)


def _lum(rgb):
    def ch(v):
        v = v / 255.0
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = rgb[:3]
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def contrast_ratio(l1, l2):
    a, b = max(l1, l2), min(l1, l2)
    return (a + 0.05) / (b + 0.05)


def text_contrast(img, band=(0.45, 0.98), fg=FG, near=38):
    """文字带里估一次对比度。

    做法：取画面 `band` 这一段（默认中下到底部），把每个像素与 `fg` 的通道差
    最大值小于 `near` 的当作"字"，其余当"背景"；分别取中位亮度算 WCAG 比值。
    字太少（<200 px）说明这一镜没有大字，返回 None —— 不要拿"没有字"当"对比度很好"。
    """
    if img is None:
        return None
    W, H = img.size
    y0, y1 = int(H * band[0]), int(H * band[1])
    px = img.crop((0, y0, W, y1)).convert("RGB").load()
    w = W
    fg_px, bg_px = [], []
    for y in range(0, y1 - y0, 2):
        for x in range(0, w, 2):
            r, g, b = px[x, y]
            if max(abs(r - fg[0]), abs(g - fg[1]), abs(b - fg[2])) <= near:
                fg_px.append((r + g + b) / 3.0)
            else:
                bg_px.append((r + g + b) / 3.0)
    if len(fg_px) < max(50, (W * (y1 - y0)) // 8000) or len(bg_px) < 1000:
        return None
    fg_px.sort()
    bg_px.sort()
    fg_l = _lum((fg_px[len(fg_px) // 2],) * 3)
    bg_l = _lum((bg_px[len(bg_px) // 2],) * 3)
    return {
        "ratio": round(contrast_ratio(fg_l, bg_l), 2),
        "fg_lum": round(fg_l, 4),
        "bg_lum": round(bg_l, 4),
        "fg_px": len(fg_px),
        "bg_px": len(bg_px),
        "band": list(band),
    }


def text_contrast_multi(img, bands=((0.22, 0.48), (0.48, 0.98)), fg=FG, near=38):
    """分区量，取最差的那一段。

    为什么不能只量一整条带：`text_contrast` 取的是**中位亮度**，而背景是"底部压暗"，
    整条带一起量时，下半页被压黑的部分会把中位数拉下去，于是"标题压在亮背景上"
    也能算出 4.5 以上（P85 合成样本实测：整带 4.6，但标题所在的上段只有 2.5）。
    分区之后，"最差的那一段"才是真正的可读性下限。
    """
    rows = []
    for b in bands:
        r = text_contrast(img, band=b, fg=fg, near=near)
        rows.append({"band": list(b), "ratio": (r or {}).get("ratio")})
    vals = [x["ratio"] for x in rows if x["ratio"] is not None]
    if not vals:
        return None
    worst = min(rows, key=lambda x: (x["ratio"] is None, x["ratio"] if x["ratio"] is not None else 99))
    return {"ratio": min(vals), "worst_band": worst["band"], "bands": rows}


def band_contrast(img, bands=ART_BANDS, fg=FG, step=None):
    """**没有字**的图上量"字压上去够不够"：每段取背景中位亮度，与文字色算 WCAG 比值。

    为什么需要另一把尺子：`text_contrast` 靠"找接近文字色的像素"来判字与底，
    前提是这一镜已经画上字了。html 通道的背景层是**渲之前**在 Python 里合成内联的，
    那一刻画面上一个字都没有 —— 拿 `text_contrast` 去量只会得到 None（字太少），
    于是"自适应压暗"在 html 通道永远迈不出第一步。
    这里改成直接量底色：文字色固定（`FG`），背景亮度是唯一变量，比值就能算。
    """
    if img is None:
        return None
    W, H = img.size
    st = int(step or max(2, W // 480))
    rows = []
    for b in bands:
        y0, y1 = int(H * b[0]), int(H * b[1])
        px = img.crop((0, y0, W, y1)).convert("RGB").load()
        h = max(1, y1 - y0)
        vals = []
        for y in range(0, h, st):
            for x in range(0, W, st):
                r, g, bl = px[x, y]
                vals.append((r + g + bl) / 3.0)
        if not vals:
            rows.append({"band": list(b), "ratio": None})
            continue
        vals.sort()
        bg_l = _lum((vals[len(vals) // 2],) * 3)
        fg_l = _lum(fg)
        rows.append({"band": list(b), "ratio": round(contrast_ratio(fg_l, bg_l), 2)})
    ok = [x for x in rows if x["ratio"] is not None]
    if not ok:
        return None
    worst = min(ok, key=lambda x: x["ratio"])
    return {"ratio": worst["ratio"], "worst_band": worst["band"], "bands": rows}


def resolve_scrim(art_path, size, style_bg="#0d1117", scrim=None, auto=True,
                  ladder=ART_SCRIM_LADDER, ratio_min=ART_RATIO_MIN, bands=ART_BANDS,
                  measure=None, brightness=0.62, saturation=0.85):
    """按阶梯找"够用的压暗档"。两条通道共用这一份，返回 dict。

    - `measure(img)` 给 Pillow 通道用：它能把版式画上去再量（`text_contrast_multi`），
      量的就是"最终那一帧"；不给就退回 `band_contrast`（html 通道渲前量底色）。
    - `scrim` 显式给了、或 `auto=False` → 只用这一档，**不再自动抬**（人调了参数就该听人的）。
    - 量不出来（`ratio is None`）→ **停在第一档**，不往 0.85 一路压黑。
      P85 的注释写着"量不到字就别再抬了"，可代码写的是 `continue`，实际会抬到底 ——
      注释和代码不一致，P86 按注释改。
    - 量底色的读数统一**换算成"量帧口径"**再比门槛、再上报（除以 `BASE_RATIO_SCALE`），
      这样两条通道的 `ratio` 和 `scrim` 是同一把尺子的结果，T6 上不会出现
      "同一条片子 html 5.15 / pil 4.84"这种没法解释的差。

    返回 `{base, scrim, ratio, ratio_raw, ratio_unit, need, fallback, tries, worst_band}`；
    `base` 是压好的背景层，`fallback` 为真表示"这一镜的素材压到最暗也不够读"
    （渲染侧据此决定要不要降级成纯色底）。
    """
    base0 = _prep(art_path, size, brightness=brightness, saturation=saturation)
    if base0 is None:
        return {"base": None, "scrim": None, "ratio": None, "tries": 0,
                "worst_band": None, "why": "插画读不了，回落纯色底"}
    if scrim is not None or not auto:
        steps = (DEFAULT_SCRIM if scrim is None else float(scrim),)
    else:
        steps = tuple(ladder or ART_SCRIM_LADDER)
    need = float(ratio_min)
    last, tries, unit = None, 0, "frame"
    for sc in steps:
        img = _apply_scrim(base0, style_bg=style_bg, scrim=sc)
        if measure:
            r = measure(img)
            unit = "frame" if r else "frame"
        else:
            r = band_contrast(img, bands=bands)
            unit = "base"
            if r and r.get("ratio") is not None:
                r = dict(r, ratio_raw=r["ratio"],
                         ratio=round(r["ratio"] / BASE_RATIO_SCALE, 2))
        tries += 1
        last = (sc, img, r)
        ratio = (r or {}).get("ratio")
        if ratio is None:
            break                       # 量不出来就别抬，抬了也没有依据
        if ratio >= need:
            break
    sc, img, r = last
    _ratio = (r or {}).get("ratio")
    # P87：抬到最暗一档还不过线 → `fallback=True`。这一步只做"判定"，不做决定：
    # 要不要因此把这一镜降级成纯色底，由渲染侧按 `talk_art_fallback` 决定。
    # 以前这里什么都不说，报告里只有一行"对比度 3.8 < 4.5（只报不拦）"，
    # 片子照出——观众看到的是糊字，而账上写的是"已知问题"。
    _fallback = bool(_ratio is not None and _ratio < need)
    return {"base": img, "scrim": round(float(sc), 3),
            "ratio": _ratio,
            "ratio_raw": (r or {}).get("ratio_raw"),
            "ratio_unit": unit,
            "worst_band": (r or {}).get("worst_band"),
            "need": round(need, 2),
            "fallback": _fallback,
            "tries": tries}


def dhash(path, hash_size=8):
    """差值哈希：缩到 (n+1)×n 灰度，逐行比"左 > 右"，得到一个 64 位整数。

    为什么不用更准的 pHash：这里要判的是"两张插画是不是同一张脸/同一个房间"，
    8×8 的差值已经够用，而且不依赖 DCT，纯 PIL 就能跑，单测也不用装别的。

    注意它有个天生盲区（P86 单测自己撞出来的）：**近乎纯色的图**左右几乎相等，
    不论是亮米色还是深蓝，哈希都会落到 0（全 0 位）——两张完全不同的纯色图会被判
    "距离 0，同一张"。所以判重必须再配一条平均亮度差（见 `_sig` / `SAME_LUM_DIFF`）。
    """
    im = Image.open(str(path)).convert("L").resize(
        (hash_size + 1, hash_size), Image.BILINEAR)
    px = list(im.getdata())
    bits = 0
    for y in range(hash_size):
        row = px[y * (hash_size + 1):(y + 1) * (hash_size + 1)]
        for x in range(hash_size):
            bits = (bits << 1) | (1 if row[x] > row[x + 1] else 0)
    return bits


def hamming(a, b):
    """两个哈希差几位（0 = 完全一样，64 = 完全相反）。"""
    return bin(int(a) ^ int(b)).count("1")


# 判重的第二条轴：平均亮度差。dHash 只看结构（左右谁亮），对"整体亮度"完全无感，
# 纯色/大面积平涂的图会全部落到 0 位 → 一深一浅两张也被当成同一张。
SAME_LUM_DIFF = 18        # 平均亮度差（0–255）超过它就不再算"同一张"

_SIG_CACHE = {}


def _sig(path):
    """(dhash, 平均亮度)。同一张图在一次质检里会被相邻/隔镜两轮各问一次，缓存住。"""
    p = Path(str(path))
    try:
        key = (str(p), p.stat().st_mtime_ns, p.stat().st_size)
    except Exception:
        key = (str(p), 0, 0)
    if key in _SIG_CACHE:
        return _SIG_CACHE[key]
    bits = dhash(p)
    try:
        g = Image.open(str(p)).convert("L").resize((32, 18), Image.BILINEAR)
        px = list(g.getdata())
        lum = sum(px) / float(len(px) or 1)
    except Exception:
        lum = None
    _SIG_CACHE[key] = (bits, lum)
    return bits, lum


def same_art(a, b, min_dist=8):
    """两张插画像不像同一张。返回 (`dist`, `lum_diff`) 或 None（打不开）。

    判据两道：结构距离 < `min_dist` **且** 平均亮度差 < `SAME_LUM_DIFF`。
    只判结构会放过"同一套版式换了底色"被误报，也会漏掉纯色图那种全 0 的假同类。
    """
    try:
        ba, la = _sig(a)
        bb, lb = _sig(b)
    except Exception:
        return None
    d = hamming(ba, bb)
    dl = None if (la is None or lb is None) else abs(float(la) - float(lb))
    if d >= int(min_dist):
        return {"dist": d, "lum_diff": dl, "same": False}
    if dl is not None and dl >= SAME_LUM_DIFF:
        return {"dist": d, "lum_diff": dl, "same": False}
    return {"dist": d, "lum_diff": dl, "same": True}


def adjacent_dupes(shots, arts, min_dist=8):
    """相邻两镜的插画有多像。只比**真正相邻且都带图**的一对。

    为什么要"相邻"：一条片子里隔了三镜出现相似构图不算问题，观众早忘了；
    相邻两镜贴同一张图（或者只换了个角度）才是"这人偷懒"的观感来源。
    中间有一镜没有图就直接断开——它俩在成片里不相邻。
    """
    out = []
    prev = None
    for sh in (shots or []):
        sid = str(sh.get("id") or "")
        cur = (arts or {}).get(sid)
        if cur:
            if prev:
                r = same_art(prev[1], cur, min_dist=min_dist)
                if r and r.get("same"):
                    out.append({"a": prev[0], "b": sid, "dist": r["dist"],
                                "lum_diff": (None if r.get("lum_diff") is None
                                             else round(r["lum_diff"], 1))})
            prev = (sid, cur)
        else:
            prev = None
    return out


def near_dupes(shots, arts, gap=3, min_dist=6):
    """隔一镜/隔两镜的相似插画（P86）。相邻对由 `adjacent_dupes` 管，这里只管 gap≥2。

    为什么还要一条：只比相邻会漏掉最典型的偷懒手法 —— 第一镜和第三镜贴同一张图，
    中间夹一镜别的（首尾呼应、同一场景反复出现），观众看到的仍然是"这张我刚看过"。
    门槛比相邻更严（6 位 vs 8 位）：隔得越远，"像"越不刺眼，但真要像到几乎同一张
    才值得提一句，否则每对同风格插画都会被点出来，警告就没人看了。
    `gap` 是镜位差的上限（3 = 最多隔两镜）。
    """
    rows = [(str(sh.get("id") or ""), (arts or {}).get(str(sh.get("id") or "")))
            for sh in (shots or [])]
    out = []
    for i in range(len(rows)):
        if not rows[i][1]:
            continue
        for j in range(i + 1, min(len(rows), i + int(gap) + 1)):
            if not rows[j][1]:
                continue
            d_gap = j - i
            if d_gap < 2:
                continue                 # 相邻交给 adjacent_dupes，别报两遍
            r = same_art(rows[i][1], rows[j][1], min_dist=min_dist)
            if r and r.get("same"):
                out.append({"a": rows[i][0], "b": rows[j][0], "gap": d_gap,
                            "dist": r["dist"],
                            "lum_diff": (None if r.get("lum_diff") is None
                                         else round(r["lum_diff"], 1))})
    return out


def art_map(run_dir, art_dir=None, style=None, ids=None):
    """这一条 run 里哪些镜已经有插画。只读，不下载、不生成。

    查找顺序：`art_dir/<镜号>.png` → `<run>/.art-cache/<style>/<cache_key>.png`
    → `<run>/art/<镜号>.png`。找不到就是没有，调用方照旧出图板。

    `ids` 是"这一条片子实际有哪些镜"。不给就从 visual_plan.json 里读——
    P84 补这条参数的原因：没有 visual_plan.json 的 run（P82 之前的历史任务）
    以前会一个都找不到，哪怕 `art/` 目录里明明有图。
    """
    run_dir = Path(run_dir)
    out = {}
    plan = {}
    vp = run_dir / "visual_plan.json"
    if vp.exists():
        try:
            plan = json.loads(vp.read_text(encoding="utf-8"))
        except Exception:
            plan = {}
    rows = {r.get("id"): r for r in (plan.get("shots") or [])}
    style = style or plan.get("style") or "mystery-dossier"
    order = [str(i) for i in (ids or [])] or list(rows)
    # P110：一条片子最多配几张（`visual_plan.json` 里的 `max_n`，0/缺省 = 不限）。
    # 截在"找图"这一层，两条渲染通道就都受同一条上限约束——不用各改一遍。
    try:
        _mx = int(plan.get("max_n") or 0)
    except (TypeError, ValueError):
        _mx = 0
    for sid in order:
        if _mx > 0 and len(out) >= _mx:
            break
        cands = []
        if art_dir:
            cands.append(Path(art_dir) / ("%s.png" % sid))
        key = (rows.get(sid) or {}).get("cache_key")
        if key:
            cands.append(run_dir / ".art-cache" / style / ("%s.png" % key))
        cands.append(run_dir / "art" / ("%s.png" % sid))
        for c in cands:
            if c.is_file():
                out[sid] = c
                break
    return out
