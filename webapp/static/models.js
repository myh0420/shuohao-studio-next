// 由 index.html 拆出：模型配置 / 新增模型 / 能力表 / 故障转移 / 主密钥
// 顶层函数保持全局，供 HTML 内联 onclick/onchange 调用

// ── 模型配置 ────────────────────────────────────────
let modelProfiles = [];
let lastModelsData = { defaults: {}, profiles: [] };
let modelFamilies = {};

// ── 新增模型（协议族） ─────────────────────────────────
async function loadModelFamilies() {
  try {
    const res = await fetch(API + '/api/models/families');
    const data = await res.json();
    modelFamilies = data.families || {};
    const sel = document.getElementById('newFam');
    sel.innerHTML = '<option value="">-- 选择 --</option>';
    for (const [fid, f] of Object.entries(modelFamilies)) {
      const opt = document.createElement('option');
      opt.value = fid;
      opt.textContent = f.label;
      sel.appendChild(opt);
    }
  } catch (e) { console.error(e); }
}

function onFamChange() {
  const fid = document.getElementById('newFam').value;
  const fam = modelFamilies[fid];
  const baseEl = document.getElementById('newBase');
  const capEl = document.getElementById('newCapFields');
  const tplEl = document.getElementById('newTemplate');
  if (!fam) {
    baseEl.value = '';
    capEl.innerHTML = '';
    tplEl.textContent = '';
    return;
  }
  const baseVal = (fam.defaults && fam.defaults.api_base) || '';
  baseEl.value = baseVal;
  const caps = fam.capabilities || {};
  let html = '';
  let tplParts = [];
  for (const cap of ['llm', 'image', 'video']) {
    if (!caps[cap]) continue;
    const d = (fam.defaults && fam.defaults[cap]) || {};
    const tpl = (fam.template && fam.template[cap]) || '';
    const capLabel = cap === 'llm' ? '对话' : cap === 'image' ? '图片' : '视频';
    if (tpl) {
      tplParts.push('【' + capLabel + '】\n' + tpl.replaceAll('{api_base}', baseVal));
    }
    html += `
      <div style="border:1px solid var(--border);border-radius:8px;padding:10px;margin-top:8px">
        <label style="display:flex;align-items:center;gap:6px;font-size:13px;font-weight:600">
          <input type="checkbox" id="cap_${cap}" checked> 启用${capLabel}
        </label>
        <div class="form-row" style="margin-top:8px">
          <div class="form-group">
            <label class="form-label">${capLabel} 模型 ID</label>
            <input type="text" class="form-input" id="mid_${cap}" value="${(d.model_id||'').replace(/"/g,'&quot;')}">
          </div>
          <div class="form-group">
            <label class="form-label">${capLabel} 端点</label>
            <input type="text" class="form-input" id="ep_${cap}" value="${(d.endpoint||'').replace(/"/g,'&quot;')}">
          </div>
        </div>
      </div>`;
  }
  capEl.innerHTML = html;
  tplEl.textContent = tplParts.join('\n\n') || '(该协议族未提供模版)';
  const msg = document.getElementById('newModelMsg');
  if (msg) { msg.textContent = fam.note || ''; msg.style.color = 'var(--text2)'; }
}

