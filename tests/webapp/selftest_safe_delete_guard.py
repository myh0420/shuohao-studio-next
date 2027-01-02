# -*- coding: utf-8 -*-
"""回归自测：任务线程不得被「安全删除守卫」的 SystemExit 静默杀死。

背景（2026-11-17 深夜实锤）
--------------------------
WorkBuddy 通过 ``PYTHONPATH=.../vendor/shim`` 给 Python 注入 ``sitecustomize.py``，
劫持 ``os.unlink / os.remove / shutil.rmtree`` 走 safe-delete（移入回收站）。
同一 session 下删除计数**按 tool call id 分桶**（阈值默认 20），而长驻服务进程
继承的是**启动时那个已失效的 tool call id**，桶计数只增不减 → 迟早撞阈值 →
守卫返回非零 → ``sitecustomize`` 用 ``raise SystemExit(1)`` 表达「需要确认」。

``SystemExit`` **不是 Exception 子类** → ``except Exception`` 捕不到 →
线程静默死亡：无 traceback、job 永远挂 running、看门狗也跟着死。

放大器：``_mirror_job_json()`` 每次保存任务状态都先 ``final.unlink()`` 再
``os.replace`` ——「保存即删除」，等于给每个服务进程埋雷。

本自测断言：
1. ``_mirror_job_json`` 不再调用 ``unlink``（只 ``os.replace``）；
2. ``runlock._safe_unlink`` 存在，且对 ``OSError / SystemExit / Exception`` 全兜住
   （删不掉就留着，绝不把异常抛给调用方）；
3. ``_save_job`` / worker / ``_watchdog_loop`` 三处都有 ``except SystemExit``
   分支（看门狗自己绝不能死）；
4. 全项目 webapp 运行期模块不再有裸 ``.unlink()`` 调用（统一走 ``_safe_unlink``）。

跑法：``python scripts/selftest_safe_delete_guard.py``
"""
import ast
import os
import sys
from pathlib import Path

# 统一路径锚点：tests/_paths.py 按标志文件向根，测试挪到更深层级也不会断。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, SCRIPTS as HERE, WEBAPP  # noqa: E402
from _src import src_norm, src_of, src_path    # noqa: E402  P189：handlers_jobs 已拆子包；P191 拆包后读碎片拼接
sys.path.insert(0, str(WEBAPP))

FAILS = []
OKS = []


def check(name, cond, detail=""):
    if cond:
        OKS.append(name)
        print("  ✓ %s" % name)
    else:
        FAILS.append(name)
        print("  ✗ %s%s" % (name, ("  —— " + detail) if detail else ""))


def read(path):
    return Path(path).read_text(encoding="utf-8")


def has_except_systemexit(src, func_marker):
    """在指定函数体里找 `except SystemExit`。"""
    try:
        tree = ast.parse(src)
    except SyntaxError as e:
        return False, "parse error: %s" % e
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                and func_marker in node.name:
            for h in ast.walk(node):
                if isinstance(h, ast.ExceptHandler):
                    t = h.type
                    names = []
                    if t is None:
                        names = ["<bare>"]
                    elif isinstance(t, ast.Name):
                        names = [t.id]
                    elif isinstance(t, ast.Tuple):
                        names = [e.id for e in t.elts if isinstance(e, ast.Name)]
                    if "SystemExit" in names:
                        return True, ""
            return False, "函数 %s 里没有 except SystemExit" % node.name
    return False, "找不到函数 %s" % func_marker


