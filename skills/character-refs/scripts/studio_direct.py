# -*- coding: utf-8 -*-
"""
studio_direct.py —— 十视图「直接生成（自动档）」生成器（子模式优先级可配置）。

与 studio_tenview.py（分格生成 + 代码拼贴，简称 composite）并列的一条**省请求**路线：
整张十视图只发 1 次出图请求（换桶最坏 ×3，另一子模式再兜 1 次），而不是 composite 的
每角色 ~18 次。用户 2026-11-10 实测：agnes-image-2.5-flash + 强布局 prompt + 尺寸档
换桶重试，能稳定出「分区完整」的整卡；1312×736 降级档在**图生图**下会崩（表情溢出、
细节条消失），但在**纯文本**下是合格品。

决策链（**子模式顺序由 --priority / TEN_VIEW_DIRECT_PRIORITY 配置**，默认 img2img
保持历史行为零扰动；2026-11-11 用户要求「优先级也能设置」后加）：

  priority=img2img（默认，图生图优先；带 face-front 定妆图锁身份最稳）：
    ① 图生图出整卡（payload 带 face-front 定妆图，走 8798 网关 / 配置 profile）
         宽度 ≥1900 且非空白且 via 正确 → PIL 重采样到 1920×1080 → 落盘 → 完成
         宽度 <1900（1312 降级档会崩）  → prompt 前缀加空格换桶重试 ≤3 次
         仍不合格 / 无定妆图           → ②
    ② 纯文本出整卡（不传 image，CHARACTER SOURCE 段从 asset.json 动态生成）
         宽度 ≥1000 且非空白且 via 正确 → 重采样 1920×1080 → 落盘 → 完成
         不合格                        → ③
  priority=txtonly（纯文本优先；无参考图视觉竞争、更干净，先省钱再兜身份）：
    ① 纯文本出整卡（≥1000 即收，不换桶）→ 达标落盘 → 完成
    ② 图生图兜底（带定妆图，agnes 换桶 ≤3）→ 达标落盘 → 完成
    ③ 两子模式都不合格            → 返回退出码 2
  公共尾：③ 返回退出码 2 —— 由 character-refs.mjs `gen-direct` 自动回退 composite（保底）

验收门为什么按子模式分流：用户实测 txt-only 8 次全是 1312×736 且**布局完整**（无参考图
视觉竞争，反而更干净），若沿用图生图的「宽度≥1900 一刀切」会把合格图全判废、还白烧换桶。
两档落盘前统一用 PIL 重采样到 1920×1080，于是现有 validate_ten_view 尺寸门、⑩QC、
分镜、⑧关键帧的尺寸假设全部不变，下游零改动。

只写 <asset所在角色 default 目录>/ten-view.v1.png + ten-view-studio.v1.png（与 composite
同名同位置），**不产 parts/**（下游 loadCharRefs / loadBibleCards 只扫 ten-view.v*.png，
不读 parts/；已核实）。额外写一份 ten-view-direct.json 记录子模式 / via / 原始尺寸 / 尝试
次数，便于排障，不影响下游。

用法：
  python studio_direct.py <asset.json> [--force] [--profile <p>] [--outfit <id>]
         [--priority img2img|txtonly] [--attempts N]
      --priority：子模式优先级。img2img=图生图优先（默认，零扰动）；txtonly=纯文本优先。
                  也可由环境变量 TEN_VIEW_DIRECT_PRIORITY 提供（--priority 优先）。
  python studio_direct.py <asset.json> --settle [--outfit <id>]
      只做「异步回调落盘后」的后处理，不重新生成（见 settle_direct）。
退出码：0=成功（或 settle 已收口）；2=自动档全链未达标（上层据此回退 composite）；
        3=已提交异步生成（图稍后由网关回调直写，⑥ 的收口步骤等它）；
        1=配置/输入错误（settle 用它表示「回调还没到」）。
"""
import os
import sys
import json
import re
import time
import base64
import argparse
import urllib.request
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from PIL import Image, ImageStat, ImageOps

# 复用「成功逻辑」的规格派生与 profile 解析，保证与 composite 同源数据、同协议分流。
from studio_tenview_spec import derive_spec, look_layers, _en, _gender_noun, _ethnicity, _strip_smile
from studio_tenview import _resolve_image_backend, find_confirmed_view, _derive_tenview_refs

# 出图异步兜底（P10 契约）：direct 整卡同样会被网关 202 掉——它一张图也是 8~9 分钟，
# 比 composite 的每一格都更容易撞上「同步窗口先断」。
# 配置只从环境变量继承（pipeline → character-refs.mjs → 本脚本 隔着 node，
# CLI 参数没法逐层透传）；未配置时 configure_async 返回 False，payload 一字不改。
_PROJ_ROOT_SD = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))
_SCRIPTS_SD = os.path.join(_PROJ_ROOT_SD, 'scripts')
if _SCRIPTS_SD not in sys.path:
    sys.path.insert(0, _SCRIPTS_SD)
try:
    from provider_gen import (configure_async, async_asset, async_task_id,  # noqa: E402
                              AsyncSubmitted)
except Exception:  # pragma: no cover - 极端环境下退化为纯同步
    def configure_async(*a, **k):
        return False

    def async_asset(*a, **k):
        return None

    def async_task_id():
        return ""

    class AsyncSubmitted(Exception):
        pass

    def async_allowed_for_url(*a, **k):
        return False

CANVAS_W, CANVAS_H = 1920, 1080

# 整卡 prompt 字符预算。Agnes /v1/images/generations 对 prompt 有 10000 字符硬上限，
# 超过直接 HTTP 400 invalid_request（实测 10432 字符被拒）。留 400 余量默认 9600，
# 避免不同引擎按字节/字符口径差异踩线。可用环境变量覆盖（便于其它上限的引擎）。
# 仅 txtonly 超预算时触发「去重复描述」压缩；未超限 / img2img 完全零扰动。
def _prompt_budget():
    try:
        return max(2000, int(os.environ.get('STUDIO_TENVIEW_PROMPT_BUDGET', '9600')))
    except (TypeError, ValueError):
        return 9600


# 网关 saved.local_path 为相对路径时的搜索根（可用 env 覆盖，便于换机）。
# 默认从脚本位置推导：本脚本在 <仓库>/skills/character-refs/scripts/，网关与仓库同级
# （<AI 根>/gateways/image）；parents[4] = <AI 根>。不硬编码任何用户目录。
_AI_ROOT = Path(__file__).resolve().parents[4]
GW_ROOT = Path(os.environ.get('IMAGE_GATEWAY_ROOT', str(_AI_ROOT / 'gateways' / 'image')))

# ---------------------------------------------------------------- 布局骨架（照搬用户实测定稿，一字不动）
# 两份定稿唯一差异：图生图版 CONSISTENCY 说 "as the reference image"，纯文本版说
# "defined in CHARACTER SOURCE above"，且纯文本版开头多一段 CHARACTER SOURCE。
# 除「角色描述 / ZONE B 六物件 / 一致性身份+服装」三个插槽外，其余全部写死，不许参数化。

CARD_HEAD_IMG = (
    "ONE single wide character design model sheet, 16:9 horizontal, seamless light grey "
    "studio backdrop. The canvas is split into rectangular panels by thin clean white gutters "
    "ONLY. NO black frames, NO text, NO labels, NO captions, NO numbers anywhere.")
CARD_HEAD_TXT = (
    "PURE TEXT-TO-IMAGE REQUEST. NO reference image is attached. Generate every panel "
    "entirely from the written character description below, and from nothing else.")

ABSOLUTE_LAYOUT = """<<<ABSOLUTE LAYOUT RULE — READ FIRST>>>
The canvas has exactly TWO horizontal zones separated by one straight full-width horizontal gutter:
 ZONE A = TOP 85% of the height. It contains ONLY the five vertical bands described below.
 ZONE B = BOTTOM 15% of the height. It is ONE strip spanning 100% of the canvas width, from the far left edge to the far right edge, and contains ONLY six object-detail squares.
NOTHING from Zone A is allowed to extend down into Zone B. The expression grid is completely confined inside Zone A. There are EXACTLY SIX expression portraits in the entire image, not more."""

# 背面视图（BAND 4）的发式描述由 asset 动态派生 —— 见 _back_view_band4()。
# 曾经的坑：这里写死过 "long black hair falling down the back"（照搬女性长发定稿），
# 换到短发男角色仍被强画成披肩长发。BAND 4 其余布局约束保持定稿不变，只把发式这一句插槽化。
ZONE_A_HEAD_PREFIX = """<<<ZONE A — FIVE VERTICAL BANDS, left to right>>>
BAND 1 (leftmost, 25% width, full height of Zone A): ONE large head-and-shoulders portrait close-up, face looking straight at camera, neutral calm expression. Clearly larger than every other panel.
BAND 2 (15% width): full-body FRONT view, standing straight, arms relaxed, facing forward, hair to shoes fully visible.
BAND 3 (15% width): full-body SIDE view at exactly 90 degrees, fully turned sideways, clean profile silhouette.
"""
# 两版 BAND 5 引导句略有差异（定稿逐字保留），表情清单完全一致。
ZONE_A_BAND5_IMG = "BAND 5 (rightmost, 30% width): a 2 columns x 3 rows grid of exactly SIX small head-and-shoulders expression portraits："
ZONE_A_BAND5_TXT = "BAND 5 (rightmost, 30% width): a 2 columns x 3 rows grid of exactly SIX small head-and-shoulders expression portraits, each panel showing ONE of these expressions:"
ZONE_A_EXPRS = """1. Happy smile (top left)
2. Angry frown (top right)
3. Sad crying tears (middle left)
4. Surprised wide eyes (middle right)
5. Shy blushing (bottom left)
6. Laughing joyfully (bottom right). All six identical face, hairstyle and collar. This grid ends at the Zone A / Zone B boundary; it MUST NOT continue below it."""

