#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""P93 单测：把确认门挪到采样帧上（真省渲帧）。

P92 的门站在"整段渲完"之后：它拦住的是合成，756 帧那 90 多秒早花掉了。
P93 要证明的是三件事，缺一件这道门就白挪：

1. 采样取的那一帧，和整段接触表取的那一帧是**同一帧**。
   P93 的口径是 `round(t1*fps)-2`；P94 起两边共用 `codev_plan.pick_index`
   （按镜头类型算动画走完的时刻），所以这里钉"同一处实现 + 落在镜内"，
   不再钉某个写死的帧号——写死就等于允许两边各算一遍。
2. 门没点头时，整段**一帧都不渲**（C4 跳过），也确实没有接触表可拼（C3 跳过）。
3. 门优先看采样表，其次才退回整段表；页面上能看出"整段还没渲"。
"""
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of, src_path    # noqa: E402  P184：codev.py 已拆成 7 个模块；P191 拆包后读碎片拼接
for p in (str(ROOT / "scripts"), str(ROOT / "webapp")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.environ.setdefault("LANES_ROOT", str(ROOT))

PASS, FAIL = [], []


def ok(name, cond, detail=""):
    (PASS if cond else FAIL).append(name + ("" if cond else " | " + str(detail)))


def eq(name, got, want):
    ok(name, got == want, "got=%r want=%r" % (got, want))


TMP = Path(tempfile.mkdtemp(prefix="p93_"))

try:
    import codev_render as cr
    import codev_contact as cc
    import codev_plan as cp
    from PIL import Image

    # ── 1. 采样点必须与接触表取帧完全一致 ─────────────────────────
    EDIT = {
        "fps": 30, "total_sec": 4.2, "w": 270, "h": 480,
        "style": "signal", "title": "采样校准",
        "shots": [
            {"type": "title", "t0": 0.0, "t1": 2.0, "dur": 2.0,
             "kicker": "P93", "title": "先看再烧", "trans": "cut"},
            {"type": "kpi", "t0": 2.0, "t1": 4.2, "dur": 2.2,
             "label": "省下的帧", "num": 756, "unit": "帧", "trans": "dissolve"},
        ],
    }
    pts = cr.sample_points(EDIT)
    eq("每镜一个采样点", len(pts), 2)
    # 期望值来自 pick_index 本身（唯一一处实现），并且不许跑出这一镜的窗口
    eq("第一镜采样点 = pick_index(title)", pts[0][0], cp.pick_index(EDIT["shots"][0], 30))
    eq("第二镜采样点 = pick_index(kpi)", pts[1][0], cp.pick_index(EDIT["shots"][1], 30))
    ok("第一镜采样点在镜内", 0 <= pts[0][0] <= int(round(2.0 * 30)) - 2, pts[0][0])
    ok("第二镜采样点在镜内", 60 <= pts[1][0] <= int(round(4.2 * 30)) - 2, pts[1][0])
    ok("采样时间是帧号除帧率", abs(pts[0][1] - pts[0][0] / 30.0) < 1e-9, pts[0])
    # 取帧口径一致性：拿 contact 的 _pick_frame 去采样目录里找，必须找到同一帧
    sdir = TMP / "frames" / "sample"
    sdir.mkdir(parents=True, exist_ok=True)
    for idx, _t in pts:
        Image.new("RGB", (270, 480), (12 + idx % 40, 18, 24)).save(
            sdir / ("%05d.jpg" % idx))
    for i, sh in enumerate(EDIT["shots"]):
        p, idx = cc._pick_frame(sdir, "jpg", 30, sh)
        eq("第%d镜：接触表取到的帧号 = 采样帧号" % (i + 1), idx, pts[i][0])
        ok("第%d镜：那一帧真的在采样目录里" % (i + 1), p is not None and p.is_file(), p)
    # 旧入参（只有一个 t1）还要能走：退回 P93 的"收尾前 2 帧"
    eq("旧入参给 t1 仍退回收尾前 2 帧",
       cc._pick_frame(sdir, "jpg", 30, 2.0)[1], 58)
    # 极端表：t1 很小时不能出负数帧号
    eq("t1=0 的镜取第 0 帧", cr.sample_points({"fps": 30, "shots": [{"t1": 0.0}]})[0][0], 0)

    # ── 2. 采样步骤：拼表、落账、不碰整段帧账 ──────────────────────
    import lanes.codev as lc

    class FakeStep(dict):
        def __init__(self):
            super().__init__({"name": "x", "status": "ok"})

    class FakeCtx:
        def __init__(self, out, cfg=None, jid_="", cancelled=False):
            self.output_path = Path(out)
            self.cfg = cfg or {}
            self.text = ""
            self.errors = []
            self.steps = [FakeStep()]
            self.job_id = jid_
            self._cancelled = cancelled
            self._gate_abort = False
            self.notified = 0
            self.notify = self._note

        def _note(self):
            self.notified += 1

        def is_cancelled(self):
            return self._cancelled

    run = TMP / "run"
    run.mkdir(parents=True, exist_ok=True)
    (run / "edit.json").write_text(json.dumps(EDIT), encoding="utf-8")

    real_sample = cr.sample
    calls = {"n": 0}

    def fake_sample(edit, out_dir, timeout=600, extra_times=None):
        # P96：采样会顺带传"探针时刻"（多渲两帧测动画几秒走完）。
        # 替身必须接住这个参数，否则 _c3s_sample 会判采样失败、连采样表都不写。
        calls["extra"] = list(extra_times or [])
        calls["n"] += 1
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        idxs = []
        for idx, _t in cr.sample_points(edit):
            Image.new("RGB", (270, 480), (18 + idx % 60, 22, 30)).save(
                out_dir / ("%05d.jpg" % idx))
            idxs.append(idx)
        return {"mode": "samples", "want": len(idxs), "got": len(idxs),
                "idx": idxs, "ms": 1234, "launch_ms": 800,
                "loop_ms": 434, "art": False}

    lc.codev_render.sample = fake_sample
    try:
        # 门关着 → 采样空转，别偷偷烧帧
        c0 = FakeCtx(run, cfg={"codev_gate": "0"})
        lc._c3s_sample(c0)
        eq("门关：不采样", calls["n"], 0)
        ok("门关：步骤写清跳过", "跳过" in (c0.steps[-1].get("stdout") or ""), c0.steps[-1])

        c1 = FakeCtx(run, cfg={"codev_gate": "1"})
        t0 = time.time()
        lc._c3s_sample(c1)
        ok("门开：采样返回很快（用假渲染器）", time.time() - t0 < 5.0, time.time() - t0)
        eq("门开：采样调用一次", calls["n"], 1)
        ok("门开：把探针时刻转给执行器", bool(calls.get("extra")), calls.get("extra"))
        ok("门开：写出采样表图", (run / "contact.sample.jpg").is_file())
        ok("门开：写出采样表账", (run / "contact.sample.json").is_file())
        info = json.loads((run / "contact.sample.json").read_text(encoding="utf-8"))
        eq("账里镜数 = 2", info.get("shots"), 2)
        eq("账里带上采样子账", (info.get("sample") or {}).get("got"), 2)
        ok("账里有采样耗时", isinstance(info.get("sample_ms"), int), info.get("sample_ms"))
        ok("步骤里写了采样帧数", "采样" in (c1.steps[-1].get("stdout") or ""), c1.steps[-1])
        # 整段帧账还没出现：采样只落在 frames/sample 子目录，别污染 frames/*.jpg 的计数
        eq("整段帧账仍为 0", cr.frame_stats(run / "frames"), 0)
        ok("整段接触表还没拼", not (run / "contact.json").is_file())
    finally:
        lc.codev_render.sample = real_sample

    # ── 3. 门优先看采样表 ────────────────────────────────────────
    import job_runtime as jr
    store, lock = {}, threading.RLock()
    jr.bind_jobs(store, lock)

    jid = "p93sample"
    store[jid] = {"id": jid, "lane": "codev", "status": "running",
                  "output_dir": str(run), "config": {"codev_gate": 1}}
    # 用"取消"当刹车：初始文案在进循环前就写好了，不用真的等满 5 秒
    c2 = FakeCtx(run, cfg={"codev_gate": "1", "codev_gate_wait": "600"},
                 jid_=jid, cancelled=True)
    raised = ""
    try:
        lc._c3b_gate(c2)
    except Exception as e:
        raised = type(e).__name__
    eq("采样表在 → 门会停下来等", raised, "_PipelineCancelled")
    ok("停的时候说清看的是采样表",
       "采样表" in (c2.steps[-1].get("stdout") or ""), c2.steps[-1])
    ok("并且点明整段还没渲",
       "还没渲" in (c2.steps[-1].get("stdout") or ""), c2.steps[-1])

    # 只有整段表（采样失败/旧任务）→ 退回旧行为，文案要换
    run2 = TMP / "run2"
    run2.mkdir(parents=True, exist_ok=True)
    (run2 / "edit.json").write_text(json.dumps(EDIT), encoding="utf-8")
    (run2 / "contact.json").write_text(json.dumps({"shots": 2, "cols": 2, "rows": 1}),
                                       encoding="utf-8")
    jid2 = "p93full"
    store[jid2] = {"id": jid2, "lane": "codev", "status": "running",
                   "output_dir": str(run2), "config": {"codev_gate": 1}}
    c3 = FakeCtx(run2, cfg={"codev_gate": "1", "codev_gate_wait": "600"},
                 jid_=jid2, cancelled=True)
    try:
        lc._c3b_gate(c3)
    except Exception:
        pass
    ok("没有采样表 → 退回整段表", "整段接触表" in (c3.steps[-1].get("stdout") or ""),
       c3.steps[-1])

    # 两张都没有 → 放行，但要说清"没东西可看"
    run3 = TMP / "run3"
    run3.mkdir(parents=True, exist_ok=True)
    c4 = FakeCtx(run3, cfg={"codev_gate": "1", "codev_gate_wait": "600"})
    lc._c3b_gate(c4)
    ok("两张表都没有：放行并说明", "放行" in (c4.steps[-1].get("stdout") or ""), c4.steps[-1])
    eq("两张表都没有：不算失败", c4.errors, [])

    # ── 4. 门没过：整段一帧都不渲 ───────────────────────────────
    run4 = TMP / "run4"
    run4.mkdir(parents=True, exist_ok=True)
    (run4 / "edit.json").write_text(json.dumps(EDIT), encoding="utf-8")
    c5 = FakeCtx(run4, cfg={})
    c5._gate_abort = True
    lc._c4_frames(c5)
    ok("门没过：C4 写清跳过整段", "跳过" in (c5.steps[-1].get("stdout") or ""), c5.steps[-1])
    ok("门没过：frames 目录没被建出来（一帧没渲）",
       not (run4 / "frames").is_dir(), run4 / "frames")
    eq("门没过：C4 不写错误（不是故障）", c5.errors, [])
    c6 = FakeCtx(run4, cfg={})
    c6._gate_abort = True
    lc._c3_contact(c6)
    ok("门没过：C3 跳过拼整段表", "跳过" in (c6.steps[-1].get("stdout") or ""), c6.steps[-1])
    ok("门没过：不产出 contact.jpg", not (run4 / "contact.jpg").is_file())

    # C5/C6 也必须有同一道守卫，否则"没烧帧"还是会去合成一个空片子
    src = src_of("lanes/codev.py")
    ok("C5 配乐有 abort 守卫", src.count("_aborted(ctx)") >= 5, src.count("_aborted(ctx)"))

    # ── 5. 接口与页面能说出"看的是哪张表、整段渲了几帧" ────────────
    hl = src_path("handlers_lanes.py").read_text(encoding="utf-8")
    for key in ('"contact_sample"', '"sample_ready"', '"rendered_frames"', '"sheet"'):
        ok("详情接口带 %s" % key, key in hl)
    js = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
    ok("页面读 contact_sample", "d.contact_sample" in js.replace(" ", "") or
       "d.contact_sample" in js)
    ok("页面按 sheet 说明看的是哪张表", "gSheet" in js)
    ok("页面写整段渲了几帧", "gFrames" in js)
    html = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")
    ok("建卡说明写了 C3s 采样表", "C3s 采样表" in html)
    ok("建卡说要先采样再停", "停在采样表" in html)
    pw = (ROOT / "scripts" / "scene_render_pw.js").read_text(encoding="utf-8")
    ok("逐帧器有 --times 采样模式", 'arg("times"' in pw and "SAMPLES " in pw)

    # ── 7. 台账并发写不能撕裂（本批真机撞到的真缺陷）────────────────
    # 走路账有两条腿：Step 边界每次新开一个句柄写一行，心跳那条腿拿着长命句柄
    # 每秒写一行。Windows 上 "跳末尾再写" 不是原子的，两腿一撞就出半行。
    import lanes.heartbeat as hb

    led_dir = TMP / "led"
    led_dir.mkdir(parents=True, exist_ok=True)
    led_path = led_dir / ".beat.jsonl"
    N_TH, N_LINE = 6, 60

    def _writer(tag):
        for i in range(N_LINE):
            led = hb.Ledger(led_path, step="C3b 确认门")
            led.write("beat", stage="t%d" % tag, done=i, total=N_LINE,
                      note="并发写第 %d 行" % i)
            led.close()

    ths = [threading.Thread(target=_writer, args=(k,)) for k in range(N_TH)]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    raw = led_path.read_bytes().decode("utf-8")
    lines = [x for x in raw.splitlines() if x.strip()]
    bad = []
    for x in lines:
        try:
            json.loads(x)
        except Exception:
            bad.append(x[:60])
    eq("并发写行数一行不多一行不少", len(lines), N_TH * N_LINE)
    eq("并发写没有半行（每行都是完整 JSON）", bad, [])

    # ── 8. 门票回收：删任务不能把票留下 ─────────────────────────
    try:
        import server as srv
        srv.bind_jobs(store, lock) if hasattr(srv, "bind_jobs") else None
        jid9 = "p93reclaim"
        store[jid9] = {"id": jid9, "lane": "codev", "status": "failed",
                       "output_dir": str(run3), "config": {}}
        srv.jobs[jid9] = store[jid9]
        jr.gate_mark(jid9, why="unit")
        ticket = jr._gate_ticket_path(jid9)
        ok("门票已落盘", ticket.is_file(), ticket)
        srv._delete_jobs_cascade([jid9])
        ok("删任务把门票一起收了", not ticket.is_file(), ticket)
    except Exception as e:
        ok("门票回收（import server 失败也要说清）", False, "%s: %s" % (type(e).__name__, e))

finally:
    import shutil
    shutil.rmtree(TMP, ignore_errors=True)

print("P93 单测：%d 通过 / %d 失败" % (len(PASS), len(FAIL)))
if FAIL:
    for f in FAIL:
        print("  ✗ " + f)
    sys.exit(1)
