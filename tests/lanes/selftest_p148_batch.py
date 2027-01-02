# -*- coding: utf-8 -*-
"""P148 单测：账里那条时刻跳到片子 / 某一期的逐支路原始读数 / 按天筛后说清天数 /
画幅小标点了就筛 / 钉住给「取消钉住」/ 悬停给看得见的提示。

跑法（在项目根）：
    set PYTHONNOUSERSITE=1
    set PYTHONPATH=<root>\\scripts;<root>\\webapp;<root>\\tests\\lanes
    python tests\\lanes\\selftest_p148_batch.py
"""
import sys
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


# ── 1. 成本格摊开层：那条时刻能点 ──────────────────────────────
print("[1] 成本格摊开层：某一条的时刻点开那条片子")
if _js.node_exe():
    stub = r"""
var S = { codevCost: { buckets: {} },
          jobs: [ { id: 'b8846b83', started_at: '2026-12-28 16:24:39' } ] };
var OPENED = [];
function openDetail(jid) { OPENED.push(String(jid)); return Promise.resolve(); }
var NOTES = [];
function jobNote(t, k) { NOTES.push({ t: String(t == null ? '' : t), k: String(k || '') }); }
"""
    parts = [LS_STUB, stub] + [_js.func_of(JS, n) for n in
                               ["cvAgoRows", "cvAgoHtml", "cvAgoJump", "cvAgoRowOf"]]
    got, err = _js.run_node(parts, """
      S.codevCost.buckets = {
        '4K|off|full': [
          { at: '2026-12-28 16:19:01', job: 'b8846b83', sec: 16.5, mb: 6.487, kind: 'full' },
          { at: '2026-12-27 10:00:00', sec: 16.5, mb: 12.1, kind: 'full' },
          { at: '2026-12-28 16:24:39', job: 'b8846b83', sec: 16.5, mb: 6.487, kind: 'full' } ],
        '1080|off|try': [
          { at: '2026-12-20 09:00:00', sec: 3.2, mb: 1.1, kind: 'try' } ] };
      var htmlK = cvAgoHtml('4K|off|full');
      var htmlOld = cvAgoHtml('1080|off|try');
      var r1 = cvAgoJump('b8846b83', '2026-12-28 16:24:39');
      var r2 = cvAgoJump('', '2026-12-28 16:24:39');
      var r3 = cvAgoJump('deadbeef', '2020-01-01 00:00:00');
      var r4 = cvAgoJump('', '');
      out = { htmlK: htmlK, htmlOld: htmlOld, r1: r1, r2: r2, r3: r3, r4: r4,
              opened: OPENED, notes: NOTES };
    """)
    ok("算得出来", bool(got), err)
    if got:
        hk = str(got.get("htmlK") or "")
        ok("有任务号的时刻成了链接（data-cvjump）", "data-cvjump" in hk, hk[:200])
        ok("链接上带着任务号本身", 'data-cvjump="b8846b83"' in hk, hk[:200])
        ok("链接上还带着账里那个完整时刻（退一步按时刻找）",
           'data-cvat="2026-12-28 16:24:39"' in hk, hk[:200])
        eq("同一档两条都写了任务号，所以两条都是链接", hk.count("data-cvjump="), 2)
        ho = str(got.get("htmlOld") or "")
        ok("老账没记任务号时只写时刻、不给假链接", "data-cvjump" not in ho and "12-20 09:00" in ho, ho[:200])
        ok("提示句告诉人带虚线的能点", "时刻带虚线的能点开那条片子" in hk, hk[:240])
        eq("按任务号命中就打开那条片子", got.get("r1"), "b8846b83")
        eq("只给时刻也能退一步对上（同一条）", got.get("r2"), "b8846b83")
        eq("找不到就不打开任何东西", got.get("r3"), "")
        eq("两样都没有也不打开", got.get("r4"), "")
        notes = got.get("notes") or []
        eq("落空时一共只回了两句话（不刷屏）", len(notes), 2)
        if notes:
            ok("落空那句说清「账里有、列表里没有」",
               "账里有这条" in notes[0]["t"] and "翻不到" in notes[0]["t"], notes[0]["t"])
            ok("落空那句点明片子大概被删了（不是页面出问题）",
               "删" in notes[0]["t"], notes[0]["t"])
            eq("落空是提醒色，不是错误色", notes[0]["k"], "warn")
        eq("命中时不再多嘴（开了详情就够了）", len(got.get("opened") or []), 2)
