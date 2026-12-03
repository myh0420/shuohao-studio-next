#!/usr/bin/env node
// ── 桌面端退出不得杀外部 8765 服务（P0-1 回归自测）─────────────────
// 背景：main.js 退出时把「复用模式下接管的外部服务 PID」也 taskkill /T /F，
// 关一次窗口就杀掉浏览器端正在跑的整棵任务进程树。
// 纯函数 pidsToKill 落在独立 cjs 模块（不 require electron），node 可直接测。
// 跑法：node tests/webapp/selftest_electron_cleanup.mjs

import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(__dirname, '..', '..');

let passed = 0;
const failures = [];
function ok(cond, msg) {
  if (cond) { passed++; console.log('  ✓ ' + msg); }
  else { failures.push(msg); console.log('  ✗ ' + msg); }
}
function eq(a, b, msg) { ok(a === b, `${msg}（期望 ${JSON.stringify(b)}，实际 ${JSON.stringify(a)}）`); }

// ── [1] 纯函数行为 ───────────────────────────────────────────────────
console.log('\n[1] pidsToKill —— 只清理自己 spawn 的服务');
{
  const mod = { exports: {} };
  const ctx = { module: mod, exports: mod.exports, console };
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(ROOT, 'webapp', 'electron', 'cleanup.cjs'), 'utf8'),
                  ctx, { filename: 'cleanup.cjs' });
  const fn = mod.exports.pidsToKill;
  ok(typeof fn === 'function', 'cleanup.cjs 导出 pidsToKill');

  eq(JSON.stringify(fn({ pid: 1234, killed: false }, 9999)), '[1234]',
     '自己 spawn 的 pid 保留，外部 reused pid 被忽略');
  eq(JSON.stringify(fn({ pid: 1234, killed: true }, 9999)), '[]',
     '已 killed 的进程不再重复杀');
  eq(JSON.stringify(fn(null, 9999)), '[]', '没有自启服务时清理清单为空');
  eq(JSON.stringify(fn(undefined, undefined)), '[]', '空参数安全');
  eq(JSON.stringify(fn({ pid: 0, killed: false }, 0)), '[]', '0 号 pid 视为无效');
  eq(JSON.stringify(fn({ pid: 1234, killed: false }, null)), '[1234]', '外部 pid 为空不影响自启服务');
  const once = fn({ pid: 1234, killed: false }, 1234);
  eq(JSON.stringify(once), '[1234]', '外部 pid 与自启 pid 相同也只留一个');
}

// ── [2] main.js 接线：killServer 用的是纯函数，不再 push reused pid ────
console.log('\n[2] main.js 接线');
{
  const src = fs.readFileSync(path.join(ROOT, 'webapp', 'electron', 'main.js'), 'utf8');
  ok(src.includes("require('./cleanup.cjs')"), 'main.js 引入 cleanup.cjs');
  const m = src.match(/function killServer\(\)\s*\{([\s\S]*?)\n\}/);
  ok(!!m, '找到 killServer 函数体');
  if (m) {
    ok(m[1].includes('pidsToKill('), 'killServer 调用 pidsToKill');
    ok(!m[1].includes('pids.push(reusedServerPid)'), 'killServer 不再把外部 pid 塞进清理清单');
    ok(m[1].includes('pidsToKill(serverProc, reusedServerPid)'),
       '外部 pid 仅作为参数传入（展示用），不参与清理');
  }
  ok(!/退出时一并\s*taskkill/.test(src), 'bootstrap 注释不再宣称退出时清理外部服务');
}

// ── [3] 构建号两处一致（不硬编码具体值）──────────────────────────────
console.log('\n[3] 构建号一致');
{
  const core = fs.readFileSync(path.join(ROOT, 'webapp', 'static', 'core.js'), 'utf8');
  const bj = JSON.parse(fs.readFileSync(path.join(ROOT, 'webapp', 'static', 'app-build.json'), 'utf8'));
  const mm = core.match(/const APP_BUILD\s*=\s*'([^']+)'/);
  ok(!!mm, 'core.js 能读到 APP_BUILD');
  eq(mm && mm[1], bj.build, 'APP_BUILD 与 app-build.json 一致');
}

console.log('\n' + '='.repeat(64));
if (failures.length) {
  console.log(`桌面端进程清理自测：${passed} 通过 / ${failures.length} 失败`);
  failures.forEach(f => console.log('  ✗ ' + f));
  process.exit(1);
}
console.log(`桌面端进程清理自测：${passed} 通过 / 0 失败`);
