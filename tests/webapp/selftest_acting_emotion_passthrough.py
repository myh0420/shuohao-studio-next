#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⑦ 切镜白名单透传自测：表演/情绪层（2026-12-17）

`_fix_cut` 是白名单重建 cut 的地方，历史上漏一个字段就会被单集重切静默抹掉
（rollCall 踩过一次）。本测试锁：
  A. acting/emotion 透传；
  B. 角色真名在表演/情绪里被清掉（视频提示词禁人名）；
  C. 超长被截到 120 字；
  D. 空值不写进 cut（不产生空字段）。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import WEBAPP  # noqa: E402
sys.path.insert(0, str(WEBAPP))

import board as B  # noqa: E402

PASS = 0
FAIL = 0


def check(cond, label):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print("FAIL:", label)


base = {"size": "medium", "camera": "Push In", "characters": ["C01"],
        "frame": "中景，甲站在门口", "shot": "一名男子站在门口"}

out = B._fix_cut({**base, "acting": "喉结动了一下，手指收紧", "emotion": "被叫住，想装作没事"},
                 ["C01"], ["甲"])
check(out.get("acting") == "喉结动了一下，手指收紧", "acting 透传")
check(out.get("emotion") == "被叫住，想装作没事", "emotion 透传")

out2 = B._fix_cut({**base, "acting": "甲的手指收紧", "emotion": "甲想掩饰"}, ["C01"], ["甲"])
check("甲" not in out2.get("acting", ""), "表演层角色名被清掉")
check("甲" not in out2.get("emotion", ""), "情绪层角色名被清掉")

long_acting = "手指" + "收紧" * 100
out3 = B._fix_cut({**base, "acting": long_acting}, ["C01"], ["甲"])
check(len(out3.get("acting", "")) == 120, "超长表演截到 120 字")

out4 = B._fix_cut(dict(base), ["C01"], ["甲"])
check("acting" not in out4 and "emotion" not in out4, "空值不写空字段")

print(f"\n{PASS} 通过 / {FAIL} 失败")
sys.exit(0 if FAIL == 0 else 1)
