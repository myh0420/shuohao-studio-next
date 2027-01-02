// 前端轮询后台暂停 + 画廊重出 interval 自清理回归自测（P1-1）。
//
// 原状：列表/概览/详情/日志/向导/画廊 5~6 路轮询，标签页在后台仍高频打后端；
// gallery.js::_pollRegenDone 每次重出新建 interval，关弹窗后最多活 30 分钟。
// 现在统一 pollingAllowed() 守卫 + 按钮脱离 DOM 即停表。
//
// 跑法：node tests/webapp/selftest_polling_guard.mjs
import fs from 'fs';
import path from 'path';
import { fileURLToPath } from 'url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const STATIC = path.resolve(__dirname, '../../webapp/static');
let pass = 0, fail = 0;
function ok(name, cond, detail = '') {
  if (cond) { pass++; console.log('  ✓ ' + name); }
  else { fail++; console.log('  ✗ ' + name + (detail ? '  —— ' + detail : '')); }
}
function read(f) { return fs.readFileSync(path.join(STATIC, f), 'utf8'); }
function slice(src, startMark, endMark) {
  const i = src.indexOf(startMark);
  if (i < 0) return '';
  const j = endMark ? src.indexOf(endMark, i) : -1;
  return src.slice(i, j < 0 ? src.length : j);
}

console.log('='.repeat(62));
console.log('前端轮询守卫自测');
console.log('='.repeat(62));

console.log('\n[1] pollingAllowed 纯函数');
const core = read('core.js');
const m = core.match(/function pollingAllowed\(\)\s*\{[\s\S]*?\n\}/);
ok('core.js 定义 pollingAllowed', !!m);
if (m) {
  let factory;
  try { factory = new Function('document', m[0] + '; return pollingAllowed;'); }
  catch (e) { ok('可独立求值', false, e.message); }
  if (factory) {
    // factory(文档对象) 返回 pollingAllowed 本身，再调用才是结果
    ok('无 document 环境默认放行', factory(undefined)() === true);
    ok('前台放行', factory({ hidden: false })() === true);
    ok('后台暂停', factory({ hidden: true })() === false);
  }
}

console.log('\n[2] 各轮询回调都接了守卫');
const checks = [
  ['core.js::startJobsPolling', slice(core, 'function startJobsPolling', 'function stopJobsPolling')],
  ['config.js::startDashboardPolling', slice(read('config.js'), 'function startDashboardPolling', 'function stopDashboardPolling')],
  ['jobs-actions-modal.js::startDetailPolling', slice(read('jobs-actions-modal.js'), 'function startDetailPolling', 'function stopDetailPolling')],
  ['jobs-log.js::scheduleLogPoll', slice(read('jobs-log.js'), 'function scheduleLogPoll', 'function closeJobLog')],
  ['wizard.js::_wizWatch', slice(read('wizard.js'), 'function _wizWatch', 'function _wizRestartStage')],
  ['gallery.js::_pollRegenDone', slice(read('gallery.js'), 'function _pollRegenDone', 'function refreshGalleries')],
  ['gallery.js::regenMissingVideos', slice(read('gallery.js'), 'function regenMissingVideos', 'function _pollRegenDone')],
];
for (const [name, seg] of checks) {
  ok(name + ' 非空', seg.length > 0);
  ok(name + ' 调用 pollingAllowed()', seg.includes('pollingAllowed()'));
}

console.log('\n[3] 画廊重出 interval 自清理');
const gallery = read('gallery.js');
const pollSeg = slice(gallery, 'function _pollRegenDone', 'function refreshGalleries');
ok('按钮脱离 DOM 即 clearInterval', pollSeg.includes('isConnected') && pollSeg.includes('clearInterval(t)'));
ok('仍保留 1800 次兜底', pollSeg.includes('1800'));
const logSeg = slice(read('jobs-log.js'), 'function scheduleLogPoll', 'function closeJobLog');
ok('日志后台暂停时保留调度链', logSeg.includes('scheduleLogPoll(delay)'));

console.log('\n[4] 构建号两处一致（不硬编码具体值）');
const bm = core.match(/const APP_BUILD\s*=\s*'([^']+)'/);
const appBuild = JSON.parse(fs.readFileSync(path.join(STATIC, 'app-build.json'), 'utf8'));
ok('core.js 有 APP_BUILD', !!bm);
ok('构建号一致', !!bm && bm[1] === appBuild.build, bm && (bm[1] + ' / ' + appBuild.build));

console.log('\n' + '='.repeat(62));
if (fail) {
  console.log(`✗ 失败 ${fail} 项 / 共 ${pass + fail} 项`);
  process.exit(1);
}
console.log(`✓ 全部通过（${pass} 项）`);
