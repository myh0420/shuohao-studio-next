# -*- coding: utf-8 -*-
"""P147 单测：这一档最近三条 / 上一期那一行 / 只看某一天 / 行首画幅小标 /
钉住给回执 / 悬停暂缓收起。

跑法（在项目根）：
    set PYTHONNOUSERSITE=1
    set PYTHONPATH=<root>\\scripts;<root>\\webapp;<root>\\tests\\lanes
    python tests\\lanes\\selftest_p147_batch.py
"""
import importlib
import json
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))
from _src import src_of  # noqa: E402  P192：lanes.js 已切成 12 片，读碎片拼接

import _js  # noqa: E402

OK = [0, 0]
JS = src_of("static/lanes.js")
HTML = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")

LS_STUB = r"""
var LS = {};
var localStorage = {
  getItem: function (k) { return Object.prototype.hasOwnProperty.call(LS, k) ? LS[k] : null; },
  setItem: function (k, v) { LS[k] = String(v); },
  removeItem: function (k) { delete LS[k]; }
};
function esc(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}
"""


def ok(name, cond, why=""):
    if cond:
        OK[0] += 1
        print("  ok    %s" % name)
    else:
        OK[1] += 1
        print("  FAIL  %s%s" % (name, ("  " + str(why)) if why else ""))
    return bool(cond)


def eq(name, got, want):
    return ok(name, got == want, "got=%r want=%r" % (got, want))


try:
    HL = importlib.import_module("handlers_lanes")
except Exception as e:                          # noqa: BLE001
    HL = None
    print("导入失败：%s" % e)


# ── 1. 这一档最近三条 ────────────────────────────────────────────
print("[1] 成本格：这一档最近三条（点时刻摊开）")
if _js.node_exe():
    parts = [LS_STUB, "var S = { codevCost: { buckets: {} } };"] + _js.pull(
        JS, ["cvAgoRows", "cvAgoHtml", "cvCostAgoHtml", "cvCostAgoTxt"])
    got, err = _js.run_node(parts, """
      S.codevCost.buckets = {
        '4K|off|full': [
          { at: '2026-12-26 10:00:00', sec: 16.5, mb: 12.4, kind: 'full' },
          { at: '2026-12-27 11:00:00', sec: 16.5, mb: 12.1, kind: 'full' },
          { at: '2026-12-28 16:19:00', sec: 120, mb: 8.0, kind: 'full' },
          { at: '2026-12-28 16:24:00', sec: 16.5, mb: 12.6, kind: 'full' } ],
        '1080|off|try': [
          { at: '2026-12-20 09:00:00', sec: 3.2, mb: 1.1, kind: 'try' } ] };
      var rows3 = cvAgoRows('4K|off|full');
      var rows1 = cvAgoRows('1080|off|try');
      var rows0 = cvAgoRows('nope');
      var htmlK1 = cvAgoHtml('4K|off|full');
      var html0 = cvAgoHtml('nope');
      var linkOk = cvCostAgoHtml('2026-12-28 16:24:00', '4K|off|full');
      var linkNone = cvCostAgoHtml('2026-12-28 16:24:00', 'nope');
      var linkNoAt = cvCostAgoHtml('', '4K|off|full');
      out = { n3: rows3.length, first: rows3[0].at, last: rows3[2].at,
              n1: rows1.length, n0: rows0.length,
              htmlK1: htmlK1, html0: html0,
              linkOk: linkOk, linkNone: linkNone, linkNoAt: linkNoAt,
              plain: cvCostAgoTxt('2026-12-28 16:24:00') };
    """)
    ok("算得出来", bool(got), err)
    if got:
        eq("四条账只摊最近三条", got.get("n3"), 3)
        eq("越新在上（第一条是 16:24 那条）", got.get("first"), "2026-12-28 16:24:00")
        eq("砍掉的是最旧那条（末条 12-27）", got.get("last"), "2026-12-27 11:00:00")
        eq("只有一条就摊一条（不凑数）", got.get("n1"), 1)
        eq("没有这一档就一条都不摊", got.get("n0"), 0)
        h = str(got.get("htmlK1") or "")
        ok("摊开层写了是哪一档", "4K|off|full" in h, h[:120])
        ok("秒数换算成人话（17 秒 / 2.0 分钟）", "17 秒" in h and "2.0 分钟" in h, h[:200])
        ok("体积带一位小数", "12.6 MB" in h, h[:200])
        ok("分辨率从这一档的键里取（4K）", "4K" in h, h[:200])
        ok("时刻只写到分", "12-28 16:24" in h, h[:200])
        eq("这一档没账就不出整块", got.get("html0"), "")
        lk = str(got.get("linkOk") or "")
        ok("有账时那句包成可点（data-cvage）", "data-cvage" in lk, lk[:160])
        ok("可点那句从逗号起手（不重复逗号）", lk.startswith("，") and not lk.startswith("，，"), lk[:40])
        ok("可点那句文字仍是原来那句", "这一档最近一次是" in lk, lk[:160])
        ln = str(got.get("linkNone") or "")
        ok("这一档没账时退回纯文字（点了也没东西摊，就不给链接）",
           "data-cvage" not in ln and "最近一次是" in ln, ln[:120])
        eq("没有时刻时一个字都不加（给了链接也不出）", got.get("linkNoAt"), "")
        ok("纯文本那半没被改动（核对时还是原样一句）",
           str(got.get("plain") or "").startswith("，这一档最近一次是"), got.get("plain"))
