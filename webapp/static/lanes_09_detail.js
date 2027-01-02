/* lanes_09_detail.js — 支路工作台第 9/12 片（P192 从 lanes.js 单 IIFE 切出）
 *
 * 职责：详情：renderDetail、反推详情、时间轴块
 * 原行号：L9210-L10401（lanes.js 13803 行，切前快照在 archive/2027-01-02_p192/）
 *
 * 为什么是平铺而不是命名空间：P192 拍板「继续全局平铺，靠 <script> 顺序」。
 * 本片里的 function / const / let 都在 script 顶层，跨片共享全局词法环境；
 * 因此：
 *   1) 本片必须排在 lanes.html 里第 9 个（前一片之后、后一片之前），顺序不能换；
 *   2) 片内不要再包 IIFE —— 包了就把后面的片挡在外面了；
 *   3) 片与片之间不要出现同名顶层声明（重复 const/let 会直接 SyntaxError）。
 * 判据：scripts/check_js_parts.py 校验「拼接等价 + 无重名 + HTML 顺序一致」。
 */
'use strict';

function ltTodayTxt(lane, prevMs) {
  const k = String(lane || '');
  if (!k) return '';
  const n = ltTripCount(k);
  const total = ltLaneTotalTxt(k);
  const tot = total ? total.replace(/^今天在这一路累计待了 /, '累计 ') : '';
  const trip = (n === 1) ? '今天来这一路头一趟' : ('今天来这一路第 ' + n + ' 趟');
  // P156：尾巴再补"最久的一趟多长"。不到一分钟的不说——那种"一趟"只是来回点了一下。
  const longMs = ltLaneLongRead(k);
  const longTxt = (longMs >= 60000 && typeof ltDwellTxt === 'function') ? ltDwellTxt(longMs) : '';
  // P157：再补"上一次是几点"。趟数只说第几趟，说不出上一趟隔了多久——
  // 今天连着来三趟，和上午一趟、下午一趟、晚上一趟，趟数一样但事不一样。
  const lastTxt = (typeof ltLastTxt === 'function') ? ltLastTxt(prevMs) : '';
  const body = tot ? (trip + '，' + tot) : trip;
  return body
    + (longTxt ? '，最久一趟 ' + longTxt : '')
    + (lastTxt ? '，上一次是 ' + lastTxt : '');
}
function noteKeepSave(o) {
  noteKeepHard = o || null;
  try {
    if (o) localStorage.setItem(NOTE_KEEP_KEY, JSON.stringify(o));
    else localStorage.removeItem(NOTE_KEEP_KEY);
  } catch (e) { /* 私窗口存不了：这次还在，下次就没了 */ }
  return noteKeepHard;
}
function noteKeepClear() {
  noteKeepSave(null);
  jobNote('');
  return '';
}
// 进页面时把上次留的那条接回来。写清"上次留的：刷新回来也还在"——否则人一打开就看见
// 一句不知来处的旧话，会以为是页面出了错。
function bootNoteKeep() {
  let o = null;
  try {
    const raw = localStorage.getItem(NOTE_KEEP_KEY);
    if (raw) o = JSON.parse(raw);
  } catch (e) { o = null; }
  if (!o || !o.text) { noteKeepHard = null; return ''; }
  noteKeepHard = { text: String(o.text), kind: String(o.kind || ''), at: String(o.at || '') };
  // P151：把"什么时候留的"写进去——隔天打开时说成「昨天 18:20 留的」，
  // 人才知道这句话有多旧；只写"刷新回来也还在"，第二天看见只会以为是页面出错。
  const when = ltKeepWhen(noteKeepHard.at);
  jobNote(noteKeepHard.text + '　（上次留的：'
    + (when ? when + ' 留的，' : '') + '刷新回来也还在）', noteKeepHard.kind, {
    label: '不用留了',
    run: noteKeepClear
  });
  return noteKeepHard.text;
}
function jobNoteAuto(text, kind, ms) {
  if (!text) { jobNote(''); return; }
  // P146：3 秒够看清结论，不够看清"这次扫了多少目录、多少毫秒"这种细节——人想再看
  // 一眼时，那句话正在自己往下沉。给一只手：3 秒内点「还想再看一遍」就钉住不走，
  // 钉住之后不再挂这只手（否则又是一颗永远点不完的链接）。
  // P147：钉住要给人一个回执。"点了手之后到手消失"只是"手消失"，人分不清是钉住了
  // 还是页面出了错——末尾补三个字，钉住这件事有回音。
  // P147：鼠标停在回话上就暂缓收起。凑近读的时候这句话不该在眼皮底下消失；
  // 移开再从整段时长重新计（不是接着剩下的零点几秒往下走）。
  const wait = Math.max(500, Number(ms) || 3000);
  const clearT = function () {
    if (jobNoteAutoT) { clearTimeout(jobNoteAutoT); jobNoteAutoT = null; }
  };
  // P148：悬停暂缓这件事上一批做了，但页面上没有任何迹象——人只会觉得"它怎么还没走"，
  // 或者反过来"我是不是点坏了"。鼠标停上去时在句尾补一句看得见的灰字，挪开就撤。
  const hoverTip = function (on) {
    const e5 = $('jobNote');
    // 节点上没有 querySelector / appendChild 的宿主（单测的假节点就是这种）直接跳过：
    // 这只是句提示，缺了不该把"点手钉住"这条主路一起带走。
    if (!e5 || typeof e5.querySelector !== 'function' || typeof e5.appendChild !== 'function') return;
    const old = e5.querySelector('.note-hover-tip');
    if (!on) { if (old && typeof old.remove === 'function') old.remove(); return; }
    if (old) return;
    if (typeof document === 'undefined' || typeof document.createElement !== 'function') return;
    const s = document.createElement('span');
    s.className = 'note-hover-tip';
    s.style.color = 'var(--fg4)';
    s.style.fontSize = '12px';
    s.textContent = '　（鼠标停在这儿它就等着，挪开再从头数）';
    e5.appendChild(s);
  };
  const arm = function () {
    clearT();
    jobNoteAutoT = setTimeout(function () {
      jobNoteAutoT = null;
      jobNote('');
      const e3 = $('jobNote');
      if (e3) delete e3.dataset.auto;
    }, wait);
  };
  // P148：钉住原来是单向的——看着它不再走了，想让它走却没有口子。补一颗「取消钉住」：
  // 点了就回到那句原文，重新开始三秒倒计时。
  const unpin = function () {
    jobNote(text, kind);
    const e4 = $('jobNote');
    if (e4) {
      e4.dataset.auto = '1';
      e4.onmouseenter = function () { clearT(); hoverTip(true); };
      e4.onmouseleave = function () { hoverTip(false); if (e4.dataset.auto === '1') arm(); };
    }
    arm();
  };
  // P149：第二档——留到离开这屏。切支路、切回来都还在（switchLane 里认这个变量）；
  // 它自己带一颗「不用留了」，留久了也不会变成清不掉的东西。
  const dropKeep = function () { noteKeep = null; jobNote(''); };
  const keep = function () {
    noteKeep = { text: text, kind: kind };
    noteKeepHard = null;
    jobNote(text + '　留着了：切到别的支路也还在', kind, { label: '不用留了', run: dropKeep });
  };
  // P150：第三档，写进本地存储的那一档。
  const keepHard = function () {
    noteKeep = null;
    // P151：存的时候带上时刻，接回来才说得出"什么时候留的"。
    noteKeepSave({ text: text, kind: kind, at: ltNowStr() });
    jobNote(text + '　留住了：刷新回来也还在', kind, { label: '不用留了', run: noteKeepClear });
  };
  const pin = function () {
    clearT();
    const e2 = $('jobNote');
    if (e2) delete e2.dataset.auto;
    hoverTip(false);
    jobNote(text + '　已钉住', kind, [
      { label: '取消钉住', run: unpin },
      { label: '留到离开这屏', run: keep },
      { label: '留到我不要', run: keepHard }
    ]);
  };
  jobNote(text, kind, { label: '还想再看一遍', run: pin });
  const el = $('jobNote');
  if (el) {
    el.dataset.auto = '1';
    el.onmouseenter = function () { clearT(); hoverTip(true); };
    el.onmouseleave = function () { hoverTip(false); if (el.dataset.auto === '1') arm(); };
  }
  arm();
}

// ── 列表的删与选（P122）────────────────────────────
const DEL_ARM_MS = 3000;

function jobNote(text, kind, act) {
  const el = $('jobNote');
  if (!el) return;
  if (!text) { el.hidden = true; el.textContent = ''; el.className = 'hint'; return; }
  el.hidden = false;
  el.className = 'hint' + (kind ? ' ' + kind : '');
  el.textContent = text;
  // P138：一句话后面偶尔还需要一只手——比如"要换音色就改上面那一格"，
  // 光写文字人得自己在页面另一头找那一格。挂颗链接，点它才滚过去（不自动抢视线：
  // 人刚看完成片，页面被拽走比找不到链接更难受）。
  // P149：一只手不够用了（钉住之后既要"取消"又要"留到这屏"），act 允许传数组。
  const acts = Array.isArray(act)
    ? act.filter(function (x) { return x && x.label && typeof x.run === 'function'; })
    : ((act && act.label && typeof act.run === 'function') ? [act] : []);
  acts.forEach(function (one) {
    const sp = document.createElement('span');
    sp.textContent = '　';
    const a = document.createElement('a');
    a.href = 'javascript:void(0)';
    a.className = 'pv-seek';
    a.textContent = String(one.label);
    a.onclick = function (ev) {
      try { ev.preventDefault(); } catch (e2) { /* 无所谓 */ }
      one.run();
    };
    el.appendChild(sp);
    el.appendChild(a);
  });
}

function pickSet() {
  if (!S.pick) S.pick = new Set();
  return S.pick;
}

