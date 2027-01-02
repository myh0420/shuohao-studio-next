# -*- coding: utf-8 -*-
"""P80 单测：把"支路口径"收成一处（lane_scope），并给所有消费点上守卫。

P79 修了五处跨支路漏，但"哪些入口该过滤、缺省是什么"仍散在 6 个文件里：
- 漏了轻剪徽标、漏了清理表格的支路列，就是这么来的；
- 更难发现的是**回程漏**：`/api/lanes/jobs` 缺省返回全表，支路工作台只要有一个
  调用点忘了带 lane，剧情短剧的任务就会混进支路列表。
这一批把口径搬进 `webapp/lane_scope.py`，并让每个入口"报名"（ENDPOINTS）。
本文件除了跑纯函数与 handler，还用**静态守卫**锁住"以后新增入口必须表态"。

跑法：python tests/lanes/selftest_p80_batch.py
不联网、不碰真实 jobs.db；落盘目录全在临时目录里。
"""
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WEBAPP = ROOT / "webapp"
for p in (str(ROOT / "scripts"), str(WEBAPP)):
    if p not in sys.path:
        sys.path.insert(0, p)
os.environ.setdefault("LANES_ROOT", str(ROOT))

PASS = []
FAIL = []


def ok(name, cond, detail=""):
    if cond:
        PASS.append(name)
    else:
        FAIL.append("%s %s" % (name, ("| " + str(detail)) if detail else ""))


def eq(name, got, want):
    ok(name, got == want, "got=%r want=%r" % (got, want))


# ── 1. 纯函数 ────────────────────────────────────────────────────────
import lane_scope as ls

eq("lane_of: 显式 talk", ls.lane_of({"lane": "talk"}), "talk")
eq("lane_of: 空串当 drama", ls.lane_of({"lane": ""}), "drama")
eq("lane_of: None 当 drama", ls.lane_of({"lane": None}), "drama")
eq("lane_of: 缺字段当 drama", ls.lane_of({"id": "x"}), "drama")
eq("lane_of: 大小写与空格归一", ls.lane_of({"lane": "  CUT "}), "cut")

eq("norm_scope: 空串走缺省", ls.norm_scope("", "drama"), "drama")
eq("norm_scope: `*` 归一成 all", ls.norm_scope("*"), "all")
eq("norm_scope: `ANY` 归一成 all", ls.norm_scope("ANY"), "all")
eq("norm_scope: 具体支路原样", ls.norm_scope("Talk"), "talk")

eq("scope_for: jobs.list 缺省 all（公用接口不改口径）",
   ls.scope_for("jobs.list", ""), "all")
eq("scope_for: lanes.jobs 缺省 lanes（不含 drama）",
   ls.scope_for("lanes.jobs", ""), "lanes")
eq("scope_for: job.restart 缺省 drama", ls.scope_for("job.restart"), "drama")
eq("scope_for: 显式值优先于缺省", ls.scope_for("jobs.list", "drama"), "drama")
try:
    ls.scope_for("no.such.entry", "")
    ok("scope_for: 未登记入口必须报错", False)
except KeyError:
    ok("scope_for: 未登记入口必须报错", True)

ok("match: all 全过", ls.match({"lane": "talk"}, "all")
   and ls.match({"lane": None}, "all"))
ok("match: lanes 伪口径挡住 drama、放过 talk",
   (not ls.match({"lane": None}, "lanes")) and ls.match({"lane": "talk"}, "lanes"))
ok("match: 具体支路只认自己",
   ls.match({"lane": "cut"}, "cut") and not ls.match({"lane": "cut"}, "talk"))
ok("match: 不认识的支路名一行都不给", not ls.match({"lane": "talk"}, "bogus"))

ok("allows: 看门狗不碰 talk", not ls.allows("watchdog", {"lane": "talk"}))
ok("allows: 看门狗认历史 null 行（当 drama）", ls.allows("watchdog", {"lane": None}))
ok("allows: 主线重启不碰 reverse", not ls.allows("job.restart", {"lane": "reverse"}))
ok("allows: 趋势只认 drama", not ls.allows("trend", {"lane": "cut"}))

_rows = {"d1": {"lane": "drama"}, "t1": {"lane": "talk"}, "t2": {"lane": ""},
         "c1": {"lane": "cut"}}