else:
    print("  跳过：这台 node 不在 PATH 上")


# ── 2. 一行的原始读数 ─────────────────────────────────────────
print("[2] 列表耗时表：点一行看这一期各支路原始读数")
if _js.node_exe():
    parts = [LS_STUB, _js.const_of(JS, "LT_LANES"), "var S = {};",
             # P155：这张表里的支路名改走中文名（laneName），桩里要带上取名口径
             (_js.const_of(JS, "LANE_TITLE") or ""), (_js.func_of(JS, "laneName") or "")] + [
        _js.func_of(JS, n) for n in ["ltHasKey", "ltRowGapWhy", "ltRowDetailHtml", "ltRowGapTxt"]]
    got, err = _js.run_node(parts, """
      var hist = [
        { at: '2026-12-29 16:00:00', src: 'timer', jobs: 330,
          rows: [ { lane: 'codev', cold_ms: 15855.1, hot_ms: 481.7, bytes: 199270, jobs: 226 },
                  { lane: 'talk', cold_ms: 640, hot_ms: 40, bytes: 4096, jobs: 8 } ] },
        { at: '2026-12-29 18:00:00', src: 'boot',
          rows: [ { lane: 'codev', cold_ms: 452.2, hot_ms: 0 } ] } ];
      var full = ltRowDetailHtml(hist, '2026-12-29 16:00:00');
      var noJobs = ltRowDetailHtml(hist, '2026-12-29 18:00:00');
      var miss = ltRowDetailHtml(hist, '2026-01-01 00:00:00');
      var noRows = ltRowDetailHtml([ { at: '2026-12-29 19:00:00', rows: [] } ], '2026-12-29 19:00:00');
      out = { full: full, noJobs: noJobs, miss: miss, noRows: noRows };
    """)
    ok("算得出来", bool(got), err)
    if got:
        f = str(got.get("full") or "")
        ok("头一句写明是哪一期（去掉年份）", "这一期（12-29 16:00:00" in f, f[:200])
        ok("头一句写明这一期是定时量的", "定时量的" in f, f[:200])
        ok("头一句带上当期列表条数", "当期列表 330 条" in f, f[:200])
        ok("冷耗时过了 1 秒就说成秒（15855ms → 15.86 秒）", "冷 15.86 秒" in f, f[:240])
        ok("热耗时不足 1 秒照原样给毫秒", "热 482ms" in f, f[:240])
        ok("带上行自己的条数", "226 条" in f, f[:240])
        ok("每条多少算得对（15855.1 / 226 ≈ 70.16）", "每条 70.16ms" in f, f[:240])
        ok("体积按 KB 写", "195 KB" in f, f[:240])
        ok("两条支路都列出来", "codev" in f and "talk" in f, f[:240])
        n = str(got.get("noJobs") or "")
        ok("没记条数就说条数没记，不假装是 0 条", "条数没记" in n, n[:200])
        ok("没记当期条数时头一句不提条数", "当期列表" not in n, n[:200])
        ok("这一期是启动量的就说启动量的", "启动量的" in n, n[:200])
        eq("账里没有那一期就不摊（不编一期出来）", got.get("miss"), "")
        eq("那一期没有分表行也不摊空壳", got.get("noRows"), "")
        ok("末尾说清冷热的区别与怎么收起", "冷 = 缓存空时量的" in f and "再点这一行收起" in f, f[:320])
else:
    print("  跳过：这台 node 不在 PATH 上")


