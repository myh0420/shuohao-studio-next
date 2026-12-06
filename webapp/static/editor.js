// P3-4.2 大纲/剧本编辑器：只读写 run 内的 outline.json / script.json。
// 保存后不自动重跑，只打过期标记；旧稿由后端备份到同目录 backups/。
let _docEditorState = null;

function _docLabel(kind) { return kind === 'outline' ? '大纲' : '剧本'; }

async function openDocEditor(outputRel, kind) {
  if (!outputRel) { toast('该任务没有产出目录', 'error'); return; }
  kind = kind === 'outline' ? 'outline' : 'script';
  let data;
  try {
    const res = await fetch(API + '/api/doc?output_rel=' + encodeURIComponent(outputRel)
      + '&kind=' + encodeURIComponent(kind));
    data = await res.json();
    if (!res.ok || data.error) throw new Error(data.error || ('HTTP ' + res.status));
  } catch (e) {
    toast('读取' + _docLabel(kind) + '失败: ' + e.message, 'error');
    return;
  }
  const old = document.getElementById('docEditorModal');
  if (old) old.remove();
  const overlay = document.createElement('div');
  overlay.id = 'docEditorModal';
  overlay.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,.72);z-index:1200;display:flex;align-items:center;justify-content:center;padding:18px;';
  overlay.innerHTML = `
    <div style="background:var(--surface);border:1px solid var(--border);border-radius:8px;max-width:980px;width:100%;max-height:92vh;display:flex;flex-direction:column;padding:18px;position:relative;">
      <button onclick="closeDocEditor()" style="position:absolute;top:10px;right:12px;background:none;border:none;color:var(--text2);font-size:20px;cursor:pointer;">✕</button>
      <h3 style="margin:0 0 6px;font-size:16px;color:var(--text1);">📝 编辑${_docLabel(kind)} · ${esc(outputRel)}</h3>
      <div style="font-size:12px;color:var(--text2);margin-bottom:10px;line-height:1.6;">
        保存只写回 <b>${esc(data.path)}</b>，旧稿自动备份到同目录 <b>backups/</b>；
        <b>不会自动重跑</b>任何步骤，只打「下游可能过期」标记。需要新分镜/视频时请回任务详情按需重跑 ⑦/⑧/⑨。
        ${data.mtime ? `<br>当前文件修改时间：${esc(data.mtime)}` : ''}
      </div>
      <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:8px;">
        <button id="docSaveBtn" class="btn btn-primary btn-sm" onclick="saveDocEditor(false)">💾 校验并保存</button>
        <button id="docForceBtn" class="btn btn-warning btn-sm" style="display:none;" onclick="saveDocEditor(true)">⚠ 质检未过，仍然保存</button>
        <button class="btn btn-secondary btn-sm" onclick="formatDocEditor()">🧹 格式化 JSON</button>
        <button class="btn btn-secondary btn-sm" onclick="reloadDocEditor()">↺ 重新读取</button>
        <span id="docEditorStatus" style="font-size:12px;color:var(--text2);white-space:pre-wrap;flex:1;min-width:220px;"></span>
      </div>
      <textarea id="docEditorText" spellcheck="false" style="width:100%;height:58vh;min-height:320px;resize:vertical;background:var(--surface2,#111);color:var(--text1);border:1px solid var(--border);border-radius:6px;padding:12px;font-family:ui-monospace,Consolas,Menlo,monospace;font-size:12px;line-height:1.55;white-space:pre;overflow:auto;"></textarea>
      <div style="font-size:11px;color:var(--text2);margin-top:6px;">提示：只改内容、不要改顶层结构；script.json 的 episode/scene/beat 结构见 skills/novel-script/references/schema.md。</div>
    </div>`;
  document.body.appendChild(overlay);
  const ta = document.getElementById('docEditorText');
  ta.value = data.content || '';
  _docEditorState = {
    outputRel, kind, ta,
    status: document.getElementById('docEditorStatus'),
    saveBtn: document.getElementById('docSaveBtn'),
    forceBtn: document.getElementById('docForceBtn'),
  };
  overlay.addEventListener('click', (e) => { if (e.target === overlay) closeDocEditor(); });
}

function closeDocEditor() {
  const el = document.getElementById('docEditorModal');
  if (el) el.remove();
  _docEditorState = null;
}

function reloadDocEditor() {
  if (!_docEditorState) return;
  const s = _docEditorState;
  openDocEditor(s.outputRel, s.kind);
}

function formatDocEditor() {
  const s = _docEditorState;
  if (!s) return;
  try {
    s.ta.value = JSON.stringify(JSON.parse(s.ta.value), null, 2);
    s.status.textContent = '已格式化，尚未保存。';
  } catch (e) {
    s.status.textContent = 'JSON 解析失败，未格式化：' + e.message;
  }
}

async function saveDocEditor(force) {
  const s = _docEditorState;
  if (!s) return;
  const content = s.ta.value;
  s.status.textContent = force ? '强制保存中…' : '校验并保存中…';
  s.saveBtn.disabled = true;
  s.forceBtn.disabled = true;
  try {
    const res = await fetch(API + '/api/doc/save', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({output_rel: s.outputRel, kind: s.kind, content, force: !!force}),
    });
    let data = {};
    try { data = await res.json(); } catch (_) {}
    if (!res.ok) {
      if (data.need_force) {
        s.forceBtn.style.display = 'inline-flex';
        s.status.textContent = (data.error || '质量门未通过') + '\n' + (data.validation || '')
          + '\n\n可直接修好再保存；确认接受风险时才点「仍然保存」。';
      } else {
        s.status.textContent = '保存失败：' + (data.error || ('HTTP ' + res.status));
      }
      return;
    }
    s.forceBtn.style.display = 'none';
    s.status.textContent = data.msg || '已保存。';
    if (data.backup) s.status.textContent += '\n备份：' + data.backup;
    if (data.stale && data.stale.length) {
      s.status.textContent += '\n\n下游过期标记：\n' + data.stale.map(x => '· ' + x.detail).join('\n');
    }
    toast(_docLabel(s.kind) + '已保存；未自动重跑', 'success');
  } catch (e) {
    s.status.textContent = '保存失败：' + e.message;
  } finally {
    s.saveBtn.disabled = false;
    s.forceBtn.disabled = false;
  }
}