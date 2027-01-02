#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P188 从 provider_gen.py 拆出的HTTP 出海面：_http（重试/超时/熔断/记账都在里面）、下载、图片字节提取、缓存绕过

拆出原因：provider_gen.py 到 2678 行、94 个顶层符号、69 个函数，最大函数 main 313 行；
出图/出视频八种 provider、异步回调、key 池、错误分类、ComfyUI 工作流全挤在一个文件里，
加一个 provider 就要在 2600 行里找落点。按函数级依赖图切成 11 块（组级 DAG 无环，
ORDER：state → asyncflow → errors → keypool → httpc → imageprov → comfy → videoprov
→ factory → artgen → cli），本文件是 httpc 块。函数体与原文件逐字一致，只是搬了位置。

依赖 `state`、`errors`、`asyncflow`、`keypool`。对外统一由 provider_gen/__init__.py 门面 re-export，`import provider_gen` 一行不用改。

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
from .errors import (  # noqa: F401  P188 拆分后按依赖图引用
    NON_RETRYABLE_429,
    QuotaExhausted,
    _child_breaker,
    _child_fp,
    _child_journal,
    _child_scope,
    _is_async_field_400,
    _remaining,
)
from .asyncflow import (  # noqa: F401  P188 拆分后按依赖图引用
    AsyncSubmitted,
    _async_check,
    _async_payload_fields,
    _async_token,
    _gw_base_of,
    async_allowed_for_url,
)
from .keypool import (  # noqa: F401  P188 拆分后按依赖图引用
    KeyPool,
)

# ── usage 记账（P0-3）───────────────────────────────
# 落盘路径由 webapp 经 env SHUOHAO_USAGE_STATE 注入（=<run>/.usage.jsonl）。
# 未注入（CLI 直跑）或记账失败一律 no-op，绝不影响出图/视频。
try:
    from usage_ledger import note_usage as _note_usage
except Exception:                      # pragma: no cover - 极端环境兜底
    _note_usage = None


