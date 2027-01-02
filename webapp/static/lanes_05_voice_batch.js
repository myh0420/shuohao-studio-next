/* lanes_05_voice_batch.js — 支路工作台第 5/12 片（P192 从 lanes.js 单 IIFE 切出）
 *
 * 职责：语音账与批次：引擎探活账、批次面板、旁白重合成、codev 提交
 * 原行号：L4611-L5758（lanes.js 13803 行，切前快照在 archive/2027-01-02_p192/）
 *
 * 为什么是平铺而不是命名空间：P192 拍板「继续全局平铺，靠 <script> 顺序」。
 * 本片里的 function / const / let 都在 script 顶层，跨片共享全局词法环境；
 * 因此：
 *   1) 本片必须排在 lanes.html 里第 5 个（前一片之后、后一片之前），顺序不能换；
 *   2) 片内不要再包 IIFE —— 包了就把后面的片挡在外面了；
 *   3) 片与片之间不要出现同名顶层声明（重复 const/let 会直接 SyntaxError）。
 * 判据：scripts/check_js_parts.py 校验「拼接等价 + 无重名 + HTML 顺序一致」。
 */
'use strict';

const VOXFAIL_KEY = 'lanes.codev.voxfail';
const VOXFAIL_KEEP = 20;
function voxFailLoad() {
  if (S.voxFail) return S.voxFail;
  let m = {};
  try {
    const raw = localStorage.getItem(VOXFAIL_KEY) || '';
    const d = JSON.parse(raw || '{}');
    if (d && typeof d === 'object' && !Array.isArray(d)) m = d;
  } catch (e) { m = {}; }
  S.voxFail = m;
  return m;
}
function voxFailSave() {
  try {
    const m = S.voxFail || {};
    const ks = Object.keys(m).sort(function (a, b) {
      return String((m[b] || {}).at || '').localeCompare(String((m[a] || {}).at || ''));
    }).slice(0, VOXFAIL_KEEP);
    const out = {};
    ks.forEach(function (k) { out[k] = m[k]; });
    S.voxFail = out;
    localStorage.setItem(VOXFAIL_KEY, JSON.stringify(out));
  } catch (e) { /* 私窗口存不了，就只在本页有效 */ }
}
function voxFailNow() {
  const d = new Date();
  const p = function (n) { return (n < 10 ? '0' : '') + n; };
  return p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
}
// 删那一条：全 id 与短 id 都可能被记过一次，一起清——否则"通了"之后换个入口点开
// 又冒出来一条旧的。
function voxFailDrop(jid) {
  const m = S.voxFail || {};
  const id = String(jid || '');
  let hit = false;
  Object.keys(m).forEach(function (k) {
    if (k === id || (id && (k.indexOf(id) === 0 || id.indexOf(k) === 0))) {
      delete m[k];
      hit = true;
    }
  });
  if (hit) voxFailSave();
  return hit;
}
// P144：这本账原来只露"最近那一条"，其余十几条藏在 localStorage 里，人根本不知道
// 它们存在（也就无从判断"是不是每次都断在同一段"）。给一个能展开的出口：按时刻
// 倒序列出来，每条后跟一颗「撤掉」——撤是"我知道这条不用再看了"，不是改片子。
function voxFailList() {
  const m = voxFailLoad();
  return Object.keys(m).map(function (k) {
    const one = m[k] || {};
    return { key: k, at: String(one.at || ''), bad: String(one.bad || ''),
             verdict: String(one.verdict || ''), advice: String(one.advice || '') };
  }).sort(function (a, b) { return String(b.at).localeCompare(String(a.at)); });
}
function voxFailDropOne(key) {
  const m = S.voxFail || {};
  const k = String(key || '');
  if (!k || !(k in m)) return false;
  delete m[k];
  voxFailSave();
  return true;
}
let voxFailOpen = false;
function voxFailBoxMount() {
  const card = $('detailCard');
  const body = $('detailBody');
  if (!card || !body || !body.parentNode) return null;
  let box = $('voxFailBox');
  if (!box) {
    box = document.createElement('div');
    box.id = 'voxFailBox';
    box.style.cssText = 'margin:8px 0;padding:8px 10px;border-left:2px solid var(--line2);'
      + 'font-size:12px;color:var(--fg3);line-height:1.7';
    body.parentNode.insertBefore(box, body);
  }
  return box;
}
// 重绘（不动开关）：撤掉一条之后要停在"展开"上，不能一撤就把整层收起来
function cvVoiceFailDraw(jid) {
  const box = voxFailBoxMount();
  if (!box) return false;
  const rows = voxFailList();
  box.hidden = false;
  box.innerHTML = '<div style="color:var(--fg2);margin-bottom:2px">这本账里记着 '
    + rows.length + ' 条（最多留 ' + VOXFAIL_KEEP + ' 条，成功一次就自动清掉那一条）：</div>'
    + (rows.length ? rows.map(function (x) {
      return '<div style="margin-top:2px">'
        + '<span style="color:var(--fg2)">' + esc(x.key) + '</span>'
        + (x.at ? '　' + esc(x.at) : '')
        + '　' + esc(x.bad || '（没记原因）')
        + '　<a href="javascript:void(0)" data-voxdrop="' + esc(x.key) + '"'
        + ' style="color:var(--fg3);text-decoration:underline dotted">撤掉</a></div>';
    }).join('') : '<div style="color:var(--fg4)">已经清空了。</div>')
    + '<div style="margin-top:4px;color:var(--fg4)">撤掉只是让这一条不再挂在那条任务上，'
    + '不动片子、不动产出目录。</div>';
  box.querySelectorAll('[data-voxdrop]').forEach(function (a) {
    a.onclick = function () {
      const k = String(a.dataset.voxdrop || '');
      if (voxFailDropOne(k)) cvVoiceFailDraw(jid);
      return false;
    };
  });
  return true;
}
function cvVoiceFailMore(jid) {
  voxFailOpen = !voxFailOpen;
  const box = voxFailBoxMount();
  if (!box) return false;
  if (!voxFailOpen) { box.innerHTML = ''; box.hidden = true; return false; }
  return cvVoiceFailDraw(jid);
}

