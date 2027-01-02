/* lanes_02_submit_sfx.js — 支路工作台第 2/12 片（P192 从 lanes.js 单 IIFE 切出）
 *
 * 职责：提交与试听：口播提交、行上试听、4K 档选择、改一镜、提案
 * 原行号：L1145-L2289（lanes.js 13803 行，切前快照在 archive/2027-01-02_p192/）
 *
 * 为什么是平铺而不是命名空间：P192 拍板「继续全局平铺，靠 <script> 顺序」。
 * 本片里的 function / const / let 都在 script 顶层，跨片共享全局词法环境；
 * 因此：
 *   1) 本片必须排在 lanes.html 里第 2 个（前一片之后、后一片之前），顺序不能换；
 *   2) 片内不要再包 IIFE —— 包了就把后面的片挡在外面了；
 *   3) 片与片之间不要出现同名顶层声明（重复 const/let 会直接 SyntaxError）。
 * 判据：scripts/check_js_parts.py 校验「拼接等价 + 无重名 + HTML 顺序一致」。
 */
'use strict';

function renderProposal(d, err, msg) {
  const card = $('talkCard');
  if (!card) return;
  const old = $('proposalBox');
  if (old) old.remove();
  if (err || !d) {
    card.insertAdjacentHTML('afterbegin', `<div id="proposalBox" style="margin:0 0 12px;padding:10px 12px;
        border:1px solid #e06c75;border-radius:10px;background:rgba(224,108,117,.06);font-size:12px;line-height:1.7">
      <div style="color:#e06c75;font-weight:600">📋 分镜提案算不出来</div>
      <div class="hint" style="word-break:break-all">${esc(err || '未知错误')}</div>
      <div style="margin-top:8px"><button class="ghost" id="propClose" type="button">关闭</button></div>
    </div>`);
    if ($('propClose')) $('propClose').addEventListener('click', () => { const b = $('proposalBox'); if (b) b.remove(); });
    return;
  }
  const rows = (d.sentences || []).map(s => `<tr>
      <td style="color:var(--fg3);width:20px;vertical-align:top;padding:3px 4px 3px 0">${s.i}</td>
      <td style="padding:3px 4px"><textarea data-pi="${s.i}" rows="1" spellcheck="false"
        style="width:100%;box-sizing:border-box;resize:vertical;padding:3px 5px;border-radius:5px;
               border:1px solid #2a3442;background:#12171f;color:#dfe4ec;font:inherit;line-height:1.55">${esc(s.text)}</textarea></td>
      <td style="color:var(--fg3);width:42px;text-align:right;padding:3px 4px">${s.chars} 字</td>
      <td style="width:48px;text-align:right;padding:3px 4px;color:#7cc4ff">${Number(s.est_sec).toFixed(1)}s</td>
      <td style="width:46px;text-align:right;padding:3px 4px;color:var(--fg3)">${esc(PROP_LABEL[s.type] || s.type || '')}</td>
    </tr>`).join('');
  const warns = (d.warns || []).map(w => `<div style="color:#e0a63a">⚠ ${esc(w)}</div>`).join('');
  const srcColor = d.cps_source === 'base' ? '#e0a63a' : '#7ea6c9';
  card.insertAdjacentHTML('afterbegin', `<div id="proposalBox" style="margin:0 0 12px;padding:10px 12px;
      border:1px solid #3f6ea8;border-radius:10px;background:rgba(89,167,255,.06);font-size:12px;line-height:1.7">
    <div style="color:#9fd0ff;font-weight:600">📋 分镜提案 · ${d.count} 句 / ${d.chars} 字 / 约 ${fmtT(d.total_sec)} / 约 ${d.est_shots || '?'} 块图板</div>
    <div class="hint" style="color:${srcColor}">依据：${esc(d.cps_note || '')} ${esc(d.rate || '')}</div>
    ${msg ? `<div style="color:#e0a63a">${esc(msg)}</div>` : ''}
    <table style="width:100%;border-collapse:collapse;margin-top:5px;font-size:12px">
      <tr style="color:var(--fg3)"><th style="text-align:left;font-weight:400;padding:0 4px 2px 0">#</th>
        <th style="text-align:left;font-weight:400;padding:0 4px 2px">文案（可改）</th>
        <th style="text-align:right;font-weight:400;padding:0 4px 2px">字数</th>
        <th style="text-align:right;font-weight:400;padding:0 4px 2px">预估</th>
        <th style="text-align:right;font-weight:400;padding:0 0 2px 4px">板型</th></tr>
      ${rows}
    </table>
    ${warns ? `<div style="margin-top:5px">${warns}</div>` : ''}
    <div class="hint" style="margin-top:5px">改完文案点「↻ 重新估算」：切句方式变了会直接刷新这张表（T1 用的就是同一个切句函数）。</div>
    <div style="margin-top:8px;display:flex;gap:8px;flex-wrap:wrap">
      <button class="btn-primary" id="propGo" type="button">确认并开始</button>
      <button class="ghost" id="propAgain" type="button">↻ 重新估算</button>
      <button class="ghost" id="propTake" type="button" title="只把这张表里的文案写回编辑器，不提交">只改稿</button>
      <button class="ghost" id="propClose2" type="button">关闭</button>
    </div>
  </div>`);
  const box = $('proposalBox');
  box.scrollIntoView({ behavior: 'smooth', block: 'nearest' });

  const again = async (keepMsg) => {
    const text = propRowsText(box);
    if (!text) { laneMsg('提案里没有可用句子', false); return; }
    try {
      const d2 = await fetchProposal(text);
      renderProposal(d2, null, keepMsg || '');
    } catch (e) { renderProposal(null, e.message); }
  };
  $('propAgain').addEventListener('click', () => again(''));
  $('propTake').addEventListener('click', () => {
    const text = propRowsText(box);
    if (!text) return;
    $('script').value = text;
    updateEstimate();
    propDoc = null;     // 稿改了、提案没跟着重算：不拿旧提案去签字
    box.remove();
    laneMsg('已把提案里的文案写回编辑器（没提交）', true);
  });
  $('propClose2').addEventListener('click', () => box.remove());
  $('propGo').addEventListener('click', async () => {
    const text = propRowsText(box);
    if (!text) { laneMsg('提案里没有可用句子', false); return; }
    let use = d;
    // 用户可能刚改过行：不能拿"改之前那份提案"去签字，必须按改后的稿重算一次，
    // 并且只有在"服务端切出来的句子 === 你表里这几行"时才允许带着它提交。
    if (text !== d.text) {
      try { use = await fetchProposal(text); }
      catch (e) { renderProposal(null, e.message); return; }
      const same = (use.sentences || []).map(x => x.text).join('\n') === text;
      if (!same) {
        renderProposal(use, null, '改动会改变切分：现在是 ' + use.count + ' 句，表已按新切分刷新，看一眼再确认');
        return;
      }
    }
    $('script').value = text;
    updateEstimate();
    propDoc = use;
    box.remove();
    submit();
  });
}

// 体检抽屉里的第 4 节：只报一个总数，逐行改在「📋 分镜提案」面板里做（不抢体检的按钮）
const paintPrecheckProposal = async () => {
  const el = $('pcProp');
  if (!el) return;
  const text = ($('script') && $('script').value || '').trim();
  if (!text) { el.textContent = ''; return; }
  try {
    const d = await fetchProposal(text);
    const el2 = $('pcProp');
    if (!el2) return;
    el2.innerHTML = `📋 分镜提案：${d.count} 句 / ${d.chars} 字 / 约 ${fmtT(d.total_sec)} / 约 ${d.est_shots || '?'} 块图板`
      + `<span style="color:var(--fg3)"> · ${esc(d.cps_note || '')}</span>`;
  } catch (e) {
    const el2 = $('pcProp');
    if (el2) el2.textContent = '📋 分镜提案算不出来：' + e.message;
  }
};

