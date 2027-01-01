#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""check_talk.py — 口播支路的质检（P4）。

为什么要独立成文件：T6 自检里原先只有"文件在不在 + 字幕像素覆盖"，
而口播最容易翻车的三件事恰好都不在文件层面：
  1) 字幕文件在、却一句没烧进画面（P2 踩过：`ass` 排在 `fps` 之后整句不渲染）；
  2) 音画不同步（音轨比画面长、最后一镜裁掉半句）；
  3) 静音占比过高（edge-tts 某句合成失败 → 空 mp3，听感上"卡住"）。

所以这里给三项硬指标 + 若干辅助指标，既跑在 T6 里，也能单独对任意 run 目录复检：

    python scripts/check_talk.py <run_dir>
    python scripts/check_talk.py <run_dir> --json      # 机器可读
    python scripts/check_talk.py <run_dir> --no-pixel  # 只跳过逐帧字幕（进度条照跑）
    python scripts/check_talk.py <run_dir> --no-hud    # 连进度条也不查（要写清为什么）

P73：进度条这一项不再跟 `--no-pixel` 绑死。它判的是"画面问题"，是 T6 唯一的
画面硬指标；以前加到 --no-pixel 里，谁图快都会把唯一能抓画面毛病的那一项静默关掉。

输出 talk_report.json 的结构（T6 会写进产出目录）：
    {"at": ..., "ok": bool, "problems": [...], "warnings": [...], "info": {...},
     "metrics": {"coverage": {...}, "av": {...}, "silence": {...},
                 "pace": {...}, "loudness": {...}, "shots": {...}, "subs": {...}}}
