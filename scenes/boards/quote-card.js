// quote-card：引文板。左侧强调条自上下生长，正文淡入右移，装饰引号只压 0.22 透明度。
SCENE.register("quote-card", function (S, p) {
  const f = fitText(S.text, W * 0.72, H * 0.5, W * 0.044 * K, 32, true, 1.5);
  const totalH = f.lines.length * f.size * 1.5;
  const y0 = (H - totalH) / 2;
  const bar = easeInOut(p * 2.2) * totalH;
  ctx.fillStyle = C.accent; ctx.fillRect(PAD, y0, Math.max(5, W * 0.0034), bar);
  ctx.save();
  ctx.globalAlpha *= easeOut(p * 2.0);
  linesOut(f.lines, f.size, PAD + W * 0.048 + (1 - easeOut(p * 2)) * 18, y0, C.fg, 1.5);
  ctx.restore();
  // 引号：装饰，不承载信息
  ctx.save();
  ctx.globalAlpha *= 0.22 * easeOut(p * 1.8);
  ctx.fillStyle = C.accent; ctx.font = font(W * 0.16, true, "700");
  ctx.textAlign = "left"; ctx.textBaseline = "top";
  ctx.fillText("\u201C", PAD - W * 0.008, y0 - f.size * 1.15);
  ctx.restore();
});
