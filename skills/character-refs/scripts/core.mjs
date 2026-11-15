// 角色参考图的确定性核心：视图与档位、提示词拼装、输入校验、版本与过期、检查门。
// 不调用任何模型——出图在 models.mjs，命令行在 character-refs.mjs。

import { createHash } from 'node:crypto';
import { decode, pngInfo, isPng, withText } from './png.mjs';
import { BUILTIN, LANG_RE, fmt, uiFor, uiMissing } from './i18n.mjs';
import { DEFAULT_LOOK } from './looks.mjs';

export { DEFAULT_LOOK };

/* ------------------------------------------------------------------ */
/* 视图与档位                                                            */
/* ------------------------------------------------------------------ */
/*
 * 一组图只有一个根：正面全身（锚点），纯文生图。其余每一张都只参考锚点
 * （脸、头发、领口的细节额外参考正脸大头照），彼此不互相参考——
 * 一致性来自「同一张锚点」，不来自「同一个模型」，所以派生图可以换模型。
 *
 * 档位按需往上加，不返工：
 *   1 正面全身（锚点）            默认只出这一档
 *   2 正脸大头照 + 90° 侧面 + 背面   大头照最有用（视频测试里唯一看得出收益的一张）
 *   3 四张细节                    头发 / 领口 / 袖口 / 鞋，都是实测通过的部位
 *   4 45° 大头照                  默认不出
 */
export const VIEWS = {
  'front-full': { tier: 1, ratio: '2:3', kind: 'full', label: '正面全身（锚点）', refs: [] },
  'face-front': { tier: 2, ratio: '4:5', kind: 'face', label: '正脸大头照', refs: ['front-full'] },
  'side-full': { tier: 2, ratio: '2:3', kind: 'full', label: '侧面 90°（面朝右）', refs: ['front-full'] },
  'back-full': { tier: 2, ratio: '2:3', kind: 'full', label: '背面', refs: ['front-full'] },
  'face-45': { tier: 4, ratio: '4:5', kind: 'face', label: '45° 大头照（面朝左）', refs: ['front-full'] },
  // 十视图拼图部件（tier 5，不参与默认档位；compose 子命令按需生成后拼成圣经卡）。
  // 单图各自独立生成——实测「让模型一次画对 10+ 区域的合成图」不可控（六格缺格、底带进人形、中底重叠），
  // 改为代码拼接：每个区域都是一张简单单图，姿态由各视图自己的提示词保证。
  'back-head': { tier: 5, ratio: '4:5', kind: 'face', label: '后脑特写', refs: ['front-full'] },
  'face-down': { tier: 5, ratio: '4:5', kind: 'face', label: '低头 30° 大头照', refs: ['front-full'] },
  'face-up': { tier: 5, ratio: '4:5', kind: 'face', label: '抬头 30° 大头照', refs: ['front-full'] },
  'face-happy': { tier: 5, ratio: '4:5', kind: 'face', label: '开心表情大头照', refs: ['front-full'] },
  'face-angry': { tier: 5, ratio: '4:5', kind: 'face', label: '生气表情大头照', refs: ['front-full'] },
  // 十视图身份圣经卡：单张合成，纯视觉海报式布局，提示词已自包含全部分区与一致性约束，不依赖参考图。不属于常规档位，需显式 gen <asset> ten-view 才出。
  // 实际挂哪些参考图由 tenViewRefs(ten_view_refs) 决定（face / front / both / none），默认 face（只挂大头照锁脸，不挂全身锚点避免布局冲突）。
  'ten-view': { tier: 5, ratio: '16:9', kind: 'bible', label: '十视图身份圣经卡', refs: ['face-front'] },
};
export const ANCHOR = 'front-full';
/**
 * 十视图参考图模式（config 项 ten_view_refs，环境变量 TEN_VIEW_REFS 可覆盖）：
 * - none  默认：不挂任何参考图。纯视觉海报式布局（左特写+右三视图+底6表情+微距）由提示词完全主导，避免参考图的人物条件与分区提示词打架导致漂移/背面退化。
 * - front 只挂 front-full：老行为，衣服最稳，脸部细节（尤其发饰）容易各区不一致。
 * - face  只挂 face-front：脸/发型/发饰锁得最死，但三个全身人的下装、鞋履、背面会失去参照（大头照只拍到胸口），适合「脸一致 > 衣服一致」的场景。
 * - both  front-full + face-front 双参考。全身服装靠锚点、脸和发饰靠大头照，两边都不漂（但纯视觉布局下易与提示词冲突，一般不推荐）。
 */
export const TEN_VIEW_REF_MODES = { face: ['face-front'], front: ['front-full'], both: ['front-full', 'face-front'], none: [] };
export function tenViewRefs(mode) {
  const m = mode ?? 'both';
  const r = TEN_VIEW_REF_MODES[m];
  if (!r) throw new Error(`ten_view_refs 只能是 ${Object.keys(TEN_VIEW_REF_MODES).join(' / ')}（现在是 ${m}）`);
  return [...r];
}
/** 默认出到第二档：锚点 + 正脸大头照 + 90° 侧面 + 背面（视频测试里大头照对保脸最有用，用户定默认就出齐）。 */
export const DEFAULT_TIER = 2;
export const RATIOS = { '2:3': 2 / 3, '4:5': 4 / 5, '1:1': 1, '16:9': 16 / 9, '21:9': 21 / 9, '21:13': 21 / 13, '21:14': 21 / 14 };

/** 细节槽位：默认四个，都是两个测试角色上实测通过的部位。古风题材额外扩展 robe-outer / skirt / cape。 */
export const DETAIL_SLOTS = {
  hair: { label: '头发 / 发饰', part: 'hair' },
  neck: { label: '领口', part: 'neck' },
  sleeve: { label: '袖口', part: 'body' },
  feet: { label: '鞋', part: 'feet' },
  // 古风多层服装（来自《AIGC角色资产卡提取专家》规范一、第 3/6 条）
  'robe-outer': { label: '外层罩衫', part: 'body' },
  skirt: { label: '下裙', part: 'body' },
  cape: { label: '披帛', part: 'body' },
  hairpin: { label: '发簪', part: 'hair' },
};
// 古风多层服装字段（outfit 顶层可选字段，非 details）：
//   outer、skirt、cape —— 仅古风仙侠/古言题材使用；现代题材只用 top/bottom。
//   提示词里会拼接为 "She wears an X; over it a Y; below a Z" 的层次感。
export const EXTRA_OUTFIT_FIELDS = ['outer', 'skirt', 'cape', 'hairpin'];
/**
 * 自定义细节的部位：模型只写「画什么」，取景由脚本按部位加（和默认槽位一样）。
 * 默认四个槽位是实测稳定的；自定义部位没有实测，确认表和报告里标「未实测」。
 */
// 没有 face：脸上的特征（眼镜、疤、痣）正脸大头照里已经看得清；Qwen 实测 3 种写法 × 2 种子，全部画成整张大头照
export const DETAIL_PARTS = ['hair', 'neck', 'hands', 'waist', 'body', 'feet'];
export const MAX_DETAILS = 8;
/** 这些部位的细节额外挂正脸大头照当参考（脸部像素更多）；其余只挂锚点。 */
const FACE_PARTS = new Set(['hair', 'face', 'neck']);
// 自定义 detail 若 part 是 waist / hands（身体中段，不是头部），不要用 face-front 参考——
// 那张图里有脸，模型会把脸「贴」进微距图（实测：detail-stone-blade 胸口挂了一张头）。
// 只保留 front-full（锁服装材质），去掉 face-front（不引入脸部）。
// 【重要修正 2026-10-24】：FACE_PARTS 的 detail（hair / neck）同样不能用 face-front 参考——
// 实测：苏泠 detail-hair / detail-neck 的底部微距格出现了人脸（面型一致但位置错）。
// 统一方案：所有 detail 视图只用 front-full，不用 face-front。
export function detailViews(outfit) {
  const out = {};
  for (const d of outfit?.details ?? []) {
    const part = d.slot === 'custom' ? d.part : DETAIL_SLOTS[d.slot]?.part;
    // body (袖口/躯干) 和 feet (鞋履) 这类 detail 不需要参考图——
    // front-full 包含完整人脸，模型会持续把脸印进画面。仅靠提示词描述材质+look 风格即可。
    const SKIP_REFS = new Set(['body', 'feet']);
    out[`detail-${d.slot === 'custom' ? d.id : d.slot}`] = {
      tier: 3, ratio: '1:1', kind: 'detail', part, detail: d, tested: d.slot !== 'custom',
      label: d.slot === 'custom' ? (human(d) || d.id) : (DETAIL_SLOTS[d.slot]?.label ?? d.slot),
      refs: SKIP_REFS.has(part) ? [] : ['front-full'],
    };
  }
  return out;
}

