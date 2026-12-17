#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""画风锁自测（2026-12-17）

锁 5 件事：
  A. 风格指纹只由 genre/look/aspectRatio 决定，空白与大小写差异按归一处理；
  B. check 三态：new（无锁文件）/ same / changed（三项任一变化）；
  C. record 落锁；changed 时写 style-stale.json，mark_handled 后不再强制；
  D. should_force 的三个条件（有失效记录 / 配置打开 / 未处理）；
  E. affected_assets 统计与 describe 文案，⑦ 引线在 new/changed 各写一条 step。
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import WEBAPP  # noqa: E402
sys.path.insert(0, str(WEBAPP))

import style_lock as SL  # noqa: E402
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


# A：指纹
s1 = SL.signature("仙侠古风", "xianxia-cinematic", "16:9")
check(s1 == SL.signature(" 仙侠古风 ", "xianxia-cinematic", "16:9"), "空白不影响指纹")
check(len(s1) == 12, "指纹 12 位")
check(s1 != SL.signature("都市悬疑", "xianxia-cinematic", "16:9"), "题材变化改指纹")
check(s1 != SL.signature("仙侠古风", "neo-noir", "16:9"), "画风变化改指纹")
check(s1 != SL.signature("仙侠古风", "xianxia-cinematic", "9:16"), "画幅变化改指纹")

with tempfile.TemporaryDirectory() as td:
    # B/C：三态与落锁
    res_new = SL.check(td, s1, "仙侠古风", "xianxia-cinematic", "16:9")
    check(res_new["state"] == "new" and res_new["prev"] is None, "无锁文件 → new")
    check(SL.record(td, res_new) is None, "new 不写失效记录")
    check((Path(td) / SL.LOCK_FILE).exists(), "锁文件已落盘")

    res_same = SL.check(td, s1, "仙侠古风", "xianxia-cinematic", "16:9")
    check(res_same["state"] == "same", "同设定 → same")

    s2 = SL.signature("都市悬疑", "neo-noir", "16:9")
    res_chg = SL.check(td, s2, "都市悬疑", "neo-noir", "16:9")
    check(res_chg["state"] == "changed", "改设定 → changed")
    stale = SL.record(td, res_chg)
    check(bool(stale) and (Path(td) / SL.STALE_FILE).exists(), "changed 写失效记录")
    check(stale["from"]["genre"] == "仙侠古风" and stale["to"]["genre"] == "都市悬疑",
          "失效记录含前后设定")

    # D：should_force
    check(not SL.should_force(td, {}), "配置未开不强制")
    check(SL.should_force(td, {"style_lock_enforce": True}), "配置打开且有失效记录 → 强制")
    check(SL.should_force(td, {"style_lock_enforce": "on"}), "字符串 on 也算开")
    SL.mark_handled(td)
    check(not SL.should_force(td, {"style_lock_enforce": True}), "已处理不再强制")
    check(SL.load_stale(td)["handled_at"] != "", "handled_at 已写")

    # E：⑦ 引线
    sb = Path(td) / "storyboard"
    sb.mkdir()
    steps, notes = [], []
    B._check_style_lock({"aspectRatio": "16:9"}, sb / "board.json",
                        {"genre": "仙侠古风", "look": "xianxia-cinematic"},
                        steps, lambda: notes.append(1))
    check(len(steps) == 1 and steps[0]["status"] == "ok", "首次上锁写 ok step")
    steps2 = []
    B._check_style_lock({"aspectRatio": "16:9"}, sb / "board.json",
                        {"genre": "都市悬疑", "look": "neo-noir"},
                        steps2, lambda: None)
    check(len(steps2) == 1 and steps2[0]["status"] == "warn", "改设定写 warn step")
    check("画风设定已变" in steps2[0].get("stderr", ""), "告警文案含变化说明")

    # 题材以 outline.params 为准：cfg 是默认题材、任务级题材另写时不能误报画风失效
    ol = Path(td) / "outline.json"
    ol.write_text(json.dumps({"params": {"genre": "都市悬疑", "look": "neo-noir"}},
                             ensure_ascii=False), encoding="utf-8")
    steps3 = []
    B._check_style_lock({"aspectRatio": "16:9"}, sb / "board.json",
                        {"genre": "仙侠古风", "look": "xianxia-cinematic"},
                        steps3, lambda: None, outline_file=ol)
    check(not steps3 or steps3[0]["status"] == "ok", "outline 题材与 cfg 不同不误报")

# E2：资产清点
with tempfile.TemporaryDirectory() as td:
    run = Path(td)
    (run / "frames" / "E01").mkdir(parents=True)
    (run / "frames" / "E01" / "manifest.json").write_text(json.dumps(
        {"E01-01-c1": {}, "E01-01-c2": {}}), encoding="utf-8")
    (run / "frames" / "E01-02.mp4").write_bytes(b"x")
    (run / "frames" / "E02").mkdir()
    (run / "frames" / "E02" / "manifest.json").write_text(json.dumps({"E02-01-c1": {}}),
                                                          encoding="utf-8")
    (run / "cast" / "甲" / "default").mkdir(parents=True)
    (run / "cast" / "甲" / "default" / "front-full.v1.png").write_bytes(b"x")
    counts = SL.affected_assets(run)
    check(counts == {"keyframes": 3, "videos": 1, "cast": 1}, "资产清点正确")
    msg = SL.describe({"prev": {"genre": "仙侠古风"}, "now": {"genre": "都市悬疑"}}, counts)
    check("关键帧 3" in msg and "→" in msg, "describe 含数量与箭头")

print(f"\n{PASS} 通过 / {FAIL} 失败")
sys.exit(0 if FAIL == 0 else 1)