# ── 3. 点开与收起（同一行点第二下） ────────────────────────────
print("[3] 列表耗时表：点开就地摊开、再点收起（并绑得上行）")
if _js.node_exe():
    stub = r"""
var ROWS = [
  { at: '2026-12-29 16:00:00', src: 'boot', jobs: 10,
    rows: [ { lane: 'codev', cold_ms: 120, hot_ms: 30, bytes: 1024, jobs: 2 } ] },
  { at: '2026-12-29 18:00:00', src: 'timer', jobs: 12,
    rows: [ { lane: 'codev', cold_ms: 100, hot_ms: 20, bytes: 2048, jobs: 3 } ] } ];
var S = { ltDoc: { history: ROWS } };
var KIDS = [];
var CONTAINER = { insertBefore: function (el, ref) { KIDS.push(el); }, removeChild: function () {} };
var HOST = { parentNode: CONTAINER, nextSibling: null, nextElementSibling: null };
var TABLE = { parentNode: HOST };
var TR = { dataset: { ltrow: '2026-12-29 18:00:00' }, closest: function () { return TABLE; } };
var document = {
  createElement: function (tag) {
    return { tag: tag, className: '', dataset: {}, innerHTML: '', hidden: false,
             remove: function () { this.removed = true; } };
  }
};
"""
    parts = [LS_STUB, _js.const_of(JS, "LT_LANES"), stub,
             (_js.const_of(JS, "LANE_TITLE") or ""), (_js.func_of(JS, "laneName") or "")] + [
        _js.func_of(JS, n) for n in ["ltHasKey", "ltRowGapWhy", "ltRowDetailHtml", "ltRowGapTxt", "ltRowPick", "ltWireRows"]]
    got, err = _js.run_node(parts, """
      var r1 = ltRowPick('2026-12-29 18:00:00', TR);
      var box1 = KIDS[KIDS.length - 1];
      var first = { r: r1, n: KIDS.length, cls: box1.className,
                    at: box1.dataset.at, hidden: box1.hidden,
                    hasCold: String(box1.innerHTML).indexOf('冷') >= 0 };
      HOST.nextElementSibling = box1;
      var r2 = ltRowPick('2026-12-29 18:00:00', TR);
      var second = { r: r2, removed: !!box1.removed };
      HOST.nextElementSibling = null;
      var r3 = ltRowPick('2026-12-29 16:00:00', TR);
      var box3 = KIDS[KIDS.length - 1];
      var third = { r: r3, at: box3.dataset.at, atTxt: '16:00:00' };
      var WIRED = [];
      var ROOT = { querySelectorAll: function () {
        return [ { dataset: { ltrow: '2026-12-29 16:00:00' }, onclick: null },
                 { dataset: { ltrow: '2026-12-29 18:00:00' }, onclick: null } ]; } };
      var nWired = ltWireRows(ROOT);
      out = { first: first, second: second, third: third, nWired: nWired,
              wired: typeof ROOT.querySelectorAll === 'function' };
    """)
    ok("算得出来", bool(got), err)
    if got:
        f = got.get("first") or {}
        eq("点一行返回摊的是哪一期", f.get("r"), "2026-12-29 18:00:00")
        eq("摊开块挂在表后面（不是另起一页）", f.get("n"), 1)
        eq("块上有自己的类名（找得到、也好清）", f.get("cls"), "lt-row-detail")
        eq("块上记着是哪一期", f.get("at"), "2026-12-29 18:00:00")
        eq("块是露出来的", f.get("hidden"), False)
        ok("块里真有那一期的读数", f.get("hasCold") is True, f)
        s = got.get("second") or {}
        eq("再点同一行：收起（返回空）", s.get("r"), "")
        eq("再点同一行：把块从页上摘掉（不留一份旧数据）", s.get("removed"), True)
        t = got.get("third") or {}
        eq("换一行：摊的是新那期", t.get("r"), "2026-12-29 16:00:00")
        eq("换一行：块上记的也是新那期", t.get("at"), "2026-12-29 16:00:00")
        eq("渲染完绑得上每一行", got.get("nWired"), 2)
else:
    print("  跳过：这台 node 不在 PATH 上")


