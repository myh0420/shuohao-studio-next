#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""基线模板库单测（不联网、不写项目目录、不需要 ffmpeg）。

覆盖 `webapp/lanes/baselines.py`：
  * make_id        中文名/符号名都能出稳定 id
  * save/list/get/delete  存取闭环 + 同名自动 -2 + 坏文件带 problems 列出（P13）
  * resolve        `tpl:<id>`、裸 `<id>`、普通路径（返回 None）
以及 `webapp/lanes/talk.py::baseline_file()` 对三种来源的解析优先级：
  模板 > cfg 路径 > 本 run 目录。

模板目录用 `SHUOHAO_BASELINES_DIR` 指到临时目录，跑完即弃。

直接跑：  python tests/test_lane_baselines.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "scripts"))

FAILS = []


def check(name, cond, detail=""):
    if cond:
        print("  ok   %s" % name)
    else:
        FAILS.append("%s %s" % (name, detail))
        print("  FAIL %s %s" % (name, detail))


BASE = {
    "version": 1,
    "src": "E:/ref/E01.mp4",
    "total_sec": 37.104,
    "shots": 8,
    "avg_shot_sec": 4.638,
    "shot_len_p10": 3.75,
    "shot_len_p90": 5.15,
    "speech_rate_cps": 4.77,
    "silence_ratio": 0.275,
    "advice": {"min_shot": 3.75, "max_shot": 8.0, "talk_rate": "+17%",
               "talk_rate_source": "baseline", "lufs_target": -14.4},
}


def test_ids():
    from lanes import baselines as bl
    print("[make_id]")
    check("英文+空格折叠成 -", bl.make_id("Crime Doc 01") == "crime-doc-01", bl.make_id("Crime Doc 01"))
    check("冒号等符号被折叠", bl.make_id("16:9 演示基线").startswith("16-9"), bl.make_id("16:9 演示基线"))
    check("纯中文名退化成短哈希", bl.make_id("悬疑口播").startswith("b"), bl.make_id("悬疑口播"))
    check("同一中文名 id 稳定", bl.make_id("悬疑口播") == bl.make_id("悬疑口播"))
    check("空名也有 id", len(bl.make_id("")) >= 2, bl.make_id(""))


def test_store():
    from lanes import baselines as bl
    print("[save / list / get / delete]")
    it = bl.save_template(BASE, name="16:9 演示基线", from_run="a29f56fe", aspect_ratio="16:9")
    check("返回摘要带 id", bool(it.get("id")), str(it))
    check("摘要带镜数与建议参数",
          it["shots"] == 8 and it["min_shot"] == 3.75 and it["talk_rate"] == "+17%", str(it))
    check("摘要带画幅", it.get("aspect_ratio") == "16:9", str(it.get("aspect_ratio")))
    check("落盘文件存在", (bl.tpl_dir() / (it["id"] + ".json")).is_file())

    items = bl.list_templates()
    check("列表能读到", any(x["id"] == it["id"] for x in items), str(len(items)))

    doc = bl.get_template(it["id"])
    check("读回正文完整", doc and doc["shots"] == 8 and doc["advice"]["max_shot"] == 8.0, str(type(doc)))
    check("读回带 _template 元信息",
          doc and doc["_template"]["from_run"] == "a29f56fe" and doc["_template"]["name"] == "16:9 演示基线",
          str((doc or {}).get("_template")))
    check("画幅落进 _template", doc and doc["_template"].get("aspect_ratio") == "16:9",
          str((doc or {}).get("_template", {}).get("aspect_ratio")))

    it2 = bl.save_template(BASE, name="16:9 演示基线", from_run="")
    check("同名再存自动加 -2", it2["id"] != it["id"] and it2["id"].endswith("-2"), it2["id"])
    check("列表长度 2", len(bl.list_templates()) == 2, str(len(bl.list_templates())))

    # 坏文件不该拖死整页；P13 起不再"悄悄跳过"，而是带 problems 列出来（才能看见、才能删）
    (bl.tpl_dir() / "broken.json").write_text("{not json", encoding="utf-8")
    items = {x["id"]: x for x in bl.list_templates()}
    check("坏 JSON 也列出来（3 条）", len(items) == 3, str(sorted(items)))
    check("坏 JSON 标 broken", items.get("broken", {}).get("broken") is True,
          str(items.get("broken")))
    check("坏 JSON 带原因", any("读不出来" in x for x in items.get("broken", {}).get("problems") or []),
          str(items.get("broken")))
    (bl.tpl_dir() / "notbaseline.json").write_text(json.dumps({"foo": 1}), encoding="utf-8")
    items = {x["id"]: x for x in bl.list_templates()}
    check("缺 advice 的也列出来（4 条）", len(items) == 4, str(sorted(items)))
    check("缺 advice 标 broken", items.get("notbaseline", {}).get("broken") is True,
          str(items.get("notbaseline")))
    check("好模板没被判坏", items.get(it["id"], {}).get("broken") is False,
          str(items.get(it["id"])))

    check("删除成功", bl.delete_template(it2["id"]) is True)
    check("删完剩 3（含两个坏文件）", len(bl.list_templates()) == 3, str(len(bl.list_templates())))
    check("坏模板也能删", bl.delete_template("broken") is True and bl.delete_template("notbaseline") is True)
    check("清理坏模板后只剩 1", len(bl.list_templates()) == 1, str(len(bl.list_templates())))
    check("删不存在的返回 False", bl.delete_template("no-such") is False)

    print("[save_template] 坏输入")
    for bad in ({}, {"foo": 1}, None, [1, 2]):
        try:
            bl.save_template(bad, name="x")
            check("坏输入 %r 被拒" % (bad,), False, "没有抛错")
        except Exception:
            check("坏输入 %r 被拒" % (bad,), True)


