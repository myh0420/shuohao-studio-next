// Shuohao Studio 桌面壳（Electron）
// 设计原则：100% 向后兼容——本文件只是「可选外壳」，server.py / 浏览器访问方式完全不受影响。
//   1) 目标端口（默认 8765，可用 local-config.json 的 port 改）已有 webapp 在跑 → 直接复用，不开第二个服务进程；
//   2) 没在跑 → 以子进程拉起 `python server.py --port <PORT>`（cwd=webapp/）；
//   3) 窗口先显示「启动中」页，服务健康检查通过后再加载主页面（避免十几秒无窗口）。
//   4) Electron/服务起不来 → 弹错误框并退出，用户仍可走 start-webapp.bat 浏览器方案。
// 冒烟模式：`npx electron . --smoke` → 主页面加载成功后输出 SMOKE_OK 并自动退出（供自动化验证）。

const { app, BrowserWindow, dialog, shell } = require('electron');
const { spawn } = require('child_process');
const http = require('http');
const net = require('net');
const path = require('path');
const fs = require('fs');
const { pidsToKill } = require('./cleanup.cjs');
const { syncProject } = require('./sync.cjs');

// ── 运行模式与路径根 ──────────────────────────────────────
// 开发态（npm start）：一切沿用仓库布局，行为与改造前完全一致。
// 打包态（安装包）：只读资源在 process.resourcesPath 下，布局为
//   resources/project/   完整项目副本模板（webapp/skills/scripts/config/...）
//   resources/runtime/   内置 python / node / ffmpeg
// 运行时把 project 模板同步到 DATA_HOME/project（用户可写），Python 侧
// 117 处 PROJECT_ROOT 相对路径因此全部保持原样，安装目录只读也不影响写入。
const IS_PACKAGED = !!app.isPackaged;
const RES_ROOT = IS_PACKAGED ? process.resourcesPath : path.resolve(__dirname, '..', '..', '..');
const PROJECT_TEMPLATE_DIR = IS_PACKAGED ? path.join(RES_ROOT, 'project') : null;
const RUNTIME_DIR = path.join(RES_ROOT, 'runtime');
const DEFAULT_USER_DATA = app.getPath('userData');
// 打包态所有可写数据落在系统用户目录（Win %APPDATA%/Shuohao Studio，mac ~/Library/Application Support/...）
const DATA_HOME = IS_PACKAGED ? DEFAULT_USER_DATA : path.join(RES_ROOT, '.electron-userdata', 'shuohao-studio');
const RUN_PROJECT_DIR = IS_PACKAGED ? path.join(DATA_HOME, 'project') : path.resolve(__dirname, '..', '..');
const WEBAPP_DIR = IS_PACKAGED ? path.join(RUN_PROJECT_DIR, 'webapp') : path.resolve(__dirname, '..');

// ── 实例标识：区分「多个 Electron 同时跑」时谁是谁 ──
// PROJECT=项目目录名；PID=主进程 id；SID=本次随机会话号。每条日志都带此 tag，跨多个桌面/浏览器实例也能一眼分清。
const PROJECT_NAME = IS_PACKAGED ? 'ShuohaoStudio' : path.basename(RUN_PROJECT_DIR);
const SESSION_ID = Math.random().toString(36).slice(2, 8);
const INSTANCE_TAG = `${PROJECT_NAME}@${process.pid}#${SESSION_ID}`;

// ── 渲染进程崩溃防护（用户机器 GTX 1060 Max-Q / Pascal + Intel UHD 630，GPU 硬件加速易崩）──
// 强制软件渲染，避开 Chromium GPU 进程崩溃；并尽量早接管所有未捕获错误，避免"闪一下就没了"。
app.disableHardwareAcceleration();
try {
  app.commandLine.appendSwitch('no-sandbox');
  app.commandLine.appendSwitch('disable-gpu-sandbox');
  app.commandLine.appendSwitch('disable-dev-shm-usage');
  app.commandLine.appendSwitch('use-gl', 'angle');
  app.commandLine.appendSwitch('use-angle', 'swiftshader');
  app.commandLine.appendSwitch('enable-unsafe-swiftshader');
} catch { /* 某些开关老版本不支持，忽略 */ }

