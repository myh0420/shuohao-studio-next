#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""media — 木鱼工作室的媒体原语层（P30）。

只做「已经生成好的素材」的时序剪辑、音画校准、字幕、画幅、拼接与体检；
不做格式转换网关、不自己起线程池（并发由调用方持信号量）。

    from media import probe, cut, capture  # noqa
    r = cut("a.mp4", 3.2, 7.8)
    r.ok, r.meta["dur"], r.raw_cmd

每个函数都返回 MediaResult（见 base.py），永不抛异常；失败也要说人话。
"""
from __future__ import annotations

from .aspect import fit_aspect
from .audio import extract_audio, loudness_norm, measure as loudness, strip_silence
from .base import (MediaResult, cmd_text, default_out, ffmpeg_exe, ffprobe_exe,
                   human_size, require_tools)
from .caption import burn as caption_burn
from .checker import check
from .concat import concat
from .cut import cut
from .probe import dur_of, probe
from .registry import REGISTRY, describe, get, names

__all__ = [
    "MediaResult", "probe", "dur_of", "cut", "loudness", "loudness_norm",
    "strip_silence", "extract_audio", "caption_burn", "fit_aspect", "concat", "check",
    "REGISTRY", "names", "get", "describe",
    "ffmpeg_exe", "ffprobe_exe", "require_tools", "cmd_text", "default_out",
    "human_size",
]
