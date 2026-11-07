import json, os, urllib.request, base64, time

API_KEY = os.environ.get('AGNES_API_KEY', '')
URL = 'https://apihub.agnes-ai.com/v1/images/generations'
OUT_DIR = r'E:/mayuh/AI/shuohao-studio-next/output/run-1792845435/frames/scenes'
os.makedirs(OUT_DIR, exist_ok=True)

# Scene prompts - pure empty scenes without characters
scenes = [
    {
        "name": "青阳宗演武台",
        "prompt": "空无一人的修仙宗门演武台，巨大的青石平台，四周矗立着红漆木柱，远处有弟子观礼台，天空阴云密布，乌云翻涌，威压如山，无角色人物，纯场景，电影写实摄影质感，仙侠古风，8K"
    },
    {
        "name": "后山思过崖",
        "prompt": "深夜后山思过崖，孤崖悬空，云雾缭绕，幽蓝月光洒落，崖边有石台，崖下黑雾翻涌，无角色人物，纯场景，电影写实摄影质感，仙侠古风，8K"
    },
    {
        "name": "青阳宗主殿",
        "prompt": "巍峨的修仙宗门主殿内部，金色阳光透入殿内，数百弟子跪伏席位空无一人，大殿中央有高台，红色帷幔飘扬，庄严神圣，无角色人物，纯场景，电影写实摄影质感，仙侠古风，8K"
    },
    {
        "name": "青阳城上空",
        "prompt": "修仙世界的古城上空，阴霾密布，乌云翻滚，闪电划破天际，黑气与剑气在空中交汇碰撞，城中建筑清晰可见，天地失衡景象，无角色人物，纯场景，电影写实摄影质感，仙侠古风，8K"
    }
]

print(f"将生成 {len(scenes)} 张纯场景图（无角色）\n")

for i, scene in enumerate(scenes):
    name = scene['name']
    prompt = scene['prompt']

    payload = {
        "model": "agnes-image-2.5-flash",
        "prompt": f"{prompt}，16:9，电影写实摄影质感，仙侠古风，8K",
        "size": "1248x704",
        "ratio": "16:9",
        "n": 1
    }

    print(f"生成场景 {i+1}: {name}")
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
            out_path = os.path.join(OUT_DIR, f'{name}.png')
            with open(out_path, 'wb') as f:
                f.write(img_data)
            print(f"  ✓ 保存: {out_path} ({len(img_data)/1024:.1f} KB)")
    except Exception as e:
        print(f"  ✗ 失败: {e}")

    time.sleep(2)

print("\n场景图生成完成")
