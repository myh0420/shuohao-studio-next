#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⑤剧本节拍卫生自测：整场去重 / 补拍去重 / 单场超拍拆分。

背景（2026-11-28，run-1795759960-e4fe72ca）：
  1. **非相邻整拍重复**：EP2 第 1 场 10 拍里 2 拍是前文的原文复制，EP10 一整场
     32 拍里 8 拍是复制（动作+台词成对抄回来）。原来的去重只认「相邻完全相同」，
     隔几拍再抄一遍管不到。
  2. **单场压并**：EP10 只有 1 场 32 拍，把大纲里的四处地点压进同一个置景
     （嘉誉办公室被带走的角色出现在档案科）。提示词写了「单场 20 拍以上不算合格」，
     模型不照做 → 代码里做结构性拆场（只切 flow、sceneId 不变，估时零变化）。

不调 LLM、不碰真实 run，全部纯函数级断言。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import WEBAPP  # noqa: E402
sys.path.insert(0, str(WEBAPP))

import creative_flow as creative  # noqa: E402
import creative as _creative_main  # noqa: E402
from _src import src_of  # noqa: E402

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

print("[1] _beat_key：动作按原文、长台词按「人+词」、短台词不参与去重")
eq(creative._beat_key(A("他抬头看向窗外")), ("a", "他抬头看向窗外"), "动作拍指纹")
eq(creative._beat_key(L("C01", "卷宗被人调走了，连盒子都是空的")),
   ("l", "C01", "卷宗被人调走了，连盒子都是空的"), "长台词指纹")
eq(creative._beat_key(L("C01", "……")), None, "省略号不参与去重（沉默是节奏）")
eq(creative._beat_key(L("C01", "嗯。")), None, "短应答不参与去重")
eq(creative._beat_key({"delivery": "低头"}), None, "空拍指纹为 None")
eq(creative._beat_key(None), None, "非 dict 不崩")

print("[2] dedupe_scene_flow：同场完全重复只留第一处（相邻 + 隔几拍）")
flow = [
    A("陆沉快步走到档案架前，手指颤抖地抽出文件夹"),
    L("C01", "怎么会……一页都没留？"),
    A("陆沉猛地拉开抽屉，里面只有一个空的纸质档案盒"),
    L("C01", "位置。"),
    A("陆沉快步走到档案架前，手指颤抖地抽出文件夹"),   # 隔 3 拍复述
    L("C01", "盒。"),
    A("陆沉猛地拉开抽屉，里面只有一个空的纸质档案盒"),  # 隔 4 拍复述
]
out = creative.dedupe_scene_flow(flow)
eq(len(out), 5, "7 拍去掉 2 拍复述")
ok([b.get("action") for b in out].count("陆沉快步走到档案架前，手指颤抖地抽出文件夹") == 1,
   "复述的动作只剩一处")
eq(len(creative.dedupe_scene_flow([A("雨落。"), A("雨落。"), A("雨落。")])), 1,
   "相邻完全重复仍只留一个（原行为不退化）")
eq(len(creative.dedupe_scene_flow([L("C01", "……"), L("C01", "……"), L("C01", "……")])), 3,
   "短台词重复保留（不去改戏）")
eq(len(creative.dedupe_scene_flow([L("C01", "你早就知道了，对不对"), L("C02", "你早就知道了，对不对")])), 2,
   "同词不同人各自保留")
eq(len(creative.dedupe_scene_flow([
    {"speaker": "C01", "line": "你早就知道了，对不对", "delivery": "低声"},
    {"speaker": "C01", "line": "你早就知道了，对不对", "delivery": "咬牙"},
])), 1, "同词同人换表演提示仍算复述")
eq(creative.dedupe_scene_flow([]), [], "空 flow 不崩")
eq(creative.dedupe_scene_flow(None), None, "None 原样返回")

print("[3] merge_new_beats：补拍里复述已有内容的拍要丢掉")
existing = [A("陆沉快步走到档案架前，手指颤抖地抽出文件夹"),
            L("C01", "怎么会……一页都没留？")]
incoming = [
    A("陆沉快步走到档案架前，手指颤抖地抽出文件夹"),   # 抄已有
    L("C01", "位置。"),                                # 新短台词，留
    L("C01", "怎么会……一页都没留？"),                  # 抄已有台词
    A("陆沉把空盒倒扣在桌面，纸屑落了一地"),            # 新动作，留
    A("陆沉把空盒倒扣在桌面，纸屑落了一地"),            # 本批内自重复
]
kept, dropped = creative.merge_new_beats(existing, incoming)
eq(dropped, 3, "丢掉 2 处复述 + 1 处批内自重复")
eq(len(kept), 2, "只留 2 拍新内容")
eq([b.get("action") or b.get("line") for b in kept], ["位置。", "陆沉把空盒倒扣在桌面，纸屑落了一地"],
   "留下的顺序与内容不变")
kept2, dropped2 = creative.merge_new_beats(existing, [L("C01", "……"), L("C01", "……")])
eq((len(kept2), dropped2), (2, 0), "短台词重复不丢（沉默/应答是节奏）")