export const allViews = (outfit) => ({ ...VIEWS, ...detailViews(outfit) });
export const viewsOfTier = (outfit, tier) => Object.entries(allViews(outfit)).filter(([, v]) => v.tier === tier).map(([k]) => k);

/* ------------------------------------------------------------------ */
/* 画风层（按项目存；出锚点时整份快照进 frozen）                            */
/* ------------------------------------------------------------------ */
// 预设表在 looks.mjs；这里只用默认的那一个当缺省值。
const BASE_NEG = 'text, watermark, border, multiple people, extra limbs, deformed hands, props, scenery, colored background, oversaturated colors';
const FACE_NEG = BASE_NEG + ', waist, torso, arms, hands, full body, legs, feet, wide shot, medium shot';

/* ------------------------------------------------------------------ */
/* 小工具                                                                */
/* ------------------------------------------------------------------ */
export const CJK = /[㐀-鿿぀-ヿ가-힯]/;
export const sha256 = (x) => createHash('sha256').update(x).digest('hex');
const sentence = (s) => {
  const t = String(s ?? '').trim();
  return !t ? '' : /[.!?]$/.test(t) ? t : t + '.';
};
const clause = (s) => String(s ?? '').trim().replace(/[.。;；]+$/, '');
/** 去掉句末标点与开头冠词，好接在 the same / her 后面。 */
const bare = (s) => clause(s).replace(/^(a|an|the)\s+/i, '');
/** 句首大写的普通词放进句中要小写（One thick braid → one thick braid）；专有名词（第二个字母也大写的缩写等）不动。 */
const lowerFirst = (s) => { const t = clause(s); return /^[A-Z][a-z]/.test(t) && !/^(I|Chinese|Japanese|Korean)\b/.test(t) ? t[0].toLowerCase() + t.slice(1) : t; };
const en = (field) => clause(field?.en ?? field);
/** 给人看的那段描述：新字段 text，旧输入的 zh 照样认。 */
export const human = (field) => String(field?.text ?? field?.zh ?? '').trim();

export function pronouns(gender) {
  return gender === 'male' ? { s: 'he', o: 'him', p: 'his' } : { s: 'she', o: 'her', p: 'her' };
}
export function nounOf(age, gender) {
  const f = gender !== 'male';
  if (age >= 60) return f ? 'old woman' : 'old man';
  if (age < 30) return f ? 'young woman' : 'young man';
  return f ? 'woman' : 'man';
}

/** 皮肤缺省按年龄给——皮肤粗糙程度是角色属性，不是画风。 */
/** 缺省皮肤按年龄分三档；给人看的文字按语言从文案表取（skinBand）。 */
export const skinBand = (age) => (age < 25 ? 'young' : age < 50 ? 'adult' : 'old');
export function defaultSkin(age) {
  if (age < 25) return { en: 'Young skin with faint pores on the nose and cheeks and a slightly uneven natural tone, no makeup', zh: '年轻皮肤，鼻翼脸颊有细微毛孔，肤色自然略不匀，素颜' };
  if (age < 50) return { en: 'Natural adult skin with visible pores and a slightly uneven tone', zh: '成年人的自然皮肤，可见毛孔，肤色略不匀' };
  return { en: 'Aged, weathered skin with visible pores, age spots and wrinkles that follow the expression lines', zh: '上了年纪的皮肤，风吹日晒，有老年斑，皱纹顺表情肌走' };
}

/** 背面描述缺省：背面才看得到的东西——头发从后面看、衣服背面、脚跟。 */
export function defaultBackCue(c, outfit) {
  const { p } = pronouns(c.identity.gender);
  return {
    en: `the back of ${p} head with ${p} hair as seen from behind (${lowerFirst(en(c.hair))}), the back of ${p} ${bare(en(outfit.top))} and of ${p} ${bare(en(outfit.bottom))}, and ${p} heels`,
    zh: '从后面看到的发型、上衣与下装的背面、脚跟',
  };
}

/** 角色 + 造型合并出实际参与拼提示词的各层（overrides 覆盖角色层，缺省值在这里补上）。 */
export function resolveLayers(asset, outfitId = 'default') {
  const outfit = asset.outfits?.[outfitId];
  if (!outfit) throw new Error(`没有造型 ${outfitId}`);
  const c = { ...asset.layers, ...(outfit.overrides ?? {}) };
  // 古风多层服装（outer/skirt/cape/hairpin）：有则拼进 top 描述，无则不变
  // 来自《AIGC角色资产卡提取专家》规范：古风仙侠服装结构为"内层衣装｜外层罩衫｜下裙｜鞋袜｜披帛"
  const extraFields = { outer: outfit.outer, skirt: outfit.skirt, cape: outfit.cape, hairpin: outfit.hairpin };
  let topStr = en(outfit.top);
  if (extraFields.outer) topStr = `${topStr}; over it ${bare(en(extraFields.outer))}`;
  // 【修复】skirt 字段存在时下身是「下裙」而不是 bottom（旧版误写成 bottom，导致 front-full
  // 与 derive_spec 对「下身穿什么」措辞分叉）。bottom 仍在穿戴句里单独出现（裤/内衬）。
  if (extraFields.skirt) topStr = `${topStr}; below ${bare(en(extraFields.skirt))}`;
  if (extraFields.cape) topStr = `${topStr}; with ${bare(en(extraFields.cape))}`;
  return {
    identity: c.identity, face: c.face, hair: c.hair, build: c.build ?? null,
    skin: c.skin ?? { ...defaultSkin(c.identity.age), source: 'default', auto: 'skin' },
    top: { ...outfit.top, en: topStr, text: outfit.top?.text },
    bottom: outfit.bottom,
    // 古风额外字段原样透传，进提示词但不独立出图
    outer: extraFields.outer, skirt: extraFields.skirt, cape: extraFields.cape, hairpin: extraFields.hairpin,
    details: outfit.details ?? [],
    backCue: outfit.backCue ?? c.backCue ?? { ...defaultBackCue(c, outfit), source: 'default', auto: 'back' },
  };
}

/** 文字层指纹：只算参与出图的英文。改了它，照旧文字出的图就过期。 */
/* ------------------------------------------------------------------ */
/* 全量人物描述 —— 所有出图链路的唯一事实源（Node 写 asset，Python 读）        */
/* ------------------------------------------------------------------ */
// 背景/光/介质属于「所有视图共享」的画风层；look.clean 里的
// "Exactly one person / no props / no text" 是主体数量约束，属于各视图骨架
// （三视图/六表情/微距本来就是多分区，一个人会打架），故不并进共享层。
const _ETHNICITY_KEYS = [
  'East Asian', 'Southeast Asian', 'South Asian', 'Central Asian', 'East-Asian',
  'Chinese', 'Han Chinese', 'Korean', 'Japanese', 'Caucasian', 'European',
  'Slavic', 'Mediterranean', 'African', 'Black', 'Middle Eastern', 'Arab',
  'Hispanic', 'Latino',
];
function _ethnicity(layers) {
  const blob = [layers?.identity, layers?.face].map((f) => `${en(f)} ${human(f)}`).join(' ').toLowerCase();
  for (const e of _ETHNICITY_KEYS) if (blob.includes(e.toLowerCase())) return e;
  return '';
}
/**
 * 把 look 拆成可共享的画风三层，供 front-full 与十视图/direct 完全一致地复用。
 * - texture 质感/介质/光（look.style）
 * - backdrop 背景+光（look.clean 首句，剥掉 exactly-one-person 数量约束）
 * - neg 反向词；medium 决定皮肤层进不进 prompt
 */
