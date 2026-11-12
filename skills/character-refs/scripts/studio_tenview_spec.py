# -*- coding: utf-8 -*-
"""
studio_tenview_spec.py —— 《平安如意渡仙途》项目中打磨出的「成功十视图逻辑」的通用化模板。

设计目标（来自项目实战复盘）：
  1. 右区六格 = 6 张**统一正面机位、同一个人、只换表情肌肉**的头像，
     顺序：平静 / 微笑 / 严肃 / 愤怒 / 悲伤 / 思索。绝不做成角度混合格。
  2. 分格生成 + 代码拼贴（不用模型一次画整张卡，否则会缺格/重叠/退化）。
  3. 锚图驱动（anchor）：先出一张标准正面中性锚图 = 第 1 格平静；
     其余五格以锚图为 extra_body.image 参考图，只写表情变化 → 一致性最高。
  4. 背面图只显示真实背面元素，禁止把正面装饰镜像到背面。
  5. 微距道具 = 脱离人体的独立物件（灰底产品摄影），否则会画出带头皮/带脸的半身。

本模块只做「规格定义 + 从 asset.json 派生角色规格」，不含任何出图/拼贴逻辑。
出图与拼贴在 studio_tenview.py。
"""
import re

# ---------------------------------------------------------------- 版式常量（与原成功版一致）
CANVAS_W, CANVAS_H = 1920, 1080
TOP_RATIO   = 0.85          # 上部人物区
BOT_RATIO   = 0.15          # 底部微距栏
LEFT_RATIO  = 0.25          # 左区：大头照
MID_RATIO   = 0.45          # 中区：全身三视图
RIGHT_RATIO = 0.30          # 右区：表情格

MID_COLS    = 3             # 中区横排 3 格
RIGHT_GRID  = (3, 2)        # 右区 3行 x 2列  <<< 关键：不再用 2行x3列（太窄长会触发复制）
BOTTOM_CELLS = 6            # 底部六格物品微距

# 每类格子向 API 请求的画幅（尽量贴近目标格比例，减少裁切）
CELL_RATIO = {
    'left':  '9:16',
    'mid':   '9:16',
    'expr':  '1:1',
    'macro': '16:9',
}

STYLE_SUFFIX = (
    "Photorealistic cinematic still, ancient Chinese xianxia aesthetic, "
    "soft even studio lighting, clean uniform light-gray seamless background, "
    "no text, no watermark, no border, centered subject, 8K detail."
)

# ---------------------------------------------------------------- 中区三视图
MID_CELLS = [
    ("mid1", "Full-body standing figure, FRONT view, arms relaxed at the sides, "
             "neutral expression, entire outfit visible from head to shoes."),
    ("mid2", "Full-body standing figure, TRUE SIDE PROFILE facing the left edge of frame, "
             "arms relaxed at the sides, entire outfit visible from head to shoes."),
    ("mid3", "Full-body standing figure, BACK view from directly behind, "
             "head facing directly away from the camera, only the back of the head visible, "
             "hairstyle and hair ornaments seen from behind, face completely hidden, "
             "and the full back of the robe down to the shoes."),
]

# ---------------------------------------------------------------- 表情区（锚图驱动）
# 用户最终定案：六格统一正面机位的头像，同一个人的脸型/骨相/五官布局/发际线/
# 头上配饰/领口配饰/上半身配饰完全一致，只改变面部表情肌肉。
# 顺序：平静、微笑、严肃、愤怒、悲伤、思索。
#
# 注意：Agnes 图生图的参考图必须放在 extra_body.image（数组，Data URI 或 URL）。
#      放在顶层 image 字段无效 —— 这也是此前关键帧没吃到参考图的根因。

# 锚图提示词：标准正面 + 中性，作为六格的基准
EXPR_ANCHOR_FRAMING = (
    "Studio portrait, head-on FRONTAL view with the face aimed straight into the lens, "
    "camera level with the eyes, head and shoulders framing, even soft studio lighting, "
)
EXPR_ANCHOR_DESC = (
    "Relaxed NEUTRAL expression, lips softly closed, brows level and still, an empty "
    "unreadable face, absolutely no smile even if the character description mentions one. "
)

