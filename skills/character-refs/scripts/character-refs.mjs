#!/usr/bin/env node
// character-refs —— 角色参考图：一张确认过的正面全身照为根，按档位往上加图。
// 零依赖，node >= 18 直接跑。出图走 models.mjs 的适配器；其余全部确定性。

import { existsSync, mkdirSync, readFileSync, realpathSync, writeFileSync } from 'node:fs';
import { basename, dirname, join, relative, resolve, sep } from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import {
  ANCHOR, DEFAULT_LOOK, DEFAULT_TIER, DETAIL_SLOTS, SOURCES, VIEWS, allViews, anchorUsable, assetFromIntake, buildPrompt, confirmTable, confirmTableMarkdown, current,
  human, intakeProblems, padDisplay, recordVersion, resolveDescription, resolveLayers, resolveLookLayer, resolveRefs, skinBand, staleCodes, staleReasons, staleText, tenViewRefs, viewsOfTier,
} from './core.mjs';
import { recommendLook, subjectLookDescription, STYLE_NAMES, SUBJECT_TYPES } from './subject-look-mapping.mjs';
import { BUILTIN, fmt, uiFor, uiTemplate } from './i18n.mjs';
import { DEFAULT_LOOK_ID, LOOKS, findLook, lookName, lookProblems, lookSnapshot } from './looks.mjs';
import { decode, flattenAlpha } from './png.mjs';
import { CONFIG_PATH, configMissing, generate, loadConfig, maskConfig, modelKind, saveConfig, tmpRoot } from './models.mjs';

const readJson = (p) => JSON.parse(readFileSync(resolve(p), 'utf8'));

/** --look 的值：先当预设名（写实 / realistic / 动漫 / anime …），不是预设再当 JSON 文件路径。 */
export function resolveLookArg(arg) {
  if (arg == null) return lookSnapshot(findLook(DEFAULT_LOOK_ID));
  const preset = findLook(arg);
  if (preset) return lookSnapshot(preset);
  if (!existsSync(resolve(arg))) throw new Error(`没有叫「${arg}」的画风预设，也没有这个文件。可用预设：${LOOKS.map((l) => `${l.label.zh} / ${l.id}`).join('，')}`);
  const look = readJson(arg);
  const probs = lookProblems(look);
  if (probs.length) throw new Error(`画风文件 ${arg} 有问题：\n${probs.join('\n')}`);
  return { id: look.id ?? 'custom', ...look };
}
const writeJson = (p, x) => writeFileSync(resolve(p), JSON.stringify(x, null, 2) + '\n', 'utf8');
function flag(rest, name, fallback = null) {
  const i = rest.indexOf(name);
  return i >= 0 && rest[i + 1] && !rest[i + 1].startsWith('--') ? rest[i + 1] : fallback;
}
const posArgs = (rest) => rest.filter((a, i) => !a.startsWith('--') && !(i > 0 && rest[i - 1].startsWith('--') && !['--no-confirm'].includes(rest[i - 1])));
export const safeName = (s) => String(s).trim().replace(/[\s/\\:*?"<>|·]+/g, '-').replace(/^-+|-+$/g, '') || 'character';

/* ------------------------------------------------------------------ */
/* 一次性输入的模板                                                       */
/* ------------------------------------------------------------------ */
export const INTAKE_TEMPLATE = {
  _说明: [
    '用户一次性描述角色，由你（模型）拆进下面各字段；缺的自动补，并如实标 source：stated 原话 / inferred 推断 / default 默认。',
    'lang 是确认表和报告的语言，照用户说话的语言填（zh / en / ja 内置；其他语言先运行 ui-template <lang> 翻一份放进 ui 字段）。',
    'en 进出图提示词，永远英文：不写角色名、不写画风词、不写 (inferred) 之类标记；text 给人看，用 lang 指定的语言写。',
    '年龄、性别、年代推不出来就问用户——只有这三样不许自己编。',
    'build / skin / backCue 可省：皮肤按年龄给缺省，背面按发型与服装拼。',
    '细节图（最多 8 个）怎么挑：用户点名的优先（source: stated）；没点名就挑这个角色最能认出来的地方（配饰、腰间挂的东西、特别的鞋……）；',
    '实在没有特别的，用默认槽位 hair / neck / sleeve / feet 兜底——这四个是实测稳定的。',
    '默认槽位之外使用 slot: custom，另写 id（小写英文）和 part（hair / neck / hands / waist / body / feet）；自定义的会标「未实测」。',
    '脸上的特征（眼镜、疤、痣）不出细节图：写进 face，正脸大头照里就看得清；用户点名要脸部特写时照这个说明。',
    '细节只写这个部位本身（例：the tip of one of her long black braids, tied with faded red string），不写 close-up、特写之类取景词——取景由脚本按部位加。',
    '细节里的东西必须已经写在外貌或服装里：细节只决定拍哪些特写，不给角色添新东西。',
    '写完运行 intake-check，把打印出的确认表给用户看，确认后再 new。',
  ],
  name: '角色名（只用于文件名与报告，不进提示词）',
  lang: 'zh',
  source: '出处，可省',
  identity: { age: 19, gender: 'female', en: 'A slender nineteen-year-old Chinese young woman, 1930s Republican-era China', text: '19 岁女学生，民国', source: 'stated' },
  face: { en: 'Oval face with soft rounded cheeks, large dark wary eyes, straight fine eyebrows, thin lips', text: '鹅蛋脸……', source: 'stated' },
  hair: { en: 'Centre-parted black hair in two long braids', text: '中分黑发，两条长辫', source: 'stated' },
  outfit: {
    id: 'default', label: '常态',
    top: { en: 'a dark navy cotton student tunic with a plain white collar, slightly faded at the cuffs', text: '藏青棉布学生装，白领', source: 'inferred' },
    bottom: { en: 'a dark mid-calf pleated skirt, white socks and black cloth shoes', text: '深色及膝百褶裙、白袜、黑布鞋', source: 'inferred' },
    details: [
      { slot: 'hair', en: 'the tip of one of her long black braids, tied with faded red string', text: '辫梢系褪色红绳', source: 'stated' },
      { slot: 'neck', en: 'the plain white collar and the cloth-knot button of her dark navy cotton tunic', text: '白领口与盘扣', source: 'inferred' },
      { slot: 'sleeve', en: 'the dark navy cotton cuff, faded and slightly frayed at the edge', text: '洗旧的袖口', source: 'inferred' },
      { slot: 'feet', en: 'black cloth shoes with a single strap and white cotton socks', text: '一字带黑布鞋、白棉袜', source: 'inferred' },
    ],
  },
};

/* ------------------------------------------------------------------ */
/* 出图                                                                  */
/* ------------------------------------------------------------------ */
async function genViews(assetPath, viewIds, opts) {
  const cfg = loadConfig();
  const miss = configMissing(cfg);
  if (miss.length) throw new Error(`还没完成初次设置，缺：${miss.join('、')}——先运行 config（见 SKILL.md Step 0）`);
  const dir = dirname(resolve(assetPath));
  const asset = readJson(assetPath);
  const oid = opts.outfit;
  const outfit = asset.outfits[oid];
  if (!outfit) throw new Error(`没有造型 ${oid}`);
  // 单一事实源：出图前先把「全量人物描述」写进 asset.json。Node front-full 与
  // Python 十视图（composite/direct，后跑）读同一份，从根上消灭两套描述派生。
  // 对所有造型都落，Python 读哪个 oid 都拿得到；只写变了的，避免无谓改写文件。
  for (const key of Object.keys(asset.outfits)) {
    const d = resolveDescription(asset, key);
    if (d) asset.outfits[key].resolvedDescription = d;
  }
  writeJson(assetPath, asset);
  let failed = 0;
  for (const view of viewIds) {
    const isAnchor = view === ANCHOR;
    const model = opts.profile
      ? `profile:${opts.profile}`
      : (opts.model ?? (isAnchor ? cfg.anchorModel : cfg.deriveModel));
    modelKind(model);
    if (!isAnchor) {
      const u = anchorUsable(asset, oid);
      if (!u.ok) throw new Error(u.why);
    }
    const pr = buildPrompt(asset, oid, view, outfit.look, model);
    if (view === 'ten-view') {
      // 十视图参考图模式：both（默认，front-full + face-front）/ face（只挂大头照，锁脸）/ front（只挂锚点，锁衣服）。
      // TEN_VIEW_REFS 环境变量优先——流水线（webapp/server.py ⑥）用它把 config.json 的 ten_view_refs 传进来。
      const mode = process.env.TEN_VIEW_REFS || cfg.ten_view_refs || 'both';
      pr.refs = tenViewRefs(mode);
      console.log(`· ten-view 参考图模式 ${mode}：${pr.refs.join(' + ')}`);
    }
    const { refs, notes } = isAnchor ? { refs: [], notes: [] } : resolveRefs(asset, oid, pr);
    // 实际交给模型的文件路径。裁剪成功时只换这个文件，绝不改 refs 里的版本引用。
    let modelRefFiles = refs.map((r) => join(dir, r.file));
    // 自定义 detail（waist / hands）的参考图若挂 front-full，模型会画脸（因为参考图里有完整人脸）。
    // 改为裁剪 front-full 的腰/手区域作为参考图，让模型直接看真实服装细节，不靠文字描述锁材质。
    // crop_waist.py 裁剪后存进临时目录，由 Python 负责坐标计算（Node 无图像库）。
    const DETAIL_PARTS = new Set(['waist', 'hands', 'hair', 'neck']);
    if (pr.part && DETAIL_PARTS.has(pr.part) && refs.some((r) => r.view === ANCHOR)) {
      try {
        const anchorFile = refs.find((r) => r.view === ANCHOR).file;
        const cropOut = join(dir, `.crop-${view}.png`);
        const rpy = spawnSync(process.env.PYTHON || (process.platform === 'win32' ? 'python' : 'python3'),
          [join(dirname(fileURLToPath(import.meta.url)), 'crop_waist.py'), join(dir, anchorFile), pr.part, cropOut],
          { encoding: 'utf8', timeout: 60_000 });
        if (rpy.status === 0) {
          const meta = JSON.parse(rpy.stdout.trim());
          if (meta.ok && existsSync(cropOut)) {
            // ★ 以前这里把 refs 整体替换成 `{view: part-cropped, v:0}` 伪视图，
            //   recordVersion 会把它写进版本记录；staleCodes 之后找不到这个视图，
            //   判「参考图不见了」→ 细节图刚出完就永久显示「已过期」，check 全红。
            //   现在只换交给模型的文件，版本引用仍是真实的 front-full（锚点换版时
            //   照样能正确判过期），裁剪图仍留在 .crop-* 方便调试。
            modelRefFiles = [cropOut];
            notes.push(`参考图改为裁剪后 ${pr.part} 区域`);
          }
        }
      } catch (e) {
        // 裁剪失败就降级到原始 front-full（保持健壮性）
        console.error(`△ detail 视图 ${view} 裁剪失败，回退到 front-full：${e.message}`);
      }
    }
    const seed = modelKind(model) === 'codex' ? null : (opts.seed ?? Math.floor(Math.random() * 2 ** 31));
    const t0 = Date.now();
    let buf;
    try {
      buf = await generate(model, { text: pr.text, negative: pr.negative, ratio: pr.ratio, refs: modelRefFiles, seed }, cfg);
    } catch (e) {
      failed++;
      console.error(`✗ ${view}：${e.message}`);
      continue;
    }
    const flat = flattenAlpha(buf);
    if (flat.changed) { buf = flat.buf; notes.push('模型给的是透明背景，已铺成白底'); }
    const { version, buf: out } = recordVersion(asset, oid, view, {
      buf, model, seed, prompt: pr, refs, notes, confirmMode: cfg.confirmAnchor && !opts.noConfirm ? 'wait' : 'auto',
    });
    mkdirSync(join(dir, oid), { recursive: true });
    writeFileSync(join(dir, version.file), out);
    const ident = version.id;
    const g = version.gates;
    writeJson(assetPath, asset);   // 每出一张就落盘：中途断了也不丢
    const bad = g.filter((x) => !x.ok);
    console.log(`${bad.length ? '△' : '✓'} ${ident}  ${model}  ${Math.round((Date.now() - t0) / 1000)}s${bad.length ? `  门未过：${bad.map((x) => `${x.label}（${x.detail}）`).join('；')}` : ''}${notes.length ? `  注：${notes.join('；')}` : ''}`);
    if (isAnchor && version.confirmed === false && !(cfg.confirmAnchor && !opts.noConfirm)) console.log(`  锚点没过门，自动确认不放行：看过图后运行 confirm ${assetPath}，或者重出锚点`);
    if (isAnchor && cfg.confirmAnchor && !opts.noConfirm) console.log(`  锚点待确认：看过图后运行 confirm ${assetPath}${oid !== 'default' ? ` --outfit ${oid}` : ''}`);
  }
  return failed;
}

/* ------------------------------------------------------------------ */
/* 检查                                                                  */
/* ------------------------------------------------------------------ */
export function checkReport(asset, oid) {
  const outfit = asset.outfits[oid];
  const lines = [];
  let problems = 0;
  const models = new Set();
  for (const [view, spec] of Object.entries(allViews(outfit))) {
    const cur = current(outfit, view);
    if (!cur) continue;
    models.add(cur.model);
    const bad = (cur.gates ?? []).filter((g) => !g.ok);
    const stale = staleReasons(asset, oid, view);
    problems += bad.length + (stale.length ? 1 : 0);
    const conf = view === ANCHOR ? (cur.confirmed === true ? ' · 已确认' : cur.confirmed === 'auto' ? ' · 自动确认' : ' · 待确认') : '';
    lines.push(`${bad.length || stale.length ? '✗' : '✓'} ${padDisplay(spec.label, 22)} v${cur.v} · ${cur.model}${conf}` +
      (bad.length ? `\n    门未过：${bad.map((g) => `${g.label}（${g.detail}）`).join('；')}` : '') +
      (stale.length ? `\n    已过期：${stale.join('；')}` : ''));
  }
  if (models.size > 1) lines.push(`注：这组图混用了 ${[...models].join(' / ')}——一致性来自同一张锚点，可以混用，但请多看一眼质感是否衔接`);
  return { text: lines.join('\n') || '（这个造型还没有图）', problems };
}

/* ------------------------------------------------------------------ */
/* 报告                                                                  */
/* ------------------------------------------------------------------ */
const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c]);
const rel = (from, abs) => relative(from, abs).split(sep).join('/');

