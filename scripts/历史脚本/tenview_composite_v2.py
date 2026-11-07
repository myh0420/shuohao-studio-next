#!/usr/bin/env python3
"""
十视图精确拼接脚本 v2
标准布局：
- 总尺寸：1248 x 704 (16:9)
- 上部人物区：85% 高度 = 598px
- 底部微距栏：15% 高度 = 106px

左侧特写区：40% 宽度 = 499px
中间三视图区：35% 宽度 = 437px  
右侧表情区：25% 宽度 = 312px

底部微距栏：全宽，分4格
"""

from PIL import Image, ImageDraw
import os
import sys

# 标准尺寸
TOTAL_W = 1248
TOTAL_H = 704
TOP_H = int(704 * 0.85)  # 598
BOTTOM_H = TOTAL_H - TOP_H  # 106

LEFT_W = int(1248 * 0.40)   # 499
MID_W = int(1248 * 0.35)    # 437
RIGHT_W = TOTAL_W - LEFT_W - MID_W  # 312

def load_img(path):
    """加载图片，失败返回None"""
    if not os.path.exists(path):
        return None
    try:
        return Image.open(path).convert('RGB')
    except:
        return None

def resize_fit(img, w, h, center_crop=True):
    """缩放并可选中心裁剪"""
    if img is None:
        return None
    img_w, img_h = img.size
    ratio = max(w / img_w, h / img_h)
    new_w, new_h = int(img_w * ratio), int(img_h * ratio)
    img = img.resize((new_w, new_h), Image.LANCZOS)
    
    if center_crop:
        left = (new_w - w) // 2
        top = (new_h - h) // 2
        img = img.crop((left, top, left + w, top + h))
    
    return img

def create_placeholder(w, h, color, text=""):
    """创建占位图"""
    img = Image.new('RGB', (w, h), color)
    if text:
        draw = ImageDraw.Draw(img)
        draw.text((w//2-50, h//2), text, fill=(150, 150, 150))
    return img

def composite_character(char_name, base_dir, output_dir):
    """组合单个角色的十视图"""
    char_dir = os.path.join(base_dir, char_name, 'default')
    
    # 找最新十视图
    tv_files = sorted([f for f in os.listdir(char_dir) if f.startswith('ten-view.v') and f.endswith('.png')])
    if not tv_files:
        print(f"  无ten-view文件")
        return None
    latest_tv = tv_files[-1]
    tv_path = os.path.join(char_dir, latest_tv)
    
    # 加载参考图
    face_front = load_img(os.path.join(char_dir, 'face-front.v1.png'))
    front_full = load_img(os.path.join(char_dir, 'front-full.v1.png'))
    
    # 加载现有十视图作为素材
    existing_tv = load_img(tv_path)
    
    # 创建画布
    canvas = Image.new('RGB', (TOTAL_W, TOTAL_H), (245, 240, 235))
    
    # ========== 1. 左侧特写区 (40% x 85%) ==========
    spec_w, spec_h = LEFT_W, TOP_H
    if face_front:
        spec_img = resize_fit(face_front, spec_w, spec_h, center_crop=True)
        if spec_img:
            canvas.paste(spec_img, (0, 0))
            print(f"  ✓ 左侧特写: {spec_img.size}")
    
    # ========== 2. 中间三视图区 (35% x 85%) ==========
    tri_x = LEFT_W
    tri_w, tri_h = MID_W, TOP_H
    
    if existing_tv and existing_tv.width > tri_x:
        # 尝试从现有十视图提取三视图区域
        tri_section = existing_tv.crop((tri_x, 0, tri_x + tri_w, tri_h))
        tri_img = tri_section.resize((tri_w, tri_h), Image.LANCZOS)
        canvas.paste(tri_img, (tri_x, 0))
        print(f"  ✓ 中间三视图: 从现有图提取")
    elif front_full:
        # 用front-full填充
        tri_img = resize_fit(front_full, tri_w, tri_h, center_crop=False)
        canvas.paste(tri_img, (tri_x, 0))
        print(f"  ✓ 中间三视图: 使用front-full")
    else:
        placeholder = create_placeholder(tri_w, tri_h, (200, 200, 200), "三视图")
        canvas.paste(placeholder, (tri_x, 0))
        print(f"  ✗ 中间三视图: 占位符")
    
    # ========== 3. 右侧6表情区 (25% x 85%) ==========
    expr_x = LEFT_W + MID_W
    expr_w, expr_h = RIGHT_W, TOP_H
    
    if existing_tv and existing_tv.width > expr_x:
        # 提取右侧区域
        expr_section = existing_tv.crop((expr_x, 0, TOTAL_W, tri_h))
        expr_img = expr_section.resize((expr_w, expr_h), Image.LANCZOS)
        canvas.paste(expr_img, (expr_x, 0))
        print(f"  ✓ 右侧表情: 从现有图提取")
    else:
        placeholder = create_placeholder(expr_w, expr_h, (220, 220, 220), "6表情")
        canvas.paste(placeholder, (expr_x, 0))
        print(f"  ✗ 右侧表情: 占位符")
    
    # ========== 4. 底部微距栏 (全宽 x 15%) ==========
    macro_y = TOP_H
    
    if existing_tv and existing_tv.height > macro_y:
        # 提取底部微距栏
        macro_section = existing_tv.crop((0, macro_y, TOTAL_W, TOTAL_H))
        macro_img = macro_section.resize((TOTAL_W, BOTTOM_H), Image.LANCZOS)
        canvas.paste(macro_img, (0, macro_y))
        print(f"  ✓ 底部微距栏: 从现有图提取")
    else:
        # 创建4格占位
        macro_cell_w = TOTAL_W // 4
        for i in range(4):
            cell = create_placeholder(macro_cell_w, BOTTOM_H, (230, 225, 220), f"材质{i+1}")
            canvas.paste(cell, (i * macro_cell_w, macro_y))
        print(f"  ✗ 底部微距栏: 占位符")
    
    # 保存
    os.makedirs(output_dir, exist_ok=True)
    output_path = os.path.join(output_dir, f'{char_name}_tenview_composite.png')
    canvas.save(output_path, 'PNG')
    print(f"  保存: {output_path}")
    return output_path

def main():
    base_dir = r'E:\mayuh\AI\shuohao-studio-next\output\run-1792845435\cast'
    output_dir = os.path.join(base_dir, 'composite_v2')
    
    characters = ['平安', '如意', '执法长老', '死士首领', '玄衡叟']
    
    print("=== 十视图精确拼接 ===")
    for char in characters:
        print(f"\n{char}:")
        composite_character(char, base_dir, output_dir)
    
    print(f"\n完成！输出目录: {output_dir}")

if __name__ == '__main__':
    main()
