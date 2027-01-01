#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""quality_trend.py — 跨 run 的质量趋势（⑩ 漂移检测分数 + 连续性疑点 + 交付规格）。

为什么要有这个页面（2026-12-18）
--------------------------------
⑩ 每跑一次 run 都留一份 `qc-layers.json`，里面 summary 有平均分、及格线、
相邻帧成对检查里有疑点的对数。但这些数字**只活在单次 run 里**：想回答
「这版是不是比上一版稳」「换了画风/模型之后漂移变多还是变少」「9:16 那版
是否比横屏更差」，只能一个目录一个目录去翻。

这里把 `output/run-*` 全部扫一遍，抽出一条时间线：
    · 平均分（四层验收 0–100，60 为及格线）
    · 连续性疑点占比（pairsWithIssues / pairsChecked）
    · 帧数、集数、画幅、分辨率、成片集数、投稿规格是否通过

只读产物、不做任何推断：没有 qc 的 run 就标「未检测」，不拿 0 分冒充。

用法：
    python webapp/quality_trend.py                 # 生成 output/_trend/index.html
    python webapp/quality_trend.py --json          # 只打印数据
"""
from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path

import lane_scope  # P80：支路口径的唯一入口

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent
OUTPUT_ROOT = PROJECT_ROOT / "output"
TREND_DIR = OUTPUT_ROOT / "_trend"
PASS_LINE = 60.0


def _read_json(p):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return None


def _created(run_dir, run_json):
    """时间戳：优先 run.json 的 created_at，其次目录 mtime。"""
    c = str((run_json or {}).get("created_at") or "").strip()
    if c:
        return c
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S",
                             time.localtime(run_dir.stat().st_mtime))
    except Exception:
        return ""


def _game(run_dir):
    sub = _read_json(run_dir / "submission" / "submission.json") or {}
    ok = sub.get("spec_ok")
    return (None if ok is None else bool(ok),
            len(sub.get("issues") or []), len(sub.get("notes") or []))


def _lane_of(run_dir):
    """这一跑属于哪个支路。只读产物，不查库。

    支路 runner 会往 run 目录里落一个 `.lane`（talk / reverse / cut / persona），
    剧情短剧主链不落这个文件 —— 所以"有 .lane 且不是 drama"就一定是支路 run。
    趋势图量的是 ⑩ 漂移（分镜连续性），支路根本没有 ⑩，混进来只会是
    一串"没有分数"的空行，把曲线挤扁。P80：归一化交给 lane_scope.lane_of，
    本文件不自己写 strip/lower/缺省值。
    """
    p = Path(run_dir) / ".lane"
    try:
        if p.is_file():
            v = p.read_text(encoding="utf-8", errors="replace").strip().lower()
            return lane_scope.lane_of({"lane": v}) if v else "unknown"
    except Exception:
        pass
    return lane_scope.LANE_DRAMA


def collect(output_root=None):
    """扫描 output/run-*，返回按时间排序的趋势行。只读产物，不臆造。"""
    root = Path(output_root or OUTPUT_ROOT)
    rows = []
    for d in sorted(root.glob("run-*")):
        if not d.is_dir():
            continue
        if not lane_scope.allows("trend", {"lane": _lane_of(d)}):
            continue        # P79：支路 run 没有 ⑩ 分数，不进趋势（P80：口径问 lane_scope）
        qc = _read_json(d / "qc-layers.json")
        run = _read_json(d / "run.json")
        spec = _read_json(d / "storyboard" / "delivery-spec.json") or {}
        if not qc and not run:
            continue        # 只有中间产物的半成品目录不进趋势
        s = (qc or {}).get("summary") or {}
        cfg = (run or {}).get("config") or {}
        frames = s.get("frames")
        avg = s.get("avgScore")
        pairs = s.get("pairsChecked") or s.get("pairs") or 0
        issues = s.get("pairsWithIssues") or 0
        finals = 0
        try:
            finals = len(list((d / "final").glob("E*_final.mp4")))
        except Exception:
            finals = 0
        spec_ok, n_issues, n_notes = _game(d)
        rows.append({
            "run": d.name,
            "created": _created(d, run),
            "title": str((run or {}).get("seed") or "").strip()
                     or str(spec.get("title") or "").strip(),
            "episodes": spec.get("episode_count") or cfg.get("default_episodes"),
            "frames": frames,
            "avg": avg,
            "passLine": s.get("passLine") or PASS_LINE,
            "pairs": pairs,
            "pairsIssues": issues,
            "pairsRate": (round(issues * 100.0 / pairs, 1) if pairs else None),
            "aspect": spec.get("aspectRatio") or cfg.get("aspect_ratio") or "",
            "resolution": spec.get("resolution") or cfg.get("default_resolution") or "",
            "finals": finals,
            "specOk": spec_ok,
            "specIssues": n_issues,
            "specNotes": n_notes,
            "qcDone": bool(frames),
        })
    rows.sort(key=lambda r: (r["created"], r["run"]))
    return rows


def _summary_text(rows):
    done = [r for r in rows if r["qcDone"] and r["avg"] is not None]
    if not done:
        return "还没有任何 run 跑过 ⑩ 漂移检测，趋势无从谈起。"
    first, last = done[0], done[-1]
    delta = last["avg"] - first["avg"]
    trend = "上升" if delta > 0.5 else ("下降" if delta < -0.5 else "基本持平")
    return ("共 %d 次 run，其中 %d 次有 ⑩ 检测。平均分从 %.1f（%s）到 %.1f（%s），%s %+.1f 分；"
            "最近一次连续性疑点 %s。"
            % (len(rows), len(done), first["avg"], first["run"][-8:], last["avg"],
               last["run"][-8:], trend, delta,
               ("%.1f%%（%d/%d 对）" % (last["pairsRate"], last["pairsIssues"], last["pairs"]))
               if last["pairsRate"] is not None else "未检查"))


def _chart(rows, key, title, unit="", height=150, color="#ff6a3d", pass_line=None,
           maxv=None):
    """极简 SVG 折线图：横轴 run 顺序，纵轴 0..maxv。无数据时给一句说明。"""
    pts = [(i, r[key]) for i, r in enumerate(rows) if r.get(key) is not None]
    if not pts:
        return ('<div class="empty">%s：暂无数据（该指标只在 ⑩ 跑过之后才有）</div>' % title)
    W, H, PL, PR, PT, PB = 760, height, 42, 14, 16, 26
    top = float(maxv or max(v for _, v in pts) or 1)
    top = top * 1.15 if top else 1
    iw, ih = W - PL - PR, H - PT - PB
    step = iw / float(max(len(rows) - 1, 1))

    def xy(i, v):
        return PL + i * step, PT + ih - (float(v) / top) * ih

    poly = " ".join("%.1f,%.1f" % xy(i, v) for i, v in pts)
    grid = []
    for g in range(0, 5):
        v = top * g / 4.0
        y = PT + ih - (v / top) * ih
        grid.append('<line x1="%d" y1="%.1f" x2="%d" y2="%.1f" stroke="#222a38"/>'
                    % (PL, y, W - PR, y))
        grid.append('<text x="%d" y="%.1f" fill="#5c6a7e" font-size="10" text-anchor="end">%s%s</text>'
                    % (PL - 6, y + 3, ("%.0f" % v), unit))
    pl = ""
    if pass_line:
        _, py = xy(0, pass_line)
        pl = ('<line x1="%d" y1="%.1f" x2="%d" y2="%.1f" stroke="#ffb454" '
              'stroke-dasharray="4 4"/><text x="%d" y="%.1f" fill="#ffb454" font-size="10">'
              '及格线 %s</text>' % (PL, py, W - PR, py, PL + 4, py - 4, pass_line))
    dots = "".join('<circle cx="%.1f" cy="%.1f" r="3.2" fill="%s"><title>%s：%s%s</title></circle>'
                   % (xy(i, v)[0], xy(i, v)[1], color, rows[i]["run"], v, unit)
                   for i, v in pts)
    return ('<svg viewBox="0 0 %d %d" width="100%%" height="%d" role="img">%s%s'
            '<polyline fill="none" stroke="%s" stroke-width="2" points="%s"/>%s</svg>'
            % (W, H, H, "".join(grid), pl, color, poly, dots))


def _table(rows):
    head = ("<tr><th>时间</th><th>run</th><th>集数</th><th>帧数</th><th>平均分</th>"
            "<th>疑点占比</th><th>画幅</th><th>分辨率</th><th>成片</th><th>投稿规格</th></tr>")
    body = []
    for r in rows:
        avg = "%.1f" % r["avg"] if r["avg"] is not None else "未检测"
        cls = ""
        if r["avg"] is not None:
            cls = "bad" if r["avg"] < (r["passLine"] or PASS_LINE) else "good"
        rate = ("%.1f%%" % r["pairsRate"]) if r["pairsRate"] is not None else "—"
        spec = ("通过" if r["specOk"] else ("%d 项待处理" % r["specIssues"])
                if r["specOk"] is not None else "未打包")
        spec_cls = "good" if r["specOk"] else ("bad" if r["specOk"] is False else "")
        body.append(
            "<tr><td>%s</td><td class='mono'>%s</td><td>%s</td>"
            "<td>%s</td><td class='%s'>%s</td><td>%s</td><td>%s</td><td>%s</td>"
            "<td>%s</td><td class='%s'>%s</td></tr>"
            % (r["created"] or "—", r["run"], r["episodes"] or "—",
               r["frames"] if r["frames"] is not None else "—",
               cls, avg, rate, r["aspect"] or "—", r["resolution"] or "—",
               ("%d 集" % r["finals"]) if r["finals"] else "—", spec_cls, spec))
    return "<table><thead>%s</thead><tbody>%s</tbody></table>" % (head, "".join(body))


_TPL = """<!doctype html><html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>质量趋势 · shuohao-studio</title>
<style>
:root{--bg:#0b0d11;--card:#141821;--line:#222a38;--fg:#e6ebf3;--dim:#8b97a8;
--accent:#ff6a3d;--good:#4ade80;--bad:#f87171;--warn:#ffb454}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);
font:14px/1.65 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
header{padding:26px 30px 16px;border-bottom:1px solid var(--line)}
h1{margin:0 0 6px;font-size:21px;letter-spacing:.2px}
.sub{color:var(--dim);font-size:13px}
main{padding:20px 30px 46px;display:grid;gap:18px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px 18px}
.card h2{margin:0 0 10px;font-size:15px;font-weight:600;color:#cfd8e6}
.empty{color:var(--dim);font-size:13px;padding:8px 0}
table{width:100%;border-collapse:collapse;font-size:12.5px}
th,td{padding:7px 8px;border-bottom:1px solid var(--line);text-align:left;white-space:nowrap}
th{color:var(--dim);font-weight:500}
tr:hover td{background:#182031}
.mono{font-family:ui-monospace,Consolas,monospace;color:#9fb0c6}
.good{color:var(--good)}.bad{color:var(--bad)}
footer{color:var(--dim);font-size:12px;padding:0 30px 30px}
a{color:var(--accent);text-decoration:none}
</style></head><body>
<header><h1>质量趋势 · 跨 run</h1>
<div class="sub">__SUM__</div></header>
<main>
  <div class="card"><h2>⑩ 四层验收平均分（0–100）</h2>__C1__</div>
  <div class="card"><h2>相邻帧连续性疑点占比（%）</h2>__C2__</div>
  <div class="card"><h2>逐次 run</h2>__T__</div>
</main>
<footer>生成于 __AT__ · 只读 output/run-*/qc-layers.json 与 run.json，未做任何推断；
共 __N__ 次 run。返回 <a href="/">工作台</a></footer>
</body></html>"""


def build(output_root=None, out_dir=None):
    rows = collect(output_root)
    out = Path(out_dir or (Path(output_root or OUTPUT_ROOT) / "_trend"))
    out.mkdir(parents=True, exist_ok=True)
    html = (_TPL.replace("__SUM__", _summary_text(rows))
            .replace("__C1__", _chart(rows, "avg", "平均分", maxv=100,
                                      pass_line=PASS_LINE))
            .replace("__C2__", _chart(rows, "pairsRate", "疑点占比", unit="%",
                                      color="#8fc6f0", maxv=100))
            .replace("__T__", _table(rows))
            .replace("__AT__", time.strftime("%Y-%m-%d %H:%M:%S"))
            .replace("__N__", str(len(rows))))
    p = out / "index.html"
    p.write_text(html, encoding="utf-8")
    return {"ok": True, "path": str(p), "rows": rows,
            "detected": len([r for r in rows if r["qcDone"]]),
            "msg": "质量趋势已生成（%d 次 run）" % len(rows)}


def main(argv=None):
    ap = argparse.ArgumentParser(description="跨 run 质量趋势页")
    ap.add_argument("--json", action="store_true", help="只打印数据，不生成页面")
    a = ap.parse_args(argv)
    if a.json:
        print(json.dumps(collect(), ensure_ascii=False, indent=2))
        return 0
    r = build()
    print("[trend] %s → %s" % (r["msg"], r["path"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
