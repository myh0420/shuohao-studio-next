#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P188 从 provider_gen.py 拆出的失败处理：配额与 429、鉴权判据、首帧回落判据、key 轮换重试、预算与轮询节流、同因熔断

拆出原因：provider_gen.py 到 2678 行、94 个顶层符号、69 个函数，最大函数 main 313 行；
出图/出视频八种 provider、异步回调、key 池、错误分类、ComfyUI 工作流全挤在一个文件里，
加一个 provider 就要在 2600 行里找落点。按函数级依赖图切成 11 块（组级 DAG 无环，
ORDER：state → asyncflow → errors → keypool → httpc → imageprov → comfy → videoprov
→ factory → artgen → cli），本文件是 errors 块。函数体与原文件逐字一致，只是搬了位置。

依赖 `state`、`asyncflow`。对外统一由 provider_gen/__init__.py 门面 re-export，`import provider_gen` 一行不用改。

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
    _CHILD_BREAKERS,
)
from .asyncflow import (  # noqa: F401  P188 拆分后按依赖图引用
    video_poll_wait,
)

# ── P72 同因熔断 + 跨进程流水账 ────────────────────────
# 本脚本是 ⑨ 视频「一段一个进程」和 ④b 出图的真正发请求层。同一个必败原因
# （网关 503 / 连接被拒）在这里被重试 4 次，每段进程各重试一次；父进程只看得到
# 一个退出码。两件事一起做：
#   a) 进程内同因熔断：同一「类型 · 主机」撞够 N 次就停手，不再空等退避；
#   b) 把「撞了几次 / 开没开闸 / 拦了几次」追加进 <run>/.circuit.jsonl，
#      父进程渲染健康表时并进同一张表（P72 的可见性就是靠这条）。
# 两者都失败即 no-op：记账和熔断绝不能把出图/出视频搞挂。
try:
    _WEBAPP_DIR = str(_st.PROJECT_ROOT / "webapp")
    if _WEBAPP_DIR not in sys.path:
        sys.path.append(_WEBAPP_DIR)
    from lanes.circuit import BreakerSet as _BreakerSet
    from lanes.circuit import fingerprint as _fingerprint
except Exception:                      # pragma: no cover
    _BreakerSet = None
    _fingerprint = None
try:
    import circuit_journal as _journal
except Exception:                      # pragma: no cover
    _journal = None


def _child_scope(url):
    return "⑨视频" if "/videos" in str(url) else "④b出图"


def _child_breaker(url):
    """按域拿本进程的熔断器（一段一个进程，所以它就是"这段的闸"）。"""
    if _BreakerSet is None:
        return None
    scope = _child_scope(url)
    bs = _CHILD_BREAKERS.get(scope)
    if bs is None:
        try:
            n = max(1, int(os.environ.get("SHUOHAO_CHILD_CIRCUIT_N") or 3))
        except Exception:
            n = 3
        try:
            window = float(os.environ.get("SHUOHAO_CHILD_CIRCUIT_WINDOW") or 600)
        except Exception:
            window = 600.0
        enabled = str(os.environ.get("SHUOHAO_CHILD_CIRCUIT", "on")).strip().lower() \
            not in ("0", "off", "false", "no")
        bs = _BreakerSet(n=n, window=window, enabled=enabled)
        _CHILD_BREAKERS[scope] = bs
    return bs


def _child_journal(scope, fp="", host="", count=0, skipped=0, opened=False, note=""):
    if _journal is None:
        return
    try:
        _journal.note(scope, fp=fp, host=host, count=count, skipped=skipped,
                      opened=opened, note=note)
    except Exception:
        pass


def _child_fp(text, host):
    """指纹（带主机）。lanes.circuit 不在时退回"类型未知"，也好过不记。"""
    try:
        fp = _fingerprint(text or "") if _fingerprint is not None else ""
    except Exception:
        fp = ""
    if not fp:
        return "未识别 · %s" % (host or "?")
    return fp if "·" in fp else "%s · %s" % (fp, host or "?")
NON_RETRYABLE_429 = {
    "insufficient_quota", "insufficient_user_quota", "quota_exhausted",
    "no_capacity", "billing_hard_limit_reached", "all_upstream_unavailable",
}


class QuotaExhausted(RuntimeError):
    """上游明确「配额耗尽 / 无可用上游」：重试无意义，应立即切下一个模型或熔断。"""


# 首帧回落的判据：只有「上游明确说这个入参不认」才允许丢掉首帧改文生视频。
# 任何临时故障（队列满 / 限流 / 5xx / 超时 / 预算耗尽 / 网络错误）都必须抛给上层，
# 否则关键帧被静默丢弃 → 出片人物场景全错（2026-11-28 实测 83 段事故）。
_REF_UNSUPPORTED_PATTERNS = (
    "unsupported parameter", "unknown parameter", "invalid parameter",
    "does not support image", "image not supported", "image_url not supported",
    "first_frame", "keyframe mode cannot", "reference image not supported",
    "不支持首帧", "不支持图片", "不支持参考图", "无效的首帧", "首帧参数",
    "不认识的参数", "未知参数",
)
_REF_TEMPORARY_PATTERNS = (
    "队列已满", "queue is full", "queue_full", "rate limit", "限流", "too many requests",
    "timeout", "timed out", "超时", "预算耗尽", "budget", "retry exhausted",
    "重试耗尽", "bad gateway", "service unavailable", "connection", "网络错误",
    "http 429", "http 500", "http 502", "http 503", "http 504", "quota", "配额",
)


