#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""media.registry — 原语的登记表。

前端不该知道函数签名，只该知道"有哪些动作、每个动作吃什么参数、产出什么"。
这一层就是那张表；后面做「媒体工具集」面板时直接读它，不必再维护一份文档。

每个条目：
  action   动作名（= 函数名）
  label    中文名（页面上的按钮文案）
  call     可调用对象
  args     参数说明（名 → 一句话）
  returns  产出什么（给面板画结果用）
  cost     大致耗时（给"要不要现在跑"的提示用）
"""
from __future__ import annotations

import importlib

# 用 importlib 取模块：包 __init__ 已经把同名的函数（cut/check/concat）挂到
# media 上了，`from . import cut` 拿到的是那个函数，不是模块。
probe_mod = importlib.import_module(".probe", __package__)
cut_mod = importlib.import_module(".cut", __package__)
audio = importlib.import_module(".audio", __package__)
caption = importlib.import_module(".caption", __package__)
aspect = importlib.import_module(".aspect", __package__)
concat_mod = importlib.import_module(".concat", __package__)
checker = importlib.import_module(".checker", __package__)

REGISTRY = {
    "probe": {
        "label": "量一条媒体", "call": probe_mod.probe,
        "args": {"path": "文件路径"},
        "returns": "dur / 画布 / 帧率 / 音轨 / 包数",
        "cost": "0.1–0.3s",
    },
    "cut": {
        "label": "切一段", "call": cut_mod.cut,
        "args": {"source": "源文件", "start": "起点(秒)", "end": "终点(秒，可省)",
                 "mode": "precise / keyframe", "out": "输出路径"},
        "returns": "片段 + 实际时长 + 切点",
        "cost": "1–5s（precise 重编码）",
    },
    "loudness": {
        "label": "量响度", "call": audio.measure,
        "args": {"source": "文件", "target": "目标 LUFS"},
        "returns": "lufs / tp / lra（静音给 -inf→None 并失败）",
        "cost": "素材时长 × 0.2",
    },
    "loudness_norm": {
        "label": "响度归一", "call": audio.loudness_norm,
        "args": {"source": "文件", "out": "输出", "target": "目标 LUFS"},
        "returns": "归一前后 LUFS 对照",
        "cost": "两遍：素材时长 × 0.4",
    },
    "extract_audio": {
        "label": "抽音轨", "call": audio.extract_audio,
        "args": {"source": "视频", "out": "输出 m4a"},
        "returns": "纯音频（时长与源核对）",
        "cost": "秒级（copy 音频）",
    },
    "strip_silence": {
        "label": "剪静音", "call": audio.strip_silence,
        "args": {"source": "文件", "threshold_db": "阈值 dB", "min_silence": "最短静音秒"},
        "returns": "剪后时长 + 前后对比",
        "cost": "素材时长 × 0.3",
    },
    "caption_burn": {
        "label": "烧字幕", "call": caption.burn,
        "args": {"source": "视频", "subs": "srt/ass 路径 或 cues 列表",
                 "font_size": "字号（缺省按画布算）", "margin_v": "离底边距"},
        "returns": "带字幕的成片 + 用的字幕副本",
        "cost": "素材时长 × 1.2（重编码）",
    },
    "fit_aspect": {
        "label": "画幅适配", "call": aspect.fit_aspect,
        "args": {"source": "视频", "width": "目标宽", "height": "目标高",
                 "mode": "pad 补边 / crop 裁切"},
        "returns": "目标尺寸的成片（尺寸会核对）",
        "cost": "素材时长 × 1.0",
    },
    "concat": {
        "label": "安全拼接", "call": concat_mod.concat,
        "args": {"sources": "片段列表", "strict": "规格不一致是否拒绝"},
        "returns": "成片 + 每段规格 + 总时长核对",
        "cost": "秒级（copy）",
    },
    "check": {
        "label": "产出体检", "call": checker.check,
        "args": {"path": "产出", "want_dur": "预期时长", "expect_audio": "是否必须有声",
                 "black_check": "要不要查黑帧"},
        "returns": "issues 列表（空 = 可用）",
        "cost": "0.3s（查黑帧 + 时长）",
    },
}


def names():
    return sorted(REGISTRY)


def get(name):
    item = REGISTRY.get(name)
    if not item:
        raise KeyError("没有这个原语：%s（有：%s）" % (name, ", ".join(names())))
    return item["call"]


def describe():
    """给前端/文档用的一份纯 JSON 友好清单。"""
    return [{"action": k, "label": v["label"], "args": v["args"],
             "returns": v["returns"], "cost": v["cost"]} for k, v in REGISTRY.items()]
