// main.js —— 把 canvas-core 接到 DOM（浏览器版入口）
// 数据源：画布服务 /api/runs 的真实 run；服务不可用时（file:// 直开）回退 sample-data.js
import { CanvasApp, buildGraphFromStoryboard } from './canvas-core.js';
import { CAST, STORYBOARD } from './sample-data.js';

const canvas = document.getElementById('board');
const app = new CanvasApp(canvas, { onSelect: showInspector });
const inspector = document.getElementById('inspector');
const castList = document.getElementById('cast-list');
const sceneList = document.getElementById('scene-list');
const runSelect = document.getElementById('run-select');
const sourceLabel = document.getElementById('source-label');

let current = null;   // { key, source, board }
let runs = [];

const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) =>
  ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

// localStorage 按 run 隔离：切 run 不会把上一个 run 的卡片位置灌进来
function storageKey() { return 'shuohao-canvas:' + (current ? current.key : 'sample'); }
function saveView() {
  try { localStorage.setItem(storageKey(), JSON.stringify(app.toJSON())); } catch {}
}
function restoreView() {
  try {
    const s = localStorage.getItem(storageKey());
    if (s) app.loadJSON(JSON.parse(s));
  } catch {}
}

function focusNode(n) {
  app.cam.zoom = 1.2;
  app.cam.offsetX = 200 - n.x * app.cam.zoom;
  app.cam.offsetY = 200 - n.y * app.cam.zoom;
  app.selected = n.id; app.draw();
}

function showInspector(n) {
  if (!n) { inspector.innerHTML = '<span class="muted">选中一个节点看详情</span>'; return; }
  let html = `<b>${esc(n.title)}</b><br><span class="muted">${esc(n.sub || '')}</span>`;
  if (n.chars?.length) html += `<br>角色：${n.chars.map(esc).join('、')}`;
  if (n.ep) html += `<br>集数：${esc(n.ep)}`;
  if (n.frame) html += `<br><a href="${esc(n.frame)}" target="_blank" rel="noreferrer">打开关键帧 ↗</a>`;
  inspector.innerHTML = html;
}

function renderSidebar(castNames, board) {
  castList.innerHTML = '';
  for (const name of castNames) {
    const li = document.createElement('li');
    li.textContent = name;
    li.onclick = () => { const n = app.nodes.find((x) => x.id === `cast:${name}`); if (n) focusNode(n); };
    castList.appendChild(li);
  }
  sceneList.innerHTML = '';
  for (const ep of board.episodes || []) {
    for (const s of ep.segments || []) {
      const li = document.createElement('li');
      li.textContent = `${s.id} · ${s.sceneName || (s.sceneIndex != null ? `S${String(s.sceneIndex).padStart(2, '0')}` : '')}`;
      li.onclick = () => { const n = app.nodes.find((x) => x.id === s.id); if (n) focusNode(n); };
      sceneList.appendChild(li);
    }
  }
}

function applyRun(data) {
  const people = (data.cast && data.cast.characters) || [];
  const castMap = {};
  for (const c of people) if (c && c.id) castMap[c.id] = c.name || c.id;
  const castNames = people.map((c) => (c && (c.name || c.id)) || '').filter(Boolean);
  const graph = buildGraphFromStoryboard(data.board || {}, castNames, {
    castMap, frames: data.frames || [],
  });
  current = { key: data.runId, source: data.source || data.runId, board: data.board || {} };
  app.setGraph(graph);
  renderSidebar(castNames, data.board || {});
  const segN = graph.nodes.filter((n) => n.type === 'segment').length;
  sourceLabel.textContent = `${current.source} · ${segN} 段 · ${(data.frames || []).length} 帧`;
  restoreView();
}

function applySample() {
  current = { key: 'sample', source: STORYBOARD.source || '演示数据', board: STORYBOARD };
  app.setGraph(buildGraphFromStoryboard(STORYBOARD, CAST));
  renderSidebar(CAST, STORYBOARD);
  sourceLabel.textContent = '演示数据 · sample-data.js（未连上画布服务）';
  restoreView();
}

async function boot() {
  let ok = false;
  try {
    const res = await fetch('/api/runs', { cache: 'no-store' });
    if (!res.ok) throw new Error('HTTP ' + res.status);
    runs = await res.json();
    ok = Array.isArray(runs) && runs.length > 0;
  } catch (e) {
    // file:// 直开 或 普通静态服务器（python -m http.server）没有 API → 演示数据
  }
  if (!ok) {
    runSelect.style.display = 'none';
    applySample();
    return;
  }
  runSelect.innerHTML = '';
  for (const r of runs) {
    const o = document.createElement('option');
    o.value = r.id;
    const d = r.mtime ? new Date(r.mtime * 1000).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' }) : '';
    o.textContent = `${r.label} · ${r.segments}段/${r.frames}帧 · ${d}`;
    runSelect.appendChild(o);
  }
  runSelect.style.display = '';
  runSelect.onchange = async () => {
    try {
      const res = await fetch('/api/runs/' + encodeURIComponent(runSelect.value), { cache: 'no-store' });
      if (!res.ok) throw new Error('HTTP ' + res.status);
      applyRun(await res.json());
    } catch (e) {
      sourceLabel.textContent = '加载失败：' + e.message;
    }
  };
  await runSelect.onchange();
}

// 工具栏（与数据源无关）
document.getElementById('zoom-in').onclick = () => { app.cam.zoom = Math.min(4, app.cam.zoom * 1.2); app.draw(); };
document.getElementById('zoom-out').onclick = () => { app.cam.zoom = Math.max(0.2, app.cam.zoom / 1.2); app.draw(); };
document.getElementById('reset').onclick = () => { app.cam = { zoom: 1, offsetX: 60, offsetY: 60 }; app.draw(); };
document.getElementById('export').onclick = () => {
  const blob = new Blob([JSON.stringify(app.toJSON(), null, 2)], { type: 'application/json' });
  const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = 'canvas.json'; a.click();
};
document.getElementById('import').onclick = () => {
  const inp = document.createElement('input'); inp.type = 'file';
  inp.onchange = async () => { const t = await inp.files[0].text(); app.loadJSON(JSON.parse(t)); };
  inp.click();
};

function fit() { app.resize(); }
window.addEventListener('resize', fit);
fit();
setInterval(saveView, 3000);
boot();
