// 画风预设表。画风层只管「怎么画」（介质、线条、光、背景），不管「画谁」——长相、服装在角色层。
// 建角色时整份快照进造型（outfit.look），之后改这里不影响已有角色；要换就 restyle，换完全组标过期。
//
// 每个预设：
//   id       稳定的英文 id，写进资产
//   names    命令行认的名字（中英日都行，不分大小写）
//   label    给人看的名字 { zh, en, ja }
//   medium   'photo'（照片：角色的皮肤层进提示词）| 'drawn'（画出来的：不写毛孔、颗粒这类照片质感）
//   style / clean / neg   拼进提示词的三段英文
//
// 加新预设：照下面的格式加一项，再用真模型把四档跑一遍、看过图再合并——没实测过的预设不要放进来。
// 注：本文件已补全 A~J 共 10 家族 / 45 个风格预设；通用反向词按画质类别（photo/drawn/3d/real3d/pixel/craft）复用，见 NEG。

// 反向词库（按画质类别）
const NEG = {
  photo: 'CGI, 3D render, digital painting, illustration, anime, manga, cartoon, 2d, drawing, sketch, airbrushed skin, smooth plastic skin, waxy skin, doll face, beauty filter, overly symmetrical face, oversharpened, HDR, glossy, over-saturated, flat lighting, porcelain skin, big anime eyes, watercolor, oil painting',
  drawn: 'photograph, photorealistic, realistic skin texture, pores, film grain, 3D render, CGI, semi-realistic, character sheet, multiple views, chibi, super deformed, photo-real',
  d3d: 'photograph, photorealistic, 2d, drawing, sketch, painting, anime, cel shading, flat 2d, watercolor, illustration',
  real3d: 'photograph, 2d, drawing, sketch, painting, anime, cel shading, flat 2d, watercolor, illustration, airbrushed',
  pixel: 'smooth gradients, anti-aliasing, 3d, photograph, realistic, blur, soft edges',
  craft: 'photograph, 3d render, cgi, digital, glossy, realistic shading, smooth, photorealistic',
};

// 便捷构造：cat 决定 neg 类别；medium 决定皮肤层是否进提示词
const mk = (id, names, label, medium, cat, style, clean) => ({
  id, names, label, medium,
  style, clean,
  neg: NEG[cat] ?? NEG.drawn,
});

// 写实（方案四）：用户确认过的基线（2026-09-26）。只写相机、光、介质；皮肤粗糙到什么程度是角色属性，不写在这里。
const REALISTIC = {
  id: 'realistic-photo',
  names: ['realistic-photo', 'realistic', 'photo', '写实', '写实照片', '真人', '実写'],
  label: { zh: '写实照片', en: 'Realistic photo', ja: '写実写真' },
  medium: 'photo',
  style: 'A real photograph, not a render: shot on a full-frame digital camera with an 85mm portrait lens at f/5.6, natural true-to-life ' +
    "colors and white balance. Natural skin texture with the pores and fine lines the person's age calls for, a no-makeup look, " +
    'no retouching, no beauty filter. Real fabric with natural creases. Subtle film grain.',
  clean: 'White seamless paper backdrop lit to pure white. A soft directional key light from the front-left with a weaker fill, so the face ' +
    'and clothes have gentle natural shadows and volume. Exactly one person, empty hands, no props, no text, no watermark.',
  neg: 'CGI, 3D render, digital painting, illustration, anime, airbrushed skin, smooth plastic skin, waxy skin, doll face, ' +
    'beauty filter, overly symmetrical face, oversharpened, HDR, glossy, over-saturated, flat lighting, porcelain skin, big anime eyes',
};

// 动漫：日式电视动画的角色设定稿质感。不写 model sheet / turnaround——写了模型会在一张图里画多个视图。
const ANIME = {
  id: 'anime',
  names: ['anime', 'cartoon', '动漫', '卡通', '動漫', '二次元', 'アニメ'],
  label: { zh: '动漫', en: 'Anime', ja: 'アニメ' },
  medium: 'drawn',
  style: 'A clean 2D Japanese anime illustration, like official character art for a TV anime: crisp confident line art of even weight, ' +
    'cel shading with one soft shadow tone and a few sharp highlights, flat clean colors, anime-style eyes with clear highlights, ' +
    'a small simplified nose and mouth, hair drawn in smooth clumps with glossy highlight bands. Fabric folds drawn as simple lines.',
  clean: 'Plain pure white background, evenly lit, with at most a faint soft shadow under the feet. Exactly one character, empty hands, ' +
    'no props, no text, no watermark.',
  neg: 'photograph, photorealistic, realistic skin texture, pores, film grain, 3D render, CGI, semi-realistic, painterly, watercolor, ' +
    'sketch, rough lines, messy lines, heavy shading, gradient background, character sheet, multiple views, chibi, super deformed',
};

