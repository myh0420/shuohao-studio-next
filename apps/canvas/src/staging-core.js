// staging-core.js —— 方位解析 + 罗盘 / 小地图绘制（框架无关，零依赖）
//
// 数据源：真实 board.json 的 cuts[] 里已有 cameraPosition / shot / lens / size /
// eyeline / focus / characters / blocking，全是中文字符串。本模块把它们翻译成
// 俯视图图元。解析不出就返回 null，调用方直接跳过绘制 —— 零副作用回退。
//
// 角度约定（俯视，上北下南左西右东，canvas 坐标）：
//   0° = 东（右），90° = 南（下，正面机位），180° = 西（左），270° = 北（上，背面机位）

/* ---------------- 纯解析 ---------------- */

export function parseCameraAngle(cameraPosition, shot) {
  const s = `${cameraPosition || ''} ${shot || ''}`;
  if (/背面|背后|后方|后侧|反打|back/i.test(s)) return 270;
  if (/俯拍|俯视|顶拍|鸟瞰|overhead|bird/i.test(s)) return null;
  if (/仰拍|仰视/i.test(s)) return 90;
  if (/左侧|左跟|左拍|from left/i.test(s)) return 180;
  if (/侧面|侧跟|侧拍|右侧|右跟|右拍|side/i.test(s)) return 0;
  if (/正面|平视|front/i.test(s)) return 90;
  return null;
}

export function parseFov(lens, size) {
  const m = String(lens || '').match(/(\d+)/);
  const mm = m ? Number(m[1]) : 35;
  let fov = mm <= 24 ? 74 : mm <= 35 ? 56 : mm <= 50 ? 42 : mm <= 85 ? 28 : 18;
  if (/close|特写|近景/i.test(size || '')) fov = Math.min(fov, 34);
  if (/wide|远景|全景|广角/i.test(size || '')) fov = Math.max(fov, 62);
  return fov;
}

function _pickCut(seg) {
  const cuts = Array.isArray(seg && seg.cuts) ? seg.cuts : [];
  return cuts.find((c) => c && Array.isArray(c.beats) && c.beats[0] === 1) || cuts[0] || {};
}

function _normChars(seg, cut, castMap) {
  // 罗盘代表整段：聚合所有 cut 的角色，而不是只取代表帧那一个
  let chars = Array.isArray(seg.characters) ? seg.characters.slice() : [];
  for (const c of seg.cuts || []) {
    for (const x of (c && c.characters) || []) if (!chars.includes(x)) chars.push(x);
  }
  if (!chars.length && Array.isArray(cut.characters)) chars = cut.characters.slice();
  return chars.map((x) => (castMap && castMap[x]) || x);
}

function _resolveActors(chars, eyeline, camAngle) {
  const n = chars.length;
  if (!n) return [];
  const layout = n === 1
    ? [{ x: 0, y: 0 }]
    : chars.map((_, i) => {
        const a = -Math.PI / 2 + (i * 2 * Math.PI) / n;
        return { x: Math.cos(a) * 18, y: Math.sin(a) * 18 };
      });
  const paired = /彼此|互相|对视|相对/.test(eyeline);
  const toCamera = /镜头|镜|camera/i.test(eyeline);
  return chars.map((name, i) => {
    let to;
    if (paired && n > 1) to = { type: 'actor', index: (i + 1) % n };
    else if (toCamera) to = { type: 'camera', angle: camAngle };
    else {
      const hit = chars.findIndex((c, j) => j !== i && (eyeline.includes(c) || c.includes(eyeline)));
      if (hit >= 0) to = { type: 'actor', index: hit };
      else if (n > 1) to = { type: 'actor', index: (i + 1) % n };
      else to = { type: 'up' };
    }
    return { name, x: layout[i].x, y: layout[i].y, to };
  });
}

