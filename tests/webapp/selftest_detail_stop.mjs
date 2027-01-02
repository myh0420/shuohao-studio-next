#!/usr/bin/env node
// ── 任务详情弹窗「⏹ 停止本任务」回归自测 ────────────────────────────
// 背景：详情弹窗原本没有停止入口，只能关掉弹窗回任务列表点「⏹ 停止」。
// 本次把同一个停止动作接进弹窗，并守住两个坑：
//   1) DELETE 对「已结束」任务是删除记录，弹窗常开时任务可能刚好跑完 →
//      停止前必须先 GET 查状态，不能直接 DELETE；
//   2) 弹窗操作区不能每 2s 整块重建（会打断点击/丢 hover），必须就地按缓存更新。
// 跑法：node tests/webapp/selftest_detail_stop.mjs
// 退出码 0 = 全过；非 0 = 有断言失败。

import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const STATIC = path.resolve(__dirname, '..', '..', 'webapp', 'static');

let fetched = [];
let fetchImpl = async () => ({ ok: true, json: async () => ({}) });
const toasts = [];
const slots = {};

function makeSlot() {
  const s = { _html: '', writes: 0 };
  Object.defineProperty(s, 'innerHTML', {
    get() { return this._html; },
    set(v) { this._html = String(v); this.writes++; },
  });
  return s;
}
for (const id of ['detailStopSlot', 'detailRestartSlot']) slots[id] = makeSlot();

const sandbox = {
  document: {
    querySelectorAll: () => [],
    addEventListener() {},
    getElementById: (id) => slots[id] || null,
    createElement: () => ({ id: '', innerHTML: '', style: { cssText: '' } }),
    body: { appendChild() {} },
  },
  window: { location: { origin: 'http://127.0.0.1:8765', href: 'http://127.0.0.1:8765/' }, addEventListener() {} },
  localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  navigator: { language: 'zh-CN' },
  fetch: async (url, opts) => { fetched.push([url, opts]); return fetchImpl(url, opts); },
  setInterval: () => 0, clearInterval() {}, setTimeout: () => 0, clearTimeout() {},
  confirm: () => true,
  esc: (s) => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'),
  console,
};
sandbox.globalThis = sandbox;
vm.createContext(sandbox);
// P190：jobs.js 已拆 6 个文件，detailStopHtml 在 jobs-list-detail.js
for (const f of ['core.js', 'jobs.js', 'jobs-progress.js', 'jobs-list-detail.js',
                 'jobs-actions-modal.js', 'jobs-log.js', 'jobs-params-misc.js']) {
  vm.runInContext(fs.readFileSync(path.join(STATIC, f), 'utf8'), sandbox, { filename: f });
}
// 生产 toast 要操作页面节点，这里只收集文案；函数声明是可覆盖的全局属性。
sandbox.toast = (msg, type) => toasts.push([String(msg), type]);

let passed = 0;
const failures = [];
function ok(cond, msg) {
  if (cond) { passed++; console.log('  ✓ ' + msg); }
  else { failures.push(msg); console.log('  ✗ ' + msg); }
}
function eq(a, b, msg) { ok(a === b, `${msg}（期望 ${JSON.stringify(b)}，实际 ${JSON.stringify(a)}）`); }
const lastToast = () => (toasts.length ? toasts[toasts.length - 1][0] : '');
function reset() { fetched = []; toasts.length = 0; }
const job = (status, steps = [], extra = {}) => Object.assign({ id: 'j1', status, steps, output: '' }, extra);

console.log('\n[1] detailStopHtml —— 只在任务仍活着时显示停止入口');
{
  const f = sandbox.detailStopHtml;
  ok(typeof f === 'function', 'jobs-list-detail.js 暴露 detailStopHtml 纯函数');
  const h = f(job('running'));
  ok(h.includes('stopJobFromDetail'), 'running 详情渲染出停止按钮');
  ok(h.includes('停止本任务'), 'running 按钮文案为「停止本任务」');
  ok(h.includes('data-fake="0"'), 'running 标记为非强制停止');
  eq(f(job('done')), '', 'done 任务不显示停止按钮');
  eq(f(job('error')), '', 'error 任务不显示停止按钮');
  eq(f(job('cancelled')), '', '真取消（无 running 步骤）不显示停止按钮');
  const fake = f(job('cancelled', [{ status: 'running', name: '⑨视频' }]));
  ok(fake.includes('强制停止'), 'cancelled + running 步骤 → 强制停止');
  ok(fake.includes('data-fake="1"'), '强制停止标记 data-fake=1');
  ok(f(job('running', [{ status: 'ok' }])).includes('停止本任务'), '有已完成步骤不影响 running 判定');
  eq(f(null), '', '空 job 不渲染、不抛错');
  eq(f(job('running', null)).includes('停止本任务'), true, 'steps 为 null 时按无步骤处理');
  const src = job('running'); const snap = JSON.stringify(src);
  f(src); eq(JSON.stringify(src), snap, '纯函数不改入参');
}

