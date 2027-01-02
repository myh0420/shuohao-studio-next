/* lanes_04_ledger.js — 支路工作台第 4/12 片（P192 从 lanes.js 单 IIFE 切出）
 *
 * 职责：账的体检：并账、dry-run、离线账、对账、宽窗
 * 原行号：L3460-L4610（lanes.js 13803 行，切前快照在 archive/2027-01-02_p192/）
 *
 * 为什么是平铺而不是命名空间：P192 拍板「继续全局平铺，靠 <script> 顺序」。
 * 本片里的 function / const / let 都在 script 顶层，跨片共享全局词法环境；
 * 因此：
 *   1) 本片必须排在 lanes.html 里第 4 个（前一片之后、后一片之前），顺序不能换；
 *   2) 片内不要再包 IIFE —— 包了就把后面的片挡在外面了；
 *   3) 片与片之间不要出现同名顶层声明（重复 const/let 会直接 SyntaxError）。
 * 判据：scripts/check_js_parts.py 校验「拼接等价 + 无重名 + HTML 顺序一致」。
 */
'use strict';

function cvSsimHint() {
  const el = $('codevSsimBudget');
  if (!el) return;
  const s = (S.codevCost && S.codevCost.ssim) || {};
  const sug = Math.round(Number(s.suggest || 0));
  const f = el.closest('.field') || el.parentElement;
  let tip = $('codevSsimTip');
  if (!tip && f) {
    tip = document.createElement('span');
    tip.id = 'codevSsimTip';
    tip.style.cssText = 'display:block;margin-top:3px;font-size:11px;color:var(--fg3);cursor:pointer';
    f.appendChild(tip);
  }
  if (!sug || !Number(s.n)) {
    el.placeholder = '90';
    el.title = '逐镜 SSIM 最多跑多少秒：超了就不再往下比，详情里写「逐镜比到第 k 镜已用 X 秒」。'
      + '留空或 0 = 不设上限。同桶账里攒够 2 条带逐镜用时的记录之前，这里只能给默认 90';
    if (tip) { tip.style.display = 'none'; tip.textContent = ''; }
    return;
  }
  const per = Number(s.ms_per_shot || 0) / 1000;
  const shots = Number(s.shots || 0);
  const full = per * (shots || 1);
  el.placeholder = String(sug);
  el.title = '逐镜 SSIM 最多跑多少秒：超了就不再往下比。'
    + '这个建议值按账上 ' + Number(s.n) + ' 条真跑算：每镜约 ' + per.toFixed(2)
    + ' 秒' + (shots ? '，' + shots + ' 镜全比约 ' + full.toFixed(1) + ' 秒' : '')
    + '，给 60% 余量 → ' + sug + ' 秒。留空或 0 = 不设上限';
  if (tip) {
    tip.style.display = '';
    tip.textContent = '建议 ' + sug + ' 秒（' + Number(s.n) + ' 条真跑：每镜 ' + per.toFixed(2)
      + ' 秒' + (shots ? ' × ' + shots + ' 镜' : '') + '，点一下填进去）';
    tip.title = el.title;
    tip.onclick = function () {
      // 已经填过就不动。原来写的是"非空且不等于建议值就覆盖"——那等于人填了 90、
      // 账上建议 5 时，点一下提示就把人填的数改成 5：这不是"填进去"，是改人的输入。
      if (String(el.value).trim() !== '') return;
      el.value = String(sug);
      tip.textContent = '已填 ' + sug + ' 秒（' + Number(s.n) + ' 条真跑算的，可改）';
    };
  }
}
function cvCostDelta(now) {
  const last = cvLastCost();
  if (!now || !last) return '';
  // 只在同一档降噪上比秒数：上次轻降噪、这次关降噪，两条时间线本来就不是一把尺子。
  if (String(last.dn || '') !== now.dn) return '　·上次提交是另一档降噪，没法直接比';
  // P132：服务端账只有这一条时，"比上次"其实就是"跟它自己比"，得说清楚而不是给个 0%。
  // 只对服务端账这么判：本机记忆里那条本来就是"上一次提交"，n 恒为 1，不能用同一个判据。
  // P134：n 现在是"中位数用了几个样本"，判据不变（不足 2 条仍说不好比）。
  if (last.src === 'server' && Number(last.n) < 2) {
    return '　·这一档账里只记过 ' + Number(last.rows || last.n)
      + ' 次，还不好比快慢';
  }
  const d = now.sec - Number(last.sec);
  if (!isFinite(d)) return '';
  if (Math.abs(d) < 1) return '　·和上次提交一样';
  const pct = Number(last.sec) > 0 ? Math.round((d / Number(last.sec)) * 100) : 0;
  return '　·比上次提交' + (d > 0 ? '多 ' : '少 ') + Math.abs(Math.round(d)) + ' 秒（'
    + (d > 0 ? '+' : '') + pct + '%）';
}

