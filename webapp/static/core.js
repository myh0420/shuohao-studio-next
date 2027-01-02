// 由 index.html 拆出：导航 / Toast / 预览 / 版本同步 / 产出目录 URL / 全局状态声明
// 顶层函数保持全局，供 HTML 内联 onclick/onchange 调用

// 通用 HTML 转义，供所有 .js 文件在顶层调用（放在 core.js 最早加载处，消除加载顺序依赖）
function esc(s) { return String(s ?? '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;'); }

// 画幅选择的即时说明：选完就知道成片会出多大、能投哪儿、为什么竖屏要新起一个任务。
// 文案与 scripts/aspect_util.py 的 _DIMS 保持同一口径（720P 档），改尺寸两处一起改。
const ASPECT_HINTS = {
  '16:9': '成片 1280×720（1080P 档 1920×1080）→ B站/西瓜/内部审片。',
  '9:16': '成片 720×1280（1080P 档 1080×1920）→ 抖音/红果漫剧投稿。',
  '1:1': '成片 1024×1024（1080P 档 1440×1440）→ 信息流方图素材。',
};
const ASPECT_NOTE = ' ⑦分镜、⑧关键帧、⑨视频、⑫字幕都跟这一项走；'
  + '竖屏建议新建任务出片，别在原横屏任务上改画幅重跑（旧成片与投稿包会被覆盖）。';

function syncAspectHint() {
  const el = document.getElementById('aspectRatio');
  const hint = document.getElementById('aspectHint');
  if (!el || !hint) return;
  const v = el.value || '16:9';
  hint.textContent = (ASPECT_HINTS[v] || ASPECT_HINTS['16:9']) + ASPECT_NOTE;
  hint.style.color = v === '9:16' ? 'var(--accent)' : 'var(--text-muted)';
}

// 首屏也要有完整说明：HTML 里的兜底文案是简版，DOM 就绪后按当前 select 值补齐。
if (typeof document !== 'undefined') {
  document.addEventListener('DOMContentLoaded', syncAspectHint);
  if (document.readyState !== 'loading') syncAspectHint();
}

const API = '';
let currentJobId = null;
let pollTimer = null;
let jobsTimer = null;     // 任务列表页轮询（只负责列表卡片，不碰详情弹窗）
// 详情弹窗专属轮询：浮层是全局的，可从概览/任务列表/向导/重启后任意位置打开，
// 实时刷新不能寄生在「仅 page==='jobs' 才跑」的 jobsTimer 上（否则在概览页点开
// 就永远不更新，只能关掉重开重新 fetch 一次）。打开弹窗时启动、关闭时清除。
let _detailTimer = null;
let _detailJid = null;    // 当前打开详情弹窗的任务 id（用于实时刷新步骤）

// 页面不可见时暂停所有轮询：后台标签页同时挂着列表/概览/详情/日志/向导/画廊
// 5~6 路请求，人看不见却一直打后端。切回前台后下一轮自动恢复（最多 2~5s）。
function pollingAllowed() {
  return typeof document === 'undefined' || !document.hidden;
}

// ── 导航 ───────────────────────────────────────────
document.querySelectorAll('.nav-item').forEach(el => {
  el.addEventListener('click', () => switchPage(el.dataset.page));
});

function switchPage(page) {
  document.querySelectorAll('.nav-item').forEach(el => el.classList.remove('active'));
  document.querySelector(`.nav-item[data-page="${page}"]`)?.classList.add('active');
  document.querySelectorAll('.panel').forEach(el => el.classList.remove('active'));
  document.getElementById('page-' + page)?.classList.add('active');
  // 任务页切成「操作行固定 + 列表独立滚动」布局；离开时还原成整页滚动
  document.querySelector('.content')?.classList.toggle('jobs-mode', page === 'jobs');

  const titles = {
    dashboard: ['概览', '短剧制作全流程自动化'],
    newjob: ['新建任务', '输入小说原文，一键生成视频'],
    jobs: ['任务列表', '查看所有运行历史'],
    config: ['配置', 'API Key 与项目设置'],
    skills: ['Skill 编辑', '在线编辑各技能 SKILL.md，保存自动快照'],
  };
  const [t, s] = titles[page] || ['', ''];
  document.getElementById('pageTitle').textContent = t;
  document.getElementById('pageSub').textContent = s;

  if (page === 'dashboard') { renderJobScopeTabs(); loadDashboard(); startDashboardPolling(); }
  else stopDashboardPolling();
  if (page === 'jobs') { renderJobScopeTabs(); refreshJobs(); startJobsPolling(); }
  else { stopJobsPolling(); }
  if (page === 'newjob' && typeof loadReuseCandidates === 'function') loadReuseCandidates();
  if (page === 'config') { loadConfig(); loadMasterKeyStatus(); }
  if (page === 'skills') loadSkillList();
}

// ── Toast ──────────────────────────────────────────
function toast(msg, type = 'success') {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.className = 'toast show ' + type;
  setTimeout(() => el.classList.remove('show'), 3000);
}

// ── 预览脚本 ──────────────────────────────────────
// ── 任务真实参数（续跑时的基准值）────────────────────────────
// 单集时长/集数这类参数以前只活在表单 DOM 里，而 episodeSeconds 的默认值写死在
// index.html（value="120"），全站没有一处给它赋过值 → 页面一刷新，输入框就回到
// 120/5，续跑或重跑时请求带过去的是「被重置后的默认值」，后端静默把任务语义从
// 90 秒改成 120 秒（实测：主任务 90s，前 3 个子任务 90s，第 4 个起变 120s）。
//
// 现在把两件事分开：
//   _curJobCfg  —— 当前任务实际用的参数（来自 job.config），续跑时以它为基准
//   _touched    —— 用户是否明确动过输入框或勾选框（key=id）
// 只有「用户明确改过」才听表单的；否则听任务的。
let _curJobCfg = null;      // 当前任务实际用的参数
let _epSecTouched = false;  // 用户是否明确动过「单集时长」
let _epsTouched = false;    // 用户是否明确动过「集数」
const _touched = new Set(); // 通用：用户手动点过的 input/checkbox id 集合

document.addEventListener('input', (e) => {
  const t = e.target;
  if (!t || !t.id) return;
  if (t.id === 'episodeSeconds') _epSecTouched = true;
  else if (t.id === 'episodes') _epsTouched = true;
  _touched.add(t.id);
}, true);
// checkbox change 不走 input，需要单独监听
document.addEventListener('change', (e) => {
  const t = e.target;
  if (!t || !t.id) return;
  _touched.add(t.id);
}, true);

// 记下任务实际用的参数（只记，不改表单）。
function rememberJobCfg(cfg) {
  if (!cfg || typeof cfg !== 'object') return;
  if (cfg.default_episode_seconds != null || cfg.default_episodes != null) {
    _curJobCfg = cfg;
  }
}

// 把表单回填成任务真实值：用户没明确改过时回填，让他看得见这个任务用的是 90 秒
// 而不是被重置后的 120 秒。回填不算「用户改过」，不置触碰标记。
// params：后端 run_params 解析出的真值（产物实测 > run 快照 > 任务记录）。
// 分步任务的 job.config 常常只是全局默认值（5 集 / 120 秒），单看它会把表单带偏。
function syncFormFromJobCfg(cfg, params, opts) {
  const _o = opts || {};
  if (!cfg && !params) return;
  rememberJobCfg(cfg);
  if (!_curJobCfg) _curJobCfg = Object.assign({}, cfg || {});
  // _curJobCfg 是「续跑基线」：把真值折算进去，否则续跑会以默认值提交。
  if (params && Array.isArray(params.fields) && _curJobCfg) {
    const byKey = {};
    for (const f of params.fields) byKey[f.key] = f.value;
    if (byKey.episodes != null) _curJobCfg.default_episodes = byKey.episodes;
    if (byKey.episode_seconds != null) {
      _curJobCfg.default_episode_seconds = byKey.episode_seconds;
      _curJobCfg.default_duration = Math.round(byKey.episode_seconds / 60 * 100) / 100;
    }
    if (byKey.genre != null) _curJobCfg.default_genre = byKey.genre;
    if (byKey.look != null) _curJobCfg.default_look = byKey.look;
    if (byKey.resolution != null) _curJobCfg.default_resolution = byKey.resolution;
    if (byKey.aspect_ratio != null) _curJobCfg.aspect_ratio = byKey.aspect_ratio;
  }
  // noForm：只要基线、不要动输入框（「继续下一步」允许用户改参数跑下一阶段）
  if (_o.noForm) return;
  const _p = (params && params.fields) ? params.fields.reduce((m, f) => (m[f.key] = f.value, m), {}) : {};
  const _secEl = document.getElementById('episodeSeconds');
  const _epsEl = document.getElementById('episodes');
  const _sec = Number(_p.episode_seconds || (cfg && cfg.default_episode_seconds) || 0);
  const _eps = Number(_p.episodes || (cfg && cfg.default_episodes) || 0);
  if (_sec > 0 && !_epSecTouched && _secEl && Number(_secEl.value) !== _sec) {
    _secEl.value = _sec;
  }
  if (_eps > 0 && !_epsTouched && _epsEl && Number(_epsEl.value) !== _eps) {
    _epsEl.value = _eps;
  }
}

