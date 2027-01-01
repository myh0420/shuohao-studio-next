// 由 index.html 拆出：任务提交 / 轮询 / 列表 / 停止 / 重启 / 详情 / 重试关键帧
// 顶层函数保持全局，供 HTML 内联 onclick/onchange 调用

// 任务是否属于「步进手动」模式：优先信 job.mode（刷新页面后仍可靠），
// 内存标记与单选按钮只作兜底。三个来源任一为真就按步进交互渲染。
function _isStepJob(job) {
  // job 自带 mode 时以它为准：六步向导的 auto 子任务不该被全局 _stepMode 污染。
  if (job && job.mode) return job.mode === 'step';
  return !!((typeof _stepMode !== 'undefined' && _stepMode)
    || (typeof getMode === 'function' && getMode() === 'step'));
}

// ── 提交任务 ───────────────────────────────────────
// P3-4.1：新建任务页的来源下拉。只列“已完成且至少有一类资产”的 run；
// 值用 output 相对路径（后端会在 output/ 下解析并校验），不传绝对系统路径。
async function loadReuseCandidates() {
  const sel = document.getElementById('reuseFromRun');
  if (!sel) return;
  const keep = sel.value;
  try {
    // P79：只取剧情短剧的 run。复用角色/场景是短剧的语义，支路目录里没有 cast/art，
    // 但少发一点数据也更干净（这里不受「任务范围」开关影响，永远只问短剧）。
    const res = await fetch(API + '/api/jobs?lane=drama');
    if (!res.ok) return;
    const jobs = await res.json();
    const rows = (Array.isArray(jobs) ? jobs : [])
      .filter(j => j && j.status === 'done' && j.output && (j.cast_ready || j.art_ready))
      .sort((a, b) => String(b.started_at || '').localeCompare(String(a.started_at || '')))
      .slice(0, 30);
    sel.textContent = '';
    const none = new Option('不复用：按本轮大纲全部重新生成', '');
    sel.add(none);
    for (const j of rows) {
      const badge = [j.cast_ready ? '角色' : '', j.art_ready ? '场景' : ''].filter(Boolean).join('/');
      const title = j.novel_title || j.id;
      sel.add(new Option(`${title} · ${j.output}（${badge}）`, j.output));
    }
    if (keep) sel.value = keep;
    if (!rows.length) {
      const empty = new Option('暂无可复用任务（先完成一轮带角色/场景的 run）', '');
      empty.disabled = true;
      sel.add(empty);
    }
  } catch (e) {
    // 下拉失败不影响主流程：保持“不复用”即可，不弹错打断新建任务。
  }
}

