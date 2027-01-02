# -*- coding: utf-8 -*-
"""P116：单测里"抽一段场景源码、丢进 node 跑一遍"的公用小库。

P113、P114、P115 三批各写了一遍同样的东西：正则从 `scenes/*.js` 里抽一个函数、
手拼一段假 canvas、写临时 .js、`subprocess` 跑、取最后一行 JSON。
三份之间只差"抽哪个函数、喂哪句话"，可每份都容易漏带一个模块级常量——
漏了的表现不是报错，是这段源码在 node 里 `ReferenceError`，断言于是**全空**，
看着"没有失败"，其实一个都没验（P115 就被这个绊过）。

这个库只做三件事，把上面的重复与坑收在一处：

    const_of(src, name)      抽一个模块级 const（含结尾分号）
    func_of(src, name)       抽一个整函数（按 `function name(...) {` 到 `\\n  }`）
    run_node(parts, body)    拼起来跑，返回 (最后一行 JSON, 错误文字)

P145 又加了一层：前几批反复踩"替身少抽了被新加进来的依赖"这个坑（P142 少
`voxFailList`、P143 少 `querySelector`、P144 让 P122 一次红 44 条），每次都是
跑起来才看见 ReferenceError，而报错行还说不到点子上。所以静态先算一遍：

    module_defs(src)              这一个文件里定义了哪些模块级名字
    deps_of(src, name)            某个函数（递归）用到哪些同文件定义
    pull(src, names)              把名字连同依赖一起抽成源码块列表（依赖在前）
    missing_deps(src, names)      给了这些名字当替身，还漏了谁

`run_node` 的 `body` 里自己定义 `out`，库里负责补 `console.log(JSON.stringify(out))`。
"""

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

# 假 canvas：每个字 100px 宽。折行类判据只关心"一行放得下几个字"，
# 用等宽假字体量出来的边界最干净（真字体会让 3 个字时而塞得进、时而塞不进）。
CANVAS = ("const g = { font: '', "
          "measureText(s) { return { width: String(s).length * 100 }; } };")


def node_exe():
    """本机 node 的绝对路径；没有就返回 None（调用方据此说"跑不了"，不静默跳过）。"""
    return shutil.which("node")


def const_of(src, name):
    """抽 `const NAME = ...;` 整块。

    不能用"非贪婪到第一个分号"——词表是 `(function(){ ... })();` 这种跨行的东西，
    里面每行一个分号，非贪婪会在第一个分号就断，抽出来的是一段残码。
    这里按括号深度与字符串引号配平，只在"深度 0 且后面直接换行"的那个分号收尾。
    抽不到返回空串（调用方据此显式报失败）。
    """
    key = "const " + str(name) + " ="
    i = src.find(key)
    if i < 0:
        return ""
    k = i + len(key)
    depth = 0
    quote = ""
    while k < len(src):
        ch = src[k]
        if quote:
            if ch == "\\":
                k += 2
                continue
            if ch == quote:
                quote = ""
        elif ch in "'\"`":
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif ch == ";" and depth <= 0 and src[k + 1:k + 2] in ("\n", "\r"):
            return src[i:k + 2]
        k += 1
    return ""


def func_of(src, name, indent=None):
    """抽一个函数体。

    缩进按这一份源码**自己的**模块级层级来（`module_indent`）：
    - P192 之前 lanes.js 是一个 IIFE，顶层函数收尾是 `\\n  }`（缩进 2）；
    - P192 之后它切成 12 片平铺在 script 顶层，收尾是 `\\n}`（缩进 0）。
    写死 2 的话，切完这个函数一个都抽不出来，报错只会说「那段渲染不出来」，
    看不出是缩进的事。所以默认改成自动，只有显式传 indent 才照传的来。
    """
    if indent is None:
        indent = module_indent(src)
    pat = (r"function " + re.escape(str(name)) + r"\([^)]*\) \{[\s\S]*?\n"
           + (" " * int(indent)) + r"\}\n")
    m = re.search(pat, src)
    return m.group(0) if m else ""


# ── P145：替身的依赖边界 ───────────────────────────────────────────
# 前几批的坑都是同一个形状：某个共用函数被改了，新加的依赖没进老批的 PARTS，
# 单测跑起来是一串 ReferenceError，而报错信息（"qPrefixTerm is not defined"）
# 只说少了谁，不说"这一批一共少了几样、补哪几样就够"。这几件工具把那件事
# 从"跑起来才知道"变成"抽之前就能算出来"。

