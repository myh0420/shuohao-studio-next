/* lanes_07_listtime.js — 支路工作台第 7/12 片（P192 从 lanes.js 单 IIFE 切出）
 *
 * 职责：耗时段：逐支路差、窗口挪期、预热权重曲线
 * 原行号：L6884-L7858（lanes.js 13803 行，切前快照在 archive/2027-01-02_p192/）
 *
 * 为什么是平铺而不是命名空间：P192 拍板「继续全局平铺，靠 <script> 顺序」。
 * 本片里的 function / const / let 都在 script 顶层，跨片共享全局词法环境；
 * 因此：
 *   1) 本片必须排在 lanes.html 里第 7 个（前一片之后、后一片之前），顺序不能换；
 *   2) 片内不要再包 IIFE —— 包了就把后面的片挡在外面了；
 *   3) 片与片之间不要出现同名顶层声明（重复 const/let 会直接 SyntaxError）。
 * 判据：scripts/check_js_parts.py 校验「拼接等价 + 无重名 + HTML 顺序一致」。
 */
'use strict';

function ltLaneHistHtml(lane, hist, at) {
  const ln = String(lane || '');
  const rows = ltLaneHistRows(ln, hist, at);
  if (!rows.length) return '';
  // P155：这块要报一个毫秒读数（手上带的"这期到底多慢"）。
  // 原先这里靠 ltLanesDiffHtml 里的局部 fmt 借不到（各自的函数域），一用就抛异常，
  // 整个「近 5 期」都出不来——所以就地定一份，口径与其它几处一致。
  const fmt = function (v) { return v >= 1000 ? (v / 1000).toFixed(2) + ' 秒' : Math.round(v) + 'ms'; };
  const cur = String(at || '');
  // P152：这一行差多少要跟"这一期"比，所以先把这一期这一路的读数取出来。
  const curOne = (function () {
    if (!cur) return null;
    const h = (Array.isArray(hist) ? hist : []).filter(function (x) {
      return String((x && x.at) || '') === cur;
    })[0];
    if (!h) return null;
    return ((h.rows || []).filter(function (x) { return x && x.lane === ln; })[0]) || null;
  })();
  // P151：名单里每一行也能点——点了就地摊开"这一期各支路原始读数"。
  // 原来这一层只负责"列出来"，想看某一期的细节还得回上面那张表去找那一行。
  // P153：这一路的"平常"（历次冷读中位数）算一次，标在块标题上，行尾只说倍数。
  const normMs = ltNormMs(hist, ln);
  const normN = ltNormN(hist, ln);
  const body = rows.map(function (r) {
    const isCur = String(r.at) === cur;
    // P152：每行末尾直接与"就是这一期"比一下（这一期那一行自己不比）。
    // P153：再补一句它是这一路平常的几倍——"比这一期慢"只说明相对这一期，
    // 说不出"这一路本来就这个量级吗"。
    const vs = isCur ? '' : ltVsCurTxt(r.one, curOne);
    const vsn = isCur ? '' : ltVsNormTxt(r.one, normMs);
    // P157：这一期那一行要在五行里一眼认出来。原来只在行尾缀一句「（就是这一期）」，
    // 五行长度不一，得一行行读到底才找得到。行首加一个金点、左侧带一道金边，
    // 竖着扫一遍就看得出它在第几行。
    return '<div data-ltlaneat="' + esc(r.at) + '" style="cursor:pointer'
      + (isCur ? ';color:var(--fg1);border-left:2px solid var(--gold);padding-left:5px;margin-left:-7px'
        : '') + '"'
      + (isCur ? ' data-ltcur="1"' : '')
      + ' title="点一下就地摊开这一期各支路原始读数（冷/热、条数、体积）">'
      + (isCur ? '<span style="color:var(--gold)">●</span> ' : '')
      + ltCmpPinsHtml(r.at) + r.txt
      + (isCur ? '　<span style="color:var(--gold)">这一期</span>' : '')
      + (vs ? '　<span style="color:var(--fg4)">' + esc(vs) + '</span>' : '')
      + (vsn ? '　<span style="color:var(--fg4)">' + esc(vsn) + '</span>' : '') + '</div>';
  }).join('');
  // 逐期账的老行只有冷读，热与条数都在最新那一份整行里。「热 —」占多数时得说一句，
  // 否则人以为这几趟的热读都没量到。
  const nHot = rows.filter(function (r) {
    return (hist || []).some(function (x) {
      return String((x && x.at) || '') === r.at && ltHasKey(x, 'hot_ms');
    });
  }).length;
  const hotNote = nHot === 0
    ? '这几期是逐期账的老行，只记了冷读（热与条数只在最新那一份整行里）；'
    : (nHot < rows.length
      ? '带「热 —」的那几行是逐期账的老行：热与条数只在最新那一份整行里记；'
      : '');
  const cmpTxt = ltCmpTxt(ln, hist, ltCmpAt[0], ltCmpAt[1], ltCmpAt[2], ltCmpAt[3]);
  // P154：块尾点名"最慢是哪一期"之后给一颗手，点一下直接把它钉进对比；
  // 已经在对比里就不再给手（免得看着能点、点下去是取消，反着来）。
  // 这颗手取的是**整份账里**这一路最慢的那一期（见 ltCmpSlowest 的注释）：
  // 块尾那句只讲已选这几期，两句话不是一回事，所以文案里把"全账"写出来。
  const slowAt = (typeof ltCmpSlowest === 'function') ? ltCmpSlowest(ln, hist) : '';
  // P155：手上带读数。只说「全账最慢那期（10:31:32）」看不出多慢，
  // 带上「· 16.64 秒」才知道这一钉值不值。
  const slowCold = slowAt ? ltColdOf(ln, hist, slowAt) : 0;
  const slowTag = slowAt
    ? (esc(String(slowAt).replace(/^\d{4}-/, '')) + (slowCold > 0 ? ' · ' + esc(fmt(slowCold)) : ''))
    : '';
  const slowHand = !slowAt ? ''
    : (ltCmpAt.indexOf(slowAt) >= 0
      ? '<div style="margin-top:2px;color:var(--fg4)">全账最慢那期（'
        + slowTag + '）已经在对比里了</div>'
      : '<div style="margin-top:2px"><a href="javascript:void(0)" data-ltslowat="' + esc(slowAt) + '"'
        + ' style="color:var(--gold)"'
        + ' title="把整份账里最慢那一期直接钉进对比，块尾那句话跟着重算">'
        + '把全账最慢那期（' + slowTag + '）钉进对比</a></div>');
  // P157：这块的窗口是"这一期 + 往前 4 期"（见 ltLaneHistRows），所以它未必是"最近 5 期"——
  // 从「全账最慢那期」点进来时，这一期之后往往还有好几期没列在这里。
  // 标题一律写「最近 5 期」会让人以为这就是最新的五趟，把新出现的慢漏过去。
  // 同理，顶上那句也不能再说"最近一期"——它只是这一段最上面那一行。
  // P158：这一块原来钉死在"这一期"上——报一句「后面还有 7 期没列在这」就完了，
  // 给了数不给路。现在块自己能顺着时序左右挪：往旧一期 / 往新一期各一颗手，
  // 挪过去就重画这一块（不换屏、不切支路），标题里的"这一段"跟着换。
  const scope = (function () {
    if (!cur) return { newerN: 0, nextAt: '', prevAt: '' };
    const all = (Array.isArray(hist) ? hist : []).filter(function (x) {
      return ((x && x.rows) || []).some(function (r) { return r && r.lane === ln; });
    });
    const i = all.findIndex(function (x) { return String((x && x.at) || '') === cur; });
    if (i < 0) return { newerN: 0, nextAt: '', prevAt: '' };
    return {
      newerN: all.length - i - 1,
      nextAt: (i + 1 < all.length) ? String((all[i + 1] && all[i + 1].at) || '') : '',
      prevAt: (i > 0) ? String((all[i - 1] && all[i - 1].at) || '') : '',
    };
  })();
  const newerN = scope.newerN;
  const nextAt = scope.nextAt;
  const prevAt = scope.prevAt;
  // P156：顶上先给一句"最近一次比平常差多少"。原来要靠人把每行尾的倍数扫一遍、
  const newNote = (function () {
    const top = rows[0];
    if (!top || !(normMs > 0)) return '';
    const v = Number(top.one && top.one.cold_ms) || 0;
    if (!(v > 0)) return '';
    const r = Math.max(v, normMs) / Math.min(v, normMs);
    const short0 = function (s) { return String(s || '').replace(/^\d{4}-/, ''); };
    const topWord = (newerN > 0 ? '这一段最新一期' : '最近一期');
    if (!(r >= 1.2)) return topWord + '（' + short0(top.at) + ' 冷 ' + fmt(v) + '）和这一路平常差不多';
    return topWord + '（' + short0(top.at) + ' 冷 ' + fmt(v) + '）比平常'
      + (v > normMs ? '慢 ' : '快 ') + fmt(Math.abs(v - normMs))
      + '（' + r.toFixed(1) + ' 倍）';
  })();
  const headScope = newerN > 0
    ? ('这一段 ' + rows.length + ' 期（这一期 + 往前最多 4 期；这一期之后还有 ' + newerN + ' 期没列在这）')
    : ('这一路最近 ' + rows.length + ' 期（越新在上'
      + (rows.length < 5 ? '；账里这一路就这些期' : '') + '）');
  return '<div style="margin:3px 0 2px 14px;padding:5px 8px;border-left:2px dashed var(--line2);'
    + 'font-size:12px;color:var(--fg3);line-height:1.6">'
    + '<div style="color:var(--fg2);margin-bottom:2px">「' + esc(laneName(ln)) + '」' + esc(headScope)
    + (normMs > 0 ? '；这一路平常 ' + (normMs >= 1000 ? (normMs / 1000).toFixed(2) + ' 秒' : Math.round(normMs) + 'ms')
      + '（历次中位数，' + normN + ' 期' + (normN < 5 ? '；才这么几期，别当准数' : '') + '）' : '')
    + (prevAt ? '　<a href="javascript:void(0)" data-ltgoat="' + esc(prevAt) + '"'
      + ' style="color:var(--gold);text-decoration:underline dotted;font-size:11px"'
      + ' title="把这一块挪到更旧的那一期（顺着时序往回走，不用回上面那张表重找）">往旧一期（'
      + esc(String(prevAt).replace(/^\d{4}-/, '')) + '）</a>' : '')
    + (nextAt ? '　<a href="javascript:void(0)" data-ltgoat="' + esc(nextAt) + '"'
      + ' style="color:var(--gold);text-decoration:underline dotted;font-size:11px"'
      + ' title="把这一块挪到更新的一期（顺着时序往后走，不用回上面那张表重找）">往新一期（'
      + esc(String(nextAt).replace(/^\d{4}-/, '')) + '）</a>' : '')
    + '：</div>'
    + (newNote ? '<div style="color:var(--fg4)">' + esc(newNote) + '</div>' : '')
    + body
    + '<div data-ltcmprow="1" style="margin-top:3px;color:var(--gold)">' + esc(cmpTxt) + '</div>'
    + slowHand
    + '<div style="margin-top:3px;color:var(--fg4)">' + hotNote
    + '这一期是突然坏的还是一直这么慢，看这几行比看一句「4.4 倍」准；'
    + '行能点（就地摊开那一期）；左边「对比」选两期出差值，选到三四期就看走势。再点「近 5 期」收起。</div></div>';
}
// 块里的三颗钉子：左侧「对比」、行本身（摊开该期读数）、外层的「近 5 期」退出。
// 每次重画都得重绑——不绑的话看着能点、点了没反应。
function ltWireLaneHist(box) {
  if (!box || !box.querySelectorAll) return 0;
  let n = 0;
  box.querySelectorAll('[data-ltcmp]').forEach(function (a) {
    a.onclick = function (ev) {
      if (ev && ev.stopPropagation) ev.stopPropagation();
      ltCmpPick(String(a.dataset.ltcmp || ''), box);
      return false;
    };
    n += 1;
  });
  box.querySelectorAll('[data-ltlaneat]').forEach(function (div) {
    div.onclick = function (ev) {
      if (ev && ev.stopPropagation) ev.stopPropagation();
      ltHistAtPick(String(div.dataset.ltlaneat || ''), div);
      return false;
    };
    n += 1;
  });
  // P154：块尾那颗「把最慢那期钉进对比」
  box.querySelectorAll('[data-ltslowat]').forEach(function (a) {
    a.onclick = function (ev) {
      if (ev && ev.stopPropagation) ev.stopPropagation();
      ltSlowPin(String(a.dataset.ltslowat || ''), box);
      return false;
    };
    n += 1;
  });
  // P158：标题行那两颗「往旧一期 / 往新一期」。这一块自己挪，不换屏、不切支路。
  box.querySelectorAll('[data-ltgoat]').forEach(function (a) {
    a.onclick = function (ev) {
      if (ev && ev.stopPropagation) ev.stopPropagation();
      ltHistShiftTo(String(a.dataset.ltgoat || ''), a);
      return false;
    };
    n += 1;
  });
  return n;
}
// P158：把「这一路这一段 N 期」的窗口顺着时序挪一期（往旧或往新，由传进来的期号决定）。
// 原来标题只报「后面还有 7 期没列在这」，给了数却不给路——人要么回上面那张表重找一行，
// 要么干脆放弃。
function ltHistShiftTo(at, el) {
  const at2 = String(at || '');
  const box = (el && el.closest) ? (el.closest('.lt-lane-hist') || el.closest('.lt-hist-at')) : null;
  if (!box || !at2) return '';
  const lane = String(box.dataset.lane || '');
  if (box.classList && box.classList.contains('lt-hist-at')) {
    jobNote('到了这一段最后了；再往后请回上面那张表点那一期。', 'warn');
    return '';
  }
  const old = box.querySelector('.lt-hist-at');
  if (old && old.remove) old.remove();
  box.dataset.at = at2;
  box.innerHTML = ltLaneHistHtml(lane, (S.ltDoc || {}).history, at2);
  ltWireLaneHist(box);
  jobNote('这一块挪到 ' + at2.replace(/^\d{4}-/, '') + ' 这一期了。', 'ok');
  return at2;
}
// 选中/取消一期：手上有几期就比几期，满了（4 期）再点就把最早选的那期挤掉
// （比逼人先取消更省事）。
function ltCmpSel() { return ltCmpAt.slice(); }
function ltCmpPick(at, box) {
  const a = String(at || '');
  if (!a || !box) return ltCmpAt.slice();
  const i = ltCmpAt.indexOf(a);
  if (i >= 0) ltCmpAt.splice(i, 1);
  else {
    ltCmpAt.push(a);
    if (ltCmpAt.length > LT_CMP_MAX) ltCmpAt.shift();
  }
  box.innerHTML = ltLaneHistHtml(box.dataset.lane, (S.ltDoc || {}).history, String(box.dataset.at || ''));
  ltWireLaneHist(box);
  return ltCmpAt.slice();
}
// 「近 5 期」里某一期也能点：就地在这行下面摊开那一期各支路原始读数，不换屏、不切支路。
function ltHistAtPick(at, rowEl) {
  const row = rowEl && rowEl.closest ? rowEl.closest('div') : rowEl;
  const a = String(at || '');
  if (!row || !row.parentNode || !a) return '';
  const old = row.nextElementSibling;
  const isMine = !!(old && String(old.className || '').indexOf('lt-hist-at') >= 0);
  const wasSame = !!(isMine && String(old.dataset.at || '') === a && !old.hidden);
  if (isMine) old.remove();
  if (wasSame) return '';
  // P154：摊开某一期时，顺带把"这一期与那一期逐支路差多少"铺在下面。
  // 一期一期摊的结果是"各期各支路都对上了哪些数"，可人真正想知道的是
  // "这一期比那一期，是哪条支路在拖"——那要两条放在一起看，单摊一期看不出来。
  const hostBox = rowEl && rowEl.closest ? rowEl.closest('.lt-lane-hist') : null;
  const curAt = hostBox ? String(hostBox.dataset.at || '') : '';
  const html = ltRowDetailHtml((S.ltDoc || {}).history, a) + ltLanesDiffHtml((S.ltDoc || {}).history, a, curAt);
  if (!html) {
    jobNote('「' + a.replace(/^\d{4}-/, '') + '」这一期在账里找不到了，摊不开。', 'warn');
    return '';
  }
  const box = document.createElement('div');
  box.className = 'lt-hist-at';
  box.dataset.at = a;
  // P157：摊开时按"记住的那个视图"摆。只看变慢的，就直接只留慢的那几行，
  // 手也写成开态——不必每换一期再按一次。
  box.dataset.diffonly = ltDiffOnlyOn() ? '1' : '0';
  box.innerHTML = html;
  if (box.dataset.diffonly === '1') ltApplyDiffOnly(box, true);
  row.parentNode.insertBefore(box, row.nextSibling);
  // 块里也有支路名钉子：这里只绑切支路那一路，不再套一层「近 5 期」（会套娃）。
  if (box.querySelectorAll) {
    box.querySelectorAll('[data-ltsetlane]').forEach(function (x) {
      x.onclick = function (ev) {
        if (ev && ev.stopPropagation) ev.stopPropagation();
        ltLanePick(String(x.dataset.ltsetlane || ''));
        return false;
      };
    });
    // P155：「只看变慢的」那颗手
    box.querySelectorAll('[data-ltdiffonly]').forEach(function (x) {
      x.onclick = function (ev) {
        if (ev && ev.stopPropagation) ev.stopPropagation();
        ltDiffOnlyToggle(x);
        return false;
      };
    });
  }
  return a;
}
// P154：两期并排的"逐支路差"。两期的账里都只有 lane + 冷读，所以只比冷读；
// 哪条支路一变慢就在这一行显出来，不必两期来回摊。
function ltLanesDiffHtml(hist, atOld, atCur) {
  const hs = Array.isArray(hist) ? hist : [];
  const O = String(atOld || ''), C = String(atCur || '');
  if (!O || !C || O === C) return '';
  const pick = function (at) {
    const h = hs.filter(function (x) { return String((x && x.at) || '') === at; })[0];
    if (!h) return null;
    const m = {};
    (h.rows || []).forEach(function (r) {
      if (r && r.lane) m[String(r.lane)] = Number(r.cold_ms) || 0;
    });
    return m;
  };
  const o = pick(O), c = pick(C);
  if (!o || !c) return '';
  const fmt = function (v) { return v >= 1000 ? (v / 1000).toFixed(2) + ' 秒' : Math.round(v) + 'ms'; };
  const names = Object.keys(o).concat(Object.keys(c)).filter(function (v, i, a) {
    return a.indexOf(v) === i;
  });
  const line = [];
  let nSlow = 0;
  // P157：一句「有一期没记读数」说不清是哪一期没跑。这一期没跑和对比那期没跑，
  // 要办的事完全不同（一个是"这一支这一趟还没跑"，一个是"那期它压根没进账"）。
  // 分行说清方向，标题再给一份名单——扫一眼就知道缺的是哪几支。
  const missCur = [], missOld = [];
  names.forEach(function (ln) {
    const a = Number(o[ln]) || 0, b = Number(c[ln]) || 0;
    if (!(a > 0) && !(b > 0)) return;
    const title = (typeof LANE_TITLE !== 'undefined' && LANE_TITLE[ln]) ? LANE_TITLE[ln] : ln;
    // P156：排序要用到"慢了多少"，所以每行把数一起带上。
    // 汇总那行（全部 / all）单算一类：它永远压最后，也不算进"几条支路变慢"——
    // 它跟着慢是那几条的结果，混进计数里会让人以为有六条支路都在涨。
    const sum = (title === '全部' || String(ln) === 'all');
    if (!(a > 0) || !(b > 0)) {
      const noCur = !(b > 0), noOld = !(a > 0);
      if (noCur) missCur.push(title); else missOld.push(title);
      const missTxt = sum
        ? ('「' + title + '」有一期没记读数（' + (a > 0 ? fmt(a) : '—') + ' → '
          + (b > 0 ? fmt(b) : '—') + '）')
        : ('「' + title + '」' + (noCur
          ? ('这一期没跑（对比那期 ' + fmt(a) + '，这一期没读数），没法比')
          : ('对比那期没跑（这一期 ' + fmt(b) + '，那期没读数），没法比')));
      line.push({ k: sum ? 'sum' : 'miss', ln: ln, sum: sum, d: 0, ad: Math.abs(b - a),
        // P158：知道"这一期没跑"之后，下一个动作往往是切过去重跑一遍。名字单独挂一颗手，
        // 点了就切支路（走的是块里现成的 data-ltsetlane 那一路，不另开机制）。
        h: esc(missTxt) + (sum ? '' : ' <a href="javascript:void(0)" data-ltsetlane="' + esc(ln) + '"'
          + ' style="color:var(--gold);margin-left:6px;text-decoration:underline dotted;font-size:11px"'
          + ' title="切到「' + esc(title) + '」支路，看这一路最近怎么样">去这一路看看</a>'),
        t: missTxt });
      return;
    }
    const d = b - a, ad = Math.abs(d);
    const r = Math.max(a, b) / Math.min(a, b);
    // P158：门槛跟页签小点共用一份（LT_SLOW_MS / LT_SLOW_RT）。上一批这里是
    // 「涨过半毫秒就算慢」，于是真机上「63ms → 66ms，慢 2ms」也被摆进变慢组，
    // 跟页签上"没有一支变慢"的结论对着打。慢一点点但不到门槛的，单列一档说清楚，
    // 读数照写——不是把数藏起来，是不把它叫作"变慢"。
    const slow = d > LT_SLOW_MS && r >= LT_SLOW_RT;
    const tiny = !slow && d > 0 && ad > 0.5;
    if (slow && !sum) nSlow += 1;
    // P158：不做"变慢"的原因有两种，别混成一句：涨得不够（80ms 在秒级支路上不算事）、
    // 或者倍数不够（800→880 涨了 80ms，但只有 1.1 倍）。说清是哪一条没到。
    const tinyWhy = (d <= LT_SLOW_MS)
      ? ('涨得不够 ' + LT_SLOW_MS + 'ms')
      : ('倍数只有 ' + r.toFixed(1) + '，不到 ' + LT_SLOW_RT + ' 倍');
    line.push({ k: sum ? 'sum' : (slow ? 'slow' : (tiny ? 'tiny' : (ad <= 0.5 ? 'same' : 'fast'))),
      ln: ln, sum: sum, d: d, ad: ad,
      t: '「' + title + '」' + fmt(a) + ' → ' + fmt(b) + '，这一期'
        + (ad <= 0.5 ? '一样' : ((d > 0 ? '慢 ' : '快 ') + fmt(ad)
          + (r >= LT_SLOW_RT ? '（' + r.toFixed(1) + ' 倍）' : '')))
        + (tiny ? '（' + tinyWhy + '，不算变慢）' : '') });
  });
  if (!line.length) return '';
  // P156：变慢的排最前。原来按账里的支路顺序铺，最该看的那几条夹在中间，
  // 得一行一行扫过去才找得到。现在按"慢多少"倒序：slow → 一期没记读数 → 一样 → 快，
  // 组内都按变动幅度从大到小；末尾那行「全部」永远压在最后（它是汇总，不该插在中间）。
  // P158：判"变慢"的门槛收口之后，多出「慢了一点、不到门槛」这一档：
  // 它不该跟"快"排在一起（读数是在涨的），也不该进变慢组（结论会跟页签打起来）。
  // 单独一档，排在变慢与缺读数之后、一样与快之前。
  const rank = { slow: 1, miss: 2, tiny: 3, same: 4, fast: 5, sum: 9 };
  line.sort(function (x, y) {
    if (!!x.sum !== !!y.sum) return x.sum ? 1 : -1;
    const rx = rank[x.k] || 9, ry = rank[y.k] || 9;
    if (rx !== ry) return rx - ry;
    return (Number(y.ad) || 0) - (Number(x.ad) || 0);
  });
  const nOther = line.length - nSlow - line.filter(function (x) { return !!x.sum; }).length;
  // P155：六条支路里最该看的是变慢那几条，全铺开时得先从别的行里挑出来。
  // 每行带 data-ltdiffrow，标题行给一颗手，点了就地收起不变慢的行（不重画、不动对比）。
  // P156：手上把"还剩几条没收着"一起报出来——只写「只看变慢的」时，
  // 人不知道收起来的那几行是几条、也不知道它们是不是真没事。
  const onlyHand = nSlow > 0
    ? '<a href="javascript:void(0)" data-ltdiffonly="1" style="color:var(--gold);margin-left:6px"'
      + ' title="只留变慢的那几条，其余先收着；再点一下都看回来">只看变慢的（' + nSlow + ' 条'
      + (nOther > 0 ? '，另 ' + nOther + ' 条先收着' : '') + '）</a>'
    : '';
  // P157：缺读数的那几支点名。原来只在各自行里说「有一期没记读数」，
  // 标题上一句都没有，人得点进去逐行找才知道这一期漏跑了哪几支。
  const missNote = (missCur.length || missOld.length)
    ? ('<span style="color:var(--fg4);margin-left:6px">'
      + (missCur.length ? '（这一期没跑：' + esc(missCur.join('、')) + '）' : '')
      + (missOld.length ? '（对比那期没跑：' + esc(missOld.join('、')) + '）' : '')
      + '</span>')
    : '';
  return '<div style="margin-top:3px;padding-top:3px;border-top:1px dashed var(--line2);color:var(--fg3)">'
    + '<div>与这一期（' + esc(C.replace(/^\d{4}-/, '')) + '）逐支路比，共 ' + line.length
    + ' 条' + (nSlow ? '、其中 ' + nSlow + ' 条变慢' : '') + '：' + onlyHand + missNote + '</div>'
    + line.map(function (x) {
      // P158：缺读数那几行带一颗「去这一路看看」的手，所以这一格允许塞可信 HTML（x.h 自己 esc 过）。
      return '<div data-ltdiffrow="' + x.k + '" style="margin-top:2px">'
        + (x.h != null ? x.h : esc(x.t)) + '</div>';
    }).join('')
    + '</div>';
}
// P155：那颗手的动作——只改这一块的显示，不重算、不动已选的对比期。
// P157：这个视图原来只管眼前这一段：切去别的支路、或翻回来重开一次，就都回到「看全部」。
// 人一旦决定只看变慢的，往往要在几条支路上连着看几趟，每换一屏都要重新按一下那颗手。
// 现在按本地存储记住（`lanes.diffonly`），下次摊开哪一期都还是这个视图。
const LT_DIFFONLY_KEY = 'lanes.diffonly';
let ltDiffOnlyState = null;
function ltDiffOnlyOn() {
  if (typeof ltDiffOnlyState === 'boolean') return ltDiffOnlyState;
  let v = false;
  try { v = localStorage.getItem(LT_DIFFONLY_KEY) === '1'; } catch (e) { v = false; }
  ltDiffOnlyState = v;
  return v;
}
function ltDiffOnlySave(on) {
  ltDiffOnlyState = !!on;
  try { localStorage.setItem(LT_DIFFONLY_KEY, on ? '1' : '0'); } catch (e) { /* 私窗口存不了就只在本页有效 */ }
  return ltDiffOnlyState;
}
// 收行 + 改手文案，一份口径三处共用（按手、重画后恢复、摊开新一期时恢复）。
function ltApplyDiffOnly(box, quiet) {
  if (!box || !box.querySelectorAll) return null;
  const on = String(box.dataset.diffonly || '') === '1';
  const rows = Array.prototype.slice.call(box.querySelectorAll('[data-ltdiffrow]'));
  let hidden = 0;
  rows.forEach(function (r) {
    const k = String(r.dataset.ltdiffrow || '');
    // P156：汇总那行（sum）永远留着——它跟着慢是上面几条的结果，收起来等于把总账藏了。
    const keepRow = (k === 'slow' || k === 'sum');
    // on 现在就是"这一刻是不是只看变慢的"（dataset 由调用方先定好），
    // 所以收行与手文案都直接按 on 走，不要再当成"点之前的旧状态"。
    r.hidden = on ? !keepRow : false;
    if (on && !keepRow) hidden += 1;
  });
  // P156：翻回来之后，手上要把"还有几条收着"说清——不然「看全部」这三个字
  // 看不出收起来的那两行到底还在不在。
  const slowN = rows.filter(function (r) { return String(r.dataset.ltdiffrow || '') === 'slow'; }).length;
  const sumN = rows.filter(function (r) { return String(r.dataset.ltdiffrow || '') === 'sum'; }).length;
  const otherN = rows.length - slowN - sumN;
  // P157：桩里有的 box 只给 querySelectorAll（单测造块时就是这样），别因为缺一个口子整块抛异常。
  const hand = box.querySelector ? box.querySelector('[data-ltdiffonly]') : null;
  if (hand) {
    hand.textContent = on
      ? ('看全部（还有 ' + otherN + ' 条没收着）')
      : ('只看变慢的（' + slowN + ' 条' + (otherN > 0 ? '，另 ' + otherN + ' 条先收着' : '') + '）');
    hand.title = on
      ? '把这些行都看回来；记住这个视图，下次摊开还是只看变慢的'
      : '只留变慢的那几条，其余先收着；再点一下都看回来';
  }
  if (!quiet) {
    jobNote(on ? ('只看变慢的：' + slowN + ' 条，其余 ' + hidden + ' 条先收着。')
      : ('都看回来了（' + rows.length + ' 条）'), 'ok');
  }
  return { on: on, slowN: slowN, sumN: sumN, otherN: otherN, hidden: hidden, total: rows.length };
}
function ltDiffOnlyToggle(a) {
  const box = a && a.closest ? a.closest('.lt-hist-at') : null;
  if (!box || !box.querySelectorAll) return '';
  const on = String(box.dataset.diffonly || '') === '1';
  box.dataset.diffonly = on ? '0' : '1';
  const r = ltApplyDiffOnly(box, false);
  ltDiffOnlySave(box.dataset.diffonly === '1');
  if (!r) return '';
  return box.dataset.diffonly === '1' ? 'slow' : 'all';
}
function ltLaneHistPick(lane, rowEl) {
  const ln = String(lane || '');
  const row = rowEl && rowEl.closest ? rowEl.closest('div') : rowEl;
  if (!ln || !row || !row.parentNode) return '';
  const detail = row.closest ? row.closest('.lt-row-detail') : null;
  const host = row;
  const old = host.nextElementSibling;
  const isMine = !!(old && String(old.className || '').indexOf('lt-lane-hist') >= 0);
  const wasSame = !!(isMine && String(old.dataset.lane || '') === ln && !old.hidden);
  if (isMine) old.remove();
  if (wasSame) return '';
  // P151：换一个支路就重开一次对比（拿上一路的期号跟这一路比，比出来的是假的）。
  ltCmpAt = [];
  const curAt = String((detail && detail.dataset.at) || '');
  const html = ltLaneHistHtml(ln, (S.ltDoc || {}).history, curAt);
  if (!html) return '';
  const box = document.createElement('div');
  box.className = 'lt-lane-hist';
  box.dataset.lane = ln;
  box.dataset.at = curAt;
  box.innerHTML = html;
  host.parentNode.insertBefore(box, host.nextSibling);
  ltWireLaneHist(box);
  return ln;
}
// 三处用到这张表（列表顶上折着的、告警条就地摊开的、上一期那一层），
// 各自渲染完都要绑一次；不绑的话行看着能点、点了没反应。
function ltWireRows(root) {
  if (!root || !root.querySelectorAll) return 0;
  const list = root.querySelectorAll('[data-ltrow]');
  list.forEach(function (tr) {
    tr.onclick = function (ev) {
      if (ev && ev.stopPropagation) ev.stopPropagation();
      ltRowPick(String(tr.dataset.ltrow || ''), tr);
      return false;
    };
  });
  // P152：表头那句「热与条数只在最新那一份整行读数里」后面那颗手。
  root.querySelectorAll('[data-ltgapnewest]').forEach(function (a) {
    a.onclick = function (ev) {
      if (ev && ev.stopPropagation) ev.stopPropagation();
      ltGapNewestPick(a);
      return false;
    };
  });
  return list.length;
}
// P152：点「去最新那一期看」＝在表里找到最新那一行、替人点一下它。
// 最新一期不在表里（账刚被裁掉）时直说，不假装点着。
function ltGapNewestPick(a) {
  const host = a && a.closest ? (a.closest('details') || a.parentNode) : null;
  const hist = ((S.ltDoc || {}).history) || ((S.listTiming || {}).history) || [];
  const newest = hist.length ? String((hist[hist.length - 1] || {}).at || '') : '';
  if (!host || !newest) {
    jobNote('这份逐期账里没找到最新那一期，摊不开。', 'warn');
    return '';
  }
  const tr = Array.prototype.filter.call(host.querySelectorAll('[data-ltrow]'),
    function (x) { return String(x.getAttribute('data-ltrow') || '') === newest; })[0];
  if (!tr) {
    jobNote('最新那一期（' + newest.replace(/^\d{4}-/, '') + '）在表里找不到了，摊不开。', 'warn');
    return '';
  }
  ltRowPick(newest, tr);
  // P153：摊开之后顺带答一句「比上一期怎么样」。人摊开最新一期，下一句想问的
  // 几乎总是"这期比上期好还是差"——上一批只摊开，比较还得自己往上看一行。
  const vsPrev = ltVsPrevTxt(hist, S.lane, newest);
  jobNote('摊开了最新那一期（' + newest.replace(/^\d{4}-/, '') + '）——热耗与条数就记在这一份整行读数里。'
    + (vsPrev ? '　' + vsPrev : ''), 'ok');
  return newest;
}
// P153：这一期与上一期（账里紧挨着的前一期）比一句。按当前站的这一路说，
// 换支路就看那一路的账——各支路的冷读本来就不是同一件事，不能混着加。
function ltVsPrevTxt(hist, lane, at) {
  const hs = Array.isArray(hist) ? hist : [];
  const ln = String(lane || '');
  const a = String(at || '');
  if (!hs.length || !ln || !a) return '';
  const idx = hs.findIndex(function (x) { return String((x && x.at) || '') === a; });
  if (idx <= 0) return '';
  const older = hs[idx - 1] || {};
  const oneOf = function (h) {
    const r = ((h && h.rows) || []).filter(function (x) { return x && x.lane === ln; })[0];
    const v = r ? Number(r.cold_ms) : 0;
    return v > 0 ? v : 0;
  };
  const now = oneOf(hs[idx]), prev = oneOf(older);
  if (!now || !prev) return '';
  const title = (typeof LANE_TITLE === 'object' && LANE_TITLE && LANE_TITLE[ln]) ? LANE_TITLE[ln] : ln;
  const fmt = function (v) { return v >= 1000 ? (v / 1000).toFixed(2) + ' 秒' : Math.round(v) + 'ms'; };
  const d = now - prev;
  const ad = Math.abs(d);
  if (!(ad > 0.5)) return '「' + title + '」这一路 ' + fmt(now) + '，和上一期一样。';
  const r = Math.max(now, prev) / Math.min(now, prev);
  return '「' + title + '」这一路 ' + fmt(now) + '，比上一期（'
    + String(older.at || '').replace(/^\d{4}-/, '')
    + (d < 0 ? '）快了 ' : '）慢了 ') + fmt(ad) + (r >= 1.2 ? '（' + r.toFixed(1) + ' 倍）' : '') + '。';
}
// P146：告警条说"这次 304.93ms/条、平常 5.15ms/条（4.4 倍）"——一个是这一期，一个是
// 这十几期的平常。人真正要判断的是"是不是这一期突然坏掉"：平常是十几期平均，上一期
// 也许本来就慢。所以再给一句"跟上一期比"，把"这次 vs 平常"和"这次 vs 上次"分开说。
function ltDeltaTxt(hist, lane, at, nowMs, pickable) {
  const hs = Array.isArray(hist) ? hist : [];
  const now = Number(nowMs);
  const ln = String(lane || '');
  if (!hs.length || !ln || !(now > 0)) return '';
  const rows = [];
  hs.forEach(function (h) {
    const one = (h.rows || []).filter(function (x) { return x && x.lane === ln; })[0];
    if (!one) return;
    const ms = Number(one.cold_ms);
    if (!(ms > 0)) return;
    rows.push({ at: String(h.at || ''), ms: ms });
  });
  if (rows.length < 2) return '';
  // 账是"越旧在上"。最后一笔如果就是告警说的这一期，上一期取倒数第二笔；否则取最后一笔。
  const lastAt = String(rows[rows.length - 1].at || '');
  const prevAt = (lastAt && lastAt === String(at || ''))
    ? String(rows[rows.length - 2].at || '')
    : lastAt;
  const prev = rows.filter(function (r) { return r.at === prevAt; })[0];
  if (!prev) return '';
  const when = prevAt.replace(/^\d{4}-/, '').slice(0, 11);
  const diff = now - prev.ms;
  const abs = Math.abs(diff);
  const ratio = prev.ms > 0 ? (now / prev.ms) : 0;
  // P147：那个时刻可以点。"比上一期慢 59.4 倍"说完，人接着要判断的是"上一期本身是不是
  // 就不干净"——那一期的各支路读数就在同一份账里，点一下就地摊出来（标黄那一行）。
  // 参数默认关：纯文本那一版留着给单测和别处核对，包裹只在告警条上开。
  const sayW = '\u0001';
  const whenHtml = pickable
    ? '<a href="javascript:void(0)" class="pv-seek" data-ltprev="' + esc(prevAt) + '"'
      + ' style="color:inherit;text-decoration:underline dotted"'
      + ' title="点开看那一期各支路各是多少毫秒">' + esc(when) + '</a>'
    : esc(when);
  let say = '';
  if (abs < Math.max(2, prev.ms * 0.05)) {
    say = '和上一期（' + sayW + '）差不多';
  } else if (diff > 0) {
    say = '比上一期（' + sayW + '）慢 '
      + (ratio >= 2 ? ratio.toFixed(1) + ' 倍' : Math.round(abs) + 'ms');
  } else {
    say = '比上一期（' + sayW + '）快 '
      + (ratio > 0 && ratio <= 0.5 ? Math.round((1 - ratio) * 100) + '%' : Math.round(abs) + 'ms');
  }
  return '<span style="color:var(--fg3)">（' + esc(say).replace(sayW, whenHtml) + '）</span>';
}
// P131：预热权重的逐日曲线。七个点回答一件"今天的数字答不了"的事：
// 这条支路是这几天一直在被用（线在 5–7 之间横着走），还是只有今天被点开过一次
// （前面几天都在 1.0 上贴着底、最后一天跳起来）。后者明天就会掉回 1.0，
// 名额也就跟着被别处拿走——这是正常的，但人得能看见它。
let weightHistLoaded = false;
async function weightHistBar() {
  const fold = $('warmWeightFold');
  if (!fold || weightHistLoaded) return;
  weightHistLoaded = true;
  let d = null;
  try { d = await jget('/api/lanes/weight-hist?days=7'); } catch (e) { d = null; }
  const dates = (d && d.dates) || [];
  const lanes = (d && d.lanes) || {};
  const names = Object.keys(lanes);
  if (!dates.length || !names.length) { fold.hidden = true; fold.innerHTML = ''; return; }
  const W = 660, H = 128, L = 46, R = 74, T = 16, B = 26;
  const iw = W - L - R, ih = H - T - B;
  const X = (i) => L + (dates.length === 1 ? iw / 2 : (iw * i) / (dates.length - 1));
  const Y = (w) => T + ih - ((Math.max(1, Math.min(7, w)) - 1) / 6) * ih;
  const colors = ['var(--warn)', 'var(--run)', 'var(--ok)', 'var(--bad)', 'var(--fg2)'];
  const grid = [1, 3, 5, 7].map((w) => `<line x1="${L}" y1="${Y(w)}" x2="${L + iw}" y2="${Y(w)}"
    stroke="var(--line2)" stroke-dasharray="2 4" />
    <text x="${L - 8}" y="${Y(w) + 4}" fill="var(--fg3)" font-size="10" text-anchor="end">${w}.0</text>`).join('');
  const xlab = dates.map((dt, i) => `<text x="${X(i)}" y="${H - 8}" fill="var(--fg3)"
    font-size="10" text-anchor="middle">${esc(dt.slice(5))}</text>`).join('');
  // P131：右端标签按末值从高到低排，重叠时往下错开 12px。
  // 五条支路末值常常一模一样（都是 7.0），不错开就是五个字叠成一个墨团——
  // 图上明明"五条都在满格"，看着却像只有一条。
  const ends = names.map(function (ln, k) {
    const s = lanes[ln] || [];
    return { ln: ln, k: k, last: s.length ? s[s.length - 1] : 1 };
  }).sort(function (a, b) { return b.last - a.last; });
  let _prevY = -999;
  ends.forEach(function (e) {
    let y = Y(e.last) + 4;
    if (y - _prevY < 12) y = _prevY + 12;
    _prevY = y;
    e.ly = y;
  });
  const lines = ends.map(function (e) {
    const s = lanes[e.ln] || [];
    const pts = s.map(function (w, i) { return X(i) + ',' + Y(w); }).join(' ');
    const col = colors[e.k % colors.length];
    return `<polyline fill="none" stroke="${col}" stroke-width="2" points="${pts}">
      <title>${esc(e.ln)}：${esc(dates.map(function (dt, i) {
        return dt.slice(5) + ' ' + Number(s[i]).toFixed(1); }).join(' · '))}</title></polyline>
      <text x="${L + iw + 6}" y="${e.ly}" fill="${col}" font-size="11">${esc(e.ln)} ${Number(e.last).toFixed(1)}</text>`;
  }).join('');
  // P132：今天第一次被碰的支路，在末点上方点一个小三角。
  // 为什么要有这个记号：末点跳起来有两种含义——"这几天一直在用"（前面就在 5–7）
  // 和"今天才碰了一下"（前面贴着 1.0）。后者明天就掉回 1.0、名额让出去，
  // 光看数字看不出区别，得有个记号把它指出来。
  const marks = (function () {
    const ft = (d && d.today_first) || {};
    return ends.filter(function (e) { return ft[e.ln]; }).map(function (e) {
      const s = lanes[e.ln] || [];
      const x = X(Math.max(0, s.length - 1));
      const y = Y(e.last);
      const col = colors[e.k % colors.length];
      return `<path d="M ${x - 4} ${y - 10} L ${x + 4} ${y - 10} L ${x} ${y - 5} Z" fill="${col}">`
        + `<title>${esc(e.ln)} 今天第一次被碰：今天有记录、末点比昨天高。`
        + '明天窗口一滑就掉回 1.0，预热名额会让给别的支路</title></path>';
    }).join('');
  })();
  const firstToday = (d && d.today_first) || {};
  fold.innerHTML = '<summary style="cursor:pointer;font-size:12.5px">预热权重：近 '
    + dates.length + ' 天逐日（1.0 保底 · 7.0 封顶）'
    + '<span style="color:var(--fg3)"> · 线贴着 1.0 说明这几天没被碰过'
    + (Object.keys(firstToday).length ? ' · ▲ = 今天第一次被碰（明天就掉回 1.0）' : '')
    + '</span></summary>'
    + '<div style="margin-top:6px"><svg width="' + W + '" height="' + H + '" '
    + 'style="background:var(--card);border:1px solid var(--line2);border-radius:6px">'
    + grid + xlab + lines + marks + '</svg></div>';
  fold.hidden = false;
}

