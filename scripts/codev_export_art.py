#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""codev_export_art：导分轨时那张「按秒的时间条图」（P124）。

为什么要有这张图
----------------
`timeline.csv` / `timeline.json` 是给"照着摆"的人逐行看的。但换配乐、找卡点空档
时，人真正需要的是"第 7 秒到第 9 秒之间一件事都没有"这种一眼可见的形状。清单里
这件事要靠心算，图上就是一块空白。

图上画什么（三行，和导出的三条轨一一对齐）
------------------------------------------
  1. 旁白：每一句占它真念的那段时间，句子的头两个字写在块里；
  2. 音效：C6 落下的进场 / 落定 / 收尾三个动作，按账（`audio/sfx.json` 的 events）
     画成点，颜色分种类；
  3. 卡点：配乐每次重拍的位置。P125 起 `audio/music.json` 带 `hit_at`（每镜起点的秒数），
     图上画真竖线 + 点；老账只有 `hits`（个数）时退回"覆盖全程的底条 + 个数"，不编造时刻。

读不到的东西一律画空行，不猜。图是给人看形状的，不是判据。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

BG = (13, 17, 23)
FG = (230, 237, 243)
DIM = (150, 160, 172)
GOLD = (201, 162, 39)
OKC = (95, 211, 154)
BAD = (226, 104, 106)
BLUE = (106, 168, 224)
VIO = (169, 139, 220)
LINE = (48, 54, 61)
CARD = (20, 25, 33)

TYPE_COLOR = {"title": GOLD, "kpi": BLUE, "bars": VIO,
              "line": OKC, "steps": DIM, "quote": BAD}
SFX_COLOR = {"in": GOLD, "tick": BLUE, "out": VIO}
SFX_CN = {"in": "进场", "tick": "落定", "out": "收尾"}


def _font(sz, bold=False):
    from PIL import ImageFont
    cands = []
    env = os.environ.get("SHUOHAO_FONT") or ""
    if env:
        cands.append(env)
    win = os.environ.get("WINDIR") or "C:/Windows"
    cands.append(os.path.join(win, "Fonts", "msyhbd.ttc" if bold else "msyh.ttc"))
    cands.append(os.path.join(win, "Fonts", "msyh.ttc"))
    for p in cands:
        try:
            return ImageFont.truetype(p, sz)
        except Exception:                          # noqa: BLE001
            continue
    return ImageFont.load_default()


def _read_json(p):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:                              # noqa: BLE001
        return {}


