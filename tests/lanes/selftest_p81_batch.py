# -*- coding: utf-8 -*-
"""P81 单测：守卫扩到路由表 + 口径账的写放大治理（节流 + 客户端指纹）。

P80 把口径收成一处，并在文末留了四条建议。这一批做前两条：
1. 守卫不能只盯"已知的七个入口"——路由表里新增一条 `/api/jobs/xxx` 就该红。
   做法：把 `server.py` 的路由表当数据读出来，凡路径含 `jobs` 的都必须能归类
   （scoped 列表 / per-id 单条 / 只读账），归不了类就是漏。
2. 账本每 2 秒一行，一天能写 6MB。改成"同入口同口径同规模 30 秒内不重复写"，
   并给每行加一个客户端指纹（UA 的 sha1 前 6 位，不存原文），这样"谁在猛拉"
   能分清是浏览器轮询还是桌面壳探测。

跑法：python tests/lanes/selftest_p81_batch.py
不联网、不碰真实 jobs.db。
"""
import hashlib
import json
import os
import re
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


import lane_scope as ls

# ── 1. 节流：同口径同规模不重复写 ────────────────────────────────────
_tmp = Path(tempfile.mkdtemp(prefix="p81_journal_"))
try:
    eq("第 1 行照写", ls.journal(_tmp, "jobs.list", "drama", 39, extra={"all": 415},
                            now=1000.0, throttle=30), True)
    eq("1 秒后同口径同规模：跳过", ls.journal(_tmp, "jobs.list", "drama", 39, extra={"all": 415},
                                       now=1001.0, throttle=30), False)
    for i in range(2, 16):
        ls.journal(_tmp, "jobs.list", "drama", 39, extra={"all": 415}, now=1000.0 + i, throttle=30)
    eq("15 次轮询（25 秒内）只落 1 行", len(ls.read_journal(_tmp, 50)), 1)
    eq("口径变了：立刻写", ls.journal(_tmp, "jobs.list", "all", 415, extra={"all": 415},
                                now=1010.0, throttle=30), True)
    eq("行数变了：立刻写", ls.journal(_tmp, "jobs.list", "all", 416, extra={"all": 416},
                                now=1011.0, throttle=30), True)
    eq("过了心跳点（≥30s）：照写", ls.journal(_tmp, "jobs.list", "all", 416, extra={"all": 416},
                                   now=1042.0, throttle=30), True)
    eq("throttle=0 等于不节流", ls.journal(_tmp, "jobs.list", "all", 416, extra={"all": 416},
                                   now=1042.5, throttle=0), True)
    eq("账里 5 行", len(ls.read_journal(_tmp, 50)), 5)
    ok("账行带全表规模（口径变了它不动）",
       all("all" in r for r in ls.read_journal(_tmp, 50)))
finally:
    shutil.rmtree(_tmp, ignore_errors=True)

# 环境变量能覆盖节流窗口：设 0 就等于回到"每行都写"
_tmp2 = Path(tempfile.mkdtemp(prefix="p81_env_"))
try:
    os.environ["SHUOHAO_SCOPE_LOG_SEC"] = "0"
    for i in range(3):
        ls.journal(_tmp2, "jobs.list", "drama", 39, extra={"all": 415}, now=2000.0 + i)
    eq("SHUOHAO_SCOPE_LOG_SEC=0：三次都写", len(ls.read_journal(_tmp2, 10)), 3)
finally:
    os.environ.pop("SHUOHAO_SCOPE_LOG_SEC", None)
    shutil.rmtree(_tmp2, ignore_errors=True)

# ── 2. 客户端指纹：只留哈希前缀 ──────────────────────────────────────
import handlers_jobs as hj
import handlers_lanes as hl
import server
from _src import src_of, src_norm, src_path  # noqa: E402  P189：handlers_jobs 已拆子包；P191 拆包后读碎片拼接


class _H:
    def __init__(self, ua):
        self.headers = {"User-Agent": ua} if ua is not None else {}