// ── 启动诊断日志（落在仓库同级的数据目录，不占 C 盘；相对仓库根定位，避免硬编码本机路径）──
const LOG_DIR = IS_PACKAGED ? path.join(DATA_HOME, 'logs') : path.join(RES_ROOT, '.electron-logs');
const LOG_FILE = require('path').join(LOG_DIR, `run-${Date.now()}.log`);
try { require('fs').mkdirSync(LOG_DIR, { recursive: true }); } catch { /* ignore */ }
// 写 UTF-8 BOM（仅文件首次创建时），让 GBK 默认查看器（记事本/Windows 控制台）也能正确显示中文，
// 否则 UTF-8 字节会被误读成 GBK 乱码。appendFileSync 只追加正文，不重复写 BOM。
try {
  if (!require('fs').existsSync(LOG_FILE)) {
    require('fs').writeFileSync(LOG_FILE, '﻿', { encoding: 'utf8' });
  }
} catch { /* ignore */ }
function logStep(...args) {
  const line = `[${new Date().toISOString()}] [${INSTANCE_TAG}] ${args.map(String).join(' ')}\n`;
  try { require('fs').appendFileSync(LOG_FILE, line); } catch { /* ignore */ }
  try { console.log(`[shuohao-electron ${INSTANCE_TAG}]`, ...args); } catch { /* ignore */ }
}
// 带「频道/角色」前缀的日志，便于区分输出来源：MAIN=主进程 / SERVER=python服务 / REUSE=复用外部服务 / RENDERER=渲染窗口
function logChan(channel, ...args) {
  logStep(`[${channel}]`, ...args);
}
logStep('bootstrap start | electron', process.versions.electron, '| node', process.versions.node, '| 实例', INSTANCE_TAG);
console.log('[shuohao-electron] 日志频道说明： [MAIN]=主进程  [SERVER]=python服务  [REUSE]=复用外部服务  [RENDERER]=渲染窗口');
console.log(`[shuohao-electron] 本次完整日志文件： ${LOG_FILE}`);

function showFatal(title, detail) {
  logStep('FATAL:', title, '|', String(detail).slice(0, 1000));
  try { dialog.showErrorBox(title, String(detail)); } catch { /* ignore */ }
}
process.on('uncaughtException', (e) => showFatal('未捕获异常 (uncaughtException)', (e && e.stack) || String(e)));
process.on('unhandledRejection', (e) => showFatal('未处理的 Promise 拒绝', (e && e.stack) || String(e)));

// userData / Chromium 缓存统一落到可写数据目录：
//   开发态 → 仓库同级 .electron-userdata/shuohao-studio（保持原有「不占 C 盘」行为）
//   打包态 → 系统用户目录 DATA_HOME（安装包目录可能只读，绝不能往里写缓存）
// ⚠ 只重定向 userData 不够：Chromium 的 HTTP 缓存仍需 disk-cache-dir 一起钉住。
const ELECTRON_HOME = DATA_HOME;
try {
  const fs = require('fs');
  fs.mkdirSync(ELECTRON_HOME, { recursive: true });
  app.setPath('userData', ELECTRON_HOME);
  // sessionData：Chromium 的 session 存储（Cache / Code Cache / GPUCache 等）所在目录
  try { app.setPath('sessionData', path.join(ELECTRON_HOME, 'session')); } catch { /* 老版本无此路径 */ }
  // 命令行开关兜底：把磁盘缓存目录也钉到 E 盘
  app.commandLine.appendSwitch('disk-cache-dir', path.join(ELECTRON_HOME, 'Cache'));
  app.commandLine.appendSwitch('user-data-dir', ELECTRON_HOME);
} catch { /* 重定向失败不致命，继续 */ }

// 端口解析顺序：SHUOHAO_DESKTOP_PORT → local-config.json 的 port → 8765。
// 为什么要可配：server.py 的单实例锁钉在 webapp/.jobs/server.lock 上，**与端口无关**——
// 一个 webapp 目录只允许一个 server 进程。命令行若已用别的端口（如 8799）常驻，桌面壳
// 仍去 8765 自己拉一个，子进程必然被锁挡回秒退，只能等满 40s 才弹「未就绪」，报错信息
// 还会误导人以为端口没起来。指向已在跑的那个端口，就走下面的 REUSE 分支复用同一份
// jobs.db / .jobs 目录，不新建进程、退出也不清理。
function resolvePort() {
  const fromEnv = parseInt(process.env.SHUOHAO_DESKTOP_PORT || '', 10);
  if (Number.isFinite(fromEnv) && fromEnv > 0 && fromEnv < 65536) return { port: fromEnv, src: 'env' };
  try {
    const cfgPath = path.join(__dirname, 'local-config.json');
    const p = parseInt(JSON.parse(fs.readFileSync(cfgPath, 'utf8')).port, 10);
    if (Number.isFinite(p) && p > 0 && p < 65536) return { port: p, src: cfgPath };
  } catch (e) { /* 无本地配置 / 解析失败 → 用默认端口 */ }
  return { port: 8765, src: 'default' };
}
const _portInfo = resolvePort();
const PORT = _portInfo.port;
const BASE = `http://127.0.0.1:${PORT}`;
// 一行诊断：端口从哪来的，比事后翻四十秒超时日志快得多
console.log(`[shuohao-electron] 服务端口 ${PORT}（来源：${_portInfo.src}）→ ${BASE}`);
const SMOKE = process.argv.includes('--smoke');

// 与 webapp/server.py 的 EXIT_LOCK_HELD 保持同一个数。子进程退出码是唯一可靠的
// 「为什么没起来」信号：退出码 0 只能说明「它走了」，说明不了「它为什么走」。
// 3 = .jobs/server.lock 被占用（同目录已有实例），不是故障，是目录级独占。
const EXIT_LOCK_HELD = 3;

