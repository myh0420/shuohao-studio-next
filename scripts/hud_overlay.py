# -*- coding: utf-8 -*-
"""P54：把口播片子的底部进度条从画布里搬出来，改成合成时由 ffmpeg 逐帧画。

为什么值得单开一个模块
----------------------
`scenes/core.js::chrome()` 每帧画一条 4px 高的进度条（1920 宽、8.4s 的片子每帧只走
7.6px）。这条线和「跳过截图」天生打架：32×18 的灰度指纹看不见一条 4px 细线，于是
P52 的静帧复用把进度条冻住过 121 帧（4.0s，末端一次性跳，P53 实测）。

P53 用「连续复制上限 0.2s」挡住了它，代价是每 6 帧就要真渲一帧（253 帧里 163 帧复制，
loop 14.0s）。正解是让这条线不由画布生成：画布里只留一秒才跳一次的时间码（按时间硬判，
见 `scene_render_pw.js` 的 `--hud-second`），进度条交给合成阶段。内容层因此可以放开
不限长复用。

为什么不是 drawbox（试过，不通）
--------------------------------
最直觉的写法是 `drawbox=w='iw*t/T'`。实测 **drawbox 的 w/h 只在 configure 时求值一次**，
不逐帧算：320 宽的测试片在 0.5/1/2/3s 处量到的条宽全是 320（期望 40/80/160/240），
换成 `n` 时直接报 `Unknown function in 'n/(4*30)'`（drawbox 的表达式里没有 n）。
对照组写法和带引号写法都一样，所以不是引号的问题。

换成 **overlay 滑入**就通了：做一条和帧等宽的强调色 4px 长条，用 `overlay` 的 `x`
把它从左侧推出来（`x='-w+w*t/T'`，t=0 时整条在画外，t=T 时正好铺满），overlay 的
x/y 是逐帧求值的。同一条测试片实测 40/80/160/240，与理论值一像素不差。

两个 Windows 坑（都跟本模块直接相关）
------------------------------------
1. **滤镜里不许出现带盘符的绝对路径**（历史教训：`ass=` 带 `E:\\...` 被吃掉）。所以这里
   只用 `iw/ih/W/H/w/h` 这类相对尺寸与帧数，不出任何路径。
2. **表达式里的逗号是分隔符**。`min(t/T,1)` 会被拆开，所以不写 min：`-w+w*t/T` 在末帧
   刚好等于 0，本来就到不了"超出去"的情况。

这里全是纯函数：不读文件（`style_of` 只读一份样式表）、不调 ffmpeg，方便单测。
"""

import json
from pathlib import Path

_NOTE = "P54：底部进度条交给合成阶段画（画布不画），内容层因此可以放开不限长复用"

# core.js 里进度条的口径，一处一改、两边对齐：
#   chrome(): fillRect(0, H-4, W, 4) 用 rgba(C.rule, 0.85) 铺底，
#             再 fillRect(0, H-4, W*clamp(t/total,0,1), 4) 用 C.accent 铺进度。
BAR_H = 4          # 高度下限（px）：横屏 1080 就落在这里，和 P54 的成片一致
BAR_H_RATIO = 0.0035  # 条高 / 帧高：1080→4px、1440→5px、1920→7px（竖屏不再是一根发丝）
RULE_ALPHA = 0.85  # 底线透明度：core.js 的 rgba(C.rule, 0.85)

_STYLE_PATH = (Path(__file__).resolve().parent.parent
               / "webapp" / "lanes" / "styles_talk.json")
_STYLES = None


def style_of(name, path=None):
    """按名字取一套样式色（talk 的三套美术规范）。

    取不到文件/名字就退回 `mystery-dossier`：进度条只是两条矩形，宁可颜色差一点，
    也不能因为读配置失败把整条合成卡住（合成阶段失败等于片子没了）。
    """
    global _STYLES
    p = Path(path) if path else _STYLE_PATH
    if _STYLES is None:
        try:
            _STYLES = (json.loads(p.read_text(encoding="utf-8")) or {}).get("styles") or {}
        except Exception:
            _STYLES = {}
    styles = _STYLES
    return styles.get(name) or styles.get("mystery-dossier") or {}