eq("UA 指纹长度 6", len(hj._ua_tag(_H("Mozilla/5.0 Chrome/120"))), 6)
eq("UA 指纹是 sha1 前 6 位",
   hj._ua_tag(_H("abc")), hashlib.sha1(b"abc").hexdigest()[:6])
ok("不同 UA 指纹不同", hj._ua_tag(_H("A")) != hj._ua_tag(_H("B")))
eq("没有 UA 就不写指纹", hj._ua_tag(_H(None)), "")
eq("headers 缺失也不抛", hj._ua_tag(object()), "")

# ── 3. 路由表守卫：新增的 jobs 路由必须能归类 ────────────────────────
_srv = (WEBAPP / "server.py").read_text(encoding="utf-8", errors="replace")
_routes = re.findall(r"\('(?:exact|regex)',\s*'([^']*jobs[^']*)',\s*'(_h_[A-Za-z0-9_]+)'\)", _srv)
ok("路由表里读到了 jobs 相关路由", len(_routes) >= 4, len(_routes))

# 每一类都要写明"为什么它不需要（或需要）支路口径"
_RULES = [
    (r"^/api/jobs$", "scoped", "主站列表 / 清空：jobs.list 与 jobs.delete"),
    (r"^/api/lanes/jobs$", "scoped", "支路列表：lanes.jobs"),
    (r"^/api/jobs/archived$", "archived", "归档列表：全支路，行内带 lane，暂未接 scope（未在主站入口暴露）"),
    (r"^/api/jobs/scope-log$", "log", "只读口径账"),
]


def _classify(path):
    for pat, kind, why in _RULES:
        if re.match(pat, path):
            return kind, why
    return "", ""


_unclassified = []
_seen = {}
for path, handler in _routes:
    kind, why = _classify(path)
    if not kind:
        _unclassified.append("%s -> %s" % (path, handler))
    _seen.setdefault(path, []).append(handler)

eq("没有归不了类的 jobs 路由", _unclassified, [])
ok("`/api/jobs` 同时有 GET 与 DELETE 两个处理器",
   len(_seen.get("/api/jobs", [])) == 2, _seen.get("/api/jobs"))
ok("支路列表路由存在且唯一", _seen.get("/api/lanes/jobs") == ["_h_get_lanes_jobs"],
   _seen.get("/api/lanes/jobs"))
ok("归档路由被登记为 archived（不是悄悄全取）",
   _seen.get("/api/jobs/archived") == ["_h_get_jobs_archived"])
ok("账的读口是只读 log", _seen.get("/api/jobs/scope-log") == ["_h_get_jobs_scope_log"])

# 还有一层：单条任务路由（/api/job/<id>/…）数量很多，但它们全是"按 id 取"。
# 守卫只要求：不存在 `/api/jobs/<id>` 这种"看起来像列表、实际批量"的形态。
_bad_shape = re.findall(r"'(\^?/api/jobs/[^']*)'", _srv)
ok("没有 /api/jobs/<x> 形态的批量路由（防绕过列表口径）",
   all(p.rstrip("$").endswith(("archived", "scope-log")) for p in _bad_shape), _bad_shape)

# 登记表与路由必须对得上：列表类路由的口径名必须在 ENDPOINTS 里
ok("scoped 路由的口径名都登记过",
   "jobs.list" in ls.ENDPOINTS and "lanes.jobs" in ls.ENDPOINTS)

# ── 4. handler 真的把指纹写进账里（不联网，直接调 handler）──────────
class _Ctx:
    def __init__(self, qs=None):
        self.qs = qs or {}
        self.data = {}
        self.body = b""
        self.m = None


class _Self:
    def __init__(self, ua="pytest/1.0"):
        self.headers = {"User-Agent": ua}
        self.sent = None
        self.hdr = None

    def _send_json(self, obj, headers=None, code=200):
        self.sent = obj
        self.hdr = headers or {}


def _job(lane, status="done"):
    return {"status": status, "lane": lane, "output_rel": "", "output_dir": "",
            "steps": [], "errors": [], "warnings": [], "config": {}}


