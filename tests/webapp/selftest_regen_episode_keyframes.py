#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""单集重跑必须补 ⑧ 关键帧（AST 合同测试）。

⑦ 重切会重排 segment ID，旧帧可能错配；只跑 ⑦→⑨→⑪ 会让 ⑨ 拿旧帧或退化文生视频。
本自测不启动 server，只读 AST 锁住三件事：
  [1] _handle_regen_episode 里确实调用了 _generate_keyframes
  [2] 只重出该集：only_eps=[episode]
  [3] 顺序在 ⑦ _generate_storyboard_agnes 之后、⑨ generate_videos_for_board 之前

用法：python tests/webapp/selftest_regen_episode_keyframes.py
"""
import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import WEBAPP  # noqa: E402

passed = 0
failed = []


def check(cond, msg, detail=""):
    global passed
    if cond:
        passed += 1
    else:
        failed.append("%s %s" % (msg, detail))


def _call_name(node):
    f = node.func
    return f.id if isinstance(f, ast.Name) else (f.attr if isinstance(f, ast.Attribute) else "")


def main():
    src = (WEBAPP / "server.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    fn = next((n for n in ast.walk(tree)
               if isinstance(n, ast.FunctionDef) and n.name == "_handle_regen_episode"), None)
    check(fn is not None, "找到 _handle_regen_episode")
    if fn is None:
        print("selftest_regen_episode_keyframes: %d passed, %d failed" % (passed, len(failed)))
        return 1

    calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call)]
    kf = [c for c in calls if _call_name(c) == "_generate_keyframes"]
    cut = [c for c in calls if _call_name(c) == "_generate_storyboard_agnes"]
    vid = [c for c in calls if _call_name(c) == "generate_videos_for_board"]

    check(len(kf) == 1, "单集重跑调用一次 _generate_keyframes", str(len(kf)))
    check(len(cut) == 1 and len(vid) == 1, "找到 ⑦ / ⑨ 调用", "%d/%d" % (len(cut), len(vid)))

    if kf:
        kw = {k.arg: k.value for k in kf[0].keywords if k.arg}
        only = kw.get("only_eps")
        ok_only = (isinstance(only, ast.List) and len(only.elts) == 1
                   and isinstance(only.elts[0], ast.Name) and only.elts[0].id == "episode")
        check(ok_only, "only_eps=[episode]", ast.dump(only) if only else "missing")
        check("job_id" in kw, "传入 job_id（取消/日志可归属）")

        if cut and vid:
            check(cut[0].lineno < kf[0].lineno < vid[0].lineno,
                  "顺序：⑦ → ⑧ → ⑨",
                  "%d/%d/%d" % (cut[0].lineno, kf[0].lineno, vid[0].lineno))

    if failed:
        print("selftest_regen_episode_keyframes: %d passed, %d failed" % (passed, len(failed)))
        for f in failed:
            print("  ✗ " + f)
        return 1
    print("selftest_regen_episode_keyframes: %d passed, 0 failed" % passed)
    return 0


if __name__ == "__main__":
    sys.exit(main())