async function saveNewModel() {
  const msg = document.getElementById('newModelMsg');
  const fid = document.getElementById('newFam').value;
  const name = document.getElementById('newName').value.trim();
  const label = document.getElementById('newLabel').value.trim();
  const base = document.getElementById('newBase').value.trim();
  const env = document.getElementById('newEnv').value.trim();
  if (!fid || !name) {
    msg.style.color = '#e5484d';
    msg.textContent = '请先选择协议族并填写模型名称';
    return;
  }
  const fam = modelFamilies[fid];
  const caps = (fam && fam.capabilities) || {};
  const overrides = { llm: null, image: null, video: null };
  for (const cap of ['llm', 'image', 'video']) {
    if (!caps[cap]) continue;
    const cb = document.getElementById('cap_' + cap);
    if (cb && !cb.checked) continue;
    const mid = document.getElementById('mid_' + cap).value.trim();
    const ep = document.getElementById('ep_' + cap).value.trim();
    if (mid || ep) overrides[cap] = { endpoint: ep, model_id: mid };
  }
  const body = {
    family: fid, name: name, label: label, api_base: base, env_key: env,
    llm: overrides.llm, image: overrides.image, video: overrides.video,
  };
  try {
    const res = await fetch(API + '/api/models/profile', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const d = await res.json();
    if (!res.ok) throw new Error(d.error || '保存失败');
    msg.style.color = '#30a46c';
    msg.textContent = '✓ 已新增模型「' + name + '」，请到上方「模型选择」设为默认，并在「API Key 管理」配置密钥。';
    loadModels();
  } catch (e) {
    msg.style.color = '#e5484d';
    msg.textContent = '新增失败: ' + e.message;
  }
}

async function loadModels() {
  try {
    const res = await fetch(API + '/api/models');
    const data = await res.json();
    modelProfiles = data.profiles || [];
    lastModelsData = data;

    // 填充下拉框
    const llmSel = document.getElementById('llmModel');
    const imgSel = document.getElementById('imgModel');
    const vidSel = document.getElementById('vidModel');
    const visionSel = document.getElementById('visionModel');
    const ttsSel = document.getElementById('ttsModel');  // 旧页面缓存可能没有，下面都做空值保护
    llmSel.innerHTML = '<option value="">-- 选择 --</option>';
    imgSel.innerHTML = '<option value="">-- 选择 --</option>';
    vidSel.innerHTML = '<option value="">-- 选择 --</option>';
    visionSel.innerHTML = '<option value="">-- 选择 --</option>';
    if (ttsSel) ttsSel.innerHTML = '<option value="">-- 选择 --</option>';

    for (const p of modelProfiles) {
      const tagTxt = p.tag ? `【${p.tag}】` : '';
      if (p.supports_llm) {
        const opt = document.createElement('option');
        opt.value = p.name;
        opt.textContent = `${p.label}${tagTxt} ${p.is_default_llm ? '✓' : ''}`;
        llmSel.appendChild(opt);
      }
      if (p.supports_image) {
        const opt = document.createElement('option');
        opt.value = p.name;
        opt.textContent = `${p.label}${tagTxt} ${p.is_default_image ? '✓' : ''}`;
        imgSel.appendChild(opt);
      }
      if (p.supports_video) {
        const opt = document.createElement('option');
        opt.value = p.name;
        opt.textContent = `${p.label}${tagTxt} ${p.is_default_video ? '✓' : ''}`;
        vidSel.appendChild(opt);
      }
      // ⑩ 漂移检测视觉模型 = 能接受 image_url 的 vision chat profile。
      // 👁 = 配置里显式标注 llm.vision=true；? = 老配置未标注（兼容保留，建议先实测）。
      if (p.supports_vision) {
        const opt = document.createElement('option');
        opt.value = p.name;
        const vTag = p.vision_capable ? '👁' : '?';
        const mid = p.vision_model_id ? ' · ' + p.vision_model_id : '';
        opt.textContent = `${vTag} ${p.label}${tagTxt}${mid} ${p.is_default_vision ? '✓' : ''}`;
        opt.title = p.vision_capable
          ? '已显式标注视觉能力（llm.vision=true）'
          : '未标注视觉能力（老配置兼容保留；用于 ⑩ 前建议先用双图测试确认能看图）';
        visionSel.appendChild(opt);
      }
      // ⑫ TTS 配音模型 = 带 tts 段的 profile（edge-tts / 8796 网关；Agnes 无 TTS 端点，不列入）
      if (p.supports_tts && ttsSel) {
        const opt = document.createElement('option');
        opt.value = p.name;
        opt.textContent = `${p.label}${tagTxt}${p.tts_engine ? ' · ' + p.tts_engine : ''} ${p.is_default_tts ? '✓' : ''}`;
        ttsSel.appendChild(opt);
      }
    }

    // 设置当前默认值
    llmSel.value = data.defaults?.llm_profile || '';
    imgSel.value = data.defaults?.image_profile || '';
    vidSel.value = data.defaults?.video_profile || '';
    visionSel.value = data.defaults?.vision_profile || '';
    if (ttsSel) ttsSel.value = data.defaults?.tts_profile || '';
    
    updateModelStatus(data);
    renderFailover(data);
    renderCapTable(data.profiles || []);
    renderModelKeys();
    loadMasterKeyStatus();
    loadModelFamilies();
  } catch (e) { console.error(e); }
}

// ── 模型能力表：全 profile × 对话/图片/视频 × Key 状态 + 轻量探测 ──────
const CAP_KEY_BADGE = { credentials: '🔑配置', env: '🌱环境变量', local: '🆓本地免Key', none: '✗ 无Key' };
function renderCapTable(profiles) {
  const box = document.getElementById('capTable');
  if (!box) return;
  if (!profiles.length) { box.innerHTML = '<div style="color:var(--text2);font-size:13px;">暂无模型配置。</div>'; return; }
  const cap = (ok, star) => ok ? `<span style="color:var(--ok,#3d8b4f);">✓${star ? '★' : ''}</span>` : '<span style="color:var(--text2);opacity:.4;">—</span>';
  // ⑩ 视觉列：👁=显式标注能看图，?=老配置未标注（兼容保留），—=不具备
  const visCap = (p) => p.vision_capable
    ? `<span style="color:var(--ok,#3d8b4f);" title="llm.vision=true，已显式标注视觉能力">👁${p.is_default_vision ? '★' : ''}</span>`
    : (p.supports_vision
        ? '<span style="color:var(--text2);" title="未标注视觉能力，用于 ⑩ 前建议实测">?</span>'
        : '<span style="color:var(--text2);opacity:.4;">—</span>');
  const keyBadge = (p) => {
    if (!p.has_api_key) return `<span style="color:var(--danger,#c33);font-size:11px;">${CAP_KEY_BADGE.none}</span>`;
    return `<span style="color:var(--ok,#3d8b4f);font-size:11px;">${CAP_KEY_BADGE[p.key_source] || '✓'}</span>`;
  };
  box.innerHTML = '<table style="width:100%;border-collapse:collapse;font-size:12px;">'
    + '<thead><tr style="border-bottom:2px solid var(--border);text-align:left;color:var(--text2);">'
    + '<th style="padding:6px 8px;">模型</th><th style="padding:6px 8px;">启用</th><th style="padding:6px 8px;">对话</th><th style="padding:6px 8px;">图片</th>'
    + '<th style="padding:6px 8px;">视频</th><th style="padding:6px 8px;">视觉⑩</th><th style="padding:6px 8px;">TTS⑫</th><th style="padding:6px 8px;">Key</th><th style="padding:6px 8px;">连通</th><th style="padding:6px 8px;">API Base</th><th style="padding:6px 8px;"></th></tr></thead>'
    + '<tbody>'
    + profiles.map(p => `<tr style="border-bottom:1px solid var(--border);" data-profile="${esc(p.name)}">
        <td style="padding:6px 8px;white-space:nowrap;"><b>${esc(p.label || p.name)}</b>${p.tag ? ` <span style="font-size:10px;color:var(--text2);">【${esc(p.tag)}】</span>` : ''}</td>
        <td style="padding:6px 8px;"><input type="checkbox" ${p.enabled === false ? '' : 'checked'} onchange="toggleModelEnabled('${esc(p.name)}', this.checked)" title="停用后该模型不参与任何生成链路"></td>
        <td style="padding:6px 8px;">${cap(p.supports_llm, p.is_default_llm)}</td>
        <td style="padding:6px 8px;">${cap(p.supports_image, p.is_default_image)}</td>
        <td style="padding:6px 8px;">${cap(p.supports_video, p.is_default_video)}</td>
        <td style="padding:6px 8px;">${visCap(p)}</td>
        <td style="padding:6px 8px;">${cap(p.supports_tts, p.is_default_tts)}</td>
        <td style="padding:6px 8px;">${keyBadge(p)}</td>
        <td style="padding:6px 8px;" class="probe-cell" id="probe-${esc(p.name)}"><span style="color:var(--text2);">未测</span></td>
        <td id="apibase-cell-${esc(p.name)}" style="padding:6px 8px;max-width:200px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${esc(p.api_base||'')}">${esc(p.api_base||'—')}</td>
        <td style="padding:6px 8px;"><button class="btn btn-secondary btn-sm" style="font-size:11px;padding:2px 10px;" onclick="probeModel('${esc(p.name)}', this)">探测</button> <button class="btn btn-secondary btn-sm" style="font-size:11px;padding:2px 10px;" onclick="editModelApiBase('${esc(p.name)}')">改Base</button></td>
      </tr>`).join('')
    + '</tbody></table>';
}

// 模型启停开关：停用的模型不参与任何生成链路（后端 get_fallback_chain /
// profile_usable 强制过滤，agnes_keyframes 旁路也已堵住）。
async function toggleModelEnabled(name, enabled) {
  try {
    const res = await fetch(API + '/api/models/enabled', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ profile: name, enabled: !!enabled }),
    });
    const d = await res.json();
    if (!res.ok) throw new Error(d.error || '操作失败');
  } catch (e) {
    alert('切换模型启用状态失败: ' + e.message);
    loadModels();  // 失败则刷新还原
  }
}

