#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""④美术填充：题材分流 + 占位资产识别自测（2026-11-28 站位 items-read 门根因）。

run-1795759960-e4fe72ca 的 S03 街边咖啡馆 / S05 嘉誉会客会议室：都市现实悬疑题材，
但填充提示词写死「绝不能出现现代建筑、必须用飞檐斗拱青瓦」→ 模型拒绝输出 JSON
（art/fill-fail-S03/S05-attempt*.txt 里写着「要求自相矛盾」）→ fix-gates 塞进
Anchor 1/2/3 + 通用提示词 → ⑥站位只认出 3 件，items-read 门（4–20）必挂。

纯函数级断言，不调 LLM、不碰真实 run 的写权限。
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, WEBAPP  # noqa: E402
sys.path.insert(0, str(WEBAPP))

import creative_art as creative  # noqa: E402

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


print("[1] 题材判定：bible 自带 is_ancient_cn，老数据按题材名兜底")
ok(creative._is_period_art({"is_ancient_cn": True, "genre": "仙侠"}), "古装题材判定为真")
ok(not creative._is_period_art({"is_ancient_cn": False, "genre": "都市现实悬疑"}), "都市题材判定为假")
ok(creative._is_period_art({"genre": "古风仙侠"}), "无 is_ancient_cn 时按题材名兜底")
ok(not creative._is_period_art({"genre": "都市悬疑", "era": "当代"}), "兜底不会把都市误判成古装")
ok(not creative._is_period_art(None), " bible 为空时安全返回 False")

print("[2] 风格约束按题材分流（治本：不再给都市题材塞仙侠禁令）")
modern_neg, modern_hard = creative._art_style_rules({"genre": "都市现实悬疑", "is_ancient_cn": False})
period_neg, period_hard = creative._art_style_rules({"genre": "仙侠", "is_ancient_cn": True})
ok("modern buildings" not in modern_neg and "cars" not in modern_neg, "都市 negativePrompt 不再禁现代元素")
ok("people" in modern_neg and "human" in modern_neg, "都市 negativePrompt 仍禁人")
ok("当代现实语汇" in modern_hard and "不能写飞檐" in modern_hard, "都市要求当代语汇、明禁古建词")
ok("modern buildings" in period_neg and "中式古建语汇" in period_hard, "古装保留原有禁令")

print("[3] 占位资产识别（治本：固定化占位不能再被当成「已填好」跳过）")
ok(creative._art_scene_is_placeholder({"summary": "（自动补登，待美术细化）",
                                       "anchors": [{"name": "真锚点"}]}), "summary 占位算占位")
ok(creative._art_scene_is_placeholder({"summary": "街边咖啡馆",
                                       "anchors": [{"name": "Anchor 1"}, {"name": "Anchor 2"},
                                                   {"name": "Anchor 3"}]}), "Anchor 1/2/3 算占位")
ok(not creative._art_scene_is_placeholder({"summary": "街边咖啡馆",
                                           "anchors": [{"name": "双人咖啡桌"}, {"name": "Anchor 3"}]}),
   "混有真锚点就不算占位（不误伤）")
ok(not creative._art_scene_is_placeholder({"summary": "街边咖啡馆", "anchors": []}), "空锚点不算占位")
ok(creative._art_scene_is_placeholder({
    "summary": "暖光长条会议室",
    "anchors": [{"name": "深色胡桃木长条会议桌"}],
    "image": {"prompt": "Chinese period drama environment design, architecture, interior set dressing "
                        "and materials consistent across views, empty scene, cinematic atmosphere"},
}), "半截资产（真 summary/anchors + 通用兜底 prompt）也算占位，能触发重试")
ok(not creative._art_scene_is_placeholder(None), " None 安全返回 False")

print("[4] 源码形状：填充分支确实用上了两条新规则")
import creative_art  # noqa: E402
src = Path(creative_art.__file__).read_text(encoding="utf-8")
fill_start = src.index("def _fill_art_scenes(")
fill_end = len(src)  # _fill_art_scenes 是 creative_art.py 里最后一个函数
seg = src[fill_start:fill_start + 7200]
ok("_art_scene_is_placeholder(sc)" in seg, "场景填充的跳过条件检查占位资产")
ok('"anchors": ["画面里必须固定出现的元素，4-5 条，中文"]' in seg,
   "场景锚点要求 4-5 条（站位认图门要 4-20 件）")
ok("{_neg_style}" in seg and "{_hard_style}" in seg, "negativePrompt 与硬性风格要求都按题材生成")
ok("_pr_neg_extra" in seg, "道具 negativePrompt 也按题材分流（都市道具不再禁 modern material）")
ok("_llm_chat(prompt, cfg, spec, max_tokens=2400)" in seg,
   "场景填充 token 从 1200 提到 2400（实测 1200 会把英文 prompt+sheet 截半句）")

print("[5] 真实 run 复算：S03/S05 修复后已是真锚点（≥4 件，站位门才过）")
p = ROOT / "output" / "run-1795759960-e4fe72ca" / "art" / "art.json"
if p.exists():
    d = json.loads(p.read_text(encoding="utf-8"))
    by_id = {s.get("id"): s for s in d.get("scenes") or []}
    for sid, name in (("S03", "街边咖啡馆"), ("S05", "嘉誉会客会议室")):
        sc = by_id.get(sid) or {}
        ok(not creative._art_scene_is_placeholder(sc), f"{sid} {name}：不再是占位资产")
        ok(len(sc.get("anchors") or []) >= 4, f"{sid} {name}：锚点 ≥4 件（站位认图门要求）")
else:
    print("  · 该 run 不在本机，跳过 [5]（不影响前四组）")

print("\n" + "=" * 64)
if FAILED:
    print("④美术填充题材分流自测：%d 通过 / %d 失败" % (PASS, len(FAILED)))
    for m in FAILED:
        print("  ✗ " + m)
    sys.exit(1)
print("④美术填充题材分流自测：%d 通过 / 0 失败" % PASS)
