// 由 index.html 拆出：六步向导 / 步进模式 / 向导状态常量
// 顶层函数保持全局，供 HTML 内联 onclick/onchange 调用

// ── 步进模式：细粒度逐节点提交（每节点一次 /api/run + resume，前端门控审阅）──
function getMode() {
  const el = document.querySelector('input[name="runMode"]:checked');
  return el ? el.value : 'auto';
}

async function submitStepJob() {
  const text = document.getElementById('novelText').value.trim();
  const outlineData = window._outlineData;
  const btn = document.getElementById('runBtn');
  if (btn) { btn.disabled = true; btn.textContent = '⏳ 初始化...'; }
  let _started = false; // 提交成功后保持按钮禁用，由 pollJob 在任务结束时恢复；仅失败时在这里回滚
  document.getElementById('progressCard').style.display = 'block';
  _resetProgressLog('正在以步进模式提交（先建目录 + ①大纲）...');
  try {
    const res = await fetch(API + '/api/run', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(Object.assign({}, collectRunParams(), {
        novel_text: text,
        outline_data: outlineData,
        mode: 'step',
        stage_plan: ['project'],
      })),
    });
    const data = await res.json();
    if (data.error) throw new Error(data.error);
    _stepMode = true;
    toast('已进入步进模式：先生成①大纲，之后每步确认后继续', 'ok');
    _resetProgressLog('步进模式：①大纲生成中，完成后点「继续下一步」逐节点推进。');
    const jr = await fetch(API + '/api/job/' + data.id);
    const job = await jr.json();
    // 步进模式的进度主视图放在「新建任务」页：progressLog 刷实时步骤、
    // runStepBar 刷 12 个节点圆点、本步结束后 runStepActions 给出下一步入口。
    // 以前只调 _wizWatch()，它渲染的 DOM 只存在于任务详情弹窗里，
    // 导致新建任务页永远停在一句静态提示，既看不到进度也没有「继续下一步」。
    currentJobId = data.id;
    const _sb = document.getElementById('stopRunBtn');
    if (_sb) { _sb.style.display = ''; _sb.disabled = false; _sb.textContent = '⏹ 停止任务'; }
    renderStepStepper(job);
    pollJob(data.id);
    // 任务已在跑：按钮保持禁用，文案交给 pollJob/updateProgress 维护；这里只兜底设一次。
    _started = true;
    if (btn) { btn.disabled = true; btn.textContent = '⏳ 运行中...'; }
    // 详情弹窗若正打开，仍用原有内联面板同步显示
    if (document.getElementById('wizProgressHead')) _wizWatch(data.id, 'project');
  } catch (e) {
    toast('步进启动失败: ' + e.message, 'error');
  } finally {
    // 仅启动失败时回滚按钮；成功提交后必须保持禁用，直到 pollJob 收到 done/error/cancelled 才恢复。
    // 否则任务在跑、按钮却可点，用户再点一次会提交第二个任务。
    if (!_started && btn) { btn.disabled = false; btn.textContent = '🚀 开始制作'; }
  }
}

// ── 六步向导：每步独立运行（stage_plan 门控），产物落同一 run 目录 ─────
// 语义：点某一步的 ▶ 只会跑「这一步」，不会连带后续；其余阶段在步骤列表里记为「(阶段跳过)」。
// 依赖：后一步要吃前一步的产物，前置产物缺失时该步会报错（提示见每步 title）。
const WIZ_STAGES = [
  { key: 'project',    label: '① 项目',  hint: '只跑该阶段，不连带后续', dep: '① 读取大纲 + 制作参数（无产物依赖）', match: s => /^①/.test(s.name) },
  { key: 'script',     label: '⑤ 剧本',  hint: '只跑该阶段，不连带后续', dep: '④ 需要 ① 的 outline.json', match: s => /^④/.test(s.name) },
  { key: 'assets',     label: '②③④ 素材', hint: '只跑该阶段，不连带后续', dep: '②③④ 需要 ⑤ 剧本/角色产物', match: s => /^[②③④]/.test(s.name) },
  { key: 'storyboard', label: '⑥⑦ 分镜', hint: '只跑该阶段，不连带后续', dep: '⑥⑦ 需要素材与场景图', match: s => /^[⑥⑦]/.test(s.name) },
  { key: 'generate',   label: '⑧⑩⑨ 生成', hint: '顺序：关键帧→漂移检测→视频', dep: '⑧⑩⑨ 需要 board.json 与角色圣经卡', match: s => /^(⑧关键帧|⑨|⑩)/.test(s.name) },
  { key: 'assembly',   label: '⑪⑫ 拼接', hint: '只跑该阶段，不连带后续', dep: '⑪⑫ 需要已生成的分段视频', match: s => /^[⑪⑫]/.test(s.name) },
];

// 步进模式：细粒度节点（每个节点一个可单独审阅/重跑的闸门，对应后端 stage_plan 细粒度 key）
// ★ match 必须匹配「磁盘上真实写入的步骤名前缀」，不是节点 label 的编号。
// 步骤编号曾整体重排（圣经卡 ⑥→③ 前移，其后各阶段顺延），PIPELINE 的 Step label
// 改了，但部分 step name 仍是旧前缀（如圣经卡内部的 ⑥锚点串/⑥服化道/⑥群体/
// ⑥出图引擎自检）。旧 match 按 label 编号写，整段错位：圣经卡跑完 ③* 步骤却被
// art(/^③/) 当成「④美术已完成」，用户看到实心圆点但美术内容根本没生成。
// 自测 selftest_step_progress.mjs 锁住每类真实步骤名的归属，防止再错位。
const STEP_NODES = [
  { key: 'project',        label: '① 大纲',   match: s => /^(①|⓪)/.test(s.name) },
  { key: 'characters',     label: '② 角色',   match: s => /^②/.test(s.name) },
  // 圣经卡阶段：新前缀 ③*（圣经卡/gen/ten-view/设定/十视图补跑后自检/角色生成已取消）
  // + 旧前缀残留 ⑥锚点串/⑥服化道校验/⑥群体/⑥出图引擎自检；⑥站位属站位节点，不含在此。
  { key: 'assets_chars',   label: '③ 圣经卡', match: s => /^(③|⑥(锚点串|服化道|群体|出图引擎))/.test(s.name) },
  { key: 'art',            label: '④ 美术',   match: s => /^④/.test(s.name) },
  { key: 'script',         label: '⑤ 剧本',   match: s => /^⑤/.test(s.name) },
  { key: 'storyboard_pre', label: '⑥ 站位',   match: s => /^⑥站位/.test(s.name) },
  { key: 'storyboard',     label: '⑦ 分镜',   match: s => /^⑦/.test(s.name) },
  { key: 'keyframes',      label: '⑧ 关键帧', match: s => /^(⑧关键帧|⑨关键帧)/.test(s.name) },
  { key: 'qc',             label: '⑩ 漂移',   match: s => /^⑩/.test(s.name) },
  { key: 'videos',         label: '⑨ 视频',   match: s => /^⑨视频/.test(s.name) },
  { key: 'concat',         label: '⑪ 合集',   match: s => /^⑪/.test(s.name) },
  { key: 'finalize',       label: '⑫ 成片',   match: s => /^⑫/.test(s.name) },
];
let _stepMode = false;

