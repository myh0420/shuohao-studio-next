# -*- coding: utf-8 -*-
"""P129-6：4K 这一档"crf + 降噪"的组合表（离线压测，不重渲一帧）。

为什么补这一张：P128 只量了 crf20 / crf22 / crf24 / crf20+dns / crf24+dns，
真正要上的那条链是 **crf22 + hqdn3d**（P128 收口时把成片参数定成了 crf22 加轻降噪），
但恰恰这一格没有数——"应该更小、画质应该还行"是推断，不是测量。
现在把 crf21+dns、crf22+dns 一起量出来，和 crf20+dns / crf24+dns 排成一排，
让"选哪一格"有据可查：体积掉多少、SSIM 掉多少、时间差多少。

素材同样取自 P127 跑出来的两套 4K 帧序列，不重新渲染：
  * 放大段（第 0–119 帧）：低清 LANCZOS 放大上来的，插值振铃最吃码率；
  * 真渲段（第 600–719 帧）：真 4K 渲出来的，边缘干净。
两段的差别很重要：同一套参数在放大段"省得更多"，只看真渲段会低估降噪的收益。

用法：
  python tests/lanes/volume_probe.py                 # 默认产出 docs/P129/volume2.json
  python tests/lanes/volume_probe.py --out docs/P129/volume2.json --frames 120
"""
import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
SRC_HI = ROOT / "output/_tests/p127/long4khi/frames"
SRC_UP = ROOT / "output/_tests/p127/long4k/frames"
OUT = ROOT / ".tmp/p129vol"

DNS = "hqdn3d=1.5:1.5:3:3"
COMBOS = [
    ("crf20", ["-crf", "20"]),
    ("crf20+dns", ["-crf", "20", "-dns", DNS]),
    ("crf21+dns", ["-crf", "21", "-dns", DNS]),
    ("crf22+dns", ["-crf", "22", "-dns", DNS]),
    ("crf24+dns", ["-crf", "24", "-dns", DNS]),
]


def enc(src, f0, n, tag, extra, ref=False):
    name = "%s_%s.mp4" % (tag, "ref" if ref else extra[1].replace("=", "_")
                          + ("_dns" if "-dns" in extra else ""))
    out = OUT / name
    args = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-start_number", str(f0), "-framerate", "30",
            "-i", str(src / "%05d.jpg"), "-frames:v", str(n),
            "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p"]
    vf = "fps=30,format=yuv420p"
    if "-dns" in extra:
        vf += "," + extra[extra.index("-dns") + 1]
    args += ["-vf", vf]
    args += ["-crf", "12"] if ref else ["-crf", extra[1]]
    args += [str(out)]
    t0 = time.time()
    subprocess.run(args, check=True)
    return out, round(time.time() - t0, 1)


def ssim(a, b):
    r = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(a), "-i", str(b),
                        "-lavfi", "ssim", "-f", "null", "-"],
                       capture_output=True, text=True)
    m = re.search(r"All:([0-9.]+)", (r.stderr or "") + (r.stdout or ""))
    return float(m.group(1)) if m else None


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--frames", type=int, default=120, help="每段取多少帧")
    ap.add_argument("--out", default="docs/P129/volume2.json")
    a = ap.parse_args(argv)
    if not SRC_HI.is_dir() or not SRC_UP.is_dir():
        print("缺素材：%s / %s（先跑 P127 那两套）" % (SRC_HI, SRC_UP), file=sys.stderr)
        return 2
    OUT.mkdir(parents=True, exist_ok=True)
    n = max(1, int(a.frames))
    segs = {"up": (0, SRC_UP), "hi": (600, SRC_HI)}
    rows = []
    for seg, (f0, src) in segs.items():
        ref, _ = enc(src, f0, n, seg, ["-crf", "12"], ref=True)
        base = None
        for tag, extra in COMBOS:
            f, sec = enc(src, f0, n, seg, extra)
            mb = f.stat().st_size / 1048576.0
            if tag == "crf20":
                base = mb
            row = {"seg": seg, "tag": tag, "mb": round(mb, 2), "sec": sec,
                   "ratio": (round(mb / base, 3) if base else None),
                   "ssim": ssim(ref, f)}
            rows.append(row)
            print("%-3s %-10s %6.2f MB  %4.1fs  ssim %s" % (seg, tag, mb, sec, row["ssim"]),
                  flush=True)
    doc = {"when": time.strftime("%Y-%m-%d %H:%M:%S"), "frames_per_seg": n,
           "denoise": DNS,
           "src_up": "按镜 4K 的放大段（第 0–119 帧）",
           "src_hi": "整片 4K 的真渲段（第 600–719 帧）",
           "rows": rows}
    p = ROOT / a.out
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    print("落账 %s" % a.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
