#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""C5 配乐：按剪辑表的**镜边界**生成一条底乐（P90）。

这条支路从 P89 起就有一条静音占位（anullsrc）。静音占位不算错，但它把
"画面切了、声音没跟上"这件事藏起来了：观众看到第三镜换了，耳朵没有任何提示，
一分钟后会觉得"这视频是不是没做完"。所以 P90 补的是三样东西，按重要性排：

1. **卡点**：每镜起点一次低频下扫 + 噪声爆点。它同时干了第二件事——把镜头
   切换这件事"说出来"，让人不至于漏掉第 5 镜。
2. **铺底**：三音和弦的长音 pad，按风格换根音与音程（signal 五度明亮、
   archive 小三度偏沉、cold 空五度偏冷）。没有 pad 只有鼓点，就成了节拍器。
3. **侧链**：卡点响起的那 0.5s 把 pad 压下去再慢慢抬回来（-6dB 左右）。
   这一步不是"高级技巧"，是必须的：不压的话低频撞在一起，整条音轨会糊成一团，
   在手机外放上听起来像"有杂音"。

**口径写清楚**：这里输出的是**近似 −16 LUFS 的底乐**，不是真 LUFS。
真 LUFS 要 BS.1770 的 K 加权与门限，numpy 手写能做，但这批不做——所以账上
只报 `rms_db`（整条 RMS）与 `peak_db`，并在报告里注明"RMS 口径"。
把"我量的是 RMS"写成"−16 LUFS"才是这类凑数文档最常见的谎。