// P142：旁白那一格后面补一行"上次重合成没成"（C7）。原来失败结论只活在那一次
// 的顶部提示条里，人点开别的东西、或者过一会儿再翻这条任务，就再也看不见
// "是网络不通还是音色不对"——下次照样会先在音色那一格乱改。
// 来源两处：这一次会话里点过「只重合成旁白」并失败的（S.voxFail），以及
// 探活账里最近一次的结论（S.voiceProbe），后者的措辞是服务端算好的。
function cvVoiceFailNote(jid) {
  const m = voxFailLoad();
  const id = String(jid || '');
  if (id && m[id]) return m[id];
  // 列表给的是短 id（前 8 位）、详情给的是全 id：两边得对得上，否则"上次没成"
  // 只在列表点进来那一次看得见，刷新后再点开就没了。
  const ks = Object.keys(m);
  for (let i = 0; i < ks.length; i++) {
    const k = ks[i];
    if (k && id && (k.indexOf(id) === 0 || id.indexOf(k) === 0)) return m[k];
  }
  const pb = S.voiceProbe;
  if (pb && pb.n && Number(pb.bad_n) > 0 && !(pb.last && pb.last.ok) && pb.verdict) {
    return { at: '', verdict: String(pb.verdict || ''), advice: String(pb.advice || ''),
             bad: '最近这几次探活没通' };
  }
  return null;
}
function cvVoiceFailRow(d) {
  const jid = String((d && ((d.job || {}).id)) || S.jid || '');
  const one = cvVoiceFailNote(jid);
  if (!one) return '';
  const cols = 'color:var(--err)';
  // P144：这本账里可能记着好几条（同上一条片子、同一次断线）。挂一颗"账里还有 N 条"，
  // 点了在详情顶上摊开——人才能看出"是不是每次都断在同一段"。
  const nAll = voxFailList().length;
  const more = (nAll > 1)
    ? '<a href="javascript:void(0)" onclick="LanesUI.cvVoiceFailMore(&quot;' + esc(jid)
      + '&quot;);return false" style="margin-left:10px;color:var(--fg3)">账里还有 '
      + nAll + ' 条</a>'
    : '';
  // P143：这一行后面挂一颗「再探一次」。探活在 GET 里只读账（不现探，现探要三秒），
  // 人此刻要的是"现在到底通没通"，所以这条走到现探的 POST 上；通了就把这行删掉。
  return '<span class="k">上次没成</span><span style="' + cols + '">'
    + esc(String(one.bad || '语音引擎没通'))
    + (one.verdict ? '　· 结论：' + esc(String(one.verdict)) : '')
    + (one.advice ? '　· 怎么办：' + esc(String(one.advice)) : '')
    + '</span>'
    + (jid
      ? '<a href="javascript:void(0)" onclick="LanesUI.cvVoiceProbeNow(' + "'"
        + esc(jid) + "'" + ');return false" style="margin-left:10px;color:var(--run)">再探一次</a>'
      : '')
    + more
    + (one.at ? '<span style="color:var(--fg3);margin-left:8px">' + esc(String(one.at)) + '</span>' : '');
}
// P143：详情里那颗「再探一次」。现探一次（服务端三秒超时），通了就把这一行删掉，
// 没通就把这一次的结论换上去——不是再攒一条历史，人看的是"刚才这一把"。
let cvVoiceProbing = false;
async function cvVoiceProbeNow(jid) {
  const id = String(jid || S.jid || '');
  if (cvVoiceProbing) return;
  cvVoiceProbing = true;
  try { setTip('正在探一次语音引擎（最多三秒）…', 'var(--fg2)'); } catch (e) { /* 顶部条不在 */ }
  let d = null;
  try {
    d = await jpost('/api/lanes/voice-probe', {});
  } catch (e) {
    cvVoiceProbing = false;
    const m = String((e && e.message) || e || '探不动');
    try { setTip('探不动：' + m, 'var(--bad)'); } catch (e2) { /* 同上 */ }
    try { jobNote('探不动：' + m, 'bad'); } catch (e2) { /* 同上 */ }
    return;
  }
  cvVoiceProbing = false;
  if (d && d.has) {
    S.voiceProbe = d;
    try { cvProbeRender(); } catch (e) { /* 探活那块没挂上 */ }
  }
  const pr = (d && d.probe) || {};
  const okNow = !!pr.ok;
  if (okNow) {
    voxFailDrop(id);
    const line = '探通了：这台机器现在连得上语音引擎（' + Number(pr.ms || 0) + 'ms）'
      + '　· 那行「上次没成」已经撤掉，可以点「只重合成旁白」了';
    try { setTip(line, 'var(--ok)'); } catch (e) { /* 顶部条不在 */ }
    try { jobNote(line); } catch (e) { /* 同上 */ }
  } else {
    if (!S.voxFail) voxFailLoad();
    const why = String(pr.why || pr.stage || '');
    S.voxFail[id] = {
      at: voxFailNow(),
      bad: '语音引擎还是没通',
      verdict: why ? ('断在 ' + String(pr.stage || '?') + ' 段：' + why.slice(0, 90)) : '',
      advice: String((d && d.advice) || ''),
    };
    voxFailSave();
    const line = '还是没通（' + Number(pr.ms || 0) + 'ms，断在 '
      + String(pr.stage || '?') + ' 段）' + (why ? '：' + why.slice(0, 80) : '');
    try { setTip(line, 'var(--bad)'); } catch (e) { /* 顶部条不在 */ }
    try { jobNote(line, 'bad'); } catch (e) { /* 同上 */ }
  }
  if (id) { try { await openDetail(id, true); } catch (e) { /* 详情打不开也不影响回执已给出 */ } }
}

function cvProbeRender() {
  const btn = $('codevProbeBtn');
  const list = $('codevProbeList');
  const d = S.voiceProbe;
  if (!btn || !list || !d) return;
  const stg = Object.keys(d.stages || {});
  const stgTxt = stg.length ? '（' + stg.map(function (k) {
    return k + ' 段 ' + d.stages[k] + ' 次';
  }).join(' / ') + '）' : '';
  // P140：最近一次是通的，就别再用"最近 N 次里 M 次不通"当标题——那句话说的
  // 是历史，人此刻要知道的是"现在能不能交"。
  const lastOk = !!(d.last && d.last.ok);
  btn.textContent = (lastOk
    ? ('语音引擎：最近一次通了（' + Number(d.n) + ' 次里 ' + Number(d.bad_n) + ' 次不通）' + stgTxt)
    : ('语音引擎：最近 ' + Number(d.n) + ' 次探活里 ' + Number(d.bad_n) + ' 次不通' + stgTxt))
    + (cvProbeOpen ? '，收起' : '，点开看');
  // P140：段位是黑话（`tls` 段 / `tcp` 段）——一句话结论 + 下一步由服务端算好，
  // 这里只负责上色与排版：能交是绿、要小心是琥珀、交不了是红。
  const tone = String(d.tone || 'none');
  const col = tone === 'ok' ? 'var(--ok)' : (tone === 'bad' ? 'var(--err)' : 'var(--warn)');
  const head = (d.verdict ? ('<div style="padding:2px 0 3px;color:' + col + '">'
    + esc(String(d.verdict)) + '</div>') : '')
    + (d.advice ? ('<div style="padding:0 0 5px;color:var(--fg2)">' + esc(String(d.advice))
      + '</div>') : '');
  if (!cvProbeOpen) { list.style.display = 'none'; return; }
  list.style.display = '';
  list.innerHTML = head + ((d.recent || []).slice().reverse().slice(0, 12).map(function (x) {
    return '<div style="padding:2px 0;color:' + (x.ok ? 'var(--fg2)' : 'var(--err)') + '">'
      + esc(String(x.at || '').slice(5, 19)) + ' · ' + (x.ok ? '通' : '不通')
      + ' · ' + esc(String(x.stage || '')) + ' 段 · ' + Number(x.ms || 0) + 'ms'
      + (x.why ? '　<span style="color:var(--fg3)">' + esc(String(x.why).slice(0, 46)) + '</span>' : '')
      + '</div>';
  }).join('') || '<div style="color:var(--fg3)">账里还没有记录</div>');
}


// 裁一块看清晰度（P124，P125 加"自己拉框"）：和 4K 是一对。后端只裁不放大——
// 插值放大的图和原片一样糊，看着还挺大，等于把"到底细不细"这个问题盖住。
// 所以在页面上原样显示，旁边写清"这块在成片里占多少像素"，由人自己判。
//
// P125 补的是"框不对就没法比"：默认框只落在画面中上部，想看角上的字就没招。
// 现在给整帧图，点哪儿框挪到哪儿；框大小用两档按钮调；框与时间点记住上次，
// 便于同一位置反复比 4K 与 1080——这两件事都要"同一块"，靠每次重新猜四个小数做不到。
const CV_ZOOM_KEY = 'lanes.codev.zoom';
const CV_ZOOM_BOX = [0.30, 0.36, 0.40, 0.26];
const cvZoom = { box: CV_ZOOM_BOX.slice(), t: null, jid: '' };

function cvZoomLoad() {
  try {
    const d = JSON.parse(localStorage.getItem(CV_ZOOM_KEY) || '{}');
    if (d && Array.isArray(d.box) && d.box.length === 4) {
      const b = d.box.map((x) => Number(x));
      if (b.every((x) => x >= 0 && x <= 1) && b[2] >= 0.05 && b[3] >= 0.05
          && b[0] + b[2] <= 1 && b[1] + b[3] <= 1) cvZoom.box = b;
    }
    if (d && d.t !== null && d.t !== undefined && d.t !== '') {
      const t = Number(d.t);
      if (t >= 0) cvZoom.t = t;
    }
  } catch (e) { /* 隐私模式读不了就当没记住 */ }
}

function cvZoomSave() {
  try {
    localStorage.setItem(CV_ZOOM_KEY, JSON.stringify({ box: cvZoom.box, t: cvZoom.t }));
  } catch (e) { /* 存不了不影响这一次裁 */ }
}

// 把框的示意画在整帧图上：不画的话，"框在哪"只能靠 hint 里四个小数去想。
function cvZoomRect() {
  const r = $('zoomRect');
  if (!r) return;
  r.style.left = (cvZoom.box[0] * 100).toFixed(2) + '%';
  r.style.top = (cvZoom.box[1] * 100).toFixed(2) + '%';
  r.style.width = (cvZoom.box[2] * 100).toFixed(2) + '%';
  r.style.height = (cvZoom.box[3] * 100).toFixed(2) + '%';
  const lbl = $('zoomBoxLbl');
  if (lbl) {
    lbl.textContent = '框 ' + cvZoom.box.map((x) => (x * 100).toFixed(0) + '%').join(' / ')
      + (cvZoom.t === null ? ' · 时间点按片长 55%' : (' · 第 ' + cvZoom.t + ' 秒'));
  }
}

