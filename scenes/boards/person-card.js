// person-card：人物板。只做剪影（不做脸），内环 + 外环光晕；
// 剪影要落在内环里：头 0.22R、肩 0.42R，最下沿 ≈ cy+0.88R，不越过外环。
SCENE.register("person-card", function (S, p) {
  const f = fitText(S.text, W - 2 * PAD, H * 0.36, W * 0.04 * K, 30, false, 1.4);
  linesOut(f.lines.slice(0, 3), f.size, PAD, H * (VY - 0.04), C.fg, 1.4);
  const cx = W - PAD - Math.min(W, H) * (D.portrait ? 0.15 : 0.10);
  const cy = H * (D.portrait ? 0.62 : 0.66);
  const R = Math.min(W, H) * (D.portrait ? 0.16 : 0.085);
  ctx.save();
  ctx.globalAlpha *= easeOut(p * 2);
  ctx.strokeStyle = rgba(C.accent, 0.8); ctx.lineWidth = Math.max(3, W * 0.002);
  ctx.beginPath(); ctx.arc(cx, cy, R, 0, Math.PI * 2); ctx.stroke();
  ctx.strokeStyle = rgba(C.accent, 0.25); ctx.lineWidth = Math.max(2, W * 0.0014);
  ctx.beginPath(); ctx.arc(cx, cy, R * 1.35, 0, Math.PI * 2); ctx.stroke();
  ctx.fillStyle = rgba(C.accent, 0.9);
  ctx.beginPath(); ctx.arc(cx, cy - R * 0.24, R * 0.22, 0, Math.PI * 2); ctx.fill();
  ctx.beginPath(); ctx.arc(cx, cy + R * 0.46, R * 0.42, Math.PI, Math.PI * 2); ctx.fill();
  ctx.restore();
});