function outfitSection(asset, oid, assetDir, outDir, ui) {
  const outfit = asset.outfits[oid];
  const V = allViews(outfit);
  const label = (view) => (VIEWS[view] ? ui.views[view] : V[view]?.detail?.slot === 'custom' ? V[view].label : ui.slots[V[view]?.detail?.slot] ?? view);
  const src = (view) => {
    const cur = current(outfit, view);
    return cur ? rel(outDir, join(assetDir, cur.file)) : null;
  };
  const img = (view, cls = 'img') => {
    const s = src(view);
    const why = s ? staleCodes(asset, oid, view).map((c) => staleText(c, ui)) : [];
    return s ? `<img class="${cls}${why.length ? ' stale' : ''}" src="${esc(s)}" alt="${esc(label(view))}"${why.length ? ` title="${esc(`${ui.stStale}：${why.join('; ')}`)}"` : ''} loading="lazy">`
      : `<div class="${cls} miss">${esc(fmt(ui.notGenerated, { n: V[view]?.tier ?? '?' }))}</div>`;
  };
  const anchor = current(outfit, ANCHOR);
  const conf = !anchor ? ui.noAnchor : anchor.confirmed === true ? ui.anchorConfirmed : anchor.confirmed === 'auto' ? ui.anchorAuto : ui.anchorPending;
  const has = (t) => viewsOfTier(outfit, t).some((v) => current(outfit, v));
  const tierNow = [4, 3, 2, 1].find(has) ?? 0;
  const L = resolveLayers(asset, oid);
  const F = ui.fields;
  const tag = (f) => (f?.source && f.source !== 'stated' ? `<span class="src">${esc(ui.sources[f.source])}</span>` : '') +
    (f?.slot === 'custom' ? `<span class="src">${esc(ui.untested)}</span>` : '');
  const text = (f) => (f?.auto === 'skin' ? ui.defaultSkin[skinBand(L.identity.age)] : f?.auto === 'back' ? ui.defaultBack : human(f));
  const idLine = fmt(ui.identityLine, { text: human(L.identity), age: L.identity.age, gender: ui[L.identity.gender] ?? L.identity.gender });
  const rows = [[F.identity, L.identity, idLine], [F.face, L.face], [F.hair, L.hair], ...(L.build ? [[F.build, L.build]] : []), [F.top, L.top], [F.bottom, L.bottom],
    [F.skin, L.skin], [F.backCue, L.backCue], ...L.details.map((d) => [fmt(F.detail, { x: d.slot === 'custom' ? d.id : ui.slots[d.slot] }), d])];
  const desc = `<details class="desc"><summary>${esc(ui.descSummary)}</summary><dl>${rows.map(([k, f, t]) => `<dt>${esc(k)}</dt><dd>${esc(t ?? text(f))}${tag(f)}</dd>`).join('')}</dl></details>`;
  const gateLabel = (g, spec) => (g.id === 'white' ? (spec.kind === 'face' ? ui.gates.whiteFace : spec.kind === 'full' ? ui.gates.whiteFull : ui.gates.white)
    : fmt(ui.gates[g.id] ?? g.label, { x: spec.ratio }));
  const table = Object.entries(V).map(([view, spec]) => {
    const cur = current(outfit, view);
    const stale = cur ? staleCodes(asset, oid, view) : [];
    const bad = (cur?.gates ?? []).filter((g) => !g.ok);
    const state = !cur ? `<span class="dim">${esc(ui.stNone)}</span>` : stale.length ? `<span class="bad">${esc(ui.stStale)}</span> ${esc(stale.map((c) => staleText(c, ui)).join('; '))}`
      : bad.length ? `<span class="bad">${esc(ui.stGate)}</span> ${esc(bad.map((g) => gateLabel(g, spec)).join('; '))}` : '<span class="ok">✓</span>';
    return `<tr><td>${esc(label(view))}${spec.tested === false ? ` <span class="src">${esc(ui.untested)}</span>` : ''}</td><td>${spec.tier}</td><td>${cur ? `v${cur.v}` : ''}</td><td>${esc(cur?.model ?? '')}</td><td>${esc(cur?.seed ?? '')}</td><td class="mono">${esc(cur?.id ?? '')}</td><td>${state}</td></tr>`;
  }).join('');
  const models = new Set(Object.keys(V).map((v) => current(outfit, v)?.model).filter(Boolean));
  const notes = [
    anchor && anchor.confirmed !== true ? `<p class="warn">${esc(conf)}</p>` : '',
    models.size > 1 ? `<p class="note">${esc(fmt(ui.mixed, { x: [...models].join(' / ') }))}</p>` : '',
  ].join('');
  const details = viewsOfTier(outfit, 3);
  const look = ui.looks[outfit.look?.id] ?? lookName(outfit.look, ui.htmlLang.split('-')[0]);
  // 有十视图身份圣经卡就不再排 front/side/back 转身图：圣经卡单图已含三全身 + 大半身肖像 + 六格肖像 + 底部配饰拆解，
  // 转身排的信息被完全覆盖，而 side-full / back-full 默认跳过不出（见 server.py ⑥ character_full_turn_views）。
  const tenv = current(outfit, 'ten-view');
  const detailRow = `<div class="details" style="--n:${Math.max(1, details.length)}">${details.map((v) => `<div class="cell">${img(v)}<em>${esc(label(v))}</em></div>`).join('')}</div>`;
  const sheet = tierNow <= 1
    ? `<div class="card1">${img(ANCHOR)}<div class="card1-info"><b>${esc(ui.tier1Only)}</b><p>${esc(conf)}</p>${desc}</div></div>`
    : tenv
      ? `<div class="sheet bible"><div class="bible-img">${img('ten-view')}</div>${detailRow}</div>${desc}`
      : `<div class="sheet"><div class="bust">${img('face-front')}</div><div class="right">
  <div class="turn">${['front-full', 'side-full', 'back-full'].map((v) => `<div class="full">${img(v)}<em>${esc(label(v))}</em></div>`).join('')}</div>
  ${detailRow}
</div></div>${desc}`;
  const extra = current(outfit, 'face-45') ? `<div class="extra">${img('face-45')}<span>${esc(ui.face45Extra)}</span></div>` : '';
  const T = ui.th;
  return `<section class="set"><h2>${esc(asset.name)} · ${esc(outfit.label)}<span>${esc(fmt(ui.tierN, { n: tierNow }))} · ${esc(conf)} · ${esc(fmt(ui.look, { x: look }))}</span></h2>
${notes}${sheet}
<details class="views"><summary>${esc(ui.allViews)}</summary><div class="vbody"><div class="tbl"><table><thead><tr><th>${esc(T.view)}</th><th>${esc(T.tier)}</th><th>${esc(T.version)}</th><th>${esc(T.model)}</th><th>${esc(T.seed)}</th><th>${esc(T.id)}</th><th>${esc(T.state)}</th></tr></thead><tbody>${table}</tbody></table></div>${extra}</div></details></section>`;
}

