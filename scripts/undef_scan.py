"""undef_scan.py — 子包内子模块的「裸名未定义」静态体检（P189 立，check_layout 的 R12 用它）。

为什么要它
----------
拆包最典型的故障不是语法错，而是**名字没 import**：文件能编译、能 import 成功，
直到某个函数被调用才 NameError。`py_compile` 与 `ast.parse` 都查不出来，因为语法是合法的。

P188 在 `scripts/provider_gen/errors.py` 上真踩到一次：模块级 `try:` 块里用了
`PROJECT_ROOT` 却没 import。因为 `try:` 块没有顶层符号名，依赖图收集时整块被当成
「无引用」，生成 import 清单时就漏了一条。症状极其隐蔽——`lanes.circuit` 导入失败 →
`_BreakerSet = None` → **同因熔断静默不生效**，测试只报「一次退避都没申请」。

判定口径
--------
对每个作用域（模块 / 每个函数 / 每个类）分别算账：某作用域里出现的 `Name(Load)`，
若它既不是

  - 本作用域绑定：参数（含 posonly / kwonly / *args / **kw）、赋值与 AnnAssign 目标、
    for 与 with 的目标、except as 名、推导式与 lambda 的参数、global 与 nonlocal 声明、
    嵌套 def 与 class 的名字、import 绑定的名字、match 的捕获名
  - 也不是任一祖先作用域的绑定（闭包捕获外层局部变量是常态）
  - 也不是模块级绑定（函数体读模块级名字更是常态）
  - 也不是内建（含 `__file__` / `__name__` 这类编译器给的名字）

就报出来。

刻意不判的噪音
--------------
- 含 `import *` 的模块整体跳过：无法静态判定
- 含 `globals()` / `locals()` / `eval()` / `exec()` / `vars()` 的模块整体跳过
- `__init__.py` 跳过：门面 re-export 天然不在本模块定义

自检
----
`python scripts/undef_scan.py --selftest` 跑七个正反用例（4 个别报、3 个不许报）。
这条自检必须留着：第一版判据只看了模块级表达式、完全没进函数体，
「函数体里用了没 import 的名字」它报空——判据太弱的时候，它自己不会喊。
"""
import ast
import builtins
import os
import pathlib
import sys

BUILTINS = set(dir(builtins)) | {
    "__file__", "__name__", "__doc__", "__package__", "__spec__", "__loader__",
    "__builtins__", "__debug__", "__annotations__", "WindowsError",
}
NOISE_FUNCS = ("globals(", "locals(", "eval(", "exec(", "vars(", "__import__(")
SKIP_DIRS = {"__pycache__", ".git", "node_modules", "electron", "archive", ".tmp", ".jobs",
             "output", "dist", "build"}


class Scope:
    """一个作用域的绑定集与引用集。parent 指向词法外层，用于闭包捕获判定。"""

    def __init__(self, parent=None):
        self.loads = set()
        self.bound = set()
        self.parent = parent

    def readable(self):
        out = set(self.bound)
        p = self.parent
        while p is not None:
            out |= p.bound
            p = p.parent
        return out


def _targets(node, bound):
    if isinstance(node, ast.Name):
        bound.add(node.id)
    elif isinstance(node, (ast.Tuple, ast.List)):
        for e in node.elts:
            _targets(e, bound)
    elif isinstance(node, ast.Starred):
        _targets(node.value, bound)


def collect_expr(node, sc):
    """收一个表达式里的 Load；扣掉它自己内嵌的 lambda / 推导式局部名。"""
    local = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Lambda):
            a = sub.args
            local.update(x.arg for x in list(a.posonlyargs) + list(a.args) + list(a.kwonlyargs) if x.arg)
            if a.vararg:
                local.add(a.vararg.arg)
            if a.kwarg:
                local.add(a.kwarg.arg)
        elif isinstance(sub, ast.comprehension):
            for t in ast.walk(sub.target):
                if isinstance(t, ast.Name):
                    local.add(t.id)
    sc.loads |= {s.id for s in ast.walk(node)
                 if isinstance(s, ast.Name) and isinstance(s.ctx, ast.Load)} - local


