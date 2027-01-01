// 由 index.html 拆出：SKILL 编辑 / 上传 / 环境预检 / 概览 / 配置
// 顶层函数保持全局，供 HTML 内联 onclick/onchange 调用

// ── SKILL.md 在线编辑 ──────────────────────────────
let _skillCur = '';

async function loadSkillList() {
  const box = document.getElementById('skillList');
  if (!box) return;
  box.innerHTML = '<span style="font-size:12px;color:var(--text2);">加载中...</span>';
  try {
    const res = await fetch(API + '/api/skills');
    const d = await res.json();
    box.innerHTML = (d.items || []).map(s => `
      <button class="btn btn-sm ${_skillCur === s.name ? 'btn-primary' : 'btn-secondary'}"
        style="${s.has_skill_md ? '' : 'opacity:.4;pointer-events:none;'}"
        onclick="openSkillMd('${s.name}')">
        ${s.has_skill_md ? '📄' : '∅'} ${s.name}${s.snapshots ? ` <span style="font-size:10px;opacity:.7">(${s.snapshots}快照)</span>` : ''}
      </button>`).join('');
  } catch (e) {
    box.innerHTML = '<span style="font-size:12px;color:var(--danger);">加载失败: ' + esc(e.message) + '</span>';
  }
}

async function openSkillMd(name) {
  _skillCur = name;
  const wrap = document.getElementById('skillEditorWrap');
  const ta = document.getElementById('skillEditor');
  const st = document.getElementById('skillEdStatus');
  document.getElementById('skillEdName').textContent = name + ' / SKILL.md';
  document.getElementById('skillSnapList').style.display = 'none';
  wrap.style.display = 'block';
  ta.value = '加载中...';
  st.textContent = '';
  try {
    const res = await fetch(API + '/api/skills/' + name);
    const d = await res.json();
    if (d.error) { ta.value = ''; st.textContent = '✗ ' + d.error; return; }
    ta.value = d.content;
    st.textContent = '(' + (d.content.length / 1024).toFixed(1) + ' KB，最后修改 ' + new Date(d.mtime * 1000).toLocaleString() + ')';
  } catch (e) {
    ta.value = ''; st.textContent = '✗ 加载失败: ' + e.message;
  }
  loadSkillList();
}

function reloadSkillMd() { if (_skillCur) openSkillMd(_skillCur); }

async function saveSkillMd() {
  const ta = document.getElementById('skillEditor');
  const st = document.getElementById('skillEdStatus');
  if (!ta.value.trim()) { toast('内容为空，拒绝保存（防止误清空）', 'error'); return; }
  st.textContent = '保存中...';
  try {
    const res = await fetch(API + '/api/skills/' + _skillCur + '/save', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ content: ta.value }),
    });
    const d = await res.json();
    if (d.ok) {
      st.textContent = '✓ 已保存，快照: ' + d.snapshot;
      toast('✓ ' + _skillCur + '/SKILL.md 已保存（快照 ' + d.snapshot + '）', 'ok');
      loadSkillList();
    } else {
      st.textContent = '✗ ' + (d.error || '保存失败');
      toast('保存失败: ' + (d.error || ''), 'error');
    }
  } catch (e) {
    st.textContent = '✗ ' + e.message;
    toast('保存失败: ' + e.message, 'error');
  }
}

