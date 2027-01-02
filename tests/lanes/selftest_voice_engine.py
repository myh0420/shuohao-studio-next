# -*- coding: utf-8 -*-
#!/usr/bin/env python3
"""P27 单测：语音引擎（edge-tts）的提交前检查。

治的病：口播默认引擎是 edge-tts，缺包时 voice_track **静音降级**却照样出片
（字幕在、没声音，T6 只记一条 warn）。2026-12-21 冷跑实测：T2 重试 35s，
最后落"静音占位"、`engine: stub`，前端看到的是一条绿色的"完成"。

这里测四件事：
  1. voice_status 的认识：stub 不需要包；edge-tts 报版本；别名 edge 也认
  2. 缺包时返回 (False, 带"pip install edge-tts"的说明)，不是抛异常
  3. 体检（precheck）把这条放在 alerts 第 0 条、级别 bad
  4. 提交口（handlers_jobs）真的有这段拦截（源码结构关系，不靠字面量）

直接跑：python tests/lanes/selftest_voice_engine.py
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "webapp"))

import voice_track                      # noqa: E402
from lanes import talk as tl            # noqa: E402
import handlers_lanes as hl             # noqa: E402
from _src import src_norm, src_of, src_path    # noqa: E402  P189：handlers_jobs 已拆子包；P191 拆包后读碎片拼接

_ok = _bad = 0


def check(label, cond, detail=""):
    global _ok, _bad
    if cond:
        _ok += 1
        print("  ok   %s" % label)
    else:
        _bad += 1
        print("  FAIL %s %s" % (label, detail))


def main():
    print("① voice_status 的判断")
    ok, msg = tl.voice_status("stub")
    check("stub 不需要 edge-tts", ok is True, msg)
    ok, msg = tl.voice_status("")
    check("空引擎按默认放行", ok is True, msg)
    ok, msg = tl.voice_status("edge-tts")
    check("edge-tts 可用时报版本", ok is True and "edge_tts" in msg, msg)
    ok2, msg2 = tl.voice_status("edge")
    check("别名 edge 走同一判据", ok2 is True, msg2)

    print("② 缺包：返回 False + 怎么修，而不是抛异常")
    real = voice_track._ensure_edge_tts

    def _boom():
        raise ModuleNotFoundError("No module named 'edge_tts'")

    voice_track._ensure_edge_tts = _boom
    try:
        ok3, msg3 = tl.voice_status("edge-tts")
    finally:
        voice_track._ensure_edge_tts = real
    check("缺包 → False", ok3 is False, str(ok3))
    check("说明里有 install 提示", "pip install edge-tts" in msg3, msg3)
    check("说明里给替代方案 stub", "stub" in msg3, msg3)

    print("③ 体检面板：红字在第 0 条")
    with tempfile.TemporaryDirectory() as td:
        real_vs = tl.voice_status
        tl.voice_status = lambda e=None, v=None: (False, "假缺包（打桩）")
        try:
            p = hl._precheck("talk", td, {"talk_engine": "edge-tts"})
        finally:
            tl.voice_status = real_vs
        al = p.get("alerts") or []
        check("alerts 非空", bool(al), str(al))
        check("第 0 条是 bad", al and al[0].get("level") == "bad", str(al[:1]))
        check("文案点名语音引擎", al and "语音引擎不可用" in al[0].get("text", ""), str(al[:1]))

        real_vs = tl.voice_status
        tl.voice_status = lambda e=None, v=None: (True, "edge_tts 测试")
        try:
            p2 = hl._precheck("talk", td, {"talk_engine": "edge-tts"})
        finally:
            tl.voice_status = real_vs
        check("可用时不出现这条红字",
              not any("语音引擎不可用" in a.get("text", "") for a in (p2.get("alerts") or [])))

    print("④ 音色名：中文别名要认，认不出的要说清")
    check("云健 → zh-CN-YunjianNeural",
          voice_track.norm_voice("云健") == "zh-CN-YunjianNeural", voice_track.norm_voice("云健"))
    check("带说明的中文名也认",
          voice_track.norm_voice("云健 · 男声（低哑悬疑）") == "zh-CN-YunjianNeural")
    check("空音色给默认", voice_track.norm_voice("") == "zh-CN-YunxiNeural")
    check("标准 id 原样放过",
          voice_track.norm_voice("zh-CN-XiaoxiaoNeural") == "zh-CN-XiaoxiaoNeural")
    okv, vid = voice_track.voice_ok("云健")
    check("别名算合法", okv is True and vid == "zh-CN-YunjianNeural")
    okv, vid = voice_track.voice_ok("张三的声音")
    check("不认识的名字算不合法", okv is False, vid)
    ok4, msg4 = tl.voice_status("edge-tts", "张三的声音")
    check("体检对坏音色给 False", ok4 is False, str(ok4))
    # 说明要给得出正确形状的例子（P120：三段与带地域段各举一个）
    check("说明里点名 voice id 形如",
          "zh-CN-YunxiNeural" in msg4 and "zh-CN-liaoning-XiaobeiNeural" in msg4, msg4)
    # 但"不像 id"不能写成"你少了结尾的 Neural"——那是把两种错混成一句
    check("不像 id 的先说从下拉挑", "不像 voice id" in msg4 and "下拉" in msg4, msg4)
    ok6, msg6 = tl.voice_status("edge-tts", "zh-CN-Yunxi")
    check("像 id 但缺尾巴的说少了 Neural", "Neural" in msg6 and "少了" in msg6, msg6)
    ok5, msg5 = tl.voice_status("edge-tts", "zh-CN-YunjianNeural")
    check("好音色放行", ok5 is True, msg5)
    # 真跑里那条 build() 也必须先归一 —— 否则 voice.json 里还是中文名
    vsrc = (ROOT / "scripts" / "voice_track.py").read_text(encoding="utf-8")
    check("build() 里调了 norm_voice", "voice = norm_voice(voice)" in vsrc)

    print("⑤ 提交口真的有这段拦截")
    src = (src_path("handlers_jobs.py")).read_text(encoding="utf-8")
    check("提交口 import 了 voice_status", "from lanes.talk import voice_status" in src)
    check("提交口用 400 挡回并给 engine", '"语音引擎不可用：%s" % _vmsg' in src
          and '"engine": str(_eng)' in src)
    check("只对 talk 支路拦", 'if lane == "talk":' in src)

    print("\nALL PASS (%d checks)" % (_ok + _bad) if _bad == 0
          else "\nFAILED %d / %d" % (_bad, _ok + _bad))
    return 0 if _bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
