# -*- coding: utf-8 -*-
"""P131 单测：批次面板失败行点开即滚到问题块 / 预热权重逐日折线 /
耗时告警改按「每条多少毫秒」判 / 失败原因按出现次数聚类 /
表单给「比上次提交多还是少」 / 并排 SSIM 挂详情页。

跑法（项目根目录为 cwd，PYTHONPATH 含 scripts、webapp、tests/lanes）：
    python tests/lanes/selftest_p131_batch.py

原则同前几批：纯函数真跑；页面上的函数抽出来丢进 node 真跑（DOM / localStorage
一律自己 stub，不装 jsdom）；只有核算 SSIM 才动 ffmpeg，且产物写临时目录。
"""
import importlib
import json
import os
import subprocess
import sys
import time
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
SRV = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
LB = (ROOT / "tests" / "lanes" / "long_baseline.py").read_text(encoding="utf-8")
TMP = Path(tempfile.mkdtemp(prefix="p131ut_"))
OK = [0, 0]

ESC_JS = ("const esc = (s) => String(s == null ? '' : s)"
          ".replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')"
          ".replace(/\\\"/g, '&quot;').replace(/'/g, '&#39;');")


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


# ---------------------------------------------------------------- 模块导入
try:
    HL = importlib.import_module("handlers_lanes")
    _imp = ""
except Exception as e:                                   # noqa: BLE001
    HL, _imp = None, str(e)[:200]
try:
    LBm = importlib.import_module("long_baseline")
    _imp2 = ""
except Exception as e:                                   # noqa: BLE001
    LBm, _imp2 = None, str(e)[:200]

print("[0] 模块与控制台")
eq("handlers_lanes 能导入", _imp, "")
eq("long_baseline 能导入", _imp2, "")
ok("页面有失败聚类条的空壳", 'id="failGroupBar"' in HTML)
ok("页面有权重折线的折叠块", 'id="warmWeightFold"' in HTML)
ok("CSS 里有 .fgchip（胶囊样式）", ".fgchip" in HTML)

# ---------------------------------------------------------------- [1] 滚到问题块
print("[1] 批次面板失败行点开就滚到「问题」块")
ok("scrollToWhenReady 有定义", "function scrollToWhenReady(" in JS)
ok("probFinder 有定义", "function probFinder(" in JS)
ok("批次面板的失败行调了它", "p.then(() => scrollToWhenReady(probFinder))" in JS)
ok("列表行的失败行也调（同一套）",
   JS.count("p.then(() => scrollToWhenReady(probFinder))")
   + JS.count("p.then(function () { scrollToWhenReady(probFinder); })") >= 2)
ok("列表行带状态位 data-st", 'data-st="${esc(j.status || \'\')}"' in JS)
# P177 起列表行的覆盖跳转并进 onJobsClick 的委托分支：等待那块仍走 scrollToWhenReady，
# 只是入口换成 jumpDetail(开详情 → 等块出现 → 滚过去)，没有第二份"等 700 毫秒"。
ok("覆盖跳转不再自己写一遍等待",
   "jumpDetail(cov.dataset.jid, function () {" in JS
   and "document.getElementById('covBlock')" in JS)

_scroll_body = """
const QC = {tag: 'qc', textContent: '问题 3 条'};
const H = [
  {textContent: '步骤 6 项', closest: () => ({tag: 'steps'})},
  {textContent: '这条片子的问题', closest: (s) => (s === '.qc' ? QC : {tag: 'x'})},
];
const D = {querySelectorAll: (s) => (s === '.qc-h' ? H : [])};
const document = D;
function window_stub() { return null; }
const WIN = {scrollY: 50, moved: null,
             scrollTo: (o) => { WIN.moved = o.top; }};
const el = {style: {}, getBoundingClientRect: () => ({top: 100})};
const window = WIN;
%s
%s
const out = (function () {
  const hit = probFinder();
  let moved = null;
  scrollToWhenReady(() => el, 0);
  moved = WIN.moved;
  const missD = {querySelectorAll: () => []};
  const saved = D.querySelectorAll;
  D.querySelectorAll = missD.querySelectorAll;
  const none = probFinder();
  // 底兜那一支：详情有块、但没有「问题」块（error 任务没落报告时就是这样）
  D.querySelectorAll = (s) => (s === '.qc-h'
    ? [{textContent: '🧾 这条片子', closest: () => ({tag: 'first'})}] : []);
  const fall = probFinder();
  D.querySelectorAll = saved;
  return {hit: hit && hit.tag, none: none, moved: moved, fall: fall && fall.tag};
})();
""" % (_js.func_of(JS, "probFinder"), _js.func_of(JS, "scrollToWhenReady"))
_s, _serr = _js.run_node([], _scroll_body, timeout=60)
_s = _s or {}
ok("probFinder 在 node 里跑得起来", _serr == "", _serr)
eq("取到的是「问题」那一块", _s.get("hit"), "qc")
eq("没有那一块就返回 null（不乱滚）", _s.get("none"), None)
eq("滚到块顶再让 80 像素", _s.get("moved"), 70)
eq("找不到问题块时退到详情第一块（点了不能不动）", _s.get("fall"), "first")