// 点整帧挪框中心：保持宽高不变，只挪位置——宽高是"看多大一块"的口径，
// 位置是"看哪儿"，两者混在一起调会让人每次都得重设一遍。
function cvZoomPick(ev) {
  const im = $('zoomFrame');
  if (!im) return;
  const b = im.getBoundingClientRect();
  if (!b.width || !b.height) return;
  const cx = (ev.clientX - b.left) / b.width;
  const cy = (ev.clientY - b.top) / b.height;
  const w = cvZoom.box[2], h = cvZoom.box[3];
  cvZoom.box[0] = Math.min(1 - w, Math.max(0, cx - w / 2));
  cvZoom.box[1] = Math.min(1 - h, Math.max(0, cy - h / 2));
  cvZoomRect();
  // P125 真机撞出来的：框挪完不存的话，"记住上次"只在"再裁一次"之后才生效。
  // 人拉好框、看一眼就走，下次回来框还在默认位置——那就不叫记住了。
  cvZoomSave();
}

// 框大一档 / 小一档：宽按 1.25 倍步进、高按同一比例跟着走，
// 免得改完宽高比之后同一块字看着变形。
function cvZoomStep(dir) {
  const k = dir > 0 ? 1.25 : 0.8;
  const w = Math.min(0.9, Math.max(0.08, cvZoom.box[2] * k));
  const h = Math.min(0.9, Math.max(0.08, cvZoom.box[3] * k));
  const cx = cvZoom.box[0] + cvZoom.box[2] / 2;
  const cy = cvZoom.box[1] + cvZoom.box[3] / 2;
  cvZoom.box = [Math.min(1 - w, Math.max(0, cx - w / 2)),
                Math.min(1 - h, Math.max(0, cy - h / 2)),
                Number(w.toFixed(3)), Number(h.toFixed(3))];
  cvZoomRect();
  cvZoomSave();     // 同 cvZoomPick：改了框就要记，不然下次回来还是旧的
}

async function zoomShot(jid, btn) {
  if (!jid) return;
  const box = $('zoomBox');
  const msg = $('expMsg');
  if (btn) btn.disabled = true;
  if (msg) msg.textContent = '正在抽一帧裁一块…';
  const body = { box: cvZoom.box.map((x) => Number(Number(x).toFixed(3))) };
  if (cvZoom.t !== null && cvZoom.jid === jid) body.t = cvZoom.t;
  try {
    const r = await fetch('/api/job/' + encodeURIComponent(jid) + '/codev/zoom', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok || d.error) throw new Error(d.error || ('HTTP ' + r.status));
    cvZoom.jid = jid;
    cvZoom.t = Number(d.t);
    if (Array.isArray(d.box) && d.box.length === 4) cvZoom.box = d.box.map(Number);
    cvZoomSave();
    if (box) {
      box.hidden = false;
      const wh = (d.size || [0, 0]);
      const fw = (d.from || [0, 0]);
      // 整帧 + 框示意：左图点哪儿框挪哪儿。整帧按宽度 260 显示——
      // 4K 帧直接铺开会把版面撑爆，缩略图只用来定位，判清晰度看右边那块原像素。
      box.innerHTML = (d.frame_url
        ? ('<div id="zoomWrap" onclick="LanesUI.zoomPick(event)"'
           + ' style="position:relative;display:inline-block;width:260px;cursor:crosshair"'
           + ' title="点一下把框挪到这儿"><img id="zoomFrame" src="' + esc(d.frame_url)
           + '" alt="整帧" style="display:block;width:100%;border-radius:8px;'
           + 'border:1px solid #2b3340"><div id="zoomRect" style="position:absolute;'
           + 'border:1px solid #c9a227;background:rgba(201,162,39,.14);pointer-events:none;'
           + 'box-sizing:border-box"></div></div>')
        : '')
        + '<img src="' + esc(d.url) + '" alt="裁块"'
        + ' style="max-width:100%;image-rendering:pixelated;border-radius:8px;'
        + 'border:1px solid #2b3340;background:#000;margin-left:14px;vertical-align:top">'
        + '<div class="hint" style="margin-top:6px"><span id="zoomBoxLbl"></span>'
        + ' · 这块 ' + wh[0] + '×' + wh[1] + ' 像素，来自 ' + fw[0] + '×' + fw[1]
        + ' 的成片（没有放大）。'
        + (d.frame_url ? '点左边整帧可以把框挪过去；' : '')
        + '改完框再点一次「裁一块」。</div>'
        + '<div style="margin-top:6px"><button class="btn" type="button"'
        + ' onclick="LanesUI.zoomStep(-1)">框小一档</button> '
        + '<button class="btn" type="button" onclick="LanesUI.zoomStep(1)">框大一档</button>'
        + '</div>';
      cvZoomRect();
    }
    if (msg) {
      msg.textContent = '裁好了：' + (d.size || [0, 0]).join('×') + ' 原像素，来自 '
        + (d.from || [0, 0]).join('×') + '（' + d.mp4 + '）';
    }
  } catch (e) {
    if (msg) msg.textContent = '裁块失败：' + e.message;
  } finally {
    if (btn) btn.disabled = false;
  }
}

