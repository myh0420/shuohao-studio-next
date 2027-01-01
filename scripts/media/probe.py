#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""media.probe — 量一条媒体文件到底有什么。

这是整层的地基：cut 要知道源时长、caption 要知道画布尺寸、check 要知道
有没有音轨。所以这里把"量不出来"分成三种，绝不混成一种：

* 文件不在 / 0 字节        → fail，错误里写清是哪一种
* 文件在但 ffprobe 读不出来 → fail，并附 ffmpeg 的最后几行（通常是没写 moov）
* 读得出来                 → ok，meta 里给时长、画布、帧率、包数、音轨参数

第三点是 P21 那条教训的直接延续：截断的 mp4 能被 ffmpeg 当输入"成功"打开，
但它没有 moov，ffprobe 数包会失败——这种文件必须能被识别成坏的。
"""
from __future__ import annotations

import json
from pathlib import Path

from .base import (MediaResult, ffprobe_exe, human_size, run, src_error, tail)


def _fps(text):
    try:
        if not text:
            return None
        if "/" in str(text):
            a, b = str(text).split("/", 1)
            b = float(b)
            return round(float(a) / b, 3) if b else None
        return round(float(text), 3)
    except Exception:
        return None


def _num(v):
    try:
        return round(float(v), 3)
    except (TypeError, ValueError):
        return None


def probe_json(path, count_packets: bool = False, timeout: int = 120):
    """跑 ffprobe，返回 (dict|None, 错误串, raw_cmd)。"""
    cmd = [ffprobe_exe(), "-v", "error", "-print_format", "json",
           "-show_format", "-show_streams"]
    if count_packets:
        # 坑（P36 实测）：-count_packets 是**输出选项**，它得紧跟在 -show_streams 之后、
        # 输入路径之前。插在 `-print_format` 和 `json` 中间会变成
        # `-print_format -count_packets json <path>`，ffprobe 直接报
        # "Argument '<path>' provided as input filename, but 'json' was already specified"
        # ——于是 probe(count_packets=True) 对所有文件都判"读不出来"。
        cmd.append("-count_packets")
    cmd.append(str(path))
    r = run(cmd, timeout=timeout)
    if r["rc"] != 0:
        return None, "ffprobe 读不出来：%s" % (tail(r["err"]) or "退出码 %s" % r["rc"]), r["cmd"]
    try:
        return json.loads(r["out"] or "{}"), "", r["cmd"]
    except Exception as e:  # noqa: BLE001
        return None, "ffprobe 输出不是 JSON（%s）" % e, r["cmd"]


def _meta_from(d: dict, path) -> dict:
    fmt = d.get("format") or {}
    streams = d.get("streams") or []
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    meta = {
        "bytes": int(_num(fmt.get("size")) or 0),
        "bytes_text": human_size(fmt.get("size")),
        "dur": _num(fmt.get("duration")),
        "format": fmt.get("format_name"),
        "has_video": bool(v),
        "has_audio": bool(a),
    }
    if v:
        meta["video"] = {
            "codec": v.get("codec_name"),
            "width": int(v.get("width") or 0),
            "height": int(v.get("height") or 0),
            "fps": _fps(v.get("avg_frame_rate") or v.get("r_frame_rate")),
            "pix_fmt": v.get("pix_fmt"),
            "packets": int(v.get("nb_read_packets") or 0) if v.get("nb_read_packets") else None,
        }
    if a:
        meta["audio"] = {
            "codec": a.get("codec_name"),
            "channels": int(a.get("channels") or 0),
            "rate": int(a.get("sample_rate") or 0),
        }
    return meta


def probe(path, count_packets: bool = False) -> MediaResult:
    """量一条媒体：时长 / 画布 / 帧率 / 音轨 / 包数（可选）。"""
    err = src_error(path)
    if err:
        return MediaResult.fail("probe", error=err, source=str(path or ""))
    if not ffprobe_exe():
        return MediaResult.fail("probe", error="找不到 ffprobe：量不了时长和帧数（设 MEDIA_FFPROBE）",
                                source=str(path))
    d, perr, cmd = probe_json(path, count_packets=count_packets)
    if perr:
        return MediaResult.fail("probe", error=perr, source=str(path), raw_cmd=cmd)
    meta = _meta_from(d, path)
    if not meta["has_video"] and not meta["has_audio"]:
        return MediaResult.fail("probe", error="文件里既没有视频流也没有音频流（不是媒体文件？）",
                                source=str(path), meta=meta, raw_cmd=cmd)
    if meta["has_video"] and not meta["dur"]:
        # 有视频流但读不到时长：典型是 moov 没写完。宁可判坏，别让下游按 0 秒算。
        return MediaResult.fail("probe", error="视频流在，但读不到时长（moov 没写完 / 文件截断）",
                                source=str(path), meta=meta, raw_cmd=cmd)
    return MediaResult.good("probe", source=str(path), meta=meta, raw_cmd=cmd)


def dur_of(path):
    """只要时长（秒），量不到返回 None。给"要不要重算"这种廉价判断用。"""
    r = probe(path)
    return r.meta.get("dur") if r.ok else None