let win = null;
let serverProc = null;
let bootWaiting = false; // 还在等自己 spawn 的 server 就绪（此时子进程退出 = 起不来）
let serverExited = false; // 子进程已退出（serverProc 本身不清空，不能拿它当"还活着"）
let reusedServerPid = null; // 复用模式下被复用服务的 PID：仅用于日志展示，退出时绝不清理（外部服务可能有正在跑的任务）
let serverLogTail = []; // 服务启动日志尾部（出错时展示）

function checkHealth(timeoutMs = 2500) {
  // P165：以前用 http.get 打 /api/ping。`req.setTimeout()` 只管 socket 上的静默，
  // 管不到「连不上又不断开」的建连阶段：server 端把非必需的重活（配置键对账 3.3 秒）
  // 排在 serve_forever 之前时，端口已 listen、内核已接受握手，但没人 accept，
  // 请求就一直挂在半路——本机实测一次 /api/ping 干等 17.48 秒（同一接口 curl 只要 89 ms），
  // 而桌面端必须等它通过才敢切主页面，于是整段都成了白屏。
  // 改成 net 自己发一个最小 HTTP/1.0 请求，全程一个定时器兜住：建连、写、读、超时都算数。
  return new Promise((resolve) => {
    let done = false;
    let buf = '';
    const sock = net.connect({ host: '127.0.0.1', port: PORT });
    let timer = null;
    const finish = (ok) => {
      if (done) return;
      done = true;
      if (timer) clearTimeout(timer);
      try { sock.destroy(); } catch { /* ignore */ }
      resolve(ok);
    };
    timer = setTimeout(() => finish(false), timeoutMs);
    sock.setEncoding('utf8');
    sock.on('connect', () => {
      try {
        sock.write(`GET /api/ping HTTP/1.0\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n`);
      } catch { finish(false); }
    });
    // 只认状态行，别被 body 里的数字（pid 等）骗成"通过"
    sock.on('data', (d) => { buf += d; if (/^HTTP\/1\.[01] 200/.test(buf)) finish(true); });
    sock.on('end', () => finish(/^HTTP\/1\.[01] 200/.test(buf)));
    sock.on('error', () => finish(false));
  });
}

// 查占用指定端口的 LISTEN 进程 PID（best-effort）。
// 复用外部已存在的服务时，必须拿到这个 PID 才能在退出时一并清理，
// 否则「关桌面 → 8765 残留旧进程 → 重开又复用旧代码」的陷阱会反复出现。
function findListenerPid(port) {
  return new Promise((resolve) => {
    if (process.platform === 'win32') {
      const p = spawn('netstat', ['-ano', '-p', 'TCP'], { windowsHide: true, stdio: ['ignore', 'pipe', 'ignore'] });
      let out = '';
      p.stdout.on('data', (d) => { out += d.toString(); });
      p.on('close', () => {
        const re = new RegExp(`:${port}\\s+\\S+\\s+LISTENING\\s+(\\d+)`, 'i');
        const m = out.match(re);
        resolve(m ? parseInt(m[1], 10) : null);
      });
      p.on('error', () => resolve(null));
    } else {
      const p = spawn('lsof', ['-tiTCP:' + port, '-sTCP:LISTEN'], { stdio: ['ignore', 'pipe', 'ignore'] });
      let out = '';
      p.stdout.on('data', (d) => { out += d.toString(); });
      p.on('close', () => resolve(out.trim() ? parseInt(out.trim().split(/\s+/)[0], 10) : null));
      p.on('error', () => resolve(null));
    }
  });
}

