// character-qc 自测：覆盖维度模型、阈值、容忍解析、圣经卡加载、后端选择、CLI dry-run
import assert from 'node:assert';
import { mkdtempSync, writeFileSync, mkdirSync, rmSync, existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import {
  DRIFT_DIMS, DIM_BY_ID, verdict, parseVerdict, loadBibleCards, selectBackends,
  systemPrompt, userPrompt, buildAccessoryHint, NO_ANCHOR_RE,
} from './core.mjs';
import { cmdScan, cmdReport } from './character-qc.mjs';

let passed = 0;
const ok = (c, m) => { assert.ok(c, m); passed++; };
const eq = (a, b, m) => { assert.equal(a, b, `${m} — 期望 ${b}，实际 ${a}`); passed++; };

/* ---- 维度模型 ---- */
eq(DRIFT_DIMS.length, 8, '八个漂移维度');
eq(DIM_BY_ID.accessory.weight, 2.0, '配饰权重最高');
ok(DRIFT_DIMS.find((d) => d.id === 'face_shape'), '含脸型骨相维度');
ok(DRIFT_DIMS.find((d) => d.id === 'accessory'), '含标志性配饰维度');

/* ---- 阈值 ---- */
eq(verdict({ face_shape: { score: 0 }, accessory: { score: 0 } }).level, 'pass', '全 0 = pass');
eq(verdict({ face_shape: { score: 1 }, accessory: { score: 0 } }).level, 'pass', '最高 1 = pass');
eq(verdict({ face_shape: { score: 2 }, accessory: { score: 0 } }).level, 'warn', '最高 2 = warn');
eq(verdict({ face_shape: { score: 4 } }).level, 'fail', '任一 ≥4 = fail');
eq(verdict({ accessory: { score: 3 } }).level, 'fail', '配饰 ≥3 直接 fail（头号雷区）');
{
  const v = verdict({ accessory: { score: 3, note: '石刀消失' }, face_shape: { score: 0 } });
  ok(v.reasons.some((r) => r.startsWith('配饰漂移')), 'fail 结论带配饰证据');
}

/* ---- 容忍解析（VLM 夹带废话 / markdown 围栏）---- */
{
  const raw = '好的，这是分析：\n```json\n' +
    JSON.stringify({ scores: { face_shape: { score: 2, note: '脸略宽' }, accessory: { score: 0 } }, summary: '基本一致' }) +
    '\n```\n以上。';
  const p = parseVerdict(raw);
  ok(p.ok, '带围栏+废话仍可解析');
  eq(p.scores.face_shape.score, 2, '解析出脸型分');
  eq(p.verdict.level, 'warn', '解析后结论正确');
  eq(p.summary, '基本一致', 'summary 透传');
}
{
  const p = parseVerdict('完全不是 JSON 的乱回');
  ok(!p.ok && p.error, '乱回优雅降级（不崩）');
}
{
  // 缺维度补 0，越界夹紧
  const p = parseVerdict(JSON.stringify({ scores: { face_shape: { score: 9 } } }));
  eq(p.scores.face_shape.score, 5, '分数越界夹紧到 5');
  eq(p.scores.accessory.score, 0, '缺维度补 0');
}

/* ---- 后端选择 ---- */
eq(selectBackends('api', {}).join(), 'api', '显式 api');
eq(selectBackends('local', {}).join(), 'local', '显式 local');
ok(selectBackends('auto', { api: {}, local: {} }).length === 2, 'auto 双后端');
ok(selectBackends('auto', { api: {} }).includes('api'), 'auto 含 api');

/* ---- 圣经卡加载 ---- */
const tmp = mkdtempSync(join(tmpdir(), 'cq-'));
mkdirSync(join(tmp, '沈砚', 'default'), { recursive: true });
writeFileSync(join(tmp, '沈砚', 'asset.json'), JSON.stringify({ name: '沈砚', outfits: { default: {} } }));
writeFileSync(join(tmp, '沈砚', 'default', 'ten-view.v1.png'), 'PNG');
mkdirSync(join(tmp, '苏泠', 'default'), { recursive: true });
writeFileSync(join(tmp, '苏泠', 'asset.json'), JSON.stringify({ name: '苏泠', outfits: { default: {} } }));
writeFileSync(join(tmp, '苏泠', 'default', 'ten-view.v1.png'), 'PNG');
mkdirSync(join(tmp, '阿禾'), { recursive: true });
writeFileSync(join(tmp, '阿禾', 'asset.json'), JSON.stringify({ name: '阿禾', outfits: { default: {} } }));
{
  const m = loadBibleCards(tmp);
  eq(m.size, 3, '扫到三个角色');
  eq(m.get('沈砚').bible, '沈砚/default/ten-view.v1.png', '沈砚圣经卡路径');
  eq(m.get('苏泠').bible, '苏泠/default/ten-view.v1.png', '苏泠圣经卡路径');
  eq(m.get('阿禾').bible, null, '阿禾无圣经卡 = null');
}
{
  const empty = loadBibleCards(join(tmp, 'nope'));
  eq(empty.size, 0, '不存在目录 = 空 Map');
}

/* ---- CLI dry-run（不联网）---- */
{
  // 造两张帧
  const fdir = join(tmp, 'frames');
  mkdirSync(fdir, { recursive: true });
  writeFileSync(join(fdir, 'E01-01_f1.png'), 'PNG');
  writeFileSync(join(fdir, 'E01-02_f1.png'), 'PNG');
  const manifest = join(tmp, 'manifest.json');
  writeFileSync(manifest, JSON.stringify({ 'E01-01_f1.png': ['沈砚'], 'E01-02_f1.png': ['沈砚', '苏泠'] }));
  const out = join(tmp, 'res.json');
  await cmdScan([fdir, '--char-refs', tmp, '--manifest', manifest, '--dry-run', '--out', out]);
  ok(existsSync(out), 'dry-run 写出结果文件');
  const res = JSON.parse(readFileSync(out, 'utf8'));
  eq(res.length, 3, '两帧按 manifest 共 3 条（沈砚×2 + 苏泠×1）');
  ok(res.every((r) => r.dryRun), '全部为 dryRun（未联网）');
  ok(res.every((r) => r.backend), '每条标了后端');
}

/* ---- A：提示词去小说化 + 本剧配饰线索动态注入（2026-11-11 续修 12）---- */
{
  const sys = systemPrompt();
  const plain = userPrompt('任意角色');
  const all = sys + plain + DRIFT_DIMS.map((d) => d.ask).join('');
  for (const kw of ['石刀', '火纹河石', '素玉', '左额角旧疤', '沈砚', '苏泠']) {
    ok(!all.includes(kw), `提示词不含样例小说专属设定「${kw}」`);
  }
  ok(plain.includes('不要预设任何具体物件'), '无清单时明确要求按两图实际可见比对');
  ok(sys.includes('严禁引用任何其它作品'), 'systemPrompt 禁止引用其它作品设定');
  ok(sys.includes('无可比对锚点'), 'systemPrompt 要求无锚点时写标记');

  const asset = { outfits: { default: { details: [
    { slot: 'neck', text: '胸前悬挂一枚古朴玉佩，以粗麻绳系挂。' },
    { slot: 'feet', text: '皂色古制软底布靴，无系带，无金属配件。' },
    { slot: 'sleeve', text: '广袖褙子袖口松挽露出纤细双手。' },
    '一枚素银发簪',
  ] } } };
  const hint = buildAccessoryHint(asset);
  eq(hint.length, 2, '动态配饰线索只收配饰条目（neck + 字符串发簪）');
  ok(hint.some((x) => x.includes('玉佩')), '线索含本剧真实配饰');
  ok(!hint.some((x) => x.includes('软底布靴')), '纯服装/鞋履描述不进配饰线索');
  eq(buildAccessoryHint({}).length, 0, '无 asset 时线索为空');
  eq(buildAccessoryHint({ outfits: { default: { details: 'bad' } } }).length, 0,
     'details 非数组优雅降级');
  eq(buildAccessoryHint({ outfits: { default: { details: ['一枚素银发簪', '一枚素银发簪'] } } }).length,
     1, '线索去重');
  const withHint = userPrompt('陆沉', { accessories: hint });
  ok(withHint.includes('古朴玉佩'), '本剧配饰线索注入 userPrompt');
  ok(withHint.includes('不是必备项清单'), '明确标注线索不是必备清单');
  ok(!userPrompt('陆沉', { accessories: 'bad' }).includes('【本剧该角色外观细节参考】'),
     '非数组 accessories 优雅降级');
}

/* ---- B：无可比对锚点 → undetermined，不判漂移 ---- */
{
  ok(NO_ANCHOR_RE.test('两图均未见配饰 · 无可比对锚点'), '锚点标记可识别');
  const v1 = verdict({ accessory: { score: 5, note: '两图均未见配饰 · 无可比对锚点' },
                        face_shape: { score: 0 } });
  eq(v1.level, 'undetermined', '配饰 5/5 但无锚点 → 不判 fail');
  eq(v1.max, 0, '无锚点维度不计入 max');
  eq(v1.reasons.length, 0, '无锚点维度不进 reasons');
  eq(v1.undetermined.length, 1, '单列 undetermined 数组');
  const v2 = verdict({ accessory: { score: 0 }, face_shape: { score: 0 } });
  eq(v2.level, 'pass', '正常全 0 仍是 pass（零扰动）');
  eq(v2.undetermined.length, 0, '正常结果无 undetermined');
  const v3 = verdict({ accessory: { score: 5, note: '无可比对锚点' },
                       face_shape: { score: 4, note: '脸型完全变了' } });
  eq(v3.level, 'fail', '同帧另有真实漂移仍判 fail');
  eq(v3.undetermined.length, 1, '真实漂移与无锚点可共存');
  eq(verdict({ accessory: { score: 3, note: '配饰消失了' } }).level, 'fail',
     '配饰 ≥3 且无锚点标记时仍 fail（旧行为保留）');
  const p = parseVerdict(JSON.stringify({ scores: {
    accessory: { score: 5, note: '两图都看不到可比对配饰，无可比对锚点' },
  }, summary: '证据不足' }));
  eq(p.verdict.level, 'undetermined', 'parseVerdict 透传 undetermined');
  eq(p.verdict.undetermined[0].id, 'accessory', 'undetermined 标明维度 id');
}

/* ---- 报告：undetermined 中性徽章 + 证据不足标注 ---- */
{
  const src = join(tmp, 'res-undetermined.json');
  const rep = join(tmp, 'report-undetermined.html');
  writeFileSync(src, JSON.stringify([{
    frame: 'E01-05-c1.png', charName: '陆沉', level: 'undetermined', max: 0,
    reasons: [], scores: {}, summary: '两图都看不到可比对配饰',
    undetermined: [{ id: 'accessory', score: 0, note: '两图均未见配饰 · 无可比对锚点' }],
  }]));
  cmdReport([src, '--out', rep]);
  const h = readFileSync(rep, 'utf8');
  ok(h.includes('.undetermined{'), '报告 CSS 含 undetermined 中性样式');
  ok(h.includes('UNDETERMINED'), '报告 badge 显示 UNDETERMINED');
  ok(h.includes('证据不足 1 维（不判漂移）'), '报告标出证据不足维度数');
}

/* ---- 报告：待检帧 + 基准卡图片（QC 三道门得能看图核对） ---- */
{
  const run = join(tmp, 'run');
  mkdirSync(join(run, 'frames', 'E01'), { recursive: true });
  mkdirSync(join(run, 'cast', '陆沉', 'default'), { recursive: true });
  writeFileSync(join(run, 'frames', 'E01', 'E01-01-c1.png'), 'fake');
  writeFileSync(join(run, 'cast', '陆沉', 'asset.json'), JSON.stringify({ name: '陆沉' }));
  writeFileSync(join(run, 'cast', '陆沉', 'default', 'ten-view.v1.png'), 'fake');
  const src = join(run, 'qc-results.json');
  const rep = join(run, 'qc-report.html');
  writeFileSync(src, JSON.stringify([{
    frame: 'E01-01-c1.png', charName: '陆沉', level: 'pass', max: 0, reasons: [], scores: {},
  }]));
  cmdReport([src, '--out', rep]);   // 故意不设 cwd：图片路径必须相对结果文件算，不靠 cwd
  const h = readFileSync(rep, 'utf8');
  ok(h.includes('class="qc-thumb"'), '报告渲染出 QC 比对缩略图');
  ok(h.includes('src="frames/E01/E01-01-c1.png"'), '待检帧按相对 run 根的路径挂图');
  ok(h.includes('src="cast/陆沉/default/ten-view.v1.png"'), '基准卡按 asset.json 角色名挂图');
  ok((h.match(/class="qc-thumb"/g) || []).length === 2, '一行挂两张图（帧 + 卡）');
}
{
  // 没有图的老 run：报告要能降级成纯文字，不挂断链图。
  const src = join(tmp, 'res-noimg.json');
  const rep = join(tmp, 'report-noimg.html');
  writeFileSync(src, JSON.stringify([{ frame: 'E99-01-c1.png', charName: '路人', level: 'pass', max: 0 }]));
  cmdReport([src, '--out', rep]);
  const h = readFileSync(rep, 'utf8');
  ok(!h.includes('class="qc-thumb"'), '图不存在就不挂空缩略图');
  ok(h.includes('E99-01-c1.png'), '仍然保留文字帧名');
}

rmSync(tmp, { recursive: true, force: true });
console.log(`\n✓ ${passed} 项 character-qc 自测全部通过`);
