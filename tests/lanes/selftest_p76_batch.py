#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P76 批单测：镜像对账延后 / 列表 TTL 与 fresh 旁路 / 复查小标 / 判冻口径。

跑法（项目根目录）：
    python tests/lanes/selftest_p76_batch.py

设计上对"对账"一律用替身（假 JOBS_DIR / 假库 / 假镜像写线程），
不碰真实 .jobs —— 单测不该顺手改生产任务镜像。
"""
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "scripts", ROOT / "webapp", ROOT):
    sys.path.insert(0, str(p))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # tests/（P187：让 _src 可 import）
from _src import src_norm, src_of, src_path  # noqa: E402  P187：拆包后按碎片拼回原文件文本

_ok = 0
_bad = []


def ck(name, cond, detail=""):
    global _ok
    if cond:
        _ok += 1
    else:
        _bad.append(name + (("　→ " + str(detail)[:200]) if detail else ""))


def src(rel):
    return src_of(rel)  # P187：统一走 _src.src_of


# ── ① 镜像对账延后到 bind 之后 ──────────────────────────────────────────
s = src("webapp/server.py")
ck("① 同步对账只在开关打开时走",
   'SHUOHAO_MIRRORS_SYNC") == "1":' in s
   and '_MIRROR_SYNC_DEFERRED["want"] = True' in s)
ck("① 保留了退回旧时序的开关", "SHUOHAO_MIRRORS_SYNC" in s)
ck("① 延后标记存在", '_MIRROR_SYNC_DEFERRED["want"] = True' in s)
ck("① 后台线程名正确", 'name="mirror-sync"' in s)
i_bind = s.index('_slap("bind")')
i_startup = s.index('"logs" / "startup.json"')
i_bg = s.index("\n        _start_mirror_sync_bg()\n")
i_serve = s.index("server.serve_forever()")
ck("① 对账排在 bind 之后", i_bg > i_bind, "%d vs %d" % (i_bg, i_bind))
ck("① 对账排在启动账落盘之后", i_bg > i_startup)
ck("① 对账在 serve_forever 之前起线程", i_bg < i_serve)

import server as SV  # noqa: E402

ck("① 有完成事件", hasattr(SV, "_MIRROR_SYNC_DONE"))
ck("① 有结果字典", isinstance(SV._MIRROR_SYNC_RESULT, dict))
ck("① 另有对账锁（与单实例锁无关）", hasattr(SV, "_MIRROR_SYNC_LOCK"))


class _FakeWriter:
    def __init__(self):
        self.items = []

    def submit(self, jid, job):
        self.items.append(jid)
        return True


class _FakeDB:
    ok = True

    def __init__(self):
        self.ups = []

    def upsert_job(self, job):
        self.ups.append(dict(job))
        return True

    def get_active_job(self, jid):
        return {"id": jid, "status": "done", "from_db": True}


_saved = (SV.JOBS_DIR, SV.JOBDB, SV._mirror_writer, SV.jobs)
try:
    with tempfile.TemporaryDirectory() as td:
        jd = Path(td)
        # aaaa：镜像比库新（2.0 > 0.5）→ 回库 + 换内存
        (jd / "aaaa.json").write_text(json.dumps(
            {"id": "aaaa", "status": "done", "last_update": 2.0}), encoding="utf-8")
        # bbbb：只有镜像、库里没有 → 补回库
        (jd / "bbbb.json").write_text(json.dumps(
            {"id": "bbbb", "status": "done", "last_update": 1.0}), encoding="utf-8")
        # cccc：库比镜像新（2.0 > 1.0）→ 回写镜像
        (jd / "cccc.json").write_text(json.dumps(
            {"id": "cccc", "status": "done", "last_update": 1.0}), encoding="utf-8")
        # dddd：归档 → 一律不动
        (jd / "dddd.json").write_text(json.dumps(
            {"id": "dddd", "status": "done", "last_update": 9.0, "archived": True}),
            encoding="utf-8")
        SV.JOBS_DIR = jd
        SV.JOBDB = _FakeDB()
        SV._mirror_writer = _FakeWriter()
        SV.jobs = {"aaaa": {"status": "done", "last_update": 0.5},
                   "cccc": {"status": "done", "last_update": 2.0}}
        st = SV._sync_job_mirrors()
        ck("① 对账返回统计字典", isinstance(st, dict))
        ck("① 读出 3 个未归档镜像（归档的不算）", st.get("mirrors") == 3, str(st))
        ck("① 库比镜像新 → 回写镜像", st.get("db_newer") == 1, str(st))
        ck("① 镜像比库新 → 回库", st.get("json_newer") == 1, str(st))
        ck("① 只有镜像 → 补回", st.get("restored") == 1, str(st))
        ck("① 归档记录没被复活", not any(u.get("id") == "dddd" for u in SV.JOBDB.ups))
        ck("① 回库时换了内存里的那份（带 from_db）",
           (SV.jobs.get("aaaa") or {}).get("from_db") is True, str(SV.jobs.get("aaaa")))
        ck("① 统计含 error 键（失败也要有话说）", "error" in st)

        # 后台包装：跑通 + 落账 + 置完成事件
        SV._MIRROR_SYNC_DONE.clear()
        out = SV._mirror_sync_background(delay=0)
        ck("① 后台函数返回结果", isinstance(out, dict) and "total_ms" in out, str(out)[:120])
        ck("① 完成事件被置位", SV._MIRROR_SYNC_DONE.is_set())
        logp = ROOT / "logs" / "mirror-sync.json"
        ck("① 落了 logs/mirror-sync.json", logp.is_file())
        if logp.is_file():
            d = json.loads(logp.read_text(encoding="utf-8"))
            ck("① 落盘含 pid 与耗时", bool(d.get("pid")) and d.get("total_ms") is not None)
            ck("① 落盘不写盘符路径",
               not any(k in json.dumps(d) for k in ("E:\\", "C:\\", "Users\\")))
finally:
    SV.JOBS_DIR, SV.JOBDB, SV._mirror_writer, SV.jobs = _saved

SV._MIRROR_SYNC_DEFERRED["want"] = False
ck("① 没被延后时不起线程", SV._start_mirror_sync_bg() is None)

# ── ② 列表 TTL 参数化 + fresh 旁路 ──────────────────────────────────────
os.environ.pop("SHUOHAO_LIST_TTL", None)
import handlers_jobs as HJ  # noqa: E402

ck("② 默认 TTL 是 20 秒", HJ._list_ttl() == 20.0, HJ._list_ttl())
ck("② 常量与函数一致", HJ._HEALTH_TTL == 20.0, HJ._HEALTH_TTL)
os.environ["SHUOHAO_LIST_TTL"] = "7"
ck("② env 可覆盖", HJ._list_ttl() == 7.0, HJ._list_ttl())
os.environ["SHUOHAO_LIST_TTL"] = "abc"
ck("② 非法值回落 20", HJ._list_ttl() == 20.0)
os.environ["SHUOHAO_LIST_TTL"] = "0"
ck("② 0 也回落 20（关缓存要写极小值）", HJ._list_ttl() == 20.0)
os.environ.pop("SHUOHAO_LIST_TTL", None)

HJ._HEALTH_CACHE.clear()
HJ._FLAGS_CACHE.clear()
HJ._TITLE_CACHE.clear()
demo = "output/_tests/p73"
HJ._health_flags_cached(demo, now=1000.0)
HJ._flags_cached(demo, now=1000.0)
HJ._title_cached("output/_tests/p47/talkp54c", now=1000.0)
_n = HJ._cache_clear_all()
ck("② 旁路清三张表（返回条数 ≥3）", _n >= 3, _n)
ck("② 清完三表都空",
   not HJ._HEALTH_CACHE and not HJ._FLAGS_CACHE and not HJ._TITLE_CACHE)
_a1 = HJ._health_flags_cached(demo, now=2000.0)
_a2 = HJ._health_flags_cached(demo, now=2019.0)
_a3 = HJ._health_flags_cached(demo, now=2021.0)
ck("② 19 秒内命中同一对象", _a1 is _a2)
ck("② 21 秒后重新读（对象不同）", _a3 is not _a2)
s_hj = src_norm("handlers_jobs.py")
ck("② 接口里认 fresh 参数", 'qs.get("fresh"' in s_hj)
ck("② fresh 分支调 _cache_clear_all", "_cache_clear_all()" in s_hj)

# ── ③ 复查段的结局：sidecar → 健康表 → 列表小标 ─────────────────────────
import board_video as BV  # noqa: E402
import upstream_health as UH  # noqa: E402

with tempfile.TemporaryDirectory() as td:
    run = Path(td)
    ck("③ 写复查结果成功", BV._write_video_probe(run, "E01", True) is True)
    p = run / "video_probe.json"
    ck("③ 文件存在且无 .tmp 残留",
       p.is_file() and not (run / "video_probe.json.tmp").exists())
    d = json.loads(p.read_text(encoding="utf-8"))
    ck("③ 内容含 seg/ok/at", d.get("seg") == "E01" and d.get("ok") is True and bool(d.get("at")))
    BV._write_video_probe(run, "E01", False, "HTTP 503")
    ck("③ 后写覆盖前写（重试失败即失败）",
       json.loads(p.read_text(encoding="utf-8")).get("ok") is False)
    ck("③ read_video_probe 读回 False",
       (UH.read_video_probe(run) or {}).get("ok") is False)
    UH.write_upstream_health(run)
    d2 = json.loads((run / "upstream_health.json").read_text(encoding="utf-8"))
    ck("③ 健康表带上了 video_probe",
       isinstance(d2.get("video_probe"), dict) and d2["video_probe"].get("ok") is False)
    ck("③ one_line 说出复查结论", "复查段" in UH.one_line(d2), UH.one_line(d2))
    flags = HJ._health_flags(str(run))
    ck("③ _health_flags 带回 probe 字段（无开闸时为空是预期的）",
       isinstance(flags, dict))
    # 造一份"有开闸 + 有复查"的 sidecar，验证小标字段
    (run / "upstream_health.json").write_text(json.dumps({
        "opened_total": 1, "skipped_total": 3, "buckets_total": 1, "scopes": [],
        "video_probe": {"seg": "E01", "ok": False, "why": "HTTP 503"},
    }), encoding="utf-8")
    f2 = HJ._health_flags(str(run))
    ck("③ 小标读出 probe_ok=False", f2.get("probe_ok") is False, str(f2))
    ck("③ 小标读出段号", f2.get("probe_seg") == "E01", str(f2))
    ck("③ 小标仍带开闸/拦下计数",
       f2.get("opened") == 1 and f2.get("skipped") == 3, str(f2))
    # 没有 probe 的旧 sidecar 不该凭空多字段
    (run / "video_probe.json").unlink()
    (run / "upstream_health.json").write_text(json.dumps({
        "opened_total": 1, "skipped_total": 3, "buckets_total": 1, "scopes": [],
    }), encoding="utf-8")
    f3 = HJ._health_flags(str(run))
    ck("③ 无复查时不多出 probe 字段", "probe_ok" not in f3, str(f3))
    ck("③ 无复查时 one_line 不提复查", "复查" not in UH.one_line(
        {"opened_total": 1, "skipped_total": 3, "buckets_total": 1, "scopes": []}))

s_core = src("webapp/static/core.js")
ck("③ 前端按 probe_ok 分档",
   "h.probe_ok === false" in s_core and "h.probe_ok === true" in s_core)
ck("③ 前端文案有「复查未过」", "复查未过" in s_core)
ck("③ 前端文案有「复查已过」", "复查已过" in s_core)
ck("③ 样式类存在", ".job-health-bad" in src("webapp/static/app.css"))

# ── ④ 判冻口径三件套 ────────────────────────────────────────────────────
import check_talk as CT  # noqa: E402

# P114：口径提示的触发条件收紧了 —— 台阶太细「并且」窗口被拉到 3 帧以上
# （窗口 2 帧意味着尺子够紧，不该再挂这条）。这里把窗口给成 3 帧，仍应提示。
fake = {"verdict": "ok", "step_px": 2.0, "freeze_window": 3, "frozen_pct": 3.0,
        "frozen_max_pct": 10.0, "max_jump_steps": 0.5, "max_jump_px": 1.0,
        "series": 10, "frozen": 0, "frozen_cmp": 9, "frozen_thr_px": 2.0,
        "quant_px": 1.0, "fps": 25, "samples": 10, "stride": 1}
p4, w4 = CT.judge_hud(fake)
ck("④ 台阶 2px 给口径提示", any("判冻口径偏弱" in x for x in w4), str(w4))
ck("④ 提示里带台阶与窗口",
   any("2.00px" in x and "3 帧" in x for x in w4), str(w4))
ck("④ 提示是 warning 不是 problem", not any("判冻口径" in x for x in p4), str(p4))
fake2 = dict(fake, step_px=7.59, freeze_window=3)
_p5, w5 = CT.judge_hud(fake2)
ck("④ 台阶 7.59px 不再提示", not any("判冻口径偏弱" in x for x in w5), str(w5))
s_ct = src("scripts/check_talk.py")
ck("④ 结果里带 params_line", 'm["params_line"]' in s_ct)
ck("④ 文本报告打出口径行", "判冻口径   " in s_ct)

print("P76 批单测：%d 项通过，%d 项失败" % (_ok, len(_bad)))
for b in _bad:
    print("  ✗ " + b)
sys.exit(1 if _bad else 0)
