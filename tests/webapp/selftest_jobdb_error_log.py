# -*- coding: utf-8 -*-
"""SQLite 异常可见化回归自测（P1-2）。

原设计「DB 故障不向调用方抛异常」保留，但 _exec/_query 只把错误写进内存
_last_error，磁盘满/库锁定时用户只看到「没有任务」。现在追加限流日志到
.jobs/jobdb-error.log。本自测锁住：日志内容、30s 限流、失败静默、各入口接线。

跑法：python tests/webapp/selftest_jobdb_error_log.py
"""
import ast
import sys
import tempfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import WEBAPP  # noqa: E402
sys.path.insert(0, str(WEBAPP))

import jobdb  # noqa: E402

FAILS = []
OKS = []


def check(name, cond, detail=""):
    if cond:
        OKS.append(name)
        print("  ✓ %s" % name)
    else:
        FAILS.append(name)
        print("  ✗ %s%s" % (name, ("  —— " + detail) if detail else ""))


def main():
    print("=" * 62)
    print("SQLite 异常日志自测")
    print("=" * 62)

    with tempfile.TemporaryDirectory() as td:
        log = Path(td) / "jobdb-error.log"
        jobdb._DB_LOG_LAST = 0.0
        wrote = jobdb._log_db_error("exec", "INSERT INTO x VALUES(1)",
                                    RuntimeError("database locked"),
                                    now=100.0, log_path=str(log))
        check("首次异常写日志", wrote is True and log.exists())
        text = log.read_text(encoding="utf-8")
        check("日志含操作类型", "[exec]" in text)
        check("日志含 SQL", "INSERT INTO x" in text)
        check("日志含异常信息", "database locked" in text)

        before = log.read_text(encoding="utf-8")
        again = jobdb._log_db_error("query", "SELECT 1", RuntimeError("boom"),
                                    now=100.0, log_path=str(log))
        check("30s 内限流不重复写", again is False and log.read_text(encoding="utf-8") == before)

        later = jobdb._log_db_error("query", "SELECT 2", RuntimeError("boom2"),
                                    now=130.0, log_path=str(log))
        check("超过 30s 后可再写", later is True and "SELECT 2" in log.read_text(encoding="utf-8"))

        # 日志路径不可写时必须静默返回 False，不能把异常抛给业务
        jobdb._DB_LOG_LAST = 0.0
        try:
            q = jobdb._log_db_error("exec", "SELECT", RuntimeError("x"),
                                    now=200.0, log_path=str(Path(td) / "no-dir" / "x.log"))
            check("日志写失败时静默降级", q is False)
        except Exception as e:
            check("日志写失败时静默降级", False, repr(e))

    print("\n[2] 真出错的各入口都记日志（不抛异常）")
    with tempfile.TemporaryDirectory() as td:
        db = jobdb.JobDB(Path(td) / "t.db")
        check("JobDB 初始化成功", db.ok is True)
        with mock.patch.object(jobdb, "_log_db_error") as rec:
            check("_exec 仍返回 False（降级语义不变）",
                  db._exec("INSERT INTO no_such_table VALUES(1)") is False)
            check("_exec 调用 _log_db_error", rec.called)
        with mock.patch.object(jobdb, "_log_db_error") as rec:
            check("_query 仍返回 []（降级语义不变）",
                  db._query("SELECT * FROM no_such_table") == [])
            check("_query 调用 _log_db_error", rec.called)
        db.close()

    print("\n[3] AST 锁住所有静默吞点")
    tree = ast.parse((WEBAPP / "jobdb.py").read_text(encoding="utf-8"))
    handlers = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ExceptHandler):
            continue
        names = [n.func.id for n in ast.walk(node)
                 if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)]
        if "_last_error" in ast.dump(node):
            handlers.append((node.lineno, names))
    check("找到 _last_error 异常捕获点", len(handlers) >= 5, str(len(handlers)))
    missing = [ln for ln, names in handlers if "_log_db_error" not in names]
    check("全部捕获点都调用 _log_db_error", not missing,
          "缺失行: %s" % missing)

    print("\n" + "=" * 62)
    if FAILS:
        print("✗ 失败 %d 项 / 共 %d 项" % (len(FAILS), len(FAILS) + len(OKS)))
        for f in FAILS:
            print("   - %s" % f)
        return 1
    print("✓ 全部通过（%d 项）" % len(OKS))
    return 0


if __name__ == "__main__":
    sys.exit(main())
