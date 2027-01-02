#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P188 从 provider_gen.py 拆出的ComfyUI 本地出图：checkpoint 与 IP-Adapter 解析、工作流拼装、提交并等待

拆出原因：provider_gen.py 到 2678 行、94 个顶层符号、69 个函数，最大函数 main 313 行；
出图/出视频八种 provider、异步回调、key 池、错误分类、ComfyUI 工作流全挤在一个文件里，
加一个 provider 就要在 2600 行里找落点。按函数级依赖图切成 11 块（组级 DAG 无环，
ORDER：state → asyncflow → errors → keypool → httpc → imageprov → comfy → videoprov
→ factory → artgen → cli），本文件是 comfy 块。函数体与原文件逐字一致，只是搬了位置。

依赖 `state`、`errors`、`httpc`、`imageprov`。对外统一由 provider_gen/__init__.py 门面 re-export，`import provider_gen` 一行不用改。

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
from .state import (  # noqa: F401  P188 拆分后按依赖图引用
    MODELS_FILE,
    _COMFY_CKPT_CACHE,
    _COMFY_IPA_DEFAULTS,
    _COMFY_IPA_OK_CACHE,
    _COMFY_NODES_CACHE,
    _COMFY_OBJ_CACHE,
)
from .imageprov import (  # noqa: F401  P188 拆分后按依赖图引用
    ImageProvider,
    is_reachable,
)
from . import errors as _errm  # noqa: F401  P188 打桩入口（_budget_sleep 的唯一一份）

