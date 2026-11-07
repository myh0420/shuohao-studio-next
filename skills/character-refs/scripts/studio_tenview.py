# -*- coding: utf-8 -*-
"""
studio_tenview.py —— 通用十视图「成功逻辑」生成器（分格生成 + 代码拼贴 + 锚图驱动）。

这是《平安如意渡仙途》项目里打磨出来的十视图方案，已通用化为「读任意 asset.json 即可出图」：
  - 右区六格 = 6 张统一正面、同人、只换表情（平静/微笑/严肃/愤怒/悲伤/思索）
  - 先出标准正面中性锚图，其余表情格以锚图为 extra_body.image 参考图，保证同一张脸
  - 背面图只显示真实背面元素（不镜像正面装饰）
  - 微距道具脱离人体、灰底产品摄影
  - 图生图参考图必须放 extra_body.image（Agnes 接口）

入参：
  python studio_tenview.py <asset.json> [--force] [--concurrency 3] [--only expr]
  asset.json 为 character-refs 生成的角色资产（含 layers / outfits.default）。
输出：
  <asset所在目录(角色 default 目录)>/ten-view.v1.png          （下游 loadCharRefs 读取的规范文件名）
  <asset所在目录(角色 default 目录)>/ten-view-studio.v1.png   （带标签的同源副本，便于人工识别）
  <asset所在目录(角色 default 目录)>/parts-studio/*.png        （各单格素材，可单独重出）
"""
import os
import sys
import json
import time
import argparse
import shutil
import urllib.request
import base64
from concurrent.futures import ThreadPoolExecutor, as_completed

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from PIL import Image, ImageDraw

from studio_tenview_spec import (  # noqa: E402
    CANVAS_W, CANVAS_H, TOP_RATIO, BOT_RATIO, LEFT_RATIO, MID_RATIO, RIGHT_RATIO,
    MID_COLS, RIGHT_GRID, BOTTOM_CELLS, CELL_RATIO, STYLE_SUFFIX,
    MID_CELLS, EXPR_ANCHOR_FRAMING, EXPR_ANCHOR_DESC, EXPR_LOCK, EXPR_CELLS, EXPR_STYLE,
    LEFT_FRAMING, derive_spec,
)

# 出图后端由 config/models.json 的 image_profile 决定（默认 agnes，行为与旧版一致）。
# 支持的 profile：
#   - agnes        Agnes API（图生图参考图放 extra_body.image，文生图用 ratio 字段）
#   - ark / volc   火山方舟 Seedream（图生图参考图放顶层 image，文生图用 size 字段）
#   - openai       GPT Image（OpenAI 兼容，参考图放 image）
#   - comfyui_local ComfyUI 本地工作流（无 key，只文生图；十视图参考图不可用，仅回退出图）
# 注意：不同引擎对「参考图传参协议」「比例/尺寸字段」不同，本模块按 profile 名分流，
# 成功逻辑本身（分格 + 拼贴 + 锚图 + 六正面表情）是引擎无关的、不变。

# 把 CELL_RATIO（"9:16" 等）映射到 ark 的 size 字符串
_RATIO_TO_ARK_SIZE = {
    '9:16': '1024x1792',   # 竖向大头/全身
    '1:1':  '1024x1024',
    '16:9': '1792x1024',   # 横宽微距
}

NEG = ("No text, no watermark, no caption, no border, no UI interface, only one person, "
       "single subject, not a grid, not a collage, not a split screen, "
       "no duplicate heads, correct anatomy, no exaggerated cartoon proportions, "
       "no red flushed face, no blotchy red skin, no sunburn, no westernized face, "
       "no over-the-shoulder glance, no head turned back, no looking back over the shoulder, "
       "no visible face or profile in any BACK view, no 3/4 view in the side view.")


def _find_models_cfg():
    """向上找 config/models.json（studio 项目根）。找不到返回 None。"""
    here = os.path.dirname(os.path.abspath(__file__))
    cur = here
    for _ in range(8):
        cand = os.path.join(cur, 'config', 'models.json')
        if os.path.exists(cand):
            return cand
        cur = os.path.dirname(cur)
    return None


