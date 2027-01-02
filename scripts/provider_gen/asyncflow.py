#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P188 从 provider_gen.py 拆出的异步出图/出视频：202 提交、网关回调、任务轮询、P10 多基址、异步载荷字段

拆出原因：provider_gen.py 到 2678 行、94 个顶层符号、69 个函数，最大函数 main 313 行；
出图/出视频八种 provider、异步回调、key 池、错误分类、ComfyUI 工作流全挤在一个文件里，
加一个 provider 就要在 2600 行里找落点。按函数级依赖图切成 11 块（组级 DAG 无环，
ORDER：state → asyncflow → errors → keypool → httpc → imageprov → comfy → videoprov
→ factory → artgen → cli），本文件是 asyncflow 块。函数体与原文件逐字一致，只是搬了位置。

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

def configure_async(callback_base="", key="", run_id="", async_dir="", mode="auto",
                    max_sync_seconds=0):
    """供其它出图脚本（⑥ studio_tenview / ⑧ agnes_keyframes）复用的异步开关。

    **参数可全部省略，回落到环境变量**——这是关键：⑥ 的调用链是
    pipeline_steps → character-refs.mjs → studio_tenview.py，中间隔着 node，
    逐个透传 CLI 参数要改 mjs；而 env 是自然继承的，一行都不用碰 node 层：

        SHUOHAO_IMG_CB_URL   回调地址
        SHUOHAO_IMG_CB_KEY   签名密钥
        SHUOHAO_IMG_RUN_ID   run id（拼 task_id）
        SHUOHAO_IMG_ASYNC_DIR 异步记录目录

    参数不全时**不启用**并返回 False（payload 一字不改）；启用返回 True。
    """
    cb = (callback_base or os.environ.get("SHUOHAO_IMG_CB_URL") or "").strip()
    rid = (run_id or os.environ.get("SHUOHAO_IMG_RUN_ID") or "").strip()
    k = (key or os.environ.get("SHUOHAO_IMG_CB_KEY") or "").strip()
    adir = (async_dir or os.environ.get("SHUOHAO_IMG_ASYNC_DIR") or "").strip()
    if not (cb and rid and k):
        _st._ASYNC_CFG = None
        return False
    _st._ASYNC_CFG = {
        "callback_base": cb, "key": k, "run_id": rid,
        "dir": adir, "mode": mode or "auto",
        "max_sync_seconds": int(max_sync_seconds or 0),
    }
    return True


def async_asset(asset_id, kind="", dest=""):
    """标出「当前这张图」的身份与最终落盘路径（回调据此直写目标文件）。

    dest 必须是**绝对路径**且在 run 目录内：回调端只做「写这个文件」，
    不再猜 scene-props/ —— 这样同一套回调能同时服务场景/道具、③十视图单格、⑧关键帧。
    """
    _st._ASYNC_ASSET.update({"id": str(asset_id or ""), "kind": str(kind or ""),
                         "dest": str(dest or "")})


def async_task_id():
    """当前图的幂等键 `<run_id>@<asset_id>`；未启用/未登记时返回空串。"""
    if not _st._ASYNC_CFG:
        return ""
    aid = (_st._ASYNC_ASSET.get("id") or "").strip()
    if not aid:
        return ""
    return "%s@%s" % (_st._ASYNC_CFG["run_id"], aid)


def video_post_timeout():
    """视频提交的 HTTP 超时（P11 §2.4 / §7：提交阶段会被上游排队拖长，建议 ≥300s）。

    客户端提前断开**不会**取消网关侧提交，但我们会拿不到 `id`、连异步记录都写不出来，
    结果只能空等回调。所以宁可多等：默认 300s，`SHUOHAO_VIDEO_POST_TIMEOUT` 可调。
    实际生效值还会被 `_http` 用 `_remaining()`（--max-wait 预算）夹住。
    """
    try:
        n = int(str(os.environ.get("SHUOHAO_VIDEO_POST_TIMEOUT") or "").strip())
        if n > 0:
            return n
    except Exception:
        pass
    return 300


def video_task_wait():
    """告诉 8799「这个任务我愿意等多久」(秒)，网关据此判定任务超时。

    网关全局 `task_max_wait_sec` 是 900s，而这里收片只轮询 100×8s ≈ 800s：网关比我们
    多等两分钟，等于出一段没人接的片子。给 780 让它略早收手 —— 失败由网关明确回报
    （status=failed + 原因），而不是我们这边先超时、把任务丢在网关后台。
    `SHUOHAO_VIDEO_TASK_WAIT` 可调；只对 8799 传，直连上游不认这个字段。
    """
    try:
        n = int(str(os.environ.get("SHUOHAO_VIDEO_TASK_WAIT") or "").strip())
        if n > 0:
            return n
    except Exception:
        pass
    return 780