# 非平静格的统一锁定语：明确要求「除表情肌肉外一切不变」
EXPR_LOCK = (
    "Keep EXACTLY the same person as described: identical face shape, identical bone "
    "structure, identical facial feature layout, identical hairline and hairstyle, identical hair "
    "accessory, identical collar and chest accessories, identical clothing. "
    "This is the SAME individual - same ethnicity, same age, same gender. "
    "Do NOT invent a new person, do NOT westernize the face, do NOT change the ethnicity, age or "
    "gender, do NOT beautify or rejuvenate the face. "
    "The hair MUST stay exactly as described: do NOT switch between tied-up hair and loose "
    "hair, do NOT change hair length, do NOT add or remove a hair crown, ribbon, pin or ornament, "
    "do NOT change the hairline. The collar and chest accessories stay identical. "
    "Do NOT swap in a different actor, do NOT redraw the face shape, do NOT change the nose, "
    "eyes, brows, jaw or skin tone - only the expression muscles may move. "
    "The skin tone stays EXACTLY as described: normal natural skin color - absolutely NO "
    "redness, NO flushed cheeks, NO blotchy red face, NO sunburn, in every expression. "
    "Keep EXACTLY the same camera: head-on frontal view, same head-and-shoulders framing, same "
    "distance, same lighting, same neutral gray background. "
    "The head keeps facing the camera straight on - no head turn, no head tilt, no profile. "
    "Change ONLY the facial expression muscles: "
)

EXPR_CELLS = [
    # 1 平静 —— 直接复用锚图本身，保证绝对一致（不单独生成）
    ("expr1", None),

    # 2 微笑
    ("expr2", "caught MID-SMILE: both mouth corners raised upward, upper teeth faintly visible "
              "under the raised upper lip, lower eyelids lifted slightly so the eyes soften, "
              "cheeks raised, brows relaxed and level"),

    # 3 严肃
    ("expr3", "caught MID-GLARE: lips pressed into a thin hard horizontal line, inner ends of the "
              "brows drawn down and together forming a vertical crease between them, eyelids "
              "narrowed, jaw set, no smile"),

    # 4 愤怒 —— 2026-11-09 实验（gateways/image/outputs/expr_test/run_expr4_fix.py）确证：
    #    带参考图 + 正向短 prompt 下，旧 desc 里的
    #    "absolutely NOT a smile / NOT a grin / NOT laughter / opposite of a smile"
    #    会反向激活「笑」，模型稳定画出龇牙露齿的怪脸（E0/E3 两次复现，加授权句也救不回）。
    #    改纯正向描述（E1）后出标准深V皱眉+瞪眼+抿嘴的愤怒；加「允许改表情」授权句
    #    反而多画一只手（E2），故不加。同理绝不写 flushed red（会画成猴屁股红脸）。
    ("expr4", "caught MID-FURY: brows crushed down and inward into a deep V furrow between them, "
              "eyes glaring hard and narrowed, jaw tightly clenched with the lips pressed into a "
              "hard straight line, nostrils slightly flared, jaw muscles and neck cords tensed, "
              "shoulders held still with controlled breathing"),

    # 5 悲伤 —— 情绪化悲伤：目光下垂 + 眼泪 + 嘴角颤抖下撇 + 忧楚挑眉，与思索彻底拉开
    ("expr5", "caught MID-SOBS: both mouth corners pulled down into a trembling open sob with the "
              "lower lip quivering, inner ends of the brows lifted high in a worried arch, eyes "
              "glistening with unshed tears and the lower eyelid wet with a single falling tear, "
              "gaze dropped downward, face soft with grief, no smile"),

    # 6 思索 —— 与悲伤区分且强制正面：眼睛直视镜头（绝不侧转/下垂），单眉微挑不对称 + 唇抿偏一侧
    ("expr6", "caught MID-MUSING: the head and face point straight at the camera with NO head turn "
              "and NO tilt, the eyes look directly at the lens but slightly unfocused and inward, "
              "one eyebrow raised a touch higher than the other in a light asymmetric arch, lips "
              "pressed flat and nudged to one side, a quiet thinking 'hmm' - no tears, no smile, no "
              "sorrow, no looking down, no looking away"),
]

EXPR_STYLE = ("Portrait photography, neutral gray seamless background, soft even studio light, "
              "head and shoulders crop, only one head, no hands, no waist, photorealistic, 8K. "
              "Negative: different person, changed face, face swap, different hairstyle, "
              "different hair accessory, different age, gender change, two people, duplicate heads.")

