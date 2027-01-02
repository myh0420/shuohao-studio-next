#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P188 从 provider_gen.py 拆出的图片 provider：基类与 agnes / openai / ark / media-gateway 四个实现

拆出原因：provider_gen.py 到 2678 行、94 个顶层符号、69 个函数，最大函数 main 313 行；
出图/出视频八种 provider、异步回调、key 池、错误分类、ComfyUI 工作流全挤在一个文件里，
加一个 provider 就要在 2600 行里找落点。按函数级依赖图切成 11 块（组级 DAG 无环，
ORDER：state → asyncflow → errors → keypool → httpc → imageprov → comfy → videoprov
→ factory → artgen → cli），本文件是 imageprov 块。函数体与原文件逐字一致，只是搬了位置。

依赖 `errors`、`httpc`。对外统一由 provider_gen/__init__.py 门面 re-export，`import provider_gen` 一行不用改。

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
from . import httpc as _httpm  # noqa: F401  P188 出海面：_http 只此一份
from .errors import (  # noqa: F401  P188 拆分后按依赖图引用
    with_key_rotation,
)
from .httpc import (  # noqa: F401  P188 拆分后按依赖图引用
    _extract_image_bytes,
    _gw_cache_buster_temperature,
)

# ── provider 适配器 ──────────────────────────────────
# 【入站参考图硬上限】agnes-image-2.5-flash 的 /v1/images/generations 单次最多 6 张
# 输入图，超了整请求 400（`too many input images: N provided, at most 6 allowed`），
# 连「少喂几张也能画」的机会都没有。调用方（如 ⑧ 关键帧群戏镜头）可能算出 7-8 张，
# 这里兜最后一道，保证任何调用路径都不会把「超限」变成整帧失败。
# 只截尾部、不改顺序；调用方仍应自己按优先级选图，否则提示词里的「图N」编号会对不上。

# 【视频入站参考图上限】与图片不是同一个预算：agnes /v1/videos 的 images 只收 5 张，
# 第 6 张直接整请求 400（`images cannot contain more than 5 items` / `images 数量不能超过 5`，
# 2026-12-17 实测，两个域名同口径）。此前沿用图片的 6 张预算 → 一段 6 图的关键帧
# 全部整段失败，且 400 被当成可重试错误在 key/域名之间轮询，白烧 1~3 分钟。
# 数字的唯一来源在 scripts/video_caps.py（模型媒体能力表），这里只做引用，别再另写一份。


def _cap_refs_for_model(refs, model_id):
    if not refs or "agnes" not in str(model_id or "").lower():
        return refs
    if len(refs) <= _st.MAX_AGNES_INPUT_IMAGES:
        return refs
    sys.stderr.write("  [warn] 参考图 %d 张超过 %s 上限 %d 张，已截断尾部 %d 张\n"
                     % (len(refs), model_id, _st.MAX_AGNES_INPUT_IMAGES,
                        len(refs) - _st.MAX_AGNES_INPUT_IMAGES))
    return refs[:_st.MAX_AGNES_INPUT_IMAGES]


def _cap_video_refs(refs, model_id, limit=None):
    """视频多图参考的硬上限裁剪：超限时**从头部开始丢**，保住尾部的人物+场景。

    ⑨ 的组图顺序是「（可选）关键帧 → 人物… → 场景」。2026-12-17 用户拍板的优先级：
    人物定妆与场景图是身份/陈设一致性的唯一来源，先占满预算；关键帧只锁起始构图，
    属于增量信息——人物+场景已经吃满上限就不加关键帧，绝不为了保关键帧去砍人物。
    因此超限时尾部（场景 + 尽可能多的人物）必须保留，丢掉的是队首的关键帧。

    这是**兜底**（正常路径由 webapp/board_video._assemble_ref_list 按角色预算组好），
    防止 CLI 单段重跑/旁路把 6 张塞进来整段 400。上限默认 agnes 视频 5 张
    （`MAX_AGNES_VIDEO_IMAGES`），非 agnes 引擎原样返回。
    """
    if not refs:
        return refs
    cap = int(limit or _st.MAX_AGNES_VIDEO_IMAGES)
    if "agnes" not in str(model_id or "").lower():
        return refs
    if len(refs) <= cap:
        return refs
    keep = list(refs[-cap:])
    sys.stderr.write("  [warn] 视频参考图 %d 张超过 %s 上限 %d 张，已丢队首 %d 张"
                     "（人物+场景优先，关键帧让位）\n"
                     % (len(refs), model_id, cap, len(refs) - len(keep)))
    return keep


