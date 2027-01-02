// jobs-list-detail.js — 任务列表与勾选 / 详情步骤流 / 用量 / 上游健康 / 任务树（P190 从 jobs.js 1868 行拆出，2027-01-02）
//
// 依赖：core.js 必须先加载（$ / toast / api 等工具都在那里）。
// 本文件的顶层函数保持全局，供 HTML 内联 onclick/onchange 与其他 js 调用。
// 拆分口径见 docs/大文件拆分台账.md 第十四节。
// ⚠ 禁止重跑 .tmp/p190_split.py：它读的是 archive 里的旧快照，重跑会覆盖拆分后
//    新增的业务。要改直接编辑本文件。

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
