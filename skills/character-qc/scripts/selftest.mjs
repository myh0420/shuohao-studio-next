// character-qc 自测：覆盖维度模型、阈值、容忍解析、圣经卡加载、后端选择、CLI dry-run
import assert from 'node:assert';
import { mkdtempSync, writeFileSync, mkdirSync, rmSync, existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import {
  DRIFT_DIMS, DIM_BY_ID, verdict, parseVerdict, loadBibleCards, selectBackends,
} from './core.mjs';
import { cmdScan } from './character-qc.mjs';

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

rmSync(tmp, { recursive: true, force: true });
console.log(`\n✓ ${passed} 项 character-qc 自测全部通过`);
