# -*- coding: utf-8 -*-
"""P156 单测：变慢的排最前 / 手上报「另 N 条先收着」 / 拦的时候点名该点掉哪一期 /
成本格里写「改档自动跟」 / 「近 5 期」顶上补最近一次比平常差多少 /
趟数那句补最久一趟 + 顺带：全选按钮勾满翻成「取消全选」。

跑法（在项目根）：
    set PYTHONNOUSERSITE=1
    set PYTHONPATH=<root>\\scripts;<root>\\webapp;<root>\\tests\\lanes
    python tests\\lanes\\selftest_p156_batch.py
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
var S = {};
var NOTE = { text: '', hands: [], hidden: true };
function jobNote(t, k, a) {
  NOTE.text = t || '';
  NOTE.hidden = !t;
  NOTE.hands = [];
  var acts = Array.isArray(a) ? a : (a ? [a] : []);
  acts.forEach(function (x) { NOTE.hands.push(String(x && x.label)); });
}
"""

src_diff = _js.func_of(JS, "ltLanesDiffHtml") or ""
src_tog = _js.func_of(JS, "ltDiffOnlyToggle") or ""
src_pin = _js.func_of(JS, "ltSlowPin") or ""
src_hist = _js.func_of(JS, "ltLaneHistHtml") or ""
src_today = _js.func_of(JS, "ltTodayTxt") or ""
src_pick_ui = _js.func_of(JS, "syncPickUI") or ""

# ── 1. 变慢的排最前 ────────────────────────────────────────────
print("[1] 逐支路差里按慢多少倒序：变慢的先出现，汇总那行永远最后")
ok("每行带着慢了多少这个数", "ad: ad" in src_diff and "d: d" in src_diff)
ok("排之前先认组（慢 / 缺读数 / 一样 / 快）", "rank" in src_diff and "slow: 1" in src_diff)
ok("汇总那行钉在最后", "sum" in src_diff and "x.sum ? 1 : -1" in src_diff)

if _js.node_exe():
    parts = [LS_STUB, _js.const_of(JS, "LANE_TITLE") or "",
             _js.const_of(JS, "LT_SLOW_MS") or "var LT_SLOW_MS = 50;", _js.const_of(JS, "LT_SLOW_RT") or "var LT_SLOW_RT = 1.2;", _js.func_of(JS, "ltLanesDiffHtml")]
    got, err = _js.run_node(parts, """
      var H = [
        { at: '2026-12-30 10:00:00', rows: [
          { lane: 'talk', cold_ms: 1000 }, { lane: 'codev', cold_ms: 500 },
          { lane: 'reverse', cold_ms: 200 }, { lane: 'cut', cold_ms: 300 },
          { lane: '全部', cold_ms: 400 }] },
        { at: '2026-12-30 11:00:00', rows: [
          { lane: 'talk', cold_ms: 1100 }, { lane: 'codev', cold_ms: 60 },
          { lane: 'reverse', cold_ms: 900 }, { lane: 'cut', cold_ms: 250 },
          { lane: '全部', cold_ms: 600 }] }
      ];
      var h = ltLanesDiffHtml(H, '2026-12-30 10:00:00', '2026-12-30 11:00:00');
      var order = [];
      var re = /「([^」]+)」/g, m;
      while ((m = re.exec(h))) order.push(m[1]);
      out = { h: h, order: order };
    """)
    ok("算得出来", bool(got), err)
    if got:
        order = list(got.get("order") or [])
        ok("第一条是变慢最多的（拆片分析 200→900）", order[:1] == ["拆片分析"], order)
        ok("第二条是变慢的（图形口播 1000→1100）", order[1:2] == ["图形口播"], order)
        ok("汇总那行压在最后", order[-1:] == ["全部"], order)
        h = str(got.get("h") or "")
        ok("慢的那两行在前、快的在后",
           h.index("拆片分析") < h.index("代码视频"), h)
        ok("快得最多的（代码视频 500→60）排在快的组里最前",
           h.index("代码视频") < h.index("轻剪辑"), h)
        ok("汇总那行不算进变慢的条数（1 条在慢、1 条差一点，都不含全部）",
           "只看变慢的（1 条" in h and "另 3 条先收着" in h, h)


