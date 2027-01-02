#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P0-3 usage 记账自测：抽取 / 汇总 / 并发 append / DB 迁移 / 零副作用 / 接线锁。

覆盖：
  [1] extract_usage：OpenAI / agnes input_tokens / 顶层 total / 别名 / 求和兜底
  [2] 脏数据：bool、负数、垃圾字符串、缺 usage → None（不臆造）
  [3] note/summary：按 kind/model 聚合、坏行跳过、空账本
  [4] 并发 append：多线程同时写不丢行（append-only 的关键卖点）
  [5] env 缺省 → no-op；坏路径 → 静默
  [6] JobDB usage_json 迁移 + roundtrip
  [7] AST 接线锁：provider_gen/llm 抽取点、pipeline env 注入、server 收尾挂载

用法：python scripts/selftest_usage.py
"""
import ast
import json
import os
import sys
import tempfile
import threading
from pathlib import Path

# 统一路径锚点：tests/_paths.py 按标志文件向根，测试挪到更深层级也不会断。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, SCRIPTS as HERE, WEBAPP  # noqa: E402
sys.path.insert(0, str(HERE))

import usage_ledger as U  # noqa: E402

passed = 0
failed = []


def check(cond, msg, detail=""):
    global passed
    if cond:
        passed += 1
    else:
        failed.append("%s %s" % (msg, detail))


# ── [1][2] 抽取 ─────────────────────────────────────
r = U.extract_usage({"usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}},
                    model="agnes", kind="llm")
check(r and r["total_tokens"] == 15 and r["calls"] == 1, "OpenAI usage 抽取", str(r))
check(r and r["model"] == "agnes" and r["kind"] == "llm", "调用点标签透传", str(r))
r = U.extract_usage({"usage": {"input_tokens": 7, "output_tokens": 3}}, model="x", kind="image")
check(r and r["prompt_tokens"] == 7 and r["completion_tokens"] == 3 and r["total_tokens"] == 10,
      "input/output_tokens 别名 + 求和兜底", str(r))
check(U.extract_usage({"total_tokens": 42})["total_tokens"] == 42, "顶层 total_tokens 兜底")
check(U.extract_usage({"token_usage": {"total_tokens": 9}})["total_tokens"] == 9, "token_usage 别名")
check(U.extract_usage({"meta": {"usage": {"total_tokens": 11}}})["total_tokens"] == 11, "meta.usage 嵌套")
check(U.extract_usage({"data": [{"url": "x"}]}) is None, "无 usage → None")
check(U.extract_usage({"usage": {"total_tokens": True}}) is None, "bool 不是 token 数")
check(U.extract_usage({"usage": {"total_tokens": -5}}) is None, "负数不认")
check(U.extract_usage({"usage": {"total_tokens": "abc"}}) is None, "垃圾字符串不认")
check(U.extract_usage({"usage": {"total_tokens": "64"}})["total_tokens"] == 64, "纯数字字符串认")
check(U.extract_usage(None) is None and U.extract_usage("x") is None, "非 dict 响应 None")

# ── [3] 汇总 ───────────────────────────────────────
tmp = tempfile.mkdtemp(prefix="selftest_usage_")
P = os.path.join(tmp, ".usage.jsonl")
empty = U.summary(P)
check(empty["calls"] == 0 and empty["by_kind"] == {}, "空账本结构")
U.note_usage({"usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}},
             model="agnes", kind="llm", state_path=P)
U.note_usage({"usage": {"total_tokens": 50}}, model="seedance", kind="video", state_path=P)
with open(P, "a", encoding="utf-8") as f:
    f.write("BAD LINE\n")
    f.write("\n")
s = U.summary(P)
check(s["calls"] == 2 and s["total_tokens"] == 170, "汇总 calls/total", str(s))
check(s["prompt_tokens"] == 100 and s["completion_tokens"] == 20, "汇总分项", str(s))
check(s["by_kind"]["llm"]["total_tokens"] == 120 and s["by_kind"]["video"]["total_tokens"] == 50,
      "按 kind 聚合", str(s.get("by_kind")))
check(s["by_model"]["agnes"]["calls"] == 1 and s["by_model"]["seedance"]["calls"] == 1,
      "按 model 聚合", str(s.get("by_model")))

# ── [4] 并发 append ──────────────────────────────────
PC = os.path.join(tmp, "concurrent.jsonl")
N = 40


def _w(i):
    U.note({"kind": "llm", "model": "m", "calls": 1, "total_tokens": 1, "prompt_tokens": 1,
            "completion_tokens": 0, "ts": 0.0}, state_path=PC)


ths = [threading.Thread(target=_w, args=(i,)) for i in range(N)]
for t in ths:
    t.start()
for t in ths:
    t.join()
lines = [x for x in open(PC, encoding="utf-8").read().splitlines() if x.strip()]
check(len(lines) == N, "并发 append 不丢行", "got %d/%d" % (len(lines), N))
check(U.summary(PC)["total_tokens"] == N, "并发后汇总正确")

# ── [5] 零副作用 ────────────────────────────────────
old_env = os.environ.pop(U.ENV_STATE, None)
check(U.note({"calls": 1}, state_path=None) is False, "无 env 时 note no-op")
check(U.summary(None)["calls"] == 0, "无 env 时 summary 空")
bad = U.note({"calls": 1}, state_path=os.path.join(tmp, "no", "such", "\x00dir", "x.jsonl"))
check(bad is False, "坏路径 note 静默失败")
if old_env is not None:
    os.environ[U.ENV_STATE] = old_env

# ── [6] JobDB 迁移 + roundtrip ──────────────────────
sys.path.insert(0, str(ROOT / "webapp"))
import sqlite3
from jobdb import JobDB  # noqa: E402
DB = os.path.join(tmp, "jobs.db")
db = JobDB(DB)
check(db.ok, "JobDB 初始化", db._last_error)
j = {"id": "j1", "status": "done", "output_dir": "/run/1",
     "usage": {"calls": 2, "total_tokens": 30, "by_kind": {"llm": {"calls": 2, "total_tokens": 30}}}}
check(db.upsert_job(j), "upsert 带 usage")
got = db.get_active_job("j1")
check(got and got.get("usage", {}).get("total_tokens") == 30, "JobDB usage roundtrip", str(got and got.get("usage")))
db.close()  # 显式关连接，避开 Windows 句柄占用导致的 temp 清理报错
c = sqlite3.connect(DB)
c.execute("ALTER TABLE jobs DROP COLUMN usage_json")
c.commit()
c.close()
db2 = JobDB(DB)
cols = {row[1] for row in db2._conn.execute("PRAGMA table_info(jobs)").fetchall()}
check("usage_json" in cols, "老库自动补 usage_json 列")
db2.close()

# ── [7] AST 接线锁 ──────────────────────────────────
# P188：provider_gen 已拆成 scripts/provider_gen/ 子包，这里改走 tests/_src.py 的
# `src_of`（它有 FRAGMENTS 登记，按原文件先后把 12 个碎片拼成一份源码文本）。
def _src(rel):
    from _src import src_of
    return src_of(rel)

pg = _src("scripts/provider_gen.py")
check("from usage_ledger import note_usage" in pg, "provider_gen 引入 note_usage")
check("_note_usage(parsed" in pg, "provider_gen _http 成功响应记账")
check("/videos" in pg and '_kind = "video"' in pg, "provider_gen 按 url 分流 kind")
llm = _src("webapp/llm.py")
check("from usage_ledger import note_usage" in llm, "llm 引入 note_usage")
check("_current_run_dir()" in llm and "_note_usage(_uresp" in llm, "llm 从 TLS 取路径记账")
pipe = _src("webapp/pipeline.py")
check('SHUOHAO_USAGE_STATE' in pipe and "_set_current_run_dir" in pipe, "pipeline 注入 env + 绑定 run_dir")
jr = _src("webapp/job_runtime.py")
check("def _set_current_run_dir" in jr and "def _current_run_dir" in jr, "job_runtime TLS run_dir 存取")
srv = _src("webapp/server.py")
check("from usage_ledger import summary" in srv and "_maybe_attach_usage(job)" in srv,
      "server 收尾汇总挂载")
check('"done", "error", "cancelled"' in srv, "server 终态才挂载 usage")
js = _src("webapp/static/jobs.js")
check("usageBlock(job)" in js and "by_kind" in js, "前端 usage 面板接线")
# 编译检查
for rel in ("scripts/usage_ledger.py", "scripts/provider_gen.py", "webapp/llm.py",
            "webapp/job_runtime.py", "webapp/pipeline.py", "webapp/jobdb.py", "webapp/server.py"):
    try:
        ast.parse(_src(rel))
        check(True, "AST " + rel)
    except SyntaxError as e:
        check(False, "AST " + rel, str(e))

print("selftest_usage: %d passed, %d failed" % (passed, len(failed)))
for f in failed:
    print("  ✗ " + f)
sys.exit(1 if failed else 0)
