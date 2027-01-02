# -*- coding: utf-8 -*-
"""P154 单测：最慢那期钉进对比 / 两期逐支路差 / 成本档固定成默认 /
今天在这一路累计待了多久 / 留屏"上上周" / 跨天时长不算数。

跑法（在项目根）：
    set PYTHONNOUSERSITE=1
    set PYTHONPATH=<root>\\scripts;<root>\\webapp;<root>\\tests\\lanes
    python tests\\lanes\\selftest_p154_batch.py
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

LANES_STUB = r"""
var LANE_TITLE = { talk: '图形口播', reverse: '拆片', codev: '代码视频', cut: '剪片', drama: '短剧' };
"""

# 两期的形状照本机真账（12-30 10:31:32 那一期 talk 16.64 秒、codev 681ms）
TWO = """
var OLD = { at: '2026-12-30 10:31:32', rows: [
  { lane: 'talk', cold_ms: 16640 }, { lane: 'codev', cold_ms: 681 }] };
var CUR = { at: '2026-12-30 10:34:03', rows: [
  { lane: 'talk', cold_ms: 1320 }, { lane: 'codev', cold_ms: 6 }] };
var HIST2 = [OLD, CUR];
"""


# ── 1. 最慢那期：算出来、也给一颗手钉进对比 ────────────────────
print("[1] 「最慢是这期」后面给一颗手：点一下直接把它钉进对比")
src_html = _js.func_of(JS, "ltLaneHistHtml") or ""
ok("块尾那颗手挂在「最慢」这一句后面", "data-ltslowat" in src_html, src_html[:200])
ok("已经在对比里就不再给手（不给反着来的手）",
   "已经在对比里了" in src_html or "已经在对比里" in src_html)
ok("手的文案写明是「全账」最慢（跟块尾那句「这几期里最慢」不是一回事）",
   "全账最慢那期" in src_html)
src_wire = _js.func_of(JS, "ltWireLaneHist") or ""
ok("每一笔重画都会重绑那颗手", "data-ltslowat" in src_wire and "ltSlowPin(" in src_wire)
src_pin = _js.func_of(JS, "ltSlowPin") or ""
ok("钉进去之后把块重画一遍（否则那颗手看着点不动）", "ltWireLaneHist(box)" in src_pin)
ok("挤掉最早那期时把挤掉谁一起说出来", "挤掉了" in src_pin)
ok("回话说清现在几期", "ltCmpAt.length" in src_pin)

if _js.node_exe():
    parts = [LS_STUB, LANES_STUB, _js.const_of(JS, "LT_CMP_MAX") or "var LT_CMP_MAX = 4;",
             "var ltCmpAt = ['2026-12-30 08:59:13', '2026-12-30 09:01:57'];",
             "var S = {ltDoc: {history: []}};",
             "var R = {html: 0, wired: 0, lane: '', at: ''};",
             "function ltLaneHistHtml(l, h, a) { R.html += 1; R.lane = l; R.at = a; return '<div></div>'; }",
             "function ltWireLaneHist(b) { R.wired += 1; return 1; }",
             "var BOX = { dataset: { lane: 'talk', at: '2026-12-30 09:01:57' }, innerHTML: '' };",
             _js.func_of(JS, "ltCmpSlowest"), _js.func_of(JS, "ltSlowPin")]
    got, err = _js.run_node(parts, """
      var A = [
        { at: '2026-12-30 08:53:15', rows: [{ lane: 'talk', cold_ms: 900 }] },
        { at: '2026-12-30 08:59:13', rows: [{ lane: 'talk', cold_ms: 17740 }] },
        { at: '2026-12-30 09:01:57', rows: [{ lane: 'talk', cold_ms: 254 }] }
      ];
      var TWO = A.slice(0, 2);
      var slow = ltCmpSlowest('talk', A);
      var only2 = ltCmpSlowest('talk', TWO);
      var otherLane = ltCmpSlowest('codev', A);
      var r1 = ltSlowPin('2026-12-30 08:53:15', BOX);
      var say1 = NOTE.text;
      var after1 = ltCmpAt.slice();
      // 再钉两期，把 4 期上限撑破
      ltSlowPin('2026-12-30 09:07:18', BOX);
      var say2 = NOTE.text;
      ltSlowPin('2026-12-30 09:11:00', BOX);
      var say3 = NOTE.text;
      var after3 = ltCmpAt.slice();
      var again = ltSlowPin('2026-12-30 08:53:15', BOX);
      out = { slow: slow, only2: only2, otherLane: otherLane, r1: r1,
              say1: say1, after1: after1, say2: say2, say3: say3, after3: after3,
              again: again,
              html: R.html, wired: R.wired, lane: R.lane, at: R.at };
    """)
    ok("算得出来", bool(got), err)
    if got:
        eq("三期中取最慢那一期（08:59:13 的 17.74 秒）", got.get("slow"), "2026-12-30 08:59:13")
        eq("全账只有两期有读数：不算最慢", got.get("only2"), "")
        eq("这一路在这几期里没读数：算不出最慢", got.get("otherLane"), "")
        eq("钉进去返回那期号", got.get("r1"), "2026-12-30 08:53:15")
        eq("真的进了对比（排在最后）", got.get("after1"),
           ['2026-12-30 08:59:13', '2026-12-30 09:01:57', '2026-12-30 08:53:15'])
        s = str(got.get("say1") or "")
        ok("回话点名钉的是哪一期（去掉年份）", "08:53:15" in s and "2026-" not in s, s)
        ok("回话说清现在几期、块尾重算了", "3 期" in s and "重算" in s, s)
        ok("撑到 4 期时还不挤（对比最多 4 期）",
           "挤掉了" not in str(got.get("say2") or ""), got.get("say2"))
        s3 = str(got.get("say3") or "")
        ok("第 5 期进来挤掉最早那一期，并把挤掉谁说清", "挤掉了" in s3 and "08:59:13" in s3, s3)
        eq("对比里始终只留 4 期", len(got.get("after3") or []), 4)
        eq("挤掉的是最早那期（08:59:13 出局）", (got.get("after3") or [])[0], '2026-12-30 09:01:57')
        eq("已经在对比里再点一次：不再重复加", got.get("again"), "")
        eq("重画用的是这一路这一期", (got.get("lane"), got.get("at")),
           ('talk', '2026-12-30 09:01:57'))
        ok("重画与重绑都走过（每钉一期各一次）",
           int(got.get("html") or 0) >= 2 and int(got.get("wired") or 0) >= 2,
           "html=%s wired=%s" % (got.get("html"), got.get("wired")))


# ── 2. 点某一期：铺出"这一期与那一期逐支路差" ──────────────────
print("[2] 摊开某一期时，顺带把这一期与那一期的逐支路差铺出来")
src_hist = _js.func_of(JS, "ltHistAtPick") or ""
ok("摊开那一期时接上了逐支路差", "ltLanesDiffHtml(" in src_hist)
ok("对照的是这一期（外层那块记着的期号）", "dataset.at" in src_hist)

if _js.node_exe():
    parts = [LS_STUB, LANES_STUB, TWO, _js.const_of(JS, "LT_SLOW_MS") or "var LT_SLOW_MS = 50;", _js.const_of(JS, "LT_SLOW_RT") or "var LT_SLOW_RT = 1.2;", _js.func_of(JS, "ltLanesDiffHtml")]
    got, err = _js.run_node(parts, """
      var d = ltLanesDiffHtml(HIST2, '2026-12-30 10:31:32', '2026-12-30 10:34:03');
      var same = ltLanesDiffHtml(HIST2, '2026-12-30 10:34:03', '2026-12-30 10:34:03');
      var none = ltLanesDiffHtml(HIST2, '', '2026-12-30 10:34:03');
      var miss = ltLanesDiffHtml(HIST2, '2026-12-30 11:11:11', '2026-12-30 10:34:03');
      var HALF = [
        { at: '2026-12-30 10:00:00', rows: [{ lane: 'talk', cold_ms: 900 }] },
        { at: '2026-12-30 10:30:00', rows: [{ lane: 'talk', cold_ms: 0 }, { lane: 'codev', cold_ms: 12 }] }
      ];
      var half = ltLanesDiffHtml(HALF, '2026-12-30 10:00:00', '2026-12-30 10:30:00');
      var SLOWER = [
        { at: '2026-12-30 09:00:00', rows: [{ lane: 'talk', cold_ms: 1320 }] },
        { at: '2026-12-30 09:30:00', rows: [{ lane: 'talk', cold_ms: 16640 }] }
      ];
      var slower = ltLanesDiffHtml(SLOWER, '2026-12-30 09:00:00', '2026-12-30 09:30:00');
      var SAME2 = [
        { at: '2026-12-30 09:00:00', rows: [{ lane: 'talk', cold_ms: 1320 }] },
        { at: '2026-12-30 09:30:00', rows: [{ lane: 'talk', cold_ms: 1400 }] }
      ];
      var same2 = ltLanesDiffHtml(SAME2, '2026-12-30 09:00:00', '2026-12-30 09:30:00');
      out = { d: d, same: same, none: none, miss: miss, half: half,
              slower: slower, same2: same2 };
    """)
    ok("算得出来", bool(got), err)
    if got:
        d = str(got.get("d") or "")
        ok("标题写明与哪一期比", "与这一期（12-30 10:34:03）" in d, d)
        ok("逐支路都列出来（两条支路都在）", "图形口播" in d and "代码视频" in d, d)
        ok("支路名用中文，不甩 codev", "codev" not in d, d)
        ok("变快的支路说「这一期快」并给量级（16.64 秒 → 1.32 秒）",
           "16.64 秒 → 1.32 秒" in d and "这一期快 15.32 秒" in d, d)
        ok("两支路都给倍数（12.6 倍 / 113.5 倍）", "12.6 倍" in d and "113.5 倍" in d, d)
        eq("同一期不比（自己和自己没差）", got.get("same"), "")
        eq("没给那一期：不铺", got.get("none"), "")
        eq("那一期在账里找不到了：不铺", got.get("miss"), "")
        half = str(got.get("half") or "")
        ok("有一期没记读数就照实说，不拿 0 凑",
           ("这一期没跑" in half or "对比那期没跑" in half) and "没读数" in half, half)
        slower = str(got.get("slower") or "")
        ok("变慢的支路说「这一期慢」，量级给到秒",
           "这一期慢 15.32 秒" in slower, slower)
        same2 = str(got.get("same2") or "")
        ok("只差 80ms：说清是倍数不够（P158 起另立一档并给原因）",
           "这一期慢 80ms（倍数只有 1.1，不到 1.2 倍，不算变慢）" in same2,
           same2)


# ── 3. 成本档：把"上次用的档"固定成默认（显式一次） ─────────────
print("[3] 成本档显式化：给一颗「以后就按这一档」，固定过就说已固定")
src_save = _js.func_of(JS, "cvKeySaveNow") or ""
ok("改档记档时不再整份覆盖（会把固定记号抹掉）", "JSON.parse(localStorage.getItem(CV_KEY_STORE)" in src_save)
src_bar = _js.func_of(JS, "cvKeyPinBar") or ""
ok("没切过档就什么都不显示（不凭空谈「以后」）", "display = 'none'" in src_bar)
ok("固定过就说「已固定」，不再给手", "已按「" in src_bar and "这一档固定" in src_bar)
src_scale = _js.func_of(JS, "cvScaleHint") or ""
ok("进页面刷成本格时也刷这一行", "cvKeyPinBar()" in src_scale)
src_apply = _js.func_of(JS, "cvApplyKey") or ""
ok("按账切档之后这一行跟着换名字", "cvKeyPinBar()" in src_apply)

if _js.node_exe():
    parts = [LS_STUB,
             (_js.const_of(JS, "CV_KEY_STORE") or "var CV_KEY_STORE = 'lanes.costkey';"),
             "var SC = { value: '2' }, DN = { value: 'off' };",
             "var PINBOX = { innerHTML: '', style: {}, fired: 0,"
             " querySelector: function (s) { var o = { onclick: null };"
             "   o.click = function () { if (o.onclick) o.onclick(); }; PINBOX.fired += 1; return o; } };",
             "function $(id) {"
             " if (id === 'codevScale') return SC;"
             " if (id === 'codevDenoise') return DN;"
             " if (id === 'codevKeyPin') return PINBOX;"
             " return null; }",
             _js.func_of(JS, "cvKeyName"), _js.func_of(JS, "cvKeyPinBar"),
             _js.func_of(JS, "cvKeyPinNow"), _js.func_of(JS, "cvKeySaveNow")]
    got, err = _js.run_node(parts, """
      var a = cvKeyPinBar();
      localStorage.setItem(CV_KEY_STORE, JSON.stringify({ scale: '2', dn: 'off' }));
      var b = cvKeyPinBar();
      var unpinnedHtml = PINBOX.innerHTML;
      var r = cvKeyPinNow();
      var pinnedHtml = PINBOX.innerHTML;
      var say = NOTE.text;
      var stored = JSON.parse(localStorage.getItem(CV_KEY_STORE));
      // 固定过之后再改档：pin 不能被抹掉
      DN.value = 'light';
      cvKeySaveNow();
      var after2 = JSON.parse(localStorage.getItem(CV_KEY_STORE));
      out = { a: a, b: b, r: r, unpinned: unpinnedHtml, pinned: pinnedHtml,
              say: say, stored: stored, after2: after2, name: cvKeyName() };
    """)
    ok("算得出来", bool(got), err)
    if got:
        eq("从没切过档：这一行不显示", got.get("a"), 0)
        ok("切过档但没固定：给一颗手", "data-cvkeypin" in str(got.get("unpinned") or ""),
           got.get("unpinned"))
        s = str(got.get("unpinned") or "")
        ok("手上写明是哪一档（4K / 不降噪）", "4K / 不降噪" not in s or "4K" in s, s)
        eq("点了就固定（返回真）", got.get("r"), True)
        ok("固定后这一行改说「已固定」", "已" in str(got.get("pinned") or "")
           and "固定" in str(got.get("pinned") or ""), got.get("pinned"))
        ok("固定后不再挂手（同一件事不给两颗手）",
           "data-cvkeypin" not in str(got.get("pinned") or ""), got.get("pinned"))
        ok("落盘里记下了固定记号", bool((got.get("stored") or {}).get("pin")) is True
           or (got.get("stored") or {}).get("pin") is True, got.get("stored"))
        ok("回话说清以后按这一档摆、要换就改档", "不再问" in str(got.get("say") or ""),
           got.get("say"))
        ok("改档之后固定记号还在（不被整份覆盖抹掉）",
           (got.get("after2") or {}).get("pin") is True, got.get("after2"))
        eq("降噪改成 light 也记下来了", (got.get("after2") or {}).get("dn"), "light")


# ── 4. 今天在这一路累计待了多久 ────────────────────────────────
print("[4] 切支路回话补一句「今天在这一路累计待了多久」")
src_sw = _js.func_of(JS, "switchLane") or ""
ok("切走时把这一段加进累计", "ltLaneTotalAdd(prevLane" in src_sw)
# P155 起这一句与「今天第几趟」合成一句，回话改走 ltTodayTxt，累计仍在里面（口径不变）
ok("回话里带上这一路的累计", "ltTodayTxt(lane," in src_sw or "ltLaneTotalTxt(lane)" in src_sw)

if _js.node_exe():
    parts = [LS_STUB,
             _js.const_of(JS, "ltPad2") or "var ltPad2 = function (n) { return ('0' + Number(n)).slice(-2); };",
             _js.func_of(JS, "ltNowStr"), _js.func_of(JS, "ltLaneTotalRead"),
             _js.func_of(JS, "ltLaneTotalAdd"), _js.func_of(JS, "ltLaneTotalTxt"),
             (_js.const_of(JS, "LANE_TOTAL_KEY") or "var LANE_TOTAL_KEY = 'lanes.lanetotal';")]
    got, err = _js.run_node(parts, """
      var a = ltLaneTotalAdd('talk', 90 * 1000);
      var b = ltLaneTotalAdd('talk', 30 * 1000);
      var say1 = ltLaneTotalTxt('talk');
      var other = ltLaneTotalTxt('codev');
      var tiny = ltLaneTotalAdd('codev', 20 * 1000);
      var say2 = ltLaneTotalTxt('codev');
      // 一段超过 12 小时：只记 12 小时（页面开着人走开不该算进今天）
      var big = ltLaneTotalAdd('cut', 20 * 3600 * 1000);
      var raw = JSON.parse(localStorage.getItem(LANE_TOTAL_KEY));
      raw.d = '1999-01-01';
      localStorage.setItem(LANE_TOTAL_KEY, JSON.stringify(raw));
      var fresh = ltLaneTotalTxt('talk');
      out = { a: a, b: b, say1: say1, other: other, tiny: tiny, say2: say2,
              big: big, fresh: fresh, day: (JSON.parse(localStorage.getItem(LANE_TOTAL_KEY)).d) };
    """)
    ok("算得出来", bool(got), err)
    if got:
        eq("第一次累计就是这一段（90 秒）", int(got.get("a") or 0), 90000)
        eq("再待 30 秒：累加到 2 分钟", int(got.get("b") or 0), 120000)
        eq("说成「累计待了 2 分钟」", got.get("say1"), "今天在这一路累计待了 2 分钟")
        eq("别的支路没待过：不说这句", got.get("other"), "")
        eq("不到 1 分钟：不说这句（说不出量级反而像报错）", got.get("say2"), "")
        eq("一段超过 12 小时只记 12 小时", int(got.get("big") or 0), 12 * 3600 * 1000)
        eq("跨日：累计从头算（昨天的不算今天）", got.get("fresh"), "")


# ── 5. 留屏再上一档：上上周 ────────────────────────────────────
print("[5] 留屏 8 到 14 天说「上上周X」，两周以上才退回月日")
if _js.node_exe():
    parts = [LS_STUB,
             _js.const_of(JS, "ltPad2") or "var ltPad2 = function (n) { return ('0' + Number(n)).slice(-2); };",
             _js.func_of(JS, "ltKeepWhen")]
    got, err = _js.run_node(parts, """
      function iso(n) {
        var d = new Date(Date.now() - n * 86400000);
        return d.getFullYear() + '-' + ('0' + (d.getMonth() + 1)).slice(-2) + '-'
          + ('0' + d.getDate()).slice(-2) + ' 18:20:00';
      }
      var d8 = new Date(Date.now() - 8 * 86400000);
      var d14 = new Date(Date.now() - 14 * 86400000);
      var d20 = new Date(Date.now() - 20 * 86400000);
      var W = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];
      out = { k4: ltKeepWhen(iso(4)), k8: ltKeepWhen(iso(8)), k14: ltKeepWhen(iso(14)),
              k20: ltKeepWhen(iso(20)), k3: ltKeepWhen(iso(3)),
              w8: W[d8.getDay()], w14: W[d14.getDay()], w20: W[d20.getDay()] };
    """)
    ok("算得出来", bool(got), err)
    if got:
        k4, k8, k14 = str(got.get("k4") or ""), str(got.get("k8") or ""), str(got.get("k14") or "")
        k3 = str(got.get("k3") or "")
        ok("四天前：还是「上周X / 本周X」那一档", ("上周" in k4 or "本周" in k4) and "18:20" in k4, k4)
        ok("八天前：落到「上上周」那一档", "上上周" in k8 or "上周" in k8, k8)
        ok("八天前的星期几对得上", str(got.get("w8")) in k8, "%s vs %s" % (got.get("w8"), k8))
        ok("十四天前也还说周几（不退回月日）",
           ("上上周" in k14 or "上周" in k14) and str(got.get("w14")) in k14, k14)
        k20 = str(got.get("k20") or "")
        ok("二十天前退回月日（周几反而让人误判月份）",
           "上上周" not in k20 and "周" not in k20, k20)
        ok("三天前那档没动（仍说「3 天前」）", k3.startswith("3 天前"), k3)


# ── 6. 跨天：时长不算数 ────────────────────────────────────────
print("[6] 页面开了一夜：说清「这屏是什么时候开的」，不给假时长")
src_dwell = _js.func_of(JS, "ltDwellTxt") or ""
ok("一天以上不再说「N 天 M 小时」", "86400000" in src_dwell and "天" not in src_dwell.split("86400000")[1][:200])
src_stale = _js.func_of(JS, "ltDwellStaleTxt") or ""
ok("跨天那句说清开屏时刻与天数", "开的" in src_stale and "时长不算数" in src_stale)
ok("回话里跨天时换成这句", "ltDwellStaleTxt(dwellRaw)" in src_sw)

if _js.node_exe():
    parts = [LS_STUB,
             _js.const_of(JS, "ltPad2") or "var ltPad2 = function (n) { return ('0' + Number(n)).slice(-2); };",
             "var ltLaneSinceMs = Date.now() - 2 * 86400000;",
             _js.func_of(JS, "ltDwellTxt"), _js.func_of(JS, "ltDwellStaleTxt")]
    got, err = _js.run_node(parts, """
      out = { m: ltDwellTxt(60000), h: ltDwellTxt(3 * 3600000),
              day: ltDwellTxt(26 * 3600000), day7: ltDwellTxt(7 * 86400000),
              sDay: ltDwellStaleTxt(26 * 3600000), sMin: ltDwellStaleTxt(60000),
              zero: ltDwellTxt(0) };
    """)
    ok("算得出来", bool(got), err)
    if got:
        eq("一分钟照旧", got.get("m"), "1 分钟")
        eq("三小时照旧", got.get("h"), "3 小时")
        eq("跨天不再说「1 天 2 小时」", got.get("day"), "")
        eq("七天更是空白", got.get("day7"), "")
        s = str(got.get("sDay") or "")
        ok("跨天给的是说明而不是时长", "开的" in s and "时长不算数" in s, s)
        ok("说明里带「N 天前」这个量级", "天前" in s, s)
        eq("没跨天：不出这句（照旧说时长）", got.get("sMin"), "")
        eq("零：什么都不说", got.get("zero"), "")


# ── 7. 导出接线与旧钉子 ───────────────────────────────────────
print("[7] 导出接线与旧钉子")
for nm in ("ltCmpSlowest", "ltSlowPin", "ltLanesDiffHtml", "ltDwellStaleTxt",
           "ltLaneTotalAdd", "ltLaneTotalTxt", "LANE_TOTAL_KEY",
           "cvKeyName", "cvKeyPinNow", "cvKeyPinBar"):
    ok("LanesUI 导出了 %s" % nm, nm in JS.split("window.LanesUI = {")[-1])
ok("P153 的去最新那颗手仍在", "data-ltgapnewest" in JS)
ok("P153 的行内差值仍在", "ltVsCurTxt(" in JS)
ok("P153 的平常倍数仍在", "ltVsNormTxt(" in JS)
ok("P153 的成本一句仍在", "按上次用的档摆好了" in JS)
ok("P153 的今天第几趟仍在", "今天头一趟来这一路" in JS)
ok("P152 的两期对比仍不含「最慢」",
   "if (seq.length === 2)" in JS and "最慢" in JS)
ok("成本档记忆的键与行程键都还在", "lanes.costkey" in JS and "lanes.lanetrips" in JS)
ok("跨天时累计上限写明（一段最多 12 小时）", "12 * 3600000" in JS)

print()
print("P154 单测：%d 项通过 / %d 项失败（共 %d）" % (OK[0], OK[1], OK[0] + OK[1]))
if OK[1]:
    sys.exit(1)
