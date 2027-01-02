/* lanes_03_cost.js — 支路工作台第 3/12 片（P192 从 lanes.js 单 IIFE 切出）
 *
 * 职责：成本格：档位、4K 估价、成本历史、钉版、填词
 * 原行号：L2290-L3459（lanes.js 13803 行，切前快照在 archive/2027-01-02_p192/）
 *
 * 为什么是平铺而不是命名空间：P192 拍板「继续全局平铺，靠 <script> 顺序」。
 * 本片里的 function / const / let 都在 script 顶层，跨片共享全局词法环境；
 * 因此：
 *   1) 本片必须排在 lanes.html 里第 3 个（前一片之后、后一片之前），顺序不能换；
 *   2) 片内不要再包 IIFE —— 包了就把后面的片挡在外面了；
 *   3) 片与片之间不要出现同名顶层声明（重复 const/let 会直接 SyntaxError）。
 * 判据：scripts/check_js_parts.py 校验「拼接等价 + 无重名 + HTML 顺序一致」。
 */
'use strict';

async function sfxTry(jid, el) {
  if (!jid) return;
  if (el && !el.dataset.orig) el.dataset.orig = String(el.textContent || '');
  const orig = el ? el.dataset.orig : '';
  const playing = !!(sfxTryAudio && !sfxTryAudio.paused && sfxTryJid === jid);
  let mode = 'sample';
  if (playing && sfxTryMode === 'sample') {
    mode = 'full';                      // 样带听着还行，想听整条
  } else if (playing && sfxTryMode === 'full') {
    sfxTryAudio.pause();                // 第三下：停
    sfxTryMode = '';
    if (el) { el.textContent = orig; el.title = '点一下切 3 秒试听；再点一下听整条音效轨；第三下停'; }
    return;
  }
  const q = mode === 'full' ? '?full=1' : '';
  if (el) el.textContent = mode === 'full' ? '♪ 取全轨…' : '♪ 取…';
  try {
    const r = await fetch('/api/job/' + encodeURIComponent(jid) + '/codev/sfx-sample' + q);
    const d = await r.json().catch(() => ({}));
    if (!r.ok || !d || !d.url) throw new Error((d && d.error) || ('HTTP ' + r.status));
    if (!sfxTryAudio) {
      sfxTryAudio = new Audio();
      sfxTryAudio.preload = 'auto';
    }
    sfxTryAudio.pause();
    sfxTryAudio.src = d.url;
    sfxTryJid = jid;
    sfxTryMode = mode;
    // 浏览器可能拦自动播放（用户这次是点击触发的，一般放行）；被拦也不算失败，
    // 位置和地址都已经在了，再点一次就能听。
    try { await sfxTryAudio.play(); } catch (e) { /* 静音策略 */ }
    const sec = Number(d.sec || 3);
    if (el) {
      el.textContent = mode === 'full' ? '♪ 全轨 ' + sec.toFixed(1) + 's'
                                       : '♪ ' + sec.toFixed(1) + 's';
      el.title = (d.note || '') + (mode === 'full' ? '' : '（再点一下听整条；第三下停）');
    }
    setTimeout(() => {
      if (el && sfxTryMode === mode && sfxTryJid === jid) {
        el.textContent = mode === 'full' ? '♪ 全轨 ' + sec.toFixed(1) + 's' : orig;
      }
    }, mode === 'full' ? Math.max(3000, sec * 1000 + 400) : 3200);
  } catch (e) {
    if (el) {
      el.textContent = '♪ 听不了';
      el.title = String((e && e.message) || e || '');
    }
    setTimeout(() => { if (el) { el.textContent = orig; } }, 2600);
  }
}

// P126：跳到某个卡点。详情页那一行点秒数就调这里——听卡点不该靠拖进度条。
// 找到播放器、把时间打过去、滚到它、试着播；成片还没出（没有播放器）就什么都不做，
// 但要让调用处知道没跳成（返回 false），免得"点了没反应"看起来像页面坏了。
function seekCodev(t) {
  const v = $('codevPlayer');
  if (!v) return false;
  const at = Math.max(0, Number(t) || 0);
  try { v.currentTime = at; } catch (e) { /* 元数据还没到，下面再试一次 */ }
  try { v.scrollIntoView({ block: 'center', behavior: 'smooth' }); } catch (e) { /* 老浏览器 */ }
  try {
    const pr = v.play();
    if (pr && typeof pr.catch === 'function') pr.catch(function () { /* 自动播放被拦：位置已经对了 */ });
  } catch (e) { /* 同上 */ }
  return true;
}

// P135：钉住 prev 里这一版 / 解钉。`days` 给 0 就是解钉。
// 成功必须把详情页重刷一遍——不然点了"钉住"，页面上那句话还是"钉住这版 30 天"，
// 人会以为没点成、再点一下又变成解钉（P121 那条"异步按钮必须闭环"的同一课）。
async function pinPrev(jid, days) {
  const id = String(jid || S.jid || '');
  if (!id) return;
  const off = !(Number(days) > 0);
  try {
    const r = await fetch('/api/job/' + encodeURIComponent(id) + '/codev/prev-pin', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(off ? { off: true } : { days: Number(days) || 30 }),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok || !d || !d.ok) throw new Error((d && d.error) || ('HTTP ' + r.status));
    laneMsg(off ? '已解钉：这一份回到按上限裁'
                : '已钉住：到 ' + ((d.pin || {}).until || '') + ' 之前不会被清掉', true);
    // 无条件重刷这块详情：codev 详情打开时并不写 S.jid（它自己那套状态里
    // 没有这个键），原来那句 `S.jid === id` 在真机上恒假——接口 200、
    // pin.json 也落了，页面却一直写着「钉住这版 30 天」。
    openDetail(id);
  } catch (e) {
    laneMsg('钉没成：' + String((e && e.message) || e || ''), false);
  }
}

// P126：把"砍好的那句"填进剪辑表第 n 镜的主文字字段。
// 主字段按镜头类型定（标题镜是 title、数字镜是 label、引用镜是 text……），
// 只改这一个键、别的字段一个不碰；填完把最后一稿缓存也更新掉，
// 否则接着点「改这一稿」改的是填之前的旧表。
const CV_MAIN_FIELD = {
  title: 'title', kpi: 'label', bars: 'title', line: 'title',
  steps: 'title', quote: 'text',
};

function fillTrimFrom(btn) {
  const box = $('codevEdit');
  if (!box || !btn) return;
  // 句子就在按钮前面那个 span 里（textContent 已经是解码后的原文）
  const sp = btn.previousElementSibling;
  const shot = Number((sp && sp.getAttribute && sp.getAttribute('data-shot')) || 0);
  const text = sp ? String(sp.textContent || '') : '';
  if (!shot || !text) return;
  let d = null;
  try { d = JSON.parse(String(box.value || '').trim() || '{}'); } catch (e) { d = null; }
  const sh = d && d.shots && d.shots[shot - 1];
  if (!sh) {
    btn.disabled = true;
    btn.textContent = '表里没有这一镜';
    return;
  }
  const key = CV_MAIN_FIELD[sh.type] || 'title';
  const before = String((sh[key] === null || sh[key] === undefined) ? '' : sh[key]);
  sh[key] = text;
  box.value = JSON.stringify(d, null, 2);
  codevLastDoc = d;
  cvScaleHint();
  btn.disabled = true;
  btn.textContent = '已填';
  const msg = $('codevMsg');
  if (msg) {
    msg.className = 'msg ok';
    msg.textContent = '第 ' + shot + ' 镜的 ' + key + ' 已换成砍好的那句（'
      + before.length + ' 字 → ' + text.length + ' 字）。改完点开始渲。';
  }
}

// 导分轨（P123）：点了才跑。产物落在产出目录的 export/ 下（timeline.csv / timeline.json /
// 导入说明.md），三条音轨仍留在 audio/ 与 final/ 原地不复制——它们本来就在那儿，
// 复制一份只会让"哪个是最新的"变成一道新问题。
async function exportTracks(jid, btn) {
  if (!jid) return;
  const msg = $('expMsg');
  if (btn) btn.disabled = true;
  if (msg) msg.textContent = '正在导出…';
  try {
    const r = await fetch('/api/job/' + encodeURIComponent(jid) + '/codev/export', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: '{}',
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok || d.error) throw new Error(d.error || ('HTTP ' + r.status));
    const tr = Object.keys(d.tracks || {});
    if (msg) {
      msg.textContent = '已导出 ' + (d.files || []).length + ' 个文件到 export/（'
        + (tr.join(' / ') || '没有可用音轨') + '）· 不是剪映工程，怎么摆在 导入说明.md 里';
    }
  } catch (e) {
    if (msg) msg.textContent = '导出失败：' + e.message;
  } finally {
    if (btn) btn.disabled = false;
  }
}

