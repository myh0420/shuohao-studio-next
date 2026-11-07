from pathlib import Path
REPO_ROOT = Path(__file__).resolve().parent.parent
import json, os, urllib.request, base64, time

API_KEY = os.environ.get('AGNES_API_KEY', '')
URL = 'https://apihub.agnes-ai.com/v1/images/generations'
OUT_DIR = REPO_ROOT / "output" / "run-1792845435" / "frames" / "scenes"
os.makedirs(OUT_DIR, exist_ok=True)

# Load art.json
with open(REPO_ROOT / "output" / "run-1792845435" / "art" / "art.json", 'r', encoding='utf-8') as f:
    art = json.load(f)

scenes = art.get('scenes', [])
print(f"找到 {len(scenes)} 个场景")

for i, scene in enumerate(scenes):
    name = scene.get('name', f'场景{i+1}')
    prompt = scene.get('prompt', '')
    
    payload = {
        "model": "agnes-image-2.5-flash",
        "prompt": f"{prompt}，16:9，电影写实摄影质感，仙侠古风，8K",
        "size": "1248x704",
        "ratio": "16:9",
        "n": 1
    }
    
    print(f"\n生成场景 {i+1}: {name}")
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
            
            # Download
            img_data = urllib.request.urlopen(img_url, timeout=60).read()
            out_path = os.path.join(OUT_DIR, f'{name}.png')
            with open(out_path, 'wb') as f:
                f.write(img_data)
            print(f"  ✓ 保存: {out_path}")
    except Exception as e:
        print(f"  ✗ 失败: {e}")
    
    time.sleep(2)  # 避免API限流

print("\n场景图生成完成")
