#!/usr/bin/env node
/* 逐帧截图的快通道：复用同一个 Chrome（playwright），而不是每帧冷启动一次。
 *
 * 场景约定：scene.html 暴露 window.drawAt(t) —— 时间是入参，不是动画进度，
 * 所以同一 t 永远同一张图，帧与帧之间不会因为机器卡顿而漂。
 *
 * 用法（由 scripts/scene_render.py --renderer playwright 调用，也可单独跑）：
 *   node scripts/scene_render_pw.js --html <scene.html> --out <frames目录> \
 *        --fps 30 --dur 4.176 --size 1080x1920
 *
 * 依赖：兄弟工具目录（项目根的上一级）下的 VoiceStudio/node_modules 里已有 playwright 1.64.1，
 * 并且能直接驱动系统 Chrome（channel: "chrome"），不需要下载浏览器内核。
 */
const path = require("path");
const fs = require("fs");

// 兄弟工具目录（与项目根同级的那一层）：从 scripts/ 上溯两级拿到，不写死盘符与用户名。
// 也可用 SHUOHAO_AI_ROOT 显式指定（项目挪盘、或多份 AI 目录并存时）。
const AI_ROOT = process.env.SHUOHAO_AI_ROOT || path.resolve(__dirname, "..", "..");

function loadPlaywright() {
  const candidates = [
    "playwright",
    path.join(AI_ROOT, "VoiceStudio", "node_modules", "playwright"),
    process.env.PW_MODULE || "",
  ].filter(Boolean);
  let lastErr;
  for (const c of candidates) {
    try { return require(c); } catch (e) { lastErr = e; }
  }
  throw lastErr;
}

function arg(name, dflt) {
  const i = process.argv.indexOf("--" + name);
  return i > -1 && process.argv[i + 1] ? process.argv[i + 1] : dflt;
}