console.log('\n[2] detailRestartHtml —— 终态才给重启入口');
{
  const f = sandbox.detailRestartHtml;
  eq(f(job('running')), '', 'running 不显示重启');
  eq(f(job('done')), '', 'done 不显示重启');
  const e = f(job('error'));
  ok(e.includes('restartJob'), 'error 显示重启按钮');
  ok(e.includes('🔄 重启续跑'), '重启按钮文案正确');
  ok(f(job('cancelled')).includes('restartJob'), 'cancelled 显示重启按钮');
  const stage = f(job('cancelled', [], { run_kind: 'stage', stage_plan: ['video'] }));
  ok(stage.includes('分步子任务'), '分步子任务写明只重跑点名阶段');
  ok(stage.includes('video'), '重启范围列出阶段名');
  eq(f(null), '', '空 job 不渲染');
}

console.log('\n[3] requestStopJob —— 先查状态，绝不误删已完成任务');
{
  const f = sandbox.requestStopJob;
  const btn = () => ({ disabled: false, textContent: '⏹ 停止本任务', style: { display: '' } });

  reset();
  fetchImpl = async () => ({ ok: true, json: async () => job('done') });
  eq(await f('j1', btn()), false, '已完成任务返回 false（未发停止）');
  eq(fetched.length, 1, '只发了一次 GET 状态查询');
  eq(fetched[0][1], undefined, '查询是 GET（无 method 参数）');
  ok(lastToast().includes('无需停止'), '提示任务已结束，无需停止');

  reset();
  let delBody = null;
  fetchImpl = async (url, opts) => {
    if (opts && opts.method === 'DELETE') { delBody = [url, opts]; return { ok: true, json: async () => ({ ok: true, action: 'cancelled' }) }; }
    return { ok: true, json: async () => job('running') };
  };
  const b1 = btn();
  eq(await f('j1', b1), true, 'running 任务返回 true');
  eq(fetched.length, 2, 'GET 查状态 + DELETE 停止，共 2 次请求');
  eq(delBody && delBody[0], '/api/job/j1', 'DELETE 命中正确的任务接口');
  eq(delBody && delBody[1].method, 'DELETE', '第二次请求是 DELETE');
  ok(lastToast().includes('已请求停止'), '提示已请求停止且产物保留');
  eq(b1.style.display, 'none', '停止成功后按钮就地隐藏');

  reset();
  fetchImpl = async (url, opts) => {
    if (opts && opts.method === 'DELETE') return { ok: true, json: async () => ({ ok: true, action: 'cancelled' }) };
    return { ok: true, json: async () => job('cancelled', [{ status: 'running' }]) };
  };
  eq(await f('j1', btn()), true, '假停止（cancelled+running 步骤）仍发强制停止');
  ok(fetched.some(x => x[1] && x[1].method === 'DELETE'), '假停止确实走到了 DELETE');

  reset();
  fetchImpl = async () => ({ ok: false, json: async () => ({ error: '任务不存在' }) });
  const b2 = btn();
  eq(await f('j1', b2), false, 'GET 失败不发 DELETE');
  eq(fetched.length, 1, '失败时只有一次 GET');
  ok(lastToast().includes('停止失败'), 'GET 失败提示停止失败');
  eq(b2.disabled, false, '失败后按钮恢复可点');
  eq(b2.textContent, '⏹ 停止本任务', '失败后按钮文案复原');

  reset();
  fetchImpl = async (url, opts) => {
    if (opts && opts.method === 'DELETE') return { ok: false, json: async () => ({ error: '停止失败：worker 忙' }) };
    return { ok: true, json: async () => job('running') };
  };
  const b3 = btn();
  eq(await f('j1', b3, '⏹ 强制停止'), false, 'DELETE 失败返回 false');
  ok(lastToast().includes('worker 忙'), '透出后端错误原因');
  eq(b3.textContent, '⏹ 强制停止', '失败后按传入文案复原（不丢强制停止语义）');
}