async function loadSkillSnapshots() {
  const box = document.getElementById('skillSnapList');
  box.style.display = box.style.display === 'none' ? 'block' : 'none';
  if (box.style.display === 'none' || !_skillCur) return;
  box.innerHTML = '<span style="font-size:12px;color:var(--text2);">加载中...</span>';
  try {
    const res = await fetch(API + '/api/skills/' + _skillCur + '/snapshots');
    const d = await res.json();
    if (!(d.items || []).length) { box.innerHTML = '<span style="font-size:12px;color:var(--text2);">暂无快照</span>'; return; }
    box.innerHTML = '<div style="font-size:12px;color:var(--text2);margin-bottom:6px;">点击「恢复」会把该快照内容写回 SKILL.md（当前版本也会先自动快照）：</div>' +
      (d.items).map(s => `
      <div style="display:flex;align-items:center;gap:8px;padding:4px 0;font-size:12px;">
        <code>${s.name}</code>
        <span style="color:var(--text2);">${new Date(s.mtime * 1000).toLocaleString()} · ${(s.size / 1024).toFixed(1)}KB</span>
        <button class="btn btn-secondary btn-sm" onclick="restoreSkillSnap('${s.rel}')">↩ 恢复</button>
        <button class="btn btn-secondary btn-sm" onclick="viewSkillSnap('${s.rel}','${s.name}')">👁 查看</button>
      </div>`).join('');
  } catch (e) {
    box.innerHTML = '<span style="font-size:12px;color:var(--danger);">加载失败: ' + esc(e.message) + '</span>';
  }
}

async function viewSkillSnap(rel, name) {
  const ta = document.getElementById('skillEditor');
  const st = document.getElementById('skillEdStatus');
  try {
    const res = await fetch(API + '/api/skills/' + _skillCur + '/snapshots/' + encodeURIComponent(name));
    const d = await res.json();
    if (d.error) { toast('查看失败: ' + d.error, 'error'); return; }
    ta.value = d.content;
    st.textContent = '👁 正在预览快照 ' + name + '（' + new Date(d.mtime * 1000).toLocaleString() + '）——点「放弃修改」回到当前正式版；直接保存会覆盖正式文件（保存前仍会先快照当前版）';
  } catch (e) { toast(e.message, 'error'); }
}

async function restoreSkillSnap(rel) {
  if (!confirm('确认用快照「' + rel + '」覆盖当前 SKILL.md？\n（当前版本会先自动快照，可再恢复）')) return;
  try {
    const res = await fetch(API + '/api/skills/' + _skillCur + '/restore', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ snapshot: rel }),
    });
    const d = await res.json();
    if (d.ok) {
      toast('✓ 已恢复自 ' + d.restored + '（当前版本备份为 ' + d.backup + '）', 'ok');
      openSkillMd(_skillCur);
    } else {
      toast('恢复失败: ' + (d.error || ''), 'error');
    }
  } catch (e) { toast('恢复失败: ' + e.message, 'error'); }
}

// ── 文件上传 ───────────────────────────────────────
function loadNovelFile(input) {
  const file = input.files[0];
  if (!file) return;
  const btn = input.closest('.card').querySelector('button');
  const originalText = btn.textContent;
  btn.textContent = '⏳ 解析中...';
  btn.disabled = true;
  if (file.name.toLowerCase().endsWith('.docx')) {
    // 通过后端 API 解析 .docx
    const formData = new FormData();
    formData.append('file', file);
    fetch(API + '/api/upload/docx', { method: 'POST', body: formData })
      .then(res => res.json())
      .then(data => {
        if (data.ok) {
          document.getElementById('novelText').value = data.content;
          toast('已加载: ' + file.name);
        } else {
          toast('解析失败: ' + (data.error || '未知错误'), 'error');
        }
      })
      .catch(e => toast('上传失败: ' + e.message, 'error'))
      .finally(() => { btn.textContent = originalText; btn.disabled = false; });
  } else {
    // 纯文本直接读取
    const reader = new FileReader();
    reader.onload = e => {
      document.getElementById('novelText').value = e.target.result;
      toast('已加载: ' + file.name);
    };
    reader.readAsText(file);
  }
}

function loadOutlineFile(input) {
  const file = input.files[0];
  if (!file) return;
  const reader = new FileReader();
  reader.onload = e => {
    try {
      JSON.parse(e.target.result); // 验证 JSON 格式
      window._outlineData = e.target.result;
      document.getElementById('outlineFileName').textContent = '✓ ' + file.name;
      toast('已加载大纲: ' + file.name);
    } catch (err) {
      toast('JSON 格式错误: ' + err.message, 'error');
    }
  };
  reader.readAsText(file);
}

