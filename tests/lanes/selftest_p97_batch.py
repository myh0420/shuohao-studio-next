# -*- coding: utf-8 -*-
"""P97 单测：重开门 · 全部版本 · 收窗查重 · 停留样本下限 · 导出账。

跑法（与其它批次一致）：
  set PYTHONNOUSERSITE=1 & set PYTHONPATH=<root>\\scripts;<root>\\webapp
  set LANES_ROOT=<root> & python tests\\lanes\\selftest_p97_batch.py
"""
import json
import os
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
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


import codev_plan as cp  # noqa: E402
import job_runtime as jr  # noqa: E402
from lanes import codev as cv  # noqa: E402


def _shot(typ="title", t0=0.0, dur=5.0, **kw):
    d = {"type": typ, "t0": t0, "t1": t0 + dur, "dur": dur}
    d.update(kw)
    return d


# ── 1. 实测停留：样本不足不采信 ─────────────────────────────
print("── 1. 停留样本下限 ──")
with tempfile.TemporaryDirectory(prefix="p97_settle_") as td:
    cache = Path(td) / "settle.json"
    base = cp.settle_sec(_shot("title"))
    ok("没有缓存时按常量", abs(base - 0.75) < 0.01, base)
    # 与常量差 0.4（在 SETTLE_TRUST 内），但只测过 1 次
    cp.remember_settle("title", 1.15, path=cache)
    cp.SETTLE_CACHE = cache          # settle_sec 走全局缓存路径
    one = cp.settle_sec(_shot("title"))
    eq("只测 1 次不改口径", round(one, 2), 0.75)
    cp.remember_settle("title", 1.15, path=cache)
    two = cp.settle_sec(_shot("title"))
    eq("测 2 次仍不改口径", round(two, 2), 0.75)
    cp.remember_settle("title", 1.15, path=cache)
    n = (cp.settle_cache(cache).get("title") or {}).get("n")
    eq("攒到 3 次", n, 3)
    three = cp.settle_sec(_shot("title"))
    ok("攒够 3 次才采信实测", abs(three - 1.15) < 0.06, three)
    ok("采信值不超过落点", three <= 5.0 - 0.12 + 1e-6, three)

# ── 2. 查重窗口按"前面有几镜"收 ─────────────────────────────
print("── 2. 收窗查重 ──")
edit = {"fps": 30, "shots": [_shot("title", 0, 5, title="同一句话"),
                             _shot("bars", 5, 5, title="别的"),
                             _shot("quote", 10, 5, text="同一句话")]}
# 窗口按"改的这一镜前面有几镜"定：第 1 镜只能看邻镜，第 3 镜才看到隔一镜。
w1, w2, w3 = 1, 1, 2
d1 = cp.text_dupes(edit, 1, window=w1)
eq("改第 1 镜：窗口收到 1", len(d1), 0)
d2 = cp.text_dupes(edit, 2, window=w2)
eq("改第 2 镜：左右各一镜都不撞", len(d2), 0)
d3 = cp.text_dupes(edit, 3, window=w3)
eq("改第 3 镜：比到隔一镜命中", len(d3), 1)
eq("命中项给了等级", d3[0].get("level"), "near")
eq("命中项给了距离", d3[0].get("dist"), 2)
src = (ROOT / "webapp" / "lanes" / "codev.py").read_text(encoding="utf-8")
ok("改表按镜号算窗口", "d_win = max(1, min(2, n - 1))" in src)
ok("窗口传进查重", "text_dupes(edit, n, window=d_win)" in src)

# ── 3. 门开着没人等 / 版本清单 / 重开次数 ─────────────────────
print("── 3. 门的三种读法 ──")
with tempfile.TemporaryDirectory(prefix="p97_gate_") as td:
    out = Path(td)
    ok("没有 gate.json 时不算开着", cv.gate_open(out) is False)
    cv._gate_log(out, "open", sheet="sample", wait_sec=600)
    ok("只写了开门：算开着", cv.gate_open(out) is True)
    cv._gate_log(out, "confirm", waited=3.0)
    ok("确认之后不算开着", cv.gate_open(out) is False)

    prev = out / "frames" / "sample_prev"
    prev.mkdir(parents=True)
    for v in (1, 2, 3):
        (prev / ("%05d_p00346_v%02d.jpg" % (3, v))).write_bytes(b"x")
    (prev / ("%05d_p%05d_v%02d.jpg" % (1, 10, 1))).write_bytes(b"x")
    vs = cv.versions(out, 3)
    eq("第 3 镜留下 3 版", len(vs), 3)
    eq("版本按第几次排序", [v["ver"] for v in vs], [1, 2, 3])
    eq("别的镜不混进来", len(cv.versions(out, 1)), 1)
    eq("没有改过的镜是空表", cv.versions(out, 2), [])

    eq("还没重开过", cv.reopen_count(out), 0)
    cv._gate_log(out, "reopen", by="detail-button")
    cv._gate_log(out, "reopen", by="detail-button")
    eq("重开两次", cv.reopen_count(out), 2)
    # 重开门之后账上应当又有一次 open：旧账不会被抹掉
    doc = json.loads((out / "gate.json").read_text(encoding="utf-8"))
    eq("开门与确认都还在", [e["ev"] for e in doc["events"]][:2], ["open", "confirm"])

