#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""talk HTML 场景渲染的纯函数单测（不需要 Chrome / playwright / ffmpeg）。

覆盖：
  * build_data 的字段映射（board → 大字 / 数字 / 副行 / 百分比 / 竖屏标记）；
  * _cn_to_int 与 _percent_of 的中文数字解析（数据卡量表的前提）；
  * build_html 的自包含性（DATA 内联、字体常量替换、不留占位符）；
  * frames.json 的 mode 约定（T5 靠它决定走 concat 还是 image sequence）。

直接跑：  python tests/test_talk_render_html.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of  # noqa: E402  P185：talk.py 已拆成 9 个模块
sys.path.insert(0, str(ROOT / "scripts"))

import talk_core as tc          # noqa: E402
import talk_render_html as trh  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    if cond:
        print("  ok   %s" % name)
    else:
        FAILS.append("%s %s" % (name, detail))
        print("  FAIL %s %s" % (name, detail))


SAMPLE = (
    "二〇一六年冬天，城西那间录音棚里只留了一台老式卡座。"
    "那不是配音演员的声音，现场也没有第三个人。"
    "我们对比了三段频谱，重合度只有百分之四十七。"
    "「他说话的时候，喉咙里像卡着一粒沙子。」鉴定人这样描述。"
)


def make_plan(ar="16:9"):
    sents = tc.split_sentences(SAMPLE)
    voice = {"sentences": [{"i": i + 1, "text": s, "start": i * 5.0, "end": (i + 1) * 5.0}
                           for i, s in enumerate(sents)],
             "total_sec": len(sents) * 5.0}
    plan = tc.plan_shots(voice, ar=ar)
    return plan, voice


def test_cn_numbers():
    print("[中文数字]")
    check("四十七=47", trh._cn_to_int("四十七") == 47)
    check("一百零五=105", trh._cn_to_int("一百零五") == 105)
    check("十八=18", trh._cn_to_int("十八") == 18)
    check("47=47", trh._cn_to_int("47") == 47)
    check("乱码返回 None", trh._cn_to_int("四十七点五") is None)
    check("百分之四十七→47", trh._percent_of("重合度只有百分之四十七。") == 47)
    check("47%→47", trh._percent_of("重合度 47% 上下") == 47)
    check("没有百分比→None", trh._percent_of("现场也没有第三个人") is None)


def test_build_data():
    print("[build_data]")
    plan, voice = make_plan()
    style = trh._load_style(ROOT / "webapp" / "lanes" / "styles_talk.json", "mystery-dossier")
    data = trh.build_data(plan, voice, style, (1920, 1080), 30)
    check("镜头数一致", len(data["shots"]) == len(plan["shots"]))
    check("横屏 portrait=False", data["portrait"] is False)
    check("总时长继承 plan", abs(data["total"] - float(plan["total_sec"])) < 0.01)
    check("样式只带颜色键", all(k in style for k in ("bg", "fg", "accent")))

    data9, = (trh.build_data(plan, voice, style, (1080, 1920), 30),)
    check("竖屏 portrait=True", data9["portrait"] is True)

    b = {s["board"]: s for s in data["shots"]}
    check("有数据卡", "data-card" in b)
    d = b["data-card"]
    check("数据卡带数字", bool(d["num"]), d["num"])
    check("数据卡带百分比", d["pct"] == 47, str(d["pct"]))
    check("数据卡副行不含数字", "百分之" not in (d["cap"] or ""), d["cap"])
    check("镜头时间是数字", all(isinstance(s["t0"], float) and isinstance(s["t1"], float)
                          for s in data["shots"]))
    check("镜头首尾相接", all(abs(data["shots"][i]["t1"] - data["shots"][i + 1]["t0"]) < 1e-6
                        for i in range(len(data["shots"]) - 1)))
    check("label 是中文命题名", all(s["label"] for s in data["shots"]))


