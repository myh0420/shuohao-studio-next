#!/usr/bin/env python3
"""
十视图拼接脚本 - 方案C
将以下部分拼接为完整十视图：
- 左侧：特写区 (40%宽度)
- 中间：三视图 (35%宽度)
- 右侧：6表情 (25%宽度, 2列×3行)
- 底部：微距栏 (15%高度)
"""

from PIL import Image, ImageDraw, ImageFilter
import os
import sys

# 输出尺寸：16:9
WIDTH = 1248
HEIGHT = 704

# 分区尺寸（动态计算）
LEFT_WIDTH = int(WIDTH * 0.40)      # 特写区：40%
MID_WIDTH = int(WIDTH * 0.35)       # 三视图区：35%
RIGHT_WIDTH = WIDTH - LEFT_WIDTH - MID_WIDTH  # 表情区：25%

TOP_HEIGHT = int(HEIGHT * 0.85)     # 人物区：85%
BOTTOM_HEIGHT = HEIGHT - TOP_HEIGHT # 微距栏：15%

def center_crop(img, target_w, target_h):
    """中心裁剪到目标尺寸"""
    w, h = img.size
    ratio = max(target_w / w, target_h / h)
    new_w = int(w * ratio)
    new_h = int(h * ratio)
    img = img.resize((new_w, new_h), Image.LANCZOS)
    
    # 中心裁剪
    left = (new_w - target_w) // 2
    top = (new_h - target_h) // 2
    return img.crop((left, top, left + target_w, top + top + target_h))

