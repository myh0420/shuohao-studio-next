#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""原稿 ↔ 声音对齐（P59）：把"稿子里的第几个字"钉到"成片第几秒"。

为什么要有这一步
----------------
到 P58 为止，字幕的时间轴是**句**级的：一句话一个 cue，行内再按字数硬断
（`finalize.build_ass` 的 `max_chars`）。这带来两个问题：

1. **断行不看气口**。20 字一行是按标点和字数切的，念到哪儿正好停顿、观众
   眼睛该在哪换行，稿子本身并不知道——只有声音知道。
2. **念漏念错没人发现**。TTS 把"由哪一版代码生出来的"念成别的、或者整句
   被吞掉，只要 voice.json 的时长还在，下游一路都是绿的。

这一步用本机 faster-whisper 的词级时间戳，做一次"稿子字符序列 ↔ 识别字符
序列"的对齐，产出三样东西：

* `chars[]`：稿子里每个字在成片里的 `[t0, t1]`（对齐上的用 ASR 时间，没对齐
  上的用邻居插值，`how` 字段说明是哪一种）；
* `stops[]`：句内的真实停顿点（相邻字之间的静默 ≥ `--min-gap`）；
* `lines[]`：按停顿切出来的字幕行，带自己的起止时间——T5 可以直接拿它当 cue，
  不必再按字数硬断。断行分三档：真气口 > 稿子里的逗号 > 字数硬断（见
  `plan_lines()`；为什么必须有中间那一档，见 `WEAK_PUNCT` 的注释）。

设计上的三条硬规矩
------------------
* **只读**：不碰源文件，产物只写到 `--out` 指定的位置（调用方给的是本次
  output_dir，台账会把它记成 produced）。
* **能降级**：引擎没装 / 模型下不下来 / 音频解不开，一律 `ok:false` 加一句
  `note` 返回，**不抛异常**——对齐是增强项，不该让一条已经渲好的片子报废。
* **按句对齐，不做全文 DP**：全文 DP 是 O(n²)，3000 字的口播就是 900 万格，
  Python 跑不动；而一句之内的字序几乎不会跨句漂移。跨句用"中点落在哪句"
  先分派，句内再做 Needleman-Wunsch。

用法：
  python align_script.py --narration narration.json --voice voice.json \\
      --audio voice/full.m4a --out align.json [--max-chars 20] [--min-gap 0.15]

输出（stdout 也是这份 JSON）：见 `build_align()` 的 docstring。
退出码：0 成功（含"降级成功"）；2 参数问题；3 引擎没装；4 模型不可用；5 转写出错。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DEPS = ROOT / ".deps" / "asr"
DEFAULT_MODEL_DIR = ROOT / ".deps" / "models"

# 对齐代价：替换比缺字贵一点点。反了会怎样？——把"念错一个字"判成"漏一个字 + 多一个
# 字"，problems 里就会多出一条噪音。1.0 / 1.1 这组数在 200 句真语料上没出过错位。
COST_SUB = 1.0
COST_GAP = 1.1

# 同音替换的代价：0.25 —— 比"替换"(1.0) 便宜得多，比"相等"(0) 贵一点。
# 为什么要专门留这一档：`small` 模型对同音字几乎必错（实测把"木鱼"听成"墓于"），
# 而稿子和声音其实一个音都没差。不区分的话，一条完全正确的 TTS 音频会被报出
# "念错两个字"，人会立刻学会忽略这个报警——报警一旦不可信，比没有还坏。
COST_HOMO = 0.25

# 拼音库装在 .deps/align（pip install --target .deps/align pypinyin）。
# 没装就整体退化成"没有同音判定"，不影响其他功能。
DEPS_PINYIN = ROOT / ".deps" / "align"

# 字幕行宽的软下限：一行的字数达到 max_chars 的这个比例，才愿意在停顿处断。
# 0.4 的含义是"宁可短一点也要顺着气口"，但不允许出现"我/们"这种两字一行。
LINE_MIN_RATIO = 0.4

# 断完之后剩下的字少于这个数，就不在这个停顿处断——不然会出现"九天"这种两字一行。
# 一行 20 字的字幕里出现两字的尾巴，比不断还难看。
LINE_TAIL_MIN = 4

# 弱断点（标点）这一档的行宽下限，比气口那一档低一些：`min_ratio` 的 0.75 倍。
# 为什么可以更低——气口是"声音真的停了"，短一行会让人觉得字幕在抽搐；而逗号是
# 作者自己划的语义单位，"这一批不加功能｜只让字幕跟着声音走"里 7 个字刚刚好，
# 非要攒到 8 个字才许断，反而会在短语中间切。
LINE_WEAK_RATIO = 0.30

# 覆盖率低于这个数就不用对齐结果去断字幕——识别得这么差，说明音频根本不是这份稿子
# （或者引擎退化成别的东西），硬用只会把字幕切碎。
COVER_MIN = 0.80

# 稿子里的"弱断点"：这些标点之后允许换行。为什么需要它——实测 edge-tts 合成的语音
# **句内几乎不留可测的气口**（一句话 45 字、三处逗号，量出来的静音段只有句首/句尾，
# 逗号处能量一刀没掉）。也就是说在这条 TTS 口播链里，"气口"实际上只存在于句边界，
# 句内断行全靠字数硬切——而作者写的那几个逗号，正是他自己安排的节奏。把标点当第二档
# 断点，等于在"听不到气口"的时候退回"读得懂稿子"。
# 句号/问号/叹号不在其中：它们是句子边界，进来之前已经被句级分派切开了。
WEAK_PUNCT = "，,、；;：:—~～·…"


