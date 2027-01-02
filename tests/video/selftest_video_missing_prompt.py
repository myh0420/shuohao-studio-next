#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""空 prompt 段不能静默消失（结构合同测试）。

旧逻辑 `if prompt_text:` 没有 else：空 prompt 的段不提交、不记 step、不告警，
任务仍可能是 done。本自测不启动视频生成，只读 AST 锁住：
  [1] generate_videos_for_board 里存在 `if prompt_text` 的 else 分支
  [2] else 分支把段 ID 记进 _empty_prompt_segs，并写“⑨视频·空提示词”warn
  [3] 终态有“⑨视频·交付完整性”步骤，明确 expected / produced / missing

用法：python tests/video/selftest_video_missing_prompt.py
"""
import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # tests/（P187：让 _src 可 import）
from _src import src_of  # noqa: E402  P187：拆包后按碎片拼回原文件文本
from _paths import WEBAPP  # noqa: E402

passed = 0
failed = []


def check(cond, msg, detail=""):
    global passed
    if cond:
        passed += 1
    else:
        failed.append("%s %s" % (msg, detail))


def main():
    tree = ast.parse(src_of("board_video.py"))
    fn = next((n for n in ast.walk(tree)
               if isinstance(n, ast.FunctionDef) and n.name == "generate_videos_for_board"), None)
    check(fn is not None, "找到 generate_videos_for_board")
    if fn is None:
        print("selftest_video_missing_prompt: %d passed, %d failed" % (passed, len(failed)))
        return 1

    prompt_ifs = [n for n in ast.walk(fn)
                  if isinstance(n, ast.If)
                  and isinstance(n.test, ast.Name) and n.test.id == "prompt_text"]
    check(len(prompt_ifs) == 1, "找到 if prompt_text", str(len(prompt_ifs)))
    if prompt_ifs:
        orelse = prompt_ifs[0].orelse
        check(bool(orelse), "prompt_text 有 else 分支")
        names = []
        appends = []
        for node in ast.walk(ast.Module(body=orelse, type_ignores=[])):
            if isinstance(node, ast.Dict):
                for k, v in zip(node.keys, node.values):
                    if isinstance(v, ast.Constant) and isinstance(v.value, str):
                        names.append(v.value)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and node.func.attr == "append" \
                    and isinstance(node.func.value, ast.Name) \
                    and node.func.value.id == "_empty_prompt_segs":
                appends.append(node)
        check(bool(appends), "else 分支记录 _empty_prompt_segs")
        check("⑨视频·空提示词" in names, "else 分支写空提示词 warn", str(names))

    all_names = []
    for node in ast.walk(fn):
        if isinstance(node, ast.Dict):
            for k, v in zip(node.keys, node.values):
                if isinstance(v, ast.Constant) and isinstance(v.value, str):
                    all_names.append(v.value)
    check("⑨视频·交付完整性" in all_names, "终态有交付完整性步骤")

    if failed:
        print("selftest_video_missing_prompt: %d passed, %d failed" % (passed, len(failed)))
        for f in failed:
            print("  ✗ " + f)
        return 1
    print("selftest_video_missing_prompt: %d passed, 0 failed" % passed)
    return 0


if __name__ == "__main__":
    sys.exit(main())