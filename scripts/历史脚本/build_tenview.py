# -*- coding: utf-8 -*-
"""
十视图精确拼贴脚本（v3）
把 parts/ 下的 16 张单格素材，按 UI 精确排版合成一张标准十视图。

布局 (1920x1080)：
  ┌──────────────┬────────────────────────────┬──────────────┐
  │ 左区 25%     │ 中区 45%                    │ 右区 30%     │
  │ 大头照       │ 全身正面 | 侧面 | 背面       │ 3行x2列       │
  │ 480x918      │ 3 x 288x918                 │ 6 x 288x306  │
  ├──────────────┴────────────────────────────┴──────────────┤
  │ 底部微距栏 15%：6 x 320x162                               │
  └───────────────────────────────────────────────────────────┘

用法：
  python scripts/build_tenview.py                    # 全部角色
  python scripts/build_tenview.py --char 执法长老
  python scripts/build_tenview.py --out-suffix v16
"""
import os
import sys
import argparse

from PIL import Image, ImageDraw

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tenview_spec import (  # noqa: E402
    CHARACTERS, CANVAS_W, CANVAS_H, TOP_RATIO, BOT_RATIO,
    LEFT_RATIO, MID_RATIO, RIGHT_RATIO, MID_COLS, RIGHT_GRID, BOTTOM_CELLS,
)

CAST_DIR = r'E:/mayuh/AI/shuohao-studio-next/output/run-1792845435/cast'
BG = (238, 238, 240)
GAP = 4


def cover_fit(img, w, h):
    """等比放大铺满并居中裁剪"""
    if img is None:
        return None
    iw, ih = img.size
    ratio = max(w / iw, h / ih)
    img = img.resize((int(iw * ratio), int(ih * ratio)), Image.LANCZOS)
    nw, nh = img.size
    left, top = (nw - w) // 2, (nh - h) // 2
    return img.crop((left, top, left + w, top + h))


def placeholder(w, h, text):
    img = Image.new('RGB', (w, h), (214, 214, 218))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, w - 1, h - 1], outline=(170, 170, 175))
    d.text((8, max(0, h // 2 - 6)), text[:24], fill=(90, 90, 95))
    return img


def load_part(parts_dir, name, w, h):
    p = os.path.join(parts_dir, name)
    if os.path.exists(p):
        try:
            return cover_fit(Image.open(p).convert('RGB'), w, h)
        except Exception as e:
            print(f'     素材损坏 {name}: {e}')
    return placeholder(w, h, name)


def build(char_name, parts_dir, out_path):
    canvas = Image.new('RGB', (CANVAS_W, CANVAS_H), BG)

    top_h = int(CANVAS_H * TOP_RATIO)
    bot_h = CANVAS_H - top_h
    left_w = int(CANVAS_W * LEFT_RATIO)
    mid_w = int(CANVAS_W * MID_RATIO)
    right_w = CANVAS_W - left_w - mid_w

    # ---- 左区大头照
    canvas.paste(load_part(parts_dir, 'left.png', left_w - GAP, top_h - GAP), (0, 0))

    # ---- 中区三视图
    mid_x = left_w
    cell_w = mid_w // MID_COLS
    for i in range(MID_COLS):
        name = f'mid{i+1}.png'
        cell = load_part(parts_dir, name, cell_w - GAP, top_h - GAP)
        canvas.paste(cell, (mid_x + i * cell_w, 0))

    # ---- 右区表情格 3行x2列
    right_x = left_w + mid_w
    rr, rc = RIGHT_GRID
    cw = right_w // rc
    ch = top_h // rr
    for idx in range(rr * rc):
        r, c = divmod(idx, rc)
        name = f'expr{idx+1}.png'
        cell = load_part(parts_dir, name, cw - GAP, ch - GAP)
        canvas.paste(cell, (right_x + c * cw, r * ch))

    # ---- 底部微距栏
    y = top_h
    bw = CANVAS_W // BOTTOM_CELLS
    for i in range(BOTTOM_CELLS):
        name = f'macro{i+1}.png'
        cell = load_part(parts_dir, name, bw - GAP, bot_h - GAP)
        canvas.paste(cell, (i * bw, y))

    canvas.save(out_path, 'PNG')
    # 同时更新 latest
    latest = os.path.join(os.path.dirname(out_path), 'ten-view.latest.png')
    canvas.save(latest, 'PNG')
    missing = [n for n in ['left.png'] + [f'mid{i}.png' for i in range(1, 4)]
               + [f'expr{i}.png' for i in range(1, 7)]
               + [f'macro{i}.png' for i in range(1, 7)]
               if not os.path.exists(os.path.join(parts_dir, n))]
    return missing


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--char', default=None)
    ap.add_argument('--out-suffix', default='v3build')
    args = ap.parse_args()

    chars = [args.char] if args.char else list(CHARACTERS.keys())
    for char in chars:
        parts_dir = os.path.join(CAST_DIR, char, 'default', 'parts')
        if not os.path.isdir(parts_dir):
            print(f'  {char}: 无 parts/ 目录，跳过')
            continue
        out_dir = os.path.join(CAST_DIR, char, 'default')
        out_path = os.path.join(out_dir, f'ten-view.{args.out_suffix}.png')
        missing = build(char, parts_dir, out_path)
        n = 16 - len(missing)
        print(f'  {char}: 素材 {n}/16 -> {out_path}')
        if missing:
            print(f'      缺: {", ".join(missing)}')


if __name__ == '__main__':
    main()