// 「上次用了什么」（P124）：音效开关、音效套子、清晰度、音色、语速。
// 只记这五个"每次都得重选"的旋钮，不记主题与剪辑表——那是内容不是偏好，
// 记住内容会让人第二天一进来就看到别人的旧稿，比空着更坏。
const CV_PREF_KEY = 'lanes.codev.prefs';

function cvPrefsLoad() {
  let p = {};
  try { p = JSON.parse(localStorage.getItem(CV_PREF_KEY) || '{}') || {}; } catch (e) { p = {}; }
  const put = function (id, v) {
    const el = $(id);
    if (el && typeof v === 'string') el.value = v;
  };
  put('codevSfx', p.sfx);
  put('codevSfxKit', p.kit);
  put('codevScale', p.scale);
  // P126：按镜 4K 的那几个镜号也记住——同一套片子连着调几版，每次重填很烦。
  put('codevHiShots', p.hi);
  // P129：降噪开关也记住。默认 light：不记住的话每次提交都要重新选一遍，
  // 而绝大多数提交要的就是默认那档。
  put('codevDenoise', p.denoise);
  put('codevVoiceName', p.voice);
  put('codevVoiceRate', p.rate);
}

function cvPrefsSave() {
  const g = function (id) { const el = $(id); return el ? String(el.value) : ''; };
  try {
    localStorage.setItem(CV_PREF_KEY, JSON.stringify({
      sfx: g('codevSfx'), kit: g('codevSfxKit'), scale: g('codevScale'),
      hi: g('codevHiShots'),
      denoise: g('codevDenoise'),
      voice: g('codevVoiceName'), rate: g('codevVoiceRate'),
    }));
  } catch (e) { /* 隐私模式下 localStorage 会抛，安静跳过：记不住不该拦住渲染 */ }
}

// P126：4K 到底多等多久，直接写在选项里，别让人自己乘。
// 口径来自 P125 的 4K 对照实测（同一张 25 秒 8 镜表：1080 = 106.6 秒、
// 4K = 270.1 秒），也就是"4K 比 1080 多花 6.54 秒 / 每 1 秒片长"。
// 表还没贴、或表里没有 dur 时不给数——宁可只说"4×"，也不编一个假分钟。
const CV_4K_EXTRA_PER_SEC = 6.54;
const CV_4K_BASE_PER_SEC = 4.26;    // 1080 自己也不快：25 秒片要 106.6 秒
// P126：按镜 4K 的口径。单个镜"单独渲一遍 4K"的单价远高于整片渲——
// 整片 4K 是每 1 秒片长多花 6.54 秒，而单镜要自己起一次渲染器、时间轴又短、开销摊不开，
// 实测是每 1 秒片长 19.5 秒（120 帧 / 78 秒）。放大便宜：0.85 秒 / 每 1 秒片长。
// 这两个数是实测校准的，不是估的：18 秒片点名 1 镜，估 196.9 秒 vs 实测 194.8 秒。
const CV_4K_HI_PER_SEC = 19.50;
const CV_4K_UP_PER_SEC = 0.85;
const CV_HI_AUTO_SHARE = 0.30;

function cvTableSeconds() {
  const el = $('codevEdit');
  if (!el) return 0;
  let d = null;
  try { d = JSON.parse(String(el.value || '').trim() || '{}'); } catch (e) { return 0; }
  if (!d || !Array.isArray(d.shots)) return 0;
  let t = 0;
  d.shots.forEach(function (s) {
    const v = Number(s && s.dur);
    if (Number.isFinite(v) && v > 0) t += v;
  });
  return t;
}

function cvFmtMin(sec) {
  if (!(sec > 0)) return '';
  if (sec < 90) return Math.round(sec) + ' 秒';
  return (sec / 60).toFixed(1).replace(/\.0$/, '') + ' 分钟';
}

// 按镜 4K：哪些镜要真渲。空 = 不开；auto = 自动挑字多的；也可以填 "2,5,7" 或 "2-4"。
function cvHiSeconds() {
  const el = $('codevHiShots');
  const spec = el ? String(el.value || '').trim().toLowerCase() : '';
  const t = cvTableSeconds();
  if (!spec || !t) return 0;
  if (spec === 'auto' || spec === 'text' || spec === '1') return t * CV_HI_AUTO_SHARE;
  const box = $('codevEdit');
  let d = null;
  try { d = JSON.parse(String(box && box.value || '').trim() || '{}'); } catch (e) { return 0; }
  const shots = (d && Array.isArray(d.shots)) ? d.shots : [];
  if (!shots.length) return 0;
  const want = new Set();
  spec.replace(/，/g, ',').split(',').forEach(function (part) {
    part = part.trim();
    if (!part) return;
    const mm = part.match(/^(\d+)\s*-\s*(\d+)$/);
    if (mm) {
      let a = Number(mm[1]), b = Number(mm[2]);
      if (a > b) { const tmp = a; a = b; b = tmp; }
      for (let k = a; k <= b; k++) want.add(k);
      return;
    }
    const v = Number(part);
    if (Number.isFinite(v) && v >= 1) want.add(Math.round(v));
  });
  let s = 0;
  want.forEach(function (no) {
    const sh = shots[no - 1];
    const dur = Number(sh && sh.dur);
    if (Number.isFinite(dur) && dur > 0) s += dur;
  });
  return Math.min(t, s);
}

// P127：表读不出时长时，要说清"是哪一种读不出"。以前这里一律回落成
// 「4K ≈ 4× 渲染时间」——看着像"提示没跟着表更新"，其实表本身有问题。
// 回看时人要能分辨：是没填表、是 JSON 坏了、还是镜里没写 dur。
function cvTableWhy() {
  const el = $('codevEdit');
  if (!el) return 'empty';
  const raw = String(el.value || '').trim();
  if (!raw) return 'empty';
  let d = null;
  try { d = JSON.parse(raw); } catch (e) { return 'badjson'; }
  if (!d || !Array.isArray(d.shots)) return 'noshots';
  if (!d.shots.length) return 'noshots';
  let any = false;
  d.shots.forEach(function (s) {
    const v = Number(s && s.dur);
    if (Number.isFinite(v) && v > 0) any = true;
  });
  return any ? 'ok' : 'nodur';
}

// P128：这一档到底要起几次渲染会话（与 scripts/codev_hi.py 的 plan_runs 同一条规则：
// 相邻镜能合就合，浪费不超过这一趟跨度的 15% 才合）。前端给这个数，是因为
// "按镜 4K 不比整片 4K 快"的真正原因在会话数，不在帧数——点名的镜一分散，
// 每段都要重新起一次 node + Chrome、重新 layout 字体，那部分开销摊不开。
const CV_RUN_WASTE = 0.15;

function cvHiWantNos() {
  const el = $('codevHiShots');
  const spec = el ? String(el.value || '').trim().toLowerCase() : '';
  if (!spec || spec === 'auto' || spec === 'text' || spec === '1') return null;
  const box = $('codevEdit');
  let d = null;
  try { d = JSON.parse(String(box && box.value || '').trim() || '{}'); } catch (e) { return null; }
  const n = ((d && Array.isArray(d.shots)) ? d.shots : []).length;
  if (!n) return null;
  const want = new Set();
  spec.replace(/，/g, ',').split(',').forEach(function (part) {
    part = part.trim();
    if (!part) return;
    const mm = part.match(/^(\d+)\s*-\s*(\d+)$/);
    if (mm) {
      let a = Number(mm[1]), b = Number(mm[2]);
      if (a > b) { const x = a; a = b; b = x; }
      for (let k = a; k <= b; k++) if (k >= 1 && k <= n) want.add(k);
      return;
    }
    const v = Number(part);
    if (Number.isFinite(v) && v >= 1 && v <= n) want.add(Math.round(v));
  });
  return want.size ? Array.from(want).sort(function (x, y) { return x - y; }) : null;
}