# ── 纯函数层（单测直接调，不碰引擎、不碰磁盘）──────────────────────────────
_PY_CACHE = {}
_PY_LIB = {"tried": False, "lazy": None}


def _pinyin_fn():
    """按需加载 pypinyin；没有就返回 None（同音判定关闭）。"""
    if _PY_LIB["tried"]:
        return _PY_LIB["lazy"]
    _PY_LIB["tried"] = True
    if DEPS_PINYIN.is_dir() and str(DEPS_PINYIN) not in sys.path:
        sys.path.append(str(DEPS_PINYIN))
    try:
        from pypinyin import lazy_pinyin
        _PY_LIB["lazy"] = lazy_pinyin
    except Exception:
        _PY_LIB["lazy"] = None
    return _PY_LIB["lazy"]


def pych(ch):
    """单字 → 不带调的拼音；不是汉字/没装库就返回 None。"""
    if not ch or ch in _PY_CACHE:
        return _PY_CACHE.get(ch)
    fn = _pinyin_fn()
    val = None
    if fn is not None:
        try:
            got = fn(str(ch))
            if got:
                val = str(got[0])
        except Exception:
            val = None
    _PY_CACHE[ch] = val
    return val


def same_sound(a, b):
    """两个字是不是同音（不比声调）。

    不比声调是有意的：TTS 念得准，但 ASR 在连读里经常把三声听成二声
    （"哪一版" vs "那一版"），连声调一起比会把这类正常现象算成念错。
    """
    if a == b:
        return True
    pa, pb = pych(a), pych(b)
    return bool(pa and pb and pa == pb)


def keep_chars(text):
    """稿子/识别文本 → 用来对齐的字符序列。

    只留 alnum（汉字本身就是 alnum）。标点、空白、换行全部丢掉：它们在两边出现
    的次数本来就不一致（TTS 会把"。"念成停顿、ASR 又可能自己补一个逗号），
    留着只会让 DP 把分数花在标点上。
    """
    return [c for c in str(text or "") if c.isalnum()]


def asr_to_chars(words):
    """ASR 词序列 → 字序列，每个字带自己的时间。

    faster-whisper 的中文词经常是 2–4 个字（"木鱼工作室"可能是一个词），
    词内没有更细的时间。按字数等分是唯一能做的近似，误差上限是
    `词长 / 字数`，对 30ms 帧的成片来说够用——字幕断行只关心"气口在哪"，
    不关心"这个字在第几毫秒起音"。
    """
    out = []
    for w in words or []:
        text = str(w.get("word") or w.get("text") or "")
        cs = keep_chars(text)
        if not cs:
            continue
        t0 = float(w.get("start") or 0.0)
        t1 = float(w.get("end") or t0)
        if t1 <= t0:
            t1 = t0 + 0.01 * len(cs)
        step = (t1 - t0) / len(cs)
        prob = w.get("probability")
        for k, ch in enumerate(cs):
            out.append({"ch": ch, "t0": round(t0 + step * k, 3),
                        "t1": round(t0 + step * (k + 1), 3),
                        "p": None if prob is None else round(float(prob), 3)})
    return out


def assign_by_mid(chars, spans, pad=0.25):
    """把 ASR 字按"中点落在哪句"分派到句子。

    必须**两趟**，这一点是踩出来的：第一版一趟走"落在 [start-pad, end+pad] 就算
    这一句"，pad=0.6 时第 2 句开头的"这一"会落进第 1 句的尾巴（两句只隔 0.18s），
    于是第 1 句多出两个"稿子里没有的音"、第 2 句报"这两个字没念"——一条完全
    正确的 TTS 音频被报成三处问题。

    第一趟只认"真落在句内"；第二趟才给落在缝里的（句间静默、句首抢拍）按最近
    距离归档。这样任何一句都不会去抢邻居的字。
    """
    buckets = {i: [] for i, _s, _e in spans}
    if not spans:
        return buckets, []
    leftover = []
    for c in chars:
        mid = (c["t0"] + c["t1"]) / 2.0
        hit = None
        for i, s, e in spans:
            if s <= mid <= e:
                hit = i
                break
        if hit is None:
            leftover.append(c)
        else:
            buckets[hit].append(c)
    for c in leftover:
        mid = (c["t0"] + c["t1"]) / 2.0
        near = min(spans, key=lambda r: 0.0 if (r[1] - pad) <= mid <= (r[2] + pad)
                   else min(abs(mid - r[1]), abs(mid - r[2])))
        buckets[near[0]].append(c)
    return buckets, []


