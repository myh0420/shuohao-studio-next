# -*- coding: utf-8 -*-
"""⑨质感 / ⑪合集 的通用 ffmpeg 回归。

锁两件事，均与具体小说、集号、分辨率无关：
  [1] 单段质感不能原地写：输入=输出时必须先写同目录临时文件，再原子替换；
      失败时原视频必须保持不变，临时文件必须清理。
  [2] 合集拼接前必须逐路归一化：不同宽高/SAR/帧率的素材，先 scale+pad+setsar+fps
      到本集主流规格，再进 concat；否则 ffmpeg 会直接报 Input link parameters
      do not match。

用法：python tests/video/selftest_grade_concat.py
"""
import builtins
import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT  # noqa: E402

sys.path.insert(0, str(ROOT / "scripts"))
import grade_concat as g  # noqa: E402

passed = 0
failures = []


def check(cond, label, detail=""):
    global passed
    if cond:
        passed += 1
        print("  ✓ " + label)
    else:
        failures.append(label)
        print("  ✗ " + label + (("  ← " + detail) if detail else ""))


def _fake_success(payload=b"new-video"):
    """模拟 ffmpeg 成功：把 payload 写到 argv 最后一个路径。"""
    def run(ffmpeg_bin, args, steps=None, name="ffmpeg"):
        Path(args[-1]).write_bytes(payload)
        return True
    return run


def _grading_temps(folder):
    return [p for p in Path(folder).iterdir() if ".grading-" in p.name]


# ── [1] 单段质感：同路径必须临时文件 + 原子替换 ─────────────────
print("\n== 单段质感 ==")
with tempfile.TemporaryDirectory() as td:
    src = Path(td) / "clip.mp4"
    src.write_bytes(b"original")
    orig = g._ffmpeg_run
    g._ffmpeg_run = _fake_success(b"graded")
    try:
        ok = g._grade_single_clip("ffmpeg", src, src, steps=[], name="⑨质感-test", grade=True)
    finally:
        g._ffmpeg_run = orig
    check(ok, "同路径：返回成功")
    check(src.read_bytes() == b"graded", "同路径：原文件被原子替换为成片")
    check(not _grading_temps(td), "同路径：临时文件已清理")

with tempfile.TemporaryDirectory() as td:
    src = Path(td) / "clip.mp4"
    src.write_bytes(b"original")
    orig = g._ffmpeg_run
    g._ffmpeg_run = lambda *a, **k: False
    try:
        ok = g._grade_single_clip("ffmpeg", src, src, steps=[], name="⑨质感-test", grade=True)
    finally:
        g._ffmpeg_run = orig
    check(not ok, "失败：返回 False")
    check(src.read_bytes() == b"original", "失败：原视频保持不变")
    check(not _grading_temps(td), "失败：临时文件已清理")

with tempfile.TemporaryDirectory() as td:
    src = Path(td) / "clip.mp4"
    out = Path(td) / "out.mp4"
    src.write_bytes(b"original")
    orig = g._ffmpeg_run
    g._ffmpeg_run = _fake_success(b"graded")
    try:
        ok = g._grade_single_clip("ffmpeg", src, out, steps=[], name="⑨质感-test", grade=True)
    finally:
        g._ffmpeg_run = orig
    check(ok and out.read_bytes() == b"graded", "异路径：输出写入新文件")
    check(src.read_bytes() == b"original", "异路径：源文件不变")

with tempfile.TemporaryDirectory() as td:
    src = Path(td) / "clip.mp4"
    src.write_bytes(b"original")
    ok = g._grade_single_clip("ffmpeg", src, src, steps=[], name="test", grade=False)
    check(ok and src.read_bytes() == b"original", "grade=False 同路径：直接成功，不做复制")


