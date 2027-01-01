#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P14 单测：口播运行快照（A 方案从拆片推广到 talk）。

测两处：
  webapp/lanes/snapshot.py   通用的「按 job 存一次运行的数」：合并、运行历史、坏文件降级
  webapp/lanes/talk.py       _view_from_disk / _snap_flush / load_talk_view

为什么：口播详情原来读 voice.json / shot_plan.json / talk_report.json —— 那是目录现状。
同一个目录换稿重跑（续跑/复用）之后，打开上一条任务会看到后来那次的句子和时长。

直接跑：  python tests/lanes/selftest_talk_snapshot.py
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "scripts"))

from lanes import snapshot as sn  # noqa: E402
from lanes import talk as tk       # noqa: E402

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
    """够 _snap_flush 用的最小 context。"""

    def __init__(self, out, jid="jid-a", resume=False, started="2026-12-21 12:00:00"):
        self.output_path = Path(out)
        self.job_id = jid
        self.resume = resume
        self.steps = [{"name": "T1 口播稿", "status": "ok", "started_at": started}]
        self.warnings = []


def write_run(out, sentences, total, rep_ok=True, coverage=100.0):
    """造一份"目录现状"：voice.json / shot_plan.json / talk_report.json / narration.json。"""
    out = Path(out)
    (out / "frames").mkdir(parents=True, exist_ok=True)
    voice = {"version": 3, "engine": "edge-tts", "voice": "zh-CN-YunxiNeural", "rate": "+18%",
             "gap": 0.18, "total_sec": total, "concat_drift": 0.002, "silent_count": 0,
             "sentences": [{"i": i + 1, "text": t, "chars": len(t), "start": i * 5.0,
                            "end": i * 5.0 + 4.6, "dur": 4.6, "silent": False}
                           for i, t in enumerate(sentences)]}
    (out / "voice.json").write_text(json.dumps(voice, ensure_ascii=False), encoding="utf-8")
    shots = [{"id": "s%04d" % (i + 1), "prop": "hook", "board": "hook", "in": i * 5.0,
              "out": i * 5.0 + 4.6, "dur": 4.6, "from_sentence": i + 1, "to_sentence": i + 1,
              "effects": ["push"]} for i in range(len(sentences))]
    plan = {"version": 3, "ar": "9:16", "style_set": "mystery-dossier", "min_shot": 4.5,
            "max_shot": 12.0, "total_sec": total, "shots": shots}
    (out / "shot_plan.json").write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    (out / "narration.json").write_text(json.dumps(
        {"chars": sum(len(t) for t in sentences), "sentences": [{"i": 1}]}, ensure_ascii=False),
        encoding="utf-8")
    rep = {"at": "2026-12-21 12:00:30", "ok": rep_ok, "problems": [] if rep_ok else ["静音过长"],
           "warnings": [], "info": {"total_sec": total, "sentences": len(sentences),
                                    "shots": len(shots), "subtitles": True},
           "metrics": {"coverage": {"pct": coverage, "missing": []},
                       "av": {"drift_sec": 0.0, "tolerance": 0.15},
                       "silence": {"ratio": 0.31, "max_run": 1.1},
                       "loudness": {"lufs": -14.4, "tp": -1.2},
                       "pace": {"cps": 3.93}, "shots": {"count": len(shots), "min": 4.6, "max": 4.6}}}
    (out / "talk_report.json").write_text(json.dumps(rep, ensure_ascii=False), encoding="utf-8")
    for i in range(len(sentences)):
        (out / "frames" / ("s%04d.png" % (i + 1))).write_bytes(b"\x89PNG\r\n" + b"0" * 20)