function startServer() {
  // 打包态一律使用内置运行时，绝不依赖用户机器上是否装了 Python / Node / ffmpeg。
  // 开发态沿用原有查找顺序：SHUOHAO_PYTHON → local-config.json → PATH。
  let py;
  const childEnv = { ...process.env };
  if (IS_PACKAGED) {
    py = path.join(RUNTIME_DIR, 'python', process.platform === 'win32' ? 'python.exe' : 'bin/python3');
    const nodeDir = path.join(RUNTIME_DIR, 'node');
    const ffmpegDir = path.join(RUNTIME_DIR, 'ffmpeg');
    const nodeBin = path.join(nodeDir, process.platform === 'win32' ? 'node.exe' : 'node');
    const ffmpegBin = path.join(ffmpegDir, process.platform === 'win32' ? 'ffmpeg.exe' : 'ffmpeg');
    const ffprobeBin = path.join(ffmpegDir, process.platform === 'win32' ? 'ffprobe.exe' : 'ffprobe');
    // skill（*.mjs）用 process.env.PYTHON 把 Python 当解释器调用，必须给真实解释器路径。
    childEnv.PYTHON = py;
    childEnv.SHUOHAO_PYTHON = py;
    childEnv.NODE = nodeBin;
    childEnv.FFMPEG_BIN = ffmpegBin;
    childEnv.FFPROBE_BIN = ffprobeBin;
    childEnv.PATH = [nodeDir, ffmpegDir, childEnv.PATH || ''].join(path.delimiter);
  } else {
    let KNOWN_PY = process.env.SHUOHAO_PYTHON;
    if (!KNOWN_PY) {
      try {
        KNOWN_PY = JSON.parse(fs.readFileSync(path.join(__dirname, 'local-config.json'), 'utf8')).pythonPath;
      } catch { /* 无本地配置则用 PATH */ }
    }
    py = (KNOWN_PY && fs.existsSync(KNOWN_PY)) ? KNOWN_PY : (process.platform === 'win32' ? 'python' : 'python3');
  }
  // 子进程环境：强制 Python stdout/stderr 走 utf-8，避免 Windows GBK 管道下
  // server.py 打印 emoji 触发 UnicodeEncodeError 让服务秒退；同时清掉从宿主
  // （如 WorkBuddy）继承的 ELECTRON_RUN_AS_NODE，避免污染 python 派生的 node 子进程。
  delete childEnv.ELECTRON_RUN_AS_NODE;
  childEnv.PYTHONIOENCODING = 'utf-8';
  serverProc = spawn(py, [path.join(WEBAPP_DIR, 'server.py'), '--port', String(PORT)], {
    cwd: WEBAPP_DIR,
    windowsHide: true,
    stdio: ['ignore', 'pipe', 'pipe'],
    env: childEnv,
  });
  serverExited = false; // 每次拉起都从"还没退"开始，避免上一轮的状态污染判断
  const srvPid = serverProc.pid;
  const push = (d) => {
    const text = d.toString('utf8');
    serverLogTail.push(text);
    if (serverLogTail.length > 40) serverLogTail.shift();
    // 实时把 server 输出带 [SERVER] 标签打到控制台，和 electron 自身日志区分开
    text.split(/\r?\n/).forEach((ln) => { if (ln.trim()) logStep(`[SERVER pid=${srvPid}]`, ln); });
  };
  serverProc.stdout.on('data', push);
  serverProc.stderr.on('data', push);
  serverProc.on('exit', (code) => {
    serverExited = true;
    if (bootWaiting) {
      // 等待期内子进程就退出了 —— 它起不来。这里必须按退出码分流：
      // 旧版只认「以 code 0 正常退出 = 抢锁失败」，而 server.py 抢锁失败恰好就 return 出 0，
      // 于是「锁被占」和「启动即崩」两种完全不同的原因被塞进同一个错误框，害人往错方向查。
      bootWaiting = false;
      const tail = serverLogTail.join('');
      if (code === EXIT_LOCK_HELD) {
        dialog.showErrorBox(
          'Web 服务没起来：这个目录已有一个实例在跑',
          `python server.py 以 code ${code} 退出：.jobs/server.lock 被占用。\n` +
          `同一个 webapp 目录只允许一个服务进程（防双写 jobs.db、防抢同一产出目录），` +
          `这条独占是目录级的、与端口无关。\n` +
          `本次探测端口：${PORT}\n\n` +
          `两种办法：\n` +
          `  1) 让 local-config.json 的 port 指向正在跑的那个端口（复用，不新建进程）；\n` +
          `  2) 先停掉已有实例，再开桌面。\n\n` +
          tail
        );
      } else {
        dialog.showErrorBox(
          `Web 服务启动即退出（code ${code === null ? '被信号终止' : code}）`,
          `python server.py 还没开始监听端口就退出了，所以不是「锁被占」——那个会用 code ${EXIT_LOCK_HELD} 报。\n` +
          `常见原因：Python 解释器路径不对 / 依赖缺失 / 端口被别的程序占用 / 初始化异常。\n` +
          `本次端口：${PORT}\n` +
          `日志尾部如下（完整日志见 server 输出与 logs/ 目录）：\n\n` +
          tail
        );
      }
      app.exit(1);
      return;
    }
    if (win && code !== 0 && code !== null) {
      dialog.showErrorBox(
        '服务进程退出',
        `python server.py 退出（code ${code}）。\n\n${serverLogTail.join('')}`
      );
      app.quit();
    }
  });
}

function killServer() {
  // 只清理自己 spawn 的 serverProc。外部 8765（复用模式）不是我们启动的，
  // 上面可能挂着浏览器端正在跑的任务 —— taskkill /T /F 会把任务子树一起杀掉。
  const uniq = pidsToKill(serverProc, reusedServerPid);
  if (uniq.length === 0) return;
  uniq.forEach((pid) => {
    if (process.platform === 'win32') {
      // /T 连带杀掉 python 派生的 node/子任务进程，避免孤儿继续占 8765
      spawn('taskkill', ['/pid', String(pid), '/T', '/F'], { windowsHide: true, stdio: 'ignore' });
    } else if (pid) {
      try { process.kill(pid); } catch { /* already gone */ }
    }
  });
  serverProc = null;
  reusedServerPid = null;
}