# ---------------------------------------------------------------- 表情格：正向单输出 prompt
# 2026-11-09 用户提示 agnes 官方 Agent（produce_visual_media → image-prompt-craft →
# generate_image_with_selected_model）带参考图稳定出单张，其 prompt 被 skill 重写为
# 「正向描述 + single identity source + One single output is required」，不堆否定词。
# 本项目旧 expr prompt 是 2800+ 字符的 EXPR_LOCK（十几处 Do NOT / identical），
# 实测把模型锁得太死：身份锁住了，但表情肌肉几乎不敢动（悲伤只出「平静+一滴泪」）。
# 变量隔离实验（run_var_isolation.py）：同样带参考图，正向短 prompt 的 V3/V4 出
# 清晰皱眉垂眼双泪的悲伤，生产长 prompt 的 V0/V1/V2 表情明显偏弱。
# 另：否定词里的 grid / collage / duplicate heads 概念对扩散模型有反向激活风险，
# 正向 prompt 完全不提这些词。
EXPR_AGENT_PREFIX = (
    "Use the uploaded reference image as the single identity source and keep exactly the same "
    "person, face shape, bone structure, facial feature layout, hairline, hairstyle, hair "
    "accessory, collar, chest accessories and clothing. Keep the same head-on frontal camera, "
    "the same head-and-shoulders framing, the same soft even studio lighting and the same clean "
    "neutral gray seamless background. "
)
EXPR_AGENT_SUFFIX = (
    " One single output is required: one portrait of one person, one head, one expression. "
    "Frame the shot tightly from the shoulders upward: only the head, neck and shoulders are "
    "in view. Photorealistic cinematic portrait, 8K detail."
)

# ---------------------------------------------------------------- 左区景别锁
# 探针结论：抽象术语 "chest-up portrait" 无效，模型照样画全身。
# 有效的是描述「画面上能看到什么 / 绝对看不到什么」这种可见特征。
LEFT_FRAMING = (
    "Portrait photograph framed TIGHT from the chest upward. The head occupies about half the "
    "frame height and the bottom edge of the frame cuts across the upper chest. "
    "VISIBLE: only head, neck, shoulders and upper chest. "
    "NOT VISIBLE: waist, hips, legs, shoes, floor, full robe length. "
)


# ---------------------------------------------------------------- 工具：从 asset.json 取英文描述
def _en(field):
    """asset 字段可能是 {en, text} 或纯字符串。返回英文串。"""
    if field is None:
        return ''
    if isinstance(field, dict):
        return str(field.get('en') or field.get('text') or '').strip()
    return str(field).strip()


# 族裔关键词：identity/face 描述里出现过就注入锚图与表情格提示词，
# 否则表情格只拿 face_en（通常不含族裔）→ 锚图/表情格会被模型自由发挥成西方面孔。
_ETHNICITY_KEYS = (
    'East Asian', 'Southeast Asian', 'South Asian', 'Central Asian',
    'East-Asian', 'Chinese', 'Han Chinese', 'Korean', 'Japanese',
    'Caucasian', 'European', 'Slavic', 'Mediterranean',
    'African', 'Black', 'Middle Eastern', 'Arab', 'Hispanic', 'Latino',
)


def _ethnicity(asset):
    """从 identity/face 的英文描述里提取族裔关键词；找不到返回空串。"""
    parts = []
    layers = asset.get('layers', {}) or {}
    for k in ('identity', 'face'):
        v = layers.get(k)
        if isinstance(v, dict):
            parts.append(str(v.get('en') or ''))
            parts.append(str(v.get('text') or ''))
    low = ' '.join(parts).lower()
    for e in _ETHNICITY_KEYS:
        if e.lower() in low:
            return e
    return ''


def _gender_noun(asset):
    layers = asset.get('layers', {}) or {}
    identity = layers.get('identity', {}) or {}
    gender = str(identity.get('gender') or '').strip().lower()
    age = identity.get('age')
    if gender in ('male', 'female'):
        female = gender == 'female'
    else:
        # gender 缺失时别再默认 man：从身份/脸部描述里推断，否则女性角色会被
        # 整条链路（锚图→六格表情→关键帧）画成男的且无法自愈。
        blob = ' '.join(str(identity.get(k) or '') for k in ('en', 'text'))
        blob += ' ' + str((layers.get('face', {}) or {}).get('en') or '')
        low = blob.lower()
        female = bool(re.search(r'\b(woman|female|girl|lady|she|her)\b', low)
                      or any(k in blob for k in ('女子', '姑娘', '少女', '女性', '她')))
    noun = 'woman' if female else 'man'
    try:
        a = int(age)
    except (TypeError, ValueError):
        a = None
    if a is not None:
        if a >= 60:
            noun = 'old ' + noun
        elif a < 30:
            noun = 'young ' + noun
    return noun


