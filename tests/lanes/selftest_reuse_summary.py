# -*- coding: utf-8 -*-
#!/usr/bin/env python3
"""P20 单测：① 快照实现收口（A）② 详情页「本次沿用了哪几步」（B）。

A：P13–P19 期间 reverse.py 自己抄了一份快照读写（`_snap_path` / `_json_or_empty` /
   `_snap_merge` / 历史循环），和 snapshot.py 的两份各自演化。P20 收口成一份，
   reverse.py 只留"拆片记哪些参数""历史行要补哪几个数"。这里钉住：
   - 路径与 snapshot.snap_path 完全一致（不然老快照读不到）
   - 坏 JSON 仍然读到空
   - 历史行仍然带 shots/min_shot/max_shot（拆片详情要用），current 标记正确

B：`_reuse_summary(marks, notes, lane)` 把散在各行的 skip 收成一句话。
   钉子：顺序按步骤顺序、只认 skip、total 分 6/2、空时给"全部重算"。

直接跑：python tests/lanes/selftest_reuse_summary.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "scripts"))

from _src import src_path    # noqa: E402  (P191 拆包后读碎片拼接)；P191 拆包后读碎片拼接
from lanes import snapshot as sn          # noqa: E402
from lanes import reverse as rv           # noqa: E402
import handlers_lanes as hl               # noqa: E402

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
    def __init__(self, out, jid="jid-x"):
        self.output_path = Path(out)
        self.job_id = jid


def main():
    print("① 快照收口：路径 / 读取")
    with tempfile.TemporaryDirectory() as td:
        c = Ctx(td, "abc123")
        check("_snap_path 与 snapshot.snap_path 一致",
              rv._snap_path(c) == sn.snap_path(td, "abc123"), str(rv._snap_path(c)))
        sn.snap_path(td, "abc123").parent.mkdir(parents=True, exist_ok=True)
        sn.snap_path(td, "abc123").write_text('{"a": 1}', encoding="utf-8")
        check("read_snap 读得出来", sn.read_snap(td, "abc123").get("a") == 1)
        bad = sn.snap_path(td, "broken")
        bad.write_text('{"a": ', encoding="utf-8")
        check("坏 JSON → 空字典（不抛）", rv._json_or_empty(bad) == {})
        check("不存在的文件 → 空字典", rv._json_or_empty(Path(td) / "nope.json") == {})

    print("② 历史行：共用实现仍带拆片自己的字段")
    with tempfile.TemporaryDirectory() as td:
        out = Path(td)
        out.mkdir(parents=True, exist_ok=True)
        # 两条快照：一条正常（shot_stats/media/advice 齐全），一条是坏 JSON
        sn.merge(out, "jidold", {
            "shot_stats": {"count": 7},
            "media": {"total_sec": 36.9},
            "pace": {"shots": 7, "advice": {"min_shot": 3.0, "max_shot": 8.0}},
            "marks": {"r1": "ok", "r2": "ok"},
        }, lane="reverse", started_at="2026-12-21 10:00:00")
        sn.merge(out, "jidnew", {
            "shot_stats": {"count": 11},
            "media": {"total_sec": 180.0},
            "pace": {"shots": 11, "advice": {"min_shot": 3.0, "max_shot": 8.0}},
            "marks": {"r1": "skip", "r2": "skip"},
            "notes": {"r1": "沿用上次 probe.json"},
        }, lane="reverse", started_at="2026-12-21 11:00:00")
        (out / sn.SNAP_DIR / "bad.json").write_text("{oops", encoding="utf-8")

        view = rv.load_run_view(out, "jidnew")
        runs = view.get("runs") or []
        check("历史 3 条都在（含坏快照）", len(runs) == 3, str([r.get("id") for r in runs]))
        cur = [r for r in runs if r.get("current")]
        check("当前那条标记正确", len(cur) == 1 and cur[0]["id"] == "jidnew", str(cur))
        new = [r for r in runs if r["id"] == "jidnew"][0]
        check("shots 取 shot_stats.count（走 pick）", new.get("shots") == 11, str(new))
        check("total_sec 取 media.total_sec", new.get("total_sec") == 180.0, str(new))
        check("min_shot/max_shot 取 pace.advice", new.get("min_shot") == 3.0
              and new.get("max_shot") == 8.0, str(new))
        check("坏快照 shots 为 0 而不是崩", [r for r in runs if r["id"] == "bad"][0].get("shots") == 0)
        check("view.snapshot = True（这条有快照）", view.get("snapshot") is True)
        check("view.marks 取当前那条", (view.get("marks") or {}).get("r1") == "skip",
              str(view.get("marks")))

    print("③ reuse 汇总：口播")
    r = hl._reuse_summary({"t1": "skip", "t2": "skip", "t3": "skip", "t4": "skip",
                           "t5": "skip", "t6": "ok"},
                          {"t1": "narration.json 比 input.txt 新"}, "talk")
    check("count=5", r["count"] == 5, str(r["count"]))
    check("total=6", r["total"] == 6, str(r["total"]))
    check("顺序按步骤（t1→t5）", r["skipped"] == ["t1", "t2", "t3", "t4", "t5"], str(r["skipped"]))
    check("标签是中文", r["labels"][0] == "口播稿" and r["labels"][-1] == "成片", str(r["labels"]))
    check("text 一句话", r["text"].startswith("本次沿用 5 步：口播稿"), r["text"])
    check("带 note（给前端 tooltip/细节用）", r["items"][0]["note"].startswith("narration.json"),
          str(r["items"][0]))

    r2 = hl._reuse_summary({"t1": "ok", "t2": "ok", "t3": "ok", "t4": "ok", "t5": "ok",
                            "t6": "ok"}, {}, "talk")
    check("全 ok → count=0", r2["count"] == 0, str(r2["count"]))
    check("全 ok → 文案是「全部重算」", r2["text"] == "本次 6 步全部重算", r2["text"])

    print("④ reuse 汇总：拆片 / 异常输入")
    r3 = hl._reuse_summary({"r1": "skip", "r2": "ok"}, {"r1": "沿用上次 probe.json"}, "reverse")
    check("拆片 total=2", r3["total"] == 2, str(r3["total"]))
    check("只算 r1", r3["skipped"] == ["r1"], str(r3["skipped"]))
    check("文案「本次沿用 1 步：抽样分析」", r3["text"] == "本次沿用 1 步：抽样分析", r3["text"])

    check("warn 不算沿用", hl._reuse_summary({"t1": "warn"}, {}, "talk")["count"] == 0)
    check("cancelled 不算沿用", hl._reuse_summary({"t1": "cancelled"}, {}, "talk")["count"] == 0)
    check("marks 为 None 不炸", hl._reuse_summary(None, None, "talk")["count"] == 0)
    # P29 起多了 aborted / aborted_count（中止不是沿用），这里只核对"什么都不报"的部分
    _unknown = hl._reuse_summary({"x": "skip"}, {}, "drama")
    check("未知支路 total=0、文案为空",
          _unknown["count"] == 0 and _unknown["total"] == 0 and _unknown["text"] == ""
          and _unknown["items"] == [] and _unknown["aborted_count"] == 0, _unknown)
    long_note = "很长的说明" * 100
    r4 = hl._reuse_summary({"t1": "skip"}, {"t1": long_note}, "talk")
    check("note 截到 140 字以内", len(r4["items"][0]["note"]) <= 140,
          str(len(r4["items"][0]["note"])))

    print("⑤ 详情接口真的带上了 reuse")
    src = src_path("handlers_lanes.py").read_text(encoding="utf-8")
    check("talk 详情有 reuse 字段", src.count('"reuse": _reuse_summary(marks') == 1)
    check("reverse 详情有 reuse 字段", src.count('"reuse": _reuse_summary(view.get("marks")') == 1)

    print()
    if FAILS:
        print("FAILED %d / %d" % (len(FAILS), CHECKS[0]))
        for x in FAILS:
            print("  -", x)
        return 1
    print("ALL PASS (%d checks)" % CHECKS[0])
    return 0


if __name__ == "__main__":
    sys.exit(main())
