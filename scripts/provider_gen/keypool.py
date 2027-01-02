#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P188 从 provider_gen.py 拆出的密钥池：密文加解密、多 key 解析、KeyPool 随机分配

拆出原因：provider_gen.py 到 2678 行、94 个顶层符号、69 个函数，最大函数 main 313 行；
出图/出视频八种 provider、异步回调、key 池、错误分类、ComfyUI 工作流全挤在一个文件里，
加一个 provider 就要在 2600 行里找落点。按函数级依赖图切成 11 块（组级 DAG 无环，
ORDER：state → asyncflow → errors → keypool → httpc → imageprov → comfy → videoprov
→ factory → artgen → cli），本文件是 keypool 块。函数体与原文件逐字一致，只是搬了位置。

依赖 `state`。对外统一由 provider_gen/__init__.py 门面 re-export，`import provider_gen` 一行不用改。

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
    _LEDGER,
)

# ── 密文(key 存储) ───────────────────────────────────
PLACEHOLDER_KEYS = {"", "test", "sk-test123", "fal-test"}
MASTER_KEY_ENV = "SHUOHAO_MASTER_KEY"

# 免 key 即可用的引擎（本地/内网服务，出图/出视频不依赖外部 key 池）。
# 这些 provider 的适配器根本不发送 Authorization 头，因此空 key 池（拟造一个非空占位池）
# 即可让其进入故障转移链并被真实调用。
KEYLESS_PROVIDERS = ("media-gateway", "comfyui_local")
KEYLESS_PLACEHOLDER = "__keyless__"


def _keymaterial(master, salt, length):
    out = b""
    i = 0
    while len(out) < length:
        out += hashlib.sha256(master.encode("utf-8") + salt + i.to_bytes(4, "big")).digest()
        i += 1
    return out[:length]


def encrypt_secret(plaintext, master):
    import os as _os
    salt = _os.urandom(16)
    data = plaintext.encode("utf-8")
    ks = _keymaterial(master, salt, len(data))
    ct = bytes(a ^ b for a, b in zip(data, ks))
    return "enc:" + base64.b64encode(salt + ct).decode("ascii")


def decrypt_secret(token, master):
    blob = base64.b64decode(token[4:])
    salt, ct = blob[:16], blob[16:]
    ks = _keymaterial(master, salt, len(ct))
    return bytes(a ^ b for a, b in zip(ct, ks)).decode("utf-8")


def resolve_key(raw):
    if not raw:
        return ""
    if isinstance(raw, str) and raw.startswith("enc:"):
        master = os.environ.get(MASTER_KEY_ENV, "") or ""
        if not master:
            return ""
        try:
            return decrypt_secret(raw, master)
        except Exception:
            return ""
    return raw


class KeyPool:
    """多 key 随机池 + 失败感知冷却。

    行为逐字保持 backward-compatible 的部分：空池返回 ""、单 key 恒返回它自己
    （坏了也没得换）、免 key 占位串不参与记账。仅当池里有 >=2 个真 key 时才
    启用账本：pick 排除冷却中的 key；全池都冷却时返回最早到期者兜底，
    **绝不返回空串**（返回空 key 会让整段出图/出视频静默跳过）。
    """

    def __init__(self, keys):
        self._keys = [k for k in keys if k]
        self._trackable = len(self._keys) > 1 and any(
            not is_placeholder(k) for k in self._keys)

    def pick(self):
        if not self._keys:
            return ""
        if len(self._keys) == 1:
            return self._keys[0]
        if not self._trackable:
            return random.choice(self._keys)
        cooling = _LEDGER.cooling_keys(self._keys)
        avail = [k for k in self._keys if k not in cooling and not is_placeholder(k)]
        if avail:
            return random.choice(avail)
        # 全是占位串（免 key 网关）或全池冷却：占位串按旧版照常随机；
        # 真 key 全冷却则取最早到期的那个，绝不返回空串。
        placeholders = [k for k in self._keys if is_placeholder(k)]
        if placeholders:
            return random.choice(placeholders)
        return _LEDGER.earliest_cooling(self._keys) or random.choice(self._keys)

    def pick_excluding(self, tried):
        """挑一把没试过的 key；全试过返回 ""（调用方据此结束换 key 重试）。

        401/403 是「这把 key 不行」而非「这次请求不行」，换一把往往立刻成功。
        未冷却的优先；都冷却时按原顺序兜底，不返回已试过的 key。
        """
        tried = set(tried or ())
        cand = [k for k in self._keys if k not in tried]
        if not cand:
            return ""
        if len(cand) == 1:
            return cand[0]
        cooling = _LEDGER.cooling_keys(cand)
        fresh = [k for k in cand if k not in cooling]
        return random.choice(fresh or cand)

    @staticmethod
    def note_fail(key, kind, cooldown=0):
        """供 _http 回传失败；kind ∈ {auth,quota,server,network,unknown}。"""
        if not is_placeholder(key):
            _LEDGER.note_fail(key, kind, cooldown)

    @staticmethod
    def note_success(key):
        if not is_placeholder(key):
            _LEDGER.note_success(key)

    def __bool__(self):
        return bool(self._keys)

    def __len__(self):
        return len(self._keys)