// ── ⑨ 投产清单（prepare → 确认 → 才提交）──────────────────────────
// 借 drama-skills 的纪律：先把「提多少段 / 什么画幅 / 什么模型 / 最坏等多久」摊开，
// 用户勾选确认后才提交；参数一改，后端 409 打回并送新清单（旧确认作废）。
let _phEsc = (s) => String(s == null ? '' : s)
  .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  .replace(/"/g, '&quot;').replace(/'/g, '&#39;');

async function fetchPreparePlan(payload) {
  const res = await fetch(API + '/api/prepare', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  const data = await res.json();
  if (data.error) throw new Error(data.error);
  return data;
}

// 返回确认后的 plan_hash；用户取消则返回 null
function showPrepareSheet(plan) {
  return new Promise((resolve) => {
    const overlay = document.createElement('div');
    overlay.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,.6);z-index:99999;'
      + 'display:flex;align-items:center;justify-content:center;padding:18px;';
    const rows = (plan.items || []).map((it) => `
      <div style="display:flex;gap:12px;padding:8px 0;border-bottom:1px solid rgba(255,255,255,.07);">
        <div style="flex:0 0 170px;font-size:13px;color:var(--text2,#9aa3b5);">${_phEsc(it.label)}</div>
        <div style="flex:1;min-width:0;">
          <div style="font-size:13px;font-weight:600;">${_phEsc(it.value)}</div>
          ${it.detail ? `<div style="font-size:12px;color:var(--text2,#9aa3b5);margin-top:2px;">${_phEsc(it.detail)}</div>` : ''}
        </div>
      </div>`).join('');
    const notes = (plan.notes || []).map((n) =>
      `<div style="font-size:12px;color:var(--text2,#9aa3b5);margin-top:6px;">· ${_phEsc(n)}</div>`).join('');
    const warns = (plan.warnings || []).map((w) =>
      `<div style="font-size:12px;color:#e0a33e;margin-top:6px;">△ ${_phEsc(w)}</div>`).join('');
    overlay.innerHTML = `
      <div style="background:var(--bg2,#171b24);border:1px solid rgba(255,255,255,.12);border-radius:14px;
        max-width:760px;width:100%;max-height:86vh;overflow:auto;padding:20px;color:var(--text,#e8ecf5);">
        <div style="font-size:16px;font-weight:700;">⑨ 投产清单 · 提交前确认</div>
        <div style="font-size:12px;color:var(--text2,#9aa3b5);margin:6px 0 14px;">
          下面这些数字决定这次要提交多少段。确认后按此参数提交；任何一项改动都会让本次确认作废。
        </div>
        ${rows}
        ${notes}${warns}
        <label style="display:flex;align-items:center;gap:8px;margin-top:16px;font-size:13px;cursor:pointer;">
          <input type="checkbox" id="phOk" style="accent-color:var(--accent);width:16px;height:16px;"> 我已核对段数、画幅与视频模型
        </label>
        <div style="display:flex;gap:10px;justify-content:flex-end;margin-top:16px;">
          <button class="btn btn-secondary" id="phCancel">取消</button>
          <button class="btn btn-primary" id="phGo" disabled>确认并开始</button>
        </div>
      </div>`;
    document.body.appendChild(overlay);
    const close = (val) => {
      if (overlay.parentNode) overlay.parentNode.removeChild(overlay);
      resolve(val);
    };
    overlay.querySelector('#phOk').onchange = (e) => {
      overlay.querySelector('#phGo').disabled = !e.target.checked;
    };
    overlay.querySelector('#phCancel').onclick = () => close(null);
    overlay.querySelector('#phGo').onclick = () => close(plan.hash);
    overlay.onclick = (e) => { if (e.target === overlay) close(null); };
  });
}

async function submitJob() {
  if (getMode() === 'step') return submitStepJob();
  // 切回全自动时清掉步进内存标记，避免后面打开的任务详情被误判成步进
  _stepMode = false;
  const text = document.getElementById('novelText').value.trim();
  // 检查是否上传了 outline.json
  const outlineData = window._outlineData;
  const btn = document.getElementById('runBtn');
  btn.disabled = true;
  btn.textContent = '⏳ 生成投产清单...';

  document.getElementById('progressCard').style.display = 'block';
  _resetProgressLog('正在核算段数与参数...');

  const payload = Object.assign({}, collectRunParams(), {
    novel_text: text,
    outline_data: outlineData,
  });

  try {
    // ① 先要清单（只读，不建任务）。清单算不出来不阻断提交——宁可少一道确认，
    //    也不能让「清单接口挂了 = 完全没法做片」。
    let plan = null;
    try { plan = await fetchPreparePlan(payload); } catch (e) {
      console.warn('prepare 失败，跳过清单确认：', e && e.message);
    }
    // ② 用户确认（取消则整单不提交，按钮复位，什么都不烧）
    if (plan) {
      const confirmed = await showPrepareSheet(plan);
      if (!confirmed) {
        btn.disabled = false;
        btn.textContent = '🚀 开始制作';
        document.getElementById('progressCard').style.display = 'none';
        toast('已取消，未提交任务');
        return;
      }
      payload.plan_hash = confirmed;
    }
    btn.textContent = '⏳ 提交中...';

    // ③ 提交（409 = 参数在清单之后又变了，按后端送来的新清单再确认一次）
    let res = await fetch(API + '/api/run', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    let data = await res.json();
    if (res.status === 409 && data.need_confirm && data.plan) {
      const again = await showPrepareSheet(data.plan);
      if (!again) throw new Error('参数已变化，未确认新清单，任务未提交');
      payload.plan_hash = again;
      res = await fetch(API + '/api/run', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      data = await res.json();
    }
    if (data.error) throw new Error(data.error);

currentJobId = data.id;
      const _stopBtn = document.getElementById('stopRunBtn');
      if (_stopBtn) { _stopBtn.style.display = ''; _stopBtn.disabled = false; _stopBtn.textContent = '⏹ 停止任务'; }
      toast('任务已提交: ' + data.id);
      _resetProgressLog('流水线启动中，等待步骤回传...');
      pollJob(data.id);
  } catch (e) {
      toast('提交失败: ' + e.message, 'error');
    btn.disabled = false;
    btn.textContent = '🚀 开始制作';
  }
}

// ── 轮询任务状态 ───────────────────────────────────
function pollJob(jid) {
  if (pollTimer) clearInterval(pollTimer);
  // 步进模式每跑完一步都会生成告警 / 报告链接：写进固定容器并覆盖，
  // 否则逐节点推进时旧链接一层层 append 到进度卡里。
  const _dyn0 = document.getElementById('runDynamic');
  if (_dyn0) _dyn0.innerHTML = '';
  const _act0 = document.getElementById('runStepActions');
  if (_act0) _act0.innerHTML = '';
  // 换任务/重跑：立刻清掉上一个任务残留的 QC 进度条，别在首次轮询的 1.5s 空窗里显示假进度。
  const _qc0 = document.getElementById('qcProgressSlot');
  if (_qc0) _qc0.innerHTML = '';
  pollTimer = setInterval(async () => {
    try {
      const res = await fetch(API + '/api/job/' + jid);
      const job = await res.json();
      // 只记住这个任务实际用的参数，不改表单：新建任务时要的是用户填的值，
      // 不能被上一个任务的参数覆盖（改表单回填只在打开详情/续跑时做）。
      rememberJobCfg(job.config);
      updateProgress(job);
      // 后端已标 cancelled 但 steps 里仍有 running 步骤 = 还有子进程没退干净。
      // 旧版在这里立刻停轮询并隐藏「停止」，用户以为停了，后台却继续一段段出视频。
      const _stillRunning = (job.steps || []).some(s => s.status === 'running');
      if (job.status === 'cancelled' && _stillRunning) {
        const _stopBtnNow = document.getElementById('stopRunBtn');
        if (_stopBtnNow) { _stopBtnNow.style.display = ''; _stopBtnNow.disabled = false; _stopBtnNow.textContent = '⏹ 强制停止'; }
        return;   // 继续轮询，直到后端真正收尾
      }
      if (job.status === 'done' || job.status === 'error' || job.status === 'cancelled') {
        clearInterval(pollTimer);
        pollTimer = null;
        const _isStep = _isStepJob(job);
        const _stopBtn = document.getElementById('stopRunBtn');
        if (_stopBtn) _stopBtn.style.display = 'none';
        const btn = document.getElementById('runBtn');
        // 步进模式：本步跑完只是暂停等你审阅，正确下一步入口是 runStepActions 里的
        // 「继续下一步」(nextStep())。这里若把顶部 runBtn 恢复可点，点它会重新提交一个
        // 全新的项目任务（从头跑①大纲），丢掉当前进度——所以步进 done 仍保持禁用。
        // 失败/取消则恢复可点，允许用户从头重开。自动模式 done 恢复可点是正常语义（可再建新任务）。
        const _stepPaused = _isStep && job.status === 'done';
        btn.disabled = _stepPaused;
        btn.textContent = job.status === 'done'
          ? (_isStep ? '✅ 本步完成（点下方「继续下一步」）' : '✅ 完成')
          : job.status === 'cancelled' ? '⏹ 已取消' : '❌ 失败';
        if (job.status === 'cancelled') {
          toast('任务已停止；已完成的产物保留，可在任务列表「🔄 重启」续跑');
        }
        if (job.status === 'done') {
          const w = job.warnings || [];
          toast(w.length ? `制作完成，但有 ${w.length} 条告警（见任务详情）`
                         : (_isStep ? '本步完成，确认成果后点「继续下一步」' : '制作完成！'));
          if (w.length) {
            const card0 = _dyn0 || document.getElementById('progressCard');
            const box = document.createElement('div');
            box.style.cssText = 'margin-top:12px;padding:10px;border-radius:6px;background:rgba(255,196,0,.1);font-size:12px;line-height:1.7;';
            box.innerHTML = '<b>⚠ 告警</b><br>' + w.slice(0, 8).map(esc).join('<br>')
              + (w.length > 8 ? `<br>…另有 ${w.length - 8} 条，见任务详情` : '');
            card0.appendChild(box);
          }
          // 显示报告链接
          if (job.output_rel) {
            const card = _dyn0 || document.getElementById('progressCard');
            const link = document.createElement('a');
            link.href = outputHref(job.output_rel, '/report.html');
            link.target = '_blank';
            link.className = 'btn btn-primary';
            link.style.marginTop = '12px';
            link.textContent = '📄 查看报告';
            card.appendChild(link);
            const sblink = document.createElement('a');
            sblink.href = outputHref(job.output_rel, '/storyboard/storyboard-report.html');
            sblink.target = '_blank';
            sblink.className = 'btn btn-secondary';
            sblink.style.marginTop = '12px';
            sblink.style.marginLeft = '8px';
            sblink.textContent = '🎬 分镜报告';
            card.appendChild(sblink);
            const stglink = document.createElement('a');
            if (job.staging_report_ready === false) {
              stglink.className = 'btn btn-secondary';
              stglink.style.cssText = 'margin-top:12px;margin-left:8px;opacity:.5;cursor:not-allowed;';
              stglink.textContent = '🗺 站位报告（未生成）';
            } else {
              stglink.href = outputHref(job.output_rel, '/staging/staging-report.html');
              stglink.target = '_blank';
              stglink.className = 'btn btn-secondary';
              stglink.style.cssText = 'margin-top:12px;margin-left:8px;';
              stglink.textContent = '🗺 站位报告';
            }
            card.appendChild(stglink);
            const elink = document.createElement('a');
            elink.href = outputHref(job.output_rel, '/frames/episodes.html');
            elink.target = '_blank';
            elink.className = 'btn btn-secondary';
            elink.style.marginTop = '12px';
            elink.style.marginLeft = '8px';
            elink.textContent = '🎬 合集视频';
            card.appendChild(elink);
            // ⑦ 分镜看板：逐镜时间码 + 双段提示词 + 一键复制，跑完分镜就想对照检查。
            // 只认明确存在的文件（老服务不下发 board_ready 时不渲染，不给死链）。
            if (job.board_ready) {
              const bl = document.createElement('a');
              bl.href = outputHref(job.output_rel, '/storyboard/board.html');
              bl.target = '_blank';
              bl.className = 'btn btn-secondary';
              bl.style.marginTop = '12px';
              bl.style.marginLeft = '8px';
              bl.textContent = '🖼 分镜看板';
              card.appendChild(bl);
            }
          }
        } else {
          toast('制作失败，请查看日志', 'error');
        }
        // 步进模式：把「继续下一步 / 重跑本步 / 转全自动 / 报告」直接渲染在
        // 新建任务页的进度卡里，不再只能去任务列表详情弹窗找入口。
        if (typeof _renderRunStepActions === 'function') _renderRunStepActions(job);
        if (typeof _renderRunStepBar === 'function') _renderRunStepBar(job, true);
        // 详情弹窗没打开时没有 _wizWatch 收尾，这里兜底清掉阶段并发保护标记
        if (typeof _wizStageJob !== 'undefined' && _wizStageJob === jid) _wizStageJob = null;
      }
    } catch (e) { /* 忽略轮询错误 */ }
  }, 1500);
}

// ── 新建任务页「📊 运行进度」：全程静默增量 ───────────────────────
// 旧版每 1.5s 把 #stepIndicator 整块 innerHTML 重建、把 #progressLog 整块
// textContent 覆盖，再无条件 scrollTop=scrollHeight：会闪、丢文本选中/滚动位置，
// 用户往上翻看历史时每轮都被拽回底部。与详情弹窗 patchDetailSteps 同款思路：
// 按「行」比对，未变的一个 DOM 节点都不碰；变化的只改那一行文本；新步骤只在末尾追加。
// 只有换任务 / 重跑（步骤变少）/ 首次打开时才整段加载一次。
let _plogState = null;   // { log, jid, head, headNode, rows:[{text,cls}], nodes:[DOM] }
let _pindState = null;   // { ind, rows:[{cls,icon}] }

const _PLOG_STAGES = [
  ['①', '① 大纲'], ['②', '② 角色'], ['③', '④ 美术'], ['④', '⑤ 剧本'],
  ['⑤', '⑥ 站位'], ['⑥', '③ 圣经卡'], ['⑦', '⑦ 分镜'], ['⑧', '⑧ 报告'],
  ['⑨', '⑨ 视频'], ['⑩', '⑩ 漂移检测'], ['⑪', '⑪ 合集视频'],
  ['⑫', '⑫ 成片']
];

// 提交 / 步进提交时重置进度记录：只写一行提示，并让增量缓存从头开始。
// 所有「整段写入」都必须走这里，否则会绕过缓存导致 DOM 与记录对不上。
function _resetProgressLog(text) {
  const log = document.getElementById('progressLog');
  if (!log) return;
  const head = document.createElement('div');
  head.className = 'plog-row';
  head.textContent = text || '';
  log.replaceChildren(head);
  _plogState = {
    log: log, jid: null, head: text || '', headNode: head, rows: [], nodes: []
  };
  log.scrollTop = log.scrollHeight;
}

// ⑩ 漂移检测进度条：后端 job.progress 由 run_checked 逐行解析 QC 脚本的
// "[done/total]" 行实时回填（{label,done,total,percent,eta,elapsed}）。
// 纯函数、无 DOM 副作用，只在任务仍 running 且有 progress 时渲染，任务一结束
// job.status 不再是 running → 进度条自动消失（不会残留一个假的 87%）。
// embedded=true 时去掉 grid-column:1/-1（新建任务页进度卡是普通块级容器，不是详情弹窗的两列 grid）。
// 其余渲染口径与详情弹窗完全一致，共用同一份 HTML，避免两处样式/文案分叉。
// 具体实现（qcProgressParts / qcProgressHtml / patchQcProgress）见文件后半段「⑩ 进度条定点更新」。

function _plogRows(job) {
  const rows = (job.steps || []).map(s => {
    // 每步显示其自身的开始/结束时间（不用 new Date()，否则所有环节同一时刻且随轮询跳动）
    const hh = (t) => (t || '').split(' ')[1] || '';
    const st = hh(s.started_at || s.ts);
    const et = hh(s.finished_at || s.ts);
    const tstr = (s.status === 'running') ? `${st || '--:--:--'} ⟳ 进行中` : `[${st}~${et || st}]`;
    if (s.status === 'ok') return { text: `${tstr} ✓ ${s.name}`, cls: 'ok' };
    if (s.status === 'running') {
      // 长步骤（⑩ 漂移检测）实时进度：只附到 label 对得上的那一步，避免串台。
      const p = job.progress;
      const tail = (p && job.status === 'running' && p.label && s.name === p.label && Number(p.total) > 0)
        ? ` · ${p.done}/${p.total} (${qcPct(p)}%) · ${p.eta || ''}` : '';
      return { text: `${tstr} ${s.name} 运行中...${tail}`, cls: '' };
    }
    if (s.status === 'fail' || s.status === 'timeout' || s.status === 'error') {
      // 摘要取真正的错误行（跳过「异步兜底已启用」等启动提示），与 core.js 同口径。
      const err = stepDetailLine(s, 80);
      return { text: `${tstr} ✗ ${s.name} ${err}`, cls: 'fail' };
    }
    // warn=跑了但有告警、不阻断（如 checkup 未过项）；绝不能落进下面的「跳过」兜底，
    // 否则 ①大纲校验 / ⑤剧本校验 的真实告警会被伪装成「⊘ 跳过」。与 core.js
    // renderStepHtml 的 △ 口径一致；用 skip 类复用 .log .skip 的 warning 橙色（app.css 无 .warn 类）。
    if (s.status === 'warn') {
      const first = stepDetailLine(s, 60);
      return { text: `${tstr} △ ${s.name} (有告警，不阻断)${first ? ' · ' + first : ''}`, cls: 'skip' };
    }
    if (s.status === 'cancelled') return { text: `${tstr} ⏹ ${s.name} (已取消)`, cls: 'skip' };
    return { text: `${tstr} ⊘ ${s.name} (跳过)`, cls: 'skip' };
  });
  if (job.errors && job.errors.length) {
    rows.push({ text: '\n\n错误:\n' + job.errors.join('\n'), cls: 'fail' });
  }
  return rows;
}

function _patchProgressLog(job) {
  const log = document.getElementById('progressLog');
  if (!log || !job.steps) return;
  const rows = _plogRows(job);
  const st = _plogState;
  // DOM 被外部换掉 / 换新任务 / 重跑后步骤变少 → 整段重新加载一次；其余一律静默增量。
  const needReset = !st || st.log !== log || !log.firstChild
    || !st.headNode || !st.headNode.isConnected || st.headNode.parentElement !== log
    || st.jid !== (job.id || '')
    || rows.length < st.rows.length
    || st.nodes.some(n => !n.isConnected || n.parentElement !== log);
  const atBottom = (log.scrollHeight - log.scrollTop - log.clientHeight) <= 24;
  if (needReset) {
    const head = document.createElement('div');
    head.className = 'plog-row';
    head.textContent = st ? st.head : (log.textContent || '');
    const nodes = rows.map(r => {
      const d = document.createElement('div');
      d.className = 'plog-row' + (r.cls ? ' ' + r.cls : '');
      d.textContent = r.text;
      return d;
    });
    log.replaceChildren(head, ...nodes);
    _plogState = { log: log, jid: job.id || '', head: head.textContent,
                   headNode: head, rows: rows, nodes: nodes };
  } else {
    for (let i = 0; i < rows.length; i++) {
      if (i < st.rows.length) {
        // running → ok / 补上 stderr：只改这一行，节点复用，不清空整块
        if (st.rows[i].text !== rows[i].text && st.nodes[i]) st.nodes[i].textContent = rows[i].text;
        if (st.rows[i].cls !== rows[i].cls && st.nodes[i]) {
          st.nodes[i].className = 'plog-row' + (rows[i].cls ? ' ' + rows[i].cls : '');
        }
      } else {
        const d = document.createElement('div');
        d.className = 'plog-row' + (rows[i].cls ? ' ' + rows[i].cls : '');
        d.textContent = rows[i].text;
        log.appendChild(d);                       // 新记录只在末尾追加
        st.nodes.push(d);
      }
    }
    st.jid = job.id || '';
    st.rows = rows;
  }
  // 静默跟随：只有用户原本就贴在底部（或整段重载）才滚到底；
  // 手动上滚查看历史时完全不动，不再每 1.5s 把人拽回去。
  if (atBottom || needReset) log.scrollTop = log.scrollHeight;
}

function _patchStepIndicator(job) {
  const ind = document.getElementById('stepIndicator');
  if (!ind || !job.steps) return;
  // 子步骤如 ⑨视频-E01 / ⑪合集-E01 归入对应阶段，只算 class/图标，label 从不重建
  const rows = _PLOG_STAGES.map(([k]) => {
    const sub = job.steps.filter(s => (s.name || '').trim().startsWith(k));
    let status = 'pending';
    if (sub.length) {
      if (sub.some(s => s.status === 'running')) status = 'running';
      else if (sub.some(s => s.status === 'fail' || s.status === 'timeout' || s.status === 'error')) status = 'fail';
      else if (sub.some(s => s.status === 'ok')) status = 'ok';
      else if (sub.every(s => s.status === 'skip')) status = 'skip';
    }
    return {
      cls: status === 'ok' ? 'done' : status === 'fail' ? 'fail' : status === 'running' ? 'running' : status === 'skip' ? 'skip' : 'pending',
      icon: status === 'ok' ? '✓' : status === 'running' ? '⟳' : status === 'fail' ? '✗' : status === 'skip' ? '⊘' : '○'
    };
  });
  if (!_pindState || _pindState.ind !== ind || ind.children.length !== _PLOG_STAGES.length) {
    ind.innerHTML = _PLOG_STAGES.map(([, label], i) =>
      `<div class="step ${rows[i].cls}"><span class="step-num">${rows[i].icon}</span>${label}</div>`).join('');
    _pindState = { ind: ind, rows: rows };
    return;
  }
  rows.forEach((r, i) => {
    const node = ind.children[i];
    if (!node) return;
    const cls = 'step ' + r.cls;
    if (node.className !== cls) node.className = cls;
    const num = node.firstElementChild;
    if (num && num.textContent !== r.icon) num.textContent = r.icon;
  });
  _pindState.rows = rows;
}

// ⑩ 漂移检测百分比：**不要用后端 percent**。
// 后端是整数截断（done*100//total），漂移检测动辄 400+ 组比对时，前 4 组全算成 0%
// → 进度条填充宽度 0px，看起来像「根本没有进度条」。这里按 done/total 自己算，
// 保留 1 位小数，保证第一组跑完就有可读百分比。
function qcPct(p) {
  const total = Number(p && p.total) || 0;
  const done = Number(p && p.done) || 0;
  if (total <= 0) return 0;
  return Math.round(Math.max(0, Math.min(100, done * 100 / total)) * 10) / 10;
}

// ⑩ 漂移检测进度条：文本与宽度拆出来单独算，
// 这样「就地改文本」和「整块重建 HTML」用同一份口径，不会分叉。
function qcProgressParts(job) {
  if (!job) return null;
  // 分步模式下 ⑩ 漂移跑在独立子任务里，结构化进度写在子任务的 job.progress；
  // 详情弹窗停在父任务视角时，父任务自己没有 progress（而且往往是 done 状态），
  // 所以优先取详情轮询解析、并经 _qcSourceJob() 注入的「正在跑的 ⑩ 子任务进度」。
  // 没有活跃子任务进度时，才回退到 job 自己的进度（全流程 / 子任务自身详情）。
  const ap = job.active_progress;
  const p = (ap && Number(ap.total) > 0) ? ap
          : (job.status === 'running' ? job.progress : null);
  if (!p) return null;
  const total = Number(p.total) || 0;
  if (total <= 0) return null;
  const done = Number(p.done) || 0;
  const pct = qcPct(p);
  // fillPct 只用于填充宽度：pct 极小时给 1.2% 的最小可见宽度，
  // 否则 0.2% 在 500px 宽的条上是 1px、还会被 1px 边框吃掉 → 视觉上「没进度」。
  const fillPct = pct > 0 ? Math.max(pct, 1.2) : 0;
  const pctTxt = Number.isInteger(pct) ? String(pct) : pct.toFixed(1);
  const label = esc(p.label || '检测进度');
  const eta = esc(p.eta || '');
  const elapsed = Number(p.elapsed) || 0;
  const mm = Math.floor(elapsed / 60), ss = elapsed % 60;
  const elapsedTxt = mm > 0 ? `${mm}分${String(ss).padStart(2, '0')}秒` : `${ss}秒`;
  return {
    pct,
    fillPct,
    label,
    labelTxt: '⟳ ' + label,
    statTxt: `${done}/${total} · ${pctTxt}% · 已用 ${elapsedTxt} · ${eta}`,
  };
}
function qcProgressHtml(job, embedded) {
  const c = qcProgressParts(job);
  if (!c) return '';
  // embedded=false 用在详情弹窗的独立槽位里（已不在 grid 内，故用 margin-bottom 而不是 grid-column）
  const gridStyle = embedded ? 'margin-top:2px;' : 'margin-top:2px;margin-bottom:16px;';
  return `<div class="qc-progress" style="${gridStyle}" role="progressbar" aria-valuenow="${c.pct}" aria-valuemin="0" aria-valuemax="100" aria-label="${c.label}">
      <div style="display:flex;justify-content:space-between;align-items:baseline;font-size:12px;margin-bottom:5px;">
        <span class="qc-label" style="color:var(--text1);font-weight:600;">${c.labelTxt}</span>
        <span class="qc-stat" style="color:var(--accent2);font-variant-numeric:tabular-nums;">${c.statTxt}</span>
      </div>
      <div style="height:9px;background:var(--surface2);border:1px solid var(--border);border-radius:5px;overflow:hidden;">
        <div class="qc-fill" style="height:100%;width:${c.fillPct}%;background:linear-gradient(90deg,var(--accent),var(--accent2));transition:width .45s ease;"></div>
      </div>
    </div>`;
}
// ⑩ 进度条定点更新：只改标签文本、统计文本和填充宽度。
// 以前整块 innerHTML 重建 —— elapsed 每秒都在变 → 每轮都重建 → 进度卡/详情弹窗整块闪、
// 下面跟着位移。任务结束（不再是 running / 无 progress）才整块清一次。
function patchQcProgress(slotId, job, embedded) {
  const slot = document.getElementById(slotId);
  if (!slot) return;
  const c = qcProgressParts(job);
  if (!c) { if (slot.firstChild) slot.innerHTML = ''; return; }
  const box = slot.querySelector('.qc-progress');
  if (!box) { slot.innerHTML = qcProgressHtml(job, embedded); return; }
  const lab = box.querySelector('.qc-label');
  if (lab && lab.textContent !== c.labelTxt) lab.textContent = c.labelTxt;
  const stt = box.querySelector('.qc-stat');
  if (stt && stt.textContent !== c.statTxt) stt.textContent = c.statTxt;
  const fill = box.querySelector('.qc-fill');
  if (fill) { const w = c.fillPct + '%'; if (fill.style.width !== w) fill.style.width = w; }
  if (box.getAttribute('aria-valuenow') !== String(c.pct)) box.setAttribute('aria-valuenow', String(c.pct));
}

// 新建任务页进度卡的 ⑩ 实时进度条：与详情弹窗共用同一份 HTML 与同一套定点更新。
// 任务一结束 job.status 不再是 running → 进度条自动消失（不会残留一个假的 87%）。
function _patchQcProgress(job) {
  patchQcProgress('qcProgressSlot', job, true);
}

function updateProgress(job) {
  _patchStepIndicator(job);
  _patchProgressLog(job);
  _patchQcProgress(job);
  // 步进模式：同步刷新进度卡里的 12 个节点圆点（内部有节流）
  if (typeof _renderRunStepBar === 'function') _renderRunStepBar(job);
}

// ── 任务列表 ───────────────────────────────────────
// 勾选状态单独持久保存：renderJobs 会整体重建 #jobsList 的 DOM，
// 若只依赖 checkbox 自身的 checked，2s 轮询一到就被重置成「未选中」。
const _selectedJobIds = new Set();
let _lastJobsSig = null;
let _lastJobsData = [];              // 折叠/展开时用最近一次接口数据强制重绘
// 任务列表页与概览「最近任务」共用同一套折叠状态：在任一处收起，另一处也保持收起
const _collapsedJobIds = new Set();  // 被折叠的主任务 id（子任务 DOM 保留，只切 display）
let _jobsFetchFails = 0;   // 连续轮询失败次数：≥2 时列表顶部提示「服务掉线，报告链接打不开」
let _lastDashboardJobs = [];         // 概览折叠时用最近一次接口数据重绘
let _lastRecentSig = '';
let dashboardTimer = null;           // 概览页轮询（状态/步骤实时刷新，5s）
// 列表内正在按下/勾选时，短暂冻结自动重绘：mousedown→mouseup 之间若 DOM 被换掉，
// click 事件不会触发，表现为「刚勾上就变回去」。事件委托，动态重建的节点也生效。
let _jobsInteractUntil = 0;
const _inJobsList = (e) => !!(e.target && e.target.closest &&
  (e.target.closest('#jobsList') || e.target.closest('#recentJobs')));
document.addEventListener('pointerdown', (e) => {
  if (_inJobsList(e)) _jobsInteractUntil = Date.now() + 1200;
}, true);
document.addEventListener('change', (e) => {
  if (_inJobsList(e)) _jobsInteractUntil = Date.now() + 600;
}, true);

// ── 详情弹窗步骤流：增量静默更新 ──────────────────────────────
// 旧版每 2s 把 #detailStepsBox 整块 innerHTML 重建，步骤一多就闪、滚动位置和 hover 的
// 错误 title 全丢。现在按「步骤序号」逐行比对模型：未变的行一个 DOM 节点都不碰，
// 变化的行也只改行内文本/属性（不销毁节点），新步骤只在末尾 append；
// 只有首次渲染、重启清空（条数变少）或换了弹窗 DOM 才整块重置一次。
let _detailStepModels = null;
let _detailStepsBoxRef = null;
// 行内定点改：图标 / 名称 / 错误摘要 / title / 「重出」按钮，全部就地更新。
function _patchStepRow(row, old, m) {
  if (!row || !old) return;
  if (old.icon !== m.icon) { const e = row.querySelector('.sr-icon'); if (e) e.textContent = m.icon; }
  // 图标配色随状态一起变：running→ok 时 ⟳(蓝) 要变成 ✓(绿)，否则会出现「绿勾但蓝字」。
  if (old.tone !== m.tone) {
    const e = row.querySelector('.sr-icon');
    if (e) e.style.color = m.tone || 'var(--text2)';
  }
  if (old.name !== m.name) { const e = row.querySelector('.sr-name'); if (e) e.textContent = m.name; }
  if (old.err !== m.err) {
    const e = row.querySelector('.sr-err');
    if (e) { e.textContent = m.err; e.style.display = m.err ? '' : 'none'; }
  }
  // P63：曲线只在"点数/形状"真的变了时重建；每 2s 轮询都重画会让整行闪。
  if (old.spark !== m.spark) {
    const e = row.querySelector('.sr-spark');
    if (e) {
      if (m.spark) e.outerHTML = m.spark;
      else e.remove();
    } else if (m.spark) {
      const anchor = row.querySelector('.sr-err');
      if (anchor) anchor.insertAdjacentHTML('beforebegin', m.spark);
      else row.insertAdjacentHTML('beforeend', m.spark);
    }
  }
  // P65：时长徽标同理——只在数值真的变了时替换，别每轮都换节点（会把 title 的悬停打断）。
  if (old.dur !== m.dur) {
    const e = row.querySelector('.sr-dur');
    if (e) {
      if (m.dur) e.outerHTML = m.dur;
      else e.remove();
    } else if (m.dur) {
      const anchor = row.querySelector('.sr-err');
      if (anchor) anchor.insertAdjacentHTML('beforebegin', m.dur);
      else row.insertAdjacentHTML('beforeend', m.dur);
    }
  }
  if (old.tip !== m.tip) {
    const e = row.querySelector('.sr-err');
    // 用属性赋值而不是 setAttribute：setAttribute 不解 HTML 实体，
    // 错误消息里的 & / < 会被原样显示成 "&amp;"（首屏渲染走 innerHTML，会正确解码）。
    if (e) e.title = m.tip || '';
  }
  const ob = row.querySelector('.sr-regen');
  if (m.regen) {
    if (!ob) {
      const btn = document.createElement('button');
      btn.className = 'btn btn-secondary btn-sm sr-regen';
      btn.style.cssText = 'padding:0 6px;font-size:11px;';
      btn.textContent = '↻ 重出';
      btn.setAttribute('onclick', stepRegenOnclick(m.regen));
      row.appendChild(btn);
    } else {
      const want = stepRegenOnclick(m.regen);
      if (ob.getAttribute('onclick') !== want) ob.setAttribute('onclick', want);
    }
  } else if (ob) {
    ob.remove();
  }
}
function patchDetailSteps(steps) {
  const box = document.getElementById('detailStepsBox');
  if (!box) return;
  if (box !== _detailStepsBoxRef) { _detailStepsBoxRef = box; _detailStepModels = null; }
  steps = steps || [];
  const models = steps.map(stepRowModel);
  if (_detailStepModels === null
      || models.length < _detailStepModels.length
      || (models.length === 0) !== (_detailStepModels.length === 0)) {
    box.innerHTML = models.length
      ? models.map(stepRowHtml).join('')
      : '<div class="step-empty" style="color:var(--text2);">暂无步骤记录</div>';
    _detailStepModels = models.slice();
    return;
  }
  // 逐行定点改：不销毁任何已有节点（保留 hover title、文本选中和动画状态）
  for (let i = 0; i < _detailStepModels.length && i < models.length; i++) {
    _patchStepRow(box.children[i], _detailStepModels[i], models[i]);
  }
  // 新步骤只在末尾追加
  for (let i = _detailStepModels.length; i < models.length; i++) {
    box.insertAdjacentHTML('beforeend', stepRowHtml(models[i]));
  }
  _detailStepModels = models.slice();
}

// 实时刷新详情弹窗：全程静默增量。内容没变就一个 DOM 节点都不碰，
// 不闪、不丢滚动位置 / hover 的 title / 文本选中，也不打断弹窗里的按钮点击。
let _detailStatusHtml = null, _detailTreeHtml = null, _detailCountCache = null;
// 产出链接区的 ready 状态缓存。ready 由后端按磁盘 stat 实时算，会随任务推进从
// false 翻成 true；以前这两个区块只在 showJobDetail 首帧渲染一次，于是出现
// 「步骤列表已显示 ✓报告: staging-report.html，旁边按钮却还写着（未生成）」的自相矛盾。
let _detailStgInlineHtml = null, _detailOutLinksHtml = null;
// 操作区（停止 / 重启）也走同样的缓存：任务从 running 翻到 cancelled 时，
// 停止按钮要就地消失、重启按钮要就地出现，不能要求用户关弹窗重开。
let _detailStopHtml = null, _detailRestartHtml = null, _detailPlanHtml = null;

// 详情弹窗的停止入口：任务仍在跑（含步骤级假停止）才显示。
// 与列表卡片共用 requestStopJob → 同一个 DELETE 语义，不会出现两处行为不一致。
function detailStopHtml(job) {
  if (!job) return '';
  const live = job.status === 'running' || jobHasLiveStep(job);
  if (!live) return '';
  const fake = job.status !== 'running' && jobHasLiveStep(job);
  const label = fake ? '⏹ 强制停止' : '⏹ 停止本任务';
  const tip = fake
    ? '任务已标记取消但后台步骤仍在跑，点此强制终止'
    : '立即终止当前步骤；已完成产物保留，之后可「重启续跑」从断点接着跑';
  return `<div style="margin:0 0 12px;display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
    <button class="btn btn-danger btn-sm" data-fake="${fake ? '1' : '0'}" title="${esc(tip)}" onclick="stopJobFromDetail('${job.id}', this)">${label}</button>
    <span style="color:var(--text2);font-size:11px;">${esc(tip)}</span>
  </div>`;
}

// 终态才给「🔄 重启续跑」。原来只在 showJobDetail 首帧渲染，弹窗里点了停止
// 之后不会出现重启入口；抽成纯函数后由 refreshDetail 定点更新。
function detailRestartHtml(job) {
  if (!job || (job.status !== 'error' && job.status !== 'cancelled')) return '';
  const plan = job.stage_plan || [];
  const scope = (job.run_kind === 'stage' && plan.length)
    ? `这是分步子任务：重启只重跑「${plan.map(s => STAGE_LABEL[s] || s).join('、')}」，其余阶段沿用目录已有产物。`
    : '任务失败/已取消，可从断点重启续跑：全流水线 ①~⑪，已完成阶段会自动跳过。';
  return `<div style="margin-top:12px;padding:12px;background:rgba(80,170,255,.1);border-radius:6px;">
    <div style="font-size:13px;color:var(--text2);margin-bottom:8px;">${esc(scope)}</div>
    <button class="btn btn-primary btn-sm" onclick="restartJob('${job.id}', this)">🔄 重启续跑</button>
  </div>`;
}

// ⑨ 段数漂移闸门的出口。闸门本身是对的（⑦ 重切把 75 段切成 92 段，多出的 17 段
// 没人审过就不该花钱），但原来只留在步骤里报错、没有任何按钮能把新段数重新确认一遍，
// 用户只能改集数重切，等于把 ⑦ 的成果白扔。这里读闸门写进步骤的 plan_gate 结构。
function detailPlanSlotHtml(job) {
  if (!job || !Array.isArray(job.steps)) return '';
  // 已确认过的（acked_at）不再提示：真实场景里 ⑨ 重跑后旧 error 步骤仍留在列表里，
  // 提示条不摘掉的话用户会以为「确认没生效」，反复确认同一个数字。
  const g = job.steps.find((s) => s && s.plan_gate && !s.plan_gate.acked_at &&
    (s.status === 'error' || s.status === 'fail' || s.status === 'timeout'));
  if (!g) return '';
  const want = Number(g.plan_gate.want) || 0;
  const actual = Number(g.plan_gate.actual) || 0;
  if (!actual || actual <= want) return '';
  return `<div style="margin-bottom:16px;padding:10px;background:rgba(255,196,0,.12);border:1px solid rgba(255,196,0,.35);border-radius:6px;font-size:13px;color:var(--warn,#e6a700);">
    <b>⑨ 段数超出确认：</b>清单确认的是 ${want} 段，分镜现在 ${actual} 段（多出 ${actual - want} 段），本次一段都没有提交。
    <div style="margin-top:8px;display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
      <button class="btn btn-warning btn-sm" onclick="confirmPlanSegments('${job.id}', this)">按 ${actual} 段确认</button>
      <span style="font-size:11px;color:var(--text2);">确认后回六步向导点 ▶ ⑨，或用「➕ 只补缺失视频」继续</span>
    </div>
  </div>`;
}

async function confirmPlanSegments(jid, btn) {
  const old = btn ? btn.textContent : '';
  if (btn) { btn.disabled = true; btn.textContent = '确认中…'; }
  try {
    const res = await fetch(API + '/api/job/' + jid + '/confirm-plan', { method: 'POST' });
    const d = await res.json();
    if (!res.ok || d.error) throw new Error(d.error || ('HTTP ' + res.status));
    toast(d.msg || '已确认');
    showJobDetail(jid);          // 重开详情：闸门提示消失，状态回到最新
  } catch (e) {
    if (btn) { btn.disabled = false; btn.textContent = old || '重试确认'; }
    toast('确认失败：' + e.message, 'error');
  }
}

// 站位报告入口只在「本阶段/历史步骤真的产出过」时该可点。文件在跑完后才出现，
// 所以要能被 refreshDetail 反复重算，不能固化在首帧 HTML 里。
function detailStgInlineHtml(job) {
  if (!job || !job.output) return '';
  return outputLink(job.output, '/staging/staging-report.html',
    '🗺 站位报告（可拖拽调整）', 'btn btn-secondary btn-sm', job.staging_report_ready);
}
// 底部三个产出入口（报告 / 分镜报告 / 站位报告）+ 合集视频。
// 合集那行用 `!== false` 语义（老服务不下发字段时保持可点），单独包一层才能整体重算。
function detailOutLinksHtml(job) {
  if (!job || !job.output) return '';
  // ⑦ 分镜看板：board.html 是「逐镜时间码 + 首帧/运动双段提示词 + 一键复制」的离线页，
  // 一直只在 run 目录里躺着，界面没入口。三种态分开给：
  //   有 html         → 直接开（新标签）
  //   只有 board.json → 「生成看板」按钮就地补渲（老 run 没有 html）
  //   连 json 都没有  → 说明 ⑦ 没跑过，禁用并说明原因
  let board;
  if (job.board_ready) {
    board = outputLink(job.output, '/storyboard/board.html', '🖼 分镜看板', 'btn btn-secondary btn-sm', true);
  } else if (job.board_json_ready) {
    board = `<button class="btn btn-secondary btn-sm" title="看板页还没渲染过，点这里用现有 board.json 就地生成（不重切分镜）"
      onclick="renderBoardFor('${job.id}', this)">🖼 生成分镜看板</button>`;
  } else {
    board = `<span class="btn btn-secondary btn-sm" style="opacity:.5;cursor:not-allowed;"
      title="⑦ 分镜还没跑过，没有 board.json 可渲染">🖼 分镜看板（未生成）</span>`;
  }
  // 🎞 动态预览（Animatic）：用 ⑧ 已出的逐镜首帧按分镜秒数拼成的无声预览片。
  // ⑨ 一开烧就是百来段、几十上百元额度，「这 90 秒节奏对不对」得先能低成本看一遍。
  // 三态同看板：有 index.html 直接开 / 只有 board.json 现生成 / 都没有则说明未跑⑦。
  let anim;
  if (job.animatic_ready) {
    anim = outputLink(job.output, '/animatic/index.html', '🎞 动态预览', 'btn btn-secondary btn-sm', true);
  } else if (job.board_json_ready) {
    anim = `<button class="btn btn-secondary btn-sm" title="用现有首帧按分镜秒数拼成预览片，~10 集约 1 分钟，零模型调用"
      onclick="makeAnimaticFor('${job.id}', this)">🎞 生成动态预览</button>`;
  } else {
    anim = `<span class="btn btn-secondary btn-sm" style="opacity:.5;cursor:not-allowed;"
      title="需要有分镜（board.json）和 ⑧ 首帧才能拼预览片">🎞 动态预览（未生成）</span>`;
  }
  // 📤 投稿包：成片 + 封面 + 逐集标题/简介/标签 + 平台规格核对，一集一个文件。
  // 重点不是「打包」而是「核对」：本管线出 16:9 横屏，漫剧平台要 9:16 竖屏，
  // 这个硬伤必须在点上传之前看得见。没有成片就没得打，禁用并说明。
  let sub;
  if (job.submission_ready) {
    sub = outputLink(job.output, '/submission/index.html', '📤 投稿包', 'btn btn-secondary btn-sm', true);
  } else if (job.delivery_ready) {
    sub = `<button class="btn btn-secondary btn-sm" title="把成片打包 + 生成封面/标题/简介/标签，并核对平台规格（几秒，零模型调用）"
      onclick="makeSubmissionFor('${job.id}', this)">📤 生成投稿包</button>`;
  } else {
    sub = `<span class="btn btn-secondary btn-sm" style="opacity:.5;cursor:not-allowed;"
      title="需要 ⑫ 成片（final/E##_final.mp4）才能打投稿包">📤 投稿包（未成片）</span>`;
  }
  const main = `<div style="margin-top:16px;display:flex;gap:8px;flex-wrap:wrap;">${
    outputLink(job.output, '/report.html', '📄 打开报告', 'btn btn-primary btn-sm', job.report_ready)}${
    outputLink(job.output, '/storyboard/storyboard-report.html', '🎬 分镜报告', 'btn btn-secondary btn-sm', job.storyboard_report_ready)}${
    outputLink(job.output, '/staging/staging-report.html', '🗺 站位报告', 'btn btn-secondary btn-sm', job.staging_report_ready)}${
    board}${anim}${sub}</div>`;
  const eps = job.episodes_ready !== false
    ? `<div style="margin-top:8px;">${outputLink(job.output, '/frames/episodes.html', '🎬 打开合集视频', 'btn btn-secondary btn-sm', job.episodes_ready)}</div>`
    : '';
  // 交付页是「给合作方/自己验收」的最终入口：分集播放 + 规格核验 + 逐段下载。
  // 之前它只落在 run 目录里，界面上没有任何入口，等于做了没人找得到。
  const delivery = job.delivery_ready !== false
    ? `<div style="margin-top:8px;">${outputLink(job.output, '/delivery.html', '📦 打开交付页', 'btn btn-primary btn-sm', job.delivery_ready)}</div>`
    : '';
  return main + eps + delivery;
}
function refreshDetail(job) {
  const box = document.getElementById('detailStepsBox');
  if (box && box !== _detailStepsBoxRef) { _detailStatusHtml = null; _detailTreeHtml = null; _detailCountCache = null; _detailStgInlineHtml = null; _detailOutLinksHtml = null; _detailStopHtml = null; _detailRestartHtml = null; _detailPlanHtml = null; }
  // 仅当「当前打开的详情恰好是向导正在盯的阶段任务、且其看板定时器 _wizWatch 还在跑」
  // 时才冻结本函数对步骤列表的刷新——此时由 _wizWatch 独占实时刷新，避免页面级轮询
  // 用旧步骤覆盖它。注意：必须是 _detailJid === _wizStageJob 的精确匹配，不能用全局
  // _wizStageJob 是否为真来一刀切——否则只要任意向导阶段在跑（或残留），打开其它任何
  // 任务的详情都会步骤冻结（表现为「网关在跑、弹窗看不到进度」）。
  const _liveStage = (typeof _wizStageJob !== 'undefined' && _wizStageJob === _detailJid
                      && typeof _wizTimer !== 'undefined' && _wizTimer)
                     && document.getElementById('jobDetailModal');
  if (!_liveStage) {
    patchDetailSteps(job.steps);
    const cnt = document.getElementById('detailStepsCount');
    const n = (job.steps?.length || 0);
    if (cnt && _detailCountCache !== n) { cnt.textContent = n; _detailCountCache = n; }
  }
  const st = document.getElementById('detailStatusBox');
  // 状态框只放静态信息：⑩ 进度条有 elapsed 秒数，每轮都在变，
  // 混在状态框里会让整个框每 2s 被 innerHTML 重建 → 弹窗内容整块位移/闪烁。
  // 进度条单独放 detailQcSlot，用 patchQcProgress 定点改文本与宽度。
  const statusHtml = `
      <div><span style="color:var(--text2)">状态：</span>${job.status === 'done' ? '✓ 完成' : job.status === 'running' ? '⟳ 运行中' : job.status === 'cancelled' ? '⏹ 已取消' : '✗ 失败'}</div>
      <div><span style="color:var(--text2)">开始时间：</span>${job.started_at}</div>
      <div><span style="color:var(--text2)">结束时间：</span>${job.finished_at || '—'}</div>
      <div><span style="color:var(--text2)">产出目录：</span>${job.output || '—'}</div>`;
  if (st && statusHtml !== _detailStatusHtml) { st.innerHTML = statusHtml; _detailStatusHtml = statusHtml; }
  patchQcProgress('detailQcSlot', _qcSourceJob(job), false);
  const tree = document.getElementById('detailTreeBox');
  const treeHtml = jobTreeBlock(job);
  if (tree && treeHtml !== _detailTreeHtml) { tree.innerHTML = treeHtml; _detailTreeHtml = treeHtml; }
  // 产出链接的可用性跟着磁盘实况走：任务跑完报告落地后，按钮要从「（未生成）」变成可点。
  const stgIn = document.getElementById('detailStgInline');
  if (stgIn) {
    const h = detailStgInlineHtml(job);
    if (h !== _detailStgInlineHtml) { stgIn.innerHTML = h; _detailStgInlineHtml = h; }
  }
  const outLk = document.getElementById('detailOutLinks');
  if (outLk) {
    const h = detailOutLinksHtml(job);
    if (h !== _detailOutLinksHtml) { outLk.innerHTML = h; _detailOutLinksHtml = h; }
  }
  // 停止 / 重启入口随状态就地切换：只在 HTML 真的变了时才写，避免每 2s 重建按钮
  // （重建会打断正在按下的点击、丢掉 title 和焦点）。
  const stopSlot = document.getElementById('detailStopSlot');
  if (stopSlot) {
    const h = detailStopHtml(job);
    if (h !== _detailStopHtml) { stopSlot.innerHTML = h; _detailStopHtml = h; }
  }
  const restartSlot = document.getElementById('detailRestartSlot');
  if (restartSlot) {
    const h = detailRestartHtml(job);
    if (h !== _detailRestartHtml) { restartSlot.innerHTML = h; _detailRestartHtml = h; }
  }
  // ⑨ 段数闸门：弹窗开着的时候也可能刚被拦下，所以要跟着轮询重算，不能只在首帧渲染。
  const planSlot = document.getElementById('detailPlanSlot');
  if (planSlot) {
    const h = detailPlanSlotHtml(job);
    if (h !== _detailPlanHtml) { planSlot.innerHTML = h; _detailPlanHtml = h; }
  }
}

// P0-3 usage 记账面板：展示本 run 累计的 token / 调用次数（终态写入 job.usage）。
// 没有 usage（老任务 / 上游未返回 token / 仍在运行）时整块不渲染，零视觉噪音。
function usageBlock(job) {
  const u = job && job.usage;
  if (!u || typeof u !== 'object' || (!u.calls && !u.total_tokens)) return '';
  const fmt = n => Number(n || 0).toLocaleString('zh-CN');
  const kindLabel = { llm: '文本/LLM', image: '图片', video: '视频' };
  const rows = Object.keys(u.by_kind || {}).map(k => {
    const v = u.by_kind[k] || {};
    return `<div style="display:flex;justify-content:space-between;gap:12px;">
      <span>${esc(kindLabel[k] || k)}</span>
      <span style="color:var(--text1);">${fmt(v.calls)} 次 · ${fmt(v.total_tokens)} tok</span></div>`;
  }).join('');
  const models = Object.keys(u.by_model || {});
  const modelLine = models.length
    ? `<div style="margin-top:6px;color:var(--text2);font-size:11px;">模型：${models.map(esc).join('、')}</div>`
    : '';
  return `<div style="margin-bottom:16px;padding:10px 12px;background:var(--surface2);border:1px solid var(--border);border-radius:6px;font-size:12px;line-height:1.8;">
    <div style="color:var(--text1);font-weight:600;margin-bottom:4px;">💰 本次用量 <span style="color:var(--text2);font-weight:400;font-size:11px;">（${fmt(u.calls)} 次调用 · 共 ${fmt(u.total_tokens)} tokens）</span></div>
    ${rows}
    <div style="display:flex;justify-content:space-between;gap:12px;border-top:1px solid var(--border);margin-top:4px;padding-top:4px;">
      <span style="color:var(--text2)">输入 / 输出</span>
      <span style="color:var(--text1);">${fmt(u.prompt_tokens)} / ${fmt(u.completion_tokens)} tok</span></div>
    ${modelLine}
  </div>`;
}

// P71 上游健康表：出图与对话两个熔断器并成一张表。
// 以前这两件事各记各的账，排障时只能翻两处日志拼时间线。这里只显示「域 · 上游 · 计数 · 已拦」，
// 不显示路径、不显示 key —— 这份数据会落盘进产出目录，也可能贴给外部看。
function upstreamHealthHtml(up) {
  if (!up || typeof up !== 'object') return '';
  const scopes = Array.isArray(up.scopes) ? up.scopes : [];
  const src = up.source === 'live' ? '实时' : '本次运行落盘';
  const opened = Number(up.opened_total || 0);
  const skipped = Number(up.skipped_total || 0);
  const buckets = Number(up.buckets_total || 0);
  const head = `<div style="color:var(--text1);font-weight:600;margin-bottom:4px;">🧯 上游健康
      <span style="color:var(--text2);font-weight:400;font-size:11px;">（${src} ·
      ${buckets} 个指纹在计 · 开闸 ${opened} 处 · 累计拦下 ${skipped} 次）</span></div>`;
  if (!scopes.length) {
    return `<div style="margin-bottom:16px;padding:10px 12px;background:var(--surface2);border:1px solid var(--border);border-radius:6px;font-size:12px;line-height:1.8;">
      ${head}<div style="color:var(--text2);font-size:11px;">本次没有登记任何上游域（未触发出图/对话熔断器）。</div></div>`;
  }
  const row = (d, it) => {
    const on = !!it.opened;
    const color = on ? 'var(--danger,#e2686a)' : 'var(--text1)';
    const tag = on
      ? `<span style="color:var(--danger,#e2686a);font-weight:600;">已开闸</span>`
      : `<span style="color:var(--text2);">在计</span>`;
    // P72：子进程上报的行要能一眼分辨 —— 它不是在父进程里算出来的，
    // 而是 ⑨ 每段一个进程撞出来的账，pid 数就是"几个进程都撞了"。
    const child = it.from === 'child'
      ? `<span style="margin-left:6px;padding:0 4px;border-radius:3px;background:rgba(106,168,224,.16);color:var(--accent2,#6aa8e0);font-size:10px;">子进程${it.pids ? ' ×' + it.pids : ''}</span>`
      : '';
    return `<tr>
      <td style="color:var(--text2);padding:2px 8px 2px 0;white-space:nowrap;">${esc(d.scope || '')}</td>
      <td style="color:${color};padding:2px 8px 2px 0;word-break:break-all;">${esc(it.fp || '—')}${child}</td>
      <td style="color:var(--text2);padding:2px 8px 2px 0;white-space:nowrap;text-align:right;">${Number(it.count || 0)}</td>
      <td style="color:var(--text2);padding:2px 0;white-space:nowrap;text-align:right;">${Number(it.skipped || 0)}</td>
      <td style="padding:2px 0 2px 8px;white-space:nowrap;">${tag}</td></tr>`;
  };
  const rows = [];
  scopes.forEach(d => {
    const items = Array.isArray(d.items) ? d.items : [];
    if (!items.length) {
      const off = d.enabled === false;
      rows.push(`<tr><td style="color:var(--text2);padding:2px 8px 2px 0;white-space:nowrap;">${esc(d.scope || '')}</td>
        <td style="color:var(--text2);padding:2px 8px 2px 0;">${off ? '已关闭（配置）' : '无记录'}</td>
        <td style="color:var(--text2);padding:2px 8px 2px 0;text-align:right;">0</td>
        <td style="color:var(--text2);padding:2px 0;text-align:right;">0</td>
        <td style="padding:2px 0 2px 8px;color:var(--text2);">—</td></tr>`);
      return;
    }
    items.forEach(it => rows.push(row(d, it)));
  });
  const note = opened
    ? `<div style="margin-top:6px;font-size:11px;color:var(--text2);">开闸后同一「类型 · 主机」不再发起请求，其余上游照跑。窗口过期会放一次探针；要立刻重试，需重跑该步或改配置。</div>`
    : `<div style="margin-top:6px;font-size:11px;color:var(--text2);">没有上游被关闸：计数器只记录同因失败的次数，达到阈值才会开闸。</div>`;
  return `<div style="margin-bottom:16px;padding:10px 12px;background:var(--surface2);border:1px solid var(--border);border-radius:6px;font-size:12px;line-height:1.8;">
    ${head}
    <table style="width:100%;border-collapse:collapse;font-size:11px;">
      <thead><tr>
        <th style="text-align:left;color:var(--text2);font-weight:400;padding:0 8px 2px 0;">域</th>
        <th style="text-align:left;color:var(--text2);font-weight:400;padding:0 8px 2px 0;">上游指纹</th>
        <th style="text-align:right;color:var(--text2);font-weight:400;padding:0 8px 2px 0;">同因</th>
        <th style="text-align:right;color:var(--text2);font-weight:400;padding:0 0 2px 0;">已拦</th>
        <th style="text-align:left;color:var(--text2);font-weight:400;padding:0 0 2px 8px;">状态</th>
      </tr></thead>
      <tbody>${rows.join('')}</tbody>
    </table>${note}</div>`;
}

// 详情弹窗里的「主任务 / 子任务」层级说明。// 两条任务详情看起来一模一样，是因为报告/合集是产出目录级共享文件；
// 这里显式画出父子关系，并说明共享语义，避免被误认为重复脏数据。
function jobTreeBlock(job) {
  if (!job) return '';
  const isMain = !job.parent_id && job.run_kind !== 'stage' && job.run_kind !== 'restart';
  const shared = `<div style="margin-top:8px;color:var(--text2);font-size:11px;line-height:1.7;">📄 报告 / 🎬 合集是「产出目录」级别的共享产物：主任务与它下面所有子任务打开的是同一份文件，所以不同任务的详情里产出目录、报告链接和内容一致是正常的。<br>详情里的「步骤」只记录<b>当前这一条任务本次执行</b>（重启会清空重写）；下方六步向导圆点才是同一 run 目录下所有任务合并后的完成度。</div>`;
  const box = inner => `<div style="margin-bottom:16px;padding:10px 12px;border:1px solid var(--border);border-radius:6px;background:var(--surface2);font-size:12px;line-height:1.8;">${inner}${shared}</div>`;
  const jump = (id, text) => `<span onclick="showJobDetail('${id}')" style="color:var(--accent2);cursor:pointer;text-decoration:underline;">${text}</span>`;
  // children 是后端递归收集的整棵子树，depth 从 1 起；按层级缩进，多个子任务/孙任务都能看见
  const kidLine = (c) => {
    const depth = Math.min(Number(c.depth) || 1, 6);
    const plan = stagePlanLabel(c);
    return `<div style="margin-left:${(depth - 1) * 16}px;white-space:nowrap;">${depth > 1 ? '└ ' : '· '}${jump(c.id, c.id)} · ${c.run_kind === 'stage' ? '分步' : '续跑'}${plan ? ' · ' + esc(plan) : ''} · <span style="color:var(--text2);">${esc(c.status || '')}</span></div>`;
  };
  const kids = job.children || [];
  const treeList = kids.length
    ? `<div style="margin-top:6px;">子任务（${kids.length} 条，共用本目录，按层级缩进）：${kids.map(kidLine).join('')}</div>`
    : `<div style="margin-top:6px;color:var(--text2);">暂无分步 / 续跑子任务。</div>`;
  if (isMain) {
    return box(`<span class="job-badge main">主任务</span>该产出目录的主记录（完整流水线 ①~⑪）。${treeList}`);
  }
  const p = job.parent;
  const parentLine = p
    ? `<div style="margin-top:6px;">父任务：${jump(p.id, p.id)} · ${p.started_at || '—'}</div>`
    : `<div style="margin-top:6px;color:var(--warn,#e6a700);">父任务记录已删除，本任务暂按独立任务显示。</div>`;
  const sib = job.sibling_count
    ? `<div style="margin-top:6px;color:var(--text2);">同层还有 ${job.sibling_count} 条子任务挂在同一父任务下，点父任务详情可看整棵子树。</div>`
    : '';
  const ownLine = kids.length
    ? `<div style="margin-top:6px;">本任务下挂的后续任务（${kids.length} 条）：${kids.map(kidLine).join('')}</div>`
    : '';
  const plan = stagePlanLabel(job);
  return box(`<span class="job-badge sub">↳ ${runKindLabel(job)}</span>${plan ? '本次只跑：' + esc(plan) : '沿用既有产出目录从断点续跑'}。${parentLine}${sib}${ownLine}`);
}

// 兜底守护开关：开启后任务失败/取消会由 webapp 看门狗自动重启续跑（不开启则不会自动动任务）
async function toggleFallback(jid, enabled) {
  try {
    const res = await fetch(API + '/api/job/' + jid + '/fallback', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled }),
    });
    const d = await res.json();
    if (!res.ok) throw new Error(d.error || '失败');
    toast(enabled ? '已开启兜底守护：该任务失败后将自动续跑' : '已关闭兜底守护');
    refreshJobs();
    if (_detailJid === jid) showJobDetail(jid);
  } catch (e) { toast('操作失败: ' + e.message, 'error'); }
}