eq("filter_rows(dict): lanes 只留支路", sorted(ls.filter_rows(_rows, "lanes")), ["c1", "t1"])
eq("filter_rows(list): drama 把 null 也算进来",
   sorted(r.get("lane") or "drama" for r in ls.filter_rows(list(_rows.values()), "drama")),
   ["drama", "drama"])
eq("count_by_lane", ls.count_by_lane(_rows), {"drama": 2, "talk": 1, "cut": 1})
eq("count_by_lane: 空表", ls.count_by_lane({}), {})

# 登记表本身：每个入口都得写清缺省，且缺省必须是合法口径
eq("ENDPOINTS 七个入口", sorted(ls.ENDPOINTS), sorted([
    "jobs.list", "lanes.jobs", "jobs.delete", "job.restart", "watchdog", "runs.gc", "trend"]))
_bad = [k for k, v in ls.ENDPOINTS.items()
        if v not in (ls.SCOPE_ALL, ls.SCOPE_LANES) + tuple(ls.LANE_ORDER)]
eq("ENDPOINTS 缺省值都合法", _bad, [])

# ── 2. 口径账（滚动账，体积必须封顶）──────────────────────────────────
_tmp = Path(tempfile.mkdtemp(prefix="p80_journal_"))
try:
    for i in range(3):
        ls.journal(_tmp, "jobs.list", "drama", 39 + i, ms=17,
                   extra={"all": 414, "by_lane": {"drama": 39, "talk": 214}})
    _rows_j = ls.read_journal(_tmp, 10)
    eq("账写了 3 行", len(_rows_j), 3)
    eq("账：最后一行 rows 是 41", _rows_j[-1]["rows"], 41)
    eq("账：ep/scope 记对", (_rows_j[-1]["ep"], _rows_j[-1]["scope"]), ("jobs.list", "drama"))
    eq("账：by_lane 原样保留", _rows_j[-1]["by_lane"]["talk"], 214)
    eq("journal_state 与文件一致", ls.journal_state(_tmp)[0], 3)
    eq("read_journal 只取最近 n 行", len(ls.read_journal(_tmp, 2)), 2)
    # 坏行不影响读
    with open(_tmp / ls.JOURNAL_NAME, "a", encoding="utf-8") as f:
        f.write("{not json}\n")
    ok("坏行跳过、不抛", len(ls.read_journal(_tmp, 10)) == 3)
    # 封顶：cap=5 时超过 cap+slack 会整表重写，行数必须落回来
    # （P81 起 journal 默认节流，这里显式 throttle=0，验的是"封顶"不是"节流"）
    for i in range(60):
        ls.journal(_tmp, "lanes.jobs", "talk", 1, cap=5, throttle=0)
    _n = len((_tmp / ls.JOURNAL_NAME).read_text(encoding="utf-8").splitlines())
    ok("账本会封顶（不会无限长）", _n <= 45, "lines=%d" % _n)
    ok("封顶后仍在记最新的", ls.read_journal(_tmp, 1)[-1]["ep"] == "lanes.jobs")
    ok("账本文件很小", (_tmp / ls.JOURNAL_NAME).stat().st_size < 12000,
       (_tmp / ls.JOURNAL_NAME).stat().st_size)
    # 写不进去也不抛（拿一个"目录位置是文件"的路径打它）
    _bad_dir = _tmp / "iam_a_file"
    _bad_dir.write_text("x", encoding="utf-8")
    ls.journal(_bad_dir, "jobs.list", "all", 1)
    ok("账写失败不抛（不能反过来打挂接口）", True)
finally:
    shutil.rmtree(_tmp, ignore_errors=True)

# ── 3. handler：/api/jobs 与 /api/lanes/jobs 的缺省口径 ───────────────
import handlers_jobs as hj
import handlers_lanes as hl
import server


class _Ctx:
    def __init__(self, qs=None, data=None):
        self.qs = qs or {}
        self.data = data or {}
        self.body = b""
        self.m = None


class _Self:
    def __init__(self):
        self.sent = None
        self.headers = None
        self.code = None

    def _send_json(self, obj, headers=None, code=200):
        self.sent = obj
        self.headers = headers or {}
        self.code = code


