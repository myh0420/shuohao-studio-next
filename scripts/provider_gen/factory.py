#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P188 从 provider_gen.py 拆出的provider 工厂：按 profile 造实例、装载 key 池

拆出原因：provider_gen.py 到 2678 行、94 个顶层符号、69 个函数，最大函数 main 313 行；
出图/出视频八种 provider、异步回调、key 池、错误分类、ComfyUI 工作流全挤在一个文件里，
加一个 provider 就要在 2600 行里找落点。按函数级依赖图切成 11 块（组级 DAG 无环，
ORDER：state → asyncflow → errors → keypool → httpc → imageprov → comfy → videoprov
→ factory → artgen → cli），本文件是 factory 块。函数体与原文件逐字一致，只是搬了位置。

依赖 `state`、`keypool`、`imageprov`、`comfy`、`videoprov`。对外统一由 provider_gen/__init__.py 门面 re-export，`import provider_gen` 一行不用改。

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


from . import state as _st  # noqa: F401  P188 全局面：可变全局与 time 只此一份
from .state import (  # noqa: F401  P188 拆分后按依赖图引用
    CREDENTIALS_FILE,
)
from .keypool import (  # noqa: F401  P188 拆分后按依赖图引用
    KeyPool,
    PLACEHOLDER_KEYS,
    resolve_key,
)
from .imageprov import (  # noqa: F401  P188 拆分后按依赖图引用
    AgnesImageProvider,
    ArkImageProvider,
    MediaGatewayImageProvider,
    OpenAIImageProvider,
)
from .comfy import (  # noqa: F401  P188 拆分后按依赖图引用
    ComfyUIImageProvider,
)
from .videoprov import (  # noqa: F401  P188 拆分后按依赖图引用
    AgnesVideoProvider,
    ArkVideoProvider,
    ComfyUIVideoProvider,
    MediaGatewayVideoProvider,
    MinimaxVideoProvider,
    SeedanceVideoProvider,
)

# ── provider 工厂 ────────────────────────────────────
def build_provider(profile_name, model_type, models_cfg, pool, explicit=None):
    """根据 profile + 类型构造 provider。explicit 为显式覆盖字典。"""
    vopts = None
    if explicit:
        base = explicit["api_base"]
        ep = explicit["endpoint"]
        mid = explicit["model_id"]
        prov = explicit.get("provider", profile_name)
        _manifest = {}   # CLI 显式传参：无 profile 可查，逐字等价老行为
    else:
        profiles = models_cfg.get("profiles", {})
        if profile_name not in profiles:
            raise RuntimeError("profile 不存在: %s" % profile_name)
        p = profiles[profile_name]
        mc = p.get(model_type)
        if not mc:
            raise RuntimeError("profile %s 不支持 %s" % (profile_name, model_type))
        base = p.get("api_base", "")
        ep = mc.get("endpoint", "")
        mid = mc.get("model_id", "")
        # profile.video 的完整配置传给 provider：目前用于 ref_field（H3 等引擎的
        # 参考图字段名由部署方按实际上游确证后填入），不影响既有字段读取。
        vopts = mc
        # 引擎族判定与 ⑨ 提示词协议共用同一口径（model_manifest.resolve_engine_family）：
        # 显式 provider > profile 名 > model_id/api_base 关键词。老配置逐字等价旧行为，
        # 自定义名（如 my-h3）不会再「提示词用 H3、引擎却回落到 agnes」。
        prov = _mf_resolve_engine(profile_name, models_cfg, kind=model_type)
        # 声明式合同：把 manifest 编译进 provider。explicit 分支（CLI 显式传参）
        # 没有 profile 可查，manifest 保持空 → 逐字等价老行为。
        _manifest = _mf_manifest_for(models_cfg, profile_name, model_type)
    if model_type == "image":
        mapping = {
            "agnes": AgnesImageProvider,
            "openai": OpenAIImageProvider,
            "ark": ArkImageProvider,
            "volc": ArkImageProvider,
            "comfyui_local": ComfyUIImageProvider,
            "media-gateway": MediaGatewayImageProvider,
        }
        cls = mapping.get(prov, AgnesImageProvider)
        return cls(base, mid, ep, pool, manifest=_manifest)
    else:
        mapping = {
            "agnes": AgnesVideoProvider,
            "seedance": SeedanceVideoProvider,
            "minimax_h3": MinimaxVideoProvider,
            "ark": ArkVideoProvider,
            "volc": ArkVideoProvider,
            "media-gateway": MediaGatewayVideoProvider,
            "comfyui_local": ComfyUIVideoProvider,
        }
        cls = mapping.get(prov, AgnesVideoProvider)
        try:
            return cls(base, mid, ep, pool, opts=vopts, manifest=_manifest)
        except TypeError:
            # 自定义/外挂 provider 子类若还没接 manifest 参数，退回旧签名，保持可用
            return cls(base, mid, ep, pool, opts=vopts)


def load_pool_for_profile(profile, models_cfg=None, model_type="video"):
    """读 key 池。profile 的 model_type 段可配 key_profile 复用另一个 profile 的
    key（如 agnes-reference 复用 agnes），避免同一把 key 在多处维护/加密。"""
    creds = {}
    if CREDENTIALS_FILE.exists():
        try:
            creds = json.loads(CREDENTIALS_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    key_owner = profile
    try:
        _p = ((models_cfg or {}).get("profiles") or {}).get(profile) or {}
        _mc = _p.get(model_type) or {}
        if isinstance(_mc, dict) and str(_mc.get("key_profile") or "").strip():
            key_owner = str(_mc["key_profile"]).strip()
    except Exception:
        pass
    raw = creds.get(key_owner)
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        raw = []
    keys = []
    for r in raw:
        k = resolve_key(r)
        if k and k not in PLACEHOLDER_KEYS:
            keys.append(k)
    return KeyPool(keys)