// P138：列表"有点慢"以前只有一个总数，而且只在慢到三倍时才吭声。四段分开记之后，
// 每次加载都在列表顶上写一行：取任务（内存拷贝）/ 判定（逐条算支路与基础字段）/
// 摘要（线程池读盘）/ 拼装（组条目、排序）。哪一段占了九成，才是真该动的地方。
function listTickBar() {
  const box = $('jobList');
  if (!box || !box.parentNode) return;
  const t = S.listTiming;
  let el = $('listTick');
  if (!t || !isFinite(Number(t.total_ms))) {
    if (el) el.hidden = true;
    return;
  }
  if (!el) {
    el = document.createElement('div');
    el.id = 'listTick';
    // P121 定过一条：深色底上的说明字不低于 12px（11.5 那种细字在黑底上要凑近看）。
    // 这一行也是说明字，照同一条口径走。
    el.style.cssText = 'margin:0 0 6px;font-size:12px;color:var(--fg3);line-height:1.5';
    // P167：落点从「#jobList 前面」改成诊断浮层里的固定宿主。原来这一行插在工具条
    // 与第一行任务中间，正是"操作和列表隔着东西"的一员；它本身是列表的耗时读数，
    // 归诊断，不占列表上方的位置。
    const host = $('listDiagHost');
    if (host) host.appendChild(el);
    else box.parentNode.insertBefore(el, box);
  }
  const ms = (x) => (Number(x) >= 1000
    ? (Number(x) / 1000).toFixed(2) + ' 秒' : Math.round(Number(x) || 0) + ' 毫秒');
  el.textContent = '这次列表 ' + ms(t.total_ms)
    + '：取任务 ' + ms(t.rows_ms) + ' / 判定 ' + ms(t.base_ms)
    + ' / 摘要 ' + ms(t.sum_ms) + ' / 拼装 ' + ms(t.pack_ms)
    + '（这一屏 ' + Number(t.n || 0) + ' 条，表里 ' + Number(t.all || 0) + ' 条）'
    // P170：摘要那一段"为什么慢"以前只有一个毫秒数。现在三档分开说：
    // 内存命中多 = 缓存在干活；真算多 = 那些片还在写（签名一直变）。
    + (Number(t.sum_asked)
      ? '　· 摘要来源：内存 ' + Number(t.sum_mem || 0) + ' / 盘上 ' + Number(t.sum_disk || 0)
        + ' / 真算 ' + Number(t.sum_live || 0) + '（盘账 ' + Number(t.sum_disk_rows || 0) + ' 条）'
      : '');
  el.title = '摘要那段是线程池读盘：每条要读 edit.json / frames.json 这类小文件，'
    + '条数越多越慢；取任务、判定、拼装都在内存里，理论上都是毫秒级。'
    + '「盘上」= 这份摘要以前算过、落在 .cache/lane_sum/index.json 里，服务重启也还在；'
    + '「真算」= 这次真的去读了盘（目录签名变了才这样）。';
  el.hidden = false;
}