// 选中数写回工具条。按钮的 disabled 与文案只在这里改，避免两处各写一遍，
// 出现"看着能点、点了没反应"。
function syncPickUI() {
  const n = pickSet().size;
  const hint = $('jobSelHint');
  // P161：没勾任何行时，这一格原来整条空着——白占一行。改成报一句这一屏的体检情况：
  // 226 条里哪 3 条体检没过，人不点开每一条是看不出来的，而这一格正好闲着。
  const shown0 = (typeof filterJobs === 'function') ? filterJobs(S.jobs, S.q) : [];
  const mb = shown0.filter(function (j) { return j && j.media_bad; }).length;
  if (hint) {
    // P168：这句原来写全了「这一屏 226 条里 3 条体检没过（搜「体检:没过」只看它们）」，
    // 三十来个字把工具条从一行撑成两行，多出来的那一行正好压在列表第一行头上。
    // 现在只报一个数，整句可点：点一下就等于把那句搜索填进框里 —— 比让人照着抄更省事。
    hint.textContent = n ? ('选中 ' + n + ' 条')
      : (mb ? ('体检没过 ' + mb) : '');
    const canJump = !n && !!mb;
    // 假 DOM（单测喂的那种）里 classList 可能只是个普通对象，不能直接 .toggle
    const _cl = hint.classList;
    if (_cl && typeof _cl.toggle === 'function') {
      _cl.toggle('q-jump', canJump);
    } else if (typeof hint.className === 'string') {
      hint.className = (canJump ? (hint.className + ' q-jump')
        : hint.className.replace(/\bq-jump\b/g, '')).replace(/\s+/g, ' ').trim();
    }
    hint.title = canJump
      ? ('这一屏 ' + shown0.length + ' 条里有 ' + mb + ' 条的体检账挂着问题；点这里就只留它们')
      : (mb ? '体检账里挂着问题的那些条' : '');
    hint.onclick = canJump ? function () { setQ('体检:没过'); return false; } : null;
  }
  // P156（顺带）：那颗「全选筛出的」勾满之后要是自己变成「取消全选」。
  // 原来它永远是同一句，勾满了也还写「全选筛出的」——人会以为第一下没生效，
  // 再点一下（正好是取消）就全撤了，还以为勾上了。按钮上带数，勾满就翻面。
  const allBtn = $('jobSelAll');
  if (allBtn) {
    const shown = (typeof filterJobs === 'function') ? filterJobs(S.jobs, S.q) : [];
    const set = pickSet();
    const nOn = shown.filter((j) => set.has(String(j.id))).length;
    const done = shown.length > 0 && nOn >= shown.length;
    if (done) {
      allBtn.textContent = '取消全选 ' + shown.length + ' 条';
      allBtn.title = '筛出的这 ' + shown.length + ' 条已经全勾上了；再点一下都取消';
      if (allBtn.classList) allBtn.classList.add('on');
    } else {
      allBtn.textContent = shown.length ? ('全选筛出的 ' + shown.length + ' 条') : '全选筛出的';
      allBtn.title = shown.length
        ? ('把筛出来的 ' + shown.length + ' 条都勾上（只作用于筛出的行）')
        : '这一路还没有可勾的行';
      if (allBtn.classList) allBtn.classList.remove('on');
    }
    allBtn.disabled = !shown.length;
  }
  const btn = $('jobDelSel');
  if (btn) {
    // 按钮上得带数字：光写"删除选中"，人看不出会删多少条，点下去才数就晚了。
    // 勾选被撤空时要把"确认删 N 条"这颗红键退回常态——否则零选中还挂着一颗
    // 「确认删 2 条」，看着像随时能删掉两条已经不打算删的东西。
    if (n === 0 && btn.classList.contains('arm')) {
      btn.classList.remove('arm');
      btn.textContent = '删除选中';
    } else if (!btn.classList.contains('arm')) {
      btn.textContent = n ? ('删除选中 ' + n + ' 条') : '删除选中';
    }
    btn.disabled = n === 0;
  }
}

// 单条删除。两段式：第一下只是举手（键变红、字变「确认删」），3 秒内再点才真发。
// 理由：整卡点击就是打开详情，删除键贴在手边，误触一次就少一条记录；而原生 confirm
// 在无头 Chromium 里会把渲染器卡死（P48 踩过），不能用。
function delOne(jid, btn) {
  const id = String(jid || '');
  if (!id || !btn) return;
  if (!btn.classList.contains('arm')) {
    btn.classList.add('arm');
    btn.textContent = '确认删';
    btn.title = '再点一次就删掉（3 秒内有效）';
    clearTimeout(btn._armT);
    btn._armT = setTimeout(() => {
      btn.classList.remove('arm');
      btn.textContent = '✕';
      btn.title = '删掉这条任务（只删任务库里的记录，盘上的产物不动）';
    }, DEL_ARM_MS);
    return;
  }
  clearTimeout(btn._armT);
  btn.disabled = true;
  btn.textContent = '删…';
  jdel('/api/job/' + encodeURIComponent(id)).then((res) => {
    jobNote(delLine(res), 'ok');
    pickSet().delete(id);
    // 删的正是当前打开的那条：详情留着只会是一屏「任务不存在」。运行中的那条没真删
    // （只改成已取消、记录还在），详情还有内容可看，所以按 action 区分。
    if (String(S.jid || '') === id && res.action !== 'cancelled') {
      S.jid = '';
      clearTimeout(S.timer);
      close();
    }
    // 重拉一遍，不用手里的旧 S.jobs：那条已经不在库里了，照旧数据画会把它画回来，
    // 于是「删了 1 条」和「那一行还在」同屏出现（P122 真机第一趟就是这么露的）。
    return loadJobs();
  }).catch((e) => {
    jobNote('没删成：' + (e.message || e), 'err');
    btn.disabled = false;
    btn.classList.remove('arm');
    btn.textContent = '✕';
  });
}

// 批量删除。先预览（只改按钮与提示，不发请求），再点才发。
// 预览里就把"几条在跑"点出来 —— 在跑的那几条不会真删，只改成已取消留记录；
// 不说清的话人会以为"我删了 5 条怎么还剩 2 条"。
let delArm = null;
function resetDelSel() {
  delArm = null;
  const btn = $('jobDelSel');
  if (btn) btn.classList.remove('arm');
  syncPickUI();
}
function delSel() {
  const btn = $('jobDelSel');
  if (!btn) return;
  const sum = pickSummary(S.jobs, pickSet());
  if (!sum.n) {
    jobNote(sum.missing
      ? ('选中的 ' + sum.missing + ' 条在列表里已经找不到了，先刷新一下')
      : '还没勾任何一条：左边的方框勾上，或用「全选筛出的」', 'err');
    return;
  }
  const key = sum.ids.join(',');
  const now = Date.now();
  if (!delArm || now > delArm.until || delArm.key !== key) {
    clearTimeout(delArm && delArm.t);
    delArm = { key: key, ids: sum.ids.slice(), until: now + DEL_ARM_MS };
    btn.textContent = '确认删 ' + sum.n + ' 条';
    btn.classList.add('arm');
    jobNote('要删 ' + sum.n + ' 条'
      + (sum.running ? ('，其中 ' + sum.running + ' 条还在跑（会先停下来，记录留着、状态改成已取消）') : '')
      + (sum.missing ? ('；另有 ' + sum.missing + ' 条已经不在列表里') : '')
      + '。再点一次这颗键就删，' + Math.round(DEL_ARM_MS / 1000)
      + ' 秒内有效；删的是任务库里的记录，盘上的产物不动。');
    delArm.t = setTimeout(resetDelSel, DEL_ARM_MS);
    return;
  }
  const ids = delArm.ids.slice();
  clearTimeout(delArm.t);
  delArm = null;
  btn.disabled = true;
  btn.textContent = '删…';
  jdel('/api/jobs', { ids: ids }).then((res) => {
    jobNote(delLine(res), 'ok');
    ids.forEach((x) => pickSet().delete(x));
    if (ids.indexOf(String(S.jid || '')) >= 0) {
      S.jid = '';
      clearTimeout(S.timer);
      close();
    }
    // 同单删：重拉，别拿旧列表画（否则被删的行会留在屏幕上直到下一趟 15 秒轮询）。
    return loadJobs();
  }).catch((e) => {
    jobNote('没删成：' + (e.message || e), 'err');
    resetDelSel();
  });
}

// 全选只作用在"筛出来的这些行"上：搜索框里还写着词时，人想要的显然不是
// "把这一支路 45 条全勾上"。再点一次是取消勾选。
function selectShown() {
  const shown = filterJobs(S.jobs, S.q);
  const set = pickSet();
  if (!shown.length) { jobNote('没有可勾的行', 'err'); return; }
  const allOn = shown.every((j) => set.has(String(j.id)));
  shown.forEach((j) => {
    const id = String(j.id);
    if (allOn) set.delete(id); else set.add(id);
  });
  loadJobs(S.jobs);
  jobNote(allOn ? ('不再勾这 ' + shown.length + ' 条') : ('勾上筛出的 ' + shown.length + ' 条，再点「删除选中」'));
}

// 搜索词按支路各记一份：在轻剪里搜"失败"，切到口播再切回来筛选还在；
// 但不会把轻剪的词带到口播页——那边根本没有那些任务，"筛出 0 / 共 61"只会吓人。
function setQ(v) {
  const q = String(v == null ? '' : v);
  S.q = q;
  S.qByLane[S.lane] = q;
  const el = $('jobQ');
  if (el && el.value !== q) el.value = q;
  jobNote('');
  loadJobs(S.jobs);
}

