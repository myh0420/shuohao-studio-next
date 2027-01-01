#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R1 抽样分析：把一条参考片拆成"可复用的节奏事实"。

只读工具：输入一个视频，输出 `probe.json`（+ 一张三联帧接触表）。不产出视频、不改素材。

量什么：
  1. 元数据    —— 时长 / 分辨率 / 帧率 / 有没有音轨（ffprobe）
  2. 切镜点    —— `select='gt(scene,τ)'` + showinfo 读 pts_time（τ 默认 0.35）
  3. 镜长分布  —— 由切点和总时长重建，给出 p10/p90（R2 用它定 min/max shot）
  4. 响度/静音 —— 复用 `check_talk.probe_loudness/probe_silence`，口径与口播质检完全一致
  5. 语速      —— 有字幕轨（ASS/SRT）才有：字数按 `talk_core._plain_len` 计，
                  除以"字幕覆盖的人声时长"，单位字/秒

踩过的坑（别再踩）：
  * `metadata=print` 的行首带 `[Parsed_metadata_N @ ...]` 前缀，不能用 startswith 匹配；
    showinfo 同理，统一用正则搜 `pts_time:`；
  * `-ss` 放 `-i` 前面跑**合成**会把时间轴归零（口播 T5 踩过）；但抽一张静帧没有输出时间轴的
    概念，这里走"快定位"（`-ss` 在 `-i` 前）+ 4 路并发，21 张触表帧 25s → 5.6s（2026-12-21）；
    要老行为就 `fast_seek=False`；
  * 场景阈值别低于 0.25：快剪片会出现"每 2 帧一个切点"，把镜长分布压成 0。

用法：
  python scripts/reverse_probe.py <video> [--out DIR] [--ass E01.ass] [--scene 0.35]
                                 [--sheet 8] [--sheet-workers 4] [--json]
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import check_talk                      # 响度/静音口径与口播质检共用，避免两套标准
import talk_core                       # 字数口径（去掉标点与空白后的字数）

SCENE_TAU = 0.30          # 场景切换阈值（实拍/换景靠它）
MIN_CUT_GAP = 0.20        # 两个切点至少隔这么多秒，滤掉抖动
DIFF_FPS = 4.0            # 帧差检测的采样率（切点精度 ±1/4 秒）
DIFF_W, DIFF_H = 96, 54   # 帧差检测的缩略尺寸（灰度，越小越稳越快）
DIFF_MIN = 2.0            # 平均亮度差门限（0–255）：实测真切镜 2.4–6.9，伪峰 <1.0
DIFF_SUPPRESS = 0.5       # 同一刀的余波（淡入淡出会连出几帧）只留最强那帧
SHEET_MAX_SHOTS = 8       # 接触表最多画几镜（每镜 3 帧）
SHEET_FRAME_W = 240       # 单帧宽（高按比例）


# ── 基础探测 ──────────────────────────────────────────────────────────────
def ffprobe_media(path):
    """返回 {total_sec,w,h,fps,has_audio,codec_v,codec_a,bitrate}。"""
    args = ["ffprobe", "-v", "error", "-print_format", "json",
            "-show_format", "-show_streams", str(path)]
    p = subprocess.run(args, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=120)
    if p.returncode != 0:
        raise RuntimeError("ffprobe 失败：%s" % (p.stderr or "")[:300])
    d = json.loads(p.stdout or "{}")
    streams = d.get("streams") or []
    fmt = d.get("format") or {}
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)

    total = 0.0
    for src in ((fmt.get("duration"),), (v or {}).get("duration", None)):
        try:
            total = float(src[0])
            if total > 0:
                break
        except (TypeError, ValueError):
            continue

    fps = 0.0
    if v:
        raw = v.get("avg_frame_rate") or v.get("r_frame_rate") or "0/0"
        try:
            num, _, den = str(raw).partition("/")
            fps = float(num) / float(den or 1)
        except (ValueError, ZeroDivisionError):
            fps = 0.0

    return {
        "total_sec": round(total, 3),
        "w": int((v or {}).get("width") or 0),
        "h": int((v or {}).get("height") or 0),
        "fps": round(fps, 3),
        "has_audio": bool(a),
        "codec_v": (v or {}).get("codec_name") or "",
        "codec_a": (a or {}).get("codec_name") or "",
        "bitrate": int(float(fmt.get("bit_rate") or 0) or 0),
    }


