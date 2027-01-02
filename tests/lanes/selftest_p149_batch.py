# -*- coding: utf-8 -*-
"""P149 单测：缺记时说清为什么缺 / 账里那行拷出来 / 画幅选中态 /
搜框里的日期要说清 / 期里支路名切过去 / 回话第二档「留到离开这屏」。

跑法（在项目根）：
    set PYTHONNOUSERSITE=1
    set PYTHONPATH=<root>\\scripts;<root>\\webapp;<root>\\tests\\lanes
    python tests\\lanes\\selftest_p149_batch.py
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


# ── 1. 缺记时说清为什么缺 ──────────────────────────────────────
print("[1] 某一期读数里「热 / 条数」缺记：末尾说明为什么缺")
if _js.node_exe():
    parts = [LS_STUB] + [_js.func_of(JS, n) for n in ["ltHasKey", "ltRowGapWhy", "ltRowGapTxt"]]
    got, err = _js.run_node(parts, """
      var noHot = ltRowGapTxt({ rows: [
        { lane: 'talk', cold_ms: 1000, bytes: 4096 },
        { lane: 'codev', cold_ms: 152, bytes: 2048 } ] });
      var zeroHot = ltRowGapTxt({ rows: [
        { lane: 'talk', cold_ms: 1000, hot_ms: 0, jobs: 0 },
        { lane: 'codev', cold_ms: 152, hot_ms: 0, jobs: 0 } ] });
      var partial = ltRowGapTxt({ rows: [
        { lane: 'talk', cold_ms: 1000, hot_ms: 70, jobs: 226 },
        { lane: 'codev', cold_ms: 152, hot_ms: 0, jobs: 0 } ] });
      var full = ltRowGapTxt({ rows: [
        { lane: 'talk', cold_ms: 645, hot_ms: 72, bytes: 199268, jobs: 226 } ] });
      var noJobs = ltRowGapTxt({ rows: [
        { lane: 'talk', cold_ms: 645, hot_ms: 72, bytes: 199268 } ] });
      var empty = ltRowGapTxt({ rows: [] });
      var nil = ltRowGapTxt(null);
      out = { noHot: noHot, zeroHot: zeroHot, partial: partial, full: full,
              noJobs: noJobs, empty: empty, nil: nil };
    """)
    ok("算得出来", bool(got), err)
    if got:
        nh = str(got.get("noHot") or "")
        ok("整期都没有「热耗时」这一列：说清是那时候还没记，不是热读慢成 0",
           "还没有「热耗时」这一列" in nh and "不是热读慢成 0" in nh, nh)
        ok("同一句里把「这一路当期多少条」也解释掉（和表头那个 452 不是一回事）",
           "整份列表的条数，不是这一路的" in nh, nh)
        zh = str(got.get("zeroHot") or "")
        ok("有这一列但整期都是 0：说成「没量到」而不是「很慢」",
           "没量到热耗时" in zh and "缓存本来就是空的" in zh, zh)
        pa = str(got.get("partial") or "")
        ok("只有部分支路缺：给出缺了几条（不把整期都说成没记）",
           "有 1 条支路没量到热耗时" in pa, pa)
        ok("部分缺时不再说「整期都没这一列」", "还没有「热耗时」这一列" not in pa, pa)
        fu = str(got.get("full") or "")
        ok("什么都不缺时整句不出现（不拿一句废话占行）", fu == "", fu)
        nj = str(got.get("noJobs") or "")
        ok("只缺条数时只说条数那半句（热耗时那半句不提）",
           "条数" in nj and "热耗时" not in nj, nj)
        eq("这一期一条读数都没有：不写半句", got.get("empty"), "")
        eq("传空值也不炸", got.get("nil"), "")
else:
    print("  跳过：这台 node 不在 PATH 上")


# ── 2. 账里那行找得回来 ────────────────────────────────────────
print("[2] 列表里翻不到时，按时刻 / 任务号把那一行账找回来")
if _js.node_exe():
    stub = r"""
var S = { codevCost: { buckets: {
  '4K|off|full': [
    { at: '2026-12-28 16:19:01', job: 'b8846b83', sec: 16.5, mb: 6.487, kind: 'full' },
    { at: '2026-12-28 16:24:39', job: 'b8846b83', sec: 16.5, mb: 6.487, kind: 'full' } ],
  '1080|na|full': [
    { at: '2026-12-28 17:53:29', job: '2090b9c9', sec: 15.0, mb: 4.2, kind: 'full' },
    { at: '2026-12-27 09:00:00', sec: 15.0, mb: 4.2, kind: 'full' } ] } } };