function cvCostHint() {
  const box = $('codevCostHint');
  if (!box) return;
  const sel = $('codevScale');
  const big = sel && String(sel.value) === '2';
  // P153：进这一屏时按上次用过的档摆好了，就说一句——否则人只会看见"画幅自己变了"。
  // 这一句原来设成"写一次就消费掉"，可真机上是先写一遍、等账回来再重写一遍：
  // 第一遍写下去就把话消费了，第二遍才是人最后看见的那一版，于是这句永远不出现。
  // 现在改成"档没变就一直带着"，人真把档改了才收（见下面的 cvKeyRestoredKey）。
  const _nowKey = String((sel && sel.value) || '')
    + '|' + String((($('codevDenoise') || {}).value) || '');
  if (cvKeySavedSay && cvKeyRestoredKey && _nowKey !== cvKeyRestoredKey) cvKeySavedSay = '';
  const savedSay = String(cvKeySavedSay || '');
  const t = cvTableSeconds();
  // P133：1080 档以前一句话交代"不在这本账里"。可这本账里明明有 1080 的实账
  // （键就是 `1080|na|full`），只是那句话把页面上唯一能看见实账的档挡住了一半。
  // 现在：有实账就报实账，没有才照实说没有。
  if (!big) {
    const _k = cvCostKey();
    const _s = (S.codevCost && S.codevCost.last && S.codevCost.last[_k]) || null;
    if (_s && isFinite(Number(_s.sec))) {
      const _mb = Number(_s.mb || 0);
      // P136：老账（P133 加体积之前记的那几条）没 mb 字段，照抄会显示「0.00 MB」，
      // 看着像出了个空片子。没有体积就只写秒数并说明，不编一个 0 出来。
      const _mbTxt = (x, agg) => {
        const v = Number(x || 0);
        if (v >= 0.01) return (v < 1 ? v.toFixed(2) : v.toFixed(1)) + ' MB';
        if (v > 0) return '不到 0.01 MB';
        // P137：同一句话在两个位置读——上面那条是"这一档"的汇总，写"这条老账"就不通了；
        // 下面"最近一次"那条是单条，说清"这条"才不至于让人以为是自己那一片没体积。
        return agg ? '没记体积' : '这条老账没记体积';
      };
      const _n = Math.max(1, Number(_s.n || 1));
      const _rows = Math.max(1, Number(_s.rows || _n));
      // P139：这句话得说清"是几天的、几条的"。取"近 3 天"而三天里一条都没有时，
      // 报的是最近那一条——那种情况必须自己说明，否则跟"近 5 条"看着一模一样。
      const _wmode = String(_s.win_mode || 'n');
      const _wn = Number(_s.win_n || 5);
      const _spanTxt = (_wmode === 'd')
        ? ('近 ' + _wn + ' 天' + (_s.fallback ? '没有记录，这是最近一次，不是中位数'
          : ' ' + _n + ' 条中位数'))
        : ('近 ' + _n + ' 条中位数');
      // P137：这句话以前写「1080 档上次出片」，可它读的是同桶近 5 条的中位数——
      // 数是对的、话是错的：人照这句话判断"我这条大概多少"，看到的却不是他那条。
      // 现在第一行说"这一档一般多少"（并写清是几条算的），第二行才是真值。
      const line1 = '1080 档这一档一般 ' + Math.round(Number(_s.sec)) + ' 秒 / ' + _mbTxt(_mb, true)
        + (_n >= 2 ? '（' + _spanTxt + '）' : '（只有 1 条，谈不上一般）')
        + '　·降噪只在 4K 生效，这一档不分降噪档'
        + (savedSay ? '　·按上次用的档摆好了：' + savedSay : '');
      const nw = _s.newest && isFinite(Number(_s.newest.sec)) ? _s.newest : null;
      const line2 = nw
        ? '最近一次 ' + Math.round(Number(nw.sec)) + ' 秒 / ' + _mbTxt(nw.mb)
          + (nw.at ? ' · ' + String(nw.at).replace('T', ' ').slice(5, 16) : '')
        : '';
      // P138：本档的试片是另一颗按钮提交的、走另一只桶（`|try`）。以前这一格只报整片，
      // 人试完一条 1 秒片再回来，看到"这一档一般 15 秒"，会以为试片根本没记过账。
      // 只在 try 桶里真有「带工作号」的条目时才说这句话：全是没有工作号的离线账时，
      // 说了反而更乱——那种账已经由下面那行「另有 N 条离线账」交代。
      const _tk = _k.replace('|full', '|try');
      const _ts = (S.codevCost && S.codevCost.last && S.codevCost.last[_tk]) || null;
      let line3 = '';
      if (_ts && isFinite(Number(_ts.sec)) && _ts.newest
        && String(_ts.newest.job || '').trim()) {
        const _tn = Math.max(1, Number(_ts.n || 1));
        line3 = '本档试片：近 ' + _tn + ' 条一般 ' + Math.round(Number(_ts.sec)) + ' 秒 / '
          + _mbTxt(_ts.mb, true) + '　·试片走另一颗按钮，单独记';
      }
      box.textContent = line1 + (line2 ? '\n' + line2 : '') + (line3 ? '\n' + line3 : '');
      box.style.whiteSpace = 'pre-line';
      box.title = '服务端账 ' + _k + '：这一档共 ' + _rows + ' 条（中位数取最近 ' + _n
        + ' 条）；点「最近一次」那一行是桶里最后一条';
    } else {
      // P141：切到「只算试片」发现空，原来只有一句"1080 档不在这本账里"。
      // 那句话到此为止——人接着要问的是"那有几条、在哪儿"。
      // 现在分三种说法：这一档全是整片（给一条切回去的链接）/ 只在离线账里（点下面那行）/
      // 这一档真没出过片（那就照实说，别让人以为账丢了）。
      const _c = S.codevCost || {};
      const _kd2 = String(_c.kind || '');
      // 这一格要能在"只抽了本函数"的桩里跑（老单测就是那么抽的）：拿不到的
      // 助手一律降级，不要因为少注入一个函数就把整格炸成空。
      const _kn2 = (typeof cvKindCounts === 'function') ? (cvKindCounts() || null) : null;
      const _bk2 = (typeof cvAnonBaseKey === 'function') ? cvAnonBaseKey(_k) : _k;
      const _ek2 = (((_c.elsewhere || {}).by_bucket || {})[_bk2]) || null;
      const _E = (typeof esc === 'function') ? esc : function (x) { return String(x == null ? '' : x); };
      const _et2 = _ek2 ? Number(_ek2.try || 0) : 0;
      const _ef2 = _ek2 ? Number(_ek2.full || 0) : 0;
      let _txt2 = '1080 档不在这本账里';
      let _tail2 = '';
      let _link2 = '';
      if (_kd2 === 'try') {
        const _f2 = _kn2 ? Number(_kn2.full || 0) : 0;
        if (_f2) {
          _txt2 = '1080 档里还没有试片（这一档 ' + _f2 + ' 条全是整片）';
          _link2 = '看这 ' + _f2 + ' 条';
        }
        if (_et2) _tail2 = '离线账（没挂工作号的那些）里有 ' + _et2 + ' 条试片，点下面那行能看';
        else if (_ef2) _tail2 = '离线账里有 ' + _ef2 + ' 条整片，点下面那行能看';
        else if (!_f2) _tail2 = '这一档还没出过片：出过一片就会有一条实账';
      } else if (_kd2 === 'full') {
        if (_ef2) _tail2 = '离线账里有 ' + _ef2 + ' 条整片，点下面那行能看';
      } else if (_et2 || _ef2) {
        _tail2 = '离线账里有 ' + (_ef2 ? _ef2 + ' 条整片' : '')
          + (_ef2 && _et2 ? ' / ' : '') + (_et2 ? _et2 + ' 条试片' : '') + '，点下面那行能看';
      }
      box.innerHTML = _E(_txt2)
        + (_link2 ? '　<a href="javascript:void(0)" data-cvkind="" data-cvkindonly="full"'
          + ' style="color:var(--run)">' + _E(_link2) + '</a>' : '')
        + (_tail2 ? '\n' + _E(_tail2) : '');
      if (box.style) box.style.whiteSpace = 'pre-line';
      box.title = '这本账只记出过片的档；1080 出过一片就会有一条。'
        + '另一种片子（整片 / 试片）走的是同桶的另一段键，切换上面的口径才看得到';
      const _lk = (box.querySelector ? box.querySelector('[data-cvkind]') : null);
      if (_lk) _lk.onclick = function () {
        // P142：这一句原来点了等于没点。现在两件事一起做：口径切回"都算"（那句
        // "全是整片"就不成立了），列表也真筛成整片那一头——"看这 10 条"要能看见那 10 条。
        cvCostKindSet(_lk.dataset.cvkind || '');
        if (typeof cvKindOnlySet === 'function') cvKindOnlySet('full');
        return false;
      };
    }
    return;
  }
  if (!t) { box.textContent = ''; box.title = ''; return; }
  const dnSel = $('codevDenoise');
  const dn = (dnSel && dnSel.value === 'off') ? 'off' : 'light';
  const a = CV_DN[dn], b = CV_DN[dn === 'off' ? 'light' : 'off'];
  const mb = (x) => (x < 1 ? x.toFixed(2) : x.toFixed(1)) + ' MB';
  const mtxt = (x) => (x >= 600 ? Math.round(x / 60) + ' 分钟' : Math.round(x) + ' 秒');
  const dnName = { off: '关降噪', light: '轻降噪' };
  box.textContent = '这一档约 ' + mb(t * a.mbps) + ' / ' + mtxt(t * a.secps)
    + '（' + dnName[dn] + '）；另一档 ' + dnName[dn === 'off' ? 'light' : 'off'] + ' 约 '
    + mb(t * b.mbps) + ' / ' + mtxt(t * b.secps)
    + '　·按 16.5 秒片的两档实测外推，片越长比例越准'
    + cvCostDelta(cvCostNow())
    + (savedSay ? '　·按上次用的档摆好了：' + savedSay : '');
  const last = cvLastCost();
  // P134：账本这一格现在能答两个问题——"上一次到底多少"（newest）和
  // "这一档一般多少"（近 5 条中位数）。两个都给在 title 里，
  // 免得"上次刚好撞上一条探针"被当成这一档的正常水平。
  const _medNote = (last && last.med != null && Number(last.n) >= 2)
    ? ' · 这一档近 ' + Number(last.n) + ' 次中位数 ' + Math.round(Number(last.med)) + ' 秒 / '
      + Number(last.med_mb || 0).toFixed(1) + ' MB'
    : '';
  box.title = last
    ? ('上一次成功提交：' + Math.round(Number(last.sec)) + ' 秒 · '
      + Number(last.mb || 0).toFixed(1) + ' MB · ' + String(last.at || '').replace('T', ' ').slice(0, 16)
      + '（' + (last.src === 'server' ? '服务端账 logs/codev-cost.json' : '本机记忆')
      + ' · 这一档共记 ' + Math.max(1, Number(last.rows || last.n || 1)) + ' 次'
      + _medNote
      + ' · 只在同一档降噪上比）')
    : '';
}

