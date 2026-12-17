#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⑫ 成片音轨来源（model / tts / none）自测。

锁住的行为：
  [1] auto：合集带 ⑨ 模型原声 → 沿用原声（不再叠 TTS）；合集无音轨 → 退回 TTS；
  [2] explicit model / tts / none 各自的映射，以及 model 无音轨时不让成片变哑；
  [3] 真 ffmpeg：model 模式成片仍带 aac 音轨（音轨来自输入，而非 TTS）；
  [4] 接线守门：pipeline_steps 会传 --audio-source、finalize 有该参数。
"""
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "webapp"), str(ROOT / "scripts")]
import finalize as F  # noqa: E402
from runtime_deps import find_ffmpeg, find_ffprobe  # noqa: E402

passed = 0
failed = []


def check(cond, label, detail=""):
    global passed
    if cond:
        passed += 1
    else:
        failed.append(label + (" :: " + detail if detail else ""))


# ── [1][2] 纯函数判定 ─────────────────────────────────────
cases = [
    ("auto", True, "model", "auto + 有原声 → 沿用原声"),
    ("auto", False, "tts", "auto + 无音轨 → 退回 TTS"),
    ("model", True, "model", "model + 有原声 → 原声"),
    ("model", False, "tts", "model + 无音轨 → 退回 TTS（不产出哑片）"),
    ("tts", True, "tts", "tts 显式覆盖原声"),
    ("tts", False, "tts", "tts + 无音轨 → TTS"),
    ("none", True, "none", "none → 只烧字幕"),
    ("", True, "model", "空偏好按 auto 处理"),
    ("AUTO", True, "model", "大小写不敏感"),
]
for pref, has, want, label in cases:
    got = F.resolve_audio_source(pref, has)
    check(got == want, label, "got=%s want=%s" % (got, want))

# ── [2b] 口型判定：有模型原声一律不跑，只有被迫 TTS 重配才跑 ──
lip_cases = [
    ("auto", "model", True, False, "有原声 → 不跑口型"),
    ("auto", "model", False, False, "有原声且无自配音 → 不跑口型"),
    ("auto", "tts", True, True, "无原声被迫 TTS → auto 才跑口型"),
    ("auto", "tts", False, False, "TTS 没成功（无音轨可对）→ 不跑"),
    ("musetalk", "model", True, False, "显式 musetalk 也不覆盖原声判定"),
    ("musetalk", "tts", True, True, "显式 musetalk + 有自配音 → 跑"),
    ("none", "tts", True, False, "none 永不跑"),
    ("", "model", True, False, "空偏好按 auto"),
]
for pref, src, ours, want, label in lip_cases:
    got, why = F.resolve_lipsync(pref, src, ours)
    check(got == want, "口型：" + label, "got=%s want=%s why=%s" % (got, want, why))
    check(got or bool(why), "口型：不跑时必须给理由（%s）" % label, "why 为空")

# ── [3] 真 ffmpeg：model 模式保留输入音轨 ─────────────────
ff = find_ffmpeg()
fp = find_ffprobe()
if not ff:
    print("- 跳过真实 ffmpeg：未找到 ffmpeg")
else:
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "ep.mp4"
        out = Path(td) / "ep_final.mp4"
        r = subprocess.run(
            [ff, "-y", "-v", "error",
             "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=24",
             "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100",
             "-t", "0.6", "-pix_fmt", "yuv420p", "-c:a", "aac", str(src)],
            capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.returncode != 0 or not src.exists():
            print("- 跳过真实 ffmpeg：素材生成失败")
        else:
            F.ARGS = SimpleNamespace(audio_source="model", no_audio=False, lipsync="none",
                                     no_aigc_label=True, aigc_producer="selftest")
            with tempfile.TemporaryDirectory() as work:
                ok = F.finalize_episode(str(src), [], str(out), "none", "", "", "", work)
            has_audio = F.ffprobe_has_audio(out) if ok and out.exists() else False
            check(ok and out.exists(), "model 模式能出片")
            check(has_audio, "model 模式成片保留原声音轨（不依赖 TTS）")

# ── [4] 接线守门 ─────────────────────────────────────────
_src_pipe = (ROOT / "webapp" / "pipeline_steps.py").read_text(encoding="utf-8")
_src_fin = (ROOT / "scripts" / "finalize.py").read_text(encoding="utf-8")
check("audio-source" in _src_pipe, "pipeline_steps 会把音轨来源传给 finalize")
check("audio-source" in _src_fin, "finalize 暴露 --audio-source")
check("final_audio_source" in _src_pipe, "任务 cfg 可覆盖（final_audio_source）")
check("--lipsync" in _src_pipe, "pipeline_steps 会传口型模式给 finalize")
check("final_lipsync" in _src_pipe, "任务 cfg 可覆盖（final_lipsync）")
check('default="auto"' in _src_fin.split('"--lipsync"')[1][:120], "finalize 口型默认 auto")

print("\n" + "=" * 60)
if failed:
    print("FAILED %d / %d" % (len(failed), passed + len(failed)))
    for f_ in failed:
        print("  - " + f_)
    sys.exit(1)
print("ALL PASS：%d 项" % passed)