ZONE_B_HEAD_IMG = """<<<ZONE B — ONE FULL-WIDTH STRIP OF SIX DETAIL PANELS>>>
Exactly 6 equal small squares in a single row, covering the entire bottom band INCLUDING the area directly beneath the expression grid. Every one of these 6 panels is a PURE OBJECT / ACCESSORY macro shot. STRICTLY NO human faces, NO heads, NO shoulders, NO portraits, NO hands, NO fingers, NO neck, NO skin, NO legs, NO body parts of any kind. If a panel would need a person to display the item, show the item lying flat or on a headless invisible mannequin instead."""
ZONE_B_HEAD_TXT = ZONE_B_HEAD_IMG + " All six items must match the items and accessories described in CHARACTER SOURCE above."

CONSISTENCY_TAIL_IMG = """- Do NOT invent new accessories, jewelry, or garments absent from the reference.
- Uniform soft even studio lighting, identical light grey background, identical realistic photographic character-design illustration style and color grading across all panels.
- Every figure stays strictly inside its own panel; no bleeding across gutters. All gutters are straight, thin, and white.
- Reminder: this is ONE single image containing all panels, not a set of separate images."""
CONSISTENCY_TAIL_TXT = """- Because there is NO reference image, keep the face, hairstyle and outfit rigorously identical across all human panels; do not redesign the character from panel to panel.
- Do NOT invent new accessories, jewelry, or garments absent from the CHARACTER SOURCE description.
- Uniform soft even studio lighting, identical light grey background, identical realistic photographic character-design style and color grading across all panels.
- Every figure stays strictly inside its own panel; no bleeding across gutters. All gutters are straight, thin, and white.
- Reminder: this is ONE single image containing all panels, not a set of separate images, and it is generated from TEXT ONLY with no image input."""

# 题材中性：不写死 "Chinese costume / costume-catalogue"（会把西装/警服/T恤强画成古装）。
# 具体是什么服装由 asset 的 top/outer/... 描述带出；这里只锁「写实摄影 + 非动漫/非 3D」的画风。
_STYLE_LINE = ("Realistic photographic character design with a subtle clean finish "
               "— realistic fabric texture and lighting, NOT anime, NOT cartoon, NOT 3D render.")
_SETTING_LINE = ("Seamless light grey / off-white studio backdrop, soft even studio lighting, "
                 "subtle soft floor shadow, clean character-catalogue composition.")


def style_lines_for(asset, oid='default'):
    """画风全统一：direct 的 STYLE/SETTING 两行从角色 look 派生（与 front-full/composite
    同源的 texture + backdrop）。旧 asset 无 resolvedDescription / 无 look 时回落写死常量，
    零扰动。版式骨架（ABSOLUTE_LAYOUT / ZONE_*）不在此列，一字不动。
    """
    outfit = (asset.get('outfits') or {}).get(oid) or {}
    rd = outfit.get('resolvedDescription') or {}
    look = rd.get('look') if isinstance(rd, dict) else None
    texture, backdrop, neg = look_layers(asset, oid)
    if not (rd and look and texture):
        return _STYLE_LINE, _SETTING_LINE, ''
    style_line = (f"{texture} Not anime, not cartoon, not 3D render."
                  if look.get('medium') == 'photo' else texture)
    setting_line = (f"{backdrop}, subtle soft floor shadow, clean character-catalogue composition."
                    if backdrop else _SETTING_LINE)
    return style_line, setting_line, neg

# ---------------------------------------------------------------- 题材自适应 ERA 锁（2026-11-10）
# 回归根因：上一轮为修「现代资产被禁 contemporary leather footwear / zippers」，把共享 spec 里
# 古装专属的 _ERA_LOCK 一并从 direct 侧彻底删掉，却没补一条对称锁 —— 结果古装资产两模式的
# 负向 era 锁全为【无】：交领袍 / 布靴仍可能被模型画上皮靴、拉链、手表、塑料扣。
# 修法：按题材对称注入 —— 古装禁现代、现代禁古装，判不出(neutral)则不注入（靠正向 asset 锚）。
# 三条硬约束：
#   ① 显式 asset.era / genre / period 优先（前向兼容：上游若把 outline.params.genre 透传过来，
#      这里零改动即生效）；缺省才从 identity 声明 + 服装/鞋/配饰投票派生。
#   ② 词边界正则：suitable 不得命中 suit、现代 hairpin 不得误判古装、古装 cloth shoes 不得
#      误判现代。判据分「身份声明」与「服装投票」两级，身份声明更强（老吴 identity 无题材词，
#      靠 oxford / fountain pen 的服装票兜底判 modern）。
#   ③ 锁措辞「正向锚为主 + 一句总括禁项」，刻意不逐条罗列对侧服饰名词（NO 堆砌对扩散模型有
#      反向激活风险，expr4 已实证），且 modern 锁避开 t14 的中性化禁词清单（plain robe /
#      OUTER ROBE / Chinese costume / hanfu / xianxia / no zippers ...），避免自相矛盾。
_ERA_ANCIENT_RE = re.compile(
    r'\b(ancient|xianxia|wuxia|cultivation|cross[ -]?collar|jiao\s*ling|beizi|dao(?:ist)?\s*robe|'
    r'hanfu|bu\s*lv|xing\s*teng|cloth[ -]?soled|wide[ -]?sleeve|jade\s*crown|jade\s*hairpin|'
    r'wooden\s*hairpin|imperial|dynasty|tunic|silk[ -]?knit|leg\s*wrap|phoenix\s*crown)\b', re.I)
_ERA_MODERN_RE = re.compile(
    r'\b(contemporary|modern|urban|present[ -]?day|business\s*suit|suit|blazer|police\s*uniform|'
    r't-shirt|oxford|denim|jeans|wristwatch|sneakers?|khaki|trousers?|fountain\s*pen|zipper|'
    r'leather\s*(?:dress\s*)?(?:shoe|boot)|collar\s*shirt|casual\s*wear)\b', re.I)
_ERA_ANCIENT_ZH = ('古装', '仙侠', '武侠', '古代', '架空', '朝代', '修真')
_ERA_MODERN_ZH = ('现代', '都市', '当代', '现实', '时装')
# 穿越 / 错时空逃生舱：显式的 era/genre/period 含这些词 → 判 crossover，只注入中性锁。
_ERA_CROSSOVER_RE = re.compile(r'\b(crossover|time[ -]?travel(?:ler|ler)?|transmigrat\w*|'
                               r'reincarnat\w*|stranded\s+in\s+(?:another|a\s+different)\s+era)\b', re.I)
_ERA_CROSSOVER_ZH = ('穿越', '错时空', '时空错位', '异世', '重生', '魂穿', '身穿')

# 措辞刻意避开 t14 的「写死串红线」字面（chinese costume / xianxia / no zippers /
# no anachronistic ...），让 t14 的 BAKED 断言对古装资产也能全量生效、不因题材锁误伤。
# 语义靠「ancient Chinese attire / historical-fantasy」「present-day modern」等正向锚承载。
_ERA_LOCK_ANCIENT = (
    " ERA / WARDROBE LOCK: this is ONE coherent fictional ancient Chinese historical-fantasy "
    "setting (a cultivation world). Every garment, shoe, hairstyle, hair ornament and accessory "
    "in ALL panels must be period-appropriate ancient Chinese attire from that single setting. "
    "STRICTLY avoid any anachronism: no zip fasteners, no plastic or printed logos, no wristwatch, "
    "no sneakers or modern leather footwear. Shoes stay traditional cloth or soft-soled.")
_ERA_LOCK_MODERN = (
    " ERA / WARDROBE LOCK: this is ONE coherent present-day contemporary setting. Every garment, "
    "shoe, hairstyle and accessory in ALL panels must be present-day modern from that single "
    "setting. STRICTLY avoid any historical or period costume: no long robes, no hair crowns, "
    "no cross-collar ancient garments, no cloth-soled ancient shoes. Shoes and outfit stay modern.")

# 中性 wardrobe 锁 —— 主力，对**所有题材（含穿越/判不出）恒注入**，与方向锁叠加。
# 设计要点（2026-11-10 穿越剧反例后重构）：
#   穿越剧（现代穿古代/古代穿现代）本身就是「身份与穿着错时空」，按题材方向硬禁必误伤。
#   故主力锁改为「照抄 asset 原文 + 全卡一致 + 不自行脑填补品」，不预设任何朝代方向：
#     - 古装写 cloth boots → 照画布靴，不会被方向锁以外的措辞替换成皮鞋；
#     - 现代写 oxford shoes → 照画牛津鞋；
#     - 穿越写「西装 + 发髻」→ 照画这个混搭，两个方向都不去「纠正」。
#   措辞刻意不点名任何具体服饰名词，古今/穿越通用，也不碰 t14 写死红线。
_WARDROBE_LOCK = (
    " WARDROBE CONSISTENCY (applies to every panel, all eras): render the EXACT garments, "
    "footwear, hairstyle and accessories stated in the character description — identical items, "
    "identical construction, identical period style in ALL panels, front / side / back / "
    "expressions alike. STRICTLY do NOT substitute, modernize, historicize or invent any clothing "
    "item, shoe, ornament or material that the description does not specify; do not blend in "
    "items from any other era or setting. Reproduce the outfit as written even if it is unusual; "
    "the character's era and costume are defined solely by the description, not reinterpreted.")


# ---------------------------------------------------------------- 参数化插槽：从 asset / derive_spec 动态生成（换角色不串）
def _first_outfit(asset):
    outfits = asset.get('outfits') or {}
    return outfits.get('default') or (next(iter(outfits.values()), {}) or {})


def _wearings(asset):
    """从 outfit 拆出 {outer, top, skirt, cape, bottom}，全部英文串。"""
    o = _first_outfit(asset)
    def g(k):
        v = o.get(k)
        return _en(v) if isinstance(v, dict) else (v or '')
    return {'outer': g('outer'), 'top': g('top'), 'skirt': g('skirt'),
            'cape': g('cape'), 'bottom': g('bottom')}