"""
    parts = [LS_STUB, stub] + [_js.func_of(JS, "cvAgoRowOf")]
    got, err = _js.run_node(parts, """
      var byAt = cvAgoRowOf('b8846b83', '2026-12-28 16:24:39');
      var byAtOnly = cvAgoRowOf('', '2026-12-28 17:53:29');
      var byJob = cvAgoRowOf('2090b9c9', '');
      var noJobRow = cvAgoRowOf('', '2026-12-27 09:00:00');
      var miss = cvAgoRowOf('deadbeef', '2020-01-01 00:00:00');
      var none = cvAgoRowOf('', '');
      out = { byAt: byAt, byAtOnly: byAtOnly, byJob: byJob,
              noJobRow: noJobRow, miss: miss, none: none };
    """)
    ok("算得出来", bool(got), err)
    if got:
        a = got.get("byAt") or {}
        eq("时刻 + 任务号：命中的是那一桶", a.get("key"), "4K|off|full")
        eq("拿回来的就是那一行（连秒数一起）", (a.get("row") or {}).get("sec"), 16.5)
        eq("只给时刻也对得上（老账里没有任务号的那种）",
           (got.get("byAtOnly") or {}).get("key"), "1080|na|full")
        eq("只给任务号也对得上", (got.get("byJob") or {}).get("key"), "1080|na|full")
        r = got.get("noJobRow") or {}
        ok("那一行本来就没记任务号，也照样找得回来", r.get("key") == "1080|na|full", r)
        eq("两样都对不上：不硬凑一行出来", got.get("miss"), None)
        eq("什么都没给：也不硬凑", got.get("none"), None)
else:
    print("  跳过：这台 node 不在 PATH 上")


# ── 3. 画幅小标的选中态 ────────────────────────────────────────
print("[3] 画幅小标：正在按它筛的时候，小标留在「按下」的样子上")
if _js.node_exe():
    stub = r"""
var S = { q: '' };
"""
    parts = [LS_STUB, stub] + [_js.func_of(JS, n) for n in ["arPillHtml", "qArActive"]]
    got, err = _js.run_node(parts, """
      var off = arPillHtml('9:16');
      var offActive = qArActive('9:16');
      S.q = '画幅:9:16';
      var on = arPillHtml('9:16');
      var onActive = qArActive('9:16');
      var otherActive = qArActive('1:1');
      S.q = '画幅：1:1';
      var full = qArActive('1:1');
      S.q = '画幅:9';
      var loose = qArActive('9');
      var none = arPillHtml('');
      out = { off: off, offActive: offActive, on: on, onActive: onActive,
              otherActive: otherActive, full: full, loose: loose, none: none };
    """)
    ok("算得出来", bool(got), err)
    if got:
        off = str(got.get("off") or "")
        ok("没筛的时候是虚线小标（跟以前一样）", 'class="ar-pill"' in off, off)
        ok("没筛的时候 title 说「点一下只列这个画幅的行」", "点一下只列这个画幅的行" in off, off)
        eq("没筛时不是选中态", got.get("offActive"), False)
        on = str(got.get("on") or "")
        ok("筛着的时候小标带 on", 'class="ar-pill on"' in on, on)
        ok("筛着的时候后面跟个勾（不用凑近看描边）", on.count("✓") == 1, on)
        ok("筛着的时候 title 改成「点一下撤掉」", "点一下撤掉，回到全部" in on, on)
        eq("同一画幅认自己是被筛的那个", got.get("onActive"), True)
        eq("别的画幅不被认成选中", got.get("otherActive"), False)
        eq("全角冒号也认", got.get("full"), True)
        eq("值只写了一半（画幅:9）也算选中", got.get("loose"), True)
        eq("没有画幅字段的行不画小标", got.get("none"), "")
else:
    print("  跳过：这台 node 不在 PATH 上")


# ── 4. 搜框里打日期要说清 ──────────────────────────────────────
print("[4] 搜框里打了日期形状的词：零行时说清这里不按日期找")
if _js.node_exe():
    parts = [LS_STUB] + [_js.func_of(JS, n) for n in ["qDateHintTxt", "qTerms"]]
    got, err = _js.run_node(parts, """
      var a = qDateHintTxt('12-29');
      var b = qDateHintTxt('2026-12-29');
      var c = qDateHintTxt('标题:第九层');
      var d = qDateHintTxt('12:29');
      var e = qDateHintTxt('');
      var f = qDateHintTxt('画幅:9:16 12-28');
      out = { a: a, b: b, c: c, d: d, e: e, f: f };
    """)
    ok("算得出来", bool(got), err)
    if got:
        a = str(got.get("a") or "")
        ok("MM-DD 形状：把那个词原样带进话里", "「12-29」这种日期不在搜框里找" in a, a)
        ok("说清搜框认哪几栏", "标题 / 原因 / 目录 / 状态 / 画幅" in a, a)
        ok("指去能按天看的那一层（列表耗时那张表）", "列表耗时那张表里点日期" in a, a)
        ok("YYYY-MM-DD 形状也认", "2026-12-29" in str(got.get("b") or ""), got.get("b"))
        eq("前缀词不算日期（标题:第九层 不该弹这句）", got.get("c"), "")
        eq("12:29 是时间不是日期，不弹（免得跟画幅那种冒号混）", got.get("d"), "")
        eq("空搜不弹", got.get("e"), "")
        ok("混在别的词里也挑得出来", "12-28" in str(got.get("f") or ""), got.get("f"))
else:
    print("  跳过：这台 node 不在 PATH 上")


# ── 5. 支路名切过去 ────────────────────────────────────────────
print("[5] 摊开块里的支路名：点了切到那一路（已经在就不切）")
if _js.node_exe():
    stub = r"""
