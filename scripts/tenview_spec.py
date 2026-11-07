# -*- coding: utf-8 -*-
"""
十视图生成规格  v2（分块生成 + 代码严格拼贴）

v1 的失败模式：一次性让生图模型排出 16 个格子，超出其版式控制能力，
结果 ① 排版乱 ② 右区六格被画成「上排三个角度 + 下排原样复制」= 实际只有三种表情。

v2 的解法：
  1. 每个格子单独出图（AI 只负责单张内容质量）
  2. 排版由 build_tenview.py 用 PIL 精确拼贴（像素级稳定，永不跑偏）
  3. 六个表情格的定义写死在 EXPR_CELLS 里，角度 + 表情双重差异化，杜绝重复
"""

from collections import OrderedDict

# ---------------------------------------------------------------- 版式常量
CANVAS_W, CANVAS_H = 1920, 1080
TOP_RATIO   = 0.85          # 上部人物区
BOT_RATIO   = 0.15          # 底部微距栏
LEFT_RATIO  = 0.25          # 左区：大头照
MID_RATIO   = 0.45          # 中区：全身三视图
RIGHT_RATIO = 0.30          # 右区：表情格

MID_COLS    = 3             # 中区横排 3 格
RIGHT_GRID  = (3, 2)        # 右区 3行 x 2列  <<< 关键：不再用 2行x3列
                            # 原因：30% 宽度下 2行3列 每格仅 ~192x459(1:2.4) 过于窄长，
                            # 模型塞不下六个差异化头像，于是直接复制上排。
                            # 改 3行2列后每格 ~288x306(接近正方)，空间充足。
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
             "shows the back of the head, hairstyle from behind, and the full back of the robe down to the shoes."),
]

# ---------------------------------------------------------------- 中区背面图（mid3）按角色定制
# 关键修正：背面只显示「真实背面」元素，禁止把正面装饰镜像到背面。
# 规则：
#   - 发髻/发冠/发绳 从背后可见（这是真实的背面元素）
#   - 项链/吊坠类：只显示「后颈那一小段绳/链线」，吊坠本身挂在正面、背面绝对不能出现
#   - 正面专属刺绣、徽章、令牌正面等，一律不出现
MID_BACK = {
    '平安': (
        "BACK view from directly behind: the high ponytail with the silver filigree hair crown and "
        "its hanging tassels visible from behind, the back of the white robe with cyan "
        "cloud-pattern trim and the crossed collar at the nape, a stone blade hanging at the side "
        "of the waist, the robe falling to the black cloth shoes. No front-facing embroidery or "
        "ornaments appear on the back."
    ),
    '如意': (
        "BACK view from directly behind: the half-bun with the jade hairpin visible from behind, "
        "the back of the white silk robe with the standing collar. A thin gold chain segment "
        "crosses the nape at the back of the neck, but the moonstone pendant itself hangs at the "
        "FRONT and must NOT appear in this back view. The robe falls to the white embroidered "
        "shoes. Do not mirror any front decoration onto the back."
    ),
    '玄衡叟': (
        "BACK view from directly behind: the low white ponytail tied with a plain wooden pin, "
        "shoulder-length white hair, the back of the deep teal Taoist robe with the high crossed "
        "collar and the jade button fastening it at the back of the neck. A few matte-black prayer "
        "beads may show at the nape where the necklace cord passes, but the beads rest at the FRONT "
        "collarbone and must not be drawn as a back ornament. The robe falls to round-toed cloth "
        "shoes."
    ),
    '执法长老': (
        "BACK view from directly behind: the high white topknot secured by a plain wooden pin "
        "inlaid with a jade bead, the back of the deep indigo high-collar robe, the black chest "
        "sash crossing the back with its silver law-enforcement insignia embroidered on the back "
        "panel. The square bronze token hangs at the FRONT and must NOT appear on the back; only "
        "the thin black silk cord may show at the nape. The robe falls to black thick-soled "
        "leather boots."
    ),
    '死士首领': (
        "BACK view from directly behind: the high ponytail bound with a black leather cord, the "
        "back of the layered ink-black and charcoal robes with the standing collar buttoned tight, "
        "the back straps of the crossed leather chest armor, and the winged skull emblem "
        "embroidered on the back of the robe. A small dark metal tag on a black cord sits at the "
        "FRONT of the neck and must NOT appear on the back; only the thin cord may show at the "
        "nape. The robes fall to flat black cloth combat boots with crossed ankle wrappings."
    ),
}

