#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""model_manifest.py —— 模型 profile 的声明式合同（机器可读的潜规则）。

背景：provider_gen.py 里散落着各家 API 的差异——agnes 参考图走 extra_body.image 且
最多 6 张、media-gateway 不发 Authorization、fal.ai 用 `Key ` 而非 `Bearer `、
seedance 走 /content/generation、响应字段各家不同……这些以前只写在 config 的 note
注释和 Python 分支里。本模块把它们升级成 profile.manifest 的声明段，让「接第 14 个
模型」尽量只改配置、不改代码。

设计原则（重要）：
  * **零行为变化**：manifest 缺失或字段缺省时，所有函数退回现有硬编码行为。
  * 纯标准库、纯函数，不读文件、不联网，可在 webapp / provider_gen / 单测里共用。
  * manifest 只声明「协议差异」，不负责选 provider 类（那仍在 build_provider 的 mapping）。

manifest 结构（apiVersion = shuohao/v1）：
{
  "apiVersion": "shuohao/v1",
  "auth": "bearer",                       # bearer | key | none
  "ref": {                                # 参考图输入合同
    "style": "extra_body",                # extra_body | top_image | comfyui | none
    "field": "extra_body.image",          # 点分路径（写入 payload 的位置）
    "max": 6,                             # 硬上限；null/缺省 = 不限
    "onOverflow": "truncateTail"          # truncateTail | reject
  },
  "delivery": "poll",                     # sync | poll | callback（仅文档/展示，不改调用路径）
  "response": {                           # 响应归一（点分路径，[] 表示取数组首个有效元素）
    "bytes": ["data[].b64_json", "data[].url", "saved[].local_url", "url", "saved[].local_path"],
    "taskId": ["id", "task_id"],
    "status": "status",
    "videos": ["video.url", "local_url", "file", "url"],
    "usage": "usage"
  }
}

用法：
  from model_manifest import manifest_for, auth_header, cap_refs, put_refs, get_path
  m = manifest_for(models_cfg, "agnes", "image")
  headers = auth_header(m, api_key)               # {"Authorization": "Bearer ..."}
  kept, dropped = cap_refs(m, refs_b64)           # 按 ref.max 截断
  put_refs(payload, m, kept)                      # 写进 extra_body.image