def detect_cuts_scene(path, scene=SCENE_TAU, total_sec=None, min_gap=MIN_CUT_GAP):
    """场景切分：返回切点时间列表（秒，升序，已去掉首尾与过近的点）。

    用 `select='gt(scene,τ)',showinfo` 过一遍，从 stderr 抓 `pts_time:`。
    实拍片、换景、大范围运镜都靠它；但**文字板/图板类视频会漏**（背景不变、只换字，
    scene 分数常常 < 0.05，实测 8 个图板只报 4 刀），所以还要跑 detect_cuts_diff。
    """
    vf = "select='gt(scene,%.3f)',showinfo" % float(scene)
    args = ["ffmpeg", "-hide_banner", "-nostats", "-loglevel", "info",
            "-i", str(path), "-an", "-vf", vf, "-f", "null", "-"]
    p = subprocess.run(args, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=1800)
    raw = (p.stderr or "")
    pts = [float(x) for x in re.findall(r"pts_time:\s*([0-9]+(?:\.[0-9]+)?)", raw)]
    pts.sort()
    total = float(total_sec or 0.0)
    cuts = []
    for t in pts:
        if t <= 0.05:
            continue                      # 片头第一帧必然"变"，不算切镜
        if total > 0 and t >= total - 0.08:
            continue                      # 片尾同理
        if cuts and t - cuts[-1] < min_gap:
            continue
        cuts.append(round(t, 3))
    return cuts


