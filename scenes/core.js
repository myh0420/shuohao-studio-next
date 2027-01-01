// ─────────────────────────────────────────────────────────────────────────────
// 场景内核：画布、时间契约、通用排版、常驻 UI、图板注册表。
// 这一层不认识任何具体图板——图板都在 scenes/boards/*.js 里 register 进来。
// 约定：window.drawAt(t) 的 t 是"时间入参"，同一 t 永远同一张图（不做自走动画）。
// ─────────────────────────────────────────────────────────────────────────────
const D = __DATA__;
const W = D.w, H = D.h, C = D.style;
const cv = document.getElementById("c");
cv.width = W; cv.height = H;
const ctx = cv.getContext("2d");

const PAD = Math.round(W * 0.075);
const FH = '__FONT_HEAD__';
const FS = '__FONT_SANS__';
// 竖屏放大字号（宽度只有 1080，横屏那套 W 比例会让字小得没有存在感）；
// VY 是主体块的起始高度，竖屏往下挪一点才接近视觉中心。
const K = D.portrait ? 1.55 : 1;
const VY = D.portrait ? 0.36 : 0.32;
const XFADE = 0.22;
// P54：底部进度条画不画（默认画）。false = 交给合成阶段（ffmpeg drawbox）画。
const HUD_BAR = D.hud_bar !== false;
// P55：条高不再写死 4px。默认按帧高取 0.0035（1080→4px、1920→7px）——竖屏 4px 只占
// 0.21% 高，手机上被平台二次编码一抹就没了；横屏 1080 正好还是 4px，老片口径不变。
// hud_overlay.bar_height() 是同一套公式，两边必须一致（T6 按这条线量"动没动"）。
const HUD_BAR_H = D.hud_bar_h || Math.max(4, Math.round(H * 0.0035));

function clamp(v, a, b) { return Math.max(a, Math.min(b, v)); }
function easeOut(p) { return 1 - Math.pow(1 - clamp(p, 0, 1), 3); }
function easeInOut(p) { p = clamp(p, 0, 1); return p < 0.5 ? 2 * p * p : 1 - Math.pow(-2 * p + 2, 2) / 2; }
function rgba(hex, a) {
  const h = (hex || "#ffffff").replace("#", "");
  const v = h.length === 3 ? h.split("").map(x => x + x).join("") : h;
  const n = parseInt(v.slice(0, 6), 16);
  return "rgba(" + ((n >> 16) & 255) + "," + ((n >> 8) & 255) + "," + (n & 255) + "," + a + ")";
}
function pad2(n) { return (n < 10 ? "0" : "") + n; }
function tc(sec) { sec = Math.max(0, sec); const m = Math.floor(sec / 60); return pad2(m) + ":" + pad2(Math.floor(sec % 60)); }

function font(size, serif, weight) {
  return (weight || "700") + " " + Math.round(size) + "px " + (serif ? FH : FS);
}
function wrapText(text, size, maxW, serif) {
  ctx.font = font(size, serif);
  const lines = []; let cur = "";
  for (const ch of String(text || "")) {
    if (ch === "\n") { lines.push(cur); cur = ""; continue; }
    const t = cur + ch;
    if (ctx.measureText(t).width <= maxW || !cur) cur = t; else { lines.push(cur); cur = ch; }
  }
  if (cur) lines.push(cur);
  return lines;
}
function fitText(text, maxW, maxH, start, min, serif, lhRatio) {
  const lh = lhRatio || 1.38;
  let size = Math.round(start);
  while (size > min) {
    const lines = wrapText(text, size, maxW, serif);
    const widest = Math.max.apply(null, lines.map(l => { ctx.font = font(size, serif); return ctx.measureText(l).width; }));
    if (lines.length * size * lh <= maxH && widest <= maxW) return { size: size, lines: lines };
    size -= 4;
  }
  return { size: min, lines: wrapText(text, min, maxW, serif) };
}

