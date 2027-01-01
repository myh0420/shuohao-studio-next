#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""media.audio — 响度测量与归一。

为什么单列一个文件：口播的 TTS 音量忽大忽小、拆片来的素材常常 -28 LUFS，
直接拼起来就会出现"上一句听得见、下一句听不见"。loudnorm 是唯一能按
感知响度对齐的工具，但它有两个坑：

* 没有音轨时 loudnorm 报 `-inf`，round() 之后是 `-inf`，json.dumps 写成
  `-Infinity`，浏览器 JSON.parse 直接抛错、整个详情页白屏（P28 实测）。
  这里统一转成 None，并且 meta 里明写 `has_audio=false`。
* 单遍 loudnorm 是"猜"的，长素材会漂。默认两遍：先量 measured_*，再按实测
  参数做第二遍；量不出来才退回单遍，并在 warning 里说明。
"""
from __future__ import annotations

import json
import math
import re

from .base import (DEFAULT_TIMEOUT, MediaResult, default_out, ffmpeg_exe,
                   prepare_out, run, src_error, tail)
from .checker import check
from .probe import probe


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return round(f, 2) if math.isfinite(f) else None


def measure(source, target: float = -14.0, tp: float = -1.5, timeout: int = 180) -> MediaResult:
    """只量不写：返回 lufs / tp / lra。没有音轨直接 fail。"""
    err = src_error(source)
    if err:
        return MediaResult.fail("loudness", error=err, source=str(source or ""))
    exe = ffmpeg_exe()
    if not exe:
        return MediaResult.fail("loudness", error="找不到 ffmpeg（设 MEDIA_FFMPEG）", source=str(source))
    pr = probe(source)
    if not pr.ok:
        return MediaResult.fail("loudness", error="源文件量不出来：%s" % pr.error, source=str(source))
    if not pr.meta.get("has_audio"):
        return MediaResult.fail("loudness", error="这条没有音轨，量不了响度（先确认 TTS 出了真声）",
                                source=str(source), meta={"has_audio": False})

    cmd = [exe, "-hide_banner", "-nostats", "-i", str(source),
           "-af", "loudnorm=I=%s:TP=%s:LRA=11:print_format=json" % (target, tp),
           "-f", "null", "-"]
    r = run(cmd, timeout=timeout)
    blocks = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", r["err"] or "", re.S)
    if not blocks:
        return MediaResult.fail("loudness", error="量不出响度：%s" % (tail(r["err"]) or "loudnorm 没输出 JSON"),
                                source=str(source), raw_cmd=r["cmd"], seconds=r["sec"])
    try:
        d = json.loads(blocks[-1])
    except Exception as e:  # noqa: BLE001
        return MediaResult.fail("loudness", error="响度输出不是 JSON（%s）" % e,
                                source=str(source), raw_cmd=r["cmd"], seconds=r["sec"])
    meta = {"lufs": _num(d.get("input_i")), "tp": _num(d.get("input_tp")),
            "lra": _num(d.get("input_lra")), "thresh": _num(d.get("input_thresh")),
            "target": target, "target_tp": tp,
            "has_audio": True, "raw": d}
    if meta["lufs"] is None:
        return MediaResult.fail("loudness", error="响度是 -inf（整条静音）——这条音轨没有声音",
                                source=str(source), meta=meta, raw_cmd=r["cmd"], seconds=r["sec"])
    return MediaResult.good("loudness", source=str(source), meta=meta, raw_cmd=r["cmd"],
                            seconds=r["sec"])


def loudness_norm(source, out=None, target: float = -14.0, tp: float = -1.5,
                  two_pass: bool = True, timeout: int = DEFAULT_TIMEOUT) -> MediaResult:
    """把响度归一到 target LUFS，再量一遍确认真的到位了。"""
    err = src_error(source)
    if err:
        return MediaResult.fail("loudness_norm", error=err, source=str(source or ""))
    exe = ffmpeg_exe()
    if not exe:
        return MediaResult.fail("loudness_norm", error="找不到 ffmpeg（设 MEDIA_FFMPEG）", source=str(source))
    pr = probe(source)
    if not pr.ok:
        return MediaResult.fail("loudness_norm", error="源文件量不出来：%s" % pr.error, source=str(source))
    if not pr.meta.get("has_audio"):
        return MediaResult.fail("loudness_norm", error="这条没有音轨，做不了响度归一",
                                source=str(source), meta={"has_audio": False})

    out_path = out or default_out(source, "_norm")
    err = prepare_out(out_path)
    if err:
        return MediaResult.fail("loudness_norm", error=err, source=str(source))

    m = measure(source, target=target, tp=tp) if two_pass else None
    af = "loudnorm=I=%s:TP=%s:LRA=11" % (target, tp)
    warn = []
    if m is not None and m.ok:
        af += (":measured_I=%s:measured_TP=%s:measured_LRA=%s:measured_thresh=%s"
               % (m.meta["lufs"], m.meta["tp"], m.meta["lra"], m.meta["thresh"]))
    elif m is not None:
        warn.append("第一遍量不出来（%s），退回单遍 loudnorm" % m.error)

    cmd = [exe, "-y", "-hide_banner", "-loglevel", "error", "-i", str(source),
           "-af", af, "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
           "-movflags", "+faststart", str(out_path)]
    r = run(cmd, timeout=timeout)
    if r["rc"] != 0:
        return MediaResult.fail("loudness_norm", error="归一失败：%s" % (tail(r["err"]) or "退出码 %s" % r["rc"]),
                                source=str(source), raw_cmd=r["cmd"], seconds=r["sec"], warning=warn)

    after = measure(out_path, target=target, tp=tp)
    meta = {"target": target, "before": (m.meta if (m is not None and m.ok) else None),
            "after": (after.meta if after.ok else None)}
    if not after.ok:
        warn.append("归一后量不出来（%s）；文件在，但响度没验证" % after.error)
    else:
        got = after.meta.get("lufs")
        meta["after_lufs"] = got
        if got is not None and abs(float(got) - float(target)) > 3.0:
            warn.append("归一后 %.1f LUFS，离目标 %.1f 还差 %.1f（素材太短/太静时正常）"
                        % (float(got), float(target), abs(float(got) - float(target))))
    meta.update({"dur": (after.meta.get("dur") if after.ok else pr.meta.get("dur")),
                 "has_audio": True})
    return MediaResult.good("loudness_norm", source=str(source), output=str(out_path),
                            meta=meta, warning=warn, raw_cmd=r["cmd"], seconds=r["sec"])


def strip_silence(source, out=None, threshold_db: int = -35, min_silence: float = 0.4,
                  timeout: int = DEFAULT_TIMEOUT) -> MediaResult:
    """剪掉静音段（口播文稿里留白太长时用）。

    silenceremove 的 stop_periods=-1 会把所有静音段都删；阈值给得太严会把
    气口也删掉，所以默认 -35dB / 0.4s，并且**归一化之前做**（先剪再对齐音量）。
    """
    err = src_error(source)
    if err:
        return MediaResult.fail("strip_silence", error=err, source=str(source or ""))
    pr = probe(source)
    if not pr.ok:
        return MediaResult.fail("strip_silence", error="源文件量不出来：%s" % pr.error, source=str(source))
    if not pr.meta.get("has_audio"):
        return MediaResult.fail("strip_silence", error="这条没有音轨，没静音可剪", source=str(source))
    # 有画面的文件不能直接剪音频：-c:v copy 会保留原 4s 画面，音频变 2s，
    # 容器时长仍报 4s —— 结果是一条音画错位的"成功"产出。要么先抽音轨，
    # 要么由调用方用 cut 按新的音频时长重切画面。
    if pr.meta.get("has_video"):
        return MediaResult.fail(
            "strip_silence",
            error="这条带画面：剪静音会让音画错位（画面还是原长）。先 extract_audio 抽成音频再剪，"
                  "或改用 cut 按新时长重切画面",
            source=str(source), meta={"has_video": True})
    out_path = out or default_out(source, "_nosilence")
    err = prepare_out(out_path)
    if err:
        return MediaResult.fail("strip_silence", error=err, source=str(source))
    af = ("silenceremove=start_periods=1:start_threshold=%ddB:"
          "stop_periods=-1:stop_duration=%.2f:stop_threshold=%ddB"
          % (threshold_db, min_silence, threshold_db))
    cmd = [ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error", "-i", str(source),
           "-af", af, "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
           "-movflags", "+faststart", str(out_path)]
    r = run(cmd, timeout=timeout)
    if r["rc"] != 0:
        return MediaResult.fail("strip_silence", error="剪静音失败：%s" % (tail(r["err"]) or "退出码 %s" % r["rc"]),
                                source=str(source), raw_cmd=r["cmd"], seconds=r["sec"])
    c = check(out_path, expect_audio=True, expect_video=False)
    if not c.ok:
        return MediaResult.fail("strip_silence", error="剪完的产出不合格：%s" % c.error,
                                source=str(source), raw_cmd=r["cmd"], seconds=r["sec"])
    meta = dict(c.meta)
    meta["before_dur"] = pr.meta.get("dur")
    return MediaResult.good("strip_silence", source=str(source), output=str(out_path), meta=meta,
                            raw_cmd=r["cmd"], seconds=r["sec"])


def extract_audio(source, out=None, bitrate: str = "192k", timeout: int = DEFAULT_TIMEOUT) -> MediaResult:
    """抽出音轨（剪静音、对轴、单独送 ASR 之前都先做这一步）。

    视频一律丢掉：这一步的产物就该是纯音频，带上画面反而会让下游误以为
    时长还是按画面算。
    """
    err = src_error(source)
    if err:
        return MediaResult.fail("extract_audio", error=err, source=str(source or ""))
    pr = probe(source)
    if not pr.ok:
        return MediaResult.fail("extract_audio", error="源文件量不出来：%s" % pr.error, source=str(source))
    if not pr.meta.get("has_audio"):
        return MediaResult.fail("extract_audio", error="这条没有音轨，抽不出来", source=str(source))
    out_path = out or str(__import__("pathlib").Path(str(source)).with_suffix(".m4a"))
    err = prepare_out(out_path)
    if err:
        return MediaResult.fail("extract_audio", error=err, source=str(source))
    cmd = [ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error", "-i", str(source),
           "-vn", "-c:a", "aac", "-b:a", bitrate, str(out_path)]
    r = run(cmd, timeout=timeout)
    if r["rc"] != 0:
        return MediaResult.fail("extract_audio", error="抽音轨失败：%s" % (tail(r["err"]) or "退出码 %s" % r["rc"]),
                                source=str(source), raw_cmd=r["cmd"], seconds=r["sec"])
    c = check(out_path, want_dur=pr.meta.get("dur"), expect_audio=True, expect_video=False)
    if not c.ok:
        return MediaResult.fail("extract_audio", error="抽出来的音频不合格：%s" % c.error,
                                source=str(source), raw_cmd=r["cmd"], seconds=r["sec"])
    meta = dict(c.meta)
    meta["has_video"] = False
    return MediaResult.good("extract_audio", source=str(source), output=str(out_path),
                            meta=meta, raw_cmd=r["cmd"], seconds=r["sec"])