function stepOutputLinks(key, outputRel) {
  if (!outputRel) return '';
  const map = {
    // ⑧报告 是无条件步骤，第一步跑完 report.html 就已存在：把报告链接一并给出，
    // 免得步进首步只能看到大纲、想看整体进度还得切到任务列表。
    project:       [['/outline/outline.json', '大纲'], ['/report.html', '报告']],
    characters:    [['/characters/cast.json', '角色卡'], ['/report.html', '报告']],
    // 美术质检门就在 art-report.html 里：以前只给 art.json，想看「✗ 几项未过」
    // 得自己拼路径。重跑本步后 ⑧报告 会重渲染，点这个就能直接核对修补结果。
    art:           [['/art/art.json', '美术设定'], ['/art/art-report.html', '美术质检报告']],
    assets_chars:  [['/report.html', '角色圣经卡报告']],
    script:        [['/script/script.json', '剧本']],
    // 站位报告是可交互的（拖拽改位/改朝向/实时质量门），比裸 staging.json 有用得多。
    // ⑤完成时就地渲染（pipeline_steps._render_staging_report_quiet），这里直接给入口。
    storyboard_pre:[['/staging/staging-report.html', '站位报告'], ['/staging/staging.json', '站位 JSON']],
    storyboard:    [['/storyboard/board.json', '分镜板'], ['/storyboard/storyboard-report.html', '分镜报告']],
    keyframes:     [['/report.html', '关键帧报告']],
    videos:        [['/frames/episodes.html', '合集视频']],
    qc:            [['/qc-report.html', '漂移报告']],
    concat:        [['/frames/episodes.html', '合集视频']],
    finalize:      [['/report.html', '成片报告'], ['/final/episodes.html', '成片播放']],
  };
  const m = map[key] || [];
  return m.map(([p, t]) => outputLink(outputRel, p, t, 'btn btn-secondary btn-sm', true)).join(' ');
}

// 新建任务页进度卡里的 12 节点圆点（id 前缀 runDot-，与详情弹窗的 wizDot- 不冲突）
// P65：每个节点右下角补一个"本节点累计耗时"（id runDur-/wizDur-），由台账的
// beat_span 汇总而来。圆点只回答"跑没跑过"，这里回答"跑了多久"——两件事都得有，
// 否则用户看到 12 个绿点，仍然不知道时间花在哪一步。
function _runStepBarHtml() {
  return STEP_NODES.map((st, i) => `
    <span title="${st.label}" style="display:flex;flex-direction:column;gap:2px;border:1px solid var(--border);border-radius:6px;padding:4px 8px;background:var(--surface2);">
      <span style="display:flex;align-items:center;gap:4px;">
        <span id="runDot-${st.key}">${_wizDotHtml('pending')}</span>
        <span style="font-size:11px;">${i + 1}. ${st.label}</span>
      </span>
      <span id="runDur-${st.key}" style="font-size:10px;color:var(--text2);line-height:1;min-height:10px;font-variant-numeric:tabular-nums;"></span>
    </span>`).join('');
}

function _fmtNodeDur(v) {
  const n = Number(v || 0);
  if (!n) return '';
  if (n >= 3600) return (n / 3600).toFixed(1) + 'h';
  if (n >= 60) return Math.floor(n / 60) + 'm' + String(Math.round(n % 60)).padStart(2, '0') + 's';
  return n.toFixed(n >= 10 ? 0 : 1) + 's';
}

// 一个节点下所有步骤的台账时长之和（同一 run 目录下多个任务合并，重复名只算一次最大值，
// 因为重跑会让同名步骤出现多次，累加会把 3 次重试算成 3 倍耗时）。
function _nodeDurOf(steps, node) {
  const seen = new Map();
  (steps || []).forEach(s => {
    if (!s || !node.match(s)) return;
    const v = Number(s.beat_span || 0);
    if (!v) return;
    const k = s.name || '';
    seen.set(k, Math.max(seen.get(k) || 0, v));
  });
  let sum = 0;
  seen.forEach(v => { sum += v; });
  return sum;
}

function renderStepStepper(job) {
  const bar = document.getElementById('wizBar');
  const runBar = document.getElementById('runStepBar');
  if ((!bar && !runBar) || !job) return;
  _wizCtx = { jid: job.id, outputRel: job.output || job.output_rel || '' };
  if (bar) {
    bar.innerHTML = STEP_NODES.map((st, i) => `
      <div id="wizCard-${st.key}" title="点 ▶ 只跑该步，不连带后续"
           style="display:flex;flex-direction:column;gap:2px;border:1px solid var(--border);border-radius:6px;padding:6px 10px;background:var(--surface2);">
        <span style="display:flex;align-items:center;gap:6px;">
          <span id="wizDot-${st.key}">${_wizDotHtml('pending')}</span>
          <span style="font-size:12px;">${i + 1}. ${st.label}</span>
          <button class="btn btn-secondary btn-sm" style="font-size:11px;padding:2px 8px;"
                  onclick="runWizardStage('${job.id}','${st.key}',this)">▶</button>
        </span>
        <span id="wizDur-${st.key}" style="font-size:10px;color:var(--text2);line-height:1;min-height:10px;font-variant-numeric:tabular-nums;"></span>
      </div>`).join('');
    // 详情弹窗步进区：在 12 节点上方放「当前进度 + 继续下一步」入口。
    // 以前这里只有一句静态提示、没有按钮，用户看不出进行到哪步、也找不到下一步入口。
    let nextBox = document.getElementById('wizNextBox');
    if (!nextBox) {
      nextBox = document.createElement('div');
      nextBox.id = 'wizNextBox';
      nextBox.style.cssText = 'margin:0 0 10px;padding:8px 10px;border:1px solid var(--border);border-radius:8px;background:var(--surface2);';
      nextBox.innerHTML = '<span style="font-size:12px;color:var(--text2);">正在汇总本 run 各步骤进度…</span>';
      bar.parentNode.insertBefore(nextBox, bar);
    }
    // 若进度框已存在（重开详情），先重置占位，随后由 _wizRefreshStepDots 填真值。
    else nextBox.innerHTML = '<span style="font-size:12px;color:var(--text2);">正在汇总本 run 各步骤进度…</span>';
  }
  const msg = document.getElementById('wizMsg');
  if (msg) msg.textContent = '步进模式：每步跑完会停下来，确认成果后点「继续下一步」（或任意节点 ▶ 单跑）。';
  if (runBar) {
    runBar.style.display = 'flex';
    runBar.innerHTML = _runStepBarHtml();
    runBar.dataset.built = 'run';
  }
  _wizRefreshStepDots();
}

