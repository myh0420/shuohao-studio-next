/* lanes_01_boot.js — 支路工作台第 1/12 片（P192 从 lanes.js 单 IIFE 切出）
 *
 * 职责：启动与骨架：开关、afterFirstPaint、gate、pref、esc/API、状态 S、骨架与行高、切支路
 * 原行号：L10-L1144（lanes.js 13803 行，切前快照在 archive/2027-01-02_p192/）
 *
 * 为什么是平铺而不是命名空间：P192 拍板「继续全局平铺，靠 <script> 顺序」。
 * 本片里的 function / const / let 都在 script 顶层，跨片共享全局词法环境；
 * 因此：
 *   1) 本片必须排在 lanes.html 里第 1 个（前一片之后、后一片之前），顺序不能换；
 *   2) 片内不要再包 IIFE —— 包了就把后面的片挡在外面了；
 *   3) 片与片之间不要出现同名顶层声明（重复 const/let 会直接 SyntaxError）。
 * 判据：scripts/check_js_parts.py 校验「拼接等价 + 无重名 + HTML 顺序一致」。
 */
'use strict';


// P176：这段脚本从"开始执行"到"能画第一行"之间到底走了几步，此前只有一个
// DCL 数字，中间全是盲区。四个标记只在本页自己身上打，不联网、不写盘；
// 地址带 ?noprof=1 就整段跳过（量对照时用，别让测量本身变成变量）。
const PROF = !/[?&]noprof=1/.test(location.search);
// P176：把列表放回 init 末尾（旧顺序）的把手。只在对照时用：默认是"列表先起跑"，
// 地址带 ?bootlist=late 就退回"等三个 await 走完再画"，两个方向在同一台机器上跑，
// 才说得清这一批到底改了多少。
const LATE_LIST = /[?&]bootlist=late/.test(location.search);
// P177：把"量行高/粘事件/补摘要"重新压回首帧之前（旧行为）的把手。
// 默认是"先把这一屏画出来，再挂行为"，地址带 ?paint=sync 就退回同步做完才让浏览器画。
const SYNC_PAINT = /[?&]paint=sync/.test(location.search);
const pmark = (n) => { if (!PROF) return; try { performance.mark(n); } catch (e) {} };
// P177：一趟里只跑一次 rAF，回调排到下一次任务——浏览器这一帧先画出来，再干重活。
// 单独 rAF 不够：rAF 回调本身跑在"这一帧绘制之前"，在那里做绑定等于又挤到画面前面。
function afterFirstPaint(fn) {
  let done = false;
  const run = () => {
    if (done) return;
    done = true;
    // P177：这个回调本身跑在"这一帧已经画出来"之后，所以它落地的时刻就是首屏真正
    // 可见的时刻——这是以前只能靠截图估的那一格。只记第一次（后面几档是补行/补摘要）。
    if (PROF && !window.__p177Paint) {
      try {
        if (performance.getEntriesByName('lanes:firstRow').length) {
          window.__p177Paint = 1;
          pmark('lanes:listPaint');
          performance.measure('lanes:firstRow→paint', 'lanes:firstRow', 'lanes:listPaint');
          performance.measure('lanes:listStr→paint', 'lanes:listStr', 'lanes:listPaint');
        }
      } catch (e) { /* 记不上不影响首帧后要干的事 */ }
    }
    try { fn(); } catch (e) { /* 首帧后的事出问题，也不能把已经画出来的屏弄坏 */ }
  };
  try { requestAnimationFrame(() => { setTimeout(run, 0); }); }
  catch (e) { setTimeout(run, 0); }
}
pmark('lanes:jsStart');
// P177：对照把手用同一个入口——`?paint=sync` 时"往后一档"就直接当场做，退回旧时序。
// P179:gate-begin  （自测把这一段原样抽出去在 node 里跑，标记别删）
// P179：详情正在路上的时候，「往后一档」的那些活（补行、失败分组、补摘要）也一起排队，
// 等这一屏落地再一起跑。不这样，"点开一条"就要排在它们后面——实测同一帧被挤掉 320 ms。
const _laterQ = [];
const pLater = (fn) => {
  if (SYNC_PAINT) { try { fn(); } catch (e) {} return; }
  if (_restHold > 0) { _laterQ.push(fn); return; }
  afterFirstPaint(fn);
};

// P179：点开详情的那一百来毫秒里，别让列表补行、补摘要来抢主线程。
// 实测同一个点击：主线程闲时 fetch→出画面 57 ms；正忙着补 202 行时 405 ms；
// 最早那版连点六条量到过 7.8 秒——慢的不是后端（热态 15 ms），是主线程排不上队。
// 计数式（可嵌套），带 5 秒保险：详情要是没回来，补行照常继续，绝不把人卡在半个列表上。
let _restHold = 0, _restWake = null, _restTimer = 0;
function restPause() {
  _restHold++;
  if (PROF) window.__p179Hold = _restHold;
  if (_restTimer) clearTimeout(_restTimer);
  _restTimer = setTimeout(restResume, 5000);
}
function restResume() {
  if (_restHold > 0) _restHold--;
  if (PROF) window.__p179Hold = _restHold;
  if (_restTimer) { clearTimeout(_restTimer); _restTimer = 0; }
  if (_restHold) return;
  const w = _restWake;
  _restWake = null;
  if (w) { try { w(); } catch (e) { /* 补行自己会按代次重排 */ } }
  // 让路期间排下的活，这一帧之后一起干完（一个 afterFirstPaint，不分多帧）。
  if (_laterQ.length) {
    const q = _laterQ.splice(0);
    afterFirstPaint(() => {
      q.forEach((fn) => { try { fn(); } catch (e) { /* 一件失败不影响其它件 */ } });
    });
  }
}
// P179:gate-end

// P179:pref-begin
// P179：鼠标在一条上停住，就把这条明细先取回来（180 ms 才动手，划过去不停就不取）。
// 后端按「目录 mtime + 终态时间」记一份，预取命中之后真点下去只要十几毫秒。
// 同时把「再跑一次会怎样」也提前问一次：那一行要起 ffprobe 验片，本来要等好几秒。
let _prefTimer = 0, _prefJid = '', _prefAt = {};
function detailSub(laneOf) {
  return laneOf === 'reverse' ? '/reverse'
    : (laneOf === 'cut' ? '/cut' : (laneOf === 'codev' ? '/codev' : '/talk'));
}
function prefetchDetail(jid) {
  if (!jid) return;
  if (Date.now() - (_prefAt[jid] || 0) < 30000) return;   // 同一条半分钟内只预取一次
  if (Object.keys(_prefAt).length > 200) _prefAt = {};     // 浏览很久也别把这张表养肥
  _prefAt[jid] = Date.now();
  const laneOf = ((S.jobs || []).find((x) => x.id === jid) || {}).lane || S.lane;
  jget('/api/job/' + encodeURIComponent(jid) + detailSub(laneOf)).catch(() => {});
  if (laneOf !== 'codev') {
    jget('/api/job/' + encodeURIComponent(jid) + '/predict').catch(() => {});
  }
}
function onJobsOver(ev) {
  const t = ev.target;
  if (!t || !t.closest) return;
  if (t.closest('.pick')) return;                 // 划过勾选区不算"要看这条"
  const row = t.closest('.job[data-jid]');
  if (!row) return;
  const jid = row.dataset.jid;
  if (jid === _prefJid) return;
  _prefJid = jid;
  clearTimeout(_prefTimer);
  _prefTimer = setTimeout(() => prefetchDetail(jid), 180);
}
// P179:pref-end

const API = location.origin;
const CPS = { '+0%': 4.07, '+10%': 4.33, '+18%': 4.6, '+25%': 4.85, '+35%': 5.2 };
const SHOT_SEC = 8;          // 与 talk_core.plan_shots 的量级一致，仅用于"预计图板"估算

