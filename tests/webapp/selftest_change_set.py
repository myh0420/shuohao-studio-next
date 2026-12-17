#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""变更集自测（2026-12-17）

锁 5 件事：
  A. 同一段内容 → 同一指纹（跨进程稳定，字段顺序不影响）；
  B. 只改「不影响出片」的字段（note/label 等）→ 不算改动；改画面/运镜/表演/秒数 → 算改动；
  C. record 与「上一轮指纹」对比：新增/改动/删除/未变 分类正确，落盘可回读；
  D. changed_segments：没有变更集返回 None（旧 run 全量），明确无变化返回 []；
  E. ⑦ 的 _record_change_set 只追加一条 step，异常不外抛。
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import WEBAPP  # noqa: E402
sys.path.insert(0, str(WEBAPP))

import change_set as CS  # noqa: E402
import board as B  # noqa: E402

PASS = 0
FAIL = 0


def check(cond, label):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print("FAIL:", label)


def seg(sid, shot="推门进屋", acting="手指在门把上停了一下", seconds=5, note="备注A"):
    return {"id": sid, "sceneIndex": 1, "blocking": "甲在门口", "soundscape": "风声",
            "music": "低沉", "note": note,
            "cuts": [{"size": "medium", "camera": "Push In", "characters": ["C01"],
                      "frame": "中景，甲推门", "shot": shot, "acting": acting,
                      "emotion": "想确认屋里有人", "seconds": seconds, "beats": [1]},
                     {"size": "close", "camera": "Static", "characters": ["C01"],
                      "frame": "特写，手指", "shot": "手指扣住门把", "seconds": 3}]}


def board(*segs):
    return {"episodes": [{"ep": 1, "segments": list(segs)}]}


# A：指纹稳定
a1 = CS.segment_fingerprint(seg("E01-01"))
a2 = CS.segment_fingerprint(json.loads(json.dumps(seg("E01-01"))))
check(a1 == a2 and len(a1) == 12, "同内容指纹一致且 12 位")

# B：非出片字段不算改动
b1 = CS.segment_fingerprint(seg("E01-01", note="备注B"))
check(b1 == a1, "note 变化不算改动")
check(CS.segment_fingerprint(seg("E01-01", shot="推门冲进屋")) != a1, "画面正文变化算改动")
check(CS.segment_fingerprint(seg("E01-01", acting="呼吸变浅")) != a1, "表演变化算改动")
check(CS.segment_fingerprint(seg("E01-01", seconds=6)) != a1, "秒数变化算改动")

# D：没有变更集 → None（旧 run 全量）
with tempfile.TemporaryDirectory() as td:
    check(CS.changed_segments(td) is None, "无 change-set.json 返回 None")

    # C：首轮全部 added
    d1 = CS.record(board(seg("E01-01"), seg("E01-02"), seg("E01-03")), td)
    check(d1["added"] == ["E01-01", "E01-02", "E01-03"] and d1["changed"] == [], "首轮全记为新增")
    check(d1["total"] == 3 and d1["changed_total"] == 3, "总计/改动数正确")
    check((Path(td) / CS.HASHES_FILE).exists() and (Path(td) / CS.CHANGE_FILE).exists(),
          "指纹与变更集已落盘")
    check(CS.changed_segments(td) == ["E01-01", "E01-02", "E01-03"], "changed_segments 读回新增段")
    check(d1["first"] is True and "基线" in CS.summarize(d1), "首次记录标为基线")

    # 第二轮：改 1 段、删 1 段、加 1 段、1 段不动
    prev = CS.load_hashes(td)
    d2 = CS.record(board(seg("E01-01"),
                         seg("E01-03", shot="改写过的画面"),
                         seg("E01-04")), td, prev=prev)
    check(d2["changed"] == ["E01-03"], "改动段被识别")
    check(d2["added"] == ["E01-04"] and d2["removed"] == ["E01-02"], "新增/删除分类正确")
    check(d2["unchanged"] == ["E01-01"], "未变段正确")
    check(d2["first"] is False, "第二轮不再是基线")
    check(CS.changed_segments(td) == ["E01-03", "E01-04"], "changed_segments 含改动+新增")

    # 第三轮：内容完全不变（note 变了但不算出片）
    prev2 = CS.load_hashes(td)
    d3 = CS.record(board(seg("E01-01", note="另一个备注"),
                         seg("E01-03", shot="改写过的画面"),
                         seg("E01-04")), td, prev=prev2)
    check(d3["changed_total"] == 0 and d3["unchanged"] == ["E01-01", "E01-03", "E01-04"],
          "全未变")
    check(CS.changed_segments(td) == [], "无变化返回空列表（≠ None）")
    check("3 段" in CS.summarize(d3), "摘要可读")

    # E：⑦ 引线只出一条 step
    steps, notes = [], []
    B._record_change_set(board(seg("E01-09")), Path(td) / "board.json", CS.load_hashes(td),
                         steps, lambda: notes.append(1))
    check(len(steps) == 1 and steps[0]["status"] == "ok", "引线只写一条 step")
    check(bool(notes), "引线会通知 UI")

    # 异常路径不外抛（给个不能写目录）
    steps2 = []
    B._record_change_set(board(seg("E01-10")), Path(td) / "nope" / "board.json", {},
                         steps2, lambda: None)
    check(len(steps2) == 1 and steps2[0]["status"] in ("ok", "warn"), "异常不外抛")

print(f"\n{PASS} 通过 / {FAIL} 失败")
sys.exit(0 if FAIL == 0 else 1)