# ── [2] 目标规格：主流分辨率优先，并列取更大面积 ────────────────
print("\n== 合集目标规格 ==")
orig_probe = g._probe_video_params
try:
    g._probe_video_params = lambda ffprobe, p: {
        "a": (1260, 720, "24/1"),
        "b": (1260, 720, "24/1"),
        "c": (1280, 720, "24/1"),
    }.get(Path(p).name)
    w, h, fps = g._choose_concat_target("ffprobe", ["a", "b", "c"], steps=[], name="test")
    check((w, h, fps) == (1260, 720, "24/1"),
          "主流分辨率优先：2×1260 胜过 1×1280", "%sx%s@%s" % (w, h, fps))

    g._probe_video_params = lambda ffprobe, p: {
        "a": (1260, 720, "24/1"),
        "b": (1280, 720, "24/1"),
    }.get(Path(p).name)
    w, h, fps = g._choose_concat_target("ffprobe", ["a", "b"], steps=[], name="test")
    check((w, h, fps) == (1280, 720, "24/1"),
          "并列时取面积更大的 1280x720", "%sx%s@%s" % (w, h, fps))
finally:
    g._probe_video_params = orig_probe

check("scale=" in g._normalize_filter(640, 360, "24/1")
      and "pad=640:360" in g._normalize_filter(640, 360, "24/1")
      and "setsar=1" in g._normalize_filter(640, 360, "24/1")
      and "fps=24/1" in g._normalize_filter(640, 360, "24/1")
      and "format=yuv420p" in g._normalize_filter(640, 360, "24/1"),
      "归一化滤镜包含 scale/pad/setsar/fps/format")


# ── [3] 合集：每路输入都走归一化，输出走临时文件 ────────────────
print("\n== 合集滤镜 ==")
with tempfile.TemporaryDirectory() as td:
    p1 = Path(td) / "a.mp4"
    p2 = Path(td) / "b.mp4"
    out = Path(td) / "ep.mp4"
    p1.write_bytes(b"a")
    p2.write_bytes(b"b")
    out.write_bytes(b"old")
    captured = {}

    def fake_run(ffmpeg_bin, args, steps=None, name="ffmpeg"):
        captured["args"] = list(args)
        Path(args[-1]).write_bytes(b"concat")
        return True

    orig_probe = g._probe_video_params
    orig_run = g._ffmpeg_run
    g._probe_video_params = lambda ffprobe, p: (640, 360, "24/1")
    g._ffmpeg_run = fake_run
    try:
        ok = g._encode_episode_graded("ffmpeg", [p1, p2], out, steps=[], name="⑪test", grade=True)
    finally:
        g._probe_video_params = orig_probe
        g._ffmpeg_run = orig_run

    fc = captured.get("args", [])
    fc = fc[fc.index("-filter_complex") + 1] if "-filter_complex" in fc else ""
    check(ok and out.read_bytes() == b"concat", "合集：输出原子替换成功")
    check(fc.count("[0:v]") == 1 and fc.count("[1:v]") == 1, "合集：两路输入都进入滤镜图")
    check(fc.count("scale=640:360") == 2, "合集：每路输入都做 scale 归一化")
    check(fc.count("pad=640:360") == 2, "合集：每路输入都做 pad 归一化")
    check("concat=n=2:v=1:a=0" in fc, "合集：归一化后再 concat")
    check(not _grading_temps(td), "合集：临时文件已清理")

# 调用方传入全剧统一 target 时，必须覆盖本组自动探测的规格
with tempfile.TemporaryDirectory() as td:
    p1 = Path(td) / "a.mp4"
    p2 = Path(td) / "b.mp4"
    out = Path(td) / "ep.mp4"
    p1.write_bytes(b"a")
    p2.write_bytes(b"b")
    captured = {}

    def fake_run(ffmpeg_bin, args, steps=None, name="ffmpeg"):
        captured["args"] = list(args)
        Path(args[-1]).write_bytes(b"concat")
        return True

    orig_run = g._ffmpeg_run
    g._ffmpeg_run = fake_run
    try:
        ok = g._encode_episode_graded("ffmpeg", [p1, p2], out, steps=[], name="⑪test",
                                      grade=True, target=(1920, 1080, "25/1"))
    finally:
        g._ffmpeg_run = orig_run
    fc = captured.get("args", [])
    fc = fc[fc.index("-filter_complex") + 1] if "-filter_complex" in fc else ""
    check(ok and fc.count("scale=1920:1080") == 2,
          "显式 target：全剧统一规格覆盖自动探测", fc[:160])


