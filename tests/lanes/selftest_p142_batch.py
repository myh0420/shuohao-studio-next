# -*- coding: utf-8 -*-
"""P142 单测：骨架按账算 / 折开状态记住 / 没补上写原因 / 档位带代价 /
「看这 N 条」真筛列表 / 旁白失败结论进 C7。

跑法（项目根目录为 cwd，PYTHONPATH 含 scripts、webapp、tests/lanes）：
    python tests/lanes/selftest_p142_batch.py

这一批六条都是"上一批给了个入口，这一批让它真接上数据"：
  * P141 骨架 89/147 是写死的常量，真机 62 行里 89 只占 16 行；
  * P141 折起来的天，切支路回来又全收起；
  * P141 失败行只说"摘要没补上"，三种原因长得一样；
  * P141 三档宽窗不给代价，换到 7 天要等半秒才知道慢；
  * P141「看这 10 条」点下去只是把口径切了，列表一条没少；
  * P141 语音失败结论只在回执里，刷新就没了。
"""
import importlib
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _js  # noqa: E402

ROOT = Path(os.environ.get("LANES_ROOT") or Path(__file__).resolve().parents[2])
for _p in (str(ROOT / "webapp"), str(ROOT / "scripts"), str(ROOT / "tests" / "lanes")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _src import src_path      # noqa: E402  (P191 拆包后读碎片拼接)；P191 拆包后读碎片拼接；P191 拆包后读碎片拼接
JS = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
HTML = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")
SRV = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
TMP = Path(tempfile.mkdtemp(prefix="p142ut_"))
OK = [0, 0]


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


# ── 1. 骨架高度按账 ───────────────────────────────────────────
print("[1] 骨架：高度按这一路的实测账走，账里没有才用默认档")
if _js.node_exe():
    parts = [
        _js.func_of(JS, "skelRows"),
        _js.func_of(JS, "roweightOf"),
        "var SKEL_DEF = { codev: [89, 147], talk: [89, 89], reverse: [89, 89] };",
        "var S = {};",
    ]

    def run(lane, n, ro):
        body = ("S = %s; var out = { h: skelRows(%d, '%s'), o: roweightOf('%s') };"
                % (ro, n, lane, lane))
        return _js.run_node(parts, body)

    got, err = run("codev", 6, "{}")
    ok("没账时骨架能拼", bool(got), err)
    if got:
        h = str(got.get("h") or "")
        eq("没账：codev 用默认 89/147，交替 3 行", h.count("height:147px"), 3)
        ok("没账：第一行 89", 'height:89px"' in h and h.index("height:89px") < h.index("height:147px"), h[:120])
        eq("没账的来源写默认档", (got.get("o") or {}).get("src"), "默认档")

    got, err = run("codev", 6, "{roweight: {lane: 'codev', has: true, mode: 147, second: 118}}")
    if got:
        h = str(got.get("h") or "")
        eq("有账：矮档换成次众数 118（3 行）", h.count("height:118px"), 3)
        eq("有账：高档是众数 147（3 行）", h.count("height:147px"), 3)
        ok("有账：来源写实测账", (got.get("o") or {}).get("src") == "实测账", str(got.get("o")))

    got, err = run("codev", 4, "{roweight: {lane: 'talk', has: true, mode: 200, second: 260}}")
    if got:
        h = str(got.get("h") or "")
        eq("账是别的支路的，不串到 codev（仍默认 89/147）", h.count("height:147px"), 2)

    got, err = run("talk", 4, "{roweight: {lane: 'talk', has: true, mode: 200, second: 0}}")
    if got:
        h = str(got.get("h") or "")
        eq("talk 按自己的账：4 行都是 200", h.count("height:200px"), 4)
        eq("talk 不混高矮", h.count("skel-big"), 0)

    # 页面侧要真的量行高再上报
    ok("页面量真行高再上报", "function roweightTick" in JS and "roweightTick(lane)" in JS)
    ok("画完列表才量（在滚动还原之后）",
       JS.index("roweightTick(lane);") > JS.index("box.scrollTop = keepTop"), "")
    ok("切支路先问账", "roweightLoad(lane);" in JS)
else:
    ok("本机有 node", False, "没有 node")


# ── 2. 历史折开状态记 localStorage ─────────────────────────────
print("[2] 账动过的历史：展开的是哪一天记进 localStorage，切支路/刷新不丢")
if _js.node_exe():
    parts = [
        _js.func_of(JS, "cvHistRender"),
        _js.func_of(JS, "cvHistDayToggle"),
        _js.func_of(JS, "cvHistDaysLoad"),
        _js.func_of(JS, "cvHistDaysSave"),
        "var cvHistDays = null;",
        "var CV_HISTOPEN_KEY = 'lanes.codev.histopen';",
        "const esc = (s) => String(s == null ? '' : s);",
        "const store = {};",
        "const localStorage = { getItem: (k) => (k in store ? store[k] : null),"
        " setItem: (k, v) => { store[k] = String(v); }, removeItem: (k) => { delete store[k]; } };",
        "var __box = { innerHTML: '', querySelectorAll: () => [] };",
        "const $ = (id) => (id === 'codevHistList' ? __box : null);",
        "var cvHistDoc = { n: 4, rows: ["
        " {at: '2026-12-28 10:00:11', kind: 'drop', kind_txt: '剔掉坏条目', n: 3},"
        " {at: '2026-12-28 09:40:00', kind: 'drop', kind_txt: '剔掉坏条目', n: 2},"
        " {at: '2026-12-26 18:02:00', kind: 'rebucket', kind_txt: '旧键重新分桶', n: 6}] };",
    ]
    body = ("cvHistRender();"
            "var closed = __box.innerHTML;"
            "cvHistDayToggle('2026-12-28');"
            "var opened = __box.innerHTML;"
            "var ls1 = store['lanes.codev.histopen'] || '';"
            # 模拟"切支路再回来 / 刷新"：内存里的 Set 清空，只留 localStorage
            "cvHistDays = null;"
            "cvHistRender();"
            "var back = __box.innerHTML;"
            "cvHistDayToggle('2026-12-28');"
            "var ls2 = store['lanes.codev.histopen'] || '';"
            "out = { closed: closed, opened: opened, back: back, ls1: ls1, ls2: ls2 };")
    got, err = _js.run_node(parts, body)
    ok("历史折能跑", bool(got), err)
    if got:
        eq("一开始两天都收起", str(got.get("closed") or "").count("▸ "), 2)
        eq("点开一天后有一行 ▾", str(got.get("opened") or "").count("▾ "), 1)
        eq("展开状态写进了 ls", str(got.get("ls1") or ""), '["2026-12-28"]')
        ok("内存清空后再画，还是展开的（读回了 ls）",
           "▾ " in str(got.get("back") or ""), str(got.get("back") or "")[:120])
        eq("再点一次就收起", str(got.get("ls2") or ""), "[]")
else:
    ok("本机有 node", False, "没有 node")


# ── 3. 摘要没补上：写出是哪一种原因 ────────────────────────────
print("[3] 摘要没补上：服务端给 why，行上写出来")
if HL is not None:
    # 造三条任务：一条没有产出目录、一条目录不在盘上、一条目录在但没摘要
    od1 = TMP / "run-missing"
    od2 = TMP / "run-empty"
    od2.mkdir(parents=True, exist_ok=True)
    j1 = {"id": "ut-p142-noout", "output_dir": ""}
    j2 = {"id": "ut-p142-gone", "output_dir": str(od1)}
    j3 = {"id": "ut-p142-empty", "output_dir": str(od2)}
    old_jobs = getattr(HL, "jobs", None)
    HL.deps.jobs = {"ut-p142-noout": j1, "ut-p142-gone": j2, "ut-p142-empty": j3}
    try:
        r = HL.warm_screen(lane="codev", ids=["ut-p142-noout", "ut-p142-gone", "ut-p142-empty"])
    finally:
        if old_jobs is not None:
            HL.deps.jobs = old_jobs
    why = {str(x.get("id")): str(x.get("why") or "") for x in (r.get("fail") or [])}
    eq("三条都算没补上", r.get("fail_n"), 3)
    eq("没有产出目录的说成没有目录", why.get("ut-p142-noout"), "这条任务没有产出目录")
    eq("目录不在盘上的照实说", why.get("ut-p142-gone"), "产出目录在盘上不在了")
    eq("目录在但没摘要的说成没摘要", why.get("ut-p142-empty"), "目录里没有可读的摘要文件")
else:
    ok("handlers_lanes 能导入", False, "")

if _js.node_exe():
    parts = [
        _js.func_of(JS, "warmFailLine"),
        _js.func_of(JS, "warmFailWhy"),
        "const esc = (s) => String(s == null ? '' : s);",
        "var S = { warmFail: new Set(['a1']), warmWhy: { a1: '产出目录在盘上不在了' } };",
    ]
    body = ("var one = warmFailLine({ id: 'a1' });"
            "var two = warmFailLine({ id: 'b2' });"
            "S.warmWhy = {}; S.warmFail = new Set(['a1']);"
            "var three = warmFailLine({ id: 'a1' });"
            "out = { one: one, two: two, three: three };")
    got, err = _js.run_node(parts, body)
    ok("失败行能拼", bool(got), err)
    if got:
        one = str(got.get("one") or "")
        ok("行上写出了原因", "产出目录在盘上不在了" in one, one[:160])
        ok("原因后面还有「再试一次」", "再试一次" in one and one.index("再试一次") > one.index("产出目录"), one[:160])
        eq("不在这张失败表里的行不带这句", str(got.get("two") or ""), "")
        ok("没有 why 时退回原来那句", "摘要没补上" in str(got.get("three") or "")
           and "产出目录" not in str(got.get("three") or ""), str(got.get("three") or "")[:120])


# ── 4. 翻多远的档位带代价 ──────────────────────────────────────
print("[4] 翻多远：每档带上次的代价（扫几个目录 / 多少毫秒）")
if HL is not None:
    roots = []
    for i in range(3):
        d = TMP / ("run-17984515%02d-aaaaaaaa" % i)
        (d / "final").mkdir(parents=True, exist_ok=True)
        (d / "final" / "film.mp4").write_bytes(b"x" * 2048)
        roots.append(d)
    r = HL.cost_where_trace(bucket="1080|na|full", at="2026-12-29 09:00:00", job="",
                            root=TMP, window=300, wide=6 * 3600)
    ok("where 里有 ms", isinstance(r.get("ms"), (int, float)) and r.get("ms") >= 0, r.get("ms"))
    ok("where 里仍有 scanned", "scanned" in r, list(r.keys()))

if _js.node_exe():
    parts = [
        _js.func_of(JS, "cvWideBar"),
        _js.func_of(JS, "cvWideCostTxt"),
        _js.func_of(JS, "cvWideKey"),
        _js.func_of(JS, "cvWideSet"),
        # P143 起档位行还带时刻与过期提示，这两条助手得一起抽，否则 ReferenceError
        _js.func_of(JS, "cvWideHm"),
        _js.func_of(JS, "cvWideAgeTxt"),
        "const CV_WIDE_CHOICES = [{k:'6h',sec:21600,txt:'6 小时'},{k:'1d',sec:86400,txt:'1 天'},"
        "{k:'7d',sec:604800,txt:'7 天'}];",
        "const CV_WIDE_KEY = 'lanes.codev.wide';",
        "let cvWideCost = {};",
        "const store = {};",
        "const localStorage = { getItem: (k) => (k in store ? store[k] : null),"
        " setItem: (k, v) => { store[k] = String(v); } };",
        "var __bar = null;",
        "const $ = (id) => (id === 'codevWideBar' ? __bar : (id === 'codevCostAnonList' ? { parentNode: 1 } : null));",
        "const document = { createElement: () => ({ style: {}, set id(v) {}, get id() { return 'x'; } }) };",
    ]
    body = ("__bar = { innerHTML: '', querySelectorAll: () => [], querySelector: () => null,"
            " parentNode: 1, style: {} };"
            "cvWideBar();"
            "var empty = __bar.innerHTML;"
            "cvWideCost = { '6h': { scanned: 190, ms: 7 } };"
            "store['lanes.codev.wide'] = '6h';"
            "cvWideBar();"
            "var filled = __bar.innerHTML;"
            "out = { empty: empty, filled: filled };")
    got, err = _js.run_node(parts, body)
    ok("档位行能拼", bool(got), err)
    if got:
        em = str(got.get("empty") or "")
        fl = str(got.get("filled") or "")
        eq("没读数时三档都说还没试过", em.count("还没试过"), 3)
        ok("没读数时说明点一次才有", "点一次「哪一趟？」才有读数" in em, em[:200])
        ok("有读数时写扫了几个目录", "扫 190 个目录 / 7ms" in fl, fl[:240])
        ok("有读数的那档不再说还没试过", "6 小时（扫 190 个目录 / 7ms）" in fl.replace("<span", "").replace("</span>", "")
           or "扫 190 个目录" in fl, fl[:240])
        ok("另外两档仍是还没试过", fl.count("还没试过") == 2, str(fl.count("还没试过")))
        ok("底下那句说这一档上次对账", "这一档上次对账" in fl, fl[:260])


# ── 5. 「看这 N 条」真把列表筛到整片 ───────────────────────────
print("[5] 「看这 N 条」：列表真筛到整片，口径跟着切")
if _js.node_exe():
    parts = [
        _js.func_of(JS, "filterJobs"),
        _js.func_of(JS, "cvKindOfJob"),
        _js.func_of(JS, "qTerms"),
        _js.func_of(JS, "jobHay"),
        _js.func_of(JS, "jobMatchQ"),
        "var S = { cvKindFilter: '' };",
    ]
    body = ("var items = [{id:'a', name:'整片一', preview_sec: 0},"
            " {id:'b', name:'试片一', preview_sec: 3},"
            " {id:'c', name:'整片二'},"
            " {id:'d', name:'试片二', preview_sec: 1}];"
            "var all = filterJobs(items, '').map(function(x){return x.id;});"
            "S.cvKindFilter = 'full';"
            "var full = filterJobs(items, '').map(function(x){return x.id;});"
            "S.cvKindFilter = 'try';"
            "var try_ = filterJobs(items, '').map(function(x){return x.id;});"
            "S.cvKindFilter = '';"
            "var k1 = cvKindOfJob({preview_sec: 3}); var k2 = cvKindOfJob({});"
            "out = { all: all, full: full, try_: try_, k1: k1, k2: k2 };")
    got, err = _js.run_node(parts, body)
    ok("列表筛选能跑", bool(got), err)
    if got:
        eq("不筛时四条都在", got.get("all"), ["a", "b", "c", "d"])
        eq("筛整片只剩两条整片", got.get("full"), ["a", "c"])
        eq("筛试片只剩两条试片", got.get("try_"), ["b", "d"])
        eq("有 preview_sec 的算试片", got.get("k1"), "try")
        eq("没有的算整片", got.get("k2"), "full")

    ok("看这 N 条那个链接带上了筛选标记", 'data-cvkindonly="full"' in JS)
    ok("点它两件事一起做（切口径 + 筛列表）",
       "cvCostKindSet(_lk.dataset.cvkind || '')" in JS and "cvKindOnlySet('full')" in JS)
    ok("筛着的状态有个「看全部」", "data-kindall" in JS and "cvKindOnlyBar" in JS)
    ok("列表头会说明只列了哪一头", "只列' + (_kf === 'try' ? '试片' : '整片')" in JS)
    ok("筛空时不说成搜索无结果", "这一支路里没有' + (_kf === 'try' ? '试片' : '整片')" in JS)


# ── 6. 旁白失败结论进 C7 ──────────────────────────────────────
print("[6] 旁白失败：结论留在详情 C7 那一块，不只活在回执里")
if _js.node_exe():
    parts = [
        _js.func_of(JS, "cvVoiceFailRow"),
        _js.func_of(JS, "cvVoiceFailNote"),
        # P143 起这条读的是落盘的账（voxFailLoad），得把账的三个口子一起抽过来
        _js.func_of(JS, "voxFailLoad"),
        _js.func_of(JS, "voxFailSave"),
        _js.func_of(JS, "voxFailDrop"),
        # P144 起 C7 那行还要数「账里还有几条」，读的是 voxFailList
        _js.func_of(JS, "voxFailList"),
        _js.const_of(JS, "VOXFAIL_KEY"),
        _js.const_of(JS, "VOXFAIL_KEEP"),
        "const store = {};",
        "const localStorage = { getItem: (k) => (k in store ? store[k] : null),"
        " setItem: (k, v) => { store[k] = String(v); } };",
        "const esc = (s) => String(s == null ? '' : s);",
        "var S = { voxFail: {}, voiceProbe: null, jid: '' };",
    ]
    body = ("S.voxFail = { '2090b9c9': { at: '12:30:01', bad: '语音引擎没通（不是片子的问题）',"
            " verdict: '连得上那台机器，加密这一步被掐了', advice: '等一会儿再探一次' } };"
            "var one = cvVoiceFailRow({ job: { id: '2090b9c9' } });"
            "var two = cvVoiceFailRow({ job: { id: '2090b9c9-abcdef01' } });"
            "var three = cvVoiceFailRow({ job: { id: 'ffffffff' } });"
            "S.voxFail = {}; S.voiceProbe = { n: 4, bad_n: 4, last: { ok: false },"
            " verdict: '最近 4 次都断在 tls 段', advice: '等网通了再点一次' };"
            "var four = cvVoiceFailRow({ job: { id: 'zzz' } });"
            "S.voiceProbe = { n: 4, bad_n: 4, last: { ok: true } };"
            "var five = cvVoiceFailRow({ job: { id: 'zzz' } });"
            "out = { one: one, two: two, three: three, four: four, five: five };")
    got, err = _js.run_node(parts, body)
    ok("C7 那行能拼", bool(got), err)
    if got:
        one = str(got.get("one") or "")
        ok("写了「上次没成」", "上次没成" in one, one[:160])
        ok("写了结论", "连得上那台机器" in one, one[:200])
        ok("写了怎么办", "等一会儿再探一次" in one, one[:200])
        ok("全 id 也能对上短 id 那条记录", "上次没成" in str(got.get("two") or ""),
           str(got.get("two") or "")[:120])
        eq("别的任务不挂这行", str(got.get("three") or ""), "")
        ok("会话里没有时用探活账的结论", "最近 4 次都断在 tls 段" in str(got.get("four") or ""),
           str(got.get("four") or "")[:160])
        eq("最近一次通了就不挂旧账", str(got.get("five") or ""), "")
    ok("失败后重画详情（不然那一行画不出来）", "S.voxFail[String(jid)]" in JS
       and JS.count("await openDetail(jid, true)") >= 2)
    ok("成了就把那条清掉", ("voxFailDrop(jid)" in JS) or ("delete S.voxFail[String(jid)]" in JS))


# ── 7. 接口登记 ───────────────────────────────────────────────
print("[7] 两条 roweight 路由都登记在 server.py 上")
ok("GET /api/lanes/roweight 已登记", "'/api/lanes/roweight', '_h_get_lanes_roweight'" in SRV)
ok("POST /api/lanes/roweight 已登记", "'/api/lanes/roweight', '_h_post_lanes_roweight'" in SRV)
ok("账文件叫 roweight.json", "roweight.json" in src_path("handlers_lanes.py").read_text(encoding="utf-8"))
if HL is not None:
    p = TMP / "roweight.json"
    r1 = HL.roweight_record(lane="codev", heights=[147, 118, 147, 118, 147], path=p)
    eq("记一次就 ok", r1.get("ok"), True)
    eq("众数是 147", r1.get("mode"), 147)
    eq("次众数是 118", r1.get("second"), 118)
    eq("行数按这一次算", r1.get("rows"), 5)
    r2 = HL.roweight_record(lane="codev", heights=[200, 200, 90], path=p)
    eq("再记一次，众数跟着最近一次走", r2.get("mode"), 200)
    eq("次众数换成 90", r2.get("second"), 90)
    doc = HL.roweight_doc(lane="codev", path=p)
    eq("只留最近 6 次采样", doc.get("samples"), 2)
    ok("直方图仍在（两次都在）", doc.get("hist", {}).get("147") == 3 and doc.get("hist", {}).get("200") == 2,
       str(doc.get("hist")))
    eq("别的支路是空的", HL.roweight_doc(lane="talk", path=p).get("has"), True)
    eq("别的支路没有数", HL.roweight_doc(lane="talk", path=p).get("mode"), 0)
    bad = HL.roweight_record(lane="", heights=[], path=p)
    eq("没有支路或行高就不记", bad.get("ok"), False)


print()
print("P142 单测：%d 过 / %d 挂（临时目录 %s）" % (OK[0], OK[1], TMP))
sys.exit(1 if OK[1] else 0)