_old = (hj.deps.jobs, hl.deps.jobs, hj.deps.JOBS_DIR, server.JOBS_DIR)
_tmp3 = Path(tempfile.mkdtemp(prefix="p81_handler_"))
try:
    hj.deps.jobs = {"d1": dict(_job("drama"), started_at="2026-01-01 00:00:00")}
    hl.deps.jobs = hj.deps.jobs
    hj.deps.JOBS_DIR = _tmp3
    server.JOBS_DIR = _tmp3
    def _mk(ua):
        """造一个只带 headers 的 handler（self 是 handler 本身，不是 fake）。"""
        h = hj.Jobs_Mixin()
        h.headers = _Self(ua).headers
        h._send_json = lambda obj, headers=None, code=200: setattr(h, "_sent", obj)
        return h

    os.environ["SHUOHAO_SCOPE_LOG_SEC"] = "0"
    hj.Jobs_Mixin._h_get_jobs(_mk("UA-browser"), _Ctx({"lane": ["drama"]}))
    _rows = ls.read_journal(_tmp3, 5)
    eq("handler 记了 1 行账", len(_rows), 1)
    eq("账里有 ua 指纹", _rows[0].get("ua"), hashlib.sha1(b"UA-browser").hexdigest()[:6])
    eq("账里口径是 drama", _rows[0].get("scope"), "drama")
    ok("账里没有 UA 原文", "UA-browser" not in json.dumps(_rows[0], ensure_ascii=False))

    # 同一浏览器连拉 5 次（UA 相同、口径相同）→ 节流生效
    os.environ["SHUOHAO_SCOPE_LOG_SEC"] = "30"
    for i in range(5):
        hj.Jobs_Mixin._h_get_jobs(_mk("UA-browser"), _Ctx({"lane": ["drama"]}))
    eq("同口径连拉 5 次只多 0 行（仍在 30s 窗口内）", len(ls.read_journal(_tmp3, 10)), 1)
    # 换口径 → 立刻写
    hj.Jobs_Mixin._h_get_jobs(_mk("UA-browser"), _Ctx({"lane": ["all"]}))
    eq("换口径立刻多 1 行", len(ls.read_journal(_tmp3, 10)), 2)
finally:
    os.environ.pop("SHUOHAO_SCOPE_LOG_SEC", None)
    hj.deps.jobs, hl.deps.jobs, hj.deps.JOBS_DIR, server.JOBS_DIR = _old
    shutil.rmtree(_tmp3, ignore_errors=True)

# ── 5. 支路列表也带指纹与账（回程口径那一侧）─────────────────────────
_hl_src = src_path("handlers_lanes.py").read_text(encoding="utf-8", errors="replace")
ok("lanes.jobs 记账带 ua", 'lane_scope.journal(_jd, "lanes.jobs"' in _hl_src
   and 'hashlib.sha1(_ua.encode' in _hl_src)
ok("handlers_jobs 有 _ua_tag", "def _ua_tag(handler)" in
   src_norm("handlers_jobs.py"))

# ── 6. 切支路的残留行（真机验收撞出来的）─────────────────────────────
# 拆片页签点开，量到的却是口播的 215 行、详情也是口播版式。原因是换支路时
# 旧列表要等新请求（100~200 行缩略图，1~2 秒）才被替换，这期间旧行可点。
_lanes_src = (WEBAPP / "static" / "lanes.js").read_text(encoding="utf-8", errors="replace")
ok("换支路先清空旧列表", "正在切到「" in _lanes_src and "$('listHint').textContent = '';" in _lanes_src)
ok("慢响应回程丢弃（lane 变了就不画）", "if (lane !== S.lane) return;" in _lanes_src)
ok("详情拦跨支路（版式按支路选，不能画错）",
   "这条不属于当前支路" in _lanes_src)
ok("三处守卫都在 switchLane / loadJobs / openJob 里",
   _lanes_src.count("if (lane !== S.lane) return;") >= 2)

print("=" * 60)
print("PASS %d / FAIL %d" % (len(PASS), len(FAIL)))
if FAIL:
    for f in FAIL:
        print("  ✗", f)
    sys.exit(1)
print("all good")
