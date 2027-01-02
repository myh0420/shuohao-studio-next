# -*- coding: utf-8 -*-
"""P141 单测：骨架两档 / 历史按天折 / 翻多远可选 / 补一条就补一条 /
不通也带结论 / 试片空时给去处。

跑法（项目根目录为 cwd，PYTHONPATH 含 scripts、webapp、tests/lanes）：
    python tests/lanes/selftest_p141_batch.py

这一批六条都是"上一批那句话再往前一步"：
  * P140 骨架给了一个 89，可代码视频那一路真有 89/113/147/171 四种高度；
  * P140 历史逐条平铺，一天连剔十几条看着像流水——按天折起来；
  * P140 宽窗写死 7 天，是"盘上很稀疏"那台机器的数，得能换成 6 小时 / 1 天；
  * P140 失败行只说"摘要没补上"，能做的只有整支路重开——给「再试一次」；
  * P140 探活账有结论，可失败回执里仍只有引擎原话，两种不通长得一样；
  * P140 试片口径切空时只说"不在这本账里"，没说"那有几条、在哪儿"。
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
from _src import src_path  # noqa: E402  P191：读碎片拼接

JS = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
HTML = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")
HLANE = src_path("handlers_lanes.py").read_text(encoding="utf-8")
TMP = Path(tempfile.mkdtemp(prefix="p141ut_"))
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


def mk_cost(path, buckets, at="2026-12-29 09:00:00"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"v": 1, "at": at, "buckets": buckets},
                               ensure_ascii=False, indent=1), encoding="utf-8")


# ── 1. 骨架：代码视频一矮一高，口播反推仍然单高 ─────────────────────
print("[1] 骨架：codev 交替两档，talk/reverse 单一高度")
if _js.node_exe():
    parts = [
        _js.func_of(JS, "roweightOf"),
        _js.func_of(JS, "skelRows"),
        _js.const_of(JS, "SKEL_DEF"),
        # 没读到账的状态：默认档
        "var S = { roweight: { has: false, lane: '', mode: 0, second: 0 } };",
    ]

    def body_for(lane, n):
        return "var out = { h: skelRows(%d, '%s') };" % (n, lane)

    got, err = _js.run_node(parts, body_for("codev", 6))
    ok("骨架能拼出字符串", bool(got), err)
    if got:
        h = str(got.get("h") or "")
        eq("codev 给 6 行就是 6 个", h.count('class="job skel'), 6)
        eq("codev 交替：3 行带 skel-big", h.count("skel-big"), 3)
        ok("第一行是矮的那一档", 'class="job skel"' in h.split("skel-big")[0], h[:80])
        ok("骨架高度写在行上（跟着账走，不再靠样式表里写死）",
           'style="height:147px"' in h and 'style="height:89px"' in h, h[:160])
    body_led = ("S = { roweight: { has: true, lane: 'codev', mode: 147, second: 118 } };"
                "out = { h: skelRows(4, 'codev') };")
    got2, err2 = _js.run_node(parts, body_led)
    ok("账里有数时按账铺", bool(got2), err2)
    if got2:
        hx = str(got2.get("h") or "")
        ok("矮的那档用众数 147、高的那档用次众数 118",
           'style="height:147px"' in hx and 'style="height:118px"' in hx, hx[:160])
    got, err = _js.run_node(parts, body_for("talk", 4))
    if got:
        h = str(got.get("h") or "")
        eq("talk 还是单一档（不带 skel-big）", h.count("skel-big"), 0)
        eq("talk 4 行都带 skel-tall", h.count("skel-tall"), 4)
    got, err = _js.run_node(parts, body_for("reverse", 3))
    if got:
        h = str(got.get("h") or "")
        eq("reverse 也不混高矮", h.count("skel-big"), 0)
else:
    ok("本机有 node", False, "没有 node")


# ── 2. 历史按天折叠 ───────────────────────────────────────────
print("[2] 账动过的历史：按天折，点开才逐条")
if _js.node_exe():
    parts = [
        _js.func_of(JS, "cvHistRender"),
        _js.func_of(JS, "cvHistDayToggle"),
        _js.func_of(JS, "cvHistDaysLoad"),
        _js.func_of(JS, "cvHistDaysSave"),
        _js.const_of(JS, "CV_HISTOPEN_KEY"),
        "var __ls = {};",
        "const localStorage = { getItem: (k) => (k in __ls ? __ls[k] : null),"
        " setItem: (k, v) => { __ls[k] = String(v); }, removeItem: (k) => { delete __ls[k]; } };",
        "var cvHistDays = null;",
        "const esc = (s) => String(s == null ? '' : s)"
        ".replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');",
        "var __box = { innerHTML: '', querySelectorAll: () => [] };",
        "const $ = (id) => (id === 'codevHistList' ? __box : null);",
        "var cvHistDoc = null;",
    ]
    body = ("cvHistDoc = { n: 5, rows: ["
            " {at: '2026-12-28 10:00:11', kind: 'drop', kind_txt: '剔掉坏条目', n: 3},"
            " {at: '2026-12-28 09:40:00', kind: 'drop', kind_txt: '剔掉坏条目', n: 2, squeezed_n: 1},"
            " {at: '2026-12-26 18:02:00', kind: 'rebucket', kind_txt: '旧键重新分桶', n: 6},"
            " {at: '2026-12-26 17:00:00', kind: 'drop', kind_txt: '剔掉坏条目', n: 1},"
            " {at: '2026-12-20 08:00:00', kind: 'absorb', kind_txt: '并入离线账', n: 4}"
            "]};"
            "cvHistRender();"
            "var h1 = __box.innerHTML;"
            "cvHistDayToggle('2026-12-26');"
            "var h2 = __box.innerHTML;"
            "cvHistDayToggle('2026-12-26');"
            "var h3 = __box.innerHTML;"
            "out = { h1: h1, h2: h2, h3: h3 };")
    got, err = _js.run_node(parts, body)
    ok("历史能渲染", bool(got), err)
    if got:
        h1 = str(got.get("h1") or "")
        h2 = str(got.get("h2") or "")
        h3 = str(got.get("h3") or "")
        eq("五天条目折成 3 天", h1.count("data-hday="), 3)
        ok("组头写几天几次", "3 天" in h1 and "12-28 · 2 次" in h1, h1[:200])
        ok("组头写这天干了什么", "剔掉坏条目 5 条" in h1, h1[:400])
        ok("默认全收起：不列逐条时刻", "10:00" not in h1, h1[:300])
        ok("点开那天才列逐条", "18:02" in h2 and "17:00" in h2, h2[:400])
        ok("展开那天带 ▾", "▾ 12-26" in h2, h2[:80])
        ok("收起后恢复 ▸ 且逐条消失", "▸ 12-26" in h3 and "18:02" not in h3, h3[:200])


# ── 3. 翻多远：三档，读得到存得下 ──────────────────────────────
print("[3] 找「最近的一趟」翻多远：6 小时 / 1 天 / 7 天")
ok("三档常量在", "const CV_WIDE_CHOICES = [" in JS)
ok("默认还是 7 天（盘上稀疏那台机器的口径）", "'7d'" in JS and "7 * 86400" in JS)
parts = [
    # 只取常量与三个小函数，DOM 无关
    _js.func_of(JS, "cvWideKey"),
    _js.func_of(JS, "cvWideSec"),
    _js.func_of(JS, "cvWideSet"),
    _js.func_of(JS, "cvWideBar"),
    _js.const_of(JS, "CV_WIDE_CHOICES"),
    _js.const_of(JS, "CV_WIDE_KEY"),
    "var __ls = {};",
    "const localStorage = { getItem: (k) => (k in __ls ? __ls[k] : null),"
    " setItem: (k, v) => { __ls[k] = String(v); }, removeItem: (k) => { delete __ls[k]; } };",
    # cvWideSet 顺手重画那一行档位；这一条只测读写，DOM 全给 null
    "const $ = (id) => null;",
]
if _js.node_exe():
    body = ("var a = cvWideSec();"
            "cvWideSet('6h');"
            "var b = cvWideSec();"
            "cvWideSet('1d');"
            "var c = cvWideSec();"
            "cvWideSet('9d');"          # 非法值不该写进去
            "var d = cvWideSec();"
            "out = { a: a, b: b, c: c, d: d, k: cvWideKey(), n: CV_WIDE_CHOICES.length };")
    got, err = _js.run_node(parts, body)
    ok("宽窗档位能读能存", bool(got), err)
    if got:
        eq("没设过时是 7 天", got.get("a"), 604800)
        eq("换成 6 小时后读回 6 小时", got.get("b"), 21600)
        eq("换成 1 天后读回 1 天", got.get("c"), 86400)
        eq("乱填的值不生效", got.get("d"), 86400)
        eq("三档", got.get("n"), 3)
    ok("请求里带的是当前档位不是常量", "'&wide=' + cvWideSec()" in JS)
    ok("常量 CV_WIDE_SEC 已经不再被请求用", "+ CV_WIDE_SEC)" not in JS)


# ── 4. 失败行给「再试一次」────────────────────────────────────
print("[4] 摘要没补上：那一行自己能再试一次")
ok("失败行里挂了按钮", "data-warm-retry=" in JS)
ok("按钮文案是「再试一次」", "再试一次</a>" in JS)
ok("按钮走的是补这一条", "_warm_retry" not in JS and "ids: [jid]" in JS)
ok("按钮委托在 #jobList 上（重画不丢）", "function warmRetryBind" in JS
   and "host.dataset.warmRetry" in JS)
ok("点按钮不连带点开详情", "ev.stopPropagation();\n      warmRetryOne" in JS
   or "ev.stopPropagation();" in JS.split("function warmRetryBind")[1].split("function warmRetryOne")[0])
ok("补上了就把它从失败里划掉", "S.warmFail.delete(jid)" in JS)
ok("顶上那行失败数跟着减", "S.warmScreen.fail_n = Math.max(0" in JS)
ok("仍然不叫 warmLine", "function warmLine(j)" not in JS)


# ── 5. 不通也带结论：回执里有 verdict / advice ─────────────────
print("[5] 语音引擎不通：回执不只引擎原话")
ok("后端回执带 verdict", '"verdict": (_hist.get("verdict")' in HLANE)
ok("后端回执带 advice", '"advice": (_hist.get("advice")' in HLANE)
ok("前端把两个字段捞上来", "er.verdict = (d && d.verdict) || ''" in JS
   and "er.advice = (d && d.advice) || ''" in JS)
ok("失败回执里拼出结论与怎么办", "'　· 结论：' + _vd" in JS and "'　· 怎么办：' + _adv" in JS)
if HL:
    # 三条都断在 tls：结论该说"连得上机器、加密被掐"，而不是"连不上"
    rows = [{"at": "2026-12-29 10:0%d:00" % i, "ok": False, "stage": "tls",
             "ms": 900, "why": "WinError 10054"} for i in range(3)]
    v = HL._probe_verdict(rows)
    ok("tls 段结论说清是加密被掐", "加密" in str(v.get("verdict")), v.get("verdict"))
    ok("tone 判坏（连续三次）", v.get("tone") == "bad", v.get("tone"))
    ok("建议里说别反复点", "别反复" in str(v.get("advice")), v.get("advice"))
    rows2 = [{"at": "2026-12-29 10:00:00", "ok": False, "stage": "tcp", "ms": 20}]
    v2 = HL._probe_verdict(rows2)
    ok("tcp 段结论是本机连不上", "连不上那台机器" in str(v2.get("verdict")), v2.get("verdict"))


# ── 6. 试片口径空时给去处 ─────────────────────────────────────
print("[6] 「只算试片」为空：说出那几条在哪儿")
ok("后端给另一方账的计数", "def cost_anon_kind_counts(" in HLANE)
ok("成本接口把 elsewhere 一起回去", '"elsewhere": {"by_bucket": _anon_k' in HLANE)
ok("页面拿到 elsewhere", "elsewhere || {}).by_bucket" in JS)
ok("空的时候给一条切回去的链接", "data-cvkind=" in JS)
ok("空的时候说离线账里有几条", "离线账（没挂工作号的那些）里有" in JS)
if HL:
    ap = TMP / "anon.json"
    ap.write_text(json.dumps({"v": 1, "at": "2026-12-29 09:00:00", "buckets": {
        "1080|na|full": [{"sec": 15.0, "mb": 1.2}, {"sec": 14.0, "mb": 1.1}],
        "1080|na|try": [{"sec": 1.0, "mb": 0.1}, {"sec": 1.2, "mb": 0.1},
                        {"sec": 0.9}],
        "720|light|full": [{"sec": 8.0, "mb": 0.6}],
    }}, ensure_ascii=False), encoding="utf-8")
    got = HL.cost_anon_kind_counts(test_path=str(ap))
    # 键是「画幅|降噪|种类」，按前两段聚回一档：整片 2 条 + 试片 3 条
    eq("1080 档：整片 2 条", (got.get("1080|na") or {}).get("full"), 2)
    eq("1080 档：试片 3 条", (got.get("1080|na") or {}).get("try"), 3)
    eq("720 档也在", (got.get("720|light") or {}).get("full"), 1)
    ok("只回两段的桶键（第三段摘掉了）",
       all(len(str(k).split("|")) == 2 for k in got), list(got))
    ok("没有的桶不出空行", "2160|na" not in got)
    miss = HL.cost_anon_kind_counts(test_path=str(TMP / "nope.json"))
    eq("读不动盘就是空字典，不抛", miss, {})


# ── 7. 真打接口 ───────────────────────────────────────────────
print("[7] 真打接口：elsewhere 真有数，历史能按天读")
try:
    import urllib.request

    def gj(u):
        with urllib.request.urlopen(u, timeout=20) as r:
            return json.loads(r.read().decode("utf-8"))

    base = "http://127.0.0.1:8799"
    d = gj(base + "/api/lanes/codev-cost?win=n5&kind=full")
    ew = d.get("elsewhere") or {}
    ok("接口回 elsewhere", "by_bucket" in ew, list(ew)[:6])
    ok("kind_n 仍是按键的形状", isinstance(d.get("kind_n"), dict))
    kn = d.get("kind_n") or {}
    tot = 0
    for v in kn.values():
        if isinstance(v, dict):
            tot += int(v.get("full") or 0) + int(v.get("try") or 0)
    ok("kind_n 数得出条目", tot >= 0, tot)
    hd = gj(base + "/api/lanes/codev-cost/history?limit=20")
    rows = hd.get("rows") or []
    ok("历史接口有行", bool(rows), len(rows))
    if rows:
        days = sorted({str(r.get("at") or "")[:10] for r in rows if r.get("at")})
        ok("历史行都带 at（页面按天折要用）", all(r.get("at") for r in rows), days[:3])
except Exception as e:                          # noqa: BLE001
    ok("8799 起着（这几条要真打接口）", False, str(e)[:120])


print("\nP141 单测：%d 通过 / %d 失败" % (OK[0], OK[1]))
sys.exit(1 if OK[1] else 0)