// ── 基线模板库 ───────────────────────────────────────
async function loadTemplates() {
  const sel = $('talkTpl');
  if (!sel) return;
  let items = [];
  try {
    const d = await jget('/api/lanes/baselines');
    items = d.items || [];
  } catch (e) { return; }
  S.tpls = items;
  const cur = sel.value;
  sel.innerHTML = '<option value="">不用模板（手填路径）</option>' + items.map(t => {
    // 坏模板以前被后端静默跳过：下拉里凭空消失，用户既不知道也删不掉。
    // 现在带原因列出来，选中后点 🗑 就能清掉。
    const probs = t.problems || [];
    if (probs.length) {
      const nm = String(t.name || t.id).replace(/[\\/]+$/, '');
      return `<option value="tpl:${esc(t.id)}" data-broken="1">⚠ 坏模板：${esc(nm)} · ${esc(probs[0])}</option>`;
    }
    const bits = [];
    if (t.shots) bits.push(t.shots + ' 镜');
    if (t.avg_shot_sec) bits.push('均 ' + Number(t.avg_shot_sec).toFixed(2) + 's');
    if (t.talk_rate) bits.push(t.talk_rate);
    const name = String(t.name || t.id).replace(/[\\/]+$/, '');
    const ar = t.aspect_ratio ? ` data-ar="${esc(t.aspect_ratio)}"` : '';
    return `<option value="tpl:${esc(t.id)}"${ar}>${esc(name)}${bits.length ? ' · ' + esc(bits.join(' / ')) : ''}</option>`;
  }).join('');
  // 当前填的值就是某个模板时，把下拉同步过去
  const v = ($('talkBaseline').value || '').trim();
  if (sel.querySelector(`option[value="${v.replace(/"/g, '\\"')}"]`)) sel.value = v;
  else if (cur) sel.value = '';
  const hint = $('tplHint');
  if (hint) {
    const bad = items.filter(t => (t.problems || []).length);
    hint.textContent = bad.length
      ? `⚠ 模板库里有 ${bad.length} 个坏模板（选中后点 🗑 删掉）：` + bad.map(b => b.name || b.id).join('、')
      : '';
    hint.hidden = !bad.length;
  }
  syncTplDelBtn();
}

// 删除按钮只在选中模板时出现；点第一次进入「确认」态，3 秒内再点才真删。
// 不用 window.confirm：原生弹窗会卡住渲染器（实测整个页面 evaluate 都会超时）。
function syncTplDelBtn() {
  const btn = $('tplDelBtn');
  const sel = $('talkTpl');
  if (!btn || !sel) return;
  btn.hidden = !sel.value;
  btn.dataset.armed = '';
  btn.textContent = '🗑';
}

async function deleteTemplate() {
  const sel = $('talkTpl');
  const btn = $('tplDelBtn');
  const ref = sel ? sel.value : '';
  if (!ref) return;
  if (!btn || !btn.dataset.armed) {
    if (btn) {
      btn.dataset.armed = '1';
      btn.textContent = '确认删除？';
      setTimeout(() => {
        if (!btn || !btn.dataset.armed) return;
        btn.dataset.armed = '';
        btn.textContent = '🗑';
      }, 3000);
    }
    return;
  }
  btn.dataset.armed = '';
  btn.textContent = '🗑';
  const opt = sel.selectedOptions && sel.selectedOptions[0];
  const label = (opt ? opt.textContent.trim() : ref)
    .replace(/^⚠ 坏模板：/, '');
  try {
    const r = await fetch(API + '/api/lanes/baselines/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id: ref.replace('tpl:', '') }),
    });
    const res = await r.json().catch(() => ({}));
    if (!r.ok || !res.ok) throw new Error(res.error || '删不掉（可能已被删）');
    if ($('talkBaseline') && $('talkBaseline').value.trim() === ref) $('talkBaseline').value = '';
    await loadTemplates();
    laneMsg('已删除模板：' + label, true);
  } catch (e) {
    laneMsg('删模板失败：' + e.message, false);
  }
}

function onPickTemplate() {
  const sel = $('talkTpl');
  const v = sel ? sel.value : '';
  if (!v) { return; }
  // 坏模板：选中就当场说清楚，别等提交时才报错；也不要把 tpl: 塞进基线框里
  const broken = sel.selectedOptions && sel.selectedOptions[0]
    ? sel.selectedOptions[0].getAttribute('data-broken') : '';
  if (broken) {
    if ($('talkBaseline')) $('talkBaseline').value = '';
    laneMsg('这个模板坏了，不能拿去跑：' + String((sel.selectedOptions[0].textContent || '')
      .replace(/^⚠ 坏模板：/, '')).trim() + '。点 🗑 可以删掉它。', false);
    syncTplDelBtn();
    return;
  }
  if ($('talkBaseline')) $('talkBaseline').value = v;
  if ($('fRate')) $('fRate').value = 'auto';   // 选了模板还用手动语速，九成会困惑
  // 模板记了参考片画幅就一并切过去（16:9 基线配 9:16 画幅，镜长节奏对不上）
  const ar = sel && sel.selectedOptions && sel.selectedOptions[0]
    ? sel.selectedOptions[0].getAttribute('data-ar') : '';
  if (ar && $('fAr')) $('fAr').value = ar;
  syncTplDelBtn();
}

// 提示写哪儿：在拆片支路存模板时，口播表单可能整块是隐藏的，写进去等于没反馈
function laneMsg(text, ok) {
  const id = S.lane === 'reverse' ? 'revMsg' : 'submitMsg';
  const msg = $(id) || $('submitMsg') || $('revMsg');
  if (!msg) return;
  msg.className = 'msg ' + (ok ? 'ok' : 'err');
  msg.textContent = text;
}

async function saveBaseline() {
  const d = S.detail || {};
  const jid = (d.job || {}).id || '';
  if (!jid) return;
  const src = d.src || {};
  // 名字取自明细里的输入框（不弹 prompt：原生气泡会卡住整页，实测会阻塞渲染器）
  const input = $('tplName');
  const name = (input ? input.value : '').trim()
    || ((src.name || '参考片').replace(/\.[^.]+$/, '') + ' '
        + (src.h > src.w ? '9:16' : '16:9') + ' '
        + Number((d.baseline || {}).avg_shot_sec || 0).toFixed(2) + 's/镜');
  const ar = (src.w && src.h) ? (src.h > src.w ? '9:16' : '16:9') : '';
  try {
    const r = await fetch(API + '/api/lanes/baselines/save', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ run_id: jid, name: name, aspect_ratio: ar }),
    });
    const res = await r.json().catch(() => ({}));
    if (!r.ok || res.error) throw new Error(res.error || ('HTTP ' + r.status));
    await loadTemplates();
    const sel = $('talkTpl');
    if (sel && res.ref) {
      const has = sel.querySelector(`option[value="${res.ref}"]`);
      if (has) { sel.value = res.ref; syncTplDelBtn(); }
    }
    laneMsg('已存为模板：' + (res.item || {}).name + '（' + res.ref + '）', true);
  } catch (e) {
    laneMsg('存模板失败：' + e.message, false);
  }
}

