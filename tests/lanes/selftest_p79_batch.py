# -*- coding: utf-8 -*-
"""P79 单测：任务队列的「支路口径」——列表过滤、清空按支路、重启/兜底不跨线、趋势不混支路。

为什么单独一批：任务队列是四个工作台共用的一张表，这一批改的全是"边界"——
- `/api/jobs` 多了 `lane=` 过滤；缺省仍返回全部（公用接口不能悄悄换口径）；
- 「清空」带上 lane，只清当前范围；
- 支路任务不许走主线重启，也不许被兜底看门狗自动拉起（会按 ①~⑪ 把支路目录重做）；
- 质量趋势（⑩ 漂移）跳过支路 run；
- 前端 scope 开关、详情分流、支路徽标（补 cut）。

本文件不联网、不碰真实 jobs.db：把 server.jobs 换成假字典，落盘函数换成空实现。
跑法：python tests/lanes/selftest_p79_batch.py
"""
import json
import os
import re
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


# ── 1. 纯函数：支路口径 ───────────────────────────────────────────────
import handlers_jobs as hj

eq("lane_of: 显式 talk", hj.lane_of({"lane": "talk"}), "talk")
eq("lane_of: 空字符串当 drama", hj.lane_of({"lane": ""}), "drama")
eq("lane_of: None 当 drama（历史行）", hj.lane_of({"lane": None}), "drama")
eq("lane_of: 字段缺失当 drama", hj.lane_of({"id": "x"}), "drama")
eq("lane_of: 大小写归一", hj.lane_of({"lane": "TALK"}), "talk")
ok("lane_match: drama 过滤不认 null? 必须认", hj.lane_match({"lane": None}, "drama"))
ok("lane_match: drama 过滤挡住 talk", not hj.lane_match({"lane": "talk"}, "drama"))
ok("lane_match: talk 过滤只认 talk", hj.lane_match({"lane": "talk"}, "talk") and
   not hj.lane_match({"lane": "cut"}, "talk"))
ok("lane_match: all / 空 / * 都不过滤",
   hj.lane_match({"lane": "talk"}, "all") and hj.lane_match({"lane": "talk"}, "") and
   hj.lane_match({"lane": "cut"}, "*"))

# ── 2. 清空按支路（server._delete_jobs_cascade）────────────────────────
import server

_orig_delete_record = server._delete_job_record
_orig_save_job = server._save_job
_orig_reparent = server._reparent_orphans
server._delete_job_record = lambda jid: None      # 不碰 .jobs/*.json
server._save_job = lambda jid, job: None          # 不写库
server._reparent_orphans = lambda ids: 0          # 不重挂父子


def _job(lane, status="done"):
    return {"status": status, "lane": lane, "output_rel": "", "steps": [],
            "errors": [], "warnings": [], "config": {}}


def _mk_jobs():
    return {
        "d1": _job("drama"),
        "t1": _job("talk"),
        "t2": _job("talk"),
        "c1": _job("cut", "error"),
        "tr": _job("talk", "running"),
    }


try:
    server.jobs = _mk_jobs()
    res = server._delete_jobs_cascade([], clear_all=True, clear_lane="talk")
    eq("清空 talk：删掉 2 条", res["deleted"], 2)
    eq("清空 talk：运行中保留", res["skipped_running"], 1)
    eq("清空 talk：剩下的正是 drama+cut+运行中的 talk",
       sorted(server.jobs), ["c1", "d1", "tr"])

    server.jobs = _mk_jobs()
    res = server._delete_jobs_cascade([], clear_all=True, clear_lane="")
    eq("清空（不带 lane）：只清终态，3 条", res["deleted"], 4)
    eq("清空（不带 lane）：运行中仍保留", sorted(server.jobs), ["tr"])

    server.jobs = _mk_jobs()
    res = server._delete_jobs_cascade([], clear_all=True, clear_lane="all")
    eq("clear_lane=all 等同不限支路", res["deleted"], 4)

    # ── 3. 支路任务不许从主线重启 ────────────────────────────────────
    server.jobs = {"t9": _job("talk", "error"), "d9": _job("drama", "running")}
    ok_restart, msg = server._do_restart("t9")
    ok("支路重启被拒", ok_restart is False, msg)
    ok("拒绝理由提到支路", "支路" in str(msg), msg)
    eq("支路任务状态没被改", server.jobs["t9"]["status"], "error")
    ok_restart, msg = server._do_restart("d9")
    ok("drama 任务不受该闸影响（照旧按状态判）",
       ok_restart is False and "仅 error/cancelled" in str(msg), msg)
    ok_restart, msg = server._do_restart("no-such-job")
    ok("不存在的任务仍是老话术", ok_restart is False and msg == "任务不存在", msg)
finally:
    server._delete_job_record = _orig_delete_record
    server._save_job = _orig_save_job
    server._reparent_orphans = _orig_reparent
    server.jobs = {}

