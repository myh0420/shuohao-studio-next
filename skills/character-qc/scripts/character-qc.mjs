#!/usr/bin/env node
// character-qc —— 生成后角色漂移自动检测（双做后端：视觉 API 主力 + OmniStudio 本地兜底）
//
// 用法：
//   dims                                             列出漂移维度
//   check <帧图> --char <角色名> --char-refs <cast目录> [--backend auto|api|local] [--dry-run]
//   scan  <帧图目录> --char-refs <cast目录> [--manifest 映射.json] [--manifest-only] [--concurrency N]
//         [--backend ...] [--dry-run] [--out 结果.json] [--resume]
//   pair-scan <pairs.json> --frames <帧图目录> [--backend ...] [--concurrency N] [--dry-run] [--out 结果.json]
//         L3 连续性：把 qc_layers.py 生成的「同段相邻帧计划」逐对喂给 VLM（一次两张图并排）
//   report <结果.json> [--out 报告.html]
//
// 比对基准 = character-refs 出的「十视图身份圣经卡」；比对对象 = 任意生成帧。
// 不调模型也能跑：--dry-run 只构造发给 VLM 的请求并打印，不联网。

import { readdirSync, existsSync, readFileSync, writeFileSync, statSync, renameSync, unlinkSync } from 'node:fs';
import { join, resolve, basename, extname, dirname, relative } from 'node:path';
import { pathToFileURL } from 'node:url';
import { DRIFT_DIMS, DIM_BY_ID, loadBibleCards, buildAccessoryHint, buildFaceHint } from './core.mjs';
import { runQC, runPairQC } from './backends.mjs';

const IMG_EXT = new Set(['.png', '.jpg', '.jpeg', '.webp', '.bmp']);

function parseArgs(argv) {
  const pos = [];
  const opt = {};
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a.startsWith('--')) {
      const k = a.slice(2);
      const nxt = argv[i + 1];
      if (nxt && !nxt.startsWith('--')) { opt[k] = nxt; i++; }
      else opt[k] = true;
    } else pos.push(a);
  }
  return { pos, opt };
}

function listFrames(dir) {
  const out = [];
  const walk = (d) => {
    for (const e of readdirSync(d, { withFileTypes: true })) {
      const p = join(d, e.name);
      if (e.isDirectory()) walk(p);
      else if (IMG_EXT.has(extname(e.name).toLowerCase())) {
        // 缩略图只是原图的 400px 副本，扫它们=白烧一倍 API 且不在 manifest 里会退化为全角色比对
        if (/_thumb\.webp$/i.test(e.name)) continue;
        out.push(p);
      }
    }
  };
  walk(dir);
  return out.sort();
}

function bad(msg) { console.error('✗ ' + msg); process.exit(1); }

// ⑩ 的看门狗可能在扫到一半时杀掉进程；结果必须逐组落盘，续跑才能跳过已完成组。
// 多 worker 会同时完成，写入必须排队 + 临时文件原子改名，避免半截 JSON 或旧快照盖新快照。
let _flushChain = Promise.resolve();
function flushResults(out, results) {
  const snapshot = JSON.stringify(results.filter(Boolean), null, 2);
  _flushChain = _flushChain.then(() => {
    const tmp = `${out}.tmp-${process.pid}-${Math.random().toString(36).slice(2, 8)}`;
    writeFileSync(tmp, snapshot);
    try { renameSync(tmp, out); }
    catch (e) {
      try { unlinkSync(out); renameSync(tmp, out); }
      catch (e2) { throw e; }
    }
  });
  return _flushChain;
}

const resultKey = (r) => `${r.frame}\u0000${r.charName}`;

export function cmdDims() {
  console.log('漂移维度（逐维 0–5 打分，配饰权重最高）：\n');
  for (const d of DRIFT_DIMS) {
    console.log(`  ${d.zh.padEnd(6)} ${d.en.padEnd(34)} w=${d.weight}  ${d.ask}`);
  }
}