def align_seq(src, hyp):
    """Needleman-Wunsch：稿子字序列 vs 识别字序列。

    返回 ops 列表，每项 `(kind, i, j)`，kind ∈ {"eq","homo","sub","del","ins"}：
      eq  ：src[i] 与 hyp[j] 同字（对齐上了）
      homo：同音不同字（"木鱼"被听成"墓于"）——算对齐上了，不报警
      sub ：src[i] 念成了 hyp[j]（"念错字"，两头都算有声音，要报警）
      del ：src[i] 没被念出来（"漏念"）
      ins ：hyp[j] 是稿子里没有的声音（"多念"，含口水词/识别幻觉）

    为什么不用 difflib：SequenceMatcher 求的是"最长公共子序列"，它不区分
    "整句念错"和"整句没念"，而这两件事的处置完全不同（前者改稿/改发音，
    后者查 TTS）。NW 的替换代价让"念错一个字"只花 1.0，不会被拆成两条。
    """
    # hyp 既可以是字符列表（单测），也可以是 asr_to_chars() 的 dict 列表
    hc = [(x.get("ch") if isinstance(x, dict) else x) for x in hyp]
    n, m = len(src), len(hc)
    INF = float("inf")
    # dp[i][j]：src 前 i 个字、hyp 前 j 个字的最小代价
    dp = [[INF] * (m + 1) for _ in range(n + 1)]
    bt = [[None] * (m + 1) for _ in range(n + 1)]
    dp[0][0] = 0.0
    for j in range(1, m + 1):
        dp[0][j] = dp[0][j - 1] + COST_GAP
        bt[0][j] = "ins"
    for i in range(1, n + 1):
        dp[i][0] = dp[i - 1][0] + COST_GAP
        bt[i][0] = "del"
    for i in range(1, n + 1):
        si = src[i - 1]
        for j in range(1, m + 1):
            hj = hc[j - 1]
            if si == hj:
                best, how = dp[i - 1][j - 1], "eq"
            elif same_sound(si, hj):
                best, how = dp[i - 1][j - 1] + COST_HOMO, "homo"
            else:
                best, how = dp[i - 1][j - 1] + COST_SUB, "sub"
            if dp[i][j - 1] + COST_GAP < best:
                best, how = dp[i][j - 1] + COST_GAP, "ins"
            if dp[i - 1][j] + COST_GAP < best:
                best, how = dp[i - 1][j] + COST_GAP, "del"
            dp[i][j] = best
            bt[i][j] = how
    ops = []
    i, j = n, m
    while i > 0 or j > 0:
        how = bt[i][j] or "del"
        if how in ("eq", "homo", "sub"):
            ops.append((how, i - 1, j - 1))
            i, j = i - 1, j - 1
        elif how == "del":
            ops.append(("del", i - 1, None))
            i -= 1
        else:
            ops.append(("ins", None, j - 1))
            j -= 1
    ops.reverse()
    return ops


def interpolate(entries):
    """给没有时间的字插值：`entries` 是句内的字，`t0/t1` 可能为 None。

    插值只用**句内**邻居，不跨句。跨句插值会在句间静默里安上一个"正在念的字"，
    字幕就会提前半秒出现。
    """
    n = len(entries)
    known = [k for k, e in enumerate(entries) if e.get("t0") is not None]
    if not known:
        return entries
    for k, e in enumerate(entries):
        if e.get("t0") is not None:
            continue
        prev = max((x for x in known if x < k), default=None)
        nxt = min((x for x in known if x > k), default=None)
        if prev is not None and nxt is not None:
            span = nxt - prev
            pos = (k - prev) / span
            a, b = entries[prev]["t1"], entries[nxt]["t0"]
            a = a if a is not None else entries[prev]["t0"]
            b = b if b is not None else entries[nxt]["t0"]
            t0 = a + (b - a) * pos - (b - a) / (2.0 * span)
            t1 = t0 + (b - a) / span
        elif prev is not None:
            p1 = entries[prev]["t1"] or entries[prev]["t0"]
            t0, t1 = p1, p1 + 0.08
        else:
            n0 = entries[nxt]["t0"]
            t0, t1 = max(0.0, n0 - 0.08), n0
        e["t0"], e["t1"], e["how"] = round(t0, 3), round(t1, 3), "est"
    return entries


def fit_to_span(entries, start, end, tol=0.08):
    """把句内字级时间按比例贴合到 voice.json 给出的句子起止。

    这是整份对齐里**唯一一处不信 ASR** 的地方，理由是实测：
    `small` 模型对 TTS 音频的词级时间整体偏移（第 1 句真长 2.448s，它把最后一个字
    收在 1.56s），误差接近 1 秒。句子边界不用猜——T2 合成时 mp3 的长度就是真值。
    所以句内的相对节奏用 ASR 的，绝对位置钉在句子窗口上。

    ASR 自己知道句内停顿的相对长短，按比例缩放不会把停顿抹平；只是把整句往里压。

    `tol`：两者差得还没 0.08s 就别动，免得为了几毫秒去改一堆数字（也省得单测里
    为了浮点误差打架）。
    """
    if not entries or start is None or end is None or end <= start:
        return entries
    known = [e for e in entries if e.get("t0") is not None and e.get("t1") is not None]
    if len(known) < 2:
        return entries
    a0 = min(e["t0"] for e in known)
    a1 = max(e["t1"] for e in known)
    if a1 - a0 <= 0.05:
        return entries
    if abs((a1 - a0) - (end - start)) <= tol and abs(a0 - start) <= tol:
        return entries
    k = (end - start) / (a1 - a0)
    for e in entries:
        if e.get("t0") is None or e.get("t1") is None:
            continue
        t0 = start + (e["t0"] - a0) * k
        t1 = start + (e["t1"] - a0) * k
        e["t0"] = round(max(start, t0), 3)
        e["t1"] = round(max(e["t0"] + 0.01, min(end, t1)), 3)
        e["fit"] = True
    return entries