# ── [4] 真实 ffmpeg 小样：64x64 + 96x64 混合分辨率 ───────────────
print("\n== 真实 ffmpeg 混合分辨率 ==")
ff = g._find_ffmpeg()
if not ff:
    print("  - 跳过：未找到 ffmpeg")
else:
    with tempfile.TemporaryDirectory() as td:
        p1 = Path(td) / "64.mp4"
        p2 = Path(td) / "96.mp4"
        out = Path(td) / "out.mp4"
        made = True
        for p, size in ((p1, "64x64"), (p2, "96x64")):
            r = subprocess.run(
                [ff, "-y", "-f", "lavfi", "-i", "testsrc2=size=%s:rate=24" % size,
                 "-t", "0.5", "-pix_fmt", "yuv420p", str(p)],
                capture_output=True, text=True, encoding="utf-8", errors="replace")
            made = made and r.returncode == 0 and p.exists()
        if not made:
            print("  - 跳过：ffmpeg 无法生成测试素材")
        else:
            steps = []
            ok = g._encode_episode_graded(ff, [p1, p2], out, steps=steps, name="⑪real", grade=True)
            check(ok and out.exists() and out.stat().st_size > 0,
                  "真实 ffmpeg：64x64 + 96x64 能拼成非空 mp4",
                  "steps=%s" % [(s.get("status"), s.get("stderr", "")[-120:]) for s in steps])


# ── [5] 真实 ffmpeg：⑨ 分段的音轨必须保留到合集 ─────────────────
# 回归背景：旧版 concat 写死 a=0 且只 map [v]，合集整条静音，
# 模型在 ⑨ 里说的台词（提示词含「台词：「…」」）凭空消失。
print("\n== 真实 ffmpeg 音轨 ==")
fp = g._find_ffprobe()
if not ff:
    print("  - 跳过：未找到 ffmpeg")
elif not fp:
    print("  - 跳过：未找到 ffprobe，无法检测音轨")