// ── 运行参数（新建任务 / 步进首任务 / 六步向导重跑共用）──────────────
// 核心原则：新建时从表单读默认值；续跑时以后端主任务的实际 config 为唯一真源，
// 前端只允许用户手动改过的那几项（时长/画风/分辨率等）覆盖。
// 这样可以保证 _PIPELINE_CFG_KEYS 里的 30+ 配置项全部正确继承，不只是几个写死的 checkbox。
//
// opts.useJobCfg=true 用于「续跑同一个任务」（阶段运行）：此时若用户没明确改过
// 表单，就用该任务实际用的完整 config（而不是可能被页面刷新重置的表单默认值），
// 并给后端一个 _cfg_override 信号让后端知道「这些值是用户明确指定的」。
function collectRunParams(opts) {
  const o = opts || {};
  const _secEl = document.getElementById('episodeSeconds');
  const _epsEl = document.getElementById('episodes');
  const epSec = parseInt(_secEl ? _secEl.value : '', 10) || 120;
  const eps = parseInt(_epsEl ? _epsEl.value : '', 10) || 5;
  // 续跑时以主任务的完整 config 为基线，避免后端 _inherit_run_params 对 bool 做 float() 抛 TypeError 后误判
  if (o.useJobCfg && _curJobCfg) {
    const base = Object.assign({}, _curJobCfg);
    // 若用户手动点过时长/集数 → 用表单值覆盖（并标记 override）
    if (_epSecTouched || _epsTouched) {
      base.default_episode_seconds = epSec;
      base.default_duration = Math.round(epSec / 60 * 100) / 100;
      base.default_episodes = eps;
      base._cfg_override = 1;
    }
    // 秒是唯一真相源：旧任务/裁剪过的 job.config 可能只有秒没有分钟（或相反）。
    // 这里在返回前补齐 legacy 字段，避免续跑把 undefined 传给 CLI 预览/旧调用方。
    const _baseSec = Number(base.default_episode_seconds);
    if (Number.isFinite(_baseSec) && _baseSec > 0) {
      base.default_duration = Math.round(_baseSec / 60 * 100) / 100;
    } else {
      const _baseMin = Number(base.default_duration);
      if (Number.isFinite(_baseMin) && _baseMin > 0) {
        base.default_episode_seconds = Math.round(_baseMin * 60);
      }
    }
    // 若用户手动点过任意开关 → 用 DOM 当前值覆盖对应 key
    const SWITCH_IDS = ['skipSceneProps','skipVideo','skipQC','videoTailFrame','videoGrade','episodeGrade'];
    for (const id of SWITCH_IDS) {
      if (!_touched.has(id)) continue;
      const el = document.getElementById(id);
      if (!el) continue;
      // key 命名：DOM id 是 PascalCase，config 是 snake_case
      const key = id.replace(/[A-Z]/g, m => '_' + m.toLowerCase());
      base[key] = !!el.checked;
    }
    // 画幅改了才覆盖：这是 ⑦ 的源头口径，改它意味着分镜要重切，
    // 用户明明在表单上选了竖屏却还按旧的横屏续跑，是最难查的那类"怎么没生效"。
    if (_touched && _touched.has('aspectRatio')) {
      const el = document.getElementById('aspectRatio');
      if (el) { base.aspect_ratio = el.value; base._cfg_override = 1; }
    }
    return base;
  }
  // 新建 / 非续跑：从表单读默认值（行为不变）
  const _reuse = document.getElementById('reuseFromRun')?.value || '';
  return {
    default_episodes: eps,
    default_episode_seconds: epSec,
    default_duration: Math.round(epSec / 60 * 100) / 100,
    default_genre: document.getElementById('genre').value || '仙侠古风',
    default_look: document.getElementById('look').value || 'xianxia-cinematic',
    default_resolution: document.getElementById('resolution').value || '720P',
    // 画幅：⑦ 分镜 → ⑧ 关键帧 → ⑨ 视频 → ⑫ 字幕画布 全链同口径，
    // 老表单没有这个控件时退回 16:9（与历史行为一致）。
    aspect_ratio: document.getElementById('aspectRatio')?.value || '16:9',
    default_duration_seconds: parseInt(document.getElementById('segDuration').value, 10) || 10,
    skip_scene_props: document.getElementById('skipSceneProps').checked,
    skip_video_generation: document.getElementById('skipVideo').checked,
    skip_drift_qc: document.getElementById('skipQC').checked,
    video_tail_frame: document.getElementById('videoTailFrame')?.checked ?? false,
    video_submit_mode: document.getElementById('videoSubmitMode')?.value || 'auto',
    video_max_inflight: Math.max(0, parseInt(document.getElementById('videoMaxInflight')?.value || '0', 10) || 0),
    video_grade: document.getElementById('videoGrade').checked,
    episode_grade: document.getElementById('episodeGrade').checked,
    reuse_from: _reuse,
  };
}

function previewScript() {
  const params = {
    episodes: document.getElementById('episodes').value,
    episodeSeconds: document.getElementById('episodeSeconds').value,
    genre: document.getElementById('genre').value,
    look: document.getElementById('look').value,
    resolution: document.getElementById('resolution').value,
    aspect: document.getElementById('aspectRatio')?.value || '16:9',
    segDuration: document.getElementById('segDuration').value,
    skipSceneProps: document.getElementById('skipSceneProps').checked,
    skipVideo: document.getElementById('skipVideo').checked,
    skipQC: document.getElementById('skipQC').checked,
    videoGrade: document.getElementById('videoGrade').checked,
    episodeGrade: document.getElementById('episodeGrade').checked,
  };
  const skipFlags = [
    params.skipSceneProps ? '-SkipSceneProps' : null,
    params.skipVideo ? '-SkipVideoGeneration' : null,
    params.skipQC ? '-SkipDriftQC' : null,
  ].filter(Boolean);
  const preview = `run-full-pipeline.ps1` +
    ` -Novel "input.txt"` +
    ` -Output "output"` +
    ` -Episodes ${params.episodes}` +
    ` -EpisodeSeconds ${params.episodeSeconds}` +
    ` -Genre "${params.genre}"` +
    ` -Look ${params.look}` +
    ` -Resolution ${params.resolution}` +
    ` -Aspect ${params.aspect}` +
    ` -SegDuration ${params.segDuration}` +
    ` -VideoGrade:$${params.videoGrade}` +
    ` -EpisodeGrade:$${params.episodeGrade}` +
    (skipFlags.length ? ' ' + skipFlags.join(' ') : '');
  navigator.clipboard.writeText(preview).then(() => toast('脚本已复制到剪贴板'));
}