def audio_silences(samples, sr=16000, frame=0.02, min_len=0.08, rel_db=14.0):
    """从 16k 单声道 float32 里量出静音段 `[(t0, t1, db)]`。

    为什么不用 ASR 的词间间隙：faster-whisper 对连续 TTS 语音输出的词时间是首尾
    相接的，间隙恒为 0——它是在"分配"时间，不是在"检测"停顿。气口这种信息只存在
    于波形里，必须自己量。

    判据是**相对**的：用这条音轨自己的动态范围定阈值（10% 分位当底噪、90% 分位当
    说话电平），长度 ≥ 80ms 的连续低能量段才算停顿。绝对阈值（比如 -40 dBFS）在
    loudnorm 前后会给出完全不同的答案，而"比这条片子自己的安静处更安静"是稳的。

    还要先看动态范围：p90 − p10 < 12 dB 就认为"这条音轨里根本没有停顿"，直接返回空。
    少了这道闸，一条**从头响到尾**的音频会被整条判成静音：底噪取到了说话电平，
    "底噪 + 14 dB" 比说话还高——单测里那条"太短的静音不算"就是这么炸出来的。
    """
    import numpy as np
    x = np.asarray(samples, dtype=np.float32)
    if x.size == 0:
        return []
    step = max(1, int(sr * frame))
    n = x.size // step
    if n < 3:
        return []
    fr = x[:n * step].reshape(n, step)
    rms = np.sqrt((fr * fr).mean(axis=1) + 1e-12)
    db = 20.0 * np.log10(rms + 1e-9)
    floor = float(np.percentile(db, 10))
    ceil = float(np.percentile(db, 90))
    if ceil - floor < 12.0:
        return []                      # 没有动态范围 = 没有停顿，别硬找
    thr = min(floor + rel_db, ceil - 6.0)
    quiet = db < thr
    out, run_start = [], None
    for k, q in enumerate(quiet):
        if q and run_start is None:
            run_start = k
        elif not q and run_start is not None:
            t0, t1 = run_start * frame, k * frame
            if t1 - t0 >= min_len:
                out.append((round(t0, 3), round(t1, 3), round(float(db[run_start:k].mean()), 1)))
            run_start = None
    if run_start is not None:
        t0, t1 = run_start * frame, n * frame
        if t1 - t0 >= min_len:
            out.append((round(t0, 3), round(t1, 3), round(float(db[run_start:].mean()), 1)))
    return out


def stops_from_silences(chars, silences, min_gap=0.08, lead=0.05):
    """把静音段换算成"第几个字之后可以断行"。

    静音段的中点落在哪个字的结尾之后，断点就是那个字。`lead` 是给"字尾拖音"留的
    余量：一个字念完不会立刻静下来，0.05s 之后再静才把断点记在它后面。
    """
    out = []
    if not chars or not silences:
        return out
    for t0, t1, _db in silences:
        if t1 - t0 < min_gap:
            continue
        mid = (t0 + t1) / 2.0
        k = None
        for idx, c in enumerate(chars):
            if c.get("t1") is not None and c["t1"] <= mid:
                k = idx
        if k is None or k >= len(chars) - 1:
            continue
        out.append({"after": k, "gap": round(t1 - t0, 3), "at": round(t1, 3)})
    # 同一个字后面只留最长的那个停顿
    best = {}
    for st in out:
        if st["after"] not in best or st["gap"] > best[st["after"]]["gap"]:
            best[st["after"]] = st
    return [best[k] for k in sorted(best)]


def quantize_to_pauses(entries, silences, va, vb, eps=0.02):
    """把字级时间"贴"到真实的气口网格上。

    为什么要这一步：ASR 给的字级时间并不精确——它更像"把整句时长摊给这些字"。
    实测一条 TTS 音频里 5.06–5.24s 是真静音（-69 dB，0.18s），可 whisper 把这段
    静音整个算进了"都"这个字里（物 4.80–5.04，都 5.04–5.30）。照着它的时间去找
    停顿，断点会落在"每一份产｜物都…"这种词中间。

    所以分成两步：**字序听 ASR 的，时间听波形的**。
      1. 用静音把 [va, vb] 切成若干"有声段"；
      2. 每个字按它原来的中点归到某一段，段内再按时长平分。

    代价是段内的字速被抹平（同一段里语速快慢不分），换来的是断点永远落在真人换气的
    地方——字幕是给人看的，气口比毫秒重要。
    """
    if not entries or not silences:
        return entries
    segs = [[va, vb]]
    for t0, t1, _db in sorted(silences):
        if t1 <= va + eps or t0 >= vb - eps:
            continue
        a = max(va, t0)
        b = min(vb, t1)
        if b - a < eps:
            continue
        nxt = []
        for s0, s1 in segs:
            if b <= s0 or a >= s1:
                nxt.append([s0, s1])
            else:
                if a > s0:
                    nxt.append([s0, a])
                if b < s1:
                    nxt.append([b, s1])
        segs = nxt
    segs = [sg for sg in segs if sg[1] - sg[0] > 0.03]
    if not segs:
        return entries
    for e in entries:
        mid = ((e.get("t0") or va) + (e.get("t1") or va)) / 2.0
        e["_seg"] = min(range(len(segs)),
                        key=lambda k: 0.0 if segs[k][0] <= mid <= segs[k][1]
                        else min(abs(mid - segs[k][0]), abs(mid - segs[k][1])))
    for k, (s0, s1) in enumerate(segs):
        group = [e for e in entries if e.get("_seg") == k]
        if not group:
            continue
        w = (s1 - s0) / len(group)
        for n, e in enumerate(group):
            e["t0"] = round(s0 + w * n, 3)
            e["t1"] = round(s0 + w * (n + 1), 3)
    for e in entries:
        e.pop("_seg", None)
    return entries


