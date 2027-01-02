# -*- coding: utf-8 -*-
"""P146 单测：按天折 / 与上一期比 / 这一档最近一次 / 第五种前缀 画幅 / 钉子点第二下撤掉 /
重对回话能被钉住。

跑法（在项目根）：
    set PYTHONNOUSERSITE=1
    set PYTHONPATH=<root>\\scripts;<root>\\webapp;<root>\\tests\\lanes
    python tests\\lanes\\selftest_p146_batch.py
"""
import importlib
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))
from _src import src_of  # noqa: E402  P192：lanes.js 已切成 12 片，读碎片拼接

import _js  # noqa: E402

OK = [0, 0]
JS = src_of("static/lanes.js")

LS_STUB = r"""
var LS = {};
var localStorage = {
  getItem: function (k) { return Object.prototype.hasOwnProperty.call(LS, k) ? LS[k] : null; },
  setItem: function (k, v) { LS[k] = String(v); },
  removeItem: function (k) { delete LS[k]; }
};
function esc(s) { return String(s == null ? '' : s); }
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


# ── 1. 按天折：这几次是哪几天量的 ─────────────────────────────────
print("[1] 摊开层那句之后：这几次是哪几天量的")
if _js.node_exe():
    parts = [LS_STUB] + _js.pull(JS, ["roweightSpanTxt"])
    got, err = _js.run_node(parts, """
      var sameDay = roweightSpanTxt([
        { at: '2026-12-29 16:09:05' }, { at: '2026-12-29 16:10:11' },
        { at: '2026-12-29 18:43:02' }]);
      var twoDays = roweightSpanTxt([
        { at: '2026-12-28 09:12:41' }, { at: '2026-12-29 16:09:05' },
        { at: '2026-12-29 18:43:02' }]);
      var fiveDays = roweightSpanTxt([
        { at: '2026-12-24 09:00:00' }, { at: '2026-12-25 09:00:00' },
        { at: '2026-12-26 09:00:00' }, { at: '2026-12-27 09:00:00' },
        { at: '2026-12-29 18:43:02' }]);
      var noAt = roweightSpanTxt([{ rows: 3 }, { rows: 4 }]);
      var empty = roweightSpanTxt([]);
      var notArr = roweightSpanTxt(null);
      out = { sameDay: sameDay, twoDays: twoDays, fiveDays: fiveDays,
              noAt: noAt, empty: empty, notArr: notArr };
    """)
    ok("算得出来", bool(got), err)
    if got:
        s1 = str(got.get("sameDay") or "")
        ok("同一天就明说\"都在这一天里\"（不是含糊地说量了三次）",
           "这 3 次都在 12-29 这一天里量的" in s1, s1)
        s2 = str(got.get("twoDays") or "")
        ok("跨两天写出天数与各天次数", "散在 2 天：12-29 2 次 / 12-28 1 次" in s2, s2)
        s5 = str(got.get("fiveDays") or "")
        ok("跨五天只列最近三天，并说清更早几天没列",
           "散在 5 天：12-29 1 次" in s5 and "更早的 2 天没列" in s5, s5)
        eq("没有时刻就整句不出现（不编一个日期）", got.get("noAt"), "")
        eq("空账不出现", got.get("empty"), "")
        eq("传 null 不炸", got.get("notArr"), "")
else:
    print("  跳过：这台的 node 不在 PATH 上")


# ── 2. 与上一期比：变慢还是变快 ───────────────────────────────────
print("[2] 告警条：这次 vs 上一期，是变慢还是变快")
if _js.node_exe():
    parts = [LS_STUB] + _js.pull(JS, ["ltDeltaTxt"])
    got, err = _js.run_node(parts, """
      function H(at, codev, reverse) {
        return { at: at, rows: [{ lane: 'codev', cold_ms: codev },
                                { lane: 'reverse', cold_ms: reverse }] };
      }
      // 账越旧在上；最后一笔就是告警说的这一期
      var hist1 = [H('2026-12-29 16:00:58', 300, 100),
                   H('2026-12-29 17:10:00', 600, 200),
                   H('2026-12-29 18:42:58', 340, 7000)];
      var inHist = ltDeltaTxt(hist1, 'reverse', '2026-12-29 18:42:58', 7000);
      // 这一期还没写进账（最后一笔是别的一期）
      var notIn = ltDeltaTxt(hist1, 'codev', '2026-12-29 19:10:00', 660);
      // 差不多：差不到 5%
      var flat = ltDeltaTxt(hist1, 'codev', '2026-12-29 18:42:58', 610);
      // 变快：一半以下给百分比
      var faster = ltDeltaTxt(hist1, 'codev', '2026-12-29 18:42:58', 150);
      // 快但没到一半：给毫秒
      var soso = ltDeltaTxt(hist1, 'codev', '2026-12-29 18:42:58', 500);
      // 只有一期、没有支路、没有毫秒
      var one = ltDeltaTxt([H('2026-12-29 18:42:58', 340, 7000)], 'codev',
                           '2026-12-29 18:42:58', 340);
      var noLane = ltDeltaTxt(hist1, 'talk', '2026-12-29 18:42:58', 100);
      var noMs = ltDeltaTxt(hist1, 'codev', '2026-12-29 18:42:58', 0);
      out = { inHist: inHist, notIn: notIn, flat: flat, faster: faster, soso: soso,
              one: one, noLane: noLane, noMs: noMs };
    """)
    ok("算得出来", bool(got), err)
    if got:
        a = str(got.get("inHist") or "")
        ok("这一期在账里时，上一期取倒数第二笔（不是拿自己跟自己比）",
           "上一期（12-29 17:10）" in a and "慢" in a, a)
        ok("慢到两倍以上给倍数", "35.0 倍" in a, a)
        b = str(got.get("notIn") or "")
        ok("这一期还没入账时，上一期取最后一笔",
           "上一期（12-29 18:42）" in b, b)
        c = str(got.get("flat") or "")
        ok("差不到 5% 就说差不多（不硬报一个倍数）", "差不多" in c, c)
        d = str(got.get("faster") or "")
        ok("快一半以上给百分比", "快 75%" in d, d)
        e = str(got.get("soso") or "")
        ok("快但没到一半给毫秒（别把 100ms 说成 17%）", "快 100ms" in e, e)
        eq("只有一期可比时不出现", got.get("one"), "")
        eq("这一栏在这条支路上没有账时不出现", got.get("noLane"), "")
        eq("没有毫秒时不出现", got.get("noMs"), "")
else:
    print("  跳过：这台 node 不在 PATH 上")


# ── 3. 成本格：这一档最近一次是什么时候 ─────────────────────────
print("[3] 成本格：还差几片那句后面，贴一句这一档最近一次是什么时候跑的")
if _js.node_exe():
    parts = [LS_STUB, "var S = {};"] + _js.pull(
        JS, ["cvCostGap", "cvCostAgoTxt"],
        ignore={"$", "LP", "store", "jobNote", "esc"} | _js.HARNESS_STUBS)
    got, err = _js.run_node(parts, """
      var now = Date.now();
      var at = function (ms) {
        var d = new Date(now - ms);
        return d.getFullYear() + '-' + ('0' + (d.getMonth() + 1)).slice(-2) + '-'
          + ('0' + d.getDate()).slice(-2) + ' ' + ('0' + d.getHours()).slice(-2) + ':'
          + ('0' + d.getMinutes()).slice(-2) + ':' + ('0' + d.getSeconds()).slice(-2);
      };
      S = { codevCost: { buckets: { 'k1': [
        { at: at(3 * 86400000 + 3600000), sec: 16.5, kind: 'full' },
        { at: at(2 * 86400000), sec: 16.5, kind: 'full' } ] } } };
      var gapTxt = cvCostGap(2, 'k1');
      var j1 = cvCostAgoTxt(at(20000));
      var m5 = cvCostAgoTxt(at(5 * 60000));
      var h3 = cvCostAgoTxt(at(3 * 3600000));
      var d2 = cvCostAgoTxt(at(2 * 86400000 + 60000));
      var bad = cvCostAgoTxt('不是时刻');
      var none = cvCostAgoTxt('');
      var full = cvCostGap(3, 'k1');
      out = { g: gapTxt, just: j1, m5: m5, h3: h3, d2: d2, bad: bad, none: none, full: full };
    """)
    ok("算得出来", bool(got), err)
    if got:
        g = str(got.get("g") or "")
        ok("还差 1 片后面接了这一档最近一次", "还差 1 片" in g and "最近一次是" in g, g)
        ok("最近一次带相对时间（人不用自己减）", "天前" in g, g)
        ok("刚刚：写明刚刚", "（刚刚）" in str(got.get("just") or ""), got.get("just"))
        ok("五分钟：写 5 分钟前", "（5 分钟前）" in str(got.get("m5") or ""), got.get("m5"))
        ok("三小时：写 3 小时前", "（3 小时前）" in str(got.get("h3") or ""), got.get("h3"))
        ok("两天：写 2 天前", "（2 天前）" in str(got.get("d2") or ""), got.get("d2"))
        ok("时刻认不出来就退成绝对时刻（不编相对时间）",
           "最近一次是" in str(got.get("bad") or "")
           and "前）" not in str(got.get("bad") or ""), got.get("bad"))
        eq("没有时刻就一个字都不加", got.get("none"), "")
        eq("样本够了就不出现（这条只在不足三条时管用）", got.get("full"), "")
else:
    print("  跳过：这台 node 不在 PATH 上")


# ── 4. 第五种前缀：画幅 ──────────────────────────────────────────
print("[4] 搜索框第五种前缀：画幅（只看 ar）")
if _js.node_exe():
    parts = [LS_STUB, "var S = {};"] + _js.pull(
        JS, ["jobMatchQ", "qPrefixHay", "qPrefixTerm", "Q_PREFIX_HINTS", "Q_PREFIXES", "stOfWord"])
    got, err = _js.run_node(parts, """
      var rows = [
        { id: 'a1', ar: '9:16', title: '竖的', status: 'done' },
        { id: 'a2', ar: '16:9', title: '横的 9:16 写在标题里', status: 'done' },
        { id: 'a3', ar: '1:1', title: '方的', status: 'error' } ];
      out = {
        vert: rows.filter(function (r) { return jobMatchQ(r, '画幅:9:16'); }).map(function (r) { return r.id; }),
        half: rows.filter(function (r) { return jobMatchQ(r, '画幅:9'); }).map(function (r) { return r.id; }),
        wide: rows.filter(function (r) { return jobMatchQ(r, '画幅:16:9'); }).map(function (r) { return r.id; }),
        sq: rows.filter(function (r) { return jobMatchQ(r, '画幅:1:1'); }).map(function (r) { return r.id; }),
        andar: rows.filter(function (r) { return jobMatchQ(r, '画幅:9:16 状态:失败'); }).map(function (r) { return r.id; }),
        hints: Q_PREFIX_HINTS.map(function (h) { return h[0]; }),
        pref: Object.keys(Q_PREFIXES),
        hay: qPrefixHay({ ar: '9:16' }, 'ar')
      };
    """)
    ok("算得出来", bool(got), err)
    if got:
        eq("画幅:9:16 只命中竖的（标题里写着 9:16 的横片不算）", got.get("vert"), ["a1"])
        eq("画幅:9 也能把带 9 的捞出来（人常打不全）", got.get("half"), ["a1", "a2"])
        eq("画幅:16:9 命中横的", got.get("wide"), ["a2"])
        eq("画幅:1:1 只命中方的", got.get("sq"), ["a3"])
        eq("画幅与状态能一起用（AND）", got.get("andar"), [])
        # P161 加了第六颗「体检」，这里改成看前五颗的次序 + 后面还能接新钉子
        eq("前五颗钉子的次序没乱", (got.get("hints") or [])[:5],
           ["原因", "目录", "标题", "状态", "画幅"])
        eq("前缀表里也是同一串（新钉子接在末尾）", got.get("pref"), got.get("hints"))
        ok("第六颗起是后来加的（体检）", (got.get("pref") or [])[5:] == ["体检"],
           (got.get("pref") or [])[5:])
        eq("ar 这一栏只取 ar 字段", got.get("hay"), "9:16")
else:
    print("  跳过：这台 node 不在 PATH 上")


# ── 5. 钉子点第二下撤掉 ─────────────────────────────────────────
print("[5] 钉子：同一颗点第二下撤掉前缀，值留着")
if _js.node_exe():
    stub = r"""