# ── 2. 手上报「另 N 条先收着」 ─────────────────────────────────
print("[2] 「只看变慢的」这颗手把还剩几条没收着一起报出来")
ok("手上带另 N 条先收着", "条先收着" in src_diff)
src_apply = _js.func_of(JS, "ltApplyDiffOnly") or ""
ok("点回全部时手上报还有 N 条没收着", "还有 ' + otherN + ' 条没收着" in src_apply)

if _js.node_exe():
    parts = [LS_STUB, _js.const_of(JS, "LANE_TITLE") or "",
             _js.const_of(JS, "LT_SLOW_MS") or "var LT_SLOW_MS = 50;", _js.const_of(JS, "LT_SLOW_RT") or "var LT_SLOW_RT = 1.2;", _js.func_of(JS, "ltLanesDiffHtml"), _js.const_of(JS, "LT_DIFFONLY_KEY") or "var LT_DIFFONLY_KEY = 'lanes.diffonly';",
             _js.func_of(JS, "ltDiffOnlyOn"), _js.func_of(JS, "ltDiffOnlySave"), _js.func_of(JS, "ltApplyDiffOnly"), _js.func_of(JS, "ltDiffOnlyToggle")]
    got, err = _js.run_node(parts, """
      var H = [
        { at: '2026-12-30 10:00:00', rows: [
          { lane: 'talk', cold_ms: 1000 }, { lane: 'codev', cold_ms: 500 },
          { lane: 'drama', cold_ms: 40 }] },
        { at: '2026-12-30 11:00:00', rows: [
          { lane: 'talk', cold_ms: 9000 }, { lane: 'codev', cold_ms: 60 },
          { lane: 'drama', cold_ms: 40 }] }
      ];
      var h = ltLanesDiffHtml(H, '2026-12-30 10:00:00', '2026-12-30 11:00:00');
      var ROWS = [
        { dataset: { ltdiffrow: 'slow' }, hidden: false },
        { dataset: { ltdiffrow: 'fast' }, hidden: true },
        { dataset: { ltdiffrow: 'same' }, hidden: true }
      ];
      var BOX = { dataset: { diffonly: '0' }, querySelectorAll: function () { return ROWS; }, querySelector: function () { return A; } };
      var A = { textContent: '', closest: function () { return BOX; } };
      ltDiffOnlyToggle(A);
      var t1 = A.textContent;
      ltDiffOnlyToggle(A);
      var t2 = A.textContent;
      out = { h: h, t1: t1, t2: t2 };
    """)
    ok("算得出来", bool(got), err)
    if got:
        h = str(got.get("h") or "")
        ok("HTML 里的手就写着另 2 条先收着", "另 2 条先收着" in h, h)
        ok("点开后手报看全部（还有 2 条没收着）",
           str(got.get("t1")).startswith("看全部（还有 2 条没收着"), got.get("t1"))
        ok("点回来手带只看变慢的（1 条，另 2 条先收着）",
           "只看变慢的（1 条" in str(got.get("t2")) and "另 2 条先收着" in str(got.get("t2")),
           got.get("t2"))

# 汇总那行（全部）：永远留着，不跟着一起收起
if _js.node_exe():
    parts = [LS_STUB, _js.const_of(JS, "LT_DIFFONLY_KEY") or "var LT_DIFFONLY_KEY = 'lanes.diffonly';",
             _js.func_of(JS, "ltDiffOnlyOn"), _js.func_of(JS, "ltDiffOnlySave"), _js.func_of(JS, "ltApplyDiffOnly"), _js.func_of(JS, "ltDiffOnlyToggle")]
    got, err = _js.run_node(parts, """
      var ROWS = [
        { dataset: { ltdiffrow: 'slow' }, hidden: false },
        { dataset: { ltdiffrow: 'fast' }, hidden: false },
        { dataset: { ltdiffrow: 'sum' }, hidden: false }
      ];
      var BOX = { dataset: { diffonly: '0' }, querySelectorAll: function () { return ROWS; }, querySelector: function () { return A; } };
      var A = { textContent: '', closest: function () { return BOX; } };
      ltDiffOnlyToggle(A);
      var hid1 = ROWS.map(function (x) { return !!x.hidden; });
      var t1 = A.textContent;
      out = { hid1: hid1, t1: t1 };
    """)
    ok("算得出来（汇总行）", bool(got), err)
    if got:
        eq("只留变慢的时汇总那行还在", got.get("hid1"), [False, True, False])
        ok("手上只说 1 条没收着（汇总不算进去）",
           "看全部（还有 1 条没收着）" in str(got.get("t1")), got.get("t1"))


