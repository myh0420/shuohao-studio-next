// 由 index.html 拆出：关键帧画廊 / 资产网格
// 顶层函数保持全局，供 HTML 内联 onclick/onchange 调用

// ── 关键帧画廊：缩略图网格 + 点开看原图 ─────────────────────────────
async function loadKeyframeGallery(jid, btn) {
  const box = document.getElementById('kfGallery');
  if (!box) return;
  box.style.display = 'block';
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
    box.innerHTML = '<div style="font-size:12px;color:var(--text2);margin-bottom:8px;">共 ' + items.length + ' 张关键帧（缩略图，点击看原图）：</div>'
      + '<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:8px;">'
      + items.map(it => `<div style="border:1px solid var(--border);border-radius:6px;overflow:hidden;cursor:pointer;background:var(--surface2);" onclick="openLightbox('${it.full}')">
            <img src="${it.thumb}" loading="lazy" style="width:100%;display:block;aspect-ratio:16/9;object-fit:cover;" alt="${it.name}">
            <div style="font-size:11px;color:var(--text2);padding:4px 6px;">${it.ep} · ${it.name}</div>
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

// ── 渲染资产画廊网格（关键帧/场景/道具共用）─────────────────────────
function _renderAssetGallery(box, items, title, emptyHint) {
  if (!items.length) {
    box.innerHTML = '<div style="font-size:13px;color:var(--text2);">' + (emptyHint || '暂无缩略图。')
      + '<button class="btn btn-secondary btn-sm" onclick="makeThumbs(\'' + (box.dataset.jid || '') + '\', this)">↻ 生成缩略图</button></div>';
    return;
  }
  box.innerHTML = '<div style="font-size:12px;color:var(--text2);margin-bottom:8px;">' + title + '：</div>'
    + '<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:8px;">'
    + items.map(it => `<div style="border:1px solid var(--border);border-radius:6px;overflow:hidden;cursor:pointer;background:var(--surface2);" onclick="openLightbox('${it.full}')">
          <img src="${it.thumb}" loading="lazy" style="width:100%;display:block;aspect-ratio:16/9;object-fit:cover;" alt="${it.name}">
          <div style="font-size:11px;color:var(--text2);padding:4px 6px;">${it.name}</div>
        </div>`).join('')
    + '</div>';
}

async function loadSceneGallery(jid, btn) {
  const box = document.getElementById('sceneGallery');
  if (!box) return;
  box.style.display = 'block';
  box.dataset.jid = jid;
  if (document.getElementById('kfGallery')) document.getElementById('kfGallery').style.display = 'none';
  if (document.getElementById('propGallery')) document.getElementById('propGallery').style.display = 'none';
  box.innerHTML = '<div style="font-size:12px;color:var(--text2);">加载中...</div>';
  try {
    const res = await fetch(API + '/api/job/' + jid + '/scenes');
    const d = await res.json();
    _renderAssetGallery(box, d.items || [], '共 ' + (d.items || []).length + ' 张场景图（缩略图，点击看原图）', '暂无场景图缩略图。');
  } catch (e) {
    box.innerHTML = '<div style="font-size:12px;color:var(--danger);">加载失败: ' + esc(e.message) + '</div>';
  }
}

async function loadPropGallery(jid, btn) {
  const box = document.getElementById('propGallery');
  if (!box) return;
  box.style.display = 'block';
  box.dataset.jid = jid;
  if (document.getElementById('kfGallery')) document.getElementById('kfGallery').style.display = 'none';
  if (document.getElementById('sceneGallery')) document.getElementById('sceneGallery').style.display = 'none';
  box.innerHTML = '<div style="font-size:12px;color:var(--text2);">加载中...</div>';
  try {
    const res = await fetch(API + '/api/job/' + jid + '/props');
    const d = await res.json();
    _renderAssetGallery(box, d.items || [], '共 ' + (d.items || []).length + ' 张道具图（缩略图，点击看原图）', '暂无道具图缩略图。');
  } catch (e) {
    box.innerHTML = '<div style="font-size:12px;color:var(--danger);">加载失败: ' + esc(e.message) + '</div>';
  }
}

