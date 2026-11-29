// staging-overlay.js —— 在现有画布上叠一层方位罗盘 + 小地图（不修改任何原文件）
//
// 接法：index-staging.html 里本脚本先于 main.js 加载。本模块 patch CanvasApp 原型，
// main.js 里 new CanvasApp 后第一次 draw/setGraph 即被接管；app 实例在 patch 中捕获，
// 不需要 main.js 暴露任何变量。给原 index.html 加载本脚本也不会破坏原功能（找不到
// #staging-overlay 时静默跳过）。

import { CanvasApp, worldToScreen } from './canvas-core.js';
import { buildStagingMap, drawCompass, drawMinimap, fitAll } from './staging-core.js';
import { STORYBOARD, CAST } from './sample-data.js';

const Ctor = CanvasApp;

if (!Ctor.__stagingPatched) {
  Ctor.__stagingPatched = true;
  Ctor.__stagingEnabled = true;
  Ctor.__stagingApp = null;

  const origSetGraph = Ctor.prototype.setGraph;
  Ctor.prototype.setGraph = function (graph) {
    Ctor.__stagingApp = this;
    const r = origSetGraph.call(this, graph);
    _loadStaging(this);
    return r;
  };

  const origDraw = Ctor.prototype.draw;
  Ctor.prototype.draw = function () {
    const r = origDraw.call(this);
    Ctor.__stagingApp = this;
    _paintOverlay(this);
    return r;
  };
}

async function _loadStaging(app) {
  app.__stagingMap = new Map();
  try {
    const sel = document.getElementById('run-select');
    const id = sel && sel.value;
    let data = null;
    if (id) {
      const res = await fetch('/api/runs/' + encodeURIComponent(id), { cache: 'no-store' });
      if (res.ok) data = await res.json();
    }
    if (!data) data = { board: STORYBOARD, cast: { characters: CAST.map((n) => ({ id: n, name: n })) } };
    const people = (data.cast && data.cast.characters) || [];
    const castMap = {};
    for (const c of people) if (c && c.id) castMap[c.id] = c.name || c.id;
    app.__stagingMap = buildStagingMap(data.board || {}, castMap);
  } catch (_) {
    app.__stagingMap = new Map();
  }
  try { app.draw(); } catch (_) {}
}

function _paintOverlay(app) {
  if (!Ctor.__stagingEnabled) {
    const c0 = document.getElementById('staging-overlay');
    if (c0) c0.getContext('2d').clearRect(0, 0, c0.width, c0.height);
    return;
  }
  const stage = document.getElementById('stage');
  const cv = document.getElementById('staging-overlay');
  if (!stage || !cv) return;
  const base = document.getElementById('board');
  if (!base) return;

  const dpr = window.devicePixelRatio || 1;
  const W = base.clientWidth, H = base.clientHeight;
  if (cv.width !== Math.round(W * dpr) || cv.height !== Math.round(H * dpr)) {
    cv.width = Math.round(W * dpr);
    cv.height = Math.round(H * dpr);
    cv.style.width = W + 'px';
    cv.style.height = H + 'px';
  }
  const ctx = cv.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, W, H);

  const map = app.__stagingMap || new Map();
  for (const n of app.nodes || []) {
    if (n.type !== 'segment') continue;
    const st = map.get(n.id);
    if (!st) continue;
    const p = worldToScreen({ x: n.x, y: n.y }, app.cam);
    const w = n.w * app.cam.zoom, h = n.h * app.cam.zoom;
    const r = Math.max(13, Math.min(30, 30 * app.cam.zoom));
    const cx = p.x + w - r - 8, cy = p.y + h - r - 8;
    if (cx < 0 || cy < 0 || cx > W || cy > H) continue;
    drawCompass(ctx, cx, cy, r, st);
  }

  drawMinimap(ctx, app.nodes || [], app.cam, { w: W, h: H },
    { x: Math.max(8, W - 178), y: Math.max(8, H - 114), w: 170, h: 106 });
}

window.__stagingFitAll = function () {
  const app = Ctor.__stagingApp;
  if (!app) return;
  const base = document.getElementById('board');
  fitAll(app.nodes || [], app.cam, base.clientWidth, base.clientHeight);
  app.draw();
};

window.__stagingToggle = function (btn) {
  Ctor.__stagingEnabled = !Ctor.__stagingEnabled;
  if (btn) btn.textContent = '罗盘：' + (Ctor.__stagingEnabled ? '开' : '关');
  const app = Ctor.__stagingApp;
  if (app) app.draw();
};
