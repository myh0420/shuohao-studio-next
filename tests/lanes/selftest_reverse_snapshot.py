#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P13 单测：运行快照（A）。

测 webapp/lanes/reverse.py 里三个新函数：
  _snap_merge       把一次运行量到的数写进 <产出目录>/.snapshots/<jid>.json（r1/r2 两段合并）
  load_run_view     详情页数据源：优先本条 job 的快照，没有才退回目录里的当前文件
  _probe_part / _pace_part  快照里到底存了哪些字段

为什么要有它：续跑是"同一个目录接着写"，详情页原来直接读盘，
于是打开一条老任务会看到**后来那次**的数（P12 §8.2）。

直接跑：  python tests/lanes/selftest_reverse_snapshot.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "scripts"))

from lanes import reverse as rv  # noqa: E402

FAILS = []
CHECKS = [0]


def check(name, cond, detail=""):
    CHECKS[0] += 1
    if cond:
        print("  ok   %s" % name)
    else:
        FAILS.append("%s %s" % (name, detail))
        print("  FAIL %s %s" % (name, detail))


class Ctx:
    def __init__(self, out, jid="jid-a", resume=False, started="2026-12-21 10:00:00"):
        self.output_path = Path(out)
        self.job_id = jid
        self.resume = resume
        self.steps = [{"name": "R1 抽样分析", "status": "ok", "started_at": started}]


def _probe(shots=7, total=36.94):
    return {
        "src": "E:/x/film.mp4", "src_bytes": 123,
        "probed_at": "2026-12-21 10:00:00",
        "media": {"w": 1080, "h": 1920, "total_sec": total, "fps": 30, "has_audio": True},
        "cuts": [{"t": 3.0 * i, "src": "diff"} for i in range(shots - 1)],
        "cut_sources": {"scene": 0, "diff": shots - 1, "merged": shots - 1},
        "shots": [{"i": i + 1} for i in range(shots)],
        "shot_stats": {"count": shots, "avg": 5.28, "min": 3.95, "max": 6.8,
                       "p10": 3.95, "p50": 5.0, "p90": 6.8},
        "cut_rate_per_10s": [1, 2, 2, 1],
        "silence": {"ratio": 0.28}, "loudness": {"lufs": -14.4, "tp": -1.3},
        "speech": {"cps": None}, "subtitle": {"cues": 0}, "sheet": "",
    }


def _pace(shots=7, total=36.94, mn=3.95, mx=8.0):
    return {"built_at": "2026-12-21 10:00:01", "src": "E:/x/film.mp4",
            "total_sec": total, "shots": shots, "avg_shot_sec": 5.28,
            "shot_len_p10": mn, "shot_len_p90": mx,
            "advice": {"min_shot": mn, "max_shot": mx, "lufs_target": -14.4,
                       "talk_rate": "+0%", "hook_cuts_3s": 0}}


