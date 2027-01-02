# -*- coding: utf-8 -*-
"""⑨ 步骤状态守卫（2026-11-27）：步骤详情不能是字面量 `'stdout'`。

事故现场：用户在步骤列表里看到
    ✗ ⑨导出seedance 'stdout'
    ✗ ⑨视频-E01-01..05 'stdout'
连导出步骤都挂，且详情就是 `'stdout'` 五个字符——这是 str(KeyError('stdout'))。

根因在 board.py 的 ⑨ `_step` 辅助函数：`steps[-1]` 新建时只有
name/status/started_at，没有 stdout 键；只有 rc=3（异步提交）分支才会写它。
rc=0（正常出片）或 rc=1（失败）时，`steps[-1]["stdout"] = steps[-1]["stdout"] or ...`
直接读不存在的键 → KeyError → 外层 except 吞成 status=error、详情 `'stdout'`。
视频其实已正常出片，只是步骤被误标失败（⑨导出是 node 命令 rc=0，必现）。

修复：抽纯函数 `_merge_step_stdout()` 用 .get() 读，键不存在时回落本次 stdout。
本测试做两件事：
  [1] 纯函数行为：无 stdout 键（rc=0/1）、已有说明（rc=3）、空值、截断。
  [2] AST 锁：board.py 里不许再出现 `steps[-1]["stdout"] = steps[-1]["stdout"]`
      这种「先读后写自身」的自引用赋值（不管键名，未来换键也拦）。

用法：python tests/video/selftest_video_step_status.py
"""
import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT  # noqa: E402
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # tests/（P187：让 _src 可 import）
from _src import src_of  # noqa: E402  P187：拆包后按碎片拼回原文件文本
import board_video as board  # noqa: E402

passed = 0
failures = []


def check(cond, label, detail=""):
    global passed
    if cond:
        passed += 1
        print("  ✓ " + label)
    else:
        failures.append(label)
        print("  ✗ " + label + (("  ← " + detail) if detail else ""))


# ── [1] 纯函数行为 ──────────────────────────────────────────────
f = board._merge_step_stdout

# 事故核心：新建 step（无 stdout 键）+ rc=0 正常出片 → 回落 stdout，绝不抛
check(f({"name": "⑨视频-E01-01", "status": "running"}, "已出片 5.2MB") == "已出片 5.2MB",
      "rc=0：step 无 stdout 键 → 回落本次 stdout，不抛 KeyError")

# rc=1 失败也要拿到 stderr 之外的 stdout（失败原因常在这里）
check(f({"name": "⑨导出seedance", "status": "running"}, "export ok") == "export ok",
      "rc=1：step 无 stdout 键同样回落")

# rc=3 分支已写入「已提交异步」说明 → 必须保留，不能被本次 stdout 覆盖
_rc3 = "raw out\n（退出码 3：已提交异步，等网关回调落盘）"
check(f({"stdout": _rc3}, "raw out") == _rc3,
      "rc=3：保留已写入的异步说明，不被覆盖")

# 显式空串当没写（和原 `or` 语义一致）
check(f({"stdout": ""}, "fallback") == "fallback", "已有 stdout 为空串 → 回落")
check(f({"stdout": None}, "fallback") == "fallback", "已有 stdout 为 None → 回落")

# stdout 是 None（子进程没输出）
check(f({}, None) == "", "stdout=None → 空串，不抛")

# 截断护栏：两边都限 2000（rc=3 说明里带长 stdout 时也不会撑爆 step）
check(len(f({"stdout": "A" * 5000}, "B" * 5000)) == 2000, "结果长度 ≤ 2000")
check(f({"stdout": "A" * 3000}, "B" * 100) == "A" * 2000,
      " rc=3 已有值超长 → 截到 2000")
check(f({}, "B" * 3000) == "B" * 2000, "本次 stdout 超长 → 截到 2000")
check(len(f({}, "X" * 100, limit=10)) == 10, "limit 可调")

# 原对象不被就地改写（纯函数约定）
_step = {"name": "x", "status": "running"}
f(_step, "out")
check("stdout" not in _step, "纯函数：不修改传入的 step 字典")


# ── [2] AST 锁：不许再出现自引用赋值 ─────────────────────────────
src = src_of("board_video.py")
tree = ast.parse(src)

# 找形如 `X[...] = X[...] or ...` 且左右是同一个下标目标（自引用先读后写）
self_refs = []
for node in ast.walk(tree):
    if not isinstance(node, ast.Assign) or len(node.targets) != 1:
        continue
    tgt = node.targets[0]
    if not isinstance(tgt, ast.Subscript):
        continue
    val = node.value
    if not isinstance(val, ast.BoolOp) or not isinstance(val.op, ast.Or):
        continue
    first = val.values[0] if val.values else None
    if not isinstance(first, ast.Subscript):
        continue
    # 左右都是 Subscript 且都取同一个 base（steps[-1]）→ 自引用读自身
    if (isinstance(tgt.value, ast.Subscript) and isinstance(first.value, ast.Subscript)
            and ast.dump(tgt.value) == ast.dump(first.value)):
        self_refs.append(node.lineno)

check(not self_refs, "board.py 无 `steps[-1][k] = steps[-1][k] or ...` 自引用赋值",
      "行号 " + str(self_refs))
check("_merge_step_stdout(steps[-1], r.stdout)" in src,
      "_step 改为调用 _merge_step_stdout")

print("\n" + "=" * 60)
if failures:
    print("FAILED %d / %d" % (len(failures), passed + len(failures)))
    for f_ in failures:
        print("  - " + f_)
    sys.exit(1)
print("ALL PASS：%d 项" % passed)
