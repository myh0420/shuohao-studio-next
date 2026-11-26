// canvas-core.js —— Toonflow 式无限画布引擎（框架无关）
//
// 设计：纯逻辑（坐标变换 / 命中测试 / 图构建）与渲染分离，整模块零依赖、可在浏览器与
// Electrobun(React) 里复用同一份。DOM/Canvas 只出现在 CanvasApp 类里；下面的纯函数可在 node 单测。
//
// 坐标：world（画布逻辑坐标）<-> screen（像素）。camera = { x, y, zoom }。
//   screen = (world - camera.xy) * zoom + viewportCenter 的简化版：
//   这里采用 screen = world * zoom + offset，offset 包含平移；逆向 world = (screen - offset) / zoom。

/* ---------------- 纯函数（可单测） ---------------- */

export function worldToScreen(p, cam) {
  return { x: p.x * cam.zoom + cam.offsetX, y: p.y * cam.zoom + cam.offsetY };
}
export function screenToWorld(p, cam) {
  return { x: (p.x - cam.offsetX) / cam.zoom, y: (p.y - cam.offsetY) / cam.zoom };
}

// 点在节点内（world 坐标）
export function hitTestNode(pt, node) {
  return pt.x >= node.x && pt.x <= node.x + node.w &&
         pt.y >= node.y && pt.y <= node.y + node.h;
}

// 把 storyboard JSON 转成画布图：每个 segment 一个节点，segment 之间按镜头顺序连边，
// 角色作为贴纸节点铺在左侧。返回 { nodes, edges }。
//
// 同时兼容两种数据源：
//   ① sample-data.js 演示格式：segment 自带 sceneName / seconds / characters（名字）
//   ② 真实 board.json（novel-storyboard 产出）：segment 只有 id / sceneIndex / cuts，
//      时长藏在 cuts[].seconds，角色是 C04 这类 ID，场景名要按 sceneIndex 推。
// opts: { castMap: {C04:'执法长老'}, frames: [{segment,cut,url,thumb}] }
const SEG_PALETTE = ['#3a6ea5', '#a5527a', '#2e9e4f', '#8a6d3b', '#6f42c1', '#c05a3a'];

function _normChars(seg, castMap) {
  let chars = Array.isArray(seg.characters) ? seg.characters.slice() : [];
  if (!chars.length) {
    const seen = new Set();
    for (const c of seg.cuts || []) {
      for (const x of (c && c.characters) || []) seen.add(x);
    }
    chars = Array.from(seen);
  }
  return castMap ? chars.map((x) => castMap[x] || x) : chars;
}

export function buildGraphFromStoryboard(board, castNames = [], opts = {}) {
  const castMap = opts.castMap || null;
  const frames = opts.frames || [];
  // 每个 segment 挑一张代表帧：优先 cut=1，其次第一张（thumb 已在服务端优先）
  const frameBySeg = {};
  for (const f of frames) {
    if (!f || !f.segment || !f.url) continue;
    const cur = frameBySeg[f.segment];
    if (!cur || (f.cut === 1 && cur.cut !== 1)) frameBySeg[f.segment] = f;
  }

  const nodes = [];
  const edges = [];
  let prev = null;
  let col = 0;
  let row = 0;
  const COL_W = 320, ROW_H = 220;
  for (const ep of board.episodes || []) {
    for (const seg of ep.segments || []) {
      const id = seg.id;
      const cuts = seg.cuts || [];
      const secs = Number(seg.seconds) || cuts.reduce((s, c) => s + (Number(c && c.seconds) || 0), 0);
      const sceneName = seg.sceneName ||
        (seg.sceneIndex != null ? `场景 S${String(seg.sceneIndex).padStart(2, '0')}` : '');
      const chars = _normChars(seg, castMap);
      const frame = frameBySeg[id] ? frameBySeg[id].url : '';
      nodes.push({
        id, type: 'segment', x: col * COL_W, y: row * ROW_H,
        w: 280, h: 180,
        title: `${id} · ${sceneName}`,
        sub: `${cuts.length} 镜 · ${secs || '?'}s`,
        chars,
        frame,
        color: SEG_PALETTE[(Number(seg.sceneIndex) || (col + row + 1)) % SEG_PALETTE.length],
        sceneIndex: seg.sceneIndex != null ? Number(seg.sceneIndex) : null,
        ep: ep.ep || '',
      });
      if (prev) edges.push({ from: prev, to: id });
      prev = id;
      row++;
      if (row > 3) { row = 0; col++; }
    }
  }
  // 角色贴纸节点（不连边，单独一列）
  castNames.forEach((name, i) => {
    nodes.push({ id: `cast:${name}`, type: 'cast', x: -COL_W, y: i * 120, w: 200, h: 90, title: name, sub: '角色圣经卡', color: '#2e9e4f' });
  });
  return { nodes, edges };
}