"""
from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import sys
from pathlib import Path

# 判定阈值集中在这里：以后调门槛只改这一处，别散落在 if 里
SUB_LIT_MIN = 0.50        # 一句字幕在采样窗口里"亮"的帧占比低于 50% → 判这句没渲染
SUB_YMAX_THR = 160        # 底部字幕带亮度峰值阈值（0-255）
AV_DRIFT_MAX = 0.15       # 成片时长与音轨总长的允许偏差（秒）
SILENCE_MAX = 0.45        # 静音占比上限（TTS 正常叙述实测 28–38%，空句才会顶到 60%+）
SILENCE_FAIL = 0.75       # 超过这个比例基本就是"没有声音"，判死（stub 轨除外）
SILENCE_RUN_MAX = 2.0     # 单个静音段上限（秒）：叙述里超过 2 秒不动基本就是"卡住"了
SILENCE_DB = -40          # 静音判定门限（dB）
SILENCE_MIN_LEN = 0.45    # 多长的一段才算"静音"（0.25 会把句读停顿也数进去，实测虚高 10 个点）
SHOT_MIN, SHOT_MAX = 3.0, 14.0   # 镜长合理区间（秒），超出只 warn 不判死
TAIL_SHORT_MIN = 2.0             # 收尾板下限：末镜短于 SHOT_MIN 但 ≥ 2s 视为正常（稿子最后一句决定的）
SUBS_MAX_LINES = 3        # 单句字幕最多折几行

# P55：底部进度条「真的在动」——这一组只看画面，不看字幕/音轨。
# 起因：P52/P53/P54 三批的问题全在画面上（条冻 4s、上限撞 22 次、整条没叠），而 T6
# 原来的三项硬指标（字幕像素 / 音画偏差 / 静音）全都是绿的就放行了。
HUD_BAR_H = 4             # 探针只取最底部这么多行（条可能更高，取底部必落在条内）
HUD_FPS_MAX = 30          # 采样帧率上限（跟成片同帧率才看得到"3 帧跳变"）
HUD_FRAMES_MAX = 3000     # 长片按总帧数封顶抽，rawvideo 内存控制在 20MB 量级
HUD_MIN_CONTRAST = 12     # 底部带「条 vs 底」亮度极差下限：低于它等于没画条
HUD_JUMP_STEPS = 3.0      # 相邻采样帧允许的最大跳变（单位：30fps 下的一帧理论步长）
HUD_FROZEN_MAX = 0.10     # 冻帧占比上限（|Δ| < 半步长算冻）
HUD_MIN_FRAMES = 12       # 采到的帧数少于这个数就不下结论
HUD_MIN_WIDTH_RATIO = 0.02  # 条宽连帧宽的 2% 都没到过 → 当没条
# P113：条不一定贴着最底、也不一定从第 0 列起。
# 代码生成支路的进度条画在左边距上（不在 x=0）、离底约 50px（不贴底），
# 拿"只看最底 4 行、从 x=0 数连续命中"这把尺子去量，结论是"底部没有进度条"——
# 片子明明在动，只是尺子按"贴底 + 顶到左边"设计的。这两个数就是把尺子放宽：
HUD_ZONE_RATIO = 0.20     # 找条时扫成片底部这么高的一条带
HUD_FIND_FRAMES = 8       # 定位只用这么几帧（够看出"宽度在涨"），不为此扫全片
HUD_FIND_GROW = 60        # 首末帧宽度至少涨这么多像素才算"这条在推进"
# P87：条"长度对不对"。跳变与冻帧都过、但条只铺到一半的片子，前两项全绿。
# 只 warn 不拦：一加进 problems，历史产物全部要按新口径重判。
HUD_FILL_MIN = 0.97       # 末帧条宽 / 帧宽 的下限（留 3% 给右侧留白与编码糊边）
HUD_RATE_MIN = 0.90       # 平均推进速率 / 理论速率 的下限

# P85：插画背景的两条新口径。**只报不拦**（写进 warnings，不进 problems）——
# 理由是这两件事都会误判：对比度依赖"文字带里到底有没有大字"，相似度依赖构图而非内容。
# 一条片子不该因为"这一镜的字恰好小"就判死，但复查的人必须看得见。
ART_MIN_RATIO = 4.5       # WCAG AA 正文线；低于它记一条 warn
ART_DUP_DIST = 8          # 相邻镜 dHash 距离小于它 → 太像，建议换提示词
# P86：隔镜复用（第一镜与第三镜同图、中间夹一镜别的）。门槛比相邻更严：
# 隔得越远，"像"越不刺眼，真要像到几乎同一张才值得提一句；否则同风格插画会被
# 一对对点出来，警告就没人看了。
ART_NEAR_DIST = 6
ART_NEAR_GAP = 3          # 镜位差上限（3 = 最多隔两镜）
# 量对比度时取哪一段：P83 的默认带是 0.45–0.98，那是照着 Pillow 通道的落款区量的。
# P85 真机撞墙：html 通道的大标题从 0.32 起排（VY=0.32），旧带**一个字都框不到**，
# 于是 text_contrast 返回 None、整条片子被静默跳过（"n_measured=0"看着像没插画）。
# 这里改成 0.22–0.98：从标题区顶到画面底，两套版式都覆盖。
# 分区量：上段罩大标题、下段罩副行与落款，取两者中最差的一段（理由见 talk_art.text_contrast_multi）
ART_BANDS = ((0.22, 0.48), (0.48, 0.98))


# ── 基础 IO ───────────────────────────────────────────────────────────────
def _read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return {} if default is None else default


def _run(cmd, timeout=300):
    """跑一个 ffmpeg/ffprobe，返回 (stdout, stderr)；缺二进制时返回空串而不抛。"""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
        return r.stdout or "", r.stderr or ""
    except Exception as e:
        return "", "EXEC_FAIL: %s" % e


# ── 1. 字幕是否真的烧进画面（像素级）──────────────────────────────────────
def probe_sub_coverage(mp4, cues, band=(0.80, 1.00), step_fps=4.0,
                       ymax_thr=SUB_YMAX_THR, lit_min=SUB_LIT_MIN):
    """逐句量底部字幕带的亮度，返回 {samples, cues:[{i,lit}], missing:[...]}。

    只用像素说话：ASS 文件存在、T5 报"字幕 N 条"都不算数。
    """
    y0, y1 = band
    vf = ("fps=%g,crop=iw:ih*%.3f:0:ih*%.3f,signalstats,"
          "metadata=print:key=lavfi.signalstats.YMAX" % (step_fps, y1 - y0, y0))
    _, err = _run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(mp4),
                   "-vf", vf, "-f", "null", "-"])
    samples, t = [], None
    for line in (err or "").splitlines():
        # 行首带 "[Parsed_metadata_3 @ 0x...] " 前缀 → 不能用 startswith
        mt = re.search(r"pts_time:([0-9.]+)", line)
        if mt:
            t = float(mt.group(1))
            continue
        my = re.search(r"YMAX=(\d+)", line)
        if my and t is not None:
            samples.append((t, int(my.group(1))))
            t = None
    if not samples:
        return {"samples": 0, "cues": [], "missing": [], "error": "没有采到帧（ffmpeg 不可用？）"}

    per, missing = [], []
    for i, c in enumerate(cues):
        s, e = float(c.get("start") or 0), float(c.get("end") or 0)
        win = [y for (tt, y) in samples if s + 0.05 <= tt <= max(s + 0.05, e - 0.05)]
        if not win:
            per.append({"i": i + 1, "lit": None})
            continue
        lit = sum(1 for y in win if y >= ymax_thr) / float(len(win))
        per.append({"i": i + 1, "lit": round(lit, 3)})
        if lit < lit_min:
            missing.append(i + 1)
    return {"samples": len(samples), "cues": per, "missing": missing}


# ── 1.5 底部进度条是否真的在动（像素级）──────────────────────────────────
def _hud_raw(mp4, w, bar_h, fps, timeout=600, top=0):
    """把成片底部（往上跳过 top 行后的）bar_h 行抽成灰度 rawvideo；一次扫全片。

    P113：`top` 是"条离底多远"。默认 0 表示条贴着最底那几行（口播支路就是这样）；
    代码生成支路的条离底约 50px，得先定位再按这个偏移裁。

    返回 `(raw, err, bar_h_used)`。**高度必须是偶数**：yuv420 的色度是 2×2 子采样，
    裁奇数行 ffmpeg 会把高度悄悄对齐上去，于是每帧字节数比 `w*bar_h` 多一截，
    reshape 出来的画面整片错位——宽度全算成 0（实测：定位到 3px 高的条，量出来宽 0）。
    这里统一把高度上取整到偶数，并把实际用的高度交回去，调用方按它 reshape。
    """
    bh = max(2, int(bar_h))
    bh += bh % 2
    base = bh + max(0, int(top))
    # P113：crop 的 y 也必须是偶数。yuv420 色度 2×2 子采样，y 给奇数时 ffmpeg 会静默
    # 对齐到偶数行——4px 高的条整条被挪走一行，只剩背景，对比度从 96 掉到 2，
    # 判成"底部没有进度条"。真机踩过：同一个文件顶栏给 off=203（y=1713，奇数）判死，
    # off=202（y=1714）通过。这里把 y 向上取偶（宁可丢条最底一行，也不整条挪进背景）。
    vf = "fps=%g,crop=iw:%d:0:2*ceil((ih-%d)/2),format=gray" % (fps, bh, base)
    try:
        r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error",
                            "-i", str(mp4), "-vf", vf, "-f", "rawvideo", "-"],
                           capture_output=True, timeout=timeout)
    except Exception as e:
        return b"", "EXEC_FAIL: %s" % e, bh
    if r.returncode != 0:
        err = (r.stderr or b"").decode("utf-8", "replace").strip().replace("\n", " ")
        return b"", "ffmpeg 退出码 %s：%s" % (r.returncode, err[-160:]), bh
    return r.stdout or b"", "", bh


def _hud_widths(raw, w, bar_h):
    """raw 灰度帧 → (每帧从 x=0 起连续命中的列数, bg, hi, thr)。

    为什么不用 signalstats：一条 4px 条每帧只涨 0.5 个亮度级，`crop + scale=1:1`
    压成 1 个像素后落在 8bit 量化台阶里，好片也会被算成"冻了 56%"（P54 实测）。
    这里的做法是**数像素**：逐列取 bar_h 行的最大亮度，跟自适应阈值比，再从 x=0
    数连续命中长度——分辨率到 1px，和 P54 的逐帧截图口径一致。
    """
    fsz = w * bar_h
    n = (len(raw) // fsz) if fsz else 0
    if n <= 0:
        return [], 0.0, 0.0, 0.0
    try:
        import numpy as np
    except Exception:
        return [], 0.0, 0.0, 0.0
    a = np.frombuffer(raw[:n * fsz], dtype=np.uint8).reshape(n, bar_h, w)
    prof = a.max(axis=1).astype(np.int16)          # 逐列最大亮度：(n, w)
    bg = float(np.median(prof))
    hi = float(np.percentile(prof, 99.5))          # 条的颜色只占画面宽度的一部分，取高分位
    thr = bg + 0.5 * (hi - bg)
    hit = prof >= thr
    # 补 1px 空洞：H.264 在细线上常丢一列，留着会把条宽削掉几像素、算出假跳变
    fill = np.zeros_like(hit)
    fill[:, 1:-1] = hit[:, :-2] & hit[:, 2:]
    hit = hit | (~hit & fill)
    first_false = np.argmax(~hit, axis=1)
    first_false = np.where(hit.all(axis=1), w, first_false)
    return [int(v) for v in first_false], bg, hi, float(thr)


def _hud_span_widths(raw, w, bar_h):
    """raw 灰度帧 → (每帧"第一段连续命中"的宽度, bg, hi, thr, 左端列)。

    P113：`_hud_widths` 从 x=0 数连续命中——它假设条顶到画面左边（口播支路的条就是这样）。
    代码生成支路的条画在左边距上（实测从第 92 列起），拿那把尺子量，每帧宽度都等于左边距，
    于是"整片宽度不变 = 一条冻死的条"，或者干脆判"没有条"。
    这里改成量**一段**：从左往右第一个命中列是左端，之后连续命中的长度是宽度。
    左边距在整片里是常量，所以宽度序列仍然只反映"条推进了多少"。
    """
    fsz = w * bar_h
    n = (len(raw) // fsz) if fsz else 0
    if n <= 0:
        return [], 0.0, 0.0, 0.0, 0
    try:
        import numpy as np
    except Exception:
        return [], 0.0, 0.0, 0.0, 0
    a = np.frombuffer(raw[:n * fsz], dtype=np.uint8).reshape(n, bar_h, w)
    prof = a.max(axis=1).astype(np.int16)
    bg = float(np.median(prof))
    hi = float(np.percentile(prof, 99.5))
    thr = bg + 0.5 * (hi - bg)
    hit = prof >= thr
    # 与 `_hud_widths` 同一套补洞：H.264 在细线上常丢一列
    fill = np.zeros_like(hit)
    fill[:, 1:-1] = hit[:, :-2] & hit[:, 2:]
    hit = hit | (~hit & fill)
    any_hit = hit.any(axis=1)
    left = np.argmax(hit, axis=1)                     # 第一个命中列（全不命中时是 0）
    # 从 left 起到第一个断点的长度。不能用 cumprod：累积乘积一旦在最左边吃到 0，
    # 整行都是 0（第一版就是这么写的，量出来整片宽度全 0）。
    # 换成"每列到它右边最近的那个未命中列"：反向取最小值，再减 left。
    idx = np.arange(w)[None, :]
    nxt_false = np.where(hit, w, idx)
    nxt_false = np.minimum.accumulate(nxt_false[:, ::-1], axis=1)[:, ::-1]
    widths = np.where(any_hit, nxt_false[np.arange(n), left] - left, 0)
    widths = [int(v) for v in widths]
    try:
        left_med = int(np.median(left[any_hit])) if any_hit.any() else 0
    except Exception:
        left_med = 0
    return widths, bg, hi, float(thr), left_med


HUD_SUB_QUANT = 0.2      # 面积法尺子的等效量化台阶（条宽可分辨到约 0.2px）
HUD_SUB_NEG_MAX = 0.02   # 浮点宽度序列里负增量超过 2% 就当这把尺子在这条片子上不稳


def _hud_span_widths_sub(raw, w, bar_h, left):
    """raw 灰度帧 → (每帧"面积法"宽度, bg, hi, thr)。P114。

    P113 那把尺子把条右端"数到第一个断点"为止，宽度只能是整数：一帧该走 1.93px 时，
    相邻帧的宽度是 1/2/3 来回跳，判冻只能把窗口拉到 3 帧兜住这些假抖动，
    于是"连停两帧"抓不到（页面上那句"判冻口径偏弱"就是这么来的）。
    这里改成面积法：条的右端在编码里被糊开 1–2 列，把这些过渡列的亮度按
    (prof-bg)/(hi-bg) 折算成覆盖率再求和，宽度就是浮点，1.26–2.56 的位移逐帧可读。

    `left` 用定位给的左端列（整片常量）。`hi` 取条内固定一段（left+10 起 30 列）的中位，
    不用全片高分位：条内亮度有起伏，高分位会偏高，导致条内每列只算 0.94 覆盖率、
    整条宽度系统性缩水 27px（实测 894 → 866）。
    """
    fsz = w * bar_h
    n = (len(raw) // fsz) if fsz else 0
    if n <= 0:
        return [], 0.0, 0.0, 0.0
    try:
        import numpy as np
    except Exception:
        return [], 0.0, 0.0, 0.0
    a = np.frombuffer(raw[:n * fsz], dtype=np.uint8).reshape(n, bar_h, w)
    prof = a.max(axis=1).astype(np.float64)
    try:
        left = int(max(0, min(int(left), w - 2)))
    except (TypeError, ValueError):
        left = 0
    band = prof[:, left:]
    bg = float(np.median(band))
    a0, a1 = left + 10, left + 40
    if a1 > w:
        a0, a1 = left + 4, min(w, left + 24)
    if a1 <= a0:
        a0, a1 = left, min(w, left + 8)
    hi = float(np.median(prof[:, a0:a1])) if a1 > a0 else float(np.percentile(prof, 99.0))
    if hi - bg < 1e-6:
        return [], bg, hi, 0.0
    cov = np.clip((band - bg) / (hi - bg), 0.0, 1.0)
    widths = [float(v) for v in cov.sum(axis=1)]
    thr = bg + 0.5 * (hi - bg)
    return widths, bg, hi, float(thr)


def find_bar(mp4, w, h, total, zone=None, frames=None, timeout=300):
    """在底部一条带里找"真在推进的那根横条"（P113）。

    为什么要单独定位：口播支路的条贴着最底 4 行、顶到左边，`probe_hud_motion` 一直按这个
    前提量；代码生成支路的条离底约 50px、从左边距起，同一把尺子量出来的结论是
    "底部没有进度条"——片子明明在动。定位只抽几帧，先看出"有一条几十像素高的带、
    宽度在涨"，再拿它的真实高度与偏移去量全片。

    `zone` 是扫多高（占画面高度的比例，默认两成）；`h` 必须有，否则不知道该扫哪儿。
    返回 `{ok, off, bh, left, contrast, w_first, w_last, ...}`；找不到就 `{ok: False, why}`。
    """
    try:
        w, h, total = int(w or 0), int(h or 0), float(total or 0)
    except (TypeError, ValueError):
        return {"ok": False, "why": "缺帧宽/帧高/时长，没法定位条"}
    if w <= 0 or h <= 0 or total <= 0:
        return {"ok": False, "why": "缺帧宽/帧高/时长，没法定位条"}
    zone = float(zone or HUD_ZONE_RATIO)
    zone_h = max(24, min(int(h * zone), h))
    ns = int(frames or HUD_FIND_FRAMES)
    fps = max(0.05, ns / total)
    vf = "fps=%g,crop=iw:%d:0:ih-%d,format=gray" % (fps, zone_h, zone_h)
    try:
        r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error",
                            "-i", str(mp4), "-vf", vf, "-f", "rawvideo", "-"],
                           capture_output=True, timeout=timeout)
    except Exception as e:
        return {"ok": False, "why": "定位条时抽帧失败：%s" % e}
    if r.returncode != 0:
        err = (r.stderr or b"").decode("utf-8", "replace").strip().replace("\n", " ")
        return {"ok": False, "why": "定位条时 ffmpeg 退出码 %s：%s" % (r.returncode, err[-120:])}
    try:
        import numpy as np
    except Exception:
        return {"ok": False, "why": "没有 numpy，没法定位条"}
    fsz = w * zone_h
    n = len(r.stdout or b"") // fsz
    if n < 2:
        return {"ok": False, "why": "定位条只抽到 %d 帧，不够看推进" % n}
    a = np.frombuffer(r.stdout[:n * fsz], dtype=np.uint8).reshape(n, zone_h, w)
    best = None
    for bh in range(3, 16):
        for off in range(0, zone_h - bh + 1):
            band = a[:, off:off + bh, :].max(axis=1)      # (n, w)
            p0, pn = band[0], band[-1]
            allp = np.concatenate([p0, pn])
            bg = float(np.median(allp))
            hi = float(np.percentile(allp, 99.5))
            if hi - bg < 6:
                continue
            thr = bg + 0.5 * (hi - bg)

            def _span(prof):
                hit = np.nonzero(prof >= thr)[0]
                if hit.size < 20:
                    return (0, 0)
                left = int(hit[0])
                end = left
                i = left
                while i < w:
                    if prof[i] >= thr:
                        end = i
                    elif i - end >= 3:
                        break
                    i += 1
                return (left, end + 1)
            l0, r0 = _span(p0)
            ln, rn = _span(pn)
            if r0 - l0 < 40 or abs(ln - l0) > 6:
                continue
            grow = (rn - ln) - (r0 - l0)
            if grow < HUD_FIND_GROW:
                continue
            cand = {"ok": True, "off": int(zone_h - off - bh), "bh": int(bh),
                    "left": int(l0), "bg": round(bg, 1), "hi": round(hi, 1),
                    "contrast": round(hi - bg, 1), "w_first": int(r0 - l0),
                    "w_last": int(rn - ln), "grow_px": int(grow),
                    "zone_h": int(zone_h), "frames": int(n)}
            if best is None or (cand["contrast"], cand["grow_px"]) > (best["contrast"], best["grow_px"]):
                best = cand
    if not best:
        return {"ok": False, "why": "底部 %.0f%% 里没找到一条宽度在推进的横条" % (zone * 100),
                "zone_h": int(zone_h), "frames": int(n)}
    return best


def _quant_px(series, cap=64):
    """宽度序列的"量化台阶"：相邻不同宽度之间间隔的中位数（px）。

    只用来给"冻帧"换量纲。序列里不同取值少于 3 个（真冻住、或者根本就一条直线）
    时返回 1.0 —— 表示"没有可用的量化台阶"，阈值退化成理论半步长。
    """
    try:
        vals = sorted(set(int(x) for x in series))
        if len(vals) < 3:
            return 1.0
        gaps = sorted(b - a for a, b in zip(vals, vals[1:]) if b > a)
        if not gaps:
            return 1.0
        mid = gaps[len(gaps) // 2]
        return float(max(1, min(int(mid), int(cap))))
    except Exception:
        return 1.0


def _freeze_units(ser, step, quant, cap=64, window=None):
    """宽度序列 → (判冻窗口, 冻住的比较点数, 比较点总数)。纯函数，单测直接打。

    `step` 是每个采样点理论上该走的像素，`quant` 是条宽实际只能按几 px 一档地跳。
    量化台阶决定了"连续几个采样点宽度不变"是正常的：每 `ceil(quant/step)` 个点换一档
    都在预期之内，所以窗口默认取 `ceil(quant/step)+1`（至少 2）。窗口两端净位移不足
    `step*window/2` 才算冻——抖动（来回一个档位、没有净前进）和长停都会被算进冻帧，
    而单纯由量化造成的 `|Δ|=0` 不会。

    P75：`window` 显式给定时按给定值（上限 cap），用于把"灵敏度"和"误杀率"分开验：
    窗口越小越灵敏（也越容易把量化台阶当冻结），越大越宽松。
    """
    try:
        step, quant = float(step or 0), float(quant or 1)
    except (TypeError, ValueError):
        return 2, 0, 0
    if step <= 0 or len(ser) < 3:
        return 2, 0, 0
    if window:
        try:
            window = int(max(2, min(int(cap), int(window))))
        except (TypeError, ValueError):
            window = None
    if not window:
        window = int(max(2, min(cap, int(math.ceil(quant / step)) + 1)))
    need = 0.5 * step * window            # 半个窗口的位移就算"动了"
    n = len(ser) - window
    if n <= 0:
        return window, 0, 0
    frozen = sum(1 for i in range(n) if abs(ser[i + window] - ser[i]) < need)
    return window, frozen, n


def probe_hud_motion(mp4, total=None, w=None, bar_h=HUD_BAR_H, fps=HUD_FPS_MAX,
                     freeze_window=None, frozen_max=None, h=None, bar_zone=None):
    """量底部进度条逐帧宽度，判断它是不是真在动。

    返回的键（全部是数，判定交给 `judge_hud`，方便单测）：
      samples/width_px/bg/hi/contrast      采样帧数、帧宽、底色、条色、极差
      width_first/width_max/width_last     条宽（首帧/最大/末帧）
      fps/stride/step_px                   实际采样帧率、抽稀步长、每个采样点的理论步长
      max_jump_px/max_jump_steps           相邻采样点最大跳变（px / 折合几个 30fps 帧步长）
      frozen/frozen_pct/series             冻帧数、占比、参与比较的点数
      quant_px/frozen_thr_px               宽度量化台阶、判"冻"的实际阈值（px）
      back_steps                           明显倒退的次数（复用/拼接把时间轴拉回去）
      verdict                              ok / no_bar / jump / frozen

    P113：`bar_zone` 给了就**先定位再量**——条可能不贴底、也不从第 0 列起。
    定位结果写在 `bar_found` 里（离底多少、条高、左端、对比度），`probe_widths` 说明这次
    用的是"从第 0 列数"还是"量一段"。不传 `bar_zone` 就完全走老路，老片子的结论不会变。
    """
    try:
        total, w = float(total or 0), int(w or 0)
    except (TypeError, ValueError):
        total, w = 0.0, 0
    if total <= 0 or w <= 0:
        return {"error": "缺成片时长或帧宽，没法量条宽"}
    # 长片降采样：帧数封顶，单次 rawvideo 不把内存吃掉
    fps = max(5.0, min(float(fps), HUD_FRAMES_MAX / total))
    found, top, span_mode = None, 0, False
    if bar_zone and h:
        found = find_bar(mp4, w, h, total, zone=bar_zone)
        if found.get("ok"):
            top = int(found.get("off") or 0)
            bar_h = max(3, int(found.get("bh") or bar_h))
            span_mode = True
    raw, err, bar_h = _hud_raw(mp4, w, bar_h, fps, top=top)
    if err:
        return {"error": err}
    left = 0
    metric = "from_zero"
    sub_note = ""
    if span_mode:
        widths, bg, hi, thr, left = _hud_span_widths(raw, w, bar_h)
        # P113 自查：定位给的偏移可能差几行。条被 H.264 糊开以后，上下沿都能"像条"，
        # 差 6 行就整条裁到条外面——全片对比度掉到 2，然后判"底部没有进度条"，
        # 而片子明明在动（这是真机踩到的：同一个文件 find_bar 给 203，条其实在 197）。
        # 对比不够就在 ±8 行内挪，挑对比最高的那一处；够就不再花第二次解码。
        if (hi - bg) < HUD_MIN_CONTRAST:
            _bh0 = max(3, int(found.get("bh") or bar_h)) if found else bar_h
            _off0 = int(found.get("off") or 0) if found else top
            best = (hi - bg, top, raw, bar_h, widths, bg, hi, thr, left)
            for _d in (1, -1, 2, -2, 3, -3, 4, -4, 6, -6, 8, -8):
                _o = max(0, _off0 + _d)
                _r2, _e2, _b2 = _hud_raw(mp4, w, _bh0, fps, top=_o)
                if _e2 or not _r2:
                    continue
                _w2, _g2, _h2, _t2, _l2 = _hud_span_widths(_r2, w, _b2)
                if not _w2:
                    continue
                if (_h2 - _g2) > best[0]:
                    best = (_h2 - _g2, _o, _r2, _b2, _w2, _g2, _h2, _t2, _l2)
                if (_h2 - _g2) >= HUD_MIN_CONTRAST:
                    break
            _, top, raw, bar_h, widths, bg, hi, thr, left = best
        metric = "span_int"
        # P114：条的位置(left/顶行)已经定住了，再拿同一份 raw 换面积法重算一遍宽度。
        # 不重新解码（这一步没有额外 ffmpeg 调用），只在"这把尺子在这条片子上站得住"时换：
        # 浮点序列里出现成片的负增量，说明边缘被搅得比覆盖率模型还乱，那就退回整数尺子。
        try:
            _ws, _bs, _hs, _ts = _hud_span_widths_sub(raw, w, bar_h, left)
        except Exception:
            _ws = []
        if len(_ws) == len(widths) and len(_ws) > 3:
            _neg = sum(1 for _a, _b in zip(_ws, _ws[1:]) if _b - _a < -0.05)
            _npair = len(_ws) - 1
            if _neg <= HUD_SUB_NEG_MAX * _npair:
                widths, bg, hi, thr, metric = _ws, _bs, _hs, _ts, "span_sub"
            else:
                sub_note = ("面积法在这条片子上有 %d/%d 处负增量，宽度退回整数尺子"
                            % (_neg, _npair))
    else:
        widths, bg, hi, thr = _hud_widths(raw, w, bar_h)
    if len(widths) < HUD_MIN_FRAMES:
        return {"error": "只抽到 %d 帧，不够判定（成片太短或抽帧失败）" % len(widths)}
    contrast = hi - bg
    m = {"fps": round(fps, 2), "samples": len(widths), "width_px": w,
         "bg": round(bg, 1), "hi": round(hi, 1), "contrast": round(contrast, 1),
         "thr": round(thr, 1),
         "width_first": round(float(widths[0]), 1),
         "width_max": round(float(max(widths)), 1),
         "width_last": round(float(widths[-1]), 1)}
    # P113：这次量的是哪种尺子，写清楚——"量一段"和"从 0 数"结论一样时也照实记，
    # 否则以后看账的人分不清"这条片子是贴底的"还是"这条是靠定位才量到的"。
    m["probe_widths"] = metric
    if sub_note:
        m["sub_note"] = sub_note
    if span_mode:
        m["bar_left"] = int(left)
        m["bar_h"] = int(bar_h)
        m["bar_off"] = int(top)
        m["bar_found"] = found or {}
        m["bar_full_px"] = max(1, w - 2 * int(left))   # 条画满时应有的宽度（左右对称边距）
    else:
        m["bar_full_px"] = w
    if contrast < HUD_MIN_CONTRAST or m["width_max"] < (m.get("bar_full_px") or w) * HUD_MIN_WIDTH_RATIO:
        m["verdict"] = "no_bar"
        return m
    # P113：理论步长按"条画满时的总宽"算，不是按帧宽。有左边距的片子里，
    # 条全长只有 帧宽 − 2×边距（实测 1080 宽、边距 92 → 条只有 896px），
    # 拿帧宽当分母，一条从头走到尾的条会被算成"只走了 83%"。
    _full = m.get("bar_full_px") or w
    step30 = _full / (total * 30.0)                   # 30fps 下一帧该走多少像素
    stride = max(1, int(math.ceil(0.75 / max(step30, 1e-6))))   # 步子太小就隔几帧取一次
    ser = widths[::stride]
    step = step30 * stride
    d = [b - a for a, b in zip(ser, ser[1:])]
    # P74：判"冻"不能按"每帧动没动"数，得按"一段时间有没有净移动"数。
    # 片子被平台缩放/二次编码后条边缘被糊开 2–3px，量出来的宽度只在几个档位之间跳：
    # 每帧该走 3px、实际按 5–6px 一档地走，于是大量采样点 |Δ|=0 被判成冻
    # （实测 720 宽 CRF32：冻帧 38–43%，而片子一秒都没冻）。所以先把"档位"量出来，
    # 允许它每 ceil(quant/step) 个采样点才换一档，然后只看窗口两端的净位移够不够。
    # 抖动（来回 100↔101）和长停都算得进去，真冻住的片子台阶本来就小、窗口退到 2 个点。
    quant = HUD_SUB_QUANT if metric == "span_sub" else _quant_px(ser)
    window, frozen, cmp_n = _freeze_units(ser, step, quant, window=freeze_window)
    frozen_pct = round(100.0 * frozen / cmp_n, 1) if cmp_n else 0.0
    m.update({"stride": stride, "step_px": round(step, 2), "series": len(ser),
              "quant_px": round(quant, 2), "freeze_window": window,
              "frozen_thr_px": round(0.5 * step * window, 2),
              # P114：面积法给的是浮点，原始精度会一路漏到页面上（"2.8426966292134814px"）。
              # 两个小数已经是这把尺子的极限（台阶 1.93px），再多的位数是噪声不是精度。
              "max_jump_px": round(float(max((abs(x) for x in d), default=0)), 2),
              "frozen": frozen, "frozen_cmp": cmp_n,
              "frozen_pct": frozen_pct,
              "back_steps": sum(1 for x in d if x < -0.5 * step)})
    m["max_jump_steps"] = round(m["max_jump_px"] / step, 2) if step > 0 else 0.0
    # P87：跳变与冻帧只回答"有没有卡"，不回答"画得对不对"——
    # 一条只画到 60% 就停的条，只要不跳不冻，前两项全绿。
    # 这里补两个数：末帧填充率（该到 100%）、平均推进速率（实际斜率 / 理论斜率）。
    # 都不设新 verdict（避免把老片的既有判定翻掉），只进 warnings 与报告行。
    # P113：填充率的分母是"条画满时应有的宽度"。贴底的片子就是帧宽；
    # 有左边距的片子是帧宽减两侧边距——否则一条本来画满的条会被算成 93%。
    _full = m.get("bar_full_px") or w
    m["fill_pct"] = round(100.0 * widths[-1] / _full, 1) if _full else 0.0
    _span = widths[-1] - widths[0]
    _theo = step * (len(ser) - 1)
    m["rate_ratio"] = round(_span / _theo, 3) if _theo > 0 else 0.0
    try:
        _fmax_pct = (float(frozen_max) if frozen_max is not None else HUD_FROZEN_MAX) * 100
    except (TypeError, ValueError):
        _fmax_pct = HUD_FROZEN_MAX * 100
    m["frozen_max_pct"] = round(_fmax_pct, 1)
    # P76：把这次判冻用的三个数显式摆出来。窗口是**算出来的**，不是常量：
    # 台阶越小窗口越短（最短退到 2 帧），那时候"冻帧比例"的代表性就下降了。
    # 什么都不打印的话，看报告的人只能猜"这次到底是按什么口径判的"。
    m["params_line"] = ("台阶 %.2fpx · 窗口 %d 帧 · 上限 %.0f%%"
                        % (step, window, _fmax_pct))
    if m["max_jump_steps"] > HUD_JUMP_STEPS:
        m["verdict"] = "jump"
    elif m["frozen_pct"] > _fmax_pct:
        m["verdict"] = "frozen"
    else:
        m["verdict"] = "ok"
    return m


def judge_hud(m, frozen_max=None):
    """probe_hud_motion 的数 → (problems, warnings)。纯函数，单测直接打。

    `frozen_max` 显式给定时用它做上限（CLI `--hud-freeze-max`）；否则用 probe 量出来
    的那个（`frozen_max_pct`，默认等于 HUD_FROZEN_MAX）。两边必须同一个数，否则会
    出现"报告里写着上限 10% 却按 25% 判"的自相矛盾。
    """
    if not m:
        return [], []
    if m.get("error"):
        return [], ["底部进度条检测没跑成：%s" % m["error"]]
    v = m.get("verdict")
    if v == "no_bar":
        return ["成片底部没有进度条（底部 %dpx 亮度极差 %.0f / 下限 %d，条宽最大 %dpx / 帧宽 %dpx）"
                % (HUD_BAR_H, m.get("contrast") or 0, HUD_MIN_CONTRAST,
                   m.get("width_max") or 0, m.get("width_px") or 0)], []
    probs, warns = [], []
    # frozen_max 一律按"比例"传（0.10 = 10%）；m 里的 frozen_max_pct 是百分数
    try:
        if frozen_max is not None:
            _fmax = float(frozen_max)
        else:
            _fmax = float(m.get("frozen_max_pct") or HUD_FROZEN_MAX * 100) / 100.0
    except (TypeError, ValueError):
        _fmax = HUD_FROZEN_MAX
    # 跳变和冻帧是两个独立的毛病（P52 的片两样都占）：各判各的，不因为先命中一个就漏报另一个
    if (m.get("max_jump_steps") or 0) > HUD_JUMP_STEPS:
        probs.append("进度条跳变 %.0fpx = %.1f 帧步长（上限 %.0f 帧步长，理论每帧 %.2fpx；"
                     "按 %g fps 采 %d 帧，每 %d 帧取 1）"
                     % (m["max_jump_px"], m["max_jump_steps"], HUD_JUMP_STEPS, m["step_px"],
                        m["fps"], m["samples"], m["stride"]))
    if (m.get("frozen_pct") or 0) > _fmax * 100:
        probs.append("进度条冻帧 %.0f%%（%d/%d 个比较点，上限 %.0f%%；%d 个采样点为一窗，"
                     "窗口两端位移不足 %.1fpx 就算冻；理论每帧 %.2fpx、量化台阶 %.2gpx）"
                     % (m["frozen_pct"], m["frozen"],
                        max(1, m.get("frozen_cmp") or (m["series"] - 1)),
                        _fmax * 100, m.get("freeze_window") or 2,
                        m.get("frozen_thr_px") or 0,
                        m["step_px"], m.get("quant_px") or 1))
    if m.get("back_steps"):
        warns.append("进度条有 %d 处倒退（复用或拼接把时间轴拉回去了）" % m["back_steps"])
    # P87：条"画得对不对"。跳变/冻帧管的是卡顿，这里管的是长度：
    # 末帧没铺满 → 片子放完条还差一截，观众会以为进度信息错了；
    # 斜率明显小于 1 → 条走得比时间慢（半程就卡住、后半段几乎不动也能凑出"不冻"）。
    # 两条都只 warn：老片一旦被这条翻成未通过，历史产物全部要重判。
    _fill = m.get("fill_pct")
    if _fill is not None and _fill < HUD_FILL_MIN * 100:
        warns.append("进度条末帧只到 %.1f%% 帧宽（下限 %.0f%%）：片子放完了条还没铺满"
                     % (_fill, HUD_FILL_MIN * 100))
    _rate = m.get("rate_ratio")
    if _rate is not None and 0 < _rate < HUD_RATE_MIN:
        warns.append("进度条推进速率只有理论值的 %.0f%%（下限 %.0f%%）：条走得比时间慢"
                     % (_rate * 100, HUD_RATE_MIN * 100))
    # 抽稀提示放在口径提示之前：抽稀本身会改变"能看到的最小位移"，它是更根本的一条，
    # 先说"我抽稀了"，再说"抽稀之后这把尺子够不够准"。
    _stride = int(m.get("stride") or 1)
    if m.get("verdict") == "ok" and _stride > 1:
        warns.append("进度条按每 %d 帧抽一次判定（单片步子只有 %.2fpx，抽稀后才能分辨）"
                     % (_stride, m["step_px"] / _stride))
    # P76：台阶太小时的自我提示。这不是片子的问题，是"尺子"的问题：台阶 2px 时
    # 窗口只能退到最小 2 帧，冻帧比例的可分辨度跟着掉，硬判会误伤正常片。
    # 注意 step_px 已经是**每个采样点**的理论步长（probe 里 step = step30 * stride），
    # 所以这里不再乘/除 stride —— 否则抽稀片会被按"每帧 0.2px"误报口径偏弱。
    # P114：这条以前只看"台阶 < 3px"就报，但台阶是几何决定的（条全长 ÷ 总帧数），
    # 加粗条、提码率都改不动它 —— 报的其实是"我没法再细"，不是"片子有问题"。
    # 真正决定这把尺子够不够的是两件事：量化台阶相对台阶多大、窗口被拉到多长。
    # 换成面积法量宽以后 quant 0.2 / 台阶 1.93 = 10%、窗口 2，就不该再挂这条。
    _step_px = float(m.get("step_px") or 0)
    _q_px = float(m.get("quant_px") or 1)
    _win = int(m.get("freeze_window") or 2)
    if 0 < _step_px < 3.0 and _win > 2 and _q_px >= 0.4 * _step_px:
        warns.append("判冻口径偏弱：量化台阶 %.2gpx 已占台阶 %.2fpx 的 %.0f%%，"
                     "窗口只能拉到 %d 帧 —— 换面积法（亚像素量宽）或加粗进度条后再判更可信"
                     % (_q_px, _step_px, 100.0 * _q_px / _step_px, _win))
    return probs, warns


# ── 2. 音画偏差 ───────────────────────────────────────────────────────────
def probe_media(mp4):
    """ffprobe 取容器时长与视频尺寸（一条命令拿全）。"""
    out, _ = _run(["ffprobe", "-v", "error", "-show_entries",
                   "format=duration:stream=width,height,codec_type",
                   "-of", "json", str(mp4)], timeout=60)
    info = {"sec": 0.0, "w": 0, "h": 0, "has_audio": False}
    try:
        d = json.loads(out or "{}")
        info["sec"] = round(float((d.get("format") or {}).get("duration") or 0), 3)
        for st in d.get("streams") or []:
            if st.get("codec_type") == "video" and not info["w"]:
                info["w"] = int(st.get("width") or 0)
                info["h"] = int(st.get("height") or 0)
            if st.get("codec_type") == "audio":
                info["has_audio"] = True
    except Exception:
        pass
    return info


def check_av(voice, plan, media):
    """三条线对账：音轨总长 voice.total_sec、成片时长 media.sec、分镜末镜 out。"""
    v_sec = float(voice.get("total_sec") or 0)
    m_sec = float(media.get("sec") or 0)
    shots = plan.get("shots") or []
    last_out = float(shots[-1].get("out") or 0) if shots else 0.0
    drift = round(m_sec - v_sec, 3) if (v_sec and m_sec) else None
    tail_gap = round(m_sec - last_out, 3) if (m_sec and last_out) else None
    problems, warnings = [], []
    if drift is None:
        problems.append("音画对账缺数据：音轨 %s / 成片 %s" % (v_sec or "?", m_sec or "?"))
    elif abs(drift) > AV_DRIFT_MAX:
        problems.append("音画偏差 %.3fs 超过容差 %.2fs（成片 %.3fs / 音轨 %.3fs）"
                        % (drift, AV_DRIFT_MAX, m_sec, v_sec))
    if tail_gap is not None and tail_gap < -0.05:
        problems.append("末镜结束(%.3fs)晚于成片时长(%.3fs)，最后一句被裁" % (last_out, m_sec))
    concat = float(voice.get("concat_drift") or 0)
    if abs(concat) > 0.05:
        warnings.append("音轨拼接漂移 %.3fs" % concat)
    return {
        "mp4_sec": m_sec, "voice_sec": v_sec, "drift_sec": drift,
        "last_shot_out": last_out, "tail_gap_sec": tail_gap,
        "tolerance": AV_DRIFT_MAX, "concat_drift": concat,
    }, problems, warnings


# ── 3. 静音占比 ───────────────────────────────────────────────────────────
def probe_silence(mp4, db=SILENCE_DB, min_len=SILENCE_MIN_LEN):
    """silencedetect 数静音：总占比 + 最长单段（后者才抓得住"某句合成失败卡住"）。

    返回 {ratio, seconds, total, max_run, segments}。
    """
    _, err = _run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(mp4),
                   "-af", "silencedetect=noise=%ddB:d=%g" % (db, min_len),
                   "-f", "null", "-"])
    total_sil, runs, segments = 0.0, [], 0
    for line in (err or "").splitlines():
        m = re.search(r"silence_duration:\s*([0-9.]+)", line)
        if m:
            d = float(m.group(1))
            total_sil += d
            runs.append(d)
            segments += 1
    media = probe_media(mp4)
    total = float(media.get("sec") or 0)
    ratio = round(total_sil / total, 4) if total else None
    return {"seconds": round(total_sil, 3), "total": total, "ratio": ratio,
            "max_run": round(max(runs), 3) if runs else 0.0, "segments": segments,
            "threshold": SILENCE_MAX, "run_threshold": SILENCE_RUN_MAX,
            "db": db, "min_len": min_len}


# ── 4. 响度（复核 T5 的两遍 loudnorm 是否真落地）──────────────────────────
def probe_loudness(mp4, target=-14.0, tp=-1.5, lo=None, hi=None):
    """读 input_i / input_tp（loudnorm 的实测口径）。失败返回 {}。

    `target` 是"该拉到多少"，`lo`/`hi` 是"多少算合格"。两者默认绑在一起（target ±2），
    但**该分开的时候必须分开**（P114）：代码视频支路合成时按 target 拉 loudnorm，
    合格线却应该固定在平台安全区（−16…−12）——否则把 target 从 −14 挪到 −15，
    合格线就跟着挪到 −17…−13，"把片子的合格标准一起搬走"是最不该有的联动。
    """
    _, err = _run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(mp4),
                   "-af", "loudnorm=I=%s:TP=%s:print_format=json" % (target, tp),
                   "-f", "null", "-"])
    blocks = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", err or "", re.S)
    if not blocks:
        return {}
    try:
        d = json.loads(blocks[-1])
        # 没有音轨（静音成片）时 loudnorm 报 -inf：round(-inf) = -inf，
        # json.dumps 会写成 `-Infinity` —— Python 能读，浏览器 JSON.parse 直接报
        # "No number after minus sign" 整条详情白屏（P28 实测）。这里统一落 None。
        def _num(key):
            try:
                v = float(d.get(key))
            except Exception:
                return None
            return round(v, 2) if math.isfinite(v) else None

        # P112：只报数不判，等于把"这条片子偏轻"留给耳朵去发现。给一个区间与结论：
        # 目标 ±2 LU（−14 → −16…−12）。落区间外不拦成片（成片已经出了），但要在
        # 质检里明说偏哪边——"偏轻"多半是配乐垫得太低，"偏响"多半是人声被压过头。
        lufs = _num("input_i")
        try:
            lo = round(float(lo if lo is not None else target - 2.0), 1)
            hi = round(float(hi if hi is not None else target + 2.0), 1)
        except (TypeError, ValueError):
            lo, hi = round(target - 2.0, 1), round(target + 2.0, 1)
        if hi <= lo:                       # 传反了就当没传，别造出一个空的合格区
            lo, hi = round(target - 2.0, 1), round(target + 2.0, 1)
        out = {"lufs": lufs, "tp": _num("input_tp"),
               "lra": _num("input_lra"), "target": target,
               "range": [lo, hi], "verdict": None, "hint": ""}
        if lufs is not None:
            if lufs < lo:
                out["verdict"] = "quiet"
                out["hint"] = "偏轻：整条比合格下限（%.0f）低 %.1f LU，人声容易被手机外放吃掉" % (lo, lo - lufs)
            elif lufs > hi:
                out["verdict"] = "loud"
                out["hint"] = "偏响：整条比合格上限（%.0f）高 %.1f LU，人声可能被压过头" % (hi, lufs - hi)
            else:
                out["verdict"] = "ok"
        return out
    except Exception:
        return {}


# ── 5. 语速 / 镜长 / 字幕行数（辅助指标）────────────────────────────────
def check_pace(voice):
    sents = voice.get("sentences") or []
    chars = sum(int(s.get("chars") or len(s.get("text") or "")) for s in sents)
    speech = sum(float(s.get("dur") or 0) for s in sents)
    gaps = sum(float(s.get("gap_before") or 0) for s in sents)
    return {
        "chars": chars,
        "speech_sec": round(speech, 3),
        "gap_sec": round(gaps, 3),
        "cps": round(chars / speech, 2) if speech else None,
        "sentences": len(sents),
        "rate": voice.get("rate"),
        "engine": voice.get("engine"),
    }


def check_shots(plan):
    """镜长体检：区间外用 warn。

    收尾板例外（2026-12-20 加）：末镜时长由稿子最后一句决定，板型又常和前一镜不同
    （plan_shots 只在同 prop 内合并），所以它天然容易短于 min_shot。
    只要不短过 TAIL_SHORT_MIN 就算正常，否则每跑一条带基线的 4 句稿都会挂一条假警告。
    """
    shots = plan.get("shots") or []
    durs = [round(float(s.get("dur") or 0), 3) for s in shots]
    violations, notes = [], []
    for i, s in enumerate(shots):
        d = float(s.get("dur") or 0)
        is_last = (i == len(shots) - 1)
        if d < SHOT_MIN:
            if is_last and d >= TAIL_SHORT_MIN:
                notes.append("%s %.2fs 是收尾板（短于 %.0fs 但可接受）" % (s.get("id"), d, SHOT_MIN))
            else:
                violations.append("%s %.2fs 太短" % (s.get("id"), d))
        elif d > SHOT_MAX:
            violations.append("%s %.2fs 太长" % (s.get("id"), d))
    covers = []
    for s in shots:
        f, t = int(s.get("from_sentence") or 0), int(s.get("to_sentence") or 0)
        covers.append("%d-%d" % (f, t))
    return {
        "count": len(shots),
        "min": min(durs) if durs else None,
        "max": max(durs) if durs else None,
        "avg": round(sum(durs) / len(durs), 3) if durs else None,
        "range_ok": [SHOT_MIN, SHOT_MAX],
        "tail_short_min": TAIL_SHORT_MIN,
        "violations": violations,
        "notes": notes,
        "sentence_map": covers,
        "boards": [s.get("board") for s in shots],
    }


def check_subs(ass_path, cues_count):
    """只做"格式层面"的体检：样式表是 V4+ 23 字段、单句折行不超过 SUBS_MAX_LINES。"""
    p = Path(ass_path)
    if not p.is_file():
        return {"exists": False}
    txt = p.read_text(encoding="utf-8", errors="replace")
    styles = [l for l in txt.splitlines() if l.startswith("Style:")]
    fmt_styles = [l for l in txt.splitlines() if l.startswith("Format:") and "Fontsize" in l]
    fontsize = None
    if styles:
        parts = styles[0].split(",")
        if len(parts) >= 23:            # V4+ 标准字段数
            try:
                fontsize = float(parts[2])
            except Exception:
                fontsize = None
    wrap = 0
    for line in txt.splitlines():
        if line.startswith("Dialogue:"):
            body = line.split(",", 9)[-1]
            body = re.sub(r"\{[^}]*\}", "", body)
            wrap = max(wrap, body.count("\\N") + 1)
    return {
        "exists": True, "cues": cues_count,
        "v4plus": len(fmt_styles) > 0 and (not styles or len(styles[0].split(",")) >= 23),
        "fontsize": fontsize, "max_lines": wrap,
    }


# ── ⑦ 插画背景（P85）──────────────────────────────────────────────────────
def _frame_path(out, doc, entry):
    """这一镜的静帧在哪。两条通道的 frames.json 长得不一样，这里按"先显式后推算"取。

    Pillow 通道每条带 `file` 绝对路径；html 通道只有 `in` + 全局 `dir`/`fps`/`ext`，
    得自己算出下标（round(in*fps)）。算不出来就返回 None，上层记一句"跳过"，
    绝不假装量过。
    """
    f = entry.get("file")
    if f:
        p = Path(str(f))
        if p.is_file():
            return p
    d = doc.get("dir") or ""
    fps = doc.get("fps") or 0
    if d and fps:
        ext = doc.get("ext") or "png"
        # 取这一镜的**中段**那一帧，不是 in 那一帧：镜头刚开始时大字还在淡入
        # （drawAt 的前 0.22s 是 alpha 渐变），第 0 帧根本量不到字，
        # 会被当成"这一镜没有字"而跳过 —— 真机上第一次就是这么跳掉整条片子的。
        t = float(entry.get("in") or 0) + max(0.0, float(entry.get("dur") or 0)) * 0.5
        name = "%05d.%s" % (int(round(t * float(fps))), ext)
        for base in (Path(str(d)), out / str(d), out / "frames" / "html", out / "frames"):
            try:
                if (base / name).is_file():
                    return base / name
            except Exception:
                continue
    sid = str(entry.get("id") or "")
    for c in (out / "frames" / ("%s.png" % sid), out / "frames" / ("%s.jpg" % sid)):
        if c.is_file():
            return c
    return None


def check_art(out):
    """插画背景体检：① 文字对比度 ② 相邻镜相似度。都只报不拦。

    为什么单列成一项而不是塞进覆盖率：覆盖率问"字有没有烧进画面"，
    这一项问"字压在图上看不看得清"——两件事，混在一起就会出现
    "覆盖率 100%、但每镜的字都糊在亮背景上"这种全绿交付。
    """
    out = Path(out)
    doc = {}
    # frames.json 有两个可能的位置：T6 拿到的是 run 根目录（frames.json 在 frames/ 下），
    # 而单测/复查时经常直接把 frames 目录递进来（frames.json 就在这一层）。
    # 两种都要认——只认一种的话，"在 run 根上调一下"会静默返回 None，
    # 看起来像"这条片子没插画"，其实是路径没对上。
    for cand in (out / "frames" / "frames.json", out / "frames.json"):
        if cand.is_file():
            try:
                doc = _read_json(cand)
            except Exception:
                doc = {}
            if isinstance(doc, dict) and doc.get("frames"):
                break
    if not isinstance(doc, dict) or not doc.get("frames"):
        return None
    base = out / "frames" if (out / "frames" / "frames.json").is_file() else out
    shots = [e for e in (doc.get("frames") or []) if isinstance(e, dict)]
    arts, ratios, skipped = {}, [], 0
    try:
        import talk_art
    except Exception:
        return None
    # 插画源（真实图片）优先从 <run>/art 找：对比度要量"合成后的帧"，
    # 相似度却必须量"源图"——合成帧里还有大字和 chrome，会把相似度冲淡。
    art_root = (base.parent if base.name == "frames" else out) / "art"
    for e in shots:
        sid = str(e.get("id") or "")
        p = art_root / ("%s.png" % sid)
        if p.is_file():
            arts[sid] = p
    for e in shots:
        if not e.get("art"):
            continue
        fp = _frame_path(base, doc, e)
        if fp is None:
            skipped += 1
            continue
        try:
            from PIL import Image
            r = talk_art.text_contrast_multi(Image.open(str(fp)), bands=ART_BANDS)
        except Exception:
            r = None
        if not r:
            skipped += 1
            continue
        ratios.append({"id": e.get("id"), "ratio": r.get("ratio"),
                       "worst_band": r.get("worst_band"),
                       "fg_px": r.get("fg_px"), "bg_px": r.get("bg_px")})
    dupes = talk_art.adjacent_dupes(shots, arts, min_dist=ART_DUP_DIST)
    near = talk_art.near_dupes(shots, arts, gap=ART_NEAR_GAP, min_dist=ART_NEAR_DIST)
    # P87：降级镜（压到最暗仍不够 → 纯色底）。渲染侧已经把 art 记成 false，
    # 这里靠 art_fallback 把它们单独点出来——否则报告上"2 镜配图、1 镜带图"
    # 会让人以为是配图丢了一张。
    _fb_ids = [str(e.get("id")) for e in shots if e.get("art_fallback")]
    return {
        "n_art": sum(1 for e in shots if e.get("art")),
        "n_measured": len(ratios),
        "skipped": skipped,
        "min_ratio": min([x["ratio"] for x in ratios], default=None),
        "ratios": ratios,
        "min_ratio_need": ART_MIN_RATIO,
        # P87：降级统计（fallback_n 为 0 也要给，0 与"没查"在报告里不是一回事）
        "fallback_n": len(_fb_ids),
        "fallback_ids": _fb_ids,
        "dupes": dupes,
        "dup_dist_need": ART_DUP_DIST,
        # P86：隔镜复用（相邻已由 dupes 管）
        "near": near,
        "near_dist_need": ART_NEAR_DIST,
        "near_gap": ART_NEAR_GAP,
        "bands": [list(b) for b in ART_BANDS],
        # P86：每镜的压暗可能不同（自适应），除了顶层中位数，也给整份清单
        "scrim": ((doc.get("art") or {}).get("scrim")),
        "scrims": ((doc.get("art") or {}).get("scrims")),
        "wait_ms": ((doc.get("art") or {}).get("wait_ms")),
    }


# ── 汇总 ──────────────────────────────────────────────────────────────────
def run_checks(out_dir, pixel=True, quiet=False, hud=True, freeze_window=None,
               frozen_max=None):
    out = Path(out_dir)
    voice = _read_json(out / "voice.json")
    plan = _read_json(out / "shot_plan.json")
    mp4 = out / "final" / "E01.mp4"
    ass = out / "final" / "E01.ass"

    problems, warnings, metrics = [], [], {}

    # 结构校验走 talk_core（句/镜覆盖、时间轴单调、镜长边界…），与质检共用一份真源
    try:
        import talk_core
        problems += list(talk_core.validate_plan(plan, voice) or [])
    except Exception as e:
        warnings.append("plan 结构校验没跑成：%s" % e)

    if not mp4.is_file():
        problems.append("final/E01.mp4 缺失")
    if not (out / "voice.json").is_file():
        problems.append("voice.json 缺失（语音轨没跑）")
    if not (out / "shot_plan.json").is_file():
        problems.append("shot_plan.json 缺失（图形编排没跑）")

    # ① 覆盖率
    cues = [{"start": s.get("start"), "end": s.get("end")}
            for s in (voice.get("sentences") or [])]
    if mp4.is_file() and cues and pixel:
        cov = probe_sub_coverage(mp4, cues)
        cov["total"] = len(cues)
        cov["pct"] = round(100.0 * (len(cues) - len(cov["missing"])) / len(cues), 1)
        metrics["coverage"] = cov
        if cov.get("error"):
            warnings.append("字幕像素校验没跑成：%s" % cov["error"])
        elif cov["missing"]:
            problems.append("字幕未烧进画面：第 %s 句（%d/%d）"
                            % ("、".join(str(i) for i in cov["missing"]),
                               len(cov["missing"]), len(cues)))
    elif not pixel:
        metrics["coverage"] = {"skipped": True, "total": len(cues)}

    # ② 音画偏差 / ③ 静音 / ④ 响度（都要成片）
    media = probe_media(mp4) if mp4.is_file() else {}
    if media:
        av, p2, w2 = check_av(voice, plan, media)
        av.update({"w": media.get("w"), "h": media.get("h"), "has_audio": media.get("has_audio")})
        metrics["av"] = av
        problems += p2
        warnings += w2
        if not media.get("has_audio"):
            problems.append("成片没有音轨")
        ar = (plan.get("ar") or "").strip()
        if ar in ("16:9", "9:16") and media.get("w") and media.get("h"):
            want = (16, 9) if ar == "16:9" else (9, 16)
            if abs(media["w"] / float(media["h"]) - want[0] / float(want[1])) > 0.02:
                problems.append("画幅不符：plan=%s 成片=%dx%d" % (ar, media["w"], media["h"]))
        sil = probe_silence(mp4)
        metrics["silence"] = sil
        engine = (voice.get("engine") or "").strip()
        if sil.get("ratio") is not None:
            if sil["ratio"] >= SILENCE_FAIL:
                # stub 轨本来就是静音占位（没装 edge-tts 时的降级），不算缺陷
                if engine == "stub":
                    warnings.append("语音轨是 stub（静音占位），静音占比 %.0f%% 属预期" %
                                    (sil["ratio"] * 100))
                else:
                    problems.append("成片几乎没有人声：静音占比 %.0f%%（%s 轨）"
                                    % (sil["ratio"] * 100, engine or "?"))
            elif sil["ratio"] > SILENCE_MAX:
                warnings.append("静音占比 %.1f%% 偏高（%.2fs / %.2fs，%d 段）"
                                % (sil["ratio"] * 100, sil["seconds"], sil["total"], sil["segments"]))
        if sil.get("max_run", 0) > SILENCE_RUN_MAX and sil.get("ratio", 0) < SILENCE_FAIL:
            warnings.append("有一段静音长达 %.2fs（上限 %.1fs），疑似某句 TTS 失败"
                            % (sil["max_run"], SILENCE_RUN_MAX))
        loud = probe_loudness(mp4)
        if loud:
            metrics["loudness"] = loud
            lufs = loud.get("lufs")
            # 静音轨会量出 -inf：能解析但算不出偏差，别拿它去比目标值
            if lufs is not None and math.isfinite(float(lufs)) \
                    and abs(lufs - loud.get("target", -14)) > 1.0:
                warnings.append("响度 %.1f LUFS 偏离目标 %.1f 超过 1 dB"
                                % (lufs, loud.get("target", -14)))

    # ⑤ 底部进度条是不是真的在动（P55）——只对成片跑
    # P73：这一项不能再跟着 `--no-pixel` 一起关。它是"画面问题"的唯一硬指标，
    # 而 --no-pixel 的本意只是省掉逐帧字幕扫描；以前两者绑死，谁为了图快加了
    # --no-pixel，就等于把进度条检查静默摘掉了（结果还是 ok=true，误以为全绿）。
    # 现在拆开：字幕按 pixel 走，进度条按 hud 走，各有各的开关。
    if media and hud and media.get("w"):
        hud_m = probe_hud_motion(mp4, total=media.get("sec"), w=media.get("w"),
                                 freeze_window=freeze_window, frozen_max=frozen_max)
        metrics["hud"] = hud_m
        # P85：条高定论落地。公式 max(4, round(0.0035×H)) 意味着**竖屏 1920 高得到 7px**，
        # 4px 只会出现在 1080 高的横屏上（P73 已实测 4px 在二次编码后仍然认得出，
        # 只是冻帧占比 42.7% vs 38.1%）。把"这条片子本该多高"记进账里，
        # 以后谁再问"4px 是不是太细"，看报告就能答，不必重跑一遍实验。
        try:
            import hud_overlay
            hud_m["bar_h_expected"] = hud_overlay.bar_height(media.get("h"))
        except Exception:
            pass
        _hp, _hw = judge_hud(hud_m, frozen_max=frozen_max)
        problems += _hp
        warnings += _hw
    elif not hud:
        metrics["hud"] = {"skipped": True, "why": "--no-hud"}
    elif media is not None:
        metrics["hud"] = {"skipped": True, "why": "成片宽度未知（ffprobe 没取到 w）"}

    # ⑥ 语速 / 镜长 / 字幕格式
    if voice:
        metrics["pace"] = check_pace(voice)
        cps = metrics["pace"].get("cps")
        if cps and not (2.5 <= cps <= 7.0):
            warnings.append("语速 %.2f 字/秒 不在 2.5–7.0 的舒适区" % cps)
        silent_n = sum(1 for s in (voice.get("sentences") or []) if s.get("silent"))
        if silent_n:
            warnings.append("有 %d 句判为静音（TTS 可能失败）" % silent_n)
    if plan:
        sh = check_shots(plan)
        metrics["shots"] = sh
        for v in sh["violations"]:
            warnings.append("镜长异常：%s（区间 %.0f–%.0f s）" % (v, SHOT_MIN, SHOT_MAX))
    if ass.is_file() or cues:
        sb = check_subs(ass, len(cues))
        metrics["subs"] = sb
        if sb.get("exists"):
            if not sb.get("v4plus"):
                warnings.append("ASS 样式不是 V4+ 标准字段（字号会被 libass 压缩）")
            if sb.get("max_lines") and sb["max_lines"] > SUBS_MAX_LINES:
                warnings.append("字幕最多折了 %d 行（上限 %d）" % (sb["max_lines"], SUBS_MAX_LINES))

    # ⑦ 插画背景：文字对比度 + 相邻镜相似度（P85，只报不拦）
    # 不放进 problems 的理由写在 ART_MIN_RATIO 上面：这两条都会误判，
    # 但"字糊了/两镜一张图"是复查时第一眼要找的东西，所以必须进 report。
    _has_frames = (out / "frames" / "frames.json").is_file() or (out / "frames.json").is_file()
    artm = check_art(out) if _has_frames else None
    if artm:
        metrics["art"] = artm
        if artm["n_art"] == 0:
            metrics["art"]["note"] = "这条片子没有一镜带插画"
        for row in (artm.get("ratios") or []):
            if row.get("ratio") is not None and row["ratio"] < ART_MIN_RATIO:
                warnings.append("插画背景上的字对比度 %.2f:1 低于 %.1f：%s（只报不拦，"
                                "可调大压暗）" % (row["ratio"], ART_MIN_RATIO, row.get("id")))
        # P87：降级成纯色底的镜——这不是"没配图"，是"配了但不够读"，报告里必须分开说
        _fbn = int(artm.get("fallback_n") or 0)
        if _fbn:
            warnings.append("有 %d 镜插画压到最暗仍不过 %.1f:1，已退回纯色底（%s）"
                            % (_fbn, ART_MIN_RATIO, "、".join(artm.get("fallback_ids") or []) or "见明细"))
        for d in (artm.get("dupes") or []):
            warnings.append("相邻镜插画太像：%s / %s 距离 %d（<%d，建议换提示词）"
                            % (d.get("a"), d.get("b"), d.get("dist"), ART_DUP_DIST))
        for d in (artm.get("near") or []):
            warnings.append("隔 %d 镜的插画太像：%s / %s 距离 %d（<%d，观众仍会觉得重了）"
                            % (d.get("gap", 2) - 1, d.get("a"), d.get("b"),
                               d.get("dist"), ART_NEAR_DIST))

    report = {
        "ok": not problems,
        "problems": problems,
        "warnings": warnings,
        "metrics": metrics,
    }
    if not quiet:
        print(fmt_report(report))
    return report


def fmt_report(rep):
    m = rep.get("metrics") or {}
    lines = ["口播质检：" + ("✓ 通过" if rep["ok"] else "✗ 未通过")]
    cov = m.get("coverage") or {}
    if cov.get("pct") is not None:
        lines.append("  字幕覆盖   %.1f%%（%d/%d 句，采样 %s 帧）%s"
                     % (cov["pct"], (cov.get("total") or 0) - len(cov.get("missing") or []),
                        cov.get("total"), cov.get("samples"),
                        "" if not cov.get("missing") else " 缺 " + str(cov["missing"])))
    av = m.get("av") or {}
    if av.get("drift_sec") is not None:
        lines.append("  音画偏差   %+.3fs（成片 %.3fs / 音轨 %.3fs，容差 ±%.2fs）%s"
                     % (av["drift_sec"], av["mp4_sec"], av["voice_sec"], av["tolerance"],
                        "  %dx%d" % (av["w"], av["h"]) if av.get("w") else ""))
    sil = m.get("silence") or {}
    if sil.get("ratio") is not None:
        lines.append("  静音占比   %.1f%%（%.2fs / %.2fs，%d 段，最长 %.2fs）"
                     % (sil["ratio"] * 100, sil["seconds"], sil["total"],
                        sil.get("segments", 0), sil.get("max_run", 0)))
    lk = m.get("loudness") or {}
    if lk:
        try:
            finite = math.isfinite(float(lk.get("lufs")))
        except Exception:
            finite = False
        if finite:
            # 峰值可能缺（loudnorm 给 `-inf` 时上面已落 None）：这时写"—"而不是让
            # `%.1f` 吃到 NoneType 把整段质检抛掉。宁可少一个数，不可整页没数。
            _tp = lk.get("tp")
            _tp_s = ("%.1f" % _tp) if isinstance(_tp, (int, float)) else "—"
            lines.append("  响度       %.1f LUFS / %s dBTP（目标 %.1f，区间 %.0f…%.0f）%s"
                         % (lk["lufs"], _tp_s, lk["target"],
                            (lk.get("range") or [lk["target"] - 2, lk["target"] + 2])[0],
                            (lk.get("range") or [lk["target"] - 2, lk["target"] + 2])[1],
                            ("  " + lk["hint"]) if lk.get("hint") else ""))
        else:
            lines.append("  响度       不可测（音轨几乎全静音）")
    pc = m.get("pace") or {}
    if pc:
        lines.append("  语速       %.2f 字/秒（%d 字 / %.2fs 人声）" % (pc["cps"], pc["chars"], pc["speech_sec"]))
    sh = m.get("shots") or {}
    if sh:
        lines.append("  分镜       %d 镜，%.2f–%.2fs，均 %.2fs"
                     % (sh["count"], sh["min"], sh["max"], sh["avg"]))
    sb = m.get("subs") or {}
    if sb.get("exists"):
        lines.append("  字幕样式   V4+ %s，字号 %s，最多 %s 行"
                     % ("✓" if sb.get("v4plus") else "✗", sb.get("fontsize"), sb.get("max_lines")))
    hud = m.get("hud") or {}
    artm = m.get("art") or {}
    if artm:
        if not artm.get("n_art"):
            lines.append("  插图       0 镜（整条走纯色底）")
        else:
            mn = artm.get("min_ratio")
            _sc = artm.get("scrims") or []
            _sct = ("" if not _sc else
                    "压暗 %s" % ("/".join("%.2f" % x for x in sorted(set(
                        x for x in _sc if x is not None))) or "-"))
            lines.append("  插图       %d 镜带图，对比度最低 %s:1（门槛 %.1f，%s），"
                         "相邻太像 %d 对，隔镜太像 %d 对%s"
                         % (artm["n_art"],
                            "-" if mn is None else "%.2f" % mn, artm.get("min_ratio_need") or 0,
                            "只报不拦" if mn is not None and mn < (artm.get("min_ratio_need") or 0)
                            else "达标", len(artm.get("dupes") or []),
                            len(artm.get("near") or []),
                            ("，" + _sct) if _sct else ""))
            if artm.get("skipped"):
                lines.append("  插图       另有 %d 镜量不了（没有单镜静帧）" % artm["skipped"])
    if hud and not hud.get("skipped"):
        if hud.get("error"):
            lines.append("  进度条     量不了（%s）" % hud["error"])
        elif hud.get("verdict") == "no_bar":
            lines.append("  进度条     没有（底部亮度极差 %.0f，条宽最大 %dpx）"
                         % (hud.get("contrast") or 0, hud.get("width_max") or 0))
        else:
            lines.append("  进度条     %d→%dpx（最大 %dpx），跳变 %.0fpx = %.1f 帧步长，冻帧 %.0f%%"
                         % (hud.get("width_first") or 0, hud.get("width_last") or 0,
                            hud.get("width_max") or 0, hud.get("max_jump_px") or 0,
                            hud.get("max_jump_steps") or 0, hud.get("frozen_pct") or 0))
            # P87：条"长度"三件套（末帧填充率 / 推进速率 / 该多高），与跳变冻帧分开打，
            # 因为这批片子的毛病是"画了一半"，不是"卡了一下"。
            if hud.get("fill_pct") is not None:
                lines.append("  条长度     末帧 %.1f%% 帧宽，推进速率 %.0f%% 理论值（下限 %.0f%% / %.0f%%）"
                             % (hud.get("fill_pct") or 0, (hud.get("rate_ratio") or 0) * 100,
                                HUD_FILL_MIN * 100, HUD_RATE_MIN * 100))
            # P76：判冻口径三件套（台阶 / 窗口 / 上限）跟着这一行一起打，
            # 免得报告里只有百分比、看不出这个百分比是按什么尺子量的
            if hud.get("params_line"):
                lines.append("  判冻口径   " + hud["params_line"])
    elif hud.get("skipped"):
        # 跳过也要写在结论里：不然"没有进度条"和"没查进度条"在报告上长得一样
        lines.append("  进度条     未检查（%s）" % (hud.get("why") or "已跳过"))
    for p in rep.get("problems") or []:
        lines.append("  ✗ " + p)
    for w in rep.get("warnings") or []:
        lines.append("  ! " + w)
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="口播支路质检（P4）")
    ap.add_argument("run_dir", help="产出目录，例如 output/run-xxx")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--no-pixel", action="store_true",
                    help="跳过逐帧字幕校验（更快；进度条检查不再跟着关，见 --no-hud）")
    ap.add_argument("--no-hud", action="store_true",
                    help="跳过底部进度条检查（P55 的画面硬指标；默认必跑）")
    ap.add_argument("--hud-freeze-window", type=int, default=None,
                    help="判冻窗口用几个采样点（默认按量化台阶推：ceil(台阶/步长)+1；"
                         "给小值=更灵敏、更容易把量化台阶当冻结，给大值=更宽松）")
    ap.add_argument("--hud-freeze-max", type=float, default=None,
                    help="冻帧占比上限（默认 %.2f = %d%%）；验灵敏度与误杀率时用它分档"
                         % (HUD_FROZEN_MAX, round(HUD_FROZEN_MAX * 100)))
    ap.add_argument("--write", action="store_true",
                    help="把结果写回 <run_dir>/talk_report.json（给老 run 补指标用）")
    a = ap.parse_args(argv)
    rep = run_checks(a.run_dir, pixel=not a.no_pixel, quiet=a.json,
                     hud=not a.no_hud, freeze_window=a.hud_freeze_window,
                     frozen_max=a.hud_freeze_max)
    if a.write:
        out = Path(a.run_dir)
        m = rep.get("metrics") or {}
        old = _read_json(out / "talk_report.json")
        info = dict(old.get("info") or {})
        info.update({
            "sentences": (m.get("pace") or {}).get("sentences"),
            "shots": (m.get("shots") or {}).get("count"),
            "total_sec": (m.get("av") or {}).get("voice_sec"),
            "engine": (m.get("pace") or {}).get("engine"),
            "coverage_pct": (m.get("coverage") or {}).get("pct"),
            "av_drift_sec": (m.get("av") or {}).get("drift_sec"),
            "silence_pct": round((m.get("silence") or {}).get("ratio") * 100, 1)
            if (m.get("silence") or {}).get("ratio") is not None else None,
            "lufs": (m.get("loudness") or {}).get("lufs"),
            "sub_coverage": {"samples": (m.get("coverage") or {}).get("samples"),
                             "missing_cues": (m.get("coverage") or {}).get("missing") or []},
            # P55：底部进度条「真的在动」的三个数（T6 与页面都直接读这三项）
            "hud_verdict": (m.get("hud") or {}).get("verdict"),
            "hud_jump_px": (m.get("hud") or {}).get("max_jump_px"),
            "hud_frozen_pct": (m.get("hud") or {}).get("frozen_pct"),
        })
        rep_out = {"at": __import__("time").strftime("%Y-%m-%d %H:%M:%S"),
                   "info": info, "metrics": m,
                   "problems": rep.get("problems") or [],
                   "warnings": rep.get("warnings") or [],
                   "ok": rep.get("ok")}
        (out / "talk_report.json").write_text(
            json.dumps(rep_out, ensure_ascii=False, indent=1), encoding="utf-8")
        if not a.json:
            try:
                print("已写回: %s" % str(out / "talk_report.json"))
            except OSError:
                pass  # 管道被下游提前关闭时 print 会报 EINVAL，结果已落盘，忽略
    if a.json:
        print(json.dumps(rep, ensure_ascii=False, indent=1))
    return 0 if rep.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())