def test_resolve():
    from lanes import baselines as bl
    print("[resolve]")
    it = bl.save_template(BASE, name="resolve-check")
    check("tpl:<id> 命中", bl.resolve("tpl:" + it["id"]) is not None)
    check("裸 <id> 也命中", bl.resolve(it["id"]) is not None)
    check("tpl:不存在 → None", bl.resolve("tpl:nope") is None)
    check("普通路径交给调用方", bl.resolve("output/run-x/pace_baseline.json") is None)
    check("绝对路径交给调用方", bl.resolve("E:\\a\\pace_baseline.json") is None)
    check("空串 → None", bl.resolve("") is None)
    check("去引号后仍命中", bl.resolve('"tpl:%s"' % it["id"]) is not None)


class _Ctx:
    """最小 ctx：baseline_file() 只用 cfg 与 output_path。"""
    def __init__(self, cfg, out):
        self.cfg = cfg
        self.output_path = Path(out)


def test_baseline_file():
    from lanes import baselines as bl
    import lanes.talk as talk
    print("[talk.baseline_file] 优先级")
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "run"
        out.mkdir()
        # 1) 什么都没有 → None
        check("无基线 → None", talk.baseline_file(_Ctx({}, out)) is None)

        # 2) 本 run 目录里的 pace_baseline.json
        (out / "pace_baseline.json").write_text(json.dumps(BASE, ensure_ascii=False), encoding="utf-8")
        got = talk.baseline_file(_Ctx({}, out))
        check("回落到 run 目录", got == out / "pace_baseline.json", str(got))

        # 3) 模板优先于 run 目录
        it = bl.save_template(BASE, name="talk-resolve")
        got = talk.baseline_file(_Ctx({"talk_baseline": "tpl:" + it["id"]}, out))
        check("tpl: 模板优先", got is not None and got.parent == bl.tpl_dir(), str(got))

        # 4) 绝对路径
        p = Path(td) / "custom.json"
        p.write_text(json.dumps(BASE, ensure_ascii=False), encoding="utf-8")
        got = talk.baseline_file(_Ctx({"talk_baseline": str(p)}, out))
        check("绝对路径直接命中", got == p, str(got))

        # 5) 指到拆片任务目录 → 自动补文件名
        got = talk.baseline_file(_Ctx({"talk_baseline": str(Path(td))}, out))
        check("目录自动补 pace_baseline.json",
              got is not None and got.name == "pace_baseline.json", str(got))

        # 6) 相对路径按项目根解析（不存在时回落 run 目录，不炸）
        got = talk.baseline_file(_Ctx({"talk_baseline": "output/__no_such__/x.json"}, out))
        check("相对路径找不到不炸、回落 run 目录",
              got == out / "pace_baseline.json", str(got))


def main():
    tmp = tempfile.mkdtemp(prefix="shuohao-tpl-")
    import os
    os.environ["SHUOHAO_BASELINES_DIR"] = tmp
    test_ids()
    test_store()
    test_resolve()
    test_baseline_file()
    print()
    print("模板目录（临时）：%s" % tmp)
    if FAILS:
        print("FAILED %d 项：" % len(FAILS))
        for f in FAILS:
            print("  - " + f)
        return 1
    print("BASELINE TPL: ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