// previewSec>0 = 只渲前几秒（P91）。表本身不改，截断在 C1 做：
// 试片与整段共享同一张表，所以"我改完表先看 3 秒"看到的和整段是同一版式。
async function submitCodev(previewSec) {
  const pv = Number(previewSec || 0) || 0;
  const raw = ($('codevEdit').value || '').trim();
  const msg = $('codevMsg');
  const btn = pv > 0 ? ($('codevPreviewBtn') || $('codevSubmitBtn')) : $('codevSubmitBtn');
  if (!raw) { msg.className = 'msg err'; msg.textContent = '先贴一张剪辑表（JSON）'; return; }
  // 前端只做"是不是 JSON 对象"这一道粗筛；字段级的对错交给 C1，
  // 它会把每一条 problem 原样写回来（后端才是唯一口径）。
  try {
    const probe = JSON.parse(raw);
    if (!probe || typeof probe !== 'object' || Array.isArray(probe)) {
      msg.className = 'msg err'; msg.textContent = '剪辑表顶层要是对象：{"shots":[…]}'; return;
    }
    if (!Array.isArray(probe.shots) || !probe.shots.length) {
      msg.className = 'msg err'; msg.textContent = '缺 shots：至少要一条镜头'; return;
    }
  } catch (e) {
    msg.className = 'msg err';
    msg.textContent = '不是合法 JSON：' + e.message;
    return;
  }
  const payload = {
    lane: 'codev',
    codev_edit: raw,
    aspect_ratio: (($('codevAr') || {}).value || '9:16'),
    codev_style: (($('codevStyle') || {}).value || 'signal'),
    codev_fps: Number((($('codevFps') || {}).value) || 30) || 30,
    codev_reuse: Number((($('codevReuse') || {}).value) || 1),
    codev_max_copy: Number((($('codevMaxCopy') || {}).value) || 6),
    // P90：配乐门。0 = 静音占位（对照实验要跑得起来，且报告里会写明 silence）。
    codev_music: Number((($('codevMusic') || {}).value) || 1),
    // P91：卡点强度（0–1）与试片秒数（0 = 整段）
    codev_music_intensity: Number((($('codevIntensity') || {}).value) || 0.6) || 0.6,
    // P120：铺底（pad / piano / pulse）。认不出的值一律当 pad——别把旧缓存里的空值
    // 当成"用户想要 pulse"，那会让人听出来"怎么突然没铺底了"。
    // P121：多一个 auto（按片型自动挑）。它不在"认不出"那一堆里：auto 是合法选择，
    // 只在真正拿到空值/陌生值时回退 pad。
    codev_music_bed: ((() => {
      const v = String((($('codevBed') || {}).value) || 'auto').trim().toLowerCase();
      return (v === 'piano' || v === 'pulse' || v === 'auto') ? v : 'pad';
    })()),
    codev_preview: pv,
    // P92：接触表当门（1 = 停在 contact.jpg 等确认）与它最多等多久（秒）
    codev_gate: Number((($('codevGate') || {}).value) || 0) || 0,
    codev_gate_wait: Number((($('codevGateWait') || {}).value) || 900) || 900,
    // P113：附表（历史判不了的点一览）最多画几行。以前只能在配置里改、还得重启，
    // 现在跟这条任务一起交上去——"这条我想一屏多看两行"是这一条的事，不是全局的事。
    codev_sheet_rows: Number((($('codevSheetRows') || {}).value) || 6) || 6,
    // P114：成片目标响度。注意这里不能写 `|| -15`——填 0 的语义是"不拉"，会被兜底吞掉。
    // 所以先判断"输入框在不在、值是不是空串"，空才用默认。
    codev_loud_target: (() => {
      const el = $('codevLoudTarget');
      if (!el || String(el.value).trim() === '') return -15;
      const v = Number(el.value);
      return Number.isFinite(v) ? v : -15;
    })(),
    // P116：条高口径。P117：多一档 auto（按画幅自己选），现在它是默认。
    // 只认这三个值：认不出来的（空、旧缓存、手改的）一律当 auto，别把没选当成"用户想要 side"。
    codev_hud_h_mode: ((() => {
      const v = String((($('codevHudMode') || {}).value) || 'auto').trim().toLowerCase();
      return (v === 'h' || v === 'side') ? v : 'auto';
    })()),
    // P123：音效开关与输出倍率。两个都是"只改成片长什么样"，认不出的值回默认：
    // 音效默认开（零素材、几毫秒生成），倍率默认 1（4K 要 4 倍时间，得人自己选）。
    codev_sfx: Number((($('codevSfx') || {}).value) || 1) ? 1 : 0,
    // P124：音效套子。auto = 后端按镜型投票；只认那四个值，陌生值也交给后端收口。
    codev_sfx_kit: String((($('codevSfxKit') || {}).value) || 'auto').trim().toLowerCase() || 'auto',
    codev_scale: Number((($('codevScale') || {}).value) || 1) === 2 ? 2 : 1,
    // P126：按镜 4K。留空 = 不给这个键（后端就按「清晰度」整片渲）；
    // 非空的写法后端认识 auto / 2,5,7 / 2-4，认不出的会退回整片并在账里说一句。
    codev_hi_shots: ((($('codevHiShots') || {}).value || '').trim() || undefined),
    // P129：4K 降噪开关。只认 light / off；别的值交给后端收口（后端默认 light）。
    codev_denoise: ((($('codevDenoise') || {}).value || '').trim().toLowerCase() || 'light'),
    // P133：上一版对照片留多久（off / 1h / manual）。只认这三个值，陌生的交给后端
    // 收口成 1h——这一格是"留删"的口径，填错不该挡住提交。
    codev_prev_keep: (() => {
      const v = String((($('codevPrevKeep') || {}).value) || '1h').trim().toLowerCase();
      return (v === 'off' || v === 'manual') ? v : '1h';
    })(),
    // P135：逐镜 SSIM 的预算（秒）。留空 / 0 一律当"不设上限"——后端把 0 读成
    // 不设预算，所以留空不会变成"一镜都不比"；只有真填了正数才掐。
    codev_ssim_budget_sec: (() => {
      const el = $('codevSsimBudget');
      if (!el || String(el.value).trim() === '') return 0;
      const v = Number(el.value);
      return Number.isFinite(v) && v > 0 ? v : 0;
    })(),
    // P123：按片选音色/语速。留空时给 undefined —— JSON.stringify 会把它整个丢掉，
    // 于是后端回落到全局默认，而不是收到一个空串把全局值覆盖成"空音色"。
    codev_voice_name: ((($('codevVoiceName') || {}).value || '').trim() || undefined),
    codev_voice_rate: ((($('codevVoiceRate') || {}).value || '').trim() || undefined),
  };
  const od = ($('codevOutDir') ? $('codevOutDir').value : '').trim().replace(/^"|"$/g, '');
  if (od) { payload.output_dir = od; payload.reuse = true; payload.resume = true; }
  btn.disabled = true;
  msg.className = 'msg';
  msg.textContent = pv > 0 ? ('提交试片（前 ' + pv + ' 秒）…') : '提交中…';
  try {
    const d = await postRun(payload);
    msg.className = 'msg ok';
    msg.textContent = '已提交 ' + d.id + (d.status === 'queued' ? '（排队中）' : '')
      + (pv > 0 ? ' · 试片 ' + pv + 's，只出 preview.mp4' : '') + receiptNote();
    try { localStorage.setItem('lanes.codev', raw); } catch (e) {}
    // P131：把这一次的预估记下来，下一次打开表单就能说"比上次多/少多少秒"。
    // 只记成功提交的那次——提交失败还写进去，等于让"上次"变成一个没发生过的版本。
    try {
      const _c = cvCostNow();
      if (_c) {
        localStorage.setItem(CV_LAST_KEY, JSON.stringify({
          dn: _c.dn, sec: Math.round(_c.sec * 10) / 10, mb: Math.round(_c.mb * 10) / 10,
          at: new Date().toISOString(),
        }));
      }
    } catch (e) {}
    S.jid = d.id; S.submitted = d.id; S.lane = 'codev';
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

// ── 读一遍并填单（P35）：只填表，不提交 ──────────────────
// 机器给的是"切哪儿"，不是"替你决定"。所以：填进 textarea（还能改）、
// 逐条列出被撤掉的刀和「可能切在句中」的刀，并明说没提交。
function renderCutPlan(d) {
  const box = $('cutFillOut');
  if (!box) return;
  const cl = d.cutlist || {}, st = cl.stats || {}, rd = d.read || {};
  const bad = !d.ok;
  const rows = (cl.marks || []).map(c => `<tr>
      <td class="t">${Number(c.t).toFixed(2)}s</td>
      <td class="sid">${esc(c.kind || '—')}</td>
      <td class="n">${c.conf === 'high' ? '<span class="ok">high</span>'
        : '<span style="color:var(--warn,#e0a63a)">mid · 可能切在句中</span>'}</td>
      <td class="txt" style="font-size:12px">${esc(c.why || '')}</td>
    </tr>`).join('');
  const merged = (cl.merged || []).map(m => `<li>${Number(m.t).toFixed(2)}s —
      ${esc(m.reason || '')}（${esc(m.kind || '')}）</li>`).join('');
  const warns = (rd.warns || []).map(w => `<li>${esc(w)}</li>`).join('');
  box.innerHTML = `
    <div class="qc ${bad ? 'bad' : (st.mid_marks ? 'warn' : 'ok')}">
      <div class="qc-h">📝 剪辑单草案
        <span class="hint">机器按留白排的；还没提交，改完再点「开始剪」</span><span class="grow"></span>
        <span>${bad ? '没出单' : st.ranges + ' 段 / 共 ' + Number(st.sum_dur || 0).toFixed(2) + 's'}</span></div>
      ${bad ? `<div class="meta-row" style="color:var(--bad,#e5484d)">${esc(d.why || '没出单')}</div>` : `
      <div class="qc-grid">
        <div><span class="k">切点</span><b>${st.cuts_kept || 0}</b> / 提了 ${st.cuts_offered || 0}</div>
        <div><span class="k">撤掉的刀</span><b>${st.cuts_dropped || 0}</b><span class="k">（不足 ${st.min_shot_rule}s 的段）</span></div>
        <div><span class="k">最短 / 最长段</span><b>${Number(st.min_shot || 0).toFixed(2)}s</b> / ${Number(st.max_shot || 0).toFixed(2)}s</div>
        <div><span class="k">可能切在句中</span><b>${st.mid_marks || 0}</b> 刀</div>
        <div><span class="k">转录</span>${st.transcribed ? '有（' + (rd.sentences || 0) + ' 句 / ' + (rd.chars || 0) + ' 字）'
          : '<span class="bad">没有（切点只按留白挑）</span>'}</div>
        <div><span class="k">源目录</span>${(rd.zero_write || {}).ok
          ? '零写入 ' + esc((rd.zero_write || {}).before || '') : '<span class="bad">被改动了</span>'}</div>
      </div>
      <div class="meta-row" style="margin-top:6px">${esc(cl.note || '')}</div>
      ${merged ? `<div class="meta-row" style="margin-top:6px;color:var(--fg3)">撤掉的切点：</div>
        <ul class="qc-list" style="margin:2px 0 0 18px">${merged}</ul>` : ''}
      ${warns ? `<ul class="qc-list" style="margin:6px 0 0 18px">${warns}</ul>` : ''}
      <div class="meta-row" style="margin-top:8px;color:var(--fg3)">已填进上面的剪辑单，<b>没有提交任何任务</b>；要剪再点「开始剪」。</div>
      <div style="max-height:34vh;overflow:auto;margin-top:8px;border:1px solid var(--line);border-radius:8px">
        <table class="cues">
          <thead><tr><th style="width:80px">切点</th><th style="width:90px">依据</th><th style="width:150px">可信度</th><th>凭什么切这儿</th></tr></thead>
          <tbody>${rows || '<tr><td colspan="4" style="color:var(--fg3)">没有切点</td></tr>'}</tbody>
        </table>
      </div>`}
    </div>`;
  box.hidden = false;
}

async function cutFill() {
  const src = ($('cutSrc').value || '').trim().replace(/^"|"$/g, '');
  const msg = $('cutMsg');
  const btn = $('cutFillBtn');
  if (!src) { msg.className = 'msg err'; msg.textContent = '先填源片路径'; return; }
  if (!isVideoPath(src)) { msg.className = 'msg err'; msg.textContent = '看着不像视频文件'; return; }
  // P37：填单会覆盖剪辑框里已有的内容。你要是改过那张单，先问一声再覆盖——
  // 但不用 window.confirm（内置浏览器里原生弹窗会把整页卡住，实测）。
  const cur = ($('cutEdits').value || '').trim();
  const mine = (S.cutFilled || '').trim();
  if (cur && cur !== mine && !S.cutFillArmed) {
    S.cutFillArmed = true;
    btn.dataset.label = btn.textContent;
    btn.textContent = '⚠ 剪辑框里有内容，再点一次就覆盖';
    msg.className = 'msg'; msg.textContent = '机器会重排整张单、覆盖你改过的内容；不想覆盖就先点「开始剪」或清空剪辑框';
    clearTimeout(S.cutFillTimer);
    S.cutFillTimer = setTimeout(() => {
      S.cutFillArmed = false;
      btn.textContent = btn.dataset.label || '🔎 读一遍并填单（不提交）';
    }, 6000);
    return;
  }
  S.cutFillArmed = false;
  clearTimeout(S.cutFillTimer);
  if (btn.dataset.label) btn.textContent = btn.dataset.label;
  btn.disabled = true;
  const minShot = Math.max(0.2, Number(($('cutMinShot') || {}).value) || 1.0);
  msg.className = 'msg'; msg.textContent = '正在读源片（首次约 1–2 分钟，之后走缓存）…';
  try {
    const d = await jpost('/api/lanes/cut/plan', { src: src, min_shot: minShot });
    if (!d.ok) {
      renderCutPlan(d);
      msg.className = 'msg err';
      msg.textContent = '没出单：' + (d.why || '');
      return;
    }
    // 只填不改：机器出的单原样落进 textarea，用户想改就改
    $('cutEdits').value = (d.cutlist || {}).text || '';
    S.cutFilled = $('cutEdits').value;      // 记下"这是机器填的"，人改过之后就不再等于它
    // 9 段的单不能只露 4 行（否则用户以为只切了 4 段）
    const nLines = $('cutEdits').value.trim().split('\n').filter(Boolean).length;
    $('cutEdits').rows = Math.max(3, Math.min(15, nLines + 1));
    try {
      localStorage.setItem('lanes.cut', JSON.stringify({ cutSrc: src, cutEdits: $('cutEdits').value }));
    } catch (e) {}
    renderCutPlan(d);
    msg.className = 'msg ok';
    msg.textContent = (d.summary || '') + ' · 已填单，未提交';
  } catch (e) {
    msg.className = 'msg err';
    msg.textContent = '读源片失败：' + e.message;
  } finally {
    btn.disabled = false;
  }
}

// ── 提交：批量拆片（一行一条参考片）──────────────────
async function submitReverseBatch() {
  const msg = $('revMsg');
  const btn = $('revBatchBtn');
  if (!LB) { msg.className = 'msg err'; msg.textContent = '批量脚本没加载（lanes_batch.js），请强刷页面'; return; }
  const srcs = LB.splitSrcBatch($('srcPath').value);
  // 去重前条数：同一片拆两次没意义，重复路径会合并，但回执要说清合并了几条
  const want = LB.countSrcEntries($('srcPath').value);
  if (!srcs.length) { msg.className = 'msg err'; msg.textContent = '先填参考片路径（一行一条）'; return; }
  const bad = srcs.filter(p => !isVideoPath(p));
  if (bad.length) {
    // 整批拒绝：避免"前两条进队列、第三条才报错"这种半截状态
    msg.className = 'msg err';
    msg.textContent = '有 ' + bad.length + ' 条不像视频文件：' + bad.slice(0, 2).join(' / ')
      + (bad.length > 2 ? ' …' : '');
    return;
  }
  btn.disabled = true;
  const results = [];
  for (let i = 0; i < srcs.length; i++) {
    msg.className = 'msg';
    msg.textContent = `提交中… ${i + 1}/${srcs.length}`;
    try {
      const d = await postRun(reversePayload(srcs[i], false));
      results.push({ id: d.id, status: d.status, queue_pos: d.queue_pos });
    } catch (e) {
      results.push({ error: e.message });
    }
  }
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
  msg.textContent = LB.summarizeBatch(results, { total: want });
  if (want > srcs.length) {
    msg.textContent += '；重复路径已合并 ' + (want - srcs.length) + ' 条';
  }
  try { localStorage.setItem('lanes.rev', JSON.stringify({ srcPath: srcs.join('\n') })); } catch (e) {}
  // 登记成本批（P9）：片名当行标题，重提时用同一份 payload
  startBatch('reverse', results, srcs.map(s => reversePayload(s)),
    srcs.map(s => (LP ? LP.headOf(s.replace(/\\/g, '/').split('/').pop(), 24) : s)));
  const first = results.find(r => r.id);
  if (first) {
    S.jid = first.id; S.submitted = first.id; S.lane = 'reverse';
    showProgress(true); poll();
  }
  setTimeout(loadJobs, 900);
  btn.disabled = false;
}

// ── 只读读一遍（P33）：转录 / 句级时间轴 / 静音段 / 建议切点 / 命令预览 ──────
// 和「开始拆解」是两条路：这条不建任务、不进 pipeline、不碰源目录，
// 只把源片读一遍，把 read.json 写到 out_dir。页面上每一行都能回溯到 read.json 的同名字段。
let REVREAD = null;

async function revReadEngine() {
  const el = $('revReadEngine');
  if (!el) return;
  try {
    const r = await fetch(API + '/api/lanes/reverse/read');
    const d = await r.json();
    el.textContent = d.text || '';
    el.style.color = d.ok ? '#8b98ab' : '#e0a63a';
    if (!d.ok && $('revReadBtn')) $('revReadBtn').title = d.text || '';
  } catch (e) {
    el.textContent = '引擎没查成：' + e.message;
    el.style.color = '#e06c75';
  }
}

async function revReadRun() {
  const msg = $('revReadMsg');
  const btn = $('revReadBtn');
  const src = (($('srcPath') || {}).value || '').trim().replace(/^"|"$/g, '').split(/[\r\n；;]/)[0].trim();
  if (!src) { msg.className = 'msg err'; msg.textContent = '先在上面填参考片路径'; return; }
  if (!isVideoPath(src)) { msg.className = 'msg err'; msg.textContent = '看着不像视频文件（要 .mp4 / .mov / .mkv …）'; return; }
  const outDir = (($('revReadDir') || {}).value || '').trim().replace(/^"|"$/g, '');
  const model = (($('revReadModel') || {}).value || 'small');
  btn.disabled = true;
  const t0 = Date.now();
  const tick = setInterval(() => {
    msg.className = 'msg';
    msg.textContent = '读片中… ' + Math.round((Date.now() - t0) / 1000) + 's'
      + '（转录在 CPU 上跑，small 约 1.2× 实时，别关页面）';
  }, 1000);
  msg.className = 'msg'; msg.textContent = '读片中…';
  try {
    const r = await fetch(API + '/api/lanes/reverse/read', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ src, out_dir: outDir, model }),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok || d.error || d.ok === false) throw new Error(d.error || d.note || ('HTTP ' + r.status));
    REVREAD = d;
    revReadRender(d);
    msg.className = 'msg ok';
    msg.textContent = `读完：${d.stats.sentences} 句 / ${d.stats.suggested_cuts} 条切点建议 / ${(d.elapsed_ms / 1000).toFixed(0)}s`;
    try { localStorage.setItem('lanes.revread', JSON.stringify({ out_dir: d.out_dir, src })); } catch (e) {}
  } catch (e) {
    msg.className = 'msg err';
    msg.textContent = '没读成：' + e.message;
  } finally {
    clearInterval(tick);
    btn.disabled = false;
  }
}

