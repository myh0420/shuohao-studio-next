/* lanes_12_init.js — 支路工作台第 12/12 片（P192 从 lanes.js 单 IIFE 切出）
 *
 * 职责：init 与门账：init、cut 详情、帧探活、重开门、导出 window.__lanes、DOMContentLoaded
 * 原行号：L12654-L13799（lanes.js 13803 行，切前快照在 archive/2027-01-02_p192/）
 *
 * 为什么是平铺而不是命名空间：P192 拍板「继续全局平铺，靠 <script> 顺序」。
 * 本片里的 function / const / let 都在 script 顶层，跨片共享全局词法环境；
 * 因此：
 *   1) 本片必须排在 lanes.html 里第 12 个（前一片之后、后一片之前），顺序不能换；
 *   2) 片内不要再包 IIFE —— 包了就把后面的片挡在外面了；
 *   3) 片与片之间不要出现同名顶层声明（重复 const/let 会直接 SyntaxError）。
 * 判据：scripts/check_js_parts.py 校验「拼接等价 + 无重名 + HTML 顺序一致」。
 */
'use strict';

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
// P193：预热的状态**一直画完就不管**，是真机上那条「正在预热…」挂死的原因。
// 两处撞法都实测到了：
//   ① 首屏那次 /api/lanes 撞在 running（开着页面等冷启最常见）→ 画「正在预热…」，
//      而预热跑完不会主动通知页面，那句话就挂到手动刷新；
//   ② 服务刚起、预热线程还没动的那几百毫秒是 idle → 画「这个进程没预热」，
//      随后真的开始预热了，页面也永远不知道。
// 所以规矩改成：**没到终态（done / fail）就一直追**，每 1.5 秒问一次
// /api/lanes/warmup（极轻，只抄内存里那份状态，不读盘）；到终态立刻停，
// 60 秒还没结论就直说「没结论 + 当前状态 + 看日志」，不再让一个假状态无限挂着。
// ── P194：通用「追到终态」轮询（pollUntil）─────────────────────────
// 冷成本盘点（P50）与启动预热（P193）本来各写了一份手抄：每 N 秒问一次、拿到终态就停、
// 超预算说一句人话。两份的差别只有终态集合与预算，于是收成一份 ——
// 以后再加第三个"后台跑、页面等"的东西，不用再抄第三遍。
// 用 setTimeout 链而不是 setInterval：上一轮没回来时不会再开一轮（慢响应不会叠请求）。
// 返回 { stop() }：调用方在"换了一条任务 / 关页面"时主动停，别让定时器自己跑完预算。
function pollUntil(fetchFn, opts) {
  const o = opts || {};
  const ms = Math.max(200, Number(o.ms || 1500));
  const maxMs = Number(o.maxMs || 60000);
  let tries = 0;
  let timer = 0;
  let stopped = false;
  const t0 = Date.now();
  const meta = () => ({ tries: tries, elapsedMs: Date.now() - t0 });
  function stop() {
    stopped = true;
    if (timer) { clearTimeout(timer); timer = 0; }
  }
  async function step() {
    if (stopped) return;
    tries += 1;
    let d = null;
    try { d = await fetchFn(); } catch (e) { if (o.onError) o.onError(e, meta()); }
    if (stopped) return;
    const end = !!(d && o.isTerminal && o.isTerminal(d));
    if (end) stop();
    if (o.onTick) o.onTick(d, meta());
    if (end) return;
    if (Date.now() - t0 >= maxMs) { stop(); if (o.onTimeout) o.onTimeout(meta()); return; }
    timer = setTimeout(step, ms);
  }
  timer = setTimeout(step, 0);
  return { stop: stop };
}

const WARM_POLL_MS = 1500;
const WARM_POLL_MAX = 40;
// P194：预热六步的中文名与顺序。服务端每进下一步就往 warm_state 里写一个 `step`，
// 页面在 running 时据此说「第 2/6 步 · 语音探测」——那 3–14 秒里人才分得清
// "在干活"和"卡死了"（只能显示一句「正在预热…」时，两者看起来一样）。
const WARM_STEP_ORDER = ['env', 'import', 'voice', 'render', 'probe', 'encode'];
const WARM_STEP_LABEL = {
  env: '读环境快照', import: '导入支路内核', voice: '语音探测',
  render: '图板大件（numpy/PIL）', probe: 'ffprobe 探源片', encode: '试编 0.2s 空片',
};
let warmPollTimer = 0;            // pollUntil 的句柄（0 = 没在追）
let warmLastState = '';           // 上一轮「状态 + 步 + 等待」的签名，变了才重画