def _hex(color, default):
    """把样式表里的 `#rrggbb` 转成 ffmpeg 认的 `0xrrggbb`。"""
    c = str(color or "").strip()
    if not c:
        c = default
    if c.startswith("#"):
        c = "0x" + c[1:]
    elif c.startswith("0x") or c.startswith("0X"):
        c = "0x" + c[2:]
    else:
        return c                      # 已经是颜色名（red/white 之类）就原样给
    return c[:2] + c[2:].lower() if len(c) > 2 else default


def bar_height(height, ratio=BAR_H_RATIO, lo=BAR_H):
    """进度条高度（px）：按成片高度取比例，横屏 1080 落在下限 4px，竖屏 1920 得 7px。

    P73 实测（不是推断，见 docs/P73 的条宽一节）：把同一条片按平台口径压成
    720 宽 CRF 32 二次编码后，4px 与 7px 的"条色 vs 底色"亮度极差都还在
    （127 / 128，下限 12）——所以原先注释里"4px 会被平台转码抹掉"的说法
    站不住，别拿它当理由。真正测到的差别只有一个：同样二次编码后，逐帧量条宽
    的冻帧占比 4px 是 42.7%、7px 是 38.1%（条越细，编码模糊越容易吃掉
    一帧该有的那一步宽度）。结论：按 0.0035 取比例仍然值得留（横竖屏观感一致、
    冻帧略降、横屏 1080 与 P54 老片完全一致），但收益是"轻微"，不是"救命"。
    """
    try:
        h = int(height or 0)
    except (TypeError, ValueError):
        return int(lo)
    if h <= 0:
        return int(lo)
    return max(int(lo), int(round(h * float(ratio))))


def bar_graph(width, height, total, style, base="fps=30",
              bar_h=None, alpha=RULE_ALPHA, fmt="format=yuv420p"):
    """生成 filter_complex 串（末尾输出标签固定为 `[vout]`）。

    width/height: 成片尺寸（那条滑入的长条要按帧宽造，所以必须知道 w）。
    total: 片子总时长（秒），进度条按 `t/total` 线性推。
    base: 叠加之前的画面口径（`fps=30,ass=…`）。顺序要紧：先铺帧率、再叠字幕、
          最后才是这条进度线——字幕的 margin_v 就是按"底部有 4px 线"给的，两条不重叠。
    """
    st = style or {}
    rule = _hex(st.get("rule"), "0x2a303a")
    accent = _hex(st.get("accent"), "0xc9a227")
    try:
        dur = float(total)
    except (TypeError, ValueError):
        dur = 0.0
    if dur <= 0:
        raise ValueError("进度条需要正的 total，收到 %r" % (total,))
    w = int(width or 0)
    if w <= 0:
        raise ValueError("进度条需要正的帧宽，收到 %r" % (width,))
    h = int(bar_h or bar_height(height))
    return ";".join([
        # 滑入用的长条：与帧等宽，只有 h 高，30fps（跟成片同帧率），活到 total
        "color=c=%s:s=%dx%d:r=30:d=%.3f[hudbar]" % (accent, w, h, dur),
        # 底线：整条铺满的 rule 色（静态，一次就够）
        "[0:v]%s,drawbox=x=0:y=ih-%d:w=iw:h=%d:color=%s@%s:t=fill[hudbg]"
        % (base, h, h, rule, alpha),
        # 进度：把长条按 t 从左边推出来。t=0 全在画外，t=total 正好铺满
        "[hudbg][hudbar]overlay=x='-w+w*t/%.3f':y=H-%d:eof_action=pass,"
        "%s[vout]" % (dur, h, fmt),
    ])


def bar_width_at(t, width, total):
    """理论条宽（px）。给单测和取证脚本对账用：`core.js` 里是 W*clamp(t/total,0,1)。"""
    try:
        dur = float(total)
        w = float(width)
        k = max(0.0, min(1.0, float(t) / dur))
    except (TypeError, ValueError, ZeroDivisionError):
        return 0
    if dur <= 0 or w <= 0:
        return 0
    return int(round(w * k))


def note(total, height=None, bar_h=None):
    """给文档/脚注用的一句话说明（height 给了就按帧高算条高，否则按下限 4px 写）。"""
    try:
        px = int(bar_h or (bar_height(height) if height else BAR_H))
    except (TypeError, ValueError):
        px = int(BAR_H)
    return "%s（%dpx 底线 + 滑入式进度条，按 t/%.3fs 线性推宽）" % (
        _NOTE, px, float(total))