var NOTE = '';
var QN = { el: null };
var $ = function (id) { return id === 'jobQ' ? QN.el : null; };
function setQ(v) { QN.el.value = v; }
function jobNote(t) { NOTE = t; }
"""
    parts = [LS_STUB, stub, _js.const_of(JS, "Q_PREFIXES"),
             _js.func_of(JS, "qPrefixPick")]
    got, err = _js.run_node(parts, """
      function mk(v, pos) {
        QN.el = { value: v, selectionStart: pos == null ? v.length : pos,
                  dispatchEvent: function () { QN.fired = (QN.fired || 0) + 1; },
                  focus: function () {},
                  // 真浏览器的 setSelectionRange 会同时改 selectionStart，桩也得改——
                  // 不然第二次点钉子时读到的还是上一次插完时的光标位置。
                  setSelectionRange: function (a, b) {
                    QN.caret = a; QN.el.selectionStart = a;
                  } };
        QN.fired = 0;
        return QN.el;
      }
      mk('', 0);
      qPrefixPick('画幅');
      var ins = { v: QN.el.value, caret: QN.caret, fired: QN.fired };
      qPrefixPick('画幅');
      var off = { v: QN.el.value, caret: QN.caret };
      mk('原因:C6', 6);
      qPrefixPick('原因');
      var keep = { v: QN.el.value, caret: QN.caret };
      qPrefixPick('画幅');
      var swap = { v: QN.el.value, caret: QN.caret };
      mk('标题：第九层', 7);
      qPrefixPick('标题');
      var full = { v: QN.el.value, caret: QN.caret };
      mk('C6', 2);
      qPrefixPick('不存在的');
      var bad = { v: QN.el.value, caret: QN.caret };
      out = { ins: ins, off: off, keep: keep, swap: swap, full: full, bad: bad,
              caret_set: QN.caret };
    """)
    ok("跑得通", bool(got), err)
    if got:
        eq("空框点一下插入「画幅:」", (got.get("ins") or {}).get("v"), "画幅:")
        eq("插入后光标在冒号后", (got.get("ins") or {}).get("caret"), 3)
        eq("只发一次输入事件（走老的那条写账路）", (got.get("ins") or {}).get("fired"), 1)
        eq("再点一下撤掉前缀", (got.get("off") or {}).get("v"), "")
        eq("撤掉后光标落在原处", (got.get("off") or {}).get("caret"), 0)
        eq("原因:C6 点「原因」→ 值留着，前缀撤掉", (got.get("keep") or {}).get("v"), "C6")
        eq("接着点「画幅」→ 换成画幅那一栏", (got.get("swap") or {}).get("v"), "画幅:C6")
        eq("全角冒号也认", (got.get("full") or {}).get("v"), "第九层")
        eq("不认识的名字不动框", (got.get("bad") or {}).get("v"), "C6")
else:
    print("  跳过：这台 node 不在 PATH 上")


# ── 6. 重对回话能被钉住 ───────────────────────────────────────
print("[6] 重对那句回话：3 秒内有\"还想再看一遍\"，点了就不走")
if _js.node_exe():
    stub = r"""
