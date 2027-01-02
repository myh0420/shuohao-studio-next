# -*- coding: utf-8 -*-
"""T5 镜头动效（Ken Burns）的回归测试。

这里守四件"会静默出坏片"的事：
  1. 每镜都得出片、且片段时长与 plan 一致（时长错＝音画错位，T6 未必抓得住）；
  2. 推拉真的发生（用亮像素占比量方向：偶数镜推进变多、奇数镜拉远变少）；
  3. 配方变了必须重编（`.build` 指纹）——否则调了 `_PIL_ZOOM` 成片还是旧样子；
  4. 图板缺失时返回 [] 而不是抛异常（上层要能回落静帧 concat）。
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "webapp"))

from PIL import Image, ImageDraw  # noqa: E402

from lanes import talk  # noqa: E402
from lanes.talk import motion as _tk_motion  # noqa: E402  P185：打桩要打真身

PASS = FAIL = 0
FAILS = []
OUT = ROOT / "output" / "_tests" / "talk-motion"
SIZE = (270, 480)
DUR = 0.6


def ck(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ok   %s" % name)
    else:
        FAIL += 1
        FAILS.append(name)
        print("  FAIL %s %s" % (name, extra))


class Ctx:
    """只实现 _pil_motion 用到的那几样：output_path / run / warnings。"""

    def __init__(self, out):
        self.output_path = Path(out)
        self.warnings = []
        self.calls = []

    def run(self, name, args, timeout=300, **kw):
        self.calls.append(name)
        p = subprocess.run(args, capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        if p.returncode != 0:
            print("    [%s] rc=%s %s" % (name, p.returncode, (p.stderr or "")[-300:]))
        return p


def make_board(path, tag):
    img = Image.new("RGB", SIZE, (13, 15, 19))
    d = ImageDraw.Draw(img)
    d.rectangle([30, 150, 240, 300], outline=(245, 245, 235), width=6)
    d.rectangle([60, 200, 210, 260], fill=(212, 175, 110))
    d.text((20, 20), tag, fill=(245, 245, 235))
    img.save(path)


def probe(p):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                        "stream=width,height:format=duration", "-of", "json", str(p)],
                       capture_output=True, text=True)
    d = json.loads(r.stdout or "{}")
    st = (d.get("streams") or [{}])[0]
    return float(d.get("format", {}).get("duration") or 0), st.get("width"), st.get("height")


def bright_ratio(png):
    im = Image.open(png).convert("L")
    px = list(im.getdata())
    return 100.0 * sum(1 for v in px if v > 60) / len(px)


def frame_at(mp4, t, out_png):
    args = ["ffmpeg", "-y", "-loglevel", "error", "-ss", "%.3f" % t, "-i", str(mp4),
            "-frames:v", "1", str(out_png)]
    subprocess.run(args, capture_output=True)
    return out_png.exists()


def main():
    if OUT.exists():
        shutil.rmtree(OUT)
    frames_dir = OUT / "frames"
    frames_dir.mkdir(parents=True)
    frames = []
    for i in range(3):
        p = frames_dir / ("s%04d.png" % (i + 1))
        make_board(p, "S%d" % (i + 1))
        frames.append({"id": "s%04d" % (i + 1), "file": str(p), "dur": DUR})

    print("[1] 三镜都出片、时长与 plan 一致")
    ctx = Ctx(OUT)
    clips = talk._pil_motion(ctx, frames, SIZE)
    ck("返回 3 条片段", len(clips) == 3, "got %d" % len(clips))
    ck("没有 warning", not ctx.warnings, str(ctx.warnings))
    ck("每条都非空", all(c.exists() and c.stat().st_size > 0 for c in clips))
    for i, (f, c) in enumerate(zip(frames, clips)):
        dur, w, h = probe(c)
        ck("第%d镜 时长 %.2fs≈%.2fs" % (i + 1, dur, f["dur"]), abs(dur - f["dur"]) < 0.12,
           "got %.3f" % dur)
        ck("第%d镜 画幅 %dx%d" % (i + 1, w or 0, h or 0), (w, h) == SIZE, "got %sx%s" % (w, h))

    print("[2] 推拉方向：无板型信息时奇偶交替（偶推奇拉）")
    for i, c in enumerate(clips[:2]):
        a = frame_at(c, 0.02, OUT / ("d%d-head.png" % i))
        b = frame_at(c, DUR - 0.05, OUT / ("d%d-tail.png" % i))
        ck("第%d镜 首尾帧可抽" % (i + 1), a and b)
        ra, rb = bright_ratio(OUT / ("d%d-head.png" % i)), bright_ratio(OUT / ("d%d-tail.png" % i))
        # 画面里那块亮的矩形会被放大/缩小，亮像素占比随之升降
        if i == 0:
            ck("第1镜是推近（亮块变大）", rb > ra + 0.15, "%.2f%% → %.2f%%" % (ra, rb))
        else:
            ck("第2镜是拉远（亮块变小）", rb < ra - 0.15, "%.2f%% → %.2f%%" % (ra, rb))

    print("[3] 方向由板型决定：时间轴/动线一律推，地点/人物一律拉（与镜序无关）")
    cases = [("timeline-rail", 1, "in"), ("route-map", 1, "in"),
             ("place-map", 0, "out"), ("person-card", 0, "out")]
    for board, idx, want in cases:
        got = talk._motion_dir(board, idx)
        ck("%s（第%d镜）应 %s" % (board, idx + 1, want), got == want, "got %s" % got)
    for board in ("hook-title", "chapter-card", "compare-panel", "quote-card", "claim-board"):
        ck("%s 仍走奇偶交替" % board,
           (talk._motion_dir(board, 0), talk._motion_dir(board, 1)) == ("in", "out"),
           "%s/%s" % (talk._motion_dir(board, 0), talk._motion_dir(board, 1)))

    bframes = [{"id": "b%02d" % i, "file": str(frames_dir / ("s%04d.png" % (i + 1))),
                "dur": DUR, "board": b} for i, b in
               enumerate(["place-map", "timeline-rail"])]
    bctx = Ctx(OUT / "board-dir")
    bclips = talk._pil_motion(bctx, bframes, SIZE)
    ck("按板型方向也出片", len(bclips) == 2, "got %d" % len(bclips))
    d0a = frame_at(bclips[0], 0.02, OUT / "board0-head.png")
    d0b = frame_at(bclips[0], DUR - 0.05, OUT / "board0-tail.png")
    d1a = frame_at(bclips[1], 0.02, OUT / "board1-head.png")
    d1b = frame_at(bclips[1], DUR - 0.05, OUT / "board1-tail.png")
    ck("板型帧可抽", all([d0a, d0b, d1a, d1b]))
    r0a, r0b = bright_ratio(OUT / "board0-head.png"), bright_ratio(OUT / "board0-tail.png")
    r1a, r1b = bright_ratio(OUT / "board1-head.png"), bright_ratio(OUT / "board1-tail.png")
    ck("place-map 第1镜就拉远（不看奇偶）", r0b < r0a - 0.15, "%.2f%% → %.2f%%" % (r0a, r0b))
    ck("timeline-rail 第2镜仍推近（不看奇偶）", r1b > r1a + 0.15, "%.2f%% → %.2f%%" % (r1a, r1b))

    print("[4] 配方指纹：没变就复用，变了就重编")
    mtime0 = clips[0].stat().st_mtime
    ctx2 = Ctx(OUT)
    again = talk._pil_motion(ctx2, frames, SIZE)
    ck("复用时不产生新步骤", not ctx2.calls, str(ctx2.calls))
    ck("复用后文件没被改写", again[0].stat().st_mtime == mtime0)
    stamp = OUT / "frames" / "clips" / ".build"
    ck(".build 指纹已落盘", stamp.exists())
    stamp.write_text("stale", encoding="utf-8")
    ctx3 = Ctx(OUT)
    talk._pil_motion(ctx3, frames, SIZE)
    ck("指纹不对 → 全部重编", len(ctx3.calls) == 3, str(ctx3.calls))

    # 指纹里必须带编码参数：只改 preset/tune 不重编的话，改了参数成片看不出来
    sig_now = talk._motion_sig(Ctx(OUT), frames, SIZE)
    _old_preset = _tk_motion._PIL_PRESET
    try:
        _tk_motion._PIL_PRESET = "veryfast"
        ck("换 preset 指纹就变", talk._motion_sig(Ctx(OUT), frames, SIZE) != sig_now)
    finally:
        _tk_motion._PIL_PRESET = _old_preset
    _old_tune = _tk_motion._PIL_TUNE
    try:
        _tk_motion._PIL_TUNE = []
        ck("去掉 tune 指纹也变", talk._motion_sig(Ctx(OUT), frames, SIZE) != sig_now)
    finally:
        _tk_motion._PIL_TUNE = _old_tune
    ck("中间片段用 ultrafast（半成品，省的是时间）", _tk_motion._PIL_PRESET == "ultrafast",
       _tk_motion._PIL_PRESET)
    ck("中间片段带 -tune stillimage", _tk_motion._PIL_TUNE == ["-tune", "stillimage"],
       str(_tk_motion._PIL_TUNE))

    print("[5] 源图缺失时返回 [] 交给上层回落")
    bad = [dict(f) for f in frames]
    bad[1]["file"] = str(frames_dir / "not-there.png")
    ctx4 = Ctx(OUT)
    got = talk._pil_motion(ctx4, bad, SIZE)
    ck("返回空列表", got == [], "got %r" % (got,))
    ck("留下回退告警", any("回落" in w for w in ctx4.warnings), str(ctx4.warnings))

    print("[6] 片段并发编码：3 路比顺序快，步骤名不串味（假 ctx，不跑 ffmpeg）")
    import time as _t

    class SlowCtx:
        """只实现 _pil_motion 要的东西；run 用 sleep 冒充编码。"""

        def __init__(self, out, workers):
            self.output_path = Path(out)
            self.warnings = []
            self.calls = []
            self.steps = []
            self.spans = []          # 每次 run 的真实起止（秒），用来判"有没有真的重叠"
            self.cfg = {"clip_workers": workers}

        def is_cancelled(self):
            return False

        def notify(self):
            pass

        def run(self, name, args, timeout=300, **kw):
            self.calls.append(name)
            self.steps.append({"name": name, "status": "running"})
            _s = _t.time()
            _t.sleep(0.3)
            self.spans.append((_s, _t.time()))
            Path(args[-1]).write_bytes(b"x")

    def max_overlap(spans):
        """同时在跑的峰值数（扫描线）。

        P36 改判据：原来按"总耗时"判并发（顺序 ≥0.9s、并发 <0.6s），
        机器一忙（回归里同时有别的测试在跑 ffmpeg）就会误报失败——
        它量的是机器负载，不是代码的并发行为。现在直接量**时间区间有没有重叠**：
        3 路峰值必须是 3、1 路峰值必须是 1，与负载无关。
        """
        ev = []
        for a, b in spans:
            ev.append((a, 1))
            ev.append((b, -1))
        ev.sort(key=lambda x: (x[0], -x[1]))
        cur = peak = 0
        for _, d in ev:
            cur += d
            peak = max(peak, cur)
        return peak

    shots = [dict(f, dur=1.0) for f in frames]
    t0 = _t.time()
    c_par = SlowCtx(OUT / "par3", 3)
    got_par = talk._pil_motion(c_par, shots, SIZE)
    dt_par = _t.time() - t0
    t0 = _t.time()
    c_seq = SlowCtx(OUT / "seq1", 1)
    got_seq = talk._pil_motion(c_seq, shots, SIZE)
    dt_seq = _t.time() - t0
    ck("3 路并发出片数一致", len(got_par) == len(shots) == len(got_seq),
       "%s / %s" % (len(got_par), len(got_seq)))
    ck("3 路真的在同时跑（区间峰值 == 3）", max_overlap(c_par.spans) == 3,
       "peak=%d spans=%r" % (max_overlap(c_par.spans), c_par.spans))
    ck("1 路不许重叠（区间峰值 == 1）", max_overlap(c_seq.spans) == 1,
       "peak=%d" % max_overlap(c_seq.spans))
    print("   时长参考（不判）：并发 %.2fs / 顺序 %.2fs" % (dt_par, dt_seq))
    ck("每镜一个步骤、名字不重复", len(set(c_par.calls)) == len(shots) == len(c_par.calls),
       str(c_par.calls))
    ck("步骤按镜号排好（并发起跑抖动不影响面板顺序）",
       [s["name"] for s in c_par.steps] == sorted(s["name"] for s in c_par.steps),
       str([s["name"] for s in c_par.steps]))
    ck("clip_workers 已在 _cfg 白名单里（服务端）",
       '"clip_workers"' in (ROOT / "webapp" / "server.py").read_text(encoding="utf-8"))

    print()
    if FAIL:
        print("FAILED %d / %d（%s）" % (FAIL, PASS + FAIL, ", ".join(FAILS)))
        return 1
    print("ALL PASS（%d 项通过，0 项失败）" % PASS)
    return 0


if __name__ == "__main__":
    sys.exit(main())