def _read_models_cfg():
    """读 config/models.json；缺文件/坏 JSON 一律返回空 dict，不抛。"""
    try:
        return json.loads(MODELS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def comfy_ipa_config(models_cfg=None):
    """读 profiles.comfyui_local.image.ipadapter → 归一化配置（默认 enabled=False）。

    纯函数：不连服务、不写盘。models_cfg 可显式传入便于离线验证。
    """
    if models_cfg is None:
        models_cfg = _read_models_cfg()
    try:
        ipa = ((((models_cfg.get("profiles") or {}).get("comfyui_local") or {})
                .get("image") or {}).get("ipadapter") or {})
    except Exception:
        ipa = {}
    if not isinstance(ipa, dict):
        ipa = {}
    d = copy.deepcopy(_COMFY_IPA_DEFAULTS)
    for k, v in ipa.items():
        if k == "nodes" and isinstance(v, dict):
            d["nodes"].update({kk: vv for kk, vv in v.items() if vv})
        elif k in d and v is not None:
            d[k] = v
    for flag in ("enabled", "faceid", "auto_pick"):
        d[flag] = bool(d[flag])
    # FaceID 是另一套 apply 节点；用户没显式改写节点名时自动切过去
    if d["faceid"] and not (isinstance(ipa.get("nodes"), dict) and ipa["nodes"].get("apply")):
        d["nodes"]["apply"] = "IPAdapterApplyFaceID"
    return d


def _comfy_object_options(api_base, node_class, input_name, retries=3, timeout=20):
    """GET /object_info/<node_class> → 取 required[input_name] 的可选值列表。

    ComfyUI 在 SDXL 推理期间 /object_info 会明显变慢甚至超时（本机 6GB 卡实测），
    所以给 20s 超时 + 退避重试，避免「服务明明活着、只是忙」被误判成不可用。
    """
    base = (api_base or "").rstrip("/")
    ck = (base, node_class, input_name)
    if ck in _COMFY_OBJ_CACHE:
        return _COMFY_OBJ_CACHE[ck]
    last = None
    for attempt in range(max(1, retries)):
        try:
            req = urllib.request.Request(base + "/object_info/" + node_class, method="GET")
            with urllib.request.urlopen(req, timeout=timeout) as r:
                d = json.load(r)
            node = (d.get(node_class) or {}).get("input") or {}
            opts = (node.get("required") or {}).get(input_name) or []
            vals = [c for c in (opts[0] if opts and isinstance(opts[0], list) else [])
                    if isinstance(c, str) and c.strip()]
            if not vals:
                raise RuntimeError("ComfyUI 节点 %s 的 %s 无可用选项" % (node_class, input_name))
            _COMFY_OBJ_CACHE[ck] = vals
            return vals
        except RuntimeError:
            raise
        except Exception as e:
            last = e
            if attempt < max(1, retries) - 1:
                _st.time.sleep(2)
    raise RuntimeError("ComfyUI 未启动、未加载模型或正忙，无法读取 %s 的 %s（%s）"
                       % (node_class, input_name, str(last)[:160]))


def _comfy_nodes(api_base, timeout=20):
    """GET /object_info（全量）→ 已注册节点 class_type 集合；读不到返回 None。"""
    base = (api_base or "").rstrip("/")
    if base in _COMFY_NODES_CACHE:
        return _COMFY_NODES_CACHE[base]
    try:
        with urllib.request.urlopen(base + "/object_info", timeout=timeout) as r:
            d = json.load(r)
        names = set(k for k in (d or {}).keys() if isinstance(k, str))
        if not names:
            return None
        _COMFY_NODES_CACHE[base] = names
        return names
    except Exception:
        return None


def _comfy_ckpt(api_base):
    """返回 ComfyUI 当前已加载的第一个 checkpoint 名；未启动/未加载时抛可读错误。"""
    base = (api_base or "").rstrip("/")
    if base in _COMFY_CKPT_CACHE:
        return _COMFY_CKPT_CACHE[base]
    cps = _comfy_object_options(base, "CheckpointLoaderSimple", "ckpt_name", retries=3)
    pick = cps[0]
    sys.stderr.write("  [comfyui] 使用已加载 checkpoint: %s（共 %d 个）\n" % (pick, len(cps)))
    _COMFY_CKPT_CACHE[base] = pick
    return pick


def comfy_local_ready(models_cfg=None, timeout=3):
    """comfyui_local 通道可用性：8188 是否可达。返回 (ok, reason)。

    ⑥/⑧ 以前只凭「profile 名 == comfyui_local」就放行，8188 没起时白跑一整轮
    出图才失败；这里统一提供探针，供 pipeline_steps / agnes_keyframes 共用。
    """
    if models_cfg is None:
        models_cfg = _read_models_cfg()
    try:
        base = ((((models_cfg.get("profiles") or {}).get("comfyui_local") or {})
                 .get("api_base")) or "http://127.0.0.1:8188").rstrip("/")
    except Exception:
        base = "http://127.0.0.1:8188"
    ok = is_reachable(base + "/system_stats", timeout=timeout)
    return ok, ("" if ok else "ComfyUI %s 未启动或不可达" % base)


def comfy_ipa_resolve(api_base, ipa):
    """启用 IP-Adapter 前的就绪探测 + 模型名解析。返回 (resolved_ipa | None, reason)。

    * 未启用 → (None, 原因)，调用方据此走原 7 节点工作流（默认行为 100% 不变）
    * 启用但插件/模型不全 → (None, 具体缺什么)，调用方应抛错而非静默降级
    * 全部就绪 → (resolved, 'ok')，resolved 里 ipadapter_file / clip_vision 已填实
    成功结果按 (api_base, 配置签名) 缓存，批量出图时不重复打 /object_info。
    """
    if not ipa or not ipa.get("enabled"):
        return None, "IP-Adapter 未启用（走原纯文生图工作流）"
    base = (api_base or "").rstrip("/")
    sig = json.dumps(ipa, sort_keys=True, ensure_ascii=False)
    ck = (base, sig)
    if ck in _COMFY_IPA_OK_CACHE:
        return _COMFY_IPA_OK_CACHE[ck], "ok"
    if not is_reachable(base + "/system_stats", timeout=3):
        return None, "ComfyUI 8188 未启动或不可达（%s）" % (base or "<空 api_base>")
    nodes = _comfy_nodes(base)
    if nodes is None:
        return None, "ComfyUI /object_info 不可读（IP-Adapter 插件未装或服务正忙）"
    nd = ipa.get("nodes") or _COMFY_IPA_DEFAULTS["nodes"]
    required = [nd["load_image"], nd["clip_vision_loader"], nd["ipadapter_loader"], nd["apply"]]
    if ipa["faceid"]:
        required.append(nd["insightface_loader"])
    missing = [n for n in required if n not in nodes]
    if missing:
        return None, ("ComfyUI 缺少 IP-Adapter 节点（%s）；请装 comfyui_ipadapter_plus，"
                      "或在 models.json 的 ipadapter.nodes 里改成实际节点名" % ", ".join(missing))
    resolved = dict(ipa)
    for key, node, inp in (("ipadapter_file", nd["ipadapter_loader"], "ipadapter_file"),
                           ("clip_vision", nd["clip_vision_loader"], "clip_name")):
        want = str(resolved.get(key) or "").strip()
        try:
            opts = _comfy_object_options(base, node, inp, retries=1)
        except Exception as e:
            return None, "ComfyUI 无法读取 %s 的 %s：%s" % (node, inp, str(e)[:160])
        if want:
            if want not in opts:
                return None, ("models.json 里 ipadapter.%s=%s 不在 ComfyUI 可用列表（%s）"
                              % (key, want, ", ".join(opts[:4])))
        else:
            if not ipa["auto_pick"]:
                return None, "ipadapter.%s 未填且 auto_pick=false" % key
            want = opts[0]
            sys.stderr.write("  [comfyui] IP-Adapter 自动选用 %s=%s\n" % (key, want))
        resolved[key] = want
    _COMFY_IPA_OK_CACHE[ck] = resolved
    return resolved, "ok"


def _decode_b64_image(s):
    """兼容纯 base64（agnes_keyframes）与 data:image/...;base64,（board.py）两种格式。"""
    if not s:
        return b""
    txt = str(s)
    if txt.lstrip().lower().startswith("data:") and "," in txt:
        txt = txt.split(",", 1)[1]
    try:
        return base64.b64decode(txt)
    except Exception:
        return b""


def upload_comfy_image(api_base, image_bytes, filename="id-ref.png", subfolder="character-refs"):
    """POST /upload/image，返回 LoadImage 可用的名字（含 subfolder）。

    ComfyUI 的 input 目录全局共享，overwrite=true 时同名参考图会被另一个任务覆盖
    （各任务都有 ten-view.v1.png / mob-sheet.v1.png），于是 A 的工作流读到 B 的图
    —— 人物直接串台。沿用 models.mjs 的约定：用内容哈希做前缀。
    """
    if not image_bytes:
        raise RuntimeError("参考图为空，无法上传 ComfyUI")
    digest = hashlib.sha256(image_bytes).hexdigest()[:12]
    safe = re.sub(r"[^\w.\-]", "_", os.path.basename(filename or "id-ref.png")) or "id-ref.png"
    name = "%s_%s" % (digest, safe)
    boundary = "----shuohao" + hashlib.sha256(image_bytes + name.encode("utf-8")).hexdigest()[:16]
    def _field(k, v):
        return ("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"
                % (boundary, k, v)).encode("utf-8")
    body = b"".join([
        _field("subfolder", subfolder),
        _field("type", "input"),
        _field("overwrite", "true"),
        ("--%s\r\nContent-Disposition: form-data; name=\"image\"; filename=\"%s\"\r\n"
         "Content-Type: image/png\r\n\r\n" % (boundary, name)).encode("utf-8"),
        image_bytes,
        ("\r\n--%s--\r\n" % boundary).encode("utf-8"),
    ])
    req = urllib.request.Request(
        (api_base or "").rstrip("/") + "/upload/image", data=body,
        headers={"Content-Type": "multipart/form-data; boundary=%s" % boundary}, method="POST")
    with urllib.request.urlopen(req, timeout=120) as r:
        up = json.loads(r.read().decode("utf-8"))
    got = up.get("name") or name
    sub = up.get("subfolder") or subfolder
    return ("%s/%s" % (sub, got)) if sub else got


def build_comfy_workflow(prompt, neg, w, h, ckpt, seed=None, *,
                         ref_filename=None, ipa=None, steps=20, cfg=7.0):
    """纯函数：构造 ComfyUI /prompt 工作流。

    ipa 为 None / enabled=False / 无 ref_filename 时，返回与旧版**逐字一致**的
    7 节点纯文生图工作流（3/5/6/7/10/11/12），保证默认零行为变化。
    启用时追加 20=LoadImage / 21=CLIPVisionLoader / 22=IPAdapterModelLoader /
    24=IPAdapterApply（FaceID 再加 23=InsightFaceLoader），并把 KSampler.model
    从 checkpoint 直连接改到 apply 节点输出 —— 身份向量由此进入每一步去噪。
    """
    if seed is None:
        seed = int(_st.time.time()) % 1_000_000_000
    wf = {
        "3": {"class_type": "KSampler", "inputs": {"seed": seed, "steps": steps, "cfg": cfg,
              "sampler_name": "euler", "scheduler": "normal", "denoise": 1.0,
              "model": ["5", 0], "positive": ["6", 0], "negative": ["7", 0],
              "latent_image": ["10", 0]}},
        "5": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": ckpt}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["5", 1]}},
        "7": {"class_type": "CLIPTextEncode", "inputs": {"text": neg or "worst quality, low quality", "clip": ["5", 1]}},
        "10": {"class_type": "EmptyLatentImage", "inputs": {"batch_size": 1, "height": int(h), "width": int(w)}},
        "11": {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0], "vae": ["5", 2]}},
        "12": {"class_type": "SaveImage", "inputs": {"images": ["11", 0]}},
    }
    if not (ipa and ipa.get("enabled") and ref_filename):
        return wf
    nd = ipa.get("nodes") or _COMFY_IPA_DEFAULTS["nodes"]
    wf["20"] = {"class_type": nd["load_image"], "inputs": {"image": ref_filename}}
    wf["21"] = {"class_type": nd["clip_vision_loader"], "inputs": {"clip_name": ipa.get("clip_vision", "")}}
    wf["22"] = {"class_type": nd["ipadapter_loader"], "inputs": {"ipadapter_file": ipa.get("ipadapter_file", "")}}
    ai = {
        "ipadapter": ["22", 0], "clip_vision": ["21", 0], "image": ["20", 0],
        "model": ["5", 0], "weight": float(ipa.get("weight", 0.8)),
        "start_at": float(ipa.get("start_at", 0.0)), "end_at": float(ipa.get("end_at", 1.0)),
        "weight_type": ipa.get("weight_type", "standard"),
    }
    if ipa.get("faceid"):
        wf["23"] = {"class_type": nd["insightface_loader"],
                    "inputs": {"provider": ipa.get("insightface_provider") or "CPU"}}
        ai["insightface"] = ["23", 0]
        ai["faceid_v2"] = True
        ai["weight_faceidv2"] = float(ipa.get("weight_faceidv2", 1.0))
    wf["24"] = {"class_type": nd["apply"], "inputs": ai}
    wf["3"]["inputs"]["model"] = ["24", 0]
    return wf


