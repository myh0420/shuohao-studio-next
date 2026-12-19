#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""首帧/运动双段提示词自测（2026-12-17）

背景：⑨ 分镜视频原来只发一段 agnesPrompt（画风 + 走位 + 音效 + 逐镜动作混在一起）。
有 keyframe 参考图时，这段文本里的「静态首帧描述」会和图抢话语权，模型容易复读首帧不动；
没有图时又必须把首帧写清楚。所以拆成两段：
  first_frame —— 只描述第 0 秒的静态画面（景别/机位/构图/光影 + 首镜画面 + 定格说明）
  motion      —— 只描述这几秒怎么动（逐镜运镜/画面/台词 + 音效 + 配乐 + 运动说明）
⑨ 有 keyframe 图 → 只发 motion；没图 → 发 full（= 原 agnesPrompt，逐字不变）。

覆盖：
  A. to_agnes_prompts.full 与 to_agnes_prompt 逐字一致（旧路径零扰动）；
  B. first_frame 含画风前缀/景别/定格说明，且不含台词与运动说明；
  C. motion 含台词、环境音效、运动说明，首行仍是画风前缀；
  D. agnes_prompts_from_segment 与 build_seedance_markdown 同源，中文字段完整；
  E. 空段（无 cuts）不抛异常，两段都非空。
"""
import importlib.util
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import SCRIPTS  # noqa: E402

spec = importlib.util.spec_from_file_location("convert_to_agnes", str(SCRIPTS / "convert-to-agnes.py"))
agn = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agn)

PASS = 0
FAIL = 0


def check(cond, label):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print("FAIL:", label)


STYLE = "真人电影感，现代都市，写实画质，"
SCENE = {"beats": [
    {"n": 1, "kind": "action", "text": "男子推门进来", "seconds": 2.5},
    {"n": 2, "kind": "line", "text": "你终于来了", "speaker": "C01", "seconds": 2.0},
]}
SEG = {
    "id": "E01-01", "sceneIndex": 1,
    "blocking": "陆沉居左、赵凯居右，间距约两步",
    "soundscape": "雨声与脚步回荡", "music": "低频弦乐",
    "cuts": [{
        "beats": [1, 2], "characters": ["C01", "C02"], "size": "medium",
        "camera": "Push In", "shot": "一名男子推门进来，停在门口",
        "acting": "男子喉结动了一下，手指在门框上收紧", "emotion": "被叫住，想装作没事",
        "lens": "50mm", "cameraPosition": "C01+平视", "composition": "三分法",
        "stability": "stable", "eyeline": "门口", "focus": "锁定 C01",
    }],
}

parsed = agn.parse_seedance(agn.build_seedance_markdown(SEG, SCENE))
split = agn.to_agnes_prompts(parsed, style=STYLE)
full = agn.to_agnes_prompt(parsed, style=STYLE)

# A. 旧路径零扰动
check(split["full"] == full, "full 与 to_agnes_prompt 逐字一致")

# B. 首帧段
ff = split["first_frame"]
check(ff.split("\n")[0] == STYLE, "首帧段首行是画风前缀")
check("【中景】" in ff, "首帧段带景别")
check(agn.FRAME_TAIL in ff, "首帧段带定格说明")
check("台词" not in ff, "首帧段不含台词")
check(agn.MOTION_TAIL not in ff, "首帧段不含运动说明")
check("推镜" not in ff.split("\n")[-2], "首帧段不写运镜")

# C. 运动段
mo = split["motion"]
check(mo.split("\n")[0] == STYLE, "运动段首行是画风前缀")
check("你终于来了" in mo, "运动段带台词原文")
check("环境音效：雨声与脚步回荡" in mo, "运动段带环境音效")
check("推镜" in mo, "运动段带运镜")
check(agn.MOTION_TAIL in mo, "运动段带运动说明")
check("表演：男子喉结动了一下，手指在门框上收紧" in mo, "运动段带表演层")
check("情绪：被叫住，想装作没事" in mo, "运动段带情绪层")
check(mo.index("表演：") < mo.index("一名男子推门进来"), "表演槽位在画面正文之前")
check("。。" not in ff + mo, "不出现重复句号")

# D. 同源
split2 = agn.agnes_prompts_from_segment(SEG, SCENE, style=STYLE)
check(split2["full"] == full, "agnes_prompts_from_segment 与 to_agnes_prompts 同源")
check(split2["motion"] == mo, "运动段逐字一致")

# E. 空段
empty = agn.to_agnes_prompts({"shots": [], "blocking": "", "soundscape": "", "music": ""}, style=STYLE)
check(empty["first_frame"].strip() and empty["motion"].strip(), "空段也能产出两段非空提示词")

# F. 独立负向块（2026-12-19 借 awesome-seedance 铁律：必须单独成块、固定放最后）
NB = agn.NEGATIVE_BLOCK
check(NB.startswith("【不出现】"), "负向块有独立标记")
check(full.rstrip().endswith(NB), "整段提示词以负向块结尾")
check(ff.rstrip().endswith(NB), "首帧段以负向块结尾")
check(mo.rstrip().endswith(NB), "运动段以负向块结尾")
check(full.count("【不出现】") == 1 and ff.count("【不出现】") == 1 and mo.count("【不出现】") == 1,
      "负向块不重复出现")
check("字幕" in NB and "水印" in NB, "负向块覆盖字幕/水印")

# G. 禁用「编辑/延长/替换」措辞（会被上游判成 video edit/extend）
find_fw = getattr(agn, "find_forbidden_edit_words", None)
check(find_fw is not None, "提供禁用措辞检测函数")
if find_fw:
    check(set(find_fw("把上一段的画面延长视频")) >= {"延长视频", "把上一段"},
          "能命中编辑/延长措辞")
    check(find_fw(mo) == [], "正常运动段不误报")
    check(find_fw("") == [], "空文本安全")

print(f"\n{PASS} 通过 / {FAIL} 失败")
sys.exit(0 if FAIL == 0 else 1)