# ── 4. 按天筛后把天数说清 ──────────────────────────────────────
print("[4] 骨架摊开层：筛到某一天之后，「一共多少 / 散在几天」说清")
if _js.node_exe():
    parts = [LS_STUB] + _js.pull(JS, ["roweightDayScopeTxt"])
    got, err = _js.run_node(parts, """
      var brief = [
        { at: '2026-12-27 11:20:00', rows: 24, mode: 147, n_mode: 9, second: 118, n_second: 5 },
        { at: '2026-12-28 09:12:00', rows: 24, mode: 147, n_mode: 9, second: 118, n_second: 4 },
        { at: '2026-12-29 22:07:00', rows: 24, mode: 147, n_mode: 9, second: 118, n_second: 4 },
        { at: '2026-12-29 22:08:00', rows: 24, mode: 147, n_mode: 9, second: 118, n_second: 4 },
        { at: '2026-12-29 22:09:00', rows: 24, mode: 147, n_mode: 9, second: 118, n_second: 4 } ];
      out = { one: roweightDayScopeTxt(brief, '12-29', 12),
              two: roweightDayScopeTxt(brief, '12-27', 12),
              noAll: roweightDayScopeTxt(brief, '12-29', 0),
              bad: roweightDayScopeTxt(brief, '2026-12-29', 12),
              none: roweightDayScopeTxt([], '12-29', 12) };
    """)
    ok("算得出来", bool(got), err)
    if got:
        one = str(got.get("one") or "")
        ok("先说这一路一共量过多少（全路，不是这一天）", "一共量过 12 次" in one, one)
        ok("摊开这几行散在几天也说了", "散在 3 天" in one, one)
        ok("哪天各多少次列得出来", "12-29 3 次" in one and "12-27 1 次" in one, one)
        ok("最后一句说现在只列哪天几次", "现在只列 12-29 这一天的 3 次" in one, one)
        two = str(got.get("two") or "")
        ok("换一天：那句跟着换（现在只列 12-27 这一天的 1 次）",
           "现在只列 12-27 这一天的 1 次" in two, two)
        na = str(got.get("noAll") or "")
        ok("账里没给总次数时退回摊开这几行的条数（不写 0 次）",
           "一共量过 5 次" in na and "一共量过 0 次" not in na, na)
        eq("给的是整串日期（不是 MM-DD）就整句不出现", got.get("bad"), "")
        eq("没有采样时整句不出现", got.get("none"), "")
else:
    print("  跳过：这台 node 不在 PATH 上")


# ── 5. 画幅小标点一下就筛 ──────────────────────────────────────
print("[5] 行首画幅小标：点一下就按这个画幅筛，再点撤掉")
if _js.node_exe():
    stub = r"""
var Q = { value: '', selectionStart: 0, focused: false, events: [],
          setSelectionRange: function () {}, focus: function () { Q.focused = true; },
          dispatchEvent: function (e) { Q.events.push(e.type); } };
var $ = function (id) { return id === 'jobQ' ? Q : null; };
"""
    parts = [LS_STUB, stub] + [_js.func_of(JS, n) for n in ["arPillHtml", "qArPick", "qArActive"]]
    got, err = _js.run_node(parts, """
      var pill = arPillHtml('9:16');
      Q.value = '';
      var r1 = qArPick('9:16');
      var v1 = Q.value;
      var r2 = qArPick('9:16');
      var v2 = Q.value;
      Q.value = '原因:C6';
      qArPick('16:9');
      var v3 = Q.value;
      Q.value = '画幅:9:16 原因:C6';
      qArPick('9:16');
      var v4 = Q.value;
      var r5 = qArPick('');
      out = { pill: pill, r1: r1, v1: v1, r2: r2, v2: v2, v3: v3, v4: v4, r5: r5,
              events: Q.events.length };
    """)
    ok("算得出来", bool(got), err)
    if got:
        p = str(got.get("pill") or "")
        ok("小标是颗能点的链接（不再是纯文字）", "<a" in p and "data-arpill=" in p, p)
        ok("链接上带着画幅原文", 'data-arpill="9:16"' in p, p)
        ok("仍带着画幅类名（样式对得上）", 'class="ar-pill"' in p, p)
        ok("悬停说清点了会怎样（筛同一画幅、再点撤掉）",
           "只列这个画幅的行" in p and "再点一次撤掉" in p, p)
        ok("仍写着横竖", "竖屏" in p, p)
        eq("点了就返回真（页面上会有动静）", got.get("r1"), True)
        eq("往空的搜框里填「画幅:9:16」", got.get("v1"), "画幅:9:16")
        eq("再点一次撤掉（回到全部）", got.get("v2"), "")
        eq("原有查询不动，只在后面接一个", got.get("v3"), "原因:C6 画幅:16:9")
        eq("撤掉时只摘那一段、别的条件留着", got.get("v4"), "原因:C6")
        eq("没给画幅就不动", got.get("r5"), False)
        ok("每次改动都走输入事件（写账那条老路）", got.get("events") == 4, got.get("events"))