# ---------------------------------------------------------------- [2] 权重逐日折线
print("[2] 预热权重的逐日小折线")
ok("有 lane_weight_hist", "def lane_weight_hist(" in HLANE)
ok("有 /api/lanes/weight-hist 路由", "/api/lanes/weight-hist" in SRV)
ok("handler 名对得上", "_h_get_lanes_weight_hist" in SRV and "_h_get_lanes_weight_hist" in HLANE)
ok("页面画折线（polyline）", "polyline" in JS and "function weightHistBar(" in JS)
ok("右端标签重叠时错开 12px（五条都在 7.0 时不叠成墨团）", "if (y - _prevY < 12)" in JS)
ok("逐日明细挂在 <title> 里（悬停能看每天）", "<title>" in JS and "dates.map" in JS)
ok("折线挂在列表刷新里", "weightHistBar();" in JS)

if HL is not None:
    today = HL._visit_today()
    y1 = time.strftime("%Y-%m-%d", time.localtime(
        time.mktime(time.strptime(today, "%Y-%m-%d")) - 86400.0))
    doc = {"codev": {"n": 99, "last": today,
                     "days": {today: {"v": 8, "o": 3}, y1: {"v": 2, "o": 0}}},
           "talk": {"n": 1, "last": y1, "days": {}},          # 老账式：只有 days 空
           "cut": {"n": 4}}
    h = HL.lane_weight_hist(7, doc)
    eq("七天日期", len(h.get("dates") or []), 7)
    eq("最后一天是今天", (h.get("dates") or [""])[-1], today)
    eq("窗口天数写出来", h.get("window"), 7)
    cv = (h.get("lanes") or {}).get("codev") or []
    eq("codev 七个点", len(cv), 7)
    eq("今天封顶在 7.0（打开 11 + 点开 9 超上限）", cv[-1], 7.0)
    eq("昨天 1 + 2 = 3.0", cv[-2], 3.0)
    ok("更早几天是 1.0（不把今天的账摊给每一天）", cv[0] == 1.0, cv[:3])
    eq("没有 days 的支路整条 1.0", (h.get("lanes") or {}).get("talk"), [1.0] * 7)
    eq("没有 days 字段的支路也给一条线", (h.get("lanes") or {}).get("cut"), [1.0] * 7)

    h2 = HL.lane_weight_hist(2, doc)
    eq("days=2 就是两个点", len((h2.get("lanes") or {}).get("codev") or []), 2)

# ---------------------------------------------------------------- [3] 按每条判耗时
print("[3] 耗时告警按「每条多少毫秒」判")
ok("list_time_verdict 有 per_floor", "per_floor=1.2" in HLANE)
ok("账里记了条数", "now_jobs" in HLANE and "typical_per" in HLANE)
ok("页面按 unit 分两种写法", "per_job" in JS and "unit === 'per_job'" in JS.replace('"', "'"))

