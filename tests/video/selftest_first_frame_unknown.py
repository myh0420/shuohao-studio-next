#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⑨ 首帧选择：未检帧 vs 明确失败帧。

背景：单集重切后新段还没跑 ⑩，旧 qc-results.json 里没有新帧名。
旧逻辑把“不在 QC 结果里”当成失败，直接回退文生视频。
本自测锁住：
  [1] keyframe 模式 allow_unknown=True：未检帧放行，明确 fail 仍跳过
  [2] qc_passed 模式 allow_unknown=False：未检帧不放行
  [3] 无 QC 结果 / require_pass=False：仍取第一张
  [4] 整段都 fail：返回 None

用法：python tests/video/selftest_first_frame_unknown.py
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import WEBAPP  # noqa: E402

sys.path.insert(0, str(WEBAPP))

from qc_loop import pick_first_frame  # noqa: E402

passed = 0
failed = []


def check(cond, msg, detail=""):
    global passed
    if cond:
        passed += 1
    else:
        failed.append("%s %s" % (msg, detail))


def main():
    with tempfile.TemporaryDirectory(prefix="selftest_ff_") as td:
        root = Path(td)
        ep = root / "E01"
        ep.mkdir(parents=True)
        c1 = ep / "E01-01-c1.png"
        c2 = ep / "E01-01-c2.png"
        c1.write_bytes(b"a")
        c2.write_bytes(b"b")

        # [1] keyframe 模式：c1 明确 fail，c2 未检 → 放行 c2
        st = {"E01-01-c1.png": {"level": "fail"}}
        got = pick_first_frame(root, "E01-01", st, require_pass=True, allow_unknown=True)
        check(got == str(c2), "未检帧在 keyframe 模式放行", str(got))

        # [2] qc_passed 模式：未检帧不放行 → None
        got = pick_first_frame(root, "E01-01", st, require_pass=True, allow_unknown=False)
        check(got is None, "未检帧在 qc_passed 模式不放行", str(got))

        # [3] 未检帧 + pass 帧：优先第一张未检（allow_unknown）
        st2 = {"E01-01-c2.png": {"level": "pass"}}
        got = pick_first_frame(root, "E01-01", st2, require_pass=True, allow_unknown=True)
        check(got == str(c1), "未检首帧优先于后面的 pass 帧", str(got))

        # [4] 没有 QC 结果：require_pass=False 取第一张
        got = pick_first_frame(root, "E01-01", None, require_pass=False, allow_unknown=True)
        check(got == str(c1), "无 QC 结果取第一张", str(got))

        # [5] 全 fail：返回 None
        st3 = {"E01-01-c1.png": {"level": "fail"}, "E01-01-c2.png": {"level": "error"}}
        got = pick_first_frame(root, "E01-01", st3, require_pass=True, allow_unknown=True)
        check(got is None, "全 fail 返回 None", str(got))

    if failed:
        print("selftest_first_frame_unknown: %d passed, %d failed" % (passed, len(failed)))
        for f in failed:
            print("  ✗ " + f)
        return 1
    print("selftest_first_frame_unknown: %d passed, 0 failed" % passed)
    return 0


if __name__ == "__main__":
    sys.exit(main())