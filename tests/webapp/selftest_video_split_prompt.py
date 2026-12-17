#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⑨ 双段提示词的发送选择自测（2026-12-17）

锁两件事：
  A. 关键帧已进参考图（第 1 张）→ 只发运动段，避免「首帧文字 + 首帧图」双份静态信息；
  B. 其他情况（无关键帧 / 非 agnes 族 / 没有双段字段）→ 原样发整段，旧行为零扰动。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import WEBAPP  # noqa: E402
sys.path.insert(0, str(WEBAPP))

from board_video import _pick_split_prompt  # noqa: E402

PASS = 0
FAIL = 0


def check(cond, label):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print("FAIL:", label)


FULL = "整段：画风+走位+首帧+逐镜运动"
SPLIT = {"first_frame": "首帧：第 0 秒定格", "motion": "运动：推镜、台词、音效"}

text, hit = _pick_split_prompt("agnes", True, SPLIT, FULL)
check(hit is True and text == SPLIT["motion"], "关键帧在参考图 → 只发运动段")

text, hit = _pick_split_prompt("agnes", False, SPLIT, FULL)
check(hit is False and text == FULL, "关键帧未进参考图 → 发整段")

text, hit = _pick_split_prompt("h3", True, SPLIT, FULL)
check(hit is False and text == FULL, "非 agnes 族 → 不动提示词")

text, hit = _pick_split_prompt("agnes", True, {}, FULL)
check(hit is False and text == FULL, "旧 run 没有双段字段 → 回落整段")

text, hit = _pick_split_prompt("agnes", True, {"motion": ""}, FULL)
check(hit is False and text == FULL, "运动段为空 → 不拿空串发出去")

text, hit = _pick_split_prompt("agnes", True, None, FULL)
check(hit is False and text == FULL, "split=None 不抛异常")

print(f"\n{PASS} 通过 / {FAIL} 失败")
sys.exit(0 if FAIL == 0 else 1)