// P135：两段旧键并进三段新键。两次点击：先预览（默认 dry-run，服务端不动盘），
// 看过数再点第二下才 confirm。一次点击直接改账是这一批里最危险的一条路——
// 账是唯一的历史，改错没有第二份。
let cvMergePlan = null;
async function cvCostMerge(btn) {
  const el = btn || null;
  const tip = $('codevCostMergeTip');
  const orig = el ? String(el.dataset.orig || el.textContent || '') : '';
  if (el && !el.dataset.orig) el.dataset.orig = orig;
  const confirm = !!(cvMergePlan && cvMergePlan.need_confirm === false);
  if (el) el.textContent = confirm ? '正在并…' : '看一眼要并什么…';
  try {
    const r = await fetch('/api/lanes/codev-cost/merge', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ confirm: confirm }),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok || !d || !d.ok) throw new Error((d && d.error) || ('HTTP ' + r.status));
    if (!confirm) {
      const plan = Array.isArray(d.plan) ? d.plan : [];
      if (!plan.length) {
        if (tip) tip.textContent = '账里没有两段旧键，不用并';
        if (el) { el.textContent = orig; el.style.display = 'none'; }
        cvMergePlan = null;
        return;
      }
      const parts = plan.map((p) => `${p.from}（${p.n} 条 → 整片 ${p.moved.full} / 试片 ${p.moved.try}）`);
      cvMergePlan = d;
      cvMergePlan.need_confirm = false;      // 下一击就是真并
      if (tip) {
        tip.textContent = '将要并：' + parts.join('；')
          + '　· 真并之前会先备份一份 logs/codev-cost.bak-*.json，并写 logs/codev-cost-merge.json';
      }
      if (el) el.textContent = '确认并进来';
      return;
    }
    if (tip) {
      tip.textContent = '已并（备份 ' + (d.backup || '无') + ' · 审计 ' + (d.audit || '无') + '）'
        + '　· 桶：' + Object.keys(d.buckets_after || {}).map((k) => k + ' ' + d.buckets_after[k]).join(' / ');
    }
    cvMergePlan = null;
    await loadCodevCost();
    // P136：并完给 5 秒后悔窗口。合并改的是唯一那份历史账——手滑点两下
    // 就把 10 条数重新分了桶，而"撤销"原来只能人来手动拷 bak，等于没有。
    // 有备份才给撤销；5 秒到点就正常收尾（按钮文案必须回到"已并好"，
    // 不能停在"正在并…"——那种状态看着像卡死）。
    if (el && d.backup) {
      cvMergeUndoWin(el, tip, String(d.backup), orig);
    } else {
      if (el) { el.textContent = '已并好'; el.style.display = 'none'; }
    }
  } catch (e) {
    if (tip) tip.textContent = '没并成：' + String((e && e.message) || e || '');
    if (el) el.textContent = orig;
  }
}
window.cvCostMerge = cvCostMerge;

// 撤销窗口：按钮变成「撤销（5s）」倒计时，点了就从备份恢复。
// 计时器只挂一个（重复进这个函数先清掉旧的），否则连点两次会同时跑两个倒计时。
let cvUndoTimer = null;
function cvMergeUndoWin(el, tip, backup, orig) {
  if (cvUndoTimer) { clearInterval(cvUndoTimer); cvUndoTimer = null; }
  let left = 5;
  el.style.display = '';
  el.textContent = '撤销（' + left + 's）';
  el.title = '刚并进来那一下改了账：点这里 5 秒内从备份恢复（备份 ' + backup + '）';
  const arm = function (sec) {
    if (cvUndoTimer) { clearInterval(cvUndoTimer); cvUndoTimer = null; }
    left = sec;
    const tick = function () {
      left -= 1;
      if (left > 0) { el.textContent = el.dataset.confirm
        ? '确认恢复（' + left + 's）' : '撤销（' + left + 's）'; return; }
      clearInterval(cvUndoTimer); cvUndoTimer = null;
      el.textContent = '已并好';
      el.style.display = 'none';
      el.title = '';
      el.dataset.confirm = '';
      el.onclick = function () { cvCostMerge(el); };
    };
    cvUndoTimer = setInterval(tick, 1000);
  };
  arm(5);
  // P137：恢复动的是唯一那份账，一次点击就改 10 条的分桶——原来点下去才告诉你
  // "已撤销"。现在第一下只问（dry），把"从哪份备份、覆盖几条"摆出来，第二下才真恢复。
  el.onclick = async function () {
    if (el.dataset.confirm) {
      el.textContent = '正在恢复…';
      try {
        const r = await fetch('/api/lanes/codev-cost/merge-undo', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ backup: backup }),
        });
        const dd = await r.json().catch(() => ({}));
        if (!r.ok || !dd || !dd.ok) throw new Error((dd && dd.error) || ('HTTP ' + r.status));
        if (cvUndoTimer) { clearInterval(cvUndoTimer); cvUndoTimer = null; }
        if (tip) {
          tip.textContent = '已撤销（从 ' + backup + ' 恢复'
            + (dd.kept ? '，撤销前的账另存 ' + dd.kept : '') + '）';
        }
        el.textContent = '已撤销';
        el.style.display = 'none';
        el.dataset.confirm = '';
        el.onclick = function () { cvCostMerge(el); };
        await loadCodevCost();
      } catch (e) {
        if (tip) tip.textContent = '撤销没成：' + String((e && e.message) || e || '');
        el.textContent = orig || '看一眼要并什么';
        el.dataset.confirm = '';
        el.onclick = function () { cvCostMerge(el); };
      }
      return;
    }
    if (cvUndoTimer) { clearInterval(cvUndoTimer); cvUndoTimer = null; }
    el.textContent = '看一眼会覆盖几条…';
    try {
      const r = await fetch('/api/lanes/codev-cost/merge-undo', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ backup: backup, dry: true }),
      });
      const dd = await r.json().catch(() => ({}));
      if (!r.ok || !dd || !dd.ok) throw new Error((dd && dd.error) || ('HTTP ' + r.status));
      const bk = dd.rows_backup || {};
      const nw = dd.rows_now || {};
      const keys = Array.from(new Set(Object.keys(bk).concat(Object.keys(nw))));
      const fmt = function (o) {
        return keys.length ? keys.map(function (k) { return k + ' ' + (o[k] || 0) + ' 条'; }).join(' / ')
          : '（空账）';
      };
      if (tip) {
        tip.textContent = '将从 ' + backup + ' 恢复：备份里是 ' + fmt(bk)
          + '；现在账里是 ' + fmt(nw)
          + '　· 覆盖 ' + Object.values(nw).reduce(function (a, b) { return a + b; }, 0)
          + ' 条，恢复成 ' + Object.values(bk).reduce(function (a, b) { return a + b; }, 0) + ' 条'
          + (Number(dd.delta) > 0 ? '（多回来 ' + Number(dd.delta) + ' 条）'
             : Number(dd.delta) < 0 ? '（会丢掉 ' + Math.abs(Number(dd.delta)) + ' 条）' : '');
      }
      el.dataset.confirm = '1';
      el.textContent = '确认恢复';
      el.title = '再点一下就真从 ' + backup + ' 恢复；撤销本身也会先另存一份 .undo- 备份';
      arm(8);
    } catch (e) {
      if (tip) tip.textContent = '预览没成：' + String((e && e.message) || e || '');
      el.textContent = '撤销（' + Math.max(1, left) + 's）';
      arm(Math.max(1, left));
    }
  };
}