零依赖：只用 numpy + 标准库 wave。没有 scipy（本机没装，也不为这个装）。
"""
from __future__ import annotations

import json
import math
import time
import wave
from pathlib import Path

import numpy as np

RATE = 44100
BEAT = 0.5          # 镜内的轻 tick 间隔（秒），不是 BPM，只是"有点脉搏"
SEED = 20261224
DEFAULT_INTENSITY = 0.60    # 卡点强度默认档（P91）

# 三套配方：根音、音程（半音）、pad 音量、tick 音量、爆点音量
STYLE_MUSIC = {
    "signal": {"root": 110.00, "mode": (0, 7, 12, 19), "pad": 0.50, "tick": 0.10,
               "hit": 0.85, "air": 0.020},
    "archive": {"root": 98.00, "mode": (0, 3, 7, 12), "pad": 0.52, "tick": 0.09,
                "hit": 0.80, "air": 0.026},
    "cold": {"root": 87.31, "mode": (0, 7, 12), "pad": 0.46, "tick": 0.11,
             "hit": 0.90, "air": 0.016},
}
MUSIC_DEFAULT = "signal"


def _db(x):
    x = float(max(1e-9, x))
    return round(20.0 * math.log10(x), 2)


def _f(v, d=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def _recipe(style):
    k = str(style or "").strip().lower()
    return STYLE_MUSIC.get(k) or STYLE_MUSIC[MUSIC_DEFAULT]


def _pad(t, root, mode, rng):
    """三音和弦 + 一个低八度 sub。慢颤音让长音不死板。"""
    out = np.zeros_like(t)
    for i, semi in enumerate(mode):
        f = root * (2.0 ** (semi / 12.0))
        trem = 0.62 + 0.38 * np.sin(2 * math.pi * (0.055 + 0.017 * i) * t + i * 1.7)
        out += np.sin(2 * math.pi * f * t + i * 0.9) * trem / (1.0 + 0.55 * i)
    sub = np.sin(2 * math.pi * (root / 2.0) * t) * 0.55
    return out + sub


def _hit(dur, rng):
    """低频下扫 160→45Hz + 一小撮噪声。前者是"咚"，后者是"打点"。"""
    n = int(dur * RATE)
    u = np.arange(n) / float(RATE)
    f = 45.0 + (160.0 - 45.0) * np.exp(-u / 0.085)
    ph = 2 * math.pi * np.cumsum(f) / RATE
    body = np.sin(ph) * np.exp(-u / 0.16)
    nz = rng.standard_normal(n) * np.exp(-u / 0.030)
    # 一阶低通：把噪声从"沙"压成"噗"
    k = np.array([0.35, 0.35, 0.3])
    nz = np.convolve(nz, k, mode="same")
    return body * 0.9 + nz * 0.35


def _tick(rng):
    n = int(0.030 * RATE)
    u = np.arange(n) / float(RATE)
    return (np.sin(2 * math.pi * 1850.0 * u) * np.exp(-u / 0.007)
            + 0.25 * rng.standard_normal(n) * np.exp(-u / 0.004))


# ── 三种底子（P120） ────────────────────────────────────────────────────
# 「一直嗡嗡」的完整答案分两半：上一批补了人声，这一批换掉"嗡"本身。
# 三种底子不是三种音色滤镜，是三种**占不占人声频段**的选择：
#   pad   —— 和弦长音（现状）。低频厚、有氛围，但整条是持续的单一音，听感最"哼"。
#   piano —— 分解和弦短音。每个音 0.9s 衰减，有起有落，300Hz 以上有能量，
#            听起来"像有人弹琴"，不与人声抢中频（它占的是瞬态）。
#   pulse —— 只留低频垫 + 节奏点，把 300Hz 以上几乎清空。人声一进来就是主角，
#            适合"讲一件事"的片子；坏处是单独听会显得空。
BED_DEFAULT = "pad"
BED_KINDS = ("pad", "piano", "pulse")
# P121：`auto` 不是一个新音色，是"让片型自己挑"。它不进 BED_KINDS——BED_KINDS 决定
# 合成方式，auto 决定选哪一种合成方式，混在一起会让"认不出的值回退 pad"那条逻辑
# 把 auto 也当成手抖的字符串。
BED_AUTO = "auto"
_BED_AUTO_ALIASES = ("auto", "自动", "")
# 镜型 → 它偏好哪一档。为什么这么分：
#   数据类（bars/kpi/table/chart）最怕"没拍子"，观众靠节奏判断这一段在推进 → pulse
#   文本类（quote/line/list）要"能读进去"，低频垫会闷，分解和弦留白多 → piano
#   其他（title/outro/photo）没有强诉求，长和弦最稳、最不容易错 → pad
_BED_PREF = {
    "pulse": ("bars", "kpi", "table", "chart", "stat", "number", "code", "data"),
    "piano": ("quote", "line", "list", "text", "para", "note", "quote2"),
    "pad": ("title", "outro", "cover", "photo", "image", "img", "intro"),
}
_BED_CN = {"pulse": "数据块", "piano": "文字块", "pad": "标题过场"}
_PLUCK_GAP = 0.55      # 分解和弦的每音间隔（秒）
_PLUCK_TAU = 0.42      # 每个音的衰减时间常数


def _pluck(t, root, mode, rng, gap=_PLUCK_GAP):
    """分解和弦：按 mode 轮转，每个音是"三角波+一个泛音"的短衰减。

    为什么不用正弦：正弦按指数衰减听起来像"电子琴气声"，三角波带奇次谐波，
    更接近拨弦。加一个 2 倍频的小份量让它在小喇叭上也听得见。
    """
    out = np.zeros_like(t)
    seq = list(mode) + [m + 12 for m in mode[:2]]     # 一轮之后高八度再走两个
    k = 0
    t0 = 0.0
    while t0 < (t[-1] if t.size else 0.0):
        f = root * (2.0 ** (seq[k % len(seq)] / 12.0))
        i0 = int(round(t0 * RATE))
        n = int(min(1.6, max(0.2, 6.0 * _PLUCK_TAU)) * RATE)
        if i0 < t.size:
            n = min(n, t.size - i0)
            u = np.arange(n) / float(RATE)
            ph = 2 * math.pi * f * u
            tri = 2.0 / math.pi * np.arcsin(np.sin(ph))
            body = (tri + 0.28 * np.sin(2 * ph)) * np.exp(-u / _PLUCK_TAU)
            # 起音 6ms 的软斜坡，避免"咔"
            ramp = min(n, int(0.006 * RATE))
            if ramp > 1:
                body[:ramp] *= np.linspace(0.0, 1.0, ramp)
            out[i0:i0 + n] += body
        k += 1
        t0 += gap
    return out


def _sub(t, root):
    """低频垫：根音低八度的正弦，很轻。给 pulse 一个"底"不然像没开声音。"""
    return np.sin(2 * math.pi * (root / 2.0) * t) * 0.55


def _zc(x):
    """过零率：相邻样本符号变化的占比。长音约 0.02，说话 0.05 以上。"""
    a = np.asarray(x)
    if a.size < 2:
        return 0.0
    s = np.signbit(a)
    return float(np.mean(s[1:] != s[:-1]))


def _hp_rms_db(x, fc=300.0):
    """300Hz 一阶高通后的 RMS（dB）。人声频段的"有没有东西"，一阶够用。

    为什么不用 FFT 取 300Hz 以上能量：整条几十秒、44.1k，做一次 FFT 要几百 MB；
    一阶 IIR 一遍就够，且与现场那套量法（ffmpeg highpass）给的是同一个方向。
    """
    a = 1.0 / (1.0 + 2.0 * math.pi * fc / RATE)
    x = np.asarray(x, dtype=np.float64)
    y = 0.0
    px = 0.0
    acc = 0.0
    for i in range(x.size):
        xi = float(x[i])
        y = a * (y + xi - px)
        px = xi
        acc += y * y
    return _db(math.sqrt(acc / max(1, x.size)))


def _duck(t, hits, depth=0.49):
    """侧链包络：每次爆点后把 pad 压下去，0.5s 内指数抬回。`depth` 是压掉的幅度。"""
    gain = np.ones_like(t)
    for h0 in hits:
        m = (t >= h0) & (t < h0 + 0.5)
        if not m.any():
            continue
        u = t[m] - h0
        gain[m] *= 1.0 - depth * np.exp(-u / 0.16)
    return gain


def norm_bed(v):
    """把外部传进来的铺底值收成一个合法值：pad / piano / pulse / auto。

    收口的理由：这个值从页面下拉、配置白名单、试片命令行三个地方进来，各自都写一遍
    "认不出就回退"必然写岔（有人回退 pad、有人回退 auto）。统一在这里定，别处只管调。
    """
    b = str(v if v is not None else BED_DEFAULT).strip().lower()
    if b in _BED_AUTO_ALIASES:
        return BED_AUTO
    return b if b in BED_KINDS else BED_DEFAULT


def pick_bed(edit):
    """按片型挑一档底子：返回 (bed, why, votes)。

    规则故意做成"数得出来"的样子，而不是加权打分：
      * 每镜按 type 归到三类之一（认不得的 type 不投票，别让一个陌生词把结果拽偏）；
      * 某一类占到有效票的一半以上就给它，都不过半就 pad（长和弦最不抢，也最不会错）。

    为什么不用"哪个分高给哪个"：三镜片里 1 票 pulse、1 票 piano、1 票 pad 的情况
    太多了，谁高一点纯看镜表顺序，账上那句理由就变成"随机"。过半才动，是让自动
    选择只在片子**确实**偏某一类时才生效，其余时候退回最稳的那一档。
    """
    shots = edit.get("shots") or []
    n = len(shots)
    by_type = {}
    score = {"pulse": 0, "piano": 0, "pad": 0}
    for s in shots:
        typ = str(s.get("type") or "").strip().lower()
        by_type[typ] = by_type.get(typ, 0) + 1
        for bed, types in _BED_PREF.items():
            if typ in types:
                score[bed] += 1
                break
    votes = {"n": n, "by_type": by_type, "score": dict(score)}
    if n <= 0:
        return BED_DEFAULT, "镜表是空的，按老规矩用 %s" % BED_DEFAULT, votes
    valid = sum(score.values())
    if valid <= 0:
        return (BED_DEFAULT,
                "%d 镜的镜型都不在认得的那几类里，按老规矩用 %s" % (n, BED_DEFAULT),
                votes)
    # 过半才动：用 2*票数 > 有效票 表示"严格过半"，避免 1/2 也被算成过半
    for bed in ("pulse", "piano"):
        if 2 * score[bed] > valid:
            why = ("%d 镜里 %d 镜是%s（%s）——占有效票的 %d%%，过半 → %s"
                   % (n, score[bed], _BED_CN[bed], _types_cn(by_type, bed),
                      int(round(100.0 * score[bed] / valid)), bed))
            return bed, why, votes
    why = ("%d 镜里数据块 %d、文字块 %d、标题过场 %d，谁都没过半 → %s（长和弦最不抢）"
           % (n, score["pulse"], score["piano"], score["pad"], BED_DEFAULT))
    return BED_DEFAULT, why, votes


def _types_cn(by_type, bed):
    """把这一档认得的镜型拣出来，写成「bars 6 · kpi 1」这样能复核的一小串。"""
    got = [(t, c) for t, c in sorted(by_type.items()) if t in _BED_PREF.get(bed, ())]
    return " · ".join("%s %d" % (t, c) for t, c in got) or "—"


def build(edit, style=None, seed=SEED, intensity=DEFAULT_INTENSITY, bed=None):
    """按 edit（含 shots/t0/t1/total_sec/style）生成一条 mono 波形 + 账。

    `intensity`（P91，0–1）是一个"这条片子要不要有存在感"的旋钮：
      * 0 → 卡点只留一点提示音（×0.35），侧链几乎不压（-1.5dB），pad 当主角；
      * 0.6（默认）→ 现在这一档，听得见切镜，但不抢画面；
      * 1 → 卡点顶上来（×1.55），侧链压到 -9dB，接近"宣传片"那种重拍。
    它只改三处增益，不改配方：换风格才换音高与音色，强度只管"多响"。
    两件事混在一个旋钮里，日后就没法只调其中一件。
    """
    total = float(edit.get("total_sec") or 0)
    if total <= 0:
        raise ValueError("edit.total_sec 不成立：%r" % edit.get("total_sec"))
    x = _f(intensity, DEFAULT_INTENSITY)
    if not (0.0 <= x <= 1.0):
        x = DEFAULT_INTENSITY
    st = _recipe(style or edit.get("style"))
    # 三处增益随强度线性插值。数字是听出来的，不是算出来的（这批没有监听环境，
    # 只能按"卡点相对 pad 的响度比"给，账上把三个数都写出来，方便下次按数微调）。
    hit_gain = 0.35 + 1.20 * x          # 0 → 0.35，0.6 → 1.07，1 → 1.55
    duck_depth = 0.10 + 0.65 * x        # 0 → 10%，0.6 → 49%，1 → 75%
    tick_gain = 0.35 + 0.90 * x
    rng = np.random.default_rng(int(seed))
    n = int(round(total * RATE))
    t = np.arange(n) / float(RATE)

    # P120：三种底子。认不出的值回退 pad（并把这个事实写进账），不因为一个手抖的
    # 字符串让整条音轨没有铺底。
    # P121：`auto` 先翻成具体一档，再走同一条合成路径——自动选择只决定"挑哪个"，
    # 不新增任何音色，所以既有三档的判据（zc / hp300_db）在 auto 下依然对得上。
    # 注意变量名：这里不能用 b —— 底下 tick 循环会用 b 走节拍（b = BEAT; while b < total），
    # 一旦复用，return 里的 bed_want 就变成循环结束时的秒数。P121 现场就是这么撞的：
    # 账上 bed_want 写着 3.0，而人明明选的是 auto。
    bwant = str(bed if bed is not None else BED_DEFAULT).strip().lower()
    bed_auto = bwant in _BED_AUTO_ALIASES
    bed_why = ""
    bed_votes = None
    if bed_auto:
        bed_used, bed_why, bed_votes = pick_bed(edit)
    elif bwant in BED_KINDS:
        bed_used = bwant
    else:
        bed_used = BED_DEFAULT
        bed_why = "「%s」不是三种底子里的，回退 %s" % (bwant, BED_DEFAULT)
    if bed_used == "piano":
        layer = _pluck(t, st["root"], st["mode"], rng) * st["pad"] * 0.85
    elif bed_used == "pulse":
        layer = _sub(t, st["root"]) * st["pad"] * 0.60
    else:
        layer = _pad(t, st["root"], st["mode"], rng) * st["pad"]

    shots = edit.get("shots") or []
    # 卡点：每镜起点一次（第 0 镜也要——片头第一下不能是"淡入的空气"）
    hits_at = [float(s.get("t0") or 0.0) for s in shots] or [0.0]
    hits = np.zeros(n)
    for h0 in hits_at:
        i0 = int(round(h0 * RATE))
        if i0 >= n:
            continue
        seg = _hit(0.55, rng) * st["hit"] * hit_gain
        end = min(n, i0 + seg.size)
        hits[i0:end] += seg[:end - i0]

    ticks = np.zeros(n)
    b = BEAT
    while b < total:
        i0 = int(round(b * RATE))
        seg = _tick(rng) * st["tick"] * tick_gain
        end = min(n, i0 + seg.size)
        if i0 < n:
            ticks[i0:end] += seg[:end - i0]
        b += BEAT

    air = rng.standard_normal(n) * st["air"]
    mix = layer * _duck(t, hits_at, duck_depth) + hits + ticks + air

    # 首尾淡入淡出：0.35s。不做的话开头一声"咔"、结尾被硬切。
    fade = int(0.35 * RATE)
    if fade * 2 < n:
        ramp = np.linspace(0.0, 1.0, fade)
        mix[:fade] *= ramp
        mix[-fade:] *= ramp[::-1]

    peak = float(np.max(np.abs(mix)) or 1.0)
    mix = mix * (0.85 / peak)     # 先留 ~1.4dB 余量，AAC 编码不削顶
    # 再对齐到 RMS −18 dBFS。为什么按 RMS 而不按峰值：底乐是**背景**，
    # 峰值只由那几下卡点决定；只按峰值归一，卡点越响、pad 就越听不见。
    # 这块材料 ≈ −18 dBFS RMS 大致相当于 −16 LUFS 的听感，但**不是** LUFS 实测。
    rms0 = float(np.sqrt(np.mean(np.square(mix))))
    target = 10.0 ** (-18.0 / 20.0)
    if rms0 > 1e-6:
        mix = mix * (target / rms0)
    # P120 现场踩到：按 RMS 归一之后峰值可能翻过 0dBFS（pulse 底子实测 +1.55 dB），
    # 编码时就是削顶失真——"嗡"会变成"炸"。所以归一之后必须再夹一道峰。
    # 夹的是整条，不是把卡点单独压：卡点压了就等于偷偷改了强度档。
    peak_after = float(np.max(np.abs(mix)) or 0.0)
    peak_guard = False
    if peak_after > 0.9451:              # −0.5 dBFS
        mix = mix * (0.9451 / peak_after)
        peak_guard = True
    rms = float(np.sqrt(np.mean(np.square(mix))))
    peak_n = float(np.max(np.abs(mix)))
    return {
        "mono": mix.astype(np.float32),
        "sec": round(n / float(RATE), 3),
        "hits": len(hits_at),
        # P125：卡点的时刻也记下来。原先只记个数，导出的时间条图只能画一条"全程底条 +
        # 时刻未记"，换配乐找空档时根本对不上位置。记的是每镜起点，与 `hits` 同源。
        "hit_at": [round(float(x), 3) for x in hits_at],
        "ticks": int(len(range(0, int(total / BEAT)))),
        "style": str(style or edit.get("style") or MUSIC_DEFAULT),
        # P120：底子与两条"占不占人声频段"的判据。三种底子并排比时，看的就是
        # zc（有没有起伏）与 hp300_db（300Hz 以上有多少东西）。
        "bed": bed_used,
        # P121：auto 的账。bed_want 是"用户要的"（可能是 auto），bed_used 是"实际铺的"。
        # 两个都写，否则事后看见 bed=pad 分不清是用户选的 pad 还是自动挑成了 pad。
        "bed_want": bwant,
        "bed_auto": bool(bed_auto),
        "bed_why": bed_why,
        "bed_votes": bed_votes,
        "zc": round(_zc(mix), 6),
        "hp300_db": _hp_rms_db(mix),
        "root_hz": st["root"],
        "rms_db": _db(rms),
        "peak_db": _db(peak_n),
        "peak_guard": peak_guard,
        "seed": int(seed),
        # P91：强度账。三个数都写出来——下次想"再响一点"时，先看现在是哪一档，
        # 而不是凭感觉把 0.6 改成 0.9。
        "intensity": round(x, 3),
        "hit_gain": round(hit_gain, 3),
        "tick_gain": round(tick_gain, 3),
        "duck_depth": round(duck_depth, 3),
        "duck_db": round(20.0 * math.log10(max(1e-6, 1.0 - duck_depth)), 2),
    }


def write_wav(mono, path):
    """16bit / 44.1k / 立体声。左右只差 8 个采样的 Haas，避免单声道听感"贴脸"。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    x = np.asarray(mono, dtype=np.float32)
    left = x
    right = np.concatenate([np.zeros(8, dtype=np.float32), x[:-8]]) * 0.98 + x * 0.02
    st = np.stack([left, right], axis=1)
    pcm = np.clip(st, -1.0, 1.0)
    pcm = (pcm * 32767.0).astype("<i2")
    tmp = path.with_suffix(path.suffix + ".part")
    with wave.open(str(tmp), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm.tobytes())
    tmp.replace(path)
    return path


