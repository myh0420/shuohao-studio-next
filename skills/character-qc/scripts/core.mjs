// character-qc · 核心逻辑（纯函数，可单测，无 IO）
//
// 设计目标：把「生成后的角色漂移」变成可量化、可比对、可上报的东西。
// 比对基准是 character-refs 出的「十视图身份圣经卡」（单张卡锁全貌），
// 比对对象是任意一张生成帧 / 分镜图。
//
// 双做后端：视觉 API（主力）+ OmniStudio 本地视觉（兜底），二者都是
// OpenAI 兼容的 vision chat completions，只是 baseUrl / key / model 来源不同。
// 本文件不含网络调用——网络在 backends.mjs，纯逻辑在这里。

import { readdirSync, existsSync, readFileSync, statSync } from 'node:fs';
import { join, resolve } from 'node:path';

/* ------------------------------------------------------------------ */
/* 漂移维度：比对圣经卡时逐维打分（0=完全一致，5=严重漂移）            */
/* 配饰权重最高——storyboard-pass.md 明确「配饰漂移是头号雷区」          */
/* 【硬约束】维度定义严禁写死任何具体作品/角色的专属物件或外貌特征：    */
/* 曾经把某部样例小说的专属配饰与伤疤写进 ask，VLM 当成所有剧集的    */
/* 必检清单 → 都市现代剧整批假 fail（原因与修复见 USAGE.md 续修12）。 */
/* 本剧配饰线索只从 asset.json 动态生成，且只作参考、不是必备清单。     */
/* ------------------------------------------------------------------ */

export const DRIFT_DIMS = [
  { id: 'face_shape', zh: '脸型骨相', en: 'Face shape & bone structure',
    ask: '脸的轮廓、下颌线、颧骨高低、额头宽窄；骨相是改不了的，是最硬的锚。',
    weight: 1.0 },
  { id: 'features', zh: '五官', en: 'Features (eyes/brows/nose/lips)',
    ask: '眼形、眉形、鼻梁、唇形与厚度；注意左右眼是否一致。',
    weight: 1.0 },
  { id: 'hair', zh: '发型发饰', en: 'Hair & hair accessory',
    ask: '发长、束法、发色；发簪/发带等发饰的有无与位置。不要预设任何具体发饰。',
    weight: 1.0 },
  { id: 'costume', zh: '服装', en: 'Costume (cut/color/pattern)',
    ask: '形制、主色、纹样、质料观感；整套是否同一套。不要预设任何具体形制或颜色。',
    weight: 1.0 },
  { id: 'accessory', zh: '标志性配饰', en: 'Signature accessory',
    ask: '只比对两图中该角色实际可见的配饰（发饰/颈饰/腰饰/手持物等）有无、数量、位置、材质是否一致。不要预设任何具体物件，也不要按外部清单硬套；若两图都看不到可比对配饰，给 0 分并在 note 写「两图均未见配饰 · 无可比对锚点」。',
    weight: 2.0 },
  { id: 'skin_makeup', zh: '肤色妆容', en: 'Skin & makeup',
    ask: '肤色深浅、肤质、有无妆容/伤疤，疤的有无与位置。不要预设具体伤疤位置；若两图都看不清该维度，给 0 分并在 note 写「无可比对锚点」。',
    weight: 0.8 },
  { id: 'age_aura', zh: '年龄气质', en: 'Age & aura',
    ask: '看上去的年龄段、沉静/凌厉等气质是否一致。',
    weight: 0.6 },
  { id: 'build_posture', zh: '身材体态', en: 'Build & posture',
    ask: '胖瘦高矮、肩宽、站姿体态是否同一人。',
    weight: 0.6 },
];

/* 本剧配饰线索：从 character-refs 的 asset.json 动态提取，只作参考。 */
/* details 元素可能是字符串，也可能是 {slot,en,text,source}；          */
/* slot 白名单 + 配饰关键词双通道，避免把整段服装描述塞进提示词。     */
const ACC_SLOT = new Set([
  'hair', 'neck', 'wrist', 'waist', 'chest', 'hand', 'head', 'ear', 'finger',
  'accessory', 'accessories', 'prop', 'jewelry', 'jewellery',
]);
const ACC_WORD = /(发簪|簪|发带|发冠|发饰|耳环|耳饰|颈|项链|吊坠|玉佩|玉坠|坠|腰|腰带|腰佩|佛珠|手串|手链|镯|戒|腕|手表|眼镜|工牌|胸针|徽章|令符|符|挂件|挂饰|荷包|香囊|绳|珠|刀|剑|扇|包|帽|围巾|披肩)/;

