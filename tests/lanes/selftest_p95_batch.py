#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""P95 单测：改完能复查、门会续期、重复当场说、采样过线直说。

四件事，每一件都对应一个"人站在门前的真实动作"：

1. 改完这一镜，屏幕上要能并排看到"改之前 / 改之后"。只有"改之后"的话，
   人得先在脑子里记住上一版才能判断这一改是变好还是变坏。
2. 改表的人在场，门就该给他续期；但续期有上限（3 次），账上要数得出来。
3. 改出来跟相邻镜是同一句话，当场就说——等到 C6 才说"两镜几乎一样"太晚。
4. 采样累计过了整段预估的四成，就直说"别再改了"：那时候再改已经不省钱。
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


TMP = Path(tempfile.mkdtemp(prefix="p95_"))

try:
    import codev_plan as cp
    import codev_contact as cc
    from PIL import Image

    # ── 1. "这一镜最显眼的那句话"是哪一项 + 当场查重 ─────────────────
    eq("title 镜的主文字是 title",
       cp.primary_text({"type": "title", "title": "先看再烧", "sub": "副题"}), "先看再烧")
    eq("kpi 镜的主文字是 cap",
       cp.primary_text({"type": "kpi", "cap": "省下的帧", "num": 756}), "省下的帧")
    eq("quote 镜的主文字是 text",
       cp.primary_text({"type": "quote", "text": "改，就是重来。"}), "改，就是重来。")
    eq("不认识的类型没有主文字", cp.primary_text({"type": "mystery", "title": "x"}), "")
    eq("归一化抹掉标点与空白",
       cp.norm_text("同一 句，标点。"), cp.norm_text("同一句标点"))

    EDIT3 = {"fps": 30, "shots": [
        {"type": "bars", "dur": 4.0, "title": "同一 句，"},
        {"type": "bars", "dur": 4.0, "title": "另一句"},
        {"type": "bars", "dur": 4.0, "title": "同一句"},
    ]}
    eq("隔壁镜同句：默认只看左右各一镜", cp.text_dupes(EDIT3, 3), [])
    eq("隔一镜也算：window=2 能看见第 1 镜",
       [d["shot"] for d in cp.text_dupes(EDIT3, 3, window=2)], [1])
    eq("标点不同也算同一句（window=2 时第 3 镜 vs 第 1 镜）",
       cp.text_dupes(EDIT3, 3, window=2)[0]["text"], "同一 句，")
    eq("第 2 镜不重复", cp.text_dupes(EDIT3, 2, window=2), [])
    eq("越界镜号返回空", cp.text_dupes(EDIT3, 9), [])
    eq("没有主文字的镜返回空",
       cp.text_dupes({"shots": [{"type": "mystery"}, {"type": "mystery"}]}, 1), [])

    # ── 2. 并排图：左旧右新，缺一张就不产出 ───────────────────────
    a = TMP / "a.jpg"
    b = TMP / "b.jpg"
    Image.new("RGB", (270, 480), (20, 22, 30)).save(a)
    Image.new("RGB", (270, 480), (60, 120, 90)).save(b)
    cinfo = cc.build_compare(a, b, TMP / "cmp.jpg", title="第 3 镜",
                             meta="改：title · 重采第 3、4 镜 · 7.9 秒")
    ok("并排图落盘", (TMP / "cmp.jpg").is_file())
    ok("并排图是横的（两张并排）", cinfo and cinfo["size"][0] > 270 * 2, cinfo)
    im = Image.open(TMP / "cmp.jpg").convert("RGB")
    left_px = im.getpixel((cinfo["tile"][0] // 2 + 22, cinfo["size"][1] - 80))
    right_px = im.getpixel((22 + cinfo["tile"][0] + 26 + cinfo["tile"][0] // 2,
                            cinfo["size"][1] - 80))
    ok("左边是旧帧、右边是新帧（两半颜色不同）", left_px != right_px,
       (left_px, right_px))
    eq("缺旧帧就不产出（不贴空图）",
       cc.build_compare(TMP / "nope.jpg", b, TMP / "cmp2.jpg"), None)

    # ── 3. apply_patch：并排、查重、成本提醒、no-op ─────────────────
    import lanes.codev as lc

    SRC = {"title": "复查", "ar": "9:16", "fps": 30, "style": "signal", "shots": [
        {"type": "title", "dur": 5.0, "title": "第一句", "kicker": "P95"},
        {"type": "bars", "dur": 5.0, "title": "第二句",
         "items": [{"k": "甲", "v": 1}, {"k": "乙", "v": 0.2}]},
        {"type": "quote", "dur": 5.0, "text": "第三句", "by": "P95"},
    ]}
    run = TMP / "run"
    run.mkdir(parents=True, exist_ok=True)
    edit = cp.build(json.dumps(SRC, ensure_ascii=False), ar="9:16", fps=30)
    edit["estimate"] = cp.estimate(edit)
    (run / "edit_src.json").write_text(json.dumps(SRC, ensure_ascii=False), encoding="utf-8")
    (run / "edit.json").write_text(json.dumps(edit, ensure_ascii=False), encoding="utf-8")

    sdir = run / "frames" / "sample"
    sdir.mkdir(parents=True, exist_ok=True)
    import codev_render as cr
    for i, (idx, _t) in enumerate(cr.sample_points(edit)):
        Image.new("RGB", (270, 480), (20 + 30 * i, 30, 40)).save(
            sdir / ("%05d.jpg" % idx))

    real_sample = lc.codev_render.sample
    real_html = lc.codev_render.build_html
    calls = {"n": 0, "only": [], "keep": []}

    def fake_sample(e, out_dir, timeout=600, only=None, keep=False):
        calls["n"] += 1
        calls["only"].append(list(only) if only is not None else None)
        calls["keep"].append(bool(keep))
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        idxs = []
        for k, (idx, _t) in enumerate(cr.sample_points(e)):
            if only is not None and k not in only:
                continue
            Image.new("RGB", (270, 480), (20 + 30 * k, 30, 40 + 10 * calls["n"])).save(
                out_dir / ("%05d.jpg" % idx))
            idxs.append(idx)
        return {"mode": "samples", "want": len(idxs), "got": len(idxs),
                "idx": idxs, "ms": 900, "launch_ms": 600, "loop_ms": 300, "art": False}

    lc.codev_render.sample = fake_sample
    lc.codev_render.build_html = lambda *a, **k: None
    try:
        r1 = lc.apply_patch(run, "p95a", 2, {"title": "改过的第二句"})
        ok("改表成功", r1.get("ok") is True, r1.get("problems"))
        eq("只重采改动位及之后", r1.get("resampled"), [2, 3])
        eq("前面的镜复用", r1.get("reused"), 1)
        ok("用的是 keep 模式", calls["keep"][-1] is True, calls["keep"])
        eq("只重采改动位及之后（渲染器收到的 only）", calls["only"][-1], [1, 2])
        cmp_name = "patch_compare_2_1.jpg"
        ok("并排图落盘", (run / cmp_name).is_file(), cmp_name)
        ok("接口回带并排图名", (r1.get("compare") or {}).get("file") == cmp_name,
           r1.get("compare"))
        book = json.loads((run / "contact.sample.json").read_text(encoding="utf-8"))
        eq("改动账记下并排图", (book.get("patches") or [{}])[-1].get("cmp"), cmp_name)
        eq("旧帧另存了一份（重采会覆盖同一帧号）",
           len(list((run / "frames" / "sample_prev").glob("*.jpg"))), 1)
        eq("这一改不撞别人，dupes 为空", r1.get("dupes"), [])
        ok("成本账算出来了", (r1.get("cost") or {}).get("est_full_sec", 0) > 0,
           r1.get("cost"))

        # 改成和第 1 镜同一句（连标点都不一样）→ 当场提示，但照改不误
        r2 = lc.apply_patch(run, "p95a", 2, {"title": "第一句，"})
        ok("撞了隔壁镜：仍然改成功", r2.get("ok") is True, r2.get("problems"))
        eq("撞了隔壁镜：当场说出是第几镜",
           [d["shot"] for d in (r2.get("dupes") or [])], [1])
        ok("并排图按次数编号，不覆盖上一张",
           (r2.get("compare") or {}).get("file") == "patch_compare_2_2.jpg",
           r2.get("compare"))
        ok("第二张并排图也在", (run / "patch_compare_2_2.jpg").is_file())

        # 采样累计堆到整段预估的四成以上 → 直说"别再改了"
        book = json.loads((run / "contact.sample.json").read_text(encoding="utf-8"))
        est = (book.get("cost") or {}).get("est_full_sec") or 175
        book["sample_total_ms"] = int(est * 1000 * 0.45)
        (run / "contact.sample.json").write_text(
            json.dumps(book, ensure_ascii=False), encoding="utf-8")
        r3 = lc.apply_patch(run, "p95a", 2, {"title": "第三句改法"})
        cost = r3.get("cost") or {}
        ok("采样过 40%：成本账打上 warn", cost.get("warn") is True, cost)
        ok("采样过 40%：话里带 40%", "40%" in (r3.get("hint") or ""), r3.get("hint"))
        ok("采样过 40%：话里说别再改", "别再改" in (r3.get("hint") or "")
           or "不划算" in (r3.get("hint") or ""), r3.get("hint"))

        # no-op：原样提回来不算改，不重采不记账
        n_before = len(json.loads((run / "contact.sample.json")
                                  .read_text(encoding="utf-8")).get("patches") or [])
        n_calls = calls["n"]
        r4 = lc.apply_patch(run, "p95a", 2, {"title": "第三句改法", "dur": 5.0})
        ok("原样提回来 = no-op", r4.get("noop") is True, r4)
        eq("no-op 不重采", calls["n"], n_calls)
        eq("no-op 不记账", len(json.loads((run / "contact.sample.json")
                                        .read_text(encoding="utf-8")).get("patches") or []),
           n_before)
    finally:
        lc.codev_render.sample = real_sample
        lc.codev_render.build_html = real_html

    # ── 4. 门的时钟跟着表走：改一次续一次，最多三次 ─────────────────
    import job_runtime as jr
    store, lock = {}, threading.RLock()
    jr.bind_jobs(store, lock)
    # 门票是磁盘文件、按任务号命名：用固定号的话，上一次跑留下的票会让这一次
    # 一进 C3b 就"已确认过"（第一次写这条测试就撞上了）。
    jid = "p95gate_%d_%d" % (os.getpid(), int(time.time()))
    run2 = TMP / "run2"
    run2.mkdir(parents=True, exist_ok=True)
    (run2 / "edit.json").write_text(json.dumps(edit, ensure_ascii=False), encoding="utf-8")
    (run2 / "contact.sample.json").write_text(json.dumps({"shots": 3}), encoding="utf-8")
    store[jid] = {"id": jid, "lane": "codev", "status": "running",
                  "output_dir": str(run2), "config": {"codev_gate": 1}}

    class FakeStep(dict):
        def __init__(self):
            super().__init__({"name": "C3b 确认门", "status": "ok"})

    class FakeCtx:
        def __init__(self, out, cfg=None, jid_=""):
            self.output_path = Path(out)
            self.cfg = cfg or {}
            self.text = ""
            self.errors = []
            self.steps = [FakeStep()]
            self.job_id = jid_
            self._gate_abort = False
            self.note = 0
            self.notify = self._n

        def _n(self):
            self.note += 1

        def is_cancelled(self):
            return False

    c = FakeCtx(run2, cfg={"codev_gate": "1", "codev_gate_wait": "3"}, jid_=jid)
    err = []

    def _run_gate():
        try:
            lc._c3b_gate(c)
        except Exception as e:   # 不该抛：这条路径最后是"确认放行"
            err.append("%s: %s" % (type(e).__name__, e))

    th = threading.Thread(target=_run_gate)
    th.start()
    time.sleep(0.5)
    seen = []

    def _evs():
        try:
            d = json.loads((run2 / "gate.json").read_text(encoding="utf-8"))
            return [e.get("ev") for e in (d.get("events") or [])]
        except Exception:
            return []

    # 每一次修订都等它被门真的看见再下一次：门每 0.5 秒看一次修订号，
    # 两次修订挤在一个轮询间隔里会被合并成一次（真机上改一镜要八秒，撞不上）。
    # 判据看**账**而不是那句进度文案：文案每 2 秒被进度刷新覆盖一次，
    # 拿它当断言会变成"看运气"（第一次写这条测试就又撞上了）。
    for k in range(1, 5):
        jr._bump_gate_rev(jid, "改第 %d 镜（title）" % k)
        t_end = time.time() + 3.0
        while time.time() < t_end:
            e = _evs()
            if (k <= 3 and e.count("renew") >= k) or (k == 4 and e.count("renew_denied") >= 1):
                break
            time.sleep(0.05)
        seen.append(str(c.steps[-1].get("stdout") or ""))
    jr.gate_mark(jid, why="selftest")
    th.join(timeout=8)
    eq("门线程正常收在'确认'上", err, [])
    gp = run2 / "gate.json"
    ok("门落了账（gate.json）", gp.is_file(),
       {"err": err, "stdout": str(c.steps[-1].get("stdout") or "")[:200]})
    ok("续期那句话真的写过（进度文案会盖掉它，但改表当下必须说）",
       any("续期" in s for s in seen), seen)
    ok("确认那一句带续期次数", "续期 3 次" in (c.steps[-1].get("stdout") or ""),
       c.steps[-1])
    doc = (json.loads(gp.read_text(encoding="utf-8")) if gp.is_file() else {})
    evs = [e.get("ev") for e in (doc.get("events") or [])]
    eq("账上三次续期", evs.count("renew"), 3)
    eq("账上一次'不再延长'", evs.count("renew_denied"), 1)
    conf = [e for e in (doc.get("events") or []) if e.get("ev") == "confirm"]
    ok("确认事件记了从开门算的总时长", conf and conf[-1].get("waited_total") is not None,
       conf)
    ok("续期是真的把表改的时间等进去了（总时长远超一轮的 3 秒）",
       conf and float(conf[-1].get("waited_total") or 0) >= 1.6, conf)

    # 门的账：续期数与总时长要能从接口那层读到
    try:
        import handlers_lanes as hl
        led = hl._gate_ledger(run2)
        eq("门的账里续期 = 3", led.get("renewals"), 3)
        eq("门的账里'不再延长' = 1", led.get("renew_denied"), 1)
        ok("门的账里有总时长", led.get("waited_total") is not None, led)
        ok("门的账里有这一轮从什么时候开始", bool(led.get("since_at")), led)
    except Exception as e:
        ok("门的账能读", False, "%s: %s" % (type(e).__name__, e))
    # 清掉这次跑出来的门票文件，别给下一次留一张"已确认"的票
    try:
        (Path(jr._gate_ticket_path(jid))).unlink(missing_ok=True)  # type: ignore[arg-type]
    except Exception:
        pass

    # ── 5. 门的账：两条腿同时写，一条都不许丢（本批真机撞到的真缺陷）──────
    # 改表走 HTTP 线程、等门走管线线程，两边都"读—改—写" gate.json。
    # P95 真机连改六次之后，`opened_at` 变空、事件只剩最近几条——后写的把先写的盖掉了。
    gdir = TMP / "gateled"
    gdir.mkdir(parents=True, exist_ok=True)
    lc._gate_log(gdir, "open", wait_sec=600, shots=3)

    def _wr(tag):
        for i in range(20):
            lc._gate_log(gdir, "patch", shot=tag, fields=["text"], ms=i)

    ths = [threading.Thread(target=_wr, args=(k,)) for k in (1, 2)]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    gdoc = json.loads((gdir / "gate.json").read_text(encoding="utf-8"))
    eq("并发写：一条事件都不丢", len(gdoc.get("events") or []), 1 + 40)
    ok("并发写：开门时间还在", bool(gdoc.get("opened_at")), gdoc.get("opened_at"))
    ok("并发写：文件仍是完整 JSON（没被写坏）",
       isinstance(gdoc.get("events"), list), type(gdoc.get("events")))

    # ── 6. 接线：接口与页面都要真的用上这些字段 ─────────────────────
    hl_src = src_path("handlers_lanes.py").read_text(encoding="utf-8")
    js = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
    for key in ('"compare_url"', '"dupes"', '"hint"', '"renewals"'):
        ok("接口带 %s" % key, key in hl_src, key)
    ok("页面显示并排图", "cmpBlock" in js and "g.compare_url" in js)
    ok("页面把重复说出来", "的主文字一样" in js)
    ok("页面把 40% 说出来", "40%" in js)
    ok("页面写续期次数", "已续期" in js)
    ok("页面门的账分开说这一轮/一共", "waited_total" in js)
    ok("改表最多续期的上限是 3", lc.CODEV_RENEW_MAX == 3, lc.CODEV_RENEW_MAX)
    cv_src = src_of("lanes/codev.py")
    ok("codev 里有 gate.json 的写锁", "_GATE_LOCK" in cv_src)
    ok("门的账里镜号去重", "dict.fromkeys" in hl_src)

finally:
    import shutil
    shutil.rmtree(TMP, ignore_errors=True)

print("=" * 60)
if FAIL:
    print("PASS %d / FAIL %d" % (len(PASS), len(FAIL)))
    for x in FAIL:
        print("  ✗ %s" % x)
    print("有失败项")
    sys.exit(1)
print("P95 单测：%d 通过 / 0 失败" % len(PASS))