// P145：输入框边上那几颗钉子。点了把 `原因:` 这类前缀插在光标处，光标停在冒号后面，
// 人接着打字就是"只搜那一栏"——不用记几种前缀、也不用背冒号是全角还是半角。
// P146：同一颗钉子点第二下就是撤掉——原来想换一栏得手动删掉前缀，删早删晚光标都会跳。
// 撤的是"前缀"本身（连同冒号），后面的值留着：`原因:C6` 点一下变 `C6`，
// 这时再点「画幅」就成 `画幅:C6`，这才是"换一栏"该有的手感。
function qPrefixPick(name) {
  const nm = String(name || '');
  if (!Q_PREFIXES[nm]) return false;
  const el = $('jobQ');
  if (!el) return false;
  const v = String(el.value == null ? '' : el.value);
  let pos = v.length;
  try { pos = el.selectionStart == null ? v.length : el.selectionStart; } catch (e) { pos = v.length; }
  const tags = [nm + ':', nm + '：'];
  let hitAt = -1, hitLen = 0;
  for (let i = 0; i < tags.length; i++) {
    const at0 = v.indexOf(tags[i]);
    if (at0 >= 0 && (hitAt < 0 || at0 < hitAt)) { hitAt = at0; hitLen = tags[i].length; }
  }
  let next = '', caret = 0;
  if (hitAt >= 0) {
    next = v.slice(0, hitAt) + v.slice(hitAt + hitLen);
    caret = hitAt;
  } else {
    const head = v.slice(0, pos);
    const tail = v.slice(pos);
    const gap = (head && !/\s$/.test(head)) ? ' ' : '';
    const ins = gap + nm + ':';
    next = head + ins + tail;
    caret = (head + ins).length;
  }
  el.value = next;
  try { el.setSelectionRange(caret, caret); } catch (e) { /* 老浏览器没有 selectionStart */ }
  try { el.focus(); } catch (e2) { /* 无头环境 */ }
  // 不自己调 setQ：交给输入事件那条老路（120ms 防抖、按支路记账都在那儿），
  // 这里再造一条写账的路，两处迟早不一致。
  try {
    el.dispatchEvent(new Event('input', { bubbles: true }));
  } catch (e3) {
    try { setQ(el.value); } catch (e4) { /* 输入监听没挂上 */ }
  }
  return true;
}

// P148：行首那颗画幅小标点了就往搜框里填「画幅:<值>」并筛。再点一次撤掉。
// 复用 qPrefixPick 那条路（改值 → 派发 input 事件），不另造一条写账的路。
function qArPick(ar) {
  const s = String(ar || '').trim();
  if (!s) return false;
  const el = $('jobQ');
  if (!el) return false;
  const want = '画幅:' + s;
  const v = String(el.value == null ? '' : el.value);
  const off = v.indexOf(want) >= 0;
  if (off) {
    el.value = v.split(want).join('').replace(/\s{2,}/g, ' ').trim();
  } else {
    const head = v.replace(/\s+$/, '');
    el.value = (head ? head + ' ' : '') + want;
  }
  try { el.setSelectionRange(el.value.length, el.value.length); } catch (e) { /* 老浏览器没有 */ }
  try { el.focus(); } catch (e2) { /* 无头环境 */ }
  try {
    el.dispatchEvent(new Event('input', { bubbles: true }));
  } catch (e3) {
    try { setQ(el.value); } catch (e4) { /* 输入监听没挂上 */ }
  }
  // P150：点上/撤掉之后给一句回执。原来只有行数变了——人得自己数 65 和 54 的差，
  // 而"到底还在筛着没有"这件事，页面上一句都没说。回执带上行数，是个能核的数。
  // 必须等一等再写：搜框的输入是 120ms 防抖，setQ 里会先 jobNote('') 清一次，
  // 立刻写会被那一清盖掉（真机实测：点完 0ms 还在，300ms 只剩空）。等 240ms 稳过防抖。
  setTimeout(function () {
    try {
      const nNow = (typeof filterJobs === 'function' && Array.isArray(S.jobs))
        ? filterJobs(S.jobs, String(S.q || '')).length : -1;
      const nAll = Array.isArray(S.jobs) ? S.jobs.length : -1;
      const nTxt = (nNow >= 0 && nAll >= 0) ? (nNow + ' 行（这一路共 ' + nAll + ' 行）') : '';
      jobNote(off
        ? ('已经不按「' + s + '」筛了' + (nTxt ? '，' + nTxt + '都回来了' : '') + '。')
        : ('只列「' + s + '」的' + (nTxt ? '，' + nTxt : '') + '；再点一下撤掉。'), 'ok');
    } catch (e5) { /* 回执是附赠的，取不到数不影响筛选 */ }
  }, 240);
  return true;
}

// ── 详情：句级时间轴 ─────────────────────────────────
async function openDetail(jid, silent) {
  // P179：点开一条到看见第一屏，此前只有"点了"和"看见了"两个时刻，
  // 中间的 fetch（后端拼 JSON + 读盘）与 render（拼串 + 塞 DOM）各占多少没人量过。
  // 三个时刻只记在本页身上，不联网不写盘；?noprof=1 时整段不记。
  const _t0 = PROF ? performance.now() : 0;
  let _t1 = 0, _t2 = 0;
  S.sel = jid;
  document.querySelectorAll('.job').forEach(el => el.classList.toggle('sel', el.dataset.jid === jid));
  const card = $('detailCard');
  const wasHidden = card.hidden;
  card.hidden = false;
  // P179：骨架与行数据回显都挪到支路检查之后——同一条的缓存分支要先跑，
  // 否则缓存命中了也会被骨架盖掉（第一版就是这里错了，读回来只剩 98 个字符的骨架）。
  if (wasHidden) { try { card.scrollIntoView({ behavior: 'smooth', block: 'start' }); } catch (e) {} }
  const laneOf = (S.jobs.find(x => x.id === jid) || {}).lane || S.lane;
  // 兜底：详情版式是按支路选的（口播 6 步 / 拆片画幅画像 / 轻剪三本账）。
  // 万一点到的是切支路前残留的那一行，宁可拒绝，也不要在拆片页里画口播明细。
  if (laneOf && S.lane && S.lane !== 'all' && laneOf !== S.lane) {
    $('detailHead').innerHTML = '<span class="t">这条不属于当前支路</span><button class="close" onclick="LanesUI.close()">关闭</button>';
    $('detailBody').innerHTML = `<div class="report bad">任务是「${esc(LANE_TITLE[laneOf] || laneOf)}」的，当前页签是「${esc(LANE_TITLE[S.lane] || S.lane)}」。切回对应页签再点。</div>`;
    restResume();   // 这一趟到此为止，把补行放回去
    return;
  }
  // P179：「看完关掉又点回来」是最常见的动作。8 秒之内同一支路、同一条，
  // 上次那一屏的 DOM 还在原地（close 只隐藏、不清屏），直接接管：不重拼、不重拉。
  if (!silent && S.detailDom && S.detailDom.jid === jid
      && (Date.now() - S.detailDom.at) < 8000) {
    S.detail = S.detailDom.data;
    S.lastDetail = S.detailDom.data;
    restResume();   // 这一条不用再等接口，补行照常继续
    return;
  }
  restPause();   // 这一屏拿到之前，补行与补摘要都别来抢主线程（计数式，带 5 秒保险）
  if (!silent) {
    // P179：接口要读盘（冷态 1 秒上下），但"点开的是哪一条"这些数早在行上写着。
    // 先把标题、状态、时间立出来，别让人对着一个空标题干等。
    const rowMeta = (S.jobs || []).find((x) => x.id === jid) || {};
    const ttl = rowMeta.title || rowMeta.script_head || jid;
    const when = rowMeta.started_at
      ? ' · ' + String(rowMeta.started_at).replace('T', ' ').slice(5, 16) : '';
    const stTxt = ({ running: '在跑', queued: '排队', done: '已完成', failed: '失败',
      canceled: '已取消' })[rowMeta.status] || '';
    $('detailHead').innerHTML = '<span class="t">' + esc(ttl) + esc(when) + '</span>'
      + (stTxt ? '<span class="hint" style="margin-left:8px">' + esc(stTxt) + ' · 正在读明细…</span>' : '')
      + '<button class="close" onclick="LanesUI.close()">关闭</button>';
    $('detailBody').innerHTML = '<div class="skel" style="width:60%;margin:18px 0"></div><div class="skel" style="width:90%"></div>';
  }
  // P130：手动点开 = 一次"点开某条"（预热权重按 3 条算）；轮询刷新（silent）不记，
  // 否则盯着一个任务看十分钟会被记成十次。发完就走，不挡渲染。
  if (!silent) {
    try { fetch('/api/job/' + encodeURIComponent(jid) + '/open-note', { method: 'POST' }).catch(() => {}); } catch (e) {}
  }
  let d;
  try {
    const sub = laneOf === 'reverse' ? '/reverse'
      : (laneOf === 'cut' ? '/cut' : (laneOf === 'codev' ? '/codev' : '/talk'));
    d = await jget('/api/job/' + encodeURIComponent(jid) + sub);
    _t1 = PROF ? performance.now() : 0;
    if (PROF) pmark('lanes:detFetch');
  } catch (e) {
    $('detailHead').innerHTML = '<span class="t">读不到明细</span><button class="close" onclick="LanesUI.close()">关闭</button>';
    $('detailBody').innerHTML = `<div class="report bad">${esc(e.message)}</div>
      <div class="kv"><span class="k">说明</span><span>任务还在跑时只有中间文件，跑完才会有 voice.json / shot_plan.json。</span></div>`;
    restResume();   // 读不到也算这一趟结束，补行别一直停着
    return;
  }
  S.detail = d;
  // P96：详情快照留一份，给"复制这一行"这类不重画页面的动作取数用。
  if (d && d.job) S.lastDetail = d;
  if (laneOf === 'reverse') renderReverseDetail(d);
  else if (laneOf === 'cut') renderCutDetail(d);
  else if (laneOf === 'codev') renderCodevDetail(d);
  else renderDetail(d);
  // P179：这一屏画好了，留一份（8 秒内再点回来直接接管 DOM）。
  // 只记"哪一条、什么时候、数据是什么"——DOM 已经在位，序列化 5 万字符的子树
  // 反而要 300+ ms，等于为了省一次重拼先赔进去三倍的时间。
  S.detailDom = { jid, at: Date.now(), data: d };
  _t2 = PROF ? performance.now() : 0;
  if (PROF) {
    pmark('lanes:detRender');
    // 每次点开都追加一笔：探针取最近几次的中位，别让第一次的冷启动作数。
    (window.__p179D = window.__p179D || []).push({
      jid, lane: laneOf,
      fetch: Math.round(_t1 - _t0),
      render: Math.round(_t2 - _t1),
      total: Math.round(_t2 - _t0),
    });
    // render 返回不等于人看见了：真正落地在下一帧之后，这一格单独记。
    afterFirstPaint(() => {
      try {
        pmark('lanes:detPaint');
        performance.measure('lanes:detFetch→paint', 'lanes:detFetch', 'lanes:detPaint');
        performance.measure('lanes:detRender→paint', 'lanes:detRender', 'lanes:detPaint');
      } catch (e) { /* 记不上不影响明细本身 */ }
    });
  }
  restResume();   // 这一屏已经落地（detPaint 先注册、补行后注册），补行与补摘要回来接着干
  // P166：明细画完再去补「再跑一次会怎样」。这一项后端要起 ffprobe 验片
  // （本机 1.6 秒/次 × 3 ≈ 4.9 秒），以前压在明细里，等于点一条记录要干等 4 秒
  // 才看见第一句话。现在它自己跑，回来只改 diskBlock 里那一行。
  // 在跑/排队的任务不取：还没跑完，"下次会怎么跑"这时候没有意义，还会跟着轮询重算。
  if (laneOf !== 'codev') fillPredictLater(jid, laneOf, d);
  if (d.job.status === 'running' || d.job.status === 'queued') {
    S.jid = jid;
    // 从列表点开一个在跑/排队的任务时，进度卡也要露出来：
    // switchLane 会把它藏起来，原来只有「本页提交」那条路会再打开，
    // 结果是排队任务的「队列第 N 位」写了却永远看不见（2026-12-21 实测）。
    showProgress(true);
    renderSteps(d.job);      // 立刻画一帧，不等 1.5s 后的首次轮询
    if (!S.timer) poll();
  } else {
    if (S.timer) { clearTimeout(S.timer); S.timer = null; }
    showProgress(false);      // 点开已完成的任务别留着上一条的进度条
  }
}