/* ===================== 全风格库（A~J 家族） ===================== */

// A. 写实真人（photo）
const A_REALISTIC = [
  mk('realistic-studio', ['realistic-studio', '写真棚拍', 'studio'], { zh: '写真棚拍', en: 'Studio portrait', ja: 'スタジオ' }, 'photo', 'photo',
    'A real photograph, studio portrait: shot on a full-frame 85mm at f/5.6, natural true-to-life skin with the pores and fine lines the person\'s age calls for, no retouching, real fabric with creases, subtle film grain. Clean high-key studio lighting.',
    'Pure white seamless backdrop, soft directional key with gentle fill. Exactly one person, empty hands, no props, no text, no watermark.'),
  mk('realistic-cinematic', ['realistic-cinematic', '真人电影感', 'cinematic'], { zh: '真人电影感', en: 'Cinematic real', ja: 'シネマ風' }, 'photo', 'photo',
    'A real photograph with a cinematic look: shallow depth of field, filmic color grade and gentle film grain, true-to-life skin, real fabric. Soft directional key with motivated practical light.',
    'Plain neutral backdrop, evenly lit. Exactly one person, empty hands, no props, no text, no watermark.'),
  mk('realistic-documentary', ['realistic-documentary', '纪实写实', 'documentary'], { zh: '纪实写实', en: 'Documentary', ja: 'ドキュメンタリー' }, 'photo', 'photo',
    'A real photograph, documentary style: available natural light, unstaged candid feel, muted true-to-life skin tones, natural fabric. Neutral unobtrusive background.',
    'Plain neutral backdrop. Exactly one person, empty hands, no props, no text, no watermark.'),
  mk('realistic-fashion', ['realistic-fashion', '时尚大片', 'fashion'], { zh: '时尚大片', en: 'Fashion editorial', ja: 'ファッション' }, 'photo', 'photo',
    'A real high-fashion editorial photograph: high-contrast studio lighting, magazine quality, sharp focus, true skin, luxe fabric. Pure white backdrop.',
    'Pure white seamless backdrop. Exactly one person, empty hands, no props, no text, no watermark.'),
  mk('horror-realistic', ['horror-realistic', '恐怖写实', 'horror'], { zh: '恐怖写实', en: 'Horror real', ja: 'ホラー実写' }, 'photo', 'photo',
    'A real photograph, unsettling horror realism: low dim light, sickly true skin texture with pronounced pores and shadows, grimy natural fabric, heavy film grain and noise.',
    'Dark neutral backdrop, minimal fill. Exactly one person, empty hands, no props, no text, no watermark.'),
];

// B. 古风 / 仙侠 / 武侠
const B_GUFENG = [
  mk('xianxia-cinematic', ['xianxia-cinematic', '仙侠古风电影感', 'xianxia'], { zh: '仙侠古风真人电影感', en: 'Xianxia costume drama', ja: '仙侠時代劇' }, 'photo', 'photo',
    'A real photograph with a xianxia costume-drama cinematic look: gufeng makeup and hairpiece, intricate fabric with dark patterns and real weave, jade with soft translucency; filmic grade, gentle grain, motivated soft key.',
    'Plain pale neutral backdrop (rice-white / soft grey), evenly lit. Exactly one person in gufeng costume, no extra props, no text, no watermark.'),
  mk('wuxia', ['wuxia', '武侠', '武俠'], { zh: '武侠写实古风', en: 'Wuxia period', ja: '武俠' }, 'photo', 'photo',
    'A real photograph, wuxia period realism: coarse linen and cotton texture, cold metallic glint of blades, weathered gufeng costume. Plain neutral backdrop.',
    'Plain neutral backdrop. Exactly one person, no extra props, no text, no watermark.'),
  mk('gufeng-animation', ['gufeng-animation', '古风唯美动画', 'gufeng'], { zh: '古风唯美动画', en: 'Gufeng animation', ja: '古風アニメ' }, 'drawn', 'drawn',
    'A clean 2D gufeng illustration, elegant flowing linework, soft luminous shading, pale washes of color, traditional Chinese aesthetic. Plain light backdrop.',
    'Plain light backdrop, evenly lit. Exactly one character, empty hands, no props, no text, no watermark.'),
  mk('hanfu-portrait', ['hanfu-portrait', '汉服写真', 'hanfu'], { zh: '汉服写真', en: 'Hanfu portrait', ja: '漢服写真' }, 'photo', 'photo',
    'A real photograph, refined hanfu portrait: delicate gufeng makeup and ornate hair ornaments, luxurious fabric weave, soft studio light. Pure white backdrop.',
    'Pure white seamless backdrop. Exactly one person in hanfu, empty hands, no props, no text, no watermark.'),
];

