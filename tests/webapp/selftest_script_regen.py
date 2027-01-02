#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P3-4.3 单集 ⑤ 剧本重生自测。

锁住：
  [1] 只改目标集，其它集逐字节保留；
  [2] 旧稿先备份到 script/backups；
  [3] 生成失败落骨架时整份回滚，绝不用骨架覆盖旧稿；
  [4] 目标集不在剧本里 / 缺模型时立即拒绝；
  [5] 不会写 ⑦ 及下游产物。

用法：python tests/webapp/selftest_script_regen.py
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import WEBAPP  # noqa: E402
from _src import src_of  # noqa: E402  P190：jobs.js 已拆 6 个
sys.path.insert(0, str(WEBAPP))

import script_regen as R  # noqa: E402

passed = 0
failed = []


def check(cond, msg, detail=""):
    global passed
    if cond:
        passed += 1
    else:
        failed.append("%s %s" % (msg, detail))


def _read(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def _script(ep2_scene="旧二"):
    return {
        "source": "test",
        "lang": "zh",
        "params": {"charsPerSecond": 4.5, "actionSeconds": 2.5,
                   "tolerance": 0.15, "maxLineChars": 35},
        "episodes": [
            {"ep": 1, "hook": "一", "cliff": "一尾",
             "scenes": [{"sceneId": "S01", "characters": ["C01"], "props": [],
                         "flow": [{"action": "旧一"}]}]},
            {"ep": 2, "hook": "二", "cliff": "二尾",
             "scenes": [{"sceneId": "S01", "characters": ["C01"], "props": [],
                         "flow": [{"action": ep2_scene}]}]},
        ],
    }


def _write_script(base, obj):
    p = base / "script" / "script.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def _setup(base):
    (base / "outline").mkdir(parents=True, exist_ok=True)
    (base / "outline" / "outline.json").write_text('{"episodes":[]}', encoding="utf-8")
    (base / "characters").mkdir(parents=True, exist_ok=True)
    (base / "characters" / "cast.json").write_text('{"characters":[]}', encoding="utf-8")
    (base / "art").mkdir(parents=True, exist_ok=True)
    (base / "art" / "art.json").write_text('{"scenes":[]}', encoding="utf-8")
    _write_script(base, _script())


def main():
    orig = (R._generate_script_agnes, R._fix_script_gates, R._cli_fix, R._script_validate)
    import creative as C
    import llm  # P183：_generate_script_agnes 已走 llm.parallel_map，桩要打在 llm 上
    # P183：原来这里是 `C.parallel_map`。creative.py 拆成 core/outline/script/script_trim
    # 之后，_generate_script_agnes 的真身在 creative_script，它查的是自己模块命名空间里的
    # parallel_map；patch 门面 C 只是换了门面上的副本，桩不生效 → seen 永远是 []（假绿反向：
    # 测试红得莫名其妙）。所以打桩点统一收敛到 llm。
    _orig_pmap = llm.parallel_map
    try:
        with tempfile.TemporaryDirectory(prefix="selftest_script_regen_") as td:
            base = Path(td)

            # 0) _generate_script_agnes(only_eps=[2]) 只把 E02 交给模型，E01 原样搬回。
            _setup(base)
            old = _read(base / "script" / "script.json")
            seen = []

            def fake_pmap(items, fn, conc, should_stop=None):
                seen.append(list(items))
                return [({"ep": int(n), "scenes": [{"sceneId": "S01", "characters": ["C01"],
                                                     "props": [], "flow": [{"action": "新"}]}]}, None)
                        for n in items]

            llm.parallel_map = fake_pmap
            ok, err = C._generate_script_agnes(
                base / "outline" / "outline.json", base / "script" / "script.json",
                {"episode_seconds": 120}, {"profile": "p"}, only_eps=[2])
            check(ok is True and err is None, "only_eps 生成应成功", err)
            check(seen == [[2]], "只应把 E02 交给 parallel_map", seen)
            got = _read(base / "script" / "script.json")
            check(got["episodes"][0] == old["episodes"][0], "E01 必须原样保留")
            check(got["episodes"][1]["scenes"][0]["flow"][0]["action"] == "新", "E02 已更新")

            def fake_ok(outline, script_file, cfg, spec, should_stop=None, only_eps=None):
                s = _read(script_file)
                for e in s["episodes"]:
                    if int(e["ep"]) == int((only_eps or [2])[0]):
                        e["scenes"] = [{"sceneId": "S01", "characters": ["C01"], "props": [],
                                        "flow": [{"action": "新二"}]}]
                Path(script_file).write_text(json.dumps(s, ensure_ascii=False), encoding="utf-8")
                return True, None

            R._generate_script_agnes = fake_ok
            R._fix_script_gates = lambda *a, **k: None
            R._cli_fix = lambda *a, **k: []
            R._script_validate = lambda *a, **k: (True, "")
            steps = []
            notes = []
            ret = R.regen_episode(base, 2, {"x": 1}, {"profile": "p"}, steps, lambda: notes.append(1))
            assert ret["ok"] is True
            new = _read(base / "script" / "script.json")
            check(new["episodes"][0] == old["episodes"][0], "E01 必须逐字段不变")
            check(new["episodes"][1]["scenes"][0]["flow"][0]["action"] == "新二", "E02 已重写")
            check(any((base / "script" / "backups").glob("script-ep02-*.json")), "必须有旧稿备份")
            check(steps and steps[-1]["status"] == "ok", "步骤应记 ok", steps)
            check(notes, "应触发 notify")

            # 2) 目标集落骨架：整份回滚，E02 旧内容不能丢。
            _setup(base)
            old2 = _read(base / "script" / "script.json")

            def fake_fallback(outline, script_file, cfg, spec, should_stop=None, only_eps=None):
                s = _read(script_file)
                for e in s["episodes"]:
                    if int(e["ep"]) == 2:
                        e["_fallback"] = True
                        e["scenes"] = [{"sceneId": "S01", "characters": ["C01"], "props": [],
                                        "flow": [{"action": "骨架"}]}]
                Path(script_file).write_text(json.dumps(s, ensure_ascii=False), encoding="utf-8")
                return True, None

            R._generate_script_agnes = fake_fallback
            steps2 = []
            try:
                R.regen_episode(base, 2, {"x": 1}, {"profile": "p"}, steps2, lambda: None)
                check(False, "骨架必须触发失败")
            except R.ScriptRegenError:
                check(True, "骨架必须触发失败")
            check(_read(base / "script" / "script.json") == old2, "失败必须整份回滚旧稿")
            check(steps2 and steps2[-1]["status"] == "error", "失败步骤应记 error", steps2)

            # 3) 目标集不存在：拒绝，不写文件。
            _setup(base)
            try:
                R.regen_episode(base, 9, {"x": 1}, {"profile": "p"}, [], lambda: None)
                check(False, "不存在的集应拒绝")
            except R.ScriptRegenError:
                check(True, "不存在的集应拒绝")

            # 4) 没模型：拒绝。
            try:
                R.regen_episode(base, 1, {"x": 1}, None, [], lambda: None)
                check(False, "缺模型应拒绝")
            except R.ScriptRegenError:
                check(True, "缺模型应拒绝")

            # 5) 不改下游：只应存在 script/backups，不产生 storyboard 等。
            check(not (base / "storyboard").exists(), "不得写 storyboard")
            check(not (base / "frames").exists(), "不得写 frames")

            # 6) 接线：脚本级 / 单集链路都走同一个 regen_episode，且前端有独立入口。
            srv = (WEBAPP / "server.py").read_text(encoding="utf-8")
            check("from script_regen import regen_episode" in srv, "server 应接 script_regen")
            check("if script_only:" in srv and "单集剧本重生" in srv, "server 应有 script_only 分支")
            check("script_only: true" in (WEBAPP / "static" / "wizard.js").read_text(encoding="utf-8"),
                  "前端应有 script_only 请求")
            check("regenScriptEp" in src_of("static/jobs.js"),
                  "任务详情应有剧本重生按钮")
    finally:
        (R._generate_script_agnes, R._fix_script_gates, R._cli_fix, R._script_validate) = orig
        llm.parallel_map = _orig_pmap

    print("PASS %d" % passed)
    if failed:
        print("FAIL %d" % len(failed))
        for f in failed:
            print(" -", f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())