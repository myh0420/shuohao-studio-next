#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""支路注册表：全站唯一的"有哪些 lane、每 lane 跑哪些 step"真源。

改这个文件的时机：新增支路、改支路标签、开/关支路。
**不要**在这里写业务逻辑，也不要在别处再抄一份步骤表。
"""
from __future__ import annotations

import importlib

# 顺序即前端下拉框顺序：默认第一条是默认值。
LANES = {
    "drama": {
        "label": "剧情短剧",
        "desc": "小说 → 大纲 → 分镜 → 111 段视频 → 成片（原 16 步，一条未改）",
        "enabled": True,
        "steps": "pipeline_steps:PIPELINE",
        "dirs": (),
        "checks": "",
        "default_cfg": {},
    },
    "talk": {
        "label": "图形口播",
        "desc": "口播稿 → 语音轨 → 图形编排 → 图板 → 合成（0 次 AI 视频调用）",
        "enabled": True,
        "steps": "lanes.talk:TALK_PIPELINE",
        "dirs": ("voice", "frames", "final", "boards"),
        "checks": "lanes.talk:checks_talk",
        "default_cfg": {
            "talk_engine": "edge-tts",   # 不可用时 voice_track 自动降级为 stub，不阻断
            "talk_voice": "zh-CN-YunxiNeural",
            "talk_rate": "+18%",         # 实测：+0% 仅 244 字/分，+18% ≈ 275 字/分
            "talk_cps": 4.6,             # 估算轨字速（stub 兜底用；与 +18% 实测对齐）
            "talk_gap": 0.18,
            "talk_style": "mystery-dossier",
            "talk_min_shot": 4.5,
            "talk_max_shot": 12.0,
            # T4 渲染通道：auto=本机能起 Chrome 就用 html、否则回落 pil；pil=静帧（快、稳）；
            # html=Chrome 逐帧（板会动，约 2 分钟/40s 片）。默认 auto，别让人以为"默认就是最好"。
            "talk_render": "auto",
            "talk_shot": "jpg",
            # T5 镜头内动效（只对 pil）：kenburns=每镜 3% 缓慢推/拉交替，still=纯静帧。
            # pil 原本一镜一张 PNG 铺时长，画面完全不动＝PPT 卡点，所以默认开推/拉。
            "talk_motion": "kenburns",
        },
    },
    "codev": {
        "label": "代码视频",
        "desc": "剪辑表 → 场景 → 逐帧 → 接触表 → 配乐 → 合成（Canvas 逐帧画 + numpy 配乐，0 次模型调用、0 份素材）",
        "enabled": True,
        "steps": "lanes.codev:CODEV_PIPELINE",
        "dirs": ("frames", "final", "audio"),
        "checks": "lanes.codev:checks_codev",
        "default_cfg": {
            # 只吃结构化剪辑表（JSON）。"一句话"与"简报"两档要先把话拆成镜头，
            # 那是 C0 的事，P89 不做——看不懂的表宁可拒，也别渲出一条"默认片"。
            "codev_edit": "",
            "codev_style": "signal",   # signal / archive / cold
            "codev_fps": 30,
            "codev_shot": "jpg",       # jpg 约 60–90ms/帧；png 更清楚但慢三倍
            # 静帧复用：codev 每一镜都在动（数字/条/折线），复用率天然不高；
            # 上限 6 帧（0.2s）是防"进度条被冻住"，和 talk 同一个道理。
            "codev_reuse": 1,
            "codev_max_copy": 6,
            # P90：配乐与接触表。两个都默认开——默认关，等于让人自己去发现
            # "原来还能有声音"，而默认开错的代价只是"多一条 wav"。
            "codev_music": 1,
            "codev_music_seed": 20261224,
            "codev_contact": 1,
            # P91：试片秒数（0 = 渲整段）与卡点强度。默认整段 + 中档：
            # 试片是"我想先看一眼"时点的按钮，不该变成默认行为——否则每次提交
            # 都只出一条 3 秒的片子，人会以为是坏了。
            "codev_preview": 0,
            "codev_music_intensity": 0.6,
            # P92：接触表当门。**默认关**：门是给"怕渲错"的人手动开的开关，
            # 默认开会把每一次普通提交都变成"卡在这里等人"，而默认关的代价只是
            # "想用的时候去勾一下"。等 900 秒（15 分钟）是"人还在电脑前"的量级，
            # 再长就该判定人不在，把工作槽让出来。
            "codev_gate": 0,
            "codev_gate_wait": 900,
            # P133：出片时那份"上一版对照片"留多久。默认 1h 沿用 P132 的口径；
            # 想省体积填 off，想留参照填 manual（30 天）。
            "codev_prev_keep": "1h",
        },
    },
    "reverse": {
        "label": "拆片分析",
        "desc": "参考片 → 切镜/响度/语速画像 → pace_baseline.json（只读，不出片）",
        "enabled": True,
        "steps": "lanes.reverse:REVERSE_PIPELINE",
        "dirs": ("probe",),
        "checks": "lanes.reverse:checks_reverse",
        "default_cfg": {
            "reverse_scene": 0.30,   # 场景切换阈值（实拍换景靠它）
            "reverse_sheet": 8,      # 接触表最多画几镜（每镜 3 帧）
        },
    },
    "cut": {
        "label": "轻剪辑",
        "desc": "源片 + 剪辑单 → 真切/真拼 → final/E01.mp4 + bundle/edit.json（会写盘，只写自己的 output_dir）",
        "enabled": True,
        "steps": "lanes.cut:CUT_PIPELINE",
        "dirs": ("parts", "final", "bundle"),
        "checks": "lanes.cut:checks_cut",
        "default_cfg": {
            "cut_edits": "",   # 一行一条：0-3.2 / 0:03.2-0:07.8 / 20.4-end
            "cut_crf": 20,     # 片段重编码质量（统一重编码是为了 copy 拼接不断）
        },
    },
    "persona": {
        "label": "数字人出镜",
        "desc": "口播稿 + AI 人物 + 口型同步（高风险；2026-12-20 单句门禁未通过：嘴唇不张合、280× 实时，暂不立项）",
        "enabled": False,          # P5 阶段打开
        "steps": "lanes.persona:PERSONA_PIPELINE",
        "dirs": ("voice", "cast", "shots", "final"),
        "checks": "lanes.talk:checks_talk",
        "default_cfg": {},
    },
}


def names(only_enabled=False):
    return [k for k, v in LANES.items() if (v.get("enabled") or not only_enabled)]


def get(name):
    """取 lane 规格；未知 lane 抛 KeyError（调用方要显式 400，不许静默回落）。"""
    return LANES[str(name or "")]


def exists(name):
    return str(name or "") in LANES


def enabled(name):
    try:
        return bool(get(name).get("enabled"))
    except KeyError:
        return False


def label(name):
    try:
        return get(name).get("label") or name
    except KeyError:
        return name


def _resolve(spec):
    mod, _, attr = spec.partition(":")
    return getattr(importlib.import_module(mod), attr)


def steps_for(name):
    """返回该 lane 的 Step 列表（新的 list 对象，避免调用方原地改到全局常量）。"""
    spec = get(name)
    obj = _resolve(spec["steps"])
    if callable(obj) and not isinstance(obj, list):
        obj = obj()
    return list(obj)


def checks_for(name):
    spec = get(name)
    return _resolve(spec["checks"]) if spec.get("checks") else None


def default_cfg(name):
    try:
        return dict(get(name).get("default_cfg") or {})
    except KeyError:
        return {}
