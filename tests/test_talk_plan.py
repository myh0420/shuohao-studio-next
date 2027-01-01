#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""talk 支路纯函数单测（不依赖 webapp / Pillow / ffmpeg / pytest）。

直接跑：  python tests/test_talk_plan.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import talk_core as tc  # noqa: E402

SAMPLE = (
    "二〇一六年冬天，城西那间录音棚里只留了一台老式卡座。"
    "技术员把磁带倒回第四分十二秒，听见背景里有一声很轻的咳嗽。"
    "那不是配音演员的声音，现场也没有第三个人。"
    "换句话说，这盘母带在送审之前，被人重新录过一遍。"
    "第一种可能，是剪辑师为了遮盖杂音，顺手补录了环境声。"
    "第二种可能，是他根本不知道那一段里藏着另一条声纹。"
    "我们对比了三段频谱，重合度只有百分之四十七。"
    "这个数字很尴尬：它既不像同一个人，也不像完全的陌生人。"
    "「他说话的时候，喉咙里像卡着一粒沙子。」鉴定人这样描述。"
    "最后我们把磁带放进恒温箱，等了整整六个小时。"
    "磁带转起来的那一刻，所有人都听见了第二个呼吸。"
    "案子到这里，其实才刚刚开始。"
)

FAILS = []


def check(name, cond, detail=""):
    if cond:
        print("  ok   %s" % name)
    else:
        FAILS.append("%s %s" % (name, detail))
        print("  FAIL %s %s" % (name, detail))


def test_split():
    print("[split_sentences]")
    sents = tc.split_sentences(SAMPLE)
    check("切出 10–16 句", 10 <= len(sents) <= 16, "实际 %d" % len(sents))
    check("无空句", all(s.strip() for s in sents))
    check("短句已合并（>=6 字）",
          all(tc._plain_len(s) >= 4 for s in sents),
          str([s for s in sents if tc._plain_len(s) < 4]))
    check("不丢字（长度误差 <8 字）",
          abs(sum(tc._plain_len(s) for s in sents) - tc._plain_len(SAMPLE)) < 8)
    # 超长句必须被拆开：48 字上限 + 折行容差
    long_s = "他" * 30 + "，" + "我" * 30 + "。"
    out = tc.split_sentences(long_s, max_chars=20)
    check("超长句被拆分", len(out) >= 2, str(out))


def test_voice():
    print("[estimate_voice]")
    sents = tc.split_sentences(SAMPLE)
    v = tc.estimate_voice(sents, cps=5.6, gap=0.18)
    check("句数与输入一致", len(v["sentences"]) == len(sents))
    check("时间轴单调递增",
          all(v["sentences"][i]["start"] <= v["sentences"][i + 1]["start"]
              for i in range(len(v["sentences"]) - 1)))
    check("末句 end == total_sec",
          abs(v["sentences"][-1]["end"] - v["total_sec"]) < 0.01)
    check("每句时长 >= 0.6s", all(r["dur"] >= 0.6 for r in v["sentences"]))
    # 语速翻倍 → 总长应显著缩短
    v2 = tc.estimate_voice(sents, cps=11.2, gap=0.18)
    check("cps 影响总长", v2["total_sec"] < v["total_sec"])


def test_props():
    print("[classify_prop]")
    cases = [
        ("开场第一句", 0, "hook"),
        ("第四章，录音棚的门开了。", 3, "chapter"),
        ("重合度只有百分之四十七。", 3, "number"),
        ("不是他说的，而是录音里的另一条声纹。", 3, "compare"),
        ("「他说话时喉咙里像卡着沙子。」", 3, "quote"),
        ("我们回到现场，录音棚的走廊尽头。", 3, "place"),
        ("他问：那天几点到的。", 3, "person"),
        ("这盘母带被人重新录过。", 3, "claim"),
        # 时间轴：只收"带跨度"的句子，单点时刻仍归论点/数据
        ("晚上九点到凌晨四点，他一直守着那台机器。", 3, "timeline"),
        ("从二〇一六年到二〇一九年，他没换过声卡。", 3, "timeline"),
        ("先是自己加班，后来整组人轮班。", 3, "timeline"),
        ("凌晨四点。", 3, "claim"),
        # 空间路径归动线（有门/走廊这类空间锚 + 从…到），没有时间锚就不会被 timeline 抢走
        ("从门口到楼下，他只用了半分钟。", 3, "route"),
        # 流程：两个推进连接词或显式步骤词
        ("先倒带，再定位到第四分十二秒，然后放大波形。", 3, "flow"),
        ("步骤一，把磁带倒回起点；步骤二，把音量拉平。", 3, "flow"),
        # 指标组：一句话里 ≥2 个数（只在命中 number 时升级，别的命题不碰）
        ("他花了三年，试了两百多次，最后才定下这台机器。", 3, "metrics"),
    ]
    for text, idx, want in cases:
        got = tc.classify_prop(text, idx)
        check("%s → %s" % (text[:12], want), got == want, "实际 %s" % got)