# ── HTTP 工具 ────────────────────────────────────────
def _http(method, url, payload=None, headers=None, timeout=300, tries=4, queue_fail_fast=False):
    import ssl
    last = None
    # 异步契约：只在「启用了回调 + 图片端点」时给请求体补字段，其它路径零扰动。
    # 网关尚未升级到新契约时可能因多出的字段回 400 —— 下面 400 分支会自动摘字段重试，
    # 保证「网关没升级 = 退回纯同步」，绝不会因为这次改造把 ④b 弄挂。
    _payload_async = None
    if payload is not None and async_allowed_for_url(url):
        # 视频不发 mode：网关侧 mode 是上游模式（text/keyframe/reference），
        # 注入 "async" 会在网关切 mode 后把 image 丢掉（详见 _async_payload_fields）。
        _extra = _async_payload_fields(for_video=("/videos" in str(url)))
        if _extra:
            _payload_async = dict(payload)
            _payload_async.update(_extra)
    _async_on = _payload_async is not None
    _tid_conflicted = False          # 409 只换一次 id，避免无限重提
    # P1：从请求头反推本次请求用的真实上游 key。免 key 网关不带 Authorization →
    # 反推出空串 → 记账全部跳过（「只记直连、经网关不记」，零调用点改动）。
    _key = key_from_headers(headers)
    # P72：本进程这一域的闸。开着就直接失败，别再把 4 次退避空烧掉。
    _cbs = _child_breaker(url)
    _cscope = _child_scope(url)
    _chost = urllib.parse.urlparse(url).netloc
    for i in range(tries):
        if _cbs is not None and _cbs.is_host_open(_chost):
            _open_fps = [f for f in _cbs.open_fps() if _cbs.host_of(f) == _cbs.norm_host(_chost)]
            _cbs.block()
            _child_journal(_cscope, fp=(_open_fps[0] if _open_fps else ""), host=_chost,
                           count=0, skipped=1, opened=True, note="已开闸，直接失败不再重试")
            raise RuntimeError("同因熔断：%s 已开闸，本次不再发起请求（%s）"
                               % (_chost, (_open_fps[0] if _open_fps else "同因失败")))
        _eff_payload = _payload_async if _async_on else payload
        rem = _remaining()
        if rem <= 0:
            raise RuntimeError("生成预算耗尽（max-wait），停止重试")
        # 单次请求也受预算约束，避免 urlopen 自己挂满 300s 把 fallback 机会吃光
        req_timeout = max(1, min(timeout, rem))
        data = json.dumps(_eff_payload).encode("utf-8") if _eff_payload is not None else None
        req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
        try:
            with urllib.request.urlopen(req, timeout=req_timeout) as resp:
                raw = resp.read()
                # 成功即清零该 key 的失败计数 / 冷却（网络抖动不误伤）
                if _key:
                    KeyPool.note_success(_key)
                # P72：成功就把这台主机上的闸复位（只复位这台，别的主机照旧）
                if _cbs is not None:
                    _cbs.feed(True, host=_chost)
                try:
                    parsed = json.loads(raw.decode("utf-8"))
                except Exception:
                    return {"_raw": raw}
                if async_allowed_for_url(url):
                    _async_check(parsed, _gw_base_of(url))   # 202/queued → 抛 AsyncSubmitted
                # P0-3 usage 记账：成功响应抽 token 数落账本。缺 usage/记账失败全静默。
                if _note_usage is not None and isinstance(parsed, dict):
                    try:
                        _kind = "video" if "/videos" in str(url) else "image"
                        _model = str((payload or {}).get("model") or "") if isinstance(payload, dict) else ""
                        _note_usage(parsed, model=_model, kind=_kind)
                    except Exception:
                        pass
                return parsed
        except AsyncSubmitted:
            # 202 是在 `with urlopen` 的 try 块里抛出来的，若不在这里先接管，
            # 会被下面的 `except Exception` 当成网络抖动 → 重试 4 次 → 「HTTP 重试耗尽」，
            # 异步受理就被彻底吞掉（selftest 实测过这条）。
            raise
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            last = "HTTP %s: %s" % (e.code, body[:300])
            etype = ""
            retry_after = 0
            try:
                err = json.loads(body).get("error") or {}
                etype = str(err.get("type") or "")
                retry_after = int(err.get("retry_after_sec") or 0)
            except Exception:
                pass
            # P1：先按 HTTP 状态记账（在退避/抛异常之前，保证每次失败都被看到）
            if _key:
                _kind, _cd = classify_http(e.code, etype, retry_after)
                KeyPool.note_fail(_key, _kind, _cd)
            # 网关在「配额耗尽 / 无可用上游」时返回的 429 是终态，退避重试只会白等；
            # 立即抛专用异常，让故障转移链切到下一个模型（或让上层熔断）。
            if e.code == 429 and etype in NON_RETRYABLE_429:
                raise QuotaExhausted(last)
            # 400 + 本次带了异步字段 → 极可能是网关还不认识这几个字段（契约未部署）。
            # 立刻摘字段原样重试一次，并全局关闭本次进程的异步（后续图直接走同步）：
            # 宁可退回旧行为，也不能让 ④b 因为「网关没升级」整批失败。
            # 【必须判 body】2026-12-17 实测：网关把上游 400（images 超 5 张）原样包成
            # `HTTP 400` 返回，旧逻辑只要「400 + 异步开」就摘字段重试并关掉整进程异步，
            # 把「参考图超限」误诊成「网关不认异步字段」，还多打一次必败的请求。
            if e.code == 400 and _async_on and _is_async_field_400(last):
                _async_on = False
                if _st._ASYNC_CFG is not None:
                    _st._ASYNC_CFG["disabled"] = True   # 本进程后续图全部改走纯同步
                sys.stderr.write("  [warn] 网关对异步字段回 400，已摘除 task_id/sync_callback_url "
                                 "等字段改走纯同步（本次进程不再启用异步兜底）：%s\n" % last[:200])
                continue
            # P11 §4.4：409 task_id_conflict = 同一个 task_id 换了参数。最常见场景是
            # 「改过分镜/提示词后，在**同一个 run** 里重跑 ⑨」——task_id 是
            # <run_id>@<segment>，没变，但 prompt 变了 → 网关拒绝。
            # 契约要求「换了输入就换 id」（§7），这里自动加一次性后缀重提；
            # token 必须按新 id 重签（token = HMAC(key, task_id)），否则回调会被 401。
            if (e.code == 409 and _async_on and "/videos" in str(url) and _payload_async
                    and not _tid_conflicted):
                _tid_conflicted = True
                _old = str(_payload_async.get("task_id") or "")
                _new = "%s~r%d" % (_old, int(_st.time.time()) % 100000)
                _payload_async["task_id"] = _new
                if _st._ASYNC_CFG and _st._ASYNC_CFG.get("key"):
                    _payload_async["sync_callback_token"] = _async_token(_st._ASYNC_CFG["key"], _new)
                sys.stderr.write("  [warn] task_id 冲突（同 run 改过参数），改用 %s 重提\n" % _new)
                continue
            if e.code in (429, 503):
                # 调用方自己管「等队列」节奏时不在这里退避：AgnesVideoProvider 的
                # _submit_video 用独立预算反复重提，内部 4 次退避只是白烧 150s。
                if queue_fail_fast and ("video_queue_full" in body or "queue is full" in body):
                    raise RuntimeError("视频队列满(503)：%s" % last[:200])
                # 【视频异步：队满立刻失败，不在本地空等】
                # 8799 的 503 是「上游视频队列已满，N 秒后再试」，等待只会在本进程里
                # 白睡 30~150s × 10 段（正是旧 bug 的另一种形态）。异步模式下没有
                # 「已提交」可言，直接抛出带 retry_after 的错误，让 ⑨ 快速跳过本段，
                # 队列腾出空间后由用户/下一轮重跑补上。
                if _async_on and "/videos" in str(url):
                    raise RuntimeError("上游视频队列已满（建议 %ss 后重试）：%s"
                                       % (retry_after or 30, last[:160]))
                wait = min(15 * (i + 1), 150)
                # 网关会在 503 里给出精确的 key 冷却剩余（retry_after_sec）。
                # 服务端已明确说「1s 后再来」时别按 15s 退避下限硬等；
                # 说「冷却 120s」时也别 15s 就去撞墙。以服务端值为准，封顶 150s。
                if retry_after > 0:
                    wait = min(retry_after, 150)
                if wait >= _remaining():
                    raise RuntimeError("需等待 %ds 才能重试，预算仅剩 %.0fs，停止等待"
                                       % (wait, max(0, _remaining())))
                # P72：先喂闸再睡。同一台主机第 N 次同因失败 → 不睡了，直接失败，
                # 让上层切下一个模型 / 让父进程按段失败处理（这正是"省下来的那 45s"）。
                if _cbs is not None:
                    _tripped = _cbs.feed(False, last, host=_chost)
                    _child_journal(_cscope, fp=_child_fp(last, _chost), host=_chost,
                                   count=1, opened=bool(_tripped),
                                   note="HTTP %s 第 %d 次" % (e.code, i + 1))
                    if _tripped:
                        raise RuntimeError("同因熔断：%s 连续 %d 次 HTTP %s，本次不再重试"
                                           % (_chost, i + 1, e.code))
                sys.stderr.write("  限流 %s，%ds 后重试(%d/%d)\n" % (e.code, wait, i + 1, tries))
                _st.time.sleep(wait)
                continue
            # 终态失败（4xx / 非重试类）：不重试，但要让父进程的健康表看见。
            _child_journal(_cscope, fp=_child_fp(last, _chost), host=_chost, count=1,
                           note="HTTP %s 终态，未重试" % e.code)
            raise
        except Exception as e:
            last = str(e)
            # P1：网络层异常（超时 / 连接失败）也记账，走连败阈值
            if _key and not isinstance(e, urllib.error.HTTPError):
                _kind, _cd = classify_http(None)
                KeyPool.note_fail(_key, _kind, _cd)
            w = 8 * (i + 1)
            if w >= _remaining():
                raise RuntimeError("网络错误后需等待 %ds，预算不足：%s" % (w, last))
            # P72：网络层同因失败也喂闸（"这台主机连不上"和"这台主机 503"是两件事，
            # 指纹不同，所以各自成桶）。
            if _cbs is not None:
                _tripped = _cbs.feed(False, last, host=_chost)
                _child_journal(_cscope, fp=_child_fp(last, _chost), host=_chost,
                               count=1, opened=bool(_tripped),
                               note="网络错误第 %d 次" % (i + 1))
                if _tripped:
                    raise RuntimeError("同因熔断：%s 连续 %d 次网络错误，本次不再重试：%s"
                                       % (_chost, i + 1, last[:160]))
            _st.time.sleep(w)
    raise RuntimeError("HTTP 重试耗尽: %s" % last)