# 兜底看门狗：源码里必须带 lane 条件（跑起来等于真重启，不做运行时验证）
_srv = (WEBAPP / "server.py").read_text(encoding="utf-8", errors="replace")
# P80：看门狗的条件从"现写 == drama"改成问 lane_scope 口径表（入口名 watchdog）。
# 断言跟着换口径，语义没变：这一条仍然是"支路任务不许被兜底守护自动拉起"。
ok("兜底看门狗只认 drama", 'allows("watchdog", job)' in _srv)
ok("重启闸在 _do_restart_locked 里（函数体内出现）",
   "不能从主线重启" in _srv)

# ── 4. 质量趋势跳过支路 run ──────────────────────────────────────────
import quality_trend as qt
from _src import src_norm, src_of  # noqa: E402  P189：handlers_jobs 已拆子包

tmp = Path(tempfile.mkdtemp(prefix="p79_trend_"))
try:
    (tmp / "run-a").mkdir()
    (tmp / "run-a" / "run.json").write_text(json.dumps({"created_at": "2026-01-01 00:00:00"}), encoding="utf-8")
    (tmp / "run-b").mkdir()
    (tmp / "run-b" / "run.json").write_text(json.dumps({"created_at": "2026-01-02 00:00:00"}), encoding="utf-8")
    (tmp / "run-b" / ".lane").write_text("talk\n", encoding="utf-8")
    (tmp / "run-c").mkdir()
    (tmp / "run-c" / "run.json").write_text(json.dumps({"created_at": "2026-01-03 00:00:00"}), encoding="utf-8")
    (tmp / "run-c" / ".lane").write_text("reverse\n", encoding="utf-8")
    (tmp / "run-d").mkdir()          # 空目录：本来就不进趋势
    rows = qt.collect(tmp)
    eq("趋势只剩 drama run", [r["run"] for r in rows], ["run-a"])
    eq("lane_of 判 talk", qt._lane_of(tmp / "run-b"), "talk")
    eq("lane_of 判 drama（无 .lane）", qt._lane_of(tmp / "run-a"), "drama")
finally:
    import shutil
    shutil.rmtree(tmp, ignore_errors=True)

# ── 5. /api/jobs 的 lane 过滤（直接调 handler，不联网）───────────────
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


def _call_jobs(qs):
    fake = _Self()
    h = hj.Jobs_Mixin()
    h._send_json = fake._send_json
    hj.Jobs_Mixin._h_get_jobs(h, _Ctx(qs))
    return fake


_fake_jobs = {
    "d1": dict(_job("drama"), output_rel="", started_at="2026-01-01 00:00:00"),
    "d2": dict(_job(None), output_rel="", started_at="2026-01-02 00:00:00"),   # 老行
    "t1": dict(_job("talk"), output_rel="", started_at="2026-01-03 00:00:00"),
    "c1": dict(_job("cut"), output_rel="", started_at="2026-01-04 00:00:00"),
}
_hj_jobs = hj.deps.jobs
_hj_dir = hj.deps.JOBS_DIR
_idx_dir = Path(tempfile.mkdtemp(prefix="p79_idx_"))
try:
    hj.deps.jobs = _fake_jobs
    hj.deps.JOBS_DIR = _idx_dir
    f = _call_jobs({"lane": ["drama"]})
    eq("lane=drama 行数", sorted(x["id"] for x in f.sent), ["d1", "d2"])
    eq("lane=drama 响应头", f.headers.get("X-Jobs-Lane"), "drama")
    f = _call_jobs({"lane": ["talk"]})
    eq("lane=talk 行数", [x["id"] for x in f.sent], ["t1"])
    f = _call_jobs({"lane": ["cut"]})
    eq("lane=cut 行数", [x["id"] for x in f.sent], ["c1"])
    f = _call_jobs({"lane": ["all"]})
    eq("lane=all 全量", len(f.sent), 4)
    eq("lane=all 响应头", f.headers.get("X-Jobs-Lane"), "all")
    f = _call_jobs({})
    eq("不带 lane 参数：全量（公用接口口径不变）", len(f.sent), 4)
    eq("不带 lane 参数响应头 all", f.headers.get("X-Jobs-Lane"), "all")
    # 行里的 lane 字段：null 归一成 drama，前端徽标据此判断
    lanes = sorted({x["lane"] for x in _call_jobs({}).sent})
    eq("行内 lane 归一", lanes, ["cut", "drama", "talk"])
    # fresh=1 + 支路过滤：索引剪枝必须按全量 rel（否则别的支路条目会被整批剪掉）
    # 用两个真实存在的目录跑：d1 → p79/idx_a，t1 → p79/idx_b
    _idxbase = ROOT / "output" / "_tests" / "p79"
    _a, _b = _idxbase / "idx_a", _idxbase / "idx_b"
    for _d in (_a, _b):
        _d.mkdir(parents=True, exist_ok=True)
        (_d / "run.json").write_text(json.dumps({"created_at": "2026-01-01 00:00:00"}),
                                     encoding="utf-8")
    try:
        hj.deps.jobs = {
            "d1": dict(_job("drama"), output_rel="output\\_tests\\p79\\idx_a",
                       started_at="2026-01-01 00:00:00", finished_at="2026-01-01 01:00:00"),
            "t1": dict(_job("talk"), output_rel="output\\_tests\\p79\\idx_b",
                       started_at="2026-01-02 00:00:00", finished_at="2026-01-02 01:00:00"),
        }
        ipath = Path(_idx_dir) / "list_index.json"
        _call_jobs({"lane": ["all"], "fresh": ["1"]})
        _n_all = len((json.loads(ipath.read_text(encoding="utf-8")).get("entries") or {}))
        eq("fresh=all 后索引写了两条", _n_all, 2)
        _call_jobs({"lane": ["drama"], "fresh": ["1"]})
        _ent2 = (json.loads(ipath.read_text(encoding="utf-8")).get("entries") or {})
        eq("fresh=drama 后 talk 条目仍在（剪枝按全量）", sorted(_ent2), sorted(["output\\_tests\\p79\\idx_a",
                                                                     "output\\_tests\\p79\\idx_b"]))
        # 反过来：任务真被删了，条目就该被剪掉，语义不能缩水
        hj.deps.jobs = {"d1": dict(_job("drama"), output_rel="output\\_tests\\p79\\idx_a",
                              started_at="2026-01-01 00:00:00", finished_at="2026-01-01 01:00:00")}
        _call_jobs({"lane": ["drama"], "fresh": ["1"]})
        _ent3 = (json.loads(ipath.read_text(encoding="utf-8")).get("entries") or {})
        eq("任务删了条目也会被剪掉", sorted(_ent3), ["output\\_tests\\p79\\idx_a"])
    finally:
        for _d in (_a, _b):
            try:
                import shutil as _sh
                _sh.rmtree(_d, ignore_errors=True)
            except Exception:
                pass