let _runBarLast = 0;
function _renderRunStepBar(job, force) {
  const bar = document.getElementById('runStepBar');
  if (!bar) return;
  if (!_isStepJob(job)) { bar.style.display = 'none'; return; }
  if (bar.style.display === 'none' || !bar.dataset.built) {
    bar.style.display = 'flex';
    bar.innerHTML = _runStepBarHtml();
    bar.dataset.built = 'run';
  }
  // 圆点取自同一 run 目录下所有任务的合并步骤；2.5s 节流，避免 1.5s 轮询重复拉列表
  const now = Date.now();
  if (!force && now - _runBarLast < 2500) return;
  _runBarLast = now;
  _wizRefreshStepDots();
}

// 本步结束后，在「新建任务」页进度卡里直接给出下一步操作入口
function _renderRunStepActions(job) {
  const box = document.getElementById('runStepActions');
  if (!box) return;
  if (!_isStepJob(job)) { box.innerHTML = ''; return; }
  const plan = job.stage_plan || [];
  // 当前节点 = stage_plan 里点名的最后一个细粒度节点（倒序找，兼容粗粒度别名）
  let key = 'project';
  for (let i = STEP_NODES.length - 1; i >= 0; i--) {
    if (plan.includes(STEP_NODES[i].key)) { key = STEP_NODES[i].key; break; }
  }
  const st = STEP_NODES.find(s => s.key === key) || STEP_NODES[0];
  const isLast = key === STEP_NODES[STEP_NODES.length - 1].key;
  const out = job.output_rel || job.output || '';
  // Windows 绝对路径的反斜杠会破坏 onclick 里的 JS 字符串，统一成正斜杠
  const outDir = String(job.output_dir || '').replace(/\\/g, '/').replace(/'/g, "\\'");
  const ok = job.status === 'done';
  // 表单与本步任务落库配置的差异：以前改了单集时长却看不见任何反馈，
  // 这里把「改了什么 / 两种重跑分别会做什么」直接写在进度卡上。
  const _formSec = parseInt(document.getElementById('episodeSeconds')?.value, 10) || 120;
  const _formEps = parseInt(document.getElementById('episodes')?.value, 10) || 5;
  const _jobCfg = job.config || {};
  // 真值优先：job.params 是后端按「产物 > run 快照 > 任务记录」解析出来的，
  // 分步任务的 job.config 可能只是全局默认值（5 集 / 120 秒），照它算差异会误报。
  const _pEff = (job.params && Array.isArray(job.params.fields))
    ? job.params.fields.reduce((m, f) => (m[f.key] = f.value, m), {}) : {};
  const _jobSec = Number(_pEff.episode_seconds || _jobCfg.default_episode_seconds || 0);
  const _jobEps = Number(_pEff.episodes || _jobCfg.default_episodes || 0);
  const _diff = [];
  if (_jobSec && _jobSec !== _formSec) _diff.push(`单集时长 ${_jobSec}s → ${_formSec}s`);
  if (_jobEps && _jobEps !== _formEps) _diff.push(`集数 ${_jobEps} → ${_formEps}`);
  const paramHint = _diff.length
    ? `<div style="font-size:12px;line-height:1.7;color:var(--warn,#e6a700);margin-bottom:8px;">⚠️ 表单参数已变（${esc(_diff.join('、'))}）。点「重跑本步」${key === 'project' ? '会把新参数写回大纲、下游按新时长重算；要连剧情一起重做，点「按新参数重生成大纲」' : '会按新参数重跑本阶段（下游产物按新参数计算）'}。</div>`
    : (key === 'project'
        ? `<div style="font-size:12px;line-height:1.7;color:var(--text2);margin-bottom:8px;">「重跑本步」沿用剧情、按当前表单参数刷新大纲口径并自动补登生成难点；「按新参数重生成大纲」会重新调用对话模型改写剧情，后续步骤需重跑。</div>`
        : '');
  const head = ok
    ? `本步「${st.label}」已完成，等待你确认。上方进度只记录本次实际跑过的步骤；网关监控里的调用到此为止是正常的，点「继续下一步」才会发起下一批调用。`
    : `本步「${st.label}」${job.status === 'cancelled' ? '已取消' : '未完成'}，可重跑本步或打开任务详情查看错误。`;
  // 美术步专属：把「重跑本步会先修质检门」写明，省得用户以为重跑只是把同一份坏报告再刷一遍
  const artHint = key === 'art'
    ? '<div style="font-size:12px;line-height:1.7;color:var(--text2);margin-bottom:8px;">🛠 重跑本步会先自动修补美术质检未过项并复检（禁人 / 全英文 / 尺度 / 白底），全绿后才出图；仍有未过项会阻断下游并在任务详情里列出。</div>'
    : '';
  box.innerHTML = `
    <div style="border:1px solid var(--border);border-radius:8px;padding:10px;background:var(--surface2);">
      <div style="font-size:12px;line-height:1.7;color:var(--text2);margin-bottom:8px;">${esc(head)}</div>
      ${artHint}
      ${paramHint}
      <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
        ${ok ? (isLast
          ? `<span style="font-size:12px;color:var(--ok,#3d8b4f);">🎉 已到最后一步（⑫成片），全部完成</span>`
          : `<button class="btn btn-primary btn-sm" onclick="nextStep('${key}')">✅ 确认，继续下一步 ▶</button>`) : ''}
        <button class="btn btn-secondary btn-sm" onclick="runWizardStage('${job.id}','${key}',null)">${key === 'project' ? '✏️ 重跑本步（沿用剧情）' : '✏️ 重跑本步'}</button>
        ${key === 'project' ? `<button class="btn btn-secondary btn-sm" onclick="rerunStepRegen('${job.id}','${key}')">🔄 按新参数重生成大纲</button>` : ''}
        ${outDir ? `<button class="btn btn-secondary btn-sm" onclick="runStepFullFromHere('${outDir}')">⏩ 从此步起转全自动</button>` : ''}
        <button class="btn btn-secondary btn-sm" onclick="showJobDetail('${job.id}')">👁 本步任务详情</button>
        ${stepOutputLinks(key, out)}
      </div>
    </div>`;
}

// 产出目录的统一比较口径（Windows 上是反斜杠，还可能有尾斜杠）
function _normOut(p) { return String(p || '').replace(/\\/g, '/').replace(/\/+$/, ''); }

// 合并「同一 run 目录下所有任务」的步骤，并给每一步打上来源戳（_jid / _at）。
// ★ 为什么必须带戳：向导每次单步重跑都会新建一条任务记录，老记录不会消失。
//   入口若只按「任一失败即失败」汇总，历史上任何一次失败都会把节点永久钉在 ✗ 上
//   （实测：①大纲 一次「沿用」形态不合格失败后，后续每一步都重跑成功，节点仍显示 ✗）。
//   带上来源后 _wizStatusOf 可以「以最近一次真正跑过该步骤的任务为准」。
async function _fetchRunSteps() {
  if (!_wizCtx || !_wizCtx.outputRel) return [];
  const want = _normOut(_wizCtx.outputRel);
  let merged = [];
  try {
    // P79：六步向导只服务剧情短剧，但这里按产出目录筛，一条都不能少 → 显式要全量，
    // 免得哪天默认口径变成只 drama/只某支路时，节点圆点突然少一批兄弟任务。
    const res = await fetch(API + '/api/jobs?with_steps=1&durs=1&lane=all');
    const jobs = await res.json();
    (jobs || []).filter(j => _normOut(j.output) === want).forEach(j => {
      // 已结束的任务里可能残留 running 步骤（取消/崩溃时没来得及收尾）→ 降级为 cancelled，
      // 否则完成度会永远停在「运行中」。
      const live = j.status === 'running';
      const at = j.started_at || j.finished_at || '';
      (j.steps || []).forEach(s => merged.push(Object.assign(
        {},
        (!live && s.status === 'running') ? { name: s.name, status: 'cancelled' } : s,
        { _jid: j.id || '', _at: at })));
    });
  } catch (_) { /* 网络抖动：下面退回当前任务自身的步骤，取不到就保留旧点 */ }
  if (!merged.length) {
    try {
      const r = await fetch(API + '/api/job/' + _wizCtx.jid);
      const j = await r.json();
      merged = (j.steps || []).map(s => Object.assign({}, s, { _jid: j.id || '', _at: j.started_at || '' }));
    } catch (_) {}
  }
  return merged;
}

async function _wizRefreshStepDots() {
  if (!_wizCtx || !_wizCtx.outputRel) return;
  const merged = await _fetchRunSteps();
  STEP_NODES.forEach(st => {
    const html = _wizDotHtml(_wizStatusOf(merged, st));
    const el = document.getElementById('wizDot-' + st.key);
    if (el) el.innerHTML = html;
    const el2 = document.getElementById('runDot-' + st.key);
    if (el2) el2.innerHTML = html;
    const dur = _fmtNodeDur(_nodeDurOf(merged, st));
    const d1 = document.getElementById('wizDur-' + st.key);
    if (d1) d1.textContent = dur ? '⏱ ' + dur : '';
    const d2 = document.getElementById('runDur-' + st.key);
    if (d2) d2.textContent = dur ? '⏱ ' + dur : '';
  });
  // 圆点状态刷新后同步刷新「当前进度 + 继续下一步」，避免两者口径分叉。
  const nextBox = document.getElementById('wizNextBox');
  if (nextBox) nextBox.innerHTML = stepNextBoxHtml(stepProgressOf(merged), _wizCtx.jid);
}

function nextStep(currentKey) {
  const i = STEP_NODES.findIndex(s => s.key === currentKey);
  if (i < 0 || i + 1 >= STEP_NODES.length) {
    toast('已是最后一步（⑫成片），全部完成 🎉', 'ok');
    return;
  }
  runWizardStage(_wizCtx ? _wizCtx.jid : '', STEP_NODES[i + 1].key, null);
}

async function runStepFullFromHere(outputDir) {
  // 步进 → 全自动：从当前目录 resume 跑完剩余所有阶段（含 ⑫成片）
  try {
    const res = await fetch(API + '/api/run', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ output_dir: outputDir, resume: true }),
    });
    const d = await res.json();
    if (!res.ok && !d.id) throw new Error(d.error || '启动失败');
    toast('已从本步起转全自动跑完剩余阶段（任务 ' + d.id + '）', 'ok');
    if (d.id) { _wizWatch(d.id, 'assembly'); refreshJobs(); }
  } catch (e) { toast('转全自动失败: ' + e.message, 'error'); }
}