if HL is not None:
    # 历史三期都带条数；当期 440 条读 292ms = 0.66ms/条，历史约 0.42ms/条
    hist = [{"at": "2026-12-27 12:0%d:00" % i,
             "rows": [{"lane": "codev", "cold_ms": 190.0 + i, "jobs": 440},
                      {"lane": "talk", "cold_ms": 800.0 + i}]}
            for i in range(3)]
    now = {"at": "2026-12-28 00:29:00",
           "rows": [{"lane": "codev", "cold_ms": 292.5, "jobs": 440},
                    {"lane": "talk", "cold_ms": 900.0, "jobs": 30}]}
    v = HL.list_time_verdict(dict(now, history=hist + [now]), need=3, factor=1.5)
    by = {r["lane"]: r for r in v.get("rows") or []}
    eq("codev 用「每条」这把尺子", by.get("codev", {}).get("unit"), "per_job")
    eq("codev 每条 0.665ms", by.get("codev", {}).get("now_per"), 0.665)
    ok("codev 每条没超 1.5 倍（不告警）", not by.get("codev", {}).get("alarm"),
       by.get("codev"))
    eq("talk 历史没条数 → 退回绝对毫秒", by.get("talk", {}).get("unit"), "ms")
    eq("退回时 typical_ms 照旧", by.get("talk", {}).get("typical_ms"), 801.0)
    ok("talk 900 不到 300 也不到 3 倍（不告警）", not by.get("talk", {}).get("alarm"))

    # 反例：条数少但毫秒没变，绝对毫秒不告警、每条这把尺子必须告警
    hist2 = [{"at": "2026-12-27 12:0%d:00" % i,
              "rows": [{"lane": "codev", "cold_ms": 292.0, "jobs": 440}]} for i in range(3)]
    now2 = {"at": "2026-12-28 00:29:00",
            "rows": [{"lane": "codev", "cold_ms": 292.0, "jobs": 20}]}
    v2 = HL.list_time_verdict(dict(now2, history=hist2 + [now2]), need=3, factor=1.5)
    r2 = (v2.get("rows") or [{}])[0]
    eq("条数从 440 掉到 20 时仍按每条判", r2.get("unit"), "per_job")
    eq("每条 14.6ms", r2.get("now_per"), 14.6)
    ok("同样的毫秒数这时必须告警", r2.get("alarm") is True, r2)
    eq("倍数写出来", r2.get("ratio"), 22.0)

# ---------------------------------------------------------------- [4] 失败原因聚类
print("[4] 一屏失败按原因聚类")
ok("有 failWhyOf", "function failWhyOf(" in JS)
ok("有 renderFailGroups", "function renderFailGroups(" in JS)
ok("列表画完就调它", "renderFailGroups();" in JS)

_fail_body = """
const bar = {hidden: true, innerHTML: '', _groups: [],
             querySelectorAll: () => []};
const S = {jobs: null, pick: null};
function $(id) { return id === 'failGroupBar' ? bar : null; }
function syncPickUI() {}
function jobNote() {}
function pickSet() { if (!S.pick) S.pick = new Set(); return S.pick; }
%s
%s
%s
const many = 'C6 合成质检: 缺 frames/frames.json（C4 逐帧没渲成）';
const few = 'C1 表校验: 第 3 镜 dur 不是数字';
S.jobs = [];
for (let i = 0; i < 13; i++) S.jobs.push({id: 'a' + i, status: 'error', error: many});
for (let i = 0; i < 4; i++) S.jobs.push({id: 'b' + i, status: 'error', errors: ['x', few]});
S.jobs.push({id: 'c0', status: 'error'});
S.jobs.push({id: 'd0', status: 'ok'});
const out = (function () {
  renderFailGroups();
  const before = {hidden: bar.hidden, html: bar.innerHTML,
                  groups: (bar._groups || []).map((g) => [g.why, g.n, g.ids.length])};
  S.jobs = [{id: 'z', status: 'ok'}];
  renderFailGroups();
  return {before: before, after: {hidden: bar.hidden, html: bar.innerHTML,
          n: (bar._groups || []).length}};
})();
""" % (ESC_JS, _js.func_of(JS, "failWhyOf"), _js.func_of(JS, "renderFailGroups"))
_f, _ferr = _js.run_node([], _fail_body, timeout=60)
_f = _f or {}
ok("renderFailGroups 在 node 里跑得起来", _ferr == "", _ferr)
_b = _f.get("before") or {}
eq("有失败就显示出来", _b.get("hidden"), False)
ok("先写清「这一屏多少条」", "18 条失败" in str(_b.get("html")), str(_b.get("html"))[:100])
ok("写出分几类", "按原因分 3 类" in str(_b.get("html")), str(_b.get("html"))[:100])
_gs = _b.get("groups") or []
eq("三类都在", len(_gs), 3)
eq("占多数的那类排第一（13 条）", _gs[0][1], 13)
eq("勾上时 id 一个不少", _gs[0][2], 13)
ok("原因没回传的单独成类", any(g[0] == "原因未回传" for g in _gs), _gs)
ok("同一句原因被归成一类（不是一条一个胶囊）",
   len([g for g in _gs if "缺 frames/frames.json" in str(g[0])]) == 1, _gs)
