# -*- coding: utf-8 -*-
"""P155 单测：回话里支路换中文名 / 补齐 drama·persona /
逐支路差「只看变慢的」 / 钉最慢那期不许挤掉「这一期」 /
那颗手带上读数 / 趟数与累计合成一句。

跑法（在项目根）：
    set PYTHONNOUSERSITE=1
    set PYTHONPATH=<root>\\scripts;<root>\\webapp;<root>\\tests\\lanes
    python tests\\lanes\\selftest_p155_batch.py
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


# ── 1. 回话里不再甩裸 id ──────────────────────────────────────
print("[1] 切支路回话里说「刚才在「代码视频」」，不说「刚才在 codev」")
src_title = _js.const_of(JS, "LANE_TITLE") or ""
ok("支路名表里六条支路都在",
   all(k in src_title for k in ("talk", "codev", "reverse", "cut", "drama", "persona")), src_title)
src_name = _js.func_of(JS, "laneName") or ""
ok("有一个统一的「取人话名」口子", "LANE_TITLE" in src_name and "|| k" in src_name, src_name)
src_sw = _js.func_of(JS, "switchLane") or ""
ok("切支路那句里的「刚才在」走中文名", "laneName(prevLane)" in src_sw)
ok("留屏那档里的「你先前在」也走中文名",
   src_sw.count("laneName(prevLane)") >= 2, src_sw.count("laneName(prevLane)"))
ok("不再有裸 prevLane 拼进话里",
   "'刚才在 ' + prevLane" not in src_sw and "你先前在 ' + prevLane" not in src_sw)

if _js.node_exe():
    parts = [LS_STUB, _js.const_of(JS, "LANE_TITLE") or "", _js.func_of(JS, "laneName")]
    got, err = _js.run_node(parts, """
      out = { talk: laneName('talk'), codev: laneName('codev'), drama: laneName('drama'),
              persona: laneName('persona'), unk: laneName('weird'), empty: laneName('') };
    """)
    ok("算得出来", bool(got), err)
    if got:
        eq("talk 说图形口播", got.get("talk"), "图形口播")
        eq("codev 说代码视频", got.get("codev"), "代码视频")
        eq("drama 说剧情短剧", got.get("drama"), "剧情短剧")
        eq("persona 说数字人出镜", got.get("persona"), "数字人出镜")
        eq("表里没有的原样返回（未知支路至少能对上）", got.get("unk"), "weird")
        eq("空值返回空", got.get("empty"), "")


# ── 2. 补齐 drama / persona（后端注册表本来就有） ──────────────
print("[2] 逐支路差里的 drama / persona 也换中文名（后端注册表早就有名）")
src_diff = _js.func_of(JS, "ltLanesDiffHtml") or ""
ok("逐支路差取支路名走 LANE_TITLE", "LANE_TITLE[ln]" in src_diff and ": ln" in src_diff)
src_hist_html = _js.func_of(JS, "ltLaneHistHtml") or ""
ok("「近 5 期」那块标题也走中文名", "laneName(ln)" in src_hist_html)
reg = ROOT / "webapp" / "lanes" / "registry.py"
if reg.exists():
    src_reg = reg.read_text(encoding="utf-8")
    for ln, name in (("drama", "剧情短剧"), ("persona", "数字人出镜")):
        ok("注册表里 %s 就叫「%s」（前端与后端同名）" % (ln, name),
           ln in src_reg and name in src_reg)
else:
    ok("注册表在盘上", False, str(reg))


# ── 3. 逐支路差：只看变慢的 ────────────────────────────────────
print("[3] 逐支路差给一颗「只看变慢的」：点了就地收起没变慢的行")
ok("每行带着它是「慢/快/一样/缺读数」", "data-ltdiffrow=" in src_diff)
ok("标题上写明几条变慢", "条变慢" in src_diff)
ok("只给一颗手，点了不重画", "data-ltdiffonly" in src_diff and "ltCmpAt" not in (src_diff or ""))
src_tog = _js.func_of(JS, "ltDiffOnlyToggle") or ""
ok("手只改显示、不动已选对比期", "ltCmpAt" not in src_tog and "ltApplyDiffOnly(" in src_tog)
src_pick = _js.func_of(JS, "ltHistAtPick") or ""
ok("摊开那一期时把手下也绑上", "data-ltdiffonly" in src_pick and "ltDiffOnlyToggle(" in src_pick)

if _js.node_exe():
    parts = [LS_STUB, _js.const_of(JS, "LANE_TITLE") or "",
             _js.const_of(JS, "LT_SLOW_MS") or "var LT_SLOW_MS = 50;", _js.const_of(JS, "LT_SLOW_RT") or "var LT_SLOW_RT = 1.2;", _js.func_of(JS, "ltLanesDiffHtml"), _js.const_of(JS, "LT_DIFFONLY_KEY") or "var LT_DIFFONLY_KEY = 'lanes.diffonly';",
             _js.func_of(JS, "ltDiffOnlyOn"), _js.func_of(JS, "ltDiffOnlySave"), _js.func_of(JS, "ltApplyDiffOnly"), _js.func_of(JS, "ltDiffOnlyToggle")]
    got, err = _js.run_node(parts, """
      var H = [
        { at: '2026-12-30 10:31:32', rows: [
          { lane: 'talk', cold_ms: 16640 }, { lane: 'codev', cold_ms: 681 },
          { lane: 'drama', cold_ms: 0 }] },
        { at: '2026-12-30 10:34:03', rows: [
          { lane: 'talk', cold_ms: 20120 }, { lane: 'codev', cold_ms: 6 },
          { lane: 'drama', cold_ms: 39 }] }
      ];
      var h = ltLanesDiffHtml(H, '2026-12-30 10:31:32', '2026-12-30 10:34:03');
      var ROWS = [
        { dataset: { ltdiffrow: 'slow' }, hidden: true },
        { dataset: { ltdiffrow: 'fast' }, hidden: true },
        { dataset: { ltdiffrow: 'same' }, hidden: true }
      ];
      var BOX = { dataset: { diffonly: '0' }, querySelectorAll: function () { return ROWS; }, querySelector: function () { return A; } };
      var A = { textContent: '只看变慢的（1 条）', closest: function () { return BOX; } };
      var r1 = ltDiffOnlyToggle(A);
      var t1 = A.textContent, s1 = NOTE.text;
      var hid1 = ROWS.map(function (x) { return !!x.hidden; });
      var r2 = ltDiffOnlyToggle(A);
      var t2 = A.textContent, s2 = NOTE.text;
      var hid2 = ROWS.map(function (x) { return !!x.hidden; });
      out = { h: h, r1: r1, t1: t1, s1: s1, hid1: hid1, r2: r2, t2: t2, s2: s2, hid2: hid2 };
    """)
    ok("算得出来", bool(got), err)
    if got:
        h = str(got.get("h") or "")
        ok("三个支路都在、drama 说成「剧情短剧」",
           "剧情短剧" in h and "「drama」" not in h, h)
        ok("说清几条、其中几条变慢", "共 3 条" in h and "1 条变慢" in h, h)
        ok("变慢那条标成 slow", 'data-ltdiffrow="slow"' in h, h)
        ok("没变慢的标成 fast", 'data-ltdiffrow="fast"' in h, h)
        eq("点一下：进「只看变慢的」", got.get("r1"), "slow")
        # P156：手上要把"还剩几条没收着"报出来，所以文字不是光秃秃的「看全部」了
        eq("手上文字换成「看全部（还有 2 条没收着）」", got.get("t1"), "看全部（还有 2 条没收着）")
        eq("只留 slow 那行，其余收起", got.get("hid1"), [False, True, True])
        ok("回话说清留了几条", "只看变慢的：1 条" in str(got.get("s1") or ""), got.get("s1"))
        eq("再点一下：回到看全部", got.get("r2"), "all")
        eq("手上文字回到「只看变慢的（1 条，另 2 条先收着）」", got.get("t2"),
           "只看变慢的（1 条，另 2 条先收着）")
        eq("三行都露出来", got.get("hid2"), [False, False, False])


# ── 4. 钉最慢那期：不许把「这一期」挤掉 ────────────────────────
print("[4] 对比满了再钉：若挤掉的正是「这一期」，先拦下来说清怎么办")
src_pin = _js.func_of(JS, "ltSlowPin") or ""
ok("挤之前先看会挤掉谁", "willKick" in src_pin and "ltCmpAt[0]" in src_pin)
ok("拦的时候不给假成功（不 push）", src_pin.index("willKick") < src_pin.index("ltCmpAt.push"))
ok("拦下来说清怎么办（点名次早那期、说清点哪颗）", "先点掉对比里最早的" in src_pin)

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
             "var BOX2 = { dataset: { lane: 'talk', at: '2026-12-30 09:15:00' }, innerHTML: '' };",
             _js.func_of(JS, "ltSlowPin")]
    got, err = _js.run_node(parts, """
      // 会挤掉 09:01:57，而它正是这一期 → 拦下
      var r1 = ltSlowPin('2026-12-30 08:53:15', BOX);
      var n1 = ltCmpAt.length;
      var s1 = NOTE.text, h1 = R.html;
      // 会挤掉 09:01:57，但这一期是 09:15:00 → 放行
      var r2 = ltSlowPin('2026-12-30 08:53:15', BOX2);
      var n2 = ltCmpAt.length;
      var s2 = NOTE.text, h2 = R.html;
      out = { r1: r1, n1: n1, s1: s1, h1: h1, r2: r2, n2: n2, s2: s2, h2: h2,
              first: ltCmpAt[0] };
    """)
    ok("算得出来", bool(got), err)
    if got:
        eq("会挤掉这一期：钉不进去（返回空）", got.get("r1"), "")
        eq("对比仍四期（没被悄悄改）", int(got.get("n1") or 0), 4)
        eq("也不重画（否则看着像钉成功了）", int(got.get("h1") or 0), 0)
        ok("话说清是哪一期不能挤、该点掉哪一期",
           "这一期" in str(got.get("s1") or "")
           and "先点掉对比里最早的" in str(got.get("s1") or "")
           and "09:07:18" in str(got.get("s1") or ""),
           got.get("s1"))
        eq("挤掉的不是这一期：照旧钉进去", got.get("r2"), "2026-12-30 08:53:15")
        eq("五期进来挤掉最早那期", int(got.get("n2") or 0), 4)
        eq("挤掉的是 09:01:57", got.get("first"), "2026-12-30 09:07:18")
        ok("回话里报挤掉了谁", "挤掉了" in str(got.get("s2") or ""), got.get("s2"))


# ── 5. 那颗手带上读数 ──────────────────────────────────────────
print("[5] 「把全账最慢那期（…）」后面带上它到底多慢")
src_cold = _js.func_of(JS, "ltColdOf") or ""
ok("有一个按「路 + 期」取冷读的口子", "cold_ms" in src_cold)
ok("手上带着读数（时间 · 秒数）", "slowTag" in src_hist_html and "fmt(slowCold)" in src_hist_html)
ok("已经在对比里那句也带读数", src_hist_html.count("slowTag") >= 2, src_hist_html.count("slowTag"))

if _js.node_exe():
    parts = [LS_STUB, _js.func_of(JS, "ltColdOf")]
    got, err = _js.run_node(parts, """
      var H = [
        { at: '2026-12-30 10:31:32', rows: [
          { lane: 'talk', cold_ms: 16640 }, { lane: 'codev', cold_ms: 681 }] },
        { at: '2026-12-30 10:34:03', rows: [
          { lane: 'talk', cold_ms: 1320 }, { lane: 'codev', cold_ms: 6 }] }
      ];
      out = { a: ltColdOf('talk', H, '2026-12-30 10:31:32'),
              b: ltColdOf('codev', H, '2026-12-30 10:31:32'),
              noLane: ltColdOf('drama', H, '2026-12-30 10:31:32'),
              noAt: ltColdOf('talk', H, '2026-12-30 23:59:59'),
              bad: ltColdOf('talk', null, '2026-12-30 10:31:32') };
    """)
    ok("算得出来", bool(got), err)
    if got:
        eq("那一期 talk 是 16640ms", int(got.get("a") or 0), 16640)
        eq("同一期 codev 是 681ms", int(got.get("b") or 0), 681)
        eq("那期没这一路：0（不凭空编）", int(got.get("noLane") or 0), 0)
        eq("账里没这一期：0", int(got.get("noAt") or 0), 0)
        eq("账是空的：0", int(got.get("bad") or 0), 0)


# ── 6. 趟数与累计合成一句 ──────────────────────────────────────
print("[6] 「今天来这一路第 N 趟，累计 M 分钟」合成一句，不再各说一遍「今天」")
src_today = _js.func_of(JS, "ltTodayTxt") or ""
ok("有个合并的口子", "ltTripCount" in src_today and "ltLaneTotalTxt" in src_today)
src_trip = _js.func_of(JS, "ltTripTxt") or ""
ok("计数抽出来单放（两条路都只自增一次）", "ltTripCount(lane)" in src_trip)
ok("切支路那句改走合并版", "ltTodayTxt(lane," in src_sw)
ok("不再单独挂累计那句", "'　· ' + totalTxt" not in src_sw and "ltLaneTotalTxt(lane)" not in src_sw)

if _js.node_exe():
    parts = [LS_STUB,
             _js.const_of(JS, "ltPad2") or "var ltPad2 = function (n) { return ('0' + Number(n)).slice(-2); };",
             (_js.const_of(JS, "LANE_TOTAL_KEY") or "var LANE_TOTAL_KEY = 'lanes.lanetotal';"),
             (_js.const_of(JS, "LANE_TRIPS_KEY") or "var LANE_TRIPS_KEY = 'lanes.lanetrips';"),
             # P156：ltTodayTxt 尾巴要读"最久一趟"，得把这两个口子一起带上
             (_js.const_of(JS, "LANE_LONG_KEY") or "var LANE_LONG_KEY = 'lanes.lanelong';"),
             _js.func_of(JS, "ltDwellTxt"), _js.func_of(JS, "ltLaneLongRead"),
             _js.func_of(JS, "ltNowStr"), _js.func_of(JS, "ltLaneTotalRead"),
             _js.func_of(JS, "ltLaneTotalAdd"), _js.func_of(JS, "ltLaneTotalTxt"),
             _js.func_of(JS, "ltTripCount"), _js.func_of(JS, "ltTripTxt"),
             _js.func_of(JS, "ltTodayTxt")]
    got, err = _js.run_node(parts, """
      var a = ltTodayTxt('talk');                 // 头一趟、还没待够一分钟
      ltLaneTotalAdd('talk', 120 * 1000);
      var b = ltTodayTxt('talk');                 // 第二趟、累计 2 分钟
      var c = ltTodayTxt('talk');                 // 第三趟
      ltLaneTotalAdd('codev', 90 * 60 * 1000);
      var d = ltTodayTxt('codev');                // 头一趟、1 小时 30 分
      var old = ltTripTxt('cut');                 // 老句式仍在（P153 的断言靠它）
      out = { a: a, b: b, c: c, d: d, old: old, n: JSON.parse(localStorage.getItem(LANE_TRIPS_KEY)) };
    """)
    ok("算得出来", bool(got), err)
    if got:
        eq("头一趟、没待够一分钟：只说头一趟", got.get("a"), "今天来这一路头一趟")
        eq("第二趟 + 累计 2 分钟：合成一句", got.get("b"), "今天来这一路第 2 趟，累计 2 分钟")
        eq("第三趟：趟数真在涨", got.get("c"), "今天来这一路第 3 趟，累计 2 分钟")
        eq("小时级照旧换算", got.get("d"), "今天来这一路头一趟，累计 1 小时 30 分")
        eq("老句式没被拆掉（P153 还在用）", got.get("old"), "今天头一趟来这一路")
        eq("一整天只自增了三次（没重算）",
           int(((got.get("n") or {}).get("c") or {}).get("talk") or 0), 3)


# ── 7. 导出接线与旧钉子 ───────────────────────────────────────
print("[7] 导出接线与旧钉子")
tail = JS.split("window.LanesUI = {")[-1]
for nm in ("laneName", "ltColdOf", "ltDiffOnlyToggle", "ltTripCount", "ltTodayTxt",
           "ltLaneTotalTxt", "ltSlowPin", "ltLanesDiffHtml"):
    ok("LanesUI 导出了 %s" % nm, nm + ":" in tail or nm + " :" in tail or nm in tail)
ok("P154 的钉最慢那期仍在", "data-ltslowat" in JS)
ok("P154 的逐支路差仍在", "逐支路比" in JS)
ok("P154 的成本档固定仍在", "data-cvkeypin" in JS)
ok("P154 的跨天说明仍在", "ltDwellStaleTxt(" in JS)
ok("P153 的今天第几趟仍在", "今天头一趟来这一路" in JS)
ok("P152 的「近 5 期」仍能点", "data-ltlaneat" in JS)

print()
print("P155 单测：%d 项通过 / %d 项失败（共 %d）" % (OK[0], OK[1], OK[0] + OK[1]))
if OK[1]:
    sys.exit(1)
