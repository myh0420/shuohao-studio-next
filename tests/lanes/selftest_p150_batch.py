# -*- coding: utf-8 -*-
"""P150 单测：缺记说明的两档（整份账本来就没有 / 这一期缺而别期有 + 判据）/
这一路近 5 期（取这一期及其前四期，不足从后补）/ 留屏第三档写本地存储 /
落空第二个出口「去账里看这一档」/ 画幅小标点上撤掉都给回执 / 切支路补来处。

跑法（在项目根）：
    set PYTHONNOUSERSITE=1
    set PYTHONPATH=<root>\\scripts;<root>\\webapp;<root>\\tests\\lanes
    python tests\\lanes\\selftest_p150_batch.py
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
"""


# ── 1. 缺记说明的两档 + 判据 ───────────────────────────────────
print("[1] 缺记说明：整份账本来就没这一栏，和这一期缺而别期有，是两句话")
if _js.node_exe():
    parts = [LS_STUB] + [_js.func_of(JS, n) for n in
                         ("ltHasKey", "ltRowGapWhy", "ltGapHeadTxt", "ltRowGapTxt")]
    got, err = _js.run_node(parts, """
      // 整份账都不带热与条数（本机逐期账的常态）
      var histNever = [
        { at: '2026-12-30 00:04:32', rows: [{ lane: 'talk', cold_ms: 1003 }, { lane: 'codev', cold_ms: 152 }] },
        { at: '2026-12-30 00:48:12', rows: [{ lane: 'talk', cold_ms: 645 }, { lane: 'codev', cold_ms: 65 }] } ];
      // 这一期缺、之后的期带着（判据要说得出来）
      var histMixed = [
        { at: 'a', rows: [{ lane: 'talk', cold_ms: 1003 }] },
        { at: 'b', rows: [{ lane: 'talk', cold_ms: 645, hot_ms: 72, jobs: 226 }] },
        { at: 'c', rows: [{ lane: 'talk', cold_ms: 500, hot_ms: 60, jobs: 226 }] } ];
      // 这一期缺、之后也都没（最弱的一种判据）
      var histTail = [
        { at: 'a', rows: [{ lane: 'talk', cold_ms: 1003 }] },
        { at: 'b', rows: [{ lane: 'talk', cold_ms: 645 }] } ];
      var never = ltRowGapTxt(histNever[0], histNever);
      var neverHead = ltGapHeadTxt(histNever);
      var mixed = ltRowGapTxt(histMixed[0], histMixed);
      var tail = ltRowGapTxt(histTail[0], histTail);
      var whyMixed = ltRowGapWhy(histMixed[0], histMixed);
      var whyTail = ltRowGapWhy(histTail[0], histTail);
      var whyLast = ltRowGapWhy(histTail[1], histTail);
      // 老签名（只传一期，不带历史）：仍要说得出话，不炸
      var legacy = ltRowGapTxt({ rows: [{ lane: 'talk', cold_ms: 1003 }] });
      // 什么都不缺：整句不出现
      var full = ltRowGapTxt({ rows: [{ lane: 'talk', cold_ms: 645, hot_ms: 72, jobs: 226 }] }, histMixed);
      out = { never: never, neverHead: neverHead, mixed: mixed, tail: tail, whyMixed: whyMixed,
              whyTail: whyTail, whyLast: whyLast, legacy: legacy, full: full };
    """)
    ok("算得出来", bool(got), err)
    if got:
        nv = str(got.get("never") or "")
        # P151 起：整份账都没这一栏时，期里一个字都不念，改在表头说一次（ltGapHeadTxt）。
        eq("整份账都不带这一栏：期里不再念（P151 收到表头去了）", nv, "")
        nh = str(got.get("neverHead") or "")
        ok("表头那一句说清「不是零，是没有这一栏」，并点明不是这一期漏了",
           "不是零，是没有这一栏" in nh, nh)
        ok("表头那句点明表头那个「条数」是整份列表的条数、不是这一路的",
           "表头那个「条数」是整份列表的条数" in nh, nh)
        mx = str(got.get("mixed") or "")
        ok("这一期缺而别期有：仍说「这一期的账里还没有…这一列」并给判据",
           "这一期的账里还没有" in mx and "判据" in mx, mx)
        ok("判据数字对：之后 2 期里有 2 期带这一列",
           "之后的 2 期里有 2 期带这一列" in mx or "之后的 2 期，每期都有这一列" in mx, mx)
        ok("判据说的是「后来才补上/才记的」，不说成「这一期坏了」",
           ("后来才补上" in mx) or ("那之后才记的" in mx), mx)
        tl = str(got.get("tail") or "")
        # P151：整份账都没这一栏 → 期里静默（表头统一说），不再走短句/判据。
        eq("这一期缺、之后也都没：整份账都没这一栏，期里也静默（表头说一次）", tl, "")
        ok("判据只在有历史时出现（纯函数单独调也说得出一句）",
           str(got.get("whyMixed") or "").startswith("（判据：")
           and str(got.get("whyTail") or "").startswith("（判据："), got.get("whyMixed"))
        eq("最新一期：没别的期可比，判据直说",
           got.get("whyLast"), "（这一期已经是最新一期，没别的期可比）")
        lg = str(got.get("legacy") or "")
        ok("老签名（不带历史）仍能出句，不炸", len(lg) > 10, lg)
        eq("什么都不缺：整句不出现", got.get("full"), "")