// ── 停止运行中的任务 ───────────────────────────────────
// 「是否还在跑」的统一判据：status=running，或 status 已被写成 cancelled
// 但步骤里还有 running（⑨ 视频循环没退干净的假停止，允许再 DELETE 一次强制停）。
function jobHasLiveStep(job) {
  return !!job && (job.steps || []).some(s => s && s.status === 'running');
}

// 停止的实际请求：先 GET 再 DELETE。DELETE 对「已结束」任务的语义是**删除记录**，
// 弹窗常开、列表 2s 才刷一次，用户点停止时任务可能刚好跑完 —— 不先查状态就会
// 把一条成功记录直接删掉。返回 true 表示确实发出了停止请求。
async function requestStopJob(jid, btn, label) {
  const orig = label || '⏹ 停止本任务';
  if (btn) { btn.disabled = true; btn.textContent = '⏹ 停止中...'; }
  try {
    const r = await fetch(API + '/api/job/' + jid);
    const j = await r.json();
    if (!r.ok || j.error) throw new Error(j.error || '查询任务状态失败');
    if (j.status !== 'running' && !jobHasLiveStep(j)) {
      toast('任务已结束，无需停止');
      if (btn) btn.style.display = 'none';
      return false;
    }
    const res = await fetch(API + '/api/job/' + jid, { method: 'DELETE' });
    const d = await res.json();
    if (!res.ok) throw new Error(d.error || '停止失败');
    toast(d.action === 'cancelled'
      ? '已请求停止：正在终止当前步骤，已完成产物保留，可「重启续跑」接着跑'
      : '操作成功', 'ok');
    if (btn) btn.style.display = 'none';   // 轮询随后会把按钮区整体换成「重启续跑」
    return true;
  } catch (e) {
    toast('停止失败: ' + e.message, 'error');
    if (btn) { btn.disabled = false; btn.textContent = orig; }
    return false;
  }
}