# ---------------------------------------------------------------- 右区六格（3行 x 2列，行优先）
# 每一格都同时指定「机位角度」和「可见的面部动作」，六个组合两两不同 —— 这是防重复的核心。
#
# 两个关键经验：
#   a) 景别必须硬锁 —— 只写 "portrait" 时，identity 里的「双手被于身后/垂于身侧」会把模型
#      引向全身像，六格里就会混进三张全身，右区立刻崩掉。故统一加 EXPR_FRAMING。
#   c) 表情的「一级区分维度」必须是口型。六格的嘴依次为：
#        闭 / 抿成细线 / 嘴角下垂 / 单边歪挑 / 张口露齿 / 微张喘息
#      口型是画面上一眼可辨的差异，比任何情绪词都可靠。
#   d) 【最重要】这个模型对长 prompt 的遵从度很差。identity 里只要出现 "hands behind the
#      back" / "floor-length trousers" / "wide sleeves" 这类词，模型就会被拽去画全身。
#      因此表情格一律改用 identity_face —— 一份只描述脸、发、须、领口的精简身份，
#      不出现任何服装下摆与手部。整套表情 prompt 压到 60 词以内，口型命令放在最前面。
#   e) 一级区分维度仍是口型：闭 / 抿成细线 / 嘴角下垂 / 单边歪挑 / 张口露齿 / 微张喘息。

#   d) 【最重要】这个模型对长 prompt 的遵从度很差。identity 里只要出现 "hands behind the
#      back" / "floor-length trousers" / "wide sleeves" 这类词，模型就会被拽去画全身。
#      因此表情格一律改用 identity_face —— 一份只描述脸、发、须、领口的精简身份，
#      不出现任何服装下摆与手部。整套表情 prompt 压到 70 词以内。
#   e) 【实测结论】强迫表现口型必须用 "caught MID-XXX" 动态瞬时句式，并且要写出
#      「可见的内幕特征」（teeth / dark mouth interior / white below the iris）。
#      写成静态的 "mouth is wide open" 时，六种写法里有三种完全无效、嘴依然闭合 ——
#      这是本模型最关键的脾气，改动此处前请务必重新做探针验证（scripts/tmp_probe.py）。
#      一级区分维度仍是口型：闭 / 抿成细线 / 嘴角下垂 / 单边歪挑 / 张口露齿 / 张口喘息。

# ---------------------------------------------------------------- 表情区（锚图驱动）
# 用户最终定案：六格**统一正面机位**的头像，同一个人的脸型/骨相/五官布局/发际线/
# 头上配饰/领口配饰/上半身配饰完全一致，**只改变面部表情肌肉**。
# 顺序：平静、微笑、严肃、愤怒、悲伤、思索。
#
# 实现：先出一张「标准正面中性」锚图(anchor.png)，它就是第 1 格平静；
#       其余五格以锚图为 extra_body.image 参考图，只写表情变化 → 一致性最高。
#
# 注意：Agnes 图生图的参考图必须放在 extra_body.image（数组，Data URI 或 URL）。
#      放在顶层 image 字段无效 —— 这也是此前关键帧没吃到参考图的原因。

# 锚图提示词：标准正面 + 中性，作为六格的基准
EXPR_ANCHOR_FRAMING = (
    "Studio portrait, head-on FRONTAL view with the face aimed straight into the lens, "
    "camera level with the eyes, head and shoulders framing, even soft studio lighting, "
)
EXPR_ANCHOR_DESC = (
    "Relaxed NEUTRAL expression, lips softly closed, brows level and still, an empty "
    "unreadable face. "
)

