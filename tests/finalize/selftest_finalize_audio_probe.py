#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⑫ 成片音轨判定自测。

锁住两个行为：
  [1] 只有真实 audio 流才算「有配音」，不能靠 mp4 存在就报成功；
  [2] 预期集里有文件缺失时，probe_ok=False，调用方不能把「无音轨」当结论。

用 ffmpeg 现场生成 1 集静音 + 1 集带正弦音轨的短视频，避免依赖历史 run。
"""
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "webapp"), str(ROOT / "scripts")]
from runtime_deps import find_ffmpeg  # noqa: E402
from pipeline_steps import _final_audio_stats  # noqa: E402

passed = 0
failed = []


def check(cond, label, detail=""):
    global passed
    if cond:
        passed += 1
    else:
        failed.append(label + (" :: " + detail if detail else ""))


def make_video(ffmpeg, out_path, with_audio):
    if with_audio:
        cmd = [ffmpeg, "-y", "-v", "error",
               "-f", "lavfi", "-i", "color=c=black:s=160x90:r=24:d=0.4",
               "-f", "lavfi", "-i", "sine=frequency=440:duration=0.4",
               "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p",
               "-c:a", "aac", str(out_path)]
    else:
        cmd = [ffmpeg, "-y", "-v", "error",
               "-f", "lavfi", "-i", "color=c=black:s=160x90:r=24:d=0.4",
               "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(out_path)]
    r = subprocess.run(cmd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=30)
    return r.returncode == 0


ffmpeg = find_ffmpeg()
check(bool(ffmpeg), "[0] 找到 ffmpeg", "runtime_deps.find_ffmpeg 返回空")
if not ffmpeg:
    print("FAILED: %d\n  %s" % (len(failed), "\n  ".join(failed)))
    sys.exit(1)

tmp = Path(tempfile.mkdtemp(prefix=".selftest-final-audio-", dir=str(ROOT / "output")))
try:
    check(make_video(ffmpeg, tmp / "E01_final.mp4", False), "[1] 生成静音成片")
    check(make_video(ffmpeg, tmp / "E02_final.mp4", True), "[2] 生成带音轨成片")

    total, with_audio, probe_ok = _final_audio_stats(["E01", "E02"], tmp)
    check((total, with_audio, probe_ok) == (2, 1, True),
          "[3] 只统计真实 audio 流", repr((total, with_audio, probe_ok)))

    total, with_audio, probe_ok = _final_audio_stats(["E01", "E02", "E03"], tmp)
    check((total, with_audio, probe_ok) == (3, 1, False),
          "[4] 缺集时 probe_ok=False", repr((total, with_audio, probe_ok)))
finally:
    shutil.rmtree(tmp, ignore_errors=True)

if failed:
    print("FAILED: %d" % len(failed))
    for item in failed:
        print("  - " + item)
    sys.exit(1)
print("ok: %d checks" % passed)