// P166：「再跑一次会怎样」单独补，不挡明细。
// 后端 `/api/job/<id>/predict` 要起 ffprobe 验片，慢是对的（判据准）；
// 但它只影响 diskBlock 里一行提示，不该让人盯着「载入口播明细…」等它。
// 三条自保：切走了就不写、节点被重画了就不写、失败就直说失败（别一直转）。
function fillPredictLater(jid, laneOf, d) {
  const el = document.getElementById('predLine');
  if (!el) return;
  const st = (d && d.job && d.job.status) || '';
  if (st === 'running' || st === 'queued') {
    el.textContent = '🔮 这次还在跑：跑完再看「再跑一次会怎样」';
    el.style.color = 'var(--fg3)';
    return;
  }
  if (S.sel !== jid) return;   // 已经点开别的任务了，别把这个请求当成它的
  // P169：请求已经在路上的时候，把等待态写完（占位那句是等之前画的）
  el.classList.add('pred-busy');
  jget('/api/job/' + encodeURIComponent(jid) + '/predict').then((r) => {
    if (S.sel !== jid || document.getElementById('predLine') !== el) return;
    el.classList.remove('pred-busy');
    const pr = (r && r.predict) || {};
    // P171：这一版成片还没验过，后端不在请求里等 3.5 秒，而是排了后台量。
    // 这里先说实话，过几秒自己再问一次（最多问三次，量完就落盘）。
    if (pr.warming) {
      const tries = Number(el.dataset.warm || 0) + 1;
      el.dataset.warm = String(tries);
      el.style.color = 'var(--fg3)';
      el.innerHTML = `🔮 ${esc(pr.text || '正在后台验一遍…')}`;
      if (tries <= 3) {
        setTimeout(() => {
          if (S.sel === jid && document.getElementById('predLine') === el) {
            fillPredictLater(jid, laneOf, d);
          }
        }, 4000);
      }
      return;
    }
    if (!pr.text) { el.remove(); return; }
    el.style.color = '#8fa6bd';
    el.innerHTML = `🔮 照上次这套参数再跑一次：${esc(pr.text)}`
      + (pr.est_text ? `<span style="color:#7ea6c9">　⏱ ${esc(pr.est_text)}</span>` : '');
    el.dataset.ready = '1';
  }).catch(() => {
    if (S.sel !== jid || document.getElementById('predLine') !== el) return;
    el.classList.remove('pred-busy');
    el.textContent = '🔮 这一项没算出来（不影响上面的明细）';
    el.style.color = 'var(--fg3)';
  });
}

// P47：时间账块从 cut 详情里抽出来——talk/reverse 的详情页用的是同一份代码，
// 免得同一段话在两处各写一遍、改一处忘一处。
function timelineBlock(tlArg) {
  const tl = tlArg || {};
  let tlBlock = '';
  if (tl.ok === false) {
    tlBlock = `<div class="qc" style="margin-top:12px">
      <div class="qc-h">⏱ 时间去哪了<span class="grow"></span>
        <span style="color:var(--fg3)">没有分段账</span></div>
      <div style="color:var(--fg3);font-size:12.5px">${esc(tl.note || '')}</div>
    </div>`;
  } else if (tl.ok) {
    const tlCol = { boot: '#5b8cff', c1: '#8f7bff', c2: '#22c2a6', c3: '#f0b23a',
      c4: '#5fa8ff', tail: '#808a99', gap: '#e05a5a' };
    // P47：talk 的 T1–T6、reverse 的 R1–R3 不在上面这张表里，按出现顺序取一组备用色
    const tlPal = ['#5b8cff', '#8f7bff', '#22c2a6', '#f0b23a', '#5fa8ff', '#c36bd8', '#808a99'];
    const tlColor = (r, i) => tlCol[r.key] || tlPal[i % tlPal.length];
    const tlBar = (tl.rows || []).map((r, i) => `<i title="${esc(r.label)} ${r.sec}s"
      style="display:block;height:9px;width:${Math.max(r.share, 1)}%;background:${tlColor(r, i)}"></i>`).join('');
    const tlRows = (tl.rows || []).map((r, i) => `<tr>
        <td style="width:104px"><i style="display:inline-block;width:8px;height:8px;border-radius:2px;
          background:${tlColor(r, i)};margin-right:6px"></i>${esc(r.label)}</td>
        <td style="width:52px;text-align:right"><b>${r.sec}s</b></td>
        <td style="width:44px;text-align:right;color:var(--fg3)">${r.share}%</td>
        <td style="color:var(--fg3);font-size:12px">${esc(r.note || '')}</td>
      </tr>`).join('');
    const tlGap = (tl.rows || []).find(r => r.key === 'gap') || {};
    // P46：提交期十段明细。P45 已经把它随任务落盘、随详情返回，但页面上只用了一行
    // 文案——"体检 184ms"是结论，不是证据。这里摊成一条横条 + 一张小表：
    // 墙钟与 CPU 并排放，一眼能分出"在算"还是"在等"（这也是 P44 加 CPU 戳的目的）。
    const tlBoot = (tl.rows || []).find(r => r.key === 'boot') || {};
    const sm = tlBoot.submit_ms || {};
    const smCpu = tlBoot.submit_cpu_ms || {};
    const smKeys = Object.keys(sm);
    // P47：判定由后端给（.submit.json 里的 segments），前端只显示。
    // 老任务没有这个字段时，退回本地按同一组阈值算——阈值改了要两边一起改，
    // 所以新任务一律优先用后端那份。
    const smSrv = Array.isArray(tlBoot.submit_segments) ? tlBoot.submit_segments : [];
    const smCol = { 'cut 体检': '#e05a5a', '语音探测': '#c36bd8', '落库': '#f0b23a',
      '锁内查重与参数': '#8f7bff', '目录与占用': '#5fa8ff', '发响应': '#22c2a6' };
    const smTotal = smKeys.reduce((a, k) => a + Number(sm[k] || 0), 0) || 1;
    const smColor = (k) => smCol[k] || (/体检|预备/.test(k) ? '#e05a5a' : '#5b8cff');
    const smBar = (smSrv.length
      ? smSrv.filter(s => Number(s.ms) > 0).map(s => ({ k: s.label, v: Number(s.ms), sh: Number(s.share) }))
      : smKeys.filter(k => Number(sm[k]) > 0).map(k => ({ k, v: Number(sm[k]), sh: Number(sm[k]) / smTotal * 100 }))
    ).map(x => {
      const t = x.v < 1000 ? Math.round(x.v) + 'ms' : (x.v / 1000).toFixed(1) + 's';
      return `<i title="${esc(x.k)} ${t}"
        style="display:block;height:9px;width:${Math.max(x.sh, 0.6)}%;
        background:${smColor(x.k)}"></i>`;
    }).join('');
    const smFmt = (x) => (x < 1000 ? Math.round(x) + 'ms' : (x / 1000).toFixed(2) + 's');
    const smRows = (smSrv.length ? smSrv.map(s => ({ k: s.label, v: Number(s.ms || 0),
      c: Number(s.cpu_ms || 0), judge: s.verdict || '' }))
      : smKeys.map(k => {
        const v = Number(sm[k] || 0);
        const c = Number(smCpu[k] || 0);
        const pct = v > 0 ? c / v : 1;
        const judge = v < 30 ? '—'
          : (pct < 0.4 ? '在等 · CPU ' + Math.round(pct * 100) + '%'
            : (pct < 0.8 ? '半算半等 · CPU ' + Math.round(pct * 100) + '%' : '在算'));
        return { k, v, c, judge };
      })).map(x => {
      const warm = x.v >= 30 && /在等|半算/.test(x.judge);
      return `<tr>
        <td style="padding:3px 8px 3px 2px;color:var(--fg2)">${esc(x.k)}</td>
        <td style="padding:3px 8px;text-align:right;width:64px"><b>${smFmt(x.v)}</b></td>
        <td style="padding:3px 8px;text-align:right;width:64px;color:var(--fg3)">${Math.round(x.c)}ms</td>
        <td style="padding:3px 8px;font-size:12px;color:${warm ? 'var(--warn)' : 'var(--fg3)'}">${esc(x.judge)}</td>
      </tr>`;
    }).join('');
    const smHead = `<tr style="color:var(--fg4,#6b7280);font-size:11px">
        <td style="padding:0 8px 4px 2px">段</td>
        <td style="padding:0 8px 4px;text-align:right">墙钟</td>
        <td style="padding:0 8px 4px;text-align:right">CPU</td>
        <td style="padding:0 8px 4px">判定</td>
      </tr>`;
    const smBlock = smKeys.length ? `
      <details style="margin:10px 2px 0">
        <summary style="cursor:pointer;color:var(--fg3);font-size:12px;user-select:none">
          提交期明细 · ${smKeys.length} 段${tlBoot.submit_total_ms ? ' · 合计 ' + (tlBoot.submit_total_ms < 1000
            ? Math.round(tlBoot.submit_total_ms) + 'ms' : (tlBoot.submit_total_ms / 1000).toFixed(2) + 's') : ''}
          <span style="color:var(--fg4,#6b7280)">（点开看是哪一段贵：墙钟 / 本线程 CPU）</span>
        </summary>
        <div style="display:flex;gap:1px;height:9px;border-radius:4px;overflow:hidden;margin:8px 0 8px">${smBar}</div>
        <table style="width:100%;border-collapse:collapse;font-size:12px">${smHead}${smRows}</table>
      </details>` : '';
    // P49：「语音探测 1ms」到底是运气、缓存、还是预热过的，后端已经把答案写进
    // tl.warm（跟着任务落盘的预热快照）。页面只显示，不再自己猜一句安慰话。
    const tlWarm = (tl.warm && tl.warm.note) ? `<div style="margin:8px 2px 0;font-size:12px;
      color:${(tl.warm.state === 'done' && Number(tl.warm.voice_ms || 0) < 30) ? 'var(--ok)' : 'var(--warn)'}">
      <span style="opacity:.85">预热</span> · ${esc(tl.warm.note)}</div>` : '';
    tlBlock = `<div class="qc" style="margin-top:12px">
      <div class="qc-h">⏱ 时间去哪了<span class="hint">整条 ${tl.wall}s${tl.cut_sec
        ? ' · 切片本身 ' + tl.cut_sec + 's' : ''}${tl.submit_only ? ' · 只有提交期这一份证据' : ''}</span>
        <span class="grow"></span>
        <span>${(tlGap.sec || 0) > 1
          ? '<span class="warn">有 ' + tlGap.sec + 's 对不上（已单列）</span>'
          : (tl.residual > 1
            ? '<span class="bad">还有 ' + tl.residual + 's 没归类</span>'
            : '<span class="ok">逐段对得上</span>')}</span></div>
      <div style="display:flex;gap:1px;height:9px;border-radius:4px;overflow:hidden;margin:6px 0 8px">${tlBar}</div>
      <table style="width:100%;border-collapse:collapse;font-size:12px">${tlRows}</table>
      ${smBlock}
      ${tlWarm}
      <div class="meta-row" style="margin:8px 2px 0;font-size:12px;color:var(--fg3)">${esc(tl.note || '')}</div>
    </div>`;
  }
  return tlBlock;
}