def voiced_span(silences, start, end, eps=0.02):
    """句子窗口里"真正有声音"的起止：把句首/句尾的静音剥掉。

    必须剥，理由是一条实测：`s0001.mp3` 长 2.448s，可语音在 1.62s 就结束了，
    后头 0.8s 是 edge-tts 自己带的尾静音。voice.json 记的是 mp3 长度，不是说话长度
    ——拿它当"最后一个字的收音时间"，字幕会在人已经闭嘴之后继续挂着。

    剥完之后才是可信的窗口：ASR 的字级时间应该贴到它上面，而不是贴到 mp3 长度上。
    """
    a, b = float(start), float(end)
    for t0, t1, _db in silences or []:
        if t0 - eps <= a <= t1:          # 句首落在静音里：往后推到静音结束
            a = max(a, t1)
        if t0 <= b <= t1 + eps:          # 句尾落在静音里：往前收到静音开始
            b = min(b, t0) if t0 > a else b
    if b <= a:
        return float(start), float(end)
    return round(a, 3), round(b, 3)


def find_stops(chars, min_gap=0.15):
    """句内停顿点（按字时间的版本）：相邻两字之间，前一个念完到后一个起音之间的空档。

    保留它是因为单测和"没有音频分析"的降级路径要它。**真跑不用它**——实测
    faster-whisper 对连续 TTS 语音给出的词级时间是首尾相接的（每个词的 end 恰好
    等于下一个词的 start，间隙恒为 0.000），照它找停顿永远找到 0 个。
    真停顿得从音频能量里量，见 `audio_silences()` / `stops_from_silences()`。
    """
    out = []
    for k in range(len(chars) - 1):
        a, b = chars[k], chars[k + 1]
        if a.get("t1") is None or b.get("t0") is None:
            continue
        gap = round(b["t0"] - a["t1"], 3)
        if gap >= min_gap:
            out.append({"after": k, "gap": gap, "at": round(a["t1"], 3)})
    return out


def punct_weak(text, marks=WEAK_PUNCT):
    """稿子 → "第几个字之后可以换行"的弱断点（`keep_chars` 的下标）。

    返回的是**已经滤掉标点之后**的字序号：`"这一批不加功能，只让"` → `[6]`
    （"能"是第 7 个字，下标 6）。这样 `plan_lines` 拿到 `chars` 以后可以直接比下标，
    不需要在两边各维护一套坐标系。

    为什么标点算"弱"不算"强"：它只是作者的节奏，声音未必真停。强断点（真静音）
    永远优先；标点只在没有气口可用时补位。
    """
    out, n = [], 0
    for c in str(text or ""):
        if c.isalnum():
            n += 1
        elif c in marks and n >= 1:
            if not out or out[-1] != n - 1:
                out.append(n - 1)
    return out


def plan_lines(chars, stops, max_chars=20, min_ratio=LINE_MIN_RATIO,
               tail_min=LINE_TAIL_MIN, weak=None):
    """按停顿断字幕行。

    三档断点，优先顺序就是"离声音从近到远"：
      1. **强断点**（真静音 `stops`）：一行攒到 `max_chars * min_ratio` 个字以后，
         遇到气口就断——这是"字幕跟着声音走"的本体；
      2. **弱断点**（`weak`，稿子里的逗号顿号）：没有气口可用时按作者写的节奏断。
         必须有这一档，因为 TTS 语音句内实测量不到气口（见 `WEAK_PUNCT` 的注释），
         只剩字数硬切的话，`"这一批不加功能只让字幕跟着声音走"` 会在第 20 个字
         中间被切开；
      3. **硬断**（攒满 `max_chars`）：前两档都没等到也不能无限长。硬断之前先往回
         找一个最近的气口/标点，找到了就让这一行短一点——宁短不断词。

    最后一行不论长短都收。返回的每行带 `t0/t1`（首字起音、末字收音），T5 直接当
    cue 用——这就是"字幕跟着声音走"的全部含义，不需要在 T5 里再算一遍。
    """
    stop_at = {s["after"] for s in stops}
    weak_at = set(weak or ())
    soft_min = max(2, int(round(max_chars * min_ratio)))
    weak_min = max(2, int(round(max_chars * LINE_WEAK_RATIO)))
    lines, cur = [], []
    for k, c in enumerate(chars):
        cur.append(k)
        n_cur = len(cur)
        tail = len(chars) - k - 1
        if k in stop_at and n_cur >= soft_min and tail >= tail_min:
            lines.append(cur)
            cur = []
            continue
        if k in weak_at and n_cur >= weak_min and tail >= tail_min:
            # 气口优先的真正含义：逗号先到也不能马上断——如果这一行还装得下后面的
            # 一个气口，就等它。否则"这一批不加功能｜只让字幕…走"会被切在逗号上，
            # 而声音其实是在更后面才停的。
            head = cur[0]
            if not any(head + max_chars > s > k for s in stop_at):
                lines.append(cur)
                cur = []
                continue
        if n_cur >= max_chars:
            head = cur[0]
            cut = None
            for j in range(k - 1, head + weak_min - 2, -1):
                if j in stop_at or j in weak_at:
                    cut = j
                    break
            if cut is not None and (cut - head + 1) >= weak_min:
                lines.append([x for x in cur if x <= cut])
                cur = [x for x in cur if x > cut]
            else:
                lines.append(cur)
                cur = []
    if cur:
        lines.append(cur)
    out = []
    for idx, group in enumerate(lines):
        seg = [chars[k] for k in group]
        t0 = next((c["t0"] for c in seg if c.get("t0") is not None), None)
        t1 = next((c["t1"] for c in reversed(seg) if c.get("t1") is not None), None)
        out.append({
            "text": "".join(c["ch"] for c in seg),
            "n": len(seg),
            "t0": t0, "t1": t1,
            "at_stop": bool(group[-1] in stop_at) and idx < len(lines) - 1,
            "at_weak": bool(group[-1] in weak_at) and idx < len(lines) - 1,
        })
    # 时间兜底：句首/句尾的字如果没时间，用相邻行接上，别留 None 给下游
    for k, ln in enumerate(out):
        if ln["t0"] is None:
            prev_t1 = out[k - 1]["t1"] if k > 0 else None
            ln["t0"] = prev_t1 if prev_t1 is not None else 0.0
        if ln["t1"] is None:
            ln["t1"] = ln["t0"] + 0.4
            if k + 1 < len(out) and out[k + 1]["t0"] is not None:
                ln["t1"] = max(ln["t0"] + 0.05, out[k + 1]["t0"])
    return out


