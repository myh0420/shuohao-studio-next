#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⑤剧本「本场人物补登记」归属自测：这件活归 JS 的 fix-flow-cast，不归 Python 裸扫。

背景（2026-11-28，run-1795759960-e4fe72ca 第 6 集 S01）：
  门报「赵凯不在本场人物 C01/C07 里」——是**真串味**（人物理走进档案科走廊），
  根因是剧本把他写进动作却漏登记进本场 characters。`_sync_scene_characters` 里
  那段「扫正文名字 → 补 ID」看着正好能治，但它是**裸子串匹配**：
    · 没有句位判定（两字名在句中也会命中：「报出林玥公寓地址」）
    · 没有媒体语境豁免（「屏幕亮着赵凯两个字」）
    · 还扫 line/delivery（台词里提到的人不等于在场：「你们问周成」）
  实测在真实剧本上会多补 13 个不在场角色 → 生图把这些人画进不该出现的镜头。
  所以生产链路只做 speaker 同步，名字判定统一交给 skills/novel-script 的
  flow-cast / fix-flow-cast（句位 + 媒体 + 粘连 + 本集 characterIds）。

不调 LLM、不碰真实 run；临时文件落在 output/_tests/（gitignore）。
"""
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, WEBAPP  # noqa: E402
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


def eq(actual, expected, msg):
    ok(actual == expected, f"{msg}（期望 {expected!r}，实际 {actual!r}）")


A = lambda t: {"action": t}                                    # noqa: E731 动作拍
L = lambda sp, t: {"speaker": sp, "line": t}                    # noqa: E731 台词拍

TMP = ROOT / "output" / "_tests" / "cast_reg"
TMP.mkdir(parents=True, exist_ok=True)

OUTLINE = {
    "characters": [
        {"id": "C01", "name": "陆沉"},
        {"id": "C02", "name": "苏晓"},
        {"id": "C05", "name": "林玥"},
        {"id": "C06", "name": "周成"},
    ]
}
OUTLINE_FILE = TMP / "outline.json"
OUTLINE_FILE.write_text(json.dumps(OUTLINE, ensure_ascii=False), encoding="utf-8")


def mk_script():
    """一场三人：C01 在场且有台词，C02 只在台词里被提到，C03 只在动作里被提到（易误判）。"""
    return {
        "episodes": [{
            "ep": 1,
            "hookBeat": [1, 1],
            "scenes": [{
                "sceneId": "S01",
                "characters": ["C01"],
                "flow": [
                    L("C01", "苏晓说有线索。"),
                    A("陆沉报出林玥公寓地址。"),
                    A("周成在走廊尽头迎面走来。"),
                ],
            }],
        }]
    }


print("[1] 生产调用形态：_fix_script_gates 只做 speaker 同步，不接 outline")
from _src import src_of  # noqa: E402
src = src_of("creative.py")
fix_start = src.index("def _fix_script_gates(")
fix_seg = src[fix_start: fix_start + 2500]
ok("_sync_scene_characters(script)" in fix_seg, "调用形态是 _sync_scene_characters(script)")
_calls = [ln for ln in src.splitlines()
          if "_sync_scene_characters(" in ln and not ln.lstrip().startswith("def ")]
ok(_calls and all("," not in ln.split("_sync_scene_characters(")[1].split(")")[0] for ln in _calls),
   "所有调用点都只传 script，没有把 outline 接进来（%d 处）" % len(_calls))
ok("fix-flow-cast" in src, "注释指明了权威实现是 fix-flow-cast")

print("[2] speaker 不在本场人物 → 补（这是它唯一的职责）")
s = mk_script()
s["episodes"][0]["scenes"][0]["flow"].append(L("C02", "我查到了。"))
n = creative._sync_scene_characters(s)
eq(n, 1, "只补 1 个（C02，有台词的说话人）")
eq(s["episodes"][0]["scenes"][0]["characters"], ["C01", "C02"], "C02 补进本场人物")

print("[3] 台词里提到的人不补：人不在场，补进去生图就画错人")
s = mk_script()
creative._sync_scene_characters(s)
chars = s["episodes"][0]["scenes"][0]["characters"]
ok("C05" not in chars, "「报出林玥公寓地址」不把 C05 补进来（句位/语境没判定）")
ok("C06" not in chars, "「周成迎面走来」也不补（这项归 fix-flow-cast 判断）")

print("[4] 危害证据：一旦接上 outline，裸子串扫描会误登记 3 个")
s = mk_script()
n = creative._sync_scene_characters(s, str(OUTLINE_FILE), None)
chars = s["episodes"][0]["scenes"][0]["characters"]
ok(n >= 3, f"裸扫会补 {n} 个（≥3 才说明确有误登记风险）")
ok("C02" in chars, "台词里被提到的 C02 被误登记（人不在场）")
ok("C05" in chars and "C06" in chars, "句中出现的 C05/C06 也被误登记")
ok(len(chars) > 1, "本场人物被撑大 → 下游分镜/生图会多出角色")

print("[5] 授权路径仍在：fix-flow-cast 会补「本集角色漏登记」")
js = (ROOT / "skills" / "novel-script" / "scripts" / "novel-script.mjs").read_text(encoding="utf-8")
ok("episodeCharSet" in js and "补登记" in js, "JS 修复端有「补登记本集角色」分支")
ok("inMediaContext" in js, "JS 侧带媒体语境豁免（Python 裸扫没有）")

shutil.rmtree(TMP, ignore_errors=True)

print("\n" + "=" * 64)
if FAILED:
    print("⑤剧本本场人物补登记自测：%d 通过 / %d 失败" % (PASS, len(FAILED)))
    for m in FAILED:
        print("  ✗ " + m)
    sys.exit(1)
print("⑤剧本本场人物补登记自测：%d 通过 / 0 失败" % PASS)