else:
    print("  跳过：这台 node 不在 PATH 上")


# ── 2. 这一路近 5 期 ───────────────────────────────────────────
print("[2] 「近 5 期」：取这一期 + 它之前 4 期，前面不够从后面补")
if _js.node_exe():
    parts = [LS_STUB, _js.const_of(JS, "LT_LANES")] if _js.const_of(JS, "LT_LANES") else [LS_STUB]
    parts = parts + [_js.const_of(JS, "LANE_TITLE") or "",
                     _js.func_of(JS, "laneName") or "", _js.func_of(JS, "ltColdOf") or ""]
    parts = parts + [_js.func_of(JS, n) for n in
                     ("ltHasKey", "ltLaneHistTxt", "ltLaneHistRows", "ltCmpPinsHtml",
                      "ltCmpTxt", "ltVsCurTxt", "ltNormMs", "ltVsNormTxt", "ltNormN", "ltLaneHistHtml",
                      # P154 起块尾要算「全账最慢那期」，抽进来免得旧桩缺函数
                      "ltCmpSlowest")] + ["var ltCmpAt = [];",
                     _js.const_of(JS, "LT_CMP_MAX") or "var LT_CMP_MAX = 4;"]
    got, err = _js.run_node(parts, """
      var hist = [];
      ['00:04:32', '00:48:12', '01:38:54', '01:40:46', '01:43:56', '01:45:18'].forEach(function (t, i) {
        hist.push({ at: '2026-12-30 ' + t, rows: [
          { lane: 'talk', cold_ms: 1000 + i * 10 },
          { lane: 'codev', cold_ms: 152 } ] });
      });
      // 这一期是最早的一期：前面没有，就从后面补满 5 行
      var first = ltLaneHistRows('talk', hist, '2026-12-30 00:04:32');
      // 这一期在中间：取它和它之前 4 期（不往后看）
      var mid = ltLaneHistRows('talk', hist, '2026-12-30 01:40:46');
      // 这一期在末尾：正好最近 5 期
      var last = ltLaneHistRows('talk', hist, '2026-12-30 01:45:18');
      // 这一期不在账里：退最近 5 期
      var miss = ltLaneHistRows('talk', hist, '2025-01-01 00:00:00');
      var html = ltLaneHistHtml('talk', hist, '2026-12-30 01:40:46');
      var noLane = ltLaneHistRows('drama', hist, '2026-12-30 01:40:46');
      out = {
        first_n: first.length, first_at: first.map(function (r) { return r.at.slice(11); }),
        mid_n: mid.length, mid_at: mid.map(function (r) { return r.at.slice(11); }),
        last_n: last.length, last_at: last.map(function (r) { return r.at.slice(11); }),
        miss_n: miss.length,
        html: html, no_lane: noLane.length,
        rows_txt: mid.length ? mid[0].txt : ''
      };
    """)
    ok("算得出来", bool(got), err)
    if got:
        eq("这一期是最早的一期：仍凑满 5 行（从后面补）", got.get("first_n"), 5)
        ok("补出来的 5 行含这一期本身", "00:04:32" in got.get("first_at"), got.get("first_at"))
        eq("这一期在中间：5 行（含这一期）", got.get("mid_n"), 5)
        ok("中间这一期：这一期在名单里，且不会把更晚的期拉进来",
           "01:40:46" in (got.get("mid_at") or []) and "01:45:18" not in (got.get("mid_at") or []),
           got.get("mid_at"))
        ok("越新在上（数组按时间从新到旧）",
           (got.get("mid_at") or []) == sorted(got.get("mid_at") or [], reverse=True),
           got.get("mid_at"))
        eq("这一期在最末：5 行", got.get("last_n"), 5)
        eq("这一期不在账里：退最近 5 期", got.get("miss_n"), 5)
        eq("这一路在这份账里一期都没有：不画", got.get("no_lane"), 0)
        ht = str(got.get("html") or "")
        ok("块里标出这一期（P157 起改作金点 + 金色「这一期」）",
           ("这一期" in ht) and ("●" in ht or 'data-ltcur="1"' in ht), ht[:160])
        ok("块尾把「热 —」这件事解释掉（逐期账的老行只有冷读）",
           "热 —" not in ht or "逐期账的老行" in ht or "热与条数只在最新那一份整行里" in ht, ht[-160:])
        ok("块尾给一句怎么用（比看「4.4 倍」准）", "4.4 倍" in ht, ht[-160:])
        ok("行文本里有冷耗时与「条数没记」",
           "冷" in str(got.get("rows_txt") or "") and "条数没记" in str(got.get("rows_txt") or ""),
           got.get("rows_txt"))