export async function cmdCheck(args) {
  const { pos, opt } = parseArgs(args);
  const frame = resolve(pos[0]);
  if (!existsSync(frame)) bad('帧图不存在：' + pos[0]);
  if (!opt.char) bad('缺 --char <角色名>');
  if (!opt['char-refs']) bad('缺 --char-refs <cast目录>');
  const cards = loadBibleCards(opt['char-refs']);
  const card = cards.get(opt.char);
  if (!card) bad(`cast 里没有角色「${opt.char}」`);
  if (!card.bible) bad(`角色「${opt.char}」还没出十视图圣经卡（先去 character-refs 出图）`);
  const bible = join(resolve(opt['char-refs']), card.bible);
  const accessories = buildAccessoryHint(card.asset);
  const faceHints = buildFaceHint(card.asset);
  const r = await runQC({ mode: opt.backend || 'auto', frame, bible, charName: opt.char,
                          dryRun: !!opt['dry-run'], accessories, faceHints });
  if (r.dryRun) {
    console.log(`[dry-run] 将用后端 ${r.backend} 发送比对请求：`);
    console.log(`  baseUrl = ${r.request.baseUrl}\n  model   = ${r.request.model}\n  圣经卡  = ${bible}\n  待检帧  = ${frame}`);
    console.log(`  messages 消息数 = ${r.request.messages.length}`);
    return;
  }
  if (r.error) bad(r.error);
  printResult(r);
}

export async function cmdScan(args) {
  const { pos, opt } = parseArgs(args);
  const framesDir = resolve(pos[0]);
  if (!existsSync(framesDir)) bad('帧图目录不存在：' + pos[0]);
  if (!opt['char-refs']) bad('缺 --char-refs <cast目录>');
  const cards = loadBibleCards(opt['char-refs']);
  if (cards.size === 0) bad('cast 目录里没有任何角色圣经卡');
  const bibleOf = (name) => {
    const c = cards.get(name);
    return c && c.bible ? join(resolve(opt['char-refs']), c.bible) : null;
  };
  // 本剧该角色的配饰线索：从 asset.json 动态提取，只作参考（严禁把任何作品的专属物件写死进提示词）
  const hintsOf = (name) => buildAccessoryHint(cards.get(name)?.asset);
  const faceHintsOf = (name) => buildFaceHint(cards.get(name)?.asset);
  const frames = listFrames(framesDir);
  if (frames.length === 0) bad('帧图目录里没有图片');

  // 帧→角色映射：有 manifest 用 manifest，否则每帧对全部角色（用户自行筛）
  let manifest = null;
  if (opt.manifest) {
    try { manifest = JSON.parse(readFileSync(resolve(opt.manifest), 'utf8')); }
    catch (e) { bad('manifest 解析失败：' + e.message); }
  }
  const manifestOnly = !!opt['manifest-only']; // 有 manifest 时：只检 manifest 里列出的帧（跳过 scenes 等无角色帧）
  const dryRun = !!opt['dry-run'];
  const backend = opt.backend || 'auto';
  const concurrency = Math.max(1, parseInt(opt.concurrency || '1', 10)); // 默认 1 = 旧行为串行
  const out = opt.out || join(process.cwd(), 'character-qc-results.json');
  const marker = out + '.complete';
  const resume = !!opt.resume;
  // .complete 只在整步跑完时写；没有它就是上次被看门狗/用户中断，可安全续跑。
  if (existsSync(marker)) unlinkSync(marker);
  if (!resume && existsSync(out)) unlinkSync(out);
  const doneMap = new Map();
  if (resume && existsSync(out)) {
    try {
      for (const row of JSON.parse(readFileSync(out, 'utf8')) || []) {
        if (row && row.frame && row.charName) doneMap.set(resultKey(row), row);
      }
    } catch (e) { console.warn('  ⚠ 续跑结果解析失败，从头扫描：' + e.message); doneMap.clear(); }
  }

  // 先把全部 (frame × char) 任务铺平，保序执行/输出
  const tasks = [];
  let skippedNoManifest = 0;
  for (const frame of frames) {
    const name = basename(frame);
    let chars = manifest?.[name] || manifest?.[basename(frame, extname(frame))];
    if (manifest && !chars) {
      if (manifestOnly) { skippedNoManifest++; continue; }
      chars = [...cards.keys()]; // 旧行为：无 manifest 条目退化为全角色比对
    }
    for (const cn of chars) {
      const bible = bibleOf(cn);
      if (!bible) { console.warn(`  ⚠ ${name}：角色「${cn}」无圣经卡，跳过`); continue; }
      tasks.push({ frame, name, cn, bible, accessories: hintsOf(cn), faceHints: faceHintsOf(cn) });
    }
  }
  if (skippedNoManifest) console.log(`  （--manifest-only：${skippedNoManifest} 张不在 manifest 的图片已跳过，如场景图/缩略图）`);
  if (tasks.length === 0) bad('没有可检任务（帧/角色映射为空）');

  const results = new Array(tasks.length);
  // 稳定总数：worker 会 shift() 消耗 tasks，tasks.length 在运行中会递减；
  // 必须在启动前固化，供逐组进度行 [done/total] 与 webapp 算百分比/ETA 使用。
  const total = tasks.length;
  let done = 0;
  tasks.forEach((t, i) => {
    t._idx = i;
    // 续跑：已落盘的组直接复用（包括 error / undetermined，别把失败洗成通过）。
    t._done = doneMap.get(resultKey({ frame: t.name, charName: t.cn }));
  });
  const resumed = tasks.filter((t) => t._done).length;
  if (resumed) console.log(`  （--resume：跳过 ${resumed}/${total} 组已完成比对）`);
  const worker = async () => {
    while (tasks.length) {
      const t = tasks.shift();
      const idx = t._idx;
      done++;
      // [done/total] 是 webapp job_runtime 识别的结构化进度标记（_QC_PROGRESS_RE），
      // 同时对人可读。total 恒定，done 单调递增到 total（含续跑/错误分支）。
      process.stdout.write(`  [${done}/${total}] ${t.name} × ${t.cn} … `);
      if (t._done) {
        console.log('已完成（续跑）');
        results[idx] = t._done;
        await flushResults(out, results);   // 续跑组也先补齐文件，避免读到只剩新结果
        continue;
      }
      const r = await runQC({ mode: backend, frame: t.frame, bible: t.bible, charName: t.cn,
                              dryRun, accessories: t.accessories || [], faceHints: t.faceHints || [] });
      if (r.dryRun) { console.log(`[dry-run ${r.backend}]`); results[idx] = { frame: t.name, charName: t.cn, dryRun: true, backend: r.backend }; }
      else if (r.error) { console.log('失败：' + r.error); results[idx] = { frame: t.name, charName: t.cn, error: r.error }; }
      else {
        const v = r.parsed?.verdict;
        console.log(`${v ? v.level : '?'}${v ? ' (max ' + v.max + ')' : ''}`);
        results[idx] = {
          frame: t.name, charName: t.cn, backend: r.backend,
          level: v?.level, max: v?.max, reasons: v?.reasons || [],
          undetermined: v?.undetermined || [],
          scores: r.parsed?.scores, summary: r.parsed?.summary || '',
        };
      }
      // 每组完成即原子落盘：看门狗超时也能留下已完成的结果，下次 --resume 接着跑。
      await flushResults(out, results);
    }
  };
  await Promise.all(Array.from({ length: Math.min(concurrency, tasks.length) }, worker));
  await flushResults(out, results);
  writeFileSync(marker, JSON.stringify({ done: results.filter(Boolean).length, at: new Date().toISOString() }, null, 2));
  console.log(`\n✓ ${results.length} 条结果 → ${out}`);
}

