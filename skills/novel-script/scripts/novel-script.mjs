#!/usr/bin/env node
// novel-script — deterministic helpers for the novel-script skill (剧本).
// Zero dependencies on purpose: the skill must work in any directory
// without an npm install. Node 18+ (stdlib only).

import { existsSync, readFileSync, realpathSync, renameSync, writeFileSync } from 'node:fs';
import { basename, dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

/* ------------------------------------------------------------------ */
/* 时长引擎                                                             */
/* ------------------------------------------------------------------ */
/*
 * 剧本层不分镜头（分镜是下一个 skill 的活），但时长预算必须在这层守住：
 * AI 短剧一集就是三分钟上下，台词写超了后面全盘返工。
 *
 * 估算模型：台词秒数 = 非空白字符数 ÷ 语速；动作节拍按固定秒数计。
 * 是估算不是秒表，所以容差给到 ±15%（可配）——但估算也比不算强得多，
 * 一集写到五分钟的剧本在这里就会被拦下，不会流到生成环节才发现。
 */

export const DEFAULT_PARAMS = {
  // 2026-12-19：4.5 → 3.2。4.5 是「中文口语偏快档」，比 run-1797427721 的 10 集成片
  // 实测（900 秒 / 885 字 = 0.98 字/秒，最快段 3.38 字/秒）快 40%，导致时长估算系统性
  // 偏短 → 系统误判「欠时长」→ 补动作拍 → 台词被进一步挤空。3.2 落在实测最快段
  // 3.38 与 printfilm 口径 3.0 之间。
  charsPerSecond: 3.2, // 台词估时：字/秒（标点也计时）
  actionSeconds: 2.5,  // 每个动作节拍的估时
  tolerance: 0.15,     // 时长容差 ±15%
  maxLineChars: 35,    // 单句台词上限——一口气说不完的台词也生成不了
  hookWindow: 3,       // 开场钩子必须在全集前几拍内兑现——短剧开场 3 秒定生死
};

export function paramsOf(doc) {
  return { ...DEFAULT_PARAMS, ...(doc?.params ?? {}) };
}

/** 台词计秒用的字符数：去空白，标点算时间（停顿也是时间）。 */
export const lineChars = (line) => String(line ?? '').replace(/\s+/g, '').length;

const r1 = (n) => Math.round(n * 10) / 10;

/**
 * 时长比较的浮点噪声容差。
 *
 * 90 × 1.15 在 IEEE754 里是 103.49999999999999，而估时正好 103.5，于是
 * `est > hi` 成立 → 报「第 2 集超 0 秒（估 103.5s / 目标 90s）」这种自相矛盾的违规。
 * 展示精度是 0.1 秒，所以差值 < 0.05 一律视为相等：不判超、不判欠、不触发修复端空转。
 * 修复端（fix-gates / 闭环）也必须用同一口径，否则会为了「0 秒」白跑一轮。
 */
export const DUR_EPS = 0.05;
/** 实际超出秒数（未超返回 0）。 */
export const overBy = (est, hi) => (est - hi > DUR_EPS ? est - hi : 0);
/** 实际欠的秒数（未欠返回 0）。 */
export const underBy = (est, lo) => (lo - est > DUR_EPS ? lo - est : 0);

/** 一场戏的估秒。flow 里台词按语速折算，动作节拍按固定秒数。 */
export function sceneSeconds(scene, params = DEFAULT_PARAMS) {
  let dlg = 0;
  let act = 0;
  for (const b of scene?.flow ?? []) {
    if (typeof b?.line === 'string') dlg += lineChars(b.line) / params.charsPerSecond;
    else if (typeof b?.action === 'string') act += params.actionSeconds;
  }
  return { dialogue: r1(dlg), action: r1(act), total: r1(dlg + act) };
}

/* ------------------------------------------------------------------ */
/* stats — 报告与质量门共用的确定性统计                                   */
/* ------------------------------------------------------------------ */

export function computeStats(doc) {
  const params = paramsOf(doc);
  const episodes = [];
  const sceneTable = [];
  const byCharacter = new Map(); // C01 → { lines: [...], chars }

  for (const ep of doc?.episodes ?? []) {
    let dlg = 0;
    let act = 0;
    let lines = 0;
    (ep?.scenes ?? []).forEach((sc, idx) => {
      const sec = sceneSeconds(sc, params);
      dlg += sec.dialogue;
      act += sec.action;
      let lineCount = 0;
      for (const b of sc?.flow ?? []) {
        if (typeof b?.line !== 'string') continue;
        lineCount++;
        lines++;
        const key = b.speaker ?? '?';
        if (!byCharacter.has(key)) byCharacter.set(key, { lines: [], chars: 0 });
        const entry = byCharacter.get(key);
        entry.lines.push({ ep: ep.ep, sceneIndex: idx + 1, sceneId: sc.sceneId, line: b.line, delivery: b.delivery ?? '' });
        entry.chars += lineChars(b.line);
      }
      sceneTable.push({
        ep: ep.ep, index: idx + 1, sceneId: sc.sceneId, lighting: sc.lighting ?? '',
        characters: sc.characters ?? [], props: sc.props ?? [],
        lineCount, estSeconds: sec.total,
      });
    });
    episodes.push({
      ep: ep.ep,
      target: ep.targetSeconds,
      est: r1(dlg + act),
      dialogueSeconds: r1(dlg),
      actionSeconds: r1(act),
      lines,
      sceneCount: (ep?.scenes ?? []).length,
    });
  }

  const totals = {
    episodes: episodes.length,
    scenes: sceneTable.length,
    lines: episodes.reduce((n, e) => n + e.lines, 0),
    estSeconds: r1(episodes.reduce((n, e) => n + e.est, 0)),
    targetSeconds: episodes.reduce((n, e) => n + (e.target ?? 0), 0),
    dialogueSeconds: r1(episodes.reduce((n, e) => n + e.dialogueSeconds, 0)),
  };

  const castLines = [...byCharacter.entries()]
    .map(([id, v]) => ({ id, count: v.lines.length, chars: v.chars, lines: v.lines }))
    .sort((a, b) => b.count - a.count);

  return { params, episodes, sceneTable, castLines, totals };
}

/* ------------------------------------------------------------------ */
/* 质量门                                                               */
/* ------------------------------------------------------------------ */
/*
 * 与仓库里其他 skill 同一主张：checklist 是代码，不是给模型读的文字。
 * 需要上游对账的门（角色 / 场景与光照 / 爽点认领）在没给上游文件时
 * 明说跳过——静默通过和撒谎只差一步。
 */

const thText = (s) => typeof s === 'string' && s.trim();
/** 动作描述必须是叙述体——台词只能进 dialogue 字段，混进 action 就没法计秒。 */
const QUOTE_RE = /「|」|『|』|“|”/;

/**
 * 判定为「人物台词混进 action」的引号区间（门与修复端共用的唯一判据）。
 *
 * ★ 方向翻转（根治，2026-11-17）：旧判据是「默认所有引号都是台词，除非命中
 *   画内载体词表（72 词 + 7 类引号豁免）」——
 *   载体是开放集（文件名/屏幕/短信/告示/便签/弹窗…无穷无尽），每部新剧都冒新词，
 *   只能不停加白名单（打地鼠），而且加词还会误放行真台词。
 *
 *   新判据反过来：一对引号只有在「说话动词 + 说话人」引出时才算台词——
 *   说话动词是**封闭集**（汉语里就那么些：说/道/问/喊/朗读…），不随剧本变化；
 *   其余（任何载体的画内文字）默认放行，无需任何词表。
 *
 *   代价与取舍：没有说话动词引出的裸台词（如 action 只写「快跑」）会被漏判。
 *   但那种形态修复端本来也认不出说话人（安错音色比门红着更糟，红线），
 *   放行不损失 TTS——它本来就进不去 dialogue。
 *
 * 公文体豁免：朗读/宣读/背诵引出、且内容是公文体（≥10 字含逗号）的引号，
 * 是「被宣读的文书」不是人物说话 → 画内文字，放行。口语短句（「我爱你。」）
 * 不豁免，照拦照搬。
 */
const PUBLIC_READ_VERBS = new Set(['朗读', '宣读', '背诵', '念出']);
const isPublicDoc = (inner) => String(inner ?? '').length >= 10 && /[，,；;]/.test(String(inner));
const dialogueQuoteSpans = (text) => {
  const s = String(text ?? '');
  const out = [];
  for (const sp of quoteSpans(s)) {
    const attr = findAttribution(s, sp.start);
    if (!attr) continue;                                   // 没有说话动词+说话人 → 画内文字
    if (PUBLIC_READ_VERBS.has(attr.verb) && isPublicDoc(sp.inner)) continue;
    out.push({ ...sp, attr });
  }
  return out;
};

/**
 * action 里是否混进了「人物台词」（只有这种才违规）。
 * 与 fix-prose 共用 dialogueQuoteSpans：只有「说话动词+说话人」引出的引号
 * 才算台词；其余（任何载体的画内文字）放行。
 */
const hasNarratedDialogue = (action) => dialogueQuoteSpans(action).length > 0;

export function gateReport(doc, ctx = {}) {
  const gates = [];
  const add = (id, label, ok, detail = '') => gates.push({ id, label, ok, detail });
  const eps = Array.isArray(doc?.episodes) ? doc.episodes : [];
  const params = paramsOf(doc);
  // 角色登记名表（outline 优先、cast 兜底）：flow-cast 门用它认文本里的角色名
  const flowCastNameIdx = charNameIndex(ctx);
  const flowCastSeen = new Set();
  // 角色 id → 名字：正文里混写 C01 的门用它（id 只该出现在 speaker 字段）
  const proseIdIdx = charIdIndex(ctx);
  const proseIdSeen = new Set();
  const stats = computeStats(doc);
  const bad = { duration: [], density: [], lineLen: [], speaker: [], hook: [], hookOpen: [], noAction: [], prose: [], proseIds: [], beats: [], chars: [], scenes: [], flowCast: [] };

  for (const [i, ep] of eps.entries()) {
    const st = stats.episodes[i];
    const label = `第 ${ep?.ep} 集`;

    // 时长预算：写超写欠都在这层拦，别流到生成环节才发现
    if (ep?.targetSeconds > 0) {
      const lo = ep.targetSeconds * (1 - params.tolerance);
      const hi = ep.targetSeconds * (1 + params.tolerance);
      const _under = underBy(st.est, lo);
      const _over = overBy(st.est, hi);
      if (_under > 0) bad.duration.push(`${label}欠 ${r1(_under)} 秒（估 ${st.est}s / 目标 ${ep.targetSeconds}s）`);
      if (_over > 0) bad.duration.push(`${label}超 ${r1(_over)} 秒（估 ${st.est}s / 目标 ${ep.targetSeconds}s）`);
    }

    // 台词密度：台词太少 + 动作拍太多 = 时间被动作吃掉，成片只剩画面没有信息。
    // 旧口径只看总时长，于是「26 拍动作 + 44 字台词」也能过（实测老片对白密度
    // 只有行业基准的 1/3，观众听到的台词整整少三分之二）。
    // 下限/上限由目标时长推导，与 webapp/creative.py 的 _min_chars / _max_beats 同源。
    if (ep?.targetSeconds > 0) {
      const minChars = Math.round(ep.targetSeconds * 1.9);
      // 动作上限按「目标值 + 与时长门同一档 ±15% 容差」判：提示词给的是目标（0.5 占比），
      // 模型少给一两拍是常态，卡死在整数值上会为了 1 拍反复重写整集。
      const maxActs = Math.max(6, Math.floor(((ep.targetSeconds * 0.5) / params.actionSeconds)
        * (1 + params.tolerance)));
      let acts = 0;
      let dchars = 0;
      for (const sc of ep?.scenes ?? []) {
        for (const b of sc?.flow ?? []) {
          if (typeof b?.line === 'string') dchars += lineChars(b.line);
          else if (typeof b?.action === 'string') acts += 1;
        }
      }
      if (dchars < minChars) bad.density.push(`${label}台词只有 ${dchars} 字，下限 ${minChars} 字`);
      if (acts > maxActs) bad.density.push(`${label}动作 ${acts} 拍，上限 ${maxActs} 拍`);
    }

    // 开场钩子与结尾悬念：说明必须落在纸面
    if (!thText(ep?.hook) || !thText(ep?.cliff)) bad.hook.push(label);

    // 钩子不是标签是第一拍：hookBeat 认领具象落在哪一拍，必须在全集前几拍内。
    // 只有说明没有认领，就会出现「钩子说皮箱、开场拍了八拍雾」的衔接断裂
    {
      const hb = ep?.hookBeat;
      if (!Array.isArray(hb) || hb.length !== 2 || !Number.isInteger(hb[0]) || !Number.isInteger(hb[1])) {
        bad.hookOpen.push(`${label}缺 hookBeat（[场, 拍]，认领钩子具象的位置）`);
      } else {
        const scene = ep?.scenes?.[hb[0] - 1];
        if (!scene || hb[1] < 1 || hb[1] > (scene.flow ?? []).length) {
          bad.hookOpen.push(`${label}的 hookBeat [${hb[0]}, ${hb[1]}] 指向不存在的节拍`);
        } else {
          let pos = hb[1];
          for (let i = 0; i < hb[0] - 1; i++) pos += (ep.scenes[i]?.flow ?? []).length;
          if (pos > params.hookWindow) {
            bad.hookOpen.push(`${label}的钩子落在本集第 ${pos} 拍，超出本集前 ${params.hookWindow} 拍——冷开场先给钩子的具象`);
          }
        }
      }
    }

    for (const sc of ep?.scenes ?? []) {
      const cast = new Set(sc?.characters ?? []);
      let hasAction = false;
      for (const b of sc?.flow ?? []) {
        if (typeof b?.action === 'string') {
          hasAction = true;
          if (hasNarratedDialogue(b.action)) bad.prose.push(`${label} ${sc?.sceneId ?? '?'}`);
          // 动作文本里写了本场没登记的角色名（含两名字粘连）= 角色串味
          if (flowCastNameIdx.size > 0 && cast.size > 0) {
            const text = b.action;
            const hits = scanNames(text, flowCastNameIdx);
            for (const [hi, m] of hits.entries()) {
              if (!isForeignName(text, m, cast, hits, hi)) continue;
              const gluedTo = hits.filter((x, xi) => xi !== hi && x.id !== m.id
                && ((xi < hi && x.end === m.start) || (xi > hi && x.start === m.end)))
                .map((x) => x.name);
              const gluedNote = gluedTo.length ? `（与「${gluedTo.join('、')}」粘连）` : '';
              const msg = `${label} ${sc?.sceneId ?? '?'}「${m.name}」${gluedNote}不在本场人物 ${[...cast].join('/')} 里`;
              // 同一场同一角色名只报一次（一拍一句会刷屏，细节在 fix-flow-cast 里逐拍给）
              if (!flowCastSeen.has(msg)) {
                flowCastSeen.add(msg);
                bad.flowCast.push(msg);
              }
            }
          }
        }
        if (typeof b?.line === 'string') {
          if (lineChars(b.line) > params.maxLineChars) {
            bad.lineLen.push(`${label}「${b.line.slice(0, 12)}…」${lineChars(b.line)} 字`);
          }
          if (b.speaker !== 'VO' && !cast.has(b.speaker)) {
            bad.speaker.push(`${label} ${sc?.sceneId ?? '?'} 的「${b.speaker}」不在本场人物里`);
          }
        }
        // 正文里写角色 id（C01…）：剧本要给 TTS／分镜／生图读，id 不是人话。
        // 混写会让同一个人「一会叫平安、一会叫 C01」，提示词里模型认不出是谁。
        if (proseIdIdx.size > 0) {
          for (const f of PROSE_FIELDS) {
            const t = b?.[f];
            if (typeof t !== 'string' || !t) continue;
            for (const h of findCharIdHits(t, proseIdIdx.keys())) {
              const msg = `${label} ${sc?.sceneId ?? '?'} 的 ${f} 写成「${h.id}」`;
              if (proseIdSeen.has(msg)) continue;
              proseIdSeen.add(msg);
              bad.proseIds.push(`${msg}（正文写名字「${proseIdIdx.get(h.id)}」）`);
            }
          }
        }
      }
      // 纯对白无动作的场 = 广播剧，生成时没有画面可写
      if ((sc?.flow ?? []).length > 0 && !hasAction) bad.noAction.push(`${label} ${sc?.sceneId ?? '?'}`);
    }
  }

  // ---- 需要上游对账的门 ----
  const outline = ctx.outline ?? null;
  const art = ctx.art ?? null;

  if (outline) {
    const charIds = new Set((outline.characters ?? []).map((c) => c.id));
    for (const ep of eps) {
      for (const sc of ep?.scenes ?? []) {
        for (const id of sc?.characters ?? []) {
          if (!charIds.has(id)) bad.chars.push(`第 ${ep.ep} 集 ${sc.sceneId ?? '?'} 的 ${id}`);
        }
      }
      // 爽点认领：大纲说这一集有的爆点，剧本必须认领
      const due = [...new Set((outline.beats ?? []).filter((b) => b.episode === ep.ep).map((b) => b.type))];
      const claimed = new Set(ep?.beatsClaimed ?? []);
      for (const t of due) if (!claimed.has(t)) bad.beats.push(`第 ${ep.ep} 集缺「${t}」`);
    }
  }

  if (art) {
    const sceneMap = new Map((art.scenes ?? []).map((s) => [s.id, s]));
    const propIds = new Set((art.props ?? []).map((p) => p.id));
    for (const ep of eps) {
      for (const sc of ep?.scenes ?? []) {
        const ref = sceneMap.get(sc?.sceneId);
        if (!ref) {
          bad.scenes.push(`第 ${ep.ep} 集引用了不存在的场景 ${sc?.sceneId}`);
        } else if (thText(sc?.lighting) && !(ref.lighting ?? []).some((l) => l.state === sc.lighting)) {
          bad.scenes.push(`第 ${ep.ep} 集 ${sc.sceneId} 的光照「${sc.lighting}」没在美术设定里登记`);
        }
        for (const pid of sc?.props ?? []) {
          if (!propIds.has(pid)) bad.scenes.push(`第 ${ep.ep} 集引用了不存在的道具 ${pid}`);
        }
      }
    }
  }

  const SKIP_OUTLINE = '未提供 outline.json，本门跳过（视为通过）';
  const SKIP_ART = '未提供 art.json，本门跳过（视为通过）';

  add('duration', `每集时长在目标 ±${Math.round(params.tolerance * 100)}% 内`, eps.length > 0 && bad.duration.length === 0, bad.duration.join('；'));
  add('dialogue-density', '台词字数是时长的 1.9 倍以上，动作拍不超过总时长 50%',
    eps.length > 0 && bad.density.length === 0, bad.density.join('；'));
  add('line-length', `单句台词 ≤ ${params.maxLineChars} 字`, bad.lineLen.length === 0, bad.lineLen.join('；'));
  add('speaker', '说话人在本场人物里，或明确标画外音 VO', bad.speaker.length === 0, bad.speaker.join('；'));
  add('flow-cast', '动作文本里的角色名都属于本场人物（无角色串味／名字粘连）',
    bad.flowCast.length === 0,
    flowCastNameIdx.size === 0 ? '未提供 outline/cast，本门跳过（视为通过）' : bad.flowCast.join('；'));
  add('hook-cliff', '每集开场钩子与结尾悬念都落在纸面', eps.length > 0 && bad.hook.length === 0, bad.hook.join('；'));
  add('hook-open', `钩子的具象在本集前 ${params.hookWindow} 拍内兑现（hookBeat 认领）`, eps.length > 0 && bad.hookOpen.length === 0, bad.hookOpen.join('；'));
  add('has-action', '每场至少一个动作节拍——纯对白的场是广播剧', eps.length > 0 && bad.noAction.length === 0, bad.noAction.join('；'));
  add('action-prose', '动作描述叙述体，台词只进 dialogue 字段', bad.prose.length === 0, bad.prose.join('；'));
  add('prose-char-id', '正文写角色名，不写 C01 这类内部 id（speaker 字段除外）',
    proseIdIdx.size === 0 ? true : bad.proseIds.length === 0,
    proseIdIdx.size === 0 ? '未提供 outline/cast，本门跳过（视为通过）' : bad.proseIds.join('；'));
  add('beats-claimed', '大纲爽点逐集认领', bad.beats.length === 0, outline ? bad.beats.join('；') : SKIP_OUTLINE);
  add('refs-characters', '角色引用对账大纲', bad.chars.length === 0, outline ? bad.chars.join('；') : SKIP_OUTLINE);
  add('refs-scenes', '场景／光照／道具对账美术设定', bad.scenes.length === 0, art ? bad.scenes.join('；') : SKIP_ART);

  return gates;
}

/* ------------------------------------------------------------------ */
/* validate                                                            */
/* ------------------------------------------------------------------ */

export function validateScript(doc, ctx = {}) {
  const problems = [];
  const p = (msg) => problems.push(msg);
  if (!doc || typeof doc !== 'object') return ['script.json 不是对象'];

  if (!thText(doc.source)) p('缺少 source（剧名/书名）');
  const eps = doc.episodes;
  if (!Array.isArray(eps) || eps.length === 0) {
    p('episodes 为空');
    return problems;
  }

  const seen = new Set();
  for (const ep of eps) {
    const label = `第 ${ep?.ep ?? '?'} 集`;
    if (!Number.isInteger(ep?.ep) || ep.ep < 1) p(`${label}的 ep 必须是正整数`);
    if (seen.has(ep?.ep)) p(`集号 ${ep.ep} 重复`);
    seen.add(ep?.ep);
    if (!(ep?.targetSeconds > 0)) p(`${label}缺 targetSeconds（目标秒数，来自大纲的单集时长）`);
    if (!Array.isArray(ep?.beatsClaimed)) p(`${label}缺 beatsClaimed（认领的爽点，可为空数组）`);
    if (!Array.isArray(ep?.scenes) || ep.scenes.length === 0) {
      p(`${label}没有场次`);
      continue;
    }
    ep.scenes.forEach((sc, i) => {
      const sLabel = `${label}第 ${i + 1} 场`;
      if (!/^S\d{2,}$/.test(sc?.sceneId ?? '')) p(`${sLabel} sceneId 必须是 S01 这种格式`);
      if (!Array.isArray(sc?.characters)) p(`${sLabel}缺 characters（本场人物，空镜给空数组）`);
      if (!Array.isArray(sc?.flow) || sc.flow.length === 0) p(`${sLabel}的节拍流为空`);
      for (const b of sc?.flow ?? []) {
        const isAction = typeof b?.action === 'string';
        const isLine = typeof b?.line === 'string';
        if (isAction === isLine) {
          p(`${sLabel}有节拍既不是动作也不是台词（action 与 line 二选一）`);
          continue;
        }
        if (isAction && !b.action.trim()) p(`${sLabel}有空动作节拍`);
        if (isLine) {
          if (!b.line.trim()) p(`${sLabel}有空台词`);
          if (!thText(b.speaker)) p(`${sLabel}有台词缺 speaker`);
        }
      }
    });
  }

  for (const g of gateReport(doc, ctx)) {
    if (!g.ok) p(`质量门未过：${g.label}${g.detail ? `（${g.detail}）` : ''}`);
  }
  return problems;
}

/* ------------------------------------------------------------------ */
/* fix-gates — ④ 时长门的确定性修复端                                    */
/* ------------------------------------------------------------------ */
/*
 * 为什么需要：时长门（duration）是 ±15% 估算门。主流程 ④ 已有 LLM 定向补拍／裁剪
 * 闭环（webapp/creative.py::_extend/_trim_script_agnes），但 LLM 产出长度波动大、
 * 多集混合时容易删错集／删过头，跑满 3 轮仍可能残留一两个超标的集。修复端就是
 * 这道「LLM 没收敛时的确定性兜底」，与 ① 大纲 fixGates、⑦ fixRecipes 同构。
 *
 * 红线（不可越）：
 *  1. 只修「超上限」——欠时长一律不补。确定性造动作＝注水重复，正是门自己禁止的。
 *  2. 只删动作节拍，绝不碰台词（台词是信息），不改 targetSeconds、不放宽 tolerance、
 *     不改估算参数（charsPerSecond/actionSeconds）——那都是伪造过门，不是修复。
 *  3. 每删一拍都跑全门 gateReport 复检：只有「duration 确实变好 且 其它门零退化」
 *     才保留这一删，否则立刻回滚。这一条自动兜住 hook-open（钩子拍位／前 3 拍窗口）、
 *     has-action（每场至少一个动作）、speaker、beats-claimed 等所有连锁——不需要
 *     在这里手数每条规则，质量门引擎本身就是护栏。
 *  4. 删不动（无安全拍／删到下限仍超）如实进 unresolved，交回 LLM 重切，不硬删硬凑。
 *
 * 候选拍顺序：按动作字数升序（最短＝最可能是低信息量的过场／重复描写先删），但注意
 * 这只是「尝试顺序」，真正能否删由第 3 条的全门复检裁定——即使最短拍若正卡在钩子
 * 位或删后触发别的门退化，也会被回滚，跳过它继续试下一个。
 */
export function fixGates(doc, ctx = {}) {
  const removed = [];
  const unresolved = [];
  if (!doc || !Array.isArray(doc?.episodes)) {
    return { doc, removed, unresolved: ['script.json 无 episodes，无法修复'] };
  }
  const params = paramsOf(doc);
  const eps = doc.episodes;
  // 语义降权：带情绪／表演／关键道具线索的动作拍，删它损失的信息大，排序时靠后。
  // 只影响「先试删谁」的顺序，不是硬禁删——最终能否删仍由全门复检裁定。
  const MEANINGFUL = /抬头|低头|眼神|目光|眼眶|瞳孔|瞥|泪|眉|唇|嘴角|脸色|神色|表情|笑|愣|怔|攥|握紧|收紧|发抖|颤|屏息|呼吸|点头|摇头|伸手|掏出|抓起|夺过|按下|翻开|递给|看向|盯着|紧绷|一凛/;
  const weight = (action) => (MEANINGFUL.test(action) ? 1 : 0);
  const estOf = (ep) => computeStats({ episodes: [ep], params: doc.params }).episodes[0].est;
  // 「其它门零退化」= 删前后逐门 ok 状态完全一致（不要求原本就全 ok，
  // 这样即使输入里别的门红着，也只拦「被这一删弄更红」的情况）。
  const otherSig = (gates) => gates.filter((g) => g.id !== 'duration').map((g) => `${g.id}:${g.ok}`).join('|');

  for (let ei = 0; ei < eps.length; ei++) {
    const ep = eps[ei];
    if (!(ep?.targetSeconds > 0)) continue;
    const hi = ep.targetSeconds * (1 + params.tolerance);
    // 每集独立算估时（不跨集、不用 max）——这是相对旧 _trim_script_agnes 的关键修正。
    if (!(overBy(estOf(ep), hi) > 0)) continue; // 欠时或达标都不动：欠时不伪造，达标无需修

    const label = `第 ${ep.ep} 集`;
    let epRemoved = 0;
    let guards = 0;

    // 循环：每轮基于「当前」flow 重新收集候选、只删一拍、全门复检。
    // 删成功后带着最新 flow 重进下一轮——彻底避开「预收集索引删一拍就漂移」的坑；
    // 接受判据用「本集估时下降 + 其它门签名不变」，不用全局 duration 门
    //（那个门跨集聚合，本集达标但别的集还超时会死锁，导致本集一拍都不敢删）。
    while (estOf(ep) > hi && guards++ < 500) {
      const estBefore = estOf(ep);
      const sigBefore = otherSig(gateReport(doc, ctx));
      const candidates = [];
      for (let si = 0; si < (ep.scenes ?? []).length; si++) {
        const sc = ep.scenes[si];
        const flow = sc?.flow ?? [];
        const isLastScene = si === (ep.scenes?.length ?? 0) - 1;
        const hb = Array.isArray(ep.hookBeat) ? ep.hookBeat : null;
        const actionN = flow.filter((b) => typeof b?.action === 'string' && typeof b?.line !== 'string').length;
        if (flow.length <= 2 || actionN <= 1) continue; // 删了会伤结构／has-action（每场至少一个动作）
        for (let bi = 0; bi < flow.length; bi++) {
          const b = flow[bi];
          if (typeof b?.action !== 'string' || typeof b?.line === 'string') continue; // 只动作拍，绝不动台词
          if (bi === 0 || bi === flow.length - 1) continue; // 场景首／尾拍不动（首尾常担钩子／转场／悬念）
          if (isLastScene && bi === flow.length - 1) continue;
          // hookBeat [场(1-based), 拍(1-based)]：钩子认领拍不删，免得钩子漂移／索引错位。
          if (hb && hb[0] === si + 1 && bi === hb[1] - 1) continue;
          candidates.push({ si, bi, len: lineChars(b.action), w: weight(b.action) });
        }
      }
      // 尝试顺序：先删「无情绪／道具线索的纯环境／位移废话」（w=0），同级再按最短优先。
      // 只是顺序——能否真删由下面的「本集改善 + 其它门零退化」裁定；带信息拍排最后，
      // 只有删无可删时才会轮到它，尽量保住表演与关键动作。
      candidates.sort((a, b) => a.w - b.w || a.len - b.len || a.si - b.si || a.bi - b.bi);

      let deletedThisRound = false;
      for (const c of candidates) {
        const flow = ep.scenes[c.si].flow;
        const savedBeat = flow[c.bi];
        flow.splice(c.bi, 1);
        const sigAfter = otherSig(gateReport(doc, ctx));
        const estAfter = estOf(ep);
        if (estAfter < estBefore && sigAfter === sigBefore) {
          removed.push({ ep: ep.ep, sceneIndex: c.si + 1, beatIndex: c.bi, action: savedBeat.action, estAfter });
          epRemoved += 1;
          deletedThisRound = true;
          break; // 保留这一删，带最新 flow 重进 while
        }
        flow.splice(c.bi, 0, savedBeat); // 这一删没改善或伤到别的门 → 回滚，试下一个候选
      }
      if (!deletedThisRound) break; // 没有任何安全拍可删 → 停，报 unresolved
    }

    const after = estOf(ep);
    if (overBy(after, hi) > 0) {
      unresolved.push(
        `${label}仍超 ${r1(overBy(after, hi))} 秒（估 ${after}s / 上限 ${r1(hi)}s）：` +
        `${epRemoved === 0 ? '无安全可删的动作拍（避免误伤钩子／台词／每场动作）' : `已删 ${epRemoved} 拍仍超`}，` +
        `确定性不删台词、不放宽目标，交回 LLM 精简台词或重切`,
      );
    }
  }

  return { doc, removed, unresolved };
}

/* ------------------------------------------------------------------ */
/* fix-prose — ④ action-prose 门的确定性修复端                          */
/* ------------------------------------------------------------------ */
/*
 * 为什么需要：action-prose 门（动作必须是叙述体、台词只进 dialogue 字段）
 * 以前只有诊断、没有修复端——LLM 一旦把引号台词写进动作，这道门就永久红着：
 * 时长闭环修不了它（那是另一个门），流水线只能整本重跑（实测同一 run 连报 6 次未过）。
 *
 * 红线（与 fix-gates 同构）：
 *  1. 只做「结构搬运」，不做语义改写：把动作里混进的引号台词原样搬进 dialogue 字段，
 *     一个字都不改。改写是 LLM 的活，确定性端不碰。
 *  2. 说话人判不出来就不动：如实报未修、交回 LLM。猜错＝把台词安到别人头上
 *     ＝TTS 用错音色，比门红着更糟。
 *  3. 每搬一次都跑全门 gateReport 复检：其它门任一退化、或把时长带内的集推出目标带、
 *     立刻回滚——搬台词会改估时（动作拍 2.5s → 台词字数 ÷ 4.5），不能把时长门带崩。
 *     已在带外的集不归这道门管（那是时长门的活），护栏只拦「把没问题的搞坏」。
 *  4. 不放松任何阈值：不改 targetSeconds、不改 tolerance、不放宽单句字数上限。
 */

/** 成对引号片段（带位置）——只认门判据同源的那几种引号。 */
const quoteSpans = (text) => {
  const out = [];
  const re = /[「『“"]([^」』”"]*)[」』”"]/g;
  let m;
  while ((m = re.exec(String(text ?? ''))) !== null) {
    out.push({ start: m.index, end: m.index + m[0].length, inner: m[1] });
  }
  return out;
};

/** 说话动词。长的排前面——「喊道」要整个命中，不能只切出「道」。 */
const SPEECH_VERBS = [
  '说道', '喊道', '问道', '答道', '开口', '嘟囔', '嘀咕', '嚷道', '出言', '接话',
  '朗读', '宣读', '背诵', '念出',
  '说', '道', '喊', '叫', '问', '答', '念', '哼', '骂', '斥', '吼', '劝', '嚷', '叹',
];

/** 表演提示词：剥名字时顺手摘出来，搬进台词拍的 delivery。长的排前面。 */
const DELIVERY_HINTS = [
  '压低嗓子', '轻声地', '沉声地', '低声地', '大声地', '慢悠悠', '急匆匆', '颤巍巍',
  '轻声', '高声', '大声', '低声', '沉声', '冷声', '厉声', '狠声', '哑声', '小声',
  '失声', '颤声', '怒声', '压低', '放缓', '放轻', '提高', '笑着', '冷笑', '苦笑',
  '哑着', '念叨', '喃喃', '尖叫', '低吼', '怒吼', '大喊', '慢慢', '缓缓', '急促',
  '淡淡', '冷冷', '忽然', '突然', '立刻',
];

/** 名字 / 代词可用的字符集。 */
const NAME_CHARS = /[一-龥A-Za-z0-9·]/;

/**
 * 单字数词/量词——「一道」「一声」「一阵」里的「道/声/阵」是量词，不是说话动词；
 * 剥出来的「一」也不是人名。不排掉就会把「一道嗓音传来『够了』」判成「一」在说话。
 */
const NUMERAL_ONLY_RE = /^[一二三四五六七八九十百千万几两半数]$/;

/**
 * 非人称发声线索：句子里没有可认领的人物，但明确在说「有个声音传出来」。
 * 这类引号里是**画外音（VO）**，必须进 dialogue 才能配音，不是画内文字。
 * 只收「发声体 + 传播」的封闭集，不收载体词（文件名/屏幕/便签那些照旧放行）。
 */
const VOICE_CUE_RE = /(嗓音|声音|人声|话音|语声|传音|呼喊|喊声|吼声|笑声|哭声|歌声|低语|传来|响起|回荡|飘来)/;

/**
 * 从引号往前找说话人归属。allowedStart 之前的内容不许用来认领——
 * 归属必须在引号所在的句子里（或紧邻的、只有归属的上一句），否则会把
 * 上一句的话安到这一句头上（「老周说「甲」，苏晓「乙」」不能算成老周说的）。
 */
const findAttribution = (text, quoteStart, allowedStart = 0) => {
  const winStart = Math.max(allowedStart, quoteStart - 24);
  let pre = text.slice(winStart, quoteStart);
  // 不跨句：句末标点之后是另一句话，不能算作这句台词的归属
  let cut = -1;
  for (const ch of ['。', '！', '？']) {
    const i = pre.lastIndexOf(ch);
    if (i > cut) cut = i;
  }
  if (cut >= 0) pre = pre.slice(cut + 1);
  const base = winStart + (text.slice(winStart, quoteStart).length - pre.length);
  // 最靠右的说话动词；end 相同取更长的（他喊道 → 命中「喊道」而不是「道」）
  let best = null;
  for (const v of SPEECH_VERBS) {
    const i = pre.lastIndexOf(v);
    if (i < 0) continue;
    const cand = { verb: v, start: base + i, end: base + i + v.length };
    if (!best || cand.end > best.end || (cand.end === best.end && cand.verb.length > best.verb.length)) best = cand;
  }
  if (best) {
    const before = text.slice(0, best.start);
    const m = before.match(new RegExp(`${NAME_CHARS.source}+$`));
    if (m) {
      const rawName = m[0];
      // 剥表演提示词：「他低声」→ 名字「他」+ 语气「低声」
      let name = rawName;
      let delivery = '';
      for (;;) {
        const hit = DELIVERY_HINTS.find((h) => name.length >= h.length && name.endsWith(h));
        if (!hit) break;
        delivery = delivery ? `${hit}，${delivery}` : hit;
        name = name.slice(0, name.length - hit.length);
      }
      // 剥剩「一」「三」这类数词 = 命中的是「一道」「三声」里的量词，不是人名
      if (name && !NUMERAL_ONLY_RE.test(name)) {
        return { name, delivery, rawStart: best.start - rawName.length, verb: best.verb };
      }
    }
  }
  // 没有可认领的人名，但同句里明确「有声音传来」→ 画外音。引号里的话照搬进
  // dialogue（speaker 记 VO），动作里那半句「一道苍老嗓音从天穹传来」原样保留。
  if (VOICE_CUE_RE.test(pre)) {
    return { name: 'VO', delivery: '', rawStart: best ? best.start : quoteStart, verb: best ? best.verb : '' };
  }
  return null;
};

/** 角色 id → 名字（outline 优先、cast 兜底）。正文只认名字，id 是给机器用的。 */
const charIdIndex = (ctx) => {
  const map = new Map();
  const add = (id, name) => {
    if (typeof id === 'string' && id.trim() && typeof name === 'string' && name.trim() && !map.has(id.trim())) {
      map.set(id.trim(), name.trim());
    }
  };
  for (const c of ctx?.outline?.characters ?? []) add(c?.id, c?.name);
  const castList = Array.isArray(ctx?.cast) ? ctx.cast : (ctx?.cast?.characters ?? []);
  for (const c of castList) add(c?.id, c?.name);
  return map;
};

/**
 * 在正文里找角色 id（C01…）。边界按「前后不接字母数字」算——
 * SC01／ABC01／C012 都不算，避免误伤场景号与其它编号。
 */
const findCharIdHits = (text, ids) => {
  const s = String(text ?? '');
  const hits = [];
  for (const id of ids) {
    let from = 0;
    for (;;) {
      const i = s.indexOf(id, from);
      if (i < 0) break;
      const prev = s[i - 1] ?? '';
      const next = s[i + id.length] ?? '';
      if (!/[A-Za-z0-9_]/.test(prev) && !/[A-Za-z0-9]/.test(next)) {
        hits.push({ id, start: i, end: i + id.length });
      }
      from = i + id.length;
    }
  }
  return hits.sort((a, b) => a.start - b.start);
};

/** 需要写人话的正文三字段（speaker 除外——它本来就该是 id）。 */
const PROSE_FIELDS = ['action', 'line', 'delivery'];

/** 角色登记名 → id（outline 优先，cast 兜底，别名一并收）。 */
const charNameIndex = (ctx) => {
  const idx = new Map();
  const add = (id, names) => {
    if (!id) return;
    for (const n of names ?? []) {
      if (typeof n === 'string' && n.trim() && !idx.has(n.trim())) idx.set(n.trim(), id);
    }
  };
  for (const c of ctx?.outline?.characters ?? []) add(c?.id, [c?.name, ...(c?.aliases ?? [])]);
  const castList = Array.isArray(ctx?.cast) ? ctx.cast : (ctx?.cast?.characters ?? []);
  for (const c of castList) add(c?.id, [c?.name, ...(c?.aliases ?? [])]);
  return idx;
};

/**
 * 本集登记过的角色 id 集合（来自 outline.episodes[].characterIds）。
 * 用途：区分「本集角色只是漏登记进这场」vs「真·别的集角色串味进来」。
 * 只有能**确认**某 id 属于本集时才放行「补登记」；拿不到本集名单就返回空集，
 * 走原来的替换/交回 LLM 路径，绝不瞎补。
 */
const episodeCharSet = (ctx, epNo) => {
  const eps = ctx?.outline?.episodes ?? [];
  const out = new Set();
  for (const e of eps) {
    if (e && (Number(e.ep) === epNo || Number(e.episode) === epNo)) {
      for (const id of e.characterIds ?? []) {
        if (typeof id === 'string' && id.trim()) out.add(id.trim());
      }
      break;
    }
  }
  return out;
};

/* ------------------------------------------------------------------ */
/* flow-cast — 动作文本里的角色名必须属于本场人物                        */
/* ------------------------------------------------------------------ */
/*
 * 为什么需要：曾经出现过一整集的动作拍写的是「执法长老玄衡叟大步走下石阶」
 * ——C04(执法长老) 与 C03(玄衡叟) 是两个不同角色，被生成模型焊成一个人，
 * 后面几拍干脆整段写成「玄衡叟…」，而本场 cast 只有 C01/C02/C04。
 * 原校验门只核对 `b.speaker`（台词说话人）在不在 cast 里，从不看动作文本，
 * 于是这种串味一路放行到分镜、到关键帧，站位/角色全错。
 *
 * 判据：扫动作文本里出现的登记角色名，若该角色的 id 不在本场 cast 里 → 违规。
 * 两字名（平安/如意）本身就是常用词，只认「主语句位」（拍首或标点后）以降误报；
 * 三字及以上（玄衡叟/执法长老）才无条件认；但两个名字零间隔粘连一律算违规。
 * 只扫 action，不扫 line —— 台词里提到别人是正常的。
 */

/** 常见「人名当普通词」的固定搭配，命中就不算角色名。 */
const NAME_FALSE_FRIENDS = [
  '平安无事', '平安夜', '平安喜乐', '平安回来', '平安顺遂',
  '如意算盘', '如意郎君', '称心如意', '吉祥如意', '万事如意',
];

/** 主语句位：拍首，或紧跟在标点/空白之后。 */
const SUBJECT_BREAK = /[，。；：、！？…—\s「」『』（）()《》〈〉"'“”‘’]/;

/**
 * 媒体语境词：名字出现在手机/视频/录音等媒体载体里（屏幕亮着「赵凯」、
 * 视频通话里的陈敬山、录音里林玥的声音）——人没物理在场，只是出现在
 * 影像/文字/声音里，不算角色串味。命中点前后 6 字符窗口内出现这些词即豁免。
 * 窗口取 6 字：实测「屏幕亮着"赵凯"两个字」的「屏幕」离命中点 5 字、「视频里」3 字、
 * 「手机」1~2 字，6 字够宽而不至于把同拍不相干的词误算进来。
 * 注意：这是**放行**方向（漏词顶多把真串味放过，不会把媒体里的名字误拦），
 * 与 NAME_FALSE_FRIENDS 同为白名单。
 * 刻意不收「镜头」：它后面跟的名字往往就是画框里**物理在场**的人
 * （「镜头拉远，赵凯站在门口」），收进来会把真串味全放掉。
 * 「画面」只按 ±6 窗口放行（「画面里陈敬山」「画面放大到陈敬山」都是素材/回放），
 * 不做整拍豁免，避免「画面切黑，某人在场」被整拍放过。
 */
const MEDIA_CONTEXT_WORDS = [
  '手机', '屏幕', '来电', '通话', '视频', '录音', '语音', '听筒', '免提',
  '画面', '照片', '截图', '短信', '微信', '邮件', '影像', '闪回',
  '监控', '录像', '回放', '直播', '电话',
];

/**
 * 整拍级媒体标记：出现即说明这一整拍是素材/回放画面（时间码只在放录像时出现），
 * 名字离它多远都算在画面里。只收「时间码」这种自身就蕴含播放语义的词——
 * 「视频」「监控」不收（「陆沉点开视频，赵凯的手机在桌上震动」里赵凯是真在场）。
 */
const MEDIA_WHOLE_BEAT_WORDS = ['时间码'];

/**
 * 名字后面直接跟「的+设备」= 这台设备就在现场（「赵凯的手机在桌上震动」），
 * 说的是物件不是媒体里的人，不享受媒体豁免。用来挡「手机」这类词被滥用。
 */
const MEDIA_DEVICE_POSSESS = /^的(手机|电话|号码|微信|邮箱|短信|语音|录像|录音|照片|视频|朋友圈)/;

const inMediaContext = (text, start, name) => {
  if (MEDIA_DEVICE_POSSESS.test(text.slice(start + name.length))) return false;
  if (MEDIA_WHOLE_BEAT_WORDS.some((w) => text.includes(w))) return true;
  const from = Math.max(0, start - 6);
  const to = Math.min(text.length, start + name.length + 6);
  const win = text.slice(from, to);
  return MEDIA_CONTEXT_WORDS.some((w) => win.includes(w));
};

/**
 * 在 action 文本里扫出登记角色名（最长匹配优先，避免「执法长老」被切成「长老」）。
 * 返回 [{ name, id, start, end }]，按出现顺序；前一条 end === 后一条 start 即「粘连」。
 */
const scanNames = (text, nameIdx) => {
  const s = String(text ?? '');
  if (!s || !nameIdx || nameIdx.size === 0) return [];
  const names = [...nameIdx.keys()].filter(Boolean).sort((a, b) => b.length - a.length);
  const out = [];
  let i = 0;
  while (i < s.length) {
    let hit = '';
    for (const nm of names) {
      if (s.startsWith(nm, i)) { hit = nm; break; }
    }
    if (hit) {
      out.push({ name: hit, id: nameIdx.get(hit), start: i, end: i + hit.length });
      i += hit.length;
    } else {
      i += 1;
    }
  }
  return out;
};

/** 命中固定搭配（如「平安无事」）时，这个位置不是角色名。 */
const insideFalseFriend = (text, start, name) => NAME_FALSE_FRIENDS.some((phrase) => {
  const at = phrase.indexOf(name);
  if (at < 0) return false;
  const begin = start - at;
  return begin >= 0 && text.slice(begin, begin + phrase.length) === phrase;
});

/**
 * 一条匹配是否该报违规（= 写了个不在本场人物里的角色名）。
 * cast: Set<角色 id>；matches/idx 用于判粘连。
 */
const isForeignName = (text, m, cast, matches, idx) => {
  if (!m?.id) return false;
  if (cast.has(m.id)) return false;                        // 本场人物，正常
  const prevGlued = idx > 0 && matches[idx - 1].end === m.start;
  const nextGlued = idx < matches.length - 1 && matches[idx + 1].start === m.end;
  if (prevGlued || nextGlued) return true;                 // 两个名字焊在一起，一律算问题
  if (insideFalseFriend(text, m.start, m.name)) return false;
  // 媒体载体里的名字：人没物理在场，只是出现在屏幕/通话/录音/照片里，不算串味
  if (inMediaContext(text, m.start, m.name)) return false;
  if (m.name.length >= 3) return true;                     // 三字以上基本不可能是普通词
  return m.start === 0 || SUBJECT_BREAK.test(text[m.start - 1] ?? '');  // 两字名只认主语句位
};

/** 把名字对上本场角色；对不上就返回 null（不猜）。 */
const resolveSpeaker = (name, sceneChars, nameIdx, prevSpeaker) => {
  if (!name) return null;
  // 画外音不是「猜是谁」：文本已明说声音来自场外/无人认领，speaker 记 VO（门与渲染都认）
  if (name === 'VO') return { id: 'VO', how: '画外音' };
  const ids = (sceneChars ?? []).filter((x) => typeof x === 'string');
  if (!ids.length) return null;
  const direct = nameIdx.get(name);
  if (direct && ids.includes(direct)) return { id: direct, how: '名字匹配' };
  // 近似名：「文远」→「周文远」，只在唯一命中时才算
  const cands = [];
  for (const [nm, id] of nameIdx) {
    if (!ids.includes(id)) continue;
    if (nm.length > name.length && (nm.endsWith(name) || nm.startsWith(name))) cands.push({ id, nm });
  }
  if (cands.length === 1) return { id: cands[0].id, how: `名字近似匹配「${cands[0].nm}」` };
  // 代词：场景只有一个角色时没有歧义；否则用上一句台词的说话人
  if (/^[他她它]$/.test(name)) {
    if (ids.length === 1) return { id: ids[0], how: '场景唯一角色' };
    if (prevSpeaker && ids.includes(prevSpeaker)) return { id: prevSpeaker, how: '按上一句台词的说话人推定' };
  }
  return null;
};

/** 代词兜底：最近一句台词的说话人——但中间若出现了别的角色名，就不能算。 */
const pronounPrevSpeaker = (flow, index, sceneChars, nameIdx) => {
  let j = index - 1;
  while (j >= 0 && typeof flow[j]?.line !== 'string') j -= 1;
  if (j < 0) return null;
  const speaker = flow[j]?.speaker;
  if (!speaker || !sceneChars.includes(speaker)) return null;
  for (let k = j + 1; k < index; k += 1) {
    const a = String(flow[k]?.action ?? '');
    for (const [nm, id] of nameIdx) {
      if (nm.length < 2 || id === speaker) continue;
      if (a.includes(nm)) return null; // 中间换人了，代词指不准 → 不猜
    }
  }
  return speaker;
};

/** 清理搬完台词后剩下的标点残渣。 */
const tidyAction = (s) => String(s ?? '')
  .replace(/[，,、；;：:]{2,}/g, '，')
  .replace(/^[，,、；;：:\s]+/, '')
  .replace(/[，,、；;：:。！？!?\s]+$/, '')
  .trim();

/** 归属短语独占一段（「老周说，」）时，可以整段搬走，不留半截。 */
const PURE_ATTR_RE = /^[一-龥A-Za-z0-9·]{1,12}(说道|喊道|问道|答道|开口|嘟囔|嘀咕|嚷道|说|道|喊|叫|问|答|念|哼|骂|斥|吼|劝|嚷)[：:，,]*$/;

/**
 * 为一个动作拍规划「把台词搬进 dialogue」的方案。
 * 判不了就返回 { ok:false, reason }——如实报未修，不猜。
 */
const planProseFix = (action, sc, flow, beatIndex, nameIdx, params) => {
    const text = String(action ?? '');
    // 门与修复端共用同一判据：只有「说话动词+说话人」引出的引号才算台词。
    // 画内文字（任何载体）连门都不会红，这里自然也不会碰它——原文一个字不改。
    const dialogue = dialogueQuoteSpans(text);
    if (!dialogue.length) return { ok: false, reason: '没有可判定的台词引号' };

    const lines = [];
    const removals = [];
    for (const sp of dialogue) {
      const attr = sp.attr;
      if (!attr) return { ok: false, reason: '引号前找不到说话人（没有说话动词）' };
      const prev = /^[他她它]$/.test(attr.name)
        ? pronounPrevSpeaker(flow, beatIndex, sc?.characters ?? [], nameIdx)
        : null;
      const resolved = resolveSpeaker(attr.name, sc?.characters, nameIdx, prev);
      if (!resolved) return { ok: false, reason: `说话人「${attr.name}」对不上本场人物` };
      const inner = sp.inner.trim();
      if (!inner) return { ok: false, reason: '引号里是空的' };
      if (lineChars(inner) > params.maxLineChars) {
        return { ok: false, reason: `台词 ${lineChars(inner)} 字，超过单句上限 ${params.maxLineChars} 字` };
      }
      lines.push({ speaker: resolved.id, line: inner, delivery: attr.delivery, how: resolved.how });
      // 删掉：引号本身；归属短语独占一段时（"老周说，"）整段一起搬走，不留半截
      const attrSpan = text.slice(attr.rawStart, sp.start);
      const start = PURE_ATTR_RE.test(attrSpan) ? attr.rawStart : sp.start;
      removals.push({ start, end: sp.end });
    }

  // 按位置倒序删，避免下标漂移
  removals.sort((a, b) => b.start - a.start);
  let rest = text;
  for (const r of removals) rest = rest.slice(0, r.start) + rest.slice(r.end);
  // 剩下一堆标点 = 这拍本来就是这句话 → 整拍换成台词拍（拍位不变，hookBeat 不用改）
  const bare = rest.replace(/[。，、；;：:！？!?\s「」『』“”"']/g, '');
  const newAction = bare ? tidyAction(rest) : '';
  return { ok: true, lines, newAction };
};

/**
 * line-length 门的确定性修复端。
 *
 * 超长台词（> maxLineChars 字）按中文句读切分：句号/问号/叹号/分号处断开，
 * 断出来的每句独立成拍，说话人不变。**不改一个字**——只是把一句话按句读
 * 拆成几句，语义与 TTS 音色都不受影响。
 * 拆不开的（整句内部没有任何句读、或拆完仍超长）如实报未修，交回 LLM 重写——
 * 擅自截断会丢内容，比门红着更糟。
 * 返回 { doc, fixed, unresolved }；doc 就地改（与 fixGates / fixProse 同构）。
 */
export function fixLines(doc, ctx = {}) {
  const fixed = [];
  const unresolved = [];
  if (!doc || !Array.isArray(doc?.episodes)) {
    return { doc, fixed, unresolved: ['script.json 无 episodes，无法修复'] };
  }
  const params = paramsOf(doc);

  /** 按句读切成若干段；每段不超过上限；切不动返回 null。 */
  const splitByPunctuation = (line, limit) => {
    // 在句读处切开，标点跟着前一句走
    const raw = String(line ?? '');
    const parts = [];
    let buf = '';
    for (const ch of raw) {
      buf += ch;
      if ('。！？!?；;'.includes(ch)) {
        parts.push(buf);
        buf = '';
      }
    }
    if (buf.trim()) parts.push(buf);
    if (parts.length < 2) return null;                 // 没有句读 → 拆不动
    // 逐段检查长度；有超长段就整体放弃（避免半拆半留）
    if (parts.some((p) => lineChars(p) > limit)) return null;
    return parts.map((p) => p.trim()).filter(Boolean);
  };

  for (const ep of doc.episodes) {
    for (const sc of ep?.scenes ?? []) {
      const flow = sc?.flow;
      if (!Array.isArray(flow)) continue;
      const newFlow = [];
      for (const beat of flow) {
        if (typeof beat?.line !== 'string' || lineChars(beat.line) <= params.maxLineChars) {
          newFlow.push(beat);
          continue;
        }
        const parts = splitByPunctuation(beat.line, params.maxLineChars);
        if (!parts) {
          unresolved.push(
            `第 ${ep.ep} 集 ${sc.sceneId}「${String(beat.line).slice(0, 16)}…」`
            + `${lineChars(beat.line)} 字，无句读可切（拆分就会丢内容），交回 LLM 重写`);
          newFlow.push(beat);
          continue;
        }
        for (const p of parts) {
          newFlow.push({ ...beat, line: p });
        }
        fixed.push({
          ep: ep.ep,
          sceneId: sc.sceneId,
          before: beat.line,
          after: parts,
        });
      }
      if (newFlow.length !== flow.length) {
        sc.flow = newFlow;
      }
    }
  }
  return { doc, fixed, unresolved };
}

/**
 * action-prose 门的确定性修复端。
 * 返回 { doc, fixed, unresolved }；doc 就地改（与 fixGates / fixRecipes 同构）。
 */
export function fixProse(doc, ctx = {}) {
  const fixed = [];
  const unresolved = [];
  if (!doc || !Array.isArray(doc?.episodes)) {
    return { doc, fixed, unresolved: ['script.json 无 episodes，无法修复'] };
  }
  const params = paramsOf(doc);
  const nameIdx = charNameIndex(ctx);
  const tried = new WeakSet();

  const estOf = (ep) => computeStats({ episodes: [ep], params: doc.params }).episodes[0].est;
  /**
   * 本集是否落在目标带内。护栏只防「把没问题的搞坏」：
   * 已在带外的集不归这里管（那是时长门的活），只要别把它从带内推到带外。
   */
  const bandOk = (ep) => {
    if (!(ep?.targetSeconds > 0)) return true;
    const est = estOf(ep);
    const lo = ep.targetSeconds * (1 - params.tolerance);
    const hi = ep.targetSeconds * (1 + params.tolerance);
    return est >= lo - DUR_EPS && est <= hi + DUR_EPS;
  };
  // 与本次修复同源的门不参与「别的门退化」判定：搬台词本就会改动作叙述（action-prose）
  // 和台词字数（dialogue-density），把它们算进去会让每一次合法的搬动都被判成退化而回滚。
  const otherSig = (gates) => gates
    .filter((g) => g.id !== 'action-prose' && g.id !== 'dialogue-density')
    .map((g) => `${g.id}:${g.ok}`).join('|');
  const proseCount = (gates) => (gates.find((g) => g.id === 'action-prose')?.detail ?? '')
    .split('；').filter((s) => s.trim()).length;

  /** 下一个还混着真台词的动作拍（跳过试过的）。 */
  const findTarget = () => {
    for (const ep of doc.episodes) {
      for (const sc of ep?.scenes ?? []) {
        for (const beat of sc?.flow ?? []) {
          if (tried.has(beat)) continue;
          if (typeof beat?.action !== 'string') continue;
          if (!hasNarratedDialogue(beat.action)) continue;
          return { ep, sc, beat };
        }
      }
    }
    return null;
  };

  for (let guard = 0; guard < 300; guard += 1) {
    const target = findTarget();
    if (!target) break;
    const { ep, sc, beat } = target;
    const idx = sc.flow.indexOf(beat);
    const plan = planProseFix(beat.action, sc, sc.flow, idx, nameIdx, params);
    const shortLabel = `第 ${ep.ep} 集 ${sc.sceneId}「${String(beat.action).slice(0, 16)}…」`;
    if (!plan.ok) {
      tried.add(beat);
      unresolved.push(`${shortLabel}${plan.reason}，交回 LLM`);
      continue;
    }

    // 快照（回滚用）：数组浅拷——节拍对象保持同一批引用，tried 标记才认得
    const flowBackup = sc.flow.slice();
    const actionBackup = beat.action;
    const hbBackup = Array.isArray(ep.hookBeat) ? [...ep.hookBeat] : null;
    const gatesBefore = gateReport(doc, ctx);
    const sigBefore = otherSig(gatesBefore);
    const proseBefore = proseCount(gatesBefore);
    const bandBefore = doc.episodes.map((e) => bandOk(e));

    // 落地：动作还剩内容就保留动作拍并把台词插在后面；整拍就是台词就原地换成台词拍（拍位不变）
    const lineBeats = plan.lines.map((l) => ({
      speaker: l.speaker,
      line: l.line,
      ...(l.delivery ? { delivery: l.delivery } : {}),
    }));
    if (plan.newAction) {
      beat.action = plan.newAction;
      sc.flow.splice(idx + 1, 0, ...lineBeats);
    } else {
      sc.flow.splice(idx, 1, ...lineBeats);
    }
    // hookBeat 跟着拍位走：插在原拍之后，后面的拍号顺延
    if (hbBackup && plan.newAction && Array.isArray(ep.hookBeat)) {
      const scIdx1 = (ep.scenes ?? []).indexOf(sc) + 1;
      if (ep.hookBeat[0] === scIdx1 && ep.hookBeat[1] >= idx + 2) {
        ep.hookBeat = [ep.hookBeat[0], ep.hookBeat[1] + lineBeats.length];
      }
    }

    // 复检：其它门零退化 + 没有把带内的集推出时长带 + 本门确实变好
    const gatesAfter = gateReport(doc, ctx);
    const bandAfter = doc.episodes.map((e) => bandOk(e));
    const okOthers = otherSig(gatesAfter) === sigBefore;
    const okBand = bandAfter.every((ok, i) => ok || !bandBefore[i]);
    const okProse = proseCount(gatesAfter) < proseBefore;
    if (!okOthers || !okBand || !okProse) {
      sc.flow.length = 0;
      sc.flow.push(...flowBackup);
      beat.action = actionBackup;
      if (hbBackup) ep.hookBeat = hbBackup;
      tried.add(beat);
      const why = !okOthers ? '搬完会让别的质量门退化' : (!okBand ? '搬完会把时长带内的集推出目标带' : '搬完本门仍没过');
      unresolved.push(`${shortLabel}${why}，已回滚，交回 LLM`);
      continue;
    }

    fixed.push({
      ep: ep.ep,
      sceneId: sc.sceneId,
      beatIndex: idx + 1,
      speaker: plan.lines.map((l) => `${l.speaker}(${l.how})`).join('、'),
      lines: plan.lines.map((l) => l.line).join(' / '),
    });
  }

  return { doc, fixed, unresolved };
}

/* ------------------------------------------------------------------ */
/* fix-flow-cast — flow-cast 门的确定性修复端                            */
/* ------------------------------------------------------------------ */
/*
/**
 * prose-char-id 门的确定性修复端。
 *
 * 为什么需要：生成模型写戏时会在正文里混用角色 id（「C01与C02背靠背」）和人名
 * （「如意咬紧牙关」），同一个人一会叫平安一会叫 C01。剧本往下游走时，分镜/生图
 * 提示词里出现 "C01" 模型根本不认，出图人物就飘。这不是文风问题，是数据形态问题。
 *
 * 做法：id → 名字是 cast/outline 里的**一一映射**，替换是纯字典查表，
 * 不改一个字、不碰 speaker 字段（它本来就该是 id）。判不出（没给 outline/cast）
 * 就如实报，不动任何文本。
 */
export function fixCharIds(doc, ctx = {}) {
  const fixed = [];
  const unresolved = [];
  if (!doc || !Array.isArray(doc?.episodes)) {
    return { doc, fixed, unresolved: ['script.json 无 episodes，无法修复'] };
  }
  const idIdx = charIdIndex(ctx);
  if (!idIdx.size) {
    return { doc, fixed, unresolved: ['未提供 outline／cast，认不出角色 id，无法修复'] };
  }
  const ids = [...idIdx.keys()];
  for (const ep of doc.episodes) {
    for (const sc of ep?.scenes ?? []) {
      for (const b of sc?.flow ?? []) {
        if (!b || typeof b !== 'object') continue;
        for (const f of PROSE_FIELDS) {
          const t = b[f];
          if (typeof t !== 'string' || !t) continue;
          const hits = findCharIdHits(t, ids);
          if (!hits.length) continue;
          let out = '';
          let cur = 0;
          const used = [];
          for (const h of hits) {
            out += t.slice(cur, h.start) + idIdx.get(h.id);
            cur = h.end;
            used.push(idIdx.get(h.id));
          }
          out += t.slice(cur);
          b[f] = out;
          fixed.push({
            ep: ep.ep, sceneId: sc.sceneId, field: f, before: t, after: out,
            names: [...new Set(used)],
          });
        }
      }
    }
  }
  return { doc, fixed, unresolved };
}

/**
 * fix-flow-cast — 角色串味门的确定性修复端
 * 为什么需要：flow-cast 只诊断、不修复的话，这个门一旦红就只能整本重跑。
 * 但「角色串味」和「名字粘连」里有一类是可以确定性判定的，交回 LLM 太浪费。
 *
 * 只做两件能判定的事（与 fix-prose 同构的红线：不改语义、判不出就不动）：
 *  1. 粘连：同一拍里「本场人物的名字 + 非本场人物的名字」焊在一起（如
 *     「执法长老玄衡叟」）——本场人物已经指明了是谁，把多余那个名字删掉即可，
 *     一个字都不改写。
 *  2. 替换：这一拍里已经出现了**唯一一个**本场人物的名字，而另有一个外来名字
 *     在同一拍里当主语用——按「本场人物才是这场戏的演员」把它换成本场那个名字。
 * 判不出来的一律不动、如实报 unresolved 交回 LLM（猜错＝把别人的动作安到另一人身上，
 * 比门红着更糟）：
 *  - 这一拍里没有任何本场人物名（如整拍写「玄衡叟居高临下」），无从得知该是谁；
 *  - 这一拍里出现多个不同的本场人物名，指向不唯一。
 *
 * 护栏与 fix-prose 一致：每改一拍都跑全门 gateReport 复检，其它门任一退化或把
 * 时长带内的集推出目标带，立刻回滚并交回 LLM；不放松任何阈值。
 */
export function fixFlowCast(doc, ctx = {}) {
  const fixed = [];
  const unresolved = [];
  if (!doc || !Array.isArray(doc?.episodes)) {
    return { doc, fixed, unresolved: ['script.json 无 episodes，无法修复'] };
  }
  const nameIdx = charNameIndex(ctx);
  if (nameIdx.size === 0) {
    return { doc, fixed, unresolved: ['拿不到角色名表（无 outline.json／cast），本门跳过'] };
  }
  const params = paramsOf(doc);
  const estOf = (ep) => computeStats({ episodes: [ep], params: doc.params }).episodes[0].est;
  const bandOk = (ep) => {
    if (!(ep?.targetSeconds > 0)) return true;
    const est = estOf(ep);
    const lo = ep.targetSeconds * (1 - params.tolerance);
    const hi = ep.targetSeconds * (1 + params.tolerance);
    return est >= lo - DUR_EPS && est <= hi + DUR_EPS;
  };
  const otherSig = (gates) => gates.filter((g) => g.id !== 'flow-cast').map((g) => `${g.id}:${g.ok}`).join('|');
  const castCount = (gates) => (gates.find((g) => g.id === 'flow-cast')?.detail ?? '')
    .split('；').filter((s) => s.trim()).length;

  /** 一拍里的修复方案：能判定就返回新文本，否则给原因。 */
  const planBeat = (text, cast) => {
    const hits = scanNames(text, nameIdx);
    const foreign = hits.filter((m, i) => isForeignName(text, m, cast, hits, i));
    if (foreign.length === 0) return { ok: false, reason: '无外来角色名' };
    const local = [...new Map(hits.filter((m, i) => !isForeignName(text, m, cast, hits, i))
      .map((m) => [m.id, m])).values()];
    const localNames = new Set(local.map((m) => m.name));

    // 逐处处理：从后往前替换，位置不会被打乱
    let out = text;
    const edits = [];
    const unjudged = [];
    for (const m of [...foreign].sort((a, b) => b.start - a.start)) {
      const gluedToLocal = hits.some((x) => x.id !== m.id && x.start !== m.start
        && ((x.end === m.start && x.start < m.start) || (x.start === m.end)));
      if (gluedToLocal) {
        edits.push({ kind: 'drop', name: m.name, start: m.start, end: m.end });
        continue;
      }
      if (localNames.size === 1) {
        const keep = [...localNames][0];
        edits.push({ kind: 'replace', name: m.name, keep, start: m.start, end: m.end });
        continue;
      }
      unjudged.push({ name: m.name, id: m.id });
    }
    for (const e of edits.sort((a, b) => b.start - a.start)) {
      out = out.slice(0, e.start) + (e.kind === 'replace' ? e.keep : '') + out.slice(e.end);
    }
    out = out.replace(/^\s*([，。；、])/, '$1').replace(/\s{2,}/g, ' ').trim();
    return { ok: true, text: out, edits, unjudged };
  };

  for (const ep of doc.episodes) {
    for (const sc of ep?.scenes ?? []) {
      const cast = new Set(sc?.characters ?? []);
      if (cast.size === 0) continue;

      // ── 第一步：把「本集角色但漏登记进这场」的外来名补进本场 characters（零改字）──
      // 根因（实测 EP6 S01 赵凯）：大纲这一集 characterIds 里有 C04、crowdPlan 也写明
      // 「赵凯在走廊点头带过」，剧本照此把赵凯写进了动作，却漏把他登记进本场。
      // 这种外来名**不该替换/删除**（改成「陆沉迎面走来」是自指怪句），正确修法是补登记。
      // 只补能**确认**属于本集的 id（在本集 characterIds 里）；别集角色不进，留给替换/交 LLM。
      const epChars = episodeCharSet(ctx, ep.ep);
      if (epChars.size > 0) {
        const sceneFlows = sc.flow ?? [];
        const missing = new Set();
        for (const beat of sceneFlows) {
          if (typeof beat?.action !== 'string') continue;
          const text = beat.action;
          const hits = scanNames(text, nameIdx);
          for (let hi = 0; hi < hits.length; hi++) {
            const m = hits[hi];
            if (!m.id) continue;
            if (!isForeignName(text, m, cast, hits, hi)) continue;
            // 粘连的名字（前后零间隔又焊着另一个名字）走不了「补登记」——那是
            // 两个角色被写成一个人的问题，交给逐拍的 drop/replace 处理，这里跳过。
            const prevGlued = hi > 0 && hits[hi - 1].end === m.start;
            const nextGlued = hi < hits.length - 1 && hits[hi + 1].start === m.end;
            if (prevGlued || nextGlued) continue;
            if (epChars.has(m.id)) missing.add(m.id);
          }
        }
        const toRegister = [...missing];
        if (toRegister.length > 0 && Array.isArray(sc.characters)) {
          const repBefore = gateReport(doc, ctx);
          const flowBefore = (repBefore.find((g) => g.id === 'flow-cast')?.detail ?? '')
            .split('；').filter((s) => s.trim()).length;
          const othersBefore = repBefore.filter((g) => g.id !== 'flow-cast')
            .map((g) => `${g.id}:${g.ok}`).join('|');
          const orig = sc.characters.slice();
          for (const id of toRegister) sc.characters.push(id);
          const repAfter = gateReport(doc, ctx);
          const flowAfter = (repAfter.find((g) => g.id === 'flow-cast')?.detail ?? '')
            .split('；').filter((s) => s.trim()).length;
          const othersAfter = repAfter.filter((g) => g.id !== 'flow-cast')
            .map((g) => `${g.id}:${g.ok}`).join('|');
          // 补登记只会让 flow-cast 违规变少、绝不引入新违规；别门不变才保留，否则回滚
          if (othersAfter === othersBefore && flowAfter <= flowBefore) {
            // beatIndex=null：补登记是「整场」层面的改动，不指向某一拍（别写成第 0 拍）
            fixed.push({ ep: ep.ep, sceneId: sc.sceneId, beatIndex: null,
                         edits: toRegister.map((id) => `补登记本场人物 ${id}`).join('、'),
                         after: `本场人物 → ${sc.characters.join('/')}` });
            // 让后续逐拍替换逻辑也把这些角色当「本场人物」
            for (const id of toRegister) cast.add(id);
          } else {
            sc.characters = orig;   // 补登记让别门退化或本门没变少 → 回滚，交回 LLM
          }
        }
      }

      for (const [bi, beat] of (sc?.flow ?? []).entries()) {
        if (typeof beat?.action !== 'string') continue;
        const plan = planBeat(beat.action, cast);
        if (!plan.ok) continue;
        const shortLabel = `第 ${ep.ep} 集 ${sc.sceneId} 第 ${bi + 1} 拍「${String(beat.action).slice(0, 14)}…」`;
        if (plan.edits.length === 0) {
          const names = [...new Map(plan.unjudged.map((x) => [x.name, x])).values()]
            .map((x) => `「${x.name}」${x.id ? `(${x.id})` : ''}`).join('、');
          unresolved.push(`${shortLabel}${names}不在本场人物（${[...cast].join('/')}）里：`
            + '要么改正动作文本、要么把该角色补进本场 characters，交回 LLM 定夺');
          continue;
        }

        const backup = beat.action;
        const gatesBefore = gateReport(doc, ctx);
        const sigBefore = otherSig(gatesBefore);
        const castBefore = castCount(gatesBefore);
        const bandBefore = doc.episodes.map((e) => bandOk(e));

        beat.action = plan.text;

        const gatesAfter = gateReport(doc, ctx);
        const bandAfter = doc.episodes.map((e) => bandOk(e));
        const okOthers = otherSig(gatesAfter) === sigBefore;
        const okBand = bandAfter.every((ok, i) => ok || !bandBefore[i]);
        const okCast = castCount(gatesAfter) < castBefore;
        if (!okOthers || !okBand || !okCast) {
          beat.action = backup;
          const why = !okOthers ? '会让别的质量门退化' : (!okBand ? '会把时长带内的集推出目标带' : '本门仍未过');
          unresolved.push(`${shortLabel}${why}，已回滚，交回 LLM`);
          continue;
        }

        fixed.push({
          ep: ep.ep,
          sceneId: sc.sceneId,
          beatIndex: bi + 1,
          edits: plan.edits.map((e) => (e.kind === 'drop'
            ? `删「${e.name}」`
            : `「${e.name}」→「${e.keep}」`)).join('、'),
          after: plan.text,
        });
        if (plan.unjudged.length) {
          const names = [...new Map(plan.unjudged.map((x) => [x.name, x])).values()]
            .map((x) => `「${x.name}」${x.id ? `(${x.id})` : ''}`).join('、');
          unresolved.push(`${shortLabel}${names}不在本场人物（${[...cast].join('/')}）里：`
            + '要么改正动作文本、要么把该角色补进本场 characters，交回 LLM 定夺');
        }
      }
    }
  }

  return { doc, fixed, unresolved };
}

/* ------------------------------------------------------------------ */
/* seed — 从 outline.json 确定性预填骨架                                 */
/* ------------------------------------------------------------------ */
/*
 * 目标秒数、钩子、悬念、该集爽点在大纲里都是现成的——这些事实不让
 * 模型重新想。scenes 留空给模型写戏。
 */

export function seedFromOutline(outline, epRange = null) {
  // 单集时长统一按秒：webapp 写入的 secondsPerEpisode 优先（整数，无浮点误差）；
  // 老大纲只有 minutesPerEpisode 时按 ×60 兜底，行为不变。
  const p = outline?.params ?? {};
  const perEp = Number(p.secondsPerEpisode) > 0
    ? Math.round(Number(p.secondsPerEpisode))
    : Math.round((p.minutesPerEpisode ?? 3) * 60);
  const inRange = (n) => !epRange || (n >= epRange[0] && n <= epRange[1]);
  const episodes = (outline?.episodes ?? [])
    .filter((e) => inRange(e.ep))
    .map((e) => ({
      ep: e.ep,
      targetSeconds: perEp,
      hook: e.hook ?? '',
      cliff: e.suspense ?? '',
      beatsClaimed: [...new Set((outline.beats ?? []).filter((b) => b.episode === e.ep).map((b) => b.type))],
      scenes: [],
      // 从大纲搬来的参考，写完删掉也行
      seedNote: `大纲梗概：${e.synopsis ?? ''}　候选场景：${(e.sceneIds ?? []).join('、')}　人物：${(e.characterIds ?? []).join('、')}`,
    }));
  return { source: outline?.source ?? '', episodes };
}

/* ------------------------------------------------------------------ */
/* slug                                                                */
/* ------------------------------------------------------------------ */

export function slug(name) {
  const cleaned = String(name)
    .trim()
    .replace(/[\s/\\:*?"<>|·]+/g, '-')
    .replace(/^-+|-+$/g, '');
  return cleaned || 'script';
}

/* ------------------------------------------------------------------ */
/* render — 界面文案                                                    */
/* ------------------------------------------------------------------ */
/*
 * 内置 zh / en 两套，全部界面文案收在这张表里。
 * 质量门的 label/detail 是 validate/checkup 的诊断文案，保持中文，不在此列。
 */

/* 门标签与「跳过」提示的英文映射：质量门面板是报告的一部分，出英文报告时
 * 这里做展示层翻译——gateReport 的逻辑与中文诊断文案一行不动（CLI 仍是中文）。
 * 动态阈值由门自己算，映射里只写固定语义；未命中的 id 回落到原标签。 */
const GATE_LABELS_EN = {
  'duration': 'Episode duration within ±{0}% of target',
  'dialogue-density': 'Dialogue at least 1.9× the target seconds; action beats under 50% of it',
  'line-length': 'Every line ≤ {0} characters',
  'speaker': 'Speaker is in the scene cast, or explicitly marked V.O.',
  'flow-cast': 'Character names in action text all belong to the scene cast (no role bleed / glued names)',
  'hook-cliff': 'Hook and cliffhanger on paper for every episode',
  'hook-open': 'The hook\'s concrete image lands within the first {0} beats (claimed by hookBeat)',
  'has-action': 'At least one action beat per scene — a dialogue-only scene is radio drama',
  'action-prose': 'Action in narrative prose; dialogue only in dialogue entries',
  'prose-char-id': 'Prose uses character names, not internal ids like C01 (speaker field excluded)',
  'beats-claimed': 'Outline beats claimed per episode',
  'refs-characters': 'Character references audited against the outline',
  'refs-scenes': 'Scenes / lighting / props audited against the art bible',
};
const GATE_SKIPS_EN = {
    '未提供 outline.json，本门跳过（视为通过）': 'outline.json not provided — gate skipped (treated as passing)',
    '未提供 art.json，本门跳过（视为通过）': 'art.json not provided — gate skipped (treated as passing)',
    '未提供 script.json，本门跳过（视为通过）': 'script.json not provided — gate skipped (treated as passing)',
    '未提供 outline/cast，本门跳过（视为通过）': 'outline/cast not provided — gate skipped (treated as passing)',
    '未提供 cast.json，本门跳过（视为通过）': 'cast.json not provided — gate skipped (treated as passing)',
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
    kicker: '剧本',
    docTitle: (s, a, b) => `${s} · 剧本${a === b ? `（第 ${a} 集）` : `（第 ${a}–${b} 集）`}`,
    epHead: (n) => `第 ${n} 集`,
    epRange: (a, b) => (a === b ? `第 ${a} 集` : `第 ${a}–${b} 集`),
    exportJson: '导出 JSON',
    gates: '质量门',
    gatesPass: '全部通过',
    gatesFail: (n) => `${n} 项未过`,
    gatePill: (okN, total) => `质量门 ${okN} / ${total}`,
    kpi: {
      eps: '集数', epsSub: (sc) => `${sc} 场戏`,
      time: '预估总时长', timeSub: (t) => `目标 ${t}`,
      lines: '台词', linesSub: (sec) => `约 ${sec} 秒对白`,
      dlgRatio: '台词占比', dlgRatioSub: '其余是画面与动作',
      avgScene: '平均每场', avgSceneSub: '换景是统计不是门——AI 换景不要钱',
    },
    secTiming: '时长仪表',
    secScript: '分集剧本',
    secSceneTable: '场次总表',
    secCastLines: '台词本',
    secGates: '质量门',
    timingNote: (tol) => `绿带 = 目标 ±${tol}%；台词按语速折算，动作按节拍估时`,
    scriptNote: '一排两集 · 场次信息超高自动截断，点开看全部',
    sceneTableNote: '自动汇总 · 模型不写',
    castLinesNote: '按角色聚合 · 列表最多显示 6 行可滚动 · 直接对接 TTS 批量生成',
    hookLabel: '开场钩子',
    hookAt: (sc, b) => `第 ${sc} 场第 ${b} 拍兑现`,
    voiceBtn: '音色提示词',
    cliffLabel: '结尾悬念',
    beatsLabel: '认领爽点',
    estLabel: (est, target) => `预估 ${est} 秒 / 目标 ${target} 秒`,
    sceneHead: (i) => `第 ${i} 场`,
    voLabel: '画外音',
    lightingLabel: '光照',
    showScenes: '▾ 展开全部场次',
    hideScenes: '▴ 收起场次',
    sceneCols: ['集', '场', '场景', '光照', '人物', '台词句数', '估秒'],
    castCols: ['角色', '台词句数', '字数', '约合秒数'],
    copyAllLines: '复制全部台词',
    copy: '复制', copied: '已复制', copyFailed: '复制失败',
    lineRef: (ep, i) => `E${String(ep).padStart(2, '0')} 第 ${i} 场`,
    dlgSec: (s) => `${s} 秒`,
    fmtMin: (m, s) => `${m} 分 ${s} 秒`,
    overBy: (s) => `超 ${s} 秒`,
    underBy: (s) => `欠 ${s} 秒`,
    legendDlg: '台词', legendAct: '动作', legendBand: '目标区间',
    unitLines: '句', unitSec: '秒',
    castMeta: (count, chars, sec) => `${count} 句 · ${chars} 字 · 约 ${sec} 秒`,
    castProps: (c, p) => (p ? `人物：${c}　道具：${p}` : `人物：${c}`),
    sep: '、',
    colon: '：',
    paren: (s) => `（${s}）`,
    colophon: '剧本由模型依据大纲与美术设定生成，时长与引用由脚本确定性检查。分镜与首帧提示词是下一层的事，不在本报告里。',
  },
  en: {
    langCode: 'en',
    kicker: 'Script',
    docTitle: (s, a, b) => `${s} · Script${a === b ? ` (Episode ${a})` : ` (Episodes ${a}–${b})`}`,
    epHead: (n) => `Episode ${n}`,
    epRange: (a, b) => (a === b ? `Episode ${a}` : `Episodes ${a}–${b}`),
    exportJson: 'Export JSON',
    gates: 'Quality gates',
    gatesPass: 'All passed',
    gatesFail: (n) => `${n} failed`,
    gatePill: (okN, total) => `Quality gates ${okN} / ${total}`,
    kpi: {
      eps: 'Episodes', epsSub: (sc) => `${sc} scenes`,
      time: 'Estimated runtime', timeSub: (t) => `target ${t}`,
      lines: 'Lines', linesSub: (sec) => `~${sec}s of dialogue`,
      dlgRatio: 'Dialogue ratio', dlgRatioSub: 'the rest is picture and action',
      avgScene: 'Avg per scene', avgSceneSub: 'scene changes are a statistic, not a gate — AI scene changes are free',
    },
    secTiming: 'Duration gauge',
    secScript: 'Episode scripts',
    secSceneTable: 'Scene table',
    secCastLines: 'Line book',
    secGates: 'Quality gates',
    timingNote: (tol) => `green band = target ±${tol}%; dialogue at reading speed, action per beat`,
    scriptNote: 'two episodes per row · tall scene areas clip, expand to see all',
    sceneTableNote: 'computed, never hand-written',
    castLinesNote: 'grouped by character · lists show 6 rows and scroll · feeds straight into batch TTS',
    hookLabel: 'Cold open hook',
    hookAt: (sc, b) => `lands at scene ${sc}, beat ${b}`,
    voiceBtn: 'Voice prompt',
    cliffLabel: 'Cliffhanger',
    beatsLabel: 'Beats claimed',
    estLabel: (est, target) => `est. ${est}s / target ${target}s`,
    sceneHead: (i) => `Scene ${i}`,
    voLabel: 'V.O.',
    lightingLabel: 'Lighting',
    showScenes: '▾ Show all scenes',
    hideScenes: '▴ Collapse scenes',
    sceneCols: ['Ep', 'Scene', 'Setting', 'Lighting', 'Cast', 'Lines', 'Est. sec'],
    castCols: ['Character', 'Lines', 'Chars', 'Est. seconds'],
    copyAllLines: 'Copy all lines',
    copy: 'Copy', copied: 'Copied', copyFailed: 'Copy failed',
    lineRef: (ep, i) => `E${String(ep).padStart(2, '0')} scene ${i}`,
    dlgSec: (s) => `${s}s`,
    fmtMin: (m, s) => `${m}m ${s}s`,
    overBy: (s) => `${s}s over`,
    underBy: (s) => `${s}s under`,
    legendDlg: 'Dialogue', legendAct: 'Action', legendBand: 'Target band',
    unitLines: 'lines', unitSec: 's',
    castMeta: (count, chars, sec) => `${count} lines · ${chars} chars · ~${sec}s`,
    castProps: (c, p) => (p ? `Cast: ${c} · Props: ${p}` : `Cast: ${c}`),
    sep: ', ',
    colon: ': ',
    paren: (s) => ` (${s})`,
    colophon: 'Script written by the model against the outline and art bible; durations and references checked deterministically by script. Storyboarding and first-frame prompts belong to the next layer, not this report.',
  },
};

export const tOf = (lang) => {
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

/** 显示名：给了上游映射就用名字，否则裸 ID。 */
function namer(ctx = {}, t = tOf()) {
  const charName = new Map((ctx.outline?.characters ?? []).map((c) => [c.id, c.name]));
  const sceneName = new Map((ctx.art?.scenes ?? []).map((s) => [s.id, s.name]));
  const propName = new Map((ctx.art?.props ?? []).map((p) => [p.id, p.name]));
  const voiceByName = new Map((ctx.cast?.characters ?? []).map((c) => [c.name, c?.voice?.prompt ?? '']));
  return {
    char: (id) => (id === 'VO' ? t.voLabel : charName.get(id) ?? id),
    scene: (id) => sceneName.get(id) ?? id,
    prop: (id) => propName.get(id) ?? id,
    // 台词本对接 TTS：给了 --cast 才有音色提示词（按 outline 名字对上 cast）
    voice: (id) => voiceByName.get(charName.get(id) ?? '') ?? '',
  };
}

/** 界面语言：--lang > script.json 顶层 lang 字段 > zh。 */
const langOf = (doc, ctx) => ctx?.lang ?? doc?.lang ?? 'zh';

export function renderMarkdown(doc, ctx = {}) {
  const t = tOf(langOf(doc, ctx));
  const n = namer(ctx, t);
  const stats = computeStats(doc);
  const eps = doc.episodes;
  const first = eps[0]?.ep;
  const last = eps[eps.length - 1]?.ep;
  const out = [`# ${t.docTitle(doc.source, first, last)}`, ''];

  for (const [i, ep] of eps.entries()) {
    const st = stats.episodes[i];
    out.push(`## ${t.epHead(ep.ep)}`, '');
    out.push(`> ${t.estLabel(st.est, ep.targetSeconds)} · ${t.hookLabel}${t.colon}${ep.hook}${Array.isArray(ep.hookBeat) ? t.paren(t.hookAt(ep.hookBeat[0], ep.hookBeat[1])) : ''} · ${t.cliffLabel}${t.colon}${ep.cliff}`);
    if (ep.beatsClaimed.length) out.push(`> ${t.beatsLabel}${t.colon}${ep.beatsClaimed.join(t.sep)}`);
    out.push('');
    ep.scenes.forEach((sc, idx) => {
      out.push(`### ${t.sceneHead(idx + 1)} · ${n.scene(sc.sceneId)}${sc.lighting ? t.paren(sc.lighting) : ''}`, '');
      if (sc.characters.length) out.push(t.castProps(sc.characters.map(n.char).join(t.sep), sc.props?.length ? sc.props.map(n.prop).join(t.sep) : ''), '');
      for (const b of sc.flow) {
        if (typeof b.action === 'string') out.push(b.action, '');
        else out.push(`**${n.char(b.speaker)}**${b.delivery ? t.paren(b.delivery) : ''}${t.colon}${b.line}`, '');
      }
    });
  }

  out.push('---', '', `## ${t.secSceneTable}`, '', mdHead(t.sceneCols));
  for (const row of stats.sceneTable) {
    out.push(mdRow([row.ep, row.index, n.scene(row.sceneId), row.lighting, row.characters.map(n.char).join(t.sep), row.lineCount, row.estSeconds]));
  }
  out.push('', `## ${t.secCastLines}`, '', mdHead(t.castCols));
  for (const c of stats.castLines) {
    out.push(mdRow([n.char(c.id), c.count, c.chars, r1(c.chars / stats.params.charsPerSecond)]));
  }
  out.push('');
  return out.join('\n');
}

/* ------------------------------------------------------------------ */
/* render — html                                                       */
/* ------------------------------------------------------------------ */
/*
 * 与另外三份报告同一套视觉语言：冷灰印张 + 铁锈红印记，1600 宽，
 * 零外部依赖。设计约定见 references/report-style.md。
 */

function embedDoc(doc) {
  return JSON.stringify(doc).replace(/</g, '\\u003c');
}

export function renderHtml(doc, ctx = {}) {
  const lang = langOf(doc, ctx);
  const t = tOf(lang);
  const n = namer(ctx, t);
  const stats = computeStats(doc);
  const gates = gateReport(doc, ctx);
  const failed = gates.filter((g) => !g.ok);
  const eps = doc.episodes;
  const first = eps[0]?.ep;
  const last = eps[eps.length - 1]?.ep;
  const tolPct = Math.round(stats.params.tolerance * 100);

  const fmtMin = (sec) => t.fmtMin(Math.floor(sec / 60), Math.round(sec % 60));
  const dlgRatio = stats.totals.estSeconds ? Math.round((stats.totals.dialogueSeconds / stats.totals.estSeconds) * 100) : 0;
  const avgScene = stats.totals.scenes ? r1(stats.totals.estSeconds / stats.totals.scenes) : 0;

  // ---- 时长仪表：每集一行，目标区间画成绿带，台词/动作堆叠 ----
  const scaleMax = Math.max(...stats.episodes.map((e) => Math.max(e.est, (e.target ?? 0) * (1 + stats.params.tolerance)))) * 1.08;
  const timingRows = stats.episodes
    .map((e) => {
      const lo = e.target * (1 - stats.params.tolerance);
      const hi = e.target * (1 + stats.params.tolerance);
      const inBand = e.est >= lo - DUR_EPS && e.est <= hi + DUR_EPS;
      const pct = (v) => `${r1((v / scaleMax) * 100)}%`;
      const status = inBand ? '' : ` <b class="over">${esc(overBy(e.est, hi) > 0 ? t.overBy(r1(overBy(e.est, hi))) : t.underBy(r1(underBy(e.est, lo))))}</b>`;
      return `<div class="trow">
  <span class="tep">E${String(e.ep).padStart(2, '0')}</span>
  <div class="track">
    <span class="band" style="left:${pct(lo)};width:${pct(hi - lo)}"></span>
    <span class="fill dlg" style="width:${pct(e.dialogueSeconds)}"></span>
    <span class="fill act" style="left:${pct(e.dialogueSeconds)};width:${pct(e.actionSeconds)}"></span>
  </div>
  <span class="tval${inBand ? ' okc' : ''}">${e.est}s / ${e.target}s${status}</span>
</div>`;
    })
    .join('\n');

  // ---- 分集剧本 ----
  const epBlocks = eps
    .map((ep, i) => {
      const st = stats.episodes[i];
      const scenesHtml = ep.scenes
        .map((sc, idx) => {
          const flow = sc.flow
            .map((b, bi) => {
              const hooked = Array.isArray(ep.hookBeat) && ep.hookBeat[0] === idx + 1 && ep.hookBeat[1] === bi + 1;
              const hk = hooked ? ' hooked' : '';
              return typeof b.action === 'string'
                ? `<p class="act-line${hk}"${hooked ? ` title="${esc(t.hookLabel)}"` : ''}>${esc(b.action)}</p>`
                : `<div class="dlg-line${hk}"><span class="who">${esc(n.char(b.speaker))}${b.delivery ? `<i>${esc(b.delivery)}</i>` : ''}</span><span class="said">${esc(b.line)}</span><button class="copy mini" data-copy="${esc(b.line)}">${esc(t.copy)}</button></div>`;
            })
            .join('\n');
          return `<section class="scene-blk">
  <header class="scene-h">
    <b>${esc(t.sceneHead(idx + 1))}</b>
    <span class="chip">${esc(sc.sceneId)} ${esc(n.scene(sc.sceneId))}</span>
    ${sc.lighting ? `<span class="chip lite">${esc(t.lightingLabel)} · ${esc(sc.lighting)}</span>` : ''}
    ${sc.characters.map((id) => `<span class="chip">${esc(n.char(id))}</span>`).join('')}
    ${(sc.props ?? []).map((id) => `<span class="chip prop">${esc(n.prop(id))}</span>`).join('')}
  </header>
  ${flow}
</section>`;
        })
        .join('\n');
      return `<article class="ep" id="ep-${ep.ep}">
  <header class="ep-h">
    <span class="ep-n">E${String(ep.ep).padStart(2, '0')}</span>
    <span class="ep-est">${esc(t.estLabel(st.est, ep.targetSeconds))}</span>
    ${ep.beatsClaimed.map((b) => `<i class="bt">${esc(b)}</i>`).join('')}
  </header>
  <div class="hk"><b>${esc(t.hookLabel)}</b><span>${esc(ep.hook)}${Array.isArray(ep.hookBeat) ? ` <i class="hookat">${esc(t.hookAt(ep.hookBeat[0], ep.hookBeat[1]))}</i>` : ''}</span></div>
  <div class="scenes clip">
  ${scenesHtml}
  </div>
  <button class="scmore">${esc(t.showScenes)}</button>
  <div class="hk cliff"><b>${esc(t.cliffLabel)}</b><span>${esc(ep.cliff)}</span></div>
</article>`;
    })
    .join('\n');

  // ---- 场次总表 / 台词本 ----
  const table = (cols, rows) =>
    `<table><thead><tr>${cols.map((c) => `<th>${esc(c)}</th>`).join('')}</tr></thead>
<tbody>${rows.map((r) => `<tr>${r.map((c) => `<td>${c}</td>`).join('')}</tr>`).join('\n')}</tbody></table>`;

  const sceneRows = stats.sceneTable.map((row) => [
    String(row.ep), String(row.index), esc(`${row.sceneId} ${n.scene(row.sceneId)}`), esc(row.lighting),
    esc(row.characters.map(n.char).join(t.sep)), String(row.lineCount), String(row.estSeconds),
  ]);

  const castBlocks = stats.castLines
    .map((c) => {
      const allText = c.lines.map((l) => l.line).join('\n');
      return `<section class="cast-blk">
  <header class="cast-h">
    <b>${esc(n.char(c.id))}</b>
    <span class="cast-meta">${esc(t.castMeta(c.count, c.chars, r1(c.chars / stats.params.charsPerSecond)))}</span>
    ${n.voice(c.id) ? `<button class="copy" data-copy="${esc(n.voice(c.id))}">${esc(t.voiceBtn)}</button>` : ''}
    <button class="copy" data-copy="${esc(allText)}">${esc(t.copyAllLines)}</button>
  </header>
  <ol class="cast-lines">${c.lines.map((l) => `<li><i>${esc(t.lineRef(l.ep, l.sceneIndex))}</i><span>${esc(l.line)}</span>${l.delivery ? `<em>${esc(l.delivery)}</em>` : ''}</li>`).join('')}</ol>
</section>`;
    })
    .join('\n');

  const gateList = `<ul class="gate">
  ${gates
    .map(
      (g) => `<li class="${g.ok ? 'ok' : 'bad'}"><span class="m">${g.ok ? '✓' : '✗'}</span><span>${esc(gateText(g, t.langCode).label)}${
        (!g.ok && g.detail) || (g.ok && g.detail.includes('跳过')) ? `<small>${esc(gateText(g, t.langCode).detail)}</small>` : ''
      }</span></li>`,
    )
    .join('\n  ')}
</ul>`;

  return `<!doctype html>
<html lang="${lang}"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>${esc(t.docTitle(doc.source, first, last))}</title>
<style>
:root{
  --paper:#eceded; --panel:#f5f6f5; --side:#e4e6e3; --ink:#191d21; --ink-2:#5b636a; --ink-3:#8c9298;
  --rule:#d2d5d0; --rule-2:#c2c6bf; --seal:#8a3324; --seal-2:#c56a4e; --seal-soft:#8a332412; --ok:#3d6b4f;
  --band:#3d6b4f22;
  --serif:"Songti SC","STSong","Source Han Serif SC","Noto Serif CJK SC",Georgia,serif;
  --sans:"PingFang SC","Hiragino Sans GB","Microsoft YaHei",system-ui,-apple-system,sans-serif;
  --mono:ui-monospace,"SF Mono",Menlo,Consolas,monospace;
}
*{box-sizing:border-box}
body{margin:0;background:var(--paper);color:var(--ink);font:14px/1.7 var(--sans);-webkit-font-smoothing:antialiased}
.page{max-width:1600px;margin:0 auto;padding:24px 32px 90px}
h1,h2,h3{margin:0;font-weight:400}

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

.kpis{display:grid;grid-template-columns:repeat(5,1fr);gap:12px;margin:18px 0 6px}
@media(max-width:980px){.kpis{grid-template-columns:repeat(2,1fr)}}
.kpi{background:var(--panel);border:1px solid var(--rule);border-radius:2px;padding:11px 14px 9px}
.kpi .l{font:500 10px/1 var(--sans);letter-spacing:.18em;color:var(--ink-3)}
.kpi .v{font:400 28px/1.15 var(--serif);margin-top:5px}
.kpi .v small{font:400 14px var(--serif);color:var(--ink-2)}
.kpi .d{font-size:11px;color:var(--ink-2);margin-top:1px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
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

/* duration gauge */
.timing{background:var(--panel);border:1px solid var(--rule);border-radius:2px;padding:16px 20px 10px}
.trow{display:grid;grid-template-columns:44px minmax(0,1fr) 220px;gap:12px;align-items:center;padding:5px 0}
.tep{font:500 12px/1 var(--mono);color:var(--ink-2)}
.track{position:relative;height:18px;background:var(--paper);border:1px solid var(--rule);border-radius:2px;overflow:hidden}
.band{position:absolute;top:0;bottom:0;background:var(--band)}
.fill{position:absolute;top:2px;bottom:2px;border-radius:1px}
.fill.dlg{left:0;background:var(--seal)}
.fill.act{background:var(--seal-2)}
.tval{font:500 12px/1.5 var(--sans);color:var(--ink-2)}
.tval.okc{color:var(--ok)}
.tval .over{color:var(--seal);font-weight:600}
.legend{display:flex;gap:18px;font-size:12px;color:var(--ink-2);margin:8px 0 2px}
.legend i{font-style:normal;display:inline-flex;align-items:center;gap:6px}
.sw{display:inline-block;width:10px;height:10px;border-radius:2px}

/* episode scripts: two per row; scene area clips at 300px with a fade, expandable */
.eps{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px;align-items:start}
.eps.solo{grid-template-columns:minmax(0,1fr)}
@media(max-width:1100px){.eps{grid-template-columns:minmax(0,1fr)}}
.ep{background:var(--panel);border:1px solid var(--rule);border-radius:2px;padding:18px 22px}
.scenes{position:relative}
.scenes.clip{max-height:300px;overflow:hidden}
.scenes.clip::after{content:'';position:absolute;left:0;right:0;bottom:0;height:70px;
  background:linear-gradient(180deg,transparent,var(--panel));pointer-events:none}
.scmore{display:block;width:100%;margin-top:8px;font:500 11.5px/1 var(--sans);letter-spacing:.06em;
  color:var(--ink-2);background:var(--paper);border:1px solid var(--rule-2);border-radius:2px;
  padding:7px 0;cursor:pointer;transition:.15s}
.scmore:hover{border-color:var(--seal);color:var(--seal)}
.scmore:focus-visible{outline:2px solid var(--seal);outline-offset:2px}
.ep-h{display:flex;align-items:baseline;gap:12px;flex-wrap:wrap;border-bottom:1px solid var(--rule-2);padding-bottom:10px}
.ep-n{font:400 22px/1 var(--serif);letter-spacing:.04em;color:var(--seal)}
.ep-est{font-size:12.5px;color:var(--ink-2)}
.bt{font-style:normal;font-size:11px;padding:2px 8px;border:1px solid var(--seal);border-radius:99px;color:var(--seal)}
.hk{display:grid;grid-template-columns:max-content minmax(0,1fr);gap:10px;font-size:13px;padding:10px 0;border-bottom:1px solid var(--rule)}
.hk.cliff{border-bottom:0;border-top:1px solid var(--rule)}
.hk b{font:500 11px/1.9 var(--sans);letter-spacing:.14em;color:var(--seal);white-space:nowrap}
.scene-blk{margin-top:14px}
.scene-h{display:flex;align-items:baseline;gap:7px;flex-wrap:wrap;margin-bottom:8px}
.scene-h b{font:500 13px var(--serif);letter-spacing:.06em}
.chip{font:400 10.5px/1.6 var(--mono);border:1px solid var(--rule-2);border-radius:2px;
  padding:0 6px;background:var(--paper);color:var(--ink-2)}
.chip.lite{border-color:var(--seal-2);color:var(--seal-2)}
.chip.prop{border-color:var(--seal);color:var(--seal)}
.act-line{margin:8px 0;font:400 13.5px/1.9 var(--sans);color:var(--ink-2)}
.act-line.hooked,.dlg-line.hooked{border-left:2px solid var(--seal);padding-left:10px;background:var(--seal-soft)}
.hookat{font-style:normal;font-size:11px;padding:1px 8px;border:1px solid var(--seal);border-radius:99px;color:var(--seal);margin-left:8px;white-space:nowrap}
.dlg-line{display:grid;grid-template-columns:150px minmax(0,1fr) auto;gap:12px;align-items:baseline;
  padding:5px 0 5px 10px;border-left:2px solid var(--rule-2)}
.dlg-line:hover{border-left-color:var(--seal)}
.who{font:500 13px/1.6 var(--serif)}
.who i{display:block;font:400 11px var(--sans);color:var(--ink-3);font-style:normal}
.said{font:400 14.5px/1.8 var(--serif)}
.dlg-line .copy{opacity:0;transition:.15s}
.dlg-line:hover .copy{opacity:1}

/* tables */
table{width:100%;border-collapse:collapse;background:var(--panel);border:1px solid var(--rule);font-size:13px}
th,td{padding:8px 12px;border-bottom:1px solid var(--rule);text-align:left;vertical-align:top}
th{font:500 11px/1 var(--sans);letter-spacing:.1em;color:var(--ink-3);background:var(--side)}
tr:last-child td{border-bottom:0}
td:first-child{font-family:var(--mono);font-size:12px;color:var(--ink-2);white-space:nowrap}

/* line book: two per row; lists capped at 6 rows, scroll vertically */
.casts{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px;align-items:start}
@media(max-width:1100px){.casts{grid-template-columns:minmax(0,1fr)}}
.cast-blk{background:var(--panel);border:1px solid var(--rule);border-radius:2px;padding:14px 18px}
.cast-h{display:flex;align-items:baseline;gap:12px;border-bottom:1px solid var(--rule-2);padding-bottom:8px}
.cast-h b{font:400 17px/1.2 var(--serif);letter-spacing:.04em}
.cast-meta{font-size:12px;color:var(--ink-2)}
.cast-h .copy{margin-left:auto}
.cast-lines{margin:8px 0 0;padding:0 6px 0 0;list-style:none;max-height:186px;overflow-y:auto;
  scrollbar-width:thin;scrollbar-color:var(--rule-2) transparent}
.cast-lines::-webkit-scrollbar{width:6px}
.cast-lines::-webkit-scrollbar-thumb{background:var(--rule-2);border-radius:3px}
.cast-lines li{display:grid;grid-template-columns:110px minmax(0,1fr) auto;gap:12px;align-items:baseline;
  padding:4.5px 0;border-top:1px solid var(--rule);font-size:13px}
.cast-lines li:first-child{border-top:0}
.cast-lines i{font:400 11px/1.8 var(--mono);color:var(--ink-3);font-style:normal}
.cast-lines span{font-family:var(--serif)}
.cast-lines em{font-style:normal;font-size:11.5px;color:var(--ink-3)}

.copy{flex:none;font:500 11px/1 var(--sans);color:var(--ink-2);background:var(--paper);
  border:1px solid var(--rule-2);border-radius:2px;padding:4px 10px;cursor:pointer;transition:.15s}
.copy:hover{border-color:var(--seal);color:var(--seal)}
.copy:focus-visible{outline:2px solid var(--seal);outline-offset:2px}
.copy[data-done]{border-color:var(--seal);color:var(--seal)}
.copy.mini{padding:2px 7px;font-size:10.5px}

.gate{list-style:none;margin:0;padding:0;display:grid;grid-template-columns:1fr 1fr;gap:2px 28px}
@media(max-width:900px){.gate{grid-template-columns:1fr}}
.gate li{display:flex;gap:8px;padding:5px 0;font-size:12.5px;line-height:1.55}
.gate .m{flex:none;font-weight:700}
.gate li.ok .m{color:var(--ok)}
.gate li.bad .m{color:var(--seal)}
.gate li.bad{background:var(--seal-soft);border-radius:2px;padding-left:6px}
.gate small{display:block;color:var(--ink-3)}
.gsum{margin:10px 0 0;font-size:12px;color:var(--ink-2)}
.gsum b{color:var(--seal)}

.foot{margin-top:40px;font-size:11px;color:var(--ink-3);border-top:1px solid var(--rule);padding-top:14px}
@media(prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}
@media print{
  .expo,.copy,.scmore{display:none!important}
  .scenes.clip{max-height:none}
  .scenes.clip::after{display:none}
  .cast-lines{max-height:none;overflow:visible}
  .eps,.casts{grid-template-columns:minmax(0,1fr)}
  .page{max-width:none;padding:0}
  section.top-sec,.ep,.cast-blk{page-break-inside:avoid}
  body{background:#fff}
}
</style></head><body>
<div class="page">

<header class="hd">
  <h1>${esc(doc.source)}</h1>
  <span class="sub">${esc(t.kicker)} · ${esc(t.epRange(first, last))}</span>
  <span class="right">
    <span class="gatepill ${failed.length ? 'fail' : 'pass'}">${failed.length ? '✗' : '✓'} ${esc(t.gatePill(gates.length - failed.length, gates.length))}</span>
    <button class="expo" data-name="${esc(slug(doc.source))}-script.json">${esc(t.exportJson)}</button>
  </span>
</header>

<div class="kpis">
  <div class="kpi accent"><div class="l">${esc(t.kpi.eps)}</div><div class="v">${stats.totals.episodes}</div><div class="d">${esc(t.kpi.epsSub(stats.totals.scenes))}</div></div>
  <div class="kpi"><div class="l">${esc(t.kpi.time)}</div><div class="v">${esc(fmtMin(stats.totals.estSeconds))}</div><div class="d">${esc(t.kpi.timeSub(fmtMin(stats.totals.targetSeconds)))}</div></div>
  <div class="kpi"><div class="l">${esc(t.kpi.lines)}</div><div class="v">${stats.totals.lines} <small>${esc(t.unitLines)}</small></div><div class="d">${esc(t.kpi.linesSub(stats.totals.dialogueSeconds))}</div></div>
  <div class="kpi"><div class="l">${esc(t.kpi.dlgRatio)}</div><div class="v">${dlgRatio}<small>%</small></div><div class="d">${esc(t.kpi.dlgRatioSub)}</div></div>
  <div class="kpi"><div class="l">${esc(t.kpi.avgScene)}</div><div class="v">${avgScene} <small>${esc(t.unitSec)}</small></div><div class="d">${esc(t.kpi.avgSceneSub)}</div></div>
</div>
${failed.length ? `<div class="galert"><b>✗ ${esc(t.gatesFail(failed.length))}</b>${failed.map((g) => `<span>${esc(gateText(g, t.langCode).label)}${g.detail ? ` — ${esc(gateText(g, t.langCode).detail)}` : ''}</span>`).join('')}</div>` : ''}

<section class="top-sec" id="sec-timing">
  <div class="sec-h"><span class="no">01</span><h2>${esc(t.secTiming)}</h2><span class="note">${esc(t.timingNote(tolPct))}</span></div>
  <div class="timing">
    <div class="legend">
      <i><span class="sw" style="background:var(--seal)"></span>${esc(t.legendDlg)}</i>
      <i><span class="sw" style="background:var(--seal-2)"></span>${esc(t.legendAct)}</i>
      <i><span class="sw" style="background:var(--band)"></span>${esc(t.legendBand)}</i>
    </div>
${timingRows}
  </div>
</section>

<section class="top-sec" id="sec-script">
  <div class="sec-h"><span class="no">02</span><h2>${esc(t.secScript)}</h2><span class="note">${eps.length > 1 ? esc(t.scriptNote) : ''}</span></div>
  <div class="eps${eps.length > 1 ? '' : ' solo'}">
${epBlocks}
  </div>
</section>

<section class="top-sec" id="sec-scenes">
  <div class="sec-h"><span class="no">03</span><h2>${esc(t.secSceneTable)}</h2><span class="note">${esc(t.sceneTableNote)}</span></div>
  ${table(t.sceneCols, sceneRows)}
</section>

<section class="top-sec" id="sec-cast">
  <div class="sec-h"><span class="no">04</span><h2>${esc(t.secCastLines)}</h2><span class="note">${esc(t.castLinesNote)}</span></div>
  <div class="casts">
${castBlocks}
  </div>
</section>

<section class="top-sec" id="sec-gates">
  <div class="sec-h"><span class="no">05</span><h2>${esc(t.secGates)}</h2></div>
  ${gateList}
  <p class="gsum">${failed.length ? `<b>${esc(t.gatesFail(failed.length))}</b>` : esc(t.gatesPass)}</p>
</section>

<p class="foot">${esc(t.colophon)}</p>
</div>

<script type="application/json" id="script-data">${embedDoc(doc)}</script>
<script>
const L = ${JSON.stringify({ copied: t.copied, failed: t.copyFailed, show: t.showScenes, hide: t.hideScenes })};

// episode scripts: scene areas clip at 300px; short ones unclip, tall ones toggle
document.querySelectorAll('.scmore').forEach((btn) => {
  const zone = btn.previousElementSibling;
  if (zone.scrollHeight <= 320) {
    zone.classList.remove('clip');
    btn.remove();
    return;
  }
  btn.addEventListener('click', () => {
    const clipped = zone.classList.toggle('clip');
    btn.textContent = clipped ? L.show : L.hide;
    if (clipped) zone.closest('.ep').scrollIntoView({ block: 'nearest' });
  });
});

// copy buttons (a single line / a character's whole line book)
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

// export: the report carries the full script.json; the download is it verbatim
document.querySelector('.expo').addEventListener('click', (e) => {
  const btn = e.currentTarget;
  const url = URL.createObjectURL(
    new Blob([document.getElementById('script-data').textContent], { type: 'application/json' }),
  );
  const a = Object.assign(document.createElement('a'), { href: url, download: btn.dataset.name });
  a.click();
  // don't revoke right away — Safari kills the blob before the download finishes reading it
  setTimeout(() => URL.revokeObjectURL(url), 10000);
});
</script>
</body></html>`;
}

/* ------------------------------------------------------------------ */
/* CLI                                                                 */
/* ------------------------------------------------------------------ */

const USAGE = `novel-script.mjs — novel-script skill 的确定性工具（剧本）

  seed <outline.json> [--eps 1-6]           从大纲预填每集骨架（打印到 stdout）
  validate <script.json> [--outline o.json] 校验；有违规逐条打印并 exit 1
           [--art a.json]                   给了上游才做对账（角色 / 场景光照道具 / 爽点认领）
  checkup <script.json> [--outline] [--art] 只打印质量门 ✓/✗，有未过项 exit 1
  fix-gates <script.json> [--outline]        时长门确定性兜底：逐集删「安全可删」动作拍，
           [--art] [--write]                 每删一拍全门复检零退化才保留；默认只诊断不写盘，
                                            传 --write 才原子写回。欠时／高密度不伪造，如实报未修
  fix-prose <script.json> [--outline]        叙述体门确定性修复：把混进动作里的引号台词原样
           [--art] [--write]                 搬进 dialogue 字段；说话人判不出来就如实报未修，
                                            不猜、不改写。传 --write 才原子写回
  fix-lines <script.json> [--write]          台词长度门确定性修复：超长台词按句读拆成几句，
                                            一个字不改；无句读可切的如实报未修，交回 LLM 重写
  fix-flow-cast <script.json> [--write]      flow-cast 门确定性修复：把动作里「非本场人物」的角色名
                                            删掉或换成本场那唯一一个名字；判不出该是谁的如实报
                                            未修，交回 LLM 重写
  fix-char-ids <script.json> [--outline o]   prose-char-id 门确定性修复：正文（动作/台词/语气）里
           [--cast c] [--write]              混写的角色 id（C01）换成人名；speaker 字段不动
  render <script.json> [--html|--md]        渲染报告到 stdout（默认 --md）
         [--lang zh|en]                     报告界面语言（默认中文，或跟 script.json 的 lang 字段）
         [--outline o.json] [--art a.json]  给了上游就把 ID 显示成名字
         [--cast cast.json]                 台词本带每个角色的音色提示词（对接 TTS）
  slug <name>                               剧名转安全文件名`;

function readJson(path) {
  return JSON.parse(readFileSync(resolve(path), 'utf8'));
}

function flag(rest, name, fallback = null) {
  const i = rest.indexOf(name);
  return i >= 0 && rest[i + 1] ? rest[i + 1] : fallback;
}

function loadCtx(rest, scriptPath = '') {
  const get = (name) => {
    const path = flag(rest, name);
    return path ? readJson(path) : null;
  };
  /*
   * 没显式给 --outline／--cast／--art 时，按 script.json 的位置自动发现同级上游产物：
   *   <run>/script/script.json → <run>/outline/outline.json、<run>/characters/cast.json、<run>/art/art.json
   * 以前只有 CLI 手动传才拿得到角色表，流水线里 validate 是裸调用的，
   * 于是「动作文本里的角色名属于本场人物」这道门在流水线里永远拿不到名表、形同虚设。
   * 自动发现只读文件，找不到就当没有（各门按既有语义跳过）——零副作用。
   */
  const sibling = (rel) => {
    if (!scriptPath) return null;
    const p = resolve(dirname(resolve(scriptPath)), rel);
    if (!existsSync(p)) return null;
    try { return readJson(p); } catch { return null; }
  };
  return {
    outline: get('--outline') ?? sibling(join('..', 'outline', 'outline.json')),
    art: get('--art') ?? sibling(join('..', 'art', 'art.json')),
    cast: get('--cast') ?? sibling(join('..', 'characters', 'cast.json')),
  };
}

function main(argv) {
  const [cmd, ...rest] = argv;

  if (!cmd || cmd === '-h' || cmd === '--help') {
    console.log(USAGE);
    process.exit(cmd ? 0 : 1);
  }

  if (cmd === 'seed') {
    const [path] = rest;
    if (!path) throw new Error('用法：seed <outline.json> [--eps 1-6]');
    const range = flag(rest, '--eps');
    let epRange = null;
    if (range) {
      const m = String(range).match(/^(\d+)-(\d+)$/) ?? String(range).match(/^(\d+)$/);
      if (!m) throw new Error('--eps 形如 3 或 1-6');
      epRange = m[2] ? [Number(m[1]), Number(m[2])] : [Number(m[1]), Number(m[1])];
    }
    console.log(JSON.stringify(seedFromOutline(readJson(path), epRange), null, 2));
    return;
  }

  if (cmd === 'validate' || cmd === 'checkup') {
    const [path] = rest;
    if (!path) throw new Error(`用法：${cmd} <script.json> [--outline o.json] [--art a.json]`);
    const doc = readJson(path);
    const ctx = loadCtx(rest, path);
    if (!ctx.outline) console.error('⚠️ 没给 --outline，跳过角色引用与爽点认领检查');
    if (!ctx.art) console.error('⚠️ 没给 --art，跳过场景／光照／道具对账');

    if (cmd === 'checkup') {
      const gates = gateReport(doc, ctx);
      for (const g of gates) console.log(`${g.ok ? '✓' : '✗'} ${g.label}${!g.ok && g.detail ? ` — ${g.detail}` : ''}`);
      const failedN = gates.filter((g) => !g.ok).length;
      console.log(failedN ? `\n✗ ${failedN} 项未过` : '\n✓ 全部通过');
      if (failedN) process.exit(1);
      return;
    }

    const problems = validateScript(doc, ctx);
    if (problems.length) {
      console.error(`✗ ${problems.length} 处违规：\n`);
      for (const x of problems) console.error('  ' + x);
      process.exit(1);
    }
    const st = computeStats(doc);
    console.log(`✓ ${st.totals.episodes} 集 / ${st.totals.scenes} 场 / ${st.totals.lines} 句台词全部通过校验（预估 ${st.totals.estSeconds}s / 目标 ${st.totals.targetSeconds}s）`);
    return;
  }

  if (cmd === 'fix-gates') {
    const [path] = rest;
    if (!path) throw new Error('用法：fix-gates <script.json> [--outline o.json] [--art a.json] [--write]');
    const doc = readJson(path);
    const ctx = loadCtx(rest, path);
    if (!ctx.outline) console.error('⚠️ 没给 --outline，跳过角色引用与爽点认领检查（对账门不参与退化比对）');
    if (!ctx.art) console.error('⚠️ 没给 --art，跳过场景／光照／道具对账（对账门不参与退化比对）');
    const { removed, unresolved } = fixGates(doc, ctx);
    const bits = [];
    if (removed.length) {
      bits.push(`删 ${removed.length} 个冗余动作拍：${removed.map((r) => `第${r.ep}集S${r.sceneIndex}#${r.beatIndex}`).join('、')}`);
    }
    if (unresolved.length) bits.push(`未自动修复：${unresolved.join('；')}`);
    const write = rest.includes('--write');
    if (write && removed.length) {
      // 原子写回：tmp + rename，避免中途崩把 script.json 写坏（旧 run 修复尤其不能留半截文件）。
      const abs = resolve(path);
      const tmp = join(dirname(abs), `.${basename(abs)}.fixgates.tmp`);
      writeFileSync(tmp, `${JSON.stringify(doc, null, 2)}\n`, 'utf8');
      renameSync(tmp, abs);
      bits.push(`已原子写回 ${path}`);
    } else if (!write && removed.length) {
      bits.push('（未传 --write，仅诊断未落盘）');
    }
    console.log(bits.length ? `fix-gates：${bits.join('；')}` : 'fix-gates：时长门已达标或无安全可删拍，无需修复');
    // 有未修项时 exit 1，让编排能捕获并记 warn（与 checkup 语义一致）；纯诊断模式也据实报告。
    if (unresolved.length) process.exitCode = 1;
    return;
  }

  if (cmd === 'fix-prose') {
    const [path] = rest;
    if (!path) throw new Error('用法：fix-prose <script.json> [--outline o.json] [--art a.json] [--write]');
    const doc = readJson(path);
    const ctx = loadCtx(rest, path);
    if (!ctx.outline) console.error('⚠️ 没给 --outline，说话人只能按本场 characters 里的登记名匹配');
    const { fixed, unresolved } = fixProse(doc, ctx);
    const bits = [];
    if (fixed.length) {
      bits.push(`搬出 ${fixed.length} 处台词：${fixed.map((f) => `第${f.ep}集${f.sceneId}#${f.beatIndex}「${f.lines}」→${f.speaker}`).join('、')}`);
    }
    if (unresolved.length) bits.push(`未自动修复：${unresolved.join('；')}`);
    const write = rest.includes('--write');
    if (write && fixed.length) {
      // 原子写回：tmp + rename（与 fix-gates 同款，避免中途崩把 script.json 写坏）
      const abs = resolve(path);
      const tmp = join(dirname(abs), `.${basename(abs)}.fixprose.tmp`);
      writeFileSync(tmp, `${JSON.stringify(doc, null, 2)}\n`, 'utf8');
      renameSync(tmp, abs);
      bits.push(`已原子写回 ${path}`);
    } else if (!write && fixed.length) {
      bits.push('（未传 --write，仅诊断未落盘）');
    }
    console.log(bits.length ? `fix-prose：${bits.join('；')}` : 'fix-prose：动作叙述体已达标，无需修复');
    // 有未修项时 exit 1，让编排能捕获并记 warn（与 checkup / fix-gates 语义一致）
    if (unresolved.length) process.exitCode = 1;
    return;
  }

  if (cmd === 'fix-lines') {
    const [path] = rest;
    if (!path) throw new Error('用法：fix-lines <script.json> [--write]');
    const doc = readJson(path);
    const { fixed, unresolved } = fixLines(doc, loadCtx(rest, path));
    const bits = [];
    if (fixed.length) {
      bits.push(`拆开 ${fixed.length} 处超长台词：${fixed.map((f) => `第${f.ep}集${f.sceneId}「${String(f.before).slice(0, 10)}…」→${f.after.length} 句`).join('、')}`);
    }
    if (unresolved.length) bits.push(`未自动修复：${unresolved.join('；')}`);
    const write = rest.includes('--write');
    if (write && fixed.length) {
      // 原子写回：tmp + rename（与 fix-gates / fix-prose 同款）
      const abs = resolve(path);
      const tmp = join(dirname(abs), `.${basename(abs)}.fixlines.tmp`);
      writeFileSync(tmp, `${JSON.stringify(doc, null, 2)}\n`, 'utf8');
      renameSync(tmp, abs);
      bits.push(`已原子写回 ${path}`);
    } else if (!write && fixed.length) {
      bits.push('（未传 --write，仅诊断未落盘）');
    }
    console.log(bits.length ? `fix-lines：${bits.join('；')}` : 'fix-lines：台词长度已达标，无需修复');
    // 有未修项时 exit 1，让编排能捕获并记 warn（与 checkup / fix-prose 语义一致）
    if (unresolved.length) process.exitCode = 1;
    return;
  }

  if (cmd === 'fix-char-ids') {
    const [path] = rest;
    if (!path) throw new Error('用法：fix-char-ids <script.json> [--outline o.json] [--cast c.json] [--write]');
    const doc = readJson(path);
    const { fixed, unresolved } = fixCharIds(doc, loadCtx(rest, path));
    const bits = [];
    if (fixed.length) {
      const names = [...new Set(fixed.flatMap((f) => f.names))];
      bits.push(`把 ${fixed.length} 处正文里的角色 id 换成人名（${names.join('、')}）`);
    }
    if (unresolved.length) bits.push(`未自动修复：${unresolved.join('；')}`);
    const write = rest.includes('--write');
    if (write && fixed.length) {
      const abs = resolve(path);
      const tmp = join(dirname(abs), `.${basename(abs)}.fixcharids.tmp`);
      writeFileSync(tmp, `${JSON.stringify(doc, null, 2)}\n`, 'utf8');
      renameSync(tmp, abs);
      bits.push(`已原子写回 ${path}`);
    } else if (!write && fixed.length) {
      bits.push('（未传 --write，仅诊断未落盘）');
    }
    console.log(bits.length ? `fix-char-ids：${bits.join('；')}` : 'fix-char-ids：正文里没有混写角色 id，无需修复');
    if (unresolved.length) process.exitCode = 1;
    return;
  }

  if (cmd === 'fix-flow-cast') {
    const [path] = rest;
    if (!path) throw new Error('用法：fix-flow-cast <script.json> [--write]');
    const doc = readJson(path);
    const { fixed, unresolved } = fixFlowCast(doc, loadCtx(rest, path));
    const bits = [];
    if (fixed.length) {
      bits.push(`修正 ${fixed.length} 处角色串味：${fixed.map((f) => `第${f.ep}集${f.sceneId}${f.beatIndex ? `第${f.beatIndex}拍` : '整场'} ${f.edits}`).join('、')}`);
    }
    if (unresolved.length) bits.push(`未自动修复：${unresolved.join('；')}`);
    const write = rest.includes('--write');
    if (write && fixed.length) {
      // 原子写回：tmp + rename（与 fix-gates / fix-prose / fix-lines 同款）
      const abs = resolve(path);
      const tmp = join(dirname(abs), `.${basename(abs)}.fixflowcast.tmp`);
      writeFileSync(tmp, `${JSON.stringify(doc, null, 2)}\n`, 'utf8');
      renameSync(tmp, abs);
      bits.push(`已原子写回 ${path}`);
    } else if (!write && fixed.length) {
      bits.push('（未传 --write，仅诊断未落盘）');
    }
    console.log(bits.length ? `fix-flow-cast：${bits.join('；')}` : 'fix-flow-cast：动作里的角色名已全部属于本场人物，无需修复');
    // 有未修项时 exit 1，让编排能捕获并记 warn（与 checkup / fix-prose 语义一致）
    if (unresolved.length) process.exitCode = 1;
    return;
  }

  if (cmd === 'render') {
    const [path] = rest;
    if (!path) throw new Error('用法：render <script.json> [--html|--md] [--lang zh|en] [--outline o.json] [--art a.json]');
    const doc = readJson(path);
    const ctx = loadCtx(rest, path);
    const lang = flag(rest, '--lang');
    if (lang) ctx.lang = lang;
    process.stdout.write((rest.includes('--html') ? renderHtml(doc, ctx) : renderMarkdown(doc, ctx)) + '\n');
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
