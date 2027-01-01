#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""media.cut — 精准切片段。

两种模式，差别是"从哪一秒开始"这件事谁说了算：

* precise（默认）：`-i src -ss … -to …`，ffmpeg 解到那一帧起，切点误差 ≈ 0；
  代价是要重编码。给口播/拆片取高光用。
* keyframe：`-ss … -to … -i src -c copy`，直接搬关键帧，不重编码、快；
  代价是起点会被吸附到前一个关键帧（长 GOP 能差 2s 以上）。

所以这里不默认 copy：宁可多花几秒，也不要在"我要 3.2s 到 7.8s"的时候给出
1.9s 开头的片段，然后在详情页上写"成功"。
"""
from __future__ import annotations

from pathlib import Path

from .base import (DEFAULT_TIMEOUT, MediaResult, default_out, ffmpeg_exe,
                   prepare_out, run, src_error, tail)
from .probe import probe


def _ts(sec) -> str:
    return ("%.3f" % float(sec)).rstrip("0").rstrip(".") or "0"


def cut(source, start, end=None, out=None, mode: str = "precise",
        crf: int = 18, timeout: int = DEFAULT_TIMEOUT) -> MediaResult:
    """切出 [start, end) 这一段。

    end 省略时切到片尾（此时只认 start）。动画/口播里常见的是"切前 3 秒做钩子"。
    """
    err = src_error(source)
    if err:
        return MediaResult.fail("cut", error=err, source=str(source or ""))
    try:
        a = float(start)
    except (TypeError, ValueError):
        return MediaResult.fail("cut", error="起点不是数字：%r" % (start,), source=str(source))
    if a < 0:
        return MediaResult.fail("cut", error="起点不能是负数：%.2fs" % a, source=str(source))

    b = None
    if end is not None:
        try:
            b = float(end)
        except (TypeError, ValueError):
            return MediaResult.fail("cut", error="终点不是数字：%r" % (end,), source=str(source))
        if b <= a:
            return MediaResult.fail("cut", error="终点 %.2fs 不在起点 %.2fs 之后（切出来是空的）" % (b, a),
                                    source=str(source))

    pr = probe(source)
    if not pr.ok:
        return MediaResult.fail("cut", error="源文件量不出来：%s" % pr.error, source=str(source),
                                raw_cmd=pr.raw_cmd)
    src_dur = float(pr.meta.get("dur") or 0)
    warn = []
    if src_dur > 0 and a >= src_dur - 0.02:
        return MediaResult.fail("cut", error="起点 %.2fs 已经到片尾（源只有 %.2fs）" % (a, src_dur),
                                source=str(source), meta={"src_dur": src_dur})
    if b is not None and src_dur > 0 and b > src_dur + 0.02:
        warn.append("终点 %.2fs 超出源时长 %.2fs，按片尾截" % (b, src_dur))
        b = src_dur

    out_path = out or default_out(source, "_cut")
    err = prepare_out(out_path)
    if err:
        return MediaResult.fail("cut", error=err, source=str(source))

    if mode not in ("precise", "keyframe"):
        return MediaResult.fail("cut", error="模式只支持 precise / keyframe：%r" % (mode,), source=str(source))

    exe = ffmpeg_exe()
    if not exe:
        return MediaResult.fail("cut", error="找不到 ffmpeg（设 MEDIA_FFMPEG）", source=str(source))
    if mode == "precise":
        cmd = [exe, "-y", "-hide_banner", "-loglevel", "error", "-i", str(source),
               "-ss", _ts(a)]
        if b is not None:
            cmd += ["-to", _ts(b)]
        cmd += ["-c:v", "libx264", "-crf", str(crf), "-preset", "veryfast",
                "-pix_fmt", "yuv420p"]
        if pr.meta.get("has_audio"):
            cmd += ["-c:a", "aac", "-b:a", "192k"]
        cmd += ["-movflags", "+faststart", str(out_path)]
    else:
        cmd = [exe, "-y", "-hide_banner", "-loglevel", "error", "-ss", _ts(a)]
        if b is not None:
            cmd += ["-to", _ts(b)]
        cmd += ["-i", str(source), "-c", "copy", "-avoid_negative_ts", "make_zero",
                str(out_path)]

    r = run(cmd, timeout=timeout)
    if r["rc"] != 0:
        return MediaResult.fail("cut", error="ffmpeg 切失败：%s" % (tail(r["err"]) or "退出码 %s" % r["rc"]),
                                source=str(source), raw_cmd=r["cmd"], seconds=r["sec"], warning=warn)

    pr2 = probe(out_path)
    if not pr2.ok:
        return MediaResult.fail("cut", error="切出来的片段读不出来：%s" % pr2.error,
                                source=str(source), raw_cmd=r["cmd"], seconds=r["sec"])
    got = float(pr2.meta.get("dur") or 0)
    want = (b - a) if b is not None else max(0.0, src_dur - a)
    if got <= 0.05:
        return MediaResult.fail("cut", error="切出来的片段只有 %.2fs，等于空的" % got,
                                source=str(source), meta=pr2.meta, raw_cmd=r["cmd"], seconds=r["sec"])
    drift = got - want
    if abs(drift) > 0.34:
        warn.append("切出来 %.2fs，预期 %.2fs（差 %+.2fs）%s"
                    % (got, want, drift, "；keyframe 模式会吸附到关键帧" if mode == "keyframe" else ""))

    meta = dict(pr2.meta)
    meta.update({"start": round(a, 3), "end": round(b, 3) if b is not None else None,
                 "want_dur": round(want, 3), "mode": mode})
    return MediaResult.good("cut", source=str(source), output=str(out_path), meta=meta,
                            warning=warn, raw_cmd=r["cmd"], seconds=r["sec"])
