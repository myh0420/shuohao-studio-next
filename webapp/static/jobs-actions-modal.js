// jobs-actions-modal.js — 停止运行中 / 停止主流程 / 重启续跑 / 详情模态（P190 从 jobs.js 1868 行拆出，2027-01-02）
//
// 依赖：core.js 必须先加载（$ / toast / api 等工具都在那里）。
// 本文件的顶层函数保持全局，供 HTML 内联 onclick/onchange 与其他 js 调用。
// 拆分口径见 docs/大文件拆分台账.md 第十四节。
// ⚠ 禁止重跑 .tmp/p190_split.py：它读的是 archive 里的旧快照，重跑会覆盖拆分后
//    新增的业务。要改直接编辑本文件。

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