# 表情/锚图用的脸部描述要剥离「微笑」词句：微笑属于表情层（expr2 专职），
# 留在身份描述里会把平静/愤怒/悲伤格全部带成笑（实测：玄衡叟 "faint knowing smile" 污染全格）。
_SMILE_CLAUSE_RE = re.compile(
    r',?\s*(?:and\s+)?(?:lips\s+)?(?:set\s+in|with|挂[着有])?[^,.。;；]*?'
    r'(?:smil(?:e|ing|es)|grin\w*|laugh\w*)[^,.。;；]*', re.I)


def _strip_smile(face_en):
    """从脸部英文描述里删掉含 smile/grin/laugh 的短语。"""
    return re.sub(r'\s{2,}', ' ', _SMILE_CLAUSE_RE.sub('', face_en or '')).strip().strip(',; ')


# ---------------------------------------------------------------- 单一事实源：消费 Node 落盘的 resolvedDescription
def look_layers(asset, oid='default'):
    """从造型的 look 派生共享画风三层，与 Node core.mjs::resolveLookLayer 同规则。
    返回 (texture, backdrop, neg)。resolvedDescription 里有就直接读，缺则现场拆。
    """
    outfit = (asset.get('outfits') or {}).get(oid) or {}
    rd = outfit.get('resolvedDescription') or {}
    if rd.get('look'):
        lk = rd['look']
        return (str(lk.get('texture') or ''), str(lk.get('backdrop') or ''), str(lk.get('neg') or ''))
    look = outfit.get('look') or {}
    texture = str(look.get('style') or '').strip()
    clean = str(look.get('clean') or '').strip()
    import re as _re
    backdrop = _re.split(r'(?<=\.)\s+', clean, maxsplit=1)[0] or clean
    backdrop = _re.sub(r'\bExactly one\s+(?:person|character|figure)\b[^.]*\.?', '', backdrop, flags=_re.I)
    backdrop = _re.sub(r'\s{2,}', ' ', backdrop).strip().rstrip(';,. ')
    return (texture, backdrop, str(look.get('neg') or ''))


def compose_style_suffix(texture, backdrop):
    """把角色 look 的共享画风三层拼成十视图各格通用的画风尾句。
    与 front-full（core.mjs buildPrompt 用 look.style + look.clean）同源：texture = style
    原文、backdrop = clean 首句原文；数量约束（一人/无字/居中）由各格骨架自己带，不重复。
    版式/构图与此无关，故不影响已定稿的六格定义与分栏。
    """
    bits = [b.rstrip('. ') + '.' for b in [texture.strip(), backdrop.strip()] if b]
    # 十视图分格为拼贴服务，补一条统一的中性背景/居中/8K（不含具体色，颜色由 backdrop 定）
    core = ('No text, no watermark, no border, centered subject, 8K detail.')
    return ' '.join(bits + [core]).strip()