let _wizCtx = null;      // { jid, outputRel }
let _wizTimer = null;    // 阶段任务轮询定时器
let _wizStageJob = null; // 当前正在盯的阶段任务 id

// 单条任务内、某个节点的状态（不再跨任务混合）
function _wizGroupStatus(steps) {
  if (!steps || !steps.length) return 'pending';
  if (steps.some(s => s.status === 'running')) return 'running';
  if (steps.some(s => s.status === 'fail' || s.status === 'error' || s.status === 'timeout')) return 'fail';
  if (steps.some(s => s.status === 'ok' || s.status === 'warn')) return 'done';
  if (steps.every(s => s.status === 'skip')) return 'skip';
  return 'pending';
}

// 节点状态 = 「最近一次真正跑过该节点的任务」的结果。
// 先把合并后的步骤按来源任务分组，按任务开始时间从新到旧找：第一条「真跑过」的记录说了算。
// 阶段跳过 / 只留了 cancelled 记录的旧任务不算「跑过」，继续往更早的任务回看——
// 否则「重跑本步」成功后，节点会被历史失败记录或本次 skip 卡在 ✗ / 灰色上。
function _wizStatusOf(steps, stage) {
  const hits = (steps || []).filter(stage.match);
  if (!hits.length) return 'pending';
  const groups = new Map();
  hits.forEach(s => {
    const k = s._jid || '__self__';
    if (!groups.has(k)) groups.set(k, { at: s._at || '', steps: [] });
    const g = groups.get(k);
    g.steps.push(s);
    if ((s._at || '') > g.at) g.at = s._at || '';
  });
  const ordered = Array.from(groups.values()).sort((a, b) => (a.at < b.at ? 1 : a.at > b.at ? -1 : 0));
  let firstSkip = null;
  for (const g of ordered) {
    const st = _wizGroupStatus(g.steps);
    if (st === 'skip') { if (!firstSkip) firstSkip = 'skip'; continue; }
    if (st === 'pending') continue;
    return st;
  }
  return firstSkip || (ordered.length ? _wizGroupStatus(ordered[0].steps) : 'pending');
}

// 从合并后的 run 步骤算出「当前进度」：跑到哪步、下一步该跑哪步。
// 抽成纯函数供 selftest_step_progress.mjs 直测，避免只做源码字符串断言漏运行时错。
// activeIdx = 第一个未完成（pending/fail/running）的节点；它前面的节点都已完成。
function stepProgressOf(merged) {
  const statuses = STEP_NODES.map(st => _wizStatusOf(merged, st));
  let activeIdx = -1;
  for (let i = 0; i < statuses.length; i++) {
    if (statuses[i] === 'pending' || statuses[i] === 'fail' || statuses[i] === 'running') { activeIdx = i; break; }
  }
  const doneCount = statuses.filter(s => s === 'done' || s === 'skip').length;
  return {
    statuses, doneCount, activeIdx,
    activeKey: activeIdx >= 0 ? STEP_NODES[activeIdx].key : null,
    activeLabel: activeIdx >= 0 ? STEP_NODES[activeIdx].label : null,
    activeStatus: activeIdx >= 0 ? statuses[activeIdx] : 'done',
    prevKey: activeIdx > 0 ? STEP_NODES[activeIdx - 1].key : null,
    prevLabel: activeIdx > 0 ? STEP_NODES[activeIdx - 1].label : null,
    allDone: activeIdx < 0,
  };
}