else:
    print("  跳过：这台 node 不在 PATH 上")


# ── 2. 上一期那一行 ────────────────────────────────────────────
print("[2] 告警条：上一期那个时刻可点，点了摊那一期")
if _js.node_exe():
    parts = [LS_STUB, "var S = {};"] + _js.pull(
        JS, ["ltDeltaTxt", "ltPrevHtml", "ltFoldHtml"])
    got, err = _js.run_node(parts, """
      var hist = [
        { at: '2026-12-27 10:00:00', src: 'boot', jobs: 300,
          rows: [ { lane: 'codev', cold_ms: 120 } ] },
        { at: '2026-12-28 18:00:00', src: 'timer', jobs: 320,
          rows: [ { lane: 'codev', cold_ms: 100 } ] },
        { at: '2026-12-29 16:00:00', src: 'timer', jobs: 330,
          rows: [ { lane: 'codev', cold_ms: 5.15 } ] },
        { at: '2026-12-29 17:10:00', src: 'timer', jobs: 335,
          rows: [ { lane: 'codev', cold_ms: 304.93 } ] } ];
      var plain = ltDeltaTxt(hist, 'codev', '2026-12-29 17:10:00', 304.93);
      var linked = ltDeltaTxt(hist, 'codev', '2026-12-29 17:10:00', 304.93, true);
      S.ltDoc = { at: '2026-12-29 17:10:00', history: hist };
      var panel = ltPrevHtml('2026-12-29 16:00:00');
      var panelMiss = ltPrevHtml('2026-12-01 00:00:00');
      var panelNone = ltPrevHtml('');
      out = { plain: plain, linked: linked, panel: panel,
              panelMiss: panelMiss, panelNone: panelNone };
    """)
    ok("算得出来", bool(got), err)
    if got:
        pl = str(got.get("plain") or "")
        lk = str(got.get("linked") or "")
        ok("不传开关时还是纯文字（老调用与核对不受影响）",
           "data-ltprev" not in pl and "比上一期（12-29 16:00）慢" in pl, pl)
        ok("传了开关就把那个时刻包成可点", 'data-ltprev="2026-12-29 16:00:00"' in lk, lk[:200])
        ok("包成链接后句子照样读得通（上一期（12-29 16:00））",
           "上一期（" in lk and "12-29 16:00" in lk and "慢 59" in lk, lk[:200])
        pn = str(got.get("panel") or "")
        ok("摊开层说清黄底那行就是上一期", "黄底" in pn and "12-29 16:00" in pn, pn[:200])
        ok("摊开层用的是同一张表（不另造一张）", "列表耗时：近 4 期" in pn, pn[:200])
        ok("摊开层把那一期标成「这一期」那一格（同一套记号）", "← 这一期" in pn, pn[:200])
        eq("账里没有那一期就不摊（不编一行出来）", got.get("panelMiss"), "")
        eq("没给时刻就不摊", got.get("panelNone"), "")