const S = {
  lanes: [],
  cfg: {},
  jobs: [],
  jid: '',
  submitted: '',
  timer: 0,
  detail: null,
  sel: '',
  lane: 'talk',        // 当前支路：talk / reverse（drama 走主站，不在这里）
  tpls: [],            // 基线模板库（/api/lanes/baselines）
  typSec: null,        // 本支路近期已完任务的典型耗时（中位数，排队 ETA 用；算不出就是 null）
  cap: 2,              // 本支路并发上限（从 /api/lanes 的 caps 读）
  caps: {},            // {talk:2, reverse:2, ...}
  sp: null,            // 批次 store（P9/P10）：{v:2, active, list:[{lane,at,key,items:[...]}]}
  payloads: {},        // 批次 key → {id → 提交时的 payload}（只存内存：刷新后就不能一键重提）
  rowsByLane: {},      // 支路 → {id → 服务端列表那一行}（取 queue_pos / started_at / errors）
  typByLane: {},       // 支路 → 近期中位耗时（各批行内 ETA 用；可能和当前支路不同）
  frameDead: {},       // 任务 id → true：这一条片子的帧图探活不通（P105，列表行据此挂标记）
  frameDeadN: {},      // 任务 id → 死了几个点（P106：列表行要说"2 个"，不能只说"打不开"）
  aliveAt: {},         // 任务 id → 上次探活的时刻（P107：页面要写"上次探于几点"）
  lastProbe: {},       // 任务 id → 上一次探活用的参数（P107：「再探一次」按同一批点重跑）
  aliveSrv: {},        // 任务 id → 服务端落盘的探活账（P108：刷新/重启后仍是同一句「上次探于…」）
  q: '',               // 列表搜索词（P122；按支路各记一份，放在 qByLane）
  qByLane: {},         // 支路 → 上次的搜索词（切支路切回来还在）
  pick: null,          // 勾选中的任务 id 集合（P122；懒建 Set，避免共享可变初值）
};

// 批量拆分 / 排队 ETA 都是纯函数，单独放在 lanes_batch.js（node 自测跑同一份）
const LB = window.LanesBatch;
// 批次面板的账（状态合并 / 完成度 / 可停可重提）也放在独立 UMD 里，node 自测同一份
const LP = window.LanesPanel;