// 「启动中」页：窗口一建好就显示，服务启动 / 主页面首次绘制期间不再是一片空白。
// 用 data: URL 而非独立 html 文件，内容纯静态、不加载任何外部资源。
// P165：从「一张纯文字卡片」改成同款骨架 —— 侧栏、标题栏、四张统计卡、任务列表行、底部进度。
// 理由：这台机器上是「窗口立刻出来、内容要等几十秒」，纯文字等待页看起来就是卡死；
// 骨架一出来，人一眼就知道界面在了、在填数据。皮肤按 localStorage 里那份走，和主站同一套变量。
const STARTUP_HTML = `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>木鱼工作室 · 短剧制作流水线</title><style>
:root{--bg:#0a0d12;--surface:#0f151c;--surface2:#141b24;--border:#1d2733;--accent:#39c2d7;--text:#eaf1f8;--text2:#8b9aa9;--radius:10px}
html[data-skin="amber"]{--bg:#0a0805;--surface:#12100a;--surface2:#171309;--border:#33290f;--accent:#f5b942;--text:#f4dda4;--text2:#a6915f}
html[data-skin="comic"]{--bg:#12131a;--surface:#1c1e2a;--surface2:#232637;--border:#0a0b10;--accent:#ffd21e;--text:#f6f6ff;--text2:#a4a8c4}
html[data-skin="console"]{--bg:#07090c;--surface:#0d1116;--surface2:#11161c;--border:#1b2430;--accent:#3ddc97;--text:#dfe7ef;--text2:#8b97a3}
html[data-skin="ember"]{--bg:#0d0705;--surface:#1a0d09;--surface2:#22120c;--border:#3d1a11;--accent:#ff6a3d;--text:#ffded2;--text2:#b78b79}
html[data-skin="film"]{--bg:#14100c;--surface:#1c1712;--surface2:#231c15;--border:#3a2f24;--accent:#e0a458;--text:#f2e8da;--text2:#a99985}
html[data-skin="neon"]{--bg:#08060f;--surface:#100a1c;--surface2:#160d26;--border:#2b1a47;--accent:#b17cff;--text:#efe9ff;--text2:#9c88c5}
html[data-skin="paper"]{--bg:#f1ece1;--surface:#fdfaf3;--surface2:#f5f0e5;--border:#d9d0bd;--accent:#8a6b3f;--text:#211c16;--text2:#62594c}
*{box-sizing:border-box}html,body{margin:0;height:100%;overflow:hidden;background:var(--bg);color:var(--text);
font-family:"Microsoft YaHei","Segoe UI",system-ui,sans-serif}
.app{display:flex;height:100%}
.sidebar{width:214px;flex:0 0 214px;background:var(--surface);border-right:1px solid var(--border);padding:18px 12px}
.logo{font-size:16px;font-weight:700;letter-spacing:1px;color:var(--accent2);
padding:2px 4px 16px;border-bottom:1px solid var(--border);margin-bottom:12px}
.nav{display:flex;flex-direction:column;gap:6px}
.nav div{display:flex;align-items:center;gap:10px;padding:9px 10px;border-radius:8px;font-size:13px;color:var(--text2)}
.nav div.on{background:var(--surface2);color:var(--text);box-shadow:inset 0 0 0 1px var(--border)}
.dot{width:16px;height:16px;border-radius:5px;background:var(--surface2);box-shadow:inset 0 0 0 1px var(--border);flex:0 0 16px}
.main{flex:1;display:flex;flex-direction:column;min-width:0}
.header{height:64px;flex:0 0 64px;display:flex;align-items:center;justify-content:space-between;
padding:0 22px;border-bottom:1px solid var(--border)}
.h1{font-size:17px;font-weight:600}
.sub{font-size:12px;color:var(--text2);margin-top:3px}
.pill{font-size:12px;color:var(--accent);border:1px solid color-mix(in srgb,var(--accent) 38%,transparent);
border-radius:999px;padding:5px 12px;display:flex;align-items:center;gap:8px}
.pill b{width:6px;height:6px;border-radius:50%;background:var(--accent);animation:pulse 1.2s ease-in-out infinite}
@keyframes pulse{0%,100%{opacity:.35;transform:scale(.85)}50%{opacity:1;transform:scale(1)}}
.content{flex:1;padding:20px 22px;overflow:hidden}
.cards{display:grid;grid-template-columns:repeat(4,1fr);gap:14px;margin-bottom:18px}
.card{background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);
padding:16px 16px 18px;position:relative;overflow:hidden}
.card:after{content:'';position:absolute;inset:0;
background:linear-gradient(100deg,transparent 32%,rgba(255,255,255,.07) 50%,transparent 68%);
animation:sweep 1.9s linear infinite}
@keyframes sweep{0%{transform:translateX(-100%)}100%{transform:translateX(100%)}}
.card .lab,.card .num,.l1,.l2,.st{background:var(--surface2);border-radius:5px}
.card .lab{height:11px;width:46%;margin-bottom:14px}
.card .num{height:26px;width:62%}
.list{background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);overflow:hidden}
.row{display:flex;align-items:center;gap:12px;padding:13px 16px;border-bottom:1px solid var(--border)}
.row:last-child{border-bottom:0}
.av{width:30px;height:30px;border-radius:8px;background:var(--surface2);flex:0 0 30px}
.lines{flex:1;display:flex;flex-direction:column;gap:7px}
.l1{height:11px;width:38%}.l2{height:9px;width:62%;opacity:.6}
.st{width:64px;height:18px;border-radius:9px;flex:0 0 64px}
.foot{flex:0 0 46px;display:flex;align-items:center;gap:14px;padding:0 22px;
border-top:1px solid var(--border);color:var(--text2);font-size:12px}
.bar{flex:1;height:4px;border-radius:4px;background:var(--surface2);overflow:hidden;position:relative}
.bar i{position:absolute;top:0;bottom:0;width:34%;
background:linear-gradient(90deg,transparent,var(--accent),transparent);animation:slide 1.5s ease-in-out infinite}
@keyframes slide{0%{transform:translateX(-110%)}100%{transform:translateX(330%)}}
.num2{font-variant-numeric:tabular-nums;color:var(--text)}
</style></head><body>
<div class="app">
 <div class="sidebar">
  <div class="logo">🎬 木鱼工作室</div>
  <div class="nav">
   <div class="on"><span class="dot"></span>概览</div>
   <div><span class="dot"></span>新建任务</div>
   <div><span class="dot"></span>任务列表</div>
   <div><span class="dot"></span>口播支路</div>
   <div><span class="dot"></span>创作库</div>
   <div><span class="dot"></span>配置</div>
   <div><span class="dot"></span>Skill 编辑</div>
  </div>
 </div>
 <div class="main">
  <div class="header">
   <div><div class="h1">概览</div><div class="sub">短剧制作全流程自动化</div></div>
   <div class="pill"><b></b>本地服务启动中</div>
  </div>
  <div class="content">
   <div class="cards">
    <div class="card"><div class="lab"></div><div class="num"></div></div>
    <div class="card"><div class="lab"></div><div class="num"></div></div>
    <div class="card"><div class="lab"></div><div class="num"></div></div>
    <div class="card"><div class="lab"></div><div class="num"></div></div>
   </div>
   <div class="list">
    <div class="row"><span class="av"></span><span class="lines"><span class="l1"></span><span class="l2"></span></span><span class="st"></span></div>
    <div class="row"><span class="av"></span><span class="lines"><span class="l1"></span><span class="l2"></span></span><span class="st"></span></div>
    <div class="row"><span class="av"></span><span class="lines"><span class="l1"></span><span class="l2"></span></span><span class="st"></span></div>
    <div class="row"><span class="av"></span><span class="lines"><span class="l1"></span><span class="l2"></span></span><span class="st"></span></div>
    <div class="row"><span class="av"></span><span class="lines"><span class="l1"></span><span class="l2"></span></span><span class="st"></span></div>
   </div>
  </div>
  <div class="foot">
   <span>已等 <span class="num2" id="sec">0.0</span> 秒 · 第 <span class="num2" id="att">1</span> 次探活</span>
   <div class="bar"><i></i></div>
   <span id="note">正在启动本地服务，端口就绪后自动切换</span>
  </div>
 </div>
</div>
<script>
// 皮肤与主站同一套 key，首帧就按用户上次那套画，切页不跳色
try{var _s=localStorage.getItem('shuohao.skin')||localStorage.getItem('lanes.skin')||'default';
document.documentElement.setAttribute('data-skin',_s);}catch(e){}
window.__bootTick=function(sec,att){
  try{document.getElementById('sec').textContent=Number(sec).toFixed(1);
  document.getElementById('att').textContent=att;}catch(e){}
};
window.__bootAtt=function(n){try{document.getElementById('att').textContent=n;}catch(e){}};
window.__bootNote=function(t){try{document.getElementById('note').textContent=t;}catch(e){}};
// 自己计一份秒数：主进程推 tick 要跨一次 executeJavaScript，首帧刚出来那几秒不一定通得过；
// 页面自己数最稳，不依赖主进程。
var _bt=Date.now();
setInterval(function(){
  var el=document.getElementById('sec');
  if(el) el.textContent=((Date.now()-_bt)/1000).toFixed(1);
},200);
</script>
</body></html>`;
const STARTUP_URL = 'data:text/html;charset=utf-8,' + encodeURIComponent(STARTUP_HTML);

