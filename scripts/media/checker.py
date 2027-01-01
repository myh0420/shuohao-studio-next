#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""media.checker — 产出能不能交付。

这个文件是「详情页的数不撒谎」在媒体层的落点：ffmpeg 退出码 0 **不等于**产出可用。
实测过的三种假成功：

* concat 遇到截断片段只打一行 "moov atom not found" 就跳过，仍然 exit 0
  → 19.3s 的成片里只有 3.4s 有画面（P21）；
* 静音成片照样能合成，时长对得上，但整条没有声音（P28）；
* 0 字节文件存在，`Path.is_file()` 为真（P23）。

所以 check() 把"存在"和"能用"分开，问题逐条列在 meta.issues 里，页面直接展示。
"""
from __future__ import annotations

from pathlib import Path

from .base import MediaResult, human_size, run, ffmpeg_exe
from .probe import probe

# 时长允许的漂移：绝对 0.25s 与相对 4% 取大者。ffmpeg 拼接/重编码都有几十毫秒误差。
ABS_DRIFT = 0.25
REL_DRIFT = 0.04

# 黑帧判定的像素阈值。ffmpeg 默认 0.10（=亮度 25.5/255），而本项目的设计底色
# `#0d1117` 的亮度是 0.051 —— **自家画风天然落在"黑"里**。P61 真跑就撞上了：
# 一张只有标题和两行浅灰字的"论点板"，99% 像素低于 25.5，被 blackdetect 判成黑帧
# 19.2s（全片 87%），于是 `_final_ok` 把一条合格的片子删了。
# 0.04 的口径：纯黑/没渲染（0.00）、深灰空白（0.03）都还是黑；设计底色（0.051）
# 不算黑。换画风要先回来改这里，别只改一边。
BLACK_PIX_TH = 0.04


def _black_ratio(path, dur, timeout=120):
    """粗查黑帧占比：只在前 60s 采样，且只在视频上做。

    返回 (ratio, 说明)；量不出来返回 (None, 原因)。
    """
    if not ffmpeg_exe():
        return None, "找不到 ffmpeg"
    span = min(float(dur or 0), 60.0)
    if span <= 0:
        return None, "时长未知"
    r = run([ffmpeg_exe(), "-hide_banner", "-nostats", "-t", "%.2f" % span,
             "-i", str(path), "-an",
             "-vf", "blackdetect=d=0.4:pix_th=%.2f" % BLACK_PIX_TH,
             "-f", "null", "-"], timeout=timeout)
    total = 0.0
    for line in (r["err"] or "").splitlines():
        if "black_start" not in line:
            continue
        kv = {}
        for part in line.split():
            if ":" in part:
                k, _, v = part.partition(":")
                kv[k] = v
        try:
            total += max(0.0, float(kv.get("black_end", 0)) - float(kv.get("black_start", 0)))
        except (TypeError, ValueError):
            continue
    return round(min(1.0, total / span), 3), "采样 %.1fs" % span


def check(path, want_dur=None, expect_audio=None, expect_video=True,
          black_check=False) -> MediaResult:
    """判一条产出是否可用。

    want_dur：期望时长（秒）。给了就核对漂移。
    expect_audio：True 要求必须有音轨，False 要求必须没有，None 不管。
    expect_video：默认 True（"成片"必须有画面）；纯音频产出传 False。
    black_check：黑帧占比 > 60% 判失败（只对视频，且只采样前 60s）。
    """
    p = Path(str(path or ""))
    issues, notes = [], []
    if not str(path or "").strip():
        return MediaResult.fail("check", error="没给要检查的文件路径")
    if not p.exists():
        return MediaResult.fail("check", error="产出不存在：%s" % p, source=str(path))
    if p.is_dir():
        return MediaResult.fail("check", error="这是个文件夹，不是产出文件：%s" % p, source=str(path))
    size = 0
    try:
        size = p.stat().st_size
    except OSError as e:
        return MediaResult.fail("check", error="读不到产出：%s（%s）" % (p, e), source=str(path))
    if size < 1024:
        return MediaResult.fail("check", error="产出只有 %s，基本是空文件" % human_size(size),
                                source=str(path), meta={"bytes": size})

    pr = probe(p)
    meta = {"bytes": size, "bytes_text": human_size(size)}
    if not pr.ok:
        issues.append(pr.error or "ffprobe 读不出来")
        meta.update(pr.meta or {})
        meta["issues"] = issues
        return MediaResult.fail("check", error="；".join(issues), source=str(path),
                                meta=meta, raw_cmd=pr.raw_cmd)

    meta.update(pr.meta or {})
    dur = meta.get("dur")
    if not meta.get("has_video") and not meta.get("has_audio"):
        issues.append("既没有画面也没有声音")
    if expect_video and not meta.get("has_video"):
        issues.append("没有视频流（成片不算成片）")
    if expect_audio is True and not meta.get("has_audio"):
        issues.append("没有音轨（这条要求必须有声音）")
    if expect_audio is False and meta.get("has_audio"):
        issues.append("要求静音，但这条带了音轨")

    if want_dur is not None:
        try:
            w = float(want_dur)
        except (TypeError, ValueError):
            w = 0.0
        if w > 0 and dur:
            drift = abs(float(dur) - w)
            allow = max(ABS_DRIFT, w * REL_DRIFT)
            meta["drift"] = round(float(dur) - w, 3)
            if drift > allow:
                issues.append("时长 %.2fs 与预期 %.2fs 差 %.2fs（超过 %.2fs）"
                              % (float(dur), w, drift, allow))
            elif drift > allow * 0.6:
                notes.append("时长 %.2fs 与预期 %.2fs 差 %.2fs（在容差内）"
                             % (float(dur), w, drift))
        elif w > 0 and not dur:
            issues.append("读不到时长，没法核对预期 %.2fs" % w)

    if black_check and meta.get("has_video") and dur:
        ratio, why = _black_ratio(p, dur)
        if ratio is None:
            notes.append("黑帧没量（%s）" % why)
        else:
            meta["black_ratio"] = ratio
            if ratio > 0.60:
                issues.append("画面 %.0f%% 是黑帧（%s）——不是能交付的片子" % (ratio * 100, why))
            elif ratio > 0.25:
                notes.append("画面 %.0f%% 是黑帧（%s）" % (ratio * 100, why))

    meta["issues"] = issues
    meta["notes"] = notes
    if issues:
        return MediaResult.fail("check", error="；".join(issues), source=str(path), meta=meta)
    return MediaResult.good("check", source=str(path), output=str(p), meta=meta,
                            warning=notes, raw_cmd=pr.raw_cmd)
