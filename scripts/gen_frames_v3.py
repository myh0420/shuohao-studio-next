from pathlib import Path
REPO_ROOT = Path(__file__).resolve().parent.parent
"""
重新生成全部关键帧 - 使用正确的角色十视图和场景图
"""
import json
import os
import urllib.request
import base64
import time

API_KEY = os.environ.get('AGNES_API_KEY', '')
URL = 'https://apihub.agnes-ai.com/v1/images/generations'
BASE_DIR = REPO_ROOT / "output" / "run-1792845435" / "frames"

# Load board.json
with open(REPO_ROOT / "output" / "run-1792845435" / "storyboard" / "board.json", 'r', encoding='utf-8') as f:
    board = json.load(f)

# Scene mapping
SCENE_PATHS = {
    1: REPO_ROOT / "output" / "run-1792845435" / "frames" / "scenes" / "青阳宗演武台.png",
    2: REPO_ROOT / "output" / "run-1792845435" / "frames" / "scenes" / "后山思过崖.png",
    3: REPO_ROOT / "output" / "run-1792845435" / "frames" / "scenes" / "青阳宗主殿.png",
    4: REPO_ROOT / "output" / "run-1792845435" / "frames" / "scenes" / "青阳城上空.png",
}

# Character ten-view mapping - use latest versions
CHAR_TENVIEW = {
    'C01': REPO_ROOT / "output" / "run-1792845435" / "cast" / "平安" / "default" / "ten-view.v29.png",
    'C02': REPO_ROOT / "output" / "run-1792845435" / "cast" / "如意" / "default" / "ten-view.v15.png",
    'C03': REPO_ROOT / "output" / "run-1792845435" / "cast" / "玄衡叟" / "default" / "ten-view.v15.png",
    'C04': REPO_ROOT / "output" / "run-1792845435" / "cast" / "执法长老" / "default" / "ten-view.v21.png",
    'C05': REPO_ROOT / "output" / "run-1792845435" / "cast" / "死士首领" / "default" / "ten-view.v19.png",
}

# 最新 ten-view 的最大修改时间, 用作"已是最新版"的判断基准
MAX_TENVIEW_MTIME = max(os.path.getmtime(p) for p in CHAR_TENVIEW.values() if os.path.exists(p))

def encode_image(path):
    if not path or not os.path.exists(path):
        return None
    with open(path, 'rb') as f:
        return base64.b64encode(f.read()).decode('utf-8')

def generate_frame(ep_num, seg_num, cut_num, cut, scene_idx, characters):
    """生成单个关键帧"""
    frame_desc = cut.get('frame', '')
    scene_name = {1: '青阳宗演武台', 2: '后山思过崖', 3: '青阳宗主殿', 4: '青阳城上空'}.get(scene_idx, '修仙场景')

    # Build prompt - include character names
    char_names = []
    for c in characters:
        if c in CHAR_TENVIEW:
            # Get character name from CAST_DIR
            pass

    # Simple approach: use first character as main reference
    main_char = characters[0] if characters else 'C01'

    prompt = f'{frame_desc}，场景：{scene_name}，16:9，电影写实摄影质感，仙侠古风，8K'

    # Use character ten-view as reference
    ref_b64 = None
    char_path = CHAR_TENVIEW.get(main_char)
    if char_path and os.path.exists(char_path):
        ref_b64 = encode_image(char_path)

    payload = {
        'model': 'agnes-image-2.5-flash',
        'prompt': prompt,
        'size': '1248x704',
        'ratio': '16:9',
        'n': 1
    }

    if ref_b64:
        # 图生图参考图必须放在 extra_body.image（数组，Data URI 或 URL）。
        # 放在顶层 image 字段会被静默忽略 —— 这正是之前关键帧没吃到十视图参考图的根因。
        payload['extra_body'] = {
            'image': [f'data:image/png;base64,{ref_b64}'],
            'response_format': 'url',
        }

    req = urllib.request.Request(
        URL,
        data=json.dumps(payload).encode('utf-8'),
        headers={
            'Content-Type': 'application/json',
            'Authorization': f'Bearer {API_KEY}'
        },
        method='POST'
    )

    last_err = ''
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
        except Exception as e:
            last_err = str(e)
            time.sleep(3)
    return False, last_err

def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument('--ep', default=None, help='只生成指定集，逗号分隔，如 1 或 1,2')
    args = ap.parse_args()
    ep_filter = None
    if args.ep:
        ep_filter = set(int(x) for x in args.ep.split(',') if x.strip())

    print('=' * 70)
    print('重新生成关键帧' + (f'（仅第 {args.ep} 集）' if ep_filter else '（全部）'))
    print('=' * 70)

    total = 0
    success = 0
    failed = []

    for ep in board['episodes']:
        ep_num = ep['ep']
        if ep_filter and ep_num not in ep_filter:
            continue
        print(f'\n=== 第{ep_num}集 ===')

        for seg_idx, seg in enumerate(ep['segments']):
            seg_num = seg_idx + 1
            scene_idx = seg.get('sceneIndex', 1)

            for cut_idx, cut in enumerate(seg.get('cuts', [])):
                cut_num = cut_idx + 1

                # 跳过已用最新 ten-view 生成的帧(避免重复覆盖重跑)
                out_path = os.path.join(BASE_DIR, f'E{ep_num:02d}', f's{seg_num:02d}', f'f{cut_num:02d}.png')
                if os.path.exists(out_path) and os.path.getmtime(out_path) > MAX_TENVIEW_MTIME:
                    total += 1
                    success += 1
                    print(f'  段{seg_num} 镜{cut_num} [场景{scene_idx}] 跳过(已有最新版)')
                    continue

                total += 1

                # Get characters from cut
                characters = cut.get('characters', ['C01'])

                print(f'  段{seg_num} 镜{cut_num} [场景{scene_idx}]...', end=' ')

                ok, result = generate_frame(ep_num, seg_num, cut_num, cut, scene_idx, characters)

                if ok:
                    success += 1
                    print(f'✓')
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