/**
 * 报告语言：--lang 优先，否则取第一个角色的 lang，都没有就中文。
 * 非内置语言要有完整的 ui：--ui 传入的文件，或资产里自带的。
 */
export function reportUi(items, { lang = null, ui = null } = {}) {
  const l = lang ?? items[0]?.asset.lang ?? 'zh';
  const custom = ui ?? items.find((it) => (it.asset.lang ?? 'zh') === l && it.asset.ui)?.asset.ui ?? null;
  return uiFor(l, custom);
}

export function renderHtml(items, outDir, opts = {}) {
  const ui = reportUi(items, opts);
  // 有过期的图才显示图例：红框就是「过期」的标记
  const anyStale = items.some(({ asset }) => Object.entries(asset.outfits).some(([oid, o]) => Object.keys(allViews(o)).some((v) => staleCodes(asset, oid, v).length)));
  const body = items.map(({ asset, assetDir }) => Object.keys(asset.outfits).map((oid) => outfitSection(asset, oid, assetDir, outDir, ui)).join('\n')).join('\n');
  return `<!doctype html><html lang="${esc(ui.htmlLang)}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>${esc(ui.title)}</title><style>
:root{--bg:#f2f2ef;--ink:#1c1f22;--ink2:#5f666c;--rule:#d4d6d1;--card:#fff;--ok:#2f6b47;--bad:#a3342a;--warn:#9a6a12}
@media (prefers-color-scheme:dark){:root:not([data-theme=light]){--bg:#16181a;--ink:#e7e8e6;--ink2:#9ba2a8;--rule:#34383c;--card:#1f2225;--ok:#6fbf8f;--bad:#e7867c;--warn:#e0b25a}}
:root[data-theme=dark]{--bg:#16181a;--ink:#e7e8e6;--ink2:#9ba2a8;--rule:#34383c;--card:#1f2225;--ok:#6fbf8f;--bad:#e7867c;--warn:#e0b25a}
body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.6 system-ui,-apple-system,"PingFang SC","Hiragino Sans","Hiragino Sans GB","Microsoft YaHei","Noto Sans CJK SC",sans-serif}
main{max-width:1400px;margin:0 auto;padding:24px 16px 56px}
h1{font-size:20px;margin:0 0 4px}.lead{color:var(--ink2);margin:0 0 16px}
.seg{display:inline-flex;border:1px solid var(--rule);border-radius:4px;overflow:hidden;margin:0 0 24px}
.seg button{font:inherit;font-size:13px;padding:6px 14px;border:0;background:var(--card);color:var(--ink2);cursor:pointer}
.seg button.on{background:var(--ink);color:var(--bg)}.seg button:focus-visible{outline:2px solid var(--ok);outline-offset:-2px}
.set{margin:0 0 44px}.set h2{font-size:16px;margin:0 0 10px;display:flex;gap:12px;align-items:baseline;flex-wrap:wrap}.set h2 span{font-size:12px;font-weight:400;color:var(--ink2)}
.warn{color:var(--warn);font-size:12px;margin:-4px 0 8px}.note{color:var(--ink2);font-size:12px;margin:-4px 0 8px}
.sheet{aspect-ratio:16/9;display:grid;grid-template-columns:34% 1fr;background:#fff;border:1px solid #cfd1cc}
.sheet.bible{display:block;aspect-ratio:auto}
.bible-img{margin-bottom:1.2%}
.bible-img .img{width:100%;display:block;background:#fff}
body:not(.with) .sheet{aspect-ratio:16/5.94}body:not(.with) .right{grid-template-rows:100%}body:not(.with) .turn{border-bottom:0}body:not(.with) .details{display:none}
.bust{border-right:1px solid #cfd1cc;overflow:hidden}.bust .img{width:100%;height:100%;object-fit:cover;object-position:top center;display:block}
.right{display:grid;grid-template-rows:66% 34%;min-height:0}
.turn{display:grid;grid-template-columns:repeat(3,1fr);border-bottom:1px solid #cfd1cc;min-height:0;padding:2% 2% 0}
.full,.cell{position:relative;min-height:0;display:flex;align-items:flex-end;justify-content:center;overflow:hidden}
.full .img{max-width:100%;max-height:100%;object-fit:contain;display:block}
.details{display:grid;grid-template-columns:repeat(var(--n),1fr);gap:1.2%;padding:1.2%;min-height:0}
.cell .img{width:100%;height:100%;object-fit:cover;display:block;border-radius:2px}
.full em,.cell em{position:absolute;top:3px;left:6px;font:500 11px/1 system-ui,"PingFang SC",sans-serif;font-style:normal;color:#6f767b;background:#fffd;padding:2px 4px;border-radius:2px}
.miss{display:flex;align-items:center;justify-content:center;color:#8f969a;font-size:12px;width:100%;height:100%;min-height:80px;background:#f6f6f4;border:1px dashed #d9dbd6;border-radius:2px}
.stale{outline:3px solid var(--bad);outline-offset:-3px}
.legend{display:flex;gap:8px;align-items:center;color:var(--bad);font-size:12px;margin:-6px 0 16px}.legend i{flex:none;width:22px;height:14px;background:#fff;outline:3px solid var(--bad);outline-offset:-3px}
.card1{display:grid;grid-template-columns:minmax(0,320px) 1fr;gap:20px;background:var(--card);border:1px solid var(--rule);border-radius:4px;padding:14px}
@media(max-width:700px){.card1{grid-template-columns:1fr}}
.card1 .img{width:100%;display:block;background:#fff;border-radius:2px}.card1-info b{font-size:14px}.card1-info p{color:var(--ink2);margin:4px 0 10px}
.desc,.views{margin-top:10px;background:var(--card);border:1px solid var(--rule);border-radius:4px;padding:8px 12px}
.desc summary,.views summary{cursor:pointer;font-size:13px;color:var(--ink2)}
dl{display:grid;grid-template-columns:max-content 1fr;gap:4px 14px;margin:10px 0 4px}dt{color:var(--ink2)}dd{margin:0}
.src{margin-left:8px;font-size:11px;padding:0 5px;border:1px solid var(--warn);color:var(--warn);border-radius:2px}
table{border-collapse:collapse;width:100%;font-size:12px;margin-top:8px}th,td{text-align:left;padding:4px 8px;border-bottom:1px solid var(--rule);vertical-align:top}
.mono{font-family:ui-monospace,Menlo,monospace}.ok{color:var(--ok)}.bad{color:var(--bad)}.dim{color:var(--ink2)}
.vbody{display:flex;gap:16px;align-items:flex-start}.tbl{flex:1;min-width:0;overflow-x:auto}
.extra{flex:none;margin-top:8px;display:flex;flex-direction:column;gap:4px;align-items:center;max-width:230px;font-size:12px;color:var(--ink2);text-align:center}
.extra .img{height:180px;max-width:100%;object-fit:contain;border:1px solid var(--rule);border-radius:2px;background:#fff}
@media(max-width:700px){.vbody{flex-direction:column}.extra{align-self:center}}
img.img{cursor:zoom-in}.lb{position:fixed;inset:0;background:#000c;display:none;align-items:center;justify-content:center}.lb.on{display:flex}.lb img{max-width:94vw;max-height:94vh}
</style></head><body><main>
<h1>${esc(ui.title)}</h1>
<p class="lead">${esc(ui.lead)}</p>
${anyStale ? `<p class="legend"><i></i>${esc(ui.staleLegend)}</p>` : ''}
<div class="seg" role="group" aria-label="${esc(ui.layout)}"><button data-l="without" class="on">${esc(ui.without)}</button><button data-l="with">${esc(ui.with)}</button></div>
${body}
</main><div class="lb" id="lb"><img alt=""></div>
<script>
const K='characterRefsLayout';
function setL(l){document.body.classList.toggle('with',l==='with');document.querySelectorAll('.seg button').forEach(b=>b.classList.toggle('on',b.dataset.l===l));try{localStorage.setItem(K,l)}catch(e){}}
let s=null;try{s=localStorage.getItem(K)}catch(e){}setL(s||'without');
document.querySelectorAll('.seg button').forEach(b=>b.addEventListener('click',()=>setL(b.dataset.l)));
const lb=document.getElementById('lb');document.addEventListener('click',e=>{const i=e.target.closest('img.img');if(i){lb.querySelector('img').src=i.src;lb.classList.add('on')}else if(e.target.closest('#lb'))lb.classList.remove('on')});
document.addEventListener('keydown',e=>{if(e.key==='Escape')lb.classList.remove('on')});
</script></body></html>`;
}

