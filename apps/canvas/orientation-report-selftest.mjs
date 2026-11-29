// orientation-report-selftest.mjs —— 第⑧步「方位检视静态报告」渲染器自检
// 重点：file:// 双击必须能看 → 零 fetch、零 module import、数据全内联、内联 JS 语法正确。
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import vm from 'node:vm';
import { buildOrientationHtml } from './render-orientation-report.mjs';

let pass = 0;
const t = (n, f) => { try { f(); pass++; console.log('ok  ' + n); } catch (e) { console.error('FAIL ' + n + ' :: ' + e.message); process.exitCode = 1; } };

const root = mkdtempSync(join(tmpdir(), 'orientation-report-'));
const run = join(root, 'run-selftest');
mkdirSync(join(run, 'storyboard'), { recursive: true });
mkdirSync(join(run, 'staging'), { recursive: true });
const board = { episodes: [{ ep: 1, segments: [
  { id: 'E01-01', sceneIndex: 1, blocking: '走向桌边', cuts: [{ beats: [1], cameraPosition: 'C01+平视', lens: '35mm', eyeline: '', focus: '' }] },
] }] };
const staging = { source: 'selftest', locations: [{ sceneId: 'S01', name: '测试场景', items: [
  { name: '桌', plan: [0.1, 0.1, 0.5, 0.3], on: true, round: false },
] }], scenes: [{ ep: 1, scene: 1, sceneId: 'S01', places: [
  { name: '甲', present: true, item: '桌', side: 'north', along: 0.5, facing: 'south' },
] }] };
writeFileSync(join(run, 'storyboard', 'board.json'), JSON.stringify(board), 'utf8');
writeFileSync(join(run, 'staging', 'staging.json'), JSON.stringify(staging), 'utf8');

const html = buildOrientationHtml(run);
const inlineScript = () => { const m = html.match(/<script>([\s\S]*?)<\/script>/); assert.ok(m, '应有普通 script'); return m[1]; };

t('产物含 canvas 俯视图', () => assert.ok(html.includes('<canvas id="plan">')));
t('零 fetch（file:// 下不能请求接口）', () => assert.equal(html.includes('fetch('), false));
t('零 module import', () => assert.equal(html.includes('type="module"'), false));
t('board 数据内联', () => assert.ok(html.includes('const __BOARD__ = {')));
t('staging 数据内联', () => assert.ok(html.includes('const __STAGING__ = {')));
t('core 的 export 已剥离', () => assert.equal(html.includes('export const DIR_ANGLE'), false));
t('core 逻辑真内联（含 deriveSceneView）', () => assert.ok(html.includes('function deriveSceneView(')));
t('段 id 出现在内联数据里', () => assert.ok(html.includes('E01-01')));
t('标题带 run 名', () => assert.ok(html.includes('run-selftest')));
t('内联 JS 语法正确（防白屏）', () => { new vm.Script(inlineScript()); });
t('静态 boot 读内联数据', () => assert.ok(inlineScript().includes('state.board = __BOARD__')));

// 缺 staging.json：出简版，不抛错、不猜坐标
rmSync(join(run, 'staging', 'staging.json'));
const plain = buildOrientationHtml(run);
t('缺 staging 不抛错且出 null', () => assert.ok(plain.includes('const __STAGING__ = null;')));
t('缺 staging 明示不猜坐标', () => assert.ok(plain.includes('只显示文字，不猜坐标')));
t('缺 staging 仍有 canvas 骨架', () => assert.ok(plain.includes('<canvas id="plan">')));
t('缺 staging 时内联 JS 仍合法', () => { new vm.Script(plain.match(/<script>([\s\S]*?)<\/script>/)[1]); });

rmSync(root, { recursive: true, force: true });
console.log(`\n${pass} checks passed`);
