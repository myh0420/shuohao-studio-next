# -*- coding: utf-8 -*-
"""js_shape.py —— 量一个前端 JS 文件的「块表」和「静态闭包」。

为什么要有这个：想按「首屏必需」拆包，先得知道每个函数块多大、从入口出发的
静态闭包到底圈住多少。裸数花括号会被模板字符串里的 `${...}` 带偏（上一版量出
renderSteps=365KB 这种假数），所以这里用一个小词法器：字符串、模板串、注释、
正则字面量里的括号都不计数。

用法：
    python scripts/js_shape.py webapp/static/lanes.js --entry init --entry loadJobs
    python scripts/js_shape.py webapp/static/lanes.js --json out.json --top 15
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import deque
from pathlib import Path


def scan_depths(s: str) -> list[int]:
    """每个偏移处（进入该字符前）的花括号深度。"""
    depth = [0] * (len(s) + 1)
    i = 0
    d = 0
    prev = ""
    n = len(s)
    while i < n:
        ch = s[i]
        depth[i] = d
        if ch == "/" and i + 1 < n and s[i + 1] == "/":
            j = s.find("\n", i)
            j = n if j < 0 else j
            for k in range(i, j):
                depth[k] = d
            i = j
            continue
        if ch == "/" and i + 1 < n and s[i + 1] == "*":
            j = s.find("*/", i + 2)
            j = n if j < 0 else j + 2
            for k in range(i, j):
                depth[k] = d
            i = j
            continue
        if ch in "'\"":
            q = ch
            j = i + 1
            while j < n:
                if s[j] == "\\":
                    j += 2
                    continue
                if s[j] == q:
                    j += 1
                    break
                j += 1
            for k in range(i, j):
                depth[k] = d
            i = j
            prev = q
            continue
        if ch == "`":
            j = i + 1
            while j < n:
                if s[j] == "\\":
                    j += 2
                    continue
                if s[j] == "`":
                    j += 1
                    break
                if s[j] == "$" and j + 1 < n and s[j + 1] == "{":
                    depth[j] = d
                    depth[j + 1] = d
                    j += 2
                    inner = 1
                    while j < n and inner > 0:
                        if s[j] == "{":
                            inner += 1
                        elif s[j] == "}":
                            inner -= 1
                        depth[j] = d
                        j += 1
                    continue
                depth[j] = d
                j += 1
            for k in range(i, min(j, n)):
                depth[k] = d
            i = j
            prev = "`"
            continue
        if ch == "/" and prev in ("", "(", ",", "=", ":", "[", "!", "&", "|", "?", "{", "}", ";", "return"):
            j = i + 1
            while j < n:
                if s[j] == "\\":
                    j += 2
                    continue
                if s[j] == "/":
                    j += 1
                    break
                if s[j] == "\n":
                    break
                j += 1
            for k in range(i, j):
                depth[k] = d
            i = j
            prev = "/"
            continue
        if ch == "{":
            d += 1
        elif ch == "}":
            d -= 1
        if not ch.isspace():
            prev = ch
        i += 1
    depth[n] = d
    return depth


TOP_PAT = re.compile(
    r"^  (?:async\s+)?(?:function\s+([A-Za-z_$][\w$]*)\s*\(|(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=)",
    re.M)
IDENT = re.compile(r"(?<![.\w$])([A-Za-z_$][\w$]*)")


def shape(text: str):
    n = len(text)
    depth = scan_depths(text)
    starts = []
    for m in TOP_PAT.finditer(text):
        starts.append((m.start(), m.group(1) or m.group(2)))
    blocks = {}
    for idx, (off, name) in enumerate(starts):
        nxt = starts[idx + 1][0] if idx + 1 < len(starts) else n
        base = depth[off]
        end = nxt
        j = off
        while j < nxt:
            if depth[j] == base and text[j] == "}" and j > off:
                end = j + 1
                break
            j += 1
        if name not in blocks:
            blocks[name] = (off, end)
    return text, depth, blocks


def deps_of(text, blocks, name):
    a, b = blocks[name]
    body = text[a:b]
    return {x for x in IDENT.findall(body) if x in blocks and x != name}


def closure(text, blocks, seeds):
    seen, q = set(), deque([s for s in seeds if s in blocks])
    while q:
        cur = q.popleft()
        if cur in seen:
            continue
        seen.add(cur)
        q.extend(deps_of(text, blocks, cur))
    return seen


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("js")
    ap.add_argument("--entry", action="append", default=[])
    ap.add_argument("--json")
    ap.add_argument("--top", type=int, default=10)
    a = ap.parse_args(argv)
    path = Path(a.js)
    text = path.read_text(encoding="utf-8")
    text, depth, blocks = shape(text)
    n = len(text)
    covered = sum(b - a2 for a2, b in blocks.values())
    print("文件 %s：%d 字符，结尾深度 %d" % (path.name, n, depth[n]))
    print("顶层块 %d 个，覆盖 %d 字符（%.0f%%）" % (len(blocks), covered, covered * 100.0 / n))
    sizes = sorted(((b - a2, nm) for nm, (a2, b) in blocks.items()), reverse=True)
    print("最大的 %d 块：" % a.top)
    for sz, nm in sizes[:a.top]:
        print("   %7d  %s" % (sz, nm))
    seeds = a.entry or []
    cl = closure(text, blocks, seeds) if seeds else set()
    if seeds:
        cs = sum(blocks[nm][1] - blocks[nm][0] for nm in cl)
        print("静态闭包（种子 %s）：%d 个块，%d 字符（%.1f%%）" % ("/".join(seeds), len(cl), cs, cs * 100.0 / n))
        outside = [(nm, sz) for sz, nm in sizes if nm not in cl]
        print("闭包外最大 8 块：" + "、".join("%s %d" % (nm, sz) for nm, sz in outside[:8]))
    if a.json:
        payload = {
            "file": path.name,
            "chars": n,
            "blocks": {nm: [a2, b, b - a2] for nm, (a2, b) in blocks.items()},
            "closure": sorted(cl),
            "closure_chars": sum(blocks[nm][1] - blocks[nm][0] for nm in cl) if seeds else 0,
            "sizes_top": [{"name": nm, "chars": sz} for sz, nm in sizes[:60]],
        }
        out = Path(a.json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        print("写 JSON:", a.json)
    return 0


if __name__ == "__main__":
    sys.exit(main())