export function parseStaging(seg, castMap = {}) {
  if (!seg) return null;
  const cut = _pickCut(seg);
  const angle = parseCameraAngle(cut.cameraPosition, cut.shot);
  const fov = parseFov(cut.lens, cut.size);
  const chars = _normChars(seg, cut, castMap);
  const eyeline = String(cut.eyeline || '');
  const actors = _resolveActors(chars, eyeline, angle);
  const hasSignal = angle !== null || Boolean(cut.cameraPosition) || Boolean(eyeline) ||
                    Boolean(cut.focus) || Boolean(seg.blocking) || actors.length > 0;
  if (!hasSignal) return null;
  return {
    angle,
    fov,
    actors,
    focus: String(cut.focus || ''),
    blocking: String(seg.blocking || ''),
    cameraPosition: String(cut.cameraPosition || ''),
    eyeline,
    shot: String(cut.shot || ''),
  };
}

export function buildStagingMap(board, castMap = {}) {
  const map = new Map();
  for (const ep of (board && board.episodes) || []) {
    for (const seg of ep.segments || []) {
      const st = parseStaging(seg, castMap);
      if (st) map.set(seg.id, st);
    }
  }
  return map;
}

/* ---------------- 绘制 ---------------- */

function _arrow(ctx, x1, y1, x2, y2, color, width) {
  ctx.save();
  ctx.strokeStyle = color; ctx.fillStyle = color; ctx.lineWidth = width || 1.2;
  ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke();
  const a = Math.atan2(y2 - y1, x2 - x1);
  ctx.beginPath();
  ctx.moveTo(x2, y2);
  ctx.lineTo(x2 - 5 * Math.cos(a - 0.5), y2 - 5 * Math.sin(a - 0.5));
  ctx.lineTo(x2 - 5 * Math.cos(a + 0.5), y2 - 5 * Math.sin(a + 0.5));
  ctx.closePath(); ctx.fill();
  ctx.restore();
}

export function drawCompass(ctx, cx, cy, r, staging) {
  if (!staging || !(r > 0)) return;
  const { angle, fov, actors, focus } = staging;
  ctx.save();
  ctx.beginPath(); ctx.arc(cx, cy, r, 0, Math.PI * 2);
  ctx.fillStyle = '#F6F9FC'; ctx.fill();
  ctx.strokeStyle = '#185FA5'; ctx.lineWidth = 0.8; ctx.stroke();
  ctx.clip();

  ctx.strokeStyle = '#B5D4F4'; ctx.lineWidth = 0.5;
  ctx.beginPath(); ctx.moveTo(cx - r, cy); ctx.lineTo(cx + r, cy); ctx.stroke();
  ctx.beginPath(); ctx.moveTo(cx, cy - r); ctx.lineTo(cx, cy + r); ctx.stroke();

  if (angle !== null) {
    const rad = (angle * Math.PI) / 180;
    const mx = cx + Math.cos(rad) * r * 0.88;
    const my = cy + Math.sin(rad) * r * 0.88;
    const half = ((fov || 42) / 2) * (Math.PI / 180);
    const center = rad + Math.PI;
    ctx.beginPath();
    ctx.moveTo(mx, my);
    ctx.arc(mx, my, r * 2.1, center - half, center + half);
    ctx.closePath();
    ctx.fillStyle = 'rgba(53,138,221,0.20)'; ctx.fill();
    _arrow(ctx, mx, my, cx + Math.cos(rad) * r * 0.35, cy + Math.sin(rad) * r * 0.35, '#185FA5', 1.4);
    ctx.beginPath(); ctx.arc(mx, my, 3, 0, Math.PI * 2); ctx.fillStyle = '#185FA5'; ctx.fill();
  }

  const k = r / 55;
  for (const a of actors) {
    const px = cx + a.x * k, py = cy + a.y * k;
    const highlighted = focus && (a.name === focus || focus.includes(a.name));
    ctx.beginPath(); ctx.arc(px, py, 5 * k, 0, Math.PI * 2);
    ctx.fillStyle = '#1D9E75'; ctx.fill();
    if (highlighted) { ctx.strokeStyle = '#0F6E56'; ctx.lineWidth = 2; ctx.stroke(); }
    const target = a.to;
    if (target && target.type === 'actor') {
      const other = actors[target.index];
      if (other) _arrow(ctx, px, py, cx + other.x * k, cy + other.y * k, '#0F6E56', 1.1);
    } else if (target && target.type === 'camera' && target.angle !== null) {
      const rad = (target.angle * Math.PI) / 180;
      _arrow(ctx, px, py, cx + Math.cos(rad) * r * 0.85, cy + Math.sin(rad) * r * 0.85, '#0F6E56', 1.1);
    } else {
      _arrow(ctx, px, py, px, py - 12 * k, '#0F6E56', 1.1);
    }
    ctx.fillStyle = '#0F6E56'; ctx.font = `${Math.max(9, 9 * k)}px system-ui`;
    ctx.textAlign = 'center'; ctx.fillText(a.name, px, py + 16 * k);
  }
  ctx.restore();
}

