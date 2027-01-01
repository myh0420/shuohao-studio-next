#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P52：一帧到底多少钱，以及"这些帧里有几张其实一模一样"。

T4 的 html 通道是**整条时间轴按 fps 逐帧截图**：一条 8.4s 的片子 30fps 就是 253 帧，
每帧都要走一次「页面画一帧 → CDP 截图 → JPEG 编码」。P51 把那 6 秒的探针拿掉之后，
剩下的时间基本全在这 253 帧上。所以先量清楚两件事，再谈怎么改：

  1. **每帧多少钱**：`工作毫秒 / 帧数`（timing.json 里已经有这两个数）；
  2. **这些帧里有多少是重复的**：连续两帧在 64×36 灰度下几乎一样，就说明这段时间画面
     根本没动——那段时间逐帧截图是纯浪费。

为什么在**低分辨率灰度**上比而不是逐像素比：JPEG 编码本身有噪声，逐像素比会得到
一堆"差 1–2"的假动作；缩到 64×36 再比，差 1 以内就是真的一样，差 3 以上才当"在动"。
阈值是刻意保守的——宁可少报重复，也别把真动作判成重复（那会直接吃掉画质）。

用法：
  python scripts/talk_frame_stats.py --frames output/_tests/p47/talkp51a/frames
  python scripts/talk_frame_stats.py --frames <frames> --json out.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image

SAME = 0.02     # 平均绝对差 ≤ 0.02：同一个画面（渲染器用的也是这个阈值）
TINY = 3.0      # ≤ 3：动得非常轻（缓慢推拉的一帧），算"在动"但要单独标出来
THUMB = (64, 36)


def _thumbs(files):
    out = []
    for p in files:
        try:
            im = Image.open(p).convert("L").resize(THUMB)
            out.append((p, np.asarray(im, dtype=np.int16), p.stat().st_size))
        except Exception:
            out.append((p, None, p.stat().st_size if p.exists() else 0))
    return out


def _frames_dir(frames_arg):
    """frames 目录里真正的图在哪：html 通道在 <frames>/html，pil 通道直接铺在 <frames>。"""
    d = Path(frames_arg)
    sub = d / "html"
    if sub.is_dir() and any(sub.glob("*.jpg")):
        return sub, "html"
    return d, "pil"


def _list_frames(d, channel):
    if channel == "html":
        return sorted(d.glob("*.jpg"))
    return sorted(d.glob("*.png"))


def _shot_of(t, shots):
    for i, s in enumerate(shots):
        if float(s.get("in", 0)) <= t < float(s.get("out", 0)):
            return s
    return shots[-1] if shots else {}


