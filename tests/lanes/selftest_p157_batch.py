# -*- coding: utf-8 -*-
"""P157 单测：缺读数分行说清哪一期没跑 + 标题给名单 /
「近 5 期」这一期那行带记号 / 这一段口径（不是"最近 5 期"就说清后面还有几期）/
趟数补「上一次是 HH:MM」 / 页签上最近一次变慢的那一支带小点 / 记住「只看变慢的」这个视图。

跑法（在项目根）：
    set PYTHONNOUSERSITE=1
    set PYTHONPATH=<root>\\scripts;<root>\\webapp;<root>\\tests\\lanes
    python tests\\lanes\\selftest_p157_batch.py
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
var NOTE = { text: '', hidden: true };
function jobNote(t, k, a) { NOTE.text = t || ''; NOTE.hidden = !t; }
"""

src_diff = _js.func_of(JS, "ltLanesDiffHtml") or ""
src_hist = _js.func_of(JS, "ltLaneHistHtml") or ""
src_apply = _js.func_of(JS, "ltApplyDiffOnly") or ""
src_tog = _js.func_of(JS, "ltDiffOnlyToggle") or ""
src_pick = _js.func_of(JS, "ltHistAtPick") or ""
src_map = _js.func_of(JS, "ltSlowLaneMap") or ""
src_last = _js.func_of(JS, "ltLastTxt") or ""
src_today = _js.func_of(JS, "ltTodayTxt") or ""
src_lane = _js.func_of(JS, "renderLanes") or ""

# ── 1. 缺读数：分行说清是哪一期没跑，标题给名单 ──────────────────
print("[1] 逐支路差里缺读数的那几支：分开说「这一期没跑 / 对比那期没跑」，标题给一份名单")
ok("分两份记（这一期漏跑 / 对比那期漏跑）", "missCur" in src_diff and "missOld" in src_diff)
ok("行里说清方向", "这一期没跑（对比那期 " in src_diff and "对比那期没跑（这一期 " in src_diff)
ok("标题挂名单", "这一期没跑：' + esc(missCur.join" in src_diff)

if _js.node_exe():
    parts = [LS_STUB, _js.const_of(JS, "LANE_TITLE") or "",
             _js.const_of(JS, "LT_SLOW_MS") or "var LT_SLOW_MS = 50;", _js.const_of(JS, "LT_SLOW_RT") or "var LT_SLOW_RT = 1.2;", _js.func_of(JS, "ltLanesDiffHtml")]
    got, err = _js.run_node(parts, """
      var H = [
        { at: '2026-12-30 10:00:00', rows: [
          { lane: 'talk', cold_ms: 40000 }, { lane: 'codev', cold_ms: 6000 },
          { lane: 'reverse', cold_ms: 9000 }] },
        { at: '2026-12-30 10:10:00', rows: [
          { lane: 'codev', cold_ms: 60 }, { lane: 'reverse', cold_ms: 400 },
          { lane: 'drama', cold_ms: 8000 }] }
      ];
      var h = ltLanesDiffHtml(H, '2026-12-30 10:00:00', '2026-12-30 10:10:00');
      out = { h: h };
    """)
    ok("算得出来", bool(got), err)
    if got:
        h = str(got.get("h") or "")
        ok("标题点名这一期没跑的是图形口播", "（这一期没跑：图形口播）" in h, h[:200])
        ok("标题点名对比那期没跑的是剧情短剧", "（对比那期没跑：剧情短剧）" in h, h[:200])
        ok("图形口播那行说清方向与读数",
           "「图形口播」这一期没跑（对比那期 40.00 秒，这一期没读数），没法比" in h, h[:400])
        ok("剧情短剧那行说清另一边",
           "「剧情短剧」对比那期没跑（这一期 8.00 秒，那期没读数），没法比" in h, h[:400])
        ok("缺读数的行仍排在变慢组之后、快组之前", h.index("图形口播") < h.index("拆片分析"), h[:400])


# ── 2. 「近 5 期」里这一期那行带记号 ────────────────────────────
print("[2] 「近 5 期」里这一期那行：行首金点 + 左侧金边 + 行尾写「这一期」")
ok("这一期的行带 data-ltcur", 'data-ltcur="1"' in src_hist)
ok("行首有个金点", '<span style="color:var(--gold)">●</span>' in src_hist)
ok("左侧留了一道金边", "border-left:2px solid var(--gold)" in src_hist)

