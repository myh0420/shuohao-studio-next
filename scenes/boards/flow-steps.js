// flow-steps：流程板。把"先…再…然后…"拆成带序号的步骤卡，逐个亮起，最后一步描边强调。
// 横屏 4 列；竖屏竖排（1080 宽放不下 4 列，每列只剩 240px）。
SCENE.register("flow-steps", function (S, p) {
  const steps = (S.steps && S.steps.length ? S.steps : [S.text]).slice(0, 4);
  const n = steps.length;
  const head = fitHead(S.text, W - 2 * PAD, 2, W * 0.034 * K, 26, false, 1.4);
  const headLines = head.lines;
  const headTop = H * (VY - 0.10);
  linesOut(headLines, head.size, PAD, headTop, C.fg, 1.4);
  // 卡片区从标题块下沿起算：竖屏标题常折两行，写死 VY+0.02 会和第一张卡叠在一起
  const headBottom = headTop + headLines.length * head.size * 1.4;

  const k = easeOut(p * 1.6);
  const labelSize = Math.max(18, W * 0.017);
  const bottom = H * 0.84;
  if (D.portrait) {
    const gap = H * 0.016;
    const top = Math.max(H * (VY + 0.02), headBottom + H * 0.03);
    const rowH = Math.min(H * 0.10, (bottom - top - gap * (n - 1)) / n);
    for (let i = 0; i < n; i++) {
      const y = top + i * (rowH + gap);
      const on = clamp((k - i * 0.16) * 3, 0, 1);
      if (on <= 0) continue;
      const last = i === n - 1;
      ctx.save();
      ctx.globalAlpha *= on;
      ctx.fillStyle = C.panel;
      ctx.fillRect(PAD, y, W - 2 * PAD, rowH);
      if (last) {
        ctx.strokeStyle = C.accent; ctx.lineWidth = Math.max(3, W * 0.0022);
        ctx.strokeRect(PAD, y, W - 2 * PAD, rowH);
      }
      ctx.fillStyle = rgba(C.accent, 0.9);
      ctx.font = font(labelSize, false, "700"); ctx.textAlign = "left"; ctx.textBaseline = "middle";
      ctx.fillText(pad2(i + 1), PAD + PAD * 0.4, y + rowH * 0.5);
      const f = fitText(steps[i], W - 2 * PAD - PAD * 1.9, rowH * 0.8, W * 0.032 * K, 24, false, 1.3);
      ctx.fillStyle = last ? C.fg : rgba(C.fg, 0.86);
      ctx.font = font(f.size, false, "600");
      ctx.fillText(f.lines[0], PAD + PAD * 1.5, y + rowH * 0.5);
      ctx.restore();
    }
  } else {
    const top = Math.max(H * (VY + 0.02), headBottom + H * 0.045), bh = H * 0.30, gapX = PAD * 0.5;
    const cw = (W - 2 * PAD - gapX * (n - 1)) / n;
    for (let i = 0; i < n; i++) {
      const x = PAD + i * (cw + gapX);
      const on = clamp((k - i * 0.16) * 3, 0, 1);
      if (on <= 0) continue;
      const last = i === n - 1;
      const dy = (1 - on) * 24;
      ctx.save();
      ctx.globalAlpha *= on;
      ctx.fillStyle = C.panel; ctx.fillRect(x, top - dy, cw, bh);
      if (last) {
        ctx.strokeStyle = C.accent; ctx.lineWidth = Math.max(3, W * 0.002);
        ctx.strokeRect(x, top - dy, cw, bh);
      }
      ctx.fillStyle = rgba(C.accent, 0.9);
      ctx.font = font(labelSize, false, "700"); ctx.textAlign = "left"; ctx.textBaseline = "top";
      ctx.fillText(pad2(i + 1), x + cw * 0.12, top + bh * 0.14);
      const f = fitText(steps[i], cw * 0.76, bh * 0.56, W * 0.026, 22, false, 1.35);
      linesOut(f.lines.slice(0, 3), f.size, x + cw * 0.12, top + bh * 0.42,
               last ? C.fg : rgba(C.fg, 0.86), 1.35);
      ctx.restore();
    }
  }
});