export function resolveLookLayer(look) {
  const L = look ?? DEFAULT_LOOK;
  const texture = String(L.style ?? '').trim();
  const clean = String(L.clean ?? '').trim();
  let backdrop = clean.split(/(?<=\.)\s+/)[0] || clean;
  backdrop = backdrop.replace(/\bExactly one\s+(person|character|figure)\b[^.]*\.?/gi, '')
    .replace(/\s{2,}/g, ' ').trim().replace(/[;,\.\s]+$/, '');
  return {
    medium: L.medium ?? 'photo',
    texture, backdrop,
    neg: String(L.neg ?? ''),
    label: L.label ?? null,
    id: L.id ?? '',
  };
}
/**
 * 从 asset.json 派生「全量人物描述」——所有出图视图（front-full/face-front/
 * side-full/back-full 与 Python 十视图 composite/direct）消费的同一份结构化文字。
 * 字段一个不删：身份/脸/发/身形/皮肤/服装全层/全部 details/backCue/画风三层。
 * 落进 asset.outfits[oid].resolvedDescription；Python 优先读它，读不到才等价回退。
 */
export function resolveDescription(asset, oid = 'default') {
  const outfit = asset?.outfits?.[oid];
  if (!outfit) return null;
  const L = resolveLayers(asset, oid);           // 已应用 overrides + 补 skin/backCue + 修 skirt
  const c = L.identity;
  const { s, o, p } = pronouns(c.gender);
  const noun = nounOf(c.age, c.gender);
  const look = outfit.look ?? DEFAULT_LOOK;
  const ll = resolveLookLayer(look);

  // 规范穿戴句：与 buildPrompt 的 look_ 同源（L.top.en 已含 outer/skirt/cape 层次）
  const wearing = [en(L.top), en(L.bottom)].filter(Boolean).join('; ');
  // 上半身可见穿戴（左区/表情格用）：top + outer + cape，不含 skirt/bottom/hairpin
  const upper = [en(outfit.top)];
  if (L.outer) upper.push(`over it ${bare(en(L.outer))}`);
  if (L.cape) upper.push(`with ${bare(en(L.cape))}`);
  const upperWearing = upper.filter(Boolean).join('; ');

  const details = (L.details ?? []).map((d) => ({
    slot: d.slot ?? '',
    part: d.slot === 'custom' ? (d.part ?? 'body') : (DETAIL_SLOTS[d.slot]?.part ?? 'body'),
    en: en(d),
    ...(d.id ? { id: d.id } : {}),
  }));

  const desc = {
    schema: 1,
    role: asset.name ?? '',
    identity: {
      en: en(c), age: c.age ?? null, gender: c.gender ?? '', noun,
      pronouns: { s, o, p }, ethnicity: _ethnicity(asset.layers ?? {}),
    },
    face: { en: en(L.face) },
    hair: { en: en(L.hair) },
    ...(L.build ? { build: { en: en(L.build) } } : {}),
    skin: { en: en(L.skin), auto: L.skin?.auto ?? false },
    garment: {
      top: { en: en(outfit.top) },
      bottom: { en: en(outfit.bottom) },
      ...(L.outer ? { outer: { en: en(L.outer) } } : {}),
      ...(L.skirt ? { skirt: { en: en(L.skirt) } } : {}),
      ...(L.cape ? { cape: { en: en(L.cape) } } : {}),
      ...(L.hairpin ? { hairpin: { en: en(L.hairpin) } } : {}),
      wearing, upperWearing,
    },
    details,
    backCue: { en: en(L.backCue) },
    look: { ...ll, id: look.id ?? '', label: look.label ?? null },
  };
  // 文字指纹：任一参与出图的英文改了，三条链路一起过期
  const flat = [
    desc.identity.en, desc.face.en, desc.hair.en, desc.build?.en ?? '', desc.skin.en,
    wearing, upperWearing, desc.backCue.en, ll.texture, ll.backdrop, ll.neg,
    ...details.map((d) => `${d.slot}|${d.part}|${d.en}`),
  ];
  desc.hash = sha256(JSON.stringify(flat)).slice(0, 16);
  return desc;
}

/**
 * 某一张图的文字指纹：人本身的描述（身份、脸、头发、身形、皮肤、上下装、背面）+ 细节图自己那一条细节。
 * 细节只决定「拍哪些特写」，不算进其他视图——加一个细节只多出一张图，不会让整组过期；
 * 改某条细节的文字，只有那张细节图过期。要改角色本身的样子，改外貌和服装字段。
 */
export function viewLayersHash(L, spec) {
  const base = [L.identity.age, L.identity.gender, en(L.identity), en(L.face), en(L.hair), en(L.build), en(L.skin),
    en(L.top), en(L.bottom), en(L.backCue)];
  // 【增强②】古风多层服装字段也进指纹，改了会触发重出
  if (L.outer) base.push(en(L.outer));
  if (L.skirt) base.push(en(L.skirt));
  if (L.cape) base.push(en(L.cape));
  if (L.hairpin) base.push(en(L.hairpin));
  const d = spec?.detail;
  return sha256(JSON.stringify(d ? [...base, [d.slot, d.id ?? null, d.part ?? null, en(d)]] : base)).slice(0, 16);
}

// medium 只在 drawn 时计入，老资产（写实、没有 medium 字段）的指纹不变
export const lookHash = (look) => sha256(JSON.stringify([look.style, look.clean, look.neg, ...(look.medium === 'drawn' ? ['drawn'] : [])])).slice(0, 16);

/* ------------------------------------------------------------------ */
/* 提示词                                                                */
/* ------------------------------------------------------------------ */
/*
 * 逐字沿用实测通过的写法（Qwen 两个角色 × 多个种子达标，同一套在 GPT 上也一次跑通）：
 *  - 改图模型只有第一句明确要求时才改构图：大头照以 “Zoom in to an extreme close-up head-and-shoulders
 *    portrait, passport-photo framing” 开头，并写可量化的取景（头顶贴上边、下巴在正中、下边切锁骨）；
 *  - 背面用 “Rotate the camera 180 degrees around …” + 只有背面看得到的特征；
 *  - 细节图第一句 “Zoom in to an extreme close-up of only …”，一致性只写一句，**不列整套服装**——
 *    列了整套，模型就把整个人画出来（第一轮细节图 8/8 失败的原因）。
 */
// 模型是否国产：决定 ten-view 提示词用中文还是英文。
// 国产图模型（agnes/qwen/万相/seedream/豆包/即梦/混元…）中文理解 ≥ 英文，且本项目国风题材中文语义保真更好；
// 西方模型（gpt-image/dall-e/SDXL/flux/imagen…）英文优先。
const DOMESTIC_MODEL_RE = /(agnes|qwen|tongyi|qwen3?vl|wanx|万相|seedream|doubao|豆包|jimeng|即梦|hunyuan|混元|stepfun|step-?1|aleph|colossal|kling|taiyi|太乙|cogview|zhipu|智谱|minimax|alibaba|aliyun|tencent|byte|baidu|shengshu|可灵)/i;
const FOREIGN_MODEL_RE = /(gpt|dall|dalle|openai|midjourney|stable-?diffusion|sdxl|flux|imagen|juggernaut|leonardo|ideogram|playground|recraft|adobe|firefly|nova|titan|stability)/i;
export function isDomesticModel(modelId) {
  if (!modelId) return true;            // 默认按国产中文处理（本项目默认 custom:agnes 国产）
  if (DOMESTIC_MODEL_RE.test(modelId)) return true;
  if (FOREIGN_MODEL_RE.test(modelId)) return false;
  return true;                          // 未知模型默认中文
}
// 角色档案编号：由 name+outfitId 稳定哈希，保证同角色同号、可复现。
export function roleCode(name, oid) {
  const s = `${name || ''}|${oid || ''}`;
  let h = 2166136261 >>> 0;
  for (const ch of s) { h ^= ch.charCodeAt(0); h = Math.imul(h, 16777619) >>> 0; }
  return 'NO.' + h.toString(36).toUpperCase().padStart(6, '0').slice(-6);
}