function fitSingleLine(text, maxW, maxH, start, min, serif) {
  // 数字必须一行：wrapText 会把「百分之四十七」在中间断成两行，
  // 而 fitText 的"放得下"是按折行后量的——不强制单行就会出现"判定说两行、画的时候一行溢出"（实测踩到）。
  let size = Math.round(start);
  while (size > min) {
    ctx.font = font(size, serif);
    if (ctx.measureText(String(text || "")).width <= maxW && size <= maxH) break;
    size -= 4;
  }
  return { size: size, lines: [String(text || "")] };
}

// 标题专用：既要塞进 maxLines 行，又不许出现"孤儿末行"。
// 为什么单独一个函数：wrapText 只按宽度贪心折行，"从门口到走廊尽头，再到楼下的车 / 库"
// 就会把最后一个「库」甩到第二行（9:16 实测就是这样），而 fitText 的判定只看
// "总高度放得下"，永远认为两行合法。规则：末行宽度不得小于最宽行的 35%；
// 缩到下限仍不达标，就按**宽度均分**手动切（两行等宽），而不是继续放任贪心折行。
function fitHead(text, maxW, maxLines, start, min, serif, lhRatio) {
  const s = String(text || "");
  function ok(lines, size) {
    if (lines.length > maxLines) return false;
    if (lines.length <= 1) return true;
    ctx.font = font(size, serif);
    const ws = lines.map(l => ctx.measureText(l).width);
    return ws[ws.length - 1] >= Math.max.apply(null, ws) * 0.35;
  }
  let size = Math.round(start);
  while (size > min) {
    const lines = wrapText(s, size, maxW, serif);
    // 行数上限已由 ok() 保证，"总高度放得下"自然成立（行数 × 字号固定比例）
    if (ok(lines, size)) return { size: size, lines: lines };
    size -= 4;
  }
  return { size: size, lines: balancedLines(s, size, maxW, serif, maxLines) };
}

function balancedLines(text, size, maxW, serif, maxLines) {
  const s = String(text || "");
  ctx.font = font(size, serif);
  const total = ctx.measureText(s).width;
  if (total <= maxW) return [s];
  const n = Math.max(2, Math.min(maxLines || 2, Math.ceil(total / maxW)));
  const per = total / n;
  const lines = []; let cur = "", acc = 0;
  for (const ch of s) {
    const w = ctx.measureText(ch).width;
    if (lines.length < n - 1 && acc + w > per * (lines.length + 1)) { lines.push(cur); cur = ""; }
    cur += ch; acc += w;
  }
  if (cur) lines.push(cur);
  return lines;
}

function linesOut(lines, size, x, y, color, lh, align) {
  ctx.fillStyle = color; ctx.textAlign = align || "left"; ctx.textBaseline = "top";
  lines.forEach((ln, i) => {
    ctx.fillText(ln, align === "center" ? x : x, y + i * size * lh);
  });
}

// ── 背景 ────────────────────────────────────────────────────────────────
// P84：插画背景。图不是在 JS 里压暗的——Python 侧已经用 talk_art.compose_base 合成好
// （缩放铺满、压暗去饱和、自下而上渐变），这里只负责"画上去"，两条通道背景逐像素同源。
// 就绪门：全部 Image 解码完才 resolve，渲染器在开跑之前 await 它。
// 为什么要门：图没解码完就截帧，前几帧会是纯色底，而静帧复用会把那张纯色帧复制一段——
// 成片开头一闪"黑屏"，看起来像渲染崩了。
const ART = (D.shots || []).map(s => s.art || "");
// P88：程序化氛围层的参数与"当前时间"。t 由 drawAt 每帧写入，atmo 只读它。
const SC = D.scene ? Object.assign({ t: 0 }, D.scene) : null;
const ART_IMG = [];
window.__artReady = (function () {
  const jobs = [];
  let ok = 0, fail = 0;
  ART.forEach((uri, i) => {
    if (!uri) { ART_IMG.push(null); return; }
    const im = new Image();
    ART_IMG.push(im);
    jobs.push(new Promise(res => {
      im.onload = () => { ok++; res(true); };
      im.onerror = () => { fail++; res(false); };
      im.src = uri;
    }));
  });
  const t0 = Date.now();
  return Promise.all(jobs).then(() => ({
    ok: ok, fail: fail, n: ART.filter(Boolean).length, wait_ms: Date.now() - t0
  }));
})();