else:
    print("  跳过：这台 node 不在 PATH 上")


# ── 3. 留屏第三档：写本地存储、进页面接回来、清得掉 ─────────────
print("[3] 留到我不要：写进本地存储，刷新回来还在，一颗手能清")
if _js.node_exe():
    stub = r"""
var S = { lane: 'codev' };
var NOTE = { text: null, hands: [], hidden: true, dataset: {} };
function jobNote(text, kind, act) {
  if (!text) { NOTE.text = null; NOTE.hands = []; NOTE.hidden = true; return; }
  NOTE.hidden = false; NOTE.text = String(text);
  NOTE.hands = [];
  var acts = Array.isArray(act) ? act
    : ((act && act.label && typeof act.run === 'function') ? [act] : []);
  acts.forEach(function (x) { NOTE.hands.push(x.label); });
}
function $(id) { return id === 'jobNote' ? NOTE : null; }
"""
    parts = [LS_STUB, stub] + [_js.func_of(JS, n) for n in
                               ("ltNowStr", "ltKeepWhen", "noteKeepSave", "noteKeepClear",
                                "bootNoteKeep")] + [_js.const_of(JS, "ltPad2")]
    # 模块级 let noteKeepHard：单测里补一行声明
    parts.insert(2, "var noteKeepHard = null;\nvar NOTE_KEEP_KEY = 'lanes.notekeep';\n")
    got, err = _js.run_node(parts, """
      var saved = noteKeepSave({ text: '已重对：扫了 190 个目录 / 5ms', kind: 'ok' });
      var key = LS['lanes.notekeep'] || null;
      // 页面上那条尾巴要说清"刷新回来也还在"
      // 模拟"刷新"：把内存里的先丢掉，再从存储接回来
      noteKeepHard = null;
      var booted = bootNoteKeep();
      var bootText = NOTE.text, bootHands = NOTE.hands, bootHidden = NOTE.hidden;
      // 手点下去：存储要清掉、回话要收起
      var cleared = noteKeepClear();
      out = { saved_txt: (saved || {}).text || null, key: key,
              booted: booted, boot_text: bootText, boot_hands: bootHands, boot_hidden: bootHidden,
              after_clear_key: LS['lanes.notekeep'] || null,
              after_clear_hidden: NOTE.hidden, after_clear_text: NOTE.text };
    """)
    ok("算得出来", bool(got), err)
    if got:
        eq("存进去的是正文", got.get("saved_txt"), "已重对：扫了 190 个目录 / 5ms")
        ok("存键是 lanes.notekeep，且内容带正文",
           got.get("key") is not None and "已重对" in str(got.get("key")), got.get("key"))
        eq("刷新后能接回来（返回正文）", got.get("booted"), "已重对：扫了 190 个目录 / 5ms")
        ok("接回来时说明是「上次留的：…刷新回来也还在」——不然人以为是页面出错",
           "上次留的：" in str(got.get("boot_text") or "")
           and "刷新回来也还在" in str(got.get("boot_text") or ""), got.get("boot_text"))
        eq("接回来挂一颗「不用留了」", got.get("boot_hands"), ["不用留了"])
        eq("接回来是露出来的", got.get("boot_hidden"), False)
        ok("点「不用留了」：存储清掉", not got.get("after_clear_key"), got.get("after_clear_key"))
        eq("点「不用留了」：回话收起", got.get("after_clear_hidden"), True)
else:
    print("  跳过：这台 node 不在 PATH 上")


# ── 4. 钉住的三颗手 ────────────────────────────────────────────
print("[4] 钉住之后三颗手：取消钉住 / 留到离开这屏 / 留到我不要")
src_pin = _js.func_of(JS, "jobNoteAuto") or ""
ok("钉住时挂三颗手", "[{ label: '取消钉住', run: unpin },"
   in src_pin.replace("\n      ", "\n") or "label: '取消钉住'" in src_pin, src_pin[:200])
ok("第二颗是「留到离开这屏」", "label: '留到离开这屏'" in src_pin)
ok("第三颗是「留到我不要」", "label: '留到我不要', run: keepHard" in src_pin)
ok("留到我不要：写存储并说明「刷新回来也还在」",
   "noteKeepSave({ text: text, kind: kind" in src_pin and "刷新回来也还在" in src_pin)
