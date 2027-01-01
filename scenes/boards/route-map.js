// route-map：动线板。一条折线路径把 2–4 个地点串起来：路径随进度生长，
// 节点逐个弹出，当前节点是实心点（不是"地图"，是"他把路走过一遍"的手势）。
SCENE.register("route-map", function (S, p) {
  const places = (S.places && S.places.length ? S.places : [S.text]).slice(0, 4);
  const n = places.length;
  const head = fitHead(S.text, W - 2 * PAD, 2, W * 0.036 * K, 26, false, 1.4);
  linesOut(head.lines, head.size, PAD, H * (VY - 0.08), C.fg, 1.4);

  // 折线：横屏从左下走到右上；竖屏自上而下蛇形，避免和底部字幕抢地方
  const pts = [];
  if (D.portrait) {
    const x0 = PAD + W * 0.08, x1 = W - PAD - W * 0.10;
    const top = H * (VY + 0.14), bot = H * 0.72;
    for (let i = 0; i < n; i++) {
      const t = n === 1 ? 0.5 : i / (n - 1);
      pts.push({ x: (i % 2 === 0 ? x0 : x1), y: top + (bot - top) * t });
    }
  } else {
    const x0 = PAD + W * 0.06, x1 = W - PAD - W * 0.06;
    const top = H * (VY + 0.10), bot = H * 0.68;
    for (let i = 0; i < n; i++) {
      const t = n === 1 ? 0.5 : i / (n - 1);
      pts.push({ x: x0 + (x1 - x0) * t, y: i % 2 === 0 ? bot : top });
    }
  }

  const k = easeOut(p * 1.5);
  const dotR = Math.max(8, Math.min(W, H) * (D.portrait ? 0.014 : 0.009));
  // 导轨：按段生长
  ctx.strokeStyle = rgba(C.accent, 0.55);
  ctx.lineWidth = Math.max(3, W * 0.0022);
  const segs = n - 1;
  for (let i = 0; i < segs; i++) {
    const g = clamp((k - i / Math.max(1, segs)) * segs, 0, 1);
    if (g <= 0) continue;
    const a = pts[i], b = pts[i + 1];
    ctx.beginPath(); ctx.moveTo(a.x, a.y);
    ctx.lineTo(a.x + (b.x - a.x) * g, a.y + (b.y - a.y) * g);
    ctx.stroke();
  }
  for (let i = 0; i < n; i++) {
    const on = clamp((k - i / Math.max(1, n)) * n * 1.6, 0, 1);
    if (on <= 0) continue;
    const q = pts[i];
    ctx.save();
    ctx.globalAlpha *= on;
    const cur = quantizedCurrent(p, n);
    if (i === cur) {
      ctx.fillStyle = C.accent;
      ctx.beginPath(); ctx.arc(q.x, q.y, dotR * 1.5, 0, Math.PI * 2); ctx.fill();
      ctx.strokeStyle = rgba(C.accent, 0.45); ctx.lineWidth = Math.max(2, W * 0.0016);
      ctx.beginPath(); ctx.arc(q.x, q.y, dotR * 2.6, 0, Math.PI * 2); ctx.stroke();
    } else {
      ctx.fillStyle = rgba(C.accent, 0.5);
      ctx.beginPath(); ctx.arc(q.x, q.y, dotR, 0, Math.PI * 2); ctx.fill();
    }
    const f = fitText(places[i], W - 2 * PAD, H * 0.09, W * 0.030 * K, 20, false, 1.3);
    const flip = D.portrait ? (q.x > W * 0.5) : (q.y > H * 0.5);
    ctx.fillStyle = i === cur ? C.fg : rgba(C.dim, 0.95);
    ctx.textAlign = flip ? "right" : "left"; ctx.textBaseline = "top";
    ctx.font = font(f.size, false, "600");
    ctx.fillText(f.lines[0], flip ? q.x - dotR * 2.2 : q.x + dotR * 2.2,
                 flip ? q.y + dotR * 2.0 : q.y - dotR * 2.6);
    ctx.restore();
  }
});

// 当前走到第几个节点：整镜时长平均分给各节点（口径与"时间是入参"一致，不回放动画）
function quantizedCurrent(p, n) {
  if (n <= 1) return 0;
  return Math.min(n - 1, Math.floor(clamp(p, 0, 0.999) * n));
}
