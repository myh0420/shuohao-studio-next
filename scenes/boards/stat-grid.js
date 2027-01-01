// stat-grid：指标组板。一句话里挤了 2–4 个数时，与其挑一个放大、把其余丢掉，
// 不如给成小网格：每格一个大数字 + 单位，逐个 count-up（阿拉伯数字才数，中文数字直接淡入）。
SCENE.register("stat-grid", function (S, p) {
  const items = (S.stats && S.stats.length ? S.stats : [S.num || S.text]).slice(0, 4);
  const n = items.length;
  const cols = n <= 2 ? n : 2;
  const rows = Math.ceil(n / cols);
  const head = fitHead(S.text, W - 2 * PAD, 2, W * 0.034 * K, 26, false, 1.4);
  linesOut(head.lines, head.size, PAD, H * (VY - 0.10), C.fg, 1.4);

  const k = easeOut(p * 2.0);
  const gw = W - 2 * PAD;
  // 单行（2 个数）在竖屏里按 0.36H 铺满会变成两块 700px 高、只写一行字的空框，
  // 所以按行数收口：一行用 0.26H，数字在框内垂直居中，空出来的高度留给字幕。
  const gh = H * (D.portrait ? (rows === 1 ? 0.26 : 0.36) : 0.40);
  const top = H * (VY + 0.04);
  const gapX = PAD * 0.45, gapY = H * 0.035;
  const cw = (gw - gapX * (cols - 1)) / cols;
  const ch = (gh - gapY * (rows - 1)) / rows;

  for (let i = 0; i < n; i++) {
    const cx = PAD + (i % cols) * (cw + gapX);
    const cy = top + Math.floor(i / cols) * (ch + gapY);
    const on = clamp((k - i * 0.18) * 3, 0, 1);
    if (on <= 0) continue;
    ctx.save();
    ctx.globalAlpha *= on;
    ctx.fillStyle = C.panel; ctx.fillRect(cx, cy, cw, ch);
    ctx.fillStyle = C.accent;
    ctx.fillRect(cx, cy, Math.max(3, W * 0.0022), ch * easeOut(on * 1.4));

    const raw = String(items[i] || "");
    let shown = raw;
    const m = raw.match(/^([^\d]*)([\d,\.]+)(.*)$/);
    if (m) {
      const target = parseFloat(m[2].replace(/,/g, ""));
      const val = target * clamp(on * 1.2, 0, 1);
      const dec = (m[2].split(".")[1] || "").length;
      shown = m[1] + (dec ? val.toFixed(dec) : Math.round(val).toLocaleString("en-US")) + m[3];
    }
    const f = fitSingleLine(shown, cw * 0.82, ch * 0.52, W * 0.052 * K, 30, true);
    ctx.fillStyle = C.fg; ctx.textAlign = "left"; ctx.textBaseline = "top";
    ctx.font = font(f.size, true, "700");
    // 垂直居中：原来固定 cy + 0.20ch，卡片一矮数字就贴顶，显得上面空、下面更空
    ctx.fillText(shown, cx + cw * 0.10, cy + Math.max(ch * 0.10, (ch - f.size) / 2));
    // 数字底下一条同级短横线，给这块留白一个"落地"的锚点
    ctx.fillStyle = rgba(C.accent, 0.55);
    ctx.fillRect(cx + cw * 0.10, cy + Math.max(ch * 0.10, (ch - f.size) / 2) + f.size * 1.18,
                 Math.min(cw * 0.52, cw * 0.10 + f.size * 1.6 * on), Math.max(2, W * 0.0018));
    ctx.restore();
  }
});