export function buildPrompt(asset, outfitId, viewId, lookArg = null, modelId = null) {
  const outfit = asset.outfits[outfitId];
  const look = lookArg ?? outfit.look ?? DEFAULT_LOOK;   // 不传就用这个造型自己的画风快照
  const L = resolveLayers(asset, outfitId);
  const v = allViews(outfit)[viewId];
  if (!v) throw new Error(`没有视图 ${viewId}（可用：${Object.keys(allViews(outfit)).join(' / ')}）`);
  const { s, o, p } = pronouns(L.identity.gender);
  const who = `this same ${nounOf(L.identity.age, L.identity.gender)}`;
  const S = s[0].toUpperCase() + s.slice(1);
  const details = L.details.map((d) => en(d));
  // 画出来的画风（动漫等）不写皮肤层：毛孔、雀斑这类照片质感会把画面往写实拽
  const drawn = look.medium === 'drawn';
  const look_ = [sentence(en(L.identity)), sentence(en(L.face)), sentence(en(L.hair)), L.build ? sentence(en(L.build)) : '',
    sentence(`${S} wears ${en(L.top)}; ${en(L.bottom)}`), ...details.map(sentence), drawn ? '' : sentence(en(L.skin))].filter(Boolean).join(' ');
  // 一致性清单要短，并按视图取层（实测）：大头照只保留脸、头发、上装——写了下装和鞋，模型就拉远镜头去画；
  // 细节只在锚点里写一次，派生图从锚点里看得到，不再重复（列多了同样把镜头往全身带）。
  const same = (x) => `the same ${bare(en(x))}`;
  const keepList = (items) => `Keep ${o} exactly the same person as in the reference image: ${items.join(', ')}. ${look.style} ${look.clean}`;
  const keepFace = keepList(['same face, eyes and eyebrows', lowerFirst(en(L.hair)), same(L.top)]);
  const keep = keepList(['same face, eyes and eyebrows', lowerFirst(en(L.hair)), same(L.top), same(L.bottom)]);
  const tight = `Framing: the top of ${p} head is just below the top edge of the image, ${p} chin sits at the vertical middle of the image, ` +
    `and the bottom edge of the image cuts across ${p} collarbones.`;
  const reframe = `Framing reminder: the bottom edge of the image cuts across ${p} collarbones, so ${p} arms, sleeves and cuffs are out of frame.`;
  const neg = BASE_NEG + ', ' + look.neg;
  const faceNeg = FACE_NEG + ', ' + look.neg;

  let text, negative;
  switch (viewId) {
    case 'front-full':
      // 正面要写成几何：只写 facing the camera，动漫画风会按「官方角色图」的习惯画成微侧身，
      // 派生图照着锚点改，大头照也跟着侧过去（实测）。
      text = `Full-body front view: ${s} stands straight and faces the camera squarely, shoulders, hips and feet square to the camera, ` +
        `${p} face pointing straight at the camera with ${p} nose on the vertical centre line of ${p} face and both ears equally visible, ` +
        `arms relaxed at ${p} sides, the whole figure from head to feet visible and centered, with margin above the head and below the feet. ` +
        `${look_} ${look.style} ${look.clean}`;
      negative = neg + ', cropped feet, cropped head, three-quarter view, turned body, head turned to the side, contrapposto, dynamic pose';
      break;
    case 'face-front':
      // 取景在前、几何在后、结尾再重申一次取景：正面的几何描述写长了会冲淡开头的「拉近」，镜头又退回半身（实测）
      text = `Zoom in to an extreme close-up head-and-shoulders portrait, passport-photo framing, of ${who} facing the camera squarely. ` +
        `${tight} ${S} faces straight at the camera: ${p} nose is on the vertical centre line of the image and both ears are equally visible. ` +
        `${keepFace} ${reframe}`;
      negative = faceNeg + ', three-quarter view, head turned to the side, profile, tilted head';
      break;
    case 'face-45':
      text = `Zoom in to an extreme close-up head-and-shoulders portrait, passport-photo framing, of ${who}, and turn ${p} head and ` +
        `shoulders about 45 degrees toward the left side of the image: a three-quarter view with ${p} nose pointing toward the left edge ` +
        `of the image, ${p} left ear visible and ${p} right ear hidden. ${tight} ${keepFace}`;
      negative = faceNeg + ', frontal face, looking at camera, symmetrical face';
      break;
    case 'back-head':
      // 后脑特写：与 face-front 同构图，只转 180°，发饰必须在画（拼图右区 cell2 用）。
      text = `Rotate the camera 180 degrees around ${o}: an extreme close-up head-and-shoulders portrait, passport-photo framing, of the ` +
        `BACK of ${p} head and shoulders. ${S} back of the head fills the frame, ${p} face is completely hidden and not visible at all. ` +
        `${en(L.hair)} and the hair accessory are fully in frame from behind, individual hair strands and the accessory sharp. ` +
        `${keepFace} The bottom edge of the image cuts across ${p} collarbones.`;
      negative = faceNeg + ', face, eyes, nose, mouth, front view, looking at camera, profile';
      break;
    case 'face-down':
      text = `Zoom in to an extreme close-up head-and-shoulders portrait, passport-photo framing, of ${who} facing the camera, with ${p} ` +
        `head tilted down about 30 degrees: ${p} gaze points toward the floor, ${p} eyes look down and NOT at the camera, eyelids partly ` +
        `lowered, ${p} face still fully visible and frontal. ${tight} ${keepFace} ${reframe}`;
      negative = faceNeg + ', looking at camera, eyes to camera, closed eyes, sleeping, head tilted up';
      break;
    case 'face-up':
      text = `Zoom in to an extreme close-up head-and-shoulders portrait, passport-photo framing, of ${who} facing the camera, with ${p} ` +
        `head tilted up about 30 degrees: ${p} gaze points toward the ceiling, ${p} chin lifted, ${p} face still fully visible and frontal, ` +
        `hair and hair accessory still fully in frame. ${tight} ${keepFace} ${reframe}`;
      negative = faceNeg + ', looking at camera, eyes to camera, head tilted down, cropped chin, missing hair accessory';
      break;
    case 'face-happy':
      // 表情格：只动五官，不动骨相。写死「不露齿/微露齿」——大笑会改脸型（实测）。
      text = `Zoom in to an extreme close-up head-and-shoulders portrait, passport-photo framing, of ${who} facing the camera squarely with ` +
        `a HAPPY expression: a subtle warm smile, mouth closed or with a slight hint of teeth, eyes gently bright, eyebrows relaxed. ` +
        `The expression moves only the mouth, eyes and eyebrows slightly; ${p} face shape, bone structure, hairline, hairstyle and hair ` +
        `accessory are completely unchanged. ${tight} ${keepFace} ${reframe}`;
      negative = faceNeg + ', neutral expression, sad, angry, laughing with an open mouth, teeth showing, face shape changed';
      break;
    case 'face-angry':
      text = `Zoom in to an extreme close-up head-and-shoulders portrait, passport-photo framing, of ${who} facing the camera squarely with ` +
        `an ANGRY expression: a slight frown, eyebrows lowered and drawn together, eyes narrowed and sharp, mouth closed and tense. ` +
        `The expression moves only the mouth, eyes and eyebrows slightly; ${p} face shape, bone structure, hairline, hairstyle and hair ` +
        `accessory are completely unchanged. ${tight} ${keepFace} ${reframe}`;
      negative = faceNeg + ', neutral expression, happy, smiling, shouting, open mouth, face shape changed, exaggerated expression';
      break;
    case 'side-full':
      text = `Full-body side profile of ${who}: ${p} whole body and ${p} head both face the right edge of the image, looking straight ` +
        `ahead to the right, not at the camera. Only the right side of ${p} face is visible. Head to feet in frame. ${keep}`;
      negative = neg + ', looking at camera, front view, three-quarter view, both eyes visible, cropped feet';
      break;
    case 'back-full':
      text = `Rotate the camera 180 degrees around ${o}: a full-body back view. ${S} stands with ${p} back to the camera and ${p} face is ` +
        `completely hidden. We see ${en(L.backCue)}. Head to feet in frame. ${keep}`;
      negative = neg + ', face, eyes, nose, front view, buttons, pockets, looking at camera';
      break;
    case 'ten-view': {
      // 【纯视觉角色设定卡·v13】2026-10-26 用户优化版
      // 优化点：删除重复画风描述、去markdown标记、统一背景词、增加配饰位置锚定
      const lang = isDomesticModel(modelId) ? 'zh' : 'en';
      const who = nounOf(L.identity.age, L.identity.gender);
      const ZH = `参考图仅提供面部和发型参考，不得改变下方文字规定的16:9分栏布局。严格按以下分区生成：左侧特写、右侧三视图、下方6表情、底部微距栏。横版角色设定合成图，16:9，纯视觉，画面全程无任何文字、标签、字母。优雅杂志式分栏排版，8K，电影写实摄影质感，仙侠古装剧真人实拍质感，古风妆造，真实皮肤肌理，细腻发丝，高精度布料纹理，带暗纹的精密织物，真实编织纹理，玉石温润通透，柔和侧光，柔和轮廓光，面部曝光准确，饰品不发生过曝，轻微胶片颗粒，柔和主光源，浅米白统一中性背景，无杂物，仅一名古风人物（${who}，东亚面孔），无多余道具。版面布局分区：左侧：头部至胸口半身正面特写，发饰完整入框，神态放松、眼神锐利，服装、领口、配饰固定；右侧横向并排三张全身站姿三视图，放在同一水平基准线上，脚部带柔和地面阴影，三者等高、同一站姿、统一机位焦段、统一光照，左图正面朝镜头，中图严格90°纯侧面，面朝画面左方，只露出单侧脸单眼，禁止3/4斜侧视角，右图背面朝向镜头、脸部完全隐藏；三视图发型、发饰、腰饰、服装、配饰、鞋靴完全一致，侧面、背面视图不省略发饰、标志性腰饰，不简化服装，所有配饰佩戴位置全程不变；三视图下方一行：6张统一取景正面表情头像，表情依次：平静、微笑、严肃、愤怒、悲伤、思索；6张头像骨相、脸型、发际线、发型、发饰、领口配饰和特写、三视图完全一致，只改变面部表情；最底部独立横向微距栏，和人物区域分割开，放置配饰微距特写、主色织物微距、点缀色织物微距、布料皮革材质微距特写，微距区域禁止出现人体任何部位，所有物件材质色彩和人物身上配饰服装严格匹配。所有区块为同一个人物，面部骨骼、五官布局、发际线完全固定不变。侧面视图是严格90°侧轮廓，轮廓线条必须和正面五官匹配，禁止重塑脸型。表情只允许肌肉微动，骨骼、脸型、五官间距完全锁定，不能改动。三视图站姿、光影完全统一；不新增原著不存在纹样道具；肢体结构正常，无畸形，五官完整，构图完整无裁切。`;
      const EN = `Reference image provides face/hairstyle reference only. Do NOT change the 16:9 column layout specified below. Generate strictly in these zones: LEFT close-up, RIGHT three-view, BELOW 6 expressions, BOTTOM macro bar. Horizontal character design composite, 16:9, pure visual, absolutely no text, labels, or letters anywhere in the image. Elegant magazine-style column layout, 8K, cinematic photorealistic quality, xianxia costume-drama live-action texture, gufeng styling, realistic skin micro-texture, fine individual hair strands, high-precision fabric weave, precision fabric with subtle dark patterns, real woven texture, warm translucent jade, soft side light, soft rim light, accurate facial exposure, accessories not overexposed, slight film grain, soft key light, uniform light beige neutral background, no clutter, only one ancient-costume figure, no extra props. Layout zones: LEFT head-to-chest half-body front close-up, hair accessory fully in frame, relaxed expression, sharp eyes, fixed costume/collar/accessories. RIGHT three full-body standing three-view figures side by side on one shared horizontal baseline, soft ground shadow under the feet, equal height, identical stance, unified camera focal length and lighting; LEFT figure full front facing camera; MIDDLE figure strict 90 degree pure profile facing left, only one side of the face and a single eye visible, absolutely no 3/4 view; RIGHT figure back facing the camera with the face completely hidden. The three views keep identical hairstyle, hair accessory, waist accessory, costume, accessories and boots; the side and back views must NOT omit the hair accessory or the signature waist accessory and must NOT simplify the costume; all accessory wearing positions remain unchanged throughout. BELOW the three views, one row of 6 uniformly framed front-expression headshots, emotions in order: calm, smile, serious, angry, sad, thoughtful; the 6 headshots share identical bone structure, face shape, hairline, hairstyle, hair accessory and collar accessory with the close-up and the three views, only the facial expression changes. BOTTOM independent horizontal macro bar, separated from the character area by a clear divider line: accessory macro close-ups, primary-color fabric macro, accent-color fabric macro, fabric and leather material macro close-ups; the macro area strictly forbids any human body part, and all object materials and colors must strictly match the character's accessories and costume. All zones depict one single person: facial bone structure, five features layout, and hairline are completely fixed and identical across all zones. The side view must be a strict 90-degree profile; contour lines must match the front view's facial features exactly, no reshaping allowed. Expressions are limited to subtle muscle movements only; bone structure, face shape, and feature spacing remain locked and unchanged. Three-view stances and lighting are fully unified; do not add any patterns or props not present in the original; normal limb structure, no deformity, complete facial features, complete composition with no cropping.`;
      text = (lang === 'zh') ? ZH : EN;
      const ZHN = `CGI,3D渲染,数字绘画,插画,动漫,漫画,卡通,2D,线稿,素描,磨皮假肤,塑料蜡质皮肤,娃娃脸,重度美颜,面部不对称崩坏,过度锐化,HDR,高反光,饱和度溢出,平光,瓷感假皮肤,二次元大眼,水彩,油画,文字,字母,水印,logo,UI标签,多人物,陌生人,畸形手部,多余手指,脸部崩坏,失焦眼睛,缺耳朵,不同区域角色长相不一致,发型简化,丢失发饰,丢失腰饰,服装穿模,配饰缺失,侧面人物看向镜头,重复正面视图,中间图变成3/4侧视角,表情头像不足6张,表情重复,微距栏出现人体,物体跨分区重叠,正面视图眼睛残缺或不可见,性别错误,把男性画成女性,把女性画成男性`;
      const ENN = `CGI, 3D render, digital painting, illustration, anime, manga, cartoon, 2D, line art, sketch, over-smoothed fake skin, plastic waxy skin, doll face, heavy beauty filter, facial asymmetry breakdown, over-sharpening, HDR, high reflection, saturation overflow, flat light, porcelain fake skin, anime huge eyes, watercolor, oil painting, text, letters, watermark, logo, UI labels, multiple people, strangers, deformed hands, extra fingers, broken face, defocused eyes, missing ears, inconsistent face across zones, simplified hairstyle, missing hair accessory, missing waist accessory, costume clipping, missing accessory, side-view person looking at camera, repeated front view, middle image becoming 3/4 view, fewer than 6 expression headshots, repeated expression, human body in macro bar, objects overlapping across zones, front view with missing or broken eyes, wrong gender, male depicted as female, female depicted as male`;
      negative = (lang === 'zh') ? ZHN : ENN;
      break;
    }







    default: {
      const d = v.detail;
      const age = L.identity.age;
      const skin = `Any visible skin is the skin of a ${age}-year-old.`;
      const byKey = {
        hair: `Zoom in to an extreme close-up ${drawn ? 'view' : 'macro photo'} of only ${en(d)}. It fills the entire frame and ${p} face is not visible; individual hair strands and fine texture are sharp.`,
        neck: `Zoom in to an extreme close-up of only ${p} neckline: ${en(d)} fill the entire frame. The frame is cropped below ${p} chin, so ${p} face is not visible. ${skin}`,
        sleeve: `Zoom in to an extreme close-up of only one sleeve cuff at the wrist: ${en(d)}. The cuff fills the entire frame; no face and no full body. ${skin}`,
        feet: `Zoom in to an extreme close-up of only ${p} feet and ankles: ${en(d)}, on a plain white floor. Only the feet and ankles are visible; no face and no upper body. ${skin}`,
        // 以下是自定义部位的取景（未实测的写法同样守「第一句只写这个部位、写清画面边界」）
        hands: `Zoom in to an extreme close-up of only ${p} hand: ${en(d)}. The hand fills the entire frame; no face and no full body. ${skin}`,
        waist: `Zoom in to an extreme close-up of only ${p} waist: ${en(d)}. It fills the entire frame; no face, no head and no legs.`,
        body: `Zoom in to an extreme close-up of only ${en(d)}. It fills the entire frame; no face and no full body. ${skin}`,
      };
      // 默认槽位按槽位取景；自定义按部位；老输入里自己写了整句（以 Zoom in 开头）的原样使用
      const legacy = d.slot === 'custom' && /^Zoom in to /.test(String(d.en ?? ''));
      const frame = legacy ? sentence(en(d)) : byKey[d.slot === 'custom' ? d.part : d.slot];
      const two = v.refs.length > 1;
      // 取景句在结尾再重申一次：身份/材质从句写长了会把镜头从「微距」拉回「参考图同款构图」——
      // face-front 实测过（几何描述写长 → 退回半身），detail 的 waist 微距也出了同样的毛病（出了全身像）。
      // detail 只要材质一致，不要「same person」——强身份绑定会让模型把参考图的脸缩小贴进画面（实测：waist 微距胸口挂了一张脸）。
      text = `${frame} ${look.style} Same costume material, weave, color and accessory design as in the reference image${two ? 's' : ''}. ` +
        'Plain white background wherever any background shows. No text, no watermark. ' +
        `Framing reminder: ${frame.charAt(0).toLowerCase()}${frame.slice(1)}`;
      negative = neg + (v.part === 'face' ? ', full body, wide shot, whole face' : ', face, head, portrait, full body, standing figure, wide shot, medium shot, face printed on the chest, face on the fabric, face patch on clothing, extra face, face floating in the frame');
    }
  }
  return { view: viewId, text, negative, ratio: v.ratio, refs: v.refs, part: v.part };
}

