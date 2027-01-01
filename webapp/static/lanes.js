/* lanes.js — 支路工作台（P3 前端）
 *
 * 只做三件事，全部走既有后端接口，不改 drama 的任何前端逻辑：
 *   1) 读 /api/lanes        渲染支路切换（drama / talk / persona / reverse）
 *   2) POST /api/run        带着 lane=talk 提交口播任务（字段与 API 同口径）
 *   3) GET  /api/job/<id>/talk  渲染「句级时间轴 + 分镜 + 帧图 + 校验报告」
 *
 * 轮询只在任务未终态时跑，终态立即停表；页面隐藏时跳过一轮（省 CPU）。
 */
(function () {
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

  function renderProposal(d, err, msg) {
    const card = $('talkCard');
    if (!card) return;
    const old = $('proposalBox');
    if (old) old.remove();
    if (err || !d) {
      card.insertAdjacentHTML('afterbegin', `<div id="proposalBox" style="margin:0 0 12px;padding:10px 12px;
          border:1px solid #e06c75;border-radius:10px;background:rgba(224,108,117,.06);font-size:12px;line-height:1.7">
        <div style="color:#e06c75;font-weight:600">📋 分镜提案算不出来</div>
        <div class="hint" style="word-break:break-all">${esc(err || '未知错误')}</div>
        <div style="margin-top:8px"><button class="ghost" id="propClose" type="button">关闭</button></div>
      </div>`);
      if ($('propClose')) $('propClose').addEventListener('click', () => { const b = $('proposalBox'); if (b) b.remove(); });
      return;
    }
    const rows = (d.sentences || []).map(s => `<tr>
        <td style="color:var(--fg3);width:20px;vertical-align:top;padding:3px 4px 3px 0">${s.i}</td>
        <td style="padding:3px 4px"><textarea data-pi="${s.i}" rows="1" spellcheck="false"
          style="width:100%;box-sizing:border-box;resize:vertical;padding:3px 5px;border-radius:5px;
                 border:1px solid #2a3442;background:#12171f;color:#dfe4ec;font:inherit;line-height:1.55">${esc(s.text)}</textarea></td>
        <td style="color:var(--fg3);width:42px;text-align:right;padding:3px 4px">${s.chars} 字</td>
        <td style="width:48px;text-align:right;padding:3px 4px;color:#7cc4ff">${Number(s.est_sec).toFixed(1)}s</td>
        <td style="width:46px;text-align:right;padding:3px 4px;color:var(--fg3)">${esc(PROP_LABEL[s.type] || s.type || '')}</td>
      </tr>`).join('');
    const warns = (d.warns || []).map(w => `<div style="color:#e0a63a">⚠ ${esc(w)}</div>`).join('');
    const srcColor = d.cps_source === 'base' ? '#e0a63a' : '#7ea6c9';
    card.insertAdjacentHTML('afterbegin', `<div id="proposalBox" style="margin:0 0 12px;padding:10px 12px;
        border:1px solid #3f6ea8;border-radius:10px;background:rgba(89,167,255,.06);font-size:12px;line-height:1.7">
      <div style="color:#9fd0ff;font-weight:600">📋 分镜提案 · ${d.count} 句 / ${d.chars} 字 / 约 ${fmtT(d.total_sec)} / 约 ${d.est_shots || '?'} 块图板</div>
      <div class="hint" style="color:${srcColor}">依据：${esc(d.cps_note || '')} ${esc(d.rate || '')}</div>
      ${msg ? `<div style="color:#e0a63a">${esc(msg)}</div>` : ''}
      <table style="width:100%;border-collapse:collapse;margin-top:5px;font-size:12px">
        <tr style="color:var(--fg3)"><th style="text-align:left;font-weight:400;padding:0 4px 2px 0">#</th>
          <th style="text-align:left;font-weight:400;padding:0 4px 2px">文案（可改）</th>
          <th style="text-align:right;font-weight:400;padding:0 4px 2px">字数</th>
          <th style="text-align:right;font-weight:400;padding:0 4px 2px">预估</th>
          <th style="text-align:right;font-weight:400;padding:0 0 2px 4px">板型</th></tr>
        ${rows}
      </table>
      ${warns ? `<div style="margin-top:5px">${warns}</div>` : ''}
      <div class="hint" style="margin-top:5px">改完文案点「↻ 重新估算」：切句方式变了会直接刷新这张表（T1 用的就是同一个切句函数）。</div>
      <div style="margin-top:8px;display:flex;gap:8px;flex-wrap:wrap">
        <button class="btn-primary" id="propGo" type="button">确认并开始</button>
        <button class="ghost" id="propAgain" type="button">↻ 重新估算</button>
        <button class="ghost" id="propTake" type="button" title="只把这张表里的文案写回编辑器，不提交">只改稿</button>
        <button class="ghost" id="propClose2" type="button">关闭</button>
      </div>
    </div>`);
    const box = $('proposalBox');
    box.scrollIntoView({ behavior: 'smooth', block: 'nearest' });

    const again = async (keepMsg) => {
      const text = propRowsText(box);
      if (!text) { laneMsg('提案里没有可用句子', false); return; }
      try {
        const d2 = await fetchProposal(text);
        renderProposal(d2, null, keepMsg || '');
      } catch (e) { renderProposal(null, e.message); }
    };
    $('propAgain').addEventListener('click', () => again(''));
    $('propTake').addEventListener('click', () => {
      const text = propRowsText(box);
      if (!text) return;
      $('script').value = text;
      updateEstimate();
      propDoc = null;     // 稿改了、提案没跟着重算：不拿旧提案去签字
      box.remove();
      laneMsg('已把提案里的文案写回编辑器（没提交）', true);
    });
    $('propClose2').addEventListener('click', () => box.remove());
    $('propGo').addEventListener('click', async () => {
      const text = propRowsText(box);
      if (!text) { laneMsg('提案里没有可用句子', false); return; }
      let use = d;
      // 用户可能刚改过行：不能拿"改之前那份提案"去签字，必须按改后的稿重算一次，
      // 并且只有在"服务端切出来的句子 === 你表里这几行"时才允许带着它提交。
      if (text !== d.text) {
        try { use = await fetchProposal(text); }
        catch (e) { renderProposal(null, e.message); return; }
        const same = (use.sentences || []).map(x => x.text).join('\n') === text;
        if (!same) {
          renderProposal(use, null, '改动会改变切分：现在是 ' + use.count + ' 句，表已按新切分刷新，看一眼再确认');
          return;
        }
      }
      $('script').value = text;
      updateEstimate();
      propDoc = use;
      box.remove();
      submit();
    });
  }

  // 体检抽屉里的第 4 节：只报一个总数，逐行改在「📋 分镜提案」面板里做（不抢体检的按钮）
  const paintPrecheckProposal = async () => {
    const el = $('pcProp');
    if (!el) return;
    const text = ($('script') && $('script').value || '').trim();
    if (!text) { el.textContent = ''; return; }
    try {
      const d = await fetchProposal(text);
      const el2 = $('pcProp');
      if (!el2) return;
      el2.innerHTML = `📋 分镜提案：${d.count} 句 / ${d.chars} 字 / 约 ${fmtT(d.total_sec)} / 约 ${d.est_shots || '?'} 块图板`
        + `<span style="color:var(--fg3)"> · ${esc(d.cps_note || '')}</span>`;
    } catch (e) {
      const el2 = $('pcProp');
      if (el2) el2.textContent = '📋 分镜提案算不出来：' + e.message;
    }
  };

  // ── 基线模板库 ───────────────────────────────────────
  async function loadTemplates() {
    const sel = $('talkTpl');
    if (!sel) return;
    let items = [];
    try {
      const d = await jget('/api/lanes/baselines');
      items = d.items || [];
    } catch (e) { return; }
    S.tpls = items;
    const cur = sel.value;
    sel.innerHTML = '<option value="">不用模板（手填路径）</option>' + items.map(t => {
      // 坏模板以前被后端静默跳过：下拉里凭空消失，用户既不知道也删不掉。
      // 现在带原因列出来，选中后点 🗑 就能清掉。
      const probs = t.problems || [];
      if (probs.length) {
        const nm = String(t.name || t.id).replace(/[\\/]+$/, '');
        return `<option value="tpl:${esc(t.id)}" data-broken="1">⚠ 坏模板：${esc(nm)} · ${esc(probs[0])}</option>`;
      }
      const bits = [];
      if (t.shots) bits.push(t.shots + ' 镜');
      if (t.avg_shot_sec) bits.push('均 ' + Number(t.avg_shot_sec).toFixed(2) + 's');
      if (t.talk_rate) bits.push(t.talk_rate);
      const name = String(t.name || t.id).replace(/[\\/]+$/, '');
      const ar = t.aspect_ratio ? ` data-ar="${esc(t.aspect_ratio)}"` : '';
      return `<option value="tpl:${esc(t.id)}"${ar}>${esc(name)}${bits.length ? ' · ' + esc(bits.join(' / ')) : ''}</option>`;
    }).join('');
    // 当前填的值就是某个模板时，把下拉同步过去
    const v = ($('talkBaseline').value || '').trim();
    if (sel.querySelector(`option[value="${v.replace(/"/g, '\\"')}"]`)) sel.value = v;
    else if (cur) sel.value = '';
    const hint = $('tplHint');
    if (hint) {
      const bad = items.filter(t => (t.problems || []).length);
      hint.textContent = bad.length
        ? `⚠ 模板库里有 ${bad.length} 个坏模板（选中后点 🗑 删掉）：` + bad.map(b => b.name || b.id).join('、')
        : '';
      hint.hidden = !bad.length;
    }
    syncTplDelBtn();
  }

  // 删除按钮只在选中模板时出现；点第一次进入「确认」态，3 秒内再点才真删。
  // 不用 window.confirm：原生弹窗会卡住渲染器（实测整个页面 evaluate 都会超时）。
  function syncTplDelBtn() {
    const btn = $('tplDelBtn');
    const sel = $('talkTpl');
    if (!btn || !sel) return;
    btn.hidden = !sel.value;
    btn.dataset.armed = '';
    btn.textContent = '🗑';
  }

  async function deleteTemplate() {
    const sel = $('talkTpl');
    const btn = $('tplDelBtn');
    const ref = sel ? sel.value : '';
    if (!ref) return;
    if (!btn || !btn.dataset.armed) {
      if (btn) {
        btn.dataset.armed = '1';
        btn.textContent = '确认删除？';
        setTimeout(() => {
          if (!btn || !btn.dataset.armed) return;
          btn.dataset.armed = '';
          btn.textContent = '🗑';
        }, 3000);
      }
      return;
    }
    btn.dataset.armed = '';
    btn.textContent = '🗑';
    const opt = sel.selectedOptions && sel.selectedOptions[0];
    const label = (opt ? opt.textContent.trim() : ref)
      .replace(/^⚠ 坏模板：/, '');
    try {
      const r = await fetch(API + '/api/lanes/baselines/delete', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: ref.replace('tpl:', '') }),
      });
      const res = await r.json().catch(() => ({}));
      if (!r.ok || !res.ok) throw new Error(res.error || '删不掉（可能已被删）');
      if ($('talkBaseline') && $('talkBaseline').value.trim() === ref) $('talkBaseline').value = '';
      await loadTemplates();
      laneMsg('已删除模板：' + label, true);
    } catch (e) {
      laneMsg('删模板失败：' + e.message, false);
    }
  }

  function onPickTemplate() {
    const sel = $('talkTpl');
    const v = sel ? sel.value : '';
    if (!v) { return; }
    // 坏模板：选中就当场说清楚，别等提交时才报错；也不要把 tpl: 塞进基线框里
    const broken = sel.selectedOptions && sel.selectedOptions[0]
      ? sel.selectedOptions[0].getAttribute('data-broken') : '';
    if (broken) {
      if ($('talkBaseline')) $('talkBaseline').value = '';
      laneMsg('这个模板坏了，不能拿去跑：' + String((sel.selectedOptions[0].textContent || '')
        .replace(/^⚠ 坏模板：/, '')).trim() + '。点 🗑 可以删掉它。', false);
      syncTplDelBtn();
      return;
    }
    if ($('talkBaseline')) $('talkBaseline').value = v;
    if ($('fRate')) $('fRate').value = 'auto';   // 选了模板还用手动语速，九成会困惑
    // 模板记了参考片画幅就一并切过去（16:9 基线配 9:16 画幅，镜长节奏对不上）
    const ar = sel && sel.selectedOptions && sel.selectedOptions[0]
      ? sel.selectedOptions[0].getAttribute('data-ar') : '';
    if (ar && $('fAr')) $('fAr').value = ar;
    syncTplDelBtn();
  }

  // 提示写哪儿：在拆片支路存模板时，口播表单可能整块是隐藏的，写进去等于没反馈
  function laneMsg(text, ok) {
    const id = S.lane === 'reverse' ? 'revMsg' : 'submitMsg';
    const msg = $(id) || $('submitMsg') || $('revMsg');
    if (!msg) return;
    msg.className = 'msg ' + (ok ? 'ok' : 'err');
    msg.textContent = text;
  }

  async function saveBaseline() {
    const d = S.detail || {};
    const jid = (d.job || {}).id || '';
    if (!jid) return;
    const src = d.src || {};
    // 名字取自明细里的输入框（不弹 prompt：原生气泡会卡住整页，实测会阻塞渲染器）
    const input = $('tplName');
    const name = (input ? input.value : '').trim()
      || ((src.name || '参考片').replace(/\.[^.]+$/, '') + ' '
          + (src.h > src.w ? '9:16' : '16:9') + ' '
          + Number((d.baseline || {}).avg_shot_sec || 0).toFixed(2) + 's/镜');
    const ar = (src.w && src.h) ? (src.h > src.w ? '9:16' : '16:9') : '';
    try {
      const r = await fetch(API + '/api/lanes/baselines/save', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ run_id: jid, name: name, aspect_ratio: ar }),
      });
      const res = await r.json().catch(() => ({}));
      if (!r.ok || res.error) throw new Error(res.error || ('HTTP ' + r.status));
      await loadTemplates();
      const sel = $('talkTpl');
      if (sel && res.ref) {
        const has = sel.querySelector(`option[value="${res.ref}"]`);
        if (has) { sel.value = res.ref; syncTplDelBtn(); }
      }
      laneMsg('已存为模板：' + (res.item || {}).name + '（' + res.ref + '）', true);
    } catch (e) {
      laneMsg('存模板失败：' + e.message, false);
    }
  }

  // ── 提交 ─────────────────────────────────────────────
  // 一次 POST /api/run。单条提交、批量提交都走这里，错误口径只有一处。
  async function postRun(payload) {
    const r = await fetch(API + '/api/run', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok || d.error) throw new Error(d.error || ('HTTP ' + r.status));
    return d;
  }

  // ── 提交前体检（P22）──────────────────────────────────
  // 表单留空输出目录时每次都是新目录，没什么可体检的；一旦填了已有目录，
  // 提交前先问一次后端"这个目录上次跑完了没有"。体检本身失败不挡提交。
  const precheckLane = async (lane, dir, params) => {
    const d = String(dir || '').trim();
    // 轻剪辑不用目录也能体检（验的是源片 + 那张单），别的支路必须有目录才谈得上"沿用"
    if (!d && lane !== 'cut') return null;
    try {
      let u = '/api/lanes/precheck?lane=' + encodeURIComponent(lane)
        + '&output_dir=' + encodeURIComponent(d);
      // 把当前表单这套参数一起递过去：后端才能算出「哪几步会沿用、哪几步会重算」
      if (params) u += '&params=' + encodeURIComponent(JSON.stringify(params));
      return await jget(u);
    } catch (e) {
      return null;
    }
  };
  // 体检结论留到提交回执里用：点完按钮就知道这次会省哪几步，不用等跑完去详情页翻
  let pendingPrecheck = null;
  // 点了「↻ 重算这一步」时记下那一步的名字，回执要写出来（P24）
  let pendingStep = '';
  const shortDir = (p) => {
    const parts = String(p || '').split(/[\\/]+/).filter(Boolean);
    return parts.slice(-2).join('\\');
  };

  // 体检面板：贴在表单卡片最上面。两个按钮——仍然提交 / 先不提交。
  // 不用 window.confirm：内置浏览器里原生弹窗会把整页卡住（实测）。
  // onStep(key, label)：点了某一行的「↻ 重算这一步」——只让这一步失效，其余照旧沿用（P24）
  // 点了会连带谁：后端已经把"现在会沿用、点了就会重算"的下游列出来了（P25）
  const downOf = (p, it) => (((p && p.predict && p.predict.down) || {})[it.key] || []);
  const downText = (p, it) => {
    const d = downOf(p, it);
    return d.length ? `连带 ${esc(d.join('、'))}` : '不带下游';
  };
  const downTitle = (p, it) => {
    const d = downOf(p, it);
    return d.length
      ? `只让这一步失效重跑；下游 ${d.join('、')} 会因产物变新跟着重做`
      : '只让这一步失效重跑，下游不受影响';
  };
  const precheckPanel = (p, cardId, onConfirm, onStep) => {
    const card = $(cardId);
    if (!card || !p) return;
    const old = $('precheckBox');
    if (old) old.remove();
    const color = p.verdict === 'partial' ? '#e06c75' : '#e0a63a';
    // 体检只看盘上有/没有，还没跑过就没有"沿用/重算"这回事：整列都未知时干脆不画第三列，
    // 省得一列"—"让人以为是漏了数据。后端能预测时（P23），第三列改成「会沿用/会重算」。
    const anyState = (p.facts || []).some(it => it.state && it.state !== '—');
    const anyNext = (p.facts || []).some(it => it.next);
    const colOf = (v) => v === '缺' ? '#e06c75' : v === '沿用' ? '#e0a63a'
      : v === '重算' ? '#4ec9a0' : 'var(--fg3)';
    const rows = (p.facts || []).map(it => `<div style="display:flex;gap:10px;padding:1px 0">
        <span style="flex:0 0 68px;color:var(--fg3)">${esc(it.label)}</span>
        <span style="flex:1 1 auto;word-break:break-all">${esc(it.brief || '—')}</span>
        ${anyNext
          ? `<span style="flex:0 0 54px;text-align:right;color:${colOf(it.next)}">${it.next ? '会' + esc(it.next) : '—'}</span>`
            + ((it.next === '沿用' && p.predict && p.predict.step_key && it.key)
              ? `<button type="button" class="ghost" data-fstep="${esc(it.key)}" data-flabel="${esc(it.label)}"
                   title="${esc(downTitle(p, it))}"
                   style="flex:0 0 auto;padding:0 7px;font-size:10.5px;line-height:1.65;border-radius:6px">↻ 重算这一步</button>`
                + `<span style="flex:0 0 auto;color:#6b7684;font-size:10.5px;margin-left:6px">${downText(p, it)}</span>`
              : '')
          : anyState
            ? `<span style="flex:0 0 34px;text-align:right;color:${colOf(it.state)}">${esc(it.state || '缺')}</span>`
            : ''}
      </div>`).join('');
    const alerts = (p.alerts || []).map(a => `<div style="color:${a.level === 'bad' ? '#e06c75' : '#e0a63a'}">⚠ ${esc(a.text)}</div>`).join('');
    const forceLabel = p.force_key === 'reverse_force' ? '勾上强制重算再提交' : '勾上强制重算再提交';
    card.insertAdjacentHTML('afterbegin', `<div id="precheckBox" style="margin:0 0 12px;padding:10px 12px;border:1px solid ${color};
        border-radius:10px;background:rgba(255,255,255,.02);font-size:12px;line-height:1.75">
      <div style="color:${color};font-weight:600">⚠ 提交前体检 · ${esc(p.title)}</div>
      <div class="hint" style="word-break:break-all">目录：${esc(p.dir || '')}</div>
      <div class="hint" style="margin:2px 0 6px">${esc(p.hint || '')}</div>
      ${rows}
      ${(p.predict && p.predict.text) ? `<div style="margin-top:5px;color:#8fa6bd">🔮 ${esc(p.predict.text)}</div>` : ''}
      ${(p.predict && p.predict.est_text) ? `<div style="margin-top:3px;color:#7ea6c9">⏱ ${esc(p.predict.est_text)}</div>` : ''}
      ${(p.predict && p.predict.caution) ? `<div style="color:#e06c75">⚠ ${esc(p.predict.caution)}</div>` : ''}
      ${(p.predict && (p.predict.changes || []).map(c => `<div style="color:#e0a63a">⚠ ${esc(c.label)} 从「${esc(c.from || '空')}」改成「${esc(c.to || '空')}」，但判据不看参数 —— 这次仍会沿用旧产物；要按新参数重跑请勾强制重算</div>`).join('')) || ''}
      ${alerts ? `<div style="margin-top:5px">${alerts}</div>` : ''}
      <div id="pcProp" style="margin-top:6px;color:#8fa6bd"></div>
      <div style="margin-top:9px;display:flex;gap:8px;flex-wrap:wrap">
        <button class="btn-primary" id="pcGo" type="button">仍然提交</button>
        ${p.force_key ? `<button class="ghost" id="pcForce" type="button" title="${esc(forceLabel)}">${esc(forceLabel)}</button>` : ''}
        <button class="ghost" id="pcCancel" type="button">先不提交</button>
      </div>
    </div>`);
    const box = $('precheckBox');
    // 只对 talk 算提案：拆片没有"句级时长"这回事
    if (cardId === 'talkCard') paintPrecheckProposal();
    box.scrollIntoView({ behavior: 'smooth', block: 'center' });
    $('pcGo').addEventListener('click', () => { box.remove(); onConfirm(); });
    if ($('pcForce')) $('pcForce').addEventListener('click', () => {
      if (p.force_key === 'reverse_force') { if ($('forceRecompute')) $('forceRecompute').checked = true; }
      else if ($('talkForce')) $('talkForce').checked = true;
      box.remove();
      onConfirm();
    });
    $('pcCancel').addEventListener('click', () => box.remove());
    box.querySelectorAll('button[data-fstep]').forEach((b) => {
      b.addEventListener('click', () => {
        const key = b.getAttribute('data-fstep') || '';
        const label = b.getAttribute('data-flabel') || key;
        box.remove();
        if (onStep && key) onStep(key, label);
      });
    });
  };

  // 提交前的门：只有 partial/warn 才拦；force 已勾就不再问（用户已经决定重算）
  const precheckGate = async (lane, dir, cardId, forced, params) => {
    if (!String(dir || '').trim() && lane !== 'cut') return { ok: true };
    if (forced) {
      // 勾了强制重算就不用问，但预测仍然取一次：回执要能说「这次全部重算」
      pendingPrecheck = { lane, p: await precheckLane(lane, dir, params) };
      return { ok: true };
    }
    const p = await precheckLane(lane, dir, params);
    pendingPrecheck = { lane, p };
    // 目录残缺/有告警当然要问；还有一种情况也得让人看见：**有步骤会沿用**。
    // 「↻ 重算这一步」只挂在这张面板上，如果 done 就一路直提交，按钮等于永远点不到——
    // 明明"哪一步该重做"最需要在这时候说（P25）。
    const willReuse = !!(p && p.predict && p.predict.reuse > 0);
    // 还有一种相反的死结（P26）：目录齐全、但这次**要重算好几步**（比如改了切镜灵敏度）。
    // 只按"有沿用"才弹，这种情况会一路直提交，用户既看不到预测、也点不到 ↻。
    // 质检(t6)每次都跑，它不算"值得拦一下"的重算，否则每次提交都被拦住。
    const willRedo = !!((p && p.predict && (p.predict.rows || [])).some(
      (r) => r.action !== '沿用' && r.key !== 't6'));
    // 轻剪辑每次都全跑（没有沿用的概念），所以"要重算"不算拦人的理由：
    // 否则每次点开始剪都弹一张面板，面板就变成噪音。坏单/会覆盖才拦。
    if (lane === 'cut' && p && p.verdict === 'empty' && !(p.alerts || []).length) {
      return { ok: true };
    }
    if (!p || (p.verdict !== 'partial' && p.verdict !== 'warn' && !willReuse && !willRedo)) {
      return { ok: true };
    }
    return new Promise((resolve) => {
      let settled = false;
      precheckPanel(p, cardId, () => { settled = true; resolve({ ok: true }); },
        (key, label) => {
          settled = true;
          resolve({
            ok: true, forceStep: key, stepLabel: label,
            stepKey: (p.predict && p.predict.step_key) || '',
          });
        });
      const cancel = $('pcCancel');
      // 「先不提交」：之前只把面板 remove 掉、没 resolve，Promise 悬在那儿（调用方永远在等）
      if (cancel) cancel.addEventListener('click', () => { if (!settled) resolve({ ok: false }); });
    });
  };

  // 等一会儿（续跑撞上"旧工作线程仍在运行"时按秒退避，不用 window.setTimeout 套 Promise）
  function sleep(ms) {
    return new Promise((r) => setTimeout(r, ms));
  }

  // 口播任务的 payload：参数取自表单，语速/基线的冲突在这里一次性判掉
  function talkPayload(text) {
    const payload = {
      lane: 'talk',
      novel_text: text,
      aspect_ratio: $('fAr').value,
      talk_engine: 'edge-tts',
      talk_voice: $('fVoice').value,
      talk_rate: $('fRate').value,
      talk_cps: CPS[$('fRate').value] || 4.6,
      talk_style: $('fStyle').value,
    };
    // 勾了就强制重算：改了语速/音色/动效时，别让"产物比上游新"把整条链吃掉（P19）
    payload.talk_force = !!($('talkForce') && $('talkForce').checked);
    // 填了输出目录就往那里续跑（P22）：不填仍是每次新建 run-目录的老行为
    const od = ($('outDir') ? $('outDir').value : '').trim().replace(/^"|"$/g, '');
    if (od) { payload.output_dir = od; payload.reuse = true; payload.resume = true; }
    if ($('fRender')) payload.talk_render = $('fRender').value;
    if ($('fMotion')) payload.talk_motion = $('fMotion').value;
    // 镜头配方（P32）：选了配方就把展开后的三个值一起发（服务端还会再展开一次，
    // 外部调用只传 talk_recipe 也能生效）；带 zoom/dir 是为了体检能逐键对照参数。
    if ($('fRecipe') && $('fRecipe').value) {
      const r = recById($('fRecipe').value);
      payload.talk_recipe = $('fRecipe').value;
      if (r) { payload.talk_motion = r.motion; payload.talk_zoom = r.zoom; payload.talk_dir = r.dir; }
    }
    // 参考基线（拆片任务的 pace_baseline.json）：填了才带，空着等同于"不用基线"
    const base = ($('talkBaseline') ? $('talkBaseline').value : '').trim().replace(/^"|"$/g, '');
    if (base) payload.talk_baseline = base;
    // P111：插画张数上限进表单。以前只能改配置或命令行，人在页面上看不见"这一片最多几张图"。
    // 0 = 不限；非 0 时必须是 0–40 的整数，超范围当场拒（别让一个手误变成 400 张图）。
    if ($('fArtMax')) {
      const raw = String($('fArtMax').value || '').trim();
      if (raw !== '') {
        const n = Number(raw);
        if (!Number.isFinite(n) || n < 0 || n > 40) {
          throw new Error('插画上限要填 0–40 的整数（0 = 不限）');
        }
        payload.talk_art_max = Math.round(n);
      }
    }
    if ($('fRate').value === 'auto' && !base) {
      throw new Error('语速选了「跟随基线」，但参考基线没填；要么填路径，要么换成具体百分比');
    }
    return payload;
  }

  async function submit() {
    const text = $('script').value.trim();
    const msg = $('submitMsg');
    const btn = $('submitBtn');
    if (!text) { msg.className = 'msg err'; msg.textContent = '口播稿不能为空'; return; }
    if (text.length < 20) { msg.className = 'msg err'; msg.textContent = '太短了：至少 20 字才有成片意义'; return; }

    btn.disabled = true;
    msg.className = 'msg'; msg.textContent = '提交中…';
    let payload;
    try {
      payload = talkPayload(text);
    } catch (e) {
      msg.className = 'msg err'; msg.textContent = e.message;
      btn.disabled = false;
      return;
    }
    // 提案（P31）：只有"服务端按这段稿算过、且稿没再改"才带上——签字的那份必须
    // 就是这次要跑的那份，否则详情页的"提案 vs 实际"就是拿别人的数在验自己。
    if (propDoc && propDoc.ok && propDoc.text === text) {
      payload.talk_proposal = JSON.stringify({
        version: propDoc.version, count: propDoc.count, chars: propDoc.chars,
        total_sec: propDoc.total_sec, cps: propDoc.cps, cps_source: propDoc.cps_source,
        cps_note: propDoc.cps_note, rate: propDoc.rate, gap: propDoc.gap,
        sentences: propDoc.sentences,
      });
    }
    // 填了已有目录才体检：新目录没什么可检的，别为了形式多一次请求
    if (payload.output_dir) {
      const pcParams = {
        talk_voice: payload.talk_voice, talk_rate: payload.talk_rate,
        talk_style: payload.talk_style, talk_motion: payload.talk_motion,
        talk_render: payload.talk_render, talk_engine: payload.talk_engine,
        talk_baseline: payload.talk_baseline, talk_force: !!payload.talk_force,
        talk_recipe: payload.talk_recipe, talk_zoom: payload.talk_zoom,
        talk_dir: payload.talk_dir,
      };
      const gate = await precheckGate('talk', payload.output_dir, 'talkCard', !!payload.talk_force, pcParams);
      if (!gate || gate.ok === false) {
        msg.className = 'msg'; msg.textContent = '已停在体检这一步，没提交';
        btn.disabled = false;
        return;
      }
      // 面板里点了「↻ 重算这一步」：只把这一步的判据关掉，别的步骤照旧沿用（P24）
      if (gate.forceStep) {
        const k = gate.stepKey || 'talk_force_step';
        payload[k] = gate.forceStep;
        pendingStep = gate.stepLabel || gate.forceStep;
        // 刚才那次预测是"还没点这一步"的数（沿用 5 步）；点了以后要按新判据重算一遍，
        // 否则回执会自相矛盾：「只重跑图板」+「预计沿用 5 步（…图板…）」
        const p2 = await precheckLane('talk', payload.output_dir, Object.assign({}, pcParams, { [k]: gate.forceStep }));
        if (p2) pendingPrecheck = { lane: 'talk', p: p2 };
      }
    }
    try {
      const d = await postRun(payload);
      msg.className = 'msg ok';
      msg.textContent = '已提交 ' + d.id + (d.status === 'queued' ? '（排队中）' : '')
        + receiptNote();
      S.jid = d.id;
      S.submitted = d.id;
      showProgress(true);
      poll();
      setTimeout(loadJobs, 800);
    } catch (e) {
      msg.className = 'msg err';
      msg.textContent = '提交失败：' + e.message;
    } finally {
      btn.disabled = false;
    }
  }

  // 回执追加的一句：这次会往哪个目录续跑、预计沿用几步（体检给的预测）
  function receiptNote() {
    const pre = pendingPrecheck && pendingPrecheck.p;
    const step = pendingStep;
    pendingPrecheck = null;
    pendingStep = '';
    if (!pre || !pre.dir) return '';
    const t = (pre.predict && pre.predict.text) || '';
    const est = (pre.predict && pre.predict.est_text) || '';
    return '；这次往 ' + shortDir(pre.dir) + ' 续跑'
      + (step ? '，只重跑「' + step + '」这一步' : '')
      + (t ? '，' + t : '')
      + (est ? '，' + est : '');
  }

  // ── 提交：批量（一次粘多篇，--- 分隔）───────────────
  // 逐条顺序 POST：服务端的名额闸门会把超出的收成 queued，天然形成 FIFO 队列，
  // 所以前端不需要并发轰接口（并发轰反而会让"谁先到"取决于网络抖动）。
  async function submitBatch() {
    const msg = $('submitMsg');
    const btn = $('batchBtn');
    const raw = $('script').value;
    const parts = LB ? LB.splitScriptBatch(raw) : [String(raw || '').trim()].filter(Boolean);
    if (!parts.length) { msg.className = 'msg err'; msg.textContent = '口播稿不能为空'; return; }
    if (!LB) { msg.className = 'msg err'; msg.textContent = '批量脚本没加载（lanes_batch.js），请强刷页面'; return; }
    // 先整批校验，别提交到一半才报"第 3 篇太短"——半批落库比不提交更难收拾
    const short = parts.map((p, i) => [i + 1, p.replace(/\s/g, '').length]).filter(([, n]) => n < 20);
    if (short.length) {
      msg.className = 'msg err';
      msg.textContent = '第 ' + short.map(([i]) => i).join('、') + ' 篇不足 20 字，先补上或删掉再提交';
      return;
    }
    // 批量 + 输出目录 = 多条任务写同一个目录（后端会 409，且即使写进去也会互相覆盖）
    if ($('outDir') && $('outDir').value.trim()) {
      msg.className = 'msg err';
      msg.textContent = '批量提交不能填输出目录：多条任务会写同一个目录。要批量请先清空输出目录';
      return;
    }
    let payloads;
    try {
      payloads = parts.map(p => talkPayload(p));
    } catch (e) {
      msg.className = 'msg err'; msg.textContent = e.message;
      return;
    }
    btn.disabled = true;
    const results = [];
    for (let i = 0; i < payloads.length; i++) {
      msg.className = 'msg';
      msg.textContent = `提交中… ${i + 1}/${payloads.length}`;
      try {
        const d = await postRun(payloads[i]);
        results.push({ id: d.id, status: d.status, queue_pos: d.queue_pos });
      } catch (e) {
        results.push({ error: e.message });
      }
    }
    // /api/run 的响应里排队位次要等 worker 探一次名额才有，等一会儿补一次，
    // 回执才能说清「排第几位」，而不是笼统的"排队中"
    const queued = results.filter(r => r.id && r.status === 'queued');
    if (queued.length) {
      await new Promise(res => setTimeout(res, 1200));
      for (const r of queued) {
        try {
          const d = await jget('/api/job/' + r.id);
          if (d && d.job) { r.queue_pos = d.job.queue_pos; r.status = d.job.status || r.status; }
        } catch (e) {}
      }
    }
    const failed = results.some(r => r.error);
    msg.className = failed ? 'msg err' : 'msg ok';
    msg.textContent = LB.summarizeBatch(results, { total: payloads.length });
    // 登记成本批（P9）：之后逐条跟状态，可只停/只重提这一批
    startBatch('talk', results, payloads, parts.map(p => (LP ? LP.headOf(p, 24) : p.slice(0, 24))));
    const first = results.find(r => r.id);
    if (first) {
      S.jid = first.id; S.submitted = first.id;
      showProgress(true); poll();
    }
    setTimeout(loadJobs, 900);
    btn.disabled = false;
  }

  // ── 提交：拆片分析 ───────────────────────────────────
  function isVideoPath(p) {
    return /\.(mp4|mov|mkv|webm|avi|m4v|flv|ts)$/i.test(p);
  }

  function reversePayload(src, withDir) {
    const sheet = Number($('fSheet').value);
    const payload = {
      lane: 'reverse',
      novel_text: src,
      reverse_src: src,
      reverse_scene: Number($('fScene').value),
      reverse_sheet: sheet,
      reverse_sheet_on: sheet > 0,
      // 勾了就强制重算：改了灵敏度/想复核时，别让"产物比输入新"把这一步吃掉（P18）
      reverse_force: !!($('forceRecompute') && $('forceRecompute').checked),
    };
    // 输出目录只给单条提交：批量共用同一个目录会互相覆盖（后端会 409，不如这里就不给）
    const od = withDir && $('revOutDir') ? $('revOutDir').value.trim().replace(/^"|"$/g, '') : '';
    if (od) { payload.output_dir = od; payload.reuse = true; payload.resume = true; }
    return payload;
  }

  async function submitReverse() {
    const src = ($('srcPath').value || '').trim().replace(/^"|"$/g, '');
    const msg = $('revMsg');
    const btn = $('revSubmitBtn');
    if (!src) { msg.className = 'msg err'; msg.textContent = '先填参考片路径'; return; }
    if (!isVideoPath(src)) {
      msg.className = 'msg err'; msg.textContent = '看着不像视频文件（要 .mp4 / .mov / .mkv …）'; return;
    }
    const revDir = ($('revOutDir') ? $('revOutDir').value : '').trim().replace(/^"|"$/g, '');
    const revPayload = reversePayload(src, true);
    if (revDir) {
      const forced = !!($('forceRecompute') && $('forceRecompute').checked);
      const revPc = {
        reverse_scene: revPayload.reverse_scene, reverse_sheet: revPayload.reverse_sheet,
        reverse_sheet_on: revPayload.reverse_sheet_on, reverse_src: revPayload.reverse_src,
        reverse_force: forced,
      };
      const gate = await precheckGate('reverse', revDir, 'reverseCard', forced, revPc);
      if (!gate || gate.ok === false) {
        msg.className = 'msg'; msg.textContent = '已停在体检这一步，没提交';
        btn.disabled = false;
        return;
      }
      if (gate.forceStep) {
        const k = gate.stepKey || 'reverse_force_step';
        revPayload[k] = gate.forceStep;
        pendingStep = gate.stepLabel || gate.forceStep;
        const p2 = await precheckLane('reverse', revDir, Object.assign({}, revPc, { [k]: gate.forceStep }));
        if (p2) pendingPrecheck = { lane: 'reverse', p: p2 };
      }
    }
    btn.disabled = true;
    msg.className = 'msg'; msg.textContent = '提交中…';
    try {
      const d = await postRun(revPayload);
      msg.className = 'msg ok';
      msg.textContent = '已提交 ' + d.id + (d.status === 'queued' ? '（排队中）' : '')
        + receiptNote();
      try { localStorage.setItem('lanes.rev', JSON.stringify({ srcPath: src })); } catch (e) {}
      S.jid = d.id; S.submitted = d.id; S.lane = 'reverse';
      close();
      showProgress(true);
      poll();
      setTimeout(loadJobs, 800);
    } catch (e) {
      msg.className = 'msg err';
      msg.textContent = '提交失败：' + e.message;
    } finally {
      btn.disabled = false;
    }
  }

  // ── 提交：轻剪辑（会写盘，只写自己的 output_dir）──────────
  // 前端只管「路径 + 剪辑单」这两件事；越界/重叠/零长一律由 C1 拒，页面不许自己
  // 先"修好"再提交——那样用户看到的剪辑单就不是他写的那份了。
  async function submitCut() {
    const src = ($('cutSrc').value || '').trim().replace(/^"|"$/g, '');
    const edits = ($('cutEdits').value || '').trim();
    const msg = $('cutMsg');
    const btn = $('cutSubmitBtn');
    if (!src) { msg.className = 'msg err'; msg.textContent = '先填源片路径'; return; }
    if (!isVideoPath(src)) {
      msg.className = 'msg err'; msg.textContent = '看着不像视频文件（要 .mp4 / .mov / .mkv …）'; return;
    }
    if (!edits) { msg.className = 'msg err'; msg.textContent = '先写剪辑单（一行一条：0-3.2）'; return; }
    const payload = {
      lane: 'cut',
      novel_text: src,        // 服务端要求有入口文本；cut 的"文本"就是源片路径
      cut_src: src,
      cut_edits: edits,
      cut_crf: Number(($('cutCrf') || {}).value || 20) || 20,
    };
    const od = ($('cutOutDir') ? $('cutOutDir').value : '').trim().replace(/^"|"$/g, '');
    if (od) { payload.output_dir = od; payload.reuse = true; payload.resume = true; }
    // P37：提交前体检。剪这一支路没有"沿用"可说，但体检能当场判死单
    // （源片不在 / 剪辑单解析不过 / 段数对不上片长），省下的是一次白跑。
    const gate = await precheckGate('cut', od, 'cutCard', false,
      { cut_src: src, cut_edits: edits, cut_crf: payload.cut_crf });
    if (gate && gate.ok === false) {
      msg.className = 'msg'; msg.textContent = '按「先不提交」停下了；单子没改，改完再点开始剪';
      return;
    }
    btn.disabled = true;
    msg.className = 'msg'; msg.textContent = '提交中…';
    try {
      const d = await postRun(payload);
      msg.className = 'msg ok';
      msg.textContent = '已提交 ' + d.id + (d.status === 'queued' ? '（排队中）' : '') + receiptNote();
      try { localStorage.setItem('lanes.cut', JSON.stringify({ cutSrc: src, cutEdits: edits })); } catch (e) {}
      S.jid = d.id; S.submitted = d.id; S.lane = 'cut';
      close();
      showProgress(true);
      poll();
      setTimeout(loadJobs, 800);
    } catch (e) {
      msg.className = 'msg err';
      msg.textContent = '提交失败：' + e.message;
    } finally {
      btn.disabled = false;
    }
  }

  // ── 代码视频（P89）─────────────────────────────────────
  // 样例表：六种镜头各来一条，总长 25.2s。给它是为了让人"先看到一条成片再改字"，
  // 不是为了替人写脚本——表里的每一个数都是可以随便改的。
  const CODEV_SAMPLE = {
    title: '样例 · 六镜', shots: [
      { type: 'title', dur: 3.2, kicker: '样例标题', title: '六种镜头', sub: '标题 / 数字 / 条形 / 折线 / 步骤 / 引语，各来一条' },
      { type: 'kpi', dur: 4.0, label: '这一个数字是什么', num: 417, unit: '份', cap: '副题写在这里；三行以内不会截断，超过三行才加省略号' },
      { type: 'bars', dur: 4.5, trans: 'cut', title: '条形对比（v 是 0–1 的占比；这一镜用硬切进来）', items: [{ k: 'A', v: 0.92 }, { k: 'B', v: 0.61 }, { k: 'C', v: 0.34 }] },
      { type: 'line', dur: 4.5, trans: 'wipe', title: '折线走势（这一镜用从左擦入）', points: [12, 18, 16, 27, 41], labels: ['一', '二', '三', '四', '五'] },
      { type: 'steps', dur: 4.0, title: '步骤（2–5 步）', items: ['第一步', '第二步', '第三步'] },
      { type: 'quote', dur: 3.5, text: '引语一句话，别太长，两行以内最好看。', by: '署名' },
    ],
  };

  function fillCodevSample() {
    const box = $('codevEdit');
    if (!box) return;
    // 只填表，不提交：填完还能改，改完再点「开始渲」
    box.value = JSON.stringify(CODEV_SAMPLE, null, 2);
    const msg = $('codevMsg');
    if (msg) { msg.className = 'msg'; msg.textContent = '样例表已填入（没提交），改完再点开始渲'; }
  }

  // ── 一句大白话起草剪辑表（P123）────────────────────────────────
  // 三道边界写在函数里：只填框不提交、失败要说清"手写表没受影响"、机器改过的
  // 地方（补时长 / 百分数换占比 / 砍镜）必须原样报出来——静默改数是 P100 否过的。
  // 上一次起草成功的表（P124 改稿要用它）：只在内存里，刷新页面就没了。
  // 落 localStorage 会让人第二天点「改这一稿」改到一张不认识的表——那比没有更坏。
  let codevLastDoc = null;

  // 起草/改稿共用一条路（P124）：两者只差 payload 里多不多 prev + tweak，
  // 回话与错误处理一模一样。分头写两遍，必然有一处忘了清按钮或忘了填表。
  async function codevDraftRun(body, btn, busyText) {
    const msg = $('codevMsg');
    if (btn) btn.disabled = true;
    if (msg) { msg.className = 'msg'; msg.textContent = busyText; }
    try {
      const r = await fetch('/api/lanes/codev/draft', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok || d.error) throw new Error(d.error || ('HTTP ' + r.status));
      if (!d.ok) {
        if (msg) {
          msg.className = 'msg err';
          msg.textContent = '草稿没过校验器：' + ((d.problems || []).slice(0, 3).join('；') || '未知')
            + '。改一改要点再起草，或直接手写表';
        }
        return;
      }
      const box = $('codevEdit');
      if (box) box.value = d.src || JSON.stringify(d.doc, null, 2);
      codevLastDoc = d.doc || null;
      const row = $('codevTweakRow');
      if (row && codevLastDoc) row.hidden = false;
      const shots = (d.doc && d.doc.shots) || [];
      const sec = shots.reduce((a, x) => a + (Number(x.dur) || 0), 0);
      const notes = d.notes || [];
      if (msg) {
        msg.className = 'msg ok';
        msg.textContent = (d.tweak ? '改完填进表了：' : '草稿已填进剪辑表：')
          + shots.length + ' 镜 / ' + sec.toFixed(1) + 's'
          + '（' + ((d.ms || 0) / 1000).toFixed(1) + 's 起草）'
          + (notes.length ? ' · 机器改过：' + notes.slice(0, 2).join('；') : '')
          + ' · 没提交，改完再点开始渲';
      }
    } catch (e) {
      if (msg) { msg.className = 'msg err'; msg.textContent = '起草失败：' + e.message; }
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  function codevDraftBase() {
    return {
      topic: (($('codevTopic') || {}).value || '').trim(),
      seconds: Number((($('codevSecs') || {}).value) || 25) || 25,
      shots: Number((($('codevShots') || {}).value) || 8) || 8,
      style: (($('codevStyle') || {}).value || 'signal'),
      ar: (($('codevAr') || {}).value || '9:16'),
      fps: Number((($('codevFps') || {}).value) || 30) || 30,
    };
  }

  async function draftCodev() {
    const msg = $('codevMsg');
    const body = codevDraftBase();
    if (!body.topic) {
      if (msg) { msg.className = 'msg err'; msg.textContent = '先在「一句大白话」里写这条要讲什么'; }
      return;
    }
    return codevDraftRun(body, $('codevDraftBtn'), '起草中（一次对话模型，约几秒）…');
  }

  // 改稿（P124）：把上一版整份送回去，只按一句话动。没有上一稿就直说，
  // 不要偷偷改成"重新起草"——那正是"越改越远"的来路。
  async function tweakCodev() {
    const msg = $('codevMsg');
    const tweak = (($('codevTweak') || {}).value || '').trim();
    if (!tweak) {
      if (msg) { msg.className = 'msg err'; msg.textContent = '先写这一句要改什么（比如：第 2 镜标题换成「睡眠债」）'; }
      return;
    }
    if (!codevLastDoc) {
      if (msg) { msg.className = 'msg err'; msg.textContent = '还没有上一稿可改：先点「起草剪辑表」一次'; }
      return;
    }
    const body = codevDraftBase();
    if (!body.topic) body.topic = '（接着上一稿改）';
    body.prev = codevLastDoc;
    body.tweak = tweak;
    return codevDraftRun(body, $('codevTweakBtn'), '按你那一句改稿中（只该动被点名的镜）…');
  }

  // ── 「只改这镜」（P126）──────────────────────────────────────
  // 为什么要它：P125 之后，"改稿只认点名的镜"已经是硬保证，但**点名还得靠模型自报**——
  // 人不写"第 3 镜"、或者模型报了 3 却顺手也改了 5，都要多绕一道。
  // 这条路上镜号由人点、由页面给（touched），模型只负责"把这个字段改成这个值"。
  // 字段清单按镜头类型给：对着 kpi 镜列"引文/出处"这种字段，等于让人改一个不存在的键。
  const CV_ONE_FIELDS = {
    title: [['kicker', '眉题'], ['title', '主标题']],
    kpi: [['label', '标签'], ['num', '数字'], ['unit', '单位']],
    bars: [['items', '条目（JSON 数组，k/v）']],
    line: [['raw', '数据点（逗号分隔或 JSON 数组）']],
    steps: [['items', '步骤（逗号分隔或 JSON 数组）']],
    quote: [['text', '引文'], ['by', '出处']],
  };

  function cvBrief(s) {
    if (!s || typeof s !== 'object') return '';
    if (s.type === 'title') return (s.kicker ? s.kicker + ' / ' : '') + (s.title || '');
    if (s.type === 'kpi') return (s.label || '') + ' → ' + s.num + (s.unit || '');
    if (s.type === 'bars') return (s.items || []).map(function (x) { return x.k + ' ' + Math.round(x.v * 100) + '%'; }).join(' · ');
    if (s.type === 'line') return (s.raw || []).join(' → ');
    if (s.type === 'steps') return (s.items || []).join(' → ');
    if (s.type === 'quote') return (s.text || '') + (s.by ? '（' + s.by + '）' : '');
    return '';
  }

  // 详情页当前这张表：改这镜要把整份送回 draft，模型才知道"在改哪一版"。
  let codevOneDoc = null;

  function tweakOne(jid, n) {
    const box = $('tweakOneBox');
    if (!box) return;
    box.hidden = false;
    const cur = codevOneDoc;
    const shotsArr = (cur && cur.doc && cur.doc.shots) || [];
    if (!cur || String(cur.jid) !== String(jid) || !shotsArr[n - 1]) {
      box.innerHTML = '<div class="meta-row" style="color:var(--bad);margin-top:8px">这一屏没有第 '
        + n + ' 镜的表（改表后要重新打开详情）：先关掉再点一次</div>';
      return;
    }
    const sh = shotsArr[n - 1];
    const fields = CV_ONE_FIELDS[sh.type] || [['title', '文字']];
    box.innerHTML = '<div class="card" style="margin-top:10px;padding:10px 12px;border:1px solid var(--line);'
      + 'border-radius:8px;background:var(--card)">'
      + '<div class="meta-row" style="margin-bottom:8px">只改第 <b style="color:var(--accent)">' + n + '</b> 镜'
      + ' <span style="color:var(--fg3)">（' + esc(sh.type || '') + '）现在是「' + esc(cvBrief(sh)) + '」</span></div>'
      + '<div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">'
      + '<select id="oneField" style="font-size:12px">'
      + fields.map(function (f) { return '<option value="' + esc(f[0]) + '">' + esc(f[1]) + '</option>'; }).join('')
      + '</select>'
      + '<input id="oneVal" type="text" placeholder="填新的值" style="flex:1;min-width:240px;font-size:12px">'
      + '<button class="btn" type="button" id="oneGo" style="font-size:12px">让模型只改这一镜</button>'
      + '<button class="ghost" type="button" id="oneClose" style="font-size:12px">收起</button>'
      + '</div>'
      + '<div class="meta-row" id="oneMsg" style="margin-top:8px"></div>'
      + '<div id="oneOut"></div></div>';
    const msg = $('oneMsg');
    const go = $('oneGo');
    if ($('oneClose')) $('oneClose').addEventListener('click', function () { box.hidden = true; });
    if (!go) return;
    go.addEventListener('click', function () {
      const field = (($('oneField') || {}).value || '').trim();
      const val = (($('oneVal') || {}).value || '').trim();
      if (!val) { msg.className = 'meta-row'; msg.style.color = 'var(--warn)'; msg.textContent = '先填新的值'; return; }
      // 送回去的是**路径**，不是"第 N 镜的标题"这种含糊说法：模型照着改，代码再按 touched 卡一道
      const path = 'shots[' + (n - 1) + '].' + field;
      const body = {
        topic: '（按已有表改第 ' + n + ' 镜）',
        prev: cur.doc,
        tweak: '只改第 ' + n + ' 镜的 ' + path + '，改成：' + val + '。其它字段、其它镜一个都不要动。',
        touched: [n],
        shots: shotsArr.length,
        seconds: Math.round(shotsArr.reduce(function (a, x) { return a + (Number(x.dur) || 0); }, 0)) || 25,
        ar: cur.doc.ar || '9:16',
        style: cur.doc.style || 'signal',
        fps: cur.doc.fps || 30,
      };
      go.disabled = true;
      msg.className = 'meta-row'; msg.style.color = 'var(--fg3)';
      msg.textContent = '改这一镜中（只动第 ' + n + ' 镜，别的一律按上一版还原）…';
      fetch('/api/lanes/codev/draft', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      }).then(function (r) {
        return r.json().then(function (d) { return { ok: r.ok, d: d }; });
      }).then(function (x) {
        const d = x.d || {};
        if (!x.ok || d.error) throw new Error(d.error || 'HTTP');
        if (!d.ok) {
          msg.style.color = 'var(--bad)';
          msg.textContent = '改完没过校验器：' + ((d.problems || []).slice(0, 3).join('；') || '未知');
          return;
        }
        const ns = ((d.doc && d.doc.shots) || [])[n - 1] || {};
        msg.style.color = 'var(--good)';
        msg.textContent = '改好了：第 ' + n + ' 镜现在是「' + cvBrief(ns) + '」'
          + '（清单由页面给 = ' + (d.tweak_by === 'pin' ? '按你点的这一镜' : '按模型自报')
          + (d.ms ? ' · ' + (d.ms / 1000).toFixed(1) + 's' : '') + '）'
          + ((d.notes || []).length ? ' · 机器改过：' + d.notes.slice(0, 2).join('；') : '');
        const out = $('oneOut');
        if (out) {
          out.innerHTML = '<div style="margin-top:8px;display:flex;gap:8px;align-items:center;flex-wrap:wrap">'
            + '<button class="btn" type="button" id="oneFill" style="font-size:12px">填进剪辑表</button>'
            + '<span style="color:var(--fg3);font-size:12px">填完还是要点「开始渲」才会出片；这一屏不会变</span></div>'
            + '<pre style="margin-top:8px;max-height:200px;overflow:auto;font-size:12px;'
            + 'background:var(--bg2);padding:8px;border-radius:6px">'
            + esc(JSON.stringify(d.doc || {}, null, 1)) + '</pre>';
          if ($('oneFill')) {
            $('oneFill').addEventListener('click', function () {
              const bx = $('codevEdit');
              if (bx) bx.value = d.src || JSON.stringify(d.doc, null, 2);
              codevLastDoc = d.doc || null;
              if ($('codevTweakRow')) $('codevTweakRow').hidden = false;
              cvScaleHint();
              msg.textContent = '已填进剪辑表（第 ' + n + ' 镜那一处是新的），改完点开始渲';
            });
          }
        }
      }).catch(function (e) {
        msg.style.color = 'var(--bad)';
        msg.textContent = '改稿失败：' + (e && e.message ? e.message : '未知');
      }).then(function () { go.disabled = false; });
    });
  }

  // 镜号输入（P125）：`3`、`1,2,3`、`1-3`、`1 2 3` 都收，去重保序，最多 3 个。
  // 上限放在前端是因为后端也会挡（>3 回 400），两处都挡才不会被"填了个 1-9"卡住。
  function cvShotList(v) {
    const s = String(v || '').trim();
    const out = [];
    if (!s) return out;
    function push(n) {
      if (n >= 1 && out.indexOf(n) < 0 && out.length < 3) out.push(n);
    }
    s.split(/[,，、\s]+/).forEach(function (part) {
      const m = /^(\d+)\s*[-~－]\s*(\d+)$/.exec(part);
      if (m) {
        const a = Number(m[1]);
        const b = Number(m[2]);
        for (let i = Math.min(a, b); i <= Math.max(a, b); i += 1) push(i);
      } else if (/^\d+$/.test(part)) {
        push(Number(part));
      }
    });
    out.sort(function (x, y) { return x - y; });
    return out;
  }

  // 试听音色（P123）：只合成一句，出声即止。不用 <audio> 的 blob 那套——
  // 后端把样音落在 output/_voice_try/ 下、按"音色+语速"的短哈希复用，
  // 同一个组合点第二次就是秒回（cached）。
  async function tryCodevVoice() {
    const msg = $('codevMsg');
    const btn = $('codevVoiceTryBtn');
    const box = $('codevVoiceTryBox');
    const voice = ((($('codevVoiceName') || {}).value || '').trim());
    const rate = ((($('codevVoiceRate') || {}).value || '').trim());
    if (btn) btn.disabled = true;
    // 念第几镜（P124）：填了就把这一镜的真句送去合成。试听要回答的是
    // "这一镜念出来多长"，那句通用试音回答不了这件事。
    const body = { voice, rate: rate || '+0%' };
    // 念第几镜（P124）：填了就把这一镜的真句送去合成。试听要回答的是
    // "这一镜念出来多长"，那句通用试音回答不了这件事。
    // P125 起还认连念：`1,2,3` 或 `1-3` 都收，最多 3 镜——单句只验一句的长度，
    // 句间那点呼吸对不对只有连着听才知道。
    let shots = [];
    try { shots = cvShotList((($('codevVoiceShot') || {}).value) || ''); } catch (e) { shots = []; }
    if (shots.length > 1) {
      const raw = (($('codevEdit') || {}).value || '').trim();
      let probe = null;
      try { probe = JSON.parse(raw); } catch (e) { probe = null; }
      if (!probe || !Array.isArray(probe.shots) || !probe.shots.length) {
        if (btn) btn.disabled = false;
        if (msg) { msg.className = 'msg err'; msg.textContent = '连念这几镜得先在「剪辑表」里有表'; }
        return;
      }
      body.shots = shots;
      body.edit = probe;
    } else if (shots.length === 1) {
      const shot = shots[0];
      const raw = (($('codevEdit') || {}).value || '').trim();
      let probe = null;
      try { probe = JSON.parse(raw); } catch (e) { probe = null; }
      if (!probe || !Array.isArray(probe.shots) || !probe.shots.length) {
        if (btn) btn.disabled = false;
        if (msg) { msg.className = 'msg err'; msg.textContent = '要念第 ' + shot + ' 镜得先在「剪辑表」里有表'; }
        return;
      }
      body.shot = shot;
      body.edit = probe;
    }
    if (msg) {
      msg.className = 'msg';
      msg.textContent = shots.length > 1
        ? ('连念第 ' + shots.join('、') + ' 镜（edge-tts，要联网）…')
        : (shots.length === 1 ? ('合成第 ' + shots[0] + ' 镜的真句（edge-tts，要联网）…')
          : '合成一句试音中（edge-tts，要联网）…');
    }
    try {
      const r = await fetch('/api/lanes/codev/voice-try', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        // 留空就等于"用全局默认音色"：后端收到空串会走 norm_voice → 默认那把嗓子
        body: JSON.stringify(body),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok || d.error) throw new Error(d.error || ('HTTP ' + r.status));
      if (box) {
        box.hidden = false;
        const segs = Array.isArray(d.segments) ? d.segments : null;
        // 原生 audio 控件是白底，深色页面里一块白板很扎眼：翻转亮度再回旋色相，
        // 控件本体还是系统的（拖动、音量、菜单都照旧），只是配色融进暗底。
        box.innerHTML = '<audio controls autoplay src="' + esc(d.url) + '"'
          + ' style="width:100%;height:34px;filter:invert(0.9) hue-rotate(180deg) brightness(0.95)"></audio>'
          + '<div class="hint" style="margin-top:4px">' + esc(d.voice) + ' · ' + d.sec + 's'
          + (segs ? (' · 连念 ' + segs.length + ' 镜 · 中间各 ' + (d.gap_ms || 80) + 'ms')
            : (d.shot ? ' · 第 ' + d.shot + ' 镜的真句' : ''))
          + (d.cached ? ' · 复用上次那条' : '') + ' · ' + d.ms + 'ms</div>'
          + (segs ? ('<div class="hint" style="margin-top:2px">'
            + segs.map(function (x) {
              return '第 ' + x.shot + ' 镜 ' + x.sec + 's / 镜长 ' + x.dur + 's'
                + (x.over > 0.05 ? ('（超 ' + x.over + 's）') : '');
            }).join('　') + '</div>') : '')
          // P126：超了的镜给"砍几个字就装得下"的现成句子。以前只报"超 1.3 秒"，
          // 人还得自己数着删；现在把裁好的那句摆出来，点一下直接填进表里的这一镜。
          // 句子放在 span 里、按钮只传"我自己"，不让文本进 onclick——
          // 文案里有引号或尖括号时，内联字符串是最容易写出半截 HTML 的地方。
          + (segs && segs.some(function (x) { return x.cut_chars > 0; })
            ? ('<div class="hint" style="margin-top:4px">' + segs.map(function (x) {
              if (!(x.cut_chars > 0)) return '';
              return '<div style="margin-top:3px">第 ' + x.shot + ' 镜砍 ' + x.cut_chars + ' 个字'
                + '（' + x.chars + '→' + (x.chars - x.cut_chars) + ' 字）就装得下：'
                + '<span class="trimtxt" data-shot="' + x.shot + '" style="color:var(--fg)">'
                + esc(x.trim) + '</span>'
                + '<button class="ghost" type="button" style="font-size:12px;padding:0 6px;margin-left:6px"'
                + ' onclick="LanesUI.fillTrimFrom(this)" title="把这句话填进剪辑表这一镜的主文字字段">'
                + '填进这一镜</button></div>';
            }).join('') + '</div>') : '');
      }
      if (msg) {
        msg.className = 'msg ok';
        const segs = Array.isArray(d.segments) ? d.segments : null;
        const over = segs ? segs.filter(function (x) { return x.over > 0.05; }) : [];
        msg.textContent = segs
          ? ('连念 ' + segs.length + ' 镜共 ' + d.sec + 's'
             + (over.length ? ('，第 ' + over.map(function (x) { return x.shot; }).join('、')
               + ' 镜超了镜长') : '，几镜都装得下'))
          : (d.shot
            ? ('第 ' + d.shot + ' 镜念了 ' + d.sec + 's。比这一镜长就先调语速，再不行才改字')
            : ('试音好了（' + d.voice + '）。好听就照这个提交，不好听换一个再听'));
      }
    } catch (e) {
      if (msg) { msg.className = 'msg err'; msg.textContent = '试听失败：' + e.message; }
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  // P126：行上试听。整页共用一个 Audio——每条都 new 一个的话，连点几行会叠着响，
  // 而且旧的在播新的进来还得自己找出来停掉。
  // P127：同一行再点一次换"全轨"（不切 3 秒，整条音效轨原样播），第三下停。
  // 为什么不直接给两个按钮：列表行已经挤了十来项，多一个标会更难扫；"再点一下"
  // 是这排小标里已经用过的动作（覆盖那一项也是点一下跳过去）。
  let sfxTryAudio = null;
  let sfxTryJid = '';
  let sfxTryMode = '';        // '' / 'sample' / 'full'
  async function sfxTry(jid, el) {
    if (!jid) return;
    if (el && !el.dataset.orig) el.dataset.orig = String(el.textContent || '');
    const orig = el ? el.dataset.orig : '';
    const playing = !!(sfxTryAudio && !sfxTryAudio.paused && sfxTryJid === jid);
    let mode = 'sample';
    if (playing && sfxTryMode === 'sample') {
      mode = 'full';                      // 样带听着还行，想听整条
    } else if (playing && sfxTryMode === 'full') {
      sfxTryAudio.pause();                // 第三下：停
      sfxTryMode = '';
      if (el) { el.textContent = orig; el.title = '点一下切 3 秒试听；再点一下听整条音效轨；第三下停'; }
      return;
    }
    const q = mode === 'full' ? '?full=1' : '';
    if (el) el.textContent = mode === 'full' ? '♪ 取全轨…' : '♪ 取…';
    try {
      const r = await fetch('/api/job/' + encodeURIComponent(jid) + '/codev/sfx-sample' + q);
      const d = await r.json().catch(() => ({}));
      if (!r.ok || !d || !d.url) throw new Error((d && d.error) || ('HTTP ' + r.status));
      if (!sfxTryAudio) {
        sfxTryAudio = new Audio();
        sfxTryAudio.preload = 'auto';
      }
      sfxTryAudio.pause();
      sfxTryAudio.src = d.url;
      sfxTryJid = jid;
      sfxTryMode = mode;
      // 浏览器可能拦自动播放（用户这次是点击触发的，一般放行）；被拦也不算失败，
      // 位置和地址都已经在了，再点一次就能听。
      try { await sfxTryAudio.play(); } catch (e) { /* 静音策略 */ }
      const sec = Number(d.sec || 3);
      if (el) {
        el.textContent = mode === 'full' ? '♪ 全轨 ' + sec.toFixed(1) + 's'
                                         : '♪ ' + sec.toFixed(1) + 's';
        el.title = (d.note || '') + (mode === 'full' ? '' : '（再点一下听整条；第三下停）');
      }
      setTimeout(() => {
        if (el && sfxTryMode === mode && sfxTryJid === jid) {
          el.textContent = mode === 'full' ? '♪ 全轨 ' + sec.toFixed(1) + 's' : orig;
        }
      }, mode === 'full' ? Math.max(3000, sec * 1000 + 400) : 3200);
    } catch (e) {
      if (el) {
        el.textContent = '♪ 听不了';
        el.title = String((e && e.message) || e || '');
      }
      setTimeout(() => { if (el) { el.textContent = orig; } }, 2600);
    }
  }

  // P126：跳到某个卡点。详情页那一行点秒数就调这里——听卡点不该靠拖进度条。
  // 找到播放器、把时间打过去、滚到它、试着播；成片还没出（没有播放器）就什么都不做，
  // 但要让调用处知道没跳成（返回 false），免得"点了没反应"看起来像页面坏了。
  function seekCodev(t) {
    const v = $('codevPlayer');
    if (!v) return false;
    const at = Math.max(0, Number(t) || 0);
    try { v.currentTime = at; } catch (e) { /* 元数据还没到，下面再试一次 */ }
    try { v.scrollIntoView({ block: 'center', behavior: 'smooth' }); } catch (e) { /* 老浏览器 */ }
    try {
      const pr = v.play();
      if (pr && typeof pr.catch === 'function') pr.catch(function () { /* 自动播放被拦：位置已经对了 */ });
    } catch (e) { /* 同上 */ }
    return true;
  }

  // P135：钉住 prev 里这一版 / 解钉。`days` 给 0 就是解钉。
  // 成功必须把详情页重刷一遍——不然点了"钉住"，页面上那句话还是"钉住这版 30 天"，
  // 人会以为没点成、再点一下又变成解钉（P121 那条"异步按钮必须闭环"的同一课）。
  async function pinPrev(jid, days) {
    const id = String(jid || S.jid || '');
    if (!id) return;
    const off = !(Number(days) > 0);
    try {
      const r = await fetch('/api/job/' + encodeURIComponent(id) + '/codev/prev-pin', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(off ? { off: true } : { days: Number(days) || 30 }),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok || !d || !d.ok) throw new Error((d && d.error) || ('HTTP ' + r.status));
      laneMsg(off ? '已解钉：这一份回到按上限裁'
                  : '已钉住：到 ' + ((d.pin || {}).until || '') + ' 之前不会被清掉', true);
      // 无条件重刷这块详情：codev 详情打开时并不写 S.jid（它自己那套状态里
      // 没有这个键），原来那句 `S.jid === id` 在真机上恒假——接口 200、
      // pin.json 也落了，页面却一直写着「钉住这版 30 天」。
      openDetail(id);
    } catch (e) {
      laneMsg('钉没成：' + String((e && e.message) || e || ''), false);
    }
  }

  // P126：把"砍好的那句"填进剪辑表第 n 镜的主文字字段。
  // 主字段按镜头类型定（标题镜是 title、数字镜是 label、引用镜是 text……），
  // 只改这一个键、别的字段一个不碰；填完把最后一稿缓存也更新掉，
  // 否则接着点「改这一稿」改的是填之前的旧表。
  const CV_MAIN_FIELD = {
    title: 'title', kpi: 'label', bars: 'title', line: 'title',
    steps: 'title', quote: 'text',
  };

  function fillTrimFrom(btn) {
    const box = $('codevEdit');
    if (!box || !btn) return;
    // 句子就在按钮前面那个 span 里（textContent 已经是解码后的原文）
    const sp = btn.previousElementSibling;
    const shot = Number((sp && sp.getAttribute && sp.getAttribute('data-shot')) || 0);
    const text = sp ? String(sp.textContent || '') : '';
    if (!shot || !text) return;
    let d = null;
    try { d = JSON.parse(String(box.value || '').trim() || '{}'); } catch (e) { d = null; }
    const sh = d && d.shots && d.shots[shot - 1];
    if (!sh) {
      btn.disabled = true;
      btn.textContent = '表里没有这一镜';
      return;
    }
    const key = CV_MAIN_FIELD[sh.type] || 'title';
    const before = String((sh[key] === null || sh[key] === undefined) ? '' : sh[key]);
    sh[key] = text;
    box.value = JSON.stringify(d, null, 2);
    codevLastDoc = d;
    cvScaleHint();
    btn.disabled = true;
    btn.textContent = '已填';
    const msg = $('codevMsg');
    if (msg) {
      msg.className = 'msg ok';
      msg.textContent = '第 ' + shot + ' 镜的 ' + key + ' 已换成砍好的那句（'
        + before.length + ' 字 → ' + text.length + ' 字）。改完点开始渲。';
    }
  }

  // 导分轨（P123）：点了才跑。产物落在产出目录的 export/ 下（timeline.csv / timeline.json /
  // 导入说明.md），三条音轨仍留在 audio/ 与 final/ 原地不复制——它们本来就在那儿，
  // 复制一份只会让"哪个是最新的"变成一道新问题。
  async function exportTracks(jid, btn) {
    if (!jid) return;
    const msg = $('expMsg');
    if (btn) btn.disabled = true;
    if (msg) msg.textContent = '正在导出…';
    try {
      const r = await fetch('/api/job/' + encodeURIComponent(jid) + '/codev/export', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: '{}',
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok || d.error) throw new Error(d.error || ('HTTP ' + r.status));
      const tr = Object.keys(d.tracks || {});
      if (msg) {
        msg.textContent = '已导出 ' + (d.files || []).length + ' 个文件到 export/（'
          + (tr.join(' / ') || '没有可用音轨') + '）· 不是剪映工程，怎么摆在 导入说明.md 里';
      }
    } catch (e) {
      if (msg) msg.textContent = '导出失败：' + e.message;
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  // 「上次用了什么」（P124）：音效开关、音效套子、清晰度、音色、语速。
  // 只记这五个"每次都得重选"的旋钮，不记主题与剪辑表——那是内容不是偏好，
  // 记住内容会让人第二天一进来就看到别人的旧稿，比空着更坏。
  const CV_PREF_KEY = 'lanes.codev.prefs';

  function cvPrefsLoad() {
    let p = {};
    try { p = JSON.parse(localStorage.getItem(CV_PREF_KEY) || '{}') || {}; } catch (e) { p = {}; }
    const put = function (id, v) {
      const el = $(id);
      if (el && typeof v === 'string') el.value = v;
    };
    put('codevSfx', p.sfx);
    put('codevSfxKit', p.kit);
    put('codevScale', p.scale);
    // P126：按镜 4K 的那几个镜号也记住——同一套片子连着调几版，每次重填很烦。
    put('codevHiShots', p.hi);
    // P129：降噪开关也记住。默认 light：不记住的话每次提交都要重新选一遍，
    // 而绝大多数提交要的就是默认那档。
    put('codevDenoise', p.denoise);
    put('codevVoiceName', p.voice);
    put('codevVoiceRate', p.rate);
  }

  function cvPrefsSave() {
    const g = function (id) { const el = $(id); return el ? String(el.value) : ''; };
    try {
      localStorage.setItem(CV_PREF_KEY, JSON.stringify({
        sfx: g('codevSfx'), kit: g('codevSfxKit'), scale: g('codevScale'),
        hi: g('codevHiShots'),
        denoise: g('codevDenoise'),
        voice: g('codevVoiceName'), rate: g('codevVoiceRate'),
      }));
    } catch (e) { /* 隐私模式下 localStorage 会抛，安静跳过：记不住不该拦住渲染 */ }
  }

  // P126：4K 到底多等多久，直接写在选项里，别让人自己乘。
  // 口径来自 P125 的 4K 对照实测（同一张 25 秒 8 镜表：1080 = 106.6 秒、
  // 4K = 270.1 秒），也就是"4K 比 1080 多花 6.54 秒 / 每 1 秒片长"。
  // 表还没贴、或表里没有 dur 时不给数——宁可只说"4×"，也不编一个假分钟。
  const CV_4K_EXTRA_PER_SEC = 6.54;
  const CV_4K_BASE_PER_SEC = 4.26;    // 1080 自己也不快：25 秒片要 106.6 秒
  // P126：按镜 4K 的口径。单个镜"单独渲一遍 4K"的单价远高于整片渲——
  // 整片 4K 是每 1 秒片长多花 6.54 秒，而单镜要自己起一次渲染器、时间轴又短、开销摊不开，
  // 实测是每 1 秒片长 19.5 秒（120 帧 / 78 秒）。放大便宜：0.85 秒 / 每 1 秒片长。
  // 这两个数是实测校准的，不是估的：18 秒片点名 1 镜，估 196.9 秒 vs 实测 194.8 秒。
  const CV_4K_HI_PER_SEC = 19.50;
  const CV_4K_UP_PER_SEC = 0.85;
  const CV_HI_AUTO_SHARE = 0.30;

  function cvTableSeconds() {
    const el = $('codevEdit');
    if (!el) return 0;
    let d = null;
    try { d = JSON.parse(String(el.value || '').trim() || '{}'); } catch (e) { return 0; }
    if (!d || !Array.isArray(d.shots)) return 0;
    let t = 0;
    d.shots.forEach(function (s) {
      const v = Number(s && s.dur);
      if (Number.isFinite(v) && v > 0) t += v;
    });
    return t;
  }

  function cvFmtMin(sec) {
    if (!(sec > 0)) return '';
    if (sec < 90) return Math.round(sec) + ' 秒';
    return (sec / 60).toFixed(1).replace(/\.0$/, '') + ' 分钟';
  }

  // 按镜 4K：哪些镜要真渲。空 = 不开；auto = 自动挑字多的；也可以填 "2,5,7" 或 "2-4"。
  function cvHiSeconds() {
    const el = $('codevHiShots');
    const spec = el ? String(el.value || '').trim().toLowerCase() : '';
    const t = cvTableSeconds();
    if (!spec || !t) return 0;
    if (spec === 'auto' || spec === 'text' || spec === '1') return t * CV_HI_AUTO_SHARE;
    const box = $('codevEdit');
    let d = null;
    try { d = JSON.parse(String(box && box.value || '').trim() || '{}'); } catch (e) { return 0; }
    const shots = (d && Array.isArray(d.shots)) ? d.shots : [];
    if (!shots.length) return 0;
    const want = new Set();
    spec.replace(/，/g, ',').split(',').forEach(function (part) {
      part = part.trim();
      if (!part) return;
      const mm = part.match(/^(\d+)\s*-\s*(\d+)$/);
      if (mm) {
        let a = Number(mm[1]), b = Number(mm[2]);
        if (a > b) { const tmp = a; a = b; b = tmp; }
        for (let k = a; k <= b; k++) want.add(k);
        return;
      }
      const v = Number(part);
      if (Number.isFinite(v) && v >= 1) want.add(Math.round(v));
    });
    let s = 0;
    want.forEach(function (no) {
      const sh = shots[no - 1];
      const dur = Number(sh && sh.dur);
      if (Number.isFinite(dur) && dur > 0) s += dur;
    });
    return Math.min(t, s);
  }

  // P127：表读不出时长时，要说清"是哪一种读不出"。以前这里一律回落成
  // 「4K ≈ 4× 渲染时间」——看着像"提示没跟着表更新"，其实表本身有问题。
  // 回看时人要能分辨：是没填表、是 JSON 坏了、还是镜里没写 dur。
  function cvTableWhy() {
    const el = $('codevEdit');
    if (!el) return 'empty';
    const raw = String(el.value || '').trim();
    if (!raw) return 'empty';
    let d = null;
    try { d = JSON.parse(raw); } catch (e) { return 'badjson'; }
    if (!d || !Array.isArray(d.shots)) return 'noshots';
    if (!d.shots.length) return 'noshots';
    let any = false;
    d.shots.forEach(function (s) {
      const v = Number(s && s.dur);
      if (Number.isFinite(v) && v > 0) any = true;
    });
    return any ? 'ok' : 'nodur';
  }

  // P128：这一档到底要起几次渲染会话（与 scripts/codev_hi.py 的 plan_runs 同一条规则：
  // 相邻镜能合就合，浪费不超过这一趟跨度的 15% 才合）。前端给这个数，是因为
  // "按镜 4K 不比整片 4K 快"的真正原因在会话数，不在帧数——点名的镜一分散，
  // 每段都要重新起一次 node + Chrome、重新 layout 字体，那部分开销摊不开。
  const CV_RUN_WASTE = 0.15;

  function cvHiWantNos() {
    const el = $('codevHiShots');
    const spec = el ? String(el.value || '').trim().toLowerCase() : '';
    if (!spec || spec === 'auto' || spec === 'text' || spec === '1') return null;
    const box = $('codevEdit');
    let d = null;
    try { d = JSON.parse(String(box && box.value || '').trim() || '{}'); } catch (e) { return null; }
    const n = ((d && Array.isArray(d.shots)) ? d.shots : []).length;
    if (!n) return null;
    const want = new Set();
    spec.replace(/，/g, ',').split(',').forEach(function (part) {
      part = part.trim();
      if (!part) return;
      const mm = part.match(/^(\d+)\s*-\s*(\d+)$/);
      if (mm) {
        let a = Number(mm[1]), b = Number(mm[2]);
        if (a > b) { const x = a; a = b; b = x; }
        for (let k = a; k <= b; k++) if (k >= 1 && k <= n) want.add(k);
        return;
      }
      const v = Number(part);
      if (Number.isFinite(v) && v >= 1 && v <= n) want.add(Math.round(v));
    });
    return want.size ? Array.from(want).sort(function (x, y) { return x - y; }) : null;
  }

  function cvHiPlan() {
    const nos = cvHiWantNos();
    const out = { sec: 0, span: 0, runs: 0, waste: 0, spread: 0, want: nos || [] };
    if (!nos) return out;
    const box = $('codevEdit');
    let d = null;
    try { d = JSON.parse(String(box && box.value || '').trim() || '{}'); } catch (e) { return out; }
    const shots = (d && Array.isArray(d.shots)) ? d.shots : [];
    if (!shots.length) return out;
    // 每镜起点：有 t0 用 t0，没有就按前面各镜 dur 累加（和后端 shot_span 一样）
    const spans = [];
    let at = 0;
    shots.forEach(function (s) {
      const dur = Number(s && s.dur);
      const dd = (Number.isFinite(dur) && dur > 0) ? dur : 0;
      const t0 = Number(s && s.t0);
      const st = (Number.isFinite(t0) && t0 >= 0) ? t0 : at;
      spans.push([st, dd]);
      at = st + dd;
    });
    let cur = null;
    const runs = [];
    nos.forEach(function (no) {
      const sp = spans[no - 1] || [0, 0];
      if (!(sp[1] > 0)) return;
      if (!cur) { cur = { a: sp[0], b: sp[0] + sp[1], real: sp[1] }; return; }
      const b = Math.max(cur.b, sp[0] + sp[1]);
      const real = cur.real + sp[1];
      const span = b - cur.a;
      if ((span - real) / Math.max(0.001, span) <= CV_RUN_WASTE) {
        cur.b = b; cur.real = real;
      } else {
        runs.push(cur);
        cur = { a: sp[0], b: sp[0] + sp[1], real: sp[1] };
      }
    });
    if (cur) runs.push(cur);
    out.runs = runs.length;
    runs.forEach(function (r) { out.sec += r.real; out.span += (r.b - r.a); });
    out.waste = out.span > 0 ? (out.span - out.sec) / out.span : 0;
    // P128 修正：光看 waste 判不出"分散"。点名第 5、8 镜时每趟自己都零浪费，waste=0，
    // 但两趟之间隔着 10 秒没渲——中间照样白起一次渲染器。所以另算一个"摊得开不开"：
    // 从第一镜起点到最后一镜末端的整体跨度 ÷ 真渲时长。挨着的两段 ≈1.0，隔半部片子 ≥2。
    if (out.sec > 0 && runs.length) {
      let a0 = Infinity, b1 = 0;
      runs.forEach(function (r) { a0 = Math.min(a0, r.a); b1 = Math.max(b1, r.b); });
      out.spread = (b1 - a0) / out.sec;
    }
    return out;
  }

  function cvScaleHint() {
    // P153：先把上次用的档恢复出来，再刷提示——顺序反了就会先按默认档拉一次账。
    try { cvKeyRestore(); } catch (e) { /* 存不了/读不出都退回默认档 */ }
    // P130：体积/耗时那一行跟着清晰度与降噪一起变，所以顺手在这里刷一次。
    try { cvCostHint(); } catch (e) {}
    // P154：成本格下面那一行（「以后就按这一档」/「已固定」）也跟着刷新
    try { cvKeyPinBar(); } catch (e) {}
    const sel = $('codevScale');
    // P132：成本账搬到服务端了，五分钟内已拉过就不再拉——改表时会反复触发这里，
    // 不该变成一路发请求。
    // P133：以前只在 4K 档拉，理由是"1080 档那条提示根本不显示"。可现在 1080 档也
    // 会报"这一档上次出片多少秒 / 多少 MB"了，还按 4K 才拉就等于让那条提示永远空着
    // （账里明明有 1080 的实账）。能不能显示由 cvCostHint 自己判，这里只管拉。
    const _now = Date.now();
    if (!S.codevCostAt || (_now - S.codevCostAt) > 300000) {
      S.codevCostAt = _now;
      try { loadCodevCost(); } catch (e) { /* 拉不到就退回本机记忆 */ }
    }
    const lbl = $('codevScaleHint');
    const opt = sel && sel.querySelector ? sel.querySelector('option[value="2"]') : null;
    const t = cvTableSeconds();
    if (!opt) return 0;
    if (!t) {
      const why = cvTableWhy();
      const say = {
        empty: '表还是空的：填了表才报得出时长',
        badjson: '表不是合法 JSON：先修好表，这里才估得出时间',
        noshots: '表里没有 shots：判断不了时长',
        nodur: '镜里没写 dur：判断不了时长',
      }[why] || '判断不了时长';
      opt.textContent = '4K（时长未知）';
      if (lbl) lbl.textContent = say;
      return 0;
    }
    const hi = cvHiSeconds();
    if (hi > 0) {
      // 按镜 4K：1080 整段一遍 + 点名那几镜按 4K 单价 + 全片放大一遍
      const whole = t * CV_4K_BASE_PER_SEC + hi * CV_4K_HI_PER_SEC + t * CV_4K_UP_PER_SEC;
      const pl = cvHiPlan();
      let tail = '　·这一档省的是真渲帧数，短片不一定省时间';
      if (pl.runs >= 2 && pl.spread >= 1.3) {
        // 分散点名：每段各起一次渲染器，实测（同一张 40 秒 8 镜表）两段反而比整片慢 8.3%
        tail = '　·点名的镜分成 ' + pl.runs + ' 段、彼此隔得远：每段要单独起一次渲染器，'
          + '这种分散的填法常常比整片 4K 还慢，而且只有那 ' + hi.toFixed(1)
          + 's 是真 4K——要真 4K 就选"整片 4K"';
      } else if (pl.runs >= 2) {
        tail = '　·点名的镜分成 ' + pl.runs + ' 段（中间那段没点名，会白渲）：要起 '
          + pl.runs + ' 次渲染器，并不到一趟';
      } else if (pl.runs === 1 && pl.sec > 0 && pl.waste > 0) {
        tail = '　·点名的镜挨在一起：并成一趟渲（多渲 ' + Math.round(pl.waste * 100)
          + '% 的帧，换少起一次渲染器）';
      } else if (pl.runs === 1) {
        tail = '　·只起一趟渲染器，没浪费帧';
      }
      opt.textContent = '4K 按镜（约 ' + cvFmtMin(whole) + '）';
      if (lbl) {
        lbl.textContent = '1080 约 ' + cvFmtMin(t * CV_4K_BASE_PER_SEC)
          + ' · 4K 按镜约 ' + cvFmtMin(whole) + '（真渲 ' + hi.toFixed(1) + 's 的镜，其余放大）'
          + ' · 整片 4K 约 ' + cvFmtMin(t * CV_4K_BASE_PER_SEC + t * CV_4K_EXTRA_PER_SEC)
          + tail;
      }
      return t;
    }
    const extra = t * CV_4K_EXTRA_PER_SEC;
    const whole = t * CV_4K_BASE_PER_SEC + extra;
    opt.textContent = '4K（这条约多等 ' + cvFmtMin(extra) + '，一共 ' + cvFmtMin(whole) + '）';
    if (lbl) lbl.textContent = '1080 约 ' + cvFmtMin(t * CV_4K_BASE_PER_SEC) + ' · 4K 约 ' + cvFmtMin(whole);
    return t;
  }

  // P130：降噪两档的"体积 / 耗时"账。读数是 P129 同一张 3 镜 × 5.5 秒的表（16.5 秒片）
  // 整片 4K 真渲两遍来的：off 6.487MB / 162.1 秒、light 3.037MB / 177.9 秒。
  // 折算成"每分钟片长"再按 t 等比例推——这是外推，不是实测，所以文案里要写明口径。
  const CV_DN = {
    off:   { mbps: 6.487 / 16.5, secps: 162.1 / 16.5 },
    light: { mbps: 3.037 / 16.5, secps: 177.9 / 16.5 },
  };
  // P131：这一档现在是"多少秒、多少 MB"，以及"比上次提交贵还是便宜"。
  // 绝对数只是参考，改表的人真正要判断的是"这一版比上一版多花多少"——
  // 同一张表改两镜，预估从 178 秒变 205 秒，那一眼就该看出来。
  const CV_LAST_KEY = 'lanes.codev.lastCost';
  function cvCostNow() {
    const sel = $('codevScale');
    if (!sel || String(sel.value) !== '2') return null;
    const t = cvTableSeconds();
    if (!t) return null;
    const dnSel = $('codevDenoise');
    const dn = (dnSel && dnSel.value === 'off') ? 'off' : 'light';
    const a = CV_DN[dn];
    return { dn: dn, sec: t * a.secps, mb: t * a.mbps, secs: t };
  }
  // P132：分桶键跟后端 codev.cost_bucket 一个口径——「清晰度 × 降噪」。
  // 4K 关降噪和 4K 轻降噪是两条时间线，混在一起算"比上次多几秒"没有意义。
  // P133：后端桶键又多了第三段「整片 / 试片」。表单这一格预估的永远是**整片**
  // （试片由「渲 3 秒试片」那颗按钮提交，不走这张表），所以固定 `full`。
  // 这一段必须加：不加的话服务端账里键是 `4K|light|full`，页面去查 `4K|light`
  // 永远查不到，表现就是"明明有账却说没有上次"。
  // P133 又撞出同一类病、方向相反：1080 档降噪根本不生效，后端 C6 记的是 `1080|na`，
  // 页面却一直按表单那格算成 `1080|light`——于是账里明明有一条 1080 的实账，页面
  // 永远认为是"别的档"，只能退回本机记忆。所以 1080 一律写 `na`（与 `_dn_mode` 同口径）。
  function cvCostKey() {
    const sel = $('codevScale');
    const big = sel && String(sel.value) === '2';
    const dnSel = $('codevDenoise');
    const dn = !big ? 'na' : ((dnSel && dnSel.value === 'off') ? 'off' : 'light');
    return (big ? '4K' : '1080') + '|' + dn + '|full';
  }

  // P132：成本账落服务端（logs/codev-cost.json，每桶留最近十次）。
  // 先读服务端、读不到才退回 localStorage——换浏览器、换机器不该重新"没有上次"。
  function cvLastCost() {
    const key = cvCostKey();
    const cs = S.codevCost || {};
    const srv = cs.last && cs.last[key];
    if (srv && (isFinite(Number(srv.sec)) || isFinite(Number((srv.newest || {}).sec)))) {
      // P133：桶键里的档位要一起带出来。服务端那条记录本身只存 sec/mb/at/job，
      // 而 cvCostDelta 拿 `last.dn` 判"上次是不是同一档降噪"——P132 这里漏了，
      // 服务端一有账就会走进"上次提交是另一档降噪，没法直接比"，看上去像永远比不上。
      // 档位本来就在键里（`4K|light|full`），拆出来即可，不用改账本格式。
      //
      // P134：`sec` 现在是**同桶近 5 条的中位数**，`newest` 才是真的最后一条。
      // 两件事用途不同：「比上次提交」（delta）要对最后一条，问"这一档一般多少"
      // 要对中位数。所以这里把两者都带出去，让调用方自己挑——
      // 只留一个的话，要么比出来的差是假的，要么"一般多少"被一条探针带偏。
      const _kp = String(key).split('|');
      const _nw = srv.newest || {};
      const _hasNw = isFinite(Number(_nw.sec));
      return { sec: Number(_hasNw ? _nw.sec : srv.sec),
               mb: Number((_hasNw ? _nw.mb : srv.mb) || 0),
               at: String((_hasNw ? _nw.at : srv.at) || ''),
               dn: _kp[1] || '', kind: _kp[2] || '',
               med: isFinite(Number(srv.sec)) ? Number(srv.sec) : null,
               med_mb: isFinite(Number(srv.mb)) ? Number(srv.mb) : null,
               n: Number(srv.n || 1), rows: Number(srv.rows || srv.n || 1),
               src: 'server' };
    }
    try {
      const o = JSON.parse(localStorage.getItem(CV_LAST_KEY) || 'null');
      if (!o || !isFinite(Number(o.sec))) return null;
      // 本机记忆只有"上一次提交"这一条，不分桶也不该丢：档位对不对得上交给 cvCostDelta 说
      // （"上次是另一档降噪，没法直接比"），比在这里悄悄当没有上次要诚实。
      return Object.assign({ src: 'local', n: 1 }, o);
    } catch (e) { return null; }
  }

  // P139：中位数取"最近 5 条"还是"最近 3 天"，是两件不同的事。
  // 老条目不清的话，一年前那条 25 秒也在这 5 条里；而换成"近 3 天"才回答得了
  // "我最近这一档一般多少"。选哪个由人定，记在本机（换浏览器就回到默认 n5）。
  const CV_COST_WIN_KEY = 'lanes.codev.costwin';
  const CV_COST_WINS = [['n5', '近 5 条'], ['n10', '近 10 条'], ['d3', '近 3 天']];
  function cvCostWin() {
    let w = 'n5';
    try { w = String(localStorage.getItem(CV_COST_WIN_KEY) || 'n5'); } catch (e) { w = 'n5'; }
    return CV_COST_WINS.some((x) => x[0] === w) ? w : 'n5';
  }
  function cvCostWinSet(w) {
    try { localStorage.setItem(CV_COST_WIN_KEY, String(w || 'n5')); } catch (e) { /* 存不了不影响这一次 */ }
    loadCodevCost();
  }
  function cvCostWinBar() {
    const box = $('codevCostHint');
    if (!box || !box.parentNode) return;
    let bar = $('codevCostWinBar');
    if (!bar) {
      bar = document.createElement('div');
      bar.id = 'codevCostWinBar';
      bar.style.cssText = 'margin-top:4px;font-size:12px;color:var(--fg3);line-height:1.6';
      box.parentNode.insertBefore(bar, box.nextSibling);
    }
    const cur = cvCostWin();
    bar.innerHTML = '「这一档一般」取哪一段：'
      + CV_COST_WINS.map(function (x) {
        const on = x[0] === cur;
        return '<a href="javascript:void(0)" data-cvwin="' + x[0] + '"'
          + ' style="margin-left:6px;' + (on ? 'color:var(--fg);font-weight:600'
            : 'color:var(--fg3)') + '">' + x[1] + '</a>';
      }).join('')
      + '<span style="margin-left:8px;color:var(--fg3)">'
      + (cur === 'd3' ? '三天里一条都没有时，退回最近那一条并说明' : '桶里最多留 10 条')
      + '</span>';
    bar.querySelectorAll('[data-cvwin]').forEach(function (a) {
      a.onclick = function () { cvCostWinSet(a.dataset.cvwin); };
    });
  }

  // P140：只算整片 / 只算试片。
  // 同一个桶里会同时躺着 40 秒的整片和 1 秒的探针——P133 起第三段键已经把两者
  // 分进不同的桶，但桶里仍可能各有一点。人问"我这条大概多少秒"时，混着试片的
  // 中位数会明显偏小，而数字本身看着完全正常，没人会怀疑。口径交给页面选，
  // 记在本机（换浏览器回到"都算"）。
  const CV_COST_KIND_KEY = 'lanes.codev.costkind';
  const CV_COST_KINDS = [['', '都算'], ['full', '只算整片'], ['try', '只算试片']];
  function cvCostKind() {
    let k = '';
    try { k = String(localStorage.getItem(CV_COST_KIND_KEY) || ''); } catch (e) { k = ''; }
    return CV_COST_KINDS.some((x) => x[0] === k) ? k : '';
  }
  function cvCostKindSet(k, fromList) {
    try { localStorage.setItem(CV_COST_KIND_KEY, String(k || '')); } catch (e) { /* 存不了不影响这一次 */ }
    loadCodevCost();
    // P143：反向也是同一件事。成本格说「只算整片」，列表那头就该只列整片——
    // 否则上面列着 58 条整片、底下算着"整片 + 试片"的中位数，两个数看着都正常。
    // fromList 挡住"列表刚设、回头再设一次列表"的回环。
    const v = (k === 'full' || k === 'try') ? k : '';
    if (!fromList && String(S.cvKindFilter || '') !== v) {
      S.cvKindFilter = v;
      try { loadJobs(); } catch (e) { /* 列表还在载 */ }
      try { cvKindOnlyBar(); } catch (e) { /* 提示条不在就不画 */ }
    }
  }
  // 这一档有几种片子。切到"只算试片"发现空的时候，人得能看见"整片那头有 8 条"，
  // 否则会以为账丢了。
  function cvKindCounts() {
    const kn = (S.codevCost && S.codevCost.kind_n) || {};
    const key = (typeof cvCostKey === 'function') ? cvCostKey() : '';
    return kn[key] || null;
  }
  // P144：这个数只有几条垫着？中位数在样本很少时是没有意义的——一条也能算出一个
  // 中位数，看着完全正常。这一句专门负责在样本太少时说出来。
  function cvCostSampleWarn(nNow) {
    const n = Number(nNow) || 0;
    if (n <= 0) return '';
    if (n >= 3) return '';
    return '<span style="color:var(--warn)">（这个数只有 ' + n + ' 条垫着，别当准数）</span>';
  }
  // P145：说了"别当准数"，人接着问的就是"那要几条才够、还得跑多久"。
  // 以前到这里就断了——只说不足，不说差多少、也不说补齐要多久，等于把账推回给人自己估。
  // 这里按 3 条为门槛算缺口：一条片记一条账，所以"还差几条"就是"还差几片"；
  // 再拿这一档已记着的片长中位数估一句"大约还要多久"（没有片长就不估，不猜）。
  const CV_COST_ENOUGH = 3;
  // P146：估出来的"大约还要 17 秒"是按这一档旧账的中位数算的。这一档上一次跑是三天前
  // 还是十分钟前，这句话的可信度完全不同——把"最近一次是什么时候"贴在它后面，
  // 人自己就能判断这个估法新不新。算不出相对时间（账里没时刻）就退成绝对时刻。
  function cvCostAgoTxt(at) {
    const s = String(at || '').replace('T', ' ').trim();
    if (!s) return '';
    const t = Date.parse(s.replace(' ', 'T'));
    if (!isFinite(t)) return '，这一档最近一次是 ' + s.slice(5, 16);
    const diff = Date.now() - t;
    const m = Math.round(diff / 60000);
    let ago = '';
    if (m < 1) ago = '刚刚';
    else if (m < 60) ago = m + ' 分钟前';
    else if (m < 60 * 24) ago = Math.round(m / 60) + ' 小时前';
    else ago = Math.round(m / (60 * 24)) + ' 天前';
    return '，这一档最近一次是 ' + s.slice(5, 16) + '（' + ago + '）';
  }
  // P147：那句话里的时刻开始能点。人看完"这一档最近一次是 12-28 16:24（1 天前）"，
  // 下一个问题一定是"那这几次各是多少秒、多大、什么分辨率"——这几个数一直在成本账里，
  // 页面上却没有出口，只能自己去翻账文件。点时刻就地摊最近三条，不换页面。
  function cvAgoRows(key) {
    const k = String(key == null ? '' : key);
    const buckets = (S.codevCost && S.codevCost.buckets) || {};
    const rows = Array.isArray(buckets[k]) ? buckets[k] : [];
    // 账是越旧在上；摊给人看要越新在上，和列表耗时那张表同一个方向。
    return rows.slice(-3).reverse();
  }
  // P148：摊开层里那条时刻也能点。人看到"12-28 16:24 · 17 秒 · 6.5 MB"，
  // 下一个动作往往是"把那条片子翻出来看看"——账里本来就记着任务号，点一下就开详情。
  // 片子被删了（账还在、目录没了）不能假装没点着：得回一句"账里有，片子没了"。
  // P149：列表里翻不到那条片子时，账里其实还留着它的一整行（时刻 / 秒数 / 体积 / 任务号）。
  // 片子被删了，"这行账"就是唯一还记着它的东西——人得能把它拿出来，而不是只被告知"没了"。
  function cvAgoRowOf(job, at) {
    const j = String(job == null ? '' : job).trim();
    const a = String(at == null ? '' : at).replace('T', ' ').trim();
    if (!a && !j) return null;
    const buckets = (S.codevCost && S.codevCost.buckets) || {};
    const keys = Object.keys(buckets);
    for (let i = 0; i < keys.length; i++) {
      const arr = Array.isArray(buckets[keys[i]]) ? buckets[keys[i]] : [];
      for (let k = arr.length - 1; k >= 0; k--) {
        const r = arr[k] || {};
        const ra = String(r.at || '').replace('T', ' ').trim();
        const rj = String(r.job || '').trim();
        if (a && ra === a && (!j || rj.indexOf(j) === 0)) return { key: keys[i], row: r };
        if (!a && j && rj.indexOf(j) === 0) return { key: keys[i], row: r };
      }
    }
    return null;
  }
  function cvAgoJump(job, at) {
    const j = String(job == null ? '' : job).trim();
    const a = String(at == null ? '' : at).trim();
    const jobs = Array.isArray(S.jobs) ? S.jobs : [];
    let hit = null;
    if (j) {
      hit = jobs.filter(function (x) { return String((x && x.id) || '').indexOf(j) === 0; })[0] || null;
    }
    if (!hit && a) {
      hit = jobs.filter(function (x) {
        return String((x && x.started_at) || '').replace('T', ' ') === a;
      })[0] || null;
    }
    if (hit && hit.id && typeof openDetail === 'function') {
      Promise.resolve(openDetail(hit.id)).catch(function () { /* 详情自己会显示失败 */ });
      return String(hit.id);
    }
    const got = cvAgoRowOf(j, a);
    if (got) {
      const txt = JSON.stringify(got.row);
      jobNote('账里有这条（' + esc(j || a || '任务号没记') + '），可是列表里已经翻不到它了'
        + '——片子大概被删了，账还留着。', 'warn', [
        {
          label: '把这行账拷出来',
          run: function () {
            if (typeof copyText === 'function') {
              Promise.resolve(copyText(txt)).then(function () {
                jobNote('这行账已经拷到剪贴板了：' + txt, 'ok');
              }).catch(function () {
                jobNote('拷不出来，这行账原文是：' + txt, 'warn');
              });
            } else {
              jobNote('这行账原文（自己拷走）：' + txt, 'ok');
            }
          }
        },
        {
          // P150：拷一行 JSON 只是半个出口——拿着它还得到成本那一格去对是哪一档。
          // 补第二个出口：直接切到代码视频、把成本那格摊开，并说清这条账在哪一档。
          // P151：这一格是按画幅和整片/试片分档的，人可能刚换过档——摊开的不一定是这一档。
          // 摊错了还报"摊开了"，等于让人对着别人的账看半天，所以先比一下档位再说。
          label: '去账里看这一档',
          run: function () {
            const curKey = (typeof cvCostKey === 'function') ? String(cvCostKey() || '') : '';
            const same = !curKey || curKey === String(got.key);
            if (String(S.lane || '') !== 'codev') {
              try { switchLane('codev'); } catch (e) { /* 切不过去就只摊当前这页 */ }
            }
            setTimeout(function () {
              try { cvAgoOn = true; cvAgoMount(false); } catch (e) { /* 成本格不在就不摊 */ }
              if (same) {
                jobNote('已经切到「代码视频」了，成本那一格摊开了；这条账在「' + got.key + '」那一档。', 'ok');
              } else {
                // P152：只告诉人"换个档再看就找得到"，等于把最后一步留给他的手。
                // 档名就在账里，这一步可以替他做完——给一颗手，点了就把画幅与降噪
                // 摆成这一档，再把这一档的账摊开。
                jobNote('已经切到「代码视频」了，可这一格摊开的是「' + curKey + '」那一档'
                  + '——这条账在「' + got.key + '」那一档，这一格按画幅和整片/试片分档，两边对不上。'
                  + '账没丢：这条还在盘上的账里。', 'warn', [
                  {
                    label: '切到「' + got.key + '」那一档',
                    run: function () { cvApplyKey(got.key); }
                  }
                ]);
              }
            }, 600);
          }
        }
      ]);
      return '';
    }
    jobNote('账里有这条（' + esc(j || a || '任务号没记') + '），可是列表里已经翻不到它了'
      + '——片子大概被删了，账还留着。', 'warn');
    return '';
  }
  // P153：切过的档位记在本地，下次进这一屏直接按上次的摆好。
  // 人在这台机器上常用的是同一档（比如一直 4K 不降噪），每回进来先改一次画幅是白活。
  const CV_KEY_STORE = 'lanes.costkey';
  let cvKeySavedSay = '';        // 恢复后要说的一句（档没变就一直带着）
  let cvKeyRestoredDone = false; // 只恢复一次：改档之后不许再被覆盖回去
  let cvKeyRestoredKey = '';     // 恢复成的那一档：人把它改了，那句就不该再挂着
  function cvKeySaveNow() {
    const sc = $('codevScale');
    const dsel = $('codevDenoise');
    // P154：这一步原来是整份覆盖写，会把"人自己固定过这一档"那个记号（pin）一起抹掉——
    // 人钉过一次，改一下档又变回"没钉"。现在读旧值、只改两个字段，pin 留着。
    let o = null;
    try { o = JSON.parse(localStorage.getItem(CV_KEY_STORE) || 'null'); } catch (e) { o = null; }
    if (!o || typeof o !== 'object') o = {};
    o.scale = sc ? String(sc.value || '') : '';
    o.dn = dsel ? String(dsel.value || '') : '';
    try {
      localStorage.setItem(CV_KEY_STORE, JSON.stringify(o));
    } catch (e) { /* 私窗口存不了：这次照样生效，下次就退回默认 */ }
    return '';
  }
  // P154：这一档叫什么（人的说法，不是桶名）。成本格与固定那一句都用它。
  function cvKeyName() {
    const sc = $('codevScale');
    const dsel = $('codevDenoise');
    const sv = sc ? String(sc.value || '') : '';
    if (sv !== '2') return '1080（这一档不分降噪）';
    return '4K / ' + ((dsel && String(dsel.value) === 'off') ? '不降噪' : '轻降噪');
  }
  function cvKeyPinNow() {
    const sc = $('codevScale');
    const dsel = $('codevDenoise');
    let o = null;
    try { o = JSON.parse(localStorage.getItem(CV_KEY_STORE) || 'null'); } catch (e) { o = null; }
    if (!o || typeof o !== 'object') o = {};
    // 按"此刻台上摆的那一档"固定，而不是按存的那一份：人可能刚改过档还没切走。
    o.scale = sc ? String(sc.value || '') : String(o.scale || '');
    o.dn = dsel ? String(dsel.value || '') : String(o.dn || '');
    o.pin = true;
    try { localStorage.setItem(CV_KEY_STORE, JSON.stringify(o)); } catch (e) { /* 存不了就只这一屏有效 */ }
    cvKeyPinBar();
    jobNote('以后进这一屏就按「' + cvKeyName() + '」摆好，不再问；要换就在上面改档，改完自动按新的记。', 'ok');
    return true;
  }
  // 成本格下面那一行：没切过档就什么都不显示；切过但没固定过，给一颗"以后就按这一档"；
  // 固定过就说"已固定"，不再给手——同一件事不该有两颗手。
  function cvKeyPinBar() {
    const box = $('codevKeyPin');
    if (!box) return 0;
    let o = null;
    try { o = JSON.parse(localStorage.getItem(CV_KEY_STORE) || 'null'); } catch (e) { o = null; }
    const sv = String((o && o.scale) || '');
    if (!o || typeof o !== 'object' || (sv !== '1' && sv !== '2')) {
      box.innerHTML = '';
      if (box.style) box.style.display = 'none';
      return 0;
    }
    if (o.pin === true) {
      box.innerHTML = '<span style="color:var(--fg4)">已按「' + esc(cvKeyName())
        + '」这一档固定：改档就自动按新的记</span>';
    } else {
      box.innerHTML = '<a href="javascript:void(0)" data-cvkeypin="1" style="color:var(--run)"'
        + ' title="钉住之后进这一屏不再问，直接按这一档摆好">'
        + '以后就按「' + esc(cvKeyName()) + '」这一档，不再问</a>';
    }
    if (box.style) box.style.display = '';
    const a = box.querySelector ? box.querySelector('[data-cvkeypin]') : null;
    if (a) a.onclick = function () { cvKeyPinNow(); return false; };
    return 1;
  }
  function cvKeyRestore() {
    if (cvKeyRestoredDone) return '';
    cvKeyRestoredDone = true;
    const sc = $('codevScale');
    if (!sc) return '';
    let o = null;
    try { o = JSON.parse(localStorage.getItem(CV_KEY_STORE) || 'null'); } catch (e) { o = null; }
    if (!o || typeof o !== 'object') return '';
    const sv = String(o.scale || '');
    if (sv !== '1' && sv !== '2') return '';
    if (String(sc.value || '') === sv && !String(o.dn || '')) return '';
    sc.value = sv;
    const dsel = $('codevDenoise');
    const dv = String(o.dn || '');
    if (dsel && (dv === 'off' || dv === 'light')) dsel.value = dv;
    const dnNow = (dsel && String(dsel.value) === 'off') ? '不降噪' : '轻降噪';
    cvKeySavedSay = (sv === '2' ? '4K' : '1080 系') + ' / ' + (sv === '2' ? dnNow : '这一档不分降噪');
    // 记下"恢复成的那一档"，好让人后来自己改档时把上面那句收掉
    cvKeyRestoredKey = sv + '|' + (dsel ? String(dsel.value || '') : '');
    return sv;
  }
  // P152：把"换个档再看"这一手替人做完。档名（4K|off|full 这种）本来就是
  // 「画幅 | 降噪 | 整片/试片」拼的，拆开就是两颗下拉该摆的位置，不必让人自己摸。
  function cvApplyKey(key, quiet) {
    const p = String(key || '').split('|');
    const res = String(p[0] || '').trim();
    const dn = String(p[1] || '').trim();
    const sc = $('codevScale');
    const dsel = $('codevDenoise');
    const fire = function (el) {
      if (!el) return;
      try { el.dispatchEvent(new Event('change', { bubbles: true })); } catch (e) { /* 桩里没有 Event 就算了 */ }
    };
    if (sc) { sc.value = (res === '4K') ? '2' : '1'; fire(sc); }
    if (dsel) { dsel.value = (dn === 'off') ? 'off' : 'light'; fire(dsel); }
    // P153：这一次切过的档记下来——下次进这一屏就按它摆，不必再改一遍。
    cvKeySaveNow();
    cvKeyRestoredDone = true;
    // 这是人自己按着账切的档：成本格头上那句"按上次用的档摆好了"到此为止
    // （否则换完档还挂着半句旧话，看着像没切成功）。
    cvKeySavedSay = '';
    cvKeyRestoredKey = '';
    // P154：钉住那一行要跟着换名字（从「4K / 轻降噪」变成「4K / 不降噪」）
    try { cvKeyPinBar(); } catch (e) { /* 那一行不在就不刷 */ }
    const done = function () {
      try { cvAgoOn = true; cvAgoMount(false); } catch (e) { /* 成本格不在就不摊 */ }
      if (quiet !== true) {
        const dnTxt = (dn === 'off') ? '不降噪' : (dn === 'na' ? '降噪在这一档本来就不生效' : '轻降噪');
        jobNote('已经按这条账把成本这一格切到「' + key + '」了：画幅改成「'
          + (res === '4K' ? '4K' : '1080 系') + '」、' + dnTxt
          + '，这一档最近几条账又摊在这儿了。', 'ok');
      }
      return key;
    };
    if (typeof loadCodevCost === 'function') {
      // 换档之后这一格的账要重新拉（不重拉就还是旧档的那几条，看着像切失败）
      Promise.resolve().then(function () { return loadCodevCost(); }).then(done).catch(done);
    } else {
      done();
    }
    return key;
  }
  function cvAgoHtml(key) {
    const rows = cvAgoRows(key);
    if (!rows.length) return '';
    const res = String(key || '').split('|')[0] || '';
    const body = rows.map(function (r) {
      const rawAt = String((r && r.at) || '').replace('T', ' ');
      const at = rawAt.slice(5, 16);
      const sec = Number(r && r.sec);
      const mb = Number(r && r.mb);
      const job = String((r && r.job) || '');
      // P148：有任务号的那条把时刻做成链接；没记任务号的老账只写时刻，不给假链接。
      const atCell = job
        ? '<a href="javascript:void(0)" class="pv-seek" data-cvjump="' + esc(job) + '"'
          + ' data-cvat="' + esc(rawAt) + '"'
          + ' style="color:inherit;text-decoration:underline dotted"'
          + ' title="打开这条片子（任务 ' + esc(job) + '）">' + esc(at || '不知道什么时候') + '</a>'
        : esc(at || '不知道什么时候');
      return '<div>' + atCell
        + ' · ' + (sec > 0 ? (sec >= 60 ? (sec / 60).toFixed(1) + ' 分钟' : Math.round(sec) + ' 秒') : '秒数没记')
        + ' · ' + (mb > 0 ? mb.toFixed(1) + ' MB' : '体积没记')
        + (res ? ' · ' + esc(res) : '')
        + (r && r.kind ? ' · ' + esc(String(r.kind)) : '')
        + '</div>';
    }).join('');
    return '<div style="margin:6px 0 2px;padding:6px 8px;border-left:2px solid var(--line2);'
      + 'min-width:340px;font-size:12px;color:var(--fg3);line-height:1.6">'
      + '<div style="color:var(--fg2);margin-bottom:2px">这一档「' + esc(String(key || ''))
      + '」最近 ' + rows.length + ' 条账（越新在上；只记落过盘的片）：</div>'
      + body
      + '<div style="margin-top:3px;color:var(--fg4)">时刻带虚线的能点开那条片子；'
      + '这一档的"一般多少秒"就是拿这几条取的中位，条数少于三条时那个中位别当准数。</div></div>';
  }
  let cvAgoOn = false;
  function cvAgoMount(toggle) {
    const bar = $('codevCostKindBar');
    if (!bar || !bar.parentNode) return false;
    let box = $('codevCostAgo');
    if (!box) {
      box = document.createElement('div');
      box.id = 'codevCostAgo';
      bar.parentNode.insertBefore(box, bar.nextSibling);
    }
    if (toggle) cvAgoOn = !cvAgoOn;
    const html = cvAgoOn ? cvAgoHtml(cvCostKey()) : '';
    box.innerHTML = html;
    box.hidden = !html;
    // P148：摊开层里每行那条时刻的钉子（行是新建的，每趟都得重绑）
    if (box.querySelectorAll) {
      box.querySelectorAll('[data-cvjump]').forEach(function (a) {
        a.onclick = function () {
          cvAgoJump(String(a.dataset.cvjump || ''), String(a.dataset.cvat || ''));
          return false;
        };
      });
    }
    return cvAgoOn;
  }
  // 文字那半仍是 cvCostAgoTxt（纯串，好核对）；这里只负责把"最近一次是…"包成可点。
  function cvCostAgoHtml(at, key) {
    const t = cvCostAgoTxt(at);
    if (!t) return '';
    if (!cvAgoRows(key).length) return t;
    return '，<a href="javascript:void(0)" class="pv-seek" data-cvage="1"'
      + ' style="color:var(--fg3);text-decoration:underline dotted"'
      + ' title="点开摊出这一档最近三条账：多少秒、多大、什么分辨率">'
      + esc(t.slice(1)) + '</a>';
  }
  function cvCostGap(nNow, key) {
    const n = Number(nNow) || 0;
    if (n <= 0 || n >= CV_COST_ENOUGH) return '';
    const need = CV_COST_ENOUGH - n;
    const k = String(key == null ? (typeof cvCostKey === 'function' ? cvCostKey() : '') : key);
    const buckets = (S.codevCost && S.codevCost.buckets) || {};
    const rows = Array.isArray(buckets[k]) ? buckets[k] : [];
    const secs = rows.map(function (r) { return Number(r && r.sec); })
      .filter(function (v) { return v > 0; }).sort(function (a, b) { return a - b; });
    let eta = '';
    let lastAt = '';
    if (secs.length) {
      const mid = secs[Math.floor(secs.length / 2)];
      const all = mid * need;
      eta = '，按这一档一片约 ' + (mid >= 60 ? (mid / 60).toFixed(1) + ' 分钟' : Math.round(mid) + ' 秒')
        + '算，大约还要 ' + (all >= 60 ? (all / 60).toFixed(1) + ' 分钟' : Math.round(all) + ' 秒');
      // 账是越旧在上；取最后一条的时刻当"这一档最近一次"
      for (let i = rows.length - 1; i >= 0; i--) {
        const a0 = String((rows[i] && rows[i].at) || '');
        if (a0) { lastAt = a0; break; }
      }
    }
    return '<span style="color:var(--fg3)">　· 凑到 ' + CV_COST_ENOUGH + ' 条还差 ' + need
      + ' 片' + eta + cvCostAgoHtml(lastAt, k) + '</span>';
  }
  // P156：固定这件事原来只在成本格下面那一行说过（"已按「4K / 不降噪」这一档固定"），
  // 而人回头对账时眼睛落在"这一档：整片 3 条"那一句上——那儿没有落款，
  // 于是会疑心"这账是按哪一档记的、我改档之后它还跟不跟"。在统计句尾巴补一句灰字，
  // 让"固定了哪一档、改档自动跟"跟读数长在同一行。
  function cvPinNameOf(o) {
    const sv = String((o && o.scale) || '');
    if (sv !== '2') return '1080（这一档不分降噪）';
    return '4K / ' + (String(o && o.dn) === 'off' ? '不降噪' : '轻降噪');
  }
  // P158：成本格这一句与「上一版钉住」那一句，原来共用一个「钉」字——
  // 成本格写「固定的是这一档…不用再钉一次」，横幅写「钉住快到期…续 30 天」。
  // 两件事（按哪一档记账 / 旧产物留几天）被一个字搅在一起，对账时容易当成同一桩。
  // 现在分工写死：「固定」只说成本档并说明改档自动跟；「钉住」只说上一版的保留期。
  function cvPinNoteHtml() {
    let o = null;
    try { o = JSON.parse(localStorage.getItem(CV_KEY_STORE) || 'null'); } catch (e) { o = null; }
    if (!o || typeof o !== 'object' || o.pin !== true) return '';
    const pn = cvPinNameOf(o);
    const cn = (typeof cvKeyName === 'function') ? cvKeyName() : '';
    if (pn === cn) {
      return '<span style="margin-left:8px;color:var(--fg4)"'
        + ' title="固定的是这一档；上面改档就自动按新档记，不必回来重设（这是「按哪一档记账」，与「上一版钉住多少天」无关）">'
        + '· 这一格已固定为「' + esc(pn) + '」（改档自动跟）</span>';
    }
    return '<span style="margin-left:8px;color:var(--fg3)"'
      + ' title="固定过一档，现在摆的不是那一档；改档会自动按新的记，不必回来重设（这是「按哪一档记账」，与「上一版钉住多少天」无关）">'
      + '· 固定的是「' + esc(pn) + '」，现在按「' + esc(cn) + '」记</span>';
  }
  function cvCostKindBar() {
    const box = $('codevCostHint');
    if (!box || !box.parentNode) return;
    let bar = $('codevCostKindBar');
    if (!bar) {
      bar = document.createElement('div');
      bar.id = 'codevCostKindBar';
      bar.style.cssText = 'margin-top:2px;font-size:12px;color:var(--fg3);line-height:1.6';
      const anchor = $('codevCostWinBar') || box;
      anchor.parentNode.insertBefore(bar, anchor.nextSibling);
    }
    const cur = cvCostKind();
    const c = cvKindCounts();
    // P144："这一档一般"是个中位数，中位数在样本很少时是没有意义的——一条也能算出
    // 一个中位数，看着完全正常。所以把这一档的条数一起写出来，少于三条就直说别当准数。
    const nNow = c ? (cur === 'full' ? Number(c.full || 0)
      : (cur === 'try' ? Number(c.try || 0)
        : (Number(c.full || 0) + Number(c.try || 0)))) : 0;
    const cnt = c ? ('这一档：整片 ' + Number(c.full || 0) + ' 条 / 试片 ' + Number(c.try || 0) + ' 条'
      + cvCostSampleWarn(nNow) + cvCostGap(nNow, cvCostKey()))
      : '这一档账里还没有记录';
    bar.innerHTML = '「这一档一般」算哪些片子：'
      + CV_COST_KINDS.map(function (x) {
        const on = x[0] === cur;
        // P143：这一档同时也是"列表只列的那一头"时，后面挂一句，说明两个数是同一批片
        const same = (x[0] !== '' && String(S.cvKindFilter || '') === x[0]);
        return '<a href="javascript:void(0)" data-cvkind="' + x[0] + '"'
          + ' style="margin-left:6px;' + (on ? 'color:var(--fg);font-weight:600'
            : 'color:var(--fg3)') + '">' + x[1] + '</a>'
          + (same ? '<span style="color:var(--ok);margin-left:2px">（列表也只列这一头）</span>' : '');
      }).join('')
      + '<span style="margin-left:8px;color:var(--fg3)">' + cnt + '</span>'
      + '<a href="javascript:void(0)" data-cvhist="1" style="margin-left:10px;color:var(--fg3)">'
      + '账动过的历史</a>'
      + cvPinNoteHtml();
    bar.querySelectorAll('[data-cvkind]').forEach(function (a) {
      a.onclick = function () { cvCostKindSet(a.dataset.cvkind); };
    });
    const hb = bar.querySelector('[data-cvhist]');
    if (hb) hb.onclick = function () { cvHistMount(true); };
    // P147：成本格里的「最近一次是…」点了就摊那一档最近三条
    const agb = bar.querySelector('[data-cvage]');
    if (agb) agb.onclick = function () { cvAgoMount(true); return false; };
    // 切档之后摊开的那层要跟着换账：不跟着换的话，切到"试片"还摊着"整片"的三条。
    if (cvAgoOn) cvAgoMount(false);
  }

  // P140：账动过的历史。「并 / 剔 / 分桶」都是改账，而"为什么这一档的数变了"
  // 是事后才问的——审计文件一直在写，页面上却从来没有出口。
  let cvHistOpen = false;
  let cvHistDoc = null;
  async function cvHistMount(toggle) {
    const bar = $('codevCostKindBar');
    if (!bar || !bar.parentNode) return;
    let list = $('codevHistList');
    if (!list) {
      list = document.createElement('div');
      list.id = 'codevHistList';
      list.style.cssText = 'display:none;margin-top:6px;max-height:200px;overflow:auto;'
        + 'min-width:340px;border:1px solid var(--line);border-radius:6px;padding:6px 8px;font-size:12px';
      bar.parentNode.insertBefore(list, bar.nextSibling);
    }
    if (toggle) cvHistOpen = !cvHistOpen;
    if (!cvHistOpen) { list.style.display = 'none'; return; }
    list.style.display = '';
    if (!cvHistDoc) {
      list.textContent = '正在读审计…';
      try { cvHistDoc = await jget('/api/lanes/codev-cost/history?limit=20'); }
      catch (e) { cvHistDoc = { has: false, rows: [], err: String((e && e.message) || e || '') }; }
    }
    cvHistRender();
  }
  // P141：同一天里连着剔十几条坏条目是常态（一次体检就剔一批），一天一行一行排下来
  // 十几行长一模一样，读起来是流水。按天折起来：组头写"哪天 · 几次 · 干了什么"，
  // 点开才逐条。默认全收起——这一块是"哪一天动得多"的入口，不是逐条日志。
  // P142：展开的是哪一天也记下来（`lanes.codev.histopen`，数组）。切到别的
  // 支路再回来、甚至关掉标签页再开，那天还是展开的——人点开它就是为了对着看
  // 那几条到底改了什么，回来又得再点一次等于这一步白做。
  const CV_HISTOPEN_KEY = 'lanes.codev.histopen';
  let cvHistDays = null;                 // Set：哪几天是展开的
  function cvHistDaysLoad() {
    if (cvHistDays instanceof Set) return cvHistDays;
    cvHistDays = new Set();
    try {
      const raw = localStorage.getItem(CV_HISTOPEN_KEY) || '';
      const arr = JSON.parse(raw || '[]');
      if (Array.isArray(arr)) arr.forEach(function (x) { if (x) cvHistDays.add(String(x)); });
    } catch (e) { /* 存坏了就当没展开 */ }
    return cvHistDays;
  }
  function cvHistDaysSave() {
    try {
      const arr = Array.from(cvHistDays || []).slice(-12);
      localStorage.setItem(CV_HISTOPEN_KEY, JSON.stringify(arr));
    } catch (e) { /* 隐私模式存不了就只在本页有效 */ }
  }
  function cvHistDayToggle(day) {
    cvHistDaysLoad();
    const d = String(day || '');
    if (!d) return;
    if (cvHistDays.has(d)) cvHistDays.delete(d); else cvHistDays.add(d);
    cvHistDaysSave();
    cvHistRender();
  }
  function cvHistRender() {
    const list = $('codevHistList');
    const d = cvHistDoc;
    if (!list || !d) return;
    const rows = d.rows || [];
    if (!rows.length) {
      list.innerHTML = '<div style="color:var(--fg3)">'
        + (d.err ? ('读不成：' + esc(d.err)) : '这本账还没被动过（没并过、没剔过、没分过桶）')
        + '</div>';
      return;
    }
    if (!(cvHistDays instanceof Set)) cvHistDaysLoad();
    // 按天打包：rows 是新的在上，所以按顺序切组就天然是"最近的日期在前"
    const days = [];
    rows.forEach(function (r) {
      const day = String(r.at || '').slice(0, 10) || '（没记时刻）';
      let g = days[days.length - 1];
      if (!g || g.day !== day) { g = { day: day, rows: [] }; days.push(g); }
      g.rows.push(r);
    });
    const dayLine = function (g) {
      const byKind = {};
      let squeezed = 0;
      g.rows.forEach(function (r) {
        const t = String(r.kind_txt || r.kind || '改动');
        byKind[t] = (byKind[t] || 0) + Number(r.n || 0);
        squeezed += Number(r.squeezed_n || 0);
      });
      return Object.keys(byKind).map(function (k) {
        return k + ' ' + byKind[k] + ' 条';
      }).join(' / ') + (squeezed ? '（挤掉 ' + squeezed + ' 条旧的）' : '');
    };
    list.innerHTML = '<div style="color:var(--fg2);margin-bottom:4px">最近 '
      + rows.length + ' 次改动 · ' + days.length + ' 天（新在上'
      + (Number(d.n || 0) > rows.length ? '；这本账一共记了 ' + Number(d.n) + ' 次' : '')
      + '）</div>'
      + days.map(function (g) {
        const open = cvHistDays.has(g.day);
        let h = '<div style="padding:2px 0">'
          + '<a href="javascript:void(0)" data-hday="' + esc(g.day) + '"'
          + ' style="color:var(--fg2);text-decoration:none">'
          + (open ? '▾ ' : '▸ ') + esc(String(g.day).slice(5)) + ' · '
          + g.rows.length + ' 次</a>'
          + ' <span style="color:var(--fg3)">' + esc(dayLine(g)) + '</span></div>';
        if (open) {
          h += g.rows.map(function (r) {
            const m = (typeof cvAnonMedianTxt === 'function')
              ? cvAnonMedianTxt(r.median_before, r.median_after) : '';
            return '<div style="padding:2px 0 2px 14px">'
              + '<span style="color:var(--fg3)">' + esc(String(r.at || '').slice(11, 16)) + '</span>'
              + ' · <span style="color:var(--fg2)">' + esc(r.kind_txt || r.kind || '') + '</span>'
              + ' <span style="color:var(--fg)">' + Number(r.n || 0) + ' 条</span>'
              + (r.squeezed_n ? ' <span style="color:var(--fg3)">· 挤掉 ' + Number(r.squeezed_n) + ' 条旧的</span>' : '')
              + (m ? '<div style="color:var(--fg3);margin-left:12px">' + esc(m) + '</div>' : '')
              + '</div>';
          }).join('');
        }
        return h;
      }).join('');
    list.querySelectorAll('[data-hday]').forEach(function (a) {
      a.onclick = function () { cvHistDayToggle(a.dataset.hday); return false; };
    });
  }

  async function loadCodevCost() {
    try {
      const d = await jget('/api/lanes/codev-cost?win=' + encodeURIComponent(cvCostWin())
        + '&kind=' + encodeURIComponent(cvCostKind()));
      S.codevCost = (d && typeof d === 'object') ? d : { has: false, last: {} };
    } catch (e) {
      S.codevCost = { has: false, last: {} };
    }
    try { cvCostHint(); } catch (e) { /* 表单还没建好就不画 */ }
    try { cvCostWinBar(); } catch (e) { /* 同上 */ }
    try { cvCostKindBar(); } catch (e) { /* P140：只算整片 / 只算试片，同上 */ }
    try { cvMergeMount(); } catch (e) { /* 同上 */ }
    try { cvBadMount(); } catch (e) { /* P137 同上 */ }
    try { cvAnonMount(); } catch (e) { /* P138：离线账那一行，同上 */ }
    try { cvWideBar(); } catch (e) { /* P141：翻多远的档位，同上 */ }
    try { cvProbeMount(); } catch (e) { /* P139：语音探活账，同上 */ }
    try { cvSsimHint(); } catch (e) { /* 同上 */ }
    // P140：口径变了之后，"这一档一般"要重算，历史那份不用重读（它是另一本账）。
    if (cvHistOpen) { try { cvHistMount(false); } catch (e) { /* 同上 */ } }
  }

  // P136：「逐镜比预算」那一格原来只有占位符 90，而 90 是谁随手填的数、不是依据。
  // 现在按服务端成本账里真跑出来的 `bms/bn`（逐镜那一段用掉多少毫秒、比了几镜）
  // 算一个建议值：每镜毫秒中位数 × 本桶典型镜数 × 1.6 的余量。
  // 建议值只进 placeholder 与提示，绝不覆盖人已经填进去的数——那是在改人的输入。
  function cvSsimHint() {
    const el = $('codevSsimBudget');
    if (!el) return;
    const s = (S.codevCost && S.codevCost.ssim) || {};
    const sug = Math.round(Number(s.suggest || 0));
    const f = el.closest('.field') || el.parentElement;
    let tip = $('codevSsimTip');
    if (!tip && f) {
      tip = document.createElement('span');
      tip.id = 'codevSsimTip';
      tip.style.cssText = 'display:block;margin-top:3px;font-size:11px;color:var(--fg3);cursor:pointer';
      f.appendChild(tip);
    }
    if (!sug || !Number(s.n)) {
      el.placeholder = '90';
      el.title = '逐镜 SSIM 最多跑多少秒：超了就不再往下比，详情里写「逐镜比到第 k 镜已用 X 秒」。'
        + '留空或 0 = 不设上限。同桶账里攒够 2 条带逐镜用时的记录之前，这里只能给默认 90';
      if (tip) { tip.style.display = 'none'; tip.textContent = ''; }
      return;
    }
    const per = Number(s.ms_per_shot || 0) / 1000;
    const shots = Number(s.shots || 0);
    const full = per * (shots || 1);
    el.placeholder = String(sug);
    el.title = '逐镜 SSIM 最多跑多少秒：超了就不再往下比。'
      + '这个建议值按账上 ' + Number(s.n) + ' 条真跑算：每镜约 ' + per.toFixed(2)
      + ' 秒' + (shots ? '，' + shots + ' 镜全比约 ' + full.toFixed(1) + ' 秒' : '')
      + '，给 60% 余量 → ' + sug + ' 秒。留空或 0 = 不设上限';
    if (tip) {
      tip.style.display = '';
      tip.textContent = '建议 ' + sug + ' 秒（' + Number(s.n) + ' 条真跑：每镜 ' + per.toFixed(2)
        + ' 秒' + (shots ? ' × ' + shots + ' 镜' : '') + '，点一下填进去）';
      tip.title = el.title;
      tip.onclick = function () {
        // 已经填过就不动。原来写的是"非空且不等于建议值就覆盖"——那等于人填了 90、
        // 账上建议 5 时，点一下提示就把人填的数改成 5：这不是"填进去"，是改人的输入。
        if (String(el.value).trim() !== '') return;
        el.value = String(sug);
        tip.textContent = '已填 ' + sug + ' 秒（' + Number(s.n) + ' 条真跑算的，可改）';
      };
    }
  }
  function cvCostDelta(now) {
    const last = cvLastCost();
    if (!now || !last) return '';
    // 只在同一档降噪上比秒数：上次轻降噪、这次关降噪，两条时间线本来就不是一把尺子。
    if (String(last.dn || '') !== now.dn) return '　·上次提交是另一档降噪，没法直接比';
    // P132：服务端账只有这一条时，"比上次"其实就是"跟它自己比"，得说清楚而不是给个 0%。
    // 只对服务端账这么判：本机记忆里那条本来就是"上一次提交"，n 恒为 1，不能用同一个判据。
    // P134：n 现在是"中位数用了几个样本"，判据不变（不足 2 条仍说不好比）。
    if (last.src === 'server' && Number(last.n) < 2) {
      return '　·这一档账里只记过 ' + Number(last.rows || last.n)
        + ' 次，还不好比快慢';
    }
    const d = now.sec - Number(last.sec);
    if (!isFinite(d)) return '';
    if (Math.abs(d) < 1) return '　·和上次提交一样';
    const pct = Number(last.sec) > 0 ? Math.round((d / Number(last.sec)) * 100) : 0;
    return '　·比上次提交' + (d > 0 ? '多 ' : '少 ') + Math.abs(Math.round(d)) + ' 秒（'
      + (d > 0 ? '+' : '') + pct + '%）';
  }

  function cvCostHint() {
    const box = $('codevCostHint');
    if (!box) return;
    const sel = $('codevScale');
    const big = sel && String(sel.value) === '2';
    // P153：进这一屏时按上次用过的档摆好了，就说一句——否则人只会看见"画幅自己变了"。
    // 这一句原来设成"写一次就消费掉"，可真机上是先写一遍、等账回来再重写一遍：
    // 第一遍写下去就把话消费了，第二遍才是人最后看见的那一版，于是这句永远不出现。
    // 现在改成"档没变就一直带着"，人真把档改了才收（见下面的 cvKeyRestoredKey）。
    const _nowKey = String((sel && sel.value) || '')
      + '|' + String((($('codevDenoise') || {}).value) || '');
    if (cvKeySavedSay && cvKeyRestoredKey && _nowKey !== cvKeyRestoredKey) cvKeySavedSay = '';
    const savedSay = String(cvKeySavedSay || '');
    const t = cvTableSeconds();
    // P133：1080 档以前一句话交代"不在这本账里"。可这本账里明明有 1080 的实账
    // （键就是 `1080|na|full`），只是那句话把页面上唯一能看见实账的档挡住了一半。
    // 现在：有实账就报实账，没有才照实说没有。
    if (!big) {
      const _k = cvCostKey();
      const _s = (S.codevCost && S.codevCost.last && S.codevCost.last[_k]) || null;
      if (_s && isFinite(Number(_s.sec))) {
        const _mb = Number(_s.mb || 0);
        // P136：老账（P133 加体积之前记的那几条）没 mb 字段，照抄会显示「0.00 MB」，
        // 看着像出了个空片子。没有体积就只写秒数并说明，不编一个 0 出来。
        const _mbTxt = (x, agg) => {
          const v = Number(x || 0);
          if (v >= 0.01) return (v < 1 ? v.toFixed(2) : v.toFixed(1)) + ' MB';
          if (v > 0) return '不到 0.01 MB';
          // P137：同一句话在两个位置读——上面那条是"这一档"的汇总，写"这条老账"就不通了；
          // 下面"最近一次"那条是单条，说清"这条"才不至于让人以为是自己那一片没体积。
          return agg ? '没记体积' : '这条老账没记体积';
        };
        const _n = Math.max(1, Number(_s.n || 1));
        const _rows = Math.max(1, Number(_s.rows || _n));
        // P139：这句话得说清"是几天的、几条的"。取"近 3 天"而三天里一条都没有时，
        // 报的是最近那一条——那种情况必须自己说明，否则跟"近 5 条"看着一模一样。
        const _wmode = String(_s.win_mode || 'n');
        const _wn = Number(_s.win_n || 5);
        const _spanTxt = (_wmode === 'd')
          ? ('近 ' + _wn + ' 天' + (_s.fallback ? '没有记录，这是最近一次，不是中位数'
            : ' ' + _n + ' 条中位数'))
          : ('近 ' + _n + ' 条中位数');
        // P137：这句话以前写「1080 档上次出片」，可它读的是同桶近 5 条的中位数——
        // 数是对的、话是错的：人照这句话判断"我这条大概多少"，看到的却不是他那条。
        // 现在第一行说"这一档一般多少"（并写清是几条算的），第二行才是真值。
        const line1 = '1080 档这一档一般 ' + Math.round(Number(_s.sec)) + ' 秒 / ' + _mbTxt(_mb, true)
          + (_n >= 2 ? '（' + _spanTxt + '）' : '（只有 1 条，谈不上一般）')
          + '　·降噪只在 4K 生效，这一档不分降噪档'
          + (savedSay ? '　·按上次用的档摆好了：' + savedSay : '');
        const nw = _s.newest && isFinite(Number(_s.newest.sec)) ? _s.newest : null;
        const line2 = nw
          ? '最近一次 ' + Math.round(Number(nw.sec)) + ' 秒 / ' + _mbTxt(nw.mb)
            + (nw.at ? ' · ' + String(nw.at).replace('T', ' ').slice(5, 16) : '')
          : '';
        // P138：本档的试片是另一颗按钮提交的、走另一只桶（`|try`）。以前这一格只报整片，
        // 人试完一条 1 秒片再回来，看到"这一档一般 15 秒"，会以为试片根本没记过账。
        // 只在 try 桶里真有「带工作号」的条目时才说这句话：全是没有工作号的离线账时，
        // 说了反而更乱——那种账已经由下面那行「另有 N 条离线账」交代。
        const _tk = _k.replace('|full', '|try');
        const _ts = (S.codevCost && S.codevCost.last && S.codevCost.last[_tk]) || null;
        let line3 = '';
        if (_ts && isFinite(Number(_ts.sec)) && _ts.newest
          && String(_ts.newest.job || '').trim()) {
          const _tn = Math.max(1, Number(_ts.n || 1));
          line3 = '本档试片：近 ' + _tn + ' 条一般 ' + Math.round(Number(_ts.sec)) + ' 秒 / '
            + _mbTxt(_ts.mb, true) + '　·试片走另一颗按钮，单独记';
        }
        box.textContent = line1 + (line2 ? '\n' + line2 : '') + (line3 ? '\n' + line3 : '');
        box.style.whiteSpace = 'pre-line';
        box.title = '服务端账 ' + _k + '：这一档共 ' + _rows + ' 条（中位数取最近 ' + _n
          + ' 条）；点「最近一次」那一行是桶里最后一条';
      } else {
        // P141：切到「只算试片」发现空，原来只有一句"1080 档不在这本账里"。
        // 那句话到此为止——人接着要问的是"那有几条、在哪儿"。
        // 现在分三种说法：这一档全是整片（给一条切回去的链接）/ 只在离线账里（点下面那行）/
        // 这一档真没出过片（那就照实说，别让人以为账丢了）。
        const _c = S.codevCost || {};
        const _kd2 = String(_c.kind || '');
        // 这一格要能在"只抽了本函数"的桩里跑（老单测就是那么抽的）：拿不到的
        // 助手一律降级，不要因为少注入一个函数就把整格炸成空。
        const _kn2 = (typeof cvKindCounts === 'function') ? (cvKindCounts() || null) : null;
        const _bk2 = (typeof cvAnonBaseKey === 'function') ? cvAnonBaseKey(_k) : _k;
        const _ek2 = (((_c.elsewhere || {}).by_bucket || {})[_bk2]) || null;
        const _E = (typeof esc === 'function') ? esc : function (x) { return String(x == null ? '' : x); };
        const _et2 = _ek2 ? Number(_ek2.try || 0) : 0;
        const _ef2 = _ek2 ? Number(_ek2.full || 0) : 0;
        let _txt2 = '1080 档不在这本账里';
        let _tail2 = '';
        let _link2 = '';
        if (_kd2 === 'try') {
          const _f2 = _kn2 ? Number(_kn2.full || 0) : 0;
          if (_f2) {
            _txt2 = '1080 档里还没有试片（这一档 ' + _f2 + ' 条全是整片）';
            _link2 = '看这 ' + _f2 + ' 条';
          }
          if (_et2) _tail2 = '离线账（没挂工作号的那些）里有 ' + _et2 + ' 条试片，点下面那行能看';
          else if (_ef2) _tail2 = '离线账里有 ' + _ef2 + ' 条整片，点下面那行能看';
          else if (!_f2) _tail2 = '这一档还没出过片：出过一片就会有一条实账';
        } else if (_kd2 === 'full') {
          if (_ef2) _tail2 = '离线账里有 ' + _ef2 + ' 条整片，点下面那行能看';
        } else if (_et2 || _ef2) {
          _tail2 = '离线账里有 ' + (_ef2 ? _ef2 + ' 条整片' : '')
            + (_ef2 && _et2 ? ' / ' : '') + (_et2 ? _et2 + ' 条试片' : '') + '，点下面那行能看';
        }
        box.innerHTML = _E(_txt2)
          + (_link2 ? '　<a href="javascript:void(0)" data-cvkind="" data-cvkindonly="full"'
            + ' style="color:var(--run)">' + _E(_link2) + '</a>' : '')
          + (_tail2 ? '\n' + _E(_tail2) : '');
        if (box.style) box.style.whiteSpace = 'pre-line';
        box.title = '这本账只记出过片的档；1080 出过一片就会有一条。'
          + '另一种片子（整片 / 试片）走的是同桶的另一段键，切换上面的口径才看得到';
        const _lk = (box.querySelector ? box.querySelector('[data-cvkind]') : null);
        if (_lk) _lk.onclick = function () {
          // P142：这一句原来点了等于没点。现在两件事一起做：口径切回"都算"（那句
          // "全是整片"就不成立了），列表也真筛成整片那一头——"看这 10 条"要能看见那 10 条。
          cvCostKindSet(_lk.dataset.cvkind || '');
          if (typeof cvKindOnlySet === 'function') cvKindOnlySet('full');
          return false;
        };
      }
      return;
    }
    if (!t) { box.textContent = ''; box.title = ''; return; }
    const dnSel = $('codevDenoise');
    const dn = (dnSel && dnSel.value === 'off') ? 'off' : 'light';
    const a = CV_DN[dn], b = CV_DN[dn === 'off' ? 'light' : 'off'];
    const mb = (x) => (x < 1 ? x.toFixed(2) : x.toFixed(1)) + ' MB';
    const mtxt = (x) => (x >= 600 ? Math.round(x / 60) + ' 分钟' : Math.round(x) + ' 秒');
    const dnName = { off: '关降噪', light: '轻降噪' };
    box.textContent = '这一档约 ' + mb(t * a.mbps) + ' / ' + mtxt(t * a.secps)
      + '（' + dnName[dn] + '）；另一档 ' + dnName[dn === 'off' ? 'light' : 'off'] + ' 约 '
      + mb(t * b.mbps) + ' / ' + mtxt(t * b.secps)
      + '　·按 16.5 秒片的两档实测外推，片越长比例越准'
      + cvCostDelta(cvCostNow())
      + (savedSay ? '　·按上次用的档摆好了：' + savedSay : '');
    const last = cvLastCost();
    // P134：账本这一格现在能答两个问题——"上一次到底多少"（newest）和
    // "这一档一般多少"（近 5 条中位数）。两个都给在 title 里，
    // 免得"上次刚好撞上一条探针"被当成这一档的正常水平。
    const _medNote = (last && last.med != null && Number(last.n) >= 2)
      ? ' · 这一档近 ' + Number(last.n) + ' 次中位数 ' + Math.round(Number(last.med)) + ' 秒 / '
        + Number(last.med_mb || 0).toFixed(1) + ' MB'
      : '';
    box.title = last
      ? ('上一次成功提交：' + Math.round(Number(last.sec)) + ' 秒 · '
        + Number(last.mb || 0).toFixed(1) + ' MB · ' + String(last.at || '').replace('T', ' ').slice(0, 16)
        + '（' + (last.src === 'server' ? '服务端账 logs/codev-cost.json' : '本机记忆')
        + ' · 这一档共记 ' + Math.max(1, Number(last.rows || last.n || 1)) + ' 次'
        + _medNote
        + ' · 只在同一档降噪上比）')
      : '';
  }

  // P135：两段旧键并进三段新键。两次点击：先预览（默认 dry-run，服务端不动盘），
  // 看过数再点第二下才 confirm。一次点击直接改账是这一批里最危险的一条路——
  // 账是唯一的历史，改错没有第二份。
  let cvMergePlan = null;
  async function cvCostMerge(btn) {
    const el = btn || null;
    const tip = $('codevCostMergeTip');
    const orig = el ? String(el.dataset.orig || el.textContent || '') : '';
    if (el && !el.dataset.orig) el.dataset.orig = orig;
    const confirm = !!(cvMergePlan && cvMergePlan.need_confirm === false);
    if (el) el.textContent = confirm ? '正在并…' : '看一眼要并什么…';
    try {
      const r = await fetch('/api/lanes/codev-cost/merge', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ confirm: confirm }),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok || !d || !d.ok) throw new Error((d && d.error) || ('HTTP ' + r.status));
      if (!confirm) {
        const plan = Array.isArray(d.plan) ? d.plan : [];
        if (!plan.length) {
          if (tip) tip.textContent = '账里没有两段旧键，不用并';
          if (el) { el.textContent = orig; el.style.display = 'none'; }
          cvMergePlan = null;
          return;
        }
        const parts = plan.map((p) => `${p.from}（${p.n} 条 → 整片 ${p.moved.full} / 试片 ${p.moved.try}）`);
        cvMergePlan = d;
        cvMergePlan.need_confirm = false;      // 下一击就是真并
        if (tip) {
          tip.textContent = '将要并：' + parts.join('；')
            + '　· 真并之前会先备份一份 logs/codev-cost.bak-*.json，并写 logs/codev-cost-merge.json';
        }
        if (el) el.textContent = '确认并进来';
        return;
      }
      if (tip) {
        tip.textContent = '已并（备份 ' + (d.backup || '无') + ' · 审计 ' + (d.audit || '无') + '）'
          + '　· 桶：' + Object.keys(d.buckets_after || {}).map((k) => k + ' ' + d.buckets_after[k]).join(' / ');
      }
      cvMergePlan = null;
      await loadCodevCost();
      // P136：并完给 5 秒后悔窗口。合并改的是唯一那份历史账——手滑点两下
      // 就把 10 条数重新分了桶，而"撤销"原来只能人来手动拷 bak，等于没有。
      // 有备份才给撤销；5 秒到点就正常收尾（按钮文案必须回到"已并好"，
      // 不能停在"正在并…"——那种状态看着像卡死）。
      if (el && d.backup) {
        cvMergeUndoWin(el, tip, String(d.backup), orig);
      } else {
        if (el) { el.textContent = '已并好'; el.style.display = 'none'; }
      }
    } catch (e) {
      if (tip) tip.textContent = '没并成：' + String((e && e.message) || e || '');
      if (el) el.textContent = orig;
    }
  }
  window.cvCostMerge = cvCostMerge;

  // 撤销窗口：按钮变成「撤销（5s）」倒计时，点了就从备份恢复。
  // 计时器只挂一个（重复进这个函数先清掉旧的），否则连点两次会同时跑两个倒计时。
  let cvUndoTimer = null;
  function cvMergeUndoWin(el, tip, backup, orig) {
    if (cvUndoTimer) { clearInterval(cvUndoTimer); cvUndoTimer = null; }
    let left = 5;
    el.style.display = '';
    el.textContent = '撤销（' + left + 's）';
    el.title = '刚并进来那一下改了账：点这里 5 秒内从备份恢复（备份 ' + backup + '）';
    const arm = function (sec) {
      if (cvUndoTimer) { clearInterval(cvUndoTimer); cvUndoTimer = null; }
      left = sec;
      const tick = function () {
        left -= 1;
        if (left > 0) { el.textContent = el.dataset.confirm
          ? '确认恢复（' + left + 's）' : '撤销（' + left + 's）'; return; }
        clearInterval(cvUndoTimer); cvUndoTimer = null;
        el.textContent = '已并好';
        el.style.display = 'none';
        el.title = '';
        el.dataset.confirm = '';
        el.onclick = function () { cvCostMerge(el); };
      };
      cvUndoTimer = setInterval(tick, 1000);
    };
    arm(5);
    // P137：恢复动的是唯一那份账，一次点击就改 10 条的分桶——原来点下去才告诉你
    // "已撤销"。现在第一下只问（dry），把"从哪份备份、覆盖几条"摆出来，第二下才真恢复。
    el.onclick = async function () {
      if (el.dataset.confirm) {
        el.textContent = '正在恢复…';
        try {
          const r = await fetch('/api/lanes/codev-cost/merge-undo', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ backup: backup }),
          });
          const dd = await r.json().catch(() => ({}));
          if (!r.ok || !dd || !dd.ok) throw new Error((dd && dd.error) || ('HTTP ' + r.status));
          if (cvUndoTimer) { clearInterval(cvUndoTimer); cvUndoTimer = null; }
          if (tip) {
            tip.textContent = '已撤销（从 ' + backup + ' 恢复'
              + (dd.kept ? '，撤销前的账另存 ' + dd.kept : '') + '）';
          }
          el.textContent = '已撤销';
          el.style.display = 'none';
          el.dataset.confirm = '';
          el.onclick = function () { cvCostMerge(el); };
          await loadCodevCost();
        } catch (e) {
          if (tip) tip.textContent = '撤销没成：' + String((e && e.message) || e || '');
          el.textContent = orig || '看一眼要并什么';
          el.dataset.confirm = '';
          el.onclick = function () { cvCostMerge(el); };
        }
        return;
      }
      if (cvUndoTimer) { clearInterval(cvUndoTimer); cvUndoTimer = null; }
      el.textContent = '看一眼会覆盖几条…';
      try {
        const r = await fetch('/api/lanes/codev-cost/merge-undo', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ backup: backup, dry: true }),
        });
        const dd = await r.json().catch(() => ({}));
        if (!r.ok || !dd || !dd.ok) throw new Error((dd && dd.error) || ('HTTP ' + r.status));
        const bk = dd.rows_backup || {};
        const nw = dd.rows_now || {};
        const keys = Array.from(new Set(Object.keys(bk).concat(Object.keys(nw))));
        const fmt = function (o) {
          return keys.length ? keys.map(function (k) { return k + ' ' + (o[k] || 0) + ' 条'; }).join(' / ')
            : '（空账）';
        };
        if (tip) {
          tip.textContent = '将从 ' + backup + ' 恢复：备份里是 ' + fmt(bk)
            + '；现在账里是 ' + fmt(nw)
            + '　· 覆盖 ' + Object.values(nw).reduce(function (a, b) { return a + b; }, 0)
            + ' 条，恢复成 ' + Object.values(bk).reduce(function (a, b) { return a + b; }, 0) + ' 条'
            + (Number(dd.delta) > 0 ? '（多回来 ' + Number(dd.delta) + ' 条）'
               : Number(dd.delta) < 0 ? '（会丢掉 ' + Math.abs(Number(dd.delta)) + ' 条）' : '');
        }
        el.dataset.confirm = '1';
        el.textContent = '确认恢复';
        el.title = '再点一下就真从 ' + backup + ' 恢复；撤销本身也会先另存一份 .undo- 备份';
        arm(8);
      } catch (e) {
        if (tip) tip.textContent = '预览没成：' + String((e && e.message) || e || '');
        el.textContent = '撤销（' + Math.max(1, left) + 's）';
        arm(Math.max(1, left));
      }
    };
  }

  // P135：账里还有两段旧键（`1080|na`）时，在成本提示尾巴上挂一颗「看一眼要并什么」。
  // 有旧键却没入口，人只会觉得"这 10 条数不见了"——它们其实还在盘上，只是读不到。
  // 幂等：同一个容器只插一次，按钮还得配一句 tip（cookie 式的"点了没反应"不再犯）。
  function cvMergeMount() {
    const box = $('codevCostHint');
    if (!box || !box.parentNode) return;
    const docs = (S.codevCost && S.codevCost.buckets) || {};
    const olds = Object.keys(docs).filter((k) => String(k).split('|').length === 2
      && Array.isArray(docs[k]) && docs[k].length);
    let btn = $('codevCostMergeBtn');
    let tip = $('codevCostMergeTip');
    if (!olds.length) {
      if (btn) btn.style.display = 'none';
      if (tip) tip.textContent = '';
      return;
    }
    if (!btn) {
      btn = document.createElement('a');
      btn.id = 'codevCostMergeBtn';
      btn.href = 'javascript:void(0)';
      btn.className = 'pv-seek';
      btn.style.marginLeft = '8px';
      btn.textContent = '账里还有 ' + olds.length + ' 个旧键，看一眼要并什么';
      btn.title = '旧键是 P133 加第三段之前记的账：' + olds.join('、')
        + '　· 先预览（不动盘），看过再确认';
      btn.onclick = function () { cvCostMerge(btn); };
      box.parentNode.insertBefore(btn, box.nextSibling);
    }
    if (!tip) {
      tip = document.createElement('span');
      tip.id = 'codevCostMergeTip';
      tip.style.cssText = 'display:block;margin-top:4px;font-size:12px;color:var(--fg2)';
      (btn.parentNode || box.parentNode).insertBefore(tip, btn.nextSibling);
    }
    btn.style.display = '';
    btn.textContent = '账里还有 ' + olds.length + ' 个旧键，看一眼要并什么';
  }

  // P137：账的体检。账里混着"秒数与体积对不上"的条目（真账里就有 25.2 秒 / 0.002 兆、
  // 3.0 秒 / 0.002 兆 这种），而"这一档一般多少"是拿整桶算的——一条坏样本就能把它带偏，
  // 偏偏它长得像个合法读数（就是数字小），没人会怀疑。所以这里只做两件事：
  // 把可疑的列出来、让人勾着想剔的剔掉。剔要两次点击，剔完有备份。
  let cvBadOpen = false;
  const cvBadPick = new Set();
  function cvBadKey(x) { return String(x.bucket) + '|' + String(x.at) + '|' + String(x.job); }
  function cvBadMount() {
    const box = $('codevCostHint');
    if (!box || !box.parentNode) return;
    const bad = Array.isArray(S.codevCost && S.codevCost.bad) ? S.codevCost.bad : [];
    let btn = $('codevCostBadBtn');
    let tip = $('codevCostBadTip');
    let list = $('codevCostBadList');
    if (!bad.length) {
      if (btn) btn.style.display = 'none';
      if (tip) { tip.textContent = ''; tip.style.display = 'none'; }
      if (list) { list.style.display = 'none'; list.innerHTML = ''; }
      cvBadOpen = false;
      cvBadPick.clear();
      return;
    }
    if (!btn) {
      btn = document.createElement('a');
      btn.id = 'codevCostBadBtn';
      btn.href = 'javascript:void(0)';
      btn.className = 'pv-seek';
      btn.style.marginLeft = '8px';
      btn.onclick = function () {
        cvBadOpen = !cvBadOpen;
        cvBadRender();
      };
      box.parentNode.insertBefore(btn, box.nextSibling);
    }
    if (!tip) {
      tip = document.createElement('span');
      tip.id = 'codevCostBadTip';
      tip.style.cssText = 'display:block;margin-top:4px;font-size:12px;color:var(--fg2)';
      box.parentNode.insertBefore(tip, btn.nextSibling);
    }
    if (!list) {
      list = document.createElement('div');
      list.id = 'codevCostBadList';
      list.style.cssText = 'display:none;margin-top:6px;max-height:180px;overflow:auto;'
        + 'min-width:340px;border:1px solid var(--line);border-radius:6px;padding:6px 8px;font-size:12px';
      box.parentNode.insertBefore(list, tip.nextSibling);
    }
    btn.style.display = '';
    btn.textContent = (cvBadOpen ? '收起体检' : '体检：' + bad.length + ' 条可疑（没记工作号 / 秒数与体积对不上）');
    btn.title = '这些条目的体积和秒数不匹配（正常 1080 约 0.13 兆/秒、4K 约 0.39 兆/秒）。'
      + '它们会被算进「这一档一般多少」，所以看着像合法读数';
    cvBadRender();
  }

  function cvBadRender() {
    const btn = $('codevCostBadBtn');
    const tip = $('codevCostBadTip');
    const list = $('codevCostBadList');
    if (!btn || !list) return;
    const bad = Array.isArray(S.codevCost && S.codevCost.bad) ? S.codevCost.bad : [];
    btn.textContent = (cvBadOpen ? '收起体检' : '体检：' + bad.length + ' 条可疑（没记工作号 / 秒数与体积对不上）');
    if (!cvBadOpen) {
      list.style.display = 'none';
      if (tip) { tip.style.display = 'none'; tip.textContent = ''; }
      return;
    }
    list.style.display = '';
    if (tip) tip.style.display = '';
    list.innerHTML = bad.map(function (x, i) {
      const k = cvBadKey(x);
      const on = cvBadPick.has(k) ? ' checked' : '';
      return '<label style="display:block;padding:3px 0;cursor:pointer">'
        + '<input type="checkbox" data-bad="' + esc(k) + '"' + on + ' style="margin-right:6px">'
        + esc(x.bucket) + ' · ' + esc(String(x.at || '').replace('T', ' ').slice(5, 16))
        + ' · ' + Number(x.sec || 0) + ' 秒 / '
        + (Number(x.mb || 0) > 0 ? Number(x.mb).toFixed(3) : '没记') + ' MB'
        + '　<span style="color:var(--warn)">' + esc(x.why || '') + '</span>'
        + (x.job ? '　<span style="color:var(--fg2)">' + esc(String(x.job).slice(0, 8)) + '</span>' : '')
        + '</label>';
    }).join('');
    list.querySelectorAll('input[data-bad]').forEach(function (c) {
      c.onchange = function () {
        const k = String(c.dataset.bad || '');
        if (c.checked) cvBadPick.add(k); else cvBadPick.delete(k);
        cvBadButtons();
      };
    });
    cvBadButtons();
  }

  // 选中后挂两颗按钮：「全选」「剔除选中（先看会剔几条）」。剔也是一次 dry 一次确认。
  function cvBadButtons() {
    const tip = $('codevCostBadTip');
    const list = $('codevCostBadList');
    if (!tip || !list) return;
    const bad = Array.isArray(S.codevCost && S.codevCost.bad) ? S.codevCost.bad : [];
    let bar = $('codevCostBadBar');
    if (!bar) {
      bar = document.createElement('div');
      bar.id = 'codevCostBadBar';
      bar.style.cssText = 'margin-top:6px';
      list.parentNode.insertBefore(bar, list.nextSibling);
    }
    const n = cvBadPick.size;
    bar.innerHTML = '<a href="javascript:void(0)" class="pv-seek" data-bad-all="1">全选</a>'
      + '<a href="javascript:void(0)" class="pv-seek" data-bad-drop="1" style="margin-left:8px">'
      + '剔除选中' + (n ? '（' + n + ' 条）' : '') + '</a>'
      + '<span style="margin-left:8px;font-size:12px;color:var(--fg2)">'
      + '剔之前会先备份一份 logs/codev-cost.bak-*.json</span>';
    const all = bar.querySelector('[data-bad-all]');
    if (all) all.onclick = function () {
      if (cvBadPick.size >= bad.length) cvBadPick.clear();
      else bad.forEach(function (x) { cvBadPick.add(cvBadKey(x)); });
      cvBadRender();
    };
    const dr = bar.querySelector('[data-bad-drop]');
    if (dr) dr.onclick = function () { cvBadDrop(dr); };
  }

  let cvBadStage = 0;   // 0 = 还没问；1 = 已问过（下一次点就是真剔）
  async function cvBadDrop(el) {
    const tip = $('codevCostBadTip');
    const picks = [];
    const bad = Array.isArray(S.codevCost && S.codevCost.bad) ? S.codevCost.bad : [];
    bad.forEach(function (x) { if (cvBadPick.has(cvBadKey(x))) picks.push({ bucket: x.bucket, at: x.at, job: x.job }); });
    if (!picks.length) {
      if (tip) { tip.style.display = ''; tip.textContent = '先在上面勾几条再剔'; }
      return;
    }
    const confirm = cvBadStage >= 1;
    if (el) el.textContent = confirm ? '正在剔…' : '看一眼要剔哪几条…';
    try {
      const r = await fetch('/api/lanes/codev-cost/drop', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ picks: picks, confirm: confirm }),
      });
      const d = await r.json().catch(function () { return {}; });
      if (!r.ok || !d || !d.ok) throw new Error((d && d.error) || ('HTTP ' + r.status));
      if (!confirm) {
        cvBadStage = 1;
        if (tip) {
          tip.style.display = '';
          tip.textContent = '将要剔 ' + Number(d.drop_n || 0) + ' 条'
            + (d.miss && d.miss.length ? '（另有 ' + d.miss.length + ' 条在账里找不到）' : '')
            + '，剔完各桶剩：'
            + Object.keys(d.buckets_after || {}).map(function (k) { return k + ' ' + d.buckets_after[k]; }).join(' / ')
            + '　· 再点一下「确认剔掉」才动盘';
        }
        if (el) el.textContent = '确认剔掉 ' + Number(d.drop_n || 0) + ' 条';
        return;
      }
      cvBadStage = 0;
      cvBadPick.clear();
      if (tip) {
        tip.style.display = '';
        tip.textContent = '已剔 ' + Number(d.drop_n || 0) + ' 条（备份 ' + (d.backup || '无')
          + ' · 审计 ' + (d.audit || '无') + '）；各桶剩：'
          + Object.keys(d.buckets_after || {}).map(function (k) { return k + ' ' + d.buckets_after[k]; }).join(' / ');
      }
      await loadCodevCost();
    } catch (e) {
      cvBadStage = 0;
      if (tip) { tip.style.display = ''; tip.textContent = '剔账没成：' + String((e && e.message) || e || ''); }
      if (el) el.textContent = '剔除选中（' + cvBadPick.size + ' 条）';
    }
  }

  // P138：真账旁边还挂着一本「离线账」。P137 把"没记工作号"的记录分出去之后，
  // 人试完一条片回来看账，发现真账里没有它——第一反应是记账坏了。这一行就是把话说清：
  // 它在另一本里（`logs/codev-cost-test.json`），多少条，并且给两条路：
  // 全部剔掉，或者并进真账。两个动作都要点两下——账是唯一的历史，一次动账不行。
  let cvAnonOpen = false;
  const cvAnonPick = new Set();
  function cvAnonKey(x) { return String(x.bucket) + '|' + String(x.at); }
  function cvAnonDoc() {
    const a = (S.codevCost && S.codevCost.anon) || null;
    return (a && Array.isArray(a.rows) && Number(a.n) > 0) ? a : null;
  }
  function cvAnonBucketsTxt(b) {
    const o = b || {};
    const ks = Object.keys(o);
    return ks.length ? ks.map(function (k) { return k + ' ' + o[k]; }).join(' / ') : '（空）';
  }
  function cvAnonMount() {
    const box = $('codevCostHint');
    if (!box || !box.parentNode) return;
    const a = cvAnonDoc();
    let btn = $('codevCostAnonBtn');
    let tip = $('codevCostAnonTip');
    let list = $('codevCostAnonList');
    let bar = $('codevCostAnonBar');
    if (!a) {
      [btn, tip, list, bar].forEach(function (n) { if (n) { n.style.display = 'none'; } });
      if (btn) btn.textContent = '';
      cvAnonOpen = false;
      cvAnonPick.clear();
      return;
    }
    // 挂在体检那几个节点后面：体检说的是「真账里哪些条目可疑」，离线账说的是
    // 「哪些条目根本没进真账」，两件事挨着看才对得上。
    const anchor = $('codevCostBadBar') || $('codevCostBadList') || $('codevCostBadBtn') || box;
    if (!btn) {
      btn = document.createElement('a');
      btn.id = 'codevCostAnonBtn';
      btn.href = 'javascript:void(0)';
      btn.className = 'pv-seek';
      btn.style.marginLeft = '8px';
      btn.onclick = function () { cvAnonOpen = !cvAnonOpen; cvAnonRender(); };
      anchor.parentNode.insertBefore(btn, anchor.nextSibling);
    }
    if (!tip) {
      tip = document.createElement('span');
      tip.id = 'codevCostAnonTip';
      tip.style.cssText = 'display:none;margin-top:4px;font-size:12px;color:var(--fg2)';
      btn.parentNode.insertBefore(tip, btn.nextSibling);
    }
    if (!list) {
      list = document.createElement('div');
      list.id = 'codevCostAnonList';
      list.style.cssText = 'display:none;margin-top:6px;max-height:180px;overflow:auto;'
        + 'min-width:340px;border:1px solid var(--line);border-radius:6px;padding:6px 8px;font-size:12px';
      tip.parentNode.insertBefore(list, tip.nextSibling);
    }
    if (!bar) {
      bar = document.createElement('div');
      bar.id = 'codevCostAnonBar';
      bar.style.cssText = 'display:none;margin-top:6px';
      list.parentNode.insertBefore(bar, list.nextSibling);
    }
    btn.style.display = '';
    btn.textContent = (cvAnonOpen ? '收起离线账'
      : '另有 ' + Number(a.n) + ' 条离线账（不算这一档），点开看');
    btn.title = 'P137 起，没记工作号的记录（离线跑 / 试片脚本 / 单测）单独记在 '
      + String(a.file || 'codev-cost-test.json') + '，不进「这一档一般」';
    cvAnonRender();
  }

  function cvAnonRender() {
    const btn = $('codevCostAnonBtn');
    const tip = $('codevCostAnonTip');
    const list = $('codevCostAnonList');
    const bar = $('codevCostAnonBar');
    const a = cvAnonDoc();
    if (!btn || !list || !a) return;
    btn.textContent = (cvAnonOpen ? '收起离线账'
      : '另有 ' + Number(a.n) + ' 条离线账（不算这一档），点开看');
    if (!cvAnonOpen) {
      [tip, list, bar].forEach(function (n) { if (n) n.style.display = 'none'; });
      return;
    }
    if (tip) {
      tip.style.display = '';
      const more = Number(a.n) > (a.rows || []).length
        ? '（下面只列最近 ' + (a.rows || []).length + ' 条）' : '';
      tip.textContent = '这 ' + Number(a.n) + ' 条没记工作号，所以不算进「这一档一般」：'
        + cvAnonBucketsTxt(a.buckets) + more
        + '　·可以剔掉，也可以并进真账；两本都会先备份';
    }
    list.style.display = '';
    list.innerHTML = (a.rows || []).map(function (x, i) {
      const k = cvAnonKey(x);
      const on = cvAnonPick.has(k) ? ' checked' : '';
      // P139：这一行也点得开。离线账没记工作号，人认不出"这条 25 秒的账是哪条片子"；
      // 点一下按时刻去对产出目录（目录名里就带起跑时刻），能对上的话直接报那条目录。
      return '<label style="display:block;padding:3px 0;cursor:pointer">'
        + '<input type="checkbox" data-anon="' + esc(k) + '"' + on + ' style="margin-right:6px">'
        + esc(x.bucket) + ' · ' + esc(String(x.at || '').replace('T', ' ').slice(5, 16))
        + ' · ' + Number(x.sec || 0) + ' 秒 / '
        + (Number(x.mb || 0) > 0 ? Number(x.mb).toFixed(3) : '没记') + ' MB'
        + (String(x.job || '').trim()
          ? '　<span style="color:var(--fg2)">' + esc(String(x.job).slice(0, 8)) + '</span>'
          : '　<span style="color:var(--fg2)">无工作号</span>')
        + '　<a href="javascript:void(0)" data-anon-trace="' + i + '"'
        + ' style="color:var(--fg3);font-size:12px" title="按时刻去对产出目录：目录名里带起跑时刻">哪一趟？</a>'
        + '</label>'
        + '<div data-anon-why="' + i + '" data-open="0" style="display:none;margin:-2px 0 6px 22px;'
        + 'font-size:12px;color:var(--fg2);line-height:1.6"></div>';
    }).join('');
    list.querySelectorAll('input[data-anon]').forEach(function (c) {
      c.onchange = function () {
        const k = String(c.dataset.anon || '');
        if (c.checked) cvAnonPick.add(k); else cvAnonPick.delete(k);
        cvAnonBar();
      };
    });
    list.querySelectorAll('[data-anon-trace]').forEach(function (t) {
      t.onclick = function (ev) {
        if (ev) { ev.preventDefault(); ev.stopPropagation(); }
        cvAnonTrace(Number(t.dataset.anonTrace), t);
        return false;
      };
    });
    cvAnonBar();
  }

  // P140：把"对上了"变成"能点过去"。对上了一趟跑，下一步必然是"那我看看那条片"——
  // 光报一个 `run-1798451538-2090b9c9` 的名字，人还得自己去列表里翻。
  // 目录名里的工作号是 id 的前 8 位，所以在已加载的列表里找得到就能跳；找不到就照实说。
  // P140：宽窗由页面显式给 7 天。真机 190 个产出目录里最近一趟也常在 6 小时外，
  // 后端默认的 6 小时等于没有第二层，页面上看到的永远是"对不上"。
  // P141：7 天改成可选三档。7 天这个数只对"盘上很稀疏"的那台机器成立；等做多了
  // 一天十几条以后，7 天窗里能翻出上百个目录，慢、而且"最近的一趟"会跑到很远。
  // 档位跟着账一起记，人不用每次重挑。
  const CV_WIDE_CHOICES = [
    { k: '6h', sec: 6 * 3600, txt: '6 小时' },
    { k: '1d', sec: 86400, txt: '1 天' },
    { k: '7d', sec: 7 * 86400, txt: '7 天' }
  ];
  const CV_WIDE_KEY = 'lanes.codev.wide';
  function cvWideKey() {
    let k = '';
    try { k = String(localStorage.getItem(CV_WIDE_KEY) || ''); } catch (e) { k = ''; }
    return CV_WIDE_CHOICES.some(function (c) { return c.k === k; }) ? k : '7d';
  }
  // P141：账的键是 `画幅|降噪|种类`，第三段由口径决定。问"这一档里另一种片子有几条"
  // 时要把第三段摘掉——否则永远问的是自己那一段（自己那段当然是空的，才会走到这）。
  function cvAnonBaseKey(k) {
    const p = String(k || '').split('|');
    return p.length >= 3 ? (p[0] + '|' + p[1]) : String(k || '');
  }
  function cvWideSec() {
    const k = cvWideKey();
    const c = CV_WIDE_CHOICES.filter(function (x) { return x.k === k; })[0];
    return c ? c.sec : 7 * 86400;
  }
  function cvWideSet(k) {
    if (!CV_WIDE_CHOICES.some(function (c) { return c.k === k; })) return;
    try { localStorage.setItem(CV_WIDE_KEY, k); } catch (e) { /* 私窗口就算了 */ }
    cvWideBar();
  }
  // 一行小字挂在离线账那块底下：现在是哪一档，点一下换。
  // 一行小字挂在离线账那块底下：现在是哪一档，点一下换。
  // P142：每档后面带"上次这一档扫了多少目录、用了多少毫秒"。没有读数的那档写
  // "还没试过"——不是猜一个数，而是照实说不知道，让人自己点一次就有了。
  // P143：读数带时刻。那句"扫 190 个目录 / 9ms"说的是上一次对账，不是刚才——
  // 不写时间，人会拿昨天的读数当今天的结果。超过一天就明说可以重对一次。
  let cvWideCost = {};
  function cvWideCostNote(d) {
    if (!d) return;
    const k = cvWideKey();
    const scanned = Number(d.scanned || 0);
    const ms = Number(d.ms || 0);
    if (!scanned && !ms) return;
    cvWideCost[k] = { scanned: scanned, ms: ms, at: Date.now() };
    try { cvWideBar(); } catch (e) { /* 档位行不在就不刷 */ }
  }
  function cvWideHm(ms) {
    const d = new Date(Number(ms) || 0);
    const p = function (n) { return (n < 10 ? '0' : '') + n; };
    return p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
  }
  function cvWideCostTxt(k) {
    const c = cvWideCost[k];
    if (!c) return '还没试过';
    return '扫 ' + c.scanned + ' 个目录 / ' + Math.round(c.ms) + 'ms'
      + (c.at ? ' · ' + cvWideHm(c.at) : '');
  }
  // 读数多久以前的了。一天以内不吭声（同一段工作里反复对账很正常），
  // 过了就直说，并给"再点一次"的由头。
  function cvWideAgeTxt(k) {
    const c = cvWideCost[k];
    if (!c || !c.at) return '';
    const age = Date.now() - Number(c.at);
    if (age <= 86400000) return '';
    const days = Math.floor(age / 86400000);
    // P144：这句原来只是"告诉你可以去点「哪一趟？」"——那就等于让人自己去找那一行、
    // 点开、再等一次扫盘。现在这句话自己就是那颗按钮：点它按当前这一档重扫一遍，
    // 读数与时刻一起换新，不用离开这一屏。
    return '　· 上次对账在 ' + (days <= 1 ? '一天多以前' : (days + ' 天前'))
      + '，<a href="javascript:void(0)" data-wide-again="1"'
      + ' style="color:var(--warn);text-decoration:underline dotted">点这里重对一次</a>';
  }
  // P144：按当前档位重扫一遍盘上的产出目录，把这一档的读数与时刻换新。
  // 只读目录名，不写盘；扫的是"离线账第一行"那一条的形状（bucket/at/job 只影响
  // 它去对哪一趟，扫多少个目录、多少毫秒跟对哪一条关系不大）。
  let cvWideAgainBusy = false;
  async function cvWideAgain() {
    if (cvWideAgainBusy) return false;
    cvWideAgainBusy = true;
    const k = cvWideKey();
    const a = cvAnonDoc();
    const x = ((a && a.rows) || [])[0] || {};
    try {
      if (typeof cvWideBar === 'function') {
        const bar = $('codevWideBar');
        if (bar) bar.dataset.again = '1';
      }
      const d = await jget('/api/lanes/codev-cost/where?bucket=' + encodeURIComponent(x.bucket || '')
        + '&at=' + encodeURIComponent(x.at || '')
        + '&job=' + encodeURIComponent(x.job || '')
        + '&wide=' + cvWideSec());
      cvWideCost[k] = { scanned: Number((d && d.scanned) || 0), ms: Number((d && d.ms) || 0),
                        at: Date.now() };
      cvWideBar();
      // P145：点完只有数字换了，人看不出"成没成"。给一句会自己走开的回话。
      jobNoteAuto('已重对：这一档扫了 ' + Number((d && d.scanned) || 0) + ' 个目录 / '
        + Math.round(Number((d && d.ms) || 0)) + 'ms，读数与时刻都换成刚才这一趟了',
        'ok', 3000);
      cvWideAgainBusy = false;
      return true;
    } catch (e) {
      cvWideAgainBusy = false;
      try { jobNote('重对不成：' + String((e && e.message) || e || ''), 'bad'); } catch (e2) { /* 提示条不在 */ }
      return false;
    }
  }
  function cvWideBar() {
    const anon = $('codevCostAnonList');
    if (!anon || !anon.parentNode) return;
    let bar = $('codevWideBar');
    if (!bar) {
      bar = document.createElement('div');
      bar.id = 'codevWideBar';
      bar.style.cssText = 'margin-top:4px;font-size:12px;color:var(--fg3);line-height:1.6';
      anon.parentNode.insertBefore(bar, anon.nextSibling);
    }
    const cur = cvWideKey();
    bar.innerHTML = '找"最近的一趟"翻多远：'
      + CV_WIDE_CHOICES.map(function (c) {
        const cost = '<span style="color:var(--fg4)">（' + cvWideCostTxt(c.k) + '）</span>';
        return (c.k === cur
          ? '<span style="color:var(--run)">' + c.txt + '</span>'
          : '<a href="javascript:void(0)" data-wide="' + c.k + '" style="color:var(--fg2)">' + c.txt + '</a>')
          + cost;
      }).join(' / ')
      + '<span style="color:var(--fg4)">　（翻得越远越慢；对不上时先看这一段）</span>'
      + (cvWideCost[cur]
        ? '<div style="color:var(--fg3);margin-top:2px">这一档上次对账：'
          + '<span style="color:var(--fg2)">' + cvWideCostTxt(cur) + '</span>'
          + '（只读目录名，不读片）'
          + '<span style="color:var(--warn)">' + cvWideAgeTxt(cur) + '</span></div>'
        : '<div style="color:var(--fg4);margin-top:2px">这一档还没点过账——点一次'
          + '「哪一趟？」才有读数</div>');
    bar.querySelectorAll('[data-wide]').forEach(function (a) {
      a.onclick = function () { cvWideSet(String(a.dataset.wide || '')); return false; };
    });
    const ag = bar.querySelector('[data-wide-again]');
    if (ag) ag.onclick = function () { cvWideAgain(); return false; };
  }
  function cvGapTxt(sec) {
    const a = Math.abs(Number(sec) || 0);
    if (a < 60) return Math.round(a) + ' 秒';
    if (a < 3600) return Math.round(a / 60) + ' 分钟';
    if (a < 86400) {
      const h = Math.floor(a / 3600);
      const m = Math.round((a - h * 3600) / 60);
      return h + ' 小时' + (m ? ' ' + m + ' 分' : '');
    }
    return Math.round(a / 86400) + ' 天';
  }
  function cvJobOfDirJob(pfx) {
    const p = String(pfx || '').trim().toLowerCase();
    if (!p) return '';
    const hit = (S.jobs || []).filter(function (j) {
      return String(j.id || '').toLowerCase().indexOf(p) === 0;
    })[0];
    return hit ? String(hit.id) : '';
  }
  async function cvAnonJump(jid) {
    const id = String(jid || '');
    if (!id) return;
    const row = document.querySelector('#jobList .job[data-jid="' + id + '"]');
    if (row && row.scrollIntoView) row.scrollIntoView({ block: 'center' });
    try { await openDetail(id); } catch (e) { /* 详情打不开也不影响已经滚到那一行 */ }
  }
  // 一段话 + 若干可点的"跳到那条片"。对不上时把宽窗找到的最近一趟也说一句。
  function cvTraceHtml(d) {
    const bits = ['<span>' + esc(String((d && d.verdict) || '查不出结果')) + '</span>'];
    const c = (d && d.cands && d.cands[0]) || null;
    if (c && c.job) {
      const jid = cvJobOfDirJob(c.job);
      if (jid) {
        bits.push('<a href="javascript:void(0)" data-trace-jump="' + esc(jid) + '"'
          + ' style="color:var(--run)">跳到那条片（' + esc(jid.slice(0, 8)) + '）</a>');
      } else {
        bits.push('<span style="color:var(--fg3)">盘上有这一趟，但任务列表里没有它'
          + '（可能是老任务的目录，或已从任务库删掉）</span>');
      }
    } else if (d && d.hit === 'none' && d.widen) {
      const w = d.widen;
      const gap = Number(w.gap || 0);
      bits.push('<span>最近的一趟是 ' + esc(cvGapTxt(gap))
        + (gap >= 0 ? ' 之后' : ' 之前') + '起的（' + esc(String(w.name || '')) + '）</span>');
      const jid = cvJobOfDirJob(w.job);
      if (jid) {
        bits.push('<a href="javascript:void(0)" data-trace-jump="' + esc(jid) + '"'
          + ' style="color:var(--run)">跳到那条片（' + esc(jid.slice(0, 8)) + '）</a>');
      } else {
        bits.push('<span style="color:var(--fg3)">它也不在任务列表里</span>');
      }
    }
    return bits.join('　· ');
  }

  // P139：点「哪一趟？」→ 问服务端"这条账对得上哪个产出目录"。
  // 只读目录名与 final/ 的文件名，不动账；再点一次收起。
  async function cvAnonTrace(i, el) {
    const a = cvAnonDoc();
    if (!a) return;
    const x = (a.rows || [])[i];
    if (!x) return;
    const list = $('codevCostAnonList');
    const box = list ? list.querySelector('[data-anon-why="' + i + '"]') : null;
    if (!box) return;
    if (box.dataset.open === '1') {
      box.style.display = 'none';
      box.dataset.open = '0';
      if (el) el.textContent = '哪一趟？';
      return;
    }
    box.style.display = '';
    box.dataset.open = '1';
    if (el) el.textContent = '收起';
    box.textContent = '正在对盘上的产出目录…';
    try {
      const d = await jget('/api/lanes/codev-cost/where?bucket=' + encodeURIComponent(x.bucket || '')
        + '&at=' + encodeURIComponent(x.at || '')
        + '&job=' + encodeURIComponent(x.job || '')
        // P140：宽窗由页面显式给 7 天。真机 190 个产出目录里最近一趟也常在 6 小时外，
        // 后端默认的 6 小时等于没有第二层，页面上看到的永远是"对不上"。
        + '&wide=' + cvWideSec());
      box.style.color = '';
      box.innerHTML = cvTraceHtml(d);
      // P142：这一档的代价记一笔（扫了多少目录、多少毫秒）。用在档位行旁边：
      // 换档之前先看见"换成 7 天要扫多少"，而不是换完等半秒才发现慢。
      cvWideCostNote(d);
      if (d && d.hit === 'none') box.style.color = 'var(--warn)';
      box.querySelectorAll('[data-trace-jump]').forEach(function (a2) {
        a2.onclick = function () { cvAnonJump(a2.dataset.traceJump); return false; };
      });
      box.title = '扫了 ' + Number((d && d.scanned) || 0) + ' 个产出目录，时间窗口 ±'
        + Math.round(Number((d && d.window) || 300) / 60) + ' 分钟'
        + (d && d.hit === 'none' && d.wide
          ? '；近处没有时再看 ' + Math.round(Number(d.wide) / 3600) + ' 小时内的最近一趟' : '')
        + '；只读目录名，不写盘';
    } catch (e) {
      box.textContent = '查不成：' + String((e && e.message) || e || '');
    }
  }

  // 没勾任何一条时，两颗按钮就是"全部"——那正是最常见的用法（这套账整本是垃圾）。
  function cvAnonBar() {
    const bar = $('codevCostAnonBar');
    const list = $('codevCostAnonList');
    const a = cvAnonDoc();
    if (!bar || !list || !a) return;
    bar.style.display = '';
    const n = cvAnonPick.size;
    const rows = a.rows || [];
    bar.innerHTML = '<a href="javascript:void(0)" class="pv-seek" data-anon-all="1">全选</a>'
      + '<a href="javascript:void(0)" class="pv-seek" data-anon-drop="1" style="margin-left:8px">'
      + (n ? '剔掉选中（' + n + ' 条）' : '全部剔掉（' + rows.length + ' 条）') + '</a>'
      + '<a href="javascript:void(0)" class="pv-seek" data-anon-absorb="1" style="margin-left:8px">'
      + (n ? '并入真账（' + n + ' 条）' : '全部并入真账（' + rows.length + ' 条）') + '</a>'
      + '<span style="margin-left:8px;font-size:12px;color:var(--fg2)">'
      + '并入后各桶照旧只留最近 10 条</span>';
    const all = bar.querySelector('[data-anon-all]');
    if (all) all.onclick = function () {
      if (cvAnonPick.size >= rows.length) cvAnonPick.clear();
      else rows.forEach(function (x) { cvAnonPick.add(cvAnonKey(x)); });
      cvAnonRender();
    };
    const dr = bar.querySelector('[data-anon-drop]');
    if (dr) dr.onclick = function () { cvAnonDrop(dr); };
    const ab = bar.querySelector('[data-anon-absorb]');
    if (ab) ab.onclick = function () { cvAnonAbsorb(ab); };
  }

  let cvAnonStage = 0;         // 0 = 还没问；1 = 已看过"要剔几条"，下一次点就是真剔
  function cvAnonPicks() {
    const a = cvAnonDoc();
    if (!a) return { picks: [], whole: false, rows: [] };
    const rows = a.rows || [];
    const picked = rows.filter(function (x) { return cvAnonPick.has(cvAnonKey(x)); });
    const whole = !picked.length;
    const use = whole ? rows : picked;
    return {
      whole: whole, rows: rows,
      picks: use.map(function (x) { return { bucket: x.bucket, at: x.at, job: x.job }; }),
    };
  }

  async function cvAnonDrop(el) {
    const tip = $('codevCostAnonTip');
    const p = cvAnonPicks();
    if (!p.picks.length) {
      if (tip) { tip.style.display = ''; tip.textContent = '离线账是空的，没什么可剔'; }
      return;
    }
    const confirm = cvAnonStage >= 1;
    const label = p.whole ? '全部剔掉（' + p.rows.length + ' 条）' : '剔掉选中（' + cvAnonPick.size + ' 条）';
    if (el) el.textContent = confirm ? '正在剔…' : '看一眼要剔哪几条…';
    try {
      const r = await fetch('/api/lanes/codev-cost/drop', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ picks: p.picks, confirm: confirm, src: 'test' }),
      });
      const d = await r.json().catch(function () { return {}; });
      if (!r.ok || !d || !d.ok) throw new Error((d && d.error) || ('HTTP ' + r.status));
      if (!confirm) {
        cvAnonStage = 1;
        if (tip) {
          tip.style.display = '';
          tip.textContent = '将要剔 ' + Number(d.drop_n || 0) + ' 条'
            + (d.miss && d.miss.length ? '（另有 ' + d.miss.length + ' 条在离线账里找不到）' : '')
            + '，离线账剩：' + cvAnonBucketsTxt(d.buckets_after)
            + '　· 再点一下「确认剔掉」才动盘';
        }
        if (el) el.textContent = '确认剔掉 ' + Number(d.drop_n || 0) + ' 条';
        return;
      }
      cvAnonStage = 0;
      cvAnonPick.clear();
      if (tip) {
        tip.style.display = '';
        tip.textContent = '已剔 ' + Number(d.drop_n || 0) + ' 条（备份 ' + (d.backup || '无')
          + '）；离线账剩：' + cvAnonBucketsTxt(d.buckets_after);
      }
      await loadCodevCost();
    } catch (e) {
      cvAnonStage = 0;
      if (tip) { tip.style.display = ''; tip.textContent = '剔离线账没成：' + String((e && e.message) || e || ''); }
      if (el) el.textContent = label;
    }
  }

  // P139：并账前后各有一份中位数，把变化说成一句人话。只挑"并完之后条数真的变了"的桶，
  // 不然每桶都报一遍就成了一张表——人此刻只需要知道"这一档一般会变成多少"。
  function cvAnonMedianTxt(before, after) {
    const b = before || {}, a = after || {};
    const ks = Object.keys(a);
    const bits = [];
    const one = (k) => {
      const x = a[k] || {}, y = b[k] || {};
      if (x.sec == null) return '';
      const nx = Number(x.n || 0), ny = Number(y.n || 0);
      if (nx === ny && y.sec != null) return '';       // 条数没变，中位数也不会变
      const f = (v) => (v == null ? '没数' : Math.round(Number(v)) + ' 秒');
      const pf = (v) => (v == null ? '没数' : (Number(v) < 1 ? '不到 0.01 MB' : Number(v).toFixed(2) + ' MB'));
      if (y.sec == null) return k + '：' + '并完才有数（' + nx + ' 条）→ ' + f(x.sec) + ' / ' + pf(x.mb);
      return k + '：' + f(y.sec) + ' → ' + f(x.sec) + '（' + ny + ' 条 → ' + nx + ' 条）';
    };
    // 只报"中等偏上"的两条：并八条时八行都一样，人只会跳过这一整句
    const picked = ks.filter((k) => one(k)).slice(0, 2);
    picked.forEach((k) => { const t = one(k); if (t) bits.push(t); });
    if (!bits.length) return '';
    return '这一档一般：' + bits.join('；') + (ks.length > picked.length ? ' 等' : '');
  }

  let cvAnonAbsorbStage = 0;
  async function cvAnonAbsorb(el) {
    const tip = $('codevCostAnonTip');
    const p = cvAnonPicks();
    if (!p.picks.length) {
      if (tip) { tip.style.display = ''; tip.textContent = '离线账是空的，没什么可并'; }
      return;
    }
    const confirm = cvAnonAbsorbStage >= 1;
    const label = p.whole ? '全部并入真账（' + p.rows.length + ' 条）' : '并入真账（' + cvAnonPick.size + ' 条）';
    if (el) el.textContent = confirm ? '正在并…' : '看一眼要并几条…';
    try {
      const r = await fetch('/api/lanes/codev-cost/absorb', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ picks: p.picks, confirm: confirm }),
      });
      const d = await r.json().catch(function () { return {}; });
      if (!r.ok || !d || !d.ok) throw new Error((d && d.error) || ('HTTP ' + r.status));
      if (!confirm) {
        cvAnonAbsorbStage = 1;
        // P139：并之前/之后各有一份中位数。并的是"当初没记工作号"的账，里面既可能
        // 有一条像样的正片，也可能是一条 2 KB 空壳——"这一档一般"会怎么变，
        // 是这件事最该先说清的一句（比"挤掉几条"重要）。
        const _chg = cvAnonMedianTxt(d.median_before, d.median_after);
        if (tip) {
          tip.style.display = '';
          tip.textContent = '将要并 ' + Number(d.move_n || 0) + ' 条进真账'
            + (Number(d.skip_n || 0) ? '（' + Number(d.skip_n) + ' 条真账里已经有了，跳过）' : '')
            + (d.miss && d.miss.length ? '（另有 ' + d.miss.length + ' 条找不到）' : '')
            + (Number(d.squeezed_n || 0) ? '；各桶只留 10 条，会挤掉 ' + Number(d.squeezed_n) + ' 条旧的' : '')
            + '，并完各桶：' + cvAnonBucketsTxt(d.buckets_after)
            + (_chg ? '　· ' + _chg : '')
            + '　· 再点一下「确认并进来」才动盘';
        }
        if (el) el.textContent = '确认并 ' + Number(d.move_n || 0) + ' 条';
        return;
      }
      cvAnonAbsorbStage = 0;
      cvAnonPick.clear();
      if (tip) {
        tip.style.display = '';
        tip.textContent = '已并 ' + Number(d.move_n || 0) + ' 条（真账备份 ' + (d.backup || '无')
          + ' · 离线账备份 ' + (d.backup_test || '无') + '）；真账各桶：'
          + cvAnonBucketsTxt(d.buckets_after);
      }
      await loadCodevCost();
    } catch (e) {
      cvAnonAbsorbStage = 0;
      if (tip) { tip.style.display = ''; tip.textContent = '并账没成：' + String((e && e.message) || e || ''); }
      if (el) el.textContent = label;
    }
  }

  // P139：语音引擎的探活账。这台机器对引擎是"时通时不通"，回执里只说"再点一次"
  // 等于让人盲试；把最近几十次的通断摆出来，才看得出是"每次隔一会儿就好"还是"这段全断"。
  let cvProbeOpen = false;
  async function cvProbeMount() {
    const box = $('codevCostHint');
    if (!box || !box.parentNode) return;
    let d = null;
    try { d = await jget('/api/lanes/voice-probe'); } catch (e) { d = null; }
    const has = !!(d && d.has && Number(d.n) > 0);
    let btn = $('codevProbeBtn');
    let list = $('codevProbeList');
    if (!btn) {
      btn = document.createElement('a');
      btn.id = 'codevProbeBtn';
      btn.href = 'javascript:void(0)';
      btn.className = 'pv-seek';
      btn.style.marginLeft = '8px';
      btn.onclick = function () { cvProbeOpen = !cvProbeOpen; cvProbeRender(); };
    }
    const anchor = $('codevCostWinBar') || $('codevCostAnonBar') || box;
    if (!btn.parentNode) anchor.parentNode.insertBefore(btn, anchor.nextSibling);
    if (!list) {
      list = document.createElement('div');
      list.id = 'codevProbeList';
      list.style.cssText = 'display:none;margin-top:6px;max-height:140px;overflow:auto;'
        + 'min-width:340px;border:1px solid var(--line);border-radius:6px;padding:6px 8px;font-size:12px';
      if (btn.parentNode) btn.parentNode.insertBefore(list, btn.nextSibling);
    }
    S.voiceProbe = has ? d : null;
    btn.style.display = has ? '' : 'none';
    if (!has) {
      if (list) list.style.display = 'none';
      return;
    }
    cvProbeRender();
  }

  // P143：这本账落盘。原来只活在内存里，刷新一次"上次没成"就没了——而"上次为什么
  // 没成"恰恰是第二天进来第一个要问的。按 id 存，最多留 20 条（多了没人看，也会
  // 把本地存储塞满）；时间是失败那一刻的本地时分。
  const VOXFAIL_KEY = 'lanes.codev.voxfail';
  const VOXFAIL_KEEP = 20;
  function voxFailLoad() {
    if (S.voxFail) return S.voxFail;
    let m = {};
    try {
      const raw = localStorage.getItem(VOXFAIL_KEY) || '';
      const d = JSON.parse(raw || '{}');
      if (d && typeof d === 'object' && !Array.isArray(d)) m = d;
    } catch (e) { m = {}; }
    S.voxFail = m;
    return m;
  }
  function voxFailSave() {
    try {
      const m = S.voxFail || {};
      const ks = Object.keys(m).sort(function (a, b) {
        return String((m[b] || {}).at || '').localeCompare(String((m[a] || {}).at || ''));
      }).slice(0, VOXFAIL_KEEP);
      const out = {};
      ks.forEach(function (k) { out[k] = m[k]; });
      S.voxFail = out;
      localStorage.setItem(VOXFAIL_KEY, JSON.stringify(out));
    } catch (e) { /* 私窗口存不了，就只在本页有效 */ }
  }
  function voxFailNow() {
    const d = new Date();
    const p = function (n) { return (n < 10 ? '0' : '') + n; };
    return p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
  }
  // 删那一条：全 id 与短 id 都可能被记过一次，一起清——否则"通了"之后换个入口点开
  // 又冒出来一条旧的。
  function voxFailDrop(jid) {
    const m = S.voxFail || {};
    const id = String(jid || '');
    let hit = false;
    Object.keys(m).forEach(function (k) {
      if (k === id || (id && (k.indexOf(id) === 0 || id.indexOf(k) === 0))) {
        delete m[k];
        hit = true;
      }
    });
    if (hit) voxFailSave();
    return hit;
  }
  // P144：这本账原来只露"最近那一条"，其余十几条藏在 localStorage 里，人根本不知道
  // 它们存在（也就无从判断"是不是每次都断在同一段"）。给一个能展开的出口：按时刻
  // 倒序列出来，每条后跟一颗「撤掉」——撤是"我知道这条不用再看了"，不是改片子。
  function voxFailList() {
    const m = voxFailLoad();
    return Object.keys(m).map(function (k) {
      const one = m[k] || {};
      return { key: k, at: String(one.at || ''), bad: String(one.bad || ''),
               verdict: String(one.verdict || ''), advice: String(one.advice || '') };
    }).sort(function (a, b) { return String(b.at).localeCompare(String(a.at)); });
  }
  function voxFailDropOne(key) {
    const m = S.voxFail || {};
    const k = String(key || '');
    if (!k || !(k in m)) return false;
    delete m[k];
    voxFailSave();
    return true;
  }
  let voxFailOpen = false;
  function voxFailBoxMount() {
    const card = $('detailCard');
    const body = $('detailBody');
    if (!card || !body || !body.parentNode) return null;
    let box = $('voxFailBox');
    if (!box) {
      box = document.createElement('div');
      box.id = 'voxFailBox';
      box.style.cssText = 'margin:8px 0;padding:8px 10px;border-left:2px solid var(--line2);'
        + 'font-size:12px;color:var(--fg3);line-height:1.7';
      body.parentNode.insertBefore(box, body);
    }
    return box;
  }
  // 重绘（不动开关）：撤掉一条之后要停在"展开"上，不能一撤就把整层收起来
  function cvVoiceFailDraw(jid) {
    const box = voxFailBoxMount();
    if (!box) return false;
    const rows = voxFailList();
    box.hidden = false;
    box.innerHTML = '<div style="color:var(--fg2);margin-bottom:2px">这本账里记着 '
      + rows.length + ' 条（最多留 ' + VOXFAIL_KEEP + ' 条，成功一次就自动清掉那一条）：</div>'
      + (rows.length ? rows.map(function (x) {
        return '<div style="margin-top:2px">'
          + '<span style="color:var(--fg2)">' + esc(x.key) + '</span>'
          + (x.at ? '　' + esc(x.at) : '')
          + '　' + esc(x.bad || '（没记原因）')
          + '　<a href="javascript:void(0)" data-voxdrop="' + esc(x.key) + '"'
          + ' style="color:var(--fg3);text-decoration:underline dotted">撤掉</a></div>';
      }).join('') : '<div style="color:var(--fg4)">已经清空了。</div>')
      + '<div style="margin-top:4px;color:var(--fg4)">撤掉只是让这一条不再挂在那条任务上，'
      + '不动片子、不动产出目录。</div>';
    box.querySelectorAll('[data-voxdrop]').forEach(function (a) {
      a.onclick = function () {
        const k = String(a.dataset.voxdrop || '');
        if (voxFailDropOne(k)) cvVoiceFailDraw(jid);
        return false;
      };
    });
    return true;
  }
  function cvVoiceFailMore(jid) {
    voxFailOpen = !voxFailOpen;
    const box = voxFailBoxMount();
    if (!box) return false;
    if (!voxFailOpen) { box.innerHTML = ''; box.hidden = true; return false; }
    return cvVoiceFailDraw(jid);
  }

  // P142：旁白那一格后面补一行"上次重合成没成"（C7）。原来失败结论只活在那一次
  // 的顶部提示条里，人点开别的东西、或者过一会儿再翻这条任务，就再也看不见
  // "是网络不通还是音色不对"——下次照样会先在音色那一格乱改。
  // 来源两处：这一次会话里点过「只重合成旁白」并失败的（S.voxFail），以及
  // 探活账里最近一次的结论（S.voiceProbe），后者的措辞是服务端算好的。
  function cvVoiceFailNote(jid) {
    const m = voxFailLoad();
    const id = String(jid || '');
    if (id && m[id]) return m[id];
    // 列表给的是短 id（前 8 位）、详情给的是全 id：两边得对得上，否则"上次没成"
    // 只在列表点进来那一次看得见，刷新后再点开就没了。
    const ks = Object.keys(m);
    for (let i = 0; i < ks.length; i++) {
      const k = ks[i];
      if (k && id && (k.indexOf(id) === 0 || id.indexOf(k) === 0)) return m[k];
    }
    const pb = S.voiceProbe;
    if (pb && pb.n && Number(pb.bad_n) > 0 && !(pb.last && pb.last.ok) && pb.verdict) {
      return { at: '', verdict: String(pb.verdict || ''), advice: String(pb.advice || ''),
               bad: '最近这几次探活没通' };
    }
    return null;
  }
  function cvVoiceFailRow(d) {
    const jid = String((d && ((d.job || {}).id)) || S.jid || '');
    const one = cvVoiceFailNote(jid);
    if (!one) return '';
    const cols = 'color:var(--err)';
    // P144：这本账里可能记着好几条（同上一条片子、同一次断线）。挂一颗"账里还有 N 条"，
    // 点了在详情顶上摊开——人才能看出"是不是每次都断在同一段"。
    const nAll = voxFailList().length;
    const more = (nAll > 1)
      ? '<a href="javascript:void(0)" onclick="LanesUI.cvVoiceFailMore(&quot;' + esc(jid)
        + '&quot;);return false" style="margin-left:10px;color:var(--fg3)">账里还有 '
        + nAll + ' 条</a>'
      : '';
    // P143：这一行后面挂一颗「再探一次」。探活在 GET 里只读账（不现探，现探要三秒），
    // 人此刻要的是"现在到底通没通"，所以这条走到现探的 POST 上；通了就把这行删掉。
    return '<span class="k">上次没成</span><span style="' + cols + '">'
      + esc(String(one.bad || '语音引擎没通'))
      + (one.verdict ? '　· 结论：' + esc(String(one.verdict)) : '')
      + (one.advice ? '　· 怎么办：' + esc(String(one.advice)) : '')
      + '</span>'
      + (jid
        ? '<a href="javascript:void(0)" onclick="LanesUI.cvVoiceProbeNow(' + "'"
          + esc(jid) + "'" + ');return false" style="margin-left:10px;color:var(--run)">再探一次</a>'
        : '')
      + more
      + (one.at ? '<span style="color:var(--fg3);margin-left:8px">' + esc(String(one.at)) + '</span>' : '');
  }
  // P143：详情里那颗「再探一次」。现探一次（服务端三秒超时），通了就把这一行删掉，
  // 没通就把这一次的结论换上去——不是再攒一条历史，人看的是"刚才这一把"。
  let cvVoiceProbing = false;
  async function cvVoiceProbeNow(jid) {
    const id = String(jid || S.jid || '');
    if (cvVoiceProbing) return;
    cvVoiceProbing = true;
    try { setTip('正在探一次语音引擎（最多三秒）…', 'var(--fg2)'); } catch (e) { /* 顶部条不在 */ }
    let d = null;
    try {
      d = await jpost('/api/lanes/voice-probe', {});
    } catch (e) {
      cvVoiceProbing = false;
      const m = String((e && e.message) || e || '探不动');
      try { setTip('探不动：' + m, 'var(--bad)'); } catch (e2) { /* 同上 */ }
      try { jobNote('探不动：' + m, 'bad'); } catch (e2) { /* 同上 */ }
      return;
    }
    cvVoiceProbing = false;
    if (d && d.has) {
      S.voiceProbe = d;
      try { cvProbeRender(); } catch (e) { /* 探活那块没挂上 */ }
    }
    const pr = (d && d.probe) || {};
    const okNow = !!pr.ok;
    if (okNow) {
      voxFailDrop(id);
      const line = '探通了：这台机器现在连得上语音引擎（' + Number(pr.ms || 0) + 'ms）'
        + '　· 那行「上次没成」已经撤掉，可以点「只重合成旁白」了';
      try { setTip(line, 'var(--ok)'); } catch (e) { /* 顶部条不在 */ }
      try { jobNote(line); } catch (e) { /* 同上 */ }
    } else {
      if (!S.voxFail) voxFailLoad();
      const why = String(pr.why || pr.stage || '');
      S.voxFail[id] = {
        at: voxFailNow(),
        bad: '语音引擎还是没通',
        verdict: why ? ('断在 ' + String(pr.stage || '?') + ' 段：' + why.slice(0, 90)) : '',
        advice: String((d && d.advice) || ''),
      };
      voxFailSave();
      const line = '还是没通（' + Number(pr.ms || 0) + 'ms，断在 '
        + String(pr.stage || '?') + ' 段）' + (why ? '：' + why.slice(0, 80) : '');
      try { setTip(line, 'var(--bad)'); } catch (e) { /* 顶部条不在 */ }
      try { jobNote(line, 'bad'); } catch (e) { /* 同上 */ }
    }
    if (id) { try { await openDetail(id, true); } catch (e) { /* 详情打不开也不影响回执已给出 */ } }
  }

  function cvProbeRender() {
    const btn = $('codevProbeBtn');
    const list = $('codevProbeList');
    const d = S.voiceProbe;
    if (!btn || !list || !d) return;
    const stg = Object.keys(d.stages || {});
    const stgTxt = stg.length ? '（' + stg.map(function (k) {
      return k + ' 段 ' + d.stages[k] + ' 次';
    }).join(' / ') + '）' : '';
    // P140：最近一次是通的，就别再用"最近 N 次里 M 次不通"当标题——那句话说的
    // 是历史，人此刻要知道的是"现在能不能交"。
    const lastOk = !!(d.last && d.last.ok);
    btn.textContent = (lastOk
      ? ('语音引擎：最近一次通了（' + Number(d.n) + ' 次里 ' + Number(d.bad_n) + ' 次不通）' + stgTxt)
      : ('语音引擎：最近 ' + Number(d.n) + ' 次探活里 ' + Number(d.bad_n) + ' 次不通' + stgTxt))
      + (cvProbeOpen ? '，收起' : '，点开看');
    // P140：段位是黑话（`tls` 段 / `tcp` 段）——一句话结论 + 下一步由服务端算好，
    // 这里只负责上色与排版：能交是绿、要小心是琥珀、交不了是红。
    const tone = String(d.tone || 'none');
    const col = tone === 'ok' ? 'var(--ok)' : (tone === 'bad' ? 'var(--err)' : 'var(--warn)');
    const head = (d.verdict ? ('<div style="padding:2px 0 3px;color:' + col + '">'
      + esc(String(d.verdict)) + '</div>') : '')
      + (d.advice ? ('<div style="padding:0 0 5px;color:var(--fg2)">' + esc(String(d.advice))
        + '</div>') : '');
    if (!cvProbeOpen) { list.style.display = 'none'; return; }
    list.style.display = '';
    list.innerHTML = head + ((d.recent || []).slice().reverse().slice(0, 12).map(function (x) {
      return '<div style="padding:2px 0;color:' + (x.ok ? 'var(--fg2)' : 'var(--err)') + '">'
        + esc(String(x.at || '').slice(5, 19)) + ' · ' + (x.ok ? '通' : '不通')
        + ' · ' + esc(String(x.stage || '')) + ' 段 · ' + Number(x.ms || 0) + 'ms'
        + (x.why ? '　<span style="color:var(--fg3)">' + esc(String(x.why).slice(0, 46)) + '</span>' : '')
        + '</div>';
    }).join('') || '<div style="color:var(--fg3)">账里还没有记录</div>');
  }


  // 裁一块看清晰度（P124，P125 加"自己拉框"）：和 4K 是一对。后端只裁不放大——
  // 插值放大的图和原片一样糊，看着还挺大，等于把"到底细不细"这个问题盖住。
  // 所以在页面上原样显示，旁边写清"这块在成片里占多少像素"，由人自己判。
  //
  // P125 补的是"框不对就没法比"：默认框只落在画面中上部，想看角上的字就没招。
  // 现在给整帧图，点哪儿框挪到哪儿；框大小用两档按钮调；框与时间点记住上次，
  // 便于同一位置反复比 4K 与 1080——这两件事都要"同一块"，靠每次重新猜四个小数做不到。
  const CV_ZOOM_KEY = 'lanes.codev.zoom';
  const CV_ZOOM_BOX = [0.30, 0.36, 0.40, 0.26];
  const cvZoom = { box: CV_ZOOM_BOX.slice(), t: null, jid: '' };

  function cvZoomLoad() {
    try {
      const d = JSON.parse(localStorage.getItem(CV_ZOOM_KEY) || '{}');
      if (d && Array.isArray(d.box) && d.box.length === 4) {
        const b = d.box.map((x) => Number(x));
        if (b.every((x) => x >= 0 && x <= 1) && b[2] >= 0.05 && b[3] >= 0.05
            && b[0] + b[2] <= 1 && b[1] + b[3] <= 1) cvZoom.box = b;
      }
      if (d && d.t !== null && d.t !== undefined && d.t !== '') {
        const t = Number(d.t);
        if (t >= 0) cvZoom.t = t;
      }
    } catch (e) { /* 隐私模式读不了就当没记住 */ }
  }

  function cvZoomSave() {
    try {
      localStorage.setItem(CV_ZOOM_KEY, JSON.stringify({ box: cvZoom.box, t: cvZoom.t }));
    } catch (e) { /* 存不了不影响这一次裁 */ }
  }

  // 把框的示意画在整帧图上：不画的话，"框在哪"只能靠 hint 里四个小数去想。
  function cvZoomRect() {
    const r = $('zoomRect');
    if (!r) return;
    r.style.left = (cvZoom.box[0] * 100).toFixed(2) + '%';
    r.style.top = (cvZoom.box[1] * 100).toFixed(2) + '%';
    r.style.width = (cvZoom.box[2] * 100).toFixed(2) + '%';
    r.style.height = (cvZoom.box[3] * 100).toFixed(2) + '%';
    const lbl = $('zoomBoxLbl');
    if (lbl) {
      lbl.textContent = '框 ' + cvZoom.box.map((x) => (x * 100).toFixed(0) + '%').join(' / ')
        + (cvZoom.t === null ? ' · 时间点按片长 55%' : (' · 第 ' + cvZoom.t + ' 秒'));
    }
  }

  // 点整帧挪框中心：保持宽高不变，只挪位置——宽高是"看多大一块"的口径，
  // 位置是"看哪儿"，两者混在一起调会让人每次都得重设一遍。
  function cvZoomPick(ev) {
    const im = $('zoomFrame');
    if (!im) return;
    const b = im.getBoundingClientRect();
    if (!b.width || !b.height) return;
    const cx = (ev.clientX - b.left) / b.width;
    const cy = (ev.clientY - b.top) / b.height;
    const w = cvZoom.box[2], h = cvZoom.box[3];
    cvZoom.box[0] = Math.min(1 - w, Math.max(0, cx - w / 2));
    cvZoom.box[1] = Math.min(1 - h, Math.max(0, cy - h / 2));
    cvZoomRect();
    // P125 真机撞出来的：框挪完不存的话，"记住上次"只在"再裁一次"之后才生效。
    // 人拉好框、看一眼就走，下次回来框还在默认位置——那就不叫记住了。
    cvZoomSave();
  }

  // 框大一档 / 小一档：宽按 1.25 倍步进、高按同一比例跟着走，
  // 免得改完宽高比之后同一块字看着变形。
  function cvZoomStep(dir) {
    const k = dir > 0 ? 1.25 : 0.8;
    const w = Math.min(0.9, Math.max(0.08, cvZoom.box[2] * k));
    const h = Math.min(0.9, Math.max(0.08, cvZoom.box[3] * k));
    const cx = cvZoom.box[0] + cvZoom.box[2] / 2;
    const cy = cvZoom.box[1] + cvZoom.box[3] / 2;
    cvZoom.box = [Math.min(1 - w, Math.max(0, cx - w / 2)),
                  Math.min(1 - h, Math.max(0, cy - h / 2)),
                  Number(w.toFixed(3)), Number(h.toFixed(3))];
    cvZoomRect();
    cvZoomSave();     // 同 cvZoomPick：改了框就要记，不然下次回来还是旧的
  }

  async function zoomShot(jid, btn) {
    if (!jid) return;
    const box = $('zoomBox');
    const msg = $('expMsg');
    if (btn) btn.disabled = true;
    if (msg) msg.textContent = '正在抽一帧裁一块…';
    const body = { box: cvZoom.box.map((x) => Number(Number(x).toFixed(3))) };
    if (cvZoom.t !== null && cvZoom.jid === jid) body.t = cvZoom.t;
    try {
      const r = await fetch('/api/job/' + encodeURIComponent(jid) + '/codev/zoom', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok || d.error) throw new Error(d.error || ('HTTP ' + r.status));
      cvZoom.jid = jid;
      cvZoom.t = Number(d.t);
      if (Array.isArray(d.box) && d.box.length === 4) cvZoom.box = d.box.map(Number);
      cvZoomSave();
      if (box) {
        box.hidden = false;
        const wh = (d.size || [0, 0]);
        const fw = (d.from || [0, 0]);
        // 整帧 + 框示意：左图点哪儿框挪哪儿。整帧按宽度 260 显示——
        // 4K 帧直接铺开会把版面撑爆，缩略图只用来定位，判清晰度看右边那块原像素。
        box.innerHTML = (d.frame_url
          ? ('<div id="zoomWrap" onclick="LanesUI.zoomPick(event)"'
             + ' style="position:relative;display:inline-block;width:260px;cursor:crosshair"'
             + ' title="点一下把框挪到这儿"><img id="zoomFrame" src="' + esc(d.frame_url)
             + '" alt="整帧" style="display:block;width:100%;border-radius:8px;'
             + 'border:1px solid #2b3340"><div id="zoomRect" style="position:absolute;'
             + 'border:1px solid #c9a227;background:rgba(201,162,39,.14);pointer-events:none;'
             + 'box-sizing:border-box"></div></div>')
          : '')
          + '<img src="' + esc(d.url) + '" alt="裁块"'
          + ' style="max-width:100%;image-rendering:pixelated;border-radius:8px;'
          + 'border:1px solid #2b3340;background:#000;margin-left:14px;vertical-align:top">'
          + '<div class="hint" style="margin-top:6px"><span id="zoomBoxLbl"></span>'
          + ' · 这块 ' + wh[0] + '×' + wh[1] + ' 像素，来自 ' + fw[0] + '×' + fw[1]
          + ' 的成片（没有放大）。'
          + (d.frame_url ? '点左边整帧可以把框挪过去；' : '')
          + '改完框再点一次「裁一块」。</div>'
          + '<div style="margin-top:6px"><button class="btn" type="button"'
          + ' onclick="LanesUI.zoomStep(-1)">框小一档</button> '
          + '<button class="btn" type="button" onclick="LanesUI.zoomStep(1)">框大一档</button>'
          + '</div>';
        cvZoomRect();
      }
      if (msg) {
        msg.textContent = '裁好了：' + (d.size || [0, 0]).join('×') + ' 原像素，来自 '
          + (d.from || [0, 0]).join('×') + '（' + d.mp4 + '）';
      }
    } catch (e) {
      if (msg) msg.textContent = '裁块失败：' + e.message;
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  // previewSec>0 = 只渲前几秒（P91）。表本身不改，截断在 C1 做：
  // 试片与整段共享同一张表，所以"我改完表先看 3 秒"看到的和整段是同一版式。
  async function submitCodev(previewSec) {
    const pv = Number(previewSec || 0) || 0;
    const raw = ($('codevEdit').value || '').trim();
    const msg = $('codevMsg');
    const btn = pv > 0 ? ($('codevPreviewBtn') || $('codevSubmitBtn')) : $('codevSubmitBtn');
    if (!raw) { msg.className = 'msg err'; msg.textContent = '先贴一张剪辑表（JSON）'; return; }
    // 前端只做"是不是 JSON 对象"这一道粗筛；字段级的对错交给 C1，
    // 它会把每一条 problem 原样写回来（后端才是唯一口径）。
    try {
      const probe = JSON.parse(raw);
      if (!probe || typeof probe !== 'object' || Array.isArray(probe)) {
        msg.className = 'msg err'; msg.textContent = '剪辑表顶层要是对象：{"shots":[…]}'; return;
      }
      if (!Array.isArray(probe.shots) || !probe.shots.length) {
        msg.className = 'msg err'; msg.textContent = '缺 shots：至少要一条镜头'; return;
      }
    } catch (e) {
      msg.className = 'msg err';
      msg.textContent = '不是合法 JSON：' + e.message;
      return;
    }
    const payload = {
      lane: 'codev',
      codev_edit: raw,
      aspect_ratio: (($('codevAr') || {}).value || '9:16'),
      codev_style: (($('codevStyle') || {}).value || 'signal'),
      codev_fps: Number((($('codevFps') || {}).value) || 30) || 30,
      codev_reuse: Number((($('codevReuse') || {}).value) || 1),
      codev_max_copy: Number((($('codevMaxCopy') || {}).value) || 6),
      // P90：配乐门。0 = 静音占位（对照实验要跑得起来，且报告里会写明 silence）。
      codev_music: Number((($('codevMusic') || {}).value) || 1),
      // P91：卡点强度（0–1）与试片秒数（0 = 整段）
      codev_music_intensity: Number((($('codevIntensity') || {}).value) || 0.6) || 0.6,
      // P120：铺底（pad / piano / pulse）。认不出的值一律当 pad——别把旧缓存里的空值
      // 当成"用户想要 pulse"，那会让人听出来"怎么突然没铺底了"。
      // P121：多一个 auto（按片型自动挑）。它不在"认不出"那一堆里：auto 是合法选择，
      // 只在真正拿到空值/陌生值时回退 pad。
      codev_music_bed: ((() => {
        const v = String((($('codevBed') || {}).value) || 'auto').trim().toLowerCase();
        return (v === 'piano' || v === 'pulse' || v === 'auto') ? v : 'pad';
      })()),
      codev_preview: pv,
      // P92：接触表当门（1 = 停在 contact.jpg 等确认）与它最多等多久（秒）
      codev_gate: Number((($('codevGate') || {}).value) || 0) || 0,
      codev_gate_wait: Number((($('codevGateWait') || {}).value) || 900) || 900,
      // P113：附表（历史判不了的点一览）最多画几行。以前只能在配置里改、还得重启，
      // 现在跟这条任务一起交上去——"这条我想一屏多看两行"是这一条的事，不是全局的事。
      codev_sheet_rows: Number((($('codevSheetRows') || {}).value) || 6) || 6,
      // P114：成片目标响度。注意这里不能写 `|| -15`——填 0 的语义是"不拉"，会被兜底吞掉。
      // 所以先判断"输入框在不在、值是不是空串"，空才用默认。
      codev_loud_target: (() => {
        const el = $('codevLoudTarget');
        if (!el || String(el.value).trim() === '') return -15;
        const v = Number(el.value);
        return Number.isFinite(v) ? v : -15;
      })(),
      // P116：条高口径。P117：多一档 auto（按画幅自己选），现在它是默认。
      // 只认这三个值：认不出来的（空、旧缓存、手改的）一律当 auto，别把没选当成"用户想要 side"。
      codev_hud_h_mode: ((() => {
        const v = String((($('codevHudMode') || {}).value) || 'auto').trim().toLowerCase();
        return (v === 'h' || v === 'side') ? v : 'auto';
      })()),
      // P123：音效开关与输出倍率。两个都是"只改成片长什么样"，认不出的值回默认：
      // 音效默认开（零素材、几毫秒生成），倍率默认 1（4K 要 4 倍时间，得人自己选）。
      codev_sfx: Number((($('codevSfx') || {}).value) || 1) ? 1 : 0,
      // P124：音效套子。auto = 后端按镜型投票；只认那四个值，陌生值也交给后端收口。
      codev_sfx_kit: String((($('codevSfxKit') || {}).value) || 'auto').trim().toLowerCase() || 'auto',
      codev_scale: Number((($('codevScale') || {}).value) || 1) === 2 ? 2 : 1,
      // P126：按镜 4K。留空 = 不给这个键（后端就按「清晰度」整片渲）；
      // 非空的写法后端认识 auto / 2,5,7 / 2-4，认不出的会退回整片并在账里说一句。
      codev_hi_shots: ((($('codevHiShots') || {}).value || '').trim() || undefined),
      // P129：4K 降噪开关。只认 light / off；别的值交给后端收口（后端默认 light）。
      codev_denoise: ((($('codevDenoise') || {}).value || '').trim().toLowerCase() || 'light'),
      // P133：上一版对照片留多久（off / 1h / manual）。只认这三个值，陌生的交给后端
      // 收口成 1h——这一格是"留删"的口径，填错不该挡住提交。
      codev_prev_keep: (() => {
        const v = String((($('codevPrevKeep') || {}).value) || '1h').trim().toLowerCase();
        return (v === 'off' || v === 'manual') ? v : '1h';
      })(),
      // P135：逐镜 SSIM 的预算（秒）。留空 / 0 一律当"不设上限"——后端把 0 读成
      // 不设预算，所以留空不会变成"一镜都不比"；只有真填了正数才掐。
      codev_ssim_budget_sec: (() => {
        const el = $('codevSsimBudget');
        if (!el || String(el.value).trim() === '') return 0;
        const v = Number(el.value);
        return Number.isFinite(v) && v > 0 ? v : 0;
      })(),
      // P123：按片选音色/语速。留空时给 undefined —— JSON.stringify 会把它整个丢掉，
      // 于是后端回落到全局默认，而不是收到一个空串把全局值覆盖成"空音色"。
      codev_voice_name: ((($('codevVoiceName') || {}).value || '').trim() || undefined),
      codev_voice_rate: ((($('codevVoiceRate') || {}).value || '').trim() || undefined),
    };
    const od = ($('codevOutDir') ? $('codevOutDir').value : '').trim().replace(/^"|"$/g, '');
    if (od) { payload.output_dir = od; payload.reuse = true; payload.resume = true; }
    btn.disabled = true;
    msg.className = 'msg';
    msg.textContent = pv > 0 ? ('提交试片（前 ' + pv + ' 秒）…') : '提交中…';
    try {
      const d = await postRun(payload);
      msg.className = 'msg ok';
      msg.textContent = '已提交 ' + d.id + (d.status === 'queued' ? '（排队中）' : '')
        + (pv > 0 ? ' · 试片 ' + pv + 's，只出 preview.mp4' : '') + receiptNote();
      try { localStorage.setItem('lanes.codev', raw); } catch (e) {}
      // P131：把这一次的预估记下来，下一次打开表单就能说"比上次多/少多少秒"。
      // 只记成功提交的那次——提交失败还写进去，等于让"上次"变成一个没发生过的版本。
      try {
        const _c = cvCostNow();
        if (_c) {
          localStorage.setItem(CV_LAST_KEY, JSON.stringify({
            dn: _c.dn, sec: Math.round(_c.sec * 10) / 10, mb: Math.round(_c.mb * 10) / 10,
            at: new Date().toISOString(),
          }));
        }
      } catch (e) {}
      S.jid = d.id; S.submitted = d.id; S.lane = 'codev';
      close();
      showProgress(true);
      poll();
      setTimeout(loadJobs, 800);
    } catch (e) {
      msg.className = 'msg err';
      msg.textContent = '提交失败：' + e.message;
    } finally {
      btn.disabled = false;
    }
  }

  // ── 读一遍并填单（P35）：只填表，不提交 ──────────────────
  // 机器给的是"切哪儿"，不是"替你决定"。所以：填进 textarea（还能改）、
  // 逐条列出被撤掉的刀和「可能切在句中」的刀，并明说没提交。
  function renderCutPlan(d) {
    const box = $('cutFillOut');
    if (!box) return;
    const cl = d.cutlist || {}, st = cl.stats || {}, rd = d.read || {};
    const bad = !d.ok;
    const rows = (cl.marks || []).map(c => `<tr>
        <td class="t">${Number(c.t).toFixed(2)}s</td>
        <td class="sid">${esc(c.kind || '—')}</td>
        <td class="n">${c.conf === 'high' ? '<span class="ok">high</span>'
          : '<span style="color:var(--warn,#e0a63a)">mid · 可能切在句中</span>'}</td>
        <td class="txt" style="font-size:12px">${esc(c.why || '')}</td>
      </tr>`).join('');
    const merged = (cl.merged || []).map(m => `<li>${Number(m.t).toFixed(2)}s —
        ${esc(m.reason || '')}（${esc(m.kind || '')}）</li>`).join('');
    const warns = (rd.warns || []).map(w => `<li>${esc(w)}</li>`).join('');
    box.innerHTML = `
      <div class="qc ${bad ? 'bad' : (st.mid_marks ? 'warn' : 'ok')}">
        <div class="qc-h">📝 剪辑单草案
          <span class="hint">机器按留白排的；还没提交，改完再点「开始剪」</span><span class="grow"></span>
          <span>${bad ? '没出单' : st.ranges + ' 段 / 共 ' + Number(st.sum_dur || 0).toFixed(2) + 's'}</span></div>
        ${bad ? `<div class="meta-row" style="color:var(--bad,#e5484d)">${esc(d.why || '没出单')}</div>` : `
        <div class="qc-grid">
          <div><span class="k">切点</span><b>${st.cuts_kept || 0}</b> / 提了 ${st.cuts_offered || 0}</div>
          <div><span class="k">撤掉的刀</span><b>${st.cuts_dropped || 0}</b><span class="k">（不足 ${st.min_shot_rule}s 的段）</span></div>
          <div><span class="k">最短 / 最长段</span><b>${Number(st.min_shot || 0).toFixed(2)}s</b> / ${Number(st.max_shot || 0).toFixed(2)}s</div>
          <div><span class="k">可能切在句中</span><b>${st.mid_marks || 0}</b> 刀</div>
          <div><span class="k">转录</span>${st.transcribed ? '有（' + (rd.sentences || 0) + ' 句 / ' + (rd.chars || 0) + ' 字）'
            : '<span class="bad">没有（切点只按留白挑）</span>'}</div>
          <div><span class="k">源目录</span>${(rd.zero_write || {}).ok
            ? '零写入 ' + esc((rd.zero_write || {}).before || '') : '<span class="bad">被改动了</span>'}</div>
        </div>
        <div class="meta-row" style="margin-top:6px">${esc(cl.note || '')}</div>
        ${merged ? `<div class="meta-row" style="margin-top:6px;color:var(--fg3)">撤掉的切点：</div>
          <ul class="qc-list" style="margin:2px 0 0 18px">${merged}</ul>` : ''}
        ${warns ? `<ul class="qc-list" style="margin:6px 0 0 18px">${warns}</ul>` : ''}
        <div class="meta-row" style="margin-top:8px;color:var(--fg3)">已填进上面的剪辑单，<b>没有提交任何任务</b>；要剪再点「开始剪」。</div>
        <div style="max-height:34vh;overflow:auto;margin-top:8px;border:1px solid var(--line);border-radius:8px">
          <table class="cues">
            <thead><tr><th style="width:80px">切点</th><th style="width:90px">依据</th><th style="width:150px">可信度</th><th>凭什么切这儿</th></tr></thead>
            <tbody>${rows || '<tr><td colspan="4" style="color:var(--fg3)">没有切点</td></tr>'}</tbody>
          </table>
        </div>`}
      </div>`;
    box.hidden = false;
  }

  async function cutFill() {
    const src = ($('cutSrc').value || '').trim().replace(/^"|"$/g, '');
    const msg = $('cutMsg');
    const btn = $('cutFillBtn');
    if (!src) { msg.className = 'msg err'; msg.textContent = '先填源片路径'; return; }
    if (!isVideoPath(src)) { msg.className = 'msg err'; msg.textContent = '看着不像视频文件'; return; }
    // P37：填单会覆盖剪辑框里已有的内容。你要是改过那张单，先问一声再覆盖——
    // 但不用 window.confirm（内置浏览器里原生弹窗会把整页卡住，实测）。
    const cur = ($('cutEdits').value || '').trim();
    const mine = (S.cutFilled || '').trim();
    if (cur && cur !== mine && !S.cutFillArmed) {
      S.cutFillArmed = true;
      btn.dataset.label = btn.textContent;
      btn.textContent = '⚠ 剪辑框里有内容，再点一次就覆盖';
      msg.className = 'msg'; msg.textContent = '机器会重排整张单、覆盖你改过的内容；不想覆盖就先点「开始剪」或清空剪辑框';
      clearTimeout(S.cutFillTimer);
      S.cutFillTimer = setTimeout(() => {
        S.cutFillArmed = false;
        btn.textContent = btn.dataset.label || '🔎 读一遍并填单（不提交）';
      }, 6000);
      return;
    }
    S.cutFillArmed = false;
    clearTimeout(S.cutFillTimer);
    if (btn.dataset.label) btn.textContent = btn.dataset.label;
    btn.disabled = true;
    const minShot = Math.max(0.2, Number(($('cutMinShot') || {}).value) || 1.0);
    msg.className = 'msg'; msg.textContent = '正在读源片（首次约 1–2 分钟，之后走缓存）…';
    try {
      const d = await jpost('/api/lanes/cut/plan', { src: src, min_shot: minShot });
      if (!d.ok) {
        renderCutPlan(d);
        msg.className = 'msg err';
        msg.textContent = '没出单：' + (d.why || '');
        return;
      }
      // 只填不改：机器出的单原样落进 textarea，用户想改就改
      $('cutEdits').value = (d.cutlist || {}).text || '';
      S.cutFilled = $('cutEdits').value;      // 记下"这是机器填的"，人改过之后就不再等于它
      // 9 段的单不能只露 4 行（否则用户以为只切了 4 段）
      const nLines = $('cutEdits').value.trim().split('\n').filter(Boolean).length;
      $('cutEdits').rows = Math.max(3, Math.min(15, nLines + 1));
      try {
        localStorage.setItem('lanes.cut', JSON.stringify({ cutSrc: src, cutEdits: $('cutEdits').value }));
      } catch (e) {}
      renderCutPlan(d);
      msg.className = 'msg ok';
      msg.textContent = (d.summary || '') + ' · 已填单，未提交';
    } catch (e) {
      msg.className = 'msg err';
      msg.textContent = '读源片失败：' + e.message;
    } finally {
      btn.disabled = false;
    }
  }

  // ── 提交：批量拆片（一行一条参考片）──────────────────
  async function submitReverseBatch() {
    const msg = $('revMsg');
    const btn = $('revBatchBtn');
    if (!LB) { msg.className = 'msg err'; msg.textContent = '批量脚本没加载（lanes_batch.js），请强刷页面'; return; }
    const srcs = LB.splitSrcBatch($('srcPath').value);
    // 去重前条数：同一片拆两次没意义，重复路径会合并，但回执要说清合并了几条
    const want = LB.countSrcEntries($('srcPath').value);
    if (!srcs.length) { msg.className = 'msg err'; msg.textContent = '先填参考片路径（一行一条）'; return; }
    const bad = srcs.filter(p => !isVideoPath(p));
    if (bad.length) {
      // 整批拒绝：避免"前两条进队列、第三条才报错"这种半截状态
      msg.className = 'msg err';
      msg.textContent = '有 ' + bad.length + ' 条不像视频文件：' + bad.slice(0, 2).join(' / ')
        + (bad.length > 2 ? ' …' : '');
      return;
    }
    btn.disabled = true;
    const results = [];
    for (let i = 0; i < srcs.length; i++) {
      msg.className = 'msg';
      msg.textContent = `提交中… ${i + 1}/${srcs.length}`;
      try {
        const d = await postRun(reversePayload(srcs[i], false));
        results.push({ id: d.id, status: d.status, queue_pos: d.queue_pos });
      } catch (e) {
        results.push({ error: e.message });
      }
    }
    const queued = results.filter(r => r.id && r.status === 'queued');
    if (queued.length) {
      await new Promise(res => setTimeout(res, 1200));
      for (const r of queued) {
        try {
          const d = await jget('/api/job/' + r.id);
          if (d && d.job) { r.queue_pos = d.job.queue_pos; r.status = d.job.status || r.status; }
        } catch (e) {}
      }
    }
    const failed = results.some(r => r.error);
    msg.className = failed ? 'msg err' : 'msg ok';
    msg.textContent = LB.summarizeBatch(results, { total: want });
    if (want > srcs.length) {
      msg.textContent += '；重复路径已合并 ' + (want - srcs.length) + ' 条';
    }
    try { localStorage.setItem('lanes.rev', JSON.stringify({ srcPath: srcs.join('\n') })); } catch (e) {}
    // 登记成本批（P9）：片名当行标题，重提时用同一份 payload
    startBatch('reverse', results, srcs.map(s => reversePayload(s)),
      srcs.map(s => (LP ? LP.headOf(s.replace(/\\/g, '/').split('/').pop(), 24) : s)));
    const first = results.find(r => r.id);
    if (first) {
      S.jid = first.id; S.submitted = first.id; S.lane = 'reverse';
      showProgress(true); poll();
    }
    setTimeout(loadJobs, 900);
    btn.disabled = false;
  }

  // ── 只读读一遍（P33）：转录 / 句级时间轴 / 静音段 / 建议切点 / 命令预览 ──────
  // 和「开始拆解」是两条路：这条不建任务、不进 pipeline、不碰源目录，
  // 只把源片读一遍，把 read.json 写到 out_dir。页面上每一行都能回溯到 read.json 的同名字段。
  let REVREAD = null;

  async function revReadEngine() {
    const el = $('revReadEngine');
    if (!el) return;
    try {
      const r = await fetch(API + '/api/lanes/reverse/read');
      const d = await r.json();
      el.textContent = d.text || '';
      el.style.color = d.ok ? '#8b98ab' : '#e0a63a';
      if (!d.ok && $('revReadBtn')) $('revReadBtn').title = d.text || '';
    } catch (e) {
      el.textContent = '引擎没查成：' + e.message;
      el.style.color = '#e06c75';
    }
  }

  async function revReadRun() {
    const msg = $('revReadMsg');
    const btn = $('revReadBtn');
    const src = (($('srcPath') || {}).value || '').trim().replace(/^"|"$/g, '').split(/[\r\n；;]/)[0].trim();
    if (!src) { msg.className = 'msg err'; msg.textContent = '先在上面填参考片路径'; return; }
    if (!isVideoPath(src)) { msg.className = 'msg err'; msg.textContent = '看着不像视频文件（要 .mp4 / .mov / .mkv …）'; return; }
    const outDir = (($('revReadDir') || {}).value || '').trim().replace(/^"|"$/g, '');
    const model = (($('revReadModel') || {}).value || 'small');
    btn.disabled = true;
    const t0 = Date.now();
    const tick = setInterval(() => {
      msg.className = 'msg';
      msg.textContent = '读片中… ' + Math.round((Date.now() - t0) / 1000) + 's'
        + '（转录在 CPU 上跑，small 约 1.2× 实时，别关页面）';
    }, 1000);
    msg.className = 'msg'; msg.textContent = '读片中…';
    try {
      const r = await fetch(API + '/api/lanes/reverse/read', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ src, out_dir: outDir, model }),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok || d.error || d.ok === false) throw new Error(d.error || d.note || ('HTTP ' + r.status));
      REVREAD = d;
      revReadRender(d);
      msg.className = 'msg ok';
      msg.textContent = `读完：${d.stats.sentences} 句 / ${d.stats.suggested_cuts} 条切点建议 / ${(d.elapsed_ms / 1000).toFixed(0)}s`;
      try { localStorage.setItem('lanes.revread', JSON.stringify({ out_dir: d.out_dir, src })); } catch (e) {}
    } catch (e) {
      msg.className = 'msg err';
      msg.textContent = '没读成：' + e.message;
    } finally {
      clearInterval(tick);
      btn.disabled = false;
    }
  }

  function revReadRender(d) {
    const box = $('revReadOut');
    if (!box) return;
    const st = d.stats || {};
    const eng = d.engine || {};
    // 引擎那行的括号在模板里拼太容易错位（少一个 } 就整页不渲染），先算成字符串
    const engLine = () => (eng.ok
      ? '（' + (Number(eng.elapsed_ms || 0) / 1000).toFixed(0) + 's）'
      : '，没引擎');
    const zw = d.zero_write || {};
    const dur = Number(st.dur) || 1;
    const pct = (x) => Math.max(0, Math.min(100, 100 * Number(x || 0) / dur));
    const segs = d.sentences || [];
    const sils = (d.silences || []).filter(s => !s.edge);
    const sug = d.suggestions || [];
    const warnings = (d.warns || []).map(w => `<div style="color:#e0a63a">⚠ ${esc(w)}</div>`).join('');

    const segRows = segs.map(s => `<tr>
      <td style="color:var(--fg3);width:26px;padding:2px 4px 2px 0">${s.i + 1}</td>
      <td style="color:#8b98ab;width:88px;font-variant-numeric:tabular-nums;padding:2px 4px">${Number(s.start).toFixed(2)}–${Number(s.end).toFixed(2)}</td>
      <td style="padding:2px 4px">${esc(s.text)}</td>
      <td style="color:var(--fg3);width:40px;text-align:right;padding:2px 4px">${s.chars} 字</td>
      <td style="color:#7cc4ff;width:44px;text-align:right;padding:2px 4px">${Number(s.cps).toFixed(1)}</td>
      <td style="width:52px;text-align:right;padding:2px 0 2px 4px;color:${s.gap_after == null ? 'var(--fg3)' : '#e0a63a'}">${s.gap_after == null ? '—' : Number(s.gap_after).toFixed(2) + 's'}</td>
    </tr>`).join('');

    const sugRows = sug.map(s => `<tr>
      <td style="width:56px;color:#7cc4ff;font-variant-numeric:tabular-nums;padding:3px 4px 3px 0">${Number(s.t).toFixed(2)}s</td>
      <td style="width:96px;padding:3px 4px;color:${s.conf === 'high' ? '#5fd39a' : '#e0a63a'}">${esc(s.kind)}${s.conf === 'high' ? '' : '<span style="font-size:10px"> · 可能切在句中</span>'}</td>
      <td style="padding:3px 4px;color:#c9d4e3">${esc(s.before || '')}${(s.before || s.after) ? '<span style="color:var(--fg3)"> ⟂ </span>' : '<span style="color:var(--fg3)">（没有转录，看不出两边是什么话）</span>'}${esc(s.after || '')}</td>
      <td style="padding:3px 4px;color:var(--fg3);font-size:11px">${esc(s.why)}${s.scene_cut != null ? `<span style="color:#9fd0ff">；这里也是镜头切换点</span>` : ''}</td>
      <td style="width:60px;text-align:right;padding:3px 0 3px 4px"><button class="ghost" type="button" data-cmd="${esc(s.cmd)}" style="padding:1px 6px;font-size:11px">复制</button></td>
    </tr>`).join('');

    const silChips = sils.length
      ? sils.map(s => `<span style="display:inline-block;margin:0 6px 4px 0;padding:1px 7px;border-radius:999px;
          background:#18202b;color:#9fb0c6;font-size:11px;font-variant-numeric:tabular-nums">${Number(s.start).toFixed(2)}–${Number(s.end).toFixed(2)} · ${Number(s.dur).toFixed(2)}s</span>`).join('')
      : '<span class="hint">一个留白都没检出（阈值 -32dB / 0.30s）</span>';

    const isTr = !!st.transcribed;
    const headLine = isTr
      ? `🔎 读完了 · ${fmtT(st.dur)} / ${st.sentences} 句 / ${st.chars} 字 / `
        + (st.cps == null ? '语速没量出来' : `说话 ${st.cps} 字/秒、含停顿 ${st.cps_overall} 字/秒`)
        + ` / ${sug.length} 条切点建议`
      : `🔎 只读出静音段（没有转录）· ${fmtT(st.dur)} / ${sug.length} 条切点建议 · 句子和语速都留空`;
    const bandLine = isTr
      ? `三段账：净说话 ${st.speech_sec}s（绿）+ 留白 ${st.silence_sec}s（黄，占 ${st.silence_pct}%）+ 其他 ${st.other_sec}s（灰）= ${st.dur}s`
        + `<span style="color:#5f6b7a">（句中换气 ${st.silence_in_speech_sec}s 已从说话里扣掉，否则两块会重复计）</span>`
      : `只有留白 ${st.silence_sec}s（占 ${st.silence_pct}%）是量出来的；剩下 ${st.other_sec}s 没转录，`
        + `<span style="color:#e0a63a">不知道是说话还是噪声底，别把它当「没声音」</span>`;

    const accLine = d.accuracy ? `<div class="hint" style="color:${d.accuracy.ok ? '#5fd39a' : '#e0a63a'}">
        和已知台词对账：${d.accuracy.truth_chars} 字 → 认出 ${d.accuracy.hit_chars} 字，字符相似度 ${(d.accuracy.match_ratio * 100).toFixed(1)}%（≥85% 才算过）</div>` : '';

    const readPath = String(d.out_dir || '') + '\\read.json';

    box.hidden = false;
    box.innerHTML = `<div style="padding:10px 12px;border:1px solid #3f6ea8;border-radius:10px;
        background:rgba(89,167,255,.06);font-size:12px;line-height:1.7">
      <div style="color:#9fd0ff;font-weight:600">${headLine}</div>
      <div class="hint" style="color:${eng.ok ? '#8b98ab' : '#e0a63a'}">
        转录：${esc(eng.backend || 'none')}${eng.model ? ' · ' + esc(eng.model) : ''}${engLine()}
        ${eng.ok ? '' : ' — ' + esc(eng.note || '')}
      </div>
      <div style="display:flex;height:8px;margin:7px 0 4px;border-radius:4px;overflow:hidden;background:#12171f">
        <i style="width:${pct(st.speech_sec)}%;background:#3f8f6a"></i>
        <i style="width:${pct(st.silence_sec)}%;background:#8a6a2f"></i>
        <i style="width:${pct(st.other_sec)}%;background:${isTr ? '#2a3442' : '#3a3238'}"></i>
      </div>
      <div class="hint" style="font-variant-numeric:tabular-nums">${bandLine}</div>
      ${accLine}
      ${warnings ? `<div style="margin-top:5px">${warnings}</div>` : ''}
      <div style="margin-top:8px;display:flex;gap:10px;align-items:center;flex-wrap:wrap">
        <b style="color:#e8eef7;font-size:12px">源目录零写入</b>
        <span style="color:${zw.ok ? '#5fd39a' : '#e06c75'}">
          ${zw.ok ? '✓ 前后一致' : '✗ 指纹变了'} ·
          ${zw.count} 个文件 · before ${esc(String(zw.before || '').slice(0, 10))}… = after ${esc(String(zw.after || '').slice(0, 10))}…
        </span>
        <span class="hint">产物：${esc(readPath)}</span>
      </div>

      <details open style="margin-top:8px">
        <summary style="cursor:pointer;color:#9fd0ff">句级时间轴（${segs.length} 句）</summary>
        <table style="width:100%;border-collapse:collapse;margin-top:4px;font-size:12px">
          <tr style="color:var(--fg3)"><th style="text-align:left;font-weight:400;padding:0 4px 2px 0">#</th>
            <th style="text-align:left;font-weight:400;padding:0 4px 2px">起–止</th>
            <th style="text-align:left;font-weight:400;padding:0 4px 2px">转出来的话</th>
            <th style="text-align:right;font-weight:400;padding:0 4px 2px">字</th>
            <th style="text-align:right;font-weight:400;padding:0 4px 2px">字/秒</th>
            <th style="text-align:right;font-weight:400;padding:0 0 2px 4px">后停顿</th></tr>
          ${segRows || '<tr><td colspan="6" class="hint" style="padding:4px">没有句子：这条没音轨，或者没装转录引擎</td></tr>'}
        </table>
      </details>

      <details style="margin-top:6px">
        <summary style="cursor:pointer;color:#9fd0ff">静音段（${sils.length} 段，已排除片头片尾）</summary>
        <div style="margin-top:5px">${silChips}</div>
      </details>

      <div style="margin-top:9px;color:#9fd0ff">建议切点（${sug.length} 条）
        <span class="hint">${esc((d.suggest_meta || {}).note || '')}</span></div>
      <table style="width:100%;border-collapse:collapse;margin-top:3px;font-size:12px">
        <tr style="color:var(--fg3)"><th style="text-align:left;font-weight:400;padding:0 4px 2px 0">时间</th>
          <th style="text-align:left;font-weight:400;padding:0 4px 2px">类型</th>
          <th style="text-align:left;font-weight:400;padding:0 4px 2px">切在谁和谁之间</th>
          <th style="text-align:left;font-weight:400;padding:0 4px 2px">凭什么</th>
          <th></th></tr>
        ${sugRows || '<tr><td colspan="5" class="hint" style="padding:4px">没有建议切点：这条几乎不留白</td></tr>'}
      </table>

      <div style="margin-top:10px;padding-top:8px;border-top:1px dashed #24303f">
        <div style="color:#9fd0ff">说说你想怎么剪 → 只出命令预览
          <span class="hint">一条都不执行、一个文件都不写</span></div>
        <div style="display:flex;gap:8px;margin-top:5px;flex-wrap:wrap">
          <input type="text" id="revAsk" placeholder="从第 3 句开始 / 在 12.5 秒切一刀 / 去掉静音 / 每 8 秒切一段"
                 style="flex:1 1 320px;padding:4px 8px;border-radius:6px;border:1px solid #2a3442;background:#12171f;color:#dfe4ec;font:inherit">
          <button class="ghost" id="revAskBtn" type="button">预览命令</button>
        </div>
        <div id="revAskOut" style="margin-top:6px"></div>
      </div>
    </div>`;

    const askBtn = $('revAskBtn');
    if (askBtn) askBtn.addEventListener('click', revPreview);
    const askIn = $('revAsk');
    if (askIn) askIn.addEventListener('keydown', (e) => { if (e.key === 'Enter') revPreview(); });
    box.querySelectorAll('button[data-cmd]').forEach(b => {
      b.addEventListener('click', () => {
        const cmd = b.getAttribute('data-cmd') || '';
        const done = () => { const o = b.textContent; b.textContent = '已复制'; setTimeout(() => { b.textContent = o; }, 1200); };
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(cmd).then(done, () => { laneMsg('复制失败，命令：' + cmd, false); });
        } else { laneMsg('这个浏览器不给剪贴板权限，命令：' + cmd, false); }
      });
    });
  }

  async function revPreview() {
    const out = $('revAskOut');
    const ask = (($('revAsk') || {}).value || '').trim();
    if (!out) return;
    if (!ask) { out.innerHTML = '<div class="hint" style="color:#e0a63a">先说要怎么剪</div>'; return; }
    if (!REVREAD) { out.innerHTML = '<div class="hint" style="color:#e0a63a">先点「读一遍」，预览要拿时间轴当依据</div>'; return; }
    out.innerHTML = '<div class="hint">翻译中…</div>';
    try {
      const r = await fetch(API + '/api/lanes/reverse/preview', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ask, doc: REVREAD }),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok || d.error) throw new Error(d.error || ('HTTP ' + r.status));
      if (!d.ok) {
        out.innerHTML = `<div style="color:#e0a63a">没听懂：${esc(d.note || '')}</div>
          ${(d.understood || []).length ? `<div class="hint">已经认出来的部分：${esc(d.understood.join('；'))}</div>` : ''}`;
        return;
      }
      const rows = (d.commands || []).map(c => `<tr>
          <td style="padding:2px 6px 2px 0;color:#c9d4e3;width:38%">${esc(c.label)}</td>
          <td style="padding:2px 6px;color:#8b98ab;font-family:ui-monospace,Consolas,monospace;font-size:11px;word-break:break-all">${esc(c.cmd)}</td>
          <td style="padding:2px 0 2px 6px;color:var(--fg3);font-size:11px;width:26%">${esc(c.why || '')}</td>
        </tr>`).join('');
      out.innerHTML = `<table style="width:100%;border-collapse:collapse;font-size:12px">${rows}</table>
        <div class="hint" style="color:#5fd39a">${esc(d.note || '')}</div>
        ${(d.understood || []).length ? `<div class="hint">依据：${esc(d.understood.join('；'))}</div>` : ''}`;
    } catch (e) {
      out.innerHTML = `<div style="color:#e06c75">预览失败：${esc(e.message)}</div>`;
    }
  }

  // ── 批次面板（P9 单批 → P10 多批跟单）──────────────
  // 一次提交 N 条以后，列表里这 N 条是散在几十条历史任务中间的：想看清"这批还剩几条、
  // 挂的是哪条、能不能只停这批"，只能靠面板。P10 再往前一步：连开几批时，每一批都能
  // 在顶部的小标签里点到，各批状态互不覆盖（store 里最多留 5 批，见 lanes_panel.js）。

  function store() {
    if (!S.sp) S.sp = LP ? LP.emptyStore() : { v: 2, active: '', list: [] };
    return S.sp;
  }

  function curBatch() {
    return LP ? LP.currentBatch(store()) : null;
  }

  function payloadOf(key) {
    return S.payloads[key] || {};
  }

  function batchMsg(text, good) {
    const el = $('bPanelMsg');
    if (!el) return;
    el.className = 'msg' + (good === true ? ' ok' : good === false ? ' err' : '');
    el.textContent = text || '';
  }

  function persistBatch() {
    if (!LP) return;
    try {
      const raw = LP.serializeStore(store());
      if (!raw) localStorage.removeItem(LP.STORE_KEY);
      else localStorage.setItem(LP.STORE_KEY, JSON.stringify(raw));
    } catch (e) {}          // 配额满 / 隐私模式：面板这一轮还能用，只是刷新后没了
  }

  // 开批时间用**本地时间**：toISOString 是 UTC，面板会写「00:44 开批」而墙上钟是 08:44
  // （2026-12-21 实测：任务列表的 started_at 是本地时间，两边对不上）
  function nowLocal() {
    const d = new Date();
    const p = (n) => (n < 10 ? '0' : '') + n;
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate())
      + ' ' + p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
  }

  // 开批：heads 与 results 同下标（提交失败的条目没有 id，进不了面板，回执里已经报了）
  function startBatch(lane, results, payloads, heads) {
    if (!LP) return;
    const items = [];
    const pay = {};
    results.forEach((r, i) => {
      if (!r || !r.id) return;
      items.push({ id: r.id, head: heads[i] || '', status: r.status || 'queued', error: r.error || '' });
      if (payloads && payloads[i]) pay[r.id] = payloads[i];
    });
    const b = LP.makeBatch({
      lane: lane,
      at: nowLocal(),
      items: items,
    });
    if (!b) return;
    S.sp = LP.addBatch(store(), b);
    S.payloads[b.key] = pay;
    persistBatch();
    renderBatch();
    batchMsg('本批 ' + b.items.length + ' 条已登记，下面逐条跟状态', true);
    refreshBatches();
  }

  // 状态点：服务端六种状态 → 列表同款 chip（missing 单独一档，别混进"已取消"）
  function batchChip(st) {
    const map = {
      done: ['done', '完成'], running: ['running', '运行中'], queued: ['queued', '排队'],
      error: ['failed', '失败'], cancelled: ['cancelled', '已取消'], missing: ['cancelled', '不在列表'],
    };
    const v = map[st] || ['cancelled', st || '未知'];
    return `<span class="chip ${esc(v[0])}"><span class="dot"></span>${esc(v[1])}</span>`;
  }

  function batchRowTail(it, lane) {
    const row = (S.rowsByLane[lane] || {})[it.id] || {};
    const st = LP.statusOf(it);
    if (st === 'queued') {
      const pos = Number(row.queue_pos) || 0;
      const ahead = (row.queue_ahead != null && row.queue_ahead !== '')
        ? Number(row.queue_ahead)
        : Math.max(0, pos - 1);
      const cap = Number((S.caps || {})[lane]) || 2;
      const typ = S.typByLane[lane];
      const eta = (LB && typ) ? LB.estimateWaitSeconds(ahead, cap, typ) : null;
      return (pos ? '队列第 ' + pos + ' 位' : '排队') + (eta ? ' · 约 ' + eta + 's 后开始' : '');
    }
    if (st === 'running') {
      const e = LP.elapsedSec(row.started_at, '', Date.now());
      return e == null ? '运行中' : '已跑 ' + e + 's';
    }
    if (st === 'done') {
      const e = LP.elapsedSec(row.started_at, row.finished_at);
      return e == null ? '完成' : '耗时 ' + e + 's';
    }
    if (st === 'error') {
      // P130：三个来源依次退让——单数 error（服务端已镜像最后一句）、复数 errors 的最后一条
      // （同一句话的原始出处）、老任务两样都没有才写"未回传"。列表行不该比详情页知道得少。
      const es = it.errors || row.errors || [];
      const last = Array.isArray(es) ? (es[es.length - 1] || '') : String(es || '');
      return it.error || row.error || last || '失败（原因未回传）';
    }
    if (st === 'cancelled') return '已取消';
    return '列表里已经没有这条';
  }

  // 顶部小标签：每批一格，点一下切过去；当前批高亮
  function renderChips() {
    const box = $('bPanelChips');
    if (!box) return;
    const st = store();
    const cur = curBatch();
    box.innerHTML = st.list.map(b => {
      const ch = LP.chipOf(b);
      const on = cur && b.key === cur.key;
      return `<button type="button" class="bchip${on ? ' on' : ''}${ch.tone ? ' ' + ch.tone : ''}"
        data-key="${esc(b.key)}" title="点一下看这一批">${esc(ch.text)}</button>`;
    }).join('');
    box.querySelectorAll('.bchip').forEach(el => {
      el.addEventListener('click', () => {
        S.sp = LP.selectBatch(store(), el.dataset.key);
        batchMsg('', null);
        renderBatch();
      });
    });
  }

  function renderBatch() {
    const card = $('batchCard');
    if (!card) return;
    const st = store();
    if (!LP || !st.list.length) { card.hidden = true; return; }
    card.hidden = false;
    renderChips();
    const b = curBatch();
    if (!b) { card.hidden = true; return; }
    const c = LP.counts(b.items);
    card.classList.remove('ok', 'bad', 'warn');
    const tone = LP.toneOf(c);
    if (tone) card.classList.add(tone);
    $('bPanelTitle').textContent = b.lane === 'reverse' ? '📦 批次拆片' : '📦 批次口播';
    $('bPanelSum').textContent = LP.lineOf(c) + (b.at ? ' · ' + b.at.slice(11, 16) + ' 开批' : '')
      + (st.list.length > 1 ? ' · 共 ' + st.list.length + ' 批' : '')
      // P161：这一批出了片、但片子本身有毛病的那几条，也要在标题行里点出来。
      // 只写"出片 4 条"是报喜不报忧：4 条里可能有 2 条全片没声。
      + (function () {
        const n = b.items.filter(function (it) { return it && it.media_bad; }).length;
        return n ? (' · 其中 ' + n + ' 条体检没过') : '';
      })();
    $('bPanelBar').style.width = LP.progressPct(c) + '%';
    const nAct = LP.activeCount(c);
    $('bStopBtn').style.display = nAct ? '' : 'none';
    const pay = payloadOf(b.key);
    // P11：续跑走服务端的 restart，参数在 job.config 里，**不依赖内存 payload**，
    // 所以刷新过页面（payload 丢了）也照样能续跑。payload 只在续跑被拒时兜底整条重提。
    const nBad = LP.retryIds(b, () => true).length;
    $('bRetryBtn').style.display = nBad ? '' : 'none';
    $('bRetryBtn').disabled = !nBad;
    $('bRetryBtn').title = nBad
      ? '对没出片的 ' + nBad + ' 条复用原产出目录续跑：已完成的步骤跳过，只从挂掉/停掉那步往下跑'
        + (Object.keys(pay).length ? '' : '（刷新过页面也支持；续跑被拒时会退回整条重提）')
      : '没有没出片的条目';
    $('bCloseBtn').title = '只把这批从面板移除，任务不受影响' + (st.list.length > 1 ? '（还剩 ' + (st.list.length - 1) + ' 批）' : '');
    const box = $('bPanelRows');
    box.innerHTML = b.items.map((it, i) => {
      const st2 = LP.statusOf(it);
      const tail = batchRowTail(it, b.lane);
      return `<div class="brow" data-jid="${esc(it.id)}" data-st="${esc(st2)}" title="${esc(it.head || '')}">
          <span class="bn">${i + 1}</span>
          ${batchChip(st2)}
          <span class="bh">${esc(it.head || '（无标题）')}</span>
          <span class="bid">${esc(it.id)}</span>
          <span class="bx${st2 === 'error' ? ' bad' : ''}">${esc(tail)}</span>
          ${it.media_bad ? `<span class="bx bad" title="${esc(it.media_note || '')}">体检没过</span>` : ''}
        </div>`;
    }).join('');
    box.querySelectorAll('.brow').forEach(el => {
      el.addEventListener('click', () => {
        if (el.dataset.st === 'missing') return;      // 任务没了，点开只会 404
        // P131：失败行点开就直接滚到"这条片子的问题"那一块。以前点了只是打开详情、
        // 停在最上面，看到"缺 edit.json"还得自己往下翻半屏。
        const p = Promise.resolve(openDetail(el.dataset.jid));
        if (el.dataset.st === 'error') p.then(() => scrollToWhenReady(probFinder)).catch(() => { });
      });
    });
  }

  // 从服务端拉状态：**按支路各拉一次**（面板里可能同时有口播批和拆片批），
  // 再按每批自己的支路并回去。一批 4 条也只花 1 个请求，不是每条一次 /api/job。
  async function refreshBatches() {
    if (!LP) return;
    const lanes = LP.lanesOf(store());
    if (!lanes.length) return;
    const rowsByLane = {};
    for (const lane of lanes) {
      try {
        const d = await jget('/api/lanes/jobs?lane=' + encodeURIComponent(lane));
        rowsByLane[lane] = d.items || [];
        if (LB) S.typByLane[lane] = LB.typicalDoneSeconds(rowsByLane[lane], 10);
        S.rowsByLane[lane] = LP.indexRows(rowsByLane[lane]);
      } catch (e) {
        batchMsg('状态刷新失败：' + e.message, false);
        return;
      }
    }
    // 注意：这里必须**重新读一次 store()**，不能用 await 之前抓的快照。
    // 用户在这几百毫秒里点了另一个批次标签时，用旧快照写回会把选中项顶回去
    // （2026-12-21 实测：点第一批的标签，2s 后自己跳回第二批）。
    const st = store();
    const cur0 = curBatch();
    const before = cur0 ? LP.lineOf(LP.counts(cur0.items)) : '';
    const beforeActive = cur0 ? LP.activeCount(LP.counts(cur0.items)) : 0;
    S.sp = LP.mergeStore(st, rowsByLane);
    const cur = curBatch();
    const after = cur ? LP.lineOf(LP.counts(cur.items)) : '';
    if (before !== after) persistBatch();     // 状态没变就不写 localStorage（每 2s 一次会白写）
    // 当前这批刚跑到全落定：把"已重提 4 条"这种过程文案换成本批结论。
    // 但被停掉的那批不覆盖：那条「已停止 N 条」比"本批结束"有用。
    if (cur && beforeActive > 0) {
      const c = LP.counts(cur.items);
      if (LP.activeCount(c) === 0 && c.done > 0 && !c.cancelled) {
        batchMsg(c.failed
          ? `本批跑完：出片 ${c.done} 条 / 失败 ${c.failed} 条`
          : `本批跑完：${c.done} 条全部出片`, !c.failed);
      } else if (LP.activeCount(c) === 0 && !c.done && c.failed) {
        // 全都没出片：区分「这一批本来就没成」和「刚续跑过还是没成」——
        // 两种都说"续跑后"是假话（2026-12-21 实测：新提交的失败批也这么写）
        const resumed = S.resume && S.resume.key === cur.key;
        if (resumed) S.resume = null;
        batchMsg((resumed ? `续跑后仍然没出片：${c.failed} 条` : `本批跑完：0 条出片 / ${c.failed} 条失败`)
          + '，原因见行尾', false);
      }
    }
    renderBatch();
    // 同一份响应顺手刷任务列表：别为同一批数据发两个请求
    if (rowsByLane[S.lane]) loadJobs(rowsByLane[S.lane]);
  }

  async function stopBatch() {
    const btn = $('bStopBtn');
    const b = curBatch();
    if (!b || !LP || !btn) return;
    // 两步确认（不用 window.confirm：原生弹窗会卡住渲染器，实测 evaluate 都会超时）
    if (!btn.dataset.armed) {
      btn.dataset.armed = '1';
      btn.textContent = '确认停止？';
      batchMsg('再点一次就停掉**这一批**还在跑/排队的条目（其他批次和已完成的都不动）', null);
      setTimeout(() => {
        if (!btn.dataset.armed) return;
        btn.dataset.armed = '';
        btn.textContent = '⏹ 停止剩余';
      }, 4000);
      return;
    }
    btn.dataset.armed = '';
    btn.textContent = '⏹ 停止剩余';
    const ids = LP.activeIds(b);
    if (!ids.length) { batchMsg('这批没有还能停的条目', false); return; }
    const c = LP.counts(b.items);
    btn.disabled = true;
    let okN = 0, badN = 0;
    for (let i = 0; i < ids.length; i++) {
      batchMsg(`停止中… ${i + 1}/${ids.length}`, null);
      try {
        const r = await fetch(API + '/api/job/' + encodeURIComponent(ids[i]), { method: 'DELETE' });
        if (r.ok) okN += 1; else badN += 1;
      } catch (e) { badN += 1; }
    }
    btn.disabled = false;
    batchMsg(`已停止 ${okN} 条（排队 ${c.queued || 0} / 运行中 ${c.running || 0}）`
      + (badN ? ` · ${badN} 条请求失败` : ''), !badN);
    if (S.jid && ids.indexOf(S.jid) >= 0) $('progHint').textContent = '已发送停止';
    setTimeout(refreshBatches, 600);
  }

  // 失败条目 → 续跑（P11）：走既有的 POST /api/job/<id>/restart，复用原产出目录 + resume，
  // 已完成的步骤（T1 口播稿 / T2 语音轨 / T3 编排 / T4 图板）在服务端按产物判定跳过，
  // 只从挂掉那一步往下跑。实测一条 19.3s 的口播在 T5 被停，续跑 18.0s（含重编被截断的
  // 3 条中间片段）；整条重跑要 34s。
  // 好处之二是**不再依赖内存里的 payload**：P9 的"刷新过页面就不能重提"限制随之消失，
  // 参数全在服务端 job.config 里。payload 只在续跑被拒时用来兜底整条重提。
  async function retryBatch() {
    const b = curBatch();
    if (!b || !LP) return;
    const pay = payloadOf(b.key);
    const ids = LP.retryIds(b, () => true);
    if (!ids.length) { batchMsg('这批没有没出片的条目', false); return; }
    const btn = $('bRetryBtn');
    btn.disabled = true;
    let okN = 0, fullN = 0, badN = 0, why = '';
    // P134：这一批也可能是支路批次（codev / talk / reverse / cut）。主线任务走 restart，
    // 支路任务走 /rerun——后者自己会判"材料够不够"，缺了回一句说得清的话。
    const _laneOf = new Map();
    (S.jobs || []).forEach((j) => { if (j && j.id) _laneOf.set(String(j.id), String(j.lane || '')); });
    for (let i = 0; i < ids.length; i++) {
      const oldId = ids[i];
      batchMsg(`续跑中… ${i + 1}/${ids.length}`, null);
      const _lane = _laneOf.get(String(oldId)) || (b && b.lane) || '';
      const _branch = !!_lane && _lane !== 'drama';
      let done = false;
      // 刚停完就点续跑时，服务端会回「旧工作线程仍在运行」——那是守卫生效，不是错，
      // 等它退干净再点即可（实测 1–2s）。占用目录的提示同理，一起按 1s 退避重试。
      for (let k = 0; k < 15 && !done; k++) {
        let d = null, msg = '';
        try {
          const r = await fetch(API + '/api/job/' + encodeURIComponent(oldId)
            + (_branch ? '/rerun' : '/restart'),
            _branch ? { method: 'POST', headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ by: 'batch-retry' }) }
                    : { method: 'POST' });
          d = await r.json().catch(() => null);
          if (r.ok) { done = true; okN += 1; break; }
          msg = (d && d.error) || ('HTTP ' + r.status);
        } catch (e) { msg = e.message || '网络错误'; }
        if (/旧工作线程|占用/.test(msg) && k < 14) { await sleep(1000); continue; }
        why = msg;
        break;
      }
      if (done) {
        // 同一个 id 接着跑：面板行原位、状态回「运行中」，不用换 id
        b.items = b.items.map(it =>
          it.id === oldId ? Object.assign({}, it, { status: 'running', error: '' }) : it);
        continue;
      }
      // 续跑被拒（任务已被删 / 已是 done / 目录不可用）：有 payload 就整条重提兜底
      if (pay[oldId]) {
        const payload = pay[oldId];
        try {
          const d2 = await postRun(payload);
          fullN += 1;
          delete pay[oldId];
          pay[d2.id] = payload;
          b.items = b.items.map(it =>
            it.id === oldId
              ? Object.assign({}, it, { id: d2.id, status: d2.status || 'queued', error: '' })
              : it);
          continue;
        } catch (e) { why = e.message || why; }
      }
      badN += 1;
    }
    S.payloads[b.key] = pay;
    if (okN) S.resume = { key: b.key };      // 让刷新时的结论文案区分"续跑后"与"本来就没成"
    persistBatch();
    renderBatch();
    const parts = [];
    if (okN) parts.push(`续跑 ${okN} 条（复用原产出目录，已完成的步骤不重跑）`);
    if (fullN) parts.push(`整条重提 ${fullN} 条`);
    if (badN) parts.push(`${badN} 条没起来${why ? '：' + why : ''}`);
    batchMsg(parts.length ? '已' + parts.join(' · ') : '没有可续跑的条目', !badN);
    setTimeout(refreshBatches, 900);
  }

  // 只把"当前这批"从面板移除（任务本身不动）——不是删任务，别让按钮语义含混
  function closeBatch() {
    const b = curBatch();
    if (!b) return;
    S.sp = LP.dropBatch(store(), b.key);
    delete S.payloads[b.key];
    persistBatch();
    batchMsg('', null);
    renderBatch();
  }


  // ── 进度轮询 ─────────────────────────────────────────
  function showProgress(on) {
    $('progressCard').style.display = on ? '' : 'none';
  }

  function renderSteps(job) {
    const box = $('stepsBox');
    const steps = job.steps || [];
    $('progHint').textContent = job.status === 'done' ? '完成'
      : job.status === 'running' ? '运行中'
      : job.status === 'queued' ? '排队中'
      : job.status === 'cancelled' ? '已取消' : '失败';
    $('stopBtn').style.display = (job.status === 'running' || job.status === 'queued') ? '' : 'none';
    if (!steps.length) {
      // 排队中：后端按 FIFO 定 queue_pos / queue_ahead，这里显式写"前面还有几个"，
      // 否则用户只看到一句"排队等待"，不知道还要等几条。
      const qpos = Number(job.queue_pos) || 0;
      const ahead = Math.max(0, (Number(job.queue_ahead) || 0));
      const qtail0 = qpos > 0
        ? `（队列第 ${qpos} 位${ahead ? `，前面还有 ${ahead} 条` : ''}）`
        : '';
      // 排队时长估算：按"本支路近期中位耗时 × 位次÷并发上限"，算不出就只显示位次
      const eta = (LB && S.typSec) ? LB.estimateWaitSeconds(ahead || Math.max(0, qpos - 1), S.cap, S.typSec) : null;
      const qtail = qtail0.replace(/）$/, eta ? ` · 预计约 ${eta}s 后开始）` : '）');
      box.innerHTML = job.status === 'queued'
        ? `<div class="step running"><span class="nm">${esc(job.queue_note || '排队等待并发名额…')}${esc(qtail)}</span></div>`
        : '<div class="step running"><span class="nm">等待 worker 启动…</span></div>';
      return;
    }
    // 后端步骤状态是 ok / running / failed（见 pipeline.Step），不是 done —— 这里做映射，
    // 否则完成的任务也会显示成一排「·」。
    const clsOf = (s) => s === 'ok' || s === 'done' ? 'done'
      : s === 'running' ? 'running'
      : (s === 'aborted') ? 'failed'
      : (s === 'failed' || s === 'error') ? 'failed' : '';
    const markOf = (s) => s === 'ok' || s === 'done' ? '✓' : s === 'running' ? '⟳'
      : (s === 'aborted') ? '⏹'
      : (s === 'failed' || s === 'error') ? '✗' : '·';
    const secOf = (s) => {
      if (!s.started_at || !s.finished_at) return '';
      const a = Date.parse(String(s.started_at).replace(' ', 'T'));
      const b = Date.parse(String(s.finished_at).replace(' ', 'T'));
      if (!isFinite(a) || !isFinite(b) || b < a) return '';
      return ((b - a) / 1000).toFixed(1) + 's';
    };
    const detailOf = (s) => {
      const out = String(s.stdout || '').trim();
      if (!out) return '';
      const lines = out.split('\n').filter(Boolean);
      let line = (lines[lines.length - 1] || '').trim();
      if (line.startsWith('{')) {
        try {
          const o = JSON.parse(line);
          line = Object.keys(o).map(k => k + ':' + o[k]).join(' ');
        } catch (e) {}
      }
      return line.length > 74 ? line.slice(0, 74) + '…' : line;
    };
    // P60：运行中步骤的"到哪了"。没有分母就只报已进行时长（后端 pct 为 null），
    // 这里也不画空条——一条 0% 的条会让人以为"刚起步"，其实只是量不出来。
    const beatOf = (s) => {
      const b = s.beat;
      if (!b || s.status !== 'running') return null;
      const el = Number(b.elapsed || 0), idle = Number(b.idle || 0);
      const pct = (b.pct == null) ? null : Math.max(0, Math.min(100, Number(b.pct)));
      const pidle = (b.pidle == null) ? idle : Number(b.pidle);
      const cnt = (pct != null && b.total) ? `${b.done}/${b.total}${b.unit || ''}` : '';
      // 卡住看的是"进度多久没变"（pidle），不是"多久没收到心跳"：心跳每秒都在，
      // 帧数一动不动时用后者永远看不出问题。
      const tail = b.stall ? `卡住 ${pidle.toFixed(1)}s`
        : (pct != null ? `已 ${el.toFixed(1)}s` : `已 ${el.toFixed(1)}s`);
      return {
        pct, stall: !!b.stall,
        text: [b.stage || '', cnt, tail].filter(Boolean).join(' · '),
        tip: [b.stage || '', cnt, `已 ${el.toFixed(1)}s`,
              pct != null ? `进度 ${pidle.toFixed(1)}s 前变过` : `心跳 ${idle.toFixed(1)}s 前`,
              b.note || ''].filter(Boolean).join(' · '),
      };
    };
    // P61：给已结束的步骤画一条迷你进度曲线（数据来自 .beat.jsonl 台账）。
    // 为什么要有它：P60 的心跳只保留"最后一帧"，跑完之后页面上只剩一个"已 26.8s"，
    // 看不出这一步是"一路匀速"还是"前 20 秒一帧没落地、最后 5 秒赶完"。
    // 少于 4 个点就不画——两个点连一条线不叫曲线，叫噪声。
    const sparkOf = (s) => {
      const ser = s.beat_series;
      if (!ser || ser.length < 4) return '';
      const w = 64, h = 12;
      const withPct = ser.filter(p => Number(p[1]) >= 0);
      const usePct = withPct.length >= Math.max(4, ser.length * 0.6);
      const ys = usePct ? withPct.map(p => Number(p[1])) : ser.map((_, i) => i);
      const xs = usePct ? withPct.map(p => Number(p[0])) : ser.map(p => Number(p[0]));
      const x0 = Math.min(...xs), x1 = Math.max(...xs);
      const yLo = Math.min(...ys), yHi = Math.max(...ys);
      const spanX = (x1 - x0) || 1, spanY = (yHi - yLo) || 1;
      const pts = xs.map((x, i) => {
        const px = ((x - x0) / spanX) * (w - 2) + 1;
        const py = h - 1 - ((ys[i] - yLo) / spanY) * (h - 2);
        return px.toFixed(1) + ',' + py.toFixed(1);
      }).join(' ');
      const tip = usePct
        ? `台账 ${ser.length} 点 · ${x1.toFixed(1)}s 内 ${yLo}%→${yHi}%`
        : `台账 ${ser.length} 点 · ${x1.toFixed(1)}s 内一直在动`;
      return `<svg class="spark" viewBox="0 0 ${w} ${h}" width="${w}" height="${h}" title="${esc(tip)}">`
        + `<polyline points="${pts}" fill="none" stroke-width="1.2"/></svg>`;
    };
    box.innerHTML = steps.map(s => {
      const sec = secOf(s), detail = detailOf(s), bt = beatOf(s);
      const sp = sparkOf(s);
      const ab = (s.status === 'aborted') ? `已中止：${esc((s.beat && s.beat.abort_reason) || s.abort_reason || '判卡')}` : '';
      // P62 warn 档：进程还活着，只是"停住了一会儿"。措辞必须和"已中止"分开——
      // 一个是"它可能还在跑"，一个是"它已经没了"。
      const wn = (bt && bt.stall_warned && s.status !== 'aborted')
        ? `停住了：${esc(bt.stall_reason || '判卡')}` : '';
      return `<div class="step ${clsOf(s.status)}${(bt && bt.stall) ? ' stalled' : ''}"${bt ? ` title="${esc(bt.tip)}"` : ''}>
        <span class="nm">${esc(s.name)}</span>
        <span>${markOf(s.status)}</span>
        <span class="ms">${esc(sec)}</span>
        ${sp}
        ${bt && bt.pct != null ? `<span class="bt"><i style="width:${bt.pct}%"></i></span>` : ''}
        ${bt ? `<span class="bt-t">${esc(bt.text)}</span>` : ''}
        ${detail ? `<span class="ms" style="opacity:.85">${esc(detail)}</span>` : ''}
        ${ab ? `<span class="ms ab-reason">${ab}</span>` : ''}
        ${wn ? `<span class="ms warn-reason">${wn}</span>` : ''}
      </div>`;
    }).join('');
  }

  async function poll() {
    clearTimeout(S.timer);
    if (!S.jid) return;
    if (document.hidden) { S.timer = setTimeout(poll, 2000); return; }
    try {
      const job = await jget('/api/job/' + encodeURIComponent(S.jid));
      renderSteps(job);
      if (job.status !== 'running' && job.status !== 'queued') {
        loadJobs();
        if (S.detail && S.detail.job.id === S.jid) openDetail(S.jid, true);
        // 刚提交的任务跑完自动展开明细：用户不用再回列表点一次
        else if (S.submitted === S.jid) openDetail(S.jid);
        S.submitted = '';
        return;                    // 终态停表
      }
    } catch (e) {
      $('progHint').textContent = '查询失败：' + e.message;
    }
    S.timer = setTimeout(poll, 1500);
  }

  // ── 列表查找与删除（P122）────────────────────────────
  // 下面这几个都是纯函数：不读 localStorage、不碰 DOM、不改入参。node 里能直接跑
  // （tests/lanes/selftest_p122_batch.py 把这一段抽出去另配断言）。
  //
  // 为什么要给状态配中文词：用户心里想的是"跑着的""做完了""弄坏了"，不是 status
  // 字段里的 running / done / failed。只搜英文等于逼人先背一遍枚举名。
  const Q_ST_WORDS = {
    running: ['运行中', '运行', '在跑', '跑着', '跑', 'running', 'run'],
    queued: ['排队中', '排队', '等待', '队列', 'queued', 'queue', 'wait'],
    done: ['完成', '做完了', '做完', '好了', '成功', 'done', 'success', 'ok'],
    failed: ['失败', '坏了', '错了', '报错', '出错', 'failed', 'fail', 'error', 'err'],
    cancelled: ['已取消', '取消', '停了', '中断', 'cancelled', 'canceled', 'cancel', 'stopped'],
  };
  // 词 → 状态。按词长降序匹配：「在跑」必须先于「跑」被认出来，否则永远走不到长词。
  const Q_ST_LOOKUP = (() => {
    const rows = [];
    Object.keys(Q_ST_WORDS).forEach((st) => {
      Q_ST_WORDS[st].forEach((w) => { rows.push([w, st]); });
    });
    rows.sort((a, b) => b[0].length - a[0].length);
    return rows;
  })();
  function stOfWord(w) {
    for (let i = 0; i < Q_ST_LOOKUP.length; i++) {
      if (Q_ST_LOOKUP[i][0] === w) return Q_ST_LOOKUP[i][1];
    }
    return '';
  }
  // 一行能被搜到的全部文本。用 \u0001 分隔，避免"标题尾巴 + id 开头"拼出假命中。
  function jobHay(j) {
    if (!j || typeof j !== 'object') return '';
    const parts = [
      j.id, j.title, j.script_head, j.src_name, j.status, (Q_ST_WORDS[j.status] || []).join(' '),
      j.output_rel, j.output, j.error, j.note, j.tail, j.music, j.style, j.style_name, j.lane,
      j.started_at, j.finished_at, j.created_at,
      // P161：体检账也进整条串。理由：人搜"没声"想要的正是"配音断了的那几条"，
      // 而那句话只写在体检账里，不进串就永远搜不到。
      j.media_bad, j.media_note,
    ];
    return parts.filter((x) => x != null && x !== '').join('\u0001').toLowerCase();
  }
  // 产出目录的"人认得的名字"：砍掉开头固定的 output 与 _tests，剩下 `p58 / cut1`
  // 读起来就是"P58 那批的 cut1"。轻剪辑支路没有口播稿，不这么兜一行，61 条全长一个样
  //（都是「（无口播副本）」），搜索与勾选都没法核对是谁。
  function outLabel(rel) {
    const s = String(rel == null ? '' : rel).replace(/\\/g, '/').replace(/^\/+|\/+$/g, '');
    if (!s) return '';
    const parts = s.split('/').filter(Boolean);
    while (parts.length > 2 && (parts[0] === 'output' || parts[0] === '_tests')) parts.shift();
    return parts.join(' / ');
  }
  function qTerms(q) {
    return String(q == null ? '' : q).trim().toLowerCase().split(/\s+/).filter(Boolean);
  }
  // P144：`原因:语音` / `目录:p89` / `标题:第九层` 三种前缀。冒号全角半角都认
  //（中文输入法里打出来多半是全角，不认就等于这条功能白做）。
  // P145：加第四种 `状态:`。第四种跟前面三种不是一回事——前面三种是"在这段文本里
  // 找子串"，`状态:`要的是"这条任务的状态**就是**它"，所以走的是等值比较：
  // 写 `状态:失败` 或 `状态:failed` 都认（先过词表换成 failed 再比），
  // 但 `状态:失败` 不会把标题里写着"失败"的那条捞进来——那条要是真的 failed 才会中。
  const Q_PREFIXES = { '原因': 'why', '目录': 'dir', '标题': 'title', '状态': 'st', '画幅': 'ar', '体检': 'mv' };
  // 输入框边上那几颗小钉子插什么。写在一处，按钮与提示才能同源。
  // P146：第五种选了「画幅」而不是原计划的「批次」——账里根本没有批次号这个字段
  //（job 上没有 batch，批量提交的归属要靠提交时间窗去猜）。宁可换一个账里真有的维度，
  // 也不拿时间窗凑一个"看起来能筛"的假功能。画幅是 job 上真有的、且确实常用来分组。
  const Q_PREFIX_HINTS = [['原因', '为什么失败（只看 error / 尾巴 / 备注）'],
                          ['目录', '产出目录名（只看 output）'],
                          ['标题', '标题与口播稿开头'],
                          ['状态', '状态就是它（跑 / 排队 / 完成 / 失败，等值）'],
                          ['画幅', '画幅比例（只看 ar，如 9:16）'],
                          ['体检', '体检账那一栏（写 没过 / 通过 / 未体检 / 没声 / 黑屏）']];
  function qPrefixTerm(t) {
    const s = String(t || '');
    const m = s.match(/^([^\s:：]{2})[:：]([\s\S]*)$/);
    if (!m) return null;
    const k = Q_PREFIXES[m[1]];
    if (!k) return null;
    return { k: k, v: String(m[2] || '').trim() };
  }
  function qPrefixHay(j, k) {
    const x = j || {};
    if (k === 'why') {
      return [x.error, x.tail, x.note].filter(function (v) { return v != null && v !== ''; })
        .join('\u0001').toLowerCase();
    }
    if (k === 'dir') {
      return [x.output_rel, x.output].filter(function (v) { return v != null && v !== ''; })
        .join('\u0001').toLowerCase();
    }
    if (k === 'st') {
      // 状态这一栏只有 status 一个字段（jobMatchQ 里对 st 走等值比较，
      // 这个分支是给"想直接拿到状态串"的地方用的，两处口径保持一致）
      return String(x.status || '').toLowerCase();
    }
    if (k === 'ar') {
      // P146：画幅只看 ar（9:16 / 16:9 / 1:1）。这一栏不做等值：`画幅:9`
      // 也该把 9:16 捞出来，人打不全比例是常事。
      return String(x.ar || '').toLowerCase();
    }
    if (k === 'mv') {
      // P161：`体检:没过` 只按体检账这一栏找。三种状态必须分得开：
      //   没过 = 体检过且挂了几项（media_bad 有字）
      //   通过 = 体检过且干净（media_ok 为真、media_bad 空）
      //   未体检 = 根本没有 final_checks.json（老目录、还没出片）
      // 写成"没过/通过"两分法的话，未体检的片子会掉进"通过"那一头——
      // 那是账最容易说谎的地方：没量过的片子不该算合格。
      // 注意：这里不能写「不通过」——那是「通过」的子串，会把没过的那条
      // 一起塞进「体检:通过」的结果里（实测过，不是推的）。
      if (x.media_bad) return '没过 bad fail\u0001' + String(x.media_note || '').toLowerCase();
      if (x.media_ok) {
        return '通过 ok pass 合格\u0001' + String(x.media_note || '').toLowerCase();
      }
      return '未体检 none unchecked 没量过';
    }
    return [x.title, x.script_head].filter(function (v) { return v != null && v !== ''; })
      .join('\u0001').toLowerCase();
  }
  // 一条查询串按空格拆成多个词，全部命中才算（AND）。两种词有特殊含义：
  //   `#abc`  → 只按 id 找（id 是十六进制短串，不区分"#13 号那条"和"标题里有 13"）
  //   状态词  → 必须真是那个状态（标题里写着"排队"的片子不该被当成排队任务）
  function jobMatchQ(j, q, hay) {
    const terms = qTerms(q);
    if (!terms.length) return true;
    const h = hay != null ? hay : jobHay(j);
    const id = String((j && j.id) || '').toLowerCase();
    for (let i = 0; i < terms.length; i++) {
      const t = terms[i];
      // P144：带冒号的前缀只搜那一栏。整条串搜"语音"会把标题里写着"语音"的片子也
      // 搜进来——人写"原因:语音"想要的显然只有"因为语音挂掉的那几条"。
      const pre = qPrefixTerm(t);
      if (pre) {
        if (!pre.v) continue;              // 光敲一个前缀等于没写
        // P145：`状态:` 是等值，不是子串。先过词表把"失败"换成 failed，再逐字比状态字段；
        // 这样 `状态:失败` 不会把标题里写着"失败"、状态其实是 done 的那条捞进来
        //（不带前缀的"失败"仍然走状态词那条路，语义没动）。
        if (pre.k === 'st') {
          const want = stOfWord(pre.v) || pre.v;
          if (String((j && j.status) || '').toLowerCase() !== want) return false;
          continue;
        }
        if (qPrefixHay(j, pre.k).indexOf(pre.v) < 0) return false;
        continue;
      }
      if (t.charAt(0) === '#') {
        const k = t.slice(1);
        if (!k) continue;                  // 光敲一个 # 等于没写
        if (id.indexOf(k) < 0) return false;
        continue;
      }
      const st = stOfWord(t);
      if (st) {
        if (String((j && j.status) || '').toLowerCase() !== st) return false;
        continue;
      }
      if (h.indexOf(t) < 0) return false;
    }
    return true;
  }
  // 没有搜索词时返回一个新数组（调用方可能就地 sort，别让它改到 S.jobs）。
  function filterJobs(items, q) {
    const arr = Array.isArray(items) ? items : [];
    // P142：「看这 N 条」点下去要真筛。只筛渲染那一步，不动 S.jobs——勾选、批量删、
    // 面板统计都还要按全量算（与搜索同一条规矩）。
    const kf = String((typeof S === 'object' && S && S.cvKindFilter) || '');
    let rows = arr;
    if (kf === 'full' || kf === 'try') {
      rows = arr.filter((j) => cvKindOfJob(j) === kf);
    }
    if (!qTerms(q).length) return rows.slice();
    const pairs = rows.map((j) => [j, jobHay(j)]);
    return pairs.filter((r) => jobMatchQ(r[0], q, r[1])).map((r) => r[0]);
  }
  // P149：搜框不认日期。人想"只看 12-29 那一批"，顺手就在搜框里打「12-29」——
  // 搜框只按标题 / 原因 / 目录 / 状态 / 画幅找，结果是静默 0 行，看着像那天什么都没跑。
  // 遇到这种形状的词，零行时把话说明白，并指去真正能按天看的那一层。
  function qDateHintTxt(q) {
    const terms = qTerms(String(q || ''));
    const hit = terms.filter(function (t) {
      return /^\d{2}-\d{2}$/.test(t) || /^\d{4}-\d{2}-\d{2}$/.test(t);
    })[0];
    if (!hit) return '';
    return '「' + hit + '」这种日期不在搜框里找：搜框只按标题 / 原因 / 目录 / 状态 / 画幅找。'
      + '要看某一天量了几次，去列表耗时那张表里点日期。';
  }
  // 一条任务算整片还是试片：只看"渲了前几秒"这个字段（试片才有 preview_sec）。
  function cvKindOfJob(j) {
    return (j && Number(j.preview_sec || 0) > 0) ? 'try' : 'full';
  }
  // 只在列表上列哪一头。`k` 为空 = 不筛。
  function cvKindOnlySet(k) {
    const v = (k === 'full' || k === 'try') ? k : '';
    if (S.cvKindFilter === v) { cvKindOnlyBar(); return; }
    S.cvKindFilter = v;
    // 与成本账的口径联动：列整片时把「这一档一般」也算整片，两个数才是同一批片
    // P143：第二个参数说明"这是列表这一头设的"，成本格那边别再反过来重载一次列表。
    if (v) { try { cvCostKindSet(v, true); } catch (e) { /* 账没挂上也不挡列表 */ } }
    try { loadJobs(); } catch (e) { /* 列表还在载 */ }
    cvKindOnlyBar();
  }
  // 顶部那一行「现在只列整片（N 条）　看全部」。没有筛就整条不出现。
  function cvKindOnlyBar() {
    const hint = $('listHint');
    if (!hint || !hint.parentNode) return;
    let el = $('cvKindOnlyBar');
    const kf = String(S.cvKindFilter || '');
    if (kf !== 'full' && kf !== 'try') {
      if (el) { el.innerHTML = ''; el.hidden = true; }
      return;
    }
    if (!el) {
      el = document.createElement('div');
      el.id = 'cvKindOnlyBar';
      el.style.cssText = 'margin:2px 0 0;font-size:12px;color:var(--fg3);line-height:1.6';
      hint.parentNode.insertBefore(el, hint.nextSibling);
    }
    el.hidden = false;
    el.innerHTML = '现在只列' + (kf === 'try' ? '试片' : '整片')
      + '<a href="javascript:void(0)" data-kindall="1" style="margin-left:8px;color:var(--run)">看全部</a>'
      + '<span style="color:var(--fg4);margin-left:8px">（成本账的「这一档一般」也跟着算这一头）</span>';
    const a = el.querySelector('[data-kindall]');
    if (a) a.onclick = function () { cvKindOnlySet(''); return false; };
  }
  // 删之前先说清"要删几条、其中几条在跑、有几条其实已经不在了"。
  // 在跑的那几条不会被真删：服务端遇到运行中只标记取消、记录留库里
  //（_delete_jobs_cascade 的既有语义），所以这里必须分开数，回话才不会糊。
  function pickSummary(items, picked) {
    const arr = Array.isArray(items) ? items : [];
    const ids = picked instanceof Set ? picked : new Set(picked || []);
    const hit = [];
    let running = 0;
    arr.forEach((j) => {
      if (!j || !ids.has(String(j.id))) return;
      hit.push(String(j.id));
      const st = String(j.status || '');
      if (st === 'running' || st === 'queued') running += 1;
    });
    return { n: hit.length, running: running, missing: ids.size - hit.length, ids: hit };
  }
  // 批量删的返回翻成人话。deleted=真删、cascade=连带子树、cancelled=在跑的先停、
  // skipped_running=清空时跳过的运行中任务。
  function delLine(res) {
    const r = res || {};
    const n = Number(r.deleted || 0);
    const cas = Number(r.cascade || 0);
    const can = Number(r.cancelled || 0);
    const sk = Number(r.skipped_running || 0);
    const out = [];
    if (n) out.push('删了 ' + n + ' 条');
    if (cas) out.push('连带同一产出的子任务 ' + cas + ' 条');
    if (can) out.push(can + ' 条在跑：先停了，记录还在列表里（状态改成已取消）');
    if (sk) out.push(sk + ' 条在跑没动（清空不动运行中的）');
    if (!out.length) return '一条都没删：这些 id 可能已经不在了，刷新看看';
    return out.join('；');
  }

  // ── 任务列表 ─────────────────────────────────────────
  function statusChip(st) {
    // P130：`error` 是后端置的那一档（`failed` 是更老的一种写法），以前只认后者，
    // 于是列表行上直接露出英文 "error"——中文界面里最扎眼的一处。
    const map = { done: '完成', running: '运行中', failed: '失败', error: '失败',
                  cancelled: '已取消', queued: '排队' };
    return `<span class="chip ${esc(st)}"><span class="dot"></span>${esc(map[st] || st || '未知')}</span>`;
  }

  // P147：画幅固定在行首，单独一小标。
  // 以前它只是行上那串灰字里的一个（「3 镜 / js / 9:16 / 450/450 真渲…」），搜「画幅:9:16」
  // 筛出 54 条之后，人还得逐行瞪眼看哪条是竖的——筛对了条数，却认不出是哪几条。
  // 提成带虚线框的小标、位置固定在状态那一路，扫一眼就能分横竖。
  // P149：小标点了之后要让人看出"这 54 行是被谁筛出来的"。原来点完只有搜框里多了
  // 一行「画幅:9:16」，而行首那颗小标跟没点的时候一模一样——筛选状态只存在于输入框里，
  // 眼睛扫列表时看不见。选中态：描边变实、颜色加重、旁边点一句"就是这个画幅在筛"。
  function qArActive(ar) {
    const s = String(ar || '').trim();
    if (!s) return false;
    const v = String((typeof S === 'object' && S && S.q) || '');
    return v.indexOf('画幅:' + s) >= 0 || v.indexOf('画幅：' + s) >= 0;
  }
  function arPillHtml(ar) {
    const s = String(ar || '').trim();
    if (!s) return '';
    const m = s.match(/^(\d+)\s*:\s*(\d+)$/);
    let note = '';
    if (m) {
      const w = Number(m[1]), h = Number(m[2]);
      if (w && h) note = w > h ? '横屏' : (w < h ? '竖屏' : '方图');
    }
    // P148：小标本身是颗钉子，点一下就按这个画幅筛（再点一次撤掉）。
    // 上一批只在 title 里写"搜「画幅:9:16」只列同一画幅的那些行"——那是让人去搜框里手打，
    // 而手打要记得冒号是半角的、值要照抄。钉子该自己长得像钉子。
    const on = qArActive(s);
    return '<a class="ar-pill' + (on ? ' on' : '') + '" href="javascript:void(0)" data-arpill="' + esc(s) + '"'
      + ' title="画幅 ' + esc(s) + (note ? '（' + note + '）' : '')
      + (on ? '。正在按这个画幅筛：点一下撤掉，回到全部' : '。点一下只列这个画幅的行，再点一次撤掉')
      + '">' + esc(s) + (on ? ' ✓' : '') + '</a>';
  }

  // P130：失败那一行为什么挂，直接写在行上。
  // 以前这一步只有点开详情、翻到"问题"那一段才看得到（列表行永远四个字
  // 「失败（原因未回传）」），于是"这条为什么挂"要靠记忆和来回点。
  // 三个来源依次退让：`error`（服务端镜像的末句）→ `errors` 的最后一条 → 不画。
  // P132：复制一句话。`navigator.clipboard` 在 127.0.0.1 这种安全上下文下能用，
  // 换个部署方式（file:// 或老浏览器）就可能是空的——所以带一条 textarea 兜底。
  // 按钮上要给回执（已复制 / 复制不了），否则点完没反应，人会以为按钮是坏的。
  async function copyText(text, btn) {
    let ok = false;
    try {
      await navigator.clipboard.writeText(text);
      ok = true;
    } catch (e) { ok = false; }
    if (!ok) {
      try {
        const ta = document.createElement('textarea');
        ta.value = text;
        ta.style.position = 'fixed';
        ta.style.top = '-1000px';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        ta.select();
        ok = document.execCommand('copy');
        ta.remove();
      } catch (e) { ok = false; }
    }
    if (btn) {
      const old = btn.textContent;
      btn.textContent = ok ? '已复制' : '复制不了';
      setTimeout(() => { btn.textContent = old; }, 1200);
    }
    return ok;
  }

  function whyLine(j) {
    if (!j || j.status !== 'error') return '';
    const es = Array.isArray(j.errors) ? j.errors : [];
    const why = String(j.error || es[es.length - 1] || '').trim();
    if (!why) return '';
    // P132：原因右边挂一个「复制」——要跟人求助时不用手抄那串长原因。
    // 复制的是**完整**原因（不是行上截断到 96 字的那一版），否则抄过去的是一句残话。
    return `<div class="whyline" title="${esc(why)}"><span class="wtxt">${esc(why.slice(0, 96))}</span>`
      + `<button type="button" class="whycopy" data-why="${esc(why)}" title="复制这句话（完整原因）">复制</button></div>`;
  }

  // preItems：已经拉过的列表（批次面板的轮询会顺手把同支路的列表带过来，
  // 一份数据不发两次请求）。不传就自己拉。
  // P128：列表耗时退化告警。只读 /api/lanes/list-time（启动时量的账），不现量——
    // 现量本身要几秒，还会跟人正在看的列表抢线程，那就成了"为了查快不快而变慢"。
  // 只在"某支路比平常慢到三倍且绝对值过 300ms"时报；只看冷耗时（热耗时是缓存的产物）。
  let listTimeLoaded = false;
  const LT_LANES = ['talk', 'drama', 'codev', 'reverse', 'cut', 'persona'];
  // P129：这张小表的 HTML 抽成纯函数——它只吃 `history`（数组），输出字符串。
  // 抽出来不是为了好看，是为了能单跑：DOM 与请求都进不来，颜色分档（>1s 红、
  // >300ms 黄）就不会因为"页面上一眼看不出对错"而失效。
  function ltFoldHtml(hist, markAt) {
    hist = Array.isArray(hist) ? hist : [];
    if (!hist.length) return '';
    const lanes = LT_LANES.filter(function (l) {
      return hist.some(function (h) {
        return (h.rows || []).some(function (r) { return r.lane === l; });
      });
    });
    const cell = function (h, lane) {
      const r = (h.rows || []).filter(function (x) { return x.lane === lane; })[0];
      if (!r) return '<td style="color:var(--fg3)">—</td>';
      const ms = Number(r.cold_ms) || 0;
      const col = ms > 1000 ? 'var(--bad)' : (ms > 300 ? 'var(--gold)' : 'var(--fg2)');
      return '<td style="color:' + col + '">' + Math.round(ms) + '</td>';
    };
    const head = '<tr><th style="text-align:left">期次</th>'
      + lanes.map(function (l) { return '<th>' + esc(l) + '</th>'; }).join('')
      + '<th title="当期「全部」那条返回了多少个任务（老账没有这一列就画 –）">条数</th>'
      // P132：这一期是启动量的还是定时量的。两把尺子量出来的数不能当同一列读：
      // 启动那趟缓存全空，定时那趟可能刚有人翻过列表、缓存还有余温。
      + '<th title="启动量的（boot）/ 定时量的（timer）；老账没有这一列就画 –">怎么来的</th></tr>';
    const body = hist.slice().reverse().map(function (h) {
      const at = String(h.at || '').replace(/^\d{4}-/, '');
      // P130：条数这一列是给耗时数字配"分母"的。300 条冷读 4 秒和 30 条冷读 4 秒
      // 是两种病，只看毫秒分不出来。
      const n = (h.jobs === null || h.jobs === undefined) ? '—' : String(h.jobs);
      const src = h.src === 'timer' ? '定时' : (h.src === 'boot' ? '启动' : '—');
      // P145：从告警条点进来时，得能一眼找到"就是这一期"——表是越新在上，
      // 一屏十九行里没有这一笔，人还得自己按时间戳比对。标一行底色 + 一句「← 这一期」。
      const hit = !!(markAt && String(h.at || '') === String(markAt));
      // P148：一行就是一期，可点。表上只有五个数字（各支路多少毫秒），
      // 而"这一期到底哪条支路把总时间拖起来的"要看冷/热、条数、体积——
      // 那些都在同一份账里，点行就地摊开，不必再去翻文件。
      return '<tr data-ltrow="' + esc(String(h.at || '')) + '"'
        + ' title="点一下看这一期各支路的原始读数（冷/热、条数、体积、每条多少）"'
        + ' style="cursor:pointer' + (hit ? ';background:rgba(224,168,74,.12)' : '') + '">'
        + '<td style="text-align:left;color:var(--fg3)">' + esc(at)
        + (hit ? '<span style="color:var(--warn)"> ← 这一期</span>' : '') + '</td>'
        + lanes.map(function (l) { return cell(h, l); }).join('')
        + '<td style="color:' + (n === '—' ? 'var(--fg3)' : 'var(--fg2)') + '">' + esc(n) + '</td>'
        + '<td style="color:var(--fg3)">' + esc(src) + '</td></tr>';
    }).join('');
    // P151：整份账都没记的那两栏，在这里说一次就够（期里不再逐期念）。
    // P152：说完了得给一步——「热与条数只在最新那一份整行读数里」，那这一步就摆在话尾：
    // 点一下就地摊开最新那一期，不必再让人自己去表里找哪一行是最新的。
    const gapHead = ltGapHeadTxt(hist);
    return '<summary style="cursor:pointer;font-size:12.5px">列表耗时：近 ' + hist.length + ' 期（单位 ms，冷读）'
      + '<span style="color:var(--fg3)"> · 越新在上；红 &gt;1s、黄 &gt;300ms</span></summary>'
      + (gapHead ? '<div style="margin-top:4px;color:var(--warn);font-size:12px;line-height:1.55">'
        + esc(gapHead)
        + '<a href="javascript:void(0)" data-ltgapnewest="1"'
        + ' style="margin-left:6px;color:var(--gold);text-decoration:underline dotted;white-space:nowrap"'
        + ' title="就地摊开最新那一期（热耗与条数就记在那一份整行读数里）">去最新那一期看</a>'
        + '</div>' : '')
      + '<div style="margin-top:6px;max-height:190px;overflow:auto">'
      + '<table style="width:100%;border-collapse:collapse;font-size:12px">'
      + '<thead style="position:sticky;top:0;background:var(--card)">' + head + '</thead>'
      + '<tbody>' + body + '</tbody></table></div>';
  }
  // P148：表上点一行摊出来的东西。表里那一行只有五个数字（各支路多少毫秒），
  // 而"这一期到底是条数多了、还是每条真的慢了"要冷/热、条数、体积摆在一起才判得出——
  // 这些都在同一份账里，点行就地摊开，不必再让人去翻文件。
  // P149：这一期"热"或"条数"是破折号时，得说一句为什么缺。破折号本身有两种含义——
  // 那时候的账还没这一列，和这一趟根本没量到——什么都不说，读的人只会当成"热读是 0"，
  // 于是"热也有 15 秒"和"热没量"在他眼里是一回事。
  // P150：说明里补判据。"这一期的账里还没有这一列"是转述，人凭什么信？把账本身的口子开给他——
  // 这一期之后有几期、其中几期都带着这一列。看一眼就知道是"那之后才记的"，不是嘴说的。
  function ltHasKey(h, key) {
    const rs = (h && h.rows) || [];
    return rs.some(function (r) { return r && Object.prototype.hasOwnProperty.call(r, key); });
  }
  function ltRowGapWhy(h, hist) {
    const hs = Array.isArray(hist) ? hist : [];
    const at = String((h && h.at) || '');
    if (!at || !hs.length) return '';
    const idx = hs.findIndex(function (x) { return String((x && x.at) || '') === at; });
    if (idx < 0) return '';
    const newer = hs.slice(idx + 1);
    if (!newer.length) return '（这一期已经是最新一期，没别的期可比）';
    const withHot = newer.filter(function (x) { return ltHasKey(x, 'hot_ms'); }).length;
    const n = newer.length;
    if (withHot >= n) return '（判据：它之后的 ' + n + ' 期，每期都有这一列——是那之后才记的）';
    if (withHot > 0) return '（判据：它之后的 ' + n + ' 期里有 ' + withHot + ' 期带这一列——是后来才补上的）';
    return '（判据：它之后的 ' + n + ' 期也都还没这一列）';
  }
  // P151：整份账都没有这两栏时，那句解释不该每期念一遍——二十期就是二十遍噪音。
  // 改成在表头说一次（ltFoldHtml 顶上那行小字），期里彻底不再说。
  function ltGapHeadTxt(hist) {
    const hs = Array.isArray(hist) ? hist : [];
    if (!hs.length) return '';
    const noHot = !hs.some(function (x) { return ltHasKey(x, 'hot_ms'); });
    const noJobs = !hs.some(function (x) { return ltHasKey(x, 'jobs'); });
    if (noHot && noJobs) {
      return '这份逐期账里「热耗时」和「这一路当期多少条」两栏都还没开始记'
        + '（不是零，是没有这一栏）——点某一期摊开时不再每期重复这句；'
        + '表头那个「条数」是整份列表的条数、不是这一路的，热与条数只在最新那一份整行读数里。';
    }
    if (noHot) {
      return '这份逐期账里还没有「热耗时」这一栏（不是零，是没有这一栏）'
        + '——点某一期摊开时不再每期重复这句。';
    }
    if (noJobs) {
      return '这份逐期账里还没有「这一路当期多少条」这一栏'
        + '（表头那个「条数」是整份列表的条数）——点某一期摊开时不再每期重复这句。';
    }
    return '';
  }
  function ltRowGapTxt(h, hist) {
    const rows = (h && Array.isArray(h.rows)) ? h.rows : [];
    const list = rows.filter(function (r) { return r && r.lane; });
    if (!list.length) return '';
    let noHotKey = 0, hotZero = 0, noJobsKey = 0;
    list.forEach(function (r) {
      if (!Object.prototype.hasOwnProperty.call(r, 'hot_ms')) noHotKey += 1;
      else if (!(Number(r.hot_ms) > 0)) hotZero += 1;
      if (!Object.prototype.hasOwnProperty.call(r, 'jobs')) noJobsKey += 1;
    });
    const n = list.length;
    const hs = Array.isArray(hist) ? hist : [];
    // P150：整份账都不带这两栏时，别每期都念一遍长的——那会读成人以为"这一期特殊"。
    // P151：连短句也不在期里念了，全部收到表头（ltGapHeadTxt）去说一次。
    const neverHot = hs.length > 0 && !hs.some(function (x) { return ltHasKey(x, 'hot_ms'); });
    const neverJobs = hs.length > 0 && !hs.some(function (x) { return ltHasKey(x, 'jobs'); });
    const silentHot = (noHotKey === n && neverHot);
    const silentJobs = (noJobsKey === n && neverJobs);
    const parts = [];
    if (!silentHot) {
      if (noHotKey === n) {
        parts.push('这一期的账里还没有「热耗时」这一列（记的时候只量了冷读），不是热读慢成 0'
          + ltRowGapWhy(h, hist));
      } else if (hotZero === n) parts.push('这一期没量到热耗时：量的时候缓存本来就是空的，热读直接跳过了');
      else if (hotZero) parts.push('有 ' + hotZero + ' 条支路没量到热耗时（那一趟缓存已经空了）');
    }
    if (!silentJobs) {
      if (noJobsKey === n) {
        parts.push((neverJobs ? '各支路「这一路当期多少条」这份账里没记'
          : '各支路「这一路当期多少条」也没记：老账只存了耗时，没存支路条数')
          + '（表头那一栏「条数」是整份列表的条数，不是这一路的）');
      } else if (noJobsKey) {
        parts.push('有 ' + noJobsKey + ' 条支路没记条数（老账里没有这一栏）');
      }
    }
    return parts.length ? parts.join('；') + '。' : '';
  }
  function ltRowDetailHtml(hist, at) {
    const hs = Array.isArray(hist) ? hist : [];
    const want = String(at || '');
    const h = hs.filter(function (x) { return String((x && x.at) || '') === want; })[0];
    if (!h) return '';
    const rows = Array.isArray(h.rows) ? h.rows : [];
    if (!rows.length) return '';
    const src = h.src === 'timer' ? '定时量的' : (h.src === 'boot' ? '启动量的' : '不知道哪一趟量的');
    const njob = (h.jobs === null || h.jobs === undefined) ? '' : ('，当期列表 ' + Number(h.jobs) + ' 条');
    const fmtMs = function (v) {
      const n = Number(v);
      if (!(n > 0)) return '—';
      return n >= 1000 ? (n / 1000).toFixed(2) + ' 秒' : Math.round(n) + 'ms';
    };
    const fmtSize = function (v) {
      const n = Number(v);
      if (!(n > 0)) return '';
      return n >= 1048576 ? (n / 1048576).toFixed(1) + ' MB' : Math.round(n / 1024) + ' KB';
    };
    const body = LT_LANES.filter(function (l) {
      return rows.some(function (r) { return r && r.lane === l; });
    }).map(function (l) {
      const r = rows.filter(function (x) { return x && x.lane === l; })[0] || {};
      const cold = Number(r.cold_ms) || 0;
      const hot = Number(r.hot_ms) || 0;
      const nj = Number(r.jobs) || 0;
      const per = (cold > 0 && nj > 0) ? (cold / nj) : 0;
      // P149：支路名也是颗钉子。看完"这一期谁慢"，下一个动作往往是"那这一路最近怎么样"——
      // 原来只能自己回到支路条去点，等于把刚看到的那条线断在这儿。点了就切过去。
      // P150：切过去要丢掉这一屏（页面重画），有时候人只是想先看这一路近几期再决定去不去。
      // 所以名字后面再挂一颗「近 5 期」，就地在这一行下面列出来，不跳。
      const laneCell = '<a href="javascript:void(0)" class="pv-seek" data-ltsetlane="' + esc(l) + '"'
        + ' style="color:inherit;text-decoration:underline dotted"'
        + ' title="切到「' + esc(laneName(l)) + '」支路，看这一路最近怎么样">' + esc(laneName(l)) + '</a>'
        + ' <a href="javascript:void(0)" class="pv-seek" data-ltlanehist="' + esc(l) + '"'
        + ' style="color:var(--fg4);text-decoration:underline dotted;font-size:11px"'
        + ' title="不切支路，就在这一行下面列出「' + esc(laneName(l)) + '」最近 5 期：冷、热、条数、每条">近 5 期</a>';
      return '<div>' + laneCell + '　冷 ' + fmtMs(cold) + ' · 热 ' + fmtMs(hot)
        + (nj ? ' · ' + nj + ' 条' : ' · 条数没记')
        + (per ? ' · 每条 ' + per.toFixed(2) + 'ms' : '')
        + (fmtSize(r.bytes) ? ' · ' + fmtSize(r.bytes) : '')
        + '</div>';
    }).join('');
    const gap = ltRowGapTxt(h, hs);
    return '<div style="margin:4px 0 2px;padding:6px 8px;border-left:2px solid var(--line2);'
      + 'font-size:12px;color:var(--fg3);line-height:1.6">'
      + '<div style="color:var(--fg2);margin-bottom:2px">这一期（' + esc(want.replace(/^\d{4}-/, ''))
      + '，' + esc(src) + esc(njob) + '）各支路原始读数：</div>'
      + body
      + '<div style="margin-top:3px;color:var(--fg4)">冷 = 缓存空时量的，热 = 缓存还在时量的；'
      + '「每条」是冷耗时除以条数；支路名能点，点了切过去；「近 5 期」就在这一行下面摊开'
      + '（那一层里行也能点，就地摊开那一期；左边「对比」选两期出差值）。'
      + '再点这一行收起。</div>'
      + (gap ? '<div style="margin-top:2px;color:var(--warn)">' + esc(gap) + '</div>' : '')
      + '</div>';
  }
  let ltRowOn = '';
  function ltRowPick(at, tr) {
    const a = String(at || '');
    const table = tr && tr.closest ? tr.closest('table') : null;
    const host = table && table.parentNode ? table.parentNode : null;
    if (!host || !host.parentNode) return '';
    const old = host.nextElementSibling;
    // 用 className 认自己那块，不用 classList：判断要能在测试桩里跑（桩上没有 classList），
    // 而且真 DOM 里 className 就是字符串，够用。
    const isMine = !!(old && String(old.className || '').indexOf('lt-row-detail') >= 0);
    const wasSame = !!(isMine && String(old.dataset.at || '') === a && !old.hidden);
    if (isMine) old.remove();
    ltRowOn = '';
    if (wasSame) return '';
    const box = document.createElement('div');
    box.className = 'lt-row-detail';
    box.dataset.at = a;
    box.innerHTML = ltRowDetailHtml((S.ltDoc || {}).history, a);
    box.hidden = !box.innerHTML;
    host.parentNode.insertBefore(box, host.nextSibling);
    // P149：摊开块里支路名那颗钉子（块是新建的，每趟都得重绑）
    if (box.querySelectorAll) {
      box.querySelectorAll('[data-ltsetlane]').forEach(function (a) {
        a.onclick = function (ev) {
          if (ev && ev.stopPropagation) ev.stopPropagation();
          ltLanePick(String(a.dataset.ltsetlane || ''));
          return false;
        };
      });
      // P150：同一行那颗「近 5 期」（就地摊开，不切支路）
      box.querySelectorAll('[data-ltlanehist]').forEach(function (a) {
        a.onclick = function (ev) {
          if (ev && ev.stopPropagation) ev.stopPropagation();
          ltLaneHistPick(String(a.dataset.ltlanehist || ''), a);
          return false;
        };
      });
    }
    ltRowOn = a;
    return a;
  }
  // P149：从"这一期谁慢"跳到"这一路最近怎么样"。已经在这条支路上就不跳（页面会重画，
  // 人就丢了刚摊开的那块），回一句"已经在 talk 了"更省事。
  function ltLanePick(lane) {
    const ln = String(lane || '');
    if (!ln) return '';
    if (String(S.lane || '') === ln) {
      jobNote('已经在「' + laneName(ln) + '」这一路了，不用再切。', 'ok');
      return '';
    }
    if (typeof switchLane === 'function') switchLane(ln);
    return ln;
  }
  // P150：第二层——"就近看这一路近 5 期"。这一期是 1.00 秒，是突然坏的还是一直这么慢？
  // 上一条钉子会切走支路（整屏重画，刚摊开的这块就丢了），所以补一条不跳的：
  // 点「近 5 期」，就在这一行下面列出这一路最近 5 期的冷 / 热 / 条数 / 每条，当前这一期标出来。
  function ltLaneHistTxt(lane, at, one) {
    const ln = String(lane || '');
    if (!ln) return '';
    const cold = Number(one && one.cold_ms) || 0;
    const hot = Number(one && one.hot_ms) || 0;
    const nj = Number(one && one.jobs) || 0;
    const per = (cold > 0 && nj > 0) ? (cold / nj) : 0;
    const fmt = function (v) {
      const n = Number(v);
      if (!(n > 0)) return '—';
      return n >= 1000 ? (n / 1000).toFixed(2) + ' 秒' : Math.round(n) + 'ms';
    };
    const when = String(at || '');
    return esc(when.replace(/^\d{4}-/, '')) + '　冷 ' + fmt(cold) + ' · 热 ' + fmt(hot)
      + (nj ? ' · ' + nj + ' 条' : ' · 条数没记')
      + (per ? ' · 每条 ' + per.toFixed(2) + 'ms' : '');
  }
  // 返回 {txt, list}：txt 是这一段话，list 是"这一路一期一期"的行（越新在上）。
  // P150：取的是"这一期 + 它之前 4 期"，不是"最近 5 期"——点了 12-30 00:04 却在面板里
  // 找不到这一期，那这一块就白摊了。这一期不在账里（老账没有这一路）时才退最近 5 期。
  function ltLaneHistRows(lane, hist, at) {
    const ln = String(lane || '');
    const hs = Array.isArray(hist) ? hist : [];
    const out = [];
    hs.forEach(function (h) {
      const one = ((h && h.rows) || []).filter(function (x) { return x && x.lane === ln; })[0];
      if (!one) return;
      out.push({ at: String((h && h.at) || ''), one: one });
    });
    if (!out.length) return [];
    const cur = String(at || '');
    // 取"这一期 + 它之前 4 期"；前面不够就从后面补（这一期常是最早的一期，前面没有了）
    let s = Math.max(0, out.length - 5), e = out.length;
    if (cur) {
      const idx = out.findIndex(function (r) { return r.at === cur; });
      if (idx >= 0) {
        s = Math.max(0, idx - 4);
        e = idx + 1;
        if (e - s < 5) e = Math.min(out.length, s + 5);
        if (e - s < 5) s = Math.max(0, e - 5);
      }
    }
    const tail = out.slice(s, e).reverse();
    // P152：one 一起带出去——每一行要跟"这一期"比差多少，得拿得到那条原始读数。
    return tail.map(function (r) {
      return { at: r.at, one: r.one, txt: ltLaneHistTxt(ln, r.at, r.one) };
    });
  }
  // P151：两期对比。选满两期就把差值直接算出来——"从 10.08 秒回到 944ms"
  // 让看的人自己减，一次两次还行，连着看几屏就懒了，最后又变成"感觉一下"。
  let ltCmpAt = [];
  // P152：两期是"差多少"，三期以上才看得出"是不是一路在涨"。上限放到 4 期：
  // 再多一块面板里铺不下，而且第 5 个点往往已经是三个月前的数，混进来反而看不清。
  const LT_CMP_MAX = 4;
  function ltCmpPinsHtml(at) {
    const a = String(at || '');
    const on = ltCmpAt.indexOf(a) >= 0;
    return '<a href="javascript:void(0)" data-ltcmp="' + esc(a) + '"'
      + ' style="color:' + (on ? 'var(--gold)' : 'var(--fg4)')
      + ';text-decoration:underline dotted;font-size:11px;margin-right:6px"'
      + ' title="选两期以上对比冷耗时（选满两期就在块尾出差值；选到三期看走势）">' + (on ? '已选' : '对比') + '</a>';
  }
  // P152：「近 5 期」里每一行都直接标出与"这一期"的差——原来要钉两期才出数，
  // 而这里每一行与那一期之间的差本来就是现成的，白让人多点两下。
  function ltVsCurTxt(one, curOne) {
    if (!one || !curOne) return '';
    const a = Number(one.cold_ms) || 0, b = Number(curOne.cold_ms) || 0;
    if (!(a > 0) || !(b > 0)) return '';
    const d = b - a;
    const ad = Math.abs(d);
    if (!(ad > 0.5)) return '· 和这一期一样';
    const fmt = function (v) { return v >= 1000 ? (v / 1000).toFixed(2) + ' 秒' : Math.round(v) + 'ms'; };
    const r = Math.max(a, b) / Math.min(a, b);
    // 倍数是给"差得离谱"用的：1.2 倍以下（比如 800ms 对 900ms）说倍数只是噪音。
    return '· 比这一期' + (d > 0 ? '快 ' : '慢 ') + fmt(ad) + (r >= 1.2 ? '（' + r.toFixed(1) + ' 倍）' : '');
  }
  // P153：只有"比这一期"还不够——这一期自己也可能是个偶然。人真正要判断的是
  // "这几期是不是都比这一路平常慢"。平常取这一路历次冷读的中位数（比平均数抗一两条探针）。
  function ltNormMs(hist, lane) {
    const ln = String(lane || '');
    if (!ln) return 0;
    const vals = (Array.isArray(hist) ? hist : []).map(function (h) {
      const r = ((h && h.rows) || []).filter(function (x) { return x && x.lane === ln; })[0];
      const n = r ? Number(r.cold_ms) : 0;
      return n > 0 ? n : 0;
    }).filter(function (n) { return n > 0; }).sort(function (a, b) { return a - b; });
    if (vals.length < 2) return 0;
    const k = vals.length;
    return k % 2 ? vals[(k - 1) / 2] : (vals[k / 2 - 1] + vals[k / 2]) / 2;
  }
  // P158：中位数是几期算出来的，得跟着一起写。三期算出来的中位数和十四期算出来的
  // 摆在一起看着一样，人却会当成同一个"平常"。
  function ltNormN(hist, lane) {
    const ln = String(lane || '');
    if (!ln) return 0;
    return (Array.isArray(hist) ? hist : []).filter(function (h) {
      const r = ((h && h.rows) || []).filter(function (x) { return x && x.lane === ln; })[0];
      return r && Number(r.cold_ms) > 0;
    }).length;
  }
  // 行尾那句「是平常的几倍」。平常值已经在块标题里说过一次，这里只说倍数，不再重复数字。
  function ltVsNormTxt(one, normMs) {
    const v = one ? Number(one.cold_ms) : 0;
    const mid = Number(normMs);
    if (!(v > 0) || !(mid > 0)) return '';
    const r = Math.max(v, mid) / Math.min(v, mid);
    if (r < 1.2) return '· 和这一路平时差不多';
    return '· 是这一路平常的 ' + r.toFixed(1) + ' 倍';
  }
  // P152：两期只看得出"差多少"，三期才看得出"是不是一路在涨"。所以这里收 2～4 期：
  // 两期照旧（那句话是人已经认熟的），三期以上多给一句走势——中间有没有回落，
  // 光看首尾会被"涨了又回来了"骗过去。
  function ltCmpTxt(lane, hist, a1, a2, a3, a4) {
    const hs = Array.isArray(hist) ? hist : [];
    const pick = function (at) {
      const want = String(at || '');
      if (!want) return null;
      const h = hs.filter(function (x) { return String((x && x.at) || '') === want; })[0];
      if (!h) return null;
      const r = (h.rows || []).filter(function (x) { return x && x.lane === String(lane || ''); })[0];
      if (!r) return null;
      const cold = Number(r.cold_ms) || 0;
      if (!(cold > 0)) return null;
      return { at: want, cold: cold };
    };
    const fmt = function (v) {
      return v >= 1000 ? (v / 1000).toFixed(2) + ' 秒' : Math.round(v) + 'ms';
    };
    const shortAt = function (s) { return String(s || '').replace(/^\d{4}-/, ''); };
    const seq = [];
    [a1, a2, a3, a4].forEach(function (x) {
      const one = pick(x);
      if (one) seq.push(one);
    });
    if (seq.length < 2) return '';
    seq.sort(function (x, y) { return x.at < y.at ? -1 : (x.at > y.at ? 1 : 0); });
    const older = seq[0], newer = seq[seq.length - 1];
    const d = newer.cold - older.cold;
    const ad = Math.abs(d);
    const ratio = older.cold > 0 ? (Math.max(newer.cold, older.cold) / Math.min(newer.cold, older.cold)) : 0;
    const fmtDelta = function (x, y) {
      const dd = y.cold - x.cold;
      const rr = (x.cold > 0 && y.cold > 0) ? (Math.max(y.cold, x.cold) / Math.min(y.cold, x.cold)) : 0;
      return (dd > 0 ? '慢了 ' : (dd < 0 ? '快了 ' : '一样'))
        + (dd === 0 ? '' : fmt(Math.abs(dd)) + (rr >= 1.2 ? '（' + rr.toFixed(1) + ' 倍）' : ''));
    };
    if (seq.length === 2) {
      return '两期对比：' + shortAt(older.at) + ' 冷 ' + fmt(older.cold)
        + ' → ' + shortAt(newer.at) + ' 冷 ' + fmt(newer.cold)
        + (d > 0 ? '，慢了 ' : (d < 0 ? '，快了 ' : '，一样'))
        + (d === 0 ? '' : fmt(ad) + (ratio >= 1.2 ? '（' + ratio.toFixed(1) + ' 倍）' : '')) + '。';
    }
    const steps = [];
    for (let i = 1; i < seq.length; i++) steps.push(seq[i].cold - seq[i - 1].cold);
    const nUp = steps.filter(function (v) { return v > 0; }).length;
    const nDown = steps.filter(function (v) { return v < 0; }).length;
    const trend = (nDown === 0 && nUp > 0) ? '中间每一段都在涨，是一路涨上来的'
      : ((nUp === 0 && nDown > 0) ? '中间每一段都在落，是一路好下来的'
        : (nUp && nDown ? ('中间有涨有落（' + nUp + ' 段涨、' + nDown + ' 段落），不是一路走')
          : '中间没有变化'));
    // P153：走势说完再点一句"最慢的是哪一期"。三期以上铺一串箭头，人眼扫不出
    // "最坏那一下在哪"；而最坏那一下往往才是要修的那一次。
    const slow = seq.reduce(function (m, x) { return x.cold > m.cold ? x : m; }, seq[0]);
    const slowRate = slow.cold / newer.cold;
    const slowTxt = (slow.at === newer.at)
      ? '最慢的就是最后那期自己（' + fmt(slow.cold) + '），后面没有比它更糟的'
      : '最慢是 ' + shortAt(slow.at) + ' 的 ' + fmt(slow.cold) + '，比最后那期慢 '
        + fmt(slow.cold - newer.cold) + (slowRate >= 1.2 ? '（' + slowRate.toFixed(1) + ' 倍）' : '');
    return seq.length + ' 期对比：' + seq.map(function (x) { return shortAt(x.at) + ' 冷 ' + fmt(x.cold); }).join(' → ')
      + '；从 ' + fmt(older.cold) + ' 到 ' + fmt(newer.cold) + '，' + fmtDelta(older, newer)
      + '——' + trend + '。' + slowTxt + '。';
  }
  // P154：上一批只在块尾点名"最慢是哪一期"，人看完还得自己回头找那一行、点它的「对比」。
  // 这里把那一期算出来，直接在块尾给一颗手，点一下就把最慢那期钉进对比。
  //
  // P154 取证时改过一版口径：块尾那句"最慢"（ltCmpTxt）只讲**已选这几期里**的最慢，
  // 于是"最慢那期"永远在对比里，那颗手也就永远只剩一句"已经在对比里了"——点不动。
  // 现在这颗手取的是**整份账里**这一路最慢的那一期（不看已选了哪几期），
  // 这样它才常常在对比之外，点一下才有东西可钉；文案里也明说"全账"，
  // 跟块尾那句"（这几期对比里）最慢是…"不至于读成同一件事。
  function ltCmpSlowest(lane, hist) {
    const hs = Array.isArray(hist) ? hist : [];
    const ln = String(lane || '');
    const seq = [];
    hs.forEach(function (h) {
      const at = String((h && h.at) || '');
      if (!at) return;
      const r = ((h && h.rows) || []).filter(function (y) { return y && y.lane === ln; })[0];
      const cold = r ? (Number(r.cold_ms) || 0) : 0;
      if (!(cold > 0)) return;
      seq.push({ at: at, cold: cold });
    });
    if (seq.length < 3) return '';
    let slow = seq[0];
    seq.forEach(function (x) { if (x.cold > slow.cold) slow = x; });
    return slow.at;
  }
  // P155：读某一路在某一期的冷读（账里没有这一格就返 0）。
  // 钉最慢那期的手上要带读数——「全账最慢那期（10:31:32）」看不出到底多慢，
  // 带上「16.64 秒」才知道值不值得钉。
  function ltColdOf(lane, hist, at) {
    const ln = String(lane || ''), a = String(at || '');
    const hs = Array.isArray(hist) ? hist : [];
    for (let i = 0; i < hs.length; i += 1) {
      const h = hs[i];
      if (!h || String(h.at || '') !== a) continue;
      const r = (h.rows || []).filter(function (y) { return y && y.lane === ln; })[0];
      return r ? (Number(r.cold_ms) || 0) : 0;
    }
    return 0;
  }
  function ltSlowPin(at, box) {
    const a = String(at || '');
    if (!a || !box) return '';
    if (ltCmpAt.indexOf(a) >= 0) return '';
    // P155：对比满了要挤掉最早选的那一期；如果被挤掉的正是"这一期"（块尾那句话的参照），
    // 钉完就变成"拿这一期跟自己比"，块尾会自己拆台。所以先拦，让人自己取消一期。
    const keep = String((box.dataset && box.dataset.at) || '');
    const willKick = (ltCmpAt.length + 1 > LT_CMP_MAX) ? String(ltCmpAt[0] || '') : '';
    if (willKick && keep && willKick === keep) {
      // P156：别只说"点掉另一期"——对比里挂着三四期，人还得自己挑一期来取消。
      // 这一期排在最前（最早的），那就点名次早的那一期：点掉它，这一期就往前挪一格，
      // 再钉就不会把自己挤掉。给名字，不给"另一期"。
      const next = String(ltCmpAt[1] || '');
      const short = function (s) { return String(s || '').replace(/^\d{4}-/, ''); };
      jobNote('钉这一期会把「这一期」（' + short(keep)
        + '）挤出去，块尾那句就没参照了；'
        + (next ? ('先点掉对比里最早的「' + short(next) + '」那一期（点那颗「已选」），再钉。')
          : ('先在对比里点掉一期，再钉。')), 'warn');
      return '';
    }
    ltCmpAt.push(a);
    let kicked = '';
    while (ltCmpAt.length > LT_CMP_MAX) kicked = ltCmpAt.shift();
    box.innerHTML = ltLaneHistHtml(box.dataset.lane, (S.ltDoc || {}).history,
      String(box.dataset.at || ''));
    ltWireLaneHist(box);
    const short = function (s) { return String(s || '').replace(/^\d{4}-/, ''); };
    jobNote('把全账最慢那期 ' + short(a) + ' 钉进对比了'
      + (kicked ? '（挤掉了 ' + short(kicked) + '，对比最多 ' + LT_CMP_MAX + ' 期）' : '')
      + '——现在 ' + ltCmpAt.length + ' 期，块尾那句话跟着重算了。', 'ok');
    return a;
  }
  function ltLaneHistHtml(lane, hist, at) {
    const ln = String(lane || '');
    const rows = ltLaneHistRows(ln, hist, at);
    if (!rows.length) return '';
    // P155：这块要报一个毫秒读数（手上带的"这期到底多慢"）。
    // 原先这里靠 ltLanesDiffHtml 里的局部 fmt 借不到（各自的函数域），一用就抛异常，
    // 整个「近 5 期」都出不来——所以就地定一份，口径与其它几处一致。
    const fmt = function (v) { return v >= 1000 ? (v / 1000).toFixed(2) + ' 秒' : Math.round(v) + 'ms'; };
    const cur = String(at || '');
    // P152：这一行差多少要跟"这一期"比，所以先把这一期这一路的读数取出来。
    const curOne = (function () {
      if (!cur) return null;
      const h = (Array.isArray(hist) ? hist : []).filter(function (x) {
        return String((x && x.at) || '') === cur;
      })[0];
      if (!h) return null;
      return ((h.rows || []).filter(function (x) { return x && x.lane === ln; })[0]) || null;
    })();
    // P151：名单里每一行也能点——点了就地摊开"这一期各支路原始读数"。
    // 原来这一层只负责"列出来"，想看某一期的细节还得回上面那张表去找那一行。
    // P153：这一路的"平常"（历次冷读中位数）算一次，标在块标题上，行尾只说倍数。
    const normMs = ltNormMs(hist, ln);
    const normN = ltNormN(hist, ln);
    const body = rows.map(function (r) {
      const isCur = String(r.at) === cur;
      // P152：每行末尾直接与"就是这一期"比一下（这一期那一行自己不比）。
      // P153：再补一句它是这一路平常的几倍——"比这一期慢"只说明相对这一期，
      // 说不出"这一路本来就这个量级吗"。
      const vs = isCur ? '' : ltVsCurTxt(r.one, curOne);
      const vsn = isCur ? '' : ltVsNormTxt(r.one, normMs);
      // P157：这一期那一行要在五行里一眼认出来。原来只在行尾缀一句「（就是这一期）」，
      // 五行长度不一，得一行行读到底才找得到。行首加一个金点、左侧带一道金边，
      // 竖着扫一遍就看得出它在第几行。
      return '<div data-ltlaneat="' + esc(r.at) + '" style="cursor:pointer'
        + (isCur ? ';color:var(--fg1);border-left:2px solid var(--gold);padding-left:5px;margin-left:-7px'
          : '') + '"'
        + (isCur ? ' data-ltcur="1"' : '')
        + ' title="点一下就地摊开这一期各支路原始读数（冷/热、条数、体积）">'
        + (isCur ? '<span style="color:var(--gold)">●</span> ' : '')
        + ltCmpPinsHtml(r.at) + r.txt
        + (isCur ? '　<span style="color:var(--gold)">这一期</span>' : '')
        + (vs ? '　<span style="color:var(--fg4)">' + esc(vs) + '</span>' : '')
        + (vsn ? '　<span style="color:var(--fg4)">' + esc(vsn) + '</span>' : '') + '</div>';
    }).join('');
    // 逐期账的老行只有冷读，热与条数都在最新那一份整行里。「热 —」占多数时得说一句，
    // 否则人以为这几趟的热读都没量到。
    const nHot = rows.filter(function (r) {
      return (hist || []).some(function (x) {
        return String((x && x.at) || '') === r.at && ltHasKey(x, 'hot_ms');
      });
    }).length;
    const hotNote = nHot === 0
      ? '这几期是逐期账的老行，只记了冷读（热与条数只在最新那一份整行里）；'
      : (nHot < rows.length
        ? '带「热 —」的那几行是逐期账的老行：热与条数只在最新那一份整行里记；'
        : '');
    const cmpTxt = ltCmpTxt(ln, hist, ltCmpAt[0], ltCmpAt[1], ltCmpAt[2], ltCmpAt[3]);
    // P154：块尾点名"最慢是哪一期"之后给一颗手，点一下直接把它钉进对比；
    // 已经在对比里就不再给手（免得看着能点、点下去是取消，反着来）。
    // 这颗手取的是**整份账里**这一路最慢的那一期（见 ltCmpSlowest 的注释）：
    // 块尾那句只讲已选这几期，两句话不是一回事，所以文案里把"全账"写出来。
    const slowAt = (typeof ltCmpSlowest === 'function') ? ltCmpSlowest(ln, hist) : '';
    // P155：手上带读数。只说「全账最慢那期（10:31:32）」看不出多慢，
    // 带上「· 16.64 秒」才知道这一钉值不值。
    const slowCold = slowAt ? ltColdOf(ln, hist, slowAt) : 0;
    const slowTag = slowAt
      ? (esc(String(slowAt).replace(/^\d{4}-/, '')) + (slowCold > 0 ? ' · ' + esc(fmt(slowCold)) : ''))
      : '';
    const slowHand = !slowAt ? ''
      : (ltCmpAt.indexOf(slowAt) >= 0
        ? '<div style="margin-top:2px;color:var(--fg4)">全账最慢那期（'
          + slowTag + '）已经在对比里了</div>'
        : '<div style="margin-top:2px"><a href="javascript:void(0)" data-ltslowat="' + esc(slowAt) + '"'
          + ' style="color:var(--gold)"'
          + ' title="把整份账里最慢那一期直接钉进对比，块尾那句话跟着重算">'
          + '把全账最慢那期（' + slowTag + '）钉进对比</a></div>');
    // P157：这块的窗口是"这一期 + 往前 4 期"（见 ltLaneHistRows），所以它未必是"最近 5 期"——
    // 从「全账最慢那期」点进来时，这一期之后往往还有好几期没列在这里。
    // 标题一律写「最近 5 期」会让人以为这就是最新的五趟，把新出现的慢漏过去。
    // 同理，顶上那句也不能再说"最近一期"——它只是这一段最上面那一行。
    // P158：这一块原来钉死在"这一期"上——报一句「后面还有 7 期没列在这」就完了，
    // 给了数不给路。现在块自己能顺着时序左右挪：往旧一期 / 往新一期各一颗手，
    // 挪过去就重画这一块（不换屏、不切支路），标题里的"这一段"跟着换。
    const scope = (function () {
      if (!cur) return { newerN: 0, nextAt: '', prevAt: '' };
      const all = (Array.isArray(hist) ? hist : []).filter(function (x) {
        return ((x && x.rows) || []).some(function (r) { return r && r.lane === ln; });
      });
      const i = all.findIndex(function (x) { return String((x && x.at) || '') === cur; });
      if (i < 0) return { newerN: 0, nextAt: '', prevAt: '' };
      return {
        newerN: all.length - i - 1,
        nextAt: (i + 1 < all.length) ? String((all[i + 1] && all[i + 1].at) || '') : '',
        prevAt: (i > 0) ? String((all[i - 1] && all[i - 1].at) || '') : '',
      };
    })();
    const newerN = scope.newerN;
    const nextAt = scope.nextAt;
    const prevAt = scope.prevAt;
    // P156：顶上先给一句"最近一次比平常差多少"。原来要靠人把每行尾的倍数扫一遍、
    const newNote = (function () {
      const top = rows[0];
      if (!top || !(normMs > 0)) return '';
      const v = Number(top.one && top.one.cold_ms) || 0;
      if (!(v > 0)) return '';
      const r = Math.max(v, normMs) / Math.min(v, normMs);
      const short0 = function (s) { return String(s || '').replace(/^\d{4}-/, ''); };
      const topWord = (newerN > 0 ? '这一段最新一期' : '最近一期');
      if (!(r >= 1.2)) return topWord + '（' + short0(top.at) + ' 冷 ' + fmt(v) + '）和这一路平常差不多';
      return topWord + '（' + short0(top.at) + ' 冷 ' + fmt(v) + '）比平常'
        + (v > normMs ? '慢 ' : '快 ') + fmt(Math.abs(v - normMs))
        + '（' + r.toFixed(1) + ' 倍）';
    })();
    const headScope = newerN > 0
      ? ('这一段 ' + rows.length + ' 期（这一期 + 往前最多 4 期；这一期之后还有 ' + newerN + ' 期没列在这）')
      : ('这一路最近 ' + rows.length + ' 期（越新在上'
        + (rows.length < 5 ? '；账里这一路就这些期' : '') + '）');
    return '<div style="margin:3px 0 2px 14px;padding:5px 8px;border-left:2px dashed var(--line2);'
      + 'font-size:12px;color:var(--fg3);line-height:1.6">'
      + '<div style="color:var(--fg2);margin-bottom:2px">「' + esc(laneName(ln)) + '」' + esc(headScope)
      + (normMs > 0 ? '；这一路平常 ' + (normMs >= 1000 ? (normMs / 1000).toFixed(2) + ' 秒' : Math.round(normMs) + 'ms')
        + '（历次中位数，' + normN + ' 期' + (normN < 5 ? '；才这么几期，别当准数' : '') + '）' : '')
      + (prevAt ? '　<a href="javascript:void(0)" data-ltgoat="' + esc(prevAt) + '"'
        + ' style="color:var(--gold);text-decoration:underline dotted;font-size:11px"'
        + ' title="把这一块挪到更旧的那一期（顺着时序往回走，不用回上面那张表重找）">往旧一期（'
        + esc(String(prevAt).replace(/^\d{4}-/, '')) + '）</a>' : '')
      + (nextAt ? '　<a href="javascript:void(0)" data-ltgoat="' + esc(nextAt) + '"'
        + ' style="color:var(--gold);text-decoration:underline dotted;font-size:11px"'
        + ' title="把这一块挪到更新的一期（顺着时序往后走，不用回上面那张表重找）">往新一期（'
        + esc(String(nextAt).replace(/^\d{4}-/, '')) + '）</a>' : '')
      + '：</div>'
      + (newNote ? '<div style="color:var(--fg4)">' + esc(newNote) + '</div>' : '')
      + body
      + '<div data-ltcmprow="1" style="margin-top:3px;color:var(--gold)">' + esc(cmpTxt) + '</div>'
      + slowHand
      + '<div style="margin-top:3px;color:var(--fg4)">' + hotNote
      + '这一期是突然坏的还是一直这么慢，看这几行比看一句「4.4 倍」准；'
      + '行能点（就地摊开那一期）；左边「对比」选两期出差值，选到三四期就看走势。再点「近 5 期」收起。</div></div>';
  }
  // 块里的三颗钉子：左侧「对比」、行本身（摊开该期读数）、外层的「近 5 期」退出。
  // 每次重画都得重绑——不绑的话看着能点、点了没反应。
  function ltWireLaneHist(box) {
    if (!box || !box.querySelectorAll) return 0;
    let n = 0;
    box.querySelectorAll('[data-ltcmp]').forEach(function (a) {
      a.onclick = function (ev) {
        if (ev && ev.stopPropagation) ev.stopPropagation();
        ltCmpPick(String(a.dataset.ltcmp || ''), box);
        return false;
      };
      n += 1;
    });
    box.querySelectorAll('[data-ltlaneat]').forEach(function (div) {
      div.onclick = function (ev) {
        if (ev && ev.stopPropagation) ev.stopPropagation();
        ltHistAtPick(String(div.dataset.ltlaneat || ''), div);
        return false;
      };
      n += 1;
    });
    // P154：块尾那颗「把最慢那期钉进对比」
    box.querySelectorAll('[data-ltslowat]').forEach(function (a) {
      a.onclick = function (ev) {
        if (ev && ev.stopPropagation) ev.stopPropagation();
        ltSlowPin(String(a.dataset.ltslowat || ''), box);
        return false;
      };
      n += 1;
    });
    // P158：标题行那两颗「往旧一期 / 往新一期」。这一块自己挪，不换屏、不切支路。
    box.querySelectorAll('[data-ltgoat]').forEach(function (a) {
      a.onclick = function (ev) {
        if (ev && ev.stopPropagation) ev.stopPropagation();
        ltHistShiftTo(String(a.dataset.ltgoat || ''), a);
        return false;
      };
      n += 1;
    });
    return n;
  }
  // P158：把「这一路这一段 N 期」的窗口顺着时序挪一期（往旧或往新，由传进来的期号决定）。
  // 原来标题只报「后面还有 7 期没列在这」，给了数却不给路——人要么回上面那张表重找一行，
  // 要么干脆放弃。
  function ltHistShiftTo(at, el) {
    const at2 = String(at || '');
    const box = (el && el.closest) ? (el.closest('.lt-lane-hist') || el.closest('.lt-hist-at')) : null;
    if (!box || !at2) return '';
    const lane = String(box.dataset.lane || '');
    if (box.classList && box.classList.contains('lt-hist-at')) {
      jobNote('到了这一段最后了；再往后请回上面那张表点那一期。', 'warn');
      return '';
    }
    const old = box.querySelector('.lt-hist-at');
    if (old && old.remove) old.remove();
    box.dataset.at = at2;
    box.innerHTML = ltLaneHistHtml(lane, (S.ltDoc || {}).history, at2);
    ltWireLaneHist(box);
    jobNote('这一块挪到 ' + at2.replace(/^\d{4}-/, '') + ' 这一期了。', 'ok');
    return at2;
  }
  // 选中/取消一期：手上有几期就比几期，满了（4 期）再点就把最早选的那期挤掉
  // （比逼人先取消更省事）。
  function ltCmpSel() { return ltCmpAt.slice(); }
  function ltCmpPick(at, box) {
    const a = String(at || '');
    if (!a || !box) return ltCmpAt.slice();
    const i = ltCmpAt.indexOf(a);
    if (i >= 0) ltCmpAt.splice(i, 1);
    else {
      ltCmpAt.push(a);
      if (ltCmpAt.length > LT_CMP_MAX) ltCmpAt.shift();
    }
    box.innerHTML = ltLaneHistHtml(box.dataset.lane, (S.ltDoc || {}).history, String(box.dataset.at || ''));
    ltWireLaneHist(box);
    return ltCmpAt.slice();
  }
  // 「近 5 期」里某一期也能点：就地在这行下面摊开那一期各支路原始读数，不换屏、不切支路。
  function ltHistAtPick(at, rowEl) {
    const row = rowEl && rowEl.closest ? rowEl.closest('div') : rowEl;
    const a = String(at || '');
    if (!row || !row.parentNode || !a) return '';
    const old = row.nextElementSibling;
    const isMine = !!(old && String(old.className || '').indexOf('lt-hist-at') >= 0);
    const wasSame = !!(isMine && String(old.dataset.at || '') === a && !old.hidden);
    if (isMine) old.remove();
    if (wasSame) return '';
    // P154：摊开某一期时，顺带把"这一期与那一期逐支路差多少"铺在下面。
    // 一期一期摊的结果是"各期各支路都对上了哪些数"，可人真正想知道的是
    // "这一期比那一期，是哪条支路在拖"——那要两条放在一起看，单摊一期看不出来。
    const hostBox = rowEl && rowEl.closest ? rowEl.closest('.lt-lane-hist') : null;
    const curAt = hostBox ? String(hostBox.dataset.at || '') : '';
    const html = ltRowDetailHtml((S.ltDoc || {}).history, a) + ltLanesDiffHtml((S.ltDoc || {}).history, a, curAt);
    if (!html) {
      jobNote('「' + a.replace(/^\d{4}-/, '') + '」这一期在账里找不到了，摊不开。', 'warn');
      return '';
    }
    const box = document.createElement('div');
    box.className = 'lt-hist-at';
    box.dataset.at = a;
    // P157：摊开时按"记住的那个视图"摆。只看变慢的，就直接只留慢的那几行，
    // 手也写成开态——不必每换一期再按一次。
    box.dataset.diffonly = ltDiffOnlyOn() ? '1' : '0';
    box.innerHTML = html;
    if (box.dataset.diffonly === '1') ltApplyDiffOnly(box, true);
    row.parentNode.insertBefore(box, row.nextSibling);
    // 块里也有支路名钉子：这里只绑切支路那一路，不再套一层「近 5 期」（会套娃）。
    if (box.querySelectorAll) {
      box.querySelectorAll('[data-ltsetlane]').forEach(function (x) {
        x.onclick = function (ev) {
          if (ev && ev.stopPropagation) ev.stopPropagation();
          ltLanePick(String(x.dataset.ltsetlane || ''));
          return false;
        };
      });
      // P155：「只看变慢的」那颗手
      box.querySelectorAll('[data-ltdiffonly]').forEach(function (x) {
        x.onclick = function (ev) {
          if (ev && ev.stopPropagation) ev.stopPropagation();
          ltDiffOnlyToggle(x);
          return false;
        };
      });
    }
    return a;
  }
  // P154：两期并排的"逐支路差"。两期的账里都只有 lane + 冷读，所以只比冷读；
  // 哪条支路一变慢就在这一行显出来，不必两期来回摊。
  function ltLanesDiffHtml(hist, atOld, atCur) {
    const hs = Array.isArray(hist) ? hist : [];
    const O = String(atOld || ''), C = String(atCur || '');
    if (!O || !C || O === C) return '';
    const pick = function (at) {
      const h = hs.filter(function (x) { return String((x && x.at) || '') === at; })[0];
      if (!h) return null;
      const m = {};
      (h.rows || []).forEach(function (r) {
        if (r && r.lane) m[String(r.lane)] = Number(r.cold_ms) || 0;
      });
      return m;
    };
    const o = pick(O), c = pick(C);
    if (!o || !c) return '';
    const fmt = function (v) { return v >= 1000 ? (v / 1000).toFixed(2) + ' 秒' : Math.round(v) + 'ms'; };
    const names = Object.keys(o).concat(Object.keys(c)).filter(function (v, i, a) {
      return a.indexOf(v) === i;
    });
    const line = [];
    let nSlow = 0;
    // P157：一句「有一期没记读数」说不清是哪一期没跑。这一期没跑和对比那期没跑，
    // 要办的事完全不同（一个是"这一支这一趟还没跑"，一个是"那期它压根没进账"）。
    // 分行说清方向，标题再给一份名单——扫一眼就知道缺的是哪几支。
    const missCur = [], missOld = [];
    names.forEach(function (ln) {
      const a = Number(o[ln]) || 0, b = Number(c[ln]) || 0;
      if (!(a > 0) && !(b > 0)) return;
      const title = (typeof LANE_TITLE !== 'undefined' && LANE_TITLE[ln]) ? LANE_TITLE[ln] : ln;
      // P156：排序要用到"慢了多少"，所以每行把数一起带上。
      // 汇总那行（全部 / all）单算一类：它永远压最后，也不算进"几条支路变慢"——
      // 它跟着慢是那几条的结果，混进计数里会让人以为有六条支路都在涨。
      const sum = (title === '全部' || String(ln) === 'all');
      if (!(a > 0) || !(b > 0)) {
        const noCur = !(b > 0), noOld = !(a > 0);
        if (noCur) missCur.push(title); else missOld.push(title);
        const missTxt = sum
          ? ('「' + title + '」有一期没记读数（' + (a > 0 ? fmt(a) : '—') + ' → '
            + (b > 0 ? fmt(b) : '—') + '）')
          : ('「' + title + '」' + (noCur
            ? ('这一期没跑（对比那期 ' + fmt(a) + '，这一期没读数），没法比')
            : ('对比那期没跑（这一期 ' + fmt(b) + '，那期没读数），没法比')));
        line.push({ k: sum ? 'sum' : 'miss', ln: ln, sum: sum, d: 0, ad: Math.abs(b - a),
          // P158：知道"这一期没跑"之后，下一个动作往往是切过去重跑一遍。名字单独挂一颗手，
          // 点了就切支路（走的是块里现成的 data-ltsetlane 那一路，不另开机制）。
          h: esc(missTxt) + (sum ? '' : ' <a href="javascript:void(0)" data-ltsetlane="' + esc(ln) + '"'
            + ' style="color:var(--gold);margin-left:6px;text-decoration:underline dotted;font-size:11px"'
            + ' title="切到「' + esc(title) + '」支路，看这一路最近怎么样">去这一路看看</a>'),
          t: missTxt });
        return;
      }
      const d = b - a, ad = Math.abs(d);
      const r = Math.max(a, b) / Math.min(a, b);
      // P158：门槛跟页签小点共用一份（LT_SLOW_MS / LT_SLOW_RT）。上一批这里是
      // 「涨过半毫秒就算慢」，于是真机上「63ms → 66ms，慢 2ms」也被摆进变慢组，
      // 跟页签上"没有一支变慢"的结论对着打。慢一点点但不到门槛的，单列一档说清楚，
      // 读数照写——不是把数藏起来，是不把它叫作"变慢"。
      const slow = d > LT_SLOW_MS && r >= LT_SLOW_RT;
      const tiny = !slow && d > 0 && ad > 0.5;
      if (slow && !sum) nSlow += 1;
      // P158：不做"变慢"的原因有两种，别混成一句：涨得不够（80ms 在秒级支路上不算事）、
      // 或者倍数不够（800→880 涨了 80ms，但只有 1.1 倍）。说清是哪一条没到。
      const tinyWhy = (d <= LT_SLOW_MS)
        ? ('涨得不够 ' + LT_SLOW_MS + 'ms')
        : ('倍数只有 ' + r.toFixed(1) + '，不到 ' + LT_SLOW_RT + ' 倍');
      line.push({ k: sum ? 'sum' : (slow ? 'slow' : (tiny ? 'tiny' : (ad <= 0.5 ? 'same' : 'fast'))),
        ln: ln, sum: sum, d: d, ad: ad,
        t: '「' + title + '」' + fmt(a) + ' → ' + fmt(b) + '，这一期'
          + (ad <= 0.5 ? '一样' : ((d > 0 ? '慢 ' : '快 ') + fmt(ad)
            + (r >= LT_SLOW_RT ? '（' + r.toFixed(1) + ' 倍）' : '')))
          + (tiny ? '（' + tinyWhy + '，不算变慢）' : '') });
    });
    if (!line.length) return '';
    // P156：变慢的排最前。原来按账里的支路顺序铺，最该看的那几条夹在中间，
    // 得一行一行扫过去才找得到。现在按"慢多少"倒序：slow → 一期没记读数 → 一样 → 快，
    // 组内都按变动幅度从大到小；末尾那行「全部」永远压在最后（它是汇总，不该插在中间）。
    // P158：判"变慢"的门槛收口之后，多出「慢了一点、不到门槛」这一档：
    // 它不该跟"快"排在一起（读数是在涨的），也不该进变慢组（结论会跟页签打起来）。
    // 单独一档，排在变慢与缺读数之后、一样与快之前。
    const rank = { slow: 1, miss: 2, tiny: 3, same: 4, fast: 5, sum: 9 };
    line.sort(function (x, y) {
      if (!!x.sum !== !!y.sum) return x.sum ? 1 : -1;
      const rx = rank[x.k] || 9, ry = rank[y.k] || 9;
      if (rx !== ry) return rx - ry;
      return (Number(y.ad) || 0) - (Number(x.ad) || 0);
    });
    const nOther = line.length - nSlow - line.filter(function (x) { return !!x.sum; }).length;
    // P155：六条支路里最该看的是变慢那几条，全铺开时得先从别的行里挑出来。
    // 每行带 data-ltdiffrow，标题行给一颗手，点了就地收起不变慢的行（不重画、不动对比）。
    // P156：手上把"还剩几条没收着"一起报出来——只写「只看变慢的」时，
    // 人不知道收起来的那几行是几条、也不知道它们是不是真没事。
    const onlyHand = nSlow > 0
      ? '<a href="javascript:void(0)" data-ltdiffonly="1" style="color:var(--gold);margin-left:6px"'
        + ' title="只留变慢的那几条，其余先收着；再点一下都看回来">只看变慢的（' + nSlow + ' 条'
        + (nOther > 0 ? '，另 ' + nOther + ' 条先收着' : '') + '）</a>'
      : '';
    // P157：缺读数的那几支点名。原来只在各自行里说「有一期没记读数」，
    // 标题上一句都没有，人得点进去逐行找才知道这一期漏跑了哪几支。
    const missNote = (missCur.length || missOld.length)
      ? ('<span style="color:var(--fg4);margin-left:6px">'
        + (missCur.length ? '（这一期没跑：' + esc(missCur.join('、')) + '）' : '')
        + (missOld.length ? '（对比那期没跑：' + esc(missOld.join('、')) + '）' : '')
        + '</span>')
      : '';
    return '<div style="margin-top:3px;padding-top:3px;border-top:1px dashed var(--line2);color:var(--fg3)">'
      + '<div>与这一期（' + esc(C.replace(/^\d{4}-/, '')) + '）逐支路比，共 ' + line.length
      + ' 条' + (nSlow ? '、其中 ' + nSlow + ' 条变慢' : '') + '：' + onlyHand + missNote + '</div>'
      + line.map(function (x) {
        // P158：缺读数那几行带一颗「去这一路看看」的手，所以这一格允许塞可信 HTML（x.h 自己 esc 过）。
        return '<div data-ltdiffrow="' + x.k + '" style="margin-top:2px">'
          + (x.h != null ? x.h : esc(x.t)) + '</div>';
      }).join('')
      + '</div>';
  }
  // P155：那颗手的动作——只改这一块的显示，不重算、不动已选的对比期。
  // P157：这个视图原来只管眼前这一段：切去别的支路、或翻回来重开一次，就都回到「看全部」。
  // 人一旦决定只看变慢的，往往要在几条支路上连着看几趟，每换一屏都要重新按一下那颗手。
  // 现在按本地存储记住（`lanes.diffonly`），下次摊开哪一期都还是这个视图。
  const LT_DIFFONLY_KEY = 'lanes.diffonly';
  let ltDiffOnlyState = null;
  function ltDiffOnlyOn() {
    if (typeof ltDiffOnlyState === 'boolean') return ltDiffOnlyState;
    let v = false;
    try { v = localStorage.getItem(LT_DIFFONLY_KEY) === '1'; } catch (e) { v = false; }
    ltDiffOnlyState = v;
    return v;
  }
  function ltDiffOnlySave(on) {
    ltDiffOnlyState = !!on;
    try { localStorage.setItem(LT_DIFFONLY_KEY, on ? '1' : '0'); } catch (e) { /* 私窗口存不了就只在本页有效 */ }
    return ltDiffOnlyState;
  }
  // 收行 + 改手文案，一份口径三处共用（按手、重画后恢复、摊开新一期时恢复）。
  function ltApplyDiffOnly(box, quiet) {
    if (!box || !box.querySelectorAll) return null;
    const on = String(box.dataset.diffonly || '') === '1';
    const rows = Array.prototype.slice.call(box.querySelectorAll('[data-ltdiffrow]'));
    let hidden = 0;
    rows.forEach(function (r) {
      const k = String(r.dataset.ltdiffrow || '');
      // P156：汇总那行（sum）永远留着——它跟着慢是上面几条的结果，收起来等于把总账藏了。
      const keepRow = (k === 'slow' || k === 'sum');
      // on 现在就是"这一刻是不是只看变慢的"（dataset 由调用方先定好），
      // 所以收行与手文案都直接按 on 走，不要再当成"点之前的旧状态"。
      r.hidden = on ? !keepRow : false;
      if (on && !keepRow) hidden += 1;
    });
    // P156：翻回来之后，手上要把"还有几条收着"说清——不然「看全部」这三个字
    // 看不出收起来的那两行到底还在不在。
    const slowN = rows.filter(function (r) { return String(r.dataset.ltdiffrow || '') === 'slow'; }).length;
    const sumN = rows.filter(function (r) { return String(r.dataset.ltdiffrow || '') === 'sum'; }).length;
    const otherN = rows.length - slowN - sumN;
    // P157：桩里有的 box 只给 querySelectorAll（单测造块时就是这样），别因为缺一个口子整块抛异常。
    const hand = box.querySelector ? box.querySelector('[data-ltdiffonly]') : null;
    if (hand) {
      hand.textContent = on
        ? ('看全部（还有 ' + otherN + ' 条没收着）')
        : ('只看变慢的（' + slowN + ' 条' + (otherN > 0 ? '，另 ' + otherN + ' 条先收着' : '') + '）');
      hand.title = on
        ? '把这些行都看回来；记住这个视图，下次摊开还是只看变慢的'
        : '只留变慢的那几条，其余先收着；再点一下都看回来';
    }
    if (!quiet) {
      jobNote(on ? ('只看变慢的：' + slowN + ' 条，其余 ' + hidden + ' 条先收着。')
        : ('都看回来了（' + rows.length + ' 条）'), 'ok');
    }
    return { on: on, slowN: slowN, sumN: sumN, otherN: otherN, hidden: hidden, total: rows.length };
  }
  function ltDiffOnlyToggle(a) {
    const box = a && a.closest ? a.closest('.lt-hist-at') : null;
    if (!box || !box.querySelectorAll) return '';
    const on = String(box.dataset.diffonly || '') === '1';
    box.dataset.diffonly = on ? '0' : '1';
    const r = ltApplyDiffOnly(box, false);
    ltDiffOnlySave(box.dataset.diffonly === '1');
    if (!r) return '';
    return box.dataset.diffonly === '1' ? 'slow' : 'all';
  }
  function ltLaneHistPick(lane, rowEl) {
    const ln = String(lane || '');
    const row = rowEl && rowEl.closest ? rowEl.closest('div') : rowEl;
    if (!ln || !row || !row.parentNode) return '';
    const detail = row.closest ? row.closest('.lt-row-detail') : null;
    const host = row;
    const old = host.nextElementSibling;
    const isMine = !!(old && String(old.className || '').indexOf('lt-lane-hist') >= 0);
    const wasSame = !!(isMine && String(old.dataset.lane || '') === ln && !old.hidden);
    if (isMine) old.remove();
    if (wasSame) return '';
    // P151：换一个支路就重开一次对比（拿上一路的期号跟这一路比，比出来的是假的）。
    ltCmpAt = [];
    const curAt = String((detail && detail.dataset.at) || '');
    const html = ltLaneHistHtml(ln, (S.ltDoc || {}).history, curAt);
    if (!html) return '';
    const box = document.createElement('div');
    box.className = 'lt-lane-hist';
    box.dataset.lane = ln;
    box.dataset.at = curAt;
    box.innerHTML = html;
    host.parentNode.insertBefore(box, host.nextSibling);
    ltWireLaneHist(box);
    return ln;
  }
  // 三处用到这张表（列表顶上折着的、告警条就地摊开的、上一期那一层），
  // 各自渲染完都要绑一次；不绑的话行看着能点、点了没反应。
  function ltWireRows(root) {
    if (!root || !root.querySelectorAll) return 0;
    const list = root.querySelectorAll('[data-ltrow]');
    list.forEach(function (tr) {
      tr.onclick = function (ev) {
        if (ev && ev.stopPropagation) ev.stopPropagation();
        ltRowPick(String(tr.dataset.ltrow || ''), tr);
        return false;
      };
    });
    // P152：表头那句「热与条数只在最新那一份整行读数里」后面那颗手。
    root.querySelectorAll('[data-ltgapnewest]').forEach(function (a) {
      a.onclick = function (ev) {
        if (ev && ev.stopPropagation) ev.stopPropagation();
        ltGapNewestPick(a);
        return false;
      };
    });
    return list.length;
  }
  // P152：点「去最新那一期看」＝在表里找到最新那一行、替人点一下它。
  // 最新一期不在表里（账刚被裁掉）时直说，不假装点着。
  function ltGapNewestPick(a) {
    const host = a && a.closest ? (a.closest('details') || a.parentNode) : null;
    const hist = ((S.ltDoc || {}).history) || ((S.listTiming || {}).history) || [];
    const newest = hist.length ? String((hist[hist.length - 1] || {}).at || '') : '';
    if (!host || !newest) {
      jobNote('这份逐期账里没找到最新那一期，摊不开。', 'warn');
      return '';
    }
    const tr = Array.prototype.filter.call(host.querySelectorAll('[data-ltrow]'),
      function (x) { return String(x.getAttribute('data-ltrow') || '') === newest; })[0];
    if (!tr) {
      jobNote('最新那一期（' + newest.replace(/^\d{4}-/, '') + '）在表里找不到了，摊不开。', 'warn');
      return '';
    }
    ltRowPick(newest, tr);
    // P153：摊开之后顺带答一句「比上一期怎么样」。人摊开最新一期，下一句想问的
    // 几乎总是"这期比上期好还是差"——上一批只摊开，比较还得自己往上看一行。
    const vsPrev = ltVsPrevTxt(hist, S.lane, newest);
    jobNote('摊开了最新那一期（' + newest.replace(/^\d{4}-/, '') + '）——热耗与条数就记在这一份整行读数里。'
      + (vsPrev ? '　' + vsPrev : ''), 'ok');
    return newest;
  }
  // P153：这一期与上一期（账里紧挨着的前一期）比一句。按当前站的这一路说，
  // 换支路就看那一路的账——各支路的冷读本来就不是同一件事，不能混着加。
  function ltVsPrevTxt(hist, lane, at) {
    const hs = Array.isArray(hist) ? hist : [];
    const ln = String(lane || '');
    const a = String(at || '');
    if (!hs.length || !ln || !a) return '';
    const idx = hs.findIndex(function (x) { return String((x && x.at) || '') === a; });
    if (idx <= 0) return '';
    const older = hs[idx - 1] || {};
    const oneOf = function (h) {
      const r = ((h && h.rows) || []).filter(function (x) { return x && x.lane === ln; })[0];
      const v = r ? Number(r.cold_ms) : 0;
      return v > 0 ? v : 0;
    };
    const now = oneOf(hs[idx]), prev = oneOf(older);
    if (!now || !prev) return '';
    const title = (typeof LANE_TITLE === 'object' && LANE_TITLE && LANE_TITLE[ln]) ? LANE_TITLE[ln] : ln;
    const fmt = function (v) { return v >= 1000 ? (v / 1000).toFixed(2) + ' 秒' : Math.round(v) + 'ms'; };
    const d = now - prev;
    const ad = Math.abs(d);
    if (!(ad > 0.5)) return '「' + title + '」这一路 ' + fmt(now) + '，和上一期一样。';
    const r = Math.max(now, prev) / Math.min(now, prev);
    return '「' + title + '」这一路 ' + fmt(now) + '，比上一期（'
      + String(older.at || '').replace(/^\d{4}-/, '')
      + (d < 0 ? '）快了 ' : '）慢了 ') + fmt(ad) + (r >= 1.2 ? '（' + r.toFixed(1) + ' 倍）' : '') + '。';
  }
  // P146：告警条说"这次 304.93ms/条、平常 5.15ms/条（4.4 倍）"——一个是这一期，一个是
  // 这十几期的平常。人真正要判断的是"是不是这一期突然坏掉"：平常是十几期平均，上一期
  // 也许本来就慢。所以再给一句"跟上一期比"，把"这次 vs 平常"和"这次 vs 上次"分开说。
  function ltDeltaTxt(hist, lane, at, nowMs, pickable) {
    const hs = Array.isArray(hist) ? hist : [];
    const now = Number(nowMs);
    const ln = String(lane || '');
    if (!hs.length || !ln || !(now > 0)) return '';
    const rows = [];
    hs.forEach(function (h) {
      const one = (h.rows || []).filter(function (x) { return x && x.lane === ln; })[0];
      if (!one) return;
      const ms = Number(one.cold_ms);
      if (!(ms > 0)) return;
      rows.push({ at: String(h.at || ''), ms: ms });
    });
    if (rows.length < 2) return '';
    // 账是"越旧在上"。最后一笔如果就是告警说的这一期，上一期取倒数第二笔；否则取最后一笔。
    const lastAt = String(rows[rows.length - 1].at || '');
    const prevAt = (lastAt && lastAt === String(at || ''))
      ? String(rows[rows.length - 2].at || '')
      : lastAt;
    const prev = rows.filter(function (r) { return r.at === prevAt; })[0];
    if (!prev) return '';
    const when = prevAt.replace(/^\d{4}-/, '').slice(0, 11);
    const diff = now - prev.ms;
    const abs = Math.abs(diff);
    const ratio = prev.ms > 0 ? (now / prev.ms) : 0;
    // P147：那个时刻可以点。"比上一期慢 59.4 倍"说完，人接着要判断的是"上一期本身是不是
    // 就不干净"——那一期的各支路读数就在同一份账里，点一下就地摊出来（标黄那一行）。
    // 参数默认关：纯文本那一版留着给单测和别处核对，包裹只在告警条上开。
    const sayW = '\u0001';
    const whenHtml = pickable
      ? '<a href="javascript:void(0)" class="pv-seek" data-ltprev="' + esc(prevAt) + '"'
        + ' style="color:inherit;text-decoration:underline dotted"'
        + ' title="点开看那一期各支路各是多少毫秒">' + esc(when) + '</a>'
      : esc(when);
    let say = '';
    if (abs < Math.max(2, prev.ms * 0.05)) {
      say = '和上一期（' + sayW + '）差不多';
    } else if (diff > 0) {
      say = '比上一期（' + sayW + '）慢 '
        + (ratio >= 2 ? ratio.toFixed(1) + ' 倍' : Math.round(abs) + 'ms');
    } else {
      say = '比上一期（' + sayW + '）快 '
        + (ratio > 0 && ratio <= 0.5 ? Math.round((1 - ratio) * 100) + '%' : Math.round(abs) + 'ms');
    }
    return '<span style="color:var(--fg3)">（' + esc(say).replace(sayW, whenHtml) + '）</span>';
  }
  // P131：预热权重的逐日曲线。七个点回答一件"今天的数字答不了"的事：
  // 这条支路是这几天一直在被用（线在 5–7 之间横着走），还是只有今天被点开过一次
  // （前面几天都在 1.0 上贴着底、最后一天跳起来）。后者明天就会掉回 1.0，
  // 名额也就跟着被别处拿走——这是正常的，但人得能看见它。
  let weightHistLoaded = false;
  async function weightHistBar() {
    const fold = $('warmWeightFold');
    if (!fold || weightHistLoaded) return;
    weightHistLoaded = true;
    let d = null;
    try { d = await jget('/api/lanes/weight-hist?days=7'); } catch (e) { d = null; }
    const dates = (d && d.dates) || [];
    const lanes = (d && d.lanes) || {};
    const names = Object.keys(lanes);
    if (!dates.length || !names.length) { fold.hidden = true; fold.innerHTML = ''; return; }
    const W = 660, H = 128, L = 46, R = 74, T = 16, B = 26;
    const iw = W - L - R, ih = H - T - B;
    const X = (i) => L + (dates.length === 1 ? iw / 2 : (iw * i) / (dates.length - 1));
    const Y = (w) => T + ih - ((Math.max(1, Math.min(7, w)) - 1) / 6) * ih;
    const colors = ['var(--warn)', 'var(--run)', 'var(--ok)', 'var(--bad)', 'var(--fg2)'];
    const grid = [1, 3, 5, 7].map((w) => `<line x1="${L}" y1="${Y(w)}" x2="${L + iw}" y2="${Y(w)}"
      stroke="var(--line2)" stroke-dasharray="2 4" />
      <text x="${L - 8}" y="${Y(w) + 4}" fill="var(--fg3)" font-size="10" text-anchor="end">${w}.0</text>`).join('');
    const xlab = dates.map((dt, i) => `<text x="${X(i)}" y="${H - 8}" fill="var(--fg3)"
      font-size="10" text-anchor="middle">${esc(dt.slice(5))}</text>`).join('');
    // P131：右端标签按末值从高到低排，重叠时往下错开 12px。
    // 五条支路末值常常一模一样（都是 7.0），不错开就是五个字叠成一个墨团——
    // 图上明明"五条都在满格"，看着却像只有一条。
    const ends = names.map(function (ln, k) {
      const s = lanes[ln] || [];
      return { ln: ln, k: k, last: s.length ? s[s.length - 1] : 1 };
    }).sort(function (a, b) { return b.last - a.last; });
    let _prevY = -999;
    ends.forEach(function (e) {
      let y = Y(e.last) + 4;
      if (y - _prevY < 12) y = _prevY + 12;
      _prevY = y;
      e.ly = y;
    });
    const lines = ends.map(function (e) {
      const s = lanes[e.ln] || [];
      const pts = s.map(function (w, i) { return X(i) + ',' + Y(w); }).join(' ');
      const col = colors[e.k % colors.length];
      return `<polyline fill="none" stroke="${col}" stroke-width="2" points="${pts}">
        <title>${esc(e.ln)}：${esc(dates.map(function (dt, i) {
          return dt.slice(5) + ' ' + Number(s[i]).toFixed(1); }).join(' · '))}</title></polyline>
        <text x="${L + iw + 6}" y="${e.ly}" fill="${col}" font-size="11">${esc(e.ln)} ${Number(e.last).toFixed(1)}</text>`;
    }).join('');
    // P132：今天第一次被碰的支路，在末点上方点一个小三角。
    // 为什么要有这个记号：末点跳起来有两种含义——"这几天一直在用"（前面就在 5–7）
    // 和"今天才碰了一下"（前面贴着 1.0）。后者明天就掉回 1.0、名额让出去，
    // 光看数字看不出区别，得有个记号把它指出来。
    const marks = (function () {
      const ft = (d && d.today_first) || {};
      return ends.filter(function (e) { return ft[e.ln]; }).map(function (e) {
        const s = lanes[e.ln] || [];
        const x = X(Math.max(0, s.length - 1));
        const y = Y(e.last);
        const col = colors[e.k % colors.length];
        return `<path d="M ${x - 4} ${y - 10} L ${x + 4} ${y - 10} L ${x} ${y - 5} Z" fill="${col}">`
          + `<title>${esc(e.ln)} 今天第一次被碰：今天有记录、末点比昨天高。`
          + '明天窗口一滑就掉回 1.0，预热名额会让给别的支路</title></path>';
      }).join('');
    })();
    const firstToday = (d && d.today_first) || {};
    fold.innerHTML = '<summary style="cursor:pointer;font-size:12.5px">预热权重：近 '
      + dates.length + ' 天逐日（1.0 保底 · 7.0 封顶）'
      + '<span style="color:var(--fg3)"> · 线贴着 1.0 说明这几天没被碰过'
      + (Object.keys(firstToday).length ? ' · ▲ = 今天第一次被碰（明天就掉回 1.0）' : '')
      + '</span></summary>'
      + '<div style="margin-top:6px"><svg width="' + W + '" height="' + H + '" '
      + 'style="background:var(--card);border:1px solid var(--line2);border-radius:6px">'
      + grid + xlab + lines + marks + '</svg></div>';
    fold.hidden = false;
  }

  // P138：列表"有点慢"以前只有一个总数，而且只在慢到三倍时才吭声。四段分开记之后，
  // 每次加载都在列表顶上写一行：取任务（内存拷贝）/ 判定（逐条算支路与基础字段）/
  // 摘要（线程池读盘）/ 拼装（组条目、排序）。哪一段占了九成，才是真该动的地方。
  function listTickBar() {
    const box = $('jobList');
    if (!box || !box.parentNode) return;
    const t = S.listTiming;
    let el = $('listTick');
    if (!t || !isFinite(Number(t.total_ms))) {
      if (el) el.hidden = true;
      return;
    }
    if (!el) {
      el = document.createElement('div');
      el.id = 'listTick';
      // P121 定过一条：深色底上的说明字不低于 12px（11.5 那种细字在黑底上要凑近看）。
      // 这一行也是说明字，照同一条口径走。
      el.style.cssText = 'margin:0 0 6px;font-size:12px;color:var(--fg3);line-height:1.5';
      // P167：落点从「#jobList 前面」改成诊断浮层里的固定宿主。原来这一行插在工具条
      // 与第一行任务中间，正是"操作和列表隔着东西"的一员；它本身是列表的耗时读数，
      // 归诊断，不占列表上方的位置。
      const host = $('listDiagHost');
      if (host) host.appendChild(el);
      else box.parentNode.insertBefore(el, box);
    }
    const ms = (x) => (Number(x) >= 1000
      ? (Number(x) / 1000).toFixed(2) + ' 秒' : Math.round(Number(x) || 0) + ' 毫秒');
    el.textContent = '这次列表 ' + ms(t.total_ms)
      + '：取任务 ' + ms(t.rows_ms) + ' / 判定 ' + ms(t.base_ms)
      + ' / 摘要 ' + ms(t.sum_ms) + ' / 拼装 ' + ms(t.pack_ms)
      + '（这一屏 ' + Number(t.n || 0) + ' 条，表里 ' + Number(t.all || 0) + ' 条）'
      // P170：摘要那一段"为什么慢"以前只有一个毫秒数。现在三档分开说：
      // 内存命中多 = 缓存在干活；真算多 = 那些片还在写（签名一直变）。
      + (Number(t.sum_asked)
        ? '　· 摘要来源：内存 ' + Number(t.sum_mem || 0) + ' / 盘上 ' + Number(t.sum_disk || 0)
          + ' / 真算 ' + Number(t.sum_live || 0) + '（盘账 ' + Number(t.sum_disk_rows || 0) + ' 条）'
        : '');
    el.title = '摘要那段是线程池读盘：每条要读 edit.json / frames.json 这类小文件，'
      + '条数越多越慢；取任务、判定、拼装都在内存里，理论上都是毫秒级。'
      + '「盘上」= 这份摘要以前算过、落在 .cache/lane_sum/index.json 里，服务重启也还在；'
      + '「真算」= 这次真的去读了盘（目录签名变了才这样）。';
    el.hidden = false;
  }

  // P144：告警里那颗支路名。抽成函数是为了两件事：单测能单独验它拼得对不对；
  // 页面上三处若都要挂同一个跳法，不必各写一遍。
  function ltLaneLink(lane) {
    return '<a href="javascript:void(0)" data-lane-jump="' + esc(lane) + '"'
      + ' style="color:inherit;text-decoration:underline dotted;font-weight:600">'
      + esc(lane) + '</a>';
  }
  // 这一期是启动时量的、还是定时量的。两把尺子量出来的数不能当同一列读，
  // 不写清的话"慢了 9 倍"到底是缓存空了还是真退化，看的人无从判断。
  function ltSrcTxt(src) {
    const s = String(src || '');
    if (s === 'boot') return '（这一期是启动时量的）';
    if (s) return '（这一期是定时量的）';
    return '';
  }

  async function listTimeBar() {
    const bar = $('listTimeBar');
    const fold = $('listTimeFold');
    if (!bar) return;
    if (listTimeLoaded) return;
    listTimeLoaded = true;
    let d = null;
    try { d = await jget('/api/lanes/list-time'); } catch (e) { d = null; }
    // P152 修正：这份账要无条件挂到 state 上。以前只在"列表加载变慢"那条告警分支里挂
    // （S.ltDoc = d 写在告警条里），于是没慢的时候表头那颗「去最新那一期看」、行内
    // 「近 5 期」、对比钉全都拿不到账——看着能点，点了说"没找到最新那一期"。
    if (d) S.ltDoc = d;
    // P157：账一到就把页签重画一次——"最近一次变慢的那一支"那个小点要跟着最新两期走。
    // 注意不能放在下面告警分支里：没告警时那条分支会提前 return（常态就是没告警）。
    try { renderLanes(); } catch (e) { /* 页签还没建好就不画 */ }
    // P129：近七期小表。告警条只在"出事"时出现，但人常问的是"这七次到底各是多少"——
    // 以前要看这个得去翻 logs/list-time.json。现在折在列表顶上，默认收起（常态不占地方）。
    // 一行一期、一列一支路；只按绝对值上色（>1s 红、>300ms 黄），倍数留给告警那条讲。
    if (fold) {
      const html = ltFoldHtml(d && d.history);
      fold.innerHTML = html;
      fold.hidden = !html;
      // P148：表里每一行都能点开这一期的原始读数
      if (html) ltWireRows(fold);
    }
    const al = (d && d.alarms) || [];
    if (!al.length) { bar.hidden = true; bar.textContent = ''; return; }
    // P131：两把尺子。当期和历史期都带条数时按"每条多少毫秒"判（440 条读 292ms 是正常），
    // 否则退回绝对毫秒。用哪把尺子由服务端的 unit 字段说了算，这里不自己猜。
    // P144：支路名做成能点的。这条告警在说"reverse 慢了"，人下一步就是去看 reverse——
    // 以前要自己抬头找页签、点过去、再回来。现在点名字就切过去。
    // 同时把"这一期是启动时量的还是定时量的"写进行首：两把尺子量出来的数不能当同一列读，
    // 不写清的话"变慢 9 倍"到底是缓存空了还是真退化，看的人无从判断。
    const laneLink = ltLaneLink;
    const hist0 = (d && d.history) || [];
    const txt = al.map(function (a) {
      const dd = ltDeltaTxt(hist0, a && a.lane, d && d.at, a && a.now_ms, true);
      if (a && a.unit === 'per_job' && a.now_per != null && a.typical_per != null) {
        return laneLink(a.lane) + ' 这次 ' + (a.now_jobs || '?') + ' 条约 '
          + Number(a.now_per).toFixed(2) + 'ms/条，平常 ' + Number(a.typical_per).toFixed(2)
          + 'ms/条（' + (a.ratio || 0) + ' 倍）' + dd;
      }
      return laneLink(a.lane) + ' 这次 ' + Math.round(Number(a.now_ms) || 0) + 'ms，'
        + '平常 ' + Math.round(Number(a.typical_ms) || 0) + 'ms（' + (a.ratio || 0) + ' 倍）' + dd;
    }).join('；');
    const unitWhy = (al[0] && al[0].unit === 'per_job')
      ? '账里条数够，按每条毫秒判（慢到三倍且每条超过 1.2ms 才报）；'
      : '账里条数不够，退回按绝对毫秒判（慢到三倍且超过 300ms 才报）；';
    const srcTxt = ltSrcTxt(d && d.src);
    // P145：这条告警说完"哪条支路慢了"，下一个问题一定是"那前几期呢、是不是一直这样"。
    // 以前答案在另一块折叠里（列表顶上那个「近 N 期」），人得抬头找、还得自己对时间戳。
    // 这里就地给一颗，点开同一张表摊在告警条下面，并把"这一期"那行标出来。
    const hist = (d && d.history) || [];
    const histLink = hist.length
      ? '<a href="javascript:void(0)" data-ltinline="1" style="margin-left:6px;'
        + 'color:var(--fg3);text-decoration:underline dotted">这 ' + hist.length + ' 期都多少</a>'
      : '';
    bar.innerHTML = '列表加载变慢' + esc(srcTxt) + '：' + txt + '。' + unitWhy
      + '只看冷耗时，账在 logs/list-time.json（留最近 20 期）。' + histLink;
    bar.querySelectorAll('[data-lane-jump]').forEach(function (a) {
      a.onclick = function () {
        const ln = String(a.dataset.laneJump || '');
        if (ln && ln !== S.lane) switchLane(ln);
        return false;
      };
    });
    const il = bar.querySelector('[data-ltinline]');
    if (il) il.onclick = function () { ltInlineToggle(d); return false; };
    // P147：「上一期」那个时刻可点，点了就地摊那一期（标黄那一行就是它）
    S.ltDoc = d;
    // P157：账一回来就把页签重画一次——小点要跟着最新两期走。
    try { renderLanes(); } catch (e) { /* 页签还没建好就不画 */ }
    bar.querySelectorAll('[data-ltprev]').forEach(function (a) {
      a.onclick = function () { ltPrevMount(String(a.dataset.ltprev || '')); return false; };
    });
    bar.hidden = false;
  }
  // P147：告警条下面摊"上一期"的那一层。不做第二张表——同一份账、同一个函数（ltFoldHtml），
  // 只是把黄底标在"上一期"那一行，不是"这一期"。再点一次收起来。
  let ltPrevOn = '';
  function ltPrevHtml(prevAt) {
    const d = S.ltDoc || {};
    const hist = Array.isArray(d.history) ? d.history : [];
    const at = String(prevAt || '');
    if (!at || !hist.length) return '';
    const hit = hist.filter(function (h) { return String((h && h.at) || '') === at; })[0];
    if (!hit) return '';
    return '<div style="font-size:12px;color:var(--fg3);margin:4px 0 2px">'
      + '告警说的「上一期」就是下面黄底那一行（' + esc(at.replace(/^\d{4}-/, '').slice(0, 11))
      + '）；再点一次那个时刻收起。</div>'
      + '<details open style="margin:0">' + ltFoldHtml(hist, at) + '</details>';
  }
  function ltPrevMount(prevAt) {
    const bar = $('listTimeBar');
    if (!bar || !bar.parentNode) return '';
    let box = $('listTimePrev');
    if (!box) {
      box = document.createElement('div');
      box.id = 'listTimePrev';
      box.style.cssText = 'margin:2px 0 2px';
      bar.parentNode.insertBefore(box, bar.nextSibling);
    }
    const at = String(prevAt || '');
    if (ltPrevOn === at) { ltPrevOn = ''; box.innerHTML = ''; box.hidden = true; return ''; }
    ltPrevOn = at;
    const html = ltPrevHtml(at);
    box.innerHTML = html;
    box.hidden = !html;
    if (html) ltWireRows(box);
    return at;
  }
  // P145：告警条下面那张"就地摊开"的表。与列表顶上那块折叠表同一份 HTML（ltFoldHtml），
  // 只是多带一个"哪一期是这一期"的记号，并且摊在告警条自己下面——不让人换地方看。
  let ltInlineOn = false;
  function ltInlineToggle(d) {
    const bar = $('listTimeBar');
    if (!bar || !bar.parentNode) return false;
    let box = $('listTimeInline');
    if (!box) {
      box = document.createElement('div');
      box.id = 'listTimeInline';
      box.style.cssText = 'margin:6px 0 2px';
      bar.parentNode.insertBefore(box, bar.nextSibling);
    }
    ltInlineOn = !ltInlineOn;
    if (!ltInlineOn) { box.innerHTML = ''; box.hidden = true; return false; }
    const x = d || {};
    const at = String((x.at || (x.rows && x.rows.at) || '') || '');
    // ltFoldHtml 吐的是一个 <summary>（给折叠块用的），单独摆出来不叫折叠、
    // 也没法 open。这里套一层 <details> 再把它 open 掉，形状跟列表顶那块一致。
    box.innerHTML = '<div style="font-size:12px;color:var(--fg3);margin-bottom:2px">'
      + '这就是上面那条告警的来处；黄底那一行是它说的这一期，表里最后一列写着这期是启动量的还是定时的。</div>'
      + '<details open style="margin:0">' + ltFoldHtml(x.history, at) + '</details>';
    box.hidden = !box.innerHTML;
    if (box.innerHTML) ltWireRows(box);
    return ltInlineOn;
  }

  // P137：钉住的那一份「上一版」到期前，只有"碰巧扫到列表那一行的灰字"才知道——
  // 到期之后它就跟普通 prev 一样，会被"最多留几份"裁掉，人再想看那一版就没有了。
  // 这里在列表顶上主动说一句，一天只说一次（关掉就当天不再出）。
  const PIN_SOON_KEY = 'lanes.pin.soon.off';
  function pinSoonBanner() {
    const box = $('jobList');
    if (!box || !box.parentNode) return;
    const jobs = Array.isArray(S.jobs) ? S.jobs : [];
    const soon = jobs.filter((j) => j && j.prev_pin_left != null
      && Number(j.prev_pin_left) >= 0 && j.prev_pin_until
      && Number(j.prev_pin_left) <= 1);
    let el = $('pinSoonBanner');
    if (!soon.length) {
      if (el) el.hidden = true;
      return;
    }
    const d0 = new Date();
    const day = d0.getFullYear() + '-' + ('0' + (d0.getMonth() + 1)).slice(-2) + '-'
      + ('0' + d0.getDate()).slice(-2);
    let off = '';
    try { off = String(localStorage.getItem(PIN_SOON_KEY) || ''); } catch (e) { off = ''; }
    if (off === day) { if (el) el.hidden = true; return; }
    if (!el) {
      el = document.createElement('div');
      el.id = 'pinSoonBanner';
      el.style.cssText = 'margin:0 0 8px;padding:8px 10px;border-radius:8px;'
        + 'border:1px solid var(--warn);background:rgba(224,168,74,.10);font-size:12px;'
        + 'color:var(--fg);line-height:1.6';
      box.parentNode.insertBefore(el, box);
    }
    const names = soon.slice(0, 3).map((j) => {
      const n = String(j.id || '').slice(0, 8);
      const l = Number(j.prev_pin_left);
      // P138：横幅原来只说"想留着就点开那一行再钉一次"——可人此刻在列表顶上，
      // 为了这件事要点开详情、找到 prev 块、再点一下。三步并一步：就在这儿续。
      return esc(n) + '（' + (l <= 0 ? '今天到期' : '剩 ' + l + ' 天') + '）'
        + ' <a href="javascript:void(0)" style="color:var(--warn)"'
        + ' onclick="LanesUI.pinSoonRenew(\'' + esc(String(j.id || '')) + '\');return false"'
        + ' title="和 prev 块上那颗按钮同一个口子：钉 30 天">续 30 天</a>';
    });
    el.innerHTML = '⏳ 「上一版」钉住快到期了：<b>' + names.join('、')
      + (soon.length > 3 ? ' 等 ' + soon.length + ' 条' : '') + '</b>'
      + '　想留着就点「续 30 天」；不理它就会按「最多留几份」被裁掉。'
      // P158：这里说的是「上一版留几天」，成本格那行说的是「按哪一档记账」。
      // 两件事被同一个「钉」字混着用，人一看见「钉」就以为是同一档设置。
      + '<span style="color:var(--fg4)">（这是「上一版」的保留期，跟成本格那行「已固定为某一档」不是一件事）</span>'
      + '<a href="javascript:void(0)" style="color:var(--fg2);margin-left:8px"'
      + ' onclick="LanesUI.pinSoonOff();return false">今天不再提示</a>';
    el.hidden = false;
  }

  // 横幅上直接续 30 天。走的是 prev 块那颗按钮同一个口子（`prev-pin`，body `{days:30}`），
  // 所以钉出来的结果、留下的一份不差；差别只在于少点两次、少滚一次屏。
  async function pinSoonRenew(jid) {
    if (!jid) return;
    const el = $('pinSoonBanner');
    const a = el ? el.querySelector('[onclick*="' + String(jid).slice(0, 8) + '"]') : null;
    if (a) a.textContent = '正在续…';
    try {
      const r = await fetch('/api/job/' + encodeURIComponent(jid) + '/codev/prev-pin', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ days: 30 }),
      });
      const d = await r.json().catch(function () { return {}; });
      if (!r.ok || !d || d.ok === false) throw new Error((d && d.error) || ('HTTP ' + r.status));
      const until = String(((d.pin || {}).until) || '');
      try {
        jobNote('已续 30 天：' + String(jid).slice(0, 8) + (until ? '（钉到 ' + until + '）' : ''));
      } catch (e) { /* 顶部条不在，续上也已经生效了 */ }
      await loadJobs();
    } catch (e) {
      if (a) a.textContent = '续 30 天';
      try { jobNote('续不上：' + String((e && e.message) || e || ''), 'bad'); } catch (e2) { /* 同上 */ }
    }
  }

  function pinSoonOff() {
    const d0 = new Date();
    const day = d0.getFullYear() + '-' + ('0' + (d0.getMonth() + 1)).slice(-2) + '-'
      + ('0' + d0.getDate()).slice(-2);
    try { localStorage.setItem(PIN_SOON_KEY, day); } catch (e) { /* 隐私模式存不了就每次都说 */ }
    const el = $('pinSoonBanner');
    if (el) el.hidden = true;
  }

  // ── P169：首屏快照（每支路一份，只留渲染要用的那几行） ──────────────────
  function _snapKey(lane) { return 'shuohao.jobsnap.v1.' + lane; }
  function saveJobsSnap(lane, items) {
    try {
      const slim = (items || []).slice(0, 40).map((j) => {
        const o = Object.assign({}, j);
        o.problems = (j.problems || []).slice(0, 3);   // 失败原因只要头三条，多了撑体积
        return o;
      });
      localStorage.setItem(_snapKey(lane), JSON.stringify({ at: Date.now(), items: slim }));
    } catch (e) { /* 存不下就当没有，绝不影响正常渲染 */ }
  }
  function readJobsSnap(lane) {
    try {
      const raw = localStorage.getItem(_snapKey(lane));
      if (!raw) return null;
      const d = JSON.parse(raw);
      if (!d || !Array.isArray(d.items) || !d.items.length) return null;
      if (Date.now() - Number(d.at || 0) > 7 * 864e5) return null;   // 过一周的不要
      return d;
    } catch (e) { return null; }
  }

  async function loadJobs(preItems, force) {
    const lane = S.lane;
    // P177：这一批要分清"谁在画第二遍"。同一个首屏被画两次，两遍的成本都要算在
    // 人身上；以前没有任何一处记录，所以只能看到"列表慢"这个结果。
    if (PROF) {
      try {
        (window.__p177L = window.__p177L || []).push({
          t: Math.round(performance.now()), pre: Array.isArray(preItems),
          lane: lane, n: (window.__p177L || []).length
        });
      } catch (e) { /* 记不上不影响画 */ }
    }
    let items = preItems;
    if (!Array.isArray(items)) {
      try {
        const d = await jget('/api/lanes/jobs?lane=' + encodeURIComponent(lane));
        // P175：首屏这套账让页面自己带着走，以后不用再开 playwright 才看得见。
        // 只在"这一屏第一次拿到真数据"时打，切支路不覆盖（要对比首屏，不要对比切支路）。
        try {
          if (!window.__p175Marked) performance.mark('lanes:data');
        } catch (e) {}
        items = d.items || [];
        // P138：服务端把四段耗时一起回来了。预热路径（preItems）没有这份读数，
        // 不清掉上一次的——"这次"那行字就还是上一次真取到数的样子。
        S.listTiming = (d && d.timing) || null;
      } catch (e) {
        if (lane !== S.lane) return;      // 已经切到别的支路，错误别糊在新页上
        $('jobList').innerHTML = `<div class="empty">读取失败：${esc(e.message)}</div>`;
        return;
      }
      // 慢响应回程：请求发出后用户又切了支路，就把这份结果丢掉。
      // 否则 A 支路的 100 行会画到 B 支路的页签下（同源问题，比视觉更严重）。
      if (lane !== S.lane) return;
      // P169：这份是真数据，存成下次的首屏快照
      saveJobsSnap(lane, items);
      S.snapAt = 0;                       // 真数据到了，"上次看到"这句就该消失
    }
    // P177：先留住上一屏——判"这一趟是不是同一批行"要用它。以前没有这一份，
    // 于是预热带数据回来时只能整屏重画。
    const prevJobs = S.jobs || [];
    S.jobs = items;
    const box = $('jobList');
    const meta = LANE_META[lane] || LANE_META.talk;
    // 近期中位耗时是排队 ETA 的唯一依据：同一支路里 pil 片（约 60s）与 html
    // 场景动画（约 230s）混着跑，均值会被长尾拽高；中位数更接近"轮到我会等多久"
    S.typSec = LB ? LB.typicalDoneSeconds(S.jobs, 10) : null;
    // 名额按 config.json 下发值；没下发时 talk/reverse 都是 2（与 webapp/config.json 默认一致）
    S.cap = Number((S.caps || {})[lane]) || ((lane === 'talk' || lane === 'reverse') ? 2 : 1);
    // P173：listTimeBar 与 weightHistBar 各要发一个 fetch（list-time / weight-hist），
    // 以前跟列表数据挤在同一帧里抢带宽与主线程。它们只是「这一屏为什么会慢」的
    // 解释性读数，不是首屏要的内容 —— 行画完再回头补这两行字。
    listTickBar();                       // P138：每次都说一句"这次多少、花在哪一段"
    warmTickBar();                       // P140：这一屏补了几条摘要、哪几条没补上
    setTimeout(function () {
      try { listTimeBar(); } catch (e) { /* 读数不在就不画 */ }
      try { weightHistBar(); } catch (e) { /* 同上 */ }
    }, 400);
    pinSoonBanner();                     // P137：钉住快到期时在列表顶上主动说一句
    // P122：搜索只筛"画出来哪些行"，不动 S.jobs —— 勾选、批量删、面板统计都还要
    // 按全量算，否则"筛出 3 条全选"会变成"这一支路只剩 3 条"。
    const q = String(S.q || '');
    const shown = filterJobs(S.jobs, q);
    const _kf = String(S.cvKindFilter || '');
    const nRun = shown.filter(j => j.status === 'running').length;
    const nQ = shown.filter(j => j.status === 'queued').length;
    $('listHint').textContent = (S.snapAt ? '（上次看到 ' + new Date(S.snapAt).toTimeString().slice(0, 5) + ' · 正在刷新…）' : '')
      + (S.jobs.length
      ? ((_kf ? ('只列' + (_kf === 'try' ? '试片' : '整片') + ' ' + shown.length
          + ' / 共 ' + S.jobs.length)
        : (q ? ('筛出 ' + shown.length + ' / 共 ' + S.jobs.length) : (S.jobs.length + ' 条')))
         + (nRun || nQ ? ` · ${nRun} 跑 / ${nQ} 排队` : '')
         + (S.typSec ? ` · 近期中位耗时 ${Math.round(S.typSec)}s` : ''))
      : '');
    try { cvKindOnlyBar(); } catch (e) { /* 提示条不在就不画 */ }
    if (!S.jobs.length) {
      box.innerHTML = '<div class="empty">' + esc(meta.empty) + '</div>';
      syncPickUI();
      return;
    }
    // 搜不到和一条都没有是两件事。以前共用一句"还没有任务"，人搜完以为记录没了。
    if (!shown.length) {
      // P149：搜框里打了像日期的词，要说明白"这里不按日期找"，并指去能按天看的那一层
      const _dh = _kf ? '' : qDateHintTxt(q);
      box.innerHTML = '<div class="empty">' + (_kf
        ? ('这一支路里没有' + (_kf === 'try' ? '试片' : '整片') + '。点上面的「看全部」回到全部。')
        : ('这一支路没有匹配「' + esc(q) + '」的任务。'
          + (_dh ? '<br>' + esc(_dh) : '换个词，或点工具条上的「清空」。'))) + '</div>';
      syncPickUI();
      return;
    }
    // 重画会丢滚动位置：翻到第 40 条点开详情回来，列表又跳回顶。这里记一下再还回去。
    const keepTop = box.scrollTop;
    try {
      if (!window.__p175Marked) {
        window.__p175Marked = 1;
        performance.mark('lanes:firstRow');
        // 一行搞定"首屏四个时刻"：html 解析到 head / 数据到手 / 第一行进 DOM。
        // 差值就是"等脚本"与"渲染"两段，谁也糊不了谁。
        performance.measure('lanes:head→data', 'lanes:html', 'lanes:data');
        performance.measure('lanes:data→firstRow', 'lanes:data', 'lanes:firstRow');
        performance.measure('lanes:head→firstRow', 'lanes:html', 'lanes:firstRow');
      }
    } catch (e) { /* 老浏览器没有 mark 就跳过，不影响渲染 */ }
    // P177：226 行模板拼成一个字符串再一次性塞进去。这里把"拼串"和"塞进去"分开打点——
    // 两件事的量级差很多，糊在一起就不知道省哪一段。
    const jobRow = (j) => {
      const bits = [];
      if (lane === 'reverse') {
        if (j.total_sec) bits.push(fmtT(j.total_sec));
        if (j.shots) bits.push(j.shots + ' 镜');
        if (j.avg_shot_sec) bits.push('均 ' + Number(j.avg_shot_sec).toFixed(2) + 's');
        if (j.silence_ratio !== null && j.silence_ratio !== undefined) bits.push('静音 ' + Math.round(j.silence_ratio * 100) + '%');
        if (j.speech_rate_cps) bits.push(Number(j.speech_rate_cps).toFixed(2) + ' 字/秒');
        if (j.talk_rate) bits.push('rate ' + j.talk_rate);
        // 排队中还没 probe，时长/镜数都没有：这里给个位次，卡片才不是一行空信息
        if (j.status === 'queued' && j.queue_pos) bits.push('队列第 ' + j.queue_pos + ' 位');
      } else if (lane === 'codev') {
        // 代码视频的行（P89）：几镜 / 多长 / 什么风格 / 渲了多少真帧。
        // 复用率是这一支路最能自查的数 —— 每镜都在动，复用率高就说明画面被冻住了。
        if (j.total_sec) bits.push(fmtT(j.total_sec));
        if (j.shots) bits.push(j.shots + ' 镜');
        if (j.style) bits.push(j.style);
        // P147：画幅已提到行首小标（arPillHtml），这串灰字里不再重复一次
        if (j.frames) bits.push((j.rendered != null ? j.rendered : '?') + '/' + j.frames + ' 真渲');
        if (j.reuse_pct) bits.push('复用 ' + Number(j.reuse_pct).toFixed(0) + '%');
        // P109：覆盖/继承搬上列表行。详情里那句"整段 465 帧里真算过 285 帧、曾被继承 180 帧"
        // 要翻到轴块才看得到；列表先给六个字，不点开也能判断"这条片子被真算过多少"。
        // P110：这一项做成可点的（`jump:` 前缀在渲染时换成链接），点了直接滚到覆盖那一屏。
        if (j.cover && Number(j.cover.span) > 0) {
          const cvR = Number(j.cover.rendered), cvS = Number(j.cover.span);
          const cvC = Number(j.cover.copied);
          const cvTxt = (cvR >= cvS ? '全覆盖 ' + cvS : '覆盖 ' + cvR + '/' + cvS)
            + (cvC ? ' · 继承 ' + cvC : '');
          bits.push('jump:' + cvTxt);
        }
        // P110：最后一趟真算是什么时候。只有累计的"算过多少"会让人以为
        // 那些帧现在还作数——四十几轮的任务里，最早那批可能早就不是这一版了。
        if (j.cover && j.cover.last_at) {
          bits.push('末次真算 ' + String(j.cover.last_at).replace('T', ' ').slice(5, 16));
        }
        // P90：配乐与接触表都是"有没有"，所以只在有值时上卡；没有就整条不出现，
        // 免得每行都挂一个"没配乐"的灰字。
        if (j.music) bits.push('♪ ' + j.music);
        // P125：音效几个、哪一套。跟「♪ 卡点」并排：一个是配乐，一个是动作音，
        // 回看时"这版是不是我试过的文字套"不该靠点进详情才知道。
        // P126：这一项做成可点的——点一下从这条片子**已落盘**的音效里切 3 秒来听。
        // 名字听着像不像样，光看"中性套 / 15 个"是判不出来的。
        if (j.sfx) bits.push('sfxtry:' + j.sfx);
        // P127：表和片各自是什么时候的。行上原来只有「末次真算」，那是帧被算过的时刻；
        // 改完表没点开始渲时它一文不变，人就看不出"我眼前这一版其实还没出片"。
        if (j.edit_at) {
          const fmtT = (s) => String(s || '').replace('T', ' ').slice(5, 16);
          bits.push('build:' + ('表 ' + fmtT(j.edit_at)
            + (j.film_at ? ' · 片 ' + fmtT(j.film_at) : ' · 还没出片')));
        }
        if (j.edit_newer) bits.push('改了没重渲');
        // P128：末次改动到底是哪一镜的哪个字段。「改了没重渲」只说了"改过"，
        // 而改的是第 2 镜还是第 7 镜，直接决定要重渲多少——这个数就在 edit_log.json 里。
        if (j.edit_last && j.edit_last.shot) {
          const _el = j.edit_last;
          const _fld = (_el.field_names || []).join('、') || '字段';
          bits.push('editlast:' + ('末次改动 第' + _el.shot + '镜 ' + _fld)
            + '\u0001' + (_el.at || ''));
        }
        if (j.contact) bits.push('接触表 ' + j.contact);
        // P133：这一版 vs 上一版的 SSIM。原来只有点进详情才看得见，而"这一镜改完
        // 要不要回退"常常是在列表上扫一眼就定的。做成可点的：点一下开详情、滚到那一行。
        // 逐镜点名只放在 title 里——行上已经挤，镜号是"要改回去时"才需要的细节。
        if (j.prev_ssim !== undefined && j.prev_ssim !== null) {
          // P133：同表重渲时逐镜都是 1.0000，那时写"掉得最多的是第 1 镜"就是假警报。
          // 整片已经是 1.0000（或者逐镜最差也 ≥0.99995）就说"实质没变"。
          const _flat = Number(j.prev_ssim) >= 0.99995
            || (j.prev_worst_ssim !== undefined && Number(j.prev_worst_ssim) >= 0.99995);
          const _ws = (!j.prev_worst) ? ''
            : (_flat ? '；逐镜都一样，这一版实质没变'
              : `；掉得最多的是第 ${j.prev_worst} 镜（${Number(j.prev_worst_ssim).toFixed(4)}）`);
          const _from = j.prev_from ? `上一次出片是任务 ${j.prev_from}` : '对的是本目录的上一版';
          bits.push('prevssim:' + `SSIM ${Number(j.prev_ssim).toFixed(4)}` + '\u0001' + (_from + _ws));
        }
        // P113：画面在不在动。这一项是"要不要点开看"的分水岭——一条条不动的片子
        // 在列表上也该是灰的，而不是等点进去才发现。没验过（老目录）就整条不出现。
        if (j.hud) {
          bits.push((j.hud_ok ? '条在动 ' : '条没在动 ') + (j.hud_note || ''));
          // P115：这次用的是哪把尺子，缩成一个圆点挂在行上（面积法实心、退回整数尺子空心）。
          // 那几个百分数可不可信，全看这一件事；但行上已经挤满，所以只留点，话放 title 里。
          if (j.hud_ruler) bits.push('ruler:' + j.hud_ruler + '\u0001' + (j.hud_ruler_note || ''));
        }
        // P113：响度。行上已有「♪ 3 卡点」，但"有没有配乐"和"响不响"是两件事：
        // −20 LUFS 的片子在列表上跟 −14 的长得一样，直到人拿手机放才发现听不见。
        if (j.loud) {
          bits.push((j.loud_ok ? '音量 ' : '音量⚠ ') + j.loud + (j.loud_note ? '（' + j.loud_note + '）' : ''));
        }
        // P91：试片行会写「试片 3.0s / 整段 25.2s」——两个数都在，才不会被当成"才 3 秒的片子"
        // P134：光有字不够。一条 1 秒探针和一条整片在列表上是同一副样子，扫一眼分不出来，
        // 于是"这条怎么才 2 MB"的疑问每次都要重新犯一遍。改成前缀 `probe:` → 渲染成
        // 带边框的小胶囊（视觉上与其它灰字分开），title 里写清"整段还没渲"与
        // "它与整片分开记账、不参与比上次提交"。
        if (j.preview_sec) {
          const _ps = Number(j.preview_sec).toFixed(1);
          const _po = j.preview_of ? Number(j.preview_of).toFixed(1) : '';
          bits.push('probe:' + '试片 ' + _ps + 's' + '\u0001'
            + ('只渲了前 ' + _ps + 's' + (_po ? '，整段 ' + _po + 's 还没渲' : '，整段还没渲')
              + '。试片与整片分开记账（成本账里是另一桶），不参与「比上次提交」'));
        }
        // P92：等在门口的任务必须能在列表上一眼认出来——否则人只会看到一条
        // 一直"运行中"的任务，然后以为它卡死了
        // P134：混音链自检没过也挂在这儿。它在详情里是一条警告，而警告是"按时间排的"、
        // 跟具体哪条片不绑定；列表上不挂，一条掉了旁白的片子跟"旁白正常、只是没字可念"
        // 的片子长得一模一样。这一格写"纯配乐"三个字就够了，原因进 title。
        // P136：两种原因分开。`mix` = 混音链自检没过（链子的事），
        // `voice` = 自检过了、旁白却没合成出来（音色/引擎的事）。
        // 前者改滤镜，后者改音色——措辞不分，人不知道该动哪一头。
        if (j.voiceless) {
          const _vk = (j.voiceless_kind === 'voice') ? 'voice' : 'mix';
          bits.push('voiceless:' + _vk + '\u0001' + j.voiceless);
        }
        // P160：成片体检。原来只在详情里，列表上一片"看着都还行"——
        // 黑帧 1.2 秒、末尾 3.6 秒没人声、有一镜只有 1.4 秒的片子，
        // 和一条干净片子长得一模一样。没过的挂红胶囊，通过的挂一句灰字：
        // 「验过」本身也是信息，否则分不清"没毛病"和"没验"。
        if (j.media_ok === true || j.media_ok === false) {
          bits.push('media:' + (j.media_ok ? '体检通过' : '体检没过')
            + '\u0001' + (j.media_prof ? ('按 ' + j.media_prof + ' 档量；') : '')
              + (j.media_note || '') + '\u0001' + (j.media_at || '')
            + '\u0001' + (j.media_hum ? ('、' + j.media_hum) : '')
            + '\u0001' + (j.media_short ? ('；' + j.media_short + ' 镜短于 '
              + Number(j.media_short_min || 0).toFixed(1) + ' 秒') : ''));
        }
        // P136：prev 里钉住的那一份还剩几天。钉住是"不许被裁掉"的保护，而保护是会过期的——
        // 快到期却只在详情里写着，等于"等片子被裁了才发现"。行上给一句话就够了。
        if (j.prev_pin_left != null && Number(j.prev_pin_left) >= 0 && j.prev_pin_until) {
          bits.push('pin:' + Number(j.prev_pin_left) + '\u0001' + j.prev_pin_until
            + '\u0001' + (j.prev_pin_expired ? '1' : ''));
        }
        if (j.gate_state === 'waiting') bits.push('⏸ 待确认');
        else if (j.gate_state === 'timeout') bits.push('门超时未确认');
        // P105：帧图探活的结果要回到列表行。详情里写着"帧图打不开"，列表行却还是
        // 一副"什么都在"的样子，就是同一件事两个说法——这条也是这一批要收掉的那类。
        if (S.frameDead[j.id] || j.frames_dead === true) {
          // P106：优先用这一趟页面上数出来的个数，其次用服务端落的账。
          const dn = Number((S.frameDeadN || {})[j.id] || j.frames_dead_n || 0);
          bits.push(dn > 0 && dn < 99 ? `${dn} 个比点帧打不开` : '帧图打不开');
        }
        if (j.status === 'queued' && j.queue_pos) bits.push('队列第 ' + j.queue_pos + ' 位');
      } else {
        if (j.total_sec) bits.push(fmtT(j.total_sec));
        if (j.sentences) bits.push(j.sentences + ' 句');
        if (j.shots) bits.push(j.shots + ' 板');
        if (j.engine) bits.push(j.engine + (j.rate ? ' ' + j.rate : ''));
        // P147：画幅已提到行首小标（arPillHtml），这里不再重复
        if (j.ok === true) bits.push('校验通过');
        if (j.ok === false) bits.push('校验有问题');
        // P73：两个上限账只在非 0 时上卡 —— 0 是常态，常态不该占位置。
        // capped = 静帧复用撞 max_copy 的次数，sec_forces = 整秒边界强制真渲次数；
        // 两者都代表"本该省下的渲染没省下"，是能自查的画面/性能信号。
        if (j.capped) bits.push(`复用撞上限 ${j.capped} 次`);
        if (j.sec_forces) bits.push(`整秒强制渲染 ${j.sec_forces} 次`);
        // P86：插画背景上台面。0 镜是常态（没配图就是纯色底），不占位置；
        // 压暗值只在这一片真的有图时才有意义，自适应开着就标个「自」。
        if (j.art_n) {
          bits.push('插画 ' + j.art_n + ' 镜'
            // P110：有上限就把上限一起写出来——"3 镜"到底是全部还是被上限压过，得看得出来。
            + (j.art_max ? '/ 上限 ' + j.art_max : '')
            // P111：想要几张、被砍掉几张。"配 6 张"到底是刚好够，还是想画 8 被压到 6，
            // 只有把 want/cut 一起写出来才分得清——这也是这一片"出了几次图"的口径。
            + (j.art_want ? '（想画 ' + j.art_want
              + (j.art_cut ? '、上限压掉 ' + j.art_cut : '') + '）' : '')
            + (j.art_scrim != null ? ' · 压暗 ' + Number(j.art_scrim).toFixed(2) : '')
            + (j.art_auto === false ? '（固定）' : ''));
        }
        // P87：降级镜。只在 >0 时出现 —— "配了图但压到最暗也读不清，退回了纯色底"
        // 是这条片子最该被看见的一件事，藏在详情里等于没说。
        if (j.art_fb > 0) bits.push(`其中 ${j.art_fb} 镜降级纯色底`);
        // P160：成片体检也上口播行（与代码视频同一套口径、同一份账）。
        if (j.media_ok === true || j.media_ok === false) {
          bits.push('media:' + (j.media_ok ? '体检通过' : '体检没过')
            + '\u0001' + (j.media_prof ? ('按 ' + j.media_prof + ' 档量；') : '')
              + (j.media_note || '') + '\u0001' + (j.media_at || '')
            + '\u0001' + (j.media_hum ? ('、' + j.media_hum) : '')
            + '\u0001' + (j.media_short ? ('；' + j.media_short + ' 镜短于 '
              + Number(j.media_short_min || 0).toFixed(1) + ' 秒') : ''));
        }
        // P88：氛围底。只在开着的时候说一句（关掉是默认以外的事，列表不必每次都念）。
        if (j.scene && j.scene.on) {
          bits.push('氛围底 ' + Number(j.scene.strength != null ? j.scene.strength : 0.6).toFixed(2));
        }
      }
      // 排队中的卡：位次 + 预计开始（talk / reverse 同一套口径）
      if (j.status === 'queued') {
        if (j.queue_pos && lane !== 'reverse') bits.push('队列第 ' + j.queue_pos + ' 位');
        const ahead = (j.queue_ahead != null && j.queue_ahead !== '')
          ? Number(j.queue_ahead)
          : Math.max(0, (Number(j.queue_pos) || 1) - 1);
        const eta = (LB && S.typSec) ? LB.estimateWaitSeconds(ahead, S.cap, S.typSec) : null;
        if (eta) bits.push('约 ' + eta + 's 后开始');
      }
      // P126：缩略图懒加载。226 条口播一次铺开就是 226 个 png 请求（每张 48KB），
      // 服务端每请求一线程、还要跟列表接口抢 GIL —— 首屏实测 2.5 秒里一多半在排队
      // 等这些帧图。loading="lazy" 把并发压到"视口里那几张"，往下滚才接着取。
      // P174：这个格子 CSS 定的是 76×43，以前拉的是原图——113 张封面合计 7.86 MB，
      // 最大一张 1.33 MB，一张图能把一整屏的带宽吃干净。这里优先走服务端的同目录缩图
      // （`<名>_t320.webp`，第一次缩完就落盘），缩图没生成就 onerror 退回原图一次，
      // 退回也失败就把格子藏掉，别留个破图标。宽高属性与 CSS 一致，省一次重排。
      const thumbSrc = j.thumb_url || j.poster_url || '';
      const thumb = thumbSrc
        ? `<img class="thumb" src="${esc(thumbSrc)}" alt="" width="76" height="43"
             loading="lazy" decoding="async" data-full="${esc(j.poster_url || '')}"
             onerror="var f=this.dataset.full;if(f&&this.src!==f){this.src=f;this.dataset.full='';}else{this.style.visibility='hidden';}">`
        : `<div class="thumb ph">${lane === 'reverse' ? '无表' : '无帧'}</div>`;
      const head = lane === 'reverse'
        // 参考片名：跑完的取 probe.json 里的 src_name；排队/在跑的还没 probe，
        // 服务端会用提交时的 reverse_src 兜一个 src_name（否则卡片是「（无参考片）」）。
        ? (j.src_name || outLabel(j.output_rel || j.output)
           || (j.status === 'queued' ? (j.queue_note || '排队等待并发名额…') : '（无参考片）'))
        // 排队中的任务还没跑到"写 input.txt"那一步，script_head 是空的：
        // 这时把排队原因当标题，卡片才不是一行"（无口播稿副本）"。
        // P122：再加一层产出目录兜底 —— 轻剪辑与代码视频本来就没有口播稿，
        // 61 条行全是同一个占位等于没有标题，搜索也就白搭。
        : (j.script_head || outLabel(j.output_rel || j.output)
           || (j.status === 'queued' ? (j.queue_note || '排队等待并发名额…') : '（无口播稿副本）'));
      // P122：勾选框最前、删除键最后。两个都 stopPropagation —— 整卡点击是打开详情。
      const picked = !!(S.pick && S.pick.has(String(j.id)));
      return `<div class="job ${j.id === S.sel ? 'sel' : ''}" data-jid="${esc(j.id)}" data-st="${esc(j.status || '')}">
        <label class="pick" title="勾上这条，可批量删"><input type="checkbox" data-pick="${esc(j.id)}"${picked ? ' checked' : ''}></label>
        ${thumb}
        <div class="body">
          <div class="l1">${statusChip(j.status)}
            <span class="id">${esc(j.id)}</span>
            <span style="color:var(--fg3);font-size:12px">${esc((j.started_at || '').replace('T', ' ').slice(0, 16))}</span>
            ${arPillHtml(j.ar)}
          </div>
          <div class="head" title="${esc(j.src || j.script_head || j.output || '')}">${esc(head)}</div>
          <div class="l2">${bits.map((b) => {
            // P110：覆盖那一项要能点。点一下直接打开详情并滚到覆盖那一屏——
            // 以前行上给了"覆盖 285/465"，人点开详情还要自己往下找那段解释。
            if (typeof b === 'string' && b.indexOf('jump:') === 0) {
              return `<a href="javascript:void(0)" class="cover-jump" data-jid="${esc(j.id)}"
                title="点开这条任务，直接跳到覆盖那一屏">${esc(b.slice(5))}</a>`;
            }
            // P126：音效那一项点了就地试听（切 3 秒，不重算）
            if (typeof b === 'string' && b.indexOf('sfxtry:') === 0) {
              return `<a href="#" class="sfx-try" data-jid="${esc(j.id)}"
                title="从这条片子已经混好的音效里切 3 秒，听一下这套套子的手感（不重算）">♪ ${esc(b.slice(8))}</a>`;
            }
            // P133：这一版 vs 上一版的画质差。点一下开详情并滚到那一行——
            // 行上给数、点开给逐镜明细，两步接上就不用再自己往下找。
            if (typeof b === 'string' && b.indexOf('prevssim:') === 0) {
              const _pv = b.slice(9).split('\u0001');
              return `<a href="javascript:void(0)" class="prev-cmp" data-jid="${esc(j.id)}"
                title="${esc(_pv[1] || '')} · 点开这一条，直接跳到并排画质那一行">⟲ ${esc(_pv[0] || '')}</a>`;
            }
            // P134：试片胶囊。看一眼就知道"这是一条探针"，不必点开详情才不会拿它当整片。
            // P135：胶囊本身可点——"这是一条试片"之后的一个问题一定是"那它整段长什么样、
            // 上一条整片是什么数"，答案在详情页。点了开详情并滚到「这条片子」那一块。
            if (typeof b === 'string' && b.indexOf('probe:') === 0) {
              const _pb = b.slice(6).split('\u0001');
              return `<a href="javascript:void(0)" class="probe-pill probe-jump"
                data-jid="${esc(j.id)}"
                title="${esc((_pb[1] || '') + '　· 点开看整段（这条试片所在的详情）')}">${esc(_pb[0] || '')}</a>`;
            }
            // P134：混音链自检没过 → 这条是纯配乐出片（没有旁白）。
            // 行上不挂的话，它跟一条"旁白正常、只是没人说话"的片子在列表上长得一样。
            // P136：编码改成 `voiceless:<kind>\u0001<原因>`，两种原因两套措辞。
            if (typeof b === 'string' && b.indexOf('voiceless:') === 0) {
              const _vb = b.slice(10).split('\u0001');
              const _kind = _vb[0] === 'voice' ? 'voice' : 'mix';
              const _why = _vb[1] || '';
              const _txt = _kind === 'voice' ? '纯配乐⚠' : '纯配乐';
              const _ti = _kind === 'voice'
                ? ('这条本该有人声，旁白没合成出来：' + _why
                  + '。片子里只有配乐——先看音色/引擎，再出一遍')
                : ('混音链自检没过：' + _why
                  + '。C6 在长编码前空跑了一遍滤镜图，不过就回落纯配乐——'
                  + '宁可交一条只有配乐的，也不交一条"报错但看着像成品"的空音轨');
              return `<span class="voiceless-pill" title="${esc(_ti)}">${esc(_txt)}</span>`;
            }
            // P136：钉住还剩几天。≤3 天转警示色 —— 保护快过期这件事，
            // 等片子被裁掉再说就晚了。
            if (typeof b === 'string' && b.indexOf('pin:') === 0) {
              const _pb = b.slice(4).split('\u0001');
              const _d = Number(_pb[0] || 0);
              const _until = _pb[1] || '';
              const _exp = _pb[2] === '1';
              if (_exp) {
                return `<span class="voiceless-pill" title="钉住已过期：这份 prev 不再受保护，会按「最多留几份」被裁掉。要留就再点一次「钉住这版」">钉已过期</span>`;
              }
              const _soon = _d <= 3;
              return `<span${_soon ? ' class="voiceless-pill"' : ''}
                style="${_soon ? '' : 'color:var(--fg3)'}"
                title="prev 里这一份被钉到 ${esc(_until)}（还剩 ${_d} 天）。钉住的不占「最多留几份」的名额，过期后仍按上限裁">钉住${_soon ? '仅剩' : ''} ${_d} 天</span>`;
            }
            // P127：表和片的时刻。悬停解释这两个时间是怎么来的——
            // 不解释的话"表 12-27 13:41"会被当成"这条任务提交的时间"。
            if (typeof b === 'string' && b.indexOf('build:') === 0) {
              return `<span title="「表」是剪辑表 edit.json 上次被改的时刻，「片」是 final 目录里最新一条 mp4 的时刻。表比片新＝改完还没点开始渲">${esc(b.slice(6))}</span>`;
            }
            // P128：末次改动（第几镜的哪个字段 / 什么时候）。灰字、带悬停——
            // 它是"要重渲多少"的依据，不是警告，所以不用警示色；但必须能看见。
            if (typeof b === 'string' && b.indexOf('editlast:') === 0) {
              const _pp = b.slice(9).split('\u0001');
              return `<span class="edit-last" title="改动的记账在运行目录的 edit_log.json：哪一镜、哪个字段、旧值→新值、什么时候。改了第 N 镜，前 N-1 镜的帧还能复用">${esc(_pp[0] || '')}</span>`;
            }
            // P127：表比片新。用警示色，扫列表时一眼能看到哪些行"眼前这版还没出片"。
            if (b === '改了没重渲') {
              return '<span style="color:var(--bad)" title="剪辑表比成片新：这条改完还没渲，列表里看到的是上一版片子">改了没重渲</span>';
            }
            // P115：尺子微标。实心＝面积法（宽度是浮点，台阶读得出来），
            // 空心＝退回了整数尺子（只有 1/2/3 三档，判冻更保守）。
            if (typeof b === 'string' && b.indexOf('ruler:') === 0) {
              const parts = b.slice(6).split('\u0001');
              const kind = parts[0] || '';
              const sub = kind === 'span_sub';
              const why = sub
                ? '面积法：条右端的过渡像素按覆盖率折成小数，宽度是浮点，逐帧台阶读得出来'
                : ((kind === 'span_int' || kind === 'span')
                  ? '退回了整数尺子：面积法在这条片子上不稳，只能用整数列宽（台阶会粗一档）'
                  : '这把尺子没记下名字（' + kind + '）');
              const note = parts[1] ? '。' + parts[1] : '';
              return `<span class="ruler-dot${sub ? '' : ' hollow'}"
                title="${esc(why + note)}"></span>`;
            }
            // P160：成片体检。没过挂红胶囊，通过挂一句灰字带绿点——
            // 「验过」和「没毛病」是两件事，页面必须分得清（老目录没有这份账就不挂）。
            // 悬停里把门限文件和"重新体检"指出来：看完这句，下一步就是去复量。
            if (typeof b === 'string' && b.indexOf('media:') === 0) {
              const _mb = b.slice(6).split('\u0001');
              const _bad = (_mb[0] || '').indexOf('没过') >= 0;
              const _ti = (_mb[1] || '') + (_mb[3] || '') + (_mb[4] || '')
                + (_mb[2] ? '　· 体检于 ' + _mb[2] : '')
                + '　· 门限在 config/media_check.json；改完点详情里的「重新体检」即时复量（不重跑管线）';
              return `<a href="javascript:void(0)" class="media-pill${_bad ? ' bad' : ''}"
                data-jid="${esc(j.id)}" title="${esc(_ti)}">${esc(_mb[0] || '')}</a>`;
            }
            return '<span>' + esc(b) + '</span>';
          }).join('')}</div>
          ${warmFailLine(j)}
          ${whyLine(j)}
        </div>
        <button class="ghost job-del" type="button" data-del="${esc(j.id)}"
          title="删掉这条任务（只删任务库里的记录，盘上的产物不动）">✕</button>
      </div>`;
    };
    // P177：把这一版的"一行长什么样"留给 refreshRows——补摘要、单条再试都只换那几行。
    rowRenderer = jobRow;
    rowRendererLane = lane;
    // P177：这一屏会被画两遍——首屏一次（fetch），预热带数据回来再一次（preItems）。
    // 第二遍以前是整屏重画：刚画好的一屏连同滚动位置、勾选、正在看的那一行全部推倒重来，
    // 人会看到列表"闪一下"。同一批行（id 序列一样）就只换内容真变了的那几行。
    // force 是 refreshRows 那条"就是要重画这几行"的路，不许被这里吞掉；
    // preItems === S.jobs 是"筛选词变了，拿现成数据重画一遍"那条路（setQ / 全选），
    // 数据没变但该画的行变了——这条也不能被短路吞掉，否则筛出 10 条页面还是 226 行。
    const sameBatch = prevJobs.length > 0 && prevJobs.length === items.length
      && preItems !== S.jobs
      && prevJobs.every((j, i) => String(j.id) === String((items[i] || {}).id));
    if (PROF) {
      try {
        (window.__p177D = window.__p177D || []).push({
          t: Math.round(performance.now()), pre: Array.isArray(preItems), force: !!force,
          pn: prevJobs.length, en: items.length, same: !!sameBatch
        });
      } catch (e) { /* 记不上不影响画 */ }
    }
    if (!force && Array.isArray(preItems) && sameBatch) {
      const changed = items.filter((nj, i) => JSON.stringify(nj) !== JSON.stringify(prevJobs[i]));
      if (!changed.length) return;                    // 一模一样，一个像素都不用动
      pmark('lanes:listPatch');
      const kids = Array.prototype.slice.call(box.children).filter((el) => el && el.dataset && el.dataset.jid);
      changed.forEach(function (nj) {
        const id = String(nj.id);
        const el = kids.filter((x) => x.dataset.jid === id)[0];
        if (!el) return;
        const tmp = document.createElement('div');
        tmp.innerHTML = jobRow(nj);
        if (tmp.firstElementChild) el.replaceWith(tmp.firstElementChild);
      });
      try { renderFailGroups(); } catch (e) { /* 分组画不出来不影响列表 */ }
      try { syncPickUI(); } catch (e) { /* 同上 */ }
      return;
    }
    // P177：首屏只拼前 24 行（一屏就是六七行），余下的等这一帧画出来再接上去。
    // 追加都在末尾，前面的行不动，滚动位置就不会跳；补完再把位置还回去。
    // 实测 226 行拼串 + 一次性塞进去约 30 ms——不是大头，但它是首帧前面那一段里唯一能挪的。
    const CHUNK_FIRST = 24;
    const CHUNK_REST = 48;
    // P178：余下 202 行怎么补，两种做法差一个量级，所以给个把手。
    // "一批一等帧"（P177 的做法）补完要 169 ms，其中大半是 4 次等帧；
    // 余下 202 行本身只有二十几毫秒的活。默认改成首帧后一次补完，地址带
    // ?rest=chunk 退回旧做法，两侧同机交替才量得清这一步值多少。
    const REST_ALL = !/[?&]rest=chunk/.test(location.search);
    // 慢机保护：一次性补完在慢机上会变成一段很长的任务。头一批量到超过这个数，
    // 余下的自动退回"一批一等帧"——宁可多等几帧，也不要一次卡死半秒。
    const REST_SLOW_MS = 25;
    // 对照把手：?rows=all 退回"一次拼全"的旧做法，两侧才量得清分批省了多少。
    const NO_CHUNK = /[?&]rows=all/.test(location.search);
    const firstRows = NO_CHUNK ? shown : shown.slice(0, CHUNK_FIRST);
    const restRows = NO_CHUNK ? [] : shown.slice(CHUNK_FIRST);
    // P177：这一屏可能被画两遍（首屏一次、预热带数据再进来一次）。上一遍如果还有
    // 批次没补完，它不能往新画的那一屏里继续塞——每一遍领一个号，号变了就停手。
    const gen = (S.listGen = Number(S.listGen || 0) + 1);
    const rowsHtml = firstRows.map(jobRow).join('');
    pmark('lanes:listStr');
    box.innerHTML = rowsHtml;
    // P177：这里原来读 box.scrollHeight 求"夹紧值"。226 行刚写进 DOM，这一读就把
    // 整表的同步布局顶上来——首帧被它堵在后面。直接赋值，浏览器自己会夹到最大值。
    box.scrollTop = keepTop;
    pmark('lanes:listHtml');
    // P177：写进 DOM 之后还剩三件重活——量行高（要读 24 次布局）、给每一行挂十来个入口、
    // 画失败分组与补缺摘要。它们只决定"点得动"，不决定"这一屏长什么样"。
    // 实测首行入 DOM 到真正画出来隔 85–132 ms，其中紧跟着一段 54–59 ms 长任务，就是这段。
    // 现在先让浏览器把这一帧画出来，再把它们挂上去。
    const finishList = function () {
      roweightTick(lane);
      syncPickUI();
      bindJobsOnce(box);
      pmark('lanes:listBind');
      // P177：余下的行接上去。委托绑定挂在容器上，新加进来的行天然继承，不必再绑一遍。
      // P178：默认一次补完（余下 202 行本身约二十几毫秒），不再"一批一等帧"；
      // 慢机上头一批超过 REST_SLOW_MS 就自动退回分批，避免一次卡死。
      (function appendRest() {
        if (!restRows.length) { pmark('lanes:listDone'); return; }
        let i = 0;
        let mode = REST_ALL ? 'all' : 'chunk';
        let busy = false;
        // 补行前的位置：人要是已经滚开了，补完就不许把他拽回原处（P177 那版无条件还回去）
        const topBefore = (function () { try { return box.scrollTop; } catch (e) { return 0; } })();
        if (PROF) (window.__p178R = window.__p178R || []);
        const done = function () {
          try { box.removeEventListener('scroll', onNearEnd); } catch (e) { /* 没挂上也无妨 */ }
          pmark('lanes:listDone');
          // 行补齐了，总高才够原来的位置；这时把位置还回去，不然停在半路。
          // 但只在"位置没被人动过"的时候还。
          try {
            if (Math.abs(box.scrollTop - topBefore) <= 4) box.scrollTop = keepTop;
          } catch (e) { /* 不还也不影响看得见的部分 */ }
        };
        // P178：万一这一步被拆成了几段（慢机），人在中途滚到已经渲染出来的末尾，
        // 看见的就是"列表到底了"——其实后面还排着两百条。这时候别再等下一帧，
        // 当场把余下的补上去。只在"底下不足一屏"时触发，正常滚动不打扰。
        const onNearEnd = function () {
          if (gen !== S.listGen || i >= restRows.length) return;
          let rest = 0;
          try { rest = box.scrollHeight - box.scrollTop - box.clientHeight; } catch (e) { return; }
          if (rest > 120) return;
          step();
        };
        const step = function () {
          // P179：有人正在点开详情——先让他把那一屏拿到手，补行等他回来再继续。
          // 记下继续的入口，resume 时从这儿接着塞，不重排、不丢滚动位置。
          if (_restHold > 0) { _restWake = step; return; }
          if (busy) return;                   // 滚到底与下一帧可能一起到，只认一个
          if (gen !== S.listGen) return;      // 这一屏已经被下一遍重画了，别再往里塞
          if (i >= restRows.length) { done(); return; }
          busy = true;
          let n = 0;
          const t0 = performance.now();
          try {
            while (i < restRows.length) {
              const take = Math.min(CHUNK_REST, restRows.length - i);
              const part = restRows.slice(i, i + take).map(jobRow).join('');
              i += take;
              try { box.insertAdjacentHTML('beforeend', part); }
              catch (e) { return; }           // 插不进去就别再往下排了
              n += take;
              if (mode === 'chunk') break;    // 对照侧：一批一等帧，跟 P177 一模一样
              // P178：超预算时也不是掉头就走。这一批 48 行实测只要 3–6 ms，202 行全塞 15–19 ms；
              // 真到超预算的时候，通常已经塞得差不多了——这时候再让出一帧，等的可能是一两百
              // 毫秒（机器上有别的活时实测等过 600 ms），比一口气塞完贵得多。所以只有
              // 「超预算 且 后面还排着两批以上」才退回分批。
              if (performance.now() - t0 > REST_SLOW_MS && (restRows.length - i) > CHUNK_REST * 2) {
                mode = 'slow';
                break;
              }
            }
          } finally {
            busy = false;
          }
          if (PROF) {
            try { window.__p178R.push([mode, n, Math.round(performance.now() - t0)]); } catch (e) { /* 账记不上不影响补行 */ }
            pmark('lanes:restBatch');
          }
          if (gen !== S.listGen) return;
          if (i < restRows.length) pLater(step); else done();
        };
        box.addEventListener('scroll', onNearEnd, { passive: true });
        pLater(step);
      })();
      // 再往后一档：失败分组要重排面板，补摘要还要发请求、改若干行——都不该抢这一帧。
      pLater(function () {
        try { renderFailGroups(); } catch (e) { /* 分组画不出来不影响列表 */ }
        if (!Array.isArray(preItems)) {
          try { warmRetryBind(); } catch (e) { /* P141：失败行上的「再试一次」按钮 */ }
          try { warmScreen(lane); } catch (e) { /* 补不补得上都不该挡住列表 */ }
        }
      });
    };
    if (SYNC_PAINT) {
      finishList();
      // 对照侧也要有一个"画出来了吗"的时刻，口径与另一侧一致：同样是"下一帧之后的那个任务"。
      // 只打点，不做事——对照的目的只是让两边的 paint 可对齐。
      try {
        requestAnimationFrame(() => { setTimeout(() => pmark('lanes:listPaint'), 0); });
      } catch (e) { /* 老浏览器没有 rAF 就没有这一格 */ }
    } else afterFirstPaint(finishList);
  }

  // P177：行上原来有十来个入口，每画一次列表就 querySelectorAll 十几遍，再给 226 行各挂
  // 十来个监听（几千个闭包、几万次 DOM 查询），全挤在首帧前面。改成容器上一条 click +
  // 一条 change：用 closest 认目标，命中"行内控件"就先处理并收工（等价于原来那个
  // stopPropagation），都没命中才轮到"整卡点击 = 打开详情"。顺带解决每重画一次就重挂一遍。
  function bindJobsOnce(box) {
    if (!box || box.dataset.p177Bound) return;
    box.dataset.p177Bound = '1';
    box.addEventListener('click', onJobsClick);
    box.addEventListener('change', onJobsChange);
    // P179：划过一条就预取它的明细（180 ms 停住才算），点下去时后端多半已经缓存好。
    box.addEventListener('mouseover', onJobsOver);
  }

  // "开详情 → 等某一块出现 → 滚过去"。P110/P131/P133/P135/P160 五个入口只差滚到哪儿。
  function jumpDetail(jid, finder) {
    if (!jid) return;
    Promise.resolve(openDetail(jid)).then(function () {
      scrollToWhenReady(finder);
    }).catch(function () { });
  }

  function onJobsClick(ev) {
    const t = ev.target;
    if (!t || !t.closest) return;
    // 勾选区：以前挂 stopPropagation 只为"勾一下别把详情拉出来"。这里直接收工。
    if (t.closest('.pick')) return;
    // 行首画幅小标：按这个画幅筛
    const ar = t.closest('[data-arpill]');
    if (ar) { ev.stopPropagation(); ev.preventDefault(); qArPick(ar.dataset.arpill); return; }
    // 删这一条（只删任务库记录，盘上产物不动）
    const del = t.closest('[data-del]');
    if (del) { ev.stopPropagation(); delOne(del.dataset.del, del); return; }
    // 行上小喇叭：从已混好的音效里切 3 秒听
    const sfx = t.closest('.sfx-try');
    if (sfx) { ev.stopPropagation(); ev.preventDefault(); sfxTry(sfx.dataset.jid, sfx); return; }
    // 行上「复制」原因
    const why = t.closest('.whycopy');
    if (why) { ev.stopPropagation(); copyText(why.dataset.why || '', why); return; }
    // 覆盖那一格：滚到详情里覆盖那一屏
    const cov = t.closest('.cover-jump');
    if (cov) {
      ev.stopPropagation();
      jumpDetail(cov.dataset.jid, function () {
        return document.getElementById('covBlock') || document.getElementById('axisBlock');
      });
      return;
    }
    // 上一版画质差：滚到并排画质
    const prev = t.closest('.prev-cmp');
    if (prev) { ev.stopPropagation(); jumpDetail(prev.dataset.jid, prevCmpFinder); return; }
    // 试片胶囊：滚到「这条片子」
    const probe = t.closest('.probe-jump');
    if (probe) {
      ev.stopPropagation(); ev.preventDefault();
      jumpDetail(probe.dataset.jid, function () {
        return document.getElementById('filmBlock') || document.getElementById('detailBody');
      });
      return;
    }
    // 成片体检胶囊：滚到体检那一块
    const media = t.closest('.media-pill');
    if (media) {
      ev.stopPropagation(); ev.preventDefault();
      jumpDetail(media.dataset.jid, function () {
        return document.getElementById('mediaBlock') || document.getElementById('detailBody');
      });
      return;
    }
    // 都不是控件，才轮到"整卡点击 = 打开详情"
    const row = t.closest('.job');
    if (!row) return;
    const jid = row.dataset.jid;
    if (!jid) return;
    const p = Promise.resolve(openDetail(jid));
    // P131：失败的行点开就直接滚到「问题」块——点它就是为了看为什么挂了
    if (row.dataset.st === 'error') {
      p.then(function () { scrollToWhenReady(probFinder); }).catch(function () { });
    }
  }

  function onJobsChange(ev) {
    const t = ev.target;
    if (!t || !t.closest) return;
    const inp = t.closest('[data-pick]');
    if (!inp) return;
    const id = String(inp.dataset.pick || '');
    if (!id) return;
    if (!S.pick) S.pick = new Set();
    if (inp.checked) S.pick.add(id); else S.pick.delete(id);
    syncPickUI();
  }

  // P139：按屏预热。判"缺"的标准只有一条：这一行该有摘要却什么都没有。
  // 不判"摘要旧不旧"——旧不旧由服务端 TTL 与签名管，页面不该猜。
  let warmScreenBusy = false;
  function needWarm(j, lane) {
    if (!j || !j.id) return false;
    if (j.status === 'running' || j.status === 'queued') return false;
    if (lane === 'codev') return !j.total_sec && !j.shots;
    if (lane === 'talk' || lane === 'reverse') return !j.script_head;
    return false;
  }
  // P140：补摘要也有"没补上"这回事。P139 只把成功的记账，失败的一条从数字里消失——
  // 于是"要补 12 条、回来 3 条"看起来像是"9 条本来就不缺"。现在失败的也点名，
  // 并在那一行的行上挂一句灰字：这条摘要是真的补不出来，不是还在路上。
  // 注意：这个名字不能叫 warmLine —— P50 的启动预热状态条已经占了那三个字
  // （同一作用域里后声明的函数会把先声明的盖掉，列表行于是每行渲染出一个 "undefined"）。
  // P141：这句话原来只有"没补上"四个字，人能做的只有整支路重开一次——重开要重查
  // 三四十行，只为了再试一条。现在这句话本身带一个按钮：只补这一条。
  // 按钮必须 stopPropagation：行上挂着 openDetail，不拦就点开详情卡了。
  let warmRetryBusy = false;
  // P142：没补上要说清是哪一种。三种原因人要做的事完全不同（没有目录 / 目录不在 /
  // 目录在但没摘要），只写"摘要没补上"等于让人自己去猜。原因由服务端各条带回，
  // 存在 S.warmWhy 里跟着行一起画；title 再挂一遍完整两句。
  function warmFailWhy(jid) {
    const m = S.warmWhy || {};
    return String(m[String(jid || '')] || '');
  }
  function warmFailLine(j) {
    if (!j || !j.id) return '';
    const s = S.warmFail;
    if (!s || !s.size || !s.has(String(j.id))) return '';
    const why = warmFailWhy(j.id);
    // P143：原因这句做成可点——点它打开这条任务的详情，并滚到「这条片子的问题」那一块。
    // 只写"目录里没有可读的摘要文件"还是得人自己去翻；能一路点过去，才知道缺的到底是哪一步。
    return '<div class="warmfail" title="这条任务的摘要这一屏补过一次没补出来'
      + (why ? ('：' + why) : '（试片 / 早期目录 / 正在写）')
      + '。点原因看这条任务的问题块，点「再试一次」只补这一条">摘要没补上'
      + (why
        ? '<a href="javascript:void(0)" data-warm-why="' + esc(String(j.id)) + '"'
          + ' style="color:var(--fg3);margin-left:6px;text-decoration:underline dotted">· '
          + esc(why) + '</a>'
        : '')
      + '<a href="javascript:void(0)" data-warm-retry="' + esc(String(j.id)) + '"'
      + ' style="margin-left:10px;color:var(--run)">再试一次</a></div>';
  }
  // 点原因：开这条任务的详情，滚到问题块；这一条没有问题块（比如任务本来就没产出目录）
  // 就滚到详情卡，并说清"没有那一块"是因为什么。
  // 找块复用 P131 的 probFinder（按标题认，不记 id）：支路不同，块的位置和 id 都不同。
  // 详情卡顶部的一条说明：给"点进来却没停在该停的地方"一个解释。
  // 不能用详情里那个 setTip——它是 renderCodevDetail 内部的局部函数，从这里调
  // 只会 ReferenceError 并被 try 吞掉，页面上永远不出现（P143 第一趟就踩了）。
  function warmWhySay(line) {
    const card = $('detailCard');
    if (!card) return;
    let el = document.getElementById('warmWhyNote');
    if (!el) {
      el = document.createElement('div');
      el.id = 'warmWhyNote';
      el.style.cssText = 'margin:10px 0 0;padding:8px 10px;background:var(--bg2);'
        + 'border-left:2px solid var(--warn);font-size:12px;color:var(--fg2);line-height:1.7';
      card.insertBefore(el, card.firstChild);
    }
    el.hidden = false;
    el.textContent = String(line || '');
  }
  function warmWhyClear() {
    const el = document.getElementById('warmWhyNote');
    if (el) { el.hidden = true; el.textContent = ''; }
  }
  async function warmWhyJump(jid) {
    const id = String(jid || '');
    if (!id) return;
    try { await openDetail(id); } catch (e) {
      try { jobNote('这条任务打不开详情：' + String((e && e.message) || e), 'bad'); } catch (e2) { /* 顶部条不在 */ }
      return;
    }
    const blk = (typeof probFinder === 'function') ? probFinder() : null;
    // probFinder 自己会退到第一个 qc 块（P131 的兜底）。所以"非空"不等于"真是问题块"：
    // 停在一张 🧾 卡片上却什么都不说，人会以为跳错了。
    const isProb = !!(blk && blk.querySelector
      && /问题/.test(String((blk.querySelector('.qc-h') || {}).textContent || '')));
    const tgt = blk || $('detailCard');
    if (tgt && tgt.scrollIntoView) {
      try { tgt.scrollIntoView({ block: 'center', behavior: 'smooth' }); } catch (e) { /* 老浏览器不支持 behavior */ }
    }
    if (!isProb) {
      // 顶部提示条会被下一次列表刷新清掉，所以这一句同时写到详情卡顶上（两处都写，
      // 人从列表点进来停在详情上，至少有一处还在）。
      const why = warmFailWhy(id);
      const line = '这条任务没有「这条片子的问题」那一块——' + (why
        ? why + '，所以没有片子级的问题可列，先停在这片的第一块。'
        : '摘要这一屏没补出来，片子级的问题也就无从列起，先停在这片的第一块。');
      try { jobNote(line, null); } catch (e) { /* 顶部条不在 */ }
      try { warmWhySay(line); } catch (e) { /* 详情卡没挂上 */ }
    } else {
      try { warmWhyClear(); } catch (e) { /* 没有就不清 */ }
    }
  }
  // 列表行是 innerHTML 一次性铺出来的，按钮委托在 #jobList 上抓——每行单独绑
  // 会在 refreshRows 重画后丢掉。
  // P177：这里原来把"已经绑过"记在 host.dataset.warmRetry 上，也就是宿主自己带了一个
  // [data-warm-retry] 属性——而下面按同一个属性认按钮。于是**任何一次点击**，从行往上
  // 找 closest 都会命中 #jobList 自己，被判成"点了再试一次"：preventDefault 吞掉默认
  // 动作（勾选框从此勾不上），再拿 jid="1" 去发一条补摘要请求。
  // 守卫换个名字，和它认的那个属性彻底分开。
  function warmRetryBind() {
    const host = $('jobList');
    if (!host || host.dataset.warmRetryBound) return;
    host.dataset.warmRetryBound = '1';
    host.addEventListener('click', function (ev) {
      const w = ev.target && ev.target.closest ? ev.target.closest('[data-warm-why]') : null;
      if (w) {
        ev.preventDefault();
        ev.stopPropagation();
        warmWhyJump(String(w.dataset.warmWhy || ''));
        return;
      }
      const a = ev.target && ev.target.closest ? ev.target.closest('[data-warm-retry]') : null;
      if (!a) return;
      ev.preventDefault();
      ev.stopPropagation();
      warmRetryOne(String(a.dataset.warmRetry || ''));
    });
  }
  async function warmRetryOne(jid) {
    if (!jid || warmRetryBusy) return;
    warmRetryBusy = true;
    try {
      const d = await jpost('/api/lanes/warm-screen', { lane: S.lane, ids: [jid] });
      const warm = (d && d.warm) || {};
      const w = warm[jid];
      const got = w && Object.keys(w).length;
      if (got) {
        const job = (S.jobs || []).filter(function (j) { return String(j.id) === jid; })[0];
        if (job) { Object.keys(w).forEach(function (k) { job[k] = w[k]; }); }
        if (S.warmFail) S.warmFail.delete(jid);
        if (S.warmWhy) delete S.warmWhy[jid];
        // 就这么一条补上了，整屏的"失败几条"要跟着减，不然那条计数永远挂着
        if (S.warmScreen && Number(S.warmScreen.fail_n)) {
          S.warmScreen.n = Number(S.warmScreen.n || 0) + 1;
          S.warmScreen.fail_n = Math.max(0, Number(S.warmScreen.fail_n) - 1);
        }
      } else if (S.warmFail) {
        S.warmFail.add(jid);
        // 服务端判出来的原因照收（这一条为什么补不上），行上直接写出来
        const fr = (d && Array.isArray(d.fail)) ? d.fail : [];
        const one = fr.filter(function (x) { return String((x && x.id) || '') === jid; })[0];
        const why = String((one && one.why) || '');
        if (!S.warmWhy) S.warmWhy = {};
        if (why) S.warmWhy[jid] = why;
      }
      refreshRows([jid]);
      try { warmTickBar(); } catch (e) { /* 状态条不在就不画 */ }
      if (!got) {
        const m = $('listTick');
        const why = warmFailWhy(jid);
        if (m) m.title = '这一条还是补不上' + (why ? ('：' + why) : '：产出目录里没有可读的摘要文件')
          + '，等这一趟真写出摘要再试';
      }
    } catch (e) {
      const m = $('listTick');
      if (m) m.title = '再试一次没成：' + String((e && e.message) || e || '').slice(0, 60);
    } finally {
      warmRetryBusy = false;
    }
  }
  function warmTickBar() {
    const host = $('listTick');
    if (!host || !host.parentNode) return;
    let el = $('warmTick');
    if (!el) {
      el = document.createElement('div');
      el.id = 'warmTick';
      el.style.cssText = 'margin:2px 0 0;font-size:12px;color:var(--fg3)';
      // P167：这一行是"补摘要刚做了什么"的回执（补失败还要染黄），不是诊断账，
      // 所以不进浮层，固定挂在列表正上方一行；listTick 搬走后它不能再跟着 listTick 走。
      const list = $('jobList');
      if (list && list.parentNode) list.parentNode.insertBefore(el, list);
      else host.parentNode.insertBefore(el, host.nextSibling);
    }
    const w = S.warmScreen;
    if (!w || !Number(w.asked)) { el.textContent = ''; el.style.display = 'none'; return; }
    el.style.display = '';
    if (w.err) {
      el.style.color = 'var(--warn)';
      el.textContent = '补摘要没成：' + String(w.err).slice(0, 60);
      return;
    }
    const n = Number(w.n || 0);
    const f = Number(w.fail_n || 0);
    el.style.color = f ? 'var(--warn)' : 'var(--fg3)';
    el.textContent = '补摘要：成功 ' + n + ' / 失败 ' + f
      + '　· ' + (Number(w.ms || 0) < 1 ? '不到 1 毫秒' : Math.round(Number(w.ms || 0)) + ' 毫秒')
      + (f ? '；失败的那几行下面写了「摘要没补上」' : '');
    el.title = '这一屏里摘要为空的那几条插队补了一遍（最多 12 条）；只补这一屏，'
      + '不重算已经有的——重算会把每个文件都读一遍，那才是慢的来源';
  }

  async function warmScreen(lane) {
    if (warmScreenBusy) return;
    const lack = (S.jobs || []).filter(function (j) { return needWarm(j, lane); })
      .map(function (j) { return j.id; }).slice(0, 12);
    if (!lack.length) { S.warmScreen = { n: 0, asked: 0, ms: 0 }; return; }
    warmScreenBusy = true;
    try {
      const d = await jpost('/api/lanes/warm-screen', { lane: lane, ids: lack });
      const warm = (d && d.warm) || {};
      const failIds = (d && Array.isArray(d.fail))
        ? d.fail.map(function (x) { return String((x && x.id) || ''); }).filter(Boolean) : [];
      if (!S.warmFail) S.warmFail = new Set();
      if (!S.warmWhy) S.warmWhy = {};
      failIds.forEach(function (id) { S.warmFail.add(id); });
      // P142：失败原因逐条收进来（服务端给的 why），行上要写出来
      (Array.isArray(d && d.fail) ? d.fail : []).forEach(function (x) {
        const id = String((x && x.id) || '');
        const why = String((x && x.why) || '');
        if (id && why) S.warmWhy[id] = why;
      });
      let n = 0;
      (S.jobs || []).forEach(function (j) {
        const w = warm[j.id];
        if (!w || !Object.keys(w).length) return;
        Object.keys(w).forEach(function (k) { j[k] = w[k]; });
        n += 1;
      });
      S.warmScreen = { n: n, asked: lack.length, ms: Number((d && d.ms) || 0),
                       fail_n: failIds.length };
      // 只更新这几行：不重画整屏（重画会丢滚动位置、也会把正在看的详情拽回去）。
      // 失败的那几行也要重画一遍——它们行上要挂那句「摘要没补上」。
      if (n || failIds.length) refreshRows(Object.keys(warm).concat(failIds));
    } catch (e) {
      S.warmScreen = { n: 0, asked: lack.length, err: String((e && e.message) || e || '') };
    } finally {
      warmScreenBusy = false;
    }
  }

  // P177：以前这里整屏重画来实现"刷新这几行"——一屏 226 行，为了一两条摘要就把整表
  // 重拼重排，人正在看的位置、勾选、刚画出来的那一帧全被推倒（实测第二遍发生在首屏
  // 画好 200 ms 后，页面上能看见列表"闪一下"）。现在只换点名的这几行。
  // 行渲染器由 loadJobs 每次画完留下来——它闭包着当时的支路与那一批状态。
  let rowRenderer = null;
  let rowRendererLane = '';
  function refreshRows(ids) {
    if (!ids || !ids.length) return;
    const box = $('jobList');
    if (!box) return;
    // 画的是别的支路（切了页签）：这份行属于旧屏，退回整屏重画，别把两路的行混一屏。
    if (typeof rowRenderer !== 'function' || rowRendererLane !== S.lane) {
      loadJobs(S.jobs, true);
      return;
    }
    const want = new Set(ids.map((x) => String(x)));
    const kids = Array.prototype.slice.call(box.children)
      .filter((el) => el && el.dataset && el.dataset.jid);
    let touched = 0;
    (S.jobs || []).forEach(function (j) {
      if (!j || !want.has(String(j.id))) return;
      const el = kids.filter((x) => x.dataset.jid === String(j.id))[0];
      if (!el) return;
      const tmp = document.createElement('div');
      tmp.innerHTML = rowRenderer(j);
      if (tmp.firstElementChild) { el.replaceWith(tmp.firstElementChild); touched += 1; }
    });
    if (!touched) return;
    pmark('lanes:listPatch');
    try { renderFailGroups(); } catch (e) { /* 分组画不出来不影响列表 */ }
    try { syncPickUI(); } catch (e) { /* 同上 */ }
  }

  // ── P131：失败原因聚类 ─────────────────────────────
  // 一屏 18 条失败里同一句原因出现十几次是常态——那是同一次上游故障的连带
  // （C1 没跑成 → 后面每一步都缺账）。一条条读等于把同一句话读十几遍，
  // 也看不出"这次到底挂了 13 条还是 4 条"。按原因归并，点一类就把这一类全部勾上。
  function failWhyOf(j) {
    const es = (j && Array.isArray(j.errors)) ? j.errors : [];
    return String((j && (j.error || es[es.length - 1])) || '').trim();
  }

  function renderFailGroups() {
    const bar = $('failGroupBar');
    if (!bar) return;
    const rows = (S.jobs || []).filter((j) => j && j.status === 'error');
    if (!rows.length) { bar.hidden = true; bar.innerHTML = ''; bar._groups = []; return; }
    const map = new Map();
    rows.forEach((j) => {
      // 归并键取前 64 字：原因尾部常带"（xxx 没跑成）"这类括注，整句相等就归一类，
      // 不看尾部也能归——真不同的话前 64 字早就分开了。
      const why = failWhyOf(j) || '原因未回传';
      const key = why.slice(0, 64);
      const it = map.get(key) || { why: key, n: 0, ids: [] };
      it.n += 1;
      it.ids.push(String(j.id));
      map.set(key, it);
    });
    const groups = Array.from(map.values()).sort((a, b) => b.n - a.n || 0);
    const top = groups.slice(0, 5);
    const restN = groups.slice(5).reduce((s, g) => s + g.n, 0);
    bar.innerHTML = '<span class="fg-lead">这一屏 ' + rows.length + ' 条失败，'
      + '按原因分 ' + groups.length + ' 类（点原因就勾上这一类）：</span>'
      + top.map((g, i) => '<span class="fgwrap">'
        + '<button type="button" class="fgchip" data-fg="' + i + '"'
        + ' title="' + esc(g.ids.join(' / ')) + '">' + esc(g.why) + ' ×' + g.n + '</button>'
        // P132：勾上之后还要人再跑一趟批次面板——这一格把最后一步也接上。
        + '<button type="button" class="fgrun" data-fgr="' + i + '"'
        + ' title="对这一类 ' + g.n + ' 条逐条续跑（复用原产出目录，已完成的不重跑）">↻ 续跑</button>'
        + '</span>').join('')
      + (restN ? '<span class="fg-lead">另外 ' + restN + ' 条零散原因</span>' : '');
    bar._groups = top;
    bar.hidden = false;
    bar.querySelectorAll('.fgchip').forEach((el) => {
      el.addEventListener('click', () => {
        const g = (bar._groups || [])[Number(el.dataset.fg) || 0];
        if (!g) return;
        const set = pickSet();
        g.ids.forEach((id) => set.add(id));
        // 勾上要能在行上看见：直接翻 checkbox，不重画列表（重画会丢滚动位置）。
        const box = $('jobList');
        if (box) {
          g.ids.forEach((id) => {
            const cb = box.querySelector('input[data-pick="' + id + '"]');
            if (cb) cb.checked = true;
          });
        }
        syncPickUI();
        jobNote('已勾上这一类的 ' + g.n + ' 条（要直接跑，点旁边的「↻ 续跑」）', 'ok');
      });
    });
    // P132：这一类直接续跑。逐个 POST /api/job/<id>/restart——服务端按 job.config
    // 复用原产出目录、已完成的步骤跳过，跟批次面板那颗「续跑」同一条路；
    // 入口从"这一批"换成"这一类"，因为同类失败常常分散在好几批里。
    bar.querySelectorAll('.fgrun').forEach((el) => {
      el.addEventListener('click', (ev) => {
        ev.stopPropagation();
        const g = (bar._groups || [])[Number(el.dataset.fgr) || 0];
        if (!g) return;
        resumeFew(g.ids, g.why, el);
      });
    });
  }
  // P132：「续跑这一类」。逐条 POST 续跑——服务端按 job.config 复用原产出目录、
  // 已完成的不重跑（与批次面板的 retryBatch 同一条服务端道路）。
  //
  // P133 按支路分流：restart 只放主线任务，支路一律被 lane_scope 挡下，于是给
  // codev 开了 `/codev/rerun`。P134 把那条口子铺到了全部支路，前端从此只有两条路：
  // 主线（drama/未知）走 `/restart`，支路（codev/talk/reverse/cut）走 `/rerun`。
  // 支路那条口子自己会判材料（剪辑表 / 口播稿 / 参考片 / 源片+剪辑单），
  // 缺了回一句说得清的话，所以点之前不再需要猜"这条路通不通"。
  async function resumeFew(ids, why, btn) {
    if (!ids || !ids.length) return;
    const old = btn ? btn.textContent : '';
    if (btn) { btn.disabled = true; btn.textContent = '续跑中…'; }
    const laneOf = new Map();
    (S.jobs || []).forEach((j) => { if (j && j.id) laneOf.set(String(j.id), String(j.lane || '')); });
    let okN = 0, badN = 0, laneN = 0, lastWhy = '';
    for (let i = 0; i < ids.length; i++) {
      jobNote('续跑这一类：' + (i + 1) + '/' + ids.length + '…', null);
      const _lane = laneOf.get(String(ids[i])) || '';
      const _branch = !!_lane && _lane !== 'drama';
      const _tail = _branch ? '/rerun' : '/restart';
      let done = false;
      for (let k = 0; k < 15 && !done; k++) {
        let msg = '';
        try {
          const r = await fetch(API + '/api/job/' + encodeURIComponent(ids[i]) + _tail,
            _branch ? { method: 'POST', headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ by: 'fail-group' }) }
                    : { method: 'POST' });
          const d = await r.json().catch(() => null);
          if (r.ok) { done = true; okN += 1; break; }
          msg = (d && d.error) || ('HTTP ' + r.status);
        } catch (e) { msg = e.message || '网络错误'; }
        // 支路任务：这条路本来就不通，别退避、别重试，直接记一笔。
        if (/支路任务/.test(msg)) { laneN += 1; lastWhy = msg; done = true; break; }
        // 刚停完就点续跑：服务端会回「旧工作线程仍在运行」，那是守卫生效，等 1s 再点。
        if (/旧工作线程|占用|还在跑/.test(msg) && k < 14) { await sleep(1000); continue; }
        lastWhy = msg;
        break;
      }
      // 支路任务那条已经在上面记进 laneN 并 done=true，不会落到这里
      if (!done) badN += 1;
    }
    if (btn) { btn.disabled = false; btn.textContent = old; }
    const head = String(why || '').slice(0, 24);
    const parts = ['这一类「' + head + '…」'];
    if (okN) parts.push('续跑 ' + okN + ' 条');
    if (laneN) parts.push(laneN + ' 条是别的支路任务（列表里续不了，回它自己的表单重跑）');
    if (badN) parts.push(badN + ' 条没起来' + (lastWhy ? '（' + String(lastWhy).slice(0, 60) + '）' : ''));
    jobNote(parts.join(' · '), !badN && !laneN);
    setTimeout(() => { loadJobs(); refreshBatches(); }, 900);
  }

  // P131：把「等目标出现再滚过去、滚完闪一下」提出来。
  // 原来这段逻辑只给"覆盖"那一项用，批次面板的失败行也想跳同一个地方；
  // 复制一遍等于两份"等 8 秒 / 滚到 -80 / 闪 1.4 秒"要各自维护。
  function scrollToWhenReady(finder, ms) {
    const started = Date.now();
    const step = () => {
      let el = null;
      try { el = finder(); } catch (e) { el = null; }
      if (el) {
        const top = el.getBoundingClientRect().top + window.scrollY - 80;
        window.scrollTo({ top: Math.max(0, top) });
        el.style.transition = 'box-shadow .35s';
        el.style.boxShadow = '0 0 0 2px var(--warn)';
        setTimeout(() => { el.style.boxShadow = ''; }, 1400);
        return;
      }
      if (Date.now() - started < (ms || 8000)) setTimeout(step, 200);
    };
    step();
  }

  // P133：列表行那颗「⟲ SSIM」点开之后要落到哪儿——并排画质那一行。
  // 找法跟 probFinder 同一套：支路不同、块的位置也不同，认文本比记 id 稳。
  function prevCmpFinder() {
    const rows = Array.prototype.slice.call(document.querySelectorAll('.meta-row'));
    const hit = rows.filter((el) => /并排画质/.test(el.textContent || ''))[0];
    return hit ? (hit.parentElement || hit) : null;
  }

  // 详情页里"这条片子的问题"那一块。取第一个标题含"问题"的 qc 块——
  // 支路不同，这块的位置和 id 都不同，用标题找比记 id 稳。
  function probFinder() {
    const hs = Array.prototype.slice.call(document.querySelectorAll('.qc-h'));
    const hit = hs.filter((el) => /问题/.test(el.textContent || ''))[0];
    // P131 兜底：「这条片子的问题」这块要片子落了报告、报告里有 problems 才画。
    // error 的任务常常连报告都没写，于是点开一个失败行、页面上根本没有那个块——
    // 原来就一帧不滚，人站在列表上等，以为点了没反应。退到详情第一块（🧾 这条片子），
    // 至少把人送到该看的地方。
    const h = hit || hs[0];
    if (!h) return null;
    return h.closest ? (h.closest('.qc') || h) : h;
  }

  // P145：点了「点这里重对一次」之后，页面只换了那几个数字——不凑近看根本不知道
  // 到底有没有生效，还以为是没点着。这里给一句会自己走开的回话：说清"重对了、
  // 这一档扫了多少目录、多少毫秒"，三秒后收起，不占着那一行。
  let jobNoteAutoT = null;
  // P149：钉住只有一档不够。钉住管的是"这次别走"，而人真正想留的常常是"这一屏我先去别处
  // 看看，回来还要它在"。所以补第二档：留到这屏（切支路才清）。存在这个变量里。
  let noteKeep = null;
  // P150：第三档——留到"我不要"为止。前两档都活在这一次进页面里，刷新就没了；
  // 而有些话是"这个我这两天一直在盯"，刷新一次就得重新走一遍太蠢。这一档写进本地存储，
  // 回来还在，尾巴写明"刷新回来也还在"，同样带一颗「不用留了」。
  let noteKeepHard = null;
  const NOTE_KEEP_KEY = 'lanes.notekeep';
  // P151：留屏那句话得说清"什么时候留的"。只写"刷新回来也还在"，第二天打开时
  // 人根本判断不出这是刚才留的还是三天前留的，看着就是一句不知来处的旧话。
  const ltPad2 = function (n) { return ('0' + Number(n)).slice(-2); };
  function ltNowStr() {
    const d = new Date();
    return d.getFullYear() + '-' + ltPad2(d.getMonth() + 1) + '-' + ltPad2(d.getDate())
      + ' ' + ltPad2(d.getHours()) + ':' + ltPad2(d.getMinutes()) + ':' + ltPad2(d.getSeconds());
  }
  function ltKeepWhen(iso) {
    const t = String(iso || '').replace(' ', 'T');
    if (!t) return '';
    const d = new Date(t);
    if (isNaN(d.getTime())) return '';
    const hm = ltPad2(d.getHours()) + ':' + ltPad2(d.getMinutes());
    const now = new Date();
    if (d.toDateString() === now.toDateString()) return '今天 ' + hm;
    const y = new Date(now.getTime() - 86400000);
    if (d.toDateString() === y.toDateString()) return '昨天 ' + hm;
    // P152：再细一档。「12-28 09:05」跨月之后看着像去年，而三天以内的人其实想问的是
    // 「两天前还是三天前」。所以三天内说成「N 天前 HH:MM」，再久才退回日期。
    const day0 = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    const dd0 = new Date(d.getFullYear(), d.getMonth(), d.getDate());
    const days = Math.round((day0.getTime() - dd0.getTime()) / 86400000);
    if (days > 0 && days <= 3) return days + ' 天前 ' + hm;
    // P153：四到七天说成「上周三 / 本周三」。这个区间的人脑子里存的是"上周三那次"
    // 而不是"12-24"，而月日在跨月时最容易和别的日期看串。
    // P154：再往上一档到两周。8 到 14 天退回「12-18」同样不好认，而"上上周五"是人
    // 真会这么说的说法；周差按自然周算（本周/上周/上上周），超过两周才退回月日。
    if (days > 3 && days <= 14) {
      const w = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'][d.getDay()];
      const thisMon = new Date(day0.getFullYear(), day0.getMonth(),
        day0.getDate() - ((day0.getDay() + 6) % 7));
      const thatMon = new Date(dd0.getFullYear(), dd0.getMonth(),
        dd0.getDate() - ((dd0.getDay() + 6) % 7));
      const weeks = Math.round((thisMon.getTime() - thatMon.getTime()) / (7 * 86400000));
      const pre = weeks <= 0 ? '本' : (weeks === 1 ? '上' : '上上');
      return pre + w + ' ' + hm;
    }
    return ltPad2(d.getMonth() + 1) + '-' + ltPad2(d.getDate()) + ' ' + hm;
  }
  // 切支路回话里"刚才在 codev"补一个钟点：连切两三次的时候，光有支路名对不上是哪一次。
  function ltClockTxt() {
    const d = new Date();
    return ltPad2(d.getHours()) + ':' + ltPad2(d.getMinutes());
  }
  // P152：光有钟点还是看不出"隔了多久"——「07:10 切的」和「两小时前切的」是两回事，
  // 尤其人在几支护路之间来回绕的时候，时间感最先丢。所以再补一句在上一屏待了多久。
  // P153：这里原先是 0，于是"进页面后第一次切支路"算的是 now 减 1970 年，
  // 实读会说出「在那儿待了 20817 天 2 小时」。初值改成进页面的时刻。
  let ltLaneSinceMs = Date.now();
  function ltDwellTxt(ms) {
    const n = Number(ms);
    if (!(n > 0)) return '';
    // P154：一天以上不再说「N 天 M 小时」。那种时长几乎都不是"在这一屏待了一整夜"，
    // 而是页面开着人走开了——说成"待了 1 天 2 小时"像是量错了。改由 ltDwellStaleTxt
    // 说明"这屏从什么时候开到现在"，时长不参与。
    if (n >= 86400000) return '';
    const min = Math.floor(n / 60000);
    if (min < 1) return '不到 1 分钟';
    if (min < 60) return min + ' 分钟';
    const h = Math.floor(min / 60), m = min % 60;
    return h + ' 小时' + (m ? ' ' + m + ' 分' : '');
  }
  // P154：页面开了一夜（跨天）之后切支路，"待了多久"这个词本身就不成立。
  // 这时把那句话换成一句说明：这屏是几点开的，时长不算数——比给一个假时长诚实。
  function ltDwellStaleTxt(ms) {
    const n = Number(ms);
    if (!(n >= 86400000)) return '';
    const since = ltLaneSinceMs;
    if (!(since > 0)) return '';
    const d = new Date(since);
    const at = ltPad2(d.getMonth() + 1) + '-' + ltPad2(d.getDate())
      + ' ' + ltPad2(d.getHours()) + ':' + ltPad2(d.getMinutes());
    const day = Math.floor(n / 86400000);
    return '这屏是 ' + at + ' 开的（' + day + ' 天前），时长不算数';
  }
  // P153：一天里在同一批支路上来回切，人很快就不记得"这是第几趟了"——
  // 第 2 趟和第 9 趟对同一条账的注意力是不一样的。所以按日历日计数，切一次加一。
  const LANE_TRIPS_KEY = 'lanes.lanetrips';
  // P155：计数与措辞分开。ltTripTxt 仍按老样子给一句「今天头一趟 / 第 N 趟」，
  // ltTodayTxt 则把趟数与「今天累计待了多久」合成一句（两者本来就在说同一天）。
  function ltTripCount(lane) {
    const k = String(lane || '');
    if (!k) return 0;
    const day = ltNowStr().slice(0, 10);
    let o = null;
    try { o = JSON.parse(localStorage.getItem(LANE_TRIPS_KEY) || 'null'); } catch (e) { o = null; }
    if (!o || typeof o !== 'object' || String(o.d || '') !== day) o = { d: day, c: {} };
    if (!o.c || typeof o.c !== 'object') o.c = {};
    const n = (Number(o.c[k]) || 0) + 1;
    o.c[k] = n;
    try { localStorage.setItem(LANE_TRIPS_KEY, JSON.stringify(o)); } catch (e) { /* 存不了就只报这一趟 */ }
    return n;
  }
  function ltTripTxt(lane) {
    const n = ltTripCount(lane);
    if (!n) return '';
    return (n === 1) ? '今天头一趟来这一路' : ('今天第 ' + n + ' 趟来这一路');
  }
  // P154：趟数只说"来回了几趟"，说不出"在这一路上花了多少时间"。
  // 一天里在图形口播上泡了两个钟头、在代码视频上只待了五分钟，这两件事对人的判断不同，
  // 所以按日历日 + 支路累计停留时长：切走时把这一段加进去，切来时把累计读出来说一句。
  const LANE_TOTAL_KEY = 'lanes.lanetotal';
  function ltLaneTotalRead(lane) {
    const k = String(lane || '');
    if (!k) return 0;
    const day = ltNowStr().slice(0, 10);
    let o = null;
    try { o = JSON.parse(localStorage.getItem(LANE_TOTAL_KEY) || 'null'); } catch (e) { o = null; }
    if (!o || typeof o !== 'object' || String(o.d || '') !== day) return 0;
    return Number((o.c || {})[k]) || 0;
  }
  function ltLaneTotalAdd(lane, ms) {
    const k = String(lane || '');
    const n = Number(ms);
    if (!k || !(n > 0)) return 0;
    const day = ltNowStr().slice(0, 10);
    let o = null;
    try { o = JSON.parse(localStorage.getItem(LANE_TOTAL_KEY) || 'null'); } catch (e) { o = null; }
    if (!o || typeof o !== 'object' || String(o.d || '') !== day) o = { d: day, c: {} };
    if (!o.c || typeof o.c !== 'object') o.c = {};
    // 一段里最长只记 12 小时：页面开着人走开的那一夜不该算进"今天在这一路花了多久"。
    const add = Math.min(n, 12 * 3600000);
    o.c[k] = (Number(o.c[k]) || 0) + add;
    try { localStorage.setItem(LANE_TOTAL_KEY, JSON.stringify(o)); } catch (e) { /* 存不了就只报这一段 */ }
    return o.c[k];
  }
  function ltLaneTotalTxt(lane) {
    const ms = ltLaneTotalRead(lane);
    if (!(ms >= 60000)) return '';
    const min = Math.round(ms / 60000);
    if (min < 60) return '今天在这一路累计待了 ' + min + ' 分钟';
    const h = Math.floor(min / 60), m = min % 60;
    return '今天在这一路累计待了 ' + h + ' 小时' + (m ? ' ' + m + ' 分' : '');
  }
  // P155：把「今天第几趟」与「今天累计待了多久」合成一句。
  // 原先两句分开挂：「今天第 3 趟来这一路　·　今天在这一路累计待了 2 分钟」——
  // 同一件事说了两遍"今天"。合成后是「今天来这一路第 3 趟，累计 2 分钟」，
  // 头一趟说「今天来这一路头一趟，累计 2 分钟」。累计不到一分钟时只报趟数。
  // P156：趟数与总时长都说不出"最长的那一趟有多长"。在口播上泡三趟各 20 分钟，
  // 和泡一趟 55 分钟，总时长差不多，可人要判断"这一路哪段最耗神"看的正是最长那一趟。
  // 按日历日 + 支路记最大值；超过 12 小时的那一段不记（页面开着人走开，不是"待了一趟"）。
  const LANE_LONG_KEY = 'lanes.lanelong';
  // P157：按支路记"上一次进这一路是什么时候"。"第 3 趟"配合"上一次是 19:12"才看得出节奏。
  const LANE_LAST_KEY = 'lanes.lanelast';
  function ltLaneLastRead(lane) {
    const k = String(lane || '');
    if (!k) return 0;
    let o = null;
    try { o = JSON.parse(localStorage.getItem(LANE_LAST_KEY) || 'null'); } catch (e) { o = null; }
    if (!o || typeof o !== 'object') return 0;
    return Number((o.c || {})[k]) || 0;
  }
  function ltLaneLastWrite(lane) {
    const k = String(lane || '');
    if (!k) return 0;
    const now = Date.now();
    let o = null;
    try { o = JSON.parse(localStorage.getItem(LANE_LAST_KEY) || 'null'); } catch (e) { o = null; }
    if (!o || typeof o !== 'object') o = { c: {} };
    if (!o.c || typeof o.c !== 'object') o.c = {};
    o.c[k] = now;
    try { localStorage.setItem(LANE_LAST_KEY, JSON.stringify(o)); } catch (e) { /* 存不了就只少这一句 */ }
    return now;
  }
  // 说成人话：今天 19:12 / 昨天 19:12 / 12-28 19:12；一分钟以内的不说（那是同一趟里点了一下）。
  function ltLastTxt(ms) {
    const n = Number(ms);
    if (!(n > 0)) return '';
    const now = Date.now();
    if (now - n < 60000) return '';
    const d = new Date(n);
    const day = d.getFullYear() + '-' + ltPad2(d.getMonth() + 1) + '-' + ltPad2(d.getDate());
    const hm = ltPad2(d.getHours()) + ':' + ltPad2(d.getMinutes());
    const today = ltNowStr().slice(0, 10);
    if (day === today) return hm;
    const diff = Math.round((new Date(today + 'T00:00:00').getTime()
      - new Date(day + 'T00:00:00').getTime()) / 86400000);
    if (diff === 1) return '昨天 ' + hm;
    return ltPad2(d.getMonth() + 1) + '-' + ltPad2(d.getDate()) + ' ' + hm;
  }
  function ltLaneLongRead(lane) {
    const k = String(lane || '');
    if (!k) return 0;
    const day = ltNowStr().slice(0, 10);
    let o = null;
    try { o = JSON.parse(localStorage.getItem(LANE_LONG_KEY) || 'null'); } catch (e) { o = null; }
    if (!o || typeof o !== 'object' || String(o.d || '') !== day) return 0;
    return Number((o.c || {})[k]) || 0;
  }
  function ltLaneLongAdd(lane, ms) {
    const k = String(lane || '');
    const n = Number(ms);
    if (!k || !(n > 0)) return 0;
    if (n > 12 * 3600000) return ltLaneLongRead(k);
    const day = ltNowStr().slice(0, 10);
    let o = null;
    try { o = JSON.parse(localStorage.getItem(LANE_LONG_KEY) || 'null'); } catch (e) { o = null; }
    if (!o || typeof o !== 'object' || String(o.d || '') !== day) o = { d: day, c: {} };
    if (!o.c || typeof o.c !== 'object') o.c = {};
    const old = Number(o.c[k]) || 0;
    if (n > old) {
      o.c[k] = n;
      try { localStorage.setItem(LANE_LONG_KEY, JSON.stringify(o)); } catch (e) { /* 存不了就只报这一段 */ }
      return n;
    }
    return old;
  }
  function ltTodayTxt(lane, prevMs) {
    const k = String(lane || '');
    if (!k) return '';
    const n = ltTripCount(k);
    const total = ltLaneTotalTxt(k);
    const tot = total ? total.replace(/^今天在这一路累计待了 /, '累计 ') : '';
    const trip = (n === 1) ? '今天来这一路头一趟' : ('今天来这一路第 ' + n + ' 趟');
    // P156：尾巴再补"最久的一趟多长"。不到一分钟的不说——那种"一趟"只是来回点了一下。
    const longMs = ltLaneLongRead(k);
    const longTxt = (longMs >= 60000 && typeof ltDwellTxt === 'function') ? ltDwellTxt(longMs) : '';
    // P157：再补"上一次是几点"。趟数只说第几趟，说不出上一趟隔了多久——
    // 今天连着来三趟，和上午一趟、下午一趟、晚上一趟，趟数一样但事不一样。
    const lastTxt = (typeof ltLastTxt === 'function') ? ltLastTxt(prevMs) : '';
    const body = tot ? (trip + '，' + tot) : trip;
    return body
      + (longTxt ? '，最久一趟 ' + longTxt : '')
      + (lastTxt ? '，上一次是 ' + lastTxt : '');
  }
  function noteKeepSave(o) {
    noteKeepHard = o || null;
    try {
      if (o) localStorage.setItem(NOTE_KEEP_KEY, JSON.stringify(o));
      else localStorage.removeItem(NOTE_KEEP_KEY);
    } catch (e) { /* 私窗口存不了：这次还在，下次就没了 */ }
    return noteKeepHard;
  }
  function noteKeepClear() {
    noteKeepSave(null);
    jobNote('');
    return '';
  }
  // 进页面时把上次留的那条接回来。写清"上次留的：刷新回来也还在"——否则人一打开就看见
  // 一句不知来处的旧话，会以为是页面出了错。
  function bootNoteKeep() {
    let o = null;
    try {
      const raw = localStorage.getItem(NOTE_KEEP_KEY);
      if (raw) o = JSON.parse(raw);
    } catch (e) { o = null; }
    if (!o || !o.text) { noteKeepHard = null; return ''; }
    noteKeepHard = { text: String(o.text), kind: String(o.kind || ''), at: String(o.at || '') };
    // P151：把"什么时候留的"写进去——隔天打开时说成「昨天 18:20 留的」，
    // 人才知道这句话有多旧；只写"刷新回来也还在"，第二天看见只会以为是页面出错。
    const when = ltKeepWhen(noteKeepHard.at);
    jobNote(noteKeepHard.text + '　（上次留的：'
      + (when ? when + ' 留的，' : '') + '刷新回来也还在）', noteKeepHard.kind, {
      label: '不用留了',
      run: noteKeepClear
    });
    return noteKeepHard.text;
  }
  function jobNoteAuto(text, kind, ms) {
    if (!text) { jobNote(''); return; }
    // P146：3 秒够看清结论，不够看清"这次扫了多少目录、多少毫秒"这种细节——人想再看
    // 一眼时，那句话正在自己往下沉。给一只手：3 秒内点「还想再看一遍」就钉住不走，
    // 钉住之后不再挂这只手（否则又是一颗永远点不完的链接）。
    // P147：钉住要给人一个回执。"点了手之后到手消失"只是"手消失"，人分不清是钉住了
    // 还是页面出了错——末尾补三个字，钉住这件事有回音。
    // P147：鼠标停在回话上就暂缓收起。凑近读的时候这句话不该在眼皮底下消失；
    // 移开再从整段时长重新计（不是接着剩下的零点几秒往下走）。
    const wait = Math.max(500, Number(ms) || 3000);
    const clearT = function () {
      if (jobNoteAutoT) { clearTimeout(jobNoteAutoT); jobNoteAutoT = null; }
    };
    // P148：悬停暂缓这件事上一批做了，但页面上没有任何迹象——人只会觉得"它怎么还没走"，
    // 或者反过来"我是不是点坏了"。鼠标停上去时在句尾补一句看得见的灰字，挪开就撤。
    const hoverTip = function (on) {
      const e5 = $('jobNote');
      // 节点上没有 querySelector / appendChild 的宿主（单测的假节点就是这种）直接跳过：
      // 这只是句提示，缺了不该把"点手钉住"这条主路一起带走。
      if (!e5 || typeof e5.querySelector !== 'function' || typeof e5.appendChild !== 'function') return;
      const old = e5.querySelector('.note-hover-tip');
      if (!on) { if (old && typeof old.remove === 'function') old.remove(); return; }
      if (old) return;
      if (typeof document === 'undefined' || typeof document.createElement !== 'function') return;
      const s = document.createElement('span');
      s.className = 'note-hover-tip';
      s.style.color = 'var(--fg4)';
      s.style.fontSize = '12px';
      s.textContent = '　（鼠标停在这儿它就等着，挪开再从头数）';
      e5.appendChild(s);
    };
    const arm = function () {
      clearT();
      jobNoteAutoT = setTimeout(function () {
        jobNoteAutoT = null;
        jobNote('');
        const e3 = $('jobNote');
        if (e3) delete e3.dataset.auto;
      }, wait);
    };
    // P148：钉住原来是单向的——看着它不再走了，想让它走却没有口子。补一颗「取消钉住」：
    // 点了就回到那句原文，重新开始三秒倒计时。
    const unpin = function () {
      jobNote(text, kind);
      const e4 = $('jobNote');
      if (e4) {
        e4.dataset.auto = '1';
        e4.onmouseenter = function () { clearT(); hoverTip(true); };
        e4.onmouseleave = function () { hoverTip(false); if (e4.dataset.auto === '1') arm(); };
      }
      arm();
    };
    // P149：第二档——留到离开这屏。切支路、切回来都还在（switchLane 里认这个变量）；
    // 它自己带一颗「不用留了」，留久了也不会变成清不掉的东西。
    const dropKeep = function () { noteKeep = null; jobNote(''); };
    const keep = function () {
      noteKeep = { text: text, kind: kind };
      noteKeepHard = null;
      jobNote(text + '　留着了：切到别的支路也还在', kind, { label: '不用留了', run: dropKeep });
    };
    // P150：第三档，写进本地存储的那一档。
    const keepHard = function () {
      noteKeep = null;
      // P151：存的时候带上时刻，接回来才说得出"什么时候留的"。
      noteKeepSave({ text: text, kind: kind, at: ltNowStr() });
      jobNote(text + '　留住了：刷新回来也还在', kind, { label: '不用留了', run: noteKeepClear });
    };
    const pin = function () {
      clearT();
      const e2 = $('jobNote');
      if (e2) delete e2.dataset.auto;
      hoverTip(false);
      jobNote(text + '　已钉住', kind, [
        { label: '取消钉住', run: unpin },
        { label: '留到离开这屏', run: keep },
        { label: '留到我不要', run: keepHard }
      ]);
    };
    jobNote(text, kind, { label: '还想再看一遍', run: pin });
    const el = $('jobNote');
    if (el) {
      el.dataset.auto = '1';
      el.onmouseenter = function () { clearT(); hoverTip(true); };
      el.onmouseleave = function () { hoverTip(false); if (el.dataset.auto === '1') arm(); };
    }
    arm();
  }

  // ── 列表的删与选（P122）────────────────────────────
  const DEL_ARM_MS = 3000;

  function jobNote(text, kind, act) {
    const el = $('jobNote');
    if (!el) return;
    if (!text) { el.hidden = true; el.textContent = ''; el.className = 'hint'; return; }
    el.hidden = false;
    el.className = 'hint' + (kind ? ' ' + kind : '');
    el.textContent = text;
    // P138：一句话后面偶尔还需要一只手——比如"要换音色就改上面那一格"，
    // 光写文字人得自己在页面另一头找那一格。挂颗链接，点它才滚过去（不自动抢视线：
    // 人刚看完成片，页面被拽走比找不到链接更难受）。
    // P149：一只手不够用了（钉住之后既要"取消"又要"留到这屏"），act 允许传数组。
    const acts = Array.isArray(act)
      ? act.filter(function (x) { return x && x.label && typeof x.run === 'function'; })
      : ((act && act.label && typeof act.run === 'function') ? [act] : []);
    acts.forEach(function (one) {
      const sp = document.createElement('span');
      sp.textContent = '　';
      const a = document.createElement('a');
      a.href = 'javascript:void(0)';
      a.className = 'pv-seek';
      a.textContent = String(one.label);
      a.onclick = function (ev) {
        try { ev.preventDefault(); } catch (e2) { /* 无所谓 */ }
        one.run();
      };
      el.appendChild(sp);
      el.appendChild(a);
    });
  }

  function pickSet() {
    if (!S.pick) S.pick = new Set();
    return S.pick;
  }

  // 选中数写回工具条。按钮的 disabled 与文案只在这里改，避免两处各写一遍，
  // 出现"看着能点、点了没反应"。
  function syncPickUI() {
    const n = pickSet().size;
    const hint = $('jobSelHint');
    // P161：没勾任何行时，这一格原来整条空着——白占一行。改成报一句这一屏的体检情况：
    // 226 条里哪 3 条体检没过，人不点开每一条是看不出来的，而这一格正好闲着。
    const shown0 = (typeof filterJobs === 'function') ? filterJobs(S.jobs, S.q) : [];
    const mb = shown0.filter(function (j) { return j && j.media_bad; }).length;
    if (hint) {
      // P168：这句原来写全了「这一屏 226 条里 3 条体检没过（搜「体检:没过」只看它们）」，
      // 三十来个字把工具条从一行撑成两行，多出来的那一行正好压在列表第一行头上。
      // 现在只报一个数，整句可点：点一下就等于把那句搜索填进框里 —— 比让人照着抄更省事。
      hint.textContent = n ? ('选中 ' + n + ' 条')
        : (mb ? ('体检没过 ' + mb) : '');
      const canJump = !n && !!mb;
      // 假 DOM（单测喂的那种）里 classList 可能只是个普通对象，不能直接 .toggle
      const _cl = hint.classList;
      if (_cl && typeof _cl.toggle === 'function') {
        _cl.toggle('q-jump', canJump);
      } else if (typeof hint.className === 'string') {
        hint.className = (canJump ? (hint.className + ' q-jump')
          : hint.className.replace(/\bq-jump\b/g, '')).replace(/\s+/g, ' ').trim();
      }
      hint.title = canJump
        ? ('这一屏 ' + shown0.length + ' 条里有 ' + mb + ' 条的体检账挂着问题；点这里就只留它们')
        : (mb ? '体检账里挂着问题的那些条' : '');
      hint.onclick = canJump ? function () { setQ('体检:没过'); return false; } : null;
    }
    // P156（顺带）：那颗「全选筛出的」勾满之后要是自己变成「取消全选」。
    // 原来它永远是同一句，勾满了也还写「全选筛出的」——人会以为第一下没生效，
    // 再点一下（正好是取消）就全撤了，还以为勾上了。按钮上带数，勾满就翻面。
    const allBtn = $('jobSelAll');
    if (allBtn) {
      const shown = (typeof filterJobs === 'function') ? filterJobs(S.jobs, S.q) : [];
      const set = pickSet();
      const nOn = shown.filter((j) => set.has(String(j.id))).length;
      const done = shown.length > 0 && nOn >= shown.length;
      if (done) {
        allBtn.textContent = '取消全选 ' + shown.length + ' 条';
        allBtn.title = '筛出的这 ' + shown.length + ' 条已经全勾上了；再点一下都取消';
        if (allBtn.classList) allBtn.classList.add('on');
      } else {
        allBtn.textContent = shown.length ? ('全选筛出的 ' + shown.length + ' 条') : '全选筛出的';
        allBtn.title = shown.length
          ? ('把筛出来的 ' + shown.length + ' 条都勾上（只作用于筛出的行）')
          : '这一路还没有可勾的行';
        if (allBtn.classList) allBtn.classList.remove('on');
      }
      allBtn.disabled = !shown.length;
    }
    const btn = $('jobDelSel');
    if (btn) {
      // 按钮上得带数字：光写"删除选中"，人看不出会删多少条，点下去才数就晚了。
      // 勾选被撤空时要把"确认删 N 条"这颗红键退回常态——否则零选中还挂着一颗
      // 「确认删 2 条」，看着像随时能删掉两条已经不打算删的东西。
      if (n === 0 && btn.classList.contains('arm')) {
        btn.classList.remove('arm');
        btn.textContent = '删除选中';
      } else if (!btn.classList.contains('arm')) {
        btn.textContent = n ? ('删除选中 ' + n + ' 条') : '删除选中';
      }
      btn.disabled = n === 0;
    }
  }

  // 单条删除。两段式：第一下只是举手（键变红、字变「确认删」），3 秒内再点才真发。
  // 理由：整卡点击就是打开详情，删除键贴在手边，误触一次就少一条记录；而原生 confirm
  // 在无头 Chromium 里会把渲染器卡死（P48 踩过），不能用。
  function delOne(jid, btn) {
    const id = String(jid || '');
    if (!id || !btn) return;
    if (!btn.classList.contains('arm')) {
      btn.classList.add('arm');
      btn.textContent = '确认删';
      btn.title = '再点一次就删掉（3 秒内有效）';
      clearTimeout(btn._armT);
      btn._armT = setTimeout(() => {
        btn.classList.remove('arm');
        btn.textContent = '✕';
        btn.title = '删掉这条任务（只删任务库里的记录，盘上的产物不动）';
      }, DEL_ARM_MS);
      return;
    }
    clearTimeout(btn._armT);
    btn.disabled = true;
    btn.textContent = '删…';
    jdel('/api/job/' + encodeURIComponent(id)).then((res) => {
      jobNote(delLine(res), 'ok');
      pickSet().delete(id);
      // 删的正是当前打开的那条：详情留着只会是一屏「任务不存在」。运行中的那条没真删
      // （只改成已取消、记录还在），详情还有内容可看，所以按 action 区分。
      if (String(S.jid || '') === id && res.action !== 'cancelled') {
        S.jid = '';
        clearTimeout(S.timer);
        close();
      }
      // 重拉一遍，不用手里的旧 S.jobs：那条已经不在库里了，照旧数据画会把它画回来，
      // 于是「删了 1 条」和「那一行还在」同屏出现（P122 真机第一趟就是这么露的）。
      return loadJobs();
    }).catch((e) => {
      jobNote('没删成：' + (e.message || e), 'err');
      btn.disabled = false;
      btn.classList.remove('arm');
      btn.textContent = '✕';
    });
  }

  // 批量删除。先预览（只改按钮与提示，不发请求），再点才发。
  // 预览里就把"几条在跑"点出来 —— 在跑的那几条不会真删，只改成已取消留记录；
  // 不说清的话人会以为"我删了 5 条怎么还剩 2 条"。
  let delArm = null;
  function resetDelSel() {
    delArm = null;
    const btn = $('jobDelSel');
    if (btn) btn.classList.remove('arm');
    syncPickUI();
  }
  function delSel() {
    const btn = $('jobDelSel');
    if (!btn) return;
    const sum = pickSummary(S.jobs, pickSet());
    if (!sum.n) {
      jobNote(sum.missing
        ? ('选中的 ' + sum.missing + ' 条在列表里已经找不到了，先刷新一下')
        : '还没勾任何一条：左边的方框勾上，或用「全选筛出的」', 'err');
      return;
    }
    const key = sum.ids.join(',');
    const now = Date.now();
    if (!delArm || now > delArm.until || delArm.key !== key) {
      clearTimeout(delArm && delArm.t);
      delArm = { key: key, ids: sum.ids.slice(), until: now + DEL_ARM_MS };
      btn.textContent = '确认删 ' + sum.n + ' 条';
      btn.classList.add('arm');
      jobNote('要删 ' + sum.n + ' 条'
        + (sum.running ? ('，其中 ' + sum.running + ' 条还在跑（会先停下来，记录留着、状态改成已取消）') : '')
        + (sum.missing ? ('；另有 ' + sum.missing + ' 条已经不在列表里') : '')
        + '。再点一次这颗键就删，' + Math.round(DEL_ARM_MS / 1000)
        + ' 秒内有效；删的是任务库里的记录，盘上的产物不动。');
      delArm.t = setTimeout(resetDelSel, DEL_ARM_MS);
      return;
    }
    const ids = delArm.ids.slice();
    clearTimeout(delArm.t);
    delArm = null;
    btn.disabled = true;
    btn.textContent = '删…';
    jdel('/api/jobs', { ids: ids }).then((res) => {
      jobNote(delLine(res), 'ok');
      ids.forEach((x) => pickSet().delete(x));
      if (ids.indexOf(String(S.jid || '')) >= 0) {
        S.jid = '';
        clearTimeout(S.timer);
        close();
      }
      // 同单删：重拉，别拿旧列表画（否则被删的行会留在屏幕上直到下一趟 15 秒轮询）。
      return loadJobs();
    }).catch((e) => {
      jobNote('没删成：' + (e.message || e), 'err');
      resetDelSel();
    });
  }

  // 全选只作用在"筛出来的这些行"上：搜索框里还写着词时，人想要的显然不是
  // "把这一支路 45 条全勾上"。再点一次是取消勾选。
  function selectShown() {
    const shown = filterJobs(S.jobs, S.q);
    const set = pickSet();
    if (!shown.length) { jobNote('没有可勾的行', 'err'); return; }
    const allOn = shown.every((j) => set.has(String(j.id)));
    shown.forEach((j) => {
      const id = String(j.id);
      if (allOn) set.delete(id); else set.add(id);
    });
    loadJobs(S.jobs);
    jobNote(allOn ? ('不再勾这 ' + shown.length + ' 条') : ('勾上筛出的 ' + shown.length + ' 条，再点「删除选中」'));
  }

  // 搜索词按支路各记一份：在轻剪里搜"失败"，切到口播再切回来筛选还在；
  // 但不会把轻剪的词带到口播页——那边根本没有那些任务，"筛出 0 / 共 61"只会吓人。
  function setQ(v) {
    const q = String(v == null ? '' : v);
    S.q = q;
    S.qByLane[S.lane] = q;
    const el = $('jobQ');
    if (el && el.value !== q) el.value = q;
    jobNote('');
    loadJobs(S.jobs);
  }

  // P145：输入框边上那几颗钉子。点了把 `原因:` 这类前缀插在光标处，光标停在冒号后面，
  // 人接着打字就是"只搜那一栏"——不用记几种前缀、也不用背冒号是全角还是半角。
  // P146：同一颗钉子点第二下就是撤掉——原来想换一栏得手动删掉前缀，删早删晚光标都会跳。
  // 撤的是"前缀"本身（连同冒号），后面的值留着：`原因:C6` 点一下变 `C6`，
  // 这时再点「画幅」就成 `画幅:C6`，这才是"换一栏"该有的手感。
  function qPrefixPick(name) {
    const nm = String(name || '');
    if (!Q_PREFIXES[nm]) return false;
    const el = $('jobQ');
    if (!el) return false;
    const v = String(el.value == null ? '' : el.value);
    let pos = v.length;
    try { pos = el.selectionStart == null ? v.length : el.selectionStart; } catch (e) { pos = v.length; }
    const tags = [nm + ':', nm + '：'];
    let hitAt = -1, hitLen = 0;
    for (let i = 0; i < tags.length; i++) {
      const at0 = v.indexOf(tags[i]);
      if (at0 >= 0 && (hitAt < 0 || at0 < hitAt)) { hitAt = at0; hitLen = tags[i].length; }
    }
    let next = '', caret = 0;
    if (hitAt >= 0) {
      next = v.slice(0, hitAt) + v.slice(hitAt + hitLen);
      caret = hitAt;
    } else {
      const head = v.slice(0, pos);
      const tail = v.slice(pos);
      const gap = (head && !/\s$/.test(head)) ? ' ' : '';
      const ins = gap + nm + ':';
      next = head + ins + tail;
      caret = (head + ins).length;
    }
    el.value = next;
    try { el.setSelectionRange(caret, caret); } catch (e) { /* 老浏览器没有 selectionStart */ }
    try { el.focus(); } catch (e2) { /* 无头环境 */ }
    // 不自己调 setQ：交给输入事件那条老路（120ms 防抖、按支路记账都在那儿），
    // 这里再造一条写账的路，两处迟早不一致。
    try {
      el.dispatchEvent(new Event('input', { bubbles: true }));
    } catch (e3) {
      try { setQ(el.value); } catch (e4) { /* 输入监听没挂上 */ }
    }
    return true;
  }

  // P148：行首那颗画幅小标点了就往搜框里填「画幅:<值>」并筛。再点一次撤掉。
  // 复用 qPrefixPick 那条路（改值 → 派发 input 事件），不另造一条写账的路。
  function qArPick(ar) {
    const s = String(ar || '').trim();
    if (!s) return false;
    const el = $('jobQ');
    if (!el) return false;
    const want = '画幅:' + s;
    const v = String(el.value == null ? '' : el.value);
    const off = v.indexOf(want) >= 0;
    if (off) {
      el.value = v.split(want).join('').replace(/\s{2,}/g, ' ').trim();
    } else {
      const head = v.replace(/\s+$/, '');
      el.value = (head ? head + ' ' : '') + want;
    }
    try { el.setSelectionRange(el.value.length, el.value.length); } catch (e) { /* 老浏览器没有 */ }
    try { el.focus(); } catch (e2) { /* 无头环境 */ }
    try {
      el.dispatchEvent(new Event('input', { bubbles: true }));
    } catch (e3) {
      try { setQ(el.value); } catch (e4) { /* 输入监听没挂上 */ }
    }
    // P150：点上/撤掉之后给一句回执。原来只有行数变了——人得自己数 65 和 54 的差，
    // 而"到底还在筛着没有"这件事，页面上一句都没说。回执带上行数，是个能核的数。
    // 必须等一等再写：搜框的输入是 120ms 防抖，setQ 里会先 jobNote('') 清一次，
    // 立刻写会被那一清盖掉（真机实测：点完 0ms 还在，300ms 只剩空）。等 240ms 稳过防抖。
    setTimeout(function () {
      try {
        const nNow = (typeof filterJobs === 'function' && Array.isArray(S.jobs))
          ? filterJobs(S.jobs, String(S.q || '')).length : -1;
        const nAll = Array.isArray(S.jobs) ? S.jobs.length : -1;
        const nTxt = (nNow >= 0 && nAll >= 0) ? (nNow + ' 行（这一路共 ' + nAll + ' 行）') : '';
        jobNote(off
          ? ('已经不按「' + s + '」筛了' + (nTxt ? '，' + nTxt + '都回来了' : '') + '。')
          : ('只列「' + s + '」的' + (nTxt ? '，' + nTxt : '') + '；再点一下撤掉。'), 'ok');
      } catch (e5) { /* 回执是附赠的，取不到数不影响筛选 */ }
    }, 240);
    return true;
  }

  // ── 详情：句级时间轴 ─────────────────────────────────
  async function openDetail(jid, silent) {
    // P179：点开一条到看见第一屏，此前只有"点了"和"看见了"两个时刻，
    // 中间的 fetch（后端拼 JSON + 读盘）与 render（拼串 + 塞 DOM）各占多少没人量过。
    // 三个时刻只记在本页身上，不联网不写盘；?noprof=1 时整段不记。
    const _t0 = PROF ? performance.now() : 0;
    let _t1 = 0, _t2 = 0;
    S.sel = jid;
    document.querySelectorAll('.job').forEach(el => el.classList.toggle('sel', el.dataset.jid === jid));
    const card = $('detailCard');
    const wasHidden = card.hidden;
    card.hidden = false;
    // P179：骨架与行数据回显都挪到支路检查之后——同一条的缓存分支要先跑，
    // 否则缓存命中了也会被骨架盖掉（第一版就是这里错了，读回来只剩 98 个字符的骨架）。
    if (wasHidden) { try { card.scrollIntoView({ behavior: 'smooth', block: 'start' }); } catch (e) {} }
    const laneOf = (S.jobs.find(x => x.id === jid) || {}).lane || S.lane;
    // 兜底：详情版式是按支路选的（口播 6 步 / 拆片画幅画像 / 轻剪三本账）。
    // 万一点到的是切支路前残留的那一行，宁可拒绝，也不要在拆片页里画口播明细。
    if (laneOf && S.lane && S.lane !== 'all' && laneOf !== S.lane) {
      $('detailHead').innerHTML = '<span class="t">这条不属于当前支路</span><button class="close" onclick="LanesUI.close()">关闭</button>';
      $('detailBody').innerHTML = `<div class="report bad">任务是「${esc(LANE_TITLE[laneOf] || laneOf)}」的，当前页签是「${esc(LANE_TITLE[S.lane] || S.lane)}」。切回对应页签再点。</div>`;
      restResume();   // 这一趟到此为止，把补行放回去
      return;
    }
    // P179：「看完关掉又点回来」是最常见的动作。8 秒之内同一支路、同一条，
    // 上次那一屏的 DOM 还在原地（close 只隐藏、不清屏），直接接管：不重拼、不重拉。
    if (!silent && S.detailDom && S.detailDom.jid === jid
        && (Date.now() - S.detailDom.at) < 8000) {
      S.detail = S.detailDom.data;
      S.lastDetail = S.detailDom.data;
      restResume();   // 这一条不用再等接口，补行照常继续
      return;
    }
    restPause();   // 这一屏拿到之前，补行与补摘要都别来抢主线程（计数式，带 5 秒保险）
    if (!silent) {
      // P179：接口要读盘（冷态 1 秒上下），但"点开的是哪一条"这些数早在行上写着。
      // 先把标题、状态、时间立出来，别让人对着一个空标题干等。
      const rowMeta = (S.jobs || []).find((x) => x.id === jid) || {};
      const ttl = rowMeta.title || rowMeta.script_head || jid;
      const when = rowMeta.started_at
        ? ' · ' + String(rowMeta.started_at).replace('T', ' ').slice(5, 16) : '';
      const stTxt = ({ running: '在跑', queued: '排队', done: '已完成', failed: '失败',
        canceled: '已取消' })[rowMeta.status] || '';
      $('detailHead').innerHTML = '<span class="t">' + esc(ttl) + esc(when) + '</span>'
        + (stTxt ? '<span class="hint" style="margin-left:8px">' + esc(stTxt) + ' · 正在读明细…</span>' : '')
        + '<button class="close" onclick="LanesUI.close()">关闭</button>';
      $('detailBody').innerHTML = '<div class="skel" style="width:60%;margin:18px 0"></div><div class="skel" style="width:90%"></div>';
    }
    // P130：手动点开 = 一次"点开某条"（预热权重按 3 条算）；轮询刷新（silent）不记，
    // 否则盯着一个任务看十分钟会被记成十次。发完就走，不挡渲染。
    if (!silent) {
      try { fetch('/api/job/' + encodeURIComponent(jid) + '/open-note', { method: 'POST' }).catch(() => {}); } catch (e) {}
    }
    let d;
    try {
      const sub = laneOf === 'reverse' ? '/reverse'
        : (laneOf === 'cut' ? '/cut' : (laneOf === 'codev' ? '/codev' : '/talk'));
      d = await jget('/api/job/' + encodeURIComponent(jid) + sub);
      _t1 = PROF ? performance.now() : 0;
      if (PROF) pmark('lanes:detFetch');
    } catch (e) {
      $('detailHead').innerHTML = '<span class="t">读不到明细</span><button class="close" onclick="LanesUI.close()">关闭</button>';
      $('detailBody').innerHTML = `<div class="report bad">${esc(e.message)}</div>
        <div class="kv"><span class="k">说明</span><span>任务还在跑时只有中间文件，跑完才会有 voice.json / shot_plan.json。</span></div>`;
      restResume();   // 读不到也算这一趟结束，补行别一直停着
      return;
    }
    S.detail = d;
    // P96：详情快照留一份，给"复制这一行"这类不重画页面的动作取数用。
    if (d && d.job) S.lastDetail = d;
    if (laneOf === 'reverse') renderReverseDetail(d);
    else if (laneOf === 'cut') renderCutDetail(d);
    else if (laneOf === 'codev') renderCodevDetail(d);
    else renderDetail(d);
    // P179：这一屏画好了，留一份（8 秒内再点回来直接接管 DOM）。
    // 只记"哪一条、什么时候、数据是什么"——DOM 已经在位，序列化 5 万字符的子树
    // 反而要 300+ ms，等于为了省一次重拼先赔进去三倍的时间。
    S.detailDom = { jid, at: Date.now(), data: d };
    _t2 = PROF ? performance.now() : 0;
    if (PROF) {
      pmark('lanes:detRender');
      // 每次点开都追加一笔：探针取最近几次的中位，别让第一次的冷启动作数。
      (window.__p179D = window.__p179D || []).push({
        jid, lane: laneOf,
        fetch: Math.round(_t1 - _t0),
        render: Math.round(_t2 - _t1),
        total: Math.round(_t2 - _t0),
      });
      // render 返回不等于人看见了：真正落地在下一帧之后，这一格单独记。
      afterFirstPaint(() => {
        try {
          pmark('lanes:detPaint');
          performance.measure('lanes:detFetch→paint', 'lanes:detFetch', 'lanes:detPaint');
          performance.measure('lanes:detRender→paint', 'lanes:detRender', 'lanes:detPaint');
        } catch (e) { /* 记不上不影响明细本身 */ }
      });
    }
    restResume();   // 这一屏已经落地（detPaint 先注册、补行后注册），补行与补摘要回来接着干
    // P166：明细画完再去补「再跑一次会怎样」。这一项后端要起 ffprobe 验片
    // （本机 1.6 秒/次 × 3 ≈ 4.9 秒），以前压在明细里，等于点一条记录要干等 4 秒
    // 才看见第一句话。现在它自己跑，回来只改 diskBlock 里那一行。
    // 在跑/排队的任务不取：还没跑完，"下次会怎么跑"这时候没有意义，还会跟着轮询重算。
    if (laneOf !== 'codev') fillPredictLater(jid, laneOf, d);
    if (d.job.status === 'running' || d.job.status === 'queued') {
      S.jid = jid;
      // 从列表点开一个在跑/排队的任务时，进度卡也要露出来：
      // switchLane 会把它藏起来，原来只有「本页提交」那条路会再打开，
      // 结果是排队任务的「队列第 N 位」写了却永远看不见（2026-12-21 实测）。
      showProgress(true);
      renderSteps(d.job);      // 立刻画一帧，不等 1.5s 后的首次轮询
      if (!S.timer) poll();
    } else {
      if (S.timer) { clearTimeout(S.timer); S.timer = null; }
      showProgress(false);      // 点开已完成的任务别留着上一条的进度条
    }
  }

  // P166：「再跑一次会怎样」单独补，不挡明细。
  // 后端 `/api/job/<id>/predict` 要起 ffprobe 验片，慢是对的（判据准）；
  // 但它只影响 diskBlock 里一行提示，不该让人盯着「载入口播明细…」等它。
  // 三条自保：切走了就不写、节点被重画了就不写、失败就直说失败（别一直转）。
  function fillPredictLater(jid, laneOf, d) {
    const el = document.getElementById('predLine');
    if (!el) return;
    const st = (d && d.job && d.job.status) || '';
    if (st === 'running' || st === 'queued') {
      el.textContent = '🔮 这次还在跑：跑完再看「再跑一次会怎样」';
      el.style.color = 'var(--fg3)';
      return;
    }
    if (S.sel !== jid) return;   // 已经点开别的任务了，别把这个请求当成它的
    // P169：请求已经在路上的时候，把等待态写完（占位那句是等之前画的）
    el.classList.add('pred-busy');
    jget('/api/job/' + encodeURIComponent(jid) + '/predict').then((r) => {
      if (S.sel !== jid || document.getElementById('predLine') !== el) return;
      el.classList.remove('pred-busy');
      const pr = (r && r.predict) || {};
      // P171：这一版成片还没验过，后端不在请求里等 3.5 秒，而是排了后台量。
      // 这里先说实话，过几秒自己再问一次（最多问三次，量完就落盘）。
      if (pr.warming) {
        const tries = Number(el.dataset.warm || 0) + 1;
        el.dataset.warm = String(tries);
        el.style.color = 'var(--fg3)';
        el.innerHTML = `🔮 ${esc(pr.text || '正在后台验一遍…')}`;
        if (tries <= 3) {
          setTimeout(() => {
            if (S.sel === jid && document.getElementById('predLine') === el) {
              fillPredictLater(jid, laneOf, d);
            }
          }, 4000);
        }
        return;
      }
      if (!pr.text) { el.remove(); return; }
      el.style.color = '#8fa6bd';
      el.innerHTML = `🔮 照上次这套参数再跑一次：${esc(pr.text)}`
        + (pr.est_text ? `<span style="color:#7ea6c9">　⏱ ${esc(pr.est_text)}</span>` : '');
      el.dataset.ready = '1';
    }).catch(() => {
      if (S.sel !== jid || document.getElementById('predLine') !== el) return;
      el.classList.remove('pred-busy');
      el.textContent = '🔮 这一项没算出来（不影响上面的明细）';
      el.style.color = 'var(--fg3)';
    });
  }

  // P47：时间账块从 cut 详情里抽出来——talk/reverse 的详情页用的是同一份代码，
  // 免得同一段话在两处各写一遍、改一处忘一处。
  function timelineBlock(tlArg) {
    const tl = tlArg || {};
    let tlBlock = '';
    if (tl.ok === false) {
      tlBlock = `<div class="qc" style="margin-top:12px">
        <div class="qc-h">⏱ 时间去哪了<span class="grow"></span>
          <span style="color:var(--fg3)">没有分段账</span></div>
        <div style="color:var(--fg3);font-size:12.5px">${esc(tl.note || '')}</div>
      </div>`;
    } else if (tl.ok) {
      const tlCol = { boot: '#5b8cff', c1: '#8f7bff', c2: '#22c2a6', c3: '#f0b23a',
        c4: '#5fa8ff', tail: '#808a99', gap: '#e05a5a' };
      // P47：talk 的 T1–T6、reverse 的 R1–R3 不在上面这张表里，按出现顺序取一组备用色
      const tlPal = ['#5b8cff', '#8f7bff', '#22c2a6', '#f0b23a', '#5fa8ff', '#c36bd8', '#808a99'];
      const tlColor = (r, i) => tlCol[r.key] || tlPal[i % tlPal.length];
      const tlBar = (tl.rows || []).map((r, i) => `<i title="${esc(r.label)} ${r.sec}s"
        style="display:block;height:9px;width:${Math.max(r.share, 1)}%;background:${tlColor(r, i)}"></i>`).join('');
      const tlRows = (tl.rows || []).map((r, i) => `<tr>
          <td style="width:104px"><i style="display:inline-block;width:8px;height:8px;border-radius:2px;
            background:${tlColor(r, i)};margin-right:6px"></i>${esc(r.label)}</td>
          <td style="width:52px;text-align:right"><b>${r.sec}s</b></td>
          <td style="width:44px;text-align:right;color:var(--fg3)">${r.share}%</td>
          <td style="color:var(--fg3);font-size:12px">${esc(r.note || '')}</td>
        </tr>`).join('');
      const tlGap = (tl.rows || []).find(r => r.key === 'gap') || {};
      // P46：提交期十段明细。P45 已经把它随任务落盘、随详情返回，但页面上只用了一行
      // 文案——"体检 184ms"是结论，不是证据。这里摊成一条横条 + 一张小表：
      // 墙钟与 CPU 并排放，一眼能分出"在算"还是"在等"（这也是 P44 加 CPU 戳的目的）。
      const tlBoot = (tl.rows || []).find(r => r.key === 'boot') || {};
      const sm = tlBoot.submit_ms || {};
      const smCpu = tlBoot.submit_cpu_ms || {};
      const smKeys = Object.keys(sm);
      // P47：判定由后端给（.submit.json 里的 segments），前端只显示。
      // 老任务没有这个字段时，退回本地按同一组阈值算——阈值改了要两边一起改，
      // 所以新任务一律优先用后端那份。
      const smSrv = Array.isArray(tlBoot.submit_segments) ? tlBoot.submit_segments : [];
      const smCol = { 'cut 体检': '#e05a5a', '语音探测': '#c36bd8', '落库': '#f0b23a',
        '锁内查重与参数': '#8f7bff', '目录与占用': '#5fa8ff', '发响应': '#22c2a6' };
      const smTotal = smKeys.reduce((a, k) => a + Number(sm[k] || 0), 0) || 1;
      const smColor = (k) => smCol[k] || (/体检|预备/.test(k) ? '#e05a5a' : '#5b8cff');
      const smBar = (smSrv.length
        ? smSrv.filter(s => Number(s.ms) > 0).map(s => ({ k: s.label, v: Number(s.ms), sh: Number(s.share) }))
        : smKeys.filter(k => Number(sm[k]) > 0).map(k => ({ k, v: Number(sm[k]), sh: Number(sm[k]) / smTotal * 100 }))
      ).map(x => {
        const t = x.v < 1000 ? Math.round(x.v) + 'ms' : (x.v / 1000).toFixed(1) + 's';
        return `<i title="${esc(x.k)} ${t}"
          style="display:block;height:9px;width:${Math.max(x.sh, 0.6)}%;
          background:${smColor(x.k)}"></i>`;
      }).join('');
      const smFmt = (x) => (x < 1000 ? Math.round(x) + 'ms' : (x / 1000).toFixed(2) + 's');
      const smRows = (smSrv.length ? smSrv.map(s => ({ k: s.label, v: Number(s.ms || 0),
        c: Number(s.cpu_ms || 0), judge: s.verdict || '' }))
        : smKeys.map(k => {
          const v = Number(sm[k] || 0);
          const c = Number(smCpu[k] || 0);
          const pct = v > 0 ? c / v : 1;
          const judge = v < 30 ? '—'
            : (pct < 0.4 ? '在等 · CPU ' + Math.round(pct * 100) + '%'
              : (pct < 0.8 ? '半算半等 · CPU ' + Math.round(pct * 100) + '%' : '在算'));
          return { k, v, c, judge };
        })).map(x => {
        const warm = x.v >= 30 && /在等|半算/.test(x.judge);
        return `<tr>
          <td style="padding:3px 8px 3px 2px;color:var(--fg2)">${esc(x.k)}</td>
          <td style="padding:3px 8px;text-align:right;width:64px"><b>${smFmt(x.v)}</b></td>
          <td style="padding:3px 8px;text-align:right;width:64px;color:var(--fg3)">${Math.round(x.c)}ms</td>
          <td style="padding:3px 8px;font-size:12px;color:${warm ? 'var(--warn)' : 'var(--fg3)'}">${esc(x.judge)}</td>
        </tr>`;
      }).join('');
      const smHead = `<tr style="color:var(--fg4,#6b7280);font-size:11px">
          <td style="padding:0 8px 4px 2px">段</td>
          <td style="padding:0 8px 4px;text-align:right">墙钟</td>
          <td style="padding:0 8px 4px;text-align:right">CPU</td>
          <td style="padding:0 8px 4px">判定</td>
        </tr>`;
      const smBlock = smKeys.length ? `
        <details style="margin:10px 2px 0">
          <summary style="cursor:pointer;color:var(--fg3);font-size:12px;user-select:none">
            提交期明细 · ${smKeys.length} 段${tlBoot.submit_total_ms ? ' · 合计 ' + (tlBoot.submit_total_ms < 1000
              ? Math.round(tlBoot.submit_total_ms) + 'ms' : (tlBoot.submit_total_ms / 1000).toFixed(2) + 's') : ''}
            <span style="color:var(--fg4,#6b7280)">（点开看是哪一段贵：墙钟 / 本线程 CPU）</span>
          </summary>
          <div style="display:flex;gap:1px;height:9px;border-radius:4px;overflow:hidden;margin:8px 0 8px">${smBar}</div>
          <table style="width:100%;border-collapse:collapse;font-size:12px">${smHead}${smRows}</table>
        </details>` : '';
      // P49：「语音探测 1ms」到底是运气、缓存、还是预热过的，后端已经把答案写进
      // tl.warm（跟着任务落盘的预热快照）。页面只显示，不再自己猜一句安慰话。
      const tlWarm = (tl.warm && tl.warm.note) ? `<div style="margin:8px 2px 0;font-size:12px;
        color:${(tl.warm.state === 'done' && Number(tl.warm.voice_ms || 0) < 30) ? 'var(--ok)' : 'var(--warn)'}">
        <span style="opacity:.85">预热</span> · ${esc(tl.warm.note)}</div>` : '';
      tlBlock = `<div class="qc" style="margin-top:12px">
        <div class="qc-h">⏱ 时间去哪了<span class="hint">整条 ${tl.wall}s${tl.cut_sec
          ? ' · 切片本身 ' + tl.cut_sec + 's' : ''}${tl.submit_only ? ' · 只有提交期这一份证据' : ''}</span>
          <span class="grow"></span>
          <span>${(tlGap.sec || 0) > 1
            ? '<span class="warn">有 ' + tlGap.sec + 's 对不上（已单列）</span>'
            : (tl.residual > 1
              ? '<span class="bad">还有 ' + tl.residual + 's 没归类</span>'
              : '<span class="ok">逐段对得上</span>')}</span></div>
        <div style="display:flex;gap:1px;height:9px;border-radius:4px;overflow:hidden;margin:6px 0 8px">${tlBar}</div>
        <table style="width:100%;border-collapse:collapse;font-size:12px">${tlRows}</table>
        ${smBlock}
        ${tlWarm}
        <div class="meta-row" style="margin:8px 2px 0;font-size:12px;color:var(--fg3)">${esc(tl.note || '')}</div>
      </div>`;
    }
    return tlBlock;
  }

  function renderDetail(d) {
    const job = d.job, v = d.voice || {}, p = d.plan || {}, rep = d.report || {}, info = rep.info || {}, fin = d.final || {};
    const missing = (info.sub_coverage && info.sub_coverage.missing_cues) || [];
    const cueCount = (d.sentences || []).length;
    // 没有成片就没有"字幕烧进画面"这回事（P29）：第一版在这里照样打绿灯
    const shootOk = !fin.mp4_url ? '<span style="color:var(--fg3)">没出片，字幕无从校验</span>'
      : info.subtitles === false ? '<span class="bad">字幕未烧进画面</span>'
      : missing.length ? `<span class="bad">字幕缺 ${missing.length} 句</span>`
      : '<span class="ok">字幕已烧进画面</span>';

    const player = fin.mp4_url
      ? `<video class="player" id="player" controls preload="metadata" src="${esc(fin.mp4_url)}" poster="${esc(fin.mp4_url ? '' : '')}"></video>`
      : `<div class="card" style="margin:0;color:var(--fg3);font-size:12.5px">成片还没生成（任务${esc(job.status === 'running' ? '运行中' : '未跑完')}）。下方是已产出的中间件。</div>`;

    // P168：分镜条最多 60 张图，原来一次全请求。浏览器对同一域名的并发是 6 条，
    // 后面几十张排队，把"明细先出来"那点收益又吃回去了。加 lazy 之后只有进视口的
    // 那几张去取，其余滚到才取；decoding=async 是不让解码抢主线程（这页的滚动帧率
    // 本来就靠渲染，60 张同时 decode 会掉帧）。
    const strip = (d.shots || []).map(s => s.image_url ? `<figure data-t="${s.in}">
        <img src="${esc(s.image_url)}" alt="${esc(s.id)}" loading="lazy" decoding="async">
        <figcaption><span>${esc(s.id)}</span><span class="board-tag">${esc(s.board || s.prop)}</span></figcaption>
      </figure>` : '').join('');

    const rows = (d.sentences || []).map(s => `<tr data-t="${s.start}" data-shots="${esc((s.shots || []).join(','))}">
        <td class="n">${s.i}</td>
        <td class="t">${fmtT(s.start)} → ${fmtT(s.end)}</td>
        <td class="txt">${esc(s.text)}</td>
        <td class="sid">${esc((s.shots || []).join(' / ') || '—')}</td>
        <td class="n">${s.chars}</td>
      </tr>`).join('');

    const problems = (rep.problems || []).map(x => `<li>${esc(typeof x === 'string' ? x : JSON.stringify(x))}</li>`).join('');
    const warns = (rep.warnings || []).map(x => `<li>${esc(typeof x === 'string' ? x : JSON.stringify(x))}</li>`).join('');

    // 质检三项（P4）：覆盖率 / 音画偏差 / 静音占比。数值缺失时显示 —，不猜。
    const qc = d.checks || {};
    const qcOk = qc.ok === true;
    const pctCell = (v, unit, okText) => v === null || v === undefined
      ? '<span style="color:var(--fg3)">—</span>'
      : `<b>${typeof v === 'number' ? (Number.isInteger(v) ? v : v.toFixed(1)) : v}${unit}</b>`;
    const qcBlock = `
      <div class="qc ${qcOk ? 'ok' : (qc.ok === false ? 'bad' : '')}">
        <div class="qc-h">🧪 质检
          <span class="hint">${qc.at ? esc(qc.at) : ''}</span>
          <span class="grow"></span>
          <span>${qcOk ? '<span class="ok">通过</span>' : qc.ok === false ? '<span class="bad">未通过</span>' : '未跑'}</span>
        </div>
        <div class="qc-grid">
          <div><span class="k">字幕覆盖</span>${pctCell(qc.coverage_pct, '%')}${qc.missing_cues && qc.missing_cues.length ? `<span class="bad"> 缺 ${esc(qc.missing_cues.join('、'))}</span>` : ''}</div>
          <div><span class="k">音画偏差</span>${qc.av_drift_sec === null || qc.av_drift_sec === undefined ? '—' : `<b>${qc.av_drift_sec > 0 ? '+' : ''}${Number(qc.av_drift_sec).toFixed(3)}s</b>`}<span class="k"> ±${qc.av_tolerance || 0.15}s</span></div>
          <div><span class="k">静音占比</span>${pctCell(qc.silence_pct, '%')}${qc.silence_max_run ? `<span class="k"> 最长 ${Number(qc.silence_max_run).toFixed(1)}s</span>` : ''}</div>
          <div><span class="k">响度</span>${qc.lufs === null || qc.lufs === undefined ? '—' : `${Number(qc.lufs).toFixed(1)} LUFS`}<span class="k">${qc.tp === null || qc.tp === undefined ? '' : ' / ' + Number(qc.tp).toFixed(1) + ' dBTP'}</span></div>
          <div><span class="k">语速</span>${qc.cps ? `<b>${Number(qc.cps).toFixed(2)}</b> 字/秒` : '—'}</div>
          <div><span class="k">分镜</span>${qc.shots ? `${qc.shots.count} 镜 · ${Number(qc.shots.min).toFixed(1)}–${Number(qc.shots.max).toFixed(1)}s` : '—'}</div>
        </div>
        ${(() => {
          // P159：黑帧与声音起伏不进上面那张六列网格——真机上八格会把每列压到 168px，
          // 「黑帧 1.2s 最长 1.2s 判缺陷」被挤到隔壁格上（字是叠的）。这两项各占一行，
          // 长句有地方写，判缺陷/像一直嗡的红字也不必挤在格子里。
          const rows = [];
          if (qc.black_longest !== null && qc.black_longest !== undefined) {
            rows.push(`<div class="meta-row" style="margin-top:4px"><span class="k">黑帧</span><span>共 <b>${Number(qc.black_total || 0).toFixed(1)}s</b>，最长 <b>${Number(qc.black_longest).toFixed(1)}s</b>${Number(qc.black_longest) >= 0.8 ? ' <span class="bad">判缺陷（≥0.8s）</span>' : Number(qc.black_longest) >= 0.3 ? ' <span style="color:var(--warn)">几乎全黑</span>' : ' <span class="ok">没有全黑段</span>'}</span></div>`);
          }
          if (qc.zcr !== null && qc.zcr !== undefined) {
            rows.push(`<div class="meta-row"><span class="k">声音起伏</span><span>过零率 <b>${Number(qc.zcr).toFixed(3)}</b>${qc.hum ? ' <span class="bad">像一直嗡：有能量但没有语言起伏，多半是配乐盖住了旁白</span>' : ' <span class="ok">有起伏</span>'}</span></div>`);
          }
          if (qc.av_track_diff !== null && qc.av_track_diff !== undefined) {
            rows.push(`<div class="meta-row"><span class="k">两轨时长</span><span>画面与声音差 <b>${Number(qc.av_track_diff).toFixed(2)}s</b>${Math.abs(Number(qc.av_track_diff)) >= 0.35 ? ' <span class="bad">判缺陷（≥0.35s）</span>' : ' <span class="ok">在容差里</span>'}</span></div>`);
          }
          return rows.join('');
        })()}
        ${(() => {
          // P159 背景层：T4 一直会贴 art/<镜号>.png，但"这一版几镜带图"从没上过页面。
          // 没放素材时页面什么都不说，人只会以为"这片子本来就该这么素"。
          const art = qc.art || null;
          if (!art || !art.shots) return '';
          const n = art.n;
          const bare = (n === 0 || n === null || n === undefined);
          return `<div class="meta-row" style="margin-top:4px"><span class="k">背景层</span><span>${
            (n === null || n === undefined) ? '没跑 T4' : `${n}/${art.shots} 镜带底图`
          }${bare ? ' <span class="bad">这次没有插画素材：画面是纯色底</span><span style="color:var(--fg3)">（把图按镜号放进产出目录 art/ 就会贴上，压暗和对比度自动算）</span>' : ''}${
            art.fallback ? ` <span style="color:var(--warn)">· ${art.fallback} 镜压到最暗仍不够，已退纯色底</span>` : ''
          }${art.mode ? `<span style="color:var(--fg3)"> · 渲染通道 ${esc(art.mode)}</span>` : ''}</span></div>`;
        })()}
        <div class="meta-row" id="mediaBlock" style="margin-top:4px" data-jid="${esc(S.sel || '')}">
          <span class="k">体检账</span><span id="mediaRec" style="margin-left:6px">结论已落 final_checks.json；门限在 config/media_check.json，改完点右边按新门限量一遍（不重渲、不改报告）</span>
          <button class="ghost" type="button" id="mediaAgain"
            title="按现在门限重新量这条成片：只读成片、只写 final_checks.json，不重渲、不改报告">重新体检</button>
        </div>
        ${problems ? `<ul class="qc-list bad">${problems}</ul>` : ''}
        ${warns ? `<ul class="qc-list">${warns}</ul>` : ''}
      </div>`;

    $('detailHead').innerHTML = `
        <span class="t">🎙 ${esc(job.lane === 'talk' ? '图形口播' : job.lane)}</span>
        <span class="id">${esc(job.id)}</span>
        ${statusChip(job.status)}
        <button class="ghost" id="refillBtn" title="把这条的稿子、画幅、音色、模板、渲染通道填回上面的表单；只填不跑，改完你自己点生成">↻ 用这条的参数填表</button>
        <button class="ghost" id="recomputeTalkBtn" title="同目录、同稿子、同参数再出一遍，忽略已有 narration/voice/frames/final（改了语速音色却没重算时用它）">⟳ 忽略产物重算这条</button>
        <button class="close" onclick="LanesUI.close()">关闭</button>`;
    const rb = $('refillBtn');
    if (rb) rb.addEventListener('click', () => { refillFrom(d); close(); });
    const rtb = $('recomputeTalkBtn');
    if (rtb) rtb.addEventListener('click', () => { recomputeTalk(d); });

    $('detailBody').innerHTML = `
      <div class="d-grid">
        <div>
          ${player}
          <div class="kv">
            <span class="k">产出目录</span><span style="word-break:break-all">${esc(job.output || '—')}</span>
            <span class="k">数据来源</span><span>${d.snapshot
              ? '本次运行快照（' + esc(job.id) + '）'
              : '<span style="color:var(--warn,#e0a63a)">目录现状 —— 这条任务没有快照，下面显示的是目录里现在的文件</span>'}</span>
            <span class="k">语音</span><span>${esc(v.engine || '—')} · ${esc(v.voice || '—')} · ${esc(v.rate || '—')}</span>
            <span class="k">时长</span><span>${fin.duration ? fmtT(fin.duration) : (v.total_sec ? fmtT(v.total_sec) : '—')}${v.concat_drift ? ' · 拼接漂移 ' + Number(v.concat_drift).toFixed(3) + 's' : ''}</span>
            <span class="k">画幅 / 风格</span><span>${esc(p.ar || '—')} · ${esc(p.style_set || '—')}</span>
            ${job.art_n ? `<span class="k">插图</span><span>${job.art_n} 镜带背景 · 压暗 ${job.art_scrim != null
              ? Number(job.art_scrim).toFixed(2) : '—'}${job.art_auto === false ? '（固定）' : '（自适应）'}${job.art_fb > 0
              ? `　<span style="color:var(--warn,#e0a63a)">其中 ${job.art_fb} 镜压到最暗仍不够，已退回纯色底</span>` : ''}</span>` : ''}
            ${job.scene ? `<span class="k">氛围底</span><span>${job.scene.on
              ? '代码生成（光斑 + 颗粒 + 扫描线）· 强度 ' + Number(job.scene.strength != null ? job.scene.strength : 0.6).toFixed(2)
                + ' · 种子 ' + (job.scene.seed != null ? job.scene.seed : '—')
              : '<span style="color:var(--dim,#8b8f96)">本片关闭（纯色底 + 网格）</span>'}</span>` : ''}
            <span class="k">镜头</span><span>${recipeLine(d.req)}</span>
            <span class="k">提案</span><span>${proposalLine(d.proposal)}</span>
            <span class="k">规模</span><span>${cueCount} 句 → ${(d.shots || []).length} 个图板</span>
            <span class="k">字幕校验</span><span>${shootOk}</span>
            ${fin.mp4_url ? `<span class="k">成片</span><span>${fmtBytes(fin.mp4_bytes)} · <a href="${esc(fin.mp4_url)}" target="_blank">单独打开</a>${fin.mp4_stale
              ? `<span style="color:var(--warn,#e0a63a)"> 　盘上这份已换成 ${fmtBytes(fin.mp4_disk_bytes)}（后续运行覆盖过；下面播放器放的就是它）</span>` : ''}</span>` : ''}
          </div>
          ${(d.runs || []).length > 1 ? `<div class="meta-row" style="margin:10px 2px 0;font-size:12px;line-height:1.7;color:var(--fg3)">
            🕘 这个产出目录一共跑过 <b>${d.runs.length}</b> 次：${d.runs.map(x =>
              `${x.current ? '<b>' : ''}${esc(String(x.id || '').slice(0, 8))}${x.current ? '</b>' : ''}
               ${esc(String(x.at || '').slice(11, 19) || '—')} · ${x.shots || 0} 板${x.total_sec ? ' · ' + fmtT(x.total_sec) : ''}${x.resume ? ' · 续跑' : ''}${x.note ? ' · 「' + esc(String(x.note).slice(0, 16)) + '…」' : ''}`
            ).join('　|　')}
          </div>` : ''}
          ${reuseBlock(d.reuse)}
          ${diskBlock(d)}
          ${diffBlock(d.diff)}
          <div class="report">
            <div>${rep.at ? '校验时间 ' + esc(rep.at) : ''} ${rep.ok === true ? '<span class="ok">· 通过</span>' : rep.ok === false ? '<span class="bad">· 未通过</span>' : ''}</div>
            ${problems ? '<ul>' + problems + '</ul>' : ''}
          </div>
        </div>
        <div>
          <div class="card-h" style="margin:2px 0 6px">🎞 分镜（点缩略图跳转）</div>
          <div class="strip">${strip || '<span style="color:var(--fg3);font-size:12.5px">还没有帧图</span>'}</div>
        </div>
      </div>
      ${qcBlock}
      ${timelineBlock(d.timeline)}
      <div class="card-h" style="margin:16px 0 6px">🧾 句级时间轴 <span class="hint">点一行，播放器跳到该句起点</span></div>
      <div style="max-height:52vh;overflow:auto;border:1px solid var(--line);border-radius:8px">
        <table class="cues">
          <thead><tr><th style="width:44px">#</th><th style="width:150px">时间</th><th>句子</th><th style="width:96px">图板</th><th style="width:56px">字</th></tr></thead>
          <tbody>${rows || '<tr><td colspan="5" style="color:var(--fg3)">还没有句子</td></tr>'}</tbody>
        </table>
      </div>`;

    const playerEl = $('player');
    const seek = (t) => {
      if (!playerEl) return;
      try { playerEl.currentTime = Math.max(0, Number(t) || 0); playerEl.play && playerEl.play().catch(() => {}); } catch (e) {}
    };
    $('detailBody').querySelectorAll('table.cues tbody tr').forEach(tr => {
      tr.addEventListener('click', () => {
        $('detailBody').querySelectorAll('table.cues tbody tr').forEach(x => x.classList.remove('hit'));
        tr.classList.add('hit');
        seek(tr.dataset.t);
      });
    });
    $('detailBody').querySelectorAll('.strip figure').forEach(f => {
      f.addEventListener('click', () => seek(f.dataset.t));
    });
  }

  // ── 详情：拆片基线 ───────────────────────────────────
  function renderReverseDetail(d) {
    const job = d.job || {}, src = d.src || {}, p = d.probe || {}, b = d.baseline || {};
    const st = p.shot_stats || {}, adv = b.advice || {}, cs = p.cut_sources || {};
    const num = (v, fb) => (v === null || v === undefined || v === '' ? (fb || '—') : v);
    const ratio = (v) => (v === null || v === undefined ? '—' : (Number(v) * 100).toFixed(1) + '%');

    const sheet = d.files && d.files.sheet_url
      ? `<div style="${SHEET_BOX}"><a href="${esc(d.files.sheet_url)}" target="_blank"><img src="${esc(d.files.sheet_url)}" alt="contact sheet"
           style="width:100%;display:block"></a></div>
         <div class="meta-row" style="margin:6px 2px 0">每镜抽 3 帧（10% / 50% / 90%）· ${SHEET_TIP}</div>`
      : `<div style="color:var(--fg3);font-size:12.5px">没有接触表（关掉了或还没跑完）</div>`;

    const cutRows = (p.cuts || []).slice(0, 24).map((c, i) => `<tr>
        <td class="n">${i + 1}</td>
        <td class="t">${Number(c.t).toFixed(2)}s</td>
        <td class="sid">${esc(c.src || '—')}${c.diff !== null && c.diff !== undefined ? ' · ' + c.diff : ''}</td>
      </tr>`).join('');

    const cmp = b.compare || null;
    // 模板名默认值：参考片名(无扩展名) + 均镜长 + 画幅，一眼能看出是哪条片子的节奏
    const tplSuggest = ((src.name || '参考片').replace(/\.[^.]+$/, '')
      + ' ' + (src.h > src.w ? '9:16' : '16:9')
      + ' ' + Number(st.avg || b.avg_shot_sec || 0).toFixed(2) + 's/镜');
    const cmpBlock = cmp ? `
      <div class="qc ${((cmp.problems || []).length) ? 'bad' : 'ok'}" style="margin-top:12px">
        <div class="qc-h">🔁 闭环比对 <span class="hint">${esc(cmp.against || '')}</span><span class="grow"></span>
          <span>${(cmp.problems || []).length ? '<span class="bad">' + cmp.problems.length + ' 项超阈值</span>' : '<span class="ok">四项在阈值内</span>'}</span></div>
        ${(cmp.problems || []).length ? '<ul class="qc-list bad">' + cmp.problems.map(x => '<li>' + esc(x) + '</li>').join('') + '</ul>' : ''}
      </div>` : '';

    // 步骤栏：续跑时"为什么重算"写在 step.stderr 上，原来只有 API 能看到，
    // 界面上是个黑盒。这里补一条，让"跳过了什么 / 为什么跳过"一眼可见。
    const stepMark = (x) => x === 'ok' || x === 'done' ? '✓'
      : x === 'running' ? '⟳' : x === 'skip' ? '·'
      : x === 'warn' ? '△' : x === 'cancelled' ? '⏹' : '✗';
    const stepCls = (x) => x === 'ok' || x === 'done' ? 'done' : x === 'running' ? 'running' : '';
    const stepSec = (x) => {
      if (!x.started_at || !x.finished_at) return '';
      const a = Date.parse(String(x.started_at).replace(' ', 'T'));
      const b = Date.parse(String(x.finished_at).replace(' ', 'T'));
      if (!isFinite(a) || !isFinite(b) || b < a) return '';
      return ((b - a) / 1000).toFixed(1) + 's';
    };
    const steps = job.steps || [];
    const stepBlock = steps.length ? `
      <div class="card-h" style="margin:16px 0 6px">🧾 步骤 <span class="hint">续跑时哪一步被沿用、哪一步重算，原因写在这一栏</span></div>
      <div class="steps">${steps.map(x => {
        const body = String(x.stdout || '').trim() || String(x.stderr || '').trim();
        const one = body.split('\n').filter(Boolean).join(' ');
        return `<div class="step ${stepCls(x.status)}">
            <span class="nm">${esc(x.name)}</span><span>${stepMark(x.status)}</span>
            <span class="ms">${esc(stepSec(x))}</span>
          </div>${one ? `<div class="meta-row" style="margin:0 0 8px 22px;font-size:12px;line-height:1.5;color:var(--fg3);word-break:break-all">${esc(one)}</div>` : ''}`;
      }).join('')}</div>` : '';

    $('detailHead').innerHTML = `
        <span class="t">🔍 拆片分析</span>
        <span class="id">${esc(job.id)}</span>
        ${statusChip(job.status)}
        <button class="ghost" id="refillRevBtn" title="把这条的参考片路径、切镜灵敏度、接触表镜数填回拆片表单；只填不跑">↻ 用这条的参数填表</button>
        <button class="ghost" id="recomputeBtn" title="同目录、同参考片、同旋钮再拆一次，忽略已有 probe.json / pace_baseline.json（改了灵敏度却没重算时用它）">⟳ 忽略产物重算这条</button>
        <button class="close" onclick="LanesUI.close()">关闭</button>`;
    const rrb = $('refillRevBtn');
    if (rrb) rrb.addEventListener('click', () => { refillReverse(d); close(); });
    const rcb = $('recomputeBtn');
    if (rcb) rcb.addEventListener('click', () => { recomputeReverse(d); });

    $('detailBody').innerHTML = `
      <div class="d-grid">
        <div>
          <div class="kv" style="margin-top:2px">
            <span class="k">参考片</span><span style="word-break:break-all">${esc(src.name || '—')}</span>
            <span class="k">完整路径</span><span style="word-break:break-all;font-size:12px;color:var(--fg3)">${esc(src.path || '—')}</span>
            <span class="k">规格</span><span>${num(src.w, 0)}×${num(src.h, 0)} · ${Number(src.total_sec || 0).toFixed(2)}s · ${Number(src.fps || 0).toFixed(1)}fps · 音轨${src.has_audio ? '有' : '无'}</span>
            <span class="k">字幕轨</span><span>${src.subtitle && src.subtitle.cues ? esc((src.subtitle.kind || '') + ' · ' + src.subtitle.cues + ' 条') : '无（语速留空）'}</span>
            <span class="k">产出目录</span><span style="word-break:break-all">${esc(job.output || '—')}</span>
            ${d.files && d.files.baseline_url ? `<span class="k">目录里的文件</span><span><a href="${esc(d.files.baseline_url)}" target="_blank">pace_baseline.json</a> · <a href="${esc(d.files.probe_url)}" target="_blank">probe.json</a></span>` : ''}
            <span class="k">数据来源</span><span>${d.snapshot
              ? '本次运行快照（' + esc((job || {}).id || '') + '）'
              : '<span style="color:var(--warn,#e0a63a)">目录现状 —— 这条任务没有快照，下面显示的是目录里现在的文件</span>'}</span>
          </div>
          ${(d.runs || []).length > 1 ? `<div class="meta-row" style="margin:10px 2px 0;font-size:12px;line-height:1.7;color:var(--fg3)">
            🕘 这个产出目录一共跑过 <b>${d.runs.length}</b> 次：${d.runs.map(x =>
              `${x.current ? '<b>' : ''}${esc(String(x.id || '').slice(0, 8))}${x.current ? '</b>' : ''}
               ${esc(String(x.at || '').slice(11, 19) || '—')} · ${x.shots || 0} 镜${x.resume ? ' · 续跑' : ''}`
            ).join('　|　')}
          </div>` : ''}
          ${reuseBlock(d.reuse)}
          ${diskBlock(d)}
          ${diffBlock(d.diff)}
          <div class="qc ok" style="margin-top:12px">
            <div class="qc-h">📐 节奏画像 <span class="hint">${esc(b.built_at || p.probed_at || '')}</span><span class="grow"></span>
              <span>${st.count || 0} 镜</span></div>
            <div class="qc-grid">
              <div><span class="k">片长</span><b>${Number(src.total_sec || 0).toFixed(2)}s</b></div>
              <div><span class="k">镜数</span><b>${st.count || 0}</b> 镜</div>
              <div><span class="k">均镜长</span><b>${Number(st.avg || 0).toFixed(2)}s</b><span class="k"> p10 ${Number(st.p10 || 0).toFixed(2)} / p90 ${Number(st.p90 || 0).toFixed(2)}</span></div>
              <div><span class="k">切点来源</span>scene ${cs.scene || 0} + 帧差 ${cs.diff || 0}</div>
              <div><span class="k">开场切点</span>${(p.cut_rate_per_10s || []).join(' / ') || '—'}<span class="k"> 每 10s</span></div>
              <div><span class="k">静音占比</span><b>${ratio((p.silence || {}).ratio)}</b>${(p.silence || {}).max_run ? '<span class="k"> 最长 ' + Number(p.silence.max_run).toFixed(2) + 's</span>' : ''}</div>
              <div><span class="k">响度</span>${(p.loudness || {}).lufs !== undefined && (p.loudness || {}).lufs !== null ? Number(p.loudness.lufs).toFixed(1) + ' LUFS' : '不可测'}${(p.loudness || {}).tp !== undefined && (p.loudness || {}).tp !== null ? ' / ' + Number(p.loudness.tp).toFixed(1) + ' dBTP' : ''}</div>
              <div><span class="k">语速</span>${(p.speech || {}).cps ? '<b>' + Number(p.speech.cps).toFixed(2) + '</b> 字/秒（' + p.speech.chars + ' 字）' : '—（无字幕）'}</div>
            </div>
          </div>
          <div class="qc" style="margin-top:12px">
            <div class="qc-h">🎛 建议参数 <span class="hint">talk 支路可直接用</span><span class="grow"></span>
              <input type="text" id="tplName" class="tpl-name" placeholder="模板名" value="${esc(tplSuggest)}">
              <button class="ghost" onclick="LanesUI.saveBaseline()">💾 存为模板</button>
              <button class="ghost" onclick="LanesUI.useBaseline()">↗ 用这份基线做口播</button></div>
            <div class="qc-grid">
              <div><span class="k">min_shot</span><b>${adv.min_shot !== undefined ? Number(adv.min_shot).toFixed(2) + 's' : '—'}</b></div>
              <div><span class="k">max_shot</span><b>${adv.max_shot !== undefined ? Number(adv.max_shot).toFixed(2) + 's' : '—'}</b></div>
              <div><span class="k">语速</span><b>${esc(adv.talk_rate || '—')}</b>${adv.talk_rate_source === 'baseline' ? '' : '<span class="k">（默认）</span>'}</div>
              <div><span class="k">响度目标</span><b>${adv.lufs_target !== undefined ? Number(adv.lufs_target).toFixed(1) + ' LUFS' : '—'}</b><span class="k"> 仅参考</span></div>
              <div><span class="k">前 3 秒切点</span><b>${adv.hook_cuts_3s !== undefined ? adv.hook_cuts_3s : '—'}</b></div>
              <div><span class="k">前 20 秒切点</span><b>${adv.hook_cuts_20s !== undefined ? adv.hook_cuts_20s : '—'}</b></div>
            </div>
          </div>
          ${cmpBlock}
        </div>
        <div>
          <div class="card-h" style="margin:2px 0 8px">🖼 三联帧接触表</div>
          ${sheet}
        </div>
      </div>
      <div class="card-h" style="margin:16px 0 6px">✂️ 切点表 <span class="hint">前 24 个；src=diff 是帧差命中，src=scene 是场景命中</span></div>
      <div style="max-height:42vh;overflow:auto;border:1px solid var(--line);border-radius:8px">
        <table class="cues">
          <thead><tr><th style="width:44px">#</th><th style="width:120px">时间</th><th>来源 / 帧差分</th></tr></thead>
          <tbody>${cutRows || '<tr><td colspan="3" style="color:var(--fg3)">还没有切点（可能是单镜长片，或阈值太高）</td></tr>'}</tbody>
        </table>
      </div>
      ${timelineBlock(d.timeline)}
      ${stepBlock}`;
  }

  // ── 明细：代码视频（P89）──────────────────────────────
  // 这一支路的账只有三本：表（几镜、多长）/ 帧（真渲多少、复用多少）/ 成片（ffprobe 量到的时长）。
  // 三本必须并排写，因为"表说 25.2s、片子里只有 20s"这种错，光看一个数永远发现不了。
  // P137：旁白掉了之后人要做的事只有一件——把那一轨重做出来。可真实现场是
  // "点开一条掉旁白的片子，不知道该怎么办"：既没有入口，也没人告诉他
  // "重提一条要重渲全部帧、而画面一个像素都不会变"。所以旁白这一行挂两颗：
  // 「只重合成旁白」走新口子（不重渲帧），「换个音色」把人送到表单那一格。
  // 音色从表单读：这一格的含义就是"下次合成用哪个音色"，重混也用它。
  function cvVoiceFixBtn(d) {
    const jid = String(((d || {}).job || {}).id || '');
    if (!jid) return '';
    const vEl = $('codevVoiceName');
    const v = vEl ? String(vEl.value || '').trim() : '';
    return '<span style="margin-left:10px">'
      + '<a href="javascript:void(0)" class="pv-seek"'
      + ' onclick="LanesUI.cvRemixVoice(\'' + esc(jid) + '\',event);return false"'
      + ' title="不重渲画面：把旁白这一轨重新合成，再和成片里的视频流装回同一个 mp4'
      + '（-c:v copy，画面零变化；三镜十五秒约十几秒）。' + (v ? '用表单里的音色 ' + esc(v) : '用默认音色')
      + '">只重合成旁白</a>'
      + '<a href="javascript:void(0)" class="pv-seek" style="margin-left:10px"'
      + ' onclick="LanesUI.cvFocusVoice();return false"'
      + ' title="滚到表单的「音色」那一格并选中它；改好再回来点「只重合成旁白」">换个音色</a>'
      + '</span>';
  }

  function cvFocusVoice() {
    const el = $('codevVoiceName');
    if (!el) return false;
    try { el.scrollIntoView({ block: 'center' }); } catch (e) { /* 老浏览器没有这个参数 */ }
    try { el.focus(); el.select(); } catch (e) { /* 同上 */ }
    try {
      const box = $('codevVoiceTryBox');
      if (box) {
        box.hidden = false;
        box.textContent = '音色就填在这一格（形如 zh-CN-YunxiNeural）。改好之后回到这条片子的详情，'
          + '点旁白那一行的「只重合成旁白」——画面不会重渲。';
        box.style.cssText = 'margin:-4px 0 10px;font-size:12px;color:var(--fg2)';
      }
    } catch (e) { /* 提示条不是必须的 */ }
    return true;
  }

  async function cvRemixVoice(jid, ev) {
    const a = (ev && (ev.currentTarget || ev.target)) || null;
    const host = a && a.parentNode ? a.parentNode : null;
    const setTip = function (txt, col) {
      if (!host) return;
      let t = host.querySelector('[data-cv-voice-tip]');
      if (!t) {
        t = document.createElement('span');
        t.setAttribute('data-cv-voice-tip', '1');
        t.style.cssText = 'display:block;margin-top:5px;font-size:12px';
        host.appendChild(t);
      }
      // P137：这条回执一次只该有一条。连点两次时前一次的「没成」还挂在别处，
      // 人就以为这次又失败了（真机上就是这样：后台其实已经合好了，页面还挂着上一条红字）。
      // 写之前把别处的同类条清掉，只留手上这一条。
      try {
        const all = host.ownerDocument
          ? host.ownerDocument.querySelectorAll('[data-cv-voice-tip]')
          : [];
        for (let i = 0; i < all.length; i++) {
          if (all[i] !== t && all[i].parentNode) all[i].parentNode.removeChild(all[i]);
        }
      } catch (e) { /* 清不掉也不影响写这一条 */ }
      t.textContent = txt || '';
      t.style.color = col || 'var(--fg2)';
    };
    const vEl = $('codevVoiceName'), rEl = $('codevVoiceRate');
    const body = {
      voice: vEl ? String(vEl.value || '').trim() : '',
      rate: rEl ? String(rEl.value || '').trim() : '',
    };
    setTip('正在重合成旁白（画面不重渲，这一步要跑语音引擎，几十秒内别关页面）…', 'var(--run)');
    try {
      const r = await fetch('/api/job/' + encodeURIComponent(jid) + '/codev/remix-voice', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      const d = await r.json().catch(function () { return {}; });
      if (!r.ok || !d || !d.ok) {
        // P138：把 `kind` 带出来。语音引擎连不上和"重合成失败"是两件事：
        // 前者画面一个字节都没动、等网好了再点一次就行，后者得看片子。
        // 只留一句 message 的话，失败回执里这两种情况长得一样。
        const er = new Error((d && d.error) || ('HTTP ' + r.status));
        er.kind = (d && d.kind) || '';
        er.probe = (d && d.probe) || null;
        // P141：哪种不通、该做什么，后端现在一起给了。原来这一句只有引擎原话
        // （WinError 10054 之类），人看完还是不知道"等网"还是"改音色"。
        er.verdict = (d && d.verdict) || '';
        er.advice = (d && d.advice) || '';
        throw er;
      }
      // P137 修：这里原来借了 `nf()`，可它是下面详情表那个函数里的局部量，这一层根本看不见——
      // 真机上就炸成「没成：nf is not defined」，明明音轨已经合好了却报失败。
      // 这句话要说的是"成了"，就别为省两行把成功路径写成异常路径。
      const _sec = (d.speech_sec === null || d.speech_sec === undefined || d.speech_sec === '')
        ? '—' : Number(d.speech_sec).toFixed(2);
      const _ok = '旁白重合成好了：' + Number(d.lines_n || 0) + ' 句 / 人声 '
        + _sec + 's · ' + String(d.voice || '') + ' · 用时 '
        + Math.round(Number(d.ms || 0) / 1000) + 's · 成片 '
        + (Number(d.bytes_after || 0) / 1048576).toFixed(2) + ' MB'
        + (d.kept_prev ? '（上一版留在 final/prev/' + esc(d.kept_prev) + '）' : '');
      setTip(_ok, 'var(--ok)');
      // 这一次成了，那一行"上次没成"就该消失（不然下个人看到的还是旧的坏消息）
      // P143：账落盘了，所以这里走删一条的同一个口子（连短 id 那条一起清）。
      voxFailDrop(jid);
      // P137：紧接着这一行就 openDetail 重画详情，挂在旁白那一行下面的回执跟着一起没了——
      // 人点完只看见页面闪了一下，以为没成。所以再往页面顶那条提示里说一遍，它不随重画消失。
      try { jobNote(_ok); } catch (e) { /* 顶部条不在也不影响音轨已经换好 */ }
      try { await openDetail(jid, true); } catch (e) { /* 重画失败不影响已经做好的音轨 */ }
      // P138：换完这一版，下一个动作八成是"再换一个"。可音色那一格在页面另一头，
      // 详情重画之后人眼前只有成片。所以在顶部条那句话后面挂一颗「去改音色」：
      // 点它才把音色格推到眼前——不自动滚，是因为人刚看完成片，被拽走比找不到链接更难受。
      try {
        jobNote(_ok + '　· 要再换一个：改「音色」那一格，回来再点一次「只重合成旁白」',
          null, { label: '去改音色', run: function () { try { cvFocusVoice(); } catch (e3) { /* 没有那一格就算了 */ } } });
      } catch (e) { /* 顶部条不在，回执上面那条还在 */ }
    } catch (e) {
      // P138：语音引擎连不上 vs 重合成失败，得说成两件事。
      const _k = String((e && e.kind) || '');
      const _m = String((e && e.message) || e || '');
      const _vd = String((e && e.verdict) || '');
      const _adv = String((e && e.advice) || '');
      const _bad = _k === 'engine_offline'
        ? ('网络不通，不是片子的问题：' + _m
           + (_vd ? '　· 结论：' + _vd : '')
           + (_adv ? '　· 怎么办：' + _adv : ''))
        : ('没成：' + _m);
      setTip(_bad, 'var(--bad)');
      try { jobNote(_bad, 'bad'); } catch (e2) { /* 同上 */ }
      // P142：这句话也得留在详情里。顶部提示条一刷新就没了，而"上次为什么没成"
      // 恰恰是下次进来第一个要问的。只留这一条任务的一条，不攒账（探活账已经有历史）。
      // P143：账落盘，刷新之后还在。
      if (!S.voxFail) voxFailLoad();
      S.voxFail[String(jid)] = {
        at: voxFailNow(),
        bad: (_k === 'engine_offline' ? '语音引擎没通（不是片子的问题）' : '重合成没成'),
        verdict: _vd, advice: _adv, msg: _m,
      };
      voxFailSave();
      // 失败也要重画一次详情：那一行「上次没成」就是在这时候才被画出来的。
      // 不重画的话，人看见的是旧的旁白格，得自己再点开一次才看得到原因。
      try { await openDetail(jid, true); } catch (e3) { /* 详情打不开也不影响回执已给出 */ }
    }
  }

  function renderCodevDetail(d) {
    const job = d.job || {}, ed = d.edit || {}, fm = d.frames || {}, rp = d.report || {}, fin = d.final || {};
    const ct = d.contact || null, au = d.audio || null;
    // P119：旁白（C7）。后端把 audio/voice.json 摘要放在 d.voice，一并兜底读 report.info.voice，
    // 两处都有时以后者为准（报告是"这一次合成"的结论，voice.json 可能是上一轮的）。
    const vo = ((rp.info && rp.info.voice) || d.voice || null);
    // P120：念法（每镜念什么）。三态表由后端按镜表逐镜算，被清成"不念"的镜也在里面——
    // 只显示 voice.json 的 lines 的话，那一镜就彻底从页面上消失了，人再也改不回来。
    const vtRows = Array.isArray(d.voice_text_rows) ? d.voice_text_rows : [];
    const vtN = vtRows.filter((r) => r.state !== 'auto').length;
    const vtState = { auto: ['自动', 'var(--fg3)'], set: ['改过', 'var(--accent)'],
      off: ['不念', 'var(--fg3)'] };
    const vtextBlock = vtRows.length ? `<details style="margin-top:10px"${vtN ? ' open' : ''}>
      <summary style="cursor:pointer;font-size:12.5px">念法：每镜念什么
        <span style="color:var(--fg3)"> · ${vtRows.length} 镜有字 · <span id="vtCnt" style="color:var(--accent)">${vtN ? `改过 ${vtN} 镜` : ''}</span>
        · 自动抽句只做机械拼接，缩写、数字、编号会念得别扭；在这儿改完存下，下次渲这一片就照这个念</span></summary>
      <div style="margin-top:8px">${vtRows.map((r) => {
        const st = vtState[r.state] || vtState.auto;
        return `<div style="display:flex;gap:6px;align-items:center;margin:5px 0">
          <span style="flex:none;width:56px;color:var(--fg3);font-size:12px">镜${r.i + 1}</span>
          <input id="vt${r.i}" value="${esc(r.text)}" maxlength="80" placeholder="留空 = 这一镜不念"
            style="flex:1;min-width:120px;background:var(--bg2);border:1px solid var(--line);color:var(--fg);border-radius:6px;padding:4px 7px;font-size:12.5px">
          <span id="vts${r.i}" style="flex:none;width:34px;font-size:12px;color:${st[1]}">${st[0]}</span>
          <button class="btn sm" onclick="LanesUI.saveVoiceText('${esc(job.id || '')}',${r.i},this)">存</button>
          <button class="btn sm ghost" onclick="LanesUI.saveVoiceText('${esc(job.id || '')}',${r.i},this,true)">自动</button>
        </div>`; }).join('')}
        <div id="vtMsg" style="margin-top:4px;font-size:12px;color:var(--fg3)"></div>
        <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin-top:8px;
                    padding-top:8px;border-top:1px dashed var(--line)">
          <span style="color:var(--fg3);font-size:12px">跨片搬：</span>
          <input id="vtTplName" class="tpl-name" placeholder="起个名存成模板（如：木鱼第一季念法）"
                 style="width:220px" title="把这一片这一整张念法表存进模板库，下一片能直接套">
          <button class="btn sm" onclick="LanesUI.saveVoiceTpl('${esc(job.id || '')}',this)">存成模板</button>
          <select id="vtTplPick" title="模板库：只搬「这些字怎么念」，不搬音色与语速"
                  style="max-width:260px;background:var(--bg2);border:1px solid var(--line);
                         color:var(--fg);border-radius:6px;padding:3px 6px;font-size:12px">
            <option value="">套模板…</option>
          </select>
          <button class="btn sm ghost" onclick="LanesUI.applyVoiceTpl('${esc(job.id || '')}',this,true)">套上</button>
          <span id="vtTplMsg" style="font-size:12px;color:var(--fg3)"></span>
        </div>
      </div>
    </details>` : '';
    // 念法块的模板下拉要在块渲染进 DOM 之后才能填（现在还在拼字符串）。
    // 用 setTimeout 0 而不是渲染尾部统一挂钩子：这一块的模板是可选能力，
    // 它读失败不该拖累整屏渲染。
    if (vtRows.length && job.id) setTimeout(() => { try { loadVoiceTpl(job.id); } catch (e) {} }, 0);
    // P129：这几轮到底改了哪儿。P128 只在列表行挂"末次改动"，详情页还是只有
    // "改过没有"（末次改动那一条）。改表改到第五轮时，人真正的问题是
    // "我都在哪些镜上动过什么"——所以给最近 20 条，一行一条：时刻 / 镜 / 字段旧→新。
    // 三态要说清楚：没有账文件（P128 前建的 run）/ 有账但空 / 有记录。
    const elogBlock = (() => {
      if (d.edit_log_has === false) {
        return `<div style="margin-top:10px;font-size:12px;color:var(--fg3)">
          改动日志：这一片建于改动记账之前，没有账文件——不是改了没记，是当时没记。</div>`;
      }
      const rows = Array.isArray(d.edit_log) ? d.edit_log : [];
      if (!rows.length) {
        return `<div style="margin-top:10px;font-size:12px;color:var(--fg3)">
          改动日志：还没有改过任何镜头（账在 run 目录的 edit_log.json）。</div>`;
      }
      const cut = function (s) {
        s = String(s == null ? '' : s);
        return s.length > 26 ? s.slice(0, 26) + '…' : s;
      };
      const one = function (e) {
        const at = String(e.at || '').replace(/^\d{4}-/, '');   // 年份省掉，一屏更窄
        const shot = Number(e.shot);
        const fs = (e.fields && typeof e.fields === 'object') ? e.fields : {};
        const kv = Object.keys(fs).map(function (k) {
          const f = fs[k] || {};
          return `<span style="color:var(--fg3)">${esc(k)}</span> `
            + `<span style="color:var(--bad)">${esc(cut(f.old))}</span> → `
            + `<span style="color:var(--okc)">${esc(cut(f.new))}</span>`;
        }).join('；') || `<span style="color:var(--fg3)">${esc(e.patch || '改表')}</span>`;
        return `<div style="display:flex;gap:8px;margin:3px 0;font-size:12px;line-height:1.5">
          <span style="flex:none;width:88px;color:var(--fg3)">${esc(at)}</span>
          <span style="flex:none;width:46px;color:var(--accent)">${Number.isFinite(shot) && shot > 0 ? ('镜' + shot) : '整片'}</span>
          <span style="flex:1;min-width:0">${kv}</span>
        </div>`;
      };
      return `<details style="margin-top:10px">
        <summary style="cursor:pointer;font-size:12.5px">改动日志：最近 ${rows.length} 条
          <span style="color:var(--fg3)"> · 一行一条（时刻 / 镜 / 字段 旧→新），点开看这几轮都动过哪儿</span></summary>
        <div style="margin-top:6px;max-height:260px;overflow:auto">${rows.map(one).join('')}</div>
      </details>`;
    })();
    // P93：采样表（每镜 1 帧）。门停在它上面，所以等门时页面上必须有这张图——
    // 只给整段接触表，等门的人看到的是"没拼（C3 没跑到）"，等于看不见东西就被要求点头。
    const cs = d.contact_sample || null;
    const csReady = !!(cs && cs.jpg_url);
    // P120：接触表按镜折。整张图仍然保留（门要的是"整段一眼"），但找某一镜不再靠滚：
    // 按 contact.json 的 cols/tile/label_h 把每格裁出来，一镜一块，点镜号展开那一块。
    // 为什么用 CSS 裁，不按镜重出一张张图：整图已经在盘上、也已经过门，重出等于再造一份
    // 会和整图对不上的证据；裁只是"看同一张图的另一处"，不可能对不上。
    const ctCells = (ct && Array.isArray(ct.cells)) ? ct.cells : [];
    const ctTile = (ct && Array.isArray(ct.tile) && ct.tile.length === 2) ? ct.tile : null;
    const ctFold = (ct && ct.jpg_url && ctTile && ctCells.length) ? (() => {
      const tw = Number(ctTile[0]) || 0, th = Number(ctTile[1]) || 0;
      const lh = (ct.label_h != null ? Number(ct.label_h) : 46) || 0;
      const cols = Number(ct.cols) || 1;
      const sheetW = tw * cols;
      const bad = new Set((ct.missing || []).map((x) => Number(x && x.i)));
      const dup = new Set((ct.dupes || []).map((x) => Number(x && x.i)));
      return `<details id="ctFold" style="margin-top:10px">
        <summary style="cursor:pointer;font-size:12.5px">按镜看：${ctCells.length} 块 · 点镜号展开那一块（默认只展开第一块）
          <span style="color:var(--fg3)"> · 一格一镜，图就是上面那张整图裁下来的，不是另出的</span></summary>
        <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin:8px 0 2px">
          <button class="btn sm ghost" type="button" onclick="LanesUI.ctOnlyBad(this)"
                  title="缺帧 / 跟上镜几乎一样的那几块展开，其余折起">只展开出问题的</button>
          <button class="btn sm ghost" type="button" onclick="LanesUI.ctExpandAll(this,false)">全折起</button>
          <span id="ctOnlyMsg" style="font-size:12px;color:var(--fg3)"></span>
        </div>
        <div style="margin-top:8px">${ctCells.map((c, k) => {
          const col = k % cols, row = Math.floor(k / cols);
          const x = col * tw, y = row * (th + lh);
          const bits = [];
          if (c.idx != null) bits.push('帧 ' + c.idx);
          if (c.dur != null) bits.push(Number(c.dur).toFixed(2) + 's');
          if (c.dist_prev != null) bits.push('与上镜差 ' + c.dist_prev);
          const missI = bad.has(Number(c.i));
          const dupI = dup.has(Number(c.i));
          const flag = missI ? '<span class="bad">缺帧</span>'
            : (dupI ? '<span class="warn">跟上镜几乎一样</span>' : '');
          const cbad = (missI || dupI) ? '1' : '0';
          return `<details${k === 0 ? ' open' : ''} data-cti="${esc(c.i)}" data-ctbad="${cbad}" style="margin:4px 0">
            <summary style="cursor:pointer;font-size:12.5px">镜${c.i || (k + 1)}
              <span style="color:var(--fg3)"> · ${esc(c.type || '—')}${bits.length ? ' · ' + bits.join(' · ') : ''}</span>
              ${flag}</summary>
            <div style="position:relative;width:${tw}px;max-width:100%;height:${th}px;overflow:hidden;
                        border:1px solid var(--line);border-radius:6px;margin-top:6px">
              <img src="${esc(ct.jpg_url)}" alt="镜${c.i || (k + 1)}"
                   style="position:absolute;left:${-x}px;top:${-y}px;width:${sheetW}px;max-width:none">
            </div>
          </details>`; }).join('')}
          <div style="margin-top:4px;font-size:12px;color:var(--fg3)">整张还在上面那个框里，要给整段一眼时看那张。</div>
        </div>
      </details>`; })() : '';
    const nf = (v) => (v === null || v === undefined || v === '' ? '—' : Number(v).toFixed(2));
    const shots = ed.shots || [];
    // P126：「改这镜」要知道"在改哪一版"——把这一屏的表挂住，行上的铅笔才有对象。
    codevOneDoc = { jid: String(job.id || ''), doc: ed };
    const okRep = rp.ok === true;
    const problems = (rp.problems || []).filter(Boolean);
    const warns = (rp.warnings || []).filter(Boolean);
    const jobErrs = (job.errors || []).filter(Boolean);
    const dur = (rp.metrics || {}).mp4_sec || fin.dur || fin.sec || null;
    // P91：试片。两个数都写：这条多长、整段本来多长——只写前者等于把"被截过"这件事藏了
    const pv = Number(ed.preview_sec || job.preview_sec || 0) || 0;
    const pvOf = Number(ed.preview_of || job.preview_of || 0) || 0;
    const finName = fin.name || job.final_name || (pv ? 'preview.mp4' : 'E01.mp4');

    const probBlock = (problems.length || warns.length || jobErrs.length) ? `
      <div class="qc ${(problems.length || jobErrs.length) ? 'bad' : 'warn'}" style="margin-top:12px">
        <div class="qc-h">🚨 这条片子的问题 <span class="grow"></span>
          <span>${(problems.length || jobErrs.length)
            ? (problems.length + jobErrs.length) + ' 项不合格' : warns.length + ' 项提醒'}</span></div>
        <ul class="qc-list ${(problems.length || jobErrs.length) ? 'bad' : ''}">
          ${jobErrs.map(x => '<li>' + esc(x) + '</li>').join('')}
          ${problems.map(x => '<li>' + esc(x) + '</li>').join('')}
          ${warns.map(x => '<li>△ ' + esc(x) + '</li>').join('')}
        </ul>
      </div>` : '';

    // P113：画面到底在不在动。以前 C6 只验"时长对不对"，一条从头到尾不动的片子
    // 也能算合格；现在 C6 出片后沿成片逐帧量进度条，结论落进 report.metrics.hud。
    // 条的位置要写出来——代码生成支路的条离底五十多像素、从第 92 列起，
    // 不标位置的话，看到"条全长 896px"会以为条该有 1080 宽。
    const hud = (rp.metrics || {}).hud || null;
    const hd = (v, d) => (v === null || v === undefined ? '—' : (d === undefined ? v : Number(v).toFixed(d)));
    const hudBlock = hud ? `
      <div class="qc ${hud.verdict === 'ok' ? '' : 'bad'}" style="margin-top:12px">
        <div class="qc-h">🎞 画面在动吗 <span class="grow"></span>
          <span>${hud.verdict === 'ok' ? '<span class="ok">在动</span>'
            : '<span class="bad">' + esc(hud.verdict || '判不了') + '</span>'}
            · 沿成片逐帧量了 ${hd(hud.samples)} 个点</span></div>
        <div class="meta-row" style="margin-top:4px">
          <span class="k">量条用的带子</span><span>离底 ${hd(hud.bar_off)}px · 高 ${hd(hud.bar_h)}px
            · 从第 ${hd(hud.bar_left)} 列起 · 全长 ${hd(hud.bar_full_px)}px
            ${String(hud.probe_widths || '').indexOf('span') === 0
              ? '<span style="color:var(--fg3)">（按左边距量跨度；不是「条顶离底多少」，条顶看下一行版面里的 y）'
                + (hud.probe_widths === 'span_sub' ? ' · 面积法：条右端的过渡像素按覆盖率折成小数，宽度是浮点，逐帧台阶读得出来' : '')
                + '</span>'
              : '<span style="color:var(--fg3)">（从第 0 列量）</span>'}</span>
        </div>
        <div class="meta-row">
          <span class="k">走没走</span><span>首帧 ${hd(hud.width_first)}px → 末帧 ${hd(hud.width_last)}px
            · 填 ${hd(hud.fill_pct, 1)}%（要 ≥97）· 推进 ${hd(hud.rate_ratio === null || hud.rate_ratio === undefined ? null : hud.rate_ratio * 100, 1)}%（要 ≥90）</span>
        </div>
        <div class="meta-row">
          <span class="k">卡不卡</span><span>最大跳变 ${hd(hud.max_jump_px)}px = ${hd(hud.max_jump_steps, 2)} 帧步长（要 ≤3）
            · 冻住 ${hd(hud.frozen)}/${hd(hud.frozen_cmp)} 个逐帧比对（${hd(hud.frozen_pct, 1)}%，上限 ${hd(hud.frozen_max_pct, 0)}%）
            ${hud.back_steps ? ' · <span class="bad">往回倒了 ' + hud.back_steps + ' 次</span>' : ''}</span>
        </div>
        <div class="meta-row">
          <span class="k">尺子</span><span>${esc(hud.params_line || '')}
            · 量化 ${hd(hud.quant_px, 1)}px
            · 底色 ${hd(hud.bg, 0)} vs 条 ${hd(hud.hi, 0)}（对比 ${hd(hud.contrast, 0)}，阈值 ${hd(hud.thr, 0)}）</span>
        </div>
        ${(() => {
          // P113：响度。和画面一样，这一趟 C6 才第一次量——以前只有口播支路量。
          // 区间内写「区间内」，区间外写「偏轻/偏响」并给一句人话；静音占位时整行不出现。
          const ld = (rp.metrics || {}).loud;
          if (!ld || ld.lufs === null || ld.lufs === undefined) return '';
          const v = ld.verdict === 'ok' ? '<span class="ok">区间内</span>'
            : (ld.verdict === 'quiet' ? '<span class="warn">偏轻</span>'
              : (ld.verdict === 'loud' ? '<span class="warn">偏响</span>' : '—'));
          const rg = Array.isArray(ld.range) ? `（目标 ${ld.target}，区间 ${ld.range[0]}…${ld.range[1]}）` : '';
          return `<div class="meta-row">
            <span class="k">响度</span><span>${hd(ld.lufs, 2)} LUFS ${v}${rg}
              · 真峰 ${hd(ld.tp, 2)} dBTP${(typeof ld.tp === 'number' && ld.tp > -1.0)
                ? ' <span class="bad">（超过 −1.0，平台二次压缩会削波）</span>' : ''}
              · 动态范围 ${hd(ld.lra, 1)}
              ${ld.hint ? '<span style="color:var(--warn)"> · ' + esc(ld.hint) + '</span>' : ''}</span>
          </div>`;
        })()}
        ${(() => {
          // P159 成片体检：黑帧 / 静音段 / 音画时长差 / 低频长音。
          // 与口播共用 lanes/mediacheck.py 的同一套阈值，两条支路的结论才能横着比。
          const md = (rp.metrics || {}).media;
          if (!md || !md.exists) return '';
          const bk = md.black || {}, si = md.silence || {}, hm = md.hum || {};
          const fmt = (xs) => (xs || []).slice(0, 3)
            .map((s) => `第 ${Number(s.start).toFixed(1)}s 起 ${s.dur === null || s.dur === undefined ? '到片尾' : Number(s.dur).toFixed(1) + 's'}`)
            .join('、');
          const badBlack = Number(bk.longest) >= 0.8;
          const badSil = Number(si.longest) >= 3;
          return `<div class="meta-row">
            <span class="k">成片体检</span><span>
              黑帧 ${hd(bk.total, 1)}s（最长 ${hd(bk.longest, 1)}s${bk.n ? '：' + esc(fmt(bk.spans)) : ''}）${badBlack ? ' <span class="bad">判缺陷</span>' : ''}
              · 静音 ${hd(si.total, 1)}s（最长 ${hd(si.longest, 1)}s${si.n ? '：' + esc(fmt(si.spans)) : ''}）${badSil ? ' <span class="bad">判缺陷</span>' : ''}
              · 音画差 ${hd(md.av_diff, 2)}s
              · 过零率 ${hd(hm.zcr, 3)}${hm.hum ? ' <span class="bad">（像一直嗡：配乐盖过了旁白）</span>' : ''}
            </span></div>`;
        })()}
        ${(() => {
          // P160：这一版用哪套主题。配色从 P84 起就在（三套），但页面上从没写过——
          // "这条看着跟上次不一样"到底是换了主题还是改了表，原来得去翻报告才知道。
          const st = (rp.info || {}).style;
          if (!st) return '';
          const cn = { dark: '深色', light: '浅色', warm: '暖色', cool: '冷色', mono: '单色', night: '夜色' };
          return `<div class="meta-row"><span class="k">主题</span><span style="margin-left:6px"><b>${esc(String(st))}</b>${
            cn[st] ? ' · ' + cn[st] : ''}<span style="color:var(--fg3)">（换主题在剪辑表上方那个下拉里，换完要重新渲一遍才生效）</span></span></div>`;
        })()}
        <div class="meta-row" id="mediaBlock" style="margin-top:4px" data-jid="${esc(job.id || '')}">
          <span class="k">体检账</span><span id="mediaRec" style="margin-left:6px">结论已落 final_checks.json；门限在 config/media_check.json，改完点右边按新门限量一遍（不重渲、不改报告）</span>
          <button class="ghost" type="button" id="mediaAgain"
            title="按现在门限重新量这条成片：只读成片、只写 final_checks.json，不重渲、不改报告">重新体检</button>
        </div>
        ${(fm.geom) ? `<div class="meta-row">
          <span class="k">版面</span><span>条顶 y=${hd(fm.geom.hud_y)} · 内容可用底边 y=${hd(fm.geom.content_bottom)}
            · 底部安全区 ${hd(fm.geom.safe_bottom)}px（${fm.geom.kind === 'portrait' ? '竖屏 短边20%' : '横屏 短边8.5%'}）
            ${Number(fm.geom.overlap_n) > 0
              ? ' · <span class="bad">有内容压到条上 ' + fm.geom.overlap_n + ' 次（最多越过 ' + hd(fm.geom.overlap_worst) + 'px）</span>'
              : ' · <span class="ok">没有内容压条</span>'}
            ${fm.geom.hud_h ? ` · 条高 ${hd(fm.geom.hud_h)}px（${fm.geom.hud_h_mode === 'side' ? '按短边' : '按画面高'}）` : ''}</span>
        </div>` : ''}
        ${(fm.geom) ? `<div class="meta-row" id="nosplitBox">
          <span class="k">补词</span><span>自动补了 ${Number(fm.geom.nosplit_n) || 0} 个
            <span id="nosplitBlockedN">${Number(fm.geom.nosplit_blocked_n)
              ? `· <span style="color:var(--fg3)">已不收 ${Number(fm.geom.nosplit_blocked_n)} 个</span>` : ''}</span>
            <span id="nosplitChips">${(fm.geom.nosplit_added || []).map((w) => `<button class="ghost nosplit-drop" type="button"
               style="font-size:12px;padding:1px 6px;margin:0 4px 2px 0"
               data-word="${esc(w)}"
               title="这一片不收「${esc(w)}」这个词：下次渲这一片时生效，已经渲过的帧不会自己重画"
               onclick="LanesUI.dropNosplit('${esc(job.id)}', this.dataset.word, this)">✕ ${esc(w)}</button>`).join('')}</span>
            <span style="color:var(--fg3)">点词上的 ✕ 就不收它（下次渲染生效）</span>
            <span id="nosplitTail"></span></span>
        </div>
        <div class="meta-row" id="nosplitFromRow">
          <span class="k">抄名单</span><span>从另一片抄：<input id="nosplitFrom" type="text"
             placeholder="那一版的任务号" spellcheck="false" autocomplete="off"
             style="width:140px;font-size:12px;padding:1px 6px;background:var(--bg2);color:var(--fg);border:1px solid var(--line);border-radius:4px"
             onkeydown="if(event.key==='Enter'){LanesUI.copyNosplit('${esc(job.id)}', null)}"
             ><button class="ghost" type="button"
             style="font-size:12px;padding:1px 6px;margin-left:4px"
             onclick="LanesUI.copyNosplit('${esc(job.id)}', this)">抄过来</button>
            <span style="color:var(--fg3)"> 一套素材连着切好几片时，第一片点掉的那几个词不用第二片再点一遍（只并、不覆盖）</span></span>
          <span id="nosplitCopyTail"></span>
        </div>
        <div id="nosplitSrcBox" style="margin:6px 0 0"></div>` : ''}
        ${(hud.warnings || []).map(x => '<div class="meta-row" style="color:var(--warn)">△ ' + esc(x) + '</div>').join('')}
        ${hud.error ? '<div class="meta-row" style="color:var(--bad)">✗ ' + esc(hud.error) + '</div>' : ''}
      </div>` : '';

    // 逐镜表：镜头类型 + 起止 + 这一镜"里面写了什么"的一句话摘要。
    // 摘要不是给人读细节的，是让人一眼看出"表里第 3 镜是不是我以为的那个第 3 镜"。
    // P126：摘要函数提到模块级（cvBrief）——「改这镜」的回话也要用同一份口径。
    const brief = cvBrief;
    // P126：「改这镜」。铅笔在每一行——点它只填一个字段，镜号清单（touched）由页面给，
    // 不靠模型自己说"我改了哪几镜"。这样"只改第 3 镜"从"大概率"变成"一定"：
    // 模型就算顺手重写了别处，也会被后端按清单整镜还原。
    const shotRows = shots.map((s, i) => `<tr>
        <td style="width:40px;color:var(--fg3)">${i + 1}</td>
        <td style="width:74px">${esc(s.type || '')}</td>
        <td style="width:132px;color:var(--fg3)">${nf(s.t0)}–${nf(s.t1)}s</td>
        <td style="width:64px">${nf(s.dur)}s</td>
        <td style="font-size:12px">${esc(brief(s))}</td>
        <td style="width:66px"><button class="ghost" type="button"
            style="font-size:12px;padding:1px 6px"
            onclick="LanesUI.tweakOne('${esc(job.id || '')}', ${i + 1})"
            title="只改这一镜：填一个字段，镜号清单由页面给，别的镜一律按上一版还原">改这镜</button></td>
      </tr>`).join('');

    const v = fin.mp4_url
      ? `<video id="codevPlayer" controls preload="metadata" src="${esc(fin.mp4_url)}"
             style="width:100%;max-height:58vh;background:#000;border-radius:8px"></video>`
      : `<div class="report ${job.status === 'failed' ? 'bad' : ''}">
           ${job.status === 'running' ? '还在渲，成片要等 C6 合成完才出现。' : '还没有 final/' + esc(finName) + '。'}
         </div>`;

    // P123：导分轨。导的不是剪映工程——是三条轨 + 一张按秒对齐的清单 + 一段怎么摆的说明。
    // 剪映的工程格式没有公开规范，凭记忆拼出来的工程在剪映里多半打不开，
    // 而"看起来导出成功、剪映里是空的"比"根本没这个按钮"更坏。
    const expBlock = fin.mp4_url ? `
      <div style="margin-top:10px;display:flex;gap:10px;align-items:center;flex-wrap:wrap">
        <button class="btn" type="button" onclick="LanesUI.exportTracks('${esc(job.id || '')}',this)"
                title="把配乐 / 音效 / 旁白三条轨 + 按秒对齐的清单导到产出目录的 export/，在剪映里照着摆就能用">⬇ 导分轨（给剪映）</button>
        <button class="btn" type="button" onclick="LanesUI.zoomShot('${esc(job.id || '')}',this)"
                title="从成片里抽一帧、裁一块原像素给你看：4K 与 1080 的差别一眼就能判，不做插值放大">🔍 裁一块看清晰度</button>
        <span class="meta-row" id="expMsg"></span>
      </div>
      <div id="zoomBox" style="margin-top:8px" hidden></div>` : '';

    // P92：确认门的页面。三件事必须能看出来：门开没开、现在是不是在等、点了没有。
    // 「在等」时按钮是唯一出路——没有按钮的门，就是把任务锁在屋里。
    const g = d.gate || {};
    const gWait = Number(g.wait_sec || 0) || 0;
    // P93：门看的是哪张表，页面上要说清。"采样表"= 每镜 1 帧，整段一帧都没渲；
    // "整段表"= 旧的退路（渲完了才停）。这两个的分量差 90 秒和 756 帧，不能含糊。
    const gSheet = g.sheet === 'sample' ? '采样表（每镜 1 帧，整段还没渲）'
      : (g.sheet === 'full' ? '整段接触表（渲染已完成）' : '还没有表');
    const gFrames = Number(g.rendered_frames || 0) || 0;
    // P95：门因改表续期过几次。这句话要说在"最多等多少秒"旁边——
    // 不说的话，改了三次的人会以为那个 600 秒还从开门算起。
    const gRenew = Number(g.renewals || 0) || 0;
    // 这句话单拎出来算，塞进模板里写三元嵌套太容易把括号写歪（本批就写歪过一次）。
    const gSentence = g.waiting
      ? ('门停在' + gSheet + '上，没合成、没配音；整段已经渲了 ' + gFrames
         + ' 帧。看完表点左边按钮；不点就按"不烧"结束'
         + (gWait ? ('（这一轮最多等 ' + gWait + ' 秒'
                     + (gRenew ? '，已续期 ' + gRenew + ' 次' : '') + '）') : '') + '。')
      : (g.confirmed ? '这条门已经点过头了，接着往下跑了。'
        : (g.state === 'timeout'
          ? ('等超时了：没点确认 → 整段一帧没烧（盘上 ' + gFrames + ' 帧）。重提一次、这次早点看表。')
          : ('这道门开着，等它渲到' + gSheet + '就会停下来。')));
    const gExitTxt = { confirm: '确认放行', timeout: '等超时', cancel: '取消' };
    const gRev = Number(g.rev || 0) || 0;
    const gLed = g.ledger || null;
    // P94：改一镜的入口。哪一镜的"关键文字"是哪一项，由镜头类型决定——
    // 给 quote 递一个 title 输入框，人改完不会生效（那一镜根本不画 title）。
    const KEY_FIELD = { title: 'title', kpi: 'cap', bars: 'title', line: 'title',
      steps: 'title', quote: 'text' };
    const patchRows = (g.can_patch ? shots : []).map((s, i) => {
      const k = KEY_FIELD[s.type] || 'title';
      const val = s[k] === null || s[k] === undefined ? '' : String(s[k]);
      // P96：按钮旁边写"改这镜会重采几镜"。越靠前的镜越贵（后面的全都要跟着重采），
      // 这个数不写出来，人只能靠猜，而猜错的代价是几十秒。
      const im = (g.patch_impact || [])[i] || null;
      const imTxt = (im && im.total)
        ? `动 ${im.resampled}/${im.total} 镜`
        : '';
      return `<tr>
        <td style="color:var(--fg3)">${i + 1}</td>
        <td>${esc(s.type || '')}</td>
        <td><input id="pv-${i}" value="${esc(val)}" style="width:100%"></td>
        <td><input id="pd-${i}" value="${Number(s.dur || 0).toFixed(1)}" style="width:100%"></td>
        <td style="white-space:nowrap">
          ${imTxt ? `<span class="meta-row" title="改这一镜要重采 ${im.resampled} 镜（第 ${i + 1} 镜到第 ${im.total} 镜），前面 ${i} 镜复用" style="margin-right:6px">${imTxt}</span>` : ''}
          <button class="btn" type="button" onclick="LanesUI.patchShot('${esc(job.id)}',${i + 1},'${k}')">改这一镜</button></td>
      </tr>`;
    }).join('');
    // 上一次改的结果要跨过"重画详情"活下来：openDetail 会把整块 DOM 换掉，
    // 只写在某个 div 里的话，人刷新完就看不到自己刚才改成了什么。
    const pn = S.patchNote && S.patchNote.id === job.id ? S.patchNote : null;
    const pnote = !pn ? '' : (pn.err
      ? `<div class="report bad" style="margin-top:8px">${esc(pn.err)}</div>`
      // P97：那句"门还在等确认"是当时的现场；人点了确认、片也出来了，它还挂在那儿就成了反话。
      : `<div class="report" style="margin-top:8px;color:var(--accent)">${esc(
          g.confirmed ? pn.text.replace('门还在等确认', '已确认，接着往下跑了')
                      : pn.text)}</div>`);
    // P95：最近一次改表的"改之前 / 改之后"。放在提示语下面——先读那句话，
    // 再看图；图是给"这一改到底变没变好"用的，不是给人一个个去找那一格的。
    const gCmp = g.compare_url || (pn && pn.cmp) || '';
    // P96：三格图不能还叫"改之前 / 改之后"——标题跟图里几格对上，人才不会数错版本。
    const cmpTitle = (Number(g.compare_panels || 0) >= 3)
      ? '这一镜第 1 版 / 上一版 / 现在（最近一次）'
      : '这一镜改之前 / 改之后（最近一次）';
    const cmpBlock = !gCmp ? '' : `<div style="margin-top:8px">
        <div class="meta-row" style="margin-bottom:4px">${cmpTitle}</div>
        <img src="${esc(gCmp)}" alt="改之前与改之后并排"
             style="width:100%;max-width:820px;border:1px solid var(--line);border-radius:8px">
      </div>`;
    // P131：并排画质（SSIM）挂在这儿。原话是「改完表就能立刻知道画质掉没掉」，
    // 但一条 run 目录里只留最后一次成片（final/E01.mp4），没有「上一版 mp4」可拿来
    // 跟新片比——所以不在详情页现算，改读长片基线那趟真并排留下来的账
    // （tests/lanes/long_baseline.py --compare 跑完会写 logs/long-baseline.json）。
    // 没有账就照实说没跑过，不拿"编码前后"那种假对比来充数。
    // 服务端把这份摘要挂在门块里（`gate.baseline`）——这一行本来就长在门块下面，
    // 放同一层少一层"字段在哪"的猜。两处都认，免得以后挪位置又断一次。
    const blSrc = d.baseline || g.baseline || null;
    const bl = (blSrc && blSrc.rows && blSrc.rows.length) ? blSrc : null;
    const blRows = bl ? bl.rows.filter((r) => r && r.ssim !== null
      && r.ssim !== undefined && Number(r.ssim) > 0) : [];
    const blBest = blRows.length
      ? blRows.slice().sort((a, b) => Number(b.ssim) - Number(a.ssim))[0] : null;
    // P132：先看"这条片子自己的上一版"。出片时会把上一版挪进 final/prev/（只留一小时），
    // 出片后当场算 SSIM 写进 codev_report.json 的 metrics.prev——
    // 这才是"这一改到底掉没掉画质"的直接答案；全局基线只是没跑并排时的兜底。
    // P132 补：codev 详情接口把 metrics 挂在 d.report.metrics 下（不是 d.metrics），
    // 原来那行读的是 d.metrics —— 真机上永远是 undefined，这一行一直退到全局基线。
    // 单测只验了"模板里有这句话"，验不出字段名对不对，这次是真机点开才发现的。
    const cmRec = (d.report && d.report.metrics) || d.codev_metrics
      || d.metrics || (g.metrics) || null;
    const prevRec = (cmRec && cmRec.prev) || null;
    let pvBlock = '';
    if (prevRec && prevRec.ssim !== null && prevRec.ssim !== undefined && Number(prevRec.ssim) > 0) {
      // P132 补：prev 可能是从同一个输出目录下**别的任务**复制来的（每次提交都新建
      // 任务目录，本目录第二次出片的情况很少），所以"上一版"这三个字不能一律套用。
      const pvFrom = prevRec.from_job
        ? `上一次出片（任务 ${esc(prevRec.from_job)}${prevRec.from_at ? ' · ' + esc(prevRec.from_at) : ''}）`
        : '上一版';
      // P133：留档口径照实说。以前这里硬写"prev 只留一小时"，但这一版可能填的是
      // off（出片即删）或 manual（30 天）——同一句话套在三种口径上就是三句假话。
      const _keep = String(prevRec.keep_mode || '');
      const pvKeep = _keep === 'off'
        ? '口径是出片即删，所以这一版的对照片没留下'
        : (_keep === 'manual'
          ? '口径是留 30 天，过几天回来还能翻到对照片'
          : 'prev 只留一小时，所以别指望明天还能翻到对比图');
      // P133：整片那个数只说"掉了没有"，这里跟上"掉在哪一镜"。
      // 但同表重渲（比如"这条挂了照原样再来一次"）逐镜都是 1.0000，那时点"第 1 镜"
      // 是假警报——所以先看是不是每一镜都一样，一样就说"实质没变"。
      const _worst = prevRec.worst || null;
      const _bsPre = (Array.isArray(prevRec.by_shot) ? prevRec.by_shot : [])
        .filter((r) => r && r.ssim !== null && r.ssim !== undefined);
      const _bsFlat = _bsPre.length > 0
        && _bsPre.every((r) => Number(r.ssim) >= 0.99995);
      const pvWorst = !(_worst && _worst.i) ? '' : (_bsFlat
        ? `<span style="color:var(--ok)"> · 逐镜都一样（${_bsPre.length} 镜），这一版实质没变</span>`
        : `<span style="color:var(--bad)"> · 掉得最多的是第 ${Number(_worst.i)} 镜（${Number(_worst.ssim).toFixed(4)}）</span>`);
      // P134：口径说的是"留多久"，但没人知道它占多少盘。一份 4K 整片 6 MB 级，
      // 实测 prev 里最多两份（试片 + 整片，同名字是覆盖写），所以这里报真数：
      // 「现占 X MB · N 份 / 上限 3 份」，超上限时被裁掉的名字也照实说。
      const _pdir = prevRec.dir || null;
      const _pMB = (Number((_pdir || {}).bytes || 0) / 1048576).toFixed(1);
      const _pN = Number((_pdir || {}).n || 0);
      const _pCap = Number((_pdir || {}).cap || 0);
      const _pTrim = (Array.isArray(prevRec.trimmed) ? prevRec.trimmed : []);
      // 「没记」不许说成「没有」：这条片是 P134 之前出的，账里根本没有 dir 这一格，
      // 那时 prev 里明明躺着对照片。写成"目录是空的"就是拿没算冒充没有——P132 那一课。
      const pvSize = !_pdir
        ? '；这条是早一版出的片，账里没记 prev 体积（重出一遍才有这个数）'
        : (_pN > 0
          ? `；prev 现占 ${_pMB} MB（${_pN} 份${_pCap ? ' / 最多留 ' + _pCap + ' 份' : ''}）`
            + (_pTrim.length ? `，这次裁掉了 ${esc(_pTrim.join('、'))}` : '')
          : '；prev 目录眼下是空的（对照片已被清掉或本来就取不到）');
      // 逐镜明细折叠着放：三镜片一眼能扫完，八镜片就会把这一行撑成一张表。
      // P134：每一镜做成可点——点了把成片播放器跳到这一镜起点（复用 P126-3 那个
      // `seekCodev`）。逐镜表原来只报"第 5 镜 0.9931"，人还得自己拖进度条去找第 5 镜；
      // 现在一眼能看出哪镜掉了，点一下就在耳朵边上。
      const _bs = Array.isArray(prevRec.by_shot) ? prevRec.by_shot : [];
      // P135：逐镜这一段花了多久、有没有因超预算停手。P134 放开到全镜以后，
      // 页面上只说"逐镜 8 镜全比"，没人知道这 8 镜值不值——真数在这儿：
      // 3 镜 1.2 秒，每镜约 0.4 秒，12 镜也就 5 秒级。有数才敢说"值得"。
      const _bsMs = Number(prevRec.by_shot_ms || 0);
      const _bsAll = Number(prevRec.by_shot_all || 0);
      const _bsDeg = !!prevRec.by_shot_degraded;
      const pvBsNote = _bsMs > 0
        ? `<span style="color:var(--fg3)"> · 逐镜这一段用掉 ${(_bsMs / 1000).toFixed(1)} 秒`
          + `（${_bs.length}${_bsAll && _bsAll !== _bs.length ? '/' + _bsAll : ''} 镜）</span>`
          + (_bsDeg
            ? `<span style="color:var(--warn)"> · 超预算提前停手：${esc(prevRec.by_shot_why || '')}</span>`
            : '')
        : '';
      const pvShotBlock = _bs.length ? `<details style="margin-top:4px">
          <summary style="cursor:pointer;color:var(--accent)">逐镜看（${_bs.length} 镜）${pvBsNote}</summary>
          <div class="meta-row" style="margin-top:4px">${_bs.map((r) => {
            const _t0 = Number(r.t0 || 0);
            const _txt = `第 ${Number(r.i)} 镜 ${_t0.toFixed(1)}s 起 ${Number(r.dur || 0).toFixed(1)}s · `
              + (r.ssim === null || r.ssim === undefined
                ? '<span style="color:var(--fg3)">比不了</span>'
                : `SSIM ${Number(r.ssim).toFixed(4)}`);
            return `<a href="javascript:void(0)" class="pv-seek"
              onclick="LanesUI.seekCodev(${_t0})"
              title="把成片跳到这一镜的起点（${_t0.toFixed(1)}s）听一下">${_txt}</a>`;
          }).join('<br>')}</div>
        </details>` : '';
      // P135：钉住这版 / 解钉。放在 prev 那句话尾巴上——人看着"1 份 / 最多留 3 份"
      // 决定"这一份要不要留着"的那一刻，按钮就在旁边。
      // 钉的状态要读**现读**的那三格（prev_pin_until / prev_pin_left / prev_pin_expired），
      // 不能只读 prevRec.pin：那是出片那一刻写进 codev_report.json 的快照，
      // 出片时还没钉，点完钉再开详情依旧写着"钉住这版 30 天"（真机踩过）。
      const _pinLive = (cmRec && cmRec.prev_pin_until)
        ? { until: String(cmRec.prev_pin_until || ''),
            days_left: Number(cmRec.prev_pin_left || 0),
            expired: !!cmRec.prev_pin_expired }
        : null;
      const _pin = _pinLive || prevRec.pin || null;
      const _pinnedNow = !!(_pin && !_pin.expired);
      const pvPin = _pN > 0
        ? ` · <a href="javascript:void(0)" class="pv-seek"
             onclick="LanesUI.pinPrev('${esc(job.id || '')}', ${_pinnedNow ? '0' : '30'})"
             title="${_pinnedNow
               ? '解钉：这一份不再受保护，下次清理时可以按上限裁掉'
               : '钉住：把 prev 里现存的成片保护 30 天，过期后仍按上限裁'}">${_pinnedNow
                 ? '解钉（已钉到 ' + esc(_pin.until || '') + '）'
                 : '钉住这版 30 天'}</a>`
        : '';
      pvBlock = `<div class="meta-row" style="margin-top:6px">
        并排画质：SSIM ${Number(prevRec.ssim).toFixed(4)}（这一版 vs ${pvFrom}）${pvWorst}
        <span style="color:var(--fg3)">· 出片时把对照片放到 final/prev/ 后当场算的，${pvKeep}${pvSize}${pvPin}</span>
      </div>${pvShotBlock}`;
    } else if (prevRec && prevRec.stashed === false) {
      pvBlock = `<div class="meta-row" style="margin-top:6px">
        并排画质：这一版没有上一版可比
        <span style="color:var(--fg3)">· ${esc(prevRec.why || '出片时 prev 目录里没有更早的成片（这是第一次出片，或上一版已过期清掉）')}</span>
      </div>`;
    } else if (prevRec && prevRec.ssim_why) {
      pvBlock = `<div class="meta-row" style="margin-top:6px">
        并排画质：这一版和上一版比不了
        <span style="color:var(--fg3)">· ${esc(prevRec.ssim_why)}</span>
      </div>`;
    }
    const blineBlock = pvBlock || `<div class="meta-row" style="margin-top:6px">
        并排画质：${blBest
          ? ('SSIM ' + Number(blBest.ssim).toFixed(4)
             + '（' + (Number(blBest.scale || 1) * 2) + 'K'
             + (blBest.hi ? ' 按镜 4K' : ' 整片') + '）')
          : '还没跑过两版并排，所以没有数'}
        <span style="color:var(--fg3)">· ${blBest
          ? (esc(bl.when || '') + ' 那趟并排留下的 · 同一张表、两个参数，比的是画质掉没掉')
          : '想有这一行：跑一次 tests/lanes/long_baseline.py --compare'}</span>
      </div>`;
    // P97：并排只给三格，改到第四版中间那两版就看不见了。这一块把这一镜留过的
    // 每一版都摆出来（折叠着，不占地方），要给"是不是改回去过"一个可查的答案。
    const gVers = Array.isArray(g.versions) ? g.versions : [];
    const verBlock = gVers.length > 1 ? `<details style="margin-top:8px">
        <summary style="cursor:pointer;color:var(--accent)">看全部 ${gVers.length} 版（第 ${g.versions_shot} 镜，从第一次改到现在）</summary>
        <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:6px">
          ${gVers.map((v) => `<img src="${esc(v.url)}" alt="第 ${v.ver} 版"
              title="第 ${v.ver} 版" style="width:150px;border:1px solid var(--line);border-radius:6px">`).join('')}
        </div></details>` : '';
    // P98：这一轮和上一轮的采样表并排——节奏变了没有，两张表一放就知道。
    const sampBlock = (g.sample_prev_url ? `<details style="margin-top:8px">
        <summary style="cursor:pointer;color:var(--accent)">和上一轮的采样表比一比（这一轮第 ${Number(g.sample_round || 1)} 轮 / 上一轮 ${Math.max(1, Number(g.sample_round || 1) - 1)}）</summary>
        <div style="display:flex;gap:10px;flex-wrap:wrap;margin-top:6px">
          <figure style="margin:0"><img src="${esc(g.sample_prev_url)}" alt="上一轮采样表"
            style="width:340px;border:1px solid var(--line);border-radius:6px">
            <figcaption class="meta-row">上一轮</figcaption></figure>
          <figure style="margin:0"><img src="${esc(g.sample_url || '')}" alt="这一轮采样表"
            style="width:340px;border:1px solid var(--line);border-radius:6px">
            <figcaption class="meta-row">这一轮</figcaption></figure>
        </div></details>` : '');
    // P98：门的总览——每一轮开门/改哪几镜/出口，一张图看完整条任务。
    const tlBlock = (g.timeline_url ? `<details style="margin-top:8px">
        <summary style="cursor:pointer;color:var(--accent)">门的总览（每一轮）</summary>
        <img src="${esc(g.timeline_url)}" alt="门的每一轮总览"
          style="width:100%;max-width:820px;margin-top:6px;border:1px solid var(--line);border-radius:8px">
      </details>` : '');
    // P99/P100/P101：续渲那句话按"为什么"分开说。嵌套三元写到五层就开始漏括号，
    // 索性先算好字符串再塞进模板——这一处已经写歪过一次。
    const gTotal = Number((g.frames || {}).frames || 0);
    const gPrevStart = Number(g.render_prev_start || 0);
    let whyBlock = '';
    if (g.render_why === 'none') {
      const whyNote = g.render_note || (Number(g.patches || 0) > 0
        ? '这一轮改完的内容和上一趟一模一样（柱子的值是占比，改到 0–1 以外不会生效）'
        : '每一镜都和上一趟一样，帧也齐');
      whyBlock = `<div class="meta-row" style="margin-top:6px;color:var(--ok)">这一趟<b>一帧没渲</b>：${esc(whyNote)}。</div>`;
    } else if (g.render_why === 'prefix') {
      whyBlock = `<div class="meta-row" style="margin-top:6px;color:var(--warn)">本来能续渲，被<b>前缀点数</b>打回整段：${esc(g.render_note || '起点之前的帧缺了')}。</div>`;
    } else if (g.render_why === 'stale') {
      whyBlock = `<div class="meta-row" style="margin-top:6px;color:var(--warn)">本来能续渲，被<b>前缀像素</b>打回整段：${esc(g.render_note || '前面那些帧的内容不是这一版画出来的')}。</div>`;
    } else if (g.render_why === 'scene') {
      const extra = (gPrevStart > 0 && gTotal > 0)
        ? `（这一趟得造 ${gTotal} 帧，上一趟只造了 ${gTotal - gPrevStart} 帧）` : '';
      whyBlock = `<div class="meta-row" style="margin-top:6px;color:var(--warn)">画帧的代码改过了，<b>整段重造</b>：${esc(g.render_note || '表没变，但画法变了')}${extra}。</div>`;
    } else if (g.render_why === 'full') {
      // P102：整段重造也可能是"起点算出来就是第 0 帧"（改了第 1 镜 / 盘上帧不齐）。
      // 只写"整段重造"等于没说，得把账里的那句原因一起摆出来。
      whyBlock = `<div class="meta-row" style="margin-top:6px">这一趟<b>整段 ${gTotal || ''} 帧全造</b>${g.render_note ? `：${esc(g.render_note)}` : '（没有可复用的前缀）'}。</div>`;
    } else if (Number(g.render_start || 0) > 0) {
      // P102：续渲前比过几个点、其中几个判不了，也要说出来——"查过了"和"查不了"不一样。
      const probeTxt = g.render_note
        ? ` <span style="color:${/判不了/.test(g.render_note) ? 'var(--warn)' : 'var(--fg3)'}">· ${esc(g.render_note)}</span>`
        : '';
      whyBlock = `<div class="meta-row" style="margin-top:6px">这次是从第 <b>${g.render_start}</b> 帧续渲的（改的是第 ${g.render_from_shot} 镜），前面那 ${g.render_start} 帧没重渲${g.render_saved_pct != null ? `，省 ${g.render_saved_pct}%` : ''}。${probeTxt}</div>`;
    }
    // P101：内核指纹常态化。不是只在"变了"的时候才说——平时就该能一眼看到现在跑的是哪一版画法。
    if (g.scene_sig) {
      const nowTxt = g.scene_sig_same
        ? '<span style="color:var(--ok)">· 与当前代码一致</span>'
        : (g.scene_sig_now
          ? `<span style="color:var(--warn)">· 当前代码是 <code>${esc(String(g.scene_sig_now).slice(0, 6))}</code>，下一趟会整段重造</span>`
          : '');
      whyBlock += `<div class="meta-row" style="margin-top:6px">画帧内核 <code>${esc(String(g.scene_sig).slice(0, 6))}</code> ${nowTxt}</div>`;
    }
    // P101：源表被迁移过（越界柱值写回 0–1）不能只留在 C1 那一步的说明里——跑完就查不到了。
    if ((g.migrations || []).length) {
      const mList = g.migrations.slice(-3).map(m =>
        `第 ${m.round} 轮：${(m.notes || []).join('、')}`).join('；');
      whyBlock += `<div class="meta-row" style="margin-top:6px;color:var(--warn)">源表迁移过 ${g.migrations.length >= 3 ? '至少 3' : g.migrations.length} 次（越界柱值写回 0–1）：${esc(mList)}</div>`;
    }
    // P103：帧号可点。账上写"第 120 帧对不上"，人只能信；能点开看那一帧，
    // 才叫"核过"。帧图目录由后端给（frames_url），前端只负责拼五位帧号。
    const frBase = String(g.frames_url || '');
    const frExt = String(g.frame_ext || 'jpg');
    const frameHref = (idx) => (frBase && idx !== null && idx !== undefined && idx !== '')
      ? `${frBase}${String(idx).padStart(5, '0')}.${frExt}` : '';
    const frameLink = (idx, label) => {
      const u = frameHref(idx);
      const t = label || ('第 ' + idx + ' 帧');
      // P104：带 data-frame，好让探活失败时把这一批链接统一退成纯文本。
      return u ? `<a href="${esc(u)}" target="_blank" rel="noopener" data-frame="1"
        style="color:var(--accent);text-decoration:underline">${esc(t)}</a>` : esc(t);
    };
    // P103：这一趟前缀比过哪几个点——一条条摆出来，不塞进一句话里。
    // "判不了"的点也摆，格式与"对"的点一样，只是标记不同；藏起来就等于假装查过。
    let probeBlock = '';
    const pChecked = Array.isArray(g.render_checked) ? g.render_checked : [];
    const pUnclear = Array.isArray(g.render_unclear) ? g.render_unclear : [];
    if (pChecked.length) {
      const cell = (c) => {
        const ok = c.ok;
        const mark = ok === true
          ? '<span style="color:var(--ok)">对上了</span>'
          : (ok === null || ok === undefined
            ? '<span style="color:var(--warn)">判不了</span>'
            : '<span style="color:var(--bad)">不一样</span>');
        // P113：比点可反查——帧号旁边写清"第几镜、第几秒"，再给一颗
        // 「只比这一点」的按钮：整批重比 22 个点要几十秒，只关心这一帧时不该被绑着等。
        const where = (c.shot != null)
          ? `第 ${c.shot} 镜 · ${Number(c.t).toFixed(2)}s` : '—';
        const one = (c.idx !== null && c.idx !== undefined)
          ? `<button class="ghost" type="button" style="font-size:12px;padding:1px 6px"
               onclick="LanesUI.probeOne('${esc(job.id)}',${Number(c.idx)})"
               title="只探这一帧（其余不动），结论照样落盘">只比这点</button>` : '';
        return `<tr><td>${frameLink(c.idx)}</td>
          <td style="color:var(--fg3);width:150px">${esc(where)}</td>
          <td style="width:86px">${mark}</td>
          <td style="width:70px;color:var(--fg3)">${c.grad != null ? esc(String(c.grad)) : '—'}</td>
          <td style="width:92px">${one}</td></tr>`;
      };
      probeBlock = `<details style="margin-top:8px" open>
        <summary style="cursor:pointer;color:var(--accent)">这一趟比过 ${Number(g.render_checked_n || pChecked.length)} 个点${pUnclear.length ? `，其中 ${pUnclear.length} 个判不了` : ''}</summary>
        ${/* P107：探活从"进详情自动跑一次"变成"随时能再跑一次"。
              帧目录被清理、任务被挪走以后，页面不会自己再验；给个按钮 + 上次探的时间，
              人才知道"现在这句'打不开'是几分钟前的，还是这一屏的空话"。 */''}
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-top:6px">
          <button class="btn" type="button" onclick="LanesUI.probeNow('${esc(job.id)}')"
            title="重新取一遍这几帧的图，验证链接还开得开；结论会落盘，列表行说同一句话">🔍 再探一次</button>
          <span class="meta-row" id="probeAliveAt">${aliveAtText(job.id)}</span>
        </div>
        ${/* P112：这一趟比的到底是哪几帧。门里人盯着看的那一帧就在这份清单里——
              看过的和查过的是同一批，才敢说"我查过你看到的那一帧"。
              清单（出片后逐点比对用）和上面这一屏探活抽的点不是一回事：探活只摸几帧看
              链接开不开得开，清单是 22 点的全集。两句必须分开说，否则"比过 4 个点"和
              "按清单比 22 个点"摆在一起像自相矛盾。 */''}
        ${(() => {
          const pk = (g && typeof g.probe_picks === 'object') ? g.probe_picks : null;
          if (!pk || !Number(pk.n)) return '';
          const head = Array.isArray(pk.first) && pk.first.length
            ? `（头几个：第 ${pk.first.map((x) => Number(x)).join('、')} 帧）` : '';
          return `<div class="meta-row" style="margin-top:6px">出片后逐点比对的清单一共 ${Number(pk.n)} 个点${head}${
            pk.at ? `，落在 ${esc(String(pk.at))}` : ''}。上面这一屏探活只是从里面摸了几帧看链接通不通。
            清单里含每镜门里那一帧——看过的和查过的是同一批。</div>`;
        })()}
        <table class="cues" style="margin-top:6px">
          <thead><tr><th style="width:120px">帧（可点开看）</th><th style="width:150px">哪一镜 / 第几秒</th>
            <th style="width:86px">结果</th><th style="width:70px">结构度</th><th style="width:92px">单独验</th></tr></thead>
          <tbody>${pChecked.map(cell).join('')}</tbody>
        </table>
        ${pUnclear.length ? `<div class="meta-row" style="margin-top:6px;color:var(--warn)">判不了 = 那几帧基本同色，指纹算两次都可能不同。不按"对"算，也不按"错"算——这一镜中间到底换没换，得靠人眼。</div>` : ''}
      </details>`;
    }
    // P103：每镜抽了几个点。抽点按镜长自适应以后，"这镜抽 3 个、那镜抽 8 个"是正常的，
    // 不写出来会被当成漏抽。
    const pPlan = Array.isArray(g.probe_plan) ? g.probe_plan : [];
    const pCap = (g.probe_cap && typeof g.probe_cap === 'object') ? g.probe_cap : {};
    if (pPlan.length) {
      const rows = pPlan.map(r => `<tr>
        <td style="width:40px;color:var(--fg3)">${r.shot}</td>
        <td style="width:74px">${esc(r.type || '')}</td>
        <td>第 ${r.f0}–${Math.max(r.f0, (r.f1 || 1) - 1)} 帧</td>
        <td style="width:90px">${r.count} 个</td>
        <td style="width:90px;color:var(--fg3)">步长 ${r.step}</td></tr>`).join('');
      probeBlock += `<details style="margin-top:8px">
        <summary style="cursor:pointer;color:var(--accent)">每镜抽几个点（按镜长自适应，2–8 个）
          ${pCap.max ? `· 整段 ${pCap.total} 点 / 上限 ${pCap.max}${pCap.floor ? `（镜头太多，已压到每镜 ${pCap.floor_to || 2} 点下限，仍超）` : (pCap.capped ? `（按上限压过${Number(pCap.floor_to) === 1 ? '，已降到每镜 1 点' : ''}）` : '')}` : ''}</summary>
        ${/* P106：每镜 1 点这一档的代价必须写在开关旁边，不能只在文档里说。
              只写"已降到每镜 1 点"听起来像省了，实际是"这一镜中间换没换看不出来"。 */''}
        ${Number(pCap.floor_to) === 1 ? `<div class="meta-row" style="margin-top:6px;color:var(--warn)">
          ⚠ 已开到每镜 1 点：每镜只留一个参考帧，<b>这一镜中间换没换看不出来</b>。
          只有在镜头太多、上限守不住时才该这样，出片前请自己过一眼时间线。</div>` : ''}
        <table class="cues" style="margin-top:6px">
          <thead><tr><th>镜</th><th>类型</th><th>帧区间</th><th>抽点</th><th>步长</th></tr></thead>
          <tbody>${rows}</tbody>
        </table></details>`;
    }
    // P103：CODEV.md 的卡片——第一屏就摆，不再让人去各处拼"这片子几秒几镜"。
    const mdCard = Array.isArray(g.md_card) ? g.md_card.filter(Boolean) : [];
    const mdBlock = mdCard.length ? `<div class="qc" id="filmBlock" style="margin-top:12px">
        <div class="qc-h">🧾 这条片子
          <span class="grow"></span>
          ${g.md_url ? `<a href="${esc(g.md_url)}" target="_blank" rel="noopener" style="color:var(--accent)">CODEV.md</a>` : ''}</div>
        <ul class="qc-list">${mdCard.map(x => '<li>' + esc(String(x)) + '</li>').join('')}</ul>
      </div>` : '';
    // P104：把"判不了"落到轴上。清单回答"哪几帧判不了"，轴回答"这几帧在片子的哪儿"——
    // 第 90 帧听起来无所谓，画在 6 秒处才知道那正是第二镜开头。
    // 轴上只画这一趟真比过的点：没比过的也点上，就成了"每帧都查过"的假证据。
    let axisBlock = '';
    // P108：门阶段也要有轴。原来这里要求 `pChecked.length`，可"这一趟比过哪些点"是出片
    // 之后才有的账——门停着的时候 24 镜任务一镜只抽 1 点（带底纹那种），页面上根本看不到，
    // P107 只好发示意图。改成：有比点就画比点，没有就按抽点计划画块。
    if (pPlan.length) {
    const hasChecked = pChecked.length > 0;
    // P109：门前把"这一趟会花多少"写出来。只报"计划 24 个点"，人不知道离上限还有多远，
    // 改到第几遍才会撞上限只能自己猜。这里直接给剩余额度，压到下限还超也照实说。
    const pCap = (g.probe_cap && typeof g.probe_cap === 'object') ? g.probe_cap : null;
    const pPlanSum = pPlan.reduce((a, r) => a + (Number(r.count) || 0), 0);
    let capTxt = '';
    if (pCap && Number(pCap.max) > 0) {
      const capMax = Number(pCap.max);
      const capFloor = Number(pCap.floor_to || 0);
      if (pCap.floor || pPlanSum > capMax) {
        capTxt = `，已经压到每镜 ${capFloor || 1} 点还超上限 ${capMax} 点（再多也不压了，再压就等于不查中间帧）`;
      } else if (pPlanSum >= capMax) {
        capTxt = `，已经贴到上限 ${capMax} 点`;
      } else {
        capTxt = `，上限 ${capMax} 点、还能再放 ${capMax - pPlanSum} 点`;
      }
    }
    // P105：总帧数在 payload 顶层的 frames 段（d.frames），**不在** gate 段。
    // 之前这里读 g.frames 一直是 undefined，靠抽点计划的末帧兜底才没露馅；
    // 现在探活要按真实帧数取首/中/末三点，写错就变成"只探第 0 帧"。
    const axTotal = Math.max(1, Number((d.frames || {}).frames || 0)
      || Number((pPlan[pPlan.length - 1] || {}).f1 || 0));
    const segs = pPlan.map((r) => {
        const f0 = Number(r.f0 || 0), f1 = Number(r.f1 || 0);
        const w = Math.max(0.6, (f1 - f0) / axTotal * 100);
        const dots = pChecked.filter((c) => Number(c.idx) >= f0 && Number(c.idx) < f1).map((c) => {
          const left = ((Number(c.idx) - f0) / Math.max(1, f1 - f0)) * 100;
          const col = c.ok === true ? 'var(--ok)'
            : ((c.ok === null || c.ok === undefined) ? 'var(--warn)' : 'var(--bad)');
          const st = c.ok === true ? '对上了'
            : ((c.ok === null || c.ok === undefined)
              ? ('判不了（结构度 ' + (c.grad != null ? c.grad : '?') + '）')
              : '和上一趟不一样');
          return `<i data-frame-dot="1" title="第 ${esc(String(c.idx))} 帧 · ${esc(st)}"
            style="position:absolute;left:${left.toFixed(2)}%;top:50%;width:7px;height:7px;margin:-3.5px 0 0 -3.5px;border-radius:50%;background:${col}"></i>`;
        }).join('');
        // P107：每镜只有 1 个点的镜加浅色底纹。这种镜只能证明"这一镜有画"，
        // 证明不了"中间没换过"——底纹是提醒，别把 1 点当查过了。
        const onePt = Number(r.count) === 1;
        return `<div style="position:relative;flex:0 0 ${w.toFixed(2)}%;border-right:1px solid var(--line)${onePt ? ';background:#1b2b3d' : ''}"
          ${onePt ? 'title="这一镜只抽了 1 个点：中间换没换看不出来"' : ''}>
          ${dots}
          <span style="position:absolute;left:4px;bottom:0;font-size:10px;color:var(--fg3)">${esc(String(r.shot))}${onePt ? ' · 1 点' : ''}</span></div>`;
      }).join('');
      // P105：轴下面再压一条底色带，回答"这一轮到底在哪儿动了手"。
      // 只画比点的话，人会以为整段都重渲过；只写一句"续渲自第 180 帧"，人又得自己算位置。
      const rStart = Math.max(0, Number(g.render_start || 0));
      const rWhy = String(g.render_why || '');
      let axBand = '';
      if (!hasChecked && !rWhy) {
        // 门前：这一轮还没渲过整段，别照着"整段都重渲了（绿）"去画——那是假的。
        axBand = `<div class="meta-row" style="margin-top:6px">这一轮还没出片：上面这块是按<b>抽点计划</b>画的，
          带底纹的镜只抽 1 个点（中间换没换看不出来）；真比过的点等出片后再画上来。</div>`;
      } else if (rWhy === 'none') {
        axBand = `<div style="height:8px;border-radius:4px;margin-top:6px;background:#39414d"
          title="这一轮一帧没渲（内容没变）"></div>
          <div class="meta-row" style="margin-top:4px">这一轮一帧没渲：整段都是上一版留下的帧（灰）。</div>`;
      } else if (rStart > 0 && rStart < axTotal) {
        const cw = Math.max(0, Math.min(100, rStart / axTotal * 100));
        axBand = `<div style="display:flex;height:8px;border-radius:4px;overflow:hidden;margin-top:6px;background:#0b0f14">
            <i style="flex:0 0 ${cw.toFixed(2)}%;background:#39414d"></i>
            <i style="flex:1 1 auto;background:var(--ok);opacity:.55"></i></div>
          <div class="meta-row" style="margin-top:4px">这一轮：前 ${rStart} 帧是上一版留下的（灰），
            从第 ${rStart} 帧往后 ${Math.max(0, axTotal - rStart)} 帧重渲（绿）。</div>`;
      } else {
        axBand = `<div style="height:8px;border-radius:4px;margin-top:6px;background:var(--ok);opacity:.55"
          title="这一轮整段都重渲了"></div>
          <div class="meta-row" style="margin-top:4px">这一轮整段都重渲了（绿）。</div>`;
      }
      // P106：轴下面再压一条累计带——回答"这条片子一共烧了多少"。
      // 上面那条只算这一轮：改到四十多轮的任务，每一轮单看都便宜，加起来才是代价。
      const cum = (g.render_cum && typeof g.render_cum === 'object') ? g.render_cum : null;
      let cumBand = '';
      if (cum && Number(cum.rounds) > 0 && Number(cum.frames) > 0) {
        const cp = Math.max(0, Math.min(100, Number(cum.rendered) / Number(cum.frames) * 100));
        // P107：三段拆开。只摆"真渲 / 复用"两段，人会以为复用都是省下来的，
        // 其实还有整轮没进渲染的（改完表直接放行）。缺账轮也要能点名，不能只报个数。
        const noR = Array.isArray(cum.no_render) ? cum.no_render : [];
        cumBand = `<div style="display:flex;height:5px;border-radius:3px;overflow:hidden;margin-top:4px;background:#0b0f14"
            title="累计：${Number(cum.rounds)} 轮里真渲 ${Number(cum.rendered)} 帧、续渲继承 ${Number(cum.copied)} 帧">
            <i style="flex:0 0 ${cp.toFixed(2)}%;background:var(--ok);opacity:.42"></i>
            <i style="flex:1 1 auto;background:#39414d"></i></div>
          <div class="meta-row" style="margin-top:4px">累计三段：真渲 <b>${Number(cum.rendered)}</b> 帧 ·
            续渲继承 <b>${Number(cum.copied)}</b> 帧 ·
            ${noR.length ? `<b>${noR.length}</b> 轮一帧没渲` : '没有一帧没渲的轮'}
            ${cum.pct != null ? `（真渲占 ${cum.pct}%）` : ''}。
            <span style="color:var(--fg3)">上面那条只算这一轮，这条算所有轮次加起来。</span></div>
          ${noR.length ? `<details style="margin-top:4px">
            <summary style="cursor:pointer;color:var(--accent)">哪 ${noR.length} 轮没有渲染账（点开看是哪几轮）</summary>
            <div class="meta-row" style="margin-top:4px">第 ${noR.join('、')} 轮。
              这几轮门开过、也记了改表，但没有留下渲染事件——要么改完表没往下走，
              要么那一轮是在旧服务里做的、账没落盘。累计的 ${Number(cum.rounds)} 轮只算有渲染账的那些。
              ${/* P111：对账是生成报告那一刻算的。归档账后来补齐了，这结论不会自己变——
                    所以给一个就地重算的入口，不用重启服务、也不用关掉详情再开一次。 */''}
              <span class="gap-recheck" data-jid="${esc(job.id)}" role="button"
                style="color:var(--accent);cursor:pointer;text-decoration:underline">再对一次账</span>
              <span class="gap-recheck-msg" style="color:var(--fg3)"></span></div>
            ${Array.isArray(cum.gap_detail) && cum.gap_detail.length ? `<ul class="qc-list" style="margin-top:6px">${
              cum.gap_detail.map((g) => `<li>第 ${Number(g.round)} 轮：${esc(String(g.text || '—'))}${
                g.last ? `<span style="color:var(--fg3)">（最近一条 ${esc(String(g.last))}）</span>` : ''}${
                g.guess ? `<div style="color:var(--warn,#e0a63a);margin-top:2px">推断：${esc(String(g.guess))}</div>` : ''}${
                /* P110：推断是猜的，出口是账上写的。两句并排，猜歪的当场能看出来。
                   `odds` 用红色——那是"推断和事实对不上"，不是"多一条说明"。
                   P111：这一行带轮号，供「再对一次账」就地替换。 */
                g.exit_check ? `<div class="gap-exit-check" data-gap-round="${Number(g.round)}"
                  style="color:${g.exit_verdict === 'odds' ? 'var(--bad)' : 'var(--fg3)'};margin-top:2px">对账：${esc(String(g.exit_check))}</div>` : ''}</li>`).join('')
            }</ul>` : ''}
          </details>` : ''}
          ${Number(cum.span) ? `<div class="meta-row" style="margin-top:4px">按帧号去重：整段
            ${Number(cum.span)} 帧里，真算过 <b>${Number(cum.rendered_span)}</b> 帧、
            曾被续渲继承 <b>${Number(cum.copied_span)}</b> 帧
            <span style="color:var(--fg3)">（上面那两个数是各轮相加的工作量，不是覆盖——三轮各 465 帧相加是 1395，可整段只有 465 帧）</span>。</div>` : ''}
          ${(() => {
            /* P110：覆盖到什么时候。"算过"是累计的：四十几轮的任务里，
               有些帧可能只在第一轮算过，之后再没被真算过——它当然还在"算过"里，
               但早就不作数了。这里按帧报"最后一次真算是什么时候"。 */
            const cw = (cum && typeof cum.cover_when === 'object') ? cum.cover_when : null;
            if (!cw || !Number(cw.frames) || !cw.newest) return '';
            const bits = [];
            bits.push(`${Number(cw.frames)} 帧里 ${Number(cw.done)} 帧被真算过`);
            if (Number(cw.never)) bits.push(`${Number(cw.never)} 帧只在继承来的前缀里出现过`);
            if (cw.oldest) bits.push(`最久没被重算的是 <b>${Number(cw.oldest_n)}</b> 帧，最后一次真算在 ${esc(String(cw.oldest))}`);
            bits.push(`最后一趟真算覆盖 <b>${Number(cw.newest_n)}</b> 帧（${esc(String(cw.newest))}）`);
            return `<div class="meta-row" style="margin-top:4px">覆盖到什么时候：${bits.join('；')}。</div>`;
          })()}
          ${(() => {
            /* P111：每镜最后一算。整段那句"最后一趟 285 帧"看不出是哪几镜被重算——
               改表往往只动一镜，人真正想知道的是"我改过的那一镜重算了没有"。
               最旧的那一镜标出来，它就是"改完表之后可能还对不上"的那一镜。 */
            const cb = (g && typeof g.cover_by_shot === 'object') ? g.cover_by_shot : null;
            if (!cb || !Array.isArray(cb.rows) || !cb.rows.length) return '';
            const worst = cb.worst && cb.worst.shot ? Number(cb.worst.shot) : 0;
            return `<details style="margin-top:4px">
              <summary style="cursor:pointer;color:var(--accent)">每镜最后一次真算是什么时候（点开看 ${cb.rows.length} 镜）</summary>
              ${cb.text ? `<div class="meta-row" style="margin-top:4px">${esc(String(cb.text))}</div>` : ''}
              <table class="cues" style="margin-top:4px">
                <thead><tr><th style="width:60px">镜</th><th style="width:88px">帧数</th>
                  <th style="width:110px">真算过的帧</th><th style="width:170px">最后一次改表</th>
                  <th>最后一次真算</th><th style="width:160px">补算</th></tr></thead>
                <tbody>${cb.rows.map((r) => `<tr${
                  r.stale ? ' style="color:var(--bad)"'
                          : (Number(r.shot) === worst ? ' style="color:var(--warn,#e0a63a)"' : '')}>
                  <td>${Number(r.shot)}${Number(r.shot) === worst ? ' · 最旧' : ''}</td>
                  <td>${Number(r.frames)}</td>
                  <td>${Number(r.covered)}${Number(r.never) ? ` <span style="color:var(--fg3)">（${Number(r.never)} 帧没算过）</span>` : ''}</td>
                  ${/* P112：改过几次、最后一次改在什么时候，跟「最后一次真算」并排看——
                        两个时刻谁在后，一眼就能判这镜的画面还作不作数。没有改表就写「没改过」，
                        而不是留空让人分不清"没改"和"这版没记"。 */''}
                  <td>${r.patched_at
                      ? `${esc(String(r.patched_at))}<div style="color:var(--fg3)">改 ${Number(r.patched_n || 0)} 次</div>`
                      : '<span style="color:var(--fg3)">没改过</span>'}</td>
                  <td>${r.last_at ? esc(String(r.last_at)) : '<span style="color:var(--fg3)">一次没真算过</span>'}${
                    r.stale ? `<div style="margin-top:2px">改过表但没重算${r.patched_at ? `（改于 ${esc(String(r.patched_at).slice(5, 16))}）` : ''}</div>` : ''}</td>
                  ${/* P113：stale 那一行就地补算——从这一镜的起始帧续渲到片尾，
                        不用回门里重开一趟。按钮只在 stale 行出现：没改过的镜点了也是白烧。
                        后台跑，页面点完立刻回话，跑完刷新可见。
                        P116：回话不再塞在「补算」这一格里。那格只有 140px，一句
                        "第 1 轮已等 200 秒还没跑完…"要折成三行，读着像报错。改成
                        在该行下面单独挂一整行（colspan 6），一句话一行铺开。 */''}
                  <td>${r.stale
                      ? `<button class="ghost" type="button" style="font-size:12px;padding:1px 6px"
                           onclick="LanesUI.rerenderShot('${esc(job.id)}',${Number(r.shot)})"
                           title="从这一镜开头续渲到片尾，只重造这一镜及之后的帧">补算这一镜</button>`
                      : '<span style="color:var(--fg3)">—</span>'}</td>
                </tr>${r.stale
                  ? `<tr class="rr-line"><td colspan="6" data-rr-msg="${esc(job.id)}-${Number(r.shot)}"
                       style="padding:2px 0 6px 0;font-size:12px;line-height:1.5;color:var(--warn);white-space:normal"></td></tr>`
                  : ''}`).join('')}</tbody>
              </table>
            </details>`;
          })()}`;
      }
      axisBlock = `<div class="qc" id="axisBlock" style="margin-top:12px">
        <div class="qc-h">${hasChecked ? '📏 比过的点落在片子的哪儿' : '📏 这一趟打算在片子的哪儿抽点'}
          <span class="grow"></span>
          ${hasChecked ? `<span class="meta-row"><span style="color:var(--ok)">●</span> 对上了 ·
            <span style="color:var(--warn)">●</span> 判不了 ·
            <span style="color:var(--bad)">●</span> 不一样</span>` : `<span class="meta-row">按计划抽点（还没出片）</span>`}</div>
        <div style="display:flex;height:26px;border:1px solid var(--line);border-radius:6px;margin-top:8px;background:#0b0f14">
          ${segs}
        </div>
        ${axBand}
        ${cumBand}
        <div class="meta-row" style="margin-top:6px">整段 ${axTotal} 帧，横条按帧数分镜；${hasChecked
          ? `只画这一趟真比过的 ${pChecked.length} 个点，没比过的地方不画（画满就成了"每帧都查过"的假证据）。`
          : `门前还没有比过的点，这里只画计划：共 ${pPlan.length} 镜、计划 ${pPlan.reduce((a, r) => a + (Number(r.count) || 0), 0)} 个点${capTxt}。`}</div>
      </div>`;
    }
    // P107：历史判不了的点，「当时 vs 现在」并排贴出来。
    // 只有改表重采过、留下旧快照的帧才有左图；没有的那几帧不在这里出现，
    // 也不拿现在的图冒充当时——索引里写的是"当时的图没留档"。
    let covBlock = '';
    const pCmp = Array.isArray(g.cover_compare) ? g.cover_compare : [];
    // P110：留档审计。以前只有"有旧图的那几帧"并排贴出来，没旧图的干脆不出现——
    // 于是"看不见"被读成"没问题"。现在把"哪几帧有档、哪几帧只有结构度"一次数清。
    const pAud = (g.archive_audit && Number(g.archive_audit.total) > 0) ? g.archive_audit : null;
    // P111：留档一览——把每个判不了的点摆成一张附表（左旧右新）。
    // 以前只有"有旧图的那几帧"各贴一张大图，五个点就要滚五屏；一张附表一眼能扫完。
    const pSheet = (g.archive_sheet && g.archive_sheet.url) ? g.archive_sheet : null;
    if (pCmp.length || pAud || pSheet) {
      const audRows = (pAud && Array.isArray(pAud.rows)) ? pAud.rows : [];
      const noOld = audRows.filter((r) => !r.has_old);
      covBlock = `<div class="qc" id="covBlock" style="margin-top:12px">
        <div class="qc-h">🖼 历史判不了的点：当时 vs 现在
          <span class="grow"></span>
          <span class="meta-row">左＝旧快照 · 右＝盘上现在这一帧</span></div>
        ${pAud && pAud.text ? `<div class="meta-row" style="margin-top:6px">留档审计：${esc(String(pAud.text))}</div>` : ''}
        ${noOld.length ? `<div class="meta-row" style="margin-top:4px">没有旧档的那几帧：
          ${noOld.map((r) => `第 ${Number(r.idx)} 帧`).join('、')}
          <span style="color:var(--fg3)">（改表重采只给被重采的那一帧留图，这几帧只能看结构度）</span></div>` : ''}
        ${(pAud && audRows.length) ? `<details style="margin-top:4px">
          <summary style="cursor:pointer;color:var(--accent)">逐帧看留了几份旧图</summary>
          <table class="cues" style="margin-top:4px">
            <thead><tr><th style="width:88px">帧号</th><th style="width:70px">旧图份数</th><th>都是哪几版</th></tr></thead>
            <tbody>${audRows.map((r) => `<tr>
              <td>${Number(r.idx)}</td>
              <td>${Number(r.n) || 0}</td>
              <td>${(r.vers && r.vers.length) ? r.vers.map((v) => 'v' + String(v).padStart(2, '0')).join('、') : '<span style="color:var(--fg3)">没有旧档</span>'}</td>
            </tr>`).join('')}</tbody>
          </table>
        </details>` : ''}
        ${pSheet ? `<div style="margin-top:8px">
          <div class="meta-row">留档一览：一帧一格，左旧右新
            · 留档 ${Number(pSheet.total)} 帧${pSheet.cap ? ` / 上限 ${Number(pSheet.cap)} 行` : ''}
            ${pSheet.truncated
              ? ` · <span style="color:var(--warn)">这张只画了前 ${Number(pSheet.drawn)} 行</span>`
              : ` · 全部画下（${Number(pSheet.drawn)} 行）`}
            <span style="color:var(--fg3)">· 灰格＝当时没留图</span></div>
          <a href="${esc(pSheet.url)}" target="_blank" rel="noopener"><img src="${esc(pSheet.url)}"
            style="max-width:100%;margin-top:4px;border:1px solid var(--line);border-radius:6px"
            alt="历史判不了的点一览"></a></div>` : ''}
        ${pCmp.map((c) => `<div style="margin-top:8px">
          <div class="meta-row">第 ${esc(String(c.idx))} 帧 · 当时结构度
            <b>${c.old == null ? '—' : esc(String(c.old))}</b> → 现在
            <b style="color:var(--ok)">${c.now == null ? '—' : esc(String(c.now))}</b></div>
          ${c.src ? `<div class="meta-row" style="color:var(--fg3)">左图这一份是：${esc(String(c.src))}</div>` : ''}
          <a href="${esc(c.url)}" target="_blank" rel="noopener"><img src="${esc(c.url)}"
            style="max-width:100%;margin-top:4px;border:1px solid var(--line);border-radius:6px"
            alt="第 ${esc(String(c.idx))} 帧 当时 vs 现在"></a></div>`).join('')}
      </div>`;
    }
    const gateBlock = (g.required || g.waiting || g.stale || g.can_reopen) ? `
      <div class="qc ${g.waiting ? 'warn' : (g.stale ? 'bad' : '')}" style="margin-top:12px">
        <div class="qc-h">⏸ ${g.stale ? '门断了' : '接触表当门'}
          <span class="grow"></span>
          <span>${g.stale ? '门已失效' : (g.confirmed ? '已确认' : (g.waiting ? '正在等确认' : (g.state === 'timeout' ? '等超时' : '未确认')))}</span></div>
        <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap">
          ${g.waiting && !g.confirmed ? `<button class="btn-primary" type="button"
              onclick="LanesUI.confirmGate('${esc(job.id)}')"
              title="给这条任务点头：确认接触表没问题，继续烧整段">✅ 继续烧整段</button>` : ''}
          ${g.can_reopen ? `<button class="btn" type="button"
              onclick="LanesUI.reopenGate('${esc(job.id)}')"
              title="出片后还能改：收走旧门票，重新采样、重新等一次门，再渲整段">🔁 重开门</button>` : ''}
          <span class="meta-row">${gSentence}</span>
        </div>
        ${g.stale ? `<div class="report bad" style="margin-top:8px">${esc(g.stale_note || '门是半路断的，点确认也不会继续。')}</div>` : ''}
        ${Number(g.reopen_count || 0) > 0 ? `<div class="meta-row" style="margin-top:6px">这条任务已经重开过 ${g.reopen_count} 次门（每次都重新采样、重新等确认）。现在是第 ${Number(g.round || 1)} 轮，上一轮的账收在 <code>${esc(g.prev_gate || '—')}</code>，导出时只看这一轮。</div>` : ''}
        ${pnote}
        ${cmpBlock}
        ${blineBlock}
        ${sampBlock}
        ${/* P99：续渲那句话按"为什么"分几种说法：一帧没渲 / 前缀缺帧 / 前缀末帧对不上 / 内核变了 / 从第 N 帧续渲。
              只说"从第 0 帧续渲"等于什么都没说，人还以为省了。字符串在上面的 whyBlock 里算好。 */''}
        ${whyBlock}
        ${probeBlock}
        ${tlBlock}
        ${(g.can_patch && patchRows) ? `<div style="margin-top:10px">
          <div class="meta-row" style="margin-bottom:6px">看出哪一镜不对就改：改完只重采<b>这一镜及之后</b>的镜，前面的复用，不用重提整张表。
            ${gRev ? '<span style="color:var(--accent)">· 已改 ' + gRev + ' 处</span>' : ''}
            ${g.rev_note ? '· 最近一次：' + esc(g.rev_note) : ''}</div>
          <table class="cues">
            <thead><tr><th style="width:34px">#</th><th style="width:62px">类型</th>
              <th>这一镜的关键文字</th><th style="width:78px">时长 s</th><th style="width:88px"></th></tr></thead>
            <tbody>${patchRows}</tbody>
          </table>
          <div id="patchMsg" class="meta-row" style="margin-top:6px"></div>
        </div>` : ''}
        ${gLed ? `<div class="meta-row" style="margin-top:8px">门的账：开 ${esc(gLed.opened_at || '—')}
          ${gLed.patches ? ' · 改 ' + gLed.patches + ' 处（第 ' + (gLed.patch_shots || []).join('、') + ' 镜）' : ''}
          ${gLed.renewals ? ' · 续期 ' + gLed.renewals + ' 次' : ''}
          ${gLed.exit ? ' · ' + (gExitTxt[gLed.exit] || gLed.exit) + '（这一轮等 '
              + Number(gLed.waited || 0).toFixed(1) + ' 秒'
              + (gLed.waited_total != null ? '，一共 ' + Number(gLed.waited_total).toFixed(1) + ' 秒' : '')
              + '）'
            : ' · 还在等'}
          ${gLed.one_line ? `<button class="btn" type="button" style="margin-left:8px"
              onclick="LanesUI.copyLedger('${esc(job.id)}')"
              title="把这一行抄成文字：贴进报告、贴进聊天都行">复制这一行</button>` : ''}
          ${gLed.one_line ? `<a class="btn" style="margin-left:6px"
              href="/api/job/${encodeURIComponent(job.id)}/codev/ledger.txt" download
              title="把整份账导成纯文本：一行摘要 + 逐条事件，适合存档">导出门的账</a>` : ''}
          </div>` : ''}
        ${/* P107：改表改的到底是什么值。只记"第 2 镜 items"的话，事后没人能读出一根柱试过什么；
              账上带 from→to，一条时间线就能看出"这根柱一路 0.42 → 0.44 → 0.51"。 */''}
        ${(gLed && Array.isArray(gLed.events) && gLed.events.some((e) => e && e.ev === 'patch')) ? `<details style="margin-top:2px">
          <summary style="cursor:pointer;color:var(--accent)">改表改的是什么值（最近几条）</summary>
          ${(g.item_tracks && Object.keys(g.item_tracks).length) ? `<div class="meta-row" style="margin-top:4px;color:var(--accent)">
            一根柱改过几次，连起来是这样：${Object.keys(g.item_tracks).sort((a, b) => Number(a) - Number(b)).map((sk) =>
              `镜 ${esc(sk)} · ` + g.item_tracks[sk].map((r) => `第 ${Number(r.i)} 根柱 <b>${esc(String(r.text || ''))}</b>`
                + (r.span ? ` <span style="color:var(--fg3)">（跨 ${esc(String(r.span))}）</span>` : '')).join('、')).join('；')}
            <span style="color:var(--fg3)">（下面是逐次记录，上面是同一根柱接起来的样子）</span></div>` : ''}
          <div class="meta-row" style="margin-top:4px">${gLed.events.filter((e) => e && e.ev === 'patch').map((e) => {
            const ds = Array.isArray(e.item_delta) ? e.item_delta : [];
            const dt = ds.map((x) => `第 ${x.i} 根柱 ${x.from == null ? '—' : x.from}→${x.to == null ? '—' : x.to}`).join('、');
            const fld = Array.isArray(e.fields) ? e.fields.join('/') : String(e.fields || '');
            return `<div>镜 ${esc(String(e.shot || ''))} · ${esc(fld || '—')}${dt ? ' · ' + esc(dt) : ''}${e.at ? ' · ' + esc(String(e.at).slice(5, 16)) : ''}</div>`;
          }).join('')}
          ${gLed.events.filter((e) => e && e.ev === 'patch' && !Array.isArray(e.item_delta)).length ? '<div style="color:var(--fg3)">（更早那几条账里只记了字段、没记值——那时候还没开始记改前改后，不补编）</div>' : ''}</div>
        </details>` : ''}
        ${/* P102：等待拆三段。只报"一共 258 秒"看不出是机器慢还是我慢：
              等采样 / 等我改 / 等确认三段一摆，时间去哪了就明摆着。 */''}
        ${(gLed && gLed.wait_split) ? `<div class="meta-row" style="margin-top:4px">
          三段：等采样 <b>${Number(gLed.wait_split.sample || 0).toFixed(1)}</b> 秒 ·
          等我改 <b>${Number(gLed.wait_split.edit || 0).toFixed(1)}</b> 秒 ·
          等确认 <b>${Number(gLed.wait_split.confirm || 0).toFixed(1)}</b> 秒
          ${(gLed.wait_split.other != null && Number(gLed.wait_split.other) > 0.5)
            ? ` · 其余 <b>${Number(gLed.wait_split.other).toFixed(1)}</b> 秒（这一轮里没在改表也没在等确认）` : ''}
          ${gLed.round_wall ? `<span style="color:var(--fg3)">（这一轮开门到关账 ${Number(gLed.round_wall).toFixed(1)} 秒）</span>` : ''}
        </div>` : ''}
      </div>` : '';

    // P135：续跑试过的每一次。P133 起只有"起跑成功"那次会落盘，被 400/409
    // 挡回去的尝试一个字都不留——人记得点过三次、页面只说材料不足、翻目录什么都没有。
    // 现在每次尝试都有一条，这里摊开最近 5 条（一共几条写在标题上）。
    const rtry = Array.isArray(d.rerun_try) ? d.rerun_try : [];
    const rtryN = Number(d.rerun_try_n || rtry.length);
    // P136：先给结论，再给逐条。真机上同一条被点过 6 次，摊开来是 5 行几乎一样的
    // 「已起跑（第 n 次）」——六行里只有两条信息，其余是同一句话复述。折成
    // 「起跑 5 次（最近 16:23 · 第 5 次）· 挡下 1 次：还在跑 1」这样的句子，
    // 逐条塞进折叠里，要查具体时刻再展开。
    const rsum = (d.rerun_try_sum && typeof d.rerun_try_sum === 'object') ? d.rerun_try_sum : null;
    let rsumLine = '';
    if (rsum && Number(rsum.n)) {
        const parts = [];
        if (Number(rsum.ok_n)) {
            const o = rsum.ok_last || {};
            // P137：「放过几次」与「这次为什么能过」是两件事。原来括号里塞着「第 5 次」——
            // 那是回执文件里的序号（同一句话写了几遍），不是尝试次数；混进结论句里，
            // 人会以为续跑被限了次数。现在只给跨度（第一次几点 → 最近几点），
            // 放行的理由另起一段。
            const _f = String(rsum.ok_first_at || '').slice(11, 16);
            const _l = String(o.at || '').slice(11, 16);
            parts.push('放行 ' + Number(rsum.ok_n) + ' 次'
                + ((_f || _l) ? '（' + (_f ? _f + ' 起 · ' : '') + '最近 ' + (_l || '—') + '）' : ''));
            const _w = String(rsum.ok_why || '');
            if (_w) parts.push('这次能起是因为：' + esc(_w));
        }
        if (Number(rsum.bad_n)) {
            const bs = (rsum.bad || []).map((c) => esc(String(c.why || '')) + ' ' + Number(c.n)).join('、');
            parts.push('挡下 ' + Number(rsum.bad_n) + ' 次：' + bs);
        }
        rsumLine = parts.join(' · ');
    }
    const rtryBlock = rtry.length ? `<div class="meta-row" style="margin-top:6px">
        续跑试过 ${rtryN} 次${rsumLine ? '：<b>' + rsumLine + '</b>' : '，最近这几条：'}
        <details style="margin-top:4px"><summary style="cursor:pointer;color:var(--fg3)">展开逐条（最近 ${rtry.length} 条）</summary>
        ${rtry.slice().reverse().map((r) => `<div style="margin-top:2px">
          ${esc(String(r.at || '').slice(5, 16) || '—')} ·
          ${r.ok ? '<span style="color:var(--ok)">放行</span>' : '<span style="color:var(--err)">挡下</span>'}
          ${r.http ? ' · HTTP ' + Number(r.http) : ''}
          ${r.why ? ' · ' + esc(String(r.why)) : ''}
          ${r.by ? ' <span style="color:var(--fg3)">（' + esc(String(r.by)) + '）</span>' : ''}
        </div>`).join('')}
        </details>
        <span style="color:var(--fg3)">· 这份账在产出目录的 rerun_try.json 里，环着留 20 条</span>
      </div>` : '';

    $('detailHead').innerHTML = `<span class="t">🎞 ${esc(ed.title || job.title || job.id)}</span>
      <span class="hint">${esc(job.id)} · ${esc(job.status || '')}</span>
      <button class="close" onclick="LanesUI.close()">关闭</button>`;
    $('detailBody').innerHTML = `
      ${mdBlock}
      ${v}
      ${expBlock}
      ${gateBlock}
      ${rtryBlock}
      ${axisBlock}
      ${covBlock}
      <div class="kv" style="margin-top:12px">
        <span class="k">表</span><span>${shots.length} 镜 · ${nf(ed.total_sec)}s · ${esc(ed.ar || job.ar || '—')} · ${esc(ed.style || job.style || '—')} · ${ed.fps || job.fps || '—'} fps
          ${pv ? `<span class="warn"> · 试片 ${pv.toFixed(2)}s（整段 ${pvOf ? pvOf.toFixed(2) : '?'}s，还没渲）</span>` : ''}</span>
        <span class="k">帧</span><span>${fm.frames != null ? fm.frames
          : ((gFrames || g.sheet === 'sample')
            ? `<span style="color:var(--accent)">还没有（盘上 ${gFrames} 帧）</span>` : '—')} 帧 / 真渲 ${fm.rendered != null ? fm.rendered : '—'} · 复用 ${fm.copied != null ? fm.copied : '—'}
          ${fm.reuse_pct != null ? `（${Number(fm.reuse_pct).toFixed(0)}%）` : ''}
          ${fm.sec_forces ? ` · 整秒强制 ${fm.sec_forces} 次` : ''}
          ${/* P99：两个数并排说清。"盘上 450 帧"是结果，"这一趟造 300 帧"是代价，
                混在一起看会以为"这一轮几乎没省"。 */''}
          ${(fm.frames != null && fm.rendered != null && fm.rendered < fm.frames)
            ? `<span style="color:var(--ok)"> · 这一趟造 ${fm.rendered} 帧，省 ${fm.frames - fm.rendered} 帧（续渲）</span>` : ''}</span>
        <span class="k">成片</span><span>${fin.mp4_bytes ? (Number(fin.mp4_bytes) / 1048576).toFixed(2) + ' MB' : '—'}
          ${dur != null ? ' · ffprobe ' + Number(dur).toFixed(2) + 's' : ''}
          <span style="color:var(--fg3)" title="同一画面重编一次字节也会差几 KB（配乐封装），所以字节数不能当“内容变没变”的判据"> · ${esc(finName)}（字节只做参考）</span></span>
        <span class="k">进度条</span><span>${fm.hud_bar ? '画在画面里（hud_bar=true，T5 不再补）' : '没有'}</span>
        <span class="k">接触表</span><span>${ct
          ? `${ct.shots || 0} 镜拼成 ${ct.cols || '?'}×${ct.rows || '?'} 格 · 相邻镜最小差 ${ct.min_dist != null ? ct.min_dist : '—'}`
            + ((ct.dupes || []).length ? ` · <span class="warn">${ct.dupes.length} 对相邻镜几乎一样</span>` : '')
            + ((ct.missing || []).length ? ` · <span class="bad">${ct.missing.length} 格缺帧</span>` : '')
            // P95：整段渲完之后这一行原本只剩"多少格"，"采样花了整段的百分之几"
            // 就再也看不到了——而那正是判断"下次要不要少改两次"的唯一依据。
            + ((csReady && cs.cost && cs.cost.est_full_sec)
              ? ` · 整段 ${cs.cost.est_full_sec}s，采样占 ${cs.cost.pct != null ? cs.cost.pct : '?'}%`
                + (cs.cost.warn ? ' <span class="warn">（过 40% 了）</span>' : '')
                + ((cs.patches || []).length ? ` · 改过 ${cs.patches.length} 处` : '')
              : '')
          : (csReady
            ? `<span style="color:var(--accent)">采样表 ${cs.shots || 0} 镜（每镜 1 帧，整段还没渲）</span>`
              + (cs.sample_ms != null ? ` · 采样 ${(Number(cs.sample_ms) / 1000).toFixed(1)}s` : '')
              // P94：采样值不值得，把"采样多久 / 整段预计多久"并排给出来，
              // 而不是加一个会在某些表上悄悄把门拆掉的"自动跳过"开关。
              + (cs.cost && cs.cost.est_full_sec
                ? ` · 整段预计 ${cs.cost.est_full_sec}s（采样占 ${cs.cost.pct != null ? cs.cost.pct : '?'}%`
                  + (cs.cost.warn ? '，<span class="warn">已过 40%，别再改了</span>' : '') + '）'
                : '')
              + ((cs.patches || []).length
                ? ` · <span class="warn">改过 ${cs.patches.length} 处</span>` : '')
              + ((cs.missing || []).length ? ` · <span class="bad">${cs.missing.length} 格没取到</span>` : '')
            : '<span style="color:var(--fg3)">没拼（C3s 和 C3 都没跑到）</span>')}</span>
        <span class="k">配乐</span><span>${au
          ? `${au.hits || 0} 次卡点 · ${nf(au.sec)}s · RMS ${au.rms_db != null ? au.rms_db : '—'} dBFS · 峰值 ${au.peak_db != null ? au.peak_db : '—'}`
            + (au.intensity != null ? ` · 强度 ${Number(au.intensity).toFixed(2)}（卡点 ×${au.hit_gain != null ? au.hit_gain : '—'}、侧链 ${au.duck_db != null ? au.duck_db : '—'} dB）` : '')
            + ` · 根音 ${au.root_hz || '—'}Hz · 种子 ${au.seed != null ? au.seed : '—'}`
            + `<span style="color:var(--fg3)"> · ${esc(au.meter || 'rms')}</span>`
            // P126：卡点秒数直接摆出来，点一下播放器就跳到那儿。
            // 以前这一行只写"8 次卡点"——想知道第 5 个点落在哪，只能拖进度条猜。
            + ((au.hit_at || []).length
              ? `<div style="margin-top:3px;color:var(--fg3)">卡点在 `
                + (au.hit_at || []).slice(0, 8).map(function (t) {
                  const s = Number(t);
                  return '<a href="#" onclick="LanesUI.seekCodev(' + s + ');return false"'
                    + ' style="color:var(--accent);text-decoration:none;margin-right:2px">第 '
                    + (s < 10 ? s.toFixed(1) : Math.round(s)) + ' 秒</a>';
                }).join('<span style="color:var(--fg3)">、</span>')
                + ((au.hit_at || []).length > 8 ? `…（共 ${(au.hit_at || []).length} 处）` : '')
                + '（点一下跳过去听）</div>'
              : '')
          : '<span style="color:var(--fg3)">静音占位（codev_music=0 或 C5 没跑到）</span>'}</span>
        <span class="k">旁白</span><span>${vo
          ? `${vo.n || 0} 句 · 人声 ${nf(vo.speech_sec)}s / 整条 ${nf(vo.sec)}s`
            + (vo.over_n ? ` · <span class="warn">超长截断 ${vo.over_n} 处</span>` : ' · 没截断')
            + ` · ${esc(vo.engine || '—')} / ${esc(vo.name || '—')}`
            + (vo.gen_ms ? `<span style="color:var(--fg3)"> · ${vo.gen_ms}ms</span>` : '')
          : (rp.info && rp.info.voice_why
            ? `<span style="color:var(--fg3)">没有（${esc(rp.info.voice_why)}）</span>`
            : '<span style="color:var(--fg3)">还没合成</span>')}${vo ? '' : cvVoiceFixBtn(d)}</span>
        ${cvVoiceFailRow(d)}
        <span class="k">C6 报告</span><span>${rp.at ? esc(rp.at) : '—'} · ${okRep ? '<span class="ok">合格</span>'
          : (rp.ok === false ? '<span class="bad">不合格</span>' : '<span style="color:var(--fg3)">还没写</span>')}</span>
      </div>
      ${vtextBlock}
      ${elogBlock}
      ${probBlock}
      ${hudBlock}
      ${(ct && ct.jpg_url) ? `<div style="margin-top:12px">
        <div class="meta-row" style="margin-bottom:6px">接触表：每镜收尾前 2 帧 · 一格一镜 · 20 秒看完 ${ct.shots || 0} 镜
          <a href="${esc(ct.jpg_url)}" target="_blank" style="color:var(--accent)">原图</a>
          <span style="color:var(--fg3)"> · ${SHEET_TIP}</span></div>
        <div style="${SHEET_BOX}">
          <img src="${esc(ct.jpg_url)}" style="width:100%;display:block" alt="接触表">
        </div>
        ${ctFold}
      </div>` : (csReady ? `<div style="margin-top:12px">
        <div class="meta-row" style="margin-bottom:6px">采样表：每镜一帧 · 一格一镜 · 整段还没渲，看完再决定烧不烧
          <a href="${esc(cs.jpg_url)}" target="_blank" style="color:var(--accent)">原图</a>
          <span style="color:var(--fg3)"> · ${SHEET_TIP}</span></div>
        <div style="${SHEET_BOX}">
          <img src="${esc(cs.jpg_url)}" style="width:100%;display:block" alt="采样表">
        </div>
      </div>` : '')}
      <div style="max-height:38vh;overflow:auto;border:1px solid var(--line);border-radius:8px;margin-top:12px">
        <table class="cues">
          <thead><tr><th>#</th><th>类型</th><th>起止</th><th>时长</th><th>这一镜写了什么</th><th>改</th></tr></thead>
          <tbody>${shotRows || '<tr><td colspan="6" style="color:var(--fg3)">剪辑表还没落盘（C1 没跑到，或被整表拒收）</td></tr>'}</tbody>
        </table>
      </div>
      <div id="tweakOneBox" hidden></div>
      <div class="meta-row" style="margin-top:8px">
        表：edit.json ｜ 帧账：frames/frames.json ｜ 成片：final/${esc(finName)}。三本账任何一本对不上，都不算出片。
        ${pv ? '<br>这是试片：只渲了前 ' + pv.toFixed(2) + 's（整段 ' + (pvOf ? pvOf.toFixed(2) : '?') + 's）。改完表再点「开始渲」出整段，两者不会互相覆盖。' : ''}
      </div>
      <div class="qc" id="codevWarnHist" style="margin-top:12px">
        <div class="qc-h">🕒 警告时间线</div>
        <div class="meta-row">读取中…</div>
      </div>`;
    // P104：帧号有了链接，还要保证点得开。旧 run 被清理、任务被挪走时，
    // 帧目录还在盘上但不在服务范围里，点开就是 404——先探几帧，过半不通就退成纯文本。
    // P105：顺手把结果记到 S.frameDead，列表行也要跟着说同一句话。
    // P106：探哪几帧改成"人要看的那几张"（比点清单里的真实帧号），并把结论落盘。
    // P106：门停着的时候整段帧还没渲（帧账是 null），这时去探只会探出"打不开"，
    // 给一条还没出片的任务挂上"帧图打不开"是冤枉。没有帧数就不探、并清掉旧标记。
    const nFr = Number((d.frames || {}).frames || 0);
    // P108：先把服务端落过的探活账接过来。「上次探于」如果只记本屏内存，
    // 刷新一次就变回「这一屏还没探过」，重启再开就像从来没验过。
    const srvAlive = ((d.gate || {}).frames_alive) || null;
    if (srvAlive && srvAlive.at) {
      S.aliveSrv[job.id] = srvAlive;
      S.frameDeadN[job.id] = (srvAlive.dead || []).length;
      S.frameDead[job.id] = !srvAlive.ok;
    }
    if (nFr > 0) {
      // 探活自己出错也不能静默——静默就是"看着都在"。
      probeFrameAlive(frBase, frExt, nFr, job.id, pChecked)
        .catch((e) => { try { console.warn('帧图探活失败', e); } catch (_) { } });
    } else if (S.frameDead[job.id]) {
      S.frameDead[job.id] = false;
      S.frameDeadN[job.id] = 0;
      loadJobs();
    }
    // P116：警告时间线。异步填、失败只在自己那块里说实话，不影响整屏。
    loadWarnHist(job.id);
    // P119：名单来源。页面上"已不收几个"只是个数，抄过来以后谁也说不清哪几个是别人的。
    loadNosplit(job.id);
  }

  // P119：读一次这一片的"不收名单"，把每个词的来源写成一句话：
  // 手点掉的几个 / 从哪一片抄来的几个 / 来源不明（旧文件没记来源）。
  // 只在"已不收 N 个"那句后面追加，不重画整块——上面那颗颗 ✕ 是当前渲染的结果，
  // 名单是下次渲染才生效的东西，两者不是同一份数据，混在一起会互相打脸。
  async function loadNosplit(jid) {
    const el = $('nosplitBlockedN');
    if (!el) return;
    try {
      const r = await fetch(`/api/job/${encodeURIComponent(jid)}/codev/nosplit-block`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}',
      });
      const j = await r.json();
      if (!r.ok || !j) return;
      const words = Array.isArray(j.words) ? j.words : [];
      if (!words.length) return;
      S.nosplit = S.nosplit || {};
      const src = (j.src && typeof j.src === 'object') ? j.src : {};
      const by = {};
      words.forEach((w) => {
        const s = String(src[w] || '');
        const k = s.indexOf('copy:') === 0 ? 'copy:' + s.slice(5) : (s || 'unknown');
        by[k] = (by[k] || 0) + 1;
      });
      const bits = Object.keys(by).map((k) => {
        const n = by[k];
        if (k === 'unknown') return `来源不明 ${n}`;
        if (k === 'hand') return `手点 ${n}`;
        if (k.indexOf('copy:') === 0) return `抄自 ${k.slice(5)} ${n}`;
        return `${k} ${n}`;
      });
      S.nosplit[jid] = { words, src, sources: Array.isArray(j.sources) ? j.sources : null };
      // P120：抄来的那批给一颗"整批撤"的按钮。抄错片时，一个个点是最没意义的工作。
      const copyKeys = Object.keys(by).filter((k) => k.indexOf('copy:') === 0);
      const undoBtns = copyKeys.map((k) => {
        const fj = k.slice(5);
        return `<button class="btn sm ghost" style="font-size:12px;padding:1px 6px;margin-left:6px"
                  title="撤掉从 ${esc(fj)} 抄来的 ${by[k]} 个；手点的一个不动"
                  onclick="LanesUI.undoNosplitFrom('${esc(jid)}','${esc(fj)}',this)">撤抄来的</button>`;
      }).join('');
      el.innerHTML = `· <span style="color:var(--fg3)">已不收 ${words.length} 个（${esc(bits.join(' · '))}）</span>${undoBtns}`;
      // P121：来源改成一张能多选的表。以前只有一句"手点 1 · 抄自 x 2"，
      // 想撤两批就得点两次、每次重新数剩几个；来源有词有数有时间，就该摆成表。
      renderNosplitSources(jid, j.sources, j.at_file, words.length);
    } catch (e) { /* 名单读不到就不显示来源，别把整块打成错误 */ }
  }

  // 来源表：一行一个来源（勾选），底下一次撤选中的。手点的那批也在表里——
  // 但不默认勾上：它是最该被保护的一批（人一个一个点出来的），默认勾上等于给误触铺路。
  function renderNosplitSources(jid, sources, atFile, total) {
    const box = $('nosplitSrcBox');
    if (!box) return;
    const list = Array.isArray(sources) ? sources : [];
    if (!list.length) { box.innerHTML = ''; return; }
    const kindCn = (k) => (k === 'hand' ? '手点' : (k === 'copy' ? '抄来的' : '来源不明'));
    const rows = list.map((s, k) => {
      const last = k === list.length - 1;
      const name = s.kind === 'copy' ? ('抄自 ' + (s.from_job || '?')) : kindCn(s.kind);
      const words = Array.isArray(s.words) ? s.words : [];
      return `<tr${last ? ' style="border-bottom:none"' : ''}>
        <td style="padding:3px 6px 3px 0;border-bottom:1px solid var(--line)">
          <input type="checkbox" data-nsrc="${esc(s.src)}"${s.kind === 'hand' ? '' : ' checked'}
                 style="vertical-align:-2px"></td>
        <td style="padding:3px 8px 3px 0;border-bottom:1px solid var(--line)">${esc(name)}</td>
        <td style="padding:3px 8px 3px 0;border-bottom:1px solid var(--line);color:var(--accent)">${Number(s.n) || 0} 个</td>
        <td style="padding:3px 8px 3px 0;border-bottom:1px solid var(--line);color:var(--fg3)">${esc(words.join('、'))}</td>
      </tr>`; }).join('');
    box.innerHTML = `<details${list.length > 1 ? ' open' : ''} style="margin:2px 0 0 64px">
      <summary style="cursor:pointer;font-size:12px">来源表：${list.length} 个来源 · 共 ${Number(total) || 0} 个词
        <span style="color:var(--fg3)"> · 撤的时候按来源整批撤，一次可以选好几个</span></summary>
      <div style="margin-top:6px;display:flex;gap:8px;align-items:flex-start;flex-wrap:wrap">
        <table style="border-collapse:collapse;font-size:12px">
          <tr class="cb-head"><td style="padding:2px 6px 2px 0">选</td><td style="padding:2px 8px 2px 0">来源</td>
            <td style="padding:2px 8px 2px 0">词数</td><td style="padding:2px 8px 2px 0">是哪些词</td></tr>
          ${rows}
        </table>
        <div style="display:flex;flex-direction:column;gap:4px">
          <button class="btn sm ghost" type="button" onclick="LanesUI.undoNosplitSrc('${esc(jid)}', this, true)">撤选中的（先看）</button>
          <span style="font-size:12px;color:var(--fg3)">${esc(atFile ? ('这份名单最后一次写盘：' + atFile) : '这份名单没记时间（旧文件）')}</span>
          <span id="nosplitSrcMsg" style="font-size:12px;color:var(--fg3);max-width:320px"></span>
        </div>
      </div>
    </details>`;
  }

  // P117：补词"不收"。
  // 自动补进来的词猜得对不对没人能预先保证；补错时以前只能改源码删，那就等于
  // 每一片都得人守着。这里点一下就把它写进这一片的 nosplit_block.json，
  // 下次渲染场景补词时跳过。**不重渲**——已经渲过的帧不会自己重画，
  // 所以回话里必须写清"下次渲染生效"，否则人会以为按了没反应。
  async function dropNosplit(jid, word, el) {
    const btn = el || null;
    if (btn) { btn.disabled = true; }
    try {
      const r = await fetch(`/api/job/${encodeURIComponent(jid)}/codev/nosplit-block`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ word: String(word || ''), drop: true }),
      });
      const j = await r.json().catch(() => ({}));
      if (!r.ok || !j || j.ok !== true) throw new Error(String((j && j.error) || ('HTTP ' + r.status)));
      if (btn) {
        btn.disabled = true;
        btn.textContent = '✓ 已不收';
        btn.style.color = 'var(--fg3)';
        btn.style.borderStyle = 'dashed';
        btn.title = `这一片不收「${word}」：下次渲这一片时生效`;
      }
      // P118：名单改了但帧还是旧的——这时候不给一句"要不要现在补一遍"，
      // 人只会以为点了没反应（页面上看不出任何变化：帧没动、账没动）。
      // 补算是贵活，所以只给按钮，不替人自动跑。
      if (!j || j.changed !== false) {
        nosplitOfferRerender(jid, `「${word}」已不收`);
      }
    } catch (e) {
      if (btn) { btn.disabled = false; }
      const box = $('nosplitBox');
      if (box) {
        const tip = document.createElement('span');
        tip.style.color = 'var(--bad)';
        tip.textContent = ' 写不进名单：' + String((e && e.message) || e);
        box.appendChild(tip);
      }
    }
  }

  // P118：名单改动之后，"现在补算"这件事要摆在人眼前。
  // 只给按钮不给自动跑：整段补算要重渲几百帧，没人按下去就不该替人花这笔时间。
  function nosplitOfferRerender(jid, head) {
    const tail = $('nosplitTail');
    if (!tail) return;
    tail.innerHTML = '';
    const tip = document.createElement('span');
    tip.style.cssText = 'color:var(--warn);margin-left:8px';
    tip.textContent = `${head}，但帧还是旧的：`;
    const b = document.createElement('button');
    b.className = 'ghost nosplit-rr';
    b.type = 'button';
    b.style.cssText = 'font-size:12px;padding:1px 6px;margin-left:4px';
    b.textContent = '顺手补算整段';
    b.title = '从第 1 帧起重渲这一整段。补词会落到哪几镜看不出来，整段最稳，也比只补一镜贵';
    b.addEventListener('click', () => nosplitRerender(jid, b));
    tail.appendChild(tip);
    tail.appendChild(b);
  }

  // 整段补算 = POST shot:0（和每镜表上那颗按钮走同一个入口，不另开一条路）。
  // 回话写在自己这一行里，不借 probeAliveAt 那一格——那格是"帧探活"的句子，
  // 被补算的进度盖掉之后，人就不知道那几帧到底还能不能点开。
  async function nosplitRerender(jid, btn) {
    if (!jid) return;
    if (btn) { btn.disabled = true; btn.textContent = '提交中…'; }
    try {
      const r = await fetch(`/api/job/${encodeURIComponent(jid)}/codev/render`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ shot: 0 }),
      });
      const j = await r.json().catch(() => ({}));
      if (!r.ok || !j || j.error) {
        throw new Error(String((j && j.error) || ('HTTP ' + r.status)));
      }
      if (btn) {
        btn.textContent = `✓ 已提交：从第 ${j.start} 帧起在补算`;
        btn.title = '跑完会自动刷新这一屏';
      }
      watchRerender(jid, 0);
    } catch (e) {
      if (btn) { btn.disabled = false; btn.textContent = '顺手补算整段'; }
      const tail = $('nosplitTail');
      if (tail) {
        const t = document.createElement('span');
        t.style.cssText = 'color:var(--bad);margin-left:6px';
        t.textContent = ' 没起来：' + String((e && e.message) || e);
        tail.appendChild(t);
      }
    }
  }

  // P118：从别的片抄名单。输入框用页内的，不弹原生 prompt——
  // 原生 prompt 在渲染器里会把整页卡死（这个坑 P95 就踩过一次）。
  // P119：`force` 为假时先给一份预览（dry，不写盘），页面上挂一颗「确实抄」，
  // 点了才带 force 再进来一次。写操作不能"点了才知道结果"。
  // P120：改某一镜"念什么"。存/自动两条路分开——留空是"这一镜不念"，
  // "自动"才是删掉覆盖回到自动抽句；把两者混成一个按钮，人就说不清自己要哪个。
  async function saveVoiceText(jid, i, btn, restore) {
    const inp = $('vt' + i);
    const out = $('vtMsg');
    const say = (txt, color) => {
      if (!out) return;
      out.textContent = ' ' + txt;
      out.style.color = color || 'var(--fg3)';
    };
    if (!jid) { say('缺任务号', 'var(--warn)'); return; }
    const payload = restore ? { shot: i, restore: true } : { shot: i, text: (inp ? inp.value : '') };
    const b0 = btn ? btn.textContent : '';
    if (btn) { btn.disabled = true; btn.textContent = '…'; }
    try {
      const r = await fetch(`/api/job/${encodeURIComponent(jid)}/codev/voice-text`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const j = await r.json().catch(() => ({}));
      if (!r.ok || !j || j.ok !== true) {
        throw new Error(String((j && j.error) || ('HTTP ' + r.status)));
      }
      say(`镜${i + 1}：${j.note || '已存'}（这一片共 ${j.n || 0} 镜改过）`, 'var(--ok)');
      // 抬头那个「改过 N 镜」也得跟着变，否则行里写着改过、抬头还写 2 镜
      const cnt = $('vtCnt');
      if (cnt) cnt.textContent = (Number(j.n) || 0) ? ('改过 ' + (Number(j.n) || 0) + ' 镜') : '';
      // 存完立刻把那一行的三态改掉。不刷新整屏（刷新会把滚动位置、展开状态全丢掉），
      // 但状态必须变——否则"存了却还写着自动"，人会以为没生效又点一次。
      const st = $('vts' + i);
      if (st) {
        const act = j.act || (restore ? 'restore' : 'set');
        st.textContent = act === 'restore' ? '自动' : (act === 'clear' ? '不念' : '改过');
        st.style.color = act === 'set' ? 'var(--accent)' : 'var(--fg3)';
      }
    } catch (e) {
      say(String(e.message || e), 'var(--bad)');
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = b0; }
    }
  }

  // P121：按镜看「只展开出问题的」。一镜一块的折叠解决的是"页面太长"，
  // 但 20 镜的片子里，出问题的往往只有两三块，其余十几块折着也是噪音——
  // 点开一块、看了、发现没问题、再点下一块，这个过程比滚屏还慢。
  // 注意：这里不隐藏任何块，只改 open。隐藏的话"哪几块是好的"也一起看不到了。
  function ctBlocks(btn) {
    const host = (btn && btn.closest ? btn.closest('#ctFold') : null) || document.getElementById('ctFold');
    if (!host) return [];
    return Array.prototype.slice.call(host.querySelectorAll('details[data-cti]'));
  }

  function ctOnlyBad(btn) {
    const blocks = ctBlocks(btn);
    if (!blocks.length) return;
    let bad = 0;
    blocks.forEach((el) => {
      const isBad = el.dataset.ctbad === '1';
      el.open = isBad;
      if (isBad) bad += 1;
    });
    const msg = document.getElementById('ctOnlyMsg');
    if (msg) {
      msg.textContent = bad
        ? `只展开 ${bad} 块出问题的（共 ${blocks.length} 块）`
        : `这 ${blocks.length} 块都没问题——没有可展开的，缺帧与跟上镜一样时会自动标出来`;
      msg.style.color = bad ? 'var(--warn)' : 'var(--fg3)';
    }
  }

  function ctExpandAll(btn, open) {
    const blocks = ctBlocks(btn);
    blocks.forEach((el) => { el.open = !!open; });
    const msg = document.getElementById('ctOnlyMsg');
    if (msg) { msg.textContent = open ? `全展开 ${blocks.length} 块` : `全折起（${blocks.length} 块）`; msg.style.color = 'var(--fg3)'; }
  }

  // P121：念法表跨片搬。模板只搬"这些字怎么念"，不搬音色与语速——同一系列里
  // 常换音色、不换念法，两件事捆一起，换个音色就得重抄一遍念法。
  // 套用做成两步（预览 → 确实套上）：整表搬家一按就冲掉整片念法，而这里没有撤销键。
  function vtTplSay(txt, color) {
    const el = $('vtTplMsg');
    if (!el) return;
    el.textContent = ' ' + txt;
    el.style.color = color || 'var(--fg3)';
  }

  async function loadVoiceTpl(jid) {
    const sel = $('vtTplPick');
    if (!jid || !sel) return;
    try {
      const r = await fetch(`/api/job/${encodeURIComponent(jid)}/codev/voice-tpl`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ list: true }),
      });
      const j = await r.json().catch(() => ({}));
      if (!r.ok || !j || j.error) throw new Error(String((j && j.error) || ('HTTP ' + r.status)));
      const items = Array.isArray(j.items) ? j.items : [];
      sel.innerHTML = '<option value="">套模板…</option>' + items.map((it) =>
        `<option value="${esc(it.id)}">${esc(it.name)}（${Number(it.n) || 0} 条`
        + `${it.off ? ` · ${Number(it.off)} 条不念` : ''}）</option>`).join('');
      if (!items.length) vtTplSay('模板库还是空的：先起个名存一个', 'var(--fg3)');
      else vtTplSay(`${items.length} 个模板可选`, 'var(--fg3)');
    } catch (e) {
      vtTplSay('读模板失败：' + String((e && e.message) || e), 'var(--bad)');
    }
  }

  async function saveVoiceTpl(jid, btn) {
    const inp = $('vtTplName');
    const name = String((inp && inp.value) || '').trim();
    if (!jid) { vtTplSay('缺任务号', 'var(--warn)'); return; }
    if (!name) { vtTplSay('先起个名字（这一片存的是整张表）', 'var(--warn)'); return; }
    const b0 = btn ? btn.textContent : '';
    if (btn) { btn.disabled = true; btn.textContent = '…'; }
    try {
      const r = await fetch(`/api/job/${encodeURIComponent(jid)}/codev/voice-tpl`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ save: name }),
      });
      const j = await r.json().catch(() => ({}));
      if (!r.ok || !j || j.error) throw new Error(String((j && j.error) || ('HTTP ' + r.status)));
      vtTplSay(j.note || '存好了', 'var(--ok)');
      if (inp) inp.value = '';
      await loadVoiceTpl(jid);
    } catch (e) {
      vtTplSay('没存上：' + String((e && e.message) || e), 'var(--bad)');
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = b0; }
    }
  }

  async function applyVoiceTpl(jid, btn, dry) {
    const sel = $('vtTplPick');
    const tid = sel ? String(sel.value || '') : '';
    if (!jid) { vtTplSay('缺任务号', 'var(--warn)'); return; }
    if (!tid) { vtTplSay('先在左边选一个模板', 'var(--warn)'); return; }
    const b0 = btn ? btn.textContent : '';
    if (btn) { btn.disabled = true; btn.textContent = '…'; }
    try {
      const r = await fetch(`/api/job/${encodeURIComponent(jid)}/codev/voice-tpl`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ apply: tid, dry: !!dry }),
      });
      const j = await r.json().catch(() => ({}));
      if (!r.ok || !j || j.error) throw new Error(String((j && j.error) || ('HTTP ' + r.status)));
      if (dry) {
        vtTplSay(j.note || '预览', 'var(--fg3)');
        if (btn) {
          btn.disabled = false;
          btn.textContent = '确实套上';
          btn.dataset.vtSure = '1';
        }
        return;
      }
      vtTplSay(j.note || '套上了', 'var(--ok)');
      // 就地写回每一行的值和三态：整屏刷新会把展开状态和滚动位置丢掉，
      // 而人正在看的恰恰是"哪几镜被套了"。
      const texts = j.texts || {};
      Object.keys(texts).forEach((k) => {
        const i = Number(k);
        const inp = $('vt' + i);
        if (!inp) return;
        const v = String(texts[k] == null ? '' : texts[k]);
        inp.value = v;
        const st = $('vts' + i);
        if (st) {
          st.textContent = v.trim() ? '改过' : '不念';
          st.style.color = v.trim() ? 'var(--accent)' : 'var(--fg3)';
        }
      });
      const n = Object.keys(texts).length;
      const cnt = $('vtCnt');
      if (cnt) cnt.textContent = n ? ('改过 ' + n + ' 镜') : '';
    } catch (e) {
      vtTplSay('没套上：' + String((e && e.message) || e), 'var(--bad)');
    } finally {
      if (btn) {
        btn.disabled = false;
        if (!dry) { btn.textContent = b0; btn.dataset.vtSure = ''; }
      }
    }
  }

  // P120：撤掉"抄自某一片"的那一整批。名单是这一片"下次怎么渲"的唯一依据，
  // 撤错了没有撤销键，所以先预览（撤几个、剩几个、哪几个），再点第二下才真撤。
  async function undoNosplitFrom(jid, fj, btn, force) {
    const out = $('nosplitCopyTail');
    const say = (txt, color) => {
      if (!out) return;
      out.textContent = ' ' + txt;
      out.style.color = color || 'var(--fg3)';
    };
    if (btn) btn.disabled = true;
    try {
      const body = force ? { undo_from: fj } : { undo_from: fj, dry: true };
      const r = await fetch(`/api/job/${encodeURIComponent(jid)}/codev/nosplit-block`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      const j = await r.json().catch(() => ({}));
      if (!r.ok || !j || j.ok !== true) {
        throw new Error(String((j && j.error) || ('HTTP ' + r.status)));
      }
      if (j.dry) {
        const pv = j.preview || {};
        if (!Number(pv.hit_n)) {
          say(`从 ${fj} 抄来的词已经都不在名单里了，不用撤`, 'var(--ok)');
          return;
        }
        if (out) {
          const hit = pv.hit || [];
          out.innerHTML = ` 从 ${esc(String(fj))} 抄来 ${Number(pv.hit_n)} 个（${esc(hit.slice(0, 6).join('、'))}${hit.length > 6 ? '…' : ''}）`
            + ` · 撤完剩 ${Number(pv.after_n)} 个`
            + `<button class="ghost" type="button" style="font-size:12px;padding:1px 6px;margin-left:6px"
                 title="${esc(String(hit.join('、')))}">确实撤</button>`
            + '<span style="color:var(--fg3)">　这次没写盘</span>';
          out.style.color = 'var(--fg3)';
          const okBtn = out.querySelector('button');
          if (okBtn) okBtn.addEventListener('click', () => undoNosplitFrom(jid, fj, okBtn, true));
        }
        return;
      }
      say(j.note || `撤了 ${(j.removed || []).length} 个`, 'var(--ok)');
      // 名单变了，来源那句要跟着重读：还挂着"抄自 x 3"就是没撤干净
      loadNosplit(jid);
    } catch (e) {
      say(String(e.message || e), 'var(--bad)');
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  // P121：按来源表一次撤多批。和 undoNosplitFrom 一样先看后做，但可以一次选好几批。
  // 没选任何来源时什么都不做（不是"全撤"）——全撤太容易误触，要全撤就逐个勾上。
  async function undoNosplitSrc(jid, btn, dry) {
    const box = $('nosplitSrcBox');
    const msg = $('nosplitSrcMsg');
    const say = (txt, color) => {
      if (!msg) return;
      msg.textContent = ' ' + txt;
      msg.style.color = color || 'var(--fg3)';
    };
    if (!jid) { say('缺任务号', 'var(--warn)'); return; }
    const picked = box
      ? Array.prototype.slice.call(box.querySelectorAll('input[data-nsrc]'))
        .filter((x) => x.checked).map((x) => x.getAttribute('data-nsrc'))
      : [];
    if (!picked.length) { say('先勾上面表里的来源（一个都没勾就什么都不做）', 'var(--warn)'); return; }
    const b0 = btn ? btn.textContent : '';
    if (btn) { btn.disabled = true; btn.textContent = '…'; }
    try {
      const r = await fetch(`/api/job/${encodeURIComponent(jid)}/codev/nosplit-block`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ undo_src: picked, dry: !!dry }),
      });
      const j = await r.json().catch(() => ({}));
      if (!r.ok || !j || j.ok !== true) {
        throw new Error(String((j && j.error) || ('HTTP ' + r.status)));
      }
      if (dry) {
        const pv = j.preview || {};
        if (!Number(pv.hit_n)) {
          say(j.note || '这几批已经不在名单里了，不用撤', 'var(--ok)');
          return;
        }
        if (msg) {
          msg.innerHTML = ` 撤 ${Number(pv.hit_n)} 个（${esc((pv.hit || []).slice(0, 8).join('、'))}`
            + `${(pv.hit || []).length > 8 ? '…' : ''}） · 撤完剩 ${Number(pv.after_n)} 个`
            + `<button class="ghost" type="button" style="font-size:12px;padding:1px 6px;margin-left:6px">确实撤</button>`
            + '<span style="color:var(--fg3)">　这次没写盘</span>';
          msg.style.color = 'var(--fg3)';
          const okBtn = msg.querySelector('button');
          if (okBtn) okBtn.addEventListener('click', () => undoNosplitSrc(jid, okBtn, false));
        }
        return;
      }
      say(j.note || `撤了 ${(j.removed || []).length} 个`, 'var(--ok)');
      // 名单变了：来源表与那句"已不收 N 个"都要重读，否则表里还挂着刚撤掉的那批。
      loadNosplit(jid);
      nosplitOfferRerender(jid, '名单变了');
    } catch (e) {
      say(String(e.message || e), 'var(--bad)');
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = b0; }
    }
  }

  async function copyNosplit(jid, btn, force) {
    const inp = $('nosplitFrom');
    const from = String((inp && inp.value) || '').trim();
    const out = $('nosplitCopyTail');
    const say = (txt, color) => {
      if (!out) return;
      out.textContent = ' ' + txt;
      out.style.color = color || 'var(--fg3)';
    };
    if (!from) { say('先填那一版的任务号', 'var(--warn)'); if (inp) inp.focus(); return; }
    const b0 = btn ? btn.textContent : '';
    if (btn) { btn.disabled = true; btn.textContent = force ? '抄…' : '看看…'; }
    try {
      const body = force ? { from_job: from } : { from_job: from, dry: true };
      const r = await fetch(`/api/job/${encodeURIComponent(jid)}/codev/nosplit-block`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      const j = await r.json().catch(() => ({}));
      if (!r.ok || !j || j.ok !== true) {
        throw new Error(String((j && j.error) || ('HTTP ' + r.status)));
      }
      if (btn) { btn.textContent = b0; btn.disabled = false; }
      if (j.dry) {
        const pv = j.preview || {};
        if (Number(pv.add_n) === 0) {
          say(`它那 ${Number(pv.other_n) || 0} 个词本片都已经不收了，不用抄`, 'var(--ok)');
          return;
        }
        // 会超 60 时先说清楚，但不在这儿拦——拦在写接口那里，那里才是唯一判据。
        if (out) {
          out.innerHTML = ` 它一共 ${Number(pv.other_n) || 0} 个 · 本片已有 ${Number(pv.have_n) || 0} 个 · `
            + `抄过来加 ${Number(pv.add_n) || 0} 个（成 ${Number(pv.after_n) || 0} 个${
              pv.over ? '，<span style="color:var(--bad)">超 60 上限，写不进去</span>' : ''}）`
            + `<button class="ghost" type="button" style="font-size:12px;padding:1px 6px;margin-left:6px"
                 title="${esc(String((pv.add || []).join('、')))}">确实抄</button>`
            + '<span style="color:var(--fg3)">　这次没写盘</span>';
          out.style.color = 'var(--fg3)';
          const okBtn = out.querySelector('button');
          if (okBtn) okBtn.addEventListener('click', () => copyNosplit(jid, okBtn, true));
        }
        return;
      }
      if (!Number(j.merged)) {
        say(String(j.note || '一个不缺，没改动'), 'var(--ok)');
        return;
      }
      // 新并进来的词要当场出现在那一行里，否则人得刷新才敢相信抄成功了。
      const chips = $('nosplitChips');
      const had = new Set(Array.from(document.querySelectorAll('.nosplit-drop'))
        .map((x) => String(x.dataset.word || '')));
      if (chips) {
        (j.words || []).forEach((w) => {
          if (had.has(String(w))) return;
          const c = document.createElement('button');
          c.className = 'ghost nosplit-drop';
          c.type = 'button';
          c.dataset.word = String(w);
          c.style.cssText = 'font-size:12px;padding:1px 6px;margin:0 4px 2px 0';
          c.title = `这一片不收「${w}」这个词：下次渲这一片时生效，已经渲过的帧不会自己重画`;
          c.textContent = '✕ ' + w;
          c.addEventListener('click', () => dropNosplit(jid, w, c));
          chips.appendChild(c);
        });
      }
      const cnt = $('nosplitBlockedN');
      if (cnt) {
        // 抄完的来源就变了，一并重读一次：那句"已不收 N 个（手点 3 · 抄自 x 1）"要跟上。
        loadNosplit(jid);
      }
      say(`并进 ${Number(j.merged)} 个（它一共 ${Number(j.merged) + Number(j.skipped || 0)} 个），`
          + `本片现在 ${Number(j.n)} 个`, 'var(--ok)');
      nosplitOfferRerender(jid, '名单变了');
    } catch (e) {
      if (btn) { btn.textContent = b0; btn.disabled = false; }
      say('抄不进来：' + String((e && e.message) || e), 'var(--bad)');
    }
  }

  // P116：这一片自己的警告时间线。
  // 全局那条账（P115 的脚本）回答的是"整个盘上有没有脏"；可站在这条片子面前，
  // 人想知道的是"我这片干净吗、上几次脏过没有、什么时候转干净的"——那是另一句话。
  // P117：加了两个东西。① 每行行尾写"和上一条比"（+2 → 0 这种），单看一个数
  // 分不出"一直在 0"和"刚从 3 掉到 0"；② 每条都能点开看当次 problems/warnings
  // 原文——账里本来就存着，只显示条数等于让人拿不到证据。
  async function loadWarnHist(jid) {
    const box = $('codevWarnHist');
    if (!box) return;
    try {
      const r = await fetch(`/api/job/${encodeURIComponent(jid)}/codev/warn-history`);
      const j = await r.json();
      if (!r.ok || !j) throw new Error(String((j && j.error) || ('HTTP ' + r.status)));
      const rows = Array.isArray(j.rows) ? j.rows : [];
      // P118：这几行到底从哪来的、全盘账有多大，先存下来——抬头要照实说。
      S.warnRows = S.warnRows || {};
      S.warnRows[jid] = rows;
      S.warnMeta = S.warnMeta || {};
      S.warnMeta[jid] = {
        from: String(j.from || 'none'), dir: String(j.dir || ''),
        ledger_n: Number(j.ledger_n || 0), dirs_n: Number(j.ledger_dirs_n || 0),
        ledger_at: String(j.ledger_at || ''),
      };
      if (!rows.length) {
        box.innerHTML = `<div class="qc-h">🕒 警告时间线</div>
          <div class="meta-row">这片还没在账上留过出片记录：第一次跑完会自动记一条，不用手动跑脚本。</div>`;
        return;
      }
      paintWarnHist(jid, false);
    } catch (e) {
      box.innerHTML = `<div class="qc-h">🕒 警告时间线</div>
        <div class="meta-row" style="color:var(--bad)">读不到：${esc(String((e && e.message) || e))}</div>`;
    }
  }

  // P118：时间线原来压到最近 8 条就收了，抬头只写一句"下面只列最近 8 次"——
  // 更早的那些其实一直在盘上那条全局账里躺着，页面没有入口，等于看不见。
  // 接口本来就一次把这一片的全部行都取回来了，所以"展开更早的 N 次"不用再请求。
  // 同时照实交代来源：账里有这一片就说"从全局账里按目录切的"；账里没有就说
  // "这是现读它的出片账"——不能把现读的说成账里早就有。
  function paintWarnHist(jid, all) {
    const box = $('codevWarnHist');
    const rows = (S.warnRows || {})[jid] || [];
    if (!box || !rows.length) return;
    const meta = (S.warnMeta || {})[jid] || {};
    const tot = (x) => Number(x.problems_n || 0) + Number(x.warnings_n || 0);
    const dirtyN = rows.filter((x) => tot(x) > 0).length;
    // P119：只看脏的。一条跑了三十遍的片子，时间线里大多数行都是"问题 0 · 提醒 0"，
    // 想找"哪几次真出过事"得一行一行往下扫。这个开关不是过滤器做减法，
    // 而是换一本账（B）：脏行自己排队、自己比差值——跟干净行比差值没有意义。
    const onlyDirty = !!(S.warnDirty || {})[jid];
    const B = onlyDirty ? rows.filter((x) => tot(x) > 0) : rows;
    // 最后一次"从脏转干净"：找最后一条 i，i-1 脏、i 干净。找不到就是"从来没脏过"
    // 或者"现在还是脏的"——两种都说清楚，别让人自己从列表里数。
    let cleanAt = null;
    for (let i = rows.length - 1; i >= 1; i -= 1) {
      if (tot(rows[i]) === 0 && tot(rows[i - 1]) > 0) { cleanAt = rows[i].at; break; }
    }
    const tail = all ? B : B.slice(-8);
    const baseIdx = B.length - tail.length;
    const olderN = all ? 0 : baseIdx;
    if (!B.length) {
      box.innerHTML = `<div class="qc-h">🕒 警告时间线
          <span class="hint">${rows.length} 次全部干净</span></div>
        <div class="meta-row" style="color:var(--fg3)">只看脏的：一片干净的片子在这里是空的，不是没读到。</div>`;
      return;
    }
    // 单行的渲染抽成 warnRow：展开以后要在"更早的"和"最近 8 次"之间插一行分界，
    // 用 forEach + 插入比在 map 里做手脚清楚（也不容易两次渲染走岔）。
    const warnRow = (x, k) => {
      const n = tot(x);
      const idx = baseIdx + k;
      const prev = idx > 0 ? tot(B[idx - 1]) : null;
      const d = (prev == null) ? '—' : (n - prev === 0 ? '持平' : ((n - prev > 0 ? '+' : '') + (n - prev)));
      const dColor = (prev == null || n - prev === 0) ? 'var(--fg3)'
        : (n - prev > 0 ? 'var(--bad)' : 'var(--ok)');
      const c = n ? 'var(--bad)' : 'var(--ok)';
      const loud = (x.loud_lufs == null || x.loud_lufs === '') ? '—'
        : Number(x.loud_lufs).toFixed(2) + ' LUFS';
      const probs = Array.isArray(x.problems) ? x.problems : [];
      const warns = Array.isArray(x.warnings) ? x.warnings : [];
      const more = (Number(x.problems_n || 0) > probs.length || Number(x.warnings_n || 0) > warns.length)
        ? '<div style="color:var(--fg3)">（原文只留前 5 条）</div>' : '';
      const detail = (probs.length || warns.length)
        ? `<div style="padding:2px 0 4px 148px">
            ${probs.map((t) => `<div style="color:var(--bad)">✗ ${esc(String(t))}</div>`).join('')}
            ${warns.map((t) => `<div style="color:var(--warn)">△ ${esc(String(t))}</div>`).join('')}
            ${more}</div>`
        : '<div style="padding:2px 0 4px 148px;color:var(--fg3)">这一趟没留问题也没留提醒。</div>';
      // 往回翻出来的那几条压一层淡底：不然"展开后第 1 行"和"最新那行"长得一样，
      // 人会以为顺序反了。0.018 的透明度在这套深色底上等于没有（真机截图看不出），
      // 所以压到 0.045，另外在分界处插一行文字——颜色靠不住，字最靠得住。
      const oldBg = (all && k < B.length - 8) ? 'background:rgba(255,255,255,0.045);' : '';
      return `<details class="wh-row" style="border-bottom:1px dashed var(--line);${oldBg}">
        <summary style="display:flex;gap:12px;align-items:baseline;padding:4px 0;cursor:pointer">
          <span style="color:var(--fg3);min-width:136px">${esc(String(x.at || '—'))}</span>
          <span style="color:${c};min-width:104px">问题 ${Number(x.problems_n || 0)} · 提醒 ${Number(x.warnings_n || 0)}</span>
          <span style="color:${dColor};min-width:56px">${esc(String(d))}</span>
          <span style="color:var(--fg3)">画面 ${esc(String(x.hud_verdict || '—'))} · 尺子 ${esc(String(x.hud_ruler || '—'))} · 音量 ${esc(loud)}</span>
        </summary>${detail}</details>`;
    };
    // 展开以后在"更早的"和"最近 8 次"之间插一句分界：几条淡底 + 8 条正常底，
    // 单靠底纹分不清哪边是新的，一句"以上是更早的 N 次"最省事。
    const sepAt = (all && B.length > 8) ? B.length - 8 : -1;
    const parts = [];
    tail.forEach((x, k) => {
      if (k === sepAt) {
        parts.push(`<div style="color:var(--fg3);padding:4px 0 4px 4px;border-top:1px dashed var(--line);margin-top:3px">以上是更早的 ${sepAt} 次 · 以下是最近 8 次</div>`);
      }
      parts.push(warnRow(x, k));
    });
    const line = parts.join('');
    const fromTxt = meta.from === 'ledger'
      ? `这 ${rows.length} 次是从盘上那条全局账（_warn_history.json）里按这一片的目录切出来的`
      : (meta.from === 'report'
        ? '全局账里还没有这一片：这一条是现读它的出片账，跑完下一次收尾才会记进账'
        : `这一片在账里没有记录，目录是「${String(meta.dir || '—')}」`);
    const scaleTxt = meta.ledger_n
      ? ` · 全局账 ${meta.ledger_n} 条 / ${meta.dirs_n} 个目录` : '';
    const moreBtn = olderN
      ? `<button class="ghost" type="button" style="font-size:12px;padding:1px 6px;margin-left:8px"
           title="更早的那些一直在账里，展开不再请求接口"
           onclick="LanesUI.moreWarnHist('${esc(String(jid))}')">展开更早的 ${olderN} 次</button>`
      : (all && B.length > 8 ? '<span style="color:var(--fg3)"> · 已展开全部</span>' : '');
    // P119：开关本身要能看出"现在在哪一档"。只在有脏行时才给——一片从来没错过的片子，
    // 摆一个点了没反应的按钮比不摆更让人困惑。
    const dirtyBtn = dirtyN
      ? `<button class="ghost" type="button" style="font-size:12px;padding:1px 6px;margin-left:8px"
           title="${onlyDirty ? '回到全部 ' + rows.length + ' 次' : '只列留过警的 ' + dirtyN + ' 次'}"
           onclick="LanesUI.toggleWarnDirty('${esc(String(jid))}')">${
             onlyDirty ? `只看脏的 ✓（看全部 ${rows.length} 次）` : `只看脏的（${dirtyN} 次）`}</button>`
      : '';
    box.innerHTML = `<div class="qc-h">🕒 警告时间线
        <span class="hint">这片刻过 ${rows.length} 次，其中 ${dirtyN} 次留过警${
          onlyDirty ? `（只看脏的：${B.length} 条）` : ''}${
          olderN ? `（下面只列最近 ${tail.length} 次）` : ''}${
          cleanAt ? ` · 最后一次从脏转干净：${esc(String(cleanAt))}` : ''}</span>
      </div>
      <div class="meta-row" style="color:var(--fg3)">${esc(fromTxt)}${esc(scaleTxt)}${moreBtn}${dirtyBtn}</div>
      ${line}`;
  }

  // P119：「只看脏的」开关。切到脏账时顺手展开全部——脏行本来就不多，
  // 再折叠一次等于让人多点一下才看得到自己想看的东西。
  function toggleWarnDirty(jid) {
    S.warnDirty = S.warnDirty || {};
    S.warnDirty[jid] = !S.warnDirty[jid];
    paintWarnHist(jid, !!S.warnDirty[jid]);
  }

  function moreWarnHist(jid) {
    paintWarnHist(jid, true);
  }

  // P104：帧图探活；P105 改成探三帧；P106 改成探"比点清单里那几张"。
  // 只探第 0 帧的毛病：第 0 帧单独丢了（改名、被清理一半），其他帧都在，
  // 也照样整页退成纯文本——把能点的证据藏了。所以过半能取到就算通。
  // P106：固定探首/中/末仍不贴人——页面上真正被点的是比点那几帧。
  // 有比点清单就探那几个帧号（最多 4 个，多了按首/中/次末/末取），
  // 没有才退回首/中/末。这样"你点得开的那几张"和"被检查过的那几张"是同一批。
  // 坑（第 36 轮真机踩的）：本服务**不支持 HEAD**，返回 501，一探就"失败"，
  // 于是把所有好链接都退成了纯文本。改成 GET 带 Range，只取一个字节；
  // 服务不认 Range 也就是多下一帧（200 KB），比留一堆死链便宜。
  // P107：探活那一行的一句话（上次探于 …）。没有做过就照实说"这一屏还没探过"，
  // 不能空着——空着一句没写，人会把"没探"读成"都正常"。
  function aliveAtText(jid) {
    // P108：本屏刚探过就用本屏的（最即时），否则用服务端落盘的那一份——
    // 刷新、换浏览器、重启服务之后还是同一句话，而不是"这一屏还没探过"。
    const local = (S.aliveAt || {})[jid];
    const srv = (S.aliveSrv || {})[jid] || {};
    // P109：服务端有就优先它——时刻、点数、来源出自同一份账，不会"时间取本屏、点数取旧账"。
    const t = String(srv.at || local || '');
    if (!t) return '还没探过：点「再探一次」验一下这几帧还开不开。';
    const dn = Number((S.frameDeadN || {})[jid] || 0);
    // P109：探了几点、通几点、谁探的。只写"都开得开"分不出"人手点了一遍"和"进详情就自动跑了一遍"。
    const picks = Array.isArray(srv.picks) ? srv.picks.length : 0;
    const hitsRaw = (srv.hits === null || srv.hits === undefined) ? null : Number(srv.hits);
    const byTxt = ({ ui: '人手点的「再探一次」', auto: '进详情时自动探的',
                     api: '脚本探的' })[String(srv.by || '')] || '';
    const cnt = picks
      ? `${picks} 个点里 ${(hitsRaw === null ? Math.max(0, picks - dn) : hitsRaw)} 个开得开`
      : (dn ? `${dn} 个点打不开` : '都开得开');
    // P110：逐点耗时。只写通不通，慢盘和坏链看起来一样：帧都在、每张要等 800 毫秒，
    // 页面照样写"都开得开"，可人点开一张图要转半天。这里给最慢一点与总耗时。
    let slowTxt = '';
    const msRows = Array.isArray(srv.ms) ? srv.ms.filter((m) => m && Number(m.ms) >= 0) : [];
    if (msRows.length) {
      const worst = msRows.reduce((a, b) => (Number(b.ms) > Number(a.ms) ? b : a), msRows[0]);
      const totalMs = msRows.reduce((a, b) => a + Number(b.ms || 0), 0);
      slowTxt = `，${msRows.length} 点共 ${(totalMs / 1000).toFixed(1)} 秒、最慢一点 ${Math.round(Number(worst.ms))} 毫秒（第 ${Number(worst.idx)} 帧）`;
      // P110：判"慢盘"要扣掉第一个点。第一个点要吃建连的开销（真机第一次 413 毫秒、
      // 紧接着手点同一批点只要 9 毫秒），拿它当慢盘证据就是冤枉——慢盘的特征是
      // "每个点都慢"，不是"第一个点慢"。
      const rest = msRows.slice(1);
      const restWorst = rest.length
        ? rest.reduce((a, b) => (Number(b.ms) > Number(a.ms) ? b : a), rest[0])
        : null;
      if (restWorst && Number(restWorst.ms) >= 300) slowTxt += '，帧目录可能在慢盘上';
    }
    // P111：最近几次的耗时。单看当次说不出"是不是最近才变慢"，三次摆一行就看得出来了：
    // 12 → 90 → 380 是盘在恶化，400 → 9 是首点建连。最多说最近三条，多了反而看不清。
    let histTxt = '';
    const hist = Array.isArray(srv.hist) ? srv.hist.filter((h) => h && Number(h.n)) : [];
    if (hist.length > 1) {
      const tail = hist.slice(-3).map((h) => {
        const w = h.worst_ms == null ? '—' : Math.round(Number(h.worst_ms));
        return w + ' 毫秒';
      });
      histTxt = `；最近 ${tail.length} 次最慢一点：${tail.join(' → ')}`;
      const nums = hist.slice(-3).map((h) => Number(h.worst_ms || 0));
      if (nums.length >= 3 && nums[2] >= 300 && nums[0] > 0 && nums[2] > nums[0] * 2) {
        histTxt += '（一路在变慢，值得看一眼帧目录）';
      }
    }
    return '上次探于 ' + t + '（' + (byTxt ? byTxt + '，' : '') + cnt + slowTxt + '）' + histTxt;
  }

  // P111：「再对一次账」。对账是生成报告那一刻算的静态结论，归档账后来补齐了它不会自己变。
  // 这条只重算、不写产物：把每轮那句「对账：…」按服务端新结论就地换掉，并报一句总数。
  async function recheckGaps(jid) {
    const msg = document.querySelector('.gap-recheck-msg');
    if (msg) { msg.textContent = '重算中…'; msg.style.color = 'var(--fg3)'; }
    try {
      const r = await fetch(`/api/job/${encodeURIComponent(jid)}/codev/recheck`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}',
      });
      const j = await r.json();
      if (!r.ok || !j || j.ok !== true) {
        if (msg) { msg.textContent = '对账失败：' + String((j && j.error) || ('HTTP ' + r.status)); msg.style.color = 'var(--bad)'; }
        return;
      }
      let changed = 0;
      for (const one of (j.rounds || [])) {
        const el = document.querySelector('.gap-exit-check[data-gap-round="' + Number(one.round) + '"]');
        if (!el || !one.exit_check) continue;
        const next = '对账：' + String(one.exit_check);
        if (el.textContent.trim() !== next) changed += 1;
        el.textContent = next;
        el.style.color = one.exit_verdict === 'odds' ? 'var(--bad)' : 'var(--fg3)';
      }
      if (msg) {
        msg.textContent = `${j.n} 轮里 ${j.ok_n} 轮对得上` +
          (changed ? `；有 ${changed} 轮换过结论` : '；结论没变（归档账还是原样）') +
          `（重算于 ${j.at}）`;
        msg.style.color = changed ? 'var(--ok)' : 'var(--fg3)';
      }
    } catch (e) {
      if (msg) { msg.textContent = '对账失败：' + (e && e.message ? e.message : '网络错误'); msg.style.color = 'var(--bad)'; }
    }
  }

  // 委托一次就够：详情是整块重渲的，绑在元素上会随重渲一起丢。
  document.addEventListener('click', (ev) => {
    const t = ev.target;
    if (!t || !t.classList || !t.classList.contains('gap-recheck')) return;
    ev.preventDefault();
    recheckGaps(t.getAttribute('data-jid') || (S.sel || ''));
  });

  // P160：「重新体检」。同上，委托一次就够（详情整块重渲，绑元素会丢）。
  // 为什么要这颗按钮：体检结论是跟着"出片那一趟"算的，门限改了、或者片子被人动过，
  // 想知道"现在还行不行"，原来只能整条重跑——为了量一次重烧一条片，代价太大了。
  // 这颗按钮只读成片、只写 final_checks.json，不重渲、不改报告。
  document.addEventListener('click', async (ev) => {
    const t = ev.target;
    const b = t && t.closest ? t.closest('#mediaAgain') : null;
    if (!b) return;
    ev.preventDefault();
    ev.stopPropagation();
    const block = document.getElementById('mediaBlock');
    const jid = (block && block.dataset.jid) || S.sel || '';
    if (!jid) return;
    const rec = document.getElementById('mediaRec');
    const old = b.textContent;
    b.disabled = true;
    b.textContent = '量着…';
    if (rec) rec.textContent = '正在按现在的门限复量（只读成片，不重渲）…';
    try {
      const r = await fetch('/api/job/' + encodeURIComponent(jid) + '/media-check',
        { method: 'POST' });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.error || ('HTTP ' + r.status));
      const jd = d.judge || {};
      const bad = jd.problems || [], warn = jd.warnings || [];
      if (rec) {
        rec.innerHTML = (jd.ok ? '<span class="ok">通过</span>' : '<span class="bad">没过</span>')
          + (d.at ? ' · ' + esc(String(d.at).slice(11)) : '')
          // P161：量完写一句「按哪一档」。同一部片换档重检结论会变，
          // 不写档名，两屏结论摆在一起就成了自相矛盾。
          + (d.profile ? ' · 按 ' + esc(String(d.profile)) + ' 档量' : '')
          + (bad.length ? ' · <span class="bad">' + esc(bad.slice(0, 2).join('；')) + '</span>' : '')
          + (warn.length ? ' · ' + esc(warn.slice(0, 2).join('；')) : '')
          + (d.cfg_bad && d.cfg_bad.length
            ? ' · <span class="bad">配置里有坏键（按默认值量了）：' + esc(d.cfg_bad.join('、')) + '</span>'
            : '');
      }
      // 结论同时写回列表那一条：不然详情说"刚刚量过"、行上还挂着上一次的时间和原因，
      // 同一件事两个说法——这正是这批要收掉的那类毛病。
      const jj = (S.jobs || []).filter(function (x) {
        return String((x && x.id) || '') === String(jid);
      })[0];
      if (jj) {
        jj.media_ok = !!jd.ok;
        jj.media_bad = (jd.problems || []).slice(0, 2).join('；');
        jj.media_note = jj.media_bad
          || (jd.warnings || []).slice(0, 2).join('；')
          || '黑帧、静音、音画差、单镜长度都在门限里';
        jj.media_at = String(d.at || '');
        if (d.profile) jj.media_prof = String(d.profile);
        try { renderLanes(); } catch (e) { /* 列表没挂上也不挡这一步 */ }
      }
      b.textContent = '再量一次';
    } catch (e) {
      if (rec) rec.innerHTML = '<span class="bad">复量失败：' + esc(String((e && e.message) || e)) + '</span>';
      b.textContent = old;
    } finally {
      b.disabled = false;
    }
  });

  // P107：「再探一次」。按上一趟同一批点重跑——换一批点验出"都通"是骗自己。
  // 结论照旧落盘、照旧回写列表行，和进详情时自动探的那一趟是同一条路。
  async function probeNow(jid) {
    const p = (S.lastProbe || {})[jid];
    if (!p) {
      const el = $('probeAliveAt');
      if (el) el.textContent = '这一屏还没有可复探的记录：重新打开一次详情会自动探一遍。';
      return;
    }
    try {
      await probeFrameAlive(p.base, p.ext, p.total, jid, p.checked, 'ui');
    } catch (e) {
      try { console.warn('再探一次失败', e); } catch (_) { }
    }
  }

  // P113：只验一个点。用的是同一条探活路（Range GET + 落盘 + 回写列表行），
  // 区别只在 picks 里只有这一帧。
  async function probeOne(jid, idx) {
    const p = (S.lastProbe || {})[jid];
    if (!p) {
      const el = $('probeAliveAt');
      if (el) el.textContent = '这一屏还没有帧目录信息：重新打开一次详情会自动探一遍。';
      return;
    }
    try {
      await probeFrameAlive(p.base, p.ext, p.total, jid, p.checked, 'ui', [Number(idx)]);
    } catch (e) {
      try { console.warn('单点探活失败', e); } catch (_) { }
    }
  }

  // P113：「补算这一镜」。从这一镜起始帧续渲到片尾——和 C4 同一条渲染路，
  // 省帧规则、前缀帧校验都还是那一套。后台跑，所以这里只等"受理"的回话。
  // P114：回话不再挂到「上次探于」那一块和整页末尾（两处都不在"补算"这张表旁边，
  // 点完得滚回上面看一句话），改成写进这一行自己的格子；并且受理后自己盯到跑完。
  function _rrSlot(jid, shot) {
    try {
      return document.querySelector(
        '[data-rr-msg="' + String(jid) + '-' + String(Number(shot) || 0) + '"]');
    } catch (_) { return null; }
  }
  function _rrSay(jid, shot, txt, color) {
    const slot = _rrSlot(jid, shot);
    if (slot) {
      slot.textContent = txt;
      if (color) slot.style.color = color;
      return true;
    }
    // 表已经重绘掉（或者这一镜本来就没有补算按钮）：退回详情顶上那一行，
    // 至少让"请求发出去没有"这句话落在页面上，而不是静默。
    const el = $('probeAliveAt');
    if (el) { el.textContent = txt; if (color) el.style.color = color; }
    return false;
  }

  async function rerenderShot(jid, shot) {
    if (!jid) return;
    const sn = Number(shot) || 0;
    _rrSay(jid, sn, '请求补算…', 'var(--fg3)');
    try {
      const r = await fetch(`/api/job/${encodeURIComponent(jid)}/codev/render`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ shot: sn }),
      });
      const j = await r.json().catch(() => ({}));
      if (!r.ok) {
        _rrSay(jid, sn, '没起来：' + ((j && j.error) || ('HTTP ' + r.status)), 'var(--bad)');
        return;
      }
      _rrSay(jid, sn, `⏳ 从第 ${j.start} 帧起在补算（后台跑，跑完这里自己会变）`,
              'var(--warn)');
      watchRerender(jid, sn);
    } catch (e) {
      _rrSay(jid, sn, '请求失败：' + (e && e.message ? e.message : e), 'var(--bad)');
    }
  }

  // P114：补算跑完自动刷。以前受理完就撒手，人得自己盯着「最后一次真算」那一列——
  // 四十秒的活儿要盯四十秒，五分钟的活儿就只能反复点「↻ 刷新」。
  // 这里每 3 秒读一次窄口子（只有几百字节），done/failed 就停；done 之后重开详情，
  // 因为这一屏的"改过没重算""最后一次真算"是渲染时算死的，不重开就还是旧结论。
  // P115：探的节奏改成分段退避。原来是 40 次 × 3 秒的硬上限，两分钟一到就写
  // 「探了两分钟还没跑完」——可它其实还在跑，那句"结论"是替人下的，容易让人白等。
  // 现在：前 6 次每 3 秒、接着每 5 秒、每 10 秒、每 20 秒（合计约 3.8 分钟），
  // 到顶之后不在文字里下结论，而是给一个「继续探」的按钮，由人决定要不要接着等。
  const RR_GAPS = [3, 5, 10, 20];
  const RR_PER = 6;                     // 每一档探几次

  function _rrMore(jid, shot, waited, round) {
    const txt = `⏳ 第 ${round} 轮已等 ${waited} 秒还没跑完，它仍在后台跑：`;
    const slot = _rrSlot(jid, shot);
    if (slot) {
      slot.textContent = txt;
      slot.style.color = 'var(--warn)';
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'ghost rr-more';
      b.setAttribute('data-rr-more', '1');
      b.style.cssText = 'font-size:12px;padding:1px 6px;margin-left:4px';
      b.textContent = '继续探';
      b.addEventListener('click', () => {
        b.disabled = true;
        b.textContent = '再探…';
        watchRerender(jid, shot, round + 1);
      });
      slot.appendChild(b);
      return true;
    }
    const el = $('probeAliveAt');
    if (el) {
      el.textContent = txt + '回头点「↻ 刷新」看结果。';
      el.style.color = 'var(--warn)';
    }
    return false;
  }

  async function watchRerender(jid, shot, round) {
    const sn = Number(shot) || 0;
    const rd = Math.max(1, Number(round) || 1);
    let waited = 0;
    for (let i = 0; i < RR_GAPS.length * RR_PER; i++) {
      const gap = RR_GAPS[Math.min(RR_GAPS.length - 1, Math.floor(i / RR_PER))];
      await new Promise((res) => setTimeout(res, gap * 1000));
      waited += gap;
      let doc = null;
      try {
        const r = await fetch(`/api/job/${encodeURIComponent(jid)}/codev/rerender`,
                              { headers: { 'Accept': 'application/json' } });
        doc = await r.json().catch(() => null);
      } catch (_) {
        continue;                       // 网络抖一下不算失败，下一轮接着探
      }
      if (!doc || !doc.status) continue;
      if (doc.status === 'running') {
        _rrSay(jid, sn, `⏳ 补算中…已等 ${waited} 秒（${doc.at || ''}）`, 'var(--warn)');
        continue;
      }
      if (doc.status === 'done') {
        _rrSay(jid, sn, `✓ 跑完了：${doc.msg || '已重算'} · 正在刷新详情`, 'var(--ok)');
        try { await openDetail(jid); } catch (_) { }
        return;
      }
      if (doc.status === 'none') {
        _rrSay(jid, sn, '这条任务盘上没有补算记录（可能被清过）。点「↻ 刷新」看帧账。',
                'var(--warn)');
        return;
      }
      _rrSay(jid, sn, `✗ 补算失败：${doc.msg || '（没留原因）'}`, 'var(--bad)');
      return;
    }
    _rrMore(jid, sn, waited, rd);
  }

  async function probeFrameAlive(base, ext, total, jid, checked, by, only) {
    if (!base) return;
    const body = $('detailBody');
    if (!body) return;
    // P107：把这一趟用的参数记下来，「再探一次」按同一批点重跑，不会换一批点验出别的结论。
    if (jid) S.lastProbe[jid] = { base: base, ext: ext, total: total, checked: checked };
    const n = Math.max(1, Number(total) || 1);
    const want = [];
    for (const c of (Array.isArray(checked) ? checked : [])) {
      const i = Number(c && c.idx);
      if (Number.isFinite(i) && i >= 0 && want.indexOf(i) < 0) want.push(i);
    }
    let picks;
    if (Array.isArray(only) && only.length) {
      // P113：「只比这一点」。整批 22 个点跑一遍要几十秒，人只关心某一帧时不该被绑着等。
      // 结论仍然落盘（picks 只有这一个），历史里会多一条"只验了这一帧"的记录——
      // 这是真话，不该伪装成"整批又验过一遍"。
      picks = only.map((x) => Number(x)).filter((x) => Number.isFinite(x) && x >= 0);
    } else if (want.length > 4) {
      // 比点太多时均匀取四个：第一个、中间一个、倒数第二个、最后一个。
      picks = [want[0], want[Math.floor((want.length - 1) / 2)],
               want[want.length - 2], want[want.length - 1]];
    } else if (want.length) {
      picks = want.slice();
    } else {
      picks = [0, Math.floor((n - 1) / 2), n - 1];
    }
    picks = Array.from(new Set(picks));
    const okDead = [];
    const msRows = [];
    let hits = 0;
    for (const idx of picks) {
      let one = false;
      // P110：逐点量往返墙钟。量的是"这一张图在浏览器里多久能拿到第一个字节"，
      // 慢盘在通/不通这两种结果里看不出来，只能靠时间。
      let t0 = 0;
      try { t0 = (typeof performance !== 'undefined' && performance.now) ? performance.now() : 0; } catch (_) { t0 = 0; }
      try {
        const r = await fetch(`${base}${String(idx).padStart(5, '0')}.${ext}`,
          { method: 'GET', headers: { Range: 'bytes=0-0' }, cache: 'no-store' });
        one = !!(r && (r.ok || r.status === 206));
      } catch (e) { one = false; }
      if (t0) {
        let t1 = t0;
        try { t1 = performance.now(); } catch (_) { t1 = t0; }
        msRows.push({ idx: idx, ms: Math.round((t1 - t0) * 10) / 10 });
      }
      if (one) hits += 1; else okDead.push(idx);
    }
    // P106 第 44 轮真机改的口径：原来"过半就算通"，探 4 个点死了 2 个也判通，
    // 于是页面上 4 个链接全亮着、其中两个是死链——把坏链当成证据比不探更糟。
    // 现在只有全通才算通；部分死就逐个点降级，并在下面说清死了几个。
    const ok = okDead.length === 0;
    // P105：探活结果回写列表行，否则详情说"打不开"、列表还一副"什么都在"的样子。
    // P106：再落一份盘（`<jid>.alive`），刷新页面、重启服务之后还是同一句话。
    if (jid) {
      const was = !!S.frameDead[jid];
      S.frameDead[jid] = ok ? false : true;
      S.frameDeadN[jid] = ok ? 0 : okDead.length;
      // P107：探过就记时刻。页面那一行"上次探于 …"读的就是这个；不记的话，
      // 一条五分钟前探出来的"打不开"会一直挂在新的一屏上，看着像刚验过。
      try {
        S.aliveAt[jid] = new Date().toLocaleTimeString('zh-CN', { hour12: false });
      } catch (_) { S.aliveAt[jid] = ''; }
      try {
        const _r = await fetch(`/api/job/${encodeURIComponent(jid)}/codev/probe`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ ok: ok, picks: picks, hits: hits,
                                 dead: okDead, via: 'detail',
                                 ms: msRows,
                                 by: (by || 'auto') }),
        });
        // P109：把这一趟的账回填本屏，让「上次探于 …（谁探的，几点通几个）」当场就对得上服务端。
        const _j = await _r.json();
        if (_j && _j.at) {
          S.aliveSrv[jid] = { at: _j.at, ok: !_j.frames_dead, picks: _j.picks || [],
                              hits: _j.hits, dead: _j.dead || [],
                              ms: _j.ms || [],
                              // P111：服务端把最近几次的耗时摘要一起回传，页面据此说"是不是最近才变慢"。
                              hist: _j.hist || [],
                              by: _j.by || (by || 'auto') };
        }
      } catch (e) { /* 落盘失败不影响页面这一趟的判断 */ }
      // 先落盘再刷列表：反过来的话列表拿到的是上一趟服务端的结论，会少了"2 个"这个数。
      if (was !== S.frameDead[jid]) loadJobs();
    }
    // P107：探完就刷新「上次探于 …」那一句。不刷的话按钮点下去页面没反应，
    // 人会以为"又没探"——其实是探了、结论也一样。
    const atEl = $('probeAliveAt');
    if (atEl && jid) atEl.textContent = aliveAtText(jid);
    if (ok) return;
    // P106：逐点降级。只把打不开的那几帧换成纯文本，其余照常可点——
    // 整页一起降会把还能看的证据一起藏掉，那和"不探"一样糟。
    const deadSet = new Set(okDead.map((x) => String(Number(x))));
    const a0 = body.querySelector('a[data-frame="1"]');
    const tbl = a0 ? a0.closest('table') : null;
    const idxOf = (el) => {
      const m = /(\d{5})\.[a-z]+$/i.exec(el.getAttribute('href') || '');
      return m ? String(Number(m[1])) : '';
    };
    let nDead = 0;
    const linkTotal = body.querySelectorAll('a[data-frame="1"]').length;
    body.querySelectorAll('a[data-frame="1"]').forEach((a) => {
      if (!deadSet.has(idxOf(a))) return;
      nDead += 1;
      const tip = document.createElement('span');
      tip.title = '这一帧的图打不开（帧目录可能已被清理或移走），只能看文字';
      tip.style.cssText = 'color:var(--fg3);border-bottom:1px dashed var(--line)';
      tip.textContent = a.textContent || '';
      a.replaceWith(tip);
    });
    body.querySelectorAll('i[data-frame-dot="1"]').forEach((d) => {
      const m = /第\s*(\d+)\s*帧/.exec(d.getAttribute('title') || '');
      if (!m || !deadSet.has(String(Number(m[1])))) return;
      d.style.opacity = '0.3';
      d.title = (d.title || '') + '（帧图打不开）';
    });
    // 表头原来写着「帧（可点开看）」。只有全部打不开时这句才是假承诺；
    // 部分打不开就改成「帧（部分图打不开）」，别把一个还在的点一起废掉。
    const allDead = nDead > 0 && nDead === linkTotal;
    body.querySelectorAll('th').forEach((th) => {
      if ((th.textContent || '').indexOf('可点开看') >= 0) {
        th.textContent = allDead ? '帧（图打不开）' : '帧（部分图打不开）';
      }
    });
    if (tbl && tbl.parentNode) {
      const old = $('probeNote');
      if (old && old.parentNode) old.parentNode.removeChild(old);
      const tip = document.createElement('div');
      tip.id = 'probeNote';
      tip.className = 'meta-row';
      tip.style.cssText = 'margin:6px 0;color:var(--warn)';
      tip.textContent = (allDead
        ? '帧图打不开（帧目录可能已被清理或移走）：下面的帧号只作文字，看不了原图。'
        : `帧图有 ${nDead} 个点打不开（第 ${okDead.join('、')} 帧），这几处只能看文字；其余照常可点。`);
      tbl.parentNode.insertBefore(tip, tbl);
    }
  }

  // ── 明细：轻剪辑（P34）────────────────────────────────
  // 这条支路唯一要紧的事：**三本账必须并排列出来**。
  // 剪辑单要的（want）/ 逐段真切出来的（actual）/ 拼成成片的（final）。
  // 只显示其中一个数，就是"看着成功"的来源。
  function renderCutDetail(d) {
    const job = d.job || {}, src = d.src || {}, t = d.tally || {}, fin = d.final || {};
    const f = d.files || {};
    const n2 = (v) => (v === null || v === undefined || v === '' ? '—' : Number(v).toFixed(2));
    const diffTxt = (v) => (v === null || v === undefined ? '—'
      : (v > 0 ? '+' : '') + Number(v).toFixed(2) + 's');
    const durOk = (t.final_vs_actual === null || t.final_vs_actual === undefined)
      ? false : Math.abs(Number(t.final_vs_actual)) <= 0.35;
    const zero = src.zero_write === true;
    // P40：零写入是三态（True/False/None）。None 必须显示"没验成"，
    // 不能跟"零写入"共用一个绿字，也不能跟"C4 没跑到"混成一句话。
    // 另外 True 里还有一档"只有时间戳变了"——没写内容但确实被动过，用橙色。
    const touchedOnly = zero && /时间戳/.test(src.zero_note || '');
    const zeroTxt = zero
      ? `<span class="${touchedOnly ? 'warn' : 'ok'}">${touchedOnly ? '零写入（时间戳被动过）' : '零写入'}</span>${src.zero_note ? `<span style="color:var(--fg3)"> · ${esc(src.zero_note)}</span>` : `（${esc(src.fp_before || '')}）`}`
      : src.zero_write === false
        ? `<span class="bad">变了！${esc(src.zero_note || '')}</span>`
        : (src.zero_note
          ? `<span class="warn">没验成</span><span style="color:var(--fg3)"> · ${esc(src.zero_note)}</span>`
          : '<span style="color:var(--fg3)">没校验（C4 没跑到）</span>');
    const fpCost = src.fp_cost || {};
    const fpTxt = (fpCost.hashed_bytes || fpCost.total_bytes)
      ? `${((Number(fpCost.hashed_bytes || 0)) / 1048576).toFixed(1)} MB 内容哈希`
        + `（${fpCost.hashed_files != null ? fpCost.hashed_files : '?'}/${fpCost.files != null ? fpCost.files : '?'} 个文件）`
        + ` · 目录共 ${((Number(fpCost.total_bytes || 0)) / 1048576).toFixed(1)} MB`
        + `${fpCost.skipped ? ` · 跳过 ${fpCost.skipped} 个（预算外）` : ' · 全覆盖'}`
      : '—';

    const problems = (d.problems || []).filter(Boolean);
    const warns = (d.warns || []).filter(Boolean);
    // 任务级的失败原因（job.errors）也要露出来：剪辑单被拒时 plan.json 根本没落，
    // 光看段落表会以为"什么都没发生"，真正的原因在 C1 那一行里。
    const jobErrs = (job.errors || []).filter(Boolean);
    const probBlock = (problems.length || warns.length || jobErrs.length) ? `
      <div class="qc ${(problems.length || jobErrs.length) ? 'bad' : 'warn'}" style="margin-top:12px">
        <div class="qc-h">🚨 这条片子的问题 <span class="grow"></span>
          <span>${(problems.length || jobErrs.length)
            ? (problems.length + jobErrs.length) + ' 项不合格' : warns.length + ' 项提醒'}</span></div>
        <ul class="qc-list ${(problems.length || jobErrs.length) ? 'bad' : ''}">
          ${jobErrs.map(x => '<li>' + esc(x) + '</li>').join('')}
          ${problems.map(x => '<li>' + esc(x) + '</li>').join('')}
          ${warns.map(x => '<li>△ ' + esc(x) + '</li>').join('')}
        </ul>
      </div>` : '';

    const rows = (d.ranges || []).map(r => {
      const bad = r.missing || (r.diff !== null && Math.abs(Number(r.diff)) > 0.12);
      return `<tr>
        <td class="n">${r.i}</td>
        <td class="t">${n2(r.start)} → ${n2(r.end)}</td>
        <td class="n">${n2(r.want_dur)}s</td>
        <td class="n">${r.actual_dur === null || r.actual_dur === undefined
          ? '<span class="bad">没切出来</span>' : '<b>' + n2(r.actual_dur) + 's</b>'}</td>
        <td class="n">${bad ? '<span class="bad">' + diffTxt(r.diff) + '</span>' : diffTxt(r.diff)}</td>
        <td class="sid">${r.bytes ? (Number(r.bytes) / 1048576).toFixed(2) + ' MB' : '—'}</td>
        <td class="sid">${r.url ? `<a href="${esc(r.url)}" target="_blank">第 ${r.i} 段</a>` : '—'}</td>
      </tr>`;
    }).join('');

    const stepMark = (x) => x === 'ok' || x === 'done' ? '✓' : x === 'running' ? '⟳'
      : x === 'skip' ? '·' : x === 'warn' ? '△' : x === 'cancelled' ? '⏹' : '✗';
    const stepCls = (x) => x === 'ok' || x === 'done' ? 'done' : x === 'running' ? 'running' : '';
    const steps = job.steps || [];
    const stepBlock = steps.length ? `
      <div class="card-h" style="margin:16px 0 6px">🧾 步骤 <span class="hint">每段都是"ffmpeg 退 0 之后再 probe 一次"才算过</span></div>
      <div class="steps">${steps.map(x => {
        const body = String(x.stdout || '').trim() || String(x.stderr || '').trim();
        const one = body.split('\n').filter(Boolean).join(' ');
        return `<div class="step ${stepCls(x.status)}">
            <span class="nm">${esc(x.name)}</span><span>${stepMark(x.status)}</span>
          </div>${one ? `<div class="meta-row" style="margin:0 0 8px 22px;font-size:12px;line-height:1.5;color:var(--fg3);word-break:break-all">${esc(one)}</div>` : ''}`;
      }).join('')}</div>` : '';

    $('detailHead').innerHTML = `
        <span class="t">✂️ 轻剪辑</span>
        <span class="id">${esc(job.id)}</span>
        ${statusChip(job.status)}
        <button class="ghost" id="refillCutBtn" title="把这条的源片和剪辑单填回剪辑表单；只填不跑">↻ 用这条的剪辑单填表</button>
        <button class="close" onclick="LanesUI.close()">关闭</button>`;
    const rcb = $('refillCutBtn');
    if (rcb) rcb.addEventListener('click', () => {
      if ($('cutSrc')) $('cutSrc').value = src.path || '';
      if ($('cutEdits')) $('cutEdits').value = d.edits_raw || '';
      close();
      switchLane('cut');
    });

    // P38：体检说的 / 实际做的（对账）。没有快照的老任务也要说清"为什么没有"，
    // 而不是画一块空白让人以为"对上了"。
    const rec = d.reconcile || {};
    const recCol = (s) => s === 'ok' ? 'var(--ok)' : s === 'bad' ? 'var(--bad)'
      : s === 'warn' ? 'var(--warn)' : 'var(--fg3)';
    const recMark = (s) => s === 'ok' ? '✓' : s === 'bad' ? '✗' : s === 'warn' ? '△' : '·';
    let recBlock = '';
    if (rec.ok === false || rec.error) {
      recBlock = `<div class="qc" style="margin-top:12px">
        <div class="qc-h">📋 体检说的 / 实际做的<span class="grow"></span>
          <span style="color:var(--fg3)">没有可对账的记录</span></div>
        <div style="color:var(--fg3);font-size:12.5px">${esc(rec.note || rec.error || '')}</div>
      </div>`;
    } else if (rec.ok) {
      const rrows = (rec.rows || []).map(r => `<tr>
          <td style="width:110px">${esc(r.label)}</td>
          <td style="width:34%;color:var(--fg2)">${esc(String(r.want))}</td>
          <td style="width:34%"><b>${esc(String(r.got))}</b></td>
          <td style="width:26px;color:${recCol(r.state)};text-align:center">${recMark(r.state)}</td>
        </tr>${r.note ? `<tr><td></td><td colspan="3" style="color:var(--fg3);font-size:12px;padding-top:0">${esc(r.note)}</td></tr>` : ''}`).join('');
      recBlock = `<div class="qc ${rec.bad ? 'bad' : (rec.warn ? 'warn' : 'ok')}" style="margin-top:12px">
        <div class="qc-h">📋 体检说的 / 实际做的
          <span class="hint">提交那一刻的判断 vs 真跑出来的</span><span class="grow"></span>
          <span>${esc(rec.summary || '')}</span></div>
        <table style="width:100%;border-collapse:collapse;font-size:12px;margin-top:4px">${rrows}</table>
        <div class="meta-row" style="margin:8px 2px 0;font-size:12px;color:var(--fg3)">
          体检时间 ${esc(rec.when || '—')} · 当时判决「${esc(rec.title || '—')}」</div>
      </div>`;
    }

    const tlBlock = timelineBlock(d.timeline || {});

    $('detailBody').innerHTML = `
      <div class="kv" style="margin-top:2px">
        <span class="k">源片</span><span style="word-break:break-all">${esc(src.name || '—')}${src.from_submit_only
          ? ' <span style="color:var(--fg3)">（来自提交记录：剪辑单没通过校验，产物里没有 plan.json）</span>' : ''}</span>
        <span class="k">完整路径</span><span style="word-break:break-all;font-size:12px;color:var(--fg3)">${esc(src.path || '—')}</span>
        <span class="k">规格</span><span>${src.w || 0}×${src.h || 0} · ${n2(src.dur)}s · ${Number(src.fps || 0).toFixed(2)}fps · 音轨${src.has_audio ? '有' : '无'}</span>
        <span class="k">源目录零写入</span><span>${zeroTxt}</span>
        <span class="k">指纹代价</span><span style="color:var(--fg3)">${fpTxt}</span>
        <span class="k">剪辑单</span><span style="word-break:break-all">${esc(d.edits_raw || '—').replace(/\n/g, '<br>')}</span>
        <span class="k">产出目录</span><span style="word-break:break-all">${esc(job.output || '—')}</span>
      </div>

      <div class="qc ${durOk ? 'ok' : (t.final_sec ? 'bad' : '')}" style="margin-top:12px">
        <div class="qc-h">📏 三本账 <span class="hint">剪辑单要的 / 真切出来的 / 拼起来的</span><span class="grow"></span>
          <span>${t.final_sec ? (durOk ? '<span class="ok">对得上</span>' : '<span class="bad">对不上</span>') : '还没出片'}</span></div>
        <div class="qc-grid">
          <div><span class="k">剪辑单要</span><b>${n2(t.want_sec)}s</b><span class="k"> ${t.parts || 0} 段</span></div>
          <div><span class="k">逐段实得</span><b>${n2(t.actual_sec)}s</b>${t.parts_missing ? '<span class="bad"> · 缺 ' + t.parts_missing + ' 段</span>' : ''}</div>
          <div><span class="k">成片</span><b>${t.final_sec ? n2(t.final_sec) + 's' : '—'}</b><span class="k"> 与实得差 ${diffTxt(t.final_vs_actual)}（容差 0.35s）</span></div>
        </div>
      </div>
      ${probBlock}
      ${recBlock}
      ${tlBlock}

      <div class="d-grid" style="margin-top:12px">
        <div>
          <div class="card-h" style="margin:2px 0 8px">🎬 成片</div>
          ${fin.url ? `<video class="player" controls preload="metadata" src="${esc(fin.url)}"></video>
            <div class="meta-row" style="margin:6px 2px 0">${n2(fin.dur)}s · ${fin.w || 0}×${fin.h || 0} ·
              ${(Number(fin.bytes || 0) / 1048576).toFixed(2)} MB · 音轨${fin.has_audio ? '有' : '无'}</div>`
            : `<div style="color:var(--fg3);font-size:12.5px">还没有成片（任务${esc(job.status === 'running' ? '运行中' : '没跑完')}）。</div>`}
        </div>
        <div>
          <div class="card-h" style="margin:2px 0 8px">📦 素材包</div>
          <div class="kv">
            <span class="k">edit.json</span><span>${f.edit_url ? `<a href="${esc(f.edit_url)}" target="_blank">打开</a>` : '—'}</span>
            <span class="k">cutlist.txt</span><span>${f.cutlist_url ? `<a href="${esc(f.cutlist_url)}" target="_blank">打开</a>` : '—'}</span>
            <span class="k">plan.json</span><span>${f.plan_url ? `<a href="${esc(f.plan_url)}" target="_blank">打开</a>` : '—'}</span>
            <span class="k">concat.txt</span><span>${f.concat_url ? `<a href="${esc(f.concat_url)}" target="_blank">打开</a>` : '—'}</span>
          </div>
          <div class="meta-row" style="margin-top:6px">bundle/parts/ 是统一重编码过的片段，可直接拖进剪辑软件接着做。</div>
        </div>
      </div>

      <div class="card-h" style="margin:16px 0 6px">🎞 段落账 <span class="hint">要多少 / 实得多少 / 差多少；差超 0.12s 标红</span></div>
      <div style="max-height:40vh;overflow:auto;border:1px solid var(--line);border-radius:8px">
        <table class="cues">
          <thead><tr><th style="width:44px">#</th><th style="width:150px">起 → 止</th><th style="width:80px">要的</th>
            <th style="width:90px">实得</th><th style="width:80px">差</th><th style="width:90px">大小</th><th>片段</th></tr></thead>
          <tbody>${rows || '<tr><td colspan="7" style="color:var(--fg3)">还没有段落（剪辑单没通过校验或还没跑）</td></tr>'}</tbody>
        </table>
      </div>
      ${stepBlock}`;
  }

  function close() {
    $('detailCard').hidden = true;
    // P179：这里原来会把 detailHead / detailBody 的 innerHTML 清空。清空要连着
    // 序列化一遍这么大的子树（一条口播明细 5 万字符、一千多节点，实测 300+ ms），
    // 而且清掉之后"关掉又点回来"就得整屏重拼。改成只隐藏：DOM 原地留着，
    // 再点同一条时直接接管（见 openDetail 里的 detailDom 分支），换条则照旧重画。
    S.sel = '';
    S.detail = null;
    document.querySelectorAll('.job').forEach(el => el.classList.remove('sel'));
  }

  // ── 启动 ─────────────────────────────────────────────
  // 音色表（P28）：以前是 4 个硬编码 option，edge-tts 其实有几十个中文音色。
  // 先拉一遍把下拉填全，再让后面的"默认值 / localStorage 恢复"去选中 —— 顺序不能反，
  // 否则给 <select> 赋一个不存在的 value 会静默变成空串。
  // ── 镜头配方（P32）────────────────────────────────────
  // 选配方 = 用它的 motion/zoom/dir；再手改动效就自动退回「自定义」，
  // 免得出现"下拉显示短视频钩子、实际按 3% 在跑"这种页面撒谎。
  const recById = id => (S.recipes || []).find(x => x.id === id) || null;

  function paintRecipeHint() {
    const hint = $('recipeHint');
    if (!hint) return;
    const r = recById($('fRecipe') ? $('fRecipe').value : '');
    if (!r) {
      hint.style.color = '#8b93a1';
      hint.textContent = S.recipeText || '';
      hint.hidden = !hint.textContent;
      return;
    }
    const warns = (r.warns || []);
    hint.hidden = false;
    hint.style.color = warns.length ? '#e0a63a' : '#8b93a1';
    hint.textContent = (r.desc || '') + (warns.length ? ' ⚠ ' + warns.join('；') : '');
  }

  // 详情页「提案」一行（P31）：估 7.8s、实际 7.75s，差多少就写多少；超 10% 标黄。
  // 没记提案的老任务直说"没记"，不拿今天的 cps 替它倒算一个漂亮数。
  function proposalLine(pr) {
    pr = pr || {};
    if (!pr.has) return `<span style="color:var(--fg3)">${esc(pr.text || '—（这条没记提案）')}</span>`;
    const color = pr.level === 'warn' ? '#e0a63a' : (pr.level === 'ok' ? '#4ec9a0' : 'var(--fg3)');
    const note = pr.cps_note ? `<span style="color:var(--fg3)"> · ${esc(pr.cps_note)}</span>` : '';
    return `<span style="color:${color}">${esc(pr.text || '')}</span>${note}`;
  }

  // 详情页「镜头」一行：这条到底用了哪套镜头，必须能从页面上读出来（P32）。
  // 老任务没记 talk_recipe/zoom，就直说没记——不要拿今天的默认值替它编一个。
  function recipeLine(req) {
    req = req || {};
    if (!req.talk_motion) return '<span style="color:var(--fg3)">—（这条没记镜头参数）</span>';
    if (String(req.talk_motion).toLowerCase() === 'still') return '静止（不推拉）';
    const r = recById(req.talk_recipe);
    const z = req.talk_zoom ? (Math.round((Number(req.talk_zoom) - 1) * 1000) / 10) : 3;
    const dTxt = { 'semantic': '方向按板型', 'all-in': '每镜推近', 'alternate': '推拉交替' }[req.talk_dir]
      || '方向按板型';
    return `${r ? esc(r.name) : '自定义'} · ${z}% · ${dTxt}`;
  }

  function applyRecipeToForm() {
    const r = recById($('fRecipe') ? $('fRecipe').value : '');
    if (r && $('fMotion')) $('fMotion').value = r.motion;
    paintRecipeHint();
  }

  async function hydrateRecipes() {
    const sel = $('fRecipe');
    try {
      const d = await jget('/api/lanes/recipes');
      const items = d.items || [];
      S.recipes = items;
      S.recipeText = d.text || '';
      if (sel && items.length) {
        const keep = sel.value || '';
        sel.innerHTML = '<option value="">自定义（手选下面的动效）</option>';
        items.forEach(it => {
          const o = document.createElement('option');
          const w = (it.warns || []);
          o.value = it.id;
          o.textContent = it.name + (w.length ? ' ⚠' : '');
          o.title = (it.desc || '') + (w.length ? '\n⚠ ' + w.join('\n') : '');
          sel.appendChild(o);
        });
        sel.value = keep;
      }
      paintRecipeHint();
    } catch (e) {
      S.recipeText = '配方表拉不到（' + e.message + '），动效按下面的手选项走';
      paintRecipeHint();
    }
  }

  async function hydrateVoices() {
    const sel = $('fVoice');
    const hint = $('voiceHint');
    if (!sel) return;
    try {
      const d = await jget('/api/lanes/voices');
      const items = d.items || [];
      if (items.length) {
        const cur = sel.value;
        sel.innerHTML = '';
        items.forEach(it => {
          const o = document.createElement('option');
          o.value = it.id;
          o.textContent = it.label || it.id;
          sel.appendChild(o);
        });
        if (cur) sel.value = cur;
        S.voices = items;
      }
      if (hint) {
        hint.textContent = d.text || '';
        hint.title = (d.items || []).map(x => x.id).join('\n');
      }
    } catch (e) {
      if (hint) hint.textContent = '音色表拉不到（' + e.message + '），先用内置 4 个';
    }
  }

  async function init() {
    // P143：旁白失败账先从盘上取回来，详情里那一行刷新之后还在。
    // P176：它是同步读盘（不 await），所以放在列表之前既不挡首屏，也保住 P143 的规矩。
    try { voxFailLoad(); } catch (e) { /* 盘上没有就是空账 */ }
    pmark('lanes:initStart');
    // P176：列表不等表单。这一屏真正要的是「哪条支路 + 那批行」；配方、音色、
    // 支路表这些 await 回填的都是输入框和下拉，晚几十毫秒没人看得出来，但列表
    // 每往后排一次 await，首屏就晚一次。所以先把 lane 定下来、先把列表起跑。
    if (!LATE_LIST) {
      try {
        const _ln0 = localStorage.getItem('lanes.lane');
        // 与后面那段白名单一致（P89 漏过 codev，别再漏一次）
        if (_ln0 === 'reverse' || _ln0 === 'cut' || _ln0 === 'codev') S.lane = _ln0;
      } catch (e) { /* 存储不可用就按 talk */ }
      try {
        const _snap0 = readJobsSnap(S.lane);
        if (_snap0) {
          S.snapAt = _snap0.at;
          loadJobs(_snap0.items);
        }
      } catch (e) { /* 快照坏了就当没有 */ }
      S.jobStarted = true;            // 告诉后面：列表已经发过请求，别再发第二次
      loadJobs();
      pmark('lanes:initJobs');
    }
    // P176：旁白失败账那一步已经挪到 init 最前面（同步读盘，不挡列表），这里不再重复。
    await hydrateRecipes();
    // 上次用的配方：刷新后要连动效一起回到那一套，不能只回下拉
    try {
      const lastRec = localStorage.getItem('lanes.recipe') || '';
      if (lastRec && $('fRecipe')) {
        $('fRecipe').value = lastRec;
        if ($('fRecipe').value === lastRec) applyRecipeToForm();
      }
    } catch (e) {}
    await hydrateVoices();
    try {
      const d = await jget('/api/lanes');
      S.lanes = d.items || [];
      // 支路并发上限（config.json 的 max_concurrent_lanes）：排队 ETA 要按真实名额算
      const _cap0 = S.cap;
      S.caps = d.caps || {};
      // P176：列表可能已经在这之前起跑并画完了（预取让数据比支路表先到）。这里只
      // 补「几个名额」这种算法参数：名额真变了就用同一批数据重绘一次，不再发第二次请求。
      if (S.jobStarted && S.jobs && S.jobs.length) {
        const _cap1 = Number((S.caps || {})[S.lane]) || ((S.lane === 'talk' || S.lane === 'reverse') ? 2 : 1);
        if (_cap1 !== _cap0) { try { loadJobs(S.jobs); } catch (e) { /* 重绘失败就留着上一版 */ } }
      }
      warmLine(d.warmup);        // P50：启动预热的状态（以前只在 logs/warmup.log 里）
      renderLanes();
      const talk = S.lanes.find(l => l.id === 'talk');
      if (talk && talk.default_cfg) {
        S.cfg = talk.default_cfg;
        if (S.cfg.talk_voice) $('fVoice').value = S.cfg.talk_voice;
        if (S.cfg.talk_rate) $('fRate').value = S.cfg.talk_rate;
        if (S.cfg.talk_style) $('fStyle').value = S.cfg.talk_style;
        if (S.cfg.talk_render && $('fRender')) $('fRender').value = S.cfg.talk_render;
        if (S.cfg.talk_motion && $('fMotion')) $('fMotion').value = S.cfg.talk_motion;
        // P111：插画上限的默认值（config.json 的 talk_art_max）回填到表单，别让页面写死 6。
        if (S.cfg.talk_art_max != null && $('fArtMax')) $('fArtMax').value = String(S.cfg.talk_art_max);
        if (!$('fRecipe') || !$('fRecipe').value) paintRecipeHint();
      }
    } catch (e) {
      $('laneTabs').innerHTML = '<span style="color:var(--err);font-size:12.5px">支路表读取失败：' + esc(e.message) + '</span>';
    }
    try {
      const saved = localStorage.getItem('lanes.script');
      if (saved && !$('script').value) $('script').value = saved;
      // 表单四项也存一下：刷新页面后画幅/音色回到默认值最容易踩坑（以为在跑竖屏其实横屏）
      const form = JSON.parse(localStorage.getItem('lanes.form') || '{}');
      ['fVoice', 'fRate', 'fAr', 'fStyle', 'fRender', 'fArtMax'].forEach(k => {
        if (form[k] && $(k)) $(k).value = form[k];
      });
      if (form.talkBaseline && $('talkBaseline')) $('talkBaseline').value = form.talkBaseline;
    } catch (e) {}
    ['fVoice', 'fRate', 'fAr', 'fStyle', 'fRender', 'fArtMax'].forEach(k => {
      const el = $(k);
      if (el) el.addEventListener('change', () => {
        const form = {};
        ['fVoice', 'fRate', 'fAr', 'fStyle', 'fRender', 'fArtMax'].forEach(x => { if ($(x)) form[x] = $(x).value; });
        if ($('talkBaseline')) form.talkBaseline = $('talkBaseline').value;
        try { localStorage.setItem('lanes.form', JSON.stringify(form)); } catch (e) {}
      });
    });
    if ($('talkBaseline')) {
      $('talkBaseline').addEventListener('input', () => {
        const form = {};
        ['fVoice', 'fRate', 'fAr', 'fStyle', 'fRender', 'fArtMax'].forEach(x => { if ($(x)) form[x] = $(x).value; });
        form.talkBaseline = $('talkBaseline').value;
        try { localStorage.setItem('lanes.form', JSON.stringify(form)); } catch (e) {}
      });
    }
    if ($('fRecipe')) {
      $('fRecipe').addEventListener('change', () => {
        applyRecipeToForm();
        try { localStorage.setItem('lanes.recipe', $('fRecipe').value); } catch (e) {}
      });
    }
    if ($('fMotion')) {
      // 手改动效 → 配方失效（页面不能一边写着配方名、一边按别的幅度跑）
      $('fMotion').addEventListener('change', () => {
        const r = recById($('fRecipe') ? $('fRecipe').value : '');
        if (r && r.motion !== $('fMotion').value) {
          $('fRecipe').value = '';
          try { localStorage.setItem('lanes.recipe', ''); } catch (e) {}
        }
        paintRecipeHint();
      });
    }
    if ($('talkTpl')) $('talkTpl').addEventListener('change', onPickTemplate);
    // P50：冷成本盘点（按钮在页面顶部状态条里）。打开页面先看一眼上次的结果，
    // 有缓存就直接摊开——省得每次都要重新跑 30–60 秒。
    if ($('coldBtn')) $('coldBtn').addEventListener('click', runColdCost);
    loadColdCost();
    if ($('tplRefreshBtn')) $('tplRefreshBtn').addEventListener('click', loadTemplates);
    if ($('tplDelBtn')) $('tplDelBtn').addEventListener('click', deleteTemplate);
    loadTemplates();
    updateEstimate();
    // 上次选的是哪条支路：刷新后直接回到那一页（默认 talk）
    try {
      const lastLane = localStorage.getItem('lanes.lane');
      if (lastLane === 'reverse') { S.lane = 'reverse'; }
      if (lastLane === 'cut') { S.lane = 'cut'; }
      // P89：这条白名单漏了 codev，刷新后就会落回口播页（表还在，人却看不见入口）
      if (lastLane === 'codev') { S.lane = 'codev'; }
    } catch (e) {}
    renderLanes();
    if (S.lane === 'reverse') {
      $('talkCard').hidden = true;
      $('reverseCard').hidden = false;
      $('listTitle').textContent = LANE_META.reverse.list;
      document.title = '木鱼工作室 · 拆片分析';
    }
    if (S.lane === 'cut') {
      $('talkCard').hidden = true;
      $('reverseCard').hidden = true;
      if ($('cutCard')) $('cutCard').hidden = false;
      $('listTitle').textContent = LANE_META.cut.list;
      document.title = '木鱼工作室 · 轻剪辑';
    }
    // P89：代码视频。这一支路没有"参考片/稿子"这类进项，只有一张表；
    // 上次的表直接回填，改两个字就能再渲一条。
    if (S.lane === 'codev') {
      $('talkCard').hidden = true;
      $('reverseCard').hidden = true;
      if ($('cutCard')) $('cutCard').hidden = true;
      if ($('codevCard')) $('codevCard').hidden = false;
      $('listTitle').textContent = LANE_META.codev.list;
      document.title = '木鱼工作室 · 代码视频';
      try {
        const saved = localStorage.getItem('lanes.codev');
        if (saved && $('codevEdit') && !$('codevEdit').value) $('codevEdit').value = saved;
      } catch (e) {}
    }
    try {
      const rev = JSON.parse(localStorage.getItem('lanes.rev') || '{}');
      if (rev.srcPath && $('srcPath')) $('srcPath').value = rev.srcPath;
    } catch (e) {}
    try {
      const cutSaved = JSON.parse(localStorage.getItem('lanes.cut') || '{}');
      if (cutSaved.cutSrc && $('cutSrc')) $('cutSrc').value = cutSaved.cutSrc;
      if (cutSaved.cutEdits && $('cutEdits')) $('cutEdits').value = cutSaved.cutEdits;
    } catch (e) {}
    // P176：这一段（接快照 + loadJobs）已经挪到 init 开头去了——它原来排在
    // 三个 await 后面，列表明明有快照、有预取数据，也得等表单 hydrate 完才画。
    // 挪走之后这里只留"上次那句话"，不再发请求；对照时（?bootlist=late）才走旧顺序。
    if (LATE_LIST) {
      try {
        const _bootSnap = readJobsSnap(S.lane);
        if (_bootSnap) {
          S.snapAt = _bootSnap.at;
          loadJobs(_bootSnap.items);
        }
      } catch (e) { /* 快照坏了就当没有 */ }
      S.jobStarted = true;
      loadJobs();
      pmark('lanes:initJobs');
    }
    try { bootNoteKeep(); } catch (e) { /* 存储里是坏的就当没留 */ }

    $('script').addEventListener('input', updateEstimate);
    $('fRate').addEventListener('change', updateEstimate);
    $('submitBtn').addEventListener('click', submit);
    if ($('proposeBtn')) $('proposeBtn').addEventListener('click', async () => {
      const text = ($('script').value || '').trim();
      if (!text) { laneMsg('先写一段口播稿', false); return; }
      if (text.length < 20) { laneMsg('太短了：至少 20 字再看提案', false); return; }
      try { renderProposal(await fetchProposal(text)); }
      catch (e) { renderProposal(null, e.message); }
    });
    $('revSubmitBtn').addEventListener('click', submitReverse);
    // 批量入口：按钮存在就接线（老页面缓存里没有这两个按钮时也不报错）
    if ($('batchBtn')) $('batchBtn').addEventListener('click', submitBatch);
    if ($('revBatchBtn')) $('revBatchBtn').addEventListener('click', submitReverseBatch);
    // P34 轻剪辑：唯一会写盘的支路，按钮只在 lane=cut 时可见
    if ($('cutSubmitBtn')) $('cutSubmitBtn').addEventListener('click', submitCut);
    if ($('cutFillBtn')) $('cutFillBtn').addEventListener('click', cutFill);
    // P89 代码视频：主按钮提交，副按钮只填样例表（不提交）
    if ($('codevSubmitBtn')) $('codevSubmitBtn').addEventListener('click', function () { submitCodev(0); });
    // P91 试片：同一个提交函数，只多一个"渲到第 3 秒"的参数
    if ($('codevPreviewBtn')) $('codevPreviewBtn').addEventListener('click', function () { submitCodev(3); });
    if ($('codevSampleBtn')) $('codevSampleBtn').addEventListener('click', fillCodevSample);
    // P123 起草：只填框、不提交（提交仍要人点「开始渲」，那一步才过门）
    if ($('codevDraftBtn')) $('codevDraftBtn').addEventListener('click', draftCodev);
    // P124 改稿：把上一版整份送回去，只动被点名的那几镜
    if ($('codevTweakBtn')) $('codevTweakBtn').addEventListener('click', tweakCodev);
    // P123 试听：听一耳朵再决定音色，不必渲完整段才知道"这把嗓子不行"
    if ($('codevVoiceTryBtn')) $('codevVoiceTryBtn').addEventListener('click', tryCodevVoice);
    // P124 「上次用了什么」：音效/套子/清晰度/音色/语速五项，进来就回填，改了就走。
    cvPrefsLoad();
    // P126：清晰度那栏的"多等多久"跟着表变——贴表、改时长、清空表都要重算一遍。
    // 不清空的话，"4K 多等 2.7 分钟"会一直挂在一张早就换掉的表上。
    if ($('codevEdit')) $('codevEdit').addEventListener('input', cvScaleHint);
    // P126：按镜那栏也要重算——填了 "2,5" 之后，上面那句"4K 按镜约 X 分钟"才成立。
    if ($('codevHiShots')) $('codevHiShots').addEventListener('input', cvScaleHint);
    cvScaleHint();
    // P125 裁块的框也记住：同一个位置反复比 4K 与 1080，靠每次重设四个小数做不到。
    cvZoomLoad();
    ['codevSfx', 'codevSfxKit', 'codevScale', 'codevHiShots', 'codevDenoise', 'codevVoiceName', 'codevVoiceRate'].forEach(function (id) {
      const el = $(id);
      if (!el) return;
      el.addEventListener('change', cvPrefsSave);
      el.addEventListener('input', cvPrefsSave);
    });
    // P130：清晰度与降噪一动，体积/耗时那一行要跟着改（它讲的就是这两档的差）。
    ['codevScale', 'codevDenoise'].forEach(function (id) {
      const el = $(id);
      if (el) el.addEventListener('change', cvScaleHint);
    });
    // P33 只读读一遍：进页面先问引擎在不在，按钮点了才真读
    if ($('revReadBtn')) {
      $('revReadBtn').addEventListener('click', revReadRun);
      revReadEngine();
    }
    if ($('batchHint')) $('batchHint').hidden = false;
    // 批次面板（P9/P10）：刷新页面后从 localStorage 还原「最近几批」，状态靠服务端对一次
    if (LP) {
      try { S.sp = LP.parseStore(localStorage.getItem(LP.STORE_KEY)) || LP.emptyStore(); }
      catch (e) { S.sp = LP.emptyStore(); }
      if (S.sp.list.length) {
        renderBatch();
        if (LP.storeActiveCount(S.sp)) refreshBatches();
      }
    }
    if ($('bStopBtn')) $('bStopBtn').addEventListener('click', stopBatch);
    if ($('bRetryBtn')) $('bRetryBtn').addEventListener('click', retryBatch);
    if ($('bCloseBtn')) $('bCloseBtn').addEventListener('click', closeBatch);
    // 面板轮询：2s 一次，只在"还有在跑/排队的批"时才发请求；全部落定就自动停表
    setInterval(() => {
      if (document.hidden || !LP || !S.sp) return;
      if (LP.storeActiveCount(S.sp)) refreshBatches();
    }, 2000);
    $('refreshBtn').addEventListener('click', () => loadJobs());
    // P122：列表工具条。搜索用 120ms 防抖——每敲一个字就重画 200 行会卡顿；
    // Esc 在输入框里只清搜索、不关详情（所以要 stopPropagation，document 上那颗
    // Esc 是关详情的）。
    (() => {
      const qEl = $('jobQ');
      if (!qEl) return;
      let qT = 0;
      qEl.addEventListener('input', () => {
        clearTimeout(qT);
        qT = setTimeout(() => setQ(qEl.value), 120);
      });
      qEl.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') {
          e.stopPropagation();
          qEl.value = '';
          setQ('');
        } else if (e.key === 'Enter') {
          clearTimeout(qT);
          setQ(qEl.value);
        }
      });
    })();
    if ($('jobQClear')) $('jobQClear').addEventListener('click', () => setQ(''));
    // P145：四颗前缀钉子。按钮内容由 Q_PREFIX_HINTS 生成（与 Q_PREFIXES 同源），
    // 点一下把前缀插到光标处；写死一批 <button> 在 HTML 里也行，但那等于把
    // "有哪几种前缀"抄成两份，将来加第五种就会漏一处。
    (function () {
      const box = $('jobQPre');
      if (!box) return;
      box.innerHTML = Q_PREFIX_HINTS.map(function (x) {
        return '<button type="button" class="qpre" data-qpre="' + esc(x[0]) + '"'
          + ' title="' + esc(x[1] + '；点了插在光标处') + '">' + esc(x[0]) + ':</button>';
      }).join('');
      box.querySelectorAll('[data-qpre]').forEach(function (b) {
        b.onclick = function () {
          // 只插、只发一次输入事件：setQ 由那条 120ms 防抖的老路去叫，
          // 这里再调一次 setQ 就等于同一屏加载两遍列表。
          qPrefixPick(b.getAttribute('data-qpre'));
          return false;
        };
      });
    })();
    if ($('jobSelAll')) $('jobSelAll').addEventListener('click', () => selectShown());
    if ($('jobDelSel')) $('jobDelSel').addEventListener('click', () => delSel());
    // P167：列表诊断浮层。四块（耗时告警 / 近七期冷耗时 / 失败聚类 / 预热权重）各自还是
    // 按 hidden 开合，这里只做两件事：卡头按钮跟着「有几块是亮的」走，全空就把浮层收掉。
    // 用 MutationObserver 盯 hidden，是因为这四块由三条不同的异步路径填（list-time、
    // weight-hist、失败聚类），在每条路径末尾手工调一次更容易漏。
    (function () {
      const box = $('listDiag'), btn = $('listDiagBtn');
      if (!box || !btn) return;
      const ids = ['listTimeBar', 'listTimeFold', 'failGroupBar', 'warmWeightFold'];
      function sync() {
        let n = 0, hot = false;
        ids.forEach(function (id) {
          const k = $(id);
          if (!k || k.hidden) return;
          n++;
          // 只有这两块是"出事了才亮"，染色只认它们；两张折叠表是常态信息，不染色
          if (id === 'listTimeBar' || id === 'failGroupBar') hot = true;
        });
        // 预热权重简报是点开才有的节点（DOM 里本来不存在），单独数一份，
        // 否则"只有它亮着"时会被判成全空、浮层当场收掉。
        const brief = $('rowWeightBrief');
        if (brief && !brief.hidden) n++;
        btn.hidden = n === 0;
        btn.textContent = n ? ('📊 诊断 ' + n) : '📊 诊断';
        btn.classList.toggle('diag-hot', hot);
        if (n === 0) box.hidden = true;
      }
      listDiagSync = sync;
      const mo = new MutationObserver(sync);
      ids.forEach(function (id) {
        const k = $(id);
        if (k) mo.observe(k, { attributes: true, attributeFilter: ['hidden'] });
      });
      btn.addEventListener('click', function () {
        box.hidden = !box.hidden;
        if (!box.hidden) box.scrollTop = 0;
        sync();
      });
      const closeBtn = $('listDiagClose');
      if (closeBtn) closeBtn.addEventListener('click', function () { box.hidden = true; sync(); });
      document.addEventListener('keydown', function (e) {
        if (e.key === 'Escape' && !box.hidden) { box.hidden = true; sync(); }
      });
      sync();
    })();
    $('stopBtn').addEventListener('click', async () => {
      if (!S.jid) return;
      try {
        await fetch(API + '/api/job/' + encodeURIComponent(S.jid), { method: 'DELETE' });
        $('progHint').textContent = '已发送停止';
      } catch (e) {}
    });
    document.addEventListener('keydown', (e) => { if (e.key === 'Escape') close(); });
    setInterval(() => { if (document.hidden) return; loadJobs(); }, 15000);
    // P176：到这里 init 才算把该接的线都接完；与 initStart/initJobs 一起，
    // 这三段把"脚本到齐 → 首屏"之间原来的盲区摊开（数据在浏览器性能面板里）。
    pmark('lanes:initDone');
    try {
      if (PROF) {
        performance.measure('lanes:init', 'lanes:initStart', 'lanes:initDone');
        performance.measure('lanes:initBeforeList', 'lanes:initStart', 'lanes:initJobs');
      }
    } catch (e) {}
  }

  // ── 拆片 → 口播：把这份基线带到口播表单 ───────────────
  function useBaseline() {
    const d = S.detail || {};
    const out = (d.job || {}).output || '';
    if (!out) { return; }
    const path = out.replace(/[\\/]+$/, '') + '\\pace_baseline.json';
    if ($('talkBaseline')) $('talkBaseline').value = path;
    if ($('fRate')) $('fRate').value = 'auto';
    // 画幅跟着参考片走：竖屏参考片做竖屏口播，省得又踩"以为竖屏其实横屏"
    const src = d.src || {};
    if ($('fAr') && src.w && src.h) $('fAr').value = src.h > src.w ? '9:16' : '16:9';
    try {
      const form = {};
      ['fVoice', 'fRate', 'fAr', 'fStyle', 'fRender', 'fArtMax'].forEach(x => { if ($(x)) form[x] = $(x).value; });
      form.talkBaseline = path;
      localStorage.setItem('lanes.form', JSON.stringify(form));
    } catch (e) {}
    switchLane('talk');
    updateEstimate();
    const msg = $('submitMsg');
    if (msg) { msg.className = 'msg ok'; msg.textContent = '已带上基线：镜长与语速都跟参考片走'; }
    try { window.scrollTo({ top: 0, behavior: 'smooth' }); } catch (e) {}
  }

  // ── P50：启动预热的现状 + 冷成本盘点 ─────────────────
  // 预热的账以前只活在 logs/warmup.log 里：页面上既不知道它跑没跑、花了多少，
  // 也没法从页面发起一次盘点。这里只做两件薄事——把 /api/lanes 的 warmup 显示出来，
  // 以及给 cold_cost.py 一个按钮（后台跑，页面轮询状态）。
  function warmLine(w) {
    const el = $('sysWarm');
    if (!el) return;
    const st = (w && w.state) || 'idle';
    if (st === 'done') {
      const ms = Number(w.ms || 0);
      const v = (w.detail || {}).voice_ms;
      const r = (w.detail || {}).render_ms;
      const bits = [];
      if (v !== undefined && v !== null) bits.push('语音 <b>' + Math.round(Number(v)) + 'ms</b>');
      if (r !== undefined && r !== null) bits.push('图板大件 <b>' + Math.round(Number(r)) + 'ms</b>');
      el.innerHTML = '<span class="ok">✓ 已完成 ' + Math.round(ms) + 'ms</span>'
        + (bits.length ? ' · ' + bits.join(' · ') : '')
        + (w.at ? ' · <span style="color:var(--fg4,#6b7280)">' + esc(w.at) + '</span>' : '');
    } else if (st === 'running') {
      el.innerHTML = '<span class="warn">正在预热…</span>';
    } else if (st === 'fail') {
      el.innerHTML = '<span class="bad">预热失败</span> ' + esc(w.err || '');
    } else {
      el.innerHTML = '<span style="color:var(--fg3)">这个进程没预热（或还没开始）</span>'
        + ' <span style="color:var(--fg4,#6b7280)">首次任务会替它现付</span>';
    }
  }

  // P168：冷成本盘点卡默认收成一行。
  // 这张卡是 P164 做的"每条冷成本各自多少"，内容很硬（12 行 × 5 列，440 像素高），
  // 但它每次进页面都自己摊开，把下面的口播面板与整张列表卡一起往下推半屏。
  // 它属于"查的时候才要"的东西，不是"每次都要看"的东西 —— 所以默认只剩卡头那一行，
  // 点「展开」才铺开；展开/收起记在本地，下次进来按上次的来。
  const COLD_KEY = 'shuohao.coldOpen.v1';
  function coldOpenPref() {
    try { return localStorage.getItem(COLD_KEY) === '1'; } catch (e) { return false; }
  }
  function setColdOpenPref(v) {
    try { localStorage.setItem(COLD_KEY, v ? '1' : '0'); } catch (e) { /* 存不了就只这一趟有效 */ }
  }
  let coldForceOpen = false;

  function paintCold(d) {
    const box = $('coldBox');
    if (!box) return;
    const items = (d && d.items) || [];
    if (!items.length) { box.hidden = true; return; }
    const okItems = items.filter(x => x.ok && x.first_ms !== null && x.first_ms !== undefined)
      .slice().sort((a, b) => Number(b.first_ms) - Number(a.first_ms));
    const mv = Math.max.apply(null, okItems.map(x => Number(x.first_ms)).concat([1]));
    const col = (v) => /^值得/.test(v || '') ? 'var(--ok)' : (/^可选/.test(v || '') ? 'var(--warn)' : 'var(--fg4)');
    // 量级在表里只留短词（完整口径在表尾说明里），否则一列挤三行
    const shortV = (v) => /^值得/.test(v || '') ? '值得进预热'
      : (/^可选/.test(v || '') ? '可选（预热/TTL）' : (/^噪声/.test(v || '') ? '噪声' : (v || '—')));
    const rows = okItems.map(x => {
      const ms = Number(x.first_ms);
      const w = Math.max(2, Math.round(ms / mv * 120));
      const aw = x.after_warm === '不用再付' ? '<span class="ok">预热已付</span>'
        : (x.after_warm === '仍要付' ? '<span class="warn">仍要付</span>' : '<span style="color:var(--fg3)">—</span>');
      return `<tr><td style="width:210px;color:var(--fg2)">${esc(x.probe)}</td>
        <td style="width:210px"><i class="cb-bar" style="width:${w}px;background:${col(x.verdict)}"></i>
          <span style="margin-left:8px;color:${col(x.verdict)}">${Math.round(ms)}ms</span></td>
        <td style="width:150px;color:${col(x.verdict)}">${esc(shortV(x.verdict))}</td>
        <td style="width:88px">${aw}</td>
        <td style="color:var(--fg3);font-size:12px">${esc(x.note || '')}</td></tr>`;
    }).join('');
    const fail = items.filter(x => !x.ok);
    const miss = (d.missing_after_warm || []);
    box.hidden = false;
    // P168：默认收成一行。coldForceOpen 是"刚点了盘点"这一趟强制铺开。
    const open = coldForceOpen || coldOpenPref();
    coldForceOpen = false;
    box.classList.toggle('folded', !open);
    box.innerHTML = `<div class="cb-h">🧪 冷成本盘点
        <span class="hint" style="font-weight:400;color:var(--fg3);font-size:12px">
          每条都在各自的新进程里量「第一次」${d.at ? ' · ' + esc(d.at) : ''}</span>
        <span class="grow"></span>
        <span style="color:var(--fg3);font-weight:400;font-size:12px">
          ${d.warm_quick_ms ? '预热 quick 全程 ' + Math.round(Number(d.warm_quick_ms)) + 'ms' : ''}</span>
        <button class="ghost" id="coldFoldBtn" type="button">${open ? '收起' : '展开'}</button></div>
      <table><tr class="cb-head"><td>候选</td><td>第一次（条长=毫秒，按最贵归一）</td>
        <td>量级</td><td>预热后</td><td>备注</td></tr>${rows}</table>
      <div class="cb-note">预热跑完仍没导入：${esc(miss.length ? miss.join('、') : '（无记录）')}
        ${fail.length ? ' · 跑不起来：' + esc(fail.map(x => x.probe).join('、')) : ''}
        <br>口径：绝对值随机器负载浮动，只看量级（&lt;${d.noise_ms || 30}ms 噪声 / ≥${d.worth_ms || 300}ms 值得进预热）。</div>`;
    const foldBtn = $('coldFoldBtn');
    if (foldBtn) {
      foldBtn.addEventListener('click', () => {
        const nowFolded = !box.classList.contains('folded');
        box.classList.toggle('folded', nowFolded);
        setColdOpenPref(!nowFolded);
        foldBtn.textContent = nowFolded ? '展开' : '收起';
      });
    }
  }

  async function loadColdCost() {
    try { paintCold(await jget('/api/lanes/coldcost')); } catch (e) {}
  }

  async function runColdCost() {
    const msg = $('coldMsg');
    const btn = $('coldBtn');
    coldForceOpen = true;          // P168：人主动点了盘点，这一趟必须铺开给他看
    if (msg) { msg.className = 'msg'; msg.textContent = '正在逐条计时（约 30–60 秒）…'; }
    if (btn) btn.disabled = true;
    try {
      await jget('/api/lanes/coldcost?run=1');
    } catch (e) {
      if (msg) { msg.className = 'msg bad'; msg.textContent = '起不来：' + e.message; }
      if (btn) btn.disabled = false;
      return;
    }
    const t0 = Date.now();
    const tick = async () => {
      let d = null;
      try { d = await jget('/api/lanes/coldcost'); } catch (e) {}
      const st = d && d.state;
      if (st === 'done' || st === 'fail' || st === 'cached' || st === 'idle') {
        if (btn) btn.disabled = false;
        if (msg) {
          msg.className = 'msg ' + (st === 'done' ? 'ok' : 'bad');
          msg.textContent = st === 'done' ? '盘点完成' : (st === 'fail' ? ('失败：' + (d.err || '')) : '');
        }
        if (st === 'done' || st === 'cached') paintCold(d);
        return;
      }
      if (Date.now() - t0 > 180000) {
        if (btn) btn.disabled = false;
        if (msg) { msg.className = 'msg bad'; msg.textContent = '等太久了，先放下（后台还在跑，稍后刷新可看）'; }
        return;
      }
      setTimeout(tick, 1500);
    };
    setTimeout(tick, 1200);
  }

  // P96：把门的账那一行抄成文字。报告、复盘、跟人交代"这条片改了几次"都要用它，
  // 而截图能看不能抄。剪贴板在非 https、无手势等情况下会失败——失败也要说清，
  // 不然点了没反应，人会以为按钮坏了。**不用原生 prompt/confirm**：它们会卡死渲染器。
  // 提示往哪儿写：门停着时页面上有 #patchMsg；出片后改表区整块撤掉，
  // 提示就没地方落。这时临时补一行，别让"点了没反应"再次发生。
  function copyBox() {
    let box = $('patchMsg');
    if (box) return box;
    box = document.getElementById('copyMsg');
    if (!box) {
      const host = document.querySelector('.qc') || $('detailBody');
      if (!host) return null;
      box = document.createElement('div');
      box.id = 'copyMsg';
      box.className = 'meta-row';
      box.style.marginTop = '6px';
      host.appendChild(box);
    }
    return box;
  }

  async function copyLedger(jid) {
    const id = String(jid || S.jid || '');
    const d = S.lastDetail || null;
    // 详情接口把门的账放在顶层 ledger（gate 里只有状态位）。
    // 只认 d.gate.ledger 的话按钮永远读到空串，点了就回"还没有门的账"——P96 真机撞到过。
    const did = d ? String(d.id || (d.job && d.job.id) || '') : '';
    const same = !id || !did || did === id;
    const L = (d && same) ? (d.ledger || (d.gate && d.gate.ledger) || null) : null;
    const line = (L && L.one_line) || '';
    const box = copyBox();
    if (!line) { if (box) box.textContent = '这条任务还没有门的账（没开门或还没写）'; return ''; }
    let ok = false;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(line);
        ok = true;
      }
    } catch (e) { ok = false; }
    if (!ok) {
      // 退路：塞进一个选中态的临时文本框，让系统复制命令接手。
      try {
        const ta = document.createElement('textarea');
        ta.value = line; ta.style.position = 'fixed'; ta.style.opacity = '0';
        document.body.appendChild(ta); ta.select();
        ok = document.execCommand('copy');
        document.body.removeChild(ta);
      } catch (e2) { ok = false; }
    }
    if (box) box.textContent = ok ? ('已复制：' + line) : ('复制没成功，这一行是：' + line);
    return line;
  }

  // P97：出片后再改一镜——重开门。这一步会重新采样、重新等一次门、再渲整段，
  // 所以按钮文案必须把"要重新等门"说出来，别让人以为是"改一下就完事"。
  async function reopenGate(jid) {
    const id = String(jid || S.jid || '');
    if (!id) return '';
    let msg = '';
    try {
      await jpost('/api/job/' + encodeURIComponent(id) + '/codev/reopen', {});
      msg = '重开门了：重新采样中，采完会停在门上等你点头（整段这会儿还没渲）。';
    } catch (e) {
      msg = '重开门没成功：' + (e.message || e);
    }
    S.patchNote = { id: id, text: msg, err: /没成功/.test(msg) };
    await openDetail(id);
    if (!S.timer) poll();
    return msg;
  }

  window.LanesUI = {
    close, openDetail, submit, loadJobs, useBaseline, saveBaseline, loadTemplates,
    startBatch, refreshBatches, stopBatch, retryBatch, closeBatch,
    runColdCost, loadColdCost,
    // P89：代码视频的入口与样例表，给截图脚本和手工验收用
    submitCodev, fillCodevSample, switchLane,
    // P92：确认门点头（详情页按钮走这里，脚本也能直接调）
    confirmGate,
    // P94：门停着的时候就地改一镜（详情页"改这一镜"按钮走这里）
    patchShot,
    // P96：把门的账那一行抄成文字
    copyLedger,
    // P97：出片后重开门（重新采样 → 重新等门 → 重新渲）
    reopenGate,
    // P107：探活随时能重跑（帧目录被清理以后，页面不会自己再验）
    probeNow,
    // P113：只验一个比点（比点表里每行那颗「只比这点」）
    probeOne,
    // P113：改过没重算的那一镜就地补算
    rerenderShot,
    // P117：这一片不收某个自动补词（写在片本地 nosplit_block.json）
    dropNosplit,
    // P118：改完名单顺手整段补算 / 从别的片抄名单 / 时间线往回翻
    nosplitRerender, copyNosplit, moreWarnHist, toggleWarnDirty, loadNosplit,
    saveVoiceText, undoNosplitFrom,
    // P121：四颗新键（念法模板存/套、按镜看只看问题、名单按多来源撤）。
    // 少导出一个，页面上的 onclick 就是"点了没反应"——这种错在截图上看不出来。
    saveVoiceTpl, applyVoiceTpl, loadVoiceTpl,
    ctOnlyBad, ctExpandAll,
    undoNosplitSrc,
    // P122：列表的查找与删除。纯函数也一并导出 —— 单测在 node 里直接调，
    // 不用再把源码正则抠一遍（抠出来的和跑的就不是同一份了）。
    setQ, selectShown, delSel, syncPickUI,
    jobHay, jobMatchQ, filterJobs, pickSummary, delLine, outLabel,
    // P123：起草 / 试听 / 导分轨三件。导出成三份是为了单测能逐个点（它们在 node 里
    // 需要 document，所以单测只验"源码里有这条路径 + 三条边界的话在不在"）。
    draftCodev, tryCodevVoice, exportTracks,
    // P124：改稿 / 裁块 / 偏好记忆三件，同理导出给单测点名
    tweakCodev, zoomShot, cvPrefsLoad, cvPrefsSave,
    // P125：裁块自己拉框（点整帧挪框 / 两档改大小），以及连念试听
    zoomPick: cvZoomPick, zoomStep: cvZoomStep, cvZoomLoad,
    // P126：只改这镜（铅笔）/ 4K 多等多久（选项文案跟着表变）
    tweakOne, cvScaleHint, cvTableSeconds, cvBrief,
    // P126：连念"砍几个字"的候选一键填进表
    fillTrimFrom,
    // P126：卡点秒数点了跳播放器
    seekCodev,
    // P135：prev 里钉住这一版 / 解钉
    pinPrev,
    // P137：旁白掉了之后的两颗（只重合成旁白 / 换个音色）。不导出就是"点了没反应"。
    cvRemixVoice, cvFocusVoice,
    // P143：详情里那颗「再探一次」/ 失败原因点开跳到问题块 / 账的两件读写
    //（不导出就是"点了没反应"，这种错在截图上又看不出来）
    cvVoiceProbeNow, warmWhyJump, roweightNoteTxt, warmWhySay, warmWhyClear,
    voxFailLoad, voxFailSave, voxFailDrop, cvWideHm, cvWideAgeTxt,
    // P144：这四件也都是"点了就没反应"的入口，一样要导出
    //（骨架那句点开看账 / 过期那句重对 / 旁白账摊开与单条撤 / 搜索前缀）
    roweightToggle, roweightBriefHtml, roweightHintWrite,
    cvWideAgain, cvVoiceFailMore, cvVoiceFailDraw, voxFailList, voxFailDropOne,
    qPrefixTerm, qPrefixHay,
    // P145：前缀钉子插入 / 摊开层末尾那句合计 / 成本格缺口 / 重对成功后的自动收起
    qPrefixPick, roweightRestTxt, cvCostGap, jobNoteAuto, ltInlineToggle,
    // P146：按天折 / 与上一期比 / 这一档最近一次（三件都是"点了才看得见"的说明，导出给脚本核）
    roweightSpanTxt, ltDeltaTxt, cvCostAgoTxt,
    // P147：那一档最近三条 / 上一期那一行 / 只看某一天 / 行首画幅小标
    cvAgoRows, cvAgoHtml, cvCostAgoHtml, cvAgoMount, ltPrevHtml, ltPrevMount,
    roweightDayPick, arPillHtml,
    // P148：账里那条时刻跳到片子 / 某一期的逐支路原始读数 / 画幅小标直接筛 /
    // 按天筛后把"一共多少、散在几天"说清
    cvAgoJump, ltRowDetailHtml, ltRowPick, ltWireRows, qArPick, roweightDayScopeTxt,
    // P149：缺记时说明为什么缺 / 账里那行拷出来 / 画幅选中态 / 期里支路名切过去 /
    // 搜框里打了日期要说清这里不认日期
    ltRowGapTxt, cvAgoRowOf, qArActive, ltLanePick, qDateHintTxt,
    // P150：缺记的判据 / 这一路近 5 期 / 留屏三档（含刷新也在）
    ltRowGapWhy, ltLaneHistHtml, ltLaneHistRows, ltLaneHistPick, bootNoteKeep,
    noteKeepSave, noteKeepClear,
    // P151：整份账都没那一栏时收到表头说一次 / 近 5 期里某一期也能点 / 两期对比 /
    // 留屏带"什么时候留的" / 切支路带钟点 / 成本档对不上要说清
    ltGapHeadTxt, ltHistAtPick, ltWireLaneHist, ltCmpTxt, ltCmpPick, ltCmpSel: ltCmpSel,
    ltKeepWhen, ltNowStr, ltClockTxt,
    // P152：表头那颗「去最新那一期看」/ 行内与这一期的差 / 对比到三、四期的走势 /
    // 留屏"几天前" / 切支路"在那儿待了多久" / 成本档一键切过去
    ltGapNewestPick, ltVsCurTxt, ltDwellTxt, cvApplyKey, LT_CMP_MAX,
    ltLaneLink, ltSrcTxt, cvCostSampleWarn,
    // P153：这一期比上一期 / 一路平常（中位数）与"是平常的几倍" / 三四期对比里最慢那期 /
    // 上次用过的成本档记住并恢复 / 今天第几趟来这一路 / 留屏"上周三"那一档
    ltVsPrevTxt, ltNormMs, ltVsNormTxt, ltTripTxt, cvKeyRestore, cvKeySaveNow,
    CV_KEY_STORE, LANE_TRIPS_KEY,
    // P154：最慢那期钉进对比、两期逐支路差、跨天时长说明、当天累计停留、成本档固定
    ltCmpSlowest, ltSlowPin, ltLanesDiffHtml, ltDwellStaleTxt,
    ltLaneTotalAdd, ltLaneTotalTxt, LANE_TOTAL_KEY,
    cvKeyName, cvKeyPinNow, cvKeyPinBar,
    // P155：支路人话名、按路取某期冷读、逐支路差「只看变慢的」、趟数与累计合并
    laneName, LANE_TITLE, ltColdOf, ltDiffOnlyToggle, ltTripCount, ltTodayTxt,
    // P156：今天这一路最久一趟、成本格里那句"固定了哪一档（改档自动跟）"、全选按钮翻面
    ltLaneLongAdd, ltLaneLongRead, LANE_LONG_KEY,
    cvPinNoteHtml, cvPinNameOf,
    // P158：成本格那一行重画（取证时先造一份"固定过哪一档"，再让这一行按新的读）
    cvCostKindBar,
    // P157：记住「只看变慢的」这个视图（收行那一份口径、存与读）、页签上"最近一支变慢"的小点、
    // 上一次进这一路是什么时候、支路页签重画（账回来要跟着重画一次，小点才跟着最新两期走）
    ltApplyDiffOnly, ltDiffOnlyOn, ltDiffOnlySave, LT_DIFFONLY_KEY,
    ltSlowLaneMap, ltLaneLastRead, ltLaneLastWrite, ltLastTxt, renderLanes,
    // P137：钉住快到期的横幅"今天不再提示"
    pinSoonOff,
    // P138：横幅上直接续 30 天（走 prev-pin 同一个口子）
    pinSoonRenew,
    // P137：成本账重读（剔完/撤完/取证脚本都要它）
    loadCodevCost,
    // P126：行上小喇叭试听
    sfxTry,
    state: S,
  };
  document.addEventListener('DOMContentLoaded', init);
})();