def main():
    tmp = Path(tempfile.mkdtemp(prefix="p13-snap-"))
    out = tmp / "r1"
    out.mkdir()

    print("\n── 快照内容：只存详情要展示的那几项 ──")
    pp = rv._probe_part(_probe(), note="重算", mark="ok")
    check("probe 段含 shot_stats / media", bool(pp.get("shot_stats")) and bool(pp.get("media")))
    check("probe 段只留前 40 个切点", len(rv._probe_part(_probe(shots=60)).get("cuts") or []) <= 40)
    check("probe 段带 marks.r1", (pp.get("marks") or {}).get("r1") == "ok", str(pp.get("marks")))
    check("probe 段带 notes.r1", (pp.get("notes") or {}).get("r1") == "重算")
    pc = rv._pace_part(_pace(), note="沿用", mark="skip")
    check("pace 段有 advice", bool((pc.get("pace") or {}).get("advice")))
    check("pace 段带 marks.r3=skip（P25 三步口径）", (pc.get("marks") or {}).get("r3") == "skip")

    print("\n── _snap_merge：r1 与 r2 两段合进同一个文件 ──")
    ctx = Ctx(out)
    rv._snap_merge(ctx, rv._probe_part(_probe(), note="重算", mark="ok"))
    p = out / ".snapshots" / "jid-a.json"
    check("快照文件落在 .snapshots/<jid>.json", p.is_file(), str(p))
    rv._snap_merge(ctx, rv._pace_part(_pace(), note="", mark="ok"))
    doc = json.loads(p.read_text(encoding="utf-8"))
    check("两段都在（probe 没被 pace 覆盖）",
          bool(doc.get("shot_stats")) and bool((doc.get("pace") or {}).get("advice")))
    check("元信息记了 jid", (doc.get("_snapshot") or {}).get("jid") == "jid-a")
    check("元信息记了开始时间", (doc.get("_snapshot") or {}).get("started_at") == "2026-12-21 10:00:00",
          str(doc.get("_snapshot")))
    ctx.resume = True
    rv._snap_merge(ctx, {"marks": {"r1": "skip"}})
    doc = json.loads(p.read_text(encoding="utf-8"))
    check("续跑时 resume 标记为 true", (doc.get("_snapshot") or {}).get("resume") is True)
    check("二次合并只改 marks，不删旧字段",
          (doc.get("marks") or {}).get("r1") == "skip" and bool(doc.get("shot_stats")))

    print("\n── load_run_view：优先快照，退回当前文件 ──")
    # 目录里现在的文件是"后来那次"（52 镜 / 180s）
    (out / "probe.json").write_text(json.dumps(_probe(shots=52, total=180.02)), encoding="utf-8")
    (out / "pace_baseline.json").write_text(json.dumps(_pace(shots=52, total=180.0,
                                                             mn=3.0, mx=8.0)), encoding="utf-8")
    view = rv.load_run_view(out, "jid-a")
    check("有快照 → snapshot=True", view["snapshot"] is True)
    check("有快照 → 用的是快照里的镜数（7，不是盘上的 52）",
          (view["probe"].get("shot_stats") or {}).get("count") == 7,
          str((view["probe"].get("shot_stats") or {}).get("count")))
    check("有快照 → 镜头区间取快照的 min_shot 3.95",
          (view["pace"].get("advice") or {}).get("min_shot") == 3.95)
    check("runs 里标记 current", any(r["current"] and r["id"] == "jid-a" for r in view["runs"]))

    # 另一个 jid：没有快照 → 退回盘上文件
    view2 = rv.load_run_view(out, "jid-new")
    check("没有快照 → snapshot=False", view2["snapshot"] is False)
    check("没有快照 → 用盘上的 52 镜",
          (view2["probe"].get("shot_stats") or {}).get("count") == 52)
    check("没有快照 → runs 里没有 current",
          not any(r["current"] for r in view2["runs"]))

    # 坏快照：读不出来就当没有，别让详情整页崩
    (out / ".snapshots" / "jid-b.json").write_text("{broken", encoding="utf-8")
    view3 = rv.load_run_view(out, "jid-b")
    check("快照是坏 JSON → 退回盘上文件", view3["snapshot"] is False
          and (view3["probe"].get("shot_stats") or {}).get("count") == 52)

    print("\n── 运行历史：多次运行排序 / 续跑标记 ──")
    ctx2 = Ctx(out, jid="jid-0", resume=False, started="2026-12-20 09:00:00")
    rv._snap_merge(ctx2, rv._probe_part(_probe(shots=9, total=40.0)))
    view4 = rv.load_run_view(out, "jid-a")
    ids = [r["id"] for r in view4["runs"]]
    check("三次运行都出现在历史里", len(view4["runs"]) == 3, str(ids))
    check("按开始时间升序（最早的在最前）", ids[0] == "jid-0", str(ids))
    check("续跑标记正确", [r["resume"] for r in view4["runs"] if r["id"] == "jid-a"] == [True],
          str(view4["runs"]))
    check("历史里带镜数", all(r.get("shots") is not None for r in view4["runs"]))

    view5 = rv.load_run_view(tmp / "nope", "jid-x")
    check("目录都不存在也不炸（返回空视图）",
          view5["snapshot"] is False and view5["runs"] == [] and view5["probe"] == {})

    print("")
    if FAILS:
        print("REVERSE SNAPSHOT UNIT: %d 项失败" % len(FAILS))
        for f in FAILS:
            print("   - " + f)
        return 1
    print("REVERSE SNAPSHOT UNIT: ALL PASS（%d 项通过，0 项失败）" % CHECKS[0])
    return 0


if __name__ == "__main__":
    sys.exit(main())
