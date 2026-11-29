// staging-selftest.mjs —— A 档方位解析的纯逻辑自检（node staging-selftest.mjs）
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { parseCameraAngle, parseFov, parseStaging, buildStagingMap, minimapTransform, fitAll } from './src/staging-core.js';

let pass = 0;
const t = (name, fn) => { try { fn(); pass++; console.log('ok  ' + name); } catch (e) { console.error('FAIL ' + name + ' :: ' + e.message); process.exitCode = 1; } };

t('正面平视 -> 90', () => assert.equal(parseCameraAngle('正面平视', '正面中景定格'), 90));
t('侧面跟随 -> 0', () => assert.equal(parseCameraAngle('侧面跟随', '侧跟中景'), 0));
t('左侧跟 -> 180', () => assert.equal(parseCameraAngle('左侧跟', ''), 180));
t('背面 -> 270', () => assert.equal(parseCameraAngle('背面', '反打'), 270));
t('俯拍 -> null', () => assert.equal(parseCameraAngle('俯拍', '鸟瞰'), null));
t('空串 -> null', () => assert.equal(parseCameraAngle('', ''), null));

t('35mm -> 56', () => assert.equal(parseFov('35mm', 'medium'), 56));
t('50mm close -> 34', () => assert.equal(parseFov('50mm', 'close'), 34));
t('24mm wide -> 74', () => assert.equal(parseFov('24mm', 'wide'), 74));

const board = JSON.parse(readFileSync(new URL('../../examples/尘镜归墟/integ/board.json', import.meta.url), 'utf8'));
t('真实样板 E01-01 解析出机位 90', () => {
  const st = parseStaging(board.episodes[0].segments[0]);
  assert.ok(st); assert.equal(st.angle, 90); assert.deepEqual(st.actors.map((a) => a.name), ['沈砚']);
});
t('真实样板 E01-02 解析出侧面机位 0', () => {
  const st = parseStaging(board.episodes[0].segments[1]);
  assert.ok(st); assert.equal(st.angle, 0);
  assert.equal(st.actors.length, 2);
  assert.equal(st.actors[0].to.type, 'actor');
});
t('buildStagingMap 覆盖两段', () => assert.equal(buildStagingMap(board).size, 2));
t('空 segment -> null', () => assert.equal(parseStaging({}), null));
t('纯秒数无方位 -> null', () => assert.equal(parseStaging({ cuts: [{ seconds: 5 }] }), null));

const nodes = [{ x: 0, y: 0, w: 280, h: 180 }, { x: 320, y: 0, w: 280, h: 180 }, { x: -320, y: 220, w: 200, h: 90 }];
t('minimapTransform 有包围盒', () => {
  const m = minimapTransform(nodes, { x: 0, y: 0, w: 170, h: 106 });
  assert.ok(m); assert.equal(m.minX, -320); assert.equal(m.maxX, 600); assert.ok(m.scale > 0);
});
t('minimapTransform 空节点 -> null', () => assert.equal(minimapTransform([], { x: 0, y: 0, w: 170, h: 106 }), null));
t('fitAll 出合法 zoom/offset', () => {
  const cam = fitAll(nodes, { zoom: 1, offsetX: 0, offsetY: 0 }, 900, 600);
  assert.ok(cam.zoom >= 0.2 && cam.zoom <= 4); assert.ok(Number.isFinite(cam.offsetX) && Number.isFinite(cam.offsetY));
});

console.log(`\n${pass} checks passed`);