def is_ref_unsupported_error(exc):
    """纯函数：这个异常是否「上游明确拒绝首帧入参」（而非临时故障）。

    临时故障优先判否 —— 宁可这次不回落、让整段失败交给上层重试，
    也不能把关键帧悄悄丢掉后出一部题材/人物全错的视频。
    """
    msg = str(exc or "").lower()
    if not msg:
        return False
    if any(p in msg for p in _REF_TEMPORARY_PATTERNS):
        return False
    if isinstance(exc, QuotaExhausted):
        return False
    return any(p in msg for p in _REF_UNSUPPORTED_PATTERNS)


# 鉴权失败（换 key 就能救）与「这条 key 没权限/已废」的判据。2026-12-16 实测：
# agnes 直连换成国内站 apihub.agnes-ai.cn 后，池里 3 把 key 有 1 把回 403，
# 旧代码一把 key 打到底 → 每段 1/3 概率整段失败，看着像「上游抽风」。
_AUTH_ERROR_PATTERNS = ("http 401", "http 403", "unauthorized", "forbidden",
                        "invalid api key", "invalid_api_key", "api key")


# 400 是否在说「网关不认识异步字段」。只有指向这些字段/未知参数时才摘字段重试；
# 上游业务 400（images 超限、参数不合法）必须原样上抛，不能被误诊。
_ASYNC_FIELD_400_PATTERNS = ("task_id", "sync_callback", "sync-callback", "async",
                             "unknown field", "unexpected keyword", "extra fields",
                             "additional properties", "not permitted")


def _is_async_field_400(msg):
    """纯函数：这个 400 的响应体是否指向异步字段/未知参数。"""
    m = str(msg or "").lower()
    return any(p in m for p in _ASYNC_FIELD_400_PATTERNS)


def is_auth_error(exc):
    """纯函数：这个异常是否「本次用的 key 被拒」（401/403），值得换池里另一把 key 重试。"""
    if isinstance(exc, QuotaExhausted):
        return False
    if isinstance(exc, urllib.error.HTTPError):
        # 直接拿状态码判，不看 reason 文案：503 的 reason 也可能写着 Forbidden。
        return exc.code in (401, 403)
    msg = str(exc or "").lower()
    if not msg:
        return False
    return any(p in msg for p in _AUTH_ERROR_PATTERNS)


def with_key_rotation(pool, fn, max_keys=3, tag="生成"):
    """用 key 池跑一次生成；只对 401/403（换 key 有意义）换下一把 key 重试。

    其它异常（队列满/限流/超时/入参被拒）原样抛出，绝不吞：旧版一把 key 打到底，
    池里混一把废 key 就会让整批产物按概率随机失败，日志只有一句 HTTP 403。
    """
    tried = []
    last = None
    while True:
        if not tried:
            key = pool.pick()
        else:
            key = pool.pick_excluding(tried)
            if not key:
                break
        tried.append(key)
        try:
            return fn(key)
        except Exception as e:
            last = e
            if not is_auth_error(e) or len(tried) >= max(1, max_keys):
                raise
            sys.stderr.write("  [warn] %s：key 被拒（%s），换池内下一把 key 重试\n"
                             % (tag, str(e)[:120]))
    if last is not None:
        raise last
    raise RuntimeError("%s 失败：key 池无可用 key" % tag)


def _remaining():
    if _st._DEADLINE is None:
        return float("inf")
    return _st._DEADLINE - _st.time.time()


def _budget_sleep(sec):
    """轮询等待也要扣预算；不够等就直接失败，别把整段时间烧光。"""
    rem = _remaining()
    if rem <= sec:
        raise RuntimeError("生成预算耗尽（还需等待 %ds，仅剩 %.0fs）" % (sec, max(0, rem)))
    _st.time.sleep(sec)


def _begin_poll_phase(sec=None):
    """已拿到任务号 → 进入「纯等出片」阶段，给一份独立于提交预算的收片预算。

    `--max-wait` 本来是防「在提交上把整段预算烧光、后面 fallback 全走不到」，
    但任务一旦被上游受理，成品就已经在路上了。此时再按提交预算掐断，等于
    网关出完、我们早已放弃：2026-12-10 事故——每段总预算 240s，而队列有积压时
    实测出片要 4~7 分钟，于是网关卡上一排「✓ 完成」，本地 0 个 mp4，全部记 △。

    调用点只放在「提交成功之后、轮询之前」，所以不会放宽提交阶段的快速失败：
    队满 503 依旧立刻抛错让上层重排/冷却，不在这里空睡。
    """
    try:
        n = int(sec if sec is not None else video_poll_wait())
    except (TypeError, ValueError):
        n = 0
    if n <= 0:
        return
    target = _st.time.time() + n
    if _st._DEADLINE is None or _st._DEADLINE < target:
        _st._DEADLINE = target