class ImageProvider:
    """图片生成基类。子类实现 _generate_with_key(prompt, neg, size) -> bytes。"""
    kind = "image"
    # 是否接收单独的「身份参考图」（IP-Adapter 只锁人脸，不能用场景图）。
    # 「是否支持参考图」由子类是否覆写 generate_with_refs 决定，不另设标记免得漂移。
    wants_id_ref = False

    def __init__(self, api_base, model_id, endpoint, pool, manifest=None):
        self.api_base = api_base.rstrip("/")
        self.model_id = model_id
        self.endpoint = endpoint
        self.pool = pool
        # 声明式合同（config/models.json profiles.*.manifest）。
        # 未注入时 _auth_headers 退回历史硬编码行为，逐字等价，老调用方零改动。
        self.manifest = manifest or {}

    def _auth_headers(self, key):
        """按 manifest.auth 生成鉴权头。无 manifest = bearer（旧行为）。

        媒体网关（8798/8799）声明 auth=none → 不带 Authorization（与旧版逐字一致）；
        fal.ai 声明 auth=key → `Key <key>`；其余 bearer → `Bearer <key>`。
        """
        h = {"Content-Type": "application/json"}
        h.update(_mf_auth_header(self.manifest, key))
        return h

    def generate(self, prompt, neg, size):
        return with_key_rotation(
            self.pool, lambda k: self._generate_with_key(k, prompt, neg, size), tag="出图")

    def generate_with_refs(self, prompt, neg, size, refs_b64):
        """安全兜底：⑧ 关键帧无条件调用本方法，以前基类没实现 → AttributeError
        被 failover 吞掉并把整个 provider 标 dead（comfyui_local 实测）。
        现在统一退化为纯文生图并写明日志，绝不让「不支持参考图」变成静默失败。"""
        if refs_b64:
            sys.stderr.write("  [warn] %s 不支持参考图协议，忽略 %d 张参考图，退化为纯文生图\n"
                             % (type(self).__name__, len(refs_b64)))
        return self.generate(prompt, neg, size)

    def _generate_with_key(self, key, prompt, neg, size):
        raise NotImplementedError


class AgnesImageProvider(ImageProvider):
    def _generate_with_key(self, key, prompt, neg, size):
        url = self.api_base + "/" + self.endpoint.lstrip("/")
        full = prompt + ((" | Avoid: " + neg) if neg else "")
        # 不要强制 response_format=b64_json：agnes 图片接口在该模型上强制内联会返回
        # 空的 b64_json（同时也不给 url）。不传该字段时 agnes 会返回可用的 url，下面走 url 分支下载。
        payload = {"model": self.model_id, "prompt": full, "size": size, "n": 1}
        headers = self._auth_headers(key)
        resp = _httpm._http("POST", url, payload, headers, timeout=180)
        return _extract_image_bytes(resp, headers)

    def generate_with_refs(self, prompt, neg, size, refs_b64):
        """带参考图生成（关键帧用）。agnes 参考图走 extra_body.image；强制 b64_json 直接拿字节。"""
        url = self.api_base + "/" + self.endpoint.lstrip("/")
        full = prompt + ((" | Avoid: " + neg) if neg else "")
        payload = {"model": self.model_id, "prompt": full, "size": size, "n": 1,
                   "response_format": "b64_json"}
        if refs_b64:
            payload["extra_body"] = {"image": _cap_refs_for_model(refs_b64, self.model_id)}

        def _go(key):
            headers = self._auth_headers(key)
            resp = _httpm._http("POST", url, payload, headers, timeout=180)
            return _extract_image_bytes(resp, headers)

        return with_key_rotation(self.pool, _go, tag="出图(参考图)")