_a = _f.get("after") or {}
eq("没有失败就收起来", _a.get("hidden"), True)
eq("收起时清空内容", _a.get("html"), "")
eq("收起时丢掉上一屏的分组", _a.get("n"), 0)

# ---------------------------------------------------------------- [5] 比上次提交
print("[5] 表单「比上次提交多 / 少多少秒」")
ok("有 CV_LAST_KEY", "lanes.codev.lastCost" in JS)
ok("成功提交才写上次成本", "localStorage.setItem(CV_LAST_KEY" in JS)

_delta_body = """
const store = {};
const localStorage = {getItem: (k) => (k in store ? store[k] : null),
                      setItem: (k, v) => { store[k] = String(v); }};
// P132：cvLastCost 现在先看 S.codevCost（服务端账），这里给个空壳让它退到 localStorage。
const S = {codevCost: {has: false, last: {}}};
const EL = {codevScale: {value: '2'}, codevDenoise: {value: 'light'}};
function $(id) { return EL[id] || null; }
function cvTableSeconds() { return 16.5; }
%s
%s
%s
%s
const out = (function () {
  const lines = {};
  lines.first = cvCostDelta(cvCostNow());                       // 没有上次
  localStorage.setItem(CV_LAST_KEY, JSON.stringify({dn: 'light', sec: 177.9}));
  lines.same = cvCostDelta(cvCostNow());                        // 和上次一样
  localStorage.setItem(CV_LAST_KEY, JSON.stringify({dn: 'light', sec: 150}));
  lines.more = cvCostDelta(cvCostNow());                        // 比上次多 28 秒
  localStorage.setItem(CV_LAST_KEY, JSON.stringify({dn: 'off', sec: 162.1}));
  lines.other = cvCostDelta(cvCostNow());                       // 另一档降噪
  EL.codevScale.value = '1';
  lines.small = cvCostDelta(cvCostNow());                       // 1080 档不比
  localStorage.setItem(CV_LAST_KEY, 'not-json');
  lines.bad = cvLastCost();
  return lines;
})();
""" % (_js.const_of(JS, "CV_DN") + ";" + _js.const_of(JS, "CV_LAST_KEY") + ";"
       # P132：cvLastCost 现在要先算分桶键，顺手把 cvCostKey 一起带进来。
       + "\n" + _js.func_of(JS, "cvCostKey"),
       _js.func_of(JS, "cvCostNow"),
       _js.func_of(JS, "cvLastCost"), _js.func_of(JS, "cvCostDelta"))
_dl, _dlerr = _js.run_node([], _delta_body, timeout=60)
_dl = _dl or {}
ok("cvCostDelta 在 node 里跑得起来", _dlerr == "", _dlerr)
eq("第一次提交没有对比", _dl.get("first"), "")
ok("和上次一样就说一样", "一样" in str(_dl.get("same")), _dl.get("same"))
ok("比上次多 28 秒", "多 28 秒" in str(_dl.get("more")), _dl.get("more"))
ok("带上百分比", "+19%" in str(_dl.get("more")), _dl.get("more"))
ok("降到 150 秒会写「比上次提交多 28 秒」的逻辑对称（这里验文案含秒数）",
   "秒" in str(_dl.get("more")) and "比上次提交" in str(_dl.get("more")), _dl.get("more"))
ok("换了一档降噪就明说没法直接比", "另一档降噪" in str(_dl.get("other")), _dl.get("other"))
eq("1080 档不比", _dl.get("small"), "")
eq("坏 json 当没有上次", _dl.get("bad"), None)

