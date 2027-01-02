#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""图片/视频生成层门面（P188 由 2678 行单文件拆成 11 个模块）。

原 docstring 保留在这里：

    统一的图片/视频生成层，支持多模型 profile + 多 key 随机分配。
    从 config/models.json 取 profile 的 api_base / endpoint / model_id；
    从 webapp/credentials.json 取该 profile 的多 key 池（enc: 密文自动解密）；
    每次生成随机挑一个 key；provider 适配 agnes / openai / ark / seedance /
    minimax / comfyui / media-gateway。密文算法与服务端完全一致（SHA-256-CTR，纯标准库）。

P188 拆成 11 个模块后，这里只剩引导 import 与显式 re-export：

  provider_gen/state.py       路径常量、_DEADLINE / _ASYNC_CFG / _ASYNC_ASSET / _P10_BASES、
                              COMFY 四个缓存、time —— **本包唯一的可变/可替换面**
  provider_gen/errors.py      配额与 429、鉴权判据、首帧回落判据、key 轮换、预算节流、同因熔断
  provider_gen/asyncflow.py   202 提交、网关回调、任务轮询、P10 多基址、异步载荷字段
  provider_gen/keypool.py     密文加解密、多 key 解析、KeyPool
  provider_gen/httpc.py       _http（重试/超时/熔断/记账都在里面）、下载、字节提取
  provider_gen/imageprov.py   图片 provider 基类与 agnes / openai / ark / media-gateway
  provider_gen/comfy.py       ComfyUI 本地出图：checkpoint 与 IP-Adapter、工作流、提交等待
  provider_gen/videoprov.py   视频 provider 基类与六个实现
  provider_gen/factory.py     build_provider / load_pool_for_profile
  provider_gen/artgen.py      art.json 出图
  provider_gen/cli.py         命令行入口

**打桩入口变了**（这是本批唯一对外可见的变化）：
原来测试写 `provider_gen._DEADLINE = 假时限` / `provider_gen.time = 假时钟` /
`provider_gen._ASYNC_CFG = {...}` / `provider_gen._http = 假函数`，靠的是"模块级全局整体替换"。
拆包后这四类东西各只有一份，分别在 `provider_gen.state` 与 `provider_gen.httpc` 里，
所以打桩写成：

    provider_gen.state._DEADLINE = 假时限
    provider_gen.state.time = 假时钟
    provider_gen.state._ASYNC_CFG = {...}
    provider_gen.httpc._http = 假函数

门面**不**re-export 这些可变名字（`_DEADLINE` / `time` / `_http` …）—— 一旦 re-export，
外部又会拿到一份值拷贝，改了不生效、也读不到子模块的改动，正是 P187 判据 R11 要抓的形态。
`state` 与 `httpc` 两个模块本身由门面暴露，供打桩与自检取用。
"""
import sys
from pathlib import Path

# scripts/ 目录进 sys.path：本包的 state.py 要 import keypool_ledger / model_manifest，
# 它们与 provider_gen 原本同级。拆包后子模块的 __file__ 深一层，靠这里补一次。
_SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from . import state  # noqa: F401  P188 打桩入口：state._DEADLINE / state.time / state._ASYNC_CFG
from . import httpc  # noqa: F401  P188 打桩入口：httpc._http

from .state import (  # noqa: F401
    HERE,
    PROJECT_ROOT,
    MODELS_FILE,
    CREDENTIALS_FILE,
    _LEDGER,
    _CHILD_BREAKERS,
    _ThreadLocalAsset,
    _COMFY_CKPT_CACHE,
    _COMFY_OBJ_CACHE,
    _COMFY_NODES_CACHE,
    _COMFY_IPA_OK_CACHE,
    _COMFY_IPA_DEFAULTS,
)
from .errors import (  # noqa: F401
    NON_RETRYABLE_429,
    QuotaExhausted,
    _REF_UNSUPPORTED_PATTERNS,
    _REF_TEMPORARY_PATTERNS,
    is_ref_unsupported_error,
    _AUTH_ERROR_PATTERNS,
    _ASYNC_FIELD_400_PATTERNS,
    _is_async_field_400,
    is_auth_error,
    with_key_rotation,
    _remaining,
    _budget_sleep,
    _begin_poll_phase,
    _child_scope,
    _child_breaker,
    _child_journal,
    _child_fp,
)
from .asyncflow import (  # noqa: F401
    configure_async,
    async_asset,
    async_task_id,
    video_post_timeout,
    video_task_wait,
    video_poll_wait,
    AsyncSubmitted,
    _gw_base_of,
    _async_token,
    _p10_gateway_bases,
    async_allowed_for_url,
    _async_payload_fields,
    _async_check,
    _async_record_submitted,
)
from .keypool import (  # noqa: F401
    PLACEHOLDER_KEYS,
    MASTER_KEY_ENV,
    KEYLESS_PROVIDERS,
    KEYLESS_PLACEHOLDER,
    _keymaterial,
    encrypt_secret,
    decrypt_secret,
    resolve_key,
    KeyPool,
)
from .httpc import (  # noqa: F401
    _download,
    _extract_image_bytes,
    _gw_cache_buster_temperature,
)
# 注：`MAX_AGNES_INPUT_IMAGES` / `MAX_AGNES_VIDEO_IMAGES` 也不导出 —— 测试要改写它们，
# 导出只会造出值拷贝（改门面不改子模块），入口是 `provider_gen.state.MAX_AGNES_*`。
# `_http` 本身**不**在这里 re-export —— 它是可替换的打桩面，只活在 httpc.py 里，
# 外部要用就打 `provider_gen.httpc._http`（门面导出会造出第二个容器，桩静默失效）。
from .imageprov import (  # noqa: F401
    _cap_refs_for_model,
    _cap_video_refs,
    ImageProvider,
    AgnesImageProvider,
    OpenAIImageProvider,
    ArkImageProvider,
    _gw_ref_uri,
    MediaGatewayImageProvider,
    is_reachable,
)
from .comfy import (  # noqa: F401
    _read_models_cfg,
    comfy_ipa_config,
    _comfy_object_options,
    _comfy_nodes,
    _comfy_ckpt,
    comfy_local_ready,
    comfy_ipa_resolve,
    _decode_b64_image,
    upload_comfy_image,
    build_comfy_workflow,
    comfy_submit_and_wait,
    ComfyUIImageProvider,
)
from .videoprov import (  # noqa: F401
    VideoProvider,
    AgnesVideoProvider,
    SeedanceVideoProvider,
    MinimaxVideoProvider,
    MediaGatewayVideoProvider,
    ComfyUIVideoProvider,
    ArkVideoProvider,
)
from .factory import (  # noqa: F401
    build_provider,
    load_pool_for_profile,
)
from .artgen import (  # noqa: F401
    _is_image_path,
    gen_images_from_art,
)
from .cli import (  # noqa: F401
    main,
)

if __name__ == "__main__":
    main()