function renderDetail(d) {
  const job = d.job, v = d.voice || {}, p = d.plan || {}, rep = d.report || {}, info = rep.info || {}, fin = d.final || {};
  const missing = (info.sub_coverage && info.sub_coverage.missing_cues) || [];
  const cueCount = (d.sentences || []).length;
  // 没有成片就没有"字幕烧进画面"这回事（P29）：第一版在这里照样打绿灯
  const shootOk = !fin.mp4_url ? '<span style="color:var(--fg3)">没出片，字幕无从校验</span>'
    : info.subtitles === false ? '<span class="bad">字幕未烧进画面</span>'
    : missing.length ? `<span class="bad">字幕缺 ${missing.length} 句</span>`
    : '<span class="ok">字幕已烧进画面</span>';

  const player = fin.mp4_url
    ? `<video class="player" id="player" controls preload="metadata" src="${esc(fin.mp4_url)}" poster="${esc(fin.mp4_url ? '' : '')}"></video>`
    : `<div class="card" style="margin:0;color:var(--fg3);font-size:12.5px">成片还没生成（任务${esc(job.status === 'running' ? '运行中' : '未跑完')}）。下方是已产出的中间件。</div>`;

  // P168：分镜条最多 60 张图，原来一次全请求。浏览器对同一域名的并发是 6 条，
  // 后面几十张排队，把"明细先出来"那点收益又吃回去了。加 lazy 之后只有进视口的
  // 那几张去取，其余滚到才取；decoding=async 是不让解码抢主线程（这页的滚动帧率
  // 本来就靠渲染，60 张同时 decode 会掉帧）。
  const strip = (d.shots || []).map(s => s.image_url ? `<figure data-t="${s.in}">
      <img src="${esc(s.image_url)}" alt="${esc(s.id)}" loading="lazy" decoding="async">
      <figcaption><span>${esc(s.id)}</span><span class="board-tag">${esc(s.board || s.prop)}</span></figcaption>
    </figure>` : '').join('');

  const rows = (d.sentences || []).map(s => `<tr data-t="${s.start}" data-shots="${esc((s.shots || []).join(','))}">
      <td class="n">${s.i}</td>
      <td class="t">${fmtT(s.start)} → ${fmtT(s.end)}</td>
      <td class="txt">${esc(s.text)}</td>
      <td class="sid">${esc((s.shots || []).join(' / ') || '—')}</td>
      <td class="n">${s.chars}</td>
    </tr>`).join('');

  const problems = (rep.problems || []).map(x => `<li>${esc(typeof x === 'string' ? x : JSON.stringify(x))}</li>`).join('');
  const warns = (rep.warnings || []).map(x => `<li>${esc(typeof x === 'string' ? x : JSON.stringify(x))}</li>`).join('');

  // 质检三项（P4）：覆盖率 / 音画偏差 / 静音占比。数值缺失时显示 —，不猜。
  const qc = d.checks || {};
  const qcOk = qc.ok === true;
  const pctCell = (v, unit, okText) => v === null || v === undefined
    ? '<span style="color:var(--fg3)">—</span>'
    : `<b>${typeof v === 'number' ? (Number.isInteger(v) ? v : v.toFixed(1)) : v}${unit}</b>`;
  const qcBlock = `
    <div class="qc ${qcOk ? 'ok' : (qc.ok === false ? 'bad' : '')}">
      <div class="qc-h">🧪 质检
        <span class="hint">${qc.at ? esc(qc.at) : ''}</span>
        <span class="grow"></span>
        <span>${qcOk ? '<span class="ok">通过</span>' : qc.ok === false ? '<span class="bad">未通过</span>' : '未跑'}</span>
      </div>
      <div class="qc-grid">
        <div><span class="k">字幕覆盖</span>${pctCell(qc.coverage_pct, '%')}${qc.missing_cues && qc.missing_cues.length ? `<span class="bad"> 缺 ${esc(qc.missing_cues.join('、'))}</span>` : ''}</div>
        <div><span class="k">音画偏差</span>${qc.av_drift_sec === null || qc.av_drift_sec === undefined ? '—' : `<b>${qc.av_drift_sec > 0 ? '+' : ''}${Number(qc.av_drift_sec).toFixed(3)}s</b>`}<span class="k"> ±${qc.av_tolerance || 0.15}s</span></div>
        <div><span class="k">静音占比</span>${pctCell(qc.silence_pct, '%')}${qc.silence_max_run ? `<span class="k"> 最长 ${Number(qc.silence_max_run).toFixed(1)}s</span>` : ''}</div>
        <div><span class="k">响度</span>${qc.lufs === null || qc.lufs === undefined ? '—' : `${Number(qc.lufs).toFixed(1)} LUFS`}<span class="k">${qc.tp === null || qc.tp === undefined ? '' : ' / ' + Number(qc.tp).toFixed(1) + ' dBTP'}</span></div>
        <div><span class="k">语速</span>${qc.cps ? `<b>${Number(qc.cps).toFixed(2)}</b> 字/秒` : '—'}</div>
        <div><span class="k">分镜</span>${qc.shots ? `${qc.shots.count} 镜 · ${Number(qc.shots.min).toFixed(1)}–${Number(qc.shots.max).toFixed(1)}s` : '—'}</div>
      </div>
      ${(() => {
        // P159：黑帧与声音起伏不进上面那张六列网格——真机上八格会把每列压到 168px，
        // 「黑帧 1.2s 最长 1.2s 判缺陷」被挤到隔壁格上（字是叠的）。这两项各占一行，
        // 长句有地方写，判缺陷/像一直嗡的红字也不必挤在格子里。
        const rows = [];
        if (qc.black_longest !== null && qc.black_longest !== undefined) {
          rows.push(`<div class="meta-row" style="margin-top:4px"><span class="k">黑帧</span><span>共 <b>${Number(qc.black_total || 0).toFixed(1)}s</b>，最长 <b>${Number(qc.black_longest).toFixed(1)}s</b>${Number(qc.black_longest) >= 0.8 ? ' <span class="bad">判缺陷（≥0.8s）</span>' : Number(qc.black_longest) >= 0.3 ? ' <span style="color:var(--warn)">几乎全黑</span>' : ' <span class="ok">没有全黑段</span>'}</span></div>`);
        }
        if (qc.zcr !== null && qc.zcr !== undefined) {
          rows.push(`<div class="meta-row"><span class="k">声音起伏</span><span>过零率 <b>${Number(qc.zcr).toFixed(3)}</b>${qc.hum ? ' <span class="bad">像一直嗡：有能量但没有语言起伏，多半是配乐盖住了旁白</span>' : ' <span class="ok">有起伏</span>'}</span></div>`);
        }
        if (qc.av_track_diff !== null && qc.av_track_diff !== undefined) {
          rows.push(`<div class="meta-row"><span class="k">两轨时长</span><span>画面与声音差 <b>${Number(qc.av_track_diff).toFixed(2)}s</b>${Math.abs(Number(qc.av_track_diff)) >= 0.35 ? ' <span class="bad">判缺陷（≥0.35s）</span>' : ' <span class="ok">在容差里</span>'}</span></div>`);
        }
        return rows.join('');
      })()}
      ${(() => {
        // P159 背景层：T4 一直会贴 art/<镜号>.png，但"这一版几镜带图"从没上过页面。
        // 没放素材时页面什么都不说，人只会以为"这片子本来就该这么素"。
        const art = qc.art || null;
        if (!art || !art.shots) return '';
        const n = art.n;
        const bare = (n === 0 || n === null || n === undefined);
        return `<div class="meta-row" style="margin-top:4px"><span class="k">背景层</span><span>${
          (n === null || n === undefined) ? '没跑 T4' : `${n}/${art.shots} 镜带底图`
        }${bare ? ' <span class="bad">这次没有插画素材：画面是纯色底</span><span style="color:var(--fg3)">（把图按镜号放进产出目录 art/ 就会贴上，压暗和对比度自动算）</span>' : ''}${
          art.fallback ? ` <span style="color:var(--warn)">· ${art.fallback} 镜压到最暗仍不够，已退纯色底</span>` : ''
        }${art.mode ? `<span style="color:var(--fg3)"> · 渲染通道 ${esc(art.mode)}</span>` : ''}</span></div>`;
      })()}
      <div class="meta-row" id="mediaBlock" style="margin-top:4px" data-jid="${esc(S.sel || '')}">
        <span class="k">体检账</span><span id="mediaRec" style="margin-left:6px">结论已落 final_checks.json；门限在 config/media_check.json，改完点右边按新门限量一遍（不重渲、不改报告）</span>
        <button class="ghost" type="button" id="mediaAgain"
          title="按现在门限重新量这条成片：只读成片、只写 final_checks.json，不重渲、不改报告">重新体检</button>
      </div>
      ${problems ? `<ul class="qc-list bad">${problems}</ul>` : ''}
      ${warns ? `<ul class="qc-list">${warns}</ul>` : ''}
    </div>`;

  $('detailHead').innerHTML = `
      <span class="t">🎙 ${esc(job.lane === 'talk' ? '图形口播' : job.lane)}</span>
      <span class="id">${esc(job.id)}</span>
      ${statusChip(job.status)}
      <button class="ghost" id="refillBtn" title="把这条的稿子、画幅、音色、模板、渲染通道填回上面的表单；只填不跑，改完你自己点生成">↻ 用这条的参数填表</button>
      <button class="ghost" id="recomputeTalkBtn" title="同目录、同稿子、同参数再出一遍，忽略已有 narration/voice/frames/final（改了语速音色却没重算时用它）">⟳ 忽略产物重算这条</button>
      <button class="close" onclick="LanesUI.close()">关闭</button>`;
  const rb = $('refillBtn');
  if (rb) rb.addEventListener('click', () => { refillFrom(d); close(); });
  const rtb = $('recomputeTalkBtn');
  if (rtb) rtb.addEventListener('click', () => { recomputeTalk(d); });

  $('detailBody').innerHTML = `
    <div class="d-grid">
      <div>
        ${player}
        <div class="kv">
          <span class="k">产出目录</span><span style="word-break:break-all">${esc(job.output || '—')}</span>
          <span class="k">数据来源</span><span>${d.snapshot
            ? '本次运行快照（' + esc(job.id) + '）'
            : '<span style="color:var(--warn,#e0a63a)">目录现状 —— 这条任务没有快照，下面显示的是目录里现在的文件</span>'}</span>
          <span class="k">语音</span><span>${esc(v.engine || '—')} · ${esc(v.voice || '—')} · ${esc(v.rate || '—')}</span>
          <span class="k">时长</span><span>${fin.duration ? fmtT(fin.duration) : (v.total_sec ? fmtT(v.total_sec) : '—')}${v.concat_drift ? ' · 拼接漂移 ' + Number(v.concat_drift).toFixed(3) + 's' : ''}</span>
          <span class="k">画幅 / 风格</span><span>${esc(p.ar || '—')} · ${esc(p.style_set || '—')}</span>
          ${job.art_n ? `<span class="k">插图</span><span>${job.art_n} 镜带背景 · 压暗 ${job.art_scrim != null
            ? Number(job.art_scrim).toFixed(2) : '—'}${job.art_auto === false ? '（固定）' : '（自适应）'}${job.art_fb > 0
            ? `　<span style="color:var(--warn,#e0a63a)">其中 ${job.art_fb} 镜压到最暗仍不够，已退回纯色底</span>` : ''}</span>` : ''}
          ${job.scene ? `<span class="k">氛围底</span><span>${job.scene.on
            ? '代码生成（光斑 + 颗粒 + 扫描线）· 强度 ' + Number(job.scene.strength != null ? job.scene.strength : 0.6).toFixed(2)
              + ' · 种子 ' + (job.scene.seed != null ? job.scene.seed : '—')
            : '<span style="color:var(--dim,#8b8f96)">本片关闭（纯色底 + 网格）</span>'}</span>` : ''}
          <span class="k">镜头</span><span>${recipeLine(d.req)}</span>
          <span class="k">提案</span><span>${proposalLine(d.proposal)}</span>
          <span class="k">规模</span><span>${cueCount} 句 → ${(d.shots || []).length} 个图板</span>
          <span class="k">字幕校验</span><span>${shootOk}</span>
          ${fin.mp4_url ? `<span class="k">成片</span><span>${fmtBytes(fin.mp4_bytes)} · <a href="${esc(fin.mp4_url)}" target="_blank">单独打开</a>${fin.mp4_stale
            ? `<span style="color:var(--warn,#e0a63a)"> 　盘上这份已换成 ${fmtBytes(fin.mp4_disk_bytes)}（后续运行覆盖过；下面播放器放的就是它）</span>` : ''}</span>` : ''}
        </div>
        ${(d.runs || []).length > 1 ? `<div class="meta-row" style="margin:10px 2px 0;font-size:12px;line-height:1.7;color:var(--fg3)">
          🕘 这个产出目录一共跑过 <b>${d.runs.length}</b> 次：${d.runs.map(x =>
            `${x.current ? '<b>' : ''}${esc(String(x.id || '').slice(0, 8))}${x.current ? '</b>' : ''}
             ${esc(String(x.at || '').slice(11, 19) || '—')} · ${x.shots || 0} 板${x.total_sec ? ' · ' + fmtT(x.total_sec) : ''}${x.resume ? ' · 续跑' : ''}${x.note ? ' · 「' + esc(String(x.note).slice(0, 16)) + '…」' : ''}`
          ).join('　|　')}
        </div>` : ''}
        ${reuseBlock(d.reuse)}
        ${diskBlock(d)}
        ${diffBlock(d.diff)}
        <div class="report">
          <div>${rep.at ? '校验时间 ' + esc(rep.at) : ''} ${rep.ok === true ? '<span class="ok">· 通过</span>' : rep.ok === false ? '<span class="bad">· 未通过</span>' : ''}</div>
          ${problems ? '<ul>' + problems + '</ul>' : ''}
        </div>
      </div>
      <div>
        <div class="card-h" style="margin:2px 0 6px">🎞 分镜（点缩略图跳转）</div>
        <div class="strip">${strip || '<span style="color:var(--fg3);font-size:12.5px">还没有帧图</span>'}</div>
      </div>
    </div>
    ${qcBlock}
    ${timelineBlock(d.timeline)}
    <div class="card-h" style="margin:16px 0 6px">🧾 句级时间轴 <span class="hint">点一行，播放器跳到该句起点</span></div>
    <div style="max-height:52vh;overflow:auto;border:1px solid var(--line);border-radius:8px">
      <table class="cues">
        <thead><tr><th style="width:44px">#</th><th style="width:150px">时间</th><th>句子</th><th style="width:96px">图板</th><th style="width:56px">字</th></tr></thead>
        <tbody>${rows || '<tr><td colspan="5" style="color:var(--fg3)">还没有句子</td></tr>'}</tbody>
      </table>
    </div>`;

  const playerEl = $('player');
  const seek = (t) => {
    if (!playerEl) return;
    try { playerEl.currentTime = Math.max(0, Number(t) || 0); playerEl.play && playerEl.play().catch(() => {}); } catch (e) {}
  };
  $('detailBody').querySelectorAll('table.cues tbody tr').forEach(tr => {
    tr.addEventListener('click', () => {
      $('detailBody').querySelectorAll('table.cues tbody tr').forEach(x => x.classList.remove('hit'));
      tr.classList.add('hit');
      seek(tr.dataset.t);
    });
  });
  $('detailBody').querySelectorAll('.strip figure').forEach(f => {
    f.addEventListener('click', () => seek(f.dataset.t));
  });
}

