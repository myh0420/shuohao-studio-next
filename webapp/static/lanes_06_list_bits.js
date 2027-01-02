/* lanes_06_list_bits.js — 支路工作台第 6/12 片（P192 从 lanes.js 单 IIFE 切出）
 *
 * 职责：列表小件：步骤条、重试、耗时折叠表、失败分组
 * 原行号：L5759-L6883（lanes.js 13803 行，切前快照在 archive/2027-01-02_p192/）
 *
 * 为什么是平铺而不是命名空间：P192 拍板「继续全局平铺，靠 <script> 顺序」。
 * 本片里的 function / const / let 都在 script 顶层，跨片共享全局词法环境；
 * 因此：
 *   1) 本片必须排在 lanes.html 里第 6 个（前一片之后、后一片之前），顺序不能换；
 *   2) 片内不要再包 IIFE —— 包了就把后面的片挡在外面了；
 *   3) 片与片之间不要出现同名顶层声明（重复 const/let 会直接 SyntaxError）。
 * 判据：scripts/check_js_parts.py 校验「拼接等价 + 无重名 + HTML 顺序一致」。
 */
'use strict';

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
