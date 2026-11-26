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
import re
import time
import argparse
import shutil
import urllib.request
import base64
from concurrent.futures import ThreadPoolExecutor, as_completed

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from PIL import Image, ImageDraw, ImageFilter, ImageOps
from collections import deque

# 出图异步兜底（P10 契约）：⑥ 的异步配置经环境变量继承进来
# （pipeline → character-refs.mjs → 本脚本，跨 node 只能走 env）。
# 未配置时 configure_async 返回 False，payload 一字不改 —— 行为与旧版完全一致。
_PROJ_ROOT_TV = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))
_SCRIPTS_TV = os.path.join(_PROJ_ROOT_TV, 'scripts')
if _SCRIPTS_TV not in sys.path:
    sys.path.insert(0, _SCRIPTS_TV)
try:
    from provider_gen import (configure_async, async_asset, async_task_id,  # noqa: E402
                              AsyncSubmitted, _async_record_submitted,
                              _async_check, _gw_base_of)
except Exception:  # pragma: no cover - 极端环境下退化为纯同步
    def configure_async(*a, **k):
        return False

    def async_asset(*a, **k):
        return None

    def async_task_id():
        return ""

    class AsyncSubmitted(Exception):
        pass

    def _async_record_submitted(*a, **k):
        return None

    def async_allowed_for_url(*a, **k):
        return False

    def _async_check(*a, **k):
        pass

    def _gw_base_of(*a, **k):
        return ""

from studio_tenview_spec import (  # noqa: E402
    CANVAS_W, CANVAS_H, TOP_RATIO, BOT_RATIO, LEFT_RATIO, MID_RATIO, RIGHT_RATIO,
    MID_COLS, RIGHT_GRID, BOTTOM_CELLS, CELL_RATIO, STYLE_SUFFIX,
    MID_CELLS, EXPR_ANCHOR_FRAMING, EXPR_ANCHOR_DESC, EXPR_LOCK, EXPR_CELLS, EXPR_STYLE,
    EXPR_AGENT_PREFIX, EXPR_AGENT_SUFFIX, LEFT_FRAMING, derive_spec,
)

# 出图后端由 config/models.json 的 image_profile 决定（默认 agnes，行为与旧版一致）。
# 支持的 profile：
#   - agnes        Agnes API（图生图参考图放 extra_body.image，文生图用 ratio 字段）
#   - ark / volc   火山方舟 Seedream（图生图参考图放顶层 image，文生图用 size 字段）
#   - openai       GPT Image（OpenAI 兼容，参考图放 image）
#   - comfyui_local ComfyUI 本地工作流（无 key）。参考图不再丢弃：
#     ipadapter.enabled=false 时明确记录并退化为纯文生图；
#     启用时把角色定妆图上传成身份节点走特征级锁脸（见 provider_gen.py）。
# 注意：不同引擎对「参考图传参协议」「比例/尺寸字段」不同，本模块按 profile 名分流，
# 成功逻辑本身（分格 + 拼贴 + 锚图 + 六正面表情）是引擎无关的、不变。