else:
    print("  跳过：这台 node 不在 PATH 上")


# ── 3. 只看某一天 ──────────────────────────────────────────────
print("[3] 摊开层：点某一天只留那天量出来的几次")
if _js.node_exe():
    stub = r"""
var BOX = null;
var TIP = null;
// P148：这一层多了一句「一共多少、散在几天」的计数块——它读 S.roweight（真页面有，
// 这个桩原来没给），appendChild 也会收到两个元素，按 id 分开收。
var SCOPE = null;
var S = { roweight: { all_n: 12, brief: [
  { at: '2026-12-27 11:20:00' }, { at: '2026-12-28 09:12:00' },
  { at: '2026-12-29 10:00:00' }, { at: '2026-12-29 11:00:00' } ] } };
var $ = function (id) { return id === 'rowWeightBrief' ? BOX : null; };
var document = {
  getElementById: function (id) {
    if (id === 'rowWeightDayTip') return TIP;
    if (id === 'rowWeightDayScope') return SCOPE;
    return null;
  },
  createElement: function (t) {
    return { tagName: String(t).toUpperCase(), style: {}, dataset: {}, hidden: true,
             textContent: '', onclick: null };
  }
};
function mkRow(day) {
  return { tagName: 'DIV', dataset: { rwday: day }, hidden: false, style: {}, textContent: '' };
}
function mkLink(day) {
  return { tagName: 'A', dataset: { rwday: day }, hidden: false, style: {}, textContent: '' };
}
"""
    parts = [LS_STUB, stub, "let roweightDay = '';",
             _js.func_of(JS, "roweightDayScopeTxt"),
             _js.func_of(JS, "roweightDayPick")]
    got, err = _js.run_node(parts, """
      var rows = [mkRow('12-29'), mkRow('12-29'), mkRow('12-28')];
      var link = mkLink('12-29');
      var items = rows.concat([link]);
      BOX = { querySelectorAll: function (sel) { return items; },
              appendChild: function (e) {
                if (String(e.id || '') === 'rowWeightDayScope') { SCOPE = e; } else { TIP = e; }
              } };
      var r1 = roweightDayPick('12-29');
      var after1 = { r1: r1,
                     rows: rows.map(function (x) { return !!x.hidden; }),
                     link_weight: link.style.fontWeight,
                     tip: TIP ? TIP.textContent : '', tip_hidden: TIP ? !!TIP.hidden : null,
                     scope: SCOPE ? SCOPE.textContent : '',
                     scope_hidden: SCOPE ? !!SCOPE.hidden : null };
      var r2 = roweightDayPick('12-29');
      var after2 = { r2: r2,
                     rows: rows.map(function (x) { return !!x.hidden; }),
                     link_weight: link.style.fontWeight,
                     tip_hidden: TIP ? !!TIP.hidden : null,
                     scope_hidden: SCOPE ? !!SCOPE.hidden : null };
      var r3 = roweightDayPick('12-2x');
      var after3 = { r3: r3, rows: rows.map(function (x) { return !!x.hidden; }) };
      // 先选 12-28，再点 12-29：应该换成 12-29（不是两个都藏起来）
      BOX = { querySelectorAll: function (sel) { return items; },
              appendChild: function (e) {
                if (String(e.id || '') === 'rowWeightDayScope') { SCOPE = e; } else { TIP = e; }
              } };
      roweightDayPick('12-28');
      var mid = rows.map(function (x) { return !!x.hidden; });
      roweightDayPick('12-29');
      var swap = rows.map(function (x) { return !!x.hidden; });
      out = { a1: after1, a2: after2, a3: after3, mid: mid, swap: swap };
    """)
    ok("算得出来", bool(got), err)
    if got:
        a1 = got.get("a1") or {}
        eq("选中 12-29：那天两行都留着、别天那行藏起来", a1.get("rows"), [False, False, True])
        eq("返回的是当前选中的那天", a1.get("r1"), "12-29")
        eq("上面那句里的日期加粗（能看出筛的是哪天）", a1.get("link_weight"), "600")
        ok("给了提示句（不是静默消失几行）", "再点一次这天" in str(a1.get("tip") or ""),
           a1.get("tip"))
        ok("筛着的时候有一句「现在只列哪天」的计数（P148 加的那句）",
           "现在只列 12-29" in str(a1.get("scope") or ""), a1.get("scope"))
        eq("那句计数是露出来的", a1.get("scope_hidden"), False)
        eq("提示句是露出来的", a1.get("tip_hidden"), False)
        a2 = got.get("a2") or {}
        eq("再点同一天：全部恢复", a2.get("rows"), [False, False, False])
        eq("再点同一天：返回空（表示没筛）", a2.get("r2"), "")
        eq("再点同一天：日期不再加粗", a2.get("link_weight"), "")
        eq("再点同一天：提示句收起", a2.get("tip_hidden"), True)
        eq("再点同一天：那句计数也收起", a2.get("scope_hidden"), True)
        a3 = got.get("a3") or {}
        eq("不像日期的输入不动任何行", a3.get("rows"), [False, False, False])
        eq("不像日期的输入返回空", a3.get("r3"), "")
        eq("先选 12-28", got.get("mid"), [True, True, False])
        eq("再点 12-29 是换筛（不是两个都藏）", got.get("swap"), [False, False, True])
