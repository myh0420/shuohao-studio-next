# -*- coding: utf-8 -*-
"""自测：从「整体语法坏掉」的 LLM JSON 里抢救出完整可解析的场次。

背景（2026-11-17 深夜实锤）
--------------------------
《门没锁》第 8 集连续 5 次生成失败（主轮 3 次 + 抢救轮 2 次），原因都是
「JSON 不可用（正文 4172 字）」——模型**确实产出了内容**，只是整体语法坏掉
（少一个逗号 / 字符串里有未转义引号 / 中间某处截断），
`_repair_json` 的围栏/注释/尾逗号/全角/截断补齐都救不回，
于是整集退化成 4 拍骨架（估 10s，目标 90s），时长门必然红。

但坏掉的 JSON 里面往往**嵌着几个完整可解析的场次对象**——
只差最外层一个逗号或一个引号。整份丢弃太浪费。

生产实现在 ``webapp/text_utils.py``：
- ``rescue_scenes_from_broken_json(text)`` 逐个定位场次对象、按括号配对截出
  候选片段再单独解析，最后**按 sceneId 合并**同名片段。
- ``_merge_same_scene(scenes)`` 把同名 sceneId 的片段拼成一场、flow 顺次拼接、
  完全相同的 flow 只留一次。

⚠ **本文件直接 import 生产实现，不允许再内联拷贝**——
2026-11-17 就因为内联了一份旧版拷贝（去重键用 len(flow)、没有合并），
导致自测报「合并失败」，而生产代码其实是好的。拷贝必然漂移，别再拷。

跑法：``python scripts/selftest_rescue_broken_json.py``
"""
import json
import os
import sys

from pathlib import Path
# 统一路径锚点：tests/_paths.py 按标志文件向根，测试挪到更深层级也不会断。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, SCRIPTS as HERE, WEBAPP  # noqa: E402
sys.path.insert(0, os.path.abspath(WEBAPP))

from text_utils import (  # noqa: E402
    rescue_scenes_from_broken_json,
    _merge_same_scene,
    _balanced_json_slice,
)

FAILS = []
OKS = []


def check(name, cond, detail=""):
    if cond:
        OKS.append(name)
        print("  ✓ %s" % name)
    else:
        FAILS.append(name)
        print("  ✗ %s%s" % (name, ("  —— " + detail) if detail else ""))