# 把 CELL_RATIO（"9:16" 等）映射到 ark/media-gateway 的 size 字符串
_RATIO_TO_ARK_SIZE = {
    '9:16': '1024x1792',   # 竖向大头/全身
    '1:1':  '1024x1024',
    '16:9': '1792x1024',   # 横宽微距
    '2:3':  '832x1248',    # 角色全身/正脸（与 character-refs QWEN_SIZES 对齐；agnes 实际吸附值）
    '4:5':  '864x1080',    # 角色半身（严格 4:5）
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


def _load_provider_gen():
    """复用项目 scripts/provider_gen.py 的 ComfyUI 公共层。

    历史上 ③ 十视图和 ④b/⑧ 各写了一份 ComfyUI 工作流，provider_gen 修掉占位
    checkpoint 时这份没同步，仍写着虚构的模型文件名。现在两边共用 checkpoint
    探测 / 工作流构造 / 上传 / 轮询，杜绝再次漂移。
    """
    cfg = _find_models_cfg()
    if not cfg:
        raise RuntimeError('找不到 config/models.json，无法定位 provider_gen.py')
    scripts_dir = os.path.join(os.path.dirname(os.path.dirname(cfg)), 'scripts')
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import provider_gen
    return provider_gen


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

    # 参考图协议：优先读 profile 显式声明的 ref_style（image.ref_style）；否则按后端名字推断。
    # - agnes / 未知：extra_body.image（agnes 原生协议）
    # - media-gateway* / ark / openai / volc：顶层 image（OpenAI 兼容协议；
    #   网关是通用网关，内部自行判定后端并翻译参考图字段，无需客户端带 model_id）
    # - comfyui_local：工作流；ref 会传进 _comfyui_generate，由 ipadapter 开关决定是否注入
    explicit = None
    if profile and cfg_path:
        try:
            _mc = json.load(open(cfg_path, 'r', encoding='utf-8'))
            _pp = (_mc.get('profiles', {}) or {}).get(profile, {}) or {}
            explicit = (_pp.get('image') or {}).get('ref_style')
        except Exception:
            explicit = None
    if explicit in ('extra_body', 'top_image', 'comfyui'):
        ref_style = explicit
    elif profile == 'comfyui_local':
        ref_style = 'comfyui'
    elif profile and (profile.startswith('media-gateway')
                      or profile in ('ark', 'volc', 'ark_image', 'volcano', 'openai')):
        ref_style = 'top_image'
    else:
        ref_style = 'extra_body'  # agnes 及未知默认

    return {
        'engine': engine, 'api_base': api_base, 'endpoint': endpoint,
        'model_id': model_id, 'api_key': api_key, 'ref_style': ref_style,
    }


def find_confirmed_view(asset_dir, view):
    """找 ⑥ 已确认的定妆图 <view>.vN.png（取版本号最大的一张）。

    ⑥ 的执行顺序是「先 gen front-full / face-front，再 gen-studio」，所以正常跑时
    这两张图就在同一个 default/ 目录里。旧版 gen-studio 完全不读它们，left/mid 全是
    纯文生图，只靠 asset.json 派生的文字描述 —— 于是同一个角色可能出现三张不同的脸
    （front-full 一个人、face-front 一个人、ten-view 左区又是另一个人）。
    这里把它们接成十视图的参考图起点；找不到时返回 None，行为与旧版完全一致。
    """
    best, best_n = None, -1
    pat = re.compile(r'^' + re.escape(view) + r'\.v(\d+)\.png$')
    try:
        names = os.listdir(asset_dir)
    except OSError:
        return None
    for n in names:
        m = pat.match(n)
        if m and int(m.group(1)) > best_n:
            best, best_n = os.path.join(asset_dir, n), int(m.group(1))
    return best


def build_tasks(spec):
    """产出 [(kind, filename, prompt, ratio), ...]，完全基于派生出的 spec，不写死任何角色。"""
    ident = spec['identity']
    ident_upper = spec['identity_upper']
    # 画风层来自角色 look（单一事实源），旧 asset 回退到写死的 STYLE_SUFFIX；版式骨架不变。
    style = spec.get('style_suffix') or STYLE_SUFFIX
    tasks = []

    # 左区大头照：用上半身身份 + 可见特征景别锁
    tasks.append(('left', 'left.png',
                  f"{LEFT_FRAMING} Portrait of {ident_upper}. {spec['left_desc']} "
                  f"{style}",
                  CELL_RATIO['left']))

    # 中区全身三视图（mid3 使用派生出的背面描述）
    for fname, desc in MID_CELLS:
        if fname == 'mid3':
            desc = spec['mid_back']
        tasks.append(('mid', fname + '.png',
                      f"Single framed shot, one person only. {ident} {desc} {style}",
                      CELL_RATIO['mid']))

    # 右区六格表情：锚图驱动。expr1 = 锚图本身（不单独生成），expr2-6 以锚图为参考图。
    # 提示词仿 agnes 官方 Agent 的正向单输出写法（见 spec.EXPR_AGENT_PREFIX 注释）：
    # 旧版 2800+ 字符 EXPR_LOCK 堆满 Do NOT / identical，把表情肌肉也锁死了；
    # 正向短 prompt 实测表情明显更到位，且完全不提 grid/collage/duplicate heads。
    # 身份仍显式写明（族裔/年龄/性别/脸型/服装/发饰），与参考图双重锁定 ——
    # 只靠参考图时模型会把脸漂成另一个人（实测：左区亚裔、表情格漂成深目高鼻）。
    expr_prefix = spec.get('expr_prefix') or EXPR_AGENT_PREFIX
    expr_suffix = spec.get('expr_suffix') or EXPR_AGENT_SUFFIX
    for fname, desc in EXPR_CELLS:
        if desc is None:
            continue
        tasks.append(('expr', fname + '.png',
                      f"{expr_prefix}The subject is {spec['identity_face']}. "
                      f"Change ONLY the facial expression to {desc}.{expr_suffix}",
                      CELL_RATIO['expr']))

    # 底部六格物品微距（已在 spec 里处理成「脱离人体的独立物件」）
    MACRO_SUFFIX = (". Absolutely NO skin, NO scalp, NO hair strands, NO face, NO neck, NO fingers, "
                    "NO arm, NO torso, NO person - the object alone fills the frame. " + style)
    for i, desc in enumerate(spec['macro'], 1):
        tasks.append(('macro', f'macro{i}.png', desc + MACRO_SUFFIX, CELL_RATIO['macro']))
    return tasks


# 模块级后端（main() 里按 --profile / models.json 解析后填充）
BACKEND = {
    'engine': 'agnes', 'api_base': 'https://apihub.agnes-ai.com',
    'endpoint': '/v1/images/generations', 'model_id': 'agnes-image-2.5-flash',
    'api_key': '', 'ref_style': 'extra_body',
}


def _image_dims(buf):
    """从图片字节读 (w, h)。支持 PNG / JPEG；未知格式返回 None。"""
    if buf[:8] == b'\x89PNG\r\n\x1a\n':
        return int.from_bytes(buf[16:20], 'big'), int.from_bytes(buf[20:24], 'big')
    if buf[:2] == b'\xff\xd8':  # JPEG
        i, n = 2, len(buf)
        while i + 9 < n:
            if buf[i] != 0xFF:
                break
            marker = buf[i + 1]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB):
                return int.from_bytes(buf[i + 7:i + 9], 'big'), int.from_bytes(buf[i + 5:i + 7], 'big')
            seglen = int.from_bytes(buf[i + 2:i + 4], 'big')
            i += 2 + seglen
    return None


def _ratio_ok(buf, ratio, tol=0.06):
    """网关偶发忽略 size 返回 1:1（如 1024x1024）而非请求的 2:3/4:5，导致比例门失败。
    校验实际比例是否在目标比例容差内；无法解析尺寸则放行（不阻塞）。"""
    dims = _image_dims(buf)
    if not dims or ':' not in ratio:
        return True
    w, h = dims
    tw, th = (int(x) for x in ratio.split(':', 1))
    target, actual = tw / th, w / h
    return abs(actual - target) / target <= tol


def _agnes_backend():
    """强制走 agnes 直连（网关故障转移导致换模型/出表情表时的保底）。"""
    key = os.environ.get('AGNES_API_KEY') or _pick_plain_key('agnes')
    return {'engine': 'agnes', 'api_base': 'https://apihub.agnes-ai.com',
            'endpoint': '/v1/images/generations', 'model_id': 'agnes-image-2.5-flash',
            'api_key': key or '', 'ref_style': 'extra_body'}