// ── 小工具 ───────────────────────────────────────────
const $ = (id) => document.getElementById(id);
// P167：诊断浮层的"数亮块"函数。定义在 init 里（那时 DOM 才齐），但预热权重简报
// 是由卡头 #listHint 的链接开合的，走的是另一条路 —— 它开的时候得把浮层顶开，
// 所以这里留一个可以回填的把手，不在两处各写一遍开合逻辑。
var listDiagSync = null;
// P177：列表一行要 esc 十来回，226 行就是两千多次。原来是五次 replace——串串都从头
// 扫五遍。而实际要转义的串（id、时间、状态、几镜几秒）九成以上一个特殊字符都没有。
// 先用一次 test 判断，没有就原样返回；有才走一遍带回调的替换。结果与原来逐字一致。
const ESC_MAP = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
const ESC_RE = /[&<>"']/;
const ESC_RE_ALL = /[&<>"']/g;
const esc = (s) => {
  s = String(s == null ? '' : s);
  if (!ESC_RE.test(s)) return s;
  return s.replace(ESC_RE_ALL, (c) => ESC_MAP[c]);
};
// P119：接触表这类"一格一镜、越拼越长"的图，铺满宽度会把详情页撑到几千像素，
// 下面的账与按钮全被顶到屏幕外。给一个固定高度的框，图在框里滚，点图仍然能看原图。
// 42vh 是"能同时看见四五行格子、又不至于把下面的东西挤走"的那个折中。
const SHEET_BOX = 'max-height:42vh;overflow:auto;border:1px solid var(--line2);'
  + 'border-radius:8px;background:var(--bg2);overscroll-behavior:contain';
const SHEET_TIP = '框里滚轮上下翻 · 点图看原图';
const fmtT = (t) => {
  t = Number(t) || 0;
  const m = Math.floor(t / 60), sec = t - m * 60;
  return (m ? m + ':' + (sec < 10 ? '0' : '') : '') + sec.toFixed(1) + (m ? '' : 's');
};
const fmtBytes = (n) => {
  n = Number(n) || 0;
  if (n >= 1048576) return (n / 1048576).toFixed(1) + ' MB';
  if (n >= 1024) return (n / 1024).toFixed(0) + ' KB';
  return n + ' B';
};
// 口播版「忽略已有产物重算这条」：按快照里的参数同目录再跑一遍，带 talk_force。
// T1–T5 靠"产物比上游新"省时间，这条是唯一能让它真重算的入口（P19）
async function recomputeTalk(d) {
  const req = d.req || {};
  const out = (d.job || {}).output || '';
  const text = req.text || '';
  const msg = $('submitMsg');
  if (!text) {
    msg.className = 'msg err';
    msg.textContent = '这条没记下稿子（老任务），没法重算；用「↻ 用这条的参数填表」手填一次再提交';
    return;
  }
  const payload = {
    lane: 'talk',
    novel_text: text,
    aspect_ratio: req.aspect_ratio || '9:16',
    talk_force: true,
  };
  for (const k of ['talk_render', 'talk_baseline', 'talk_engine', 'talk_voice', 'talk_rate',
                   'talk_gap', 'talk_min_shot', 'talk_max_shot', 'talk_motion',
                   'talk_style', 'talk_shot']) {
    if (req[k] !== undefined && req[k] !== null && req[k] !== '') payload[k] = req[k];
  }
  if (out) { payload.output_dir = out; payload.reuse = true; payload.resume = true; }
  msg.className = 'msg';
  msg.textContent = '正在提交重算…';
  try {
    const r = await postRun(payload);
    msg.className = 'msg ok';
    msg.textContent = '已提交重算：' + String(r.id || '').slice(0, 8) + '（同目录、忽略已有产物）';
    close();
    showProgress(true);
    poll();
    setTimeout(loadJobs, 800);
  } catch (e) {
    msg.className = 'msg err';
    msg.textContent = '重算提交失败：' + e.message;
  }
}

// 「忽略已有产物重算这条」：同目录再跑一次，带上 reverse_force，
// 让 R1/R2 不再"产物比输入新就沿用"——查灵敏度影响、复核同一片都用它
async function recomputeReverse(d) {
  const req = d.req || {};
  const src = req.reverse_src || (d.src || {}).path || '';
  const out = (d.job || {}).output || '';
  const msg = $('revMsg');
  if (!src) {
    msg.className = 'msg err';
    msg.textContent = '这条没记下参考片路径，没法重算；用「↻ 用这条的参数填表」手填一次';
    return;
  }
  if (!isVideoPath(src)) {
    msg.className = 'msg err';
    msg.textContent = '记下的路径不像视频文件：' + src;
    return;
  }
  const sheet = req.reverse_sheet_on === false ? 0 : Number(req.reverse_sheet || 8);
  const payload = {
    lane: 'reverse',
    novel_text: src,
    reverse_src: src,
    reverse_scene: Number(req.reverse_scene || 0.30),
    reverse_sheet: sheet,
    reverse_sheet_on: sheet > 0,
    reverse_force: true,           // 关键：不沿用已有 probe/pace
  };
  if (out) { payload.output_dir = out; payload.reuse = true; payload.resume = true; }
  msg.className = 'msg';
  msg.textContent = '正在提交重算…';
  try {
    const r = await postRun(payload);
    msg.className = 'msg ok';
    msg.textContent = '已提交重算：' + String(r.id || '').slice(0, 8) + '（同目录、忽略已有产物）';
    close();
    showProgress(true);
    poll();
    setTimeout(loadJobs, 800);
  } catch (e) {
    msg.className = 'msg err';
    msg.textContent = '重算提交失败：' + e.message;
  }
}

// 拆片版「用这条的参数填表」：参考片路径 + 切镜灵敏度 + 接触表镜数
const refillReverse = (d) => {
  const req = d.req || {}, src = (d.src || {}).path || '';
  const path = req.reverse_src || src;
  const box = $('srcPath');
  if (path) {
    box.value = path;
    box.dispatchEvent(new Event('input', { bubbles: true }));
  }
  const set = (id, v) => {
    const el = $(id);
    if (el && v != null && String(v) !== '') el.value = String(v);
  };
  set('fScene', req.reverse_scene || '');
  set('fSheet', req.reverse_sheet_on === false ? '0' : (req.reverse_sheet || ''));
  const missing = [];
  if (!path) missing.push('参考片路径');
  if (!('reverse_scene' in req)) missing.push('切镜灵敏度');
  $('revMsg').textContent = '已把这条的参数填回表单'
    + (missing.length ? '（这条没记下：' + missing.join('、') + '，请自己确认）' : '')
    + '，改完点「开始拆解」';
  $('reverseCard').scrollIntoView({ behavior: 'smooth', block: 'start' });
};

// 「用这条的参数填表」：只填表，不自动跑——用户改完自己点生成，避免误触重跑
const refillFrom = (d) => {
  const req = d.req || {}, plan = d.plan || {}, voice = d.voice || {};
  const set = (id, v) => {
    const el = $(id);
    if (el && v != null && String(v) !== '') el.value = String(v);
  };
  if (req.text) {
    const ta = $('script');
    ta.value = req.text;
    ta.dispatchEvent(new Event('input', { bubbles: true }));   // 触发字数/句数统计
  }
  set('fAr', req.aspect_ratio || plan.ar || '');
  set('fVoice', req.talk_voice || voice.voice || '');
  set('fRate', req.talk_rate || voice.rate || '');
  set('fStyle', req.talk_style || plan.style_set || '');
  set('fRecipe', req.talk_recipe || '');
  set('fMotion', req.talk_motion || '');
  paintRecipeHint();
  set('fRender', req.talk_render || '');
  const tpl = req.talk_baseline || '';
  const sel = $('talkTpl');
  if (tpl && sel && Array.from(sel.options).some(o => o.value === tpl)) {
    sel.value = tpl;
    sel.dispatchEvent(new Event('change', { bubbles: true }));
  } else if (tpl) {
    set('talkBaseline', tpl);
  }
  const missing = [];
  if (!req.text) missing.push('稿子');
  if (!('talk_baseline' in req)) missing.push('模板');   // 记了空串 = 本来就没用模板，不算缺
  if (!req.talk_render) missing.push('渲染通道');
  const fuzzy = req.text && req.text_source === 'input.txt'
    ? '（稿子取自目录里的 input.txt，不是这条任务记下的，可能是最后一次跑的那份，请先核对）'
    : '';
  $('progHint').textContent = '已把这条的参数填回表单'
    + (missing.length ? '（这条没记下：' + missing.join('、') + '，请自己确认）' : '')
    + fuzzy + '，改完点「开始配音出片」';
  $('talkCard').scrollIntoView({ behavior: 'smooth', block: 'start' });
};

// 「这次哪几步是沿用的」（P20）：把散在各行的 skip 收成一句话。
// count=0 时也给一行——否则"没显示"和"全是新的"分不出来。
// P21：结论下面挂一个可展开的「判据」，把每步的理由（notes）摊开，
// 用户能自查"这条判据是不是我想的那个"，不用只信结论。
const reuseBlock = (r) => {
  if (!r || !r.total) return '';
  const items = r.items || [];
  const aborted = r.aborted || [];
  // P29：T2 没出声时后面几步是"中止"，不是"沿用"——混成一句话就是撒谎
  const abortLine = aborted.length
    ? `<div style="margin:2px 0 0;color:#e06c75">⛔ 因 T2 一句都没出声中止：${aborted.map(x => esc(x.label)).join('、')} 这几步没跑（不是沿用，盘上也没有产物）</div>`
    : '';
  if (!items.length) {
    return `<div class="meta-row" style="display:block;margin:8px 2px 0;font-size:12.5px;line-height:1.7">
      <span style="color:${aborted.length ? '#e06c75' : '#4ec9a0'}">${aborted.length ? '⛔ 本次没有沿用，也没有把剩下的步骤跑完' : `✅ 本次 ${r.total} 步全部重算`}</span>
      <span class="hint">${aborted.length ? 'T2 一句都没出声，后面主动停了（省算力）' : '（没有沿用任何旧产物）'}</span>
      ${abortLine}</div>`;
  }
  const names = items.map(x => `<b>${esc(x.label)}</b>`).join('、');
  const all = items.length >= r.total;
  const why = items.map(x => `<div style="padding:1px 0 1px 12px;text-indent:-12px">
      <b style="color:var(--fg2,#cfd6e4)">${esc(x.label)}</b>
      <span class="hint">${esc(x.note || '这一步没记下原因')}</span></div>`).join('');
  return `<div class="meta-row" style="display:block;margin:8px 2px 0;font-size:12.5px;line-height:1.7">
    <span style="color:${all ? '#e0a63a' : '#9fb3c8'}">⏭ 本次沿用 ${items.length}/${r.total} 步：${names}</span>
    <span class="hint">${all
      ? '产物都比上游新，整条没重算 —— 上面这些数都是上次算的；改了参数就点「⟳ 忽略产物重算这条」'
      : '这几步的产物比上游新，没重算；其余步骤是这次算的'}</span>
    ${abortLine}
    <details style="margin:3px 0 0">
      <summary style="cursor:pointer;outline:none;color:#8fa6bd;font-size:12px">为什么跳过这 ${items.length} 步？（判据）</summary>
      <div style="margin:4px 0 0;font-size:12px;line-height:1.75;color:var(--fg3)">${why}</div>
    </details>
  </div>`;
};

// 「目录里有什么 · 这次用了什么」并排（P21）。
// reuseBlock 只说"沿用了 5 步"，但沿用的是哪份文件、那份文件还在不在，
// 得看一眼目录才敢信。两边并排，产物残缺（少一张图板、有图板没成片）当场露出来。
const diskBlock = (d) => {
  const k = d && d.disk;
  const items = (k && k.items) || [];
  if (!items.length) return '';
  const stCol = (s) => s === '沿用' ? '#e0a63a' : s === '重算' ? '#4ec9a0'
    : (s === '缺' || s === '失败') ? '#e06c75' : 'var(--fg3)';
  const rows = items.map(it => `<div style="display:flex;align-items:baseline;gap:10px;padding:1px 0">
      <span style="flex:0 0 68px;color:var(--fg3)">${esc(it.label)}</span>
      <span style="flex:1 1 auto;word-break:break-all">${esc(it.brief || '—')}</span>
      <span style="flex:0 0 34px;text-align:right;color:${stCol(it.state)}">${esc(it.state || '—')}</span>
    </div>`).join('');
  const alerts = (k.alerts || []).map(a => `<div style="color:${a.level === 'bad' ? '#e06c75' : '#e0a63a'}">⚠ ${esc(a.text)}</div>`).join('');
  const pr = k.predict || {};
  // P166：这一行要真验片（ffprobe，本机 1.6 秒/次、一次算三项），明细不再等它。
  // 已经有 text 就照旧画；没有就先挂占位，openDetail 画完明细再单独取一次来填。
  // P169：等的那几秒要能解释自己在等什么。P166 之后这一行是异步单独的请求，
  // 但它背后是"真验一遍片子"（ffprobe 数包 + 黑帧检测），大片子要几秒。
  // 以前只写「正在算…」，看起来像卡住了；现在把"在验什么、慢在哪"直接说出来，
  // 并且带一颗脉动点，让人知道它还活着。
  const pred = pr.text
    ? `<div id="predLine" style="margin-top:5px;color:#8fa6bd">🔮 照上次这套参数再跑一次：${esc(pr.text)}</div>`
    : (items.length
      ? `<div id="predLine" class="pred-busy" style="margin-top:5px;color:var(--fg3)">`
        + `<span class="pred-dot"></span>🔮 正在验一遍成片（数帧 + 黑帧检测），`
        + `<span style="color:var(--fg4,#6b7686)">片子越长越慢，明细不用等它</span></div>`
      : '');
  return `<div class="meta-row" style="display:block;margin:10px 2px 0;font-size:12px;line-height:1.75">
    <div class="hint" style="margin-bottom:3px">📁 目录里有什么 · 这次用了什么</div>
    ${rows}
    ${pred}
    ${alerts ? `<div style="margin-top:5px">${alerts}</div>` : ''}
  </div>`;
};

// 「和上一次跑比」——只报方向，不判好坏（句子多了不一定更好）
const diffBlock = (df) => {
  df = df || {};
  const items = df.items || [];
  if (!items.length) {
    return df.prev_jid
      ? `<div style="margin:8px 2px 0;font-size:12px;color:var(--fg3)">📊 上一次跑（${esc(String(df.prev_jid).slice(0, 8))}）没有留下可比的数，这次先不对比</div>`
      : '';
  }
  const one = (it) => {
    const col = it.dir === 'up' ? 'var(--ok,#3fbf7f)' : it.dir === 'down' ? '#e0a63a' : 'var(--fg3)';
    const arrow = it.dir === 'up' ? '▲' : it.dir === 'down' ? '▼' : '＝';
    const fixed = (v) => it.digits ? Number(v).toFixed(it.digits) : String(v);
    return `<span style="display:inline-block;margin:0 14px 0 0">${esc(it.label)}
      <b style="color:var(--fg2,#cfd6e4)">${fixed(it.a)}${esc(it.unit)}</b> →
      <b>${fixed(it.b)}${esc(it.unit)}</b>
      <span style="color:${col}">${arrow} ${esc(it.delta_text)}${esc(it.unit)}</span></span>`;
  };
  const head = df.same
    ? `📊 和上一次跑（${esc(String(df.prev_jid || '').slice(0, 8))}）一样：四个数都没变`
    : `📊 和上一次跑（${esc(String(df.prev_jid || '').slice(0, 8))}）比`;
  return `<div class="meta-row" style="margin:8px 2px 0;font-size:12px;line-height:1.9;color:var(--fg3)">
    ${head}${df.prev && df.prev.note ? ` · 它那句是「${esc(String(df.prev.note).slice(0, 16))}…」` : ''}<br>${items.map(one).join('')}
  </div>`;
};
const jget = async (url) => {
  // P175：head 里可能已经把这条请求发出去了（见 lanes.html 的 __preJobs）。
  // 同一个 Promise 取一次就够——用完即删，后续再要就正正常常重发，不吃旧数据。
  try {
    const key = API + url;
    if (window.__preJobs && window.__preJobs[key]) {
      const d0 = await window.__preJobs[key];
      delete window.__preJobs[key];
      if (d0) return d0;
    }
  } catch (e) { /* 预取坏了就走正常路，不影响功能 */ }
  const r = await fetch(API + url, { cache: 'no-store' });
  let d = null;
  try { d = await r.json(); } catch (e) { d = null; }
  if (!r.ok) throw new Error((d && d.error) || ('HTTP ' + r.status));
  return d;
};
const jpost = async (url, body) => {
  const r = await fetch(API + url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body || {}),
  });
  let d = null;
  try { d = await r.json(); } catch (e) { d = null; }
  if (!r.ok) throw new Error((d && d.error) || ('HTTP ' + r.status));
  return d;
};