function cvHiPlan() {
  const nos = cvHiWantNos();
  const out = { sec: 0, span: 0, runs: 0, waste: 0, spread: 0, want: nos || [] };
  if (!nos) return out;
  const box = $('codevEdit');
  let d = null;
  try { d = JSON.parse(String(box && box.value || '').trim() || '{}'); } catch (e) { return out; }
  const shots = (d && Array.isArray(d.shots)) ? d.shots : [];
  if (!shots.length) return out;
  // 每镜起点：有 t0 用 t0，没有就按前面各镜 dur 累加（和后端 shot_span 一样）
  const spans = [];
  let at = 0;
  shots.forEach(function (s) {
    const dur = Number(s && s.dur);
    const dd = (Number.isFinite(dur) && dur > 0) ? dur : 0;
    const t0 = Number(s && s.t0);
    const st = (Number.isFinite(t0) && t0 >= 0) ? t0 : at;
    spans.push([st, dd]);
    at = st + dd;
  });
  let cur = null;
  const runs = [];
  nos.forEach(function (no) {
    const sp = spans[no - 1] || [0, 0];
    if (!(sp[1] > 0)) return;
    if (!cur) { cur = { a: sp[0], b: sp[0] + sp[1], real: sp[1] }; return; }
    const b = Math.max(cur.b, sp[0] + sp[1]);
    const real = cur.real + sp[1];
    const span = b - cur.a;
    if ((span - real) / Math.max(0.001, span) <= CV_RUN_WASTE) {
      cur.b = b; cur.real = real;
    } else {
      runs.push(cur);
      cur = { a: sp[0], b: sp[0] + sp[1], real: sp[1] };
    }
  });
  if (cur) runs.push(cur);
  out.runs = runs.length;
  runs.forEach(function (r) { out.sec += r.real; out.span += (r.b - r.a); });
  out.waste = out.span > 0 ? (out.span - out.sec) / out.span : 0;
  // P128 修正：光看 waste 判不出"分散"。点名第 5、8 镜时每趟自己都零浪费，waste=0，
  // 但两趟之间隔着 10 秒没渲——中间照样白起一次渲染器。所以另算一个"摊得开不开"：
  // 从第一镜起点到最后一镜末端的整体跨度 ÷ 真渲时长。挨着的两段 ≈1.0，隔半部片子 ≥2。
  if (out.sec > 0 && runs.length) {
    let a0 = Infinity, b1 = 0;
    runs.forEach(function (r) { a0 = Math.min(a0, r.a); b1 = Math.max(b1, r.b); });
    out.spread = (b1 - a0) / out.sec;
  }
  return out;
}

function cvScaleHint() {
  // P153：先把上次用的档恢复出来，再刷提示——顺序反了就会先按默认档拉一次账。
  try { cvKeyRestore(); } catch (e) { /* 存不了/读不出都退回默认档 */ }
  // P130：体积/耗时那一行跟着清晰度与降噪一起变，所以顺手在这里刷一次。
  try { cvCostHint(); } catch (e) {}
  // P154：成本格下面那一行（「以后就按这一档」/「已固定」）也跟着刷新
  try { cvKeyPinBar(); } catch (e) {}
  const sel = $('codevScale');
  // P132：成本账搬到服务端了，五分钟内已拉过就不再拉——改表时会反复触发这里，
  // 不该变成一路发请求。
  // P133：以前只在 4K 档拉，理由是"1080 档那条提示根本不显示"。可现在 1080 档也
  // 会报"这一档上次出片多少秒 / 多少 MB"了，还按 4K 才拉就等于让那条提示永远空着
  // （账里明明有 1080 的实账）。能不能显示由 cvCostHint 自己判，这里只管拉。
  const _now = Date.now();
  if (!S.codevCostAt || (_now - S.codevCostAt) > 300000) {
    S.codevCostAt = _now;
    try { loadCodevCost(); } catch (e) { /* 拉不到就退回本机记忆 */ }
  }
  const lbl = $('codevScaleHint');
  const opt = sel && sel.querySelector ? sel.querySelector('option[value="2"]') : null;
  const t = cvTableSeconds();
  if (!opt) return 0;
  if (!t) {
    const why = cvTableWhy();
    const say = {
      empty: '表还是空的：填了表才报得出时长',
      badjson: '表不是合法 JSON：先修好表，这里才估得出时间',
      noshots: '表里没有 shots：判断不了时长',
      nodur: '镜里没写 dur：判断不了时长',
    }[why] || '判断不了时长';
    opt.textContent = '4K（时长未知）';
    if (lbl) lbl.textContent = say;
    return 0;
  }
  const hi = cvHiSeconds();
  if (hi > 0) {
    // 按镜 4K：1080 整段一遍 + 点名那几镜按 4K 单价 + 全片放大一遍
    const whole = t * CV_4K_BASE_PER_SEC + hi * CV_4K_HI_PER_SEC + t * CV_4K_UP_PER_SEC;
    const pl = cvHiPlan();
    let tail = '　·这一档省的是真渲帧数，短片不一定省时间';
    if (pl.runs >= 2 && pl.spread >= 1.3) {
      // 分散点名：每段各起一次渲染器，实测（同一张 40 秒 8 镜表）两段反而比整片慢 8.3%
      tail = '　·点名的镜分成 ' + pl.runs + ' 段、彼此隔得远：每段要单独起一次渲染器，'
        + '这种分散的填法常常比整片 4K 还慢，而且只有那 ' + hi.toFixed(1)
        + 's 是真 4K——要真 4K 就选"整片 4K"';
    } else if (pl.runs >= 2) {
      tail = '　·点名的镜分成 ' + pl.runs + ' 段（中间那段没点名，会白渲）：要起 '
        + pl.runs + ' 次渲染器，并不到一趟';
    } else if (pl.runs === 1 && pl.sec > 0 && pl.waste > 0) {
      tail = '　·点名的镜挨在一起：并成一趟渲（多渲 ' + Math.round(pl.waste * 100)
        + '% 的帧，换少起一次渲染器）';
    } else if (pl.runs === 1) {
      tail = '　·只起一趟渲染器，没浪费帧';
    }
    opt.textContent = '4K 按镜（约 ' + cvFmtMin(whole) + '）';
    if (lbl) {
      lbl.textContent = '1080 约 ' + cvFmtMin(t * CV_4K_BASE_PER_SEC)
        + ' · 4K 按镜约 ' + cvFmtMin(whole) + '（真渲 ' + hi.toFixed(1) + 's 的镜，其余放大）'
        + ' · 整片 4K 约 ' + cvFmtMin(t * CV_4K_BASE_PER_SEC + t * CV_4K_EXTRA_PER_SEC)
        + tail;
    }
    return t;
  }
  const extra = t * CV_4K_EXTRA_PER_SEC;
  const whole = t * CV_4K_BASE_PER_SEC + extra;
  opt.textContent = '4K（这条约多等 ' + cvFmtMin(extra) + '，一共 ' + cvFmtMin(whole) + '）';
  if (lbl) lbl.textContent = '1080 约 ' + cvFmtMin(t * CV_4K_BASE_PER_SEC) + ' · 4K 约 ' + cvFmtMin(whole);
  return t;
}