function revReadRender(d) {
  const box = $('revReadOut');
  if (!box) return;
  const st = d.stats || {};
  const eng = d.engine || {};
  // 引擎那行的括号在模板里拼太容易错位（少一个 } 就整页不渲染），先算成字符串
  const engLine = () => (eng.ok
    ? '（' + (Number(eng.elapsed_ms || 0) / 1000).toFixed(0) + 's）'
    : '，没引擎');
  const zw = d.zero_write || {};
  const dur = Number(st.dur) || 1;
  const pct = (x) => Math.max(0, Math.min(100, 100 * Number(x || 0) / dur));
  const segs = d.sentences || [];
  const sils = (d.silences || []).filter(s => !s.edge);
  const sug = d.suggestions || [];
  const warnings = (d.warns || []).map(w => `<div style="color:#e0a63a">⚠ ${esc(w)}</div>`).join('');

  const segRows = segs.map(s => `<tr>
    <td style="color:var(--fg3);width:26px;padding:2px 4px 2px 0">${s.i + 1}</td>
    <td style="color:#8b98ab;width:88px;font-variant-numeric:tabular-nums;padding:2px 4px">${Number(s.start).toFixed(2)}–${Number(s.end).toFixed(2)}</td>
    <td style="padding:2px 4px">${esc(s.text)}</td>
    <td style="color:var(--fg3);width:40px;text-align:right;padding:2px 4px">${s.chars} 字</td>
    <td style="color:#7cc4ff;width:44px;text-align:right;padding:2px 4px">${Number(s.cps).toFixed(1)}</td>
    <td style="width:52px;text-align:right;padding:2px 0 2px 4px;color:${s.gap_after == null ? 'var(--fg3)' : '#e0a63a'}">${s.gap_after == null ? '—' : Number(s.gap_after).toFixed(2) + 's'}</td>
  </tr>`).join('');

  const sugRows = sug.map(s => `<tr>
    <td style="width:56px;color:#7cc4ff;font-variant-numeric:tabular-nums;padding:3px 4px 3px 0">${Number(s.t).toFixed(2)}s</td>
    <td style="width:96px;padding:3px 4px;color:${s.conf === 'high' ? '#5fd39a' : '#e0a63a'}">${esc(s.kind)}${s.conf === 'high' ? '' : '<span style="font-size:10px"> · 可能切在句中</span>'}</td>
    <td style="padding:3px 4px;color:#c9d4e3">${esc(s.before || '')}${(s.before || s.after) ? '<span style="color:var(--fg3)"> ⟂ </span>' : '<span style="color:var(--fg3)">（没有转录，看不出两边是什么话）</span>'}${esc(s.after || '')}</td>
    <td style="padding:3px 4px;color:var(--fg3);font-size:11px">${esc(s.why)}${s.scene_cut != null ? `<span style="color:#9fd0ff">；这里也是镜头切换点</span>` : ''}</td>
    <td style="width:60px;text-align:right;padding:3px 0 3px 4px"><button class="ghost" type="button" data-cmd="${esc(s.cmd)}" style="padding:1px 6px;font-size:11px">复制</button></td>
  </tr>`).join('');

  const silChips = sils.length
    ? sils.map(s => `<span style="display:inline-block;margin:0 6px 4px 0;padding:1px 7px;border-radius:999px;
        background:#18202b;color:#9fb0c6;font-size:11px;font-variant-numeric:tabular-nums">${Number(s.start).toFixed(2)}–${Number(s.end).toFixed(2)} · ${Number(s.dur).toFixed(2)}s</span>`).join('')
    : '<span class="hint">一个留白都没检出（阈值 -32dB / 0.30s）</span>';

  const isTr = !!st.transcribed;
  const headLine = isTr
    ? `🔎 读完了 · ${fmtT(st.dur)} / ${st.sentences} 句 / ${st.chars} 字 / `
      + (st.cps == null ? '语速没量出来' : `说话 ${st.cps} 字/秒、含停顿 ${st.cps_overall} 字/秒`)
      + ` / ${sug.length} 条切点建议`
    : `🔎 只读出静音段（没有转录）· ${fmtT(st.dur)} / ${sug.length} 条切点建议 · 句子和语速都留空`;
  const bandLine = isTr
    ? `三段账：净说话 ${st.speech_sec}s（绿）+ 留白 ${st.silence_sec}s（黄，占 ${st.silence_pct}%）+ 其他 ${st.other_sec}s（灰）= ${st.dur}s`
      + `<span style="color:#5f6b7a">（句中换气 ${st.silence_in_speech_sec}s 已从说话里扣掉，否则两块会重复计）</span>`
    : `只有留白 ${st.silence_sec}s（占 ${st.silence_pct}%）是量出来的；剩下 ${st.other_sec}s 没转录，`
      + `<span style="color:#e0a63a">不知道是说话还是噪声底，别把它当「没声音」</span>`;

  const accLine = d.accuracy ? `<div class="hint" style="color:${d.accuracy.ok ? '#5fd39a' : '#e0a63a'}">
      和已知台词对账：${d.accuracy.truth_chars} 字 → 认出 ${d.accuracy.hit_chars} 字，字符相似度 ${(d.accuracy.match_ratio * 100).toFixed(1)}%（≥85% 才算过）</div>` : '';

  const readPath = String(d.out_dir || '') + '\\read.json';

  box.hidden = false;
  box.innerHTML = `<div style="padding:10px 12px;border:1px solid #3f6ea8;border-radius:10px;
      background:rgba(89,167,255,.06);font-size:12px;line-height:1.7">
    <div style="color:#9fd0ff;font-weight:600">${headLine}</div>
    <div class="hint" style="color:${eng.ok ? '#8b98ab' : '#e0a63a'}">
      转录：${esc(eng.backend || 'none')}${eng.model ? ' · ' + esc(eng.model) : ''}${engLine()}
      ${eng.ok ? '' : ' — ' + esc(eng.note || '')}
    </div>
    <div style="display:flex;height:8px;margin:7px 0 4px;border-radius:4px;overflow:hidden;background:#12171f">
      <i style="width:${pct(st.speech_sec)}%;background:#3f8f6a"></i>
      <i style="width:${pct(st.silence_sec)}%;background:#8a6a2f"></i>
      <i style="width:${pct(st.other_sec)}%;background:${isTr ? '#2a3442' : '#3a3238'}"></i>
    </div>
    <div class="hint" style="font-variant-numeric:tabular-nums">${bandLine}</div>
    ${accLine}
    ${warnings ? `<div style="margin-top:5px">${warnings}</div>` : ''}
    <div style="margin-top:8px;display:flex;gap:10px;align-items:center;flex-wrap:wrap">
      <b style="color:#e8eef7;font-size:12px">源目录零写入</b>
      <span style="color:${zw.ok ? '#5fd39a' : '#e06c75'}">
        ${zw.ok ? '✓ 前后一致' : '✗ 指纹变了'} ·
        ${zw.count} 个文件 · before ${esc(String(zw.before || '').slice(0, 10))}… = after ${esc(String(zw.after || '').slice(0, 10))}…
      </span>
      <span class="hint">产物：${esc(readPath)}</span>
    </div>

    <details open style="margin-top:8px">
      <summary style="cursor:pointer;color:#9fd0ff">句级时间轴（${segs.length} 句）</summary>
      <table style="width:100%;border-collapse:collapse;margin-top:4px;font-size:12px">
        <tr style="color:var(--fg3)"><th style="text-align:left;font-weight:400;padding:0 4px 2px 0">#</th>
          <th style="text-align:left;font-weight:400;padding:0 4px 2px">起–止</th>
          <th style="text-align:left;font-weight:400;padding:0 4px 2px">转出来的话</th>
          <th style="text-align:right;font-weight:400;padding:0 4px 2px">字</th>
          <th style="text-align:right;font-weight:400;padding:0 4px 2px">字/秒</th>
          <th style="text-align:right;font-weight:400;padding:0 0 2px 4px">后停顿</th></tr>
        ${segRows || '<tr><td colspan="6" class="hint" style="padding:4px">没有句子：这条没音轨，或者没装转录引擎</td></tr>'}
      </table>
    </details>

    <details style="margin-top:6px">
      <summary style="cursor:pointer;color:#9fd0ff">静音段（${sils.length} 段，已排除片头片尾）</summary>
      <div style="margin-top:5px">${silChips}</div>
    </details>

    <div style="margin-top:9px;color:#9fd0ff">建议切点（${sug.length} 条）
      <span class="hint">${esc((d.suggest_meta || {}).note || '')}</span></div>
    <table style="width:100%;border-collapse:collapse;margin-top:3px;font-size:12px">
      <tr style="color:var(--fg3)"><th style="text-align:left;font-weight:400;padding:0 4px 2px 0">时间</th>
        <th style="text-align:left;font-weight:400;padding:0 4px 2px">类型</th>
        <th style="text-align:left;font-weight:400;padding:0 4px 2px">切在谁和谁之间</th>
        <th style="text-align:left;font-weight:400;padding:0 4px 2px">凭什么</th>
        <th></th></tr>
      ${sugRows || '<tr><td colspan="5" class="hint" style="padding:4px">没有建议切点：这条几乎不留白</td></tr>'}
    </table>

    <div style="margin-top:10px;padding-top:8px;border-top:1px dashed #24303f">
      <div style="color:#9fd0ff">说说你想怎么剪 → 只出命令预览
        <span class="hint">一条都不执行、一个文件都不写</span></div>
      <div style="display:flex;gap:8px;margin-top:5px;flex-wrap:wrap">
        <input type="text" id="revAsk" placeholder="从第 3 句开始 / 在 12.5 秒切一刀 / 去掉静音 / 每 8 秒切一段"
               style="flex:1 1 320px;padding:4px 8px;border-radius:6px;border:1px solid #2a3442;background:#12171f;color:#dfe4ec;font:inherit">
        <button class="ghost" id="revAskBtn" type="button">预览命令</button>
      </div>
      <div id="revAskOut" style="margin-top:6px"></div>
    </div>
  </div>`;

  const askBtn = $('revAskBtn');
  if (askBtn) askBtn.addEventListener('click', revPreview);
  const askIn = $('revAsk');
  if (askIn) askIn.addEventListener('keydown', (e) => { if (e.key === 'Enter') revPreview(); });
  box.querySelectorAll('button[data-cmd]').forEach(b => {
    b.addEventListener('click', () => {
      const cmd = b.getAttribute('data-cmd') || '';
      const done = () => { const o = b.textContent; b.textContent = '已复制'; setTimeout(() => { b.textContent = o; }, 1200); };
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(cmd).then(done, () => { laneMsg('复制失败，命令：' + cmd, false); });
      } else { laneMsg('这个浏览器不给剪贴板权限，命令：' + cmd, false); }
    });
  });
}

