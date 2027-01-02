#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P188 从 provider_gen.py 拆出的全局面：路径常量、运行期全局（时限/异步配置/资产/P10 基底）、COMFY 缓存、time

拆出原因：provider_gen.py 到 2678 行、94 个顶层符号、69 个函数，最大函数 main 313 行；
出图/出视频八种 provider、异步回调、key 池、错误分类、ComfyUI 工作流全挤在一个文件里，
加一个 provider 就要在 2600 行里找落点。按函数级依赖图切成 11 块（组级 DAG 无环，
ORDER：state → asyncflow → errors → keypool → httpc → imageprov → comfy → videoprov
→ factory → artgen → cli），本文件是 state 块。函数体与原文件逐字一致，只是搬了位置。

依赖 （无：本模块是底座）。对外统一由 provider_gen/__init__.py 门面 re-export，`import provider_gen` 一行不用改。

打桩纪律（P188，同 P187）：本包的可变全局（_DEADLINE / _ASYNC_CFG / _ASYNC_ASSET / _P10_BASES）
与 time 只在 state.py 里有一份，子模块一律 `from . import state as _st` 后写 `_st._DEADLINE`；
`_http` 只在 httpc.py 里有一份，子模块一律 `from . import httpc as _httpm` 后写 `_httpm._http(...)`。
不要在子模块里各自 import 它们 —— 否则拆包后同一个名字会有好几份副本，测试打一处只改到一份。
"""

import sys
import os
import json
import copy
import re
import base64
import hashlib
import random
import threading
import argparse
import urllib.request
import urllib.error
import urllib.parse
from pathlib import Path
from keypool_ledger import (FailureLedger, classify_http, key_from_headers,
                            is_placeholder)
from model_manifest import (auth_header as _mf_auth_header, manifest_for as _mf_manifest_for,
                            cap_refs as _mf_cap_refs, put_refs as _mf_put_refs,
                            resolve_engine_family as _mf_resolve_engine)
import time

HERE = Path(__file__).resolve().parents[1]
PROJECT_ROOT = HERE.parent
MODELS_FILE = PROJECT_ROOT / "config" / "models.json"
CREDENTIALS_FILE = PROJECT_ROOT / "webapp" / "credentials.json"
_LEDGER = FailureLedger(os.environ.get("SHUOHAO_KEYPOOL_STATE") or None)

_CHILD_BREAKERS = {}

# ── 单次生成的总时限预算 ────────────────────────────────
# 历史上「网关队列重试 262s + 客户端 429 退避 150s + 异步轮询 800s」
# 全都串在一个 provider 里，而 server.py 每段只给 300s → 第一个模型就把
# 整段预算吃光，后面所有 fallback 从来没被走到，90 段视频全军覆没。
# 现在由 CLI --max-wait 设一个绝对 deadline，所有 provider 与等待共享，
# 超预算立即失败并让 fallback 有机会切换（server 的 timeout 只作兜底）。
_DEADLINE = None


# ── 异步出图（202 + 网关回调）────────────────────────
# 背景（2026-11-24）：④b 九张场景/道具图，网关一张 8~9 分钟，我方单请求 300s 先断、
# 总预算 1350s 又被看门狗 kill → 「网关出了很多张，我方只落一张」。
# 方案：同步优先 + 异步兜底。调用方（pipeline_steps ④b）传 --callback-base 时才启用，
# **不传则 payload 与行为 100% 不变**（⑧关键帧 / 单张重出继续走老路，零风险）。
_ASYNC_CFG = None      # {'callback_base','key','run_id','dir','mode','max_sync_seconds'}
class _ThreadLocalAsset:
    """「当前这张图」的登记，按线程隔离（dict 风格接口，调用方无需改）。

    ③十视图和⑧关键帧都用 ThreadPoolExecutor 并发：若用进程级 dict，
    A 线程 async_asset(格1) 后 B 线程 async_asset(格2) 会把 A 的 dest 覆盖掉，
    A 收到 202 时记录就写成格2 的路径 —— 回调会把格1 的图落到格2 上。
    线程局部后，登记 → 发请求 → 收 202 → 写记录全在同一 worker 线程，天然隔离。
    """

    def __init__(self):
        self._local = threading.local()

    def _d(self):
        d = getattr(self._local, "asset", None)
        if d is None:
            d = {"id": "", "kind": "", "dest": ""}
            self._local.asset = d
        return d

    def update(self, *args, **kw):
        self._d().update(*args, **kw)

    def get(self, key, default=None):
        return self._d().get(key, default)


_ASYNC_ASSET = _ThreadLocalAsset()


_P10_BASES = None


# ── ComfyUI 动态 checkpoint / IP-Adapter 身份锁 ───────
# ComfyUI 是工作流引擎，没有「某个模型 id」的概念：用户在界面里加载的 checkpoint
# 才决定能出什么图。历史代码把 ckpt_name 写死成 your_image_model.safetensors /
# your_video_model.safetensors 占位符，导致 /prompt 必然 400 —— 本机实测 ComfyUI
# 真实加载的是 sd_xl_base_1.0.safetensors，换成它 POST 立刻 200。
# 运行时探测真实列表并缓存（每次 ④b/⑨ 都是新进程，不会读到过期状态）。
#
# IP-Adapter 是「事前」锁身份：给扩散模型加一条独立图像特征通路，把参考人的
# 身份向量注入每一步去噪；云端 API 的 image 参数只是语义参考，模型看一眼再重画。
# 本机 6GB 显存 + 8188 未启动 + 权重不在盘上，因此这里**只落接入骨架**：
#   * enabled=false → build_comfy_workflow 产出与旧版逐字一致的 7 节点图；
#   * enabled=true  → 上传身份参考图并追加 IP-Adapter 节点；
#   * 启用但插件/模型未就绪 → 明确抛错，绝不静默退化（避免「以为锁住了」）。
# 模型名、节点名全部放 config/models.json，代码不写死任何权重文件名。
_COMFY_CKPT_CACHE = {}
_COMFY_OBJ_CACHE = {}
_COMFY_NODES_CACHE = {}
_COMFY_IPA_OK_CACHE = {}

_COMFY_IPA_DEFAULTS = {
    "enabled": False, "faceid": False, "auto_pick": True,
    "ipadapter_file": "", "clip_vision": "",
    "weight": 0.8, "start_at": 0.0, "end_at": 1.0,
    "weight_faceidv2": 1.0, "weight_type": "standard",
    "insightface_provider": "CPU", "subfolder": "character-refs",
    "nodes": {
        "load_image": "LoadImage",
        "clip_vision_loader": "CLIPVisionLoader",
        "ipadapter_loader": "IPAdapterModelLoader",
        "apply": "IPAdapterApply",
        "insightface_loader": "InsightFaceLoader",
    },
}

# ── 参考图上限（P188 从 imageprov 挪进来）────────────────────
# 为什么必须在 state：`_cap_refs_for_model` / `_cap_video_refs` 用它们裁参考图，
# 测试要能改（selftest_video_caps / selftest_video_ref_limit 会临时调小再断言张数）。
# 拆包后若各自留一份裸名，测试改门面属性改不到子模块里那份 → 打桩静默失效。
MAX_AGNES_INPUT_IMAGES = 6
try:  # 视频参考上限由 video_caps 统一裁定；没有该模块时退回 5（原文行为）
    from video_caps import MAX_VIDEO_REF_IMAGES as MAX_AGNES_VIDEO_IMAGES
except Exception:
    MAX_AGNES_VIDEO_IMAGES = 5