# ── 3. 拦的时候点名该点掉哪一期 ────────────────────────────────
print("[3] 被拦下时直接点名先点掉对比里最早的哪一期，不再说另一期")
ok("拦截那句点名次早那一期", "ltCmpAt[1]" in src_pin)
ok("不再留点掉另一期这种含糊话", "点掉另一期，再钉" not in src_pin)

if _js.node_exe():
    parts = [LS_STUB,
             _js.const_of(JS, "LT_CMP_MAX") or "var LT_CMP_MAX = 4;",
             "var ltCmpAt = ['2026-12-30 09:01:57', '2026-12-30 09:07:18',"
             " '2026-12-30 09:11:00', '2026-12-30 09:15:00'];",
             "var S = {ltDoc: {history: []}};",
             "var R = {html: 0};",
             "function ltLaneHistHtml(l, h, a) { R.html += 1; return '<div></div>'; }",
             "function ltWireLaneHist(b) { return 1; }",
             "var BOX = { dataset: { lane: 'talk', at: '2026-12-30 09:01:57' }, innerHTML: '' };",
             _js.func_of(JS, "ltSlowPin")]
    got, err = _js.run_node(parts, """
      var r = ltSlowPin('2026-12-30 08:53:15', BOX);
      out = { r: r, say: NOTE.text, n: ltCmpAt.length, html: R.html };
    """)
    ok("算得出来", bool(got), err)
    if got:
        eq("还是钉不进去", got.get("r"), "")
        eq("对比仍四期", int(got.get("n") or 0), 4)
        eq("也不重画", int(got.get("html") or 0), 0)
        say = str(got.get("say") or "")
        ok("点名了次早那一期（09:07:18）", "09:07:18" in say, say)
        ok("没再出现另一期这种含糊说法", "另一期" not in say, say)


# ── 4. 成本格里写「改档自动跟」 ────────────────────────────────
print("[4] 成本格那行统计里落款：这一格固定的是哪一档、改档自动跟")
src_pin_note = _js.func_of(JS, "cvPinNoteHtml") or ""
src_pin_name = _js.func_of(JS, "cvPinNameOf") or ""
ok("有一个固定了哪一档的口子", "CV_KEY_STORE" in src_pin_note and "pin" in src_pin_note)
ok("固定那一档的名字按存的那份算", "scale" in src_pin_name and "dn" in src_pin_name)
ok("统计行尾巴挂上这句", "cvPinNoteHtml()" in (_js.func_of(JS, "cvCostKindBar") or ""))

if _js.node_exe():
    parts = [LS_STUB, _js.const_of(JS, "CV_KEY_STORE") or "var CV_KEY_STORE = 'lanes.costkey';",
             "var SEL = { codevScale: { value: '2' }, codevDenoise: { value: 'off' } };",
             "function $(id) { return SEL[id] || null; }",
             _js.func_of(JS, "cvKeyName"),
             _js.func_of(JS, "cvPinNameOf"),
             _js.func_of(JS, "cvPinNoteHtml")]
    got, err = _js.run_node(parts, """
      LS['lanes.costkey'] = JSON.stringify({ scale: '2', dn: 'off', pin: true });
      var same = cvPinNoteHtml();
      LS['lanes.costkey'] = JSON.stringify({ scale: '2', dn: 'off' });
      var nopin = cvPinNoteHtml();
      LS['lanes.costkey'] = JSON.stringify({ scale: '2', dn: 'light', pin: true });
      var moved = cvPinNoteHtml();
      out = { same: same, nopin: nopin, moved: moved,
              name: cvPinNameOf({ scale: '2', dn: 'off' }),
              name1080: cvPinNameOf({ scale: '1' }) };
    """)
    ok("算得出来", bool(got), err)
    if got:
        eq("没固定过：一个字都不加", got.get("nopin"), "")
        ok("固定了、且就是这一档：写明改档自动跟",
           "改档自动跟" in str(got.get("same")), got.get("same"))
        ok("固定了、但现在摆的是另一档：说清固定的是哪档",
           "固定的是" in str(got.get("moved")) and "现在按" in str(got.get("moved")), got.get("moved"))
        eq("4K/不降噪 的档名", got.get("name"), "4K / 不降噪")
        eq("1080 档名带一句不分降噪", got.get("name1080"), "1080（这一档不分降噪）")