// 详情弹窗步进区的「当前进度 + 继续下一步」入口。返回 HTML，供渲染与自测共用。
// jid 必须传：详情弹窗里 _wizCtx.jid 是主任务 id，nextStep 用它启动下一阶段任务。
function stepNextBoxHtml(progress, jid) {
  if (!progress) return '';
  if (progress.allDone) {
    return '<div style="font-size:12px;color:var(--ok,#3d8b4f);">🎉 全部 12 步已完成</div>';
  }
  const j = String(jid || '').replace(/'/g, "\\'");
  const act = progress.activeLabel || '';
  const prev = progress.prevLabel || '（起点）';
  if (progress.activeStatus === 'fail') {
    return `<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;font-size:12px;">
      <span>⚠️ 已完成到 <b>${esc(prev)}</b> · 当前 <b style="color:var(--danger,#ff7675);">${esc(act)}</b> 失败，需重跑</span>
      <button class="btn btn-warning btn-sm" onclick="runWizardStage('${j}','${progress.activeKey}',this)">🔄 重跑本步</button>
    </div>`;
  }
  if (progress.activeStatus === 'running') {
    return `<div style="font-size:12px;color:var(--primary,#4a7dff);">◉ 已完成到 <b>${esc(prev)}</b> · <b>${esc(act)}</b> 运行中，等本步结束再继续</div>`;
  }
  return `<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;font-size:12px;">
    <span>已完成 <b>${progress.doneCount}/12</b> 步：<b>${esc(prev)}</b> · 下一步 <b style="color:var(--accent2);">${esc(act)}</b></span>
    <button class="btn btn-primary btn-sm" onclick="nextStep('${progress.prevKey || ''}')">✅ 继续下一步 ▶</button>
    <button class="btn btn-secondary btn-sm" onclick="runWizardStage('${j}','${progress.activeKey}',this)">▶ 只跑 ${esc(act)}</button>
  </div>`;
}

function _wizDotHtml(status) {
  const map = {
    done:    ['●', 'var(--ok,#3d8b4f)', '已完成'],
    running: ['◉', 'var(--primary,#4a7dff)', '运行中'],
    fail:    ['✕', 'var(--danger,#ff7675)', '有失败步骤'],
    skip:    ['◐', 'var(--text2)', '已跳过'],
    pending: ['○', 'var(--warning,#c9a227)', '未运行'],
  };
  const [ch, color, tip] = map[status] || map.pending;
  return `<span title="${tip}" style="color:${color};font-weight:700;">${ch}</span>`;
}

function _wizRenderCards() {
  const bar = document.getElementById('wizBar');
  if (!bar) return;
  bar.innerHTML = WIZ_STAGES.map(st => `
    <div id="wizCard-${st.key}" title="${st.dep}"
         style="display:flex;flex-direction:column;gap:2px;border:1px solid var(--border);border-radius:6px;padding:6px 10px;background:var(--surface2);">
      <span style="display:flex;align-items:center;gap:6px;">
        <span id="wizDot-${st.key}">${_wizDotHtml('pending')}</span>
        <span style="font-size:12px;">${st.label}</span>
        <button class="btn btn-secondary btn-sm" style="font-size:11px;padding:2px 8px;"
                onclick="runWizardStage('${(_wizCtx && _wizCtx.jid) || ''}','${st.key}',this)">▶</button>
      </span>
      <span id="wizDur-${st.key}" style="font-size:10px;color:var(--text2);line-height:1;min-height:10px;font-variant-numeric:tabular-nums;"></span>
    </div>`).join('');
}

// 完成度不只看当前任务：向导每次阶段运行都会建新任务（同 output 目录），
// 所以把「同一 run 目录的所有任务」的步骤合并起来判断，才能反映真实进度。
async function _wizRefreshDots() {
  if (!_wizCtx || !_wizCtx.outputRel) return;
  const merged = await _fetchRunSteps();
  WIZ_STAGES.forEach(st => {
    const el = document.getElementById('wizDot-' + st.key);
    if (el) el.innerHTML = _wizDotHtml(_wizStatusOf(merged, st));
    // P65：六步向导也标耗时（同 run 目录合并后的台账时长），否则 6 个绿点仍然
    // 回答不了"哪一步最贵"。
    const d = document.getElementById('wizDur-' + st.key);
    if (d) {
      const v = _fmtNodeDur(_nodeDurOf(merged, st));
      d.textContent = v ? '⏱ ' + v : '';
    }
  });
}

function renderWizard(job) {
  const bar = document.getElementById('wizBar');
  const msg = document.getElementById('wizMsg');
  if (!bar || !job) return;
  // 从任务自身 mode 推导（兼容刷新/轮询后重新渲染，不依赖内存里的标记）
  if (job.mode === 'step') _stepMode = true;
  if (_stepMode) { renderStepStepper(job); return; }
  _wizCtx = { jid: job.id, outputRel: job.output || '' };
  _wizRenderCards();
  if (msg) msg.textContent = '';
  _wizRefreshDots();
}

// 按当前表单参数真正重做①大纲（区别于「重跑本步」的沿用剧情 + 同步口径）。
// 会重新调用对话模型、剧情可能变化，所以先确认；旧大纲由后端备份到 outline/。
async function rerunStepRegen(jid, key) {
  if (!confirm('将按当前表单的集数与单集时长重新生成大纲：会重新调用对话模型、剧情可能变化，后续步骤需要重跑。旧大纲会备份到 outline/ 目录。继续？')) return;
  await runWizardStage(jid, key, null, true);
}

async function runWizardStage(jid, stage, btn, regen) {
  const msg = document.getElementById('wizMsg');
  const st = WIZ_STAGES.find(s => s.key === stage) || STEP_NODES.find(s => s.key === stage);
  if (_wizStageJob) {
    toast('上一个阶段任务 ' + _wizStageJob + ' 还在运行，等它结束再启动下一个', 'error');
    return;
  }
  if (btn) btn.disabled = true;
  try {
    // 先取该 job 的 output_dir（阶段运行必须落同一 run 目录）
    const jr = await fetch(API + '/api/job/' + jid);
    const job = await jr.json();
    if (!job.output_dir) throw new Error('任务缺少 output_dir');
    // 续跑以「该任务实际用的参数」为基准：表单可能在页面刷新后被重置回默认值。
    // 传 job.params 让产物实测值折算进基线（分步任务的 job.config 可能只是默认值）。
    // noForm：只更新续跑基线，不动输入框——「继续下一步」允许用改过的表单参数跑下一阶段。
    syncFormFromJobCfg(job.config, job.params, { noForm: true });
    if (!_wizCtx) _wizCtx = { jid, outputRel: job.output || '' };
    const res = await fetch(API + '/api/run', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      // 步进模式下每个后续阶段任务都要带上 mode=step：否则后端按 auto 记录，
      // 刷新页面后 job.mode 变成 auto，「继续下一步」入口和尾部跳过抑制都会丢。
      body: JSON.stringify(Object.assign({}, collectRunParams({ useJobCfg: true }), {
        output_dir: job.output_dir,
        stage_plan: [stage],
        mode: _isStepJob({}) ? 'step' : 'auto',
        ...(regen ? { regen_outline: true } : {}),
      })),
    });
    const d = await res.json();
    if (!res.ok && !d.id) throw new Error(d.error || '启动失败');
    toast(`已启动阶段「${st ? st.label : stage}」${regen ? '（按当前表单参数重生成大纲）' : ''}，新任务 ${d.id} 运行中`, 'ok');
    if (msg) msg.textContent = `阶段「${st ? st.label : stage}」已作为新任务 ${d.id} 启动；下方实时显示它的每一步。`;
    _wizStageJob = d.id;
    // 新建任务页进度卡继续盯这个阶段任务（实时步骤 / 圆点 / 结束后的下一步入口）
    currentJobId = d.id;
    const _pc = document.getElementById('progressCard');
    if (_pc) _pc.style.display = 'block';
    const _sb = document.getElementById('stopRunBtn');
    if (_sb) { _sb.style.display = ''; _sb.disabled = false; _sb.textContent = '⏹ 停止任务'; }
    _wizCtx = { jid: d.id, outputRel: job.output || job.output_rel || '' };
    pollJob(d.id);
    // 详情弹窗打开时才额外跑内联面板，避免新建任务页出现两个轮询定时器
    if (document.getElementById('wizProgressHead')) _wizWatch(d.id, stage);
    refreshJobs();
  } catch (e) {
    toast('阶段启动失败: ' + e.message, 'error');
    if (msg) msg.textContent = '失败: ' + e.message;
  } finally {
    if (btn) btn.disabled = false;
  }
}

