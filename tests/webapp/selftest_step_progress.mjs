#!/usr/bin/env node
// ── 步进节点归属 + 进度入口回归自测 ─────────────────────────────────
// 背景：步骤编号重排后（圣经卡 ⑥→③ 前移、其后顺延），STEP_NODES 的 match
// 前缀仍是旧编号，整段错位：圣经卡跑完 ③* 步骤却被 art(/^③/) 当成「④美术
// 已完成」，用户看到实心圆点但美术内容根本没生成；详情弹窗又只有静态提示、
// 没有「继续下一步」按钮。本自测用真实 wizard.js + 最小 DOM 垫片，断言：
//   1) 每类真实步骤名归到正确节点（含旧编号残留的 ⑥锚点串 等）
//   2) stepProgressOf 在真实 run 合并步骤上算出正确的「下一步」
//   3) stepNextBoxHtml 产出「继续下一步」按钮，且 jid 插值正确
//   4) 节点状态用最近一次真跑过的任务为准（历史 skip/失败不钉死）
//
// 跑法：node tests/webapp/selftest_step_progress.mjs
// 退出码 0 = 全过；非 0 = 有断言失败。

import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const STATIC = path.resolve(__dirname, '..', '..', 'webapp', 'static');

// wizard.js 顶层有 document.addEventListener，需最小垫片；纯函数本身不碰 DOM。
const sandbox = {
  document: { querySelectorAll: () => [], addEventListener() {}, getElementById: () => null, createElement: () => ({ style: { cssText: '' } }) },
  window: { location: { origin: 'http://127.0.0.1:8765', href: 'http://127.0.0.1:8765/' }, addEventListener() {} },
  localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  navigator: { language: 'zh-CN' },
  fetch: async () => ({ ok: true, json: async () => ({}) }),
  setInterval: () => 0, clearInterval() {}, setTimeout: () => 0, clearTimeout() {},
  console,
  // esc 生产代码定义在 core.js（页面加载顺序在 wizard.js 之前）；
  // 本自测只加载 wizard.js，需手动注入同款实现。
  esc: (s) => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'),
};
sandbox.globalThis = sandbox;
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(path.join(STATIC, 'wizard.js'), 'utf8'), sandbox, { filename: 'wizard.js' });

let passed = 0;
const failures = [];
function ok(cond, msg) {
  if (cond) { passed++; console.log('  ✓ ' + msg); }
  else { failures.push(msg); console.log('  ✗ ' + msg); }
}
function eq(a, b, msg) { ok(a === b, `${msg}（期望 ${JSON.stringify(b)}，实际 ${JSON.stringify(a)}）`); }

// STEP_NODES 是 const（词法声明），不挂到 sandbox 全局，需在上下文里求值取出。
const STEP_NODES = vm.runInContext('STEP_NODES', sandbox);
const ownersOf = name => STEP_NODES.filter(st => st.match({ name })).map(st => st.key);

console.log('\n[1] 真实步骤名归属（每个名字只归一个节点，杜绝错位）');
{
  const cases = [
    ['①大纲(AGNES生成)', 'project'],
    ['①设定锚(都市现实悬疑→modern)', 'project'],
    ['⓪编排自检', 'project'],
    ['②角色', 'characters'],
    ['②角色档案(LLM填充)', 'characters'],
    ['③圣经卡-陆沉', 'assets_chars'],
    ['③gen-陆沉(front-full)', 'assets_chars'],
    ['③ten-view-陆沉', 'assets_chars'],
    ['③设定-陆沉', 'assets_chars'],
    ['③十视图补跑后自检-陆沉', 'assets_chars'],
    ['③角色生成已取消-陆沉', 'assets_chars'],
    ['⑥锚点串-陆沉', 'assets_chars'],   // 旧编号残留：必须归圣经卡，不是站位
    ['⑥服化道校验-陆沉', 'assets_chars'],
    ['⑥群体-陆沉', 'assets_chars'],
    ['⑥出图引擎自检', 'assets_chars'],
    ['④美术设定(LLM填充)', 'art'],
    ['④b补登图片引用', 'art'],
    ['④b场景道具(缺图)', 'art'],
    ['④c场景图归位', 'art'],
    ['⑤剧本(LLM填充)', 'script'],
    ['⑤剧本补拍(收尾)', 'script'],
    ['⑥站位', 'storyboard_pre'],
    ['⑦分镜(沿用)', 'storyboard'],
    ['⑧关键帧-01', 'keyframes'],
    ['⑩QC分层阻断', 'qc'],
    ['⑩漂移检测', 'qc'],
    ['⑨视频-E01-01', 'videos'],
    ['⑪合集', 'concat'],
    ['⑫成片', 'finalize'],
    ['⑧报告 · report.html', null],   // 无条件步骤，不归任何节点
  ];
  for (const [name, want] of cases) {
    const got = ownersOf(name);
    if (want === null) {
      eq(got.length, 0, `「${name}」不归任何节点`);
    } else {
      eq(got.length, 1, `「${name}」只归一个节点`);
      ok(got[0] === want, `「${name}」归 ${want}（实际 ${got.join(',') || '无'}）`);
    }
  }
}

