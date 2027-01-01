# -*- coding: utf-8 -*-
#!/usr/bin/env python3
"""P59 单测：原稿 ↔ 声音对齐（`scripts/align_script.py`）。

这一批的核心风险不在"跑不跑得通"，而在**报得对不对**：
  * 一条完全正确的 TTS 音频，被报成"念错两个字"（同音字）——报警就没信用了；
  * 第 2 句开头的"这一"被算到第 1 句头上——一条正确的音频被报成三处问题；
  * 断点落在"每一份产｜物都"这种词中间——字幕看着像抽搐；
  * 字幕时间倒退——libass 会让那一条整帧消失。

所以这里绝大多数用例是**合成的**（不碰引擎、不碰磁盘、不起 ASR），逐条钉住上面
四种错法，最后再用一份"造出来的完整输入"跑一遍 `build_align()` 的端到端形状。

直接跑：python tests/lanes/selftest_align_script.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "webapp"))

import align_script as A            # noqa: E402

FAILS = []
CHECKS = [0]


def check(name, cond, detail=""):
    CHECKS[0] += 1
    if cond:
        print("  ok   %s" % name)
    else:
        print("  FAIL %s  %s" % (name, detail))
        FAILS.append(name)


def ch(chs, t0, step=0.2):
    """一串字 → asr_to_chars 形状的字符条目（等距时间）。"""
    out = []
    for k, c in enumerate(chs):
        out.append({"ch": c, "t0": round(t0 + step * k, 3),
                    "t1": round(t0 + step * (k + 1), 3), "p": 0.9})
    return out


def entries(chs, t0, step=0.2):
    out = []
    for k, c in enumerate(chs):
        out.append({"ch": c, "t0": round(t0 + step * k, 3),
                    "t1": round(t0 + step * (k + 1), 3), "how": "asr"})
    return out


# ── 1. 字符过滤 ────────────────────────────────────────────────────────────
print("\n[1] keep_chars：只留能对齐的字")
check("标点全部丢掉", A.keep_chars("你好，世界。") == ["你", "好", "世", "界"])
check("空白丢掉", A.keep_chars(" 木 鱼 ") == ["木", "鱼"])
check("数字与拉丁保留", A.keep_chars("第19天 AI") == ["第", "1", "9", "天", "A", "I"])
check("空值不炸", A.keep_chars(None) == [])
check("破折号/引号不算字", A.keep_chars("他说——「走」") == ["他", "说", "走"])

# ── 2. ASR 词 → 字 ────────────────────────────────────────────────────────
print("\n[2] asr_to_chars：词内按字数等分")
w = [{"word": "木鱼工作室", "start": 0.0, "end": 1.2, "probability": 0.8},
     {"word": "的第", "start": 1.2, "end": 1.6}]
cs = A.asr_to_chars(w)
check("字数对得上", len(cs) == 7, len(cs))
check("首字起点是词起点", cs[0]["t0"] == 0.0)
check("末字终点是词终点", cs[-1]["t1"] == 1.6)
check("词内均分 0.24", abs((cs[1]["t0"] - cs[0]["t0"]) - 0.24) < 1e-6)
check("概率带下来", cs[0]["p"] == 0.8)
check("没概率就是 None", cs[-1]["p"] is None)
check("零长度词不除零", A.asr_to_chars([{"word": "啊", "start": 1.0, "end": 1.0}])[0]["t1"] > 1.0)
check("词里的标点被滤掉", "".join(c["ch"] for c in A.asr_to_chars(
    [{"word": "好，的", "start": 0.0, "end": 0.3}])) == "好的")
check("空词表返回空", A.asr_to_chars([]) == [])

# ── 3. 按句中点分派（回归：第 2 句开头不许被第 1 句抢走）──────────────────
print("\n[3] assign_by_mid：两趟分派")
spans = [(1, 0.0, 2.4), (2, 2.6, 10.0)]
mixed = ch("甲乙丙丁", 0.0) + ch("戊己", 2.6)
buckets, _ = A.assign_by_mid(mixed, spans)
check("第 1 句只有自己的字", [c["ch"] for c in buckets[1]] == ["甲", "乙", "丙", "丁"],
      [c["ch"] for c in buckets[1]])
check("第 2 句没丢字", [c["ch"] for c in buckets[2]] == ["戊", "己"])
gap = ch("庚", 2.5)      # 落在两句之间的缝里（1 的 end=2.4，2 的 start=2.6）
buckets2, _ = A.assign_by_mid(gap, spans)
check("缝里的字归最近的那句", len(buckets2[1]) + len(buckets2[2]) == 1)
check("缝里的字不重复计", not (buckets2[1] and buckets2[2]))
buckets3, _ = A.assign_by_mid([], spans)
check("没有字时两句都空", buckets3[1] == [] and buckets3[2] == [])
check("没有句子时不炸", A.assign_by_mid(ch("甲", 0.0), [])[0] == {})

# ── 4. 序列对齐 ───────────────────────────────────────────────────────────
print("\n[4] align_seq：等价 / 同音 / 替换 / 漏 / 多")
ops = A.align_seq(["你", "好"], ["你", "好"])
check("全等全是 eq", [o[0] for o in ops] == ["eq", "eq"])
ops = A.align_seq(["木", "鱼"], ["墓", "于"])
check("同音判 homo 而不是 sub", [o[0] for o in ops] == ["homo", "homo"], ops)
ops = A.align_seq(["木", "鱼"], ["石", "头"])
check("不同音判 sub", all(o[0] == "sub" for o in ops), ops)
ops = A.align_seq(["你", "好", "吗"], ["你", "吗"])
check("缺字判 del", [o[0] for o in ops].count("del") == 1, ops)
ops = A.align_seq(["你", "好"], ["你", "好", "啊"])
check("多字判 ins", [o[0] for o in ops].count("ins") == 1, ops)
check("空对空返回空", A.align_seq([], []) == [])
check("稿子空则全 ins", [o[0] for o in A.align_seq([], ["啊", "呀"])] == ["ins", "ins"])
check("声音空则全 del", [o[0] for o in A.align_seq(["啊", "呀"], [])] == ["del", "del"])
check("对齐结果可回放（索引单调）", [o[1] for o in A.align_seq(["a", "b", "c"], ["a", "c", "d"])
                              if o[1] is not None] == [0, 1, 2])
check("同音不算念错（compare 层）", A.same_sound("木", "墓") is True)
check("同音不比声调", A.same_sound("哪", "那") is True)
check("不同音就是不同音", A.same_sound("木", "石") is False)

# ── 5. 插值 ───────────────────────────────────────────────────────────────
print("\n[5] interpolate：没时间的字用邻居补")
es = [{"ch": "甲", "t0": 0.0, "t1": 0.5, "how": "asr"},
      {"ch": "乙", "t0": None, "t1": None, "how": "est"},
      {"ch": "丙", "t0": 1.0, "t1": 1.5, "how": "asr"}]
got = A.interpolate([dict(e) for e in es])
check("中间的字落在两个邻居之间", 0.5 < got[1]["t0"] < 1.0, got[1])
check("插值后标记 est", got[1]["how"] == "est")
check("插值后时间不倒退", got[1]["t1"] <= got[2]["t0"] + 1e-6)
tail = [{"ch": "甲", "t0": None, "t1": None, "how": "est"},
        {"ch": "乙", "t0": 1.0, "t1": 1.2, "how": "asr"}]
got2 = A.interpolate([dict(e) for e in tail])
check("句首缺时间向前补", got2[0]["t1"] == 1.0, got2[0])
check("全缺时间就原样返回", A.interpolate([{"ch": "啊", "t0": None, "t1": None}])[0]["t0"] is None)

# ── 6. 贴合窗口 ───────────────────────────────────────────────────────────
print("\n[6] fit_to_span：差得多才拉，差得少不动")
near = entries("甲乙丙", 0.0, 0.2)     # 0.0–0.6
A.fit_to_span(near, 0.0, 0.62, tol=0.08)
check("差 0.02 不动", near[0]["t0"] == 0.0 and near[-1]["t1"] == 0.6)
far = entries("甲乙丙", 0.0, 0.2)       # 0.0–0.6 → 拉到 1.0–1.6
A.fit_to_span(far, 1.0, 1.6)
check("差 1.0 要拉", abs(far[0]["t0"] - 1.0) < 1e-6, far[0])
check("末字收到窗口尾", abs(far[-1]["t1"] - 1.6) < 1e-6, far[-1])
check("拉完仍然单调", all(far[k]["t1"] <= far[k + 1]["t0"] + 1e-6 for k in range(len(far) - 1)))
one = entries("甲", 0.0, 0.2)
A.fit_to_span(one, 5.0, 6.0)
check("只有一个字不瞎拉", one[0]["t0"] == 0.0)
check("窗口非法就原样返回", A.fit_to_span(entries("甲", 0.0), 2.0, 1.0)[0]["t0"] == 0.0)

# ── 7. 静音检测（合成波形，不碰磁盘）──────────────────────────────────────
print("\n[7] audio_silences：从波形里量气口")
try:
    import numpy as np
    sr = 16000
    loud = (np.sin(np.arange(int(sr * 0.5)) * 0.05) * 0.4).astype(np.float32)
    quiet = np.zeros(int(sr * 0.3), dtype=np.float32)
    sig = np.concatenate([loud, quiet, loud])
    sil = A.audio_silences(sig, sr=sr)
    check("找出一段静音", len(sil) == 1, sil)
    check("静音起点约 0.5s", abs(sil[0][0] - 0.5) < 0.04, sil[0])
    check("静音长度约 0.3s", abs((sil[0][1] - sil[0][0]) - 0.3) < 0.04, sil[0])
    check("太短的静音不算", A.audio_silences(
        np.concatenate([loud, np.zeros(int(sr * 0.04), dtype=np.float32), loud]), sr=sr) == [])
    check("空波形返回空", A.audio_silences(np.zeros(0, dtype=np.float32), sr=sr) == [])
except ImportError:
    check("numpy 可用", False, "这台机器没有 numpy，静音检测没法测")

# ── 8. 静音 → 断点 ────────────────────────────────────────────────────────
print("\n[8] stops_from_silences：断点落在哪个字之后")
es = entries("一二三四五", 0.0, 0.2)      # 0–1.0
st = A.stops_from_silences(es, [(0.42, 0.58, -60.0)])
check("断在第二个字后", st and st[0]["after"] == 1, st)
check("gap 记的是静音长度", st and abs(st[0]["gap"] - 0.16) < 1e-6, st)
check("句尾静音不算断点", A.stops_from_silences(es, [(1.0, 1.4, -60.0)]) == [])
check("句首静音不算断点", A.stops_from_silences(es, [(0.0, 0.1, -60.0)]) == [])
check("同一字后只留最长", [s["gap"] for s in A.stops_from_silences(
    es, [(0.42, 0.48, -60.0), (0.42, 0.58, -60.0)])] == [0.16])
check("太短的静音不用", A.stops_from_silences(es, [(0.42, 0.46, -60.0)]) == [])
check("空输入返回空", A.stops_from_silences([], [(0.0, 0.2, -60.0)]) == [])

# ── 9. 断行 ───────────────────────────────────────────────────────────────
print("\n[9] plan_lines：气口优先、字数兜底")
cs = entries("一" * 30, 0.0, 0.1)
lines = A.plan_lines(cs, [], max_chars=10)
check("没有停顿就按字数断", [ln["n"] for ln in lines] == [10, 10, 10], [ln["n"] for ln in lines])
lines = A.plan_lines(cs, [{"after": 5, "gap": 0.3, "at": 0.5}], max_chars=10)
check("够长且到气口就断", lines[0]["n"] == 6, [ln["n"] for ln in lines])
check("断在气口上的行标了 at_stop", lines[0]["at_stop"] is True)
short = entries("一二三四", 0.0, 0.2)
lines = A.plan_lines(short, [{"after": 1, "gap": 0.3, "at": 0.4}], max_chars=20)
check("太短不在气口断", len(lines) == 1, [ln["n"] for ln in lines])
tail = entries("一" * 12, 0.0, 0.1)
lines = A.plan_lines(tail, [{"after": 8, "gap": 0.3, "at": 0.9}], max_chars=20, min_ratio=0.4)
check("不留下两字尾巴", all(ln["n"] >= 4 or k == 0 for k, ln in enumerate(lines)),
      [ln["n"] for ln in lines])
check("断行文字等于原字拼接", "".join(ln["text"] for ln in A.plan_lines(cs, [], 10)) == "一" * 30)
check("每行都有起止时间", all(ln["t0"] is not None and ln["t1"] is not None
                          for ln in A.plan_lines(cs, [], 10)))
check("空输入没有行", A.plan_lines([], [], 10) == [])

# ── 9b. 三档断行：气口 > 标点 > 字数 ────────────────────────────────────────
# 这一组的由来是一条实测：edge-tts 会把"这一批不加功能，只让字幕跟着声音走"念成
# 一整段，逗号处能量一刀没掉——**句内根本没有可测的气口**。只剩"气口 or 20 字硬断"
# 两条路时，一条 45 字带三处逗号的稿子会在第 20 个字中间被切开。所以补一档"标点弱断"。
print("\n[9b] 三档断行：没有气口时退回稿子的逗号")
check("逗号位置换算成字下标", A.punct_weak("这一批不加功能，只让") == [6],
      A.punct_weak("这一批不加功能，只让"))
check("多个逗号都要", A.punct_weak("甲，乙，丙") == [0, 1])
check("句末标点不算弱断点", A.punct_weak("甲乙。丙") == [])
check("开头就是逗号不记", A.punct_weak("，甲乙") == [])
check("顿号分号都算", A.punct_weak("甲、乙；丙") == [0, 1])
check("没有标点返回空", A.punct_weak("甲乙丙") == [])
check("空值不炸", A.punct_weak(None) == [])
# 26 字一句话、第 7 个字后有逗号：max_chars=20
long_cs = entries("这一批不加功能只让字幕跟着声音走的第二十天", 0.0, 0.1)
no_weak = A.plan_lines(long_cs, [], max_chars=20, weak=[])
with_weak = A.plan_lines(long_cs, [], max_chars=20, weak=A.punct_weak("这一批不加功能，只让字幕跟着声音走的第二十天"))
check("没有弱断点时在第 20 字硬切", no_weak[0]["n"] == 20, [ln["n"] for ln in no_weak])
check("有弱断点时断在逗号后", with_weak[0]["n"] == 7, [ln["n"] for ln in with_weak])
check("标点断的行标了 at_weak", with_weak[0]["at_weak"] is True)
check("标点断的行不算气口断", with_weak[0]["at_stop"] is False)
check("两档断行文字都不丢字", "".join(ln["text"] for ln in with_weak) ==
      "".join(c["ch"] for c in long_cs))
# 气口优先：气口在第 12 字之后，逗号在第 7 字之后，两者都够长 → 应该在气口断
mixed = A.plan_lines(long_cs, [{"after": 11, "gap": 0.4, "at": 1.2}], max_chars=20,
                     weak=[6])
check("气口比标点优先", mixed[0]["n"] == 12, [ln["n"] for ln in mixed])
check("气口断的行 at_stop 为真", mixed[0]["at_stop"] is True)
# 硬断前回退：一行攒到 20 字，但前一个字正好在逗号上 → 让这一行短一点
back = A.plan_lines(entries("一" * 30, 0.0, 0.1), [], max_chars=20, weak=[17])
check("硬断前回退到最近标点", back[0]["n"] == 18, [ln["n"] for ln in back])
# 太靠前的标点不认：一行还不到 max_chars * min_ratio 就不许断
tiny = A.plan_lines(entries("一" * 30, 0.0, 0.1), [], max_chars=20, weak=[2])
check("太靠前的标点不断", tiny[0]["n"] == 20, [ln["n"] for ln in tiny])
# 末尾两字不留行：第 28 字后是逗号，断开会剩两字尾巴
tailw = A.plan_lines(entries("一" * 30, 0.0, 0.1), [], max_chars=20, weak=[27])
check("不按标点切出两字尾巴", all(ln["n"] >= 4 or k == 0 for k, ln in enumerate(tailw)),
      [ln["n"] for ln in tailw])

# ── 10. 有声窗口 ──────────────────────────────────────────────────────────
print("\n[10] voiced_span：把 TTS 的尾静音剥掉")
va, vb = A.voiced_span([(0.0, 0.2, -90.0), (1.62, 2.8, -100.0)], 0.0, 2.448)
check("句首静音剥掉", abs(va - 0.2) < 1e-6, va)
check("句尾静音剥掉", abs(vb - 1.62) < 1e-6, vb)
va, vb = A.voiced_span([], 0.0, 2.448)
check("没静音就不动", (va, vb) == (0.0, 2.448))

# ── 11. 气口网格量化 ──────────────────────────────────────────────────────
print("\n[11] quantize_to_pauses：时间听波形、字序听 ASR")
es = entries("这一批不加功能只要每一份产物都说清楚", 2.6, 0.15)   # ASR 把静音摊进了字里
A.quantize_to_pauses(es, [(3.76, 4.08, -68.0)], 2.6, 5.0)
gap_at = [k for k in range(len(es) - 1) if es[k]["t1"] <= 3.77 and es[k + 1]["t0"] >= 4.07]
check("气口处出现真正的空档", 0 < len(gap_at) <= 1, gap_at)
check("量化后仍然单调", all(es[k]["t1"] <= es[k + 1]["t0"] + 1e-6 for k in range(len(es) - 1)))
check("量化后不出界", es[0]["t0"] >= 2.6 - 1e-6 and es[-1]["t1"] <= 5.0 + 1e-6)
check("没有静音就原样返回", A.quantize_to_pauses(entries("甲乙", 0.0), [], 0.0, 1.0)[0]["t0"] == 0.0)

# ── 12. 端到端形状 ────────────────────────────────────────────────────────
print("\n[12] build_align：一份造出来的完整输入")
narr = {"sentences": [{"i": 1, "text": "木鱼工作室的第十九天。"},
                      {"i": 2, "text": "这一批不加功能，只让每一份产物都说清楚自己是谁。"}]}
voice = {"sentences": [{"i": 1, "text": "木鱼工作室的第十九天。", "start": 0.0, "end": 2.4},
                       {"i": 2, "text": "这一批…", "start": 2.6, "end": 9.0}]}
asr = {"chars": ch("墓于工作室的第十九天", 0.0, 0.12) + ch("这一批不加功能只让每一份产物都说清楚自己是谁", 2.6, 0.14),
       "dur": 9.0}
doc = A.build_align(narr, voice, asr, max_chars=20, silences=[])
check("ok 为真", doc["ok"] is True, doc.get("why"))
check("总字数 = 稿子字数", doc["summary"]["chars"] == 10 + 22, doc["summary"]["chars"])
check("同音记 2 个（木/墓、鱼/于）", doc["summary"]["homo"] == 2, doc["summary"]["homo"])
check("没有漏念", doc["summary"]["missed"] == 0, doc["summary"]["missed"])
check("覆盖率 100%", doc["summary"]["cover"] == 1.0)
check("句子数对齐", len(doc["sentences"]) == 2)
check("每句都有 cover", all("cover" in s for s in doc["sentences"]))
check("chars 覆盖全部句的字", len(doc["chars"]) == doc["summary"]["chars"])
check("lines 非空", len(doc["lines"]) > 0)
check("lines 时间不倒退", all(doc["lines"][k]["t1"] <= doc["lines"][k + 1]["t0"] + 1e-6
                          for k in range(len(doc["lines"]) - 1)), doc["lines"])

bad = A.build_align(narr, voice, {"chars": [], "dur": 9.0}, silences=[])
check("识别为空时 ok 为假", bad["ok"] is False)
check("识别为空时不给 lines", bad["lines"] == [])
check("识别为空时的 why 说人话", "识别" in bad["why"] or "一个字" in bad["why"], bad["why"])
half = A.build_align(narr, voice, {"chars": ch("墓于工作室", 0.0, 0.2), "dur": 9.0}, silences=[])
check("覆盖率过低时 ok 为假", half["ok"] is False, half.get("summary"))
check("覆盖率过低时不给 lines", half["lines"] == [])

# ── 13. cue 转换 ──────────────────────────────────────────────────────────
print("\n[13] lines_as_cues：T5 直接能用的形状")
cues = A.lines_as_cues(doc)
check("cues 数量等于行数", len(cues) == len(doc["lines"]))
check("每条都有 text", all(c["text"] for c in cues))
check("时间不倒退", all(cues[k]["end"] <= cues[k + 1]["start"] + 1e-6 for k in range(len(cues) - 1)))
check("ok 为假时给空表", A.lines_as_cues(bad) == [])
check("非字典给空表", A.lines_as_cues(None) == [])
rev = {"ok": True, "lines": [{"text": "甲乙", "t0": 2.0, "t1": 1.0}]}
check("倒挂的区间被修好", A.lines_as_cues(rev)[0]["end"] > A.lines_as_cues(rev)[0]["start"])
overlap = {"ok": True, "lines": [{"text": "甲", "t0": 0.0, "t1": 1.0},
                                 {"text": "乙", "t0": 0.5, "t1": 2.0}]}
got = A.lines_as_cues(overlap)
check("重叠的区间被推开", got[1]["start"] >= got[0]["end"] - 1e-6, got)

# ── 14. 降级：读不到文件也不抛 ─────────────────────────────────────────────
print("\n[14] run_align：坏输入一律 ok:false，不抛")
tmp = Path(tempfile.mkdtemp(prefix="p59_"))
r = A.run_align(tmp / "nope.json", tmp / "nope2.json", tmp / "nope.m4a")
check("缺文件不抛异常", isinstance(r, dict) and r["ok"] is False)
check("缺文件有 why", bool(r.get("why")))
(tmp / "n.json").write_text(json.dumps(narr), encoding="utf-8")
(tmp / "v.json").write_text(json.dumps(voice), encoding="utf-8")
r2 = A.run_align(tmp / "n.json", tmp / "v.json", tmp / "nope.m4a")
check("缺音轨判没音轨", r2["ok"] is False and "音轨" in r2["why"], r2.get("why"))
check("降级结构字段齐全", all(k in r2 for k in ("summary", "sentences", "chars", "stops", "lines")))

# ── 汇总 ──────────────────────────────────────────────────────────────────
print("\n%s 共 %d 项，失败 %d 项" % ("FAIL" if FAILS else "PASS", CHECKS[0], len(FAILS)))
if FAILS:
    for f in FAILS:
        print("  - " + f)
sys.exit(1 if FAILS else 0)