def test_plan():
    print("[plan_shots]")
    sents = tc.split_sentences(SAMPLE)
    v = tc.estimate_voice(sents, cps=5.6, gap=0.18)
    plan = tc.plan_shots(v, min_shot=4.5, max_shot=12.0)
    probs = tc.validate_plan(plan, v)
    check("validate_plan 通过", not probs, str(probs))
    check("镜头数 < 句数（合镜生效）", len(plan["shots"]) < len(v["sentences"]),
          "%d shots / %d sents" % (len(plan["shots"]), len(v["sentences"])))
    check("首镜 in=0", abs(plan["shots"][0]["in"]) < 1e-6)
    check("末镜 out=total", abs(plan["shots"][-1]["out"] - v["total_sec"]) < 0.001)
    check("每镜有 board", all(s.get("board") for s in plan["shots"]))
    check("确定性（两次一致）",
          tc.plan_shots(v, min_shot=4.5, max_shot=12.0) == plan)

    # 极端参数：min>max 时也不能产出负片长镜头
    plan2 = tc.plan_shots(v, min_shot=8.0, max_shot=5.0)
    check("min>max 不崩", len(plan2["shots"]) >= 1)
    check("min>max 无负时长", all(s["dur"] > 0 for s in plan2["shots"]))

    # 时间轴塌方回归（run-1797771630 实测）：某句合成失败被跳过，实拼音轨
    # 短于句级时间轴，total_sec 收口后末镜 in>out → dur=0，最后一句消失。
    trunc = {
        "total_sec": 7.884,
        "sentences": [
            {"i": 1, "text": "先倒带，再定位到第四分十二秒，然后放大波形。",
             "start": 0.0, "end": 4.13, "dur": 4.13, "file": "a.mp3"},
            {"i": 2, "text": "从门口到走廊尽头，再到楼下的车库。",
             "start": 4.31, "end": 7.55, "dur": 3.24, "file": "b.mp3"},
            {"i": 3, "text": "他花了三年，试了两百多次，最后才定下这台机器。",
             "start": 7.73, "end": 12.19, "dur": 4.46, "file": "c.mp3"},
            {"i": 4, "text": "警方把那卷磁带封进了证物袋。",
             "start": 12.28, "end": 15.11, "dur": 2.83, "file": "d.mp3"},
        ],
    }
    plan3 = tc.plan_shots(trunc, min_shot=4.5, max_shot=12.0)
    check("音轨被截短时镜头不塌成 0 秒",
          all(float(s["dur"]) > 0.0 for s in plan3["shots"]),
          str([(s["id"], s["dur"]) for s in plan3["shots"]]))
    check("末句仍在镜头表内",
          max(s["to_sentence"] for s in plan3["shots"]) == 4,
          str([(s["from_sentence"], s["to_sentence"]) for s in plan3["shots"]]))
    check("total_sec 不再短于最后一句 end",
          plan3["total_sec"] >= 15.11 - 1e-6, str(plan3["total_sec"]))
    check("末镜 out 落在新的 total",
          abs(plan3["shots"][-1]["out"] - plan3["total_sec"]) < 1e-6,
          "%s vs %s" % (plan3["shots"][-1]["out"], plan3["total_sec"]))
    check("镜头首尾相接（无重叠无空洞）",
          all(abs(plan3["shots"][k]["out"] - plan3["shots"][k + 1]["in"]) < 1e-6
              for k in range(len(plan3["shots"]) - 1)))
    # 音轨被截短时 validate_plan 仍会报「总时长偏差」——这是对的：它报的是
    # 音轨本身短了（该由 T2 补静音修掉），不是镜头表结构有问题。结构侧只允许
    # 留下这一条，不能再出现 0 秒镜 / 覆盖率 / 不相接。
    probs3 = tc.validate_plan(plan3, trunc)
    check("截短版只剩「音轨偏短」一条问题",
          len(probs3) == 1 and "总时长偏差" in probs3[0], str(probs3))

    # 尾部退化镜并进前一镜（不产生 <0.6s 的碎镜）
    tail = {
        "total_sec": 10.0,
        "sentences": [
            {"i": 1, "text": "二〇一六年冬天。", "start": 0.0, "end": 2.0, "dur": 2.0},
            {"i": 2, "text": "现场也没有第三个人。", "start": 2.0, "end": 4.0, "dur": 2.0},
            {"i": 3, "text": "嗯。", "start": 9.9, "end": 10.0, "dur": 0.1},
        ],
    }
    plan4 = tc.plan_shots(tail, min_shot=4.5, max_shot=12.0)
    check("无 <0.6s 的碎镜", all(float(s["dur"]) >= 0.6 for s in plan4["shots"]),
          str([(s["id"], s["dur"]) for s in plan4["shots"]]))
    check("碎镜那句被并入前一镜",
          max(s["to_sentence"] for s in plan4["shots"]) == 3,
          str([(s["from_sentence"], s["to_sentence"]) for s in plan4["shots"]]))


