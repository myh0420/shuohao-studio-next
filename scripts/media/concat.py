#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""media.concat — 安全拼接。

concat 解复用器 + `-c copy` 是最快的拼法，但它有一个非常坏的失败方式：
**规格不一致或片段截断时，它只打一行警告、跳过那一段，然后 exit 0。**
P21 实测：19.3s 的成片里只有 3.4s 有画面，而 T5/T6 全报 ok。

所以这里先把每一段都量一遍，规格（尺寸/帧率/编码/音轨）不一致就直接拒绝拼，
并把"哪一段不一样"写清楚；拼完再量总时长，对不上就判失败，不靠 exit code。
"""
from __future__ import annotations

from pathlib import Path

from .base import (DEFAULT_TIMEOUT, MediaResult, ffmpeg_exe, new_task_id,
                   prepare_out, run, src_error, tail)
from .checker import check
from .probe import probe


def _spec(meta) -> dict:
    v = meta.get("video") or {}
    a = meta.get("audio") or {}
    return {
        "w": int(v.get("width") or 0), "h": int(v.get("height") or 0),
        "fps": round(float(v.get("fps") or 0), 2), "vcodec": v.get("codec"),
        "audio": bool(meta.get("has_audio")), "acodec": a.get("codec"),
        "arate": int(a.get("rate") or 0), "ach": int(a.get("channels") or 0),
    }


def _diff_text(base, cur) -> str:
    bits = []
    if (base["w"], base["h"]) != (cur["w"], cur["h"]):
        bits.append("画幅 %dx%d≠%dx%d" % (cur["w"], cur["h"], base["w"], base["h"]))
    if base["fps"] and cur["fps"] and abs(base["fps"] - cur["fps"]) > 0.05:
        bits.append("帧率 %s≠%s" % (cur["fps"], base["fps"]))
    if base["vcodec"] != cur["vcodec"]:
        bits.append("视频编码 %s≠%s" % (cur["vcodec"], base["vcodec"]))
    if base["audio"] != cur["audio"]:
        bits.append("音轨 %s≠%s" % ("有" if cur["audio"] else "无", "有" if base["audio"] else "无"))
    elif base["audio"]:
        if base["arate"] != cur["arate"] or base["ach"] != cur["ach"]:
            bits.append("音频参数 %s/%sch≠%s/%sch" % (cur["arate"], cur["ach"], base["arate"], base["ach"]))
    return "、".join(bits)


def concat(sources, out=None, strict: bool = True, timeout: int = DEFAULT_TIMEOUT) -> MediaResult:
    """按顺序拼接。strict=True 时规格不一致直接拒绝。"""
    lst = [str(s) for s in (sources or [])]
    if not lst:
        return MediaResult.fail("concat", error="没有片段可拼（列表是空的）")
    if len(lst) == 1:
        one = probe(lst[0])
        if not one.ok:
            return MediaResult.fail("concat", error="唯一那段量不出来：%s" % one.error, source=lst[0])
        return MediaResult.good("concat", source=lst[0], output=lst[0], meta=dict(one.meta),
                                warning=["只有一段，没拼接"])
    for s in lst:
        err = src_error(s)
        if err:
            return MediaResult.fail("concat", error=err, source=s)

    specs, metas, total = [], [], 0.0
    for i, s in enumerate(lst):
        pr = probe(s)
        if not pr.ok:
            return MediaResult.fail("concat", error="第 %d 段量不出来：%s（%s）" % (i + 1, pr.error, Path(s).name),
                                    source=s)
        if not pr.meta.get("has_video"):
            return MediaResult.fail("concat", error="第 %d 段没有画面：%s" % (i + 1, Path(s).name), source=s)
        specs.append(_spec(pr.meta))
        metas.append(pr.meta)
        total += float(pr.meta.get("dur") or 0)

    base = specs[0]
    bad = []
    for i, sp in enumerate(specs[1:], start=2):
        d = _diff_text(base, sp)
        if d:
            bad.append("第 %d 段 %s" % (i, d))
        else:
            continue
    if bad:
        msg = "；".join(bad)
        if strict:
            return MediaResult.fail(
                "concat",
                error="片段规格不一致，不能直接拼：%s。先用 fit_aspect / 统一帧率处理" % msg,
                source=lst[0], meta={"specs": specs})
        # 非严格模式也不硬拼：copy 出来的片子会坏，重编码代价又远超调用方预期
        return MediaResult.fail(
            "concat", error="片段规格不一致（%s）；这一层不做自动转码，请先统一规格" % msg,
            source=lst[0], meta={"specs": specs})

    out_path = out or str(Path(lst[0]).with_name(Path(lst[0]).stem + "_concat.mp4"))
    err = prepare_out(out_path)
    if err:
        return MediaResult.fail("concat", error=err, source=lst[0])
    list_path = Path(out_path).parent / ("_concat_%s.txt" % new_task_id())
    lines = []
    for s in lst:
        # concat 列表的转义：单引号写成 '\''
        lines.append("file '%s'" % str(Path(s).resolve()).replace("'", "'\\''"))
    list_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    cmd = [ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error",
           "-f", "concat", "-safe", "0", "-i", str(list_path),
           "-c", "copy", "-movflags", "+faststart", str(out_path)]
    r = run(cmd, timeout=timeout)
    if r["rc"] != 0:
        return MediaResult.fail("concat", error="拼接失败：%s" % (tail(r["err"]) or "退出码 %s" % r["rc"]),
                                source=lst[0], raw_cmd=r["cmd"], seconds=r["sec"])

    c = check(out_path, want_dur=total if total > 0 else None, expect_audio=base["audio"])
    if not c.ok:
        return MediaResult.fail("concat", error="拼出来的成片不合格：%s" % c.error, source=lst[0],
                                meta=dict(c.meta, segments=len(lst), want_dur=round(total, 3)),
                                raw_cmd=r["cmd"], seconds=r["sec"])
    meta = dict(c.meta)
    meta.update({"segments": len(lst), "want_dur": round(total, 3),
                 "list_file": str(list_path)})
    return MediaResult.good("concat", source=lst[0], output=str(out_path), meta=meta,
                            raw_cmd=r["cmd"], seconds=r["sec"])
