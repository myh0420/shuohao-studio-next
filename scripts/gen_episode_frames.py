from pathlib import Path
REPO_ROOT = Path(__file__).resolve().parent.parent
import json, os, urllib.request, time

API_KEY = os.environ.get('AGNES_API_KEY', '')
URL = 'https://apihub.agnes-ai.com/v1/images/generations'
BASE_DIR = REPO_ROOT / "output" / "run-1792845435" / "frames"

# Load board.json
with open(REPO_ROOT / "output" / "run-1792845435" / "storyboard" / "board.json", 'r', encoding='utf-8') as f:
    board = json.load(f)

ep1 = board['episodes'][0]
ep_num = ep1['ep']
print(f"生成第{ep_num}集关键帧")

# Create episode directory
ep_dir = os.path.join(BASE_DIR, f'E{ep_num:02d}')
os.makedirs(ep_dir, exist_ok=True)

frame_count = 0
for seg_idx, segment in enumerate(ep1['segments']):
    seg_dir = os.path.join(ep_dir, f's{seg_idx+1:02d}')
    os.makedirs(seg_dir, exist_ok=True)
    
    for cut_idx, cut in enumerate(segment.get('cuts', [])):
        frame_count += 1
        prompt = cut.get('frame', '')
        cut_id = f'f{cut_idx+1:02d}'
        
        print(f"  段{seg_idx+1} 镜{cut_idx+1}: {prompt[:50]}...")
        
        payload = {
            "model": "agnes-image-2.5-flash",
            "prompt": f"{prompt}，16:9，电影写实摄影质感，仙侠古风，8K",
            "size": "1248x704",
            "ratio": "16:9",
            "n": 1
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
        
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                result = json.loads(resp.read().decode('utf-8'))
                img_url = result['data'][0]['url']
                
                img_data = urllib.request.urlopen(img_url, timeout=60).read()
                out_path = os.path.join(seg_dir, f'{cut_id}.png')
                with open(out_path, 'wb') as f:
                    f.write(img_data)
                print(f"    ✓ {out_path}")
        except Exception as e:
            print(f"    ✗ 失败: {e}")
        
        time.sleep(1)  # 避免限流

print(f"\n完成！共生成 {frame_count} 张关键帧")