// P130：降噪两档的"体积 / 耗时"账。读数是 P129 同一张 3 镜 × 5.5 秒的表（16.5 秒片）
// 整片 4K 真渲两遍来的：off 6.487MB / 162.1 秒、light 3.037MB / 177.9 秒。
// 折算成"每分钟片长"再按 t 等比例推——这是外推，不是实测，所以文案里要写明口径。
const CV_DN = {
  off:   { mbps: 6.487 / 16.5, secps: 162.1 / 16.5 },
  light: { mbps: 3.037 / 16.5, secps: 177.9 / 16.5 },
};
// P131：这一档现在是"多少秒、多少 MB"，以及"比上次提交贵还是便宜"。
// 绝对数只是参考，改表的人真正要判断的是"这一版比上一版多花多少"——
// 同一张表改两镜，预估从 178 秒变 205 秒，那一眼就该看出来。
const CV_LAST_KEY = 'lanes.codev.lastCost';
function cvCostNow() {
  const sel = $('codevScale');
  if (!sel || String(sel.value) !== '2') return null;
  const t = cvTableSeconds();
  if (!t) return null;
  const dnSel = $('codevDenoise');
  const dn = (dnSel && dnSel.value === 'off') ? 'off' : 'light';
  const a = CV_DN[dn];
  return { dn: dn, sec: t * a.secps, mb: t * a.mbps, secs: t };
}
// P132：分桶键跟后端 codev.cost_bucket 一个口径——「清晰度 × 降噪」。
// 4K 关降噪和 4K 轻降噪是两条时间线，混在一起算"比上次多几秒"没有意义。
// P133：后端桶键又多了第三段「整片 / 试片」。表单这一格预估的永远是**整片**
// （试片由「渲 3 秒试片」那颗按钮提交，不走这张表），所以固定 `full`。
// 这一段必须加：不加的话服务端账里键是 `4K|light|full`，页面去查 `4K|light`
// 永远查不到，表现就是"明明有账却说没有上次"。
// P133 又撞出同一类病、方向相反：1080 档降噪根本不生效，后端 C6 记的是 `1080|na`，
// 页面却一直按表单那格算成 `1080|light`——于是账里明明有一条 1080 的实账，页面
// 永远认为是"别的档"，只能退回本机记忆。所以 1080 一律写 `na`（与 `_dn_mode` 同口径）。
function cvCostKey() {
  const sel = $('codevScale');
  const big = sel && String(sel.value) === '2';
  const dnSel = $('codevDenoise');
  const dn = !big ? 'na' : ((dnSel && dnSel.value === 'off') ? 'off' : 'light');
  return (big ? '4K' : '1080') + '|' + dn + '|full';
}

// P132：成本账落服务端（logs/codev-cost.json，每桶留最近十次）。
// 先读服务端、读不到才退回 localStorage——换浏览器、换机器不该重新"没有上次"。
function cvLastCost() {
  const key = cvCostKey();
  const cs = S.codevCost || {};
  const srv = cs.last && cs.last[key];
  if (srv && (isFinite(Number(srv.sec)) || isFinite(Number((srv.newest || {}).sec)))) {
    // P133：桶键里的档位要一起带出来。服务端那条记录本身只存 sec/mb/at/job，
    // 而 cvCostDelta 拿 `last.dn` 判"上次是不是同一档降噪"——P132 这里漏了，
    // 服务端一有账就会走进"上次提交是另一档降噪，没法直接比"，看上去像永远比不上。
    // 档位本来就在键里（`4K|light|full`），拆出来即可，不用改账本格式。
    //
    // P134：`sec` 现在是**同桶近 5 条的中位数**，`newest` 才是真的最后一条。
    // 两件事用途不同：「比上次提交」（delta）要对最后一条，问"这一档一般多少"
    // 要对中位数。所以这里把两者都带出去，让调用方自己挑——
    // 只留一个的话，要么比出来的差是假的，要么"一般多少"被一条探针带偏。
    const _kp = String(key).split('|');
    const _nw = srv.newest || {};
    const _hasNw = isFinite(Number(_nw.sec));
    return { sec: Number(_hasNw ? _nw.sec : srv.sec),
             mb: Number((_hasNw ? _nw.mb : srv.mb) || 0),
             at: String((_hasNw ? _nw.at : srv.at) || ''),
             dn: _kp[1] || '', kind: _kp[2] || '',
             med: isFinite(Number(srv.sec)) ? Number(srv.sec) : null,
             med_mb: isFinite(Number(srv.mb)) ? Number(srv.mb) : null,
             n: Number(srv.n || 1), rows: Number(srv.rows || srv.n || 1),
             src: 'server' };
  }
  try {
    const o = JSON.parse(localStorage.getItem(CV_LAST_KEY) || 'null');
    if (!o || !isFinite(Number(o.sec))) return null;
    // 本机记忆只有"上一次提交"这一条，不分桶也不该丢：档位对不对得上交给 cvCostDelta 说
    // （"上次是另一档降噪，没法直接比"），比在这里悄悄当没有上次要诚实。
    return Object.assign({ src: 'local', n: 1 }, o);
  } catch (e) { return null; }
}

// P139：中位数取"最近 5 条"还是"最近 3 天"，是两件不同的事。
// 老条目不清的话，一年前那条 25 秒也在这 5 条里；而换成"近 3 天"才回答得了
// "我最近这一档一般多少"。选哪个由人定，记在本机（换浏览器就回到默认 n5）。
const CV_COST_WIN_KEY = 'lanes.codev.costwin';
const CV_COST_WINS = [['n5', '近 5 条'], ['n10', '近 10 条'], ['d3', '近 3 天']];
function cvCostWin() {
  let w = 'n5';
  try { w = String(localStorage.getItem(CV_COST_WIN_KEY) || 'n5'); } catch (e) { w = 'n5'; }
  return CV_COST_WINS.some((x) => x[0] === w) ? w : 'n5';
}
function cvCostWinSet(w) {
  try { localStorage.setItem(CV_COST_WIN_KEY, String(w || 'n5')); } catch (e) { /* 存不了不影响这一次 */ }
  loadCodevCost();
}
function cvCostWinBar() {
  const box = $('codevCostHint');
  if (!box || !box.parentNode) return;
  let bar = $('codevCostWinBar');
  if (!bar) {
    bar = document.createElement('div');
    bar.id = 'codevCostWinBar';
    bar.style.cssText = 'margin-top:4px;font-size:12px;color:var(--fg3);line-height:1.6';
    box.parentNode.insertBefore(bar, box.nextSibling);
  }
  const cur = cvCostWin();
  bar.innerHTML = '「这一档一般」取哪一段：'
    + CV_COST_WINS.map(function (x) {
      const on = x[0] === cur;
      return '<a href="javascript:void(0)" data-cvwin="' + x[0] + '"'
        + ' style="margin-left:6px;' + (on ? 'color:var(--fg);font-weight:600'
          : 'color:var(--fg3)') + '">' + x[1] + '</a>';
    }).join('')
    + '<span style="margin-left:8px;color:var(--fg3)">'
    + (cur === 'd3' ? '三天里一条都没有时，退回最近那一条并说明' : '桶里最多留 10 条')
    + '</span>';
  bar.querySelectorAll('[data-cvwin]').forEach(function (a) {
    a.onclick = function () { cvCostWinSet(a.dataset.cvwin); };
  });
}