// ── 前端代码版本静默同步 ────────────────────────────────────────
// 改了 index.html 后，已打开的页面不必手动 Ctrl+F5：轮询里定期比对 app-build.json，
// 版本不一致且页面空闲时自动静默重载一次并恢复当前页签。这只在「代码升级」时发生，
// 与进度更新无关 —— 进度永远是增量 patch，不刷新页面。
const APP_BUILD = '20261224-5';
let _lastBuildCheck = 0;
async function checkAppBuild() {
  if (Date.now() - _lastBuildCheck < 30000) return;   // 30s 节流，不给轮询加负担
  _lastBuildCheck = Date.now();
  try {
    const r = await fetch(API + '/static/app-build.json?_t=' + Date.now(), { cache: 'no-store' });
    const d = await r.json();
    if (!d.build || d.build === APP_BUILD) return;
    if (sessionStorage.getItem('appSyncedBuild') === d.build) return;   // 防重复 / 防循环
    const ae = document.activeElement;
    // ★ 只挡「用户此刻正在做的 UI 交互」，绝不因「有任务在跑」而无限期推迟同步。
    //   历史坑：旧版把 _lastJobsData 里有 running 任务、或 currentJobId 非空当作 busy，
    //   但 currentJobId 在任务结束后从不清空、而长任务可能跑几小时 → 页面永远停在旧版
    //   前端，连本修复都收不到（典型死锁：越是需要修的 bug 越推不下去）。
    //   为什么现在敢在有 running 任务时重载：reload 丢的只是本页内存态（详情浮层 /
    //   勾选 / 向导面板），任务本身在后端 jobs 里照常跑，重载后从 /api/jobs 原样恢复；
    //   服务端还有 .run.lock 独占，不会因重载导致同目录双跑。真正不能打断的是：
    //   详情弹窗正在看、输入框正在打字、列表正在勾选/点击——这些才推迟到下一轮。
    const busy = (typeof _detailModal !== 'undefined' && !!_detailModal)
      || (typeof _selectedJobIds !== 'undefined' && _selectedJobIds && _selectedJobIds.size)
      || (typeof _jobsInteractUntil !== 'undefined' && Date.now() < _jobsInteractUntil)
      || /^(INPUT|TEXTAREA|SELECT)$/.test((ae && ae.tagName) || '');
    if (busy) return;   // 用户正在操作 UI → 推迟到下一轮，绝不打断
    const active = (document.querySelector('.panel.active')?.id || '').replace(/^page-/, '') || 'dashboard';
    sessionStorage.setItem('appSyncedBuild', d.build);
    sessionStorage.setItem('appResumePage', active);
    location.reload();
  } catch (_) { /* 版本文件取不到就当没有升级，不影响任何功能 */ }
}

// ── 启动账小标（P78）：只在"不健康"时出现 ─────────────────────────
// /api/ping 只回答"活没活"；账修到哪了在 /api/boot（镜像对账可能几分钟、列表索引
// 首次预热几秒）。两件都正常时这个位置**什么都不显示** —— 常态不占版面，异常才说话。
async function checkBootBadge() {
  const el = document.getElementById('bootBadge');
  if (!el) return;
  try {
    const r = await fetch(API + '/api/boot?_t=' + Date.now(), { cache: 'no-store' });
    const d = await r.json();
    const ms = d.mirror_sync || {};
    const lv = d.list_view || {};
    let msg = '', cls = 'boot-badge';
    if (d.ok === false) { msg = '⚠ 自检未通过'; cls += ' boot-bad'; }
    else if (d.mirror_slow || ms.slow) {
      const t = Number(ms.total_ms) || 0;
      msg = '🐢 镜像对账慢 ' + (t >= 1000 ? Math.round(t / 1000) + 's' : Math.round(t) + 'ms');
      cls += ' boot-warn';
    } else if (ms.state === 'running') { msg = '⏳ 镜像对账中'; cls += ' boot-warn'; }
    else if (lv && lv.done === false) { msg = '⏳ 列表索引预热中'; cls += ' boot-warn'; }
    el.className = cls;
    el.textContent = msg;
    el.hidden = !msg;
  } catch (_) { /* 问不到就不显示：小标只报"已知的坏"，不报"问不到" */ }
}
// 首屏 1.2 秒后再问（对账通常 0.3 秒完事，太早问只会显示"对账中"），之后每分钟一次。
setTimeout(checkBootBadge, 1200);
setInterval(checkBootBadge, 60000);

// 跨 run 质量趋势：每次点都重新生成（纯读产物、毫秒级），再开新标签。
// 直接用 /trend 也行，但那样看到的是上次生成的旧页面；先 POST 一次保证是最新数据。
async function openQualityTrend(btn) {
  const old = btn ? btn.textContent : '';
  if (btn) { btn.disabled = true; btn.textContent = '⏳ 生成中'; }
  try {
    const r = await fetch(API + '/api/quality-trend', { method: 'POST' });
    const d = await r.json();
    if (!r.ok || !d.ok) throw new Error(d.error || '生成失败');
    window.open(d.href || (API + '/trend'), '_blank');
    if (d.runs != null) toast('质量趋势已更新（' + d.runs + ' 次 run，' + (d.detected || 0) + ' 次有 ⑩ 检测）');
  } catch (e) {
    toast('质量趋势生成失败: ' + e.message, 'error');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = old || '📈 质量趋势'; }
  }
}

// ── P79：任务范围（只看剧情短剧 / 看全部支路）──────────────────────
// 任务队列是一张公用的 jobs 表，四条流水线（剧情短剧 / 图形口播 / 拆片分析 / 数字人）
// 都往里写。主站页面原本一条不落地全取，于是「剧情短剧」页里 9 成是支路任务，
// 而列表行的报告/看板/合集按钮对支路又是灰的，看起来像主链坏了。
// 现在前端带 `lane=drama` 取数，切到「全部支路」才要 all；选择记在 localStorage，
// 概览的四张统计卡与「最近任务」跟列表用同一个 scope，绝不各说各话。
const JOB_SCOPE_KEY = 'jobs.scope';
function jobScope() {
  try { return localStorage.getItem(JOB_SCOPE_KEY) === 'all' ? 'all' : 'drama'; }
  catch (e) { return 'drama'; }
}
// 拼 /api/jobs 的地址（含可选查询串）。所有列表类 GET 都必须走这里，
// 免得以后再加一处 fetch 又忘了带 scope。
function jobsUrl(qs) {
  const lane = jobScope() === 'all' ? 'lane=all' : 'lane=drama';
  const q = [lane, qs || ''].filter(Boolean).join('&');
  return API + '/api/jobs?' + q;
}
function setJobScope(s) {
  const v = s === 'all' ? 'all' : 'drama';
  try { localStorage.setItem(JOB_SCOPE_KEY, v); } catch (e) {}
  renderJobScopeTabs();
  // 换 scope 等于换了数据集：签名缓存必须清，否则「数据没变」会把重绘挡掉
  _lastJobsSig = '';
  _lastRecentSig = '';
  refreshJobs();
  if (typeof loadDashboard === 'function' &&
      document.getElementById('page-dashboard')) loadDashboard(false);
}
function renderJobScopeTabs() {
  const cur = jobScope();
  const tabs = [['drama', '🎬 剧情短剧'], ['all', '全部支路']]
    .map(([k, l]) => `<button class="scope-tab${cur === k ? ' on' : ''}" data-scope="${k}"`
      + ` title="${k === 'drama' ? '只看剧情短剧主链任务（口播/拆片/数字人在各自工作台看）' : '把四个支路的任务一起列出来，行上有支路徽标'}"`
      + ` onclick="setJobScope('${k}')">${l}</button>`).join('');
  ['jobsScope', 'dashScope'].forEach((id) => {
    const el = document.getElementById(id);
    if (el) el.innerHTML = `<span class="scope-tabs">${tabs}</span>`;
  });
}

// P80：把"这次取数用的口径"露在工具栏上。列表忽然变少时，第一眼要能分出
// 「我换了 scope」还是「数据真的少了」——所以除了 scope 与行数，还显示服务端的
// 耗时和口径账行数（X-Jobs-Scope-Log: 已记录/上限）。
function scopeLabel(scope) {
  const s = String(scope || '').toLowerCase();
  // 注意：不能只查 LANE_FULL —— 那张表是"支路徽标"用的，本来没有 drama
  // （剧情短剧的行不挂徽标），拿它当范围名会显示成裸 "drama"。
  const MAP = {
    all: '全部支路', lanes: '全部支路（不含剧情短剧）', drama: '剧情短剧',
    talk: '图形口播', reverse: '拆片分析', cut: '轻剪辑', persona: '数字人出镜',
  };
  return MAP[s] || (typeof LANE_FULL !== 'undefined' && LANE_FULL[s]) || s || '剧情短剧';
}
function noteScopeFetch(res, n) {
  const el = document.getElementById('scopeNote');
  if (!el || !res || !res.headers) return;
  const scope = res.headers.get('X-Jobs-Lane') || jobScope();
  const ms = res.headers.get('X-Jobs-Ms') || '';
  const log = res.headers.get('X-Jobs-Scope-Log') || '';
  el.innerHTML = `<span class="scope-dot">●</span> 口径：${scopeLabel(scope)}`
    + ` · ${n} 行` + (ms ? ` · ${ms} ms` : '')
    + (log ? ` · 账 ${log}` : '');
  el.title = `最近一次 /api/jobs 的口径：${scope}\n范围标签：${scopeLabel(scope)}\n`
    + `耗时：${ms || '?'} ms\n口径账：${log || '?'}（.jobs/list_scope.jsonl）`;
}

