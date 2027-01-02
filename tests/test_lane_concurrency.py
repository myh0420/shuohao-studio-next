# -*- coding: utf-8 -*-
"""批量并发的两处"闸门"回归：Chrome 实例池 + 支路并发配置。

并发改动最容易静默坏掉的地方不是"能不能并行"，而是：
  1. `chrome_pool` 写错（0 / 字符串 / 改成 3）时信号量没跟着变 → 实际开了 4 个 Chrome；
  2. 配置里把 `max_concurrent_lanes.talk` 删了/写成 0 → 口播任务又变回一条一条跑
     （不会报错，只是"批量"悄悄失效）。
所以这里只钉这两件事，外加"drama 仍受全局 1 条限制"的配置事实。
"""
from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "webapp"))

from lanes import talk  # noqa: E402
from _src import src_norm, src_of, src_path    # noqa: E402  P189：handlers_jobs 已拆子包；P191 拆包后读碎片拼接

PASS = FAIL = 0
FAILS = []


def ck(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ok   %s" % name)
    else:
        FAIL += 1
        FAILS.append(name)
        print("  FAIL %s %s" % (name, extra))


def main():
    print("[1] Chrome 实例池：池大小 = 可同时持有的名额数")
    sem = talk._chrome_sem(2)
    ck("pool=2 拿到信号量", isinstance(sem, threading.Semaphore))
    got = [sem.acquire(blocking=False) for _ in range(3)]
    ck("前两个名额拿得到", got[:2] == [True, True], str(got))
    ck("第三个拿不到（钉在 2）", got[2] is False, str(got))
    sem.release()
    sem.release()
    ck("归还后又能拿到", sem.acquire(blocking=False) is True)
    sem.release()

    print("[2] 池大小改变要重建信号量（换池不能沿用旧名额）")
    sem3 = talk._chrome_sem(3)
    ck("pool 改成 3 会换新对象", sem3 is not sem)
    ck("新池能一次拿 3 个",
       all(sem3.acquire(blocking=False) for _ in range(3)))
    for _ in range(3):
        sem3.release()
    ck("pool=0 表示不限（返回 None）", talk._chrome_sem(0) is None)
    ck("pool 传脏值也不炸", talk._chrome_sem("abc") is None)

    print("[3] 配置事实：支路并发上限 + chrome_pool 在位")
    cfg = json.loads((ROOT / "webapp" / "config.json").read_text(encoding="utf-8"))
    lanes_cap = cfg.get("max_concurrent_lanes") or {}
    ck("max_concurrent_lanes 是 dict", isinstance(lanes_cap, dict), str(type(lanes_cap)))
    ck("talk 至少允许 2 条并行", int(lanes_cap.get("talk") or 0) >= 2, str(lanes_cap.get("talk")))
    ck("drama 仍是 1 条（不抢网关/CPU）", int(lanes_cap.get("drama") or 0) == 1, str(lanes_cap.get("drama")))
    ck("chrome_pool >= 1", int(cfg.get("chrome_pool") or 0) >= 1, str(cfg.get("chrome_pool")))

    print("[4] 服务端把这两个键列进白名单（否则会被 _sanitize_cfg 丢掉）")
    src = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
    ck("chrome_pool 在白名单里", '"chrome_pool"' in src)
    ck("talk_motion 仍在白名单里", '"talk_motion"' in src)
    hs = (src_path("handlers_jobs.py")).read_text(encoding="utf-8")
    ck("提交处按支路取上限", "max_concurrent_lanes" in hs)
    ck("支路满额走排队而不是 429", "queue_me" in hs and '"queued"' in hs)

    print("[5] 排队先来后到（FIFO）：提交顺序 = 出片顺序")
    import time as _t
    import handlers_jobs as H
    _now = _t.time()
    _q = lambda jid, seq, st="queued", lane="talk", age=0.0: {
        jid: {"lane": lane, "status": st, "queue_seq": seq,
              "last_update": _now - age}}
    ck("有序号时按序号排", H._queue_key({"queue_seq": 2}) < H._queue_key({"queue_seq": 10}))
    ck("没序号的排到最后（老记录不插队）",
       H._queue_key({"queue_seq": 10}) < H._queue_key({"queue_seq": 0}))
    ck("序号相同比入队时间",
       H._queue_key({"queue_seq": 5, "queued_at": "2026-12-21 10:00:00"})
       < H._queue_key({"queue_seq": 5, "queued_at": "2026-12-21 10:00:09"}))
    ck("新序号接在已有最大值之后", H._next_queue_seq({"a": {"queue_seq": 7}}) == 8)
    ck("空表从 1 开始", H._next_queue_seq({}) == 1)

    book = {}
    for i, seq in enumerate((1, 2, 3), start=1):
        book.update(_q("j%d" % i, seq))
    ck("第 3 条知道自己前面有 2 条", H._queue_ahead(book, "j3", "talk") == 2)
    ck("队首前面 0 条（可以进）", H._queue_ahead(book, "j1", "talk") == 0)
    ck("别的支路不算自己的队列",
       H._queue_ahead(dict(book, **_q("r1", 1, lane="reverse")), "j1", "talk") == 0)
    ck("已取消的不再占位",
       H._queue_ahead(dict(book, **_q("j0", 1, st="cancelled")), "j2", "talk") == 1)
    ck("已在跑的不算排队",
       H._queue_ahead(dict(book, **_q("j0", 1, st="running")), "j2", "talk") == 1)
    _stale = {
        "j1": {"lane": "talk", "status": "queued", "queue_seq": 1,
               "last_update": _now - H._QUEUE_STALE_SEC - 1},
        "j2": {"lane": "talk", "status": "queued", "queue_seq": 2, "last_update": _now},
        "me": {"lane": "talk", "status": "queued", "queue_seq": 3, "last_update": _now},
    }
    ck("心跳停了的排队任务不再堵路（否则整条支路死锁）",
       H._queue_ahead(_stale, "me", "talk") == 1)
    ck("队首还活着就仍要排在它后面",
       H._queue_ahead(dict(_stale, j1=dict(_stale["j1"], last_update=_now)),
                      "me", "talk") == 2)
    hs2 = (src_path("handlers_jobs.py")).read_text(encoding="utf-8")
    ck("排队放行要求队首（ahead == 0）", "_alive < _cap and _ahead == 0" in hs2)
    ck("提交时给排队任务定序号", 'job["queue_seq"] = _next_queue_seq(jobs)' in hs2)
    js = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
    ck("前端显示队列位次", "queue_pos" in js and "前面还有" in js)
    # 2026-12-21 实地验收发现：从列表点开在跑/排队的任务时，进度卡一直是
    # switchLane 藏起来的状态 —— 位次写进了 stepsBox 却看不见。openDetail 必须自己把它打开。
    ck("点开在跑/排队的任务会亮出进度卡",
       "showProgress(true);" in js and "renderSteps(d.job);      // 立刻画一帧" in js)
    ck("点开已完成的任务会收起进度卡（别留上一条的进度）",
       "showProgress(false);      // 点开已完成的任务别留着上一条的进度条" in js)
    ck("排队卡片的标题不显示「无口播稿副本」",
       "j.status === 'queued' ? (j.queue_note || '排队等待并发名额…')" in js)

    print("[6] T5 片段编码池 + ctx.run 并发时步骤不串味")
    sem2 = talk._clip_sem(2)
    ck("clip 池 pool=2 拿到信号量", isinstance(sem2, threading.Semaphore))
    got = [sem2.acquire(blocking=False) for _ in range(3)]
    ck("clip 前两个拿得到、第三个被钉住", got[:2] == [True, True] and got[2] is False, str(got))
    sem2.release(); sem2.release(); sem2.acquire(blocking=False); sem2.release()
    ck("clip 池换大小会重建", talk._clip_sem(3) is not sem2)
    ck("clip 池 0 = 不限", talk._clip_sem(0) is None)

    # 旧实现用 steps[-1] 更新状态：两个线程同时 run 时，A 的结果会写到 B 的步骤上。
    # 这里真的开两个线程跑两条不同的命令，检查每条步骤只拿到自己那份输出。
    import shutil as _sh
    import tempfile
    tmpd = Path(tempfile.mkdtemp(prefix="ctx-par-"))
    try:
        from lanes import context as lctx
        c = lctx.build_lane_context("talk", "x", tmpd / "run", {}, job_id=None)
        py = sys.executable
        cmds = [("甲", "import time;time.sleep(0.35);print('AAA')"),
                ("乙", "print('BBB')")]
        th = [threading.Thread(target=c.run, args=(nm, [py, "-c", code]))
              for nm, code in cmds]
        for t in th:
            t.start()
        for t in th:
            t.join()
        by_name = {s["name"]: s for s in c.steps}
        ck("两条步骤都在", set(by_name) == {"甲", "乙"}, str(list(by_name)))
        ck("甲拿到自己的 stdout", "AAA" in (by_name.get("甲", {}).get("stdout") or ""),
           str(by_name.get("甲")))
        ck("乙拿到自己的 stdout，没被甲的覆盖",
           "BBB" in (by_name.get("乙", {}).get("stdout") or "")
           and "AAA" not in (by_name.get("乙", {}).get("stdout") or ""),
           str(by_name.get("乙")))
        ck("两条都标 ok", all(by_name[n]["status"] == "ok" for n in ("甲", "乙")),
           str({n: by_name[n]["status"] for n in by_name}))
    finally:
        _sh.rmtree(tmpd, ignore_errors=True)
    ck("clip_workers 进了服务端白名单",
       '"clip_workers"' in (ROOT / "webapp" / "server.py").read_text(encoding="utf-8"))
    ck("config.json 有 clip_workers",
       int((json.loads((ROOT / "webapp" / "config.json")
                       .read_text(encoding="utf-8"))).get("clip_workers") or 0) >= 1)

    print("[7] reverse 触表抽帧池：按支路上限切好再发下去")
    from types import SimpleNamespace
    from lanes import reverse as rv

    def _rvcfg(**kw):
        cfg = {"sheet_pool": 4, "max_concurrent_lanes": {"reverse": 2}}
        cfg.update(kw)
        return SimpleNamespace(cfg=cfg)

    ck("池 4 / 上限 2 → 每条 2 路", rv._sheet_workers(_rvcfg()) == 2, str(rv._sheet_workers(_rvcfg())))
    ck("上限 1 → 一条独占 4 路",
       rv._sheet_workers(_rvcfg(max_concurrent_lanes={"reverse": 1})) == 4)
    ck("池 3 / 上限 2 → 向下取整 1 路",
       rv._sheet_workers(_rvcfg(sheet_pool=3)) == 1,
       str(rv._sheet_workers(_rvcfg(sheet_pool=3))))
    ck("池没配 → 默认 4 → 2 路",
       rv._sheet_workers(SimpleNamespace(cfg={"max_concurrent_lanes": {"reverse": 2}})) == 2)
    ck("池 0 按默认 4 处理（→ 2 路，不会算出 0 路）",
       rv._sheet_workers(SimpleNamespace(cfg={"sheet_pool": 0})) == 2,
       str(rv._sheet_workers(SimpleNamespace(cfg={"sheet_pool": 0}))))
    ck("池填脏值回落默认 4 → 2 路",
       rv._sheet_workers(SimpleNamespace(cfg={"sheet_pool": "x"})) == 2,
       str(rv._sheet_workers(SimpleNamespace(cfg={"sheet_pool": "x"}))))
    src_rv = (ROOT / "webapp" / "lanes" / "reverse.py").read_text(encoding="utf-8")
    ck("R2 接触表命令带上 --sheet-workers", '"--workers", str(_sheet_workers(ctx))' in src_rv)
    ck("R2 步骤回执里能看到镜数与大小", 'ctx.steps[-1]["stdout"] = redo + info' in src_rv)
    rp_src = (ROOT / "scripts" / "reverse_probe.py").read_text(encoding="utf-8")
    ck("reverse_probe 有 --sheet-workers", '"--sheet-workers"' in rp_src)
    ck("run_probe 把 sheet_workers 透传给 make_sheet",
       "workers=sheet_workers" in rp_src)
    ck("sheet_pool 进了服务端白名单",
       '"sheet_pool"' in (ROOT / "webapp" / "server.py").read_text(encoding="utf-8"))
    ck("config.json 有 sheet_pool",
       int((json.loads((ROOT / "webapp" / "config.json")
                       .read_text(encoding="utf-8"))).get("sheet_pool") or 0) >= 1)

    print()
    if FAIL:
        print("FAILED %d / %d（%s）" % (FAIL, PASS + FAIL, ", ".join(FAILS)))
        return 1
    print("ALL PASS（%d 项通过，0 项失败）" % PASS)
    return 0


if __name__ == "__main__":
    sys.exit(main())
