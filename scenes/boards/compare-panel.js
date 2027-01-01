// compare-panel：对照板。A 是被否定的那个（dim + 填充面板），B 才是落点（fg + 描边面板）。
// 竖屏上下叠（左右并排在 1080 宽里各只剩 400px，一行放不下两个词），横屏左右分栏。
SCENE.register("compare-panel", function (S, p) {
  const k = easeOut(p * 2.2);
  const A = S.ca || S.text || "";
  const B = S.cb || "";
  const lt = Math.max(3, W * 0.0022);
  ctx.save();
  ctx.globalAlpha *= k;
  if (D.portrait) {
    const bh = H * 0.21, gap = H * 0.055;
    const topA = H * 0.225, topB = topA + bh + gap;
    ctx.fillStyle = C.panel;
    ctx.fillRect(PAD, topA - (1 - k) * 40, W - 2 * PAD, bh);
    ctx.strokeStyle = C.accent; ctx.lineWidth = lt;
    ctx.strokeRect(PAD, topB + (1 - k) * 40, W - 2 * PAD, bh);
    ctx.fillStyle = rgba(C.accent, 0.85);
    ctx.font = font(W * 0.030, false, "700");
    ctx.textAlign = "center"; ctx.textBaseline = "middle";
    ctx.fillText("VS", W / 2, topA + bh + gap / 2);
  } else {
    const half = W / 2, top = H * 0.26, bot = H * 0.74;
    ctx.fillStyle = C.panel;
    ctx.fillRect(PAD - (1 - k) * 60, top, half - PAD * 1.5, bot - top);
    ctx.strokeStyle = C.accent; ctx.lineWidth = lt;
    ctx.strokeRect(half + PAD * 0.5 + (1 - k) * 60, top, half - PAD * 1.5, bot - top);
  }
  ctx.restore();

  ctx.save();
  ctx.globalAlpha *= easeOut(clamp(p * 2.4 - 0.3, 0, 1));
  if (D.portrait) {
    const bh = H * 0.21, gap = H * 0.055;
    const topA = H * 0.225, topB = topA + bh + gap;
    panelBoxWords(B && A ? A : S.text, { x: PAD, y: topA, w: W - 2 * PAD, h: bh }, C.dim);
    if (B) panelBoxWords(B, { x: PAD, y: topB, w: W - 2 * PAD, h: bh }, C.fg);
  } else {
    const half = W / 2, top = H * 0.26, bot = H * 0.74;
    panelBoxWords(B && A ? A : S.text,
                  { x: PAD, y: top, w: half - PAD * 1.5, h: bot - top }, C.dim);
    if (B) panelBoxWords(B, { x: half + PAD * 0.5, y: top, w: half - PAD * 1.5, h: bot - top }, C.fg);
  }
  ctx.restore();
});