/* ------------------------------------------------------------------ */
/* 一次性输入：模型分类补全 → 这里校验 → 确认表                             */
/* ------------------------------------------------------------------ */
export const SOURCES = { stated: '原话', inferred: '推断', default: '默认' };
const STYLE_WORDS = /\b(photo-?realistic|hyper-?realistic|anime|manga|cartoon|illustration|3d render|oil painting|watercolou?r|ghibli|cinematic|film still)\b/i;

export function intakeProblems(x) {
  const p = [];
  const need = (f, label) => {
    if (!f || typeof f !== 'object') { p.push(`缺 ${label}`); return; }
    if (!String(f.en ?? '').trim()) p.push(`${label} 缺英文（en）——出图用英文`);
    if (!human(f)) p.push(`${label} 缺给人看的描述（text，用 lang 指定的语言）——确认表和报告要用`);
    if (f.source && !SOURCES[f.source]) p.push(`${label} 的 source 只能是 ${Object.keys(SOURCES).join(' / ')}`);
    if (CJK.test(String(f.en ?? ''))) p.push(`${label} 的英文里混了中日韩字符`);
    if (STYLE_WORDS.test(String(f.en ?? ''))) p.push(`${label} 写了画风词（${String(f.en).match(STYLE_WORDS)[0]}）——画风由项目画风层统一加，角色描述里不写`);
    if (x?.name && String(f.en ?? '').includes(x.name)) p.push(`${label} 的英文里出现了角色名——出图提示词禁人名`);
    if (/\((inferred|推断)\)/i.test(String(f.en ?? ''))) p.push(`${label} 的英文里写了推断标记——标记只进确认表，写进提示词会被画出来`);
  };
  if (!String(x?.name ?? '').trim()) p.push('缺 name（角色名）');
  const lang = x?.lang ?? 'zh';
  if (!LANG_RE.test(String(lang))) p.push(`lang 要写语言代码（zh / en / ja / fr …），现在是 ${lang}`);
  else if (!BUILTIN.includes(lang)) {
    const miss = uiMissing(x?.ui);
    if (miss.length) p.push(`lang ${lang} 不是内置语言（${BUILTIN.join(' / ')}），要带完整的 ui（运行 ui-template ${lang} 翻译后放进 ui 字段）；缺 ${miss.length} 项，如 ${miss.slice(0, 3).join('、')}`);
  }
  const id = x?.identity;
  need(id, 'identity 身份');
  if (id) {
    if (!Number.isInteger(id.age) || id.age < 1 || id.age > 110) p.push('identity.age 必须是整数岁');
    if (!['female', 'male'].includes(id.gender)) p.push('identity.gender 只能是 female / male');
    if (id.source === 'default') p.push('身份（年龄、性别、年代）不能用默认值——推不出来就问用户，这三样错了整组图都错');
  }
  need(x?.face, 'face 脸型五官');
  need(x?.hair, 'hair 发型');
  for (const k of ['build', 'skin', 'backCue']) if (x?.[k]) need(x[k], k);
  const o = x?.outfit;
  if (!o) p.push('缺 outfit（造型）');
  else {
    need(o.top, 'outfit.top 上装');
    need(o.bottom, 'outfit.bottom 下装');
    const seen = new Set();
    if ((o.details ?? []).length > MAX_DETAILS) p.push(`细节最多 ${MAX_DETAILS} 个（现在 ${o.details.length} 个）——挑最能认出这个角色的`);
    for (const [i, d] of (o.details ?? []).entries()) {
      const label = `outfit.details[${i}]`;
      if (d.slot !== 'custom' && !DETAIL_SLOTS[d.slot]) p.push(`${label} 的 slot 只能是 ${Object.keys(DETAIL_SLOTS).join(' / ')} / custom`);
      const key = d.slot === 'custom' ? `custom:${d.id}` : d.slot;
      if (seen.has(key)) p.push(`${label} 的槽位 ${key} 重复`);
      seen.add(key);
      if (d.slot === 'custom') {
        if (!/^[a-z0-9-]+$/.test(String(d.id ?? ''))) p.push(`${label} 自定义细节要有 id（小写字母、数字、连字符）`);
        if (d.part === 'face') p.push(`${label} 脸上的特征（眼镜、疤、痣）不单独出细节图：正脸大头照里已经看得清，Qwen 实测也只会画成整张大头照——写进 face 字段就够了`);
        else if (!DETAIL_PARTS.includes(d.part)) p.push(`${label} 自定义细节要写 part：${DETAIL_PARTS.join(' / ')}`);
        if (DETAIL_SLOTS[d.id]) p.push(`${label} 的 id 不能和默认槽位同名（${d.id}）`);
      }
      const e = String(d.en ?? '');
      if (!/^Zoom in to /.test(e) && /\b(close-?up|zoom|macro|extreme)\b/i.test(e)) p.push(`${label} 只写部位本身，不写 close-up / zoom 这类取景词——取景由脚本按部位加`);
      need(d, label);
    }
  }
  return p;
}