def test_build_html():
    print("[build_html]")
    plan, voice = make_plan()
    style = trh._load_style("", "mystery-dossier")
    data = trh.build_data(plan, voice, style, (1920, 1080), 30)
    with tempfile.TemporaryDirectory() as td:
        p = trh.build_html(Path(td) / "scene.html", data)
        html = p.read_text(encoding="utf-8")
        check("文件已写", p.is_file() and p.stat().st_size > 4000)
        check("无 __DATA__ 占位", "__DATA__" not in html)
        check("无字体占位", "__FONT_HEAD__" not in html and "__FONT_SANS__" not in html)
        check("暴露 drawAt", "window.drawAt = drawAt" in html)
        # P163 起内联了第三方库（three.min.js），它自带 XML 命名空间字符串
        # （createElementNS 的 http://www.w3.org/1999/xhtml）与两条文档链接注释，
        # 这些都不是网络请求。所以这里查的是「真的会去拉资源」的写法，不是全文查 http。
        no_remote = [
            "src=\"http", "src='http", "href=\"http", "href='http",
            "url(http", "@import", "url('http", "url(\"http",
        ]
        check("无外链资源",
              not any(k in html for k in no_remote),
              str([k for k in no_remote if k in html]))
        check("数据真的内联", '"board"' in html and "mystery-dossier" not in html)
        # 内联的 JSON 必须能被解析回来（脚本注入坏字符会让整页白屏）
        i, j = html.find("const D = "), html.find(";\nconst W")
        blob = html[i + len("const D = "):j]
        try:
            back = json.loads(blob)
            ok = len(back.get("shots") or []) == len(data["shots"])
        except Exception as e:
            ok = False
            print("     parse err:", e)
        check("内联 JSON 可解析", ok)


def test_meta_contract():
    print("[frames.json 约定]")
    # T5 只看 mode/ext/count 三个键；改名字会让 html 通道静默退回"没有图板"
    src = (ROOT / "scripts" / "talk_render_html.py").read_text(encoding="utf-8")
    for key in ('"mode": "html"', '"ext": ext', '"count":'):
        check("产出含 %s" % key.strip('"'), key in src)
    t5 = src_of("lanes/talk.py")
    check("T5 识别 mode==html", 'meta.get("mode") == "html"' in t5)
    check("T5 走 image sequence", "frames/html/%05d." in t5)
    check("T4 有 talk_render 开关", '"talk_render"' in t5)


def test_compare_split():
    print("[对照板 A/B 拆分]")
    a, b = trh._compare_split("这不是配音演员的声音，而是另一个人补录的。")
    check("抽出 A", a == "配音演员的声音", a)
    check("抽出 B", b == "另一个人补录的", b)
    a2, b2 = trh._compare_split("相比同一个人，反而更像陌生人。")
    check("没有「不是…而是」→ 空", (a2, b2) == ("", ""), "%r %r" % (a2, b2))
    a3, b3 = trh._compare_split("")
    check("空串不崩", (a3, b3) == ("", ""))
    plan, voice = make_plan()
    style = trh._load_style("", "mystery-dossier")
    data = trh.build_data(plan, voice, style, (1080, 1920), 30)
    cmp_shots = [s for s in data["shots"] if s["board"] == "compare-panel"]
    check("build_data 也拆了 A/B", all(("ca" in s and "cb" in s) for s in cmp_shots))


def test_extractors():
    print("[流程 / 动线 / 指标 提取]")
    check("先…再…然后 拆步骤",
          trh._flow_steps("先倒带，再定位到第四分十二秒，然后放大波形。")
          == ["倒带", "定位到第四分十二秒", "放大波形"],
          str(trh._flow_steps("先倒带，再定位到第四分十二秒，然后放大波形。")))
    check("只有一步 → 空（交给论点板）", trh._flow_steps("他把磁带倒回去。") == [])
    check("步骤词也算分隔", len(trh._flow_steps("步骤一，把磁带倒回起点；步骤二，把音量拉平。")) >= 2)
    pl = trh._route_places("从门口到走廊尽头，再到楼下的车库。")
    check("从…到…拆地点", pl[:2] == ["门口", "走廊尽头"] and len(pl) >= 3, str(pl))
    check("没有两处地点 → 空", trh._route_places("他在录音棚里坐了一夜。") == [])
    check("多个数取出来",
          trh._stat_items("他花了三年，试了两百多次，最后才定下这台机器。")
          == ["三年", "两百多次"], str(trh._stat_items("他花了三年，试了两百多次，最后才定下这台机器。")))
    check("单个百分数只要一个", trh._stat_items("重合度只有百分之四十七。") == ["百分之四十七"])
    # build_data 必须把这些字段铺平成数组，前端不做二次解析
    plan, voice = make_plan()
    style = trh._load_style("", "mystery-dossier")
    data = trh.build_data(plan, voice, style, (1080, 1920), 30)
    keys = ("steps", "places", "stats")
    check("每镜都带三个新字段", all(all(k in s for k in keys) for s in data["shots"]))


