/* codev.js — 代码视频（支路 codev）的逐帧渲染内核（P89）
 *
 * 约定：页面暴露 `window.drawAt(t)`，t 是**入参**不是动画进度。
 * 同一个 t 永远画同一张图 —— 这是静帧复用、逐帧可复现、以及"重渲一镜只重渲这一段"
 * 三件事的前提。和 scenes/core.js（口播图板）同一个思路，但**不共用文件**：
 * 那边是"一句话一块板"，这边是"一镜一个镜头语言"，硬塞进一个 drawAt 只会让两边都难改。
 *
 * 数据：window.D 由 scripts/codev_render.py 内联注入（就是 C1 产出的 edit.json）。
 *   D = {w,h,fps,total_sec,title,style,w2,shots:[{type,dur,t0,t1,...}]}
 *
 * 一帧的层次（自下而上）：
 *   1. 底：竖向渐变 + 细网格 + 一团缓慢漂移的光斑（值噪声，种子固定）
 *   2. 上一镜（只在交叉溶解的那 0.25s 里画，且只画内容，不重画底）
 *   3. 本镜内容
 *   4. 常驻 HUD：左上角"第几镜 / 共几镜"、右上角时间码、底部进度条、暗角、极淡颗粒
 */
(function () {
  const D = window.D || { shots: [], w: 1080, h: 1920, fps: 30, total_sec: 0 };
  const W = D.w, H = D.h, FPS = D.fps || 30;
  const S = D.style || {};
  const cv = document.getElementById('c');
  const g = cv.getContext('2d');
  const F_SANS = '"Microsoft YaHei","PingFang SC","Hiragino Sans GB",sans-serif';
  const F_SERIF = '"Songti SC","STSong","SimSun",serif';
  const M = Math.round(Math.min(W, H) * 0.085);          // 统一页边距
  // P112：安全区表。横竖两档分开写，以后模板只该引用这张表，不再各自写裸数字。
  // P113：竖屏底边真的切了——从「四边都是短边 8.5%」改成「底边 = 短边 20%」。
  // 1080 短边下是 216（explainer-video 那套写的是 220）；差 4px 是"按比例算"的结果，
  // 换成 720 宽→144、1440 宽→288，比写死 220 更适配别的竖屏画幅。
  // 为什么切：手机底部有 home indicator、播放器控件、字幕轨，三样都在最底那 200px 上下，
  // 原来底边只留 92px，标题与进度条都在那个带子里，等于"给屏幕 UI 留位置"这件事从来没做。
  const SAFE = (H > W)
    ? { side: M, top: M, bottom: Math.round(Math.min(W, H) * 0.20), kind: 'portrait',
        note: '竖屏：底边 短边20%（1080→216），给进度条与字幕让位' }
    : { side: M, top: M, bottom: M, kind: 'landscape',
        note: '横屏：四边同宽，进度条贴底 3.5‰' };
  const TRANS = D.transition || 0.25;

  // ── 稳定伪随机 + 值噪声（光斑要"缓"，哈希型 rnd 画出来是碎玻璃）──────────
  function mulberry32(a) {
    return function () {
      a |= 0; a = a + 0x6D2B79F5 | 0;
      let t = Math.imul(a ^ a >>> 15, 1 | a);
      t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t;
      return ((t ^ t >>> 14) >>> 0) / 4294967296;
    };
  }
  function hash2(x, y, s) {
    let h = x * 374761393 + y * 668265263 + s * 2147483647;
    h = (h ^ (h >>> 13)) * 1274126177;
    return ((h ^ (h >>> 16)) >>> 0) / 4294967296;
  }
  function vnoise(x, y, s) {
    const xi = Math.floor(x), yi = Math.floor(y);
    const xf = x - xi, yf = y - yi;
    const u = xf * xf * (3 - 2 * xf), v = yf * yf * (3 - 2 * yf);
    const a = hash2(xi, yi, s), b = hash2(xi + 1, yi, s);
    const c = hash2(xi, yi + 1, s), d = hash2(xi + 1, yi + 1, s);
    return (a * (1 - u) + b * u) * (1 - v) + (c * (1 - u) + d * u) * v;
  }
  const SEED = D.seed == null ? 11 : D.seed;
  const QUANT = D.quant || 0.5;      // 光斑按跳格变：0.5s 一张，别让每帧都不同
  const glowCv = document.createElement('canvas');
  const glowG = glowCv.getContext('2d');
  let glowKey = null;
  const GLOW_DIV = 4;

  function buildGlow(cell) {
    // 1/4 分辨率画光斑，整帧只放大一次：全尺寸两团全屏渐变在 1080p 太贵
    const w = Math.max(8, Math.round(W / GLOW_DIV));
    const h = Math.max(8, Math.round(H / GLOW_DIV));
    if (glowCv.width !== w || glowCv.height !== h) { glowCv.width = w; glowCv.height = h; }
    glowG.clearRect(0, 0, w, h);
    const r = mulberry32(SEED * 7919 + 13);
    for (let k = 0; k < 2; k++) {
      const cx = (0.22 + 0.56 * r()) * w;
      const cy = (0.18 + 0.5 * r()) * h;
      const rad = (0.30 + 0.28 * r()) * Math.min(w, h) * 1.5;
      const col = k === 0 ? (S.glow || 'rgba(95,211,154,0.16)')
                          : 'rgba(224,166,58,0.10)';
      const grd = glowG.createRadialGradient(cx, cy, 0, cx, cy, rad);
      grd.addColorStop(0, col); grd.addColorStop(1, 'rgba(0,0,0,0)');
      glowG.fillStyle = grd;
      glowG.fillRect(0, 0, w, h);
    }
    // 用值噪声揉一遍，避免"两个标准圆"的塑料感
    try {
      const img = glowG.getImageData(0, 0, w, h);
      const px = img.data;
      for (let y = 0; y < h; y += 2) {
        for (let x = 0; x < w; x += 2) {
          const n = vnoise(x / 26, y / 26 + cell * 0.35, SEED) * 0.75
                  + vnoise(x / 9, y / 9, SEED + 3) * 0.25;
          const f = 0.55 + 0.75 * n;
          for (let dy = 0; dy < 2; dy++) {
            for (let dx = 0; dx < 2; dx++) {
              const o = ((y + dy) * w + (x + dx)) * 4;
              px[o + 3] = Math.min(255, px[o + 3] * f);
            }
          }
        }
      }
      glowG.putImageData(img, 0, 0);
    } catch (e) { /* 取不到像素就退化成不揉噪声，不影响出片 */ }
    glowKey = cell;
  }

  let grain = null;
  function grainTile() {
    if (grain) return grain;
    const n = 160;
    const c = document.createElement('canvas');
    c.width = n; c.height = n;
    const gg = c.getContext('2d');
    const img = gg.createImageData(n, n);
    const r = mulberry32(SEED * 131 + 7);
    for (let i = 0; i < n * n; i++) {
      const v = 128 + (r() - 0.5) * 90;
      img.data[i * 4] = img.data[i * 4 + 1] = img.data[i * 4 + 2] = v;
      img.data[i * 4 + 3] = 255;
    }
    gg.putImageData(img, 0, 0);
    grain = c;
    return c;
  }
  let grainPat = null;

  function easeOut(k) { k = Math.min(1, Math.max(0, k)); return 1 - Math.pow(1 - k, 3); }
  function easeInOut(k) {
    k = Math.min(1, Math.max(0, k));
    return k < 0.5 ? 2 * k * k : 1 - Math.pow(-2 * k + 2, 2) / 2;
  }

  // ── 底 ────────────────────────────────────────────────────────────────
  function drawBase(t) {
    const bg = g.createLinearGradient(0, 0, 0, H);
    bg.addColorStop(0, S.bg || '#0b1015');
    bg.addColorStop(1, S.bg2 || '#070a0e');
    g.fillStyle = bg; g.fillRect(0, 0, W, H);

    const cell = Math.floor(t / QUANT);
    if (glowKey !== cell) buildGlow(cell);
    g.globalAlpha = 0.95;
    // 光斑不许"钉死"：按 t 给它一点缓慢漂移。0.5s 一张的跳格图 + 连续位移，
    // 既没让每帧重建 1/4 分辨率的光斑，又让相邻帧不会像素全等
    // （全等就会被逐帧器的静帧复用吞掉，成片里看起来是"定住不动"）。
    const dx = Math.sin(t * 0.37) * W * 0.014;
    const dy = Math.cos(t * 0.29) * H * 0.011;
    g.drawImage(glowCv, dx, dy, W, H);
    g.globalAlpha = 1;

    g.strokeStyle = S.grid || 'rgba(255,255,255,0.035)';
    g.lineWidth = 1;
    const step = Math.round(W / 14);
    g.beginPath();
    for (let x = step; x < W; x += step) { g.moveTo(x, 0); g.lineTo(x, H); }
    for (let y = step; y < H; y += step) { g.moveTo(0, y); g.lineTo(W, y); }
    g.stroke();
  }

  // ── 版心：所有镜头都在这个竖条里"居中"，不是贴 0.24H ──────────────────
  // 竖屏 1080×1920 的毛病一眼就看出来：内容全挤在上半页，下半页空一片。
  // 所以每镜先把块高算出来，再整体居中到安全区（HUD 之下、进度条之上）。
  const PAD_T = Math.round(H * 0.055) + Math.round(H * 0.045);
  // P113：底边不再写 H*0.085，改跟安全区走——两处各写一个数就是两处会走岔，
  // "内容不压条"这件事必须由同一个数保证。
  const PAD_B = SAFE.bottom;
  // 进度条的位置也由安全区算：竖屏切到 216 之后条必须一起上移，
  // 否则"给手机底部 UI 让位"只让了文字、没让条。
  const HUD_Y = (SAFE.kind === 'portrait')
    ? H - SAFE.bottom + Math.round(H * 0.006)
    : H - Math.round(M * 0.62);
  // P114：条高单独提出来做常量。以前 0.0035 这个数在 drawHud 和 __geom 各写一遍，
  // 一旦只改一处，页面上报的"条高"就和画出来的不是一回事。
  // 7px → 10px（1920 高）：条越厚，编码后右端那 1–2 列的过渡像素越稳，面积法量宽越准。
  // P116：多一个"按短边"的口径。按高算在超宽画幅（21:9 这种）上会算出一条相对很细的条，
  // 而竖屏那条"10px"的口径本来就是按 1080 宽定的——竖屏的短边就是宽。
  // 所以 side 模式的系数单列（9:16 的 1080 短边要仍得 10px → 0.00926），
  // 两种口径都能跑，哪个更稳由试片实测说了算，不在这里拍脑袋。
  // P117：`auto` 也认（正常路径上 codev_plan.build 已经把它落成 h/side，
  // 这里兜住"别的入口手写了一份 edit"的情况：比例 ≥ 2.2:1 就走短边，与 Python 同一把尺子）。
  const HUD_H_MODE = (D.hud_h_mode === 'side') ? 'side'
    : (D.hud_h_mode === 'auto' ? ((W / H) >= 2.2 ? 'side' : 'h') : 'h');
  const HUD_H = Math.max(4, Math.round(
    (HUD_H_MODE === 'side' ? Math.min(W, H) : H)
    * (HUD_H_MODE === 'side' ? 0.00926 : 0.0052)));
  const GCY = (PAD_T + (H - PAD_B)) / 2;
  // 压条自检的累计器：任何一个内容块的实际底边越过条顶，就在这里记一笔。
  // 不给它加在每一处绘制里——所有内容块都经过 vAnchor，一处就够。
  const OVER = { n: 0, worst: 0, first_t: null };
  function vAnchor(blockH) {
    const y = GCY - blockH / 2;
    const r = Math.max(PAD_T, Math.min(y, H - PAD_B - blockH));
    const bot = r + blockH;
    if (bot > HUD_Y) {
      OVER.n += 1;
      OVER.worst = Math.max(OVER.worst, Math.round(bot - HUD_Y));
      if (OVER.first_t === null) OVER.first_t = Math.round((window.__t || 0) * 100) / 100;
    }
    return r;
  }
  // 给逐帧器取一次几何（渲完整段后打一行 GEOM 落账）：
  // 条顶、内容可用底边、边距、安全区，四个数各是谁算出来的都写清楚。
  window.__geom = function () {
    return {
      w: W, h: H, kind: SAFE.kind,
      margin: M, safe_top: SAFE.top, safe_bottom: SAFE.bottom,
      pad_top: PAD_T, pad_bottom: PAD_B,
      hud_y: HUD_Y, hud_h: HUD_H,
      hud_h_mode: HUD_H_MODE,
      nosplit_n: (window.__nosplit || {}).n || 0,
      nosplit_added: (window.__nosplit || {}).added || [],
      // P117：这一片被"不收"掉了几个词（数量进账，名单在 __nosplit 里）
      nosplit_blocked_n: ((window.__nosplit || {}).blocked || []).length,
      content_bottom: H - PAD_B,
      overlap_n: OVER.n, overlap_worst: OVER.worst, overlap_first_t: OVER.first_t,
      note: SAFE.note,
    };
  };

  // ── 六种镜头内容 ──────────────────────────────────────────────────────
  // 避头尾：这些字符不许顶在行首（中文排版的老规矩，也是"改长之后看起来像出错"的
  // 最常见来源——一行以"，"开头，人第一眼以为是断句坏了）
  const NO_HEAD = '，。、；：！？）」』”’,.!?;:)]}…';
  // P95：反过来的那一半也不许——左括号/前引号不许挂在行末。P95 真机的第一张
  // 并排图上就出现了"（"孤零零卡在行尾、"第二版）"另起一行，看起来像括号没配对。
  const NO_TAIL = '（「『“‘《([{';
  // P115：双字词不许被折行劈开。标点表管的是"符号顶行首"，管不住「能 / 跑」这类断词——
  // 一个词被分到两行，读起来像把句子锯了一下。做法是在折行那一刻检查
  // 「上一行末字 + 本行首字」是否成词（`tail + ch`），成词就把上一行末字一起带下去。
  // 为什么用词表而不是"虚词单字表"：中文里"也""就""都"单独作行首完全正常
  // （"我不知道。也能理解。"），把它们一律赶下行首会改坏本来没问题的断行。
  // 只收高频双字词，误带的代价只是某一行短一个字。
  const NO_SPLIT_BASE = '|能跑|好了|行了|坏了|写了|做了|说了|看了|走了|对了|是的|可是|但是|'
    + '就是|还是|不是|没有|可以|需要|应该|因为|所以|如果|然后|一个|这个|那个|'
    + '我们|你们|他们|问题|时候|这样|那样|东西|地方|镜头|片子|表格|时间|事情|'
    + '方法|结果|原因|样子|意思|部分|全部|不能|不会|不要|不用|一样|已经|正在|';

  // P116：通用表之外，再按这一片自己的字补词。
  // 通用表是手写的常见词，可每一片都有自己的高频词——人名、术语、"续渲""卡点"
  // 这类本片反复出现的词，手写表永远收不全。这里扫本片全部镜头文字，统计相邻两字
  // 出现的次数，出现 2 次以上、且两个字都不是虚词/标点/数字的，收进本片词表。
  // 为什么卡"出现≥2 次"：只出现一次的相邻两字多半是跨词切出来的（"的时""在表"），
  // 反复出现才说明它在这片里是一个词。误收的代价是某一行短一个字，不会丢字。
  const NO_SPLIT_ADD = (function () {
    const VIRT = '的了着过是在有和与也就都又很最这那其之所以并更把被让给对从到跟同';
    // P117：这一片被"不收"掉的词（片本地 nosplit_block.json，由页面写）。
    // 自动补词是"猜"，猜错了得能退回来——退回来的办法就是这里跳过它。
    const BLOCK = (Array.isArray(D.nosplit_block) ? D.nosplit_block : [])
      .map((s) => String(s || '')).filter(Boolean);
    const seen = {};
    const texts = [];
    (D.shots || []).forEach((sh) => {
      ['title', 'sub', 'kicker', 'label', 'cap', 'unit', 'say', 'text', 'note']
        .forEach((k) => {
          if (sh && typeof sh[k] === 'string' && sh[k]) texts.push(sh[k]);
        });
      if (sh && Array.isArray(sh.items)) {
        sh.items.forEach((it) => {
          if (it && typeof it.label === 'string') texts.push(it.label);
          if (it && typeof it.cap === 'string') texts.push(it.cap);
        });
      }
    });
    texts.forEach((s) => {
      const t = String(s).replace(/[\s\p{P}\p{S}\dA-Za-z]/gu, '');
      for (let i = 0; i < t.length - 1; i++) {
        const two = t.slice(i, i + 2);
        if (VIRT.indexOf(two[0]) >= 0 || VIRT.indexOf(two[1]) >= 0) continue;
        seen[two] = (seen[two] || 0) + 1;
      }
    });
    const add = Object.keys(seen).filter((k) => seen[k] >= 2
      && NO_SPLIT_BASE.indexOf('|' + k + '|') < 0
      && BLOCK.indexOf(k) < 0).sort();
    return add.length ? '|' + add.slice(0, 60).join('|') + '|' : '';
  })();
  const NO_SPLIT = NO_SPLIT_BASE + NO_SPLIT_ADD;
  // 落到 window 上，让逐帧器把"这一片补了哪几个词"写进账——补词改了断行，
  // 出了问题得能一眼看出是自动补的那几个词干的。
  window.__nosplit = {
    n: NO_SPLIT_ADD ? NO_SPLIT_ADD.split('|').filter(Boolean).length : 0,
    added: NO_SPLIT_ADD ? NO_SPLIT_ADD.split('|').filter(Boolean) : [],
    blocked: (Array.isArray(D.nosplit_block) ? D.nosplit_block : [])
      .map((s) => String(s || '')).filter(Boolean),
  };

  function textLines(text, font, maxW) {
    g.font = font;
    const out = [];
    let cur = '';
    for (const ch of String(text || '')) {
      if (g.measureText(cur + ch).width > maxW && cur) {
        const tail = cur.slice(-1);
        if (cur.length > 1
            && (NO_HEAD.indexOf(ch) >= 0 || NO_TAIL.indexOf(tail) >= 0)) {
          out.push(cur.slice(0, -1));      // 把上一行最后一个字带下去陪它
          cur = tail + ch;
        } else if (cur.length > 2 && NO_SPLIT.indexOf('|' + tail + ch + '|') >= 0) {
          // P115：这一折会把一个双字词劈成两行（"…的表能 / 跑"）——把末字带下去，
          // 让词整块落在下一行。只在上一行还够长时才带（带完至少剩 2 字）。
          out.push(cur.slice(0, -1));
          cur = tail + ch;
        } else {
          out.push(cur);
          cur = ch;
        }
      } else cur += ch;
    }
    if (cur) out.push(cur);
    // P114：孤字。折完之后末行只剩一个汉字（真机上是"表写坏了也能 / 跑"），
    // 读起来像掉了一个字——其实是折行位置差半个字，末行被挤出一个字。
    // 把上一行最后一个字带下来陪它（末行变两个字），只要上一行还剩得下一个字以上。
    // 只挪一个字而不是两个：中文没有空格分词，挪多了会在上一行造出新的孤立标点。
    if (out.length >= 2) {
      const li = out.length - 1;
      const ln = out[li];
      const pv = out[li - 1];
      if (ln.length === 1 && pv.length > 1) {
        out[li] = pv.slice(-1) + ln;
        out[li - 1] = pv.slice(0, -1);
      }
    }
    // P115 记一笔：这里**不做**"末行两个字、首字是词尾就再挪一次"的事后修补。
    // 试过，会被连锁咬住——带下来一个字，上一行可能变成孤字，又得往回搬。
    // 劈词在折行的当口（上面那处 NO_SPLIT 判定）就已经解决了，事后再补只会越补越乱。
    return out;
  }

  // 超过 maxLines 就在最后一行加省略号——不是把字切掉留半行
  function fitLines(text, font, maxW, maxLines) {
    const ls = textLines(text, font, maxW);
    if (!maxLines || ls.length <= maxLines) return ls;
    const keep = ls.slice(0, maxLines);
    let last = keep[maxLines - 1];
    while (last.length && g.measureText(last + '…').width > maxW) last = last.slice(0, -1);
    keep[maxLines - 1] = last + '…';
    return keep;
  }

  // 标题行也要能吃住"改长"（P94：门上的表能就地改文字，改长了就得自己缩、自己折）。
  // 顺序是「先缩字号 → 再折两行 → 最后才省略」：缩到 0.74 倍还放不下，说明这一句
  // 已经不适合当一行标题了，折行比继续缩更可读。返回的行高由调用方拿去算块高，
  // 否则标题一折行就会把下面的柱/折线顶出安全区。
  function fitHead(text, fs, maxW, maxLines) {
    const s = String(text || '');
    const tries = [1, 0.86, 0.74];
    for (let i = 0; i < tries.length; i++) {
      const f = Math.max(18, Math.round(fs * tries[i]));
      g.font = '600 ' + f + 'px ' + F_SANS;
      if (g.measureText(s).width <= maxW) {
        return { lines: [s], fs: f, lh: Math.round(f * 1.3) };
      }
    }
    const f = Math.max(18, Math.round(fs * 0.74));
    const font = '600 ' + f + 'px ' + F_SANS;
    g.font = font;
    return { lines: fitLines(s, font, maxW, maxLines || 2), fs: f,
             lh: Math.round(f * 1.3) };
  }

  function drawTitleShot(sh, lt) {
    const e = easeOut((lt - 0.10) / 0.55);
    const kfs = Math.round(W * 0.024);
    const fs = Math.round(Math.min(W * 0.125, H * 0.085));
    const sfs = Math.round(Math.min(W * 0.040, H * 0.024));
    const tl = fitLines(sh.title, '700 ' + fs + 'px ' + F_SERIF, W - 2 * M, 3);
    const sl = sh.sub ? fitLines(sh.sub, '400 ' + sfs + 'px ' + F_SANS, W - 2 * M, 3) : [];
    const kH = sh.kicker ? Math.round(kfs * 2.0) : 0;
    const lh = fs * 1.22;
    const uGap = Math.round(H * 0.020);
    const uH = Math.max(3, Math.round(H * 0.0022));
    const sGap = Math.round(H * 0.022);
    const slh = Math.round(sfs * 1.44);
    const blockH = kH + tl.length * lh + uGap + uH + (sl.length ? sGap + sl.length * slh : 0);
    let y = vAnchor(blockH);

    // 题头压在块首（以前画在 M,H*0.055 正好被 HUD 的「CODEV · 01/06」盖住）
    if (sh.kicker) {
      g.globalAlpha = easeOut(lt / 0.4);
      g.fillStyle = S.accent || '#5fd39a';
      g.font = '600 ' + kfs + 'px ' + F_SANS;
      g.textAlign = 'left'; g.textBaseline = 'top';
      g.fillText(sh.kicker, M, y + Math.round(kfs * 0.5));
      g.globalAlpha = 1;
      y += kH;
    }
    g.globalAlpha = e;
    g.save();
    g.translate(0, (1 - e) * H * 0.02);
    g.fillStyle = S.fg || '#eaf1f8';
    g.font = '700 ' + fs + 'px ' + F_SERIF;
    g.textAlign = 'left'; g.textBaseline = 'top';
    tl.forEach((ln, i) => g.fillText(ln, M, y + i * lh));
    g.restore();
    // 下划线跟着入场生长
    const ly = y + tl.length * lh + uGap;
    g.fillStyle = S.accent || '#5fd39a';
    g.fillRect(M, ly, Math.round(W * 0.28 * e), uH);
    if (sl.length) {
      g.globalAlpha = easeOut((lt - 0.55) / 0.5);
      g.fillStyle = S.dim || '#8b98a5';
      g.font = '400 ' + sfs + 'px ' + F_SANS;
      sl.forEach((ln, i) => g.fillText(ln, M, ly + uH + sGap + i * slh));
    }
    g.globalAlpha = 1;
  }

  function drawKpi(sh, lt) {
    const lfs = Math.round(Math.min(W * 0.041, H * 0.023));
    const fs = Math.round(Math.min(W * 0.30, H * 0.20));
    const cfs = Math.round(Math.min(W * 0.038, H * 0.022));
    const cl = sh.cap ? fitLines(sh.cap, '400 ' + cfs + 'px ' + F_SANS, W - 2 * M, 3) : [];
    const labelH = sh.label ? Math.round(lfs * 1.85) : 0;
    const numH = Math.round(fs * 1.04);
    const bGap = Math.round(H * 0.022), bH = Math.max(3, Math.round(H * 0.0022));
    const cGap = Math.round(H * 0.032), clh = Math.round(cfs * 1.48);
    const blockH = labelH + numH + bGap + bH + (cl.length ? cGap + cl.length * clh : 0);
    const y0 = vAnchor(blockH);
    g.textAlign = 'left'; g.textBaseline = 'top';

    if (sh.label) {
      g.globalAlpha = easeOut(lt / 0.45);
      g.fillStyle = S.dim || '#8b98a5';
      g.font = '500 ' + lfs + 'px ' + F_SANS;
      // 一行标签放不下就省略：这一镜的块高是按一行算的，折行会把数字顶下去
      const lab = fitLines(sh.label, g.font, W - 2 * M, 1)[0] || '';
      g.fillText(lab, M, y0);
      g.globalAlpha = 1;
    }
    // 数字滚动：0.15–1.05s 从 0 数到目标值（这是"代码视频"最像样的一个动作）
    const k = easeInOut((lt - 0.15) / 0.9);
    const shown = sh.num * k;
    const dec = (String(sh.num).split('.')[1] || '').length;
    const txt = dec ? shown.toFixed(dec) : String(Math.round(shown));
    g.fillStyle = S.fg || '#eaf1f8';
    g.font = '700 ' + fs + 'px ' + F_SANS;
    const ny = y0 + labelH;
    g.fillText(txt, M, ny);
    const tw = g.measureText(txt).width;
    if (sh.unit) {
      g.fillStyle = S.accent || '#5fd39a';
      g.font = '600 ' + Math.round(fs * 0.32) + 'px ' + F_SANS;
      g.fillText(sh.unit, M + tw + Math.round(W * 0.02), ny + fs * 0.50);
    }
    // 基线：数字下面一条从 0 长到 0.55W 的线
    const bw = Math.round(W * 0.55 * easeOut((lt - 0.4) / 0.7));
    const by = y0 + labelH + numH + bGap;
    g.fillStyle = S.accent2 || '#e0a63a';
    g.fillRect(M, by, bw, bH);
    if (cl.length) {
      g.globalAlpha = easeOut((lt - 0.8) / 0.6);
      g.fillStyle = S.dim || '#8b98a5';
      g.font = '400 ' + cfs + 'px ' + F_SANS;
      cl.forEach((ln, i) => g.fillText(ln, M, by + bH + cGap + i * clh));
      g.globalAlpha = 1;
    }
  }

  function drawBars(sh, lt) {
    const tfs = Math.round(Math.min(W * 0.058, H * 0.034));
    const kfs = Math.round(Math.min(W * 0.036, H * 0.020));
    const vfs = Math.round(Math.min(W * 0.032, H * 0.018));
    const n = sh.items.length;
    const x0 = M + Math.round(W * 0.20);
    const maxW = W - x0 - M - Math.round(W * 0.12);
    const gap = Math.min(Math.round(H * 0.090), Math.round((H * 0.44) / n));
    const bh = Math.max(10, Math.round(gap * 0.42));
    const head = sh.title ? fitHead(sh.title, tfs, W - 2 * M, 2) : null;
    const tH = head ? head.lines.length * head.lh + Math.round(H * 0.030) : 0;
    const rowsH = (n - 1) * gap + bh;
    const y0 = vAnchor(tH + rowsH);
    g.textAlign = 'left'; g.textBaseline = 'top';
    if (head) {
      g.globalAlpha = easeOut(lt / 0.4);
      g.fillStyle = S.fg || '#eaf1f8';
      g.font = '600 ' + head.fs + 'px ' + F_SANS;
      head.lines.forEach((ln, i) => g.fillText(ln, M, y0 + i * head.lh));
      g.globalAlpha = 1;
    }
    const top = y0 + tH;
    const vmax = Math.max.apply(null, sh.items.map(x => x.v));
    sh.items.forEach((it, i) => {
      const k = easeOut((lt - 0.25 - i * 0.13) / 0.6);
      const y = top + i * gap;
      g.fillStyle = S.dim || '#8b98a5';
      g.font = '500 ' + kfs + 'px ' + F_SANS;
      g.textBaseline = 'middle';
      g.fillText(it.k, M, y + bh / 2);
      // 槽
      g.fillStyle = 'rgba(255,255,255,0.06)';
      g.fillRect(x0, y, maxW, bh);
      const w = maxW * it.v * k;
      const isTop = it.v >= vmax - 1e-9;
      g.fillStyle = isTop ? (S.accent || '#5fd39a') : 'rgba(255,255,255,0.30)';
      g.fillRect(x0, y, w, bh);
      g.fillStyle = S.fg || '#eaf1f8';
      g.font = '600 ' + vfs + 'px ' + F_SANS;
      g.fillText(Math.round(it.v * 100) + '%', x0 + maxW + Math.round(W * 0.02), y + bh / 2);
    });
    g.textBaseline = 'top';
  }

  function drawLine(sh, lt) {
    const tfs = Math.round(Math.min(W * 0.058, H * 0.034));
    const lfs = Math.round(Math.min(W * 0.028, H * 0.016));
    const vfs = Math.round(Math.min(W * 0.030, H * 0.017));
    const pts = sh.points;
    const head = sh.title ? fitHead(sh.title, tfs, W - 2 * M, 2) : null;
    const tH = head ? head.lines.length * head.lh + Math.round(H * 0.030) : 0;
    const plotH = Math.round(Math.min(H * 0.34, W * 0.52));
    const labH = sh.labels && sh.labels.length ? Math.round(lfs * 2.2) : Math.round(lfs * 1.2);
    const y0 = vAnchor(tH + plotH + labH);
    g.textAlign = 'left'; g.textBaseline = 'top';
    if (head) {
      g.globalAlpha = easeOut(lt / 0.4);
      g.fillStyle = S.fg || '#eaf1f8';
      g.font = '600 ' + head.fs + 'px ' + F_SANS;
      head.lines.forEach((ln, i) => g.fillText(ln, M, y0 + i * head.lh));
      g.globalAlpha = 1;
    }
    const x0 = M, x1 = W - M;
    const py0 = y0 + tH, py1 = py0 + plotH;
    const px = (i) => x0 + (x1 - x0) * (pts.length === 1 ? 0.5 : i / (pts.length - 1));
    const py = (v) => py1 - (py1 - py0) * v;
    // 网格
    g.strokeStyle = 'rgba(255,255,255,0.07)';
    g.lineWidth = 1;
    for (let i = 0; i <= 3; i++) {
      const y = py0 + (py1 - py0) * i / 3;
      g.beginPath(); g.moveTo(x0, y); g.lineTo(x1, y); g.stroke();
    }
    // 折线按时间"画出来"：进度 p 决定画到第几个点
    const p = easeInOut((lt - 0.30) / Math.max(0.4, sh.dur * 0.55)) * (pts.length - 1);
    const upto = Math.min(pts.length - 1, Math.floor(p));
    const frac = p - upto;
    g.strokeStyle = S.accent || '#5fd39a';
    g.lineWidth = Math.max(3, Math.round(W * 0.004));
    g.lineJoin = 'round';
    g.lineCap = 'round';
    g.beginPath();
    g.moveTo(px(0), py(pts[0]));
    for (let i = 1; i <= upto; i++) g.lineTo(px(i), py(pts[i]));
    if (upto < pts.length - 1) {
      const ax = px(upto), ay = py(pts[upto]);
      const bx = px(upto + 1), by = py(pts[upto + 1]);
      g.lineTo(ax + (bx - ax) * frac, ay + (by - ay) * frac);
    }
    g.stroke();
    // 点 + 数值 + 轴标签
    for (let i = 0; i <= upto; i++) {
      g.fillStyle = S.fg || '#eaf1f8';
      g.beginPath(); g.arc(px(i), py(pts[i]), Math.max(4, W * 0.006), 0, Math.PI * 2); g.fill();
      if (sh.raw && sh.raw[i] != null) {
        g.fillStyle = S.accent2 || '#e0a63a';
        g.font = '600 ' + vfs + 'px ' + F_SANS;
        g.textAlign = 'center';
        g.fillText(String(sh.raw[i]), px(i), py(pts[i]) - Math.round(vfs * 1.6));
        g.textAlign = 'left';
      }
    }
    if (sh.labels && sh.labels.length) {
      g.fillStyle = S.dim || '#8b98a5';
      g.font = '400 ' + lfs + 'px ' + F_SANS;
      g.textAlign = 'center';
      sh.labels.forEach((lb, i) => g.fillText(lb, px(i), py1 + Math.round(lfs * 0.9)));
      g.textAlign = 'left';
    }
    g.textBaseline = 'top';
  }

  function drawSteps(sh, lt) {
    const tfs = Math.round(Math.min(W * 0.058, H * 0.034));
    const ifs = Math.round(Math.min(W * 0.046, H * 0.026));
    const n = sh.items.length;
    const r = Math.max(10, Math.round(Math.min(W, H) * 0.018));
    const gap = Math.min(Math.round(H * 0.115), Math.round((H * 0.42) / Math.max(1, n - 1)));
    const head = sh.title ? fitHead(sh.title, tfs, W - 2 * M, 2) : null;
    const tH = head ? head.lines.length * head.lh + Math.round(H * 0.030) : 0;
    const rowsH = (n - 1) * gap + r * 2;
    const y0 = vAnchor(tH + rowsH);
    g.textAlign = 'left'; g.textBaseline = 'top';
    if (head) {
      g.globalAlpha = easeOut(lt / 0.4);
      g.fillStyle = S.fg || '#eaf1f8';
      g.font = '600 ' + head.fs + 'px ' + F_SANS;
      head.lines.forEach((ln, i) => g.fillText(ln, M, y0 + i * head.lh));
      g.globalAlpha = 1;
    }
    const top = y0 + tH + r;
    const cx = M + Math.round(W * 0.055);
    const lineK = easeOut((lt - 0.20) / Math.max(0.5, sh.dur * 0.5));
    g.strokeStyle = 'rgba(255,255,255,0.16)';
    g.lineWidth = Math.max(2, Math.round(W * 0.0025));
    g.beginPath();
    g.moveTo(cx, top);
    g.lineTo(cx, top + gap * (n - 1) * lineK);
    g.stroke();
    sh.items.forEach((it, i) => {
      const k = easeOut((lt - 0.25 - i * 0.16) / 0.45);
      const y = top + i * gap;
      g.globalAlpha = 0.25 + 0.75 * k;
      g.fillStyle = k > 0.55 ? (S.accent || '#5fd39a') : 'rgba(255,255,255,0.45)';
      g.beginPath(); g.arc(cx, y, r, 0, Math.PI * 2); g.fill();
      g.fillStyle = S.bg2 || '#070a0e';
      g.font = '700 ' + Math.round(r * 1.05) + 'px ' + F_SANS;
      g.textAlign = 'center'; g.textBaseline = 'middle';
      g.fillText(String(i + 1), cx, y + 1);
      g.textAlign = 'left'; g.textBaseline = 'top';
      g.fillStyle = S.fg || '#eaf1f8';
      g.font = '500 ' + ifs + 'px ' + F_SANS;
      g.textBaseline = 'middle';
      const lines = fitLines(it, g.font, W - cx - M - r * 2, 2);
      lines.forEach((ln, j) => g.fillText(ln, cx + r * 2.2,
                                          y + (j - (lines.length - 1) / 2) * Math.round(ifs * 1.35)));
      g.textBaseline = 'top';
      g.globalAlpha = 1;
    });
  }

  function drawQuote(sh, lt) {
    const e = easeOut((lt - 0.10) / 0.7);
    const fs = Math.round(Math.min(W * 0.062, H * 0.040));
    const bfs = Math.round(W * 0.034);
    const lines = textLines(sh.text, '500 ' + fs + 'px ' + F_SERIF, W - 2 * M);
    const lh = fs * 1.55;
    const qH = Math.round(fs * 1.5);
    const bH = sh.by ? Math.round(bfs * 2.4) : 0;
    const blockH = qH + lines.length * lh + bH;
    let y = vAnchor(blockH);
    g.save();
    g.translate(0, (1 - e) * H * 0.02);
    // 引号：占块首，和正文同一个版心
    g.fillStyle = S.accent || '#5fd39a';
    g.globalAlpha = e * 0.5;
    g.font = '700 ' + Math.round(fs * 1.5) + 'px ' + F_SERIF;
    g.textBaseline = 'top'; g.textAlign = 'left';
    g.fillText('“', M, y);
    g.globalAlpha = e;
    g.fillStyle = S.fg || '#eaf1f8';
    g.font = '500 ' + fs + 'px ' + F_SERIF;
    y += qH;
    lines.forEach((ln) => { g.fillText(ln, M, y); y += lh; });
    if (sh.by) {
      g.globalAlpha = e * easeOut((lt - 0.8) / 0.6);
      g.fillStyle = S.dim || '#8b98a5';
      g.font = '400 ' + bfs + 'px ' + F_SANS;
      g.textAlign = 'right';
      g.fillText('— ' + sh.by, W - M, y + Math.round(bH * 0.15));
      g.textAlign = 'left';
    }
    g.restore();
    g.globalAlpha = 1;
  }

  const DRAW = { title: drawTitleShot, kpi: drawKpi, bars: drawBars,
                 line: drawLine, steps: drawSteps, quote: drawQuote };

  function drawShot(sh, lt, alpha) {
    const fn = DRAW[sh.type];
    if (!fn) return;
    g.globalAlpha = alpha;
    fn(sh, lt);
    g.globalAlpha = 1;
  }

  function shotAt(t) {
    const shots = D.shots || [];
    for (let i = 0; i < shots.length; i++) {
      if (t < shots[i].t1) return i;
    }
    return shots.length - 1;
  }

  // ── 常驻 HUD ──────────────────────────────────────────────────────────
  function drawHud(t, idx) {
    const shots = D.shots || [];
    g.textAlign = 'left'; g.textBaseline = 'top';
    g.fillStyle = 'rgba(255,255,255,0.42)';
    g.font = '500 ' + Math.round(W * 0.019) + 'px ' + F_SANS;
    g.fillText('CODEV · ' + String(idx + 1).padStart(2, '0') + ' / ' + String(shots.length).padStart(2, '0'),
               M, Math.round(H * 0.055));
    const sec = Math.floor(t + 1e-6);
    const f = Math.floor((t - sec) * FPS);
    g.textAlign = 'right';
    g.fillText('00:' + String(sec).padStart(2, '0') + '.' + String(f).padStart(2, '0'),
               W - M, Math.round(H * 0.055));
    g.textAlign = 'left';

    // 底部进度条（画布里画，所以 frames.json 的 hud_bar=true，T5 不再补一条）
    const total = D.total_sec || 1;
    const p = Math.min(1, Math.max(0, t / total));
    const bw = W - 2 * M;
    const bh = HUD_H;                     // P114：条高与 __geom 报的是同一个数
    const by = HUD_Y;                     // P113：位置由底部安全区算，见上面的 HUD_Y
    g.fillStyle = 'rgba(255,255,255,0.10)';
    g.fillRect(M, by, bw, bh);
    g.fillStyle = S.accent || '#5fd39a';
    g.fillRect(M, by, bw * p, bh);

    // 暗角
    const vg = g.createRadialGradient(W / 2, H * 0.45, Math.min(W, H) * 0.22,
                                      W / 2, H * 0.45, Math.max(W, H) * 0.80);
    vg.addColorStop(0, 'rgba(0,0,0,0)');
    vg.addColorStop(1, 'rgba(0,0,0,0.55)');
    g.fillStyle = vg; g.fillRect(0, 0, W, H);

    // 颗粒：3%，source-over（overlay 在 1080p 更贵且放大噪点）
    // 瓦片按帧错位：胶片颗粒本来就该"每帧不一样"，顺带让相邻帧不可能像素全等。
    if (!grainPat) grainPat = g.createPattern(grainTile(), 'repeat');
    const gi = Math.round(t * FPS);
    const ox = -((gi * 37) % 160), oy = -((gi * 91) % 160);
    g.save();
    g.translate(ox, oy);
    g.globalAlpha = 0.03;
    g.fillStyle = grainPat;
    g.fillRect(-ox, -oy, W, H);
    g.globalAlpha = 1;
    g.restore();
  }

  function drawAt(t) {
    t = Math.max(0, Number(t) || 0);
    window.__t = t;                       // P113：压条自检要记"第一次出现在第几秒"
    drawBase(t);
    const shots = D.shots || [];
    if (!shots.length) {
      g.fillStyle = '#e2686a';
      g.font = '600 ' + Math.round(W * 0.04) + 'px ' + F_SANS;
      g.fillText('没有镜头', M, H * 0.5);
      return;
    }
    const i = shotAt(t);
    const sh = shots[i];
    const lt = t - sh.t0;
    // P90：转场按镜走。sh.trans 指的是"进入这一镜"的方式；第一镜没有"上一镜"，
    // 所以它只可能是 dissolve（在 0 时刻什么也不做）。
    const tr = sh.trans || 'dissolve';
    if (i > 0 && lt < TRANS && tr !== 'cut') {
      // 上一镜只在这 TRANS 里画，且只画内容（底已经画过）
      drawShot(shots[i - 1], t - shots[i - 1].t0, 1);
      if (tr === 'wipe') {
        // 从左擦过去：新镜裁一刀，边界上一条竖线。竖线是"擦除"的可见证据——
        // 没有它，两镜底色相近时看起来就只是"换了个画面"，说不清是什么转场。
        const e = Math.max(0, Math.min(1, lt / TRANS));
        g.save();
        g.beginPath(); g.rect(0, 0, W * e, H); g.clip();
        drawShot(sh, lt, 1);
        g.restore();
        g.save();
        g.globalCompositeOperation = 'lighter';
        g.globalAlpha = 0.30 + 0.45 * (1 - e);
        g.fillStyle = S.accent || '#5fd39a';
        g.fillRect(Math.max(0, W * e - 2), 0, 4, H);
        g.restore();
      } else {
        drawShot(sh, lt, lt / TRANS);
      }
    } else {
      drawShot(sh, lt, 1);
    }
    drawHud(t, i);
  }

  window.drawAt = drawAt;
  window.__codevReady = true;
  drawAt(0);
})();
// P100: 内核指纹基线 v2（改了这行就要整段重造）