/** 终端显示宽度：中日韩与全角算 2 格，其余（含 °）算 1 格。 */
export const displayWidth = (s) => [...s].reduce((n, ch) => n + (/[\u1100-\u115f\u2e80-\ua4cf\uac00-\ud7a3\uf900-\ufaff\ufe30-\ufe4f\uff00-\uff60\uffe0-\uffe6]/.test(ch) ? 2 : 1), 0);
export const padDisplay = (s, w) => s + ' '.repeat(Math.max(0, w - displayWidth(s)));

/** 确认表：给人看，按 lang 出，每项标来源。缺省值也列出来，标「默认」。 */
export function confirmTable(x) {
  const ui = uiFor(x.lang ?? 'zh', x.ui);
  const tag = (f) => (f?.source && f.source !== 'stated' ? `  〔${ui.sources[f.source]}〕` : '') + (f?.slot === 'custom' ? `  〔${ui.untested}〕` : '');
  const id = x.identity;
  const skin = x.skin ?? { text: ui.defaultSkin[skinBand(id.age)], source: 'default' };
  const back = x.backCue ?? { text: ui.defaultBack, source: 'default' };
  const F = ui.fields;
  const rows = [
    [F.identity, fmt(ui.identityLine, { text: human(id), age: id.age, gender: ui[id.gender] ?? id.gender }), id],
    [F.face, human(x.face), x.face], [F.hair, human(x.hair), x.hair],
    ...(x.build ? [[F.build, human(x.build), x.build]] : []),
    [F.top, human(x.outfit.top), x.outfit.top], [F.bottom, human(x.outfit.bottom), x.outfit.bottom],
    [F.skin, human(skin), skin], [F.backCue, human(back), back],
    ...(x.outfit.details ?? []).map((d) => [fmt(F.detail, { x: d.slot === 'custom' ? d.id : ui.slots[d.slot] }), human(d), d]),
  ];
  const w = Math.max(...rows.map(([k]) => displayWidth(k)));
  return [fmt(ui.confirmTitle, { name: x.name, outfit: x.outfit.label ?? ui.outfitDefault }),
    ...rows.map(([k, v, f]) => `  ${padDisplay(k, w)}  ${v}${tag(f)}`)].join('\n');
}

