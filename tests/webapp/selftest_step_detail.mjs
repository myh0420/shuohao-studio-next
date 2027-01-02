#!/usr/bin/env node
// ── 步骤行详情摘要回归自测 ──────────────────────────────────────────
// 背景：⑨ 视频失败时 stderr 前几行是「异步兜底已启用 / 生成预算 240s /
// 使用模型[1/3]」等启动提示，前端取第一行当摘要 → 真实 HTTP 503 被吞，
// 步骤行只显示无害提示。本自测用真实 core.js + jobs.js + 最小 DOM 垫片，
// 断言失败/告警步骤的摘要优先挑错误行，且两处渲染口径一致。
//
// 跑法：node tests/webapp/selftest_step_detail.mjs
// 退出码 0 = 全过；非 0 = 有断言失败。

import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const STATIC = path.resolve(__dirname, '..', '..', 'webapp', 'static');

// ── 最小 DOM 垫片（core.js / jobs.js 顶层有 querySelectorAll/addEventListener）──
const sandbox = {
  document: { querySelectorAll: () => [], addEventListener() {}, getElementById: () => null },
  window: { location: { origin: 'http://127.0.0.1:8765', href: 'http://127.0.0.1:8765/' }, addEventListener() {} },
  localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  navigator: { language: 'zh-CN' },
  fetch: async () => ({ ok: true, json: async () => ({}) }),
  setInterval: () => 0, clearInterval() {}, setTimeout: () => 0, clearTimeout() {},
  // esc 生产代码定义在 wizard.js（页面加载顺序在 core.js 之后）；本自测只加载
  // core.js+jobs.js，故注入同款实现，否则 stepRowHtml 会 ReferenceError。
  esc: (s) => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'),
  console,
};
sandbox.globalThis = sandbox;
vm.createContext(sandbox);
// P190：jobs.js 已拆成 6 个文件，_plogRows 在 jobs-progress.js 里。
// 顺序 = index.html 的 <script> 顺序；sandbox 是同一个 vm context，符号互相可见。
for (const f of ['core.js', 'jobs.js', 'jobs-progress.js', 'jobs-list-detail.js',
                 'jobs-actions-modal.js', 'jobs-log.js', 'jobs-params-misc.js']) {
  vm.runInContext(fs.readFileSync(path.join(STATIC, f), 'utf8'), sandbox, { filename: f });
}

let passed = 0;
const failures = [];
function ok(cond, msg) {
  if (cond) { passed++; console.log('  ✓ ' + msg); }
  else { failures.push(msg); console.log('  ✗ ' + msg); }
}
function eq(a, b, msg) { ok(a === b, `${msg}（期望 ${JSON.stringify(b)}，实际 ${JSON.stringify(a)}）`); }

// 真实的 ⑨ 队列满 stderr（线上复现原文）
const QUEUE_FULL_STDERR = [
  '异步兜底已启用：mode=async callback=http://127.0.0.1:8765/api/image-callback',
  '生成预算 240s',
  '使用模型[1/3]: agnes-video-2.5-flash',
  '[warn] 首帧模式失败，回落文生视频：上游视频队列已满',
  'HTTP 503 upstream_queue_full retry_after_sec=30',
  '[fallback] 模型 agnes-video-2.5-flash 失败：上游视频队列已满',
].join('\n');

console.log('\n[1] stepDetailLine —— 跳过启动提示，挑错误行');
{
  const f = sandbox.stepDetailLine;
  ok(typeof f === 'function', 'core.js 暴露 stepDetailLine 全局函数');
  const got = f({ status: 'warn', stderr: QUEUE_FULL_STDERR }, 80);
  ok(got.includes('[warn]'), 'warn 步骤摘要含真正的 [warn] 错误行');
  ok(!got.includes('异步兜底已启用'), '摘要不含启动提示');
  ok(!got.includes('生成预算'), '摘要不含生成预算提示');

  // HTTP 400 场景：跳过 POST 行与尝试 Key 行
  const e = f({ status: 'error', stderr: '尝试 Key: k0\nPOST apihub.agnes-ai.com/v1/videos\nHTTP 400 invalid_request' }, 80);
  ok(e.includes('HTTP 400'), 'error 步骤摘要含 HTTP 400');
  ok(!e.includes('POST'), '摘要不含请求行');

  // 首行本身是错误时保持原行为
  eq(f({ status: 'fail', stderr: 'HTTP 500 boom\n后续行' }, 80), 'HTTP 500 boom', '首行即错误时原样返回');

  // 没有错误特征 → 回落首行
  eq(f({ status: 'warn', stderr: '普通告警\n另一行' }, 80), '普通告警', '无错误特征回落首行');

  // 成功步骤不挑错误行（避免正常输出被 stderr 里的日志污染）
  eq(f({ status: 'ok', stderr: '启动提示\n[warn] 暗藏' }, 80), '启动提示', 'ok 步骤仍取首行');

  // stdout 兜底 / 空值 / 截断 / 不改入参
  eq(f({ status: 'error', stdout: 'HTTP 429 too many requests' }, 80), 'HTTP 429 too many requests', 'stderr 空时用 stdout');
  eq(f({ status: 'warn', stderr: '', stdout: '' }, 80), '', '空输入输出空串');
  ok(f({ status: 'warn', stderr: QUEUE_FULL_STDERR }, 20).length <= 20, 'limit 截断生效');
  const step = { status: 'warn', stderr: QUEUE_FULL_STDERR };
  const snapshot = JSON.stringify(step);
  f(step, 80);
  eq(JSON.stringify(step), snapshot, '纯函数不改入参');
}

