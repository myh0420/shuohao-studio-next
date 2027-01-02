# -*- coding: utf-8 -*-
#!/usr/bin/env python3
"""P21 单测：口播详情「目录里有什么 · 这次用了什么」并排。

为什么单测这个：它把"盘上事实"和"快照记录"摆在一起，任何一边读错都会让详情说假话。
这里用临时目录造假产物，逐条钉住：
  - 6 行齐全、状态由 marks 决定（skip→沿用，ok→重算，没记录但有文件→—，没文件→缺）
  - brief 里写的是文件名与真实字节数（不是硬编码文案）
  - 产物残缺必须报出来：少图板 / 有图板没成片 / mp3 段数不够 / 稿子句数对不上 / 盘上成片被覆盖
  - 目录整个不存在也不抛（老任务、被清掉的目录）

直接跑：python tests/lanes/selftest_talk_disk.py
"""
from __future__ import annotations

import json
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "scripts"))

from _src import src_of, src_path    # noqa: E402  (P191 拆包后读碎片拼接)；P191 拆包后读碎片拼接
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


def make_dir(td, boards=2, clips=0, mp3=3, mp4=True, ass=True, narration=3):
    out = Path(td)
    w(out / "narration.json", json.dumps({"chars": 30, "sentences": [{}] * narration}))
    w(out / "voice.json", json.dumps({"total_sec": 12.1, "sentences": [{}] * mp3}))
    w(out / "shot_plan.json", json.dumps({"ar": "9:16", "min_shot": 4.5, "max_shot": 12.0}))
    w(out / "frames" / "frames.json", json.dumps({"mode": "pil", "frames": []}))
    for i in range(boards):
        w(out / "frames" / ("s%04d.png" % (i + 1)), "P" * 200)
    for i in range(clips):
        w(out / "frames" / "clips" / ("%03d.mp4" % (i + 1)), "C" * 400)
    for i in range(mp3):
        w(out / "voice" / ("s%04d.mp3" % (i + 1)), "M" * 100)
    w(out / "voice" / "full.m4a", "A" * 1024)
    if mp4:
        w(out / "final" / "E01.mp4", "V" * 2048)
    if ass:
        w(out / "final" / "E01.ass", "S" * 50)
    w(out / "talk_report.json", json.dumps({"ok": True, "metrics": {}}))
    return out


def view(shots=2, sentences=3, narration=3, mp4_bytes=2048, duration=12.1):
    return {
        "narration": {"count": narration, "chars": 30},
        "voice": {"total_sec": 12.1},
        "plan": {"ar": "9:16", "min_shot": 4.5, "max_shot": 12.0},
        "sentences": [{"i": i + 1} for i in range(sentences)],
        "shots": [{"id": "s%04d" % (i + 1)} for i in range(shots)],
        "checks": {"ok": True},
        "final": {"mp4_bytes": mp4_bytes, "duration": duration},
    }


ALL_OK_MARKS = {"t1": "skip", "t2": "skip", "t3": "skip", "t4": "skip",
                "t5": "skip", "t6": "ok"}


