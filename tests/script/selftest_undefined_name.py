# -*- coding: utf-8 -*-
"""未定义局部变量守卫（2026-11-25）。

背景：⑦分镜 曾整步失败，报 `NameError: name 'output_path' is not defined`。
成因是在 `board._validate_board()` 里写了一句 `_sf = output_path / "staging" / ...`
—— 而该函数的签名里根本没有 output_path，是复制粘贴调用方代码时漏改。
这类错误 compile / import 都发现不了，只有真跑到那一行才炸，而它又恰好藏在
`if _roll_call_assign_enabled(cfg):` 分支里，单元测试没覆盖到就直接进了 main。

本测试做四件事：
  1. 用 pyflakes 扫 webapp/ 下所有 .py，**任何 undefined name 都算失败**；
  2. 静态断言 _validate_board 代码里不引用 output_path（本次回归的精确锁）；
  3. 静态断言它从 board_file 反推 run 根目录、且 staging 缺失时不加参数；
  4. 在临时目录造假 run（不依赖任何真实 run），monkeypatch 掉 node 调用后
     真跑 _validate_board，断言不抛异常且 --staging 指向本 run。

用法：python scripts/selftest_undefined_name.py
"""
import ast
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

# 统一路径锚点：tests/_paths.py 按标志文件向根，测试挪到更深层级也不会断。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, SCRIPTS as HERE, WEBAPP  # noqa: E402
from _src import src_of  # noqa: E402  P186：board 拆子包后源码走 src_of 拼接
WEBAPP = ROOT / "webapp"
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


print("[1] pyflakes：webapp/*.py 无 undefined name")
py_files = sorted(str(p) for p in WEBAPP.glob("*.py"))
res = subprocess.run([sys.executable, "-m", "pyflakes"] + py_files,
                     capture_output=True, text=True, encoding="utf-8", errors="replace")
bad = [ln for ln in (res.stdout or "").splitlines() if "undefined name" in ln]
if res.returncode != 0 and not (res.stdout or "").strip() and res.stderr:
    print("  ! pyflakes 未能运行：%s" % res.stderr.strip()[:200])
check(not bad, "全部 %d 个模块无未定义变量" % len(py_files),
      detail="; ".join(bad[:5]))

print("\n[2] _validate_board 不得引用调用方变量 output_path")
src = src_of("board.py")
tree = ast.parse(src)
fn = next(n for n in ast.walk(tree)
          if isinstance(n, ast.FunctionDef) and n.name == "_validate_board")
# 只看真实代码里的名字引用；注释/文档字符串里提到它不算（本次修复的注释就提到了）
used_names = {n.id for n in ast.walk(fn) if isinstance(n, ast.Name)}
check("output_path" not in used_names,
      "_validate_board 代码里无 output_path 引用",
      detail="仍是旧写法，实跑必 NameError")

print("\n[3] staging.json 由 board_file 反推")
_sf_assigns = [n for n in ast.walk(fn) if isinstance(n, ast.Assign)
               and any(getattr(t, "id", "") == "_sf" for t in n.targets)]
_sf_expr = ast.unparse(_sf_assigns[0].value) if _sf_assigns else ""
check("parent.parent" in _sf_expr and "staging.json" in _sf_expr,
      "用 board_file 的 parent.parent 定位 run 根目录", detail=_sf_expr)
check("Path(board_file)" in _sf_expr, "对 board_file 做了 Path() 包装（兼容 str 入参）",
      detail=_sf_expr)

print("\n[4] staging 存在才加 --staging（缺失不动旧行为）")
fn_src = ast.get_source_segment(src, fn) or ""
check("if _sf.exists():" in fn_src and '"--staging"' in fn_src,
      "存在才追加 --staging，缺失保持旧行为")

print("\n[5] 真假 run 里实跑 _validate_board（monkeypatch 掉 node）")
try:
    from types import SimpleNamespace

    if str(WEBAPP) not in sys.path:
        sys.path.insert(0, str(WEBAPP))
    import board  # noqa: E402

    tmp = Path(tempfile.mkdtemp(prefix="selftest-undef-"))
    run = tmp / "run-fake"
    for sub in ("storyboard", "staging", "script", "outline", "characters"):
        (run / sub).mkdir(parents=True, exist_ok=True)
    (run / "storyboard" / "board.json").write_text("{}", encoding="utf-8")
    (run / "staging" / "staging.json").write_text("{}", encoding="utf-8")
    (run / "script" / "script.json").write_text("{}", encoding="utf-8")
    (run / "outline" / "outline.json").write_text("{}", encoding="utf-8")
    (run / "characters" / "cast.json").write_text("{}", encoding="utf-8")

    calls = []

    def _fake_run_checked(jid, args, **kw):
        calls.append(list(args))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    # P186：_validate_board 的真身在 board/checks.py，run_checked 是那边的 import 副本；
    # 打到门面 board.run_checked 改不到 checks 里的裸名调用，桩会静默失效。
    _orig = board.checks.run_checked
    board.checks.run_checked = _fake_run_checked
    try:
        probs = board._validate_board(
            str(run / "storyboard" / "board.json"),
            str(run / "script" / "script.json"),
            str(run / "outline" / "outline.json"),
            str(run / "characters" / "cast.json"),
            cfg=None)
    finally:
        board.checks.run_checked = _orig

    check(isinstance(probs, list), "返回违规列表而不是抛异常", detail=repr(probs)[:120])
    rc_calls = [c for c in calls if "fix-roll-call" in c]
    check(bool(rc_calls), "确实调用了 fix-roll-call")
    stg_calls = [c for c in rc_calls if "--staging" in c]
    check(bool(stg_calls), "staging 存在时把 --staging 透传给了 fix-roll-call")
    if stg_calls:
        i = stg_calls[0].index("--staging")
        got = stg_calls[0][i + 1].replace("\\", "/")
        want = str((run / "staging" / "staging.json")).replace("\\", "/")
        check(got == want, "透传路径指向本 run 的 staging.json",
              detail="%s != %s" % (got, want))

    # 反向：staging 缺失时不许加 --staging（旧 run 没有 ⑤ 产物也不能崩）
    (run / "staging" / "staging.json").unlink()
    calls.clear()
    board.checks.run_checked = _fake_run_checked
    try:
        board._validate_board(
            str(run / "storyboard" / "board.json"),
            str(run / "script" / "script.json"),
            str(run / "outline" / "outline.json"),
            str(run / "characters" / "cast.json"),
            cfg=None)
    finally:
        board.checks.run_checked = _orig
    check(not any("--staging" in c for c in calls),
          "staging 缺失时不加 --staging（零副作用）")

    shutil.rmtree(tmp, ignore_errors=True)
except Exception as e:  # noqa: BLE001
    check(False, "导入/调用 board._validate_board 失败", detail=repr(e))

print("\n通过 %d 项，失败 %d 项" % (passed, len(failures)))
if failures:
    print("\n失败明细：")
    for f in failures:
        print("  - " + f)
    sys.exit(1)
sys.exit(0)