def main():
    print("=" * 62)
    print("安全删除守卫回归自测（SystemExit 不得静默杀死线程）")
    print("=" * 62)

    # ── [1] _mirror_job_json 不得再先删后写 ──────────────────────────
    print("\n[1] _mirror_job_json 不再触发删除守卫")
    srv = read(WEBAPP / "server.py")
    tree = ast.parse(srv)
    fn = None
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_mirror_job_json":
            fn = node
            break
    check("找到 _mirror_job_json", fn is not None)
    if fn:
        calls_unlink = False
        calls_replace = False
        for n in ast.walk(fn):
            if isinstance(n, ast.Call):
                f = n.func
                if isinstance(f, ast.Attribute) and f.attr == "unlink":
                    calls_unlink = True
                if isinstance(f, ast.Attribute) and f.attr == "replace":
                    calls_replace = True
        check("不再调用 unlink（保存即删除是这次猝死的放大器）", not calls_unlink)
        check("仍然调用 os.replace 原子覆盖", calls_replace)

    # ── [2] runlock._safe_unlink 兜住所有异常 ───────────────────────
    print("\n[2] runlock._safe_unlink 存在且兜住全部异常")
    import runlock
    check("runlock._safe_unlink 存在", hasattr(runlock, "_safe_unlink"))
    if hasattr(runlock, "_safe_unlink"):
        ok, exc = True, None
        try:
            runlock._safe_unlink("/definitely/not/exist/x.json")
        except SystemExit:
            ok, exc = False, "SystemExit 漏出来了"
        except OSError:
            ok, exc = False, "OSError 漏出来了"
        except Exception as e:
            ok, exc = False, "Exception 漏出来了: %s" % e
        check("删不存在的文件也不抛异常", ok, exc or "")

    # ── [3] 三处都要有 except SystemExit ─────────────────────────────
    print("\n[3] 三处关键路径都有 except SystemExit")
    ok, why = has_except_systemexit(srv, "_save_job")
    check("_save_job 接住 SystemExit", ok, why)
    ok, why = has_except_systemexit(srv, "_mirror_job_json")
    check("_mirror_job_json 接住 SystemExit", ok, why)
    ok, why = has_except_systemexit(srv, "_watchdog_loop")
    check("_watchdog_loop 接住 SystemExit（看门狗死了就没人收尾）", ok, why)
    # run_job（worker）在 P7 Handler 拆分后落到 handlers_jobs.py；
    # 只扫 server.py 会「找不到函数」而假红 —— 这里两处都查，定位与守卫意图不变。
    ok, why = False, "server.py / handlers_jobs.py 均未找到 run_job"
    for _f, _p in (("server.py", WEBAPP / "server.py"),
                   ("handlers_jobs.py", src_path("handlers_jobs.py"))):
        if not _p.exists():
            continue
        _ok, _why = has_except_systemexit(read(_p), "run_job")
        if _ok:
            ok, why = True, _f + ": " + _why
            break
        why = _f + ": " + _why
    check("run_job（worker）接住 SystemExit", ok, why)

    # ── [3b] P0-3 补齐的三处 worker 也要接住 SystemExit ──────────────
    # 这三处曾在 safe-delete 守卫触发时静默退出：任务永远 running、无 traceback。
    print("\n[3b] 重启续跑 / 单项重出 / 视频补跑 worker 的 SystemExit 终态")
    checks = [
        (srv, "_restart_run", "重启续跑 worker"),
        (read(src_path("handlers_jobs.py")), "_run_regen", "单项重出 worker"),
        (read(src_path("handlers_jobs.py")), "_spawn_video_seg_job", "视频补跑 worker"),
    ]
    for _src, _marker, _label in checks:
        _ok, _why = has_except_systemexit(_src, _marker)
        check("%s 接住 SystemExit" % _label, _ok, _why)
        # 不能只是空 except：分支里必须真的落 error 终态。
        try:
            _tree = ast.parse(_src)
        except SyntaxError:
            _tree = None
        _found = False
        if _tree is not None:
            for _node in ast.walk(_tree):
                if isinstance(_node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                        and _marker in _node.name:
                    for _h in ast.walk(_node):
                        if not isinstance(_h, ast.ExceptHandler):
                            continue
                        _t = _h.type
                        if not (isinstance(_t, ast.Name) and _t.id == "SystemExit"):
                            continue
                        _seg = ast.dump(ast.Module(body=_h.body, type_ignores=[]))
                        if ("status" in _seg and "error" in _seg) or "error" in _seg:
                            _found = True
                    break
        check("%s 的 SystemExit 分支写了 error 终态" % _label, _found)

    # 公共文案函数：三处口径一致、截断生效、不修改入参
    import job_runtime
    check("job_runtime.system_exit_message 存在",
          hasattr(job_runtime, "system_exit_message"))
    if hasattr(job_runtime, "system_exit_message"):
        _m = job_runtime.system_exit_message(SystemExit("需要确认"), "重启续跑")
        check("SystemExit 文案含标签与原因",
              "重启续跑" in _m and "需要确认" in _m and "SystemExit" in _m, _m)
        _long = job_runtime.system_exit_message(SystemExit("x" * 500))
        check("超长原因截断到 200 字符", len(_long) < 300, "长度 %d" % len(_long))

    # ── [4] 运行期模块不得再有裸 unlink ──────────────────────────────
    print("\n[4] webapp 运行期模块不再有裸 .unlink()")
    runtime_modules = ["server.py", "runlock.py",
                       "creative.py", "pipeline.py", "pipeline_steps.py"]
    _targets = [(fnm, WEBAPP / fnm) for fnm in runtime_modules]
    # P186：board 已拆成子包。原来只扫 board.py，拆完那一行会静默跳过（文件不存在）——
    # 判据不能因为拆分而变松，这里改成逐个子模块都扫。
    _bdir = WEBAPP / "board"
    if _bdir.is_dir():
        _targets += [("board/" + q.name, q) for q in sorted(_bdir.glob("*.py"))]
    # P187：把上批留下的三处漏检补齐 —— 拆分当时没登记，判据从那天起就在静默跳过：
    #   ① P183 creative.py 拆成**平铺碎片**（creative_core / _outline / _script / _script_trim），
    #      runtime_modules 里只有 creative.py 这个门面，四块碎片从来没被扫过；
    #   ② P184 lanes/codev/ 子包；③ P185 lanes/talk/ 子包。
    # 外加本批新拆的 board_video/。规矩统一成一句：**文件拆成什么形态，判据就按那个形态扫**。
    for _stem in ("creative",):
        _targets += [("%s_*.py → %s" % (_stem, q.name), q)
                     for q in sorted(WEBAPP.glob(_stem + "_*.py"))]
    for _sub in ("board_video", "lanes/codev", "lanes/talk"):
        _d = WEBAPP / _sub
        if _d.is_dir():
            _targets += [(_sub + "/" + q.name, q) for q in sorted(_d.glob("*.py"))]
    for fnm, p in _targets:
        if not p.exists():
            continue
        src = read(p)
        try:
            t = ast.parse(src)
        except SyntaxError as e:
            check("%s 可解析" % fnm, False, str(e))
            continue
        bare = []
        for node in ast.walk(t):
            if isinstance(node, ast.Call):
                f = node.func
                if isinstance(f, ast.Attribute) and f.attr == "unlink":
                    bare.append(node.lineno)
        # runlock.py 自身的 _safe_unlink 内部必然调用 os.unlink —— 那是封装点，允许
        if fnm == "runlock.py":
            safe_fn_lines = set()
            for node in ast.walk(t):
                if isinstance(node, ast.FunctionDef) and node.name == "_safe_unlink":
                    for n in ast.walk(node):
                        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) \
                                and n.func.attr == "unlink":
                            safe_fn_lines.add(n.lineno)
            bare = [ln for ln in bare if ln not in safe_fn_lines]
        check("%s 无裸 unlink（%d 处）" % (fnm, len(bare)),
              not bare, ("行 " + ",".join(map(str, bare))) if bare else "")

    # ── [5] 生成脚本不得用旧快照覆盖 mixin 的手工修复 ─────────────────
    print("\n[5] handler mixin 防旧脚本覆盖")
    regen = ROOT / "scripts" / "_split_handler_mixin.py"
    if regen.exists():
        src = read(regen)
        check("生成脚本有显式令牌门槛", "SHUOHAO_ALLOW_HANDLER_REGEN" in src)
        check("令牌门槛在 main() 内", "def main():" in src and
              src.index("SHUOHAO_ALLOW_HANDLER_REGEN") > src.index("def main():"))
    else:
        check("生成脚本已移除（一次性迁移完成）", True)
    for fnm, fpath in (("handlers_jobs.py", src_path("handlers_jobs.py")),
                        ("handlers_config.py", WEBAPP / "handlers_config.py")):
        head = read(fpath)[:600]
        check("%s 头部注明禁止重跑生成脚本" % fnm,
              "禁止重跑" in head and "_split_handler_mixin.py" in head)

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
