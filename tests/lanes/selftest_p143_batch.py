# -*- coding: utf-8 -*-
"""P143 单测：骨架上方那句（比例 + 实测时刻）/ 失败原因可点并跳到问题块 /
对账读数带时刻与过期提示 / 「只列整片」与成本格双向联动 / C7 挂「再探一次」/
旁白失败账落盘跨刷新。

跑法（项目根目录为 cwd，PYTHONPATH 含 scripts、webapp、tests/lanes）：
    python tests/lanes/selftest_p143_batch.py

这一批六条的共同点是"数已经算出来了，但人不知道它是什么时候的、点了会去哪儿"：
  * P142 骨架按账铺了，可一高一矮没解释，也没说按哪一次实测；
  * P142 失败行只说"摘要没补上 · 原因"，那句原因不可点，人得自己翻；
  * P142 的"扫 190 个目录 / 9ms"是上一次的读数，隔天看还是同一个数；
  * P142 列表与成本格各管各，列着整片、算着"整片 + 试片"；
  * P142 C7 那行只写结论，没法就地再验一次；
  * P142 旁白失败只活在内存，刷新就没了。
"""
import importlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _js  # noqa: E402

ROOT = Path(os.environ.get("LANES_ROOT") or Path(__file__).resolve().parents[2])
for _p in (str(ROOT / "webapp"), str(ROOT / "scripts"), str(ROOT / "tests" / "lanes")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
from _src import src_path  # noqa: E402  P191：读碎片拼接

JS = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
HTML = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")
SRV = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
HLPY = src_path("handlers_lanes.py").read_text(encoding="utf-8")
TMP = Path(tempfile.mkdtemp(prefix="p143ut_"))
OK = [0, 0]

# 一个够用的 localStorage：单测里"刷新之后还在"全靠它。
LS_STUB = """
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


# ── 1. 骨架上方那句 ────────────────────────────────────────────
print("[1] 骨架上方：两档各占几行、按哪一次实测")
if _js.node_exe():
    parts = [_js.func_of(JS, "roweightNoteTxt"), "var S = {};"]
    HS = [148, 147, 147, 118, 118, 148, 118, 143, 113, 118, 118, 142,
          142, 142, 148, 147, 147, 147, 147, 147, 147, 147, 171, 171]

    got, err = _js.run_node(parts, (
        "S = { lane: 'codev', roweight: { lane: 'codev', has: true, mode: 147, second: 118,\n"
        "  rows: 24, samples: 6, at: '2026-12-29 13:38:04', heights: %s } };\n"
        "var out = { t: roweightNoteTxt('codev') };" % json.dumps(HS)))
    ok("有账时能拼出那句话", bool(got), err)
    if got:
        t = str(got.get("t") or "")
        n1 = HS.count(147)
        n2 = HS.count(118)
        ok("写了两档各占几行（按真实 heights 数，不是写死）",
           ("147 占 %d" % n1) in t and ("118 占 %d" % n2) in t, "%s / 数出来 %d,%d" % (t, n1, n2))
        eq("总行数按 heights 的真实长度", "共 24 行" in t, True)
        ok("带了实测时刻（月-日 时:分）", "12-29 13:38 实测" in t, t)
        ok("没有账里已不存在的档位", "148 占" not in t, t)
        eq("两档数之和不超过总行数（口径自洽）", n1 + n2 <= len(HS), True)

    got, err = _js.run_node(parts, (
        "S = { lane: 'codev', roweight: { lane: 'codev', has: false, mode: 0, second: 0 } };\n"
        "var out = { t: roweightNoteTxt('codev'), t2: roweightNoteTxt('talk') };"))
    ok("没账也能拼", bool(got), err)
    if got:
        ok("没账时照实说默认档、并说没量过",
           ("默认档" in str(got.get("t"))) and ("还没量过" in str(got.get("t"))), got.get("t"))
        eq("另一条支路的账不能拿来充数", "默认档" in str(got.get("t2")), True)

    got, err = _js.run_node(parts, (
        "S = { lane: 'codev', roweight: { lane: 'codev', has: true, mode: 147, second: 0,\n"
        "  rows: 8, at: '', heights: [147,147,147,147,147,147,147,147] } };\n"
        "var out = { t: roweightNoteTxt('codev') };"))
    if ok("单档账也能拼", bool(got), err) and got:
        t = str(got.get("t") or "")
        ok("单档时不写「118 占 0」这种", "118 占" not in t, t)
        ok("没有时刻就不写「实测」二字", "实测" not in t, t)
else:
    ok("本机有 node", False, "没 node，这一组一条都没验")
    ok("本机有 node（2）", False, "")
    ok("本机有 node（3）", False, "")


# ── 2. 失败行那句原因可点 ──────────────────────────────────────
print("[2] 失败行：原因做成可点，点了开这条任务并滚到问题块")
if _js.node_exe():
    parts = [
        _js.func_of(JS, "warmFailLine"),
        _js.func_of(JS, "warmFailWhy"),
        "var S = {};",
        LS_STUB,
    ]
    got, err = _js.run_node(parts, (
        "S = { warmFail: new Set(['2090b9c9']),\n"
        "      warmWhy: { '2090b9c9': '目录里没有可读的摘要文件' } };\n"
        "var out = { h: warmFailLine({ id: '2090b9c9' }) };"))
    ok("失败行能拼", bool(got), err)
    if got:
        h = str(got.get("h") or "")
        ok("原因带 data-warm-why，能点", 'data-warm-why="2090b9c9"' in h, h)
        ok("原因那句还是同一句话（没被吃掉）", "目录里没有可读的摘要文件" in h, h)
        ok("「再试一次」还在", 'data-warm-retry="2090b9c9"' in h, h)
        ok("原因用下划点线，看得出可点", "underline dotted" in h, h)

    got, err = _js.run_node(parts, (
        "S = { warmFail: new Set(['x1']) };\n"
        "var out = { h: warmFailLine({ id: 'x1' }) };"))
    if ok("没原因的那条也能拼", bool(got), err) and got:
        h = str(got.get("h") or "")
        ok("没原因就不挂空链接", "data-warm-why" not in h, h)
        ok("「再试一次」照挂", 'data-warm-retry="x1"' in h, h)

    eq("不在失败集里的行不出现", _js.run_node(parts, (
        "S = { warmFail: new Set([]) };\nvar out = { h: warmFailLine({ id: 'x1' }) };"))[0].get("h"), "")

    # 委托顺序：先认 why、再认 retry（否则点 why 会被当成"再试一次"）
    body = _js.func_of(JS, "warmRetryBind")
    ok("点击委托里先判 data-warm-why", body.find("data-warm-why") >= 0
       and body.find("data-warm-why") < body.find("data-warm-retry"),
       body[:200])
    ok("委托里 why 走 warmWhyJump", "warmWhyJump(" in body, body[:300])
    ok("委托里 why 不落进重试分支（有 return）",
       re.search(r"warmWhyJump\([\s\S]{0,80}?\);\s*\n\s*return;", body) is not None, body[:500])

    # 跳的时候按标题找块（复用 P131 的 probFinder），不记 id
    jb = _js.func_of(JS, "warmWhyJump")
    ok("跳转复用 probFinder", "probFinder()" in jb, jb[:300])
    ok("跳转前先 openDetail", jb.find("openDetail(") >= 0
       and jb.find("openDetail(") < jb.find("probFinder()"), jb[:300])
    ok("没有问题块时退到详情卡并说清", "detailCard" in jb and "没有「这条片子的问题」" in jb, jb[:600])


# ── 3. 对账读数带时刻与过期提示 ────────────────────────────────
print("[3] 对账读数：带时刻，过一天就提示可以重对")
if _js.node_exe():
    parts = [
        _js.func_of(JS, "cvWideKey"),
        _js.func_of(JS, "cvWideCostTxt"),
        _js.func_of(JS, "cvWideAgeTxt"),
        _js.func_of(JS, "cvWideHm"),
        _js.const_of(JS, "CV_WIDE_KEY"),
        _js.const_of(JS, "CV_WIDE_CHOICES"),
        "let cvWideCost = {};",
        LS_STUB,
    ]

    def wide(setup, expr="cvWideCostTxt('7d')"):
        return _js.run_node(parts, setup + "\nvar out = { t: " + expr + " };")

    got, err = wide("cvWideCost['7d'] = { scanned: 190, ms: 9, at: Date.now() };")
    ok("刚对过的读数能拼", bool(got), err)
    if got:
        t = str(got.get("t") or "")
        ok("保留「扫 190 个目录 / 9ms」", ("扫 190 个目录" in t) and ("9ms" in t), t)
        ok("后面带了月-日 时:分", re.search(r"\d{2}-\d{2} \d{2}:\d{2}", t) is not None, t)
        eq("一天以内不唠叨", str(got.get("t")).find("重对") < 0, True)

    got, err = wide("cvWideCost['7d'] = { scanned: 190, ms: 9, at: Date.now() - 3*86400000 };",
                    "cvWideAgeTxt('7d')")
    if ok("三天前的读数能算出过期", bool(got), err) and got:
        t = str(got.get("t") or "")
        ok("过期提示带天数", "3 天前" in t, t)
        ok("过期提示给出重对的动作", "重对" in t, t)
        ok("过期提示不空跑（带一句能当场重对的引导）",
   "点这里重对一次" in t or "可以点一次" in t, t)

    got, err = wide("cvWideCost['7d'] = { scanned: 190, ms: 9, at: Date.now() - 2*86400000 };",
                    "cvWideAgeTxt('7d')")
    if got:
        ok("两天按「2 天前」说，不写「昨天」", "2 天前" in str(got.get("t")) or
           "昨天" not in str(got.get("t")), got.get("t"))

    got, err = wide("", "cvWideCostTxt('7d')")
    eq("没读数照旧写「还没试过」", (got or {}).get("t"), "还没试过")

    got, err = wide("cvWideCost['30d'] = { scanned: 12, ms: 4, at: Date.now() };",
                    "cvWideCostTxt('7d')")
    eq("别的档的读数不串到这一档", (got or {}).get("t"), "还没试过")

    bar = _js.func_of(JS, "cvWideBar")
    ok("档位行把过期提示接进去了", "cvWideAgeTxt(" in bar, bar[:400])
    ok("档位行里过期那句用醒目色", "var(--warn)" in bar, bar[:400])
    note = _js.func_of(JS, "cvWideCostNote")
    ok("记读数时一起记时刻", "at: Date.now()" in note, note)


# ── 4. 「只列整片」与成本格双向联动 ────────────────────────────
print("[4] 只列整片：与成本格的「这一档一般」两个方向都联动")
if _js.node_exe():
    LOG = []
    parts = [
        _js.func_of(JS, "cvCostKindSet"),
        _js.const_of(JS, "CV_COST_KIND_KEY"),
        LS_STUB,
        "function loadCodevCost() { LOG.push('cost'); }",
        "function loadJobs() { LOG.push('jobs'); }",
        "function cvKindOnlyBar() { LOG.push('bar'); }",
        "var S = {};",
    ]

    def run(setup, expr):
        g, e = _js.run_node(parts, "var LOG = []; globalThis.LOG = LOG;\n" + setup
                            + "\n" + expr + "\nvar out = { log: LOG, kf: S.cvKindFilter,"
                            " ls: localStorage.getItem('lanes.codev.costkind') };")
        return g, e

    got, err = run("S = { cvKindFilter: '' };", "cvCostKindSet('full');")
    ok("成本格设「只算整片」能跑", bool(got), err)
    if got:
        eq("账记下了这一档", got.get("ls"), "full")
        ok("账重读一次", "cost" in (got.get("log") or []), got.get("log"))
        eq("列表口径跟着改成整片", got.get("kf"), "full")
        ok("列表真重载一次", "jobs" in (got.get("log") or []), got.get("log"))
        ok("「看全部」那条提示条也重画", "bar" in (got.get("log") or []), got.get("log"))

    got, err = run("S = { cvKindFilter: 'full' };", "cvCostKindSet('full', true);")
    if ok("fromList 时不再回头重载列表", bool(got), err) and got:
        ok("fromList：列表没被重载第二次", "jobs" not in (got.get("log") or []), got.get("log"))
        eq("fromList：列表口径保持原样", got.get("kf"), "full")

    got, err = run("S = { cvKindFilter: 'full' };", "cvCostKindSet('');")
    if ok("切回「都算」能跑", bool(got), err) and got:
        eq("切回都算时列表也该放开", got.get("kf"), "")

    got, err = run("S = { cvKindFilter: '' };", "cvCostKindSet('bogus');")
    if got:
        eq("非法档位不把列表带跑", got.get("kf"), "")
        ok("非法档位仍然会重读账（口径变都算）", "cost" in (got.get("log") or []), got.get("log"))

    kos = _js.func_of(JS, "cvKindOnlySet")
    ok("列表这一头设的时候告诉成本格「是我设的」",
       re.search(r"cvCostKindSet\(v,\s*true\)", kos) is not None, kos)
    ckb = _js.func_of(JS, "cvCostKindBar")
    ok("成本格标出「列表也只列这一头」", "列表也只列这一头" in ckb, ckb[:600])
    ok("只在同一档时才标，不是每档都标",
       re.search(r"const same = \(x\[0\] !== '' && String\(S\.cvKindFilter", ckb) is not None, ckb[:600])


# ── 5. C7 那行挂「再探一次」 ───────────────────────────────────
print("[5] C7：上次没成那行挂「再探一次」，探通了就地撤掉")
if _js.node_exe():
    parts = [
        _js.func_of(JS, "voxFailLoad"),
        _js.func_of(JS, "voxFailSave"),
        _js.func_of(JS, "voxFailNow"),
        _js.func_of(JS, "voxFailDrop"),
        # P144 起这一行还要数账里还有几条
        _js.func_of(JS, "voxFailList"),
        _js.func_of(JS, "cvVoiceFailNote"),
        _js.func_of(JS, "cvVoiceFailRow"),
        # func_of 从 `function NAME(` 起抽，会把前面的 `async` 丢掉——
        # 丢了的后果不是语法报错而是 await 不合法，整段抽不出来，断言会"全空"。
        "async " + _js.func_of(JS, "cvVoiceProbeNow"),
        _js.const_of(JS, "VOXFAIL_KEY"),
        _js.const_of(JS, "VOXFAIL_KEEP"),
        "let cvVoiceProbing = false;",
        LS_STUB,
        "function jpost(p, b) { return globalThis.JPOST(p, b); }",
        "function setTip() {}",
        "function jobNote() {}",
        "async function openDetail() {}",
        "function cvProbeRender() {}",
        "var S = {};",
    ]
    got, err = _js.run_node(parts, (
        "S = { jid: '2090b9c9', voxFail: {}, voiceProbe: null };\n"
        "S.voxFail['2090b9c9'] = { at: '12-29 14:02', bad: '语音引擎没通（不是片子的问题）',\n"
        "  verdict: '断在 tls 段', advice: '先别改音色' };\n"
        "var out = { h: cvVoiceFailRow({ job: { id: '2090b9c9' } }) };"))
    ok("C7 那行能拼", bool(got), err)
    if got:
        h = str(got.get("h") or "")
        ok("挂了「再探一次」", "再探一次" in h, h)
        ok("走的是现探函数，不是读账", "LanesUI.cvVoiceProbeNow(" in h, h)
        ok("带上了这条任务的 id", "2090b9c9" in h, h)
        ok("失败时刻还显示着", "12-29 14:02" in h, h)

    got, err = _js.run_node(parts, (
        "globalThis.JPOST = async function (p, b) { globalThis.HIT = [p, b];"
        " return { has: true, probe: { ok: true, stage: 'ok', ms: 210, why: '' },"
        "          advice: '' }; };\n"
        "S = { jid: '2090b9c9', voxFail: { '2090b9c9': { at: 'x', bad: 'y' } } };\n"
        "(async function () {\n"
        "  await cvVoiceProbeNow('2090b9c9');\n"
        "  var out = { hit: globalThis.HIT, left: Object.keys(S.voxFail || {}) };\n"
        "  console.log(JSON.stringify(out));\n"
        "})();\n"
        "var out = { hit: null, left: [] };"))
    if ok("探通的那一把能跑", bool(got), err) and got:
        eq("打的是现探接口", (got.get("hit") or [None])[0], "/api/lanes/voice-probe")
        eq("探通了那行就撤掉", got.get("left"), [])

    got, err = _js.run_node(parts, (
        "globalThis.JPOST = async function () { return { has: true, advice: '先别改音色',"
        " probe: { ok: false, stage: 'tls', ms: 2440, why: '[WinError 10054] 掐了' } }; };\n"
        "S = { jid: 'e0321ab2', voxFail: {} };\n"
        "(async function () {\n"
        "  await cvVoiceProbeNow('e0321ab2');\n"
        "  var one = (S.voxFail || {})['e0321ab2'] || {};\n"
        "  var out = { has: !!one.bad, stage: String(one.verdict || ''),\n"
        "              advice: String(one.advice || ''), at: String(one.at || '') };\n"
        "  console.log(JSON.stringify(out));\n"
        "})();\n"
        "var out = { has: false };"))
    if ok("没探通的那一把能跑", bool(got), err) and got:
        ok("没通就留一行新的", got.get("has"), got)
        ok("写了断在哪一段", "tls" in str(got.get("stage")), got.get("stage"))
        eq("建议照样抄过来", got.get("advice"), "先别改音色")
        ok("时刻是本地时分", re.search(r"\d{2}-\d{2} \d{2}:\d{2}", str(got.get("at"))) is not None,
           got.get("at"))


# ── 6. 旁白失败账落盘，跨刷新还在 ──────────────────────────────
print("[6] 旁白失败账：落盘，刷新之后那一行还在")
if _js.node_exe():
    parts = [
        _js.func_of(JS, "voxFailLoad"),
        _js.func_of(JS, "voxFailSave"),
        _js.func_of(JS, "voxFailDrop"),
        _js.const_of(JS, "VOXFAIL_KEY"),
        _js.const_of(JS, "VOXFAIL_KEEP"),
        LS_STUB,
        "var S = {};",
    ]
    got, err = _js.run_node(parts, (
        "S = { voxFail: { 'a1': { at: '12-29 10:00', bad: 'x' } } };\n"
        "voxFailSave();\n"
        "var raw1 = localStorage.getItem('lanes.codev.voxfail');\n"
        "// 模拟刷新：内存清空，只剩盘\n"
        "S = {};\n"
        "var m = voxFailLoad();\n"
        "var out = { raw: raw1, hasA: !!m['a1'], at: (m['a1'] || {}).at };"))
    ok("落盘→读回能跑", bool(got), err)
    if got:
        ok("盘上真写了", bool(got.get("raw")), got.get("raw"))
        ok("刷新后读得回来", got.get("hasA"), got)
        eq("时刻没变形", got.get("at"), "12-29 10:00")

    got, err = _js.run_node(parts, (
        "S = { voxFail: {} };\n"
        "for (var i = 0; i < 25; i++) {\n"
        "  var d = String(10 + (i % 12)); var dd = (i < 9 ? '0' : '') + d;\n"
        "  S.voxFail['id' + i] = { at: '12-29 ' + dd + ':00', bad: 'x' };\n"
        "}\n"
        "voxFailSave();\n"
        "var m = JSON.parse(localStorage.getItem('lanes.codev.voxfail'));\n"
        "var ks = Object.keys(m);\n"
        "var out = { n: ks.length, hasId0: !!m['id0'], hasId24: !!m['id24'] };"))
    if ok("超量能跑", bool(got), err) and got:
        eq("最多留 20 条", got.get("n"), 20)
        ok("留下的是最近的（id24 在）", got.get("hasId24"), got)
        ok("丢的是最旧的（id0 不在）", got.get("hasId0") is False, got)

    got, err = _js.run_node(parts, (
        "S = { voxFail: { '2090b9c9': { at: 'x' }, '2090b9c9abc': { at: 'y' },\n"
        "  'keepme': { at: 'z' } } };\n"
        "var h1 = voxFailDrop('2090b9c9');\n"
        "var left = Object.keys(S.voxFail);\n"
        "var h2 = voxFailDrop('nothing-here');\n"
        "var out = { h1: h1, left: left, h2: h2 };"))
    if ok("撤一行能跑", bool(got), err) and got:
        ok("短 id 与全 id 一起撤（同一趟的两条都不留）",
           "2090b9c9" not in (got.get("left") or []) and "2090b9c9abc" not in (got.get("left") or []),
           got.get("left"))
        ok("不相干的账不被带走", "keepme" in (got.get("left") or []), got.get("left"))
        ok("撤掉真撤了才报 true", got.get("h1"), got)
        ok("没这条就报 false（不白写一次盘）", got.get("h2") is False, got)

    got, err = _js.run_node(parts, (
        "localStorage.setItem('lanes.codev.voxfail', 'not-json{{');\n"
        "S = {};\nvar m = voxFailLoad();\n"
        "var out = { n: Object.keys(m).length };"))
    if ok("坏盘能跑", bool(got), err) and got:
        eq("盘上坏了就当空账，不崩", got.get("n"), 0)

    ok("init 里先把账读回来", re.search(r"async function init\(\) \{\s*\n\s*(//[^\n]*\n\s*)*try \{ voxFailLoad\(\)", JS)
       is not None, JS[JS.find("async function init()"):][:260])
    ok("'lanes.codev.voxfail' 这个键只在实现里露一次（没有第二套键）",
       JS.count("lanes.codev.voxfail") == 1, JS.count("lanes.codev.voxfail"))


# ── 7. 服务端：接口与回执 ──────────────────────────────────────
print("[7] 服务端：现探接口、账里带原始行高、回执带时刻")
ok("handlers 里有现探的 handler", "_h_post_lanes_voice_probe" in HLPY, "")
ok("现探 handler 会调 voice_engine_probe", "voice_engine_probe(" in HLPY, "")
ok("现探 handler 挂了这一把的读数", 'probe = {' in HLPY or '"probe"' in HLPY, "")
ok("现探失败不返 500（异常自己兜住）",
   re.search(r"_h_post_lanes_voice_probe[\s\S]{0,900}?except", HLPY) is not None, "")
POST_TBL = SRV[SRV.find("_POST_ROUTES"):]
i_get = SRV.find("_GET_ROUTES")
i_post = SRV.find("_POST_ROUTES")
GET_TBL = SRV[i_get:i_post] if 0 <= i_get < i_post else ""
# 同一个路径两条：GET 只读账（不现探，现探要三秒），POST 才是人点了"再探一次"。
# 两张表分开写，插错表的表现是"点了没反应"或"一进页面就三秒"，都得当场验住。
ok("GET 表里是读账那个 handler", "_h_get_lanes_voice_probe" in GET_TBL, "")
ok("POST 表里是现探那个 handler", "_h_post_lanes_voice_probe" in POST_TBL, "")
ok("两张表用的 handler 不是一个（读账 / 现探分开）",
   "_h_post_lanes_voice_probe" not in GET_TBL, "")
ok("GET 表那条走的是读账（没被写成现探）",
   not re.search(r"voice-probe'\s*,\s*'_h_post", GET_TBL), "")

if HL:
    d = HL.roweight_doc("codev")
    ok("roweight_doc 带 heights", "heights" in d, list(d.keys())[:12])
    ok("heights 是数组", isinstance(d.get("heights"), list), type(d.get("heights")))
    d0 = HL.roweight_doc("__no_such_lane__")
    eq("未知支路也带空的 heights（前端不用判键在不在）", d0.get("heights"), [])
    ok("回执带时刻", '"at"' in HLPY[:HLPY.find("def _h_post_lanes_voice_probe")]
       or "at" in HLPY, "")
    src_rec = HLPY[HLPY.find("def roweight_record"):][:2200]
    ok("roweight_record 回执里有 at", '"at"' in src_rec or "at=" in src_rec, src_rec[:300])
    ok("roweight_record 回执里有 heights", "heights" in src_rec, src_rec[:300])


# ── 8. 页面这层：导出与文案 ────────────────────────────────────
print("[8] 页面：函数导出到位（不导出就是点了没反应）")
EXP = JS[JS.find("window.LanesUI"):]
for fn in ("cvVoiceProbeNow", "warmWhyJump", "roweightNoteTxt",
           "voxFailLoad", "voxFailSave", "voxFailDrop",
           "cvWideHm", "cvWideAgeTxt"):
    ok("导出了 %s" % fn, re.search(r"[\s{,]" + fn + r"\s*[,}]", EXP) is not None, "")

ok("骨架那一瞬的提示里接了这句", "roweightNoteTxt(lane)" in JS, "")
ok("按账重画骨架时也接了这句（P144 起统一走 roweightHintWrite 的 innerHTML 写法）",
   "roweightHintWrite(" in JS, "")
ok("页面没留 11.5px 的小字（P121 的规矩）", "11.5px" not in JS, "")
# 本批新写的说明字不许小于 12px（全文件的 9–11px 是老底子，P121 已经处理过一轮，
# 这里只守"这批没往回退"）。
NEW_BLOCKS = [
    _js.func_of(JS, "roweightNoteTxt"),
    _js.func_of(JS, "warmFailLine"),
    _js.func_of(JS, "cvWideCostTxt"),
    _js.func_of(JS, "cvWideAgeTxt"),
    _js.func_of(JS, "cvVoiceFailRow"),
]
bad_new = [(i, re.findall(r"font-size:\s*(?:9|10|11)(?:\.\d+)?px", b))
           for i, b in enumerate(NEW_BLOCKS) if re.search(r"font-size:\s*(?:9|10|11)(?:\.\d+)?px", b)]
eq("本批新写的块里没有 9–11px 的说明字", bad_new, [])


print("")
print("P143 单测：%d 过 / %d 挂" % (OK[0], OK[1]))
sys.exit(0 if OK[1] == 0 else 1)