export function buildAccessoryHint(asset) {
  const details = asset?.outfits?.default?.details;
  if (!Array.isArray(details)) return [];
  const out = [];
  for (const d of details) {
    const slot = String(typeof d === 'string' ? '' : (d.slot || '')).toLowerCase();
    const text = String(typeof d === 'string' ? d : (d.text || d.en || '')).trim();
    if (!text) continue;
    if (!ACC_SLOT.has(slot) && !ACC_WORD.test(text)) continue;
    if (out.includes(text)) continue;
    out.push(text);
    if (out.length >= 6) break;
  }
  return out;
}

export const DIM_BY_ID = Object.fromEntries(DRIFT_DIMS.map((d) => [d.id, d]));

/* ------------------------------------------------------------------ */
/* 阈值：把逐维分数转成 pass / warn / fail                              */
/* 配饰维度更严——只要 ≥3 直接 fail（头号雷区，宁可误报不可漏报）        */
/* ------------------------------------------------------------------ */

export const THRESHOLD = { pass: 1, warn: 3, accessoryHard: 3 };

/* 「无可比对锚点」：两图都看不到该维度的可比对依据 → 不能判漂移。  */
/* 旧版只有 pass/warn/fail，VLM 明知「圣经卡和待检帧都没有某配饰」也 */
/* 只能给 5/5 + fail（配饰权重 2.0 且 ≥3 直接 fail），整批假阳性。   */
/* VLM 在 note 里写这些字样即视为证据不足，该维度不参与判定。        */
export const NO_ANCHOR_RE = /(无可比对锚点|无锚点|两图均未见|两图均不可见|两图都看不到|两图都无法|无法确认是否|无法比对|证据不足|看不清该维度)/;

// scores: { dimId: { score: 0..5, note: string } }
export function verdict(scores) {
  const ids = Object.keys(scores);
  let max = 0;
  const reasons = [];
  const undetermined = [];
  for (const id of ids) {
    const cell = scores[id] || {};
    const s = cell.score ?? 0;
    const note = String(cell.note || '');
    if (NO_ANCHOR_RE.test(note)) {
      undetermined.push({ id, score: s, note });
      continue; // 该维度不参与 max / reasons，更不触发配饰硬 fail
    }
    if (s > max) max = s;
    if (id === 'accessory' && s >= THRESHOLD.accessoryHard) {
      reasons.push(`配饰漂移 ${s}/5：${note || '未说明'}`);
    } else if (s >= THRESHOLD.warn) {
      const d = DIM_BY_ID[id];
      reasons.push(`${d ? d.zh : id} 漂移 ${s}/5：${note || '未说明'}`);
    }
  }
  let level = 'pass';
  if (reasons.some((r) => r.startsWith('配饰漂移'))) level = 'fail';
  else if (max >= THRESHOLD.warn) level = 'fail';
  else if (max > THRESHOLD.pass) level = 'warn';
  else if (undetermined.length && !reasons.length) level = 'undetermined';
  return { level, max, reasons, undetermined };
}

/* ------------------------------------------------------------------ */
/* 构造给 VLM 的提示词（文本部分；图片由 backends 拼成多模态消息）      */
/* ------------------------------------------------------------------ */

export function systemPrompt() {
  return [
    '你是一名严苛的角色一致性审查员。给你两张图：',
    '（1）「身份圣经卡」——角色所有外观维度的权威基准，单张卡锁全貌；',
    '（2）「待检帧」——某次生成里的一帧，可能漂。',
    '请逐维度比对两张图里同一个角色，对每个维度打 0–5 分：',
    '0 = 完全一致；1 = 几乎一致，仅微差；2 = 轻微漂移但可辨认；',
    '3 = 明显漂移，细看能认出是同一个人；4 = 严重漂移，需核对；5 = 完全不像 / 变成另一个人。',
    '配饰维度是头号雷区，但只在两图都能看到该角色配饰时才严格判：确认同一配饰增减 / 移位 / 换材质，至少 3 分。',
    '严禁引用任何其它作品或样例里的专属道具、伤疤、外貌特征，也不要按预设清单硬套：本剧没有的物件不算「缺失」。',
    '若某维度两图都看不到可比对依据（例如两图都无任何配饰、都看不清伤疤），该维度给 0 分并在 note 写明「无可比对锚点」，不要猜测、不要判漂移。',
    '只输出一个 JSON 对象，不要任何解释文字、不要 markdown 代码块围栏：',
    JSON.stringify({
      scores: Object.fromEntries(DRIFT_DIMS.map((d) => [d.id, { score: 0, note: '维度说明（无锚点写「无可比对锚点」）' }])),
      summary: '一句话结论',
    }),
  ].join('\n');
}