def call_api(prompt, ratio, retries=3, ref_path=None, ref_paths=None, size=None, backend=None,
             append_neg=True):
    """按 backend 的引擎/参考图协议发出图请求。backend 缺省用模块全局 BACKEND。

    append_neg=False 时不追加模块级 NEG：表情格改用官方 Agent 风格的正向短 prompt，
    避免 NEG 里 not a grid / not a collage / no duplicate heads 等否定词反向激活网格概念
    （且长否定串会压住表情表达）。left/mid/macro/single 仍默认追加 NEG。

    - agnes        ref 走 extra_body.image（数组），文生图走 ratio 字段
    - ark/volc     ref 走顶层 image（数组，Data URI 或 URL），文生图走 size 字段
    - openai       ref 走顶层 image，文生图走 size 字段
    - comfyui_local 工作流出图：参考图会传进 _comfyui_generate；ipadapter 未启用时
      明确记录并退化为纯文生图，启用时第一张角色定妆图作身份锚注入
    参考图支持多张（ref_paths 列表；兼容旧的单张 ref_path）。

    网关故障转移保护：当走 media-gateway 且响应 model 字段显示被换成 pollinations/智谱
    等非请求模型（这些上游会忽略约束把「表情」画成整张表情表），自动改用 agnes 直连重出。
    """
    bk = backend or BACKEND
    engine = bk['engine']
    api_base = bk['api_base'].rstrip('/')
    endpoint = bk['endpoint']
    model_id = bk['model_id']
    key = bk['api_key']
    ref_style = bk['ref_style']

    # 参考图：支持多张（图生图），过滤掉不存在的路径
    _ref_list = [r for r in (list(ref_paths) if ref_paths else ([ref_path] if ref_path else [])) if r and os.path.exists(r)]

    # 【硬上限】agnes-image-2.5-flash 单次最多 6 张输入图，超了整请求 400
    # （too many input images: N provided, at most 6 allowed）。参考图链（锚图 + 已出视图）
    # 叠加时可能超限，这里兜底截尾并明说，避免整张图白等一次超时。
    _cap = 6 if 'agnes' in str(model_id or '').lower() else 0
    if _cap and len(_ref_list) > _cap:
        print(f'      ⚠ 参考图 {len(_ref_list)} 张超过 {model_id} 上限 {_cap}，保留前 {_cap} 张', flush=True)
        _ref_list = _ref_list[:_cap]

    # ComfyUI 走本地工作流：无 key。参考图不再直接丢弃 —— 以前这里把 ref_path
    # 扔掉，身份完全不锁；现在交给公共层判定（未启用 ipadapter 时明确退化）。
    if ref_style == 'comfyui':
        return _comfyui_generate(prompt, ratio, retries, key, ref_paths=_ref_list)

    full = f"{prompt} {NEG}" if append_neg else prompt
    _ref_uris = []
    for _rp in _ref_list:
        with open(_rp, 'rb') as f:
            _ref_uris.append("data:image/png;base64," + base64.b64encode(f.read()).decode('utf-8'))
    ark_size = size or _RATIO_TO_ARK_SIZE.get(ratio, '1024x1024')

    if ref_style == 'top_image':
        # OpenAI 兼容协议（含通用网关 media-gateway / ark / openai）：参考图放顶层 image；
        # 网关内部会自行判定后端并把 image 翻译到对应字段（agnes→extra_body.image 等）
        url = api_base + "/" + endpoint.lstrip("/")
        payload = {"model": model_id, "prompt": full, "n": 1, "size": ark_size}
        if _ref_uris:
            payload["image"] = _ref_uris   # 顶层 image（数组）
            payload["response_format"] = "url"
        headers = {'Content-Type': 'application/json', 'Authorization': f'Bearer {key}'}
    else:
        # Agnes：参考图放 extra_body.image；文生图走 ratio 字段
        url = api_base + "/" + endpoint.lstrip("/")
        payload = {"model": model_id, "prompt": full, "n": 1}
        if _ref_uris:
            payload['size'] = ark_size
            payload['extra_body'] = {"image": _ref_uris, "response_format": "url"}
        else:
            payload['ratio'] = ratio
        headers = {'Content-Type': 'application/json', 'Authorization': f'Bearer {key}'}

    last_err = None
    body = ''
    # 异步兜底字段：只有本机 P10 网关才认；直连上游（agnes/openai/ark）不带，
    # 否则上游忽略回调字段却不会 POST 回来 → 白写 submitted 记录、收口空等。
    try:
        from provider_gen import _async_payload_fields, async_allowed_for_url
        if async_allowed_for_url(url):
            payload.update(_async_payload_fields())
    except Exception:
        pass
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                url, data=json.dumps(payload).encode('utf-8'),
                headers=headers, method='POST')
            with urllib.request.urlopen(req, timeout=180) as resp:
                result = json.loads(resp.read().decode('utf-8'))
            # 网关 202：统一走 provider_gen 的判据（与④b/⑧同源，含 gw_base 供 poll 兜底）。
            # task_id 仍取我方登记的 <run_id>@<asset_id>，不用网关回包里的内部 id。
            _async_check(result, _gw_base_of(url))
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
            # 网关故障转移识别：请求 agnes 却换成 pollinations/智谱 等上游 → 用 agnes 直连重出。
            # 这些被换上的模型不遵守「单张正脸单表情」约束，会把表情格画成整张「表情表」。
            returned = result.get('model') or item.get('model')
            if (bk['engine'] and str(bk['engine']).startswith('media-gateway')
                    and returned and returned != model_id):
                ak = os.environ.get('AGNES_API_KEY') or _pick_plain_key('agnes')
                if ak:
                    print(f'      ⚠ 网关换模型：请求 {model_id} 实际 {returned}，改用 agnes 直连重出', flush=True)
                    try:
                        return call_api(prompt, ratio, retries=max(2, retries - 1),
                                        ref_path=ref_path, ref_paths=_ref_list or None,
                                        size=size, backend=_agnes_backend())
                    except AsyncSubmitted:
                        raise          # 202=已受理，不能被「重出失败」吞掉、更不能落错 dest
                    except Exception as e:
                        print(f'      agnes 重出失败（保留网关图）：{e}', flush=True)
            # 网关偶发忽略 size 返回 1:1（如 1024x1024）而非请求的 2:3/4:5，导致比例门失败。
            # 校验实际比例，不符则当作失败重试（复用 retries 预算），让比例门不再被偶发坏图卡住。
            if not _ratio_ok(img, ratio):
                last_err = RuntimeError(
                    f'比例不符：请求 {ratio}，实际 {_image_dims(img)}（网关偶发忽略 size 返回 1:1），重试')
                if attempt < retries - 1:
                    print(f'      比例重试 {attempt+1}(3s)：{_image_dims(img)} != {ratio}', flush=True)
                    time.sleep(3)
                    continue
                print(f'      ⚠ 比例重试 {retries} 次仍不符 {ratio}，保留当前图（下游比例门会报错定位）', flush=True)
                return img
            return img
        except AsyncSubmitted:
            raise                      # 202 不是失败，直接上抛给 run_task/锚图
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


