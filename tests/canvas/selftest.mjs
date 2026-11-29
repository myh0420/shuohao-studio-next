// canvas-core 单测：纯逻辑（坐标变换 / 命中测试 / 图构建）
// 被侧模块仍在 apps/canvas/src/，故用相对路径回指（测试已集中到 tests/）。
import assert from 'node:assert';
import { worldToScreen, screenToWorld, hitTestNode, buildGraphFromStoryboard, relinkEdges, orderFromEdges, applyOrderToBoard } from '../../apps/canvas/src/canvas-core.js';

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

// 真实 board.json 适配：无 sceneName / seconds，角色是 C04 ID，帧在 server 侧单独给
const realBoard = {
  source: '平安如意渡仙途',
  episodes: [{
    ep: 'E01',
    segments: [
      { id: 'E01-01', sceneIndex: 1, cuts: [
        { seconds: 5, characters: ['C04', 'C07'] },
        { seconds: 5, characters: ['C04'] },
      ] },
      { id: 'E01-02', sceneIndex: 2, cuts: [{ seconds: 10, characters: ['C01'] }] },
    ],
  }],
};
const castMap = { C01: '平安', C04: '执法长老', C07: '如意' };
const frames = [
  { segment: 'E01-01', cut: 2, url: '/output/run-x/E01-01-c2_thumb.webp', thumb: true },
  { segment: 'E01-01', cut: 1, url: '/output/run-x/E01-01-c1_thumb.webp', thumb: true },
  { segment: 'E01-02', cut: 1, url: '/output/run-x/E01-02-c1_thumb.webp', thumb: true },
];
const rg = buildGraphFromStoryboard(realBoard, ['平安', '执法长老', '如意'], { castMap, frames });
const realSegs = rg.nodes.filter((n) => n.type === 'segment');
eq(realSegs.length, 2, '真实 board 出 2 个 segment 节点');
eq(realSegs[0].sub, '2 镜 · 10s', '真实数据时长从 cuts 求和');
ok(realSegs[0].title.includes('S01'), '真实数据按 sceneIndex 推场景名');
eq(realSegs[0].chars.join('、'), '执法长老、如意', 'C-ID 映射为角色名且跨镜去重');
eq(realSegs[0].frame, '/output/run-x/E01-01-c1_thumb.webp', '每 segment 优先 cut=1 代表帧');
eq(realSegs[1].ep, 'E01', '节点继承集数 ep');
eq(rg.nodes.filter((n) => n.type === 'cast').length, 3, '真实 cast 铺 3 个贴纸节点');
eq(rg.edges.length, 1, '真实数据按镜头顺序连边');

// 老 sample-data 格式不能被新适配破坏
const sampleG = buildGraphFromStoryboard(
  { episodes: [{ segments: [{ id: 'X', sceneName: '渡口', seconds: 8, characters: ['沈砚'], cuts: [{}, {}] }] }] }, ['沈砚']);
eq(sampleG.nodes[0].sub, '2 镜 · 8s', 'sample 自带 seconds 优先，不被 cuts 覆盖');
eq(sampleG.nodes[0].title, 'X · 渡口', 'sample 自带 sceneName 优先');
eq(sampleG.nodes[0].chars.join('、'), '沈砚', 'sample 角色名不经过 castMap 也原样保留');
ok(!sampleG.nodes[0].frame, '无帧数据时节点 frame 为空（不渲染缩略图）');

// ── 连边改镜头顺序（写回 storyboard 的纯逻辑）─────────────────────
const chainBoard = { episodes: [{ ep: 1, segments: [
  { id: 'E01-01', cuts: [{ seconds: 5, cameraPosition: '正面平视' }] },
  { id: 'E01-02', cuts: [{ seconds: 6, cameraPosition: '侧面' }] },
  { id: 'E01-03', cuts: [{ seconds: 7, cameraPosition: '背面' }] },
] }] };
const chainG = buildGraphFromStoryboard(chainBoard, []);
const ids3 = ['E01-01', 'E01-02', 'E01-03'];
eq(orderFromEdges(chainG.nodes, chainG.edges).join(','), 'E01-01,E01-02,E01-03', '原链顺序');

// 把第 3 镜接到第 1 镜之后 → 01,03,02
const e2 = relinkEdges(chainG.edges, 'E01-01', 'E01-03', ids3);
eq(orderFromEdges(chainG.nodes, e2).join(','), 'E01-01,E01-03,E01-02', '连边改序：01→03');
eq(e2.length, 2, '改序后仍是 n-1 条边（单链）');

// 把首镜接到末镜之后 → 02,03,01
const e3 = relinkEdges(chainG.edges, 'E01-03', 'E01-01', ids3);
eq(orderFromEdges(chainG.nodes, e3).join(','), 'E01-02,E01-03,E01-01', '连边改序：03→01');

// 自连、非法 id 不改边
eq(JSON.stringify(relinkEdges(chainG.edges, 'E01-01', 'E01-01', ids3)), JSON.stringify(chainG.edges), '自连被忽略');
eq(JSON.stringify(relinkEdges(chainG.edges, 'E01-01', 'BOGUS', ids3)), JSON.stringify(chainG.edges), '非法 id 被忽略');

// 分叉 / 断链 / 多起点 → 拒绝（返回 null，写回端据此不落盘）
eq(orderFromEdges(chainG.nodes, [{ from: 'E01-01', to: 'E01-02' }, { from: 'E01-01', to: 'E01-03' }]), null, '出边分叉拒绝');
eq(orderFromEdges(chainG.nodes, [{ from: 'E01-01', to: 'E01-02' }]), null, '断链拒绝');
eq(orderFromEdges(chainG.nodes, []), null, '无边拒绝');

// 重排保留完整镜头内容（cuts / cameraPosition 不丢），且不改入参
const order2 = orderFromEdges(chainG.nodes, e2);
const applied = applyOrderToBoard(chainBoard, order2);
ok(applied && applied.moved > 0, 'applyOrderToBoard 返回有改动');
eq(applied.board.episodes[0].segments.map((s) => s.id).join(','), 'E01-01,E01-03,E01-02', '重排后段序正确');
eq(applied.board.episodes[0].segments.find((s) => s.id === 'E01-03').cuts[0].cameraPosition, '背面', 'segment 的 cuts 内容原样保留');
eq(chainBoard.episodes[0].segments[0].id, 'E01-01', '入参 board 未被修改（深拷贝）');
eq(applyOrderToBoard(chainBoard, null), null, 'order 为空拒绝');

// 跨集不换位：连边顺序含两集 id 时，只在各自集内重排，不破坏 ep 归属
const twoEp = { episodes: [
  { ep: 1, segments: [{ id: 'E01-01', cuts: [] }, { id: 'E01-02', cuts: [] }] },
  { ep: 2, segments: [{ id: 'E02-01', cuts: [] }] },
] };
const cross = applyOrderToBoard(twoEp, ['E02-01', 'E01-02', 'E01-01']);
eq(cross.board.episodes[0].segments.map((s) => s.id).join(','), 'E01-02,E01-01', '跨集顺序只在集内生效（集1）');
eq(cross.board.episodes[1].segments[0].id, 'E02-01', '集归属不被打乱（集2）');

console.log(`\n✓ ${passed} 项 canvas-core 单测全部通过`);