// 修改单个模型的 API Base：行内编辑（Electron 下 prompt 不可靠，改用 input）。
// 后端 /api/models/api-base 仅持久化该字段，其余配置不动。
function editModelApiBase(name) {
  const prof = (modelProfiles || []).find(x => x.name === name);
  const current = prof ? (prof.api_base || '') : '';
  const cell = document.getElementById('apibase-cell-' + name);
  if (!cell) return;
  cell.dataset.savedHtml = cell.innerHTML;                      // 取消时还原内容
  cell.dataset.savedStyle = cell.getAttribute('style') || '';   // 还原单元格样式
  // 解除单元格溢出裁剪，否则按钮会被 max-width/overflow:hidden 裁掉（上一轮只见输入框、不见按钮）
  cell.style.whiteSpace = 'normal';
  cell.style.overflow = 'visible';
  cell.style.maxWidth = 'none';
  cell.style.textOverflow = 'clip';
  cell.innerHTML = '<div style="display:flex;flex-wrap:wrap;gap:4px;align-items:center;">'
    + '<input id="apibase-input-' + name + '" type="text" style="flex:1 1 100px;min-width:80px;font-size:12px;box-sizing:border-box;" placeholder="留空则清空，回落默认地址">'
    + '<button class="btn btn-primary btn-sm" style="font-size:11px;padding:2px 8px;" onclick="saveModelApiBaseFromCell(this)">保存</button>'
    + '<button class="btn btn-secondary btn-sm" style="font-size:11px;padding:2px 8px;" onclick="cancelApiBaseEditFromCell(this)">取消</button>'
    + '</div>';
  const inp = document.getElementById('apibase-input-' + name);
  if (inp) { inp.value = current; inp.focus(); inp.select(); }  // 直接赋值，规避引号转义
}
function cancelApiBaseEditFromCell(btn) {
  const cell = btn.closest('td');
  if (cell && cell.dataset.savedHtml !== undefined) {
    cell.innerHTML = cell.dataset.savedHtml;
    cell.setAttribute('style', cell.dataset.savedStyle || '');
  }
}
async function saveModelApiBaseFromCell(btn) {
  const cell = btn.closest('td');
  const name = cell ? cell.id.replace('apibase-cell-', '') : '';
  const inp = cell ? cell.querySelector('input') : null;
  const apiBase = inp ? inp.value.trim() : '';
  try {
    const res = await fetch(API + '/api/models/api-base', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ profile: name, api_base: apiBase }),
    });
    const d = await res.json();
    if (!res.ok) throw new Error(d.error || '保存失败');
    toast('已更新「' + name + '」的 API Base');
    loadModels();  // 刷新整表（含新 Base、重置探测）
  } catch (e) {
    alert('修改 API Base 失败: ' + e.message);
    cancelApiBaseEditFromCell(btn);
  }
}