// P144：告警里那颗支路名。抽成函数是为了两件事：单测能单独验它拼得对不对；
// 页面上三处若都要挂同一个跳法，不必各写一遍。
function ltLaneLink(lane) {
  return '<a href="javascript:void(0)" data-lane-jump="' + esc(lane) + '"'
    + ' style="color:inherit;text-decoration:underline dotted;font-weight:600">'
    + esc(lane) + '</a>';
}
// 这一期是启动时量的、还是定时量的。两把尺子量出来的数不能当同一列读，
// 不写清的话"慢了 9 倍"到底是缓存空了还是真退化，看的人无从判断。
function ltSrcTxt(src) {
  const s = String(src || '');
  if (s === 'boot') return '（这一期是启动时量的）';
  if (s) return '（这一期是定时量的）';
  return '';
}

async function listTimeBar() {
  const bar = $('listTimeBar');
  const fold = $('listTimeFold');
  if (!bar) return;
  if (listTimeLoaded) return;
  listTimeLoaded = true;
  let d = null;
  try { d = await jget('/api/lanes/list-time'); } catch (e) { d = null; }
  // P152 修正：这份账要无条件挂到 state 上。以前只在"列表加载变慢"那条告警分支里挂
  // （S.ltDoc = d 写在告警条里），于是没慢的时候表头那颗「去最新那一期看」、行内
  // 「近 5 期」、对比钉全都拿不到账——看着能点，点了说"没找到最新那一期"。
  if (d) S.ltDoc = d;
  // P157：账一到就把页签重画一次——"最近一次变慢的那一支"那个小点要跟着最新两期走。
  // 注意不能放在下面告警分支里：没告警时那条分支会提前 return（常态就是没告警）。
  try { renderLanes(); } catch (e) { /* 页签还没建好就不画 */ }
  // P129：近七期小表。告警条只在"出事"时出现，但人常问的是"这七次到底各是多少"——
  // 以前要看这个得去翻 logs/list-time.json。现在折在列表顶上，默认收起（常态不占地方）。
  // 一行一期、一列一支路；只按绝对值上色（>1s 红、>300ms 黄），倍数留给告警那条讲。
  if (fold) {
    const html = ltFoldHtml(d && d.history);
    fold.innerHTML = html;
    fold.hidden = !html;
    // P148：表里每一行都能点开这一期的原始读数
    if (html) ltWireRows(fold);
  }
  const al = (d && d.alarms) || [];
  if (!al.length) { bar.hidden = true; bar.textContent = ''; return; }
  // P131：两把尺子。当期和历史期都带条数时按"每条多少毫秒"判（440 条读 292ms 是正常），
  // 否则退回绝对毫秒。用哪把尺子由服务端的 unit 字段说了算，这里不自己猜。
  // P144：支路名做成能点的。这条告警在说"reverse 慢了"，人下一步就是去看 reverse——
  // 以前要自己抬头找页签、点过去、再回来。现在点名字就切过去。
  // 同时把"这一期是启动时量的还是定时量的"写进行首：两把尺子量出来的数不能当同一列读，
  // 不写清的话"变慢 9 倍"到底是缓存空了还是真退化，看的人无从判断。
  const laneLink = ltLaneLink;
  const hist0 = (d && d.history) || [];
  const txt = al.map(function (a) {
    const dd = ltDeltaTxt(hist0, a && a.lane, d && d.at, a && a.now_ms, true);
    if (a && a.unit === 'per_job' && a.now_per != null && a.typical_per != null) {
      return laneLink(a.lane) + ' 这次 ' + (a.now_jobs || '?') + ' 条约 '
        + Number(a.now_per).toFixed(2) + 'ms/条，平常 ' + Number(a.typical_per).toFixed(2)
        + 'ms/条（' + (a.ratio || 0) + ' 倍）' + dd;
    }
    return laneLink(a.lane) + ' 这次 ' + Math.round(Number(a.now_ms) || 0) + 'ms，'
      + '平常 ' + Math.round(Number(a.typical_ms) || 0) + 'ms（' + (a.ratio || 0) + ' 倍）' + dd;
  }).join('；');
  const unitWhy = (al[0] && al[0].unit === 'per_job')
    ? '账里条数够，按每条毫秒判（慢到三倍且每条超过 1.2ms 才报）；'
    : '账里条数不够，退回按绝对毫秒判（慢到三倍且超过 300ms 才报）；';
  const srcTxt = ltSrcTxt(d && d.src);
  // P145：这条告警说完"哪条支路慢了"，下一个问题一定是"那前几期呢、是不是一直这样"。
  // 以前答案在另一块折叠里（列表顶上那个「近 N 期」），人得抬头找、还得自己对时间戳。
  // 这里就地给一颗，点开同一张表摊在告警条下面，并把"这一期"那行标出来。
  const hist = (d && d.history) || [];
  const histLink = hist.length
    ? '<a href="javascript:void(0)" data-ltinline="1" style="margin-left:6px;'
      + 'color:var(--fg3);text-decoration:underline dotted">这 ' + hist.length + ' 期都多少</a>'
    : '';
  bar.innerHTML = '列表加载变慢' + esc(srcTxt) + '：' + txt + '。' + unitWhy
    + '只看冷耗时，账在 logs/list-time.json（留最近 20 期）。' + histLink;
  bar.querySelectorAll('[data-lane-jump]').forEach(function (a) {
    a.onclick = function () {
      const ln = String(a.dataset.laneJump || '');
      if (ln && ln !== S.lane) switchLane(ln);
      return false;
    };
  });
  const il = bar.querySelector('[data-ltinline]');
  if (il) il.onclick = function () { ltInlineToggle(d); return false; };
  // P147：「上一期」那个时刻可点，点了就地摊那一期（标黄那一行就是它）
  S.ltDoc = d;
  // P157：账一回来就把页签重画一次——小点要跟着最新两期走。
  try { renderLanes(); } catch (e) { /* 页签还没建好就不画 */ }
  bar.querySelectorAll('[data-ltprev]').forEach(function (a) {
    a.onclick = function () { ltPrevMount(String(a.dataset.ltprev || '')); return false; };
  });
  bar.hidden = false;
}
// P147：告警条下面摊"上一期"的那一层。不做第二张表——同一份账、同一个函数（ltFoldHtml），
// 只是把黄底标在"上一期"那一行，不是"这一期"。再点一次收起来。
let ltPrevOn = '';
function ltPrevHtml(prevAt) {
  const d = S.ltDoc || {};
  const hist = Array.isArray(d.history) ? d.history : [];
  const at = String(prevAt || '');
  if (!at || !hist.length) return '';
  const hit = hist.filter(function (h) { return String((h && h.at) || '') === at; })[0];
  if (!hit) return '';
  return '<div style="font-size:12px;color:var(--fg3);margin:4px 0 2px">'
    + '告警说的「上一期」就是下面黄底那一行（' + esc(at.replace(/^\d{4}-/, '').slice(0, 11))
    + '）；再点一次那个时刻收起。</div>'
    + '<details open style="margin:0">' + ltFoldHtml(hist, at) + '</details>';
}
function ltPrevMount(prevAt) {
  const bar = $('listTimeBar');
  if (!bar || !bar.parentNode) return '';
  let box = $('listTimePrev');
  if (!box) {
    box = document.createElement('div');
    box.id = 'listTimePrev';
    box.style.cssText = 'margin:2px 0 2px';
    bar.parentNode.insertBefore(box, bar.nextSibling);
  }
  const at = String(prevAt || '');
  if (ltPrevOn === at) { ltPrevOn = ''; box.innerHTML = ''; box.hidden = true; return ''; }
  ltPrevOn = at;
  const html = ltPrevHtml(at);
  box.innerHTML = html;
  box.hidden = !html;
  if (html) ltWireRows(box);
  return at;
}
// P145：告警条下面那张"就地摊开"的表。与列表顶上那块折叠表同一份 HTML（ltFoldHtml），
// 只是多带一个"哪一期是这一期"的记号，并且摊在告警条自己下面——不让人换地方看。
let ltInlineOn = false;
function ltInlineToggle(d) {
  const bar = $('listTimeBar');
  if (!bar || !bar.parentNode) return false;
  let box = $('listTimeInline');
  if (!box) {
    box = document.createElement('div');
    box.id = 'listTimeInline';
    box.style.cssText = 'margin:6px 0 2px';
    bar.parentNode.insertBefore(box, bar.nextSibling);
  }
  ltInlineOn = !ltInlineOn;
  if (!ltInlineOn) { box.innerHTML = ''; box.hidden = true; return false; }
  const x = d || {};
  const at = String((x.at || (x.rows && x.rows.at) || '') || '');
  // ltFoldHtml 吐的是一个 <summary>（给折叠块用的），单独摆出来不叫折叠、
  // 也没法 open。这里套一层 <details> 再把它 open 掉，形状跟列表顶那块一致。
  box.innerHTML = '<div style="font-size:12px;color:var(--fg3);margin-bottom:2px">'
    + '这就是上面那条告警的来处；黄底那一行是它说的这一期，表里最后一列写着这期是启动量的还是定时的。</div>'
    + '<details open style="margin:0">' + ltFoldHtml(x.history, at) + '</details>';
  box.hidden = !box.innerHTML;
  if (box.innerHTML) ltWireRows(box);
  return ltInlineOn;
}