// 任务列表卡片上的「⏹ 停止」（签名保持不变，供 index.html 内联 onclick 调用）
async function stopJob(jid) {
  if (!confirm('确定要停止任务 ' + jid + ' 吗？')) return;
  if (await requestStopJob(jid, null)) refreshJobs();
}

// 详情弹窗里的「⏹ 停止本任务」：与列表走同一个后端 DELETE，不必关弹窗回列表找按钮。
async function stopJobFromDetail(jid, btn) {
  const fake = btn && btn.dataset && btn.dataset.fake === '1';
  const msg = fake
    ? `任务 ${jid} 标记为已取消，但后台仍有步骤在跑。确定强制停止吗？`
    : `确定要停止任务 ${jid} 吗？\n当前步骤会被立即终止，已完成产物保留；稍后可在详情里「🔄 重启续跑」从断点接着跑。`;
  if (!confirm(msg)) return;
  await requestStopJob(jid, btn, fake ? '⏹ 强制停止' : '⏹ 停止本任务');
  refreshJobs();
}

// ── 停止「🚀 开始制作」主流程任务（进度卡上的 ⏹ 按钮）─────────────
async function stopMainJob(btn) {
  if (!currentJobId) return;
  if (!confirm('确定要停止当前制作任务吗？\n已完成的产物会保留，之后可在任务列表「🔄 重启」从断点续跑。')) return;
  if (btn) { btn.disabled = true; btn.textContent = '⏹ 停止中...'; }
  try {
    // 先查状态：DELETE 对「已结束」的任务语义是删除记录；任务若恰好刚跑完，别误删。
    // 但「status=cancelled 且仍有 running 步骤」是假停止（后台子进程没退干净），
    // 允许再发一次 DELETE 强制停止；后端对 worker 仍活着的任务也一律走取消而非删除。
    const r = await fetch(API + '/api/job/' + currentJobId);
    const j = await r.json();
    const _stillRunning = (j.steps || []).some(s => s.status === 'running');
    if (j.status !== 'running' && !_stillRunning) {
      toast('任务已结束，无需停止');
      if (btn) btn.style.display = 'none';
      return;
    }
    const res = await fetch(API + '/api/job/' + currentJobId, { method: 'DELETE' });
    const d = await res.json();
    if (!res.ok) throw new Error(d.error || '停止失败');
    toast('已请求停止：正在终止当前步骤，稍候状态会变为「已取消」');
    // 轮询（pollJob）会在状态翻成 cancelled 后自动收尾按钮与提示
  } catch (e) {
    toast('停止失败: ' + e.message, 'error');
    if (btn) { btn.disabled = false; btn.textContent = '⏹ 停止任务'; }
  }
}