def build_align(narration, voice, asr_doc, max_chars=20, min_gap=0.15,
                elapsed_ms=None, engine=None, silences=None, min_stop=0.08):
    """核心：三份输入 → 一份对齐表。

    `narration`：T1 的 narration.json（`sentences[].text` 是稿子原文）
    `voice`    ：T2 的 voice.json（`sentences[]` 带 start/end）
    `asr_doc`  ：转写结果，只用 `words`（见 `_transcribe()`）

    返回：
      {"version":1, "ok":bool, "why":str,
       "summary":{chars, matched, cover, missed, extra, stops, lines, audio_dur},
       "sentences":[{i, text, chars, n_src, n_asr, matched, cover, missed, extra,
                     start, end, cps_decl, cps_asr}],
       "chars":[{s, ch, t0, t1, how}],
       "stops":[{s, after, gap, at}],
       "lines":[{s, text, n, t0, t1, at_stop, at_weak}]}

    `ok` 的条件：识别出来的字至少有 1 个、且整体覆盖率 ≥ COVER_MIN。不满足时
    仍然返回一份"看得见哪句没对上"的表（`ok:false`），但不给 `lines`——
    调用方据此回落到句级字幕。
    """
    src_sents = (narration or {}).get("sentences") or []
    v_sents = (voice or {}).get("sentences") or []
    vmap = {int(s.get("i") or 0): s for s in v_sents}
    asr_chars = asr_doc.get("chars") or []
    spans = [(int(s.get("i") or 0), float(s.get("start") or 0.0), float(s.get("end") or 0.0))
             for s in v_sents]
    buckets, _ = assign_by_mid(asr_chars, spans)

    out_sents, all_chars, all_stops, all_lines = [], [], [], []
    n_src = n_matched = n_asr = 0
    for s in src_sents:
        i = int(s.get("i") or 0)
        text = str(s.get("text") or "")
        src = keep_chars(text)
        hyp = buckets.get(i, [])
        ops = align_seq(src, hyp) if (src or hyp) else []
        entries, missed, extra, homo = [], [], [], []
        for kind, a, b in ops:
            if kind in ("eq", "homo", "sub"):
                h = hyp[b]
                entries.append({"ch": src[a], "t0": h["t0"], "t1": h["t1"],
                                "how": "asr", "p": h.get("p")})
                if kind == "homo":
                    homo.append({"at": a, "ch": src[a], "heard": h["ch"]})
                elif kind == "sub":
                    missed.append({"at": a, "ch": src[a], "got": h["ch"],
                                   "why": "念成了别的字"})
            elif kind == "del":
                entries.append({"ch": src[a], "t0": None, "t1": None,
                                "how": "est", "p": None})
                missed.append({"at": a, "ch": src[a], "got": None, "why": "没听到这个字"})
            else:
                extra.append({"ch": hyp[b]["ch"], "t0": hyp[b]["t0"],
                              "why": "稿子里没有这个音"})
        entries = interpolate(entries)
        vs = vmap.get(i) or {}
        # 注意不能写 `vs.get("start") or ...`：start=0.0 是合法值，`or` 会把它当假，
        # 于是跑到 entries[0] 上去取——而"这句一个字都没对上"时 entries 是空的，
        # float(None) 直接崩。这一条是单测逼出来的。
        _s0, _e0 = vs.get("start"), vs.get("end")
        start = float(_s0) if _s0 is not None else (entries[0]["t0"] if entries else 0.0)
        end = float(_e0) if _e0 is not None else (entries[-1]["t1"] if entries else start)
        # 句内时间贴到"有声音的窗口"上：窗口来自静音检测（真语音起止），
        # 不是 mp3 长度（里头含 TTS 自带的尾静音）。
        if silences is not None:
            va, vb = voiced_span(silences, start, end)
            entries = quantize_to_pauses(entries, silences, va, vb)
        else:
            entries = fit_to_span(entries, start, end)
        matched = sum(1 for e in entries if e["how"] == "asr")
        cover = (matched / len(entries)) if entries else 0.0
        # 有音频静音段就用它定气口（真跑都走这条），没有才退回字间间隙
        if silences is not None:
            stops = stops_from_silences(entries, silences, min_gap=min_stop)
        else:
            stops = find_stops(entries, min_gap=min_gap)
        # 弱断点来自稿子原文（作者写的逗号），坐标是 entries 的下标
        lines = plan_lines(entries, stops, max_chars=max_chars,
                           weak=punct_weak(text))
        for e in entries:
            all_chars.append({"s": i, "ch": e["ch"], "t0": e["t0"], "t1": e["t1"],
                              "how": e["how"]})
        for st in stops:
            all_stops.append({"s": i, "after": st["after"], "gap": st["gap"], "at": st["at"]})
        for ln in lines:
            all_lines.append({"s": i, "text": ln["text"], "n": ln["n"],
                              "t0": ln["t0"], "t1": ln["t1"],
                              "at_stop": ln["at_stop"], "at_weak": ln.get("at_weak")})
        dur = max(0.01, end - start)
        out_sents.append({
            "i": i, "text": text, "n_src": len(src), "n_asr": len(hyp),
            "chars": len(entries), "matched": matched, "cover": round(cover, 3),
            "missed": missed, "extra": extra, "homo": homo,
            "start": round(start, 3), "end": round(end, 3),
            "cps_decl": round(len(entries) / dur, 2) if entries else 0.0,
            "cps_asr": (round(len(hyp) / dur, 2) if hyp else 0.0),
        })
        n_src += len(entries)
        n_matched += matched
        n_asr += len(hyp)

    cover = (n_matched / n_src) if n_src else 0.0
    n_missed = sum(len(s["missed"]) for s in out_sents)
    n_extra = sum(len(s["extra"]) for s in out_sents)
    n_homo = sum(len(s["homo"]) for s in out_sents)
    ok = bool(n_asr) and cover >= COVER_MIN
    why = "" if ok else (
        "一个字都没识别出来" if not n_asr else
        "覆盖率 %.1f%% < %.0f%%，不用它的断行（识别可能对不上这份稿子）"
        % (cover * 100, COVER_MIN * 100))
    doc = {
        "version": 1, "ok": ok, "why": why,
        "engine": engine or {},
        "summary": {
            "chars": n_src, "matched": n_matched, "cover": round(cover, 3),
            "missed": n_missed, "extra": n_extra, "homo": n_homo,
            "stops": len(all_stops), "lines": len(all_lines) if ok else 0,
            "weak_lines": (sum(1 for ln in all_lines if ln.get("at_weak"))
                           if ok else 0),
            "silences": (len(silences) if silences is not None else None),
            "audio_dur": round(float(asr_doc.get("dur") or 0.0), 3),
            "elapsed_ms": elapsed_ms,
        },
        "sentences": out_sents,
        "chars": all_chars,
        "stops": all_stops,
        "lines": all_lines if ok else [],
    }
    return doc


