#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""lane=reverse 的只读增强（P33）：转录 + 句级时间轴 + 静音段 + 建议切点 + 命令预览。

三条硬规矩，写在代码里而不是写在文档里：

1. **源目录零写入**：分析前对源目录做一次指纹（每个文件的 sha256），分析后再做一次，
   两次不一致就整条判失败。产物只落 out_dir（默认 output/_tests/p33/<名字>-<时间>）。
   ASR 中间产物（抽出的音频）落在 <项目>/.cache/p33/，也不进源目录。
2. **没引擎就说没引擎**：faster-whisper 装没装由 `engine_status()` 真查一遍，
   查不到就把 backend 标成 none、transcript 留空、页面明说「这条没有转录」，
   绝不拿假的句子把时间轴填满。
3. **说不清就不猜**：命令预览只认它真能解析的几种说法，解析不了原样报「没听懂」，
   并列出它认识的说法；不生成任何命令、不落盘。

对外三个函数：
  engine_status()            → 引擎/模型在不在（供 /api/lanes/reverse/read?check=1）
  analyze(src, out_dir=...)  → 完整分析，返回 doc（同时写 read.json 到 out_dir）
  preview(ask, doc)          → 把一句人话翻成命令预览（不落盘）
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
SCRIPTS = ROOT / "scripts"
CACHE = ROOT / ".cache" / "p33"
# 音频和转写结果分两个子目录：asr_transcribe.py 有一道「产物不许写进源目录」的闸，
# 同目录会被它自己挡住（那是好事，别为了省事把闸拆了）。
CACHE_AUDIO = CACHE / "audio"
CACHE_ASR = CACHE / "asr"
DEPS_ASR = ROOT / ".deps" / "asr"
MODEL_DIR = ROOT / ".deps" / "models"
VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".flv", ".ts"}
READ_VERSION = 1

# 静音判据：-32dB 以下持续 0.30s 以上算「留白」。0.30s 是普通话句读的实测下沿
# （再短就是换气声，切在那儿会把字切两半）。
SILENCE_DB = -32
SILENCE_MIN = 0.30
# 建议切点只从「留白够长」和「句末没留白」两类里挑，且离两端留 0.4s，避免切出空镜。
EDGE_KEEP = 0.4
MAX_SUGGEST = 8
# 「去掉静音」只剪 ≥0.5s 的留白：0.3–0.5s 那批基本是句中换气，全剪会变成机关枪。
SIL_STRIP_MIN = 0.5


# ── 小工具 ────────────────────────────────────────────────────────────────
# P166：走 media.base 的进程级缓存（裸 shutil.which 在 Windows 上一次要 stat 上千次）。
try:  # scripts/ 不在路径里时退回原实现
    from media.base import which_cached as _which
except Exception:  # noqa: BLE001
    _which = shutil.which


def _exe(name):
    p = _which(name)
    return p or name


def _run(cmd, timeout=900):
    return subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout)


def _ffprobe(path):
    out = _run([_exe("ffprobe"), "-v", "error", "-show_streams", "-show_format",
                "-of", "json", str(path)], timeout=120)
    try:
        doc = json.loads(out.stdout or "{}")
    except Exception:
        return {}
    return doc


def media_info(path):
    doc = _ffprobe(path)
    streams = doc.get("streams") or []
    v = next((s for s in streams if s.get("codec_type") == "video"), {})
    a = next((s for s in streams if s.get("codec_type") == "audio"), {})
    try:
        dur = float((doc.get("format") or {}).get("duration") or 0)
    except Exception:
        dur = 0.0
    return {
        "dur": round(dur, 3),
        "has_video": bool(v),
        "has_audio": bool(a),
        "width": int(v.get("width") or 0),
        "height": int(v.get("height") or 0),
        "fps": str(v.get("r_frame_rate") or ""),
        "audio_codec": str(a.get("codec_name") or ""),
        "size": int((doc.get("format") or {}).get("size") or 0),
    }


def _sha256(path, cap=32 * 1024 * 1024):
    h = hashlib.sha256()
    n = 0
    with open(path, "rb") as f:
        while True:
            b = f.read(1024 * 1024)
            if not b:
                break
            h.update(b)
            n += len(b)
            if n >= cap:
                h.update(b"<truncated>")
                break
    return h.hexdigest()


