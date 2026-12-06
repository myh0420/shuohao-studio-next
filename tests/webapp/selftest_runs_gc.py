#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""runs gc 纯函数自测（P1）。

锁住：
  [1] 年龄格式 30d / 12h / 90m / 纯数字；
  [2] 保留最新 N 个；
  [3] 默认跳过 jobs.db 引用的 run；
  [4] --include-referenced 才把引用项放进计划。

用法：python tests/webapp/selftest_runs_gc.py
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import SCRIPTS  # noqa: E402
sys.path.insert(0, str(SCRIPTS))

import runs_gc as G  # noqa: E402

passed = 0
failed = []


def check(cond, msg, detail=""):
    global passed
    if cond:
        passed += 1
    else:
        failed.append("%s %s" % (msg, detail))


def main():
    check(G.parse_age("30d") == 30 * 86400, "30d")
    check(G.parse_age("12h") == 12 * 3600, "12h")
    check(G.parse_age("90m") == 90 * 60, "90m")
    check(G.parse_age("2") == 2 * 86400, "纯数字按天")

    now = time.time()
    items = []
    for i, (name, age_days, refs) in enumerate([
        ("run-new", 1, []),
        ("run-mid", 10, []),
        ("run-old", 40, []),
        ("run-ref", 50, ["jid-1"]),
        ("run-old2", 60, []),
    ]):
        items.append({"path": Path("/tmp") / name, "name": name, "kind": "run",
                      "size": 100, "mtime": now - age_days * 86400,
                      "age_days": age_days, "refs": refs})

    cand = G.select_candidates(items, keep=2, older_than_days=30, now=now)
    names = [x["name"] for x in cand]
    check("run-new" not in names and "run-mid" not in names, "保留最新 2 个", str(names))
    check("run-old" in names and "run-old2" in names, "超过 30 天且未引用入选", str(names))
    check("run-ref" not in names, "默认跳过被引用 run", str(names))

    cand2 = G.select_candidates(items, keep=2, older_than_days=30,
                                include_referenced=True, now=now)
    check("run-ref" in [x["name"] for x in cand2], "显式包含引用项", str(cand2))

    if failed:
        print("selftest_runs_gc: %d passed, %d failed" % (passed, len(failed)))
        for f in failed:
            print("  ✗ " + f)
        return 1
    print("selftest_runs_gc: %d passed, 0 failed" % passed)
    return 0


if __name__ == "__main__":
    sys.exit(main())