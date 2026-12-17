#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""成片交付页自测（2026-12-17）

锁 6 件事：
  A. 从 board.json 读出集数/段数/总时长/画幅；
  B. 成片优先于合集，缺整集时按段列出（含缺段标记）；
  C. 相对路径：HTML 里的 src 不出现绝对盘符，整目录搬走不失效；
  D. 规格核验：画幅与时长偏差能报出来（用假 probe 注入，不依赖 ffprobe）；
  E. 交付清单计数正确（成片/合集/分段/关键帧）；
  F. 空 run 不炸：只出「没有分集数据」。
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, WEBAPP  # noqa: E402
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(WEBAPP))

import delivery_page as DP  # noqa: E402

PASS = 0
FAIL = 0


def check(cond, label):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print("FAIL:", label)


def make_run(td):
    run = Path(td)
    sb = run / "storyboard"
    sb.mkdir(parents=True)
    board = {"source": "平安如意渡仙途", "aspectRatio": "16:9", "promptLang": "zh",
             "episodes": [
                 {"ep": 1, "segments": [
                     {"id": "E01-01", "seconds": 5}, {"id": "E01-02", "seconds": 5}]},
                 {"ep": 2, "segments": [{"id": "E02-01", "seconds": 9}]},
                 {"ep": 3, "segments": [{"id": "E03-01", "seconds": 4},
                                        {"id": "E03-02", "seconds": 4}]},
             ]}
    (sb / "board.json").write_text(json.dumps(board, ensure_ascii=False), encoding="utf-8")
    (run / "frames" / "E01").mkdir(parents=True)
    (run / "frames" / "E01" / "manifest.json").write_text(
        json.dumps({"E01-01-c1": {}, "E01-02-c1": {}}), encoding="utf-8")
    (run / "frames" / "E01-01.mp4").write_bytes(b"x")
    (run / "frames" / "E01-02.mp4").write_bytes(b"x")
    (run / "frames" / "E03-01.mp4").write_bytes(b"x")
    (run / "frames" / "E01-01-c1.png").write_bytes(b"x")
    (run / "final").mkdir()
    (run / "final" / "E01_final.mp4").write_bytes(b"x")
    (run / "final" / "E01_final.srt").write_text("1\n", encoding="utf-8")
    (run / "frames" / "episodes").mkdir()
    (run / "frames" / "episodes" / "E02.mp4").write_bytes(b"x")
    return run


with tempfile.TemporaryDirectory() as td:
    run = make_run(td)
    data = DP.collect(run)
    check(data["spec"]["episodes"] == 3 and data["spec"]["segments"] == 5, "集数/段数")
    check(abs(data["spec"]["seconds"] - 27) < 0.01, "总时长 = 分镜合计")
    check(data["spec"]["aspectRatio"] == "16:9", "画幅")
    e1, e2, e3 = data["episodes"]
    check(e1["video"] and e1["video"].name == "E01_final.mp4", "成片优先")
    check(e1["video_kind"] == "成片", "标记为成片")
    check(e2["video_kind"] == "合集", "回退合集")
    check(e1["subtitle"] is not None, "字幕链接")
    check(e1["poster"] is not None, "封面取首镜关键帧")
    check(len(e3["segments"]) == 2 and e3["video"] is None, "无整集时 video 为空")

    # 假 probe：E01 画幅 4:3 且时长差 5s → 应报两项；E02 正常
    DP.probe = lambda p: ({"width": 960, "height": 720, "duration": 15.0}
                          if str(p).endswith("E01_final.mp4")
                          else {"width": 1280, "height": 720, "duration": 9.0})
    data2 = DP.collect(run)
    issues = DP._spec_check(data2["episodes"], data2["spec"])
    kinds = sorted(i[1] for i in issues)
    check(kinds == ["时长", "画幅"], "画幅与时长差异都报出")

    res = DP.render(run)
    html = Path(res["path"]).read_text(encoding="utf-8")
    check("平安如意渡仙途" in html and "成片交付" in html, "标题与页头")
    check("E:/" not in html and "E:\\" not in html, "相对路径，无绝对盘符")
    check('src="final/E01_final.mp4"' in html, "成片 src 相对")
    check("分段预览（1/2 段已出）" in html, "缺整集按段列出")
    check("该段视频未生成" in html, "缺段明写，不静默")
    check("E01_final.srt" in html, "字幕下载")
    check("规格核验" in html, "规格核验面板")
    check(str(res["counts"]["final"]) == "1" and res["counts"]["segments"] == 3,
          "交付清单计数")

with tempfile.TemporaryDirectory() as td:
    res = DP.render(Path(td))
    html = Path(res["path"]).read_text(encoding="utf-8")
    check("没有分集数据" in html, "空 run 不炸")

print("\n%d 通过 / %d 失败" % (PASS, FAIL))
sys.exit(0 if FAIL == 0 else 1)