# 非平静格的统一锁定语：明确要求「除表情肌肉外一切不变」
EXPR_LOCK = (
    "Keep EXACTLY the same person from the reference: identical face shape, identical bone "
    "structure, identical facial feature layout, identical hairline and hairstyle, identical hair "
    "accessory, identical collar and chest accessories, identical clothing. "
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

    # 4 愤怒 —— 关键：用「紧闭牙关」表现怒，避免张嘴露齿被读成大笑；玄衡叟此前张嘴露齿被读成笑
    ("expr4", "caught MID-FURY: jaw tightly clenched with teeth gritted together, mouth CLOSED and "
              "lips pressed into a hard straight line (NOT open, NOT smiling, no grin), brows "
              "crushed down and inward into a deep V furrow between them, eyes glaring hard and "
              "narrowed, nostrils flared, face flushed red with rage - an erupting fury, absolutely "
              "no smile, no laugh, neck cords standing out"),

    # 5 悲伤 —— 情绪化悲伤：目光下垂 + 眼泪 + 嘴角颤抖下撇 + 忧楚挑眉，与思索彻底拉开
    ("expr5", "caught MID-SOBS: both mouth corners pulled down into a trembling open sob with the "
              "lower lip quivering, inner ends of the brows lifted high in a worried arch, eyes "
              "glistening with unshed tears and the lower eyelid wet with a single falling tear, "
              "gaze dropped downward, face soft with grief, no smile"),

    # 6 思索 —— 与悲伤区分且强制正面：眼睛直视镜头（绝不侧转/下垂），单眉微挑不对称 + 唇抿偏一侧，
    #          呈「走神思考」而非悲伤；玄衡叟此前「眼神侧向」被读成转头侧脸，故改为直视镜头
    ("expr6", "caught MID-MUSING: the head and face point straight at the camera with NO head turn "
              "and NO tilt, the eyes look directly at the lens but slightly unfocused and inward, "
              "one eyebrow raised a touch higher than the other in a light asymmetric arch, lips "
              "pressed flat and nudged to one side, a quiet thinking 'hmm' - no tears, no smile, no "
              "sorrow, no looking down, no looking away"),
]

EXPR_STYLE = ("Portrait photography, neutral gray seamless background, soft even studio light, "
              "head and shoulders crop, only one head, no hands, no waist, photorealistic, 8K.")

# ---------------------------------------------------------------- 角色身份卡
# identity 会被拼进每一个格子的 prompt 里，保证 16 格是同一个人
CHARACTERS = OrderedDict()

CHARACTERS['平安'] = {
    'identity': (
        "East Asian male, 30 years old, lean refined face, sword-straight eyebrows and bright "
        "star-like eyes, fair porcelain skin, calm composed temperament. "
        "Jet-black long hair tied in a high ponytail held by a silver filigree hair crown with "
        "hanging tassels. Wearing a white long robe with cyan cloud-pattern trim, wide sleeves, "
        "crossed collar, a stone blade hanging at the waist, wide-legged trousers and black "
        "cloth shoes with cloud embroidery."
    ),
    'left_desc': "Chest-up frontal portrait, face fills the frame, crisp focus on the eyes, "
                 "silver filigree hair crown and its hanging tassels clearly visible.",
    'macro': [
        "Extreme macro of the white robe fabric showing the woven texture and cyan embroidered cloud pattern.",
        "Extreme macro of the silver filigree hair crown and its hanging tassels.",
        "Extreme macro of the stone blade pendant hanging at the waist, its wrapping cord and weathered surface.",
        "Extreme macro of the crossed-collar detail and trim of the robe.",
        "Extreme macro of the black cloth shoe with its cyan cloud embroidery.",
        "Extreme macro of the robe back panel showing the woven ground weave.",
    ],
}

CHARACTERS['如意'] = {
    'identity': (
        "East Asian female, 30 years old, oval face, deep brown almond eyes, long slender eyebrows, "
        "straight nose bridge, soft lips, flawless pale skin, serene temperament. "
        "Long straight black hair half gathered into a bun pinned with a jade hairpin, wispy "
        "fringes framing the forehead. Wearing a white silk long robe with silver-thread "
        "embroidery, standing collar and wide sleeves, a thin gold chain at the neck with a "
        "moonstone pendant, white silk trousers and white embroidered cloth shoes, "
        "hands folded in front."
    ),
    'left_desc': "Chest-up frontal portrait, face fills the frame, crisp focus on the eyes, "
                 "jade hairpin in the half-bun and the moonstone pendant clearly visible.",
    'macro': [
        "Extreme macro of the white silk fabric showing sheen and silver-thread embroidery.",
        "Extreme macro of the jade hairpin pinning the half-bun.",
        "Extreme macro of the moonstone pendant on its thin gold chain.",
        "Extreme macro of the standing collar and silver embroidery detail.",
        "Extreme macro of the white embroidered cloth shoe.",
        "Extreme macro of the robe back panel showing the woven ground weave.",
    ],
}