if _js.node_exe():
    parts = [LS_STUB, _js.const_of(JS, "LANE_TITLE") or "",
             (_js.const_of(JS, "LT_CMP_MAX") or "var LT_CMP_MAX = 4;"),
             "var ltCmpAt = [];",
             _js.func_of(JS, "ltCmpPinsHtml"), _js.func_of(JS, "ltLaneHistRows"),
             _js.func_of(JS, "ltLaneHistTxt"), _js.func_of(JS, "ltHasKey"),
             _js.func_of(JS, "ltVsCurTxt"), _js.func_of(JS, "ltVsNormTxt"),
             _js.func_of(JS, "ltNormMs"), _js.func_of(JS, "ltColdOf"),
             _js.func_of(JS, "ltCmpTxt"), _js.func_of(JS, "ltCmpSlowest"),
             _js.func_of(JS, "laneName"),
             _js.func_of(JS, "ltNormN"), _js.func_of(JS, "ltLaneHistHtml")]
    got, err = _js.run_node(parts, """
      var H = [];
      for (var i = 1; i <= 3; i += 1) {
        H.push({ at: '2026-12-30 1' + i + ':00:00', rows: [{ lane: 'talk', cold_ms: 1000 + i * 100 }] });
      }
      var h = ltLaneHistHtml('talk', H, '2026-12-30 12:00:00');
      out = { h: h };
    """)
    ok("算得出来", bool(got), err)
    if got:
        h = str(got.get("h") or "")
        ok("这一期那行带 data-ltcur", 'data-ltcur="1"' in h, h[:300])
        ok("这一期那行带金边", "border-left:2px solid var(--gold)" in h, h[:300])
        ok("写着「这一期」", "这一期" in h, h[:300])
        ok("只有一行带 data-ltcur", h.count('data-ltcur="1"') == 1, h.count('data-ltcur="1"'))
        ok("这一期那行不再靠行尾一句话认（旧文案没留在输出里）", "（就是这一期）" not in h, h[:400])


# ── 3. 这一段口径：不是「最近 5 期」就说清后面还有几期 ────────────
print("[3] 窗口是「这一期 + 往前 4 期」：不等于最近 5 期时，标题与顶上那句都照实说")
ok("算了后面还有几期", "newerN" in src_hist)
ok("标题分两档", "这一段 ' + rows.length" in src_hist and "这一路最近 ' + rows.length" in src_hist)
ok("顶上那句按档改词", "这一段最新一期" in src_hist and "最近一期" in src_hist)

if _js.node_exe():
    parts = [LS_STUB, _js.const_of(JS, "LANE_TITLE") or "",
             (_js.const_of(JS, "LT_CMP_MAX") or "var LT_CMP_MAX = 4;"),
             "var ltCmpAt = [];",
             _js.func_of(JS, "ltCmpPinsHtml"), _js.func_of(JS, "ltLaneHistRows"),
             _js.func_of(JS, "ltLaneHistTxt"), _js.func_of(JS, "ltHasKey"),
             _js.func_of(JS, "ltVsCurTxt"), _js.func_of(JS, "ltVsNormTxt"),
             _js.func_of(JS, "ltNormMs"), _js.func_of(JS, "ltColdOf"),
             _js.func_of(JS, "ltCmpTxt"), _js.func_of(JS, "ltCmpSlowest"),
             _js.func_of(JS, "laneName"),
             _js.func_of(JS, "ltNormN"), _js.func_of(JS, "ltLaneHistHtml")]
    got, err = _js.run_node(parts, """
      // 8 期，这一期是最早那期 → 窗口 5 期，后面还有 7 期
      var H = [{ at: '2026-12-30 09:00:00', rows: [{ lane: 'talk', cold_ms: 3000 }] }];
      for (var i = 10; i <= 16; i += 1) {
        H.push({ at: '2026-12-30 ' + i + ':00:00', rows: [{ lane: 'talk', cold_ms: 1000 + i * 100 }] });
      }
      var h = ltLaneHistHtml('talk', H, '2026-12-30 09:00:00');
      var h2 = ltLaneHistHtml('talk', H, '2026-12-30 16:00:00');
      out = { h: h, h2: h2 };
    """)
    ok("算得出来", bool(got), err)
    if got:
        h = str(got.get("h") or "")
        ok("标题说这是「这一段 5 期」", "这一段 5 期" in h, h[:200])
        ok("标题说后面还有 7 期没列在这", "这一期之后还有 7 期没列在这" in h, h[:200])
        ok("顶上那句改口叫「这一段最新一期」", "这一段最新一期" in h, h[:300])
        h2 = str(got.get("h2") or "")
        ok("这一期就是最新那期时仍说「这一路最近 5 期」", "这一路最近 5 期" in h2, h2[:200])
        ok("那档顶上仍说「最近一期」", "最近一期" in h2 and "这一段最新一期" not in h2, h2[:300])