def handle_body(stmts, sc, pending):
    """处理一串语句：更新 sc.bound 与 sc.loads；嵌套 def/class 另开作用域压进 pending。"""
    for st in stmts:
        if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
            sc.bound.add(st.name)
            for d in st.decorator_list:
                collect_expr(d, sc)
            for d in list(st.args.defaults) + list(st.args.kw_defaults):
                if d is not None:
                    collect_expr(d, sc)
            inner = Scope(sc)
            a = st.args
            inner.bound.update(x.arg for x in list(a.posonlyargs) + list(a.args) + list(a.kwonlyargs) if x.arg)
            if a.vararg:
                inner.bound.add(a.vararg.arg)
            if a.kwarg:
                inner.bound.add(a.kwarg.arg)
            handle_body(st.body, inner, pending)
            pending.append((st.name, st.lineno, inner))
        elif isinstance(st, ast.ClassDef):
            sc.bound.add(st.name)
            for d in st.decorator_list:
                collect_expr(d, sc)
            for b in st.bases:
                collect_expr(b, sc)
            inner = Scope(sc)
            handle_body(st.body, inner, pending)
            pending.append(("<class %s>" % st.name, st.lineno, inner))
        elif isinstance(st, ast.Assign):
            for t in st.targets:
                _targets(t, sc.bound)
                collect_expr(t, sc)
            collect_expr(st.value, sc)
        elif isinstance(st, ast.AnnAssign):
            _targets(st.target, sc.bound)
            if st.value is not None:
                collect_expr(st.value, sc)
        elif isinstance(st, ast.AugAssign):
            collect_expr(st.target, sc)
            collect_expr(st.value, sc)
        elif isinstance(st, (ast.For, ast.AsyncFor)):
            collect_expr(st.iter, sc)
            _targets(st.target, sc.bound)
            handle_body(st.body, sc, pending)
            handle_body(st.orelse, sc, pending)
        elif isinstance(st, (ast.With, ast.AsyncWith)):
            for item in st.items:
                collect_expr(item.context_expr, sc)
                if item.optional_vars is not None:
                    _targets(item.optional_vars, sc.bound)
            handle_body(st.body, sc, pending)
        elif isinstance(st, ast.Try) or type(st).__name__ == "TryStar":
            handle_body(st.body, sc, pending)
            for h in st.handlers:
                if h.type is not None:
                    collect_expr(h.type, sc)
                if h.name:
                    sc.bound.add(h.name)
                handle_body(h.body, sc, pending)
            handle_body(st.orelse, sc, pending)
            handle_body(st.finalbody, sc, pending)
        elif isinstance(st, (ast.If, ast.While)):
            collect_expr(st.test, sc)
            handle_body(st.body, sc, pending)
            handle_body(st.orelse, sc, pending)
        elif isinstance(st, ast.Match):
            collect_expr(st.subject, sc)
            for case in st.cases:
                for sub in ast.walk(case.pattern):
                    if isinstance(sub, ast.MatchAs) and sub.name:
                        sc.bound.add(sub.name)
                    elif isinstance(sub, ast.MatchStar) and sub.name:
                        sc.bound.add(sub.name)
                    elif isinstance(sub, ast.MatchMapping) and sub.rest:
                        sc.bound.add(sub.rest)
                if case.guard is not None:
                    collect_expr(case.guard, sc)
                handle_body(case.body, sc, pending)
        elif isinstance(st, (ast.Global, ast.Nonlocal)):
            sc.bound.update(st.names)
        elif isinstance(st, (ast.Import, ast.ImportFrom)):
            for a in st.names:
                if a.name == "*":
                    sc.bound.add("*")
                else:
                    sc.bound.add((a.asname or a.name).split(".")[0])
        elif isinstance(st, ast.Delete):
            for t in st.targets:
                collect_expr(t, sc)
        else:
            # Expr / Return / Raise / Assert / Break / Continue / Pass：体内只有表达式
            for sub in ast.iter_child_nodes(st):
                if isinstance(sub, ast.expr):
                    collect_expr(sub, sc)


