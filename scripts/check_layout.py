#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""源码目录整洁度判据（P181 起）。规则说明见 docs/webapp目录规范.md 第 5 节。

用法：
    python scripts/check_layout.py             # 人读，红项逐条打印
    python scripts/check_layout.py --strict    # 有红项就 exit 1（批次闸门用）
    python scripts/check_layout.py --json      # 机器读，供其它脚本消费

三条口径约定（换口径会让历史数据对不上，别改）：
  1. 只评 **git 已跟踪** 的文件。webapp/.jobs、__pycache__、.cache、logs 本来就不入库，
     评它们等于每次必红，没有指导意义。
  2. 行数一律 splitlines()，与 PowerShell Measure-Object -Line 存在 1~2 行偏差，
     不要两套口径混着做前后对比。
  3. "大文件"指单文件 > BIG 行。阈值集中在下面常量区，改阈值等于改契约，
     改之前先确认 docs/大文件拆分台账.md 已同步。
"""

import json
import pathlib
import re
import subprocess
import sys

# ---------- 阈值（改这里就是改契约） ----------
# P183 改口径：R1 判的是「顶层**族**数」而不是「顶层文件数」。
# 原因：拆大文件必然让文件数变多（creative.py 拆一次从 1 涨到 5），拿文件数当闸门
# 等于「拆得越对越红」，与 R6（单文件上限）互相打架。族的定义见 top_families()：
# 同目录里存在 `foo.py` 时，`foo_bar.py` 归入 foo 族 —— 一族 = 一个职责域。
TOP_FLAT_MAX = 55          # webapp 顶层「族」数上限（文件数只报数，不判红）
BIG = 3000                 # 单文件超过即进"待拆队列"
BIGGEST_MAX = 8000         # 单个文件行数硬上限（超过说明这个文件已经没人能整体读懂）
LEDGER = "docs/大文件拆分台账.md"   # 待拆队列必须在此登记，否则红
BAD_SUFFIX = (".bak", ".old", ".orig", ".rej", "~")
BAD_PREFIX = (".", "_")    # webapp 顶层不允许 点/下划线 开头的一次性脚本

ROOT = pathlib.Path(__file__).resolve().parent.parent


def tracked():
    """git 已跟踪文件（相对 posix 路径）。拿不到 git 就退回扫目录。"""
    try:
        out = subprocess.run(
            ["git", "-C", str(ROOT), "ls-files"],
            capture_output=True, check=True,
        ).stdout.decode("utf-8", "replace")
        return [p.strip() for p in out.splitlines() if p.strip()]
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] git ls-files 失败（{exc}），退回目录扫描", file=sys.stderr)
        return [
            p.relative_to(ROOT).as_posix()
            for p in ROOT.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts
        ]


def line_count(rel):
    """行数，splitlines 口径。读不了算 0（二进制等）。"""
    try:
        text = (ROOT / rel).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return 0
    return len(text.splitlines())


def webapp_top(files):
    """webapp 目录下、不再分子目录的入库文件。"""
    return [f for f in files if f.startswith("webapp/") and f.count("/") == 1]


def top_families(top):
    """把顶层文件按「职责域」归族：`foo_bar.py` 在 `foo.py` 存在时归 foo。

    例：creative.py / creative_core / creative_outline / creative_script /
    creative_script_trim → 同一族 `creative`，算 1 个而不是 5 个。
    没有同名主文件的（handlers_lanes.py、server.py）自成一族。
    """
    names = {f.rsplit("/", 1)[-1] for f in top}
    fams = []
    for f in top:
        base = f.rsplit("/", 1)[-1]
        stem = base.rsplit(".", 1)[0]
        fam = stem
        parts = stem.split("_")
        for i in range(len(parts) - 1, 0, -1):
            head = "_".join(parts[:i])
            if head + ".py" in names:
                fam = head
                break
        fams.append(fam)
    return fams


_IMPORT_PAT = re.compile(r"^\s*(?:from|import)\s+([A-Za-z_][\w.]*)", re.M)


def import_targets(files):
    """全部 .py 里出现过的顶层模块名（`from x.y import z` 取 x）。"""
    names = set()
    for f in files:
        if not f.endswith(".py"):
            continue
        try:
            text = (ROOT / f).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for m in _IMPORT_PAT.finditer(text):
            names.add(m.group(1).split(".")[0])
    return names


def main():
    files = tracked()
    checks = []          # (级别, 规则号, 结论, 明细list)

    # ---- R1 webapp 顶层平铺程度（按族计；文件数只报数） ----
    top = webapp_top(files)
    fams = set(top_families(top))
    level = "ok" if len(fams) <= TOP_FLAT_MAX else "red"
    checks.append((level, "R1", f"webapp 顶层 {len(fams)} 个族（上限 {TOP_FLAT_MAX}）", []))
    checks.append(("info", "R1b",
                   f"顶层入库文件 {len(top)} 个（拆解会让它变大，故不判红）", []))

    # ---- R2 备份文件不得入库 ----
    bad = [f for f in files if f.lower().endswith(BAD_SUFFIX) or "bak_" in f.lower()]
    checks.append(("ok" if not bad else "red", "R2",
                   f"入库的备份/残留文件 {len(bad)} 个", bad))

    # ---- R3 webapp 顶层不得有 点/下划线 开头的一次性脚本 ----
    stray = [f for f in top if f.rsplit("/", 1)[-1].startswith(BAD_PREFIX)]
    checks.append(("ok" if not stray else "red", "R3",
                   f"webapp 顶层的一次性脚本 {len(stray)} 个", stray))

    # ---- R4 不可 import 的命名：只有"被代码 import 却 import 不了"才算红 ----
    # 这里纠正过一版判据：webapp 顶层确实存在合法的独立命令行工具（model-config.py，
    # 用法是 `python model-config.py list`），连字符对 CLI 无害，强行改名反而破坏使用习惯。
    # 真正要防的是"别人 import 了它，但带连字符永远 import 不到"这种隐形坑。
    imported = import_targets(files)
    hyphen = [f for f in top
              if f.endswith(".py") and "-" in f.rsplit("/", 1)[-1]]
    broken = [f for f in hyphen
              if f.rsplit("/", 1)[-1] in imported
              or f.rsplit("/", 1)[-1].replace("-", "_") in imported]
    cli_tools = [f for f in hyphen if f not in broken]
    checks.append(("ok" if not broken else "red", "R4",
                   f"被 import 但不可 import 的 .py {len(broken)} 个", broken))
    if cli_tools:
        checks.append(("info", "R4b",
                       f"顶层独立命令行工具 {len(cli_tools)} 个（建议挪进 webapp/tools/）", cli_tools))

    # ---- R5 大文件必须在台账登记 ----
    scanned = ["webapp/", "scripts/", "canvas/", "tests/"]
    big = []
    for f in files:
        if not f.startswith(tuple(scanned)):
            continue
        if not f.lower().endswith((".py", ".js", ".mjs", ".html", ".css")):
            continue
        n = line_count(f)
        if n > BIG:
            big.append((n, f))
    big.sort(reverse=True)

    ledger_path = ROOT / LEDGER
    ledger = ledger_path.read_text(encoding="utf-8") if ledger_path.exists() else ""
    undeclared = [f"{n} 行 {f}" for n, f in big if pathlib.Path(f).name not in ledger]
    checks.append(("ok" if not undeclared else "red", "R5",
                   f"超 {BIG} 行文件 {len(big)} 个，台账未登记 {len(undeclared)} 个", undeclared))

    # ---- R6 最大单文件硬上限 ----
    biggest = big[0] if big else (0, "-")
    checks.append(("ok" if biggest[0] <= BIGGEST_MAX else "red", "R6",
                   f"最大单文件 {biggest[0]} 行 {biggest[1]}（硬上限 {BIGGEST_MAX}）", []))

    # ---- R7 台账「待拆队列」里还剩多大（进度看板，不判红） ----
    pending = []
    if ledger:
        # 只看「待拆队列」这一节：从"待拆队列"标题到下一个二级标题之间。
        # 不能全文搜"计划拆"，否则第三节「明确不拆」的表格也会被算进来。
        block, inside = [], False
        for line in ledger.splitlines():
            if line.startswith("## "):
                inside = "待拆队列" in line
                continue
            if inside:
                block.append(line)
        queue = "\n".join(block)
        # 必须匹配完整相对路径：台账里"server.py 注入列表加几行"这种句子会误伤，
        # 而真正的排队行写的是 `webapp/handlers_lanes.py` 全路径。
        for n, f in big:
            if f in queue:
                pending.append(f"{n} 行 {f}")
    checks.append(("info", "R7", f"待拆队列中仍超阈值 {len(pending)} 个", pending))

    # ---- R8 源码文本契约成本：拆这个文件要改多少个测试（只报数，不判红） ----
    # 这是"拆前算价"：tests 里凡是 `read_text()` 之后 `"某段字面" in src` 的断言，
    # 都把文件位置当成了契约，文件一拆就整片变红——不是功能坏了。
    # 台账第三节按这个数字排拆解顺序，不按行数排。
    tests_dir = ROOT / "tests"
    test_files = ([p for p in tests_dir.rglob("*.py") if "__pycache__" not in p.parts]
                  if tests_dir.exists() else [])
    if test_files:
        blobs = []
        for p in test_files:
            try:
                blobs.append(p.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                continue
        cost = []
        for n, f in big:
            base = pathlib.Path(f).name
            cnt = sum(
                1
                for t in blobs
                for line in t.splitlines()
                if base in line and ("read_text" in line or ".read(" in line)
            )
            cost.append(f"{cnt:>3d} 处  {f}")
        checks.append(("info", "R8",
                       f"拆前成本：{len(test_files)} 个测试里把文件位置当契约的断言数", cost))

    if "--json" in sys.argv:
        print(json.dumps({
            "root": str(ROOT),
            "tracked": len(files),
            "webapp_top": len(top),
            "big": [{"lines": n, "file": f} for n, f in big],
            "checks": [{"level": lv, "rule": r, "summary": s, "detail": d} for lv, r, s, d in checks],
        }, ensure_ascii=False, indent=2))
    else:
        mark = {"ok": "✓", "red": "✗", "info": "·"}
        print(f"源码目录判据 · {ROOT} · 入库文件 {len(files)} 个")
        print("=" * 78)
        for lv, rule, summary, detail in checks:
            print(f"{mark[lv]} {rule}  {summary}")
            for d in detail:
                print(f"      - {d}")
        print("=" * 78)
        red = sum(1 for lv, *_ in checks if lv == "red")
        print(f"红项 {red} 个 / 共 {len(checks)} 条规则。"
              f"{'可以进批。' if red == 0 else '按 doc 里给的顺序逐条消。'}")

    red = sum(1 for lv, *_ in checks if lv == "red")
    return 1 if ("--strict" in sys.argv and red) else 0


if __name__ == "__main__":
    sys.exit(main())