else:
    print("  跳过：这台 node 不在 PATH 上")


# ── 4. 行首画幅小标 ────────────────────────────────────────────
print("[4] 列表行首：画幅小标（横竖一眼分得出）")
if _js.node_exe():
    parts = [LS_STUB] + _js.pull(JS, ["arPillHtml"])
    got, err = _js.run_node(parts, """
      out = { v: arPillHtml('9:16'), h: arPillHtml('16:9'), sq: arPillHtml('1:1'),
              none: arPillHtml(''), sp: arPillHtml(' 9:16 '), odd: arPillHtml('竖屏'),
              esc: arPillHtml('9:16"') };
    """)
    ok("算得出来", bool(got), err)
    if got:
        v = str(got.get("v") or "")
        ok("竖的带 class（样式能对上）", 'class="ar-pill"' in v, v)
        ok("竖的在悬停里写「竖屏」", "竖屏" in v, v)
        ok("竖的写着画幅原文", ">9:16<" in v, v)
        ok("悬停里教了怎么筛同一画幅（P148 起改成点小标直接筛）",
           "只列这个画幅的行" in v, v)
        ok("横的写「横屏」", "横屏" in str(got.get("h") or ""), got.get("h"))
        ok("方的写「方图」", "方图" in str(got.get("sq") or ""), got.get("sq"))
        eq("没有画幅就一个小标都不出", got.get("none"), "")
        ok("前后空格不影响", ">9:16<" in str(got.get("sp") or ""), got.get("sp"))
        ok("认不出的写法也照原样标（不猜横竖）",
           ">竖屏<" in str(got.get("odd") or "") and "横屏" not in str(got.get("odd") or ""),
           got.get("odd"))
        ok("引号被转义（不会把 title 拆开）", "&quot;" in str(got.get("esc") or ""), got.get("esc"))
else:
    print("  跳过：这台 node 不在 PATH 上")