// ── 提交 ─────────────────────────────────────────────
// 一次 POST /api/run。单条提交、批量提交都走这里，错误口径只有一处。
async function postRun(payload) {
  const r = await fetch(API + '/api/run', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  const d = await r.json().catch(() => ({}));
  if (!r.ok || d.error) throw new Error(d.error || ('HTTP ' + r.status));
  return d;
}

// ── 提交前体检（P22）──────────────────────────────────
// 表单留空输出目录时每次都是新目录，没什么可体检的；一旦填了已有目录，
// 提交前先问一次后端"这个目录上次跑完了没有"。体检本身失败不挡提交。
const precheckLane = async (lane, dir, params) => {
  const d = String(dir || '').trim();
  // 轻剪辑不用目录也能体检（验的是源片 + 那张单），别的支路必须有目录才谈得上"沿用"
  if (!d && lane !== 'cut') return null;
  try {
    let u = '/api/lanes/precheck?lane=' + encodeURIComponent(lane)
      + '&output_dir=' + encodeURIComponent(d);
    // 把当前表单这套参数一起递过去：后端才能算出「哪几步会沿用、哪几步会重算」
    if (params) u += '&params=' + encodeURIComponent(JSON.stringify(params));
    return await jget(u);
  } catch (e) {
    return null;
  }
};
// 体检结论留到提交回执里用：点完按钮就知道这次会省哪几步，不用等跑完去详情页翻
let pendingPrecheck = null;
// 点了「↻ 重算这一步」时记下那一步的名字，回执要写出来（P24）
let pendingStep = '';
const shortDir = (p) => {
  const parts = String(p || '').split(/[\\/]+/).filter(Boolean);
  return parts.slice(-2).join('\\');
};

// 体检面板：贴在表单卡片最上面。两个按钮——仍然提交 / 先不提交。
// 不用 window.confirm：内置浏览器里原生弹窗会把整页卡住（实测）。
// onStep(key, label)：点了某一行的「↻ 重算这一步」——只让这一步失效，其余照旧沿用（P24）
// 点了会连带谁：后端已经把"现在会沿用、点了就会重算"的下游列出来了（P25）
const downOf = (p, it) => (((p && p.predict && p.predict.down) || {})[it.key] || []);
const downText = (p, it) => {
  const d = downOf(p, it);
  return d.length ? `连带 ${esc(d.join('、'))}` : '不带下游';
};
const downTitle = (p, it) => {
  const d = downOf(p, it);
  return d.length
    ? `只让这一步失效重跑；下游 ${d.join('、')} 会因产物变新跟着重做`
    : '只让这一步失效重跑，下游不受影响';
};
const precheckPanel = (p, cardId, onConfirm, onStep) => {
  const card = $(cardId);
  if (!card || !p) return;
  const old = $('precheckBox');
  if (old) old.remove();
  const color = p.verdict === 'partial' ? '#e06c75' : '#e0a63a';
  // 体检只看盘上有/没有，还没跑过就没有"沿用/重算"这回事：整列都未知时干脆不画第三列，
  // 省得一列"—"让人以为是漏了数据。后端能预测时（P23），第三列改成「会沿用/会重算」。
  const anyState = (p.facts || []).some(it => it.state && it.state !== '—');
  const anyNext = (p.facts || []).some(it => it.next);
  const colOf = (v) => v === '缺' ? '#e06c75' : v === '沿用' ? '#e0a63a'
    : v === '重算' ? '#4ec9a0' : 'var(--fg3)';
  const rows = (p.facts || []).map(it => `<div style="display:flex;gap:10px;padding:1px 0">
      <span style="flex:0 0 68px;color:var(--fg3)">${esc(it.label)}</span>
      <span style="flex:1 1 auto;word-break:break-all">${esc(it.brief || '—')}</span>
      ${anyNext
        ? `<span style="flex:0 0 54px;text-align:right;color:${colOf(it.next)}">${it.next ? '会' + esc(it.next) : '—'}</span>`
          + ((it.next === '沿用' && p.predict && p.predict.step_key && it.key)
            ? `<button type="button" class="ghost" data-fstep="${esc(it.key)}" data-flabel="${esc(it.label)}"
                 title="${esc(downTitle(p, it))}"
                 style="flex:0 0 auto;padding:0 7px;font-size:10.5px;line-height:1.65;border-radius:6px">↻ 重算这一步</button>`
              + `<span style="flex:0 0 auto;color:#6b7684;font-size:10.5px;margin-left:6px">${downText(p, it)}</span>`
            : '')
        : anyState
          ? `<span style="flex:0 0 34px;text-align:right;color:${colOf(it.state)}">${esc(it.state || '缺')}</span>`
          : ''}
    </div>`).join('');
  const alerts = (p.alerts || []).map(a => `<div style="color:${a.level === 'bad' ? '#e06c75' : '#e0a63a'}">⚠ ${esc(a.text)}</div>`).join('');
  const forceLabel = p.force_key === 'reverse_force' ? '勾上强制重算再提交' : '勾上强制重算再提交';
  card.insertAdjacentHTML('afterbegin', `<div id="precheckBox" style="margin:0 0 12px;padding:10px 12px;border:1px solid ${color};
      border-radius:10px;background:rgba(255,255,255,.02);font-size:12px;line-height:1.75">
    <div style="color:${color};font-weight:600">⚠ 提交前体检 · ${esc(p.title)}</div>
    <div class="hint" style="word-break:break-all">目录：${esc(p.dir || '')}</div>
    <div class="hint" style="margin:2px 0 6px">${esc(p.hint || '')}</div>
    ${rows}
    ${(p.predict && p.predict.text) ? `<div style="margin-top:5px;color:#8fa6bd">🔮 ${esc(p.predict.text)}</div>` : ''}
    ${(p.predict && p.predict.est_text) ? `<div style="margin-top:3px;color:#7ea6c9">⏱ ${esc(p.predict.est_text)}</div>` : ''}
    ${(p.predict && p.predict.caution) ? `<div style="color:#e06c75">⚠ ${esc(p.predict.caution)}</div>` : ''}
    ${(p.predict && (p.predict.changes || []).map(c => `<div style="color:#e0a63a">⚠ ${esc(c.label)} 从「${esc(c.from || '空')}」改成「${esc(c.to || '空')}」，但判据不看参数 —— 这次仍会沿用旧产物；要按新参数重跑请勾强制重算</div>`).join('')) || ''}
    ${alerts ? `<div style="margin-top:5px">${alerts}</div>` : ''}
    <div id="pcProp" style="margin-top:6px;color:#8fa6bd"></div>
    <div style="margin-top:9px;display:flex;gap:8px;flex-wrap:wrap">
      <button class="btn-primary" id="pcGo" type="button">仍然提交</button>
      ${p.force_key ? `<button class="ghost" id="pcForce" type="button" title="${esc(forceLabel)}">${esc(forceLabel)}</button>` : ''}
      <button class="ghost" id="pcCancel" type="button">先不提交</button>
    </div>
  </div>`);
  const box = $('precheckBox');
  // 只对 talk 算提案：拆片没有"句级时长"这回事
  if (cardId === 'talkCard') paintPrecheckProposal();
  box.scrollIntoView({ behavior: 'smooth', block: 'center' });
  $('pcGo').addEventListener('click', () => { box.remove(); onConfirm(); });
  if ($('pcForce')) $('pcForce').addEventListener('click', () => {
    if (p.force_key === 'reverse_force') { if ($('forceRecompute')) $('forceRecompute').checked = true; }
    else if ($('talkForce')) $('talkForce').checked = true;
    box.remove();
    onConfirm();
  });
  $('pcCancel').addEventListener('click', () => box.remove());
  box.querySelectorAll('button[data-fstep]').forEach((b) => {
    b.addEventListener('click', () => {
      const key = b.getAttribute('data-fstep') || '';
      const label = b.getAttribute('data-flabel') || key;
      box.remove();
      if (onStep && key) onStep(key, label);
    });
  });
};

// 提交前的门：只有 partial/warn 才拦；force 已勾就不再问（用户已经决定重算）
const precheckGate = async (lane, dir, cardId, forced, params) => {
  if (!String(dir || '').trim() && lane !== 'cut') return { ok: true };
  if (forced) {
    // 勾了强制重算就不用问，但预测仍然取一次：回执要能说「这次全部重算」
    pendingPrecheck = { lane, p: await precheckLane(lane, dir, params) };
    return { ok: true };
  }
  const p = await precheckLane(lane, dir, params);
  pendingPrecheck = { lane, p };
  // 目录残缺/有告警当然要问；还有一种情况也得让人看见：**有步骤会沿用**。
  // 「↻ 重算这一步」只挂在这张面板上，如果 done 就一路直提交，按钮等于永远点不到——
  // 明明"哪一步该重做"最需要在这时候说（P25）。
  const willReuse = !!(p && p.predict && p.predict.reuse > 0);
  // 还有一种相反的死结（P26）：目录齐全、但这次**要重算好几步**（比如改了切镜灵敏度）。
  // 只按"有沿用"才弹，这种情况会一路直提交，用户既看不到预测、也点不到 ↻。
  // 质检(t6)每次都跑，它不算"值得拦一下"的重算，否则每次提交都被拦住。
  const willRedo = !!((p && p.predict && (p.predict.rows || [])).some(
    (r) => r.action !== '沿用' && r.key !== 't6'));
  // 轻剪辑每次都全跑（没有沿用的概念），所以"要重算"不算拦人的理由：
  // 否则每次点开始剪都弹一张面板，面板就变成噪音。坏单/会覆盖才拦。
  if (lane === 'cut' && p && p.verdict === 'empty' && !(p.alerts || []).length) {
    return { ok: true };
  }
  if (!p || (p.verdict !== 'partial' && p.verdict !== 'warn' && !willReuse && !willRedo)) {
    return { ok: true };
  }
  return new Promise((resolve) => {
    let settled = false;
    precheckPanel(p, cardId, () => { settled = true; resolve({ ok: true }); },
      (key, label) => {
        settled = true;
        resolve({
          ok: true, forceStep: key, stepLabel: label,
          stepKey: (p.predict && p.predict.step_key) || '',
        });
      });
    const cancel = $('pcCancel');
    // 「先不提交」：之前只把面板 remove 掉、没 resolve，Promise 悬在那儿（调用方永远在等）
    if (cancel) cancel.addEventListener('click', () => { if (!settled) resolve({ ok: false }); });
  });
};

// 等一会儿（续跑撞上"旧工作线程仍在运行"时按秒退避，不用 window.setTimeout 套 Promise）
function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms));
}