def timeline_png(dst, edit, rows, audio_dir, width=1240):
    """画一张时间条图，返回 {ok, png, bytes, w, h, marks}。"""
    from PIL import Image, ImageDraw

    edit = edit or {}
    rows = list(rows or [])
    total = 0.0
    try:
        total = float(edit.get("total_sec") or 0)
    except (TypeError, ValueError):
        total = 0.0
    if total <= 0:
        for r in rows:
            try:
                total = max(total, float(r.get("t1") or 0))
            except (TypeError, ValueError):
                pass
    if total <= 0:
        total = 1.0

    ad = Path(audio_dir)
    sfx = _read_json(ad / "sfx.json")
    mus = _read_json(ad / "music.json")
    voc = _read_json(ad / "voice.json")

    W = int(width)
    H = 392
    X0, X1 = 96, W - 36
    span = float(X1 - X0)
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    f_t = _font(19, True)
    f_s = _font(13)
    f_xs = _font(12)

    def x_of(t):
        return X0 + span * max(0.0, min(1.0, float(t) / total))

    title = str(edit.get("title") or "")
    d.text((28, 20), "这条片子的时间条", font=f_t, fill=FG)
    d.text((28, 46), ("%s · %.2f 秒 · %d 镜 · %d×%d"
                      % (title[:26] or "（无标题）", total, len(rows),
                         int(edit.get("w") or 0), int(edit.get("h") or 0))),
           font=f_s, fill=DIM)

    # ── 镜带 ──
    y0, hh = 82, 46
    for n, r in enumerate(rows, 1):
        try:
            a = float(r.get("t0") or 0)
            b = float(r.get("t1") or 0)
        except (TypeError, ValueError):
            continue
        xa, xb = x_of(a), x_of(b)
        if xb - xa < 2:
            xb = xa + 2
        c = TYPE_COLOR.get(str(r.get("type") or ""), DIM)
        d.rectangle([xa, y0, xb, y0 + hh], fill=tuple(int(v * 0.32) for v in c),
                    outline=c, width=1)
        if xb - xa >= 16:
            d.text((xa + 5, y0 + 4), str(n), font=f_s, fill=FG)
        if xb - xa >= 60:
            d.text((xa + 5, y0 + 24), str(r.get("type") or "")[:8], font=f_xs, fill=DIM)

    # ── 旁白 ──
    ly = 150
    d.text((28, ly + 4), "旁白", font=f_s, fill=FG)
    d.line([X0, ly + 12, X1, ly + 12], fill=LINE)
    vlines = voc.get("lines") if isinstance(voc.get("lines"), list) else []
    used_voice = 0
    if vlines:
        for ln in vlines:
            try:
                a = float(ln.get("t0") or 0)
                b = float(ln.get("t1") or 0)
            except (TypeError, ValueError):
                continue
            if b <= a:
                continue
            xa, xb = x_of(a), max(x_of(b), x_of(a) + 2)
            d.rectangle([xa, ly, xb, ly + 24], fill=tuple(int(v * 0.55) for v in BLUE),
                        outline=BLUE, width=1)
            used_voice += 1
    else:
        # voice.json 不在：按"这一镜有话要说"的镜时段画淡块，并标明是估的
        for r in rows:
            if not str(r.get("voice") or "").strip():
                continue
            xa, xb = x_of(r.get("t0") or 0), x_of(r.get("t1") or 0)
            d.rectangle([xa, ly + 4, max(xb, xa + 2), ly + 20],
                        fill=tuple(int(v * 0.28) for v in BLUE), outline=BLUE, width=1)
            used_voice += 1
    d.text((X1 - 116, ly + 3), ("%d 句" % used_voice) if used_voice else "没有旁白",
           font=f_xs, fill=DIM)

    # ── 音效 ──
    sy = 186
    d.text((28, sy + 4), "音效", font=f_s, fill=FG)
    d.line([X0, sy + 12, X1, sy + 12], fill=LINE)
    evs = sfx.get("events") if isinstance(sfx.get("events"), list) else []
    for e in evs[:200]:
        try:
            t = float(e.get("t") or 0)
        except (TypeError, ValueError):
            continue
        k = str(e.get("k") or "")
        c = SFX_COLOR.get(k, DIM)
        x = x_of(t)
        d.ellipse([x - 3, sy + 5, x + 3, sy + 11], fill=c)
        d.line([x, sy + 11, x, sy + 22], fill=tuple(int(v * 0.7) for v in c))
    kit = str(sfx.get("kit") or "")
    kit_cn = {"pad": "中性", "data": "数据", "soft": "文字"}.get(kit, "")
    d.text((X1 - 176, sy + 3),
           ("%d 个%s" % (len(evs), (" · %s套" % kit_cn) if kit_cn else ""))
           if evs else "没有音效",
           font=f_xs, fill=DIM)

    # ── 卡点（P125 起有真时刻就画真点；老账只有个数，退回底条并说清）──
    my = 222
    d.text((28, my + 4), "卡点", font=f_s, fill=FG)
    hit_at = mus.get("hit_at") if isinstance(mus.get("hit_at"), list) else []
    hits_n = int(mus.get("hits") or 0)
    if hit_at:
        d.line([X0, my + 12, X1, my + 12], fill=LINE)
        for t0v in hit_at:
            try:
                x = x_of(float(t0v))
            except (TypeError, ValueError):
                continue
            d.line([x, my + 2, x, my + 22], fill=GOLD, width=2)
            d.ellipse([x - 2, my + 9, x + 2, my + 13], fill=GOLD)
        d.text((X1 - 176, my + 3), "%d 次（每镜起点，秒数见账）" % len(hit_at),
               font=f_xs, fill=DIM)
    elif hits_n:
        d.rectangle([X0, my + 4, X1, my + 20],
                    fill=tuple(int(v * 0.22) for v in GOLD), outline=GOLD, width=1)
        d.text((X1 - 150, my + 3), "配乐 %d 次（时刻未记）" % hits_n,
               font=f_xs, fill=DIM)
    else:
        d.line([X0, my + 12, X1, my + 12], fill=LINE)
        d.text((X1 - 116, my + 3), "没有配乐", font=f_xs, fill=DIM)

    # ── 秒刻度 ──
    ty = 258
    d.line([X0, ty, X1, ty], fill=LINE)
    step = 1 if total <= 10 else (2 if total <= 20 else (5 if total <= 40 else 10))
    t = 0.0
    while t <= total + 1e-6:
        x = x_of(t)
        d.line([x, ty, x, ty + 5], fill=DIM)
        d.text((x - 8, ty + 8), ("%g" % t), font=f_xs, fill=DIM)
        t += step
    # 每镜起点的细刻度：比秒刻度更淡，用来对"这一镜从第几秒开始"
    for r in rows:
        x = x_of(r.get("t0") or 0)
        d.line([x, ty - 6, x, ty], fill=tuple(int(v * 0.6) for v in LINE))

    # ── 图例 ──
    gy = 300
    d.text((28, gy), "镜型", font=f_xs, fill=DIM)
    gx = 68
    for k, cn in (("title", "标题"), ("kpi", "大数字"), ("bars", "条形"),
                  ("line", "折线"), ("steps", "步骤"), ("quote", "引用")):
        c = TYPE_COLOR[k]
        d.rectangle([gx, gy + 2, gx + 10, gy + 12], fill=tuple(int(v * 0.32) for v in c),
                    outline=c)
        d.text((gx + 14, gy), cn, font=f_xs, fill=DIM)
        gx += 74
    gy2 = 322
    d.text((28, gy2), "音效", font=f_xs, fill=DIM)
    gx = 68
    for k in ("in", "tick", "out"):
        c = SFX_COLOR[k]
        d.ellipse([gx, gy2 + 4, gx + 8, gy2 + 12], fill=c)
        d.text((gx + 12, gy2), SFX_CN[k], font=f_xs, fill=DIM)
        gx += 66
    d.text((28, 352),
           "竖刻度是每一镜的起点；秒刻度每 %d 秒一格。图只画形状，判据仍在账里。" % step,
           font=f_xs, fill=DIM)

    p = Path(dst)
    p.parent.mkdir(parents=True, exist_ok=True)
    img.save(p, "PNG")
    return {"ok": True, "png": p.name, "bytes": p.stat().st_size,
            "w": W, "h": H, "marks": {"shots": len(rows), "voice": used_voice,
                                      "sfx": len(evs), "hits": hits_n,
                                      "hit_at": len(hit_at)}}


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="画一条代码视频的时间条图")
    ap.add_argument("run_dir")
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    rd = Path(a.run_dir)
    edit = _read_json(rd / "edit.json")
    rows = []
    for n, sh in enumerate(edit.get("shots") or [], 1):
        rows.append({"shot": n, "type": sh.get("type"),
                     "t0": sh.get("t0"), "t1": sh.get("t1"),
                     "voice": "", "head": sh.get("title") or ""})
    dst = Path(a.out) if a.out else (rd / "export" / "timeline.png")
    print(timeline_png(dst, edit, rows, rd / "audio"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