def video_poll_wait():
    """已提交后的收片预算（秒）。默认 900，`SHUOHAO_VIDEO_POLL_WAIT` 可调。

    与网关 `task_max_wait_sec=900` 对齐：实测 agnes 视频在队列积压时排队 4~7 分钟
    才出片（2026-12-10），旧的 240s 总预算必然在半路掐断，成品白白丢在网关侧。
    """
    try:
        n = int(str(os.environ.get("SHUOHAO_VIDEO_POLL_WAIT") or "").strip())
        if n > 0:
            return n
    except Exception:
        pass
    return 900



class AsyncSubmitted(Exception):
    """网关回了 202：图还在排队，稍后由网关回调落盘。**不是失败**，
    不能被故障转移链当成「这个模型挂了」而切下一个模型。"""

    def __init__(self, task_id, poll_url="", eta=0, raw=None, gw_base=""):
        self.task_id = task_id
        self.poll_url = poll_url
        self.eta = eta
        self.raw = raw or {}
        # 网关基址：回调丢失时用 poll_url 兜底拉结果（契约 §2.5「GET /v1/tasks/<id>」）
        self.gw_base = gw_base
        super().__init__("已提交异步生成 task_id=%s eta=%ss" % (task_id, eta))


def _gw_base_of(url):
    """从出图 URL 反推网关基址：.../v1/images/generations → ...（契约的 poll_url 以 /v1/ 起头）。"""
    try:
        s = str(url or "")
        i = s.find("/v1/")
        if i > 0:
            return s[:i]
        from urllib.parse import urlsplit
        sp = urlsplit(s)
        return "%s://%s" % (sp.scheme, sp.netloc) if sp.scheme else ""
    except Exception:
        return ""


def _async_token(key, task_id):
    import hashlib as _hl
    import hmac as _hm
    return _hm.new(str(key).encode("utf-8"), str(task_id).encode("utf-8"),
                   _hl.sha256).hexdigest()


def _p10_gateway_bases():
    """允许接 P10 异步字段的基址：config/models.json 里 media-gateway 的出图入口。

    直连上游（apihub.agnes-ai.com / api.openai.com / ark）**不支持**回调契约：
    它们会忽略 task_id/sync_callback_url，永远不会 POST 回来。若只凭 URL 含
    "/images" 就加字段，⑥⑧ 的 failover 链切到直连 agnes 时会白写一条 submitted
    记录，收口阶段空等满预算。所以白名单只认配置里的本地媒体网关。
    """
    if _st._P10_BASES is not None:
        return _st._P10_BASES
    bases = set()
    try:
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        m = json.load(open(os.path.join(root, "config", "models.json"), encoding="utf-8"))
        for name, pr in (m.get("profiles") or {}).items():
            if name == "media-gateway-image" or "media-gateway" in str(pr.get("provider") or ""):
                b = str(pr.get("api_base") or (pr.get("image") or {}).get("api_base") or "").rstrip("/")
                if b:
                    bases.add(b)
    except Exception:
        pass
    _st._P10_BASES = bases
    return bases


def async_allowed_for_url(url):
    """该 URL 是否走 P10 异步契约。未启用回调或直连上游 → False（payload 一字不改）。

    除配置白名单外也放行本机回环端口：网关可能改端口（自测就用临时端口），
    而所有直连上游都是公网域名，不会被这条误伤。

    2026-11-26 起同时覆盖视频：网关 8799 侧「收字段 + 终态推送」已就绪，
    视频改走「提交即释放、回调落盘」，不再用一条连接死等 5~10 分钟。
    直连 agnes/openai/ark 视频端点仍被白名单挡在外面（它们不支持回调契约）。
    """
    if not _st._ASYNC_CFG:
        return False
    u = str(url or "").rstrip("/")
    # ComfyUI /prompt、LLM /chat 等绝不能被误判
    if "/images" not in u and "/videos" not in u:
        return False
    if any(u == b or u.startswith(b + "/") for b in _p10_gateway_bases()):
        return True
    try:
        return (urllib.parse.urlsplit(u).hostname or "").lower() in ("127.0.0.1", "localhost", "::1")
    except Exception:
        return False