console.log('\n[2] 错位回归：旧 match 会把圣经卡当美术');
{
  eq(ownersOf('③圣经卡-陆沉')[0], 'assets_chars', '圣经卡不再被 art 节点误吃');
  eq(ownersOf('④美术设定(LLM填充)')[0], 'art', '美术不再被 script 节点误吃');
  eq(ownersOf('⑤剧本(LLM填充)')[0], 'script', '剧本不再被站位节点误吃');
  eq(ownersOf('⑥站位')[0], 'storyboard_pre', '站位不再被圣经卡节点误吃');
}

console.log('\n[3] stepProgressOf —— 真实 run：只跑到圣经卡');
{
  const { stepProgressOf } = sandbox;
  // fa3145ec（assets_chars）合并集：③圣经卡跑完，美术未跑；这是用户截图现场。
  const merged = [
    { name: '①大纲(沿用)', status: 'ok', _jid: 'fa3145ec', _at: '2026-11-27 16:11:00' },
    { name: '②角色', status: 'ok', _jid: 'b4f86962', _at: '2026-11-27 15:56:00' },
    { name: '⑥锚点串-陆沉', status: 'ok', _jid: 'fa3145ec', _at: '2026-11-27 16:11:00' },
    { name: '③圣经卡-陆沉', status: 'ok', _jid: 'fa3145ec', _at: '2026-11-27 16:11:00' },
    { name: '③ten-view-陆沉', status: 'ok', _jid: 'fa3145ec', _at: '2026-11-27 16:11:00' },
    { name: '⑧报告 · report.html', status: 'ok', _jid: 'fa3145ec', _at: '2026-11-27 16:11:00' },
  ];
  const p = stepProgressOf(merged);
  eq(p.activeIdx, 3, 'activeIdx=3（④美术）');
  eq(p.activeKey, 'art', '下一步 activeKey=art');
  eq(p.prevKey, 'assets_chars', '已完成到 assets_chars（③圣经卡）');
  eq(p.activeStatus, 'pending', '④美术状态=pending（旧实现会误报 done）');
  eq(p.allDone, false, '未全部完成');
  ok(p.doneCount >= 2, `doneCount>=2（实际 ${p.doneCount}）`);
  eq(p.statuses[0], 'done', '①大纲 done');
  eq(p.statuses[2], 'done', '③圣经卡 done');
  eq(p.statuses[3], 'pending', '④美术 pending（关键：不能再显示已完成）');
}

console.log('\n[4] stepNextBoxHtml —— 继续下一步按钮');
{
  const { stepProgressOf, stepNextBoxHtml } = sandbox;
  const merged = [
    { name: '①大纲(沿用)', status: 'ok', _jid: 'e4fe72ca', _at: '2026-11-27 15:38:00' },
    { name: '②角色', status: 'ok', _jid: 'b4f86962', _at: '2026-11-27 15:56:00' },
    { name: '③圣经卡-陆沉', status: 'ok', _jid: 'fa3145ec', _at: '2026-11-27 16:11:00' },
  ];
  const html = stepNextBoxHtml(stepProgressOf(merged), 'e4fe72ca');
  ok(html.includes('继续下一步'), '含「继续下一步」文案');
  ok(html.includes("nextStep('assets_chars')"), '按钮 nextStep 参数是已完成节点 assets_chars');
  ok(html.includes('runWizardStage(\'e4fe72ca\',\'art\''), '「只跑本步」按钮指向 art，jid 插值正确');
  ok(html.includes('④ 美术'), '显示下一步标签「④ 美术」');
}

