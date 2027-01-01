#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P17 单测：拆片侧的「参数记录」+「和上一次跑比」。

守三件事：
* 拆片的 req（参考片/灵敏度/接触表）要能从快照出到视图；
* 比的是"上一条"，不是"最新那条"；
* 切点数要用真实总数，不能被快照里只留前 40 个的列表带偏（少报）。
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "webapp"))

from lanes import reverse as rv     # noqa: E402
from lanes import snapshot as sn    # noqa: E402

OK = 0
FAIL = []


def check(name, cond, detail=""):
    global OK
    if cond:
        OK += 1
        print("  ok   " + name)
    else:
        FAIL.append(name)
        print("  FAIL " + name + ("　" + str(detail) if detail else ""))


def snap_doc(jid, at, shots, total, cuts, avg, cut_count=None, req=None):
    d = {
        "_snapshot": {"jid": jid, "lane": "reverse", "started_at": at, "at": at},
        "media": {"total_sec": total, "w": 1080, "h": 1920, "fps": 30},
        "shot_stats": {"count": shots, "avg": avg, "p10": 2.5, "p90": 4.0},
        "cuts": [{"t": i * 1.0, "src": "scene"} for i in range(min(cuts, 40))],
        "pace": {"shots": shots, "total_sec": total, "avg_shot_sec": avg,
                 "advice": {"min_shot": 2.5, "max_shot": 6.0}},
        "marks": {"r1": "ok", "r2": "ok"},
        "notes": {"r1": "", "r2": ""},
        "req": req or {},
    }
    if cut_count is not None:
        d["cut_count"] = cut_count      # 和真实快照同层（_probe_part 直接并进根）
    return d


def write(out, jid, d):
    p = sn.snap_path(out, jid)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")


tmp = Path(tempfile.mkdtemp(prefix="p17rev-"))

print("\n── brief_reverse / brief_reverse_snap 说法一致 ──")
probe = {"media": {"total_sec": 36.09}, "shot_stats": {"count": 11},
         "cuts": [{"t": 1.0}, {"t": 2.0}, {"t": 3.0}]}
pace = {"shots": 11, "total_sec": 36.09, "avg_shot_sec": 3.28}
a = rv.brief_reverse(probe, pace)
check("镜头取 shot_stats.count", a["shots"] == 11, a)
check("时长取 media.total_sec", abs(a["total_sec"] - 36.09) < 1e-6, a)
check("切点取列表长度", a["cuts"] == 3, a)
check("平均镜长取 pace", abs(a["avg_shot_sec"] - 3.28) < 1e-6, a)

doc = {"media": {"total_sec": 36.09}, "shot_stats": {"count": 11},
       "cuts": [{"t": 1.0}, {"t": 2.0}, {"t": 3.0}], "pace": {"avg_shot_sec": 3.28}}
check("快照版和视图版得出同一组数", rv.brief_reverse_snap(doc) == a,
      (rv.brief_reverse_snap(doc), a))

print("\n── 切点数：列表被截到 40 个，也必须报真实总数 ──")
long_doc = {"media": {"total_sec": 180.02}, "shot_stats": {"count": 52},
            "cuts": [{"t": i} for i in range(40)], "cut_count": 51,
            "pace": {"avg_shot_sec": 3.46}}
n = rv.brief_reverse_snap(long_doc)
check("cut_count=51 时切点报 51（不是 40）", n["cuts"] == 51, n)
check("没有 cut_count 的老快照退回列表长度", rv.brief_reverse_snap(
    {k: v for k, v in long_doc.items() if k != "cut_count"})["cuts"] == 40, n)

print("\n── load_run_view：req 出来、diff 比的是上一条 ──")
out = tmp / "r1"
write(out, "a1", snap_doc("a1", "2026-12-21 10:00:00", 52, 180.02, 51, 3.46, cut_count=51,
                          req={"reverse_scene": "0.30", "reverse_sheet": "8",
                               "reverse_src": r"E:\film\E01_long180.mp4"}))
write(out, "a2", snap_doc("a2", "2026-12-21 10:30:00", 11, 36.09, 10, 3.28, cut_count=10,
                          req={"reverse_scene": "0.30", "reverse_sheet": "4",
                               "reverse_src": r"E:\film\E01_36s.mp4"}))
write(out, "a3", snap_doc("a3", "2026-12-21 11:00:00", 11, 36.09, 10, 3.28, cut_count=10,
                          req={"reverse_scene": "0.45"}))

v2 = rv.load_run_view(out, "a2")
check("view 里有 req", (v2.get("req") or {}).get("reverse_sheet") == "4", v2.get("req"))
check("prev 是 a1（上一条）", (v2.get("diff") or {}).get("prev_jid") == "a1", v2.get("diff"))
d = {it["key"]: it for it in (v2.get("diff") or {}).get("items") or []}
check("四项都在", set(d) == {"shots", "total_sec", "cuts", "avg_shot_sec"}, set(d))
check("镜头 52→11 = -41", d["shots"]["delta_text"] == "-41", d["shots"])
check("时长 -143.93s", d["total_sec"]["delta_text"] == "-143.93", d["total_sec"])
check("切点 51→10 = -41", d["cuts"]["delta_text"] == "-41", d["cuts"])
check("全在减 → 方向 down", all(it["dir"] in ("down", "flat") for it in d.values()), d)
check("same=False", (v2.get("diff") or {}).get("same") is False, v2.get("diff"))

v3 = rv.load_run_view(out, "a3")
check("看 a3 → 上一条是 a2 不是 a1", (v3.get("diff") or {}).get("prev_jid") == "a2", v3.get("diff"))
check("四项数一样 → same=True", (v3.get("diff") or {}).get("same") is True, v3.get("diff"))

v1 = rv.load_run_view(out, "a1")
check("看最早那条 → 没有 diff", (v1.get("diff") or {}) == {}, v1.get("diff"))

print("\n── 没有快照的目录：不硬造 ──")
empty = tmp / "empty"
empty.mkdir()
ve = rv.load_run_view(empty, "zzz")
check("snapshot=False", ve.get("snapshot") is False, ve.get("snapshot"))
check("req 是空字典", ve.get("req") == {}, ve.get("req"))
check("diff 是空字典", ve.get("diff") == {}, ve.get("diff"))

print()
if FAIL:
    print("REVERSE REQ/DIFF UNIT: %d 项失败 / %d 项通过" % (len(FAIL), OK + len(FAIL)))
    for f in FAIL:
        print("  - " + f)
    sys.exit(1)
print("REVERSE REQ/DIFF UNIT: ALL PASS（%d 项通过，0 项失败）" % OK)