// P135：账里还有两段旧键（`1080|na`）时，在成本提示尾巴上挂一颗「看一眼要并什么」。
// 有旧键却没入口，人只会觉得"这 10 条数不见了"——它们其实还在盘上，只是读不到。
// 幂等：同一个容器只插一次，按钮还得配一句 tip（cookie 式的"点了没反应"不再犯）。
function cvMergeMount() {
  const box = $('codevCostHint');
  if (!box || !box.parentNode) return;
  const docs = (S.codevCost && S.codevCost.buckets) || {};
  const olds = Object.keys(docs).filter((k) => String(k).split('|').length === 2
    && Array.isArray(docs[k]) && docs[k].length);
  let btn = $('codevCostMergeBtn');
  let tip = $('codevCostMergeTip');
  if (!olds.length) {
    if (btn) btn.style.display = 'none';
    if (tip) tip.textContent = '';
    return;
  }
  if (!btn) {
    btn = document.createElement('a');
    btn.id = 'codevCostMergeBtn';
    btn.href = 'javascript:void(0)';
    btn.className = 'pv-seek';
    btn.style.marginLeft = '8px';
    btn.textContent = '账里还有 ' + olds.length + ' 个旧键，看一眼要并什么';
    btn.title = '旧键是 P133 加第三段之前记的账：' + olds.join('、')
      + '　· 先预览（不动盘），看过再确认';
    btn.onclick = function () { cvCostMerge(btn); };
    box.parentNode.insertBefore(btn, box.nextSibling);
  }
  if (!tip) {
    tip = document.createElement('span');
    tip.id = 'codevCostMergeTip';
    tip.style.cssText = 'display:block;margin-top:4px;font-size:12px;color:var(--fg2)';
    (btn.parentNode || box.parentNode).insertBefore(tip, btn.nextSibling);
  }
  btn.style.display = '';
  btn.textContent = '账里还有 ' + olds.length + ' 个旧键，看一眼要并什么';
}

// P137：账的体检。账里混着"秒数与体积对不上"的条目（真账里就有 25.2 秒 / 0.002 兆、
// 3.0 秒 / 0.002 兆 这种），而"这一档一般多少"是拿整桶算的——一条坏样本就能把它带偏，
// 偏偏它长得像个合法读数（就是数字小），没人会怀疑。所以这里只做两件事：
// 把可疑的列出来、让人勾着想剔的剔掉。剔要两次点击，剔完有备份。
let cvBadOpen = false;
const cvBadPick = new Set();
function cvBadKey(x) { return String(x.bucket) + '|' + String(x.at) + '|' + String(x.job); }
function cvBadMount() {
  const box = $('codevCostHint');
  if (!box || !box.parentNode) return;
  const bad = Array.isArray(S.codevCost && S.codevCost.bad) ? S.codevCost.bad : [];
  let btn = $('codevCostBadBtn');
  let tip = $('codevCostBadTip');
  let list = $('codevCostBadList');
  if (!bad.length) {
    if (btn) btn.style.display = 'none';
    if (tip) { tip.textContent = ''; tip.style.display = 'none'; }
    if (list) { list.style.display = 'none'; list.innerHTML = ''; }
    cvBadOpen = false;
    cvBadPick.clear();
    return;
  }
  if (!btn) {
    btn = document.createElement('a');
    btn.id = 'codevCostBadBtn';
    btn.href = 'javascript:void(0)';
    btn.className = 'pv-seek';
    btn.style.marginLeft = '8px';
    btn.onclick = function () {
      cvBadOpen = !cvBadOpen;
      cvBadRender();
    };
    box.parentNode.insertBefore(btn, box.nextSibling);
  }
  if (!tip) {
    tip = document.createElement('span');
    tip.id = 'codevCostBadTip';
    tip.style.cssText = 'display:block;margin-top:4px;font-size:12px;color:var(--fg2)';
    box.parentNode.insertBefore(tip, btn.nextSibling);
  }
  if (!list) {
    list = document.createElement('div');
    list.id = 'codevCostBadList';
    list.style.cssText = 'display:none;margin-top:6px;max-height:180px;overflow:auto;'
      + 'min-width:340px;border:1px solid var(--line);border-radius:6px;padding:6px 8px;font-size:12px';
    box.parentNode.insertBefore(list, tip.nextSibling);
  }
  btn.style.display = '';
  btn.textContent = (cvBadOpen ? '收起体检' : '体检：' + bad.length + ' 条可疑（没记工作号 / 秒数与体积对不上）');
  btn.title = '这些条目的体积和秒数不匹配（正常 1080 约 0.13 兆/秒、4K 约 0.39 兆/秒）。'
    + '它们会被算进「这一档一般多少」，所以看着像合法读数';
  cvBadRender();
}

function cvBadRender() {
  const btn = $('codevCostBadBtn');
  const tip = $('codevCostBadTip');
  const list = $('codevCostBadList');
  if (!btn || !list) return;
  const bad = Array.isArray(S.codevCost && S.codevCost.bad) ? S.codevCost.bad : [];
  btn.textContent = (cvBadOpen ? '收起体检' : '体检：' + bad.length + ' 条可疑（没记工作号 / 秒数与体积对不上）');
  if (!cvBadOpen) {
    list.style.display = 'none';
    if (tip) { tip.style.display = 'none'; tip.textContent = ''; }
    return;
  }
  list.style.display = '';
  if (tip) tip.style.display = '';
  list.innerHTML = bad.map(function (x, i) {
    const k = cvBadKey(x);
    const on = cvBadPick.has(k) ? ' checked' : '';
    return '<label style="display:block;padding:3px 0;cursor:pointer">'
      + '<input type="checkbox" data-bad="' + esc(k) + '"' + on + ' style="margin-right:6px">'
      + esc(x.bucket) + ' · ' + esc(String(x.at || '').replace('T', ' ').slice(5, 16))
      + ' · ' + Number(x.sec || 0) + ' 秒 / '
      + (Number(x.mb || 0) > 0 ? Number(x.mb).toFixed(3) : '没记') + ' MB'
      + '　<span style="color:var(--warn)">' + esc(x.why || '') + '</span>'
      + (x.job ? '　<span style="color:var(--fg2)">' + esc(String(x.job).slice(0, 8)) + '</span>' : '')
      + '</label>';
  }).join('');
  list.querySelectorAll('input[data-bad]').forEach(function (c) {
    c.onchange = function () {
      const k = String(c.dataset.bad || '');
      if (c.checked) cvBadPick.add(k); else cvBadPick.delete(k);
      cvBadButtons();
    };
  });
  cvBadButtons();
}

// 选中后挂两颗按钮：「全选」「剔除选中（先看会剔几条）」。剔也是一次 dry 一次确认。
function cvBadButtons() {
  const tip = $('codevCostBadTip');
  const list = $('codevCostBadList');
  if (!tip || !list) return;
  const bad = Array.isArray(S.codevCost && S.codevCost.bad) ? S.codevCost.bad : [];
  let bar = $('codevCostBadBar');
  if (!bar) {
    bar = document.createElement('div');
    bar.id = 'codevCostBadBar';
    bar.style.cssText = 'margin-top:6px';
    list.parentNode.insertBefore(bar, list.nextSibling);
  }
  const n = cvBadPick.size;
  bar.innerHTML = '<a href="javascript:void(0)" class="pv-seek" data-bad-all="1">全选</a>'
    + '<a href="javascript:void(0)" class="pv-seek" data-bad-drop="1" style="margin-left:8px">'
    + '剔除选中' + (n ? '（' + n + ' 条）' : '') + '</a>'
    + '<span style="margin-left:8px;font-size:12px;color:var(--fg2)">'
    + '剔之前会先备份一份 logs/codev-cost.bak-*.json</span>';
  const all = bar.querySelector('[data-bad-all]');
  if (all) all.onclick = function () {
    if (cvBadPick.size >= bad.length) cvBadPick.clear();
    else bad.forEach(function (x) { cvBadPick.add(cvBadKey(x)); });
    cvBadRender();
  };
  const dr = bar.querySelector('[data-bad-drop]');
  if (dr) dr.onclick = function () { cvBadDrop(dr); };
}