# ── 4. gate_reset：门票必须真被收走 ──────────────────────────
print("── 4. 收门票 ──")
with tempfile.TemporaryDirectory(prefix="p97_ticket_") as td:
    jid = "p97ticket"
    store = {jid: {"id": jid, "_gate_ok": False, "_gate_state": "waiting",
                   "_gate_rev": 2, "_gate_rev_note": "改第 3 镜"}}
    jr.bind_jobs(store, threading.Lock())
    old = jr._gate_ticket_path(jid)
    old.parent.mkdir(parents=True, exist_ok=True)
    old.write_text("2026-12-25 10:00:00\ttest\n", encoding="utf-8")
    ok("旧门票先认账", jr._job_gate_ok(jid) is True)
    eq("重置返回成功", jr.gate_reset(jid, why="unit"), True)
    ok("门票文件不再被认", jr._job_gate_ok(jid) is False)
    ok("门票改成归档", (old.parent / (old.name + ".prev")).is_file())
    eq("门状态清零", jr._job_gate_state(jid), "")
    eq("改动计数清零", jr._job_gate_rev(jid), 0)

# ── 4b. 重开门换账：上一轮的账不能和这一轮混在一份 ────────────
print("── 4b. 重开门换账 ──")
with tempfile.TemporaryDirectory(prefix="p97_rot_") as td:
    out = Path(td)
    old = {"v": 1, "opened_at": "2026-12-25 10:18:41", "closed_at": "2026-12-25 10:18:51",
           "exit": "confirm", "events": [{"ev": "open"}, {"ev": "reopen"},
                                         {"ev": "reopen"}, {"ev": "confirm"}]}
    (out / "gate.json").write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
    eq("换账前算 2 次重开", cv.reopen_count(out), 2)
    doc = cv.gate_rotate(out)
    ok("旧账收成 gate.prev1.json", (out / "gate.prev1.json").is_file())
    eq("旧账原文没丢", json.loads((out / "gate.prev1.json").read_text(encoding="utf-8"))["exit"],
       "confirm")
    eq("新账是第 2 轮", doc.get("round"), 2)
    eq("新账带上一轮指针", doc.get("prev"), "gate.prev1.json")
    eq("新账事件清空", doc.get("events"), [])
    eq("累计次数接上（不归零）", cv.reopen_count(out), 2)
    ok("新账还没开门", cv.gate_open(out) is False)
    ok("新账一开门就认", bool(cv.gate_open(out) if (cv._gate_log(out, "open")) else False))
    cv._gate_log(out, "reopen", reopens_total=3, prev="gate.prev1.json")
    eq("重开后累计 3 次", cv.reopen_count(out), 3)
    eq("详情读得出轮次", (cv.gate_prev(out) or {}).get("round"), 2)
    doc2 = cv.gate_rotate(out)
    ok("第二次换账不覆盖旧档", (out / "gate.prev2.json").is_file())
    eq("第二次换账到第 3 轮", doc2.get("round"), 3)

# ── 5. 接线静态守卫 ─────────────────────────────────────────
print("── 5. 接线守卫 ──")
hl = (ROOT / "webapp" / "handlers_lanes.py").read_text(encoding="utf-8")
sv = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
js = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
for name, cond in [
    ("注册了重开门接口", "'^/api/job/([^/]+)/codev/reopen$'" in sv),
    ("注册了账导出接口", "codev/ledger" in sv),
    ("重开门前先收门票", "gate_reset(jid, why=\"reopen\")" in hl),
    ("重开门不抢写'门在等'", 'j["_gate_state"] = "sampling"' in hl
     and 'j["_gate_state"] = "waiting"' not in hl),
    ("重开门前先换账", "_cv.gate_rotate(out_dir)" in hl),
    ("累计次数写进顶层", 'doc["reopens_total"]' in hl or 'doc["reopens_total"]' in
     (ROOT / "webapp" / "lanes" / "codev.py").read_text(encoding="utf-8")),
    ("详情给了轮次与上一轮", '"prev_gate"' in hl and '"round"' in hl),
    ("账导出写了第几轮", "重开门累计" in hl),
    ("账导出自己有 codev 句柄", "from lanes import codev as _cv97" in hl.split("def _h_get_job_codev_ledger")[1]),
    ("整段渲前先把版本帧挪出来", "_park_versions(frames)" in hl or "_park_versions" in
     (ROOT / "webapp" / "lanes" / "codev.py").read_text(encoding="utf-8")),
    ("页面写了第几轮", "第 ${Number(g.round || 1)} 轮" in js),
    ("重开门把源表钉回任务", 'j["config"]["codev_edit"] = src_text' in hl),
    ("重开门从 C1 重跑整条", "Runner(_cv.CODEV_PIPELINE).run(_ctx)" in hl),
    ("重开门拒绝在跑的任务", "不能重开门" in hl),
    ("详情给了 stale", '"stale": _g_stale' in hl),
    ("详情给了 can_reopen", '"can_reopen": _can_reopen' in hl),
    ("详情给了全部版本", '"versions": _versions' in hl),
    ("详情给了重开次数", '"reopen_count"' in hl),
    ("账导出是纯文本", "text/plain; charset=utf-8" in hl),
    ("页面有重开门按钮", "重开门" in js and "LanesUI.reopenGate" in js),
    ("页面有看全部 N 版", "看全部" in js),
    ("页面有导出门的账", "导出门的账" in js and "ledger.txt" in js),
    ("LanesUI 暴露 reopenGate", "reopenGate," in js),
]:
    ok(name, bool(cond))

print("=" * 60)
print("P97 单测：%d 通过 / %d 失败" % (len(PASS), len(FAIL)))
if FAIL:
    print("失败项：" + "；".join(FAIL))
    sys.exit(1)