def test_boards():
    print("[多板覆盖]")
    import scene_gallery as sg
    boards = [b for b, _, _ in sg.BOARDS]
    check("12 类板都有一镜", len(boards) == 12 and len(set(boards)) == 12, str(len(boards)))
    # manifest 才是图板的登记处：加了文件忘了登记，就等于这一类板在页面上根本不存在
    man = trh.scene_manifest()
    ids = [b["id"] for b in man["boards"]]
    # P163 起 manifest 里多了一行片头（three-intro）：它不是「一类内容板」，
    # scene_gallery 不拿它当样本。所以这里判的是「12 类板全都登记了」，
    # 而不是「两边一模一样」——否则每加一个非内容板型都要改样本清单。
    check("manifest 覆盖全部板型", set(boards) <= set(ids), str(sorted(set(boards) - set(ids))))
    check("片头板也登记了", "three-intro" in ids, str(sorted(ids)))
    files = [b["file"] for b in man["boards"]]
    check("manifest 无重复文件", len(files) == len(set(files)))
    check("boot 排在最后",
          [f.name for f in trh.scene_files()][-1] == "boot.js",
          str(trh.scene_files()[-1]))
    # classify_prop 已补 timeline / flow / route / metrics；但"单点时刻"仍不进时间轴，
    # 所以一览表依旧显式指定 board，保证每一类板永远有回归样本。
    sys.path.insert(0, str(ROOT / "scripts"))
    import talk_core as tc
    props = {tc.classify_prop(t, i + 1) for i, (_, _, t) in enumerate(sg.BOARDS)}
    check("timeline 已进自动分类", "timeline" in props, sorted(props))
    check("flow/route/metrics 已进自动分类",
          {"flow", "route", "metrics"} <= props, sorted(props))
    check("单点时刻不冒充时间轴", tc.classify_prop("凌晨四点。", 3) == "claim")

    # 标题排版：九/十二板里最容易翻车的是"末行孤儿"——wrapText 只按宽度贪心折行，
    # 「从门口到走廊尽头，再到楼下的车 / 库」就把最后一个字甩到第二行（9:16 实测）。
    # 视觉问题没法在 Python 侧断言，能锁的是"该用 fitHead 的板确实用了"。
    core_src = (trh.SCENES_DIR / "core.js").read_text(encoding="utf-8")
    check("core.js 提供 fitHead", "function fitHead(" in core_src)
    check("core.js 提供 balancedLines", "function balancedLines(" in core_src)
    check("fitHead 有孤儿行判据（末行 ≥ 最宽行 35%）", "* 0.35" in core_src)
    for bid in ("route-map", "flow-steps", "stat-grid"):
        src = (trh.SCENES_DIR / "boards" / (bid + ".js")).read_text(encoding="utf-8")
        check("%s 用 fitHead 排标题" % bid, "fitHead(" in src and "slice(0, 2)" not in src)

    plan, voice = sg.build_plan("9:16")
    check("一览表 plan 锚点齐", len(plan["shots"]) == 12
          and plan["shots"][-1]["out"] == plan["total_sec"])
    check("一览表 voice 同步", len(voice["sentences"]) == 12
          and voice["total_sec"] == plan["total_sec"])


if __name__ == "__main__":
    test_cn_numbers()
    test_compare_split()
    test_build_data()
    test_build_html()
    test_meta_contract()
    test_extractors()
    test_boards()
    print()
    if FAILS:
        print("FAILED %d:" % len(FAILS))
        for f in FAILS:
            print("  -", f)
        sys.exit(1)
    print("ALL PASS")