def analyze(frames_arg, thresholds=(SAME, TINY)):
    same_th, tiny_th = thresholds
    d = Path(frames_arg)
    img_dir, channel = _frames_dir(frames_arg)
    files = _list_frames(img_dir, channel)
    meta = {}
    try:
        meta = json.loads((d / "frames.json").read_text(encoding="utf-8"))
    except Exception:
        meta = {}
    timing = {}
    try:
        timing = json.loads((d / "timing.json").read_text(encoding="utf-8"))
    except Exception:
        timing = {}
    shots = meta.get("frames") or []
    fps = float(meta.get("fps") or 30) or 30.0

    thumbs = _thumbs(files)
    same = tiny = moving = bad = 0
    per_shot = {}
    runs = []            # 连续重复段：[(start_idx, end_idx, dur_sec)]
    cur = None
    diffs = []
    for i, (p, arr, size) in enumerate(thumbs):
        if arr is None:
            bad += 1
            continue
        if i == 0:
            kind = "first"
        else:
            prev = thumbs[i - 1][1]
            if prev is None:
                kind = "first"
            else:
                diff = float(np.abs(arr - prev).mean())
                diffs.append(round(diff, 2))
                kind = "same" if diff <= same_th else ("tiny" if diff <= tiny_th else "moving")
        if kind in ("first", "same"):
            same += (1 if kind == "same" else 0)
            if kind == "same":
                if cur is None:
                    cur = [i - 1, i]
                else:
                    cur[1] = i
            else:
                if cur:
                    runs.append(tuple(cur))
                cur = None
        elif kind == "tiny":
            tiny += 1
            if cur:
                runs.append(tuple(cur))
            cur = None
        else:
            moving += 1
            if cur:
                runs.append(tuple(cur))
            cur = None
        # 每镜聚合
        t = i / fps
        sid = _shot_of(t, shots).get("id") or "?"
        s = per_shot.setdefault(sid, {"id": sid, "board": _shot_of(t, shots).get("board"),
                                      "n": 0, "same": 0, "tiny": 0, "moving": 0, "bytes": 0})
        s["n"] += 1
        s["bytes"] += size
        if kind == "same":
            s["same"] += 1
        elif kind == "tiny":
            s["tiny"] += 1
        elif kind == "moving":
            s["moving"] += 1
    if cur:
        runs.append(tuple(cur))

    n = len([1 for _p, a, _s in thumbs if a is not None])
    # P53：逐帧**字节**是否完全相同。低分辨率灰度指纹看不见常驻 HUD（右上时间码、
    # 底部 4px 进度条），所以它会说"这两帧一样"而实际上进度条已经走了一格；
    # 只有字节能证明"这一帧是从上一帧复制出来的"。这两条线放在一起看，
    # 才知道"复用"到底冻住了什么。
    ident = []
    prev_h = None
    for p in files:
        try:
            hsh = hashlib.sha1(p.read_bytes()).digest()
        except Exception:
            hsh = None
        ident.append(prev_h is not None and hsh == prev_h)
        prev_h = hsh
    identical = sum(1 for f in ident if f)
    longest_ident = 0
    _run = 0
    for f in ident:
        if f:
            _run += 1
            longest_ident = max(longest_ident, _run + 1)   # 含段首那一帧
        else:
            _run = 0
    work_ms = timing.get("work_ms")
    per_frame = (float(work_ms) / n) if (work_ms and n) else None
    # 复用估算：重复帧不用重渲，但还要复制/硬链接一次（几乎为 0）
    reuse = same
    est_save = (per_frame * reuse) if per_frame else None
    longest = max((b - a + 1 for a, b in runs), default=0)
    return {
        "frames_dir": str(img_dir).replace("\\", "/"),
        "channel": channel,
        "fps": fps,
        "count": len(files),
        "decoded": n,
        "broken": bad,
        "same": same,
        "tiny": tiny,
        "moving": moving,
        "same_pct": round(100.0 * same / n, 1) if n else 0.0,
        "avg_bytes": int(sum(s for _p, _a, s in thumbs) / len(thumbs)) if thumbs else 0,
        "work_ms": work_ms,
        "per_frame_ms": round(per_frame, 1) if per_frame else None,
        "reuse_frames": reuse,
        "est_save_ms": round(est_save, 1) if est_save else None,
        "est_save_pct": round(100.0 * reuse / n, 1) if n else 0.0,
        "longest_static": longest,
        "identical_bytes": identical,
        "identical_pct": round(100.0 * identical / len(files), 1) if files else 0.0,
        "longest_identical": longest_ident,
        "longest_identical_sec": round(max(0, longest_ident - 1) / fps, 2),
        "static_runs": [{"from": a, "to": b, "n": b - a + 1,
                         "sec": round((b - a) / fps, 2)} for a, b in runs][:20],
        "per_shot": sorted(per_shot.values(), key=lambda x: x["id"]),
        "diff_avg": round(float(np.mean(diffs)), 2) if diffs else None,
        "thresholds": {"same": same_th, "tiny": tiny_th},
        "note": "重复帧=连续两帧 64×36 灰度平均绝对差 ≤ %.1f；每帧毫秒来自同目录 timing.json"
                % same_th,
    }


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--frames", required=True, help="run 的 frames 目录")
    ap.add_argument("--json", default="", help="结果落点（默认 <frames>/frame_stats.json）")
    ap.add_argument("--same", type=float, default=SAME)
    ap.add_argument("--tiny", type=float, default=TINY)
    a = ap.parse_args(argv)
    rep = analyze(a.frames, (a.same, a.tiny))
    dest = Path(a.json) if a.json else (Path(a.frames) / "frame_stats.json")
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception as e:
        sys.stderr.write("写 %s 失败：%s\n" % (dest, e))
    print("通道 %s · %d 帧 @ %.0ffps · 每帧 %sms · 平均 %dKB"
          % (rep["channel"], rep["count"], rep["fps"], rep["per_frame_ms"],
             rep["avg_bytes"] // 1024))
    print("  一样 %d（%.1f%%）· 轻动 %d · 在动 %d · 读不出 %d"
          % (rep["same"], rep["same_pct"], rep["tiny"], rep["moving"], rep["broken"]))
    if rep["per_frame_ms"]:
        print("  若重复帧不重渲：省 %d 帧 ≈ %sms（%.1f%%）· 最长静止 %d 帧"
              % (rep["reuse_frames"], rep["est_save_ms"], rep["est_save_pct"],
                 rep["longest_static"]))
    print("  逐帧字节相同 %d 帧（%.1f%%）· 最长连复制 %d 帧（%ss）"
          % (rep["identical_bytes"], rep["identical_pct"], rep["longest_identical"],
             rep["longest_identical_sec"]))
    for s in rep["per_shot"]:
        print("  %-6s %-14s %4d 帧  一样 %3d 轻动 %2d 在动 %3d"
              % (s["id"], s["board"], s["n"], s["same"], s["tiny"], s["moving"]))
    print("  已写 %s" % str(dest).replace("\\", "/"))
    return 0


if __name__ == "__main__":
    sys.exit(main())

