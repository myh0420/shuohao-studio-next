// timeline-rail：时间轴板。导轨自左延伸，6 个节点依次弹出（节点半径竖屏必须放大，
// 按 W*0.0047 在 1080 宽里只有 5px，等于看不见）。
SCENE.register("timeline-rail", function (S, p) {
  const f = fitText(S.text, W - 2 * PAD, H * 0.36, W * 0.036 * K, 30, false, 1.4);
  linesOut(f.lines.slice(0, 3), f.size, PAD, H * (VY - 0.04), C.fg, 1.4);
  const y = H * (D.portrait ? 0.58 : 0.56), x0 = PAD, x1 = W - PAD;
  const dotR = Math.max(7, Math.min(W, H) * (D.portrait ? 0.013 : 0.0047));
  const k = easeOut(p * 1.5);
  ctx.strokeStyle = C.rule; ctx.lineWidth = Math.max(3, W * (D.portrait ? 0.004 : 0.0022));
  ctx.beginPath(); ctx.moveTo(x0, y); ctx.lineTo(x0 + (x1 - x0) * k, y); ctx.stroke();
  for (let i = 0; i < 6; i++) {
    const appear = clamp((k - i * 0.12) * 6, 0, 1);
    if (appear <= 0) continue;
    const cx = x0 + (x1 - x0) * i / 5;
    ctx.fillStyle = rgba(C.accent, appear);
    ctx.beginPath(); ctx.arc(cx, y, dotR * (0.6 + 0.4 * appear), 0, Math.PI * 2); ctx.fill();
  }
});