def fingerprint(folder, exts=None):
    """目录指纹：文件数 / 总字节 / 逐文件 (相对路径, 大小, sha256) 的合并哈希。

    mtime 不进哈希：只读操作不会改 mtime，但复制/同步工具会，混进来会把
    「没写」误判成「写了」。内容哈希足够证明零写入。
    """
    p = Path(folder)
    files = []
    if p.is_dir():
        for f in sorted(p.rglob("*")):
            if not f.is_file():
                continue
            if exts and f.suffix.lower() not in exts:
                continue
            try:
                files.append((f.relative_to(p).as_posix(), f.stat().st_size, _sha256(f)))
            except OSError:
                continue
    h = hashlib.sha256()
    for name, size, dg in files:
        h.update(("%s|%d|%s\n" % (name, size, dg)).encode("utf-8"))
    return {"dir": str(p), "count": len(files), "bytes": sum(f[1] for f in files),
            "digest": h.hexdigest()[:32], "files": [f[0] for f in files]}


# ── 引擎 ──────────────────────────────────────────────────────────────────
def _asr_py():
    """跑 ASR 的解释器：优先当前解释器（--target 装的包能 append 进去）。"""
    return sys.executable or "python"


def engine_status(refresh=False):
    """真跑一次 --check，不靠 import 试探（解释器不同、sys.path 不同都会骗人）。"""
    cache = CACHE / "engine.json"
    if not refresh and cache.is_file():
        try:
            doc = json.loads(cache.read_text(encoding="utf-8"))
            if time.time() - float(doc.get("at", 0)) < 600:
                return doc.get("status") or {}
        except Exception:
            pass
    try:
        r = _run([_asr_py(), str(SCRIPTS / "asr_transcribe.py"), "--check"], timeout=180)
        doc = json.loads((r.stdout or "").strip() or "{}")
    except Exception as e:
        doc = {"ok": False, "backend": "faster-whisper", "note": "查不动引擎：%s" % str(e)[:120]}
    st = {
        "ok": bool(doc.get("ok")),
        "backend": doc.get("backend") or "faster-whisper",
        "version": doc.get("version") or "",
        "deps": doc.get("deps") or str(DEPS_ASR),
        "model_dir": doc.get("model_dir") or str(MODEL_DIR),
        "cached_models": doc.get("cached_models") or [],
        "note": doc.get("note") or "",
    }
    try:
        CACHE.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps({"at": time.time(), "status": st}, ensure_ascii=False),
                         encoding="utf-8")
    except Exception:
        pass
    return st


# ── 静音段 ────────────────────────────────────────────────────────────────
_SIL_RE = re.compile(r"silence_(start|end):\s*(-?[\d.]+)")


def silences(src, dur=0.0, noise_db=SILENCE_DB, min_d=SILENCE_MIN):
    """ffmpeg silencedetect → [{start,end,dur}]。

    首尾两段是「片子本身没声」，不是留白，单独标 edge=True：
    talk 抄节奏时不该把开头 0.5s 的黑场当成作者的停顿。
    """
    filt = "silencedetect=noise=%ddB:d=%.2f" % (noise_db, min_d)
    r = _run([_exe("ffmpeg"), "-hide_banner", "-nostats", "-i", str(src),
              "-af", filt, "-f", "null", "-"], timeout=900)
    log = (r.stderr or "") + (r.stdout or "")
    cur = None
    rows = []
    for m in _SIL_RE.finditer(log):
        kind, val = m.group(1), float(m.group(2))
        if kind == "start":
            cur = val
        elif cur is not None:
            rows.append([cur, val])
            cur = None
    if cur is not None and dur:
        rows.append([cur, dur])
    out = []
    for s, e in rows:
        s, e = max(0.0, s), (e if e > s else s)
        d = round(e - s, 3)
        edge = (s <= 0.05) or (bool(dur) and e >= dur - 0.05)
        out.append({"start": round(s, 3), "end": round(e, 3), "dur": d, "edge": edge})
    return out