# ── 4. 趟数补「上一次是 HH:MM」 ─────────────────────────────────
print("[4] 趟数那句补「上一次是几点」：按支路记上次进来的时刻，分今天 / 昨天 / 更早三档")
ok("有个按支路读的口子", "function ltLaneLastRead" in JS and "LANE_LAST_KEY" in JS)
ok("进入时先读旧的再写新的", "prevEnter" in JS and "ltLaneLastWrite(lane)" in JS)
ok("ltTodayTxt 收第二个参数", "function ltTodayTxt(lane, prevMs)" in src_today)
ok("尾巴拼上去", "上一次是 " in src_today)

if _js.node_exe():
    parts = [LS_STUB,
             _js.const_of(JS, "LANE_LAST_KEY") or "var LANE_LAST_KEY = 'lanes.lanelast';",
             _js.const_of(JS, "ltPad2") or "const ltPad2 = function (n) { return ('0' + Number(n)).slice(-2); };",
             _js.func_of(JS, "ltNowStr"),
             _js.func_of(JS, "ltLaneLastRead"), _js.func_of(JS, "ltLaneLastWrite"),
             _js.func_of(JS, "ltLastTxt"),
             # ltTodayTxt 的其它依赖用桩顶上，只验尾巴这一句
             "function ltTripCount(k) { return 2; }",
             "function ltLaneTotalTxt(k) { return '今天在这一路累计待了 5 分钟'; }",
             "function ltLaneLongRead(k) { return 240000; }",
             "function ltDwellTxt(ms) { return '4 分钟'; }",
             _js.func_of(JS, "ltTodayTxt")]
    got, err = _js.run_node(parts, """
      var now = Date.now();
      var t0 = new Date(); t0.setHours(0, 0, 0, 0);
      var day0 = t0.getTime();
      var todayMs = now - 90 * 1000;                 // 90 秒前 → 说 HH:MM
      var justMs = now - 20 * 1000;                  // 20 秒前 → 同一趟，不说
      // P158：按日历造，别按「几小时前」——凌晨跑时 26 小时前是前天，不是昨天
      var yMs = day0 - 3600 * 1000;                  // 昨天 23:00 → 昨天
      var oldMs = day0 - 3 * 86400 * 1000;           // 三天前零点 → MM-DD HH:MM
      var t1 = ltLastTxt(todayMs);
      var t2 = ltLastTxt(justMs);
      var t3 = ltLastTxt(yMs);
      var t4 = ltLastTxt(oldMs);
      var t5 = ltLastTxt(0);
      ltLaneLastWrite('talk');
      var r1 = ltLaneLastRead('talk');
      var r2 = ltLaneLastRead('cut');
      var say = ltTodayTxt('talk', todayMs);
      out = { t1: t1, t2: t2, t3: t3, t4: t4, t5: t5, r1: r1, r2: r2, say: say };
    """)
    ok("算得出来", bool(got), err)
    if got:
        t1 = str(got.get("t1") or "")
        ok("90 秒前：说成 HH:MM（跨零点那一分半会落到昨天，也算对）",
           (len(t1) == 5 and ":" in t1) or t1.startswith("昨天 "), t1)
        eq("20 秒前：当成同一趟，不说", got.get("t2"), "")
        ok("昨天夜里：说「昨天 HH:MM」", str(got.get("t3") or "").startswith("昨天 "), got.get("t3"))
        ok("三天前：说「MM-DD HH:MM」", "-" in str(got.get("t4") or "") and ":" in str(got.get("t4") or ""),
           got.get("t4"))
        eq("没记过：空", got.get("t5"), "")
        ok("写下去读得回来", int(got.get("r1") or 0) > 0, got.get("r1"))
        eq("没进过的支路：0（不凭空编）", int(got.get("r2") or 0), 0)
        ok("合进趟数那句",
           "今天来这一路第 2 趟，累计 5 分钟，最久一趟 4 分钟，上一次是 " in str(got.get("say") or ""),
           got.get("say"))