// 阶段任务的实时进度（内嵌在同一个弹窗里，不用关弹窗去任务列表找）
function _wizWatch(jobId, stage) {
  if (_wizTimer) clearInterval(_wizTimer);
  const panel = document.getElementById('wizProgress');
  if (panel) panel.style.display = 'block';
  const tick = async () => {
    if (!pollingAllowed()) return;   // 后台标签不拉阶段进度，切回前台下一轮自动恢复
    let job = null;
    try {
      const r = await fetch(API + '/api/job/' + jobId);
      job = await r.json();
    } catch (_) { return; }
    if (!job || job.error) return;
    _wizRenderProgress(job, stage);
    // 详情弹窗开着时，把运行中的阶段任务实时同步进弹窗：12 节点圆点 + 步骤列表。
    // 运行期间由本定时器独占刷新步骤列表，避免页面级轮询用父任务旧步骤覆盖它，
    // 否则点开详情跑某一步会「看不到进度实时变化，得关掉重开才看得到」。
    if (document.getElementById('jobDetailModal')) {
      _wizRefreshDots();
      // 只有「弹窗里看的正是这个阶段任务」时，才由本定时器独占刷新弹窗的步骤列表。
      // 以前无条件 patchDetailSteps(阶段任务的 steps)：弹窗在看别的任务时，
      // 页面级轮询（当前详情任务的 steps）和本定时器（阶段任务的 steps）会
      // 每 2s 轮流往同一个盒子写不同内容 → 长度一变就整块 innerHTML 重建 → 一闪一闪。
      if (typeof _detailJid !== 'undefined' && _detailJid === jobId) {
        patchDetailSteps(job.steps);
        const _cnt = document.getElementById('detailStepsCount');
        if (_cnt) { const _n = (job.steps?.length || 0); _cnt.textContent = _n; _detailCountCache = _n; }
      }
    }
    if (job.status !== 'running') {
      clearInterval(_wizTimer);
      _wizTimer = null;
      _wizStageJob = null;
      _wizRefreshDots();
      refreshJobs();
      _wizRenderProgress(job, stage, true);
      // 阶段结束后立刻把详情弹窗恢复成父任务（合并同 run 目录）视角，
      // 避免还停留在刚跑完的子任务步骤上出现观感跳变。
      const _pm = document.getElementById('jobDetailModal');
      const _pid = (typeof _detailJid !== 'undefined' && _detailJid);
      if (_pm && _pid) {
        fetch(API + '/api/job/' + _pid).then(r => r.json()).then(p => { if (p && !p.error) refreshDetail(p); }).catch(() => {});
      }
    }
  };
  tick();
  _wizTimer = setInterval(tick, 2000);
}

// 向导面板里的「重启续跑」：重启沿用同一任务 id，重启后接着盯进度（面板回到实时视图）
function _wizRestartStage(jid, stage, btn) {
  Promise.resolve(restartJob(jid, btn, { autoDetail: false })).then(() => {
    if (jid && stage) _wizWatch(jid, stage);
  });
}

function _wizStepIcon(s) {
  if (s.status === 'ok') return '<span style="color:var(--ok,#3d8b4f);">✓</span>';
  if (s.status === 'running') return '<span style="color:var(--primary,#4a7dff);">⟳</span>';
  if (s.status === 'warn') return '<span style="color:var(--warning,#c9a227);">△</span>';
  if (s.status === 'timeout') return '<span style="color:var(--danger,#ff7675);">⏱</span>';
  if (s.status === 'skip') return '<span style="color:var(--text2);opacity:.6;">⊘</span>';
  return '<span style="color:var(--danger,#ff7675);">✗</span>';
}
function _wizIconColor(status) {
  if (status === 'ok') return 'var(--ok,#3d8b4f)';
  if (status === 'running') return 'var(--primary,#4a7dff)';
  if (status === 'warn') return 'var(--warning,#c9a227)';
  if (status === 'timeout') return 'var(--danger,#ff7675)';
  if (status === 'skip') return 'var(--text2)';
  return 'var(--danger,#ff7675)';
}

// ── 向导面板（详情弹窗内）的阶段步骤列表：增量静默更新 ────────────
// 旧版每 2s 把 #wizSteps 整块 innerHTML 重建 → 步骤一多就整块闪，
// 而且无条件 scrollTop=scrollHeight，用户往上翻看历史时每轮都被拽回底部。
// 现在按「行」比对：未变的行一个 DOM 节点都不碰，变化的只改行内文本，
// 新步骤只在末尾追加；滚动只在用户本来就在底部时才跟随。
let _wizProgState = null;   // { box, head, foot, jid, stage, models:[...] }

