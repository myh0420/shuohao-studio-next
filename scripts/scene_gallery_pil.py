#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Pillow 通道的多板一览（与 scene_gallery.py 的 HTML 版一一对应）。

为什么还要一张：两条通道的版式是分别实现的，只能靠同一份"一镜一类板"的命题
逐格对比，才知道 pil 有没有偷偷退化成大字板。文案与 HTML 版共用 `BOARDS`，
不另写一套——两套文案就没法并排看了。

用法：
  python scripts/scene_gallery_pil.py --ar 9:16
  python scripts/scene_gallery_pil.py --ar 16:9 --keep   # 保留单板 PNG
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
ROOT = SCRIPTS_DIR.parent
sys.path.insert(0, str(SCRIPTS_DIR))

import talk_render as tr          # noqa: E402
from scene_gallery import BOARDS, montage   # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--ar", default="9:16", choices=("16:9", "9:16"))
    ap.add_argument("--out", default=str(ROOT / "output" / "_tests" / "gallery-pil"))
    ap.add_argument("--keep", action="store_true", help="保留单板 PNG（默认只留联系表）")
    a = ap.parse_args(argv)

    size = tr.SIZE[a.ar]
    style = tr.BUILTIN_STYLES["mystery-dossier"]
    tag = a.ar.replace(":", "x")
    out = Path(a.out) / tag
    out.mkdir(parents=True, exist_ok=True)

    picks, labels = [], []
    for k, (board, prop, text) in enumerate(BOARDS):
        fp = out / ("%02d-%s.png" % (k + 1, board))
        tr.render_one({"prop": prop, "board": board}, text, style, size, k + 1, len(BOARDS), fp)
        picks.append(fp)
        labels.append("%02d %s · %s" % (k + 1, board, prop))

    png = Path(a.out) / ("gallery-pil-%s.png" % tag)
    dims = montage(picks, labels, png, cols=3, cell_w=560 if a.ar == "9:16" else 620)
    print(json.dumps({"gallery": str(png), "size": dims, "ar": a.ar}, ensure_ascii=False))

    if not a.keep:
        for p in picks:
            p.unlink()
    return 0


if __name__ == "__main__":
    sys.exit(main())