def comfy_submit_and_wait(api_base, workflow, retries=3, poll_limit=120):
    """提交 /prompt 并轮询 /history 取图。provider_gen 与 studio_tenview 共用一份，
    避免两处各写一遍轮询再次漂移（历史上正是这样留下占位 checkpoint 的）。"""
    base = (api_base or "").rstrip("/")
    last = None
    for attempt in range(max(1, retries)):
        try:
            resp = _httpm._http("POST", base + "/prompt", {"prompt": workflow}, {}, timeout=300)
            pid = resp.get("prompt_id")
            if not pid:
                raise RuntimeError("ComfyUI 无 prompt_id: %s" % json.dumps(resp)[:300])
            for _ in range(poll_limit):
                hist = _httpm._http("GET", base + "/history/" + pid, None, {}, timeout=30, tries=1)
                if pid in hist:
                    st = (hist[pid].get("status") or {})
                    if st.get("status_str") == "error":
                        raise RuntimeError("ComfyUI 执行出错: %s" % json.dumps(st.get("messages") or [])[:300])
                    for node in (hist[pid].get("outputs") or {}).values():
                        if "images" in node:
                            im = node["images"][0]
                            view = "%s/view?filename=%s&subfolder=%s&type=%s" % (
                                base, im.get("filename"), im.get("subfolder", ""), im.get("type", "output"))
                            return _httpm._download(view, {})
                _errm._budget_sleep(3)
            raise RuntimeError("ComfyUI 轮询超时")
        except Exception as e:
            last = e
            if attempt < max(1, retries) - 1:
                _st.time.sleep(5 * (attempt + 1))
                continue
            raise
    raise RuntimeError("ComfyUI 生成失败: %s" % last)


