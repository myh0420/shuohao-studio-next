#!/usr/bin/env node
// ── 任务列表小说名渲染回归自测 ────────────────────────────────────────
// 任务卡片以前只显示 job id + run 目录名，分不清哪条任务是哪本小说。
// core.js::jobCardHtml 现在把后端下发的 novel_title 显示在标题里（📖 前缀）。
// 本自测用真实 core.js + 最小 DOM 垫片，断言：有小说名时显示、无则不显示、
// HTML 转义防注入、任务 id 仍在、签名纳入 novel_title。
//
// 跑法：node tests/webapp/selftest_novel_title.mjs

import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const STATIC = path.resolve(__dirname, '..', '..', 'webapp', 'static');

const sandbox = {
  document: { querySelectorAll: () => [], addEventListener() {}, getElementById: () => null },
  window: { location: { origin: 'http://127.0.0.1:8765', href: 'http://127.0.0.1:8765/' }, addEventListener() {} },
  localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  navigator: { language: 'zh-CN' },
  fetch: async () => ({ ok: true, json: async () => ({}) }),
  setInterval: () => 0, clearInterval() {}, setTimeout: () => 0, clearTimeout() {},
  console,
  // esc 定义在 wizard.js，浏览器里与 core.js 共享全局作用域；这里补等价实现
  esc: (s) => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'),
};
sandbox.globalThis = sandbox;
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(path.join(STATIC, 'core.js'), 'utf8'), sandbox, { filename: 'core.js' });

let passed = 0;
const failures = [];
function ok(cond, msg) {
  if (cond) { passed++; console.log('  ✓ ' + msg); }
  else { failures.push(msg); console.log('  ✗ ' + msg); }
}

const base = {
  id: '3177050e', status: 'done', output: 'output\\run-1795765467-3177050e',
  started_at: '2026-11-27 15:44:27', novel_title: '平安如意渡仙途',
  child_count: 1, run_kind: 'main', fallbacks_enabled: false,
};

console.log('\n[1] jobCardHtml —— 小说名显示');
{
  const html = sandbox.jobCardHtml(base, false, 1, false, { check: false });
  ok(html.includes('📖 平安如意渡仙途'), '有小说名时标题显示 📖 书名');
  ok(html.includes('job-novel'), '小说名带独立样式类');
  ok(html.includes('3177050e'), '任务 id 仍显示');
}
console.log('\n[2] 无小说名 / 转义');
{
  const noTitle = { ...base, novel_title: '' };
  const html = sandbox.jobCardHtml(noTitle, false, 0, false, { check: false });
  ok(!html.includes('job-novel'), '无小说名时不显示小说名 span');
  ok(html.includes('3177050e'), '无小说名时任务 id 仍显示');

  const evil = { ...base, novel_title: '<img src=x onerror=alert(1)>' };
  const h2 = sandbox.jobCardHtml(evil, false, 0, false, { check: false });
  ok(!h2.includes('<img src=x'), '小说名里的 HTML 被转义（防注入）');
  ok(h2.includes('&lt;img'), '转义后保留为实体文本');
}
console.log('\n[3] 签名纳入 novel_title');
{
  const sig = sandbox.jobsListSignature;
  const a = sig([base]);
  const b = sig([{ ...base, novel_title: '另一本书' }]);
  ok(a !== b, '小说名变化 → 签名变化（卡片会重绘）');
  ok(sig([base]) === a, '相同数据签名稳定');
}

console.log('\n' + '='.repeat(60));
if (failures.length) {
  console.log(`任务列表小说名渲染自测：${passed} 通过 / ${failures.length} 失败`);
  failures.forEach(f => console.log('  ✗ ' + f));
  process.exit(1);
}
console.log(`任务列表小说名渲染自测：${passed} 通过 / 0 失败`);
