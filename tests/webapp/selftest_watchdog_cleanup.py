# -*- coding: utf-8 -*-
"""看门狗「线程已死」分支必须做完整清理（P0-2 回归自测）。

背景：worker 被未捕获的 SystemExit 带走后，job 状态还停在 running、子进程
（provider_gen 派生的 ffmpeg / 网关请求）仍在跑、run 目录占用没释放。
看门狗发现线程已死时若只写 error，下面的「卡死」分支要等 45 分钟才扫到，
期间其它任务对该目录一直 409。本自测用 AST 锁住两条分支的清理调用，
避免以后改看门狗只改一半。

跑法：python tests/webapp/selftest_watchdog_cleanup.py
"""
import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, WEBAPP  # noqa: E402

FAILS = []
OKS = []


def check(name, cond, detail=""):
    if cond:
        OKS.append(name)
        print("  ✓ %s" % name)
    else:
        FAILS.append(name)
        print("  ✗ %s%s" % (name, ("  —— " + detail) if detail else ""))


def call_names(node):
    out = []
    for n in ast.walk(node):
        if isinstance(n, ast.Call):
            f = n.func
            if isinstance(f, ast.Name):
                out.append(f.id)
            elif isinstance(f, ast.Attribute):
                out.append(f.attr)
    return out


def main():
    print("=" * 62)
    print("看门狗清理回归自测（死线程 = 取消子进程 + 清句柄 + 落盘）")
    print("=" * 62)

    src = (WEBAPP / "server.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    loop = next((n for n in ast.walk(tree)
                 if isinstance(n, ast.FunctionDef) and n.name == "_watchdog_loop"), None)
    check("找到 _watchdog_loop", loop is not None)
    if loop is None:
        return 1

    # 「线程已死」分支：if th is not None and not th.is_alive():
    dead = None
    stall = None
    for node in ast.walk(loop):
        if not isinstance(node, ast.If):
            continue
        test = ast.dump(node.test)
        if "is_alive" in test and dead is None:
            dead = node
        if "WATCHDOG_STALL_SEC" in test or "last_update" in test:
            if "is_alive" not in test and stall is None:
                stall = node

    check("找到「线程已死」分支", dead is not None)
    if dead:
        calls = call_names(dead)
        for fn in ("_cancel_job_runtime", "_clear_active_procs", "_save_job"):
            check("死线程分支调用 %s" % fn, fn in calls,
                  "实际调用: %s" % ",".join(sorted(set(calls))))
        body = ast.dump(ast.Module(body=dead.body, type_ignores=[]))
        check("死线程分支标记 status=error", "'error'" in body or '"error"' in body)

    check("找到「卡死」分支（防回归：它本来就有清理）", stall is not None)
    if stall:
        calls = call_names(stall)
        check("卡死分支仍调用 _cancel_job_runtime", "_cancel_job_runtime" in calls)

    # 看门狗自己不能因 SystemExit 消失，否则上面两条分支再也没有人执行。
    handlers = [h for h in ast.walk(loop) if isinstance(h, ast.ExceptHandler)]
    has_se = any(isinstance(h.type, ast.Name) and h.type.id == "SystemExit"
                 for h in handlers)
    check("_watchdog_loop 自身接住 SystemExit", has_se)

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