async function probeModel(name, btn) {
  const cell = document.getElementById('probe-' + name);
  if (cell) cell.innerHTML = '<span style="color:var(--text2);">…</span>';
  if (btn) btn.disabled = true;
  try {
    const res = await fetch(API + '/api/models/probe', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ profile: name }),
    });
    const d = await res.json();
    if (!res.ok) throw new Error(d.error || '探测失败');
    if (cell) cell.innerHTML = d.ok
      ? `<span style="color:var(--ok,#3d8b4f);">✓ ${d.latency_ms}ms</span>`
      : `<span style="color:var(--danger,#c33);" title="${esc(d.detail || '')}">✗ 不通</span>`;
  } catch (e) {
    if (cell) cell.innerHTML = `<span style="color:var(--danger,#c33);">✗ ${esc(e.message)}</span>`;
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function probeAllModels(btn) {
  const msg = document.getElementById('probeAllMsg');
  const rows = document.querySelectorAll('#capTable tr[data-profile]');
  if (!rows.length) return;
  btn.disabled = true;
  let done = 0;
  if (msg) msg.textContent = '探测中 0/' + rows.length;
  // 逐个串行探测（每个最多 3s，线程服务器不会阻塞其他操作）
  for (const r of rows) {
    await probeModel(r.dataset.profile, null);
    done++;
    if (msg) msg.textContent = `探测中 ${done}/${rows.length}`;
  }
  if (msg) { msg.textContent = `完成：${done} 个模型`; setTimeout(() => { msg.textContent = ''; }, 4000); }
  btn.disabled = false;
}

async function switchModel(type) {
  const elId = type === 'image' ? 'imgModel' : type === 'video' ? 'vidModel'
             : type === 'vision' ? 'visionModel' : type === 'tts' ? 'ttsModel' : 'llmModel';
  const sel = document.getElementById(elId);
  if (!sel) return;  // 旧页面缓存没有该下拉时静默跳过
  const profile = sel.value;
  if (!profile) return;
  const label = type === 'llm' ? '对话' : type === 'image' ? '图片' : type === 'video' ? '视频'
              : type === 'tts' ? 'TTS 配音' : '漂移检测视觉';
  
  try {
    const res = await fetch(API + '/api/models/default', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ type, profile }),
    });
    const data = await res.json();
    if (data.ok) {
      toast(`已切换到 ${label}模型: ${profile}`);
      loadModels(); // 刷新
    }
  } catch (e) { toast('切换失败: ' + e.message, 'error'); }
}

// ── 故障转移：开关 + 每类型优先级顺序（显式顺序覆盖自动派生） ──────
let foState = { enabled: true, orders: { llm: [], image: [], video: [], vision: [] }, manual: { llm: false, image: false, video: false, vision: false } };

function _foAutoOrder(type, data) {
  const def = (data.defaults || {})[type + '_profile'];
  const sup = (data.profiles || []).filter(p => p['supports_' + type]).map(p => p.name);
  const order = (def && sup.includes(def)) ? [def] : [];
  for (const n of sup) if (n !== def) order.push(n);
  return order;
}