def _job(lane, status="done"):
    return {"status": status, "lane": lane, "output_rel": "", "output_dir": "",
            "steps": [], "errors": [], "warnings": [], "config": {}}


_fake = {
    "d1": dict(_job("drama"), started_at="2026-01-01 00:00:00"),
    "d2": dict(_job(None), started_at="2026-01-02 00:00:00"),      # 历史行
    "t1": dict(_job("talk"), started_at="2026-01-03 00:00:00"),
    "r1": dict(_job("reverse"), started_at="2026-01-04 00:00:00"),
    "c1": dict(_job("cut"), started_at="2026-01-05 00:00:00"),
}


def _call_jobs(qs):
    fake = _Self()
    h = hj.Jobs_Mixin()
    h._send_json = fake._send_json
    hj.Jobs_Mixin._h_get_jobs(h, _Ctx(qs))
    return fake


def _call_lanes(qs):
    fake = _Self()

    def _send(obj, headers=None, code=200):
        fake.payload = obj
        fake.sent = obj.get("items") if isinstance(obj, dict) else obj
        fake.headers = headers or {}
        fake.code = code

    h = hl.Lanes_Mixin()
    h._send_json = _send
    hl.Lanes_Mixin._h_get_lanes_jobs(h, _Ctx(qs))
    return fake


_old = (hj.deps.jobs, hl.deps.jobs, hj.deps.JOBS_DIR, server.JOBS_DIR)
_tmp2 = Path(tempfile.mkdtemp(prefix="p80_handlers_"))
try:
    hj.deps.jobs = _fake
    hl.deps.jobs = _fake
    hj.deps.JOBS_DIR = _tmp2
    server.JOBS_DIR = _tmp2

    f = _call_jobs({})
    eq("/api/jobs 缺省仍是全量（公用接口）", len(f.sent), 5)
    eq("/api/jobs 缺省头 all", f.headers.get("X-Jobs-Lane"), "all")
    ok("/api/jobs 回口径账行数", "/" in (f.headers.get("X-Jobs-Scope-Log") or ""),
       f.headers.get("X-Jobs-Scope-Log"))

    f = _call_jobs({"lane": ["drama"]})
    eq("lane=drama 含历史 null 行", sorted(x["id"] for x in f.sent), ["d1", "d2"])
    f = _call_jobs({"lane": ["lanes"]})
    eq("lane=lanes 只给支路", sorted(x["id"] for x in f.sent), ["c1", "r1", "t1"])
    eq("lane=lanes 响应头原样", f.headers.get("X-Jobs-Lane"), "lanes")

    _jr = ls.read_journal(_tmp2, 10)
    eq("一次 /api/jobs 记一行账", len(_jr), 3)
    eq("账里 ep 是 jobs.list", _jr[-1]["ep"], "jobs.list")
    eq("账里记了全表分布", _jr[-1]["by_lane"],
       {"drama": 2, "talk": 1, "reverse": 1, "cut": 1})

    f = _call_lanes({})
    eq("/api/lanes/jobs 缺省不含剧情短剧", sorted(x["id"] for x in f.sent),
       ["c1", "r1", "t1"])
    eq("/api/lanes/jobs 缺省头 lanes", f.headers.get("X-Jobs-Lane"), "lanes")
    f = _call_lanes({"lane": ["all"]})
    eq("/api/lanes/jobs?lane=all 才给全表", len(f.sent), 5)
    f = _call_lanes({"lane": ["talk"]})
    eq("/api/lanes/jobs?lane=talk 只要 talk", [x["id"] for x in f.sent], ["t1"])

    # scope-log 读口
    fake = _Self()
    h = hj.Jobs_Mixin()
    h._send_json = fake._send_json
    hj.Jobs_Mixin._h_get_jobs_scope_log(h, _Ctx({"n": ["5"]}))
    ok("scope-log 返回 items", isinstance(fake.sent.get("items"), list) and fake.sent["items"])
    ok("scope-log 带登记表（前端/排查都看得见缺省口径）",
       "jobs.list" in (fake.sent.get("endpoints") or {}))
    ok("scope-log 带上限", fake.sent.get("cap") == ls.JOURNAL_CAP)

    # ── 4. 清空按 lane（含 lanes 伪口径）────────────────────────────
    def _mk():
        return {"d1": _job("drama"), "d2": _job(None), "t1": _job("talk"),
                "t2": _job("talk"), "c1": _job("cut")}

    _od = server._delete_job_record
    _os = server._save_job
    _or = server._reparent_orphans
    server._delete_job_record = lambda jid: None
    server._save_job = lambda jid, job: None
    server._reparent_orphans = lambda ids: 0
    try:
        server.jobs = _mk()
        res = server._delete_jobs_cascade([], clear_all=True, clear_lane="lanes")
        eq("清空 lanes：支路全清，drama 一动不动", sorted(server.jobs), ["d1", "d2"])
        eq("清空 lanes：删了 3 条", res["deleted"], 3)

        server.jobs = _mk()
        res = server._delete_jobs_cascade([], clear_all=True, clear_lane="drama")
        eq("清空 drama：历史 null 行一起清", sorted(server.jobs), ["c1", "t1", "t2"])

        server.jobs = _mk()
        res = server._delete_jobs_cascade([], clear_all=True, clear_lane="all")
        eq("clear_lane=all 等同不限支路", res["deleted"], 5)

        server.jobs = _mk()
        res = server._delete_jobs_cascade([], clear_all=True, clear_lane="")
        eq("不带 lane 仍是全部（老行为）", res["deleted"], 5)

        # 重启闸：口径来自 lane_scope
        server.jobs = {"t9": _job("talk", "error"), "d9": _job("drama", "error")}
        ok_r, msg = server._do_restart("t9")
        ok("支路重启仍被拒", ok_r is False and "支路" in str(msg), msg)
        eq("支路任务状态没被改", server.jobs["t9"]["status"], "error")
    finally:
        server._delete_job_record = _od
        server._save_job = _os
        server._reparent_orphans = _or
        server.jobs = {}