// ── 详情：拆片基线 ───────────────────────────────────
function renderReverseDetail(d) {
  const job = d.job || {}, src = d.src || {}, p = d.probe || {}, b = d.baseline || {};
  const st = p.shot_stats || {}, adv = b.advice || {}, cs = p.cut_sources || {};
  const num = (v, fb) => (v === null || v === undefined || v === '' ? (fb || '—') : v);
  const ratio = (v) => (v === null || v === undefined ? '—' : (Number(v) * 100).toFixed(1) + '%');

  const sheet = d.files && d.files.sheet_url
    ? `<div style="${SHEET_BOX}"><a href="${esc(d.files.sheet_url)}" target="_blank"><img src="${esc(d.files.sheet_url)}" alt="contact sheet"
         style="width:100%;display:block"></a></div>
       <div class="meta-row" style="margin:6px 2px 0">每镜抽 3 帧（10% / 50% / 90%）· ${SHEET_TIP}</div>`
    : `<div style="color:var(--fg3);font-size:12.5px">没有接触表（关掉了或还没跑完）</div>`;

  const cutRows = (p.cuts || []).slice(0, 24).map((c, i) => `<tr>
      <td class="n">${i + 1}</td>
      <td class="t">${Number(c.t).toFixed(2)}s</td>
      <td class="sid">${esc(c.src || '—')}${c.diff !== null && c.diff !== undefined ? ' · ' + c.diff : ''}</td>
    </tr>`).join('');

  const cmp = b.compare || null;
  // 模板名默认值：参考片名(无扩展名) + 均镜长 + 画幅，一眼能看出是哪条片子的节奏
  const tplSuggest = ((src.name || '参考片').replace(/\.[^.]+$/, '')
    + ' ' + (src.h > src.w ? '9:16' : '16:9')
    + ' ' + Number(st.avg || b.avg_shot_sec || 0).toFixed(2) + 's/镜');
  const cmpBlock = cmp ? `
    <div class="qc ${((cmp.problems || []).length) ? 'bad' : 'ok'}" style="margin-top:12px">
      <div class="qc-h">🔁 闭环比对 <span class="hint">${esc(cmp.against || '')}</span><span class="grow"></span>
        <span>${(cmp.problems || []).length ? '<span class="bad">' + cmp.problems.length + ' 项超阈值</span>' : '<span class="ok">四项在阈值内</span>'}</span></div>
      ${(cmp.problems || []).length ? '<ul class="qc-list bad">' + cmp.problems.map(x => '<li>' + esc(x) + '</li>').join('') + '</ul>' : ''}
    </div>` : '';

  // 步骤栏：续跑时"为什么重算"写在 step.stderr 上，原来只有 API 能看到，
  // 界面上是个黑盒。这里补一条，让"跳过了什么 / 为什么跳过"一眼可见。
  const stepMark = (x) => x === 'ok' || x === 'done' ? '✓'
    : x === 'running' ? '⟳' : x === 'skip' ? '·'
    : x === 'warn' ? '△' : x === 'cancelled' ? '⏹' : '✗';
  const stepCls = (x) => x === 'ok' || x === 'done' ? 'done' : x === 'running' ? 'running' : '';
  const stepSec = (x) => {
    if (!x.started_at || !x.finished_at) return '';
    const a = Date.parse(String(x.started_at).replace(' ', 'T'));
    const b = Date.parse(String(x.finished_at).replace(' ', 'T'));
    if (!isFinite(a) || !isFinite(b) || b < a) return '';
    return ((b - a) / 1000).toFixed(1) + 's';
  };
  const steps = job.steps || [];
  const stepBlock = steps.length ? `
    <div class="card-h" style="margin:16px 0 6px">🧾 步骤 <span class="hint">续跑时哪一步被沿用、哪一步重算，原因写在这一栏</span></div>
    <div class="steps">${steps.map(x => {
      const body = String(x.stdout || '').trim() || String(x.stderr || '').trim();
      const one = body.split('\n').filter(Boolean).join(' ');
      return `<div class="step ${stepCls(x.status)}">
          <span class="nm">${esc(x.name)}</span><span>${stepMark(x.status)}</span>
          <span class="ms">${esc(stepSec(x))}</span>
        </div>${one ? `<div class="meta-row" style="margin:0 0 8px 22px;font-size:12px;line-height:1.5;color:var(--fg3);word-break:break-all">${esc(one)}</div>` : ''}`;
    }).join('')}</div>` : '';

  $('detailHead').innerHTML = `
      <span class="t">🔍 拆片分析</span>
      <span class="id">${esc(job.id)}</span>
      ${statusChip(job.status)}
      <button class="ghost" id="refillRevBtn" title="把这条的参考片路径、切镜灵敏度、接触表镜数填回拆片表单；只填不跑">↻ 用这条的参数填表</button>
      <button class="ghost" id="recomputeBtn" title="同目录、同参考片、同旋钮再拆一次，忽略已有 probe.json / pace_baseline.json（改了灵敏度却没重算时用它）">⟳ 忽略产物重算这条</button>
      <button class="close" onclick="LanesUI.close()">关闭</button>`;
  const rrb = $('refillRevBtn');
  if (rrb) rrb.addEventListener('click', () => { refillReverse(d); close(); });
  const rcb = $('recomputeBtn');
  if (rcb) rcb.addEventListener('click', () => { recomputeReverse(d); });

  $('detailBody').innerHTML = `
    <div class="d-grid">
      <div>
        <div class="kv" style="margin-top:2px">
          <span class="k">参考片</span><span style="word-break:break-all">${esc(src.name || '—')}</span>
          <span class="k">完整路径</span><span style="word-break:break-all;font-size:12px;color:var(--fg3)">${esc(src.path || '—')}</span>
          <span class="k">规格</span><span>${num(src.w, 0)}×${num(src.h, 0)} · ${Number(src.total_sec || 0).toFixed(2)}s · ${Number(src.fps || 0).toFixed(1)}fps · 音轨${src.has_audio ? '有' : '无'}</span>
          <span class="k">字幕轨</span><span>${src.subtitle && src.subtitle.cues ? esc((src.subtitle.kind || '') + ' · ' + src.subtitle.cues + ' 条') : '无（语速留空）'}</span>
          <span class="k">产出目录</span><span style="word-break:break-all">${esc(job.output || '—')}</span>
          ${d.files && d.files.baseline_url ? `<span class="k">目录里的文件</span><span><a href="${esc(d.files.baseline_url)}" target="_blank">pace_baseline.json</a> · <a href="${esc(d.files.probe_url)}" target="_blank">probe.json</a></span>` : ''}
          <span class="k">数据来源</span><span>${d.snapshot
            ? '本次运行快照（' + esc((job || {}).id || '') + '）'
            : '<span style="color:var(--warn,#e0a63a)">目录现状 —— 这条任务没有快照，下面显示的是目录里现在的文件</span>'}</span>
        </div>
        ${(d.runs || []).length > 1 ? `<div class="meta-row" style="margin:10px 2px 0;font-size:12px;line-height:1.7;color:var(--fg3)">
          🕘 这个产出目录一共跑过 <b>${d.runs.length}</b> 次：${d.runs.map(x =>
            `${x.current ? '<b>' : ''}${esc(String(x.id || '').slice(0, 8))}${x.current ? '</b>' : ''}
             ${esc(String(x.at || '').slice(11, 19) || '—')} · ${x.shots || 0} 镜${x.resume ? ' · 续跑' : ''}`
          ).join('　|　')}
        </div>` : ''}
        ${reuseBlock(d.reuse)}
        ${diskBlock(d)}
        ${diffBlock(d.diff)}
        <div class="qc ok" style="margin-top:12px">
          <div class="qc-h">📐 节奏画像 <span class="hint">${esc(b.built_at || p.probed_at || '')}</span><span class="grow"></span>
            <span>${st.count || 0} 镜</span></div>
          <div class="qc-grid">
            <div><span class="k">片长</span><b>${Number(src.total_sec || 0).toFixed(2)}s</b></div>
            <div><span class="k">镜数</span><b>${st.count || 0}</b> 镜</div>
            <div><span class="k">均镜长</span><b>${Number(st.avg || 0).toFixed(2)}s</b><span class="k"> p10 ${Number(st.p10 || 0).toFixed(2)} / p90 ${Number(st.p90 || 0).toFixed(2)}</span></div>
            <div><span class="k">切点来源</span>scene ${cs.scene || 0} + 帧差 ${cs.diff || 0}</div>
            <div><span class="k">开场切点</span>${(p.cut_rate_per_10s || []).join(' / ') || '—'}<span class="k"> 每 10s</span></div>
            <div><span class="k">静音占比</span><b>${ratio((p.silence || {}).ratio)}</b>${(p.silence || {}).max_run ? '<span class="k"> 最长 ' + Number(p.silence.max_run).toFixed(2) + 's</span>' : ''}</div>
            <div><span class="k">响度</span>${(p.loudness || {}).lufs !== undefined && (p.loudness || {}).lufs !== null ? Number(p.loudness.lufs).toFixed(1) + ' LUFS' : '不可测'}${(p.loudness || {}).tp !== undefined && (p.loudness || {}).tp !== null ? ' / ' + Number(p.loudness.tp).toFixed(1) + ' dBTP' : ''}</div>
            <div><span class="k">语速</span>${(p.speech || {}).cps ? '<b>' + Number(p.speech.cps).toFixed(2) + '</b> 字/秒（' + p.speech.chars + ' 字）' : '—（无字幕）'}</div>
          </div>
        </div>
        <div class="qc" style="margin-top:12px">
          <div class="qc-h">🎛 建议参数 <span class="hint">talk 支路可直接用</span><span class="grow"></span>
            <input type="text" id="tplName" class="tpl-name" placeholder="模板名" value="${esc(tplSuggest)}">
            <button class="ghost" onclick="LanesUI.saveBaseline()">💾 存为模板</button>
            <button class="ghost" onclick="LanesUI.useBaseline()">↗ 用这份基线做口播</button></div>
          <div class="qc-grid">
            <div><span class="k">min_shot</span><b>${adv.min_shot !== undefined ? Number(adv.min_shot).toFixed(2) + 's' : '—'}</b></div>
            <div><span class="k">max_shot</span><b>${adv.max_shot !== undefined ? Number(adv.max_shot).toFixed(2) + 's' : '—'}</b></div>
            <div><span class="k">语速</span><b>${esc(adv.talk_rate || '—')}</b>${adv.talk_rate_source === 'baseline' ? '' : '<span class="k">（默认）</span>'}</div>
            <div><span class="k">响度目标</span><b>${adv.lufs_target !== undefined ? Number(adv.lufs_target).toFixed(1) + ' LUFS' : '—'}</b><span class="k"> 仅参考</span></div>
            <div><span class="k">前 3 秒切点</span><b>${adv.hook_cuts_3s !== undefined ? adv.hook_cuts_3s : '—'}</b></div>
            <div><span class="k">前 20 秒切点</span><b>${adv.hook_cuts_20s !== undefined ? adv.hook_cuts_20s : '—'}</b></div>
          </div>
        </div>
        ${cmpBlock}
      </div>
      <div>
        <div class="card-h" style="margin:2px 0 8px">🖼 三联帧接触表</div>
        ${sheet}
      </div>
    </div>
    <div class="card-h" style="margin:16px 0 6px">✂️ 切点表 <span class="hint">前 24 个；src=diff 是帧差命中，src=scene 是场景命中</span></div>
    <div style="max-height:42vh;overflow:auto;border:1px solid var(--line);border-radius:8px">
      <table class="cues">
        <thead><tr><th style="width:44px">#</th><th style="width:120px">时间</th><th>来源 / 帧差分</th></tr></thead>
        <tbody>${cutRows || '<tr><td colspan="3" style="color:var(--fg3)">还没有切点（可能是单镜长片，或阈值太高）</td></tr>'}</tbody>
      </table>
    </div>
    ${timelineBlock(d.timeline)}
    ${stepBlock}`;
}