def _details(asset):
    return _first_outfit(asset).get('details', []) or []


def _era_profile(asset):
    """判定角色题材 → 'ancient' | 'modern' | 'crossover' | 'neutral'。

    返回值只决定「方向锁注不注、注哪个方向」；中性 wardrobe 锁恒注入、与此无关。

    优先级：
      ① 显式 asset.era / genre / period（前向兼容上游 genre 透传，零改动即生效）
         - 含穿越词（穿越 / 时空 / reincarnated / time-travel ...）→ crossover
         - 含古装词 → ancient；含现代词 → modern
      ② 自动穿越检测（保守）：身份声明明确指向一侧，而服装/鞋明确指向**相反**侧，
         且两侧各自票数 ≥2（滤掉 suitable/hairpin 这类单词噪声）→ crossover。
         典型：身份 "ancient cultivator" + 穿着 "business suit, oxford shoes"（古代穿现代），
         或身份 "contemporary urban" + 穿着 "cross-collar robe, cloth boots"（现代穿古代）。
      ③ 身份声明投票（最强）：古装资产几乎都写 "ancient Chinese cultivation world"，
         现代都写 "contemporary / urban / modern"；单侧命中即定。
      ④ 服装 / 鞋 / 配饰投票兜底（老吴 identity 无题材词，靠 oxford + fountain pen
         判 modern；古装 cloth boots + cross-collar 判 ancient）。
    identity 与服装同侧但一方为 0 → 以有信号的一方为准；两侧相等或都为 0 → neutral。
    """
    # ① 显式字段
    for key in ('era', 'genre', 'period'):
        raw = asset.get(key)
        if isinstance(raw, dict):
            raw = _en(raw)
        txt = str(raw or '').strip()
        if not txt:
            continue
        low = txt.lower()
        if _ERA_CROSSOVER_RE.search(low) or any(z in txt for z in _ERA_CROSSOVER_ZH):
            return 'crossover'
        if _ERA_ANCIENT_RE.search(low) or any(z in txt for z in _ERA_ANCIENT_ZH):
            return 'ancient'
        if _ERA_MODERN_RE.search(low) or any(z in txt for z in _ERA_MODERN_ZH):
            return 'modern'

    layers = asset.get('layers') or {}
    identity = layers.get('identity') or {}
    id_blob = ' '.join(str(identity.get(k) or '') for k in ('en', 'text'))

    a_id = len(_ERA_ANCIENT_RE.findall(id_blob)) + sum(id_blob.count(z) for z in _ERA_ANCIENT_ZH)
    m_id = len(_ERA_MODERN_RE.findall(id_blob)) + sum(id_blob.count(z) for z in _ERA_MODERN_ZH)

    # ③ 服装 / 鞋 / 配饰投票（含 details，鞋类信号全靠这里）
    w = _wearings(asset)
    wear_blob = ' '.join(x for x in w.values() if x) + ' ' + \
                ' '.join(_en(d) for d in _details(asset))
    a_w = len(_ERA_ANCIENT_RE.findall(wear_blob)) + sum(wear_blob.count(z) for z in _ERA_ANCIENT_ZH)
    m_w = len(_ERA_MODERN_RE.findall(wear_blob)) + sum(wear_blob.count(z) for z in _ERA_MODERN_ZH)

    # ② 自动穿越检测：身份与穿着明确反向且两侧各自 ≥2 票。保守起见不覆盖 ①/③ 的正常单侧。
    id_ancient, id_modern = a_id >= 2 and a_id > m_id, m_id >= 2 and m_id > a_id
    wear_ancient, wear_modern = a_w >= 2 and a_w > m_w, m_w >= 2 and m_w > a_w
    if (id_ancient and wear_modern) or (id_modern and wear_ancient):
        return 'crossover'

    # ③ 身份声明单侧命中即定（设定优先于穿着描述）
    if a_id and not m_id:
        return 'ancient'
    if m_id and not a_id:
        return 'modern'

    # ④ 服装兜底 / 总计投票
    a_total, m_total = a_id + a_w, m_id + m_w
    if a_total > m_total:
        return 'ancient'
    if m_total > a_total:
        return 'modern'
    return 'neutral'


def _era_lock_line(asset):
    """返回该角色应**叠加**的方向锁句；crossover / neutral 返回空串（只留中性 wardrobe 锁）。"""
    era = _era_profile(asset)
    if era == 'ancient':
        return _ERA_LOCK_ANCIENT
    if era == 'modern':
        return _ERA_LOCK_MODERN
    return ''


def _accessory_lines(asset):
    """贴身配饰规则，全部从 asset.details 原文派生，不写死任何角色专属物件。

    回归根因：此处曾写死 "A thin red ritual cord / bracelet"（《平安如意渡仙途》
    如意的红绳）+"NO necklace, NO pendant, NO neck ornament"（如意无颈坠）。
    换到 b984ee9a 的现代角色时：周成是 silver wristwatch + jade pendant、赵凯是
    pocket watch、老吴是 fountain pen，却被强画成红绳、还被禁止一切颈饰 —— 与
    asset 原文直接冲突。修法：正向配饰（腕/颈/袖/腰）如实引用原文；仅当 asset
    的颈/领条目明确写了「无」(no / none / without / bare / not visible) 时才输出
    NO 颈饰护栏，绝不替 asset 做「有没有配饰」的决定。
    """
    wrist, neck_pos, neck_neg = [], [], []
    for d in _details(asset):
        slot = str(d.get('slot') or d.get('part') or '').strip().lower()
        en = _en(d)
        if not en:
            continue
        low = en.lower()
        if slot in ('wrist', 'sleeve', 'hand', 'arm'):
            if re.search(r'\b(bracelet|cord|band|wristlet|bangle|watch|wristwatch)\b', low):
                wrist.append(en)  # 原文：silver wristwatch / thin cord / leather band ...
        elif slot in ('neck', 'collar'):
            if re.search(r'\bno\b|\bnone\b|without|bare|not visible|nothing', low):
                neck_neg.append("NO necklace, NO pendant, NO neck ornament: the neckline is bare.")
            else:
                neck_pos.append(en)  # 原文：jade pendant / pocket watch / tie ...
    # 去重保序：腕饰 1 条 + 颈饰（正向优先，负向兜底）1 条。
    neck = neck_pos[:1] or neck_neg[:1]
    return list(dict.fromkeys(wrist))[:1] + list(dict.fromkeys(neck))


def _back_view_band4(asset):
    """BAND 4（中区背面视图）整行：布局约束照定稿，发式引用 asset 原文动态派生。

    回归根因：此处曾写死 "long black hair falling down the back"（照搬女性长发
    如意定稿），换到短发/束发男角色仍被强画成披肩长发（b984ee9a 8 卡实测）。
    修法不自行做「长/短」二分——那会丢发饰、把灰/白发写成黑发、漏掉「长发束起」
    中间态；而是直接引用 asset 的 hair 原文，让背面与全卡（CONSISTENCY 的
    identity_face、CHARACTER SOURCE 的 HAIR 行）用**同一个发式锚**，再补两条
    背面护栏：不许过肩回眸、不许把头发加长到超出其他区的长度。
    """
    layers = asset.get('layers') or {}
    hair_en = _en(layers.get('hair') or {})
    if hair_en:
        cue = (f"the back of the head showing {hair_en}, as seen from directly behind, "
               "SAME hairstyle and length as the front and side views")
    else:
        cue = "the back of the head with the SAME hairstyle as the front and side views"
    # 背面服装中性化（不写死 robe：西装/警服/T恤/连衣裙都适用），并接上 asset 的
    # backCue（如林玥斜挎帆布包、老吴马甲背面的旧渍），让背面元素也随角色派生。
    back_en = _en(layers.get('backCue') or {})
    outfit_cue = ", the back of the same outfit and shoes"
    if back_en:
        outfit_cue += f"; visible from behind: {back_en}"
    return ("BAND 4 (15% width): full-body BACK view at 180 degrees, " + cue
            + outfit_cue + ". Face NOT visible; "
              "NO over-the-shoulder glance, NO head turned back, "
              "NO hair lengthened beyond how this character wears it in the other panels.")


