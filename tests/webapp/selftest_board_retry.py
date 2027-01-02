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

# P186：board 拆成 webapp/board/ 子包（core/plan/shots/episodes/checks/report/generate）。
# 本测试用 12 处赋值桩跑 _generate_storyboard_agnes —— 桩必须打在**裸名调用它所在的那几个
# 子模块**上，不能打门面：门面上的名字只是 import 时的一份副本，改它改不动子模块里的调用。
# 注意一个名字可能有多份副本：`_ep_cut_count` 定义在 core，却被 episodes（_assemble_episode
# 体内）和 generate 各自 import 一份 —— 两处都得打，否则走了哪条路就用哪份真身。
from board import checks as _bd_checks  # noqa: E402,F401
from board import core as _bd_core  # noqa: E402,F401
from board import episodes as _bd_eps  # noqa: E402,F401
from board import generate as _bd_gen  # noqa: E402
from board import shots as _bd_shots  # noqa: E402,F401

_STUB_MODS = {
    "_shot_recipes_dir": (_bd_gen,),
    "_recipe_assign_enabled": (_bd_gen,),
    "_ep_cut_count": (_bd_gen, _bd_eps),
    "_script_line_beats": (_bd_gen,),
    "_parse_script_beats": (_bd_gen,),
    "_creative_prompt": (_bd_gen,),
    "_assemble_episode": (_bd_gen,),
    "_enrich_agnes_prompts": (_bd_gen,),
    "_merge_staging_blocking": (_bd_gen,),
    "_validate_board": (_bd_gen,),
    "_llm_chat": (_bd_gen,),
    "parallel_map": (_bd_gen,),
}


def _stub(name, value):
    """在所有裸名调用 name 的子模块上一起替换。"""
    for m in _STUB_MODS[name]:
        setattr(m, name, value)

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
    orig = {k: tuple(getattr(m, k) for m in mods) for k, mods in _STUB_MODS.items()}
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

            _stub("_shot_recipes_dir", lambda: None)
            _stub("_recipe_assign_enabled", lambda cfg: False)
            _stub("_script_line_beats", lambda p: {})
            _stub("_parse_script_beats", lambda p: {
                1: {"scenes": [{"sceneId": "S01"}]},
                2: {"scenes": [{"sceneId": "S01"}]},
            })
            _stub("_merge_staging_blocking", lambda *a, **k: None)
            _stub("_ep_cut_count", lambda sbep, avg_sec=10: 2)
            _stub("_creative_prompt", lambda *a, **k: "")
            _stub("_llm_chat", lambda *a, **k: "[]")
            _stub("_assemble_episode", fake_assemble)
            _stub("_enrich_agnes_prompts", lambda *a, **k: None)
            _stub("_validate_board", fake_validate)
            _stub("parallel_map", fake_pmap)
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
        for k, vals in orig.items():
            for m, v in zip(_STUB_MODS[k], vals):
                setattr(m, k, v)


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