async function refreshJobs() {
  try {
    const res = await fetch(jobsUrl('with_steps=1'));
    const jobs = await res.json();
    _jobsFetchFails = 0;
    noteScopeFetch(res, jobs.length);
    renderJobs(jobs, true);   // 手动刷新 / 增删改后强制重绘
    updateJobsHint(jobs);
    renderRecentJobs(jobs, true);   // 概览与列表用同一份数据，操作后立刻同步（不必等 5s 轮询）
    patchJobProgress(jobs);         // 幂等：文本一致就一个 DOM 操作都不做
  } catch (e) { _jobsFetchFails += 1; updateJobsHint(null); console.error(e); }
}

// 任务列表页轮询：每 2s 只刷新列表卡片。详情弹窗的步骤刷新已独立成
// _detailTimer（见 jobs-actions-modal.js::startDetailPolling）——浮层可从任意页签打开，
// 不再依赖本定时器，避免概览页/向导打开时弹窗「开着不更新、重开才更新」。
function startJobsPolling() {
  if (jobsTimer) return;
  jobsTimer = setInterval(() => { if (pollingAllowed()) pollJobsPage(); }, 2000);
}
function stopJobsPolling() {
  if (jobsTimer) { clearInterval(jobsTimer); jobsTimer = null; }
}
function pollJobsPage() {
  // 响应头里的口径/耗时要在读 body 之前拿（body 读完后 headers 仍可用，但这里
  // 明确成对传下去，避免以后有人把 then 链拆开、把 headers 弄丢）。
  fetch(jobsUrl('with_steps=1'))
    .then(r => r.json().then(jobs => ({ r, jobs })))
    .then(({ r, jobs }) => {
      _jobsFetchFails = 0;
      noteScopeFetch(r, jobs.length);
      patchJobProgress(jobs);   // 先静默增量更新进度文字，不碰卡片结构
      checkAppBuild();          // 前端代码版本自检（30s 节流），有新版才在空闲时静默同步
      renderJobs(jobs);   // 只有卡片结构变化才重绘：既不冲掉勾选，也不打断正在进行的点击
      updateJobsHint(jobs);
    }).catch(() => { _jobsFetchFails += 1; updateJobsHint(null); });
}

// 单条步骤渲染（新建页 / 详情弹窗 / 增量 patch 共用同一份 HTML，保证缓存比对可靠）
// ── 步骤名 → 单项重出目标（步骤列表告警旁的「重出」小按钮用）─────────────
// 返回 {kind, id, label} 或 null（该步骤没有可单独重出的对象）。
// 覆盖的步骤名形态（与流水线实际产出一致）：
//   ③ten-view-<角色>            → 重出该角色十视图
//   ③补跑-<角色>(ten-view·…)    → 同上
//   ③十视图补跑后自检-<角色>     → 同上
//   ④美术设定-<场景/道具名>      → 需在 art.json 里按名字反查 id；查不到就不给按钮
//   ④b场景道具(缺图)             → 整批重出缺的那几张（取 stderr 里的「无提示词条目」）
function stepRegenTarget(s) {
  if (!s || !s.name) return null;
  const n = String(s.name);
  // ③补跑-<角色>(<view>)：view 形如 face-front / front-full / ten-view·studio|direct
  let m = n.match(/^③补跑-(.+?)\((.+?)\)\s*$/);
  if (m) {
    const role = m[1], view = m[2];
    if (/^ten-view/.test(view)) {
      return { kind: 'character', id: role, label: '重出十视图「' + role + '」' };
    }
    if (/^(face-front|front-full|side-full|back-full|face-45)$/.test(view)) {
      return { kind: 'charview', id: role, view: view, label: '重出「' + role + '」的 ' + view };
    }
    return null;
  }
  m = n.match(/^③ten-view-(.+)$/);
  if (m) return { kind: 'character', id: m[1], label: '重出十视图「' + m[1] + '」' };
  m = n.match(/^③十视图补跑后自检-(.+)$/);
  if (m) return { kind: 'character', id: m[1], label: '重出十视图「' + m[1] + '」' };
  m = n.match(/^④美术设定-(.+)$/);
  if (m && m[1] !== 'LLM填充') {
    return { kind: 'artitem', id: m[1], label: '重出「' + m[1] + '」' };
  }
  if (/^④b场景道具\(缺图\)/.test(n)) {
    return { kind: 'missing', id: '', label: '重出缺图项' };
  }
  return null;
}

// 步骤详情摘要：warn/error 步骤的 stderr 前几行常是启动提示（「异步兜底已启用」
// /「生成预算 240s」/「使用模型[1/3]」/「尝试 Key」/「POST ...」），真正的错误
// 藏在后面。前端曾取第一行当摘要，把无害提示显示在步骤行上，真实 HTTP 503 被吞。
// 统一口径：失败/告警步骤优先挑带错误特征的行；找不到再回落首行（不改变普通步骤行为）。
// jobs-progress.js::_plogRows 也调这个函数，避免两处展示口径分叉。
const STEP_ERROR_HINT_RE = /\[(?:warn|fallback|error|fail|fatal)\]|HTTP\s+[45]\d{2}|\b(?:Error|Exception|Traceback|failed|failure|invalid_request|upstream_queue_full|queue_full|timeout)\b|失败|错误|异常|超时/i;
function stepDetailLine(s, limit) {
  const max = Number(limit) > 0 ? Number(limit) : 60;
  const full = String((s && (s.stderr || s.stdout)) || '').trim();
  if (!full) return '';
  const lines = full.split('\n');
  const st = s && s.status;
  const bad = st === 'warn' || st === 'error' || st === 'fail' || st === 'timeout';
  if (bad) {
    for (const ln of lines) {
      const t = ln.trim();
      if (STEP_ERROR_HINT_RE.test(t)) return t.slice(0, max);
    }
  }
  return lines[0].trim().slice(0, max);
}

// 步骤行的结构化模型：首屏渲染与「增量 patch」共用同一份口径。
// 以前增量更新靠「整行 HTML 字符串比较 + outerHTML 替换」，一变就销毁并重建节点，
// 节点上的 hover title / 动画状态全丢 → 列表看起来在一闪一闪。
// 现在改成「模型比对 + 行内定点改文本/属性」，未变的行一个 DOM 节点都不碰。
function stepRowModel(s) {
  // 「阶段跳过」不是失败：旧版 skip 落到最后的 ✗，让「只跑素材阶段」看起来像剧本/分镜挂了。
  const icon = s.status === 'ok' ? '✓' : s.status === 'running' ? '⟳'
    : (s.status === 'warn' || s.status === 'timeout') ? '△'
    : s.status === 'skip' ? '⊘' : s.status === 'cancelled' ? '⏹' : '✗';
  // 详情步骤行的图标配色：与 app.css 的 .step.done/.fail/.log.ok 同一套口径。
  // 此前 sr-icon 没有任何颜色规则 → 成功/失败全落默认灰，无法一眼区分。
  const tone = s.status === 'ok' ? 'var(--success)'
    : s.status === 'running' ? 'var(--accent)'
    : (s.status === 'warn' || s.status === 'timeout') ? 'var(--warning)'
    : (s.status === 'fail' || s.status === 'error') ? 'var(--danger)'
    : 'var(--text2)';
  const full = (s.stderr || s.stdout || '').trim();
  const err = stepDetailLine(s, 60);
  // 完整错误挂 title：以前只看得到 60 字残句（如「HTTP 40」），真实 401 响应体被吞掉。
  const tip = full.slice(0, 1500);
  // 告警/失败步骤旁挂「重出」小按钮（用户点一下就能单独重跑出问题的那个资产）
  let regen = null;
  if (s.status === 'warn' || s.status === 'error' || s.status === 'fail' || s.status === 'timeout') {
    const t = stepRegenTarget(s);
    if (t) regen = { kind: t.kind, id: t.id, view: t.view || '' };
  }
  // P65：这一步到底耗了多久。只对"值得看一眼"的步骤显示（≥30 秒，或本来就是告警/失败），
  // 否则十几行小步骤全挂个 "0.4s" 会把列表刷花。
  const dur = stepDurHtml(s);
  return { icon, tone, name: s.name || '', err, tip, regen, spark: stepSparkHtml(s), dur };
}