def _download(url, headers, timeout=600):
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _extract_image_bytes(resp, headers):
    """从生成响应里取出图片字节，所有候选来源逐一兜底，任一失败不再直接抛错。

    8798 会把上游图片落盘，并同时返回 data[].url、saved[].local_path、
    saved[].local_url。旧版只试 data[0].url 一次就抛异常 —— 而网关拼 local_url
    时依赖 CFG['host']（comfyui 分支的默认值曾写成 ``127.0.0.`` 少一位），
    host 配错就会让整帧生成失败。现在按「内联 → 各 URL → 本地路径」逐项尝试：

      b64_json → data[].url → saved[].local_url → 顶层 url → saved[].local_path

    网关与本项目同机时 local_path 可直接读；跨机部署时它是相对网关 cwd 的路径，
    读不到也无妨（前面的 URL 已经成功）。直连 agnes / openai / ark 的响应没有
    saved 字段，成功路径与旧版逐字一致。
    """
    resp = resp or {}
    items = [x for x in (resp.get("data") or []) if isinstance(x, dict)]
    saved = [s for s in (resp.get("saved") or [])
             if isinstance(s, dict) and s.get("ok") is not False]
    errs = []

    for it in items:
        if it.get("b64_json"):
            return base64.b64decode(it["b64_json"])

    urls = []
    for it in items:
        if it.get("url"):
            urls.append(it["url"])
    for s in saved:
        if s.get("local_url") and s["local_url"] not in urls:
            urls.append(s["local_url"])
    if resp.get("url") and resp["url"] not in urls:
        urls.append(resp["url"])
    for u in urls:
        try:
            data = _download(u, headers)
            if data:
                return data
        except Exception as e:
            errs.append("%s -> %s" % (str(u)[:120], str(e)[:100]))

    for s in saved:
        lp = s.get("local_path")
        if not lp:
            continue
        try:
            fp = Path(lp)
            if fp.exists():
                data = fp.read_bytes()
                if data:
                    return data
        except Exception as e:
            errs.append("%s -> %s" % (str(lp)[:120], str(e)[:100]))

    raise RuntimeError("图片接口返回无图像%s: %s" % (
        ("（候选均失败：%s）" % "; ".join(errs[:3])) if errs else "",
        json.dumps(resp, ensure_ascii=False)[:300]))


