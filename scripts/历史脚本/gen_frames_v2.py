"""
重新生成全部关键帧 - 使用最新的ten-view版本
"""
import json
import os
import urllib.request
import base64
import time

API_KEY = os.environ.get('AGNES_API_KEY', '')
URL = 'https://apihub.agnes-ai.com/v1/images/generations'
BASE_DIR = r'E:/mayuh/AI/shuohao-studio-next/output/run-1792845435/frames'

# Load board.json
with open(r'E:/mayuh/AI/shuohao-studio-next/output/run-1792845435/storyboard/board.json', 'r', encoding='utf-8') as f:
    board = json.load(f)

# Scene mapping - use scene images as reference
SCENE_PATHS = {
    1: r'E:/mayuh/AI/shuohao-studio-next/output/run-1792845435/frames/scenes/青阳宗演武台.png',
    2: r'E:/mayuh/AI/shuohao-studio-next/output/run-1792845435/frames/scenes/后山思过崖.png',
    3: r'E:/mayuh/AI/shuohao-studio-next/output/run-1792845435/frames/scenes/青阳宗主殿.png',
    4: r'E:/mayuh/AI/shuohao-studio-next/output/run-1792845435/frames/scenes/青阳城上空.png',
}

# Character ten-view mapping - use latest versions
CHAR_TENVIEW = {
    'C01': r'E:/mayuh/AI/shuohao-studio-next/output/run-1792845435/cast/平安/default/ten-view.v20.png',
    'C02': r'E:/mayuh/AI/shuohao-studio-next/output/run-1792845435/cast/如意/default/ten-view.v6.png',
    'C03': r'E:/mayuh/AI/shuohao-studio-next/output/run-1792845435/cast/玄衡叟/default/ten-view.v6.png',
    'C04': r'E:/mayuh/AI/shuohao-studio-next/output/run-1792845435/cast/执法长老/default/ten-view.v9.png',
    'C05': r'E:/mayuh/AI/shuohao-studio-next/output/run-1792845435/cast/死士首领/default/ten-view.v7.png',
}

def encode_image(path):
    if not path or not os.path.exists(path):
        return None
    with open(path, 'rb') as f:
        return base64.b64encode(f.read()).decode('utf-8')

def generate_frame(ep_num, seg_num, cut_num, cut, scene_idx, main_char_id):
    """生成单个关键帧"""
    frame_desc = cut.get('frame', '')
    scene_name = {1: '青阳宗演武台', 2: '后山思过崖', 3: '青阳宗主殿', 4: '青阳城上空'}.get(scene_idx, '修仙场景')
    
    # Build prompt
    prompt = f'{frame_desc}，场景：{scene_name}，16:9，电影写实摄影质感，仙侠古风，8K'
    
    # Prepare references - character reference first, then scene
    ref_b64 = None
    
    # Use character ten-view as primary reference
    char_path = CHAR_TENVIEW.get(main_char_id)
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
        payload['image'] = ref_b64
    
    req = urllib.request.Request(
        URL,
        data=json.dumps(payload).encode('utf-8'),
        headers={
            'Content-Type': 'application/json',
            'Authorization': f'Bearer {API_KEY}'
        },
        method='POST'
    )
    
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            result = json.loads(resp.read().decode('utf-8'))
            img_url = result['data'][0]['url']
            
            img_data = urllib.request.urlopen(img_url, timeout=60).read()
            out_path = os.path.join(BASE_DIR, f'E{ep_num:02d}', f's{seg_num:02d}', f'f{cut_num:02d}.png')
            os.makedirs(os.path.dirname(out_path), exist_ok=True)
            with open(out_path, 'wb') as f:
                f.write(img_data)
            return True, out_path
    except Exception as e:
        return False, str(e)

def main():
    print('=' * 70)
    print('重新生成全部关键帧 - 使用最新ten-view')
    print('=' * 70)
    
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
                total += 1
                
                # Get characters and pick main one
                characters = cut.get('characters', ['C01'])
                main_char = characters[0] if characters else 'C01'
                
                print(f'  段{seg_num} 镜{cut_num} [场景{scene_idx}]...', end=' ')
                
                ok, result = generate_frame(ep_num, seg_num, cut_num, cut, scene_idx, main_char)
                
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