// C. 国风 / 水墨
const C_INK = [
  mk('ink3d-guofeng', ['ink3d-guofeng', '国风水墨3d', 'ink3d'], { zh: '国风水墨 3D', en: 'Ink 3D guofeng', ja: '水墨3D' }, 'drawn', 'd3d',
    'A 3D-rendered guofeng ink aesthetic: ink-wash shading with 3D realism, xuan-paper texture, clean confident lines, no plastic look. Plain xuan-paper backdrop.',
    'Plain xuan-paper backdrop, soft light. Exactly one character, no props, no text, no watermark.'),
  mk('shuimo-2d', ['shuimo-2d', '二维水墨', 'shuimo'], { zh: '二维水墨', en: 'Ink wash 2D', ja: '水墨' }, 'drawn', 'drawn',
    'Traditional Chinese ink wash painting: expressive brush strokes, negative space, tonal variation of ink, xuan-paper grain. Plain xuan-paper backdrop.',
    'Plain xuan-paper backdrop. Exactly one figure, no text, no watermark.'),
  mk('ukiyo-e', ['ukiyo-e', '浮世绘'], { zh: '浮世绘', en: 'Ukiyo-e', ja: '浮世絵' }, 'drawn', 'drawn',
    'Japanese ukiyo-e woodblock print: flat color fields, bold outlined shapes, stylized line, paper grain. Muted paper backdrop.',
    'Muted paper backdrop. Exactly one figure, no text, no watermark.'),
  mk('donghua-ink', ['donghua-ink', '国创水墨动画'], { zh: '国创水墨动画', en: 'Ink animation', ja: '水墨アニメ' }, 'drawn', 'drawn',
    'Chinese ink-animation (e.g. Fog Hill style): dynamic ink brushwork, hard confident strokes, motion feel. Xuan-paper backdrop.',
    'Xuan-paper backdrop. Exactly one character, no text, no watermark.'),
];

// D. 二次元 / 动画
const D_ANIME = [
  mk('anime-cel', ['anime-cel', '赛璐珞', 'cel'], { zh: '日式赛璐珞', en: 'Cel anime', ja: 'セル画' }, 'drawn', 'drawn',
    'Clean 2D Japanese anime cel: crisp even linework, cel shading with one shadow tone, flat colors, anime eyes. Plain white backdrop.',
    'Plain pure white background, evenly lit. Exactly one character, empty hands, no props, no text, no watermark.'),
  mk('anime-thickpaint', ['anime-thickpaint', '厚涂', 'thickpaint'], { zh: '厚涂插画', en: 'Thick paint', ja: '厚塗り' }, 'drawn', 'drawn',
    'Anime thick-paint illustration: visible brush texture, rich layered lighting, illustrative feel. Plain backdrop.',
    'Plain light backdrop. Exactly one character, no props, no text, no watermark.'),
  mk('donghua-3d', ['donghua-3d', '国创3d', 'donghua3d'], { zh: '国创 3D 动画', en: 'Donghua 3D', ja: '国産3D' }, 'drawn', 'd3d',
    'Chinese 3D animation render: clean toon-shaded model, smooth stylized surfaces, soft ambient light. Plain colored backdrop.',
    'Plain colored backdrop, soft light. Exactly one character, no props, no text, no watermark.'),
  mk('chibi', ['chibi', 'q版', 'Q版'], { zh: 'Q 版三头身', en: 'Chibi', ja: 'ちび' }, 'drawn', 'drawn',
    'Chibi super-deformed: exaggerated cute proportions, three-head-tall, simple flat colors, big eyes. Plain backdrop.',
    'Plain light backdrop. Exactly one character, no text, no watermark.'),
  mk('webtoon', ['webtoon', '条漫'], { zh: '条漫风', en: 'Webtoon', ja: 'ウェブトーン' }, 'drawn', 'drawn',
    'Korean webtoon style: long-panel composition feel, clean linework with flat color, soft shading. White backdrop.',
    'Plain white backdrop. Exactly one character, no text, no watermark.'),
];