// P122：删除要带 body（批量删是 `{ids:[...]}`），而 `DELETE` 带 body 在 fetch 里合法但
// 得显式写；单删不带 body 时给 null，服务端 `ctx.data` 读不到也不报错。
const jdel = async (url, body) => {
  const opt = { method: 'DELETE' };
  if (body !== undefined) {
    opt.headers = { 'Content-Type': 'application/json' };
    opt.body = JSON.stringify(body || {});
  }
  const r = await fetch(API + url, opt);
  let d = null;
  try { d = await r.json(); } catch (e) { d = null; }
  if (!r.ok) throw new Error((d && d.error) || ('HTTP ' + r.status));
  return d || {};
};

// P92：给确认门点头。点完立刻重画详情（按钮变"已确认"），再跟一轮轮询，
// 这样"我点了 → 它接着跑了"能在同一屏里看见，而不是要人自己刷新。
async function confirmGate(jid) {
  const id = String(jid || S.jid || '');
  if (!id) return;
  try {
    await jpost('/api/job/' + encodeURIComponent(id) + '/confirm', { via: 'ui' });
    if (typeof openDetail === 'function') { try { await openDetail(id); } catch (e) {} }
    poll();
  } catch (e) {
    const m = $('detailBody');
    if (m) {
      const tip = document.createElement('div');
      tip.className = 'msg err';
      tip.textContent = '确认没发出去：' + (e.message || e);
      m.prepend(tip);
    }
  }
}

// P94：门停着的时候就地改一镜。改完最要紧的一句话是"改了什么、重采了哪几镜、
// 门还在等"——不写这句，人以为自己那一下把任务放过去了，接着就会去点确认。
async function patchShot(jid, shot, key) {
  const id = String(jid || S.jid || '');
  if (!id) return;
  const ti = $('pv-' + (shot - 1)), di = $('pd-' + (shot - 1));
  const fields = {};
  if (ti) fields[key] = ti.value;
  const dnum = di ? Number(di.value) : NaN;
  if (di && isFinite(dnum)) fields.dur = dnum;
  const box = $('patchMsg');
  if (box) box.textContent = '正在改第 ' + shot + ' 镜并重采…（要起一次浏览器，十来秒）';
  try {
    const r = await jpost('/api/job/' + encodeURIComponent(id) + '/codev/patch',
      { shot: shot, fields: fields, via: 'ui' });
    // P95：这一句话要说四件事——改了什么、重采了哪几镜、花了几秒、门还在等。
    // 另外两件是"提醒"而不是"结果"：跟相邻镜重了、采样已经堆到不划算的位置。
    let txt = r.noop
      ? ('第 ' + r.shot + ' 镜没有变化（没重采，门还在等确认）')
      : ('第 ' + r.shot + ' 镜改好了（' + Object.keys(r.applied || {}).join('、') + '）· 重采第 '
         + (r.resampled || []).join('、') + ' 镜 · ' + ((r.ms || 0) / 1000).toFixed(1)
         + ' 秒 · 门还在等确认');
    // P96：连着这次改一起说"重采一共动了几镜"——只看"重采第 3、4、5 镜"
    // 还得自己数，数完才反应过来"原来改第 1 镜最贵"。
    const imp = r.impact;
    if (imp && imp.total) txt += '（这次动了 ' + imp.resampled + '/' + imp.total + ' 镜）';
    // P96：重复分两级——相邻的会像卡带，隔一镜的只是"有点像"。
    // 两级混成一句，人就会把两种都当噪音。
    const hard = (r.dupes || []).filter(x => (x.level || 'same') === 'same')
      .map(x => '第 ' + x.shot + ' 镜').join('、');
    const soft = (r.dupes || []).filter(x => x.level === 'near')
      .map(x => '第 ' + x.shot + ' 镜').join('、');
    if (hard) txt += ' · ⚠ 跟' + hard + '的主文字一样，画面上会像卡带';
    if (soft) txt += ' · 跟' + soft + '的主文字一样（隔一镜），连着读有点像';
    if (r.hint) txt += ' · ' + r.hint;
    S.patchNote = { id: id, text: txt, cmp: r.noop ? '' : (r.compare_url || '') };
    if (typeof openDetail === 'function') { try { await openDetail(id); } catch (e) {} }
    poll();
  } catch (e) {
    S.patchNote = { id: id, err: '没改成：' + (e.message || e), cmp: '' };
    if (typeof openDetail === 'function') { try { await openDetail(id); } catch (e2) {} }
  }
}

// ── 支路切换 ─────────────────────────────────────────
const LANE_META = {
  talk: { list: '📚 口播任务', empty: '还没有口播任务。左边写一段稿子，30 秒就能看到第一版。' },
  codev: { list: '📚 代码视频任务', empty: '还没有代码视频任务。左边贴一张剪辑表（JSON），15 秒就能看到成片。' },
  reverse: { list: '📚 拆片任务', empty: '还没有拆片任务。左边填一条参考片路径，两分钟出画像。' },
  cut: { list: '📚 剪辑任务', empty: '还没有剪辑任务。左边填源片路径和剪辑单，一两条就出片。' },
};
// 支路的「人话名」。P155 起补齐 drama / persona：后端的注册表里这两路本来就有中文名
// （剧情短剧 / 数字人出镜），前端这张表却缺，于是回话里出现「刚才在 talk」、
// 逐支路差里出现「drama」这种半中半英的字。名字与 webapp/lanes/registry.py 对齐。
const LANE_TITLE = {
  talk: '图形口播', codev: '代码视频', reverse: '拆片分析', cut: '轻剪辑',
  drama: '剧情短剧', persona: '数字人出镜'
};
// 回话里凡是要说"哪一路"的地方都走这里：表里没有的才回退成 id（未知支路至少还能对上）。
function laneName(id) {
  const k = String(id || '');
  return (LANE_TITLE && LANE_TITLE[k]) || k;
}

// P158：判"变慢"的门槛收成一份，只此一处。上一批页签小点用"涨 50ms 以上且到 1.2 倍"，
// 逐支路差还用"涨过半毫秒就算慢"——同一批账，两处结论不一样，人在两个屏之间来回看会打起来。
// 现在两处共用这两个常量：绝对涨 50ms 以上、且到 1.2 倍，才算变慢；差在这个范围内的，
// 单列一档「慢了一点（不到门槛）」，读数照写，不藏数。
const LT_SLOW_MS = 50;
const LT_SLOW_RT = 1.2;