print("[4] split_oversize_scenes：单场超 20 拍拆成多个同 sceneId 的连续场")
beats = [A(f"第{i}个画面动作，摄影机跟随人物移动") for i in range(1, 33)]
ep = {"ep": 10, "hookBeat": [1, 3], "scenes": [{
    "sceneId": "S01", "lighting": "傍晚", "characters": ["C01", "C08"], "props": ["P04"],
    "flow": list(beats),
}]}
hook_beat = ep["scenes"][0]["flow"][2]
n = creative.split_oversize_scenes(ep)
eq(n, 1, "32 拍拆出 1 个新场次")
eq(len(ep["scenes"]), 2, "变成 2 场")
ok(all(sc["sceneId"] == "S01" for sc in ep["scenes"]), "拆出的场次 sceneId 不变（美术锚点不动）")
ok(all(sc["lighting"] == "傍晚" and sc["characters"] == ["C01", "C08"] and sc["props"] == ["P04"]
       for sc in ep["scenes"]), "场次级字段（光照/人物/道具）原样复制")
eq(sum(len(sc["flow"]) for sc in ep["scenes"]), 32, "总拍数不变（估时不受影响）")
ok(all(len(sc["flow"]) <= 20 for sc in ep["scenes"]), "每场都不超过 20 拍")
ok([b for sc in ep["scenes"] for b in sc["flow"]] == beats, "节拍顺序与内容原样")
ok(all(any("action" in b for b in sc["flow"]) for sc in ep["scenes"]), "每场都有动作拍")
creative.remap_hook_beat(ep, hook_beat)
ok(ep["scenes"][ep["hookBeat"][0] - 1]["flow"][ep["hookBeat"][1] - 1] is hook_beat,
   "hookBeat 拆场后仍指向原来那一拍")

ep20 = {"scenes": [{"sceneId": "S01", "flow": list(beats[:20])}]}
eq(creative.split_oversize_scenes(ep20), 0, "20 拍（刚好到上限）不拆")
eq(len(ep20["scenes"][0]["flow"]), 20, "不拆时 flow 原样")

print("[5] split_oversize_scenes：头/尾纯台词段并回去（has-action 门不能红）")
dlg = [L("C01", f"这是第{i}句台词，长度足够参与指纹计算") for i in range(1, 22)]
acts = [A(f"第{i}个画面动作，摄影机跟随人物移动") for i in range(1, 22)]
ep2 = {"scenes": [{"sceneId": "S03", "characters": ["C01"], "flow": dlg + acts}]}
creative.split_oversize_scenes(ep2)
ok(len(ep2["scenes"]) >= 2, "42 拍确实被拆开")
ok(all(any("action" in b for b in sc["flow"]) for sc in ep2["scenes"]),
   "拆完每段都有动作拍（纯台词段已并回）")
flat = [b for sc in ep2["scenes"] for b in sc["flow"]]
ok(len(flat) == len(dlg + acts)
   and all(flat[i] is (dlg + acts)[i] for i in range(len(flat))),
   "拆分不动顺序与内容（按对象身份逐个对齐）")

print("[6] 源码形状：三处调用点都接上了")
# P183：creative.py 拆成 core/outline/script/script_trim 5 个文件后，读 __file__ 只剩门面
# （100 行），下面要找的 _generate_script_agnes / _fix_script_gates / _extend_script_agnes
# 的函数体分别在 creative_script 与 creative_script_trim 里。改走 src_of 读碎片拼接，
# 顺序按 _src.FRAGMENTS 登记的原文件先后，所以「A 在 B 之前」这类断言仍然成立。
src = src_of("creative.py")
clean_start = src.index("def _generate_script_agnes")
clean = src[clean_start: src.index("\ndef ", clean_start + 10)]
ok("dedupe_scene_flow(flow)" in clean, "填充端用整场去重（不再是相邻窗口）")
ok("split_oversize_scenes(ep_obj)" in clean, "填充端拆超拍场次")
ok("remap_hook_beat(ep_obj, _raw_hb_beat)" in clean, "去重后 hookBeat 按对象拨回（防拍号前移错位）")
ok("remap_hook_beat(ep_obj, _hb_beat)" in clean, "拆场后 hookBeat 认领跟着走")
fix_start = src.index("def _fix_script_gates")
fix = src[fix_start: src.index("\ndef ", fix_start + 10)]
ok("split_oversize_scenes(_ep)" in fix, "fix-gates 里也兜一次（各中间步骤后结构一致）")
ext_start = src.index("def _extend_script_agnes")
ext = src[ext_start: src.find("\ndef ", ext_start + 10) if src.find("\ndef ", ext_start + 10) != -1 else len(src)]
ok("merge_new_beats(tgt_scene[\"flow\"], flow)" in ext, "补拍合并走 merge_new_beats")
ok("dup_dropped" in ext and "丢弃" in ext, "丢弃数写进步骤日志")

print("[7] 提示词锁定：一场一地点 / crowdPlan 地点必须进 sceneIds")
gen_start = src.index("3c. 本集至少 3 个 scene")
gen_seg = src[gen_start: gen_start + 1200]
ok("一场只写一个地点、一个时间" in gen_seg, "④剧本提示词要求「一场一地点」")
ok("换地点" in gen_seg and "必须另起一场" in gen_seg, "换地点必须另起一场")
out_start = src.index("crowdPlan 里写到的每个地点")
ok("必须同时出现在这一集的 sceneIds 里" in src[out_start: out_start + 400],
   "①大纲提示词要求 crowdPlan 地点进 sceneIds")

print("\n" + "=" * 64)
if FAILED:
    print("⑤剧本节拍卫生自测：%d 通过 / %d 失败" % (PASS, len(FAILED)))
    for m in FAILED:
        print("  ✗ " + m)
    sys.exit(1)
print("⑤剧本节拍卫生自测：%d 通过 / 0 失败" % PASS)
