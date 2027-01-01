#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""C3 接触表：把"每镜最后一帧"拼成一张图，让人 20 秒看完 30 镜（P90）。

为什么这件事值得一个步骤，而不是"渲完去文件夹里翻"：

* 一条 30 镜的片子有 900 帧。人要确认"第 7 镜是不是我以为的那一镜"，
  在帧序列里翻是翻不到的——他得知道第 7 镜从第几帧开始。接触表把这个
  索引工作替人做了：一格一镜，格子上写编号/类型/时长。
* 逐帧器只有"帧数对不对"这一条判据。帧数对、内容全错（比如每镜都画出
  题头）它也不报。接触表是**唯一能在 20 秒内看出"整片画的是同一件事"**的东西。

两张判据：

1. `min_dist`：相邻两格 dHash 的最小汉明距离。相邻镜长得一模一样 = 转场没生效
   或者版式没换，`min_dist < 6` 就是信号（纯色图全 0 位这件事 P85 已经踩过，
   所以这里只在**相邻镜**之间比，不做全表两两比）。
2. `cell_frames`：每格实际取的是第几帧。取不到（帧号越界）要写真因，不能静默
   贴一张黑图上去冒充"这镜就长这样"。
"""
from __future__ import annotations

import json
import math
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FONT_CANDIDATES = ("msyh.ttc", "msyhbd.ttc", "simhei.ttf")
TILE_W = {"portrait": 300, "landscape": 340, "square": 320}
LABEL_H = 46


def _font(size):
    for name in FONT_CANDIDATES:
        try:
            return ImageFont.truetype(name, size)
        except Exception:
            continue
    return ImageFont.load_default()


def dhash(img, size=8):
    """dHash：缩到 9×8 灰度，比相邻列。返回 int（64 位以内）。"""
    small = img.convert("L").resize((size + 1, size), Image.BILINEAR)
    px = list(small.getdata())
    bits = 0
    for row in range(size):
        base = row * (size + 1)
        for col in range(size):
            bits = (bits << 1) | (1 if px[base + col] > px[base + col + 1] else 0)
    return bits


def hamming(a, b):
    return bin(int(a) ^ int(b)).count("1")


def _pick_frame(frames_dir, ext, fps, shot):
    """取这一镜"真的说完了"的那一帧，返回 (path, idx)。

    P93 及以前是"收尾前 2 帧"；P94 起由 `codev_plan.pick_index` 按镜头类型给，
    和 C3s 采样表**共用同一处实现**——门上的那格与整段的那格必须是同一帧。
    `shot` 兼容两种入参：整个镜头 dict（新），或旧写法的一个 t1 数值。
    """
    import codev_plan
    if isinstance(shot, dict):
        idx = codev_plan.pick_index(shot, fps)
    else:   # 旧入参：只有 t1，就退回 P93 的口径
        idx = max(0, int(round(float(shot or 0) * fps)) - codev_plan.SAMPLE_TAIL)
    for k in (idx, idx - 1, idx - 2):
        if k < 0:
            continue
        p = frames_dir / ("%05d.%s" % (k, ext))
        if p.is_file():
            return p, k
    return None, idx


def build(edit, frames_dir, out_img, cols=None):
    frames_dir = Path(frames_dir)
    out_img = Path(out_img)
    fmeta = {}
    fp = frames_dir / "frames.json"
    if fp.is_file():
        fmeta = json.loads(fp.read_text(encoding="utf-8"))
    ext = fmeta.get("ext") or "jpg"
    fps = int(edit.get("fps") or fmeta.get("fps") or 30)
    shots = edit.get("shots") or []
    w, h = int(edit.get("w") or 1080), int(edit.get("h") or 1920)
    kind = "portrait" if h > w * 1.2 else ("landscape" if w > h * 1.2 else "square")
    tile_w = TILE_W[kind]
    tile_h = int(round(tile_w * h / float(w)))
    n = len(shots)
    if not cols:
        cols = 6 if kind == "portrait" else 4
    cols = max(1, min(int(cols), max(1, n)))
    rows = int(math.ceil(n / float(cols))) if n else 1

    sheet = Image.new("RGB", (cols * tile_w, rows * (tile_h + LABEL_H)), (10, 13, 17))
    draw = ImageDraw.Draw(sheet)
    f_num = _font(22)
    f_meta = _font(17)

    cells = []
    prev = None
    for i, sh in enumerate(shots):
        p, idx = _pick_frame(frames_dir, ext, fps, sh)
        cx = (i % cols) * tile_w
        cy = (i // cols) * (tile_h + LABEL_H)
        if p is None:
            cells.append({"i": i + 1, "type": sh.get("type"), "idx": idx,
                          "file": "", "err": "帧不存在（%05d.%s）" % (idx, ext),
                          "dhash": None, "dist_prev": None})
            draw.rectangle([cx, cy, cx + tile_w - 1, cy + tile_h - 1], fill=(28, 16, 18))
            draw.text((cx + 10, cy + tile_h // 2), "缺帧", font=f_num, fill=(226, 104, 106))
        else:
            im = Image.open(p).convert("RGB")
            im = im.resize((tile_w, tile_h), Image.LANCZOS)
            sheet.paste(im, (cx, cy))
            dh = dhash(im)
            dist = hamming(prev, dh) if prev is not None else None
            cells.append({"i": i + 1, "type": sh.get("type"),
                          "dur": sh.get("dur"), "idx": idx, "file": p.name,
                          "dhash": "%016x" % dh, "dist_prev": dist})
            prev = dh
        draw.line([cx, cy + tile_h, cx + tile_w, cy + tile_h], fill=(40, 46, 54))
        draw.text((cx + 8, cy + tile_h + 10), "%02d  %s" % (i + 1, sh.get("type") or ""),
                  font=f_num, fill=(230, 237, 243))
        dur = sh.get("dur")
        draw.text((cx + tile_w - 8, cy + tile_h + 14),
                  ("%.1fs" % dur) if dur else "", font=f_meta, fill=(139, 152, 165),
                  anchor="ra")

    dists = [c["dist_prev"] for c in cells if c.get("dist_prev") is not None]
    dupes = [c for c in cells if c.get("dist_prev") is not None and c["dist_prev"] < 6]
    missing = [c for c in cells if c.get("err")]
    info = {
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "shots": n, "cols": cols, "rows": rows, "tile": [tile_w, tile_h],
        # 格子下面那行标题的高度：页面按镜折的时候要靠它把"图"和"字"对齐，
        # 少给这一个数，裁出来的每块会带上下一格的一条边。
        "label_h": LABEL_H,
        "cells": cells,
        "min_dist": min(dists) if dists else None,
        "dupes": [{"i": c["i"], "dist": c["dist_prev"]} for c in dupes],
        "missing": [{"i": c["i"], "err": c["err"]} for c in missing],
        "bytes": 0,
    }
    out_img.parent.mkdir(parents=True, exist_ok=True)
    # 后缀必须留 .jpg：PIL 靠扩展名选编码器，存成 `contact.jpg.part` 会报
    # "unknown file extension"。原子写要的是"先写另一个名字再换"，不是"换掉后缀"。
    tmp = out_img.with_name(out_img.stem + ".part" + out_img.suffix)
    sheet.save(tmp, format="JPEG", quality=88, optimize=True)
    tmp.replace(out_img)
    info["bytes"] = out_img.stat().st_size
    return info


import math  # noqa: E402  （放在末尾会让人以为忘了用；这里显式说明用途：rows 求上取整）


def build_compare_multi(items, out_img, title="", meta=""):
    """把两版或三版同一镜并排画成一张图（P95 两版 / P96 三版）。

    `items` 是 `[(标签, 图片路径), …]`，2 或 3 项，最后一项是"现在这一版"。
    为什么要单独一张图，而不是让人自己在采样表里找那一格：改完的采样表只有
    "改之后"，人要判断"我这一改是变好了还是变坏了"，脑子里得同时记住两版。
    并排一张图把这个记忆工作替人做了——底下写清改了哪些字段、重采了几镜、花了几秒。

    任一版读不到就整体返回 None：宁可不出这张图，也不能出一张"三格里少一格"
    的图——那会让人以为那一版本来就不存在。
    """
    ims = []
    for label, p in list(items or []):
        try:
            ims.append((label, Image.open(p).convert("RGB")))
        except Exception:
            return None
    if len(ims) < 2:
        return None
    base = ims[0][1]
    h = base.size[1] or 1
    kind = "portrait" if h > base.size[0] * 1.2 else ("landscape" if base.size[0] > h * 1.2 else "square")
    tile_w = {"portrait": {2: 380, 3: 300}, "landscape": {2: 520, 3: 420},
              "square": {2: 430, 3: 340}}[kind][min(3, len(ims))]
    tile_h = int(round(tile_w * h / float(base.size[0] or 1)))
    gap, head_h, foot_h, pad = 26, 66, 62, 22
    W = pad * 2 + tile_w * len(ims) + gap * (len(ims) - 1)
    H = head_h + 30 + tile_h + foot_h
    canvas = Image.new("RGB", (W, H), (13, 17, 23))
    draw = ImageDraw.Draw(canvas)
    f_title = _font(30)
    f_label = _font(21)
    f_meta = _font(18)
    if title:
        draw.text((pad, 20), title, font=f_title, fill=(230, 237, 243))
    y0 = head_h + 30
    last = len(ims) - 1
    for i, (im, label) in enumerate([(im, lb) for lb, im in ims]):
        x = pad + i * (tile_w + gap)
        # 最后一版（现在）用金色，前面的用灰色：一眼看出"哪一张是新的"
        draw.text((x, head_h - 4), label, font=f_label,
                  fill=(201, 162, 39) if i == last else (139, 152, 165))
        canvas.paste(im.resize((tile_w, tile_h), Image.LANCZOS), (x, y0))
        draw.rectangle([x - 1, y0 - 1, x + tile_w, y0 + tile_h],
                       outline=(201, 162, 39) if i == last else (90, 96, 104))
    if meta:
        draw.text((pad, y0 + tile_h + 18), meta, font=f_meta, fill=(180, 192, 204))
    out_img = Path(out_img)
    out_img.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_img.with_name(out_img.stem + ".part" + out_img.suffix)
    canvas.save(tmp, format="JPEG", quality=90, optimize=True)
    tmp.replace(out_img)
    return {"file": out_img.name, "bytes": out_img.stat().st_size,
            "size": [W, H], "tile": [tile_w, tile_h], "panels": len(ims),
            "labels": [lb for lb, _ in ims]}


def build_compare(prev_img, new_img, out_img, title="", left="改之前", right="改之后",
                  meta=""):
    """两版并排（P95 的老入口）。三版走 `build_compare_multi`。"""
    return build_compare_multi([(left, prev_img), (right, new_img)], out_img,
                               title=title, meta=meta)


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="C3 接触表：每镜收尾帧拼一张图")
    ap.add_argument("--edit", required=True)
    ap.add_argument("--frames", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--cols", type=int, default=0)
    a = ap.parse_args(argv)
    edit = json.loads(Path(a.edit).read_text(encoding="utf-8"))
    info = build(edit, a.frames, a.out, cols=a.cols or None)
    print(json.dumps({k: v for k, v in info.items() if k != "cells"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