finally:
    hj.deps.jobs, hl.deps.jobs, hj.deps.JOBS_DIR, server.JOBS_DIR = _old
    shutil.rmtree(_tmp2, ignore_errors=True)

# ── 5. 质量趋势：只算主线 ────────────────────────────────────────────
import quality_trend as qt
from _src import src_norm, src_of, src_path    # noqa: E402  P189：handlers_jobs 已拆子包；P191 拆包后读碎片拼接

_tmp3 = Path(tempfile.mkdtemp(prefix="p80_trend_"))
try:
    for name, lane in (("run-a", None), ("run-b", "talk"), ("run-c", "cut")):
        (_tmp3 / name).mkdir()
        (_tmp3 / name / "run.json").write_text(
            json.dumps({"created_at": "2026-01-01 00:00:00"}), encoding="utf-8")
        if lane:
            (_tmp3 / name / ".lane").write_text(lane + "\n", encoding="utf-8")
    eq("趋势只剩 drama", [r["run"] for r in qt.collect(_tmp3)], ["run-a"])
    eq("_lane_of: 无 .lane 是 drama", qt._lane_of(_tmp3 / "run-a"), "drama")
    eq("_lane_of: cut", qt._lane_of(_tmp3 / "run-c"), "cut")
    (_tmp3 / "run-d").mkdir()
    (_tmp3 / "run-d" / ".lane").write_text("\n", encoding="utf-8")
    eq("_lane_of: 空 .lane 不冒充 drama", qt._lane_of(_tmp3 / "run-d"), "unknown")
finally:
    shutil.rmtree(_tmp3, ignore_errors=True)

# ── 6. 守卫：每个消费点都必须"表过态"（防第六处漏）────────────────────
def _src(rel):
    return src_norm(rel)  # P189：分包后走垫层，且剥掉 _deps./_facts. 别名前缀


_hj = _src("handlers_jobs.py")
_hl = _src("handlers_lanes.py")
_sv = _src("server.py")
_qt = _src("quality_trend.py")
_ls = _src("lane_scope.py")

_MANIFEST = {
    "jobs.list":   (_hj, 'scope_for("jobs.list"'),
    "lanes.jobs":  (_hl, 'scope_for("lanes.jobs"'),
    "jobs.delete": (_sv, 'scope_for("jobs.delete"'),
    "job.restart": (_sv, 'allows("job.restart"'),
    "watchdog":    (_sv, 'allows("watchdog"'),
    "runs.gc":     (_hj, "lane_scope.lane_of(_j)"),
    "trend":       (_qt, 'allows("trend"'),
}
for _ep, (_body, _needle) in _MANIFEST.items():
    ok("入口 %s 走 lane_scope" % _ep, _needle in _body, _needle)