// ── 明细：代码视频（P89）──────────────────────────────
// 这一支路的账只有三本：表（几镜、多长）/ 帧（真渲多少、复用多少）/ 成片（ffprobe 量到的时长）。
// 三本必须并排写，因为"表说 25.2s、片子里只有 20s"这种错，光看一个数永远发现不了。
// P137：旁白掉了之后人要做的事只有一件——把那一轨重做出来。可真实现场是
// "点开一条掉旁白的片子，不知道该怎么办"：既没有入口，也没人告诉他
// "重提一条要重渲全部帧、而画面一个像素都不会变"。所以旁白这一行挂两颗：
// 「只重合成旁白」走新口子（不重渲帧），「换个音色」把人送到表单那一格。
// 音色从表单读：这一格的含义就是"下次合成用哪个音色"，重混也用它。
function cvVoiceFixBtn(d) {
  const jid = String(((d || {}).job || {}).id || '');
  if (!jid) return '';
  const vEl = $('codevVoiceName');
  const v = vEl ? String(vEl.value || '').trim() : '';
  return '<span style="margin-left:10px">'
    + '<a href="javascript:void(0)" class="pv-seek"'
    + ' onclick="LanesUI.cvRemixVoice(\'' + esc(jid) + '\',event);return false"'
    + ' title="不重渲画面：把旁白这一轨重新合成，再和成片里的视频流装回同一个 mp4'
    + '（-c:v copy，画面零变化；三镜十五秒约十几秒）。' + (v ? '用表单里的音色 ' + esc(v) : '用默认音色')
    + '">只重合成旁白</a>'
    + '<a href="javascript:void(0)" class="pv-seek" style="margin-left:10px"'
    + ' onclick="LanesUI.cvFocusVoice();return false"'
    + ' title="滚到表单的「音色」那一格并选中它；改好再回来点「只重合成旁白」">换个音色</a>'
    + '</span>';
}

