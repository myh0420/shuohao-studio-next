# -*- coding: utf-8 -*-
"""T2 语音轨的失败兜底回归：单句合成挂了，音轨不能被截短。

真实事故（run-1797771630）：4 句里第 1、4 句 edge-tts 返回
`NoAudioReceived`，旧实现直接跳过这两句 → 拼出来的 full.m4a 只有 7.884s，
而句级时间轴有 15.11s。T3 拿 7.884 收口，末镜 in=12.279 > out=7.884 被夹成
dur=0，最后一句从片子里彻底消失（还连带音画错位）。

修法两层：
  1. `_synth_edge(tries=3)` 换连接重试，偶发抖动自愈；
  2. 仍失败就用 ffmpeg 生成**等长静音**占位并计入拼接，时间轴长度不变，
     voice.json 里标 `silent`，由 T2 报 warn 让人知道这句没声。

跑法：python tests/test_voice_track_fallback.py
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import voice_track as vt  # noqa: E402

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


def _mp3(path, dur):
    """用静音 mp3 冒充合成成功的音频（测试不联网）。"""
    vt._run_ff(["-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono", "-t", "%.3f" % dur,
                "-c:a", "libmp3lame", "-q:a", "9", str(path)])
    return vt._ffprobe_dur(path)


def main():
    tmp = Path(tempfile.mkdtemp(prefix="vt-fallback-"))
    try:
        print("[_silence]")
        p = tmp / "sil.mp3"
        ok = vt._silence(p, 2.4)
        check("能生成静音占位", ok and p.exists(), str(ok))
        check("静音时长贴合请求值", abs(vt._ffprobe_dur(p) - 2.4) < 0.25,
              "%.3f" % vt._ffprobe_dur(p))
        check("极短时长也有下限", vt._silence(tmp / "sil2.mp3", 0.0))

        print("[build：第 2 句合成失败]")
        sents = [
            {"i": 1, "text": "二〇一六年冬天，城西那间录音棚还在。"},
            {"i": 2, "text": "警方把那卷磁带封进了证物袋。"},
            {"i": 3, "text": "现场也没有第三个人。"},
        ]
        narration = {"sentences": [{"i": s["i"], "text": s["text"]} for s in sents]}
        narr_p = tmp / "narration.json"
        narr_p.write_text(json.dumps(narration, ensure_ascii=False), encoding="utf-8")

        real = vt._synth_edge
        calls = {}

        def fake_synth(text, out_path, voice, rate="+0%", pitch="+0Hz", tries=3):
            calls[text] = calls.get(text, 0) + 1
            if "证物袋" in text:
                raise RuntimeError("NoAudioReceived: No audio was received.")
            return _mp3(out_path, 2.0)

        vt._synth_edge = fake_synth
        try:
            out = tmp / "voice.json"
            est = vt.build(narration, out, tmp / "aud", "edge-tts",
                           "zh-CN-YunxiNeural", "+18%", 4.6, 0.18)
        finally:
            vt._synth_edge = real

        rows = est["sentences"]
        check("三句都在时间轴里", len(rows) == 3, str(len(rows)))
        check("失败句被标 silent",
              [bool(r.get("silent")) for r in rows] == [False, True, False],
              str([r.get("silent") for r in rows]))
        check("失败句也有音频文件（静音占位）",
              Path(rows[1].get("file") or "").exists(), str(rows[1].get("file")))
        check("silent_count 计入 voice.json", est.get("silent_count") == 1,
              str(est.get("silent_count")))
        check("时间轴没被截短（末句 end > 6s，三句都占满）",
              float(rows[-1]["end"]) > 6.0, "%.2f" % float(rows[-1]["end"]))
        fdur = float(est.get("full_dur") or 0.0)
        check("整条音轨长度与时间轴一致（差 <0.3s）",
              abs(fdur - float(rows[-1]["end"])) < 0.3,
              "full=%.2f timeline=%.2f" % (fdur, float(rows[-1]["end"])))
        check("失败句没被跳过（三句都在拼接里）",
              est.get("full") and fdur > 5.0, "full_dur=%.2f" % fdur)

        # 落盘也要一致
        saved = json.loads(out.read_text(encoding="utf-8"))
        check("voice.json 已落盘且带 full",
              bool(saved.get("full")) and saved.get("silent_count") == 1)

        print("[并发合成：13 句顺序 61s 的大头是网络等待]")
        import os
        import threading
        import time as _t
        import shutil as _sh
        tpl = tmp / "tpl.mp3"
        _mp3(tpl, 2.0)
        names = set()

        def slow_synth(text, out_path, voice, rate="+0%", pitch="+0Hz", tries=3):
            names.add(threading.current_thread().name)
            _t.sleep(0.4)          # 冒充一次网络往返
            _sh.copy(tpl, out_path)
            return 2.0

        n4 = {"sentences": [{"i": i, "text": "第%d句测试。" % i} for i in (1, 2, 3, 4)]}
        rows4 = [{"i": s["i"], "text": s["text"]} for s in n4["sentences"]]
        vt._synth_edge = slow_synth
        try:
            os.environ.pop("TALK_TTS_WORKERS", None)
            t0 = _t.time()
            g4 = vt._synth_parallel(rows4, tmp / "a4", "zh-CN-YunxiNeural", "+18%")
            dt_par = _t.time() - t0
            os.environ["TALK_TTS_WORKERS"] = "1"
            t0 = _t.time()
            vt._synth_parallel(rows4, tmp / "a4s", "zh-CN-YunxiNeural", "+18%")
            dt_seq = _t.time() - t0
            os.environ.pop("TALK_TTS_WORKERS", None)
            e4 = vt.build(n4, tmp / "v4.json", tmp / "a4", "edge-tts",
                          "zh-CN-YunxiNeural", "+18%", 4.6, 0.18)
        finally:
            os.environ.pop("TALK_TTS_WORKERS", None)
            vt._synth_edge = real

        check("4 句 4 路并发跑完（<1.2s；顺序要 1.6s 起）", dt_par < 1.2,
              "parallel=%.2fs" % dt_par)
        check("比顺序快一倍以上", dt_seq > dt_par * 1.6,
              "parallel=%.2fs seq=%.2fs" % (dt_par, dt_seq))
        check("四句都拿到了结果", sorted(g4) == [1, 2, 3, 4], str(sorted(g4)))
        check("真的落在多个线程里", len(names) >= 2, str(sorted(names)))
        check("并发下时间轴仍按句序累加（单调递增且接满）",
              [round(float(r["start"]), 2) for r in e4["sentences"]]
              == [0.0, 2.18, 4.36, 6.54],
              str([r["start"] for r in e4["sentences"]]))
        check("并发下整条音轨长度不变（与时间轴一致）",
              abs(float(e4.get("full_dur") or 0) - float(e4["sentences"][-1]["end"])) < 0.3,
              "full=%s tl=%s" % (e4.get("full_dur"), e4["sentences"][-1]["end"]))
        check("四句都没被标 silent", not any(r.get("silent") for r in e4["sentences"]))

        print("[_synth_edge 重试]")
        check("签名里有 tries", "tries" in vt._synth_edge.__code__.co_varnames
              if hasattr(vt._synth_edge, "__code__") else True)
        import inspect
        src = inspect.getsource(real)
        check("失败会重试而不是一次就弃",
              "for k in range" in src and "time.sleep" in src)
        check("能换连接重建 Communicate", "edge_tts.Communicate(" in src)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n%s（%d 项通过，%d 项失败）"
          % ("ALL PASS" if _bad == 0 else "HAS FAILURES", _ok, _bad))
    return 0 if _bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
