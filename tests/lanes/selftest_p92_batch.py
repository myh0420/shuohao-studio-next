#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""P92 单测：接触表当门（C3b 等确认）。

这一批改的不是"多画一个东西"，而是**让管线会停下来等人**。
停下来这件事一旦做错，代价是"任务永远挂在 running"或者"没人确认也照样烧整段"，
两种都比不做这道门更糟。所以这里的重点是三个出口（确认 / 取消 / 超时）一个不漏，
以及"超时之后 C5、C6 真的没跑"。
"""
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for p in (str(ROOT / "scripts"), str(ROOT / "webapp")):
    if p not in sys.path:
        sys.path.insert(0, p)
from _src import src_path    # noqa: E402  (P191 拆包后读碎片拼接)；P191 拆包后读碎片拼接
os.environ.setdefault("LANES_ROOT", str(ROOT))

PASS, FAIL = [], []


def ok(name, cond, detail=""):
    (PASS if cond else FAIL).append(name + ("" if cond else " | " + str(detail)))


def eq(name, got, want):
    ok(name, got == want, "got=%r want=%r" % (got, want))


TMP = Path(tempfile.mkdtemp(prefix="p92_"))

try:
    # ── 1. 门票：内存 + 磁盘两条腿 ────────────────────────────────
    import job_runtime as jr

    store = {}
    lock = threading.RLock()
    jr.bind_jobs(store, lock)

    jid = "p92ticket"
    store[jid] = {"id": jid, "lane": "codev", "status": "running",
                  "output_dir": str(TMP / "run"), "config": {}}
    ticket = jr._gate_ticket_path(jid)
    ok("门票路径在 .jobs 下", str(ticket).replace("\\", "/").endswith(".jobs/%s.gate" % jid), ticket)
    ok("没点头前不算确认", jr._job_gate_ok(jid) is False)
    eq("没点头前状态为空", jr._job_gate_state(jid), "")

    ok("点头返回 True", jr.gate_mark(jid, why="unit") is True)
    ok("点头后内存认账", jr._job_gate_ok(jid) is True)
    eq("点头后状态 = confirmed", jr._job_gate_state(jid), "confirmed")
    ok("门票落盘了", ticket.is_file(), ticket)

    # 内存那份丢了也要认账（重启服务的形状）
    store[jid].pop("_gate_ok", None)
    ok("内存丢了、门票还在 → 仍算确认", jr._job_gate_ok(jid) is True)
    ticket.unlink()
    ok("门票删了、内存没标记 → 不算确认", jr._job_gate_ok(jid) is False)

    # 未知任务：不许抛，一律 False（等门不能因为任务表里没自己就炸）
    ok("未知任务不算确认", jr._job_gate_ok("nope999") is False)
    eq("未知任务状态为空", jr._job_gate_state("nope999"), "")
    ok("给未知任务发门票返回 False", jr.gate_mark("nope999") is False)
    jr._set_gate_state("nope999", "waiting")   # 不抛即可

    # ── 2. 管线形状：门在采样表之后、逐帧与配乐之前 ────────────────
    import lanes.codev as lc

    names = [s.name for s in lc.CODEV_PIPELINE]
    # P93：八步。门从"接触表之后"挪到"采样表之后、逐帧之前"——
    # 这正是 P93 的目的：先看再烧，别把 756 帧烧完才问人。
    eq("八步", len(names), 8)
    ok("门在采样表之后", names.index("C3b 确认门") == names.index("C3s 采样表") + 1, names)
    ok("门在逐帧之前", names.index("C3b 确认门") < names.index("C4 逐帧"), names)
    ok("门在配乐之前", names.index("C3b 确认门") < names.index("C5 配乐"), names)

    # ── 3. 三个出口 ───────────────────────────────────────────
    class FakeStep(dict):
        def __init__(self):
            super().__init__({"name": "x", "status": "ok"})

    class FakeCtx:
        """够 _c3b_gate 用的最小上下文体。带 job_id 与 is_cancelled。"""

        def __init__(self, out, cfg=None, jid_="", cancelled=False):
            self.output_path = Path(out)
            self.cfg = cfg or {}
            self.text = ""
            self.errors = []
            self.steps = [FakeStep()]
            self.job_id = jid_
            self._cancelled = cancelled
            self.notified = 0

            def _note():
                self.notified += 1
            self.notify = _note

        def is_cancelled(self):
            return self._cancelled

    run = TMP / "run"
    run.mkdir(parents=True, exist_ok=True)

    # 出口 0：门关着 → 直接放行，且说清是"跳过"而不是"等过了"
    c0 = FakeCtx(run, cfg={"codev_gate": "0"})
    t0 = time.time()
    lc._c3b_gate(c0)
    ok("门关：立刻返回", time.time() - t0 < 1.0, time.time() - t0)
    ok("门关：步骤写清跳过", "跳过" in (c0.steps[-1].get("stdout") or ""), c0.steps[-1])
    eq("门关：不写错误", c0.errors, [])

    # 没有 contact.json → 没东西可看，只能放行，但必须留话
    c1 = FakeCtx(run, cfg={"codev_gate": "1"})
    lc._c3b_gate(c1)
    ok("没接触表：放行并说明", "放行" in (c1.steps[-1].get("stdout") or ""), c1.steps[-1])
    eq("没接触表：不算失败", c1.errors, [])

    (run / "contact.json").write_text(json.dumps({"shots": 6, "cols": 6, "rows": 1}),
                                      encoding="utf-8")

    # 出口 1：已经点过（门票在盘上）→ 不等待
    jid2 = "p92confirm"
    store[jid2] = {"id": jid2, "lane": "codev", "status": "running",
                   "output_dir": str(run), "config": {"codev_gate": 1}}
    jr.gate_mark(jid2, why="unit-pre")
    c2 = FakeCtx(run, cfg={"codev_gate": "1", "codev_gate_wait": "600"}, jid_=jid2)
    t0 = time.time()
    lc._c3b_gate(c2)
    ok("已确认：不等待", time.time() - t0 < 1.0, time.time() - t0)
    ok("已确认：步骤写清", "已确认" in (c2.steps[-1].get("stdout") or ""), c2.steps[-1])
    eq("已确认：不写错误", c2.errors, [])

    # 出口 2：取消 → 抛 _PipelineCancelled（走主链统一收尾，不当作失败）
    jid3 = "p92cancel"
    store[jid3] = {"id": jid3, "lane": "codev", "status": "running",
                   "output_dir": str(run), "config": {"codev_gate": 1}}
    c3 = FakeCtx(run, cfg={"codev_gate": "1", "codev_gate_wait": "600"},
                 jid_=jid3, cancelled=True)
    raised = ""
    try:
        lc._c3b_gate(c3)
    except Exception as e:
        raised = type(e).__name__
    eq("取消：抛 _PipelineCancelled", raised, "_PipelineCancelled")
    eq("取消：状态记 cancelled", jr._job_gate_state(jid3), "cancelled")
    eq("取消：不当作失败", c3.errors, [])

    # 出口 3：超时（下限 5 秒 → 这里真的等满 5 秒，是这一批唯一慢的断言）
    jid4 = "p92timeout"
    store[jid4] = {"id": jid4, "lane": "codev", "status": "running",
                   "output_dir": str(run), "config": {"codev_gate": 1}}
    c4 = FakeCtx(run, cfg={"codev_gate": "1", "codev_gate_wait": "0.2"}, jid_=jid4)
    t0 = time.time()
    lc._c3b_gate(c4)
    used = time.time() - t0
    ok("超时：等到了下限附近（>=4.5s）", used >= 4.5, used)
    ok("超时：上限夹到 5 秒就停（<9s）", used < 9.0, used)
    eq("超时：状态记 timeout", jr._job_gate_state(jid4), "timeout")
    ok("超时：步骤判 fail", c4.steps[-1].get("status") == "fail", c4.steps[-1])
    ok("超时：错误里写了等了多少秒", any("没人确认" in e for e in c4.errors), c4.errors)
    ok("超时：错误里带得上限", any("上限 5 秒" in e for e in c4.errors), c4.errors)
    ok("超时：置了 abort 标", getattr(c4, "_gate_abort", False) is True)

    # 超时之后：C5 不该再生成 wav，C6 不该再合成
    (run / "edit.json").write_text(json.dumps({"title": "t", "shots": [
        {"i": 1, "type": "title", "dur": 3.0, "t0": 0.0, "t1": 3.0, "title": "x"}],
        "total_sec": 3.0, "fps": 30, "w": 1080, "h": 1920, "style": "signal"}),
        encoding="utf-8")
    before = sorted(p.name for p in run.rglob("*"))
    lc._c5_music(c4)
    lc._c6_final(c4)
    after = sorted(p.name for p in run.rglob("*"))
    eq("门没过：C5/C6 一个文件都没新增", after, before)
    ok("门没过：C5 写清「跳过」", "跳过" in (c4.steps[-1].get("stdout") or ""), c4.steps[-1])
    ok("门没过：没有 music.wav", not (run / "audio" / "music.wav").is_file())
    ok("门没过：没有 final/", not (run / "final").is_dir())

    # 对照：门没开时 C5 照常生成（证明上面的"没新增"是门挡的，不是本来就坏）
    c5 = FakeCtx(run, cfg={})           # codev_gate 缺省 → _flag 默认 False
    lc._c5_music(c5)
    ok("对照：门没开时 C5 照常出 wav", (run / "audio" / "music.wav").is_file())

    # ── 4. 配置：白名单 / 区间 / 默认 ─────────────────────────────
    import lanes.registry as reg
    cv = reg.LANES["codev"]["default_cfg"]
    eq("registry 十四个默认键", len(cv), 14)
    eq("registry 默认门 = 关", cv.get("codev_gate"), 0)
    eq("registry 默认等待 = 900", cv.get("codev_gate_wait"), 900)

    import server
    # `import server` 会自己 bind 一次任务表（服务启动就是这么接的）。
    # 单测从这行起必须把账再指回本地这份，否则后面的接口测试看的是另一本空账。
    jr.bind_jobs(store, lock)
    keys = set(getattr(server, "_PIPELINE_CFG_KEYS", []) or [])
    ok("两个新键进白名单", {"codev_gate", "codev_gate_wait"} <= keys)
    ok("白名单至少 135 键且含 P105/P110 新键", len(keys) >= 135 and "codev_probe_floor" in keys and "talk_art_max" in keys, "got=%d" % len(keys))
    num = getattr(server, "_LANE_NUM_CFG", {}) or {}
    eq("等待区间 5–1800", num.get("codev_gate_wait"), (5.0, 1800.0))

    # ── 5. 确认接口：POST /api/job/<id>/confirm ──────────────────
    import handlers_lanes as hl

    # 这个 handler 用的是 `from server import jobs, jobs_lock` 拿到的**同一本账**。
    # 单测里换了一本新账，就必须把它也指过来，否则接口看到的永远是空表
    # （真实服务里两处本来就是同一个 dict，不用指）。
    hl.deps.jobs = store
    hl.deps.jobs_lock = lock

    class FakeHandler:
        def __init__(self):
            self.sent = None

        def _send_json(self, obj, code=200):
            self.sent = (obj, code)

    class Ctx:
        def __init__(self, jid_):
            self.m = re.match(r"^/api/job/([^/]+)/confirm$", "/api/job/%s/confirm" % jid_)

    jid5 = "p92api"
    store[jid5] = {"id": jid5, "lane": "codev", "status": "running",
                   "output_dir": str(run), "config": {"codev_gate": 1}}
    store["p92talk"] = {"id": "p92talk", "lane": "talk", "status": "running",
                        "output_dir": str(run), "config": {}}
    hh = FakeHandler()
    hl.Lanes_Mixin._h_post_job_confirm(hh, Ctx(jid5))
    body, code = hh.sent
    eq("确认接口 200", code, 200)
    ok("确认接口回 ok", body.get("ok") is True, body)
    eq("确认接口确实发了门票", jr._job_gate_ok(jid5), True)

    hh = FakeHandler()
    hl.Lanes_Mixin._h_post_job_confirm(hh, Ctx("p92talk"))
    eq("非 codev 任务拒绝确认（400）", hh.sent[1], 400)
    ok("拒绝理由说明没有门", "确认门" in hh.sent[0].get("error", ""), hh.sent[0])

    hh = FakeHandler()
    hl.Lanes_Mixin._h_post_job_confirm(hh, Ctx("nosuchjob"))
    eq("不存在的任务 404", hh.sent[1], 404)

    # ── 6. 前端/服务端接线（防止"后端有、页面没有"这类哑火）──────
    srv = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
    ok("服务端注册了确认路由", "/confirm$" in srv and "_h_post_job_confirm" in srv)
    ok("确认路由挂在 POST 表", "('regex', '^/api/job/([^/]+)/confirm$'" in srv)

    hls = src_path("handlers_lanes.py").read_text(encoding="utf-8")
    ok("详情出 gate 块", '"gate": {' in hls)
    ok("详情 gate 给 required", '"required": _gate_on(job)' in hls)
    ok("详情 gate 给 waiting", '"waiting": _jr._job_gate_state(jid) == "waiting"' in hls)
    ok("详情 gate 给 wait_sec", '"wait_sec": _gate_wait(job)' in hls)
    ok("列表行带 gate_state", 'item["gate_state"] = str(j.get("_gate_state") or "")' in hls)
    ok("默认值兜底读全局配置", "g = load_config() or {}" in hls)

    lj = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
    ok("前端提交带 codev_gate", "codev_gate: Number" in lj)
    ok("前端提交带 codev_gate_wait", "codev_gate_wait: Number" in lj)
    ok("详情有继续烧整段按钮", "✅ 继续烧整段" in lj)
    ok("按钮走 confirmGate", "LanesUI.confirmGate(" in lj)
    ok("confirmGate 调确认接口", "/confirm'" in lj)
    ok("confirmGate 导出到 LanesUI", "confirmGate," in lj)
    ok("列表行写待确认", "⏸ 待确认" in lj)
    ok("详情按门状态给三种话", "'等超时了" in lj or "等超时了" in lj)

    lh = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")
    ok("建卡有门开关", 'id="codevGate"' in lh)
    ok("建卡有等待秒数", 'id="codevGateWait"' in lh)
    ok("建卡说明写了 C3b", "C3b 确认门" in lh)
    ok("建卡说明写了超时不放行", "不是默认放行" in lh)
finally:
    # 清掉这一轮留下的门票（不然 .jobs 里会攒一堆测试票）
    for jj in ("p92ticket", "p92confirm", "p92cancel", "p92timeout", "p92api"):
        try:
            t = jr._gate_ticket_path(jj)
            if t is not None and t.is_file():
                t.unlink()
        except Exception:
            pass
    shutil.rmtree(TMP, ignore_errors=True)

print("=" * 60)
print("PASS %d / FAIL %d" % (len(PASS), len(FAIL)))
for f in FAIL:
    print("  FAIL " + f)
print("all good" if not FAIL else "有失败项")
sys.exit(1 if FAIL else 0)