def main():
    print("① 正常目录：6 行、状态、brief")
    with tempfile.TemporaryDirectory() as td:
        out = make_dir(td)
        d = hl._talk_disk(out, view(), ALL_OK_MARKS)
        items = d["items"]
        check("6 行齐全", len(items) == 6, str([i["key"] for i in items]))
        check("顺序 t1→t6", [i["key"] for i in items] == ["t1", "t2", "t3", "t4", "t5", "t6"])
        check("中文标签", [i["label"] for i in items] ==
              ["口播稿", "语音轨", "图形编排", "图板", "成片", "质检"], str([i["label"] for i in items]))
        check("skip→沿用", items[0]["state"] == "沿用" and items[4]["state"] == "沿用")
        check("质检 ok→重算", items[5]["state"] == "重算", items[5]["state"])
        check("t1 brief 带文件名与句数", "narration.json" in items[0]["brief"]
              and "3 句" in items[0]["brief"], items[0]["brief"])
        check("t2 brief 带 mp3 段数与总长", "3 段 mp3" in items[1]["brief"]
              and "12.1s" in items[1]["brief"], items[1]["brief"])
        check("t3 brief 带镜数与画幅", "2 镜" in items[2]["brief"] and "9:16" in items[2]["brief"],
              items[2]["brief"])
        check("t4 brief 带图板张数", "2 张图板" in items[3]["brief"], items[3]["brief"])
        check("t5 brief 带成片大小与字幕", "final/E01.mp4" in items[4]["brief"]
              and "2KB" in items[4]["brief"] and "E01.ass" in items[4]["brief"], items[4]["brief"])
        check("没有告警时 alerts 为空", d["alerts"] == [], str(d["alerts"]))
        check("counts 记下盘上实际", d["counts"]["boards"] == 2 and d["counts"]["mp3"] == 3,
              str(d["counts"]))

    print("② 少一张图板 → bad")
    with tempfile.TemporaryDirectory() as td:
        out = make_dir(td, boards=1)
        d = hl._talk_disk(out, view(shots=2), ALL_OK_MARKS)
        bad = [a for a in d["alerts"] if a["level"] == "bad"]
        check("报出图板数量不符", any("图板 1 张 ≠ 编排 2 镜" in a["text"] for a in bad), str(d["alerts"]))
        check("图板那行 brief 也变成 1 张", "1 张图板" in d["items"][3]["brief"], d["items"][3]["brief"])

    print("③ 有图板没成片 → bad")
    with tempfile.TemporaryDirectory() as td:
        out = make_dir(td, mp4=False, ass=False)
        d = hl._talk_disk(out, view(mp4_bytes=0), ALL_OK_MARKS)
        check("成片行显示缺", d["items"][4]["state"] == "缺" and "缺 final/E01.mp4" in d["items"][4]["brief"],
              d["items"][4])
        check("报「有图板但没有成片」",
              any("有图板但没有 final/E01.mp4" in a["text"] for a in d["alerts"]), str(d["alerts"]))
        check("记着沿用但文件没了 → 报「记录和事实对不上」",
              any("记的是沿用，盘上却没有对应产物" in a["text"] for a in d["alerts"]),
              str(d["alerts"]))

    print("④ 语音段数 / 稿子句数对不上 → warn")
    with tempfile.TemporaryDirectory() as td:
        out = make_dir(td, mp3=2)
        d = hl._talk_disk(out, view(sentences=3, narration=3), ALL_OK_MARKS)
        txt = " ".join(a["text"] for a in d["alerts"])
        check("报 mp3 段数不够", "voice/ 只有 2 段 mp3" in txt, txt)
        d2 = hl._talk_disk(out, view(sentences=4, narration=3), ALL_OK_MARKS)
        check("报稿子句数对不上",
              any("语音轨 4 句 ≠ 口播稿 3 句" in a["text"] for a in d2["alerts"]), str(d2["alerts"]))

    print("⑤ 盘上成片被后来的运行覆盖 → warn")
    with tempfile.TemporaryDirectory() as td:
        out = make_dir(td)
        d = hl._talk_disk(out, view(mp4_bytes=9999), ALL_OK_MARKS)
        hit = [a for a in d["alerts"] if "已被后来的运行覆盖" in a["text"]]
        check("报覆盖", len(hit) == 1, str(d["alerts"]))
        check("覆盖是 warn 不是 bad", hit and hit[0]["level"] == "warn")
        check("成片那行仍用这次记的数（2KB→10KB 里的记录值）",
              "10KB" in d["items"][4]["brief"], d["items"][4]["brief"])

    print("⑥ 片段数与图板数不符 → warn")
    with tempfile.TemporaryDirectory() as td:
        out = make_dir(td, boards=2, clips=1)
        d = hl._talk_disk(out, view(shots=2), ALL_OK_MARKS)
        check("报片段数不符",
              any("帧片段 1 个 ≠ 图板 2 张" in a["text"] for a in d["alerts"]), str(d["alerts"]))
        check("brief 里也写了片段数", "1 个片段" in d["items"][3]["brief"], d["items"][3]["brief"])

    print("⑦ 空目录 / 没有 marks 也不抛")
    with tempfile.TemporaryDirectory() as td:
        empty = Path(td) / "nothing"
        d = hl._talk_disk(empty, {}, {})
        check("6 行仍在", len(d["items"]) == 6)
        check("全部显示缺", all(i["state"] == "缺" for i in d["items"]),
              str([i["state"] for i in d["items"]]))
        check("成片行说明 T5 没合成完", "T5 没合成完" in d["items"][4]["brief"], d["items"][4]["brief"])
        check("空目录不抛、counts 全 0", d["counts"]["boards"] == 0 and d["counts"]["mp3"] == 0)

    print("⑧ html 通道 / 状态口径")
    with tempfile.TemporaryDirectory() as td:
        out = make_dir(td, boards=0)
        for i in range(5):
            w(out / "frames" / "html" / ("%05d.jpg" % (i + 1)), "J" * 100)
        d = hl._talk_disk(out, view(shots=2), {"t4": "warn"})
        check("html 帧数进 brief", "5 帧（html 通道）" in d["items"][3]["brief"], d["items"][3]["brief"])
        check("warn 记成「重算」而不是「沿用」", d["items"][3]["state"] == "重算", d["items"][3]["state"])
        d2 = hl._talk_disk(out, view(shots=2), {})
        check("没记状态但有文件 → —", d2["items"][0]["state"] == "—", d2["items"][0]["state"])
        # P28：error 是有记录、且记录说这一步没成——不能再画「—」把失败吞掉
        d3 = hl._talk_disk(out, view(shots=2), {"t1": "error"})
        check("记成 error 但文件在 → 失败", d3["items"][0]["state"] == "失败", d3["items"][0]["state"])

    print("⑨ 前端接线：判据可展开 + 并排块只插在口播详情")
    js = src_of("static/lanes.js")
    check("reuseBlock 带 details/summary", "<details" in js and "为什么跳过这 ${items.length} 步？（判据）" in js)
    check("空 note 有兜底文案", "这一步没记下原因" in js)
    check("diskBlock 定义一处", js.count("const diskBlock = (d) =>") == 1)
    # P22 起拆片侧也放同一块，所以是两处（口播 + 拆片）
    check("diskBlock 渲染调用两处（口播 + 拆片）", js.count("${diskBlock(d)}") == 2,
          str(js.count("${diskBlock(d)}")))
    # P192：缩进不断言（平铺把这处从 10 空格变成 0），只锁「两句相邻、中间只有换行与缩进」。
    check("调用点紧跟口播 reuseBlock",
          re.search(r"\$\{reuseBlock\(d\.reuse\)\}\n\s*\$\{diskBlock\(d\)\}", js) is not None)
    py = src_path("handlers_lanes.py").read_text(encoding="utf-8")
    # P23 起 disk 外面包了一层 _with_predict（目录块要带「照上次再跑会怎样」）。
    # P166：那一层从明细里拆走了 —— 它要起 ffprobe 验片（本机 1.6s/次、一次算三项），
    # 把明细拖到 20–36 秒，而页面上它只是 diskBlock 里一行字。现在改走
    # GET /api/job/<id>/predict，明细只返回目录块本身。
    check("口播详情带 disk 字段（不再内联 predict）",
          py.count('"disk": _talk_disk(out_dir, view, marks),') == 1)
    check("predict 单独一条接口", "def _h_get_job_predict(self, ctx):" in py
          and "'^/api/job/([^/]+)/predict$'" in (ROOT / "webapp" / "server.py").read_text(encoding="utf-8"))
    # P170 之后 handlers_lanes 里多了盘账统计用的 "disk" 键（{"mem","disk","live"}），
    # 按裸词计数已经没有意义；改成按语义查：diskBlock 只挂在口播与拆片两处。
    check("列表行上挂 disk 块的只有口播与拆片两处",
          py.count('"disk": _talk_disk(') == 1
          and py.count('"disk": _with_predict(_reverse_disk(') == 1)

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