def _spec_from_resolved(asset, oid='default'):
    """优先路径：asset.json 里已有 Node 写的 resolvedDescription（全量、唯一事实源），
    直接映射成十视图/direct 需要的规格，不再从 layers 各自派生 —— 从根上保证
    front-full / composite / direct 三条链路的人物描述与画风完全一致。

    字段一个不删：身份/脸/发/身形/皮肤/服装全层/全部 details/backCue/画风三层都在
    resolvedDescription 里；本函数只按各视图取景需要引用相应层，绝不因取景而丢弃字段。
    缺 resolvedDescription 时返回 None，由 derive_spec 回退到等价的旧派生。
    """
    outfit = (asset.get('outfits') or {}).get(oid) or {}
    rd = outfit.get('resolvedDescription')
    if not rd or not isinstance(rd, dict):
        return None
    idn = rd.get('identity') or {}
    face_en = str((rd.get('face') or {}).get('en') or '')
    hair_en = str((rd.get('hair') or {}).get('en') or '')
    build_en = str((rd.get('build') or {}).get('en') or '')
    skin_en = str((rd.get('skin') or {}).get('en') or '')
    garment = rd.get('garment') or {}
    top_en = str((garment.get('top') or {}).get('en') or '')
    wearing = str(garment.get('wearing') or '')
    upper_wearing = str(garment.get('upperWearing') or '')
    details = rd.get('details') or []
    back_en = str((rd.get('backCue') or {}).get('en') or '')
    noun = str(idn.get('noun') or _gender_noun(asset))
    age = idn.get('age')
    age_band = f'{age} years old ' if isinstance(age, int) else ''
    eth = str(idn.get('ethnicity') or '')
    eth_prefix = f'{eth} ' if eth else ''
    face_clean = _strip_smile(face_en)

    # —— 中区全身三视图：身份 + 脸 + 发 + 身形 + 皮肤 + 全身穿戴（单一事实源原文）
    full_parts = [p for p in [str(idn.get('en') or ''), face_en, hair_en, build_en, skin_en] if p]
    identity_full = ' '.join(full_parts).strip()
    if wearing:
        identity_full = (identity_full + '. Wearing ' + wearing + '.').strip()

    # —— 左区大头照：身份 + 脸 + 发 + 上半身穿戴（坚决不含下装/鞋/下摆）
    upper_parts = [p for p in [str(idn.get('en') or ''), face_en, hair_en] if p]
    identity_upper = ' '.join(upper_parts).strip()
    if upper_wearing:
        identity_upper = (identity_upper + '. Wearing ' + upper_wearing + '.').strip()

    # —— 表情格/锚图精简身份：族裔 + 年龄性别 + 脸/发/发饰 + 上半身穿戴，脸剥微笑词
    hair_acc = collar_acc = ''
    for d in details:
        de = str(d.get('en') or '')
        if not de:
            continue
        slot = str(d.get('slot') or d.get('part') or '').strip().lower()
        if slot == 'hair' and not hair_acc:
            hair_acc = de
        elif slot in ('neck', 'collar') and not collar_acc:
            collar_acc = de
    identity_face = (f'a {age_band}{eth_prefix}{noun} with {face_clean}, '
                     f'{hair_en}'
                     + (f', {hair_acc}' if hair_acc else '')
                     + (f', wearing {upper_wearing}' if upper_wearing else '')
                     + '. '
                     + (f'Fixed hair accessory: {hair_acc}. ' if hair_acc else '')
                     + (f'Fixed neck/collar accessory: {collar_acc}. ' if collar_acc else '')
                     + f'This is ONE single individual with ONE fixed hairstyle and ONE fixed '
                     f'accessory: the SAME person, SAME hair, SAME collar and SAME outfit stay '
                     f'unchanged in every portrait; only the facial expression muscles change.')

    # —— 左区可见特征锁
    neck_acc = ''
    for d in details:
        if (d.get('slot') in ('neck', 'hair')) or (d.get('part') in ('neck', 'hair')):
            neck_acc = f", the {d.get('slot', d.get('part'))} accessory clearly visible"
            break
    left_desc = ("Chest-up frontal portrait, face fills the frame, crisp focus on the eyes"
                 + neck_acc + ".")

    # —— 背面：resolvedDescription 的 backCue 已含 Node 的 defaultBackCue（头/衣/脚跟）
    _BACK_LOCK = ("The head faces DIRECTLY AWAY from the camera: only the back of the head is "
                  "visible - the hairstyle seen from behind and any hair ornaments seen from "
                  "behind. The face is completely hidden: NO profile, NO cheek, NO nose, NO eye, "
                  "NO chin visible, NOT turned to the side, NOT looking back over the shoulder. "
                  "A pure 180-degree rear view, head and body both facing away.")
    if back_en:
        mid_back = (f"BACK view from directly behind: {back_en}. {_BACK_LOCK} "
                    "No front-facing embroidery or ornaments appear on the back; only real back "
                    "elements show.")
    else:
        mid_back = (f"BACK view from directly behind: the back of {hair_en} and of {top_en}, "
                    f"the robe falling to {str((garment.get('bottom') or {}).get('en') or '')}. "
                    f"{_BACK_LOCK} No front-facing embroidery or ornaments appear on the back; "
                    f"only real back elements show.")

    # —— 底部微距：从 resolvedDescription 的 details 派生（沿用旧白名单/鞋类剔除/pad 规则）
    macro = _macro_from_details(details, top_en, str((garment.get('bottom') or {}).get('en') or ''))

    texture, backdrop, _neg = look_layers(asset, oid)
    style_suffix = compose_style_suffix(texture, backdrop) if texture else STYLE_SUFFIX
    # 表情格/锚图：把写死的 neutral-gray 背景换成角色自己的 backdrop（画风全统一），
    # 六格之间仍锁同一个背景，故彼此一致性不受影响；texture 决定质感（真人/动漫）。
    if texture:
        bg_desc = backdrop or 'a clean neutral seamless studio backdrop'
        expr_prefix = (
            "Use the uploaded reference image as the single identity source and keep exactly the same "
            "person, face shape, bone structure, facial feature layout, hairline, hairstyle, hair "
            "accessory, collar, chest accessories and clothing. Keep the same head-on frontal camera, "
            "the same head-and-shoulders framing, the same soft even studio lighting and the same "
            f"{bg_desc}. "
        )
        expr_suffix = (
            " One single output is required: one portrait of one person, one head, one expression. "
            f"Frame the shot tightly from the shoulders upward: only the head, neck and shoulders are "
            f"in view. {texture} 8K detail."
        )
    else:
        expr_prefix, expr_suffix = EXPR_AGENT_PREFIX, EXPR_AGENT_SUFFIX
    return {
        'identity': identity_full,
        'identity_upper': identity_upper,
        'identity_face': identity_face,
        'left_desc': left_desc,
        'macro': macro,
        'mid_back': mid_back,
        'skin_en': skin_en,
        'resolved': True,
        'style_suffix': style_suffix,
        'expr_prefix': expr_prefix,
        'expr_suffix': expr_suffix,
    }