async function revPreview() {
  const out = $('revAskOut');
  const ask = (($('revAsk') || {}).value || '').trim();
  if (!out) return;
  if (!ask) { out.innerHTML = '<div class="hint" style="color:#e0a63a">先说要怎么剪</div>'; return; }
  if (!REVREAD) { out.innerHTML = '<div class="hint" style="color:#e0a63a">先点「读一遍」，预览要拿时间轴当依据</div>'; return; }
  out.innerHTML = '<div class="hint">翻译中…</div>';
  try {
    const r = await fetch(API + '/api/lanes/reverse/preview', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ask, doc: REVREAD }),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok || d.error) throw new Error(d.error || ('HTTP ' + r.status));
    if (!d.ok) {
      out.innerHTML = `<div style="color:#e0a63a">没听懂：${esc(d.note || '')}</div>
        ${(d.understood || []).length ? `<div class="hint">已经认出来的部分：${esc(d.understood.join('；'))}</div>` : ''}`;
      return;
    }
    const rows = (d.commands || []).map(c => `<tr>
        <td style="padding:2px 6px 2px 0;color:#c9d4e3;width:38%">${esc(c.label)}</td>
        <td style="padding:2px 6px;color:#8b98ab;font-family:ui-monospace,Consolas,monospace;font-size:11px;word-break:break-all">${esc(c.cmd)}</td>
        <td style="padding:2px 0 2px 6px;color:var(--fg3);font-size:11px;width:26%">${esc(c.why || '')}</td>
      </tr>`).join('');
    out.innerHTML = `<table style="width:100%;border-collapse:collapse;font-size:12px">${rows}</table>
      <div class="hint" style="color:#5fd39a">${esc(d.note || '')}</div>
      ${(d.understood || []).length ? `<div class="hint">依据：${esc(d.understood.join('；'))}</div>` : ''}`;
  } catch (e) {
    out.innerHTML = `<div style="color:#e06c75">预览失败：${esc(e.message)}</div>`;
  }
}