def lines_as_cues(doc):
    """对齐表 → T5 的字幕 cue 列表 `[{text,start,end}]`。

    只在 `ok` 为真、且每行时间都合法时返回；否则返回 `[]`，让调用方回落到
    句级字幕。判断放在这里而不是 T5，是因为"这份对齐能不能用"只有本模块知道。
    """
    if not isinstance(doc, dict) or not doc.get("ok"):
        return []
    cues = []
    prev_end = -1.0
    for ln in doc.get("lines") or []:
        t0, t1 = ln.get("t0"), ln.get("t1")
        text = str(ln.get("text") or "")
        if not text or t0 is None or t1 is None:
            return []
        t0, t1 = float(t0), float(t1)
        if t1 <= t0:
            t1 = t0 + 0.30
        if t0 < prev_end - 0.001:      # 时间不许倒退：倒退的字幕在 libass 里会整条消失
            t0 = prev_end
            t1 = max(t1, t0 + 0.30)
        cues.append({"text": text, "start": round(t0, 3), "end": round(t1, 3)})
        prev_end = t1
    return cues


# ── 引擎层 ────────────────────────────────────────────────────────────────
def _decode(path, sr=16000):
    """ffmpeg 解成 16k 单声道 float32。不用 faster-whisper 自带 decode_audio：
    新版 PyAV 删了 `metadata_errors` 参数，一走就炸（P33 踩过）。"""
    import numpy as np
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vn", "-ac", "1",
                        "-ar", str(sr), "-f", "s16le", "-"],
                       capture_output=True, timeout=1800)
    if r.returncode != 0 or not r.stdout:
        raise RuntimeError("解码失败：%s" % (r.stderr or b"")[-200:].decode("utf-8", "replace"))
    return np.frombuffer(r.stdout, np.int16).astype(np.float32) / 32768.0


