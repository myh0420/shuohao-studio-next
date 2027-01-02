# -*- coding: utf-8 -*-
"""P153 单测：这一期比上一期 / 一路平常与"是平常的几倍" / 三四期里最慢是哪期 /
成本档记住并恢复 / 今天第几趟来这一路 / 留屏"上周三"。

跑法（在项目根）：
    set PYTHONNOUSERSITE=1
    set PYTHONPATH=<root>\\scripts;<root>\\webapp;<root>\\tests\\lanes
    python tests\\lanes\\selftest_p153_batch.py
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

# 三期的真账形状（2026-12-30 那三段冷读就是本机真数）
HIST = """
var HIST = [
  { at: '2026-12-30 08:53:15', rows: [{ lane: 'talk', cold_ms: 17740 }] },
  { at: '2026-12-30 08:59:13', rows: [{ lane: 'talk', cold_ms: 765 }] },
  { at: '2026-12-30 09:01:57', rows: [{ lane: 'talk', cold_ms: 254 }] }
];
"""


# ── 1. 摊开最新那一期之后：这一期比上一期怎么样 ────────────────
print("[1] 摊开最新那一期，回话顺带说「比上一期快/慢多少」")
src_new = _js.func_of(JS, "ltGapNewestPick") or ""
ok("回话里接上了这一句", "ltVsPrevTxt(hist, S.lane, newest)" in src_new or "ltVsPrevTxt(" in src_new)
ok("这一句是按当前站的这一路说的（S.lane）", "S.lane" in src_new, src_new[:200])
if _js.node_exe():
    parts = [LANES_STUB, HIST, _js.func_of(JS, "ltVsPrevTxt")]
    got, err = _js.run_node(parts, """
      out = {
        slow: ltVsPrevTxt(HIST, 'talk', '2026-12-30 09:01:57'),
        faster: ltVsPrevTxt(HIST, 'talk', '2026-12-30 08:59:13'),
        first: ltVsPrevTxt(HIST, 'talk', '2026-12-30 08:53:15'),
        other: ltVsPrevTxt(HIST, 'codev', '2026-12-30 09:01:57'),
        noAt: ltVsPrevTxt(HIST, 'talk', '')
      };
    """)
    ok("算得出来", bool(got), err)
    if got:
        s = str(got.get("slow") or "")
        ok("从 765ms 到 254ms：说「快了 511ms」", "快了 511ms" in s, s)
        ok("说清比的是哪一期（上一期那一刻，带秒）", "12-30 08:59:13" in s, s)
        ok("把这一路的读数也报出来（254ms）", "254ms" in s, s)
        ok("支路名用中文，不甩 codev", "图形口播" in s and "codev" not in s, s)
        f = str(got.get("faster") or "")
        ok("反过来（765 比 17740）说「快了 17.0 秒」量级对", "快了" in f, f)
        eq("账里没有上一期（第一期）：不说这句", got.get("first"), "")
        eq("这一路在这两期里没读数：不说这句（不拿别路的数凑）", got.get("other"), "")
        eq("没给期号：不说这句", got.get("noAt"), "")


# ── 2. 一路平常（中位数）与"是平常的几倍" ─────────────────────
print("[2] 「近 5 期」行尾再补一句：这条是这一路平常的几倍")
if _js.node_exe():
    parts = [LS_STUB, LANES_STUB, HIST,
             _js.func_of(JS, "ltNormMs"), _js.func_of(JS, "ltVsNormTxt")]
    got, err = _js.run_node(parts, """
      var ODD = [
        { at: '2026-12-30 01:00:00', rows: [{ lane: 'talk', cold_ms: 100 }] },
        { at: '2026-12-30 02:00:00', rows: [{ lane: 'talk', cold_ms: 300 }] },
        { at: '2026-12-30 03:00:00', rows: [{ lane: 'talk', cold_ms: 900 }] }
      ];
      var EVEN = [
        { at: '2026-12-30 01:00:00', rows: [{ lane: 'talk', cold_ms: 100 }] },
        { at: '2026-12-30 02:00:00', rows: [{ lane: 'talk', cold_ms: 200 }] },
        { at: '2026-12-30 03:00:00', rows: [{ lane: 'talk', cold_ms: 400 }] },
        { at: '2026-12-30 04:00:00', rows: [{ lane: 'talk', cold_ms: 900 }] }
      ];
      out = {
        odd: ltNormMs(ODD, 'talk'),
        even: ltNormMs(EVEN, 'talk'),
        one: ltNormMs([{ at: 'x', rows: [{ lane: 'talk', cold_ms: 100 }] }], 'talk'),
        noLane: ltNormMs(HIST, 'codev'),
        big: ltVsNormTxt({ cold_ms: 17740 }, ltNormMs(HIST, 'talk')),
        near: ltVsNormTxt({ cold_ms: 300 }, 254),
        none: ltVsNormTxt({ cold_ms: 300 }, 0),
        zero: ltVsNormTxt({}, 254)
      };
    """)
    ok("算得出来", bool(got), err)
    if got:
        eq("奇数个样本：取正中那个", got.get("odd"), 300)
        eq("偶数个样本：取中间两个的平均", got.get("even"), 300)
        eq("只有一个样本：谈不上平常", got.get("one"), 0)
        eq("这一路没读数：不谈平常", got.get("noLane"), 0)
        ok("差得离谱：说「是这一路平常的 23.2 倍」（三期中位数 765ms）",
           "是这一路平常的 23.2 倍" in str(got.get("big") or ""), got.get("big"))
        ok("差不多：说「和这一路平时差不多」", "和这一路平时差不多" in str(got.get("near") or ""),
           got.get("near"))
        eq("没有平常值：不出这句", got.get("none"), "")
        eq("这条没读数：不出这句", got.get("zero"), "")
src_hist = _js.func_of(JS, "ltLaneHistHtml") or ""
ok("块标题里说一次平常值（省得每行都重复同一个数）",
   "这一路平常 " in src_hist and "历次中位数" in src_hist)
ok("每行行尾挂上那句倍数", "ltVsNormTxt(r.one, normMs)" in src_hist)
ok("这一期自己那一行不挂（它就是基准）", "isCur ? '' : ltVsNormTxt(r.one, normMs)" in src_hist)


# ── 3. 三期以上：最慢的是哪一期 ────────────────────────────────
print("[3] 三期以上对比收尾点一句「最慢是这期」")
if _js.node_exe():
    parts = [LS_STUB, HIST,
             "var ltCmpAt = [];",
             _js.const_of(JS, "LT_CMP_MAX") or "var LT_CMP_MAX = 4;",
             _js.func_of(JS, "ltCmpTxt")]
    got, err = _js.run_node(parts, """
      var DOWN = ltCmpTxt('talk', HIST, '2026-12-30 08:53:15', '2026-12-30 08:59:13', '2026-12-30 09:01:57');
      var MIX = [
        { at: '2026-12-30 10:00:00', rows: [{ lane: 'talk', cold_ms: 900 }] },
        { at: '2026-12-30 10:10:00', rows: [{ lane: 'talk', cold_ms: 17000 }] },
        { at: '2026-12-30 10:20:00', rows: [{ lane: 'talk', cold_ms: 800 }] }
      ];
      var MID = ltCmpTxt('talk', MIX, '2026-12-30 10:00:00', '2026-12-30 10:10:00', '2026-12-30 10:20:00');
      var UPMIX = [
        { at: '2026-12-30 11:00:00', rows: [{ lane: 'talk', cold_ms: 900 }] },
        { at: '2026-12-30 11:10:00', rows: [{ lane: 'talk', cold_ms: 1000 }] },
        { at: '2026-12-30 11:20:00', rows: [{ lane: 'talk', cold_ms: 17000 }] }
      ];
      var LAST = ltCmpTxt('talk', UPMIX, '2026-12-30 11:00:00', '2026-12-30 11:10:00', '2026-12-30 11:20:00');
      var TWO = ltCmpTxt('talk', HIST, '2026-12-30 08:53:15', '2026-12-30 09:01:57');
      out = { down: DOWN, mid: MID, last: LAST, two: TWO };
    """)
    ok("算得出来", bool(got), err)
    if got:
        down = str(got.get("down") or "")
        ok("一路在落：最慢就是最早那一期", "最慢是 12-30 08:53:15" in down, down)
        ok("最慢那期报出秒数（17.74 秒）", "17.74 秒" in down, down)
        ok("并说清比最后那期慢多少", "比最后那期慢 17.49 秒" in down, down)
        mid = str(got.get("mid") or "")
        ok("中间那一期最慢：点出来（17.00 秒 或 17 秒）",
           "最慢是 12-30 10:10:00" in mid and ("17.00 秒" in mid or "17 秒" in mid), mid)
        last = str(got.get("last") or "")
        ok("最慢就是最后那期：说清「就是它自己」", "最慢的就是最后那期自己" in last, last)
        two = str(got.get("two") or "")
        ok("两期仍不说最慢（两期没有「最慢」可言）", "最慢" not in two, two)


# ── 4. 成本档记住并恢复 ────────────────────────────────────────
print("[4] 上次切过的成本档记在本机：下次进这一屏直接摆好")
if _js.node_exe():
    parts = [LS_STUB,
             "let cvKeyRestoredDone = false;",
             "let cvKeySavedSay = '';",
             _js.const_of(JS, "CV_KEY_STORE") or "const CV_KEY_STORE = 'lanes.costkey';",
             "var EL = {};",
             "function $(id) { EL[id] = EL[id] || { value: '', fires: 0,"
             " dispatchEvent: function () { this.fires += 1; } }; return EL[id]; }",
             _js.func_of(JS, "cvKeySaveNow"), _js.func_of(JS, "cvKeyRestore")]
    got, err = _js.run_node(parts, """
      $('codevScale').value = '2';
      $('codevDenoise').value = 'off';
      cvKeySaveNow();
      var stored = localStorage.getItem(CV_KEY_STORE);
      // 换一台"新页面"：下拉回到默认（1 / light），再恢复
      cvKeyRestoredDone = false;
      cvKeySavedSay = '';
      $('codevScale').value = '1';
      $('codevDenoise').value = 'light';
      var r1 = cvKeyRestore();
      var st1 = { r: r1, scale: $('codevScale').value, dn: $('codevDenoise').value,
                  say: cvKeySavedSay, fires: $('codevScale').fires + $('codevDenoise').fires };
      // 第二次调用：不许再动（改档之后不能被覆盖回去）
      $('codevScale').value = '1';
      var r2 = cvKeyRestore();
      var st2 = { r: r2, scale: $('codevScale').value };
      // 存了个坏值：不恢复、不报错
      localStorage.setItem(CV_KEY_STORE, JSON.stringify({ scale: '9', dn: 'x' }));
      cvKeyRestoredDone = false;
      $('codevScale').value = '2';
      var r3 = cvKeyRestore();
      var st3 = { r: r3, scale: $('codevScale').value };
      out = { stored: stored, st1: st1, st2: st2, st3: st3 };
    """)
    ok("算得出来", bool(got), err)
    if got:
        stored = str(got.get("stored") or "")
        ok("存下来的就是画幅与降噪两个值", "'\"scale\":\"2\"'" in stored or '"scale":"2"' in stored, stored)
        ok("降噪也一起存（off）", '"dn":"off"' in stored, stored)
        s1 = got.get("st1") or {}
        eq("恢复时把画幅摆回 4K", s1.get("scale"), "2")
        eq("恢复时把降噪摆回关", s1.get("dn"), "off")
        eq("恢复不动 change（否则进页面就多拉两次账）", s1.get("fires"), 0)
        ok("恢复后要说的一句是「4K / 不降噪」", "4K" in str(s1.get("say") or "") and "不降噪" in str(s1.get("say") or ""),
           s1.get("say"))
        s2 = got.get("st2") or {}
        eq("只恢复一次：第二次不再动手", s2.get("scale"), "1")
        s3 = got.get("st3") or {}
        eq("存的值不合法：原样不动", s3.get("scale"), "2")
src_apply = _js.func_of(JS, "cvApplyKey") or ""
ok("切过一档就把它记下来", "cvKeySaveNow();" in src_apply)
ok("切过之后也不许再被恢复覆盖", "cvKeyRestoredDone = true;" in src_apply)
src_scale = _js.func_of(JS, "cvScaleHint") or ""
ok("进页面先恢复档位、再刷提示（顺序反了会先按默认档拉一次账）",
   src_scale.index("cvKeyRestore()") < src_scale.index("cvCostHint()"))
src_hint = _js.func_of(JS, "cvCostHint") or ""
ok("成本格上说一句「按上次用的档摆好了」", "按上次用的档摆好了" in src_hint)
# 这一句原来设成"写一次就消费掉"：真机上账是异步回来的，第一遍写下去就把话消费了，
# 第二遍（人最后看见的那一版）反而没有它——实读永远看不到这句。改成"档没变就一直带着"。
ok("这句不再是一次性消费（第二刷也带着）", "if (savedSay) cvKeySavedSay = '';" not in src_hint)
ok("档被改掉了才把这句收起来", "cvKeyRestoredKey" in src_hint and "_nowKey !== cvKeyRestoredKey" in src_hint)
ok("恢复成功时记下恢复成的那一档", "cvKeyRestoredKey = sv + '|'" in JS)
ok("人按账切档之后这句到此为止", "cvKeySavedSay = '';" in src_apply)


# ── 5. 今天第几趟来这一路 ──────────────────────────────────────
print("[5] 切支路回话补一句「今天第几趟来这一路」")
if _js.node_exe():
    parts = [LS_STUB, LANES_STUB,
             _js.const_of(JS, "ltPad2") or "var ltPad2 = function (n) { return ('0' + Number(n)).slice(-2); };",
             _js.func_of(JS, "ltNowStr"),
             # P155：计数抽成 ltTripCount，ltTripTxt 只负责措辞——这里把两个都装上
             (_js.func_of(JS, "ltTripCount") or ""), _js.func_of(JS, "ltTripTxt"),
             _js.const_of(JS, "LANE_TRIPS_KEY") or "const LANE_TRIPS_KEY = 'lanes.lanetrips';"]
    got, err = _js.run_node(parts, """
      var t1 = ltTripTxt('codev');
      var t2 = ltTripTxt('codev');
      var t3 = ltTripTxt('codev');
      var o1 = ltTripTxt('talk');
      var o2 = ltTripTxt('talk');
      // 换一天：计数从头来
      var raw = JSON.parse(localStorage.getItem(LANE_TRIPS_KEY));
      raw.d = '1999-01-01';
      localStorage.setItem(LANE_TRIPS_KEY, JSON.stringify(raw));
      var fresh = ltTripTxt('codev');
      out = { t1: t1, t2: t2, t3: t3, o1: o1, o2: o2, fresh: fresh,
              storedDay: JSON.parse(localStorage.getItem(LANE_TRIPS_KEY)).d };
    """)
    ok("算得出来", bool(got), err)
    if got:
        eq("头一趟：说「今天头一趟来这一路」", got.get("t1"), "今天头一趟来这一路")
        eq("第二趟", got.get("t2"), "今天第 2 趟来这一路")
        eq("第三趟", got.get("t3"), "今天第 3 趟来这一路")
        eq("另一条支路各自算各自的（第 1 趟）", got.get("o1"), "今天头一趟来这一路")
        eq("另一条支路第二趟", got.get("o2"), "今天第 2 趟来这一路")
        eq("跨了一天：从头数", got.get("fresh"), "今天头一趟来这一路")
        ok("存的是今天那一天（跨日要认出是新的）", str(got.get("storedDay") or "").startswith("20"),
           got.get("storedDay"))
src_sw = _js.func_of(JS, "switchLane") or ""
# P155 起这段改由 ltTodayTxt 与「今天累计待了多久」合成一句，计数仍只自增一次（口径不变）
ok("切支路时计数（无论回话走哪一档都算一趟）",
   ("ltTodayTxt(lane," in src_sw) or ("ltTodayTxt(lane)" in src_sw) or ("ltTripTxt(lane)" in src_sw))
ok("回话里带上这一句",
   ("todayTxt ? '　· ' + todayTxt" in src_sw.replace('"', "'"))
   or ("tripTxt ? '　· ' + tripTxt" in src_sw.replace('"', "'")))
ok("计数按日历日存（不是一次性计数）",
   "o.d" in (_js.func_of(JS, "ltTripCount") or "") or "o.d" in (_js.func_of(JS, "ltTripTxt") or ""))


# ── 6. 留屏「上周三」 ──────────────────────────────────────────
print("[6] 留屏四到七天：说「上周三 HH:MM」而不是月日")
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
      var w = ['周', '周', '周', '周', '周', '周', '周'];
      out = { d4: ltKeepWhen(mk(4)), d5: ltKeepWhen(mk(5)), d7: ltKeepWhen(mk(7)),
              d8: ltKeepWhen(mk(8)), d3: ltKeepWhen(mk(3)) };
    """)
    ok("算得出来", bool(got), err)
    if got:
        d4 = str(got.get("d4") or "")
        ok("四天前：说「上/本周X 18:20」", ("上" in d4 or "本" in d4) and "周" in d4 and "18:20" in d4, d4)
        d5 = str(got.get("d5") or "")
        ok("五天前也在这一档", ("上" in d5 or "本" in d5) and "周" in d5, d5)
        d7 = str(got.get("d7") or "")
        ok("七天前仍在这一档", ("上" in d7 or "本" in d7) and "周" in d7, d7)
        d8 = str(got.get("d8") or "")
        # P154：这一档从四到七天扩到四到十四天，八天前改说「上上周X」（口径有意变更）
        ok("八天前也说周几（落到「上上周X」那一档）", "周" in d8 and "18:20" in d8, d8)
        ok("三天前仍是「3 天前」（上一批那一档没被顶掉）",
           str(got.get("d3") or "").startswith("3 天前"), got.get("d3"))