ok("留到离开这屏：顺手把写存储那一档清掉（两档不能同时挂着）",
   "noteKeep = { text: text, kind: kind };\n      noteKeepHard = null;" in src_pin
   or "noteKeepHard = null;" in src_pin, "")


# ── 5. 切支路补来处 ────────────────────────────────────────────
print("[5] 切支路时回话补来处（三层：本屏留的 / 刷新留的 / 什么都没留）")
src_sw = _js.func_of(JS, "switchLane") or ""
ok("记下从哪条支路切过来的", "const prevLane = String(S.lane || '');" in src_sw)
# P155 起那个来处改走中文名（laneName）：两种写法都认，以防旧桩先跑
ok("本屏留的那一档：尾巴带「你先前在 X」",
   "你先前在「' + laneName(prevLane) + '」" in src_sw or "你先前在 ' + prevLane" in src_sw)
ok("刷新留的那一档也认（不然切一下就没了）", "else if (noteKeepHard) {" in src_sw)
ok("什么都没留：说一句「切到「X」了 · 刚才在 Y」",
   "切到「' + LANE_TITLE[lane] + '」了　· 刚才在「' + laneName(prevLane) + '」" in src_sw
   or "切到「' + LANE_TITLE[lane] + '」了　· 刚才在 ' + prevLane" in src_sw)
ok("这句不给钉子（换屏顺手的事，别挡一颗「还想再看一遍」）",
   "jobNote(say, 'ok');" in src_sw and "jobNoteAuto(say" not in src_sw)
ok("2.6 秒后自己走，但只在还停在这一页、且话没被换掉时才清",
   "setTimeout(function () {" in src_sw and "indexOf(say) !== 0" in src_sw
   and "String(S.lane || '') !== lane" in src_sw)


# ── 6. 落空第二个出口 + 画幅回执 ──────────────────────────────
print("[6] 落空给两个出口；画幅小标点上撤掉都给回执")
src_ago = _js.func_of(JS, "cvAgoJump") or ""
ok("落空时挂两颗手（拷出来 / 去账里看这一档）",
   "label: '把这行账拷出来'" in src_ago and "label: '去账里看这一档'" in src_ago)
ok("第二颗手：不在代码视频就先切过去", "if (String(S.lane || '') !== 'codev')" in src_ago)
ok("第二颗手：把成本那一格摊开（cvAgoOn + cvAgoMount）",
   "cvAgoOn = true; cvAgoMount(false);" in src_ago)
ok("第二颗手：回话说清这条账在哪一档（got.key）", "'」那一档。'" in src_ago and "got.key" in src_ago)
ok("拷那一路：copyText 不是函数时仍能把原文交出去",
   "typeof copyText === 'function'" in src_ago)

src_ar = _js.func_of(JS, "qArPick") or ""
ok("画幅小标记下这次是点上还是撤掉", "const off = v.indexOf(want) >= 0;" in src_ar)
ok("回执里带行数（这一路共 N 行）", "这一路共 ' + nAll + ' 行" in src_ar)
ok("回执等过搜框的 120ms 防抖再写（否则被 setQ 那一清盖掉）",
   "}, 240);" in src_ar)
ok("撤掉那一路的话是「已经不按「X」筛了…都回来了」",
   "已经不按「' + s + '」筛了" in src_ar and "都回来了" in src_ar)


# ── 7. 导出与别处没退化 ────────────────────────────────────────
print("[7] 导出块补齐；旧函数签名没被带坏")
for nm in ("ltRowGapWhy", "ltLaneHistHtml", "ltLaneHistRows", "ltLaneHistPick",
           "bootNoteKeep", "noteKeepSave", "noteKeepClear"):
    ok("LanesUI 导出了 %s" % nm, ("%s," % nm) in JS.split("window.LanesUI = {")[-1])
ok("导出块写明这一批是新加的", "P150：缺记的判据" in JS)
ok("摊开块里那颗「近 5 期」有自己的属性名（不与切支路那颗混）",
   "data-ltlanehist=" in JS and "data-ltsetlane=" in JS)
ok("摊开块里的支路名仍在（P149 那颗没被顶掉）",
   "data-ltsetlane=\"' + esc(l) + '\"" in JS)
ok("近 5 期那块每次重画都重绑（不绑就是点了没反应）",
   "querySelectorAll('[data-ltlanehist]')" in JS)
ok("明信片式的说明仍挂在块尾（P149 的 gap 那一句还在）",
   "ltRowGapTxt(h, hs)" in JS)

print()
print("%d 项通过 / %d 项失败" % (OK[0], OK[1]))
sys.exit(1 if OK[1] else 0)
