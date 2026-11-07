#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
修复 script.json 里「台词 speaker/line/delivery 被漏到 scene 层级」的结构缺陷。

背景：剧本 LLM 偶尔会把某条台词的字段漏写到 scene 对象层级（而不是 flow 数组项里），
导致下游 _parse_script_beats / _script_line_beats 只扫 flow，把漏出的台词/语气整条忽略。
本脚本把漏出的字段归位到 flow：
  - 整条台词（speaker+line+delivery 都在 scene 层）→ 作为新 flow 项补回（否则该句对白丢失）
  - 仅 delivery 漏出、line 在 flow 内 → 合并到最后一条同人台词上（否则语气提示丢失）

用法：
  python scripts/repair_script_json.py <script.json> [--inplace]
不传 --inplace 时输出 <原文件名>.repaired.json，不破坏原文件。
"""
import argparse
import json
import sys
from pathlib import Path


def repair_scene(s):
    if not isinstance(s, dict):
        return 0
    flow = s.get("flow") or []
    if not isinstance(flow, list):
        flow = []
    stray = {k: s.pop(k, None) for k in ("speaker", "line", "delivery") if k in s}
    if not stray:
        return 0
    sl, ln, dl = stray.get("speaker"), stray.get("line"), stray.get("delivery")
    fixed = 0
    if ln and (sl or dl):
        flow.append({"speaker": sl, "line": ln, "delivery": dl})
        fixed += 1
    elif dl and flow and isinstance(flow[-1], dict) \
            and flow[-1].get("speaker") == sl and not flow[-1].get("delivery"):
        flow[-1]["delivery"] = dl
        fixed += 1
    s["flow"] = flow
    return fixed


def main():
    ap = argparse.ArgumentParser(description="修复 script.json 漏层台词")
    ap.add_argument("path", help="script.json 路径")
    ap.add_argument("--inplace", action="store_true", help="直接覆盖原文件")
    a = ap.parse_args()

    p = Path(a.path)
    if not p.exists():
        print(f"文件不存在: {p}", file=sys.stderr)
        return 2
    d = json.loads(p.read_text(encoding="utf-8"))

    total = 0
    for ep in (d.get("episodes") or []):
        if not isinstance(ep, dict):
            continue
        for sc in (ep.get("scenes") or []):
            total += repair_scene(sc)

    out = p if a.inplace else p.with_name(p.stem + ".repaired" + p.suffix)
    out.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已修复 {total} 处漏层台词 -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