# ── 5. 钉住回执与悬停暂缓 ──────────────────────────────────────
print("[5] 回话：钉住给回执、悬停时不消失")
if _js.node_exe():
    stub = r"""
var NOTE = { text: '', kind: '', act: null, hidden: true, dataset: {}, className: '',
             onmouseenter: null, onmouseleave: null, kids: [],
             querySelector: function (sel) {
               var hit = null;
               this.kids.forEach(function (k) {
                 if (!k.removed && k.className === 'note-hover-tip') hit = k;
               });
               return hit;
             },
             appendChild: function (e) { this.kids.push(e); } };
var $ = function (id) { return id === 'jobNote' ? NOTE : null; };
// P148：悬停时会补一句看得见的提示（真页面靠 createElement 造那个 span）
var document = {
  createElement: function (t) {
    return { tag: t, className: '', style: {}, textContent: '',
             remove: function () { this.removed = true; } };
  }
};
function jobNote(t, k, act) {
  NOTE.text = String(t == null ? '' : t);
  NOTE.kind = String(k || '');
  NOTE.act = act || null;
  // P149 起 act 可以是数组（钉住后挂两颗手），统一摊成 acts
  NOTE.acts = Array.isArray(act) ? act.slice() : (act ? [act] : []);
  NOTE.hidden = !NOTE.text;
  NOTE.onmouseenter = null;
  NOTE.onmouseleave = null;
}
"""
    parts = [LS_STUB, stub, "let jobNoteAutoT = null;", _js.func_of(JS, "jobNoteAuto")]
    got, err = _js.run_node(parts, """
      jobNoteAuto('已重对：扫了 190 个目录 / 5ms', 'ok', 5000);
      var shown = { text: NOTE.text, auto: NOTE.dataset.auto,
                    has_enter: typeof NOTE.onmouseenter === 'function',
                    has_leave: typeof NOTE.onmouseleave === 'function',
                    timer: jobNoteAutoT ? 1 : 0 };
      NOTE.onmouseenter();
      var hover = { timer: jobNoteAutoT ? 1 : 0, auto: NOTE.dataset.auto };
      NOTE.onmouseleave();
      var left = { timer: jobNoteAutoT ? 1 : 0 };
      if (NOTE.acts[0]) NOTE.acts[0].run();
      var pinned = { text: NOTE.text, auto: NOTE.dataset.auto, timer: jobNoteAutoT ? 1 : 0,
                     label_after: NOTE.acts[0] ? NOTE.acts[0].label : null,
                     hands: NOTE.acts.map(function (x) { return x && x.label; }) };
      clearTimeout(jobNoteAutoT);
      jobNoteAutoT = null;
      out = { shown: shown, hover: hover, left: left, pinned: pinned };
    """)
    ok("算得出来", bool(got), err)
    if got:
        sh = got.get("shown") or {}
        eq("回话照写", sh.get("text"), "已重对：扫了 190 个目录 / 5ms")
        eq("标了自动收起", sh.get("auto"), "1")
        ok("挂了进出的两个监听", sh.get("has_enter") is True and sh.get("has_leave") is True, sh)
        ok("一挂上就开始按秒计时", sh.get("timer"), 1)
        hv = got.get("hover") or {}
        eq("鼠标停在回话上：计时被撤（不会在眼皮底下消失）", hv.get("timer"), 0)
        eq("停住时仍标着 auto（只是暂缓，不是钉住）", hv.get("auto"), "1")
        eq("鼠标移开：重新起计时（从整段时长算，不是接着剩的零点几秒）",
           (got.get("left") or {}).get("timer"), 1)
        pi = got.get("pinned") or {}
        ok("钉住之后回话末尾有「已钉住」（三字回执）",
           str(pi.get("text") or "").endswith("　已钉住"), pi.get("text"))
        ok("钉住后正文一字不改（只多三个字）",
           str(pi.get("text") or "").startswith("已重对：扫了 190 个目录 / 5ms"), pi.get("text"))
        ok("钉住后不再是自动收起", pi.get("auto") is None, pi)
        ok("钉住后计时停掉（不会被悄悄收走）", pi.get("timer") == 0, pi)
        ok("钉住后挂的是「取消钉住」（P148 起钉住不再是单向的）", pi.get("label_after") == "取消钉住", pi)
        ok("钉住后一共三颗手（P149 多「留到离开这屏」，P150 再多「留到我不要」）",
           pi.get("hands") == ["取消钉住", "留到离开这屏", "留到我不要"], pi)
else:
    print("  跳过：这台 node 不在 PATH 上")