(async () => {
  const pw = loadPlaywright();
  // Chrome 默认位置按当前用户的 LOCALAPPDATA 拼，不写死用户名；显式指定优先。
  const chrome = arg("chrome",
    process.env.SHUOHAO_CHROME || process.env.CHROME_PATH ||
    path.join(process.env.LOCALAPPDATA || "", "Google", "Chrome", "Application", "chrome.exe"));

  // --probe：只验证「playwright 能加载 + Chrome 能起来」，不渲染任何帧。
  // 给 talk 的 talk_render=auto 用：先探一次，通了才敢走 html 通道，
  // 免得渲到一半才因为缺 playwright / 换机器没 Chrome 而整条任务失败。
  // 注意：这个分支必须在解析 --html/--out 之前，probe 时它们本来就不传。
  if (process.argv.includes("--probe")) {
    const b = await pw.chromium.launch({ executablePath: chrome, headless: true,
      args: ["--no-sandbox", "--hide-scrollbars"] });
    await b.close();
    console.log("probe ok: " + chrome);
    return;
  }

  const html = path.resolve(arg("html"));
  const outDir = path.resolve(arg("out"));
  const fps = parseInt(arg("fps", "30"), 10);
  const dur = parseFloat(arg("dur", "1"));
  const [w, h] = arg("size", "1080x1920").toLowerCase().split("x").map(Number);
  const shot = arg("shot", "jpg").toLowerCase();
  const quality = parseInt(arg("quality", "94"), 10);

  if (!fs.existsSync(html)) throw new Error("找不到场景文件：" + html);
  fs.mkdirSync(outDir, { recursive: true });
  // P94：`--keep 1` 不清目录。给"就地改表后只重采几镜"用——改动位之前那几镜的
  // 绝对时间没变，重渲只会得到同一张图，清掉它们等于让门上的表出现"缺帧"。
  // 注意：留着旧帧不会让表撒谎，因为拼表是按当前 edit 算出来的帧号去取的，
  // 而当前帧号要么命中"这次刚渲的"，要么命中"时间没变、内容相同的那一镜"。
  if (arg("keep", "0") !== "1") {
    for (const f of fs.readdirSync(outDir)) if (/\.(png|jpg|jpeg)$/i.test(f)) fs.unlinkSync(path.join(outDir, f));
  }

  const n = Math.max(1, Math.round(dur * fps));
  // P98：`--start N` 续渲——从第 N 帧开始渲，前面的帧原样留在盘上。
  // 改一镜只需要重渲"这一镜及之后"，前面那几镜的时间没变、内容也没变。
  // 用 start 时必须同时给 `--keep 1`，否则上面那行清理会把前缀帧删掉，成片开头就少了。
  const start = Math.max(0, Math.min(n - 1, parseInt(arg("start", "0"), 10) || 0));
  // P126：`--t-offset S` 时间轴起点。按镜 4K 时只渲某几镜，时间轴被截成"只有这一段"，
  // 但画面里的时间码、进度条、转场相位都按整条算——所以画的时候要把这一段的起点补回去。
  // 不补的话：4K 那几镜的时间码会从 00:00 重新数，成片里突然跳回开头。
  const tOff = Math.max(0, parseFloat(arg("t-offset", "0")) || 0);
  if (start > 0 && arg("keep", "0") !== "1") {
    throw new Error("--start 必须配 --keep 1：否则前缀帧会被清掉");
  }
  // P99：续渲起点前面那张帧必须真在盘上。缺了就等于"从半路开拍"，
  // 出来的片开头是空的却是成功退出——这种哑巴亏不能靠调用方记得点数。
  if (start > 0) {
    const prevIdx = start - 1;
    const ext0 = arg("shot", "jpg") === "png" ? "png" : "jpg";
    const cand = [
      path.join(outDir, String(prevIdx).padStart(5, "0") + "." + ext0),
      path.join(outDir, String(prevIdx).padStart(5, "0") + ".jpg"),
      path.join(outDir, String(prevIdx).padStart(5, "0") + ".png"),
    ];
    if (!cand.some((p) => fs.existsSync(p))) {
      console.error("RENDER_START_MISSING " + JSON.stringify({ start, expect: cand[0] }));
      process.exit(2);
    }
  }
  const t0 = Date.now();
  const browser = await pw.chromium.launch({
    executablePath: chrome, headless: true,
    args: ["--no-sandbox", "--hide-scrollbars", "--force-device-scale-factor=1"],
  });
  const page = await browser.newPage({ viewport: { width: w, height: h }, deviceScaleFactor: 1 });
  await page.goto("file:///" + html.replace(/\\/g, "/"));
  await page.evaluate(() => (document.fonts ? document.fonts.ready : null));
  await page.waitForTimeout(80);
  // ── P84：等插画解码 ─────────────────────────────────────────────────────
  // 背景图现在就内联在页面里（data URI），但解码是异步的：不解码完就截帧，前几帧是纯色底，
  // 而静帧复用会把那张纯色帧往后复制一段，成片开头就闪一下"黑屏"。
  // 因此这里必须"等"而不是"赌 80ms 够用"。等不到（超时）也不许失败：
  // 记一条 timeout 继续渲，让片子出得来，问题留在账上。
  const artWaitMs = parseInt(arg("art-wait-ms", "20000"), 10);
  const noArt = arg("no-art", "0") === "1";
  let artReady = { has: false };
  if (!noArt) {
    try {
      artReady = await page.evaluate(async (ms) => {
        if (!window.__artReady) return { has: false };
        const r = await Promise.race([
          window.__artReady,
          new Promise(res => setTimeout(() => res({ timeout: true }), ms)),
        ]);
        return Object.assign({ has: true }, r || {});
      }, artWaitMs);
    } catch (e) {
      artReady = { has: true, fail: -1, err: String(e.message || e) };
    }
  }
  if (artReady && artReady.has) {
    console.log("ART_READY " + JSON.stringify(artReady));
  }
  // 起浏览器 + 载页面这一步本身要几秒（P52 实测 7–8s）。以前它混在"每帧多少毫秒"里，
  // 让 253 帧的账看起来像 130ms/帧；分开记之后才知道帧本身只剩十几毫秒。
  // P53：截图改走 CDP 的 Page.captureScreenshot + optimizeForSpeed。playwright 的
  // page.screenshot() 走的是同一条 CDP 命令，但不给 optimizeForSpeed，编码时按"画质优先"
  // 走慢路径；一帧 1080×1920 的 JPEG 因此要 58ms。这条开关默认开，`--shot-cdp 0` 可回退。
  const shotQuality = parseInt(arg("quality", "94"), 10);
  const useCdp = arg("shot-cdp", "1") !== "0";
  let cdp = null;
  if (useCdp) {
    try { cdp = await page.context().newCDPSession(page); } catch (e) { cdp = null; }
  }
  const tLaunch = Date.now() - t0;

  const ext = shot === "png" ? "png" : "jpg";
  // ── P52：静帧复用 ────────────────────────────────────────────────────────
  // html 通道是整条时间轴逐帧截图，但绝大多数帧跟上一帧一模一样：实测一条 8.4s
  // 的片子 253 帧里 244 帧相同（板本身是静的，只有镜间溶解那几帧在动）。每帧的
  // 大头是「截图 + JPEG 编码」，所以这里每帧先在页面里把 canvas 缩到 64×36 取一张
  // 灰度指纹，跟上一帧比，几乎一样就把上一帧的字节复制过去，跳过截图与编码。
  //
  // 两条安全线（都走"宁可退化成逐帧"）：
  //   * 取不到 canvas：说明场景不是画布驱动，指纹没有意义 → 本轮关掉复用；
  //   * canvas 近似纯色（标准差 < 2）：纯 DOM 场景的 canvas 是空的，指纹会"全都一样"，
  //     照它复用等于把整条片子冻在第一帧上 → 同样关掉。
  const wantReuse = arg("reuse-static", "0") === "1";
  const SAME_DIFF = parseFloat(arg("static-diff", "0.02"));   // 0–255 灰度平均绝对差
  // P53：连续复制的上限（帧）。0 = 不限。
  // 为什么必须限：常驻 HUD（右上时间码 mm:ss、底部 4px 进度条）是**每帧都在变**的，
  // 而 64×36/32×18 的指纹根本看不见它——P52 的复用因此把进度条冻住了，最长一段
  // 连复制 121 帧（4.0s），末端一次性跳过去。上限卡在 0.2s，进度条最多滞后 ~19px。
  const MAX_COPY = parseInt(arg("max-copy", "0"), 10) || 0;
  // P54：整秒边界必须真渲一帧。
  // 底部进度条搬给 ffmpeg 之后，画布里唯一还在动的常驻 HUD 就是右上角 mm:ss 时间码——
  // 它一秒才变一次，而 32×18 的灰度指纹根本看不见那点角标。靠像素阈值判不出来，就
  // 直接按时间判：floor(t) 变了就不许复制。这一条是"确定"的，比调阈值可靠得多。
  const HUD_SECOND = arg("hud-second", "1") !== "0";
  // P53：指纹从 64×36=2304 缩到 32×18=576，并且**比较整个搬进页面**。
  // P52 的写法是每帧 btoa 一个 3KB 字符串传回 Node、再由 Node 解码+循环算差——253 帧
  // 光这一项 7.3ms/帧（1.87s），比画一帧还贵。现在只回传一个数字（diff），
  // 页面里带 prev 缓冲，Node 侧不再解码、不再循环。
  const THUMB_W = 32, THUMB_H = 18;
  await page.evaluate(([tw, th]) => {
    const st = { tw, th, has: false, cur: null, prev: null, c2: null, g: null };
    window.__p53 = st;
    // 只做三件事：缩图取灰度、算与上一帧的平均绝对差、把本帧存成下一帧的基准
    window.__p53step = () => {
      const cv = document.querySelector("canvas");
      if (!cv || !cv.width) return { ok: false, diff: -1, std: 0 };
      if (!st.c2) {
        st.c2 = document.createElement("canvas");
        st.c2.width = tw; st.c2.height = th;
        st.g = st.c2.getContext("2d", { willReadFrequently: true });
        st.cur = new Uint8Array(tw * th);
        st.prev = new Uint8Array(tw * th);
      }
      st.g.drawImage(cv, 0, 0, tw, th);
      const d = st.g.getImageData(0, 0, tw, th).data;
      const cur = st.cur;
      let sum = 0, sq = 0;
      for (let i = 0, p = 0; i < cur.length; i++, p += 4) {
        const v = (d[p] * 0.299 + d[p + 1] * 0.587 + d[p + 2] * 0.114) | 0;
        cur[i] = v; sum += v; sq += v * v;
      }
      const m = sum / cur.length;
      const std = Math.sqrt(Math.max(0, sq / cur.length - m * m));
      let diff = -1;
      if (st.has) {
        let acc = 0;
        for (let i = 0; i < cur.length; i++) acc += Math.abs(cur[i] - st.prev[i]);
        diff = acc / cur.length;
      }
      st.prev.set(cur); st.has = true;
      return { ok: true, diff, std, px: cur.length };
    };
  }, [THUMB_W, THUMB_H]);

  // 截图：默认走 CDP（optimizeForSpeed），失败/关掉就退回 playwright 的 page.screenshot
  async function shoot(dst) {
    if (!cdp) {
      if (ext === "png") await page.screenshot({ path: dst, type: "png" });
      else await page.screenshot({ path: dst, type: "jpeg", quality });
      return false;
    }
    const r = await cdp.send("Page.captureScreenshot", {
      format: ext === "png" ? "png" : "jpeg",
      quality: ext === "png" ? undefined : shotQuality,
      optimizeForSpeed: true,
      captureBeyondViewport: false,
    });
    fs.writeFileSync(dst, Buffer.from(r.data, "base64"));
    return true;
  }

  let reuse = wantReuse;
  let prevDst = null, rendered = 0, copied = 0, copiedRun = 0, capped = 0;
  // P52：三段各自花了多少（画一帧 / 取指纹 / 截图编码）。复用之后剩下的时间到底在
  // 哪一步，只能靠这三个数说话——不然下一批又会去猜。
  let tDraw = 0, tThumb = 0, tShot = 0;
  let shotCdp = false;
  let secForces = 0, prevSec = -1;

  // ── P93：采样模式（--times "3.1,7.5,…"）─────────────────────────────────
  // 为什么要有它：确认门如果站在"整段已渲完"之后，它省的是合成，不省渲帧
  // （756 帧 90–100 秒已经花掉了）。要真的先看再烧，就得能在**只渲十几帧**的
  // 情况下把"每镜长什么样"拿出来。这个模式不做静帧复用、不写 STATIC_REUSE——
  // 它不是"渲染一条片子"，它是"取几个时间点各拍一张"，账单独打一行 SAMPLES。
  const TIMES = String(arg("times", "")).trim();
  if (TIMES) {
    const want = TIMES.split(",").map((s) => parseFloat(s))
      .filter((x) => isFinite(x) && x >= -1e-6);
    if (!want.length) throw new Error("--times 里没有可用的时间点");
    const ts = want.map((x) => Math.min(Math.max(0, x), Math.max(0, dur - 1e-6)));
    const idx = [];
    for (const t of ts) {
      await page.evaluate((tt) => window.drawAt(tt), t);
      const ix = Math.max(0, Math.round(t * fps));
      const dst = path.join(outDir, String(ix).padStart(5, "0") + "." + ext);
      shotCdp = (await shoot(dst)) || shotCdp;
      idx.push(ix);
    }
    await browser.close();
    const ms = Date.now() - t0;
    console.log(`  采样完成：${ts.length} 帧 / ${(ms / 1000).toFixed(1)}s（含起浏览器 ${tLaunch}ms）`);
    console.log("SAMPLES " + JSON.stringify({
      mode: "samples", want: want.length, got: ts.length, idx,
      max_idx: Math.max.apply(null, idx),
      ms, launch_ms: tLaunch, loop_ms: Math.max(0, ms - tLaunch),
      shot_cdp: shotCdp, shot_quality: shotQuality, art: artReady,
    }));
    return;
  }

  if (start > 0) {
    // 续渲：把"上一帧"接上，静帧复用才不会从第 0 帧重新起算（否则第一帧总被当成新帧真渲）。
    const pv = path.join(outDir, String(start - 1).padStart(5, "0") + "." + ext);
    if (fs.existsSync(pv)) { prevDst = pv; prevSec = Math.floor((start - 1) / fps + tOff + 1e-6); }
  }
  for (let i = start; i < n; i++) {
    const t = i / fps + tOff;
    let _t = Date.now();
    await page.evaluate((tt) => window.drawAt(tt), t);
    tDraw += Date.now() - _t;
    const dst = path.join(outDir, String(i).padStart(5, "0") + "." + ext);
    let tb = null;
    if (reuse) {
      _t = Date.now();
      tb = await page.evaluate(() => window.__p53step());
      tThumb += Date.now() - _t;
      if (!tb || !tb.ok) {
        reuse = false;
        console.log("  [静帧复用] 取不到 canvas 指纹（场景不是画布驱动），本轮改为逐帧截图");
      } else if (i === 0 && tb.std < 2) {
        reuse = false;
        console.log("  [静帧复用] canvas 近似纯色（纯 DOM 场景），本轮改为逐帧截图");
      }
    }
    // P54：整秒边界。时间码只在整秒跳一次，像素指纹看不见它，所以这里按时间硬判。
    const sec = Math.floor(t + 1e-6);
    const secChanged = HUD_SECOND && sec !== prevSec;
    const same = reuse && prevDst && tb && tb.diff >= 0 && tb.diff <= SAME_DIFF &&
      !secChanged && (MAX_COPY <= 0 || copiedRun < MAX_COPY);
    if (same) {
      fs.copyFileSync(prevDst, dst);
      copied++; copiedRun++;
    } else {
      // 想复制但被整秒边界或上限拦下：分别记一笔，否则"复用率"会把 HUD 的账藏起来
      if (reuse && prevDst && tb && tb.diff >= 0 && tb.diff <= SAME_DIFF && secChanged) secForces++;
      if (reuse && prevDst && tb && tb.diff >= 0 && tb.diff <= SAME_DIFF && !secChanged) capped++;
      copiedRun = 0;
      _t = Date.now();
      shotCdp = (await shoot(dst)) || shotCdp;
      tShot += Date.now() - _t;
      rendered++;
    }
    prevSec = sec;
    prevDst = dst;
    if (i % 30 === 0) {
      const dt = (Date.now() - t0) / 1000;
      console.log(`  帧 ${i + 1}/${n}  ${dt.toFixed(1)}s（${(dt / (i + 1) * 1000).toFixed(0)}ms/帧·真渲 ${rendered} 复制 ${copied}）`);
    }
  }
  // P113：几何账。场景里若暴露了 window.__geom（目前只有 codev 有），
  // 就在关浏览器之前取一次：条顶在哪、内容可用底边在哪、这一趟有没有内容块压到条上。
  // 取不到（老场景没有这个函数）就不打这一行，父进程按"没有几何账"处理，不虚构。
  let geom = null;
  try {
    geom = await page.evaluate(() => (window.__geom ? window.__geom() : null));
  } catch (e) {
    geom = null;
  }
  await browser.close();
  if (geom) console.log("GEOM " + JSON.stringify(geom));
  const dt = (Date.now() - t0) / 1000;
  console.log(`  帧渲染完成：${n} 帧 / ${dt.toFixed(1)}s（${(dt / n * 1000).toFixed(0)}ms 一帧）`);
  if (wantReuse) {
    console.log(`  静帧复用：真渲 ${rendered} 帧 · 复制 ${copied} 帧（${(100 * copied / n).toFixed(1)}%）`
      + (HUD_SECOND ? ` · 整秒边界强制渲 ${secForces} 帧` : ""));
  }
  // 给 python 侧读的一行（父进程要把它写进 frames/timing.json 与 T4 的账里）
  console.log("STATIC_REUSE " + JSON.stringify({
    frames: n, rendered, copied, reuse, same_diff: SAME_DIFF,
    max_copy: MAX_COPY, capped,
    // P54：整秒边界拦下的次数（真的因为时间码跳秒而不得不渲一帧）
    sec_forces: secForces, hud_second: HUD_SECOND,
    launch_ms: tLaunch, loop_ms: Math.round(dt * 1000) - tLaunch,
    draw_ms: tDraw, thumb_ms: tThumb, shot_ms: tShot,
    // P53：指纹尺寸与截图通道（32×18 页内直比 / CDP optimizeForSpeed）
    thumb_px: THUMB_W * THUMB_H, shot_cdp: shotCdp, shot_quality: shotQuality,
    thumb_per_ms: (n ? tThumb / n : 0), shot_per_ms: (rendered ? tShot / rendered : 0),
    // P84：插画就绪账（ok/fail/wait_ms，或 timeout）。渲染器不因它失败，但必须留痕。
    art: artReady,
  }));
})().catch((e) => { console.error("渲染失败：" + e.message); process.exit(1); });