// opts: { accessories?: string[] } —— 本剧该角色的配饰线索（来自 asset.json），只作参考
export function userPrompt(charName, opts = {}) {
  const accessories = Array.isArray(opts.accessories) ? opts.accessories : [];
  const lines = [`角色：${charName}`, '请比对「待检帧」与「身份圣经卡」中的该角色，逐维度打分。'];
  for (const d of DRIFT_DIMS) lines.push(`- ${d.zh}（${d.en}）：${d.ask}`);
  if (accessories.length) {
    lines.push('【本剧该角色外观细节参考】以下来自角色设定，只是线索，不是必备项清单；两图里没出现不得据此扣分：');
    for (const a of accessories) lines.push(`- ${a}`);
  } else {
    lines.push('【外观细节】本剧未提供该角色的配饰清单；只依据两张图里实际可见的内容比对，不要预设任何具体物件。');
  }
  lines.push('总护栏：不要引用任何其它作品的专属道具或伤疤；若某维度两图都看不到可比对依据，score 给 0，note 写「无可比对锚点」。');
  lines.push('输出 JSON：scores 里每个维度给 score(0-5) 与 note(一句话证据)，最后给 summary。');
  return lines.join('\n');
}

/* ------------------------------------------------------------------ */
/* 容忍解析：VLM 可能夹带废话，抓第一个 {...} 块                          */
/* ------------------------------------------------------------------ */

export function parseVerdict(raw) {
  if (!raw || typeof raw !== 'string') return { ok: false, error: '空响应' };
  let text = raw.trim();
  // 去掉可能的 ```json 围栏
  text = text.replace(/^```(?:json)?/i, '').replace(/```$/, '').trim();
  const start = text.indexOf('{');
  const end = text.lastIndexOf('}');
  if (start < 0 || end <= start) return { ok: false, error: '找不到 JSON' };
  let obj;
  try {
    obj = JSON.parse(text.slice(start, end + 1));
  } catch (e) {
    return { ok: false, error: 'JSON 解析失败：' + e.message };
  }
  const src = obj.scores || {};
  const scores = {};
  for (const d of DRIFT_DIMS) {
    const cell = src[d.id];
    let score = Number(cell?.score);
    if (!Number.isFinite(score)) score = 0;
    score = Math.max(0, Math.min(5, Math.round(score)));
    scores[d.id] = { score, note: String(cell?.note ?? '') };
  }
  const v = verdict(scores);
  return { ok: true, scores, summary: String(obj.summary ?? ''), verdict: v };
}

/* ------------------------------------------------------------------ */
/* 圣经卡加载：复用 character-refs 的产物布局                            */
/* <dir>/<角色名>/asset.json  →  name 字段即角色 id                     */
/* <dir>/<角色名>/default/ten-view.v<N>.png  →  圣经卡（取版本号最大）    */
/* 返回 Map<name, { assetDir, bible: 相对 dir 的路径 | null, asset }>      */
/* ------------------------------------------------------------------ */

export function loadBibleCards(dir) {
  const map = new Map();
  if (!dir) return map;
  let root;
  try { root = resolve(dir); } catch { return map; }
  if (!existsSync(root)) return map;
  let entries;
  try { entries = readdirSync(root, { withFileTypes: true }); } catch { return map; }
  for (const e of entries) {
    if (!e.isDirectory()) continue;
    const assetPath = join(root, e.name, 'asset.json');
    if (!existsSync(assetPath)) continue;
    let asset;
    try { asset = JSON.parse(readFileSync(assetPath, 'utf8')); } catch { continue; }
    const name = asset?.name;
    if (!name) continue;
    let bible = null;
    try {
      const tvDir = join(root, e.name, 'default');
      const files = readdirSync(tvDir).filter((f) => /^ten-view\.v\d+\.png$/i.test(f));
      if (files.length) {
        // 按修改时间取最新（studio 写固定 v1、旧 gen 写 vN，只看版本号会选中旧图）
        const ranked = files.map((f) => {
          let t = 0;
          try { t = statSync(join(tvDir, f)).mtimeMs; } catch { /* ignore */ }
          return { f, t, v: Number((f.match(/\d+/) || [0])[0]) };
        });
        ranked.sort((a, b) => (b.t - a.t) || (b.v - a.v));
        bible = `${e.name}/default/${ranked[0].f}`;
      }
    } catch { /* 没出圣经卡 */ }
    // asset 一并带出：⑩ 用它动态生成本剧配饰线索，避免把任何作品的专属设定写死进提示词
    map.set(name, { assetDir: e.name, bible, asset });
  }
  return map;
}

/* ------------------------------------------------------------------ */
/* 后端选择：auto=API 主力 + 本地兜底；显式则单一                        */
/* ------------------------------------------------------------------ */

export function selectBackends(mode = 'auto', configured = {}) {
  if (mode === 'api') return ['api'];
  if (mode === 'local') return ['local'];
  // auto：优先 API，失败回 local
  return ['api', 'local'].filter((b) => configured[b] || b === 'local');
}