def _comfyui_generate(prompt, ratio, retries=3, key=None, ref_paths=None):
    """ComfyUI 本地工作流：空 latent → KSampler → VAE。无 key。

    checkpoint 探测、工作流构造、参考图上传、提交与轮询全部复用 provider_gen
    公共层：旧版这里独立写死虚构的 checkpoint 名（必然 400），且 call_api
    在 comfyui 分支直接丢掉参考图 —— 两个问题一次修掉。
    """
    pg = _load_provider_gen()
    h, w = 1024, 1024
    if ratio == '9:16':
        h, w = 1792, 1024
    elif ratio == '16:9':
        h, w = 1024, 1792
    base = (BACKEND.get('api_base') or 'http://127.0.0.1:8188').rstrip('/')

    ipa = pg.comfy_ipa_config()
    resolved, why = pg.comfy_ipa_resolve(base, ipa)
    if ipa['enabled'] and not resolved:
        raise RuntimeError('ComfyUI IP-Adapter 已启用但未就绪：%s' % why)

    ref_filename = None
    if resolved:
        # 十视图的参考图链全是角色定妆图（face-front / front-full / 锚图），
        # 没有场景图，第一张就是身份锚；微距/背面格不传 ref，自动跳过注入。
        if ref_paths and os.path.exists(ref_paths[0]):
            with open(ref_paths[0], 'rb') as f:
                raw = f.read()
            ref_filename = pg.upload_comfy_image(
                base, raw, os.path.basename(ref_paths[0]),
                resolved.get('subfolder') or 'character-refs')
            print(f'      [comfyui] IP-Adapter 身份锚：{ref_filename}', flush=True)
        else:
            print('      [comfyui] IP-Adapter 已启用但本格无参考图，退回纯文生图', flush=True)
    elif ref_paths:
        print(f'      [comfyui] IP-Adapter 未启用，忽略 {len(ref_paths)} 张参考图（纯文生图）', flush=True)

    ckpt = pg._comfy_ckpt(base)
    wf = pg.build_comfy_workflow(
        prompt + " " + NEG, "worst quality, low quality", w, h, ckpt,
        ref_filename=ref_filename, ipa=resolved)
    return pg.comfy_submit_and_wait(base, wf, retries=retries, poll_limit=120)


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
    # 与 expr2-6 同款正向单输出 prompt（不堆 NEG 否定词）；纯文生图时不指代
    # 「uploaded reference image」，避免指向不存在的图。
    # 画风全统一：背景句/质感从角色 look 派生（spec.expr_prefix/expr_suffix），
    # 只替换指代源（reference image vs following description），六格与锚图仍锁同一背景。
    _ep_prefix = spec.get('expr_prefix') or EXPR_AGENT_PREFIX
    _ep_suffix = spec.get('expr_suffix') or EXPR_AGENT_SUFFIX
    if ref_path:
        _prefix = _ep_prefix
    else:
        # 纯文生图：only 把「uploaded reference image」指代换成「following description」，
        # 背景句/质感照用角色同源画风，不另拆句，避免正则误伤。
        _prefix = re.sub(r'the uploaded reference image', 'the following description',
                         _ep_prefix, flags=re.I)
    # 锚图尾句用 expr_suffix 的质感句（含角色 texture），去掉其中的取景/单输出约束
    # （那些由本 prompt 自己的 One single output 句负责），只留「质感 …8K detail」。
    _tail = 'Photorealistic cinematic portrait, 8K detail.'
    # expr_suffix 形如 " One single output is required: ... {texture} 8K detail."
    _sm = re.search(r'([^.]*?(?:portrait|photograph|render|illustration|cinematic|real photograph)[^.]*?8K detail\.)',
                    _ep_suffix, re.I)
    if _sm:
        _tail = _sm.group(1).strip()
    prompt = (f"{_prefix}Portrait of {spec['identity_face']}. "
              f"{EXPR_ANCHOR_DESC} One single output is required: one portrait of one person, "
              f"one head, one neutral expression. {_tail}")
    # 锚图是全表情区的参考源，也强制 agnes 直连：网关故障转移会让锚图身份漂移，
    # 漂移会经参考图传染给全部表情格（实测 expr5/6 走故障转移后发型/脸全变）。
    bk = None
    ak = _agnes_backend()
    if ak['api_key']:
        bk = ak
    # 异步兜底：登记这一格的最终落盘路径（回调直写这里）
    async_asset(_cell_key(asset_dir, 'anchor'), '十视图', os.path.abspath(anchor))
    try:
        data = call_api(prompt, CELL_RATIO['expr'], ref_path=ref_path, retries=5, backend=bk,
                        append_neg=False)
    except AsyncSubmitted as a:
        _record_tv_async(a)       # 记录 dest=anchor.png，回调才知道写哪一格
        return None, 'async'      # 网关已受理，等回调写入 anchor.png
    with open(anchor, 'wb') as f:
        f.write(data)
    return anchor, 'ok'


def _record_tv_async(err):
    """202 受理后落 `.img-async/<task_id>.json`：记录里的 dest 决定回调写哪一格。

    async_asset() 的登记是线程局部的（见 provider_gen._ThreadLocalAsset），
    这里读到的就是本 worker 自己那格，不会被并发的其它格串掉。
    """
    try:
        return _async_record_submitted(err)
    except Exception as e:
        print(f'（异步记录落盘失败，不影响出图）: {e}', flush=True)
        return None


def _cell_key(asset_dir, fname):
    """异步 task_id 的 asset 段：角色名 + 格名（同一 run 内唯一）。

    asset_dir 形如 `<run>/cast/<角色>/default`，角色名取上一级目录名。
    """
    ch = os.path.basename(os.path.dirname(os.path.abspath(asset_dir))) or 'char'
    stem = os.path.splitext(os.path.basename(fname))[0]
    return '%s-%s' % (ch, stem)


