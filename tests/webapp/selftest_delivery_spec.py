#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""交付规格锁自测（2026-12-17）

锁 5 件事：
  A. spec_of：集号/段数/每集秒数（秒数在 cut 上时按镜累加）/画幅/分辨率；
  B. lock 三态：new（首锁）/ same（规格未变不重写）/ changed（集数/画幅变）；
  C. verify：文件缺失进 missing，不误报规格差异；
  D. verify：假 probe 下画幅与时长差异都能点名，容差内不报；
  E. 文案 describe_lock / describe_verify 可直接进步骤行。
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, WEBAPP  # noqa: E402
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(WEBAPP))

import delivery_spec as DS  # noqa: E402

PASS = 0
FAIL = 0


def check(cond, label):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print("FAIL:", label)


board = {"source": "剧", "aspectRatio": "16:9", "episodes": [
    {"ep": 1, "targetSeconds": 10, "segments": [
        {"id": "E01-01", "cuts": [{"seconds": 5}, {"seconds": 5}]},
        {"id": "E01-02", "seconds": 4}]},
    {"ep": 2, "segments": [{"id": "E02-01", "cuts": [{"seconds": 6}]}]},
]}

# A
spec = DS.spec_of(board, {"default_resolution": "720P"})
check(spec["episodes"] == [1, 2] and spec["episode_count"] == 2, "集号与集数")
check(spec["segments"] == 3, "段数")
check(abs(spec["seconds"] - 20) < 0.01, "总时长 = 5+5+4+6")
check(spec["perEpisodeSeconds"] == {"1": 14.0, "2": 6.0}, "每集秒数")
check(spec["perEpisodeTarget"] == {"1": 10}, "每集目标只留有值的")
check(spec["aspectRatio"] == "16:9" and spec["resolution"] == "720P", "画幅/分辨率")

with tempfile.TemporaryDirectory() as td:
    sb = Path(td) / "storyboard"
    # B
    r1 = DS.lock(sb, spec)
    check(r1["state"] == "new", "首锁 = new")
    check((sb / DS.SPEC_FILE).exists(), "锁文件落盘")
    r2 = DS.lock(sb, spec)
    check(r2["state"] == "same", "同规格 = same")
    spec2 = dict(spec, episode_count=3, episodes=[1, 2, 3])
    r3 = DS.lock(sb, spec2)
    check(r3["state"] == "changed", "集数变 = changed")
    check("→" in DS.describe_lock(r3), "变更文案含前后")
    DS.lock(sb, spec)

    # C：没有任何整集视频
    run = Path(td)
    v = DS.verify(run)
    check(v["locked"] is True and v["covered"] == [] and v["missing"] == [1, 2], "缺集进 missing")
    check(v["issues"] == [], "缺文件不误报规格差异")
    check("缺集" in DS.describe_verify(v), "对账文案点出缺集")

    # D：假 probe
    (run / "final").mkdir()
    (run / "final" / "E01_final.mp4").write_bytes(b"x")
    (run / "frames" / "episodes").mkdir(parents=True)
    (run / "frames" / "episodes" / "E02.mp4").write_bytes(b"x")
    DS._probe = lambda p: ({"width": 960, "height": 720, "duration": 14.0}
                           if str(p).endswith("E01_final.mp4")
                           else {"width": 1280, "height": 720, "duration": 6.5})
    v2 = DS.verify(run)
    kinds = [i[1] for i in v2["issues"]]
    check("画幅" in kinds, "4:3 成片被点出画幅不符")
    check("时长" not in kinds, "6.5s vs 6s 在容差内不报时长")

    DS._probe = lambda p: ({"width": 1280, "height": 720, "duration": 25.0}
                           if str(p).endswith("E01_final.mp4")
                           else {"width": 1280, "height": 720, "duration": 6.0})
    v3 = DS.verify(run)
    check(any(i[1] == "时长" and i[0] == 1 for i in v3["issues"]), "时长超容差被点名")
    check(v3["probed"] is True, "probed 标记")

print("\n%d 通过 / %d 失败" % (PASS, FAIL))
sys.exit(0 if FAIL == 0 else 1)