def _macro_from_details(details, top_en, bottom_en):
    """把 resolvedDescription 的 details 列表转成脱离人体的独立物件微距（六格，不足织物补）。
    与旧 derive_spec 的微距段同规则：剔除鞋类、加时代锁、pad 循环补齐。
    """
    _FOOT_SLOTS = {'feet', 'foot', 'shoes', 'shoe', 'boots', 'boot', 'socks', 'sock',
                   'footwear', 'legs', 'leg'}
    _FOOT_RE = re.compile(
        r'\b(shoes?|boots?|footwear|soles?|slippers?|sandals?|socks?|'
        r'leather\s+(?:shoes?|boots?)|cloth[\s-]*soled\s+shoes?)\b', re.I)
    _ERA_LOCK = (
        " The object must strictly match the character's established costume era and style - "
        "NO anachronistic modern objects, NO contemporary leather footwear, NO zippers, "
        "NO plastic, NO printed logos, NO metal hardware from another period.")
    macro = []
    for d in details:
        de = str(d.get('en') or '')
        slot = str(d.get('slot') or d.get('part') or '').strip().lower()
        if not de or slot in _FOOT_SLOTS or _FOOT_RE.search(de):
            continue
        macro.append(
            f"Studio product photography of ONE DETACHED costume prop: {de}. "
            f"The object lies alone on a plain gray surface, entirely removed from the body, "
            f"shown as a standalone object. Absolutely NO skin, hair, face, neck, fingers, "
            f"arm or torso - the object alone fills the frame.{_ERA_LOCK}")
    pad = [
        f"Extreme macro of the {top_en or 'robe'} fabric showing the woven texture and color" + _ERA_LOCK,
        "Extreme macro of the robe back panel showing the woven ground weave" + _ERA_LOCK,
        f"Extreme macro of the {bottom_en or 'trouser'} fabric showing the woven texture" + _ERA_LOCK,
    ]
    i = 0
    while len(macro) < BOTTOM_CELLS and pad:
        macro.append(pad[i % len(pad)]); i += 1
    return macro[:BOTTOM_CELLS]


