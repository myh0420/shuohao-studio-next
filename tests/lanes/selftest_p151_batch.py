# -*- coding: utf-8 -*-
"""P151 单测：整份账都没那一栏时收到表头说一次 / 「近 5 期」里某一期也能点 /
两期对比出差值 / 留屏说清"什么时候留的" / 切支路回话带钟点 / 成本档对不上要说清。

跑法（在项目根）：
    set PYTHONNOUSERSITE=1
    set PYTHONPATH=<root>\\scripts;<root>\\webapp;<root>\\tests\\lanes
    python tests\\lanes\\selftest_p151_batch.py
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

# 假 DOM：只够 ltHistAtPick / ltLaneHistPick / ltCmpPick 这一层用
DOM_STUB = r"""
var KIDS = [];
function mkEl() {
  return { className: '', dataset: {}, innerHTML: '', hidden: false, textContent: '',
           removed: false,
           remove: function () { this.removed = true; },
           querySelectorAll: function () { return []; } };
}
var document = { createElement: function () { return mkEl(); } };
function mkRow() {
  var row = mkEl();
  row.parentNode = { insertBefore: function (b, ref) { KIDS.push(b); row.nextElementSibling = b;
                                                          b.parentNode = row.parentNode; return b; } };
  return row;
}
"""

HIST = """
var HIST = [
  { at: '2026-12-30 01:38:54', src: 'boot', jobs: 452,
    rows: [ { lane: 'talk', cold_ms: 10080 }, { lane: 'codev', cold_ms: 8 } ] },
  { at: '2026-12-30 01:40:46', rows: [ { lane: 'talk', cold_ms: 1130 }, { lane: 'codev', cold_ms: 9 } ] },
  { at: '2026-12-30 01:41:46', rows: [ { lane: 'talk', cold_ms: 943 } ] },
  { at: '2026-12-30 01:43:56', rows: [ { lane: 'talk', cold_ms: 795 } ] },
  { at: '2026-12-30 01:45:18', rows: [ { lane: 'talk', cold_ms: 944 } ] }
];
var LT_LANES = ['talk', 'codev'];
"""


# ── 1. 整份账都没那一栏：收到表头说一次，期里不再念 ──────────────
print("[1] 表头说一次就够：期里不再逐期念「这一期只记了冷读」")
if _js.node_exe():
    parts = [LS_STUB] + [_js.func_of(JS, n) for n in
                         ("ltHasKey", "ltRowGapWhy", "ltGapHeadTxt", "ltRowGapTxt")]
    got, err = _js.run_node(parts, """
      var histNever = [
        { at: 'a', rows: [{ lane: 'talk', cold_ms: 1003 }, { lane: 'codev', cold_ms: 152 }] },
        { at: 'b', rows: [{ lane: 'talk', cold_ms: 645 }, { lane: 'codev', cold_ms: 65 }] } ];
      var histMixed = [
        { at: 'a', rows: [{ lane: 'talk', cold_ms: 1003 }] },
        { at: 'b', rows: [{ lane: 'talk', cold_ms: 645, hot_ms: 72, jobs: 226 }] },
        { at: 'c', rows: [{ lane: 'talk', cold_ms: 500, hot_ms: 60, jobs: 226 }] } ];
      // 整份账只缺条数、热耗时是有的
      var histNoJobs = [
        { at: 'a', rows: [{ lane: 'talk', cold_ms: 1000, hot_ms: 70 }] },
        { at: 'b', rows: [{ lane: 'talk', cold_ms: 900, hot_ms: 65 }] } ];
      // 整份账两栏都全
      var histFull = [
        { at: 'a', rows: [{ lane: 'talk', cold_ms: 1000, hot_ms: 70, jobs: 226 }] } ];
      out = {
        headNever: ltGapHeadTxt(histNever),
        gapNever: ltRowGapTxt(histNever[0], histNever),
        headNoJobs: ltGapHeadTxt(histNoJobs),
        headFull: ltGapHeadTxt(histFull),
        gapMixed: ltRowGapTxt(histMixed[0], histMixed),
        gapMixedNoHist: ltRowGapTxt(histMixed[0])
      };
    """)
    ok("算得出来", bool(got), err)
    if got:
        h1 = str(got.get("headNever") or "")
        ok("两栏都没记：表头一次说清是哪两栏", "「热耗时」和「这一路当期多少条」两栏都还没开始记" in h1, h1)
        ok("表头点明「不是零，是没有这一栏」——这是这一批的正题",
           "不是零，是没有这一栏" in h1, h1)
        ok("表头答应「点某一期摊开时不再每期重复这句」",
           "不再每期重复这句" in h1, h1)
        eq("整份账都没这一栏：期里一个字都不再念", got.get("gapNever"), "")
        ok("只缺条数时表头只提条数那一栏",
           "这一路当期多少条" in str(got.get("headNoJobs") or "")
           and "热耗时" not in str(got.get("headNoJobs") or ""), got.get("headNoJobs"))
        eq("两栏都全：表头不出现", got.get("headFull"), "")
        ok("这一期缺而别期有：期里照旧念长的并给判据",
           "这一期的账里还没有「热耗时」这一列" in str(got.get("gapMixed") or "")
           and "判据：" in str(got.get("gapMixed") or ""), got.get("gapMixed"))
        ok("不带历史（老签名）仍说得出话", "这一期的账里还没有" in str(got.get("gapMixedNoHist") or ""),
           got.get("gapMixedNoHist"))
else:
    print("  跳过：这台 node 不在 PATH 上")


# ── 2. 「近 5 期」里某一期也能点 ────────────────────────────────
print("[2] 「近 5 期」里点某一行：就地摊开那一期各支路原始读数，不换屏")
if _js.node_exe():
    parts = [LS_STUB, DOM_STUB, HIST,
             # P155：支路名走中文名、逐支路差那颗「只看变慢的」也要装上
             (_js.const_of(JS, "LANE_TITLE") or ""), (_js.func_of(JS, "laneName") or ""),
             (_js.func_of(JS, "ltDiffOnlyToggle") or "")] + [_js.func_of(JS, n) for n in
                                         ("ltHasKey", "ltRowGapWhy", "ltGapHeadTxt", "ltRowGapTxt",
                                          "ltRowDetailHtml", "ltHistAtPick", "ltDiffOnlyOn", "ltApplyDiffOnly",
                                          # P154 起摊开某一期会再铺一段「与这一期逐支路差」
                                          "ltLanesDiffHtml")]
    got, err = _js.run_node(parts, """
      S.ltDoc = { history: HIST };
      var row = mkRow();
      var a1 = ltHistAtPick('2026-12-30 01:40:46', row);
      var box1 = KIDS[KIDS.length - 1];
      var st1 = { r: a1, n: KIDS.length, cls: box1 && box1.className,
                  at: box1 && box1.dataset.at, hidden: box1 && box1.hidden,
                  hasCold: !!box1 && String(box1.innerHTML).indexOf('冷') >= 0,
                  hasTitle: !!box1 && String(box1.innerHTML).indexOf('这一期（12-30 01:40:46') >= 0 };
      // 再点同一行：收起
      var a2 = ltHistAtPick('2026-12-30 01:40:46', row);
      var st2 = { r: a2, n: KIDS.length, removed: box1 && box1.removed };
      // 点账里没有的一期：不插块，回一句
      var a3 = ltHistAtPick('2026-09-09 09:09:09', row);
      out = { st1: st1, st2: st2, st3: { r: a3, n: KIDS.length, note: NOTE.text } };
    """)
    ok("算得出来", bool(got), err)
    if got:
        s1 = got.get("st1") or {}
        eq("点某一行：返回那一期", s1.get("r"), "2026-12-30 01:40:46")
        eq("点某一行：插一块（不是换屏重画）", s1.get("n"), 1)
        eq("块的名字是自己的（lt-hist-at）", s1.get("cls"), "lt-hist-at")
        eq("块上记着是哪一期", s1.get("at"), "2026-12-30 01:40:46")
        eq("块是露出来的", s1.get("hidden"), False)
        ok("块里是那一期各支路原始读数（冷/热、条数）", s1.get("hasCold") is True, s1)
        ok("块头写明是这一期（12-30 01:40:46）", s1.get("hasTitle") is True, s1)
        s2 = got.get("st2") or {}
        eq("再点同一行：收起（返回空）", s2.get("r"), "")
        ok("再点同一行：旧块被移除", s2.get("removed") is True, s2)
        s3 = got.get("st3") or {}
        eq("点账里没有的一期：不插块", s3.get("n"), 1)
        ok("点账里没有的一期：回话说找不到（不假装点着）",
           "找不到了" in str(s3.get("note") or "") and "摊不开" in str(s3.get("note") or ""), s3.get("note"))
else:
    print("  跳过：这台 node 不在 PATH 上")


# ── 3. 两期对比 ────────────────────────────────────────────────
print("[3] 选两期对比：差值、倍数、谁先谁后都算出来")
if _js.node_exe():
    parts = [LS_STUB, DOM_STUB, HIST, "var ltCmpAt = [];",
             _js.const_of(JS, "LT_CMP_MAX") or "var LT_CMP_MAX = 4;",
             (_js.const_of(JS, "LANE_TITLE") or ""), (_js.func_of(JS, "laneName") or ""),
             (_js.func_of(JS, "ltColdOf") or "")] + [
        _js.func_of(JS, n) for n in
        ("ltHasKey", "ltLaneHistTxt", "ltLaneHistRows", "ltCmpPinsHtml", "ltCmpTxt", "ltVsCurTxt",
         "ltNormMs", "ltVsNormTxt", "ltNormN", "ltLaneHistHtml", "ltWireLaneHist", "ltCmpSel", "ltCmpPick",
         # P154 起块尾要算「全账最慢那期」，抽进来免得旧桩缺函数
         "ltCmpSlowest")]
    got, err = _js.run_node(parts, """
      var t1 = ltCmpTxt('talk', HIST, '2026-12-30 01:38:54', '2026-12-30 01:45:18');
      var t2 = ltCmpTxt('talk', HIST, '2026-12-30 01:45:18', '2026-12-30 01:38:54');
      var t3 = ltCmpTxt('talk', HIST, '2026-12-30 01:45:18', '2026-12-30 01:45:18');
      var t4 = ltCmpTxt('talk', HIST, '2026-12-30 01:45:18', '2026-12-30 09:99:99');
      var t5 = ltCmpTxt('drama', HIST, '2026-12-30 01:38:54', '2026-12-30 01:45:18');
      // 选中两期：第三期进来把最早选的那期挤掉
      var box = mkEl();
      box.dataset.lane = 'talk';
      box.dataset.at = '2026-12-30 01:38:54';
      S.ltDoc = { history: HIST };
      var p1 = ltCmpPick('2026-12-30 01:45:18', box);
      var p2 = ltCmpPick('2026-12-30 01:38:54', box);
      var p3 = ltCmpPick('2026-12-30 01:41:46', box);
      var p4 = ltCmpPick('2026-12-30 01:41:46', box);
      out = { t1: t1, t2: t2, t3: t3, t4: t4, t5: t5,
              p1: p1, p2: p2, p3: p3, p4: p4,
              boxHasCmp: box.innerHTML.indexOf('两期对比') >= 0,
              pins: box.innerHTML.indexOf('已选') >= 0 };
    """)
    ok("算得出来", bool(got), err)
    if got:
        t1 = str(got.get("t1") or "")
        ok("两期对比说清谁早谁晚（早的写前头）", t1.startswith("两期对比：12-30 01:38:54"), t1)
        ok("差值写成「快了 9.14 秒」", "快了 9.14 秒" in t1, t1)
        ok("倍数给出来（10.08 秒 → 944ms 是 10.7 倍）", "10.7 倍" in t1, t1)
        eq("两期传反了结果一样（不靠入参顺序）", got.get("t2"), got.get("t1"))
        ok("同一期对同一期：说「一样」不给倍数",
           "一样" in str(got.get("t3") or "") and "倍" not in str(got.get("t3") or ""), got.get("t3"))
        eq("有一期在账里没有：不出这一行", got.get("t4"), "")
        eq("这一路在那一期没有读数：不出这一行", got.get("t5"), "")
        eq("选第一期：只记一个", got.get("p1"), ["2026-12-30 01:45:18"])
        eq("选第二期：两个都记着", got.get("p2"), ["2026-12-30 01:45:18", "2026-12-30 01:38:54"])
        # P152：对比上限从 2 期放到 4 期（三期才看得出走势），所以第三期不再挤掉谁
        eq("选第三期：三期都留着（P152 起上限是 4 期）", got.get("p3"),
           ["2026-12-30 01:45:18", "2026-12-30 01:38:54", "2026-12-30 01:41:46"])
        eq("再点已选那期：取消掉", got.get("p4"),
           ["2026-12-30 01:45:18", "2026-12-30 01:38:54"])
        ok("选满两期后块里真的出现差值行（重画时算进去）", got.get("boxHasCmp") is True, "")
        ok("选中的那颗钉改成「已选」", got.get("pins") is True, "")
else:
    print("  跳过：这台 node 不在 PATH 上")


# ── 4. 留屏说清什么时候留的 ────────────────────────────────────
print("[4] 留屏带上「什么时候留的」：隔天打开能看出这句话有多旧")
if _js.node_exe():
    parts = [LS_STUB, _js.const_of(JS, "ltPad2"), _js.const_of(JS, "NOTE_KEEP_KEY"),
             "var noteKeepHard = null;"] + [
        _js.func_of(JS, n) for n in
        ("ltNowStr", "ltKeepWhen", "noteKeepSave", "noteKeepClear", "bootNoteKeep")]
    got, err = _js.run_node(parts, """
      var now = ltNowStr();
      var fmtOk = /^\\d{4}-\\d{2}-\\d{2} \\d{2}:\\d{2}:\\d{2}$/.test(now);
      var today = ltKeepWhen(now);
      // 昨天的同一时刻
      var d = new Date(); d.setDate(d.getDate() - 1);
      var y = d.getFullYear() + '-' + ('0' + (d.getMonth() + 1)).slice(-2) + '-'
        + ('0' + d.getDate()).slice(-2) + ' 18:20:00';
      var whenY = ltKeepWhen(y);
      var whenOld = ltKeepWhen('2026-12-01 09:05:00');
      var whenBad = ltKeepWhen('不是时间');
      var whenEmpty = ltKeepWhen('');
      var saved = noteKeepSave({ text: '已重对：扫了 190 个目录 / 5ms', kind: 'ok', at: now });
      var booted = bootNoteKeep();
      var bootText = NOTE.text;
      var hands = NOTE.hands;
      out = { now: now, fmtOk: fmtOk, today: today, whenY: whenY, whenOld: whenOld,
              whenBad: whenBad, whenEmpty: whenEmpty,
              savedAt: (saved || {}).at || null, booted: booted, bootText: bootText,
              hands: hands };
    """)
    ok("算得出来", bool(got), err)
    if got:
        ok("现在时刻写成 年-月-日 时:分:秒", got.get("fmtOk") is True, got.get("now"))
        ok("今天留的：说成「今天 HH:MM」", str(got.get("today") or "").startswith("今天 "), got.get("today"))
        ok("昨天留的：说成「昨天 18:20」", str(got.get("whenY") or "").startswith("昨天 18:20"),
           got.get("whenY"))
        ok("更早的：退回「月-日 时:分」", str(got.get("whenOld") or "").startswith("12-01 09:05"),
           got.get("whenOld"))
        eq("不是时间：不出这句（别乱猜）", got.get("whenBad"), "")
        eq("空：不出这句", got.get("whenEmpty"), "")
        ok("存进去的那一份带着时刻", bool(got.get("savedAt")), got.get("savedAt"))
        eq("刷新接回来：正文不变", got.get("booted"), "已重对：扫了 190 个目录 / 5ms")
        ok("接回来的那句话里带着「什么时候留的」",
           "留的，刷新回来也还在" in str(got.get("bootText") or ""), got.get("bootText"))
        ok("接回来仍只挂一颗「不用留了」", got.get("hands") == ["不用留了"], got.get("hands"))
else:
    print("  跳过：这台 node 不在 PATH 上")


# ── 5. 切支路回话带钟点 ────────────────────────────────────────
print("[5] 切支路回话补一个钟点：连切两三次时能对上哪一次")
src_sw = _js.func_of(JS, "switchLane") or ""
ok("回话尾巴带上切过来的钟点", "ltClockTxt()" in src_sw and " 切的）" in src_sw, src_sw[:120])
ok("钟点只有时分（不带秒，免得像日志）", "ltPad2(d.getHours()) + ':' + ltPad2(d.getMinutes())"
   in (_js.func_of(JS, "ltClockTxt") or ""))
if _js.node_exe():
    parts = [LS_STUB, _js.const_of(JS, "ltPad2"), _js.func_of(JS, "ltClockTxt")]
    got, err = _js.run_node(parts, "out = { t: ltClockTxt() };")
    ok("钟点算得出来", bool(got), err)
    if got:
        ok("钟点形状是 时:分", len(str(got.get("t") or "")) == 5 and ":" in str(got.get("t")),
           got.get("t"))
ok("写进存储的那一档切支路时也说出什么时候留的",
   "ltKeepWhen(noteKeepHard.at)" in src_sw)


# ── 6. 成本档对不上要说清 ──────────────────────────────────────
print("[6] 「去账里看这一档」：摊开的不是那一档时得说清，别让人对着别人的账看")
src_ago = _js.func_of(JS, "cvAgoJump") or ""
ok("先读当前这一档是哪一档", "const curKey = (typeof cvCostKey === 'function')" in src_ago)
ok("再比一下是不是同这一档", "const same = !curKey || curKey === String(got.key);" in src_ago)
ok("同档：仍说「摊开了；这条账在 X 那一档」", "成本那一格摊开了；这条账在「" in src_ago)
ok("不同档：说清摊开的是哪一档、这条又在哪一档",
   "可这一格摊开的是「" in src_ago and "两边对不上" in src_ago)
ok("不同档：补一句账没丢", "账没丢" in src_ago)
ok("不同档走提醒色（warn），不冒充成功", "'warn'" in src_ago)


# ── 7. 导出与接线没被带坏 ──────────────────────────────────────
print("[7] 导出块补齐；P148~P150 的钉子仍在")
tail = JS.split("window.LanesUI = {")[-1]
for nm in ("ltGapHeadTxt", "ltHistAtPick", "ltWireLaneHist", "ltCmpTxt", "ltCmpPick",
           "ltCmpSel", "ltKeepWhen", "ltNowStr", "ltClockTxt"):
    ok("LanesUI 导出了 %s" % nm, ("%s" % nm) in tail, "")
ok("导出块写明这一批是新加的", "P151：整份账都没那一栏时收到表头说一次" in JS)
ok("表头那一行真挂到了折叠表上（不是只写了函数）", "const gapHead = ltGapHeadTxt(hist);" in JS)
ok("表头那行用的是提醒色", "color:var(--warn);font-size:12px;line-height:1.55" in JS)
ok("「近 5 期」那块的每一行带了自己的属性名", "data-ltlaneat=" in JS)
ok("「近 5 期」那块重画时把三颗钉子一起重绑", "ltWireLaneHist(box);" in JS)
ok("P150 的「近 5 期」钉子仍在（没被这一批顶掉）", "data-ltlanehist=" in JS)
ok("P149 的支路名钉子仍在", "data-ltsetlane=" in JS)
ok("换一个支路重开对比（拿别路的期号比是假比）", "ltCmpAt = [];" in JS)

print("")
print("%d 项通过 / %d 项失败" % (OK[0], OK[1]))
sys.exit(1 if OK[1] else 0)
