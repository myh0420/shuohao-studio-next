// data-card：数据板。巨号衬线数字（仅阿拉伯数字数数）+ 百分比量表 + 副行。
SCENE.register("data-card", function (S, p) {
  const num = String(S.num || "");
  if (!num) { textBlock(S, p, false); return; }
  const f = fitSingleLine(num, W - 2 * PAD, H * 0.27, W * 0.10 * K, 76, true);
  const y = H * (D.portrait ? 0.30 : 0.20);
  let shown = num;
  const m = num.match(/^([^\d]*)([\d,\.]+)(.*)$/);
  if (m) {
    const target = parseFloat(m[2].replace(/,/g, ""));
    const k = easeOut(clamp(p * 2.6, 0, 1));
    const val = target * k;
    const dec = (m[2].split(".")[1] || "").length;
    shown = m[1] + (dec ? val.toFixed(dec) : Math.round(val).toLocaleString("en-US")) + m[3];
  }
  ctx.save();
  ctx.globalAlpha *= easeOut(p * 3);
  ctx.fillStyle = C.accent; ctx.textAlign = "left"; ctx.textBaseline = "top";
  ctx.font = font(f.size, true, "700");
  ctx.fillText(shown, PAD, y + (1 - easeOut(p * 2.4)) * 20);
  ctx.restore();
  const by = y + f.size * 1.24;
  const bh = Math.max(5, W * 0.005);
  const trackW = W - 2 * PAD;
  if (S.pct !== null && S.pct !== undefined) {
    // 百分比数据卡：量表比一条装饰线有用——47% 的"不到一半"是眼睛直接能读到的信息。
    ctx.fillStyle = rgba(C.rule, 0.95);
    ctx.fillRect(PAD, by, trackW, bh);
    ctx.fillStyle = C.accent;
    ctx.fillRect(PAD, by, trackW * easeOut(clamp(p * 2.0, 0, 1)) * (S.pct / 100), bh);
    ctx.fillStyle = rgba(C.dim, 0.8);
    for (let i = 1; i < 4; i++) ctx.fillRect(PAD + trackW * i / 4 - Math.max(1, W * 0.001), by - bh * 1.6, Math.max(2, W * 0.002), bh * 4.2);
  } else {
    ctx.fillStyle = rgba(C.accent, 0.55);
    ctx.fillRect(PAD, by, trackW * easeOut(p * 1.8), bh);
  }
  if (S.cap) {
    const cf = fitText(S.cap, W - 2 * PAD, H * 0.2, W * 0.032 * K, 26, false, 1.4);
    ctx.save();
    ctx.globalAlpha *= easeOut(clamp((p - 0.22) * 2.6, 0, 1));
    linesOut(cf.lines.slice(0, 3), cf.size, PAD, by + Math.max(30, W * 0.042), C.dim, 1.4);
    ctx.restore();
  }
});
