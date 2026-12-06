#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""分步 usage 边界采样自测（P1）。

锁住：Runner 在 Step 结束后把 .usage.jsonl 的增量写进 ctx.usage_by_step，
并刷新 run.json；没有调用时不新增键。

用法：python tests/webapp/selftest_usage_by_step.py
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import WEBAPP  # noqa: E402
sys.path.insert(0, str(WEBAPP))

import pipeline as P  # noqa: E402
import run_manifest as M  # noqa: E402

passed = 0
failed = []


def check(cond, msg, detail=""):
    global passed
    if cond:
        passed += 1
    else:
        failed.append("%s %s" % (msg, detail))


def main():
    with tempfile.TemporaryDirectory(prefix="selftest_usage_step_") as td:
        base = Path(td)
        M.write_initial_manifest(base, cfg={}, job_id="jid-step")
        usage = base / ".usage.jsonl"

        def _work(ctx):
            usage.write_text(json.dumps({
                "kind": "llm", "model": "selftest", "calls": 1,
                "prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7,
            }) + "\n", encoding="utf-8")
            return None

        ctx = P.PipelineContext()
        ctx.output_path = base
        ctx.cfg = {}
        ctx.steps = []
        ctx.errors = []
        ctx.warnings = []
        ctx.usage_by_step = {}
        ctx.is_cancelled = lambda: False
        ctx.notify = lambda: None

        P.Runner([P.Step("⑤剧本", _work, label="⑤剧本")]).run(ctx)
        book = ctx.usage_by_step.get("⑤剧本") or {}
        check(book.get("calls") == 1 and book.get("total_tokens") == 7,
              "分步 usage 增量", str(book))
        d = M.read_manifest(base)
        check(d and d.get("usage_by_step", {}).get("⑤剧本", {}).get("total_tokens") == 7,
              "run.json 回写分步 usage", str(d.get("usage_by_step") if d else None))

    if failed:
        print("selftest_usage_by_step: %d passed, %d failed" % (passed, len(failed)))
        for f in failed:
            print("  ✗ " + f)
        return 1
    print("selftest_usage_by_step: %d passed, 0 failed" % passed)
    return 0


if __name__ == "__main__":
    sys.exit(main())