// ── 运行环境预检（ffmpeg / node / Pillow …）────────────
let _depsAt = 0;
async function loadDeps(btn) {
  const force = !!btn;
  if (!force && _depsAt && Date.now() - _depsAt < 60000) return;  // 60s 内不重复探测
  _depsAt = Date.now();
  if (btn) btn.disabled = true;
  const msg = document.getElementById('depsMsg');
  if (msg) msg.textContent = '检测中…';
  try {
    const res = await fetch(API + '/api/system/deps?_t=' + Date.now());
    const d = await res.json();
    if (!res.ok && !d.items) throw new Error(d.error || ('HTTP ' + res.status));
    renderDeps(d);
    if (msg) msg.textContent = d.ok ? '✓ 依赖齐全' : ('✗ 缺少：' + (d.missing || []).join('、'));
  } catch (e) {
    if (msg) msg.textContent = '✗ 检测失败: ' + e.message;
    const el = document.getElementById('depsTable');
    if (el) el.innerHTML = '<span style="color:var(--danger);">✗ 检测失败：' + _esc(e.message) + '</span>';
  } finally {
    if (btn) btn.disabled = false;
  }
}

function _esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

function renderDeps(d) {
  const el = document.getElementById('depsTable');
  if (!el) return;
  const env = d.env || {};
  const rows = (d.items || []).map(it => {
    const mark = it.ok ? '<span style="color:var(--success);">✓</span>'
      : (it.required === false ? '<span style="color:var(--text2);">·</span>'
        : '<span style="color:var(--danger);">✗</span>');
    const detail = it.ok
      ? _esc((it.version || '').slice(0, 80))
      : _esc(it.error || it.hint || '未就绪');
    const src = it.source ? `<span style="padding:1px 6px;border:1px solid var(--border);border-radius:999px;font-size:10px;color:var(--text2);">${_esc(it.source)}</span>` : '';
    const hint = (!it.ok && it.hint) ? `<div style="color:var(--warning);margin-top:2px;">→ ${_esc(it.hint)}</div>` : '';
    const path = it.path ? `<div style="color:var(--text2);font-size:10px;opacity:.75;word-break:break-all;">${_esc(it.path)}</div>` : '';
    return `<tr>
      <td style="padding:5px 8px;white-space:nowrap;">${mark} ${_esc(it.label)}</td>
      <td style="padding:5px 8px;color:var(--text2);">${detail}${path}${hint}</td>
      <td style="padding:5px 8px;white-space:nowrap;">${src}</td>
    </tr>`;
  }).join('');
  el.innerHTML = `<table style="width:100%;border-collapse:collapse;">
      <tbody>${rows}</tbody>
    </table>
    <div style="margin-top:8px;font-size:11px;color:var(--text2);">
      ${_esc(env.platform || '')} · Python ${_esc(env.python || '')} · ${env.container ? '容器内运行' : '裸机运行'}
      ${d.ok ? '' : '<br><span style="color:var(--warning);">缺依赖时去系统的「设置 → 依赖与环境」看配置项，或跑 python scripts/runtime_deps.py check 拿详细诊断。</span>'}
    </div>`;
}

// ── 概览 ───────────────────────────────────────────
// P165：首屏先画「上次打开时」的四张卡，再等请求回来覆盖。
// 这台机器上 /api/jobs 要 0.2–2.7 秒（491 条 / 341 KB），列表摘要冷的时候更久；
// 等它回来才画，页面就是四张空卡 + 一片空白，看着像没加载出来。
// 只缓存四个整数，不存任务正文（不占 localStorage、也不会有隐私问题）。
const STATS_KEY = 'shuohao.stats.v1';
function paintStatsSnapshot() {
  try {
    const raw = localStorage.getItem(STATS_KEY);
    if (!raw) return false;
    const s = JSON.parse(raw);
    if (!s || typeof s.total !== 'number') return false;
    const set = (id, v) => { const el = document.getElementById(id); if (el && v != null) el.textContent = v; };
    set('statTotal', s.total);
    set('statDone', s.done);
    set('statRunning', s.running);
    set('statError', s.error);
    return true;
  } catch (e) { return false; }
}
function saveStatsSnapshot(total, done, running, error) {
  try {
    localStorage.setItem(STATS_KEY, JSON.stringify({ total, done, running, error, at: Date.now() }));
  } catch (e) { /* 配额满/隐私模式 → 下次照样能算，只是没有快照可用 */ }
}

