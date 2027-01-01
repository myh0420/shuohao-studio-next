# -*- coding: utf-8 -*-
"""门的账 → 一张总览时间线（P98）。

一条任务折腾了几轮、每轮停在哪、改了哪几镜、是确认出片还是断了，
看这一张就够，不用把每一轮的账都翻一遍。

只读 `gate.json` 与 `gate.prev*.json`，不碰帧、不联网。
"""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

BG = (13, 17, 23)
FG = (230, 237, 243)
DIM = (139, 148, 158)
GOLD = (201, 162, 39)
GREEN = (95, 211, 154)
RED = (226, 104, 106)
BLUE = (106, 168, 224)
LINE = (48, 54, 61)

FONT = r"C:\Windows\Fonts\msyh.ttc"
FONT_B = r"C:\Windows\Fonts\msyhbd.ttc"


def _f(sz, bold=False):
    try:
        return ImageFont.truetype(FONT_B if bold else FONT, sz)
    except Exception:
        return ImageFont.load_default()


def _exit_label(r):
    ex = str(r.get("exit") or "")
    if ex == "confirm":
        return "确认出片", GREEN
    if ex in ("timeout", "cancel"):
        return "等超时" if ex == "timeout" else "被取消", RED
    if not r.get("opened_at"):
        return "没开门", DIM
    return "门开着，等门的线程没了", RED


def build(rounds, out_png, title="门的账 · 每一轮"):
    """画一张总览图。rounds 由 codev.gate_rounds() 给。返回图片路径。"""
    rounds = list(rounds or [])
    n = max(1, len(rounds))
    rowH = 64
    W = 1200
    H = 150 + n * rowH + 60
    im = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(im)
    d.rectangle([0, 0, W - 1, H - 1], outline=LINE)
    d.text((36, 26), title, font=_f(26, True), fill=FG)
    d.text((36, 64), "每一轮：开门 → 改哪几镜 → 出口。红的是「门开着、等门的线程没了」。",
           font=_f(16), fill=DIM)

    top = 116
    if not rounds:
        d.text((36, top + 20), "还没有门的账（这条任务没开到门，或已经清过）。",
               font=_f(18), fill=DIM)
        Path(out_png).parent.mkdir(parents=True, exist_ok=True)
        im.save(str(out_png))
        return str(out_png)

    d.text((36, top), "轮次", font=_f(15, True), fill=DIM)
    d.text((130, top), "开门", font=_f(15, True), fill=DIM)
    d.text((300, top), "改表", font=_f(15, True), fill=DIM)
    d.text((430, top), "等了多少", font=_f(15, True), fill=DIM)
    d.text((590, top), "出口", font=_f(15, True), fill=DIM)
    d.line([36, top + 26, W - 36, top + 26], fill=LINE, width=1)

    for i, r in enumerate(rounds):
        y = top + 38 + i * rowH
        lab, color = _exit_label(r)
        d.text((36, y + 6), "第 %d 轮" % (r.get("round") or i + 1), font=_f(18, True),
               fill=GOLD if i == len(rounds) - 1 else FG)
        d.text((130, y + 6), (r.get("opened_at") or "—")[-8:], font=_f(16), fill=DIM)
        shots = [s for s in (r.get("patch_shots") or []) if s]
        d.text((300, y + 6), ("第 " + "、".join(str(s) for s in shots) + " 镜")
               if shots else "没改", font=_f(16), fill=FG if shots else DIM)
        waited = r.get("waited")
        d.text((430, y + 6), ("%.1f 秒" % float(waited)) if waited not in (None, "") else "—",
               font=_f(16), fill=FG)
        d.rounded_rectangle([590, y + 4, 590 + 250, y + 30], radius=6, fill=color)
        d.text((600, y + 9), lab, font=_f(15, True), fill=BG)
        if r.get("patches"):
            d.text((860, y + 6), "改 %d 处" % int(r["patches"]), font=_f(15), fill=BLUE)
    Path(out_png).parent.mkdir(parents=True, exist_ok=True)
    im.save(str(out_png))
    return str(out_png)


def build_for(out_dir):
    """从产出目录读账并画图，返回路径或 None。给详情接口按需调用。"""
    from lanes import codev

    out = Path(out_dir)
    rounds = codev.gate_rounds(out)
    if not rounds:
        return None
    p = out / "gate_timeline.png"
    return build(rounds, p)
