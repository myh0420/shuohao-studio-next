#!/usr/bin/env python3
from pathlib import Path
REPO_ROOT = Path(__file__).resolve().parent.parent
# -*- coding: utf-8 -*-
"""视频生成自动重试 - 硬编码绝对路径"""

import json
import os
import sys
import time
import urllib.request
import urllib.error
from datetime import datetime

# 硬编码绝对路径
ROOT = REPO_ROOT
RUN_DIR = os.path.join(ROOT, 'output', 'run-1792845435')
BOARD_FILE = os.path.join(RUN_DIR, 'storyboard', 'board.json')
CAST_DIR = os.path.join(RUN_DIR, 'cast')
OUTPUT_DIR = os.path.join(RUN_DIR, 'videos')
LOG_FILE = os.path.join(RUN_DIR, 'video_retry.log')
STATE_FILE = os.path.join(RUN_DIR, 'video_state.json')

API_KEY = os.environ.get('AGNES_API_KEY', '')
API_URL = 'https://apihub.agnes-ai.com/v1/videos'
MODEL = 'agnes-video-2.5-flash'

CHAR_NAMES = {'C01': '平安', 'C02': '如意', 'C03': '玄衡叟', 'C04': '执法长老', 'C05': '死士首领'}
SCENE_NAMES = {1: '青阳宗演武台', 2: '后山思过崖', 3: '青阳宗主殿', 4: '青阳城上空'}

RETRY_INTERVAL = 600  # 10分钟
MAX_ATTEMPTS = 100

os.makedirs(OUTPUT_DIR, exist_ok=True)


def log(msg):
    ts = datetime.now().strftime('%H:%M:%S')
    line = f"[{ts}] {msg}"
    print(line, flush=True)
    with open(LOG_FILE, 'a', encoding='utf-8') as f:
        f.write(line + '\n')


def encode_image(path):
    with open(path, 'rb') as f:
        import base64
        return base64.b64encode(f.read()).decode()


def get_tenview(char_id):
    name = CHAR_NAMES.get(char_id, char_id)
    d = os.path.join(CAST_DIR, name, 'default')
    if os.path.exists(d):
        files = [f for f in os.listdir(d) if f.startswith('ten-view.')]
        if files:
            return os.path.join(d, max(files))
    return None


def submit_video(prompt, refs, duration):
    headers = {
        'Content-Type': 'application/json',
        'Authorization': f'Bearer {API_KEY}'
    }
    payload = {
        'model': MODEL,
        'prompt': prompt,
        'mode': 'text',
        'seconds': str(duration),
        'size': '720P',
        'aspect_ratio': '16:9'
    }
    # 暂时不使用参考图，等API格式确认后再加
    # if refs:
    #     ref_images = []
    #     for cid, path in refs.items():
    #         if path and os.path.exists(path):
    #             ref_images.append({
    #                 'role': 'input_image',
    #                 'image': encode_image(path),
    #                 'description': CHAR_NAMES.get(cid, cid)
    #             })
    #     if ref_images:
    #         payload['images'] = ref_images

    req = urllib.request.Request(API_URL, data=json.dumps(payload).encode(), headers=headers, method='POST')
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        txt = e.read().decode()[:200]
        return {'error': f'HTTP {e.code}: {txt}'}
    except Exception as e:
        return {'error': str(e)[:200]}


def poll_video(video_id, headers, max_wait=600):
    import urllib.parse
    params = urllib.parse.urlencode({'video_id': video_id, 'model_name': MODEL})
    url = f'https://apihub.agnes-ai.com/agnesapi?{params}'
    start = time.time()
    for _ in range(60):
        if time.time() - start > max_wait:
            return None
        try:
            req = urllib.request.Request(url, headers=headers, method='GET')
            with urllib.request.urlopen(req, timeout=60) as resp:
                result = json.loads(resp.read().decode())
                url = result.get('video_url') or result.get('output_url') or result.get('url')
                if url:
                    return url
                if result.get('status') == 'failed':
                    return None
        except:
            pass
        time.sleep(10)
    return None


def download_video(url, out_path, headers):
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=600) as resp:
        data = resp.read()
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, 'wb') as f:
        f.write(data)
    return len(data)


def save_state(state):
    with open(STATE_FILE, 'w', encoding='utf-8') as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, 'r', encoding='utf-8') as f:
            return json.load(f)
    return None