# node 里自带的、不需要从场景源码里抽的名字。宁可写多不可写少——
# 漏写一个内置名只会多报一次"缺依赖"（人看一眼就知道是内置），
# 而多写一个场景名会让真漏掉的依赖静默过关。
BUILTIN_JS = set("""
String Number Boolean Object Array Math JSON Date RegExp Promise Error TypeError RangeError
Symbol Proxy Reflect Intl Set Map WeakMap WeakSet BigInt
console document window localStorage sessionStorage
fetch setTimeout clearTimeout setInterval clearInterval requestAnimationFrame
encodeURIComponent decodeURIComponent encodeURI decodeURI parseInt parseFloat isNaN isFinite
alert confirm prompt navigator location history performance
Blob File FileReader FormData URL URLSearchParams Headers Request Response AbortController
Image Audio Video HTMLElement Event CustomEvent MutationObserver IntersectionObserver
queueMicrotask structuredClone globalThis undefined null true false this arguments
async await function return if else for while do switch case break continue new typeof
instanceof in of delete void try catch finally throw class extends super
escape unescape atob btoa crypto caches indexedDB
""".split())

# 场景源码里"定义了名字"的两种形状。**只认模块级那一档缩进**：
# 函数体里的 `const a = ...` 也长这样（lanes.js 里遍地都是），不按缩进卡一下，
# module_defs 会把几百个局部变量当成模块级定义，deps_of 立刻变成一锅粥。
# P192：`( +)` 改成 `( *)` —— 平铺到 script 顶层的 12 片，模块级就是 0 缩进；
# 原来那个 `+` 只认 1 个空格以上，于是平铺文件的 module_indent 被算成 2（取到了
# 函数体里的第一层），func_of 一个函数都抽不出来。
_DEF_ANY = re.compile(r"^( *)(?:async )?(?:const |function )", re.M)
_DEF_CONST_T = r"^ {%d}const\s+([A-Za-z_$][\w$]*)\s*="
_DEF_FUNC_T = r"^ {%d}(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\("
_WORD = re.compile(r"[A-Za-z_$][\w$]*")

# 各批替身共同桩掉的名字：DOM 选择器、页面状态、记盘、请求、提示条。
# 它们进 `missing_deps` 只说明"这函数会碰页面"，不说明"替身漏抽了谁"——
# 混在一起报，人得先把这些认一遍才看得见真漏的那几个。
HARNESS_STUBS = {"$", "S", "LP", "API", "esc", "jget", "store", "jobNote", "LANE_TITLE"}


def module_indent(src):
    """这一文件里模块级定义的缩进（取 const/function 出现的最小缩进）。"""
    inds = [len(m.group(1)) for m in _DEF_ANY.finditer(str(src or ""))]
    return min(inds) if inds else 0


def module_defs(src, indent=None):
    """这个文件里定义了哪些模块级名字（const / function）。返回集合。"""
    s = str(src or "")
    ind = module_indent(s) if indent is None else max(0, int(indent))
    return (set(re.findall(_DEF_CONST_T % ind, s, re.M))
            | set(re.findall(_DEF_FUNC_T % ind, s, re.M)))



def _body_of(src, name):
    """按名字取它的定义源码：先试 function，再试 const。取不到返回空串。"""
    f = func_of(src, name)
    if f:
        return f
    return const_of(src, name)


def deps_of(src, name, depth=4):
    """某个定义（递归）用到哪些同文件定义。

    只看"这一文件里也有定义"的名字——否则每个 `Math.round` 都会进来。
    递归有层数上限：共用函数经常互相调用（jobHay ↔ qStateWord），
    不设上限在环上会一直转。
    """
    defs = module_defs(src)
    seen = set()
    frontier = [str(name)]
    found = set()
    for _lv in range(max(1, int(depth))):
        nxt = []
        for nm in frontier:
            code = _body_of(src, nm)
            if not code:
                continue
            for w in _WORD.findall(code):
                if w in defs and w != nm and w not in found and w not in seen:
                    found.add(w)
                    nxt.append(w)
        seen |= set(nxt)
        frontier = nxt
        if not frontier:
            break
    return found


def missing_deps(src, names, ignore=None, depth=4):
    """给了 `names` 当替身，还漏了谁。

    `ignore` 放"这套测法自己桩掉的名字"（DOM 选择器 `$`、页面状态 `S`、
    记盘 `store` 这些）——它们不是漏抽，是测法本来就不该把 DOM 搬进 node。
    默认用 `HARNESS_STUBS`，因为它就是各批替身反复桩的那几个。

    返回 `{"need": [...], "ghost": [...]}`：
      need  —— 这份源码里定义了、但这些名字的依赖里要它，而 names 里没给。
               **它就是会 ReferenceError 的那个名单**，抽之前补上就不会红。
      ghost —— 依赖里出现、但这份源码里没有定义、也不是 node 内置的名字。
               这种是真·外部依赖（场景文件自己 also 引了别处的函数），
               替身补不了，只能打桩或换断言。
    两个列表都排过序，报错时顺序稳定。
    """
    given = set(str(x) for x in (names or []))
    skip = set(HARNESS_STUBS if ignore is None else ignore)
    defs = module_defs(src)
    need, ghost = set(), set()
    for nm in given:
        for d in deps_of(src, nm, depth=depth):
            if d in given or d in skip:
                continue
            (need if d in defs else ghost).add(d)
    ghost = set(x for x in ghost if x not in BUILTIN_JS)
    return {"need": sorted(need), "ghost": sorted(ghost)}


