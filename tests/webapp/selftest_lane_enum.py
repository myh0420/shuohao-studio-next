# -*- coding: utf-8 -*-
"""口播支路枚举键的收口自测（talk_engine / talk_render / talk_shot）。

背景：_PIPELINE_CFG_KEYS 只过滤"键"，不过滤"值"。外部调用把 talk_engine 写成
"edge"（真名 edge-tts）时白名单照收，一路传到 voice_track.py 的 argparse 才炸：
T2 失败 → T3 缺 voice.json → T4 缺 shot_plan → T5 缺 frames.json，报错点离病因
隔了四步。_sanitize_cfg 现在负责把这几个枚举型键规范化，不合法就丢键走默认。

跑法：python tests/webapp/selftest_lane_enum.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of  # noqa: E402  P185：talk.py 已拆成 9 个模块
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "scripts"))

import server  # noqa: E402

_ok = 0
_bad = 0


def check(name, cond, extra=""):
    global _ok, _bad
    if cond:
        _ok += 1
        print("  ok    %s" % name)
    else:
        _bad += 1
        print("  FAIL  %s  %s" % (name, extra))


def main():
    print("== 枚举键规范化 ==")
    got = server._sanitize_cfg({
        "talk_engine": "edge",
        "talk_render": "Chrome",
        "talk_shot": "JPEG",
        "aspect_ratio": "9:16",
        "not_a_key": 1,
    })
    check("edge → edge-tts", got.get("talk_engine") == "edge-tts", got)
    check("Chrome → html", got.get("talk_render") == "html", got)
    check("JPEG → jpg", got.get("talk_shot") == "jpg", got)
    check("非白名单键仍被丢弃", "not_a_key" not in got, got)
    check("无关键原样保留", got.get("aspect_ratio") == "9:16", got)

    got2 = server._sanitize_cfg({
        "talk_engine": "bogus",
        "talk_render": "html",
        "talk_shot": "webp",
    })
    check("非法 engine 丢键（走默认）", "talk_engine" not in got2, got2)
    check("非法 shot 丢键（走默认）", "talk_shot" not in got2, got2)
    check("合法 render 保留", got2.get("talk_render") == "html", got2)

    check("默认值本身合法",
          server._normalize_lane_enum("talk_engine", "edge-tts") == "edge-tts"
          and server._normalize_lane_enum("talk_render", "pil") == "pil"
          and server._normalize_lane_enum("talk_render", "auto") == "auto"
          and server._normalize_lane_enum("talk_shot", "png") == "png")
    check("空串/别名归 auto",
          server._normalize_lane_enum("talk_render", "") == "auto"
          and server._normalize_lane_enum("talk_render", "default") == "auto")
    check("非枚举键不做改写",
          server._normalize_lane_enum("aspect_ratio", "Weird") == "Weird")

    print("== 脚本侧口径一致 ==")
    src = (ROOT / "scripts" / "voice_track.py").read_text(encoding="utf-8", errors="replace")
    for v in ("stub", "edge-tts", "none"):
        check("voice_track 接受 %s" % v, '"%s"' % v in src)
    reg = (ROOT / "webapp" / "lanes" / "registry.py").read_text(encoding="utf-8", errors="replace")
    check("registry 默认 engine 在允许集合内", '"talk_engine": "edge-tts"' in reg.replace("'", '"'), reg[:0])
    check("registry 默认 render 在允许集合内",
          "'talk_render': 'auto'" in reg or '"talk_render": "auto"' in reg)

    print("== talk_render=auto 的探针 ==")
    from lanes import talk as lane_talk
    ok, why = lane_talk._html_probe_ok()
    check("探针返回 (bool, str)", isinstance(ok, bool) and isinstance(why, str),
          "%r %r" % (ok, why))
    check("探针通过时 why 为空", (not ok) or why == "", why)
    _doc = (lane_talk._t4_boards.__doc__ or "").replace("`", "")
    _src = src_of("lanes/talk.py")
    check("T4 文档写明 auto 回落策略", "auto：" in _doc and "回落 pil" in _doc,
          _doc[:70])
    check("T4 按探针结果选通道",
          'mode = "html" if ok else "pil"' in _src, "")

    print("\n%s（%d 项通过，%d 项失败）" % ("ALL PASS" if _bad == 0 else "HAS FAILURES", _ok, _bad))
    return 0 if _bad == 0 else 1

if __name__ == "__main__":
    sys.exit(main())