// 步骤时长徽标：`beat_span` 来自台账（第一条心跳到收尾），`beat_beats` 是拍数，
// `beat_hole` 是那段"线程被饿住"的秒数。三者凑起来才说得清一条 warn 的代价：
// 「265s · 43 拍 · 空洞 174s」——出过问题，而且大部分时间是在空等。
function stepDurHtml(s) {
  const span = Number(s && s.beat_span);
  if (!span || !isFinite(span)) return '';
  const st = s.status;
  const notable = span >= 30 || st === 'warn' || st === 'error' || st === 'fail' || st === 'timeout';
  if (!notable) return '';
  const beats = Number(s.beat_beats || 0);
  const hole = Number(s.beat_hole || 0);
  const fmt = (v) => (v >= 60 ? Math.floor(v / 60) + 'm' + String(Math.round(v % 60)).padStart(2, '0') + 's'
    : v.toFixed(1) + 's');
  const bits = [fmt(span)];
  if (beats) bits.push(beats + ' 拍');
  if (hole >= 5) bits.push('空洞 ' + fmt(hole));
  const txt = bits.join(' · ');
  return `<span class="sr-dur" style="margin-left:8px;font-size:11px;color:var(--text2);font-variant-numeric:tabular-nums;" title="${esc('台账：这一步从开工到收尾 ' + txt)}">⏱ ${esc(txt)}</span>`;
}