function drawArt(im) {
  // 图已经是画幅尺寸（Python 侧按 size 合成过），所以直接铺满，不再算 cover。
  // 真出现尺寸不一致（换了 ar 但插画还是老比例），也按 cover 补一刀，不留黑边。
  const iw = im.naturalWidth || im.width, ih = im.naturalHeight || im.height;
  if (!iw || !ih) return false;
  if (iw === W && ih === H) { ctx.drawImage(im, 0, 0, W, H); return true; }
  const s = Math.max(W / iw, H / ih);
  const dw = iw * s, dh = ih * s;
  ctx.drawImage(im, (W - dw) / 2, (H - dh) / 2, dw, dh);
  return true;
}

function bg(S) {
  // 有插画：只画插画（不画网格——照片上叠一层线会变成"施工图贴照片"），
  // 但要补一层与纯色底同款的四周压暗，让边缘和 chrome 的层次一致。
  const im = S ? ART_IMG[(S.idx || 1) - 1] : null;
  if (im && im.complete && im.naturalWidth && drawArt(im)) {
    const g0 = ctx.createRadialGradient(W * 0.5, H * 0.42, Math.min(W, H) * 0.18,
                                        W * 0.5, H * 0.5, Math.max(W, H) * 0.68);
    g0.addColorStop(0, "rgba(0,0,0,0)"); g0.addColorStop(1, "rgba(0,0,0,0.38)");
    ctx.fillStyle = g0; ctx.fillRect(0, 0, W, H);
    return;
  }
  ctx.fillStyle = C.bg; ctx.fillRect(0, 0, W, H);
  // P88：程序化氛围层。放在网格之前、暗角之前——它替代的是"一片死平的底色"，
  // 不替代网格（网格是版式的一部分，氛围是底色的一部分）。
  atmo(SC ? SC.t : 0);
  const grid = Math.max(60, Math.round(W / 24));
  ctx.strokeStyle = rgba(C.panel, 0.55); ctx.lineWidth = 1;
  ctx.beginPath();
  for (let x = 0; x <= W; x += grid) { ctx.moveTo(x + 0.5, 0); ctx.lineTo(x + 0.5, H); }
  for (let y = 0; y <= H; y += grid) { ctx.moveTo(0, y + 0.5); ctx.lineTo(W, y + 0.5); }
  ctx.stroke();
  const g = ctx.createRadialGradient(W * 0.5, H * 0.42, Math.min(W, H) * 0.15,
                                     W * 0.5, H * 0.5, Math.max(W, H) * 0.72);
  // P88：暗角值改由配方给（缺省仍 0.55）。以前写死 0.55，米白底那套被压成灰纸 ——
  // 亮底和暗底对同样的黑不是同一个观感，配一个数就必然有一套是错的。
  const vg = (SC && SC.recipe && SC.recipe.vignette != null) ? SC.recipe.vignette : 0.55;
  g.addColorStop(0, rgba(C.bg, 0)); g.addColorStop(1, "rgba(0,0,0," + vg + ")");
  ctx.fillStyle = g; ctx.fillRect(0, 0, W, H);
}