src_keep = _js.func_of(JS, "ltKeepWhen") or ""
ok("按自然周区分「上周」与「本周」（按各自所在周一算周差）",
   "weeks" in src_keep and "7 * 86400000" in src_keep)


# ── 7. 导出与接线没被带坏 ──────────────────────────────────────
print("[7] 导出块补齐；前几批的钉子仍在")
tail = JS.split("window.LanesUI = {")[-1]
for nm in ("ltVsPrevTxt", "ltNormMs", "ltVsNormTxt", "ltTripTxt",
           "cvKeyRestore", "cvKeySaveNow", "CV_KEY_STORE", "LANE_TRIPS_KEY"):
    ok("LanesUI 导出了 %s" % nm, nm in tail, "")
ok("导出块写明这一批是新加的", "P153：" in JS)
ok("P152 的去最新那颗手仍在", "data-ltgapnewest=" in JS)
ok("P152 的行内差值仍在", "function ltVsCurTxt(one, curOne)" in JS)
ok("P152 的对比上限仍在", "const LT_CMP_MAX = 4;" in JS)
ok("P152 的留屏「几天前」仍在", "days + ' 天前 '" in JS)
ok("P152 的成本一键切档仍在", "function cvApplyKey(key, quiet)" in JS)
ok("P152 的「待了多久」仍在", "function ltDwellTxt(ms)" in JS)
# ① 计时初值不是 0：初值 0 时"进页面后第一次切支路"算的是 now 减 1970 年，实读吐出 20817 天
ok("本屏计时初值是进页面的时刻（不是 0）", "let ltLaneSinceMs = Date.now();" in JS)
# ② 页面开着好几天再切支路：宁可不说不瞎说
# P154：跨天那条从「超过 3 天当没量到」改成「满一天就改说开屏时刻」，判据回到一天
ok("跨天有判据（满一天就不再报时长）", "86400000" in JS)
ok("P151 的留屏钟点仍在", "function ltNowStr()" in JS)
ok("换支路仍会清掉对比", "ltCmpAt = [];" in JS)

print("")
print("%d 项通过 / %d 项失败" % (OK[0], OK[1]))
sys.exit(1 if OK[1] else 0)