// 步骤行的迷你曲线（P63）：数据来自 `/api/job` 里挂的 `beat_series`，也就是
// `<产出目录>/.beat.jsonl` 台账 —— 短视频主链和三条支路共用同一份台账、同一个读端。
// 有分母就画百分比走势；没有分母（LLM 填卡、图像接口排队）就画"它一直在动"。
// 少于 4 个点不画：两个点连一条线只会显示成一根斜杠，反而像"进度很稳"。
function stepSparkHtml(s) {
  const ser = s && s.beat_series;
  if (!Array.isArray(ser) || ser.length < 4) return '';
  const w = 64, h = 12, n = ser.length;
  const pcts = ser.map(p => (Array.isArray(p) && p[1] != null && p[1] >= 0) ? p[1] : null);
  const withPct = pcts.filter(v => v !== null).length >= Math.ceil(n * 0.6);
  const xs = (i) => (i / (n - 1)) * (w - 2) + 1;
  let yOf;
  if (withPct) {
    const vals = pcts.map(v => (v === null ? 0 : v));
    yOf = (v) => h - 1 - (v / 100) * (h - 2);
    let last = 0;
    const pts = vals.map((v, i) => { const y = yOf(Math.max(last, v)); last = Math.max(last, v); return xs(i).toFixed(1) + ',' + y.toFixed(1); }).join(' ');
    const tip = `台账 ${n} 点 · ${last}%`;
    return `<span class="sr-spark" title="${esc(tip)}"><svg viewBox="0 0 ${w} ${h}" width="${w}" height="${h}"><polyline points="${pts}" fill="none" stroke-width="1.2"/></svg></span>`;
  }
  const pts = ser.map((p, i) => xs(i).toFixed(1) + ',' + (h / 2).toFixed(1)).join(' ');
  const span = (Number(ser[n - 1][0]) - Number(ser[0][0])).toFixed(0);
  return `<span class="sr-spark" title="${esc('台账 ' + n + ' 点 · ' + span + 's 内一直在动')}"><svg viewBox="0 0 ${w} ${h}" width="${w}" height="${h}"><polyline points="${pts}" fill="none" stroke-width="1.2"/></svg></span>`;
}
// 「重出」按钮的 onclick 文本：渲染与增量 patch 共用，避免两处口径分叉。
function stepRegenOnclick(regen) {
  const viewArg = regen.view ? `,'${esc(regen.view).replace(/'/g, "\\'")}'` : '';
  return `event.stopPropagation();regenStepAsset(this,'${regen.kind}','${esc(regen.id).replace(/'/g, "\\'")}'${viewArg})`;
}
function stepRowHtml(m) {
  const tipAttr = m.tip ? esc(m.tip).replace(/"/g, '&quot;') : '';
  const errHtml = `<span class="sr-err" style="color:var(--text2);margin-left:8px;cursor:help;${m.err ? '' : 'display:none;'}" title="${tipAttr}">${esc(m.err)}</span>`;
  const regenHtml = m.regen
    ? ` <button class="btn btn-secondary btn-sm sr-regen" style="padding:0 6px;font-size:11px;"
        onclick="${stepRegenOnclick(m.regen)}">↻ 重出</button>`
    : '';
  // 图标按状态上色（成功绿 ✓ / 失败红 ✗ / 告警橙 △ / 运行中蓝 ⟳ / 跳过灰）；
  // 名称与错误摘要保持默认色，避免整行花掉。m.tone 缺省时回落默认灰，兼容老调用。
  const iconColor = m.tone || 'var(--text2)';
  return `<div class="step-row" style="padding:4px 8px;border-radius:4px;margin-bottom:4px;background:var(--surface2);"><span class="sr-icon" style="color:${iconColor}">${m.icon}</span> <b class="sr-name">${esc(m.name)}</b>${m.spark || ''}${m.dur || ''} ${errHtml}${regenHtml}</div>`;
}
function renderStepHtml(s) { return stepRowHtml(stepRowModel(s)); }
// P64：每「大步」（PIPELINE 里的 Step）的真实耗时表。
// 步骤级曲线回答「这一步还在动吗」，这张表回答「这一步一共花了多久」——
// 两行是主线程在 Step 边界写的，不依赖心跳线程，所以一定在。
function stageSpansHtml(spans) {
  const list = Array.isArray(spans) ? spans.filter(x => x && x.span != null) : [];
  if (!list.length) return '';
  const total = list.reduce((a, b) => a + Number(b.span || 0), 0);
  const top = list.slice(0, 6);
  const rest = list.length - top.length;
  const fmt = (v) => (v >= 60 ? Math.floor(v / 60) + 'm' + String(Math.round(v % 60)).padStart(2, '0') + 's' : v.toFixed(1) + 's');
  const rows = top.map(x => `<tr><td style="padding:1px 10px 1px 0;color:var(--text2);">${esc(x.stage)}</td>`
    + `<td style="padding:1px 0;text-align:right;font-variant-numeric:tabular-nums;">${fmt(Number(x.span))}</td>`
    + `<td style="padding:1px 0 1px 10px;color:var(--text2);">${Math.round(100 * Number(x.span) / (total || 1))}%</td></tr>`).join('');
  return `<div style="margin:0 0 10px;font-size:11px;color:var(--text2);">`
    + `<b style="color:var(--text1);">每大步耗时</b>（主线程在 Step 边界写的，共 ${list.length} 大步 / ${fmt(total)}）`
    + `<table style="margin-top:4px;border-collapse:collapse;">${rows}</table>`
    + (rest > 0 ? `<div style="color:var(--text2);">…其余 ${rest} 大步</div>` : '')
    + `</div>`;
}
function renderStepsHtml(steps) {
  if (!steps || !steps.length) return '<div class="step-empty" style="color:var(--text2);">暂无步骤记录</div>';
  return steps.map(renderStepHtml).join('');
}

// ── 产出目录 URL 统一构造 ──────────────────────────────
// output_rel 在 Windows 上是 "output\run-xxx"（反斜杠）。以前整串 encodeURIComponent
// 变成 output%5Crun-xxx，浏览器/代理对 %5C 的处理并不一致，中文文件名也没逐段编码。
// 统一改成「正斜杠 + 逐段编码」，列表 / 详情 / 向导 / 概览全部走这里。
function outRelClean(v) {
  return String(v || '').replace(/\\/g, '/').replace(/^\/+|\/+$/g, '');
}
function outputHref(v, suffix) {
  const p = outRelClean(v);
  return p ? '/api/output/' + p.split('/').map(encodeURIComponent).join('/') + (suffix || '') : '';
}
function outputLink(out, suffix, label, cls, ready) {
  const href = outputHref(out, suffix);
  if (!href) return '';
  // 只有明确 false 才禁用；老服务没下发该字段时保持原来的可点行为
  if (ready === false) {
    return `<span class="${cls}" style="opacity:.5;cursor:not-allowed;" title="对应文件还没生成，先跑完 ⑧报告 / ⑦分镜 / ⑪合集 步骤">${label}（未生成）</span>`;
  }
  return `<a href="${href}" target="_blank" class="${cls}">${label}</a>`;
}
// 列表顶部提示：①服务掉线（此时链接必然打不开）②多个任务共用同一产出目录
function updateJobsHint(jobs) {
  const el = document.getElementById('jobsHint');
  if (!el) return;
  const parts = [];
  if (_jobsFetchFails >= 2) {
    parts.push('<div style="color:var(--danger,#ff7675);">⚠ 本地服务 127.0.0.1:8765 没有响应：当前列表是上次加载的缓存，报告/合集链接现在打不开。请重新双击 <b>start-desktop.bat</b>（或 <b>start-webapp.bat</b>）启动服务。</div>');
  }
  if (jobs && jobs.length) {
    const kids = jobs.filter(j => j.parent_id).length;
    if (kids) {
      parts.push(`<div>ℹ️ 列表按「主任务 → 子任务」分组：其中 ${kids} 条是六步向导单步重跑或重启续跑产生的子任务，共用主任务的产出目录，不新建 run 文件夹；报告/合集是同一份共享文件。点主任务上的「收起 / 展开」可折叠子任务。</div>`);
    }
  }
  el.innerHTML = parts.join('');
  el.style.display = parts.length ? 'block' : 'none';
}

// 「卡片结构」签名：只在状态 / 按钮 / 层级 / 产物标记等结构变化时整块重绘。
// 轮询每 2s 调一次，若无条件 innerHTML 重建，会把所有 checkbox 换成未选中的新节点。
// ★ 刻意不把 steps 放进签名：步骤推进属于「进度」，由 patchJobProgress 定点改文本，
//   不该触发卡片重建。这样任务跑一整晚，卡片 DOM 也不会因为步骤增长被反复推倒重来。
function jobsListSignature(jobs) {
  return jobs.map(j => {
    return [j.id, j.status, j.started_at, j.output || '', j.fallback_enabled ? 1 : 0,
            j.report_ready ? 1 : 0, j.episodes_ready ? 1 : 0, j.board_ready ? 1 : 0,
            j.animatic_ready ? 1 : 0,
            j.parent_id || '', j.run_kind || '', (j.stage_plan || []).join(','),
            j.child_count || 0, j.novel_title || ''].join('|');
  }).join('\n');
}
// 六步向导 stage key → 中文短名（列表/详情里标明子任务这次只跑了哪一步）
const STAGE_LABEL = {
  project: '① 项目', script: '⑤ 剧本', assets: '②③④ 素材',
  storyboard: '⑥⑦ 分镜', generate: '⑧⑨ 生成', assembly: '⑩⑪ 拼接'
};
function runKindLabel(j) {
  if (j.parent_id || j.run_kind === 'restart' || j.run_kind === 'stage')
    return j.run_kind === 'stage' ? '分步任务' : '续跑任务';
  return '主任务';
}
function stagePlanLabel(j) {
  const plan = j.stage_plan || [];
  if (!plan.length) return '';
  return plan.map(s => STAGE_LABEL[s] || String(s)).join('、');
}
// 列表卡片上的实时进度行。
// 旧版 /api/jobs 不带 steps，下面这段判断永远为假 → 重启后卡片只剩「运行中...」三个字，
// 用户会误以为任务没在跑。现在列表/概览请求统一带 with_steps=1，这里就能显示当前步骤。
function _jobProgressParts(j) {
  const steps = j.steps || [];
  if (!steps.length) {
    return j.status === 'running'
      ? { label: '⟳', name: '已重启，等待首个步骤回传…', icon: '', count: '', hot: true }
      : null;
  }
  const running = steps.slice().reverse().find(s => s.status === 'running');
  const cur = running || steps[steps.length - 1];
  const icon = cur.status === 'running' ? '⟳' : cur.status === 'ok' ? '✓'
    : (cur.status === 'warn' || cur.status === 'timeout') ? '△'
    : cur.status === 'skip' ? '⊘' : cur.status === 'cancelled' ? '⏹' : '✗';
  return {
    label: running ? '正在执行' : '最新',
    name: cur.name || '', icon,
    count: ' · 共 ' + steps.length + ' 步',
    hot: !!running,
  };
}
function _jobProgressStyle(p) {
  return 'margin-top:4px;' + (p.hot ? 'color:var(--primary,#4a7dff);' : '');
}
function _jobProgressLine(j) {
  const p = _jobProgressParts(j);
  if (!p) return '';
  // 结构固定 + 稳定 data 属性：轮询时只改下面几个 span 的 textContent，不重建任何节点
  return `<div class="job-meta jp" data-progress-for="${esc(j.id || '')}" style="${_jobProgressStyle(p)}">`
       + `<span class="jp-label">${esc(p.label)}</span>: <span class="jp-name">${esc(p.name)}</span> `
       + `<span class="jp-icon">${esc(p.icon)}</span><span class="jp-count">${esc(p.count)}</span></div>`;
}
// 增量静默更新：任务卡片（列表页 + 概览页共用同一个选择器）的进度行按 jid 定点 patch。
// 数据没变时一个 DOM 操作都不做，因此不会出现整块 innerHTML 重建导致的闪烁 /
// 勾选框被替换 / 滚动位置跳动；卡片结构变化（状态、按钮、新增任务）才交给 renderJobs 重绘。
function patchJobProgress(jobs) {
  const byId = {};
  (jobs || []).forEach(j => { byId[j.id] = j; });
  document.querySelectorAll('[data-progress-for]').forEach(node => {
    const j = byId[node.dataset.progressFor];
    if (!j) return;
    const p = _jobProgressParts(j);
    if (!p) return;   // 非 running 且无步骤：留着旧文案，结构重绘时自然会处理
    const set = (cls, val) => {
      const el = node.querySelector('.' + cls);
      if (el && el.textContent !== val) el.textContent = val;
    };
    set('jp-label', p.label); set('jp-name', p.name);
    set('jp-icon', p.icon); set('jp-count', p.count);
    const want = _jobProgressStyle(p);
    if (node.getAttribute('style') !== want) node.setAttribute('style', want);
  });
}
// 单张任务卡片。isChild=true 时缩进，并说明它共用主任务的产出目录。
// opts: { check: 是否显示批量勾选框（概览不显示）, toggleFn: 折叠按钮调用的函数名 }
// 任务列表页 / 概览「最近任务」共用本函数，保证两处的分组、徽标、目录、步骤与操作按钮完全一致。
// 支路徽标：talk/cut/persona/reverse 任务和剧情短剧共用同一个任务队列与产出目录，
// 但流水线完全不同（没有故事板/看板/合集），不标出来会让人以为短剧任务坏了。
// 标签刻意取短（窄窗口下任务标题栏很挤，长标签会折成两行）。
// P79：补上 cut（轻剪辑）—— 库里 61 条 cut 任务以前没进表，行上直接显示裸的 "cut"。
const LANE_BADGE = { talk: '🎙 口播', reverse: '🔍 拆片', persona: '🧑 数字人', cut: '✂ 轻剪' };
const LANE_FULL = { talk: '图形口播', reverse: '拆片分析', persona: '数字人出镜', cut: '轻剪辑' };
function laneBadgeHtml(j) {
  const lane = (j && j.lane) || 'drama';
  if (lane === 'drama') return '';
  const label = LANE_BADGE[lane] || esc(lane);
  const cls = LANE_BADGE[lane] ? ' ' + lane : '';
  return `<span class="job-badge lane${cls}" title="支路任务：${esc(LANE_FULL[lane] || lane)}（走 lanes 流水线，没有故事板 / 动态预览 / 合集）">${label}</span>`;
}
function jobCardHtml(j, isChild, childCount, collapsed, opts = {}) {
  const outName = outRelClean(j.output).split('/').pop();
  const plan = stagePlanLabel(j);
  const badge = isChild
    ? `<span class="job-badge sub" title="沿用主任务的产出目录，不新建 run 文件夹">↳ ${runKindLabel(j)}${plan ? ' · ' + esc(plan) : ''}</span>`
    : `<span class="job-badge main" title="该产出目录的主记录">主任务</span>`;
  const toggle = (!isChild && childCount)
    ? `<button class="job-toggle" onclick="${opts.toggleFn || 'toggleJobChildren'}('${j.id}')" title="折叠/展开该主任务下的分步与续跑任务">${collapsed ? '▸ 展开' : '▾ 收起'} ${childCount} 个子任务</button>`
    : '';
  const checkbox = (opts.check !== false && j.status !== 'running')
    ? `<input type="checkbox" class="job-check" data-id="${j.id}" ${_selectedJobIds.has(j.id) ? 'checked' : ''} onchange="onJobCheckChange(this)" style="width:16px;height:16px;cursor:pointer;flex-shrink:0;">`
    : '';
  return `
    <div class="job-card${isChild ? ' child' : ''}">
      ${checkbox}
      <div class="job-status ${j.status}">${j.status === 'running' ? '⟳' : j.status === 'done' ? '✓' : '✗'}</div>
      <div class="job-info">
        <div class="job-title">${laneBadgeHtml(j)}${badge}${j.novel_title ? `<span class="job-novel" title="小说名（取自大纲 source）">📖 ${esc(j.novel_title)}</span>` : ''}<span class="job-id">${j.id}</span></div>
        <div class="job-meta">${j.started_at} · ${j.status === 'done' ? '完成' : j.status === 'running' ? '运行中...' : j.status === 'cancelled' ? '已取消' : '失败'}${_jobHealthBadge(j.health)}</div>
        ${outName ? `<div class="job-meta" style="margin-top:3px;">📁 ${esc(outName)}${isChild ? ' · <span title="报告/合集是产出目录级共享文件，主任务与所有子任务打开的是同一份">与主任务共用同一目录</span>' : (childCount ? ` · <span title="含分步/续跑子任务">含 ${childCount} 个子任务</span>` : '')}</div>` : ''}
        ${_jobProgressLine(j)}
      </div>
      ${toggle}
      ${j.output ? outputLink(j.output, '/report.html', '📄 报告', 'btn btn-secondary btn-sm', j.report_ready) : ''}
      ${j.output ? outputLink(j.output, '/storyboard/board.html', '🖼 看板', 'btn btn-secondary btn-sm', j.board_ready) : ''}
      ${j.output ? outputLink(j.output, '/animatic/index.html', '🎞 动态预览', 'btn btn-secondary btn-sm', j.animatic_ready) : ''}
      ${j.output && j.episodes_ready !== false ? outputLink(j.output, '/frames/episodes.html', '🎬 合集', 'btn btn-secondary btn-sm', j.episodes_ready) : ''}
      ${(j.lane || 'drama') === 'drama' ? `<button class="btn btn-${j.fallback_enabled ? 'success' : 'secondary'} btn-sm" title="失败/取消后自动重启续跑（仅本任务）" onclick="toggleFallback('${j.id}', ${j.fallback_enabled ? 'false' : 'true'})">${j.fallback_enabled ? '🛡️ 兜底开' : '🛡️ 兜底'}</button>` : ''}
      ${((j.lane || 'drama') === 'drama' && (j.status === 'error' || j.status === 'cancelled')) ? `<button class="btn btn-primary btn-sm" onclick="restartJob('${j.id}', this)">🔄 重启</button>` : ''}
      ${(j.lane || 'drama') !== 'drama' ? `<a class="btn btn-secondary btn-sm" href="/lanes" target="_blank" rel="noopener" title="支路任务的重跑 / 清理在自己的工作台里做；主线重启会按短剧 ①~⑪ 重做，不能点">↗ 支路工作台</a>` : ''}
      ${j.status === 'running' ? `<button class="btn btn-danger btn-sm" onclick="stopJob('${j.id}')">⏹ 停止</button>` : ''}
      <button class="btn btn-secondary btn-sm" onclick="showJobDetail('${j.id}')">👁 详情</button>
      <button class="btn btn-secondary btn-sm" onclick="showJobLog('${j.id}')" title="实时查看该任务的执行日志（随任务推进自动刷新）">📋 日志</button>
      ${j.status !== 'running' ? `<button class="btn btn-secondary btn-sm" onclick="deleteJob('${j.id}')">🗑</button>` : ''}
    </div>`;
}
// P74：任务列表行的"上游健康"小标。只看有没有开闸/拦下，不展开指纹（那是详情页的事）。
// 没有数据时返回空串 —— 列表行不该为"全绿"这种常态占位置。
function _jobHealthBadge(h) {
  if (!h || typeof h !== 'object') return '';
  const opened = Number(h.opened || 0);
  const skipped = Number(h.skipped || 0);
  if (!opened && !skipped) return '';
  const parts = [];
  if (opened) parts.push('开闸 ' + opened + ' 处');
  if (skipped) parts.push('拦下 ' + skipped + ' 次');
  // P76：复查段（闸开时放出去验的那一段）的结局 —— 白跑一次 与 救回来了 差很远
  let probe = '';
  if (h.probe_ok === true) {
    parts.push('复查已过' + (h.probe_seg ? ' ' + h.probe_seg : ''));
  } else if (h.probe_ok === false) {
    probe = ' · <span class="job-health job-health-bad" title="闸开时放出去验的那一段' +
      (h.probe_seg ? '（' + esc(h.probe_seg) + '）' : '') +
      '仍然失败：这次不是误拦，剩下被拦的段确实该等上游恢复">🧯 复查未过</span>';
  }
  const tip = '本次 run 里有上游被同因熔断：' + parts.join('、') + '（详情页可看指纹与主机）';
  return ` · <span class="job-health" title="${esc(tip)}">🧯 ${esc(parts.join(' · '))}</span>` + probe;
}
function _toggleJobCollapse(jid) {
  if (_collapsedJobIds.has(jid)) _collapsedJobIds.delete(jid);
  else _collapsedJobIds.add(jid);
}
function toggleJobChildren(jid) {
  _toggleJobCollapse(jid);
  _jobsInteractUntil = Date.now() + 1500;   // 冻结轮询重绘，避免刚点完就被覆盖
  renderJobs(_lastJobsData, true);
}
function toggleRecentChildren(jid) {
  _toggleJobCollapse(jid);
  renderRecentJobs(_lastDashboardJobs, true);
}

// 通用分组：主任务为组头，子任务按开始时间升序挂在下面。
// 任务列表页与概览「最近任务」共用，保证两处的层级、徽标、目录、步骤、按钮完全一致。
// opts.sortBy = 'activity' 时按「组内最近活动」排序（概览用）；默认按主任务开始时间倒序（列表页用）。
// opts.limit > 0 时只保留前 N 组。
function buildJobGroups(jobs, opts = {}) {
  const byId = new Map(jobs.map(j => [j.id, j]));
  // 沿 parent_id 追溯到根主任务：父记录已删（孤儿）就自成一组；
  // 父记录本身又是子任务（异常链）时也一并挂到根下，不会被拆成独立顶层或凭空消失。
  // seen 防脏数据成环。
  const rootOf = (j) => {
    const seen = new Set([j.id]);
    let cur = j;
    while (cur.parent_id && byId.has(cur.parent_id) && !seen.has(cur.parent_id)) {
      seen.add(cur.parent_id);
      cur = byId.get(cur.parent_id);
    }
    return cur;
  };
  const buckets = new Map();
  jobs.forEach(j => {
    const root = rootOf(j);
    if (!buckets.has(root.id)) buckets.set(root.id, { main: root, kids: [] });
    if (j.id !== root.id) buckets.get(root.id).kids.push(j);
  });
  const groups = Array.from(buckets.values()).map(g => {
    g.kids.sort((a, b) => String(a.started_at || '').localeCompare(String(b.started_at || '')));
    const latest = g.kids.reduce((m, k) => {
      const t = String(k.started_at || '');
      return t > m ? t : m;
    }, String(g.main.started_at || ''));
    return { main: g.main, kids: g.kids, latest };
  });
  // 列表页按主任务开始时间倒序；概览可按组内最近活动改排
  groups.sort((a, b) => String(b.main.started_at || '').localeCompare(String(a.main.started_at || '')));
  if (opts.sortBy === 'activity') groups.sort((a, b) => b.latest.localeCompare(a.latest));
  if (opts.limit > 0) groups.length = Math.min(groups.length, opts.limit);
  return groups;
}
function renderJobGroupedHtml(groups, opts = {}) {
  return groups.map(({ main, kids }) => {
    const collapsed = _collapsedJobIds.has(main.id);
    // 折叠只切 display，子任务 DOM 仍在：全选/勾选状态不会被折叠动作清掉
    const childHtml = kids.length
      ? `<div class="job-children" data-parent="${main.id}" style="${collapsed ? 'display:none;' : ''}">${kids.map(k => jobCardHtml(k, true, 0, false, opts)).join('')}</div>`
      : '';
    return jobCardHtml(main, false, kids.length, collapsed, opts) + childHtml;
  }).join('');
}
function renderJobs(jobs, force = false) {
  const sig = jobsListSignature(jobs);
  // 数据未变、或用户正在列表内交互 → 本轮跳过重绘（签名不落盘，下一轮仍会补上）
  if (!force && (sig === _lastJobsSig || Date.now() < _jobsInteractUntil)) return;
  _lastJobsSig = sig;
  _lastJobsData = jobs || [];
  const el = document.getElementById('jobsList');
  if (!el) return;
  const prevScroll = el.scrollTop;   // 重绘后恢复，否则每次刷新都被弹回列表顶部
  if (!jobs.length) {
    el.innerHTML = '<div class="empty"><div class="empty-icon">📭</div><div>还没有任务</div></div>';
    el.scrollTop = 0;
    updateJobsHint(jobs);
    syncJobSelection();
    return;
  }
  updateJobsHint(jobs);
  el.innerHTML = renderJobGroupedHtml(buildJobGroups(jobs), { check: true, toggleFn: 'toggleJobChildren' });
  el.scrollTop = prevScroll;
  syncJobSelection();
}
// 折叠的子任务 DOM 仍在（为了保留勾选状态），但不应参与全选 / 批量删除，
// 否则「全选」会顺手删掉用户当前看不见的子任务。
function _jobCheckHidden(c) {
  const box = c.closest ? c.closest('.job-children') : null;
  return !!(box && box.style.display === 'none');
}
function visibleJobChecks() {
  return Array.from(document.querySelectorAll('#jobsList .job-check')).filter(c => !_jobCheckHidden(c));
}
// 同步全选框与「删除选中」按钮状态
function syncJobSelection() {
  const all = Array.from(document.querySelectorAll('#jobsList .job-check'));
  const checks = all.filter(c => !_jobCheckHidden(c));
  const selAll = document.getElementById('selectAll');
  const btn = document.getElementById('deleteSelectedBtn');
  // 已被删除、或状态变成 running（不再可勾选）的任务从记忆里清掉。
  // 这里按全部 DOM（含折叠隐藏项）判断存在性，避免折叠一次就丢掉已勾选记录。
  const visible = new Set(all.map(c => c.dataset.id));
  for (const id of Array.from(_selectedJobIds)) if (!visible.has(id)) _selectedJobIds.delete(id);
  const n = checks.filter(c => c.checked).length;
  if (selAll) {
    selAll.checked = checks.length > 0 && n === checks.length;
    selAll.indeterminate = n > 0 && n < checks.length;
  }
  if (btn) {
    btn.disabled = n === 0;
    btn.textContent = n > 0 ? `🗑 删除选中(${n})` : '🗑 删除选中';
  }
}
// 单个任务的勾选变化 → 写回持久状态（重绘后由 _selectedJobIds 恢复）
function onJobCheckChange(box) {
  if (box.checked) _selectedJobIds.add(box.dataset.id);
  else _selectedJobIds.delete(box.dataset.id);
  syncJobSelection();
}
// 全选 / 取消全选（只针对非运行任务）
function toggleSelectAll(box) {
  if (!box.checked) {
    // 取消全选要连折叠隐藏的一起清干净，避免留下看不见却仍会被删的选中项
    document.querySelectorAll('#jobsList .job-check').forEach(c => { c.checked = false; });
    _selectedJobIds.clear();
  } else {
    visibleJobChecks().forEach(c => {
      c.checked = true;
      _selectedJobIds.add(c.dataset.id);
    });
  }
  syncJobSelection();
}
// 选中主任务时，后端会连带删除它的整棵子任务树。确认框要提前算出实际会消失的记录数，
// 否则用户只勾了 1 条却悄悄删掉 5 条，列表看起来还像「主任务没删干净」。
function _cascadeChildIds(ids) {
  const all = _lastJobsData || [];
  const sel = new Set(ids);
  const kids = new Set();
  const queue = ids.slice();
  while (queue.length) {
    const cur = queue.shift();
    all.forEach(j => {
      if ((j.parent_id || '') === cur && !sel.has(j.id) && !kids.has(j.id)) {
        kids.add(j.id);
        queue.push(j.id);
      }
    });
  }
  return Array.from(kids);
}
// 删除选中的任务（运行中任务会被停止而非删除）
async function deleteSelectedJobs() {
  const ids = visibleJobChecks().filter(c => c.checked).map(c => c.dataset.id);
  if (!ids.length) return;
  const kids = _cascadeChildIds(ids);
  const msg = kids.length
    ? `确定删除选中的 ${ids.length} 个任务吗？\n\n选中的主任务会连带删除其 ${kids.length} 个分步/续跑子任务，共 ${ids.length + kids.length} 条记录。\n运行中的任务只停止并保留记录。`
    : `确定删除选中的 ${ids.length} 个任务吗？`;
  if (!confirm(msg)) return;
  try {
    const res = await fetch(API + '/api/jobs', {
      method: 'DELETE',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ids })
    });
    const d = await res.json();
    if (!res.ok) throw new Error(d.error || '删除失败');
    const parts = [];
    if (d.deleted) parts.push(`删除 ${d.deleted} 个`);
    if (d.cascade) parts.push(`连带删除 ${d.cascade} 个子任务`);
    if (d.cancelled) parts.push(`停止 ${d.cancelled} 个运行中`);
    [...ids, ...kids].forEach(id => _selectedJobIds.delete(id));
    toast(parts.length ? parts.join('，') : '操作成功');
    refreshJobs();
  } catch (e) {
    toast('删除失败: ' + e.message, 'error');
  }
}
// 清空全部任务（运行中先停止，其余删除）
async function clearAllJobs() {
  // P79：清空按当前范围走。以前只有一个「清空全部」，在剧情短剧页点下去会把
  // 口播/拆片那上百条记录一起删掉 —— 那是另一个工作台的账，删了界面上找不回来。
  const scope = jobScope();
  const scopeText = scope === 'all' ? '全部支路的所有任务' : '剧情短剧的任务（支路任务不动）';
  if (!confirm(`确定清空当前范围的任务吗？\n范围：${scopeText}\n仅删除「已完成/失败/已取消」的任务；运行中任务会保留并继续跑（不会因清空而被中断）。`)) return;
  try {
    const res = await fetch(API + '/api/jobs', {
      method: 'DELETE',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ clear_all: true, lane: scope })
    });
    const d = await res.json();
    if (!res.ok) throw new Error(d.error || '清空失败');
    const parts = [];
    if (d.deleted) parts.push(`删除 ${d.deleted} 个`);
    if (d.skipped_running) parts.push(`${d.skipped_running} 个运行中任务保留`);
    _selectedJobIds.clear();
    toast(parts.length ? '已清空：' + parts.join('，') : '已清空');
    refreshJobs();
  } catch (e) {
    toast('清空失败: ' + e.message, 'error');
  }
}