function _foRender(data) {
  const box = document.getElementById('foOrders');
  if (!box) return;
  const fo = data.failover || {};
  foState.enabled = fo.enabled !== false;
  for (const t of ['llm', 'image', 'video', 'vision']) {
    const saved = Array.isArray(fo[t + '_order']) ? fo[t + '_order'] : [];
    foState.manual[t] = saved.length > 0;
    foState.orders[t] = saved.length ? saved.slice() : _foAutoOrder(t, data);
  }
  const el = document.getElementById('foEnabled');
  if (el) el.checked = foState.enabled;
  const titles = { llm: '💬 对话模型', image: '🖼️ 图片模型', video: '🎬 视频模型', vision: '🔍 漂移检测视觉模型（⑩）' };
  box.innerHTML = ['llm', 'image', 'video', 'vision'].map(t => {
    const list = foState.orders[t];
    const items = list.map((n, i) => {
      const p = modelProfiles.find(x => x.name === n);
      const label = p ? (p.label || n) : n;
      const upDisabled = i === 0 ? 'disabled' : '';
      const downDisabled = i === list.length - 1 ? 'disabled' : '';
      return `<li style="display:flex;align-items:center;gap:8px;padding:4px 6px;border:1px solid var(--border);border-radius:6px;margin-bottom:4px;">
        <span style="flex:1;font-size:13px;">${i + 1}. ${esc(label)}</span>
        <button class="btn btn-secondary btn-sm" ${upDisabled} onclick="foMove('${t}',${i},-1)">▲</button>
        <button class="btn btn-secondary btn-sm" ${downDisabled} onclick="foMove('${t}',${i},1)">▼</button>
      </li>`;
    }).join('') || '<div style="color:var(--text2);font-size:12px;">该类型暂无可用模型</div>';
    const tag = foState.manual[t]
      ? '<span style="font-size:11px;color:var(--ok,#3d8b4f);">手动顺序</span>'
      : '<span style="font-size:11px;color:var(--text2);">自动（默认优先）</span>';
    return `<div style="margin-bottom:14px;">
      <div style="display:flex;align-items:center;gap:8px;margin-bottom:6px;">
        <b style="font-size:13px;">${titles[t]}</b>${tag}
        <button class="btn btn-secondary btn-sm" onclick="foResetAuto('${t}')">恢复自动</button>
      </div>
      <ol style="list-style:none;margin:0;padding:0;">${items}</ol>
    </div>`;
  }).join('');
}

function renderFailover(data) { _foRender(data); }

function _foSnapshot() {
  // 只有「手动顺序」才写进 failover.*_order。自动派生的顺序若回灌进快照，
  // _foRender 会把它当成手动保存的顺序，点「恢复自动」后立刻又被标回手动，
  // 下一次保存还会把自动顺序固化成显式 order（四类模型都有这个老毛病）。
  const f = { enabled: foState.enabled };
  for (const t of ['llm', 'image', 'video', 'vision']) {
    f[t + '_order'] = foState.manual[t] ? foState.orders[t] : [];
  }
  return { failover: f, defaults: lastModelsData.defaults, profiles: modelProfiles };
}

function foMove(type, i, dir) {
  const arr = foState.orders[type];
  const j = i + dir;
  if (j < 0 || j >= arr.length) return;
  const tmp = arr[i]; arr[i] = arr[j]; arr[j] = tmp;
  foState.manual[type] = true;
  _foRender(_foSnapshot());
}

function foResetAuto(type) {
  foState.manual[type] = false;
  foState.orders[type] = _foAutoOrder(type, lastModelsData);
  _foRender(_foSnapshot());
}

async function saveFailover() {
  const el = document.getElementById('foEnabled');
  const payload = {
    enabled: el ? el.checked : true,
    llm_order: foState.manual.llm ? foState.orders.llm : [],
    image_order: foState.manual.image ? foState.orders.image : [],
    video_order: foState.manual.video ? foState.orders.video : [],
    vision_order: foState.manual.vision ? foState.orders.vision : [],
  };
  try {
    const res = await fetch(API + '/api/models/failover', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
    });
    const d = await res.json();
    if (d.ok) {
      const m = document.getElementById('foMsg');
      if (m) { m.textContent = '已保存'; setTimeout(() => { m.textContent = ''; }, 3000); }
      toast('✓ 故障转移设置已保存');
      loadModels();
    } else {
      toast('保存失败: ' + (d.error || ''), 'error');
    }
  } catch (e) { toast('保存失败: ' + e.message, 'error'); }
}

