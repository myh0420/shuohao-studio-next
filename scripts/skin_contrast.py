# -*- coding: utf-8 -*-
"""逐套皮肤的对比度体检（WCAG 2.1 AA）。

为什么要有这一条：八套皮肤各写一遍变量，就等于有八次「把说明字调暗一点」的机会。
调暗是最容易过头的——深底上 12px 的灰字掉到 3.8:1，人眼在 27 寸屏还能读，13 寸本子上就是
「看不清写的是什么」。这件事必须从审美变成可量。

判据（沿用 scripts/contrast.py 的同一套公式，不另立一套）：
  正文/正文弱化（fg/dim、text/text2）对小字要 4.5:1
  说明性小字（dim 对 card2）目标 6.0:1，达不到只记「提示」不算失败
  强调色上的字（accent 对 on-accent）要 4.5:1

产出：docs/P163/contrast.json + 终端一行摘要。失败项要真的改色，不是记一笔就算。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import contrast as C  # noqa: E402

CSS = ROOT / "webapp" / "static" / "skin.css"

# 支路页的变量名 + 主站页的变量名。两页共用一个文件，所以同一个皮肤有两组变量要一起检。
PAIRS = [
    ("fg", "bg", C.AA_SMALL, "正文"),
    ("fg", "card", C.AA_SMALL, "正文/卡片"),
    ("dim", "bg", C.AA_SMALL, "弱化字"),
    ("dim", "card", C.AA_SMALL, "弱化字/卡片"),
    ("dim", "card2", C.COMFORT_SMALL, "说明小字/卡片2"),
    ("accent", "bg", C.AA_LARGE, "强调色"),
    ("on-accent", "accent", C.AA_SMALL, "强调色上的字"),
    ("text", "surface", C.AA_SMALL, "主站正文"),
    ("text2", "surface", C.AA_SMALL, "主站弱化"),
    ("text2", "surface2", C.COMFORT_SMALL, "主站说明小字"),
    ("accent2", "surface", C.AA_LARGE, "主站强调"),
]

VAR = re.compile(r"--([a-z0-9-]+)\s*:\s*([^;]+);")


def parse_skins(text):
    """把每个 html[data-skin=xx]{...} 块抽出来，取其中的颜色变量。

    块尾的判定用「一个独占一行的 }」而不是第一个 }：变量值里有 rgb(...)、
    linear-gradient(...) 这类带括号的值，按第一个 } 切会把块切碎。
    """
    out = {}
    for m in re.finditer(r'html\[data-skin="([a-z]+)"\]\s*\{', text):
        name = m.group(1)
        start = m.end()
        end = text.find("\n}", start)
        block = text[start:end if end > 0 else len(text)]
        vals = {}
        for vm in VAR.finditer(block):
            k, v = vm.group(1), vm.group(2).strip()
            if v.startswith("#") and len(v) >= 4:
                vals[k] = v[:7] if len(v) >= 7 else v
        out[name] = vals
    return out


def audit():
    skins = parse_skins(CSS.read_text(encoding="utf-8"))
    rows, bad, warn = [], [], []
    for name, vals in skins.items():
        pairs = []
        for a, b, need, label in PAIRS:
            if a not in vals or b not in vals:
                continue
            fa, fb = C.parse_color(vals[a]), C.parse_color(vals[b])
            if not fa or not fb:
                continue
            r = C.ratio(fa, fb)
            item = {"pair": "%s on %s" % (a, b), "label": label, "ratio": round(r, 2),
                    "need": need, "ok": r >= need}
            pairs.append(item)
            if not item["ok"]:
                (bad if need <= C.AA_SMALL else warn).append(dict(item, skin=name))
        rows.append({"skin": name, "vars": len(vals), "pairs": pairs,
                     "min_ratio": min([p["ratio"] for p in pairs]) if pairs else None,
                     "fails": sum(1 for p in pairs if not p["ok"])})
    return {"skins": rows, "bad": bad, "warn": warn,
            "count": len(rows), "bad_n": len(bad), "warn_n": len(warn)}


def main():
    r = audit()
    out = ROOT / "docs" / "P163" / "contrast.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
    print("皮肤 %d 套，硬性不达标 %d 处，提示级 %d 处" % (r["count"], r["bad_n"], r["warn_n"]))
    for b in r["bad"]:
        print("  ✗ %-8s %-18s %.2f < %.1f" % (b["skin"], b["pair"], b["ratio"], b["need"]))
    for w in r["warn"][:6]:
        print("  · %-8s %-18s %.2f < %.1f（提示）" % (w["skin"], w["pair"], w["ratio"], w["need"]))
    return 0 if r["bad_n"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
