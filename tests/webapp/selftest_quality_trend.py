# -*- coding: utf-8 -*-
"""跨 run 质量趋势页自测（webapp/quality_trend.py）。

为什么有这一页：⑩ 的分数原先只活在单次 run 里，「这版比上版稳吗」只能翻目录。
本自测锁住：
  [1] 只读产物：没有 ⑩ 的 run 标 qcDone=false，绝不拿 0 分冒充
  [2] 数据口径：平均分 / 及格线 / 连续性疑点占比 / 画幅 / 分辨率 / 投稿规格
  [3] 按时间排序、半成品目录不进趋势
  [4] 页面有 SVG 折线 + 表格，且文字结论与数据一致
  [5] 接线：/api/quality-trend、/trend、侧栏入口

跑法：python tests/webapp/selftest_quality_trend.py
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, WEBAPP  # noqa: E402

sys.path.insert(0, str(WEBAPP))

import quality_trend as qt  # noqa: E402

FAILS = []
OKS = []


def check(name, cond, detail=""):
    if cond:
        OKS.append(name)
        print("  ✓ %s" % name)
    else:
        FAILS.append(name)
        print("  ✗ %s%s" % (name, ("  —— " + detail) if detail else ""))


def _write(p, obj):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def _mkrun(root, name, created, frames=200, avg=30.0, pairs=90, issues=30,
           finals=2, spec_ok=None, aspect="9:16", notes=None, issues_n=0):
    d = root / name
    _write(d / "run.json", {"created_at": created, "config": {"default_episodes": 10}})
    if frames:
        _write(d / "qc-layers.json", {"summary": {
            "frames": frames, "avgScore": avg, "passLine": 60,
            "pairs": pairs, "pairsChecked": pairs, "pairsWithIssues": issues}})
    if aspect:
        _write(d / "storyboard" / "delivery-spec.json",
               {"episode_count": 10, "aspectRatio": aspect, "resolution": "720P",
                "title": "测试剧"})
    if spec_ok is not None:
        _write(d / "submission" / "submission.json",
               {"spec_ok": spec_ok, "issues": ["x"] * issues_n, "notes": notes or []})
    for i in range(1, finals + 1):
        f = d / "final" / ("E%02d_final.mp4" % i)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"0")


def main():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        _mkrun(root, "run-100-aaa", "2026-12-01 10:00:00", avg=20.0, issues=70, pairs=90)
        _mkrun(root, "run-200-bbb", "2026-12-05 10:00:00", avg=45.0, issues=10, pairs=80,
               aspect="16:9", spec_ok=True)
        _mkrun(root, "run-300-ccc", "2026-12-09 10:00:00", frames=0,
               spec_ok=False, issues_n=2, notes=["分辨率低于平台"])
        # 半成品：只有中间产物，没有 run.json / qc
        (root / "run-150-half").mkdir()
        (root / "run-150-half" / "frames").mkdir()
        (root / "not-a-run").mkdir()

        print("[1] 采集与口径")
        rows = qt.collect(root)
        check("半成品与无关目录不进趋势",
              [r["run"] for r in rows] == ["run-100-aaa", "run-200-bbb", "run-300-ccc"],
              str([r["run"] for r in rows]))
        check("按 created 排序", rows[0]["run"] == "run-100-aaa" and rows[-1]["run"] == "run-300-ccc")
        r0, r1, r2 = rows
        check("平均分读 summary", r0["avg"] == 20.0 and r1["avg"] == 45.0)
        check("疑点占比 = issues/pairs",
              r0["pairsRate"] == 77.8 and r1["pairsRate"] == 12.5,
              "%s / %s" % (r0["pairsRate"], r1["pairsRate"]))
        check("没跑 ⑩ 的 run 标 qcDone=false 且不给 0 分",
              r2["qcDone"] is False and r2["avg"] is None,
              "qcDone=%s avg=%s" % (r2["qcDone"], r2["avg"]))
        check("画幅/分辨率来自交付规格锁", r0["aspect"] == "9:16" and r0["resolution"] == "720P")
        check("成片集数按 final/ 实数", r0["finals"] == 2)
        check("投稿规格三态（通过/待处理/未打包）",
              r0["specOk"] is None and r1["specOk"] is True and r2["specOk"] is False)
        check("待处理项数与提示条数分别保留",
              r2["specIssues"] == 2 and r2["specNotes"] == 1)

        print("\n[2] 结论文字")
        t = qt._summary_text(rows)
        check("说明有几次 run、几次有 ⑩", "共 3 次 run" in t and "2 次有 ⑩ 检测" in t, t)
        check("给出从首到末的平均分变化", "20.0" in t and "45.0" in t and "+25.0" in t, t)
        check("空数据时如实说没检测", "还没有任何 run" in qt._summary_text([]))

        print("\n[3] 页面")
        out = root / "_trend"
        res = qt.build(root, out)
        idx = out / "index.html"
        check("index.html 落盘", idx.is_file())
        html = idx.read_text(encoding="utf-8")
        check("有两条 SVG 折线图", html.count("<svg") >= 2, str(html.count("<svg")))
        check("折线带及格线", "及格线 60" in html)
        check("表格逐 run 一行", html.count("<tr>") >= 4)
        check("未检测的 run 显示「未检测」而不是 0", "未检测" in html)
        check("画幅与投稿结论进表", "9:16" in html and "待处理" in html)
        check("没有数据时给出说明而不是空白图",
              "暂无数据" in qt._chart([], "avg", "平均分")
              or "暂无数据" in qt._chart([{"avg": None}], "avg", "平均分"))
        check("build() 返回检测次数", res.get("detected") == 2, str(res.get("detected")))

    print("\n[4] 接线")
    ssrc = (WEBAPP / "server.py").read_text(encoding="utf-8")
    check("GET /api/quality-trend 注册",
          "'/api/quality-trend', '_h_get_quality_trend'" in ssrc)
    check("POST /api/quality-trend 注册",
          "'/api/quality-trend', '_h_post_quality_trend'" in ssrc)
    check("/trend 页面路由注册", "'/trend', '_h_get_trend_page'" in ssrc)
    hsrc = (WEBAPP / "handlers_config.py").read_text(encoding="utf-8")
    check("handler 三个都在 mixin 里",
          "_h_get_quality_trend" in hsrc and "_h_post_quality_trend" in hsrc
          and "_h_get_trend_page" in hsrc)
    check("页面缺失时会先建一份", "if not p.is_file():" in hsrc and "_qt.build()" in hsrc)
    idxs = (WEBAPP / "static" / "index.html").read_text(encoding="utf-8")
    check("顶栏有质量趋势入口", 'id="trendBtn"' in idxs and "openQualityTrend(this)" in idxs)
    core = (WEBAPP / "static" / "core.js").read_text(encoding="utf-8")
    check("前端先 POST 再开新标签",
          "async function openQualityTrend" in core
          and "'/api/quality-trend', { method: 'POST' }" in core)

    print("\n" + "=" * 62)
    if FAILS:
        print("✗ 失败 %d 项 / 共 %d 项" % (len(FAILS), len(FAILS) + len(OKS)))
        for f in FAILS:
            print("   - %s" % f)
        return 1
    print("✓ 全部通过（%d 项）" % len(OKS))
    return 0


if __name__ == "__main__":
    sys.exit(main())