// ── 批次面板（P9 单批 → P10 多批跟单）──────────────
// 一次提交 N 条以后，列表里这 N 条是散在几十条历史任务中间的：想看清"这批还剩几条、
// 挂的是哪条、能不能只停这批"，只能靠面板。P10 再往前一步：连开几批时，每一批都能
// 在顶部的小标签里点到，各批状态互不覆盖（store 里最多留 5 批，见 lanes_panel.js）。

function store() {
  if (!S.sp) S.sp = LP ? LP.emptyStore() : { v: 2, active: '', list: [] };
  return S.sp;
}

function curBatch() {
  return LP ? LP.currentBatch(store()) : null;
}

function payloadOf(key) {
  return S.payloads[key] || {};
}

function batchMsg(text, good) {
  const el = $('bPanelMsg');
  if (!el) return;
  el.className = 'msg' + (good === true ? ' ok' : good === false ? ' err' : '');
  el.textContent = text || '';
}

function persistBatch() {
  if (!LP) return;
  try {
    const raw = LP.serializeStore(store());
    if (!raw) localStorage.removeItem(LP.STORE_KEY);
    else localStorage.setItem(LP.STORE_KEY, JSON.stringify(raw));
  } catch (e) {}          // 配额满 / 隐私模式：面板这一轮还能用，只是刷新后没了
}

// 开批时间用**本地时间**：toISOString 是 UTC，面板会写「00:44 开批」而墙上钟是 08:44
// （2026-12-21 实测：任务列表的 started_at 是本地时间，两边对不上）
function nowLocal() {
  const d = new Date();
  const p = (n) => (n < 10 ? '0' : '') + n;
  return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate())
    + ' ' + p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
}

// 开批：heads 与 results 同下标（提交失败的条目没有 id，进不了面板，回执里已经报了）
function startBatch(lane, results, payloads, heads) {
  if (!LP) return;
  const items = [];
  const pay = {};
  results.forEach((r, i) => {
    if (!r || !r.id) return;
    items.push({ id: r.id, head: heads[i] || '', status: r.status || 'queued', error: r.error || '' });
    if (payloads && payloads[i]) pay[r.id] = payloads[i];
  });
  const b = LP.makeBatch({
    lane: lane,
    at: nowLocal(),
    items: items,
  });
  if (!b) return;
  S.sp = LP.addBatch(store(), b);
  S.payloads[b.key] = pay;
  persistBatch();
  renderBatch();
  batchMsg('本批 ' + b.items.length + ' 条已登记，下面逐条跟状态', true);
  refreshBatches();
}

// 状态点：服务端六种状态 → 列表同款 chip（missing 单独一档，别混进"已取消"）
function batchChip(st) {
  const map = {
    done: ['done', '完成'], running: ['running', '运行中'], queued: ['queued', '排队'],
    error: ['failed', '失败'], cancelled: ['cancelled', '已取消'], missing: ['cancelled', '不在列表'],
  };
  const v = map[st] || ['cancelled', st || '未知'];
  return `<span class="chip ${esc(v[0])}"><span class="dot"></span>${esc(v[1])}</span>`;
}