var NOTE = { text: '', kind: '', act: null, hidden: true, dataset: {}, className: '' };
// P148 起 jobNoteAuto 里多了一个"悬停时补一句提示"的小函数，它会 querySelector/appendChild；
// 假节点给个最小实现（真节点有的它也得有，否则测的不是页面上跑的那条路）。
NOTE.child = null;
NOTE.querySelector = function (sel) {
  var name = String(sel || '').replace(/^\./, '');
  return (this.child && this.child.className === name) ? this.child : null;
};
NOTE.appendChild = function (n) { this.child = n; };
var $ = function (id) { return id === 'jobNote' ? NOTE : null; };
function jobNote(t, k, act) {
  NOTE.text = String(t == null ? '' : t);
  NOTE.kind = String(k || '');
  NOTE.act = act || null;
  // P149 起 act 可以是数组（钉住后挂两颗手），统一摊成 acts，取第一颗当"主要是哪只手"
  NOTE.acts = Array.isArray(act) ? act.slice() : (act ? [act] : []);
  NOTE.hidden = !NOTE.text;
}
"""
    parts = [LS_STUB, stub, "let jobNoteAutoT = null;", _js.func_of(JS, "jobNoteAuto")]
    got, err = _js.run_node(parts, """
      jobNoteAuto('已重对：扫了 190 个目录 / 5ms', 'ok', 3000);
      var shown = { text: NOTE.text, kind: NOTE.kind,
                    auto: NOTE.dataset.auto,
                    label: NOTE.acts[0] ? NOTE.acts[0].label : null,
                    has_run: NOTE.acts[0] ? (typeof NOTE.acts[0].run === 'function') : false };
      if (NOTE.acts[0]) NOTE.acts[0].run();
      var pinned = { text: NOTE.text, auto: NOTE.dataset.auto,
                     label_after: NOTE.acts[0] ? NOTE.acts[0].label : null,
                     hands: NOTE.acts.map(function (x) { return x && x.label; }) };
      out = { shown: shown, pinned: pinned };
    """)
    ok("跑得通", bool(got), err)
    if got:
        sh = got.get("shown") or {}
        eq("回话照写", sh.get("text"), "已重对：扫了 190 个目录 / 5ms")
        eq("回话是成功色那档", sh.get("kind"), "ok")
        eq("标了自动收起", sh.get("auto"), "1")
        eq("后面挂了一只手", sh.get("label"), "还想再看一遍")
        ok("那只手是真函数（不是一串死字）", sh.get("has_run") is True, sh)
        pi = got.get("pinned") or {}
        ok("点过之后回话还在（P147 起末尾补「已钉住」当回执，正文不变）",
           str(pi.get("text") or "").startswith("已重对：扫了 190 个目录 / 5ms"), pi)
        ok("点过之后不再是自动收起（钉住了）", pi.get("auto") is None, pi)
        eq("钉住之后第一颗是「取消钉住」（P148 起钉住能回头，不再挂「还想再看一遍」）",
           pi.get("label_after"), "取消钉住")
        eq("钉住之后一共三颗手（P149 多「留到离开这屏」，P150 再多「留到我不要」）",
           pi.get("hands"), ["取消钉住", "留到离开这屏", "留到我不要"])
else:
    print("  跳过：这台 node 不在 PATH 上")


# ── 7. 源码与导出的边界 ───────────────────────────────────────
print("[7] 五处改动都真的接在页面上、也都导出了")
ok("摊开层把按天折那句接在了合计之后（P147 起走可点那一版）",
   # P192：原来写成带 6 空格缩进的整段字面（`\n      + roweightSpanTxt`），平铺后左移 2 格即假红。
   # 改成「这两句仍相邻、中间只有换行与缩进与加号」——锁结构，不锁缩进。
   bool(re.search(r"roweightRestTxt\(rows\.length\)\s*\n\s*\+\s*roweightSpanTxt\(rows, true\)", JS)))
ok("告警条每段都带了与上一期比（P147 起带可点开关）",
   "const dd = ltDeltaTxt(hist0, a && a.lane, d && d.at, a && a.now_ms, true)" in JS
   and JS.count("+ dd") >= 2)
ok("成本格把这一档最近一次接在还差几片之后（P147 起换成可点那一版）",
   "cvCostAgoHtml(lastAt, k)" in JS)
ok("搜索框的钉子是由前缀表生成的（加第五种不用改两处）",
   "Q_PREFIX_HINTS.map" in JS)
ok("前缀提示里写了第五种",
   "'画幅', '画幅比例（只看 ar，如 9:16）'" in JS)
ok("三个新函数都导出了",
   "roweightSpanTxt, ltDeltaTxt, cvCostAgoTxt," in JS)
ok("页面提示里写了五种前缀",
   "五种前缀只搜那一栏" in (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8"))
# 钉子点第二下撤掉的判据：先找前缀，找到就撤（不是只在末尾删）
ok("钉子撤掉的判据是\"整条里含有该前缀\"（不是只看末尾）",
   "const at0 = v.indexOf(tags[i]);" in JS)
ok("撤掉时把值留着（换一栏不用重打）", "next = v.slice(0, hitAt) + v.slice(hitAt + hitLen);" in JS)
ok("回话挂的手走的是 jobNote 已有的 act 通道（没有另造一条画链接的路）",
   "jobNote(text, kind, { label: '还想再看一遍', run: pin });" in JS)


print("\nP146 单测：%d 过 / %d 挂（共 %d）" % (OK[0], OK[1], OK[0] + OK[1]))
sys.exit(1 if OK[1] else 0)