// ── 重启续跑（error/cancelled 任务）─────────────────────────
// 重启的是「这一条任务记录本身」：不新建子任务、不改父子关系、steps 清空重写，
// 复用该任务的 output_dir 与 config（含 stage_plan）；已完成阶段按 resume 跳过。
// 范围按 run_kind 区分：分步子任务只重跑它点名的阶段，主任务 / 续跑是全量 ①~⑪ 断点续跑。
async function restartJob(jid, btn, opts = {}) {
  const _origBtn = btn ? btn.textContent : '';
  let info = {};
  try {
    const r = await fetch(API + '/api/job/' + jid);
    info = await r.json();
  } catch (_) { /* 详情拿不到就退回通用文案，不阻断重启 */ }
  const plan = info.stage_plan || [];
  const isStage = info.run_kind === 'stage' && plan.length > 0;
  const planMissing = info.run_kind === 'stage' && !plan.length;
  const planText = plan.map(s => STAGE_LABEL[s] || s).join('、');
  const scopeText = isStage
    ? `分步子任务：只重跑「${planText}」，其余阶段沿用目录已有产物。`
    : planMissing
      ? '分步子任务（旧版本把阶段计划弄丢了）：只能按全流水线 ①~⑪ 从断点续跑；想只跑某阶段请用六步向导 ▶。'
      : '主任务 / 续跑任务：全流水线 ①~⑪ 从断点续跑，已完成阶段自动跳过。';
  if (!confirm(`确定要重启任务 ${jid} 吗？\n${scopeText}\n注意：重启的是这条任务记录本身（不新建子任务），与同目录其它任务共用同一份产出文件。`)) return;
  if (btn) { btn.disabled = true; const o = btn.textContent; btn.textContent = '⟳ 重启中...'; }
  try {
    const res = await fetch(API + '/api/job/' + jid + '/restart', { method: 'POST' });
    const d = await res.json();
    if (!res.ok) throw new Error(d.error || '重启失败');
    if (d.plan_missing) {
      toast('⚠ 这条旧分步任务的阶段计划已丢失，本次按全量 ①~⑪ 续跑；想只跑某阶段请用六步向导 ▶', 'error');
    } else {
      toast(d.scope === 'stage' ? `已重启分步任务：只重跑「${planText}」` : '已重启：全流水线 ①~⑪ 从断点续跑', 'ok');
    }
    if (btn) { btn.disabled = false; btn.textContent = _origBtn || '🔄 重启'; }
    refreshJobs();
    // 重启成功后默认立刻打开详情弹窗：steps 会被清空重写，只有详情里能看到实时步骤流，
    // 光看列表卡片（只有「运行中...」）会误以为没在跑。六步向导有自己的进度面板，
    // 传 autoDetail:false 让弹窗别盖住向导。
    if (opts.autoDetail !== false) {
      showJobDetail(jid);
      toast('已打开任务详情，可实时查看每一步的执行进度', 'ok');
    } else if (_detailModal && !_detailModal.hasAttribute('data-closed')) {
      showJobDetail(jid);
    }
  } catch (e) {
    toast('重启失败: ' + e.message, 'error');
    if (btn) { btn.disabled = false; btn.textContent = _origBtn || '🔄 重启'; }
  }
}

// ── 查看任务详情（模态框）──────────────────────────────
let _detailModal = null;

// ⑩ 进度条数据源（详情弹窗）：分步模式下 ⑩ 跑在独立子任务里，进度写在子任务
// 的 job.progress；详情停在父任务视角时父任务自己没有进度（且往往已 done）。
// _wizWatch 每 2s 轮询那个正在跑的阶段子任务，顺手把它的结构化进度存到这里；
// refreshDetail 画进度条时若当前任务自己没有进度，就借用它。
// 只对 detailQcSlot 的唯一写入方 refreshDetail 生效，避免两个写入方抢写导致闪烁。
let _activeQcProgress = null;
function setActiveQcProgress(p) {
  _activeQcProgress = (p && Number(p.total) > 0) ? p : null;
}
function _qcSourceJob(job) {
  if (!job) return job;
  const own = (job.progress && Number(job.progress.total) > 0) ? job.progress : null;
  if (own) return job;                                   // 子任务自身详情：用自己的进度
  return _activeQcProgress ? Object.assign({}, job, { active_progress: _activeQcProgress }) : job;
}

// 详情轮询拿到的是「当前详情任务」的数据，但分步模式下 ⑩ 进度写在正在跑的子任务上。
// 若当前任务自己没有进度、且名下有 running 子任务，就查子任务详情把它的进度取来缓存，
// 供 refreshDetail 画进度条。这样从任务列表点开父任务详情（哪怕刷新过页面、没有向导
// watcher）也能看到进度条。找不到任何活跃进度时清空缓存，避免残留假进度。
// 注意：只有本函数写 _activeQcProgress，是唯一数据源，不与其它定时器抢写。
async function resolveActiveQcProgress(job) {
  if (!job) { setActiveQcProgress(null); return; }
  if (job.progress && Number(job.progress.total) > 0) { setActiveQcProgress(null); return; }
  const runningKids = (job.children || []).filter(c => c.status === 'running');
  for (const c of runningKids) {
    try {
      const r = await fetch(API + '/api/job/' + encodeURIComponent(c.id));
      const cj = await r.json();
      if (cj && !cj.error && cj.status === 'running' && cj.progress && Number(cj.progress.total) > 0) {
        setActiveQcProgress(cj.progress);
        return;
      }
    } catch (_) { /* 单个子任务查询失败不阻断，继续找下一个 */ }
  }
  setActiveQcProgress(null);
}