def create_placeholder(width, height, color, text=""):
    """创建占位图"""
    img = Image.new('RGB', (width, height), color)
    draw = ImageDraw.Draw(img)
    if text:
        # 简单文字标注
        draw.text((width//2, height//2), text, fill=(255, 255, 255))
    return img

def composite_tenview(base_dir, output_name=None):
    """
    组合十视图
    策略：
    1. 左侧特写：使用 face-front.v1.png（裁剪到合适尺寸）
    2. 中间三视图：使用 front-full.v1.png 或已有的十视图
    3. 右侧6表情：从已有ten-view中提取，或创建占位
    4. 底部微距栏：从已有ten-view中提取，或创建占位
    """
    # 查找最新的十视图文件
    tv_files = sorted([f for f in os.listdir(base_dir) if f.startswith('ten-view.v') and f.endswith('.png')])
    if not tv_files:
        print(f"错误：{base_dir} 中没有ten-view文件")
        return None
    
    latest_tv = os.path.join(base_dir, tv_files[-1])
    print(f"使用现有十视图: {tv_files[-1]}")
    
    # 加载完整十视图
    full_img = Image.open(latest_tv).convert('RGB')
    
    # 如果已经有完整布局，直接返回
    if full_img.size == (WIDTH, HEIGHT):
        return full_img
    
    # 否则尝试重建布局
    print("尝试从参考图重建布局...")
    
    # 加载参考图
    face_front_path = os.path.join(base_dir, 'face-front.v1.png')
    front_full_path = os.path.join(base_dir, 'front-full.v1.png')
    
    face_img = Image.open(face_front_path).convert('RGB') if os.path.exists(face_front_path) else None
    full_img_ref = Image.open(front_full_path).convert('RGB') if os.path.exists(front_full_path) else None
    
    # 创建画布
    canvas = Image.new('RGB', (WIDTH, HEIGHT), (245, 240, 235))  # 浅米白背景
    
    # 1. 左侧特写区（40%宽度，85%高度）
    if face_img:
        # 裁剪为胸部以上特写
        spec_width = LEFT_WIDTH
        spec_height = TOP_HEIGHT
        # 调整比例：特写应该是头部到胸部
        face_img_resized = face_img.resize((spec_width, int(spec_height * 1.2)), Image.LANCZOS)
        # 裁剪顶部（保留头部）
        spec_img = face_img_resized.crop((0, int(spec_height * 0.15), spec_width, spec_height))
        canvas.paste(spec_img, (0, 0))
        print(f"  左侧特写: {spec_img.size}")
    
    # 2. 中间三视图区（35%宽度，85%高度）
    mid_x = LEFT_WIDTH
    if full_img_ref:
        # 三视图应该是三个全身像并排
        # 这里简化处理：使用front-full作为主体，尝试分割
        tri_width = MID_WIDTH
        tri_height = TOP_HEIGHT
        
        # 如果原图够宽，尝试三分割
        if full_img_ref.width >= tri_width * 2:
            # 尝试从原图提取三视图区域
            cell_w = tri_width // 3
            for i in range(3):
                cell_x = i * cell_w
                cell_img = full_img_ref.crop((cell_x, 0, cell_x + cell_w, tri_height))
                cell_img = cell_img.resize((cell_w, tri_height), Image.LANCZOS)
                canvas.paste(cell_img, (mid_x + i * cell_w, 0))
            print(f"  中间三视图: 已分割")
        else:
            # 单图放大填充
            tri_img = full_img_ref.resize((tri_width, tri_height), Image.LANCZOS)
            canvas.paste(tri_img, (mid_x, 0))
            print(f"  中间三视图: 单图填充")
    else:
        # 占位
        placeholder = create_placeholder(MID_WIDTH, TOP_HEIGHT, (200, 200, 200), "三视图区")
        canvas.paste(placeholder, (mid_x, 0))
        print(f"  中间三视图: 占位符")
    
    # 3. 右侧6表情区（25%宽度，85%高度，2列×3行）
    right_x = LEFT_WIDTH + MID_WIDTH
    expr_cell_w = RIGHT_WIDTH // 2
    expr_cell_h = TOP_HEIGHT // 3
    
    # 尝试从已有ten-view提取表情区域
    if full_img.width > right_x:
        # 提取右侧区域
        right_section = full_img.crop((right_x, 0, WIDTH, TOP_HEIGHT))
        
        # 尝试分割为6格
        try:
            for row in range(3):
                for col in range(2):
                    cell_x = col * expr_cell_w
                    cell_y = row * expr_cell_h
                    cell = right_section.crop((cell_x, cell_y, cell_x + expr_cell_w, cell_y + expr_cell_h))
                    canvas.paste(cell, (right_x + cell_x, row * expr_cell_h))
            print(f"  右侧6表情: 已分割")
        except:
            # 分割失败，整体粘贴
            right_section_resized = right_section.resize((RIGHT_WIDTH, TOP_HEIGHT), Image.LANCZOS)
            canvas.paste(right_section_resized, (right_x, 0))
            print(f"  右侧6表情: 整体粘贴")
    else:
        # 创建占位网格
        for row in range(3):
            for col in range(2):
                cell = create_placeholder(expr_cell_w, expr_cell_h, (220, 220, 220), f"{row*2+col+1}")
                canvas.paste(cell, (right_x + col * expr_cell_w, row * expr_cell_h))
        print(f"  右侧6表情: 占位符网格")
    
    # 4. 底部微距栏（15%高度）
    macro_y = TOP_HEIGHT
    if full_img.height > macro_y:
        # 尝试从原图提取微距区域
        macro_section = full_img.crop((0, macro_y, WIDTH, HEIGHT))
        macro_resized = macro_section.resize((WIDTH, BOTTOM_HEIGHT), Image.LANCZOS)
        canvas.paste(macro_resized, (0, macro_y))
        print(f"  底部微距栏: 已提取")
    else:
        # 创建微距栏占位（分4格）
        macro_cell_w = WIDTH // 4
        for i in range(4):
            cell = create_placeholder(macro_cell_w, BOTTOM_HEIGHT, (230, 225, 220), f"材质{i+1}")
            canvas.paste(cell, (i * macro_cell_w, macro_y))
        print(f"  底部微距栏: 占位符")
    
    return canvas

def main():
    base_dir = r'E:\mayuh\AI\shuohao-studio-next\output\run-1792845435\cast'
    output_dir = os.path.join(base_dir, 'composite')
    os.makedirs(output_dir, exist_ok=True)
    
    characters = ['平安', '如意', '执法长老', '死士首领', '玄衡叟']
    
    for char in characters:
        char_dir = os.path.join(base_dir, char, 'default')
        print(f"\n处理 {char}...")
        
        result = composite_tenview(char_dir)
        if result:
            output_path = os.path.join(output_dir, f'{char}_tenview_composite.png')
            result.save(output_path, 'PNG')
            print(f"  已保存: {output_path} ({result.size})")
    
    print(f"\n完成！所有合成图保存在: {output_dir}")

if __name__ == '__main__':
    main()