// P140：只算整片 / 只算试片。
// 同一个桶里会同时躺着 40 秒的整片和 1 秒的探针——P133 起第三段键已经把两者
// 分进不同的桶，但桶里仍可能各有一点。人问"我这条大概多少秒"时，混着试片的
// 中位数会明显偏小，而数字本身看着完全正常，没人会怀疑。口径交给页面选，
// 记在本机（换浏览器回到"都算"）。
const CV_COST_KIND_KEY = 'lanes.codev.costkind';
const CV_COST_KINDS = [['', '都算'], ['full', '只算整片'], ['try', '只算试片']];
function cvCostKind() {
  let k = '';
  try { k = String(localStorage.getItem(CV_COST_KIND_KEY) || ''); } catch (e) { k = ''; }
  return CV_COST_KINDS.some((x) => x[0] === k) ? k : '';
}
function cvCostKindSet(k, fromList) {
  try { localStorage.setItem(CV_COST_KIND_KEY, String(k || '')); } catch (e) { /* 存不了不影响这一次 */ }
  loadCodevCost();
  // P143：反向也是同一件事。成本格说「只算整片」，列表那头就该只列整片——
  // 否则上面列着 58 条整片、底下算着"整片 + 试片"的中位数，两个数看着都正常。
  // fromList 挡住"列表刚设、回头再设一次列表"的回环。
  const v = (k === 'full' || k === 'try') ? k : '';
  if (!fromList && String(S.cvKindFilter || '') !== v) {
    S.cvKindFilter = v;
    try { loadJobs(); } catch (e) { /* 列表还在载 */ }
    try { cvKindOnlyBar(); } catch (e) { /* 提示条不在就不画 */ }
  }
}
// 这一档有几种片子。切到"只算试片"发现空的时候，人得能看见"整片那头有 8 条"，
// 否则会以为账丢了。
function cvKindCounts() {
  const kn = (S.codevCost && S.codevCost.kind_n) || {};
  const key = (typeof cvCostKey === 'function') ? cvCostKey() : '';
  return kn[key] || null;
}
// P144：这个数只有几条垫着？中位数在样本很少时是没有意义的——一条也能算出一个
// 中位数，看着完全正常。这一句专门负责在样本太少时说出来。
function cvCostSampleWarn(nNow) {
  const n = Number(nNow) || 0;
  if (n <= 0) return '';
  if (n >= 3) return '';
  return '<span style="color:var(--warn)">（这个数只有 ' + n + ' 条垫着，别当准数）</span>';
}
// P145：说了"别当准数"，人接着问的就是"那要几条才够、还得跑多久"。
// 以前到这里就断了——只说不足，不说差多少、也不说补齐要多久，等于把账推回给人自己估。
// 这里按 3 条为门槛算缺口：一条片记一条账，所以"还差几条"就是"还差几片"；
// 再拿这一档已记着的片长中位数估一句"大约还要多久"（没有片长就不估，不猜）。
const CV_COST_ENOUGH = 3;
// P146：估出来的"大约还要 17 秒"是按这一档旧账的中位数算的。这一档上一次跑是三天前
// 还是十分钟前，这句话的可信度完全不同——把"最近一次是什么时候"贴在它后面，
// 人自己就能判断这个估法新不新。算不出相对时间（账里没时刻）就退成绝对时刻。
function cvCostAgoTxt(at) {
  const s = String(at || '').replace('T', ' ').trim();
  if (!s) return '';
  const t = Date.parse(s.replace(' ', 'T'));
  if (!isFinite(t)) return '，这一档最近一次是 ' + s.slice(5, 16);
  const diff = Date.now() - t;
  const m = Math.round(diff / 60000);
  let ago = '';
  if (m < 1) ago = '刚刚';
  else if (m < 60) ago = m + ' 分钟前';
  else if (m < 60 * 24) ago = Math.round(m / 60) + ' 小时前';
  else ago = Math.round(m / (60 * 24)) + ' 天前';
  return '，这一档最近一次是 ' + s.slice(5, 16) + '（' + ago + '）';
}
// P147：那句话里的时刻开始能点。人看完"这一档最近一次是 12-28 16:24（1 天前）"，
// 下一个问题一定是"那这几次各是多少秒、多大、什么分辨率"——这几个数一直在成本账里，
// 页面上却没有出口，只能自己去翻账文件。点时刻就地摊最近三条，不换页面。
function cvAgoRows(key) {
  const k = String(key == null ? '' : key);
  const buckets = (S.codevCost && S.codevCost.buckets) || {};
  const rows = Array.isArray(buckets[k]) ? buckets[k] : [];
  // 账是越旧在上；摊给人看要越新在上，和列表耗时那张表同一个方向。
  return rows.slice(-3).reverse();
}
// P148：摊开层里那条时刻也能点。人看到"12-28 16:24 · 17 秒 · 6.5 MB"，
// 下一个动作往往是"把那条片子翻出来看看"——账里本来就记着任务号，点一下就开详情。
// 片子被删了（账还在、目录没了）不能假装没点着：得回一句"账里有，片子没了"。
// P149：列表里翻不到那条片子时，账里其实还留着它的一整行（时刻 / 秒数 / 体积 / 任务号）。
// 片子被删了，"这行账"就是唯一还记着它的东西——人得能把它拿出来，而不是只被告知"没了"。
function cvAgoRowOf(job, at) {
  const j = String(job == null ? '' : job).trim();
  const a = String(at == null ? '' : at).replace('T', ' ').trim();
  if (!a && !j) return null;
  const buckets = (S.codevCost && S.codevCost.buckets) || {};
  const keys = Object.keys(buckets);
  for (let i = 0; i < keys.length; i++) {
    const arr = Array.isArray(buckets[keys[i]]) ? buckets[keys[i]] : [];
    for (let k = arr.length - 1; k >= 0; k--) {
      const r = arr[k] || {};
      const ra = String(r.at || '').replace('T', ' ').trim();
      const rj = String(r.job || '').trim();
      if (a && ra === a && (!j || rj.indexOf(j) === 0)) return { key: keys[i], row: r };
      if (!a && j && rj.indexOf(j) === 0) return { key: keys[i], row: r };
    }
  }
  return null;
}
function cvAgoJump(job, at) {
  const j = String(job == null ? '' : job).trim();
  const a = String(at == null ? '' : at).trim();
  const jobs = Array.isArray(S.jobs) ? S.jobs : [];
  let hit = null;
  if (j) {
    hit = jobs.filter(function (x) { return String((x && x.id) || '').indexOf(j) === 0; })[0] || null;
  }
  if (!hit && a) {
    hit = jobs.filter(function (x) {
      return String((x && x.started_at) || '').replace('T', ' ') === a;
    })[0] || null;
  }
  if (hit && hit.id && typeof openDetail === 'function') {
    Promise.resolve(openDetail(hit.id)).catch(function () { /* 详情自己会显示失败 */ });
    return String(hit.id);
  }
  const got = cvAgoRowOf(j, a);
  if (got) {
    const txt = JSON.stringify(got.row);
    jobNote('账里有这条（' + esc(j || a || '任务号没记') + '），可是列表里已经翻不到它了'
      + '——片子大概被删了，账还留着。', 'warn', [
      {
        label: '把这行账拷出来',
        run: function () {
          if (typeof copyText === 'function') {
            Promise.resolve(copyText(txt)).then(function () {
              jobNote('这行账已经拷到剪贴板了：' + txt, 'ok');
            }).catch(function () {
              jobNote('拷不出来，这行账原文是：' + txt, 'warn');
            });
          } else {
            jobNote('这行账原文（自己拷走）：' + txt, 'ok');
          }
        }
      },
      {
        // P150：拷一行 JSON 只是半个出口——拿着它还得到成本那一格去对是哪一档。
        // 补第二个出口：直接切到代码视频、把成本那格摊开，并说清这条账在哪一档。
        // P151：这一格是按画幅和整片/试片分档的，人可能刚换过档——摊开的不一定是这一档。
        // 摊错了还报"摊开了"，等于让人对着别人的账看半天，所以先比一下档位再说。
        label: '去账里看这一档',
        run: function () {
          const curKey = (typeof cvCostKey === 'function') ? String(cvCostKey() || '') : '';
          const same = !curKey || curKey === String(got.key);
          if (String(S.lane || '') !== 'codev') {
            try { switchLane('codev'); } catch (e) { /* 切不过去就只摊当前这页 */ }
          }
          setTimeout(function () {
            try { cvAgoOn = true; cvAgoMount(false); } catch (e) { /* 成本格不在就不摊 */ }
            if (same) {
              jobNote('已经切到「代码视频」了，成本那一格摊开了；这条账在「' + got.key + '」那一档。', 'ok');
            } else {
              // P152：只告诉人"换个档再看就找得到"，等于把最后一步留给他的手。
              // 档名就在账里，这一步可以替他做完——给一颗手，点了就把画幅与降噪
              // 摆成这一档，再把这一档的账摊开。
              jobNote('已经切到「代码视频」了，可这一格摊开的是「' + curKey + '」那一档'
                + '——这条账在「' + got.key + '」那一档，这一格按画幅和整片/试片分档，两边对不上。'
                + '账没丢：这条还在盘上的账里。', 'warn', [
                {
                  label: '切到「' + got.key + '」那一档',
                  run: function () { cvApplyKey(got.key); }
                }
              ]);
            }
          }, 600);
        }
      }
    ]);
    return '';
  }
  jobNote('账里有这条（' + esc(j || a || '任务号没记') + '），可是列表里已经翻不到它了'
    + '——片子大概被删了，账还留着。', 'warn');
  return '';
}
// P153：切过的档位记在本地，下次进这一屏直接按上次的摆好。
// 人在这台机器上常用的是同一档（比如一直 4K 不降噪），每回进来先改一次画幅是白活。
const CV_KEY_STORE = 'lanes.costkey';
let cvKeySavedSay = '';        // 恢复后要说的一句（档没变就一直带着）
let cvKeyRestoredDone = false; // 只恢复一次：改档之后不许再被覆盖回去
let cvKeyRestoredKey = '';     // 恢复成的那一档：人把它改了，那句就不该再挂着
function cvKeySaveNow() {
  const sc = $('codevScale');
  const dsel = $('codevDenoise');
  // P154：这一步原来是整份覆盖写，会把"人自己固定过这一档"那个记号（pin）一起抹掉——
  // 人钉过一次，改一下档又变回"没钉"。现在读旧值、只改两个字段，pin 留着。
  let o = null;
  try { o = JSON.parse(localStorage.getItem(CV_KEY_STORE) || 'null'); } catch (e) { o = null; }
  if (!o || typeof o !== 'object') o = {};
  o.scale = sc ? String(sc.value || '') : '';
  o.dn = dsel ? String(dsel.value || '') : '';
  try {
    localStorage.setItem(CV_KEY_STORE, JSON.stringify(o));
  } catch (e) { /* 私窗口存不了：这次照样生效，下次就退回默认 */ }
  return '';
}
// P154：这一档叫什么（人的说法，不是桶名）。成本格与固定那一句都用它。
function cvKeyName() {
  const sc = $('codevScale');
  const dsel = $('codevDenoise');
  const sv = sc ? String(sc.value || '') : '';
  if (sv !== '2') return '1080（这一档不分降噪）';
  return '4K / ' + ((dsel && String(dsel.value) === 'off') ? '不降噪' : '轻降噪');
}
function cvKeyPinNow() {
  const sc = $('codevScale');
  const dsel = $('codevDenoise');
  let o = null;
  try { o = JSON.parse(localStorage.getItem(CV_KEY_STORE) || 'null'); } catch (e) { o = null; }
  if (!o || typeof o !== 'object') o = {};
  // 按"此刻台上摆的那一档"固定，而不是按存的那一份：人可能刚改过档还没切走。
  o.scale = sc ? String(sc.value || '') : String(o.scale || '');
  o.dn = dsel ? String(dsel.value || '') : String(o.dn || '');
  o.pin = true;
  try { localStorage.setItem(CV_KEY_STORE, JSON.stringify(o)); } catch (e) { /* 存不了就只这一屏有效 */ }
  cvKeyPinBar();
  jobNote('以后进这一屏就按「' + cvKeyName() + '」摆好，不再问；要换就在上面改档，改完自动按新的记。', 'ok');
  return true;
}
// 成本格下面那一行：没切过档就什么都不显示；切过但没固定过，给一颗"以后就按这一档"；
// 固定过就说"已固定"，不再给手——同一件事不该有两颗手。
function cvKeyPinBar() {
  const box = $('codevKeyPin');
  if (!box) return 0;
  let o = null;
  try { o = JSON.parse(localStorage.getItem(CV_KEY_STORE) || 'null'); } catch (e) { o = null; }
  const sv = String((o && o.scale) || '');
  if (!o || typeof o !== 'object' || (sv !== '1' && sv !== '2')) {
    box.innerHTML = '';
    if (box.style) box.style.display = 'none';
    return 0;
  }
  if (o.pin === true) {
    box.innerHTML = '<span style="color:var(--fg4)">已按「' + esc(cvKeyName())
      + '」这一档固定：改档就自动按新的记</span>';
  } else {
    box.innerHTML = '<a href="javascript:void(0)" data-cvkeypin="1" style="color:var(--run)"'
      + ' title="钉住之后进这一屏不再问，直接按这一档摆好">'
      + '以后就按「' + esc(cvKeyName()) + '」这一档，不再问</a>';
  }
  if (box.style) box.style.display = '';
  const a = box.querySelector ? box.querySelector('[data-cvkeypin]') : null;
  if (a) a.onclick = function () { cvKeyPinNow(); return false; };
  return 1;
}
function cvKeyRestore() {
  if (cvKeyRestoredDone) return '';
  cvKeyRestoredDone = true;
  const sc = $('codevScale');
  if (!sc) return '';
  let o = null;
  try { o = JSON.parse(localStorage.getItem(CV_KEY_STORE) || 'null'); } catch (e) { o = null; }
  if (!o || typeof o !== 'object') return '';
  const sv = String(o.scale || '');
  if (sv !== '1' && sv !== '2') return '';
  if (String(sc.value || '') === sv && !String(o.dn || '')) return '';
  sc.value = sv;
  const dsel = $('codevDenoise');
  const dv = String(o.dn || '');
  if (dsel && (dv === 'off' || dv === 'light')) dsel.value = dv;
  const dnNow = (dsel && String(dsel.value) === 'off') ? '不降噪' : '轻降噪';
  cvKeySavedSay = (sv === '2' ? '4K' : '1080 系') + ' / ' + (sv === '2' ? dnNow : '这一档不分降噪');
  // 记下"恢复成的那一档"，好让人后来自己改档时把上面那句收掉
  cvKeyRestoredKey = sv + '|' + (dsel ? String(dsel.value || '') : '');
  return sv;
}
// P152：把"换个档再看"这一手替人做完。档名（4K|off|full 这种）本来就是
// 「画幅 | 降噪 | 整片/试片」拼的，拆开就是两颗下拉该摆的位置，不必让人自己摸。
function cvApplyKey(key, quiet) {
  const p = String(key || '').split('|');
  const res = String(p[0] || '').trim();
  const dn = String(p[1] || '').trim();
  const sc = $('codevScale');
  const dsel = $('codevDenoise');
  const fire = function (el) {
    if (!el) return;
    try { el.dispatchEvent(new Event('change', { bubbles: true })); } catch (e) { /* 桩里没有 Event 就算了 */ }
  };
  if (sc) { sc.value = (res === '4K') ? '2' : '1'; fire(sc); }
  if (dsel) { dsel.value = (dn === 'off') ? 'off' : 'light'; fire(dsel); }
  // P153：这一次切过的档记下来——下次进这一屏就按它摆，不必再改一遍。
  cvKeySaveNow();
  cvKeyRestoredDone = true;
  // 这是人自己按着账切的档：成本格头上那句"按上次用的档摆好了"到此为止
  // （否则换完档还挂着半句旧话，看着像没切成功）。
  cvKeySavedSay = '';
  cvKeyRestoredKey = '';
  // P154：钉住那一行要跟着换名字（从「4K / 轻降噪」变成「4K / 不降噪」）
  try { cvKeyPinBar(); } catch (e) { /* 那一行不在就不刷 */ }
  const done = function () {
    try { cvAgoOn = true; cvAgoMount(false); } catch (e) { /* 成本格不在就不摊 */ }
    if (quiet !== true) {
      const dnTxt = (dn === 'off') ? '不降噪' : (dn === 'na' ? '降噪在这一档本来就不生效' : '轻降噪');
      jobNote('已经按这条账把成本这一格切到「' + key + '」了：画幅改成「'
        + (res === '4K' ? '4K' : '1080 系') + '」、' + dnTxt
        + '，这一档最近几条账又摊在这儿了。', 'ok');
    }
    return key;
  };
  if (typeof loadCodevCost === 'function') {
    // 换档之后这一格的账要重新拉（不重拉就还是旧档的那几条，看着像切失败）
    Promise.resolve().then(function () { return loadCodevCost(); }).then(done).catch(done);
  } else {
    done();
  }
  return key;
}
function cvAgoHtml(key) {
  const rows = cvAgoRows(key);
  if (!rows.length) return '';
  const res = String(key || '').split('|')[0] || '';
  const body = rows.map(function (r) {
    const rawAt = String((r && r.at) || '').replace('T', ' ');
    const at = rawAt.slice(5, 16);
    const sec = Number(r && r.sec);
    const mb = Number(r && r.mb);
    const job = String((r && r.job) || '');
    // P148：有任务号的那条把时刻做成链接；没记任务号的老账只写时刻，不给假链接。
    const atCell = job
      ? '<a href="javascript:void(0)" class="pv-seek" data-cvjump="' + esc(job) + '"'
        + ' data-cvat="' + esc(rawAt) + '"'
        + ' style="color:inherit;text-decoration:underline dotted"'
        + ' title="打开这条片子（任务 ' + esc(job) + '）">' + esc(at || '不知道什么时候') + '</a>'
      : esc(at || '不知道什么时候');
    return '<div>' + atCell
      + ' · ' + (sec > 0 ? (sec >= 60 ? (sec / 60).toFixed(1) + ' 分钟' : Math.round(sec) + ' 秒') : '秒数没记')
      + ' · ' + (mb > 0 ? mb.toFixed(1) + ' MB' : '体积没记')
      + (res ? ' · ' + esc(res) : '')
      + (r && r.kind ? ' · ' + esc(String(r.kind)) : '')
      + '</div>';
  }).join('');
  return '<div style="margin:6px 0 2px;padding:6px 8px;border-left:2px solid var(--line2);'
    + 'min-width:340px;font-size:12px;color:var(--fg3);line-height:1.6">'
    + '<div style="color:var(--fg2);margin-bottom:2px">这一档「' + esc(String(key || ''))
    + '」最近 ' + rows.length + ' 条账（越新在上；只记落过盘的片）：</div>'
    + body
    + '<div style="margin-top:3px;color:var(--fg4)">时刻带虚线的能点开那条片子；'
    + '这一档的"一般多少秒"就是拿这几条取的中位，条数少于三条时那个中位别当准数。</div></div>';
}
let cvAgoOn = false;
function cvAgoMount(toggle) {
  const bar = $('codevCostKindBar');
  if (!bar || !bar.parentNode) return false;
  let box = $('codevCostAgo');
  if (!box) {
    box = document.createElement('div');
    box.id = 'codevCostAgo';
    bar.parentNode.insertBefore(box, bar.nextSibling);
  }
  if (toggle) cvAgoOn = !cvAgoOn;
  const html = cvAgoOn ? cvAgoHtml(cvCostKey()) : '';
  box.innerHTML = html;
  box.hidden = !html;
  // P148：摊开层里每行那条时刻的钉子（行是新建的，每趟都得重绑）
  if (box.querySelectorAll) {
    box.querySelectorAll('[data-cvjump]').forEach(function (a) {
      a.onclick = function () {
        cvAgoJump(String(a.dataset.cvjump || ''), String(a.dataset.cvat || ''));
        return false;
      };
    });
  }
  return cvAgoOn;
}
// 文字那半仍是 cvCostAgoTxt（纯串，好核对）；这里只负责把"最近一次是…"包成可点。
function cvCostAgoHtml(at, key) {
  const t = cvCostAgoTxt(at);
  if (!t) return '';
  if (!cvAgoRows(key).length) return t;
  return '，<a href="javascript:void(0)" class="pv-seek" data-cvage="1"'
    + ' style="color:var(--fg3);text-decoration:underline dotted"'
    + ' title="点开摊出这一档最近三条账：多少秒、多大、什么分辨率">'
    + esc(t.slice(1)) + '</a>';
}
function cvCostGap(nNow, key) {
  const n = Number(nNow) || 0;
  if (n <= 0 || n >= CV_COST_ENOUGH) return '';
  const need = CV_COST_ENOUGH - n;
  const k = String(key == null ? (typeof cvCostKey === 'function' ? cvCostKey() : '') : key);
  const buckets = (S.codevCost && S.codevCost.buckets) || {};
  const rows = Array.isArray(buckets[k]) ? buckets[k] : [];
  const secs = rows.map(function (r) { return Number(r && r.sec); })
    .filter(function (v) { return v > 0; }).sort(function (a, b) { return a - b; });
  let eta = '';
  let lastAt = '';
  if (secs.length) {
    const mid = secs[Math.floor(secs.length / 2)];
    const all = mid * need;
    eta = '，按这一档一片约 ' + (mid >= 60 ? (mid / 60).toFixed(1) + ' 分钟' : Math.round(mid) + ' 秒')
      + '算，大约还要 ' + (all >= 60 ? (all / 60).toFixed(1) + ' 分钟' : Math.round(all) + ' 秒');
    // 账是越旧在上；取最后一条的时刻当"这一档最近一次"
    for (let i = rows.length - 1; i >= 0; i--) {
      const a0 = String((rows[i] && rows[i].at) || '');
      if (a0) { lastAt = a0; break; }
    }
  }
  return '<span style="color:var(--fg3)">　· 凑到 ' + CV_COST_ENOUGH + ' 条还差 ' + need
    + ' 片' + eta + cvCostAgoHtml(lastAt, k) + '</span>';
}
// P156：固定这件事原来只在成本格下面那一行说过（"已按「4K / 不降噪」这一档固定"），
// 而人回头对账时眼睛落在"这一档：整片 3 条"那一句上——那儿没有落款，
// 于是会疑心"这账是按哪一档记的、我改档之后它还跟不跟"。在统计句尾巴补一句灰字，
// 让"固定了哪一档、改档自动跟"跟读数长在同一行。
function cvPinNameOf(o) {
  const sv = String((o && o.scale) || '');
  if (sv !== '2') return '1080（这一档不分降噪）';
  return '4K / ' + (String(o && o.dn) === 'off' ? '不降噪' : '轻降噪');
}
// P158：成本格这一句与「上一版钉住」那一句，原来共用一个「钉」字——
// 成本格写「固定的是这一档…不用再钉一次」，横幅写「钉住快到期…续 30 天」。
// 两件事（按哪一档记账 / 旧产物留几天）被一个字搅在一起，对账时容易当成同一桩。
// 现在分工写死：「固定」只说成本档并说明改档自动跟；「钉住」只说上一版的保留期。
function cvPinNoteHtml() {
  let o = null;
  try { o = JSON.parse(localStorage.getItem(CV_KEY_STORE) || 'null'); } catch (e) { o = null; }
  if (!o || typeof o !== 'object' || o.pin !== true) return '';
  const pn = cvPinNameOf(o);
  const cn = (typeof cvKeyName === 'function') ? cvKeyName() : '';
  if (pn === cn) {
    return '<span style="margin-left:8px;color:var(--fg4)"'
      + ' title="固定的是这一档；上面改档就自动按新档记，不必回来重设（这是「按哪一档记账」，与「上一版钉住多少天」无关）">'
      + '· 这一格已固定为「' + esc(pn) + '」（改档自动跟）</span>';
  }
  return '<span style="margin-left:8px;color:var(--fg3)"'
    + ' title="固定过一档，现在摆的不是那一档；改档会自动按新的记，不必回来重设（这是「按哪一档记账」，与「上一版钉住多少天」无关）">'
    + '· 固定的是「' + esc(pn) + '」，现在按「' + esc(cn) + '」记</span>';
}
function cvCostKindBar() {
  const box = $('codevCostHint');
  if (!box || !box.parentNode) return;
  let bar = $('codevCostKindBar');
  if (!bar) {
    bar = document.createElement('div');
    bar.id = 'codevCostKindBar';
    bar.style.cssText = 'margin-top:2px;font-size:12px;color:var(--fg3);line-height:1.6';
    const anchor = $('codevCostWinBar') || box;
    anchor.parentNode.insertBefore(bar, anchor.nextSibling);
  }
  const cur = cvCostKind();
  const c = cvKindCounts();
  // P144："这一档一般"是个中位数，中位数在样本很少时是没有意义的——一条也能算出
  // 一个中位数，看着完全正常。所以把这一档的条数一起写出来，少于三条就直说别当准数。
  const nNow = c ? (cur === 'full' ? Number(c.full || 0)
    : (cur === 'try' ? Number(c.try || 0)
      : (Number(c.full || 0) + Number(c.try || 0)))) : 0;
  const cnt = c ? ('这一档：整片 ' + Number(c.full || 0) + ' 条 / 试片 ' + Number(c.try || 0) + ' 条'
    + cvCostSampleWarn(nNow) + cvCostGap(nNow, cvCostKey()))
    : '这一档账里还没有记录';
  bar.innerHTML = '「这一档一般」算哪些片子：'
    + CV_COST_KINDS.map(function (x) {
      const on = x[0] === cur;
      // P143：这一档同时也是"列表只列的那一头"时，后面挂一句，说明两个数是同一批片
      const same = (x[0] !== '' && String(S.cvKindFilter || '') === x[0]);
      return '<a href="javascript:void(0)" data-cvkind="' + x[0] + '"'
        + ' style="margin-left:6px;' + (on ? 'color:var(--fg);font-weight:600'
          : 'color:var(--fg3)') + '">' + x[1] + '</a>'
        + (same ? '<span style="color:var(--ok);margin-left:2px">（列表也只列这一头）</span>' : '');
    }).join('')
    + '<span style="margin-left:8px;color:var(--fg3)">' + cnt + '</span>'
    + '<a href="javascript:void(0)" data-cvhist="1" style="margin-left:10px;color:var(--fg3)">'
    + '账动过的历史</a>'
    + cvPinNoteHtml();
  bar.querySelectorAll('[data-cvkind]').forEach(function (a) {
    a.onclick = function () { cvCostKindSet(a.dataset.cvkind); };
  });
  const hb = bar.querySelector('[data-cvhist]');
  if (hb) hb.onclick = function () { cvHistMount(true); };
  // P147：成本格里的「最近一次是…」点了就摊那一档最近三条
  const agb = bar.querySelector('[data-cvage]');
  if (agb) agb.onclick = function () { cvAgoMount(true); return false; };
  // 切档之后摊开的那层要跟着换账：不跟着换的话，切到"试片"还摊着"整片"的三条。
  if (cvAgoOn) cvAgoMount(false);
}