function _wizStepModel(s) {
  return {
    icon: (s.status === 'ok') ? '✓' : (s.status === 'running') ? '⟳' : (s.status === 'warn') ? '△'
      : (s.status === 'timeout') ? '⏱' : (s.status === 'skip') ? '⊘' : '✗',
    name: s.name || '',
    err: (s.stderr || '').split('\n')[0].slice(0, 90),
    status: s.status || '',
    running: s.status === 'running',
    dim: s.status === 'skip',
  };
}
function _wizCreateRow(m) {
  const d = document.createElement('div');
  d.className = 'wiz-step-row';
  d.style.cssText = 'display:flex;gap:8px;padding:3px 6px;border-radius:4px;';
  const icon = document.createElement('span');
  icon.className = 'ws-icon';
  const name = document.createElement('span');
  name.className = 'ws-name';
  name.style.flex = '1';
  const err = document.createElement('span');
  err.className = 'ws-err';
  err.style.cssText = 'color:var(--text2);max-width:45%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;';
  // appendChild 只接受一个参数，多参数形式是 append()。
  // 写成 d.appendChild(icon, name, err) 不会报错，但会静默丢掉 name/err 两个节点
  // —— 表现是「行在、图标在、步骤名和错误摘要整列空白」。这里逐个追加。
  d.appendChild(icon);
  d.appendChild(name);
  d.appendChild(err);
  _wizPatchRow(d, null, m);
  return d;
}
function _wizPatchRow(row, old, m) {
  if (!row) return;
  const icon = row.querySelector('.ws-icon');
  if (icon) {
    if (!old || old.icon !== m.icon) icon.textContent = m.icon;
    const c = _wizIconColor(m.status);
    if (icon.style.color !== c) icon.style.color = c;
    const op = m.dim ? '.6' : '';
    if (icon.style.opacity !== op) icon.style.opacity = op;
  }
  const name = row.querySelector('.ws-name');
  if (name) {
    if (!old || old.name !== m.name) name.textContent = m.name;
    const op = m.dim ? '.6' : '';
    if (name.style.opacity !== op) name.style.opacity = op;
  }
  const err = row.querySelector('.ws-err');
  if (err) {
    if (!old || old.err !== m.err) { err.textContent = m.err; err.title = m.err; }
    if (m.err) { if (err.style.display === 'none') err.style.display = ''; }
    else if (err.style.display !== 'none') err.style.display = 'none';
  }
  const bg = m.running ? 'rgba(74,125,255,.12)' : 'transparent';
  if (row.style.background !== bg) row.style.background = bg;
}

function _wizRenderProgress(job, stage, finished) {
  const head = document.getElementById('wizProgressHead');
  const box = document.getElementById('wizSteps');
  const foot = document.getElementById('wizProgressFoot');
  if (!head || !box) return;
  const st = WIZ_STAGES.find(s => s.key === stage) || STEP_NODES.find(s => s.key === stage);
  const steps = job.steps || [];
  const running = steps.find(s => s.status === 'running');
  const okN = steps.filter(s => s.status === 'ok').length;
  const skipN = steps.filter(s => s.status === 'skip').length;
  const badN = steps.filter(s => ['fail', 'error', 'timeout'].includes(s.status)).length;
  const stateTxt = finished
    ? (job.status === 'done' ? (badN ? `结束，但有 ${badN} 步失败` : '全部完成') :
       job.status === 'cancelled' ? '已取消' : '失败')
    : (running ? `正在执行：${running.name}` : '启动中…');
  const color = finished ? (job.status === 'done' && !badN ? 'var(--ok,#3d8b4f)' : 'var(--danger,#ff7675)') : 'var(--primary,#4a7dff)';

  // ── 头部：结构固定，只改文本（不整块重建）
  let hTitle = head.querySelector('.wp-title');
  let hState = head.querySelector('.wp-state');
  let hCounts = head.querySelector('.wp-counts');
  if (!hTitle || !hState || !hCounts) {
    head.innerHTML = `<div style="display:flex;justify-content:space-between;gap:10px;flex-wrap:wrap;font-size:12px;">
        <span class="wp-title"></span>
        <span class="wp-state" style="font-weight:600;"></span>
      </div>
      <div class="wp-counts" style="font-size:11px;color:var(--text2);margin-top:4px;"></div>`;
    hTitle = head.querySelector('.wp-title');
    hState = head.querySelector('.wp-state');
    hCounts = head.querySelector('.wp-counts');
  }
  const titleHtml = `<b>${st ? st.label : stage}</b> · 任务 <code>${esc(job.id)}</code>`;
  if (hTitle.innerHTML !== titleHtml) hTitle.innerHTML = titleHtml;
  const stateFull = (finished ? '' : '⟳ ') + stateTxt;
  if (hState.textContent !== stateFull) hState.textContent = stateFull;
  if (hState.style.color !== color) hState.style.color = color;
  const countsTxt = `✓ ${okN} 完成 · ⊘ ${skipN} 阶段跳过 · ✗ ${badN} 失败（本阶段只跑该步，其余阶段记为跳过）`;
  if (hCounts.textContent !== countsTxt) hCounts.textContent = countsTxt;

  // ⑩ 漂移检测实时进度条：步进模式下进度卡被弹窗挡住，只有这个面板可见。
  // 复用详情弹窗/进度卡同一套 patchQcProgress（同一个写入方 refreshDetail/_wizWatch 各管一个槽位，
  // 不会互相抢写）：有 progress 就画，任务结束/无进度自动清空。
  if (typeof patchQcProgress === 'function') patchQcProgress('wizQcSlot', job, true);

  // ── 步骤列表：逐行增量
  const models = steps.map(_wizStepModel);
  const ps = _wizProgState;
  const needReset = !ps || ps.box !== box || ps.head !== head
    || ps.jid !== (job.id || '') || ps.stage !== stage
    || models.length < ps.models.length;
  const atBottom = (box.scrollHeight - box.scrollTop - box.clientHeight) <= 24;
  if (needReset) {
    box.innerHTML = '';
    models.forEach(m => box.appendChild(_wizCreateRow(m)));
    _wizProgState = { box, head, foot, jid: job.id || '', stage, models };
  } else {
    for (let i = 0; i < models.length; i++) {
      const row = box.children[i];
      if (row) _wizPatchRow(row, ps.models[i], models[i]);
    }
    // 新步骤只在末尾追加
    for (let i = ps.models.length; i < models.length; i++) {
      box.appendChild(_wizCreateRow(models[i]));
    }
    while (box.children.length > models.length) box.removeChild(box.lastElementChild);
    ps.models = models;
  }
  // 静默跟随：只有用户原本就贴在底部才滚到底；手动上翻看历史时完全不动。
  if (atBottom || needReset) box.scrollTop = box.scrollHeight;

  if (foot) {
    const warns = job.warnings || [];
    const errs = job.errors || [];
    const footHtml = finished
      ? `${errs.length ? `<div style="margin-top:6px;color:var(--danger,#ff7675);font-size:11px;">错误：${errs.slice(0, 3).map(esc).join('；')}</div>` : ''}
         ${warns.length ? `<div style="margin-top:4px;color:var(--warning,#c9a227);font-size:11px;">告警 ${warns.length} 条：${warns.slice(0, 3).map(esc).join('；')}</div>` : ''}
         <div style="margin-top:8px;display:flex;gap:8px;flex-wrap:wrap;">
           ${(job.status === 'error' || job.status === 'cancelled') ? `<button class="btn btn-primary btn-sm" onclick="_wizRestartStage('${job.id}', '${stage}', this)">🔄 重启续跑</button>` : ''}
           <button class="btn btn-secondary btn-sm" onclick="showJobDetail('${job.id}')">👁 打开该阶段任务</button>
           ${job.output_rel ? outputLink(job.output_rel, '/report.html', '📄 报告', 'btn btn-secondary btn-sm', job.report_ready) : ''}
         </div>${_isStepJob(job) ? `<div style="margin-top:8px;display:flex;gap:8px;flex-wrap:wrap;">
           <button class="btn btn-primary btn-sm" onclick="nextStep('${stage}')">✅ 确认，继续下一步 ▶</button>
           <button class="btn btn-secondary btn-sm" onclick="runWizardStage('${job.id}','${stage}',null)">${stage === 'project' ? '✏️ 重跑本步（沿用剧情）' : '✏️ 重跑本步'}</button>
           ${stage === 'project' ? `<button class="btn btn-secondary btn-sm" onclick="rerunStepRegen('${job.id}','${stage}')">🔄 按新参数重生成大纲</button>` : ''}
           <button class="btn btn-secondary btn-sm" onclick="runStepFullFromHere('${job.output_dir}')">⏩ 从此步起转全自动</button>
           ${stepOutputLinks(stage, job.output_rel)}
         </div>` : ''}`
      : `<div style="margin-top:8px;display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
           <button class="btn btn-danger btn-sm" onclick="stopJob('${job.id}')">⏹ 停止本阶段</button>
           <span style="font-size:11px;color:var(--text2);">中途不想跑了就点停止：当前步骤会被立即终止，已完成产物保留，之后可「重启续跑」接着跑</span>
         </div>`;
    // 底部是静态按钮/说明，内容不变就不重建 DOM（重建会打断按钮点击的 hover 态）
    const ps2 = _wizProgState;
    if (!ps2 || ps2.foot !== foot || ps2.footHtml !== footHtml) {
      foot.innerHTML = footHtml;
      _wizProgState = Object.assign({}, ps2 || {}, { foot, footHtml });
    }
  }
}

