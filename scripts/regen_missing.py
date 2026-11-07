#!/usr/bin/env python3
from pathlib import Path
REPO_ROOT = Path(__file__).resolve().parent.parent
# -*- coding: utf-8 -*-
"""仅重新生成缺失的帧（修复characters后）"""
import json, os, sys, time, urllib.request, base64

BASE_DIR = REPO_ROOT / "output" / "run-1792845435" / "frames"
BOARD = REPO_ROOT / "output" / "run-1792845435" / "storyboard" / "board.json"
TENVIEW_DIR = REPO_ROOT / "output" / "run-1792845435" / "cast"
API_KEY = os.environ.get('AGNES_API_KEY', '')
URL = 'https://apihub.agnes-ai.com/v1/images/generations'

SCENE_MAP = {
    1: ('青阳宗演武台', 1),
    2: ('后山思过崖', 2),
    3: ('青阳宗主殿', 3),
    4: ('青阳城上空', 4),
}

CHAR_TENVIEW = {
    # 统一指向 v2 分块拼贴版；背面图修正后（不再把正面吊坠镜像到背面）
    # 表情格重画：悲伤/思索拉开差异、玄衡叟愤怒回退到 v11 原始张嘴版(用户指定) -> v29/v15/v15/v21/v19
    'C01': f'{TENVIEW_DIR}/平安/default/ten-view.v29.png',
    'C02': f'{TENVIEW_DIR}/如意/default/ten-view.v15.png',
    'C03': f'{TENVIEW_DIR}/玄衡叟/default/ten-view.v15.png',
    'C04': f'{TENVIEW_DIR}/执法长老/default/ten-view.v21.png',
    'C05': f'{TENVIEW_DIR}/死士首领/default/ten-view.v19.png',
}

CHAR_NAME = {'C01': '平安', 'C02': '如意', 'C03': '玄衡叟', 'C04': '执法长老', 'C05': '死士首领'}

def encode_image(path):
    if not path or not os.path.exists(path):
        return None
    with open(path, 'rb') as f:
        return base64.b64encode(f.read()).decode()

def generate_frame(ep_num, seg_num, cut_num, cut, scene_idx, characters):
    scene_name = SCENE_MAP.get(int(scene_idx), ('未知场景', 1))[0]
    char_desc = '、'.join([CHAR_NAME.get(c, c) for c in characters])
    
    prompt = f'{cut.get("frame", "")}，角色：{char_desc}，场景：{scene_name}，16:9，电影写实摄影质感，仙侠古风，8K'
    ref_b64 = encode_image(CHAR_TENVIEW.get(characters[0])) if characters else None
    
    payload = {
        'model': 'agnes-image-2.5-flash',
        'prompt': prompt,
        'size': '1248x704',
        'ratio': '16:9',
        'n': 1
    }
    if ref_b64:
        # 图生图参考图必须放在 extra_body.image（数组，Data URI），
        # 放在顶层 image 字段会被静默忽略（之前关键帧没吃到参考图的根因）
        payload['extra_body'] = {
            'image': [f'data:image/png;base64,{ref_b64}'],
            'response_format': 'url',
        }
    
    req = urllib.request.Request(
        URL,
        data=json.dumps(payload).encode('utf-8'),
        headers={'Content-Type': 'application/json', 'Authorization': f'Bearer {API_KEY}'},
        method='POST'
    )
    
    last_error = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=240) as resp:
                result = json.loads(resp.read().decode('utf-8'))
                img_url = result['data'][0]['url']
                img_data = urllib.request.urlopen(img_url, timeout=120).read()
                out_path = os.path.join(BASE_DIR, f'E{ep_num:02d}', f's{seg_num:02d}', f'f{cut_num:02d}.png')
                os.makedirs(os.path.dirname(out_path), exist_ok=True)
                with open(out_path, 'wb') as f:
                    f.write(img_data)
                return True, out_path
        except Exception as err:
            last_error = err
            time.sleep(3)
    return False, str(last_error) if last_error else 'unknown error'

def infer_characters(frame_text):
    """根据 frame 描述推断应包含的角色"""
    found = set()
    if '平安' in frame_text: found.add('C01')
    if any(k in frame_text for k in ['如意','师妹','她','少女','女子']): found.add('C02')
    if any(k in frame_text for k in ['玄衡叟','宗主','为师','老者','白发','光头','蓝袍','灰袍']): found.add('C03')
    if '执法长老' in frame_text: found.add('C04')
    if any(k in frame_text for k in ['死士首领','死士','面具','凶手','短刃']): found.add('C05')
    if not found and ('他' in frame_text or '少年' in frame_text or '男子' in frame_text or '青衣' in frame_text):
        found.add('C01')
    return sorted(found)

def main():
    print('=' * 70)
    print('重新生成缺失的关键帧')
    print('=' * 70)

    with open(BOARD, encoding='utf-8') as f:
        board = json.load(f)

    total = 0
    success = 0
    failed = []

    for ep in board['episodes']:
        ep_num = ep['ep']
        print(f'\n=== 第{ep_num}集 ===')

        for seg_idx, seg in enumerate(ep['segments']):
            seg_num = seg_idx + 1
            scene_idx = seg.get('sceneIndex', 1)

            for cut_idx, cut in enumerate(seg.get('cuts', [])):
                cut_num = cut_idx + 1

                out_path = os.path.join(BASE_DIR, f'E{ep_num:02d}', f's{seg_num:02d}', f'f{cut_num:02d}.png')

                # 跳过已存在的帧
                if os.path.exists(out_path):
                    total += 1
                    success += 1
                    print(f'  段{seg_num} 镜{cut_num} [场景{scene_idx}] 跳过(已有)')
                    continue

                total += 1
                # 修复空 characters：根据 frame 描述推断
                characters = cut.get('characters') or []
                if not characters:
                    characters = infer_characters(cut.get('frame', ''))
                    if characters:
                        cut['characters'] = characters
                        print(f'  段{seg_num} 镜{cut_num} [场景{scene_idx}] 推断角色: {characters}')

                print(f'  段{seg_num} 镜{cut_num} [场景{scene_idx}]...', end=' ')

                ok, result = generate_frame(ep_num, seg_num, cut_num, cut, scene_idx, characters)

                if ok:
                    success += 1
                    print('✓')
                else:
                    failed.append(f'E{ep_num:02d}/s{seg_num:02d}/f{cut_num:02d}')
                    print(f'✗ {result}')

                time.sleep(1)
    
    print('\n' + '=' * 70)
    print(f'生成完成: {success}/{total} 成功')
    if failed:
        print(f'失败: {len(failed)} 个')
        for f in failed[:10]:
            print(f'  {f}')
    print('=' * 70)

if __name__ == '__main__':
    main()