# ── 5. 「近 5 期」顶上补最近一次比平常差多少 ──────────────────
print("[5] 「近 5 期」块顶上先给一句：最近一次比这一路平常慢多少")
ok("有一句 newNote", "newNote" in src_hist)
ok("取最新那一期跟平常比", "rows[0]" in src_hist and "normMs" in src_hist)
ok("那句话插在块标题后面、行列表前面",
   src_hist.index("newNote ?") < src_hist.index("+ body"))

if _js.node_exe():
    parts = [LS_STUB, _js.const_of(JS, "LANE_TITLE") or "",
             _js.func_of(JS, "laneName"),
             "var LT_CMP_MAX = 4; var ltCmpAt = [];",
             "function ltCmpPinsHtml(at) { return ''; }",
             _js.func_of(JS, "ltLaneHistTxt") or "",
             _js.func_of(JS, "ltLaneHistRows"),
             _js.func_of(JS, "ltVsCurTxt"),
             _js.func_of(JS, "ltNormMs"),
             _js.func_of(JS, "ltVsNormTxt"),
             _js.func_of(JS, "ltHasKey") or "function ltHasKey(o,k){return o&&Object.prototype.hasOwnProperty.call(o,k);}",
             _js.func_of(JS, "ltCmpTxt"),
             _js.func_of(JS, "ltCmpSlowest"),
             _js.func_of(JS, "ltColdOf"),
             _js.func_of(JS, "ltNormN"), _js.func_of(JS, "ltLaneHistHtml")]
    got, err = _js.run_node(parts, """
      var H = [
        { at: '2026-12-30 08:00:00', rows: [{ lane: 'talk', cold_ms: 1020 }] },
        { at: '2026-12-30 09:00:00', rows: [{ lane: 'talk', cold_ms: 1000 }] },
        { at: '2026-12-30 10:00:00', rows: [{ lane: 'talk', cold_ms: 980 }] },
        { at: '2026-12-30 11:00:00', rows: [{ lane: 'talk', cold_ms: 1300 }] }
      ];
      var h = ltLaneHistHtml('talk', H, '2026-12-30 11:00:00');
      out = { h: h };
    """)
    ok("算得出来", bool(got), err)
    if got:
        h = str(got.get("h") or "")
        ok("顶上有一句最近一期", "最近一期（" in h, h[:400])
        ok("带上比平常慢与倍数", "比平常慢" in h and "倍" in h, h[:400])


# ── 6. 趟数那句补「最久一趟」 ──────────────────────────────────
print("[6] 今天来这一路第 N 趟，累计 M 分钟后面再补一句最久一趟多长")
ok("有一个按日+支路记最久的盒子", "LANE_LONG_KEY" in JS and bool(_js.func_of(JS, "ltLaneLongAdd")))
ok("切走时同一趟顺带记最长", "ltLaneLongAdd(prevLane, dwellMs)" in (_js.func_of(JS, "switchLane") or ""))
ok("那句只在满一分钟时说", "longMs >= 60000" in src_today)

