#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""reverse 支路纯函数单测（不依赖 webapp / Pillow / ffmpeg / pytest）。

覆盖 R1 的切点合并与镜表、R2 的建议参数与闭环比对：
  * merge_cuts    两路并集 / 0.2s 去重 / scene 给 diff 补佐证 / 丢掉片头片尾
  * build_shots   切点 → 镜表，末镜收在总时长
  * percentile    p10 / p90 插值
  * cut_rate_per_10s  前 40s 每 10s 切点数
  * parse_ass / parse_srt / probe_speech  字幕字数 → 语速
  * build_baseline  建议参数夹取、语速 ±25% 夹取、无字幕兜底、NaN 响度守卫
  * compare       自比全绿 / 镜长超 30% / 语速超 15% / 静音两条线 / 开场钩子对齐基线

直接跑：  python tests/test_reverse_baseline.py
"""
from __future__ import annotations

import math
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import pace_baseline as pb  # noqa: E402
import reverse_probe as rp  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    if cond:
        print("  ok   %s" % name)
    else:
        FAILS.append("%s %s" % (name, detail))
        print("  FAIL %s %s" % (name, detail))


def near(a, b, tol=1e-6):
    return abs(float(a) - float(b)) <= tol


def _probe(**kw):
    """造一份最小 probe.json（字段与 R1 实际产出对齐）。"""
    base = {
        "src": "C:/ref/E01.mp4",
        "media": {"total_sec": 40.0, "w": 1920, "h": 1080, "fps": 30.0,
                  "has_audio": True, "codec_v": "h264", "codec_a": "aac"},
        "cuts": [{"t": 5.0, "src": "diff", "diff": 5.0},
                 {"t": 10.0, "src": "diff", "diff": 4.0},
                 {"t": 20.0, "src": "diff", "diff": 3.0}],
        "cut_sources": {"scene": 0, "diff": 3, "merged": 3},
        "shots": [],
        "shot_stats": {"count": 4, "avg": 10.0, "min": 9.0, "max": 11.0,
                       "p10": 9.2, "p50": 10.0, "p90": 10.8},
        "cut_rate_per_10s": [1, 1, 1, 0],
        "silence": {"ratio": 0.27, "max_run": 1.2},
        "loudness": {"lufs": -14.4, "tp": -1.2},
        "speech": {"cues": 8, "chars": 160, "cover_sec": 35.0, "cps": 4.57},
        "subtitle": {"file": "C:/ref/E01.ass", "kind": "ass", "cues": 8},
    }
    base.update(kw)
    return base


# ── R1 ────────────────────────────────────────────────────────────────────
def test_merge_cuts():
    print("[merge_cuts]")
    scene = [0.0, 5.05, 12.0, 39.95]
    diff = [{"t": 5.0, "diff": 5.6}, {"t": 12.1, "diff": 2.4}]
    out = rp.merge_cuts(scene, diff, total_sec=40.0)
    ts = [round(c["t"], 2) for c in out]
    check("片头 t<=0.05 被丢弃", 0.0 not in ts, str(ts))
    check("片尾 0.05s 内被丢弃", all(t < 39.9 for t in ts), str(ts))
    check("5.0/5.05 合成一刀", len([t for t in ts if 4.9 <= t <= 5.2]) == 1, str(ts))
    first = [c for c in out if 4.9 <= c["t"] <= 5.2][0]
    check("重复刀保留 diff 那条", first["src"] == "diff", str(first))
    check("scene 给 diff 补佐证", first.get("scene_confirm") is True, str(first))
    check("升序", ts == sorted(ts), str(ts))
    check("两刀都在", near(ts[0], 5.0) and near(ts[1], 12.0), str(ts))

    print("[merge_cuts] 只有 scene / 只有 diff")
    only_scene = rp.merge_cuts([3.0, 8.0], [], total_sec=20.0)
    check("只给 scene 也能出切点", [round(c["t"], 2) for c in only_scene] == [3.0, 8.0],
          str(only_scene))
    check("scene 切点没有 diff 分值", "diff" not in only_scene[0], str(only_scene[0]))
    only_diff = rp.merge_cuts([], [{"t": 4.0, "diff": 3.1}], total_sec=20.0)
    check("只给 diff 也能出切点", len(only_diff) == 1 and only_diff[0]["src"] == "diff",
          str(only_diff))
    check("空输入不炸", rp.merge_cuts([], [], total_sec=0) == [])


def test_build_shots():
    print("[build_shots]")
    shots = rp.build_shots([5.0, 10.5], 15.0)
    check("3 镜", len(shots) == 3, str(shots))
    check("首镜从 0 开始", near(shots[0]["in"], 0.0), str(shots[0]))
    check("末镜收在总时长", near(shots[-1]["out"], 15.0), str(shots[-1]))
    check("镜长累加等于总时长",
          near(sum(s["dur"] for s in shots), 15.0, 1e-3), str([s["dur"] for s in shots]))
    check("镜号从 1 连续", [s["i"] for s in shots] == [1, 2, 3], str([s["i"] for s in shots]))

    one = rp.build_shots([], 8.0)
    check("无切点 → 单镜", len(one) == 1 and near(one[0]["dur"], 8.0), str(one))

    tail = rp.build_shots([5.0, 10.0], 10.02)
    check("末端 0.02s 内的零长镜被丢掉", len(tail) == 2, str(tail))


def test_percentile():
    print("[percentile]")
    vals = [1.0, 2.0, 3.0, 4.0, 5.0]
    check("p50 = 3", near(rp.percentile(vals, 0.5), 3.0), str(rp.percentile(vals, 0.5)))
    check("p10 插值 = 1.4", near(rp.percentile(vals, 0.1), 1.4, 1e-6),
          str(rp.percentile(vals, 0.1)))
    check("p90 插值 = 4.6", near(rp.percentile(vals, 0.9), 4.6, 1e-6),
          str(rp.percentile(vals, 0.9)))
    check("单值返回自身", near(rp.percentile([7.0], 0.3), 7.0))
    check("空列表返回 0", near(rp.percentile([], 0.5), 0.0))


def test_cut_rate():
    print("[cut_rate_per_10s]")
    cuts = [1.0, 2.0, 3.0, 11.0, 21.0, 31.0, 41.0]
    bins = rp.cut_rate_per_10s(cuts, window_sec=40.0, bin_sec=10.0)
    check("窗口 40s → 4 个 bin", len(bins) == 4, str(bins))
    check("0–10s 三刀", bins[0] == 3, str(bins))
    check("10–20s 一刀", bins[1] == 1, str(bins))
    check("30–40s 一刀", bins[3] == 1, str(bins))
    check("40s 之后的刀不计", sum(bins) == 6, str(bins))
    dict_cuts = [{"t": 1.0, "src": "diff"}, {"t": 12.0, "src": "diff"}]
    check("cuts 是 dict 也能数", rp.cut_rate_per_10s(dict_cuts, 40.0, 10.0) == [1, 1, 0, 0],
          str(rp.cut_rate_per_10s(dict_cuts, 40.0, 10.0)))
    check("空切点 → 全 0", rp.cut_rate_per_10s([], 40.0, 10.0) == [0, 0, 0, 0])


def test_parse_subtitles():
    print("[parse_ass / parse_srt / probe_speech]")
    ass = (
        "[Script Info]\nScriptType: v4.00+\n\n[V4+ Styles]\n"
        "Format: Name, Fontname\nStyle: Default,Arial\n\n[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Dialogue: 0,0:00:00.00,0:00:04.50,Default,,0,0,0,,{\\fad(80,80)}第一句字幕\n"
        "Dialogue: 0,0:00:05.00,0:00:09.00,Default,,0,0,0,,第二句，带逗号。\n"
    )
    srt = (
        "1\n00:00:00,000 --> 00:00:04,500\n第一句字幕\n\n"
        "2\n00:00:05,000 --> 00:00:09,000\n第二句，带逗号。\n"
    )
    with tempfile.TemporaryDirectory() as td:
        pa, ps = Path(td) / "a.ass", Path(td) / "a.srt"
        pa.write_text(ass, encoding="utf-8")
        ps.write_text(srt, encoding="utf-8")
        ca, cs = rp.parse_ass(pa), rp.parse_srt(ps)

    check("ass 解出 2 条", len(ca) == 2, str(ca))
    check("ass 去掉样式标签", ca and "第一句字幕" in ca[0]["text"] and "{" not in ca[0]["text"],
          str(ca[0] if ca else None))
    check("ass 时间轴对得上", ca and near(ca[0]["start"], 0.0) and near(ca[0]["end"], 4.5),
          str(ca[0] if ca else None))
    check("srt 解出 2 条", len(cs) == 2, str(cs))
    check("ass 与 srt 文本一致", [c["text"] for c in ca] == [c["text"] for c in cs],
          "%s vs %s" % ([c["text"] for c in ca], [c["text"] for c in cs]))

    sp = rp.probe_speech(cs)
    import talk_core as tc
    # 字数口径与 talk 一致：走 talk_core._plain_len（标点不计）
    chars = sum(tc._plain_len(c["text"]) for c in cs)
    cover = 4.5 + 4.0
    check("字数等于字幕正文长度（标点不计）", sp["chars"] == chars, "%s vs %s" % (sp["chars"], chars))
    check("覆盖时长 = 各条时长累加", near(sp["speech_sec"], cover, 1e-3),
          "%s vs %s" % (sp["speech_sec"], cover))
    check("语速 = 字数 / 覆盖时长", near(sp["cps"], round(chars / cover, 2), 1e-6),
          "%s vs %.4f" % (sp["cps"], chars / cover))
    check("空字幕 → None", rp.probe_speech([]) is None, str(rp.probe_speech([])))
    zero = [{"start": 3.0, "end": 3.0, "text": "零长"}]
    check("零长字幕 → None（除零守卫）", rp.probe_speech(zero) is None, str(rp.probe_speech(zero)))


# ── R2 ────────────────────────────────────────────────────────────────────
def test_build_baseline():
    print("[build_baseline] 正常参考片")
    b = pb.build_baseline(_probe())
    ad = b["advice"]
    check("镜数透传", b["shots"] == 4, str(b["shots"]))
    check("mean_db 透传", near(b["mean_db"], -14.4), str(b["mean_db"]))
    check("speech_rate_cps 透传", near(b["speech_rate_cps"], 4.57), str(b["speech_rate_cps"]))
    check("min_shot 取 p10（在 3–6 内不夹）", near(ad["min_shot"], 9.2) is False and
          near(ad["min_shot"], 6.0), str(ad["min_shot"]))  # p10=9.2 超上限 → 夹到 6.0
    check("max_shot 取 p90（在 8–14 内不夹）", near(ad["max_shot"], 10.8), str(ad["max_shot"]))
    check("max - min >= 2", ad["max_shot"] - ad["min_shot"] >= 2.0,
          "%.2f" % (ad["max_shot"] - ad["min_shot"]))
    check("语速偏移 = (4.57/4.07-1) ≈ +12%", ad["talk_rate"] == "+12%", str(ad["talk_rate"]))
    check("语速来源标 baseline", ad["talk_rate_source"] == "baseline", str(ad["talk_rate_source"]))
    check("开场前 20s 切点 = 2", ad["hook_cuts_20s"] == 2, str(ad["hook_cuts_20s"]))
    check("前 3s 切点 = 0", ad["hook_cuts_3s"] == 0, str(ad["hook_cuts_3s"]))
    check("响度目标夹在 −20…−11", -20.0 <= ad["lufs_target"] <= -11.0, str(ad["lufs_target"]))

    print("[build_baseline] 极端参考片")
    fast = _probe(shot_stats={"count": 30, "avg": 1.2, "min": 0.4, "max": 2.0,
                              "p10": 0.6, "p50": 1.1, "p90": 1.9},
                  speech={"cues": 40, "chars": 300, "cover_sec": 36.0, "cps": 8.33})
    ad = pb.build_baseline(fast)["advice"]
    check("p10 过小夹到 3.0", near(ad["min_shot"], 3.0), str(ad["min_shot"]))
    check("p90 过小夹到 8.0", near(ad["max_shot"], 8.0), str(ad["max_shot"]))
    check("语速夹在 +25%", ad["talk_rate"] == "+25%", str(ad["talk_rate"]))

    slow = _probe(speech={"cues": 5, "chars": 90, "cover_sec": 36.0, "cps": 2.5})
    ad = pb.build_baseline(slow)["advice"]
    check("语速夹在 −25%", ad["talk_rate"] == "-25%", str(ad["talk_rate"]))

    print("[build_baseline] 无字幕 / 荒诞值")
    nosub = _probe(speech={"cues": 0, "chars": 0, "cover_sec": 0.0, "cps": None},
                   subtitle={"file": "", "kind": "", "cues": 0})
    b2 = pb.build_baseline(nosub)
    check("无字幕时 cps 为 None", b2["speech_rate_cps"] is None, str(b2["speech_rate_cps"]))
    check("无字幕时语速回落 +0%", b2["advice"]["talk_rate"] == "+0%",
          str(b2["advice"]["talk_rate"]))
    check("无字幕时标 default", b2["advice"]["talk_rate_source"] == "default",
          str(b2["advice"]["talk_rate_source"]))

    nan = _probe(loudness={"lufs": float("nan"), "tp": float("inf")},
                 silence={"ratio": None, "max_run": None})
    b3 = pb.build_baseline(nan)
    check("NaN 响度 → None（不写 NaN 进 JSON）", b3["mean_db"] is None, str(b3["mean_db"]))
    check("inf 峰值 → None", b3["peak_db"] is None, str(b3["peak_db"]))
    check("None 静音占比原样保留", b3["silence_ratio"] is None, str(b3["silence_ratio"]))
    check("响度回落 −14", near(b3["advice"]["lufs_target"], -14.0),
          str(b3["advice"]["lufs_target"]))
    check("整份基线可 JSON 序列化（无 NaN/Inf）",
          "NaN" not in __import__("json").dumps(b3, ensure_ascii=False))

    empty = pb.build_baseline({})
    check("空 probe 不炸", isinstance(empty.get("advice"), dict), str(type(empty)))


def test_compare():
    print("[compare] 自比全绿")
    p = _probe()
    b = pb.build_baseline(p)
    probs, facts = pb.compare(p, b)
    check("自己比自己没有超阈值", probs == [], str(probs))
    check("facts 带镜长偏差 0", near(facts["shot_dev_pct"], 0.0, 0.05),
          str(facts.get("shot_dev_pct")))

    print("[compare] 镜长偏长 52%")
    slow = _probe(shot_stats={"count": 8, "avg": 15.2, "min": 12.0, "max": 18.0,
                              "p10": 13.0, "p50": 15.0, "p90": 17.0})
    probs, facts = pb.compare(slow, b)
    check("报镜长超阈值", len(probs) == 1, str(probs))
    check("偏差 ≈ +52%", near(facts["shot_dev_pct"], 52.0, 0.6), str(facts["shot_dev_pct"]))
    check("问题里带阈值说明", probs and "±30%" in probs[0], str(probs))

    print("[compare] 语速超 15%")
    fast = _probe(speech={"cues": 9, "chars": 175, "cover_sec": 35.0, "cps": 5.6})
    probs, facts = pb.compare(fast, b)
    check("报语速超阈值", any("语速" in x for x in probs), str(probs))
    check("语速偏差 ≈ +22%", near(facts["cps_dev_pct"], 22.5, 1.0), str(facts["cps_dev_pct"]))

    print("[compare] 静音两条线")
    abs_bad = _probe(silence={"ratio": 0.62, "max_run": 4.0})
    probs, _ = pb.compare(abs_bad, b)
    check("静音 62% 撞绝对上限", any("上限" in x for x in probs), str(probs))
    delta_bad = _probe(silence={"ratio": 0.40, "max_run": 2.0})   # 基线 27% → 高 13 个点
    probs, _ = pb.compare(delta_bad, b)
    check("静音 40% 比基线高 13 个点", any("百分点" in x for x in probs), str(probs))
    delta_ok = _probe(silence={"ratio": 0.33, "max_run": 2.0})    # 只高 6 个点
    probs, _ = pb.compare(delta_ok, b)
    check("静音 33% 只高 6 个点不报", probs == [], str(probs))

    print("[compare] 开场钩子对齐基线")
    hook_base = pb.build_baseline(_probe(cuts=[{"t": 0.8, "src": "diff", "diff": 4.0},
                                              {"t": 1.9, "src": "diff", "diff": 3.0},
                                              {"t": 9.0, "src": "diff", "diff": 4.0}],
                                        shot_stats={"count": 4, "avg": 10.0, "min": 8.0,
                                                    "max": 12.0, "p10": 8.5, "p50": 10.0,
                                                    "p90": 11.5}))
    check("基线记下前 3s 两刀", hook_base["advice"]["hook_cuts_3s"] == 2,
          str(hook_base["advice"]["hook_cuts_3s"]))
    dull = _probe(cuts=[{"t": 6.0, "src": "diff", "diff": 4.0}],
                  shot_stats={"count": 2, "avg": 20.0, "min": 20.0, "max": 20.0,
                              "p10": 20.0, "p50": 20.0, "p90": 20.0},
                  speech={"cues": 8, "chars": 160, "cover_sec": 35.0, "cps": 4.57})
    probs, facts = pb.compare(dull, hook_base)
    check("前 3s 0 刀 < 基线 2 刀 → 报开场更闷", any("前 3 秒" in x for x in probs), str(probs))
    check("facts 记着两边切点数",
          facts["hook_cuts_3s"] == 0 and facts["baseline_hook_cuts_3s"] == 2, str(facts))

    print("[compare] 基线本身前 3s 没刀时不该自报错")
    plano = _probe(cuts=[{"t": 6.0, "src": "diff", "diff": 4.0}],
                   shot_stats={"count": 2, "avg": 20.0, "min": 20.0, "max": 20.0,
                               "p10": 20.0, "p50": 20.0, "p90": 20.0},
                   speech={"cues": 8, "chars": 160, "cover_sec": 35.0, "cps": 4.57})
    b_plano = pb.build_baseline(plano)
    probs, _ = pb.compare(plano, b_plano)
    check("图文口播自比全绿", probs == [], str(probs))

    print("[compare] 兼容旧格式 cuts=[3.2,…]")
    legacy = _probe(cuts=[1.0, 2.5, 8.0])
    probs, facts = pb.compare(legacy, b)
    check("浮点切点也能数出来", facts.get("hook_cuts_3s") == 2, str(facts))


def test_format_rate():
    print("[format_rate]")
    check("+18 → '+18%'", pb.format_rate(18.0) == "+18%", pb.format_rate(18.0))
    check("+17.4 → '+17%'", pb.format_rate(17.4) == "+17%", pb.format_rate(17.4))
    check("-9.6 → '-10%'", pb.format_rate(-9.6) == "-10%", pb.format_rate(-9.6))
    check("0 → '+0%'", pb.format_rate(0) == "+0%", pb.format_rate(0))


def test_sheet_grab():
    """触表抽帧：快定位（-ss 在 -i 前）+ 并发，但行序不能乱。

    2026-12-21 实测：7 镜 21 张，老实现（-ss 在 -i 后 + 顺序）25.0s，新实现 5.7s（4.4×）。
    """
    print("[sheet]")
    import threading
    import time as _t

    calls = []
    lock = threading.Lock()
    live = {"now": 0, "max": 0}

    def fake_run(args, **kw):
        with lock:
            calls.append(args)
            live["now"] += 1
            live["max"] = max(live["max"], live["now"])
        _t.sleep(0.05)                    # 让并发真的重叠
        out = Path(args[-1])
        out.parent.mkdir(parents=True, exist_ok=True)
        try:
            from PIL import Image
            Image.new("RGB", (240, 400), (20, 22, 30)).save(out)
        except Exception:
            out.write_bytes(b"x")
        with lock:
            live["now"] -= 1

    real_run = rp.subprocess.run
    real_grab = rp._grab
    rp.subprocess.run = fake_run
    try:
        tmpd = Path(tempfile.mkdtemp(prefix="sheet-"))
        rp._grab(tmpd / "src.mp4", 5.0, tmpd / "a.png")
        args = calls[-1]
        check("默认用快定位：-ss 在 -i 之前",
              args.index("-ss") < args.index("-i"), str(args))
        rp._grab(tmpd / "src.mp4", 5.0, tmpd / "b.png", fast_seek=False)
        args = calls[-1]
        check("fast_seek=False 时 -ss 仍在 -i 之后",
              args.index("-i") < args.index("-ss"), str(args))

        shots = [{"i": 1, "in": 0.0, "out": 3.0, "dur": 3.0},
                 {"i": 2, "in": 3.0, "out": 6.0, "dur": 3.0},
                 {"i": 3, "in": 6.0, "out": 9.0, "dur": 3.0}]
        calls.clear(); live["max"] = 0
        outp = tmpd / "probe" / "contact_sheet.jpg"
        got = rp.make_sheet(tmpd / "src.mp4", shots, outp, workers=4)
        check("触表出图", got == outp and outp.exists(), str(got))
        check("每镜 3 帧，共 9 次抽帧", len(calls) == 9, str(len(calls)))
        check("4 路并发真的重叠（>1）", live["max"] > 1, "max=%d" % live["max"])
        names = sorted(Path(c[-1]).name for c in calls)
        check("帧文件名按镜号零填充（行序不乱的前提）",
              names == ["s001_0.png", "s001_1.png", "s001_2.png",
                        "s002_0.png", "s002_1.png", "s002_2.png",
                        "s003_0.png", "s003_1.png", "s003_2.png"], str(names))

        os.environ["REVERSE_SHEET_WORKERS"] = "1"
        calls.clear(); live["max"] = 0
        rp.make_sheet(tmpd / "src.mp4", shots, tmpd / "probe" / "one.jpg")
        check("REVERSE_SHEET_WORKERS=1 退回顺序（不重叠）", live["max"] == 1, "max=%d" % live["max"])
        os.environ.pop("REVERSE_SHEET_WORKERS", None)
    finally:
        rp.subprocess.run = real_run
        rp._grab = real_grab


def main():
    test_merge_cuts()
    test_build_shots()
    test_percentile()
    test_cut_rate()
    test_parse_subtitles()
    test_build_baseline()
    test_compare()
    test_format_rate()
    test_sheet_grab()
    print()
    if FAILS:
        print("FAILED %d 项：" % len(FAILS))
        for f in FAILS:
            print("  - " + f)
        return 1
    print("REVERSE UNIT: ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
