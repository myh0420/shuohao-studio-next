#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""media.caption — 烧字幕。

两个刻意的做法：

1. **字幕文件先复制成"作用目录里的 ASCII 文件名"再烧。**
   ffmpeg 的 subtitles 滤镜对路径很挑：带盘符的绝对路径会被盘符的冒号吃掉
   （本项目 P5/P6 实测），中文路径在部分 build 上也会失败。所以统一 cwd 到
   输出目录、用 `_subs_xxx.ass` 这种名字，滤镜里只出现文件名。
2. **给一串 cues 时复用 drama 的 build_ass。**
   短剧成片和口播字幕必须是同一套换行/字号规则，否则同一个人做的两条片子
   字幕视觉大小不一样。build_ass 已经在 finalize.py 里按画布比例算好了。

返回里 meta.subs_used 是实际喂给滤镜的那份拷件，出问题时可以直接拿它复现。
"""
from __future__ import annotations

import shutil
from pathlib import Path

from .base import (DEFAULT_TIMEOUT, MediaResult, ffmpeg_exe, prepare_out, run,
                   src_error, tail)
from .checker import check
from .probe import probe

# 滤镜参数里的特殊字符：不转义就会被当成参数分隔符
_FILTER_ESCAPE = {"\\": "\\\\", ":": "\\:", "'": "\\'", ",": "\\,",
                  "[": "\\[", "]": "\\]", ";": "\\;"}


def _esc(name: str) -> str:
    out = name
    for k, v in _FILTER_ESCAPE.items():
        out = out.replace(k, v)
    return out


def _build_from_cues(cues, dur, w, h, fontsize, margin_v, max_chars, dest: Path) -> str:
    """把句级 cues 编成 .ass：优先用 finalize.build_ass（与短剧同一套规则）。"""
    try:
        import finalize as _fin  # scripts 在 PYTHONPATH 上时可用
    except Exception as e:  # noqa: BLE001
        raise RuntimeError("拿不到 finalize.build_ass（%s）；请把 scripts 放进 PYTHONPATH，"
                           "或直接传 .srt/.ass 文件" % e)
    ass_text = _fin.build_ass(cues, dur, w, h, fontsize=fontsize,
                              margin_v=margin_v, max_chars=max_chars)
    dest.write_text(ass_text, encoding="utf-8")
    return str(dest)


def burn(source, subs, out=None, font_size=None, margin_v=None, max_chars=None,
         force_style: str = "", crf: int = 18, timeout: int = DEFAULT_TIMEOUT) -> MediaResult:
    """把字幕烧进画面。

    subs 可以是：
      * .srt / .ass 文件路径
      * cues 列表：[{text, start, end}, …]（秒），内部用 build_ass 生成
    """
    err = src_error(source)
    if err:
        return MediaResult.fail("caption_burn", error=err, source=str(source or ""))
    pr = probe(source)
    if not pr.ok:
        return MediaResult.fail("caption_burn", error="源文件量不出来：%s" % pr.error, source=str(source))
    if not pr.meta.get("has_video"):
        return MediaResult.fail("caption_burn", error="这条没有画面，字幕没地方烧", source=str(source))
    dur = float(pr.meta.get("dur") or 0)
    v = pr.meta.get("video") or {}
    w, h = int(v.get("width") or 0), int(v.get("height") or 0)

    out_path = out or str(Path(str(source)).with_name(Path(str(source)).stem + "_cap.mp4"))
    err = prepare_out(out_path)
    if err:
        return MediaResult.fail("caption_burn", error=err, source=str(source))
    work = Path(out_path).parent
    work.mkdir(parents=True, exist_ok=True)

    stamp = Path(out_path).stem
    warn = []
    if isinstance(subs, (list, tuple)):
        if not subs:
            return MediaResult.fail("caption_burn", error="字幕是空的（cues 列表 0 条）", source=str(source))
        try:
            subs_path = _build_from_cues(list(subs), dur, w, h, font_size, margin_v,
                                         max_chars, work / ("_subs_%s.ass" % stamp))
        except Exception as e:  # noqa: BLE001
            return MediaResult.fail("caption_burn", error=str(e), source=str(source))
        subs_note = "%d 条 cues（复用 build_ass 生成）" % len(subs)
    else:
        sp = Path(str(subs or ""))
        if not sp.is_file():
            return MediaResult.fail("caption_burn", error="字幕文件不存在：%s" % sp, source=str(source))
        if sp.stat().st_size <= 0:
            return MediaResult.fail("caption_burn", error="字幕文件是 0 字节：%s" % sp.name, source=str(source))
        if sp.suffix.lower() not in (".srt", ".ass", ".ssa"):
            warn.append("字幕扩展名是 %s，按 srt 处理" % sp.suffix)
        subs_path = str(work / ("_subs_%s%s" % (stamp, sp.suffix.lower() or ".srt")))
        try:
            shutil.copyfile(sp, subs_path)
        except OSError as e:
            return MediaResult.fail("caption_burn", error="字幕拷到工作目录失败：%s" % e, source=str(source))
        subs_note = sp.name

    exe = ffmpeg_exe()
    if not exe:
        return MediaResult.fail("caption_burn", error="找不到 ffmpeg（设 MEDIA_FFMPEG）", source=str(source))

    vf = "subtitles=%s" % _esc(Path(subs_path).name)
    if force_style:
        vf += ":force_style='%s'" % force_style.replace("'", "")
    cmd = [exe, "-y", "-hide_banner", "-loglevel", "error", "-i", str(source),
           "-vf", vf, "-c:v", "libx264", "-crf", str(crf), "-preset", "veryfast",
           "-pix_fmt", "yuv420p"]
    if pr.meta.get("has_audio"):
        cmd += ["-c:a", "aac", "-b:a", "192k"]
    cmd += ["-movflags", "+faststart", str(out_path)]

    # cwd 必须是字幕所在目录：滤镜里只写文件名，盘符冒号才不会被吃
    r = run(cmd, cwd=work, timeout=timeout)
    if r["rc"] != 0:
        return MediaResult.fail("caption_burn", error="烧字幕失败：%s" % (tail(r["err"]) or "退出码 %s" % r["rc"]),
                                source=str(source), raw_cmd=r["cmd"], seconds=r["sec"], warning=warn)

    c = check(out_path, want_dur=dur or None)
    if not c.ok:
        return MediaResult.fail("caption_burn", error="烧完的产出不合格：%s" % c.error,
                                source=str(source), raw_cmd=r["cmd"], seconds=r["sec"], warning=warn)
    meta = dict(c.meta)
    meta.update({"subs": subs_note, "subs_used": subs_path,
                 "canvas": "%dx%d" % (w, h), "cues": (len(subs) if isinstance(subs, (list, tuple)) else None)})
    return MediaResult.good("caption_burn", source=str(source), output=str(out_path),
                            meta=meta, warning=warn, raw_cmd=r["cmd"], seconds=r["sec"])