/**
 * 【增强③】Markdown 版确认表——对齐《AIGC角色资产卡提取专家》规范的"角色配置总览表"+"单角色完整变量卡"格式。
 * @param {object} x intake 对象（单角色）
 * @param {object} [opts] { subject?, style?, lookId?, multi?: true }
 *   - subject：题材类型（用于总览表）
 *   - style：画风大类（用于总览表）
 *   - lookId：对应预设 id（用于总览表）
 *   - multi：多角色模式（输出多张表的合并，当前不支持多角色，仅留接口）
 */
export function confirmTableMarkdown(x, opts = {}) {
  const ui = uiFor(x.lang ?? 'zh', x.ui);
  const tag = (f) => (f?.source && f.source !== 'stated' ? `〔${ui.sources[f.source]}〕` : '') + (f?.slot === 'custom' ? `〔${ui.untested}〕` : '');
  const id = x.identity;
  const skin = x.skin ?? { text: ui.defaultSkin[skinBand(id.age)], source: 'default' };
  const back = x.backCue ?? { text: ui.defaultBack, source: 'default' };
  const F = ui.fields;
  const { subject, style, lookId } = opts;

  // 总览表（第一张表，对应规范三、角色配置总览表）
  const overviewRows = [
    [`编号`, `NO.${String((opts.order ?? 1)).padStart(3, '0')}`, '自动'],
    [`角色名`, human({ text: x.name }), '原文'],
    [`年龄`, `${id.age} 岁`, id.source ?? '原文'],
    [`题材类型`, subject ?? '待定', '—'],
    [`画风大类`, style ?? '待定', '—'],
    [`风格主题`, human(x.face)?.slice(0, 20) + '…', '推断'],
    [`身份`, human(id), id.source ?? '原文'],
    [`身形`, human(x.build) ?? '剧本未提及，可自定义', x.build?.source ?? '默认'],
    [`主配色`, human(x.outfit.primaryColor ?? {}) ?? '剧本未提及，可自定义', (x.outfit.primaryColor?.source) ?? '默认'],
    [`点缀色`, human(x.outfit.accentColor ?? {}) ?? '剧本未提及，可自定义', (x.outfit.accentColor?.source) ?? '默认'],
  ];

  // 人设表（规范四、②）
  const personaRows = [
    [`角色名`, human({ text: x.name })],
    [`年龄`, `${id.age} 岁`],
    [`身形`, human(x.build) ?? '剧本未提及，可自定义'],
    [`妆容`, human(x.face)?.slice(0, 40) + (human(x.face).length > 40 ? '…' : '') ?? '剧本未提及，可自定义'],
    [`发型`, human(x.hair) ?? '剧本未提及，可自定义'],
    [`气质`, human(id)?.split('，')[0] ?? '剧本未提及，可自定义'],
    [`神态（特写）`, '见总览表风格主题'],
  ];

  // 服装套装表（规范四、③）
  const outfitRows = [
    [`内层衣装`, human(x.outfit.top) ?? '剧本未提及，可自定义'],
    ...(x.outfit.outer ? [[`外层罩衫`, human(x.outfit.outer)]] : []),
    ...(x.outfit.skirt ? [[`下裙`, human(x.outfit.skirt)]] : []),
    [`(默认)下装`, human(x.outfit.bottom) ?? '剧本未提及，可自定义'],
    [`鞋袜`, human(x.outfit.details?.find(d => d.slot === 'feet')?.text ?? '') ?? '剧本未提及，可自定义'],
    ...(x.outfit.cape ? [[`披帛`, human(x.outfit.cape)]] : []),
  ];

  // 配饰清单（规范四、④）
  const accessoryRows = (x.outfit.details ?? []).filter(d => ['hair', 'neck', 'waist', 'hands'].includes(d.slot || d.part))
    .map(d => [`—`, human(d)]);

  // 基础信息卡（规范四、⑤）—— 7 项
  const infoCardRows = [
    [`姓名`, human({ text: x.name })],
    [`年龄`, `${id.age} 岁`],
    [`身份`, human(id)],
    [`气质`, human(id)?.split('，')[0] ?? ''],
    [`身形`, human(x.build) ?? ''],
    [`肤色`, human(skin)],
    [`视觉关键词`, (x.outfit.primaryColor?.text || '').split('、').slice(0, 5).join(' / ') || '待定'],
  ];

  const wrap = (rows) => rows.map(r => `| ${r[0]} | ${r[1]} | ${r[2] ?? ''} |`).join('\n');
  const h = (title) => `\n### ${title}\n`;
  const th = (cols) => `| ${cols.join(' | ')} |\n| ${cols.map(() => '---').join(' | ')} |`;

  const lines = [];
  lines.push(`## ${x.name} · ${x.outfit.label ?? ui.outfitDefault}`);
  lines.push(h('角色配置总览'), th(['字段', '值', '来源']), wrap(overviewRows));
  lines.push(h('角色人设表（核心）'), th(['字段', '内容']), wrap(personaRows));
  lines.push(h('服装套装分部位描述表'), th(['部位', '描述']), wrap(outfitRows));
  if (accessoryRows.length) {
    lines.push(h('配饰清单'), th(['序号', '描述']), wrap(accessoryRows));
  }
  lines.push(h('基础信息卡（固定 7 项）'), th(['字段', '内容']), wrap(infoCardRows));
  return lines.join('\n');
}

/** 由确认过的输入建角色资产。 */
export function assetFromIntake(intake, look = DEFAULT_LOOK) {
  const x = structuredClone(intake);   // 资产不和输入共用对象，改资产不会改到输入
  look = structuredClone(look);
  const id = x.outfit.id ?? 'default';
  const layers = { identity: x.identity, face: x.face, hair: x.hair };
  for (const k of ['build', 'skin', 'backCue']) if (x[k]) layers[k] = x[k];
  return {
    name: x.name,
    ...(x.source ? { source: x.source } : {}),
    lang: x.lang ?? 'zh',                   // 确认表与报告的语言；提示词永远英文
    ...(x.ui ? { ui: x.ui } : {}),          // 非内置语言的自译文案
    // 【P0 锚点串】中文权威身份文本，只作审计与 QC 比对线索，绝不进出图提示词。
    // 放在顶层而非 layers —— layersHash 只看 layers，挂这里不会让已生成的视图「过期」。
    ...(x.anchor ? { anchor: x.anchor } : {}),
    ...(x.anchorSlots ? { anchorSlots: x.anchorSlots } : {}),
    ...(x.anchorVersion ? { anchorVersion: x.anchorVersion } : {}),
    layers,
    outfits: {
      [id]: {
        label: x.outfit.label ?? uiFor(x.lang ?? 'zh', x.ui).outfitDefault,
        top: x.outfit.top, bottom: x.outfit.bottom, details: x.outfit.details ?? [],
        overrides: x.outfit.overrides ?? {},
        look: { ...look },                  // 画风快照：之后项目改画风，不影响这组图
        views: {},
        upgrades: [],
        // 【增强②】古风多层服装 + 主配色/点缀色（来自《AIGC角色资产卡提取专家》规范）
        ...(x.outfit.outer ? { outer: x.outfit.outer } : {}),
        ...(x.outfit.skirt ? { skirt: x.outfit.skirt } : {}),
        ...(x.outfit.cape ? { cape: x.outfit.cape } : {}),
        ...(x.outfit.hairpin ? { hairpin: x.outfit.hairpin } : {}),
        ...(x.outfit.primaryColor ? { primaryColor: x.outfit.primaryColor } : {}),
        ...(x.outfit.accentColor ? { accentColor: x.outfit.accentColor } : {}),
      },
    },
  };
}

/* ------------------------------------------------------------------ */
/* 版本与过期                                                            */
/* ------------------------------------------------------------------ */
/*
 * 过期不存标记，每次现算：看这张图记下的「文字指纹、画风指纹、参考图版本与文件指纹」
 * 和现在是否一致。于是——
 *   重出锚点 → 其余全部过期（它们的 refs 指向旧锚点）
 *   重出大头照 → 只有挂了大头照的那几张细节过期
 *   改了文字描述 → 全部过期（锚点也是）
 * 过期只标记，不删除；要不要重出由人决定。
 */
