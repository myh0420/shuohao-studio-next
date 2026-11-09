#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
model_families.py —— 模型「协议族」注册表。

用途：
  ① 在配置页「新增模型」时，按协议族自动填充默认端点 / 模型名 / 提示词模版格式，
     让用户不用手查每家 API 的请求体长什么样；
  ② 给每个 profile 标注底层 engine（provider），让 build_provider 知道用哪套适配代码。

每个 family 的「template」就是对应类型（llm/image/video）的请求体样例（含鉴权头），
前端会原样展示，作为「提示词模版格式」参考。

注意：这里只描述「协议长什么样」，真正的调用逻辑仍在 provider_gen.py / server.py。
"""
import copy

# 各协议族的底层 engine 名（与 provider_gen.build_provider 的 mapping 对齐）
#   agnes  → AgnesImage/VideoProvider
#   openai → OpenAIImageProvider（OpenAI 兼容：GPT / DeepSeek / 智谱 / Kimi / 通义 / 本地 vLLM 等）
#   ark    → ArkImage/VideoProvider（火山方舟 豆包）
#   minimax_h3 → MinimaxVideoProvider
#   seedance   → SeedanceVideoProvider（fal.ai）
#   comfyui_local → ComfyUIImage/VideoProvider

MODEL_FAMILIES = {
    "agnes": {
        "label": "Agnes AI（对话 / 图片 / 视频 一体）",
        "provider": "agnes",
        "auth": "bearer",
        "capabilities": {"llm": True, "image": True, "video": True},
        "defaults": {
            "api_base": "https://apihub.agnes-ai.com",
            "llm": {"endpoint": "/v1/chat/completions", "model_id": "agnes-2.5-flash"},
            "image": {"endpoint": "/v1/images/generations", "model_id": "agnes-image-2.5-flash"},
            "video": {"endpoint": "/v1/videos", "model_id": "agnes-video-2.5-flash"},
        },
        "template": {
            "llm": ("POST {api_base}/v1/chat/completions\n"
                    "Authorization: Bearer <API_KEY>\n"
                    "{\n  \"model\": \"agnes-2.5-flash\",\n"
                    "  \"messages\": [{\"role\": \"user\", \"content\": \"<提示词>\"}],\n"
                    "  \"max_tokens\": 8192\n}"),
            "image": ("POST {api_base}/v1/images/generations\n"
                      "Authorization: Bearer <API_KEY>\n"
                      "{\n  \"model\": \"agnes-image-2.5-flash\",\n"
                      "  \"prompt\": \"<画面描述>\",\n  \"size\": \"1280x720\",\n  \"n\": 1\n}"),
            "video": ("POST {api_base}/v1/videos\n"
                      "Authorization: Bearer <API_KEY>\n"
                      "{\n  \"model\": \"agnes-video-2.5-flash\",\n"
                      "  \"prompt\": \"<镜头描述>\",\n  \"seconds\": \"6\",\n"
                      "  \"size\": \"720P\", \"aspect_ratio\": \"16:9\"\n}"),
        },
        "note": "Agnes 的图/视频接口偶发 503（image queue is full）过载，系统会自动重试并在启用故障转移时切换到备用模型。",
    },
    "openai_compat": {
        "label": "OpenAI 兼容（GPT / DeepSeek / 智谱GLM / Kimi / 通义千问 / 本地 vLLM 等）",
        "provider": "openai",
        "auth": "bearer",
        "capabilities": {"llm": True, "image": True, "video": False},
        "defaults": {
            "api_base": "https://api.openai.com/v1",
            "llm": {"endpoint": "/chat/completions", "model_id": "gpt-4o-mini"},
            "image": {"endpoint": "/images/generations", "model_id": "gpt-image-1"},
        },
        "template": {
            "llm": ("POST {api_base}/chat/completions\n"
                    "Authorization: Bearer <API_KEY>\n"
                    "{\n  \"model\": \"<model_id>\",\n"
                    "  \"messages\": [{\"role\": \"user\", \"content\": \"<提示词>\"}],\n"
                    "  \"max_tokens\": 8192\n}"),
            "image": ("POST {api_base}/images/generations\n"
                      "Authorization: Bearer <API_KEY>\n"
                      "{\n  \"model\": \"<model_id>\",\n  \"prompt\": \"<画面描述>\",\n"
                      "  \"size\": \"1024x1024\", \"n\": 1,\n  \"response_format\": \"b64_json\"\n}"),
        },
        "note": "绝大多数国产 / 开源大模型都提供 OpenAI 兼容端点，把 api_base 换成它们的地址、model_id 换成对应模型即可。视频多数不在该协议下，建议视频用火山 / MiniMax / fal。",
    },
    "volc": {
        "label": "火山方舟（豆包 Seedream 图 / Seedance 视频）",
        "provider": "ark",
        "auth": "bearer",
        "capabilities": {"llm": False, "image": True, "video": True},
        "defaults": {
            "api_base": "https://ark.cn-beijing.volces.com/api/v3",
            "image": {"endpoint": "/images/generations", "model_id": "doubao-seedream-4-5-251128"},
            "video": {"endpoint": "/content/generation", "model_id": "doubao-seedance-2-0-250615"},
        },
        "template": {
            "image": ("POST {api_base}/images/generations\n"
                      "Authorization: Bearer <API_KEY>\n"
                      "{\n  \"model\": \"doubao-seedream-4-5-251128\",\n"
                      "  \"prompt\": \"<画面描述>\",\n  \"size\": \"2K\", \"n\": 1,\n"
                      "  \"response_format\": \"url\"\n}"),
            "video": ("POST {api_base}/content/generation\n"
                      "Authorization: Bearer <API_KEY>\n"
                      "{\n  \"model\": \"doubao-seedance-2-0-250615\",\n"
                      "  \"content\": [{\"type\": \"text\", \"text\": \"<镜头描述>\"}],\n"
                      "  \"duration\": \"6\", \"resolution\": \"720P\"\n}\n"
                      "// 异步：返回 task_id → 轮询 /content/tasks/{task_id} 取 video.url"),
        },
        "note": "豆包 Seedream 图生图参考图走顶层 image 数组；Seedance 视频是异步任务制，系统会轮询直到出片。",
    },
    "minimax_h3": {
        "label": "MiniMax H3（视频）",
        "provider": "minimax_h3",
        "auth": "bearer",
        "capabilities": {"llm": False, "image": False, "video": True},
        "defaults": {
            "api_base": "https://api.minimaxi.com",
            "video": {"endpoint": "/v1/video/generation", "model_id": "h3"},
        },
        "template": {
            "video": ("POST {api_base}/v1/video/generation\n"
                      "Authorization: Bearer <API_KEY>\n"
                      "{\n  \"model\": \"h3\",\n  \"prompt\": \"<镜头描述>\",\n  \"duration\": 6\n}\n"
                      "// 异步：返回 task_id → 轮询 /v1/video/generation/retrieve 取 video_url"),
        },
        "note": "H3 视频为异步任务，系统会自动轮询。",
    },
    "seedance_fal": {
        "label": "Seedance（fal.ai，视频）",
        "provider": "seedance",
        "auth": "key",
        "capabilities": {"llm": False, "image": False, "video": True},
        "defaults": {
            "api_base": "https://fal.run/fal",
            "video": {"endpoint": "/text-to-video", "model_id": "seedance-2.5"},
        },
        "template": {
            "video": ("POST {api_base}/text-to-video\n"
                      "Authorization: Key <API_KEY>\n"
                      "{\n  \"prompt\": \"<镜头描述>\",\n  \"duration\": 6,\n  \"resolution\": \"720P\"\n}\n"
                      "// 返回 status_url 或直接给 video.url；用 Key 鉴权（不是 Bearer）"),
        },
        "note": "fal.ai 用 `Key <key>` 鉴权（不是 Bearer），系统已按此处理。",
    },
    "comfyui_local": {
        "label": "ComfyUI 本地工作流引擎（图 / 视频）",
        "provider": "comfyui_local",
        "auth": "none",
        "capabilities": {"llm": False, "image": True, "video": True},
        "defaults": {
            "api_base": "http://127.0.0.1:8188",
            # 只放最小开关块；完整默认值由 provider_gen.comfy_ipa_config() 补齐，
            # 这样 UI 新建同名 profile 也不会把 IP-Adapter 配置整块冲掉。
            "image": {
                "endpoint": "/prompt",
                "ref_style": "comfyui",
                "ipadapter": {"enabled": False, "faceid": False, "auto_pick": True},
            },
        },
        "template": {
            "image": ("POST {api_base}/prompt\n"
                      "（无鉴权）\n"
                      "{\n  \"prompt\": { /* 工作流 JSON：3=KSampler，5=Checkpoint，6/7=正/负提示词 */ }\n}\n"
                      "// 提交后轮询 /history/{prompt_id} 取图\n"
                      "// 参考图：先 POST /upload/image（文件名加内容哈希前缀防串台）；\n"
                      "//   ipadapter.enabled=true 时追加 20=LoadImage / 21=CLIPVisionLoader /\n"
                      "//   22=IPAdapterModelLoader / 24=IPAdapterApply 做特征级身份锁，\n"
                      "//   默认 false = 明确退化为纯文生图"),
            "video": ("POST {api_base}/prompt\n"
                      "（无鉴权）\n"
                      "{\n  \"prompt\": { /* ComfyUI 视频工作流 JSON */ }\n}\n"
                      "// 提交后轮询 /history/{prompt_id} 取视频"),
        },
        "note": "ComfyUI 是本地工作流引擎，不绑定单一模型，需在界面加载对应模型 / 工作流；无需 API Key。IP-Adapter 接入代码已就绪但默认关闭，启用需 8188 + comfyui_ipadapter_plus + 权重 + 足够显存。",
    },
}


def get_family(family_id):
    return MODEL_FAMILIES.get(family_id)


def list_families():
    return MODEL_FAMILIES


def build_profile_from_family(family_id, name, label, overrides=None):
    """根据协议族 + 用户覆盖项，生成一个可直接写进 config/models.json 的 profile 字典。

    返回的 profile 自带 `provider` 字段（底层 engine 名），build_provider 据此选择适配代码。
    overrides 可含：api_base / env_key / llm{endpoint,model_id} / image{...} / video{...}。
    """
    fam = get_family(family_id)
    if not fam:
        raise ValueError("未知的协议族: %s" % family_id)
    ov = overrides or {}
    prof = {
        "label": label or fam["label"],
        "provider": fam["provider"],
        "api_base": ov.get("api_base") or fam["defaults"].get("api_base", ""),
        "env_key": ov.get("env_key") or None,
    }
    for cap in ("llm", "image", "video"):
        if not fam["capabilities"].get(cap):
            continue
        dflt = fam["defaults"].get(cap, {})
        user = ov.get(cap) or {}
        node = {}
        node["endpoint"] = user.get("endpoint") or dflt.get("endpoint", "")
        node["model_id"] = user.get("model_id") or dflt.get("model_id", "")
        # 保留协议族默认值里的扩展块（如 comfyui_local.image.ipadapter / ref_style）。
        # 以前只保留 endpoint+model_id，UI 新建同名 profile 会把这些块整块冲掉。
        for k, v in dflt.items():
            if k not in ("endpoint", "model_id"):
                node[k] = copy.deepcopy(v)
        prof[cap] = node
    return prof
