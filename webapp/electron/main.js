// Shuohao Studio 桌面壳（Electron）
// 设计原则：100% 向后兼容——本文件只是「可选外壳」，server.py / 浏览器访问方式完全不受影响。
//   1) 8765 端口已有 webapp 在跑 → 直接复用，不开第二个服务进程；
//   2) 没在跑 → 以子进程拉起 `python server.py --port 8765`（cwd=webapp/）；
//   3) 窗口先显示「启动中」页，服务健康检查通过后再加载主页面（避免十几秒无窗口）。
//   4) Electron/服务起不来 → 弹错误框并退出，用户仍可走 start-webapp.bat 浏览器方案。
// 冒烟模式：`npx electron . --smoke` → 主页面加载成功后输出 SMOKE_OK 并自动退出（供自动化验证）。

const { app, BrowserWindow, dialog, shell } = require('electron');
const { spawn } = require('child_process');
const http = require('http');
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

const PORT = 8765;
const BASE = `http://127.0.0.1:${PORT}`;
const SMOKE = process.argv.includes('--smoke');

let win = null;
let serverProc = null;
let reusedServerPid = null; // 复用模式下被复用服务的 PID：仅用于日志展示，退出时绝不清理（外部服务可能有正在跑的任务）
let serverLogTail = []; // 服务启动日志尾部（出错时展示）

function checkHealth(timeoutMs = 1500) {
  return new Promise((resolve) => {
    const req = http.get(`${BASE}/api/jobs`, (res) => {
      res.resume();
      resolve(res.statusCode === 200);
    });
    req.on('error', () => resolve(false));
    req.setTimeout(timeoutMs, () => { req.destroy(); resolve(false); });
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
const STARTUP_HTML = `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>短剧制作流水线</title><style>
*{box-sizing:border-box}html,body{margin:0;height:100%}
body{display:flex;align-items:center;justify-content:center;background:#f5f7fb;
font-family:"Microsoft YaHei","Segoe UI",sans-serif;color:#243045}
.card{text-align:center;padding:40px 56px;border-radius:16px;background:#fff;
box-shadow:0 8px 30px rgba(30,50,90,.10);min-width:360px}
h1{font-size:22px;margin:0 0 10px;font-weight:600}
p{font-size:14px;color:#6b7893;margin:0 0 22px;line-height:1.7}
.bar{height:5px;border-radius:5px;background:#e8edf7;overflow:hidden}
.bar>i{display:block;height:100%;width:35%;border-radius:5px;background:#4f7cff;
animation:slide 1.4s ease-in-out infinite}
@keyframes slide{0%{transform:translateX(-100%)}100%{transform:translateX(320%)}}
small{display:block;margin-top:16px;color:#9aa6bd;font-size:12px}
</style></head><body><div class="card">
<h1>短剧制作流水线</h1><p>正在启动本地服务，请稍候…<br>窗口已就绪，页面稍后自动切换。</p>
<div class="bar"><i></i></div><small>日志目录：${LOG_DIR}</small>
</div></body></html>`;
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
    backgroundColor: '#f5f7fb',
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
  logStep('bootstrap: 检查 8765 健康状态');
  // 1) 已有服务 → 复用；2) 没有 → 拉起并等健康检查
  if (!(await checkHealth())) {
    logChan('MAIN', '8765 无响应 → 自行拉起 python 服务');
    startServer();
    logChan('SERVER', '已 spawn 子进程 pid =', serverProc && serverProc.pid);
    const deadline = Date.now() + 40000;
    while (!(await checkHealth())) {
      if (!serverProc || Date.now() > deadline) {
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
    logChan('MAIN', '8765 健康检查通过，服务就绪');
  } else {
    logChan('REUSE', '复用已有 8765 服务（不新建进程，退出时不清理它）');
    // 只记 PID 用于排障日志；外部服务由它自己的启动者负责停止。
    reusedServerPid = await findListenerPid(PORT);
    logChan('REUSE', '被复用服务 PID =', reusedServerPid || '(未知)');
  }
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