CHARACTERS['玄衡叟'] = {
    'identity': (
        "East Asian male, 72 years old, weather-beaten face, deep forehead wrinkles, prominent "
        "cheekbones, long narrow nose, thin lips, deep brown eyes both kind and sharp, olive-toned "
        "skin, white goatee on the chin. Shoulder-length white hair loosely gathered in a low "
        "ponytail with a plain wooden pin, stray locks falling along the cheeks. Wearing a deep "
        "teal Taoist robe with wide sleeves and a high crossed collar fastened by a jade button, "
        "grey-brown floor-length trousers, round-toed cloth shoes, a matte-black prayer bead "
        "necklace resting on the collarbone, hands relaxed at the sides."
    ),
    'left_desc': "Chest-up frontal portrait, face fills the frame, crisp focus on the eyes, "
                 "white goatee and matte-black prayer beads clearly visible.",
    'macro': [
        "Extreme macro of the deep teal robe fabric showing the woven texture.",
        "Extreme macro of the plain wooden hairpin in the low white ponytail.",
        "Extreme macro of the jade button fastening the crossed collar.",
        "Extreme macro of the matte-black prayer bead necklace beads.",
        "Extreme macro of the round-toed cloth shoe.",
        "Extreme macro of the robe back panel showing the woven ground weave.",
    ],
}

CHARACTERS['执法长老'] = {
    'identity': (
        "East Asian male, 60 years old, stern imposing presence, eyebrows sweeping into the "
        "temples, sharp piercing eyes, high straight nose bridge, thin lips pressed together, "
        "pale skin with faint lines at the corners of the eyes and temples. "
        "Pure white hair gathered in a high topknot secured by a plain wooden pin inlaid with a "
        "jade bead. Wearing a deep indigo high-collar robe with flowing wide sleeves, a black "
        "sash across the chest embroidered with a silver law-enforcement insignia, wide trousers "
        "tucked into black thick-soled leather boots, a square bronze law-enforcement token on a "
        "black silk cord resting against the collarbone, hands clasped behind the back."
    ),
    'left_desc': "Chest-up frontal portrait, face fills the frame, crisp focus on the eyes, "
                 "white topknot with wooden pin and the square bronze token clearly visible.",
    'macro': [
        "Extreme macro of the deep indigo robe fabric showing the woven texture.",
        "Extreme macro of the plain wooden hairpin with its jade bead.",
        "Extreme macro of the silver law-enforcement insignia embroidered on the black chest sash.",
        "Extreme macro of the square bronze token on its black silk cord.",
        "Extreme macro of the black thick-soled leather boot.",
        "Extreme macro of the robe back panel showing the round woven insignia.",
    ],
}

CHARACTERS['死士首领'] = {
    'identity': (
        "East Asian male, 32 years old, sharply angular face, high cheekbones, deep-set black "
        "almond eyes radiating cold ruthlessness, thin straight eyebrows, prominent straight nose "
        "bridge with a narrow vertical scar running down it, thin lips habitually pressed into a "
        "hard line, pale ashen skin, razor-sharp jawline. Jet-black shoulder-length hair tied in a "
        "high ponytail bound with a black leather cord, loose strands falling over the forehead. "
        "Wearing layered ink-black and charcoal robes with a standing collar buttoned tight to the "
        "throat, long sleeves gathered tight at the cuffs, crossed leather chest armor, wide dark "
        "trousers tucked into flat black cloth combat boots with crossed ankle wrappings, a small "
        "dark metal tag on a black cord at the neck."
    ),
    'left_desc': "Chest-up frontal portrait, face fills the frame, crisp focus on the eyes, "
                 "the narrow vertical scar down the nose bridge and the black leather-bound "
                 "high ponytail clearly visible.",
    'macro': [
        "Extreme macro of the ink-black robe fabric showing the woven texture.",
        "Extreme macro of the black leather hair cord itself, taken off the hair and coiled into "
        "a loop on the surface.",
        "Extreme macro of the small dark metal tag lying flat on its black cord.",
        "Extreme macro of the crossed leather chest armor, photographed flat as a detached "
        "garment piece showing its stitching and worn grain.",
        "Extreme macro of a single EMPTY black cloth combat boot standing alone with no foot or "
        "leg inside it, showing its crossed ankle laces.",
        "Extreme macro of the winged skull emblem embroidered on a flat piece of the black robe "
        "fabric, laid out flat.",
    ],
}