// ── 报告/合集等站内 target="_blank" 链接 ──────────────────
// Electron 的 setWindowOpenHandler 一旦返回 deny 就「什么都不发生」。
// 旧代码只把外链交给系统浏览器、站内链接一律 deny，于是点「📄 报告」
// 完全没反应（不是 404、不是打不开，是连窗口都不弹）。这里给站内链接
// 显式开一个报告子窗口；外链仍走系统浏览器。
const auxWindows = new Set();
function openAuxWindow(url) {
  try {
    const child = new BrowserWindow({
      width: 1280, height: 860, minWidth: 760, minHeight: 520,
      title: 'Shuohao Studio · 报告',
      autoHideMenuBar: true,
      backgroundColor: '#f5f7fb',
      webPreferences: { sandbox: false, contextIsolation: true, nodeIntegration: false },
    });
    auxWindows.add(child);
    child.on('closed', () => auxWindows.delete(child));
    child.webContents.setWindowOpenHandler(({ url: u }) => routeWindowOpen(u));
    child.webContents.on('will-navigate', (e, u) => {
      if (u.startsWith(BASE) || u.startsWith('data:') || u.startsWith('about:blank')) return;
      e.preventDefault();
      shell.openExternal(u);
    });
    child.loadURL(url);
    logChan('AUX', '已打开报告子窗口', url);
  } catch (err) {
    logChan('AUX', '子窗口创建失败，改用系统浏览器', url, String(err));
    shell.openExternal(url);
  }
}
function routeWindowOpen(url) {
  if (url.startsWith(BASE)) openAuxWindow(url);
  else if (/^(https?:|mailto:)/i.test(url)) shell.openExternal(url);
  return { action: 'deny' };
}
function closeAuxWindows() {
  auxWindows.forEach(w => { try { if (!w.isDestroyed()) w.close(); } catch { /* ignore */ } });
  auxWindows.clear();
}