// 详情弹窗专属轮询：与「当前在哪个页签」彻底解耦。浮层是 append 到 body 的全局节点，
// 可从概览「最近任务」、任务列表、向导面板、重启后自动打开等任意入口弹出；旧版把
// 步骤刷新挂在仅 page==='jobs' 才跑的 jobsTimer 上，导致概览页点开就永远不更新，
// 只能关掉重开重新 fetch 一次。现在弹窗自己起定时器，开着就一直刷新，关闭即停。
function startDetailPolling() {
  stopDetailPolling();
  _detailTimer = setInterval(async () => {
    // 浮层已被关掉 / 换任务：立刻停表，不再发请求
    const modal = document.getElementById('jobDetailModal');
    const jid = _detailJid;
    if (!modal || !jid) { stopDetailPolling(); return; }
    if (!pollingAllowed()) return;   // 后台标签不拉详情，切回前台下一轮自动恢复
    try {
      const res = await fetch(API + '/api/job/' + jid);
      const job = await res.json();
      // fetch 期间可能已关弹窗/换了任务，回填前再校验一次，避免旧数据覆盖新弹窗
      if (job.error || !document.getElementById('jobDetailModal') || _detailJid !== jid) return;
      await resolveActiveQcProgress(job);   // ⑩ 跑在子任务上时，取子任务进度供进度条渲染
      refreshDetail(job);   // 内部带 _liveStage 守卫：阶段任务在跑时交 _wizWatch 独占
    } catch (_) { /* 单次轮询失败忽略，下一轮继续；不留僵尸定时器 */ }
  }, 2000);
}
function stopDetailPolling() {
  if (typeof _detailTimer !== 'undefined' && _detailTimer) {
    clearInterval(_detailTimer); _detailTimer = null;
  }
}

// 老 run 只有 board.json 没有 board.html 时，就地补渲看板（不重切分镜、不花模型钱）。
// 渲染完等详情轮询把 board_ready 翻成 true，按钮自动变成可点链接。
async function renderBoardFor(jid, btn) {
  const old = btn ? btn.textContent : '';
  if (btn) { btn.disabled = true; btn.textContent = '⏳ 渲染中…'; }
  try {
    const res = await fetch(API + '/api/job/' + jid + '/render-board', { method: 'POST' });
    const data = await res.json();
    if (!res.ok || data.error) throw new Error(data.error || ('HTTP ' + res.status));
    toast(data.msg || '看板已生成');
    // 立刻拉一次详情刷新弹窗里的按钮态，不等下一轮轮询
    const r2 = await fetch(API + '/api/job/' + jid);
    const job2 = await r2.json();
    if (!job2.error && _detailJid === jid) refreshDetail(job2);
  } catch (e) {
    toast('看板渲染失败：' + e.message, 'error');
    if (btn) { btn.disabled = false; btn.textContent = old || '🖼 生成分镜看板'; }
  }
}

// 已有分镜+首帧时，就地拼一条无声预览片（零模型调用、~10 集 1 分钟）。
// 比看板更重，所以按钮上明说「生成中」并保留原文案用于失败回滚。
async function makeAnimaticFor(jid, btn) {
  const old = btn ? btn.textContent : '';
  if (btn) { btn.disabled = true; btn.textContent = '⏳ 拼接中（约 1 分钟）…'; }
  try {
    const res = await fetch(API + '/api/job/' + jid + '/animatic', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({}),
    });
    const data = await res.json();
    if (!res.ok || data.error) throw new Error(data.error || ('HTTP ' + res.status));
    toast(data.msg || '动态预览已生成');
    const r2 = await fetch(API + '/api/job/' + jid);
    const job2 = await r2.json();
    if (!job2.error && _detailJid === jid) refreshDetail(job2);
  } catch (e) {
    toast('动态预览生成失败：' + e.message, 'error');
    if (btn) { btn.disabled = false; btn.textContent = old || '🎞 生成动态预览'; }
  }
}

// 打投稿包：硬链接成片、裁封面、拼文案、核平台规格，几秒完成。
// 失败时把后端给的规格问题原样弹出来，别让用户以为只是"没成功"。
async function makeSubmissionFor(jid, btn) {
  const old = btn ? btn.textContent : '';
  if (btn) { btn.disabled = true; btn.textContent = '⏳ 打包中…'; }
  try {
    const res = await fetch(API + '/api/job/' + jid + '/submission', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ platform: 'douyin' }),
    });
    const data = await res.json();
    if (!res.ok || data.error) throw new Error(data.error || ('HTTP ' + res.status));
    toast(data.msg || '投稿包已生成');
    const r2 = await fetch(API + '/api/job/' + jid);
    const job2 = await r2.json();
    if (!job2.error && _detailJid === jid) refreshDetail(job2);
  } catch (e) {
    toast('投稿包生成失败：' + e.message, 'error');
    if (btn) { btn.disabled = false; btn.textContent = old || '📤 生成投稿包'; }
  }
}

function closeJobDetail() {  if (_detailModal) { _detailModal.remove(); _detailModal = null; }
  stopDetailPolling();
  _detailJid = null;
  _detailStgInlineHtml = null; _detailOutLinksHtml = null;   // 换任务后重新按新 job 的首帧取值
  _detailStopHtml = null; _detailRestartHtml = null;         // 操作区同样按新任务重算
  setActiveQcProgress(null);   // 关弹窗即清 ⑩ 进度缓存，下次打开不留上个任务的假进度
  // 阶段进度轮询随弹窗一起停（阶段任务本身在后台继续跑，任务列表仍能看到）
  if (typeof _wizTimer !== 'undefined' && _wizTimer) { clearInterval(_wizTimer); _wizTimer = null; }
  if (typeof _wizStageJob !== 'undefined') _wizStageJob = null;
}

// ── 任务实时日志（弹窗 + 自持轮询）──────────────────────────────
// 日志弹窗是全局浮层，计时器必须自持、与页签/jobsTimer 解耦（切页不停）。
// 后端 /api/job/<jid>/log 按字节游标增量返回；这里只追加新片段、自动滚到底。
let _logModal = null;
let _logJid = null;
let _logTimer = null;
let _logOffset = 0;
let _logAtBottom = true;
let _logAutoScroll = true;
let _logStatus = '';
let _logMore = false;        // 上一轮是否还有未读完的日志（大文件分段）

function stopLogPolling() {
  if (_logTimer) { clearTimeout(_logTimer); _logTimer = null; }
}

// 自持单一定时器：每轮 poll 结束后按状态决定下一次间隔。
// 弹窗是本页唯一浮层，计时器不能挂在页签轮询上（切页即停的老坑）。
function scheduleLogPoll(delay) {
  stopLogPolling();
  _logTimer = setTimeout(async () => {
    // 后台标签不拉日志，但保留调度链（不重排就会永久停更）；弹窗关闭由 closeJobLog 清 timer
    if (!pollingAllowed()) { scheduleLogPoll(delay); return; }
    await pollJobLogOnce();
  }, delay);
}

function closeJobLog() {
  stopLogPolling();
  if (_logModal) { _logModal.remove(); _logModal = null; }
  _logJid = null;
  _logOffset = 0;
}

// 手动「刷新」或首次打开：重置游标、清空内容，从头拉全量
async function reloadJobLog() {
  _logOffset = 0;
  const pre = document.getElementById('jobLogBody');
  if (pre) pre.textContent = '';
  await pollJobLogOnce();
}

async function pollJobLogOnce() {
  const jid = _logJid;
  const pre = document.getElementById('jobLogBody');
  if (!jid || !pre || !document.getElementById('jobLogModal') || _logJid !== jid) return;
  try {
    const url = API + '/api/job/' + encodeURIComponent(jid) + '/log?offset=' + _logOffset;
    const res = await fetch(url);
    const d = await res.json();
    // fetch 期间弹窗被关/换了任务：丢弃这次结果，避免污染下一个弹窗
    if (d.error || !document.getElementById('jobLogModal') || _logJid !== jid) return;
    _logStatus = d.status || '';

    if (d.text) {
      pre.appendChild(document.createTextNode(d.text));
      // 单弹窗最多留 ~4000 行，防长任务日志无限膨胀吃内存
      const lines = pre.textContent.split('\n');
      if (lines.length > 4000) pre.textContent = lines.slice(-4000).join('\n');
    }
    if (typeof d.next_offset === 'number') _logOffset = d.next_offset;
    _logMore = !d.eof;   // 大日志分段：eof=false 说明后面还有

    const head = document.getElementById('jobLogHead');
    if (head) {
      const label = { running: '⟳ 运行中', done: '✓ 完成', error: '✗ 失败',
                      cancelled: '⏹ 已取消' }[d.status] || (d.status || '—');
      head.textContent = '任务 ' + jid + ' · ' + label
        + ' · ' + (d.exists ? Math.round(d.size / 1024) + ' KB' : '暂无日志');
    }
    const empty = document.getElementById('jobLogEmpty');
    if (empty) empty.style.display = (d.exists && pre.textContent) ? 'none' : '';
    const tail = document.getElementById('jobLogTail');
    if (tail) tail.style.display = d.status === 'running' ? '' : 'none';

    if (_logAtBottom || _logAutoScroll) {
      const box = document.getElementById('jobLogBox');
      if (box) box.scrollTop = box.scrollHeight;
    }
    // 下一轮：还有分段没读完→立刻续读；还在跑→1.5s；已结束读到 EOF→停表
    if (_logMore) scheduleLogPoll(80);
    else if (d.status === 'running' || !d.status) scheduleLogPoll(1500);
    else stopLogPolling();   // 保留弹窗内容供查看/复制
  } catch (_) {
    // 单次失败：任务可能仍在跑，1.5s 后重试；不留僵尸定时器
    if (document.getElementById('jobLogModal')) scheduleLogPoll(1500);
  }
}