# ── 转录 ──────────────────────────────────────────────────────────────────
def _audio_wav(src):
    """抽 16k 单声道 wav 到 .cache（不进源目录）。返回 (wav, err)。"""
    CACHE_AUDIO.mkdir(parents=True, exist_ok=True)
    key = _sha256(src, cap=4 * 1024 * 1024)[:16]
    wav = CACHE_AUDIO / ("%s_%s.wav" % (Path(src).stem, key))
    if wav.is_file() and wav.stat().st_size > 1024:
        return wav, ""
    tmp = Path(tempfile.mkdtemp(prefix="p33_"))
    try:
        dst = tmp / "a.wav"
        r = _run([_exe("ffmpeg"), "-y", "-v", "error", "-i", str(src), "-vn",
                  "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(dst)], timeout=900)
        if not dst.is_file() or dst.stat().st_size <= 1024:
            return None, "抽音频失败：%s" % (r.stderr or "")[-200:]
        shutil.move(str(dst), str(wav))
        return wav, ""
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def transcribe(src, model="small", lang="zh"):
    st = engine_status()
    if not st.get("ok"):
        return {"ok": False, "backend": "none", "note": st.get("note") or "引擎没装",
                "segments": []}
    wav, err = _audio_wav(src)
    if err:
        return {"ok": False, "backend": st.get("backend"), "note": err, "segments": []}
    CACHE_ASR.mkdir(parents=True, exist_ok=True)
    out = CACHE_ASR / ("%s.%s.asr.json" % (wav.stem, model))
    # 同一段音频同一模型只转一次：63s/33s 的 CPU 代价不该每点一次就付一遍。
    if out.is_file() and out.stat().st_mtime >= wav.stat().st_mtime:
        try:
            doc = json.loads(out.read_text(encoding="utf-8"))
            if doc.get("ok") and doc.get("segments"):
                doc["cached"] = True
                return doc
        except Exception:
            pass
    r = _run([_asr_py(), str(SCRIPTS / "asr_transcribe.py"), "--src", str(wav),
              "--out", str(out), "--model", model, "--lang", lang], timeout=3600)
    try:
        doc = json.loads((r.stdout or "").strip() or "{}")
    except Exception:
        doc = {"ok": False, "note": "转写脚本没吐出 JSON：%s" % ((r.stderr or "")[-300:])}
    doc.setdefault("backend", st.get("backend"))
    doc.setdefault("segments", [])
    return doc


def _norm(s):
    return re.sub(r"[\s，。、！？；：「」‘’“”（）,.!?;:\"'()\-—…]", "", s or "")


def accuracy(truth, segments):
    """和已知台词对账：去标点后算字符级相似度（不做对齐，只给一个可核的数字）。"""
    from difflib import SequenceMatcher
    hyp = "".join(s.get("text") or "" for s in segments)
    a, b = _norm(truth), _norm(hyp)
    if not a:
        return None
    ratio = SequenceMatcher(None, a, b).ratio() if b else 0.0
    return {"truth_chars": len(a), "hyp_chars": len(b),
            "match_ratio": round(ratio, 4),
            "hit_chars": int(round(ratio * max(len(a), len(b)))),
            "ok": ratio >= 0.85}


# ── 建议切点 ──────────────────────────────────────────────────────────────
def _union(spans):
    """区间并集：把可能重叠的句子区间合成「真正在说话」的那几段。"""
    spans = sorted([(float(a), float(b)) for a, b in spans if b > a])
    out = []
    for a, b in spans:
        if out and a <= out[-1][1] + 1e-6:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def suggest(segments, sils, dur, scene_cuts=None):
    """给切点建议：优先落在留白中点上，其次退到句末。

    每条都带 why（凭什么建议切这儿）和 before/after（这一刀两边各是什么话），
    因为「建议切点」如果只给一个数字，用户没法判断这一刀切下去会不会切到字。
    """
    if not dur:
        return [], {}
    lo, hi = EDGE_KEEP, max(EDGE_KEEP, dur - EDGE_KEEP)
    cuts = [float(c) for c in (scene_cuts or []) if isinstance(c, (int, float))]
    bounds = []
    for seg in segments:
        bounds.append(float(seg.get("start") or 0))
        bounds.append(float(seg.get("end") or 0))
    cand = []
    dropped = 0
    # ① 留白（非首尾）。但**句中的换气也算静音**，切在那儿会把一句话劈两半，
    #    所以先用转录出来的句子区间挡一道：落在某句内部（离两端都 >0.15s）的直接丢。
    for s in sils:
        if s.get("edge") or s["dur"] < SILENCE_MIN:
            continue
        t = round((s["start"] + s["end"]) / 2.0, 3)
        if any(float(g.get("start") or 0) + 0.15 < t < float(g.get("end") or 0) - 0.15
               for g in segments):
            dropped += 1
            continue
        aligned = any(abs(t - b) <= 0.35 for b in bounds)
        score = s["dur"] + (0.6 if aligned else 0.0)
        why = "这里有 %.2fs 静音（%.2f–%.2fs），切在正中间不会切到字" % (
            s["dur"], s["start"], s["end"])
        cand.append({"t": t, "kind": "留白中点",
                     "conf": "high" if (aligned or s["dur"] >= 0.45) else "mid",
                     "sil_dur": s["dur"], "score": round(score, 3), "why": why})
    # ② 句末（附近没留白的，退而求其次，明确标"贴着字"）
    for seg in segments:
        t = float(seg.get("end") or 0)
        if not t:
            continue
        if any(abs(t - c["t"]) < 0.35 for c in cand):
            continue
        cand.append({"t": round(t, 3), "kind": "句末", "conf": "mid", "sil_dur": 0.0,
                     "score": 0.0,
                     "why": "第 %d 句在这里收尾，但前后没有足够留白，切下去会贴着字" % (
                         int(seg.get("i", 0)) + 1)})
    # 边界 → 按分数挑前 N → 按时间排
    cand = [c for c in cand if lo <= c["t"] <= hi]
    total = len(cand)
    cand.sort(key=lambda c: (-c["score"], c["t"]))
    keep = []
    for c in cand:
        if any(abs(c["t"] - k["t"]) < 0.30 for k in keep):
            continue
        keep.append(c)
        if len(keep) >= MAX_SUGGEST:
            break
    keep.sort(key=lambda c: c["t"])
    # 补 before/after（这一刀前一句尾 / 后一句头）与镜头切换标记
    soft = 0
    for c in keep:
        t = c["t"]
        prev = [s for s in segments if float(s.get("end") or 0) <= t + 0.02]
        nxt = [s for s in segments if float(s.get("start") or 0) >= t - 0.02]
        c["before"] = (prev[-1].get("text") or "")[-18:] if prev else ""
        c["after"] = (nxt[0].get("text") or "")[:18] if nxt else ""
        # 这句「是不是真句末」只能靠标点判：转写常整段不带标点，此时不敢说
        # 「正好压在句号后面」，只能说「转写也在这里断开」——否则就是替 ASR 撒谎。
        punct = bool(re.search(r"[。！？!?…]\s*$", (prev[-1].get("text") or "") if prev else ""))
        c["sentence_end"] = punct
        # 只有在「真有转录」时才敢说「转写也在这里断开」——没引擎的时候说这句话，
        # 就是拿不存在的转写给自己作证。
        if c["kind"] == "留白中点" and segments:
            if punct:
                c["why"] += "，正好压在句号后面"
                c["conf"] = "high"
            else:
                c["why"] += "，转写也在这里断开（但转写没给标点，是不是真句末看不出来）"
                if c["sil_dur"] < 0.45:
                    c["conf"] = "mid"
                    soft += 1
        near = [x for x in cuts if abs(x - t) <= 0.25]
        c["scene_cut"] = round(near[0], 3) if near else None
        c["cmd"] = "ffmpeg -ss %.2f -i <源> -c copy <片段>.mp4" % t
    meta = {"candidates": total, "dropped_inside_sentence": dropped,
            "kept": len(keep), "cap": MAX_SUGGEST, "soft": soft,
            "transcribed": bool(segments),
            "note": ("句中的换气静音挡掉了 %d 条（切在那儿会把一句话劈两半）" % dropped)
                    if dropped else ("没有句中的换气静音被挡掉" if segments
                                     else "没有转录：切点只按留白挑，挡不住句中的换气")}
    if soft:
        meta["note"] += "；其中 %d 条留白不到 0.45s 且转写没标点，可能落在句中" % soft
    return keep, meta


# ── 主分析 ────────────────────────────────────────────────────────────────
def _default_out(src):
    stamp = time.strftime("%m%d-%H%M%S")
    return ROOT / "output" / "_tests" / "p33" / ("%s-%s" % (Path(src).stem, stamp))


def analyze(src, out_dir=None, model="small", lang="zh", truth="", scene=0.0, use_probe=True):
    src = Path(str(src)).expanduser()
    if not src.is_file():
        return {"ok": False, "version": READ_VERSION, "note": "源文件不存在：%s" % src}
    if src.suffix.lower() not in VIDEO_EXT:
        return {"ok": False, "version": READ_VERSION,
                "note": "只认视频：%s（拆片支路的输入是参考片，不是音频）" % src.suffix}

    out = Path(str(out_dir)).expanduser() if out_dir else _default_out(src)
    if out.resolve() == src.resolve().parent:
        return {"ok": False, "version": READ_VERSION, "note": "拒绝把产物写进源目录（只读支路）"}
    out.mkdir(parents=True, exist_ok=True)

    t0 = time.time()
    before = fingerprint(src.parent)
    info = media_info(src)
    warns = []

    sils = []
    if info.get("has_audio"):
        sils = silences(src, dur=info["dur"])
    else:
        warns.append("这条没有音轨：只能给镜头切点，转录和静音段都是空的")

    asr = {"ok": False, "backend": "none", "segments": [],
           "note": "没有音轨，跳过转录" if not info.get("has_audio") else "跳过"}
    if info.get("has_audio"):
        asr = transcribe(src, model=model, lang=lang)
        if not asr.get("ok"):
            warns.append("转录没成：%s（时间轴仍然给你，只是没有句子）" % (asr.get("note") or ""))

    segs = asr.get("segments") or []
    # 逐句补「落在哪个留白里」——判断一句话有没有被留白围住，比看总时长有用
    for s in segs:
        gap_after = None
        for x in sils:
            if abs(x["start"] - float(s.get("end") or 0)) <= 0.35:
                gap_after = x["dur"]
                break
        s["gap_after"] = gap_after

    scene_cuts = []
    probe = out / "probe.json"
    if use_probe and probe.is_file():
        try:
            pj = json.loads(probe.read_text(encoding="utf-8"))
            for c in (pj.get("cut_sources") or []):
                if isinstance(c, (int, float)):
                    scene_cuts.append(float(c))
            if scene_cuts:
                warns.append("借用同目录 probe.json 里的 %d 个镜头切点做交叉印证" % len(scene_cuts))
        except Exception:
            pass

    sug, sug_meta = suggest(segs, sils, info["dur"], scene_cuts)

    # 三段账必须能加回去：dur = 净说话 + 留白 + 其他。
    # 早先直接拿「句子区间之和」当说话时长，结果 33.2 + 11.1 > 33.8 —— 句子区间里
    # 本来就含着换气，两块钱重复算了。这里改成区间并集减去其中的静音。
    covered = _union([(float(s.get("start") or 0), float(s.get("end") or 0)) for s in segs])
    covered_sec = sum(b - a for a, b in covered)
    sil_in = 0.0
    for x in sils:
        if x["edge"]:
            continue
        for a, b in covered:
            lo, hi = max(a, x["start"]), min(b, x["end"])
            if hi > lo:
                sil_in += hi - lo
    total_sil = sum(s["dur"] for s in sils if not s["edge"])
    speech = max(0.0, covered_sec - sil_in)
    other = max(0.0, info["dur"] - speech - total_sil)
    chars = sum(int(s.get("chars") or 0) for s in segs)
    stats = {
        "dur": info["dur"],
        "transcribed": bool(segs),
        "speech_sec": round(speech, 2),
        "covered_sec": round(covered_sec, 2),
        "silence_sec": round(total_sil, 2),
        "silence_in_speech_sec": round(sil_in, 2),
        "other_sec": round(other, 2),
        "silence_pct": round(100.0 * total_sil / info["dur"], 1) if info["dur"] else 0.0,
        "sentences": len(segs),
        "chars": chars,
        "cps": round(chars / speech, 2) if speech > 0.2 else None,
        # 两个语速都要给：cps 是「说话时有多快」，cps_overall 是「算上停顿每秒钟吐几个字」。
        # 口播支路的 CPS 校准表比的是后者（一个 26 字句要占 6s，包含句中换气）。
        "cps_overall": round(chars / info["dur"], 2) if info["dur"] else None,
        "first_speech": round(float(segs[0]["start"]), 2) if segs else None,
        "last_speech": round(float(segs[-1]["end"]), 2) if segs else None,
        "suggested_cuts": len(sug),
    }

    acc = None
    if truth:
        tp = Path(str(truth)).expanduser()
        if tp.is_file():
            acc = accuracy(tp.read_text(encoding="utf-8"), segs)
        else:
            warns.append("给了 --truth 但读不到：%s" % tp)

    after = fingerprint(src.parent)
    zero_write = before["digest"] == after["digest"] and before["count"] == after["count"]
    if not zero_write:
        warns.append("源目录指纹变了！before=%s after=%s" % (before["digest"], after["digest"]))

    if not segs and info.get("has_audio") and not asr.get("ok"):
        warns.append("这条只有声音没有字：要转录得先装引擎（见 engine 字段）")
    if len(sug) < 3:
        warns.append("建议切点只有 %d 条，少于 3 条：这条片子要么太短、要么几乎不留白" % len(sug))

    doc = {
        "ok": zero_write,
        "version": READ_VERSION,
        "note": "" if zero_write else "源目录被改动了，整条判失败（只读支路不允许）",
        "src": str(src),
        "src_dir": str(src.parent),
        "out_dir": str(out),
        "media": info,
        "engine": {"ok": bool(asr.get("ok")), "backend": asr.get("backend") or "none",
                   "model": asr.get("model") or model,
                   "note": asr.get("note") or "",
                   "elapsed_ms": asr.get("elapsed_ms")},
        "stats": stats,
        "sentences": segs,
        "silences": sils,
        "suggestions": sug,
        "suggest_meta": sug_meta,
        "accuracy": acc,
        "zero_write": {"before": before["digest"], "after": after["digest"],
                       "count": before["count"], "ok": zero_write,
                       "files": before["files"]},
        "warns": warns,
        "elapsed_ms": int((time.time() - t0) * 1000),
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    (out / "read.json").write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return doc


# ── 命令预览（只出字，不落盘）────────────────────────────────────────────
_CN_NUM = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6,
           "七": 7, "八": 8, "九": 9, "十": 10}


def _ordinal(s):
    m = re.search(r"第\s*(\d+|[一二两三四五六七八九十])\s*(?:句|条|段)", s)
    if not m:
        return None
    v = m.group(1)
    return int(v) if v.isdigit() else _CN_NUM.get(v)


def _secs(s):
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:秒|s\b|sec)", s, re.I)
    return float(m.group(1)) if m else None


def preview(ask, doc):
    """把一句人话翻成候选命令。解析不了就明说解析不了——不猜。"""
    ask = (ask or "").strip()
    if not ask:
        return {"ok": False, "note": "你还没说要干什么", "commands": []}
    segs = doc.get("sentences") or []
    dur = float((doc.get("media") or {}).get("dur") or 0)
    src = doc.get("src") or "<源>"
    name = Path(src).stem
    cmds = []
    understood = []

    def add(label, cmd, why=""):
        cmds.append({"label": label, "cmd": cmd, "why": why})

    # ① 从第 N 句开始 / 掐掉前 N 句
    n = _ordinal(ask)
    if n and ("开始" in ask or "开头" in ask or "掐掉" in ask or "去掉" in ask or "从第" in ask):
        if segs and 1 <= n <= len(segs):
            t = float(segs[n - 1]["start"])
            add("从第 %d 句起（%.2fs）保留" % (n, t),
                "ffmpeg -ss %.2f -i \"%s\" -c copy \"%s_第%d句起.mp4\"" % (t, src, name, n),
                "这一句的起点就是干净的头，前面那段不要了")
            add("反着来：只留前 %d 句（到 %.2fs）" % (n - 1, t),
                "ffmpeg -t %.2f -i \"%s\" -c copy \"%s_前%d句.mp4\"" % (t, src, name, n - 1),
                "如果那句是你要丢的尾，就切成这样")
            understood.append("第 %d 句（%.2f–%.2fs：%s）" % (
                n, t, float(segs[n - 1]["end"]), (segs[n - 1].get("text") or "")[:16]))
        else:
            return {"ok": False, "commands": [],
                    "note": "你说第 %d 句，但这条只转出 %d 句" % (n, len(segs))}

    # ④ 先认出「每 N 秒」——不然「每 8 秒切一段」会被 ② 抢走，只给一个 8s 的切点
    m_every = re.search(r"每\s*(\d+(?:\.\d+)?)\s*秒", ask)
    every = float(m_every.group(1)) if m_every else None
    if every and every > 0:
        parts = []
        t = 0.0
        while t < dur:
            parts.append((t, min(dur, t + every)))
            t += every
        for i, (a, b) in enumerate(parts[:8], 1):
            add("第 %d 段 %.1f–%.1fs" % (i, a, b),
                "ffmpeg -ss %.2f -t %.2f -i \"%s\" -c copy \"%s_%02d.mp4\"" % (a, b - a, src, name, i),
                "等长切，不看你说了什么")
        understood.append("每 %.1fs 一刀，共 %d 段" % (every, len(parts)))

    # ② 在 X 秒切一刀（"每 8 秒"已经走 ④，别再重复报一个 8s 切点）
    if every is None and ("切" in ask or "剪" in ask or "分" in ask):
        t = _secs(ask)
        if t is not None and 0 < t < dur:
            add("在 %.2fs 切一刀（前段）" % t,
                "ffmpeg -t %.2f -i \"%s\" -c copy \"%s_A.mp4\"" % (t, src, name), "切点前")
            add("在 %.2fs 切一刀（后段）" % t,
                "ffmpeg -ss %.2f -i \"%s\" -c copy \"%s_B.mp4\"" % (t, src, name), "切点后")
            near = [s for s in (doc.get("suggestions") or []) if abs(s["t"] - t) <= 0.5]
            understood.append("切点 %.2fs%s" % (
                t, "，离建议切点 %.2fs 很近" % near[0]["t"] if near else "，附近没有建议切点（可能切到字）"))

    # ③ 去掉静音：只剪 ≥0.5s 的，0.3–0.5s 的换气留着（全剪会变成机关枪）
    if ("静音" in ask or "留白" in ask or "空白" in ask) and ("去" in ask or "删" in ask or "剪" in ask):
        allsil = [s for s in (doc.get("silences") or []) if not s.get("edge")]
        keep = [s for s in allsil if s["dur"] >= SIL_STRIP_MIN]
        if not allsil:
            return {"ok": False, "commands": [],
                    "note": "这条没检出留白（阈值 %.0fdB / %.2fs），没什么可去的" % (SILENCE_DB, SILENCE_MIN)}
        if not keep:
            return {"ok": False, "commands": [],
                    "note": "检出的 %d 段留白都短于 %.2fs，剪了只会让语气更赶：不建议去静音" % (
                        len(allsil), SIL_STRIP_MIN)}
        expr = "+".join("between(t,%.2f,%.2f)" % (s["start"], s["end"]) for s in keep[:40])
        add("剪掉 %d 段长留白（共 %.1fs，≥%.2fs 的才剪）" % (
            len(keep), sum(s["dur"] for s in keep), SIL_STRIP_MIN),
            "ffmpeg -i \"%s\" -vf \"select='not(%s)',setpts=N/FRAME_RATE/TB\" "
            "-af \"aselect='not(%s)',asetpts=N/SR/TB\" \"%s_去留白.mp4\"" % (src, expr, expr, name),
            "画面和声音同一条表达式，别只剪一头（会音画错位）")
        understood.append("%d/%d 段留白（%.0fdB 以下 ≥%.2fs）" % (
            len(keep), len(allsil), SILENCE_DB, SIL_STRIP_MIN))
        if len(keep) < len(allsil):
            understood.append("另有 %d 段 0.3–%.2fs 的换气保留（剪掉会变机关枪）" % (
                len(allsil) - len(keep), SIL_STRIP_MIN))

    # ④ 每 N 秒切（已在上面前置处理）

    if not cmds:
        return {"ok": False, "commands": [], "understood": understood,
                "note": "这句我没听懂，也不猜。认识的说法：从第 3 句开始 / 在 12.5 秒切一刀 / "
                        "去掉静音 / 每 8 秒切一段"}
    return {"ok": True, "commands": cmds, "understood": understood,
            "note": "只是预览：这些命令一条都没执行，也没往任何目录写文件",
            "strict": True}