console.log('\n[5] stepProgressOf —— 失败节点优先重跑');
{
  const merged = [
    { name: '①大纲', status: 'ok', _jid: 'j0', _at: '2026-11-27 09:00:00' },
    { name: '②角色', status: 'ok', _jid: 'j0', _at: '2026-11-27 09:00:00' },
    { name: '③圣经卡-陆沉', status: 'ok', _jid: 'j1', _at: '2026-11-27 10:00:00' },
    { name: '④美术设定(LLM填充)', status: 'ok', _jid: 'j1', _at: '2026-11-27 10:00:00' },
    { name: '④美术设定(LLM填充)', status: 'fail', _jid: 'j2', _at: '2026-11-27 11:00:00' },
  ];
  const p = sandbox.stepProgressOf(merged);
  eq(p.activeKey, 'art', 'active 停在失败的 art');
  eq(p.activeStatus, 'fail', 'activeStatus=fail');
  const html = sandbox.stepNextBoxHtml(p, 'j2');
  ok(html.includes('重跑本步'), '失败态给「重跑本步」按钮');
  ok(html.includes('runWizardStage(\'j2\',\'art\''), '重跑指向 art，jid 正确');
}

console.log('\n[6] 全部完成');
{
  const merged = STEP_NODES.filter(s => s.key !== 'concat' && s.key !== 'finalize').map((st, i) => ({
    name: ({ project: '①大纲', characters: '②角色', assets_chars: '③圣经卡-陆沉', art: '④美术设定',
             script: '⑤剧本', storyboard_pre: '⑥站位', storyboard: '⑦分镜',
             keyframes: '⑧关键帧-01', qc: '⑩漂移检测', videos: '⑨视频-E01-01' })[st.key],
    status: 'ok', _jid: 'j' + i, _at: '2026-11-27 10:00:0' + (i % 10),
  }));
  merged.push({ name: '⑪合集', status: 'ok', _jid: 'j10', _at: '2026-11-27 10:00:10' });
  merged.push({ name: '⑫成片', status: 'ok', _jid: 'j11', _at: '2026-11-27 10:00:11' });
  const p = sandbox.stepProgressOf(merged);
  eq(p.allDone, true, '12 步全跑完 → allDone');
  ok(sandbox.stepNextBoxHtml(p, 'j0').includes('全部 12 步已完成'), '全完成态文案');
}

console.log('\n[7] renderStepStepper —— 详情弹窗确实插入进度框');
{
  // 独立 DOM 垫片：wizBar 存在于一个父容器里，支持 insertBefore / createElement。
  const wizBar = { id: 'wizBar', innerHTML: '', parentNode: null, dataset: {} };
  const parent = { children: [], insertBefore(node, ref) {
    const i = this.children.indexOf(ref);
    this.children.splice(i < 0 ? this.children.length : i, 0, node);
    node.parentNode = this;
  } };
  wizBar.parentNode = parent;
  parent.children.push(wizBar);
  let created = null;
  const dom = {
    querySelectorAll: () => [], addEventListener() {},
    getElementById: id => (id === 'wizBar' ? wizBar : null),
    createElement: () => {
      created = { id: '', style: { cssText: '' }, innerHTML: '' };
      return created;
    },
  };
  const sb = {
    document: dom,
    window: { location: { origin: 'http://127.0.0.1:8765' }, addEventListener() {} },
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    navigator: { language: 'zh-CN' },
    fetch: async () => ({ ok: true, json: async () => ({}) }),
    setInterval: () => 0, clearInterval() {}, setTimeout: () => 0, clearTimeout() {},
    console,
  };
  sb.globalThis = sb;
  vm.createContext(sb);
  vm.runInContext(fs.readFileSync(path.join(STATIC, 'wizard.js'), 'utf8'), sb, { filename: 'wizard.js' });
  sb.renderStepStepper({ id: 'e4fe72ca', output: 'output\\run-1795759960-e4fe72ca' });
  ok(!!created, '创建了进度框元素');
  eq(created && created.id, 'wizNextBox', '进度框 id=wizNextBox');
  ok(parent.children.indexOf(created) < parent.children.indexOf(wizBar), '进度框插在 wizBar 之前');
  ok(wizBar.innerHTML.includes('runWizardStage'), '12 节点仍渲染了 ▶ 单跑按钮');
  eq(parent.children.filter(c => c.id === 'wizNextBox').length, 1, '只插一个进度框，不重复');
}

console.log('\n' + '='.repeat(64));
if (failures.length) {
  console.log(`步进进度自测：${passed} 通过 / ${failures.length} 失败`);
  failures.forEach(f => console.log('  ✗ ' + f));
  process.exit(1);
}
console.log(`步进进度自测：${passed} 通过 / 0 失败`);
