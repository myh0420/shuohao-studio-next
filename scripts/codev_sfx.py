#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""codev_sfx：给代码视频加一层"动作音"（P123）。

为什么只加三个音
----------------
Fotor 那类片子的"高级感"有一半来自音效：进场呼一声、数字落定"嗒"一下、转场收
一下。这三个动作覆盖了信息型 MG 里 90% 的声音事件，再往上堆（纸张、机械、气氛
长音）就不是"信息片"的语汇了，而且素材与授权成本立刻上来。零素材是本项目的硬
约束之一，所以三个音全部现场合成。

为什么并进配乐轨而不是单开一轨
------------------------------
C6 的混音链是 `codev_voice.mix_args(music, voice, total, loud)`：两个输入、一条
filter_complex，被 P114/P115 的响度判据盯死。若再插一个输入，得同时改滤镜链、
响度链和"缺一个输入怎么办"的三处分支。这里改成**先把音效叠进底乐**（`mix_bed`），
C6 仍然只看到一条 music——判据、账、回落逻辑一处都不用动。
"""
from __future__ import annotations

import math
import wave
from pathlib import Path

import numpy as np

RATE = 44100
KINDS = ("in", "tick", "out")
# 三个动作音的默认响度（相对总增益）：进场比落定响，收尾介于中间。
GAIN = {"in": 0.50, "tick": 0.22, "out": 0.38}
# 事件最小间隔：比这更近的两个同类事件只留一个，否则听感是"嗡"而不是"嗒"。
MERGE_SEC = 0.045
SEED = 11

# ── 三套动作音（P124）────────────────────────────────────────────────
# 为什么要有套子：同样是"数字落定"，知识讲解里那一声该是干硬的"嗒"，悬疑/文字
# 块多的片子里该是闷一点的"笃"。三个音的**事件规则一处不动**——事件由镜表决定，
# 套子只决定"同一个动作听起来是什么材质"。这样改套子不会改片子节奏，也不会让
# 账里的"几个音"变来变去。
#
# 为什么配乐已有三档底子（pad/piano/pulse）还要单独一套分类：配乐是按"这条片
# 要不要有律动"分的（数据块多就给脉冲），音效是按"这个动作该多硬"分的。两者
# 相关性高但不是同一件事，硬绑在一起，以后改配乐就会顺手改掉音效的手感。
KITS = {
    # 默认：中性信息片。三个音都不抢，进场的扫频留一层低通噪声当"呼气"。
    "pad": {
        "in": {"f0": 1200.0, "f1": 3200.0, "dur": 0.34, "noise": 0.55,
               "attack": 0.05, "decay": 7.0},
        "tick": {"f1": 1760.0, "f2": 3520.0, "dur": 0.075, "attack": 0.002, "decay": 55.0},
        "out": {"f1": 110.0, "f2": 55.0, "dur": 0.55, "attack": 0.01, "decay": 6.5},
    },
    # 数据块多：更短、更高、衰减更快——听感是"利"，配密一点的条形与折线。
    "data": {
        "in": {"f0": 1500.0, "f1": 3600.0, "dur": 0.26, "noise": 0.34,
               "attack": 0.03, "decay": 9.0},
        "tick": {"f1": 1980.0, "f2": 3960.0, "dur": 0.055, "attack": 0.001, "decay": 70.0},
        "out": {"f1": 130.0, "f2": 65.0, "dur": 0.42, "attack": 0.008, "decay": 8.0},
    },
    # 文字块多：更长、更低、更软——听感是"呼 / 笃 / 收"，不跟人声抢。
    "soft": {
        "in": {"f0": 900.0, "f1": 2400.0, "dur": 0.44, "noise": 0.72,
               "attack": 0.08, "decay": 5.0},
        "tick": {"f1": 1320.0, "f2": 2640.0, "dur": 0.105, "attack": 0.004, "decay": 34.0},
        "out": {"f1": 98.0, "f2": 49.0, "dur": 0.72, "attack": 0.014, "decay": 5.0},
    },
}
KIT_NAMES = ("pad", "data", "soft")
KIT_DEFAULT = "pad"
KIT_AUTO = "auto"
KIT_CN = {"pad": "中性", "data": "数据", "soft": "文字"}
# 哪些镜型算"数据块"、哪些算"文字块"。步骤镜归文字块：它是纯文字列表。
KIT_PREF = {"data": ("kpi", "bars", "line"), "soft": ("title", "quote", "steps")}


def _f(v, d=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def norm_kit(v):
    """把外部传进来的套子收成一个合法值：pad / data / soft / auto。

    和 `codev_music.norm_bed` 同一个理由：这个值从页面下拉、配置白名单、试片
    命令行三处进来，各自写一遍"认不出回退"必然写岔。统一在这里定。
    """
    k = str(v if v is not None else KIT_AUTO).strip().lower()
    if k in ("", KIT_AUTO):
        return KIT_AUTO
    return k if k in KITS else KIT_DEFAULT


def pick_kit(edit):
    """按镜型挑一套动作音：返回 (kit, why, votes)。判法和配乐挑底子同构。

    * 每镜按 type 归到"数据块 / 文字块"，认不得的 type 不投票；
    * 某一类严格过半才给它，都不过半就 `pad`（中性那套最不会错）；
    * 理由写成一句能复核的话：多少镜、多少票、为什么是它。
    """
    shots = (edit or {}).get("shots") or []
    n = len(shots)
    by_type = {}
    score = {"data": 0, "soft": 0}
    for s in shots:
        typ = str((s or {}).get("type") or "").strip().lower()
        by_type[typ] = by_type.get(typ, 0) + 1
        for kit, types in KIT_PREF.items():
            if typ in types:
                score[kit] += 1
                break
    votes = {"n": n, "by_type": by_type, "score": dict(score)}
    if n <= 0:
        return KIT_DEFAULT, "镜表是空的，用%s套" % KIT_CN[KIT_DEFAULT], votes
    valid = sum(score.values())
    if valid <= 0:
        return (KIT_DEFAULT,
                "%d 镜的镜型都不在数据块/文字块里，用%s套" % (n, KIT_CN[KIT_DEFAULT]),
                votes)
    for kit in ("data", "soft"):
        if 2 * score[kit] > valid:
            why = ("%d 镜里 %d 镜是%s块——占有效票的 %d%%，过半 → %s套"
                   % (n, score[kit], KIT_CN[kit],
                      int(round(100.0 * score[kit] / valid)), KIT_CN[kit]))
            return kit, why, votes
    return (KIT_DEFAULT,
            "%d 镜里数据块 %d、文字块 %d，谁都没过半 → %s套"
            % (n, score["data"], score["soft"], KIT_CN[KIT_DEFAULT]),
            votes)


def events(edit):
    """从剪辑表算声音事件：[(t_sec, kind, gain)]，按时间升序、同类合并。

    规则刻意保守：只在"观众会期待一声"的地方放，不在每帧变化处放。
    """
    shots = (edit or {}).get("shots") or []
    ev = []
    for sh in shots:
        t0 = _f(sh.get("t0"), 0.0)
        ev.append((t0, "in", GAIN["in"]))
        if sh.get("type") == "kpi":
            # 数字滚动是 0.15–1.05s（scenes/codev.js 里那一行），落定在 1.05
            ev.append((t0 + 1.05, "tick", GAIN["tick"]))
        elif sh.get("type") == "bars":
            for i, _it in enumerate(sh.get("items") or []):
                # 条形逐条生长：0.25 + i*0.13 起，0.6 秒长完
                ev.append((t0 + 0.25 + i * 0.13 + 0.6, "tick", GAIN["tick"] * 0.85))
    if shots:
        last = shots[-1]
        ev.append((max(0.0, _f(last.get("t1"), 0.0) - 0.25), "out", GAIN["out"]))
    ev.sort(key=lambda x: x[0])
    out = []
    for t, k, g in ev:
        if t < 0:
            continue
        if out and out[-1][1] == k and t - out[-1][0] < MERGE_SEC:
            continue
        out.append((round(t, 4), k, round(g, 3)))
    return out


def _env(n, attack=0.02, decay=6.0):
    """归一化包络：短起音 + 指数衰减（n 个采样）。"""
    t = np.arange(n, dtype=np.float32) / RATE
    a = np.clip(t / max(attack, 1e-4), 0.0, 1.0)
    return (a * np.exp(-decay * t)).astype(np.float32)


def synth(kind, rng=None, kit=KIT_DEFAULT):
    """合成单个动作音，返回 mono float32。同一 seed + 同一套子下逐采样可复现。"""
    rng = rng or np.random.default_rng(SEED)
    k = kit if kit in KITS else KIT_DEFAULT
    p = KITS[k][kind if kind in KINDS else "tick"]
    if kind == "in":
        n = int(p["dur"] * RATE)
        t = np.arange(n, dtype=np.float32) / RATE
        # f0 上滑到 f1 的扫频 + 一层噪声（噪声量由套子定），听感是"呼——"
        f = p["f0"] + (p["f1"] - p["f0"]) * (t / (n / RATE))
        ph = 2 * math.pi * np.cumsum(f) / RATE
        tone = np.sin(ph).astype(np.float32) * 0.5
        noise = rng.standard_normal(n).astype(np.float32)
        # 一阶低通：别让噪声听起来像"沙"
        lp = np.zeros(n, dtype=np.float32)
        prev = 0.0
        for i in range(n):
            prev = prev + 0.25 * (noise[i] - prev)
            lp[i] = prev
        x = tone + lp * float(p["noise"])
        x *= _env(n, attack=p["attack"], decay=p["decay"])
        return np.clip(x, -1.0, 1.0)
    if kind == "tick":
        n = int(p["dur"] * RATE)
        t = np.arange(n, dtype=np.float32) / RATE
        x = (np.sin(2 * math.pi * p["f1"] * t) * 0.7
             + np.sin(2 * math.pi * p["f2"] * t) * 0.25).astype(np.float32)
        x *= _env(n, attack=p["attack"], decay=p["decay"])
        return np.clip(x, -1.0, 1.0)
    # out：低频收尾
    n = int(p["dur"] * RATE)
    t = np.arange(n, dtype=np.float32) / RATE
    x = (np.sin(2 * math.pi * p["f1"] * t) * 0.7
         + np.sin(2 * math.pi * p["f2"] * t) * 0.4).astype(np.float32)
    x *= _env(n, attack=p["attack"], decay=p["decay"])
    return np.clip(x, -1.0, 1.0)


def build(edit, audio_dir, gain=1.0, seed=SEED, kinds=None, kit=KIT_AUTO):
    """按事件表铺一条与成片等长的音效轨，写 `sfx.wav`，返回账。

    `kit`（P124）：`auto` 就按镜型投票（见 `pick_kit`），也可以钉死 pad/data/soft。
    套子只改音色与长短，事件规则一处不动。
    """
    total = _f((edit or {}).get("total_sec"), 0.0)
    if total <= 0:
        return {"n": 0, "skipped": "表里没有总时长"}
    want = norm_kit(kit)
    kit_votes = None
    if want == KIT_AUTO:
        used, kit_why, kit_votes = pick_kit(edit)
    else:
        used, kit_why = want, "按配置钉死 %s套" % KIT_CN.get(want, want)
    kinds = set(kinds or KINDS)
    ev = [e for e in events(edit) if e[1] in kinds]
    n = int(round(total * RATE))
    track = np.zeros(n, dtype=np.float32)
    rng = np.random.default_rng(int(seed))
    cache = {}
    by_kind = {}
    for t, k, g in ev:
        if k not in cache:
            cache[k] = synth(k, np.random.default_rng(int(seed) + KINDS.index(k) * 977), used)
        clip = cache[k]
        s = int(round(t * RATE))
        if s >= n:
            continue
        e = min(n, s + len(clip))
        track[s:e] += clip[:e - s] * float(g) * float(gain)
        by_kind[k] = by_kind.get(k, 0) + 1
    peak = float(np.max(np.abs(track))) if n else 0.0
    # 音效层整体不响过底乐：峰值夹到 0.55。它只负责"点"，不负责"铺"。
    if peak > 0.55:
        track *= 0.55 / peak
        peak = 0.55
    p = Path(audio_dir)
    p.mkdir(parents=True, exist_ok=True)
    dst = p / "sfx.wav"
    _write_stereo(track, dst)
    return {"n": len(ev), "by_kind": by_kind, "peak": round(peak, 4),
            "sec": round(total, 3), "bytes": dst.stat().st_size,
            "wav": dst.name, "seed": int(seed), "gain": round(float(gain), 3),
            "kit": used, "kit_why": kit_why, "kit_votes": kit_votes,
            # P124：事件表跟着账落盘，导出时间条图与"某一声在几秒"都能复核，
            # 不必再跑一遍 events()。上限 200 条，防一张超长表把 json 写爆。
            "events": [{"t": round(t, 3), "k": k, "g": round(g, 3)} for t, k, g in ev][:200]}


def _write_stereo(mono, path):
    """16bit / 44.1k / 立体声（与 codev_music.write_wav 同规格，混音时不必重采样）。"""
    x = np.asarray(mono, dtype=np.float32)
    left = x
    right = np.concatenate([np.zeros(4, dtype=np.float32), x[:-4]]) * 0.7 + x * 0.3
    st = np.clip(np.stack([left, right], axis=1), -1.0, 1.0)
    pcm = (st * 32767.0).astype("<i2")
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".part")
    with wave.open(str(tmp), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm.tobytes())
    tmp.replace(path)
    return path


def _read(path):
    with wave.open(str(path), "rb") as w:
        ch, sw, sr, nf = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        raw = w.readframes(nf)
    if sw != 2:
        raise ValueError("只吃 16bit wav（%s 是 %dbit）" % (Path(path).name, sw * 8))
    a = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    if ch == 2:
        a = a.reshape(-1, 2)
    elif ch == 1:
        a = np.stack([a, a], axis=1)
    else:
        raise ValueError("声道数不认识：%d" % ch)
    return a, sr


def mix_bed(music_path, sfx_path, out_path, sfx_gain=1.0):
    """把音效叠进配乐，出一条 `bed.wav`（C6 拿它当 music 用）。

    两条轨采样率必须一致（都是本项目自己生成的 44.1k）。长度以长的为准，短的补 0
    ——底乐本来就与成片等长，音效也是，所以这条分支只兜"差半帧"的边界。
    """
    m, sr_m = _read(music_path)
    s, sr_s = _read(sfx_path)
    if sr_m != sr_s:
        raise ValueError("采样率不一致（配乐 %d / 音效 %d）" % (sr_m, sr_s))
    n = max(len(m), len(s))
    bed = np.zeros((n, 2), dtype=np.float32)
    bed[:len(m)] += m
    bed[:len(s)] += s * float(sfx_gain)
    pk = float(np.max(np.abs(bed))) if n else 0.0
    clipped = False
    if pk > 0.99:
        bed *= 0.99 / pk
        clipped = True
    pcm = (np.clip(bed, -1.0, 1.0) * 32767.0).astype("<i2")
    out_path = Path(out_path)
    tmp = out_path.with_suffix(out_path.suffix + ".part")
    with wave.open(str(tmp), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(sr_m)
        w.writeframes(pcm.tobytes())
    tmp.replace(out_path)
    return {"sec": round(n / float(sr_m), 3), "peak_in": round(pk, 4),
            "clipped": clipped, "bytes": out_path.stat().st_size,
            "wav": out_path.name, "sfx_gain": round(float(sfx_gain), 3)}


def main(argv=None):
    """命令行自测：只用一份最小表跑一遍，看一眼账。"""
    import json
    import sys
    argv = list(sys.argv[1:] if argv is None else argv)
    _edit = {"total_sec": 25.0, "shots": [
        {"type": "title", "t0": 0, "t1": 3},
        {"type": "kpi", "t0": 3, "t1": 9},
        {"type": "bars", "t0": 15, "t1": 22, "items": [1, 2, 3]},
        {"type": "quote", "t0": 22, "t1": 25},
    ]}
    info = build(_edit, argv[0] if argv else ".", gain=1.0)
    print(json.dumps(info, ensure_ascii=False))


if __name__ == "__main__":
    main()