function batchRowTail(it, lane) {
  const row = (S.rowsByLane[lane] || {})[it.id] || {};
  const st = LP.statusOf(it);
  if (st === 'queued') {
    const pos = Number(row.queue_pos) || 0;
    const ahead = (row.queue_ahead != null && row.queue_ahead !== '')
      ? Number(row.queue_ahead)
      : Math.max(0, pos - 1);
    const cap = Number((S.caps || {})[lane]) || 2;
    const typ = S.typByLane[lane];
    const eta = (LB && typ) ? LB.estimateWaitSeconds(ahead, cap, typ) : null;
    return (pos ? '队列第 ' + pos + ' 位' : '排队') + (eta ? ' · 约 ' + eta + 's 后开始' : '');
  }
  if (st === 'running') {
    const e = LP.elapsedSec(row.started_at, '', Date.now());
    return e == null ? '运行中' : '已跑 ' + e + 's';
  }
  if (st === 'done') {
    const e = LP.elapsedSec(row.started_at, row.finished_at);
    return e == null ? '完成' : '耗时 ' + e + 's';
  }
  if (st === 'error') {
    // P130：三个来源依次退让——单数 error（服务端已镜像最后一句）、复数 errors 的最后一条
    // （同一句话的原始出处）、老任务两样都没有才写"未回传"。列表行不该比详情页知道得少。
    const es = it.errors || row.errors || [];
    const last = Array.isArray(es) ? (es[es.length - 1] || '') : String(es || '');
    return it.error || row.error || last || '失败（原因未回传）';
  }
  if (st === 'cancelled') return '已取消';
  return '列表里已经没有这条';
}

// 顶部小标签：每批一格，点一下切过去；当前批高亮
function renderChips() {
  const box = $('bPanelChips');
  if (!box) return;
  const st = store();
  const cur = curBatch();
  box.innerHTML = st.list.map(b => {
    const ch = LP.chipOf(b);
    const on = cur && b.key === cur.key;
    return `<button type="button" class="bchip${on ? ' on' : ''}${ch.tone ? ' ' + ch.tone : ''}"
      data-key="${esc(b.key)}" title="点一下看这一批">${esc(ch.text)}</button>`;
  }).join('');
  box.querySelectorAll('.bchip').forEach(el => {
    el.addEventListener('click', () => {
      S.sp = LP.selectBatch(store(), el.dataset.key);
      batchMsg('', null);
      renderBatch();
    });
  });
}

function renderBatch() {
  const card = $('batchCard');
  if (!card) return;
  const st = store();
  if (!LP || !st.list.length) { card.hidden = true; return; }
  card.hidden = false;
  renderChips();
  const b = curBatch();
  if (!b) { card.hidden = true; return; }
  const c = LP.counts(b.items);
  card.classList.remove('ok', 'bad', 'warn');
  const tone = LP.toneOf(c);
  if (tone) card.classList.add(tone);
  $('bPanelTitle').textContent = b.lane === 'reverse' ? '📦 批次拆片' : '📦 批次口播';
  $('bPanelSum').textContent = LP.lineOf(c) + (b.at ? ' · ' + b.at.slice(11, 16) + ' 开批' : '')
    + (st.list.length > 1 ? ' · 共 ' + st.list.length + ' 批' : '')
    // P161：这一批出了片、但片子本身有毛病的那几条，也要在标题行里点出来。
    // 只写"出片 4 条"是报喜不报忧：4 条里可能有 2 条全片没声。
    + (function () {
      const n = b.items.filter(function (it) { return it && it.media_bad; }).length;
      return n ? (' · 其中 ' + n + ' 条体检没过') : '';
    })();
  $('bPanelBar').style.width = LP.progressPct(c) + '%';
  const nAct = LP.activeCount(c);
  $('bStopBtn').style.display = nAct ? '' : 'none';
  const pay = payloadOf(b.key);
  // P11：续跑走服务端的 restart，参数在 job.config 里，**不依赖内存 payload**，
  // 所以刷新过页面（payload 丢了）也照样能续跑。payload 只在续跑被拒时兜底整条重提。
  const nBad = LP.retryIds(b, () => true).length;
  $('bRetryBtn').style.display = nBad ? '' : 'none';
  $('bRetryBtn').disabled = !nBad;
  $('bRetryBtn').title = nBad
    ? '对没出片的 ' + nBad + ' 条复用原产出目录续跑：已完成的步骤跳过，只从挂掉/停掉那步往下跑'
      + (Object.keys(pay).length ? '' : '（刷新过页面也支持；续跑被拒时会退回整条重提）')
    : '没有没出片的条目';
  $('bCloseBtn').title = '只把这批从面板移除，任务不受影响' + (st.list.length > 1 ? '（还剩 ' + (st.list.length - 1) + ' 批）' : '');
  const box = $('bPanelRows');
  box.innerHTML = b.items.map((it, i) => {
    const st2 = LP.statusOf(it);
    const tail = batchRowTail(it, b.lane);
    return `<div class="brow" data-jid="${esc(it.id)}" data-st="${esc(st2)}" title="${esc(it.head || '')}">
        <span class="bn">${i + 1}</span>
        ${batchChip(st2)}
        <span class="bh">${esc(it.head || '（无标题）')}</span>
        <span class="bid">${esc(it.id)}</span>
        <span class="bx${st2 === 'error' ? ' bad' : ''}">${esc(tail)}</span>
        ${it.media_bad ? `<span class="bx bad" title="${esc(it.media_note || '')}">体检没过</span>` : ''}
      </div>`;
  }).join('');
  box.querySelectorAll('.brow').forEach(el => {
    el.addEventListener('click', () => {
      if (el.dataset.st === 'missing') return;      // 任务没了，点开只会 404
      // P131：失败行点开就直接滚到"这条片子的问题"那一块。以前点了只是打开详情、
      // 停在最上面，看到"缺 edit.json"还得自己往下翻半屏。
      const p = Promise.resolve(openDetail(el.dataset.jid));
      if (el.dataset.st === 'error') p.then(() => scrollToWhenReady(probFinder)).catch(() => { });
    });
  });
}

// 从服务端拉状态：**按支路各拉一次**（面板里可能同时有口播批和拆片批），
// 再按每批自己的支路并回去。一批 4 条也只花 1 个请求，不是每条一次 /api/job。
async function refreshBatches() {
  if (!LP) return;
  const lanes = LP.lanesOf(store());
  if (!lanes.length) return;
  const rowsByLane = {};
  for (const lane of lanes) {
    try {
      const d = await jget('/api/lanes/jobs?lane=' + encodeURIComponent(lane));
      rowsByLane[lane] = d.items || [];
      if (LB) S.typByLane[lane] = LB.typicalDoneSeconds(rowsByLane[lane], 10);
      S.rowsByLane[lane] = LP.indexRows(rowsByLane[lane]);
    } catch (e) {
      batchMsg('状态刷新失败：' + e.message, false);
      return;
    }
  }
  // 注意：这里必须**重新读一次 store()**，不能用 await 之前抓的快照。
  // 用户在这几百毫秒里点了另一个批次标签时，用旧快照写回会把选中项顶回去
  // （2026-12-21 实测：点第一批的标签，2s 后自己跳回第二批）。
  const st = store();
  const cur0 = curBatch();
  const before = cur0 ? LP.lineOf(LP.counts(cur0.items)) : '';
  const beforeActive = cur0 ? LP.activeCount(LP.counts(cur0.items)) : 0;
  S.sp = LP.mergeStore(st, rowsByLane);
  const cur = curBatch();
  const after = cur ? LP.lineOf(LP.counts(cur.items)) : '';
  if (before !== after) persistBatch();     // 状态没变就不写 localStorage（每 2s 一次会白写）
  // 当前这批刚跑到全落定：把"已重提 4 条"这种过程文案换成本批结论。
  // 但被停掉的那批不覆盖：那条「已停止 N 条」比"本批结束"有用。
  if (cur && beforeActive > 0) {
    const c = LP.counts(cur.items);
    if (LP.activeCount(c) === 0 && c.done > 0 && !c.cancelled) {
      batchMsg(c.failed
        ? `本批跑完：出片 ${c.done} 条 / 失败 ${c.failed} 条`
        : `本批跑完：${c.done} 条全部出片`, !c.failed);
    } else if (LP.activeCount(c) === 0 && !c.done && c.failed) {
      // 全都没出片：区分「这一批本来就没成」和「刚续跑过还是没成」——
      // 两种都说"续跑后"是假话（2026-12-21 实测：新提交的失败批也这么写）
      const resumed = S.resume && S.resume.key === cur.key;
      if (resumed) S.resume = null;
      batchMsg((resumed ? `续跑后仍然没出片：${c.failed} 条` : `本批跑完：0 条出片 / ${c.failed} 条失败`)
        + '，原因见行尾', false);
    }
  }
  renderBatch();
  // 同一份响应顺手刷任务列表：别为同一批数据发两个请求
  if (rowsByLane[S.lane]) loadJobs(rowsByLane[S.lane]);
}