class ComfyUIImageProvider(ImageProvider):
    """ComfyUI 是本地工作流引擎，无 key。checkpoint 名运行时从 /object_info 探测。

    ref 语义与其他 provider 不同：云端把参考图塞进上下文「看一眼再重画」，
    这里启用 ipadapter 后会把**身份参考图**上传成 LoadImage 节点，走特征级条件。
    id_ref_b64 由 ⑧ 关键帧显式标注（场景图 / 群演成员表不算身份图）。
    """
    supports_refs = True
    wants_id_ref = True

    def _generate_with_key(self, key, prompt, neg, size):
        return self._comfy_run(prompt, neg, size)

    def generate_with_refs(self, prompt, neg, size, refs_b64, id_ref_b64=None):
        """带参考图出图。ipadapter.enabled=false 时明确记录「参考图被忽略」并走旧工作流；
        显式启用但插件/模型没就绪时**抛错**，不静默退化。"""
        ipa = comfy_ipa_config()
        resolved, why = comfy_ipa_resolve(self.api_base, ipa)
        if ipa["enabled"] and not resolved:
            raise RuntimeError("ComfyUI IP-Adapter 已启用但未就绪：%s" % why)
        ref_filename = None
        if resolved:
            raw = _decode_b64_image(id_ref_b64 or "")
            if not raw:
                # 空镜 / 纯群演帧没有单人脸可锁：跳过注入而不是拿场景图去锁脸
                sys.stderr.write("  [comfyui] IP-Adapter 已启用，但本帧无身份参考图"
                                 "（空镜或群演表），退回纯文生图\n")
            else:
                ref_filename = upload_comfy_image(self.api_base, raw, "id-ref.png",
                                                  resolved.get("subfolder") or "character-refs")
                sys.stderr.write("  [comfyui] IP-Adapter 注入身份参考图 %s\n" % ref_filename)
        elif refs_b64:
            sys.stderr.write("  [comfyui] IP-Adapter 未启用，忽略 %d 张参考图，退化为纯文生图\n"
                             % len(refs_b64))
        return self._comfy_run(prompt, neg, size, ref_filename=ref_filename, ipa=resolved)

    def _comfy_run(self, prompt, neg, size, ref_filename=None, ipa=None):
        # size 形如 "1280x720" = 宽x高。旧代码写成 h,w = split() 再 height=h/width=w，
        # 把宽当高、高当宽，场景图会变成 720x1280 竖版 —— 必须按 w,h 解。
        w, h = (str(size or "1024x1024").split("x") + ["1024", "1024"])[:2]
        ckpt = _comfy_ckpt(self.api_base)  # 占位符会 400；用界面里真实加载的模型
        workflow = build_comfy_workflow(prompt, neg, int(w), int(h), ckpt,
                                        ref_filename=ref_filename, ipa=ipa)
        return comfy_submit_and_wait(self.api_base, workflow)