let cvBadStage = 0;   // 0 = 还没问；1 = 已问过（下一次点就是真剔）
async function cvBadDrop(el) {
  const tip = $('codevCostBadTip');
  const picks = [];
  const bad = Array.isArray(S.codevCost && S.codevCost.bad) ? S.codevCost.bad : [];
  bad.forEach(function (x) { if (cvBadPick.has(cvBadKey(x))) picks.push({ bucket: x.bucket, at: x.at, job: x.job }); });
  if (!picks.length) {
    if (tip) { tip.style.display = ''; tip.textContent = '先在上面勾几条再剔'; }
    return;
  }
  const confirm = cvBadStage >= 1;
  if (el) el.textContent = confirm ? '正在剔…' : '看一眼要剔哪几条…';
  try {
    const r = await fetch('/api/lanes/codev-cost/drop', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ picks: picks, confirm: confirm }),
    });
    const d = await r.json().catch(function () { return {}; });
    if (!r.ok || !d || !d.ok) throw new Error((d && d.error) || ('HTTP ' + r.status));
    if (!confirm) {
      cvBadStage = 1;
      if (tip) {
        tip.style.display = '';
        tip.textContent = '将要剔 ' + Number(d.drop_n || 0) + ' 条'
          + (d.miss && d.miss.length ? '（另有 ' + d.miss.length + ' 条在账里找不到）' : '')
          + '，剔完各桶剩：'
          + Object.keys(d.buckets_after || {}).map(function (k) { return k + ' ' + d.buckets_after[k]; }).join(' / ')
          + '　· 再点一下「确认剔掉」才动盘';
      }
      if (el) el.textContent = '确认剔掉 ' + Number(d.drop_n || 0) + ' 条';
      return;
    }
    cvBadStage = 0;
    cvBadPick.clear();
    if (tip) {
      tip.style.display = '';
      tip.textContent = '已剔 ' + Number(d.drop_n || 0) + ' 条（备份 ' + (d.backup || '无')
        + ' · 审计 ' + (d.audit || '无') + '）；各桶剩：'
        + Object.keys(d.buckets_after || {}).map(function (k) { return k + ' ' + d.buckets_after[k]; }).join(' / ');
    }
    await loadCodevCost();
  } catch (e) {
    cvBadStage = 0;
    if (tip) { tip.style.display = ''; tip.textContent = '剔账没成：' + String((e && e.message) || e || ''); }
    if (el) el.textContent = '剔除选中（' + cvBadPick.size + ' 条）';
  }
}

// P138：真账旁边还挂着一本「离线账」。P137 把"没记工作号"的记录分出去之后，
// 人试完一条片回来看账，发现真账里没有它——第一反应是记账坏了。这一行就是把话说清：
// 它在另一本里（`logs/codev-cost-test.json`），多少条，并且给两条路：
// 全部剔掉，或者并进真账。两个动作都要点两下——账是唯一的历史，一次动账不行。
let cvAnonOpen = false;
const cvAnonPick = new Set();
function cvAnonKey(x) { return String(x.bucket) + '|' + String(x.at); }
function cvAnonDoc() {
  const a = (S.codevCost && S.codevCost.anon) || null;
  return (a && Array.isArray(a.rows) && Number(a.n) > 0) ? a : null;
}
function cvAnonBucketsTxt(b) {
  const o = b || {};
  const ks = Object.keys(o);
  return ks.length ? ks.map(function (k) { return k + ' ' + o[k]; }).join(' / ') : '（空）';
}
function cvAnonMount() {
  const box = $('codevCostHint');
  if (!box || !box.parentNode) return;
  const a = cvAnonDoc();
  let btn = $('codevCostAnonBtn');
  let tip = $('codevCostAnonTip');
  let list = $('codevCostAnonList');
  let bar = $('codevCostAnonBar');
  if (!a) {
    [btn, tip, list, bar].forEach(function (n) { if (n) { n.style.display = 'none'; } });
    if (btn) btn.textContent = '';
    cvAnonOpen = false;
    cvAnonPick.clear();
    return;
  }
  // 挂在体检那几个节点后面：体检说的是「真账里哪些条目可疑」，离线账说的是
  // 「哪些条目根本没进真账」，两件事挨着看才对得上。
  const anchor = $('codevCostBadBar') || $('codevCostBadList') || $('codevCostBadBtn') || box;
  if (!btn) {
    btn = document.createElement('a');
    btn.id = 'codevCostAnonBtn';
    btn.href = 'javascript:void(0)';
    btn.className = 'pv-seek';
    btn.style.marginLeft = '8px';
    btn.onclick = function () { cvAnonOpen = !cvAnonOpen; cvAnonRender(); };
    anchor.parentNode.insertBefore(btn, anchor.nextSibling);
  }
  if (!tip) {
    tip = document.createElement('span');
    tip.id = 'codevCostAnonTip';
    tip.style.cssText = 'display:none;margin-top:4px;font-size:12px;color:var(--fg2)';
    btn.parentNode.insertBefore(tip, btn.nextSibling);
  }
  if (!list) {
    list = document.createElement('div');
    list.id = 'codevCostAnonList';
    list.style.cssText = 'display:none;margin-top:6px;max-height:180px;overflow:auto;'
      + 'min-width:340px;border:1px solid var(--line);border-radius:6px;padding:6px 8px;font-size:12px';
    tip.parentNode.insertBefore(list, tip.nextSibling);
  }
  if (!bar) {
    bar = document.createElement('div');
    bar.id = 'codevCostAnonBar';
    bar.style.cssText = 'display:none;margin-top:6px';
    list.parentNode.insertBefore(bar, list.nextSibling);
  }
  btn.style.display = '';
  btn.textContent = (cvAnonOpen ? '收起离线账'
    : '另有 ' + Number(a.n) + ' 条离线账（不算这一档），点开看');
  btn.title = 'P137 起，没记工作号的记录（离线跑 / 试片脚本 / 单测）单独记在 '
    + String(a.file || 'codev-cost-test.json') + '，不进「这一档一般」';
  cvAnonRender();
}

function cvAnonRender() {
  const btn = $('codevCostAnonBtn');
  const tip = $('codevCostAnonTip');
  const list = $('codevCostAnonList');
  const bar = $('codevCostAnonBar');
  const a = cvAnonDoc();
  if (!btn || !list || !a) return;
  btn.textContent = (cvAnonOpen ? '收起离线账'
    : '另有 ' + Number(a.n) + ' 条离线账（不算这一档），点开看');
  if (!cvAnonOpen) {
    [tip, list, bar].forEach(function (n) { if (n) n.style.display = 'none'; });
    return;
  }
  if (tip) {
    tip.style.display = '';
    const more = Number(a.n) > (a.rows || []).length
      ? '（下面只列最近 ' + (a.rows || []).length + ' 条）' : '';
    tip.textContent = '这 ' + Number(a.n) + ' 条没记工作号，所以不算进「这一档一般」：'
      + cvAnonBucketsTxt(a.buckets) + more
      + '　·可以剔掉，也可以并进真账；两本都会先备份';
  }
  list.style.display = '';
  list.innerHTML = (a.rows || []).map(function (x, i) {
    const k = cvAnonKey(x);
    const on = cvAnonPick.has(k) ? ' checked' : '';
    // P139：这一行也点得开。离线账没记工作号，人认不出"这条 25 秒的账是哪条片子"；
    // 点一下按时刻去对产出目录（目录名里就带起跑时刻），能对上的话直接报那条目录。
    return '<label style="display:block;padding:3px 0;cursor:pointer">'
      + '<input type="checkbox" data-anon="' + esc(k) + '"' + on + ' style="margin-right:6px">'
      + esc(x.bucket) + ' · ' + esc(String(x.at || '').replace('T', ' ').slice(5, 16))
      + ' · ' + Number(x.sec || 0) + ' 秒 / '
      + (Number(x.mb || 0) > 0 ? Number(x.mb).toFixed(3) : '没记') + ' MB'
      + (String(x.job || '').trim()
        ? '　<span style="color:var(--fg2)">' + esc(String(x.job).slice(0, 8)) + '</span>'
        : '　<span style="color:var(--fg2)">无工作号</span>')
      + '　<a href="javascript:void(0)" data-anon-trace="' + i + '"'
      + ' style="color:var(--fg3);font-size:12px" title="按时刻去对产出目录：目录名里带起跑时刻">哪一趟？</a>'
      + '</label>'
      + '<div data-anon-why="' + i + '" data-open="0" style="display:none;margin:-2px 0 6px 22px;'
      + 'font-size:12px;color:var(--fg2);line-height:1.6"></div>';
  }).join('');
  list.querySelectorAll('input[data-anon]').forEach(function (c) {
    c.onchange = function () {
      const k = String(c.dataset.anon || '');
      if (c.checked) cvAnonPick.add(k); else cvAnonPick.delete(k);
      cvAnonBar();
    };
  });
  list.querySelectorAll('[data-anon-trace]').forEach(function (t) {
    t.onclick = function (ev) {
      if (ev) { ev.preventDefault(); ev.stopPropagation(); }
      cvAnonTrace(Number(t.dataset.anonTrace), t);
      return false;
    };
  });
  cvAnonBar();
}

