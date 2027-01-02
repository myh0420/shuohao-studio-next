# -*- coding: utf-8 -*-
"""产出目录越界防护回归自测（P0-5）。

背景：多个 handler 直接收前端传来的 output_dir，绝对路径不校验就能在项目外
建目录写文件；相对路径的口径也不统一（有的按 CWD 拼，有的按 PROJECT_ROOT 拼）。
现统一走 server.resolve_output_dir()，本自测同时锁住纯函数行为和四个入口的
接线，防止以后新增入口绕过。

跑法：python tests/webapp/selftest_output_dir_guard.py
"""
import ast
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import WEBAPP  # noqa: E402
sys.path.insert(0, str(WEBAPP))

from server import PROJECT_ROOT, resolve_output_dir  # noqa: E402
from _src import src_norm, src_of, src_path    # noqa: E402  P189：handlers_jobs 已拆子包；P191 拆包后读碎片拼接

FAILS = []
OKS = []


def check(name, cond, detail=""):
    if cond:
        OKS.append(name)
        print("  ✓ %s" % name)
    else:
        FAILS.append(name)
        print("  ✗ %s%s" % (name, ("  —— " + detail) if detail else ""))


def method_tree(path, name):
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    return None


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
    print("产出目录越界防护自测（纯函数 + 四个入口接线）")
    print("=" * 62)

    root = Path(PROJECT_ROOT).resolve()

    print("\n[1] resolve_output_dir 纯函数")
    p, err = resolve_output_dir("output/run-test")
    check("相对路径按 PROJECT_ROOT 拼", err is None and p == root / "output" / "run-test",
          "得到 %s / %s" % (p, err))

    p, err = resolve_output_dir(str(root / "output" / "run-x"))
    check("项目内绝对路径放行", err is None and p == root / "output" / "run-x")

    with tempfile.TemporaryDirectory() as td:
        outside = str(Path(td).resolve())
        p, err = resolve_output_dir(outside)
        check("项目外绝对路径被拒", p is None and err and "项目目录内" in err,
              "得到 %s / %s" % (p, err))

    p, err = resolve_output_dir("../somewhere-outside")
    check("相对路径 .. 穿越被拒", p is None and err is not None, "得到 %s / %s" % (p, err))

    p, err = resolve_output_dir("output/../output/run-y")
    check("解析后仍在项目内的 .. 放行", err is None and p == root / "output" / "run-y")

    p, err = resolve_output_dir(str(root) + "-evil/run")
    check("同前缀兄弟目录被拒（非字符串前缀）", p is None and err is not None)

    p, err = resolve_output_dir("")
    check("空路径被拒", p is None and err and "需要 output_dir" in err)

    p, err = resolve_output_dir(str(root))
    check("项目根目录本身被拒", p is None and err and "项目根目录" in err)

    p, err = resolve_output_dir("output", must_exist=True)
    check("must_exist=True 存在的目录放行", err is None and p == root / "output")

    p, err = resolve_output_dir("output/__definitely_not_exists__", must_exist=True)
    check("must_exist=True 缺失目录被拒", p is None and err and "不存在" in err)

    p, err = resolve_output_dir(None)
    check("None 输入不抛异常", p is None and err is not None)

    print("\n[2] 四个入口都接线 resolve_output_dir")
    entries = [
        (WEBAPP / "server.py", "_handle_regen_episode", "单集重跑"),
        (src_path("handlers_jobs.py"), "_h_post_regen_asset", "单项资产重出"),
        (src_path("handlers_jobs.py"), "_h_post_run", "新建/续跑任务"),
        (src_path("handlers_jobs.py"), "_spawn_video_seg_job", "视频段补跑"),
    ]
    for path, name, label in entries:
        node = method_tree(path, name)
        check("找到 %s (%s)" % (name, label), node is not None)
        if node is None:
            continue
        calls = call_names(node)
        check("%s 调用 resolve_output_dir" % name, "resolve_output_dir" in calls,
              "实际: %s" % ",".join(sorted(set(calls))))

    # 防回归：入口里不能再出现旧的「裸 Path + is_absolute 三元 + resolve」口径
    print("\n[3] 旧的裸 resolve 口径已移除")
    for path, name, _label in entries:
        node = method_tree(path, name)
        if node is None:
            continue
        src = ast.dump(node)
        has_old = ("is_absolute" in src and "PROJECT_ROOT" in src and "resolve" in src)
        check("%s 无裸 resolve 口径" % name, not has_old)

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
