# -*- coding: utf-8 -*-
"""P130 单测：步骤的 ok 跟着 errors 走 / 预热权重换「点开某条」信号 /
访问账按天记 30 天窗口 / 耗时小表加条数列 / 长片基线并排补画质 SSIM /
表单给「体积·耗时」双向预估。

跑法（项目根目录为 cwd，PYTHONPATH 含 scripts、webapp、tests/lanes）：
    python tests/lanes/selftest_p130_batch.py

原则同前几批：纯函数真跑；页面上的函数抽出来丢进 node 真跑；Runner 用真 Step
在临时目录里整条跑一遍（不打桩、不替它编状态）；只有需要 ffmpeg 才动 ffmpeg。
"""
import importlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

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
PIPE = (ROOT / "webapp" / "pipeline.py").read_text(encoding="utf-8")
LB = (ROOT / "tests" / "lanes" / "long_baseline.py").read_text(encoding="utf-8")
TMP = Path(tempfile.mkdtemp(prefix="p130ut_"))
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
    PL = importlib.import_module("pipeline")
    _imp2 = ""
except Exception as e:                                   # noqa: BLE001
    PL, _imp2 = None, str(e)[:200]
try:
    LBm = importlib.import_module("long_baseline")
    _imp3 = ""
except Exception as e:                                   # noqa: BLE001
    LBm, _imp3 = None, str(e)[:200]

print("[0] 模块与控制台")
eq("handlers_lanes 能导入", _imp, "")
eq("pipeline 能导入", _imp2, "")
eq("long_baseline 能导入", _imp3, "")

# ---------------------------------------------------------------- [1] 访问账 v2
print("[1] 访问账：打开 vs 点开、按天记、30 天裁剪")


def _fresh_visit():
    """把账指到临时文件，并把内存里的那份清掉（否则测的是上一个用例的状态）。"""
    p = TMP / ("visit_%d.json" % (int(time.time() * 1000000) % 1000000))
    HL.timebook._visit_path = lambda: p
    HL._VISIT["doc"] = None
    HL._VISIT["dirty"] = 0
    HL._VISIT["t"] = 0.0
    return p


def _flush():
    HL._visit_save(HL._VISIT["doc"] or {})