async function showJobLog(jid) {
  closeJobDetail();
  closeJobLog();
  _logJid = jid;
  _logOffset = 0;
  _logAtBottom = true;
  _logAutoScroll = true;
  const overlay = document.createElement('div');
  overlay.id = 'jobLogModal';
  overlay.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,.6);z-index:1000;display:flex;align-items:center;justify-content:center;padding:20px;';
  overlay.innerHTML = `
    <div style="background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);max-width:960px;width:100%;height:76vh;display:flex;flex-direction:column;padding:18px;position:relative;">
      <button onclick="closeJobLog()" style="position:absolute;top:10px;right:12px;background:none;border:none;color:var(--text2);font-size:20px;cursor:pointer;">✕</button>
      <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:10px;padding-right:28px;">
        <h3 id="jobLogHead" style="margin:0;font-size:15px;color:var(--text1);">任务 ${esc(jid)} · 连接中…</h3>
        <button class="btn btn-secondary btn-sm" onclick="reloadJobLog()">⟳ 重新加载</button>
        <label style="font-size:12px;color:var(--text2);display:flex;align-items:center;gap:4px;cursor:pointer;">
          <input type="checkbox" id="jobLogAutoScroll" checked onchange="_logAutoScroll=this.checked;if(this.checked){const b=document.getElementById('jobLogBox');if(b)b.scrollTop=b.scrollHeight;}"> 自动滚动
        </label>
      </div>
      <div id="jobLogBox" class="log" style="flex:1;overflow:auto;padding:12px;font-size:12px;line-height:1.6;" onscroll="const b=this;_logAtBottom=(b.scrollHeight-b.scrollTop-b.clientHeight)<=24;">
        <pre id="jobLogBody" style="margin:0;font:inherit;white-space:pre-wrap;word-break:break-all;"></pre>
        <div id="jobLogEmpty" style="color:var(--text2);">加载中…（任务开始执行后，步骤与子进程输出会实时出现在这里）</div>
      </div>
      <div style="margin-top:8px;font-size:11px;color:var(--text2);display:flex;justify-content:space-between;">
        <span id="jobLogTail" style="display:none;">● 每 1.5 秒自动刷新，任务结束后自动停止</span>
        <span>日志含敏感信息时已自动脱敏；完整文件在产出目录 run.log</span>
      </div>
    </div>
  `;
  document.body.appendChild(overlay);
  _logModal = overlay;
  overlay.addEventListener('click', (e) => { if (e.target === overlay) closeJobLog(); });
  // pollJobLogOnce 内部按状态自调度下一轮；这里只发第一发
  await pollJobLogOnce();
}
// 把任务里的 config 渲染成「制作参数」区块，展示新建任务页所填/所选的内容
// 「制作参数」区块：后端 run_params 已按「产物 > run 快照 > 任务记录 > 默认值」解析好
// 真值，这里只负责陈列 + 标来源。以前直接渲染 job.config，分步任务弹出的就是
// config.json 的全局默认值（5 集 / 120 秒），跟这一次 run 实际用的 10 集 × 90 秒对不上。
const _PARAM_SRC_STYLE = {
  artifact: ['#1f6f43', 'rgba(46,160,94,.16)'],
  spec: ['#1f6f43', 'rgba(46,160,94,.16)'],
  style: ['#1f6f43', 'rgba(46,160,94,.16)'],
  outline: ['#8a6d1f', 'rgba(214,178,66,.16)'],
  run: ['#3c5a8a', 'rgba(74,144,226,.14)'],
  job: ['#3c5a8a', 'rgba(74,144,226,.14)'],
  default: ['#8a3c3c', 'rgba(214,90,90,.16)'],
  unknown: ['#777', 'rgba(150,150,150,.16)'],
};
function _paramChip(f) {
  if (!f || !f.source || f.source === 'artifact' || f.source === 'spec') return '';
  const st = _PARAM_SRC_STYLE[f.source] || _PARAM_SRC_STYLE.unknown;
  return `<span style="margin-left:6px;font-size:11px;padding:1px 6px;border-radius:999px;color:${st[0]};background:${st[1]};">${esc(f.source_label || f.source)}</span>`;
}
function jobParamsBlock(job) {
  const p = job && job.params;
  if (p && Array.isArray(p.fields) && p.fields.length) {
    const items = p.fields.map(f =>
      `<div style="padding:6px 10px;background:var(--surface2);border-radius:6px;"><span style="color:var(--text2)">${esc(f.label)}：</span><b>${esc(f.display == null ? '—' : f.display)}</b>${_paramChip(f)}</div>`
    ).join('');
    const warns = (p.warnings || []).map(w =>
      `<div style="margin-top:6px;font-size:12px;color:#a8711f;">⚠ ${esc(w)}</div>`).join('');
    return `<div style="margin-bottom:16px;">
      <div style="font-size:13px;color:var(--text2);margin-bottom:8px;">制作参数：<span style="font-size:11px;color:var(--text2)">（参数按产物实测优先，来源见标签）</span></div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;font-size:13px;">${items}</div>${warns}
    </div>`;
  }
  // 兜底：后端没给 params（旧版/解析异常）时仍按 job.config 展示，但明确标「任务记录」
  return jobConfigBlock(job && job.config) ? `<div style="margin-bottom:8px;font-size:12px;color:#a8711f;">⚠ 参数解析不可用，以下为任务创建时记录的配置（未必是本 run 实际使用的值）</div>` + jobConfigBlock(job.config) : '';
}
function jobConfigBlock(cfg) {
  if (!cfg) return '';
  const LOOK_LABELS = {
    'xianxia-cinematic': '仙侠电影感', 'realistic-studio': '写实工作室', 'anime': '动漫',
    '3d-pixar': '3D皮克斯', 'pixel-art': '像素风', 'ink3d-guofeng': '水墨3D国风',
  };
  const RES_LABELS = { '720P': '720P', '1080P': '1080P', '1K': '1K' };
  const rows = [
    ['集数', cfg.default_episodes],
    ['单集时长（秒）', cfg.default_episode_seconds != null
      ? cfg.default_episode_seconds
      : (cfg.default_duration != null ? Math.round(cfg.default_duration * 60) : null)],
    ['题材', cfg.default_genre],
    ['画风预设', LOOK_LABELS[cfg.default_look] || cfg.default_look],
    ['视频分辨率', RES_LABELS[cfg.default_resolution] || cfg.default_resolution],
    ['画幅', ({ '16:9': '16:9 横屏', '9:16': '9:16 竖屏', '1:1': '1:1 方图' })[cfg.aspect_ratio]
      || cfg.aspect_ratio],
    ['每段时长（秒）', cfg.default_duration_seconds],
    ['跳过场景/道具出图', cfg.skip_scene_props ? '是' : '否'],
    ['跳过视频生成', cfg.skip_video_generation ? '是' : '否'],
    ['跳过漂移检测', cfg.skip_drift_qc ? '是' : '否'],
    ['⑩ 首帧模式', cfg.video_first_frame === true ? '场景图' : (cfg.video_first_frame || '关')],
    ['⑨ 参考图模式', cfg.video_ref_mode === 'reference' ? '多图参考（人物+场景，直连 agnes 生效）' : (cfg.video_ref_mode || '关')],
    ['⑫ 成片音轨', ({ auto: '自动（有原声沿用模型台词）', model: '沿用分镜原声', tts: 'TTS 重配', none: '仅字幕' })[cfg.final_audio_source] || '自动'],
    ['⑩ 自动重出轮数', cfg.qc_regen_rounds ?? 1],
    ['⑩ 未通过策略', cfg.qc_fail_action === 'block' ? '阻断 ⑨/⑪' : '仅报告'],
    ['⑨ 单段视频加电影质感', cfg.video_grade ? '是' : '否'],
    ['⑪ 合集视频加电影质感', cfg.episode_grade ? '是' : '否'],
  ].filter(([, v]) => v !== undefined && v !== null && v !== '');
  if (!rows.length) return '';
  const items = rows.map(([k, v]) =>
    `<div style="padding:6px 10px;background:var(--surface2);border-radius:6px;"><span style="color:var(--text2)">${esc(k)}：</span><b>${esc(v)}</b></div>`
  ).join('');
  return `<div style="margin-bottom:16px;">
    <div style="font-size:13px;color:var(--text2);margin-bottom:8px;">制作参数：</div>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;font-size:13px;">${items}</div>
  </div>`;
}
// P79：支路任务的详情说明条。主线详情是为剧情短剧写的（⑩ 进度、六步向导、分镜看板、
// 分集重出……），套在口播/拆片任务上全是空壳按钮；这一条把"为什么不一样"说清楚，
// 并给出回支路工作台的入口。
function laneDetailNoticeHtml(job) {
  const lane = (job && job.lane) || 'drama';
  const short = (typeof LANE_BADGE !== 'undefined' && LANE_BADGE[lane]) || lane;
  const full = (typeof LANE_FULL !== 'undefined' && LANE_FULL[lane]) || lane;
  return `<div style="margin-bottom:16px;padding:10px 12px;border:1px solid var(--border);border-radius:6px;background:var(--surface2);font-size:12px;line-height:1.8;">
    <b>${esc(short)}</b> · 这条任务走的是支路流水线「${esc(full)}」，不是剧情短剧主链。
    所以这里没有 ⑩ 漂移进度条、六步向导、分镜看板与合集按钮 —— 那些东西在这个目录里根本不存在，
    留着只会是一排点不动的灰按钮。重启也请在支路工作台里做：主线重启会按 ①~⑪ 重跑，
    等于把这份支路产出当成短剧重做一遍。
    <div style="margin-top:8px;"><a class="btn btn-secondary btn-sm" href="/lanes" target="_blank" rel="noopener">↗ 打开支路工作台</a></div>
  </div>`;
}

async function showJobDetail(jid) {
  // 如果已有详情/日志弹窗，关闭它们（同一时刻只留一个浮层）
  closeJobDetail();
  if (typeof closeJobLog === 'function') closeJobLog();
  _detailJid = jid;
  try {
    const res = await fetch(API + '/api/job/' + jid);
    const job = await res.json();
    if (job.error) throw new Error(job.error);
    // P79：支路任务与剧情短剧任务走两套布局。默认（lane 为空/为 drama）完全走原来的
    // 剧情短剧版，一点不改；只有 lane 明确是别的支路时才裁掉剧情专属块。
    const jobLane = (job.lane || 'drama');
    const isLane = jobLane !== 'drama';
    // 剧情专属块 → 支路任务上整段不输出（连元素都不给，免得 refreshDetail 往上写空壳）
    const dramaOnly = (html) => (isLane ? '' : html);
    if (!isLane) {
      await resolveActiveQcProgress(job);   // 首帧就取到 ⑩ 子任务进度，打开即见进度条
      // 打开某个任务的详情 → 把表单回填成「这个任务实际用的参数」。
      // 否则用户看到的永远是 index.html 里的静态默认值（120 秒），会以为自己的 90 秒
      // 没生效；续跑时也会把被重置后的默认值当成新参数提交。
      // 传 job.params：产物实测值优先（分步任务的 job.config 可能只是全局默认值）。
      // ★ 支路任务不回填：那是"新建剧情短剧"的表单，拿口播参数去覆盖它，
      //   下一次新建短剧就带着口播的集数/画质跑，属于跨支路污染。
      syncFormFromJobCfg(job.config, job.params);
    }
    // 重启范围由 detailRestartHtml(job) 按本任务类型实时算（分步子任务只重跑点名阶段，
    // 主任务/续跑全量断点续跑），这样弹窗里停止后不必重开就能看到重启入口。

    const overlay = document.createElement('div');
    overlay.id = 'jobDetailModal';
    overlay.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,.6);z-index:1000;display:flex;align-items:center;justify-content:center;padding:20px;';
    overlay.innerHTML = `
      <div style="background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);max-width:700px;width:100%;max-height:80vh;overflow-y:auto;padding:24px;position:relative;">
        <button onclick="closeJobDetail()" style="position:absolute;top:12px;right:12px;background:none;border:none;color:var(--text2);font-size:20px;cursor:pointer;">✕</button>
        <h3 style="margin:0 0 16px;font-size:16px;color:var(--text1);">任务详情 · ${job.id}${isLane ? ' <span style="font-size:12px;color:var(--text2);">（支路任务）</span>' : ''}</h3>
        ${isLane ? laneDetailNoticeHtml(job) : ''}
        <div id="detailStatusBox" style="display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-bottom:16px;font-size:13px;">
          <div><span style="color:var(--text2)">状态：</span>${job.status === 'done' ? '✓ 完成' : job.status === 'running' ? '⟳ 运行中' : job.status === 'cancelled' ? '⏹ 已取消' : '✗ 失败'}</div>
          <div><span style="color:var(--text2)">开始时间：</span>${job.started_at}</div>
          <div><span style="color:var(--text2)">结束时间：</span>${job.finished_at || '—'}</div>
          <div><span style="color:var(--text2)">产出目录：</span>${job.output || '—'}</div>
        </div>
        <div id="detailStopSlot">${detailStopHtml(job)}</div>
        <div id="detailQcSlot"></div>
        ${usageBlock(job)}
        ${upstreamHealthHtml(job.upstream)}
        ${dramaOnly(`<div id="detailTreeBox">${jobTreeBlock(job)}</div>`)}
        ${dramaOnly(jobParamsBlock(job))}
        ${job.errors && job.errors.length ? `<div style="margin-bottom:16px;padding:10px;background:rgba(255,118,117,.1);border-radius:6px;font-size:13px;color:var(--danger);"><b>错误（致命，任务已失败）：</b>${job.errors.map(esc).join('<br>')}</div>` : ''}
        ${dramaOnly(`<div id="detailPlanSlot">${detailPlanSlotHtml(job)}</div>`)}
        ${job.warnings && job.warnings.length ? `<div style="margin-bottom:16px;padding:10px;background:rgba(255,196,0,.1);border-radius:6px;font-size:13px;color:var(--warn,#e6a700);"><b>告警（${job.warnings.length} 条，不影响任务完成）：</b><br>${job.warnings.map(esc).join('<br>')}</div>` : ''}
        <div style="font-size:13px;color:var(--text2);margin-bottom:8px;">步骤 (<span id="detailStepsCount">${job.steps?.length || 0}</span>) · <b style="color:var(--text1);">仅本任务本次执行</b>
          <div style="font-size:11px;margin-top:2px;">重启会清空并重写这里的步骤；下方节点圆点是同一 run 目录下所有任务合并后的完成度。</div>
          ${_isStepJob(job) ? `<div style="font-size:11px;margin-top:2px;color:var(--accent2);">步进模式：这里只列本次实际走到（含）之前的阶段，后续节点等点「继续下一步」再逐条出现。</div>` : ''}
        </div>
        <div id="detailStepsBox" style="font-size:12px;line-height:1.8;" data-jid="${job.id}">${renderStepsHtml(job.steps)}</div>
        ${stageSpansHtml(job.stage_spans)}
        ${dramaOnly(`<div style="margin-top:12px;font-size:13px;">
          🛡️ 兜底守护：<b>${job.fallback_enabled ? '已开启' : '未开启'}</b>
          <button class="btn btn-secondary btn-sm" onclick="toggleFallback('${job.id}', ${job.fallback_enabled ? 'false' : 'true'})">${job.fallback_enabled ? '关闭' : '开启'}</button>
          <span style="color:var(--text2);font-size:11px;">（开启后任务失败会自动续跑）</span>
        </div>
        <div id="detailRestartSlot">${detailRestartHtml(job)}</div>
        <div id="epRegenBox" style="margin-top:16px;padding-top:16px;border-top:1px solid var(--border);"></div>
        <div style="margin-top:16px;padding-top:16px;border-top:1px solid var(--border);">
          <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:10px;">
            <button class="btn btn-warning btn-sm" onclick="retryFailedShots('${job.id}', this)">✂ 重试失败镜头</button>
            ${job.output ? `<button class="btn btn-secondary btn-sm" onclick="openDocEditor('${esc(job.output)}', 'outline')">📝 编辑大纲</button><button class="btn btn-secondary btn-sm" onclick="openDocEditor('${esc(job.output)}', 'script')">📝 编辑剧本</button>` : ''}
            <span id="detailStgInline" style="display:contents;">${detailStgInlineHtml(job)}</span>
            <button class="btn btn-secondary btn-sm" onclick="loadKeyframeGallery('${job.id}', this)">🖼 关键帧画廊</button>
            <button class="btn btn-secondary btn-sm" onclick="loadVideoGallery('${job.id}', this)">🎞 视频画廊</button>
            <button class="btn btn-secondary btn-sm" onclick="loadSceneGallery('${job.id}', this)">🏞 场景画廊</button>
            <button class="btn btn-secondary btn-sm" onclick="loadPropGallery('${job.id}', this)">🎬 道具画廊</button>
            <button class="btn btn-secondary btn-sm" onclick="loadCharacterGallery('${job.id}', this)">👤 角色画廊</button>
            <button class="btn btn-primary btn-sm" onclick="regenMissingVideos('${job.id}', this)">➕ 只补缺失视频</button>
            <span id="retryMsg" style="font-size:12px;color:var(--text2);"></span>
          </div>
          <div id="kfGallery" style="display:none;"></div>
          <div id="videoGallery" style="display:none;margin-top:12px;"></div>
          <div id="sceneGallery" style="display:none;margin-top:12px;"></div>
          <div id="propGallery" style="display:none;margin-top:12px;"></div>
          <div id="charGallery" style="display:none;margin-top:12px;"></div>
        </div>

        <div style="margin-top:16px;padding-top:16px;border-top:1px solid var(--border);">
          <div style="font-size:13px;color:var(--text2);margin-bottom:6px;">
            ${_isStepJob(job)
              ? '🪜 步进模式：每跑完一步停下来确认，点「继续下一步」或任意节点 ▶ 单跑；后续阶段不会预先写进步骤列表。'
              : '🧭 六步向导：点 ▶ 只运行该步，不连带后续（其余阶段在步骤列表里记为「(阶段跳过)」）。'}
            各步产物落同一 run 目录，可任意回退重跑。
          </div>
          <div style="font-size:11px;color:var(--text2);margin-bottom:10px;">
            依赖顺序：①大纲 → ②③④素材（角色→圣经卡→美术） → ⑤剧本 → ⑥⑦分镜 → ⑧⑨生成 → ⑩⑪拼接。
            后一步吃前一步的产物，前置缺失时该步会报错。● 完成 ◉ 运行中 ✕ 失败 ◐ 跳过 ○ 未跑（合并同一 run 目录下所有任务的步骤）。
          </div>
          <div id="wizBar" style="display:flex;gap:6px;flex-wrap:wrap;"></div>
          <div id="wizMsg" style="font-size:12px;color:var(--text2);margin-top:8px;"></div>
          <div id="wizProgress" style="display:none;margin-top:10px;border:1px solid var(--border);border-radius:8px;padding:10px;background:var(--surface2);">
            <div id="wizProgressHead" style="font-size:12px;"></div>
            <!-- ⑩ 漂移检测实时进度条：步进模式在向导面板里盯阶段任务时，
                 进度卡被弹窗挡住，只有这里能看到「N/总数 · 百分比 · ETA」。 -->
            <div id="wizQcSlot"></div>
            <div id="wizSteps" style="margin-top:8px;max-height:220px;overflow:auto;font-size:12px;line-height:1.7;"></div>
            <div id="wizProgressFoot"></div>
          </div>
        </div>
        <div id="detailOutLinks">${detailOutLinksHtml(job)}</div>`)}
      </div>
    `;
    document.body.appendChild(overlay);
    patchQcProgress('detailQcSlot', _qcSourceJob(job), false);   // ⑩ 进度条首帧就位（后续轮询只改文本/宽度）
    // 步骤行首屏已经在 HTML 里，直接登记状态，避免第一次轮询把整块重建一次
    _detailStepsBoxRef = document.getElementById('detailStepsBox');
    _detailStepModels = (job.steps || []).map(stepRowModel);
    if (!isLane) {
      // 首帧 HTML 已按当前 ready 渲染好，登记缓存，避免第一轮轮询把它整块重设一次
      _detailStgInlineHtml = detailStgInlineHtml(job);
      _detailOutLinksHtml = detailOutLinksHtml(job);
      _detailRestartHtml = detailRestartHtml(job);
      await loadEpRegen(job);
      renderWizard(job);
    }
    _detailStopHtml = detailStopHtml(job);
    _detailModal = overlay;
    overlay.addEventListener('click', (e) => { if (e.target === overlay) closeJobDetail(); });
    // 弹窗已就位：启动专属步骤轮询（与页签无关，概览/向导/重启后打开同样实时刷新）
    startDetailPolling();
  } catch (e) {
    toast('获取详情失败: ' + e.message, 'error');
  }
}
async function loadEpRegen(job) {
  const box = document.getElementById('epRegenBox');
  if (!box || !job || job.status === 'running' || !job.output) {
    if (box) box.innerHTML = '';
    return;
  }
  let board = null;
  try {
    const br = await fetch(API + outputHref(job.output, '/storyboard/board.json'));
    if (br.ok) board = await br.json();
  } catch (_) {}
  let eps = (board && board.episodes && board.episodes.length) ? board.episodes : [];
  const hasBoard = !!eps.length;
  if (!eps.length) {
    // 还没有 board（比如 ⑤ 失败/还没跑 ⑦）时，仍允许只重生剧本；下游按钮不出现。
    try {
      const sr = await fetch(API + outputHref(job.output, '/script/script.json'));
      if (sr.ok) {
        const script = await sr.json();
        eps = (script && script.episodes) || [];
      }
    } catch (_) {}
  }
  if (!eps.length) {
    box.innerHTML = '<div style="color:var(--text2);font-size:13px;">未提供 episode 列表（board/script 均不可读），无法显示单集按钮。</div>';
    return;
  }
  const caption = hasBoard
    ? '单集重跑（⑦重切 + ⑧关键帧 + ⑨视频 + ⑪合集，不碰其他集）：'
    : '当前还没有 board.json：只能先重生本集剧本（⑤）；完成后再按需重切。';
  box.innerHTML = '<div style="font-size:13px;color:var(--text2);margin-bottom:8px;">' + caption + '</div>'
    + (hasBoard ? '<label style="display:inline-flex;align-items:center;gap:6px;font-size:13px;color:var(--text2);margin-bottom:8px;cursor:pointer;">'
    + '<input type="checkbox" id="epRegenFromScript"> 同时重写本集剧本（⑤，只改本集；不勾=只重切）</label>' : '')
    + '<div style="display:flex;flex-wrap:wrap;gap:6px;">'
    + eps.map(e => {
        const ep = Number(e.ep);
        const videoBtn = hasBoard
          ? `<button class="btn btn-secondary btn-sm" onclick="regenEp('${outRelClean(job.output)}', ${ep}, this, '${job.id}', document.getElementById('epRegenFromScript')?.checked)" style="min-width:90px;">▶ 第${ep}集</button>`
          : '';
        return videoBtn
          + `<button class="btn btn-secondary btn-sm" onclick="regenScriptEp('${outRelClean(job.output)}', ${ep}, this, '${job.id}')" style="min-width:90px;">✍ 第${ep}集剧本</button>`;
      }).join('')
    + '</div>';
}