def main():
    print("=" * 62)
    print("坏 JSON 抢救器自测")
    print("=" * 62)

    # ── [0] 测的必须是生产实现，不能是内联拷贝 ─────────────────────
    print("\n[0] 测试对象")
    check("rescue_scenes_from_broken_json 来自生产模块 text_utils",
          rescue_scenes_from_broken_json.__module__ == "text_utils",
          rescue_scenes_from_broken_json.__module__)

    # ── [1] 典型坏法：scenes 数组里少一个逗号 ─────────────────────
    print("\n[1] 数组内少逗号（最常见的坏法）")
    good_s1 = {"sceneId": "S01", "characters": ["C01"],
               "flow": [{"action": "陆沉推开门"}]}
    good_s2 = {"sceneId": "S02", "characters": ["C01"],
               "flow": [{"action": "走廊空无一人"}]}
    broken = ('{"ep": 8, "scenes": ['
              + json.dumps(good_s1, ensure_ascii=False)
              + ' '                      # ← 少一个逗号
              + json.dumps(good_s2, ensure_ascii=False)
              + '], "hookBeat": [1, 1]}')
    got = rescue_scenes_from_broken_json(broken)
    check("救回 2 个场次", len(got) == 2, "实际 %d" % len(got))
    check("场次 id 正确", [g.get("sceneId") for g in got] == ["S01", "S02"],
          str([g.get("sceneId") for g in got]))
    check("场次内容完整", got and got[0].get("flow") and got[0]["flow"][0].get("action") == "陆沉推开门")

    # ── [2] 字符串里有未转义引号 ───────────────────────────────────
    print("\n[2] 字符串里出现未转义引号")
    broken2 = ('{"ep": 8, "scenes": [{"sceneId": "S01", "flow": [{"action": "他说「走」"}]},'
               ' {"sceneId": "S02", "flow": [{"action": "屏幕显示"加载中""}]}]}')
    got2 = rescue_scenes_from_broken_json(broken2)
    check("至少救回 1 个场次", len(got2) >= 1, "实际 %d" % len(got2))
    check("救回的是 S01（完好那个）",
          any(g.get("sceneId") == "S01" for g in got2),
          str([g.get("sceneId") for g in got2]))

    # ── [3] 尾部截断：最后一个场次不完整 ───────────────────────────
    print("\n[3] 尾部截断（最后一个场次被 max_tokens 切断）")
    truncated = ('{"ep": 8, "scenes": ['
                 + json.dumps(good_s1, ensure_ascii=False) + ','
                 + json.dumps(good_s2, ensure_ascii=False)[:-30])
    got3 = rescue_scenes_from_broken_json(truncated)
    check("救回完好的 S01", any(g.get("sceneId") == "S01" for g in got3),
          str([g.get("sceneId") for g in got3]))

    # ── [4] 完全正常的 JSON 不该被误改 ─────────────────────────────
    print("\n[4] 正常文本不误伤")
    normal = json.dumps({"ep": 8, "scenes": [good_s1, good_s2]}, ensure_ascii=False)
    got4 = rescue_scenes_from_broken_json(normal)
    check("正常 JSON 也能解析出 2 个场次", len(got4) == 2, "实际 %d" % len(got4))

    # ── [5] 空/无场景输入不炸 ─────────────────────────────────────
    print("\n[5] 边界输入")
    check("空串返回 []", rescue_scenes_from_broken_json("") == [])
    check("None 返回 []", rescue_scenes_from_broken_json(None) == [])
    check("非字符串返回 []", rescue_scenes_from_broken_json(123) == [])
    check("没有场景返回 []", rescue_scenes_from_broken_json('{"ep":8}') == [])

    # ── [6] 同一场被切成多段 → 必须合并成一场 ───────────────────────
    # 真实故障：《门没锁》第 5 集抢救后变成 **33 场**（同一 sceneId 重复十几次），
    # 下游美术锚点、时长估时全乱。合并后语义才对：本就是同一场，只是被切碎了。
    print("\n[6] 同名 sceneId 的片段合并成一场")
    p1 = {"sceneId": "S01", "characters": ["C01"], "flow": [{"action": "A"}]}
    p2 = {"sceneId": "S01", "characters": ["C01"], "flow": [{"action": "B"}]}
    p3 = {"sceneId": "S01", "characters": ["C01"], "flow": [{"action": "A"}]}   # 真重复
    p4 = {"sceneId": "S02", "characters": ["C01"], "flow": [{"action": "C"}]}
    frag = "{\"scenes\": [" + " ".join(
        json.dumps(x, ensure_ascii=False) for x in (p1, p2, p3, p4)) + "]}"
    merged = rescue_scenes_from_broken_json(frag)
    check("同名片段合并成 1 场", len(merged) == 2, "实际 %d 场" % len(merged))
    check("场次 id 为 S01/S02",
          [m.get("sceneId") for m in merged] == ["S01", "S02"],
          str([m.get("sceneId") for m in merged]))
    check("S01 的 flow 拼成 2 拍（A、B）",
          merged and [b.get("action") for b in merged[0]["flow"]] == ["A", "B"],
          str([b.get("action") for b in (merged[0]["flow"] if merged else [])]))
    check("完全相同的 flow 只留一次（真重复被去重）",
          merged and len(merged[0]["flow"]) == 2,
          str(len(merged[0]["flow"]) if merged else 0))

    # ── [7] 合并器直接单测 ─────────────────────────────────────────
    print("\n[7] _merge_same_scene 直接单测")
    mm = _merge_same_scene([
        {"sceneId": "S01", "characters": ["C01"], "flow": [{"action": "A"}]},
        {"sceneId": "S01", "characters": [], "flow": [{"action": "B"}]},
        {"sceneId": "S01", "characters": ["C02"], "flow": [{"action": "A"}]},
        {"sceneId": "S02", "flow": [{"action": "C"}]},
    ])
    check("合并成 2 场", len(mm) == 2, "实际 %d" % len(mm))
    check("S01 flow = A、B", [b.get("action") for b in mm[0]["flow"]] == ["A", "B"],
          str([b.get("action") for b in mm[0]["flow"]]))
    check("scene 级字段取第一个非空值",
          mm[0].get("characters") == ["C01"], str(mm[0].get("characters")))
    check("场次顺序按首次出现", [m.get("sceneId") for m in mm] == ["S01", "S02"],
          str([m.get("sceneId") for m in mm]))
    check("无 sceneId 的片段被丢弃",
          _merge_same_scene([{"flow": [{"action": "X"}]}]) == [])

    # ── [8] '{ "sceneId": ...' 空格变体也要能救 ─────────────────────
    print("\n[8] 空格变体 '{ \"sceneId\": ...'")
    spaced = '{"ep": 8, "scenes": [{ "sceneId": "S01", "flow": [{"action": "陆沉推门"}]} ]}'
    got8 = rescue_scenes_from_broken_json(spaced)
    check("救回 1 个场次", len(got8) == 1, "实际 %d" % len(got8))
    check("内容完整",
          got8 and got8[0]["flow"][0].get("action") == "陆沉推门")

    # ── [9] 与 text_utils 的既有修复能力互补 ───────────────────────
    print("\n[9] 与 _repair_json 互补（整体能修好时不该重复劳动）")
    from text_utils import _repair_json
    # ⚠ 变量别叫 `ok`——它会把上面的断言函数 check/ok 顶掉，后面全部调用失败
    _ok_json = json.dumps({"ep": 8, "scenes": [good_s1]}, ensure_ascii=False)
    parsed = _repair_json(_ok_json)
    check("_repair_json 能直接解析完整 JSON", isinstance(parsed, dict) and parsed.get("ep") == 8)

    # ── [10] 括号配对器单测 ────────────────────────────────────────
    print("\n[10] _balanced_json_slice")
    check("字符串里的花括号不干扰配对",
          _balanced_json_slice('{"a":"}","b":{"c":1}}', 0) == '{"a":"}","b":{"c":1}}')
    check("截不到闭合时返回 None",
          _balanced_json_slice('{"a":1', 0) is None)
    check("非 '{' 起点返回 None",
          _balanced_json_slice('abc', 0) is None)

    # ── [11] 未转义的内层引号（2026-11-18 真实故障）────────────────
    # 《门没锁》第 5 集：模型在中文句子内部直接用了英文双引号且没转义：
    #   "cliff": "陆沉问出"他是不是左撇子"，话未落…"
    # → 整份 JSON 语法坏掉 → _repair_json 的围栏/注释/尾逗号/全角/括号对齐全救不回
    # → 抢救也被同一套引号边界带偏（3 个场次只救回 1 个）→ 整集判「疑似被截断」。
    print("\n[11] 未转义的内层引号（LLM 在中文里直接用英文引号）")
    from text_utils import _escape_inner_quotes
    _inner = ('{"ep": 5, "cliff": "陆沉问出"他是不是左撇子"，话未落",'
              ' "scenes": [{"sceneId": "S03", "flow": [{"action": "A"}]}]}')
    _fixed = _repair_json(_inner)
    check("内层引号修好后能整体解析", isinstance(_fixed, dict))
    check("引号原样保留在值里", isinstance(_fixed, dict)
          and _fixed.get("cliff") == '陆沉问出"他是不是左撇子"，话未落',
       "引号原样保留在值里（实际 %r）" % (_fixed.get("cliff") if isinstance(_fixed, dict) else None))
    _valid = '{"a": "b", "c": [1, 2], "d": "e"}'
    check("合法 JSON 不被改动（恒等变换）", _escape_inner_quotes(_valid) == _valid)
    check("内容里的两个引号都被转义",
          _escape_inner_quotes('{"a": "他问："谁走了？""}').count('\\"') == 2,
       "内容里的两个引号都被转义")
    # 模型在 JSON 后面追加「自检：」清单 —— 括号配对取块，不能被清单里的符号带偏
    _tail = _repair_json('{"ep": 1, "scenes": []}\n```\n\n**自检：**\n- 节拍 36 ✓')
    check("JSON 后面的自检清单被忽略", isinstance(_tail, dict) and _tail.get("ep") == 1)

    print("\n" + "=" * 62)
    if FAILS:
        print("✗ 失败 %d 项 / 共 %d 项" % (len(FAILS), len(FAILS) + len(OKS)))
        for f in FAILS:
            print("   - %s" % f)
        return 1
    print("✓ 全部通过（%d 项）" % len(OKS))
    return 0


if __name__ == "__main__":
    sys.exit(main())