/* ---------------- CanvasApp：渲染 + 交互 ---------------- */

export class CanvasApp {
  constructor(canvas, { onSelect } = {}) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d');
    this.cam = { zoom: 1, offsetX: 60, offsetY: 60 };
    this.nodes = [];
    this.edges = [];
    this.selected = null;
    this.drag = null; // { mode:'pan'|'node', ... }
    this.onSelect = onSelect || (() => {});
    this._imgs = new Map(); // 关键帧缩略图缓存（同源 /output/... URL）
    this._bind();
  }

  setGraph({ nodes, edges }) { this.nodes = nodes; this.edges = edges; this.draw(); }

  // 图片异步加载：加载完重绘一次即可；失败静默留空（不阻塞画布）
  _img(url) {
    if (!url) return null;
    let im = this._imgs.get(url);
    if (!im) {
      im = new Image();
      im.onload = () => this.draw();
      im.onerror = () => {};
      im.src = url;
      this._imgs.set(url, im);
    }
    return im.complete && im.naturalWidth > 0 ? im : null;
  }

  _bind() {
    const c = this.canvas;
    c.addEventListener('wheel', (e) => {
      e.preventDefault();
      const before = screenToWorld({ x: e.offsetX, y: e.offsetY }, this.cam);
      const factor = e.deltaY < 0 ? 1.1 : 1 / 1.1;
      this.cam.zoom = Math.max(0.2, Math.min(4, this.cam.zoom * factor));
      const after = screenToWorld({ x: e.offsetX, y: e.offsetY }, this.cam);
      this.cam.offsetX += (after.x - before.x) * this.cam.zoom;
      this.cam.offsetY += (after.y - before.y) * this.cam.zoom;
      this.draw();
    }, { passive: false });
    c.addEventListener('mousedown', (e) => this._down(e));
    c.addEventListener('mousemove', (e) => this._move(e));
    window.addEventListener('mouseup', () => { this.drag = null; });
    c.addEventListener('dblclick', (e) => this._addNode(e));
  }

  _nodeAt(screenPt) {
    const w = screenToWorld(screenPt, this.cam);
    for (let i = this.nodes.length - 1; i >= 0; i--) {
      if (hitTestNode(w, this.nodes[i])) return this.nodes[i];
    }
    return null;
  }

  _down(e) {
    const p = { x: e.offsetX, y: e.offsetY };
    const n = this._nodeAt(p);
    if (n) { this.drag = { mode: 'node', node: n, dx: p.x - worldToScreen({ x: n.x, y: n.y }, this.cam).x, dy: p.y - worldToScreen({ x: n.x, y: n.y }, this.cam).y }; this.selected = n.id; this.onSelect(n); }
    else { this.drag = { mode: 'pan', sx: p.x, sy: p.y, ox: this.cam.offsetX, oy: this.cam.offsetY }; this.selected = null; this.onSelect(null); }
  }

  _move(e) {
    if (!this.drag) return;
    const p = { x: e.offsetX, y: e.offsetY };
    if (this.drag.mode === 'pan') {
      this.cam.offsetX = this.drag.ox + (p.x - this.drag.sx);
      this.cam.offsetY = this.drag.oy + (p.y - this.drag.sy);
    } else {
      const w = screenToWorld(p, this.cam);
      this.drag.node.x = w.x - (screenToWorld({ x: this.drag.dx, y: this.drag.dy }, this.cam).x);
      this.drag.node.y = w.y - (screenToWorld({ x: this.drag.dx, y: this.drag.dy }, this.cam).y);
    }
    this.draw();
  }

  _addNode(e) {
    const w = screenToWorld({ x: e.offsetX, y: e.offsetY }, this.cam);
    this.nodes.push({ id: 'n' + Date.now(), type: 'note', x: w.x - 90, y: w.y - 40, w: 180, h: 80, title: '新便签', sub: '', color: '#c08a00' });
    this.draw();
  }

  resize() {
    const r = this.canvas.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    this.canvas.width = r.width * dpr;
    this.canvas.height = r.height * dpr;
    this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    this.draw();
  }

  toJSON() { return { cam: this.cam, nodes: this.nodes, edges: this.edges }; }
  loadJSON(d) { if (d.cam) this.cam = d.cam; if (d.nodes) this.nodes = d.nodes; if (d.edges) this.edges = d.edges; this.draw(); }

  draw() {
    const ctx = this.ctx;
    const W = this.canvas.clientWidth, H = this.canvas.clientHeight;
    ctx.clearRect(0, 0, W, H);
    ctx.fillStyle = '#f4f4f5'; ctx.fillRect(0, 0, W, H);
    // 网格
    const g = 40 * this.cam.zoom;
    if (g > 8) {
      ctx.strokeStyle = '#e2e2e6'; ctx.lineWidth = 1;
      for (let x = this.cam.offsetX % g; x < W; x += g) { ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, H); ctx.stroke(); }
      for (let y = this.cam.offsetY % g; y < H; y += g) { ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(W, y); ctx.stroke(); }
    }
    // 边
    ctx.strokeStyle = '#bbb'; ctx.lineWidth = 2;
    for (const e of this.edges) {
      const a = this.nodes.find((n) => n.id === e.from), b = this.nodes.find((n) => n.id === e.to);
      if (!a || !b) continue;
      const pa = worldToScreen({ x: a.x + a.w, y: a.y + a.h / 2 }, this.cam);
      const pb = worldToScreen({ x: b.x, y: b.y + b.h / 2 }, this.cam);
      ctx.beginPath(); ctx.moveTo(pa.x, pa.y); ctx.lineTo(pb.x, pb.y); ctx.stroke();
    }
    // 节点
    for (const n of this.nodes) {
      const p = worldToScreen({ x: n.x, y: n.y }, this.cam);
      const w = n.w * this.cam.zoom, h = n.h * this.cam.zoom;
      ctx.fillStyle = '#fff'; ctx.strokeStyle = n.id === this.selected ? '#e08a00' : (n.color || '#555');
      ctx.lineWidth = n.id === this.selected ? 3 : 1.5;
      this._roundRect(p.x, p.y, w, h, 8); ctx.fill(); ctx.stroke();
      ctx.fillStyle = n.color || '#555'; this._roundRect(p.x, p.y, w, 22 * this.cam.zoom, 8); ctx.fill();
      // 有关键帧时在节点右上贴缩略图；文字裁到缩略图左侧，避免叠字
      const img = n.frame ? this._img(n.frame) : null;
      ctx.save();
      if (img) {
        ctx.beginPath();
        ctx.rect(p.x, p.y, w - 92 * this.cam.zoom, h);
        ctx.clip();
      }
      ctx.fillStyle = '#fff'; ctx.font = `${Math.max(10, 13 * this.cam.zoom)}px system-ui`; ctx.textBaseline = 'middle';
      ctx.fillText(n.title || '', p.x + 8, p.y + 11 * this.cam.zoom);
      ctx.fillStyle = '#333'; ctx.font = `${Math.max(9, 11 * this.cam.zoom)}px system-ui`;
      ctx.fillText(n.sub || '', p.x + 8, p.y + 40 * this.cam.zoom);
      if (n.chars?.length) ctx.fillText('角色：' + n.chars.join('、'), p.x + 8, p.y + 58 * this.cam.zoom);
      ctx.restore();
      if (img) {
        try { ctx.drawImage(img, p.x + w - 84 * this.cam.zoom, p.y + 26 * this.cam.zoom,
                            78 * this.cam.zoom, 50 * this.cam.zoom); } catch {}
      }
    }
  }

  _roundRect(x, y, w, h, r) {
    const ctx = this.ctx;
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.arcTo(x + w, y, x + w, y + h, r);
    ctx.arcTo(x + w, y + h, x, y + h, r);
    ctx.arcTo(x, y + h, x, y, r);
    ctx.arcTo(x, y, x + w, y, r);
    ctx.closePath();
  }
}