function updateModelStatus(data) {
  const el = document.getElementById('modelStatus');
  const parts = [];
  if (data.current_llm) {
    const t = data.current_llm.tag ? `【${data.current_llm.tag}】` : '';
    parts.push(`💬 对话: ${data.current_llm.label}${t}${data.current_llm.api_key_set ? ' ✓' : ' (无Key)'}`);
  }
  if (data.current_image) {
    const t = data.current_image.tag ? `【${data.current_image.tag}】` : '';
    parts.push(`🖼️ 图片: ${data.current_image.label}${t}${data.current_image.api_key_set ? ' ✓' : ' (无Key)'}`);
  }
  if (data.current_video) {
    const t = data.current_video.tag ? `【${data.current_video.tag}】` : '';
    parts.push(`🎬 视频: ${data.current_video.label}${t}${data.current_video.api_key_set ? ' ✓' : ' (无Key)'}`);
  }
  const _ttsName = (lastModelsData.defaults || {}).tts_profile;
  if (_ttsName) {
    const _p = (modelProfiles || []).find(x => x.name === _ttsName);
    parts.push(`🔊 配音: ${_p ? _p.label : _ttsName}`);
  }
  const _visName = (lastModelsData.defaults || {}).vision_profile;
  if (_visName) {
    const _p = (modelProfiles || []).find(x => x.name === _visName);
    parts.push(`👁 漂移检测: ${_p ? _p.label : _visName}${_p && _p.vision_capable ? '（已标注视觉）' : '（未标注，建议实测）'}`);
  }
  el.textContent = parts.join('  |  ') || '未配置模型';
}

async function renderModelKeys() {
  const el = document.getElementById('modelKeys');
  if (!modelProfiles.length) {
    el.innerHTML = '<p style="color:var(--text2);font-size:12px">暂无可用模型</p>';
    return;
  }
  let creds = {};
  try {
    const r = await fetch(API + '/api/models/credentials');
    creds = (await r.json()).profiles || {};
  } catch (e) {}

  el.innerHTML = modelProfiles.map(p => {
    const ck = creds[p.name] || { count: 0, masked: [] };
    const keysHtml = ck.masked.length
      ? ck.masked.map((m, i) => `
        <div style="display:flex;gap:8px;align-items:center;margin:4px 0">
          <code style="flex:1;font-size:11px;background:var(--surface2);padding:4px 8px;border-radius:6px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${m}</code>
          <button class="btn btn-secondary btn-sm" onclick="editModelKey('${p.name}', ${i})">编辑</button>
          <button class="btn btn-secondary btn-sm" onclick="testModelKey('${p.name}', ${i}, this)">测试</button>
          <button class="btn btn-secondary btn-sm" onclick="deleteModelKey('${p.name}', ${i})">删除</button>
        </div>`).join('')
      : '<div style="font-size:11px;color:var(--text2);margin:4px 0">（暂无 Key）</div>';
    return `
    <div style="padding:10px 0;border-bottom:1px solid var(--border)">
      <div style="display:flex;align-items:center;gap:12px">
        <div style="flex:1">
          <div style="font-weight:600;font-size:13px">${p.label}${p.tag ? ` <span style="font-size:10px;font-weight:600;color:#30a46c;background:rgba(48,164,108,.12);border:1px solid rgba(48,164,108,.35);border-radius:999px;padding:1px 7px;vertical-align:middle">${p.tag}</span>` : ''}</div>
          <div style="font-size:11px;color:var(--text2)">${p.api_base}</div>
        </div>
        <span style="font-size:11px;color:${p.has_api_key ? 'var(--success)' : 'var(--danger)'}">
          ${p.has_api_key ? '✓ 已配置' : '✗ 未配置'}${p.key_source === 'env' ? '（环境变量）' : ''} · ${ck.count} 个 Key
        </span>
      </div>
      ${keysHtml}
      <!-- 单个添加 -->
      <div style="margin-top:8px;display:flex;gap:8px;align-items:center">
        <input id="newkey-${p.name}" placeholder="新增 API Key（明文提交，服务端加密保存）" style="flex:1;padding:5px 8px;font-size:12px;border-radius:6px;border:1px solid var(--border);background:var(--surface2);color:var(--text)">
        <button class="btn btn-primary btn-sm" onclick="addModelKey('${p.name}')">➕ 单个添加</button>
        ${ck.count ? `<button class="btn btn-secondary btn-sm" onclick="clearModelKeys('${p.name}')">清空</button>` : ''}
      </div>
      <!-- 批量导入 -->
      <div style="margin-top:8px">
        <textarea id="batchkeys-${p.name}" placeholder="批量导入：每行一个 API Key&#10;sk-aaa&#10;sk-bbb&#10;sk-ccc" style="width:100%;height:60px;resize:vertical;font-size:12px;padding:6px 8px;border-radius:6px;border:1px solid var(--border);background:var(--surface2);color:var(--text);font-family:inherit"></textarea>
        <div style="display:flex;gap:8px;margin-top:6px">
          <button class="btn btn-primary btn-sm" onclick="batchAddKeys('${p.name}')">📋 批量导入</button>
        </div>
      </div>
    </div>`;
  }).join('');
}

async function addModelKey(profile) {
  const inp = document.getElementById('newkey-' + profile);
  const key = (inp.value || '').trim();
  if (!key) { toast('请输入 Key', 'error'); return; }
  try {
    const res = await fetch(API + '/api/models/credentials', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ profile, key }),
    });
    const d = await res.json();
    if (!d.ok) { toast('保存失败: ' + (d.error || ''), 'error'); return; }
    toast(`已添加 ${profile} Key（现 ${d.count} 个，生成时随机取用）`);
    loadModels();
  } catch (e) { toast('保存失败: ' + e.message, 'error'); }
}