// 口播任务的 payload：参数取自表单，语速/基线的冲突在这里一次性判掉
function talkPayload(text) {
  const payload = {
    lane: 'talk',
    novel_text: text,
    aspect_ratio: $('fAr').value,
    talk_engine: 'edge-tts',
    talk_voice: $('fVoice').value,
    talk_rate: $('fRate').value,
    talk_cps: CPS[$('fRate').value] || 4.6,
    talk_style: $('fStyle').value,
  };
  // 勾了就强制重算：改了语速/音色/动效时，别让"产物比上游新"把整条链吃掉（P19）
  payload.talk_force = !!($('talkForce') && $('talkForce').checked);
  // 填了输出目录就往那里续跑（P22）：不填仍是每次新建 run-目录的老行为
  const od = ($('outDir') ? $('outDir').value : '').trim().replace(/^"|"$/g, '');
  if (od) { payload.output_dir = od; payload.reuse = true; payload.resume = true; }
  if ($('fRender')) payload.talk_render = $('fRender').value;
  if ($('fMotion')) payload.talk_motion = $('fMotion').value;
  // 镜头配方（P32）：选了配方就把展开后的三个值一起发（服务端还会再展开一次，
  // 外部调用只传 talk_recipe 也能生效）；带 zoom/dir 是为了体检能逐键对照参数。
  if ($('fRecipe') && $('fRecipe').value) {
    const r = recById($('fRecipe').value);
    payload.talk_recipe = $('fRecipe').value;
    if (r) { payload.talk_motion = r.motion; payload.talk_zoom = r.zoom; payload.talk_dir = r.dir; }
  }
  // 参考基线（拆片任务的 pace_baseline.json）：填了才带，空着等同于"不用基线"
  const base = ($('talkBaseline') ? $('talkBaseline').value : '').trim().replace(/^"|"$/g, '');
  if (base) payload.talk_baseline = base;
  // P111：插画张数上限进表单。以前只能改配置或命令行，人在页面上看不见"这一片最多几张图"。
  // 0 = 不限；非 0 时必须是 0–40 的整数，超范围当场拒（别让一个手误变成 400 张图）。
  if ($('fArtMax')) {
    const raw = String($('fArtMax').value || '').trim();
    if (raw !== '') {
      const n = Number(raw);
      if (!Number.isFinite(n) || n < 0 || n > 40) {
        throw new Error('插画上限要填 0–40 的整数（0 = 不限）');
      }
      payload.talk_art_max = Math.round(n);
    }
  }
  if ($('fRate').value === 'auto' && !base) {
    throw new Error('语速选了「跟随基线」，但参考基线没填；要么填路径，要么换成具体百分比');
  }
  return payload;
}

async function submit() {
  const text = $('script').value.trim();
  const msg = $('submitMsg');
  const btn = $('submitBtn');
  if (!text) { msg.className = 'msg err'; msg.textContent = '口播稿不能为空'; return; }
  if (text.length < 20) { msg.className = 'msg err'; msg.textContent = '太短了：至少 20 字才有成片意义'; return; }

  btn.disabled = true;
  msg.className = 'msg'; msg.textContent = '提交中…';
  let payload;
  try {
    payload = talkPayload(text);
  } catch (e) {
    msg.className = 'msg err'; msg.textContent = e.message;
    btn.disabled = false;
    return;
  }
  // 提案（P31）：只有"服务端按这段稿算过、且稿没再改"才带上——签字的那份必须
  // 就是这次要跑的那份，否则详情页的"提案 vs 实际"就是拿别人的数在验自己。
  if (propDoc && propDoc.ok && propDoc.text === text) {
    payload.talk_proposal = JSON.stringify({
      version: propDoc.version, count: propDoc.count, chars: propDoc.chars,
      total_sec: propDoc.total_sec, cps: propDoc.cps, cps_source: propDoc.cps_source,
      cps_note: propDoc.cps_note, rate: propDoc.rate, gap: propDoc.gap,
      sentences: propDoc.sentences,
    });
  }
  // 填了已有目录才体检：新目录没什么可检的，别为了形式多一次请求
  if (payload.output_dir) {
    const pcParams = {
      talk_voice: payload.talk_voice, talk_rate: payload.talk_rate,
      talk_style: payload.talk_style, talk_motion: payload.talk_motion,
      talk_render: payload.talk_render, talk_engine: payload.talk_engine,
      talk_baseline: payload.talk_baseline, talk_force: !!payload.talk_force,
      talk_recipe: payload.talk_recipe, talk_zoom: payload.talk_zoom,
      talk_dir: payload.talk_dir,
    };
    const gate = await precheckGate('talk', payload.output_dir, 'talkCard', !!payload.talk_force, pcParams);
    if (!gate || gate.ok === false) {
      msg.className = 'msg'; msg.textContent = '已停在体检这一步，没提交';
      btn.disabled = false;
      return;
    }
    // 面板里点了「↻ 重算这一步」：只把这一步的判据关掉，别的步骤照旧沿用（P24）
    if (gate.forceStep) {
      const k = gate.stepKey || 'talk_force_step';
      payload[k] = gate.forceStep;
      pendingStep = gate.stepLabel || gate.forceStep;
      // 刚才那次预测是"还没点这一步"的数（沿用 5 步）；点了以后要按新判据重算一遍，
      // 否则回执会自相矛盾：「只重跑图板」+「预计沿用 5 步（…图板…）」
      const p2 = await precheckLane('talk', payload.output_dir, Object.assign({}, pcParams, { [k]: gate.forceStep }));
      if (p2) pendingPrecheck = { lane: 'talk', p: p2 };
    }
  }
  try {
    const d = await postRun(payload);
    msg.className = 'msg ok';
    msg.textContent = '已提交 ' + d.id + (d.status === 'queued' ? '（排队中）' : '')
      + receiptNote();
    S.jid = d.id;
    S.submitted = d.id;
    showProgress(true);
    poll();
    setTimeout(loadJobs, 800);
  } catch (e) {
    msg.className = 'msg err';
    msg.textContent = '提交失败：' + e.message;
  } finally {
    btn.disabled = false;
  }
}