// P157：页签上标出"最近一次变慢的那一支"。六个页签只有名字和条数，哪一支刚变慢
// 得点进去摊开逐支路差才知道——可人点哪一支，往往就是想看"刚变慢的那一支"。
// 按最近两期的账比一遍，给一个淡色小点（title 里写清慢了多少）。
// P158：只看最近两期会漏——最近一期正常、上上期明显慢过的那一支，一个记号都没有。
// 所以再加一档更淡的点：最近两期没命中、但「上上期 → 上一期」命中时给淡态，
// 悬停说清是哪一回慢的。三档：正常 / 淡（前一回慢过）/ 实心（最近这一回慢）。
function ltSlowLaneMap() {
  const doc = S.ltDoc || {};
  const hs = Array.isArray(doc.history) ? doc.history : [];
  const out = {};
  if (hs.length < 2) return out;
  const at = function (h) { return String((h && h.at) || ''); };
  const rowsMap = function (h) {
    const m = {};
    ((h && h.rows) || []).forEach(function (r) {
      if (r && r.lane) m[String(r.lane)] = Number(r.cold_ms) || 0;
    });
    return m;
  };
  const hit = function (x, y) {
    if (!(x > 0) || !(y > 0)) return null;
    const d = y - x;
    const rt = Math.max(x, y) / Math.min(x, y);
    if (!(d > LT_SLOW_MS) || !(rt >= LT_SLOW_RT)) return null;
    return { d: d, r: rt };
  };
  const b = hs[hs.length - 1] || {}, a = hs[hs.length - 2] || {};
  const mb = rowsMap(b), ma = rowsMap(a);
  Object.keys(mb).forEach(function (k) {
    const g = hit(ma[k], mb[k]);
    if (g) out[k] = { d: g.d, r: g.r, weak: false, atOld: at(a), atNew: at(b) };
  });
  if (hs.length >= 3) {
    const z = hs[hs.length - 3] || {};
    const mz = rowsMap(z);
    Object.keys(ma).forEach(function (k) {
      if (out[k]) return;
      const g = hit(mz[k], ma[k]);
      if (g) out[k] = { d: g.d, r: g.r, weak: true, atOld: at(z), atNew: at(a) };
    });
  }
  return out;
}

function renderLanes() {
  const box = $('laneTabs');
  const slow = (typeof ltSlowLaneMap === 'function') ? ltSlowLaneMap() : {};
  box.innerHTML = S.lanes.filter(l => l.enabled !== false || l.id === 'persona').map(l => {
    if (l.id === 'drama') {
      return `<a class="lane-tab" href="/" style="text-decoration:none">${esc(l.label)}</a>`;
    }
    if (l.enabled === false) {
      return `<button class="lane-tab" disabled title="${esc(l.desc)}（未开放）">${esc(l.label)} · 待开放</button>`;
    }
    const on = l.id === S.lane ? ' on' : '';
    const sp = slow[l.id];
    const fmtm = function (v) { return v >= 1000 ? (v / 1000).toFixed(2) + ' 秒' : Math.round(v) + 'ms'; };
    const short = function (s) { return String(s || '').replace(/^\d{4}-/, ''); };
    const dot = sp ? ('<span class="lane-dot' + (sp.weak ? ' weak' : '') + '"></span>') : '';
    // P158：三档说法分开写。淡态那句带上是哪一回慢的，免得人以为"就是刚才这一趟"。
    const tip = sp ? (sp.weak
      ? '；前一回（' + short(sp.atOld) + ' → ' + short(sp.atNew) + '）慢了 ' + fmtm(sp.d)
      : '；最近一期比上一期慢了 ' + fmtm(sp.d)) : '';
    return `<button class="lane-tab${on}" data-lane="${esc(l.id)}" title="${esc(l.desc)}${esc(tip)}">${esc(l.label)}${dot}</button>`;
  }).join('');
  box.querySelectorAll('[data-lane]').forEach(el => {
    el.addEventListener('click', () => switchLane(el.dataset.lane));
  });
}

// P139：切支路时先画八行骨架，别让人对着一整块空白。
// pill 宽度两种交替，看着像"行"而不是"条"；不放动画（无头截图里动画会停在中途）。
// P140：行高按支路给。口播与反推的行上有一行"开场白"标题，真行比代码视频那几行高
// 十几像素；全用 66 的话骨架换真内容时列表会突然"长出来"一截，滚动条跟着跳。
// P141：代码视频这一路的行高是真的散（真机 62 行：89 有 16、113/118 共 20、
// 147/148 共 17、还有 171 的）。一个 89 只对得上四分之一的行，剩下那大半行
// 换真内容时还是会把整列拽一下。骨架混着给：一矮一高交替。
// 口播与反推仍然单一高度（那两路 190/226、95/100 都是 89，没有再分的必要）。
// P142：骨架高度不再写死在 CSS 里。每次画完列表把真行高报给服务端记账
// （logs/roweight.json，留最近 6 次），下次进这一路先 GET 回来，按账里的
// 众数 / 次众数交替。账还没有时用下面这套默认档（P140/P141 在真机上量出来的）。
const SKEL_DEF = { codev: [89, 147], talk: [89, 89], reverse: [89, 89] };

function roweightOf(lane) {
  const r = S.roweight;
  const d = SKEL_DEF[lane] || [89, 89];
  if (!r || !r.has || r.lane !== lane || !r.mode) return { a: d[0], b: d[1], src: '默认档' };
  return { a: r.mode, b: r.second || r.mode, src: '实测账' };
}

function skelRows(n, lane) {
  const h = roweightOf(lane);
  const codev = (lane === 'codev');
  const tall = (lane === 'talk' || lane === 'reverse') ? ' skel-tall' : '';
  const out = [];
  for (let i = 0; i < (n || 8); i++) {
    const big = codev && (i % 2 === 1);
    const alt = big ? ' skel-big' : '';
    const px = big ? h.b : h.a;
    out.push('<div class="job skel' + tall + alt + '" style="height:' + px + 'px">'
      + '<div class="thumb"></div>'
      + '<div class="body"><div class="l1"><div class="skel-b w46"></div></div>'
      + '<div class="l2"><div class="skel-b w72"></div></div></div></div>');
  }
  return out.join('');
}

