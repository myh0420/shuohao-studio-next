// orientation-selftest.mjs —— 统一方位层纯逻辑自检
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { placePoint, cameraOffset, deriveSceneView, sceneList, segmentsForScene, DIR_ANGLE } from './src/orientation-core.js';

let pass = 0;
const t = (n, f) => { try { f(); pass++; console.log('ok  ' + n); } catch (e) { console.error('FAIL ' + n + ' :: ' + e.message); process.exitCode = 1; } };

const board = JSON.parse(readFileSync(new URL('../../examples/尘镜归墟/integ/board.json', import.meta.url), 'utf8'));
const staging = {
  source: 'test', locations: [{ sceneId: 'S01', name: '渡口栈桥', items: [
    { name: '栈桥', plan: [0.2, 0.3, 0.8, 0.45], on: true, round: false },
    { name: '石墩', plan: [0.6, 0.6, 0.75, 0.75], on: true, round: true },
  ] }],
  scenes: [{ ep: 1, scene: 1, sceneId: 'S01', cast: [{ id: 'C01', name: '沈砚' }], places: [
    { id: 'C01', name: '沈砚', present: true, item: '栈桥', side: 'north', along: 0.5, posture: 'stand', facing: 'south' },
  ], extras: 0 }],
};

t('DIR_ANGLE 八方位齐全', () => assert.equal(Object.keys(DIR_ANGLE).length, 8));
t('placePoint 北侧贴框上边', () => { const p = placePoint(staging.locations[0].items[0], 'north', 0.5); assert.ok(p.y < 0.3); assert.ok(Math.abs(p.x - 0.5) < 1e-6); });
t('placePoint 东侧贴框右边', () => { const p = placePoint(staging.locations[0].items[0], 'east', 1); assert.ok(p.x > 0.8); });
t('cameraOffset 正面 = 0 偏移', () => assert.equal(cameraOffset(board.episodes[0].segments[0]).offset, 0));
t('cameraOffset 侧面 = 90 偏移', () => assert.equal(cameraOffset(board.episodes[0].segments[1]).offset, 90));
t('cameraOffset 35mm 视锥 56', () => assert.equal(cameraOffset(board.episodes[0].segments[0]).fov, 56));
t('deriveSceneView 无 staging -> fallback', () => assert.equal(deriveSceneView(null, board, board.episodes[0].segments[0]).fallback, true));
t('deriveSceneView E01-01 有人有器物', () => {
  const v = deriveSceneView(staging, board, board.episodes[0].segments[0]);
  assert.equal(v.fallback, false); assert.equal(v.people.length, 1); assert.equal(v.people[0].name, '沈砚');
  assert.equal(v.items.length, 2); assert.equal(v.locationName, '渡口栈桥');
  assert.equal(v.people[0].facing, 90); assert.equal(v.camera.offsetDeg, 0);
});
t('deriveSceneView E01-02 缺第二场 -> fallback 明示', () => assert.equal(deriveSceneView(staging, board, board.episodes[0].segments[1]).fallback, true));
t('sceneList 按场次列', () => { const l = sceneList(board, staging); assert.equal(l.length, 2); assert.equal(l[0].hasBase, true); assert.equal(l[1].hasBase, false); });
t('segmentsForScene 对齐 sceneIndex', () => assert.equal(segmentsForScene(board, 1, 1).length, 1));
t('缺器物坐标的人不画，不编造', () => {
  const bad = { source: '', locations: [{ sceneId: 'S01', name: 'x', items: [] }], scenes: [{ ep: 1, scene: 1, sceneId: 'S01', places: [{ name: '沈砚', present: true, item: '不存在的东西' }] }] };
  const v = deriveSceneView(bad, board, board.episodes[0].segments[0]);
  assert.equal(v.people.length, 0);
});
console.log(`\n${pass} checks passed`);
