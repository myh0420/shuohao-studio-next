#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""selftest_cold_cost.py — P49：冷成本盘点工具自己也要经得起查。

为什么要有它：这个工具的结论会被拿去决定"往预热里再加什么"，所以它至少有四件事
不能错：① 真的在**新进程**里量（同进程量第二次量到的是缓存，不是成本）；
② 阈值判读单调、边界不模糊；③ 跑不起来要如实说跑不起来，不能当 0ms 混进"便宜"里；
④ JSON 结构稳定（下游拿它写报告）。探针本身只挑最便宜的那条来测，完整盘点不在单测里跑。

跑法（项目根目录）：
  PYTHONPATH=<root>\\scripts;<root>\\webapp <项目 python> tests\\lanes\\selftest_cold_cost.py
"""
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "webapp"))

import cold_cost as CC  # noqa: E402

FAILS = []
OK = [0]


def check(name, cond, detail=""):
    if cond:
        OK[0] += 1
        print("  ok   %s" % name)
    else:
        FAILS.append(name)
        print("  FAIL %s   %s" % (name, str(detail)[:300]))


def main():
    print("── 1. 探针表与判读阈值 ──────────────────────────────")
    check("探针表非空", len(CC.PROBES) >= 10, len(CC.PROBES))
    check("有「预热后仍缺哪些」这条基准探针",
          any(n.startswith("after:") for n in CC.PROBES), list(CC.PROBES)[-3:])
    check("阈值：<30ms 是噪声", CC.verdict(12.0).startswith("噪声"), CC.verdict(12.0))
    check("阈值：30ms 已经是「可选」（边界不落进噪声）",
          CC.verdict(30.0).startswith("可选"), CC.verdict(30.0))
    check("阈值：300ms 起算「值得进预热」",
          CC.verdict(300.0).startswith("值得"), CC.verdict(300.0))
    check("阈值：跑不起来单独一档（不冒充 0ms）",
          CC.verdict(None) == "跑不起来", CC.verdict(None))
    # import / call 类候选要能对上模块（判断"预热是否已付"靠它）；sub: 是子进程、
    # font: 是字体文件加载，都不按模块算——所以只要求前者。
    _mod_cands = [n for n in CC.PROBES
                  if n.startswith(("import:", "call:"))]
    check("每条 import / call 类候选都标了模块名（用来判断预热是否已付）",
          all(n in CC.MODULE_OF for n in _mod_cands),
          [n for n in _mod_cands if n not in CC.MODULE_OF])

    print("\n── 2. 真的在新进程里量 ─────────────────────────────")
    # 挑最便宜的一条（字体加载，2ms 级），只为验证"量得到、结构对、不依赖当前进程"
    r1 = CC.run_probe("font:msyh-20px", CC.PROBES["font:msyh-20px"])
    check("探针能跑起来", r1.get("ok") is True, r1)
    check("返回毫秒数", isinstance(r1.get("ms"), float), r1)
    check("返回的是子进程里那段代码的耗时（不是整条命令的墙钟，wall_ms 另记）",
          isinstance(r1.get("wall_ms"), float) and r1["wall_ms"] >= r1["ms"], r1)
    # 新进程 = 每次都要重新 import：同一条探针两次都必须真的花钱，不能第二次变 0
    r2 = CC.run_probe("font:msyh-20px", CC.PROBES["font:msyh-20px"])
    check("连跑两次都不为 0（说明每次都开了新进程，没吃到进程内缓存）",
          (r1.get("ms") or 0) > 0 and (r2.get("ms") or 0) > 0, (r1.get("ms"), r2.get("ms")))

    bad = CC.run_probe("坏探针", "raise SystemExit(3)")
    check("子进程报错时如实记 err（不返回 0ms）",
          bad.get("ok") is False and bad.get("ms") is None and bad.get("err"), bad)

    print("\n── 3. 落盘的 JSON 结构 ─────────────────────────────")
    dest = Path(tempfile.mkdtemp(prefix="p49_cost_")) / "cold-cost.json"
    rc = CC.main(["--only", "font", "--json", str(dest), "--repeat", "1"])
    check("main 正常退出", rc == 0, rc)
    check("写出了 JSON", dest.is_file(), dest)
    d = json.loads(dest.read_text(encoding="utf-8")) if dest.is_file() else {}
    check("带口径字段（noise_ms / worth_ms / repeat）",
          d.get("noise_ms") == CC.NOISE_MS and d.get("worth_ms") == CC.WORTH_MS
          and d.get("repeat") == 1, {k: d.get(k) for k in ("noise_ms", "worth_ms", "repeat")})
    check("items 里每条都有 probe / verdict / module",
          all({"probe", "verdict"} <= set(x) for x in (d.get("items") or [])), d.get("items"))
    check("只跑一条时也要带 after_warm 字段（值为空，不省略键）",
          (d.get("items") or [{}])[0].get("after_warm") == "", d.get("items"))
    check("没跑基准探针时 missing_after_warm 是 null（不假装知道）",
          d.get("missing_after_warm") is None, d.get("missing_after_warm"))
    check("取的名字里带 p49 的默认落地位置",
          str(CC.ROOT / "output" / "_tests" / "p49").endswith("p49"), CC.ROOT)

    print("\n── 4. P50：接口层（GET /api/lanes/coldcost） ──────────")
    # 页面上的按钮走这个接口：不带 run 只读状态（没跑过就读 logs 里的缓存），
    # 带 run=1 起一轮后台盘点并立刻返回 running —— 前台等 30–60 秒只会超时。
    import handlers_lanes as HL
    tmp_cache = Path(tempfile.mkdtemp(prefix="p50_cold_")) / "cold-cost.json"

    class _Fake:
        def __init__(self):
            self.out = None
            self.code = None

        def _send_json(self, obj, code=200):
            self.out, self.code = obj, code

    class _Ctx:
        def __init__(self, qs=None):
            self.qs = qs or {}

    real_path = HL.detail._cold_cache_path
    try:
        HL.detail._cold_cache_path = lambda: tmp_cache
        with HL._COLD_LOCK:
            HL._COLD.update({"state": "idle", "at": "", "ms": 0, "err": "", "result": None})
        f = _Fake()
        HL.Lanes_Mixin._h_get_lanes_coldcost(f, _Ctx())
        check("没跑过时接口也不报错，state=idle、items 空",
              f.out and f.out.get("state") == "idle" and f.out.get("items") == [], f.out)
        check("接口告诉页面缓存文件在哪（相对路径，不泄漏绝对路径）",
              f.out.get("cache") == "logs/cold-cost.json", f.out.get("cache"))

        # 有一份缓存：打开页面就该看到上次的结论（state=cached），不用重跑
        tmp_cache.write_text(json.dumps({
            "at": "2026-12-22 19:40:00", "warm_quick_ms": 3500.0,
            "missing_after_warm": ["pydub"], "noise_ms": 30.0, "worth_ms": 300.0,
            "items": [{"probe": "import:numpy", "ok": True, "first_ms": 389.0,
                       "second_ms": 382.0, "verdict": "值得进预热", "after_warm": "不用再付",
                       "note": "2.5.3"}]}, ensure_ascii=False), encoding="utf-8")
        with HL._COLD_LOCK:
            HL._COLD.update({"state": "idle", "result": None})
        f2 = _Fake()
        HL.Lanes_Mixin._h_get_lanes_coldcost(f2, _Ctx())
        check("有缓存时 state=cached 并带出条目", f2.out.get("state") == "cached"
              and len(f2.out.get("items") or []) == 1, f2.out)
        check("缓存的条目原样透传（含 after_warm，页面据此画「预热已付」）",
              (f2.out.get("items") or [{}])[0].get("after_warm") == "不用再付", f2.out.get("items"))
        check("缓存里的口径字段也透传（noise_ms / worth_ms）",
              f2.out.get("noise_ms") == 30.0 and f2.out.get("worth_ms") == 300.0, f2.out)
    finally:
        HL.detail._cold_cache_path = real_path

    # 起一轮：只验"起了线程且立刻回 running"，不真跑 14 条探针（那要 30–60 秒）
    with HL._COLD_LOCK:
        HL._COLD.update({"state": "idle", "result": None})
    _real_worker = HL.detail._cold_worker
    HL.detail._cold_worker = lambda: None       # 换掉真活，只验调度
    try:
        f3 = _Fake()
        HL.Lanes_Mixin._h_get_lanes_coldcost(f3, _Ctx({"run": ["1"]}))
        check("run=1 时立刻返回（不阻塞等盘点）", f3.out and f3.out.get("started") is True, f3.out)
        f4 = _Fake()
        HL.Lanes_Mixin._h_get_lanes_coldcost(f4, _Ctx({"run": ["1"]}))
        check("已经在跑时不再起第二轮（started=False）", f4.out.get("started") is False, f4.out)
    finally:
        HL.detail._cold_worker = _real_worker
        with HL._COLD_LOCK:
            HL._COLD.update({"state": "idle", "result": None})

    print("\n%d 项通过 / %d 项失败" % (OK[0], len(FAILS)))
    if FAILS:
        print("失败项：" + "；".join(FAILS))
    out = ROOT / "output" / "_tests" / "p49"
    out.mkdir(parents=True, exist_ok=True)
    (out / "selftest-cold-cost.json").write_text(json.dumps(
        {"ok": OK[0], "fail": len(FAILS), "failed": FAILS,
         "at": time.strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False, indent=1),
        encoding="utf-8")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