def render(edit, wav_path, style=None, seed=SEED, intensity=DEFAULT_INTENSITY, bed=None):
    """生成 + 落盘，返回账（写进 frames/… 与 codev_report.json 的那几个数）。"""
    t0 = time.time()
    info = build(edit, style=style, seed=seed, intensity=intensity, bed=bed)
    p = write_wav(info.pop("mono"), wav_path)
    info["wav"] = p.name
    info["bytes"] = p.stat().st_size
    info["sec"] = info["sec"]
    info["gen_ms"] = int((time.time() - t0) * 1000)
    info["meter"] = "rms（近似 −16 LUFS，未做 BS.1770 门限）"
    return info


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="C5 配乐：按剪辑表生成底乐 WAV")
    ap.add_argument("--edit", required=True, help="edit.json")
    ap.add_argument("--out", required=True, help="输出 wav 路径")
    ap.add_argument("--style", default="")
    ap.add_argument("--seed", type=int, default=SEED)
    ap.add_argument("--intensity", type=float, default=DEFAULT_INTENSITY,
                    help="卡点强度 0–1（P91）：0 只有提示音，1 重拍")
    ap.add_argument("--bed", default="", help="铺底：pad（默认）/ piano / pulse")
    a = ap.parse_args(argv)
    edit = json.loads(Path(a.edit).read_text(encoding="utf-8"))
    info = render(edit, a.out, style=a.style or None, seed=a.seed,
                  intensity=a.intensity, bed=a.bed or None)
    print(json.dumps(info, ensure_ascii=False))


if __name__ == "__main__":
    main()