// P137：钉住的那一份「上一版」到期前，只有"碰巧扫到列表那一行的灰字"才知道——
// 到期之后它就跟普通 prev 一样，会被"最多留几份"裁掉，人再想看那一版就没有了。
// 这里在列表顶上主动说一句，一天只说一次（关掉就当天不再出）。
const PIN_SOON_KEY = 'lanes.pin.soon.off';
function pinSoonBanner() {
  const box = $('jobList');
  if (!box || !box.parentNode) return;
  const jobs = Array.isArray(S.jobs) ? S.jobs : [];
  const soon = jobs.filter((j) => j && j.prev_pin_left != null
    && Number(j.prev_pin_left) >= 0 && j.prev_pin_until
    && Number(j.prev_pin_left) <= 1);
  let el = $('pinSoonBanner');
  if (!soon.length) {
    if (el) el.hidden = true;
    return;
  }
  const d0 = new Date();
  const day = d0.getFullYear() + '-' + ('0' + (d0.getMonth() + 1)).slice(-2) + '-'
    + ('0' + d0.getDate()).slice(-2);
  let off = '';
  try { off = String(localStorage.getItem(PIN_SOON_KEY) || ''); } catch (e) { off = ''; }
  if (off === day) { if (el) el.hidden = true; return; }
  if (!el) {
    el = document.createElement('div');
    el.id = 'pinSoonBanner';
    el.style.cssText = 'margin:0 0 8px;padding:8px 10px;border-radius:8px;'
      + 'border:1px solid var(--warn);background:rgba(224,168,74,.10);font-size:12px;'
      + 'color:var(--fg);line-height:1.6';
    box.parentNode.insertBefore(el, box);
  }
  const names = soon.slice(0, 3).map((j) => {
    const n = String(j.id || '').slice(0, 8);
    const l = Number(j.prev_pin_left);
    // P138：横幅原来只说"想留着就点开那一行再钉一次"——可人此刻在列表顶上，
    // 为了这件事要点开详情、找到 prev 块、再点一下。三步并一步：就在这儿续。
    return esc(n) + '（' + (l <= 0 ? '今天到期' : '剩 ' + l + ' 天') + '）'
      + ' <a href="javascript:void(0)" style="color:var(--warn)"'
      + ' onclick="LanesUI.pinSoonRenew(\'' + esc(String(j.id || '')) + '\');return false"'
      + ' title="和 prev 块上那颗按钮同一个口子：钉 30 天">续 30 天</a>';
  });
  el.innerHTML = '⏳ 「上一版」钉住快到期了：<b>' + names.join('、')
    + (soon.length > 3 ? ' 等 ' + soon.length + ' 条' : '') + '</b>'
    + '　想留着就点「续 30 天」；不理它就会按「最多留几份」被裁掉。'
    // P158：这里说的是「上一版留几天」，成本格那行说的是「按哪一档记账」。
    // 两件事被同一个「钉」字混着用，人一看见「钉」就以为是同一档设置。
    + '<span style="color:var(--fg4)">（这是「上一版」的保留期，跟成本格那行「已固定为某一档」不是一件事）</span>'
    + '<a href="javascript:void(0)" style="color:var(--fg2);margin-left:8px"'
    + ' onclick="LanesUI.pinSoonOff();return false">今天不再提示</a>';
  el.hidden = false;
}