// P143：骨架上方那一句。人在切支路那一瞬看见一高一矮的灰条，第一个问题是
// "为什么一高一矮"；这句话回答它：两档各占多少行、按哪一次实测的。
// 没量过就照实说"用默认档"，别让人以为页面上那两个数是从哪条真片量出来的。
function roweightNoteTxt(lane) {
  const ln = lane || S.lane;
  const r = S.roweight;
  if (!r || !r.has || r.lane !== ln || !r.mode) {
    return '骨架用默认档（89 / 147），这一路还没量过';
  }
  const hs = Array.isArray(r.heights) ? r.heights : [];
  const n1 = hs.filter(function (x) { return Number(x) === Number(r.mode); }).length;
  const n2 = r.second ? hs.filter(function (x) { return Number(x) === Number(r.second); }).length : 0;
  const tot = hs.length || Number(r.rows || 0);
  const when = String(r.at || '').replace('T', ' ').slice(5, 16);
  const parts = [r.mode + ' 占 ' + n1];
  if (r.second && n2) parts.push(r.second + ' 占 ' + n2);
  // P144：这句后面挂一颗"这是怎么量出来的"。数字对了，人第二个问的是"按哪几次算的、
  // 就这么准吗"——点开就能看见这一路最近几次各自量出多少行、两档是谁。
  const more = (Array.isArray(r.brief) && r.brief.length)
    ? '　<a href="javascript:void(0)" data-rowex="1"'
      + ' style="color:var(--fg3);text-decoration:underline dotted">这是怎么量出来的</a>'
    : '';
  return '骨架按账：' + parts.join(' / ')
    + (tot ? ('（共 ' + tot + ' 行' + (when ? ' · ' + when + ' 实测' : '') + '）') : '')
    + more;
}
// P144：骨架那句点开的那一层。只列最近几次采样（时刻 / 行数 / 两档各占多少），
// 最后那次标一句"骨架按的就是这一次"——把"按账铺"的依据摊开，不是再给一堆数。
let roweightOpen = false;
function roweightBriefHtml(lane) {
  const ln = lane || S.lane;
  const r = S.roweight;
  if (!r || !r.has || r.lane !== ln || !Array.isArray(r.brief) || !r.brief.length) return '';
  const rows = r.brief.slice();
  const lastAt = rows.length ? String(rows[rows.length - 1].at || '') : '';
  const body = rows.map(function (b) {
    const when = String(b.at || '').replace('T', ' ').slice(5, 16);
    const day = String(b.at || '').replace('T', ' ').slice(5, 10);
    const same = String(b.at || '') === lastAt;
    const two = b.second
      ? (b.mode + ' 占 ' + b.n_mode + ' / ' + b.second + ' 占 ' + b.n_second)
      : (b.mode + ' 占 ' + b.n_mode + '（这次只有一档）');
    // P147：每行带上是哪一天，上面那句"只看某一天"才有得筛
    return '<div data-rwday="' + esc(day) + '" style="' + (same ? 'color:var(--fg2)' : '') + '">'
      + (when || '不知道什么时候') + ' · ' + Number(b.rows || 0) + ' 行 → ' + two
      + (same ? '　<span style="color:var(--run)">← 骨架按的就是这一次</span>' : '')
      + '</div>';
  }).join('');
  return '<div style="margin:0 0 6px;padding:6px 8px;border-left:2px solid var(--line2);'
    + 'font-size:12px;color:var(--fg3);line-height:1.6">'
    + '<div style="color:var(--fg2);margin-bottom:2px">这一路最近 ' + rows.length
    + ' 次是怎么量出来的（页面上每画完一屏就量一次，只留最近几次）：</div>'
    + body
    + roweightRestTxt(rows.length)
    + roweightSpanTxt(rows, true)
    + '<div style="margin-top:3px;color:var(--fg4)">两档取"出现最多的行高"与"跟它差 8 像素以上的次多"，'
    + '差不到 8 像素的不算另一档——那是量测抖动，不是两种行。</div></div>';
}
// P145：这一层只列最近六次，得说清"六次之外还有"。不说的话，人看着六行会
// 以为这一路总共只量过六回——那不是"最近怎么量的"，那是"全部"，结论会走偏。
function roweightRestTxt(shown) {
  const r = S.roweight || {};
  const all = Number(r.all_n || 0) || Number(r.samples || 0);
  const n = Number(shown || 0);
  if (!all || all <= n) return '';
  const first = String(r.first_at || '').replace('T', ' ').slice(5, 16);
  return '<div style="margin-top:2px;color:var(--fg4)">一共量过 ' + all
    + ' 次，账里只留最近 ' + n + ' 次；再往前 ' + (all - n) + ' 次没列'
    + (first ? '，最早一次是 ' + first : '') + '。</div>';
}
// P146："一共量过 N 次"说完，人接着问的是"这些次是什么时候量的"——六行时刻全挤在
// 同一天的话，"量了六次"其实是"今天量了六次"，不是"这几天一直在量"。按天折一句，
// 不用把第一句改成模糊的"若干次"，两件事分开说。
function roweightSpanTxt(rows, pickable) {
  const arr = Array.isArray(rows) ? rows : [];
  const by = {};
  let n = 0;
  arr.forEach(function (b) {
    const d = String((b && b.at) || '').replace('T', ' ').slice(5, 10);   // MM-DD
    if (!/^\d\d-\d\d$/.test(d)) return;
    by[d] = (by[d] || 0) + 1;
    n += 1;
  });
  const days = Object.keys(by).sort().reverse();     // 越新在上，和摊开那一层同序
  if (!days.length) return '';
  // P147：这几天的日期可点。"这 6 次散在 3 天"说完，人想看的常常只是其中某一天那几次——
  // 六行时刻全摊着，挑一天就得自己一行行看。点日期只留那天，再点回来。
  const cell = function (d) {
    return pickable
      ? '<a href="javascript:void(0)" class="pv-seek" data-rwday="' + esc(d) + '"'
        + ' style="color:inherit;text-decoration:underline dotted"'
        + ' title="只看这一天量的那几次">' + esc(d) + '</a>'
      : esc(d);
  };
  if (days.length === 1) {
    return '<div style="margin-top:1px;color:var(--fg4)">这 ' + n + ' 次都在 ' + cell(days[0])
      + ' 这一天里量的。</div>';
  }
  const shown = days.slice(0, 3).map(function (d) { return cell(d) + ' ' + by[d] + ' 次'; }).join(' / ');
  return '<div style="margin-top:1px;color:var(--fg4)">这 ' + n + ' 次散在 ' + days.length
    + ' 天：' + shown + (days.length > 3 ? ' …（更早的 ' + (days.length - 3) + ' 天没列）' : '')
    + '。</div>';
}
// P148：筛到某一天之后，"一共量过 N 次"这句话不能还照全部说。人眼前只剩这一天那几次，
// 总数却是整条路的——两个数并排摆着，很容易被读成"这一路今天量了 12 次"。
// 分开说三件事：一共多少、摊开这几行散在几天、现在只列哪天几次。
function roweightDayScopeTxt(brief, day, allN) {
  const rows = Array.isArray(brief) ? brief : [];
  const d = String(day || '');
  if (!rows.length || !/^\d\d-\d\d$/.test(d)) return '';
  const by = {};
  rows.forEach(function (b) {
    const k = String((b && b.at) || '').replace('T', ' ').slice(5, 10);
    if (/^\d\d-\d\d$/.test(k)) by[k] = (by[k] || 0) + 1;
  });
  const days = Object.keys(by).sort().reverse();
  if (!days.length) return '';
  const all = Number(allN || 0) || rows.length;
  const nDay = by[d] || 0;
  return '这一路一共量过 ' + all + ' 次；账里摊开的这 ' + rows.length + ' 次散在 '
    + days.length + ' 天（' + days.map(function (k) { return k + ' ' + by[k] + ' 次'; }).join(' / ')
    + '），现在只列 ' + d + ' 这一天的 ' + nDay + ' 次。';
}
// P147：按天筛那一层的那几行。点哪天只留哪天，再点一次（或点提示句）恢复全部。
// 只动显示，不动数据：这是"挑一天看"，不是"把别的次删掉"。
let roweightDay = '';
function roweightDayPick(day) {
  const el = $('rowWeightBrief');
  if (!el || !el.querySelectorAll) return '';
  const d = String(day || '');
  if (!/^\d\d-\d\d$/.test(d)) return '';
  roweightDay = (roweightDay === d) ? '' : d;
  el.querySelectorAll('[data-rwday]').forEach(function (x) {
    if (String(x.tagName || '').toUpperCase() === 'A') {
      // 上面那句按天折里的日期链接：选中那天加粗，别把它自己藏了
      x.style.fontWeight = (roweightDay && String(x.dataset.rwday || '') === roweightDay) ? '600' : '';
      return;
    }
    x.hidden = !!(roweightDay && String(x.dataset.rwday || '') !== roweightDay);
  });
  // P148：筛着的时候把"一共多少 / 散在几天 / 现在看哪天"说清（不筛就整句不出现）
  let scope = document.getElementById('rowWeightDayScope');
  if (!scope) {
    scope = document.createElement('div');
    scope.id = 'rowWeightDayScope';
    scope.style.cssText = 'margin-top:2px;font-size:12px;color:var(--warn)';
    el.appendChild(scope);
  }
  const r = S.roweight || {};
  const sc = roweightDay ? roweightDayScopeTxt(r.brief, roweightDay, r.all_n) : '';
  scope.textContent = sc;
  scope.hidden = !sc;
  let tip = document.getElementById('rowWeightDayTip');
  if (!tip) {
    tip = document.createElement('div');
    tip.id = 'rowWeightDayTip';
    tip.style.cssText = 'margin-top:2px;font-size:12px;color:var(--warn)';
    el.appendChild(tip);
  }
  tip.textContent = roweightDay ? '再点一次这天，或点这句话恢复全部。' : '';
  tip.hidden = !roweightDay;
  if (roweightDay) tip.onclick = function () { roweightDayPick(roweightDay); };
  return roweightDay;
}
// P144：那句要带一颗可点的链接，所以三处写入统一走这里——用 textContent 写会把
// 链接变成一串字，人点了没反应（P143 就踩过一次"写了但看不见"的坑）。
function roweightHintWrite(prefix, lane) {
  const hint = $('listHint');
  if (!hint) return;
  hint.innerHTML = esc(String(prefix || '')) + roweightNoteTxt(lane);
  const a = hint.querySelector('[data-rowex]');
  if (a) a.onclick = function () { roweightToggle(); return false; };
}
function roweightToggle() {
  const hint = $('listHint');
  const box = $('jobList');
  if (!box || !box.parentNode) return false;
  let el = $('rowWeightBrief');
  if (!el) {
    el = document.createElement('div');
    el.id = 'rowWeightBrief';
    // P167：预热权重简报也是诊断，跟着诊断进浮层；原来插在 #jobList 前面，
    // 一点开就在工具条与第一行任务之间撑出一块。
    const host = $('listDiagHost');
    if (host) host.appendChild(el);
    else box.parentNode.insertBefore(el, box);
  }
  roweightOpen = !roweightOpen;
  if (!roweightOpen) { el.innerHTML = ''; el.hidden = true; if (listDiagSync) listDiagSync(); return false; }
  // P167：简报在诊断浮层里（原来插在 #jobList 前面）。要开简报，浮层得先开；
  // 收/开都交给同一个函数，别在这里另立一套。
  const dbox = $('listDiag');
  if (dbox) dbox.hidden = false;
  if (listDiagSync) listDiagSync();
  roweightDay = '';          // 重画一次就回到"全部摊开"，不留上一趟的筛
  el.innerHTML = roweightBriefHtml(S.lane);
  el.hidden = !el.innerHTML;
  // P147：按天那颗钉子（上面那句里的日期）点了筛行；行是新建的，每趟都得重绑
  el.querySelectorAll('[data-rwday]').forEach(function (a) {
    if (String(a.tagName || '').toUpperCase() !== 'A') return;
    a.onclick = function () { roweightDayPick(String(a.dataset.rwday || '')); return false; };
  });
  if (hint && el.innerHTML) {
    // 展开时把它的位置说清：这一层就在列表上方，关掉还从那句点回去
    hint.title = '这一层是骨架那句点开的';
  }
  return roweightOpen;
}

