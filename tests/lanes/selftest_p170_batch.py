# -*- coding: utf-8 -*-
"""P170 单测：5% 的命中率，不该付 100% 的钱。

P169 之后列表本体已经快了，但"第一发"还在付冤枉钱：
- 491 条任务里只有 16 条有 `.alive`，以前每条都去 stat 一次（4002ms）；
- 371 个目录里只有 19 个有 `cover.json`，以前逐条 is_file（13675ms）；
- 口播那边的"稿头"是字符串，`_sum_cached` 只收 dict，于是那一半从不进缓存；
- `_dir_sig` 的 memo 一律 2 秒，而列表每 2 秒轮询一次，等于每次重新 scandir 452 个目录。

这个测试盯的就是这四笔：汇总账能一次扫全、能按索引查、字符串也能落盘读回、
目录签名不再枚举子项。

跑法：python tests/lanes/selftest_p170_batch.py
"""
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for _p in (str(ROOT / "webapp"), str(ROOT / "scripts"), str(ROOT / "webapp" / "lanes")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.environ.setdefault("LANES_ROOT", str(ROOT))
os.environ.pop("SHUOHAO_NO_ALIVE_INDEX", None)
os.environ.pop("SHUOHAO_NO_COVER_INDEX", None)
os.environ.pop("SHUOHAO_NO_SUM_DISK", None)

PASS, FAIL = [], []


def ok(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print(f"  \u2713 {name}")
    else:
        FAIL.append(f"{name} | {detail}")
        print(f"  \u2717 {name}  {detail}")


TMP = Path(tempfile.mkdtemp(prefix="p170_"))

print("[1] 一份汇总账的读法（file_index）")
import file_index as FI  # noqa: E402

EMPTY = lambda: {"v": 1, "rows": {}}  # noqa: E731
p1 = TMP / "fi" / "index.json"
FI.save(p1, {"rows": {"a": 1}}, 1)
ok("写完能读回", (FI.load(p1, 1, EMPTY).get("rows") or {}) == {"a": 1})
t0 = time.perf_counter()
for _ in range(200):
    FI.load(p1, 1, EMPTY)
ms = (time.perf_counter() - t0) * 1000.0
print("     200 次读 %.0f ms（每次 %.2f ms）" % (ms, ms / 200.0))
ok("同一份文件连续读不重复解析（(mtime,size) 复用）", ms < 80, f"{ms:.0f}ms")

FI.save(p1, {"rows": {"a": 2}}, 1)
ok("重写之后读到的是新的", (FI.load(p1, 1, EMPTY).get("rows") or {}) == {"a": 2})
FI.save(TMP / "fi" / "bad.json", {"rows": {"x": 1}}, 99)
ok("版本号不符就当空账", (FI.load(TMP / "fi" / "bad.json", 1, EMPTY).get("rows") or {}) == {})
ok("有 stamp 节流常量", hasattr(FI, "_STAMP_TTL") and FI._STAMP_TTL > 0)
p2 = TMP / "fi" / "live.json"
FI.save(p2, {"n": 1}, 1)
FI.load(p2, 1, EMPTY)
p2.write_text(json.dumps({"v": 1, "n": 2}), encoding="utf-8")
_win = FI.load(p2, 1, EMPTY)
ok("节流窗口内先读到旧的（半个秒的事，列表本身就是两秒轮询）", _win.get("n") == 1, str(_win)[:60])
time.sleep(0.6)
ok("过了节流窗口，外部改写能读到新内容",
   FI.load(p2, 1, EMPTY).get("n") == 2, str(FI.load(p2, 1, EMPTY))[:80])
FI.drop(p1)
ok("drop 只丢缓存，不删文件（重读回到磁盘那份）",
   (FI.load(p1, 1, EMPTY).get("rows") or {}) == {"a": 2})
ok("cached_paths 是个列表", isinstance(FI.cached_paths(), list))

print()
print("[2] 探活账：491 条只查表，不再逐条 stat")
import alive_index as AI  # noqa: E402

JD = TMP / "jobs"
JD.mkdir(parents=True, exist_ok=True)
for i in range(60):
    (JD / f"job{i:03d}.alive").write_text(
        json.dumps({"ok": True, "dead": [0] * i, "at": f"2026-12-31 2{i % 10}:00:00"}),
        encoding="utf-8")
n_built = AI.build_from_dir(JD)
ok("一次扫描建出 60 条", n_built == 60, str(n_built))
idx = AI.load(JD)
ok("建完立刻能 load 到 60 条", len(idx.get("entries") or {}) == 60)

real_scandir = os.scandir
count = {"n": 0}


def _count_scandir(path="."):
    count["n"] += 1
    return real_scandir(path)


os.scandir = _count_scandir
try:
    d, n, at = AI.ok("job007", JD, idx)
finally:
    os.scandir = real_scandir
ok("按索引查与 .alive 里的一致", (d, n) == (True, 7), f"{d} {n}")
ok("查一次目录都不枚举", count["n"] == 0, f"{count['n']}")
d2, n2, _ = AI.ok("job999", JD, idx)
ok("账上没有的就是没探过（None，不是 False）", d2 is None and n2 is None, f"{d2} {n2}")
AI.register("jobnew", {"ok": True, "dead": [1, 2, 3], "at": "2026-12-31 23:00:00"}, JD)
ok("register 之后账上有它", "jobnew" in (AI.load(JD).get("entries") or {}))
d3, n3, _ = AI.ok("jobnew", JD)
ok("register 写进去的能查出来 3 条", (d3, n3) == (True, 3), f"{d3} {n3}")
drop = AI.prune([f"job{i:03d}" for i in range(5)], JD)
ent_now = AI.load(JD).get("entries") or {}
ok("prune 只留点名的", set(ent_now) <= {f"job{i:03d}" for i in range(5)}, f"{drop} {sorted(ent_now)[:6]}")
ok("开关名在源码里", "SHUOHAO_NO_ALIVE_INDEX" in
   (ROOT / "webapp" / "alive_index.py").read_text(encoding="utf-8"))
ok("有上限与裁剪", hasattr(AI, "MAX_ROWS") and AI.MAX_ROWS >= 4000)

print()
print("[3] 覆盖账：按目录名补，不按路径逐个 stat")
import cover_index as CI  # noqa: E402

CI.project_root = lambda: TMP
out = TMP / "output"
(out / "run-a").mkdir(parents=True, exist_ok=True)
(out / "run-b").mkdir(parents=True, exist_ok=True)
(out / "_tests" / "p132" / "prev-x").mkdir(parents=True, exist_ok=True)
for rel in ("run-a", "run-b", "_tests/p132/prev-x"):
    (out / rel / "cover.json").write_text(
        json.dumps({"span": 465, "rendered_span": 180, "copied_span": 285, "rounds": 7}),
        encoding="utf-8")
RELA = CI.rel_of(out / "run-a")
ok("rel_of 能从绝对路径推出相对写法", RELA and RELA.endswith("run-a"), RELA)
ok("register 进索引", CI.register(str(out / "run-a"), {"span": 3, "rendered_span": 1}, JD) is True)
got = CI.get(RELA, JD)
ok("register 写的能查到", got and got.get("span") == 3, str(got))
ok("span<=0 的不登记", CI.register(str(out / "run-b"), {"span": 0}, JD) is False)
found, skipped, broke = CI.backfill(JD, gate=None, root=TMP)
ok("backfill 一次扫完（含 _tests 下第二层）", found >= 2 and broke is False, f"{found}/{skipped}/{broke}")
RELS = [CI.rel_of(out / x) for x in ("run-a", "run-b", "_tests/p132/prev-x")]
ok("补完之后三个都能查到", all(CI.get(r, JD) for r in RELS),
   str([bool(CI.get(r, JD)) for r in RELS]))
ok("没跑过的目录查不到", CI.get("run-zzz", JD) is None)
ok("gate 立刻让路就停", CI.backfill(JD, gate=lambda i: True, root=TMP)[2] is True)
ok("开关名在源码里", "SHUOHAO_NO_COVER_INDEX" in
   (ROOT / "webapp" / "cover_index.py").read_text(encoding="utf-8"))

print()
print("[4] 摘要账落盘：字符串也要能读回来")
import handlers_lanes as HL  # noqa: E402
from _src import src_norm, src_of, src_path      # noqa: E402  P189：handlers_jobs 已拆子包；P191 拆包后读碎片拼接；P191 拆包后读碎片拼接

src_hl = src_path("handlers_lanes.py").read_text(encoding="utf-8")
ok("有盘上那一层的版本号", "_SUM_DISK_VER" in src_hl)
ok("有 write 节流", "_SUM_DISK_EVERY" in src_hl)
ok("有上限", "_SUM_DISK_MAX" in src_hl)
ok("_cacheable 收字符串", HL._cacheable("一句话稿头") is True)
ok("_cacheable 收数字与布尔", HL._cacheable(12) is True and HL._cacheable(1.5) is True
   and HL._cacheable(False) is True)
ok("_cacheable 不收 None", HL._cacheable(None) is False)
ok("_clone 对字符串返回等值", HL._clone("一句话稿头") == "一句话稿头")

HL._SUM_DISK.clear()
HL._SUM_DISK.update({"on": True, "doc": {"v": HL._SUM_DISK_VER, "entries": {}},
                     "dirty": 0, "loaded": True, "rows": 0})
HL._SUM_DISK["doc"]["entries"] = {}
HL._sum_disk_put("_script_head_of", TMP / "sum-test", (1,), 600.0, "第一句台词\u2026")
got = HL._sum_disk_get("_script_head_of", TMP / "sum-test", (1,))
ok("字符串落了盘也能读回（包 _raw）", got == "第一句台词\u2026", repr(got)[:60])
HL._sum_disk_put("_talk_summary", TMP / "sum-test", (1,), 600.0, {"title": "x", "shots": 3})
got2 = HL._sum_disk_get("_talk_summary", TMP / "sum-test", (1,))
ok("dict 往返不变", got2 == {"title": "x", "shots": 3}, str(got2)[:60])
ok("签名不等就是没有", HL._sum_disk_get("_talk_summary", TMP / "sum-test", (2,)) is HL._MISS)
ok("没算过的是没有", HL._sum_disk_get("_talk_summary", TMP / "never", (1,)) is HL._MISS)
HL._sum_disk_flush(force=True)
ok("force 之后真的写盘了", HL._sum_disk_path().exists())
back = json.loads(HL._sum_disk_path().read_text(encoding="utf-8"))
ok("落盘的稿头是包了 _raw 的", any(isinstance((v or {}).get("data"), dict)
                                  and "_raw" in (v or {}).get("data")
                                  for v in (back.get("entries") or {}).values()))
ok("统计三档存在", set(HL._sum_stat()) >= {"mem", "disk", "live"}, str(HL._sum_stat()))

print()
print("[5] 目录签名不再枚举子项")
body = src_hl.split("def _dir_sig")[1].split("def _sum_cached")[0]
ok("_dir_sig 不再枚举子项", "for _e in os.scandir" not in body and "st_mtime_ns" in body)
count["n"] = 0
os.scandir = _count_scandir
try:
    sig = HL._dir_sig(TMP)
finally:
    os.scandir = real_scandir
ok("算签名一次目录都不枚举", count["n"] == 0, f"{count['n']}")
ok("签名只认目录自身的 mtime", isinstance(sig, tuple) and len(sig) == 1, str(sig))
HL._SIG_CACHE.clear()
t0 = time.perf_counter()
HL._dir_sig(TMP)
first = (time.perf_counter() - t0) * 1000.0
t0 = time.perf_counter()
for _ in range(200):
    HL._dir_sig(TMP)
warm = (time.perf_counter() - t0) * 1000.0
print("     首调 %.3f ms，memo 命中 200 次 %.3f ms" % (first, warm))
ok("memo 命中比首调便宜", warm < (first * 200.0))

print()
print("[6] 账要能看见：三个 header / 五个 timing 字段")
src_hj = (src_path("handlers_jobs.py")).read_text(encoding="utf-8")
ok("主站列表有 build 账", "X-List-Build-Ms" in src_hj)
ok("主站列表有装饰账", "X-List-Decor" in src_hj)
ok("索引读盘在请求内复用（循环外 load 一次）", "_alive_idx" in src_hj and "_cover_idx" in src_hj)
for k in ("sum_mem", "sum_disk", "sum_live", "sum_asked", "sum_disk_rows"):
    ok(f"支路列表 timing 有 {k}", f'"{k}"' in src_hl, k)
js = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
ok("前端会显示摘要来源三档", "摘要来源" in js)
ok("前端区分 内存/盘上/真算", ("内存" in js and "盘上" in js and "真算" in js))

print()
print("[7] 预热上限：账便宜了，就敢全量")
ok("SHUOHAO_WARM_MAX 默认 600", 'os.environ.get("SHUOHAO_WARM_MAX") or 600' in src_hl)
ok("有人认这个开关", "SHUOHAO_NO_SUM_DISK" in src_hl)

print()
print("[8] 收尾：临时目录清掉")
shutil.rmtree(TMP, ignore_errors=True)
ok("临时目录已删", not TMP.exists())

print()
print("=" * 60)
print(f"PASS {len(PASS)}  FAIL {len(FAIL)}")
for f in FAIL:
    print("  \u2717", f)
sys.exit(0 if not FAIL else 1)