async function batchAddKeys(profile) {
  const ta = document.getElementById('batchkeys-' + profile);
  const text = (ta.value || '').trim();
  if (!text) { toast('请粘贴要导入的 Key（每行一个）', 'error'); return; }
  const keys = text.split('\n').map(s => s.trim()).filter(Boolean);
  if (!keys.length) { toast('没有有效 Key', 'error'); return; }
  // 过滤掉明显是占位符的
  const placeholders = ['', 'test', 'sk-test123', 'fal-test'];
  const valid = keys.filter(k => !placeholders.includes(k));
  if (!valid.length) { toast('过滤后没有有效 Key', 'error'); return; }
  if (valid.length < keys.length) {
    toast(`已过滤 ${keys.length - valid.length} 个占位符 Key`);
  }
  try {
    const res = await fetch(API + '/api/models/credentials/batch', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ profile, keys: valid }),
    });
    const d = await res.json();
    if (!d.ok) { toast('批量导入失败: ' + (d.error || ''), 'error'); return; }
    toast(`批量导入完成：新增 ${d.added} 个，${profile} 现共 ${d.count} 个 Key`);
    ta.value = '';
    loadModels();
  } catch (e) { toast('批量导入失败: ' + e.message, 'error'); }
}

// ── 自定义输入弹窗 ─────────────────────────────────
// Electron 不支持 window.prompt（同步原生对话框），调用后不会弹窗也不报错，
// 表现为「按钮点了没反应」。这里用 DOM 覆盖层实现 Promise 化输入框：
// resolve(输入字符串) / resolve(null) 表示取消。
function uiPrompt(opts) {
  opts = opts || {};
  return new Promise((resolve) => {
    const overlay = document.createElement('div');
    overlay.style.cssText = 'position:fixed;inset:0;z-index:10000;background:rgba(0,0,0,.55);display:flex;align-items:center;justify-content:center;padding:16px;';
    const box = document.createElement('div');
    box.style.cssText = 'width:min(460px,100%);background:var(--surface2,#232733);border:1px solid var(--border,#2e3345);border-radius:12px;padding:18px 20px;box-shadow:0 16px 48px rgba(0,0,0,.45);color:var(--text,#e8e8f0);';
    const h = document.createElement('div');
    h.textContent = opts.title || '输入';
    h.style.cssText = 'font-size:14px;font-weight:600;margin-bottom:8px;';
    box.appendChild(h);
    if (opts.message) {
      const p = document.createElement('div');
      p.textContent = opts.message;
      p.style.cssText = 'font-size:12px;color:var(--text2,#8888a0);line-height:1.6;white-space:pre-wrap;margin-bottom:12px;';
      box.appendChild(p);
    }
    const input = document.createElement('input');
    input.type = opts.password ? 'password' : 'text';
    input.value = opts.value || '';
    input.placeholder = opts.placeholder || '';
    input.style.cssText = 'width:100%;box-sizing:border-box;padding:8px 10px;font-size:13px;border-radius:8px;border:1px solid var(--border,#2e3345);background:var(--surface,#1a1d27);color:var(--text,#e8e8f0);font-family:inherit;';
    box.appendChild(input);
    const row = document.createElement('div');
    row.style.cssText = 'display:flex;gap:8px;justify-content:flex-end;margin-top:16px;';
    const cancel = document.createElement('button');
    cancel.className = 'btn btn-secondary btn-sm';
    cancel.textContent = '取消';
    const ok = document.createElement('button');
    ok.className = 'btn btn-primary btn-sm';
    ok.textContent = opts.confirmText || '确定';
    row.appendChild(cancel);
    row.appendChild(ok);
    box.appendChild(row);
    overlay.appendChild(box);
    document.body.appendChild(overlay);

    let done = false;
    const cleanup = (result) => {
      if (done) return;
      done = true;
      document.removeEventListener('keydown', onKey);
      overlay.remove();
      resolve(result);
    };
    const onKey = (e) => {
      if (e.key === 'Escape') { e.preventDefault(); cleanup(null); }
      else if (e.key === 'Enter') { e.preventDefault(); cleanup(input.value); }
    };
    document.addEventListener('keydown', onKey);
    cancel.onclick = () => cleanup(null);
    ok.onclick = () => cleanup(input.value);
    overlay.onclick = (e) => { if (e.target === overlay) cleanup(null); };
    input.focus();
    input.select();
  });
}

