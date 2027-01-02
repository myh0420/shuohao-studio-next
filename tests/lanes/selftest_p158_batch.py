# -*- coding: utf-8 -*-
"""P158 单测：变慢门槛收口（50ms 且 1.2 倍，差一点的另说一档）/
「这一路平常」说清是几期算的中位数 / 缺读数那几行挂一颗能点的手 /
「这一段 N 期」能在时序里往旧往新挪 / 成本格与「上一版钉住」两处口径分开 /
页签小点补淡态（近三期里前一回变慢）。

跑法（在项目根）：
    set PYTHONNOUSERSITE=1
    set PYTHONPATH=<root>\\scripts;<root>\\webapp;<root>\\tests\\lanes
    python tests\\lanes\\selftest_p158_batch.py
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
src_map = _js.func_of(JS, "ltSlowLaneMap") or ""
src_lane = _js.func_of(JS, "renderLanes") or ""
src_shift = _js.func_of(JS, "ltHistShiftTo") or ""
src_pinnote = _js.func_of(JS, "cvPinNoteHtml") or ""
src_soon = _js.func_of(JS, "pinSoonBanner") or ""

CONST_HIST = [LS_STUB,
              _js.const_of(JS, "LANE_TITLE") or "",
              _js.const_of(JS, "LT_CMP_MAX") or "var LT_CMP_MAX = 4;",
              _js.const_of(JS, "LT_SLOW_MS") or "var LT_SLOW_MS = 50;",
              _js.const_of(JS, "LT_SLOW_RT") or "var LT_SLOW_RT = 1.2;",
              "var ltCmpAt = [];"]
HIST_PARTS = CONST_HIST + [
    _js.func_of(JS, "ltCmpPinsHtml"), _js.func_of(JS, "ltLaneHistRows"),
    _js.func_of(JS, "ltLaneHistTxt"), _js.func_of(JS, "ltHasKey"),
    _js.func_of(JS, "ltVsCurTxt"), _js.func_of(JS, "ltVsNormTxt"),
    _js.func_of(JS, "ltNormMs"), _js.func_of(JS, "ltColdOf"),
    _js.func_of(JS, "ltCmpTxt"), _js.func_of(JS, "ltCmpSlowest"),
    _js.func_of(JS, "laneName"),
    _js.func_of(JS, "ltNormN"),
    _js.func_of(JS, "ltLaneHistHtml")]


# ── 1. 变慢门槛收口：50ms 且 1.2 倍 ────────────────────────────
print("[1] 变慢门槛收口：绝对涨 50ms 以上、且到 1.2 倍才算；差一点的另说一档并给原因")
ok("两个门槛写成常量", "LT_SLOW_MS" in JS and "LT_SLOW_RT" in JS)
ok("常量在 50 / 1.2", "LT_SLOW_MS = 50" in JS and "LT_SLOW_RT = 1.2" in JS)
ok("slow 判定用这两个门槛", "d > LT_SLOW_MS && r >= LT_SLOW_RT" in src_diff)
ok("另立一档 tiny（慢了一点但不到门槛）", "const tiny =" in src_diff)
ok("排序有五档", "slow: 1" in src_diff and "tiny: 3" in src_diff)

if _js.node_exe():
    parts = [LS_STUB, _js.const_of(JS, "LANE_TITLE") or "",
             _js.const_of(JS, "LT_SLOW_MS") or "var LT_SLOW_MS = 50;",
             _js.const_of(JS, "LT_SLOW_RT") or "var LT_SLOW_RT = 1.2;",
             _js.func_of(JS, "ltLanesDiffHtml")]
    got, err = _js.run_node(parts, """
      var H = [
        { at: '2026-12-30 10:00:00', rows: [
          { lane: 'talk', cold_ms: 1000 }, { lane: 'codev', cold_ms: 800 },
          { lane: 'reverse', cold_ms: 100 }, { lane: 'cut', cold_ms: 63 },
          { lane: 'drama', cold_ms: 500 }] },
        { at: '2026-12-30 10:10:00', rows: [
          { lane: 'talk', cold_ms: 5000 }, { lane: 'codev', cold_ms: 880 },
          { lane: 'reverse', cold_ms: 400 }, { lane: 'cut', cold_ms: 66 },
          { lane: 'drama', cold_ms: 400 }] }
      ];
      var h = ltLanesDiffHtml(H, '2026-12-30 10:00:00', '2026-12-30 10:10:00');
      // 只差 3ms 的一支：涨得不够门槛
      var H2 = [
        { at: 'a', rows: [{ lane: 'codev', cold_ms: 63 }] },
        { at: 'b', rows: [{ lane: 'codev', cold_ms: 66 }] }
      ];
      var h2 = ltLanesDiffHtml(H2, 'a', 'b');
      out = { h: h, h2: h2 };
    """)
    ok("算得出来", bool(got), err)
    if got:
        h = str(got.get("h") or "")
        ok("涨 4 秒且 5 倍：算变慢",
           "这一期慢 4.00 秒（5.0 倍）" in h, h[:500])
        ok("只慢 80ms、1.1 倍：不算变慢，并说清是倍数不够",
           "这一期慢 80ms（倍数只有 1.1，不到 1.2 倍，不算变慢）" in h, h[:600])
        ok("慢 300ms、4 倍：仍算变慢",
           "这一期慢 300ms（4.0 倍）" in h, h[:600])
        ok("变快的照旧单独说", "这一期快 100ms" in h, h[:600])
        ok("不算变慢的那档不排在算变慢的前面",
           h.index("慢 4.00 秒") < h.index("慢 80ms"), h[:600])
        h2 = str(got.get("h2") or "")
        ok("只涨 3ms：不算变慢，并说清是没到 50ms",
           "这一期慢 3ms（涨得不够 50ms，不算变慢）" in h2, h2[:400])


# ── 2. 「这一路平常」说清几期算的 ──────────────────────────────
print("[2] 「这一路平常 X 秒」把样本数一起写出来；少于 5 期直说别当准数")
ok("有个数期的口子", "function ltNormN" in JS)
ok("标题里带上期数", "历次中位数，" in src_hist and "normN" in src_hist)
ok("少于 5 期补一句", "别当准数" in src_hist)

if _js.node_exe():
    got, err = _js.run_node(HIST_PARTS, """
      // 7 期账，talk 只出现在其中 3 期
      var H = [];
      for (var i = 1; i <= 7; i += 1) {
        var rows = [{ lane: 'codev', cold_ms: 60 + i }];
        if (i <= 5 && i % 2 === 1) rows.push({ lane: 'talk', cold_ms: 1000 + i * 100 });
        H.push({ at: '2026-12-30 0' + i + ':00:00', rows: rows });
      }
      var n3 = ltNormN(H, 'talk');
      var n7 = ltNormN(H, 'codev');
      var n0 = ltNormN(H, 'cut');
      var h3 = ltLaneHistHtml('talk', H, '2026-12-30 07:00:00');
      var h7 = ltLaneHistHtml('codev', H, '2026-12-30 07:00:00');
      out = { n3: n3, n7: n7, n0: n0, h3: h3, h7: h7 };
    """)
    ok("算得出来", bool(got), err)
    if got:
        eq("talk 只有 3 期有读数", int(got.get("n3") or 0), 3)
        eq("codev 7 期都有", int(got.get("n7") or 0), 7)
        eq("没进过账的支路：0", int(got.get("n0") or 0), 0)
        h3 = str(got.get("h3") or "")
        ok("3 期那档：写明 3 期并说别当准数",
           "历次中位数，3 期；才这么几期，别当准数" in h3, h3[:300])
        h7 = str(got.get("h7") or "")
        ok("7 期那档：写明 7 期且不加那句",
           "历次中位数，7 期" in h7 and "别当准数" not in h7, h7[:300])


# ── 3. 缺读数那几行挂一颗手 ────────────────────────────────────
print("[3] 缺读数（这一期没跑 / 对比那期没跑）那几行：跟一句「去这一路看看」，点它切过去")
ok("行对象带 h 字段", "h: " in src_diff and "data-ltsetlane" in src_diff)
ok("汇总行不给手", "sum: 9" in src_diff)
ok("渲染时优先用手", "x.h != null ? x.h : esc(x.t)" in src_diff)

if _js.node_exe():
    parts = [LS_STUB, _js.const_of(JS, "LANE_TITLE") or "",
             _js.const_of(JS, "LT_SLOW_MS") or "var LT_SLOW_MS = 50;",
             _js.const_of(JS, "LT_SLOW_RT") or "var LT_SLOW_RT = 1.2;",
             _js.func_of(JS, "ltLanesDiffHtml")]
    got, err = _js.run_node(parts, """
      var H = [
        { at: '2026-12-30 10:00:00', rows: [
          { lane: 'talk', cold_ms: 40000 }, { lane: 'codev', cold_ms: 60 }] },
        { at: '2026-12-30 10:10:00', rows: [
          { lane: 'reverse', cold_ms: 8000 }, { lane: 'codev', cold_ms: 66 }] }
      ];
      var h = ltLanesDiffHtml(H, '2026-12-30 10:00:00', '2026-12-30 10:10:00');
      out = { h: h, hands: (h.match(/data-ltsetlane=/g) || []).length };
    """)
    ok("算得出来", bool(got), err)
    if got:
        h = str(got.get("h") or "")
        ok("这一期没跑那行带手",
           "这一期没跑（对比那期 40.00 秒" in h and "去这一路看看" in h, h[:600])
        ok("对比那期没跑那行也带手",
           "对比那期没跑（这一期 8.00 秒" in h, h[:600])
        eq("手正好两颗（别的行不给）", int(got.get("hands") or 0), 2)


# ── 4. 「这一段 N 期」能在时序里往旧 / 往新 ────────────────────
print("[4] 「这一段 N 期」标题给往旧 / 往新两颗手：这一块自己挪，不换屏、不切支路")
ok("算了前一期后一期", "prevAt" in src_hist and "nextAt" in src_hist)
ok("两颗手合成一个属性", 'data-ltgoat="' in src_hist)
ok("往旧那港口径", "往旧一期（" in src_hist and "往新一期（" in src_hist)
ok("挪的时候重画这一块", "box.dataset.at = at2" in src_shift and "ltWireLaneHist(box)" in src_shift)

if _js.node_exe():
    got, err = _js.run_node(HIST_PARTS, """
      var H = [];
      for (var i = 1; i <= 6; i += 1) {
        H.push({ at: '2026-12-30 0' + i + ':00:00', rows: [{ lane: 'talk', cold_ms: 1000 + i * 100 }] });
      }
      // 站在中间那期：前后都有
      var mid = ltLaneHistHtml('talk', H, '2026-12-30 03:00:00');
      // 站在最早那期：只有往新
      var first = ltLaneHistHtml('talk', H, '2026-12-30 01:00:00');
      // 站在最新那期：只有往旧
      var last = ltLaneHistHtml('talk', H, '2026-12-30 06:00:00');
      out = { mid: mid, first: first, last: last };
    """)
    ok("算得出来", bool(got), err)
    if got:
        mid = str(got.get("mid") or "")
        ok("中间期：两颗手都在", "往旧一期（" in mid and "往新一期（" in mid, mid[:300])
        ok("中间期：往旧指向前一期",
           "data-ltgoat=\"2026-12-30 02:00:00\"" in mid, mid[:300])
        ok("中间期：往新指向后一期",
           "data-ltgoat=\"2026-12-30 04:00:00\"" in mid, mid[:300])
        first = str(got.get("first") or "")
        ok("最早期：没有往旧那颗手", "往旧一期（" not in first, first[:300])
        ok("最早期：有往新那颗手", "往新一期（" in first, first[:300])
        last = str(got.get("last") or "")
        ok("最新期：没有往新那颗手", "往新一期（" not in last, last[:300])
        ok("最新期：有往旧那颗手", "往旧一期（" in last, last[:300])


# ── 5. 成本格与「上一版钉住」两处口径分开 ──────────────────────
print("[5] 成本格「已固定为某一档」与「上一版钉住多少天」不是一件事：两处都写明")
ok("成本格那两句 title 换口径", src_pinnote.count("不必回来重设") == 2)
ok("成本格 title 说清与保留期无关", "与「上一版钉住多少天」无关" in src_pinnote)
ok("横幅补一句不是一件事", "不是一件事" in src_soon)
ok("横幅仍说按「最多留几份」被裁", "最多留几份" in src_soon)

if _js.node_exe():
    parts = [LS_STUB,
             _js.const_of(JS, "CV_KEY_STORE") or "var CV_KEY_STORE = 'lanes.costkey';",
             "function cvPinNameOf(o) { return (o && o.name) || '4K / 不降噪'; }",
             "function cvKeyName() { return '1080（这一档不分降噪）'; }",
             _js.func_of(JS, "cvPinNoteHtml")]
    got, err = _js.run_node(parts, """
      var h0 = cvPinNoteHtml();
      LS[CV_KEY_STORE] = JSON.stringify({ pin: true, name: '4K / 不降噪' });
      var h1 = cvPinNoteHtml();
      out = { h0: h0, h1: h1, titles: (h1.match(/title="[^"]*"/g) || []).length };
    """)
    ok("算得出来", bool(got), err)
    if got:
        eq("没固定过：什么都不写（不凭空编）", got.get("h0"), "")
        h1 = str(got.get("h1") or "")
        ok("固定过、现在摆的不是那档：说清是哪两档",
           "固定的是「4K / 不降噪」，现在按「1080（这一档不分降噪）」记" in h1, h1[:400])
        ok("那句 title 带上「不必回来重设」", "不必回来重设" in h1, h1[:400])
        ok("那句 title 划清与保留期无关", "与「上一版钉住多少天」无关" in h1, h1[:400])
        eq("只挂一个 title（没叠两句）", int(got.get("titles") or 0), 1)


# ── 6. 页签小点补淡态 ─────────────────────────────────────────
print("[6] 页签小点：近三期里「前一回也明显慢了」补一颗淡态空心点，门槛同一套")
ok("淡态写在算的口子里", "weak" in src_map)
ok("按最后两期先出实心", "hs[hs.length - 2]" in src_map and "hs[hs.length - 1]" in src_map)
ok("再往前一期出淡态", "hs[hs.length - 3]" in src_map)
ok("门槛用同一套常量", "LT_SLOW_MS" in src_map and "LT_SLOW_RT" in src_map)
ok("页签渲染认淡态", "lane-dot" in src_lane and "sp.weak" in src_lane)
ok("样式表有淡态", ".lane-dot.weak" in HTML)

if _js.node_exe():
    parts = [LS_STUB,
             _js.const_of(JS, "LT_SLOW_MS") or "var LT_SLOW_MS = 50;",
             _js.const_of(JS, "LT_SLOW_RT") or "var LT_SLOW_RT = 1.2;",
             _js.func_of(JS, "ltSlowLaneMap")]
    got, err = _js.run_node(parts, """
      // 三期：1000 → 5000（明显慢）→ 1100（回来了）
      S.ltDoc = { history: [
        { at: 'a', rows: [{ lane: 'talk', cold_ms: 1000 }] },
        { at: 'b', rows: [{ lane: 'talk', cold_ms: 5000 }] },
        { at: 'c', rows: [{ lane: 'talk', cold_ms: 1100 }] }] };
      var three = ltSlowLaneMap();
      // 两期：1000 → 5000（最近一期就慢）
      S.ltDoc = { history: [
        { at: 'a', rows: [{ lane: 'talk', cold_ms: 1000 }] },
        { at: 'b', rows: [{ lane: 'talk', cold_ms: 5000 }] }] };
      var two = ltSlowLaneMap();
      // 两期：1000 → 1030（差一点的慢）
      S.ltDoc = { history: [
        { at: 'a', rows: [{ lane: 'talk', cold_ms: 1000 }] },
        { at: 'b', rows: [{ lane: 'talk', cold_ms: 1030 }] }] };
      var tiny = ltSlowLaneMap();
      out = { three: three, two: two, tiny: tiny,
              keys3: Object.keys(three).sort(), keys2: Object.keys(two).sort(),
              keysTiny: Object.keys(tiny).sort() };
    """)
    ok("算得出来", bool(got), err)
    if got:
        three = got.get("three") or {}
        talk3 = three.get("talk") or {}
        eq("三期账：点留着（前一回慢过）", got.get("keys3"), ["talk"])
        eq("三期账：这颗是淡态", talk3.get("weak"), True)
        two = got.get("two") or {}
        talk2 = two.get("talk") or {}
        eq("两期账（最近一期慢）：点也在", got.get("keys2"), ["talk"])
        eq("两期账：这颗是实心", talk2.get("weak"), False)
        ok("实心那颗带着慢了多少", int(talk2.get("d") or 0) == 4000, talk2)
        eq("只差 30ms 的账（1030）：一个点都不给", got.get("keysTiny"), [])


# ── 7. 导出接线与旧钉子 ──────────────────────────────────────
print("[7] 导出接线与旧钉子")
tail = JS.split("window.LanesUI = {")[-1]
for nm in ("ltLanesDiffHtml", "ltLaneHistHtml", "ltDiffOnlyToggle", "ltSlowPin",
           "ltApplyDiffOnly", "ltSlowLaneMap", "cvCostKindBar", "renderLanes"):
    ok("LanesUI 导出了 %s" % nm, nm in tail)
ok("P157 的「这一段 N 期」口径仍在", "这一段 ' + rows.length" in src_hist)
ok("P157 的「这一期」那行记号仍在", 'data-ltcur="1"' in JS)
ok("P156 的排序仍在", "rank" in JS and "slow: 1" in JS)
ok("P156 的全选翻面仍在", "取消全选" in JS)
ok("P155 的「只看变慢的」仍在", "只看变慢的（" in JS)
ok("P152 的「近 5 期」仍能点", "data-ltlaneat" in JS)

print()
print("P158 单测：%d 项通过 / %d 项失败（共 %d）" % (OK[0], OK[1], OK[0] + OK[1]))
if OK[1]:
    sys.exit(1)