def _gray_frames(path, fps=DIFF_FPS, w=DIFF_W, h=DIFF_H):
    """把整片抽成 fps 帧率的灰度缩略帧（rawvideo，一次调用，不落盘）。"""
    args = ["ffmpeg", "-hide_banner", "-loglevel", "error",
            "-i", str(path), "-an",
            "-vf", "fps=%g,scale=%d:%d,format=gray" % (fps, w, h),
            "-f", "rawvideo", "-"]
    p = subprocess.run(args, capture_output=True, timeout=1800)
    buf = p.stdout or b""
    size = w * h
    return [buf[i * size:(i + 1) * size] for i in range(len(buf) // size)]


def detect_cuts_diff(path, min_diff=DIFF_MIN, fps=DIFF_FPS,
                     w=DIFF_W, h=DIFF_H, suppress=DIFF_SUPPRESS):
    """帧差切点：给"图板/文字板"这类 scene 抓不到的视频兜底。

    算法：相邻两帧的平均绝对亮度差（0–255），取**局部极大值**且 ≥ min_diff，
    再在 ±suppress 秒内只留最强那个（淡入淡出会连出好几帧小峰）。
    实测：自产 8 板 16:9 报 7 刀（真实 7），2 板 9:16 报 1 刀（真实 1），
    真切镜得分 2.4–6.9，板内动画伪峰 < 1.0。
    """
    frames = _gray_frames(path, fps=fps, w=w, h=h)
    n = len(frames)
    if n < 2:
        return []
    size = float(w * h)
    diffs = [0.0] * n
    for i in range(1, n):
        a, b = frames[i - 1], frames[i]
        s = 0
        for x, y in zip(a, b):
            s += abs(x - y)
        diffs[i] = s / size
    peaks = []
    for i in range(1, n):
        d = diffs[i]
        if d < min_diff:
            continue
        left = diffs[i - 1] if i > 0 else 0.0
        right = diffs[i + 1] if i + 1 < n else 0.0
        if d < left or d < right:
            continue                       # 只要局部极大，不要"上升沿"
        peaks.append((i / float(fps), d))
    # 抑制余波：按时间排序，同一窗口里留最强
    peaks.sort()
    out = []
    for t, d in peaks:
        if out and t - out[-1][0] < suppress:
            if d > out[-1][1]:
                out[-1] = (t, d)
            continue
        out.append((t, d))
    return [{"t": round(t, 3), "diff": round(d, 2)} for t, d in out]


def merge_cuts(scene_cuts, diff_cuts, total_sec=None, min_gap=MIN_CUT_GAP):
    """两路切点取并集：帧差切点优先（带 diff 分值），scene 补实拍片。

    返回 [{t, src:'diff'|'scene', diff?}]，升序、已去重。
    """
    pool = []
    for c in diff_cuts:
        pool.append({"t": float(c["t"]), "src": "diff", "diff": c["diff"]})
    for t in scene_cuts:
        pool.append({"t": float(t), "src": "scene"})
    pool.sort(key=lambda x: x["t"])
    total = float(total_sec or 0.0)
    out = []
    for c in pool:
        if c["t"] <= 0.05:
            continue
        if total > 0 and c["t"] >= total - 0.08:
            continue
        if out and c["t"] - out[-1]["t"] < min_gap:
            # 同一刀被两路同时报：保留带分值的 diff，但补上 scene 佐证
            if c["src"] == "scene" and out[-1]["src"] == "diff":
                out[-1]["scene_confirm"] = True
            continue
        out.append(c)
    return out


def build_shots(cuts, total_sec):
    """切点 + 总时长 → 镜表。最后一镜收在总时长上。"""
    edges = [0.0] + list(cuts) + [round(float(total_sec or 0.0), 3)]
    shots = []
    for i in range(len(edges) - 1):
        a, b = edges[i], edges[i + 1]
        dur = round(b - a, 3)
        if dur <= 0.02:
            continue
        shots.append({"i": len(shots) + 1, "in": round(a, 3),
                      "out": round(b, 3), "dur": dur})
    return shots


def percentile(vals, q):
    if not vals:
        return 0.0
    s = sorted(vals)
    if len(s) == 1:
        return float(s[0])
    k = (len(s) - 1) * float(q)
    lo, hi = math.floor(k), math.ceil(k)
    if lo == hi:
        return float(s[int(k)])
    return float(s[lo] + (s[hi] - s[lo]) * (k - lo))


def cut_rate_per_10s(cuts, window_sec=40.0, bin_sec=10.0):
    """开头 window_sec 内逐 bin_sec 秒的切点数——开场节奏的唯一量化口径。

    cuts 允许是 [3.2, ...] 或 [{'t':3.2,...}]（合并后的切点带来源标记）。
    """
    times = cut_times(cuts)
    out = []
    nb = int(window_sec / bin_sec)
    for i in range(nb):
        a, b = i * bin_sec, (i + 1) * bin_sec
        out.append(sum(1 for t in times if a <= t < b))
    return out


def cut_times(cuts):
    """切点表 → 时间列表（兼容纯浮点与带 src 的对象两种写法）。"""
    out = []
    for c in cuts or []:
        if isinstance(c, dict):
            try:
                out.append(float(c.get("t")))
            except (TypeError, ValueError):
                continue
        else:
            try:
                out.append(float(c))
            except (TypeError, ValueError):
                continue
    return out


# ── 字幕 / 语速 ───────────────────────────────────────────────────────────
_ASS_TAG = re.compile(r"\{[^}]*\}")
_HTML_TAG = re.compile(r"<[^>]+>")


def _clean_cue_text(s):
    s = _ASS_TAG.sub("", str(s or ""))
    s = _HTML_TAG.sub("", s)
    s = s.replace("\\N", " ").replace("\\n", " ")
    return s.strip()


def parse_ass(path):
    """读 ASS/SSA 的 Dialogue 行 → [{start,end,text}]。按 Format 行定位字段，不写死列号。"""
    cues = []
    p = Path(path)
    if not p.exists():
        return cues
    fmt = None
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.lower().startswith("format:"):
            fmt = [x.strip().lower() for x in line.split(":", 1)[1].split(",")]
            continue
        if not line.lower().startswith("dialogue:"):
            continue
        if not fmt:
            fmt = ["layer", "start", "end", "style", "name",
                   "marginl", "marginr", "marginv", "effect", "text"]
        parts = line.split(":", 1)[1].split(",", len(fmt) - 1)
        if len(parts) < len(fmt):
            continue
        row = dict(zip(fmt, parts))
        try:
            a = _ass_time(row.get("start", ""))
            b = _ass_time(row.get("end", ""))
        except ValueError:
            continue
        txt = _clean_cue_text(row.get("text", ""))
        if b > a and txt:
            cues.append({"start": a, "end": b, "text": txt})
    return cues


_SRT_TIME = re.compile(r"(\d+):(\d\d):(\d\d)[,.](\d{1,3})")


def parse_srt(path):
    cues = []
    p = Path(path)
    if not p.exists():
        return cues
    blocks = re.split(r"\n\s*\n", p.read_text(encoding="utf-8", errors="replace"))
    for b in blocks:
        lines = [x for x in b.splitlines() if x.strip()]
        if not lines:
            continue
        ti = next((k for k, l in enumerate(lines) if "-->" in l), None)
        if ti is None:
            continue
        m = re.findall(_SRT_TIME, lines[ti])
        if len(m) < 2:
            continue
        a = _srt_time(m[0])
        b2 = _srt_time(m[1])
        txt = _clean_cue_text(" ".join(lines[ti + 1:]))
        if b2 > a and txt:
            cues.append({"start": a, "end": b2, "text": txt})
    return cues


def _ass_time(s):
    m = re.match(r"^\s*(\d+):(\d\d):(\d\d)[.:](\d{1,2})\s*$", str(s))
    if not m:
        raise ValueError("bad ass time")
    h, mi, se, cs = (int(x) for x in m.groups())
    return h * 3600 + mi * 60 + se + cs / 100.0


def _srt_time(t):
    h, mi, se, ms = t
    return int(h) * 3600 + int(mi) * 60 + int(se) + int(ms.ljust(3, "0")) / 1000.0


def probe_speech(cues):
    """字幕 → 字数/覆盖时长/语速（字每秒）。无字幕返回 None。"""
    if not cues:
        return None
    chars = 0
    speech = 0.0
    for c in cues:
        chars += talk_core._plain_len(c["text"])
        speech += max(0.0, c["end"] - c["start"])
    if speech <= 0:
        return None
    return {"cues": len(cues), "chars": chars,
            "speech_sec": round(speech, 3),
            "cps": round(chars / speech, 2)}


# ── 三联帧接触表 ──────────────────────────────────────────────────────────
def _pick_shots(shots, n):
    """从整段均匀取样，别只看开头（开头往往是最碎的预告段）。"""
    if len(shots) <= n:
        return shots
    step = len(shots) / float(n)
    return [shots[min(len(shots) - 1, int(i * step))] for i in range(n)]


def _grab(path, t, out_png, width=SHEET_FRAME_W, fast_seek=True):
    """抽一帧静帧。fast_seek: `-ss` 提到 `-i` 前面。

    T5 的教训「`-ss` 放前面会让时间轴归零」说的是**输出时间戳**——合成时 ass 会整体错位；
    这里只要一张静帧，输出 pts 无所谓，用快速定位能少解码 t 秒的前戏，24 张触表帧
    从 30s 降到几秒（2026-12-21 实测）。内容仍是 t 处的帧（ffmpeg 会从前一个关键帧精确解码）。
    """
    t = max(0.0, float(t))
    if fast_seek:
        args = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-ss", "%.3f" % t, "-i", str(path), "-frames:v", "1",
                "-vf", "scale=%d:-2" % width, str(out_png)]
    else:
        args = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(path), "-ss", "%.3f" % t, "-frames:v", "1",
                "-vf", "scale=%d:-2" % width, str(out_png)]
    subprocess.run(args, capture_output=True, text=True, timeout=120)
    return out_png.exists() and out_png.stat().st_size > 0