async function testModelKey(profile, index, btn) {
  // 「测试」= 用已保存的当前 Key 发一次最小请求验证能否正常工作，无需用户重新输入。
  // 只传 (profile,index)，服务端自行解密当前凭据；明文不出服务端。
  toast('正在用当前 Key 测试 ' + profile + '[' + index + '] …');
  if (btn) btn.disabled = true;
  try {
    const res = await fetch(API + '/api/models/credentials/test', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ profile, index }),
    });
    const d = await res.json();
    if (!res.ok) throw new Error(d.error || '测试失败');
    if (d.ok) {
      toast(`✓ ${profile}[${index}] 测试通过（HTTP ${d.status}${d.type ? ', ' + d.type : ''}）`, 'success');
    } else {
      toast(`✗ ${profile}[${index}] 测试失败（HTTP ${d.status || '?'}: ${(d.error || '').slice(0, 80)}）`, 'error');
    }
  } catch (e) { toast('测试失败: ' + e.message, 'error'); }
  finally { if (btn) btn.disabled = false; }
}

async function editModelKey(profile, index) {
  // 「编辑」= 先回显该 Key 的原有明文，用户在此基础上修改替换。
  let current = '';
  try {
    const r = await fetch(API + '/api/models/credentials/reveal', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ profile, index }),
    });
    const rd = await r.json();
    if (r.ok && rd.ok) current = rd.key || '';
    else toast('读取原 Key 失败：' + (rd.error || '服务端可能未重启') + '（可手动输入新值）', 'error');
  } catch (e) {
    toast('读取原 Key 失败：' + e.message + '（可手动输入新值）', 'error');
  }
  const key = await uiPrompt({
    title: '修改 ' + profile + '[' + index + '] 的 API Key',
    message: current ? '已回填原有 Key，可直接修改后点「保存」替换' : '输入新的 API Key 明文覆盖该 Key',
    value: current,
    placeholder: 'API Key 明文',
    confirmText: '保存',
  });
  if (key === null) return;
  if (!key.trim()) { toast('Key 不能为空', 'error'); return; }
  try {
    const res = await fetch(API + '/api/models/credentials', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ profile, index, key: key.trim() }),
    });
    const d = await res.json();
    if (!d.ok) { toast('修改失败: ' + (d.error || ''), 'error'); return; }
    toast(`已修改 ${profile}[${index}]`);
    loadModels();
  } catch (e) { toast('修改失败: ' + e.message, 'error'); }
}

async function deleteModelKey(profile, index) {
  if (!confirm(`确认删除 ${profile} 的第 ${index} 个 Key？`)) return;
  try {
    const res = await fetch(API + '/api/models/credentials', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ profile, index, action: 'delete' }),
    });
    const d = await res.json();
    if (!d.ok) { toast('删除失败: ' + (d.error || ''), 'error'); return; }
    toast(`已删除 ${profile}[${index}]（剩 ${d.count} 个）`);
    loadModels();
  } catch (e) { toast('删除失败: ' + e.message, 'error'); }
}

async function clearModelKeys(profile) {
  if (!confirm(`确认清空 ${profile} 的全部 Key？`)) return;
  try {
    const res = await fetch(API + '/api/models/credentials', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ profile, action: 'clear' }),
    });
    const d = await res.json();
    if (!d.ok) { toast('清空失败: ' + (d.error || ''), 'error'); return; }
    toast(`已清空 ${profile}`);
    loadModels();
  } catch (e) { toast('清空失败: ' + e.message, 'error'); }
}

// ── 主密钥 ──────────────────────────────────────────
async function loadMasterKeyStatus() {
  try {
    const res = await fetch(API + '/api/models/master-key');
    const d = await res.json();
    const el = document.getElementById('masterKeyStatus');
    if (d.set) {
      el.innerHTML = `当前主密钥：${d.masked} <span style="color:var(--text2)">（来源：${d.source === 'file' ? '文件' : '环境变量'}）</span>`;
    } else {
      el.innerHTML = '<span style="color:var(--warning)">未设置主密钥 —— 请在下方输入并保存，否则无法加密存储 API Key</span>';
    }
  } catch (e) {}
}

async function saveMasterKey() {
  const inp = document.getElementById('masterKeyInput');
  const key = (inp.value || '').trim();
  if (!key) { toast('请输入主密钥', 'error'); return; }
  if (key.length < 4) { toast('主密钥至少 4 位', 'error'); return; }
  try {
    const res = await fetch(API + '/api/models/master-key', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ master_key: key }),
    });
    const d = await res.json();
    if (!res.ok) {
      if (d.need_confirm) {
        if (!confirm('检测到已有加密凭据，更换主密钥会导致旧密文无法解密。确定继续吗？')) return;
        const res2 = await fetch(API + '/api/models/master-key', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ master_key: key, confirm: true }),
        });
        const d2 = await res2.json();
        if (!d2.ok) { toast('保存失败: ' + (d2.error || ''), 'error'); return; }
      } else {
        toast('保存失败: ' + (d.error || ''), 'error');
        return;
      }
    }
    toast(`主密钥已保存（${d.masked}）`);
    inp.value = '';
    loadMasterKeyStatus();
  } catch (e) { toast('保存失败: ' + e.message, 'error'); }
}