// E. 欧美漫画
const E_COMIC = [
  mk('comic-marvel', ['comic-marvel', '美漫'], { zh: '美漫', en: 'Comic (US)', ja: 'アメコミ' }, 'drawn', 'drawn',
    'American comic book: hard ink outlines, halftone / flat color, high contrast, dynamic. White backdrop.',
    'Plain white backdrop. Exactly one character, no text, no watermark.'),
  mk('comic-manga', ['comic-manga', '少年漫', '少女漫', 'manga'], { zh: '少年 / 少女漫', en: 'Manga', ja: '漫画' }, 'drawn', 'drawn',
    'Manga panel art: ink linework, screentone shading, black-white or light color. White backdrop.',
    'Plain white backdrop. Exactly one character, no text, no watermark.'),
  mk('comic-indie', ['comic-indie', '独立漫画'], { zh: '独立漫画', en: 'Indie comic', ja: 'インディー漫画' }, 'drawn', 'drawn',
    'Indie comic: watercolor wash with ink line, hand-drawn feel. Cream paper backdrop.',
    'Cream paper backdrop. Exactly one character, no text, no watermark.'),
];

// F. 3D / CG
const F_3D = [
  mk('3d-pixar', ['3d-pixar', '皮克斯'], { zh: '皮克斯', en: 'Pixar 3D', ja: 'ピクサー' }, 'drawn', 'd3d',
    'Pixar-style 3D render: rounded characters, subsurface-scattering skin, cartoon shading, soft studio light. Plain colored backdrop.',
    'Plain colored backdrop, soft light. Exactly one character, no text, no watermark.'),
  mk('3d-disney', ['3d-disney', '迪士尼'], { zh: '迪士尼', en: 'Disney 3D', ja: 'ディズニー' }, 'drawn', 'd3d',
    'Disney-style 3D render: refined model, lush lighting, stylized realism. Plain colored backdrop.',
    'Plain colored backdrop, soft light. Exactly one character, no text, no watermark.'),
  mk('3d-realistic', ['3d-realistic', '写实3d', 'pbr'], { zh: '写实 3D', en: 'Realistic 3D', ja: 'リアル3D' }, 'photo', 'real3d',
    'Photorealistic 3D render (Unreal / Unity): PBR materials, true lighting, real skin and fabric. Neutral grey backdrop.',
    'Neutral grey backdrop, studio light. Exactly one character, no text, no watermark.'),
  mk('3d-lowpoly', ['3d-lowpoly', '低多边形'], { zh: '低多边形', en: 'Low poly', ja: 'ローポリ' }, 'drawn', 'd3d',
    'Low-poly 3D render: geometric faceted surfaces, flat colors, stylized. Plain colored backdrop.',
    'Plain colored backdrop. Exactly one character, no text, no watermark.'),
  mk('3d-voxel', ['3d-voxel', '体素'], { zh: '体素', en: 'Voxel', ja: 'ボクセル' }, 'drawn', 'd3d',
    'Voxel art 3D render: blocky cubic forms, limited palette. Plain backdrop.',
    'Plain colored backdrop. Exactly one character, no text, no watermark.'),
  mk('3d-clay', ['3d-clay', '黏土3d'], { zh: '黏土 3D', en: 'Clay 3D', ja: 'クレイ' }, 'drawn', 'craft',
    'Claymation-style 3D: soft clay material, handmade feel, gentle light. Plain backdrop.',
    'Plain colored backdrop, soft light. Exactly one character, no text, no watermark.'),
];

