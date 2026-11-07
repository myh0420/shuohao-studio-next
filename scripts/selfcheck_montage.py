# -*- coding: utf-8 -*-
"""生成十视图统一自查拼贴图：
  1) overview.png  —— 五张最终十视图并排（缩略）
  2) expr_grid.png —— 6表情×5角色 网格（表情为行，角色为列），便于统一自查
"""
import os
import sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    from runtime_deps import find_font as _find_font
except ImportError:  # pragma: no cover
    _find_font = None

# 路径改成相对项目根，换机器 / 进容器都能跑（可用 RUN_ID 指定别的 run）
_ROOT = Path(__file__).resolve().parent.parent
_RUN = os.environ.get("RUN_ID") or "run-1792845435"
CAST = str(_ROOT / "output" / _RUN / "cast")
OUT = str(_ROOT / "output" / _RUN / "tenview_selfcheck")
os.makedirs(OUT, exist_ok=True)

# 顺序：平安、如意、玄衡叟、执法长老、死士首领
CHARS = ['平安', '如意', '玄衡叟', '执法长老', '死士首领']
EXPR_ROWS = ['平静', '微笑', '严肃', '愤怒', '悲伤', '思索']

FONT_PATH = (_find_font() if _find_font else None) or ""


def load_font(size):
    if FONT_PATH:
        try:
            return ImageFont.truetype(FONT_PATH, size)
        except Exception:
            pass
    return ImageFont.load_default()

font_big = load_font(28)
font_mid = load_font(22)
font_small = load_font(18)

# ----------------------------------------------------------------- 1) Overview
W, H = 560, 315
gap = 10
ow = gap + len(CHARS) * (W + gap)
oh = gap + 40 + H + gap
ov = Image.new('RGB', (ow, oh), (245, 245, 247))
d = ImageDraw.Draw(ov)
d.text((gap, 8), '五张最终十视图 · 并排总览（左|中·正侧背|右·六表情|底·微距）',
       font=font_big, fill=(30, 30, 35))
for i, c in enumerate(CHARS):
    p = os.path.join(CAST, c, 'default', 'ten-view.latest.png')
    im = Image.open(p).convert('RGB').resize((W, H), Image.LANCZOS)
    x = gap + i * (W + gap)
    ov.paste(im, (x, 40 + gap))
    d.text((x + 6, 40 + gap + 6), c, font=font_mid, fill=(255, 255, 255))
ov.save(os.path.join(OUT, 'overview.png'), 'PNG')
print('overview.png', ov.size)

# ----------------------------------------------------------------- 2) Expr grid
cw, ch = 250, 268
llw, tlh = 96, 44          # 左侧表情标签宽 / 顶部角色标签高
g = 6
gw = llw + len(CHARS) * (cw + g) + g
gh = tlh + len(EXPR_ROWS) * (ch + g) + g
grid = Image.new('RGB', (gw, gh), (245, 245, 247))
d = ImageDraw.Draw(grid)

# 顶部角色标签
for j, c in enumerate(CHARS):
    x = llw + g + j * (cw + g)
    d.text((x + cw // 2 - 30, tlh // 2 - 12), c, font=font_big, fill=(20, 20, 25))

# 行：表情
for r, expr in enumerate(EXPR_ROWS):
    y = tlh + g + r * (ch + g)
    d.text((8, y + ch // 2 - 14), expr, font=font_mid, fill=(20, 20, 25))
    for j, c in enumerate(CHARS):
        x = llw + g + j * (cw + g)
        p = os.path.join(CAST, c, 'default', 'parts', f'expr{r+1}.png')
        if os.path.exists(p):
            im = Image.open(p).convert('RGB').resize((cw, ch), Image.LANCZOS)
            grid.paste(im, (x, y))
        else:
            d.rectangle([x, y, x + cw, y + ch], outline=(180, 180, 185))

grid.save(os.path.join(OUT, 'expr_grid.png'), 'PNG')
print('expr_grid.png', grid.size)
