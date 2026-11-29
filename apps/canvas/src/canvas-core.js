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

/* ---------------- 连边改镜头顺序：纯函数（可单测） ---------------- */
// 连边语义：每个 segment 节点最多一个后继、一个前驱（单链）。把 from→to 接上，
// 同时把 from 的原后继接到 to 的原前驱之后，保持整条链不断、不成环。
// 只处理 segment 节点之间的边；cast 贴纸不参与。
export function relinkEdges(edges, from, to, segmentIds) {
  const ids = Array.isArray(segmentIds) ? segmentIds.slice() : [];
  if (from === to || !ids.includes(from) || !ids.includes(to)) return edges.slice();
  // 先把现有边还原成唯一顺序链；断链/分叉则不做（交由上层提示）。
  const nodes = ids.map((id) => ({ id, type: 'segment' }));
  const chain = orderFromEdges(nodes, edges);
  if (!chain || !chain.includes(from)) return edges.slice();
  // 把 to 从原位置摘下，插到 from 之后（链表式插入，天然单链无环）。
  const without = chain.filter((x) => x !== to);
  const at = without.indexOf(from);
  without.splice(at + 1, 0, to);
  const next = [];
  for (let i = 0; i < without.length - 1; i++) next.push({ from: without[i], to: without[i + 1] });
  return next;
}

// 从边集按「每节点一进一出」走出唯一顺序；返回 segment id 数组。
// 有分叉（一个节点两条出边）、断链（中途找不到后继）或节点数不符 → 返回 null，调用方拒绝写回。
export function orderFromEdges(nodes, edges) {
  const ids = nodes.filter((n) => n.type === 'segment').map((n) => n.id);
  if (!ids.length) return null;
  const valid = new Set(ids);
  const clean = edges.filter((e) => valid.has(e.from) && valid.has(e.to));
  if (clean.length !== ids.length - 1) return null; // 单链必是 n-1 条边
  const out = new Map();
  const inDeg = new Map(ids.map((id) => [id, 0]));
  for (const e of clean) {
    if (out.has(e.from)) return null; // 出边分叉
    out.set(e.from, e.to);
    inDeg.set(e.to, (inDeg.get(e.to) || 0) + 1);
    if (inDeg.get(e.to) > 1) return null; // 入边分叉
  }
  const heads = ids.filter((id) => !inDeg.has(id) || inDeg.get(id) === 0);
  if (heads.length !== 1) return null; // 必须恰好一个起点
  const order = [];
  let cur = heads[0], guard = 0;
  while (cur && guard++ <= ids.length) {
    order.push(cur);
    cur = out.get(cur) || null;
  }
  if (order.length !== ids.length || new Set(order).size !== ids.length) return null; // 断链/环
  return order;
}

// 按新顺序重排 board，返回**新对象**（不改动入参）。只在每个 episode 内部重排，
// 跨集不换位（集归属由 board 结构决定，连边只调镜头先后）。segment 原对象整体搬运，
// cuts / dlg / cameraPosition / eyeline 等镜头内容原封不动。
export function applyOrderToBoard(board, order) {
  if (!order || !Array.isArray(board.episodes)) return null;
  const rank = new Map(order.map((id, i) => [id, i]));
  const cp = JSON.parse(JSON.stringify(board));
  let moved = 0;
  for (const ep of cp.episodes) {
    if (!Array.isArray(ep.segments)) continue;
    const before = ep.segments.map((s) => s.id).join('|');
    ep.segments.sort((a, b) => {
      const ra = rank.has(a.id) ? rank.get(a.id) : 1e9;
      const rb = rank.has(b.id) ? rank.get(b.id) : 1e9;
      return ra - rb;
    });
    if (ep.segments.map((s) => s.id).join('|') !== before) moved++;
  }
  // 内容完整性护栏：段数和 id 集合必须与原文一致，否则拒绝（防丢镜头）
  const origIds = (board.episodes || []).flatMap((e) => (e.segments || []).map((s) => s.id));
  const newIds = cp.episodes.flatMap((e) => (e.segments || []).map((s) => s.id));
  if (origIds.length !== newIds.length || new Set(origIds).size !== new Set(newIds).size) return null;
  return { board: cp, moved };
}

/* ---------------- CanvasApp：渲染 + 交互 ---------------- */