// 回执追加的一句：这次会往哪个目录续跑、预计沿用几步（体检给的预测）
function receiptNote() {
  const pre = pendingPrecheck && pendingPrecheck.p;
  const step = pendingStep;
  pendingPrecheck = null;
  pendingStep = '';
  if (!pre || !pre.dir) return '';
  const t = (pre.predict && pre.predict.text) || '';
  const est = (pre.predict && pre.predict.est_text) || '';
  return '；这次往 ' + shortDir(pre.dir) + ' 续跑'
    + (step ? '，只重跑「' + step + '」这一步' : '')
    + (t ? '，' + t : '')
    + (est ? '，' + est : '');
}

// ── 提交：批量（一次粘多篇，--- 分隔）───────────────
// 逐条顺序 POST：服务端的名额闸门会把超出的收成 queued，天然形成 FIFO 队列，
// 所以前端不需要并发轰接口（并发轰反而会让"谁先到"取决于网络抖动）。
async function submitBatch() {
  const msg = $('submitMsg');
  const btn = $('batchBtn');
  const raw = $('script').value;
  const parts = LB ? LB.splitScriptBatch(raw) : [String(raw || '').trim()].filter(Boolean);
  if (!parts.length) { msg.className = 'msg err'; msg.textContent = '口播稿不能为空'; return; }
  if (!LB) { msg.className = 'msg err'; msg.textContent = '批量脚本没加载（lanes_batch.js），请强刷页面'; return; }
  // 先整批校验，别提交到一半才报"第 3 篇太短"——半批落库比不提交更难收拾
  const short = parts.map((p, i) => [i + 1, p.replace(/\s/g, '').length]).filter(([, n]) => n < 20);
  if (short.length) {
    msg.className = 'msg err';
    msg.textContent = '第 ' + short.map(([i]) => i).join('、') + ' 篇不足 20 字，先补上或删掉再提交';
    return;
  }
  // 批量 + 输出目录 = 多条任务写同一个目录（后端会 409，且即使写进去也会互相覆盖）
  if ($('outDir') && $('outDir').value.trim()) {
    msg.className = 'msg err';
    msg.textContent = '批量提交不能填输出目录：多条任务会写同一个目录。要批量请先清空输出目录';
    return;
  }
  let payloads;
  try {
    payloads = parts.map(p => talkPayload(p));
  } catch (e) {
    msg.className = 'msg err'; msg.textContent = e.message;
    return;
  }
  btn.disabled = true;
  const results = [];
  for (let i = 0; i < payloads.length; i++) {
    msg.className = 'msg';
    msg.textContent = `提交中… ${i + 1}/${payloads.length}`;
    try {
      const d = await postRun(payloads[i]);
      results.push({ id: d.id, status: d.status, queue_pos: d.queue_pos });
    } catch (e) {
      results.push({ error: e.message });
    }
  }
  // /api/run 的响应里排队位次要等 worker 探一次名额才有，等一会儿补一次，
  // 回执才能说清「排第几位」，而不是笼统的"排队中"
  const queued = results.filter(r => r.id && r.status === 'queued');
  if (queued.length) {
    await new Promise(res => setTimeout(res, 1200));
    for (const r of queued) {
      try {
        const d = await jget('/api/job/' + r.id);
        if (d && d.job) { r.queue_pos = d.job.queue_pos; r.status = d.job.status || r.status; }
      } catch (e) {}
    }
  }
  const failed = results.some(r => r.error);
  msg.className = failed ? 'msg err' : 'msg ok';
  msg.textContent = LB.summarizeBatch(results, { total: payloads.length });
  // 登记成本批（P9）：之后逐条跟状态，可只停/只重提这一批
  startBatch('talk', results, payloads, parts.map(p => (LP ? LP.headOf(p, 24) : p.slice(0, 24))));
  const first = results.find(r => r.id);
  if (first) {
    S.jid = first.id; S.submitted = first.id;
    showProgress(true); poll();
  }
  setTimeout(loadJobs, 900);
  btn.disabled = false;
}

// ── 提交：拆片分析 ───────────────────────────────────
function isVideoPath(p) {
  return /\.(mp4|mov|mkv|webm|avi|m4v|flv|ts)$/i.test(p);
}

function reversePayload(src, withDir) {
  const sheet = Number($('fSheet').value);
  const payload = {
    lane: 'reverse',
    novel_text: src,
    reverse_src: src,
    reverse_scene: Number($('fScene').value),
    reverse_sheet: sheet,
    reverse_sheet_on: sheet > 0,
    // 勾了就强制重算：改了灵敏度/想复核时，别让"产物比输入新"把这一步吃掉（P18）
    reverse_force: !!($('forceRecompute') && $('forceRecompute').checked),
  };
  // 输出目录只给单条提交：批量共用同一个目录会互相覆盖（后端会 409，不如这里就不给）
  const od = withDir && $('revOutDir') ? $('revOutDir').value.trim().replace(/^"|"$/g, '') : '';
  if (od) { payload.output_dir = od; payload.reuse = true; payload.resume = true; }
  return payload;
}

async function submitReverse() {
  const src = ($('srcPath').value || '').trim().replace(/^"|"$/g, '');
  const msg = $('revMsg');
  const btn = $('revSubmitBtn');
  if (!src) { msg.className = 'msg err'; msg.textContent = '先填参考片路径'; return; }
  if (!isVideoPath(src)) {
    msg.className = 'msg err'; msg.textContent = '看着不像视频文件（要 .mp4 / .mov / .mkv …）'; return;
  }
  const revDir = ($('revOutDir') ? $('revOutDir').value : '').trim().replace(/^"|"$/g, '');
  const revPayload = reversePayload(src, true);
  if (revDir) {
    const forced = !!($('forceRecompute') && $('forceRecompute').checked);
    const revPc = {
      reverse_scene: revPayload.reverse_scene, reverse_sheet: revPayload.reverse_sheet,
      reverse_sheet_on: revPayload.reverse_sheet_on, reverse_src: revPayload.reverse_src,
      reverse_force: forced,
    };
    const gate = await precheckGate('reverse', revDir, 'reverseCard', forced, revPc);
    if (!gate || gate.ok === false) {
      msg.className = 'msg'; msg.textContent = '已停在体检这一步，没提交';
      btn.disabled = false;
      return;
    }
    if (gate.forceStep) {
      const k = gate.stepKey || 'reverse_force_step';
      revPayload[k] = gate.forceStep;
      pendingStep = gate.stepLabel || gate.forceStep;
      const p2 = await precheckLane('reverse', revDir, Object.assign({}, revPc, { [k]: gate.forceStep }));
      if (p2) pendingPrecheck = { lane: 'reverse', p: p2 };
    }
  }
  btn.disabled = true;
  msg.className = 'msg'; msg.textContent = '提交中…';
  try {
    const d = await postRun(revPayload);
    msg.className = 'msg ok';
    msg.textContent = '已提交 ' + d.id + (d.status === 'queued' ? '（排队中）' : '')
      + receiptNote();
    try { localStorage.setItem('lanes.rev', JSON.stringify({ srcPath: src })); } catch (e) {}
    S.jid = d.id; S.submitted = d.id; S.lane = 'reverse';
    close();
    showProgress(true);
    poll();
    setTimeout(loadJobs, 800);
  } catch (e) {
    msg.className = 'msg err';
    msg.textContent = '提交失败：' + e.message;
  } finally {
    btn.disabled = false;
  }
}