function createWindow() {
  logChan('RENDERER', '创建 BrowserWindow（先显示启动页）');
  win = new BrowserWindow({
    width: 1440,
    height: 900,
    minWidth: 1024,
    minHeight: 700,
    autoHideMenuBar: true,
    title: `Shuohao Studio · ${PROJECT_NAME}`,
    show: true,               // 立刻可见：不再等 ready-to-show（本机首次绘制曾慢到 14s）
    // P165：这一层是"首帧之前的底色"。原来是 #f5f7fb（亮），渲染器这次实测要 3.45 秒才出第一帧，
    // 前面就是一片刺眼的白，看着像没加载。八套皮肤七套是深色，默认就用深空底色；
    // 纸上档案用户会先看到一瞬深底再变浅，比白屏顶着好。
    backgroundColor: '#0a0d12',
    webPreferences: {
      // 显式关闭渲染进程 sandbox：避免 Pascal/Windows 下 sandbox 渲染进程初始化崩溃
      sandbox: false,
      contextIsolation: true,
      nodeIntegration: false,
      backgroundThrottling: false,
    },
  });
  win.once('ready-to-show', () => {
    if (win && !win.isDestroyed() && !win.isVisible()) win.show();
    logChan('RENDERER', 'ready-to-show，窗口已显示');
  });
  win.webContents.on('did-finish-load', () => {
    const url = win && !win.isDestroyed() ? win.webContents.getURL() : '(window closed)';
    logChan('RENDERER', 'did-finish-load', url);
    // 冒烟判定必须落在真正的 8765 主页，不能是启动页
    if (SMOKE && url.startsWith(BASE)) {
      console.log('SMOKE_OK');
      // Windows 下 GUI 子系统进程的 stdout 不可靠 → 同时落一个标记文件供自动化断言
      try { fs.writeFileSync(path.join(__dirname, 'smoke-ok.txt'), String(Date.now())); } catch {}
      setTimeout(() => app.quit(), 300);
    }
  });
  win.webContents.on('did-fail-load', (e, code, desc, url) => logChan('RENDERER', 'did-fail-load', code, desc, url));
  // 站内链接（报告/分镜/合集）开子窗口，外链交给系统浏览器
  win.webContents.setWindowOpenHandler(({ url }) => routeWindowOpen(url));
  win.webContents.on('will-navigate', (e, url) => {
    if (url.startsWith(BASE) || url.startsWith('data:') || url.startsWith('about:blank')) return;
    e.preventDefault();
    shell.openExternal(url);
  });
  win.loadURL(STARTUP_URL);
  win.on('closed', () => { closeAuxWindows(); win = null; });
}

function loadApp() {
  bootWaiting = false; // 过了等待期，之后子进程退出走常规错误分支
  if (!win || win.isDestroyed()) return;
  logChan('RENDERER', '服务就绪，切换到主页面', BASE);
  win.loadURL(BASE);
}