// G. 视觉流派
const G_GENRE = [
  mk('cyberpunk', ['cyberpunk', '赛博朋克'], { zh: '赛博朋克', en: 'Cyberpunk', ja: 'サイバーパンク' }, 'photo', 'photo',
    'Real photograph, cyberpunk: neon rim lighting, wet reflective ground, cold cyan-magenta palette, cinematic grain. Dark neutral backdrop.',
    'Dark neutral backdrop. Exactly one person, no extra props, no text, no watermark.'),
  mk('steampunk', ['steampunk', '蒸汽朋克'], { zh: '蒸汽朋克', en: 'Steampunk', ja: 'スチームパンク' }, 'photo', 'photo',
    'Real photograph, steampunk: brass and copper metal, warm brown tones, gear texture, cinematic. Plain neutral backdrop.',
    'Plain neutral backdrop. Exactly one person, no extra props, no text, no watermark.'),
  mk('art-deco', ['art-deco', '装饰艺术'], { zh: '装饰艺术', en: 'Art deco', ja: 'アールデコ' }, 'drawn', 'drawn',
    'Art deco illustration: geometric lines, gold-and-black palette, elegant stylization. Plain backdrop.',
    'Plain backdrop. Exactly one character, no text, no watermark.'),
  mk('noir', ['noir', '黑色电影'], { zh: '黑色电影', en: 'Film noir', ja: 'フィルムノワール' }, 'photo', 'photo',
    'Real photograph, film noir: high-contrast black-and-white, hard directional shadows, heavy grain. Grey backdrop.',
    'Grey backdrop, hard light. Exactly one person, no extra props, no text, no watermark.'),
  mk('vintage', ['vintage', '复古胶片'], { zh: '复古胶片', en: 'Vintage film', ja: 'ヴィンテージ' }, 'photo', 'photo',
    'Real photograph, vintage film: faded desaturated tones, light leak, grain. Cream backdrop.',
    'Cream backdrop. Exactly one person, no extra props, no text, no watermark.'),
  mk('pop-art', ['pop-art', '波普'], { zh: '波普', en: 'Pop art', ja: 'ポップアート' }, 'drawn', 'drawn',
    'Pop art: flat primary colors, halftone dots, comic feel. Plain backdrop.',
    'Plain backdrop. Exactly one character, no text, no watermark.'),
];

// H. 绘画媒介
const H_PAINT = [
  mk('oil-painting', ['oil-painting', '油画'], { zh: '油画', en: 'Oil painting', ja: '油絵' }, 'drawn', 'drawn',
    'Oil painting: layered visible brushstrokes, rich impasto texture, classical chiaroscuro light. Canvas backdrop.',
    'Canvas backdrop. Exactly one figure, no text, no watermark.'),
  mk('watercolor', ['watercolor', '水彩'], { zh: '水彩', en: 'Watercolor', ja: '水彩' }, 'drawn', 'drawn',
    'Watercolor painting: translucent washes, paper texture, soft edges, negative space. Watercolor-paper backdrop.',
    'Watercolor-paper backdrop. Exactly one figure, no text, no watermark.'),
  mk('sketch', ['sketch', '素描', '线稿'], { zh: '素描 / 线稿', en: 'Sketch', ja: 'スケッチ' }, 'drawn', 'drawn',
    'Pencil / pen sketch: clean linework, hatching, open white space. Paper backdrop.',
    'Paper backdrop. Exactly one figure, no text, no watermark.'),
  mk('ink-wash', ['ink-wash', '写意图'], { zh: '写意图', en: 'Splashed ink', ja: '写意' }, 'drawn', 'drawn',
    'Splashed-ink (xieyi) painting: bold expressive brush, ink diffusion, minimal. Xuan-paper backdrop.',
    'Xuan-paper backdrop. Exactly one figure, no text, no watermark.'),
  mk('pastel', ['pastel', '色粉'], { zh: '色粉', en: 'Pastel', ja: 'パステル' }, 'drawn', 'drawn',
    'Pastel drawing: soft pointillé, powdery texture, paper grain. Pale paper backdrop.',
    'Pale paper backdrop. Exactly one figure, no text, no watermark.'),
];

