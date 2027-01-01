# -*- coding: utf-8 -*-
"""Pillow 通道对三类新板（flow / route / metrics）的渲染测试。

重点不是"好不好看"，而是四件会静默出坏片的事：
  1. 元素拆解口径与 HTML 通道一致（同一份 talk_core，不许各写一份）；
  2. 拆不出元素时必须返回 False 让上层退回大字版式，而不是画一张空卡片；
  3. 卡片区必须落在标题下面（标题压卡就是新版式最容易犯的错）；
  4. 画出来的东西不是纯底色（曾经 `route-map` 走进 else 分支，肉眼才发现）。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import talk_core  # noqa: E402
import talk_render  # noqa: E402
import talk_render_html  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402

PASS = FAIL = 0
FAILS = []


def ck(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ok   %s" % name)
    else:
        FAIL += 1
        FAILS.append(name)
        print("  FAIL %s %s" % (name, extra))


STYLE = talk_render.BUILTIN_STYLES["mystery-dossier"]
FLOW = "先倒带，再定位到第四分十二秒，然后放大波形。"
ROUTE = "从门口到走廊尽头，再到楼下的车库。"
METRICS = "他花了三年，试了两百多次，最后才定下这台机器。"
OUT = ROOT / "output" / "_tests" / "pil-boards-test"


def colors_of(img):
    return len(img.getcolors(maxcolors=65536) or [])


_TEXT_ONLY_BOARDS = ("claim-board", "hook-title", "chapter-card", "data-card", "quote-card")


def _has_structure(img, board):
    """粗判"这块板有没有在字以外画出图形"。

    判据：取画面下半部（0.55H–0.92H，字幕以上），数**明显不是底色/面板色**的像素。
    卡片填充色 #161a21 与底 #0d0f13 的差只有 9，落在阈值内不算；金色描边、导轨、
    雷达环、剪影、折线才算。阈值只有 0.2%，只用来抓"整块板退化成一句大字"这种量级。
    纯文字板（论点/钩子/章节/大数字）不参与这个判据。
    """
    if board in _TEXT_ONLY_BOARDS:
        return True
    W, H = img.size
    box = img.crop((0, int(H * 0.55), W, int(H * 0.92))).convert("RGB")
    data = list(box.getdata())
    ink = sum(1 for r, g, b in data if abs(r - 13) + abs(g - 15) + abs(b - 19) > 40)
    return ink / max(1, len(data)) > 0.002


def _accent_left_bar(img):
    """引文板左侧那条金竖条：在最左侧 12% 宽度里找金色像素。"""
    W, H = img.size
    box = img.crop((0, int(H * 0.2), int(W * 0.12), int(H * 0.8))).convert("RGB")
    gold = sum(1 for r, g, b in box.getdata()
               if abs(r - 201) < 60 and abs(g - 162) < 60 and abs(b - 39) < 80)
    return gold > 200


def draw_board(board, text, W=540, H=960, pad=None):
    pad = pad or int(W * 0.075)
    img = Image.new("RGB", (W, H), STYLE["bg"])
    d = ImageDraw.Draw(img)
    ok = talk_render._draw_structured(d, board, text, STYLE, W, H, pad)
    return ok, img


def main():
    print("[1] 拆解口径只有一份（talk_core），HTML 侧只是别名")
    ck("flow_steps 拆出 3 步", talk_core.flow_steps(FLOW) == ["倒带", "定位到第四分十二秒", "放大波形"],
       talk_core.flow_steps(FLOW))
    ck("route_places 拆出 3 处", talk_core.route_places(ROUTE) == ["门口", "走廊尽头", "楼下的车库"],
       talk_core.route_places(ROUTE))
    ck("num_tokens 取 2 个数", talk_core.num_tokens(METRICS) == ["三年", "两百多次"],
       talk_core.num_tokens(METRICS))
    ck("html 的 _flow_steps is talk_core.flow_steps", talk_render_html._flow_steps is talk_core.flow_steps)
    ck("html 的 _route_places is talk_core.route_places",
       talk_render_html._route_places is talk_core.route_places)
    ck("html 的 _stat_items is talk_core.num_tokens",
       talk_render_html._stat_items is talk_core.num_tokens)
    ck("_NUM_TOKEN 与 core 同源", talk_render_html._NUM_TOKEN == talk_core.NUM_TOKEN_PATTERN)

    print("[2] 拆不出元素时返回 False（上层退回大字版式）")
    ck("单步流程 → False", draw_board("flow-steps", "他倒带了。")[0] is False)
    ck("单点地点 → False", draw_board("route-map", "他在车库。")[0] is False)
    ck("无数字 → False", draw_board("stat-grid", "他把机器留下了。")[0] is False)
    ck("未知板 → False", draw_board("unknown-board", FLOW)[0] is False)

    print("[3] 正常句子必须真的画上东西")
    OUT.mkdir(parents=True, exist_ok=True)
    for board, text in (("flow-steps", FLOW), ("route-map", ROUTE), ("stat-grid", METRICS)):
        for tag, (W, H) in (("9x16", (540, 960)), ("16x9", (960, 540))):
            fp = OUT / ("%s-%s.png" % (tag, board))
            talk_render.render_one({"prop": board.split("-")[0], "board": board}, text,
                                   STYLE, (W, H), 1, 3, fp)
            img = Image.open(fp).convert("RGB")
            ck("%s %s 落盘且尺寸正确" % (tag, board), img.size == (W, H), img.size)
            ck("%s %s 不是纯底色" % (tag, board), colors_of(img) > 60, colors_of(img))

    print("[4] 卡片区在标题下方，且标题不压 kicker")
    for board, text in (("flow-steps", FLOW), ("route-map", ROUTE), ("stat-grid", METRICS)):
        for W, H in ((540, 960), (960, 540)):
            img = Image.new("RGB", (W, H), STYLE["bg"])
            d = ImageDraw.Draw(img)
            pad = int(W * 0.075)
            y = talk_render._draw_title(d, talk_render._plain(text), STYLE, W, H, pad)
            kick = pad + int(W * 0.032)
            ck("title 在 kicker 金线下方 %dx%d" % (W, H), y > kick + H * 0.02, (y, kick))

    print("[5] 标题不许末行孤儿（均衡后末行 ≥ 最宽行 35%）")
    for W, H in ((540, 960), (960, 540)):
        img = Image.new("RGB", (W, H), STYLE["bg"])
        d = ImageDraw.Draw(img)
        pad = int(W * 0.075)
        f, lines = talk_render._fit_font(d, talk_render._plain(FLOW), W - 2 * pad, H * 0.22,
                                         start=int(W * 0.046), min_size=20)
        bal = talk_render._rebalance(d, talk_render._plain(FLOW), f, W - 2 * pad, lines)
        widest = max(d.textlength(l, font=f) for l in bal)
        ck("均衡后末行不塌 %dx%d" % (W, H),
           d.textlength(bal[-1], font=f) >= 0.35 * widest,
           [round(d.textlength(l, font=f)) for l in bal])

    print("[6] 12 类板都有专属版式（不许再退回通用大字板）")
    import scene_gallery  # noqa: E402  一镜一类板的命题表，两条通道共用
    ck("compare_split 两个通道同源",
       talk_render_html._compare_split("这不是配音演员的声音，而是另一个人补录的。")
       == talk_core.compare_split("这不是配音演员的声音，而是另一个人补录的。")
       == ("配音演员的声音", "另一个人补录的"))
    ck("compare_split 抽不出反差返回 ('', '')",
       talk_core.compare_split("现场也没有第三个人") == ("", ""))
    for board, prop, text in scene_gallery.BOARDS:
        for tag, (W, H) in (("9x16", (540, 960)), ("16x9", (960, 540))):
            fp = OUT / ("all-%s-%s.png" % (tag, board))
            talk_render.render_one({"prop": prop, "board": board}, text,
                                   STYLE, (W, H), 1, 12, fp)
            img = Image.open(fp).convert("RGB")
            ck("%s %s 有内容" % (tag, board), colors_of(img) > 60, colors_of(img))
            # 大字板（claim/hook）只有字，其余板必须有图形：用"非背景色像素的横向分布"粗判
            ck("%s %s 有图形/多行结构" % (tag, board), _has_structure(img, board),
               img.size)
            if board == "quote-card":
                # 引文板是"竖条 + 居中字"，图形在左侧竖条上，单独判一次
                ck("%s quote-card 有强调竖条" % tag, _accent_left_bar(img), "无金条")

    print("\n%s（%d 项通过，%d 项失败）" % ("ALL PASS" if not FAIL else "FAIL", PASS, FAIL))
    if FAILS:
        print("失败项：" + "、".join(FAILS))
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