def check_source(src, label="<memory>"):
    """返回 [「名字（作用域 …）」…]，空列表表示干净。"""
    if "import *" in src:
        return []
    if any(f in src for f in NOISE_FUNCS):
        return []
    try:
        tree = ast.parse(src)
    except SyntaxError as e:
        return ["<语法错误 %s:%s>" % (label, e.lineno or 0)]
    mod = Scope()
    pending = []
    handle_body(tree.body, mod, pending)
    bad = []
    # 模块作用域自己也要查：P188 那个真 bug 就在模块级 try 块里，
    # 只看函数作用域会把它整条漏掉。
    for u in sorted(mod.loads - mod.bound - BUILTINS):
        bad.append("%s（模块作用域）" % u)
    for name, lineno, inner in pending:
        for u in sorted(inner.loads - inner.readable() - BUILTINS):
            bad.append("%s（作用域 %s:%d）" % (u, name, lineno))
    return bad


def check_file(path):
    try:
        src = pathlib.Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return check_source(src, label=str(path))


def iter_package_modules(root, bases=("webapp", "scripts")):
    """列出所有「含 __init__.py 的目录」下的子模块（不含门面本身）。"""
    root = pathlib.Path(root)
    for base in bases:
        top = root / base
        if not top.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(top):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            d = pathlib.Path(dirpath)
            if not (d / "__init__.py").exists():
                continue
            for fn in sorted(filenames):
                if fn.endswith(".py") and fn != "__init__.py":
                    yield d / fn


def scan(root, bases=("webapp", "scripts")):
    """返回 (扫描数, [(相对路径, 问题列表)…])。"""
    total = 0
    bad = []
    root = pathlib.Path(root)
    for q in iter_package_modules(root, bases):
        total += 1
        und = check_file(q)
        if und:
            bad.append((q.relative_to(root).as_posix(), und))
    return total, bad


SELFTEST_CASES = {
    # 名字              源码                                              期望报出？
    "bad_func": ("import os\n\ndef f():\n    return PROJECT_ROOT / 'x'\n", True),
    "good_mod": ("from pathlib import Path\nPROJECT_ROOT = Path('.')\ndef f():\n    return PROJECT_ROOT / 'x'\n", False),
    "bad_try": ("import os\ntry:\n    X = PROJECT_ROOT / 'w'\nexcept ImportError:\n    X = None\n", True),
    "ok_comp": ("P=[{'id':'a'}]\nBY={p['id']: p for p in P}\ndef g():\n    return [p for p in P]\n", False),
    "bad_nested": ("def outer():\n    def inner():\n        return MYSTERY\n    return inner()\n", True),
    "ok_closure": ("def outer(url):\n    def inner():\n        return url\n    return inner\n", False),
    "ok_class": ("class A:\n    def m(self):\n        return self.x\n", False),
}


def selftest():
    fails = 0
    for name, (src, want) in SELFTEST_CASES.items():
        got = bool(check_source(src, name))
        ok = got == want
        fails += 0 if ok else 1
        print("%s %-11s 期望%s 实际%s" % ("✓" if ok else "✗", name,
                                        "报出" if want else "干净", "报出" if got else "干净"))
    print("\n判据自检：%d 过 / %d 败" % (len(SELFTEST_CASES) - fails, fails))
    return 1 if fails else 0


def main(argv):
    if "--selftest" in argv:
        return selftest()
    root = pathlib.Path(".").resolve()
    total, bad = scan(root)
    for rel, und in bad:
        print("!! %s" % rel)
        for u in und[:12]:
            print("   - %s" % u)
        if len(und) > 12:
            print("   ... 共 %d 个" % len(und))
    print("扫描 %d 个子模块，%d 个有裸名未定义" % (total, len(bad)))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