var S = { lane: 'codev' };
var NOTES = [];
function jobNote(t, k) { NOTES.push({ t: String(t == null ? '' : t), k: String(k || '') }); }
var SWITCHED = [];
function switchLane(l) { SWITCHED.push(String(l)); S.lane = String(l); }
"""
    # P155：ltLanePick 那句「已经在某一路了」改走中文名，桩里要带上取名口径
    parts = [LS_STUB, stub, (_js.const_of(JS, "LANE_TITLE") or ""),
             (_js.func_of(JS, "laneName") or "")] + [_js.func_of(JS, "ltLanePick")]
    got, err = _js.run_node(parts, """
      var same = ltLanePick('codev');
      var sameNotes = NOTES.slice();
      NOTES.length = 0;
      var other = ltLanePick('talk');
      var empty = ltLanePick('');
      out = { same: same, sameNotes: sameNotes, other: other,
              switched: SWITCHED, notes: NOTES, empty: empty };
    """)
    ok("算得出来", bool(got), err)
    if got:
        eq("点自己那一路：不切（页面重画会把刚摊开的那块弄丢）", got.get("same"), "")
        eq("点自己那一路：一共只切了别的支路那一次", got.get("switched"), ["talk"])
        ns = got.get("sameNotes") or []
        ok("点自己那一路：回一句「已经在这一路了」", bool(ns) and "已经在" in ns[0]["t"], ns)
        eq("点别的支路：把那一路名还回去", got.get("other"), "talk")
        eq("空值不动", got.get("empty"), "")
else:
    print("  跳过：这台 node 不在 PATH 上")


# ── 6. 回话第二档：留到离开这屏 ────────────────────────────────
print("[6] 钉住之后第二档「留到离开这屏」：切支路还在，带一颗「不用留了」")
if _js.node_exe():
    stub = r"""
var NOTE = { text: '', kind: '', act: null, hidden: true, dataset: {}, className: '',
             kids: [], removed: false };
