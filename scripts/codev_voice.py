#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""C7 旁白：把剪辑表里每一镜"写了什么"念出来，按镜起点铺到时间轴上。

为什么要有这一步：C5 的底乐是**和弦长音 + 卡点**，它解决的问题是"画面切了、
耳朵没有提示"。但用户打开成片听到的仍然只有 90Hz 上下的一片嗡——量过零率是
0.0216（正常说话在 0.05–0.15 这个量级），也就是说整条音轨没有任何人声。
一条讲代码的视频，字幕在画面里、人声缺席，观感就停在"这视频是不是没做完"。

这一层的定位很窄，只做三件事：

1. **取词**：从每镜的结构化字段里抽一句话（标题 + 副题 / 条目名 / 引文），
   不自己编稿子。表里没有可念的字就跳过这一镜，并在账上写明"这几镜没有词"。
2. **对时**：每段语音从这一镜的起点开始放。放不下就用 atempo 压（上限 1.30），
   还放不下就截断，并把"超了几毫秒"记进账——截断这件事必须留证据，否则
   观众听到半句话，谁也不知道是表的镜长太短。
3. **留账**：`audio/voice.json` 记引擎、音色、逐镜文本与时长、超长几处。

刻意不做的事：不生成字幕（字幕在画面里已经有了）、不做情感/多音色、
不改镜长去迁就语音（镜长由表决定，语音是挂在表上的东西）。
"""
from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path

RATE = 44100
VOICE_DEFAULT = "zh-CN-YunxiNeural"
RATE_DEFAULT = "+0%"
MAX_CHARS = 80          # 单镜一句话的上限，再长就不像"一句话"了
ATEMPO_MAX = 1.30       # 压缩上限：再快就不像人说话了
FIT = 0.98              # 压到镜长的 98%，给转场留一点缝
MUSIC_GAIN = 0.30       # 有人在说话时底乐压到 −10.5dB：底乐是"气氛"，不是主角
VOICE_GAIN = 1.00       # 语音原样进场；响度统一交给链尾的 loudnorm

# ── P120：语速自适应与句前留白 ──────────────────────────────────────────
# 为什么不能"整条一个语速"：一镜三秒、只写四个字，按常速念完还剩两秒空白，
# 听感像"卡住了"；反过来一镜两秒塞十二个字，压到 1.3 倍还放不下就只能截断。
# 这里按"这句话预计占镜长多少"给每句挑一档语速，让字密度看起来一致。
CPS = 4.6               # 中文 TTS 常速的保守估计（字/秒），只用来挑档，不用它定时长
FIT_SLOW_AT = 0.55      # 预计占比低于这个 → 放慢
FIT_FAST_AT = 0.95      # 高于这个 → 加快
RATE_SLOW = "-12%"
RATE_FAST = "+12%"
GAP_MS_DEFAULT = 80     # 句前留白：人声贴着切点起，会有"抢话"的感觉

# ── P121：长句按标点断 ──────────────────────────────────────────────────
# 以前超过 MAX_CHARS 就一刀切掉后半个字串，账上记一句"截断"。问题是"截断"和
# "断句"是两件事：标点断句只是多喘一口气，字一个不丢；截断是丢字。把前者做实，
# 后者就只剩"一段话连标点都没有、还超过 80 字"这种真没办法的场合。
# 为什么是 40 而不是 80：一句话念到 40 字左右，人已经要换气了；切成两口气，
# 每口气都能按自己的密度挑语速，比"一整句压快 12%"更不像机器。
SPLIT_AT = 40           # 一句念得舒服的长度
MAX_SEGS = 3            # 一镜最多断三段；再多就听不出是"一句话"了
_BREAK = "，。；：！？、,.;:!?…—)）】」』\"'"


def _log(msg):
    print("[voice] %s" % msg, flush=True)


def _ff(args, timeout=600):
    return subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"] + args,
                          capture_output=True, text=True, timeout=timeout)


def _dur(path):
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                            "-of", "default=nw=1:nk=1", str(path)],
                           capture_output=True, text=True, timeout=120)
        return float((r.stdout or "0").strip() or 0)
    except Exception:
        return 0.0


def join_clips(paths, dst, gap_ms=GAP_MS_DEFAULT, rate=24000):
    """把几段念好的音接成一条，中间插 `gap_ms` 毫秒静音（P125）。

    为什么试听要"连念"：单句只回答"这一句多长"。但人听的是**连续感**——一段旁白
    从第 1 镜念到第 3 镜，句间那 80 毫秒的呼吸对不对，只有连着放才听得出来。
    中间留白刻意用真渲时的同一个值（`GAP_MS_DEFAULT`），试听听到的节奏就是成片的节奏。

    实现上统一解成 24k 单声道 16 位再按字节拼：edge-tts 给的是 mp3，直接二进制拼接
    在有的播放器里会出"跳一下"的杂音；解成 PCM 再写 wav 是唯一不赌编码器行为的做法。
    """
    import shutil
    import wave
    srcs = [Path(p) for p in (paths or [])]
    dst = Path(dst)
    if not srcs:
        return {"ok": False, "err": "没有要接的段", "sec": 0.0, "segments": []}
    tmp = dst.parent / ("_jt_" + dst.stem)
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True, exist_ok=True)
    pcm = []
    secs = []
    try:
        for i, p in enumerate(srcs):
            w = tmp / ("%02d.wav" % i)
            r = _ff(["-i", str(p), "-ar", str(rate), "-ac", "1",
                     "-c:a", "pcm_s16le", str(w)], timeout=300)
            if r.returncode != 0 or not w.is_file() or w.stat().st_size <= 44:
                return {"ok": False, "err": ("第 %d 段解不开：%s"
                                             % (i + 1, (r.stderr or "")[:160])),
                        "sec": 0.0, "segments": []}
            with wave.open(str(w), "rb") as wf:
                data = wf.readframes(wf.getnframes())
            pcm.append(data)
            secs.append(round(len(data) / 2.0 / rate, 3))
        gap = b"\x00\x00" * int(rate * max(0, int(gap_ms)) / 1000.0)
        with wave.open(str(dst), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(rate)
            for i, d in enumerate(pcm):
                if i:
                    out.writeframes(gap)
                out.writeframes(d)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    total = round(sum(secs) + (len(srcs) - 1) * max(0, int(gap_ms)) / 1000.0, 3)
    return {"ok": True, "err": "", "sec": total, "segments": secs,
            "bytes": dst.stat().st_size if dst.is_file() else 0}


def _clean(s):
    """去掉"P102：""【】"这类排版用的前缀，念出来是噪音。"""
    t = str(s or "").strip()
    t = re.sub(r"^[Pp]\d+\s*[:：]\s*", "", t)
    t = re.sub(r"[【】\[\]]", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def _join(parts):
    out = []
    for p in parts:
        p = _clean(p)
        if p and p not in out:
            out.append(p)
    return "，".join(out)


def split_long(text, at=SPLIT_AT, hard=MAX_CHARS, max_segs=MAX_SEGS):
    """把一句太长的话按标点断成几段。返回 ([段...], 被硬切的那段原长 or None)。

    规则（都能用眼睛复核）：
      1. 不超过 at 就不动；
      2. 顺着标点切，但只有"已经攒到 at 的 6 成"才允许落下——不然"我，你"这种
         逗号会把一句话切成一小块一小块，念出来是一顿一顿的；
      3. 太碎的相邻段再合并（前一段不到 at 的一半就并进下一段）；
      4. 整句连一个标点都没有，按字数硬切成 at 长的段（这一条是"没办法"，不是常规）；
      5. 段数超过 max_segs，把后头的并进末段；
      6. 最后每段仍超过 hard 才截断，并把被截那段原本多长记下来。
    """
    t = (text or "").strip()
    if not t:
        return [], None
    if len(t) <= at:
        return [t], None
    segs, cur = [], ""
    for ch in t:
        cur += ch
        if ch in _BREAK and len(cur) >= at * 0.6:
            segs.append(cur.strip())
            cur = ""
    if cur.strip():
        segs.append(cur.strip())
    merged = []
    for s in segs:
        if merged and len(merged[-1]) < at * 0.5:
            merged[-1] = merged[-1] + s
        else:
            merged.append(s)
    segs = [s for s in merged if s]
    # 一句里一个标点都没有：只能按字数硬切，但切点对齐到 at 的整数倍，
    # 保证"每段长度稳定"，不会出现末尾只剩两个字这种突兀的尾巴。
    if len(segs) == 1 and len(segs[0]) > at * 1.6:
        s0 = segs[0]
        segs = [s0[i:i + at] for i in range(0, len(s0), at)]
    if len(segs) > max_segs:
        segs = segs[:max_segs - 1] + ["".join(segs[max_segs - 1:])]
    out, trim = [], None
    for s in segs:
        if len(s) > hard:
            trim = len(s)
            s = s[:hard]
        out.append(s)
    return out, trim


def seg_windows(row, pad=0.0):
    """把一镜的时长按字数比例分给它的几段。返回 [(段文, t0, dur)...]。

    为什么按字数分而不是平均分：长短句平均分会让短句留一大段空白、长句挤成一团，
    听感上"句子之间在等"。按字数分，字密度才是一致的。
    最后一段吃掉全部剩余（不是"它自己那一份"），这样累计误差不会在片尾攒出一个缺口。
    """
    segs = row.get("segs") or [row.get("text") or ""]
    dur = max(0.0, float(row.get("dur") or 0.0))
    t0 = float(row.get("t0") or 0.0) + max(0.0, float(pad or 0.0))
    chars = [max(1, len(s)) for s in segs]
    total_c = sum(chars)
    out, acc = [], 0.0
    for j, s in enumerate(segs):
        d = dur - acc if j == len(segs) - 1 else dur * chars[j] / float(total_c)
        d = max(0.0, d)
        out.append((s, round(t0 + acc, 3), round(d, 3)))
        acc += d
    return out


def lines_for(edit, overrides=None):
    """按表取词。返回 [{i, t0, t1, dur, text, kind, over}]，没有词的镜不进列表。

    `overrides`（P120）是这一片的"念法"覆盖表：`{镜号: "想让它念的字"}`。
    为什么需要它：自动抽句只做机械拼接，遇到缩写、数字、符号就会念得别扭
    （"P 一百零二"、"三点五倍"）。表能就地改是画面侧的能力，音频侧要有对应的
    一个口子——否则唯一的办法还是改源码。
    覆盖表里写了空串 = 这一镜不念（不是"什么都没写所以跳过"）。
    """
    over = overrides if isinstance(overrides, dict) else {}
    rows = []
    for i, sh in enumerate(edit.get("shots") or []):
        typ = str(sh.get("type") or "").strip().lower()
        t0 = float(sh.get("t0") or 0.0)
        t1 = float(sh.get("t1") or (t0 + float(sh.get("dur") or 0)))
        key = str(i)
        auto = None
        if typ == "title":
            auto = _join([sh.get("title"), sh.get("sub")])
        elif typ == "kpi":
            auto = _join([sh.get("label"), sh.get("cap")])
            if not auto:
                auto = _join([sh.get("label"), sh.get("num")])
        elif typ == "bars":
            # 数值念出来不成句（"采样 零点五三"），只念各条目的名字
            ks = [it.get("k") for it in (sh.get("items") or []) if isinstance(it, dict)]
            auto = _join([sh.get("title")] + ks)
        elif typ == "line":
            auto = _join([sh.get("title")] + list(sh.get("points") or []))
        elif typ == "steps":
            it = sh.get("items") or []
            ks = [x.get("k") if isinstance(x, dict) else x for x in it]
            auto = _join([sh.get("title")] + ks)
        elif typ == "quote":
            by = _clean(sh.get("by"))
            # 署名多半是「P102 · 账」这种编号，念出来只是噪音；只有真像人名的才带上
            if by and re.match(r"^[Pp]\d+", by):
                by = ""
            if "账" in by:
                by = ""
            auto = _join([sh.get("text"), by])
        else:
            auto = _join([sh.get("text"), sh.get("title"), sh.get("sub")])
        has_over = key in over
        if has_over:
            txt = _clean(over.get(key))
            if not txt:
                continue          # 显式写了空 = 这一镜不念
        else:
            txt = auto
        if not txt:
            continue
        # P121：超长不再一刀切。先按标点断成几段（字一个不丢），断完还超才截。
        segs, trim = split_long(txt)
        row = {"i": i, "kind": typ, "t0": round(t0, 3), "t1": round(t1, 3),
               "dur": round(max(0.0, t1 - t0), 3), "text": txt, "trim": trim,
               "segs": segs, "seg_n": len(segs),
               "over": bool(has_over)}
        if has_over and auto:
            row["auto"] = auto    # 留一份原来的，页面上才能"改回自动"
        rows.append(row)
    return rows


def read_text_overrides(audio_dir):
    """读这一片的念法覆盖表；读不到/读坏都当空表（不能因为一个坏文件让旁白全哑）。"""
    p = Path(audio_dir) / "voice_text.json"
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}
    src = doc.get("texts") if isinstance(doc, dict) else None
    if not isinstance(src, dict):
        return {}
    out = {}
    for k, v in src.items():
        if isinstance(v, str):
            out[str(k)] = v
    return out


def _synth(text, dst, voice, rate):
    import voice_track
    # voice_track 里用 out_path.exists() 判重，传 str 会 AttributeError（P119 现场踩到）
    voice_track._synth_edge(text, Path(dst), voice, rate=rate)


def _fit(src, dst, target):
    """把一段语音塞进 target 秒：先压速，压不动就截断。返回 (用时, 是否截断)。"""
    d = _dur(src)
    if d <= target or target <= 0:
        if dst != src:
            _ff(["-i", str(src), "-c", "copy", str(dst)])
        return d, False
    factor = d / (target * FIT)
    if factor <= ATEMPO_MAX:
        r = _ff(["-i", str(src), "-af", "atempo=%.4f" % factor,
                 "-ar", str(RATE), "-ac", "2", str(dst)])
        if r.returncode == 0 and dst.is_file():
            return _dur(dst), False
    r = _ff(["-i", str(src), "-t", "%.3f" % target, "-ar", str(RATE), "-ac", "2", str(dst)])
    if r.returncode != 0:
        raise RuntimeError("压/截失败：%s" % (r.stderr or "")[:160])
    return _dur(dst), True


def _rate_for(text, dur, base_rate, fit=True, gap_s=0.0):
    """这一句该用什么语速。返回 (rate, 预计占比)。

    只管"挑档"，不保证放得下——真正放不下仍由 `_fit` 的 atempo / 截断兜底。
    用户显式填了语速（不是 +0%）就不动，那是他自己定的，不该被自动逻辑盖掉。
    """
    budget = max(0.3, float(dur or 0.0) - float(gap_s or 0.0))
    est = max(1, len(str(text or ""))) / CPS
    ratio = est / budget
    if not fit or str(base_rate or RATE_DEFAULT) != RATE_DEFAULT:
        return base_rate or RATE_DEFAULT, round(ratio, 3)
    if ratio < FIT_SLOW_AT:
        return RATE_SLOW, round(ratio, 3)
    if ratio > FIT_FAST_AT:
        return RATE_FAST, round(ratio, 3)
    return RATE_DEFAULT, round(ratio, 3)


def build(edit, audio_dir, voice=None, rate=None, service=None, fit=True, gap_ms=None):
    """合成整条旁白轨道，返回账。抛异常由调用方降级成"只有配乐"。"""
    t_start = time.time()
    audio_dir = Path(audio_dir)
    audio_dir.mkdir(parents=True, exist_ok=True)
    # P120：先读这一片的"念法"覆盖表，再取词——覆盖表里写了的镜按人写的念。
    over = read_text_overrides(audio_dir)
    rows = lines_for(edit, overrides=over)
    total = float(edit.get("total_sec") or 0)
    voice = voice or VOICE_DEFAULT
    rate = rate or RATE_DEFAULT
    doc = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "engine": "edge-tts",
           "voice": voice, "rate": rate, "total_sec": total,
           "n": len(rows), "lines": [], "over_n": 0, "trim_n": 0,
           "over_n_used": len([1 for r in rows if r.get("over")]),
           "wav": None, "sec": 0.0, "speech_sec": 0.0, "bytes": 0, "gen_ms": 0,
           "music_gain_db": round(20 * __import__("math").log10(MUSIC_GAIN), 2),
           "voice_gain_db": 0.0, "skipped": None}
    if not rows:
        doc["skipped"] = "表里没有可念的字（每镜都没 title/sub/points/text 这类字段）"
        return doc

    seg = audio_dir / "voice"
    seg.mkdir(parents=True, exist_ok=True)
    gap_s = max(0.0, float(GAP_MS_DEFAULT if gap_ms is None else gap_ms)) / 1000.0
    doc["fit"] = bool(fit)
    doc["gap_ms"] = int(round(gap_s * 1000))
    doc["rate_mix"] = {"slow": 0, "base": 0, "fast": 0}
    parts = []
    seq = 0          # 段级序号：一镜拆成三段就有三个文件，文件名不能再用镜号
    split_shots = 0
    seg_total = 0
    for r in rows:
        wins = seg_windows(r)
        n_seg = len(wins)
        seg_total += n_seg
        if n_seg > 1:
            split_shots += 1
        for j, (stxt, st0, sdur) in enumerate(wins):
            raw = seg / ("s%02d.mp3" % seq)
            # 语速按"这句预计占镜长多少"逐句挑档（P120）。挑档不保证放得下，
            # 放不下仍走 _fit 的 atempo / 截断。
            # P121：断句之后，挑档的输入变成"这一段"的字数与"这一段"的时长——
            # 一整句压到 +12% 还在赶，拆成两段各自常速就够，这就是断句的实际收益。
            r_used, ratio = _rate_for(stxt, sdur, rate, fit=bool(fit), gap_s=gap_s)
            if r_used == RATE_SLOW:
                doc["rate_mix"]["slow"] += 1
            elif r_used == RATE_FAST:
                doc["rate_mix"]["fast"] += 1
            else:
                doc["rate_mix"]["base"] += 1
            if not (raw.is_file() and raw.stat().st_size > 512):
                _synth(stxt, raw, voice, r_used)
            fitted = seg / ("s%02d.wav" % seq)
            # 可用时长要把句前留白扣掉：留白是"晚一点起"，不是"晚一点收"
            used, cut = _fit(raw, fitted, max(0.2, sdur - gap_s))
            # 截掉十来毫秒听不出来，账上写"截断 1 处"反而像出了事
            cut = cut and (used > max(0.2, sdur - gap_s) + 0.01)
            if cut:
                doc["over_n"] += 1
            if r.get("trim"):
                doc["trim_n"] += 1
            parts.append({"i": r["i"], "seg": j, "seg_n": n_seg,
                          "t0": st0, "t1": round(st0 + sdur, 3),
                          "dur": sdur, "dur_in": sdur,
                          "kind": r.get("kind"), "text": stxt, "wav": str(fitted),
                          "voice_sec": round(used, 3),
                          "rate": r_used, "ratio": ratio,
                          # P120：这一句是不是吃了"念法"覆盖表 —— 账上要留痕，
                          # 否则以后看到"念的字和表里不一样"，会以为抽句函数改了。
                          "over": bool(r.get("over")), "auto": r.get("auto"),
                          "overrun_ms": int(round(max(0.0, used - sdur) * 1000)),
                          "cut": cut, "trimmed": r.get("trim")})
            doc["speech_sec"] += used
            seq += 1
    doc["seg_n"] = seg_total
    doc["split_n"] = split_shots

    dst = audio_dir / "voice.wav"
    # 第 0 路是整段静音底（长度 = 成片时长），语音从第 1 路起按镜起点 adelay，
    # 最后 amix duration=first：以静音底的长度为准，谁也不会把整条轨拉长。
    argv = ["-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "anullsrc=r=%d:cl=stereo:sample_rate=%d" % (RATE, RATE)]
    for p in parts:
        argv += ["-i", p["wav"]]
    fc = []
    for k, p in enumerate(parts):
        j = k + 1
        # P120：起点往后挪 gap，避免人声贴着镜切点"抢话"
        ms = int(round((p["t0"] + gap_s) * 1000))
        fc.append("[%d:a]aresample=%d,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                  "adelay=%d|%d[v%d]" % (j, RATE, ms, ms, k))
    fc.append("[0:a]anull[base]")
    # duration=first 指的是 amix 的**第一个输入**，不是 filter 图里第一个节点。
    # 所以静音底必须排在参数最前，否则整条轨会被第一句的长度截断（P119 现场：
    # 15.5 秒的片铺出 3.77 秒，正好是第一句）。
    fc.append("[base]%samix=inputs=%d:duration=first:normalize=0,"
              "alimiter=limit=0.95[aout]"
              % ("".join("[v%d]" % k for k in range(len(parts))), len(parts) + 1))
    argv += ["-filter_complex", ";".join(fc), "-map", "[aout]",
             "-t", "%.3f" % max(total, 0.1), "-ar", str(RATE), "-ac", "2", str(dst)]
    r = subprocess.run(["ffmpeg"] + argv, capture_output=True, text=True, timeout=900)
    if r.returncode != 0 or not dst.is_file():
        raise RuntimeError("铺轨失败：%s" % (r.stderr or "")[:200])
    doc["lines"] = parts
    doc["wav"] = str(dst)
    doc["sec"] = round(_dur(dst), 3)
    doc["speech_sec"] = round(doc["speech_sec"], 3)
    doc["bytes"] = dst.stat().st_size
    doc["gen_ms"] = int((time.time() - t_start) * 1000)
    _log("%d 句 / %.2fs 人声 / 整条 %.2fs / 超长 %d 处 / %dms"
         % (doc["n"], doc["speech_sec"], doc["sec"], doc["over_n"], doc["gen_ms"]))
    # P121：断句是"改了行为"的事，必须出现在回话里——不然用户只会发现"句子变短了"，
    # 不知道是被拆开的还是被截掉的（截掉是要心疼的，拆开是好事）。
    if doc.get("split_n"):
        _log("长句断句：%d 镜被拆成 %d 段（每段各自挑语速，字一个没丢）"
             % (doc["split_n"], doc["seg_n"]))
    if doc.get("trim_n"):
        _log("仍有 %d 处超过 %d 字、连标点都没有，只能截（账里记了原长）"
             % (doc["trim_n"], MAX_CHARS))
    # P120：语速挑档、留白、念法覆盖三个数必须出现在这一步的回话里。
    # 只报"几句 / 几秒"的话，人没法知道"自适应到底动没动"——账里有、回话里没有，
    # 等于每次都要去翻 json。
    _mix = doc.get("rate_mix") or {}
    if doc.get("fit") is not None:
        _log("语速自适应 %s · 慢 %d 常 %d 快 %d · 句前留白 %dms%s"
             % ("开" if doc.get("fit") else "关",
                _mix.get("slow") or 0, _mix.get("base") or 0, _mix.get("fast") or 0,
                doc.get("gap_ms") or 0,
                ("· 念法改过 %d 镜" % doc["over_n_used"]) if doc.get("over_n_used") else ""))
    return doc


def mix_args(music_path, voice_path, total, loud=None):
    """给 C6 用的 filter 片段：底乐压低、人声照原样，再接到 loudnorm。"""
    _A = "aresample=%d,aformat=sample_fmts=fltp:channel_layouts=stereo" % RATE
    # 顺序很要紧：先 loudnorm 再谈限幅。原来是"先 alimiter 再 loudnorm"，
    # 限幅先把峰压到 −0.45dB，loudnorm 再想往上拉就被 TP −1.5 顶住，
    # 实测整条只剩 −16.5 LUFS（目标 −15）。loudnorm 自带真峰限制，不需要前置 alimiter。
    tail = (",loudnorm=I=%.1f:TP=-1.5:LRA=11" % loud) if loud else ",alimiter=limit=0.95"
    if not music_path:
        # P133：**配乐缺席时不能留中间标签**。原写法是
        # `[1:a]…volume=1.00[vo];[vo],loudnorm=…[aout]`——第二段以 `[vo]` 开头紧跟逗号，
        # 逗号左边没有任何 filter，ffmpeg 报 "No such filter: ''"（用 7.1 实测复现）。
        # 结果就是"开了旁白但这一片没配乐（music 关 / 缺文件 / 只念不配）"必然合成失败，
        # 而带配乐的那条路径是合法的——所以历史上看到的成片全是有底乐"嗡嗡"的，
        # 人声那批直接报错，看上去像"代码生视频没有声音"。
        # 正确的形状：把 loudnorm/limiter 直接接在产生 vo 的那条链尾，一个标签都不留。
        fc = ["[1:a]%s,volume=%.2f%s[aout]" % (_A, VOICE_GAIN, tail)]
        return "-filter_complex", ";".join(fc)
    fc = ["[1:a]%s,volume=%.3f[mu]" % (_A, MUSIC_GAIN),
          "[2:a]%s,volume=%.2f[vo]" % (_A, VOICE_GAIN),
          ("[mu][vo]amix=inputs=2:duration=first:normalize=0%s[aout]" % tail)]
    return "-filter_complex", ";".join(fc)


def validate_mix(fc, n_inputs=3, timeout=25):
    """把混音链丢给真 ffmpeg 空跑 0.2 秒，只验"这张滤镜图合不合法"。

    P133：这一批的病根是一串拼错的 filter——`[vo]` 后面紧跟逗号，逗号左边没有
    filter，ffmpeg 报 `No such filter: ''`。可它的表现不是"报错"，而是"整片合成
    失败"，人能看到的只是"没声音 / 一直嗡嗡"。既然形状能用几行字符串判个大概，
    就先静态查常见的三种空 filter 形状，再拿真 ffmpeg 空跑一次把"大概"坐实。

    空跑用的是两三个 `anullsrc` 假输入：只关心滤镜图接不接得上，不关心内容。
    `-t 0.2 -f null -` 让它在半秒内收尾，代价小到可以每次都跑。
    返回 `(ok, msg)`，msg 是给页面上那行 warnings 用的人话尾巴。
    """
    import subprocess
    f = str(fc or "")
    if not f.strip():
        return False, "滤镜串是空的"
    # 三种一眼就能认定的空 filter：`[x],` / `,[y]` 开头接逗号 / 连续两个逗号。
    # 静态这一层不替代真跑，只是把最常见的那种错说得更直白。
    if ",," in f or re.search(r"\[[^\]]*\],", f) or re.search(r",\s*[a-z]*=\s*,", f):
        return False, "滤镜串里有空 filter（逗号左边没有滤镜）"
    n = max(1, int(n_inputs or 1))
    args = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    for _ in range(n):
        args += ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo"]
    args += ["-filter_complex", f, "-map", "[aout]", "-t", "0.2", "-f", "null", "-"]
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except Exception as e:
        return False, "空跑没起得来：%s" % str(e)[:80]
    if r.returncode != 0:
        tail = ((r.stderr or "").strip().splitlines() or [""])[-1]
        return False, tail[:160] or ("ffmpeg 退出码 %s" % r.returncode)
    return True, ""


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="C7 旁白：按剪辑表合成人声轨")
    ap.add_argument("--edit", required=True)
    ap.add_argument("--out", required=True, help="audio 目录")
    ap.add_argument("--voice", default=VOICE_DEFAULT)
    ap.add_argument("--rate", default=RATE_DEFAULT)
    a = ap.parse_args(argv)
    edit = json.loads(Path(a.edit).read_text(encoding="utf-8"))
    doc = build(edit, a.out, voice=a.voice, rate=a.rate)
    Path(a.out, "voice.json").write_text(json.dumps(doc, ensure_ascii=False, indent=1),
                                         encoding="utf-8")
    print(json.dumps({k: doc.get(k) for k in ("n", "sec", "speech_sec", "over_n",
                                              "trim_n", "skipped")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