if _js.node_exe():
    parts = [LS_STUB,
             _js.const_of(JS, "LANE_LONG_KEY") or "var LANE_LONG_KEY = 'lanes.lanelong';",
             "function ltNowStr() { return '2026-12-30 15:40:00'; }",
             _js.func_of(JS, "ltLaneLongRead"),
             _js.func_of(JS, "ltLaneLongAdd"),
             _js.func_of(JS, "ltDwellTxt")]
    got, err = _js.run_node(parts, """
      var a = ltLaneLongRead('talk');
      var b = ltLaneLongAdd('talk', 40000);
      var c = ltLaneLongAdd('talk', 20000);
      var d = ltLaneLongRead('talk');
      var e = ltLaneLongAdd('talk', 180000);
      var f = ltLaneLongRead('talk');
      var gLong = ltLaneLongAdd('talk', 13 * 3600000);
      var h = ltLaneLongRead('talk');
      var w = ltDwellTxt(180000);
      out = { a: a, b: b, c: c, d: d, e: e, f: f, g: gLong, h: h, w: w };
    """)
    ok("算得出来", bool(got), err)
    if got:
        eq("空账：0", int(got.get("a") or 0), 0)
        eq("第一趟 40 秒记下", int(got.get("b") or 0), 40000)
        eq("更短的一趟不覆盖", int(got.get("c") or 0), 40000)
        eq("读回来还是 40 秒", int(got.get("d") or 0), 40000)
        eq("3 分钟比 40 秒长：覆盖", int(got.get("e") or 0), 180000)
        eq("读回来 3 分钟", int(got.get("f") or 0), 180000)
        eq("超过 12 小时的那趟不记", int(got.get("g") or 0), 180000)
        eq("读回来仍是 3 分钟", int(got.get("h") or 0), 180000)
        eq("说法是 3 分钟", got.get("w"), "3 分钟")


# ── 7. 顺带：全选按钮勾满翻成「取消全选」 ──────────────────────
print("[7] 全选筛出的这颗键一勾满就自己翻成取消全选 N 条")
ok("按钮上有取消全选这一面", "取消全选" in src_pick_ui)
ok("按筛出的行是否全被勾上决定翻不翻", "done" in src_pick_ui and "nOn" in src_pick_ui)
ok("翻面时同时换 title", "title =" in src_pick_ui)
ok("翻面有视觉区分（.ghost.on）", ".ghost.on" in HTML)

if _js.node_exe():
    parts = [LS_STUB,
             "function pickSet() { return S.pick; }",
             "function filterJobs(items, q) { return items.slice(); }",
             "var EL = {};",
             "function $(id) { return EL[id] || null; }",
             "function mkEl(id) { EL[id] = { id: id, textContent: '', title: '', disabled: false,"
             " cls: {}, classList: { add: function (c) { this.self.cls[c] = 1; },"
             " remove: function (c) { delete this.self.cls[c]; },"
             " contains: function (c) { return !!this.self.cls[c]; } } };"
             " EL[id].classList.self = EL[id]; return EL[id]; }",
             _js.func_of(JS, "syncPickUI")]
    got, err = _js.run_node(parts, """
      mkEl('jobSelHint'); mkEl('jobDelSel'); mkEl('jobSelAll');
      S.jobs = [{ id: 'a' }, { id: 'b' }, { id: 'c' }];
      S.q = '';
      S.pick = new Set();
      syncPickUI();
      var t0 = EL['jobSelAll'].textContent, d0 = EL['jobSelAll'].disabled;
      S.pick = new Set(['a', 'b', 'c']);
      syncPickUI();
      var t1 = EL['jobSelAll'].textContent, on1 = EL['jobSelAll'].classList.contains('on');
      S.pick = new Set(['a']);
      syncPickUI();
      var t2 = EL['jobSelAll'].textContent, on2 = EL['jobSelAll'].classList.contains('on');
      S.jobs = [];
      syncPickUI();
      var t3 = EL['jobSelAll'].textContent, d3 = EL['jobSelAll'].disabled;
      out = { t0: t0, d0: d0, t1: t1, on1: on1, t2: t2, on2: on2, t3: t3, d3: d3 };
    """)
    ok("算得出来", bool(got), err)
    if got:
        eq("一条没勾：写全选筛出的 3 条", got.get("t0"), "全选筛出的 3 条")
        eq("有行可勾：不 disabled", bool(got.get("d0")), False)
        eq("勾满：翻成取消全选 3 条", got.get("t1"), "取消全选 3 条")
        eq("勾满时带金色态", bool(got.get("on1")), True)
        eq("撤到只剩一条：翻回来", got.get("t2"), "全选筛出的 3 条")
        eq("撤回来就不带金色态", bool(got.get("on2")), False)
        eq("一行都没有：按钮 disabled", bool(got.get("d3")), True)


print("")
print("P156 自测：%d 通过 / %d 失败（共 %d 项）" % (OK[0], OK[1], OK[0] + OK[1]))
sys.exit(1 if OK[1] else 0)