export const current = (outfit, viewId) => {
  const v = outfit.views?.[viewId];
  return v ? v.versions.find((x) => x.v === v.current) ?? null : null;
};

/** 过期原因（结构化，报告按语言翻译）：{code: layers | look | ref-missing | ref-changed, view?, v?} */
export function staleCodes(asset, outfitId, viewId) {
  const outfit = asset.outfits[outfitId];
  const cur = current(outfit, viewId);
  if (!cur) return [];
  const why = [];
  const L = resolveLayers(asset, outfitId);
  if (cur.layersHash !== viewLayersHash(L, allViews(outfit)[viewId])) why.push({ code: 'layers' });
  if (cur.lookHash !== lookHash(outfit.look)) why.push({ code: 'look' });
  for (const r of cur.refs ?? []) {
    const now = current(outfit, r.view);
    if (!now) why.push({ code: 'ref-missing', view: r.view });
    else if (now.v !== r.v || now.sha256 !== r.sha256) why.push({ code: 'ref-changed', view: r.view, v: now.v });
  }
  return why;
}
const STALE_KEY = { layers: 'layers', look: 'look', 'ref-missing': 'refMissing', 'ref-changed': 'refChanged' };
export const staleText = (c, ui) => fmt(ui.stale[STALE_KEY[c.code]], c);

/** 过期原因的文字（命令行用中文；报告用 staleCodes + staleText 按语言出）。 */
export const staleReasons = (asset, outfitId, viewId, ui = uiFor('zh')) => staleCodes(asset, outfitId, viewId).map((c) => staleText(c, ui));

/** 锚点是否可以用来派生：确认过（true）或配置为自动确认（'auto'），且没过期。 */
export function anchorUsable(asset, outfitId) {
  const a = current(asset.outfits[outfitId], ANCHOR);
  if (!a) return { ok: false, why: '还没有锚点（正面全身），先出第一档' };
  if (!a.confirmed) return { ok: false, why: '锚点还没确认——看过图后运行 confirm；不想每次确认，在配置里关掉 confirmAnchor' };
  const s = staleReasons(asset, outfitId, ANCHOR);
  if (s.length) return { ok: false, why: `锚点已过期：${s.join('；')}——先重出锚点` };
  return { ok: true };
}

/**
 * 解析一张图该挂哪些参考图：永远取「当前有效」的那一版，不看它是哪个模型出的。
 * 大头照缺失或过期时退回只挂锚点，不阻塞——记录里能看出少了一张。
 */
export function resolveRefs(asset, outfitId, prompt) {
  const outfit = asset.outfits[outfitId];
  const refs = [];
  const notes = [];
  for (const rv of prompt.refs) {
    const cur = current(outfit, rv);
    if (!cur || staleReasons(asset, outfitId, rv).length) {
      if (rv === ANCHOR) throw new Error('锚点不可用');
      notes.push(`${rv} 缺失或已过期，这张只挂锚点`);
      continue;
    }
    refs.push({ view: rv, v: cur.v, sha256: cur.sha256, file: cur.file });
  }
  return { refs, notes };
}

/* ------------------------------------------------------------------ */
/* 检查门（全部代码判断）                                                 */
/* ------------------------------------------------------------------ */
// 三家视频模型（H3 / Wan / Seedance）对参考图要求的交集：单边 300–5760、宽高比 0.4–2.5、≤ 20MB
export const LIMITS = { minSide: 300, maxSide: 5760, minRatio: 0.4, maxRatio: 2.5, maxBytes: 20 * 2 ** 20, ratioTol: 0.02, white: 0.95 };

function borderWhite(img, upperOnly) {
  const { width: w, height: h, bpp, px } = img;
  const band = Math.max(2, Math.round(Math.min(w, h) * 0.02));
  let white = 0, n = 0;
  for (let y = 0; y < (upperOnly ? h / 2 : h); y++) {
    for (let x = 0; x < w; x++) {
      if (x >= band && x < w - band && y >= band && y < h - band) continue;
      const i = (y * w + x) * bpp;
      n++;
      const g = bpp < 3;
      const transparent = (bpp === 2 || bpp === 4) && px[i + bpp - 1] < 128;   // 透明的边按白算（落盘前本来也会铺白）
      if (transparent || (px[i] >= 235 && (g || (px[i + 1] >= 235 && px[i + 2] >= 235)))) white++;
    }
  }
  return white / n;
}

/**
 * @returns [{id, label, ok, detail}] —— 跳过的门也列出来并写明原因，不静默。
 */
export function gates(buf, ratio, kind) {
  const out = [];
  const add = (id, label, ok, detail = '') => out.push({ id, label, ok, detail });
  if (!isPng(buf)) {
    add('format', '文件是 PNG', false, '不是 PNG，尺寸与背景无法检查');
    return out;
  }
  const { width: w, height: h } = pngInfo(buf);
  const r = w / h;
  add('size', `单边 ${LIMITS.minSide}–${LIMITS.maxSide} 像素`, Math.min(w, h) >= LIMITS.minSide && Math.max(w, h) <= LIMITS.maxSide, `${w}×${h}`);
  add('ratio-range', `宽高比 ${LIMITS.minRatio}–${LIMITS.maxRatio}`, r >= LIMITS.minRatio && r <= LIMITS.maxRatio, r.toFixed(3));
  add('ratio-target', `比例为 ${ratio}`, Math.abs(r - RATIOS[ratio]) <= LIMITS.ratioTol, r.toFixed(3));
  add('bytes', '文件 ≤ 20MB', buf.length <= LIMITS.maxBytes, `${(buf.length / 2 ** 20).toFixed(1)}MB`);
  if (kind === 'detail' || kind === 'bible') {
    add('white', '背景够白', true, kind === 'bible' ? '圣经卡背景随画风可为中性非纯白（跳过）' : '细节图画面多是衣物，不查背景（跳过）');
  } else {
    const img = decode(buf);
    if (!img) add('white', '背景够白', true, '非 8 位 PNG，无法解像素（跳过）');
    else {
      const wr = borderWhite(img, kind === 'face');
      add('white', kind === 'face' ? '上边与两侧上半够白' : '四边够白', wr >= LIMITS.white, `${Math.round(wr * 100)}% 近白`);
    }
  }
  return out;
}

/* ------------------------------------------------------------------ */
/* 落一版图（真实出图与自测共用）                                           */
/* ------------------------------------------------------------------ */
/**
 * 把一张新出的图记成这个视图的新版本：打 iTXt 标识、算指纹、跑门、记下参考图的版本与指纹。
 * 旧版本不删——重出只是多一版，要退回就把 current 改回去。
 * @param confirmMode 仅锚点：'wait'（等人确认）| 'auto'（配置为不确认）
 * @returns {{version, buf}} buf 是打过标识、应写盘的字节
 */
export function recordVersion(asset, oid, view, { buf, model, seed = null, prompt, refs = [], notes = [], confirmMode = 'wait', now = new Date() }) {
  const outfit = asset.outfits[oid];
  const spec = allViews(outfit)[view];
  const slot = (outfit.views[view] ??= { current: 0, versions: [] });
  const v = Math.max(0, ...slot.versions.map((x) => x.v)) + 1;
  const id = `${asset.name}/${oid}/${view}/v${v}`;
  const out = isPng(buf) ? withText(buf, { 'shuohao:id': id, 'shuohao:model': model, 'shuohao:refs': refs.map((r) => `${r.view}/v${r.v}`).join(',') }) : buf;
  const g = gates(out, spec.ratio, spec.kind);
  const version = {
    v, id, file: `${oid}/${view}.v${v}.png`, sha256: sha256(out), model, seed,
    prompt: prompt.text, negative: prompt.negative,
    refs: refs.map(({ view: rv, v: rvv, sha256: rs }) => ({ view: rv, v: rvv, sha256: rs })), notes,
    layersHash: viewLayersHash(resolveLayers(asset, oid), spec), lookHash: lookHash(outfit.look),
    gates: g, createdAt: now.toISOString(),
    // 配置为自动确认时，也只放行过了门的锚点：没过门的锚点要人看过再 confirm，或者重出
    ...(view === ANCHOR ? { confirmed: confirmMode === 'auto' && g.every((x) => x.ok) ? 'auto' : false } : {}),
  };
  slot.versions.push(version);
  slot.current = v;
  return { version, buf: out };
}
