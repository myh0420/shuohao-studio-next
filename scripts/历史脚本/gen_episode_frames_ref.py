import json, os, urllib.request, base64, time

API_KEY = os.environ.get('AGNES_API_KEY', '')
URL = 'https://apihub.agnes-ai.com/v1/images/generations'
BASE_DIR = r'E:/mayuh/AI/shuohao-studio-next/output/run-1792845435/frames'

# Load board.json
with open(r'E:/mayuh/AI/shuohao-studio-next/output/run-1792845435/storyboard/board.json', 'r', encoding='utf-8') as f:
    board = json.load(f)

# Load ten-view reference (use 平安's ten-view as default)
ref_path = r'E:/mayuh/AI/shuohao-studio-next/output/run-1792845435/cast/平安/default/ten-view.v19.png'
with open(ref_path, 'rb') as f:
    ref_base64 = base64.b64encode(f.read()).decode('utf-8')

print(f"参考图: {ref_path}")
print(f"参考图大小: {len(ref_base64)} chars")

# Process episodes 2-10
total_frames = 0
for ep_idx in range(1, 10):  # Episodes 2-10 (0-indexed: 1-9)
    ep = board['episodes'][ep_idx]
    ep_num = ep['ep']
    print(f"\n=== 第{ep_num}集 ===")
    
    ep_dir = os.path.join(BASE_DIR, f'E{ep_num:02d}')
    os.makedirs(ep_dir, exist_ok=True)
    
    ep_frames = 0
    for seg_idx, segment in enumerate(ep['segments']):
        seg_dir = os.path.join(ep_dir, f's{seg_idx+1:02d}')
        os.makedirs(seg_dir, exist_ok=True)
        
        for cut_idx, cut in enumerate(segment.get('cuts', [])):
            total_frames += 1
            ep_frames += 1
            prompt = cut.get('frame', '')
            cut_id = f'f{cut_idx+1:02d}'
            
            if cut_idx == 0 and seg_idx == 0:
                print(f"  段{seg_idx+1} 镜{cut_idx+1}: {prompt[:40]}...")
            
            payload = {
                "model": "agnes-image-2.5-flash",
                "prompt": f"{prompt}，16:9，电影写实摄影质感，仙侠古风，8K",
                "size": "1248x704",
                "ratio": "16:9",
                "n": 1,
                "image": ref_base64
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
                with urllib.request.urlopen(req, timeout=180) as resp:
                    result = json.loads(resp.read().decode('utf-8'))
                    img_url = result['data'][0]['url']
                    
                    img_data = urllib.request.urlopen(img_url, timeout=60).read()
                    out_path = os.path.join(seg_dir, f'{cut_id}.png')
                    with open(out_path, 'wb') as f:
                        f.write(img_data)
                    
                    if cut_idx == 0 and seg_idx == 0:
                        print(f"    ✓ {out_path}")
            except Exception as e:
                print(f"    ✗ 失败: {e}")
            
            time.sleep(1)
    
    print(f"  第{ep_num}集完成: {ep_frames}张")
    time.sleep(2)

print(f"\n=== 全部完成 ===")
print(f"总生成: {total_frames} 张关键帧")