function openLightbox(url) {
  const ov = document.createElement('div');
  ov.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,.85);z-index:2000;display:flex;align-items:center;justify-content:center;padding:20px;cursor:zoom-out;';
  ov.innerHTML = '<img src="' + url + '" style="max-width:95vw;max-height:95vh;box-shadow:0 8px 40px rgba(0,0,0,.6);" onclick="this.parentElement.remove()">';
  ov.onclick = () => ov.remove();
  document.body.appendChild(ov);
}

async function regenEp(output, episode, btn, parentJid, fromScript) {
  if (fromScript && !confirm('将重生第 ' + episode + ' 集剧本（只改本集，旧稿会备份），再重切/重出该集视频。\n' +
                             '会调用对话模型与视频模型，确认继续？')) return;
  btn.disabled = true;
  const orig = btn.textContent;
  try {
    const res = await fetch(API + '/api/regen-episode', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({output_dir: output, episode: episode, parent_jid: parentJid || '',
                            from_script: !!fromScript,
                            video_grade: document.getElementById('videoGrade')?.checked ?? true,
                            episode_grade: document.getElementById('episodeGrade')?.checked ?? true})
    });
    const d = await res.json();
    if (!res.ok) throw new Error(d.error || '请求失败');
    if (d.error) throw new Error(d.error);
    // 后台任务已提交：按钮复位，进度去任务列表看（轮询会把它挂到父任务下并实时刷步骤）
    btn.disabled = false;
    btn.textContent = orig;
    toast('第' + episode + '集已提交后台重跑' + (fromScript ? '（含剧本重生）' : '') + '（任务 ' + (d.id || '') + '），进度见任务列表', 'ok');
    if (typeof refreshJobs === 'function') refreshJobs();
  } catch (e) {
    toast('重跑失败: ' + e.message, 'error');
    btn.disabled = false;
    btn.textContent = orig;
  }
}

document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeJobDetail(); });

async function regenScriptEp(output, episode, btn, parentJid) {
  if (!confirm('只重生第 ' + episode + ' 集剧本（不重切、不出视频）。\n' +
               '旧稿会备份；生成失败整份回滚，不会用骨架覆盖。确认继续？')) return;
  btn.disabled = true;
  const orig = btn.textContent;
  try {
    const res = await fetch(API + '/api/regen-episode', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({output_dir: output, episode: episode, parent_jid: parentJid || '',
                            script_only: true})
    });
    const d = await res.json();
    if (!res.ok) throw new Error(d.error || '请求失败');
    if (d.error) throw new Error(d.error);
    btn.disabled = false;
    btn.textContent = orig;
    toast('第' + episode + '集剧本已提交后台重生（任务 ' + (d.id || '') + '），进度见任务列表', 'ok');
    if (typeof refreshJobs === 'function') refreshJobs();
  } catch (e) {
    toast('剧本重生失败: ' + e.message, 'error');
    btn.disabled = false;
    btn.textContent = orig;
  }
}

async function deleteJob(jid) {
  // 卡片上的 🗑 与「删除选中」走同一套级联语义：删主任务会连带删掉它的分步/续跑子任务。
  const kids = (typeof _cascadeChildIds === 'function') ? _cascadeChildIds([jid]) : [];
  const msg = kids.length
    ? `删除任务 ${jid}？\n将连带删除其 ${kids.length} 个分步/续跑子任务（共 ${kids.length + 1} 条记录）。\n运行中的任务只停止并保留记录。`
    : `删除任务 ${jid}?`;
  if (!confirm(msg)) return;
  try {
    const res = await fetch(API + '/api/job/' + jid, { method: 'DELETE' });
    const d = await res.json();
    if (!res.ok) throw new Error(d.error || '删除失败');
    const parts = [];
    if (d.deleted) parts.push(`删除 ${d.deleted} 个`);
    if (d.cascade) parts.push(`连带删除 ${d.cascade} 个子任务`);
    if (d.cancelled) parts.push(`停止 ${d.cancelled} 个运行中`);
    [jid, ...kids].forEach(id => _selectedJobIds.delete(id));
    refreshJobs();
    toast(parts.length ? parts.join('，') : '已删除');
  } catch (e) {
    toast('删除失败: ' + e.message, 'error');
  }
}


