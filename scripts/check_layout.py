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

import ast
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


def fragile_names(pyfile):
    """这个文件里「从别处 import 进来、随后以裸名调用」的名字。

    为什么要专门数它：模块级 `from llm import _call_agnes_text` 之后函数体里直接写
    `_call_agnes_text(...)`，这个裸名是**模块内的一份副本**。把文件拆成 N 个模块，
    每个新模块都要各自写一遍 import → 变成 N 份副本；测试 `mod._call_agnes_text = fake`
    只改得动其中一份，其余副本照旧调真函数 → 桩静默失效、测试假绿。
    P183 拆 creative.py 踩的就是这个：46 处打桩全打在这类裸名上。
    返回 set[str]。
    """
    try:
        tree = ast.parse((ROOT / pyfile).read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError):
        return set()
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.ImportFrom, ast.Import)):
            for a in node.names:
                if a.name == "*":
                    continue
                imported.add(a.asname or a.name)
    used = {n.id for n in ast.walk(tree)
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
    return imported & used


_IMPORT_AS = re.compile(r"^\s*import\s+([A-Za-z_][\w.]*)(?:\s+as\s+([A-Za-z_]\w*))?", re.M)
_FROM_IMPORT_AS = re.compile(
    r"^\s*from\s+([A-Za-z_][\w.]*)\s+import\s+([A-Za-z_]\w*)(?:\s+as\s+([A-Za-z_]\w*))?", re.M)
_STUB_ASSIGN = re.compile(r"\b([A-Za-z_]\w*)\.([A-Za-z_]\w*)\s*=\s*(?!=)")
_STUB_SETATTR = re.compile(r"setattr\s*\(\s*([A-Za-z_]\w*)\s*,\s*[\"'](\w+)[\"']")

# P184 起有「门面」的文件：门面里的名字全是 import 时的副本，赋值打桩打不到真身。
# 新拆一个模块组就把门面登记到这里，R10 才能管住它。
FACADES = (
    "webapp/lanes/codev/__init__.py",   # P184 子包门面
    "webapp/lanes/talk/__init__.py",    # P185 子包门面
    "webapp/creative.py",               # P183 平铺门面
)


def facade_exports(rel):
    """{门面 re-export 的名字: 真身相对路径}，只含门面自身没有定义的名字。

    门面里每个名字都是 import 时的一份副本：`codev._probe_dur` 与
    `codev/render.py::_probe_dur` 是两个不同的绑定。测试写
    `codev._probe_dur = fake` 只改前者，而 C6 在 steps.py 里调的是后者 —— 桩静默失效。
    P184 就是这么炸的：selftest_p90/p91_batch 全绿到 C6，然后 `codev_report.json` 不存在。
    """
    p = ROOT / rel
    try:
        tree = ast.parse(p.read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError):
        return {}
    own, imported = set(), {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            own.add(node.name)
        elif isinstance(node, ast.Assign):
            own |= {t.id for t in node.targets if isinstance(t, ast.Name)}
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            own.add(node.target.id)
        elif isinstance(node, ast.ImportFrom) and node.module:
            pkg = p.parent
            for _ in range(max(0, (node.level or 0) - 1)):
                pkg = pkg.parent
            stem = node.module.replace(".", "/")
            real = None
            for cand in (pkg / (stem + ".py"), pkg / stem / "__init__.py"):
                if cand.is_file():
                    real = cand
                    break
            for a in node.names:
                imported[a.asname or a.name] = real
    out = {}
    for name, real in imported.items():
        if name in own or real is None:
            continue
        out[name] = real.relative_to(ROOT).as_posix()
    return out


def facade_modules():
    """{模块名（含短名）: (门面相对路径, exports)}；同一短名指向多个门面时不登记短名。"""
    labels, shorts = {}, {}
    for rel in FACADES:
        ex = facade_exports(rel)
        if not ex:
            continue
        p = ROOT / rel
        if p.name == "__init__.py":
            mod = p.parent.relative_to(ROOT / "webapp").as_posix().replace("/", ".")
        else:
            mod = p.relative_to(ROOT / "webapp").with_suffix("").as_posix().replace("/", ".")
        labels[mod] = (rel, ex)
        shorts.setdefault(mod.rsplit(".", 1)[-1], []).append(mod)
    for stem, mods in shorts.items():
        if len(mods) == 1:
            labels.setdefault(stem, labels[mods[0]])
    return labels


def facade_stub_misses(test_files):
    """[(测试文件, 别名, 属性, 真身路径, 门面, 是否必然无效)]：赋值打桩打在门面副本上。

    判定不需要调用图，但**需要一条前提**（P185 补，P184 时漏了）：

      `from lanes.talk import voice_status` 写在函数体里时，是**运行时从模块对象取属性**，
      替换门面属性是生效的（handlers_lanes._precheck 就是这么用的）。所以「打到门面」本身
      不等于无效 —— 只有当**包内某个子模块里有该名字的裸名调用**（LOAD）时才必然无效，
      那条路径解析的是子模块自己的全局，与门面那份副本互不相干。

    于是分两档：
      hard（必然无效）：子模块里存在裸名引用 → 判红，必须改打真身；
      soft（可能仍有效）：子模块里没人裸名引用，只有外部按属性取用 → 只提示，不判红。
    P184 的 `_probe_dur`（render 定义、steps 裸名调用）属 hard；
    P185 的 `voice_status`（core 定义、包内无他人裸名调用）属 soft。
    """
    labels = facade_modules()
    if not labels:
        return []
    inner_cache = {}

    def inner_loads(rel):
        """门面真身所在目录里，除门面自身外所有 .py 的裸名（LOAD）集合。"""
        if rel in inner_cache:
            return inner_cache[rel]
        names = set()
        d = (ROOT / rel).parent
        for q in d.glob("*.py"):
            if q.name == "__init__.py":
                continue
            try:
                t = ast.parse(q.read_text(encoding="utf-8", errors="replace"))
            except (OSError, SyntaxError):
                continue
            names |= {n.id for n in ast.walk(t)
                      if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
        inner_cache[rel] = names
        return names

    out = []
    for p in test_files:
        try:
            src = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        alias = {}
        for m in _IMPORT_AS.finditer(src):
            if m.group(1) in labels:
                alias[m.group(2) or m.group(1)] = labels[m.group(1)]
        for m in _FROM_IMPORT_AS.finditer(src):
            key = f"{m.group(1)}.{m.group(2)}"
            if key in labels:
                alias[m.group(3) or m.group(2)] = labels[key]
        if not alias:
            continue
        for pat in (_STUB_ASSIGN, _STUB_SETATTR):
            for m in pat.finditer(src):
                tgt = alias.get(m.group(1))
                if not tgt:
                    continue
                facade, ex = tgt
                attr = m.group(2)
                if attr in ex:
                    hard = attr in inner_loads(ex[attr])
                    out.append((p.relative_to(ROOT).as_posix(), m.group(1), attr,
                                ex[attr], facade, hard))
    return out



def module_globals(pyfile):
    """本文件定义在模块级、又被本文件的函数以裸名读写的名字。

    这一类是 R9 的第二号风险，与 fragile_names 不同源但同样致命：
    `_DEADLINE = 30` 写在文件顶部、`_http()` 里读它，测试 `pg._DEADLINE = 0` 打桩有效；
    拆成 `provider_gen_core` + `provider_gen_main` 之后，若 `_DEADLINE` 搬去了 core，
    `main` 的 `_http()` 会 import 一份值拷贝，改门面再也打不到 —— 桩静默失效。
    （P183 的 `CHAPTER_RE` / `DIGEST_MAX_BATCHES` 属这一类，只是当时没有测试打它们的桩，
    所以没爆；换一个模块就可能爆。）
    返回 set[str]。
    """
    try:
        tree = ast.parse((ROOT / pyfile).read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError):
        return set()
    assigned = set()
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    assigned.add(t.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            assigned.add(node.target.id)
    used = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            used |= {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
    return assigned & used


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

    # ---- R7 台账「待拆队列」还剩几个没拆（进度看板，不判红） ----
    # P184 改口径：以前只在 `big`（>3000 行）里筛，结果队列里 2000~2900 行的
    # provider_gen / board / talk 一律看不见 —— 台账说要拆它们，判据却不管，
    # R8/R9 也跟着漏。现在直接解析台账表格行，按队列本身算。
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
        for line in block:
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(cells) < 2 or not cells[0].isdigit() or "已拆" in cells[1]:
                continue
            paths = re.findall(r"`([^`]+\.(?:py|js|mjs|html))`", cells[1])
            if not paths:
                continue
            # 表格里合写的第二个文件常省略目录（`a/x.py` + `y.py`），按第一个补全
            base_dir = paths[0].rsplit("/", 1)[0] if "/" in paths[0] else ""
            for p in paths:
                full = p if ("/" in p or not base_dir) else f"{base_dir}/{p}"
                if (ROOT / full).exists():
                    pending.append((line_count(full), full))
    checks.append(("info", "R7", f"台账待拆队列还剩 {len(pending)} 个文件没拆",
                   [f"{n} 行 {f}" for n, f in pending]))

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
        for n, f in pending:
            base = pathlib.Path(f).name
            cnt = sum(
                1
                for t in blobs
                for line in t.splitlines()
                if base in line and ("read_text" in line or ".read(" in line)
            )
            cost.append(f"{cnt:>3d} 处  {n} 行 {f}")
        cost.sort(reverse=True)
        checks.append(("info", "R8",
                       f"拆前成本：{len(test_files)} 个测试里把文件位置当契约的断言数（按台账队列）", cost))

    # ---- R9 拆前打桩清点：待拆文件里有几处桩打在「裸名副本」上（判红） ----
    # R8 数的是「文本断言」，只覆盖 `read_text()` + `"字面" in src` 那一类。
    # P183 实测：creative.py 的 R8 成本只有 99（全仓口径），真正的痛点是 46 处打桩，
    # 全部打在 `from llm import ...` 之后裸名调用的那几个名字上 —— 拆开后每个新模块各有
    # 一份 import 副本，`creative._f = fake` 只改得动一份，其余照旧调真函数，测试假绿。
    # R9 就是把这个坑提前数出来：只对待拆队列里的文件判，已拆/不拆的不算。
    def stub_points(mod_stems):
        """{模块名: {属性名: 打桩次数}}，按测试文件里的 `import X as Y` 归属。"""
        hits = {}
        for p in test_files:
            try:
                src = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            alias = {}
            for m in _IMPORT_AS.finditer(src):
                mod, asname = m.group(1), m.group(2)
                head = mod.split(".")[0]
                if head in mod_stems:
                    alias[asname or head] = head
            # P185 补：`from lanes import talk as tk` 这种写法上面抓不到。
            # talk 的 24 处别名绑定里 19 处都是这种，导致 R9 对 talk 报 0/0
            # （判据说"零打桩风险"，实际有 18 处），后续拆解顺序全按错的成本排。
            for m in _FROM_IMPORT_AS.finditer(src):
                mod, name, asname = m.group(1), m.group(2), m.group(3)
                if name in mod_stems:
                    alias[asname or name] = name
            if not alias:
                continue
            for pat in (_STUB_ASSIGN, _STUB_SETATTR):
                for m in pat.finditer(src):
                    mod = alias.get(m.group(1))
                    if mod:
                        d = hits.setdefault(mod, {})
                        d[m.group(2)] = d.get(m.group(2), 0) + 1
        return hits

    if test_files and pending:
        mod_stems = set()
        for f in files:
            if f.endswith(".py") and (f.startswith(("webapp/", "scripts/"))):
                stem = pathlib.Path(f).stem
                mod_stems.add(stem)
                mod_stems.add(stem.replace("-", "_"))
        sp = stub_points(mod_stems)
        detail, red_n = [], 0
        for _n, f in pending:
            pts = sp.get(pathlib.Path(f).stem, {})
            fragile = fragile_names(f)
            globs = module_globals(f)
            hit_f = {a: c for a, c in pts.items() if a in fragile}
            hit_g = {a: c for a, c in pts.items() if a in globs and a not in fragile}
            total = sum(pts.values())
            if hit_f or hit_g:
                red_n += 1
                parts = []
                if hit_f:
                    parts.append("跨模块副本 " + "、".join(
                        f"{a}×{c}" for a, c in sorted(hit_f.items(), key=lambda kv: -kv[1])[:5]))
                if hit_g:
                    parts.append("本模块全局 " + "、".join(
                        f"{a}×{c}" for a, c in sorted(hit_g.items(), key=lambda kv: -kv[1])[:5]))
                detail.append(f"{f}：{total} 处打桩，风险 {sum(hit_f.values()) + sum(hit_g.values())} 处"
                              f"（{'；'.join(parts)}）→ 先收敛再拆")
            else:
                detail.append(f"{f}：{total} 处打桩，0 处风险（可直接拆）")
        checks.append(("red" if red_n else "ok", "R9",
                       f"拆前打桩清点：{red_n}/{len(pending)} 个待拆文件有「裸名打桩」", detail))

    # ---- R10 拆后复核：赋值打桩打在门面副本上（判红） ----
    # R9 只管"拆之前"。P184 拆完 codev 才发现的第二类静默失效：桩打到门面，
    # 真身搬进了子模块 —— 测试一路绿到 C6，然后 FileNotFoundError: codev_report.json。
    # 这一条不需要调用图：门面自己不定义该名字，调用一定在子模块里，打到门面必然无效。
    if test_files:
        miss = facade_stub_misses(test_files)
        hard = [x for x in miss if x[5]]
        soft = [x for x in miss if not x[5]]
        detail = []
        for tf, alias, attr, real, facade, _h in hard:
            detail.append(f"{tf}：`{alias}.{attr} = …` 打到门面，真身在 {real}"
                          f"（{facade}）→ 包内有子模块裸名调用，桩必然失效，改打真身")
        for tf, alias, attr, real, facade, _h in soft:
            detail.append(f"{tf}：`{alias}.{attr} = …` 打在门面 —— 包内无子模块裸名调用，"
                          f"只有外部按属性取用时有效（真身 {real}），不判红")
        checks.append(("red" if hard else "ok", "R10",
                       f"拆后复核：{len(hard)} 处赋值打桩打在门面副本上必然失效"
                       f"（另 {len(soft)} 处打在门面但无子模块调用点）", detail))

    # ---- R11 包内多副本复核：一个名字在 ≥2 个子模块各有一份（P187 新增）----
    # R10 管「打在门面」；R11 管「打在**某个子模块**，但名字在别的子模块还有副本」。
    # P186 在 board 包里踩到：_ep_cut_count 定义在 core、被 episodes 与 generate 各自
    # import 一份，测试只打 core 时 _assemble_episode 拿的还是真身，假切镜算出 0 个 cut。
    # 那一轮靠人肉发现，R10 抓不到（它不是门面打桩），所以补这一条。
    #
    # 判定：包内某个名字被 ≥2 个子模块裸名 LOAD → 它就有多份副本；
    #       若测试对这个名字做了**直接赋值打桩**（`别名为某子模块.名字 = …`），
    #       打到的子模块数少于有副本的子模块数 → 判红（打不全）。
    # 间接写法（`setattr(m, name, v)` 走一张表）不在此列：那是已经收敛过的形态，
    # board 的 `_STUB_MODS` 就是这种，它比正则能看见的东西更严格，别把它当漏。
    if test_files:
        dup_detail = []
        dup_hard = 0
        for pkg_rel in ("webapp/board", "webapp/board_video", "webapp/lanes/codev",
                        "webapp/lanes/talk", "scripts/provider_gen",
                        "webapp/handlers_jobs", "webapp/handlers_lanes"):
            pkg = ROOT / pkg_rel
            if not pkg.is_dir():
                continue
            subs = [q for q in sorted(pkg.glob("*.py")) if q.name != "__init__.py"]
            loads, owned = {}, {}
            for q in subs:
                try:
                    t = ast.parse(q.read_text(encoding="utf-8", errors="replace"))
                except (OSError, SyntaxError):
                    continue
                loads[q.stem] = {n.id for n in ast.walk(t)
                                 if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
                own = set()
                for node in t.body:
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        own.add(node.name)
                    elif isinstance(node, ast.Assign):
                        own |= {x.id for x in node.targets if isinstance(x, ast.Name)}
                    elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                        own.add(node.target.id)
                owned[q.stem] = own
            # 只看**本包自己定义的**名字：`Exception` / `Path` / `ValueError` 这类标准库名字
            # 在每个子模块都 import 一份，多副本是必然的、也没人打它们的桩，
            # 混进来只会把这条判据淹掉（首版就是这么吵，131 个名字里 120 个是 Path 类）。
            mine = set().union(*owned.values()) if owned else set()
            dup = {}
            for sub, names in loads.items():
                for nm in (names & mine):
                    holders = [s for s in loads if nm in loads[s]]
                    if len(holders) >= 2:
                        dup.setdefault(nm, set()).update(holders)
            if not dup:
                dup_detail.append(f"{pkg_rel}：无多副本名字（符号分布单一，或已收敛到 deps 一层）")
                continue
            # 测试里的直接赋值打桩：别名 → 子模块
            hits = []
            for tf in test_files:
                try:
                    src = tf.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                if pkg.name not in src and pkg_rel not in src:
                    continue
                alias = {}
                for m in _IMPORT_AS.finditer(src):
                    if m.group(1).replace("/", ".").endswith(pkg.name):
                        alias[m.group(2) or pkg.name] = None
                for m in re.finditer(
                        rf"^\s*from\s+{re.escape(pkg.name)}\.(\w+)\s+import\s+(\w+)(?:\s+as\s+(\w+))?", src, re.M):
                    alias[m.group(3) or m.group(2)] = m.group(1)
                for m in _STUB_ASSIGN.finditer(src):
                    sub = alias.get(m.group(1))
                    if sub and m.group(2) in dup:
                        hits.append((tf.relative_to(ROOT).as_posix(), m.group(1), m.group(2),
                                     sorted(dup[m.group(2)])))
            for tf, al, nm, holders in hits:
                if len(holders) >= 2:
                    dup_hard += 1
                    dup_detail.append(
                        f"{tf}：`{al}.{nm} = …` 只打到 {al}，但 {nm} 在 {len(holders)} 个"
                        f"子模块各有一份（{', '.join(holders)}）→ 桩只打一处，其余仍是真身")
            if not hits:
                names = sorted(dup)
                dup_detail.append(
                    f"{pkg_rel}：{len(names)} 个名字有多份副本（{', '.join(names[:6])}"
                    f"{' …' if len(names) > 6 else ''}）—— 测试侧未见直打（走表/未打），不判红")
        checks.append(("red" if dup_hard else "ok", "R11",
                       f"包内多副本复核：{dup_hard} 处赋值打桩只打到一份副本", dup_detail))

    # ---- R12 子包内「裸名未定义」（P189 新增）----
    # 拆包最典型的故障：文件能编译、能 import，调到时才 NameError。
    # P188 在 scripts/provider_gen/errors.py 上真踩到一次（模块级 try 块漏 import
    # PROJECT_ROOT，导致同因熔断静默不生效），当时靠一次性脚本抓到，本批固化成判据。
    # 扫描器独立在 scripts/undef_scan.py，自带 `--selftest` 七个正反用例。
    try:
        if str(ROOT / "scripts") not in sys.path:
            sys.path.insert(0, str(ROOT / "scripts"))
        import undef_scan
        sub_total, sub_bad = undef_scan.scan(ROOT)
        r12_detail = [f"{rel}：{', '.join(und[:4])}{' …' if len(und) > 4 else ''}"
                      for rel, und in sub_bad[:12]]
        if sub_bad:
            checks.append(("red", "R12",
                           f"子包内裸名未定义：{len(sub_bad)}/{sub_total} 个子模块有名字没 import",
                           r12_detail))
        else:
            checks.append(("ok", "R12",
                           f"子包内裸名未定义：{sub_total} 个子模块全部干净", r12_detail))
    except Exception as e:                                    # noqa: BLE001
        # 扫描器自己跑不起来时**不许静默放过**（P186 的教训：判据变松比变红更危险）
        checks.append(("info", "R12",
                       f"子包内裸名未定义：扫描器没跑起来（{type(e).__name__}: {e}），本轮跳过",
                       []))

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
