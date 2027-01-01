#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""reverse 支路端到端冒烟（真跑 ffmpeg/ffprobe + Pillow，约 60s）。

覆盖：
  1. 全链跑通：R1 → R2 → 交付自检，产出 probe.json / pace_baseline.json / probe/contact_sheet.jpg；
  2. 数值合理：镜数 ≥2、镜长区间自洽、advice 四参数落在夹取区间、语速来自字幕；
  3. 续跑：resume=True 时 R1/R2 都 skip，且明显更快；
  4. 取消：job 标记 _cancel 后 Step 边界即中断，不留半成品；
  5. 坏输入：路径不存在 → R1 fail，交付自检降为 warn（不谎报通过）。

直接跑：  python tests/smoke_reverse_lane.py [参考片路径]
默认用 16:9 演示成片（37s / 8 镜），它是 talk 支路的产物，正好当"自己拆自己"的闭环样本。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "scripts"))

DEFAULT_SRC = ROOT / "output" / "run-1797739046-aad1668f" / "final" / "E01.mp4"

FAILS = []


def check(name, cond, detail=""):
    print(("  ok   " if cond else "  FAIL ") + name + ((" " + detail) if detail else ""))
    if not cond:
        FAILS.append(name + " " + detail)


def run_once(src, out_dir, resume=False, job_id=None, sheet=8, scene=0.30):
    import server
    cfg = {
        "reverse_src": str(src),
        "reverse_scene": scene,
        "reverse_sheet": sheet,
        "reverse_sheet_on": sheet > 0,
    }
    return server.run_lane("reverse", str(src), str(out_dir), cfg, None,
                           resume=resume, job_id=job_id)


def show(steps):
    for s in steps:
        print("      %-14s %-8s %s" % (s.get("name", ""), s.get("status", ""),
                                       (s.get("stdout") or s.get("stderr") or "")[:72]))