else:
    with tempfile.TemporaryDirectory() as td:
        a1, a2 = Path(td) / "a1.mp4", Path(td) / "a2.mp4"
        made = True
        for p, freq in ((a1, 440), (a2, 660)):
            r = subprocess.run(
                [ff, "-y", "-f", "lavfi", "-i", "testsrc2=size=64x64:rate=24",
                 "-f", "lavfi", "-i", "sine=frequency=%d:sample_rate=44100" % freq,
                 "-t", "0.5", "-pix_fmt", "yuv420p", "-c:a", "aac", str(p)],
                capture_output=True, text=True, encoding="utf-8", errors="replace")
            made = made and r.returncode == 0 and p.exists()
        if not made:
            print("  - 跳过：ffmpeg 无法生成带音频素材")
        else:
            out = Path(td) / "withaudio.mp4"
            steps = []
            ok = g._encode_episode_graded(ff, [a1, a2], out, steps=steps, name="⑪audio", grade=False)
            has = g._probe_has_audio(fp, out) if ok else False
            check(ok and has, "合集保留音轨（⑨ 台词不再丢）",
                  "steps=%s" % [(s.get("status"), s.get("stderr", "")[-120:]) for s in steps])

            silent = Path(td) / "silent.mp4"
            subprocess.run([ff, "-y", "-i", str(a1), "-an", "-c:v", "copy", str(silent)],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
            out2 = Path(td) / "mixed.mp4"
            steps2 = []
            ok2 = g._encode_episode_graded(ff, [a1, silent], out2, steps=steps2,
                                           name="⑪mixed", grade=False)
            has2 = g._probe_has_audio(fp, out2) if ok2 else True
            warn = any(s.get("status") == "warn" for s in steps2)
            check(ok2 and not has2 and warn,
                  "混合音轨（有段缺）回落无声并告警",
                  "steps=%s" % [(s.get("status"), s.get("stderr", "")[-120:]) for s in steps2])


# ── [5] 分镜秒数裁尾：模型回片比下单长，必须在拼接时裁齐 ──────────
print("\n== 按分镜秒数裁尾 ==")
check(g._trim_v(10.0) == "trim=duration=10.000,setpts=PTS-STARTPTS,",
      "视频裁尾滤镜按秒数生成")
check(g._trim_a(4.5) == "atrim=duration=4.500,asetpts=PTS-STARTPTS,",
      "音频裁尾滤镜按秒数生成")
check(g._trim_v(None) == "" and g._trim_a(0) == "", "缺省/0 秒时不裁（不误删）")

with tempfile.TemporaryDirectory() as td:
    p1 = Path(td) / "a.mp4"
    p2 = Path(td) / "b.mp4"
    out = Path(td) / "ep.mp4"
    p1.write_bytes(b"a")
    p2.write_bytes(b"b")
    captured = {}

    def fake_run(ffmpeg_bin, args, steps=None, name="ffmpeg"):
        captured["args"] = list(args)
        Path(args[-1]).write_bytes(b"concat")
        return True

    orig_probe = g._probe_video_params
    orig_run = g._ffmpeg_run
    g._probe_video_params = lambda ffprobe, p: (640, 360, "24/1")
    g._ffmpeg_run = fake_run
    try:
        ok = g._encode_episode_graded("ffmpeg", [p1, p2], out, steps=[], name="⑪trim",
                                      grade=True, durations=[10.0, 4.0])
    finally:
        g._probe_video_params = orig_probe
        g._ffmpeg_run = orig_run
    fc = captured.get("args", [])
    fc = fc[fc.index("-filter_complex") + 1] if "-filter_complex" in fc else ""
    check(ok and fc.count("trim=duration=10.000") == 1 and fc.count("trim=duration=4.000") == 1,
          "两段各按自己的分镜秒数裁尾", fc[:200])
    check(fc.count("setpts=PTS-STARTPTS") == 2, "裁尾后重置时基（避免拼接时间戳错位）")

# 单段成集：必须带音轨（旧版 -c:v 会把整条音轨丢掉），且按秒数裁齐
with tempfile.TemporaryDirectory() as td:
    src = Path(td) / "clip.mp4"
    out = Path(td) / "out.mp4"
    src.write_bytes(b"original")
    captured = {}

    def fake_run(ffmpeg_bin, args, steps=None, name="ffmpeg"):
        captured.setdefault("all", []).append(list(args))
        Path(args[-1]).write_bytes(b"graded")
        return True

    orig_run = g._ffmpeg_run
    g._ffmpeg_run = fake_run
    try:
        ok = g._grade_single_clip("ffmpeg", src, out, steps=[], name="⑪one", grade=True,
                                  duration=9.0)
    finally:
        g._ffmpeg_run = orig_run
    args = captured["all"][0]
    check(ok, "单段裁尾：输出成功")
    check("-map" in args and "0:a?" in args and "aac" in args,
          "单段重编码保留音轨（旧版丢音轨）", " ".join(args))
    check("-t" in args and "9.000" in args, "单段按分镜秒数裁齐", " ".join(args))


print("\n== 停止可响应（⑪ 点停止要立刻停，不能等整集编完）==")


def _raise_cancel(*a, **k):
    raise g._JobCancelled("任务已取消（测试）")


with tempfile.TemporaryDirectory() as td:
    out = Path(td) / "x.mp4"
    steps = []
    orig_rc = g._run_checked
    g._run_checked = _raise_cancel
    raised = False
    try:
        g._ffmpeg_run("ffmpeg", ["-y", str(out)], steps=steps, name="⑪cancel")
    except g._JobCancelled:
        raised = True
    finally:
        g._run_checked = orig_rc
    check(raised, "取消异常必须向上抛，不能被当成 ffmpeg 失败吞掉")
    check(not steps, "取消时不得往步骤列表塞 warn/error（否则界面显示「本集失败」）")

with tempfile.TemporaryDirectory() as td:
    p1 = Path(td) / "a.mp4"
    p2 = Path(td) / "b.mp4"
    out = Path(td) / "ep.mp4"
    p1.write_bytes(b"a")
    p2.write_bytes(b"b")
    orig_probe = g._probe_video_params
    orig_rc = g._run_checked
    g._probe_video_params = lambda ffprobe, p: (640, 360, "24/1")
    g._run_checked = _raise_cancel
    raised = False
    try:
        g._encode_episode_graded("ffmpeg", [p1, p2], out, steps=[], name="⑪cancel",
                                 grade=True, durations=[10.0, 4.0])
    except g._JobCancelled:
        raised = True
    finally:
        g._probe_video_params = orig_probe
        g._run_checked = orig_rc
    check(raised, "⑪ 拼接中途取消：异常穿出 _encode_episode_graded")
    check(not out.exists(), "⑪ 取消后不得留下半截合集文件")
    check(not _grading_temps(td), "⑪ 取消后临时文件已清理")

with tempfile.TemporaryDirectory() as td:
    src = Path(td) / "clip.mp4"
    out = Path(td) / "out.mp4"
    src.write_bytes(b"original")
    orig_rc = g._run_checked
    g._run_checked = _raise_cancel
    raised = False
    try:
        g._grade_single_clip("ffmpeg", src, out, steps=[], name="⑪cancel", grade=True)
    except g._JobCancelled:
        raised = True
    finally:
        g._run_checked = orig_rc
    check(raised, "单段成集取消：异常穿出 _grade_single_clip")
    check(src.read_bytes() == b"original", "单段取消：原视频保持不变")

# 独立 CLI（无 webapp 的 job_runtime）时必须回落纯 subprocess，且能正常跑通
# P188：原来直接 `_cancel_runner()` 断言返回 None —— 这条断言其实是**环境敏感**的：
# 测试进程的 PYTHONPATH 里有 webapp，job_runtime 一定 import 得到，于是这里永远拿到
# 可取消执行器，断言在能 import 的机器上必红、在不能 import 的机器上必绿，验的不是代码。
# 改成显式屏蔽 `job_runtime` 的 import（模拟独立 CLI），并先把 `_run_checked` 复位成
# None（否则前面用例已经把它填上了，函数根本不会再解析一次）。
_orig_rc = g._run_checked
g._run_checked = None
_real_import = builtins.__import__


def _no_job_runtime(name, *a, **kw):
    if name == "job_runtime" or name.startswith("job_runtime."):
        raise ImportError("selftest: 模拟独立 CLI，环境里没有 job_runtime")
    return _real_import(name, *a, **kw)


builtins.__import__ = _no_job_runtime
try:
    _rc = g._cancel_runner()
finally:
    builtins.__import__ = _real_import
    g._run_checked = _orig_rc
check(_rc is None, "独立 CLI：没有 job_runtime 时不用可取消执行器", str(_rc))
_ff = g._find_ffmpeg()
if _ff:
    check(g._ffmpeg_run(_ff, ["-version"], steps=[], name="⑪fallback") is True,
          "独立 CLI：回落 subprocess.run 仍能跑 ffmpeg")
else:
    check(True, "独立 CLI：本机无 ffmpeg，跳过一次真实回落校验")


print("\n" + "=" * 60)
if failures:
    print("FAILED %d / %d" % (len(failures), passed + len(failures)))
    for f_ in failures:
        print("  - " + f_)
    sys.exit(1)
print("ALL PASS：%d 项" % passed)