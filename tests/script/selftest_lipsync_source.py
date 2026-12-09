#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⑦分镜 / ⑫成片 口型对位源头自测（2026-12-10）。

背景：画面人物开口念「画外音/电话那头」的台词，配音却按 script 的 speaker
取音色，三者看着全对不上。修法分两层：
  1. board._build_h3_zh：说话人不在画面角色里 → <d> 前加「唇形完全闭合」，
     视频模型不画张嘴动作；<d> 里的台词原文保持不动（finalize 靠它抽 cue）。
  2. finalize.attach_timings：段内多句按字数比例分起点，不再平分。

本文件只验第 1 层（源头）：_script_line_beats 带 speaker、_is_offscreen_line
判定、_build_h3_zh 加标记且不破坏 <d>。不调 LLM、不跑 ffmpeg、不碰真实 run。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import WEBAPP  # noqa: E402
sys.path.insert(0, str(WEBAPP))

import board  # noqa: E402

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


def main():
    # ── 1. _is_offscreen_line 判定 ──
    ok(board._is_offscreen_line("", ["C01"]) is False,
       "speaker 空 → 不标（说不清，保守不误伤老 run）")
    ok(board._is_offscreen_line("C01", ["C01"]) is False,
       "说话人在画面里 → 画内，正常开口")
    ok(board._is_offscreen_line("C01", ["C01", "C04"]) is False,
       "说话人是画面角色之一 → 画内")
    ok(board._is_offscreen_line("C04", ["C01"]) is True,
       "说话人不在画面里（电话那头）→ 画外音")
    ok(board._is_offscreen_line("VO", ["C01", "C04"]) is True,
       "VO 标记 → 画外音")
    ok(board._is_offscreen_line("旁白", ["C01"]) is True,
       "旁白/心声类中文标记 → 画外音")
    ok(board._is_offscreen_line("C04", []) is False,
       "画面角色信息缺失 → 保守不标")

    # ── 2. _script_line_beats 带出 speaker ──
    tmp = Path(__file__).resolve().parent / "_tmp_lipsync_script.json"
    payload = {"episodes": [{
        "ep": 2,
        "scenes": [{
            "flow": [
                {"speaker": "C01", "line": "画内台词"},
                {"speaker": "VO", "line": "画外台词"},
                {"action": "没有 speaker 的动作拍"},
            ]
        }]
    }]}
    try:
        tmp.write_text(__import__("json").dumps(payload, ensure_ascii=False), encoding="utf-8")
        beats = board._script_line_beats(str(tmp))
        rows = beats[(2, 1)]
        ok(len(rows) == 2, "只收台词拍，动作拍不混入")
        ok(rows[0] == (1, "画内台词", "C01"), "台词三元组带 speaker（画内）")
        ok(rows[1] == (2, "画外台词", "VO"), "台词三元组带 speaker（VO）")
    finally:
        if tmp.exists():
            tmp.unlink()

    # ── 3. _build_h3_zh：画外音加标记、画内不加、<d> 台词原文不破 ──
    line_beats = [
        (1, "画内台词", "C01"),
        (2, "画外台词", "VO"),
        (3, "电话那头", "C04"),
    ]
    seg = {
        "cuts": [
            {"seconds": 4, "beats": [1, 1], "camera": "固定",
             "shot": "一名男子开口说话", "characters": ["C01"]},
            {"seconds": 5, "beats": [2, 2], "camera": "推",
             "shot": "一名男子侧耳倾听", "characters": ["C01"]},
            {"seconds": 5, "beats": [3, 3], "camera": "固定",
             "shot": "一名男子看向手机", "characters": ["C01"]},
        ],
        "blocking": "", "soundscape": "", "music": "",
    }
    h3 = board._build_h3_zh(seg, line_beats)
    ok("<d>[Chinese] 画内台词</d>" in h3, "画内台词仍在 <d> 里（原样）")
    ok("<d>[Chinese] 画外台词</d>" in h3, "画外台词仍在 <d> 里（finalize 抽得到）")
    ok("<d>[Chinese] 电话那头</d>" in h3, "电话台词仍在 <d> 里")
    ok(h3.count("唇形完全闭合") == 2,
       "两条画外音各加一次唇形闭合标记（实际 %d）" % h3.count("唇形完全闭合"))
    # 标记必须落在画内台词那段之后、且不在画内段里
    in_line_pos = h3.find("画内台词")
    first_hint_pos = h3.find("唇形完全闭合")
    ok(first_hint_pos > in_line_pos,
       "画内台词那段没有误加唇形闭合标记")

    # 三个 <d> 都能被 finalize 的正则抽出纯台词
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
    import finalize  # noqa: E402
    tags = finalize._dialogue_tags({"h3Prompt": h3})
    ok(tags == ["画内台词", "画外台词", "电话那头"],
       "finalize 抽出的台词仍是纯文本、顺序一致：%s" % tags)

    # ── 4. 向后兼容：旧二元组 line_beats 不炸 ──
    old = board._build_h3_zh(seg, [(1, "画内台词"), (2, "画外台词"), (3, "电话那头")])
    ok("<d>[Chinese] 画内台词</d>" in old, "旧二元组调用兼容（无 speaker 不标画外）")
    ok("唇形完全闭合" not in old, "无 speaker 时不标，零扰动")

    print("\n%d passed, %d failed" % (PASS, len(FAILED)))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