async function loadDashboard(withDeps = true) {
  paintStatsSnapshot();   // P165：同步执行，先让四张卡有数字
  try {
    // P79：概览与任务列表同一个 scope（core.js::jobsUrl），四张卡与「最近任务」
    // 都只统计当前范围，不再把支路任务算进剧情短剧的完成率里。
    const res = await fetch(jobsUrl('with_steps=1'));
    const jobs = await res.json();
    const total = jobs.length;
    const done = jobs.filter(j => j.status === 'done').length;
    const running = jobs.filter(j => j.status === 'running').length;
    const error = jobs.filter(j => j.status === 'error').length;
    document.getElementById('statTotal').textContent = total;
    document.getElementById('statDone').textContent = done;
    document.getElementById('statRunning').textContent = running;
    document.getElementById('statError').textContent = error;
    saveStatsSnapshot(total, done, running, error);
    // P80：四张卡的标题直接写出范围（「已完成 · 剧情短剧」）。以前只在卡片区上方
    // 有个小开关，截个图发出去就只剩下"总任务 39"——看的人不知道是不是全库。
    const _scopeNow = res.headers.get('X-Jobs-Lane') || jobScope();
    document.querySelectorAll('[data-scope-label]').forEach((el) => {
      el.textContent = ' · ' + scopeLabel(_scopeNow);
    });

    if (withDeps) loadDeps();  // 运行环境预检（60s 内复用上次结果，不拖慢概览）
    patchJobProgress(jobs);     // 概览卡片同样走增量静默更新
    checkAppBuild();
    renderRecentJobs(jobs);
    startDashboardPolling();
  } catch (e) { console.error(e); }
}

// 「最近任务」与任务列表共用同一套分组卡片：主任务在上，分步/续跑子任务缩进挂在下面。
// 旧版是 jobs.slice(0, 5) 平铺 5 条记录，子任务与主任务同级、父任务还可能被挤出列表，
// 看不出谁挂在哪条主任务下面，也缺目录/最新步骤/操作按钮；现在统一走 renderJobGroupedHtml。
function renderRecentJobs(jobs, force = false) {
  const el = document.getElementById('recentJobs');
  if (!el) return;
  _lastDashboardJobs = jobs || [];
  const sig = jobsListSignature(jobs);
  // 数据未变、或用户正在卡片区交互 → 本轮跳过重绘（避免打断点击 / 折叠）
  if (!force && (sig === _lastRecentSig || Date.now() < _jobsInteractUntil)) return;
  _lastRecentSig = sig;
  if (!jobs.length) {
    el.innerHTML = '<div class="empty"><div class="empty-icon">📭</div><div>还没有任务</div></div>';
    return;
  }
  // 概览取「最近 5 组」而不是「最近 5 条记录」：组按组内最近活动排序，
  // 老主任务今天刚单步重跑也能带着子任务一起出现在最近列表里。
  const groups = buildJobGroups(jobs, { sortBy: 'activity', limit: 5 });
  const kids = jobs.filter(j => j.parent_id).length;
  el.innerHTML = `<div class="recent-hint">
      <span>ℹ️ 与任务列表一致：按「主任务 → 子任务」分组，显示最近 5 组；报告 / 合集为产出目录级共享文件。</span>
      <span>共 ${jobs.length} 条任务${kids ? '（含 ' + kids + ' 条分步 / 续跑子任务）' : ''}</span>
    </div>` + renderJobGroupedHtml(groups, { check: false, toggleFn: 'toggleRecentChildren' });
}
function startDashboardPolling() {
  if (dashboardTimer) return;
  dashboardTimer = setInterval(() => {
    // 只在概览页可见、且浏览器标签在前台时轮询：离开后停掉，避免和任务列表页的 2s 轮询抢刷新
    if (pollingAllowed() && document.getElementById('page-dashboard')?.classList.contains('active')) loadDashboard(false);
  }, 5000);
}
function stopDashboardPolling() {
  if (dashboardTimer) { clearInterval(dashboardTimer); dashboardTimer = null; }
}