console.log('\n[2] stepRowModel —— 详情弹窗执行记录行');
{
  const m = sandbox.stepRowModel({ name: '⑨视频-E01-01', status: 'warn', stderr: QUEUE_FULL_STDERR });
  eq(m.icon, '△', 'warn 图标是 △');
  ok(m.err.includes('[warn]'), '行内摘要显示 [warn] 错误行');
  ok(!m.err.includes('异步兜底已启用'), '行内摘要不含启动提示');
  ok(m.tip.includes('HTTP 503'), 'title 仍保留完整 stderr');
  const mOk = sandbox.stepRowModel({ name: '①大纲', status: 'ok', stderr: '' });
  eq(mOk.err, '', '成功步骤无摘要');
}

console.log('\n[3] _plogRows —— 进度日志面板行');
{
  const rows = sandbox._plogRows({ steps: [
    { name: '⑨视频-E01-01', status: 'warn', stderr: QUEUE_FULL_STDERR },
    { name: '⑨视频-E01-02', status: 'error', stderr: '启动提示\nHTTP 400 invalid_request' },
  ] });
  eq(rows.length, 2, '两行都渲染');
  ok(rows[0].text.includes('[warn]'), 'warn 行显示 [warn] 错误行');
  ok(!rows[0].text.includes('异步兜底已启用'), 'warn 行不含启动提示');
  ok(rows[1].text.includes('HTTP 400'), 'error 行显示 HTTP 400');
  ok(!rows[1].text.includes('启动提示'), 'error 行不含启动提示');
}

console.log('\n[4] 步骤图标配色 —— 成功绿 / 失败红 / 告警橙 / 跳过灰');
{
  const tone = (status) => sandbox.stepRowModel({ name: 'X', status, stderr: '' }).tone;
  eq(tone('ok'), 'var(--success)', '成功 → 绿');
  eq(tone('fail'), 'var(--danger)', '失败 → 红');
  eq(tone('error'), 'var(--danger)', 'error → 红');
  eq(tone('warn'), 'var(--warning)', '告警 → 橙');
  eq(tone('timeout'), 'var(--warning)', '超时 → 橙');
  eq(tone('running'), 'var(--accent)', '运行中 → 蓝');
  eq(tone('skip'), 'var(--text2)', '跳过 → 灰');
  eq(tone('cancelled'), 'var(--text2)', '已取消 → 灰');

  const htmlOk = sandbox.stepRowHtml(sandbox.stepRowModel({ name: '①大纲', status: 'ok' }));
  ok(htmlOk.includes('class="sr-icon" style="color:var(--success)"'), '成功行渲染出绿色对钩');
  ok(htmlOk.includes('✓'), '成功行图标是 ✓');
  const htmlFail = sandbox.stepRowHtml(sandbox.stepRowModel({ name: '⑨视频', status: 'fail' }));
  ok(htmlFail.includes('color:var(--danger)'), '失败行渲染出红色');
  ok(htmlFail.includes('✗'), '失败行图标是 ✗');
  // 兼容老调用：模型没有 tone 时回落默认灰，不能出现 color:undefined
  const legacy = sandbox.stepRowHtml({ icon: '✓', name: '老调用' });
  ok(!legacy.includes('undefined'), '缺省 tone 不产生 color:undefined');
}

console.log('\n[5] 构建号两处一致（不硬编码具体值）');
{
  const core = fs.readFileSync(path.join(STATIC, 'core.js'), 'utf8');
  const bj = JSON.parse(fs.readFileSync(path.join(STATIC, 'app-build.json'), 'utf8'));
  const m = core.match(/const APP_BUILD\s*=\s*'([^']+)'/);
  ok(!!m, 'core.js 能读到 APP_BUILD 常量');
  eq(m && m[1], bj.build, 'APP_BUILD 与 app-build.json 一致');
}

console.log('\n' + '='.repeat(64));
if (failures.length) {
  console.log(`步骤详情摘要自测：${passed} 通过 / ${failures.length} 失败`);
  failures.forEach(f => console.log('  ✗ ' + f));
  process.exit(1);
}
console.log(`步骤详情摘要自测：${passed} 通过 / 0 失败`);
