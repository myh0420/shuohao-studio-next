#!/usr/bin/env node
// render-orientation-report.mjs —— 把「统一方位检视器」渲染成第 ⑧ 步静态报告
//
// 用法：node render-orientation-report.mjs <runDir> [--out <file>]
//   runDir : 含 storyboard/board.json 的 run 目录；staging/staging.json 可选
//   默认把自包含 HTML 写到 stdout，供 board.py::_render_run_reports 落盘。
//
// 设计约束（2026-11-29）：
//   · file:// 双击必须能看 —— 零 fetch、零跨文件 import、数据与逻辑全内联；
//   · 以 apps/canvas/orientation.html 为模板，绘图 UI 逻辑只有一份，不在本文件复制；
//   · orientation-core.js 去掉 export 后整段内联（纯函数，零依赖）；
//   · 缺 staging.json 时出「无站位基准」简版：明示不猜坐标，且不抛错、不连累整步报告。
import { readFileSync, writeFileSync } from 'node:fs';
import { join, dirname, resolve, basename } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const CORE_REL = join('src', 'orientation-core.js');
const TEMPLATE = join(HERE, 'orientation.html');

// boot() 的静态替身：读内联数据，不请求任何接口。
// 保留服务版全部交互（场次下拉、段列表、点选叠加、canvas 俯视图）。
const STATIC_BOOT = `function boot() {
  const sel = $('run-select');
  sel.innerHTML = '<option value="snapshot">本 run（静态快照）</option>';
  sel.disabled = true;
  state.board = __BOARD__; state.staging = __STAGING__;
  $('status').textContent = state.staging
    ? '基准：staging.json（真实坐标）'
    : '⚠ 无 staging.json：只显示文字，不猜坐标';
  state.scenes = sceneList(state.board, state.staging);
  const s2 = $('scene-select'); s2.innerHTML = '';
  state.scenes.forEach((s) => {
    const o = document.createElement('option');
    o.value = s.ep + ':' + s.scene;
    o.textContent = s.label + (s.hasBase ? '' : ' ⚠无基准');
    s2.appendChild(o);
  });
  s2.onchange = selectScene;
  if (state.scenes.length) selectScene();
  else { $('segments').innerHTML = '<span class="muted">没有分镜段</span>'; draw(null); }
}`;

function opt(name, def = '') {
  const i = process.argv.indexOf(name);
  return i >= 0 ? (process.argv[i + 1] || def) : def;
}

function readJson(p) {
  try {
    const v = JSON.parse(readFileSync(p, 'utf8'));
    return v && typeof v === 'object' ? v : null;
  } catch {
    return null;
  }
}

// JSON 内嵌进 <script> 前把 '<' 转成 \u003c，避免数据里的 </script> 提前闭合标签。
function inlineJson(v) {
  return JSON.stringify(v === undefined ? null : v).replace(/</g, '\\u003c');
}

function escText(s) {
  return String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
}

/** 生成单文件 HTML。缺 board.json 时给空壳；缺 staging.json 时给简版。 */
export function buildOrientationHtml(runDir) {
  const board = readJson(join(runDir, 'storyboard', 'board.json')) || { episodes: [] };
  const staging = readJson(join(runDir, 'staging', 'staging.json')); // 缺失 → null，不伪造
  let html = readFileSync(TEMPLATE, 'utf8');

  // 1) 去掉 module import，改成内联 core + 内联数据
  const importLine = "import { deriveSceneView, segmentsForScene, sceneList } from './src/orientation-core.js';";
  if (!html.includes(importLine)) {
    throw new Error('orientation.html 模板结构变了：找不到 core import 锚点');
  }
  const core = readFileSync(join(HERE, CORE_REL), 'utf8').replace(/^export\s+/gm, '');
  const data = `const __BOARD__ = ${inlineJson(board)};\nconst __STAGING__ = ${inlineJson(staging)};\n`;
  html = html.replace(importLine, core + '\n' + data);

  // 2) inline module → 普通 script（file:// 下即便没有 import 也稳妥）
  html = html.replace('<script type="module">', '<script>');

  // 3) boot() 换成静态版（用正向先行断言锁定函数结束，避免误截内部闭合括号）
  const bootRe = /async function boot\(\) \{[\s\S]*?\n\}(?=\nwindow\.addEventListener)/;
  if (!bootRe.test(html)) {
    throw new Error('orientation.html 模板结构变了：找不到 boot() 锚点');
  }
  html = html.replace(bootRe, STATIC_BOOT);

  // 4) 标题带上 run 名，双击即知是哪部小说
  html = html.replace('<b>统一方位检视器</b>',
    `<b>统一方位检视器 · ${escText(basename(resolve(runDir)))}</b>`);

  return html;
}

function main() {
  const pos = process.argv.slice(2).filter((a) => !a.startsWith('--'));
  const runDir = pos[0];
  if (!runDir) {
    console.error('用法: node render-orientation-report.mjs <runDir> [--out <file>]');
    process.exit(2);
  }
  const html = buildOrientationHtml(runDir);
  const out = opt('--out', '');
  if (out) writeFileSync(out, html, 'utf8');
  else process.stdout.write(html);
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) main();