// ── 配置 ───────────────────────────────────────────
// 「直接生成 · 子模式优先级」下拉仅当生成方式=direct 时显示（composite 不消费此项，
// 藏起来避免误导）。找不到元素时静默跳过，兼容旧页面缓存。
function toggleTenViewPriority() {
  const modeSel = document.getElementById('cfgTenViewMode');
  const row = document.getElementById('cfgTenViewPriorityRow');
  if (!row) return;
  row.style.display = (modeSel && modeSel.value === 'direct') ? '' : 'none';
}

// 读并发数字输入：空/非法/越界 → 回退默认值并钳到 [lo,hi]，与后端解析保持一致。
// 找不到元素（旧页面缓存）返回 null，save 时据此跳过、不误写 0。
function numOf(id, def, lo, hi) {
  const el = document.getElementById(id);
  if (!el) return null;
  let v = parseInt(el.value, 10);
  if (!isFinite(v)) v = def;
  return Math.max(lo, Math.min(hi, v));
}

async function loadConfig() {
  try {
    const res = await fetch(API + '/api/config?_t=' + Date.now());
    const cfg = await res.json();
    const proxyVal = cfg.https_proxy || '';
    setTimeout(() => {
      document.getElementById('cfgProxy').value = proxyVal;
    }, 50);
    document.getElementById('cfgProjectRoot').value = cfg.project_root || '';
    // 十视图模式回填（后端缺省 composite；找不到下拉元素时静默跳过，兼容旧页面缓存）
    const tvSel = document.getElementById('cfgTenViewMode');
    if (tvSel) tvSel.value = (cfg.ten_view_mode || 'composite') === 'direct' ? 'direct' : 'composite';
    // direct 内部子模式优先级回填（后端缺省 img2img），随后按当前模式显隐。
    const priSel = document.getElementById('cfgTenViewPriority');
    if (priSel) priSel.value = (cfg.ten_view_direct_priority || 'img2img') === 'txtonly' ? 'txtonly' : 'img2img';
    // 关键帧参考图来源回填（后端缺省 classic）。找不到元素时静默跳过，兼容旧页面缓存。
    const rfSel = document.getElementById('cfgKeyframeRefSource');
    if (rfSel) rfSel.value = (cfg.keyframe_ref_source || 'classic') === 'tenview' ? 'tenview' : 'classic';
    toggleTenViewPriority();
    // 并发（多线程）数量回填：以后端 config 为准（不是 HTML 里写死的默认 value），
    // 空/越界钳到 [lo,hi]。找不到元素时静默跳过，兼容旧页面缓存。
    const fillNum = (id, key, def, lo, hi) => {
      const el = document.getElementById(id);
      if (!el) return;
      let v = parseInt(cfg[key], 10);
      if (!isFinite(v)) v = def;
      el.value = Math.max(lo, Math.min(hi, v));
    };
    fillNum('cfgLlmConcurrency', 'llm_concurrency', 3, 1, 6);
    fillNum('cfgKeyframeConcurrency', 'keyframe_concurrency', 4, 1, 8);
    fillNum('cfgDriftConcurrency', 'drift_qc_concurrency', 3, 1, 8);
    fillNum('cfgTenviewConcurrency', 'tenview_concurrency', 3, 1, 8);
    fillNum('cfgMaxConcurrentJobs', 'max_concurrent_jobs', 1, 0, 8);
    // 镜头配方开关回填：以后端 config 为准（后端缺省 1=开），找不到下拉时静默跳过。
    const raSel = document.getElementById('cfgRecipeAssign');
    if (raSel) raSel.value = (Number(cfg.recipe_assign ?? 1) === 0) ? '0' : '1';
    // ⑨ 参考图与省钱开关回填：布尔项按「缺省即开/关」逐项对齐后端语义
    // （video_ref_keyframe / video_ref_hint 缺省开，其余缺省关），找不到元素静默跳过。
    const fillChk = (id, key, def) => {
      const el = document.getElementById(id);
      if (!el) return;
      const v = cfg[key];
      el.checked = (v === undefined || v === null) ? !!def
        : !(String(v).trim().toLowerCase() in { '0': 1, 'false': 1, 'off': 1, 'no': 1, '': 1 });
    };
    fillChk('cfgRefKeyframe', 'video_ref_keyframe', true);
    fillChk('cfgRefHint', 'video_ref_hint', true);
    fillChk('cfgOnlyChanged', 'video_only_changed', false);
    fillChk('cfgStyleLockEnforce', 'style_lock_enforce', false);
    fillChk('cfgCharFullTurn', 'character_full_turn_views', false);
    fillNum('cfgRefMax', 'video_ref_max', 5, 2, 5);
    // 出片画幅（⑦ 源头口径）：只认三个合法值，其他一律回 16:9，绝不把脏值写回。
    const aspSel = document.getElementById('cfgAspectRatio');
    if (aspSel) {
      const v = String(cfg.aspect_ratio || '16:9').trim();
      aspSel.value = ['16:9', '9:16', '1:1'].includes(v) ? v : '16:9';
    }
    const tvRefSel = document.getElementById('cfgTenViewRefs');
    if (tvRefSel) {
      const v = String(cfg.ten_view_refs || 'both').toLowerCase();
      tvRefSel.value = ['both', 'front', 'face', 'none'].includes(v) ? v : 'both';
    }
  } catch (e) {
    console.error('[loadConfig]', e);
    toast('加载配置失败: ' + e.message, 'error');
  }
  loadModels();
}

