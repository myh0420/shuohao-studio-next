#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""下游过期 + 交付完整度自测（P1）。

锁住：
  [1] script 比 board 新 → 报分镜过期；
  [2] board 比关键帧 manifest / 段视频新 → 报关键帧/视频过期；
  [3] 交付完整度按 board 预期集/段统计，缺关键帧/段视频/合集都点名；
  [4] 告警步骤同名原位更新，不随 _notify 次数膨胀；
  [5] 产物都更新后，过期步骤自动移除。

用法：python tests/webapp/selftest_artifact_checks.py
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import WEBAPP  # noqa: E402
sys.path.insert(0, str(WEBAPP))

import artifact_checks as A  # noqa: E402

passed = 0
failed = []


def check(cond, msg, detail=""):
    global passed
    if cond:
        passed += 1
    else:
        failed.append("%s %s" % (msg, detail))


def _write(p, data=b"x"):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)


def main():
    with tempfile.TemporaryDirectory(prefix="selftest_artifacts_") as td:
        base = Path(td)
        board = {
            "episodes": [
                {"ep": 1, "segments": [{"id": "E01-01"}, {"id": "E01-02"}]},
                {"ep": 2, "segments": [{"id": "E02-01"}]},
            ]
        }
        _write(base / "storyboard" / "board.json",
               json.dumps(board, ensure_ascii=False).encode("utf-8"))
        _write(base / "script" / "script.json", b"{}")
        _write(base / "frames" / "E01" / "E01-01-c1.png", b"png")
        _write(base / "frames" / "E01" / "E01-02-c1.png", b"png")
        _write(base / "frames" / "E01-01.mp4", b"mp4")
        _write(base / "frames" / "episodes" / "E01.mp4", b"mp4")
        # E02-01 没有关键帧 / 段视频 / 合集

        now = time.time()
        os.utime(base / "storyboard" / "board.json", (now, now))
        os.utime(base / "script" / "script.json", (now + 10, now + 10))
        _write(base / "frames" / "E01" / "manifest.json", b"{}")
        os.utime(base / "frames" / "E01" / "manifest.json", (now - 10, now - 10))
        os.utime(base / "frames" / "E01-01.mp4", (now - 10, now - 10))

        stale = A.collect_staleness(base)
        kinds = {x["kind"] for x in stale}
        check("storyboard" in kinds, "报分镜过期", str(kinds))
        check("keyframes" in kinds, "报关键帧过期", str(kinds))
        check("videos" in kinds, "报视频过期", str(kinds))

        d = A.collect_delivery(base)
        check(d and d["expected_eps"] == 2 and d["expected_segs"] == 3,
              "预期集/段统计", str(d))
        check(d and d["keyframes"] == 2, "关键帧张数", str(d))
        check(d and d["mp4"] == 1 and d["episodes"] == 1, "段视频/合集数", str(d))
        check(d and "E01-02" in d["missing_segs"], "缺段点名", str(d))
        check(d and "E02-01" in d["missing_kf"], "缺关键帧点名", str(d))
        check(d and "E02" in d["missing_eps"], "缺集点名", str(d))
        check(d and d["status"] == "warn", "有缺失时 warn", str(d))

        steps = []
        A.append_run_checks(steps, base, include_delivery=False)
        check(len(steps) == 1 and steps[0]["name"] == A._STALE_STEP,
              "过期步骤写入", str(steps))
        A.append_run_checks(steps, base, include_delivery=False)
        check(len(steps) == 1, "高频调用不膨胀", str(steps))
        A.append_run_checks(steps, base, include_delivery=True)
        check(len(steps) == 2 and steps[1]["name"] == A._DELIVERY_STEP,
              "交付完整度写入", str(steps))
        check("缺 1 集" in steps[1].get("stderr", ""), "缺集提示", str(steps[1]))

        # 所有产物都比 board 新 → 过期步骤应被移除
        later = now + 20
        os.utime(base / "script" / "script.json", (now - 20, now - 20))
        os.utime(base / "frames" / "E01" / "manifest.json", (later, later))
        os.utime(base / "frames" / "E01-01.mp4", (later, later))
        A.append_run_checks(steps, base, include_delivery=True)
        check(all(s.get("name") != A._STALE_STEP for s in steps),
              "过期解除后移除步骤", str(steps))

    if failed:
        print("selftest_artifact_checks: %d passed, %d failed" % (passed, len(failed)))
        for f in failed:
            print("  ✗ " + f)
        return 1
    print("selftest_artifact_checks: %d passed, 0 failed" % passed)
    return 0


if __name__ == "__main__":
    sys.exit(main())