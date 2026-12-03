// 由 index.html 拆出：关键帧画廊 / 资产网格
// 顶层函数保持全局，供 HTML 内联 onclick/onchange 调用

// ── 关键帧画廊：缩略图网格 + 点开看原图 ─────────────────────────────
async function loadKeyframeGallery(jid, btn) {
  const box = document.getElementById('kfGallery');
  if (!box) return;
  box.style.display = 'block';
  box.dataset.jid = jid;
  for (const id of ['videoGallery', 'sceneGallery', 'propGallery', 'charGallery']) {
    const b = document.getElementById(id);
    if (b) b.style.display = 'none';
  }
  box.innerHTML = '<div style="font-size:12px;color:var(--text2);">加载中...</div>';
  try {
    const res = await fetch(API + '/api/job/' + jid + '/keyframes');
    const d = await res.json();
    const items = d.items || [];
    if (!items.length) {
      box.innerHTML = '<div style="font-size:13px;color:var(--text2);">暂无缩略图。'
        + '<button class="btn btn-secondary btn-sm" onclick="makeThumbs(\'' + jid + '\', this)">↻ 生成缩略图</button></div>';
      return;
    }
    box.innerHTML = '<div style="font-size:12px;color:var(--text2);margin-bottom:8px;">共 ' + items.length + ' 张关键帧（缩略图，点图看原图，点「重出」单独重出这一镜）：</div>'
      + '<div class="rp-gallery-scroll" style="display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:8px;">'
      + items.map(it => `<div style="border:1px solid var(--border);border-radius:6px;overflow:hidden;background:var(--surface2);">
            <div style="cursor:pointer;" onclick="openLightbox('${it.full}')">
              <img src="${it.thumb}" loading="lazy" style="width:100%;display:block;aspect-ratio:16/9;object-fit:cover;" alt="${it.name}">
            </div>
            <div style="font-size:11px;color:var(--text2);padding:4px 6px;display:flex;align-items:center;gap:6px;">
              <span style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${it.ep} · ${it.name}</span>
              ${_regenButton(it, 'keyframe')}
            </div>
          </div>`).join('')
      + '</div>';
  } catch (e) {
    box.innerHTML = '<div style="font-size:12px;color:var(--danger);">加载失败: ' + esc(e.message) + '</div>';
  }
}

async function makeThumbs(jid, btn) {
  btn.disabled = true;
  btn.textContent = '生成中...';
  try {
    const res = await fetch(API + '/api/job/' + jid + '/make-thumbs', { method: 'POST' });
    const d = await res.json();
    toast(d.msg || '已生成缩略图', 'ok');
    // 重生成后刷新当前可见的画廊（关键帧/场景/道具）
    if (document.getElementById('sceneGallery') && document.getElementById('sceneGallery').style.display !== 'none')
      return loadSceneGallery(jid);
    if (document.getElementById('propGallery') && document.getElementById('propGallery').style.display !== 'none')
      return loadPropGallery(jid);
    loadKeyframeGallery(jid);
  } catch (e) {
    toast('生成失败: ' + e.message, 'error');
  }
}

