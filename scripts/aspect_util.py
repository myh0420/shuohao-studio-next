#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""aspect_util.py — 画幅口径的唯一真相源（16:9 横屏 / 9:16 竖屏）。

为什么要有这个文件（2026-12-18）：
    投稿包第一次把「1280×720 ≠ 平台 1080×1920」摆到台面上时才看清：画幅在
    管线里是散落的硬编码——⑦ 分镜固定 `--aspect 16:9`、⑧ 关键帧固定
    `1280x720` 且提示词写死「16:9 横画幅」、⑨ 视频不传 aspect 吃默认、
    animatic 默认 1280x720。想出一版竖屏，得改五处且容易漏。

    这里把「画幅 → 尺寸 / 提示词用语 / 判定」集中一处，其余模块只调本文件。
    默认仍是 16:9：老配置、老 run、老任务零变动。

尺寸口径（与 ⑨ 的 resolution 档位对应，像素量相当，不额外烧钱）：
    16:9  720P → 1280×720   1080P → 1920×1080
    9:16  720P → 720×1280   1080P → 1080×1920
    1:1   720P → 1024×1024  1080P → 1440×1440
"""
from __future__ import annotations

ASPECTS = ("16:9", "9:16", "1:1")

_DIMS = {
    "16:9": {"720P": (1280, 720), "1080P": (1920, 1080), "1K": (1280, 720)},
    "9:16": {"720P": (720, 1280), "1080P": (1080, 1920), "1K": (720, 1280)},
    "1:1": {"720P": (1024, 1024), "1080P": (1440, 1440), "1K": (1024, 1024)},
}

LABELS = {
    "16:9": "16:9 横画幅（电影感宽画幅）",
    "9:16": "9:16 竖画幅（手机竖屏构图，主体居中偏上，顶部与底部预留字幕安全区）",
    "1:1": "1:1 方画幅（居中构图）",
}

PLATFORM_HINT = {
    "16:9": "横屏：适合 B 站/西瓜/内部审片，投抖音/红果会被加黑边",
    "9:16": "竖屏：抖音/红果漫剧投稿口径",
    "1:1": "方图：信息流/封面素材，不适合作为漫剧正片",
}


def norm(value, default="16:9"):
    """把配置里各种写法归一；认不出来就退回 default，绝不抛异常。"""
    v = str(value or "").strip().replace("：", ":")
    if v in ASPECTS:
        return v
    v2 = v.replace(" ", "").lower()
    for k in ASPECTS:
        if v2 == k:
            return k
    if v2 in ("vertical", "portrait", "shu", "竖屏", "竖版"):
        return "9:16"
    if v2 in ("horizontal", "landscape", "heng", "横屏", "横版"):
        return "16:9"
    return default


def dims(aspect, resolution="720P"):
    """返回 (width, height)。resolution 只认 720P/1080P/1K，其余按 720P。"""
    a = norm(aspect)
    r = str(resolution or "720P").strip().upper()
    if r not in ("720P", "1080P", "1K"):
        r = "720P"
    return _DIMS[a][r]


def size_str(aspect, resolution="720P"):
    """给 --size 用的 "720x1280"。"""
    w, h = dims(aspect, resolution)
    return "%dx%d" % (w, h)


def label(aspect):
    return LABELS[norm(aspect)]


def is_vertical(aspect):
    return norm(aspect) == "9:16"


def ratio_ok(aspect, w, h, tol=0.06):
    """实测分辨率是否符合声明的画幅（相对误差 tol 内即可，容忍 719/720 这类取整）。"""
    try:
        w, h = int(w), int(h)
    except (TypeError, ValueError):
        return False
    if w <= 0 or h <= 0:
        return False
    want = {"16:9": 16.0 / 9.0, "9:16": 9.0 / 16.0, "1:1": 1.0}[norm(aspect)]
    got = w / float(h)
    return abs(got - want) <= want * tol


def from_board(board, default="16:9"):
    """从 board.json 取画幅：顶层 aspectRatio 优先，其次 episodes[0] 上可能挂的副本。"""
    if isinstance(board, dict):
        v = board.get("aspectRatio")
        if v:
            return norm(v, default)
        eps = board.get("episodes") or []
        if eps and isinstance(eps[0], dict) and eps[0].get("aspectRatio"):
            return norm(eps[0]["aspectRatio"], default)
    return norm(default)