/* 【P1 / L3】相邻帧成对检查：计划由 webapp/qc_layers.py 生成（同段 c1-c2、c2-c3…），
 * 这里一次请求并排喂两张图，只判连续性六项；结果可被 qc_layers.py 的 score --l3 回吃。 */
export async function cmdPairScan(args) {
  const { pos, opt } = parseArgs(args);
  if (!pos[0]) bad('用法：pair-scan <pairs.json> --frames <帧图目录>');
  const planPath = resolve(pos[0]);
  if (!existsSync(planPath)) bad('成对计划不存在：' + pos[0]);
  let plan;
  try { plan = JSON.parse(readFileSync(planPath, 'utf8')); }
  catch (e) { bad('成对计划解析失败：' + e.message); }
  const pairs = (Array.isArray(plan) ? plan : plan?.pairs) || [];
  if (!pairs.length) bad('成对计划为空');
  const framesDir = resolve(opt.frames || '.');
  if (!existsSync(framesDir)) bad('帧图目录不存在：' + framesDir);
  const byName = new Map(listFrames(framesDir).map((f) => [basename(f), f]));
  const dryRun = !!opt['dry-run'];
  const backend = opt.backend || 'auto';
  const concurrency = Math.max(1, parseInt(opt.concurrency || '1', 10));
  const out = opt.out || join(process.cwd(), 'qc-l3-pairs.result.json');
  const tasks = pairs.map((p, i) => ({ ...p, _idx: i }));
  const results = new Array(tasks.length);
  let cursor = 0;
  let issues = 0;
  const worker = async () => {
    while (cursor < tasks.length) {
      const t = tasks[cursor++];
      const a = String(t.a ?? ''), b = String(t.b ?? '');
      const fa = byName.get(basename(a)), fb = byName.get(basename(b));
      let row = { seg: t.seg, a, b, from: t.from, to: t.to, layer: 'L3',
                  ok: true, items: [], summary: '', backend: '', dryRun, error: null };
      if (!fa || !fb) {
        row = { ...row, ok: false, error: `帧图不存在：${!fa ? a : b}` };
      } else {
        const r = await runPairQC({ mode: backend, frameA: fa, frameB: fb, pair: t, dryRun });
        const items = r.parsed?.items || [];
        row = { ...row, items, summary: r.parsed?.summary || '', backend: r.backend || '',
                ok: dryRun ? true : (!r.error && items.every((i) => i.ok)), error: r.error || null };
        if (!dryRun && (!row.ok || row.error)) issues += 1;
        process.stdout.write(`  [${t._idx + 1}/${tasks.length}] ${t.seg ?? '?'} ${a} → ${b} … ${row.ok ? 'OK' : 'ISSUE'}\n`);
      }
      results[t._idx] = row;
    }
  };
  await Promise.all(Array.from({ length: Math.min(concurrency, tasks.length) }, worker));
  writeFileSync(out, JSON.stringify(results, null, 2));
  console.log(`\n✓ L3 相邻帧成对 ${results.length} 组，疑点 ${issues} 组 → ${out}`);
}