# ── 5. 页签上最近一次变慢的那一支带小点 ────────────────────────
print("[5] 页签上最近一次变慢的那一支：淡金小点（门槛：绝对涨 50ms 以上、且到 1.2 倍）")
ok("有个算的口子", "function ltSlowLaneMap" in JS)
ok("按最近两期比", "hs[hs.length - 2]" in src_map and "hs[hs.length - 1]" in src_map)
ok("门槛写在里面", "d > LT_SLOW_MS" in src_map and "rt >= LT_SLOW_RT" in src_map)
ok("页签渲染时挂小点", "ltSlowLaneMap()" in src_lane and "lane-dot" in src_lane)
ok("样式表里有小点", ".lane-dot{" in HTML and "border-radius:50%" in HTML)

if _js.node_exe():
    parts = [LS_STUB, _js.const_of(JS, "LT_SLOW_MS") or "var LT_SLOW_MS = 50;", _js.const_of(JS, "LT_SLOW_RT") or "var LT_SLOW_RT = 1.2;", _js.func_of(JS, "ltSlowLaneMap")]
    got, err = _js.run_node(parts, """
      S.ltDoc = { history: [
        { at: 'a', rows: [
          { lane: 'talk', cold_ms: 1000 }, { lane: 'codev', cold_ms: 1000 },
          { lane: 'reverse', cold_ms: 1000 }, { lane: 'cut', cold_ms: 1000 },
          { lane: 'drama', cold_ms: 0 }] },
        { at: 'b', rows: [
          { lane: 'talk', cold_ms: 5000 },   // 慢 4 秒：要点
          { lane: 'codev', cold_ms: 1030 },  // 只慢 30ms：不点
          { lane: 'reverse', cold_ms: 1300 },// 慢 300ms 且 1.3 倍：要点
          { lane: 'cut', cold_ms: 500 },     // 变快了：不点
          { lane: 'drama', cold_ms: 0 }] }   // 有一期没读数：不点
      ] };
      var m = ltSlowLaneMap();
      S.ltDoc = { history: [{ at: 'a', rows: [{ lane: 'talk', cold_ms: 1000 }] }] };
      var one = ltSlowLaneMap();
      out = { keys: Object.keys(m).sort(), talk: m.talk, rev: m.reverse,
              hasCodev: !!m.codev, hasCut: !!m.cut, hasDrama: !!m.drama,
              oneCount: Object.keys(one).length };
    """)
    ok("算得出来", bool(got), err)
    if got:
        eq("只点两支（图形口播、拆片分析）", got.get("keys"), ["reverse", "talk"])
        ok("图形口播那条带着慢了多少", int((got.get("talk") or {}).get("d") or 0) == 4000, got.get("talk"))
        ok("拆片分析那条也在", int((got.get("rev") or {}).get("d") or 0) == 300, got.get("rev"))
        eq("只慢 30ms 的不点", got.get("hasCodev"), False)
        eq("变快的不点", got.get("hasCut"), False)
        eq("有一期没读数的不点", got.get("hasDrama"), False)
        eq("只有一期账时一个都不点", int(got.get("oneCount") or 0), 0)


# ── 6. 记住「只看变慢的」这个视图 ───────────────────────────────
print("[6] 记住「只看变慢的」：点了就存，摊开新一期直接按这个视图摆")
ok("有存与读两个口子", "function ltDiffOnlyOn" in JS and "function ltDiffOnlySave" in JS)
ok("收行与手文案抽成一份口径", "function ltApplyDiffOnly" in src_apply)
ok("摊开时就按记住的摆", "ltDiffOnlyOn() ? '1' : '0'" in src_pick and "ltApplyDiffOnly(box, true)" in src_pick)
ok("toggle 存下来", "ltDiffOnlySave(box.dataset.diffonly === '1')" in src_tog)