// I. 像素 / 复古游戏
const I_PIXEL = [
  mk('pixel-art', ['pixel-art', '像素'], { zh: '像素', en: 'Pixel art', ja: 'ピクセルアート' }, 'drawn', 'pixel',
    'Pixel art: limited color palette, crisp pixel edges, no anti-aliasing. Plain backdrop.',
    'Plain backdrop. Exactly one character, no text, no watermark.'),
  mk('pixel-rpg', ['pixel-rpg', 'rpg像素'], { zh: 'RPG 像素', en: 'RPG pixel', ja: 'RPGピクセル' }, 'drawn', 'pixel',
    '16-bit RPG pixel art: blocky sprites, mosaic pixels, retro palette. Plain backdrop.',
    'Plain backdrop. Exactly one character, no text, no watermark.'),
];

// J. 特殊材质
const J_CRAFT = [
  mk('papercut', ['papercut', '剪纸'], { zh: '剪纸', en: 'Paper-cut', ja: '切り絵' }, 'drawn', 'craft',
    'Paper-cut art: layered cut paper, soft cast shadows between layers. Plain backdrop.',
    'Plain backdrop. Exactly one figure, no text, no watermark.'),
  mk('claymation', ['claymation', '定格黏土'], { zh: '定格黏土', en: 'Claymation', ja: 'クレイアニメ' }, 'drawn', 'craft',
    'Stop-motion claymation: tangible clay material, handmade imperfections, soft light. Plain backdrop.',
    'Plain colored backdrop, soft light. Exactly one character, no text, no watermark.'),
  mk('papercraft', ['papercraft', '纸模'], { zh: '纸模', en: 'Papercraft', ja: 'ペーパークラフト' }, 'drawn', 'craft',
    'Papercraft: folded-paper facets, crisp edges. Plain backdrop.',
    'Plain backdrop. Exactly one character, no text, no watermark.'),
  mk('stained-glass', ['stained-glass', '彩绘玻璃'], { zh: '彩绘玻璃', en: 'Stained glass', ja: 'ステンドグラス' }, 'drawn', 'craft',
    'Stained glass: translucent color panels, black lead lines, backlit glow. Dark backdrop.',
    'Dark backdrop, backlit. Exactly one figure, no text, no watermark.'),
  mk('embroidery', ['embroidery', '刺绣'], { zh: '刺绣', en: 'Embroidery', ja: '刺繍' }, 'drawn', 'craft',
    'Embroidery: silk-thread texture, stitched lines, fabric ground. Cloth backdrop.',
    'Cloth backdrop. Exactly one figure, no text, no watermark.'),
];

export const LOOKS = [
  REALISTIC, ANIME,
  ...A_REALISTIC, ...B_GUFENG, ...C_INK, ...D_ANIME, ...E_COMIC,
  ...F_3D, ...G_GENRE, ...H_PAINT, ...I_PIXEL, ...J_CRAFT,
];
// 默认动漫（用户 2026-09-26 定）；写实用 --look 写实
export const DEFAULT_LOOK_ID = 'anime';

const norm = (s) => String(s ?? '').trim().toLowerCase();

/** 按名字找预设（中英日都认）；找不到返回 null。 */
export function findLook(name) {
  const n = norm(name);
  return LOOKS.find((l) => l.id === n || l.names.some((x) => norm(x) === n)) ?? null;
}

/** 写进资产的快照：去掉命令行才用的 names，其余原样。 */
export function lookSnapshot(preset) {
  const { names, ...rest } = preset;
  return structuredClone(rest);
}

export const DEFAULT_LOOK = lookSnapshot(findLook(DEFAULT_LOOK_ID));

/** 画风层的名字：预设按语言取，自定义画风取它自己的 label（字符串或 {zh,en,…}）。 */
export function lookName(look, lang = 'zh') {
  const l = look?.label;
  if (!l) return look?.id ?? '';
  if (typeof l === 'string') return l;
  return l[lang] ?? l.en ?? l.zh ?? Object.values(l)[0] ?? look.id;
}

/** 自定义画风文件的问题清单。 */
export function lookProblems(look) {
  const p = [];
  for (const k of ['style', 'clean', 'neg']) if (!String(look?.[k] ?? '').trim()) p.push(`画风层缺 ${k}`);
  if (look?.medium && !['photo', 'drawn'].includes(look.medium)) p.push('medium 只能是 photo / drawn');
  if (!/white|neutral|backdrop|background|paper|canvas|cloth|grey|gray|cream/i.test(String(look?.clean ?? ''))) p.push('clean 里要写干净中性背景（white/neutral backdrop 等）——检查门查背景白度，视频模型也要干净的参考图');
  return p;
}