// P140：账动过的历史。「并 / 剔 / 分桶」都是改账，而"为什么这一档的数变了"
// 是事后才问的——审计文件一直在写，页面上却从来没有出口。
let cvHistOpen = false;
let cvHistDoc = null;
async function cvHistMount(toggle) {
  const bar = $('codevCostKindBar');
  if (!bar || !bar.parentNode) return;
  let list = $('codevHistList');
  if (!list) {
    list = document.createElement('div');
    list.id = 'codevHistList';
    list.style.cssText = 'display:none;margin-top:6px;max-height:200px;overflow:auto;'
      + 'min-width:340px;border:1px solid var(--line);border-radius:6px;padding:6px 8px;font-size:12px';
    bar.parentNode.insertBefore(list, bar.nextSibling);
  }
  if (toggle) cvHistOpen = !cvHistOpen;
  if (!cvHistOpen) { list.style.display = 'none'; return; }
  list.style.display = '';
  if (!cvHistDoc) {
    list.textContent = '正在读审计…';
    try { cvHistDoc = await jget('/api/lanes/codev-cost/history?limit=20'); }
    catch (e) { cvHistDoc = { has: false, rows: [], err: String((e && e.message) || e || '') }; }
  }
  cvHistRender();
}
// P141：同一天里连着剔十几条坏条目是常态（一次体检就剔一批），一天一行一行排下来
// 十几行长一模一样，读起来是流水。按天折起来：组头写"哪天 · 几次 · 干了什么"，
// 点开才逐条。默认全收起——这一块是"哪一天动得多"的入口，不是逐条日志。
// P142：展开的是哪一天也记下来（`lanes.codev.histopen`，数组）。切到别的
// 支路再回来、甚至关掉标签页再开，那天还是展开的——人点开它就是为了对着看
// 那几条到底改了什么，回来又得再点一次等于这一步白做。
const CV_HISTOPEN_KEY = 'lanes.codev.histopen';
let cvHistDays = null;                 // Set：哪几天是展开的
function cvHistDaysLoad() {
  if (cvHistDays instanceof Set) return cvHistDays;
  cvHistDays = new Set();
  try {
    const raw = localStorage.getItem(CV_HISTOPEN_KEY) || '';
    const arr = JSON.parse(raw || '[]');
    if (Array.isArray(arr)) arr.forEach(function (x) { if (x) cvHistDays.add(String(x)); });
  } catch (e) { /* 存坏了就当没展开 */ }
  return cvHistDays;
}
function cvHistDaysSave() {
  try {
    const arr = Array.from(cvHistDays || []).slice(-12);
    localStorage.setItem(CV_HISTOPEN_KEY, JSON.stringify(arr));
  } catch (e) { /* 隐私模式存不了就只在本页有效 */ }
}
function cvHistDayToggle(day) {
  cvHistDaysLoad();
  const d = String(day || '');
  if (!d) return;
  if (cvHistDays.has(d)) cvHistDays.delete(d); else cvHistDays.add(d);
  cvHistDaysSave();
  cvHistRender();
}
function cvHistRender() {
  const list = $('codevHistList');
  const d = cvHistDoc;
  if (!list || !d) return;
  const rows = d.rows || [];
  if (!rows.length) {
    list.innerHTML = '<div style="color:var(--fg3)">'
      + (d.err ? ('读不成：' + esc(d.err)) : '这本账还没被动过（没并过、没剔过、没分过桶）')
      + '</div>';
    return;
  }
  if (!(cvHistDays instanceof Set)) cvHistDaysLoad();
  // 按天打包：rows 是新的在上，所以按顺序切组就天然是"最近的日期在前"
  const days = [];
  rows.forEach(function (r) {
    const day = String(r.at || '').slice(0, 10) || '（没记时刻）';
    let g = days[days.length - 1];
    if (!g || g.day !== day) { g = { day: day, rows: [] }; days.push(g); }
    g.rows.push(r);
  });
  const dayLine = function (g) {
    const byKind = {};
    let squeezed = 0;
    g.rows.forEach(function (r) {
      const t = String(r.kind_txt || r.kind || '改动');
      byKind[t] = (byKind[t] || 0) + Number(r.n || 0);
      squeezed += Number(r.squeezed_n || 0);
    });
    return Object.keys(byKind).map(function (k) {
      return k + ' ' + byKind[k] + ' 条';
    }).join(' / ') + (squeezed ? '（挤掉 ' + squeezed + ' 条旧的）' : '');
  };
  list.innerHTML = '<div style="color:var(--fg2);margin-bottom:4px">最近 '
    + rows.length + ' 次改动 · ' + days.length + ' 天（新在上'
    + (Number(d.n || 0) > rows.length ? '；这本账一共记了 ' + Number(d.n) + ' 次' : '')
    + '）</div>'
    + days.map(function (g) {
      const open = cvHistDays.has(g.day);
      let h = '<div style="padding:2px 0">'
        + '<a href="javascript:void(0)" data-hday="' + esc(g.day) + '"'
        + ' style="color:var(--fg2);text-decoration:none">'
        + (open ? '▾ ' : '▸ ') + esc(String(g.day).slice(5)) + ' · '
        + g.rows.length + ' 次</a>'
        + ' <span style="color:var(--fg3)">' + esc(dayLine(g)) + '</span></div>';
      if (open) {
        h += g.rows.map(function (r) {
          const m = (typeof cvAnonMedianTxt === 'function')
            ? cvAnonMedianTxt(r.median_before, r.median_after) : '';
          return '<div style="padding:2px 0 2px 14px">'
            + '<span style="color:var(--fg3)">' + esc(String(r.at || '').slice(11, 16)) + '</span>'
            + ' · <span style="color:var(--fg2)">' + esc(r.kind_txt || r.kind || '') + '</span>'
            + ' <span style="color:var(--fg)">' + Number(r.n || 0) + ' 条</span>'
            + (r.squeezed_n ? ' <span style="color:var(--fg3)">· 挤掉 ' + Number(r.squeezed_n) + ' 条旧的</span>' : '')
            + (m ? '<div style="color:var(--fg3);margin-left:12px">' + esc(m) + '</div>' : '')
            + '</div>';
        }).join('');
      }
      return h;
    }).join('');
  list.querySelectorAll('[data-hday]').forEach(function (a) {
    a.onclick = function () { cvHistDayToggle(a.dataset.hday); return false; };
  });
}