// P140：把"对上了"变成"能点过去"。对上了一趟跑，下一步必然是"那我看看那条片"——
// 光报一个 `run-1798451538-2090b9c9` 的名字，人还得自己去列表里翻。
// 目录名里的工作号是 id 的前 8 位，所以在已加载的列表里找得到就能跳；找不到就照实说。
// P140：宽窗由页面显式给 7 天。真机 190 个产出目录里最近一趟也常在 6 小时外，
// 后端默认的 6 小时等于没有第二层，页面上看到的永远是"对不上"。
// P141：7 天改成可选三档。7 天这个数只对"盘上很稀疏"的那台机器成立；等做多了
// 一天十几条以后，7 天窗里能翻出上百个目录，慢、而且"最近的一趟"会跑到很远。
// 档位跟着账一起记，人不用每次重挑。
const CV_WIDE_CHOICES = [
  { k: '6h', sec: 6 * 3600, txt: '6 小时' },
  { k: '1d', sec: 86400, txt: '1 天' },
  { k: '7d', sec: 7 * 86400, txt: '7 天' }
];
const CV_WIDE_KEY = 'lanes.codev.wide';
function cvWideKey() {
  let k = '';
  try { k = String(localStorage.getItem(CV_WIDE_KEY) || ''); } catch (e) { k = ''; }
  return CV_WIDE_CHOICES.some(function (c) { return c.k === k; }) ? k : '7d';
}
// P141：账的键是 `画幅|降噪|种类`，第三段由口径决定。问"这一档里另一种片子有几条"
// 时要把第三段摘掉——否则永远问的是自己那一段（自己那段当然是空的，才会走到这）。
function cvAnonBaseKey(k) {
  const p = String(k || '').split('|');
  return p.length >= 3 ? (p[0] + '|' + p[1]) : String(k || '');
}
function cvWideSec() {
  const k = cvWideKey();
  const c = CV_WIDE_CHOICES.filter(function (x) { return x.k === k; })[0];
  return c ? c.sec : 7 * 86400;
}
function cvWideSet(k) {
  if (!CV_WIDE_CHOICES.some(function (c) { return c.k === k; })) return;
  try { localStorage.setItem(CV_WIDE_KEY, k); } catch (e) { /* 私窗口就算了 */ }
  cvWideBar();
}
// 一行小字挂在离线账那块底下：现在是哪一档，点一下换。
// 一行小字挂在离线账那块底下：现在是哪一档，点一下换。
// P142：每档后面带"上次这一档扫了多少目录、用了多少毫秒"。没有读数的那档写
// "还没试过"——不是猜一个数，而是照实说不知道，让人自己点一次就有了。
// P143：读数带时刻。那句"扫 190 个目录 / 9ms"说的是上一次对账，不是刚才——
// 不写时间，人会拿昨天的读数当今天的结果。超过一天就明说可以重对一次。
let cvWideCost = {};
function cvWideCostNote(d) {
  if (!d) return;
  const k = cvWideKey();
  const scanned = Number(d.scanned || 0);
  const ms = Number(d.ms || 0);
  if (!scanned && !ms) return;
  cvWideCost[k] = { scanned: scanned, ms: ms, at: Date.now() };
  try { cvWideBar(); } catch (e) { /* 档位行不在就不刷 */ }
}
function cvWideHm(ms) {
  const d = new Date(Number(ms) || 0);
  const p = function (n) { return (n < 10 ? '0' : '') + n; };
  return p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
}
function cvWideCostTxt(k) {
  const c = cvWideCost[k];
  if (!c) return '还没试过';
  return '扫 ' + c.scanned + ' 个目录 / ' + Math.round(c.ms) + 'ms'
    + (c.at ? ' · ' + cvWideHm(c.at) : '');
}
// 读数多久以前的了。一天以内不吭声（同一段工作里反复对账很正常），
// 过了就直说，并给"再点一次"的由头。
function cvWideAgeTxt(k) {
  const c = cvWideCost[k];
  if (!c || !c.at) return '';
  const age = Date.now() - Number(c.at);
  if (age <= 86400000) return '';
  const days = Math.floor(age / 86400000);
  // P144：这句原来只是"告诉你可以去点「哪一趟？」"——那就等于让人自己去找那一行、
  // 点开、再等一次扫盘。现在这句话自己就是那颗按钮：点它按当前这一档重扫一遍，
  // 读数与时刻一起换新，不用离开这一屏。
  return '　· 上次对账在 ' + (days <= 1 ? '一天多以前' : (days + ' 天前'))
    + '，<a href="javascript:void(0)" data-wide-again="1"'
    + ' style="color:var(--warn);text-decoration:underline dotted">点这里重对一次</a>';
}
// P144：按当前档位重扫一遍盘上的产出目录，把这一档的读数与时刻换新。
// 只读目录名，不写盘；扫的是"离线账第一行"那一条的形状（bucket/at/job 只影响
// 它去对哪一趟，扫多少个目录、多少毫秒跟对哪一条关系不大）。
let cvWideAgainBusy = false;
async function cvWideAgain() {
  if (cvWideAgainBusy) return false;
  cvWideAgainBusy = true;
  const k = cvWideKey();
  const a = cvAnonDoc();
  const x = ((a && a.rows) || [])[0] || {};
  try {
    if (typeof cvWideBar === 'function') {
      const bar = $('codevWideBar');
      if (bar) bar.dataset.again = '1';
    }
    const d = await jget('/api/lanes/codev-cost/where?bucket=' + encodeURIComponent(x.bucket || '')
      + '&at=' + encodeURIComponent(x.at || '')
      + '&job=' + encodeURIComponent(x.job || '')
      + '&wide=' + cvWideSec());
    cvWideCost[k] = { scanned: Number((d && d.scanned) || 0), ms: Number((d && d.ms) || 0),
                      at: Date.now() };
    cvWideBar();
    // P145：点完只有数字换了，人看不出"成没成"。给一句会自己走开的回话。
    jobNoteAuto('已重对：这一档扫了 ' + Number((d && d.scanned) || 0) + ' 个目录 / '
      + Math.round(Number((d && d.ms) || 0)) + 'ms，读数与时刻都换成刚才这一趟了',
      'ok', 3000);
    cvWideAgainBusy = false;
    return true;
  } catch (e) {
    cvWideAgainBusy = false;
    try { jobNote('重对不成：' + String((e && e.message) || e || ''), 'bad'); } catch (e2) { /* 提示条不在 */ }
    return false;
  }
}
function cvWideBar() {
  const anon = $('codevCostAnonList');
  if (!anon || !anon.parentNode) return;
  let bar = $('codevWideBar');
  if (!bar) {
    bar = document.createElement('div');
    bar.id = 'codevWideBar';
    bar.style.cssText = 'margin-top:4px;font-size:12px;color:var(--fg3);line-height:1.6';
    anon.parentNode.insertBefore(bar, anon.nextSibling);
  }
  const cur = cvWideKey();
  bar.innerHTML = '找"最近的一趟"翻多远：'
    + CV_WIDE_CHOICES.map(function (c) {
      const cost = '<span style="color:var(--fg4)">（' + cvWideCostTxt(c.k) + '）</span>';
      return (c.k === cur
        ? '<span style="color:var(--run)">' + c.txt + '</span>'
        : '<a href="javascript:void(0)" data-wide="' + c.k + '" style="color:var(--fg2)">' + c.txt + '</a>')
        + cost;
    }).join(' / ')
    + '<span style="color:var(--fg4)">　（翻得越远越慢；对不上时先看这一段）</span>'
    + (cvWideCost[cur]
      ? '<div style="color:var(--fg3);margin-top:2px">这一档上次对账：'
        + '<span style="color:var(--fg2)">' + cvWideCostTxt(cur) + '</span>'
        + '（只读目录名，不读片）'
        + '<span style="color:var(--warn)">' + cvWideAgeTxt(cur) + '</span></div>'
      : '<div style="color:var(--fg4);margin-top:2px">这一档还没点过账——点一次'
        + '「哪一趟？」才有读数</div>');
  bar.querySelectorAll('[data-wide]').forEach(function (a) {
    a.onclick = function () { cvWideSet(String(a.dataset.wide || '')); return false; };
  });
  const ag = bar.querySelector('[data-wide-again]');
  if (ag) ag.onclick = function () { cvWideAgain(); return false; };
}
function cvGapTxt(sec) {
  const a = Math.abs(Number(sec) || 0);
  if (a < 60) return Math.round(a) + ' 秒';
  if (a < 3600) return Math.round(a / 60) + ' 分钟';
  if (a < 86400) {
    const h = Math.floor(a / 3600);
    const m = Math.round((a - h * 3600) / 60);
    return h + ' 小时' + (m ? ' ' + m + ' 分' : '');
  }
  return Math.round(a / 86400) + ' 天';
}
function cvJobOfDirJob(pfx) {
  const p = String(pfx || '').trim().toLowerCase();
  if (!p) return '';
  const hit = (S.jobs || []).filter(function (j) {
    return String(j.id || '').toLowerCase().indexOf(p) === 0;
  })[0];
  return hit ? String(hit.id) : '';
}
async function cvAnonJump(jid) {
  const id = String(jid || '');
  if (!id) return;
  const row = document.querySelector('#jobList .job[data-jid="' + id + '"]');
  if (row && row.scrollIntoView) row.scrollIntoView({ block: 'center' });
  try { await openDetail(id); } catch (e) { /* 详情打不开也不影响已经滚到那一行 */ }
}
// 一段话 + 若干可点的"跳到那条片"。对不上时把宽窗找到的最近一趟也说一句。
function cvTraceHtml(d) {
  const bits = ['<span>' + esc(String((d && d.verdict) || '查不出结果')) + '</span>'];
  const c = (d && d.cands && d.cands[0]) || null;
  if (c && c.job) {
    const jid = cvJobOfDirJob(c.job);
    if (jid) {
      bits.push('<a href="javascript:void(0)" data-trace-jump="' + esc(jid) + '"'
        + ' style="color:var(--run)">跳到那条片（' + esc(jid.slice(0, 8)) + '）</a>');
    } else {
      bits.push('<span style="color:var(--fg3)">盘上有这一趟，但任务列表里没有它'
        + '（可能是老任务的目录，或已从任务库删掉）</span>');
    }
  } else if (d && d.hit === 'none' && d.widen) {
    const w = d.widen;
    const gap = Number(w.gap || 0);
    bits.push('<span>最近的一趟是 ' + esc(cvGapTxt(gap))
      + (gap >= 0 ? ' 之后' : ' 之前') + '起的（' + esc(String(w.name || '')) + '）</span>');
    const jid = cvJobOfDirJob(w.job);
    if (jid) {
      bits.push('<a href="javascript:void(0)" data-trace-jump="' + esc(jid) + '"'
        + ' style="color:var(--run)">跳到那条片（' + esc(jid.slice(0, 8)) + '）</a>');
    } else {
      bits.push('<span style="color:var(--fg3)">它也不在任务列表里</span>');
    }
  }
  return bits.join('　· ');
}