export class CanvasApp {
  constructor(canvas, { onSelect, onRelink } = {}) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d');
    this.cam = { zoom: 1, offsetX: 60, offsetY: 60 };
    this.nodes = [];
    this.edges = [];
    this.selected = null;
    this.drag = null; // { mode:'pan'|'node'|'link', ... }
    this.onSelect = onSelect || (() => {});
    this.onRelink = onRelink || (() => {}); // 连边变化回调（main.js 据此显示「待写回」）
    this._linkHover = null; // 当前连线拖到的目标节点 id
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
    window.addEventListener('mouseup', (e) => this._up(e));
    c.addEventListener('dblclick', (e) => this._addNode(e));
  }

  _nodeAt(screenPt) {
    const w = screenToWorld(screenPt, this.cam);
    for (let i = this.nodes.length - 1; i >= 0; i--) {
      if (hitTestNode(w, this.nodes[i])) return this.nodes[i];
    }
    return null;
  }

  // segment 节点右侧输出锚点（屏幕坐标）；命中半径按缩放缩放、最小 9px 好点。
  _portAt(screenPt) {
    if (this.cam.zoom > 0.3) {
      for (const n of this.nodes) {
        if (n.type !== 'segment') continue;
        const p = worldToScreen({ x: n.x + n.w, y: n.y + n.h / 2 }, this.cam);
        const r = Math.max(9, 12 * this.cam.zoom);
        if (Math.abs(screenPt.x - p.x) <= r && Math.abs(screenPt.y - p.y) <= r) return n;
      }
    }
    return null;
  }

  _down(e) {
    const p = { x: e.offsetX, y: e.offsetY };
    const port = this._portAt(p);
    if (port) {
      // 输出锚点按下 → 连边模式；拖到目标 segment 节点建立顺序边
      this.drag = { mode: 'link', from: port.id };
      this.selected = port.id; this.onSelect(port);
      this.draw();
      return;
    }
    const n = this._nodeAt(p);
    if (n) { this.drag = { mode: 'node', node: n, dx: p.x - worldToScreen({ x: n.x, y: n.y }, this.cam).x, dy: p.y - worldToScreen({ x: n.x, y: n.y }, this.cam).y }; this.selected = n.id; this.onSelect(n); }
    else { this.drag = { mode: 'pan', sx: p.x, sy: p.y, ox: this.cam.offsetX, oy: this.cam.offsetY }; this.selected = null; this.onSelect(null); }
  }

  _move(e) {
    const p = { x: e.offsetX, y: e.offsetY };
    this._pointer = p;
    if (this.drag && this.drag.mode === 'link') {
      const hit = this._nodeAt(p);
      this._linkHover = hit && hit.type === 'segment' && hit.id !== this.drag.from ? hit.id : null;
      this.draw();
      return;
    }
    if (!this.drag) return;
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

  _up(e) {
    if (this.drag && this.drag.mode === 'link') {
      const rect = this.canvas.getBoundingClientRect();
      const p = { x: e.clientX - rect.left, y: e.clientY - rect.top };
      const hit = this._nodeAt(p);
      const to = hit && hit.type === 'segment' ? hit.id : null;
      if (to && to !== this.drag.from) {
        const segIds = this.nodes.filter((n) => n.type === 'segment').map((n) => n.id);
        this.edges = relinkEdges(this.edges, this.drag.from, to, segIds);
        const order = orderFromEdges(this.nodes, this.edges);
        this.onRelink({ order, edges: this.edges.slice() }); // order=null → 非单链，main.js 拒绝写回
      }
    }
    this.drag = null;
    this._linkHover = null;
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
    // 连边拖拽中的临时线：从起点锚点指向鼠标/目标节点
    if (this.drag && this.drag.mode === 'link') {
      const a = this.nodes.find((n) => n.id === this.drag.from);
      if (a) {
        const pa = worldToScreen({ x: a.x + a.w, y: a.y + a.h / 2 }, this.cam);
        const target = this.nodes.find((n) => n.id === this._linkHover);
        const pb = target
          ? worldToScreen({ x: target.x, y: target.y + target.h / 2 }, this.cam)
          : (this._pointer || pa);
        ctx.strokeStyle = '#e08a00'; ctx.lineWidth = 2;
        ctx.setLineDash([6, 4]);
        ctx.beginPath(); ctx.moveTo(pa.x, pa.y); ctx.lineTo(pb.x, pb.y); ctx.stroke();
        ctx.setLineDash([]);
      }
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
      // 输出锚点：从此处拖到目标节点即可改镜头顺序（仅 segment 节点）
      if (n.type === 'segment') {
        const ap = worldToScreen({ x: n.x + n.w, y: n.y + n.h / 2 }, this.cam);
        ctx.beginPath(); ctx.arc(ap.x, ap.y, Math.max(5, 7 * this.cam.zoom), 0, Math.PI * 2);
        ctx.fillStyle = '#e08a00'; ctx.fill();
        ctx.strokeStyle = '#fff'; ctx.lineWidth = 1; ctx.stroke();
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
