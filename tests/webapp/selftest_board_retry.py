#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P3-4.3 ⑦ 只重切失败集：集号解析自测。

锁住：E01 / E01-01#1 / 第 1 集 三种写法都能定位；未知集被过滤；解析不出返回空，
调用方据此退回全量重切。
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import WEBAPP  # noqa: E402
sys.path.insert(0, str(WEBAPP))

import board as B  # noqa: E402
from board import _failed_eps_from_problems as F  # noqa: E402

passed = 0
failed = []


def check(cond, msg, detail=""):
    global passed
    if cond:
        passed += 1
    else:
        failed.append("%s %s" % (msg, detail))


def _scope_test():
    """用假切镜跑 3 轮循环：第 1 轮全量，第 2 轮只切 E01。"""
    orig = {k: getattr(B, k) for k in (
        "_shot_recipes_dir", "_recipe_assign_enabled", "_script_line_beats",
        "_parse_script_beats", "_merge_staging_blocking", "_ep_cut_count",
        "_creative_prompt", "_llm_chat", "_assemble_episode", "_enrich_agnes_prompts",
        "_validate_board", "parallel_map")}
    try:
        with tempfile.TemporaryDirectory(prefix="selftest_board_retry_") as td:
            base = Path(td)
            (base / "storyboard").mkdir()
            (base / "script").mkdir()
            (base / "outline").mkdir()
            (base / "characters").mkdir()
            (base / "art").mkdir()
            board_path = base / "storyboard" / "board.json"
            board = {"episodes": [
                {"ep": 1, "segments": [{"segId": "old1", "cuts": [{"id": "a"}]}]},
                {"ep": 2, "segments": [{"segId": "old2", "cuts": [{"id": "b"}]}]},
            ]}
            board_path.write_text(json.dumps(board), encoding="utf-8")
            (base / "outline" / "outline.json").write_text('{"episodes":[]}', encoding="utf-8")
            (base / "characters" / "cast.json").write_text('{"characters":[]}', encoding="utf-8")
            (base / "art" / "art.json").write_text('{"scenes":[]}', encoding="utf-8")
            (base / "script" / "script.json").write_text('{"episodes":[]}', encoding="utf-8")

            calls = []
            val = {"n": 0}

            def fake_pmap(items, fn, conc, should_stop=None):
                calls.append([int(x[0]) if isinstance(x, tuple) else int(x) for x in items])
                return [fn(i) for i in items]

            def fake_validate(*a, **k):
                val["n"] += 1
                return ["E01-01#1 缺少 cuts"] if val["n"] == 1 else []

            def fake_assemble(epno, *a, **k):
                return [{"segId": "E%02d-01" % int(epno), "cuts": [{"id": "x"}]}]

            B._shot_recipes_dir = lambda: None
            B._recipe_assign_enabled = lambda cfg: False
            B._script_line_beats = lambda p: {}
            B._parse_script_beats = lambda p: {
                1: {"scenes": [{"sceneId": "S01"}]},
                2: {"scenes": [{"sceneId": "S01"}]},
            }
            B._merge_staging_blocking = lambda *a, **k: None
            B._ep_cut_count = lambda sbep, avg_sec=10: 2
            B._creative_prompt = lambda *a, **k: ""
            B._llm_chat = lambda *a, **k: "[]"
            B._assemble_episode = fake_assemble
            B._enrich_agnes_prompts = lambda *a, **k: None
            B._validate_board = fake_validate
            B.parallel_map = fake_pmap
            steps = []
            B._generate_storyboard_agnes(
                base / "script" / "script.json", base / "outline" / "outline.json",
                base / "characters" / "cast.json", base / "art" / "art.json",
                board_path, {}, {"profile": "p"}, steps, lambda: None, bible="x")
            check(calls == [[1, 2], [1]], "第 2 轮只应切 E01", calls)
            got = json.loads(board_path.read_text(encoding="utf-8"))
            e2 = next(e for e in got["episodes"] if e["ep"] == 2)
            check(e2["segments"][0].get("segId") == "E02-01", "E02 保留第 1 轮结果、未被第 2 轮重写", e2)
    finally:
        for k, v in orig.items():
            setattr(B, k, v)


def main():
    check(F(["E01-01#1 缺少 cuts"], [1, 2, 3]) == {1}, "E01-xx 应解析为 1")
    check(F(["第 2 集时长不足"], [1, 2, 3]) == {2}, "第 N 集 应解析")
    check(F(["E01 ...", "E02 ...", "E09 ..."], [1, 2, 3]) == {1, 2}, "未知集应过滤")
    check(F(["全局校验失败"], [1, 2]) == set(), "解析不出应返回空")
    check(F(["E2"], [2]) == {2}, "短集号应解析")
    _scope_test()
    print("PASS %d" % passed)
    if failed:
        print("FAIL %d" % len(failed))
        for f in failed:
            print(" -", f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())