# ---------------------------------------------------------------- 核心：从 asset.json 派生角色规格
def derive_spec(asset, oid='default'):
    """把 character-refs 的 asset.json 转成本生成器需要的角色规格字典。
    返回字段：identity / identity_upper / identity_face / left_desc / macro(list) / mid_back。
    优先消费 Node 落盘的 resolvedDescription（单一事实源）；缺则回退到等价旧派生。
    """
    _resolved = _spec_from_resolved(asset, oid)
    if _resolved is not None:
        return _resolved
    layers = asset.get('layers', {})
    identity = layers.get('identity', {}) or {}
    face = layers.get('face', {}) or {}
    hair = layers.get('hair', {}) or {}
    build = layers.get('build', {}) or {}
    back_cue = layers.get('backCue', {}) or {}

    oid = 'default'
    # 取第一个造型（通常只有 default）
    outfits = asset.get('outfits', {})
    oid = next(iter(outfits), oid)
    outfit = outfits.get(oid, {}) or {}
    top = outfit.get('top', {}) or {}
    bottom = outfit.get('bottom', {}) or {}
    outer = outfit.get('outer')
    skirt = outfit.get('skirt')
    cape = outfit.get('cape')
    details = outfit.get('details', []) or []

    identity_en = _en(identity)
    face_en = _en(face)
    hair_en = _en(hair)
    build_en = _en(build)
    back_cue_en = _en(back_cue)
    top_en = _en(top)
    bottom_en = _en(bottom)
    outer_en = _en(outer) if isinstance(outer, dict) else (outer or '')
    skirt_en = _en(skirt) if isinstance(skirt, dict) else (skirt or '')
    cape_en = _en(cape) if isinstance(cape, dict) else (cape or '')

    noun = _gender_noun(asset)
    age = identity.get('age')

    # —— 完整身份（喂给中区全身三视图）：身份 + 脸 + 发 + 身形 + 服装
    full_parts = [p for p in [identity_en, face_en, hair_en, build_en] if p]
    identity_full = ' '.join(full_parts).strip()
    wearing = top_en
    if outer_en:
        wearing += f'; over it {outer_en}'
    if skirt_en:
        wearing += f'; below {skirt_en}'
    if cape_en:
        wearing += f'; with {cape_en}'
    if bottom_en and bottom_en not in wearing:
        wearing += f'; {bottom_en}'
    if wearing:
        identity_full = (identity_full + '. Wearing ' + wearing + '.').strip()

    # —— 上半身身份（左区大头照）：身份 + 脸 + 发 + 上装，坚决不含裤/鞋/下摆
    upper_parts = [p for p in [identity_en, face_en, hair_en] if p]
    identity_upper = ' '.join(upper_parts).strip()
    upper_wear = top_en
    if outer_en:
        upper_wear += f'; over it {outer_en}'
    if upper_wear:
        identity_upper = (identity_upper + '. Wearing ' + upper_wear + '.').strip()

    # —— 表情格/锚图精简身份（族裔 + 年龄性别 + 脸/发/领口，绝不出现服装下摆/袖/手/鞋；
    #     脸部描述剥离微笑词句，避免污染非微笑表情格）
    # 抽发饰/领口配饰的具体文字，注入表情格身份锁定。
    # 纯文生图(无参考图)下必须用文字锚定发饰/领口的「具体样式」，
    # 否则六格之间发饰形状会漂移，且与左/中区的发饰对不上。
    hair_acc = collar_acc = ''
    for d in details:
        de = _en(d)
        if not de:
            continue
        slot = str(d.get('slot') or d.get('part') or '').strip().lower()
        if slot == 'hair' and not hair_acc:
            hair_acc = de
        elif slot in ('neck', 'collar') and not collar_acc:
            collar_acc = de

    age_band = f'{age} years old ' if isinstance(age, int) else ''
    eth = _ethnicity(asset)
    eth_prefix = f'{eth} ' if eth else ''
    # 表情格服装覆盖对齐 left 区(上半身可见部分: top + outer + cape)，否则表情区会「少穿一件」
    # 导致与左/中区服装对不上；下装在表情格(头肩 crop)看不见，不写。
    identity_face = (f'a {age_band}{eth_prefix}{noun} with {_strip_smile(face_en)}, '
                     f'{hair_en}'
                     + (f', {hair_acc}' if hair_acc else '')
                     + (f', wearing {top_en}' if top_en else ', wearing a plain robe')
                     + (f'; over it {outer_en}' if outer_en else '')
                     + (f'; with {cape_en}' if cape_en else '')
                     + '. '
                     + (f'Fixed hair accessory: {hair_acc}. ' if hair_acc else '')
                     + (f'Fixed neck/collar accessory: {collar_acc}. ' if collar_acc else '')
                     + f'This is ONE single individual with ONE fixed hairstyle and ONE fixed '
                     f'accessory: the SAME person, SAME hair, SAME collar and SAME robe stay '
                     f'unchanged in every portrait; only the facial expression muscles change.')

    # —— 左区额外描述
    neck_acc = ''
    for d in details:
        if (d.get('slot') in ('neck', 'hair')) or (d.get('part') in ('neck', 'hair')):
            neck_acc = f", the {d.get('slot', d.get('part'))} accessory clearly visible"
            break
    left_desc = ("Chest-up frontal portrait, face fills the frame, crisp focus on the eyes"
                 + neck_acc + ".")

    # —— 背面图：优先用资产里的 backCue；否则从发/上装推导。
    # 【硬约束】背面 = 头也朝后：后脑勺 + 背面可见的头饰/发型，绝不许扭头回眸露出侧脸/正脸
    # （实测模型默认爱画过肩回眸，必须显式封死）。
    _BACK_LOCK = ("The head faces DIRECTLY AWAY from the camera: only the back of the head is "
                  "visible - the hairstyle seen from behind and any hair ornaments seen from "
                  "behind. The face is completely hidden: NO profile, NO cheek, NO nose, NO eye, "
                  "NO chin visible, NOT turned to the side, NOT looking back over the shoulder. "
                  "A pure 180-degree rear view, head and body both facing away.")
    if back_cue_en:
        mid_back = (f"BACK view from directly behind: {back_cue_en}. {_BACK_LOCK} "
                    "No front-facing embroidery or ornaments appear on the back; only real back "
                    "elements show.")
    else:
        mid_back = (f"BACK view from directly behind: the back of {hair_en} and of {top_en}, "
                    f"the robe falling to {bottom_en}. {_BACK_LOCK} "
                    "No front-facing embroidery or ornaments appear on the back; only real back "
                    "elements show.")

    # —— 底部微距：从 details 派生「脱离人体的独立物件」；不足 6 格用织物/背面补。
    # 【硬约束】鞋/靴/袜属于下装穿着物，不是可独立展示的道具配饰：实测玄衡叟
    # details 里的 slot:feet「Black cloth soled shoes ... leather construction」被当成
    # 独立道具后，模型直接画出一只现代棕色乐福鞋（macro4.png），古装一致性全毁。
    _FOOT_SLOTS = {'feet', 'foot', 'shoes', 'shoe', 'boots', 'boot', 'socks', 'sock',
                   'footwear', 'legs', 'leg'}
    _FOOT_RE = re.compile(
        r'\b(shoes?|boots?|footwear|soles?|slippers?|sandals?|socks?|'
        r'leather\s+(?:shoes?|boots?)|cloth[\s-]*soled\s+shoes?)\b', re.I)
    _ERA_LOCK = (
        " The object must strictly match the character's established costume era and style - "
        "NO anachronistic modern objects, NO contemporary leather footwear, NO zippers, "
        "NO plastic, NO printed logos, NO metal hardware from another period.")
    macro = []
    for d in details:
        de = _en(d)
        slot = str(d.get('slot') or d.get('part') or '').strip().lower()
        if not de or slot in _FOOT_SLOTS or _FOOT_RE.search(de):
            continue
        macro.append(
            f"Studio product photography of ONE DETACHED costume prop: {de}. "
            f"The object lies alone on a plain gray surface, entirely removed from the body, "
            f"shown as a standalone object. Absolutely NO skin, hair, face, neck, fingers, "
            f"arm or torso - the object alone fills the frame.{_ERA_LOCK}")
    pad = [
        f"Extreme macro of the {top_en or 'robe'} fabric showing the woven texture and color"
        + _ERA_LOCK,
        "Extreme macro of the robe back panel showing the woven ground weave" + _ERA_LOCK,
        f"Extreme macro of the {bottom_en or 'trouser'} fabric showing the woven texture"
        + _ERA_LOCK,
    ]
    # 循环取模补齐：排除鞋类后 details 可能不足 6 个，旧版 pad 只有 3 条会留空格。
    i = 0
    while len(macro) < BOTTOM_CELLS and pad:
        macro.append(pad[i % len(pad)]); i += 1
    macro = macro[:BOTTOM_CELLS]

    return {
        'identity': identity_full,
        'identity_upper': identity_upper,
        'identity_face': identity_face,
        'left_desc': left_desc,
        'macro': macro,
        'mid_back': mid_back,
        'skin_en': str((layers.get('skin') or {}).get('en') or ''),
        'resolved': False,
        'style_suffix': STYLE_SUFFIX,   # 旧 asset 无 resolvedDescription：写死仙侠浅灰，零扰动
        'expr_prefix': EXPR_AGENT_PREFIX,
        'expr_suffix': EXPR_AGENT_SUFFIX,
    }