/* ------------------------------------------------------------------ */
/* CLI                                                                   */
/* ------------------------------------------------------------------ */
const USAGE = `character-refs.mjs —— 角色参考图

  config [--show]                          初次设置 / 查看配置（配置存在 skill 目录的 config.local.json）
         [--model m]                       主图与派生图都用 m（qwen / codex / openai / custom:<名字>）
         [--anchor-model m] [--derive-model m]   分开设置
         [--confirm-anchor yes|no]         出完锚点是否停下来等人确认
         [--qwen-env-file 路径] [--qwen-url 地址] [--codex-bin 路径]
         [--openai-env-file 路径] [--openai-base-url 地址] [--openai-model 名字]
         [--custom 名字=命令模板]
  intake-template                          打印一次性输入的模板（给模型填）
  intake-check <intake.json>               校验并打印确认表；有问题 exit 1
  new <intake.json> --out <目录> [--look 画风] [--force]   建角色资产 <目录>/<角色名>/asset.json
                                           画风：预设名（写实 / realistic / 动漫 / anime），或自定义的 look.json；默认写实
                                           --force：资产已存在时按新 intake 重建元数据（保留已生成的视图）
  looks                                    列出画风预设
  look-template [预设]                     打印一个预设的画风层，改完存成文件用 --look 传入
  restyle <asset.json> --look 画风 [--outfit id]   给已有角色换画风；已有的图全部标过期
  describe <asset.json> [--outfit id] [--write]
                                          打印角色的「全量人物描述」（所有出图链路的唯一事实源：
                                          身份/脸/发/身形/皮肤/服装全层/全部 details/backCue/画风三层 + hash）。
                                          --write：把结果写进 asset.json 的 outfits[oid].resolvedDescription
                                          （Python 十视图 composite/direct 优先读它，不传则读已存的）。
  prompt <asset.json> <视图> [--outfit id]  打印这张图的提示词、反向词、比例、参考图
  gen <asset.json> [<视图>... | --tier N]  出图；不给视图和档位 = 补齐默认的第二档（锚点、大头照、侧面、背面）；
                                           已有的视图再出一次就是新版本（重出）
      [--outfit id] [--model m] [--profile p] [--seed n] [--reason 文字] [--no-confirm]
                                            --profile p：走 config/models.json 的 image_profile 出图引擎
                                            （agnes / media-gateway / ark / openai）；不传则用 skill 自带配置（anchorModel/deriveModel）
  gen-studio <asset.json> [--force] [--concurrency N] [--only left|mid|expr|macro|back] [--profile agnes|ark|openai|comfyui_local]
      十视图「成功逻辑版」：分格生成+代码拼贴+锚图驱动（右区六格统一正面只换表情）；
      读 asset.json 出图，需 AGNES_API_KEY。默认推荐；与 gen ten-view / compose 并行。
  gen-direct <asset.json> [--force] [--outfit id] [--profile <p>] [--attempts N] [--priority img2img|txtonly] [--concurrency N]
      十视图「直接生成（自动档）」：整卡一次出图，省请求（1~3 次 vs 分格 ~18 次）。
      两个子模式按顺序尝试，任一达标即落盘；全链未达标自动回退 gen-studio 保底。
      布局分区由强 prompt 约束，只产整卡不产 parts/。
      --priority：直接生成内部子模式优先级（可用 TEN_VIEW_DIRECT_PRIORITY 环境变量设置）：
                  img2img=图生图优先（默认，带 face-front 定妆图锁身份，1923 合格 / 1312 换桶）→ 纯文本兜底；
                  txtonly=纯文本优先（不传图、更干净省请求）→ 图生图兜底。默认零扰动=img2img。
      --concurrency：仅「回退 gen-studio」时分格并发出图数（direct 整卡本身不并发），默认 3。
      --attempts：图生图换桶最多尝试次数（默认 3）。默认 profile=media-gateway-image(8798)。
  confirm <asset.json> [--outfit id]       确认锚点
  check <asset.json> [--outfit id]         检查门与过期；有问题 exit 1
  render <asset.json>... [--out report.html] [--lang 代码] [--ui ui.json]
                                           出报告（默认不显示细节图，页面上可切换）；语言默认取资产的 lang
  ui-template <语言代码>                   非内置语言（zh / en / ja 之外）的界面文案骨架，翻译后放进 intake 的 ui
  confirm-table <intake.json> [--format text|markdown] [--subject <题材>] [--style <画风大类>]
                                           打印确认表；--format markdown 时输出《AIGC角色资产卡提取专家》规范格式的 Markdown 表格
  look-recommend --subject <题材> [--style <画风大类>]
                                           根据题材×画风推荐预设 look id（参考规范附录：各题材‑画风映射词库）

视图：front-full（锚点，第一档） face-front side-full back-full（第二档）
      detail-hair detail-neck detail-sleeve detail-feet（第三档） face-45（第四档）
      古风题材支持 outfit.outer / outfit.skirt / outfit.cape / outfit.hairpin（多层服装字段）
      古风题材支持 outfit.primaryColor / outfit.accentColor（主配色/点缀色，进十视图底部微距格）`;

