#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""qc_layers_cli.py —— 四层验收 / L3 成对计划 / 抽卡预算的命令行入口。

  python scripts/qc_layers_cli.py score <qc-results.json> --frames <frames目录> \
      [--manifest qc-manifest.json] [--l3 qc-l3-pairs.json] [--board board.json] \
      [--out qc-layers.json] [--pairs-out qc-l3-pairs.plan.json]
  python scripts/qc_layers_cli.py pairs <frames目录> --out <pairs.json>
  python scripts/qc_layers_cli.py budget <board.json>
  python scripts/qc_layers_cli.py diagnose <attempts.json> [--board board.json]
  python scripts/qc_layers_cli.py selftest

只读输入、只写显式指定的输出；不碰旧 run 的任何既有文件。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT / "webapp") not in sys.path:
    sys.path.insert(0, str(_ROOT / "webapp"))

from qc_layers import (  # noqa: E402
    _selftest, adjacent_pairs, budget_report, diagnose, layer_decision, score_file,
)


def _load(p, default=None):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return default if default is not None else []


def main(argv=None):
    ap = argparse.ArgumentParser(prog="qc_layers_cli.py")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("score", help="把 qc-results.json 变成 qc-layers.json")
    s.add_argument("qc_results")
    s.add_argument("--frames", default="")
    s.add_argument("--manifest", default="")
    s.add_argument("--l3", default="", help="pair-scan 产出的 L3 观测 json")
    s.add_argument("--board-meta", default="")
    s.add_argument("--board", default="")
    s.add_argument("--out", default="qc-layers.json")
    s.add_argument("--pairs-out", default="")

    p = sub.add_parser("pairs", help="只生成相邻帧成对计划")
    p.add_argument("frames_dir")
    p.add_argument("--out", default="qc-l3-pairs.json")

    b = sub.add_parser("budget", help="按 board.json 统计抽卡预算")
    b.add_argument("board")

    d = sub.add_parser("diagnose", help="抽卡诊断信号")
    d.add_argument("attempts")
    d.add_argument("--board", default="")

    sub.add_parser("selftest")
    a = ap.parse_args(argv)

    if a.cmd == "selftest":
        _selftest()
        return 0
    if a.cmd == "score":
        summary = score_file(a.qc_results, a.frames or None, a.out,
                             pairs_out=a.pairs_out or None, l3_path=a.l3 or None,
                             manifest=a.manifest or None, board_meta=a.board_meta or None,
                             board=a.board or None)
        print(summary["text"])
        print("→ " + a.out)
        if a.pairs_out:
            print("→ " + a.pairs_out)
        return 0
    if a.cmd == "pairs":
        root = Path(a.frames_dir)
        names = [x.name for x in sorted(root.glob("E*/*.png"))]
        pairs = adjacent_pairs(names)
        Path(a.out).write_text(json.dumps(pairs, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"相邻帧成对计划 {len(pairs)} 组 → {a.out}")
        return 0
    if a.cmd == "budget":
        rep = budget_report(_load(a.board, {}))
        if not rep:
            print("board.json 里没有 episodes", file=sys.stderr)
            return 1
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0
    if a.cmd == "diagnose":
        sig = diagnose(_load(a.attempts, []), _load(a.board, {}) if a.board else None)
        if not sig:
            print("✓ 未发现诊断信号")
        for x in sig:
            print(f"⚠ [{x['code']}] {x['frame']}：{x['detail']}")
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
