#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P11 单测：「文件在」≠「文件能用」这层判定。

测的是 webapp/lanes/talk.py 里三个新函数：
  _probe_video  量一条视频（ffprobe 数包）
  _clip_ok      中间片段能不能复用（续跑跳过的依据）
  _final_ok     成片能不能交付（T5 结束时的判据）

为什么要这层：续跑原本只看「文件存在 + 非空 + mtime 比上游新」。
2026-12-21 实测把 T5 跑到一半停掉，留下两条没有 moov 的半截中间片段；
续跑把它们当成品沿用，ffmpeg concat 只打一行 "moov atom not found" 就跳过、
**仍 exit 0** —— 成片 19.3s 里只有 3.4s 有画面，而 T5/T6/交付自检全报 ok。

直接跑：  python tests/lanes/selftest_talk_resume.py
需要 ffmpeg / ffprobe（项目解释器自带 PATH）。
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "scripts"))

from lanes import talk as tk  # noqa: E402
from lanes.talk import probe as _tk_probe  # noqa: E402  P185：打桩要打真身

FAILS = []
CHECKS = [0]


def check(name, cond, detail=""):
    CHECKS[0] += 1
    if cond:
        print("  ok   %s" % name)
    else:
        FAILS.append("%s %s" % (name, detail))
        print("  FAIL %s %s" % (name, detail))


def _make_mp4(path, sec=1.0):
    """造一条 30fps 的测试视频（无音轨；判定只看视频包）。"""
    r = subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
         "-i", "testsrc=size=320x180:rate=30", "-t", "%.2f" % sec,
         "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(path)],
        capture_output=True, text=True)
    return r.returncode == 0 and Path(path).stat().st_size > 0


def _truncate(src, dst, keep=0.4):
    """把一条 mp4 砍掉后半截：moov 在文件尾时这就等于"写到一半被停"。"""
    data = Path(src).read_bytes()
    Path(dst).write_bytes(data[:max(1, int(len(data) * keep))])
    return dst


def main():
    tmp = Path(tempfile.mkdtemp(prefix="p11-resume-"))
    good = tmp / "good.mp4"
    if not _make_mp4(good, 1.0):
        print("!! 造测试视频失败（ffmpeg 不可用），跳过")
        return 0
    bad = _truncate(good, tmp / "bad.mp4")
    empty = tmp / "empty.mp4"
    empty.write_bytes(b"")

    print("\n── _probe_video：能读 / 读不出 ──")
    g = tk._probe_video(good)
    check("完整片段能读出视频包", bool(g) and g.get("packets", 0) >= 28, str(g))
    check("完整片段画面时长 ≈ 1.0s", bool(g) and abs(g.get("sec", 0) - 1.0) < 0.15, str(g))
    b = tk._probe_video(bad)
    check("截断片段判为 broken", bool(b) and b.get("broken") is True, str(b))
    check("空文件判为 broken", (tk._probe_video(empty) or {}).get("broken") is True,
          str(tk._probe_video(empty)))

    print("\n── _clip_ok：中间片段能不能复用 ──")
    check("完整片段可复用", tk._clip_ok(good, 1.0) is True)
    check("截断片段不可复用（这是本次修的核心）", tk._clip_ok(bad, 1.0) is False)
    check("空文件不可复用", tk._clip_ok(empty, 1.0) is False)
    check("不存在的文件不可复用", tk._clip_ok(tmp / "nope.mp4", 1.0) is False)
    check("帧数明显不够的判坏（要 5s 只给 1s）", tk._clip_ok(good, 5.0) is False)

    print("\n── _final_ok：成片能不能交付 ──")
    ok, note = tk._final_ok(good, 1.0)
    check("完整成片 ok", ok is True, note)
    check("说明里带帧数", "帧" in note, note)
    ok, note = tk._final_ok(good, 10.0)
    check("画面远短于应有长度 → False", ok is False, note)
    check('说明指出画面只到几秒', "画面只到" in note, note)
    ok, note = tk._final_ok(bad, 1.0)
    check("截断成片 → False", ok is False, note)
    check('说明指出文件读不出来', "读不出来" in note, note)
    ok, note = tk._final_ok(tmp / "nope.mp4", 1.0)
    check("没有成片文件 → False", ok is False, note)
    ok, note = tk._final_ok(good, 0)
    check("不知道应有长度时不冤枉成片", ok is True, note)

    print("\n── 降级：没有 ffprobe 时不把能用的片段全废掉 ──")
    keep_exe = _tk_probe._FFPROBE_EXE
    try:
        _tk_probe._FFPROBE_EXE = ""          # 伪装成"这台机器没装 ffprobe"
        check("没 ffprobe 时 _probe_video 返回 None", tk._probe_video(good) is None)
        check("没 ffprobe 时 _clip_ok 退回「文件在就算」", tk._clip_ok(good, 1.0) is True)
        ok, note = tk._final_ok(good, 1.0)
        check("没 ffprobe 时 _final_ok 返回 None（量不了，不判死）", ok is None, note)
    finally:
        _tk_probe._FFPROBE_EXE = keep_exe

    print("")
    if FAILS:
        print("RESUME UNIT: %d 项失败" % len(FAILS))
        for f in FAILS:
            print("   - " + f)
        return 1
    print("RESUME UNIT: ALL PASS（%d 项通过，0 项失败）" % CHECKS[0])
    return 0


if __name__ == "__main__":
    sys.exit(main())
