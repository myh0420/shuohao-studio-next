# -*- coding: utf-8 -*-
"""取消来源留痕回归自测。

背景：任务被停掉后只有一句「cancelled / 用户已取消」，而真正发起停止的有五种
来源（用户点停止、删除任务级联、看门狗线程已死、看门狗判卡死、重启前停旧线程）。
2026-12-18 出现「⑪ 跑到一半任务变 cancelled、⑫ 被跳过，但没人点过停止」，事后
只能靠时间点猜是谁干的。现在 _cancel_job_runtime 记录 source，流水线的取消汇总
步骤回显「（取消来源：…）」。

本自测锁两件事：
  [1] 五个调用点都必须显式传 source=（避免以后新增调用点又变成「来源未知」）；
  [2] _cancel_job_runtime 写 cancel_source、_job_cancel_source 能读回；
      不传 source 时不写脏值（老行为零扰动）。

跑法：python tests/webapp/selftest_cancel_source.py
"""
import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, WEBAPP  # noqa: E402
from _src import src_path    # noqa: E402  P189：handlers_jobs 已拆子包；P191 拆包后读碎片拼接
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


def _cancel_calls(path):
    """返回该文件里所有 _cancel_job_runtime(...) 调用的 source 关键字值（None = 没传）。"""
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    out = []
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        f = n.func
        name = f.id if isinstance(f, ast.Name) else getattr(f, "attr", "")
        if name != "_cancel_job_runtime":
            continue
        src = None
        for kw in n.keywords:
            if kw.arg == "source":
                src = ast.literal_eval(kw.value) if isinstance(kw.value, ast.Constant) else "<expr>"
        out.append(src)
    return out


def main():
    print("=" * 62)
    print("取消来源留痕自测")
    print("=" * 62)

    print("\n[1] 调用点必须写明来源")
    for fname, fpath in (("server.py", WEBAPP / "server.py"),
                          ("handlers_jobs.py", src_path("handlers_jobs.py"))):
        calls = _cancel_calls(fpath)
        check("%s 有调用点" % fname, bool(calls), "未找到 _cancel_job_runtime 调用")
        missing = [c for c in calls if not c]
        check("%s 每个调用点都传 source" % fname, not missing,
              "缺 source 的调用 %d 个" % len(missing))

    print("\n[2] job_runtime 落痕 / 读回")
    import job_runtime as jr  # noqa: E402

    class _Jobs(dict):
        _cache = {}

    orig_jobs = jr.jobs
    try:
        fake = {}
        jr.jobs = fake
        job = {"status": "running", "_cancel": False}
        fake["jX"] = job
        jr._cancel_job_runtime("jX", job, source="用户点「停止」")
        check("置了取消标记", job.get("_cancel") is True)
        check("写了 cancel_source", job.get("cancel_source") == "用户点「停止」",
              str(job.get("cancel_source")))
        check("_job_cancel_source 能读回", jr._job_cancel_source("jX") == "用户点「停止」",
              jr._job_cancel_source("jX"))

        job2 = {"status": "running"}
        fake["jY"] = job2
        jr._cancel_job_runtime("jY", job2)
        check("不传 source 时不写脏值", "cancel_source" not in job2,
              str(job2.get("cancel_source")))
        check("未知任务读回空串", jr._job_cancel_source("nope") == "")
        long_src = "x" * 400
        job3 = {}
        fake["jZ"] = job3
        jr._cancel_job_runtime("jZ", job3, source=long_src)
        check("来源长度上限 120", len(job3.get("cancel_source") or "") == 120,
              str(len(job3.get("cancel_source") or "")))
    finally:
        jr.jobs = orig_jobs

    print("\n[3] 流水线汇总步骤会回显来源")
    pipe_src = (WEBAPP / "pipeline.py").read_text(encoding="utf-8")
    check("取消汇总里带上「取消来源」", "取消来源" in pipe_src)
    check("步骤内部取消会单独 break（不记成 fail）", "_jr._PipelineCancelled" in pipe_src)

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
