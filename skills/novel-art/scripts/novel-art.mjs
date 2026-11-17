#!/usr/bin/env node
// novel-art — deterministic helpers for the novel-art skill (场景 + 道具).
// Zero dependencies on purpose: the skill must work in any directory
// without an npm install. Node 18+ (stdlib only).

import { existsSync, readdirSync, readFileSync, realpathSync, renameSync, statSync, writeFileSync } from 'node:fs';
import { join, relative, resolve, sep } from 'node:path';
import { fileURLToPath } from 'node:url';

/* ------------------------------------------------------------------ */
/* slug                                                                */
/* ------------------------------------------------------------------ */

export function slug(name) {
  const cleaned = String(name)
    .trim()
    .replace(/[\s/\\:*?"<>|·]+/g, '-')
    .replace(/^-+|-+$/g, '');
  return cleaned || 'scene';
}

/* ------------------------------------------------------------------ */
/* seed — 从 outline.json 确定性预填骨架                                 */
/* ------------------------------------------------------------------ */
/*
 * 场景清单、主场景标记、出现集、承载爽点、复用方案在 outline.json 里
 * 都是现成的——这些不该让模型重新想一遍。seed 把它们搬进骨架，
 * 模型只填设计字段（设计意图 / 锚点 / 光照 / 提示词）。
 */

export function seedFromOutline(outline) {
  const eps = Array.isArray(outline?.episodes) ? outline.episodes : [];
  const beats = Array.isArray(outline?.beats) ? outline.beats : [];

  // 探测项目题材风格（用于后续 prompt 兜底模板选择）
  const rawGenre = String(outline?.params?.genre ?? outline?.genre ?? '');
  const rawSource = String(outline?.source ?? '');
  const genreText = `${rawGenre} ${rawSource}`.toLowerCase();
  const style = /仙侠|古装|古代|玄幻|武侠|古风/i.test(genreText) ? 'xianxia'
              : /现代|都市|现实|悬疑|刑侦|科幻|近未来|职场|校园/i.test(genreText) ? 'modern'
              : 'modern'; // 默认现代写实（更安全）

  const scenes = (outline?.scenes ?? []).map((s) => {
    const episodes = eps.filter((e) => (e?.sceneIds ?? []).includes(s.id)).map((e) => e.ep);
    const epSet = new Set(episodes);
    const carried = [...new Set(beats.filter((b) => epSet.has(b.episode)).map((b) => b.type))];
    return {
      id: s.id,
      name: s.name,
      primary: !!s.primary,
      // 模型要填的设计字段，先占位
      summary: '',
      anchors: [],
      lighting: [],
      image: { prompt: '', negativePrompt: '', sheet: '', tags: [] },
      // 从 outline 搬来的事实，不用再想
      ...(s.reusePlan ? { seedNote: `outline 的复用方案：${s.reusePlan}——考虑做成某个主场景的变体（variantOf + changes）` } : {}),
      usage: { episodes, beats: carried },
    };
  });

  // 道具：大纲从 1.1.0 起带 props（id / name / function / beatIds），有就预填。
  // 搬过来的是改编阶段拍板的事实——哪几件物件承载剧情、各自承载什么、托起哪几个
  // 爽点、在哪几集出现。留空的是美术层的活：尺度、锚点、状态变体、白底提示词。
  // 大纲没有 props 字段就返回空数组，模型照 prop-pass.md 从原文提取，跟以前一样。
  const beatType = new Map((outline?.beats ?? []).map((b) => [b?.id, b?.type]));
  const props = (outline?.props ?? []).map((pr) => {
    const episodes = eps.filter((e) => (e?.propIds ?? []).includes(pr.id)).map((e) => e.ep);
    return {
      id: pr.id,
      name: pr.name,
      // 大纲的 function 就是这里的 summary：两边都指「它在戏里干什么」，不是材质描述
      summary: pr.function ?? '',
      // 模型要填的设计字段，先占位
      scale: '',
      anchors: [],
      states: [],
      relatedScenes: [],
      carriedBy: [],
      image: { prompt: '', negativePrompt: '', sheet: '', tags: [] },
      // 从 outline 搬来的事实，不用再想
      usage: { episodes, beats: (pr.beatIds ?? []).map((id) => beatType.get(id)).filter(Boolean) },
    };
  });

  return { source: outline?.source ?? '', scenes, props };
}

/* ------------------------------------------------------------------ */
/* 质量门                                                               */
/* ------------------------------------------------------------------ */
/*
 * 与另外两个 skill 同一主张：checklist 是代码，不是给模型读的文字。
 * AI 短剧环境资产的硬规则都在这——空景、锚点、光照状态、
 * 提示词语言、风格与反向词匹配、变体引用完整。
 */

const thText = (s) => typeof s === 'string' && s.trim();
/** 中日韩表意文字与假名、谚文——出图提示词里出现就说明串语言了。 */
const CJK = /[㐀-鿿぀-ヿ가-힯]/;
/** lighting / states / tags 规范写法是 {state, prompt} 对象，但旧数据里出现过纯字符串数组。
 *  只读 .prompt 会让中文字符串整段漏过「出图提示词全部英文」这道门，统一取文本兜底。 */
const machineText = (v) => {
  if (typeof v === 'string') return v;
  if (!v || typeof v !== 'object') return '';
  return typeof v.prompt === 'string' ? v.prompt : '';
};
/** 环境参考图必须空景：反向提示词里必须把「人」禁掉。 */
const PEOPLE_BAN = /people|human|figure|character|crowd/i;

export const ANCHOR_RANGE = [3, 5];

/*
 * 道具尺度参照：AI 经常把手持道具画成家具尺寸——实拍不存在的坑。
 * scale 是中文枚举，出图提示词里必须出现对应的英文短语，validate 会对着查。
 */
export const PROP_SCALES = {
  手持级: 'handheld scale',
  桌面级: 'tabletop scale',
  家具级: 'furniture scale',
};
/** 道具参考图不许有手——拿着道具的手是最常见的污染。 */
const HANDS_BAN = /hand|finger/i;

export function gateReport(doc, castNames = null) {
  const gates = [];
  // skipped：本门因缺少输入而「根本没检查」。它不能算通过（ok=true 只为不阻断流水线），
  // 报告里必须显示成 ⊘ 未检，而不是绿色 ✓ —— 否则「未提供 cast.json，本门跳过
  // （视为通过）」会让人误以为角色名检查真的过了。
  const add = (id, label, ok, detail = '', skipped = false) =>
    gates.push({ id, label, ok, detail, skipped });
  const scenes = Array.isArray(doc?.scenes) ? doc.scenes : [];
  const props = Array.isArray(doc?.props) ? doc.props : [];
  const bad = {
    anchors: [], lighting: [], people: [], english: [], names: [], variant: [],
    states: [], scale: [], hands: [], whitebg: [],
  };
  const ids = new Set(scenes.map((s) => s?.id));

  // 场景与道具共用的门：锚点 / 空景 / 英文 / 角色名
  for (const s of [...scenes, ...props]) {
    const label = s?.name ?? s?.id ?? '(无名)';

    // 锚点 3–5：少了认不出场景，多了 QC 核对不过来
    const anchorN = Array.isArray(s?.anchors) ? s.anchors.length : 0;
    if (anchorN < ANCHOR_RANGE[0] || anchorN > ANCHOR_RANGE[1]) bad.anchors.push(`${label}（${anchorN} 个）`);

    // 光照状态 ≥1（仅场景）：AI 换时段是重新生成，不是重新打灯
    if (scenes.includes(s) && (!Array.isArray(s?.lighting) || s.lighting.length === 0)) bad.lighting.push(label);

    // 空景：反向提示词必须禁人
    const neg = s?.image?.negativePrompt ?? '';
    if (!PEOPLE_BAN.test(neg)) bad.people.push(label);

    // 机器字段永远英文（场景的光照 + 道具的状态一起扫）
    const machine = [
      s?.image?.prompt, s?.image?.negativePrompt, s?.image?.sheet,
      ...(s?.lighting ?? []).map(machineText),
      ...(s?.states ?? []).map(machineText),
      ...(s?.image?.tags ?? []).map(machineText),
    ];
    if (machine.some((v) => typeof v === 'string' && CJK.test(v))) bad.english.push(label);

    // 提示词不许出现角色名（给了 cast 才查）
    if (castNames?.length) {
      const texts = [
        s?.image?.prompt, s?.image?.sheet,
        ...(s?.lighting ?? []).map(machineText),
        ...(s?.states ?? []).map(machineText),
      ];
      for (const n of castNames) {
        if (texts.some((v) => typeof v === 'string' && v.includes(n))) {
          bad.names.push(`${label} 出现「${n}」`);
          break;
        }
      }
    }

    // 变体引用完整
    if (s?.variantOf !== undefined) {
      if (!ids.has(s.variantOf) || s.variantOf === s.id) bad.variant.push(`${label} → ${s.variantOf}`);
      else if (!thText(s?.changes)) bad.variant.push(`${label} 缺 changes`);
    }

  }

  // 道具专属的门
  for (const pr of props) {
    const label = pr?.name ?? pr?.id ?? '(无名)';

    // 状态 ≥1：合上/打开、藏着/摊开——每个状态都是一张要单独生成的参考
    if (!Array.isArray(pr?.states) || pr.states.length === 0) bad.states.push(label);

    // 尺度参照：scale 枚举 + 提示词里必须出现对应英文短语
    const scaleEn = PROP_SCALES[pr?.scale];
    if (!scaleEn) {
      bad.scale.push(`${label}（scale 必须是 ${Object.keys(PROP_SCALES).join('/')}）`);
    } else if (![pr?.image?.prompt, pr?.image?.sheet].every((v) => typeof v === 'string' && v.includes(scaleEn))) {
      bad.scale.push(`${label}（提示词缺「${scaleEn}」）`);
    }

    // 无手：拿着道具的手是最常见的污染，反向提示词必须禁
    if (!HANDS_BAN.test(pr?.image?.negativePrompt ?? '')) bad.hands.push(label);

    // 白底：道具参考图要被贴进各种镜头，必须纯白背景可抠
    if (!/white background/i.test(pr?.image?.sheet ?? '')) bad.whitebg.push(label);
  }

  add('anchors', `一致性锚点 ${ANCHOR_RANGE[0]}–${ANCHOR_RANGE[1]} 个`, scenes.length + props.length > 0 && bad.anchors.length === 0, bad.anchors.join('；'));
  add('lighting', '光照状态至少 1 个且落成提示词', scenes.length > 0 && bad.lighting.length === 0, bad.lighting.join('；'));
  add('no-people', '参考图无人：反向提示词禁人（场景与道具都查）', scenes.length + props.length > 0 && bad.people.length === 0, bad.people.join('；'));
  add('english', '出图提示词全部英文', scenes.length + props.length > 0 && bad.english.length === 0, bad.english.join('；'));
  add(
    'no-names',
    '提示词不含角色名',
    bad.names.length === 0,
    castNames?.length ? bad.names.join('；') : '未提供 cast.json，本门未检查（不计入通过）',
    !castNames?.length,
  );
  add('variants', '变体引用完整（variantOf 存在且带 changes）', bad.variant.length === 0, bad.variant.join('；'));
  add('prop-states', '道具状态至少 1 个且落成提示词', props.length === 0 || bad.states.length === 0, bad.states.join('；'));
  add('prop-scale', '道具尺度参照写进提示词', props.length === 0 || bad.scale.length === 0, bad.scale.join('；'));
  add('prop-hands', '道具参考图无手：反向提示词禁手', props.length === 0 || bad.hands.length === 0, bad.hands.join('；'));
  add('prop-white', '道具设定图纯白背景可抠', props.length === 0 || bad.whitebg.length === 0, bad.whitebg.join('；'));

  return gates;
}

/* ------------------------------------------------------------------ */
/* fix-gates —— 质量门的确定性修补                                        */
/* ------------------------------------------------------------------ */
/*
 * checkup 只诊断、render 只展示：以前报告里 ✗ 4 项未过，点多少次「重跑本步」
 * 都还是同样 4 项——③ seed 每次从大纲重建 art.json，LLM 填充只补 prompt，
 * 从不补 sheet / 中文 / 尺度 / 禁人词。checklist 是代码，修它也必须是代码，
 * 不能靠「把规则写进 prompt 求模型别再犯」。
 *
 * 本函数只读 art.json（可选 cast.json 的角色名），不调用任何模型；
 * 修补是幂等的：第二次跑 changes 为空。修完立刻 gateReport 复检，
 * 仍有未过项由 CLI exit 1 交给流水线硬阻断，绝不带着废资产进下一步。
 */

/** 中文词组 → 英文：模型把中文词嵌进英文提示词时用它做局部替换，再兜底清残留 CJK。 */
const ZH2EN = [
  [/软乳白色/g, 'soft milky-white'], [/乳白色/g, 'milky white'], [/半透明/g, 'semi-transparent'],
  [/纯白背景/g, 'pure white background'], [/白色背景/g, 'white background'], [/材质/g, 'material'],
  [/结界/g, 'barrier'], [/仙侠/g, 'xianxia'], [/古风/g, 'classical Chinese'],
  [/手持/g, 'handheld'], [/桌面/g, 'tabletop'], [/家具/g, 'furniture'],
  [/无人/g, 'no people'], [/无手/g, 'no hands'], [/光泽/g, 'sheen'],
  [/色泽/g, 'color'], [/形制/g, 'form'], [/尺寸/g, 'size'],
  [/氛围/g, 'atmosphere'], [/灵气/g, 'spiritual energy'], [/纹路/g, 'patterns'],
  [/纹饰/g, 'ornament'], [/宗门/g, 'sect'], [/建筑/g, 'architecture'],
  [/画面/g, 'frame'], [/场景/g, 'scene'], [/道具/g, 'prop'],
];
const CJK_RUN = /[\u3400-\u9FFF\u3040-\u30FF\uAC00-\uD7AF\u3000-\u303F\uFF00-\uFFEF]+/g;
const PEOPLE_BAN_TEXT = 'people, human, human figure, crowd, person, character';
const HANDS_BAN_TEXT = 'hand, hands, fingers, arms';
const WHITE_BG_TEXT = 'pure white background';
const SURFACE_TREATMENT =
  'Weathered, lived-in materials: chipped paint, water stains, patina on metal, worn wood grain, dust in corners and light shafts; nothing looks factory-new. Atmospheric depth with haze or volumetric light where the space allows';

const SCALE_ALIASES = {
  '手持级': '手持级', handheld: '手持级', 'handheld-scale': '手持级', 'handheld scale': '手持级',
  '桌面级': '桌面级', tabletop: '桌面级', desktop: '桌面级', 'tabletop-scale': '桌面级',
  'tabletop scale': '桌面级', 'desktop-scale': '桌面级',
  '家具级': '家具级', furniture: '家具级', 'furniture-scale': '家具级', 'furniture scale': '家具级',
};
const LIGHTING_RULES = [
  [/晨|清晨|晨曦|晨间|拂晓|日出|黎明/, 'early morning cool daylight'],
  [/黄昏|暮|夕阳|傍晚|琥珀/, 'dusk warm amber light'],
  [/夜|月华|月光|月|低照度|幽暗/, 'moonlit low-key night'],
  [/逆光|侧逆/, 'backlit rim lighting'],
  [/冷|蓝|青|寒/, 'cool blue color grade'],
  [/暖|橙|金|火把|残灯/, 'warm amber accents'],
  [/雾|云|烟|霭|朦胧/, 'soft volumetric haze'],
  [/剪影|高对比|轮廓/, 'high contrast silhouette'],
  [/柔光|散射|柔化|均匀/, 'soft diffused light'],
  [/体积光|光束|佛光|穿透/, 'volumetric light rays'],
];

/** 清掉机器字段里的中文：先做已知词组的语义替换，再清残留字符，最后收拾标点空白。 */
function stripCJK(text, fallback = '') {
  let s = typeof text === 'string' ? text : '';
  for (const [re, en] of ZH2EN) s = s.replace(re, en);
  s = s.replace(CJK_RUN, ' ')
    .replace(/,\s*,+/g, ', ')
    .replace(/\s{2,}/g, ' ')
    .replace(/\s+([,.;:])/g, '$1')
    .replace(/^[,;\-\s]+/, '')
    .replace(/[,\s;]+$/, '')
    .trim();
  if (!s || !/[A-Za-z]{3}/.test(s)) return fallback;
  return s;
}

/** 中文光照描述 → 英文光照提示词（关键词拼装，确定性、不调模型）。 */
function lightingEn(text) {
  const hits = [];
  for (const [re, en] of LIGHTING_RULES) {
    if (re.test(String(text || '')) && !hits.includes(en)) hits.push(en);
  }
  return `${hits.length ? hits.join(', ') : 'soft natural daylight'}, cinematic lighting, no people`;
}

/** 门查的是空格写法 `handheld scale`，LLM 模板曾写成连字符 `handheld-scale`。 */
function normScalePhrase(s) {
  return String(s || '')
    .replace(/handheld[-\s]?scale/gi, 'handheld scale')
    .replace(/(?:tabletop|desktop)[-\s]?scale/gi, 'tabletop scale')
    .replace(/furniture[-\s]?scale/gi, 'furniture scale');
}

/** 把英文别名 / 缺失值收敛成中文枚举；实在判断不出按提示词猜，兜底手持级。 */
function normalizeScale(value, promptText) {
  const v = String(value ?? '').trim().toLowerCase();
  if (SCALE_ALIASES[v]) return SCALE_ALIASES[v];
  if (/tabletop|desktop|桌面/.test(v)) return '桌面级';
  if (/furniture|家具/.test(v)) return '家具级';
  if (/handheld|palm|手持/.test(v)) return '手持级';
  const p = String(promptText || '').toLowerCase();
  if (/tabletop scale|desktop scale/.test(p)) return '桌面级';
  if (/furniture scale/.test(p)) return '家具级';
  return '手持级';
}

function appendPhrase(s, phrase) {
  const t = String(s || '').trim().replace(/[,\s]+$/, '');
  return t ? `${t}, ${phrase}` : phrase;
}

/** 出图脚本旧版把相对图片路径写进 image.sheet，把「设定图版面指令」字段覆盖了。 */
const isPathLikeSheet = (v) => /\.(png|jpe?g|webp|gif|bmp)(\?.*)?$/i.test(String(v || '').trim());

function sceneSheet(id, prompt) {
  return `16:9 environment design sheet for ${id}: one large master view at standard framing (about 72% width x 70% height), plus an L-shaped border of close-up detail panels (two on the right, three along the bottom) cropped from that same master view. THE SPACE MUST BE IDENTICAL ACROSS ALL PANELS, nothing invented that is not present in the master view. Absolutely no people anywhere, empty scene. ${SURFACE_TREATMENT}. ${prompt}`.trim();
}

function propSheet(id, prompt, phrase) {
  return `16:9 prop design sheet for ${id}: one three-quarter master view on a ${WHITE_BG_TEXT}, plus an L-shaped border of detail panels, other states and an orthographic side view. Every panel stays on the ${WHITE_BG_TEXT} for clean cutout. ${phrase}. Absolutely no people anywhere, no hands holding the prop, no stand or shadow base. THE OBJECT MUST BE IDENTICAL ACROSS ALL PANELS. ${prompt}`.trim();
}

/** lighting / states 里的中文字符串 → {state(中文标签), prompt(英文)}；tags 保持字符串。 */
function normalizeMachineList(list, kind, label, note) {
  if (!Array.isArray(list)) return list;
  return list.map((v, i) => {
    if (kind === 'tags') {
      if (typeof v === 'string') {
        const en = stripCJK(v, 'design detail');
        if (en !== v) { note(`${label}: image.tags[${i}] 去中文`); return en; }
        return v;
      }
      if (v && typeof v === 'object' && typeof v.prompt === 'string' && CJK.test(v.prompt)) {
        note(`${label}: image.tags[${i}].prompt 去中文`);
        return { ...v, prompt: stripCJK(v.prompt, 'design detail') };
      }
      return v;
    }
    if (typeof v === 'string') {
      const en = kind === 'lighting' ? lightingEn(v)
        : stripCJK(v, 'neutral state of the prop, pure white background, no people, no hands');
      note(`${label}: ${kind}[${i}] 中文字符串 → {state, 英文 prompt}`);
      return {
        state: kind === 'states' ? `状态${i + 1}` : (v.slice(0, 24) || `Light ${i + 1}`),
        prompt: normScalePhrase(en),
      };
    }
    if (v && typeof v === 'object') {
      const p = v.prompt;
      if (typeof p !== 'string' || !p.trim() || CJK.test(p)) {
        const en = kind === 'lighting' ? lightingEn(p || v.state)
          : stripCJK(p || '', 'neutral state of the prop, pure white background, no people, no hands');
        note(`${label}: ${kind}[${i}].prompt 补/换成英文`);
        return { ...v, state: v.state || `状态${i + 1}`, prompt: normScalePhrase(en) };
      }
      const np = normScalePhrase(p);
      if (np !== p) { note(`${label}: ${kind}[${i}].prompt 尺度短语改空格写法`); return { ...v, prompt: np }; }
      return v;
    }
    note(`${label}: ${kind}[${i}] 无效项补英文兜底`);
    return { state: `状态${i + 1}`, prompt: lightingEn('') };
  });
}

export function fixGates(doc, castNames = null) {
  const changes = [];
  const note = (s) => changes.push(s);
  if (!doc || typeof doc !== 'object') return { doc, changes, gates: gateReport(doc, castNames) };

  const scenes = Array.isArray(doc.scenes) ? doc.scenes : [];
  const props = Array.isArray(doc.props) ? doc.props : [];
  const all = [...scenes, ...props];
  const ids = new Set(all.map((s) => s?.id));
  const names = (castNames || []).filter((n) => typeof n === 'string' && n.trim());
  const stripNames = (s) => names.reduce((acc, n) => acc.split(n).join('the character'), s);

  for (const s of all) {
    if (!s || typeof s !== 'object') continue;
    const isProp = props.includes(s);
    const label = s.name ?? s.id ?? '(无名)';
    const id = s.id || label;
    // 题材风格探测（从 outline 来源推断，用于兜底 prompt 模板选择）
    if (!doc._genreStyle) {
      const rawGenre = String(doc.source ?? '');
      const style = /仙侠|古装|古代|玄幻|武侠|古风/i.test(rawGenre) ? 'xianxia' : 'modern';
      doc._genreStyle = style;
    }
    if (!s.image || typeof s.image !== 'object') s.image = {};
    const img = s.image;

    // ① sheet 被出图脚本写成图片路径 → 迁到 sheetImage，重建版面指令
    if (isPathLikeSheet(img.sheet)) {
      if (!img.sheetImage) img.sheetImage = img.sheet;
      img.sheet = '';
      note(`${label}: image.sheet 原是图片路径，已迁移到 image.sheetImage 并重建英文版面指令`);
    }

    // ② 机器字段去中文（negativePrompt 兜底词不能是中文）
    const genreStyle = doc._genreStyle || 'modern';
    for (const f of ['prompt', 'negativePrompt', 'sheet']) {
      const before = img[f];
      if (typeof before === 'string' && CJK.test(before)) {
        const fb = f === 'negativePrompt' ? 'text, watermark'
          : f === 'sheet' ? ''
          : genreStyle === 'xianxia'
            ? `Chinese xianxia ${isProp ? 'prop' : 'environment'} design, consistent materials, empty scene, cinematic lighting`
            : `modern realistic ${isProp ? 'prop photography' : 'environment concept art'}, consistent materials, empty scene, cinematic lighting`;
        const after = stripCJK(before, fb);
        if (after !== before) {
          img[f] = after;
          note(`${label}: image.${f} 去除中文残留`);
        }
      }
    }

    // ③ 反向词禁人（道具再禁手）
    let neg = typeof img.negativePrompt === 'string' ? img.negativePrompt : '';
    if (!PEOPLE_BAN.test(neg)) {
      neg = appendPhrase(neg, PEOPLE_BAN_TEXT);
      note(`${label}: negativePrompt 补禁人词`);
    }
    if (isProp && !HANDS_BAN.test(neg)) {
      neg = appendPhrase(neg, HANDS_BAN_TEXT);
      note(`${label}: negativePrompt 补禁手词`);
    }
    if (neg !== (img.negativePrompt || '')) img.negativePrompt = neg;

    // ④ 尺度短语连字符 → 空格（门查 `handheld scale`，模板曾写 `handheld-scale`）
    for (const f of ['prompt', 'sheet']) {
      if (typeof img[f] === 'string') {
        const np = normScalePhrase(img[f]);
        if (np !== img[f]) { img[f] = np; note(`${label}: image.${f} 尺度短语改成空格写法`); }
      }
    }

    // ⑤ lighting / states / tags 结构与语言
    if (Array.isArray(s.lighting) || s.lighting !== undefined) {
      const fixed = normalizeMachineList(s.lighting, 'lighting', label, note);
      if (fixed !== s.lighting) s.lighting = fixed;
    }
    if (isProp && (Array.isArray(s.states) || s.states !== undefined)) {
      const fixed = normalizeMachineList(s.states, 'states', label, note);
      if (fixed !== s.states) s.states = fixed;
    }
    if (img.tags !== undefined) {
      const fixed = normalizeMachineList(img.tags, 'tags', label, note);
      if (fixed !== img.tags) img.tags = fixed;
    }
    if (!Array.isArray(img.tags)) { img.tags = []; note(`${label}: image.tags 补数组`); }
    if (!Array.isArray(s.lighting) || s.lighting.length === 0) {
      if (!isProp) { s.lighting = [{ state: '默认光位', prompt: lightingEn('') }]; note(`${label}: lighting 补默认英文状态`); }
    }
    if (isProp && (!Array.isArray(s.states) || s.states.length === 0)) {
      s.states = [{ state: '常态', prompt: normScalePhrase(stripCJK(img.prompt || '', 'neutral state of the prop, pure white background, no people, no hands')) }];
      note(`${label}: states 补默认英文状态`);
    }

    // ⑥ 锚点 3–5 且结构合规（中文字符串 → {name, desc}，报告/validate 都能读）
    const anchors = Array.isArray(s.anchors) ? s.anchors : [];
    const badAnchor = anchors.length < ANCHOR_RANGE[0] || anchors.length > ANCHOR_RANGE[1]
      || anchors.some((a) => !a || typeof a !== 'object' || !a.name || !a.desc);
    if (badAnchor) {
      const out = anchors.map((a) => {
        if (a && typeof a === 'object' && a.name && a.desc) return a;
        const text = typeof a === 'string' ? a : String(a?.name ?? a?.desc ?? '');
        return { name: text.slice(0, 24) || `${id} anchor`, desc: text || `stable visual detail of ${id}` };
      });
      while (out.length < ANCHOR_RANGE[0]) {
        out.push({ name: `Anchor ${out.length + 1}`, desc: `stable visual detail of ${id}, identical across all generated views` });
      }
      s.anchors = out.slice(0, ANCHOR_RANGE[1]);
      note(`${label}: anchors 规范成 ${ANCHOR_RANGE[0]}–${ANCHOR_RANGE[1]} 个 {name, desc}`);
    }

    // ⑦ 变体引用失效：留着就是过不了门，改成独立资产最不容易引发下游串场景
    if (s.variantOf !== undefined) {
      if (!ids.has(s.variantOf) || s.variantOf === s.id || !thText(s.changes)) {
        delete s.variantOf;
        delete s.changes;
        note(`${label}: variantOf 引用失效/缺 changes，已移除变体声明（按独立资产出图）`);
      }
    }

    // ⑧ 道具专属：scale 枚举 + prompt/sheet 尺度短语 + 白底版面指令
    if (isProp) {
      const cn = normalizeScale(s.scale, `${img.prompt || ''} ${img.sheet || ''}`);
      if (s.scale !== cn) { s.scale = cn; note(`${label}: scale 归一成「${cn}」`); }
      const phrase = PROP_SCALES[cn];
      if (typeof img.prompt !== 'string' || !img.prompt.trim()) {
        // 根据题材选择兜底模板（修复：不再硬编码仙侠风格）
        const propStyle = doc._genreStyle || 'modern';
        const fallbackPrompt = propStyle === 'xianxia'
          ? `Chinese xianxia prop, ${phrase}, ${WHITE_BG_TEXT}, no people, no hands`
          : `modern realistic prop photography, ${phrase}, ${WHITE_BG_TEXT}, no people, no hands`;
        img.prompt = fallbackPrompt;
        note(`${label}: image.prompt 补英文兜底 (${propStyle})`);
      }
      if (typeof img.sheet !== 'string' || !img.sheet.trim()) {
        img.sheet = propSheet(id, img.prompt, phrase);
        note(`${label}: image.sheet 补英文白底版面指令`);
      }
      for (const f of ['prompt', 'sheet']) {
        if (!img[f].toLowerCase().includes(phrase)) {
          img[f] = appendPhrase(img[f], phrase);
          note(`${label}: image.${f} 补「${phrase}」`);
        }
      }
      if (!/white background/i.test(img.sheet)) {
        img.sheet = appendPhrase(img.sheet, WHITE_BG_TEXT);
        note(`${label}: image.sheet 补「${WHITE_BG_TEXT}」`);
      }
    } else {
      // 场景 image.prompt 兜底（与道具分支 ⑧ 对等）：③a LLM 逐场景填充偶发返回
      // 半截 JSON——summary/anchors/lighting 都在、唯独 image.prompt 缺失
      // （run-f77009e1 的 S04 周成审讯室实测两次）→ ③b 遇空提示词静默跳过、
      // 场景图永久缺失，⑧ 关键帧失去场景参考锚、同场景跨镜头不一致。
      // 确定性合成：已有英文 lighting[].prompt + 通用场景语汇，不靠 LLM；
      // 已有 prompt 恒等不动（幂等，第二次跑 changes 为空）。
      if (typeof img.prompt !== 'string' || !img.prompt.trim()) {
        const lp = (Array.isArray(s.lighting) ? s.lighting : [])
          .map((l) => (l && typeof l === 'object' ? String(l.prompt || '') : ''))
          .filter((t) => t.trim()).join('; ');
        // 根据题材选择场景兜底模板
        const envStyle = doc._genreStyle || 'modern';
        const fallbackEnv = envStyle === 'xianxia'
          ? 'Chinese period drama environment design, consistent architecture, empty scene, cinematic atmosphere'
          : 'realistic modern environment concept art, consistent architecture, empty scene, cinematic atmosphere';
        const base = `Chinese period drama environment design, architecture, interior set dressing and materials consistent across views, empty scene, cinematic atmosphere${lp ? `, ${lp}` : ''}`;
        img.prompt = stripCJK(
          base,
          fallbackEnv,
        ).trim();
        note(`${label}: image.prompt 补英文兜底（场景，${envStyle}）`);
      }
      if (typeof img.sheet !== 'string' || !img.sheet.trim()) {
        img.sheet = sceneSheet(id, img.prompt || '');
        note(`${label}: image.sheet 补英文环境版面指令`);
      }
    }

    if (!thText(s.summary)) { s.summary = '（自动补登，待美术细化）'; note(`${label}: summary 补占位`); }

    // ⑨ 角色名不得进机器字段（给了 cast 才查）
    for (const f of ['prompt', 'sheet']) {
      if (typeof img[f] === 'string' && names.some((n) => img[f].includes(n))) {
        img[f] = stripNames(img[f]);
        note(`${label}: image.${f} 移除角色名`);
      }
    }
    for (const key of ['lighting', 'states']) {
      if (!Array.isArray(s[key])) continue;
      s[key] = s[key].map((v, i) => {
        if (!v || typeof v !== 'object' || typeof v.prompt !== 'string'
          || !names.some((n) => v.prompt.includes(n))) return v;
        note(`${label}: ${key}[${i}].prompt 移除角色名`);
        return { ...v, prompt: stripNames(v.prompt) };
      });
    }
  }

  return { doc, changes, gates: gateReport(doc, castNames) };
}

/* ------------------------------------------------------------------ */
/* validate                                                            */
/* ------------------------------------------------------------------ */

export function validateArt(doc, castNames = null) {
  const problems = [];
  const p = (msg) => problems.push(msg);
  if (!doc || typeof doc !== 'object') return ['art.json 不是对象'];

  if (!thText(doc.source)) p('缺少 source（剧名/书名）');

  const scenes = doc.scenes;
  if (!Array.isArray(scenes) || scenes.length === 0) {
    p('scenes 为空');
    return problems;
  }

  // 道具（可选块）：给了就逐件查结构
  for (const pr of doc.props ?? []) {
    const label = pr?.name ?? pr?.id ?? '(无名)';
    if (!/^P\d{2,}$/.test(pr?.id ?? '')) p(`[${label}] 道具 id 必须是 P01 这种格式`);
    if (!thText(pr?.name)) p(`[${pr?.id}] 道具缺 name`);
    if (!thText(pr?.summary)) p(`[${label}] 缺 summary（戏剧功能：这件道具承载什么剧情）`);
    for (const a of pr?.anchors ?? []) {
      if (!thText(a?.name) || !thText(a?.desc)) p(`[${label}] 锚点缺 name 或 desc`);
    }
    for (const st of pr?.states ?? []) {
      if (!thText(st?.state)) p(`[${label}] 状态缺 state（合上/打开……）`);
      if (!thText(st?.prompt)) p(`[${label}] 状态「${st?.state ?? '?'}」缺 prompt（英文）`);
    }
    const img = pr?.image;
    if (!img || typeof img !== 'object') {
      p(`[${label}] 缺 image`);
    } else {
      for (const f of ['prompt', 'negativePrompt', 'sheet']) {
        if (!thText(img[f])) p(`[${label}] image.${f} 缺失或为空`);
      }
      if (!Array.isArray(img.tags)) p(`[${label}] image.tags 必须是数组`);
    }
    for (const sid of pr?.relatedScenes ?? []) {
      if (!scenes.some((sc) => sc?.id === sid)) p(`[${label}] relatedScenes 里的 ${sid} 不存在`);
    }
    if (pr?.usage !== undefined) {
      if (!Array.isArray(pr.usage?.episodes)) p(`[${label}] usage.episodes 必须是数组`);
      if (!Array.isArray(pr.usage?.beats)) p(`[${label}] usage.beats 必须是数组`);
    }
  }
  {
    const seenP = new Set();
    for (const pr of doc.props ?? []) {
      if (seenP.has(pr?.id)) p(`道具 id ${pr.id} 重复`);
      seenP.add(pr?.id);
    }
  }

  const seen = new Set();
  for (const s of scenes) {
    const label = s?.name ?? s?.id ?? '(无名)';
    if (!/^S\d{2,}$/.test(s?.id ?? '')) p(`[${label}] 场景 id 必须是 S01 这种格式`);
    if (seen.has(s?.id)) p(`场景 id ${s.id} 重复`);
    seen.add(s?.id);
    if (!thText(s?.name)) p(`[${s?.id}] 缺 name`);
    if (typeof s?.primary !== 'boolean') p(`[${label}] 缺 primary（是不是主场景）`);
    if (!thText(s?.summary)) p(`[${label}] 缺 summary（设计意图：这个空间讲什么故事）`);

    for (const a of s?.anchors ?? []) {
      if (!thText(a?.name) || !thText(a?.desc)) p(`[${label}] 锚点缺 name 或 desc`);
    }
    for (const l of s?.lighting ?? []) {
      if (!thText(l?.state)) p(`[${label}] 光照状态缺 state（晨雾/夜戏/黄昏……）`);
      if (!thText(l?.prompt)) p(`[${label}] 光照「${l?.state ?? '?'}」缺 prompt（英文）`);
    }

    const img = s?.image;
    if (!img || typeof img !== 'object') {
      p(`[${label}] 缺 image`);
    } else {
      for (const f of ['prompt', 'negativePrompt', 'sheet']) {
        if (!thText(img[f])) p(`[${label}] image.${f} 缺失或为空`);
      }
      if (!Array.isArray(img.tags)) p(`[${label}] image.tags 必须是数组`);
    }

    if (s?.usage !== undefined) {
      if (!Array.isArray(s.usage?.episodes)) p(`[${label}] usage.episodes 必须是数组`);
      if (!Array.isArray(s.usage?.beats)) p(`[${label}] usage.beats 必须是数组`);
    }
  }

  // 质量门失败并入违规列表
  for (const g of gateReport(doc, castNames)) {
    if (!g.ok) p(`质量门未过：${g.label}${g.detail ? `（${g.detail}）` : ''}`);
  }

  return problems;
}

/** 从 cast.json 提取名字 + 别名，给「提示词不含角色名」那道门用。 */
export function castNamesOf(cast) {
  const chars = Array.isArray(cast) ? cast : (cast?.characters ?? []);
  const names = [];
  for (const c of chars) {
    if (thText(c?.name)) names.push(c.name.trim());
    for (const a of c?.aliases ?? []) if (thText(a)) names.push(a.trim());
  }
  return [...new Set(names)];
}

/* ------------------------------------------------------------------ */
/* render — 界面文案                                                    */
/* ------------------------------------------------------------------ */
/*
 * 内置 zh / en 两套，全部收在这张表里；zh 是基准，en 术语与 README.en.md 对齐。
 * 只有报告界面走这张表——质量门文案、CLI 输出、art.json 里的数据都不在此列。
 */

/* 门标签与「跳过」提示的英文映射：质量门面板是报告的一部分，出英文报告时
 * 这里做展示层翻译——gateReport 的逻辑与中文诊断文案一行不动（CLI 仍是中文）。
 * 动态阈值由门自己算，映射里只写固定语义；未命中的 id 回落到原标签。 */
const GATE_LABELS_EN = {
  'anchors': 'Consistency anchors, {0}–{1} per asset',
  'lighting': 'At least one lighting state, written out as a prompt',
  'no-people': 'No people in plates: negatives ban people (scenes and props)',
  'english': 'All image prompts in English',
  'no-names': 'Prompts carry no character names',
  'variants': 'Variant references complete (variantOf exists and carries changes)',
  'prop-states': 'At least one prop state, written out as a prompt',
  'prop-scale': 'Prop scale reference written into the prompt',
  'prop-hands': 'No hands in prop plates: negatives ban hands',
  'prop-white': 'Prop sheets on pure white background, cut-out ready',
};
const GATE_SKIPS_EN = {
    '未提供 outline.json，本门跳过（视为通过）': 'outline.json not provided — gate skipped (treated as passing)',
    '未提供 art.json，本门跳过（视为通过）': 'art.json not provided — gate skipped (treated as passing)',
    '未提供 script.json，本门跳过（视为通过）': 'script.json not provided — gate skipped (treated as passing)',
    '未提供 outline/cast，本门跳过（视为通过）': 'outline/cast not provided — gate skipped (treated as passing)',
    '未提供 cast.json，本门跳过（视为通过）': 'cast.json not provided — gate skipped (treated as passing)',
    '未提供 cast.json，本门未检查（不计入通过）': 'cast.json not provided — gate NOT checked (does not count as passing)',
};
/** 报告里的门文案：英文界面取映射，未命中或中文界面回落原文。 */
const gateText = (g, lang) => {
  if (lang !== 'en') return { label: g.label, detail: g.detail };
  const en = GATE_LABELS_EN[g.id];
  // 阈值仍由门自己算：把中文标签里出现的数字按序填进 {0} {1}
  const nums = String(g.label).match(/\d+(?:\.\d+)?/g) ?? [];
  const label = en ? en.replace(/\{(\d)\}/g, (m, i) => nums[Number(i)] ?? m) : g.label;
  return { label, detail: GATE_SKIPS_EN[g.detail] ?? g.detail };
};

const I18N = {
  zh: {
    langCode: 'zh',
    kicker: '美术设定集',
    docTitle: (s) => `${s} · 美术设定集`,
    exportJson: '导出 JSON',
    gates: '质量门',
    gatesPass: '全部通过',
    gatesFail: (n) => `${n} 项未过`,
    gatePill: (okN, total) => `质量门 ${okN} / ${total}`,
    kpi: {
      scenes: '场景', scenesSub: (p2, v) => `主场景 ${p2}${v ? ` · 变体 ${v}` : ''}`,
      propsK: '叙事道具', propsSub: (st) => `${st} 个状态变体`,
      anchors: '一致性锚点', anchorsSub: '生成镜头的核对表（场景 + 道具）',
      lighting: '光照状态', lightingSub: '换时段 = 重新生成',
    },
    secList: '场景清单',
    secCards: '场景设定卡',
    secPropList: '道具清单',
    secPropCards: '道具设定卡',
    secGates: '质量门',
    propListCols: ['ID', '道具', '尺度', '状态', '关联场景', '出现集', '锚点'],
    statesTitle: '状态变体',
    scaleLabel: '尺度',
    relatedScenesLabel: '关联场景',
    carriedByLabel: '关联角色',
    propSheetCaption: '主视角＋底部与右侧细节条 · 纯白背景',
    listCols: ['ID', '场景', '类型', '出现集', '锚点', '光照', '变体'],
    primaryScene: '主场景', onceScene: '一次性', variantScene: '变体',
    anchorsTitle: '一致性锚点',
    anchorsHint: '每次生成都必须出现的特征——认场景靠它，QC 也靠它',
    lightingTitle: '光照与时段',
    usageTitle: '出现集',
    beatsTitle: '承载爽点',
    variantTitle: '变体来源',
    variantChanges: '改动',
    promptsTitle: '出图提示词包',
    promptMaster: '主视角 EN',
    promptNegative: '反向提示词',
    promptSheet: '设定图 EN',
    copy: '复制', copied: '已复制', copyFailed: '复制失败', copyJson: '复制整个场景 JSON',
    noImage: '尚未出图',
    noImageHint: '用下方提示词生成',
    zoomImage: '放大查看',
    closeImage: '关闭',
    sheetCaption: '主视角＋底部与右侧细节条',
    none: '—',
    listSep: '、',
    pairSep: '　',
    colon: '：',
    colophon: '设定与提示词由模型依据大纲/原文生成，质量门由脚本确定性检查。参考图一律无人——人是另一层资产；道具参考图另加无手、纯白背景。',
  },
  en: {
    langCode: 'en',
    kicker: 'Art Bible',
    docTitle: (s) => `${s} · Art Bible`,
    exportJson: 'Export JSON',
    gates: 'Quality gates',
    gatesPass: 'All passed',
    gatesFail: (n) => `${n} gate${n === 1 ? '' : 's'} failed`,
    gatePill: (okN, total) => `Quality gates ${okN} / ${total}`,
    kpi: {
      scenes: 'Scenes', scenesSub: (p2, v) => `${p2} primary${v ? ` · ${v} variant${v === 1 ? '' : 's'}` : ''}`,
      propsK: 'Narrative props', propsSub: (st) => `${st} state variant${st === 1 ? '' : 's'}`,
      anchors: 'Consistency anchors', anchorsSub: 'The checklist for generated shots (scenes + props)',
      lighting: 'Lighting states', lightingSub: 'A time-of-day change is a regeneration',
    },
    secList: 'Scene list',
    secCards: 'Scene sheets',
    secPropList: 'Prop list',
    secPropCards: 'Prop sheets',
    secGates: 'Quality gates',
    propListCols: ['ID', 'Prop', 'Scale', 'States', 'Related scenes', 'Episodes', 'Anchors'],
    statesTitle: 'Prop states',
    scaleLabel: 'Scale',
    relatedScenesLabel: 'Related scenes',
    carriedByLabel: 'Carried by',
    propSheetCaption: 'Master view + bottom & right detail strips · pure white background',
    listCols: ['ID', 'Scene', 'Type', 'Episodes', 'Anchors', 'Lighting', 'Variant'],
    primaryScene: 'Primary', onceScene: 'One-off', variantScene: 'Variant',
    anchorsTitle: 'Consistency anchors',
    anchorsHint: 'Features that must appear in every generation — viewers recognize the place by them, and QC checks against them',
    lightingTitle: 'Lighting states',
    usageTitle: 'Episodes',
    beatsTitle: 'Beats',
    variantTitle: 'Variant of',
    variantChanges: 'Changes',
    promptsTitle: 'Prompt pack',
    promptMaster: 'Master view (EN)',
    promptNegative: 'Negative prompt',
    promptSheet: 'Sheet (EN)',
    copy: 'Copy', copied: 'Copied', copyFailed: 'Copy failed', copyJson: 'Copy full JSON',
    noImage: 'no image yet',
    noImageHint: 'generate with the prompts below',
    zoomImage: 'Click to zoom',
    closeImage: 'Close',
    sheetCaption: 'Master view + bottom & right detail strips',
    none: '—',
    listSep: ', ',
    pairSep: ' · ',
    colon: ': ',
    colophon: 'Designs and prompts are model-generated from the outline/source text; quality gates are checked deterministically by the script. Reference images never contain people — characters are a separate asset layer; prop plates additionally ban hands and sit on a pure white background.',
  },
};

const tOf = (lang) => {
  if (lang && !I18N[lang]) throw new Error('报告界面语言目前内置 zh / en');
  return I18N[lang ?? 'zh'];
};

/* ------------------------------------------------------------------ */
/* render — markdown                                                   */
/* ------------------------------------------------------------------ */

const esc = (s) =>
  String(s ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');

const mdRow = (cells) => `| ${cells.map((c) => String(c ?? '').replace(/\|/g, '\\|')).join(' | ')} |`;
const mdHead = (cols) => [mdRow(cols), mdRow(cols.map(() => '---'))].join('\n');

export function renderMarkdown(doc, lang = null) {
  const t = tOf(lang ?? doc?.lang);
  const props = doc.props ?? [];
  const out = [`# ${t.docTitle(doc.source)}`, ''];

  out.push(`## ${t.secList}`, '', mdHead(t.listCols));
  for (const s of doc.scenes) {
    const type = s.variantOf ? `${t.variantScene} ← ${s.variantOf}` : s.primary ? t.primaryScene : t.onceScene;
    out.push(mdRow([
      s.id, s.name, type, s.usage?.episodes?.join(t.listSep) ?? t.none,
      (s.anchors ?? []).length, (s.lighting ?? []).map((l) => l.state).join(t.listSep),
      s.changes ?? t.none,
    ]));
  }
  out.push('');

  for (const s of doc.scenes) {
    out.push('---', '', `## ${s.id} ${s.name}`, '', s.summary, '');
    if (s.sheetImage) out.push(`![${s.name} ${t.sheetCaption}](${s.sheetImage})`, '');
    out.push(`### ${t.anchorsTitle}`, '');
    s.anchors.forEach((a, i) => out.push(`${i + 1}. **${a.name}** — ${a.desc}`));
    out.push('', `### ${t.lightingTitle}`, '');
    for (const l of s.lighting) out.push(`- **${l.state}**${t.colon}\`${l.prompt}\``);
    out.push('');
    if (s.variantOf) out.push(`> ${t.variantTitle}${t.colon}${s.variantOf}${t.pairSep}${t.variantChanges}${t.colon}${s.changes}`, '');
    out.push(`### ${t.promptsTitle}`, '');
    out.push(`**${t.promptMaster}**`, '', '```text', s.image?.prompt ?? '', '```', '');
    out.push(`**${t.promptNegative}**`, '', '```text', s.image?.negativePrompt ?? '', '```', '');
    out.push(`**${t.promptSheet}**`, '', '```text', s.image?.sheet ?? '', '```', '');
    if (s.image.tags?.length) out.push(`\`${s.image.tags.join('`, `')}\``, '');
  }

  if (props.length) {
    out.push('---', '', `## ${t.secPropList}`, '', mdHead(t.propListCols));
    for (const pr of props) {
      out.push(mdRow([
        pr.id, pr.name, pr.scale, (pr.states ?? []).map((st) => st.state).join(t.listSep),
        (pr.relatedScenes ?? []).join(t.listSep) || t.none,
        pr.usage?.episodes?.join(t.listSep) ?? t.none, (pr.anchors ?? []).length,
      ]));
    }
    out.push('');
    for (const pr of props) {
      out.push('---', '', `## ${pr.id} ${pr.name}`, '', pr.summary, '');
      if (pr.sheetImage) out.push(`![${pr.name} ${t.propSheetCaption}](${pr.sheetImage})`, '');
      out.push(`### ${t.anchorsTitle}`, '');
      pr.anchors.forEach((a, i) => out.push(`${i + 1}. **${a.name}** — ${a.desc}`));
      out.push('', `### ${t.statesTitle}`, '');
      for (const st of pr.states ?? []) out.push(`- **${st.state}**${t.colon}\`${st.prompt}\``);
      out.push('');
      out.push(`### ${t.promptsTitle}`, '');
      out.push(`**${t.promptMaster}**`, '', '```text', pr.image?.prompt ?? '', '```', '');
      out.push(`**${t.promptNegative}**`, '', '```text', pr.image?.negativePrompt ?? '', '```', '');
      out.push(`**${t.promptSheet}**`, '', '```text', pr.image?.sheet ?? '', '```', '');
    }
  }

  return out.join('\n');
}

/* ------------------------------------------------------------------ */
/* render — html                                                       */
/* ------------------------------------------------------------------ */
/*
 * 与另外两份报告同一套视觉语言：冷灰印张 + 铁锈红印记，1600 宽，
 * 全部平铺可 Cmd+F，零外部依赖。设计约定见 references/report-style.md。
 */

function embedDoc(doc) {
  return JSON.stringify(doc).replace(/</g, '\\u003c');
}

export function renderHtml(doc, lang = null, castNames = null) {
  const code = lang ?? doc?.lang ?? 'zh';
  const t = tOf(code);
  const gates = gateReport(doc, castNames);
  const failed = gates.filter((g) => !g.ok);
  // 「未检」的门不计入通过数，也不混进分母；徽章单独标出来，避免假通过
  const skippedN = gates.filter((g) => g.skipped).length;
  const checkedN = gates.length - skippedN;
  const passN = gates.filter((g) => g.ok && !g.skipped).length;
  const pillExtra = skippedN ? ` · 未检 ${skippedN}` : '';
  const scenes = doc.scenes;
  const props = doc.props ?? [];
  const primaryN = scenes.filter((s) => s.primary).length;
  const variantN = scenes.filter((s) => s.variantOf).length;
  const anchorN = [...scenes, ...props].reduce((n, s) => n + (s.anchors ?? []).length, 0);
  const lightN = scenes.reduce((n, s) => n + (s.lighting ?? []).length, 0);
  const stateN = props.reduce((n, pr) => n + (pr.states ?? []).length, 0);

  const table = (cols, rows) =>
    `<table><thead><tr>${cols.map((c) => `<th>${esc(c)}</th>`).join('')}</tr></thead>
<tbody>${rows.map((r) => `<tr>${r.map((c) => `<td>${c}</td>`).join('')}</tr>`).join('\n')}</tbody></table>`;

  const promptRow = (label, value) =>
    !value
      ? ''
      : `<details class="pr">
  <summary><span>${esc(label)}</span><button class="copy" data-copy="${esc(value)}">${esc(t.copy)}</button></summary>
  <p>${esc(value)}</p>
</details>`;

  const listRows = scenes.map((s) => [
    esc(s.id), esc(s.name),
    esc(s.variantOf ? `${t.variantScene} ← ${s.variantOf}` : s.primary ? t.primaryScene : t.onceScene),
    esc(s.usage?.episodes?.join(t.listSep) ?? t.none),
    String((s.anchors ?? []).length),
    esc((s.lighting ?? []).map((l) => l.state).join(t.listSep)),
    esc(s.changes ?? t.none),
  ]);

  const propListRows = props.map((pr) => [
    esc(pr.id), esc(pr.name), esc(pr.scale), esc((pr.states ?? []).map((st) => st.state).join(t.listSep)),
    esc((pr.relatedScenes ?? []).join(t.listSep) || t.none),
    esc(pr.usage?.episodes?.join(t.listSep) ?? t.none), String((pr.anchors ?? []).length),
  ]);

  const propCards = props
    .map((pr) => {
      const plate = pr.sheetImage
        ? `<figure class="plate">
  <button class="zoom" data-src="${esc(pr.sheetImage)}" aria-label="${esc(t.zoomImage)}">
    <img src="${esc(pr.sheetImage)}" alt="${esc(pr.name)} ${esc(t.propSheetCaption)}" loading="lazy">
  </button>
  <figcaption>${esc(t.propSheetCaption)}</figcaption>
</figure>`
        : `<div class="plate plate-empty"><span>${esc(pr.name)} · ${esc(t.noImage)}<br><em>${esc(t.noImageHint)}</em></span></div>`;
      return `<article class="scene" id="pr-${slug(pr.id)}">
  <header class="sc-h">
    <span class="sc-id">${esc(pr.id)}</span>
    <h3>${esc(pr.name)}</h3>
    <span class="badge">${esc(pr.scale)}</span>
    ${pr.usage?.episodes?.length ? `<span class="sc-use">${esc(t.usageTitle)} ${esc(pr.usage.episodes.join(t.listSep))}${pr.usage.beats?.length ? `${esc(t.pairSep)}${esc(t.beatsTitle)} ${esc(pr.usage.beats.join(' · '))}` : ''}</span>` : ''}
  </header>
  <p class="sc-sum">${esc(pr.summary)}</p>
  ${plate}
  ${(pr.relatedScenes ?? []).length || pr.carriedBy ? `<p class="variant">${(pr.relatedScenes ?? []).length ? `${esc(t.relatedScenesLabel)}${esc(t.colon)}<b>${esc(pr.relatedScenes.join(t.listSep))}</b>` : ''}${pr.carriedBy ? `${esc(t.pairSep)}${esc(t.carriedByLabel)}${esc(t.colon)}${esc([].concat(pr.carriedBy).join(t.listSep))}` : ''}</p>` : ''}
  <section class="blk">
    <h4>${esc(t.anchorsTitle)}<small>${esc(t.anchorsHint)}</small></h4>
    <ol class="anchors">${(pr.anchors ?? []).map((a) => `<li><b>${esc(a.name)}</b><span>${esc(a.desc)}</span></li>`).join('')}</ol>
  </section>
  <section class="blk">
    <h4>${esc(t.statesTitle)}</h4>
    <div class="lights">${(pr.states ?? []).map((st) => `<div class="light"><i>${esc(st.state)}</i><span class="mono">${esc(st.prompt)}</span><button class="copy mini" data-copy="${esc(st.prompt)}">${esc(t.copy)}</button></div>`).join('')}</div>
  </section>
  <div class="pgroup">
    ${promptRow(t.promptMaster, pr.image?.prompt)}
    ${promptRow(t.promptSheet, pr.image?.sheet)}
    ${promptRow(t.promptNegative, pr.image?.negativePrompt)}
    <div class="pgroup-f"><button class="copy wide" data-copy="${esc(JSON.stringify(pr, null, 2))}">${esc(t.copyJson)}</button></div>
  </div>
</article>`;
    })
    .join('\n');

  const cards = scenes
    .map((s) => {
      const plate = s.sheetImage
        ? `<figure class="plate">
  <button class="zoom" data-src="${esc(s.sheetImage)}" aria-label="${esc(t.zoomImage)}">
    <img src="${esc(s.sheetImage)}" alt="${esc(s.name)} ${esc(t.sheetCaption)}" loading="lazy">
  </button>
  <figcaption>${esc(t.sheetCaption)}</figcaption>
</figure>`
        : `<div class="plate plate-empty"><span>${esc(s.name)} · ${esc(t.noImage)}<br><em>${esc(t.noImageHint)}</em></span></div>`;
      return `<article class="scene" id="sc-${slug(s.id)}">
  <header class="sc-h">
    <span class="sc-id">${esc(s.id)}</span>
    <h3>${esc(s.name)}</h3>
    <span class="badge${s.primary ? '' : ' once'}">${esc(s.variantOf ? t.variantScene : s.primary ? t.primaryScene : t.onceScene)}</span>
    ${s.usage?.episodes?.length ? `<span class="sc-use">${esc(t.usageTitle)} ${esc(s.usage.episodes.join(t.listSep))}${s.usage.beats?.length ? `${esc(t.pairSep)}${esc(t.beatsTitle)} ${esc(s.usage.beats.join(' · '))}` : ''}</span>` : ''}
  </header>
  <p class="sc-sum">${esc(s.summary)}</p>
  ${plate}
  ${s.variantOf ? `<p class="variant">${esc(t.variantTitle)}${esc(t.colon)}<b>${esc(s.variantOf)}</b>${esc(t.pairSep)}${esc(t.variantChanges)}${esc(t.colon)}${esc(s.changes)}</p>` : ''}
  <section class="blk">
    <h4>${esc(t.anchorsTitle)}<small>${esc(t.anchorsHint)}</small></h4>
    <ol class="anchors">${(s.anchors ?? []).map((a) => `<li><b>${esc(a.name)}</b><span>${esc(a.desc)}</span></li>`).join('')}</ol>
  </section>
  <section class="blk">
    <h4>${esc(t.lightingTitle)}</h4>
    <div class="lights">${(s.lighting ?? []).map((l) => `<div class="light"><i>${esc(l.state)}</i><span class="mono">${esc(l.prompt)}</span><button class="copy mini" data-copy="${esc(l.prompt)}">${esc(t.copy)}</button></div>`).join('')}</div>
  </section>
  <div class="pgroup">
    ${promptRow(t.promptMaster, s.image.prompt)}
    ${promptRow(t.promptSheet, s.image.sheet)}
    ${promptRow(t.promptNegative, s.image.negativePrompt)}
    <div class="pgroup-f"><button class="copy wide" data-copy="${esc(JSON.stringify(s, null, 2))}">${esc(t.copyJson)}</button></div>
  </div>
</article>`;
    })
    .join('\n');

  const gateList = `<ul class="gate">
  ${gates
    .map(
      (g) => `<li class="${g.skipped ? 'skip' : g.ok ? 'ok' : 'bad'}"><span class="m">${g.skipped ? '⊘' : g.ok ? '✓' : '✗'}</span><span>${esc(gateText(g, t.langCode).label)}${
        (!g.ok || g.skipped) && g.detail ? `<small>${esc(g.detail)}</small>` : ''
      }</span></li>`,
    )
    .join('\n  ')}
</ul>`;

  return `<!doctype html>
<html lang="${code}"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>${esc(t.docTitle(doc.source))}</title>
<style>
:root{
  --paper:#eceded; --panel:#f5f6f5; --side:#e4e6e3; --ink:#191d21; --ink-2:#5b636a; --ink-3:#8c9298;
  --rule:#d2d5d0; --rule-2:#c2c6bf; --seal:#8a3324; --seal-2:#c56a4e; --seal-soft:#8a332412; --ok:#3d6b4f;
  --serif:"Songti SC","STSong","Source Han Serif SC","Noto Serif CJK SC",Georgia,serif;
  --sans:"PingFang SC","Hiragino Sans GB","Microsoft YaHei",system-ui,-apple-system,sans-serif;
  --mono:ui-monospace,"SF Mono",Menlo,Consolas,monospace;
}
*{box-sizing:border-box}
body{margin:0;background:var(--paper);color:var(--ink);font:14px/1.7 var(--sans);-webkit-font-smoothing:antialiased}
.page{max-width:1600px;margin:0 auto;padding:24px 32px 90px}
h1,h2,h3,h4{margin:0;font-weight:400}

.hd{display:flex;align-items:baseline;gap:14px;flex-wrap:wrap;border-bottom:2px solid var(--ink);padding-bottom:12px}
.hd h1{font:400 28px/1.1 var(--serif);letter-spacing:.06em}
.hd .sub{font-size:13px;color:var(--ink-2)}
.hd .right{margin-left:auto;display:flex;align-items:center;gap:10px}
.gatepill{display:inline-flex;align-items:center;gap:6px;font:500 12px/1 var(--sans);border-radius:99px;padding:6px 12px}
.gatepill.pass{color:var(--ok);border:1px solid var(--ok)}
.gatepill.fail{color:var(--seal);border:1px solid var(--seal);background:var(--seal-soft)}
.expo{font:500 11px/1 var(--sans);color:var(--ink-2);background:var(--panel);
  border:1px solid var(--rule-2);border-radius:2px;padding:7px 11px;cursor:pointer;transition:.15s}
.expo:hover{border-color:var(--seal);color:var(--seal)}
.expo:focus-visible{outline:2px solid var(--seal);outline-offset:2px}

.kpis{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:18px 0 6px}
@media(max-width:900px){.kpis{grid-template-columns:repeat(2,1fr)}}
.kpi{background:var(--panel);border:1px solid var(--rule);border-radius:2px;padding:11px 14px 9px}
.kpi .l{font:500 10px/1 var(--sans);letter-spacing:.18em;color:var(--ink-3)}
.kpi .v{font:400 28px/1.15 var(--serif);margin-top:5px}
.kpi .d{font-size:11px;color:var(--ink-2);margin-top:1px}
.kpi.accent{border-top:2px solid var(--seal)}
.galert{margin:14px 0 0;border:1px solid var(--seal);background:var(--seal-soft);border-radius:2px;
  padding:10px 14px;font-size:13px}
.galert b{color:var(--seal)}
.galert span{display:block;font-size:12px;color:var(--ink-2)}

section.top-sec{margin-top:34px}
.sec-h{display:flex;align-items:baseline;gap:12px;border-bottom:1px solid var(--rule-2);padding-bottom:8px;margin-bottom:16px}
.sec-h .no{font:500 12px/1 var(--mono);color:var(--seal)}
.sec-h h2{font:400 20px/1.2 var(--serif);letter-spacing:.05em}
.sec-h .note{margin-left:auto;font-size:12px;color:var(--ink-3)}

table{width:100%;border-collapse:collapse;background:var(--panel);border:1px solid var(--rule);font-size:13px}
th,td{padding:8px 12px;border-bottom:1px solid var(--rule);text-align:left;vertical-align:top}
th{font:500 11px/1 var(--sans);letter-spacing:.1em;color:var(--ink-3);background:var(--side)}
tr:last-child td{border-bottom:0}
td:first-child{font-family:var(--mono);font-size:12px;color:var(--ink-2);white-space:nowrap}
.mono{font:400 11.5px/1.7 var(--mono);color:var(--ink-2);word-break:break-word}

/* 场景设定卡：一排两张（方便截图宣传），卡内纵排、设定图占满卡宽 */
.cards{display:grid;grid-template-columns:1fr 1fr;gap:18px;align-items:start}
@media(max-width:1100px){.cards{grid-template-columns:1fr}}
.scene{background:var(--panel);border:1px solid var(--rule);border-radius:2px;padding:18px 20px}
.sc-h{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap;border-bottom:1px solid var(--rule-2);padding-bottom:10px}
.sc-id{font:500 12px/1 var(--mono);color:var(--seal)}
.sc-h h3{font:400 20px/1.2 var(--serif);letter-spacing:.04em}
.badge{font:500 10.5px/1 var(--sans);padding:2px 8px;border-radius:99px;border:1px solid var(--seal);color:var(--seal)}
.badge.once{border-color:var(--seal-2);color:var(--seal-2)}
.sc-use{margin-left:auto;font-size:12px;color:var(--ink-2)}
.sc-sum{margin:10px 0 12px;font:400 14.5px/1.9 var(--serif)}
.scene .blk{margin-top:16px}
.scene .pgroup{margin-top:16px}

.plate{margin:0;background:#fff;border:1px solid var(--rule-2);border-radius:2px;overflow:hidden}
.plate .zoom{display:block;width:100%;padding:0;border:0;background:none;cursor:zoom-in}
.plate .zoom:focus-visible{outline:2px solid var(--seal);outline-offset:-2px}
.plate img{display:block;width:100%;height:auto}
/* 图片弹层 */
.lightbox{position:fixed;inset:0;z-index:50;display:none;place-items:center;
  background:#191d21e6;padding:32px;cursor:zoom-out}
.lightbox.on{display:grid}
.lightbox img{max-width:100%;max-height:100%;background:#fff;border-radius:2px;
  box-shadow:0 8px 40px #0006}
.lightbox-x{position:absolute;top:18px;right:22px;font:500 13px/1 var(--sans);color:#fff;
  background:none;border:1px solid #fff6;border-radius:3px;padding:8px 12px;cursor:pointer}
.lightbox-x:hover{border-color:#fff}
.plate figcaption{font-size:11px;letter-spacing:.08em;color:var(--ink-3);padding:6px 10px;border-top:1px solid var(--rule)}
.plate-empty{display:grid;place-items:center;min-height:180px;text-align:center;
  border:1px dashed var(--rule-2);background:var(--paper);color:var(--ink-3);font-size:13px}
.plate-empty em{font-style:normal;font-size:12px;opacity:.8}
.variant{margin:10px 0 0;font-size:12.5px;color:var(--seal);background:var(--seal-soft);padding:7px 10px;border-radius:2px}
.variant b{font-family:var(--mono);font-weight:500}

.blk{margin-bottom:16px}
.blk h4{font:500 11px/1.6 var(--sans);letter-spacing:.18em;color:var(--seal);margin-bottom:8px}
.blk h4 small{display:block;letter-spacing:0;font-weight:400;color:var(--ink-3);font-size:11px}
.anchors{margin:0;padding:0 0 0 2px;list-style:none;counter-reset:an}
/* ::before 序号也是网格项，desc 必须显式钉在第二列，否则会掉进 22px 窄列一字一行 */
.anchors li{counter-increment:an;display:grid;grid-template-columns:22px minmax(0,1fr);column-gap:8px;
  padding:6px 0;border-top:1px solid var(--rule);font-size:13px}
.anchors li:first-child{border-top:0}
.anchors li::before{content:counter(an,decimal-leading-zero);grid-column:1;grid-row:1;
  font:500 11px/1.9 var(--mono);color:var(--seal)}
.anchors b{grid-column:2;font-weight:500}
.anchors span{grid-column:2;display:block;font-size:12px;color:var(--ink-2)}
.lights{display:flex;flex-direction:column;gap:6px}
.light{display:flex;align-items:baseline;gap:10px;background:var(--paper);border:1px solid var(--rule);
  border-radius:2px;padding:7px 10px}
.light i{flex:none;font-style:normal;font:500 12px/1.6 var(--sans);color:var(--ink)}
.light .mono{flex:1;min-width:0}

.pgroup{border:1px solid var(--rule);border-radius:2px;background:var(--paper);padding:4px 12px 8px;margin-top:12px}
.pr{border-bottom:1px solid var(--rule)}
.pgroup .pr:last-of-type{border-bottom:0}
.pr summary{display:flex;align-items:center;gap:10px;padding:10px 0;cursor:pointer;list-style:none;
  font:500 12px/1 var(--sans);letter-spacing:.04em}
.pr summary::-webkit-details-marker{display:none}
.pr summary::before{content:"▸";color:var(--seal);font-size:11px;transition:transform .15s}
.pr[open] summary::before{transform:rotate(90deg)}
.pr summary span{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.pr p{margin:0 0 10px;padding:10px 12px;background:var(--panel);border:1px solid var(--rule);
  border-radius:2px;font:400 12px/1.75 var(--mono);white-space:pre-wrap;word-break:break-word}
.pgroup-f{padding:10px 0 4px}
.copy{flex:none;font:500 11px/1 var(--sans);color:var(--ink-2);background:var(--panel);
  border:1px solid var(--rule-2);border-radius:2px;padding:4px 10px;cursor:pointer;transition:.15s}
.copy:hover{border-color:var(--seal);color:var(--seal)}
.copy:focus-visible{outline:2px solid var(--seal);outline-offset:2px}
.copy[data-done]{border-color:var(--seal);color:var(--seal)}
.copy.wide{width:100%;padding:9px}
.copy.mini{padding:2px 7px;font-size:10.5px}

.gate{list-style:none;margin:0;padding:0;display:grid;grid-template-columns:1fr 1fr;gap:2px 28px}
@media(max-width:900px){.gate{grid-template-columns:1fr}}
.gate li{display:flex;gap:8px;padding:5px 0;font-size:12.5px;line-height:1.55}
.gate .m{flex:none;font-weight:700}
.gate li.ok .m{color:var(--ok)}
.gate li.skip .m{color:var(--ink-3)}
.gate li.skip{opacity:.8}
.gate li.bad .m{color:var(--seal)}
.gate li.bad{background:var(--seal-soft);border-radius:2px;padding-left:6px}
.gate small{display:block;color:var(--ink-3)}
.gsum{margin:10px 0 0;font-size:12px;color:var(--ink-2)}
.gsum b{color:var(--seal)}

.foot{margin-top:40px;font-size:11px;color:var(--ink-3);border-top:1px solid var(--rule);padding-top:14px}
@media(prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}
@media print{
  .expo,.copy{display:none!important}
  .pr p{display:block!important}
  .pr summary::before{content:""}
  .page{max-width:none;padding:0}
  section.top-sec,.scene{page-break-inside:avoid}
  body{background:#fff}
}
</style></head><body>
<div class="page">

<header class="hd">
  <h1>${esc(doc.source)}</h1>
  <span class="sub">${esc(t.kicker)}</span>
  <span class="right">
    <span class="gatepill ${failed.length ? 'fail' : 'pass'}">${failed.length ? '✗' : skippedN ? '⊘' : '✓'} ${esc(t.gatePill(passN, checkedN) + pillExtra)}</span>
    <button class="expo" data-name="${esc(slug(doc.source))}-art.json">${esc(t.exportJson)}</button>
  </span>
</header>

<div class="kpis">
  <div class="kpi accent"><div class="l">${esc(t.kpi.scenes)}</div><div class="v">${scenes.length}</div><div class="d">${esc(t.kpi.scenesSub(primaryN, variantN))}</div></div>
  <div class="kpi"><div class="l">${esc(t.kpi.propsK)}</div><div class="v">${props.length}</div><div class="d">${esc(t.kpi.propsSub(stateN))}</div></div>
  <div class="kpi"><div class="l">${esc(t.kpi.anchors)}</div><div class="v">${anchorN}</div><div class="d">${esc(t.kpi.anchorsSub)}</div></div>
  <div class="kpi"><div class="l">${esc(t.kpi.lighting)}</div><div class="v">${lightN}</div><div class="d">${esc(t.kpi.lightingSub)}</div></div>
</div>
${failed.length ? `<div class="galert"><b>✗ ${esc(t.gatesFail(failed.length))}</b>${failed.map((g) => `<span>${esc(gateText(g, t.langCode).label)}${g.detail ? ` — ${esc(gateText(g, t.langCode).detail)}` : ''}</span>`).join('')}</div>` : ''}

<section class="top-sec" id="sec-list">
  <div class="sec-h"><span class="no">01</span><h2>${esc(t.secList)}</h2></div>
  ${table(t.listCols, listRows)}
</section>

<section class="top-sec" id="sec-cards">
  <div class="sec-h"><span class="no">02</span><h2>${esc(t.secCards)}</h2></div>
  <div class="cards">
${cards}
  </div>
</section>

${props.length ? `<section class="top-sec" id="sec-prop-list">
  <div class="sec-h"><span class="no">03</span><h2>${esc(t.secPropList)}</h2></div>
  ${table(t.propListCols, propListRows)}
</section>

<section class="top-sec" id="sec-prop-cards">
  <div class="sec-h"><span class="no">04</span><h2>${esc(t.secPropCards)}</h2></div>
  <div class="cards">
${propCards}
  </div>
</section>` : ''}

<section class="top-sec" id="sec-gates">
  <div class="sec-h"><span class="no">${props.length ? '05' : '03'}</span><h2>${esc(t.secGates)}</h2></div>
  ${gateList}
  <p class="gsum">${failed.length ? `<b>${esc(t.gatesFail(failed.length))}</b>` : skippedN ? `${esc(t.gatesPass)} · ⊘ ${skippedN} 门未检` : esc(t.gatesPass)}</p>
</section>

<p class="foot">${esc(t.colophon)}</p>
</div>

<div class="lightbox" role="dialog" aria-modal="true">
  <button class="lightbox-x" aria-label="${esc(t.closeImage)}">${esc(t.closeImage)}</button>
  <img alt="">
</div>

<script type="application/json" id="art-data">${embedDoc(doc)}</script>
<script>
const L = ${JSON.stringify({ copied: t.copied, failed: t.copyFailed })};

// 图片弹层：点图放大，点背景或 Esc 关闭
const lb = document.querySelector('.lightbox');
const lbImg = lb.querySelector('img');
function closeLb() { lb.classList.remove('on'); lbImg.removeAttribute('src'); }
document.addEventListener('click', (e) => {
  const z = e.target.closest('.zoom');
  if (z) { lbImg.src = z.dataset.src; lb.classList.add('on'); return; }
  if (e.target.closest('.lightbox')) closeLb();
});
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeLb(); });

// 复制按钮
document.addEventListener('click', async (e) => {
  const btn = e.target.closest('.copy');
  if (!btn) return;
  e.preventDefault();
  const label = btn.textContent;
  try {
    await navigator.clipboard.writeText(btn.dataset.copy);
    btn.textContent = L.copied;
    btn.dataset.done = '1';
  } catch {
    btn.textContent = L.failed;
  }
  setTimeout(() => { btn.textContent = label; delete btn.dataset.done; }, 1600);
});

// 导出：报告自己带着完整的 art.json，下载的是它原样
document.querySelector('.expo').addEventListener('click', (e) => {
  const btn = e.currentTarget;
  const url = URL.createObjectURL(
    new Blob([document.getElementById('art-data').textContent], { type: 'application/json' }),
  );
  const a = Object.assign(document.createElement('a'), { href: url, download: btn.dataset.name });
  a.click();
  // 别立刻回收——Safari 会抢在下载读完之前撤掉 blob
  setTimeout(() => URL.revokeObjectURL(url), 10000);
});
</script>
</body></html>`;
}

/* ------------------------------------------------------------------ */
/* CLI                                                                 */
/* ------------------------------------------------------------------ */

const USAGE = `novel-art.mjs — novel-art skill 的确定性工具（场景 + 道具）

  seed <outline.json>                    从大纲预填 art.json 骨架（打印到 stdout，道具留空待提取）
  validate <art.json> [--cast c.json]    校验；有违规逐条打印并 exit 1
                                         给了 cast.json 才查「提示词不含角色名」
  checkup <art.json> [--cast c.json]     打印质量门 ✓/✗/⊘（⊘=未检），有未过项 exit 1
  fix-gates <art.json> [--cast c.json]   确定性修补全部质量门并写回，随后复检；仍有未过项 exit 1
  render  <art.json> --html [--cast c.json]  报告里的角色名门会真检查；没给 --cast 显示 ⊘ 未检
  render <art.json> [--html|--md]        渲染报告到 stdout（默认 --md）
        [--lang zh|en]                   界面语言优先级：--lang > art.json 顶层 lang 字段 > 中文
        [--images <dir>]                 设定图所在目录，任意路径（相对当前目录解析）；
                                         默认 art.json 同级的 images/。找 <dir>/<slug>-sheet.png，
                                         找到就嵌进报告；图片路径按「报告写在 art.json 旁边」计算
  slug <name>                            场景名转安全文件名`;

function readJson(path) {
  return JSON.parse(readFileSync(resolve(path), 'utf8'));
}

function flag(rest, name, fallback = null) {
  const i = rest.indexOf(name);
  return i >= 0 && rest[i + 1] ? rest[i + 1] : fallback;
}

function main(argv) {
  const [cmd, ...rest] = argv;

  if (!cmd || cmd === '-h' || cmd === '--help') {
    console.log(USAGE);
    process.exit(cmd ? 0 : 1);
  }

  if (cmd === 'seed') {
    const [path] = rest;
    if (!path) throw new Error('用法：seed <outline.json>');
    console.log(JSON.stringify(seedFromOutline(readJson(path)), null, 2));
    return;
  }

  if (cmd === 'fix-gates') {
    const [path] = rest;
    if (!path) throw new Error('用法：fix-gates <art.json> [--cast cast.json]');
    const file = resolve(path);
    const doc = readJson(file);
    const castPath = flag(rest, '--cast');
    const names = castPath ? castNamesOf(readJson(castPath)) : null;
    const { doc: fixed, changes, gates } = fixGates(doc, names);
    // 原子写：先写同目录临时文件再 rename，避免中途失败把 art.json 写成半截。
    // 即便复检仍有过不去项也要写回：用户能直接看到修到哪一步、剩哪几条。
    const tmp = `${file}.fix-gates.tmp`;
    writeFileSync(tmp, `${JSON.stringify(fixed, null, 2)}\n`, 'utf8');
    renameSync(tmp, file);
    const failed = gates.filter((g) => !g.ok);
    const checkedN = gates.filter((g) => !g.skipped).length;
    // 结论放首行：流水线的 run() 只留 stdout 前 2000 字符，修补清单一长就把结论挤没了。
    // 失败明细另写 stderr：阻断异常靠 stderr 才能把「还剩哪几条」准确带给用户。
    const verdict = failed.length ? `仍有 ${failed.length} 项未过` : `全部通过（${checkedN}/${checkedN} 道已检）`;
    console.log(changes.length
      ? `已确定性修补 ${changes.length} 处；复检${verdict}`
      : failed.length
        ? `无可自动修补项（需人工处理）；复检${verdict}`
        : `无需修补（已是合规状态）；复检${verdict}`);
    for (const c of changes.slice(0, 30)) console.log(`  · ${c}`);
    if (changes.length > 30) console.log(`  … 其余 ${changes.length - 30} 处省略（已全部写回 art.json）`);
    console.log('\n复检：');
    for (const g of gates) {
      console.log(`${g.skipped ? '⊘' : g.ok ? '✓' : '✗'} ${g.label}${((!g.ok || g.skipped) && g.detail) ? ` — ${g.detail}` : ''}`);
    }
    if (failed.length) {
      console.log(`\n✗ ${failed.length} 项未过（已阻断下游）`);
      console.error(`✗ 质量门复检仍有 ${failed.length} 项未过（已阻断下游）：`);
      for (const g of failed) console.error(`  ✗ ${g.label}${g.detail ? ` — ${g.detail}` : ''}`);
      process.exit(1);
    }
    console.log('\n✓ 质量门全部通过');
    return;
  }

  if (cmd === 'validate' || cmd === 'checkup') {
    const [path] = rest;
    if (!path) throw new Error(`用法：${cmd} <art.json> [--cast cast.json]`);
    const doc = readJson(path);
    const castPath = flag(rest, '--cast');
    const names = castPath ? castNamesOf(readJson(castPath)) : null;
    if (!castPath) console.error('⚠️ 没给 --cast，跳过「提示词不含角色名」检查');

    if (cmd === 'checkup') {
      const gates = gateReport(doc, names);
      for (const g of gates) console.log(`${g.skipped ? '⊘' : g.ok ? '✓' : '✗'} ${g.label}${((!g.ok || g.skipped) && g.detail) ? ` — ${g.detail}` : ''}`);
      const failedN = gates.filter((g) => !g.ok).length;
      const skipN = gates.filter((g) => g.skipped).length;
      console.log(failedN ? `\n✗ ${failedN} 项未过` : skipN ? `\n✓ 全部通过（${skipN} 门未检，不计入通过）` : '\n✓ 全部通过');
      if (failedN) process.exit(1);
      return;
    }

    const problems = validateArt(doc, names);
    if (problems.length) {
      console.error(`✗ ${problems.length} 处违规：\n`);
      for (const x of problems) console.error('  ' + x);
      process.exit(1);
    }
    console.log(`✓ ${doc.scenes.length} 个场景${(doc.props ?? []).length ? ` + ${doc.props.length} 件道具` : ''}全部通过校验`);
    return;
  }

  if (cmd === 'render') {
    const [path] = rest;
    if (!path) throw new Error('用法：render <art.json> [--html|--md] [--lang zh|en] [--images <dir>] [--cast cast.json]');
    const doc = readJson(path);
    const lang = flag(rest, '--lang');
    // 【别丢】report.mjs 的 art 面板本来就会按 needs 传 --cast，但旧 render 分支
    // 从不解析它 → gateReport 永远拿不到 castNames → 「提示词不含角色名」永远
    // 显示「未提供 cast.json，跳过视为通过」的假 ✓。
    const castPath = flag(rest, '--cast');
    const castNames = castPath ? castNamesOf(readJson(castPath)) : null;
    // 图是用户在下游出好的素材，放哪由用户定：--images 按普通命令行路径解析，
    // 不给才退回 art.json 同级的 images/。报告默认写在 art.json 旁边，
    // src 写成相对那里的路径，整个目录一起挪也不断。图不存在就渲染成占位。
    const outDir = resolve(path, '..');
    const imagesFlag = flag(rest, '--images');
    const imagesDir = imagesFlag ? resolve(imagesFlag) : join(outDir, 'images');
    // 场景图回落目录：images/ 没有时也认 <outDir>/../frames/scenes/（webapp/流水线实际产出位置）
    const scenesAltDir = join(outDir, '..', 'frames', 'scenes');
    // 场景名含 / \ : 等字符时（如「青阳城上空/失衡虚空」），③c 归位按 slug 规则
    // 写成 青阳城上空-失衡虚空.png；再兜底按 id 直接读 scene-props/S04.png，
    // 这样即使这个 run 没跑过 ③c，重渲染报告也能把图补回来。
    const altCandidates = (item) => [
      // 出图脚本把结果路径写在 image.sheetImage（相对 art.json 所在目录），优先认它
      ...(item.image?.sheetImage ? [resolve(outDir, item.image.sheetImage)] : []),
      join(imagesDir, `${slug(item.name)}-sheet.png`),
      join(imagesDir, `${item.name}.png`),
      join(scenesAltDir, `${item.name}.png`),
      join(scenesAltDir, `${slug(item.name)}.png`),
      join(scenesAltDir, `${item.id}.png`),
      join(outDir, '..', 'scene-props', `${item.id}.png`),
      join(outDir, '..', 'scene-props', `${slug(item.name)}.png`),
    ];
    for (const item of [...doc.scenes, ...(doc.props ?? [])]) {
      const abs = altCandidates(item).find((p) => existsSync(p));
      if (abs) item.sheetImage = relative(outDir, abs).split(sep).join('/');
    }
    process.stdout.write((rest.includes('--html') ? renderHtml(doc, lang, castNames) : renderMarkdown(doc, lang)) + '\n');
    return;
  }

  if (cmd === 'slug') {
    if (!rest[0]) throw new Error('用法：slug <name>');
    console.log(slug(rest[0]));
    return;
  }

  throw new Error(`未知命令 ${cmd}\n\n${USAGE}`);
}

// 软链安装时 argv[1] 是链接路径，两边都取 realpath 才能比得上
function isMainModule() {
  if (!process.argv[1]) return false;
  try {
    return realpathSync(process.argv[1]) === realpathSync(fileURLToPath(import.meta.url));
  } catch {
    return false;
  }
}

if (isMainModule()) {
  // `render ... | head` 这类管道提前关闭时安静退出，别甩 EPIPE 堆栈
  process.stdout.on('error', (e) => {
    if (e.code === 'EPIPE') process.exit(0);
    throw e;
  });
  try {
    main(process.argv.slice(2));
  } catch (error) {
    console.error(error instanceof Error ? error.message : error);
    process.exit(1);
  }
}
