// canvas-core 单测：纯逻辑（坐标变换 / 命中测试 / 图构建）
import assert from 'node:assert';
import { worldToScreen, screenToWorld, hitTestNode, buildGraphFromStoryboard } from './src/canvas-core.js';

let passed = 0;
const ok = (c, m) => { assert.ok(c, m); passed++; };
const eq = (a, b, m) => { assert.equal(a, b, `${m} — 期望 ${b}，实际 ${a}`); passed++; };

const cam = { zoom: 2, offsetX: 10, offsetY: 20 };

// 坐标变换往返
const w = { x: 100, y: -50 };
const s = worldToScreen(w, cam);
const back = screenToWorld(s, cam);
eq(Math.round(back.x), 100, 'world→screen→world x 往返');
eq(Math.round(back.y), -50, 'world→screen→world y 往返');

// 命中测试
const node = { x: 0, y: 0, w: 100, h: 50 };
ok(hitTestNode({ x: 50, y: 25 }, node), '点在节点内');
ok(!hitTestNode({ x: 150, y: 25 }, node), '点在节点外');

// 图构建：segment 节点数 + 连边数 + cast 贴纸
const board = {
  episodes: [
    { segments: [{ id: 'E01-01', characters: ['沈砚'], cuts: [{}, {}] }, { id: 'E01-02', characters: ['沈砚', '苏泠'], cuts: [{}] }] },
    { segments: [{ id: 'E02-01', characters: ['苏泠'], cuts: [{}] }] },
  ],
};
const g = buildGraphFromStoryboard(board, ['沈砚', '苏泠']);
eq(g.nodes.filter((n) => n.type === 'segment').length, 3, '3 个 segment 节点');
eq(g.nodes.filter((n) => n.type === 'cast').length, 2, '2 个 cast 贴纸');
eq(g.edges.length, 2, 'segment 之间连 2 条边');
ok(g.edges.every((e) => e.from && e.to), '边有 from/to');
// 连边顺序：E01-01→E01-02，E01-02→E02-01（按展开顺序）
eq(g.edges[0].from, 'E01-01', '首条边起点');
eq(g.edges[1].to, 'E02-01', '末条边终点');

console.log(`\n✓ ${passed} 项 canvas-core 单测全部通过`);