if HL is not None:
    p1 = _fresh_visit()
    HL.lane_visit_note("codev")                 # 打开支路
    HL.lane_visit_note("codev")
    HL.lane_visit_note("codev", "open")         # 点开一条 = 3
    _flush()
    w = HL.lane_visit_weights()
    eq("两次打开 + 一次点开 = 权重 6", w.get("codev"), 6.0)

    p2 = _fresh_visit()
    for _ in range(20):
        HL.lane_visit_note("talk")
    _flush()
    eq("二十次打开封顶 7", HL.lane_visit_weights().get("talk"), 7.0)

    # 逐日窗口：今天算、10 天前不算
    p3 = _fresh_visit()
    today = time.strftime("%Y-%m-%d")
    oldd = time.strftime("%Y-%m-%d", time.localtime(time.time() - 10 * 86400))
    doc = {"cut": {"days": {today: {"v": 1, "o": 0}, oldd: {"v": 9, "o": 9}}, "n": 20}}
    eq("窗口内只认今天的 1 次", HL.lane_visit_weights(doc=doc).get("cut"), 2.0)
    eq("窗口放到 30 天，十几天前那笔算进来", HL.lane_visit_weights(30, doc=doc).get("cut"), 7.0)
    ok("十几天前的日子在 7 天窗口里不出现在表里",
       HL.lane_visit_weights(1, doc={"cut": {"days": {oldd: {"v": 3, "o": 0}}}}).get("cut") is None)

    # 老格式（只有 n/last）兼容：窗口内按"开过一次"算（权重 2），不搬累计数
    eq("老格式窗口内按一次打开算（权重 2）",
       HL.lane_visit_weights(doc={"drama": {"n": 12, "last": time.strftime("%Y-%m-%d %H:%M:%S")}}).get("drama"),
       2.0)
    eq("老格式窗口外不出现",
       HL.lane_visit_weights(doc={"drama": {"n": 12, "last": "2020-01-01 08:00:00"}}).get("drama"),
       None)
    eq("传整份 doc 当 lanes 也不炸（顶层 v/lanes 两个键）",
       HL.lane_visit_weights(doc={"v": 2, "lanes": {}}), {})

    # 老格式迁移：再记一次之后变成按天记，且 n=12 不被搬进今天
    p4 = _fresh_visit()
    HL._VISIT["doc"] = {"drama": {"n": 12, "last": "2020-01-01 08:00:00"}}
    HL.lane_visit_note("drama")
    rec = HL._VISIT["doc"]["drama"]
    ok("迁移后有 days", isinstance(rec.get("days"), dict))
    eq("迁移后今天只记 1 次（累计 12 没搬进来）", rec["days"][today]["v"], 1)
    eq("迁移后累计 n 继续往上加", rec["n"], 13)

    # 30 天裁剪
    p5 = _fresh_visit()
    very = time.strftime("%Y-%m-%d", time.localtime(time.time() - 40 * 86400))
    HL._VISIT["doc"] = {"cut": {"days": {very: {"v": 5, "o": 0}}}}
    HL.lane_visit_note("cut")
    ok("40 天前那一格被裁掉", very not in HL._VISIT["doc"]["cut"]["days"])
    ok("今天那格还在", today in HL._VISIT["doc"]["cut"]["days"])

    # 空 lane / 怪 kind
    p6 = _fresh_visit()
    HL.lane_visit_note("")
    ok("空 lane 不记（账还是空）", HL._VISIT["doc"] is None)
    HL.lane_visit_note("talk", "OPEN")          # 大小写不该分出两档
    eq("kind 大小写归一（OPEN 记成点开）", HL._VISIT["doc"]["talk"]["days"][today]["o"], 1)
    HL.lane_visit_note("talk", "whatever")
    eq("认不出的 kind 落回打开", HL._VISIT["doc"]["talk"]["days"][today]["v"], 1)

    # 落盘格式 v2
    p7 = _fresh_visit()
    HL.lane_visit_note("reverse")
    HL._visit_save(HL._VISIT["doc"])
    _doc = json.loads(p7.read_text(encoding="utf-8"))
    eq("落盘的版本号是 2", _doc.get("v"), 2)
    ok("落盘里有 days", isinstance((_doc.get("lanes") or {}).get("reverse", {}).get("days"), dict))

    p8 = _fresh_visit()
    HL.lane_visit_note("all")
    ok("「全部」页签不记账（它不是一个支路）", HL._VISIT["doc"] is None)

    # 节流落盘期间，权重必须看得见内存里最新的那一笔（真机撞到过"连点两次都是 4.0"）
    p9 = _fresh_visit()
    HL.lane_visit_note("codev", "open")
    eq("刚点开那一下立刻算进权重（不等落盘）", HL.lane_visit_weights().get("codev"), 4.0)

# ---------------------------------------------------------------- [2] 点开的记账口
print("[2] 「点开某条」的接口与调用点")
ok("后端有 _h_post_job_open_note", "_h_post_job_open_note" in HLANE)
ok("路由注册了 open-note", "open-note$" in SRV and "_h_post_job_open_note" in SRV)
ok("接口记 open 而不是 visit", 'lane_visit_note(lane, "open")' in HLANE)
ok("任务不在表里回 404", "任务不存在" in HLANE.split("def _h_post_job_open_note")[1][:900])
ok("前端只在手动点开时打这个接口（silent 不打）",
   "if (!silent) {" in JS and "'/open-note'" in JS)
ok("轮询那一支（silent=true）不会把点开次数刷上去",
   JS.count("open-note") == 1)

# ---------------------------------------------------------------- [3] 步骤判定
print("[3] 步骤的 ok 跟着 errors 走（真跑 Runner）")
ok("Runner 里记了进场时的 errors 长度", "_err_before = len(_errs)" in PIPE)
ok("正常返回也看增量", "len(_errs) > _err_before" in PIPE)
ok("判 fail 的那条带上最后一句", '"stderr": _why[:400]' in PIPE)


def _run_pipe(steps, with_errors=True, cfg=None):
    d = {"cfg": dict(cfg or {}), "steps": [], "warnings": [], "errors": [] if with_errors else None,
         "notify": lambda: None, "output_path": TMP, "job_id": "p130ut",
         "stage_on": lambda g: True, "stage_skip": lambda *a, **k: None,
         "is_cancelled": lambda: False}
    ctx = SimpleNamespace(**d)
    res = PL.Runner(steps).run(ctx)
    return ctx, res


