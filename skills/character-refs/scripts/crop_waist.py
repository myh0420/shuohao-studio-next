#!/usr/bin/env python3
"""裁剪正面全身照的指定身体区域，生成 detail 视图的参考图。

用法：python3 crop_waist.py <input.png> <part> [<output.png>]
  part: waist | hands | neck | hair
  裁剪后保存为正方形 1:1 PNG（detail 视图 ratio）

逻辑：
  - 先估测人物轮廓（非白背景像素），取包围盒
  - waist：取包围盒的 [0.45, 0.65] 纵向区间（腰部）
  - hands：取包围盒的 [0.70, 0.90] 纵向区间（手部）
  - neck：取包围盒的 [0.18, 0.32] 纵向区间（颈部+领口）
  - hair：取包围盒的 [0.02, 0.18] 纵向区间（头部发饰）
  - 中心水平对齐，扩展到正方形
  - waist/hands 输出白底；hair/neck 输出原背景（保留发型/项链的视觉上下文）
"""
import json
import sys

from PIL import Image, ImageDraw


def load(path):
    return Image.open(path).convert('RGB')


def fit(img, w, h, mode):
    """把 img 放进 w×h 的格子。返回 (放置后的图, 粘贴坐标 x, y)。"""
    iw, ih = img.size
    scale = max(w / iw, h / ih) if mode == 'cover' else min(w / iw, h / ih)
    nw, nh = max(1, round(iw * scale)), max(1, round(ih * scale))
    resized = img.resize((nw, nh), Image.LANCZOS)
    if mode == 'cover':
        # 居中裁切
        x = (nw - w) // 2
        y = (nh - h) // 2
        return resized.crop((x, y, x + w, y + h)), 0, 0
    # contain / contain-bottom：纳入后贴格子底部或居中
    x = (w - nw) // 2
    y = h - nh if mode == 'contain-bottom' else (h - nh) // 2
    return resized, x, y


def crop_for_part(img: Image.Image, part: str) -> Image.Image:
    img = img.convert('RGBA')
    # 转灰度 + 阈值，分离前景（人物）和背景（白色/近白）
    gray = img.convert('L')
    # 近白阈值 240（人物皮肤/衣服明显低于此）
    mask = gray.point(lambda p: 255 if p < 240 else 0)
    bbox = mask.getbbox()
    if not bbox:
        # 没检测到前景，原图返回
        return img.crop((0, 0, img.width, img.height))
    x0, y0, x1, y1 = bbox
    w, h = x1 - x0, y1 - y0
    # 不同 body part 的纵向裁剪区间（基于 front-full 832x1248 实测比例推断）
    # 人物居中站立，头顶到脚底约占画布 80%（上下各有边距），以包围盒底部为脚底（y=1.0），头顶为 y=0
    # 各部分相对位置（基于典型古风角色全身照估算）：
    PART_Y_RANGE = {
        'waist':   (0.45, 0.60),   # 腰部：体长的 45%-60%
        'hands':   (0.65, 0.80),   # 手部：体长的 65%-80%
        'neck':    (0.18, 0.32),   # 颈部：体长的 18%-32%（含领口+项链）
        'hair':    (0.02, 0.18),   # 头部发饰：体长的 2%-18%（头顶发髻到发梢）
    }
    if part not in PART_Y_RANGE:
        raise ValueError(f"未知 part: {part}（可用: {list(PART_Y_RANGE.keys())}）")
    y0p, y1p = PART_Y_RANGE[part]
    top = int(y0 + h * y0p)
    bot = int(y0 + h * y1p)
    top = max(y0, top)
    bot = min(y1, bot)
    center_x = (x0 + x1) // 2
    half = max((bot - top) // 2, 1)
    lx = max(0, center_x - half)
    rx = min(img.width, center_x + half)
    out = img.crop((lx, top, rx, bot))
    # 拉伸/填充到正方形 1:1
    sz = max(out.width, out.height)
    out = out.resize((sz, sz), Image.LANCZOS)
    return out


def main():
    if len(sys.argv) < 3:
        print(json.dumps({'ok': False, 'error': 'usage: crop_waist.py <input.png> <part> [<output.png>]'}))
        sys.exit(1)
    inp = sys.argv[1]
    part = sys.argv[2]
    out = sys.argv[3] if len(sys.argv) > 3 else None
    try:
        img = Image.open(inp).convert('RGBA')
        cropped = crop_for_part(img, part)
        if out:
            # hair/neck 保留原背景（发型/项链需要上下文）；waist/hands 白底
            if part in ('hair', 'neck'):
                base = Image.new('RGBA', cropped.size, (255, 255, 255, 0))
                base.paste(cropped, (0, 0), cropped if cropped.mode == 'RGBA' else None)
                cropped = base
            else:
                base = Image.new('RGB', cropped.size, (255, 255, 255))
                base.paste(cropped, mask=cropped.split()[3] if cropped.mode == 'RGBA' else None)
                cropped = base.convert('RGB')
            cropped.save(out, 'PNG')
        print(json.dumps({'ok': True, 'size': cropped.size, 'part': part}))
    except Exception as e:
        print(json.dumps({'ok': False, 'error': str(e)}))
        sys.exit(1)


if __name__ == '__main__':
    main()
