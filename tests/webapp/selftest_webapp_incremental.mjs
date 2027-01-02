#!/usr/bin/env node
// ── 详情弹窗「执行记录」增量刷新回归自测 ─────────────────────────────
// 背景：详情弹窗和向导面板的步骤列表曾被每 2s 整块 innerHTML 重建，
// 表现为「弹出来以后整个区域一闪一闪」。本自测用真实前端代码
// （webapp/static/core.js + jobs.js + wizard.js）+ 一个最小 DOM 垫片，
// 断言「内容没变的行，一个 DOM 节点都不被销毁重建」。
//
// 跑法：node scripts/selftest_webapp_incremental.mjs
// 退出码 0 = 全过；非 0 = 有断言失败。

import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const STATIC = path.resolve(__dirname, '..', '..', 'webapp', 'static');

// ── 最小 DOM 垫片 ────────────────────────────────────────────────
const VOID_TAGS = new Set(['br', 'img', 'hr', 'input', 'meta', 'link']);

function decodeEntities(s) {
  return s.replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&lt;/g, '<')
          .replace(/&gt;/g, '>').replace(/&nbsp;/g, ' ').replace(/&amp;/g, '&');
}
function escapeText(s) {
  return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

class TextNode {
  constructor(data) { this.nodeType = 3; this.data = String(data); this.parentElement = null; }
  get textContent() { return this.data; }
  set textContent(v) { this.data = String(v); }
}

class Element {
  constructor(tagName) {
    this.nodeType = 1;
    this.tagName = String(tagName || 'div').toUpperCase();
    this.childNodes = [];
    this.parentElement = null;
    this.attrs = {};
    this.style = {};
    this.scrollTop = 0;
    this.scrollHeight = 0;
    this.clientHeight = 0;
  }
  get children() { return this.childNodes.filter(n => n.nodeType === 1); }
  get firstChild() { return this.childNodes[0] || null; }
  get lastElementChild() { const c = this.children; return c[c.length - 1] || null; }
  get className() { return this.attrs.class || ''; }
  set className(v) { this.attrs.class = v; }
  // 表单控件属性：input 的 value / checked（真实 DOM 里是元素属性，不是 attr 字符串）
  get id() { return this.attrs.id || ''; }
  set id(v) { this.attrs.id = String(v); }
  get value() { return this.attrs.value != null ? this.attrs.value : ''; }
  set value(v) { this.attrs.value = String(v); }
  get checked() { return 'checked' in this.attrs; }
  set checked(v) { if (v) this.attrs.checked = ''; else delete this.attrs.checked; }
  get classList() {
    const self = this;
    return {
      contains(c) { return String(self.attrs.class || '').split(/\s+/).includes(c); },
    };
  }
  get isConnected() {
    let p = this;
    while (p.parentElement) p = p.parentElement;
    return !!p.__isRoot;
  }
  appendChild(node) {
    if (node.parentElement) node.parentElement.removeChild(node);
    node.parentElement = this;
    this.childNodes.push(node);
    return node;
  }
  removeChild(node) {
    const i = this.childNodes.indexOf(node);
    if (i >= 0) this.childNodes.splice(i, 1);
    node.parentElement = null;
    return node;
  }
  remove() { if (this.parentElement) this.parentElement.removeChild(this); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
  removeAttribute(k) { delete this.attrs[k]; }
  set innerHTML(html) {
    this.childNodes = [];
    parseHTML(String(html)).forEach(n => this.appendChild(n));
  }
  get innerHTML() { return this.childNodes.map(serialize).join(''); }
  get textContent() {
    return this.childNodes.map(n => (n.nodeType === 3 ? n.data : n.textContent)).join('');
  }
  set textContent(v) {
    this.childNodes = [];
    this.appendChild(new TextNode(v));
  }
  insertAdjacentHTML(pos, html) {
    if (pos !== 'beforeend') throw new Error('垫片只支持 beforeend：' + pos);
    parseHTML(String(html)).forEach(n => this.appendChild(n));
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  querySelectorAll(sel) {
    const want = String(sel).trim();
    if (!want.startsWith('.')) throw new Error('垫片只支持 class 选择器：' + sel);
    const cls = want.slice(1);
    const out = [];
    const walk = (n) => {
      for (const c of n.children) {
        if (String(c.attrs.class || '').split(/\s+/).includes(cls)) out.push(c);
        walk(c);
      }
    };
    walk(this);
    return out;
  }
}

function serialize(node) {
  if (node.nodeType === 3) return escapeText(node.data);
  const attrs = Object.entries(node.attrs).map(([k, v]) => ` ${k}="${String(v).replace(/"/g, '&quot;')}"`).join('');
  const style = Object.entries(node.style).filter(([, v]) => v !== '' && v != null)
    .map(([k, v]) => `${k}:${v}`).join(';');
  const styleAttr = style ? ` style="${style.replace(/"/g, '&quot;')}"` : '';
  return `<${node.tagName.toLowerCase()}${attrs}${styleAttr}>${node.childNodes.map(serialize).join('')}</${node.tagName.toLowerCase()}>`;
}

// 够用的 HTML 解析器：标签 + 属性 + 文本；我们生成的片段都是良构的。
function parseHTML(html) {
  const root = new Element('root');
  const stack = [root];
  let i = 0;
  const top = () => stack[stack.length - 1];
  while (i < html.length) {
    const lt = html.indexOf('<', i);
    if (lt < 0) {
      const txt = html.slice(i);
      if (txt) top().appendChild(new TextNode(decodeEntities(txt)));
      break;
    }
    if (lt > i) {
      const txt = html.slice(i, lt);
      const node = new TextNode(decodeEntities(txt));
      top().appendChild(node);
    }
    if (html.startsWith('</', lt)) {
      const gt = html.indexOf('>', lt);
      const name = html.slice(lt + 2, gt).trim().toLowerCase();
      for (let k = stack.length - 1; k > 0; k--) {
        if (stack[k].tagName.toLowerCase() === name) { stack.length = k; break; }
      }
      i = gt + 1;
      continue;
    }
    // 开始标签
    const m = /^<([a-zA-Z][a-zA-Z0-9-]*)/.exec(html.slice(lt));
    if (!m) { i = lt + 1; continue; }
    const tag = m[1].toLowerCase();
    let p = lt + m[0].length;
    const el = new Element(tag);
    while (p < html.length) {
      while (p < html.length && /\s/.test(html[p])) p++;
      if (html[p] === '>') { p++; break; }
      if (html[p] === '/' && html[p + 1] === '>') { p += 2; break; }
      const am = /^([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*(=\s*("([^"]*)"|'([^']*)'|([^\s"'>]+)))?/.exec(html.slice(p));
      if (!am) { p++; continue; }
      const name = am[1];
      const val = am[4] !== undefined ? am[4] : (am[5] !== undefined ? am[5] : (am[6] !== undefined ? am[6] : ''));
      el.setAttribute(name, decodeEntities(val));
      p += am[0].length;
    }
    top().appendChild(el);
    if (!VOID_TAGS.has(tag) && !html.slice(lt, p).endsWith('/>')) stack.push(el);
    i = p;
  }
  // 必须拷一份：调用方（innerHTML setter）会 appendChild → removeChild 会 splice 这个数组
  return root.childNodes.slice();
}

// document 垫片
const registry = new Map();
const docRoot = new Element('html');
docRoot.__isRoot = true;
const _listeners = new Map();
const document = {
  addEventListener(type, fn) {
    if (!_listeners.has(type)) _listeners.set(type, []);
    _listeners.get(type).push(fn);
  },
  removeEventListener(type, fn) {
    const a = _listeners.get(type) || [];
    const i = a.indexOf(fn);
    if (i >= 0) a.splice(i, 1);
  },
  dispatchEvent(evt) {
    const a = _listeners.get(evt.type) || [];
    for (const fn of a.slice()) fn(evt);
    return true;
  },
  createElement(tag) { return new Element(tag); },
  getElementById(id) { return registry.get(id) || null; },
  querySelector(sel) { return docRoot.querySelector(sel); },
  querySelectorAll(sel) { return docRoot.querySelectorAll(sel); },
  body: docRoot,
};
// 触发一次 input 事件（模拟用户手动改了输入框）
function fireInput(el) {
  document.dispatchEvent({ type: 'input', target: el });
}
function mount(id, el) {
  el.setAttribute('id', id);
  registry.set(id, el);
  docRoot.appendChild(el);
  return el;
}

// ── 载入真实前端代码 ────────────────────────────────────────────
const sandbox = {
  document,
  window: { location: { origin: 'http://127.0.0.1:8765', href: 'http://127.0.0.1:8765/' }, addEventListener() {} },
  localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  navigator: { language: 'zh-CN' },
  fetch: async () => ({ ok: true, json: async () => ({}) }),
  setInterval: () => 0,
  clearInterval: () => {},
  setTimeout: () => 0,
  clearTimeout: () => {},
  console,
};
sandbox.globalThis = sandbox;
vm.createContext(sandbox);
// P190：jobs.js 已拆 6 个文件（顺序 = index.html 的 <script> 顺序）
for (const f of ['core.js', 'jobs.js', 'jobs-progress.js', 'jobs-list-detail.js',
                 'jobs-actions-modal.js', 'jobs-log.js', 'jobs-params-misc.js', 'wizard.js']) {
  const code = fs.readFileSync(path.join(STATIC, f), 'utf8');
  vm.runInContext(code, sandbox, { filename: f });
}

// ── 断言工具 ────────────────────────────────────────────────────
let passed = 0;
const failures = [];
function ok(cond, msg) {
  if (cond) { passed++; console.log('  ✓ ' + msg); }
  else { failures.push(msg); console.log('  ✗ ' + msg); }
}
function eq(a, b, msg) { ok(a === b, `${msg}（期望 ${JSON.stringify(b)}，实际 ${JSON.stringify(a)}）`); }

// ── 1. 详情弹窗执行记录：增量静默 ───────────────────────────────
console.log('\n[1] patchDetailSteps —— 执行记录列表增量更新');
{
  const box = mount('detailStepsBox', new Element('div'));
  const steps = [
    { name: '①大纲', status: 'ok', stderr: '' },
    { name: '②角色', status: 'running', stderr: '' },
    { name: '④美术', status: 'skip', stderr: '本次运行 stage_plan 不含 art，该段产物未重做' },
  ];
  sandbox.patchDetailSteps(steps);
  eq(box.children.length, 3, '首屏渲染出 3 行');
  const r0 = box.children[0], r1 = box.children[1], r2 = box.children[2];
  ok(!!box.children[1].querySelector('.sr-icon'), '行内带 .sr-icon（可定点改）');
  // 行内容完整性：图标/名称/错误摘要三个槽位必须都在，且名称文本正确。
  // （向导面板曾因多参数 appendChild 静默丢掉节点、名称整列空白，这里一并守住。）
  ok(!!r0.querySelector('.sr-name'), '行内带 .sr-name（名称槽位存在）');
  ok(!!r0.querySelector('.sr-err'), '行内带 .sr-err（错误摘要槽位存在）');
  eq(r0.querySelector('.sr-name')?.textContent, '①大纲', '行内显示步骤名称');
  ok(box.textContent.includes('②角色'), '步骤列表容器文本里能看到步骤名');

  // 第二轮：只有第 2 步 running→ok
  const steps2 = [
    { name: '①大纲', status: 'ok', stderr: '' },
    { name: '②角色', status: 'ok', stderr: '' },
    { name: '④美术', status: 'skip', stderr: '本次运行 stage_plan 不含 art，该段产物未重做' },
  ];
  sandbox.patchDetailSteps(steps2);
  eq(box.children.length, 3, '行数不变');
  ok(box.children[0] === r0 && box.children[1] === r1 && box.children[2] === r2,
     '变化的行也没有被销毁重建（三个行节点引用保持不变）');
  eq(box.children[1].querySelector('.sr-icon').textContent, '✓', '运行中的图标就地改成 ✓');
  eq(r1.querySelector('.sr-icon').style.color, 'var(--success)',
     'running→ok 时图标配色就地变成成功绿（不留蓝色）');

  // 第三轮：追加一步
  const steps3 = steps2.concat([{ name: '⑤剧本', status: 'ok', stderr: '' }]);
  sandbox.patchDetailSteps(steps3);
  eq(box.children.length, 4, '新步骤追加到末尾');
  ok(box.children[0] === r0 && box.children[3] !== r1, '旧行仍是原节点，新行是新增节点');

  // 第四轮：步骤清空重写（重启）→ 允许整块重建
  sandbox.patchDetailSteps([{ name: '①大纲', status: 'running', stderr: '' }]);
  eq(box.children.length, 1, '步骤被清空重写后行数正确');

  // 第五轮：失败步骤补「重出」按钮（步骤名需命中 stepRegenTarget 的形态）
  sandbox.patchDetailSteps([{ name: '③ten-view-陆沉', status: 'fail', stderr: 'HTTP 401' }]);
  const row = box.children[0];
  ok(!!row.querySelector('.sr-regen'), '失败步骤出现「重出」按钮');
  eq(row.querySelector('.sr-icon').style.color, 'var(--danger)',
     'running→fail 时图标配色就地变成失败红');
  const rowRef = row;
  sandbox.patchDetailSteps([{ name: '④美术', status: 'fail', stderr: 'HTTP 401' }]);
  ok(box.children[0] === rowRef, '按钮已存在时不再重建行');
}

// ── 2. ⑩ 漂移检测进度条：定点更新 ──────────────────────────────
console.log('\n[2] patchQcProgress —— ⑩ 进度条定点更新');
{
  const slot = mount('detailQcSlot', new Element('div'));
  const job = {
    id: 'j1', status: 'running',
    progress: { label: '⑩ 漂移检测', done: 3, total: 10, percent: 30, eta: '约 2 分', elapsed: 12 },
  };
  sandbox.patchQcProgress('detailQcSlot', job, false);
  const bar = slot.querySelector('.qc-progress');
  ok(!!bar, '进度条已渲染');
  ok(!!slot.querySelector('.qc-label') && !!slot.querySelector('.qc-stat') && !!slot.querySelector('.qc-fill'),
     '进度条内有可定点改的 label / stat / fill');

  const job2 = { ...job, progress: { ...job.progress, done: 4, percent: 40, elapsed: 14 } };
  sandbox.patchQcProgress('detailQcSlot', job2, false);
  ok(slot.querySelector('.qc-progress') === bar, '进度条节点没被重建（只改文本与宽度）');
  eq(slot.querySelector('.qc-stat').textContent.includes('4/10'), true, '统计文本已就地更新');
  eq(slot.querySelector('.qc-fill').style.width, '40%', '填充宽度已就地更新');

  sandbox.patchQcProgress('detailQcSlot', { id: 'j1', status: 'done' }, false);
  eq(slot.children.length, 0, '任务结束后进度条自动消失');
}

// ── 2b. ⑩ 进度条：低百分比可见性 + 向导面板也要有 ─────────────────
// 两个真实故障：
//  ①后端 percent 是整数截断（done*100//total），422 组比对时前 4 组都算 0%
//    → 填充宽度 0px，用户以为「没有进度条」；
//  ②步进模式在弹窗的向导面板里盯阶段任务时，进度卡被弹窗挡住，而面板里根本没画进度条。
console.log('\n[2b] ⑩ 进度条 —— 低百分比可见 + 向导面板也有');
{
  eq(sandbox.qcPct({ done: 1, total: 422 }), 0.2, 'qcPct 按 done/total 保留 1 位小数（不用截断的 percent）');
  eq(sandbox.qcPct({ done: 76, total: 422 }), 18, 'qcPct 整除时仍是整数');
  eq(sandbox.qcPct({ done: 0, total: 422 }), 0, 'qcPct 未开始为 0');
  eq(sandbox.qcPct({ done: 5, total: 0 }), 0, 'qcPct total=0 不炸');

  const slot = mount('qcProgressSlot', new Element('div'));
  sandbox.patchQcProgress('qcProgressSlot', {
    id: 'j3', status: 'running',
    progress: { label: '⑩漂移检测', done: 1, total: 422, percent: 0, eta: '约 5 小时', elapsed: 40 },
  }, true);
  eq(slot.innerHTML.includes('width:1.2%'), true, '1/422 时填充条给最小可见宽度 1.2%（不是 0px）');
  ok(slot.querySelector('.qc-stat').textContent.includes('0.2%'), '统计文本显示 0.2%（不是截断的 0%）');
  ok(slot.querySelector('.qc-stat').textContent.includes('1/422'), '统计文本仍带 done/total');

  // 步进模式：弹窗里的向导面板同样要能看到 ⑩ 进度条
  const wslot = mount('wizQcSlot', new Element('div'));
  mount('wizProgressHead', new Element('div'));
  mount('wizSteps', new Element('div'));
  mount('wizProgressFoot', new Element('div'));
  sandbox._wizRenderProgress({
    id: 'j4', status: 'running',
    steps: [{ name: '⑩漂移检测', status: 'running', stderr: '' }],
    progress: { label: '⑩漂移检测', done: 61, total: 422, percent: 14, eta: '约 45 分', elapsed: 461 },
  }, 'qc');
  ok(!!wslot.querySelector('.qc-progress'), '向导面板里渲染出 ⑩ 进度条');
  ok(wslot.querySelector('.qc-stat').textContent.includes('61/422'), '向导面板进度条带 61/422');
  ok(wslot.querySelector('.qc-stat').textContent.includes('14.5%'), '向导面板进度条按 done/total 算百分比');
  sandbox._wizRenderProgress({ id: 'j4', status: 'done', steps: [] }, 'qc');
  eq(wslot.children.length, 0, '阶段结束后向导面板进度条自动消失（不留假进度）');
}

// ── 3. 向导面板步骤列表：增量 + 不抢滚动 ────────────────────────
console.log('\n[3] _wizRenderProgress —— 向导面板步骤列表增量更新');
{
  mount('wizProgressHead', new Element('div'));
  const box = mount('wizSteps', new Element('div'));
  const foot = mount('wizProgressFoot', new Element('div'));
  box.scrollHeight = 1000; box.clientHeight = 200; box.scrollTop = 0;

  const job = {
    id: 'j2', status: 'running', output_rel: 'output/run-x',
    steps: [
      { name: 'gen-陈敬山(face-front)', status: 'skip', stderr: '' },
      { name: 'ten-view-陈敬山', status: 'running', stderr: '' },
    ],
  };
  sandbox._wizRenderProgress(job, 'art');
  eq(box.children.length, 2, '向导面板渲染出 2 行');
  const w0 = box.children[0], w1 = box.children[1];
  ok(!!box.children[1].querySelector('.ws-icon'), '向导行内带 .ws-icon');

  // 行内容完整性：appendChild 只接受一个参数，写成 appendChild(icon, name, err)
  // 会静默丢掉 name/err —— 表现是「行在、图标在、步骤名整列空白」。
  // 这里逐项校验行内三个槽位都在、且名称文本正确。
  ok(!!w0.querySelector('.ws-name'), '向导行内带 .ws-name（名称槽位存在）');
  ok(!!w0.querySelector('.ws-err'), '向导行内带 .ws-err（错误摘要槽位存在）');
  eq(w0.querySelector('.ws-name')?.textContent, 'gen-陈敬山(face-front)', '向导行内显示步骤名称');
  eq(w0.children.length, 3, '向导行恰好 3 个子节点（图标/名称/错误），没有静默丢失');
  ok(box.textContent.includes('gen-陈敬山(face-front)'), '步骤列表容器文本里能看到步骤名');
  ok(box.textContent.includes('ten-view-陈敬山'), '步骤列表容器文本里能看到第二个步骤名');

  // 用户往上翻了（不在底部）→ 更新时不能把滚动位置拽回底部
  box.scrollTop = 120;
  const job2 = { ...job, steps: [
    { name: 'gen-陈敬山(face-front)', status: 'skip', stderr: '' },
    { name: 'ten-view-陈敬山', status: 'ok', stderr: '' },
  ]};
  sandbox._wizRenderProgress(job2, 'art');
  eq(box.children.length, 2, '行数不变');
  ok(box.children[0] === w0 && box.children[1] === w1, '向导行节点没有被销毁重建');
  eq(box.children[1].querySelector('.ws-icon').textContent, '✓', '运行中图标就地改成 ✓');
  eq(box.scrollTop, 120, '用户上翻时滚动位置没被拽回底部');

  // 追加一步
  sandbox._wizRenderProgress({ ...job, steps: job.steps.concat([{ name: '圣经卡-赵凯', status: 'ok', stderr: '' }]) }, 'art');
  eq(box.children.length, 3, '新步骤追加到末尾');
  ok(box.children[0] === w0 && box.children[1] === w1, '旧行仍是原节点');
}

// ── 4. 两个写入方不再互相抢写弹窗步骤列表 ──────────────────────
console.log('\n[4] _wizWatch —— 阶段任务不再抢写「别的任务」的弹窗步骤列表');
{
  const src = fs.readFileSync(path.join(STATIC, 'wizard.js'), 'utf8');
  const guarded = /_detailJid\s*===\s*jobId/.test(src);
  ok(guarded, 'wizard.js 里对弹窗步骤列表的写入加了「弹窗正在看这个任务」判定');
  const idxGuard = src.indexOf('_detailJid !== \'undefined\' && _detailJid === jobId');
  const idxPatch = src.indexOf('patchDetailSteps(job.steps);');
  ok(idxGuard >= 0 && idxPatch > idxGuard, '判定在 patchDetailSteps 之前');
}

// ── 5. 单集时长：续跑用任务真实值，不吃被重置的表单默认值 ─────────
console.log('\n[5] collectRunParams —— 续跑同一任务时的单集时长口径');
{
  // 造「新建任务」表单（index.html 里 episodeSeconds 的静态默认值是 120）
  const sec = mount('episodeSeconds', new Element('input'));
  sec.value = '120';
  const eps = mount('episodes', new Element('input'));
  eps.value = '5';
  for (const [id, v] of [['genre', '仙侠古风'], ['look', 'xianxia-cinematic'],
                         ['resolution', '720P'], ['segDuration', '10']]) {
    mount(id, new Element('input')).value = v;
  }
  for (const id of ['skipSceneProps', 'skipVideo', 'skipQC', 'videoGrade', 'episodeGrade']) {
    mount(id, new Element('input'));
  }

  // 1) 新建任务：表单值原样带出，不受任何历史任务影响
  let p = sandbox.collectRunParams();
  eq(p.default_episode_seconds, 120, '新建任务用表单里的单集时长');
  eq(p.default_episodes, 5, '新建任务用表单里的集数');
  eq(p._cfg_override, undefined, '新建任务不带 _cfg_override 标记');

  // 2) 打开任务详情 → 表单回填成该任务实际用的参数（用户看得见真实值）
  sandbox.syncFormFromJobCfg({ default_episode_seconds: 90, default_episodes: 10 });
  eq(sec.value, '90', '打开任务详情后表单被回填成 90 秒');
  eq(eps.value, '10', '打开任务详情后集数被回填成 10');

  // 3) 续跑：用户没动过表单 → 用任务实际用的 90 秒 / 10 集
  p = sandbox.collectRunParams({ useJobCfg: true });
  eq(p.default_episode_seconds, 90, '续跑用任务实际的 90 秒，不是表单里的值');
  eq(p.default_duration, 1.5, '续跑时 default_duration 跟着 90 秒走');
  eq(p.default_episodes, 10, '续跑用任务实际的 10 集');
  eq(p._cfg_override, undefined, '用户没动过表单 → 不带 _cfg_override');

  // 4) 用户明确改了时长 → 听用户的，并打标记让后端别拿主任务值覆盖
  sec.value = '60';
  fireInput(sec);
  p = sandbox.collectRunParams({ useJobCfg: true });
  eq(p.default_episode_seconds, 60, '用户明确改过 → 用用户的 60 秒');
  eq(p._cfg_override, 1, '用户明确改过 → 带 _cfg_override 标记');
  eq(p.default_duration, 1, '用户改成 60 秒后 default_duration 同步为 1 分钟');

  // 5) 用户改过之后，回填不能再覆盖他的输入
  sandbox.syncFormFromJobCfg({ default_episode_seconds: 90 });
  eq(sec.value, '60', '用户改过的输入框不被任务回填覆盖');

  // 6) 新建任务不受上一次任务污染（不传 useJobCfg 就不看任务值）
  p = sandbox.collectRunParams();
  eq(p.default_episode_seconds, 60, '新建任务仍以表单为准');
}

// ── 8. 详情页产出链接：ready 从 false 翻 true 后按钮必须跟着变 ─────
// 回归现场：详情弹窗开着、阶段任务跑完把 staging-report.html 落盘，步骤列表已经
// 实时刷出「✓报告: staging-report.html」，旁边的「🗺 站位报告」却一直写着（未生成）。
// 根因是按钮区只在 showJobDetail 首帧渲染，refreshDetail 从不重算。
console.log('\n[8] refreshDetail —— 产出链接的 ready 变化要跟着刷新');
{
  mount('detailStepsBox', new Element('div'));
  mount('detailQcSlot', new Element('div'));
  mount('detailTreeBox', new Element('div'));
  const stgIn = mount('detailStgInline', new Element('span'));
  const outLk = mount('detailOutLinks', new Element('div'));

  const base = {
    id: 'jd1', status: 'running', output: 'output\\run-x', output_rel: 'output\\run-x',
    steps: [], report_ready: false, storyboard_report_ready: false,
    staging_report_ready: false, episodes_ready: false,
  };
  sandbox.refreshDetail(base);
  ok(stgIn.textContent.includes('未生成'), '站位报告文件不存在时标注「未生成」');
  ok(outLk.textContent.includes('未生成'), '底部产出链接同步标注「未生成」');

  // 任务跑完、报告落盘：后端 _job_output_flags 重新 stat 后把 ready 翻成 true
  const done = Object.assign({}, base, {
    status: 'done', report_ready: true, staging_report_ready: true,
  });
  sandbox.refreshDetail(done);
  ok(!stgIn.textContent.includes('未生成'), '文件生成后「站位报告（未生成）」消失');
  ok(stgIn.innerHTML.includes('staging-report.html'), '顶部站位报告变成真链接');
  ok(!outLk.innerHTML.includes('站位报告（未生成）'), '底部站位报告不再与步骤列表自相矛盾');
  ok(outLk.innerHTML.includes('分镜报告（未生成）'), '仍未产出的分镜报告照旧标「未生成」（不是一刀切全放开）');
  ok(outLk.innerHTML.includes('staging-report.html'), '底部站位报告变成真链接');
  ok(outLk.textContent.includes('打开报告'), '底部「打开报告」仍在');

  // 反向：换回未生成状态也要能退回去（不能只单向前进）
  sandbox.refreshDetail(base);
  ok(stgIn.textContent.includes('未生成'), 'ready 回退时按钮也退回「未生成」');
}

console.log(`\n通过 ${passed} 项，失败 ${failures.length} 项`);
if (failures.length) {
  console.log('\n失败明细：');
  failures.forEach(f => console.log('  - ' + f));
  process.exit(1);
}
process.exit(0);