SHEET_WORKERS = 4           # 触表抽帧并发数（24 次 ffmpeg 起进程，4 路最稳）


def make_sheet(path, shots, out_png, max_shots=SHEET_MAX_SHOTS, workers=None):
    """每镜抽 3 帧（10%/50%/90%）横向拼一行，最多 max_shots 行。失败只返回 None。

    抽帧走并发（`SHEET_WORKERS`，环境变量 `REVERSE_SHEET_WORKERS` 可覆盖，=1 退回顺序），
    但拼图仍按镜号顺序 —— 行序不能乱。
    """
    try:
        from PIL import Image, ImageDraw
    except Exception:
        return None
    picks = _pick_shots(shots, max_shots)
    if not picks:
        return None
    tmp = out_png.parent / "_tmp_frames"
    tmp.mkdir(parents=True, exist_ok=True)

    jobs = []
    for s in picks:
        for k, frac in enumerate((0.1, 0.5, 0.9)):
            t = s["in"] + s["dur"] * frac
            jobs.append((s, k, t, tmp / ("s%03d_%d.png" % (s["i"], k))))

    n = workers if workers is not None else SHEET_WORKERS
    try:
        n = int(os.environ.get("REVERSE_SHEET_WORKERS", n))
    except Exception:
        pass
    if n and n > 1 and len(jobs) > 1:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(n, len(jobs))) as ex:
            list(ex.map(lambda j: _grab(path, j[2], j[3]), jobs))
    else:
        for s, k, t, f in jobs:
            _grab(path, t, f)
    try:
        rows = []
        for s in picks:
            fr = []
            for k in range(3):
                f = tmp / ("s%03d_%d.png" % (s["i"], k))
                if f.exists() and f.stat().st_size > 0:
                    fr.append(Image.open(f).convert("RGB"))
            if fr:
                rows.append((s, fr))
        if not rows:
            return None
        fw = rows[0][1][0].width
        fh = rows[0][1][0].height
        label_h = 26
        sheet = Image.new("RGB", (fw * 3, (fh + label_h) * len(rows)), (16, 18, 22))
        d = ImageDraw.Draw(sheet)
        for r, (s, fr) in enumerate(rows):
            y = r * (fh + label_h)
            for c, im in enumerate(fr[:3]):
                sheet.paste(im.resize((fw, fh)), (c * fw, y + label_h))
            d.text((8, y + 6), "S%02d  %.1f-%.1fs  dur %.2fs"
                   % (s["i"], s["in"], s["out"], s["dur"]), fill=(210, 214, 220))
        sheet.save(out_png, quality=88)
        return out_png
    except Exception:
        return None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── 汇总 ─────────────────────────────────────────────────────────────────
