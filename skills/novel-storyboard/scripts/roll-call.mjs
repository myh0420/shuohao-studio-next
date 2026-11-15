// novel-storyboard · 点名制硬门禁（文章 A10 / A11）+ 确定性修复端
//
// 「画面里出现的每一个人，都要被点名、写数量、写位置。禁止写『一群人』。」
// 这里把三件事做成可检查、可自愈的纯函数：
//   A10 动作描述不含指向人的模糊量词（词表在 vague-quantifiers.mjs，加词即加拦截）
//   A11 群演引用写明数量（×N）+ 每类至少两个变体（否则一个模子刻出来）
//   点名段与人物段分离：cut.rollCall 只写「谁 + 位置 + 朝向 + 人数」，
//   外貌描述留在 cut.frame / asset.json，换机位只改点名段。
//
// 门只诊断、修不好是本项目的老坑；fixRollCall() 是幂等修复端，
// 由 board.py::_validate_board 在 validate 之前调用，或 CLI `fix-roll-call` 手动跑。
// 所有改写都记在 changes 里，绝不伪造镜头内容：数量默认值显式标注、可人工改 extrasCount。

import {
  findVaguePeople, replaceVaguePeople, ROLL_COUNT_RE, EXPLICIT_COUNT_RE,
} from './vague-quantifiers.mjs';

export const DEFAULT_EXTRAS = 3;      // 「一群X」没写数量时的显式默认值（可在 cut.extrasCount 改）
export const MIN_EXTRAS_VARIANTS = 2; // 一个变体等于没展开：三个路人都长主角的脸
export const POS_CYCLE = [
  ['左', '正面'], ['中', '正面'], ['右', '侧身'], ['后景', '背面'],
];
const CUT_TEXT_FIELDS = ['frame', 'shot', 'note'];
const SEG_TEXT_FIELDS = ['blocking', 'note'];

/** 画面位置：优先读 frame 里的显式方位词，读不到按固定次序排（确定性、可复现）。 */
export function positionsFor(cut, n) {
  const s = `${cut?.frame ?? ''} ${cut?.cameraPosition ?? ''} ${cut?.composition ?? ''}`;
  let first = null;
  if (/后景|背景里|远处/.test(s)) first = ['后景', '背面'];
  else if (/前景/.test(s)) first = ['前景', '侧身'];
  else if (/左侧|画面左|偏左/.test(s)) first = ['左', '正面'];
  else if (/右侧|画面右|偏右/.test(s)) first = ['右', '正面'];
  else if (/侧身|侧面|背影|背对/.test(s)) first = ['中', '侧身'];
  const out = [];
  for (let i = 0; i < n; i += 1) {
    out.push(i === 0 && first ? first : POS_CYCLE[i % POS_CYCLE.length]);
  }
  return out;
}

export function extrasCountOf(cut) {
  const raw = cut?.extrasCount ?? cut?.extras ?? 0;
  const n = parseInt(raw, 10);
  if (Number.isFinite(n) && n > 0) return n;
  // 没写数量的「一群X」→ 显式默认值；不猜画面、不隐式放大
  const hit = CUT_TEXT_FIELDS.some((f) => findVaguePeople(cut?.[f]).length);
  return hit ? DEFAULT_EXTRAS : 0;
}

/** 点名段文本：只写谁 / 在哪 / 朝向 / 人数，不写外貌。 */
export function makeRollCall(cut, names = {}) {
  const chars = Array.isArray(cut?.characters) ? cut.characters.filter(Boolean) : [];
  const extras = extrasCountOf(cut);
  const pos = positionsFor(cut, chars.length);
  const entries = chars.map((id, i) => {
    const nm = String(names[id] || id);
    const [side, facing] = pos[i];
    return `${nm}（${side}，${facing}）`;
  });
  if (extras > 0) {
    const label = String(cut?.extrasLabel || '群演');
    entries.push(`${label}×${extras}（后景，面貌各异）`);
  }
  const n = chars.length + extras;
  return `${entries.join('、')}。人数：${n} 人。`;
}

export function namesFromCtx(ctx = {}) {
  const out = {};
  for (const c of ctx?.cast?.characters ?? []) {
    if (c?.id) out[c.id] = c.name || c.id;
    if (c?.name) out[c.name] = c.name;
  }
  return out;
}

function rollCallValid(cut, names) {
  const rc = String(cut?.rollCall ?? '').trim();
  if (!rc) return false;
  const m = ROLL_COUNT_RE.exec(rc);
  if (!m) return false;
  const chars = Array.isArray(cut?.characters) ? cut.characters.filter(Boolean) : [];
  const n = chars.length + extrasCountOf(cut);
  if (Number(m[1]) !== n) return false;
  for (const id of chars) {
    const nm = String(names[id] || id);
    if (!rc.includes(nm) && !rc.includes(String(id))) return false;
  }
  return true;
}