async function saveConfig() {
  const val = document.getElementById('cfgProxy').value.trim();
  const tvSel = document.getElementById('cfgTenViewMode');
  const tvMode = tvSel ? (tvSel.value === 'direct' ? 'direct' : 'composite') : null;
  const priSel = document.getElementById('cfgTenViewPriority');
  const tvPriority = priSel ? (priSel.value === 'txtonly' ? 'txtonly' : 'img2img') : null;
  // 关键帧参考图来源（classic=定妆照 / tenview=十视图派生）；找不到下拉（旧页面缓存）则跳过不误写。
  const rfSel = document.getElementById('cfgKeyframeRefSource');
  const refSource = rfSel ? (rfSel.value === 'tenview' ? 'tenview' : 'classic') : null;
  // 镜头配方开关：下拉只在配置页存在；旧页面缓存找不到时跳过，不误写 0。
  const raSel = document.getElementById('cfgRecipeAssign');
  const raVal = raSel ? (raSel.value === '0' ? 0 : 1) : null;
  // ⑨ 参考图与省钱开关：只写「页面上真的存在」的控件，旧页面缓存不会把缺省值误写进 config。
  const chkVal = (id) => {
    const el = document.getElementById(id);
    return el ? !!el.checked : null;
  };
  const refKf = chkVal('cfgRefKeyframe');
  const refHint = chkVal('cfgRefHint');
  const onlyChanged = chkVal('cfgOnlyChanged');
  const styleEnf = chkVal('cfgStyleLockEnforce');
  const charTurn = chkVal('cfgCharFullTurn');
  const refMax = numOf('cfgRefMax', 5, 2, 5);
  const tvRefSel = document.getElementById('cfgTenViewRefs');
  const tvRefs = tvRefSel && ['both', 'front', 'face', 'none'].includes(tvRefSel.value)
    ? tvRefSel.value : null;
  // 两个设置卡片共用本函数：代理必定带上；十视图模式/优先级仅在下拉存在时一并写回。
  const cfg = { https_proxy: val };
  if (tvMode) cfg.ten_view_mode = tvMode;
  if (tvPriority) cfg.ten_view_direct_priority = tvPriority;
  if (refSource) cfg.keyframe_ref_source = refSource;
  // 并发（多线程）数量：读输入框、钳到各自范围；找不到元素（旧页面缓存）则跳过不误写。
  const concPairs = [
    ['llm_concurrency', numOf('cfgLlmConcurrency', 3, 1, 6)],
    ['keyframe_concurrency', numOf('cfgKeyframeConcurrency', 4, 1, 8)],
    ['drift_qc_concurrency', numOf('cfgDriftConcurrency', 3, 1, 8)],
    ['tenview_concurrency', numOf('cfgTenviewConcurrency', 3, 1, 8)],
    ['max_concurrent_jobs', numOf('cfgMaxConcurrentJobs', 1, 0, 8)],
  ];
  for (const [k, v] of concPairs) if (v !== null) cfg[k] = v;
  if (raVal !== null) cfg.recipe_assign = raVal;
  // ⑨ 参考图 / 省钱开关（null = 页面上没这个控件，跳过不误写）
  if (refKf !== null) cfg.video_ref_keyframe = refKf;
  if (refHint !== null) cfg.video_ref_hint = refHint;
  if (onlyChanged !== null) cfg.video_only_changed = onlyChanged;
  if (styleEnf !== null) cfg.style_lock_enforce = styleEnf;
  if (charTurn !== null) cfg.character_full_turn_views = charTurn;
  if (refMax !== null) cfg.video_ref_max = refMax;
  if (tvRefs !== null) cfg.ten_view_refs = tvRefs;
  // 出片画幅：找不到下拉（旧页面缓存）就不写，避免把默认值当成用户设置覆盖掉。
  const aspEl = document.getElementById('cfgAspectRatio');
  if (aspEl && ['16:9', '9:16', '1:1'].includes(aspEl.value)) {
    cfg.aspect_ratio = aspEl.value;
  }
  try {
    const res = await fetch(API + '/api/config', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(cfg),
    });
    const d = await res.json();
    if (!res.ok) throw new Error(d.error || '保存失败');
    const tvMsg = tvMode
      ? ` · 十视图: ${tvMode === 'direct' ? '直接生成' : '代码拼接'}`
        + (tvMode === 'direct' && tvPriority
           ? `（${tvPriority === 'txtonly' ? '纯文本优先' : '图生图优先'}）` : '')
      : '';
    const concSaved = concPairs.filter(([, v]) => v !== null);
    const concMsg = concSaved.length
      ? ` · 并发: ${concSaved.map(([k, v]) => v).join('/')}` : '';
    const raMsg = raVal !== null ? ` · 镜头配方: ${raVal ? '开启' : '关闭'}` : '';
    const refMsg = refKf !== null
      ? ` · 参考图: 上限${refMax}张${refKf ? '' : '·不含关键帧'}${refHint ? '' : '·无图序说明'}`
      : '';
    const saveMsg = onlyChanged || styleEnf || charTurn || tvRefs
      ? ` · 省钱/十视图: ${[onlyChanged ? '只重出变更段' : '', styleEnf ? '画风锁强制' : '',
          charTurn ? '含侧背视图' : '', tvRefs ? `refs=${tvRefs}` : ''].filter(Boolean).join('/')}`
      : '';
    if (val && d.proxy_alive === false) {
      toast('⚠ 配置已保存，但代理 ' + val + ' 探测不通（端口未监听）——出站会自动改为直连，不会卡到超时' + tvMsg + concMsg + raMsg + refMsg + saveMsg, 'error');
    } else {
      toast('配置已保存' + (val ? '（代理: ' + val + ' · 已探测可达）' : '（直连模式）') + tvMsg + concMsg + raMsg + refMsg + saveMsg);
    }
  } catch (e) { toast('保存失败: ' + e.message, 'error'); }
}

