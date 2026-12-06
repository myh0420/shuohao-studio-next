#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""output/ 清理入口：先 list / plan，再显式 delete。

默认只处理 `output/run-*`：
  * `plan` 只打印将删什么，不删；
  * `delete` 必须带 `--yes`，否则只打印计划并以 2 退出；
  * 被 jobs.db 引用的 run 默认不删（避免把任务卡里的链接删成 404）；
  * `_tests` / `webapp.bak-*` 只单独列出，不混进正式 run 的清理计划。

零第三方依赖；不 import webapp 的业务模块，避免为了清磁盘把服务依赖拖进来。
"""
import argparse
import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
OUTPUT_ROOT = PROJECT_ROOT / "output"
JOBS_DB = PROJECT_ROOT / "webapp" / ".jobs" / "jobs.db"


def human_size(n):
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return ("%.1f %s" % (n, unit)) if unit != "B" else ("%d B" % int(n))
        n /= 1024.0


def dir_size(path):
    total = 0
    try:
        for base, _dirs, names in os.walk(path):
            for n in names:
                try:
                    total += (Path(base) / n).stat().st_size
                except Exception:
                    pass
    except Exception:
        pass
    return total


def parse_age(text):
    """'30d' / '12h' / '90m' / '30'（天）→ 秒。"""
    s = str(text or "").strip().lower()
    if not s:
        raise ValueError("empty age")
    unit = s[-1]
    if unit in ("d", "h", "m"):
        num = float(s[:-1])
        mult = {"d": 86400, "h": 3600, "m": 60}[unit]
    else:
        num = float(s)
        mult = 86400
    if num < 0:
        raise ValueError("negative age")
    return int(num * mult)


def _norm(p):
    try:
        return str(Path(p).resolve()).lower()
    except Exception:
        return str(p).lower()


def load_references():
    """返回 {run 目录绝对路径: [job_id...]}；DB 不存在/表结构不符时返回空。"""
    refs = {}
    if not JOBS_DB.is_file():
        return refs
    try:
        con = sqlite3.connect(str(JOBS_DB))
        rows = con.execute("select id, output_dir from jobs").fetchall()
        con.close()
    except Exception:
        return refs
    for jid, od in rows:
        if not od:
            continue
        key = _norm(od)
        refs.setdefault(key, []).append(str(jid))
    return refs


def scan(kind="runs"):
    """kind: runs / tests / all。返回条目 dict 列表。"""
    items = []
    if not OUTPUT_ROOT.is_dir():
        return items
    refs = load_references()
    names = []
    if kind in ("runs", "all"):
        names += [p for p in OUTPUT_ROOT.iterdir() if p.is_dir() and p.name.startswith("run-")]
    if kind in ("tests", "all"):
        names += [p for p in OUTPUT_ROOT.iterdir() if p.is_dir() and p.name == "_tests"]
    if kind in ("backups", "all"):
        names += [p for p in PROJECT_ROOT.iterdir()
                  if p.is_dir() and p.name.startswith("webapp.bak")]
    for p in sorted(set(names)):
        try:
            st = p.stat()
        except Exception:
            continue
        key = _norm(p)
        if p.name.startswith("run-"):
            ikind = "run"
        elif p.name == "_tests":
            ikind = "tests"
        else:
            ikind = "backup"
        items.append({
            "path": p,
            "name": p.name,
            "kind": ikind,
            "size": dir_size(p),
            "mtime": st.st_mtime,
            "age_days": max(0.0, (time.time() - st.st_mtime) / 86400.0),
            "refs": refs.get(key) or [],
        })
    items.sort(key=lambda x: x["mtime"], reverse=True)
    return items


def select_candidates(items, keep=5, older_than_days=30, include_referenced=False, now=None):
    """纯函数：按“保留最新 N 个 + 超过 N 天 + 未被引用”选 run。"""
    now = time.time() if now is None else now
    runs = [x for x in items if x.get("kind") == "run"]
    runs.sort(key=lambda x: x["mtime"], reverse=True)
    keep = max(0, int(keep))
    kept = set(id(x) for x in runs[:keep])
    cutoff = now - float(older_than_days) * 86400.0
    out = []
    for x in runs:
        if id(x) in kept:
            continue
        if x["mtime"] > cutoff:
            continue
        if x.get("refs") and not include_referenced:
            continue
        out.append(x)
    return out


def is_safe_run_dir(path):
    p = Path(path)
    try:
        return (p.parent.resolve() == OUTPUT_ROOT.resolve()
                and p.name.startswith("run-")
                and p.is_dir())
    except Exception:
        return False


def _print_items(items):
    if not items:
        print("（无）")
        return
    print("%-42s %10s %8s  %s" % ("目录", "大小", "年龄", "引用"))
    for x in items:
        refs = ("%d 个任务" % len(x["refs"])) if x.get("refs") else "-"
        print("%-42s %10s %7.1fd  %s"
              % (x["name"], human_size(x["size"]), x["age_days"], refs))


def main(argv=None):
    ap = argparse.ArgumentParser(description="output/run-* 清理工具（先 plan，再 delete）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list", help="列出 run / _tests 的大小、年龄、引用")
    p_list.add_argument("--kind", choices=("runs", "tests", "backups", "all"), default="runs")

    for name in ("plan", "delete"):
        p = sub.add_parser(name, help=("只打印将删什么" if name == "plan"
                                       else "删除计划内的 run（必须 --yes）"))
        p.add_argument("--keep", type=int, default=5, help="保留最新 N 个 run（默认 5）")
        p.add_argument("--older-than", default="30d", help="只删超过该年龄的（默认 30d）")
        p.add_argument("--include-referenced", action="store_true",
                       help="连 jobs.db 引用的 run 也删（危险，默认不删）")
        p.add_argument("--yes", action="store_true", help="delete 时确认执行")

    args = ap.parse_args(argv)
    if args.cmd == "list":
        items = scan(args.kind)
        _print_items(items)
        print("\n合计：%s / %d 项" % (human_size(sum(x["size"] for x in items)), len(items)))
        return 0

    try:
        days = parse_age(args.older_than) / 86400.0
    except Exception as e:
        print("年龄格式错误：%s（示例 30d / 12h / 90m）" % e)
        return 2
    items = scan("runs")
    cand = select_candidates(items, keep=args.keep, older_than_days=days,
                             include_referenced=args.include_referenced)
    print("== 清理计划 ==")
    _print_items(cand)
    total = sum(x["size"] for x in cand)
    print("\n将释放：%s / %d 个 run（保留最新 %d 个，年龄 > %s）"
          % (human_size(total), len(cand), args.keep, args.older_than))
    if args.cmd == "plan":
        return 0
    if not args.yes:
        print("\ndelete 未执行：请加 --yes 确认。")
        return 2
    failed = []
    for x in cand:
        if not is_safe_run_dir(x["path"]):
            failed.append((x["name"], "路径安全检查未通过"))
            continue
        try:
            shutil.rmtree(str(x["path"]))
            print("已删除：%s（%s）" % (x["name"], human_size(x["size"])))
        except Exception as e:
            failed.append((x["name"], str(e)[:160]))
    if failed:
        print("\n失败 %d 项：" % len(failed))
        for n, e in failed:
            print("  - %s：%s" % (n, e))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())