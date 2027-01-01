# -*- coding: utf-8 -*-
#!/usr/bin/env python3
"""P61 单测：心跳台账 + 判卡闸门。

P60 只能"报"，人看见红色还得自己点停止；而且页面只保留最后一帧——跑完之后
谁也说不清"那 40 秒里到底在动还是死了"。P61 补两件事：

  1. `.beat.jsonl` 台账：每秒一行，事后可复盘（真跑 + 单测都认这一份）；
  2. 判卡闸门：真死了就杀掉这一步（默认关，cfg 显式打开才生效）。

这一批最怕的错法，逐条钉住：
  * 台账把"只报活"的心跳和"进度真的变了"混在一起 —— 复盘时看不出卡住；
  * 抽稀把有效点丢了 / 把不同步骤的时间轴混在一起 —— 曲线是错的；
  * 闸门在 stage-only、起步、宽限内就动手 —— 杀了一条还在正常跑的片子；
  * 闸门杀了进程却没留原因 —— 用户只看到"失败"，不知道是被判定死亡；
  * 默认路径被打开 —— 没配 cfg 就开始自动杀进程（这是最危险的回归）。

直接跑：python tests/lanes/selftest_beat_abort.py
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "scripts"))

from lanes import heartbeat as H      # noqa: E402

FAILS = []
CHECKS = [0]


def check(name, cond, detail=""):
    CHECKS[0] += 1
    if cond:
        print("  ok   %s" % name)
    else:
        print("  FAIL %s  %s" % (name, detail))
        FAILS.append(name)


class FakeCtx:
    def __init__(self, jid=""):
        self.job_id = jid
        self.steps = []
        self.notify = lambda: None


def _lines(p):
    return [json.loads(x) for x in Path(p).read_text(encoding="utf-8").splitlines() if x.strip()]


TD = tempfile.mkdtemp(prefix="p61-")

try:
    # ── 1. Ledger 本身 ───────────────────────────────────────────────────
    print("\n[1] Ledger：追加、即时 flush、坏路径不炸")
    lp = Path(TD) / "a" / H.LEDGER_NAME
    led = H.Ledger(lp, step="T4 图板渲染")
    check("写第一行成功", led.write("beat", done=1, total=10, pct=10) is True)
    check("文件已落盘（flush 过）", lp.is_file())
    check("行里带步骤名", _lines(lp)[0]["step"] == "T4 图板渲染", _lines(lp)[0])
    check("行里带事件名", _lines(lp)[0]["ev"] == "beat")
    led.write("finish", elapsed=3.4)
    check("追加不覆盖", len(_lines(lp)) == 2, len(_lines(lp)))
    check("wrote 计数", led.wrote == 2, led.wrote)
    led.close()
    check("close 后句柄为空", led.fh is None)
    bad = H.Ledger(Path(TD) / "a" / H.LEDGER_NAME / "不可能", step="x")
    check("写不进去返回 False 而不抛", bad.write("beat", done=1) is False)
    check("错误留下了原因", bool(bad.error), bad.error)
    bad.close()
    check("out_dir 为空 → None", H.open_ledger("") is None)
    check("正常目录 → Ledger", isinstance(H.open_ledger(TD, "T2"), H.Ledger))

    # ── 2. Beat 写台账：四种事件都要有 ────────────────────────────────────
    print("\n[2] Beat × Ledger：beat / stage / finish / abort 四类事件")
    lp2 = Path(TD) / "b" / H.LEDGER_NAME
    led2 = H.Ledger(lp2, step="T2")
    st = {"name": "T2", "status": "running"}
    b = H.attach(FakeCtx(), st, unit="句", total=5, stage="逐句合成",
                 interval=0.0, ledger=led2, name="T2")
    b.set(done=2)
    b.tick(1)
    b.stage("换阶段", total=None)
    b.finish()
    docs = _lines(lp2)
    evs = [d["ev"] for d in docs]
    check("有 beat 事件", "beat" in evs, evs)
    check("有 stage 事件", "stage" in evs, evs)
    check("有 finish 事件", "finish" in evs, evs)
    check("beat 行带 pct", any(d.get("ev") == "beat" and d.get("pct") is not None for d in docs))
    check("stage 行没有 done（换阶段不冒充进度）",
          all("done" not in d for d in docs if d["ev"] == "stage"))
    check("最后一条是 finish", evs[-1] == "finish", evs[-1])
    led2.close()

    b2 = H.attach(FakeCtx(), {"name": "T4", "status": "running"}, unit="帧",
                  total=600, stage="逐帧截图", interval=0.0,
                  ledger=H.Ledger(Path(TD) / "c" / H.LEDGER_NAME, step="T4"), name="T4")
    b2.set(done=300)
    b2.abort("进度停了 41.0s（门槛 8s + 宽限 30s）", pidle=41.0, stall_after=8.0)
    check("abort 置位", b2.aborted is True)
    check("abort 后 finished", b2.finished is True)
    bb = b2.step["beat"]
    check("step.beat 标了 aborted", bb.get("aborted") is True)
    check("原因写进 step", "宽限" in (bb.get("abort_reason") or ""))
    check("pidle 也留了", bb.get("abort_pidle") == 41.0, bb.get("abort_pidle"))
    check("stall 保持 True（不因 finished 被抹成 False）", bb.get("stall") is True)
    check("duration 被 end 钉住", bb.get("end") is not None)
    docs2 = _lines(Path(TD) / "c" / H.LEDGER_NAME)
    check("台账里有 abort 事件", any(d["ev"] == "abort" for d in docs2),
          [d["ev"] for d in docs2])
    ab = [d for d in docs2 if d["ev"] == "abort"][-1]
    check("abort 行带门槛", ab.get("stall_after") == 8.0, ab)

    # ── 3. read_series：抽稀、归一、不混步骤 ─────────────────────────────
    print("\n[3] read_series：按步归一、等距抽稀、坏行不炸")
    lp3 = Path(TD) / "d" / H.LEDGER_NAME
    lp3.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    base = 1000.0
    for i in range(60):          # T4：60 个点，done 从 0 爬到 590
        rows.append({"t": base + i * 1.0, "ev": "beat", "step": "T4", "t0": base,
                     "done": i * 10, "total": 600, "pct": min(100, i * 10 * 100 // 600)})
    rows.append({"t": base + 60.0, "ev": "stage", "step": "T4", "stage": "收尾"})
    for i in range(6):           # T6：没有分母
        rows.append({"t": base + 200 + i, "ev": "beat", "step": "T6", "t0": base + 200,
                     "done": 0, "total": None, "pct": None})
    with open(lp3, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
        f.write("{这行不是 json\n")
    ser = H.read_series(Path(TD) / "d")
    check("两步各一条曲线", set(ser) == {"T4", "T6"}, set(ser))
    check("T4 抽到 24 点以内", len(ser["T4"]) <= 24, len(ser["T4"]))
    check("首点从 0 起算（按 t0 归一）", ser["T4"][0][0] == 0.0, ser["T4"][0])
    check("末点仍然是最晚那一点", ser["T4"][-1][0] > 50, ser["T4"][-1])
    check("pct 保留", ser["T4"][-1][1] >= 0, ser["T4"][-1])
    check("stage 事件不进曲线", all(p[0] >= 0 for p in ser["T4"]))
    check("T6 没有分母记 -1", set(p[1] for p in ser["T6"]) == {-1}, ser["T6"])
    check("T6 的点数没被抽掉", len(ser["T6"]) == 6, len(ser["T6"]))
    check("文件不存在 → {}", H.read_series(Path(TD) / "nope") == {})
    check("坏行被跳过（T4 仍是 24 点）", len(ser["T4"]) == 24, len(ser["T4"]))

    # ── 4. mark_aborted：累积，不覆盖 ────────────────────────────────────
    print("\n[4] mark_aborted：产出目录里的半截标记")
    H.mark_aborted(TD, "T4 图板渲染", "进度停了 41.0s", extra={"rc": -9})
    H.mark_aborted(TD, "T5", "另一条")
    mk = json.loads((Path(TD) / H.ABORT_MARK).read_text(encoding="utf-8"))
    check("两条都在", len(mk["steps"]) == 2, mk)
    check("第一步留了原因", "41.0s" in mk["steps"][0]["reason"])
    check("rc 一起留了", mk["steps"][0].get("rc") == -9, mk["steps"][0])
    check("有时间戳", bool(mk["steps"][0].get("at")))
    check("空目录也能写", H.mark_aborted(Path(TD) / "fresh", "S", "r") is not None)

    # ── 5. Guard 的四条不动手 ────────────────────────────────────────────
    print("\n[5] Guard：四条不许动手的情形")
    def _mk(total, done, pidle, gaps=(), grace=0.0):
        s = {"name": "X", "status": "running"}
        bt = H.attach(FakeCtx(), s, unit="帧", total=total, stage="s", interval=9.9)
        bt.done = done
        bt.prem = time.time() - pidle
        bt.gaps = list(gaps)
        bt.push(True)
        return bt

    killed = []
    bt = _mk(None, 0, 999)
    g = H.Guard(bt, kill=lambda: killed.append(1), grace=0.0, interval=0.05)
    g.start(); time.sleep(0.3); g.stop()
    check("stage-only 不判、不杀", g.aborted is False and not killed)

    killed.clear()
    bt = _mk(600, 0, 999)
    g = H.Guard(bt, kill=lambda: killed.append(1), grace=0.0, interval=0.05)
    g.start(); time.sleep(0.3); g.stop()
    check("done=0 起步段不杀", g.aborted is False and not killed)

    killed.clear()
    bt = _mk(600, 300, 9, gaps=[1.0])
    g = H.Guard(bt, kill=lambda: killed.append(1), grace=30.0, interval=0.05)
    g.start(); time.sleep(0.3); g.stop()
    check("超过门槛但在宽限内不杀", g.aborted is False and not killed, (g.aborted, killed))

    killed.clear()
    bt = _mk(600, 300, 3, gaps=[1.0])
    g = H.Guard(bt, kill=lambda: killed.append(1), grace=0.0, interval=0.05)
    g.start(); time.sleep(0.3); g.stop()
    check("没到门槛不杀", g.aborted is False and not killed)

    # ── 6. Guard 判死：先留原因，再杀，只杀一次 ──────────────────────────
    print("\n[6] Guard：真判死时先记后杀，且只动手一次")
    killed.clear()
    bt = _mk(600, 300, 60, gaps=[1.0])
    g = H.Guard(bt, kill=lambda: killed.append(time.time()), grace=0.0, interval=0.05)
    g.start()
    t_end = time.time() + 5
    while time.time() < t_end and not killed:
        time.sleep(0.05)
    g.stop()
    check("动了手", g.aborted is True and len(killed) == 1, (g.aborted, len(killed)))
    check("killed 计数 1", g.killed == 1, g.killed)
    check("原因里写明门槛与宽限", "门槛" in g.reason and "宽限" in g.reason, g.reason)
    check("step 上留了 aborted", (bt.step.get("beat") or {}).get("aborted") is True)
    check("杀之前就写了原因", bool((bt.step.get("beat") or {}).get("abort_reason")))
    check("guard 线程已退出", not g.is_alive())
    check("guard(None) 是哑对象", H.guard(None).aborted is False)

    # ── 7. ctx.run 集成：默认不杀 / 显式打开才杀 ─────────────────────────
    print("\n[7] ctx.run：cfg 开关决定杀不杀（真子进程）")
    from lanes import context as C

    py = sys.executable
    outs = []

    # 7a 默认（不配 beat_abort）：子进程正常结束 → ok，无 .aborted.json
    d1 = Path(TD) / "run_off"
    ctx = C.build_lane_context("talk", "文本", d1, {}, job_id="")
    probes = {"n": 0}
    def _probe_off():
        probes["n"] += 1
        return (10, 100)
    t0 = time.time()
    ctx.run("T9 慢步骤", [py, "-c", "import time;time.sleep(2);print('ok')"],
            timeout=60, beat={"unit": "帧", "total": 100, "stage": "慢",
                              "probe": _probe_off, "probe_interval": 0.2})
    took = time.time() - t0
    st9 = ctx.steps[-1]
    check("默认不中止（步骤是 ok）", st9["status"] == "ok", st9.get("status"))
    check("耗时接近子进程实际（没有被提前杀）", took >= 1.8, round(took, 2))
    check("没写半截标记", not (d1 / H.ABORT_MARK).exists())
    check("台账仍然照写", (d1 / H.LEDGER_NAME).is_file())

    # 7b cfg beat_abort=1、宽限 0：探针卡在 10/100，门控 8s → 必须杀掉
    d2 = Path(TD) / "run_on"
    cfg = {"beat_abort": "1", "beat_abort_grace": 0}
    ctx2 = C.build_lane_context("talk", "文本", d2, cfg, job_id="")
    def _probe_on():
        return (10, 100)
    t0 = time.time()
    ctx2.run("T9 慢步骤", [py, "-c", "import time;time.sleep(40);print('never')"],
             timeout=120, beat={"unit": "帧", "total": 100, "stage": "慢",
                                "probe": _probe_on, "probe_interval": 0.2},
             strict=False)
    took2 = time.time() - t0
    st10 = ctx2.steps[-1]
    check("状态是 aborted 而不是 fail/ok", st10["status"] == "aborted", st10.get("status"))
    check("打了 partial 标记", st10.get("partial") is True)
    check("原因是判卡那句话", "门槛" in (st10.get("abort_reason") or ""), st10.get("abort_reason"))
    check("真的杀掉了（40s 的子进程 20s 内结束）", took2 < 25, round(took2, 2))
    check("写了半截标记", (d2 / H.ABORT_MARK).is_file())
    mk2 = json.loads((d2 / H.ABORT_MARK).read_text(encoding="utf-8"))
    check("标记里点名了这一步", any(s["step"] == "T9 慢步骤" for s in mk2["steps"]), mk2)
    docs3 = _lines(d2 / H.LEDGER_NAME)
    check("台账有 abort 事件", any(d["ev"] == "abort" for d in docs3), [d["ev"] for d in docs3])
    check("台账最后一条是 abort", docs3[-1]["ev"] == "abort", docs3[-1]["ev"])
    check("中止步骤的 stall 保持 True",
          bool((st10.get("beat") or {}).get("stall")) is True, st10.get("beat"))

    # 7c 没有心跳的 run 不产生台账
    d3 = Path(TD) / "run_nobeat"
    ctx3 = C.build_lane_context("talk", "文本", d3, {}, job_id="")
    ctx3.run("T0 快", [py, "-c", "print('hi')"], timeout=60)
    check("不带 beat 的步骤不写台账", not (d3 / H.LEDGER_NAME).exists())
    check("不带 beat 也不影响成功", ctx3.steps[-1]["status"] == "ok")

    # ── 8. 保活：没有探针的步骤也要每秒留一行 ───────────────────────────
    print("\n[8] keepalive：stage-only 步骤的每秒一行")
    d4 = Path(TD) / "run_keep"
    d4.mkdir(parents=True, exist_ok=True)
    ctx4 = C.build_lane_context("talk", "文本", d4, {}, job_id="")
    st = ctx4.steps  # 不用，只是提醒下面用的是自己的 step 字典
    st4 = {"name": "T3.5 稿声对齐", "status": "running"}
    b4 = H.attach(ctx4, st4, stage="整条识别", keepalive=True)
    check("keepalive 起得来", b4 is not None and b4._keep is not None)
    time.sleep(1.4)
    n_mid = len([x for x in _lines(d4 / H.LEDGER_NAME) if x.get("ev") == "beat"])
    check("一秒多之后台账至少 2 行", n_mid >= 2, n_mid)
    b4.finish()
    time.sleep(0.7)
    n_end = len([x for x in _lines(d4 / H.LEDGER_NAME) if x.get("ev") == "beat"])
    time.sleep(1.2)
    n_after = len([x for x in _lines(d4 / H.LEDGER_NAME) if x.get("ev") == "beat"])
    check("finish 之后不再增长（线程真的停了）", n_after == n_end, (n_end, n_after))
    check("台账里有 finish 事件",
          any(x.get("ev") == "finish" for x in _lines(d4 / H.LEDGER_NAME)))
    check("自己开的台账已关闭", b4.ledger.fh is None)

    # ── 9. talk 里的收尾：_beat_done 必须停保活 ─────────────────────────
    print("\n[9] talk._beat_done：直接 attach 的步骤要有人收尾")
    from lanes import talk as tl
    d5 = Path(TD) / "run_talk"
    d5.mkdir(parents=True, exist_ok=True)
    ctx5 = C.build_lane_context("talk", "文本", d5, {}, job_id="")
    st5 = tl._begin(ctx5, "T3.5 稿声对齐")
    b5 = tl._attach(ctx5, st5, stage="整条识别", keepalive=True)
    check("_attach 记下了句柄", id(st5) in tl._BEATS)
    time.sleep(1.3)
    tl._beat_done(st5)
    n1 = len([x for x in _lines(d5 / H.LEDGER_NAME) if x.get("ev") == "beat"])
    time.sleep(1.3)
    n2 = len([x for x in _lines(d5 / H.LEDGER_NAME) if x.get("ev") == "beat"])
    check("收尾后台账不再增长", n1 == n2, (n1, n2))
    check("句柄已从表里摘掉", id(st5) not in tl._BEATS)
    check("step.beat 标了 finished", (st5.get("beat") or {}).get("finished") is True)
    check("台账有 finish 事件",
          any(x.get("ev") == "finish" for x in _lines(d5 / H.LEDGER_NAME)))
    check("时长被 end 钉住（不是 0s）",
          float((st5.get("beat") or {}).get("end") or 0) > 0, st5.get("beat"))
finally:
    shutil.rmtree(TD, ignore_errors=True)

print("\n" + "=" * 60)
if FAILS:
    print("FAILED %d / %d" % (len(FAILS), CHECKS[0]))
    for f in FAILS:
        print("  -", f)
    sys.exit(1)
print("ALL PASS (%d checks)" % CHECKS[0])
