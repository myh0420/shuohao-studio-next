#!/usr/bin/env node
// ── 单项资产重出：按钮必须自带 jid，不依赖 currentJobId ─────────────────
// 背景：详情弹窗 showJobDetail 不更新 currentJobId（仅提交任务时赋值）。
// 打开旧/别的任务详情 → 点角色画廊 → 点「重出」，regenAsset 原先只从
// kf/scene/prop 画廊 + currentJobId 取 jid，全空 → toast 后直接 return，
// 请求根本没发 → 网关无调用记录、用户以为「点了没反应」。
// 修法：_regenButton 渲染时把 jid 写进按钮 data-jid，regenAsset 优先读它。
//
// 跑法：node scripts/selftest_gallery_regen.mjs
// 退出码 0 = 全过。

import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const GALLERY = path.resolve(__dirname, '..', '..', 'webapp', 'static', 'gallery.js');
const src = fs.readFileSync(GALLERY, 'utf8');

let pass = 0, fail = 0;
const ok = (name, cond, extra = '') => {
  if (cond) { pass++; console.log('PASS ' + name); }
  else { fail++; console.log('FAIL ' + name + (extra ? '  ' + extra : '')); }
};

// ── 静态锁：源码里关键链路存在 ─────────────────────────────────────
ok('_regenButton 带第三个参数 jid', /function _regenButton\(it,\s*kind,\s*jid\)/.test(src));
ok('_regenButton 写入 data-jid', /data-jid=/.test(src));
ok('_renderAssetGallery 传 box.dataset.jid 给按钮',
   /_regenButton\(it,\s*kind,\s*box\.dataset\.jid/.test(src));
const regenBody = src.slice(src.indexOf('async function regenAsset'), src.indexOf('// 后台重出任务的进度轮询'));
ok('regenAsset 优先读 btn.dataset.jid',
   /btn\.dataset\s*&&\s*btn\.dataset\.jid/.test(regenBody));
ok('regenAsset 兜底含 charGallery',
   /getElementById\('charGallery'\)/.test(regenBody));
const refreshBody = src.slice(src.indexOf('function refreshGalleries'), src.indexOf('function refreshGalleries') + 600);
ok('refreshGalleries 含 charGallery', /charGallery/.test(refreshBody));
ok('refreshGalleries 刷新角色画廊', /\['charGallery',\s*loadCharacterGallery\]/.test(refreshBody));

// ── 动态测：用 vm 实际调用 _regenButton / regenAsset ──────────────────
const captures = [];
let descResponse = { ok: false, description: null, hint: '' }; // 由测试切换
let editDialogResult = null;   // 由测试切换：null=取消，字符串=编辑后文本
const sandbox = {
  console,
  API: '',
  esc: s => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'),
  document: {
    getElementById(id) {
      if (id === 'charGallery') return { dataset: { jid: 'JID_FROM_CHAR_GALLERY' }, style: { display: 'block' } };
      return null;
    },
  },
  toast: (msg, type) => { captures.push(['toast', msg, type]); },
  currentJobId: undefined, // 模拟「打开旧任务详情」：全局 jid 为空
  fetch: async (url, opts) => {
    captures.push(['fetch', url, opts && opts.body]);
    if (/\/description$/.test(url)) {
      return { ok: descResponse.ok, json: async () => descResponse };
    }
    return { ok: true, json: async () => ({ ok: true, id: 'regen-1', msg: '已启动' }) };
  },
  setTimeout, setInterval, clearInterval, clearTimeout,
};
vm.createContext(sandbox);
vm.runInContext(src, sandbox, { filename: 'gallery.js' });
// dialog 依赖动态 DOM，自测里用桩替代，专注测 regenAsset 的 payload 逻辑
sandbox._editCharDescDialog = async (role, desc, hint) => { captures.push(['dialog', role, desc, hint]); return editDialogResult; };

// 1) 按钮 HTML 必须把 jid 写进 data-jid
const html = sandbox._regenButton({ regenId: '执法长老', name: '执法长老' }, 'character', 'job-abc-123');
ok('_regenButton 产出的 HTML 含 data-jid="job-abc-123"', /data-jid="job-abc-123"/.test(html), html);
ok('_regenButton 仍挂 regenAsset 点击', /regenAsset\(this,'character','执法长老'\)/.test(html), html);

// 2) jid 在按钮上 → regenAsset 必须发出 POST（模拟 currentJobId 为空）
const btn = { dataset: { jid: 'job-abc-123' }, textContent: '↻ 重出', disabled: false };
await sandbox.regenAsset(btn, 'character', '执法长老');
const post = captures.find(c => c[0] === 'fetch' && /regen-asset/.test(c[1]));
ok('regenAsset 发出 /api/regen-asset POST', !!post, JSON.stringify(captures));
if (post) {
  const payload = JSON.parse(post[2]);
  ok('POST body 用按钮自带的 jid 解析出 output_dir（无「找不到任务」toast）',
     !captures.some(c => c[0] === 'toast' && /找不到当前任务/.test(c[1])),
     JSON.stringify(captures));
  ok('POST body kind=character', payload.kind === 'character', JSON.stringify(payload));
  ok('POST body id=执法长老', payload.id === '执法长老', JSON.stringify(payload));
}

// 3) 旧缓存页面（按钮无 data-jid）→ 应回退到 charGallery.dataset.jid
captures.length = 0;
const btnOld = { dataset: {}, textContent: '↻ 重出', disabled: false };
await sandbox.regenAsset(btnOld, 'character', '平安');
const post2 = captures.find(c => c[0] === 'fetch' && /regen-asset/.test(c[1]));
ok('无 data-jid 时回退 charGallery.dataset.jid 仍能发 POST', !!post2, JSON.stringify(captures));
// _fetchJob 会请求 /api/job/JID_FROM_CHAR_GALLERY
const jobGet = captures.find(c => c[0] === 'fetch' && /\/api\/job\/JID_FROM_CHAR_GALLERY/.test(c[1]));
ok('回退用的是 charGallery 的 jid 去取任务详情', !!jobGet, JSON.stringify(captures));

// 4) 静态锁：角色分支确实拉描述、调编辑弹窗、带 description 提交
ok('regenAsset 含角色描述 GET', /\/characters\/' \+ encodeURIComponent\(id\) \+ '\/description/.test(src));
ok('regenAsset 调编辑弹窗', /_editCharDescDialog\(id, desc, d_hint\)/.test(src));
ok('编辑后带 description 提交', /payload\.description = edited/.test(src));
ok('_editCharDescDialog 存在', /function _editCharDescDialog\(role, desc, hint\)/.test(src));

// 5) 动态：拉到描述 + 用户编辑 → POST 带 description
captures.length = 0;
descResponse = { ok: true, description: '【下身与鞋】leather boots', hint: '改英文' };
editDialogResult = '【下身与鞋】cloth shoes, NO leather';
const btnD = { dataset: { jid: 'job-x' }, textContent: '↻ 重出', disabled: false };
await sandbox.regenAsset(btnD, 'character', '执法长老');
const descGet = captures.find(c => c[0] === 'fetch' && /\/description$/.test(c[1]));
ok('角色重出先 GET 描述', !!descGet, JSON.stringify(captures));
const dialogCall = captures.find(c => c[0] === 'dialog');
ok('弹出编辑框且预填原文', !!dialogCall && /leather boots/.test(dialogCall[2]), JSON.stringify(captures || ''));
const postD = captures.find(c => c[0] === 'fetch' && /regen-asset/.test(c[1]));
ok('编辑后 POST 带 description', !!postD && /cloth shoes/.test(postD[2] || ''), JSON.stringify(postD));
if (postD) {
  const payload = JSON.parse(postD[2]);
  ok('description 内容=编辑后文本', payload.description === '【下身与鞋】cloth shoes, NO leather', JSON.stringify(payload));
}

// 6) 动态：用户取消编辑 → 不发 POST
captures.length = 0;
editDialogResult = null;
const btnC = { dataset: { jid: 'job-x' }, textContent: '↻ 重出', disabled: false };
await sandbox.regenAsset(btnC, 'character', '平安');
const postC = captures.find(c => c[0] === 'fetch' && /regen-asset/.test(c[1]));
ok('取消编辑不发 POST', !postC, JSON.stringify(captures));

// 7) 动态：未改动描述（edited===desc）→ 不带 description（不写回）
captures.length = 0;
descResponse = { ok: true, description: '【身份】same', hint: '' };
editDialogResult = '【身份】same';
const btnSame = { dataset: { jid: 'job-x' }, textContent: '↻ 重出', disabled: false };
await sandbox.regenAsset(btnSame, 'character', '平安');
const postSame = captures.find(c => c[0] === 'fetch' && /regen-asset/.test(c[1]));
ok('描述未改则不带 description', !!postSame && !JSON.parse(postSame[2]).description, JSON.stringify(postSame));

console.log(`\n${pass} PASS / ${fail} FAIL`);
process.exit(fail ? 1 : 0);