def main():
    log("=" * 60)
    log("视频生成自动重试脚本启动")
    log(f"目标目录: {OUTPUT_DIR}")
    log(f"重试间隔: {RETRY_INTERVAL}s ({RETRY_INTERVAL//60}分钟)")
    log("=" * 60)

    state = load_state()
    if state and state.get('pending'):
        log(f"恢复状态: 已完成 {state.get('done', 0)}/90 段")
        pending = state['pending']
        done_count = state.get('done', 0)
    else:
        with open(BOARD_FILE, 'r', encoding='utf-8') as f:
            board = json.load(f)
        pending = []
        for ep_idx, ep in enumerate(board['episodes'], 1):
            for seg_idx, seg in enumerate(ep.get('segments', []), 1):
                pending.append({
                    'ep': ep_idx,
                    'seg': seg_idx,
                    'scene_idx': seg.get('sceneIndex', 1),
                    'cuts': seg.get('cuts', []),
                    'attempt': 0
                })
        done_count = 0
        log(f"初始化: 共 {len(pending)} 段待生成")

    headers = {'Authorization': f'Bearer {API_KEY}'}
    attempts = 0

    while pending and attempts < MAX_ATTEMPTS:
        attempts += 1
        item = pending[0]
        ep, seg, scene_idx = item['ep'], item['seg'], item['scene_idx']
        scene_name = SCENE_NAMES.get(scene_idx, f'场景{scene_idx}')

        log(f"\n[{attempts}] 尝试 E{ep:02d}/s{seg:02d} ({scene_name}) - 第{item['attempt']+1}次")

        success_this_seg = True
        for cut_idx, cut in enumerate(item['cuts'], 1):
            chars = cut.get('characters', ['C01'])
            char_names = [CHAR_NAMES.get(c, c) for c in chars]
            frame = cut.get('frame', '')
            shot = cut.get('shot', '')
            duration = cut.get('seconds', 4)
            dlg = cut.get('dlg', '')

            prompt = f"{frame}，角色：{', '.join(char_names)}，场景：{scene_name}\n{shot}\n"
            if dlg:
                prompt += f"台词：{dlg}\n"
            prompt += "真人电影感，古装仙侠，写实画质，电影级调色，16:9横画幅"

            refs = {c: get_tenview(c) for c in chars}
            refs = {k: v for k, v in refs.items() if v}

            result = submit_video(prompt, refs, duration)

            if 'error' in result:
                log(f"  镜头{cut_idx} 失败: {result['error']}")
                success_this_seg = False
                break

            video_url = result.get('url') or result.get('video_url')
            video_id = result.get('video_id') or result.get('id')

            if video_url:
                out_path = os.path.join(OUTPUT_DIR, f'E{ep:02d}', f's{seg:02d}', f'f{cut_idx:02d}.mp4')
                try:
                    size = download_video(video_url, out_path, headers)
                    log(f"  镜头{cut_idx} ✓ ({size//1024}KB)")
                except Exception as e:
                    log(f"  镜头{cut_idx} 下载失败: {e}")
                    success_this_seg = False
                    break
            elif video_id:
                log(f"  镜头{cut_idx} 任务已提交: {video_id}")
                final_url = poll_video(video_id, headers)
                if final_url:
                    out_path = os.path.join(OUTPUT_DIR, f'E{ep:02d}', f's{seg:02d}', f'f{cut_idx:02d}.mp4')
                    try:
                        size = download_video(final_url, out_path, headers)
                        log(f"  镜头{cut_idx} ✓ ({size//1024}KB)")
                    except Exception as e:
                        log(f"  镜头{cut_idx} 下载失败: {e}")
                        success_this_seg = False
                        break
                else:
                    log(f"  镜头{cut_idx} 轮询超时")
                    success_this_seg = False
                    break
            else:
                log(f"  镜头{cut_idx} 无结果: {result}")
                success_this_seg = False
                break

        if success_this_seg:
            log(f"  E{ep:02d}/s{seg:02d} ✓ 完成")
            done_count += 1
            pending.pop(0)
            save_state({'done': done_count, 'pending': pending})
            log(f"  进度: {done_count}/{done_count + len(pending)}")
        else:
            item['attempt'] += 1
            log(f"  E{ep:02d}/s{seg:02d} 失败，将重试")
            save_state({'done': done_count, 'pending': pending})

        if pending:
            log(f"  等待 {RETRY_INTERVAL}s...")
            time.sleep(RETRY_INTERVAL)

    if not pending:
        log("\n" + "=" * 60)
        log("✓ 全部视频生成完成!")
        log(f"输出目录: {OUTPUT_DIR}")
        log("=" * 60)
    else:
        log(f"\n达到最大尝试次数，还有 {len(pending)} 段未完成")


if __name__ == '__main__':
    if not API_KEY:
        print("错误: 请设置 AGNES_API_KEY 环境变量")
        sys.exit(1)
    main()