if PL is not None:
    def _s_plain(ctx):
        return None

    def _s_bad(ctx):
        # 模拟 ctx.run() 的 strict 失败：记一句致命话，然后自己 return（不抛）
        ctx.errors.append("C4 逐帧: 渲染器退出码 1")
        return None

    def _s_ok(ctx):
        ctx.steps and None
        return None

    ctx, res = _run_pipe([PL.Step("C1", _s_plain, label="C1 剪辑表"),
                          PL.Step("C4", _s_bad, label="C4 逐帧"),
                          PL.Step("C6", _s_ok, label="C6 成片")])
    by = {s.get("name"): s for s in ctx.steps}
    # 步骤条本身是 ctx.run() 往 steps 里写的；这里三个 fn 都没起子进程，
    # 所以表里只该有"被判 fail 之后补上的那一行"——这正好量出"绿步红任务"被改成
    # "红步红任务"时，页面会从"什么都看不到"变成"看得见是哪一步、为什么"。
    eq("只有出问题那一步进了步骤表", sorted(by.keys()), ["C4 逐帧"])
    eq("记了 errors 的那步判 fail", by.get("C4 逐帧", {}).get("status"), "fail")
    ok("fail 那行带上了原因", "渲染器退出码 1" in (by.get("C4 逐帧", {}).get("stderr") or ""))
    ok("没记 errors 的步骤不补行（不凭空造步骤）",
       "C1 剪辑表" not in by and "C6 成片" not in by)
    ok("warnings 里补了一条（人不必点开才发现）",
       any("C4 逐帧" in w for w in ctx.warnings))
    eq("errors 原样保留（不吞）", ctx.errors, ["C4 逐帧: 渲染器退出码 1"])

    # 早退：步骤 return 带 steps 的字典，也要先被判 fail
    def _s_bail(ctx):
        ctx.errors.append("C1 剪辑表: 表不是合法 JSON")
        return {"steps": ctx.steps, "errors": list(ctx.errors)}

    ctx2, res2 = _run_pipe([PL.Step("C1", _s_bail, label="C1 剪辑表")])
    eq("早退也判 fail", (ctx2.steps[-1] or {}).get("status"), "fail")
    ok("早退把原因写在步骤行上", "不是合法 JSON" in (ctx2.steps[-1].get("stderr") or ""))

    # errors 属性存在但是 None（主线上下文的真实形态：列表在、没人往里写）
    def _s_noop(ctx):
        return None

    try:
        ctx3, res3 = _run_pipe([PL.Step("①", _s_noop, label="① 拆章")], with_errors=False)
        eq("errors 为 None 的上下文照常跑完", ctx3.steps[-1].get("status") if ctx3.steps else None, None)
        ok("errors 为 None 时不会凭空补 fail 行", not ctx3.steps)
    except Exception as e:                                # noqa: BLE001
        ok("errors 为 None 的上下文照常跑完", False, str(e)[:120])

# ---------------------------------------------------------------- [4] 列表行
print("[4] 列表行的失败原因")
ok("单数 error 优先", "it.error || row.error" in JS)
ok("再退到复数 errors 的最后一条", "es[es.length - 1]" in JS)
ok("两样都没有才写「未回传」", "失败（原因未回传）" in JS)
ok("落库前把 errors 末句镜像成 error",
   '_errs = job.get("errors")' in SRV
   and 'job["error"] = str(_errs[-1])[:400]' in SRV
   and '== "error" and isinstance(_errs, list) and _errs' in SRV)

# 行自己也画原因：P130 之前「为什么挂」只在批次面板（.brow）与详情页出现，
# 支路列表行（.job）永远是四个字「还没出片」。这里把 whyLine 抽进 node 真跑。
ok("列表行模板调用了 whyLine", "whyLine(j)" in JS)
ok("原因行有样式（警示色 + 单行省略）",
   ".job .whyline{" in HTML and "text-overflow:ellipsis" in HTML.split(".job .whyline{")[1][:220])
_why_body = """
%s
%s
const out = {
  nil: whyLine(null),
  okrow: whyLine({status: 'ok', error: 'C6 缺 frames'}),
  errNoMsg: whyLine({status: 'error'}),
  errSingle: whyLine({status: 'error', error: 'C6 合成质检: 缺 frames/frames.json'}),
  errList: whyLine({status: 'error', errors: ['a: 一', 'b: 二']}),
  errLong: whyLine({status: 'error', error: 'x'.repeat(200)}),
  errEsc: whyLine({status: 'error', error: '<bad> & "q"'}),
};
""" % (ESC_JS, _js.func_of(JS, "whyLine"))
_w, _werr = _js.run_node([], _why_body, timeout=60)
_w = _w or {}
ok("whyLine 在 node 里跑得起来", _werr == "", _werr)
eq("null 不画", _w.get("nil"), "")
eq("成功的行不画", _w.get("okrow"), "")
eq("失败但没原因不画（不编一句）", _w.get("errNoMsg"), "")
ok("失败行把原因写出来", "缺 frames/frames.json" in str(_w.get("errSingle")),
   str(_w.get("errSingle"))[:120])