async function bootstrap() {
  logChan('MAIN', 'bootstrap 启动 | 实例', INSTANCE_TAG, '| cwd', WEBAPP_DIR);
  if (IS_PACKAGED) {
    const stats = syncProject({
      templateDir: PROJECT_TEMPLATE_DIR,
      targetDir: RUN_PROJECT_DIR,
      versionFile: path.join(DATA_HOME, 'project.version'),
      version: app.getVersion(),
    });
    logChan('MAIN', '项目模板同步', JSON.stringify(stats), '→', RUN_PROJECT_DIR);
  }
  // 先把窗口弹出来（启动页），避免「双击之后十几秒没反应」的观感；
  // 服务健康检查在后台继续，就绪后再由 loadApp() 切到主页面。
  createWindow();
  // P165：骨架页底部显示「第几次探活」。秒数由页面自己数（渲染器首帧要 1–3 秒，
  // 跨 executeJavaScript 推时间戳那几秒不一定通得过），主进程只负责推这个次数。
  const _bootT0 = Date.now();
  let _bootAtt = 1;
  const _bootTimer = setInterval(() => {
    try {
      if (win && !win.isDestroyed()) {
        win.webContents.executeJavaScript(
          `window.__bootAtt && window.__bootAtt(${_bootAtt})`, true).catch(() => {});
      }
    } catch { /* ignore */ }
  }, 500);
  const stopBootTimer = () => { try { clearInterval(_bootTimer); } catch { /* ignore */ } };
  const bootNote = (t) => {
    try {
      if (win && !win.isDestroyed()) {
        win.webContents.executeJavaScript(
          `window.__bootNote && window.__bootNote(${JSON.stringify(String(t))})`, true).catch(() => {});
      }
    } catch { /* ignore */ }
  };
  logStep('bootstrap: 检查 ' + PORT + ' 健康状态');
  // 1) 已有服务 → 复用；2) 没有 → 拉起并等健康检查
  if (!(await checkHealth())) {
    _bootAtt += 1;
    logChan('MAIN', PORT + ' 无响应 → 自行拉起 python 服务');
    bootNote('端口暂无响应，正在拉起本地服务…');
    startServer();
    bootWaiting = true;
    logChan('SERVER', '已 spawn 子进程 pid =', serverProc && serverProc.pid);
    const deadline = Date.now() + 40000;
    while (!(await checkHealth())) {
      _bootAtt += 1;
      // serverProc 在子进程退出后不会被置空（只有 killServer 才置空），
      // 旧判据 `!serverProc` 永远不成立 —— 死条件，等于白等满 40 秒。
      // 真正的"它已经走了"由 exit 事件的 serverExited 表达（那种情况 exit 处理器
      // 会先弹框并 app.exit(1)，这里只是兜底，避免退出期间再空转一轮）。
      if (serverExited || Date.now() > deadline) {
        dialog.showErrorBox(
          'Web 服务启动失败',
          `40s 内 http://127.0.0.1:${PORT} 未就绪。\n` +
          '可以先用 webapp/start-webapp.bat 走浏览器方案排查。\n\n' +
          serverLogTail.join('')
        );
        app.exit(1);
        return;
      }
      await new Promise((r) => setTimeout(r, 1000));
    }
    logChan('MAIN', PORT + ' 健康检查通过，服务就绪');
  } else {
    logChan('REUSE', '复用已有 ' + PORT + ' 服务（不新建进程，退出时不清理它）');
    // P165：查 PID 只为日志与退出清理，以前 await 它 —— netstat -ano 本机实测 3.46 秒，
    // 等于白让主页面多等三秒多。改成不挡路：先切页面，PID 回来再补一行日志。
    findListenerPid(PORT).then((pid) => {
      reusedServerPid = pid;
      logChan('REUSE', '被复用服务 PID =', pid || '(未知)');
    }).catch(() => { /* 查不到只是日志少一行 */ });
  }
  stopBootTimer();
  bootNote('服务已就绪，正在打开界面…');
  // P165：启动页至少要露一下。清过缓存后服务 1 秒内就绪，骨架一闪而过反而像"闪屏"；
  // 默认压 600 ms，可用 SHUOHAO_BOOT_MIN_MS=0 关掉、或调大看更久的骨架。
  const _bootMin = Math.max(0, parseInt(process.env.SHUOHAO_BOOT_MIN_MS || '600', 10) || 0);
  const _left = _bootMin - (Date.now() - _bootT0);
  if (_left > 0) await new Promise((r) => setTimeout(r, _left));
  loadApp();
}

// 渲染进程崩溃接管：不再静默消失（这是"闪一下就没了"的直接原因）
let rendererReloadCount = 0;
app.on('render-process-gone', (event, webContents, details) => {
  logChan('RENDERER', '进程崩溃 GONE:', JSON.stringify(details));
  if (win && !win.isDestroyed() && rendererReloadCount < 2) {
    rendererReloadCount += 1;
    dialog.showErrorBox(
      '界面渲染进程崩溃',
      `原因：${details.reason || 'unknown'}\n` +
      '正在尝试自动重新加载（最多 2 次）。\n' +
      '若反复崩溃，请改用 webapp/start-webapp.bat 走浏览器方案。\n' +
      `诊断日志：${LOG_FILE}`
    );
    try { win.webContents.reload(); } catch { /* ignore */ }
  } else if (win && !win.isDestroyed()) {
    dialog.showErrorBox('界面渲染进程反复崩溃', `原因：${details.reason || 'unknown'}\n请改用 start-webapp.bat 浏览器方案。\n日志：${LOG_FILE}`);
    app.quit();
  }
});

app.whenReady().then(bootstrap);
app.on('window-all-closed', () => app.quit());
app.on('before-quit', killServer);
