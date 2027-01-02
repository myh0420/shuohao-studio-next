# -*- coding: utf-8 -*-
"""P98 单测：续渲省帧 · 采样表留档 · 账记人 · 账给 JSON · 门总览图。

跑法（与其它批次一致）：
  set PYTHONNOUSERSITE=1 & set PYTHONPATH=<root>\\scripts;<root>\\webapp
  set LANES_ROOT=<root> & python tests\\lanes\\selftest_p98_batch.py
"""
import json
import os
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of, src_path    # noqa: E402  P184：codev.py 已拆成 7 个模块；P191 拆包后读碎片拼接
for p in (ROOT / "scripts", ROOT / "webapp"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
os.environ.setdefault("LANES_ROOT", str(ROOT))
os.environ.setdefault("PYTHONNOUSERSITE", "1")

PASS, FAIL = [], []


def ok(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print("  ok    %s" % name)
    else:
        FAIL.append(name)
        print("  FAIL  %s  %s" % (name, detail))


def eq(name, got, want):
    ok(name, got == want, "got=%r want=%r" % (got, want))


import codev_render as cr  # noqa: E402
import codev_timeline as ctl  # noqa: E402
import job_runtime as jr  # noqa: E402
from lanes import codev as cv  # noqa: E402

EDIT = {"fps": 30, "total_sec": 15.0, "w": 1080, "h": 1920, "ar": "9:16",
        "style": "signal", "frames": 450, "title": "P98",
        "shots": [{"i": 1, "type": "title", "t0": 0.0, "t1": 5.0, "dur": 5.0, "text": "一"},
                  {"i": 2, "type": "bars", "t0": 5.0, "t1": 10.0, "dur": 5.0, "text": "二"},
                  {"i": 3, "type": "quote", "t0": 10.0, "t1": 15.0, "dur": 5.0, "text": "三"}]}

# ── 1. 续渲：argv 里必须带 --start 与 --keep，账里要记跳过多少帧 ────────
print("── 1. 续渲参数与账 ──")
with tempfile.TemporaryDirectory(prefix="p98_rend_") as td:
    frames = Path(td) / "frames"
    frames.mkdir()
    seen = {}

    class _R:
        returncode = 0
        stdout = ("STATIC_REUSE " + json.dumps({"frames": 450, "rendered": 150, "copied": 0,
                                               "reuse": True, "same_diff": 12, "max_copy": 6,
                                               "capped": 0, "sec_forces": 0, "hud_second": True,
                                               "launch_ms": 900, "loop_ms": 30000,
                                               "draw_ms": 1, "thumb_ms": 1, "shot_ms": 1})
                  + "\n")
        stderr = ""

    def fake_run(args, **kw):
        seen["args"] = list(args)
        return _R()

    old_run = cr.subprocess.run
    cr.subprocess.run = fake_run
    try:
        ext, static, log = cr.render(EDIT, frames, start=300)
    finally:
        cr.subprocess.run = old_run
    args = seen.get("args") or []
    ok("start 传进逐帧器", "--start" in args and args[args.index("--start") + 1] == "300")
    ok("start 必须同时要求 keep", "--keep" in args and args[args.index("--keep") + 1] == "1")
    eq("账里记了跳过多少帧", (static or {}).get("skipped"), 300)
    eq("账里记了 start", (static or {}).get("start"), 300)
    # 不续渲时不该塞 --start（否则等于把整段当成续渲，前缀帧缺失就成坏片）
    seen.clear()
    old_run = cr.subprocess.run
    cr.subprocess.run = fake_run
    try:
        cr.render(EDIT, frames, start=0)
    finally:
        cr.subprocess.run = old_run
    ok("start=0 时不加 --start", "--start" not in (seen.get("args") or []))
    ok("start=0 时不加 --keep", "--keep" not in (seen.get("args") or []))
    # 负数/脏值一律当 0
    seen.clear()
    old_run = cr.subprocess.run
    cr.subprocess.run = fake_run
    try:
        cr.render(EDIT, frames, start=-7)
    finally:
        cr.subprocess.run = old_run
    ok("负数当 0", "--start" not in (seen.get("args") or []))

# ── 2. 续渲从哪一镜起：只看这一轮的改动，取最早那一镜 ─────────────────
print("── 2. 续渲起点 ──")
with tempfile.TemporaryDirectory(prefix="p98_start_") as td:
    out = Path(td)
    eq("没账时返回 0", cv.patch_min_shot(out), 0)
    (out / "gate.json").write_text(json.dumps({"round": 2, "events": [
        {"ev": "open"}, {"ev": "patch", "shot": 3}, {"ev": "patch", "shot": 2}]}),
        encoding="utf-8")
    eq("取最早改的那一镜", cv.patch_min_shot(out), 2)
    (out / "gate.json").write_text(json.dumps({"round": 2, "events": [
        {"ev": "open"}, {"ev": "confirm"}]}), encoding="utf-8")
    eq("这一轮没改就整段渲", cv.patch_min_shot(out), 0)

# ── 3. 版本帧要问"哪一镜真有版本" ────────────────────────────────────
print("── 3. 版本帧选镜 ──")
with tempfile.TemporaryDirectory(prefix="p98_ver_") as td:
    out = Path(td)
    d = out / "frames" / "sample_prev"
    d.mkdir(parents=True)
    for n in ("00003_p00346_v01.jpg", "00003_p00346_v02.jpg", "00003_p00346_v03.jpg",
              "00001_p00020_v01.jpg"):
        (d / n).write_bytes(b"x")
    shot, vers = cv.versions_any(out)
    eq("挑出版本最多的那一镜", shot, 3)
    eq("三版都在", [v["ver"] for v in vers], [1, 2, 3])
    eq("老接口仍按镜取", len(cv.versions(out, 1)), 1)
    empty = Path(td) / "empty"
    empty.mkdir()
    eq("没有版本帧时给 0", cv.versions_any(empty)[0], 0)

# ── 4. 每轮的账：合起来读成一段一段 ──────────────────────────────────
print("── 4. 门的分轮 ──")
with tempfile.TemporaryDirectory(prefix="p98_rounds_") as td:
    out = Path(td)
    (out / "gate.prev1.json").write_text(json.dumps({
        "round": 1, "opened_at": "2026-12-25 10:18:41", "closed_at": "2026-12-25 10:18:51",
        "exit": "confirm", "waited": 9.7,
        "events": [{"ev": "open"}, {"ev": "patch", "shot": 3}, {"ev": "confirm"}]}),
        encoding="utf-8")
    (out / "gate.json").write_text(json.dumps({
        "round": 2, "reopens_total": 1, "events": [
            {"ev": "reopen"}, {"ev": "open"}, {"ev": "patch", "shot": 2},
            {"ev": "patch", "shot": 3}]}), encoding="utf-8")
    rounds = cv.gate_rounds(out)
    eq("读到两轮", len(rounds), 2)
    eq("按轮次升序", [r["round"] for r in rounds], [1, 2])
    eq("第 1 轮改 1 处", rounds[0]["patches"], 1)
    eq("第 2 轮改 2 处", rounds[1]["patches"], 2)
    eq("第 1 轮的出口", rounds[0]["exit"], "confirm")
    eq("第 2 轮的出口", rounds[1]["exit"], "")
    eq("同一镜改两处只列一次", rounds[1]["patch_shots"], [2, 3])

# ── 5. 门总览图：能画、空账也不炸 ─────────────────────────────────────
print("── 5. 门总览图 ──")
with tempfile.TemporaryDirectory(prefix="p98_tl_") as td:
    p = Path(td) / "gate_timeline.png"
    ctl.build([{"round": 1, "opened_at": "2026-12-25 10:18:41", "exit": "confirm",
                "patches": 1, "patch_shots": [3], "waited": 9.7},
               {"round": 2, "opened_at": "2026-12-25 11:41:00", "exit": "",
                "patches": 2, "patch_shots": [2, 3], "waited": None}], p)
    ok("图生成了", p.is_file() and p.stat().st_size > 5000, p.stat().st_size if p.is_file() else 0)
    p2 = Path(td) / "empty.png"
    ctl.build([], p2)
    ok("空账也能出图（不抛）", p2.is_file() and p2.stat().st_size > 1000)

# ── 6. 账记人：谁按的头 ───────────────────────────────────────────────
print("── 6. 账记人 ──")
store = {"p98job": {"id": "p98job", "lane": "codev"}}
jr.bind_jobs(store, threading.Lock())
eq("没记过时默认 ui", cv._gate_by("p98job", "ui"), "ui")
jr.set_gate_by("p98job", "ui")
eq("页面按的叫 ui", cv._gate_by("p98job", "api"), "ui")
jr.set_gate_by("p98job", "script:flow")
eq("脚本按的写脚本名", cv._gate_by("p98job", "ui"), "script:flow")
jr.set_gate_by("p98job", "x" * 40)
eq("名字截断到 24", len(cv._gate_by("p98job", "ui")), 24)

# ── 7. 接线静态守卫 ──────────────────────────────────────────────────
print("── 7. 接线守卫 ──")
hl = src_path("handlers_lanes.py").read_text(encoding="utf-8")
sv = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
js = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
cvs = src_of("lanes/codev.py")
pw = (ROOT / "scripts" / "scene_render_pw.js").read_text(encoding="utf-8")
ren = (ROOT / "scripts" / "codev_render.py").read_text(encoding="utf-8")
for name, cond in [
    ("逐帧器认 --start", 'arg("start", "0")' in pw),
    ("逐帧器要求 start 配 keep", "--start 必须配 --keep" in pw),
    ("续渲接上上一帧（复用连续）", "prevDst = pv" in pw),
    # P114：签名尾部多了 ext= 与兼容用的 shot=None，这里只钉「start 能传下去」这件事
    ("渲染封装能传 start", "start=0" in ren and '"--start", str(start)' in ren),
    ("C4 算出续渲起点", "patch_min_shot(out)" in cvs),
    ("C4 把省帧写进门账", '_gate_log(out, "render"' in cvs),
    ("采样表按轮留档", 'contact.sample.r%d.jpg' in cvs),
    ("详情按「哪一镜真有版本」取版本", "versions_any(out_dir)" in hl),
    ("详情给了采样表对比", '"sample_prev_url"' in hl and '"sample_url"' in hl),
    ("详情给了门总览图", '"timeline_url"' in hl),
    ("注册了 ledger.json", "codev/ledger\\\\.json" in sv or "codev/ledger" in sv and
     "ledger_json" in sv),
    ("JSON 接口给出分轮", '"rounds": rounds' in hl),
    ("确认记人", "set_gate_by(jid, _by)" in hl),
    # P106 给 apply_patch 多传了 cfg（抽点计划要在改表后按配置重算），
    # 原来钉的是"整行调用一字不差"，多一个参数就误报。判据是"记人"，不是"参数个数"。
    ("改表记人", "apply_patch(out_dir, jid, shot, fields, by=_via" in hl),
    ("确认事件带 by", 'by=_gate_by(jid, "ui")' in cvs),
    # P99 在 cost_pct 和 by 之间插了 digest 一行，这里不再要求两行相邻，
    # 只要求"这条事件里确实带了 by"（P98 的判据是"记人"，不是"行挨着行"）。
    ("改表事件带 by", "cost_pct=cost.get(\"pct\")," in cvs and "by=by)" in cvs),
    ("页面确认带 via", "/confirm', { via: 'ui' }" in js),
    ("页面改表带 via", "fields: fields, via: 'ui'" in js),
    ("页面有采样表并排", "和上一轮的采样表比一比" in js),
    ("页面有门的总览", "门的总览（每一轮）" in js),
    ("页面写了续渲起点", "续渲的（改的是第" in js),
]:
    ok(name, bool(cond))

# ── 8. 真机撞出来的两个漏键（白名单取字段最容易漏） ───────────────────
print("── 8. 漏键回归 ──")
ok("门账事件带 by", '"by", "start_frames", "saved_pct", "from_shot"' in hl)
ok("导出的账写「谁」", '("by", "谁")' in hl)
ok("导出的账写续渲起点", '("start_frames", "续渲从第几帧")' in hl)
ok("上一轮采样表按留档扫，不按轮次减一", 'contact.sample.r*.jpg' in hl)
ok("改表重拼时带上轮次与档名", 'for _k in ("round", "archive")' in cvs)

print("=" * 60)
print("P98 单测：%d 通过 / %d 失败" % (len(PASS), len(FAIL)))
if FAIL:
    print("失败项：" + "；".join(FAIL))
    sys.exit(1)
