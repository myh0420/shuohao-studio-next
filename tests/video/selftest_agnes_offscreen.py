#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Agnes 提示词画外音标注回归自测（2026-12-10）

事故背景：E01-02 里 C04（赵凯）在电话里说话，画面是 C01（陆沉）侧耳倾听，
但 agnesPrompt 把台词直接拼给画面人物、没有「以画外音说」标记，
视频模型就让陆沉张嘴念赵凯的台词 → 口型/配音音色/字幕全对不上。
根因：build_seedance_markdown 只认 speaker=='VO'，真实画外音 speaker 是角色 id。

覆盖：
  A. _is_offscreen_line 三协议同口径（空/VO/角色 id/出镜/画面角色缺失）。
  B. build_seedance_markdown + agnes_prompt_from_segment 对角色 id 画外音打标记；
     出镜角色不误标；VO 显式标记仍兼容。
  C. to_agnes_prompt 对「前缀 + {台词}」用正则剥括号，不留半截 {}；
     纯 {台词} 与无台词 {} 仍正确。

纯函数 + 本地构造数据，不联网、不改任何产物。
"""
import importlib.util
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, SCRIPTS  # noqa: E402
sys.path.insert(0, str(SCRIPTS))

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


# ---- A. 判定函数口径 ----
check(agn._is_offscreen_line("C04", ["C01"]) is True, "角色 id 不在画面 → 画外音")
check(agn._is_offscreen_line("C01", ["C01"]) is False, "说话人出镜 → 画内")
check(agn._is_offscreen_line("VO", ["C01"]) is True, "显式 VO → 画外音")
check(agn._is_offscreen_line("旁白", ["C01"]) is True, "旁白关键词 → 画外音")
check(agn._is_offscreen_line("", ["C01"]) is False, "空 speaker → 保守不标")
check(agn._is_offscreen_line("C04", []) is False, "画面角色缺失 → 保守不标")


# ---- B. 拼装打标记 ----
def seg_with(speaker, on_screen):
    return ({
        "id": "E01-02", "blocking": "陆沉居画面中央", "soundscape": "风声", "music": "",
        "cuts": [{
            "beats": [1, 1], "characters": on_screen, "shot": "男子侧耳倾听",
            "camera": "Push In", "size": "近景",
        }],
    }, {"beats": [{"n": 1, "kind": "line", "speaker": speaker, "text": "陆沉！林玥失联了"}]})


seg, scene = seg_with("C04", ["C01"])
md = agn.build_seedance_markdown(seg, scene)
check("台词：" + agn.OFFSCREEN_HINT in md, "角色 id 画外音在 seedance markdown 标在 {} 外")
check("唇形完全闭合" in md, "画外音提示含唇形闭合")

seg2, scene2 = seg_with("C01", ["C01"])
md2 = agn.build_seedance_markdown(seg2, scene2)
check("台词：{陆沉！林玥失联了}" in md2 and agn.OFFSCREEN_HINT not in md2, "出镜角色不误标画外音")

seg3, scene3 = seg_with("VO", ["C01"])
md3 = agn.build_seedance_markdown(seg3, scene3)
check(agn.OFFSCREEN_HINT in md3, "显式 VO 仍兼容")

# 端到端：agnesPrompt 里标记正确、无半截括号
prompt = agn.agnes_prompt_from_segment(seg, scene, style="真人电影感，")
line = next((x for x in prompt.split("\n") if "台词" in x), "")
check(agn.OFFSCREEN_HINT in line, "agnesPrompt 含画外音标记")
check("台词：以画外音说，画面人物唇形完全闭合、嘴部不动，「陆沉！林玥失联了」" in line,
      "agnesPrompt 台词格式正确")
check("{" not in line and "}" not in line, "agnesPrompt 无半截花括号")

# ---- C. to_agnes_prompt 括号剥除 ----
parsed = {"refs": {}, "blocking": "", "soundscape": "", "music": "",
          "shots": [{"index": 1, "fields": {"台词": agn.OFFSCREEN_HINT + "，{原话}"},
                     "continuity": "", "notes": []}]}
out = agn.to_agnes_prompt(parsed, style="")
check(agn.OFFSCREEN_HINT + "，「原话」" in out, "前缀 + {} → 正则剥括号、前缀保留")
check("{" not in out and "}" not in out, "输出无残留花括号")
parsed2 = {"refs": {}, "blocking": "", "soundscape": "", "music": "",
           "shots": [{"index": 1, "fields": {"台词": "{原话}"}, "continuity": "", "notes": []}]}
check("台词：「原话」" in agn.to_agnes_prompt(parsed2, style=""), "纯 {台词} 仍正确")
parsed3 = {"refs": [], "shots": [{"index": 1, "fields": {"台词": "{}"}, "notes": []}],
           "blocking": "", "soundscape": "", "music": ""}
check("台词：" not in agn.to_agnes_prompt(parsed3, style=""), "无台词 {} 不出台词行")

print(f"PASS {PASS}, FAIL {FAIL}")
sys.exit(1 if FAIL else 0)