// 切支路时在画骨架之前先问一次账；回来时列表还是骨架就按新高度重画一遍。
function roweightLoad(lane) {
  const ln = lane || S.lane;
  jget('/api/lanes/roweight?lane=' + encodeURIComponent(ln)).then(function (d) {
    if (!d || ln !== S.lane) return;
    S.roweight = { lane: ln, has: !!d.has, mode: Number(d.mode || 0),
                   second: Number(d.second || 0), rows: Number(d.rows || 0),
                   at: String(d.at || ''), samples: Number(d.samples || 0),
                   first_at: String(d.first_at || ''), all_n: Number(d.all_n || 0),
                   heights: Array.isArray(d.heights) ? d.heights : [],
                   brief: Array.isArray(d.brief) ? d.brief : [] };
    const box = $('jobList');
    if (box && box.querySelector && box.querySelector('.job.skel')) {
      box.innerHTML = skelRows(8, ln);
      // P143：刚重画的这一列是按账铺的，上面那句也要跟着换成这一档的读数
      // P144：那句里带一颗"这是怎么量出来的"，所以这里走 innerHTML 并绑一次点击
      roweightHintWrite('正在切到「' + (LANE_TITLE[ln] || ln) + '」…　· ', ln);
    }
  }).catch(function () {});
}

// 画完列表量一次真行高（最多量 24 行）报上去。只在切支路/首屏各报一次，
// 老行不跟着滚轮反复报——记账要的是"这一路多高"，不是每次滚动都记一笔。
let roweightPosted = '';
function roweightTick(lane) {
  const ln = lane || S.lane;
  const box = $('jobList');
  if (!box || !box.querySelectorAll) return;
  const rows = box.querySelectorAll('.job:not(.skel)');
  if (!rows || !rows.length) return;
  const hs = [];
  for (let i = 0; i < rows.length && i < 24; i++) {
    const r = rows[i];
    const h = Math.round(Number((r.getBoundingClientRect && r.getBoundingClientRect().height)
      || r.offsetHeight || 0));
    if (h > 20) hs.push(h);
  }
  if (!hs.length) return;
  const key = ln + '|' + hs.join(',');
  if (key === roweightPosted) return;
  roweightPosted = key;
  jpost('/api/lanes/roweight', { lane: ln, heights: hs }).then(function (d) {
    if (!d || !d.ok) return;
    // P143：把这一把的采样时刻与行高一起留下——骨架上方那句"按 12-29 10:12 实测"
    // 就是从这儿来的；不存 at 的话，刚量完也得等下一次切支路才说得出时间。
    S.roweight = { lane: ln, has: true, mode: Number(d.mode || 0),
                   second: Number(d.second || 0), rows: Number(d.rows || 0),
                   at: String(d.at || ''), samples: Number(d.samples || 0),
                   heights: hs,
                   brief: Array.isArray(d.brief) ? d.brief : [] };
  }).catch(function () {});
}

