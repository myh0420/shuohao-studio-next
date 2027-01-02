// jobs-progress.js — 轮询任务状态 / 运行进度日志 / 步骤指示 / 质检进度（P190 从 jobs.js 1868 行拆出，2027-01-02）
//
// 依赖：core.js 必须先加载（$ / toast / api 等工具都在那里）。
// 本文件的顶层函数保持全局，供 HTML 内联 onclick/onchange 与其他 js 调用。
// 拆分口径见 docs/大文件拆分台账.md 第十四节。
// ⚠ 禁止重跑 .tmp/p190_split.py：它读的是 archive 里的旧快照，重跑会覆盖拆分后
//    新增的业务。要改直接编辑本文件。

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