function cvFocusVoice() {
  const el = $('codevVoiceName');
  if (!el) return false;
  try { el.scrollIntoView({ block: 'center' }); } catch (e) { /* 老浏览器没有这个参数 */ }
  try { el.focus(); el.select(); } catch (e) { /* 同上 */ }
  try {
    const box = $('codevVoiceTryBox');
    if (box) {
      box.hidden = false;
      box.textContent = '音色就填在这一格（形如 zh-CN-YunxiNeural）。改好之后回到这条片子的详情，'
        + '点旁白那一行的「只重合成旁白」——画面不会重渲。';
      box.style.cssText = 'margin:-4px 0 10px;font-size:12px;color:var(--fg2)';
    }
  } catch (e) { /* 提示条不是必须的 */ }
  return true;
}

async function cvRemixVoice(jid, ev) {
  const a = (ev && (ev.currentTarget || ev.target)) || null;
  const host = a && a.parentNode ? a.parentNode : null;
  const setTip = function (txt, col) {
    if (!host) return;
    let t = host.querySelector('[data-cv-voice-tip]');
    if (!t) {
      t = document.createElement('span');
      t.setAttribute('data-cv-voice-tip', '1');
      t.style.cssText = 'display:block;margin-top:5px;font-size:12px';
      host.appendChild(t);
    }
    // P137：这条回执一次只该有一条。连点两次时前一次的「没成」还挂在别处，
    // 人就以为这次又失败了（真机上就是这样：后台其实已经合好了，页面还挂着上一条红字）。
    // 写之前把别处的同类条清掉，只留手上这一条。
    try {
      const all = host.ownerDocument
        ? host.ownerDocument.querySelectorAll('[data-cv-voice-tip]')
        : [];
      for (let i = 0; i < all.length; i++) {
        if (all[i] !== t && all[i].parentNode) all[i].parentNode.removeChild(all[i]);
      }
    } catch (e) { /* 清不掉也不影响写这一条 */ }
    t.textContent = txt || '';
    t.style.color = col || 'var(--fg2)';
  };
  const vEl = $('codevVoiceName'), rEl = $('codevVoiceRate');
  const body = {
    voice: vEl ? String(vEl.value || '').trim() : '',
    rate: rEl ? String(rEl.value || '').trim() : '',
  };
  setTip('正在重合成旁白（画面不重渲，这一步要跑语音引擎，几十秒内别关页面）…', 'var(--run)');
  try {
    const r = await fetch('/api/job/' + encodeURIComponent(jid) + '/codev/remix-voice', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const d = await r.json().catch(function () { return {}; });
    if (!r.ok || !d || !d.ok) {
      // P138：把 `kind` 带出来。语音引擎连不上和"重合成失败"是两件事：
      // 前者画面一个字节都没动、等网好了再点一次就行，后者得看片子。
      // 只留一句 message 的话，失败回执里这两种情况长得一样。
      const er = new Error((d && d.error) || ('HTTP ' + r.status));
      er.kind = (d && d.kind) || '';
      er.probe = (d && d.probe) || null;
      // P141：哪种不通、该做什么，后端现在一起给了。原来这一句只有引擎原话
      // （WinError 10054 之类），人看完还是不知道"等网"还是"改音色"。
      er.verdict = (d && d.verdict) || '';
      er.advice = (d && d.advice) || '';
      throw er;
    }
    // P137 修：这里原来借了 `nf()`，可它是下面详情表那个函数里的局部量，这一层根本看不见——
    // 真机上就炸成「没成：nf is not defined」，明明音轨已经合好了却报失败。
    // 这句话要说的是"成了"，就别为省两行把成功路径写成异常路径。
    const _sec = (d.speech_sec === null || d.speech_sec === undefined || d.speech_sec === '')
      ? '—' : Number(d.speech_sec).toFixed(2);
    const _ok = '旁白重合成好了：' + Number(d.lines_n || 0) + ' 句 / 人声 '
      + _sec + 's · ' + String(d.voice || '') + ' · 用时 '
      + Math.round(Number(d.ms || 0) / 1000) + 's · 成片 '
      + (Number(d.bytes_after || 0) / 1048576).toFixed(2) + ' MB'
      + (d.kept_prev ? '（上一版留在 final/prev/' + esc(d.kept_prev) + '）' : '');
    setTip(_ok, 'var(--ok)');
    // 这一次成了，那一行"上次没成"就该消失（不然下个人看到的还是旧的坏消息）
    // P143：账落盘了，所以这里走删一条的同一个口子（连短 id 那条一起清）。
    voxFailDrop(jid);
    // P137：紧接着这一行就 openDetail 重画详情，挂在旁白那一行下面的回执跟着一起没了——
    // 人点完只看见页面闪了一下，以为没成。所以再往页面顶那条提示里说一遍，它不随重画消失。
    try { jobNote(_ok); } catch (e) { /* 顶部条不在也不影响音轨已经换好 */ }
    try { await openDetail(jid, true); } catch (e) { /* 重画失败不影响已经做好的音轨 */ }
    // P138：换完这一版，下一个动作八成是"再换一个"。可音色那一格在页面另一头，
    // 详情重画之后人眼前只有成片。所以在顶部条那句话后面挂一颗「去改音色」：
    // 点它才把音色格推到眼前——不自动滚，是因为人刚看完成片，被拽走比找不到链接更难受。
    try {
      jobNote(_ok + '　· 要再换一个：改「音色」那一格，回来再点一次「只重合成旁白」',
        null, { label: '去改音色', run: function () { try { cvFocusVoice(); } catch (e3) { /* 没有那一格就算了 */ } } });
    } catch (e) { /* 顶部条不在，回执上面那条还在 */ }
  } catch (e) {
    // P138：语音引擎连不上 vs 重合成失败，得说成两件事。
    const _k = String((e && e.kind) || '');
    const _m = String((e && e.message) || e || '');
    const _vd = String((e && e.verdict) || '');
    const _adv = String((e && e.advice) || '');
    const _bad = _k === 'engine_offline'
      ? ('网络不通，不是片子的问题：' + _m
         + (_vd ? '　· 结论：' + _vd : '')
         + (_adv ? '　· 怎么办：' + _adv : ''))
      : ('没成：' + _m);
    setTip(_bad, 'var(--bad)');
    try { jobNote(_bad, 'bad'); } catch (e2) { /* 同上 */ }
    // P142：这句话也得留在详情里。顶部提示条一刷新就没了，而"上次为什么没成"
    // 恰恰是下次进来第一个要问的。只留这一条任务的一条，不攒账（探活账已经有历史）。
    // P143：账落盘，刷新之后还在。
    if (!S.voxFail) voxFailLoad();
    S.voxFail[String(jid)] = {
      at: voxFailNow(),
      bad: (_k === 'engine_offline' ? '语音引擎没通（不是片子的问题）' : '重合成没成'),
      verdict: _vd, advice: _adv, msg: _m,
    };
    voxFailSave();
    // 失败也要重画一次详情：那一行「上次没成」就是在这时候才被画出来的。
    // 不重画的话，人看见的是旧的旁白格，得自己再点开一次才看得到原因。
    try { await openDetail(jid, true); } catch (e3) { /* 详情打不开也不影响回执已给出 */ }
  }
}

