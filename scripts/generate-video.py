#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
generate-video.py —— 调用视频生成 API，支持 Agnes AI 和 ComfyUI。

用法：
  python generate-video.py --prompt <prompt.txt> --out <video.mp4> [--duration 5] [--resolution 720P]
  python generate-video.py --segment <seedance.md> --refs <ref-map.json> --outdir <frames/ep1>
  python generate-video.py --comfyui --prompt <prompt.txt> --out <video.mp4>

依赖：标准库 + AGNES_API_KEY 环境变量 + HTTPS_PROXY（本机本地代理）。
      ComfyUI 需要启动本地服务（默认 127.0.0.1:8188）。
"""
import sys
import os
import re
import json
import time
import base64
import argparse
import urllib.request
import urllib.error
from PIL import Image

API_BASE = "https://apihub.agnes-ai.com"
VIDEO_URL = f"{API_BASE}/v1/videos"
POLL_URL = f"{API_BASE}/agnesapi"
MODEL = "agnes-video-2.5-flash"
COMFYUI_URL = "http://127.0.0.1:8188"


def _post_json(url, payload, headers, tries=8):
    """提交视频生成请求，处理限流重试。"""
    body = dict(payload)
    data = json.dumps(body).encode("utf-8")
    last = None
    for i in range(tries):
        req = urllib.request.Request(
            url,
            data=data,
            headers=headers,
            method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=300) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            txt = e.read().decode("utf-8", "replace")
            last = "HTTP %s: %s" % (e.code, txt[:300])
            if e.code in (429, 503):
                wait = min(30 * (i + 1), 150)
                sys.stderr.write("  限流 %s，%ds 后重试(%d/%d)\n" % (e.code, wait, i + 1, tries))
                time.sleep(wait)
                continue
            raise
        except Exception as e:
            last = str(e)
            time.sleep(8 * (i + 1))
    raise RuntimeError("重试耗尽: %s" % last)


def _poll_video(video_id, headers, max_wait=600):
    """轮询视频生成结果，直到完成或超时。"""
    import urllib.parse
    params = urllib.parse.urlencode({
        "video_id": video_id,
        "model_name": MODEL
    })
    url = "%s?%s" % (POLL_URL, params)
    start = time.time()
    for _ in range(60):  # 最多等 600 秒
        if time.time() - start > max_wait:
            raise RuntimeError("视频生成超时（%ds）" % max_wait)
        try:
            req = urllib.request.Request(url, headers=headers, method="GET")
            with urllib.request.urlopen(req, timeout=60) as resp:
                result = json.loads(resp.read().decode("utf-8"))
                video_url = (result.get("video_url")
                             or result.get("output_url")
                             or result.get("url"))
                if video_url:
                    return video_url
                if result.get("status") == "failed":
                    raise RuntimeError("视频生成失败: %s" % result.get("error", ""))
        except urllib.error.HTTPError as e:
            if e.code in (429, 503):
                time.sleep(10)
                continue
            raise
        except Exception:
            pass
        time.sleep(10)
    raise RuntimeError("轮询超时")


def download_video(url, out_path, headers):
    """下载视频文件。"""
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=600) as resp:
        data = resp.read()
    with open(out_path, "wb") as f:
        f.write(data)
    return len(data)


# ─────────────────────────────────────────────────────
# ComfyUI 后端
# ─────────────────────────────────────────────────────

def comfyui_post(url, payload, tries=8):
    """向 ComfyUI 提交请求，处理重试。"""
    data = json.dumps(payload).encode("utf-8")
    last = None
    for i in range(tries):
        req = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=300) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            txt = e.read().decode("utf-8", "replace")
            last = "HTTP %s: %s" % (e.code, txt[:300])
            if e.code in (429, 503):
                wait = min(30 * (i + 1), 150)
                sys.stderr.write("  限流 %s，%ds 后重试(%d/%d)\n" % (e.code, wait, i + 1, tries))
                time.sleep(wait)
                continue
            raise
        except Exception as e:
            last = str(e)
            time.sleep(8 * (i + 1))
    raise RuntimeError("重试耗尽: %s" % last)


def comfyui_get(url):
    """向 ComfyUI 发起 GET 请求。"""
    req = urllib.request.Request(url, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def generate_comfyui(prompt, out_path, duration=5, resolution="720P", aspect="16:9", comfyui_url=None, dry_run=False, grade=False):
    """
    使用 ComfyUI 生成视频。
    
    注意：这需要用户在 ComfyUI 界面配置好视频生成工作流（如 SVD、AnimateDiff、Wan2.1 等）。
    本脚本会提交一个包含提示词的 prompt，等待 ComfyUI 完成后下载视频。
    """
    if comfyui_url is None:
        comfyui_url = COMFYUI_URL
    
    # 构建 ComfyUI 工作流（简化版，实际需要用户配置对应工作流）
    workflow = {
        "3": {  # KSampler
            "class_type": "KSampler",
            "inputs": {
                "seed": int(time.time()) % 1000000000,
                "steps": 20,
                "cfg": 2.5,
                "sampler_name": "euler",
                "scheduler": "normal",
                "denoise": 1.0,
                "model": ["5", 0],
                "positive": ["6", 0],
                "negative": ["7", 0],
                "latent_image": ["10", 0]
            }
        },
        "5": {  # ModelLoader（用户需要在 ComfyUI 界面配置）
            "class_type": "CheckpointLoaderSimple",
            "inputs": {
                "ckpt_name": "your_video_model.safetensors"
            }
        },
        "6": {  # CLIPTextEncode - Positive
            "class_type": "CLIPTextEncode",
            "inputs": {
                "text": prompt,
                "clip": ["5", 1]
            }
        },
        "7": {  # CLIPTextEncode - Negative
            "class_type": "CLIPTextEncode",
            "inputs": {
                "text": "worst quality, low quality, blurry, distorted, deformed",
                "clip": ["5", 1]
            }
        },
        "10": {  # EmptySDVideoLatentImage
            "class_type": "EmptySDVideoLatentImage",
            "inputs": {
                "batch_size": 1,
                "height": 544 if resolution == "720P" else 720,
                "width": 960 if aspect == "16:9" else 544,
                "frames": duration * 8  # 假设 8fps
            }
        },
        "11": {  # VAEDecode
            "class_type": "VAEDecode",
            "inputs": {
                "samples": ["3", 0],
                "vae": ["5", 2]
            }
        },
        "12": {  # SaveVideo
            "class_type": "SaveVideo",
            "inputs": {
                "frames": ["11", 0],
                "filename_prefix": out_path.replace(".mp4", "").split("/")[-1]
            }
        }
    }
    
    if dry_run:
        print("=== ComfyUI 工作流（预览）===")
        print(json.dumps(workflow, indent=2, ensure_ascii=False))
        print("=" * 40)
        return True
    
    # 提交 prompt
    sys.stderr.write("提交 ComfyUI 视频生成请求...\n")
    try:
        resp = comfyui_post(f"{comfyui_url}/prompt", {"prompt": workflow})
    except Exception as e:
        print("错误：提交失败：%s" % e, file=sys.stderr)
        return False
    
    prompt_id = resp.get("prompt_id")
    if not prompt_id:
        print("错误：响应中无 prompt_id: %s" % json.dumps(resp, ensure_ascii=False)[:400], file=sys.stderr)
        return False
    
    sys.stderr.write("视频生成任务已提交，prompt_id=%s\n" % prompt_id)
    sys.stderr.write("正在轮询结果...\n")
    
    # 轮询完成状态
    start = time.time()
    max_wait = 600  # 10 分钟
    while time.time() - start < max_wait:
        try:
            history = comfyui_get(f"{comfyui_url}/history/{prompt_id}")
            if prompt_id in history:
                outputs = history[prompt_id].get("outputs", {})
                # 查找视频输出
                for node_id, node_output in outputs.items():
                    if "videos" in node_output:
                        for video_info in node_output["videos"]:
                            video_path = video_info.get("filename", "")
                            video_subfolder = video_info.get("subfolder", "")
                            video_type = video_info.get("type", "output")
                            
                            # 构建完整路径并下载
                            full_url = "%s/view?filename=%s&subfolder=%s&type=%s" % (
                                comfyui_url, video_path, video_subfolder, video_type
                            )
                            sys.stderr.write("✓ 视频已生成：%s\n" % full_url)
                            
                            if out_path:
                                try:
                                    req = urllib.request.Request(full_url)
                                    with urllib.request.urlopen(req, timeout=600) as resp:
                                        data = resp.read()
                                    with open(out_path, "wb") as f:
                                        f.write(data)
                                    sys.stderr.write("✓ 已下载到 %s（%d bytes）\n" % (out_path, len(data)))
                                    if grade:
                                        apply_cinematic_grade(out_path, grade)
                                except Exception as e:
                                    print("下载失败：%s" % e, file=sys.stderr)
                                    return False
                            return True
                sys.stderr.write("等待完成...\n")
        except Exception as e:
            sys.stderr.write("轮询错误：%s，继续等待...\n" % e)
        
        time.sleep(5)
    
    print("错误：视频生成超时", file=sys.stderr)
    return False


def apply_cinematic_grade(out_path, grade):
    """若 grade 为真，对 out_path 原地叠加电影质感（去 AI 图感），返回是否成功。"""
    if not grade:
        return True
    _here = os.path.dirname(os.path.abspath(__file__))
    if _here not in sys.path:
        sys.path.insert(0, _here)
    try:
        from grade_concat import _find_ffmpeg, _grade_single_clip
    except Exception as e:
        print("警告：无法加载 grade_concat（%s），跳过电影质感" % e, file=sys.stderr)
        return False
    ff = _find_ffmpeg()
    if not ff:
        print("警告：未找到 ffmpeg，跳过电影质感", file=sys.stderr)
        return False
    ok = _grade_single_clip(ff, out_path, out_path, steps=[], name="grade", grade=True)
    if ok:
        sys.stderr.write("✓ 已叠加电影质感（去 AI 图感）\n")
    else:
        sys.stderr.write("⚠ 电影质感编码失败，保留原片\n")
    return ok


def main():
    ap = argparse.ArgumentParser(description='视频生成包装器（支持 Agnes AI 和 ComfyUI）')
    ap.add_argument('--provider', choices=['agnes', 'comfyui'], default='agnes',
                    help='视频生成提供商（默认: agnes）')
    ap.add_argument('--comfyui', action='store_true', dest='provider_comfyui',
                    help='使用 ComfyUI 生成视频（等同于 --provider comfyui）')
    ap.add_argument('--prompt', help='提示词文本文件路径')
    ap.add_argument('--prompt-text', help='直接传入提示词文本')
    ap.add_argument('--out', required=True, help='输出视频路径')
    ap.add_argument('--duration', type=int, default=5, help='时长（秒，4-12）')
    ap.add_argument('--resolution', default="720P", help='分辨率：720P/1080P/1K/2K')
    ap.add_argument('--aspect', default="16:9", help='宽高比：16:9/9:16/1:1')
    ap.add_argument('--segment', help='Seedance 提示词文件（自动解析引用）')
    ap.add_argument('--refs', help='参考图映射 JSON（图片N -> 路径）')
    ap.add_argument('--outdir', help='输出目录（自动创建）')
    ap.add_argument('--dry-run', action='store_true', help='只显示提示词，不生成')
    ap.add_argument('--comfyui-url', default=COMFYUI_URL, help='ComfyUI 地址（默认: http://127.0.0.1:8188）')
    ap.add_argument('--grade', action='store_true',
                    help='下载后用 ffmpeg 叠加电影质感（去 AI 图感）：eq+暗角+逐帧颗粒。默认关闭')
    args = ap.parse_args()

    # 读提示词
    prompt = None
    if args.prompt_text:
        prompt = args.prompt_text
    elif args.prompt:
        with open(args.prompt, encoding='utf-8') as f:
            prompt = f.read().strip()
    elif args.segment:
        # 从 seedance.md 解析
        sys.path.insert(0, os.path.dirname(__file__))
        from convert_to_agnes import parse_seedance, to_agnes_prompt
        with open(args.segment, encoding='utf-8') as f:
            raw = f.read()
        parsed = parse_seedance(raw)
        prompt = to_agnes_prompt(parsed)
    else:
        print("错误：必须指定 --prompt、--prompt-text 或 --segment", file=sys.stderr)
        sys.exit(1)

    # ComfyUI 模式
    if args.provider == 'comfyui' or args.provider_comfyui:
        if not prompt:
            print("错误：ComfyUI 模式需要提示词", file=sys.stderr)
            sys.exit(1)
        success = generate_comfyui(
            prompt=prompt,
            out_path=args.out,
            duration=args.duration,
            resolution=args.resolution,
            aspect=args.aspect,
            comfyui_url=args.comfyui_url,
            dry_run=args.dry_run,
            grade=args.grade
        )
        sys.exit(0 if success else 1)

    # Agnes AI 模式（默认）
    if not os.environ.get("AGNES_API_KEY"):
        print("错误：请设置 AGNES_API_KEY 环境变量", file=sys.stderr)
        sys.exit(2)

    headers = {
        "Authorization": "Bearer " + os.environ["AGNES_API_KEY"],
        "Content-Type": "application/json",
    }

    if args.dry_run:
        print("=== 提示词 ===")
        print(prompt)
        print("=" * 40)
        return

    # 构建请求体
    payload = {
        "model": MODEL,
        "prompt": prompt,
        "mode": "text",
        "seconds": str(max(4, min(12, args.duration))),
        "size": args.resolution,
        "aspect_ratio": args.aspect,
    }

    # 如果有参考图，加入请求
    if args.refs:
        with open(args.refs, encoding='utf-8') as f:
            ref_map = json.load(f)
        sys.stderr.write("注：参考图功能待完善，当前仅用文本提示生成\n")

    # 提交生成
    sys.stderr.write("提交视频生成请求...\n")
    try:
        resp = _post_json(VIDEO_URL, payload, headers)
    except Exception as e:
        print("错误：提交失败：%s" % e, file=sys.stderr)
        sys.exit(1)

    # 解析响应
    video_id = (resp.get("video_id")
                or resp.get("id")
                or (resp.get("data") or [{}])[0].get("id"))
    direct_url = (resp.get("url")
                  or (resp.get("data") or [{}])[0].get("url"))

    if direct_url:
        sys.stderr.write("视频已直接可用：\n")
        sys.stderr.write("%s\n" % direct_url)
        if args.out:
            try:
                size = download_video(direct_url, args.out, headers)
                sys.stderr.write("✓ 已下载到 %s（%d bytes）\n" % (args.out, size))
                apply_cinematic_grade(args.out, args.grade)
            except Exception as e:
                print("下载失败：%s" % e, file=sys.stderr)
        return

    if not video_id:
        print("错误：响应中无 video_id 或 url：%s" % json.dumps(resp, ensure_ascii=False)[:400], file=sys.stderr)
        sys.exit(1)

    sys.stderr.write("视频生成任务已提交，video_id=%s\n" % video_id)
    sys.stderr.write("正在轮询结果...\n")

    try:
        video_url = _poll_video(video_id, headers)
    except Exception as e:
        print("轮询失败：%s" % e, file=sys.stderr)
        sys.exit(1)

    sys.stderr.write("✓ 视频已生成：%s\n" % video_url)

    if args.out:
        try:
            size = download_video(video_url, args.out, headers)
            sys.stderr.write("✓ 已下载到 %s（%d bytes）\n" % (args.out, size))
            apply_cinematic_grade(args.out, args.grade)
        except Exception as e:
            print("下载失败：%s" % e, file=sys.stderr)
            sys.exit(1)
    else:
        print(video_url)


if __name__ == '__main__':
    main()