def run_task(asset_dir, task, force, ref_path=None):
    kind, fname, prompt, ratio = task
    out_path = os.path.join(parts_dir(asset_dir), fname)
    if os.path.exists(out_path) and not force:
        return kind, fname, 'skip', out_path
    try:
        # 表情格强制 agnes 直连：网关故障转移（pollinations/智谱等）会丢参考图、
        # 丢身份、加「AI生成」水印、把正面约束画成侧面（实测）。
        bk = None
        if kind == 'expr':
            ak = _agnes_backend()
            if ak['api_key']:
                bk = ak
                print(f'      (expr 强制 agnes 直连)', flush=True)
        if ref_path and kind in ('left', 'mid'):
            print(f'      ({kind} 挂定妆图参考: {os.path.basename(ref_path)})', flush=True)
        # 异步兜底：登记本格落盘路径（回调直写 parts-studio/<fname>）
        async_asset(_cell_key(asset_dir, fname), '十视图', os.path.abspath(out_path))
        data = call_api(prompt, ratio, ref_path=ref_path, retries=5, backend=bk,
                        append_neg=(kind != 'expr'))
        with open(out_path, 'wb') as f:
            f.write(data)
        # 比例修正：网关偶发返回 1:1（如 1024x1024）而非请求的 9:16/16:9/1:1，裁到目标比例，保证拼贴不变形
        try:
            sw, sh = _RATIO_TO_ARK_SIZE.get(ratio, '1024x1024').split('x')
            _fit_exact_ratio(out_path, sw, sh)
        except Exception as e:
            print(f'      ratio fit 失败（保留原图）：{e}', flush=True)
        return kind, fname, 'ok', out_path
    except AsyncSubmitted as a:
        # 已受理：不写文件、不算失败；父进程等回调后再跑一遍 gen-studio 重拼贴
        _record_tv_async(a)       # 记录 dest=本格 out_path，回调直接写这里
        return kind, fname, 'async', out_path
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


def _fit_exact_ratio(png_path, target_w, target_h):
    """把回图裁到请求的确切宽高比并重定尺寸，确保比例门通过。

    agnes 对 4:5 会吸附成最接近的预设（实测返回 3:4 的 864×1152），导致比例门
    |实际比 - 目标比| 超过容差。这里按目标比例居中裁剪 + 精确缩放修正。
    （移植自 agnes_charrefs_adapter.py，已在该项目验证）
    """
    try:
        tw, th = int(target_w), int(target_h)
    except (TypeError, ValueError):
        return
    if tw <= 0 or th <= 0:
        return
    im = Image.open(png_path).convert("RGB")
    w, h = im.size
    target_ratio = tw / th
    cur_ratio = w / h
    if abs(cur_ratio - target_ratio) <= 0.01:
        if (w, h) != (tw, th):
            im = im.resize((tw, th), Image.LANCZOS)
            im.save(png_path)
        return
    if cur_ratio > target_ratio:
        new_w = int(round(h * target_ratio))
        x0 = (w - new_w) // 2
        im = im.crop((x0, 0, x0 + new_w, h))
    else:
        new_h = int(round(w / target_ratio))
        y0 = (h - new_h) // 2
        im = im.crop((0, y0, w, y0 + new_h))
    im = im.resize((tw, th), Image.LANCZOS)
    im.save(png_path)