def pull(src, names, depth=4, ignore=None):
    """把名字连同它们的依赖一起抽出来，拼成可直接丢进 `run_node` 的源码块列表。

    顺序：先所有 const，再所有 function。原因是 const 不提升——函数体里
    引用 const 是运行时的事（无所谓顺序），但 const 自己求值时若引用了另一个
    const（比如 Q_ST_LOOKUP 由 Q_ST_WORDS 算出来），被引用的那个必须先执行。
    函数声明会提升，放最后最省心。

    `ignore` 默认是 `HARNESS_STUBS`：`const LP = window.LanesPanel` 这种名字
    抽进 node 只会得到 "window is not defined"，而它本来就该由测法自己桩。
    想连它们一起抽（比如要看清依赖全貌）就传 `ignore=set()`。
    """
    skip = set(HARNESS_STUBS if ignore is None else ignore)
    given = list(names or [])
    want = []
    for nm in given:
        if nm not in want:
            want.append(nm)
    for nm in given:
        for d in sorted(deps_of(src, nm, depth=depth)):
            if d not in want and d not in skip:
                want.append(d)
    bodies = {}
    for nm in want:
        b = _body_of(src, nm)
        if b:
            bodies[nm] = b
    is_func = lambda b: (b.lstrip().startswith("function")
                         or b.lstrip().startswith("async function"))
    consts = [nm for nm in bodies if not is_func(bodies[nm])]
    funcs = [nm for nm in bodies if is_func(bodies[nm])]
    # const 之间也有先后：Q_ST_LOOKUP 是拿 Q_ST_WORDS 算出来的，先出 LOOKUP 就是
    # "Cannot access before initialization"。按"被依赖的先出"排一遍拓扑；
    # 函数声明会提升，不参与排序（互相调用也能跑）。
    ordered, stack = [], set()

    def _visit(nm):
        if nm in ordered or nm in stack:
            return
        stack.add(nm)
        for d in sorted(deps_of(src, nm, depth=depth)):
            if d in consts:
                _visit(d)
        stack.discard(nm)
        if nm not in ordered:
            ordered.append(nm)

    for nm in consts:
        _visit(nm)
    return [bodies[nm] for nm in ordered] + [bodies[nm] for nm in funcs]


def run_node(parts, body, timeout=60, canvas=CANVAS, async_wrap=False):
    """把源码块 + 假 canvas + body 拼成一个临时脚本跑掉。

    `async_wrap=True` 时把 body 连同取数那一行包进 async IIFE——
    被测的函数里有 `await`（例如走接口再重画）时，同步调用会在
    `console.log(JSON.stringify(out))` 那一刻还没赋值，报的是
    `out is not defined`，看着像断言写错，其实是没等这一次跑完。
    包进 async 后 node 会等事件循环跑空才退出，取的才是跑完那一刻的结果。

    返回 `(结果字典, 错误文字)`：能跑通且最后一行是 JSON 时错误为空；
    否则结果为 None、错误里带上 node 的 stderr 或"没 node"。
    调用方拿到 None 时必须让断言显式失败——静默跳过等于假装验过。
    """
    exe = node_exe()
    if not exe:
        return None, "本机没有 node"
    chunks = [str(p) for p in (parts or []) if p]
    if canvas:
        chunks.append(str(canvas))
    if async_wrap:
        chunks.append("(async () => {\n" + str(body)
                      + "\nconsole.log(JSON.stringify(out));\n})();")
    else:
        chunks.append(str(body))
        chunks.append("console.log(JSON.stringify(out));")
    src = "\n".join(chunks) + "\n"

    box = tempfile.mkdtemp(prefix="lanes_js_")
    try:
        f = Path(box) / "t.js"
        f.write_text(src, encoding="utf-8")
        r = subprocess.run([exe, str(f)], capture_output=True, text=True,
                           timeout=timeout)
    finally:
        shutil.rmtree(box, ignore_errors=True)

    lines = [ln for ln in (r.stdout or "").strip().splitlines() if ln.strip()]
    if not lines:
        err = (r.stderr or "").strip()
        return None, (err[:400] or "node 没输出")
    try:
        return json.loads(lines[-1]), ""
    except Exception as e:                      # noqa: BLE001
        return None, "%s / %s" % (e, lines[-1][:200])