def main():
    tmp = Path(tempfile.mkdtemp(prefix="p14-talk-snap-"))
    out = tmp / "r1"
    out.mkdir()

    print("\n── snapshot 通用层 ──")
    check("不存在的快照读成 {}", sn.read_snap(out, "nope") == {})
    check("merge 落盘到 .snapshots/<jid>.json", sn.merge(out, "j1", {"a": {"x": 1}}) is True
          and (out / ".snapshots" / "j1.json").is_file())
    sn.merge(out, "j1", {"a": {"y": 2}, "b": 3})
    doc = json.loads((out / ".snapshots" / "j1.json").read_text(encoding="utf-8"))
    check("同键字典深合并（a.x 还在）", doc["a"]["x"] == 1 and doc["a"]["y"] == 2, str(doc.get("a")))
    check("元信息记了 jid", (doc.get("_snapshot") or {}).get("jid") == "j1")
    sn.merge(out, "j1", {"c": 4}, resume=True, lane="talk", started_at="2026-12-21 09:00:00")
    doc = json.loads((out / ".snapshots" / "j1.json").read_text(encoding="utf-8"))
    check("resume/lane/started_at 都进元信息",
          doc["_snapshot"]["resume"] is True and doc["_snapshot"]["lane"] == "talk"
          and doc["_snapshot"]["started_at"] == "2026-12-21 09:00:00", str(doc["_snapshot"]))

    (out / ".snapshots" / "bad.json").write_text("{oops", encoding="utf-8")
    rs = sn.runs(out, current="j1")
    check("坏快照不拖垮运行历史（两行都在）", len(rs) == 2, str([r["id"] for r in rs]))
    check("坏快照用文件时间兜底，不当成「最早那条」",
          rs[0]["id"] == "j1", str([(r["id"], r["at"]) for r in rs]))
    check("坏快照也有时间（不是空串）", bool(rs[-1]["at"]), str(rs[-1]))
    check("current 只标当前这条", [r["current"] for r in rs] == [True, False],
          str([(r["id"], r["current"]) for r in rs]))

    print("\n── talk：_view_from_disk ──")
    write_run(out, ["第一句：录音棚里只剩一盏顶灯。", "第二句：他把磁带倒了回去。"], 9.2)
    v = tk._view_from_disk(out)
    check("句数/镜数读对", len(v["sentences"]) == 2 and len(v["shots"]) == 2,
          "%d/%d" % (len(v["sentences"]), len(v["shots"])))
    check("句子带关联分镜", v["sentences"][0]["shots"] == ["s0001"], str(v["sentences"][0]["shots"]))
    check("分镜记了图相对路径", v["shots"][0]["image_rel"] == "frames/s0001.png",
          str(v["shots"][0].get("image_rel")))
    check("checks 从 talk_report.metrics 搬过来",
          v["checks"]["coverage_pct"] == 100.0 and v["checks"]["silence_pct"] == 31.0,
          str({k: v["checks"][k] for k in ("coverage_pct", "silence_pct")}))
    check("时长取 report.info.total_sec", v["final"]["duration"] == 9.2, str(v["final"]))

    print("\n── talk：_snap_flush 写、load_talk_view 读 ──")
    ctx = Ctx(out)
    tk._snap_flush(ctx)
    p = out / ".snapshots" / "jid-a.json"
    check("快照文件写出来了", p.is_file())
    doc = json.loads(p.read_text(encoding="utf-8"))
    check("快照里有句子", len(doc.get("sentences") or []) == 2)
    check("快照里记了第一句（用来区分稿件）",
          (doc.get("run") or {}).get("note", "").startswith("第一句"), str(doc.get("run")))
    check("marks 记了 T1", (doc.get("marks") or {}).get("t1") == "ok", str(doc.get("marks")))

    ctx.steps.append({"name": "T2 语音轨", "status": "skip", "stderr": "产物比上游新，沿用",
                      "started_at": "2026-12-21 12:00:00"})
    tk._snap_flush(ctx)
    doc = json.loads(p.read_text(encoding="utf-8"))
    check("跳过也留痕（t2=skip）", (doc.get("marks") or {}).get("t2") == "skip", str(doc.get("marks")))
    check("跳过原因写进 notes", "沿用" in ((doc.get("notes") or {}).get("t2") or ""),
          str(doc.get("notes")))

    # 换稿重跑：盘上现在是另一篇（5 句 / 23s）
    write_run(out, ["第一句：雨夜里车牌被泥糊住了一半。", "第二句：她认出那串数字。",
                    "第三句：值班室的钟慢了七分钟。", "第四句：监控里那个人抬了头。",
                    "第五句：她把样本按日期排好。"], 23.0)
    view = tk.load_talk_view(out, "jid-a")
    check("有快照 → snapshot=True", view["snapshot"] is True)
    check("有快照 → 句子还是那 2 句（不是盘上的 5 句）", len(view["sentences"]) == 2,
          str(len(view["sentences"])))
    check("有快照 → 时长还是 9.2s（不是盘上的 23s）",
          view["final"]["duration"] == 9.2, str(view["final"]))
    check("有快照 → 图仍按 image_rel 解析出来",
          view["shots"][0]["image"].endswith("s0001.png"), str(view["shots"][0]["image"]))
    check("runs 标出 current", any(r["current"] and r["id"] == "jid-a" for r in view["runs"]))

    view2 = tk.load_talk_view(out, "jid-new")
    check("没有快照 → 退回目录现状（5 句）", view2["snapshot"] is False
          and len(view2["sentences"]) == 5, str(len(view2["sentences"])))
    view3 = tk.load_talk_view(tmp / "nope", "jid-x")
    check("目录不存在也不炸", view3["snapshot"] is False and view3["sentences"] == []
          and view3["runs"] == [])

    print("\n── 被停掉的跑：取消那半步要能从 job steps 补进 marks ──")
    marks = tk.step_marks([
        {"name": "T1 口播稿", "status": "ok"},
        {"name": "T2 语音轨", "status": "cancelled", "stderr": "任务已取消"},
        {"name": "任务已取消，后续步骤已全部跳过", "status": "cancelled"},
    ])
    check("T1 提到 t1=ok", marks.get("t1") == "ok", str(marks))
    check("取消的 T2 记成 cancelled", marks.get("t2") == "cancelled", str(marks))
    check("认不出的步骤名不塞进 marks", "t3" not in marks, str(marks))
    check("空 steps 不出错", tk.step_marks(None) == {}, str(tk.step_marks(None)))

    print("\n── 快照里的图被删了：宁可没图，也不给 404 链接 ──")
    (out / "frames" / "s0001.png").unlink()
    view4 = tk.load_talk_view(out, "jid-a")
    check("图没了 → image 为空串", view4["shots"][0]["image"] == "", str(view4["shots"][0]["image"]))
    check("图没了不影响句子", len(view4["sentences"]) == 2)

    print("")
    if FAILS:
        print("TALK SNAPSHOT UNIT: %d 项失败" % len(FAILS))
        for f in FAILS:
            print("   - " + f)
        return 1
    print("TALK SNAPSHOT UNIT: ALL PASS（%d 项通过，0 项失败）" % CHECKS[0])
    return 0


if __name__ == "__main__":
    sys.exit(main())