# ── 网关响应缓存绕过（单项重出专用）────────────────────────────────
# 现象：关键帧「重出」点了没反应、网关监控无调用记录、图片不换。
# 根因：本地图片网关（8765 之外的 8798 enhanced-gateway）对 openai 请求按
#   sha256(model + prompt + temperature + top_p + n + size + ...) 做响应缓存，
#   命中即短路、不转发上游。重出时 prompt 一字不变 → 永远命中旧图。
#   （分镜里两个镜头若 frame/shot 完全相同，正常出图也会撞成同一张图。）
# 抓点：网关缓存 key 纳入 temperature，但网关组装上游 fwd 时**不透传** temperature
#   （image-gateway.py 的 fwd 只带 prompt/n/size/seed/img2img 等），因此给请求加一个
#   变化的 temperature 既能强制 cache miss，又不改变 agnes 实际收到的出图语义。
# 用法：调用方（agnes_keyframes.py 的 --force 重出）设置环境变量
#   SHUOHAO_IMG_CACHE_SALT 为一个随机串；本函数把它稳定映射成 (0.01,0.99) 的小数。
#   不设该变量时返回 None → payload 不变 → 正常出图继续吃缓存（省额度），零副作用。
def _gw_cache_buster_temperature():
    salt = os.environ.get("SHUOHAO_IMG_CACHE_SALT") or ""
    if not salt:
        return None
    import hashlib as _hl
    # 保留 6 位小数、避开 0/1 端点；不同 salt → 不同值 → 不同缓存 key
    return round(0.01 + (int(_hl.md5(salt.encode("utf-8")).hexdigest(), 16) % 980000) / 1000000.0, 6)