// P139：点「哪一趟？」→ 问服务端"这条账对得上哪个产出目录"。
// 只读目录名与 final/ 的文件名，不动账；再点一次收起。
async function cvAnonTrace(i, el) {
  const a = cvAnonDoc();
  if (!a) return;
  const x = (a.rows || [])[i];
  if (!x) return;
  const list = $('codevCostAnonList');
  const box = list ? list.querySelector('[data-anon-why="' + i + '"]') : null;
  if (!box) return;
  if (box.dataset.open === '1') {
    box.style.display = 'none';
    box.dataset.open = '0';
    if (el) el.textContent = '哪一趟？';
    return;
  }
  box.style.display = '';
  box.dataset.open = '1';
  if (el) el.textContent = '收起';
  box.textContent = '正在对盘上的产出目录…';
  try {
    const d = await jget('/api/lanes/codev-cost/where?bucket=' + encodeURIComponent(x.bucket || '')
      + '&at=' + encodeURIComponent(x.at || '')
      + '&job=' + encodeURIComponent(x.job || '')
      // P140：宽窗由页面显式给 7 天。真机 190 个产出目录里最近一趟也常在 6 小时外，
      // 后端默认的 6 小时等于没有第二层，页面上看到的永远是"对不上"。
      + '&wide=' + cvWideSec());
    box.style.color = '';
    box.innerHTML = cvTraceHtml(d);
    // P142：这一档的代价记一笔（扫了多少目录、多少毫秒）。用在档位行旁边：
    // 换档之前先看见"换成 7 天要扫多少"，而不是换完等半秒才发现慢。
    cvWideCostNote(d);
    if (d && d.hit === 'none') box.style.color = 'var(--warn)';
    box.querySelectorAll('[data-trace-jump]').forEach(function (a2) {
      a2.onclick = function () { cvAnonJump(a2.dataset.traceJump); return false; };
    });
    box.title = '扫了 ' + Number((d && d.scanned) || 0) + ' 个产出目录，时间窗口 ±'
      + Math.round(Number((d && d.window) || 300) / 60) + ' 分钟'
      + (d && d.hit === 'none' && d.wide
        ? '；近处没有时再看 ' + Math.round(Number(d.wide) / 3600) + ' 小时内的最近一趟' : '')
      + '；只读目录名，不写盘';
  } catch (e) {
    box.textContent = '查不成：' + String((e && e.message) || e || '');
  }
}

// 没勾任何一条时，两颗按钮就是"全部"——那正是最常见的用法（这套账整本是垃圾）。
function cvAnonBar() {
  const bar = $('codevCostAnonBar');
  const list = $('codevCostAnonList');
  const a = cvAnonDoc();
  if (!bar || !list || !a) return;
  bar.style.display = '';
  const n = cvAnonPick.size;
  const rows = a.rows || [];
  bar.innerHTML = '<a href="javascript:void(0)" class="pv-seek" data-anon-all="1">全选</a>'
    + '<a href="javascript:void(0)" class="pv-seek" data-anon-drop="1" style="margin-left:8px">'
    + (n ? '剔掉选中（' + n + ' 条）' : '全部剔掉（' + rows.length + ' 条）') + '</a>'
    + '<a href="javascript:void(0)" class="pv-seek" data-anon-absorb="1" style="margin-left:8px">'
    + (n ? '并入真账（' + n + ' 条）' : '全部并入真账（' + rows.length + ' 条）') + '</a>'
    + '<span style="margin-left:8px;font-size:12px;color:var(--fg2)">'
    + '并入后各桶照旧只留最近 10 条</span>';
  const all = bar.querySelector('[data-anon-all]');
  if (all) all.onclick = function () {
    if (cvAnonPick.size >= rows.length) cvAnonPick.clear();
    else rows.forEach(function (x) { cvAnonPick.add(cvAnonKey(x)); });
    cvAnonRender();
  };
  const dr = bar.querySelector('[data-anon-drop]');
  if (dr) dr.onclick = function () { cvAnonDrop(dr); };
  const ab = bar.querySelector('[data-anon-absorb]');
  if (ab) ab.onclick = function () { cvAnonAbsorb(ab); };
}

let cvAnonStage = 0;         // 0 = 还没问；1 = 已看过"要剔几条"，下一次点就是真剔
function cvAnonPicks() {
  const a = cvAnonDoc();
  if (!a) return { picks: [], whole: false, rows: [] };
  const rows = a.rows || [];
  const picked = rows.filter(function (x) { return cvAnonPick.has(cvAnonKey(x)); });
  const whole = !picked.length;
  const use = whole ? rows : picked;
  return {
    whole: whole, rows: rows,
    picks: use.map(function (x) { return { bucket: x.bucket, at: x.at, job: x.job }; }),
  };
}