// ── 提交：轻剪辑（会写盘，只写自己的 output_dir）──────────
// 前端只管「路径 + 剪辑单」这两件事；越界/重叠/零长一律由 C1 拒，页面不许自己
// 先"修好"再提交——那样用户看到的剪辑单就不是他写的那份了。
async function submitCut() {
  const src = ($('cutSrc').value || '').trim().replace(/^"|"$/g, '');
  const edits = ($('cutEdits').value || '').trim();
  const msg = $('cutMsg');
  const btn = $('cutSubmitBtn');
  if (!src) { msg.className = 'msg err'; msg.textContent = '先填源片路径'; return; }
  if (!isVideoPath(src)) {
    msg.className = 'msg err'; msg.textContent = '看着不像视频文件（要 .mp4 / .mov / .mkv …）'; return;
  }
  if (!edits) { msg.className = 'msg err'; msg.textContent = '先写剪辑单（一行一条：0-3.2）'; return; }
  const payload = {
    lane: 'cut',
    novel_text: src,        // 服务端要求有入口文本；cut 的"文本"就是源片路径
    cut_src: src,
    cut_edits: edits,
    cut_crf: Number(($('cutCrf') || {}).value || 20) || 20,
  };
  const od = ($('cutOutDir') ? $('cutOutDir').value : '').trim().replace(/^"|"$/g, '');
  if (od) { payload.output_dir = od; payload.reuse = true; payload.resume = true; }
  // P37：提交前体检。剪这一支路没有"沿用"可说，但体检能当场判死单
  // （源片不在 / 剪辑单解析不过 / 段数对不上片长），省下的是一次白跑。
  const gate = await precheckGate('cut', od, 'cutCard', false,
    { cut_src: src, cut_edits: edits, cut_crf: payload.cut_crf });
  if (gate && gate.ok === false) {
    msg.className = 'msg'; msg.textContent = '按「先不提交」停下了；单子没改，改完再点开始剪';
    return;
  }
  btn.disabled = true;
  msg.className = 'msg'; msg.textContent = '提交中…';
  try {
    const d = await postRun(payload);
    msg.className = 'msg ok';
    msg.textContent = '已提交 ' + d.id + (d.status === 'queued' ? '（排队中）' : '') + receiptNote();
    try { localStorage.setItem('lanes.cut', JSON.stringify({ cutSrc: src, cutEdits: edits })); } catch (e) {}
    S.jid = d.id; S.submitted = d.id; S.lane = 'cut';
    close();
    showProgress(true);
    poll();
    setTimeout(loadJobs, 800);
  } catch (e) {
    msg.className = 'msg err';
    msg.textContent = '提交失败：' + e.message;
  } finally {
    btn.disabled = false;
  }
}

// ── 代码视频（P89）─────────────────────────────────────
// 样例表：六种镜头各来一条，总长 25.2s。给它是为了让人"先看到一条成片再改字"，
// 不是为了替人写脚本——表里的每一个数都是可以随便改的。
const CODEV_SAMPLE = {
  title: '样例 · 六镜', shots: [
    { type: 'title', dur: 3.2, kicker: '样例标题', title: '六种镜头', sub: '标题 / 数字 / 条形 / 折线 / 步骤 / 引语，各来一条' },
    { type: 'kpi', dur: 4.0, label: '这一个数字是什么', num: 417, unit: '份', cap: '副题写在这里；三行以内不会截断，超过三行才加省略号' },
    { type: 'bars', dur: 4.5, trans: 'cut', title: '条形对比（v 是 0–1 的占比；这一镜用硬切进来）', items: [{ k: 'A', v: 0.92 }, { k: 'B', v: 0.61 }, { k: 'C', v: 0.34 }] },
    { type: 'line', dur: 4.5, trans: 'wipe', title: '折线走势（这一镜用从左擦入）', points: [12, 18, 16, 27, 41], labels: ['一', '二', '三', '四', '五'] },
    { type: 'steps', dur: 4.0, title: '步骤（2–5 步）', items: ['第一步', '第二步', '第三步'] },
    { type: 'quote', dur: 3.5, text: '引语一句话，别太长，两行以内最好看。', by: '署名' },
  ],
};

function fillCodevSample() {
  const box = $('codevEdit');
  if (!box) return;
  // 只填表，不提交：填完还能改，改完再点「开始渲」
  box.value = JSON.stringify(CODEV_SAMPLE, null, 2);
  const msg = $('codevMsg');
  if (msg) { msg.className = 'msg'; msg.textContent = '样例表已填入（没提交），改完再点开始渲'; }
}

// ── 一句大白话起草剪辑表（P123）────────────────────────────────
// 三道边界写在函数里：只填框不提交、失败要说清"手写表没受影响"、机器改过的
// 地方（补时长 / 百分数换占比 / 砍镜）必须原样报出来——静默改数是 P100 否过的。
// 上一次起草成功的表（P124 改稿要用它）：只在内存里，刷新页面就没了。
// 落 localStorage 会让人第二天点「改这一稿」改到一张不认识的表——那比没有更坏。
let codevLastDoc = null;

// 起草/改稿共用一条路（P124）：两者只差 payload 里多不多 prev + tweak，
// 回话与错误处理一模一样。分头写两遍，必然有一处忘了清按钮或忘了填表。
async function codevDraftRun(body, btn, busyText) {
  const msg = $('codevMsg');
  if (btn) btn.disabled = true;
  if (msg) { msg.className = 'msg'; msg.textContent = busyText; }
  try {
    const r = await fetch('/api/lanes/codev/draft', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok || d.error) throw new Error(d.error || ('HTTP ' + r.status));
    if (!d.ok) {
      if (msg) {
        msg.className = 'msg err';
        msg.textContent = '草稿没过校验器：' + ((d.problems || []).slice(0, 3).join('；') || '未知')
          + '。改一改要点再起草，或直接手写表';
      }
      return;
    }
    const box = $('codevEdit');
    if (box) box.value = d.src || JSON.stringify(d.doc, null, 2);
    codevLastDoc = d.doc || null;
    const row = $('codevTweakRow');
    if (row && codevLastDoc) row.hidden = false;
    const shots = (d.doc && d.doc.shots) || [];
    const sec = shots.reduce((a, x) => a + (Number(x.dur) || 0), 0);
    const notes = d.notes || [];
    if (msg) {
      msg.className = 'msg ok';
      msg.textContent = (d.tweak ? '改完填进表了：' : '草稿已填进剪辑表：')
        + shots.length + ' 镜 / ' + sec.toFixed(1) + 's'
        + '（' + ((d.ms || 0) / 1000).toFixed(1) + 's 起草）'
        + (notes.length ? ' · 机器改过：' + notes.slice(0, 2).join('；') : '')
        + ' · 没提交，改完再点开始渲';
    }
  } catch (e) {
    if (msg) { msg.className = 'msg err'; msg.textContent = '起草失败：' + e.message; }
  } finally {
    if (btn) btn.disabled = false;
  }
}

function codevDraftBase() {
  return {
    topic: (($('codevTopic') || {}).value || '').trim(),
    seconds: Number((($('codevSecs') || {}).value) || 25) || 25,
    shots: Number((($('codevShots') || {}).value) || 8) || 8,
    style: (($('codevStyle') || {}).value || 'signal'),
    ar: (($('codevAr') || {}).value || '9:16'),
    fps: Number((($('codevFps') || {}).value) || 30) || 30,
  };
}

async function draftCodev() {
  const msg = $('codevMsg');
  const body = codevDraftBase();
  if (!body.topic) {
    if (msg) { msg.className = 'msg err'; msg.textContent = '先在「一句大白话」里写这条要讲什么'; }
    return;
  }
  return codevDraftRun(body, $('codevDraftBtn'), '起草中（一次对话模型，约几秒）…');
}

// 改稿（P124）：把上一版整份送回去，只按一句话动。没有上一稿就直说，
// 不要偷偷改成"重新起草"——那正是"越改越远"的来路。
async function tweakCodev() {
  const msg = $('codevMsg');
  const tweak = (($('codevTweak') || {}).value || '').trim();
  if (!tweak) {
    if (msg) { msg.className = 'msg err'; msg.textContent = '先写这一句要改什么（比如：第 2 镜标题换成「睡眠债」）'; }
    return;
  }
  if (!codevLastDoc) {
    if (msg) { msg.className = 'msg err'; msg.textContent = '还没有上一稿可改：先点「起草剪辑表」一次'; }
    return;
  }
  const body = codevDraftBase();
  if (!body.topic) body.topic = '（接着上一稿改）';
  body.prev = codevLastDoc;
  body.tweak = tweak;
  return codevDraftRun(body, $('codevTweakBtn'), '按你那一句改稿中（只该动被点名的镜）…');
}