else:
    print("  跳过：这台 node 不在 PATH 上")


# ── 6. 钉住给「取消钉住」、悬停给看得见的提示 ──────────────────
print("[6] 回话：钉住能取消、悬停时有提示")
if _js.node_exe():
    stub = r"""
var NOTE = { text: '', kind: '', act: null, hidden: true,
             dataset: {}, className: '', onmouseenter: null, onmouseleave: null,
             kids: [],
             querySelector: function (sel) {
               var hit = null;
               this.kids.forEach(function (k) {
                 if (!k.removed && sel === '.note-hover-tip' && k.className === 'note-hover-tip') hit = k;
               });
               return hit;
             },
             appendChild: function (e) { this.kids.push(e); } };
var $ = function (id) { return id === 'jobNote' ? NOTE : null; };
var document = {
  createElement: function (tag) {
    return { tag: tag, className: '', style: {}, textContent: '',
             remove: function () { this.removed = true; } };
  }
};
function jobNote(t, k, act) {
  NOTE.text = String(t == null ? '' : t);
  NOTE.kind = String(k || '');
  NOTE.act = act || null;
  // P149 起 act 可以是数组（钉住后挂两颗手：取消钉住 / 留到离开这屏），这里统一摊成 acts
  NOTE.acts = Array.isArray(act) ? act.slice() : (act ? [act] : []);
  NOTE.hidden = !NOTE.text;
  NOTE.onmouseenter = null;
  NOTE.onmouseleave = null;
}
"""
    parts = [LS_STUB, stub, "let jobNoteAutoT = null;", _js.func_of(JS, "jobNoteAuto")]
    got, err = _js.run_node(parts, """
      jobNoteAuto('已重对：扫了 190 个目录 / 5ms', 'ok', 5000);
      var shown = { text: NOTE.text, auto: NOTE.dataset.auto, timer: jobNoteAutoT ? 1 : 0,
                    tip: NOTE.querySelector('.note-hover-tip') };
      NOTE.onmouseenter();
      var tip1 = NOTE.querySelector('.note-hover-tip');
      var hover = { timer: jobNoteAutoT ? 1 : 0, tip: tip1 ? String(tip1.textContent) : '',
                    cls: tip1 ? tip1.className : '', size: tip1 ? tip1.style.fontSize : '' };
      NOTE.onmouseleave();
      var after = { timer: jobNoteAutoT ? 1 : 0, tip: NOTE.querySelector('.note-hover-tip') };
      clearTimeout(jobNoteAutoT);
      jobNoteAutoT = null;
      NOTE.onmouseenter();
      var mid = { tip: !!NOTE.querySelector('.note-hover-tip') };
      if (NOTE.acts[0]) NOTE.acts[0].run();
      var pinned = { text: NOTE.text, auto: NOTE.dataset.auto, timer: jobNoteAutoT ? 1 : 0,
                     label: NOTE.acts[0] ? NOTE.acts[0].label : null,
                     hands: NOTE.acts.map(function (x) { return x && x.label; }),
                     tip_left: !!NOTE.querySelector('.note-hover-tip') };
      if (NOTE.acts[0]) NOTE.acts[0].run();
      var unpinned = { text: NOTE.text, auto: NOTE.dataset.auto, timer: jobNoteAutoT ? 1 : 0,
                       label_after: NOTE.acts[0] ? NOTE.acts[0].label : null,
                       hands_after: NOTE.acts.map(function (x) { return x && x.label; }),
                       has_enter: typeof NOTE.onmouseenter === 'function' };
      clearTimeout(jobNoteAutoT);
      jobNoteAutoT = null;
      out = { shown: shown, hover: hover, after: after, mid: mid,
              pinned: pinned, unpinned: unpinned };
    """)
    ok("算得出来", bool(got), err)
    if got:
        sh = got.get("shown") or {}
        eq("回话照写", sh.get("text"), "已重对：扫了 190 个目录 / 5ms")
        eq("刚出来时还没有那句悬停提示（不占地方）", sh.get("tip"), None)
        hv = got.get("hover") or {}
        ok("鼠标停上去：句尾多一句看得见的提示", "鼠标停在这儿它就等着" in str(hv.get("tip") or ""), hv)
        eq("提示是灰一档的小字（12px，不抢正文）", hv.get("size"), "12px")
        eq("提示有自己的类名（找得到、也好撤）", hv.get("cls"), "note-hover-tip")
        eq("停在上面时计时仍被撤掉", hv.get("timer"), 0)
        af = got.get("after") or {}
        eq("鼠标移开：提示摘掉（不能留在句尾误导人）", af.get("tip"), None)
        eq("鼠标移开：计时重新起", af.get("timer"), 1)
        eq("移开再回来又会有提示", (got.get("mid") or {}).get("tip"), True)
        pi = got.get("pinned") or {}
        ok("钉住之后回话末尾仍是「已钉住」", str(pi.get("text") or "").endswith("　已钉住"), pi.get("text"))
        eq("钉住后不再是自动收起", pi.get("auto"), None)
        eq("钉住后计时停掉", pi.get("timer"), 0)
        eq("钉住后给一颗「取消钉住」（不再是单向的）", pi.get("label"), "取消钉住")
        eq("钉住后一共三颗手（P149 多「留到离开这屏」，P150 再多「留到我不要」）", pi.get("hands"),
           ["取消钉住", "留到离开这屏", "留到我不要"])
        eq("钉住时把悬停提示撤掉（已经不会走了，再说就假）", pi.get("tip_left"), False)
        up = got.get("unpinned") or {}
        eq("点「取消钉住」：回到那句原文（去掉「已钉住」）", up.get("text"), "已重对：扫了 190 个目录 / 5ms")
        eq("点「取消钉住」：重新标成自动收起", up.get("auto"), "1")
        eq("点「取消钉住」：三秒倒计时重新起", up.get("timer"), 1)
        eq("点「取消钉住」：手上不再挂着第二只手", up.get("label_after"), None)
        eq("点「取消钉住」：悬停暂缓照样在", up.get("has_enter"), True)