def _resolve_image_backend(profile_override=None):
    """解析出图后端。返回 dict:
    {engine, api_base, endpoint, model_id, api_key, ref_style}
    ref_style: 'extra_body'(agnes) / 'top_image'(ark/openai) / 'comfyui'
    优先级：--profile 显式 > config/models.json 的 image_profile > 环境变量 AGNES_API_KEY > agnes 默认。
    """
    engine = 'agnes'
    api_base = 'https://apihub.agnes-ai.com'
    endpoint = '/v1/images/generations'
    model_id = 'agnes-image-2.5-flash'
    api_key = os.environ.get('AGNES_API_KEY', '')
    ref_style = 'extra_body'

def _find_credentials():
    """向上找 webapp/credentials.json（server 侧多 key 池，enc: 密文由 server 解密；
    这里只能兜底读明文 key，enc: 一律当不可用）。"""
    cur = os.path.dirname(os.path.abspath(__file__))
    for _ in range(8):
        cand = os.path.join(cur, 'webapp', 'credentials.json')
        if os.path.exists(cand):
            return cand
        cur = os.path.dirname(cur)
    return None


def _pick_plain_key(profile):
    """从 credentials.json 取 profile 的 key（只认明文；enc: 密文留给 server 解密）。"""
    cp = _find_credentials()
    if not cp:
        return ''
    try:
        creds = json.load(open(cp, 'r', encoding='utf-8'))
    except Exception:
        return ''
    raw = creds.get(profile)
    if isinstance(raw, list):
        for r in raw:
            if r and not str(r).startswith('enc:'):
                return r
        return ''
    return raw or ''


def _resolve_image_backend(profile_override=None):
    """解析出图后端。返回 dict:
    {engine, api_base, endpoint, model_id, api_key, ref_style}
    ref_style: 'extra_body'(agnes) / 'top_image'(ark/openai) / 'comfyui'
    优先级：--profile 显式 > config/models.json 的 image_profile > 环境变量 AGNES_API_KEY > agnes 默认。
    """
    engine = 'agnes'
    api_base = 'https://apihub.agnes-ai.com'
    endpoint = '/v1/images/generations'
    model_id = 'agnes-image-2.5-flash'
    api_key = os.environ.get('AGNES_API_KEY', '')
    ref_style = 'extra_body'

    # 先取 image_profile（--profile 优先，否则读 models.json defaults.image_profile）
    profile = profile_override
    cfg_path = _find_models_cfg()
    if cfg_path:
        try:
            mcfg = json.load(open(cfg_path, 'r', encoding='utf-8'))
            if profile is None:
                profile = (mcfg.get('defaults', {}) or {}).get('image_profile')
        except Exception:
            mcfg = {}
    if not profile:
        profile = None

    # 按 profile 读 api_base/endpoint/model_id + 解析 key
    if profile and cfg_path:
        try:
            mcfg = json.load(open(cfg_path, 'r', encoding='utf-8'))
        except Exception:
            mcfg = {}
        p = (mcfg.get('profiles', {}) or {}).get(profile, {}) or {}
        mc = p.get('image')
        if mc:
            api_base = (p.get('api_base') or api_base).rstrip('/')
            endpoint = mc.get('endpoint') or endpoint
            model_id = mc.get('model_id') or model_id
            # key 优先级：credentials.json 明文池 > env(env_key) > 原 api_key
            ck = _pick_plain_key(profile)
            if ck:
                api_key = ck
            else:
                env_key = mc.get('env_key') or ''
                if env_key:
                    api_key = os.environ.get(env_key, api_key) or api_key
            engine = profile
        else:
            # 该 profile 不支持 image → 回退 agnes（保持可用性）
            profile = None
            api_key = os.environ.get('AGNES_API_KEY', api_key)

    # 按引擎名定参考图协议
    if profile in ('ark', 'volc', 'ark_image', 'volcano'):
        ref_style = 'top_image'
    elif profile in ('openai',):
        ref_style = 'top_image'
    elif profile == 'comfyui_local':
        ref_style = 'comfyui'
    else:
        ref_style = 'extra_body'  # agnes 及未知默认

    return {
        'engine': engine, 'api_base': api_base, 'endpoint': endpoint,
        'model_id': model_id, 'api_key': api_key, 'ref_style': ref_style,
    }