"""
from __future__ import annotations

import copy

API_VERSION = "shuohao/v1"
VALID_AUTH = ("bearer", "key", "none")
VALID_REF_STYLE = ("extra_body", "top_image", "comfyui", "none")
VALID_OVERFLOW = ("truncateTail", "reject")
VALID_DELIVERY = ("sync", "poll", "callback")

# 默认合同 = 现有硬编码行为。manifest 缺省时逐字等价老逻辑：
#   auth=bearer、ref=顶层 image 且不限制张数、响应按 data[].b64_json/data[].url 取图。
DEFAULT_MANIFEST = {
    "apiVersion": API_VERSION,
    "auth": "bearer",
    "ref": {"style": "top_image", "field": "image", "max": None, "onOverflow": "truncateTail"},
    "delivery": "poll",
    "response": {
        "bytes": ["data[].b64_json", "data[].url", "saved[].local_url", "url", "saved[].local_path"],
        "taskId": ["id", "task_id"],
        "status": "status",
        "videos": ["video.url", "local_url", "file", "url"],
        "usage": "usage",
    },
}


def _deep_merge(base, override):
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def manifest_for(models_cfg, profile_name, kind):
    """取 profile 的合同；未声明 / 非法字段一律回落默认，绝不因配置写错就打断出图。"""
    try:
        p = (models_cfg or {}).get("profiles", {}).get(profile_name) or {}
    except Exception:
        p = {}
    mf = p.get("manifest") or {}
    if not isinstance(mf, dict):
        mf = {}
    # manifest 可按类型细分（image / video / llm / tts），优先级高于顶层
    node = mf.get(kind) if isinstance(mf.get(kind), dict) else {}
    merged = _deep_merge(mf, node)
    out = _deep_merge(DEFAULT_MANIFEST, merged)
    out["apiVersion"] = API_VERSION  # 版本以代码为准，配置写错不影响调用
    return out


def validate_manifest(m):
    """返回问题列表；空列表 = 合同合法。用于配置页保存前校验与自测。"""
    errs = []
    if not isinstance(m, dict):
        return ["manifest 必须是对象"]
    auth = m.get("auth")
    if auth is not None and auth not in VALID_AUTH:
        errs.append("auth 只能是 %s" % "/".join(VALID_AUTH))
    ref = m.get("ref")
    if ref is not None and not isinstance(ref, dict):
        errs.append("ref 必须是对象")
    else:
        ref = ref or {}
        if ref.get("style") not in (None,) + VALID_REF_STYLE:
            errs.append("ref.style 只能是 %s" % "/".join(VALID_REF_STYLE))
        if ref.get("onOverflow") not in (None,) + VALID_OVERFLOW:
            errs.append("ref.onOverflow 只能是 %s" % "/".join(VALID_OVERFLOW))
        mx = ref.get("max")
        if mx is not None and (not isinstance(mx, int) or isinstance(mx, bool) or mx < 1):
            errs.append("ref.max 必须是正整数或 null")
        field = ref.get("field")
        if field is not None and (not isinstance(field, str) or not field.strip().replace("[0]", "")):
            errs.append("ref.field 必须是非空点分路径")
    dlv = m.get("delivery")
    if dlv is not None and dlv not in VALID_DELIVERY:
        errs.append("delivery 只能是 %s" % "/".join(VALID_DELIVERY))
    resp = m.get("response")
    if resp is not None:
        if not isinstance(resp, dict):
            errs.append("response 必须是对象")
        else:
            for k in ("bytes", "taskId", "videos", "usage"):
                v = resp.get(k)
                if v is None:
                    continue
                if not (isinstance(v, str) or
                        (isinstance(v, list) and all(isinstance(x, str) for x in v))):
                    errs.append("response.%s 必须是字符串或字符串数组" % k)
    return errs


def auth_header(m, key):
    """按 auth 声明生成鉴权头。none → 空 dict（本地网关 / ComfyUI 免 key）。"""
    auth = (m or {}).get("auth") or "bearer"
    if auth == "none" or not key:
        return {}
    if auth == "key":
        return {"Authorization": "Key " + str(key)}
    return {"Authorization": "Bearer " + str(key)}


def cap_refs(m, refs, model_id=""):
    """按 ref.max 截断，返回 (保留列表, 被截掉数量)。

    兼容旧行为：若 manifest 没写 max，且 model_id 名字含 agnes，仍按历史硬上限 6 截断
    （AgnesImageProvider 的 400 教训）。这样老配置不改也不会退化。
    onOverflow=reject 时超限抛 ValueError，交给调用方决定怎么报。
    """
    refs = refs or []
    mx = ((m or {}).get("ref") or {}).get("max")
    if mx is None and "agnes" in str(model_id or "").lower():
        mx = 6
    if not isinstance(mx, int) or mx < 1 or len(refs) <= mx:
        return refs, 0
    policy = ((m or {}).get("ref") or {}).get("onOverflow") or "truncateTail"
    if policy == "reject":
        raise ValueError("参考图 %d 张超过合同上限 %d 张" % (len(refs), mx))
    return refs[:mx], len(refs) - mx


def set_path(obj, dotted, value):
    """把 value 写进 dict 的点分路径；长度 1 的[]按数组写（如 saved[].local_path）。"""
    parts = [p for p in str(dotted or "").split(".") if p]
    if not parts:
        return obj
    cur = obj
    for p in parts[:-1]:
        cur = cur.setdefault(p, {})
    last = parts[-1]
    if last.endswith("[]"):
        key = last[:-2]
        arr = cur.setdefault(key, [])
        if isinstance(arr, list):
            arr.append(value)
    else:
        cur[last] = value
    return obj


def put_refs(payload, m, refs):
    """把参考图写进合同声明的位置（agnes=extra_body.image，其余=image）。"""
    if not refs:
        return payload
    style = ((m or {}).get("ref") or {}).get("style")
    field = ((m or {}).get("ref") or {}).get("field")
    if style == "none":
        return payload
    if not field:
        field = "extra_body.image" if style == "extra_body" else "image"
    return set_path(payload, field, list(refs))


def get_path(obj, expr):
    """从响应里按点分路径取值；`[]` 表示取数组第一个非空元素。找不到返回 None。

    例：get_path(resp, "data[].b64_json") 等价于 resp["data"][0]["b64_json"]（首个有效）。
    """
    cur = obj
    for part in str(expr or "").split("."):
        if not part:
            continue
        is_arr = part.endswith("[]")
        key = part[:-2] if is_arr else part
        if not isinstance(cur, dict) or key not in cur:
            return None
        cur = cur[key]
        if is_arr:
            if not isinstance(cur, list):
                return None
            cur = next((x for x in cur if x not in (None, "", {}, [])), None)
            if cur is None:
                return None
    return cur


def normalize_response(kind, resp, m, first=True):
    """把各家响应压成统一视图：{bytes,taskId,status,videos,usage}。
    缺失字段为 None；`first=True` 时数组型字段取首个命中值。
    """
    r = (m or {}).get("response") or {}
    out = {"bytes": None, "taskId": None, "status": None, "videos": None, "usage": None}
    for key in out:
        exprs = r.get(key)
        if not exprs:
            continue
        if isinstance(exprs, str):
            exprs = [exprs]
        for e in exprs:
            v = get_path(resp, e)
            if v not in (None, "", {}, []):
                out[key] = v[0] if (first and isinstance(v, list) and key != "bytes") else v
                break
    return out


# ── profile → 底层 engine 族（提示词协议与 provider 适配共用同一口径）─────
# 背景：老 profile（agnes/seedance/ark/minimax_h3…）没有显式 provider 字段，
# 以前靠 profile 名兜底；用户新建自定义名（如 my-h3）时会双双回落到 agnes，
# 导致「选了 H3 却发 agnes 提示词 + agnes provider」。这里统一按 provider > 名字
# > model_id 关键词 的顺序判定，board 与 provider_gen 共用，避免两处口径漂移。
#
# 只列「能唯一指向某引擎」的关键词，顺序即优先级；ark 的 doubao-seedance 要先判
# ark（火山），否则会被 seedance 关键词抢走（seedance 族走 fal.ai，协议不同）。
_ENGINE_ID_HINTS = (
    ("minimax", "minimax_h3"), ("h3", "minimax_h3"),
    ("doubao", "ark"), ("volces", "ark"), ("ark-", "ark"),
    ("seedance", "seedance"), ("fal.ai", "seedance"), ("fal.run", "seedance"),
    ("agnes", "agnes"),
)
_KNOWN_ENGINES = frozenset({
    "agnes", "openai", "ark", "volc", "seedance", "minimax_h3",
    "media-gateway", "comfyui_local", "tts",
})


def _norm_engine(value):
    v = str(value or "").strip().lower()
    return {"volc": "ark"}.get(v, v) or ""


def resolve_engine_family(profile_name, models_cfg=None, kind="video"):
    """解析 profile 实际使用的底层引擎族名。

    判定顺序（任一命中即返回）：
      1. profile.provider 显式声明（新建 profile / 配置页写入）；
      2. profile 名本身就是已知引擎（老配置 agnes/seedance/ark/minimax_h3… 靠这条）；
      3. kind 对应的 model_id / api_base 里含引擎关键词（自定义名如 my-h3）。

    对既有内置 profile 逐字等价旧行为；只在 provider 缺失且名字不认识时才靠
    model_id 推断。返回小写族名，识别不出时返回原 profile 名（让旧 fallback 生效）。
    """
    name = str(profile_name or "").strip().lower()
    try:
        p = ((models_cfg or {}).get("profiles") or {}).get(profile_name) or {}
    except Exception:
        p = {}
    # 1) 显式 provider
    explicit = _norm_engine(p.get("provider"))
    if explicit in _KNOWN_ENGINES:
        return explicit
    # 2) profile 名即引擎
    if name in _KNOWN_ENGINES:
        return _norm_engine(name)
    # 3) model_id / api_base 关键词
    mc = p.get(kind) or {}
    signals = " ".join(str(x or "") for x in (
        mc.get("model_id") if isinstance(mc, dict) else "", p.get("api_base", ""))).lower()
    for kw, fam in _ENGINE_ID_HINTS:
        if kw in signals:
            return fam
    return name