# ── 6. 源码与导出的接线 ───────────────────────────────────────
print("[6] 六处改动都接上了页面，也都导出了")
ok("成本格那句换成了可点那一版", "cvCostAgoHtml(lastAt, k)" in JS)
ok("成本格里绑了点的处理", "bar.querySelector('[data-cvage]')" in JS)
ok("切档时摊开层跟着换账", "if (cvAgoOn) cvAgoMount(false);" in JS)
ok("告警条那一段传了可点开关",
   "ltDeltaTxt(hist0, a && a.lane, d && d.at, a && a.now_ms, true)" in JS)
ok("告警条把账留给摊开层用（S.ltDoc）", "S.ltDoc = d;" in JS)
ok("告警条绑了上一期的点击", "bar.querySelectorAll('[data-ltprev]')" in JS)
ok("摊开层那句把按天折的可点版接在合计之后", "+ roweightSpanTxt(rows, true)" in JS)
ok("摊开层每行带了是哪一天", 'data-rwday="' + "' + esc(day) + '" + '"' in JS)
ok("摊开层重画时重置筛（不会带着上一趟的筛）", "roweightDay = '';" in JS)
ok("摊开层绑了按天那颗钉子", "a.onclick = function () { roweightDayPick(String(a.dataset.rwday || ''));" in JS)
ok("行首挂了画幅小标", "${arPillHtml(j.ar)}" in JS)
eq("旧的两处灰字已经不再重复画幅", JS.count("if (j.ar) bits.push(j.ar);"), 0)
ok("样式的字号没有退回小字（P121 的规矩）", ".ar-pill{" in HTML and "font-size:12px" in HTML)
ok("悬停暂缓用的是进出两个监听（P148 起顺手挂可见提示，判据跟着改）",
   "el.onmouseenter = function () { clearT(); hoverTip(true); };" in JS
   and "el.onmouseleave = function () { hoverTip(false); if (el.dataset.auto === '1') arm(); };" in JS)
ok("钉住后把「已钉住」写在回话末尾（P148 多一颗取消钉住，P149 多一颗留到这屏，P150 再多一颗留到我不要）",
   "jobNote(text + '　已钉住', kind, [" in JS
   and "{ label: '取消钉住', run: unpin }" in JS
   and "{ label: '留到离开这屏', run: keep }" in JS
   and "{ label: '留到我不要', run: keepHard }" in JS)
ok("六个新函数都导出了",
   "cvAgoRows, cvAgoHtml, cvCostAgoHtml, cvAgoMount, ltPrevHtml, ltPrevMount," in JS
   and "roweightDayPick, arPillHtml," in JS)


# ── 7. 真账核对 ───────────────────────────────────────────────
print("[7] 真账：这一档与那几期都真在账里")
BASE = "http://127.0.0.1:8799"


def _get(path):
    try:
        with urllib.request.urlopen(BASE + path, timeout=15) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception as e:                       # noqa: BLE001
        print("  取不到 %s：%s" % (path, e))
        return None


cost = _get("/api/lanes/codev-cost")
if cost:
    buckets = cost.get("buckets") or {}
    ok("成本账回来了", bool(buckets), list(buckets.keys())[:4])
    k4 = "4K|off|full"
    rows = buckets.get(k4) or []
    ok("4K|off|full 这一档还在", bool(rows), list(buckets.keys()))
    if rows:
        ok("这一档每条都带时刻与秒数",
           all(r.get("at") and r.get("sec") is not None for r in rows), rows[:2])
else:
    ok("成本账回来了", False, "接口没回")

lt = _get("/api/lanes/list-time")
if lt:
    hist = lt.get("history") or []
    ok("列表耗时账回来了", bool(hist), len(hist))
    ok("每期都带 at 与 rows", all(h.get("at") and "rows" in h for h in hist), hist[:2])
    ok("期数够比上一期（≥2 期）", len(hist) >= 2, len(hist))
else:
    ok("列表耗时账回来了", False, "接口没回")


print("\nP147 单测：%d 过 / %d 挂（共 %d）" % (OK[0], OK[1], OK[0] + OK[1]))
sys.exit(1 if OK[1] else 0)
