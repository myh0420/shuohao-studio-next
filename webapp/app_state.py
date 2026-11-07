#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""共享状态与路径常量的唯一定义处（P3a）。

存在理由：server.py 里的 ``_config_lock`` / ``_proxy_probe_cache`` /
``PLACEHOLDER_KEYS`` / ``KeyPool`` 既被抽出的 creds/llm 模块使用，也被
留在 server.py 的 load_config / save_config / run_pipeline / Handler 使用。
若各模块各自定义一份，会分裂成两把锁与两份缓存（并发语义回归）。

因此这里做**单一归属**：server.py 与所有 infra 模块一律 ``from app_state import ...``
拿到同一个对象引用。本模块零上层依赖，可安全独立 import。

本文件由 ARCHITECTURE.md 的 P3a 阶段从 server.py 抽出，定义与原处逐字一致。
"""
import random
import threading
from pathlib import Path

# ── 路径 ──────────────────────────────────────────────
# app_state.py 与 server.py 同处 webapp/，故 HERE 与原先完全一致。
HERE = Path(__file__).parent.resolve()
PROJECT_ROOT = HERE.parent
SKILLS_DIR = PROJECT_ROOT / "skills"
NODE = "node"
SCRIPTS_DIR = PROJECT_ROOT / "scripts"

CONFIG_FILE = HERE / "config.json"
MODELS_FILE = HERE.parent / "config" / "models.json"
# 角色权威造型设定目录：config/cast-intakes/<角色名>.json
CAST_INTAKES_DIR = HERE.parent / "config" / "cast-intakes"
CREDENTIALS_FILE = HERE / "credentials.json"
MASTER_KEY_FILE = HERE / "master_key.json"
JOBS_DIR = HERE / ".jobs"          # 任务记录目录；mkdir 由 server.py 启动时执行

# ── 凭据常量 ──────────────────────────────────────────
MASTER_KEY_ENV = "SHUOHAO_MASTER_KEY"
PLACEHOLDER_KEYS = {"", "test", "sk-test123", "fal-test"}

# ── 出站代理存活探测缓存 ──────────────────────────────
# config.json 里的 https_proxy 曾写死一个「偶尔才开」的本地代理端口，
# 代理不在线时 urllib 会一直等到超时。探测结果按 TTL 缓存在这里。
_PROXY_PROBE_TTL = 60.0      # 探测结果缓存秒数（避免每个请求都探一次）
_proxy_probe_cache = {}       # {proxy_url: (alive: bool, checked_at: float)}

# ── 共享锁 ────────────────────────────────────────────
# config / models / credentials / master_key 的读改写，以及代理探测缓存，
# 全进程共用同一把 RLock（server.py 与其 infra 模块必须 import 同一实例）。
_config_lock = threading.RLock()


class KeyPool:
    """多个 key 时按随机分配；单 key 直接返回；空池返回空串。"""

    def __init__(self, keys):
        self._keys = [k for k in keys if k]

    def pick(self):
        if not self._keys:
            return ""
        if len(self._keys) == 1:
            return self._keys[0]
        return random.choice(self._keys)

    def __bool__(self):
        return bool(self._keys)

    def __len__(self):
        return len(self._keys)