// 横幅上直接续 30 天。走的是 prev 块那颗按钮同一个口子（`prev-pin`，body `{days:30}`），
// 所以钉出来的结果、留下的一份不差；差别只在于少点两次、少滚一次屏。
async function pinSoonRenew(jid) {
  if (!jid) return;
  const el = $('pinSoonBanner');
  const a = el ? el.querySelector('[onclick*="' + String(jid).slice(0, 8) + '"]') : null;
  if (a) a.textContent = '正在续…';
  try {
    const r = await fetch('/api/job/' + encodeURIComponent(jid) + '/codev/prev-pin', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ days: 30 }),
    });
    const d = await r.json().catch(function () { return {}; });
    if (!r.ok || !d || d.ok === false) throw new Error((d && d.error) || ('HTTP ' + r.status));
    const until = String(((d.pin || {}).until) || '');
    try {
      jobNote('已续 30 天：' + String(jid).slice(0, 8) + (until ? '（钉到 ' + until + '）' : ''));
    } catch (e) { /* 顶部条不在，续上也已经生效了 */ }
    await loadJobs();
  } catch (e) {
    if (a) a.textContent = '续 30 天';
    try { jobNote('续不上：' + String((e && e.message) || e || ''), 'bad'); } catch (e2) { /* 同上 */ }
  }
}