else:
    print("  跳过：这台 node 不在 PATH 上")


# ── 7. 源码与导出接线 ────────────────────────────────────────
print("[7] 源码与导出接线")
ok("画幅小标用的是新写的那个标签函数", "${arPillHtml(j.ar)}" in JS)
ok("成本格摊开层绑了时刻那颗钉子", "box.querySelectorAll('[data-cvjump]')" in JS)
ok("列表三处表都补了绑定（顶上折着的那张）", "if (html) ltWireRows(fold);" in JS)
ok("列表三处表都补了绑定（上一期那一层）", "if (html) ltWireRows(box);" in JS)
ok("列表三处表都补了绑定（告警条就地摊开那张）", "if (box.innerHTML) ltWireRows(box);" in JS)
ok("按天筛那句接上了新的计数函数", "roweightDayScopeTxt(r.brief, roweightDay, r.all_n)" in JS)
ok("画幅小标点击绑在列表渲染处", "qArPick(ar.dataset.arpill);" in JS)
ok("钉住给了「取消钉住」这颗手", "{ label: '取消钉住', run: unpin }" in JS)
ok("悬停提示用的是同一个类名（样式与清理都靠它）", "note-hover-tip" in JS)
ok("取消钉住之后又挂回两个鼠标监听", "e4.onmouseenter = function () { clearT(); hoverTip(true); };" in JS)
ok("读数表那一行带上了期次（点开才知道点的是哪期）", 'data-ltrow="' in JS)
ok("导出里带了本批的新函数",
   all(k in JS.split("window.LanesUI", 1)[-1] for k in
       ["cvAgoJump", "ltRowDetailHtml", "ltRowPick", "ltWireRows", "qArPick", "roweightDayScopeTxt"]))
ok("样式里画幅小标不再是问号光标（现在是颗钉子）",
   "cursor:pointer" in HTML.split(".ar-pill{", 1)[-1][:400] and
   "text-decoration:none" in HTML.split(".ar-pill{", 1)[-1][:400])

print("")
print("%d 项通过 / %d 项失败" % (OK[0], OK[1]))
sys.exit(0 if OK[1] == 0 else 1)