async function main(argv) {
  const [cmd, ...rest] = argv;
  if (!cmd || cmd === '-h' || cmd === '--help') { console.log(USAGE); return; }
  const oid = flag(rest, '--outfit', 'default');

  if (cmd === 'config') {
    const cfg = loadConfig();
    const set = (k, v) => { if (v !== null) cfg[k] = v; };
    const m = flag(rest, '--model');
    if (m) { modelKind(m); cfg.anchorModel = m; cfg.deriveModel = m; }
    for (const [f, k] of [['--anchor-model', 'anchorModel'], ['--derive-model', 'deriveModel']]) {
      const v = flag(rest, f);
      if (v) { modelKind(v); set(k, v); }
    }
    if (cfg.anchorModel && !cfg.deriveModel) cfg.deriveModel = cfg.anchorModel;   // 默认派生与主图同一个
    const ca = flag(rest, '--confirm-anchor');
    if (ca) {
      if (!['yes', 'no'].includes(ca)) throw new Error('--confirm-anchor 只能是 yes / no');
      cfg.confirmAnchor = ca === 'yes';
    }
    const qe = flag(rest, '--qwen-env-file'); if (qe) cfg.models.qwen.envFile = resolve(qe);
    const qu = flag(rest, '--qwen-url'); if (qu) cfg.models.qwen.url = qu;
    const cb = flag(rest, '--codex-bin'); if (cb) cfg.models.codex.bin = resolve(cb);
    const oe = flag(rest, '--openai-env-file'); if (oe) cfg.models.openai.envFile = resolve(oe);
    const ob = flag(rest, '--openai-base-url'); if (ob) cfg.models.openai.baseUrl = ob;
    const om = flag(rest, '--openai-model'); if (om) cfg.models.openai.model = om;
    const cu = flag(rest, '--custom');
    if (cu) {
      const i = cu.indexOf('=');
      if (i < 1) throw new Error('--custom 写成 名字=命令模板');
      cfg.models.custom[cu.slice(0, i)] = { cmd: cu.slice(i + 1) };
    }
    if (rest.some((a) => a.startsWith('--') && a !== '--show')) saveConfig(cfg);
    console.log(JSON.stringify(maskConfig(cfg), null, 2));
    const miss = configMissing(cfg);
    console.log(miss.length ? `\n还缺：${miss.join('、')}` : `\n✓ 配置完整（${CONFIG_PATH}）`);
    return;
  }

  if (cmd === 'intake-template') { console.log(JSON.stringify(INTAKE_TEMPLATE, null, 2)); return; }
  if (cmd === 'ui-template') {
    const [lang] = posArgs(rest);
    if (!lang) throw new Error(`用法：ui-template <语言代码>（内置 ${BUILTIN.join(' / ')} 不用翻）`);
    console.log(JSON.stringify(uiTemplate(lang), null, 2));
    return;
  }
  if (cmd === 'looks') {
    for (const l of LOOKS) console.log(`${l.id === DEFAULT_LOOK_ID ? '*' : ' '} ${padDisplay(l.label.zh, 10)} ${padDisplay(l.label.en, 18)} --look ${l.names.join(' | ')}`);
    console.log('\n* 为默认。自定义：look-template <预设> > my.json，修改后 --look my.json');
    return;
  }
  if (cmd === 'look-template') {
    const [name] = posArgs(rest);
    const preset = findLook(name ?? DEFAULT_LOOK_ID);
    if (!preset) throw new Error(`没有叫「${name}」的画风预设（looks 查看全部）`);
    console.log(JSON.stringify({ ...lookSnapshot(preset), id: 'custom', label: { zh: '我的画风', en: 'My style' } }, null, 2));
    return;
  }
  if (cmd === 'restyle') {
    const [p] = posArgs(rest);
    const lookArg = flag(rest, '--look');
    if (!p || !lookArg) throw new Error('用法：restyle <asset.json> --look <预设名或 look.json> [--outfit id]');
    const asset = readJson(p);
    const oid = flag(rest, '--outfit', 'default');
    const outfit = asset.outfits[oid];
    if (!outfit) throw new Error(`没有造型 ${oid}`);
    const before = lookName(outfit.look);
    outfit.look = resolveLookArg(lookArg);
    writeJson(p, asset);
    const n = Object.keys(outfit.views ?? {}).length;
    console.log(`✓ ${asset.name} · ${oid}：画风 ${before} → ${lookName(outfit.look)}` +
      (n ? `\n  已有的 ${n} 个视图全部标成过期（旧图保留）。从锚点开始重出：gen ${p} front-full` : ''));
    return;
  }

  if (cmd === 'intake-check') {
    const [p] = posArgs(rest);
    if (!p) throw new Error('用法：intake-check <intake.json>');
    const x = readJson(p);
    const probs = intakeProblems(x);
    if (probs.length) {
      console.error(`✗ ${probs.length} 处问题：\n${probs.map((s) => '  ' + s).join('\n')}`);
      process.exit(1);
    }
    console.log(confirmTable(x));
    console.log('\n〔推断〕〔默认〕是自动补的，请用户逐条看过；没问题再运行 new。');
    return;
  }

  if (cmd === 'confirm-table') {
    // 【增强③】Markdown 格式角色资产卡——对齐《AIGC角色资产卡提取专家》规范
    const [p] = posArgs(rest);
    const fmtFlag = flag(rest, '--format', 'text');
    if (!p) throw new Error('用法：confirm-table <intake.json> [--format text|markdown]');
    const x = readJson(p);
    const opts = {};
    const sub = flag(rest, '--subject');
    if (sub) opts.subject = sub;
    const sty = flag(rest, '--style');
    if (sty) opts.style = sty;
    const lid = flag(rest, '--look');
    if (lid) opts.lookId = lid;
    const ord = flag(rest, '--order');
    if (ord) opts.order = Number(ord);
    if (fmtFlag === 'markdown') {
      console.log(confirmTableMarkdown(x, opts));
    } else {
      console.log(confirmTable(x));
    }
    return;
  }

  if (cmd === 'look-recommend') {
    // 【增强①】题材×画风 → look 推荐
    const sub = flag(rest, '--subject');
    const sty = flag(rest, '--style', '写实真人摄影');
    if (!sub) throw new Error(`用法：look-recommend --subject <题材> [--style ${STYLE_NAMES.join(' / ')}] [--default-look 预设名]`);
    if (!SUBJECT_TYPES.includes(sub)) throw new Error(`未知题材「${sub}」，可用：${SUBJECT_TYPES.join(' / ')}`);
    if (!STYLE_NAMES.includes(sty)) throw new Error(`未知画风大类「${sty}」，可用：${STYLE_NAMES.join(' / ')}`);
    const lookId = recommendLook({ subject: sub, style: sty });
    const desc = subjectLookDescription({ subject: sub, style: sty });
    console.log(`题材：${sub}`);
    console.log(`画风大类：${sty}`);
    console.log(`推荐 look 预设：${lookId ?? '(无，需手动选)'}`);
    if (desc) console.log(`风格描述：${desc.styleDesc}`);
    console.log(`画质参数：${desc?.qualityTune ?? ''}`);
    return;
  }

  if (cmd === 'new') {
    const [p] = posArgs(rest);
    const out = flag(rest, '--out');
    const force = rest.includes('--force');
    if (!p || !out) throw new Error('用法：new <intake.json> --out <目录> [--look 预设名或 look.json] [--force]');
    const x = readJson(p);
    const probs = intakeProblems(x);
    if (probs.length) throw new Error(`输入没过校验，先跑 intake-check：\n${probs.join('\n')}`);
    const look = resolveLookArg(flag(rest, '--look'));
    const dir = join(resolve(out), safeName(x.name));
    const path = join(dir, 'asset.json');
    if (existsSync(path)) {
      if (!force) {
        // 默认（重跑/resume/普通重启顺带跑到这里）：资产已存在就干净跳过，保留已有资产与手动编辑，符合复用语义。
        // 旧的「抛错」会让所有重跑角色的 ③圣经卡 标红（其实无害），现改为干净跳过。
        console.log(`↷ ${path} 已存在，跳过（编辑该文件即可更新设定；如需按新设定重出加 --force）`);
        return;
      }
      // --force：用新 intake 重建元数据（身份/脸/发/服/画风），但【保留已生成的视图版本与
      // current 指针】——不丢历史图；下游 gen 用新提示词重出时会更新对应视图（解决「改了设定重跑不变」）。
      const old = readJson(path);
      const fresh = assetFromIntake(x, look);
      for (const [oid, o] of Object.entries(fresh.outfits)) {
        const oldO = old.outfits?.[oid];
        if (oldO?.views) { o.views = oldO.views; o.upgrades = oldO.upgrades ?? []; }
      }
      for (const key of Object.keys(fresh.outfits)) {
        const d = resolveDescription(fresh, key);
        if (d) fresh.outfits[key].resolvedDescription = d;
      }
      writeJson(path, fresh);
      console.log(`✓ ${path}（已用新设定更新元数据，保留已生成视图；下一步重出图即生效）`);
      return;
    }
    mkdirSync(dir, { recursive: true });
    const _fresh = assetFromIntake(x, look);
    for (const key of Object.keys(_fresh.outfits)) {
      const d = resolveDescription(_fresh, key);
      if (d) _fresh.outfits[key].resolvedDescription = d;
    }
    writeJson(path, _fresh);
    console.log(`✓ ${path}（画风：${lookName(look)}）\n  下一步：gen ${path}（先出锚点，再出大头照、侧面、背面）`);
    return;
  }

  if (cmd === 'describe') {
    const [p] = posArgs(rest);
    if (!p) throw new Error('用法：describe <asset.json> [--outfit id] [--write]');
    const asset = readJson(p);
    const d = resolveDescription(asset, oid);
    if (!d) throw new Error(`没有造型 ${oid}`);
    if (rest.includes('--write')) {
      for (const key of Object.keys(asset.outfits)) {
        const one = resolveDescription(asset, key);
        if (one) asset.outfits[key].resolvedDescription = one;
      }
      writeJson(p, asset);
      console.log(`✓ 已写入 ${p}（${Object.keys(asset.outfits).length} 个造型的 resolvedDescription）`);
    } else {
      console.log(JSON.stringify(d, null, 2));
    }
    return;
  }

  if (cmd === 'prompt') {
    const [p, view] = posArgs(rest);
    if (!p || !view) throw new Error('用法：prompt <asset.json> <视图> [--outfit id]');
    const asset = readJson(p);
    let _model4prompt = null; try { const _c = loadConfig(); _model4prompt = _c.deriveModel || _c.anchorModel; } catch {}
    console.log(JSON.stringify(buildPrompt(asset, oid, view, asset.outfits[oid]?.look ?? DEFAULT_LOOK, _model4prompt), null, 2));
    return;
  }

  if (cmd === 'gen') {
    const [p, ...views] = posArgs(rest);
    const tier = flag(rest, '--tier');
    if (!p) throw new Error('用法：gen <asset.json> [<视图>... | --tier N]');
    const asset = readJson(p);
    const outfit = asset.outfits[oid];
    if (!outfit) throw new Error(`没有造型 ${oid}`);
    const all = allViews(outfit);
    let list = tier ? viewsOfTier(outfit, Number(tier)) : views;
    if (!tier && !views.length) {
      // 默认：把第一、二档里还没出的、已过期的补齐。锚点要人确认时，出完锚点先停，确认后再跑同一条命令接着出
      const todo = Object.keys(all).filter((v) => all[v].tier <= DEFAULT_TIER && (!current(outfit, v) || staleReasons(asset, oid, v).length));
      if (!todo.length) { console.log(`✓ 默认的第 ${DEFAULT_TIER} 档已经齐了。要细节图：gen ${p} --tier 3`); return; }
      const cfg = loadConfig();
      list = todo.includes(ANCHOR) && cfg.confirmAnchor && !rest.includes('--no-confirm') ? [ANCHOR] : todo;
    }
    for (const v of list) if (!all[v]) throw new Error(`没有视图 ${v}（可用：${Object.keys(all).join(' / ')}）`);
    if (!list.length) throw new Error(`第 ${tier} 档没有可出的视图${Number(tier) === 3 ? '（造型里没写细节）' : ''}`);
    if (tier && Number(tier) > 1) {
      outfit.upgrades = [...(outfit.upgrades ?? []), { tier: Number(tier), reason: flag(rest, '--reason', '手动升档'), at: new Date().toISOString() }];
      writeJson(p, asset);
    }
    const seed = flag(rest, '--seed');
    const failed = await genViews(p, list, { outfit: oid, model: flag(rest, '--model'), profile: flag(rest, '--profile'), seed: seed === null ? null : Number(seed), noConfirm: rest.includes('--no-confirm') });
    if (failed) process.exit(1);
    if (!tier && !views.length && list.length === 1 && list[0] === ANCHOR) console.log(`  确认后再运行 gen ${p}，接着出大头照、侧面、背面`);
    return;
  }

  if (cmd === 'compose') {
    // 十视图拼图：各区单图独立生成（缺的自动补出），再由 scripts/compose_ten_view.py 确定性格局合成。
    // 取代「让模型一次画对 10+ 区域」——那条路实测不可控（六格缺格、底带进人形、中底重叠、中间人物退化成正面）。
    const [p] = posArgs(rest);
    if (!p) throw new Error('用法：compose <asset.json> [--outfit id]');
    const dir = dirname(resolve(p));
    const asset = readJson(p);
    const outfit = asset.outfits[oid];
    if (!outfit) throw new Error(`没有造型 ${oid}`);
    const all = allViews(outfit);
    // 底部带：资产 details 的微距特写（优先 waist/hair/neck 这些认人配件，最多 5 格）
    const detailIds = (outfit.details ?? []).map((d) => `detail-${d.slot === 'custom' ? d.id : d.slot}`);
    const rank = (id) => {
      const d = (outfit.details ?? []).find((x) => `detail-${x.slot === 'custom' ? x.id : x.slot}` === id);
      const order = ['waist', 'hair', 'neck', 'hands', 'sleeve', 'feet'];
      return order.indexOf(d?.part ?? d?.slot ?? '');
    };
    const bottomViews = detailIds.filter((v) => all[v]).sort((a, b) => rank(a) - rank(b)).slice(0, 5);
    // 拼图部件：左区大半身肖像 + 中区三全身 + 右区六格 + 底部带微距
    const parts = ['face-front', 'front-full', 'side-full', 'back-full',
      'face-45', 'back-head', 'face-down', 'face-up', 'face-happy', 'face-angry', ...bottomViews];
    const missing = parts.filter((v) => !current(outfit, v));
    if (missing.length) {
      console.log(`· 拼图部件缺失，先补出：${missing.join('、')}`);
      const failed = await genViews(p, missing, { outfit: oid, noConfirm: true });
      if (failed) throw new Error(`${failed} 个部件生成失败，已中止拼图`);
      const fresh = readJson(p); // genViews 每出一张就落盘，重读拿最新 current
      Object.assign(asset, fresh);
    }
    // 布局常量（画布 1248×768 = 21:13，与历史 ten-view 版本一致）
    // 布局常量（画布 1248x768 = 21:13）。
    // 按 v1 模型生成版的视觉比例设计：左半身~25%，中区三全身~45%，右六格~25%，底带~20%
    const M = 14, G = 10, CW = 1248, CH = 768, BOTTOM_H = 160;
    const TOP_H = CH - 2 * M - G - BOTTOM_H;
    // 左区半身肖像：宽400px，高570px（匹配face-front的4:5比例）
    const LEFT_W = 400;
    // 中区三全身：每格380x570px（匹配front-full的2:3比例）
    const CENTER_CELL_W = 380;
    const CENTER_W = 3 * CENTER_CELL_W + 2 * G;
    // 右区六格表情：剩余空间
    const RIGHT_W = CW - 2 * M - LEFT_W - CENTER_W - 2 * G;
    // 计算位置
    const CENTER_X = M + LEFT_W + G;
    const RIGHT_X = CW - M - RIGHT_W;
    const BOTTOM_Y = M + TOP_H + G;
    const cellW = (RIGHT_W - G) / 2;
    const cellH = (TOP_H - 2 * G) / 3;
    const out2 = asset.outfits[oid];
    const fileOf = (v) => { const c = current(out2, v); return c ? join(dir, c.file) : null; };
    const cells = [
      // 左区：半身肖像，cover模式填充整个格子
      { view: 'face-front', box: [M, M, LEFT_W, TOP_H], mode: 'cover' },
      // 中区：三个全身图，contain-bottom确保脚部对齐底部
      { view: 'front-full', box: [CENTER_X, M, CENTER_CELL_W, TOP_H], mode: 'contain-bottom' },
      { view: 'side-full', box: [CENTER_X + CENTER_CELL_W + G, M, CENTER_CELL_W, TOP_H], mode: 'contain-bottom' },
      { view: 'back-full', box: [CENTER_X + 2 * (CENTER_CELL_W + G), M, CENTER_CELL_W, TOP_H], mode: 'contain-bottom' },
      // 右区：六格表情，每个格子约100×120px
      { view: 'face-45', box: [RIGHT_X, M, Math.floor(RIGHT_W / 2) - Math.floor(G / 2), Math.floor(TOP_H / 3) - Math.floor(G / 2)], mode: 'cover' },
      { view: 'back-head', box: [RIGHT_X + Math.floor(RIGHT_W / 2), M, Math.floor(RIGHT_W / 2), Math.floor(TOP_H / 3) - Math.floor(G / 2)], mode: 'cover' },
      { view: 'face-down', box: [RIGHT_X, M + Math.floor(TOP_H / 3) + Math.floor(G / 2), Math.floor(RIGHT_W / 2) - Math.floor(G / 2), Math.floor(TOP_H / 3) - Math.floor(G / 2)], mode: 'cover' },
      { view: 'face-up', box: [RIGHT_X + Math.floor(RIGHT_W / 2), M + Math.floor(TOP_H / 3) + Math.floor(G / 2), Math.floor(RIGHT_W / 2), Math.floor(TOP_H / 3) - Math.floor(G / 2)], mode: 'cover' },
      { view: 'face-happy', box: [RIGHT_X, M + 2 * (Math.floor(TOP_H / 3) + Math.floor(G / 2)), Math.floor(RIGHT_W / 2) - Math.floor(G / 2), Math.floor(TOP_H / 3) - Math.floor(G / 2)], mode: 'cover' },
      { view: 'face-angry', box: [RIGHT_X + Math.floor(RIGHT_W / 2), M + 2 * (Math.floor(TOP_H / 3) + Math.floor(G / 2)), Math.floor(RIGHT_W / 2), Math.floor(TOP_H / 3) - Math.floor(G / 2)], mode: 'cover' },
    ];
    if (bottomViews.length) {
      const bw = (CW - 2 * M - (bottomViews.length - 1) * G) / bottomViews.length;
      // 底部微距格用 contain：四边留白，detail 图像照片贴在卡上，掩盖各图底色差异
      bottomViews.forEach((v, i) => cells.push({ view: v, box: [M + i * (bw + G), BOTTOM_Y, bw, BOTTOM_H], mode: 'contain' }));
    }
    // 背景色：多数部件图（face/full 类）四边是白底，画布统一纯白最无痕；
    // 旧版 ten-view 的米灰是模型自绘画风底，拼图版不再沿用。
    const bg = [255, 255, 255];
    const tmpSpec = join(tmpRoot(), `compose-${asset.name}-${oid}.json`);
    const tmpOut = join(tmpRoot(), `compose-${asset.name}-${oid}.png`);
    const usable = cells.filter((c) => fileOf(c.view));
    writeFileSync(tmpSpec, JSON.stringify({
      canvas: [CW, CH], bg, divider: [M, M + TOP_H + (G >> 1)],
      cells: usable.map((c) => ({ ...c, file: fileOf(c.view) })),
      out: tmpOut,
    }, null, 2), 'utf8');
    const py = process.env.PYTHON || (process.platform === 'win32' ? 'python' : 'python3');
    const r = spawnSync(py, [join(dirname(fileURLToPath(import.meta.url)), 'compose_ten_view.py'), tmpSpec], { encoding: 'utf8' });
    if (r.status !== 0 || !existsSync(tmpOut)) throw new Error(`拼图失败：${r.stderr || r.stdout || 'python 无输出'}`);
    const rep = JSON.parse(r.stdout.trim().split('\n').pop());
    if (rep.missed?.length) console.log(`△ 有格子缺图（留空）：${rep.missed.join('、')}`);
    const buf = readFileSync(tmpOut);
    const { version, buf: out } = recordVersion(asset, oid, 'ten-view', {
      buf, model: 'compose', seed: null,
      prompt: { text: '代码拼图：各区单图独立生成后按确定性格局合成（左大半身肖像 / 中三全身 / 右六格表情 / 底部配件微距）', negative: '' },
      refs: usable.map((c) => { const cur = current(out2, c.view); return { view: c.view, v: cur.v, sha256: cur.sha256 }; }),
      notes: ['compose 子命令拼图', `部件 ${usable.length} 张`, ...(bottomViews.length ? [`底部带：${bottomViews.join('、')}`] : [])],
      confirmMode: 'auto',
    });
    mkdirSync(join(dir, oid), { recursive: true });
    writeFileSync(join(dir, version.file), out);
    writeJson(p, asset);
    const bad = version.gates.filter((x) => !x.ok);
    console.log(`${bad.length ? '△' : '✓'} ${version.id}  compose  拼图${bad.length ? `  门未过：${bad.map((x) => `${x.label}（${x.detail}）`).join('；')}` : ''}`);
    return;
  }

  if (cmd === 'gen-studio') {
    // 十视图「成功逻辑」生成器（平安如意渡仙途项目打磨方案，通用化为读 asset.json 出图）：
    //   - 右区六格 = 6 张统一正面、同人、只换表情（平静/微笑/严肃/愤怒/悲伤/思索）
    //   - 分格生成 + 代码拼贴 + 锚图驱动（参考图：Agnes 走 extra_body.image，火山 ark 走顶层 image）
    //   - 背面图不镜像正面装饰；微距道具脱离人体
    // 出图引擎跟随 config/models.json 的 image_profile（--profile 可显式覆盖）：
    //   agnes / ark(火山 Seedream) / openai / comfyui_local。成功逻辑引擎无关。
    const [p] = posArgs(rest);
    if (!p) throw new Error('用法：gen-studio <asset.json> [--force] [--concurrency N] [--only left|mid|expr|macro|back] [--profile agnes|ark|openai|comfyui_local]');
    const dir = dirname(resolve(p));
    const asset = readJson(p);
    const outfit = asset.outfits[oid];
    if (!outfit) throw new Error(`没有造型 ${oid}`);
    const py = process.env.PYTHON || (process.platform === 'win32' ? 'python' : 'python3');
    const pyArgs = [join(dirname(fileURLToPath(import.meta.url)), 'studio_tenview.py'), p];
    if (rest.includes('--force')) pyArgs.push('--force');
    const conc = flag(rest, '--concurrency');
    if (conc) pyArgs.push('--concurrency', conc);
    const only = flag(rest, '--only');
    if (only) pyArgs.push('--only', only);
    if (oid) pyArgs.push('--outfit', oid);
    const prof = flag(rest, '--profile');
    if (prof) pyArgs.push('--profile', prof);
    const env = { ...process.env };
    // 透传前端选定 image_profile 对应的环境变量 key（如 ARK_API_KEY / OPENAI_API_KEY），
    // 让 studio_tenview.py 按 profile 用对应引擎的 key 出图（agnes 走 AGNES_API_KEY）
    const r = spawnSync(py, pyArgs, { encoding: 'utf8', timeout: 20 * 60_000, shell: false, env });
    if (r.stdout) process.stdout.write(r.stdout);
    if (r.stderr) process.stderr.write(r.stderr);
    if (r.status !== 0) throw new Error(`gen-studio 未完整生成（exit ${r.status}）；逐格成败见上方日志，常见原因：接口超时、Key 失效或 Pillow 缺失`);
    console.log(`✓ ${asset.name} · ${oid}：十视图（成功逻辑版）已生成到 ${join(dir, oid)}（下游 loadCharRefs 读取 default/ten-view.v1.png）`);
    return;
  }

  if (cmd === 'gen-direct') {
    // 十视图「直接生成（自动档）」：整卡一次出图，两个子模式（图生图 / 纯文本）按
    // --priority（或 env TEN_VIEW_DIRECT_PRIORITY，默认 img2img）排序、任一达标即落盘，
    // 只发 1~3 次请求而不是 composite 的 ~18 次。方案见 studio_direct.py。
    // 自动档全链未达标（studio_direct.py 退出码 2）时，自动回退 gen-studio 代码拼接保底，
    // 上层（webapp ⑥）只看到一步、契约不变。
    const [p] = posArgs(rest);
    if (!p) throw new Error('用法：gen-direct <asset.json> [--force] [--outfit id] [--profile agnes|media-gateway-image|ark|openai] [--attempts N] [--priority img2img|txtonly] [--concurrency N]');
    const dir = dirname(resolve(p));
    const asset = readJson(p);
    const outfit = asset.outfits[oid];
    if (!outfit) throw new Error(`没有造型 ${oid}`);
    const py = process.env.PYTHON || (process.platform === 'win32' ? 'python' : 'python3');
    const pyArgs = [join(dirname(fileURLToPath(import.meta.url)), 'studio_direct.py'), p];
    if (rest.includes('--force')) pyArgs.push('--force');
    if (oid) pyArgs.push('--outfit', oid);
    const prof = flag(rest, '--profile');
    if (prof) pyArgs.push('--profile', prof);
    const attempts = flag(rest, '--attempts');
    if (attempts) pyArgs.push('--attempts', attempts);
    // 直接生成内部子模式优先级：CLI --priority 透传给 studio_direct.py（它自己再读
    // env TEN_VIEW_DIRECT_PRIORITY 作兜底，因此 webapp 只需注入环境变量即可，不必改命令）。
    const priority = flag(rest, '--priority');
    if (priority) pyArgs.push('--priority', priority);
    const env = { ...process.env };
    const r = spawnSync(py, pyArgs, { encoding: 'utf8', timeout: 20 * 60_000, shell: false, env });
    if (r.stdout) process.stdout.write(r.stdout);
    if (r.stderr) process.stderr.write(r.stderr);
    if (r.status === 0) {
      console.log(`✓ ${asset.name} · ${oid}：十视图【直接生成】完成到 ${join(dir, oid)}（下游读取 ${oid}/ten-view.v1.png）`);
      return;
    }
    if (r.status === 3) {
      // P10 异步兜底：网关 202 已受理，整卡还在队列里，稍后由回调**直接写**
      // <oid>/ten-view.v1.png。这不是失败 —— 绝不能再跑一遍（否则抢同一个 dest、
      // 白烧一次整卡），也不能回退 composite（会和回调抢写同一张卡）。
      // 上层 ⑥ 的收口步骤（pipeline_steps._tenview_async_settle）会等回调落地，
      // 再调 studio_direct.py --settle 补重采样/副本/meta/派生参考图。
      console.log(`⏳ ${asset.name} · ${oid}：十视图【直接生成】已提交异步，回调落地后由 ⑥ 收口`);
      return;
    }
    if (r.status === 2) {
      // 自动档未达标 → 回退代码拼接（保底）。复用与 gen-studio 完全相同的调用，保证回退产物一致。
      console.log('↩ 直接生成未达标，自动回退代码拼接（gen-studio 分格 + 拼贴）保底…');
      const fbArgs = [join(dirname(fileURLToPath(import.meta.url)), 'studio_tenview.py'), p];
      if (rest.includes('--force')) fbArgs.push('--force');
      if (oid) fbArgs.push('--outfit', oid);
      if (prof) fbArgs.push('--profile', prof);
      const conc = flag(rest, '--concurrency');
      if (conc) fbArgs.push('--concurrency', conc);
      const fb = spawnSync(py, fbArgs, { encoding: 'utf8', timeout: 20 * 60_000, shell: false, env });
      if (fb.stdout) process.stdout.write(fb.stdout);
      if (fb.stderr) process.stderr.write(fb.stderr);
      if (fb.status !== 0) throw new Error(`gen-direct 自动档未达标，且回退 gen-studio 也失败（exit ${fb.status}）`);
      console.log(`✓ ${asset.name} · ${oid}：回退【代码拼接】十视图完成到 ${join(dir, oid)}`);
      return;
    }
    throw new Error(`gen-direct 配置/输入错误（exit ${r.status}）；详见上方日志`);
  }

  if (cmd === 'confirm') {
    const [p] = posArgs(rest);
    if (!p) throw new Error('用法：confirm <asset.json> [--outfit id]');
    const asset = readJson(p);
    const a = current(asset.outfits[oid] ?? {}, ANCHOR);
    if (!a) throw new Error('还没有锚点可确认');
    if (staleReasons(asset, oid, ANCHOR).length) throw new Error(`锚点已过期（${staleReasons(asset, oid, ANCHOR).join('；')}），先重出`);
    a.confirmed = true;
    a.confirmedAt = new Date().toISOString();
    writeJson(p, asset);
    console.log(`✓ 已确认 ${a.id}\n  下一步：gen ${p}（出齐默认的第二档：大头照、侧面、背面）`);
    return;
  }

  if (cmd === 'check') {
    const [p] = posArgs(rest);
    if (!p) throw new Error('用法：check <asset.json> [--outfit id]');
    const asset = readJson(p);
    const outfits = rest.includes('--outfit') ? [oid] : Object.keys(asset.outfits);
    let problems = 0;
    for (const o of outfits) {
      const r = checkReport(asset, o);
      console.log(`== ${asset.name} · ${asset.outfits[o].label}\n${r.text}`);
      problems += r.problems;
    }
    if (problems) process.exit(1);
    return;
  }

  if (cmd === 'render') {
    const paths = posArgs(rest);
    if (!paths.length) throw new Error('用法：render <asset.json>... [--out report.html]');
    const out = flag(rest, '--out');
    const outDir = out ? dirname(resolve(out)) : process.cwd();
    const uiPath = flag(rest, '--ui');
    const html = renderHtml(paths.map((p) => ({ asset: readJson(p), assetDir: dirname(resolve(p)) })), outDir,
      { lang: flag(rest, '--lang'), ui: uiPath ? readJson(uiPath) : null });
    if (out) { writeFileSync(resolve(out), html, 'utf8'); console.log(`✓ ${resolve(out)}`); } else process.stdout.write(html);
    return;
  }

  throw new Error(`未知命令 ${cmd}\n\n${USAGE}`);
}

function isMainModule() {
  try { return realpathSync(process.argv[1]) === realpathSync(fileURLToPath(import.meta.url)); } catch { return false; }
}
if (isMainModule()) {
  process.stdout.on('error', (e) => { if (e.code === 'EPIPE') process.exit(0); throw e; });
  main(process.argv.slice(2)).catch((e) => { console.error(`✗ ${e.message}`); process.exit(1); });
}
export { main };
