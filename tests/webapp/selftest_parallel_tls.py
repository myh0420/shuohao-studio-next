#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""parallel_map 线程上下文继承自测。

背景：逐集 LLM 用 ThreadPoolExecutor 并发；worker 线程不会自动继承主线程的
thread-local。结果 run_dir 为空 → usage 不记账；job_id 为空 → run.log 写不进去。
本自测锁住三件事：
  [1] 并发 worker 能读到主线程的 run_dir / job_id
  [2] 并发 worker 里的 note_usage 能落到同一个 .usage.jsonl
  [3] concurrency=1 的串行路径行为不变

用法：python tests/webapp/selftest_parallel_tls.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import WEBAPP  # noqa: E402

sys.path.insert(0, str(WEBAPP))

import job_runtime as J  # noqa: E402
import llm as L  # noqa: E402

passed = 0
failed = []


def check(cond, msg, detail=""):
    global passed
    if cond:
        passed += 1
    else:
        failed.append("%s %s" % (msg, detail))


def main():
    # 先清空，避免受本进程其它测试的 TLS 影响
    J._set_current_run_dir("")
    J._set_current_job(None)

    # [1] 并发 worker 继承上下文
    with tempfile.TemporaryDirectory(prefix="selftest_tls_") as td:
        J._set_current_run_dir(td)
        J._set_current_job("jid-test")
        got = L.parallel_map(
            list(range(8)),
            lambda _i: (J._current_run_dir(), J._current_job_id()),
            4,
        )
        check(len(got) == 8, "并发返回 8 项", str(got))
        check(all(x == (td, "jid-test") for x in got),
              "并发 worker 继承 run_dir/job_id", str(got[:2]))

        # [2] 并发 worker 里真的能记账
        wrote = L.parallel_map(
            [1],
            lambda _i: L._note_usage(
                {"usage": {"total_tokens": 7}},
                model="selftest", kind="llm",
                state_path=os.path.join(J._current_run_dir(), ".usage.jsonl"),
            ),
            1,
        )
        check(bool(wrote and wrote[0]), "worker note_usage 返回记录", str(wrote))
        p = Path(td) / ".usage.jsonl"
        check(p.exists(), "worker 写出 .usage.jsonl", str(p))
        if p.exists():
            rec = json.loads(p.read_text(encoding="utf-8").splitlines()[-1])
            check(rec.get("total_tokens") == 7 and rec.get("kind") == "llm",
                  "usage 行内容正确", str(rec))

    # [3] concurrency=1 串行路径不建线程池，仍能读到当前上下文
    with tempfile.TemporaryDirectory(prefix="selftest_tls_serial_") as td:
        J._set_current_run_dir(td)
        J._set_current_job("jid-serial")
        got = L.parallel_map([1, 2], lambda _i: (J._current_run_dir(), J._current_job_id()), 1)
        check(got == [(td, "jid-serial"), (td, "jid-serial")],
              "串行路径上下文不变", str(got))

    if failed:
        print("selftest_parallel_tls: %d passed, %d failed" % (passed, len(failed)))
        for f in failed:
            print("  ✗ " + f)
        return 1
    print("selftest_parallel_tls: %d passed, 0 failed" % passed)
    return 0


if __name__ == "__main__":
    sys.exit(main())