ok("没有单数 error 时退到 errors 最后一条", "b: 二" in str(_w.get("errList")),
   str(_w.get("errList"))[:120])
ok("长原因截到 96 字（不撑行高）",
   len(str(_w.get("errLong")).split(">", 1)[-1].split("<")[0]) <= 96,
   str(_w.get("errLong"))[:140])
ok("原因里的尖括号被转义（不当 HTML 吃）",
   "&lt;bad&gt;" in str(_w.get("errEsc")) and "&amp;" in str(_w.get("errEsc")),
   str(_w.get("errEsc"))[:140])

# ---------------------------------------------------------------- [5] 小表条数列
print("[5] 耗时小表的条数列")
if HL is not None:
    doc = {"history": [{"at": "2026-12-27 20:00:00",
                        "rows": [{"lane": "talk", "cold_ms": 821.5, "jobs": 226},
                                 {"lane": "全部", "cold_ms": 900.0, "hot_ms": 500.0,
                                  "bytes": 12345, "jobs": 431}]},
                       {"at": "2026-12-27 19:00:00",
                        "rows": [{"lane": "talk", "cold_ms": 700.0}]}]}
    th = HL.trim_time_hist(doc)
    eq("两期都留着", len(th), 2)
    eq("有「全部」那期带条数", th[0].get("jobs"), 431)
    eq("老账没有这一列就是 None（不拿行数冒充）", th[1].get("jobs"), None)
    eq("只挑 lane 与 cold_ms 两列", sorted(th[0]["rows"][0].keys()), ["cold_ms", "lane"])

ok("服务端探针把条数写进账", '"jobs": cnt' in SRV and 'len((json.loads' in SRV)
ok("页面表头有「条数」", ">条数<" in JS or "'>条数</th>'" in JS.replace('"', "'"))

hist = [{"at": "2026-12-27 20:00:00", "jobs": 431,
         "rows": [{"lane": "talk", "cold_ms": 821.5}, {"lane": "codev", "cold_ms": 1200.0}]},
        {"at": "2026-12-27 19:00:00", "jobs": None,
         "rows": [{"lane": "talk", "cold_ms": 700.0}]}]
_body = """
const hist = %s;
const out = (function () {
  const h = ltFoldHtml(hist);
  return {has: h.indexOf('条数') >= 0,
          n431: h.indexOf('>431<') >= 0, dash: h.indexOf('>—<') >= 0};
})();
""" % json.dumps(hist)
_d, _err = _js.run_node([_js.const_of(JS, "LT_LANES"), _js.func_of(JS, "ltHasKey"),
                          _js.func_of(JS, "ltGapHeadTxt"), _js.func_of(JS, "ltFoldHtml"), ESC_JS],
                        _body, timeout=60)
_d = _d or {}
ok("小表那段在 node 里跑得起来", _err == "", _err)
eq("小表真跑出「条数」列", _d.get("has"), True)
eq("真跑出 431 这一格", _d.get("n431"), True)
eq("老账那期画「—」", _d.get("dash"), True)

# ---------------------------------------------------------------- [6] 表单双向预估
print("[6] 表单的体积 / 耗时预估")
ok("页面有 codevCostHint 元素", 'id="codevCostHint"' in HTML)
ok("常量表按 16.5 秒片两档折算", "CV_DN" in JS and "6.487 / 16.5" in JS and "3.037 / 16.5" in JS)