export function minimapTransform(nodes, rect) {
  let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
  for (const n of nodes || []) {
    minX = Math.min(minX, n.x); minY = Math.min(minY, n.y);
    maxX = Math.max(maxX, n.x + n.w); maxY = Math.max(maxY, n.y + n.h);
  }
  if (!isFinite(minX)) return null;
  const spanX = Math.max(1, maxX - minX), spanY = Math.max(1, maxY - minY);
  const scale = Math.min((rect.w - 12) / spanX, (rect.h - 12) / spanY);
  const ox = rect.x + 6 + ((rect.w - 12) - spanX * scale) / 2 - minX * scale;
  const oy = rect.y + 6 + ((rect.h - 12) - spanY * scale) / 2 - minY * scale;
  return { minX, minY, maxX, maxY, scale, ox, oy,
    toMini: (x, y) => ({ x: ox + x * scale, y: oy + y * scale }) };
}

export function drawMinimap(ctx, nodes, cam, viewport, rect) {
  const t = minimapTransform(nodes, rect);
  if (!t) return;
  ctx.save();
  ctx.fillStyle = '#FFFFFF'; ctx.strokeStyle = '#B4B2A9'; ctx.lineWidth = 0.8;
  ctx.fillRect(rect.x, rect.y, rect.w, rect.h);
  ctx.strokeRect(rect.x, rect.y, rect.w, rect.h);
  for (const n of nodes || []) {
    const p = t.toMini(n.x, n.y);
    ctx.fillStyle = n.type === 'segment' ? '#378ADD' : '#1D9E75';
    ctx.fillRect(p.x, p.y, Math.max(2, n.w * t.scale), Math.max(2, n.h * t.scale));
  }
  const x0 = (0 - cam.offsetX) / cam.zoom, y0 = (0 - cam.offsetY) / cam.zoom;
  const x1 = (viewport.w - cam.offsetX) / cam.zoom, y1 = (viewport.h - cam.offsetY) / cam.zoom;
  const a = t.toMini(x0, y0), b = t.toMini(x1, y1);
  ctx.strokeStyle = '#E24B4A'; ctx.lineWidth = 1.5;
  ctx.strokeRect(a.x, a.y, b.x - a.x, b.y - a.y);
  ctx.fillStyle = '#5F5E5A'; ctx.font = '11px system-ui'; ctx.textAlign = 'left';
  ctx.fillText('小地图', rect.x + 4, rect.y - 4);
  ctx.restore();
}

export function fitAll(nodes, cam, W, H) {
  const t = minimapTransform(nodes, { x: 0, y: 0, w: W, h: H });
  if (!t) return cam;
  cam.zoom = Math.max(0.2, Math.min(4, t.scale * 0.9));
  cam.offsetX = W / 2 - ((t.minX + t.maxX) / 2) * cam.zoom;
  cam.offsetY = H / 2 - ((t.minY + t.maxY) / 2) * cam.zoom;
  return cam;
}
