#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""①大纲生成的输出 token 预算回归自测。

背景（2026-11-27，run-1795759960-e4fe72ca）：10 集大纲写死 max_tokens=8192，
三次 attempt 分别断在 adaptation.keep / beats 中段；`episodes` 排在 JSON 末位
从没轮到，形态校验稳定报「缺 episodes 数组」。根因是输出预算不够，不是 LLM
偶抽风（三次截断点不同但都撞 8192 上限）。

修法两处，本自测逐条锁定：
  1. 抽纯函数 `_outline_token_budget(n)`：≤5 集固定 8192（零副作用），
     每多一集 +1600、封顶 16384（与 _call_agnes_text 默认一致）。
  2. prompt 模板把 episodes 提到 params 之后 / adaptation 之前——即便未来
     再撞上限，关键字段先落地，截掉的只是创作说明。

不调真实 LLM。纯函数直测 + 源码形状锁。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import WEBAPP  # noqa: E402
sys.path.insert(0, str(WEBAPP))

import creative  # noqa: E402

FAILED = []
PASS = 0


def ok(cond, msg):
    global PASS
    if cond:
        PASS += 1
        print("  ✓ " + msg)
    else:
        FAILED.append(msg)
        print("  ✗ " + msg)


print("\n[1] _outline_token_budget 纯函数：按集数放大 + 封顶")
b = creative._outline_token_budget
ok(b(1) == 8192, "1 集 = 8192")
ok(b(5) == 8192, "5 集 = 8192（与旧行为一致，零副作用）")
ok(b(0) == 8192, "0 集回落 8192")
ok(b(-3) == 8192, "负数回落 8192")
ok(b(None) == 8192, "None 回落 8192")
ok(b("oops") == 8192, "非法字符串回落 8192")
ok(b("8") == 12992, "数字字符串按整数解析（8 集 → 8192+3*1600）")
ok(b(6) == 9792, "6 集 = 8192+1600 = 9792")
ok(b(10) == 16192, "10 集 = 8192+5*1600 = 16192（本次事故场景）")
ok(b(11) == 16384, "11 集触顶 = 16384")
ok(b(12) == 16384, "12 集封顶 16384")
ok(b(30) == 16384, "30 集仍封顶 16384")
ok(all(b(n) <= 16384 for n in range(1, 50)), "1~49 集全部不超 16384")
ok(all(b(n) >= 8192 for n in range(1, 50)), "1~49 集全部不低于 8192")
ok(all(b(n) <= b(n + 1) for n in range(0, 49)), "预算随集数单调不减")

print("\n[2] prompt 模板：episodes 必须在 adaptation 之前")
from _src import src_of  # noqa: E402
src = src_of("creative.py")
_start = src.index("def _generate_outline_agnes")
_end = src.index("\ndef ", _start + 10)
fn = src[_start:_end]
i_ep = fn.index('"episodes": [')
i_ad = fn.index('"adaptation": {')
i_ch = fn.index('"characters": [')
i_be = fn.index('"beats": [')
i_pr = fn.index('"props": [')
ok(i_ep < i_ad, "episodes 在 adaptation 之前（截断时关键字段先落地）")
ok(fn.count('"episodes": [') == 1, "模板里只有一个 episodes 块（没重复也没漏）")
ok(i_ad < i_ch < i_be < i_pr, "adaptation < characters < beats < props 顺序未乱")

print("\n[3] 调用处：_llm_chat 用的是动态预算而非写死 8192")
ok("_outline_token_budget(episodes_n)" in fn, "调用处引用纯函数")
call = fn[fn.index("content = llm._llm_chat"):fn.index("outline = _repair_json")]
ok("max_tokens=8192" not in call, "该调用段不再写死 max_tokens=8192")

print("\n[4] prompt 约束：梗概叙述体、禁引号对白（G11 门生成端锁，2026-11-27）")
# run-1795765467-3177050e：E01 synopsis 写了「平安仅说『够了』」，①大纲校验 G11
# 报「第 1 集出现引号」。根因是 prompt 没有叙述体约束。这组断言锁住约束措辞，
# 防止以后改 prompt 时被删回去。
fn2 = fn  # [2] 已截取的 _generate_outline_agnes 函数体
ok("叙述体" in fn2, "prompt 明确要求 synopsis/hook/suspense 用叙述体")
ok("间接转述" in fn2, "prompt 给出台词→转述的改写方向")
ok("G11" in fn2 and "①大纲校验" in fn2, "prompt 点明越界会被 G11 门拦")
# 约束必须落在「要求：」段（对 LLM 生效），而不只是注释里
req = fn2[fn2.index("要求："):] if "要求：" in fn2 else ""
ok("叙述体" in req and "引号" in req, "叙述体/禁引号约束在要求段（LLM 可见）")

print("\n" + "=" * 64)
if FAILED:
    print("大纲 token 预算自测：%d 通过 / %d 失败" % (PASS, len(FAILED)))
    for f in FAILED:
        print("  ✗ " + f)
    sys.exit(1)
print("大纲 token 预算自测：%d 通过 / 0 失败" % PASS)