NOTE.querySelector = function (sel) {
  var name = String(sel || '').replace(/^\./, '');
  for (var i = 0; i < this.kids.length; i++) {
    if (this.kids[i].className === name) return this.kids[i];
  }
  return null;
};
NOTE.appendChild = function (n) { this.kids.push(n); };
var $ = function (id) { return id === 'jobNote' ? NOTE : null; };
var document = {
  createElement: function (tag) {
    return { tag: tag, className: '', style: {}, textContent: '',
             remove: function () { this.removed = true; } };
  }
};
var HANDS = [];
function jobNote(t, k, act) {
  NOTE.text = String(t == null ? '' : t);
  NOTE.kind = String(k || '');
  var acts = Array.isArray(act) ? act.slice() : (act ? [act] : []);
  NOTE.acts = acts;
  NOTE.hidden = !NOTE.text;
  HANDS = acts.map(function (x) { return x && x.label; });
}
"""
    parts = [LS_STUB, stub, "let jobNoteAutoT = null;", "let noteKeep = null;",
             _js.func_of(JS, "jobNoteAuto")]
    got, err = _js.run_node(parts, """
      jobNoteAuto('已重对：扫了 190 个目录 / 5ms', 'ok', 5000);
      var hand0 = HANDS.slice();
      NOTE.acts.filter(function (x) { return x.label === '还想再看一遍'; })[0].run();
      var pinnedHands = HANDS.slice();
      var pinnedText = NOTE.text;
      var keepHand = NOTE.acts.filter(function (x) { return x.label === '留到离开这屏'; })[0];
      keepHand.run();
      var kept = { text: NOTE.text, hands: HANDS.slice(), keep: noteKeep ? noteKeep.text : null };
      var dropHand = NOTE.acts.filter(function (x) { return x.label === '不用留了'; })[0];
      dropHand.run();
      var dropped = { text: NOTE.text, hidden: NOTE.hidden, keep: noteKeep };
      clearTimeout(jobNoteAutoT);
      out = { hand0: hand0, pinnedHands: pinnedHands, pinnedText: pinnedText,
              kept: kept, dropped: dropped };
    """)
    ok("算得出来", bool(got), err)
    if got:
        eq("刚出来只有「还想再看一遍」（不多挂）", got.get("hand0"), ["还想再看一遍"])
        eq("钉住之后三颗手：取消钉住 + 留到离开这屏 + 留到我不要", got.get("pinnedHands"),
           ["取消钉住", "留到离开这屏", "留到我不要"])
        ok("钉住的回话末尾还是「已钉住」",
           str(got.get("pinnedText") or "").endswith("　已钉住"), got.get("pinnedText"))
        kept = got.get("kept") or {}
        ok("点「留到离开这屏」：回话带一句「留着了」（不然看不出留没留住）",
           "留着了" in str(kept.get("text") or ""), kept.get("text"))
        ok("同时说清「切到别的支路也还在」", "切到别的支路也还在" in str(kept.get("text") or ""), kept.get("text"))
        eq("留着的回话只挂一颗「不用留了」", kept.get("hands"), ["不用留了"])
        eq("留着这件事被记下来了（切支路时要用）", kept.get("keep"), "已重对：扫了 190 个目录 / 5ms")
        dr = got.get("dropped") or {}
        eq("点「不用留了」：回话收掉", dr.get("hidden"), True)
        eq("点「不用留了」：记录也清掉（下次切支路不再翻出来）", dr.get("keep"), None)
else:
    print("  跳过：这台 node 不在 PATH 上")


# ── 7. 源码与导出的接线 ────────────────────────────────────────
print("[7] 六处改动都接上了页面，也都导出了")
ok("缺记说明接在摊开块末尾", "+ (gap ? '<div style=\"margin-top:2px;color:var(--warn)\">'" in JS)
ok("缺记说明用的是提醒色（不是错误色）", "color:var(--warn)" in JS)
ok("摊开块里支路名做成了钉子", 'data-ltsetlane="' in JS)
ok("摊开块插进去之后绑了支路名那颗钉子", "box.querySelectorAll('[data-ltsetlane]')" in JS)
ok("落空时给的是「把这行账拷出来」", "label: '把这行账拷出来'" in JS)
ok("拷出来走的是页面已有的复制那条路（没另造一个）", "typeof copyText === 'function'" in JS)
ok("画幅小标按当前搜框判选中态", "const on = qArActive(s);" in JS)
ok("选中态带着勾", "+ (on ? ' ✓' : '')" in JS)
ok("样式里有 .ar-pill.on（描边变实、底色提一点）",
   ".ar-pill.on{" in HTML and "border-style:solid" in HTML)
ok("零行时说清搜框不认日期", "const _dh = _kf ? '' : qDateHintTxt(q);" in JS)
ok("切支路时先看有没有「留到这屏」的回话", "if (noteKeep) {" in JS)
ok("留的那句在切支路后带着「刚才那一屏留的」（P150 起尾巴还补「你先前在 X」，P155 起那个 X 走中文名）",
   "jobNote(noteKeep.text + '　（刚才那一屏留的'" in JS
   and ("'，你先前在「' + laneName(prevLane) + '」'" in JS or "'，你先前在 ' + prevLane" in JS))
ok("jobNote 支持一次挂多颗手", "const acts = Array.isArray(act)" in JS)
ok("钉住时一次传三颗手",
   "{ label: '取消钉住', run: unpin }," in JS
   and "{ label: '留到离开这屏', run: keep }" in JS
   and "{ label: '留到我不要', run: keepHard }" in JS)
ok("六个新函数都导出了",
   all(n in JS for n in ["ltRowGapTxt", "cvAgoRowOf", "qArActive", "ltLanePick", "qDateHintTxt"]))
ok("导出块里写明了这一批是新加的",
   "P149：缺记时说明为什么缺" in JS)

print("")
print("%d 项通过 / %d 项失败" % (OK[0], OK[1]))
sys.exit(1 if OK[1] else 0)