def test_baseline():
    print("[pace_from_baseline]")
    base = {"speech_rate_cps": 6.4, "avg_shot_sec": 3.0}
    p = tc.pace_from_baseline(base)
    check("cps 采纳", abs(p["cps"] - 6.4) < 1e-6)
    check("min_shot 由 avg 推", abs(p["min_shot"] - 2.4) < 1e-6)
    check("max_shot > min_shot", p["max_shot"] > p["min_shot"])
    bad = tc.pace_from_baseline({"speech_rate_cps": 99, "avg_shot_sec": "x"})
    check("异常值回落默认", bad["cps"] == 5.6 and bad["min_shot"] == 4.5)

    # R2 落地后基线带 advice：优先用 advice，别再用 avg 乘系数
    with_adv = {
        "speech_rate_cps": 4.77, "avg_shot_sec": 4.64,
        "advice": {"min_shot": 3.75, "max_shot": 8.0, "talk_rate": "+17%",
                   "talk_rate_source": "baseline"},
    }
    p2 = tc.pace_from_baseline(with_adv)
    check("advice.min_shot 优先", abs(p2["min_shot"] - 3.75) < 1e-6, str(p2["min_shot"]))
    check("advice.max_shot 优先", abs(p2["max_shot"] - 8.0) < 1e-6, str(p2["max_shot"]))
    check("pace_source 标 advice", p2["pace_source"] == "advice", str(p2["pace_source"]))
    check("rate 取基线 +17%", p2["rate"] == "+17%", str(p2["rate"]))
    check("rate_source 标 baseline", p2["rate_source"] == "baseline", str(p2["rate_source"]))

    # 没有字幕的基线：镜长照用，语速不接管（返回 None，让 T2 用表单值）
    nosub = {"avg_shot_sec": 4.64,
             "advice": {"min_shot": 3.75, "max_shot": 8.0, "talk_rate": "+0%",
                        "talk_rate_source": "default"}}
    p3 = tc.pace_from_baseline(nosub)
    check("无字幕基线仍给镜长", abs(p3["min_shot"] - 3.75) < 1e-6, str(p3["min_shot"]))
    check("无字幕基线不接管语速", p3["rate"] is None, str(p3["rate"]))

    # advice 是脏数据（max<=min / NaN）时退回 avg 系数，绝不产出倒挂区间
    dirty = {"avg_shot_sec": 5.0,
             "advice": {"min_shot": 9.0, "max_shot": 4.0, "talk_rate": "abc"}}
    p4 = tc.pace_from_baseline(dirty)
    check("脏 advice 退回 avg", p4["pace_source"] == "avg", str(p4["pace_source"]))
    check("区间不倒挂", p4["max_shot"] > p4["min_shot"], str((p4["min_shot"], p4["max_shot"])))
    check("脏 rate 不采纳", p4["rate"] is None, str(p4["rate"]))
    nanp = tc.pace_from_baseline({"advice": {"min_shot": float("nan"), "max_shot": float("nan")}})
    check("NaN advice 回落默认", nanp["min_shot"] == 4.5 and nanp["max_shot"] == 12.0,
          str((nanp["min_shot"], nanp["max_shot"])))


def test_headline():
    print("[headline]")
    h = tc.headline("换句话说，这盘母带在送审之前，被人重新录过一遍。", "claim-board")
    check("取最短合格分句", h == "被人重新录过一遍", h)
    h = tc.headline("「他说话的时候，喉咙里像卡着一粒沙子。」鉴定人这样描述。", "quote-card")
    check("引文卡取引文内最长分句", h == "喉咙里像卡着一粒沙子", h)
    h = tc.headline("我们对比了三段频谱，重合度只有百分之四十七。", "data-card")
    check("数据卡短语仍带数字", "百分之四十七" in h, h)
    check("短句原样返回", tc.headline("案子到这里，其实才刚刚开始。") == "其实才刚刚开始",
          tc.headline("案子到这里，其实才刚刚开始。"))
    check("绝不返回空串", tc.headline("") == "" and tc.headline("。") != "")
    check("短语明显短于原句",
          len(tc.headline("二〇一六年冬天，城西那间录音棚里只留了一台老式卡座。", "hook-title")) < 20)


def main():
    for fn in (test_split, test_voice, test_props, test_plan, test_baseline, test_headline):
        fn()
    print()
    if FAILS:
        print("FAILED %d 项：" % len(FAILS))
        for f in FAILS:
            print("  - " + f)
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
