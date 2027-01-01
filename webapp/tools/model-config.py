#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
model-config.py —— 多模型配置管理工具

用法：
  python model-config.py list                   # 列出所有模型
  python model-config.py get <type>             # 获取当前默认模型
  python model-config.py set <type> <profile>   # 设置默认模型
  python model-config.py credentials <profile>  # 设置 API Key
  python model-config.py test <type>            # 测试模型连接

<type> 取值：llm / image / video / vision（⑩ 漂移检测，复用 llm 段）/ tts（⑫ 配音）
支持 profile：
  - agnes           Agnes AI（对话+图片+视频）
  - openai          OpenAI GPT Image（对话+图片）
  - seedance        ByteDance Seedance（视频）
  - minimax_h3      MiniMax H3（视频）
  - comfyui_local   ComfyUI 本地部署（图片）
  - tts-edge / tts-gateway          TTS 引擎（⑫；Agnes 无 TTS 端点，不提供该 profile）
  - free-vision-gateway                 ⑩ 专用视觉模型
"""
import sys
import os
import json
import argparse
from pathlib import Path

# P183：本文件从 webapp/ 挪到 webapp/tools/（判据 R4b 建议的位置）。
# 不能硬写 Path(__file__).parent.parent —— 挪一层之后 CONFIG 会指到 webapp/config（不存在），
# credentials.json 会指到 tools/ 下（读不到用户已经存好的 key）。这里按「是否在 tools/ 下」自适应，
# 以后再挪到更深的目录也只需要改这一个判断。
_HERE = Path(__file__).resolve().parent
_WEBAPP_DIR = _HERE.parent if _HERE.name == "tools" else _HERE
CONFIG_FILE = _WEBAPP_DIR.parent / "config" / "models.json"
CREDENTIALS_FILE = _WEBAPP_DIR / "credentials.json"

MODEL_TYPES = ["llm", "image", "video", "vision", "tts"]
# vision（⑩）复用 profile 的 llm 段，不存在独立的 `vision` 键。
def _cap_key(model_type):
    return "llm" if model_type == "vision" else model_type


def load_config():
    if CONFIG_FILE.exists():
        try:
            return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"profiles": {}, "defaults": {}, "credentials": {}, "proxy": {}}


def load_credentials():
    if CREDENTIALS_FILE.exists():
        try:
            return json.loads(CREDENTIALS_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def save_credentials(creds):
    CREDENTIALS_FILE.write_text(json.dumps(creds, ensure_ascii=False, indent=2), encoding="utf-8")


def get_active_model(model_type):
    """获取当前激活的模型 profile。"""
    cfg = load_config()
    defaults = cfg.get("defaults", {})
    profile_name = defaults.get(f"{model_type}_profile") or defaults.get(f"{model_type}_model")
    if not profile_name:
        return None

    profiles = cfg.get("profiles", {})
    if profile_name not in profiles:
        return None

    profile = profiles[profile_name]
    model_cfg = profile.get(_cap_key(model_type))
    if not model_cfg:
        return None

    # 合并 credentials（可能是单 key 也可能是多 key 列表；支持 enc: 密文）
    creds = load_credentials()
    raw_key = creds.get(profile_name, "") or os.environ.get(model_cfg.get("env_key", ""), "")
    if isinstance(raw_key, list):
        # 多 key 池：展示用第一个，has_key 表示池里至少有一个可用
        shown = raw_key[0] if raw_key else ""
        has_key = bool([k for k in raw_key if k])
    else:
        shown = raw_key
        has_key = bool(raw_key)
    # 不回显完整 key（可能是明文也可能是 enc: 密文），只给个可用于人工核对的掩码
    if isinstance(shown, str) and len(shown) > 12:
        shown = shown[:8] + "…" + shown[-4:]
    entry_plain = shown

    return {
        "name": profile_name,
        "label": profile.get("label", profile_name),
        "api_base": profile.get("api_base", ""),
        "model_id": model_cfg.get("model_id", ""),
        "endpoint": model_cfg.get("endpoint", ""),
        "api_key": entry_plain,
        "has_key": has_key,
        "env_key": model_cfg.get("env_key"),
    }


def list_models():
    """列出所有可用模型。"""
    cfg = load_config()
    profiles = cfg.get("profiles", {})
    defaults = cfg.get("defaults", {})

    print("\n📦 已配置模型:")
    print("=" * 60)

    for name, profile in profiles.items():
        label = profile.get("label", name)
        llm_ok = "✓" if profile.get("llm") else "✗"
        image_ok = "✓" if profile.get("image") else "✗"
        video_ok = "✓" if profile.get("video") else "✗"
        tts_ok = "✓" if profile.get("tts") else "✗"
        vis = (profile.get("llm") or {}).get("vision", None)
        vis_ok = "✓" if vis is True else ("✗" if vis is False else "?")
        active_llm = " ← 对话默认" if defaults.get("llm_profile") == name else ""
        active_img = " ← 图片默认" if defaults.get("image_profile") == name else ""
        active_vid = " ← 视频默认" if defaults.get("video_profile") == name else ""
        active_vis = " ← ⑩视觉默认" if defaults.get("vision_profile") == name else ""
        active_tts = " ← ⑫TTS默认" if defaults.get("tts_profile") == name else ""
        print(f"  [{name}] {label}  对话:{llm_ok}  图片:{image_ok}  视频:{video_ok}  视觉:{vis_ok}  TTS:{tts_ok}"
              f"{active_llm}{active_img}{active_vid}{active_vis}{active_tts}")

    print("\n⚙️  当前默认:")
    print(f"  对话生成: {defaults.get('llm_profile', '未设置')}")
    print(f"  图片生成: {defaults.get('image_profile', '未设置')}")
    print(f"  视频生成: {defaults.get('video_profile', '未设置')}")
    print(f"  ⑩ 漂移检测视觉: {defaults.get('vision_profile', '未设置')}")
    print(f"  ⑫ 配音 TTS: {defaults.get('tts_profile', '未设置')}")
    print()


def set_default(model_type, profile_name):
    """设置默认模型。"""
    cfg = load_config()
    profiles = cfg.get("profiles", {})

    if profile_name not in profiles:
        print(f"错误: 未找到 profile '{profile_name}'", file=sys.stderr)
        print(f"可用: {', '.join(profiles.keys())}", file=sys.stderr)
        return False

    profile = profiles[profile_name]
    if not profile.get(_cap_key(model_type)):
        print(f"错误: profile '{profile_name}' 不支持 {model_type}", file=sys.stderr)
        return False

    cfg.setdefault("defaults", {})
    cfg["defaults"][f"{model_type}_profile"] = profile_name

    # 写回 config
    CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"✓ 已设置 {model_type} 默认模型为 '{profile_name}'")
    return True


def set_credential(profile_name, api_key):
    """设置 API Key。"""
    creds = load_credentials()
    creds[profile_name] = api_key
    save_credentials(creds)

    # 同步到环境变量（仅当前进程）
    cfg = load_config()
    profile = cfg.get("profiles", {}).get(profile_name, {})
    env_key = profile.get("image", {}).get("env_key") or profile.get("video", {}).get("env_key")
    if env_key:
        os.environ[env_key] = api_key
        print(f"✓ 已设置 {profile_name} API Key（同时写入环境变量 {env_key}）")
    else:
        print(f"✓ 已保存 {profile_name} API Key")


def test_model(model_type):
    """测试模型连接。"""
    model = get_active_model(model_type)
    if not model:
        print(f"错误: 未配置 {model_type} 模型", file=sys.stderr)
        return False

    print(f"\n🧪 测试 {model['label']} ({model_type})...")
    print(f"   API: {model['api_base']}{model['endpoint']}")
    print(f"   模型: {model['model_id']}")
    print(f"   Key: {'已设置' if model['has_key'] else '未设置'}")

    if not model["has_key"]:
        print("⚠ 缺少 API Key，跳过实际请求")
        return False

    # 实际测试（对话 / 图片）
    if model_type == "llm":
        try:
            import urllib.request
            payload = json.dumps({
                "model": model["model_id"],
                "messages": [{"role": "user", "content": "say OK"}],
                "max_tokens": 8,
            }).encode()
            req = urllib.request.Request(
                model["api_base"] + model["endpoint"],
                data=payload,
                headers={
                    "Authorization": f"Bearer {model['api_key']}",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=20) as resp:
                result = json.loads(resp.read())
                print(f"✓ 连接成功: {resp.status}")
                return True
        except Exception as e:
            print(f"✗ 连接失败: {e}")
            return False

    if model_type == "image":
        try:
            import urllib.request
            payload = json.dumps({
                "model": model["model_id"],
                "prompt": "test",
                "size": "1024x1024",
                "n": 1,
            }).encode()
            req = urllib.request.Request(
                model["api_base"] + model["endpoint"],
                data=payload,
                headers={
                    "Authorization": f"Bearer {model['api_key']}",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                result = json.loads(resp.read())
                print(f"✓ 连接成功: {resp.status}")
                return True
        except Exception as e:
            print(f"✗ 连接失败: {e}")
            return False

    print("（视频模型暂不支持连接测试，跳过）")
    return None


def main():
    ap = argparse.ArgumentParser(description="多模型配置管理")
    sub = ap.add_subparsers(dest="cmd", help="子命令")

    # list
    sub.add_parser("list", help="列出所有模型")

    # get
    get_p = sub.add_parser("get", help="获取当前默认模型")
    get_p.add_argument("type", choices=MODEL_TYPES, help="模型类型")

    # set
    set_p = sub.add_parser("set", help="设置默认模型")
    set_p.add_argument("type", choices=MODEL_TYPES, help="模型类型")
    set_p.add_argument("profile", help="Profile 名称")

    # credentials
    cred_p = sub.add_parser("credentials", help="设置 API Key")
    cred_p.add_argument("profile", help="Profile 名称")
    cred_p.add_argument("key", nargs="?", help="API Key（不提供则从环境变量读取）")
    cred_p.add_argument("--env", action="store_true", help="从当前环境变量读取")

    # test
    test_p = sub.add_parser("test", help="测试模型连接")
    test_p.add_argument("type", choices=MODEL_TYPES, help="模型类型")

    args = ap.parse_args()

    if args.cmd == "list":
        list_models()
    elif args.cmd == "get":
        model = get_active_model(args.type)
        if model:
            print(json.dumps(model, ensure_ascii=False, indent=2))
        else:
            print(f"未设置 {args.type} 默认模型")
            sys.exit(1)
    elif args.cmd == "set":
        set_default(args.type, args.profile)
    elif args.cmd == "credentials":
        key = args.key
        if args.env:
            cfg = load_config()
            profile = cfg.get("profiles", {}).get(args.profile, {})
            env_key = profile.get("image", {}).get("env_key") or profile.get("video", {}).get("env_key")
            if env_key:
                key = os.environ.get(env_key, "")
        if not key:
            key = input(f"请输入 {args.profile} 的 API Key: ").strip()
        set_credential(args.profile, key)
    elif args.cmd == "test":
        ok = test_model(args.type)
        sys.exit(0 if ok is not False else 1)
    else:
        ap.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