async function cvAnonDrop(el) {
  const tip = $('codevCostAnonTip');
  const p = cvAnonPicks();
  if (!p.picks.length) {
    if (tip) { tip.style.display = ''; tip.textContent = '离线账是空的，没什么可剔'; }
    return;
  }
  const confirm = cvAnonStage >= 1;
  const label = p.whole ? '全部剔掉（' + p.rows.length + ' 条）' : '剔掉选中（' + cvAnonPick.size + ' 条）';
  if (el) el.textContent = confirm ? '正在剔…' : '看一眼要剔哪几条…';
  try {
    const r = await fetch('/api/lanes/codev-cost/drop', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ picks: p.picks, confirm: confirm, src: 'test' }),
    });
    const d = await r.json().catch(function () { return {}; });
    if (!r.ok || !d || !d.ok) throw new Error((d && d.error) || ('HTTP ' + r.status));
    if (!confirm) {
      cvAnonStage = 1;
      if (tip) {
        tip.style.display = '';
        tip.textContent = '将要剔 ' + Number(d.drop_n || 0) + ' 条'
          + (d.miss && d.miss.length ? '（另有 ' + d.miss.length + ' 条在离线账里找不到）' : '')
          + '，离线账剩：' + cvAnonBucketsTxt(d.buckets_after)
          + '　· 再点一下「确认剔掉」才动盘';
      }
      if (el) el.textContent = '确认剔掉 ' + Number(d.drop_n || 0) + ' 条';
      return;
    }
    cvAnonStage = 0;
    cvAnonPick.clear();
    if (tip) {
      tip.style.display = '';
      tip.textContent = '已剔 ' + Number(d.drop_n || 0) + ' 条（备份 ' + (d.backup || '无')
        + '）；离线账剩：' + cvAnonBucketsTxt(d.buckets_after);
    }
    await loadCodevCost();
  } catch (e) {
    cvAnonStage = 0;
    if (tip) { tip.style.display = ''; tip.textContent = '剔离线账没成：' + String((e && e.message) || e || ''); }
    if (el) el.textContent = label;
  }
}

// P139：并账前后各有一份中位数，把变化说成一句人话。只挑"并完之后条数真的变了"的桶，
// 不然每桶都报一遍就成了一张表——人此刻只需要知道"这一档一般会变成多少"。
function cvAnonMedianTxt(before, after) {
  const b = before || {}, a = after || {};
  const ks = Object.keys(a);
  const bits = [];
  const one = (k) => {
    const x = a[k] || {}, y = b[k] || {};
    if (x.sec == null) return '';
    const nx = Number(x.n || 0), ny = Number(y.n || 0);
    if (nx === ny && y.sec != null) return '';       // 条数没变，中位数也不会变
    const f = (v) => (v == null ? '没数' : Math.round(Number(v)) + ' 秒');
    const pf = (v) => (v == null ? '没数' : (Number(v) < 1 ? '不到 0.01 MB' : Number(v).toFixed(2) + ' MB'));
    if (y.sec == null) return k + '：' + '并完才有数（' + nx + ' 条）→ ' + f(x.sec) + ' / ' + pf(x.mb);
    return k + '：' + f(y.sec) + ' → ' + f(x.sec) + '（' + ny + ' 条 → ' + nx + ' 条）';
  };
  // 只报"中等偏上"的两条：并八条时八行都一样，人只会跳过这一整句
  const picked = ks.filter((k) => one(k)).slice(0, 2);
  picked.forEach((k) => { const t = one(k); if (t) bits.push(t); });
  if (!bits.length) return '';
  return '这一档一般：' + bits.join('；') + (ks.length > picked.length ? ' 等' : '');
}

let cvAnonAbsorbStage = 0;
async function cvAnonAbsorb(el) {
  const tip = $('codevCostAnonTip');
  const p = cvAnonPicks();
  if (!p.picks.length) {
    if (tip) { tip.style.display = ''; tip.textContent = '离线账是空的，没什么可并'; }
    return;
  }
  const confirm = cvAnonAbsorbStage >= 1;
  const label = p.whole ? '全部并入真账（' + p.rows.length + ' 条）' : '并入真账（' + cvAnonPick.size + ' 条）';
  if (el) el.textContent = confirm ? '正在并…' : '看一眼要并几条…';
  try {
    const r = await fetch('/api/lanes/codev-cost/absorb', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ picks: p.picks, confirm: confirm }),
    });
    const d = await r.json().catch(function () { return {}; });
    if (!r.ok || !d || !d.ok) throw new Error((d && d.error) || ('HTTP ' + r.status));
    if (!confirm) {
      cvAnonAbsorbStage = 1;
      // P139：并之前/之后各有一份中位数。并的是"当初没记工作号"的账，里面既可能
      // 有一条像样的正片，也可能是一条 2 KB 空壳——"这一档一般"会怎么变，
      // 是这件事最该先说清的一句（比"挤掉几条"重要）。
      const _chg = cvAnonMedianTxt(d.median_before, d.median_after);
      if (tip) {
        tip.style.display = '';
        tip.textContent = '将要并 ' + Number(d.move_n || 0) + ' 条进真账'
          + (Number(d.skip_n || 0) ? '（' + Number(d.skip_n) + ' 条真账里已经有了，跳过）' : '')
          + (d.miss && d.miss.length ? '（另有 ' + d.miss.length + ' 条找不到）' : '')
          + (Number(d.squeezed_n || 0) ? '；各桶只留 10 条，会挤掉 ' + Number(d.squeezed_n) + ' 条旧的' : '')
          + '，并完各桶：' + cvAnonBucketsTxt(d.buckets_after)
          + (_chg ? '　· ' + _chg : '')
          + '　· 再点一下「确认并进来」才动盘';
      }
      if (el) el.textContent = '确认并 ' + Number(d.move_n || 0) + ' 条';
      return;
    }
    cvAnonAbsorbStage = 0;
    cvAnonPick.clear();
    if (tip) {
      tip.style.display = '';
      tip.textContent = '已并 ' + Number(d.move_n || 0) + ' 条（真账备份 ' + (d.backup || '无')
        + ' · 离线账备份 ' + (d.backup_test || '无') + '）；真账各桶：'
        + cvAnonBucketsTxt(d.buckets_after);
    }
    await loadCodevCost();
  } catch (e) {
    cvAnonAbsorbStage = 0;
    if (tip) { tip.style.display = ''; tip.textContent = '并账没成：' + String((e && e.message) || e || ''); }
    if (el) el.textContent = label;
  }
}

// P139：语音引擎的探活账。这台机器对引擎是"时通时不通"，回执里只说"再点一次"
// 等于让人盲试；把最近几十次的通断摆出来，才看得出是"每次隔一会儿就好"还是"这段全断"。
let cvProbeOpen = false;
async function cvProbeMount() {
  const box = $('codevCostHint');
  if (!box || !box.parentNode) return;
  let d = null;
  try { d = await jget('/api/lanes/voice-probe'); } catch (e) { d = null; }
  const has = !!(d && d.has && Number(d.n) > 0);
  let btn = $('codevProbeBtn');
  let list = $('codevProbeList');
  if (!btn) {
    btn = document.createElement('a');
    btn.id = 'codevProbeBtn';
    btn.href = 'javascript:void(0)';
    btn.className = 'pv-seek';
    btn.style.marginLeft = '8px';
    btn.onclick = function () { cvProbeOpen = !cvProbeOpen; cvProbeRender(); };
  }
  const anchor = $('codevCostWinBar') || $('codevCostAnonBar') || box;
  if (!btn.parentNode) anchor.parentNode.insertBefore(btn, anchor.nextSibling);
  if (!list) {
    list = document.createElement('div');
    list.id = 'codevProbeList';
    list.style.cssText = 'display:none;margin-top:6px;max-height:140px;overflow:auto;'
      + 'min-width:340px;border:1px solid var(--line);border-radius:6px;padding:6px 8px;font-size:12px';
    if (btn.parentNode) btn.parentNode.insertBefore(list, btn.nextSibling);
  }
  S.voiceProbe = has ? d : null;
  btn.style.display = has ? '' : 'none';
  if (!has) {
    if (list) list.style.display = 'none';
    return;
  }
  cvProbeRender();
}

// P143：这本账落盘。原来只活在内存里，刷新一次"上次没成"就没了——而"上次为什么
// 没成"恰恰是第二天进来第一个要问的。按 id 存，最多留 20 条（多了没人看，也会
// 把本地存储塞满）；时间是失败那一刻的本地时分。