function warmSig(w) {
  const o = w || {};
  return String(o.state || 'idle') + '|' + String(o.step || '') + '|' + String(o.wait || '');
}
function stopWarmPoll() {
  if (warmPollTimer) { try { warmPollTimer.stop(); } catch (e) {} warmPollTimer = 0; }
}
function startWarmPoll() {
  if (warmPollTimer) return;          // 已经在追就别叠第二个定时器
  warmPollTimer = pollUntil(() => jget('/api/lanes/warmup'), {
    ms: WARM_POLL_MS,
    maxMs: WARM_POLL_MS * WARM_POLL_MAX,
    isTerminal: (w) => { const s = (w && w.state) || ''; return s === 'done' || s === 'fail'; },
    onTick: (w) => {
      const sig = warmSig(w);
      if (sig !== warmLastState) { warmLastState = sig; paintWarm(w); }
      const s = (w && w.state) || '';
      if (s === 'done' || s === 'fail') stopWarmPoll();
    },
    onTimeout: () => {
      const el = $('sysWarm');
      if (!el) return;
      el.innerHTML = '<span class="warn">预热还没结论</span>'
        + ' <span style="color:var(--fg4,#6b7280)">已等 '
        + Math.round(WARM_POLL_MS * WARM_POLL_MAX / 1000)
        + ' 秒（当前 ' + esc(String(warmLastState || 'unknown').split('|')[0]) + '）· 进度看 logs/warmup.log</span>';
    },
  });
}
// 只负责画，不碰定时器（轮询回调里也用它，避免互相调用把预算清零）
function paintWarm(w) {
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
    // P194：running 也说出"到哪一步了"（服务端每进下一步写一个 step）
    const step = String((w && w.step) || '');
    const ix = WARM_STEP_ORDER.indexOf(step);
    let line = '<span class="warn">正在预热…</span>';
    if (ix >= 0) {
      line += ' <span style="color:var(--fg3)">第 ' + (ix + 1) + '/' + WARM_STEP_ORDER.length
        + ' 步 · ' + esc(WARM_STEP_LABEL[step] || step) + '</span>';
    }
    if (w && w.wait) {
      line += ' <span style="color:var(--fg4,#6b7280)">（等页面安静）</span>';
    }
    el.innerHTML = line;
  } else if (st === 'fail') {
    el.innerHTML = '<span class="bad">预热失败</span> ' + esc(w.err || '');
  } else {
    el.innerHTML = '<span style="color:var(--fg3)">这个进程没预热（或还没开始）</span>'
      + ' <span style="color:var(--fg4,#6b7280)">首次任务会替它现付</span>';
  }
}
function warmLine(w) {
  if (!$('sysWarm')) return;
  const st = (w && w.state) || 'idle';
  warmLastState = warmSig(w);
  paintWarm(w);
  // 没到终态就追：idle 也要追（进程刚起时它是 idle，过几百毫秒才变 running）
  if (st === 'done' || st === 'fail') stopWarmPoll();
  else startWarmPoll();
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
  // P194：这一段的轮询与启动预热共用 pollUntil（原来这里自己抄了一套 1500ms / 180s）。
  // 终态集合是它自己的：done / fail / cached / idle，四者都算"不用再等了"。
  const ended = (d) => {
    const s = d && d.state;
    return s === 'done' || s === 'fail' || s === 'cached' || s === 'idle';
  };
  pollUntil(() => jget('/api/lanes/coldcost'), {
    ms: 1500,
    maxMs: 180000,
    isTerminal: ended,
    onTick: (d) => {
      if (!ended(d)) return;
      const st = d && d.state;
      if (btn) btn.disabled = false;
      if (msg) {
        msg.className = 'msg ' + (st === 'done' ? 'ok' : 'bad');
        msg.textContent = st === 'done' ? '盘点完成' : (st === 'fail' ? ('失败：' + ((d && d.err) || '')) : '');
      }
      if (st === 'done' || st === 'cached') paintCold(d);
    },
    onTimeout: () => {
      if (btn) btn.disabled = false;
      if (msg) { msg.className = 'msg bad'; msg.textContent = '等太久了，先放下（后台还在跑，稍后刷新可看）'; }
    },
  });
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