# ---------------------------------------------------------------- [6] 并排 SSIM 上详情
print("[6] 并排画质 SSIM 挂详情页")
ok("服务端有 _baseline_last", "def _baseline_last(" in HLANE)
ok("详情回包带 baseline", '"baseline": _baseline_last(),' in HLANE)
ok("详情页写「并排画质」", "并排画质" in JS)
ok("没跑过就照实说", "还没跑过两版并排" in JS)
ok("画质块挂在模板里", "${blineBlock}" in JS)
ok("long_baseline 有 --ssim-pair", "--ssim-pair" in LB)
ok("有 ssim_pair_dirs", "def ssim_pair_dirs(" in LB)
ok("--compare 跑完落一份摘要到 logs", '"long-baseline.json"' in LB)

if HL is not None:
    b = HL._baseline_last()
    ok("能读到并排账", bool(b.get("ok")), b)
    rows = b.get("rows") or []
    ok("账里有一行", len(rows) >= 1, rows)
    if rows:
        eq("这行是 4K（scale 2）", rows[0].get("scale"), 2)
        ok("SSIM 是个 0.9 以上的数",
           0.9 < float(rows[0].get("ssim") or 0) <= 1.0, rows[0])
        eq("参数对得上（off → light）", [rows[0].get("denoise_old"),
                                        rows[0].get("denoise_new")], ["off", "hqdn3d=1.5:1.5:3:3"])
        ok("体积差照算（light 小一半以上）",
           float(rows[0].get("bytes_pct") or 0) < -50, rows[0].get("bytes_pct"))
    ok("src 只留文件名，不把绝对路写进去",
       "/" not in str(b.get("src")) and "\\" not in str(b.get("src")), b.get("src"))

if LBm is not None:
    # 两个真 mp4 放在临时目录里：同一条片 → 1.0，且账落到临时 ROOT 下
    _real_root = LBm.ROOT
    try:
        LBm.ROOT = TMP
        a_dir = TMP / "output" / "A"
        b_dir = TMP / "output" / "B"
        for d in (a_dir, b_dir):
            (d / "final").mkdir(parents=True, exist_ok=True)
        _mp4 = TMP / "clip.mp4"
        subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                        "-f", "lavfi", "-i", "color=c=blue:s=128x72:d=1:r=10",
                        "-pix_fmt", "yuv420p", str(_mp4)], check=False, timeout=120)
        if _mp4.is_file():
            for d in (a_dir, b_dir):
                (d / "final" / "E01.mp4").write_bytes(_mp4.read_bytes())
            (a_dir / "codev_report.json").write_text(json.dumps(
                {"info": {"size": [2160, 3840], "denoise_mode": "off"}}), encoding="utf-8")
            (b_dir / "codev_report.json").write_text(json.dumps(
                {"info": {"size": [2160, 3840], "denoise_mode": "light"}}), encoding="utf-8")
            rc = LBm.ssim_pair_dirs("output/A", "output/B")
            log_p = TMP / "logs" / "long-baseline.json"
            eq("ssim_pair_dirs 正常返回", rc, 0)
            ok("账落在 logs 下", log_p.is_file())
            if log_p.is_file():
                r = (json.loads(log_p.read_text(encoding="utf-8")).get("rows") or [{}])[0]
                eq("同一条片和自己比是 1.0", round(float(r.get("ssim") or 0), 4), 1.0)
                eq("scale 从 size 推出来", r.get("scale"), 2)
                eq("denoise 读的是 denoise_mode", [r.get("denoise_old"),
                                                  r.get("denoise_new")], ["off", "light"])
        else:
            ok("ffmpeg 造出小片", False, "造片失败")
        ok("_first_mp4 先找 E01.mp4", LBm._first_mp4(a_dir) == a_dir / "final" / "E01.mp4")
        empty = TMP / "output" / "EMPTY"
        empty.mkdir(parents=True, exist_ok=True)
        eq("没有成片就返回 None", LBm._first_mp4(empty), None)
        LBm.ROOT = TMP
        LBm.ssim_pair_dirs(str(empty), str(empty))
        r2 = (json.loads((TMP / "logs" / "long-baseline.json").read_text(
            encoding="utf-8")).get("rows") or [{}])[0]
        ok("缺成片时给理由不编数", (r2.get("ssim") is None) and bool(r2.get("ssim_why")), r2)
    finally:
        LBm.ROOT = _real_root

print("")
print("P131 单测：%d 项通过 / %d 项失败" % (OK[0], OK[1]))
sys.exit(0 if OK[1] == 0 else 1)