class OpenAIImageProvider(ImageProvider):
    def _generate_with_key(self, key, prompt, neg, size):
        url = self.api_base + "/" + self.endpoint.lstrip("/")
        full = prompt + ((" | Avoid: " + neg) if neg else "")
        payload = {"model": self.model_id, "prompt": full, "size": size, "n": 1, "response_format": "b64_json"}
        headers = self._auth_headers(key)
        resp = _httpm._http("POST", url, payload, headers, timeout=180)
        return _extract_image_bytes(resp, headers)

    def generate_with_refs(self, prompt, neg, size, refs_b64):
        """OpenAI 兼容：参考图放顶层 image（数组）。"""
        url = self.api_base + "/" + self.endpoint.lstrip("/")
        full = prompt + ((" | Avoid: " + neg) if neg else "")
        payload = {"model": self.model_id, "prompt": full, "size": size, "n": 1, "response_format": "b64_json"}
        if refs_b64:
            payload["image"] = refs_b64

        def _go(key):
            headers = self._auth_headers(key)
            resp = _httpm._http("POST", url, payload, headers, timeout=180)
            return _extract_image_bytes(resp, headers)

        return with_key_rotation(self.pool, _go, tag="出图(参考图)")

class ArkImageProvider(ImageProvider):
    """火山方舟 豆包 Seedream 系列。图生图参考图放顶层 image（URL/base64 数组）；
    文生图用 size 字段（2K/1024x1024 等）。本适配器用于场景/道具出图（纯文生图，不带参考图）。"""
    def _generate_with_key(self, key, prompt, neg, size):
        url = self.api_base + "/" + self.endpoint.lstrip("/")
        full = prompt + ((" | Avoid: " + neg) if neg else "")
        sz = size or "2K"
        if sz not in ("2K", "4K") and not sz.startswith("2048") and not sz.startswith("1024"):
            sz = "2K"
        payload = {"model": self.model_id, "prompt": full, "n": 1, "size": sz, "response_format": "url"}
        headers = self._auth_headers(key)
        resp = _httpm._http("POST", url, payload, headers, timeout=180)
        return _extract_image_bytes(resp, headers)

    def generate_with_refs(self, prompt, neg, size, refs_b64):
        """火山 Seedream：参考图放顶层 image（数组）。"""
        url = self.api_base + "/" + self.endpoint.lstrip("/")
        full = prompt + ((" | Avoid: " + neg) if neg else "")
        sz = size or "2K"
        if sz not in ("2K", "4K") and not sz.startswith("2048") and not sz.startswith("1024"):
            sz = "2K"
        payload = {"model": self.model_id, "prompt": full, "n": 1, "size": sz, "response_format": "url"}
        if refs_b64:
            payload["image"] = refs_b64

        def _go(key):
            headers = self._auth_headers(key)
            resp = _httpm._http("POST", url, payload, headers, timeout=180)
            return _extract_image_bytes(resp, headers)

        return with_key_rotation(self.pool, _go, tag="出图(参考图)")


def _gw_ref_uri(ref):
    """把 ⑧ 的 refs_b64（裸 base64）规范成本地媒体网关接受的 dataURI。

    8798 入站契约是顶层 image / image_url，值可为 base64 字符串、URL 或本地绝对路径；
    ③ 十视图一直传 ``data:image/png;base64,...``，这里与它对齐，避免上游把一长串
    裸 base64 误判成本地路径。已是 dataURI / URL / 本地路径的原样返回，方便以后混用。
    """
    s = str(ref or "").strip()
    if not s:
        return ""
    low = s.lower()
    if low.startswith(("data:", "http://", "https://", "file://")):
        return s
    if (len(s) > 1 and s[1] == ":") or s.startswith(("/", "\\", "./", "../")):
        return s
    if low.endswith((".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif")):
        return s
    return "data:image/png;base64," + s