// ── 步骤列表告警旁的「重出」小按钮 ─────────────────────────────────────
// kind: character | artitem | missing
// artitem：④美术设定-<名字> → 需在 art.json 里按名字反查 id（场景/道具同名不同 id）
// missing：④b场景道具(缺图) → 解析 stderr 里的「无提示词条目」列表，逐个重出
async function regenStepAsset(btn, kind, id, view) {
  const jid = (typeof currentJobId !== 'undefined' ? currentJobId : '')
    || (document.getElementById('detailStepsBox') || {}).dataset?.jid;
  const job = jid ? await _fetchJob(jid) : null;
  if (!job) { toast('找不到当前任务，无法重出', 'error'); return; }
  const outputDir = job.output_rel || job.output_dir;
  if (!outputDir) { toast('任务没有产出目录，无法重出', 'error'); return; }

  let targets = [];
  if (kind === 'character') {
    targets = [{ kind: 'character', id: id }];
  } else if (kind === 'charview') {
    targets = [{ kind: 'charview', id: id, view: view || '' }];
  } else if (kind === 'artitem') {
    // 按名字反查 art.json 的 id
    const art = await _fetchArt(outputDir);
    if (!art) { toast('读不到 art.json，无法定位该条目', 'error'); return; }
    const hit = _findArtItem(art, id);
    if (!hit) { toast('art.json 里找不到「' + id + '」', 'error'); return; }
    targets = [{ kind: hit.kind, id: hit.id }];
  } else if (kind === 'missing') {
    const st = (job.steps || []).find(x => String(x.name || '').startsWith('④b场景道具(缺图)'));
    const txt = (st && (st.stderr || '')) || '';
    const mm = txt.match(/【无提示词条目】([^\n]+)/);
    const ids = (mm ? mm[1] : '').split(/[、,，\s]+/).filter(Boolean);
    if (!ids.length) { toast('这条告警里没有可定位的缺图条目', 'error'); return; }
    const art = await _fetchArt(outputDir);
    if (!art) { toast('读不到 art.json，无法定位缺图条目', 'error'); return; }
    targets = ids.map(x => {
      const hit = _findArtItem(art, x);
      return hit ? { kind: hit.kind, id: hit.id } : null;
    }).filter(Boolean);
    if (!targets.length) { toast('缺图条目无法在 art.json 中定位', 'error'); return; }
  }
  if (!targets.length) { toast('没有可重出的目标', 'error'); return; }

  // 场景/道具：可选改提示词 + 连带重出关键帧
  let promptOverride = null;
  let cascade = true;
  const first = targets[0];
  if (first.kind === 'scene' || first.kind === 'prop') {
    const useNew = prompt('要改提示词吗？\n留空 = 用原提示词直接重出；填入新提示词 = 先改 art.json 再出。\n（取消 = 放弃重出）');
    if (useNew === null) return;
    if (useNew.trim()) promptOverride = useNew.trim();
    if (first.kind === 'scene') {
      cascade = confirm('场景图变了，引用它的关键帧也要一起重出（否则画面新旧混搭）。\n\n确定 = 一起重出；取消 = 只重出场景图。');
    }
  }

  const old = btn.textContent;
  btn.disabled = true; btn.textContent = '重出中…';
  try {
    const results = [];
    for (const t of targets) {
      const payload = { output_dir: outputDir, kind: t.kind, id: t.id, cascade: cascade };
      if (t.view) payload.view = t.view;
      if (promptOverride) payload.prompt = promptOverride;
      const res = await fetch(API + '/api/regen-asset', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const d = await res.json();
      if (!res.ok || d.error) results.push('✗ ' + t.id + '：' + (d.error || res.status));
      else results.push('✓ ' + t.id);
    }
    toast(results.join('；'), 'ok');
  } catch (e) {
    toast('重出失败: ' + e.message, 'error');
  } finally {
    btn.disabled = false; btn.textContent = old;
  }
}

// 读 run 目录下的 art.json（前端只读，不改）
async function _fetchArt(outputDir) {
  try {
    const rel = String(outputDir).replace(/\\/g, '/').replace(/^output\//, 'output/');
    const url = API + '/api/output/' + rel.split('/').map(encodeURIComponent).join('/') + '/art/art.json';
    const res = await fetch(url);
    if (!res.ok) return null;
    return await res.json();
  } catch (e) { return null; }
}

// 在 art.json 里按 id 或名字找条目 → {kind:'scene'|'prop', id}
function _findArtItem(art, name) {
  for (const [kind, bucket] of [['scene', art.scenes || []], ['prop', art.props || []]]) {
    const hit = bucket.find(x => String(x.id || '') === String(name))
      || bucket.find(x => String(x.name || '') === String(name))
      || bucket.find(x => String(x.name || '').replace(/[\s/\\:*?"<>|·]+/g, '-') === String(name));
    if (hit) return { kind: kind, id: String(hit.id || '') };
  }
  return null;
}

// ── 单项资产重出（报告/画廊页的「重出」小按钮）──────────────────────────
// kind: scene | prop | character | keyframe
// 场景/道具会问「是否改提示词」+「是否连带重出受影响关键帧」（后者默认勾选，
// 否则会出现旧场景图配新关键帧的混搭画面）。
// 角色描述编辑弹窗：textarea 预填当前描述，确认返回文本、取消返回 null。
// 自包含动态 DOM，不依赖任何 UI 库；Esc / 点遮罩 = 取消。
function _editCharDescDialog(role, desc, hint) {
  return new Promise(resolve => {
    const overlay = document.createElement('div');
    overlay.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,.55);z-index:99999;'
      + 'display:flex;align-items:center;justify-content:center;padding:20px;';
    const box = document.createElement('div');
    box.style.cssText = 'background:var(--surface,#1e1e1e);color:var(--text1,#ddd);border:1px solid var(--border,#444);'
      + 'border-radius:8px;max-width:760px;width:100%;padding:18px;box-shadow:0 8px 40px rgba(0,0,0,.5);';
    box.innerHTML = '<div style="font-size:15px;font-weight:600;margin-bottom:6px;">编辑角色描述 · '
      + esc(role) + '</div>'
      + '<div style="font-size:11px;color:var(--text2,#999);margin-bottom:10px;">'
      + esc(hint || '改【】后的英文描述；每行一段。留空该段=不改。') + '</div>';
    const ta = document.createElement('textarea');
    ta.value = desc;
    ta.rows = 16;
    ta.spellcheck = false;
    ta.style.cssText = 'width:100%;box-sizing:border-box;background:var(--surface2,#2a2a2a);'
      + 'color:var(--text1,#ddd);border:1px solid var(--border,#444);border-radius:6px;'
      + 'padding:10px;font-size:12px;line-height:1.6;font-family:ui-monospace,monospace;resize:vertical;';
    box.appendChild(ta);
    const bar = document.createElement('div');
    bar.style.cssText = 'display:flex;justify-content:flex-end;gap:8px;margin-top:12px;';
    const cancel = document.createElement('button');
    cancel.className = 'btn btn-secondary btn-sm';
    cancel.textContent = '取消';
    const confirm = document.createElement('button');
    confirm.className = 'btn btn-primary btn-sm';
    confirm.textContent = '保存并重出';
    bar.appendChild(cancel); bar.appendChild(confirm);
    box.appendChild(bar);
    overlay.appendChild(box);
    let done = false;
    const close = (val) => {
      if (done) return;
      done = true;
      document.removeEventListener('keydown', onKey);
      if (overlay.parentNode) overlay.parentNode.removeChild(overlay);
      resolve(val);
    };
    const onKey = (e) => { if (e.key === 'Escape') close(null); };
    cancel.onclick = () => close(null);
    confirm.onclick = () => close(ta.value);
    overlay.onclick = (e) => { if (e.target === overlay) close(null); };
    document.addEventListener('keydown', onKey);
    document.body.appendChild(overlay);
    ta.focus();
  });
}

async function regenAsset(btn, kind, id) {
  if (!id) { toast('该项缺少可重出的标识', 'error'); return; }
  // 优先用按钮自带的 jid（渲染时写入 data-jid），彻底不依赖 currentJobId；
  // 后面几个 dataset 兜底仅为兼容缓存中的旧版页面。
  const jid = (btn.dataset && btn.dataset.jid)
    || (document.getElementById('charGallery') || {}).dataset?.jid
    || (document.getElementById('kfGallery') || {}).dataset?.jid
    || (document.getElementById('sceneGallery') || {}).dataset?.jid
    || (document.getElementById('propGallery') || {}).dataset?.jid
    || (typeof currentJobId !== 'undefined' ? currentJobId : '');
  if (!jid) { toast('找不到当前任务，无法重出', 'error'); return; }
  const job = await _fetchJob(jid);
  if (!job) { toast('找不到任务详情，无法重出', 'error'); return; }
  const outputDir = job.output_rel || job.output_dir;

  const payload = { output_dir: outputDir, kind: kind, id: id };

  if (kind === 'character') {
    // 角色十视图：拉当前描述 → 弹可编辑文本框 → 用户改完带 description 提交。
    // 取消 = 用原描述直接重出（description 不进 payload）。
    let desc = null, d_hint = '', descErr = '';
    try {
      const res = await fetch(API + '/api/job/' + encodeURIComponent(jid)
        + '/characters/' + encodeURIComponent(id) + '/description');
      const d = await res.json();
      if (res.ok && d.description) { desc = d.description; d_hint = d.hint || ''; }
      else { descErr = d.error || ('HTTP ' + res.status); }
    } catch (e) { descErr = e.message || String(e); }
    if (desc !== null) {
      const edited = await _editCharDescDialog(id, desc, d_hint);
      if (edited === null) return;                // 用户取消整个重出
      if (edited.trim() && edited !== desc) payload.description = edited;
    } else {
      // 拉不到描述时明确告知，绝不静默跳过——否则用户点了重出却看不到弹框、也不知道原因。
      toast('加载角色描述失败（' + descErr + '），本次按原样重出；想改描述请稍后重试', 'error');
    }
  }

  if (kind === 'scene' || kind === 'prop') {
    // 1) 改提示词再出：默认「不改」，可选「改」后填新提示词
    const useNew = prompt('【' + (kind === 'scene' ? '场景' : '道具') + ' ' + id + '】\n' +
      '要改提示词吗？留空 = 用原提示词直接重出；填入新提示词 = 先改 art.json 再出。');
    if (useNew === null) return;                 // 用户取消
    if (useNew.trim()) payload.prompt = useNew.trim();
    // 2) 连带重出引用该场景的关键帧（默认勾选）
    if (kind === 'scene') {
      const cascade = confirm('场景图变了，引用它的关键帧也要一起重出（否则画面新旧混搭）。\n\n确定 = 一起重出；取消 = 只重出场景图。');
      payload.cascade = cascade;
    }
  }

  const old = btn.textContent;
  btn.disabled = true; btn.textContent = '重出中…';
  try {
    const res = await fetch(API + '/api/regen-asset', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const d = await res.json();
    if (!res.ok || d.error) {
      toast('重出失败: ' + (d.error || res.status), 'error');
    } else {
      toast(d.msg || '已启动重出', 'ok');
      // 后台任务完成后自动刷新画廊
      if (d.id) _pollRegenDone(d.id, btn);
    }
  } catch (e) {
    toast('重出失败: ' + e.message, 'error');
  } finally {
    btn.disabled = false; btn.textContent = old;
  }
}

// 后台重出任务的进度轮询：结束后刷新当前画廊
function _pollRegenDone(jid, btn) {
  let tries = 0;
  const t = setInterval(async () => {
    tries += 1;
    // 触发按钮已不在 DOM（关弹窗 / 画廊重绘）→ 立刻停表。旧版只有 1800 次
    // （30 分钟）兜底，关弹窗后仍每 2s 拉一次任务，最多残留 30 分钟。
    if (!btn || !btn.isConnected) { clearInterval(t); return; }
    if (tries > 1800) { clearInterval(t); return; }   // 30 分钟兜底
    if (!pollingAllowed()) return;   // 后台标签不拉；按钮回到前台仍可继续
    try {
      const d = await (await fetch(API + '/api/job/' + jid)).json();
      if (d && (d.status === 'done' || d.status === 'error' || d.status === 'cancelled')) {
        clearInterval(t);
        if (d.status === 'done') {
          toast('重出完成', 'ok');
          refreshGalleries();
        } else {
          toast('重出未成功（' + d.status + '）', 'error');
        }
      }
    } catch (e) { /* 网络抖动忽略，继续轮询 */ }
  }, 2000);
}

// 刷新所有已展开的画廊
function refreshGalleries() {
  const jid = (document.getElementById('charGallery') || {}).dataset?.jid
    || (document.getElementById('kfGallery') || {}).dataset?.jid
    || (document.getElementById('sceneGallery') || {}).dataset?.jid
    || (document.getElementById('propGallery') || {}).dataset?.jid;
  if (!jid) return;
  for (const [id, fn] of [['kfGallery', loadKeyframeGallery], ['sceneGallery', loadSceneGallery],
                          ['propGallery', loadPropGallery], ['charGallery', loadCharacterGallery]]) {
    const box = document.getElementById(id);
    if (box && box.style.display !== 'none') { try { fn(jid); } catch (e) {} }
  }
}

// 取任务详情（复用现有接口，失败返回 null）
async function _fetchJob(jid) {
  try {
    const res = await fetch(API + '/api/job/' + jid);
    if (!res.ok) return null;
    const d = await res.json();
    if (d && d.error) return null;
    return d;
  } catch (e) { return null; }
}

// ── 渲染资产画廊网格（关键帧/场景/道具共用）─────────────────────────
// regen：给每张图挂一个「重出」小按钮（点击不触发看原图）。
// kind=scene/prop → 后端 provider_gen --only <id>；kind=keyframe → agnes_keyframes --cut。
function _renderAssetGallery(box, items, title, emptyHint, kind) {
  if (!items.length) {
    box.innerHTML = '<div style="font-size:13px;color:var(--text2);">' + (emptyHint || '暂无缩略图。')
      + '<button class="btn btn-secondary btn-sm" onclick="makeThumbs(\'' + (box.dataset.jid || '') + '\', this)">↻ 生成缩略图</button></div>';
    return;
  }
  const kindAttr = kind ? " data-kind=\"" + kind + "\"" : '';
  box.innerHTML = '<div style="font-size:12px;color:var(--text2);margin-bottom:8px;">' + title + '</div>'
    + '<div class="rp-gallery-scroll" style="display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:8px;">'
    + items.map(it => `<div style="border:1px solid var(--border);border-radius:6px;overflow:hidden;background:var(--surface2);"${kindAttr}>
          <div style="cursor:pointer;" onclick="openLightbox('${it.full}')">
            <img src="${it.thumb}" loading="lazy" style="width:100%;display:block;aspect-ratio:16/9;object-fit:cover;" alt="${it.name}">
          </div>
          <div style="font-size:11px;color:var(--text2);padding:4px 6px;display:flex;align-items:center;gap:6px;">
            <span style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${it.name}</span>
            ${_regenButton(it, kind, box.dataset.jid || '')}
          </div>
        </div>`).join('')
    + '</div>';
}

// 「重出」小按钮：停止事件冒泡（否则会触发看原图）。
// jid 直接写在按钮 data-jid 上：重出不再依赖全局 currentJobId 或兄弟画廊节点，
// 否则打开旧任务详情（showJobDetail 不设 currentJobId）时取不到 jid → 请求根本不发。
function _regenButton(it, kind, jid) {
  if (!kind) return '';
  const id = it.regenId || it.name;
  const jidAttr = jid ? ' data-jid="' + esc(String(jid)) + '"' : '';
  return `<button class="btn btn-secondary btn-sm" style="padding:1px 6px;font-size:11px;flex:none;"${jidAttr}
    onclick="event.stopPropagation();regenAsset(this,'${kind}','${id}')">↻ 重出</button>`;
}

async function loadCharacterGallery(jid, btn) {
  const box = document.getElementById('charGallery');
  if (!box) return;
  box.style.display = 'block';
  box.dataset.jid = jid;
  for (const id of ['kfGallery', 'videoGallery', 'sceneGallery', 'propGallery']) {
    const b = document.getElementById(id);
    if (b) b.style.display = 'none';
  }
  box.innerHTML = '<div style="font-size:12px;color:var(--text2);">加载中...</div>';
  try {
    const res = await fetch(API + '/api/job/' + jid + '/characters');
    const d = await res.json();
    _renderAssetGallery(box, d.items || [],
      '共 ' + (d.items || []).length + ' 个角色十视图（点图看原图，点「重出」重出该角色十视图）',
      '暂无角色十视图。', 'character');
  } catch (e) {
    box.innerHTML = '<div style="font-size:12px;color:var(--danger);">加载失败: ' + esc(e.message) + '</div>';
  }
}

async function loadSceneGallery(jid, btn) {
  const box = document.getElementById('sceneGallery');
  if (!box) return;
  box.style.display = 'block';
  box.dataset.jid = jid;
  for (const id of ['kfGallery', 'videoGallery', 'propGallery', 'charGallery']) {
    const b = document.getElementById(id);
    if (b) b.style.display = 'none';
  }
  box.innerHTML = '<div style="font-size:12px;color:var(--text2);">加载中...</div>';
  try {
    const res = await fetch(API + '/api/job/' + jid + '/scenes');
    const d = await res.json();
    _renderAssetGallery(box, d.items || [], '共 ' + (d.items || []).length + ' 张场景图（点图看原图，点「重出」单独重出这一张）', '暂无场景图缩略图。', 'scene');
  } catch (e) {
    box.innerHTML = '<div style="font-size:12px;color:var(--danger);">加载失败: ' + esc(e.message) + '</div>';
  }
}

async function loadPropGallery(jid, btn) {
  const box = document.getElementById('propGallery');
  if (!box) return;
  box.style.display = 'block';
  box.dataset.jid = jid;
  for (const id of ['kfGallery', 'videoGallery', 'sceneGallery', 'charGallery']) {
    const b = document.getElementById(id);
    if (b) b.style.display = 'none';
  }
  box.innerHTML = '<div style="font-size:12px;color:var(--text2);">加载中...</div>';
  try {
    const res = await fetch(API + '/api/job/' + jid + '/props');
    const d = await res.json();
    _renderAssetGallery(box, d.items || [], '共 ' + (d.items || []).length + ' 张道具图（点图看原图，点「重出」单独重出这一张）', '暂无道具图缩略图。', 'prop');
  } catch (e) {
    box.innerHTML = '<div style="font-size:12px;color:var(--danger);">加载失败: ' + esc(e.message) + '</div>';
  }
}

// ── 视频画廊：每段 mp4 状态 + 单段重出 ───────────────────────────────
// 数据来自 GET /api/job/<jid>/videos（按 board 段序列出是否已出片）。
async function loadVideoGallery(jid, btn) {
  const box = document.getElementById('videoGallery');
  if (!box) return;
  box.style.display = 'block';
  box.dataset.jid = jid;
  for (const id of ['kfGallery', 'sceneGallery', 'propGallery', 'charGallery']) {
    const b = document.getElementById(id);
    if (b) b.style.display = 'none';
  }
  box.innerHTML = '<div style="font-size:12px;color:var(--text2);">加载中...</div>';
  try {
    const res = await fetch(API + '/api/job/' + jid + '/videos');
    const d = await res.json();
    if (d.error) throw new Error(d.error);
    const items = d.items || [];
    if (!items.length) {
      box.innerHTML = '<div style="font-size:13px;color:var(--text2);">'
        + (d.has_board ? 'board.json 里没有可列出的段。' : '未找到 board.json，无法列出视频段。') + '</div>';
      return;
    }
    const head = '<div style="font-size:12px;color:var(--text2);margin-bottom:8px;">共 '
      + d.total + ' 段：已出片 <b style="color:var(--success,#3ecf8e);">' + d.done
      + '</b>，缺失 <b style="color:var(--warn,#e6a700);">' + d.missing
      + '</b>。点文件名打开视频，点「↻ 重出」只重出这一段。</div>';
    const cards = items.map(it => {
      const state = it.done
        ? '<span style="color:var(--success,#3ecf8e);">✓ 已出片</span>'
        : '<span style="color:var(--warn,#e6a700);">○ 未生成</span>';
      const size = it.done ? ' · ' + (it.size / 1024 / 1024).toFixed(1) + 'MB' : '';
      const href = API + (it.href || '');
      return `<div style="display:flex;align-items:center;gap:8px;padding:6px 8px;border:1px solid var(--border);border-radius:6px;background:var(--surface2);">
          <span style="font-size:12px;flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;${it.done ? 'cursor:pointer;' : ''};"
            ${it.done ? `onclick="window.open('${href}','_blank')"` : ''}>${esc(it.id)}</span>
          <span style="font-size:11px;flex:none;">${state}${size}</span>
          <button class="btn btn-secondary btn-sm" style="padding:1px 6px;font-size:11px;flex:none;"
            onclick="regenVideoSeg('${jid}', '${it.id}', this)">↻ 重出</button>
        </div>`;
    }).join('');
    box.innerHTML = head + '<div class="rp-gallery-scroll" style="display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:8px;">'
      + cards + '</div>';
  } catch (e) {
    box.innerHTML = '<div style="font-size:12px;color:var(--danger);">加载失败: ' + esc(e.message) + '</div>';
  }
}

// 单段视频重出：只重出该段 mp4，不碰其它段。
async function regenVideoSeg(jid, seg, btn) {
  const old = btn ? btn.textContent : '';
  if (btn) { btn.disabled = true; btn.textContent = '提交中…'; }
  try {
    const res = await fetch(API + '/api/job/' + jid + '/regen-video-seg', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ seg: seg }),
    });
    const d = await res.json();
    if (!res.ok) throw new Error(d.error || '提交失败');
    toast(d.msg || ('已提交重出 ' + seg), 'ok');
    if (typeof refreshJobs === 'function') refreshJobs();
  } catch (e) {
    toast('重出失败: ' + e.message, 'error');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = old; }
  }
}

// 只补未生成：后端过滤已存在 mp4，只跑缺失段；已生成的跳过不浪费时间。
async function regenMissingVideos(jid, btn) {
  const old = btn ? btn.textContent : '';
  if (btn) { btn.disabled = true; btn.textContent = '检查中…'; }
  const msg = document.getElementById('retryMsg');
  try {
    const res = await fetch(API + '/api/job/' + jid + '/regen-missing-videos', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}',
    });
    const d = await res.json();
    if (!res.ok) throw new Error(d.error || '提交失败');
    const line = d.msg || ('已提交补跑 ' + d.submitted + ' 段');
    if (msg) { msg.textContent = line; msg.style.color = 'var(--success,#3ecf8e)'; }
    toast(line, d.submitted ? 'ok' : 'error');
    if (d.submitted && typeof refreshJobs === 'function') refreshJobs();
    // 补跑后刷新已打开的视频画廊（若可见）
    const vg = document.getElementById('videoGallery');
    if (vg && vg.style.display !== 'none') setTimeout(() => {
      if (pollingAllowed()) loadVideoGallery(jid);
    }, 1500);
  } catch (e) {
    if (msg) { msg.textContent = '补跑失败: ' + e.message; msg.style.color = 'var(--danger,#ff6b6b)'; }
    toast('补跑失败: ' + e.message, 'error');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = old; }
  }
}

