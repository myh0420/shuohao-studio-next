#!/usr/bin/env python3
"""十视图身份圣经卡拼图器（代码拼接版）。

背景：让图像模型一次画对 10+ 区域的合成图不可控——实测出现过右区六格缺格、
底带侵入人形（无头半截身）、中区与底带重叠、中间人物退化成第二张正面等问题。
改为「代码拼接」：每个区域都是一张独立生成的简单单图（姿态由各视图自己的
提示词保证），由本脚本按确定性格局合成。

输入 spec（JSON）：
  {
    "canvas": [1248, 768],
    "bg": [255, 255, 255],                   # 画布背景色（RGB）
    "divider": [14, 594],                    # 可选：分隔线 (x1, y)
    "cells": [
      {"view": "face-front", "file": "默认/face-front.v1.png", "box": [14,14,400,570], "mode": "cover"},
      {"view": "front-full", "file": "...", "box": [424,14,190,570], "mode": "contain-bottom"},
      ...
    ],
    "out": "out.png"
  }

mode:
  cover          等比缩放铺满格子，居中裁切溢出部分（适合大头照/特写）
  contain-bottom 按高度缩放填满格子，底部对齐（适合全身图：保住头顶脚底）
  contain        按高度缩放填满格子，居中（适合微距特写）

用法：python3 compose_ten_view.py spec.json
"""
import json
import sys

from PIL import Image, ImageDraw, ImageChops, ImageStat


def normalize_background(img, target_bg):
    """将图片的背景统一为目标颜色，处理边缘白边问题。"""
    # 转为RGBA
    if img.mode != 'RGBA':
        img = img.convert('RGBA')
    
    # 检测图片的实际背景色（取四角像素的平均值）
    w, h = img.size
    corners = [
        img.getpixel((0, 0)),
        img.getpixel((w-1, 0)),
        img.getpixel((0, h-1)),
        img.getpixel((w-1, h-1)),
    ]
    avg_bg = tuple(int(sum(c[i] for c in corners) / len(corners)) for i in range(3))
    
    # 如果四角颜色与目标背景差异大，统一背景
    bg_diff = sum(abs(avg_bg[i] - target_bg[i]) for i in range(3))
    if bg_diff > 30:  # 差异阈值
        # 创建目标背景
        bg_img = Image.new('RGBA', img.size, (*target_bg, 255))
        # 获取alpha通道
        r, g, b, a = img.split()
        # 创建遮罩：非背景区域（alpha > 50且颜色与背景差异大）
        mask = ImageChops.darker(a, ImageChops.constant(a, 200))
        # 将原图粘贴到目标背景上
        bg_img.paste(img, (0, 0), mask)
        return bg_img
    
    return img


def main(spec_path):
    spec = json.load(open(spec_path, encoding='utf-8'))
    cw, ch = spec['canvas']
    bg = tuple(spec.get('bg', [255, 255, 255]))
    
    # 创建画布（RGBA模式以便正确处理透明度）
    canvas = Image.new('RGBA', (cw, ch), (*bg, 255))
    draw = ImageDraw.Draw(canvas.convert('RGB'))

    placed, missed = [], []
    for cell in spec['cells']:
        x, y, w, h = (int(round(v)) for v in cell['box'])
        try:
            # 加载并标准化背景
            img = Image.open(cell['file']).convert('RGBA')
            img = normalize_background(img, bg)
            
            # 根据模式缩放
            mode = cell.get('mode', 'cover')
            iw, ih = img.size
            
            if mode == 'cover':
                # 铺满格子，居中裁切
                scale = max(w / iw, h / ih)
            else:
                # contain-bottom/contain：保持原图比例，按格子宽度缩放
                # 全身图（front-full/side-full/back-full）是2:3比例，
                # 格子是190x570≈1:3，按宽度缩才能保证人物满高
                scale = w / iw
            
            nw, nh = max(1, round(iw * scale)), max(1, round(ih * scale))
            img_resized = img.resize((nw, nh), Image.LANCZOS)
            
            # 计算粘贴位置
            if mode == 'cover':
                # 居中裁切
                crop_x = (nw - w) // 2
                crop_y = (nh - h) // 2
                img_cropped = img_resized.crop((crop_x, crop_y, crop_x + w, crop_y + h))
                canvas.paste(img_cropped, (x, y))
            else:
                # 底部对齐或居中
                paste_x = x + (w - nw) // 2
                paste_y = y + (h - nh) if mode == 'contain-bottom' else y + (h - nh) // 2
                canvas.paste(img_resized, (paste_x, paste_y), img_resized)
            
            placed.append(cell['view'])
        except Exception as e:
            missed.append(f"{cell['view']}（{e}）")

    # 画分隔线
    div = spec.get('divider')
    if div:
        dx, dy = div
        line_color = tuple(spec.get('divider_color', [180, 180, 180]))
        draw.line([(dx, dy), (cw - dx, dy)], fill=line_color, width=2)

    # 转换为RGB保存
    result = canvas.convert('RGB')
    result.save(spec['out'], 'PNG')
    print(json.dumps({'ok': True, 'placed': placed, 'missed': missed, 'out': spec['out']}, ensure_ascii=False))


if __name__ == '__main__':
    main(sys.argv[1])