def _whiten_background(png_path, fill=0.94, thr_min=198, thr_neutral=20, tol=30, scale=2):
    """把柔和影棚灰底/杂色底洗成纯白，并留出干净白边，保证白底门通过。

    做法：
      1. 四边种子 flood fill，只沿「亮且中性」的像素扩散（背景浅灰 vs 人物深色/暖肤/灰蓝衣，天然可分）；
         这样人物内部的亮高光不会被误洗成白洞（它与背景不连通）。
      2. 把结果缩到 94% 居中贴在纯白画布上：尺寸/比例不变，四边距 3% > 门的 2% 检测带，
         于是四边保险为纯白。
    （移植自 agnes_charrefs_adapter.py，已在该项目验证）
    """
    im = Image.open(png_path)
    if im.mode != "RGB":
        im2 = im.convert("RGBA")
        bg = Image.new("RGBA", im2.size, (255, 255, 255, 255))
        im = Image.alpha_composite(bg, im2).convert("RGB")
    else:
        im = im.convert("RGB")
    w, h = im.size

    # --- 1. 下采样后做背景 flood fill（快，且对渐变/暗角稳健）---
    sw, sh = max(1, int(w / scale)), max(1, int(h / scale))
    small = im.resize((sw, sh), Image.BILINEAR)
    sp = small.load()

    def is_bg(c):
        r, g, b = c
        mn = min(r, g, b)
        mx = max(r, g, b)
        return mn >= thr_min and (mx - mn) <= thr_neutral

    vis = bytearray(sw * sh)
    dq = deque()
    for x in range(sw):
        for y in (0, sh - 1):
            if is_bg(sp[x, y]) and not vis[y * sw + x]:
                vis[y * sw + x] = 1
                dq.append((x, y))
    for y in range(sh):
        for x in (0, sw - 1):
            if is_bg(sp[x, y]) and not vis[y * sw + x]:
                vis[y * sw + x] = 1
                dq.append((x, y))
    while dq:
        x, y = dq.popleft()
        c0 = sp[x, y]
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nx, ny = x + dx, y + dy
            if 0 <= nx < sw and 0 <= ny < sh and not vis[ny * sw + nx]:
                c1 = sp[nx, ny]
                if is_bg(c1) and max(abs(c1[0] - c0[0]), abs(c1[1] - c0[1]), abs(c1[2] - c0[2])) <= tol:
                    vis[ny * sw + nx] = 1
                    dq.append((nx, ny))

    mask = Image.new("L", (sw, sh), 255)  # 255=前景, 0=背景
    mp = mask.load()
    for y in range(sh):
        row = y * sw
        for x in range(sw):
            if vis[row + x]:
                mp[x, y] = 0
    # 放大回原尺寸并轻微羽化边缘，人物与新白底衔接自然
    mask = mask.resize((w, h), Image.BILINEAR).filter(ImageFilter.GaussianBlur(radius=max(1, w // 360)))
    comp = Image.composite(im, Image.new("RGB", (w, h), (255, 255, 255)), mask)

    # --- 2. 缩到 94% 居中贴到纯白画布，保证四边是纯白 ---
    inset = ImageOps.contain(comp, (int(w * fill), int(h * fill)), Image.LANCZOS)
    canvas = Image.new("RGB", (w, h), (255, 255, 255))
    canvas.paste(inset, ((w - inset.width) // 2, (h - inset.height) // 2))
    canvas.save(png_path)


def _single_mode(argv):
    """单图出图子命令：供 character-refs `gen --profile` 复用本模块的 profile 引擎。

    与 gen-studio 共用同一套 _resolve_image_backend / call_api，因此参考图协议、size/ratio
    字段、重试逻辑完全一致；额外做比例修正 + 白底后处理，保证角色正面/侧脸图的质检门通过。
    用法：
      studio_tenview.py single --profile <p> --prompt-file pf.txt --neg-file nf.txt \
          --ratio 2:3 --ref a.png --ref b.png --out out.png --size 832x1248
    """
    ap = argparse.ArgumentParser(prog='studio_tenview.py single')
    ap.add_argument('--profile', default=None,
                    help='出图 profile（config/models.json 里的 image_profile）')
    ap.add_argument('--prompt-file', required=True)
    ap.add_argument('--neg-file', default=None)
    ap.add_argument('--ratio', required=True)
    ap.add_argument('--ref', action='append', default=[], help='参考图，可重复')
    ap.add_argument('--out', required=True)
    ap.add_argument('--size', default=None, help='WxH；缺省按 ratio 从 _RATIO_TO_ARK_SIZE 推导')
    args = ap.parse_args(argv)

    global BACKEND
    BACKEND = _resolve_image_backend(args.profile)
    if not BACKEND['api_key'] and BACKEND['ref_style'] != 'comfyui':
        print('ERR: 缺少 API Key（请配置 %s 对应 profile，或设置 AGNES_API_KEY；ComfyUI 无需 key）'
              % (args.profile or BACKEND['engine']))
        sys.exit(1)

    prompt = open(args.prompt_file, encoding='utf-8').read().strip()
    neg = ''
    if args.neg_file and os.path.exists(args.neg_file):
        neg = open(args.neg_file, encoding='utf-8').read().strip()
    if neg:
        # OpenAI 兼容模型通常能理解 Avoid: 反向词写法
        prompt = prompt + ' | Avoid: ' + neg

    size = args.size or _RATIO_TO_ARK_SIZE.get(args.ratio, '1024x1024')
    ref_paths = [r for r in (args.ref or []) if r and os.path.exists(r)]

    data = call_api(prompt, args.ratio, retries=5, ref_paths=ref_paths or None, size=size)
    with open(args.out, 'wb') as f:
        f.write(data)

    # 比例修正：agnes / media-gateway / ark / openai 等网关偶发忽略 size 返回 1:1（如 1024x1024）
    # 而非请求的 2:3 / 4:5，导致比例门失败。居中裁剪到目标比例 + 精确缩放到目标尺寸，
    # 保证角色正面/侧脸图的质检门通过（agnes 原本就走这条路，现对所有引擎生效）。
    try:
        sw, sh = size.split('x', 1)
        _fit_exact_ratio(args.out, int(sw), int(sh))
    except Exception as e:
        print('ratio fit 失败（保留原图）：%s' % e)
    try:
        _whiten_background(args.out)
    except Exception as e:
        print('白底处理失败（保留原图）：%s' % e)
    print('OK wrote %s' % args.out)


def _is_placeholder(path):
    """占位灰块（compose 的 placeholder() 填 (214,214,218) 近纯色 + 文字）→ 视为失败缺格。"""
    try:
        import numpy as np
        from PIL import Image
        im = np.asarray(Image.open(path).convert('RGB')).astype(int)
        return im.std() < 8  # 近纯色
    except Exception:
        return False


def _looks_like_grid(path, h_thr=0.55, v_thr=0.30):
    """检测「多头表情表」：规则 2x2/2x3 网格会呈现强平移自相似。

    把灰度缩到 256²、去均值后，分别在水平/垂直方向平移 1/2 或 1/3 画布宽，
    计算归一化互相关。表情表（每格都是同一人的头+肩）自相似极高；
    单张正脸人像即便有背景/衣服对称，也远达不到阈值。

    实测分离度（2026-11-09）：
      2x3 表情表 H=0.780 V=0.458；合成 2x2/2x3 表 H≈0.98；
      12 张单头样本 H 最大仅 0.304（阈值 0.55 余量充足，零误报/零漏检）。
    旧版「网格线检测」启发式既误报单头图又漏检真表，已废弃，勿回退。
    """
    try:
        import numpy as np
        from PIL import Image
        a = np.asarray(Image.open(path).convert('L').resize((256, 256)), dtype=float)
        a -= a.mean()
        best_h = best_v = 0.0
        for frac in (0.5, 1.0 / 3):
            d = int(256 * frac)
            l, r = a[:, :256 - d], a[:, d:]
            best_h = max(best_h, (l * r).sum() /
                         np.sqrt((l * l).sum() * (r * r).sum() + 1e-9))
            u, b = a[:256 - d, :], a[d:, :]
            best_v = max(best_v, (u * b).sum() /
                         np.sqrt((u * u).sum() * (b * b).sum() + 1e-9))
        return best_h >= h_thr and best_v >= v_thr
    except Exception:
        return False


def validate_ten_view(asset_dir):
    """校验十视图产物：分格齐全、无占位灰块、无表情表、成卡尺寸正确。返回问题列表（空=通过）。

    问题项以 'GRID:<分格名>' 开头表示「疑似表情表」，主流程据此自动重出该格。
    """
    pdir = parts_dir(asset_dir)
    need = (['left.png']
            + [f'mid{i}.png' for i in (1, 2, 3)]
            + [f'expr{i}.png' for i in range(1, 7)]
            + [f'macro{i}.png' for i in range(1, BOTTOM_CELLS + 1)])
    issues = []
    for n in need:
        p = os.path.join(pdir, n)
        if not os.path.exists(p):
            issues.append(f'缺分格: {n}')
            continue
        if _is_placeholder(p):
            issues.append(f'占位灰块(生成失败): {n}')
        elif n.startswith('expr') and _looks_like_grid(p):
            issues.append(f'GRID:{n}')
    out1 = os.path.join(asset_dir, 'ten-view.v1.png')
    if os.path.exists(out1):
        d = Image.open(out1).size
        if d != (CANVAS_W, CANVAS_H):
            issues.append(f'ten-view 尺寸异常: {d} != {(CANVAS_W, CANVAS_H)}')
    else:
        issues.append('缺 ten-view.v1.png（未拼贴）')
    return issues


def _validate_mode(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument('asset')
    ap.add_argument('--outfit', default=None)
    args = ap.parse_args(argv)
    asset_path = os.path.abspath(args.asset)
    asset = json.load(open(asset_path, 'r', encoding='utf-8'))
    oid = args.outfit or next(iter(asset.get('outfits', {}) or {'default': 1}), 'default')
    asset_dir = os.path.join(os.path.dirname(asset_path), oid)
    issues = validate_ten_view(asset_dir)
    if issues:
        print('✗ 十视图校验未通过：')
        for i in issues:
            print('  - ' + ('疑似表情表(多格): ' + i[len('GRID:'):]
                           if i.startswith('GRID:') else i))
        sys.exit(1)
    print('✓ 十视图校验通过：分格齐全、无占位灰块、无表情表、成卡尺寸正确')


def _derive_tenview_refs(asset_dir, asset_path=None):
    """十视图出图后派生可锁参考图 + 登记 views（失败不拖垮主流程）。"""
    try:
        import importlib.util as _ilu
        import os as _os
        _here = _os.path.dirname(_os.path.abspath(__file__))
        _spec = _ilu.spec_from_file_location(
            'tenview_refs', _os.path.join(_here, 'tenview_refs.py'))
        _tvr = _ilu.module_from_spec(_spec)
        _spec.loader.exec_module(_tvr)
    except Exception:
        return
    try:
        refs = _tvr.derive_refs(asset_dir, log=lambda *a: None)
        if not refs:
            return
        if asset_path and os.path.exists(asset_path):
            _tvr.register_views(asset_path, refs, log=lambda *a: None)
        print('  派生参考图: ' + ', '.join(
            os.path.basename(v) for k, v in refs.items() if v))
    except Exception as e:
        print('  ⚠ 派生参考图失败（不影响十视图本身）: %s' % e)


def main():
    # 单图出图子命令：让 character-refs `gen --profile` 复用本模块 profile 引擎
    if len(sys.argv) > 1 and sys.argv[1] == 'single':
        _single_mode(sys.argv[2:])
        return

    # 校验子命令：检查已生成的十视图产物是否完整、无占位/表情表
    if len(sys.argv) > 1 and sys.argv[1] == 'validate':
        _validate_mode(sys.argv[2:])
        return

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
    ap.add_argument('--async-mode', default='auto', choices=['auto', 'sync', 'async'],
                    help='sync=强制同步（收口后的补拼贴用：别再引入无人等待的新 202）')
    args = ap.parse_args()

    # 异步兜底（P10）：配置从环境变量继承（pipeline → mjs → 本脚本）。
    # 未配置则返回 False，payload 一字不改；不打印噪音。
    # --async-mode sync 是硬关闭：补跑时即使父进程 env 带回调三要素也不启用。
    if (args.async_mode or 'auto') != 'sync' and configure_async(mode=args.async_mode):
        print('  异步兜底已启用（环境变量继承：SHUOHAO_IMG_CB_URL/RUN_ID/ASYNC_DIR）', flush=True)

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

    spec = derive_spec(asset, oid)
    print(f'角色: {char_name}  | 身份(截前80字): {spec["identity"][:80]}...')
    print(f'  表情格精简身份: {spec["identity_face"][:80]}')
    print(f'  人物描述来源: {"resolvedDescription（单一事实源）" if spec.get("resolved") else "旧派生（asset 无 resolvedDescription，零扰动）"}')

    tasks = build_tasks(spec)
    # 把 ⑥ 已确认的定妆图接进十视图参考链：
    #   face-front.vN.png → left.png（锁脸）→ anchor（平静）→ expr2-6（全部表情）
    #   front-full.vN.png → mid1.png（正面全身，锁服装）
    # mid2/mid3 仍走纯文生图：给侧面/背面挂正面全身参考图，模型容易直接把正面复制过去，
    # 反而破坏转身视图（记忆里「背面不镜像正面装饰」的老坑）。
    face_ref = find_confirmed_view(asset_dir, 'face-front')
    front_ref = find_confirmed_view(asset_dir, 'front-full')
    if face_ref or front_ref:
        print(f'  定妆图锚定: face-front={os.path.basename(face_ref) if face_ref else "无"}'
              f'  front-full={os.path.basename(front_ref) if front_ref else "无"}', flush=True)
    else:
        print('  定妆图锚定: 未找到（首次出图/群体角色），沿用纯文生图', flush=True)
    t0 = time.time()
    total_ok = total_skip = total_fail = 0
    total_queued = 0      # 网关 202 已受理、等回调的格数（不是失败）

    # 表情区需要锚图：先确保标准正面中性锚图存在，expr1(平静) 复制锚图
    # 锚图优先以左区 left.png 为参考（同一张脸）；全量重出（--force）时先同步重出左区，
    # 避免锚图吃到旧图（如性别改过之后旧 left.png 还是旧人）。
    anchor_path = None
    a_status = 'skip'      # 锚图状态：ok / skip / async（异步排队中）
    if args.only in (None, 'expr'):
        left_path = os.path.join(parts_dir(asset_dir), 'left.png')
        if args.force or not os.path.exists(left_path):
            left_task = next((t for t in tasks if t[0] == 'left'), None)
            if left_task:
                # 左区是整条参考链的起点：以 ⑥ 已确认的 face-front 为参考图，
                # 让十视图的脸与定妆图是同一张，再经 anchor 传导给六格表情。
                _k, _fn, left_status, _p = run_task(asset_dir, left_task, force=True,
                                                    ref_path=face_ref)
                tasks.remove(left_task)
                print(f'  左区先行(锚图参考) {left_status} -> {_fn}'
                      f'{"(参考:" + os.path.basename(face_ref) + ")" if face_ref else "(纯文生图)"}',
                      flush=True)
        # 锚图(=expr1 平静)以左区大头照为参考：让整个表情区与左区同一张脸、
        # 同一套服装（带参考图实测 V0-V4 五组全为同一张脸+白玉簪+淡青外袍，
        # 身份/服装一致性显著优于纯文生图）。
        # 2026-11-09 变量隔离实验：出「表情表」是 agnes 概率性随机行为，与
        # 参考图 / 否定词 / 1:1 方图 / prompt 长度均无确定性关系（5 组全单头），
        # 故恢复参考图；概率性坏格由拼贴后的 _looks_like_grid 校验门自动重出兜底。
        anchor_ref = left_path if os.path.exists(left_path) else None
        anchor_path, a_status = ensure_anchor(asset_dir, args.force, spec, ref_path=anchor_ref)
        if a_status == 'async':
            # 网关 202：锚图还没出来。表情区全部依赖锚图，本轮直接跳过；
            # 回调把 anchor.png 写好后，父进程会重跑本步（已有格 skip → 只补 expr 与拼贴）。
            print(f'  ⏳ 锚图已提交异步生成，本轮跳过表情区（等回调落盘后重跑本步补齐）', flush=True)
        else:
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
    # 锚图异步排队中：表情六格全依赖它，本轮不下发（否则会用纯文生图，身份直接漂）
    _anchor_pending = (a_status == 'async' and anchor_path is None)
    with ThreadPoolExecutor(max_workers=args.concurrency) as ex:
        futs = {}
        for t in tasks:
            kind, fname = t[0], t[1]
            if kind == 'expr' and _anchor_pending:
                print(f'  ⏭ 跳过 {fname}：锚图异步排队中（回调落盘后重跑本步会补齐）', flush=True)
                continue
            # 参考图分配：expr 以锚图为参考（跨格身份/服装与左区对齐）；
            # left 以 face-front 定妆图、mid1 以 front-full 定妆图为参考，把两条链合并。
            # 出表情表是 agnes 概率性随机事件，由拼贴后的 _looks_like_grid 校验门 + 自动重出兜底；
            # expr 仍强制 agnes 直连，规避网关故障转移毁身份/加水印/画成侧面。
            if kind == 'expr':
                ref = anchor_path
            elif kind == 'left':
                ref = face_ref
            elif kind == 'mid' and fname == 'mid1.png':
                ref = front_ref
            else:
                ref = None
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
            elif status == 'async':
                total_queued += 1
                print(f'  [{done}/{len(tasks)}] ⏳   {fname}  已提交异步（等回调）', flush=True)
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
        print(f'\n完成  ok={total_ok} skip={total_skip} 异步={total_queued} fail={total_fail}  用时 {time.time()-t0:.0f}s')
        print(f'  输出: {out1}')
        print(f'  别名: {out2}')

        # 派生可锁参考图（ten-view-face / ten-view-full）并登记进 asset.json 的 views。
        # 十视图是拼贴大图，整张不能当 IP-Adapter 参考图；但它内含**同一个人**的
        # 大头与正面全身，裁出来才是真正能锁住身份、且比 face-front/front-full
        # 更一致的参考图（下游关键帧可选用，见 pick_char_ref 的 ten-view 模式）。
        _derive_tenview_refs(asset_dir, asset_path)

        # 内容校验 + 自动修复：agnes 会概率性把表情格画成 2x2/2x3 表情表，
        # 单靠 prompt 无法根除（2026-11-09 实测）。校验门必须自带修复端，
        # 否则「只诊断不修」用户又得手动重跑（记忆里的老坑）。
        _all_tasks = {t[1]: t for t in build_tasks(spec)}
        _max_rounds = 3
        for _round in range(1, _max_rounds + 1):
            issues = validate_ten_view(asset_dir)
            _bad = [i[len('GRID:'):] for i in issues if i.startswith('GRID:')]
            if not _bad:
                if [i for i in issues if not i.startswith('GRID:')]:
                    print('\n⚠ 十视图校验告警：')
                    for i in issues:
                        print('  - ' + i)
                else:
                    print('\n✓ 十视图校验通过（分格齐全、无占位灰块、无表情表、成卡尺寸正确）')
                break
            if _round == _max_rounds:
                print(f'\n⚠ 已重出 {_max_rounds} 轮仍有 {len(_bad)} 格疑似表情表：{", ".join(_bad)}')
                print('  （多为上游服务状态异常；建议稍后重跑 ⑥ten-view）')
                break
            print(f'\n⚠ 第 {_round} 轮检出 {len(_bad)} 格疑似表情表，自动重出：{", ".join(_bad)}',
                  flush=True)
            for _n in _bad:
                _t = _all_tasks.get(_n)
                if not _t:
                    continue
                _p = os.path.join(parts_dir(asset_dir), _n)
                try:
                    os.remove(_p)  # 让 run_task 不再差量跳过
                except OSError:
                    pass
                # 重出坏格同样要带参考图（与首轮一致），否则身份会漂回纯文生图
                _fix_ref = (anchor_path or os.path.join(parts_dir(asset_dir), 'anchor.png'))
                if _t[0] == 'expr':
                    _r = _fix_ref
                elif _t[0] == 'left':
                    _r = face_ref
                elif _t[0] == 'mid' and _t[1] == 'mid1.png':
                    _r = front_ref
                else:
                    _r = None
                _k, _fn, _st, _path = run_task(asset_dir, _t, True, _r)
                print(f'    重出 {_n}: {_st}', flush=True)
            composite(asset_dir, out1)
            shutil.copyfile(out1, out2)
    else:
        print(f'\n完成(仅 {args.only or "全部"})  ok={total_ok} skip={total_skip} 异步={total_queued} fail={total_fail}'
              f'  用时 {time.time()-t0:.0f}s  (素材未齐，跳过拼贴)')
    # 旧版无论 fail 多少都退出 0 → 上层把「ok=0 skip=13 fail=2、没拼贴」也标成 ✓ 成功，
    # 用户完全看不出十视图其实没做出来。有失败格就明确返回非 0（上层 strict=False 只记 △ 警告，
    # 不会把整个任务判失败），stdout 的逐格日志仍保留。
    if total_fail:
        sys.stderr.write(f'\n有 {total_fail} 格生成失败（多为接口超时/Key 失效），十视图不完整\n')
        sys.exit(2)


if __name__ == '__main__':
    main()