// ── 程序化氛围层（P88）────────────────────────────────────────────────────
// 零模型、零素材：光斑（缓慢漂移）+ 颗粒 + 扫描线。所有随机都带种子——
// 同一 t 两次渲必须一模一样，否则 P52 的静帧复用会失效、P86 的 dHash 查重会误判。
//
// 为什么要"量化时间"：光斑连续移动会让每一帧都不同，静帧复用直接失效
// （实测会从省 80% 帧变成每帧真渲）。所以画面按 SC.quant 秒一格跳：
// 0.5s 一格时复用率仍在九成以上，肉眼看到的还是"缓慢呼吸"。
function mulberry32(a) {
  return function () {
    a |= 0; a = (a + 0x6D2B79F5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
function hash2(i, j, s) {
  let h = Math.imul(i | 0, 374761393) ^ Math.imul(j | 0, 668265263) ^ Math.imul(s | 0, 2246822519);
  h = Math.imul(h ^ (h >>> 13), 1274126177);
  return ((h ^ (h >>> 16)) >>> 0) / 4294967296;
}
function vnoise(x, y, s) {
  const xi = Math.floor(x), yi = Math.floor(y), xf = x - xi, yf = y - yi;
  const u = xf * xf * (3 - 2 * xf), v = yf * yf * (3 - 2 * yf);
  const a = hash2(xi, yi, s), b = hash2(xi + 1, yi, s);
  const c = hash2(xi, yi + 1, s), d = hash2(xi + 1, yi + 1, s);
  return (a * (1 - u) + b * u) * (1 - v) + (c * (1 - u) + d * u) * v;
}
function fbm(x, y, s) {
  let v = 0, amp = 0.5, fx = x, fy = y;
  for (let o = 0; o < 3; o++) {
    v += amp * vnoise(fx, fy, s + o * 17);
    fx *= 2; fy *= 2; amp *= 0.5;
  }
  return v;
}
// 性能：光斑画在 1/4 分辨率的离屏画布上，按"跳格"缓存，整帧只做一次放大 drawImage；
// 扫描线用一条"一格高"的图案铺一次。第一版是每帧在原尺寸画两个全屏渐变 + 几百条
// fillRect，实测单帧 173ms → 284ms（+111ms/帧），127s 的片子要多烧两三分钟。
// 氛围层是低频的，缩到 1/4 再放大肉眼看不出，代价降到几毫秒。
let GRAIN = null, GLOW_CV = null, GLOW_KEY = null, SCAN_PAT = null;
function glowLayer(cell, t) {
  const cw = Math.max(64, W >> 2), ch = Math.max(64, H >> 2);
  if (!GLOW_CV) {
    GLOW_CV = document.createElement("canvas");
    GLOW_CV.width = cw; GLOW_CV.height = ch;
  }
  if (GLOW_KEY === cell) return GLOW_CV;
  const g2 = GLOW_CV.getContext("2d");
  g2.clearRect(0, 0, cw, ch);
  const r = SC.recipe || {};
  const st = Number(SC.strength == null ? 0.6 : SC.strength);
  const glow = (r.glow == null ? 0.55 : r.glow) * st;
  for (let k = 0; k < 2; k++) {
    const nx = fbm(t * 0.10 + k * 3.7, k * 1.3, SC.seed);
    const ny = fbm(k * 2.1, t * 0.09 + k * 5.1, SC.seed + 5);
    const cx = cw * (0.18 + 0.64 * nx);
    const cy = ch * (0.16 + 0.58 * ny);
    const rad = Math.min(cw, ch) * (0.46 + 0.16 * k);
    const a = 0.15 * glow;
    const g = g2.createRadialGradient(cx, cy, rad * 0.04, cx, cy, rad);
    g.addColorStop(0, rgba(C.accent, a));
    g.addColorStop(0.55, rgba(C.accent, a * 0.32));
    g.addColorStop(1, rgba(C.accent, 0));
    g2.fillStyle = g;
    g2.fillRect(0, 0, cw, ch);
  }
  GLOW_KEY = cell;
  return GLOW_CV;
}
function scanPattern(period, alpha) {
  if (SCAN_PAT && SCAN_PAT.period === period && SCAN_PAT.alpha === alpha) return SCAN_PAT.pat;
  const c2 = document.createElement("canvas");
  c2.width = Math.max(8, W); c2.height = period;
  const g2 = c2.getContext("2d");
  g2.fillStyle = "rgba(255,255,255," + alpha + ")";
  g2.fillRect(0, 0, c2.width, 1);
  SCAN_PAT = { period: period, alpha: alpha, pat: ctx.createPattern(c2, "repeat") };
  return SCAN_PAT.pat;
}
function grainTile() {
  if (GRAIN) return GRAIN;
  const n = 160, c2 = document.createElement("canvas");
  c2.width = n; c2.height = n;
  const g2 = c2.getContext("2d");
  const im = g2.createImageData(n, n);
  const rnd = mulberry32(((SC && SC.seed) || 7) * 7919 + 13);
  for (let i = 0; i < n * n; i++) {
    const v = 128 + Math.round((rnd() - 0.5) * 128);
    im.data[i * 4] = v; im.data[i * 4 + 1] = v; im.data[i * 4 + 2] = v;
    im.data[i * 4 + 3] = 255;
  }
  g2.putImageData(im, 0, 0);
  GRAIN = c2;
  return c2;
}
function atmo(t0) {
  if (!SC || SC.on === false) return;
  const st = Number(SC.strength == null ? 0.6 : SC.strength);
  if (!(st > 0)) return;
  const r = SC.recipe || {};
  const q = Math.max(0.05, Number(SC.quant == null ? 0.5 : SC.quant));
  const t = Math.floor(Number(t0 || 0) / q) * q;
  const cell = Math.round(t / q);
  if ((r.glow == null ? 0.55 : r.glow) * st > 0.01) {
    ctx.drawImage(glowLayer(cell, t), 0, 0, W, H);
  }
  const scan = (r.scan == null ? 0.22 : r.scan) * st;
  if (scan > 0.01) {
    const period = Math.max(3, Math.round(H * 0.0035));
    const pat = scanPattern(period, (0.012 * scan).toFixed(4));
    if (pat) {
      const off = Math.round((t * 60) % period);
      ctx.save();
      ctx.translate(0, off - period);
      ctx.fillStyle = pat;
      ctx.fillRect(0, 0, W, H + period);
      ctx.restore();
    }
  }
  const dust = (r.dust == null ? 0.35 : r.dust) * st;
  if (dust > 0.01) {
    const tile = grainTile(), n = tile.width;
    const pat = ctx.createPattern(tile, "repeat");
    if (pat) {
      const ox = Math.round(hash2(Math.round(t * 8), 1, SC.seed) * n);
      const oy = Math.round(hash2(Math.round(t * 8), 2, SC.seed) * n);
      ctx.save();
      // 颗粒用普通叠（source-over）。第一版用 overlay 想更"胶片"，但 overlay 是全屏
      // 混合模式，1080p 上一次就吃掉几十毫秒 —— 颗粒本来就压到 3% 不透明度，
      // 换成普通叠肉眼看不出差别，单价直接下来。
      ctx.globalAlpha = 0.03 * dust;
      ctx.translate(-ox, -oy);
      ctx.fillStyle = pat;
      ctx.fillRect(0, 0, W + n, H + n);
      ctx.restore();
    }
  }
}

// ── 图板注册表 ──────────────────────────────────────────────────────────
// 一个新图板 = scenes/boards 里加一个文件 + scenes/manifest.json 里加一行，不动 Python。
const SCENE = {
  boards: {},
  register: function (id, fn) { SCENE.boards[id] = fn; },
  has: function (id) { return Object.prototype.hasOwnProperty.call(SCENE.boards, id); },
  // 没注册的板型一律退回论点板，绝不白屏（漏挂文件时损失的是版式，不是整条片子）
  fn: function (id) { return SCENE.boards[id] || SCENE.boards["claim-board"]; }
};

// 大字块：钩子板与论点板共用一套排版，hook 只是更大 + 下划线更长
function textBlock(S, p, hook) {
  const on = hook || S.board === "hook-title";
  const start = W * (on ? 0.062 : 0.046) * K;
  const f = fitText(S.text, W - 2 * PAD, H * 0.44, start, 34 * Math.sqrt(K), false, 1.38);
  const rise = (1 - easeOut(p * 2.6)) * 34;
  const y0 = H * VY;
  linesOut(f.lines, f.size, PAD, y0 + rise, C.fg, 1.38);
  const lw = (W * (on ? 0.13 : 0.10)) * easeOut(p * 2.2);
  const y = y0 + rise + f.lines.length * f.size * 1.38 + f.size * 0.42;
  ctx.fillStyle = C.accent; ctx.fillRect(PAD, y, lw, Math.max(3, W * 0.0022));
}

// 面板内多行文字：块居中（面板很高时从顶边起画会空出一大截）
function panelBoxWords(text, box, color) {
  const f = fitText(text, box.w - PAD * 0.9, box.h - PAD * 0.9, W * 0.034 * K, 26, false, 1.4);
  const lines = f.lines.slice(0, 4);
  const blockH = lines.length * f.size * 1.4;
  const y = box.y + Math.max(PAD * 0.45, (box.h - blockH) / 2) + f.size * 0.12;
  linesOut(lines, f.size, box.x + PAD * 0.45, y, color, 1.4);
}

// ── 常驻 UI（镜号 / 时间码 / 进度）────────────────────────────────────────
function chrome(t, S) {
  ctx.save();
  ctx.textBaseline = "top";
  ctx.font = font(Math.max(16, W * 0.016), false, "600");
  ctx.fillStyle = C.accent; ctx.textAlign = "left";
  const kick = (S ? (S.label || "") + "  ·  " : "") + pad2(S ? S.idx : 1) + " / " + pad2(D.n);
  ctx.fillText(kick, PAD, PAD);
  ctx.fillRect(PAD, PAD + Math.max(22, W * 0.022), Math.max(48, W * 0.055), Math.max(2, W * 0.0018));
  ctx.textAlign = "right"; ctx.fillStyle = C.dim;
  ctx.font = font(Math.max(16, W * 0.014), false, "400");
  ctx.fillText(tc(t) + "  /  " + tc(D.total), W - PAD, PAD);
  ctx.restore();
  // P54：底部 4px 进度条可以从画布里摘出去，交给合成阶段画（ffmpeg drawbox 能按 t 求
  // 宽度，逐帧平滑且零额外成本）。摘掉它的理由很实在：这条线每帧都在动，而逐帧复用的
  // 指纹看不见 4px 高的一条线——P52 因此把进度条冻住过 4 秒。画布里只留"按秒跳"的时间码。
  if (HUD_BAR) {
    ctx.fillStyle = rgba(C.rule, 0.85);
    ctx.fillRect(0, H - HUD_BAR_H, W, HUD_BAR_H);
    ctx.fillStyle = C.accent;
    ctx.fillRect(0, H - HUD_BAR_H, W * clamp(t / Math.max(0.1, D.total), 0, 1), HUD_BAR_H);
  }
}

// ── 逐帧入口 ────────────────────────────────────────────────────────────
function shotIndexAt(t) {
  const n = D.shots.length;
  if (!n) return -1;
  for (let i = 0; i < n; i++) if (t < D.shots[i].t1) return i;
  return n - 1;
}

function drawShot(S, t, alpha) {
  const p = clamp((t - S.t0) / Math.max(0.05, S.dur), 0, 1);
  ctx.save();
  ctx.globalAlpha = alpha;
  SCENE.fn(S.board)(S, p, t);
  ctx.restore();
}

function drawAt(t) {
  // P84：先算这一镜，再画背景 —— 背景现在是"每镜一张插画"，顺序反过来就会永远画错一张
  // （第一镜贴第二镜的图，或者干脆一直画第一张）。
  const i = shotIndexAt(t);
  const S = i < 0 ? null : D.shots[i];
  if (SC) SC.t = t;                 // P88：氛围层按这一帧的时间算光斑位置
  bg(S);
  if (i < 0) { chrome(t, null); return; }
  // 转场只用"新镜淡入"，不叠上一镜：两张不同位置的大字溶解会互相咬字（实测糊成一坨），
  // 而"硬切 + 0.22s 淡入"在字幕仍在走的情况下读起来是干净的。
  const into = clamp((t - S.t0) / XFADE, 0, 1);
  drawShot(S, t, into < 1 ? into : 1);
  chrome(t, S);
}

// 注意：这里不调用 drawAt(0)。各图板是在内核之后才注册的，
// 若在这里就画第一帧，SCENE.boards 还是空的（而且一次异常会让后面的 register 全部不执行）。
// 首帧与 window.drawAt 都放到 boot.js —— 它永远最后加载。