async function loadCodevCost() {
  try {
    const d = await jget('/api/lanes/codev-cost?win=' + encodeURIComponent(cvCostWin())
      + '&kind=' + encodeURIComponent(cvCostKind()));
    S.codevCost = (d && typeof d === 'object') ? d : { has: false, last: {} };
  } catch (e) {
    S.codevCost = { has: false, last: {} };
  }
  try { cvCostHint(); } catch (e) { /* 表单还没建好就不画 */ }
  try { cvCostWinBar(); } catch (e) { /* 同上 */ }
  try { cvCostKindBar(); } catch (e) { /* P140：只算整片 / 只算试片，同上 */ }
  try { cvMergeMount(); } catch (e) { /* 同上 */ }
  try { cvBadMount(); } catch (e) { /* P137 同上 */ }
  try { cvAnonMount(); } catch (e) { /* P138：离线账那一行，同上 */ }
  try { cvWideBar(); } catch (e) { /* P141：翻多远的档位，同上 */ }
  try { cvProbeMount(); } catch (e) { /* P139：语音探活账，同上 */ }
  try { cvSsimHint(); } catch (e) { /* 同上 */ }
  // P140：口径变了之后，"这一档一般"要重算，历史那份不用重读（它是另一本账）。
  if (cvHistOpen) { try { cvHistMount(false); } catch (e) { /* 同上 */ } }
}

// P136：「逐镜比预算」那一格原来只有占位符 90，而 90 是谁随手填的数、不是依据。
// 现在按服务端成本账里真跑出来的 `bms/bn`（逐镜那一段用掉多少毫秒、比了几镜）
// 算一个建议值：每镜毫秒中位数 × 本桶典型镜数 × 1.6 的余量。
// 建议值只进 placeholder 与提示，绝不覆盖人已经填进去的数——那是在改人的输入。