def main():
    import server  # noqa: F401  确认服务端依赖链没被改坏

    src = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else DEFAULT_SRC
    if not src.exists():
        print("找不到参考片：%s" % src, file=sys.stderr)
        return 2

    stamp = time.strftime("%Y%m%d-%H%M%S")
    out_dir = ROOT / "output" / "_tests" / ("reverse-smoke-" + stamp)

    print("[1] 全链跑通 →", out_dir)
    print("    参考片：%s" % src)
    t0 = time.time()
    res = run_once(src, out_dir)
    cost = time.time() - t0
    steps = res.get("steps") or []
    show(steps)

    check("无致命错误", not res.get("errors"), str(res.get("errors")))
    by_name = {s.get("name"): s.get("status") for s in steps}
    check("三步齐全", all(n in by_name for n in ("R1 抽样分析", "R2 节奏画像", "交付自检(拆片)")),
          str(list(by_name)))
    check("全部 ok/skip（无 fail/warn）",
          all(s.get("status") in ("ok", "skip") for s in steps),
          str([(s.get("name"), s.get("status")) for s in steps
               if s.get("status") not in ("ok", "skip")]))
    check("无 warnings", not res.get("warnings"), str(res.get("warnings")))

    for f in ("probe.json", "pace_baseline.json", "probe/contact_sheet.jpg", ".lane"):
        p = out_dir / f
        check("产物存在 %s" % f, p.exists() and p.stat().st_size > 0,
              "%s B" % (p.stat().st_size if p.exists() else 0))

    probe = json.loads((out_dir / "probe.json").read_text(encoding="utf-8"))
    base = json.loads((out_dir / "pace_baseline.json").read_text(encoding="utf-8"))
    st = probe.get("shot_stats") or {}
    ad = base.get("advice") or {}
    print("    画像：%d 镜 均 %.2fs（p10 %.2f / p90 %.2f）静音 %.0f%% 语速 %s 耗时 %.1fs"
          % (st.get("count") or 0, st.get("avg") or 0, st.get("p10") or 0, st.get("p90") or 0,
             ((probe.get("silence") or {}).get("ratio") or 0) * 100,
             ("%.2f 字/秒" % (probe.get("speech") or {}).get("cps"))
             if (probe.get("speech") or {}).get("cps") else "—",
             cost))

    check("识别到 ≥2 镜", (st.get("count") or 0) >= 2, str(st.get("count")))
    check("镜长 min<=avg<=max",
          (st.get("min") or 0) <= (st.get("avg") or 0) <= (st.get("max") or 0), str(st))
    check("p10<=p50<=p90", (st.get("p10") or 0) <= (st.get("p50") or 0) <= (st.get("p90") or 0), str(st))
    check("镜数与镜表长度一致", len(probe.get("shots") or []) == (st.get("count") or 0),
          "%d vs %s" % (len(probe.get("shots") or []), st.get("count")))
    check("双信号都跑了（cut_sources 有 scene/diff）",
          set(probe.get("cut_sources") or {}) >= {"scene", "diff"}, str(probe.get("cut_sources")))
    check("切开点合并数 = 镜数 - 1",
          (probe.get("cut_sources") or {}).get("merged") == (st.get("count") or 0) - 1,
          "%s vs %s" % ((probe.get("cut_sources") or {}).get("merged"), (st.get("count") or 0) - 1))
    check("有字幕 → 语速不为空", (probe.get("speech") or {}).get("cps"),
          str(probe.get("speech")))
    check("advice 四参数齐全",
          all(k in ad for k in ("min_shot", "max_shot", "talk_rate", "lufs_target")), str(list(ad)))
    check("min_shot 落在 3–6", 3.0 <= float(ad.get("min_shot") or 0) <= 6.0, str(ad.get("min_shot")))
    check("max_shot 落在 8–14", 8.0 <= float(ad.get("max_shot") or 0) <= 14.0, str(ad.get("max_shot")))
    check("max - min >= 2", float(ad.get("max_shot") or 0) - float(ad.get("min_shot") or 0) >= 2.0,
          "%.2f" % (float(ad.get("max_shot") or 0) - float(ad.get("min_shot") or 0)))
    check("talk_rate 是 ±N% 字符串", str(ad.get("talk_rate", "")).endswith("%"), str(ad.get("talk_rate")))
    check("LUFS 目标在 −20…−11", -20.0 <= float(ad.get("lufs_target") or 0) <= -11.0,
          str(ad.get("lufs_target")))
    check("基线片长与 media 一致",
          abs(float(base.get("total_sec") or 0) - float((probe.get("media") or {}).get("total_sec") or 0)) < 0.01,
          "%s vs %s" % (base.get("total_sec"), (probe.get("media") or {}).get("total_sec")))

    print("[2] 续跑：resume=True 时 R1/R2 都应 skip")
    t1 = time.time()
    res2 = run_once(src, out_dir, resume=True)
    cost2 = time.time() - t1
    steps2 = res2.get("steps") or []
    show(steps2)
    by2 = {s.get("name"): s.get("status") for s in steps2}
    check("R1 skip", by2.get("R1 抽样分析") == "skip", str(by2))
    check("R2 skip", by2.get("R2 节奏画像") == "skip", str(by2))
    check("交付自检仍 ok", by2.get("交付自检(拆片)") == "ok", str(by2))
    check("续跑快（< 首跑四分之一）", cost2 < max(2.0, cost / 4), "%.2fs vs %.2fs" % (cost2, cost))

    print("[3] 取消：任务标记 _cancel 后 Step 边界即中断")
    import job_runtime as jr
    jobs_dir = ROOT / "webapp" / ".jobs"
    jobs_dir.mkdir(parents=True, exist_ok=True)
    jid = "reverse-cancel-%s" % stamp
    with jr.jobs_lock:
        jr.jobs[jid] = {"id": jid, "_cancel": True, "status": "running"}
    out_dir2 = ROOT / "output" / "_tests" / ("reverse-cancel-" + stamp)
    res3 = run_once(src, out_dir2, job_id=jid)
    steps3 = res3.get("steps") or []
    show(steps3)
    check("取消后无 ok 步骤",
          not any(s.get("status") in ("ok", "running") for s in steps3),
          str([(s.get("name"), s.get("status")) for s in steps3]))
    check("取消后交付自检为 skip（不判完整度）",
          any(s.get("name") == "交付自检(拆片)" and s.get("status") == "skip" for s in steps3),
          str([(s.get("name"), s.get("status")) for s in steps3]))
    check("取消后没写 pace_baseline.json", not (out_dir2 / "pace_baseline.json").exists())
    with jr.jobs_lock:
        jr.jobs.pop(jid, None)
    for p in jobs_dir.glob("_*%s*" % jid):
        try:
            p.unlink()
        except Exception:
            pass

    print("[4] 坏输入：参考片不存在 → R1 fail + 交付自检 warn")
    out_dir3 = ROOT / "output" / "_tests" / ("reverse-bad-" + stamp)
    res4 = run_once(ROOT / "output" / "_tests" / "no-such-file.mp4", out_dir3)
    steps4 = res4.get("steps") or []
    show(steps4)
    by4 = {s.get("name"): s.get("status") for s in steps4}
    check("R1 fail", by4.get("R1 抽样分析") == "fail", str(by4))
    check("R2 也 fail（缺 probe.json）", by4.get("R2 节奏画像") == "fail", str(by4))
    check("交付自检 warn（不谎报通过）", by4.get("交付自检(拆片)") == "warn", str(by4))
    check("有错误信息", bool(res4.get("errors")), str(res4.get("errors")))

    print()
    if FAILS:
        print("FAILED %d 项：" % len(FAILS))
        for f in FAILS:
            print("  - " + f)
        return 1
    print("REVERSE SMOKE: ALL PASS")
    print("样例目录：%s" % out_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
