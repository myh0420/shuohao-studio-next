#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CLI 侧 ⑩ 漂移检测闭环（供 run-full-pipeline.sh / .ps1 调用）。

与 webapp 的 _S15_qc 共用 webapp/qc_loop.py 的判定逻辑，保证三端同一套规则：
  聚合 frames/E*/manifest.json → scan → fail 帧重出 → 只复检这些帧 → 合并结果
  → report → 按 qc_fail_action 决定退出码（block 且仍不过 → exit 2，调用方阻断 ⑨）。

注意：⑩ 已前移到 ⑧ 关键帧之后、⑨ 视频之前，因此这里不依赖
seedance-manifest.json（那是 ⑨ export 的产物）。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_WEBAPP = _ROOT / "webapp"
for _p in (str(_WEBAPP), str(Path(__file__).resolve().parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from qc_loop import (  # noqa: E402
    build_qc_manifest, parse_qc_results, plan_regen, write_recheck_manifest,
    merge_results, gate_decision, scan_argv, regen_argv,
)

QC_SCRIPT = _ROOT / "skills" / "character-qc" / "scripts" / "character-qc.mjs"
KF_SCRIPT = _ROOT / "skills" / "character-refs" / "scripts" / "agnes_keyframes.py"
NODE = os.environ.get("SHUOHAO_NODE") or "node"


def call(argv, timeout, label):
    print(f"  → {label}: {' '.join(str(a) for a in argv[:6])} …", flush=True)
    try:
        r = subprocess.run([str(a) for a in argv], timeout=timeout,
                           cwd=str(_ROOT), env=os.environ.copy())
        if r.returncode != 0:
            print(f"  ⚠ {label} 退出码 {r.returncode}（不中断，结果以已落盘文件为准）", flush=True)
        return r.returncode
    except subprocess.TimeoutExpired:
        print(f"  ⚠ {label} 超时 {timeout}s", flush=True)
        return 124


def main():
    ap = argparse.ArgumentParser(description="⑩ 漂移检测闭环（CLI）")
    ap.add_argument("--frames", required=True)
    ap.add_argument("--cast", required=True)
    ap.add_argument("--board", required=True)
    ap.add_argument("--scene-props", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--report", required=True)
    ap.add_argument("--concurrency", type=int, default=3)
    ap.add_argument("--per-check-timeout", type=int, default=60)
    ap.add_argument("--regen-rounds", type=int, default=1)
    ap.add_argument("--fail-action", default="report", choices=["report", "block"])
    ap.add_argument("--block-max-fails", type=int, default=0)
    ap.add_argument("--profile", default="")
    ap.add_argument("--keyframe-concurrency", type=int, default=4)
    args = ap.parse_args()

    frames = Path(args.frames).resolve()
    cast = Path(args.cast).resolve()
    board = Path(args.board).resolve()
    scene_props = Path(args.scene_props).resolve()
    out = Path(args.out).resolve()
    report = Path(args.report).resolve()
    cfg = {"qc_fail_action": args.fail_action, "qc_block_max_fails": args.block_max_fails}

    mapping, total = build_qc_manifest(frames)
    if not mapping:
        print("  ⚠ 缺 frames/E*/manifest.json，⑩ 跳过（请先跑 ⑧ 关键帧）", flush=True)
        return 0
    if not cast.exists() or not any(cast.glob("*/default/ten-view.v*.png")):
        print("  ⚠ 缺十视图身份圣经卡，⑩ 跳过（请先跑 ③ 圣经卡）", flush=True)
        return 0

    manifest = frames / "qc-manifest.json"
    manifest.write_text(json.dumps(mapping, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"  ⑩ 受检 {total} 组（帧×角色），后端 {os.environ.get('CQ_API_MODEL', 'default')}", flush=True)

    base_scan = scan_argv(NODE, QC_SCRIPT, frames, manifest, out, args.concurrency)
    base_scan += ["--char-refs", str(cast)]
    call(base_scan, max(900, total * args.per_check_timeout // max(1, args.concurrency) + 300),
         "⑩ 全量比对")

    by_frame, fails, warns = parse_qc_results(out)
    regen_total = 0
    for rnd in range(1, max(0, min(3, args.regen_rounds)) + 1):
        if not fails:
            break
        plan = plan_regen(fails, frames)
        if not plan:
            break
        if not KF_SCRIPT.exists():
            print("  ⚠ agnes_keyframes.py 不存在，跳过自动重出", flush=True)
            break
        for ep, specs in plan.items():
            argv = regen_argv(sys.executable, KF_SCRIPT, board, cast, scene_props,
                              frames, ep, specs, profile=args.profile,
                              concurrency=args.keyframe_concurrency)
            call(argv, 1800, f"⑩ 重出 第{rnd}轮 E{ep:02d}")
            regen_total += len(specs)
        rm = frames / f"qc-recheck-manifest-r{rnd}.json"
        write_recheck_manifest(mapping, fails, rm)
        ro = out.with_name(f"qc-recheck-r{rnd}.json")
        re_argv = scan_argv(NODE, QC_SCRIPT, frames, rm, ro, args.concurrency)
        re_argv += ["--char-refs", str(cast)]
        call(re_argv, max(300, len(fails) * args.per_check_timeout // max(1, args.concurrency) + 180),
             f"⑩ 复检 第{rnd}轮")
        merge_results(out, ro)
        by_frame, fails, warns = parse_qc_results(out)
        print(f"  第{rnd}轮：重出 {sum(len(s) for s in plan.values())} 帧，剩余未通过 {len(fails)} 帧", flush=True)

    decision = gate_decision(by_frame, cfg)
    call([NODE, str(QC_SCRIPT), "report", str(out), "--out", str(report)], 120, "⑩ QC 报告")
    print(f"  ✓ {decision['summary']}；自动重出 {regen_total} 帧；告警 {len(warns)} 帧 → {out}", flush=True)
    if decision["block"]:
        print("  ✖ qc_fail_action=block：仍存在未通过帧，调用方应阻断 ⑨视频 / ⑪合集", flush=True)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
