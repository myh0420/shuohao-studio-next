# -*- coding: utf-8 -*-
"""统一测试入口：一次跑完 tests/ 下所有自测 + 各技能包自带自测。

    python tests/run_all.py                # 全跑（分类顺序执行）
    python tests/run_all.py --only video   # 只跑某一类（可逗号分隔：video,image）
    python tests/run_all.py --list         # 只列清单，不执行
    python tests/run_all.py --skip-skills  # 跳过 skills/ 内自测
    python tests/run_all.py -q             # 安静模式（只打印失败明细与汇总）
    python tests/run_all.py --timeout 900  # 单个测试超时秒数（默认 600）

退出码：0=全通过；1=有失败；2=有超时（也计失败）。
每个测试都是独立子进程，互不污染；输出只有失败时回放末尾若干行。
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR))
from _paths import ROOT  # noqa: E402

# 分类顺序 = 打印顺序，也方便按流水线步骤阅读
CATEGORY_ORDER = [
    "pipeline", "script", "stage", "image", "video", "finalize",
    "model", "webapp", "canvas", "lanes",
]
CATEGORY_LABEL = {
    "pipeline": "流水线编排",
    "script": "⑤剧本 / ⑦分镜",
    "stage": "⑥站位",
    "image": "③圣经卡 / ④美术 / ⑧关键帧",
    "video": "⑨视频",
    "finalize": "⑫成片",
    "model": "模型层 / 记账",
    "webapp": "服务端 / 运行时",
    "canvas": "画布 app",
    "lanes": "支路（talk / reverse / persona）",
    "skills": "技能包自带自测",
}


def _node():
    return "node"


def discover():
    """返回 [(category, name, argv, cwd)]，按分类顺序。

    两处来源：
    - `tests/<分类>/selftest*`（老结构，按目录分类）；
    - `tests/test_*.py`（支路时代的根级单元测试：talk / reverse / 并发 / 模板库）。
      这些以前只能手动直跑，漏跑一次就没人知道，现在统一归到 `lanes` 分类。
      `smoke_*.py` 是真起任务跑片的冒烟脚本（十几秒到几分钟），**不进默认套件**，
      要跑就手动 `python tests/smoke_reverse_lane.py`。
    """
    found = {c: [] for c in CATEGORY_ORDER}
    for cat in CATEGORY_ORDER:
        d = TESTS_DIR / cat
        if not d.is_dir():
            continue
        for p in sorted(d.iterdir()):
            if p.suffix == ".py" and p.name.startswith("selftest"):
                found[cat].append((p.stem, [sys.executable, str(p)], ROOT))
            elif p.suffix == ".mjs" and p.name.startswith("selftest"):
                found[cat].append((p.stem, [_node(), str(p)], ROOT))
    for p in sorted(TESTS_DIR.glob("test_*.py")):
        found["lanes"].append((p.stem, [sys.executable, str(p)], ROOT))
    return found


def discover_skills():
    """skills/<pkg>/scripts/ 下的自测（不搬文件，就地跑，保持技能包自洽）。"""
    out = []
    sk = ROOT / "skills"
    if not sk.is_dir():
        return out
    for pkg in sorted(sk.iterdir()):
        sd = pkg / "scripts"
        if not sd.is_dir():
            continue
        for p in sorted(sd.iterdir()):
            if p.suffix == ".mjs" and ("selftest" in p.name):
                out.append((pkg.name, p.stem, [_node(), str(p)], ROOT))
            elif p.suffix == ".py" and re.match(r"^(selftest|test_)", p.name):
                out.append((pkg.name, p.stem, [sys.executable, str(p)], ROOT))
    return out


def run_one(argv, cwd, timeout):
    env = dict(os.environ)
    # 报告自测需要知道技能根（否则 report.mjs 会去找 skills/shuohao-report/skills/）
    env.setdefault("SHUOHAO_SKILLS_DIR", str(ROOT))
    t0 = time.time()
    try:
        r = subprocess.run(argv, cwd=str(cwd), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout, env=env)
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or "") + (e.stderr or "")
        return None, time.time() - t0, out if isinstance(out, str) else ""
    except FileNotFoundError as e:
        return None, 0.0, "解释器缺失：%s" % e
    return r.returncode, time.time() - t0, (r.stdout or "") + (r.stderr or "")


def tail_lines(text, n=12):
    lines = [ln.rstrip() for ln in (text or "").splitlines() if ln.strip()]
    return "\n".join(lines[-n:])


SKIP_MARK = "__SKIP__"


def skip_reason(out):
    """认出 `tests/_fixtures.py` 打的跳过标记，返回一句话原因；没标记返回 None。

    口径：缺历史产物夹具 → 跳过，**不计通过也不计失败**，汇总里单独一行。
    这样「产品坏了」和「输入不在」不会混在同一个红色里。
    """
    if SKIP_MARK not in (out or ""):
        return None
    for ln in (out or "").splitlines():
        if ln.startswith(SKIP_MARK) and "缺夹具" in ln:
            return ln.split("：", 1)[-1].strip()
    return "缺历史产物夹具（见 tests/_fixtures.py）"


def load_known_failures():
    """已知失败白名单：照跑照报，但不计入失败（避免既存问题长期把套件染红）。"""
    p = TESTS_DIR / "known_failures.json"
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return {k: v for k, v in raw.items() if not k.startswith("_")}


def main():
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("--only", default="", help="只跑指定分类，逗号分隔")
    ap.add_argument("--list", action="store_true", help="只列清单")
    ap.add_argument("--skip-skills", action="store_true", help="跳过 skills/ 自测")
    ap.add_argument("--timeout", type=int, default=600, help="单测超时秒数")
    ap.add_argument("-q", "--quiet", action="store_true", help="安静模式")
    args = ap.parse_args()

    only = {c.strip() for c in args.only.split(",") if c.strip()}
    suites = discover()
    skills = [] if args.skip_skills else discover_skills()

    plan = []
    for cat in CATEGORY_ORDER:
        if only and cat not in only:
            continue
        for name, argv, cwd in suites.get(cat, []):
            plan.append((cat, name, argv, cwd))
    if only:
        # --only skills 或 --only <技能包名> 时也允许单独跑技能自测
        want_skills = "skills" in only or any(c in {p[0] for p in skills} for c in only)
        if not want_skills:
            skills = [s for s in skills if s[0] in only]
    for pkg, name, argv, cwd in skills:
        plan.append(("skills", "%s/%s" % (pkg, name), argv, cwd))

    total = len(plan)
    print("=" * 72)
    print("项目测试总览：%d 项（分类：%s）" % (
        total, "、".join(c for c in CATEGORY_ORDER + ["skills"]
                        if any(p[0] == c for p in plan))))
    print("=" * 72)
    if args.list:
        for cat, name, _a, _c in plan:
            print("  [%-8s] %s" % (cat, name))
        return 0
    if not total:
        print("没有匹配的测试。用 --list 看清单。")
        return 0

    results = []
    known = load_known_failures()
    cur = None
    for i, (cat, name, argv, cwd) in enumerate(plan, 1):
        if cat != cur:
            cur = cat
            print("\n── %s ── %s" % (cat, CATEGORY_LABEL.get(cat, "")))
        rc, sec, out = run_one(argv, cwd, args.timeout)
        skip = skip_reason(out)
        ok = rc == 0 and not skip
        results.append((cat, name, ok, rc, sec, out))
        if not args.quiet:
            if skip:
                mark, note = "-", "  跳过：%s" % skip[:70]
            elif ok:
                mark, note = "✓", ""
            else:
                mark, note = ("⚠" if name in known else "✗"), (
                    "  已知失败" if name in known
                    else "  (rc=%s)" % (rc if rc is not None else "timeout"))
            print("  %s %-42s %5.1fs%s" % (mark, name, sec, note))

    # 跳过 = 缺历史产物夹具（output/ 不入库），既不算通过也不算失败
    skips = [(cat, name, skip_reason(out)) for cat, name, _ok, _rc, _sec, out in results
             if skip_reason(out)]
    fails = [r for r in results if not r[2] and r[1] not in known and not skip_reason(r[5])]
    xfails = [r for r in results if not r[2] and r[1] in known and not skip_reason(r[5])]
    print("\n" + "=" * 72)
    if skips:
        print("跳过 %d 项（缺历史产物夹具，不是失败）：" % len(skips))
        for cat, name, why in skips:
            print("  - [%s] %-38s %s" % (cat, name, (why or "")[:90]))
    if xfails:
        print("已知失败 %d 项（不计入失败，见 tests/known_failures.json）：" % len(xfails))
        for cat, name, _ok, rc, sec, out in xfails:
            print("  ⚠ [%s] %s —— %s" % (cat, name, known.get(name, "")[:120]))
    if fails:
        print("失败 %d / %d：" % (len(fails), total))
        for cat, name, _ok, rc, sec, out in fails:
            print("\n✗ [%s] %s  (rc=%s, %.1fs)" % (cat, name, rc, sec))
            print(tail_lines(out, 15))
        print("\n" + "=" * 72)
        print("汇总：%d 通过，%d 失败，%d 已知失败，%d 跳过（共 %d）" % (
            total - len(fails) - len(xfails) - len(skips), len(fails), len(xfails),
            len(skips), total))
        return 1
    print("汇总：%d 项通过，%d 项已知失败，%d 项跳过（缺夹具），总耗时 %.1fs" % (
        total - len(xfails) - len(skips), len(xfails), len(skips),
        sum(r[4] for r in results)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