def engine_status(deps=DEFAULT_DEPS, model_dir=DEFAULT_MODEL_DIR):
    """引擎在不在、模型下没下。返回 (ok, note, meta)。"""
    deps = Path(deps)
    if deps.is_dir() and str(deps) not in sys.path:
        sys.path.append(str(deps))
    try:
        import faster_whisper
        from faster_whisper import WhisperModel  # noqa: F401
    except Exception as e:
        return False, "引擎没装好：%s（%s）" % (str(e)[:120], deps), {}
    md = Path(model_dir)
    cached = sorted(p.name for p in md.iterdir() if p.is_dir()) if md.is_dir() else []
    return True, "", {"backend": "faster-whisper",
                      "version": getattr(faster_whisper, "__version__", "?"),
                      "cached": cached}


def transcribe(audio, model_name="small", deps=DEFAULT_DEPS,
               model_dir=DEFAULT_MODEL_DIR, lang="zh"):
    """跑一次词级转写。返回 `{"ok":bool,"note":str,"chars":[{ch,t0,t1,p}],"dur":float}`。

    这里是**唯一**会抛异常的地方（引擎/模型/解码），上层 `run_align()` 统一接住
    转成 `ok:false`——对齐失败必须是可降级的，不能把任务带崩。
    """
    os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    deps = Path(deps)
    if deps.is_dir() and str(deps) not in sys.path:
        sys.path.append(str(deps))
    from faster_whisper import WhisperModel  # noqa: F401
    Path(model_dir).mkdir(parents=True, exist_ok=True)
    model = WhisperModel(model_name, device="cpu", compute_type="int8",
                         download_root=str(model_dir))
    audio = _decode(audio)
    segs, info = model.transcribe(
        audio, language=lang, beam_size=5, word_timestamps=True,
        vad_filter=True, vad_parameters={"min_silence_duration_ms": 300},
        condition_on_previous_text=False,
    )
    words = []
    for s in segs:
        for w in (getattr(s, "words", None) or []):
            words.append({"word": w.word, "start": float(w.start), "end": float(w.end),
                          "probability": getattr(w, "probability", None)})
    chars = asr_to_chars(words)
    dur = round(len(audio) / 16000.0, 3)
    return {"ok": True, "chars": chars, "words": len(words), "dur": dur,
            "lang": getattr(info, "language", lang),
            "model": model_name}


def run_align(narration_path, voice_path, audio_path, model_name="small",
              deps=DEFAULT_DEPS, model_dir=DEFAULT_MODEL_DIR, max_chars=20,
              min_gap=0.15, transcribe_fn=None):
    """串起来：读稿 → 转写 → 对齐。**永不抛**，失败一律 ok:false + why。"""
    t0 = time.perf_counter()
    try:
        narration = json.loads(Path(narration_path).read_text(encoding="utf-8"))
        voice = json.loads(Path(voice_path).read_text(encoding="utf-8"))
    except Exception as e:
        return {"version": 1, "ok": False, "why": "读不到稿子/时间轴：%s" % str(e)[:160],
                "summary": {}, "sentences": [], "chars": [], "stops": [], "lines": []}
    ok, note, meta = engine_status(deps, model_dir)
    if not ok:
        return {"version": 1, "ok": False, "why": note, "engine": meta,
                "summary": {}, "sentences": [], "chars": [], "stops": [], "lines": []}
    if not Path(audio_path).is_file():
        return {"version": 1, "ok": False, "why": "没有整条音轨：%s" % audio_path,
                "engine": meta, "summary": {}, "sentences": [], "chars": [],
                "stops": [], "lines": []}
    fn = transcribe_fn or transcribe
    try:
        asr = fn(audio_path, model_name=model_name, deps=deps, model_dir=model_dir)
    except Exception as e:
        return {"version": 1, "ok": False, "why": "转写出错：%s" % str(e)[:200],
                "engine": meta, "summary": {}, "sentences": [], "chars": [],
                "stops": [], "lines": []}
    sil = None
    try:
        import numpy as _np  # noqa: F401  _decode 里要用
        sil = audio_silences(_decode(audio_path))
    except Exception:
        sil = None          # 量不出静音不算失败：退回字间间隙，断行退化成按字数
    doc = build_align(narration, voice, asr, max_chars=max_chars, min_gap=min_gap,
                      elapsed_ms=int((time.perf_counter() - t0) * 1000),
                      engine=meta, silences=sil)
    doc["asr"] = {"words": asr.get("words"), "model": asr.get("model"),
                  "dur": asr.get("dur"), "lang": asr.get("lang")}
    return doc


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--narration", required=True)
    ap.add_argument("--voice", required=True)
    ap.add_argument("--audio", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--model", default="small")
    ap.add_argument("--deps", default=str(DEFAULT_DEPS))
    ap.add_argument("--model-dir", default=str(DEFAULT_MODEL_DIR))
    ap.add_argument("--max-chars", type=int, default=20)
    ap.add_argument("--min-gap", type=float, default=0.15)
    a = ap.parse_args(argv)

    doc = run_align(a.narration, a.voice, a.audio, model_name=a.model, deps=a.deps,
                    model_dir=a.model_dir, max_chars=a.max_chars, min_gap=a.min_gap)
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(doc, ensure_ascii=False, indent=1)
    tmp = out.with_suffix(out.suffix + ".tmp-write")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, out)
    print(text)
    if doc.get("ok"):
        return 0
    why = str(doc.get("why") or "")
    if "引擎" in why:
        return 3
    if "转写" in why or "解码" in why:
        return 5
    return 0


if __name__ == "__main__":
    sys.exit(main())
