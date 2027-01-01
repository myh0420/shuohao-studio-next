# -*- coding: utf-8 -*-
"""桌面壳「起不来」时的退出码契约自测（P69，并入 P66 桌面壳修复）。

背景（用户指出）：`server.py` 抢单实例锁失败时用 `return` 退出，进程退出码是 **0**；
`main.js` 里 `if (!serverProc ...)` 这个判据永远不成立（serverProc 只在 killServer 里被
置空），于是只能干等满 40 秒。更糟的是：退出码为 0 等于「它走了但没说为什么」，
父进程只能猜——「锁被占」和「启动即崩」被塞进同一个错误框，把人往错方向带。

现在锁住三件事：
  [1] server.py 抢锁失败必须以 EXIT_LOCK_HELD(=3) 退出，且不再是裸 return
  [2] main.js 认同一个数，退出事件按退出码分两支，文案里点明「目录级独占、与端口无关」
  [3] 40s 循环里不再有 `!serverProc` 这种死条件，改用 exit 事件置的 serverExited
  [4] 真跑一次：锁被占用时，子进程退出码必须是 3（不是 0），且 15 秒内退出

跑法：python tests/webapp/selftest_boot_exitcode.py
"""
import ast
import io
import re
import sys
import time
import subprocess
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


def _py_source():
    return io.open(WEBAPP / "server.py", encoding="utf-8").read()


def _js_source():
    return io.open(WEBAPP / "electron" / "main.js", encoding="utf-8").read()


def _py_exit_const(src):
    m = re.search(r"^EXIT_LOCK_HELD\s*=\s*(\d+)\s*$", src, re.M)
    return int(m.group(1)) if m else None


def _js_exit_const(src):
    m = re.search(r"^const EXIT_LOCK_HELD\s*=\s*(\d+)\s*;", src, re.M)
    return int(m.group(1)) if m else None


def _lock_branch_src(src):
    """取出 `if not init_runtime():` 之后到下一个同级语句前的那几行。"""
    m = re.search(r"if not init_runtime\(\):\n((?:[ \t]+.*\n)+)", src)
    return m.group(1) if m else ""


def main():
    py_src = _py_source()
    js_src = _js_source()
    py_code = _py_exit_const(py_src)
    js_code = _js_exit_const(js_src)

    print("[1] 退出码：两边认同一个数")
    check("server.py 定义了 EXIT_LOCK_HELD 且为 3", py_code == 3, "实际 %r" % (py_code,))
    check("main.js 定义了 EXIT_LOCK_HELD 且为 3", js_code == 3, "实际 %r" % (js_code,))
    check("两端数值一致（改一处必须改另一处）", py_code is not None and py_code == js_code,
          "py=%r js=%r" % (py_code, js_code))

    print("[2] server.py：抢锁失败必须非 0 退出")
    branch = _lock_branch_src(py_src)
    check("抢锁失败分支存在", bool(branch.strip()))
    check("分支里调用 sys.exit(EXIT_LOCK_HELD)", "sys.exit(EXIT_LOCK_HELD)" in branch,
          "实际片段：%r" % branch[-160:])
    check("分支里先 flush（stdout 是管道，别把原因吞在缓冲里）",
          "sys.stdout.flush()" in branch)
    # 关键回归点：分支里不能再有裸 return（那正是退出码 0 的来源）
    body_wo_comments = "\n".join(
        ln for ln in branch.splitlines() if not ln.strip().startswith("#"))
    check("分支里没有裸 return（旧 bug 的源头）",
          not re.search(r"^\s+return\s*$", body_wo_comments, re.M),
          "仍在裸 return：%r" % body_wo_comments[-160:])
    # 语法层面确认这个常量在模块级可见
    tree = ast.parse(py_src)
    mod_assigns = {t.id for n in tree.body if isinstance(n, ast.Assign)
                   for t in n.targets if isinstance(t, ast.Name)}
    check("EXIT_LOCK_HELD 是模块级常量（main() 内可直接用）", "EXIT_LOCK_HELD" in mod_assigns)

    print("[3] main.js：退出事件按退出码分两支")
    check("exit 处理器里有 code === EXIT_LOCK_HELD 分支",
          "code === EXIT_LOCK_HELD" in js_src)
    check("锁被占用的文案点明「目录级 / 与端口无关」",
          "与端口无关" in js_src and "目录级" in js_src)
    check("另一支明确说「不是锁被占」并带 code",
          "不是「锁被占」" in js_src or "不是\"锁被占\"" in js_src)
    check("另一支给出可查方向（依赖/端口/初始化）",
          "依赖缺失" in js_src and "端口被别的程序占用" in js_src)
    check("exit 处理器一开始就置 serverExited = true", "serverExited = true" in js_src)
    check("startServer() 每次拉起都重置 serverExited",
          "serverExited = false;" in js_src)

    print("[4] 40 秒循环里不再有死条件")
    check("不再用 `!serverProc` 当「它死了」的判据",
          not re.search(r"if\s*\(\s*!serverProc\s*\|\|", js_src),
          "仍存在 !serverProc 判据")
    check("改用 serverExited", re.search(r"if\s*\(\s*serverExited\s*\|\|", js_src) is not None)
    check("截止时间仍在（serverExited 只是兜底，不能取消 40s 上限）",
          "Date.now() > deadline" in js_src)

    print("[5] 真跑：锁被占用时退出码必须是 3")
    lock_path = WEBAPP / ".jobs" / "server.lock"
    holder = None
    try:
        sys.path.insert(0, str(WEBAPP))
        from runlock import try_singleton_lock  # noqa: E402
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        holder = try_singleton_lock(lock_path)
        # holder 为 None 表示锁已被正在跑的服务占着 —— 同样满足"锁被占用"的前提
        check("已构造「锁被占用」前提（自己持有或已有实例持有）", True,
              "自持=%s" % (holder is not None,))
        t0 = time.time()
        proc = subprocess.run(
            [sys.executable, str(WEBAPP / "server.py"), "--port", "8813"],
            cwd=str(WEBAPP), capture_output=True, timeout=60,
            env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8",
                 "PYTHONPATH": str(WEBAPP)},
        )
        dt = time.time() - t0
        out = (proc.stdout or b"").decode("utf-8", "replace") + \
              (proc.stderr or b"").decode("utf-8", "replace")
        check("退出码 = 3（旧版是 0）", proc.returncode == 3, "实际 %r" % proc.returncode)
        check("15 秒内退出（旧版要等满 40 秒超时）", dt < 15.0, "实际 %.2fs" % dt)
        check("原因打到了 stdout（父进程能贴进错误框）", "server.lock 被占用" in out,
              "实际输出：%r" % out[-200:])
    except subprocess.TimeoutExpired:
        check("第二实例 60 秒内退出", False, "超时未退出：可能又去等端口了")
    finally:
        if holder is not None:
            try:
                holder.release()
            except Exception:
                pass

    print()
    if FAILS:
        print("失败 %d 项 / 通过 %d 项" % (len(FAILS), len(OKS)))
        for f in FAILS:
            print("   ✗ %s" % f)
        return 1
    print("全部通过：%d 项" % len(OKS))
    return 0


if __name__ == "__main__":
    sys.exit(main())