def build_tasks(spec):
    """产出 [(kind, filename, prompt, ratio), ...]，完全基于派生出的 spec，不写死任何角色。"""
    ident = spec['identity']
    ident_upper = spec['identity_upper']
    tasks = []

    # 左区大头照：用上半身身份 + 可见特征景别锁
    tasks.append(('left', 'left.png',
                  f"{LEFT_FRAMING} Portrait of {ident_upper}. {spec['left_desc']} "
                  f"{STYLE_SUFFIX}",
                  CELL_RATIO['left']))

    # 中区全身三视图（mid3 使用派生出的背面描述）
    for fname, desc in MID_CELLS:
        if fname == 'mid3':
            desc = spec['mid_back']
        tasks.append(('mid', fname + '.png',
                      f"Single framed shot, one person only. {ident} {desc} {STYLE_SUFFIX}",
                      CELL_RATIO['mid']))

    # 右区六格表情：锚图驱动。expr1 = 锚图本身（不单独生成），expr2-6 以锚图为参考图。
    # 提示词里同时显式写明身份（族裔/年龄/性别/脸型），与参考图双重锁定 ——
    # 只靠参考图时模型会把脸漂成另一个人（实测：左区亚裔、表情格漂成深目高鼻）。
    for fname, desc in EXPR_CELLS:
        if desc is None:
            continue
        tasks.append(('expr', fname + '.png',
                      f"{EXPR_LOCK}The subject is {spec['identity_face']}. {desc}. {EXPR_STYLE}",
                      CELL_RATIO['expr']))

    # 底部六格物品微距（已在 spec 里处理成「脱离人体的独立物件」）
    MACRO_SUFFIX = (". Absolutely NO skin, NO scalp, NO hair strands, NO face, NO neck, NO fingers, "
                    "NO arm, NO torso, NO person - the object alone fills the frame. " + STYLE_SUFFIX)
    for i, desc in enumerate(spec['macro'], 1):
        tasks.append(('macro', f'macro{i}.png', desc + MACRO_SUFFIX, CELL_RATIO['macro']))
    return tasks


# 模块级后端（main() 里按 --profile / models.json 解析后填充）
BACKEND = {
    'engine': 'agnes', 'api_base': 'https://apihub.agnes-ai.com',
    'endpoint': '/v1/images/generations', 'model_id': 'agnes-image-2.5-flash',
    'api_key': '', 'ref_style': 'extra_body',
}


