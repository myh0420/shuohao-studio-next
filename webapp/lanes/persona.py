#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""lane=persona：数字人出镜支路。

P0 只占位（registry enabled=False）。开启条件写在方案里：
    "一句 8 秒中文 + 一张半身定妆图 + musetalk，端到端目视对得上口型"
通不过就停在"AI 人物 + 静态镜头 + 音频"的伪口播，不硬啃。

**门禁结论（2026-12-20，见 docs/P5-persona门禁实验.md）：未通过，暂不立项。**
本机这套 MuseTalk 是改过的 fork（Haar 兜底替换了 S3FD/landmark 对齐），跑得通但
嘴唇不张合——两版输入都是"下脸糊块"：demo 原图帧间均差 0.147、紧裁方脸 0.296
（阈值 0.6），且速度 242–281× 实时（4.18s 音频要 17–20 分钟）。
要复测先修对齐层（landmark 精确框）或换 ≥12G 显存的机器。
"""
from __future__ import annotations

import time

from pipeline import Step


def _stub(ctx, label):
    ctx.steps.append({"name": label, "status": "warn",
                      "finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                      "stderr": "persona 支路尚未实现（需先通过 musetalk 单句门禁实验）"})
    ctx.notify()
    ctx.warnings.append("%s: 支路未实现" % label)


def _p(label):
    return lambda ctx: _stub(ctx, label)


PERSONA_PIPELINE = [
    Step("P1 口播稿", _p("P1 口播稿")),
    Step("P2 语音轨", _p("P2 语音轨")),
    Step("P3 人物形象", _p("P3 人物形象")),
    Step("P4 口播镜头", _p("P4 口播镜头")),
    Step("P5 口型同步", _p("P5 口型同步")),
    Step("P6 合成", _p("P6 合成")),
]
