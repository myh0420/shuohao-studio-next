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
/* ------------------------------------------------------------------ */

export const DRIFT_DIMS = [
  { id: 'face_shape', zh: '脸型骨相', en: 'Face shape & bone structure',
    ask: '脸的轮廓、下颌线、颧骨高低、额头宽窄；骨相是改不了的，是最硬的锚。',
    weight: 1.0 },
  { id: 'features', zh: '五官', en: 'Features (eyes/brows/nose/lips)',
    ask: '眼形、眉形、鼻梁、唇形与厚度；注意左右眼是否一致。',
    weight: 1.0 },
  { id: 'hair', zh: '发型发饰', en: 'Hair & hair accessory',
    ask: '发长、束法、发色；发簪/发带等发饰的有无与位置。',
    weight: 1.0 },
  { id: 'costume', zh: '服装', en: 'Costume (cut/color/pattern)',
    ask: '形制（交领/对襟等）、主色、纹样、质料观感；整套是否同一套。',
    weight: 1.0 },
  { id: 'accessory', zh: '标志性配饰', en: 'Signature accessory',
    ask: '角色唯一的认人点：腰间石刀+火纹河石、颈间素玉小坠等。有无、数量、挂法、材质必须逐帧一致。最易漂、最致命。',
    weight: 2.0 },
  { id: 'skin_makeup', zh: '肤色妆容', en: 'Skin & makeup',
    ask: '肤色深浅、肤质、有无妆容/伤疤（如左额角旧疤），疤的有无与位置。',
    weight: 0.8 },
  { id: 'age_aura', zh: '年龄气质', en: 'Age & aura',
    ask: '看上去的年龄段、沉静/凌厉等气质是否一致。',
    weight: 0.6 },
  { id: 'build_posture', zh: '身材体态', en: 'Build & posture',
    ask: '胖瘦高矮、肩宽、站姿体态是否同一人。',
    weight: 0.6 },
];

export const DIM_BY_ID = Object.fromEntries(DRIFT_DIMS.map((d) => [d.id, d]));

/* ------------------------------------------------------------------ */
/* 阈值：把逐维分数转成 pass / warn / fail                              */
/* 配饰维度更严——只要 ≥3 直接 fail（头号雷区，宁可误报不可漏报）        */
/* ------------------------------------------------------------------ */

export const THRESHOLD = { pass: 1, warn: 3, accessoryHard: 3 };

// scores: { dimId: { score: 0..5, note: string } }
export function verdict(scores) {
  const ids = Object.keys(scores);
  let max = 0;
  const reasons = [];
  for (const id of ids) {
    const s = scores[id]?.score ?? 0;
    if (s > max) max = s;
    if (id === 'accessory' && s >= THRESHOLD.accessoryHard) {
      reasons.push(`配饰漂移 ${s}/5：${scores[id].note || '未说明'}`);
    } else if (s >= THRESHOLD.warn) {
      const d = DIM_BY_ID[id];
      reasons.push(`${d ? d.zh : id} 漂移 ${s}/5：${scores[id].note || '未说明'}`);
    }
  }
  let level = 'pass';
  if (reasons.some((r) => r.startsWith('配饰漂移'))) level = 'fail';
  else if (max >= THRESHOLD.warn) level = 'fail';
  else if (max > THRESHOLD.pass) level = 'warn';
  return { level, max, reasons };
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
    '配饰维度（标志性配饰）是头号雷区，任何增减、移位、换材质都至少 3 分。',
    '只输出一个 JSON 对象，不要任何解释文字、不要 markdown 代码块围栏：',
    JSON.stringify({
      scores: Object.fromEntries(DRIFT_DIMS.map((d) => [d.id, { score: 0, note: '维度说明' }])),
      summary: '一句话结论',
    }),
  ].join('\n');
}

export function userPrompt(charName) {
  const lines = [`角色：${charName}`, '请比对「待检帧」与「身份圣经卡」中的该角色，逐维度打分。'];
  for (const d of DRIFT_DIMS) lines.push(`- ${d.zh}（${d.en}）：${d.ask}`);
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
/* 返回 Map<name, { assetDir, bible: 相对 dir 的路径 | null }>           */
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
    map.set(name, { assetDir: e.name, bible });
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
