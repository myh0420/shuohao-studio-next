// main.js —— 把 canvas-core 接到 DOM（独立浏览器版入口）
import { CanvasApp, buildGraphFromStoryboard } from './canvas-core.js';
import { CAST, STORYBOARD } from './sample-data.js';

const canvas = document.getElementById('board');
const app = new CanvasApp(canvas, { onSelect: showInspector });
const inspector = document.getElementById('inspector');
const castList = document.getElementById('cast-list');
const sceneList = document.getElementById('scene-list');

// 左侧角色栏
for (const name of CAST) {
  const li = document.createElement('li');
  li.textContent = name;
  li.onclick = () => { const n = app.nodes.find((x) => x.id === `cast:${name}`); if (n) focusNode(n); };
  castList.appendChild(li);
}
// 左侧场景栏
for (const ep of STORYBOARD.episodes) for (const s of ep.segments) {
  const li = document.createElement('li');
  li.textContent = `${s.id} · ${s.sceneName}`;
  li.onclick = () => { const n = app.nodes.find((x) => x.id === s.id); if (n) focusNode(n); };
  sceneList.appendChild(li);
}

function focusNode(n) {
  app.cam.zoom = 1.2;
  app.cam.offsetX = 200 - n.x * app.cam.zoom;
  app.cam.offsetY = 200 - n.y * app.cam.zoom;
  app.selected = n.id; app.draw();
}

function showInspector(n) {
  if (!n) { inspector.innerHTML = '<span class="muted">选中一个节点看详情</span>'; return; }
  inspector.innerHTML = `<b>${n.title}</b><br><span class="muted">${n.sub || ''}</span>` +
    (n.chars ? `<br>角色：${n.chars.join('、')}` : '');
}

// 工具栏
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

// 载入图
const { nodes, edges } = buildGraphFromStoryboard(STORYBOARD, CAST);
app.setGraph({ nodes, edges });

// 自适应尺寸 + 自动保存
function fit() { app.resize(); }
window.addEventListener('resize', fit);
fit();
setInterval(() => { try { localStorage.setItem('shuohao-canvas', JSON.stringify(app.toJSON())); } catch {} }, 3000);
try { const saved = localStorage.getItem('shuohao-canvas'); if (saved) app.loadJSON(JSON.parse(saved)); } catch {}
