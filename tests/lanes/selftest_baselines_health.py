#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P13 单测：模板库体检（B）。

测 webapp/lanes/baselines.py 里的 health() 与改造后的 list_templates()：
  * 一份模板能不能直接给口播用（advice 齐全 / 镜长区间 / 镜数 / 片长 / 均镜长）；
  * 坏文件不再"凭空消失"，而是带 problems 列出来（这样才能看见、才能删）。

为什么：`list_templates()` 原来 try/except 直接 continue —— 坏模板从下拉框里消失，
用户既不知道它坏了，也没机会清掉。

直接跑：  python tests/lanes/selftest_baselines_health.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "scripts"))

from lanes import baselines as bl  # noqa: E402

FAILS = []
CHECKS = [0]


def check(name, cond, detail=""):
    CHECKS[0] += 1
    if cond:
        print("  ok   %s" % name)
    else:
        FAILS.append("%s %s" % (name, detail))
        print("  FAIL %s %s" % (name, detail))


def good_doc():
    return {
        "version": 1, "src": "E:/x/film.mp4", "total_sec": 36.94, "shots": 7,
        "avg_shot_sec": 5.28, "shot_len_p10": 3.95, "shot_len_p90": 6.8,
        "shot_len_min": 3.47, "shot_len_max": 8.11,
        "advice": {"min_shot": 3.95, "max_shot": 8.0, "hook_cuts_3s": 0,
                   "talk_rate": "+0%", "lufs_target": -14.4},
    }


def main():
    print("\n── health()：一份模板能不能直接用 ──")
    check("完整模板 → 无问题", bl.health(good_doc()) == [], str(bl.health(good_doc())))

    d = good_doc(); d.pop("advice")
    probs = bl.health(d)
    check("缺 advice → 报出来", any("缺 advice" in x for x in probs), str(probs))

    d = good_doc(); d["advice"].pop("lufs_target")
    probs = bl.health(d)
    check("advice 缺 lufs_target → 报出来", any("lufs_target" in x for x in probs), str(probs))

    d = good_doc(); d["advice"]["min_shot"], d["advice"]["max_shot"] = 9.0, 3.0
    probs = bl.health(d)
    check("min_shot > max_shot → 报「区间不合理」",
          any("区间不合理" in x for x in probs), str(probs))

    d = good_doc(); d["shots"] = 0
    probs = bl.health(d)
    check("镜数 0 → 报出来", any("镜数" in x for x in probs), str(probs))

    d = good_doc(); d["total_sec"] = 0
    probs = bl.health(d)
    check("片长 0 → 报出来", any("片长" in x for x in probs), str(probs))

    d = good_doc(); d["avg_shot_sec"] = 0
    probs = bl.health(d)
    check("均镜长 0 → 报出来", any("均镜长无效" in x for x in probs), str(probs))

    d = good_doc(); d["avg_shot_sec"] = 40.0
    probs = bl.health(d)
    check("均镜长远超区间 → 报「落在区间之外」",
          any("之外" in x for x in probs), str(probs))

    check("不是 dict → 报「顶层不是对象」", bl.health(["x"]) == ["顶层不是对象"])

    print("\n── list_templates()：坏文件不再凭空消失 ──")
    tmp = Path(tempfile.mkdtemp(prefix="p13-tpl-"))
    os.environ["SHUOHAO_BASELINES_DIR"] = str(tmp)
    try:
        item = bl.save_template(good_doc(), name="好模板", from_run="jid-a")
        check("存模板后摘要带 problems=[]", item.get("problems") == [], str(item.get("problems")))
        check("存模板后 broken=False", item.get("broken") is False)

        (tmp / "half.json").write_text('{"advice": {"min_shot": 3', encoding="utf-8")
        (tmp / "noadv.json").write_text(json.dumps({"shots": 7, "total_sec": 30.0,
                                                    "avg_shot_sec": 4.0}), encoding="utf-8")
        (tmp / "minmax.json").write_text(json.dumps(
            dict(good_doc(), advice={"min_shot": 9.0, "max_shot": 3.0,
                                     "lufs_target": -14.0})), encoding="utf-8")

        items = bl.list_templates()
        by_id = {x["id"]: x for x in items}
        check("四个文件全部出现在列表里（坏的不再被吞）", len(items) == 4, str(sorted(by_id)))
        check("好模板仍在", "好模板" in by_id or item["id"] in by_id, str(sorted(by_id)))
        check("写一半的 JSON 有 broken=True",
              by_id["half"]["broken"] is True, str(by_id.get("half")))
        check("写一半的 JSON 带原因", any("读不出来" in x for x in by_id["half"]["problems"]),
              str(by_id["half"].get("problems")))
        check("缺 advice 的模板判坏",
              by_id["noadv"]["broken"] is True, str(by_id.get("noadv")))
        check("镜长倒挂的模板判坏", by_id["minmax"]["broken"] is True)
        check("坏模板也有 id（能拿去删）", bool(by_id["half"]["id"]))

        ok_id = item["id"]
        check("好模板 problems 为空", by_id[ok_id]["problems"] == [])

        check("坏模板能被删掉", bl.delete_template("half") is True)
        check("删完后列表剩 3 个", len(bl.list_templates()) == 3)
    finally:
        os.environ.pop("SHUOHAO_BASELINES_DIR", None)

    print("")
    if FAILS:
        print("BASELINES HEALTH UNIT: %d 项失败" % len(FAILS))
        for f in FAILS:
            print("   - " + f)
        return 1
    print("BASELINES HEALTH UNIT: ALL PASS（%d 项通过，0 项失败）" % CHECKS[0])
    return 0


if __name__ == "__main__":
    sys.exit(main())