// ── 「只改这镜」（P126）──────────────────────────────────────
// 为什么要它：P125 之后，"改稿只认点名的镜"已经是硬保证，但**点名还得靠模型自报**——
// 人不写"第 3 镜"、或者模型报了 3 却顺手也改了 5，都要多绕一道。
// 这条路上镜号由人点、由页面给（touched），模型只负责"把这个字段改成这个值"。
// 字段清单按镜头类型给：对着 kpi 镜列"引文/出处"这种字段，等于让人改一个不存在的键。
const CV_ONE_FIELDS = {
  title: [['kicker', '眉题'], ['title', '主标题']],
  kpi: [['label', '标签'], ['num', '数字'], ['unit', '单位']],
  bars: [['items', '条目（JSON 数组，k/v）']],
  line: [['raw', '数据点（逗号分隔或 JSON 数组）']],
  steps: [['items', '步骤（逗号分隔或 JSON 数组）']],
  quote: [['text', '引文'], ['by', '出处']],
};

function cvBrief(s) {
  if (!s || typeof s !== 'object') return '';
  if (s.type === 'title') return (s.kicker ? s.kicker + ' / ' : '') + (s.title || '');
  if (s.type === 'kpi') return (s.label || '') + ' → ' + s.num + (s.unit || '');
  if (s.type === 'bars') return (s.items || []).map(function (x) { return x.k + ' ' + Math.round(x.v * 100) + '%'; }).join(' · ');
  if (s.type === 'line') return (s.raw || []).join(' → ');
  if (s.type === 'steps') return (s.items || []).join(' → ');
  if (s.type === 'quote') return (s.text || '') + (s.by ? '（' + s.by + '）' : '');
  return '';
}

// 详情页当前这张表：改这镜要把整份送回 draft，模型才知道"在改哪一版"。
let codevOneDoc = null;

function tweakOne(jid, n) {
  const box = $('tweakOneBox');
  if (!box) return;
  box.hidden = false;
  const cur = codevOneDoc;
  const shotsArr = (cur && cur.doc && cur.doc.shots) || [];
  if (!cur || String(cur.jid) !== String(jid) || !shotsArr[n - 1]) {
    box.innerHTML = '<div class="meta-row" style="color:var(--bad);margin-top:8px">这一屏没有第 '
      + n + ' 镜的表（改表后要重新打开详情）：先关掉再点一次</div>';
    return;
  }
  const sh = shotsArr[n - 1];
  const fields = CV_ONE_FIELDS[sh.type] || [['title', '文字']];
  box.innerHTML = '<div class="card" style="margin-top:10px;padding:10px 12px;border:1px solid var(--line);'
    + 'border-radius:8px;background:var(--card)">'
    + '<div class="meta-row" style="margin-bottom:8px">只改第 <b style="color:var(--accent)">' + n + '</b> 镜'
    + ' <span style="color:var(--fg3)">（' + esc(sh.type || '') + '）现在是「' + esc(cvBrief(sh)) + '」</span></div>'
    + '<div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">'
    + '<select id="oneField" style="font-size:12px">'
    + fields.map(function (f) { return '<option value="' + esc(f[0]) + '">' + esc(f[1]) + '</option>'; }).join('')
    + '</select>'
    + '<input id="oneVal" type="text" placeholder="填新的值" style="flex:1;min-width:240px;font-size:12px">'
    + '<button class="btn" type="button" id="oneGo" style="font-size:12px">让模型只改这一镜</button>'
    + '<button class="ghost" type="button" id="oneClose" style="font-size:12px">收起</button>'
    + '</div>'
    + '<div class="meta-row" id="oneMsg" style="margin-top:8px"></div>'
    + '<div id="oneOut"></div></div>';
  const msg = $('oneMsg');
  const go = $('oneGo');
  if ($('oneClose')) $('oneClose').addEventListener('click', function () { box.hidden = true; });
  if (!go) return;
  go.addEventListener('click', function () {
    const field = (($('oneField') || {}).value || '').trim();
    const val = (($('oneVal') || {}).value || '').trim();
    if (!val) { msg.className = 'meta-row'; msg.style.color = 'var(--warn)'; msg.textContent = '先填新的值'; return; }
    // 送回去的是**路径**，不是"第 N 镜的标题"这种含糊说法：模型照着改，代码再按 touched 卡一道
    const path = 'shots[' + (n - 1) + '].' + field;
    const body = {
      topic: '（按已有表改第 ' + n + ' 镜）',
      prev: cur.doc,
      tweak: '只改第 ' + n + ' 镜的 ' + path + '，改成：' + val + '。其它字段、其它镜一个都不要动。',
      touched: [n],
      shots: shotsArr.length,
      seconds: Math.round(shotsArr.reduce(function (a, x) { return a + (Number(x.dur) || 0); }, 0)) || 25,
      ar: cur.doc.ar || '9:16',
      style: cur.doc.style || 'signal',
      fps: cur.doc.fps || 30,
    };
    go.disabled = true;
    msg.className = 'meta-row'; msg.style.color = 'var(--fg3)';
    msg.textContent = '改这一镜中（只动第 ' + n + ' 镜，别的一律按上一版还原）…';
    fetch('/api/lanes/codev/draft', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }).then(function (r) {
      return r.json().then(function (d) { return { ok: r.ok, d: d }; });
    }).then(function (x) {
      const d = x.d || {};
      if (!x.ok || d.error) throw new Error(d.error || 'HTTP');
      if (!d.ok) {
        msg.style.color = 'var(--bad)';
        msg.textContent = '改完没过校验器：' + ((d.problems || []).slice(0, 3).join('；') || '未知');
        return;
      }
      const ns = ((d.doc && d.doc.shots) || [])[n - 1] || {};
      msg.style.color = 'var(--good)';
      msg.textContent = '改好了：第 ' + n + ' 镜现在是「' + cvBrief(ns) + '」'
        + '（清单由页面给 = ' + (d.tweak_by === 'pin' ? '按你点的这一镜' : '按模型自报')
        + (d.ms ? ' · ' + (d.ms / 1000).toFixed(1) + 's' : '') + '）'
        + ((d.notes || []).length ? ' · 机器改过：' + d.notes.slice(0, 2).join('；') : '');
      const out = $('oneOut');
      if (out) {
        out.innerHTML = '<div style="margin-top:8px;display:flex;gap:8px;align-items:center;flex-wrap:wrap">'
          + '<button class="btn" type="button" id="oneFill" style="font-size:12px">填进剪辑表</button>'
          + '<span style="color:var(--fg3);font-size:12px">填完还是要点「开始渲」才会出片；这一屏不会变</span></div>'
          + '<pre style="margin-top:8px;max-height:200px;overflow:auto;font-size:12px;'
          + 'background:var(--bg2);padding:8px;border-radius:6px">'
          + esc(JSON.stringify(d.doc || {}, null, 1)) + '</pre>';
        if ($('oneFill')) {
          $('oneFill').addEventListener('click', function () {
            const bx = $('codevEdit');
            if (bx) bx.value = d.src || JSON.stringify(d.doc, null, 2);
            codevLastDoc = d.doc || null;
            if ($('codevTweakRow')) $('codevTweakRow').hidden = false;
            cvScaleHint();
            msg.textContent = '已填进剪辑表（第 ' + n + ' 镜那一处是新的），改完点开始渲';
          });
        }
      }
    }).catch(function (e) {
      msg.style.color = 'var(--bad)';
      msg.textContent = '改稿失败：' + (e && e.message ? e.message : '未知');
    }).then(function () { go.disabled = false; });
  });
}