/** 门：返回 [{code, detail}]；只诊断，不写任何东西。 */
export function cutRollCallProblems(cut, ctx = {}) {
  const out = [];
  const c = cut || {};
  const names = namesFromCtx(ctx);
  for (const f of CUT_TEXT_FIELDS) {
    for (const hit of findVaguePeople(c[f])) {
      out.push({ code: 'vague', detail: `${f} 写了模糊量词「${hit.word}」（${hit.whole}）——人数要写死` });
    }
  }
  const chars = Array.isArray(c.characters) ? c.characters.filter(Boolean) : [];
  if (chars.length && !rollCallValid(c, names)) {
    out.push({ code: 'roll-call', detail: `含 ${chars.length} 人却没有合格的出场点名（rollCall 需写谁 / 位置 / 朝向 / 人数）` });
  }
  const extras = extrasCountOf(c);
  if (extras > 0) {
    const rc = String(c.rollCall ?? '');
    if (!EXPLICIT_COUNT_RE.test(rc)) {
      out.push({ code: 'extras-count', detail: `引用了 ${extras} 名群演，点名段没写 ×${extras} 或「${extras} 名」` });
    }
    const v = parseInt(c.extrasVariants, 10);
    if (!Number.isFinite(v) || v < MIN_EXTRAS_VARIANTS) {
      out.push({ code: 'extras-count', detail: `群演变体 ${v || 0} 个，至少 ${MIN_EXTRAS_VARIANTS} 个（否则同一张脸复制多份）` });
    }
  }
  return out;
}

export function segRollCallProblems(seg) {
  const out = [];
  for (const f of SEG_TEXT_FIELDS) {
    for (const hit of findVaguePeople(seg?.[f])) {
      out.push({ code: 'vague', detail: `${f} 写了模糊量词「${hit.word}」（${hit.whole}）` });
    }
  }
  return out;
}

/** 确定性修复端：幂等、只写 rollCall / extrasCount / extrasVariants 与去模糊量词的文本。
 *  已有合格 rollCall 一律保留（人工改过的点名不被脚本覆盖）。 */
export function fixRollCall(board, ctx = {}) {
  const doc = board && typeof board === 'object' ? board : {};
  const names = namesFromCtx(ctx);
  const changes = [];
  const stats = { cuts: 0, vague: 0, rollCall: 0, extras: 0 };
  for (const ep of doc?.episodes ?? []) {
    for (const seg of ep?.segments ?? []) {
      // 段级走位里的「众人」按本段最大同框人数写死（比固定 3 更贴近事实，且仍是确定性）
      const segN = Math.max(DEFAULT_EXTRAS,
        ...(seg?.cuts ?? []).map((c) => (Array.isArray(c?.characters) ? c.characters.length : 0)
          + extrasCountOf(c)));
      for (const f of SEG_TEXT_FIELDS) {
        const before = String(seg?.[f] ?? '');
        if (!before) continue;
        const hits = findVaguePeople(before);
        if (!hits.length) continue;
        seg[f] = replaceVaguePeople(before, segN);
        changes.push(`${seg.id ?? '?'}.${f}：${hits.map((h) => h.whole).join('、')} → 显式 ${segN} 人`);
        stats.vague += hits.length;
      }
      for (const [ci, cut] of (seg?.cuts ?? []).entries()) {
        if (!cut || typeof cut !== 'object') continue;
        stats.cuts += 1;
        const cid = `${seg.id ?? '?'}#${ci + 1}`;
        const extras = extrasCountOf(cut);
        for (const f of CUT_TEXT_FIELDS) {
          const before = String(cut[f] ?? '');
          if (!before) continue;
          const hits = findVaguePeople(before);
          if (!hits.length) continue;
          cut[f] = replaceVaguePeople(before, extras || DEFAULT_EXTRAS);
          changes.push(`${cid}.${f}：${hits.map((h) => h.whole).join('、')} → 显式 ${extras || DEFAULT_EXTRAS} 人`);
          stats.vague += hits.length;
        }
        if (extras > 0) {
          if (parseInt(cut.extrasCount, 10) !== extras) {
            cut.extrasCount = extras;
            changes.push(`${cid}：补 extrasCount=${extras}（默认 ${DEFAULT_EXTRAS}，可人工改）`);
            stats.extras += 1;
          }
          const v = parseInt(cut.extrasVariants, 10);
          if (!Number.isFinite(v) || v < MIN_EXTRAS_VARIANTS) {
            cut.extrasVariants = MIN_EXTRAS_VARIANTS;
            changes.push(`${cid}：群演变体补足 ${MIN_EXTRAS_VARIANTS} 个（mob-sheet 至少两副不同面孔）`);
            stats.extras += 1;
          }
        }
        if (!rollCallValid(cut, names)) {
          const before = String(cut.rollCall ?? '').trim();
          cut.rollCall = makeRollCall(cut, names);
          changes.push(before ? `${cid}：重写不合格的 rollCall` : `${cid}：补出场点名「${cut.rollCall}」`);
          stats.rollCall += 1;
        }
      }
    }
  }
  return { doc, changes, stats };
}