def call_api(prompt, ratio, retries=3, ref_path=None, size=None):
    """按 BACKEND 的引擎/参考图协议发出图请求。

    - agnes        ref 走 extra_body.image（数组），文生图走 ratio 字段
    - ark/volc     ref 走顶层 image（数组，Data URI 或 URL），文生图走 size 字段
    - openai       ref 走顶层 image，文生图走 size 字段
    - comfyui_local 只文生图（工作流），ref 不可用 → 忽略 ref_path
    """
    engine = BACKEND['engine']
    api_base = BACKEND['api_base'].rstrip('/')
    endpoint = BACKEND['endpoint']
    model_id = BACKEND['model_id']
    key = BACKEND['api_key']
    ref_style = BACKEND['ref_style']

    # ComfyUI 走本地工作流：无 key、无参考图，只把 prompt 塞进 CLIP 节点
    if ref_style == 'comfyui':
        return _comfyui_generate(prompt, ratio, retries, key)

    full = f"{prompt} {NEG}"
    ref_b64 = None
    if ref_path:
        with open(ref_path, 'rb') as f:
            ref_b64 = base64.b64encode(f.read()).decode('utf-8')
    ref_uri = f"data:image/png;base64,{ref_b64}" if ref_b64 else None
    ark_size = size or _RATIO_TO_ARK_SIZE.get(ratio, '1024x1024')

    if engine in ('ark', 'volc', 'ark_image', 'volcano', 'openai'):
        # 火山 ark / OpenAI 兼容：参考图放顶层 image；文生图/图生图统一用 size
        url = api_base + "/" + endpoint.lstrip("/")
        payload = {"model": model_id, "prompt": full, "n": 1, "size": ark_size}
        if ref_uri:
            payload["image"] = [ref_uri]   # 顶层 image（数组），ARK 官方协议
            payload["response_format"] = "url"
        headers = {'Content-Type': 'application/json', 'Authorization': f'Bearer {key}'}
    else:
        # Agnes：参考图放 extra_body.image；文生图走 ratio 字段
        url = api_base + "/" + endpoint.lstrip("/")
        payload = {"model": model_id, "prompt": full, "n": 1}
        if ref_uri:
            payload['size'] = ark_size
            payload['extra_body'] = {"image": [ref_uri], "response_format": "url"}
        else:
            payload['ratio'] = ratio
        headers = {'Content-Type': 'application/json', 'Authorization': f'Bearer {key}'}

    last_err = None
    body = ''
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                url, data=json.dumps(payload).encode('utf-8'),
                headers=headers, method='POST')
            with urllib.request.urlopen(req, timeout=180) as resp:
                result = json.loads(resp.read().decode('utf-8'))
            item = (result.get('data') or [{}])[0]
            # 兼容 b64_json / url 两种返回
            if item.get('b64_json'):
                img = base64.b64decode(item['b64_json'])
            else:
                img_url = item.get('url')
                if not img_url:
                    raise RuntimeError(f'无图返回: {json.dumps(result)[:200]}')
                img = urllib.request.urlopen(img_url, timeout=120).read()
            if len(img) < 5000:
                raise RuntimeError(f'image too small: {len(img)}B')
            return img
        except Exception as e:
            last_err = e
            try:
                body = e.read().decode()[:200]
            except Exception:
                pass
            if attempt < retries - 1:
                # 503 queue is full / 429：队列层面的问题，短退避没用，拉长到 15s 起
                _busy = ('503' in str(e) or '429' in str(e)
                         or 'queue is full' in body or 'rate' in body.lower())
                wait = (15 * (attempt + 1)) if _busy else (3 * (attempt + 1))
                print(f'      retry {attempt+1}({wait}s): {e} {body}', flush=True)
                time.sleep(wait)
    raise RuntimeError(f'{last_err} {body}')


def _comfyui_generate(prompt, ratio, retries=3, key=None):
    """ComfyUI 本地工作流：空 latent → KSampler → VAE。无 key、无参考图。"""
    h, w = 1024, 1024
    if ratio == '9:16':
        h, w = 1792, 1024
    elif ratio == '16:9':
        h, w = 1024, 1792
    base = BACKEND['api_base'].rstrip('/')
    workflow = {
        "3": {"class_type": "KSampler", "inputs": {"seed": int(time.time()) % 1_000_000_000,
                                                    "steps": 20, "cfg": 7.0, "sampler_name": "euler",
                                                    "scheduler": "normal", "denoise": 1.0,
                                                    "model": ["5", 0], "positive": ["6", 0],
                                                    "negative": ["7", 0], "latent_image": ["10", 0]}},
        "5": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "your_image_model.safetensors"}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt + " " + NEG, "clip": ["5", 1]}},
        "7": {"class_type": "CLIPTextEncode", "inputs": {"text": "worst quality, low quality", "clip": ["5", 1]}},
        "10": {"class_type": "EmptyLatentImage", "inputs": {"batch_size": 1, "height": h, "width": w}},
        "11": {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0], "vae": ["5", 2]}},
        "12": {"class_type": "SaveImage", "inputs": {"images": ["11", 0]}},
    }
    for attempt in range(retries):
        try:
            resp = json.loads(urllib.request.urlopen(
                urllib.request.Request(base + "/prompt", data=json.dumps({"prompt": workflow}).encode(),
                                       headers={"Content-Type": "application/json"}, method="POST"),
                timeout=300).read())
            pid = resp.get("prompt_id")
            if not pid:
                raise RuntimeError("ComfyUI 无 prompt_id: %s" % json.dumps(resp)[:200])
            for _ in range(120):
                hist = json.loads(urllib.request.urlopen(base + "/history/" + pid, timeout=30).read())
                if pid in hist:
                    for node in hist[pid].get("outputs", {}).values():
                        if "images" in node:
                            im = node["images"][0]
                            view = f"{base}/view?filename={im.get('filename')}&subfolder={im.get('subfolder','')}&type={im.get('type','output')}"
                            return urllib.request.urlopen(view, timeout=120).read()
                time.sleep(3)
            raise RuntimeError("ComfyUI 轮询超时")
        except Exception as e:
            if attempt < retries - 1:
                time.sleep(5 * (attempt + 1)); continue
            raise
    raise RuntimeError("ComfyUI 生成失败")