// ── 重试失败的关键帧镜头 ──────────────────────────────────────
// 两个来源：① tasks 表 status='failed' 的生成失败镜头；② qc-results.json
// 里 ⑩漂移检测判 fail 的帧（图片已生成、tasks 里是 success）。后端把两套
// 清单合并去重，前端据 retried / gen_failed / qc_failed 给出可见反馈。
// 注意：CSS 只定义了 .toast.success / .toast.error，传 'ok' 是无样式的。
async function retryFailedShots(jid, btn) {
  if (btn) btn.disabled = true;
  const msg = document.getElementById('retryMsg');
  const setMsg = (text, color) => {
    if (!msg) return;
    msg.textContent = text;
    msg.style.color = color;
    msg.style.fontSize = '13px';
    msg.style.fontWeight = '600';
  };
  try {
    const res = await fetch(API + '/api/job/' + jid + '/retry-failed-shots', { method: 'POST' });
    const d = await res.json();
    if (!res.ok) throw new Error(d.error || '重试失败');
    if (!d.retried) {
      // 旧版这里只写一行 12px 灰字 + 一个无样式的 toast('ok')，
      // 用户几乎看不见 → 观感「点了没反应」。改成常驻醒目提示 + toast error。
      const why = d.hint
        ? ' — ' + d.hint
        : ' — 「生成失败」= 出图报错的镜头；「QC 未通过」= 漂移检测判 fail 的帧，两者分开记账。';
      setMsg('⚠ ' + (d.msg || '没有可重跑的镜头') + why, 'var(--warn, #e6a700)');
      toast(d.msg || '没有可重跑的镜头', 'error');
      return;
    }
    const parts = [];
    if (d.gen_failed) parts.push('生成失败 ' + d.gen_failed + ' 个');
    if (d.qc_failed) parts.push('QC 未通过 ' + d.qc_failed + ' 个');
    setMsg('▶ ' + (d.msg || ('已启动重跑 ' + d.retried + ' 个镜头'))
      + (parts.length ? ' [' + parts.join(' + ') + ']' : '')
      + '，后台重跑中，完成后可刷新画廊', 'var(--success, #3ecf8e)');
    toast(d.msg || '已启动重跑失败镜头', 'success');
  } catch (e) {
    setMsg('✕ 重试失败: ' + e.message, 'var(--danger, #ff6b6b)');
    toast('重试失败: ' + e.message, 'error');
  } finally {
    if (btn) btn.disabled = false;
  }
}


// ── 旧 run 清理（output/run-*）──────────────────────────────────────────
// output 已经 10 GB 出头、32 个 run 目录，scripts/runs_gc.py 只能在终端敲，多数时候
// 没人愿意为清磁盘再开一个窗口。这里先 dry_run 预览、再两步确认；后端还会跳过正在
// 跑的任务目录，并对每个目录过 is_safe_run_dir。
let _runsGcState = { keep: 5, days: 30, incl: false, items: [], total: 0 };

function closeRunsGc() {
  const m = document.getElementById('runsGcModal');
  if (m) m.remove();
}

async function openRunsGc() {
  closeRunsGc();
  const ov = document.createElement('div');
  ov.id = 'runsGcModal';
  ov.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,.6);z-index:1000;display:flex;align-items:center;justify-content:center;padding:20px;';
  ov.innerHTML = `
    <div style="background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);max-width:620px;width:100%;max-height:80vh;overflow-y:auto;padding:22px;">
      <h3 style="margin:0 0 10px;font-size:16px;color:var(--text1);">🧹 清理旧 run</h3>
      <p style="font-size:12px;color:var(--text2);line-height:1.7;margin:0 0 14px;">
        只删 <code style="font-size:11px;">output/run-*</code> 这一层。<b>有任务正在跑的目录一律跳过</b>；
        被任务引用的目录默认不删（删了任务详情里的产物链接会失效）。
      </p>
      <div style="display:flex;gap:12px;align-items:center;font-size:13px;flex-wrap:wrap;margin-bottom:12px;color:var(--text1);">
        <label>保留最新 <input id="gcKeep" type="number" min="0" value="${_runsGcState.keep}" style="width:60px;padding:2px 6px;background:var(--bg);border:1px solid var(--border);border-radius:4px;color:var(--text1);"> 个</label>
        <label>只删超过 <input id="gcDays" type="number" min="0" value="${_runsGcState.days}" style="width:60px;padding:2px 6px;background:var(--bg);border:1px solid var(--border);border-radius:4px;color:var(--text1);"> 天</label>
        <label><input id="gcIncl" type="checkbox" ${_runsGcState.incl ? 'checked' : ''}> 连被引用的也删</label>
        <button class="btn btn-secondary btn-sm" onclick="runsGcPreview()">重新预览</button>
      </div>
      <div id="runsGcBody" style="font-size:12px;color:var(--text2);">扫描中…</div>
      <div style="margin-top:16px;display:flex;gap:10px;justify-content:flex-end;">
        <button class="btn btn-secondary btn-sm" onclick="closeRunsGc()">取消</button>
        <button class="btn btn-danger btn-sm" id="runsGcGo" disabled onclick="runsGcRun(this)">删除</button>
      </div>
    </div>`;
  document.body.appendChild(ov);
  await runsGcPreview();
}

async function runsGcPreview() {
  const keep = Math.max(0, parseInt(document.getElementById('gcKeep')?.value || '5', 10) || 0);
  const days = Math.max(0, parseFloat(document.getElementById('gcDays')?.value || '30') || 0);
  const incl = !!document.getElementById('gcIncl')?.checked;
  _runsGcState = { keep, days, incl, items: [], total: 0 };
  const body = document.getElementById('runsGcBody');
  if (body) body.textContent = '扫描中…';
  try {
    const res = await fetch(API + '/api/runs/gc', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ dry_run: true, keep, older_than_days: days, include_referenced: incl }),
    });
    const d = await res.json();
    if (!res.ok || d.error) throw new Error(d.error || ('HTTP ' + res.status));
    _runsGcState.items = d.items || [];
    _runsGcState.total = d.total || 0;
    const go = document.getElementById('runsGcGo');
    if (go) {
      go.disabled = _runsGcState.items.length === 0;
      go.textContent = _runsGcState.items.length ? `删除 ${_runsGcState.items.length} 个（${d.total_h}）` : '删除';
      go.dataset.armed = '0';
    }
    if (!body) return;
    const blk = (d.blocked || []).length
      ? `<div style="margin-top:8px;color:var(--warn,#e6a700);">跳过 ${d.blocked.length} 个正在跑的任务目录：${d.blocked.map(esc).join('、')}</div>` : '';
    if (!_runsGcState.items.length) {
      body.innerHTML = `<div style="padding:10px 0;">没有符合条件（保留最新 ${keep} 个、超过 ${days} 天）的目录可删。${blk}</div>`;
      return;
    }
    // P79：清盘是全局动作（磁盘只有一块，不分支路），但每条目录属于哪个支路要能看见，
    // 不然容易在清理口播旧 run 时顺手把剧情短剧的最新产出删掉。
    const laneLabel = (v) => (v && typeof LANE_BADGE !== 'undefined' && LANE_BADGE[v]) || (v || '—');
    body.innerHTML = `
      <table style="width:100%;border-collapse:collapse;color:var(--text1);">
        <thead><tr style="color:var(--text2);font-size:11px;">
          <th style="text-align:left;padding:4px 8px;">目录</th>
          <th style="text-align:left;padding:4px 8px;">支路</th>
          <th style="text-align:right;padding:4px 8px;">大小</th>
          <th style="text-align:right;padding:4px 8px;">年龄</th>
          <th style="text-align:right;padding:4px 8px;">引用任务</th></tr></thead>
        <tbody>${_runsGcState.items.map((it) => `<tr style="border-top:1px solid var(--border);">
          <td style="padding:5px 8px;">${esc(it.name)}</td>
          <td style="padding:5px 8px;color:var(--text2);">${esc(laneLabel(it.lane))}</td>
          <td style="padding:5px 8px;text-align:right;">${it.size_h}</td>
          <td style="padding:5px 8px;text-align:right;">${it.age_days} 天</td>
          <td style="padding:5px 8px;text-align:right;${it.refs ? 'color:var(--warn,#e6a700);' : ''}">${it.refs || '—'}</td>
        </tr>`).join('')}</tbody>
      </table>
      <div style="margin-top:10px;font-size:12px;color:var(--text2);">合计释放 <b style="color:var(--text1);">${d.total_h}</b> / ${_runsGcState.items.length} 个目录</div>
      ${blk}`;
  } catch (e) {
    if (body) body.innerHTML = `<span style="color:var(--danger);">预览失败：${esc(e.message)}</span>`;
  }
}

async function runsGcRun(btn) {
  // 两步确认：第一次只把按钮改成「再点一次」，3 秒内没再点就复位。
  if (!_runsGcState.items.length) return;
  if (btn && btn.dataset.armed !== '1') {
    btn.dataset.armed = '1';
    const old = btn.textContent;
    btn.textContent = `⚠ 再点一次，删除 ${_runsGcState.items.length} 个目录`;
    setTimeout(() => {
      if (btn && btn.dataset.armed === '1') { btn.dataset.armed = '0'; btn.textContent = old; }
    }, 3000);
    return;
  }
  if (btn) { btn.disabled = true; btn.textContent = '删除中…'; }
  try {
    const res = await fetch(API + '/api/runs/gc', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ dry_run: false, keep: _runsGcState.keep,
                             older_than_days: _runsGcState.days,
                             include_referenced: _runsGcState.incl }),
    });
    const d = await res.json();
    if (!res.ok || d.error) throw new Error(d.error || ('HTTP ' + res.status));
    const fail = (d.failed || []).length
      ? `；${d.failed.length} 个失败：${d.failed.map((f) => f.name).slice(0, 3).join('、')}` : '';
    toast(`已删除 ${d.count} 个目录，释放 ${d.freed_h}${fail}`, (d.failed || []).length ? 'error' : 'success');
    closeRunsGc();
    if (typeof loadDashboard === 'function') loadDashboard(false);
  } catch (e) {
    if (btn) { btn.disabled = false; btn.dataset.armed = '0'; btn.textContent = '重试删除'; }
    toast('删除失败：' + e.message, 'error');
  }
}