finally:
    hj.deps.jobs = _hj_jobs
    hj.deps.JOBS_DIR = _hj_dir
    import shutil
    shutil.rmtree(_idx_dir, ignore_errors=True)

# 索引剪枝用的是全量 jobs（源码级锁定：防止以后有人改回"按过滤后结果剪"）
_hj_src = src_norm("handlers_jobs.py")  # P189：剥别名前缀
ok("剪枝用全量 jobs.values()",
   '_keep_rels = {(j.get("output_rel") or "") for j in jobs.values()}' in _hj_src)
ok("fresh 不再从空索引重建",
   '_idx = ({"v": list_view.VIEW_VER, "entries": {}}' not in _hj_src)

# ── 6. 前端接线（静态检查：没有浏览器也要能挡住"改回去"）──────────────
_core = (WEBAPP / "static" / "core.js").read_text(encoding="utf-8", errors="replace")
_jobs = (WEBAPP / "static" / "jobs.js").read_text(encoding="utf-8", errors="replace")
_cfg = (WEBAPP / "static" / "config.js").read_text(encoding="utf-8", errors="replace")
_idx_html = (WEBAPP / "static" / "index.html").read_text(encoding="utf-8", errors="replace")
_css = (WEBAPP / "static" / "app.css").read_text(encoding="utf-8", errors="replace")

ok("core.js 有 jobsUrl 拼装器", "function jobsUrl(qs)" in _core)
ok("jobsUrl 默认只 drama", "'lane=drama'" in _core)
ok("核心列表改用 jobsUrl", "fetch(jobsUrl('with_steps=1'))" in _core)
ok("概览也用同一 scope", "fetch(jobsUrl('with_steps=1'))" in _cfg)
ok("清空带 lane", "clear_all: true, lane: scope" in _core)
ok("scope 开关容器存在", 'id="jobsScope"' in _idx_html and 'id="dashScope"' in _idx_html)
ok("scope 样式存在", ".scope-tab.on" in _css)
ok("徽标含 cut", "cut: '✂ 轻剪'" in _core)
ok("卡片对支路行隐藏兜底", "(j.lane || 'drama') === 'drama' ? `<button class=\"btn btn-${j.fallback_enabled" in _core)
ok("卡片给支路行一个工作台入口", "↗ 支路工作台" in _core)
ok("详情有支路说明条", "function laneDetailNoticeHtml" in _jobs)
ok("详情按 lane 分流", "const dramaOnly = (html) => (isLane ? '' : html);" in _jobs)
ok("支路详情不渲染六步向导", "if (!isLane) {" in _jobs and "renderWizard(job);" in _jobs)
ok("支路详情不回填新建表单", "// ★ 支路任务不回填" in _jobs)
ok("复用下拉只要 drama", "fetch(API + '/api/jobs?lane=drama')" in _jobs)
ok("向导圆点要全量（不多也不少）", "lane=all" in (WEBAPP / "static" / "wizard.js").read_text(encoding="utf-8", errors="replace"))
ok("清理旧 run 的表格有支路列", "laneLabel(it.lane)" in _jobs)

print("=" * 60)
print("PASS %d / FAIL %d" % (len(PASS), len(FAIL)))
if FAIL:
    for f in FAIL:
        print("  ✗", f)
    sys.exit(1)
print("all good")
