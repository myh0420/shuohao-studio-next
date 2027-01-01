#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""media.aspect — 画幅适配（横屏素材进竖屏成片，别拉变形）。

两种模式：
* pad（默认）：等比缩到能放下，四周补底色。抖音上常见的"上下黑边"就是这个。
* crop：等比放大到铺满，再居中裁掉多余。适合已有构图、不想留黑边。

两件事必须做对，否则详情页会说谎：
1. 输出尺寸要**正好**等于请求的 w×h —— 编码器对奇数尺寸会自己减 1。
2. 音轨不能因为适配画幅被丢掉（-c:a copy）。
"""
from __future__ import annotations

from .base import (DEFAULT_TIMEOUT, MediaResult, ffmpeg_exe, prepare_out, run,
                   src_error, tail)
from .checker import check
from .probe import probe


def fit_aspect(source, width: int, height: int, out=None, mode: str = "pad",
               bg: str = "black", crf: int = 18, timeout: int = DEFAULT_TIMEOUT) -> MediaResult:
    """把 source 适配成 width×height。"""
    err = src_error(source)
    if err:
        return MediaResult.fail("fit_aspect", error=err, source=str(source or ""))
    try:
        w, h = int(width), int(height)
    except (TypeError, ValueError):
        return MediaResult.fail("fit_aspect", error="目标尺寸不是整数：%sx%s" % (width, height),
                                source=str(source))
    if w <= 0 or h <= 0:
        return MediaResult.fail("fit_aspect", error="目标尺寸必须为正：%dx%d" % (w, h), source=str(source))
    # 奇数宽高在 yuv420p 下会被编码器改掉，导致页面写着 1080x1921、盘上是 1080x1920
    if w % 2 or h % 2:
        nw, nh = w + (w % 2), h + (h % 2)
        w, h = nw, nh
    if mode not in ("pad", "crop"):
        return MediaResult.fail("fit_aspect", error="模式只支持 pad / crop：%r" % (mode,), source=str(source))

    pr = probe(source)
    if not pr.ok:
        return MediaResult.fail("fit_aspect", error="源文件量不出来：%s" % pr.error, source=str(source))
    if not pr.meta.get("has_video"):
        return MediaResult.fail("fit_aspect", error="这条没有画面，谈不上画幅", source=str(source))
    v = pr.meta.get("video") or {}
    if int(v.get("width") or 0) == w and int(v.get("height") or 0) == h and mode == "pad":
        return MediaResult.good("fit_aspect", source=str(source), output=str(source),
                                meta=dict(pr.meta), warning=["源文件已经是 %dx%d，没有重编码" % (w, h)])

    out_path = out or str(__import__("pathlib").Path(str(source)).with_name(
        __import__("pathlib").Path(str(source)).stem + "_%dx%d.mp4" % (w, h)))
    err = prepare_out(out_path)
    if err:
        return MediaResult.fail("fit_aspect", error=err, source=str(source))

    if mode == "pad":
        vf = ("scale=%d:%d:force_original_aspect_ratio=decrease,"
              "pad=%d:%d:(ow-iw)/2:(oh-ih)/2:color=%s" % (w, h, w, h, bg))
    else:
        vf = ("scale=%d:%d:force_original_aspect_ratio=increase,"
              "crop=%d:%d" % (w, h, w, h))
    cmd = [ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error", "-i", str(source),
           "-vf", vf, "-c:v", "libx264", "-crf", str(crf), "-preset", "veryfast",
           "-pix_fmt", "yuv420p"]
    if pr.meta.get("has_audio"):
        cmd += ["-c:a", "copy"]
    cmd += ["-movflags", "+faststart", str(out_path)]
    r = run(cmd, timeout=timeout)
    if r["rc"] != 0:
        return MediaResult.fail("fit_aspect", error="适配失败：%s" % (tail(r["err"]) or "退出码 %s" % r["rc"]),
                                source=str(source), raw_cmd=r["cmd"], seconds=r["sec"])

    c = check(out_path)
    if not c.ok:
        return MediaResult.fail("fit_aspect", error="适配后的产出不合格：%s" % c.error,
                                source=str(source), raw_cmd=r["cmd"], seconds=r["sec"])
    got = c.meta.get("video") or {}
    if int(got.get("width") or 0) != w or int(got.get("height") or 0) != h:
        return MediaResult.fail("fit_aspect",
                                error="要的是 %dx%d，出来是 %sx%s" % (w, h, got.get("width"), got.get("height")),
                                source=str(source), meta=c.meta, raw_cmd=r["cmd"], seconds=r["sec"])
    meta = dict(c.meta)
    meta.update({"mode": mode, "target": "%dx%d" % (w, h)})
    return MediaResult.good("fit_aspect", source=str(source), output=str(out_path), meta=meta,
                            raw_cmd=r["cmd"], seconds=r["sec"])