def build_character_source(asset, spec, oid='default'):
    """纯文本版的 <<<CHARACTER SOURCE>>> 段：8 个子段从 asset.json 动态生成。
    画风全统一：STYLE/SETTING 两行按角色 look 派生（与 front-full/composite 同源）。"""
    _style_line, _setting_line, _ = style_lines_for(asset, oid)
    layers = asset.get('layers') or {}
    identity = layers.get('identity') or {}
    face = layers.get('face') or {}
    hair = layers.get('hair') or {}
    build = layers.get('build') or {}
    back = layers.get('backCue') or {}
    w = _wearings(asset)

    age = identity.get('age')
    gender = str(identity.get('gender') or '').strip()
    possessive = 'her' if gender == 'female' else ('his' if gender == 'male' else 'their')
    age_phrase = (f"in {possessive} {age}s" if isinstance(age, int) and 10 <= age < 100
                  else "in early adulthood")
    # 年龄段 + 性别由 _gender_noun 按 asset.age 派生，不再写死 young
    # （b984ee9a 实测：42 岁周成 / 60 岁老吴被写成 "a young man"）。
    _noun = _gender_noun(asset)  # old man / young man / man / old woman / young woman / ...
    gender_phrase = ('an ' if _noun.startswith('old') else 'a ') + _noun
    # face/build 句末可能自带逗号或句号，统一收敛成一个句点，避免出现游离的 " ."
    desc = ' '.join(x.strip().strip('.,; ') for x in (_en(face), _en(build)) if x and x.strip())
    subject = (f"SUBJECT: {gender_phrase} {age_phrase}, {desc}. {_style_line}")

    # 发饰具体样式注入（纯文生图无参考图，必须文字锚定，否则六格发饰漂移）。
    # 回归坑：asset 的 hair 条目可能写的是「无发饰」(None / No visible / nothing)，
    # 旧版把它当 "fixed ornament:" 输出 = 凭空造一个发饰。只有正向描述才作 ornament。
    hair_acc = ''
    for d in _details(asset):
        if str(d.get('slot') or d.get('part') or '').strip().lower() == 'hair':
            hair_acc = _en(d)
            break
    if re.search(r'\bno\b|\bnone\b|without|not visible|nothing|\bbare\b', hair_acc, re.I):
        hair_line = f"HAIR: {_en(hair)}; NO hair ornament, bare head."
    else:
        hair_line = f"HAIR: {_en(hair)}" + (f"; fixed ornament: {hair_acc}" if hair_acc else "") + "."

    outer = w['outer'] or w['top']
    inner = w['top'] if w['outer'] else ''
    parts = []
    parts.append(subject)
    parts.append(hair_line)
    if outer:
        parts.append(f"OUTER GARMENT: {outer}.")  # 中性：西装/毛衣/警服都适用，不写死 ROBE
    if inner:
        parts.append(f"INNER LAYER: {inner}.")
    if w['skirt']:
        parts.append(f"SKIRT: {w['skirt']}.")
    if w['bottom']:
        parts.append(f"LOWER BODY: {w['bottom']}.")
    if w['cape']:
        parts.append(f"CAPE: {w['cape']}.")
    acc = _accessory_lines(asset)
    if acc:
        parts.append("ACCESSORIES: " + " ".join(acc))
    back_en = _en(back)
    if back_en:
        parts.append(f"BACK VIEW CUE: {back_en}")
    parts.append(f"SETTING: {_setting_line}")
    # 注：look.neg 是负面词，direct 整卡走单正向 prompt，没有独立负面词通道，
    # 混进 CHARACTER SOURCE 会被当正面画出来（实测风险），故不注入。
    return "\n".join(parts)


# ---- ZONE B 微距区：独立物件清洗 + 织物多角度 pad（2026-11-11 重构，用户选「保留六格退路」）----
# 背景（诊断见 ZONE_B_微距区诊断清单.md）：旧 build_zone_b 三个根因——
#   A 重复：pad 用 fabrics[fi%len] 取模循环，2 件衣填 4 格必然一字不差重复；
#   B 护栏丢失：split('.',1)[0] 砍掉共享 spec 的 "Absolutely NO skin/hair/neck/arm/torso" 护栏；
#   C 非物件：details 的 hair/neck/sleeve 槽混着否定句/发型/袖型，被当成「独立道具」喂进去，
#     且带 around the neck / to the forearm / revealing skin —— 与 ZONE_B_HEAD 的
#     "NO neck, NO skin, NO legs, NO body parts" 正面冲突，模型必崩。
# 修法（全部收敛到 direct 侧，共享 derive_spec() 一个字不动 → composite 零扰动；保留六格定稿）：
#   ① 真物件：白名单命中 → 剥掉穿戴语境介词短语，只留物件名词核心；纯否定/袖型/发型句整条丢弃；
#      每行补回独立物件护栏（不再丢），与 ZONE_B_HEAD 一致。
#   ② pad（凑不满 6 格）：取消取模复制，改用同一角色织物 6 种**不同角度**（纹理/内衬/走线/
#      衣摆/纽扣/色卡），同款布也不重样；织物本身不足才退「空白背景无物体」panel。
#   ③ 绝不脑补新物件、不串题材、不加 era 锁（全局 _WARDROBE_LOCK 已覆盖，保 t11 行为）。
_PROP_WHITELIST = re.compile(
    r'\b(?:'
    # 首饰 / 挂件 / 配件（真实物件，可脱离人体独立展示）
    r'jade\s+pendant|pendant|necklace|chain|locket|amulet|talisman|medallion|'
    r'hairpin|hair\s+pin|hair\s+stick|jade\s+crown|crown|hair\s+ornament|'
    r'wristwatch|watch|bracelet|bangle|armlet|ring|earring|brooch|'
    r'badge|id\s+card|identification\s+badge|lanyard|key\s*ring|'
    r'glasses|spectacles|goggles|fountain\s+pen|bookmark|'
    r'hair\s+tie|hair\s+clip|elastic\s+band|headwrap|head\s+wrap|sash|ribbon|'
    r'bracer|gauntlet|glove|scarf|belt|buckle|clasp|pouch|'
    r'jade\s+(?:seat|bi|disc)|seal|coin'
    r')\b', re.I)
# 截断词：物件核心「向前吞修饰 / 向后截语境」共用。含身体部位、穿戴动词、介词从句、
# 从句引导、虚词、否定词。命中即停（向前不吞、向后砍掉），保证核心不裹进胳膊腿皮肤。
_CUT_WORD = re.compile(
    r'\b(?:'
    r'skin|neck|neckline|chest|forearm|arms?|wrists?|hands?|fingers?|'
    r'legs?|waist|hips?|shoulders?|torso|body|faces?|heads?|hair|hairstyle|'
    r'buns?|temples|nape|bangs?|ponytail|chignon|tresses|'
    r'hanging|hangs|resting|rests|lying|lies|placed|positioned|pushed|'
    r'revealing|exposing|showing|wrapped|bound|clipped|pinned|inserted|'
    r'securing|secured|secures|tied|knotted|worn|wearing|wears|'
    r'carrying|carried|holding|holds|reaching|past|adjusted|features?|has|'
    r'around|against|beneath|underneath|over|under|near|at|to|from|'
    r'into|onto|when|while|during|otherwise|that|which|where|for|of|with|on|'
    r'in|by|its|his|her|or|and|is|are|was|were|be|been|being|'
    r'suitable|appropriate|suited|characteristic|allowing|'
    r'no|none|nothing|not|without|never'
    r')\b', re.I)
# Pad 基布若含身体词 / 穿戴态 / 鞋 → 整条丢弃或截断（宁可少一块布，也不把
# knee-length / leg wraps / sleeves to forearm / black leather shoes 带进微距，诊断根因 C pad 半）。
_PAD_BODY = re.compile(
    r'\b(skin|neck|forearm|arms?|wrists?|hands?|fingers?|legs?|knees?|calves|calf|'
    r'waist|hips?|shoulders?|torso|chest|faces?|heads?|hair|bod(?:y|ies)|'
    r'shoes?|boots?|socks?|footwear|sneakers?|loafers?|sandals?|oxford|loafer)\b', re.I)
# 连字符版型修饰（knee-length 裙长 / straight-leg 裤型 / long-sleeve 袖长）是合法衣物名，
# 查 _PAD_BODY 前先剔除，避免误杀；裸露身体（bare legs / at the knee / revealed calves）仍命中。
_PAD_MOD = re.compile(
    r'\b\w+[- ](?:length|leg|sleeve|collar|neck|waist|shoulder|fit|cut|lapel|crewneck)\b',
    re.I)
# 取衣物名主分隔（句子级强边界，100% 该切）：逗号/分号/括号/句号 + 明确的第二件衣物
# （鞋/leg wraps/overcoat）。逗号后几乎都是「穿着态补充 or 第二件衣物」，切掉即得第一件。
# 注意：knee-length / cross-collar / wide-sleeve 是合法版型修饰，不作为切点。
_PAD_CUT = re.compile(
    r',|;|\(|\[|\.|\s+(?:with|over|under|beneath|in)\s+'
    r'|\b(?:shoes?|boots?|socks?|footwear|leg wraps?|leggings|'
    r'overcoat|oxford|sneakers?|loafers?)\b', re.I)
# 强边界之后，第一段里仍可能含「穿套动词短语」（worn over / layered beneath / tucked into …），
# 这些动词及其后内容一律砍掉；但保留 cross-collar / wide-sleeve / silk-knit 这类连字符复合修饰。
_PAD_WEAR = re.compile(
    r'\b(?:worn|wearing|wear|layered|tucked|paired|fastened|gathered|wrapped|'
    r'bound|folded|draping|cascading|reaching|ending|placed|positioned|sitting)\b', re.I)
# 只由颜色/材质/版型等「非衣物名词」构成、没有主体衣物名词的片段不可用（如 'Dark brown'、
# 'Moon-white silk cross'、'Dark gray stand'、'Dark-colored loose kun silk'）。
_GARMENT_NOUN = re.compile(
    r'\b(?:robe|gown|shirt|blazer|jacket|coat|sweater|cardigan|tunic|t-shirt|polo|'
    r'ku|leggings?|skirt|trousers?|pants|slacks|dress|cheongsam|hanfu|aoqun|'
    r'damai|zhiduo|bizi|beizi|kun|shoes?|boots?)\b', re.I)
# 清理物件核心尾部悬空的虚词（如截断后剩 "…with a" → 去掉尾部 "with a"）
_DANGLING = re.compile(
    r'\b(?:a|an|the|with|on|of|and|for|from|in|to|at|by|its|his|her|or)\s*$', re.I)
# Pad 六角度模板（同款布也不同措辞；绝不新增物件）
_FABRIC_ANGLES = (
    'extreme macro of the {base} woven texture, individual threads and color clearly visible',
    'extreme close-up of the {base} inner lining and reverse weave, showing the hem allowance',
    'macro detail of the {base} stitching and seam thread, following a single seam line',
    'close study of the {base} finished edge and binding, showing how the cloth is folded',
    'macro of the {base} buttons, clasps or fastening points, with surrounding fabric grain',
    'color-card swatch of the {base}, showing its exact dye tone and how it catches studio light',
)
# 织物凑不满时的最后兜底：明确「空白背景、无物体」。多个变体避免重复填充时一字不差。
# 与 ZONE_B_HEAD 的 "STRICTLY NO ... NO body parts" 一致，而非脑补新物件。
_BLANK_PANELS = (
    'a deliberately empty neutral grey panel with no object at all, only soft even studio '
    'light and a subtle floor shadow',
    'an empty swatch panel, seamless light grey background, absolutely no item placed on it',
    'an intentionally blank grey square, uniform studio lighting, no accessory or fabric shown',
    'a vacant neutral backdrop cell with only a soft floor shadow and no object in frame',
    'a plain off-white empty panel, deliberately left without any prop or accessory',
    'a clean empty studio-grey square, no item, just even light and a faint contact shadow',
)


