# -*- coding: utf-8 -*-
"""P152 单测：表头那颗「去最新那一期看」/ 行内直接标出与这一期的差 /
对比到三四期看走势 / 留屏细到「几天前」/ 成本档一键切过去 / 切支路说清待了多久。

跑法（在项目根）：
    set PYTHONNOUSERSITE=1
    set PYTHONPATH=<root>\\scripts;<root>\\webapp;<root>\\tests\\lanes
    python tests\\lanes\\selftest_p152_batch.py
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

DOM_STUB = r"""
var KIDS = [];
function mkEl() {
  return { className: '', dataset: {}, innerHTML: '', hidden: false, textContent: '',
           removed: false,
           remove: function () { this.removed = true; },
           querySelectorAll: function () { return []; } };
}
var document = { createElement: function () { return mkEl(); } };
"""

# 三期/四期对比用的真账形状（2026-12-30 那三段就是本机真数）
HIST = """
var HIST = [
  { at: '2026-12-30 01:38:54', src: 'boot', jobs: 452,
    rows: [ { lane: 'talk', cold_ms: 10080 }, { lane: 'codev', cold_ms: 8 } ] },
  { at: '2026-12-30 01:40:46', rows: [ { lane: 'talk', cold_ms: 1130 } ] },
  { at: '2026-12-30 01:41:46', rows: [ { lane: 'talk', cold_ms: 943 } ] },
  { at: '2026-12-30 01:43:56', rows: [ { lane: 'talk', cold_ms: 795 } ] },
  { at: '2026-12-30 01:45:18', rows: [ { lane: 'talk', cold_ms: 944 } ] }
];
var LT_LANES = ['talk', 'codev'];
"""


# ── 1. 表头那颗「去最新那一期看」 ──────────────────────────────
print("[1] 表头那句后面有一颗手：点了就地摊开最新那一期")
src_fold = _js.func_of(JS, "ltFoldHtml") or ""
ok("表头那句后面挂了这颗手", "data-ltgapnewest=" in src_fold)
ok("手上有句话写明点了做什么", "去最新那一期看" in src_fold)
ok("这颗手只在那句（缺栏说明）出现时才挂", "gapHead ?" in src_fold or "(gapHead ?" in src_fold)
src_wire = _js.func_of(JS, "ltWireRows") or ""
ok("渲染完就绑上（不绑就是看着能点、点了没反应）",
   "[data-ltgapnewest]" in src_wire and "ltGapNewestPick(a)" in src_wire)
src_new = _js.func_of(JS, "ltGapNewestPick") or ""
ok("取的是账里最新那一期（末位，不是首位）",
   "hist[hist.length - 1]" in src_new, src_new[:120])
ok("找不到那期就说找不到，不假装点着", "摊不开" in src_new)
ok("摊开之后回一句说清热与条数就在这一份里", "热耗与条数就记在这一份整行读数里" in src_new)


# ── 2. 行内直接标出与"这一期"的差 ──────────────────────────────
print("[2] 「近 5 期」每一行末尾直接与这一期比：快/慢多少、几倍")
if _js.node_exe():
    parts = [_js.func_of(JS, "ltVsCurTxt")]
    got, err = _js.run_node(parts, """
      var cur = { cold_ms: 17520 };
      out = {
        slower: ltVsCurTxt({ cold_ms: 725 }, cur),
        faster: ltVsCurTxt({ cold_ms: 26000 }, cur),
        near: ltVsCurTxt({ cold_ms: 16290 }, cur),
        same: ltVsCurTxt({ cold_ms: 17520 }, cur),
        noCold: ltVsCurTxt({}, cur),
        noCur: ltVsCurTxt({ cold_ms: 725 }, null),
        tiny: ltVsCurTxt({ cold_ms: 17500 }, cur)
      };
    """)
    ok("算得出来", bool(got), err)
    if got:
        s = str(got.get("slower") or "")
        ok("比这一期快：说「快 16.80 秒」", "比这一期快 16.80 秒" in s, s)
        ok("差得离谱才给倍数（24.2 倍）", "24.2 倍" in s, s)
        f = str(got.get("faster") or "")
        ok("比这一期慢：说「慢 8.48 秒」", "比这一期慢 8.48 秒" in f, f)
        n = str(got.get("near") or "")
        ok("1.2 倍以内不给倍数（只有差多少）", "倍" not in n and "比这一期快" in n, n)
        eq("同一期：说「和这一期一样」", got.get("same"), "· 和这一期一样")
        eq("这一行没读数：不出这句", got.get("noCold"), "")
        eq("没有这一期可比：不出这句", got.get("noCur"), "")
        ok("差得小（20ms）也照实说，不硬凑成「一样」",
           "比这一期快 20ms" in str(got.get("tiny") or ""), got.get("tiny"))
src_hist = _js.func_of(JS, "ltLaneHistHtml") or ""
ok("每一行都算（这一期自己那一行不算）", "isCur ? '' : ltVsCurTxt(r.one, curOne)" in src_hist)
ok("这一期那一行的读数取出来了（不然只能跟空气比）", "const curOne = (function () {" in src_hist)
ok("差值用弱色，不抢主读数", "color:var(--fg4)\">' + esc(vs)" in src_hist)
src_rows = _js.func_of(JS, "ltLaneHistRows") or ""
ok("行里把原始读数一起带出去（one 字段）", "one: r.one" in src_rows)


# ── 3. 对比到三四期看走势 ──────────────────────────────────────
print("[3] 对比不只两期：三期看得出「是不是一路在涨」")
if _js.node_exe():
    parts = [LS_STUB, DOM_STUB, HIST, "var ltCmpAt = [];", _js.const_of(JS, "LT_CMP_MAX") or "var LT_CMP_MAX = 4;",
             # P155：块标题与手上都走中文名、手要读这一期的冷读
             (_js.const_of(JS, "LANE_TITLE") or ""), (_js.func_of(JS, "laneName") or ""),
             (_js.func_of(JS, "ltColdOf") or "")] + [
        _js.func_of(JS, n) for n in
        ("ltHasKey", "ltLaneHistTxt", "ltLaneHistRows", "ltCmpPinsHtml", "ltCmpTxt", "ltVsCurTxt",
         "ltNormMs", "ltVsNormTxt", "ltNormN", "ltLaneHistHtml", "ltWireLaneHist", "ltCmpSel", "ltCmpPick",
         # P154 起块尾要多算一句「最慢是这期」，两期对比本身的口径不变
         "ltCmpSlowest")]
    got, err = _js.run_node(parts, """
      var t2 = ltCmpTxt('talk', HIST, '2026-12-30 01:38:54', '2026-12-30 01:45:18');
      // 一路在涨：真账里 talk 没有连续递增的三期，这里按同一路的读数形状造三段递增
      var UP = [
        { at: '2026-12-30 07:00:00', rows: [{ lane: 'talk', cold_ms: 795 }] },
        { at: '2026-12-30 07:10:00', rows: [{ lane: 'talk', cold_ms: 1130 }] },
        { at: '2026-12-30 07:20:00', rows: [{ lane: 'talk', cold_ms: 3000 }] }
      ];
      var up = ltCmpTxt('talk', UP, '2026-12-30 07:20:00', '2026-12-30 07:00:00', '2026-12-30 07:10:00');
      // 有涨有落：943 → 795 → 944（先落后涨）
      var mix = ltCmpTxt('talk', HIST, '2026-12-30 01:41:46', '2026-12-30 01:43:56', '2026-12-30 01:45:18');
      // 四期
      var four = ltCmpTxt('talk', HIST, '2026-12-30 01:38:54', '2026-12-30 01:40:46',
                          '2026-12-30 01:41:46', '2026-12-30 01:43:56');
      // 只给一期：什么都不说
      var one = ltCmpTxt('talk', HIST, '2026-12-30 01:38:54');
      var box = mkEl();
      box.dataset.lane = 'talk';
      box.dataset.at = '2026-12-30 01:38:54';
      S.ltDoc = { history: HIST };
      var s1 = ltCmpPick('2026-12-30 01:40:46', box);
      var s2 = ltCmpPick('2026-12-30 01:41:46', box);
      var s3 = ltCmpPick('2026-12-30 01:43:56', box);
      var s4 = ltCmpPick('2026-12-30 01:45:18', box);
      var s5 = ltCmpPick('2026-12-30 01:38:54', box);
      out = { t2: t2, up: up, mix: mix, four: four, one: one,
              s1: s1, s2: s2, s3: s3, s4: s4, s5: s5, max: LT_CMP_MAX,
              boxHasTrend: box.innerHTML.indexOf('期对比') >= 0 };
    """)
    ok("算得出来", bool(got), err)
    if got:
        eq("两期仍是那句老话（人已认熟，不改）",
           str(got.get("t2") or "").startswith("两期对比："), True)
        four = str(got.get("four") or "")
        ok("四期写成「4 期对比：A → B → C → D」", four.startswith("4 期对比："), four[:40])
        ok("四期把每一期都列出来（三期以上不能只给首尾）", four.count(" 冷 ") == 4, four)
        up = str(got.get("up") or "")
        ok("一路在涨：说「中间每一段都在涨」", "中间每一段都在涨" in up, up)
        mix = str(got.get("mix") or "")
        ok("有涨有落：说清几段涨几段落（不然只给首尾会被骗）",
           "中间有涨有落" in mix and "段涨" in mix and "段落" in mix, mix)
        eq("只给一期：什么都不说", got.get("one"), "")
        eq("最多 4 期", got.get("max"), 4)
        eq("选到第三期：三期都留着（不再挤掉）", got.get("s3"),
           ["2026-12-30 01:40:46", "2026-12-30 01:41:46", "2026-12-30 01:43:56"])
        eq("选到第四期：四期都留着", got.get("s4"),
           ["2026-12-30 01:40:46", "2026-12-30 01:41:46", "2026-12-30 01:43:56", "2026-12-30 01:45:18"])
        eq("第五期进来：挤掉最早选的那期", got.get("s5"),
           ["2026-12-30 01:41:46", "2026-12-30 01:43:56", "2026-12-30 01:45:18", "2026-12-30 01:38:54"])
        ok("块尾真的出现走势那一行", got.get("boxHasTrend") is True, "")
src_cmp = _js.func_of(JS, "ltCmpTxt") or ""
ok("四期参数接得住（a1..a4）", "function ltCmpTxt(lane, hist, a1, a2, a3, a4)" in src_cmp)
ok("期数写在前头（几期对比）", "seq.length + ' 期对比：'" in src_cmp)
src_pick = _js.func_of(JS, "ltCmpPick") or ""
ok("上限用常量，不写死 2", "LT_CMP_MAX" in src_pick and "> 2" not in src_pick)


# ── 4. 留屏细到「几天前」 ──────────────────────────────────────
print("[4] 留屏时间再细一档：三天以内说「N 天前」，再久才退回日期")
if _js.node_exe():
    parts = [_js.const_of(JS, "ltPad2") or "var ltPad2 = function (n) { return ('0' + Number(n)).slice(-2); };",
             _js.func_of(JS, "ltKeepWhen")]
    got, err = _js.run_node(parts, """
      var pad = ltPad2;
      var mk = function (days) {
        var d = new Date(Date.now() - days * 86400000);
        return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate())
          + ' 18:20:00';
      };
      out = { d2: ltKeepWhen(mk(2)), d3: ltKeepWhen(mk(3)), d9: ltKeepWhen(mk(9)),
              today: ltKeepWhen(mk(0)), bad: ltKeepWhen('不是时间') };
    """)
    ok("算得出来", bool(got), err)
    if got:
        ok("两天前：说「2 天前 18:20」", str(got.get("d2") or "").startswith("2 天前 18:20"),
           got.get("d2"))
        ok("三天前仍在「N 天前」这一档", str(got.get("d3") or "").startswith("3 天前"),
           got.get("d3"))
        # P154：这一档从 4–7 天扩到 4–14 天（「上周」之外还有「上上周」），口径有意变更
        ok("九天前：不再退回「月-日 时:分」，改说「上周X / 上上周X」",
           "周" in str(got.get("d9") or "") and "天前" not in str(got.get("d9") or ""), got.get("d9"))
        ok("今天仍是「今天 HH:MM」", str(got.get("today") or "").startswith("今天 "), got.get("today"))
        eq("不是时间：仍不出这句", got.get("bad"), "")


# ── 5. 成本档一键切过去 ────────────────────────────────────────
print("[5] 成本档对不上时给一颗手：点了就把画幅与降噪摆成那一档")
src_ago = _js.func_of(JS, "cvAgoJump") or ""
ok("对不上那句后面挂了一颗手", "label: '切到「' + got.key + '」那一档" in src_ago)
ok("手挂在提醒那一路（不是同档成功那一路）", src_ago.index("可这一格摊开的是") < src_ago.index("切到「' + got.key"))
if _js.node_exe():
    parts = [LS_STUB,
             _js.const_of(JS, "ltPad2") or "var ltPad2 = function (n) { return ('0' + Number(n)).slice(-2); };",
             "var APPLIED = {}; var cvAgoOn = false;",
             "function $(id) { APPLIED[id] = APPLIED[id] || { value: '', fires: 0,"
             " dispatchEvent: function () { this.fires += 1; } }; return APPLIED[id]; }",
             "function cvAgoMount() { APPLIED.mounted = true; }",
             "var lsStore = {}; var localStorage = { getItem: function (k) { return (k in lsStore) ? lsStore[k] : null; },"
             " setItem: function (k, v) { lsStore[k] = String(v); }, removeItem: function (k) { delete lsStore[k]; } };",
             _js.const_of(JS, "CV_KEY_STORE") or "var CV_KEY_STORE = 'lanes.costkey';",
             _js.func_of(JS, "cvKeySaveNow") or "function cvKeySaveNow() {}",
             _js.func_of(JS, "cvApplyKey")]
    got, err = _js.run_node(parts, """
      var r1 = cvApplyKey('4K|off|full');
      var st4 = { r: r1, scale: $('codevScale').value, dn: $('codevDenoise').value,
                  fires: $('codevScale').fires + $('codevDenoise').fires,
                  note: NOTE.text, mounted: !!APPLIED.mounted };
      var r2 = cvApplyKey('1080|na|full', true);
      var st1080 = { r: r2, scale: $('codevScale').value, dn: $('codevDenoise').value,
                     note: NOTE.text };
      out = { st4: st4, st1080: st1080 };
    """)
    ok("算得出来", bool(got), err)
    if got:
        s4 = got.get("st4") or {}
        eq("4K|off 那一档：画幅摆成 4K", s4.get("scale"), "2")
        eq("4K|off 那一档：降噪摆成关", s4.get("dn"), "off")
        ok("两个下拉都派了 change（不派就不重算）", s4.get("fires") == 2, s4.get("fires"))
        ok("回话点明切成哪一档", "切到「4K|off|full」了" in str(s4.get("note") or ""), s4.get("note"))
        ok("回话把画幅与降噪都说明白",
           "画幅改成「4K」" in str(s4.get("note") or "") and "不降噪" in str(s4.get("note") or ""),
           s4.get("note"))
        ok("切完把这一档的账摊开", s4.get("mounted") is True, "")
        s1080 = got.get("st1080") or {}
        eq("1080|na 那一档：画幅摆回 1080 系", s1080.get("scale"), "1")
        eq("1080|na 那一档：降噪在下拉里只能是 light（那一档本来不生效）",
           s1080.get("dn"), "light")
src_apply = _js.func_of(JS, "cvApplyKey") or ""
ok("切完要重拉这一格的账（不拉就还是旧档那几条，看着像切失败）",
   "loadCodevCost()" in src_apply)
ok("档名拆成画幅与降噪两段（4K|off|full 这种）", "String(key || '').split('|')" in src_apply)


# ── 6. 切支路说清在上一屏待了多久 ──────────────────────────────
print("[6] 切支路回话补一句「在那儿待了多久」：光有钟点说不出隔了多久")
if _js.node_exe():
    parts = [_js.func_of(JS, "ltDwellTxt")]
    got, err = _js.run_node(parts, """
      out = { s20: ltDwellTxt(20000), m1: ltDwellTxt(60000), m12: ltDwellTxt(12 * 60000),
              h1: ltDwellTxt(3600000), hm: ltDwellTxt(110 * 60000),
              day: ltDwellTxt(26 * 3600000), zero: ltDwellTxt(0), bad: ltDwellTxt('x') };
    """)
    ok("算得出来", bool(got), err)
    if got:
        eq("不到一分钟：说「不到 1 分钟」（不报 20 秒，省得读成人刚点错）",
           got.get("s20"), "不到 1 分钟")
        eq("一分钟：说「1 分钟」", got.get("m1"), "1 分钟")
        eq("十二分钟", got.get("m12"), "12 分钟")
        eq("整一小时：不带零分", got.get("h1"), "1 小时")
        eq("一小时五十分", got.get("hm"), "1 小时 50 分")
        eq("超过一天：不再说「1 天 2 小时」（跨天改说开屏时刻，P154 特意变更）",
           got.get("day"), "")
        eq("没有上一次（0）：不出这句", got.get("zero"), "")
        eq("不是数：不出这句", got.get("bad"), "")
src_sw = _js.func_of(JS, "switchLane") or ""
ok("切支路回话里带上它", "在那儿待了 " in src_sw and "dwellRaw" in src_sw)
ok("回话里先待了多久、再钟点", src_sw.index("在那儿待了 ") < src_sw.index(" 切的）"))
ok("新的这一屏从此刻开始计时", "ltLaneSinceMs = Date.now();" in src_sw)
# P153：初值由 0 改成进页面的时刻（初值 0 会让"进页面后第一次切支路"说出 20817 天）
ok("计时变量是模块级的（不能每次重画都归零）",
   ("let ltLaneSinceMs = Date.now();" in JS) or ("let ltLaneSinceMs = 0;" in JS))


# ── 7. 导出与接线没被带坏 ──────────────────────────────────────
print("[7] 导出块补齐；前几批的钉子仍在")
tail = JS.split("window.LanesUI = {")[-1]
for nm in ("ltGapNewestPick", "ltVsCurTxt", "ltDwellTxt", "cvApplyKey", "LT_CMP_MAX"):
    ok("LanesUI 导出了 %s" % nm, ("%s" % nm) in tail, "")
ok("导出块写明这一批是新加的", "P152：" in JS)
ok("P151 的表头函数仍在", "function ltGapHeadTxt(hist)" in JS)
ok("P151 的行可点仍在", "function ltHistAtPick(at, rowEl)" in JS)
ok("P151 的留屏时刻仍在", "function ltKeepWhen(iso)" in JS)
ok("P151 的钟点仍在", "function ltClockTxt()" in JS)
ok("P150 的「近 5 期」钉子仍在", "data-ltlanehist=" in JS)
ok("P149 的支路名钉子仍在", "data-ltsetlane=" in JS)
ok("换支路仍会清掉对比（拿别路的期号比是假比）", "ltCmpAt = [];" in JS)
ok("块尾说明跟着改口径（两期出差值、三四期看走势）",
   "选两期出差值，选到三四期就看走势" in JS)

print("")
print("%d 项通过 / %d 项失败" % (OK[0], OK[1]))
sys.exit(1 if OK[1] else 0)