if _js.node_exe():
    parts = [LS_STUB,
             _js.const_of(JS, "LT_DIFFONLY_KEY") or "var LT_DIFFONLY_KEY = 'lanes.diffonly';",
             _js.func_of(JS, "ltDiffOnlyOn"), _js.func_of(JS, "ltDiffOnlySave"),
             _js.func_of(JS, "ltApplyDiffOnly"), _js.func_of(JS, "ltDiffOnlyToggle")]
    got, err = _js.run_node(parts, """
      var ROWS = [
        { dataset: { ltdiffrow: 'slow' }, hidden: false },
        { dataset: { ltdiffrow: 'fast' }, hidden: false },
        { dataset: { ltdiffrow: 'same' }, hidden: false },
        { dataset: { ltdiffrow: 'sum' }, hidden: false }
      ];
      var HAND = { textContent: '', title: '' };
      var BOX = {
        dataset: { diffonly: '0' },
        querySelectorAll: function () { return ROWS; },
        querySelector: function (s) { return s === '[data-ltdiffonly]' ? HAND : null; }
      };
      var A = { closest: function () { return BOX; } };
      var on0 = ltDiffOnlyOn();
      var r1 = ltDiffOnlyToggle(A);
      var st1 = { on: BOX.dataset.diffonly, hand: HAND.textContent, say: NOTE.text,
                  hid: ROWS.map(function (x) { return !!x.hidden; }), saved: localStorage.getItem(LT_DIFFONLY_KEY) };
      var r2 = ltDiffOnlyToggle(A);
      var st2 = { on: BOX.dataset.diffonly, hand: HAND.textContent, say: NOTE.text,
                  hid: ROWS.map(function (x) { return !!x.hidden; }), saved: localStorage.getItem(LT_DIFFONLY_KEY) };
      // 新摊开的一块：按记住的（此时是 0）摆 → 不收行
      var ROWS3 = [
        { dataset: { ltdiffrow: 'slow' }, hidden: false },
        { dataset: { ltdiffrow: 'fast' }, hidden: false },
        { dataset: { ltdiffrow: 'sum' }, hidden: false }
      ];
      var HAND3 = { textContent: '', title: '' };
      var BOX3 = {
        dataset: { diffonly: ltDiffOnlyOn() ? '1' : '0' },
        querySelectorAll: function () { return ROWS3; },
        querySelector: function () { return HAND3; }
      };
      ltApplyDiffOnly(BOX3, true);
      var st3 = { on: BOX3.dataset.diffonly, hand: HAND3.textContent,
                  hid: ROWS3.map(function (x) { return !!x.hidden; }) };
      out = { on0: on0, r1: r1, st1: st1, r2: r2, st2: st2, st3: st3 };
    """)
    ok("算得出来", bool(got), err)
    if got:
        eq("一开始是看全部", got.get("on0"), False)
        eq("点一下：进只看变慢的", got.get("r1"), "slow")
        eq("存下来是 1", (got.get("st1") or {}).get("saved"), "1")
        eq("只留 slow 与汇总，fast/same 收起来",
           (got.get("st1") or {}).get("hid"), [False, True, True, False])
        ok("手翻成「看全部（还有 2 条没收着）」",
           str((got.get("st1") or {}).get("hand") or "").startswith("看全部（还有 2 条没收着"), got.get("st1"))
        ok("回话说清收了几条", "只看变慢的：1 条，其余 2 条先收着" in str((got.get("st1") or {}).get("say") or ""),
           (got.get("st1") or {}).get("say"))
        eq("再点一下：回到看全部", got.get("r2"), "all")
        eq("存下来是 0", (got.get("st2") or {}).get("saved"), "0")
        eq("四行都露出来", (got.get("st2") or {}).get("hid"), [False, False, False, False])
        eq("新摊开的一块按记住的（看全部）摆：不收行",
           (got.get("st3") or {}).get("hid"), [False, False, False])


# ── 7. 导出接线与旧钉子 ────────────────────────────────────────
print("[7] 导出接线与旧钉子")
tail = JS.split("window.LanesUI = {")[-1]
for nm in ("ltLanesDiffHtml", "ltLaneHistHtml", "ltDiffOnlyToggle", "ltSlowPin",
           "ltTodayTxt", "ltApplyDiffOnly", "ltSlowLaneMap", "renderLanes"):
    ok("LanesUI 导出了 %s" % nm, nm in tail)
ok("P156 的排序仍在", "rank" in JS and "slow: 1, miss: 2" in JS)
ok("P156 的「改档自动跟」仍在", "改档自动跟" in JS)
ok("P156 的最久一趟仍在", "LANE_LONG_KEY" in JS)
ok("P156 的全选翻面仍在", "取消全选" in JS)
ok("P155 的「只看变慢的」仍在", "只看变慢的（" in JS)
ok("P154 的逐支路差仍在", "逐支路比" in JS)
ok("P152 的「近 5 期」仍能点", "data-ltlaneat" in JS)

print()
print("P157 单测：%d 项通过 / %d 项失败（共 %d）" % (OK[0], OK[1], OK[0] + OK[1]))
if OK[1]:
    sys.exit(1)