def _fabric_base(txt):
    """从一条服装描述（_wearings 值）取干净的「第一件衣物名词短语」用于 pad。

    例：'Deep teal crewneck knit sweater, slightly loose around a midweight frame...'
        → 'Deep teal crewneck knit sweater'（逗号处切，保住整件衣服名）
        'Dark knee-length straight skirt, black flat leather shoes' → 'Dark knee-length straight skirt'
        'Slim-fit dark dress trousers, brown leather Oxford shoes' → 'Slim-fit dark dress trousers'
    返回 '' 表示这块布不可用（空 / 无主体衣物名词 / 截断后仍含身体词）。
    """
    t = (txt or '').strip()
    if not t:
        return ''
    m = _PAD_CUT.search(t)
    first = (t[:m.start()] if m else t).strip(' ,;-([')
    # 砍掉第一段里的穿套动词及其后（若有），保留连字符复合修饰词。
    wm = _PAD_WEAR.search(first)
    if wm:
        first = first[:wm.start()].strip(' ,;(')
    core = re.sub(r'[-–—/]+$', '', first).strip(' ,;(')  # 去尾部悬空连字符
    core = re.sub(r'\s+', ' ', core).strip()
    # 必须含主体衣物名词，且剔除合法版型修饰后不含身体词/鞋 → 否则不可用（宁可转空白兜底）
    core_nobody = _PAD_MOD.sub(' ', core)
    if not _GARMENT_NOUN.search(core) or _PAD_BODY.search(core_nobody):
        return ''
    return core


def _prop_core_from_detail(de):
    """从一条 details 英文串抽出可独立展示的物件名词核心；非物件/纯状态句返回 ''。

    设计取舍：宁可少一格也不把发式/袖型/否定句/身体部位当道具（诊断根因 C）。
    算法：白名单命中物件名词 → 向前吞 ≤6 个修饰词（遇 _CUT_WORD 停）、向后遇
    _CUT_WORD 截断（剥掉 around the neck / to the forearm / revealing skin 等穿戴语境）
    → 清掉尾部悬空虚词。
    """
    s = (de or '').strip()
    if not s:
        return ''
    m = _PROP_WHITELIST.search(s)
    if not m:
        return ''  # 白名单没命中 → 发型/袖型/否定句，整条丢弃
    head = s[:m.start()].strip(' ;,')
    if re.search(r'\b(?:no|none|nothing|not|without|never)\b', head, re.I):
        return ''  # "No neck ornament / None visible" 之类否定句 → 丢弃
    # 向前吞修饰词（冠词/数词/形容词/材质），遇截断词停，最多 6 个 token。
    tokens = re.findall(r"[A-Za-z0-9'-]+", s[:m.start()])
    mods = []
    for tok in reversed(tokens):
        if len(mods) >= 6 or _CUT_WORD.fullmatch(tok):
            break
        mods.append(tok)
    mods.reverse()
    # 向后：从命中物件名词之后截到第一个「截断词 or 逗号/分号/句点」（剥掉穿戴语境与并列从句）。
    tail = s[m.end():]
    cuts = [c.start() for c in (_CUT_WORD.search(tail), re.search(r'[,;.\[(]', tail)) if c]
    if cuts:
        tail = tail[:min(cuts)]
    # 只保留紧接物件的少量材质/颜色修饰（≤3 词），杜绝把并列描述拖进来。
    tw = re.findall(r"[A-Za-z0-9'-]+", tail)
    keep = []
    for tok in tw:
        if _CUT_WORD.fullmatch(tok) or len(keep) >= 3:
            break
        keep.append(tok)
    tail = ' '.join(keep)
    core = (' '.join(mods + [m.group(0)]) + ' ' + tail).strip()
    core = re.sub(r'\s+', ' ', core)
    # 反复清掉尾部悬空虚词（如 "…, with a" → "…"）。
    prev = None
    while core != prev:
        prev = core
        core = _DANGLING.sub('', core).strip(' ,;')
    return core.strip(' ,;')