// 镜号输入（P125）：`3`、`1,2,3`、`1-3`、`1 2 3` 都收，去重保序，最多 3 个。
// 上限放在前端是因为后端也会挡（>3 回 400），两处都挡才不会被"填了个 1-9"卡住。
function cvShotList(v) {
  const s = String(v || '').trim();
  const out = [];
  if (!s) return out;
  function push(n) {
    if (n >= 1 && out.indexOf(n) < 0 && out.length < 3) out.push(n);
  }
  s.split(/[,，、\s]+/).forEach(function (part) {
    const m = /^(\d+)\s*[-~－]\s*(\d+)$/.exec(part);
    if (m) {
      const a = Number(m[1]);
      const b = Number(m[2]);
      for (let i = Math.min(a, b); i <= Math.max(a, b); i += 1) push(i);
    } else if (/^\d+$/.test(part)) {
      push(Number(part));
    }
  });
  out.sort(function (x, y) { return x - y; });
  return out;
}

// 试听音色（P123）：只合成一句，出声即止。不用 <audio> 的 blob 那套——
// 后端把样音落在 output/_voice_try/ 下、按"音色+语速"的短哈希复用，
// 同一个组合点第二次就是秒回（cached）。
async function tryCodevVoice() {
  const msg = $('codevMsg');
  const btn = $('codevVoiceTryBtn');
  const box = $('codevVoiceTryBox');
  const voice = ((($('codevVoiceName') || {}).value || '').trim());
  const rate = ((($('codevVoiceRate') || {}).value || '').trim());
  if (btn) btn.disabled = true;
  // 念第几镜（P124）：填了就把这一镜的真句送去合成。试听要回答的是
  // "这一镜念出来多长"，那句通用试音回答不了这件事。
  const body = { voice, rate: rate || '+0%' };
  // 念第几镜（P124）：填了就把这一镜的真句送去合成。试听要回答的是
  // "这一镜念出来多长"，那句通用试音回答不了这件事。
  // P125 起还认连念：`1,2,3` 或 `1-3` 都收，最多 3 镜——单句只验一句的长度，
  // 句间那点呼吸对不对只有连着听才知道。
  let shots = [];
  try { shots = cvShotList((($('codevVoiceShot') || {}).value) || ''); } catch (e) { shots = []; }
  if (shots.length > 1) {
    const raw = (($('codevEdit') || {}).value || '').trim();
    let probe = null;
    try { probe = JSON.parse(raw); } catch (e) { probe = null; }
    if (!probe || !Array.isArray(probe.shots) || !probe.shots.length) {
      if (btn) btn.disabled = false;
      if (msg) { msg.className = 'msg err'; msg.textContent = '连念这几镜得先在「剪辑表」里有表'; }
      return;
    }
    body.shots = shots;
    body.edit = probe;
  } else if (shots.length === 1) {
    const shot = shots[0];
    const raw = (($('codevEdit') || {}).value || '').trim();
    let probe = null;
    try { probe = JSON.parse(raw); } catch (e) { probe = null; }
    if (!probe || !Array.isArray(probe.shots) || !probe.shots.length) {
      if (btn) btn.disabled = false;
      if (msg) { msg.className = 'msg err'; msg.textContent = '要念第 ' + shot + ' 镜得先在「剪辑表」里有表'; }
      return;
    }
    body.shot = shot;
    body.edit = probe;
  }
  if (msg) {
    msg.className = 'msg';
    msg.textContent = shots.length > 1
      ? ('连念第 ' + shots.join('、') + ' 镜（edge-tts，要联网）…')
      : (shots.length === 1 ? ('合成第 ' + shots[0] + ' 镜的真句（edge-tts，要联网）…')
        : '合成一句试音中（edge-tts，要联网）…');
  }
  try {
    const r = await fetch('/api/lanes/codev/voice-try', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      // 留空就等于"用全局默认音色"：后端收到空串会走 norm_voice → 默认那把嗓子
      body: JSON.stringify(body),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok || d.error) throw new Error(d.error || ('HTTP ' + r.status));
    if (box) {
      box.hidden = false;
      const segs = Array.isArray(d.segments) ? d.segments : null;
      // 原生 audio 控件是白底，深色页面里一块白板很扎眼：翻转亮度再回旋色相，
      // 控件本体还是系统的（拖动、音量、菜单都照旧），只是配色融进暗底。
      box.innerHTML = '<audio controls autoplay src="' + esc(d.url) + '"'
        + ' style="width:100%;height:34px;filter:invert(0.9) hue-rotate(180deg) brightness(0.95)"></audio>'
        + '<div class="hint" style="margin-top:4px">' + esc(d.voice) + ' · ' + d.sec + 's'
        + (segs ? (' · 连念 ' + segs.length + ' 镜 · 中间各 ' + (d.gap_ms || 80) + 'ms')
          : (d.shot ? ' · 第 ' + d.shot + ' 镜的真句' : ''))
        + (d.cached ? ' · 复用上次那条' : '') + ' · ' + d.ms + 'ms</div>'
        + (segs ? ('<div class="hint" style="margin-top:2px">'
          + segs.map(function (x) {
            return '第 ' + x.shot + ' 镜 ' + x.sec + 's / 镜长 ' + x.dur + 's'
              + (x.over > 0.05 ? ('（超 ' + x.over + 's）') : '');
          }).join('　') + '</div>') : '')
        // P126：超了的镜给"砍几个字就装得下"的现成句子。以前只报"超 1.3 秒"，
        // 人还得自己数着删；现在把裁好的那句摆出来，点一下直接填进表里的这一镜。
        // 句子放在 span 里、按钮只传"我自己"，不让文本进 onclick——
        // 文案里有引号或尖括号时，内联字符串是最容易写出半截 HTML 的地方。
        + (segs && segs.some(function (x) { return x.cut_chars > 0; })
          ? ('<div class="hint" style="margin-top:4px">' + segs.map(function (x) {
            if (!(x.cut_chars > 0)) return '';
            return '<div style="margin-top:3px">第 ' + x.shot + ' 镜砍 ' + x.cut_chars + ' 个字'
              + '（' + x.chars + '→' + (x.chars - x.cut_chars) + ' 字）就装得下：'
              + '<span class="trimtxt" data-shot="' + x.shot + '" style="color:var(--fg)">'
              + esc(x.trim) + '</span>'
              + '<button class="ghost" type="button" style="font-size:12px;padding:0 6px;margin-left:6px"'
              + ' onclick="LanesUI.fillTrimFrom(this)" title="把这句话填进剪辑表这一镜的主文字字段">'
              + '填进这一镜</button></div>';
          }).join('') + '</div>') : '');
    }
    if (msg) {
      msg.className = 'msg ok';
      const segs = Array.isArray(d.segments) ? d.segments : null;
      const over = segs ? segs.filter(function (x) { return x.over > 0.05; }) : [];
      msg.textContent = segs
        ? ('连念 ' + segs.length + ' 镜共 ' + d.sec + 's'
           + (over.length ? ('，第 ' + over.map(function (x) { return x.shot; }).join('、')
             + ' 镜超了镜长') : '，几镜都装得下'))
        : (d.shot
          ? ('第 ' + d.shot + ' 镜念了 ' + d.sec + 's。比这一镜长就先调语速，再不行才改字')
          : ('试音好了（' + d.voice + '）。好听就照这个提交，不好听换一个再听'));
    }
  } catch (e) {
    if (msg) { msg.className = 'msg err'; msg.textContent = '试听失败：' + e.message; }
  } finally {
    if (btn) btn.disabled = false;
  }
}

// P126：行上试听。整页共用一个 Audio——每条都 new 一个的话，连点几行会叠着响，
// 而且旧的在播新的进来还得自己找出来停掉。
// P127：同一行再点一次换"全轨"（不切 3 秒，整条音效轨原样播），第三下停。
// 为什么不直接给两个按钮：列表行已经挤了十来项，多一个标会更难扫；"再点一下"
// 是这排小标里已经用过的动作（覆盖那一项也是点一下跳过去）。
let sfxTryAudio = null;
let sfxTryJid = '';
let sfxTryMode = '';        // '' / 'sample' / 'full'