# ---------------------------------------------------------------- 表情格专用精简身份
# 只描述「脸 / 发 / 须 / 领口」，绝不出现服装下摆、袖子、手、鞋。
# 一旦出现这些词，模型就会把镜头拉远画成全身，右区立刻崩掉（实测踩过的坑）。
# 写成英文名词短语（a/an ... with ...），因为要直接嵌进 "extreme close-up of ____" 句式。
_FACE_IDENTITIES = {
    '平安': "a young East Asian man around 30 with a lean refined face, sword-straight dark "
            "eyebrows, bright eyes, fair porcelain skin, jet-black hair in a high ponytail with a "
            "silver filigree crown, wearing a white robe collar",

    '如意': "a young East Asian woman around 30 with an oval face, deep brown almond eyes, long "
            "slender eyebrows, straight nose, soft lips, flawless pale skin, long black hair half "
            "gathered with a jade hairpin, wearing a white silk collar",

    '玄衡叟': "an elderly East Asian man around 72 with a deeply wrinkled weather-beaten face, "
              "prominent cheekbones, long narrow nose, thin lips, deep brown eyes, a white goatee "
              "on the chin, shoulder-length white hair tied low with a plain wooden pin, wearing a "
              "deep teal collar",

    '执法长老': "an elderly East Asian man around 60 with a gaunt pale face, eyebrows sweeping into "
                "the temples, sharp piercing eyes, a high nose bridge, thin lips, pure white hair "
                "in a high topknot held by a plain wooden pin, wearing a deep indigo high collar",

    '死士首领': "a hardened East Asian man around 32 with a sharply angular face, high cheekbones, "
                "deep-set black eyes, thin straight eyebrows, a straight nose with a narrow "
                "vertical scar, pale ashen skin, jet-black shoulder-length hair in a high ponytail "
                "bound with a black leather cord, wearing a tight black standing collar",
}

for _c, _d in CHARACTERS.items():
    _d['identity_face'] = _FACE_IDENTITIES[_c]

# ---------------------------------------------------------------- 左区专用身份（上半身版）
# 与 identity_face 的区别：额外带上「上半身服装」以让大头照能展示袍服/领口/胸前配饰，
# 但坚决不含任何裤、鞋、下摆 —— 这些词是左区被画成全身的直接原因
# （实测：平安与玄衡叟的 identity 含 trousers / shoes，左区就出了全身）。
_UPPER_IDENTITIES = {
    '平安': "a young East Asian man around 30 with a lean refined face, sword-straight dark "
            "eyebrows, bright eyes, fair porcelain skin, jet-black hair in a high ponytail held by "
            "a silver filigree crown with hanging tassels, wearing a white long robe with cyan "
            "cloud-pattern trim, a crossed collar and wide sleeves, a stone blade hanging at the "
            "waist",

    '如意': "a young East Asian woman around 30 with an oval face, deep brown almond eyes, long "
            "slender eyebrows, straight nose, soft lips, flawless pale skin, long black hair half "
            "gathered with a jade hairpin and wispy forehead fringes, wearing a white silk robe "
            "with silver-thread embroidery, a standing collar and wide sleeves, a moonstone "
            "pendant on a thin gold chain, hands folded in front",

    '玄衡叟': "an elderly East Asian man around 72 with a deeply wrinkled weather-beaten face, "
              "prominent cheekbones, long narrow nose, thin lips, deep brown eyes, a white goatee, "
              "shoulder-length white hair tied low with a plain wooden pin, wearing a deep teal "
              "Taoist robe with wide sleeves and a high crossed collar fastened by a jade button, "
              "a matte-black prayer bead necklace on the collarbone",

    '执法长老': "an elderly East Asian man around 60 with a gaunt pale face, eyebrows sweeping into "
                "the temples, sharp piercing eyes, a high nose bridge, thin lips, pure white hair "
                "in a high topknot held by a plain wooden pin with a jade bead, wearing a deep "
                "indigo high-collar robe with wide sleeves, a black sash across the chest "
                "embroidered with a silver law-enforcement insignia, a square bronze token on a "
                "black silk cord at the collarbone",

    '死士首领': "a hardened East Asian man around 32 with a sharply angular face, high cheekbones, "
                "deep-set black eyes, thin straight eyebrows, a straight nose with a narrow "
                "vertical scar, pale ashen skin, jet-black shoulder-length hair in a high ponytail "
                "bound with a black leather cord, wearing layered ink-black robes with a standing "
                "collar buttoned to the throat and crossed leather chest armor, a small dark metal "
                "tag on a black cord at the neck",
}

for _c, _d in CHARACTERS.items():
    _d['identity_upper'] = _UPPER_IDENTITIES[_c]

# ---------------------------------------------------------------- 左区景别锁
# 探针结论：抽象术语 "chest-up portrait" / "half-body shot" 无效，模型照样画全身。
# 有效的是描述「画面上能看到什么 / 绝对看不到什么」这种可见特征。
LEFT_FRAMING = (
    "Portrait photograph framed TIGHT from the chest upward. The head occupies about half the "
    "frame height and the bottom edge of the frame cuts across the upper chest. "
    "VISIBLE: only head, neck, shoulders and upper chest. "
    "NOT VISIBLE: waist, hips, legs, shoes, floor, full robe length. "
)