console.log('\n[4] refreshDetail —— 操作区就地切换、内容不变不重绘');
{
  slots.detailStopSlot.writes = 0;
  slots.detailRestartSlot.writes = 0;
  sandbox.refreshDetail(job('running'));
  ok(slots.detailStopSlot.innerHTML.includes('停止本任务'), 'running 首轮写入停止按钮');
  eq(slots.detailRestartSlot.innerHTML, '', 'running 不写重启按钮');
  const w1 = [slots.detailStopSlot.writes, slots.detailRestartSlot.writes];

  sandbox.refreshDetail(job('running'));
  const w2 = [slots.detailStopSlot.writes, slots.detailRestartSlot.writes];
  eq(w2[0], w1[0], '数据没变时停止区一次都不重写');
  eq(w2[1], w1[1], '数据没变时重启区一次都不重写');

  sandbox.refreshDetail(job('cancelled'));
  eq(slots.detailStopSlot.innerHTML, '', '任务转取消后停止按钮就地消失');
  ok(slots.detailRestartSlot.innerHTML.includes('重启续跑'), '取消后重启按钮就地出现');

  const w3 = [slots.detailStopSlot.writes, slots.detailRestartSlot.writes];
  sandbox.refreshDetail(job('cancelled'));
  ok(slots.detailStopSlot.writes === w3[0], '终态重复轮询不重写停止区');
  eq(w3[0], w2[0] + 1, '状态变化时停止区确实被更新过');
}

console.log('\n[5] 弹窗首帧确实带停止入口');
{
  const overlay = { id: '', style: { cssText: '' }, innerHTML: '' };
  sandbox.document.createElement = () => overlay;
  reset();
  fetchImpl = async () => ({ ok: true, json: async () => job('running') });
  await sandbox.showJobDetail('j1');
  ok(overlay.innerHTML.includes('id="detailStopSlot"'), '详情弹窗模板含停止按钮槽位');
  ok(overlay.innerHTML.includes('stopJobFromDetail'), '首帧 HTML 就渲染停止按钮');
  ok(overlay.innerHTML.includes('id="detailRestartSlot"'), '详情弹窗模板含重启按钮槽位');
  sandbox.closeJobDetail();
}

console.log('\n[5b] 错误文本必须转义（存储型 XSS）');
{
  const overlay = { id: '', style: { cssText: '' }, innerHTML: '' };
  sandbox.document.createElement = () => overlay;
  reset();
  const evil = '<img src=x onerror=alert(1)>';
  fetchImpl = async () => ({ ok: true, json: async () =>
    Object.assign(job('error'), { errors: [evil, '第二条<div>bad</div>'] }) });
  await sandbox.showJobDetail('j1');
  ok(!overlay.innerHTML.includes('<img src=x onerror'), 'stderr 里的 img 标签没有被原样注入');
  ok(!overlay.innerHTML.includes('<div>bad</div>'), '第二条错误里的 div 也被转义');
  ok(overlay.innerHTML.includes('&lt;img src=x onerror'), '错误文本以实体形式展示');
  ok(overlay.innerHTML.includes('<br>'), '多条错误之间仍用 <br> 分隔（可读）');
  sandbox.closeJobDetail();
}

console.log('\n[6] 构建号两处一致（不硬编码具体值）');
{
  const core = fs.readFileSync(path.join(STATIC, 'core.js'), 'utf8');
  const bj = JSON.parse(fs.readFileSync(path.join(STATIC, 'app-build.json'), 'utf8'));
  const m = core.match(/const APP_BUILD\s*=\s*'([^']+)'/);
  ok(!!m, 'core.js 能读到 APP_BUILD 常量');
  eq(m && m[1], bj.build, 'APP_BUILD 与 app-build.json 一致');
}

console.log('\n' + '='.repeat(64));
if (failures.length) {
  console.log(`详情弹窗停止按钮自测：${passed} 通过 / ${failures.length} 失败`);
  failures.forEach(f => console.log('  ✗ ' + f));
  process.exit(1);
}
console.log(`详情弹窗停止按钮自测：${passed} 通过 / 0 失败`);
