#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P15 单测：快照对比（brief / prev_run / diff）。

只测"算得对不对、说得准不准"：
* 第一次跑不该冒出对比块；
* 上一次是"上一条"，不是"最新一条"；
* 一样的数要报"没变"，不能靠 delta 恰好是 0 蒙过去；
* 成片按 MB 比（B 和 MB 混着报会看不出量级）。
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "webapp"))

from lanes import snapshot as sn  # noqa: E402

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


def doc(jid, at, sentences, chars, shots, total, mp4=None, note=""):
    return {
        "_snapshot": {"jid": jid, "lane": "talk", "started_at": at, "at": at},
        "narration": {"count": sentences, "chars": chars},
        "run": {"shots": shots, "total_sec": total, "note": note},
        "final": {"mp4_bytes": mp4} if mp4 else {},
        "shots": [{"id": "s%d" % i} for i in range(shots)],
        "sentences": [{"i": i} for i in range(sentences)],
    }


def write(out, jid, d):
    p = sn.snap_path(out, jid)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")


tmp = Path(tempfile.mkdtemp(prefix="p15diff-"))

print("\n── brief：一份快照 → 几个数 ──")
b = sn.brief(doc("a", "2026-12-21 10:00:00", 4, 57, 3, 15.06, 1697861, "录音棚里"))
check("句数取 narration.count", b["sentences"] == 4, b)
check("图板取 run.shots", b["shots"] == 3, b)
check("时长取 run.total_sec", abs(b["total_sec"] - 15.06) < 1e-6, b)
check("成片是字节数", b["mp4_bytes"] == 1697861, b)
check("note 带出来当摘要", b["note"] == "录音棚里", b)
check("at 取开始时间", b["at"] == "2026-12-21 10:00:00", b)
check("空快照不炸", sn.brief({})["sentences"] == 0, sn.brief({}))

print("\n── prev_run：要的是上一条，不是最新一条 ──")
out = tmp / "r1"
write(out, "a1", doc("a1", "2026-12-21 10:00:00", 4, 57, 3, 15.06, 1697861))
write(out, "a2", doc("a2", "2026-12-21 10:20:00", 5, 75, 5, 19.15, 2374354))
write(out, "a3", doc("a3", "2026-12-21 10:40:00", 6, 90, 6, 22.0, 2500000))
check("看 a2 → 上一条是 a1", (sn.prev_run(out, "a2") or {}).get("id") == "a1", sn.prev_run(out, "a2"))
check("看 a3 → 上一条是 a2", (sn.prev_run(out, "a3") or {}).get("id") == "a2", sn.prev_run(out, "a3"))
check("看最早那条 → 没有上一条", sn.prev_run(out, "a1") is None, sn.prev_run(out, "a1"))
check("看不在目录里的 jid → 没有上一条", sn.prev_run(out, "zzz") is None, sn.prev_run(out, "zzz"))

print("\n── diff：四行数、方向、单位 ──")
d = sn.diff(sn.read_snap(out, "a1"), {"sentences": 5, "shots": 5, "total_sec": 19.15,
                                     "mp4_bytes": 2374354})
it = {x["key"]: x for x in d["items"]}
check("四行都在", set(it) == {"sentences", "shots", "total_sec", "mp4_bytes"}, set(it))
check("句数 4→5 = +1", it["sentences"]["a"] == 4 and it["sentences"]["b"] == 5
      and it["sentences"]["delta_text"] == "+1", it["sentences"])
check("图板 3→5 = +2", it["shots"]["delta_text"] == "+2", it["shots"])
check("时长差 4.09 且带符号两位", it["total_sec"]["delta_text"] == "+4.09", it["total_sec"])
check("成片按 MB 比，不是字节", it["mp4_bytes"]["unit"] == "MB"
      and abs(it["mp4_bytes"]["delta"] - 0.65) < 0.01, it["mp4_bytes"])
check("全是增 → 方向都是 up", all(x["dir"] == "up" for x in d["items"]), d["items"])
check("same=False", d["same"] is False, d["same"])
check("prev 里带 jid/at/note", d["prev"]["jid"] == "a1" and d["prev"]["at"], d["prev"])

print("\n── diff：一样的数要说「没变」 ──")
same = sn.diff(sn.read_snap(out, "a1"), {"sentences": 4, "shots": 3, "total_sec": 15.06,
                                         "mp4_bytes": 1697861})
check("same=True", same["same"] is True, same)
check("四项都 flat", [x["dir"] for x in same["items"]] == ["flat"] * 4, same["items"])
check("flat 的 delta_text 是 +0", same["items"][0]["delta_text"] == "+0", same["items"][0])

print("\n── diff：上一条是空的（写一半的快照）──")
half = sn.diff({}, {"sentences": 3, "shots": 2, "total_sec": 9.5, "mp4_bytes": 0})
h = {x["key"]: x for x in half["items"]}
check("上一份全空 → 只报这次有的项", set(h) == {"sentences", "shots", "total_sec"}, set(h))
check("上一份 0 → 0→3 报 +3", h["sentences"]["delta_text"] == "+3", h["sentences"])
check("成片两边都 0 → 不出现", "mp4_bytes" not in h, h)
check("没有 prev 信息时不硬编 prev", half["prev"]["jid"] == "", half["prev"])

print("\n── 少算不错算：句数为 0 的取消跑 ──")
cancel = sn.diff(sn.read_snap(out, "a1"), {"sentences": 0, "shots": 0, "total_sec": 0, "mp4_bytes": 0})
c = {x["key"]: x for x in cancel["items"]}
check("句数 4→0 = -4", c["sentences"]["delta_text"] == "-4", c["sentences"])
check("方向 down", c["sentences"]["dir"] == "down", c["sentences"])
check("不算 same", cancel["same"] is False, cancel["same"])

print()
if FAIL:
    print("SNAPSHOT DIFF UNIT: %d 项失败 / %d 项通过" % (len(FAIL), OK + len(FAIL)))
    for f in FAIL:
        print("  - " + f)
    sys.exit(1)
print("SNAPSHOT DIFF UNIT: ALL PASS（%d 项通过，0 项失败）" % OK)
