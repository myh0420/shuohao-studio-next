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
import os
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


# ── 运行期删除的安全封装（P187）────────────────────────
def safe_unlink(path):
    """运行期删除：删不掉就留着，绝不让删除把调用方线程带走。

    为什么需要它（与 ``runlock._safe_unlink`` 同因，但这里守的是另一头）：
    WorkBuddy 通过 ``PYTHONPATH`` 注入 ``sitecustomize.py``，把 ``os.unlink`` 劫持成
    safe-delete（移入回收站）；同一 session 的删除计数撞到阈值后，守卫用
    ``raise SystemExit(1)`` 表达「需要确认」。**SystemExit 不是 Exception 的子类**，
    所以 `try: p.unlink() except Exception: pass` 挡不住它 —— 撞上就是「某个线程静默消失」，
    任务永远挂在 running。

    P187 之前 webapp 只有部分模块被 ``tests/webapp/selftest_safe_delete_guard.py`` 扫到，
    拆成子包的那几处（lanes/codev、lanes/talk）从拆分那天起就漏检，累积了 13 处裸 unlink。
    本批把判据补齐后一并改成调这里：临时文件删不掉留着也无害，比线程死掉强。

    返回 True 仅表示「尝试过」，不代表文件一定没了 —— 调用方不要拿返回值做逻辑分支。
    """
    try:
        os.unlink(path)
    except OSError:
        pass
    except SystemExit:
        # sitecustomize 的「需要确认」：上下文是后台线程，没人会来确认；放弃删除。
        pass
    return True


# ── 出站代理存活探测缓存 ──────────────────────────────
# config.json 里的 https_proxy 曾写死一个「偶尔才开」的本地代理端口，
# 代理不在线时 urllib 会一直等到超时。探测结果按 TTL 缓存在这里。
_PROXY_PROBE_TTL = 60.0      # 探测结果缓存秒数（避免每个请求都探一次）
_proxy_probe_cache = {}       # {proxy_url: (alive: bool, checked_at: float)}

# ── 共享锁 ────────────────────────────────────────────
# config / models / credentials / master_key 的读改写，以及代理探测缓存，
# 全进程共用同一把 RLock（server.py 与其 infra 模块必须 import 同一实例）。
_config_lock = threading.RLock()


# ── 失败感知 key 账本（P1）────────────────────────────
# 与 scripts/provider_gen.py 共用同一份纯标准库实现，避免两份冷却逻辑漂移。
# webapp 是单进程长驻服务、LLM 调用时无 run 上下文，故用**进程内账本（不落盘）**；
# 落盘账本只给 provider_gen 子进程链（⑧⑨④b，⑨ 每段一个子进程需跨进程记忆）。
# import 失败一律退化为旧随机行为，绝不让记账拖垮主流程。
try:
    import sys as _sys
    _SCRIPTS_FOR_LEDGER = str(PROJECT_ROOT / "scripts")
    if _SCRIPTS_FOR_LEDGER not in _sys.path:
        _sys.path.insert(0, _SCRIPTS_FOR_LEDGER)
    from keypool_ledger import (FailureLedger as _FailureLedger,
                                classify_http as _classify_http,
                                is_placeholder as _kp_is_placeholder)
    _KP_LEDGER = _FailureLedger()   # 无 state_path → 纯进程内
except Exception:                   # pragma: no cover - 极端环境兜底
    _KP_LEDGER = None
    _classify_http = None
    _kp_is_placeholder = lambda k: str(k).strip().lower() in ("", "local", "test")


class KeyPool:
    """多个 key 时随机分配 + 失败感知冷却；单 key 恒返回；空池返回空串。

    与旧版逐字一致的部分：空池 ""、单 key 恒返回它自己（坏了也没得换）、
    占位 key 不记账。仅当池里 >=2 个真 key 时启用冷却：pick 排除冷却中的 key，
    全池冷却兜底返回最早到期者，**绝不返回空串**（返回空 key 会让整批 LLM 调用跳过）。
    """

    def __init__(self, keys):
        self._keys = [k for k in keys if k]
        self._trackable = (_KP_LEDGER is not None and len(self._keys) > 1
                           and any(not _kp_is_placeholder(k) for k in self._keys))

    def pick(self):
        if not self._keys:
            return ""
        if len(self._keys) == 1:
            return self._keys[0]
        if not self._trackable:
            return random.choice(self._keys)
        cooling = _KP_LEDGER.cooling_keys(self._keys)
        avail = [k for k in self._keys
                 if k not in cooling and not _kp_is_placeholder(k)]
        if avail:
            return random.choice(avail)
        placeholders = [k for k in self._keys if _kp_is_placeholder(k)]
        if placeholders:
            return random.choice(placeholders)
        return _KP_LEDGER.earliest_cooling(self._keys) or random.choice(self._keys)

    @staticmethod
    def note_fail(key, code, etype="", retry_after=0):
        """供 llm.py 回传失败；code 为 HTTP 状态码或 None（网络异常）。"""
        if _KP_LEDGER is None or _kp_is_placeholder(key):
            return
        kind, cd = _classify_http(code, etype, retry_after)
        _KP_LEDGER.note_fail(key, kind, cd)

    @staticmethod
    def note_success(key):
        if _KP_LEDGER is not None and not _kp_is_placeholder(key):
            _KP_LEDGER.note_success(key)

    def __bool__(self):
        return bool(self._keys)

    def __len__(self):
        return len(self._keys)
