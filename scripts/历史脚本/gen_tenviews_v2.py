"""
重新生成所有角色的十视图
"""
import json
import os
import urllib.request
import base64
import time

API_KEY = os.environ.get('AGNES_API_KEY', '')
URL = 'https://apihub.agnes-ai.com/v1/images/generations'
CAST_DIR = r'E:/mayuh/AI/shuohao-studio-next/output/run-1792845435/cast'

# Character ten-view prompts based on their intake.json
TEN_VIEW_PROMPTS = {
    '平安': '''十视图角色设定卡，16:9横画幅，纯白背景。
【左侧区域】全身站立正面照，30岁东亚男性修仙者，乌黑长发高束马尾配银丝镂空发冠，白底青纹交领宽袖长袍，阔腿裤配黑布云纹鞋，腰间悬石刀，神情沉静。
【中间区域】三视图（正面、侧面、背面），同一角色不同角度的全身像。
【右侧区域】六个表情：喜悦、悲伤、愤怒、惊恐、思索、冷漠。
【底部区域】面部微距特写，清晰展现剑眉星目、肤色白皙的面部特征。
仙侠古风，电影写实摄影质感，8K。''',

    '如意': '''十视图角色设定卡，16:9横画幅，纯白背景。
【左侧区域】全身站立正面照，30岁东亚女性修仙者，黑色长直发半扎发髻配玉簪垂珠，白色丝质长袍银线刺绣立领宽袖，白色丝裤配白绣花布鞋，颈间细金链月光石吊坠，神情恬静。
【中间区域】三视图（正面、侧面、背面），同一角色不同角度的全身像。
【右侧区域】六个表情：喜悦、悲伤、愤怒、惊恐、思索、冷漠。
【底部区域】面部微距特写，清晰展现鹅蛋脸、杏仁眼深棕、肤如凝脂的面部特征。
仙侠古风，电影写实摄影质感，8K。''',

    '玄衡叟': '''十视图角色设定卡，16:9横画幅，纯白背景。
【左侧区域】全身站立正面照，72岁东亚老年男性修真者，白色长发及肩低马尾配素木簪，深青色道袍宽袖高交领玉扣系结，灰褐及地长裤配圆头布鞋，颈间哑光黑念珠，蓄白色山羊胡，面容和善但眼神锐利。
【中间区域】三视图（正面、侧面、背面），同一角色不同角度的全身像。
【右侧区域】六个表情：喜悦、悲伤、愤怒、惊恐、思索、冷漠。
【底部区域】面部微距特写，清晰展现饱经风霜的面庞、额纹深邃、深棕带光的眼神。
仙侠古风，电影写实摄影质感，8K。''',

    '执法长老': '''十视图角色设定卡，16:9横画幅，纯白背景。
【左侧区域】全身站立正面照，60岁东亚男性，白发高束道髻配素木簪嵌玉珠，深靛色高领长袍宽袖胸前佩银色执法徽纹绶带，宽腿长裤束入黑色厚底皮靴，颈间黑丝绦方形铜质执法令牌，威严冷峻。
【中间区域】三视图（正面、侧面、背面），同一角色不同角度的全身像。
【右侧区域】六个表情：喜悦、悲伤、愤怒、惊恐、思索、冷漠。
【底部区域】面部微距特写，清晰展现剑眉入鬓、双目锐利、薄唇紧抿的威严面容。
仙侠古风，电影写实摄影质感，8K。''',

    '死士首领': '''十视图角色设定卡，16:9横画幅，纯白背景。
【左侧区域】全身站立正面照，32岁东亚男性，乌黑发质过肩高马尾配黑色皮革发绳，墨黑深炭色叠穿长袍立领紧扣至咽喉，长袖收束紧口，胸前交叉皮革护甲，宽腿深色长裤塞入平底黑色布面战靴脚踝交叉绑带，鼻梁竖疤，表情冷漠。
【中间区域】三视图（正面、侧面、背面），同一角色不同角度的全身像。
【右侧区域】六个表情：喜悦、悲伤、愤怒、惊恐、思索、冷漠。
【底部区域】面部微距特写，清晰展现棱角脸型、高耸颧骨、深邃杏仁眼、鼻梁竖疤。
仙侠古风，电影写实摄影质感，8K。'''
}

def generate_tenview(char_name, prompt):
    """生成单个角色的十视图"""
    char_dir = os.path.join(CAST_DIR, char_name, 'default')
    os.makedirs(char_dir, exist_ok=True)
    
    output_path = os.path.join(char_dir, 'ten-view.v1.png')
    
    payload = {
        "model": "agnes-image-2.5-flash",
        "prompt": prompt,
        "size": "1248x704",
        "ratio": "16:9",
        "n": 1
    }
    
    print(f"生成 {char_name} 的十视图...")
    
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
            with open(output_path, 'wb') as f:
                f.write(img_data)
            print(f"  ✓ 保存: {output_path} ({len(img_data)/1024:.1f} KB)")
            return True
    except Exception as e:
        print(f"  ✗ 失败: {e}")
        return False

def main():
    characters = list(TEN_VIEW_PROMPTS.keys())
    print(f"将生成 {len(characters)} 个角色的十视图\n")
    
    for char in characters:
        prompt = TEN_VIEW_PROMPTS[char]
        success = generate_tenview(char, prompt)
        time.sleep(2)
    
    print("\n十视图生成完成")

if __name__ == '__main__':
    main()
