#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""多板一览：把每类图板各渲一镜，拼成一张联系表（改版式时的"肉眼回归"）。

为什么要单独造 plan，而不是拿真实 run 的 shot_plan：
  * 一镜一类板、镜长固定 4s，改动前后可以直接逐格对比，不受文案长短影响；
  * 有些板型在真稿子里出现得很稀疏（timeline / flow / route / metrics 都要特定句式），
    拿真稿子做回归等于让一整类版式没有样本。

用法：
  python scripts/scene_gallery.py --ar 9:16            # → output/_tests/gallery/gallery-9x16.png
  python scripts/scene_gallery.py --ar 16:9 --frames   # 同时保留逐帧
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import talk_render_html as trh

SCRIPTS_DIR = Path(__file__).resolve().parent
ROOT = SCRIPTS_DIR.parent
SHOT_SEC = 4.0

# 一镜一类板。文案刻意用会真的触发该类命题的写法（数据卡要能抽出百分比，引文卡要带引号，
# 流程卡要能拆出步骤，动线卡要能拆出地点，指标卡要有多个数）。
BOARDS = [
    ("hook-title", "hook", "二〇一六年冬天"),
    ("claim-board", "claim", "现场也没有第三个人"),
    ("quote-card", "quote", "「他说话的时候，喉咙里像卡着一粒沙子。」"),
    ("data-card", "number", "我们对比了三段频谱，重合度只有百分之四十七。"),
    ("compare-panel", "compare", "这不是配音演员的声音，而是另一个人补录的。"),
    ("timeline-rail", "timeline", "晚上九点到凌晨四点，磁带一共倒回转了六次。"),
    ("place-map", "place", "城西那间录音棚，在一条没有路灯的巷子尽头。"),
    ("person-card", "person", "鉴定人姓周，做了十九年声纹比对。"),
    ("chapter-card", "chapter", "第一章 背景里那声咳嗽"),
    ("flow-steps", "flow", "先倒带，再定位到第四分十二秒，然后放大波形。"),
    ("route-map", "route", "从门口到走廊尽头，再到楼下的车库。"),
    ("stat-grid", "metrics", "他花了三年，试了两百多次，最后才定下这台机器。"),
]


def build_plan(ar="9:16"):
    shots, sents = [], []
    for k, (board, prop, text) in enumerate(BOARDS):
        t0 = round(k * SHOT_SEC, 3)
        t1 = round(t0 + SHOT_SEC, 3)
        shots.append({
            "id": "s%04d" % (k + 1), "from_sentence": k + 1, "to_sentence": k + 1,
            "prop": prop, "board": board, "in": t0, "out": t1, "dur": SHOT_SEC,
            "effects": [],
        })
        sents.append({"i": k + 1, "text": text, "start": t0, "end": t1,
                      "chars": len(text)})
    total = round(len(BOARDS) * SHOT_SEC, 3)
    plan = {"version": 1, "ar": ar, "style_set": "mystery-dossier",
            "min_shot": SHOT_SEC, "max_shot": SHOT_SEC, "total_sec": total,
            "shots": shots}
    voice = {"title": "多板一览", "total_sec": total, "sentences": sents}
    return plan, voice


def montage(png_paths, labels, out_png, cols=3, cell_w=560, pad=18, head=52):
    """把各镜帧拼成 cols 列的联系表（只用 Pillow，不新增依赖）。行数按镜数自动算。"""
    from PIL import Image, ImageDraw, ImageFont
    imgs = [Image.open(p).convert("RGB") for p in png_paths]
    scaled = [im.resize((cell_w, round(im.height * cell_w / im.width)), Image.LANCZOS)
              for im in imgs]
    ch = max(im.height for im in scaled)
    rows = (len(scaled) + cols - 1) // cols
    W = pad * 2 + cols * cell_w + (cols - 1) * pad
    H = pad * 2 + head + rows * (ch + head) + (rows - 1) * pad
    sheet = Image.new("RGB", (W, H), "#0b0b0d")
    d = ImageDraw.Draw(sheet)
    try:
        f_reg = ImageFont.truetype(r"C:\Windows\Fonts\msyh.ttc", 18)
        f_bold = ImageFont.truetype(r"C:\Windows\Fonts\msyhbd.ttc", 20)
    except Exception:
        f_reg = f_bold = ImageFont.load_default()
    y = pad
    for i, (im, label) in enumerate(zip(scaled, labels)):
        r, c = divmod(i, cols)
        x = pad + c * (cell_w + pad)
        yy = y + head + r * (ch + head + pad)
        d.text((x, yy - 26), label, font=f_bold, fill="#c9a227")
        sheet.paste(im, (x, yy))
        d.rectangle([x, yy, x + cell_w, yy + im.height], outline="#2a303a", width=1)
    sheet.save(out_png, "PNG")
    return sheet.size


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--ar", default="9:16", choices=("16:9", "9:16"))
    ap.add_argument("--out", default=str(ROOT / "output" / "_tests" / "gallery"))
    ap.add_argument("--frames", action="store_true", help="保留逐帧（默认渲完删，只留联系表）")
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--shot", default="jpg", choices=("jpg", "png"))
    a = ap.parse_args(argv)

    plan, voice = build_plan(a.ar)
    style = trh._load_style(ROOT / "webapp" / "lanes" / "styles_talk.json", "mystery-dossier")
    size = (1080, 1920) if a.ar == "9:16" else (1920, 1080)
    data = trh.build_data(plan, voice, style, size, a.fps)

    tag = a.ar.replace(":", "x")
    out = Path(a.out)
    frames_dir = out / ("frames-" + tag)
    meta = trh.render(data, out / ("scene-" + tag + ".html"), frames_dir, shot=a.shot)
    (frames_dir / "frames.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1),
                                            encoding="utf-8")

    # 每镜取 60% 处的一帧（入场动效已经结束、字幕还没换镜）
    picks, labels = [], []
    ext = meta["ext"]
    for k, s in enumerate(data["shots"]):
        t = s["t0"] + s["dur"] * 0.6
        idx = min(meta["count"] - 1, int(round(t * a.fps)))
        picks.append(frames_dir / ("%05d.%s" % (idx, ext)))
        labels.append("%02d %s · %s" % (k + 1, s["board"], s["label"]))
    missing = [p for p in picks if not p.exists()]
    if missing:
        sys.stderr.write("缺帧：%s\n" % missing[:3])
        return 2

    png = out / ("gallery-%s.png" % tag)
    dims = montage(picks, labels, png, cols=3, cell_w=560 if a.ar == "9:16" else 620)
    print(json.dumps({"gallery": str(png), "size": dims, "ar": a.ar}, ensure_ascii=False))

    if not a.frames:
        for p in frames_dir.glob("*.%s" % ext):
            p.unlink()
    return 0


if __name__ == "__main__":
    sys.exit(main())
