# -*- coding: utf-8 -*-
#!/usr/bin/env python3
"""P22 单测：① 拆片侧目录并排 ② 提交前体检。

体检的价值只在"填了已有输出目录"这条路上：表单默认每次新建 run-目录，
一旦用户填了老目录，就会往残目录里续跑。所以这里钉住四种判决：
empty（没东西）/ done（齐全）/ warn（齐全但有可疑）/ partial（残缺）。

另外钉住拆片侧那两条只有人眼才看得出的问题：接触表被删、画像与抽样不是同一条片。

直接跑：python tests/lanes/selftest_lanes_precheck.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "scripts"))

from _src import src_path      # noqa: E402  (P191 拆包后读碎片拼接)；P191 拆包后读碎片拼接；P191 拆包后读碎片拼接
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


def w(p, text="x"):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def talk_dir(td, boards=2, mp3=3, mp4=True, narration=3, plan_shots=2, voice_sentences=None):
    """造一个口播产出目录。

    plan_shots 一定要写：体检靠 shot_plan.json 里的 shots 数去比图板张数，
    真实产物里两边是对得上的（这里故意可以造不一致来验告警）。
    """
    out = Path(td)
    if voice_sentences is None:
        voice_sentences = mp3
    w(out / "narration.json", json.dumps({"chars": 30, "sentences": [{}] * narration}))
    w(out / "voice.json", json.dumps({"total_sec": 8.6,
                                      "sentences": [{}] * voice_sentences}))
    w(out / "shot_plan.json", json.dumps({"ar": "9:16", "min_shot": 4.5, "max_shot": 12.0,
                                          "shots": [{"id": "s%04d" % (i + 1)}
                                                    for i in range(plan_shots)]}))
    w(out / "frames" / "frames.json", json.dumps({"mode": "pil", "frames": []}))
    for i in range(boards):
        w(out / "frames" / ("s%04d.png" % (i + 1)), "P" * 200)
    for i in range(mp3):
        w(out / "voice" / ("s%04d.mp3" % (i + 1)), "M" * 100)
    w(out / "voice" / "full.m4a", "A" * 1024)
    if mp4:
        w(out / "final" / "E01.mp4", "V" * 2048)
        w(out / "final" / "E01.ass", "S" * 30)
    w(out / "talk_report.json", json.dumps({"ok": True}))
    return out


def rev_dir(td, shots=11, pace_shots=11, sheet=True, probe_src=None, pace_src=None):
    out = Path(td)
    # 参考片必须真的存在：不然「参考片已不在原处」这条 warn 会一直亮，
    # 让"齐全 → done"这类断言永远失败（这不是 bug，是夹具得真实）
    real = w(out / "src.mp4", "VIDEO")
    probe_src = probe_src or str(real)
    pace_src = pace_src or probe_src
    w(out / "probe.json", json.dumps({"src": probe_src,
                                      "media": {"total_sec": 36.09},
                                      "shot_stats": {"count": shots},
                                      "cuts": []}))
    w(out / "pace_baseline.json", json.dumps({"src": pace_src, "shots": pace_shots,
                                              "advice": {"min_shot": 3.0, "max_shot": 8.0,
                                                         "rate_pct": 0}}))
    if sheet:
        w(out / "probe" / "contact_sheet.jpg", "J" * 4096)
    return out


def main():
    print("① 判决：empty / done / warn / partial")
    with tempfile.TemporaryDirectory() as td:
        missing = Path(td) / "nope"
        p = hl._precheck("talk", missing)
        check("不存在的目录 → empty", p["verdict"] == "empty" and p["exists"] is False, str(p["verdict"]))
        check("不存在时不出事实行", p["facts"] == [])
        check("force_key 按支路给", p["force_key"] == "talk_force", p["force_key"])

    with tempfile.TemporaryDirectory() as td:
        empty = Path(td) / "empty"
        empty.mkdir()
        p = hl._precheck("talk", empty)
        check("空目录 → empty", p["verdict"] == "empty", p["verdict"])
        check("空目录仍给 6 行（全缺）", len(p["facts"]) == 6 and all(f["state"] == "缺" for f in p["facts"]))

    with tempfile.TemporaryDirectory() as td:
        out = talk_dir(td)
        p = hl._precheck("talk", out)
        check("齐全 → done", p["verdict"] == "done", p["verdict"])
        check("done 不建议强制", p["suggest_force"] is False)
        check("done 无告警", p["alerts"] == [], str(p["alerts"]))
        # 夹具里五份产物同时落地（mtime 同秒），判据按"严格更新"算 → 这次会全重算。
        # P26 起抬头必须跟着第三列走：不能再一边说"几秒就跑完"一边列五步重算。
        check("done 但这次要重算 → 抬头点名步数、不再说几秒",
              "重算" in p["hint"] and "几秒" not in p["hint"], p["hint"])

    with tempfile.TemporaryDirectory() as td:
        out = talk_dir(td, mp4=False)
        p = hl._precheck("talk", out)
        check("没有成片 → partial", p["verdict"] == "partial", p["verdict"])
        check("partial 建议强制", p["suggest_force"] is True)
        check("partial 把原因写出来",
              any("有图板但没有 final/E01.mp4" in a["text"] for a in p["alerts"]), str(p["alerts"]))

    with tempfile.TemporaryDirectory() as td:
        out = talk_dir(td, mp3=2, voice_sentences=3)   # 语音轨 3 句，盘上只有 2 段 mp3
        p = hl._precheck("talk", out)
        check("只有 warn → warn", p["verdict"] == "warn", p["verdict"])
        check("warn 也建议强制", p["suggest_force"] is True)
        check("warn 的告警在列表里", any("2 段 mp3" in a["text"] for a in p["alerts"]), str(p["alerts"]))

    with tempfile.TemporaryDirectory() as td:
        out = talk_dir(td, boards=1)
        p = hl._precheck("talk", out)
        check("图板少一张 → partial（bad 优先）", p["verdict"] == "partial", p["verdict"])

    print("② 拆片侧：判决与目录并排")
    with tempfile.TemporaryDirectory() as td:
        out = rev_dir(td)
        p = hl._precheck("reverse", out)
        check("probe + pace 齐全 → done", p["verdict"] == "done", p["verdict"])
        check("拆片 force_key", p["force_key"] == "reverse_force", p["force_key"])
        check("拆片三行（探测 / 接触表 / 画像）",
              [f["key"] for f in p["facts"]] == ["r1", "r2", "r3"], str(p["facts"]))
        check("r1 brief 带镜数/时长", "11 镜" in p["facts"][0]["brief"]
              and "36.09s" in p["facts"][0]["brief"], p["facts"][0]["brief"])
        check("r2 brief 是接触表本身", "contact_sheet.jpg" in p["facts"][1]["brief"],
              p["facts"][1]["brief"])
        check("r3 brief 带镜长", "11 镜" in p["facts"][2]["brief"]
              and "3.00s" in p["facts"][2]["brief"], p["facts"][2]["brief"])

    with tempfile.TemporaryDirectory() as td:
        out = rev_dir(td, sheet=False)
        view = {"probe": json.loads((out / "probe.json").read_text(encoding="utf-8")),
                "pace": json.loads((out / "pace_baseline.json").read_text(encoding="utf-8"))}
        d = hl._reverse_disk(out, view, {})
        check("接触表没了 → warn", any("接触表不见了" in a["text"] and a["level"] == "warn"
                                        for a in d["alerts"]), str(d["alerts"]))
        check("r2 那行标「R2 没画」", "R2 没画" in d["items"][1]["brief"], d["items"][1]["brief"])
        p = hl._precheck("reverse", out)
        check("接触表缺失 → warn 判决", p["verdict"] == "warn", p["verdict"])

    with tempfile.TemporaryDirectory() as td:
        out = rev_dir(td, shots=11, pace_shots=10)
        view = {"probe": json.loads((out / "probe.json").read_text(encoding="utf-8")),
                "pace": json.loads((out / "pace_baseline.json").read_text(encoding="utf-8"))}
        d = hl._reverse_disk(out, view, {})
        check("镜数不一致 → bad", any("不是同一条片算出来的" in a["text"] for a in d["alerts"]),
              str(d["alerts"]))
        p = hl._precheck("reverse", out)
        check("镜数不一致 → partial", p["verdict"] == "partial", p["verdict"])

    with tempfile.TemporaryDirectory() as td:
        a = w(Path(td) / "a.mp4", "V")
        b = w(Path(td) / "b.mp4", "V")
        out = rev_dir(td, probe_src=str(a), pace_src=str(b))
        view = {"probe": json.loads((out / "probe.json").read_text(encoding="utf-8")),
                "pace": json.loads((out / "pace_baseline.json").read_text(encoding="utf-8"))}
        d = hl._reverse_disk(out, view, {})
        check("参考片不一致 → bad", any("参考片 ≠" in a["text"] for a in d["alerts"]), str(d["alerts"]))

    with tempfile.TemporaryDirectory() as td:
        out = rev_dir(td)
        (out / "probe.json").unlink()
        p = hl._precheck("reverse", out)
        check("只有画像没有 probe → partial", p["verdict"] == "partial", p["verdict"])
        view = {"probe": {}, "pace": json.loads((out / "pace_baseline.json").read_text(encoding="utf-8"))}
        d = hl._reverse_disk(out, view, {})
        check("孤证画像 → bad", any("孤证" in a["text"] for a in d["alerts"]), str(d["alerts"]))

    print("③ 空/坏输入不抛")
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "emptyrev"
        out.mkdir()
        d = hl._reverse_disk(out, {}, {})
        check("空目录两行全缺", all(i["state"] == "缺" for i in d["items"]), str(d["items"]))
        p = hl._precheck("reverse", out.with_name("nope"))
        check("不存在的拆片目录 → empty", p["verdict"] == "empty" and p["facts"] == [])
        check("空 lane 默认按口播", hl._precheck("", out)["lane"] == "talk")

    print("④ 前端/接口接线")
    html = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")
    js = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
    py = src_path("handlers_lanes.py").read_text(encoding="utf-8")
    sv = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
    check("口播表单有输出目录框", 'id="outDir"' in html)
    check("拆片表单有输出目录框", 'id="revOutDir"' in html)
    check("体检请求函数一处", js.count("const precheckLane = async") == 1)
    check("体检面板一处", js.count("const precheckPanel = (p, cardId") == 1)
    check("体检门一处", js.count("const precheckGate = async") == 1)
    check("口播提交走体检门", "precheckGate('talk'" in js)
    check("拆片提交走体检门", "precheckGate('reverse'" in js)
    check("payload 会带 output_dir（口播）", "payload.output_dir = od" in js)
    check("payload 会带 output_dir（拆片）", "payload.output_dir = od" in js and "withDir" in js)
    check("批量口播不许填目录", "批量提交不能填输出目录" in js)
    check("批量拆片不带目录", "reversePayload(srcs[i], false)" in js)
    check("拆片详情也渲染目录块", js.count("${diskBlock(d)}") == 2, str(js.count("${diskBlock(d)}")))
    check("体检接口已注册", "'/api/lanes/precheck'" in sv and "_h_get_lanes_precheck" in sv)
    check("接口拒绝未知支路", '不认识的支路' in py)
    # P23 起外面包了 _with_predict，所以看前缀而不是整串
    check("拆片详情返回 disk", '"disk": _with_predict(_reverse_disk' in py)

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
