// jobs.js — 任务提交 / ⑨ 投产清单（prepare → 确认 → 才提交）/ 步进判定（P190 从 jobs.js 1868 行拆出，2027-01-02）
//
// 依赖：core.js 必须先加载（$ / toast / api 等工具都在那里）。
// 本文件的顶层函数保持全局，供 HTML 内联 onclick/onchange 与其他 js 调用。
// 拆分口径见 docs/大文件拆分台账.md 第十四节。
// ⚠ 禁止重跑 .tmp/p190_split.py：它读的是 archive 里的旧快照，重跑会覆盖拆分后
//    新增的业务。要改直接编辑本文件。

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