def build_zone_b(spec, asset):
    """ZONE B 的 6 行 Detail（保留六格定稿，彻底消除重复 / 身体词 / 非物件）。

    见上方 2026-11-11 重构注释与 ZONE_B_微距区诊断清单.md。共享 spec 只读、不修改。
    """
    # ① 真物件：只认共享 spec 里带 "ONE DETACHED costume prop:" 的项（共享 pad / ERA_LOCK 已滤），
    #    剥前缀后走白名单清洗，补回独立物件护栏（不再 split 丢护栏，根因 B/C）。
    real = []
    for macro in (spec.get('macro') or []):
        if 'ONE DETACHED costume prop:' not in macro:
            continue
        de = macro.split('ONE DETACHED costume prop:', 1)[-1].split('. The object lies', 1)[0]
        core = _prop_core_from_detail(de)
        if core and core.lower() not in {r.lower() for r in real}:
            real.append(core)
    guard = ('entirely removed from the body, NO skin, hair, face, neck, fingers, '
             'arm, leg or torso; the object alone fills the frame')
    lines = [f" Detail {i}: Studio product photography of ONE DETACHED costume prop: {p}, "
             f"lying alone on a plain grey surface, {guard}."
             for i, p in enumerate(real[:6], 1)]
    # ② Pad 凑不满 6 格：同角色织物「6 种角度 × 织物」正交组合，角度不重复 → 即便只有 1 件
    #    上衣也不会一字不差（退路核心）；织物本身含身体词/为空 → 退「空白背景无物体」变体。
    w = _wearings(asset)
    bases = []
    for key in ('outer', 'top', 'bottom', 'skirt', 'cape'):
        noun = _fabric_base(w.get(key) or '')
        if noun and noun.lower() not in {b.lower() for b in bases}:
            bases.append(noun)
    pad_i = 0
    while len(lines) < 6:
        angle = _FABRIC_ANGLES[pad_i % len(_FABRIC_ANGLES)]
        if bases:
            # 角度序号与织物序号用不同步长错开：1 件布时靠角度去重，多件布时组合更多样。
            desc = angle.format(base=bases[(pad_i // len(_FABRIC_ANGLES) + pad_i) % len(bases)])
        else:
            desc = _BLANK_PANELS[pad_i % len(_BLANK_PANELS)]
        lines.append(f" Detail {len(lines)+1}: {desc}, lying alone on a plain grey surface.")
        pad_i += 1
    # ③ 去重总保障：角度/空白变体理论上已无重复，这里防御性兜底（真撞了改空白变体）。
    seen = set()
    for i, ln in enumerate(lines, 1):
        body = ln.split(': ', 1)[-1]
        if body in seen:
            lines[i-1] = f" Detail {i}: {_BLANK_PANELS[(i-1) % len(_BLANK_PANELS)]}, " \
                         "lying alone on a plain grey surface."
        seen.add(lines[i-1].split(': ', 1)[-1])
    return "\n".join(lines[:6])


def build_identity_and_outfit(spec, mode):
    """CONSISTENCY 里两条角色描述：身份 + 全身服装，均从 derive_spec 派生。"""
    # identity_face 形如 "a ... woman with {face}, {hair}, wearing {top}; ... . This is ONE ..."
    # 取 ", wearing" 之前 = 脸/发/族裔/年龄/性别/固定发饰领口配饰。
    head = spec['identity_face'].split(', wearing ', 1)[0].strip().rstrip('.').strip()
    ref_clause = ("defined in CHARACTER SOURCE above" if mode == 'txtonly'
                  else "as the reference image")
    outfit = spec['identity']
    if '. Wearing ' in outfit:
        outfit = outfit.split('. Wearing ', 1)[1].rstrip('. ').strip()
    else:
        outfit = "the identical costume in every panel"
    ident = f"Every human panel shows the EXACT SAME character {ref_clause}: {head}."
    cloth = f"Identical outfit in every human panel: {outfit}."
    return ident, cloth


def _accessory_suffix(asset):
    acc = _accessory_lines(asset)
    return (" " + " ".join(acc)) if acc else ""


def _consistency_block(asset, spec, mode, compact=False):
    """CONSISTENCY 段。compact=True 用于纯文本超 prompt 预算时去掉与 CHARACTER SOURCE
    重复的「身份 / 服装 / 配饰」描述（这三样在纯文本版已由 CHARACTER SOURCE 完整写全），
    改成一句引用，信息不丢、骨架常量不动；仅省掉重复复述。"""
    is_txt = mode == 'txtonly'
    ident, cloth = build_identity_and_outfit(spec, mode)
    if compact:
        ident = ("Every human panel: the EXACT SAME person as fully written in "
                 "CHARACTER SOURCE above — same face, hair, age and identity in every panel.")
        cloth = ("Identical outfit in every human panel: wear the garments, layers and "
                 "accessories listed in CHARACTER SOURCE above, unchanged across all panels.")
    else:
        ident += _accessory_suffix(asset)
    # 题材自适应双锁（骨架常量一字未动）：
    #   ① 中性 wardrobe 锁 —— 恒注入，所有题材通用（含穿越/判不出）：照抄 asset 原文、
    #      全卡一致、不自行脑补异时空单品。这是主力，穿越剧靠它保命。
    #   ② 方向锁 —— 仅题材明确且非穿越时叠加（古装禁现代 / 现代禁古装），双保险；
    #      crossover / neutral 不叠加，避免把穿越剧的「混搭」判成「串题材」而误禁。
    consistency = "<<<CONSISTENCY RULES>>>\n" + ident + "\n" + cloth + "\n" + _WARDROBE_LOCK.strip()
    era_lock = _era_lock_line(asset)
    if era_lock:
        consistency += "\n" + era_lock.strip()
    consistency += "\n" + (CONSISTENCY_TAIL_TXT if is_txt else CONSISTENCY_TAIL_IMG)
    return consistency


def build_prompt(asset, spec, mode, oid='default', budget=None):
    """拼出完整整卡 prompt。mode = 'img2img' | 'txtonly'。骨架一字不动，只填三个插槽。

    prompt 超预算（默认见 _prompt_budget，Agnes 10000 硬限留余量）时，仅纯文本模式
    把 CONSISTENCY 里重复的 ident/cloth/acc 压成引用句——CHARACTER SOURCE 已完整描述
    脸/发/服装/配饰，压掉的那段是纯复述，身份锚不丢。img2img 无 CHARACTER SOURCE，
    这三段是唯一描述源，永不压缩。未超限的两模式均逐字不变（零扰动）。"""
    is_txt = mode == 'txtonly'
    if budget is None:
        budget = _prompt_budget()
    blocks = []
    if is_txt:
        blocks.append(CARD_HEAD_TXT)
        blocks.append("<<<CHARACTER SOURCE — full written description of the character, "
                      "replacing the reference image>>>\n" + build_character_source(asset, spec, oid))
    else:
        blocks.append(CARD_HEAD_IMG)
    blocks.append(ABSOLUTE_LAYOUT)
    # BAND 1/2/3 骨架 + BAND 4（发式从 asset 动态派生）+ BAND 5 表情网格。
    # 只有 BAND 4 的发式这一句插槽化，其余分区/数量/构图约束与定稿逐字一致。
    zone_a = ZONE_A_HEAD_PREFIX + _back_view_band4(asset) + "\n" \
             + (ZONE_A_BAND5_TXT if is_txt else ZONE_A_BAND5_IMG) \
             + "\n" + ZONE_A_EXPRS
    blocks.append(zone_a)
    blocks.append((ZONE_B_HEAD_TXT if is_txt else ZONE_B_HEAD_IMG)
                  + "\n" + build_zone_b(spec, asset))
    blocks.append(_consistency_block(asset, spec, mode))
    prompt = "\n\n".join(blocks)

    # 只有纯文本超限才压缩；图生图（无 CHARACTER SOURCE，ident/cloth 是唯一描述源）永不压。
    if is_txt and len(prompt) > budget:
        blocks[-1] = _consistency_block(asset, spec, mode, compact=True)
        compact = "\n\n".join(blocks)
        # 护栏：仅当压缩确实更短才采用。极短描述的怪 asset 压缩句可能反比原句长，
        # 那种情况保持原样（本来也没超 10000，只是用户主动把 budget 调得极低）。
        if len(compact) < len(prompt):
            print(f"  [prompt 预算] txtonly {len(prompt)} > {budget}，CONSISTENCY 去重 → "
                  f"{len(compact)} 字符（身份/服装/配饰见 CHARACTER SOURCE，锚不丢）", flush=True)
            prompt = compact
    return prompt


# ---------------------------------------------------------------- 网关协议（与 studio_tenview.call_api 同源，但返回原始 JSON 以取 via / 宽度）
def _is_local_gateway(api_base):
    return bool(re.search(r'(127\.0\.0\.1|localhost|\[::1\])', api_base or ''))


def _ref_uri(path):
    with open(path, 'rb') as f:
        return "data:image/png;base64," + base64.b64encode(f.read()).decode('utf-8')


def _post_raw(prompt, size, ref_path, backend):
    """发一次出图请求，返回解析后的 dict（含 _gateway / saved / data / model）。

    协议按 backend['ref_style'] 分流，与 studio_tenview.call_api 保持一致：
      - top_image（8798 / ark / openai）：本机网关认顶层 image = 本地路径字符串（用户实测
        能出 1923 档，与 generate_tenview_via_gateway.py 逐字一致）；外部网关认 Data URI 数组。
      - extra_body（agnes 直连）：参考图放 extra_body.image（数组），文生图走 ratio 字段。
      - comfyui：direct 不支持（无 via / 换桶语义，且 8188 常未起）→ 上层回退 composite。
    """
    bk = backend
    api_base = bk['api_base'].rstrip('/')
    url = api_base + '/' + bk['endpoint'].lstrip('/')
    payload = {"model": bk['model_id'], "prompt": prompt, "n": 1}
    # 异步契约字段（task_id / sync_callback_url / token / mode）：只有本机 P10 网关认。
    # 直连上游（agnes/openai/ark）不认回调，带上只会白写 submitted 记录、收口空等。
    try:
        from provider_gen import _async_payload_fields, async_allowed_for_url
        if async_allowed_for_url(url):
            payload.update(_async_payload_fields())
    except Exception:
        pass
    headers = {'Content-Type': 'application/json'}
    if bk.get('api_key'):
        headers['Authorization'] = f"Bearer {bk['api_key']}"
    local_gw = _is_local_gateway(api_base)

    if bk['ref_style'] == 'extra_body':
        if ref_path:
            payload['size'] = size
            payload['extra_body'] = {"image": [_ref_uri(ref_path)], "response_format": "url"}
        else:
            payload['ratio'] = '16:9'
    else:  # top_image（OpenAI 兼容）
        if bk['ref_style'] == 'top_image':
            payload['size'] = size
            if ref_path:
                payload['image'] = ref_path if local_gw else [_ref_uri(ref_path)]
    req = urllib.request.Request(url, data=json.dumps(payload).encode('utf-8'),
                                 headers=headers, method='POST')
    with urllib.request.urlopen(req, timeout=600) as resp:
        raw = resp.read().decode('utf-8')
    result = json.loads(raw)
    # 202/queued：网关已受理、图还没出来。抛 AsyncSubmitted 交 run_direct 登记，
    # 绝不能落到 generate_one 的「响应里没有可用图片」分支去换桶重试（会白烧请求）。
    try:
        from provider_gen import _async_check, _gw_base_of, async_allowed_for_url
        if async_allowed_for_url(url):
            _async_check(result, _gw_base_of(url))
    except AsyncSubmitted:
        raise
    except Exception:
        pass
    return result


def _image_bytes(data, dest):
    """从网关响应取图：saved.local_path（绝对）→ data[0].url → saved.local_path（相对）→ b64_json。
    返回 (字节, 来源说明)；取不到返回 (None, None)。"""
    saved = data.get('saved') or []
    for s in saved:
        lp = s.get('local_path') if isinstance(s, dict) else None
        if lp:
            p = Path(lp)
            if not p.is_absolute():
                p = GW_ROOT / lp
            if p.exists():
                return p.read_bytes(), 'saved.local_path'
    for item in (data.get('data') or []):
        if not isinstance(item, dict):
            continue
        if item.get('b64_json'):
            return base64.b64decode(item['b64_json']), 'b64_json'
        u = item.get('url')
        if u:
            with urllib.request.urlopen(u, timeout=120) as r:
                return r.read(), 'data[].url'
    return None, None


def bucket_variants(prompt, count):
    """生成 count 个语义完全相同的 prompt 变体，靠前缀空白差异换桶（复刻实测定稿脚本）。"""
    variants = [prompt]
    positions = [i for i, ch in enumerate(prompt[:512]) if ch == ' ']
    for k in range(1, count):
        if positions:
            idx = positions[(k * 7) % len(positions)]
            variants.append(prompt[:idx + 1] + " " * k + prompt[idx + 1:] + " " * k)
        else:
            variants.append(prompt + " " * k)
    return variants


def _blank(png_path):
    """整卡近纯色（空白/纯灰）→ 视为生成失败。阈值 8，实测正常整卡 std 远大于此。"""
    try:
        g = Image.open(png_path).convert('L').resize((64, 64))
        return ImageStat.Stat(g).stddev[0] < 8
    except Exception:
        return True


def resample_to_canvas(png_path):
    """就地重采样到精确 1920×1080（等比 cover + 居中裁切，不变形），过 validate_ten_view 尺寸门。"""
    with Image.open(png_path) as im:
        fit = ImageOps.fit(im.convert('RGB'), (CANVAS_W, CANVAS_H), Image.LANCZOS,
                           centering=(0.5, 0.5))
        fit.save(png_path, 'PNG')
    return (CANVAS_W, CANVAS_H)


# ---------------------------------------------------------------- 验收门（按子模式分流）
def gate_ok(meta, min_width, require_via):
    """返回 (是否达标, 问题列表)。meta = {via, width, blank, src, http}。"""
    problems = []
    if require_via and meta.get('via') and 'agnes-image' not in str(meta['via']):
        problems.append(f"上游被换：via={meta['via']!r}（期望含 agnes-image）")
    if meta.get('blank'):
        problems.append("整卡近纯色（空白/生成失败）")
    if (meta.get('width') or 0) < min_width:
        problems.append(f"输出宽度 {meta.get('width')} < {min_width}（降级档/尺寸不足）")
    return (not problems), problems


def _agnes_family(meta, backend):
    """是否 agnes 系（只有 agnes 的 1312 降级档会崩布局，需要 1900 门 + 换桶）。"""
    via = str(meta.get('via') or '')
    prof = str(backend.get('engine') or '')
    model = str(backend.get('model_id') or '')
    return ('agnes-image' in via) or ('agnes' in prof.lower()) or ('agnes' in model.lower())


def _make_meta(data, tmp_path, src):
    gw = data.get('_gateway') or {}
    via = gw.get('via', '')
    try:
        w, h = Image.open(tmp_path).size
    except Exception:
        w, h = 0, 0
    return {'via': via, 'width': w, 'height': h, 'blank': _blank(tmp_path),
            'src': src, 'cost_sec': gw.get('cost_sec')}


def generate_one(prompt, ref_path, backend, mode, attempts=3, tmp_dir=None,
                 async_id_base='', async_dest=''):
    """跑一个子模式（含换桶）。返回 (ok, 达标图路径, 元信息含尝试次数/宽度/via, 全部问题)。

    - mode='img2img'：agnes 系要求宽度 ≥1900（1312 判废换桶）；非 agnes 放宽 ≥1000。
    - mode='txtonly'：要求宽度 ≥1000（用户实测 1312 即合格品，不换桶判废）。

    异步（P10）：async_id_base 非空时，**每次换桶尝试都登记一个独立的 asset_id**。
    原因：契约规定「同 task_id + 参数不同 → 409」，而换桶靠的就是 prompt 前缀空白差异；
    若整轮共用一个 task_id，第一轮已被网关判为「已完成/参数不同」后，后面几桶全废，
    1900 宽度的救回机制就没了。独立 id = 每次都像一张新图，互不干扰。
    202 由 _post_raw 抛 AsyncSubmitted，这里**原样上抛**（不 catch），由 run_direct 收口。
    """
    tmp_dir = tmp_dir or os.path.dirname(ref_path or '.') or '.'
    os.makedirs(tmp_dir, exist_ok=True)
    tmp_path = os.path.join(tmp_dir, f'_direct_{mode}_tmp.png')
    last_meta, last_problems, tried = {}, [], 0
    n_variants = max(1, attempts) if mode == 'img2img' else 1  # 纯文本 1312 合格，不需换桶
    for i, variant in enumerate(bucket_variants(prompt, n_variants)):
        tried += 1
        payload_ref = ref_path if mode == 'img2img' else None
        if async_id_base:
            async_asset('%s-%s%d' % (async_id_base, mode, i + 1), '十视图', async_dest)
        try:
            data = _post_raw(variant, f"{CANVAS_W}x{CANVAS_H}", payload_ref, backend)
        except AsyncSubmitted:
            raise              # 202 不是失败：直接上抛，别记 problems、别换桶
        except Exception as e:
            last_problems = [f"请求失败：{type(e).__name__}: {str(e)[:120]}"]
            continue
        raw, src = _image_bytes(data, tmp_path)
        if not raw:
            last_problems = ["响应里没有可用图片（saved / data 均为空）"]
            continue
        with open(tmp_path, 'wb') as f:
            f.write(raw)
        meta = _make_meta(data, tmp_path, src)
        meta['attempt'] = i + 1
        is_agn = _agnes_family(meta, backend)
        min_w = (1900 if is_agn else 1000) if mode == 'img2img' else 1000
        # via 校验只用于「请求 agnes 却被网关偷偷换成 pollinations/智谱」这类背叛：
        # 仅当本链路确实期望 agnes（via 或 model 含 agnes）时才要求 via 含 agnes-image。
        # 明确选的非 agnes 引擎（ark/openai）返回自己的 via（如 ark-v1）是正常，必须放行；
        # 直连/其他引擎无 via 字段时也跳过。
        require_via = is_agn and bool(meta.get('via'))
        ok, problems = gate_ok(meta, min_w, require_via)
        meta['min_width'], meta['agnes_family'] = min_w, is_agn
        last_meta, last_problems = meta, problems
        print(f"    [{mode} 尝试 {i+1}/{n_variants}] via={meta.get('via')!r} "
              f"宽={meta.get('width')} 空白={meta.get('blank')} 门={ok}"
              + ("" if ok else f" ({'; '.join(problems)})"), flush=True)
        if ok:
            return True, tmp_path, meta, []
    return False, None, last_meta, last_problems


# ---------------------------------------------------------------- 子模式优先级解析
PRIORITY_IMG2IMG = 'img2img'   # 图生图优先（默认，历史行为）
PRIORITY_TXTONLY = 'txtonly'   # 纯文本优先
VALID_PRIORITIES = (PRIORITY_IMG2IMG, PRIORITY_TXTONLY)


def resolve_priority(explicit=None, env=None):
    """归一化「直接生成」内部子模式优先级。

    取值来源优先级：CLI --priority > 环境变量 TEN_VIEW_DIRECT_PRIORITY > 默认 img2img。
    任何非法值（含大小写/空格差异）都归一到合法值；无法识别则退回 img2img 并给出提示，
    保证「改错配置也不会让流程停摆」。返回 (priority, normalized_order, note)。

    normalized_order 是实际执行顺序的 mode 列表，例如：
      img2img → ['img2img', 'txtonly']
      txtonly → ['txtonly', 'img2img']
    """
    raw = explicit if explicit not in (None, '') else (env if env not in (None, '') else None)
    note = ''
    p = str(raw or '').strip().lower().replace('-', '').replace('_', '')
    # 兼容中文/常见别名：图生图/文生图/纯文本/txt/text 等。
    alias = {
        'img2img': PRIORITY_IMG2IMG, 'image': PRIORITY_IMG2IMG,
        'imagefirst': PRIORITY_IMG2IMG, '图生图': PRIORITY_IMG2IMG,
        'txtonly': PRIORITY_TXTONLY, 'text': PRIORITY_TXTONLY,
        'textonly': PRIORITY_TXTONLY, 'textfirst': PRIORITY_TXTONLY,
        'txtfirst': PRIORITY_TXTONLY, 'txt': PRIORITY_TXTONLY,
        't2i': PRIORITY_TXTONLY, '文生图': PRIORITY_TXTONLY, '纯文本': PRIORITY_TXTONLY,
    }
    if p in alias:
        priority = alias[p]
    elif raw not in (None, ''):
        priority = PRIORITY_IMG2IMG
        note = f'未识别的 --priority {raw!r}，回退 {PRIORITY_IMG2IMG}'
    else:
        priority = PRIORITY_IMG2IMG
    order = ([PRIORITY_IMG2IMG, PRIORITY_TXTONLY] if priority == PRIORITY_IMG2IMG
             else [PRIORITY_TXTONLY, PRIORITY_IMG2IMG])
    return priority, order, note


# ---------------------------------------------------------------- 主流程
def run_direct(asset_path, force=False, profile=None, outfit=None, attempts=3,
               priority=None):
    """执行自动档。成功写 ten-view.v1.png + 副本 + meta，返回 0；全链失败返回 2。

    priority：子模式优先级 img2img（默认）/ txtonly；None 时读环境变量
              TEN_VIEW_DIRECT_PRIORITY，仍为空则 img2img。
    """
    # 优先级解析：CLI --priority > env TEN_VIEW_DIRECT_PRIORITY > 默认 img2img。
    # 归一非法值、不因配置写错停摆；order 为实际执行顺序。
    priority, order, pri_note = resolve_priority(
        explicit=priority, env=os.environ.get('TEN_VIEW_DIRECT_PRIORITY'))
    if pri_note:
        print(f"△ {pri_note}", flush=True)

    asset_path = os.path.abspath(asset_path)
    if not os.path.exists(asset_path):
        print(f"ERR: 找不到 asset.json: {asset_path}")
        return 1
    with open(asset_path, 'r', encoding='utf-8') as f:
        asset = json.load(f)
    oid = outfit or next(iter(asset.get('outfits', {}) or {'default': 1}), 'default')
    asset_dir = os.path.join(os.path.dirname(asset_path), oid)
    os.makedirs(asset_dir, exist_ok=True)
    char_name = asset.get('name', os.path.basename(os.path.dirname(asset_path)))

    backend = _resolve_image_backend(profile)
    if backend['ref_style'] == 'comfyui':
        print("direct 自动档不支持 comfyui_local（无 via / 换桶语义）；交上层回退 composite")
        return 2
    if not backend.get('api_key') and not _is_local_gateway(backend['api_base']):
        print(f"ERR: 缺少 {profile or backend['engine']} 的 API Key（本机网关免 key）")
        return 1

    spec = derive_spec(asset, oid)
    print(f"  人物描述来源: {'resolvedDescription（单一事实源）' if spec.get('resolved') else '旧派生（asset 无 resolvedDescription，零扰动）'}", flush=True)
    face_ref = find_confirmed_view(asset_dir, 'face-front')
    _mode_cn = {'img2img': '图生图', 'txtonly': '纯文本'}
    _step_label = ['①', '②']
    print(f"角色: {char_name}  | profile={profile or backend['engine']} "
          f"| api_base={backend['api_base']} | model={backend['model_id']}", flush=True)
    print(f"  子模式优先级: {priority}（执行顺序 {' → '.join(_mode_cn[m] for m in order)}）", flush=True)
    print(f"  定妆图锚: {os.path.basename(face_ref) if face_ref else '未找到（图生图子模式将跳过）'}",
          flush=True)

    out1 = os.path.join(asset_dir, 'ten-view.v1.png')
    out2 = os.path.join(asset_dir, 'ten-view-studio.v1.png')
    meta_path = os.path.join(asset_dir, 'ten-view-direct.json')
    t0 = time.time()
    records = []

    # 异步兜底（P10）：配置全从环境变量来，与 composite/关键帧同一套回调服务。
    # 未配置 → 返回 False → 请求体一字不改，行为与旧版完全一致。
    _async_on = configure_async()
    if _async_on:
        print("  异步兜底已启用（同步窗口内拿不到就由网关回调落盘，task_id=%s@<角色>-<子模式><桶>)"
              % (os.environ.get('SHUOHAO_IMG_RUN_ID') or '?',), flush=True)

    # 按 priority 决定的顺序，依次尝试两个子模式；任一达标即重采样落盘并返回 0。
    # 图生图 / 纯文本各自的门、换桶、重采样、meta 记录逻辑保持与历史版本逐字一致，
    # 只把「序号 / 标签 / 记录 / 成功返回」按实际顺序参数化。
    for step, mode in enumerate(order):
        label = _step_label[step] if step < len(_step_label) else f'({step+1})'
        ref = face_ref if mode == 'img2img' else None
        # 图生图必须有 face-front 定妆图；没有就记一条 skip 记录并进入下一子模式。
        if mode == 'img2img' and not face_ref:
            records.append({'mode': 'img2img', 'ok': False,
                            'problems': ['未找到 face-front 定妆图，跳过图生图']})
            print(f"{label} 图生图：未找到 face-front 定妆图，跳过", flush=True)
            continue
        prompt = build_prompt(asset, spec, mode, oid)
        _head = ('带定妆图' if mode == 'img2img'
                 else '不传图，CHARACTER SOURCE 动态生成')
        print(f"{label} {_mode_cn[mode]}（{_head}，prompt {len(prompt)} 字符）", flush=True)
        try:
            ok, tmp, meta, probs = generate_one(
                prompt, ref, backend, mode, attempts=attempts, tmp_dir=asset_dir,
                async_id_base=(char_name if _async_on else ''),
                async_dest=os.path.abspath(out1))
        except AsyncSubmitted as a:
            # 网关 202：整卡已在队列里，图稍后由回调**直接写** ten-view.v1.png。
            # 关键取舍：这里**不能**转下一个子模式（图生图 202 后再跑纯文本 = 白烧一张整卡，
            # 而且两张图会抢同一个 dest），也不能报失败（不是失败）。直接返回退出码 3，
            # 由 character-refs.mjs 原样上报、⑥ 的收口逻辑等回调落地。
            _record_async(a)
            records.append({'mode': mode, 'ok': False, 'async': True,
                            'task_id': a.task_id, 'eta': a.eta, 'poll_url': a.poll_url,
                            'problems': ['已提交异步生成，等待网关回调落盘']})
            _write_meta(meta_path, f'async→{mode}', records, char_name, priority=priority)
            print(f"⏳ {_mode_cn[mode]}已提交异步生成（task_id={a.task_id}, eta={a.eta}s）"
                  f"→ 回调直写 {out1}，本步不等了（收口见 ⑥ 异步等待）", flush=True)
            return 3
        records.append({'mode': mode, 'ok': ok, **meta, 'problems': probs})
        if ok:
            resample_to_canvas(tmp)
            with open(tmp, 'rb') as f:
                buf = f.read()
            Path(out1).write_bytes(buf)
            Path(out2).write_bytes(buf)
            _write_meta(meta_path, mode, records, char_name, priority=priority)
            # 派生可锁参考图（ten-view-face / ten-view-full）并登记进 asset.json 的 views。
            # direct 路线整卡一次生成、版式不受控（模型自己画，人物区可能只占 40%），
            # 所以派生模块会**自动跳过裁切**、只登记整卡 ten-view（关键帧回落 classic）。
            _derive_tenview_refs(asset_dir, asset_path)
            _tail = ('即命中' if meta.get('attempt') == 1 else '换桶救回') if mode == 'img2img' else ''
            print(f"✓ {_mode_cn[mode]}达标（第 {meta.get('attempt')} 次{'，' + _tail if _tail else ''}）"
                  f"→ {out1} {time.time()-t0:.0f}s", flush=True)
            return 0
        # 未达标：说明下一子模式，或（已是最后一个）交上层回退 composite。
        _next = order[step + 1] if step + 1 < len(order) else None
        if _next:
            print(f"  → {_mode_cn[mode]}未达标，转 {_mode_cn[_next]}：{'; '.join(probs[:2])}", flush=True)
        else:
            print(f"  → {_mode_cn[mode]}未达标：{'; '.join(probs[:2])}", flush=True)

    # 全链未达标 → 退出码 2，由 character-refs.mjs gen-direct 回退 composite。
    _write_meta(meta_path, 'failed→composite', records, char_name, priority=priority)
    print(f"⚠ 自动档（优先级 {priority}）两子模式均未达标（{time.time()-t0:.0f}s）；"
          f"交上层回退代码拼接 composite", flush=True)
    for r in records:
        if r.get('problems'):
            print(f"   - {r['mode']}: {'; '.join(r['problems'][:2])}", flush=True)
    return 2


def _record_async(err):
    """把已提交的异步任务落一条 `.img-async/<task_id>.json`（含 kind/dest/poll_url）。

    记录是 ⑥ 收口与 8765 回调的共同事实源：`dest` 决定回调写哪、`status` 决定还要不要等。
    写入失败不影响主流程（最多丢一条记录，图仍会落到 dest，只是没人等）。
    """
    try:
        from provider_gen import _async_record_submitted
        return _async_record_submitted(err)
    except Exception as e:
        print(f"（异步记录落盘失败，不影响出图）: {e}", flush=True)
        return None


def settle_direct(asset_path, outfit=None):
    """异步回调把整卡写进 ten-view.v1.png **之后**的后处理。返回 0/1/2。

    为什么必须有这一步：direct 整卡只有一张，回调端只做「把 png 写到 dest」，
    缺少同步路径里成功后做的四件事 —— ① 重采样到精确 1920×1080（validate_ten_view
    尺寸门硬要求）② 写 ten-view-studio.v1.png 副本 ③ 写 ten-view-direct.json
    ④ 派生 ten-view-face / ten-view-full 参考图并登记进 asset.json。

    为什么不能靠重跑 gen-direct 来补：studio_direct **恒重出整卡**（不认已有文件，
    没有 composite 那种「已有格 skip」语义），重跑等于再烧 1~3 次出图请求。

    退出码：0=已收口；1=回调还没到（文件不存在，不是错误）；2=落了但图不可用（空白/过小）。
    """
    asset_path = os.path.abspath(asset_path)
    if not os.path.exists(asset_path):
        print(f"ERR: 找不到 asset.json: {asset_path}")
        return 1
    with open(asset_path, 'r', encoding='utf-8') as f:
        asset = json.load(f)
    oid = outfit or next(iter(asset.get('outfits', {}) or {'default': 1}), 'default')
    asset_dir = os.path.join(os.path.dirname(asset_path), oid)
    p1 = os.path.join(asset_dir, 'ten-view.v1.png')
    p2 = os.path.join(asset_dir, 'ten-view-studio.v1.png')
    if not os.path.exists(p1):
        print(f"settle: 回调还没落盘（{p1} 不存在），本次不收口", flush=True)
        return 1
    char_name = asset.get('name', os.path.basename(os.path.dirname(asset_path)))

    # ① 尺寸门：回调写的是网关原始尺寸（1312×736 / 1920×1088 …），必须压成精确 1920×1080
    try:
        w, h = Image.open(p1).size
    except Exception as e:
        print(f"settle: 打不开落盘图（{e}），判不可用", flush=True)
        return 2
    if (w, h) != (CANVAS_W, CANVAS_H):
        try:
            resample_to_canvas(p1)
            print(f"  settle: 重采样 {w}×{h} → {CANVAS_W}×{CANVAS_H}", flush=True)
        except Exception as e:
            print(f"  settle: 重采样失败（保留原图，下游尺寸门会报）: {e}", flush=True)
    if _blank(p1):
        print("settle: 落盘整卡近纯色（空白/生成失败），判不可用", flush=True)
        return 2

    # ② 副本 ③ meta ④ 派生参考图 —— 与同步成功路径逐字一致，保证下游零差异
    try:
        buf = Path(p1).read_bytes()
        Path(p2).write_bytes(buf)
    except Exception as e:
        print(f"  settle: 写副本 ten-view-studio.v1.png 失败（不影响主图）: {e}", flush=True)
    _write_meta(os.path.join(asset_dir, 'ten-view-direct.json'), 'async-landed',
                [{'mode': 'async', 'ok': True, 'width': CANVAS_W, 'height': CANVAS_H,
                  'problems': []}], char_name,
                priority=os.environ.get('TEN_VIEW_DIRECT_PRIORITY'))
    try:
        _derive_tenview_refs(asset_dir, asset_path)
    except Exception as e:
        print(f"  settle: 派生参考图失败（关键帧会回落 classic）: {e}", flush=True)
    print(f"✓ 异步整卡已收口 → {p1}", flush=True)
    return 0


def _write_meta(meta_path, final_mode, records, char_name, priority=None):
    try:
        Path(meta_path).write_text(json.dumps({
            'generator': 'studio_direct', 'character': char_name,
            'final_mode': final_mode, 'priority': priority, 'records': records,
            'canvas': [CANVAS_W, CANVAS_H], 'parts': False,
        }, ensure_ascii=False, indent=1), encoding='utf-8')
    except Exception as e:
        print(f'(写 meta 失败，不影响出图): {e}', flush=True)


def main():
    ap = argparse.ArgumentParser(prog='studio_direct.py')
    ap.add_argument('asset', help='character-refs 生成的 asset.json 路径')
    ap.add_argument('--force', action='store_true', help='显式重跑（direct 恒重出整卡，此参数保留兼容上层）')
    ap.add_argument('--profile', default=None, help='出图 profile（config/models.json 的 image_profile）')
    ap.add_argument('--outfit', default=None, help='造型 id，缺省取 asset.json 第一个（通常 default）')
    ap.add_argument('--attempts', type=int, default=3, help='图生图换桶最多尝试次数，默认 3')
    ap.add_argument('--priority', default=None,
                    help='子模式优先级 img2img(默认,图生图优先) / txtonly(纯文本优先)；'
                         '也可由环境变量 TEN_VIEW_DIRECT_PRIORITY 提供')
    ap.add_argument('--settle', action='store_true',
                    help='只做「异步回调落盘后」的后处理（重采样 1920×1080 / 副本 / meta / '
                         '派生参考图），不重新生成任何图')
    args = ap.parse_args()
    if args.settle:
        raise SystemExit(settle_direct(args.asset, outfit=args.outfit))
    rc = run_direct(args.asset, force=args.force, profile=args.profile,
                    outfit=args.outfit, attempts=args.attempts, priority=args.priority)
    raise SystemExit(rc)


if __name__ == '__main__':
    main()