function pinSoonOff() {
  const d0 = new Date();
  const day = d0.getFullYear() + '-' + ('0' + (d0.getMonth() + 1)).slice(-2) + '-'
    + ('0' + d0.getDate()).slice(-2);
  try { localStorage.setItem(PIN_SOON_KEY, day); } catch (e) { /* 隐私模式存不了就每次都说 */ }
  const el = $('pinSoonBanner');
  if (el) el.hidden = true;
}

// ── P169：首屏快照（每支路一份，只留渲染要用的那几行） ──────────────────
function _snapKey(lane) { return 'shuohao.jobsnap.v1.' + lane; }
function saveJobsSnap(lane, items) {
  try {
    const slim = (items || []).slice(0, 40).map((j) => {
      const o = Object.assign({}, j);
      o.problems = (j.problems || []).slice(0, 3);   // 失败原因只要头三条，多了撑体积
      return o;
    });
    localStorage.setItem(_snapKey(lane), JSON.stringify({ at: Date.now(), items: slim }));
  } catch (e) { /* 存不下就当没有，绝不影响正常渲染 */ }
}
function readJobsSnap(lane) {
  try {
    const raw = localStorage.getItem(_snapKey(lane));
    if (!raw) return null;
    const d = JSON.parse(raw);
    if (!d || !Array.isArray(d.items) || !d.items.length) return null;
    if (Date.now() - Number(d.at || 0) > 7 * 864e5) return null;   // 过一周的不要
    return d;
  } catch (e) { return null; }
}

