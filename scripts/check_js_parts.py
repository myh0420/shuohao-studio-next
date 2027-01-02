# -*- coding: utf-8 -*-
"""P192 判据：`webapp/static/lanes_*.js` 这 12 片是不是「拆开了但还是一份东西」。

## 为什么要有这个判据

`lanes.js` 原来是 13803 行的**单个 IIFE**，所有 506 个顶层声明都在一个私有作用域里，
谁也撞不到谁。P192 按用户拍板「**继续全局平铺、靠 <script> 顺序**」切成 12 片之后，
这些声明全部裸露在 script 顶层，于是出现四类只在运行期才炸的坑：

1. **同名坑**：两片各有一个 `const X` —— 浏览器抛 `SyntaxError: Identifier 'X' has
   already been declared`，整页白屏；两条 `function foo` 则不报错，**后者静默覆盖前者**，
   表现为「某个按钮突然不работает」。原 IIFE 里这两种都不可能发生，拆完就可能了。
2. **顺序坑**：`'use strict'` 之后 `const`/`let` 不提升，跨片引用必须靠 `<script>` 顺序。
   HTML 里换一次顺序、或给某片加 `defer`，错误只在运行时报 `ReferenceError`。
3. **回退坑**：有人嫌 12 片麻烦，把内容又包回 `(function () { ... })()` —— 后面 11 片
   立刻什么都拿不到，页面全哑。
4. **漂移坑**：切完一次之后，某片被改了几行、别处没同步，12 片拼起来就不再等于原文件。

J1–J7 一条一条对应上面四类。跑法：

    python scripts/check_js_parts.py            # 全量
    python scripts/check_js_parts.py --json     # 给别处吃

`J5（拼接等价）` 依赖 `archive/2027-01-02_p192/lanes.js.before_split`（切前快照，不入仓）。
快照不存在时 J5 报 `skip`，不假装通过 —— 这是 `verify-self-reported-unverified` 那条口径。
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "webapp" / "static"
HTML = STATIC / "lanes.html"
SNAP = ROOT / "archive" / "2027-01-02_p192" / "lanes.js.before_split"
# P193：拼接指纹基线。入库在 scripts/ 下（快照在 archive/ 不入仓，基线必须入仓，
# 否则换一台机器 J5 就退化成 skip，"防漂移"这件事等于没有）。
BASELINE = ROOT / "scripts" / "lanes_parts_baseline.json"

PART_MAX = 1500          # 单片行数上限：再大就该继续拆
DECL = re.compile(r"^(?:async\s+)?(function|const|let|var|class)\s+([A-Za-z_$][\w$]*)")
SCRIPT = re.compile(r'<script\s+src="/static/(lanes_\d\d_[a-z_]+\.js)"([^>]*)>')

checks: list[dict] = []


def add(name, status, detail, items=None):
    checks.append({"name": name, "status": status, "detail": detail, "items": items or []})


def parts() -> list[Path]:
    return sorted(STATIC.glob("lanes_??_*.js"))


def html_order() -> list[str]:
    text = HTML.read_text(encoding="utf-8")
    return [m.group(1) for m in SCRIPT.finditer(text)]


# ── J5 用的三件套（拼回 / 指纹 / 基线落盘）────────────────
def _snap_body() -> list[str]:
    """切前快照里 IIFE 的体：去掉外层包裹与 2 空格缩进。"""
    lines = SNAP.read_text(encoding="utf-8").splitlines()
    end = max(i for i, ln in enumerate(lines) if ln.strip() == "})();")
    return [ln[2:] if ln.startswith("  ") else ln for ln in lines[11:end]]


def _rebuild() -> list[str]:
    """把 12 片按文件名顺序拼回一份（剥掉片头块注释 / 'use strict'; / 分隔空行）。"""
    out: list[str] = []
    for p in parts():
        text = p.read_text(encoding="utf-8").splitlines()
        i = 0
        if text and text[0].startswith("/*"):
            while i < len(text) and "*/" not in text[i]:
                i += 1
            i += 1
        while i < len(text) and text[i].strip() == "'use strict';":
            i += 1
        if i < len(text) and not text[i].strip():
            i += 1
        out.extend(text[i:])
    while out and not out[-1].strip():
        out.pop()
    return out


def _fingerprint(lines: list[str]) -> str:
    h = hashlib.sha256()
    for ln in lines:
        h.update(ln.encode("utf-8"))
        h.update(b"\n")
    return h.hexdigest()


def _write_baseline(lines: list[str]) -> None:
    BASELINE.write_text(json.dumps(
        {"lines": len(lines), "sha256": _fingerprint(lines),
         "at": time.strftime("%Y-%m-%d %H:%M:%S"), "about": "12 片拼回（J5 基线，P193 起）"},
        ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def main() -> int:
    ps = parts()
    order = html_order()

    # ---- J1 片数、编号连续、行数上限 ----
    nums = [int(re.match(r"lanes_(\d\d)_", p.name).group(1)) for p in ps]
    problems = []
    if len(ps) != 12:
        problems.append(f"片数 {len(ps)}，应为 12")
    if nums != list(range(1, len(ps) + 1)):
        problems.append(f"编号不连续：{nums}")
    big = [(p.name, len(p.read_text(encoding='utf-8').splitlines())) for p in ps]
    over = [f"{n} {c} 行" for n, c in big if c > PART_MAX]
    add("J1", "ok" if not problems and not over else "red",
        f"片数 {len(ps)} / 最大片 {max(c for _, c in big)} 行（上限 {PART_MAX}）",
        problems + over)

    # ---- J2 每片 node --check ----
    bad = []
    for p in ps:
        r = subprocess.run(["node", "--check", str(p)], capture_output=True, text=True)
        if r.returncode != 0:
            bad.append(f"{p.name}: {(r.stderr or r.stdout).strip().splitlines()[-1:]}")
    add("J2", "ok" if not bad else "red", f"{len(ps)} 片 node --check {'全过' if not bad else f'失败 {len(bad)}'}", bad)

    # ---- J3 顶层声明跨片唯一 ----
    seen: dict[str, list[tuple[str, str]]] = {}
    for p in ps:
        for line in p.read_text(encoding="utf-8").splitlines():
            m = DECL.match(line)
            if m:
                seen.setdefault(m.group(2), []).append((p.name, m.group(1)))
    dup = {k: v for k, v in seen.items() if len(v) > 1}
    hard = {k: v for k, v in dup.items() if {x[1] for x in v} & {"const", "let", "class"}}
    soft = {k: v for k, v in dup.items() if k not in hard}
    items = [f"{k}: {v}（const/let 重名 = SyntaxError，整页白）" for k, v in sorted(hard.items())]
    items += [f"{k}: {v}（function 重名 = 静默覆盖）" for k, v in sorted(soft.items())]
    add("J3", "ok" if not dup else "red",
        f"顶层声明 {len(seen)} 个，重名 {len(dup)} 个（其中 const/let {len(hard)}）", items)

    # ---- J4 HTML 顺序 / 完整性 / 不许 defer-async ----
    problems = []
    if order != [p.name for p in ps]:
        problems.append(f"HTML 顺序与文件名顺序不一致：HTML={order}")
    extra = [p.name for p in ps if p.name not in order]
    if extra:
        problems.append(f"HTML 里没加载：{extra}")
    for m in SCRIPT.finditer(HTML.read_text(encoding="utf-8")):
        if re.search(r"\b(defer|async)\b", m.group(2)):
            problems.append(f"{m.group(1)} 带了 defer/async，顺序不保证")
    add("J4", "ok" if not problems else "red",
        f"HTML 按序加载 {len(order)} 片，{ '顺序一致' if not problems else '有问题'}", problems)

    # ---- J5 拼接基线（P193：从"等于切前快照"改成"等于入库基线"）----
    # P192 建这条规则时的口径是「12 片拼回 == 切前 lanes.js 的 IIFE 体」，用来证明
    # 切分是纯搬运、一行没动。但片一旦被正常迭代（P193 就先改了 lanes_12_init.js），
    # 这个等式必然不成立 —— 若继续拿它当红线，等于禁止改代码。
    # 所以改成两级：
    #   ① 基线不存在但有切前快照 → 用快照建立基线，此时仍要求**逐字等于快照**（首次最强）；
    #   ② 基线存在 → 拼回的 sha256 必须等于基线；有意改片就跑 `--refresh` 刷新基线，
    #      并在 commit message 里写明「哪片因何而改」。既防悄悄漂移，又不挡正常迭代。
    if "--refresh" in sys.argv:
        # 人主动刷新：先把「旧基线 → 新拼回」的差异记进 detail，别让刷新变成无声动作。
        rebuilt = _rebuild()
        old = json.loads(BASELINE.read_text(encoding="utf-8")) if BASELINE.exists() else {}
        _write_baseline(rebuilt)
        add("J5", "ok",
            f"基线已刷新：{len(rebuilt)} 行 / 指纹 {_fingerprint(rebuilt)[:12]}…"
            f"（旧指纹 {str(old.get('sha256') or '无')[:12]}… / 旧行数 {old.get('lines', '无')}）")
    elif not BASELINE.exists():
        if not SNAP.exists():
            add("J5", "skip", "既无基线也无切前快照，拼接等价无法验证", [])
        else:
            body = _snap_body()
            rebuilt = _rebuild()
            if rebuilt == body:
                _write_baseline(rebuilt)
                add("J5", "ok", f"基线已按切前快照建立：{len(rebuilt)} 行逐字等于快照（IIFE 体去 2 空格）")
            else:
                k = next((i for i, (a, b) in enumerate(zip(rebuilt, body)) if a != b), None)
                items = [f"首个不等在第 {k+1} 行：新 {rebuilt[k]!r} / 旧 {body[k]!r}"] if k is not None else []
                add("J5", "red", f"拼回 {len(rebuilt)} 行 vs 快照 {len(body)} 行，基线未建立", items)
    else:
        rebuilt = _rebuild()
        want = json.loads(BASELINE.read_text(encoding="utf-8"))
        got = _fingerprint(rebuilt)
        if got == want.get("sha256") and len(rebuilt) == want.get("lines"):
            add("J5", "ok", f"12 片拼回 {len(rebuilt)} 行，指纹等于基线（{got[:12]}…）")
        elif "--refresh" in sys.argv:
            _write_baseline(rebuilt)
            add("J5", "ok", f"基线已刷新：{len(rebuilt)} 行 / 指纹 {_fingerprint(rebuilt)[:12]}…")
        else:
            add("J5", "red",
                f"拼回指纹与基线不符：现 {got[:12]}… / 基线 {str(want.get('sha256'))[:12]}…"
                f"（行数 {len(rebuilt)} vs {want.get('lines')}）",
                ["若这次是有意改片：跑 `python scripts/check_js_parts.py --refresh` 刷新基线，"
                 "并在 commit message 里写明哪片因何而改"])

    # ---- J6 整片不许被 IIFE 包起来（片内局部的 (function(){})() 是正常写法，不算）----
    OPEN = re.compile(r"^\(function\b")
    CLOSE = re.compile(r"^\}\s*\)\s*\(?\s*\)?")
    wrapped = []
    for p in ps:
        lines = p.read_text(encoding="utf-8").splitlines()
        exe = [ln.strip() for ln in lines
               if ln.strip() and not ln.strip().startswith(("*", "/*", "//", "*/"))
               and ln.strip() != "'use strict';"]
        if exe and OPEN.match(exe[0]) and CLOSE.match(exe[-1]):
            wrapped.append(p.name)
    add("J6", "ok" if not wrapped else "red",
        "整片都没有 IIFE 包裹" if not wrapped else f"{len(wrapped)} 片整片又被包了 IIFE", wrapped)

    # ---- J7 每片都有 'use strict' ----
    missing = []
    for p in ps:
        head = "\n".join(p.read_text(encoding="utf-8").splitlines()[:40])
        if "'use strict';" not in head:
            missing.append(p.name)
    add("J7", "ok" if not missing else "red",
        f"{len(ps) - len(missing)}/{len(ps)} 片顶部有 'use strict';", missing)

    reds = [c for c in checks if c["status"] == "red"]
    skips = [c for c in checks if c["status"] == "skip"]

    if "--json" in sys.argv:
        print(json.dumps({"checks": checks, "red": len(reds), "skip": len(skips)}, ensure_ascii=False, indent=1))
    else:
        for c in checks:
            mark = {"ok": "✓", "red": "✗", "skip": "·"}[c["status"]]
            print(f"{mark} {c['name']}  {c['detail']}")
            for it in c["items"][:8]:
                print(f"     - {it}")
        print(f"\n红项 {len(reds)} 个 / 共 {len(checks)} 条规则" + (f"，跳过 {len(skips)}" if skips else ""))
    return 1 if reds else 0


if __name__ == "__main__":
    raise SystemExit(main())