ok("lane_of 只有一份实现（handlers_jobs 里是转发）",
   "return lane_scope.lane_of(job)" in _hj
   and 'str((job or {}).get("lane") or LANE_DRAMA)' in _ls)
ok("lane_match 也是转发", "return lane_scope.match(job, scope)" in _hj)
ok("server 不再自己写 `== \"drama\"` 判支路",
   '(job.get("lane") or "drama") == "drama"' not in _sv)
ok("server 不再自己写重启支路分支",
   '(job.get("lane") or "drama") != "drama"' not in _sv)
ok("趋势 import 了 lane_scope", "import lane_scope" in _qt)
ok("支路列表缺省 lanes（回程漏已堵）", "_h_get_lanes_jobs" in _hl
   and 'scope_for("lanes.jobs"' in _hl)

# 前端守卫：/api/jobs 的每一处调用都要么走 jobsUrl、要么显式带 lane，
# 要么是"按 id 删除"（ids 白名单）/ 显式 clear_all 带 lane。注释行不算。
# P122：批量删那颗键传的是变量名（`{ ids: ids }`），语义与 `{ ids }` 同为"按 id 删除"，
# 照样进白名单；除此之外没放宽任何一类。
_ALLOW_IDS = ("{ ids }", "{ ids: ids }")
_bad_calls = []
for _f in sorted((WEBAPP / "static").glob("*.js")):
    _lines = _f.read_text(encoding="utf-8", errors="replace").splitlines()
    for _i, _ln in enumerate(_lines):
        # 只认"引号里的接口路径"：注释和 tooltip 里顺手写的 /api/jobs 不算调用点
        if not ("'/api/jobs" in _ln or '"/api/jobs' in _ln
                or "'/api/lanes/jobs" in _ln or '"/api/lanes/jobs' in _ln):
            continue
        _t = _ln.strip()
        if _t.startswith("//") or _t.startswith("*") or _t.startswith("/*"):
            continue
        _win = "\n".join(_lines[_i:_i + 7])
        _fine = ("lane=" in _ln or "jobsUrl(" in _ln or "/api/jobs/scope-log" in _ln
                 or "return API + '/api/jobs?'" in _ln      # jobsUrl 本体（拼 lane 的地方）
                 or any(a in _win for a in _ALLOW_IDS) or "clear_all" in _win)
        if not _fine:
            _bad_calls.append("%s:%d %s" % (_f.name, _i + 1, _t[:80]))
ok("前端每个 /api/jobs 调用都带口径", not _bad_calls, _bad_calls)

_core = _src("static/core.js")
_cfg = _src("static/config.js")
_html = _src("static/index.html")
_css = _src("static/app.css")
ok("core.js 有 scopeLabel/noteScopeFetch",
   "function scopeLabel(scope)" in _core and "function noteScopeFetch(res, n)" in _core)
# 回归一次真机踩到的坑：LANE_FULL 里没有 drama，只查那张表会显示成裸 "drama"
ok("范围名自带 drama（不靠 LANE_FULL）", "drama: '剧情短剧'" in _core)
ok("轮询也更新口径行（不是只有手动刷新才更新）",
   "noteScopeFetch(r, jobs.length)" in _core)
ok("概览卡片标题写范围", "data-scope-label" in _cfg and "scopeLabel(_scopeNow)" in _cfg)
eq("四张卡都有范围位", _html.count('data-scope-label'), 4)
ok("工具栏有口径小字", 'id="scopeNote"' in _html)
ok("样式有 .stat-scope / .scope-note",
   ".stat-scope {" in _css and ".scope-note {" in _css)
ok("build 号与 app-build.json 一致",
   ("const APP_BUILD = '%s'" % json.loads(_src("static/app-build.json"))["build"]) in _core)

print("=" * 60)
print("PASS %d / FAIL %d" % (len(PASS), len(FAIL)))
if FAIL:
    for f in FAIL:
        print("  ✗", f)
    sys.exit(1)
print("all good")
