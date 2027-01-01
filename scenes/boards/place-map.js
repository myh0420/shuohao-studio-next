// place-map：地点板。三圈雷达 + 随 t 旋转的扇形扫描线 + 中心点（"现场只有一个点"）。
SCENE.register("place-map", function (S, p, t) {
  const f = fitText(S.text, W - 2 * PAD, H * 0.36, W * 0.038 * K, 30, false, 1.4);
  linesOut(f.lines.slice(0, 3), f.size, PAD, H * (VY - 0.04), C.fg, 1.4);
  const cx = W - PAD - Math.min(W, H) * (D.portrait ? 0.22 : 0.11);
  const cy = H * (D.portrait ? 0.62 : 0.70);
  const R = Math.min(W, H) * (D.portrait ? 0.20 : 0.11);
  ctx.save();
  ctx.globalAlpha *= easeOut(p * 2);
  ctx.strokeStyle = rgba(C.accent, 0.55); ctx.lineWidth = Math.max(2, W * 0.0016);
  for (let i = 1; i <= 3; i++) {
    ctx.beginPath(); ctx.arc(cx, cy, R * i / 3, 0, Math.PI * 2); ctx.stroke();
  }
  const ang = (t * 0.9) % (Math.PI * 2);
  const grad = ctx.createLinearGradient(cx, cy, cx + Math.cos(ang) * R, cy + Math.sin(ang) * R);
  grad.addColorStop(0, rgba(C.accent, 0.9)); grad.addColorStop(1, rgba(C.accent, 0));
  ctx.strokeStyle = grad; ctx.lineWidth = Math.max(3, W * 0.0026);
  ctx.beginPath(); ctx.moveTo(cx, cy); ctx.lineTo(cx + Math.cos(ang) * R, cy + Math.sin(ang) * R); ctx.stroke();
  ctx.fillStyle = C.accent;
  ctx.beginPath(); ctx.arc(cx, cy, Math.max(4, W * 0.0026), 0, Math.PI * 2); ctx.fill();
  ctx.restore();
});