_cost_body = """
const box = {};
const EL = {codevCostHint: box, codevScale: {value: '2'}, codevDenoise: {value: 'light'}};
function $(id) { return EL[id] || null; }
function cvTableSeconds() { return 16.5; }
function cvCostNow() { return null; }
function cvCostDelta() { return ''; }
function cvLastCost() { return null; }
// P133：cvCostHint 现在会去看服务端账里有没有这一档（1080 档也会报实账），
// 所以桩里要有 cvCostKey 与页面那个 S；这一趟 last 是空的，用来验"没账就照实说没有"。
function cvCostKey() { return '1080|na|full'; }
// P141：没账那一句现在带"另一种片子在哪"，走的是 box.innerHTML（要挂一条回切口径的链接）。
// 桩里的 box 是普通对象，textContent 不会随 innerHTML 同步，所以读 innerHTML。
function cvKindCounts() { return {full: 0, try: 0}; }
function cvAnonBaseKey(k) { return String(k || '').split('|').slice(0, 2).join('|'); }
const S = {codevCost: {has: false, last: {}, kind: '', elsewhere: {by_bucket: {}}}};
// P153：成本格上多了"按上次用的档摆好了"这句与其档位对照，桩里给两个空值即可。
var cvKeySavedSay = '';
var cvKeyRestoredKey = '';
%s
%s
const out = (function () {
  cvCostHint();
  const t1 = box.textContent;
  EL.codevDenoise.value = 'off';
  cvCostHint();
  const t2 = box.textContent;
  EL.codevScale.value = '1';
  cvCostHint();
  return {t1: t1, t2: t2, t3: box.innerHTML};
})();
""" % (ESC_JS + _js.const_of(JS, "CV_DN") + ";", _js.func_of(JS, "cvCostHint"))
_c, _cerr = _js.run_node([], _cost_body, timeout=60)
_c = _c or {}
ok("cvCostHint 在 node 里跑得起来", _cerr == "", _cerr)
ok("轻降噪档报出体积 3.0 MB", "3.0 MB" in str(_c.get("t1")), str(_c.get("t1"))[:120])
ok("轻降噪档报出 178 秒", "178 秒" in str(_c.get("t1")), str(_c.get("t1"))[:160])
ok("切到关降噪，两档对调（6.5 MB / 162 秒）",
   "6.5 MB" in str(_c.get("t2")) and "162 秒" in str(_c.get("t2")), str(_c.get("t2"))[:160])
ok("1080 档明说不在账里", "1080 档不在这本账里" in str(_c.get("t3")), str(_c.get("t3"))[:160])
ok("文案写明是外推口径", "外推" in str(_c.get("t1")))
ok("清晰度与降噪都挂了 change", "['codevScale', 'codevDenoise']" in JS)

# ---------------------------------------------------------------- [7] 并排补画质
print("[7] 长片基线并排表的画质差")
ok("有 _ssim_of", "def _ssim_of" in LB)
ok("并排行里带 ssim 字段", 'row["ssim"] = None' in LB)
ok("缺成片时给理由而不是编数", 'row["ssim_why"]' in LB)
ok("打印里带 SSIM", "画质 SSIM" in LB)

if LBm is not None:
    _blue = TMP / "blue.mp4"
    _red = TMP / "red.mp4"
    for p, col in ((_blue, "blue"), (_red, "red")):
        subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                        "-f", "lavfi", "-i", "color=c=%s:s=128x72:d=1:r=10" % col,
                        "-pix_fmt", "yuv420p", str(p)], check=False, timeout=120)
    if _blue.is_file() and _red.is_file():
        v_same = LBm._ssim_of(_blue, _blue)
        v_diff = LBm._ssim_of(_blue, _red)
        ok("同一条片和自己比 SSIM = 1.0", v_same is not None and abs(v_same - 1.0) < 1e-6, v_same)
        ok("蓝对红 SSIM 明显小于 1", v_diff is not None and v_diff < 0.9, v_diff)
    else:
        ok("ffmpeg 能造出两条小片", False, "造片失败")
    # 缺 mp4：并排只给理由，不炸
    doc_new = {"when": "2026-12-28 10:00:00", "runs": [
        {"scale": 2, "hi": "", "sec": 100.0, "bytes": 3000000, "denoise": "light"}]}
    old_p = TMP / "old.json"
    old_p.write_text(json.dumps({"when": "2026-12-27 10:00:00", "runs": [
        {"scale": 2, "hi": "", "sec": 162.1, "bytes": 6487000, "denoise": "off"}]}, ensure_ascii=False),
        encoding="utf-8")
    try:
        vs = LBm.compare_docs(doc_new, "", str(old_p), TMP / "new.json")
        row = (vs.get("rows") or [{}])[0]
        eq("缺成片路径时 ssim 留空", row.get("ssim"), None)
        ok("并给了理由", bool(row.get("ssim_why")), row.get("ssim_why"))
        eq("其余几列照旧算（秒 -38.3%）", row.get("sec_pct"), -38.3)
        eq("体积差照旧算（-53.8%）", row.get("bytes_pct"), -53.8)
    except Exception as e:                                # noqa: BLE001
        ok("缺成片时并排不炸", False, str(e)[:160])

print("")
print("P130 单测：%d 项通过 / %d 项失败" % (OK[0], OK[1]))
sys.exit(0 if OK[1] == 0 else 1)
