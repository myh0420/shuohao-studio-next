#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""凭据与模型配置基础设施（P3b 从 server.py 抽出）。

依赖方向：app_state → 本模块 → llm / server。本模块**不 import server**，
因此不会触发 server.lock / JobDB 初始化副作用，可独立 import 单测。
"""
import base64
import hashlib
import json
import os
import sys
import time

from app_state import (
    MODELS_FILE, CREDENTIALS_FILE, MASTER_KEY_FILE, MASTER_KEY_ENV,
    PLACEHOLDER_KEYS, _config_lock, _proxy_probe_cache, _PROXY_PROBE_TTL, KeyPool,
)
from runlock import atomic_write_json


def get_master_key():
    """获取主密钥：优先读 master_key.json 文件，其次回退环境变量 SHUOHAO_MASTER_KEY。"""
    if MASTER_KEY_FILE.exists():
        try:
            d = json.loads(MASTER_KEY_FILE.read_text(encoding="utf-8"))
            k = (d.get("master_key") or "").strip()
            if k:
                return k
        except Exception:
            pass
    return os.environ.get(MASTER_KEY_ENV, "") or ""


def _agnes_keymaterial(master: str, salt: bytes, length: int) -> bytes:
    """由主密钥派生指定长度的密钥流（SHA-256 计数器模式）。"""
    out = b""
    i = 0
    while len(out) < length:
        out += hashlib.sha256(master.encode("utf-8") + salt + i.to_bytes(4, "big")).digest()
        i += 1
    return out[:length]


def encrypt_secret(plaintext: str, master: str) -> str:
    """把明文 key 加密为 enc:<base64> 形式，可安全写入配置文件。"""
    salt = os.urandom(16)
    data = plaintext.encode("utf-8")
    ks = _agnes_keymaterial(master, salt, len(data))
    ct = bytes(a ^ b for a, b in zip(data, ks))
    return "enc:" + base64.b64encode(salt + ct).decode("ascii")


def decrypt_secret(token: str, master: str) -> str:
    blob = base64.b64decode(token[4:])
    salt, ct = blob[:16], blob[16:]
    ks = _agnes_keymaterial(master, salt, len(ct))
    return bytes(a ^ b for a, b in zip(ct, ks)).decode("utf-8")


def resolve_key(raw):
    """解析单个 key：明文原样返回；enc: 密文用 SHUOHAO_MASTER_KEY 解密。
    主密钥缺失或解密失败返回空串（后续回退到环境变量）。"""
    if not raw:
        return ""
    if isinstance(raw, str) and raw.startswith("enc:"):
        master = get_master_key() or ""
        if not master:
            return ""
        try:
            return decrypt_secret(raw, master)
        except Exception:
            return ""
    return raw


def mask_key(key):
    """脱敏显示：sk-aaaaaaaaaa... -> sk-aa***aa"""
    if not key:
        return ""
    if len(key) <= 8:
        return key[:2] + "***"
    return key[:6] + "***" + key[-2:]


def _key_profile_of(profile):
    """profile 的 image/video/llm/tts 段可配 key_profile，复用另一个 profile 的密钥。

    典型场景：agnes-reference（多图参考直连）只是工作模式不同的同一家 API，
    不该再单独存一份密钥；配 `"key_profile": "agnes"` 即可共用 key 池，
    避免同一把 key 在多处加密维护、改一处漏一处。
    """
    try:
        p = (load_models().get("profiles") or {}).get(profile) or {}
    except Exception:
        return ""
    for seg in ("llm", "image", "video", "tts"):
        v = p.get(seg)
        if isinstance(v, dict):
            kp = str(v.get("key_profile") or "").strip()
            if kp:
                return kp
    return ""


def _raw_creds_of(profile):
    """取某 profile 的原始 key（密文或明文）列表；本 profile 没配时用 key_profile 的。"""
    creds = load_creds()
    raw = creds.get(profile)
    if not raw:
        src = _key_profile_of(profile)
        if src and src != profile:
            raw = creds.get(src)
    if isinstance(raw, str):
        return [raw]
    if isinstance(raw, list):
        return raw
    return []


def resolve_profile_keys(profile):
    """读取某 profile 的密钥池（支持明文或 enc: 密文，自动解密 + 过滤占位符）。
    返回 KeyPool；多 key 时每次 pick() 随机取一个。"""
    keys = []
    for r in _raw_creds_of(profile):
        k = resolve_key(r)
        if k and k not in PLACEHOLDER_KEYS:
            keys.append(k)
    return KeyPool(keys)


def load_creds_raw(profile):
    """返回某 profile 的原始 key 列表（密文或明文），供脱敏展示。"""
    return _raw_creds_of(profile)


def visible_creds(profile):
    """配置页展示口径的 key 列表：[(原始下标, 明文), ...]。

    过滤规则与 server._h_get_credentials 逐字一致（仅剔除占位符），
    因此前端列表的 index 可直接用于 测试 / 回填 / 编辑 / 删除，
    统一口径，避免凭据里混有占位符时「展示下标」与「原始下标」错位改错行。
    """
    out = []
    for i, r in enumerate(load_creds_raw(profile)):
        k = resolve_key(r)
        if k not in PLACEHOLDER_KEYS:
            out.append((i, k))
    return out


# ── 模型配置 ──────────────────────────────────────────
def load_models():
    with _config_lock:
        if MODELS_FILE.exists():
            try:
                return json.loads(MODELS_FILE.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {"profiles": {}, "defaults": {}, "credentials": {}, "proxy": {}}


def load_creds():
    with _config_lock:
        if CREDENTIALS_FILE.exists():
            try:
                return json.loads(CREDENTIALS_FILE.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {}


def _proxy_alive(proxy_url, ttl=_PROXY_PROBE_TTL):
    """探测代理端口是否在监听。返回 True/False；未配置代理视为 True（直连）。

    失败不会抛异常——探测本身失败时按「不可用」处理（宁可直连也不要卡死）。
    """
    if not proxy_url:
        return True
    now = time.time()
    with _config_lock:
        hit = _proxy_probe_cache.get(proxy_url)
        if hit and (now - hit[1]) < ttl:
            return hit[0]
    alive = False
    try:
        from urllib.parse import urlparse as _up
        _p = _up(proxy_url)
        _host = _p.hostname or "127.0.0.1"
        _port = _p.port or (443 if _p.scheme == "https" else 80)
        import socket as _socket
        with _socket.create_connection((_host, _port), timeout=1.5):
            alive = True
    except Exception:
        alive = False
    with _config_lock:
        _proxy_probe_cache[proxy_url] = (alive, now)
    if not alive:
        sys.stderr.write("[proxy] 代理 %s 不可达，本次请求改为直连\n" % proxy_url)
    return alive


def list_profiles():
    """列出所有可用 profile。"""
    cfg = load_models()
    profiles = cfg.get("profiles", {})
    defaults = cfg.get("defaults", {})
    creds = load_creds()
    result = []
    for name, p in profiles.items():
        has_img = bool(p.get("image"))
        has_vid = bool(p.get("video"))
        has_llm = bool(p.get("llm"))
        has_tts = bool(p.get("tts"))
        llm_spec = p.get("llm") if isinstance(p.get("llm"), dict) else {}
        # vision 能力不再简单等价 has_llm：⑩ 漂移检测发的是带 image_url 的
        # vision chat，profile 的 llm 段用 `vision` 显式标注是否接受图片输入。
        # 未标注（老配置）保持旧行为=可选，显式 false 才排除（如 deepseek-chat）。
        vision_flag = llm_spec.get("vision", None)
        supports_vision = has_llm and vision_flag is not False
        vision_capable = has_llm and vision_flag is True
        tts_engine = (p.get("tts") or {}).get("engine") if has_tts else ""
        pool_img = resolve_profile_keys(name) if p.get("image") else None
        pool_vid = resolve_profile_keys(name) if p.get("video") else None
        pool_llm = resolve_profile_keys(name) if p.get("llm") else None
        env_img = (p.get("image") or {}).get("env_key")
        env_vid = (p.get("video") or {}).get("env_key")
        env_llm = (p.get("llm") or {}).get("env_key")
        img_key = bool(pool_img) or bool(env_img and os.environ.get(env_img, ""))
        vid_key = bool(pool_vid) or bool(env_vid and os.environ.get(env_vid, ""))
        llm_key = bool(pool_llm) or bool(env_llm and os.environ.get(env_llm, ""))
        # 区分 key 来源：credentials(配置文件) / env(环境变量) / none
        if img_key or vid_key or llm_key:
            if (pool_img and len(pool_img) > 0) or (pool_vid and len(pool_vid) > 0) or (pool_llm and len(pool_llm) > 0):
                key_source = "credentials"
            else:
                key_source = "env"
        elif has_tts and tts_engine in ("edge-tts", "gateway", "kokoro", "kokoro-local"):
            # 本地 TTS（edge-tts / 8796 网关 / 本机 Kokoro）本来免 Key，能力表别误报「✗ 无Key」
            key_source = "local"
        else:
            key_source = "none"
        has_api_key = bool(img_key or vid_key or llm_key) or key_source == "local"
        result.append({
            "name": name,
            "label": p.get("label", name),
            "tag": p.get("tag", ""),
            "api_base": p.get("api_base", ""),
            "enabled": p.get("enabled", True),
            "supports_image": has_img,
            "supports_video": has_vid,
            "supports_llm": has_llm,
            "supports_tts": has_tts,
            "tts_engine": tts_engine,
            "supports_vision": supports_vision,
            "vision_capable": vision_capable,
            "vision_model_id": llm_spec.get("model_id", "") if has_llm else "",
            "is_default_image": defaults.get("image_profile") == name,
            "is_default_video": defaults.get("video_profile") == name,
            "is_default_llm": defaults.get("llm_profile") == name,
            "is_default_vision": defaults.get("vision_profile") == name,
            "is_default_tts": defaults.get("tts_profile") == name,
            "has_api_key": has_api_key,
            "key_source": key_source,
        })
    return result


def profile_usable(name, model_type, models_cfg=None):
    """判断某个 profile 在该类型上是否真的能被调用（供故障转移链过滤）。

    免 key 引擎（本机 8798/8799 媒体网关、ComfyUI）压根没有外部凭据，
    不能用「key 池非空」判定 —— 历史上 has_vid = bool(vid_pool) 全靠
    credentials.json 里的 "local" 占位串恰好没被 PLACEHOLDER_KEYS 收进去
    才侥幸为 True；一旦把 "local" 当占位符过滤，⑨视频/⑪合集会被整段跳过。
    """
    cfg = models_cfg or load_models()
    p = (cfg.get("profiles") or {}).get(name) or {}
    # 停用的模型一律视为不可用，强制不被选用
    if not p.get("enabled", True):
        return False
    spec = p.get(model_type)
    if not spec:
        return False
    # ⑩ vision chat：显式标注 vision:false 的纯文本对话模型不得进视觉链。
    if model_type == "vision":
        llm_spec = p.get("llm") if isinstance(p.get("llm"), dict) else {}
        if llm_spec.get("vision", None) is False:
            return False
    prov = p.get("provider") or name
    if prov in ("media-gateway", "comfyui_local"):
        return True
    if bool(resolve_profile_keys(name)):
        return True
    ek = spec.get("env_key") or ""
    ev = os.environ.get(ek, "") if ek else ""
    return bool(ev and ev not in PLACEHOLDER_KEYS)


# vision（⑩ 漂移检测）走 OpenAI 兼容 vision chat，profile 里复用 `llm` 段，
# 并不存在 `vision` 键。故障转移链必须按 llm 能力筛选，否则链会退化成只有默认模型。
# 2026-11-15 评测补充：⑩ 发的是带 image_url 的双图请求，链里若混入
# llm.vision=false 的纯文本模型（如 deepseek-chat），失败回落时会退化成「假视觉」，
# 因此 get_fallback_chain / profile_usable 都要额外按显式标记过滤。
_CAP_KEY = {"vision": "llm"}


def _primary_profile(model_type, defaults):
    name = defaults.get(f"{model_type}_profile")
    if model_type == "vision" and not name:
        # 与 llm._vision_spec() 的默认回退链一致：vision → llm → agnes
        name = defaults.get("llm_profile") or "agnes"
    return name


def get_fallback_chain(model_type, models_cfg=None):
    """返回该类型（llm/image/video/vision）的模型使用顺序（profile 名列表）。

    顺序 = failover.<type>_order（若配置且非空）
           否则 [默认 profile] + 其他「支持该类型且有可用 key」的 profile。
    若 failover.enabled=false，则只返回默认 profile（不转移）。
    停用的模型（profile.enabled=false）一律从链中剔除。
    """
    models_cfg = models_cfg or load_models()
    defaults = models_cfg.get("defaults", {}) or {}
    fo = models_cfg.get("failover", {}) or {}
    cap = _CAP_KEY.get(model_type, model_type)
    primary = _primary_profile(model_type, defaults)
    profiles = models_cfg.get("profiles", {}) or {}

    def _enabled(name):
        pp = profiles.get(name)
        return isinstance(pp, dict) and pp.get("enabled", True)

    if not fo.get("enabled", True):
        # 故障转移关闭：只用默认 profile（若被停用则整链为空）
        return [primary] if (primary and _enabled(primary)) else []
    explicit = fo.get(f"{model_type}_order") or []
    if explicit:
        return [n for n in explicit if n and _enabled(n)]
    out = []
    if primary and _enabled(primary):
        out.append(primary)
    for name, p in profiles.items():
        if name == primary:
            continue
        if not isinstance(p, dict) or not p.get(cap):
            continue
        # ⑩ 视觉链：显式标注 vision:false 的纯文本模型不参与，避免回落到「假视觉」。
        if model_type == "vision":
            llm_spec = p.get("llm") if isinstance(p.get("llm"), dict) else {}
            if llm_spec.get("vision", None) is False:
                continue
        # 停用的模型不准使用
        if not p.get("enabled", True):
            continue
        # 需要有可用 key（credentials 或环境变量）
        pool = resolve_profile_keys(name)
        if pool:
            out.append(name)
            continue
        env_name = (p.get(cap) or {}).get("env_key")
        env_val = os.environ.get(env_name, "") if env_name else ""
        if env_val and env_val not in PLACEHOLDER_KEYS:
            out.append(name)
    return out