def parts_dir(asset_dir):
    d = os.path.join(asset_dir, 'parts-studio')
    os.makedirs(d, exist_ok=True)
    return d


def ensure_anchor(asset_dir, force, spec, ref_path=None):
    """标准正面中性锚图（= expr1 平静格）。

    ref_path 非空时以该图为参考做图生图 —— 传入左区大头照 left.png 可保证
    锚图（进而整个表情区）与左区是同一张脸；传 None 则纯文生图。
    """
    d = parts_dir(asset_dir)
    anchor = os.path.join(d, 'anchor.png')
    if os.path.exists(anchor) and not force:
        return anchor, 'skip'
    prompt = (f"{EXPR_ANCHOR_FRAMING}Portrait of {spec['identity_face']}. "
              f"{EXPR_ANCHOR_DESC}{EXPR_STYLE}")
    data = call_api(prompt, CELL_RATIO['expr'], ref_path=ref_path, retries=5)
    with open(anchor, 'wb') as f:
        f.write(data)
    return anchor, 'ok'


def run_task(asset_dir, task, force, ref_path=None):
    kind, fname, prompt, ratio = task
    out_path = os.path.join(parts_dir(asset_dir), fname)
    if os.path.exists(out_path) and not force:
        return kind, fname, 'skip', out_path
    try:
        data = call_api(prompt, ratio, ref_path=ref_path, retries=5)
        with open(out_path, 'wb') as f:
            f.write(data)
        return kind, fname, 'ok', out_path
    except Exception as e:
        return kind, fname, f'FAIL {e}', out_path


# ---------------------------------------------------------------- 拼贴（移植自 build_tenview.py）
BG = (238, 238, 240)
GAP = 4


def cover_fit(img, w, h):
    if img is None:
        return None
    iw, ih = img.size
    ratio = max(w / iw, h / ih)
    img = img.resize((int(iw * ratio), int(ih * ratio)), Image.LANCZOS)
    nw, nh = img.size
    left, top = (nw - w) // 2, (nh - h) // 2
    return img.crop((left, top, left + w, top + h))