def _async_payload_fields(for_video=False):
    """给请求体补上异步契约字段；未启用异步时返回空 dict（payload 一字不改）。

    **视频不发 `mode`**：8799 的 `normalize_video_params()` 里 `mode` 是「上游视频模式」
    （text/keyframe/reference），与 P10 契约里 `mode`（auto/sync/async）**同名不同义**。
    而且那个函数只要看到显式 `mode` 就走「只设 mode、不搬运 image」的分支 —— 我们
    `MediaGatewayVideoProvider` 正是为此刻意不传 mode（靠 `image` 在场自动推断）。
    升级过的网关会先 `strip_fields` 把 mode 剥掉、侥幸不冲突；但网关一旦回滚/未升级，
    我们注入的 `mode: "async"` 会被归一化成 `text` → **首帧 image 被丢弃、图生视频
    静默退化成文生视频**（⑨ 用 QC 通过帧当首帧等于白做）。
    视频网关其实**完全不读** `cb["mode"]`（202 只由 `sync_budget_sec` 决定），
    所以这个字段对视频零收益、只有风险 —— 直接不发。
    """
    if not _st._ASYNC_CFG or _st._ASYNC_CFG.get("disabled"):
        return {}
    aid = (_st._ASYNC_ASSET.get("id") or "").strip()
    if not aid:
        return {}
    task_id = "%s@%s" % (_st._ASYNC_CFG["run_id"], aid)
    out = {
        "task_id": task_id,
        "sync_callback_url": _st._ASYNC_CFG["callback_base"],
        "sync_callback_token": _async_token(_st._ASYNC_CFG["key"], task_id),
    }
    if not for_video:
        out["mode"] = _st._ASYNC_CFG.get("mode") or "auto"
    else:
        # P11（网关 docs/P11-VIDEO-SYNC-ASYNC.md §3.1）：视频的投递模式**必须**走
        # `delivery`（auto/sync/async），`mode` 是生成模式（text/keyframe/reference）。
        # 老网关不认 delivery 时会忽略它，此时靠下面 payload 里的 `wait=1` 保底快速返回。
        _d = str(_st._ASYNC_CFG.get("mode") or "async").strip().lower()
        out["delivery"] = _d if _d in ("auto", "sync", "async") else "async"
    try:
        mss = int(_st._ASYNC_CFG.get("max_sync_seconds") or 0)
    except Exception:
        mss = 0
    if mss > 0:
        out["max_sync_seconds"] = mss
    return out


def _async_check(resp, gw_base=""):
    """识别网关的 202/queued 响应 → 抛 AsyncSubmitted 让上层登记后继续下一张。"""
    if not _st._ASYNC_CFG or not isinstance(resp, dict):
        return
    obj = str(resp.get("object") or "")
    poll = resp.get("poll_url") or ""
    st = str(resp.get("status") or "").lower()
    if poll or obj.endswith(".task") or (obj.startswith("image.task")):
        # task_id 必须用**我方生成**的 <run_id>@<asset_id>：网关回包里的 id 是它自己的
        # 内部编号（img_xxx/shot-042），拿它当 task_id 会让回调无法路由回本 run。
        aid = (_st._ASYNC_ASSET.get("id") or "").strip()
        tid = ("%s@%s" % (_st._ASYNC_CFG["run_id"], aid)) if aid else ""
        if not tid:
            tid = str(resp.get("task_id") or resp.get("id") or "").strip()
        raise AsyncSubmitted(tid, poll, resp.get("eta_seconds") or 0, resp, gw_base)
    if st in ("queued", "pending", "running") and "task" in obj:
        aid = (_st._ASYNC_ASSET.get("id") or "").strip()
        tid = ("%s@%s" % (_st._ASYNC_CFG["run_id"], aid)) if aid else str(resp.get("id") or "")
        raise AsyncSubmitted(tid, poll, resp.get("eta_seconds") or 0, resp, gw_base)


def _async_record_submitted(err):
    """把已提交的异步任务落一条记录，供 pipeline_steps 轮询、8765 回调改终态。"""
    import time as _t
    d = _st._ASYNC_CFG.get("dir") if _st._ASYNC_CFG else None
    if not d:
        return None
    aid = (_st._ASYNC_ASSET.get("id") or "").strip()
    rec = {
        "task_id": err.task_id,
        "run_id": _st._ASYNC_CFG["run_id"],
        "asset_id": aid,
        "kind": _st._ASYNC_ASSET.get("kind") or "",
        "dest": _st._ASYNC_ASSET.get("dest") or "",
        "status": "submitted",
        "submitted_at": _t.time(),
        "eta_seconds": err.eta,
        "poll_url": err.poll_url,
        # P11 §6/§7：`/v1/tasks/<task_id>` 按我方 id 索引，网关重启把 vt_xxx 弄丢
        # （原生 poll_url 404）时还能靠它把成品捞回来，24h 内有效。
        "task_url": str((err.raw or {}).get("task_url") or ""),
        "delivery": str((err.raw or {}).get("delivery") or ""),
        "gw_base": getattr(err, "gw_base", "") or "",
        "source": "provider_gen",
    }
    try:
        os.makedirs(d, exist_ok=True)
        safe = str(err.task_id).replace("/", "_").replace("\\", "_")
        p = os.path.join(d, "%s.json" % safe)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(rec, f, ensure_ascii=False, indent=2)
        os.replace(tmp, p)
        return p
    except Exception as e:
        sys.stderr.write("  [warn] 异步记录落盘失败：%s\n" % e)
        return None