class MediaGatewayImageProvider(ImageProvider):
    """本地 media-gateway 图片服务（8798）。OpenAI/Agnes 兼容 /v1/images/generations。

    关键差异（与视频网关不同）：8798 **不读取入站 Authorization** —— 上游 key 一律取组内
    成员自己的凭证（image-gateway.py::handle_image 里 headers["Authorization"] 来自
    m["_key"]）。因此本适配器不发送 Authorization 头，避免把无意义的 key 混进请求；
    MediaGatewayVideoProvider 则需要一个非空占位 key，两者策略相反。
    （旧注释称网关会转发入站头、失效 key 会 401，与当前实现不符，已更正。）

    响应可能含：data[].url / data[].b64_json / saved[].local_path /
    saved[].local_url / 顶层 url，由 _extract_image_bytes 逐项兜底。
    """
    def _gateway_payload(self, prompt, neg, size):
        payload = {"model": self.model_id, "prompt": prompt, "size": size, "n": 1}
        # 单项重出：带 salt 时注入 temperature 让网关缓存 miss（不改出图语义，见上方说明）
        _temp = _gw_cache_buster_temperature()
        if _temp is not None:
            payload["temperature"] = _temp
        return payload

    def _generate_with_key(self, key, prompt, neg, size):
        url = self.api_base + "/" + self.endpoint.lstrip("/")
        full = prompt + ((" | Avoid: " + neg) if neg else "")
        payload = self._gateway_payload(full, neg, size)
        # 关键：本地网关免 key，不带 Authorization 头，由网关自身上游 key 出图
        headers = {"Content-Type": "application/json"}
        resp = _httpm._http("POST", url, payload, headers, timeout=180)
        return _extract_image_bytes(resp, headers)

    def generate_with_refs(self, prompt, neg, size, refs_b64):
        """本地网关带参考图：8798 的**入站**契约是顶层 image / image_url 数组。

        image-config.json → agnes-image.img2img = {"field":"extra_body.image",
        "as_array":true, "collect_from":["image","image_url"]}：网关自己调用
        pack_img2img() 从顶层字段收集参考图，再翻译成上游 agnes 的
        extra_body.image。旧版这里直接塞入站 extra_body（那是 **agnes 直连**
        协议），而网关全文不读入站 extra_body → ⑧ 全部关键帧的「场景图 +
        角色定妆图」被静默丢弃，实际退化成纯文生图。直连 agnes 的
        AgnesImageProvider 仍走 extra_body.image，两者不能混用。
        """
        url = self.api_base + "/" + self.endpoint.lstrip("/")
        full = prompt + ((" | Avoid: " + neg) if neg else "")
        # 不发 response_format：agnes-image 组 supports_response_format=false，
        # 网关组装上游 fwd 时会剥掉该字段；强制 b64_json 反而可能拿到空的 b64_json。
        # ③ 十视图传的是 "url"，这里索性不传，让网关/上游按默认返回可用 url。
        payload = self._gateway_payload(full, neg, size)
        if refs_b64:
            payload["image"] = [_gw_ref_uri(r)
                                for r in _cap_refs_for_model(refs_b64, self.model_id) if r]
        headers = {"Content-Type": "application/json"}
        resp = _httpm._http("POST", url, payload, headers, timeout=180)
        return _extract_image_bytes(resp, headers)


def is_reachable(base_url, timeout=3):
    """轻量连通性检查：网关挂了就不浪费每帧重试。返回 True/False。

    三个本地网关（8797/8798/8799）的官方健康检查都是 ``GET /healthz``，会返回
    ``{"ok": true, "service": ...}``；``/`` 只是端点索引页。纯 host 入参时优先探
    /healthz、失败再回退 /（兼容老版本/自建服务）。若调用方已经给了具体路径
    （如 ComfyUI 的 /system_stats、网关的 /status），则原样探测，绝不改写 URL。
    """
    base = (base_url or "").rstrip("/")
    if not base:
        return False
    has_path = bool(urllib.parse.urlsplit(base).path.strip("/"))
    candidates = [base] if has_path else [base + "/healthz", base + "/"]
    for u in candidates:
        try:
            req = urllib.request.Request(u, method="GET")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if getattr(resp, "status", 200) < 500:
                    return True
        except Exception:
            continue
    return False