def placeholder(w, h, text):
    img = Image.new('RGB', (w, h), (214, 214, 218))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, w - 1, h - 1], outline=(170, 170, 175))
    d.text((8, max(0, h // 2 - 6)), text[:24], fill=(90, 90, 95))
    return img


def load_part(parts_dir, name, w, h):
    p = os.path.join(parts_dir, name)
    if os.path.exists(p):
        try:
            return cover_fit(Image.open(p).convert('RGB'), w, h)
        except Exception as e:
            print(f'     素材损坏 {name}: {e}')
    return placeholder(w, h, name)


def composite(asset_dir, out_path):
    pdir = parts_dir(asset_dir)
    canvas = Image.new('RGB', (CANVAS_W, CANVAS_H), BG)
    top_h = int(CANVAS_H * TOP_RATIO)
    left_w = int(CANVAS_W * LEFT_RATIO)
    mid_w = int(CANVAS_W * MID_RATIO)
    right_w = CANVAS_W - left_w - mid_w

    canvas.paste(load_part(pdir, 'left.png', left_w - GAP, top_h - GAP), (0, 0))

    mid_x = left_w
    cell_w = mid_w // MID_COLS
    for i in range(MID_COLS):
        cell = load_part(pdir, f'mid{i+1}.png', cell_w - GAP, top_h - GAP)
        canvas.paste(cell, (mid_x + i * cell_w, 0))

    right_x = left_w + mid_w
    rr, rc = RIGHT_GRID
    cw = right_w // rc
    ch = top_h // rr
    for idx in range(rr * rc):
        r, c = divmod(idx, rc)
        cell = load_part(pdir, f'expr{idx+1}.png', cw - GAP, ch - GAP)
        canvas.paste(cell, (right_x + c * cw, r * ch))

    y = top_h
    bot_h = CANVAS_H - top_h
    bw = CANVAS_W // BOTTOM_CELLS
    for i in range(BOTTOM_CELLS):
        cell = load_part(pdir, f'macro{i+1}.png', bw - GAP, bot_h - GAP)
        canvas.paste(cell, (i * bw, y))

    canvas.save(out_path, 'PNG')
    return out_path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('asset', help='character-refs 生成的 asset.json 路径')
    ap.add_argument('--force', action='store_true')
    ap.add_argument('--concurrency', type=int, default=3)
    ap.add_argument('--outfit', default=None, help='造型 id，缺省取 asset.json 里第一个（通常 default）')
    ap.add_argument('--only', default=None,
                    choices=['left', 'mid', 'expr', 'macro', 'back'])
    ap.add_argument('--profile', default=None,
                    help='出图 profile（config/models.json 里的 image_profile，如 agnes / ark / openai / comfyui_local）。'
                         '缺省读 models.json 的 defaults.image_profile；再无则回退 AGNES_API_KEY 环境变量')
    args = ap.parse_args()

    # 解析出图后端：--profile 显式 > models.json 的 image_profile > AGNES_API_KEY > agnes 默认
    global BACKEND
    BACKEND = _resolve_image_backend(args.profile)
    if not BACKEND['api_key'] and BACKEND['ref_style'] != 'comfyui':
        print('ERR: 缺少 API Key（请配置 %s 对应 profile，或设置 AGNES_API_KEY；ComfyUI 无需 key）'
              % (args.profile or BACKEND['engine'])); sys.exit(1)

    asset_path = os.path.abspath(args.asset)
    if not os.path.exists(asset_path):
        print(f'ERR: 找不到 asset.json: {asset_path}'); sys.exit(1)
    with open(asset_path, 'r', encoding='utf-8') as f:
        asset = json.load(f)
    # 十视图 PNG 与 parts 都要落在 角色/<oid>/  下（下游 loadCharRefs 读 <role>/<oid>/ten-view.v*.png）
    oid = getattr(args, 'outfit', None) or next(iter(asset.get('outfits', {}) or {'default': 1}), 'default')
    asset_dir = os.path.join(os.path.dirname(asset_path), oid)
    os.makedirs(asset_dir, exist_ok=True)
    char_name = asset.get('name', os.path.basename(os.path.dirname(asset_path)))

    spec = derive_spec(asset)
    print(f'角色: {char_name}  | 身份(截前80字): {spec["identity"][:80]}...')
    print(f'  表情格精简身份: {spec["identity_face"][:80]}')

    tasks = build_tasks(spec)
    t0 = time.time()
    total_ok = total_skip = total_fail = 0

    # 表情区需要锚图：先确保标准正面中性锚图存在，expr1(平静) 复制锚图
    # 锚图优先以左区 left.png 为参考（同一张脸）；全量重出（--force）时先同步重出左区，
    # 避免锚图吃到旧图（如性别改过之后旧 left.png 还是旧人）。
    anchor_path = None
    if args.only in (None, 'expr'):
        left_path = os.path.join(parts_dir(asset_dir), 'left.png')
        if args.force or not os.path.exists(left_path):
            left_task = next((t for t in tasks if t[0] == 'left'), None)
            if left_task:
                _k, _fn, left_status, _p = run_task(asset_dir, left_task, force=True)
                tasks.remove(left_task)
                print(f'  左区先行(锚图参考) {left_status} -> {_fn}', flush=True)
        anchor_ref = left_path if os.path.exists(left_path) else None
        anchor_path, a_status = ensure_anchor(asset_dir, args.force, spec, ref_path=anchor_ref)
        print(f'  锚图 {a_status}'
              f'{"(参考:" + os.path.basename(anchor_ref) + ")" if anchor_ref else "(纯文生图)"}'
              f' -> {os.path.basename(anchor_path)}', flush=True)
        expr1 = os.path.join(parts_dir(asset_dir), 'expr1.png')
        shutil.copyfile(anchor_path, expr1)
        print(f'  expr1.png(平静) <- anchor', flush=True)

    if args.only:
        if args.only == 'back':
            tasks = [t for t in tasks if t[1] == 'mid3.png']
        else:
            tasks = [t for t in tasks if t[0] == args.only]

    print(f'\n=== {char_name}  共 {len(tasks)} 格 ===', flush=True)
    with ThreadPoolExecutor(max_workers=args.concurrency) as ex:
        futs = {}
        for t in tasks:
            kind = t[0]
            ref = anchor_path if kind == 'expr' else None
            futs[ex.submit(run_task, asset_dir, t, args.force, ref)] = t
        done = 0
        for fu in as_completed(futs):
            kind, fname, status, path = fu.result()
            done += 1
            if status == 'ok':
                total_ok += 1
                print(f'  [{done}/{len(tasks)}] OK   {fname}', flush=True)
            elif status == 'skip':
                total_skip += 1
                print(f'  [{done}/{len(tasks)}] skip {fname}', flush=True)
            else:
                total_fail += 1
                print(f'  [{done}/{len(tasks)}] !!   {fname}  {status}', flush=True)

    # 拼贴：--only 单区跑完也应重拼（右区/背面更新才能反映到成卡上）；
    # 但仅当全部 15 格素材齐全才拼，避免拿占位灰格覆盖已有成卡。
    _need = (['left.png'] + [f'mid{i}.png' for i in (1, 2, 3)]
             + [f'expr{i}.png' for i in range(1, 7)]
             + [f'macro{i}.png' for i in range(1, BOTTOM_CELLS + 1)])
    _all_parts = all(os.path.exists(os.path.join(parts_dir(asset_dir), n)) for n in _need)
    if _all_parts:
        out1 = os.path.join(asset_dir, 'ten-view.v1.png')
        out2 = os.path.join(asset_dir, 'ten-view-studio.v1.png')
        composite(asset_dir, out1)
        shutil.copyfile(out1, out2)
        print(f'\n完成  ok={total_ok} skip={total_skip} fail={total_fail}  用时 {time.time()-t0:.0f}s')
        print(f'  输出: {out1}')
        print(f'  别名: {out2}')
    else:
        print(f'\n完成(仅 {args.only or "全部"})  ok={total_ok} skip={total_skip} fail={total_fail}'
              f'  用时 {time.time()-t0:.0f}s  (素材未齐，跳过拼贴)')
    # 旧版无论 fail 多少都退出 0 → 上层把「ok=0 skip=13 fail=2、没拼贴」也标成 ✓ 成功，
    # 用户完全看不出十视图其实没做出来。有失败格就明确返回非 0（上层 strict=False 只记 △ 警告，
    # 不会把整个任务判失败），stdout 的逐格日志仍保留。
    if total_fail:
        sys.stderr.write(f'\n有 {total_fail} 格生成失败（多为接口超时/Key 失效），十视图不完整\n')
        sys.exit(2)


if __name__ == '__main__':
    main()