function printResult(r) {
  const v = r.parsed?.verdict;
  console.log(`角色：${r.charName}  后端：${r.backend}  结论：${v?.level?.toUpperCase() ?? '?'}`);
  if (v) console.log(`最高漂移：${v.max}/5`);
  for (const d of DRIFT_DIMS) {
    const s = r.parsed?.scores?.[d.id];
    if (!s) continue;
    console.log(`  ${d.zh.padEnd(6)} ${s.score}/5  ${s.note}`);
  }
  if (v?.reasons?.length) { console.log('问题：'); for (const x of v.reasons) console.log('  - ' + x); }
  if (v?.undetermined?.length) {
    console.log(`证据不足 ${v.undetermined.length} 维（不判漂移）：`);
    for (const u of v.undetermined) console.log(`  - ${DIM_BY_ID[u.id]?.zh || u.id}：${u.note}`);
  }
  if (r.parsed?.summary) console.log('结论：' + r.parsed.summary);
}

function esc(s) { return String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])); }

export function cmdReport(args) {
  const { pos, opt } = parseArgs(args);
  const file = resolve(pos[0]);
  if (!existsSync(file)) bad('结果文件不存在：' + pos[0]);
  const results = JSON.parse(readFileSync(file, 'utf8'));
  // 报告落在 run 根，图也在 run 根下（frames/E*/…、cast/<角色>/default/ten-view.v*.png）。
  // 用结果文件所在目录当 run 根，而不是 cwd —— 从任意目录调 CLI 都不断图。
  const runDir = dirname(file);
  const out = opt.out || join(process.cwd(), 'character-qc-report.html');
  const imgBase = relative(dirname(resolve(out)), runDir).split('\\').join('/');
  const ref = (p) => (imgBase ? `${imgBase}/${p}` : p).replace(/^\.\//, '');
  const cards = loadBibleCards(join(runDir, 'cast'));
  const frames = listFrames(join(runDir, 'frames'));
  const frameByName = new Map(frames.map((p) => [basename(p), relative(runDir, p).split('\\').join('/')]));
  const thumb = (p, label) => p
    ? `<a href="${esc(ref(p))}" target="_blank" rel="noopener" title="${esc(label)}">`
      + `<img class="qc-thumb" src="${esc(ref(p))}" alt="${esc(label)}" loading="lazy"></a>`
    : '';
  const rows = results.map((r, i) => {
    const badge = r.dryRun ? '<span class="b warn">DRY-RUN</span>'
      : r.error ? `<span class="b fail">ERR</span> <small>${esc(r.error)}</small>`
      : `<span class="b ${r.level}">${esc((r.level || '?').toUpperCase())}</span> <b>max ${r.max}/5</b>`
        + ((r.undetermined || []).length
          ? ` <small>证据不足 ${r.undetermined.length} 维（不判漂移）</small>` : '');
    const reasons = (r.reasons || []).map((x) => `<li>${esc(x)}</li>`).join('');
    const scoreRows = DRIFT_DIMS.map((d) => {
      const s = r.scores?.[d.id];
      if (!s) return '';
      return `<tr><td>${esc(d.zh)}</td><td class="s${s.score}">${s.score}/5</td><td>${esc(s.note)}</td></tr>`;
    }).join('');
    const summary = r.summary ? `<p class="sum">${esc(r.summary)}</p>` : '';
    const imgs = `<div class="qc-imgs">${thumb(frameByName.get(String(r.frame || '')), '待检帧 ' + r.frame)}`
      + `${thumb(cards.get(String(r.charName || ''))?.bible
        ? `cast/${cards.get(r.charName).bible}` : '', '基准卡 ' + r.charName)}</div>`;
    return `<tr><td rowspan="${DRIFT_DIMS.length + 1}"><b>${esc(r.frame)}</b><br><span class="c">${esc(r.charName)}</span>${imgs}</td>
      <td rowspan="${DRIFT_DIMS.length + 1}">${badge}</td>${scoreRows}</tr>
      ${reasons ? `<tr><td colspan="3" class="reasons"><ul>${reasons}</ul></td></tr>` : ''}${summary ? `<tr><td colspan="3">${summary}</td></tr>` : ''}`;
  }).join('');
  const html = `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>角色漂移检测报告</title><style>
body{font-family:system-ui,'Microsoft YaHei',sans-serif;margin:24px;background:#fafafa;color:#222}
h1{font-size:18px}h2{font-size:14px;color:#666}
table{border-collapse:collapse;width:100%;margin:12px 0;background:#fff}
td,th{border:1px solid #e3e3e3;padding:6px 8px;font-size:13px;vertical-align:top}
td{border-top:none;border-bottom:none}
.b{display:inline-block;padding:1px 8px;border-radius:10px;font-size:12px;font-weight:700;color:#fff}
.pass{background:#2e9e4f}.warn{background:#c08a00}.fail{background:#c0392b}.undetermined{background:#6f7780}
.s0{background:#eaf7ee}.s1{background:#e7f4ea}.s2{background:#fff6e0}.s3{background:#ffe9cc}.s4{background:#ffd9cc}.s5{background:#ffccc0}
.c{color:#888;font-size:12px}.reasons{color:#b03}.sum{color:#555;font-style:italic}
.qc-imgs{display:flex;gap:6px;margin-top:6px;flex-wrap:wrap}
.qc-thumb{width:96px;height:96px;object-fit:cover;border:1px solid #d8d8dc;border-radius:4px;background:#f0f0f2;cursor:zoom-in}
</style></head><body>
<h1>角色漂移检测报告</h1>
<h2>比对基准：character-refs 十视图身份圣经卡 · 双做后端（视觉 API 主力 + OmniStudio 本地兜底）</h2>
<h2>本剧配饰线索按角色 asset.json 动态提取，只作参考；两图都看不到可比依据的维度记为「证据不足」，不判漂移</h2>
<table><tr><th>帧</th><th>结论</th><th>维度</th><th>分</th><th>证据</th></tr>
${rows}
</table></body></html>`;
  writeFileSync(out, html);
  console.log('✓ 报告 → ' + out);
}

async function main() {
  const [cmd, ...rest] = process.argv.slice(2);
  if (!cmd) { console.log('子命令：dims | check | scan | pair-scan | report（--help 看上面注释）'); process.exit(0); }
  if (cmd === 'dims') return cmdDims();
  if (cmd === 'check') return cmdCheck(rest);
  if (cmd === 'scan') return await cmdScan(rest);
  if (cmd === 'pair-scan') return await cmdPairScan(rest);
  if (cmd === 'report') return cmdReport(rest);
  bad('未知子命令：' + cmd);
}

const __invoked = process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href;
if (__invoked) main().catch((e) => { console.error(e); process.exit(1); });