function switchLane(lane) {
  if (!lane || lane === S.lane) return;
  // P150：切过去之后要留一句来处。连着在两三支护路之间来回切的时候，人自己也会混——
  // 尤其当时正在看的是一条横屏口播，"切回来发现列表长了一截"更像页面出错。记一下从哪来的。
  const prevLane = String(S.lane || '');
  // P154：切走这一趟的停留时长先记进"今天在这一路累计待了多久"，再换屏。
  // 记在切走这一刻，是因为"在这一路待了多久"只有走的时候才结算得出来。
  if (prevLane && typeof ltLaneTotalAdd === 'function') {
    const dwellMs = Date.now() - ltLaneSinceMs;
    try { ltLaneTotalAdd(prevLane, dwellMs); } catch (e) { /* 记不上就只影响这一句 */ }
    // P156：同一趟顺带记"今天这一路最久的一趟"——累计与最长一起结算，只算一次时长。
    if (typeof ltLaneLongAdd === 'function') {
      try { ltLaneLongAdd(prevLane, dwellMs); } catch (e2) { /* 记不上就只少这一句 */ }
    }
  }
  S.lane = lane;
  // P153：这一趟也记一笔。计数无论回话走哪一档都要加（人确实切过来了），
  // 但只有"什么都没留"的那一档才把这句话说出来。
  // P155：趟数与「今天在这一路累计待了多久」合成一句——原先分成两句挂在尾巴上，
  // 读起来像两张流水账贴在一起（「今天头一趟来这一路 · 今天在这一路累计待了 2 分钟」）。
  // P157：进这一路之前先取"上一次进来是什么时候"，取完再写这一次——
  // 顺序反了就会说成"上一次就是刚才"。
  const prevEnter = (typeof ltLaneLastRead === 'function') ? ltLaneLastRead(lane) : 0;
  if (typeof ltLaneLastWrite === 'function') {
    try { ltLaneLastWrite(lane); } catch (e) { /* 记不上就只少这一句 */ }
  }
  const todayTxt = (typeof ltTodayTxt === 'function') ? ltTodayTxt(lane, prevEnter) : '';
  close();
  // P122：搜索词与勾选都跟着支路走。勾选必须清掉——两个支路的 id 混在同一个 Set 里，
  // 「删除选中」会把另一条支路的任务一起带走；搜索词则各自记着，切回来还在。
  S.q = String(S.qByLane[lane] || '');
  S.pick = new Set();
  // P140：补摘要的失败记录跟着支路走。不清的话，切到另一支护路时它的行上
  // 会挂着上一支那几条的"摘要没补上"——那不是它的账。
  S.warmFail = new Set();
  S.warmScreen = null;
  if ($('jobQ')) $('jobQ').value = S.q;
  // P149：有意"留到这屏"的回话，切支路也不清——人刚才钉住一条账，切去看另一头再切回来，
  // 那条话还在。它自己带一颗「不用留了」，否则就变成清不掉的东西。
  if (noteKeep) {
    jobNote(noteKeep.text + '　（刚才那一屏留的'
      + (prevLane ? '，你先前在「' + laneName(prevLane) + '」' : '') + '）', noteKeep.kind, {
      label: '不用留了',
      run: function () { noteKeep = null; jobNote(''); }
    });
  } else if (noteKeepHard) {
    // P150：写进本地存储的那一档，切支路当然也还在（它连刷新都活着）。
    // P151：顺手把"什么时候留的"也带上——「上次留的」这个词本身不说明有多旧。
    const whenH = (typeof ltKeepWhen === 'function') ? ltKeepWhen(noteKeepHard.at) : '';
    jobNote(noteKeepHard.text + '　（上次留的：'
      + (whenH ? whenH + ' 留的，' : '') + '刷新回来也还在'
      + (prevLane ? '，你先前在「' + laneName(prevLane) + '」' : '') + '）', noteKeepHard.kind, {
      label: '不用留了',
      run: noteKeepClear
    });
  } else if (prevLane && LANE_TITLE[lane]) {
    // 什么都没留的时候也别一声不吭地换屏：说一句"切到哪了、刚才在哪"，2.6 秒自己走开。
    // 这一句不给钉子（用 jobNote 不用 jobNoteAuto）：换屏是顺手的事，给颗「还想再看一遍」
    // 反而挡在眼前；要留的是上面那两档的事。
    // P151：补一个钟点。连切两三次时"刚才在 codev"对不上是哪一次，18:20 这种能对上。
    // P152：再补"在那儿待了多久"——钟点只说明什么时候切走的，说不出隔了多久。
    const dwellRaw = Date.now() - ltLaneSinceMs;
    const dwell = (typeof ltDwellTxt === 'function') ? ltDwellTxt(dwellRaw) : '';
    // P154：跨天之后"待了多久"不成立，换成"这屏是几点开的、时长不算数"
    const stale = (!dwell && typeof ltDwellStaleTxt === 'function') ? ltDwellStaleTxt(dwellRaw) : '';
    // P154：今天在这一路累计待了多久（趟数只说来回几趟，说不出花了多少时间）
    // P155：这句不再单独挂尾巴，由 ltTodayTxt 与趟数合成一句（见下）。
    const say = '切到「' + LANE_TITLE[lane] + '」了　· 刚才在「' + laneName(prevLane) + '」'
      + '（' + (dwell ? '在那儿待了 ' + dwell + '；' : (stale ? stale + '；' : ''))
      + ((typeof ltClockTxt === 'function') ? ltClockTxt() : '') + ' 切的）'
      + (todayTxt ? '　· ' + todayTxt : '');
    jobNote(say, 'ok');
    setTimeout(function () {
      // 只有还停在这一页、且这句话没被别的话换掉时才清（切去别处／又有新话都别插手）
      const n = $('jobNote');
      if (!n || n.hidden) return;
      if (String(S.lane || '') !== lane) return;
      if (String(n.textContent || '').indexOf(say) !== 0) return;
      if (typeof jobNoteAutoT !== 'undefined' && jobNoteAutoT) return;
      jobNote('');
    }, 2600);
  } else {
    jobNote('');
  }
  // P152：新的这一屏从此刻开始计时——下次切走时"在那儿待了多久"就是从这儿算的。
  ltLaneSinceMs = Date.now();
  syncPickUI();
  renderLanes();
  const meta = LANE_META[lane] || LANE_META.talk;
  $('talkCard').hidden = lane !== 'talk';
  $('reverseCard').hidden = lane !== 'reverse';
  if ($('cutCard')) $('cutCard').hidden = lane !== 'cut';
  if ($('codevCard')) $('codevCard').hidden = lane !== 'codev';
  $('progressCard').style.display = 'none';
  $('listTitle').textContent = meta.list;
  // 旧列表在换支路时必须立刻清掉：100~200 行的缩略图要拉一两秒，
  // 这期间旧行还挂在那儿，点开就是"拆片页签里出现口播详情"（2026-12-24 实测）。
  // 先换成一句"正在切"与八行骨架，比让用户点到别人的任务诚实。
  // P139 保留这一步清空（不合并成一句）：P81 立的规矩是"换支路先清"，
  // 清空与写新文案是两件事，分开写以后也好审。
  $('listHint').textContent = '';
  // P143：骨架那一瞬的第一句话里就带上"这一列多高、按哪一次实测"。账是上一个
  // 支路的话这里会照实说"还没量过"，读数一回来再换成这一路的。
  roweightHintWrite('正在切到「' + (LANE_TITLE[lane] || meta.list) + '」…　· ', lane);
  $('jobList').innerHTML = skelRows(8, lane);
  roweightLoad(lane);
  document.title = '木鱼工作室 · ' + (LANE_TITLE[lane] || '图形口播');
  try { localStorage.setItem('lanes.lane', lane); } catch (e) {}
  // P169：先用"上次这一支路看到的行"把列表填上，接口回来再换成真的。
  // 首屏这 1~3 秒（机械盘 + 491 条任务库）原来是一屏骨架；骨架能说明"在加载"，
  // 但说明不了"这里有什么"。快照带时间戳，过 7 天就丢，且渲染复用同一个
  // `loadJobs(preItems)` 路径——不加第二套画法，事件、勾选、筛选全都照旧。
  const _snap = readJobsSnap(lane);
  if (_snap) {
    S.snapAt = _snap.at;
    loadJobs(_snap.items);
  }
  loadJobs();
}

// ── 估算 ─────────────────────────────────────────────
function splitSentences(text) {
  const raw = String(text || '').replace(/\r/g, '');
  if (!raw.trim()) return [];
  const out = [];
  raw.split(/\n+/).forEach(line => {
    line = line.trim();
    if (!line) return;
    // 与 talk_core.split_sentences 同口径的简化版：按句末标点切，短于 6 字与前句合并
    const parts = line.match(/[^。！？!?…]+[。！？!?…]+|[^。！？!?…]+$/g) || [line];
    parts.forEach(p => {
      p = p.trim();
      if (!p) return;
      if (out.length && p.replace(/[。！？!?…]/g, '').length < 6) out[out.length - 1] += p;
      else out.push(p);
    });
  });
  return out;
}

function updateEstimate() {
  const text = $('script').value;
  const sents = splitSentences(text);
  const chars = text.replace(/\s/g, '').length;
  const cps = CPS[$('fRate').value] || 4.6;
  const sec = chars ? chars / cps + Math.max(0, sents.length - 1) * 0.18 : 0;
  const shots = sec ? Math.max(1, Math.ceil(sec / SHOT_SEC)) : 0;
  $('mChars').textContent = chars;
  $('mSents').textContent = sents.length;
  $('mSec').textContent = sec ? fmtT(sec) : '—';
  $('mShots').textContent = shots || '—';
  // 批量篇数：正文里用单独一行 --- 切出来的段数（没有分隔线就是 1）
  if ($('mBatch')) {
    const n = LB ? LB.splitScriptBatch(text).length : 1;
    $('mBatch').textContent = n || 1;
  }
  try { localStorage.setItem('lanes.script', text); } catch (e) {}
  return { chars, sents: sents.length, sec };
}

// ── 分镜提案（P31）──────────────────────────────────────
// 面板上原来那行"预计时长"是前端拍的：CPS 表里 +18% 记 4.6 字/秒，可真跑（edge-tts ·
// 云希 · +18%）是 3.52 字/秒。同一段 26 字的稿，面板说 6.0s、真跑 7.75s，差 23%。
// 所以提案改由服务端算：优先用这个目录上次真跑量到的字/秒，量不到就说清是按什么估的。
const PROP_LABEL = {
  hook: '钩子', chapter: '过场', timeline: '时间轴', flow: '流程', number: '数字',
  metrics: '指标组', compare: '对比', quote: '引语', place: '地点', person: '人物',
  claim: '观点',
};
let propDoc = null;           // 最近一次"服务端算过、且与编辑器里的稿一致"的提案

const proposalParams = () => {
  const p = {
    talk_engine: 'edge-tts',
    talk_voice: $('fVoice') ? $('fVoice').value : '',
    talk_rate: $('fRate') ? $('fRate').value : '+18%',
    talk_style: $('fStyle') ? $('fStyle').value : 'mystery-dossier',
    aspect_ratio: $('fAr') ? $('fAr').value : '16:9',
  };
  if ($('fMotion')) p.talk_motion = $('fMotion').value;
  if ($('fRecipe') && $('fRecipe').value) p.talk_recipe = $('fRecipe').value;
  if ($('talkBaseline') && $('talkBaseline').value.trim()) p.talk_baseline = $('talkBaseline').value.trim();
  return p;
};
const proposalOutDir = () => (($('outDir') && $('outDir').value) || '').trim().replace(/^"|"$/g, '');

// 只读估算：不调 TTS、不渲染图板、不写盘
const fetchProposal = async (text) => {
  const d = await jpost('/api/lanes/proposal', {
    lane: 'talk', text, params: proposalParams(), output_dir: proposalOutDir(),
  });
  if (!d || !d.ok) throw new Error((d && d.error) || '提案算不出来');
  d.text = text;                // 信封：这份提案对应的就是这段稿
  return d;
};

const propRowsText = (box) => Array.from(box.querySelectorAll('textarea[data-pi]'))
  .map(t => t.value.trim()).filter(Boolean).join('\n');