def load_meta(probe_path):
    """从旧 probe.json 里取出"跟切点无关"的那几段（P26）。

    为什么要有它：改切镜灵敏度只需重切。ffprobe 元信息、静音、响度、字幕语速
    在同一条片上与阈值无关，逐帧扫两遍纯属白烧。
    """
    doc = json.loads(Path(probe_path).read_text(encoding="utf-8"))
    keep = ("media", "silence", "loudness", "speech", "subtitle", "src", "src_bytes")
    return {k: doc.get(k) for k in keep if k in doc}


def run_probe(path, out_dir=None, ass_path=None, scene=SCENE_TAU,
              sheet_max=SHEET_MAX_SHOTS, with_sheet=True, quiet=False,
              sheet_workers=None, reuse_meta=None):
    src = Path(path).resolve()
    if not src.exists():
        raise FileNotFoundError("参考片不存在：%s" % src)
    out = Path(out_dir).resolve() if out_dir else src.parent
    (out / "probe").mkdir(parents=True, exist_ok=True)

    reused = load_meta(reuse_meta) if reuse_meta else {}
    if reused.get("media"):
        # 只重切：元信息 / 静音 / 响度 / 字幕语速全部搬旧 probe，省掉两遍全片扫
        media = reused["media"]
        sil = reused.get("silence")
        loud = reused.get("loudness")
        speech = reused.get("speech")
        subtitle = reused.get("subtitle") or {"file": "", "kind": "", "cues": 0}
        cues = []
        sub_kind = subtitle.get("kind") or ""
    else:
        media = ffprobe_media(src)
    # 两路切点：scene 抓实拍换景，diff 抓文字板/图板（scene 对后者基本瞎）
    scene_cuts = detect_cuts_scene(src, scene=scene, total_sec=media["total_sec"])
    diff_cuts = detect_cuts_diff(src)
    cuts = merge_cuts(scene_cuts, diff_cuts, total_sec=media["total_sec"])
    times = cut_times(cuts)
    shots = build_shots(times, media["total_sec"])
    durs = [s["dur"] for s in shots]

    if not reused:
        sil = check_talk.probe_silence(src) if media["has_audio"] else {}
        loud = check_talk.probe_loudness(src) if media["has_audio"] else {}

        cues = []
        sub_kind = ""
        if ass_path:
            ap = Path(ass_path)
            cues = parse_ass(ap) if ap.suffix.lower() in (".ass", ".ssa") else parse_srt(ap)
            sub_kind = ap.suffix.lstrip(".").lower()

    report = {
        "version": 2,
        "src": str(src),
        "src_bytes": src.stat().st_size,
        "src_mtime": round(src.stat().st_mtime, 3),
        "probed_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "params": {"scene_tau": scene, "min_cut_gap": MIN_CUT_GAP,
                   "diff_fps": DIFF_FPS, "diff_min": DIFF_MIN},
        "media": media,
        "cuts": cuts,
        "cut_sources": {"scene": len(scene_cuts), "diff": len(diff_cuts),
                        "merged": len(cuts)},
        "shots": shots,
        "shot_stats": {
            "count": len(shots),
            "avg": round(sum(durs) / len(durs), 3) if durs else 0.0,
            "min": round(min(durs), 3) if durs else 0.0,
            "max": round(max(durs), 3) if durs else 0.0,
            "p10": round(percentile(durs, 0.10), 3),
            "p50": round(percentile(durs, 0.50), 3),
            "p90": round(percentile(durs, 0.90), 3),
        },
        "cut_rate_per_10s": cut_rate_per_10s(cuts),
        "silence": sil,
        "loudness": loud,
        "speech": speech if reused else probe_speech(cues),
        "subtitle": subtitle if reused else {
            "file": str(Path(ass_path).resolve()) if ass_path else "",
            "kind": sub_kind, "cues": len(cues)},
        "sheet": "",
    }
    if with_sheet and shots:
        sp = out / "probe" / "contact_sheet.jpg"
        if make_sheet(src, shots, sp, max_shots=sheet_max, workers=sheet_workers):
            report["sheet"] = str(sp)

    (out / "probe.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    if not quiet:
        print(fmt_probe(report))
    return report


def fmt_probe(r):
    m, st = r.get("media") or {}, r.get("shot_stats") or {}
    cs = r.get("cut_sources") or {}
    sp, sil, ld = r.get("speech"), r.get("silence") or {}, r.get("loudness") or {}
    L = ["参考片分析：%s" % Path(r.get("src", "")).name]
    L.append("  %d×%d · %.2fs · %.1ffps · 音轨 %s"
             % (m.get("w", 0), m.get("h", 0), m.get("total_sec", 0),
                m.get("fps", 0), "有" if m.get("has_audio") else "无"))
    L.append("  切镜 %d 个（scene %d / 帧差 %d 去重合并）· 镜长 均 %.2fs（p10 %.2f / p90 %.2f，%.2f–%.2fs）"
             % (st.get("count", 0), cs.get("scene", 0), cs.get("diff", 0),
                st.get("avg", 0), st.get("p10", 0), st.get("p90", 0),
                st.get("min", 0), st.get("max", 0)))
    L.append("  开场切点  前 40s 逐 10s：%s"
             % " / ".join(str(x) for x in r.get("cut_rate_per_10s") or []))
    if sil.get("ratio") is not None:
        L.append("  静音占比  %.1f%%（%d 段，最长 %.2fs）"
                 % (sil["ratio"] * 100, sil.get("segments") or 0, sil.get("max_run") or 0))
    try:
        if ld and math.isfinite(float(ld.get("lufs"))):
            L.append("  响度      %.1f LUFS / %.1f dBTP" % (ld["lufs"], ld["tp"]))
        elif ld:
            L.append("  响度      不可测（音轨几乎全静音）")
    except (TypeError, ValueError):
        pass
    if sp:
        L.append("  语速      %.2f 字/秒（%d 字 / %.2fs 字幕覆盖）"
                 % (sp["cps"], sp["chars"], sp["speech_sec"]))
    else:
        L.append("  语速      —（没有字幕轨，算不出字数）")
    if r.get("sheet"):
        L.append("  接触表    %s" % r["sheet"])
    return "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description="R1 参考片抽样分析（只读）")
    ap.add_argument("video", help="参考片路径（mp4/mov/mkv…）")
    ap.add_argument("--out", default="", help="产出目录（默认与视频同目录）")
    ap.add_argument("--ass", default="", help="同名字幕轨（.ass/.srt），有才算语速")
    ap.add_argument("--scene", type=float, default=SCENE_TAU, help="场景阈值，默认 0.35")
    ap.add_argument("--sheet", type=int, default=SHEET_MAX_SHOTS, help="接触表最多几镜")
    ap.add_argument("--no-sheet", action="store_true", help="不出接触表（更快）")
    ap.add_argument("--sheet-workers", type=int, default=0,
                    help="触表抽帧并发度（0=用 SHEET_WORKERS / 环境变量）")
    ap.add_argument("--reuse-meta", default="",
                    help="从这份 probe.json 复用元信息，只重算切点（改灵敏度时用）")
    ap.add_argument("--json", action="store_true", help="打印 JSON")
    a = ap.parse_args(argv)
    try:
        rep = run_probe(a.video, out_dir=a.out or None, ass_path=a.ass or None,
                        scene=a.scene, sheet_max=a.sheet,
                        with_sheet=not a.no_sheet, quiet=a.json,
                        sheet_workers=(a.sheet_workers or None),
                        reuse_meta=(a.reuse_meta or None))
    except Exception as e:
        print("分析失败：%s" % e, file=sys.stderr)
        return 1
    if a.json:
        print(json.dumps(rep, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
