// main.js —— 把 canvas-core 接到 DOM（浏览器版入口）
// 数据源：画布服务 /api/runs 的真实 run；服务不可用时（file:// 直开）回退 sample-data.js
import { CanvasApp, buildGraphFromStoryboard, applyOrderToBoard } from './canvas-core.js';
import { CAST, STORYBOARD } from './sample-data.js';

// 写回走主链路 8765（画布服务自身只读，不给它开写端点）
const MAIN_API = 'http://127.0.0.1:8765';

const canvas = document.getElementById('board');
let pendingOrder = null; // 连边改动后待写回的 segment 顺序
const app = new CanvasApp(canvas, { onSelect: showInspector, onRelink: onGraphRelink });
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

function saveStatus(text, kind) {
  const el = document.getElementById('save-status');
  el.textContent = text || '';
  el.style.color = kind === 'err' ? '#c0392b' : kind === 'ok' ? '#237a3c' : '';
}

// 写回响应带回的「需重拼集号」；重拼按钮据此点亮，处理后清空。
let pendingReconcatEps = [];
function updateReconcatUI() {
  const btn = document.getElementById('reconcat');
  if (!btn) return;
  btn.disabled = !pendingReconcatEps.length || !current || !current.runId || current.runId === 'sample';
  btn.textContent = pendingReconcatEps.length
    ? `重拼受影响集（${pendingReconcatEps.length}）` : '重拼受影响集';
}

// 从写回响应里读出影响摘要：只换序 → 需重拼；改了内容 → 另提示重出。
function applyImpactSummary(impact) {
  pendingReconcatEps = [];
  if (!impact || !impact.summary) { updateReconcatUI(); return null; }
  const s = impact.summary;
  pendingReconcatEps = (s.reconcat_eps || []).slice();
  updateReconcatUI();
  const parts = [];
  if (pendingReconcatEps.length) parts.push(`${pendingReconcatEps.length} 集需重拼`);
  if ((s.regen_segments || []).length) parts.push(`${s.regen_segments.length} 段需重出关键帧/视频`);
  return s.unchanged ? '无资产受影响' : parts.join('，');
}

// 连边变化回调：order=null 表示图已不是单链（分叉/断链），拒绝写回并提示。
function onGraphRelink({ order }) {
  const btn = document.getElementById('save-board');
  if (!order) {
    pendingOrder = null;
    btn.disabled = true;
    saveStatus('⚠ 连边后不是单一镜头链，未记录改动', 'err');
    return;
  }
  if (!current || !current.runId || current.runId === 'sample') {
    saveStatus('演示数据不写回', '');
    return;
  }
  pendingOrder = order;
  btn.disabled = false;
  saveStatus(`● 待写回（${order.length} 镜）`, '');
}

async function saveBoard() {
  const btn = document.getElementById('save-board');
  if (!pendingOrder || !current || !current.runId || current.runId === 'sample') return;
  // 用新顺序重排完整 board（segment 对象含 cuts 等镜头内容原样搬运，不丢镜头）
  const result = applyOrderToBoard(current.board, pendingOrder);
  if (!result) {
    saveStatus('写回失败：镜头完整性校验未通过', 'err');
    return;
  }
  btn.disabled = true;
  saveStatus('写回中…', '');
  try {
    const res = await fetch(MAIN_API + '/api/storyboard/save', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        output_rel: 'output/' + current.runId,
        board: result.board,
        order: pendingOrder,
      }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.ok) throw new Error(data.error || ('HTTP ' + res.status));
    current.board = result.board; // 成功后更新内存基准，避免重复写回旧序
    const impactText = applyImpactSummary(data.impact); // 点亮「重拼受影响集」
    saveStatus('✓ ' + (data.msg || '已写回') + (impactText ? ' · ' + impactText : ''), 'ok');
    pendingOrder = null;
  } catch (e) {
    saveStatus('写回失败：' + e.message + '（需先启动 8765 主链路）', 'err');
    btn.disabled = false;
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
  current = { key: data.runId, runId: data.runId, source: data.source || data.runId, board: data.board || {} };
  pendingOrder = null;
  pendingReconcatEps = [];
  document.getElementById('save-board').disabled = true;
  updateReconcatUI();
  saveStatus('', '');
  app.setGraph(graph);
  renderSidebar(castNames, data.board || {});
  const segN = graph.nodes.filter((n) => n.type === 'segment').length;
  sourceLabel.textContent = `${current.source} · ${segN} 段 · ${(data.frames || []).length} 帧`;
  restoreView();
}

function applySample() {
  current = { key: 'sample', runId: '', source: STORYBOARD.source || '演示数据', board: STORYBOARD };
  pendingOrder = null;
  pendingReconcatEps = [];
  document.getElementById('save-board').disabled = true;
  updateReconcatUI();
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
document.getElementById('save-board').onclick = saveBoard;

// 只重拼受影响的集（⑪合集视频）；单段 mp4/png 按 seg id 命名，不受换序影响。
async function reconcatAffected() {
  const btn = document.getElementById('reconcat');
  if (!pendingReconcatEps.length || !current || !current.runId) return;
  const eps = pendingReconcatEps.slice();
  btn.disabled = true;
  saveStatus('重拼中…（' + eps.length + ' 集，ffmpeg 编码中）', '');
  try {
    const res = await fetch(MAIN_API + '/api/reconcat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ output_rel: 'output/' + current.runId, episodes: eps }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.ok) throw new Error(data.error || ('HTTP ' + res.status));
    const fail = (data.steps || []).filter((s) => s.status === 'error');
    applyImpactSummary(data.impact); // 后端已清掉 reconcat action，按钮自动熄灭
    saveStatus(fail.length ? '⚠ 重拼部分失败：' + fail.map((s) => s.name).join('、')
      : '✓ 已重拼 ' + eps.length + ' 集合集', fail.length ? 'err' : 'ok');
  } catch (e) {
    saveStatus('重拼失败：' + e.message, 'err');
    btn.disabled = false;
  }
}
document.getElementById('reconcat').onclick = reconcatAffected;
updateReconcatUI(); // 初始态：无清单 → 禁用

function fit() { app.resize(); }
window.addEventListener('resize', fit);
fit();
setInterval(saveView, 3000);
boot();
