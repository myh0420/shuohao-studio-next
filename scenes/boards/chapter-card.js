// chapter-card：章节过场。居中衬线大字，0.965→1 的轻微缩放，比正文板"重"一点。
SCENE.register("chapter-card", function (S, p) {
  const f = fitText(S.text, W - 2 * PAD, H * 0.4, W * 0.078 * K, 40, true, 1.42);
  const totalH = f.lines.length * f.size * 1.42;
  const y0 = (H - totalH) / 2;
  ctx.save();
  const s = 0.965 + 0.035 * easeOut(p * 2.4);
  ctx.translate(W / 2, H / 2); ctx.scale(s, s); ctx.translate(-W / 2, -H / 2);
  linesOut(f.lines, f.size, W / 2, y0, C.fg, 1.42, "center");
  ctx.restore();
  ctx.fillStyle = C.accent;
  ctx.fillRect(W / 2 - W * 0.06 * easeOut(p * 2), y0 - f.size * 0.72, W * 0.12 * easeOut(p * 2), Math.max(3, W * 0.0022));
});
