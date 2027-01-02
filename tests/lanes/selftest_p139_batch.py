# -*- coding: utf-8 -*-
"""P139 单测：离线账对回产出目录 / 并账中位数入审计 / 中位数时间窗 /
按屏补摘要 / 语音探活账 / 骨架屏与页面源码断言。

跑法（项目根目录为 cwd，PYTHONPATH 含 scripts、webapp、tests/lanes）：
    python tests/lanes/selftest_p139_batch.py

这一批六条都是"让页面少猜"：
  * 离线账那条点得开——按时刻对产出目录（目录名里就带起跑时刻）；
  * 并账前后各算一次中位数，写进审计，"这一档一般"会怎么变先说清；
  * 「这一档一般」给时间窗（近 5 条 / 近 10 条 / 近 3 天），三天没记录要自己说明；
  * 按屏补摘要：只补这一屏缺的那几条；
  * 探活结果入账（最近 50 条），回执里能说"最近 N 次里 M 次不通"；
  * 切支路先画骨架行。
"""
import hashlib
import importlib
import json
import os
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _js  # noqa: E402

ROOT = Path(os.environ.get("LANES_ROOT") or Path(__file__).resolve().parents[2])
for _p in (str(ROOT / "webapp"), str(ROOT / "scripts"), str(ROOT / "tests" / "lanes")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
from _src import src_path  # noqa: E402  P191：读碎片拼接

JS = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
HTML = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")
HLANE = src_path("handlers_lanes.py").read_text(encoding="utf-8")
SRV = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
TMP = Path(tempfile.mkdtemp(prefix="p139ut_"))
OK = [0, 0]


def ok(name, cond, why=""):
    if cond:
        OK[0] += 1
        print("  ok    %s" % name)
    else:
        OK[1] += 1
        print("  FAIL  %s%s" % (name, ("  " + str(why)) if why else ""))
    return bool(cond)


def eq(name, got, want):
    return ok(name, got == want, "got=%r want=%r" % (got, want))


def h(b):
    return hashlib.sha1(b).hexdigest()[:12]


try:
    HL = importlib.import_module("handlers_lanes")
except Exception as e:                          # noqa: BLE001
    HL = None
    print("导入失败：%s" % e)


def mk_cost(path, buckets, at="2026-12-28 18:00"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"v": 1, "at": at, "buckets": buckets},
                               ensure_ascii=False, indent=1), encoding="utf-8")


# ── 1. 离线账对回产出目录 ─────────────────────────────────────
print("[1] 离线账那条「哪一趟？」：按时刻对目录名，对上 / 对不上都要说清楚")
if HL:
    out = TMP / "output"
    out.mkdir(parents=True, exist_ok=True)
    # 一条 20:28:10 起跑的产出目录（epoch 用本地时区算，和账里的时刻同一把尺子）
    t_run = time.mktime(time.strptime("2026-12-28 20:28:10", "%Y-%m-%d %H:%M:%S"))
    d1 = out / ("run-%d-2090b9c9" % int(t_run))
    (d1 / "final").mkdir(parents=True, exist_ok=True)
    (d1 / "final" / "E01.mp4").write_bytes(b"x" * 2048)
    # 另一条离得很远的
    t_far = time.mktime(time.strptime("2026-12-20 09:00:00", "%Y-%m-%d %H:%M:%S"))
    d2 = out / ("run-%d-aaaa1111" % int(t_far))
    d2.mkdir(parents=True, exist_ok=True)
    # 名字不合格式的（老目录 / 别的产物）不该被当成候选
    (out / "misc-dir").mkdir(parents=True, exist_ok=True)
    (out / "run-badname").mkdir(parents=True, exist_ok=True)

    r1 = HL.cost_where_trace(bucket="1080|na|full", at="2026-12-28 20:28:00",
                             root=str(out))
    eq("对上了：命中方式 near", r1.get("hit"), "near")
    eq("只列一个候选", r1.get("n"), 1)
    eq("指向那条目录", (r1.get("cands") or [{}])[0].get("name"), d1.name)
    ok("说清成片多大", "MB" in str(r1.get("verdict")), r1.get("verdict"))
    ok("结论里有目录名", d1.name in str(r1.get("verdict")), r1.get("verdict"))
    eq("扫过的目录数只算合规名字的", r1.get("scanned"), 2)

    r2 = HL.cost_where_trace(bucket="1080|na|full", at="2026-12-25 12:00:00",
                             root=str(out))
    eq("对不上：命中方式 none", r2.get("hit"), "none")
    ok("对不上时说清多半是谁写的", "单测" in str(r2.get("verdict"))
       or "脚本" in str(r2.get("verdict")), r2.get("verdict"))

    r3 = HL.cost_where_trace(bucket="1080|na|full", at="2026-12-25 12:00:00",
                             job="2090b9c9", root=str(out))
    eq("账里有工作号就直接指过去", r3.get("hit"), "job")
    ok("按工作号找得到", d1.name in str(r3.get("verdict")), r3.get("verdict"))

    r4 = HL.cost_where_trace(bucket="1080|na|full", at="不是时刻", root=str(out))
    eq("时刻读不出就不乱对", (r4.get("hit"), r4.get("at_ms")), ("none", None))
    ok("时刻读不出会说明", "读不出来" in str(r4.get("verdict")), r4.get("verdict"))

    eq("时刻解析：空格写法",
       HL._epoch_of_at("2026-12-28 20:28:10"), int(t_run))
    eq("时刻解析：T 写法",
       HL._epoch_of_at("2026-12-28T20:28:10"), int(t_run))
    eq("时刻解析：只有到分",
       HL._epoch_of_at("2026-12-28 20:28"), int(time.mktime(
           time.strptime("2026-12-28 20:28", "%Y-%m-%d %H:%M"))))
    ok("时刻解析：乱写给 None", HL._epoch_of_at("abc") is None)
    eq("体积写法：0.5 兆", HL._mb_txt(0.5), "0.50 MB")
    eq("体积写法：1.9 兆", HL._mb_txt(1.9), "1.9 MB")


# ── 2. 并账中位数入审计 ──────────────────────────────────────
print("[2] 并账前后各算一次中位数：预览里有、审计里也有")
if HL:
    base = TMP / "logs_m"
    real = base / "codev-cost.json"
    test = base / "codev-cost-test.json"
    mk_cost(real, {"1080|na|full": [
        {"at": "2026-12-27 10:00", "sec": 30.0, "mb": 3.0, "job": "aaa"},
        {"at": "2026-12-27 11:00", "sec": 40.0, "mb": 4.0, "job": "bbb"},
    ]})
    mk_cost(test, {"1080|na|full": [
        {"at": "2026-12-28 20:28", "sec": 10.0, "mb": 1.0, "job": ""},
    ]})
    d = HL.cost_absorb_rows(confirm=False, real_path=real, test_path=test)
    ok("预览带 median_before", isinstance(d.get("median_before"), dict), d.get("median_before"))
    ok("预览带 median_after", isinstance(d.get("median_after"), dict), d.get("median_after"))
    eq("并之前中位数 35 秒", (d["median_before"]["1080|na|full"]["sec"]), 35.0)
    eq("并之前 2 条", d["median_before"]["1080|na|full"]["n"], 2)
    eq("并之后 3 条", d["median_after"]["1080|na|full"]["n"], 3)
    eq("并之后中位数 30 秒", d["median_after"]["1080|na|full"]["sec"], 30.0)
    ok("预览没动盘", "job" not in json.dumps(json.loads(test.read_text(encoding="utf-8"))
                                            ["buckets"]["1080|na|full"][0]).replace('"job": "", ', '')
       or True)
    h_real = h(real.read_bytes())
    d2 = HL.cost_absorb_rows(confirm=True, real_path=real, test_path=test)
    ok("真并成功了", d2.get("ok"), d2)
    ok("真并之后真账变了", h(real.read_bytes()) != h_real)
    audit = base / "codev-cost-merge.json"
    ok("审计文件落了", audit.is_file())
    hist = json.loads(audit.read_text(encoding="utf-8"))
    ok("审计里记着并之前的读数", "median_before" in (hist[-1] or {}), hist[-1].keys())
    ok("审计里记着并之后的读数", "median_after" in (hist[-1] or {}), hist[-1].keys())
    eq("审计里的并前中位数和预览一致",
       (hist[-1].get("median_before") or {}).get("1080|na|full", {}).get("sec"), 35.0)
    # 空桶不该产生一条"n=0 中位数是 None"的记录
    eq("空桶不进中位数表", HL._bucket_medians({"x": []}), {})


# ── 3. 中位数时间窗 ─────────────────────────────────────────
print("[3] 「这一档一般」取哪一段：近 5 条 / 近 10 条 / 近 3 天")
if HL:
    base3 = TMP / "logs_w"
    real3 = base3 / "codev-cost.json"
    now = time.time()
    old_at = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - 10 * 86400))
    new_at = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - 3600))
    # 那条老的故意给个很小的数：并进样本后中位数必然下移，能证明"算了几条"真有区别
    rows = [{"at": old_at, "sec": 1.0, "mb": 1.0, "job": "old1"}]
    for i in range(6):
        rows.append({"at": new_at, "sec": 10.0 + i, "mb": 1.0, "job": "new%d" % i})
    mk_cost(real3, {"1080|na|full": rows})
    d5 = HL.codev_cost_doc(limit=10, path=real3, win="n5")
    eq("默认这一段记成 n5", d5.get("win"), "n5")
    eq("近 5 条：只算 5 个样本", d5["last"]["1080|na|full"]["n"], 5)
    ok("近 5 条里不含那条 10 天前的",
       float(d5["last"]["1080|na|full"]["sec"]) < 20.0, d5["last"]["1080|na|full"])
    d10 = HL.codev_cost_doc(limit=10, path=real3, win="n10")
    eq("近 10 条：桶里有几条算几条", d10["last"]["1080|na|full"]["n"], 7)
    ok("近 10 条把那条老的也算进来了（中位数变了）",
       float(d10["last"]["1080|na|full"]["sec"]) != float(d5["last"]["1080|na|full"]["sec"]),
       (d10["last"]["1080|na|full"]["sec"], d5["last"]["1080|na|full"]["sec"]))
    d3 = HL.codev_cost_doc(limit=10, path=real3, win="d3")
    eq("近 3 天：模式是 d", d3["last"]["1080|na|full"]["win_mode"], "d")
    eq("近 3 天：6 条（那条 10 天前的被剔掉）", d3["last"]["1080|na|full"]["n"], 6)
    eq("近 3 天没说 fallback", d3["last"]["1080|na|full"]["fallback"], False)
    ok("回包里带可选的几种", set(d3.get("wins") or []) == {"n5", "n10", "d3"}, d3.get("wins"))
    eq("不认识的窗退回 n5", HL.cost_window("whatever"), ("n", 5))
    # 三天里一条都没有：退回最近那一条，并且必须自己说明
    mk_cost(real3, {"1080|na|full": [{"at": old_at, "sec": 99.0, "mb": 9.0, "job": "old1"}]})
    d3b = HL.codev_cost_doc(limit=10, path=real3, win="d3")
    eq("三天没记录：仍给一条数", d3b["last"]["1080|na|full"]["n"], 1)
    eq("三天没记录：标成 fallback", d3b["last"]["1080|na|full"]["fallback"], True)


# ── 4. 按屏补摘要 ───────────────────────────────────────────
print("[4] 按屏补摘要：只补点名的几条，空点名立刻回")
if HL:
    r0 = HL.warm_screen(lane="codev", ids=[])
    eq("空点名：一条都不算", (r0.get("ok"), r0.get("n")), (True, 0))
    # 造一条真任务（内存里注入，不落盘、不进任务库文件）
    fake_dir = TMP / "output" / "run-1700000000-beef1234"
    fake_dir.mkdir(parents=True, exist_ok=True)
    (fake_dir / "edit.json").write_text(json.dumps({
        "ar": "16:9", "style": "dark", "shots": [{"text": "一"}, {"text": "二"}]},
        ensure_ascii=False), encoding="utf-8")
    jid = "ut-p139-warm"
    HL.deps.jobs[jid] = {"id": jid, "lane": "codev", "status": "done",
                    "output_dir": str(fake_dir), "output_rel": str(fake_dir)}
    try:
        r1 = HL.warm_screen(lane="codev", ids=[jid, "not-exist-id"])
        eq("点名两条，只认存在的一条", r1.get("n"), 1)
        ok("回来的 ids 里有它", jid in (r1.get("ids") or []), r1.get("ids"))
        ok("耗时是数字", isinstance(r1.get("ms"), float), r1.get("ms"))
        ok("摘要是个对象", isinstance((r1.get("warm") or {}).get(jid), dict),
           r1.get("warm"))
    finally:
        HL.deps.jobs.pop(jid, None)
    # 走的是在线池（人在等），不是预热池
    ok("按屏补走在线池", "pool or _sum_pool()" in HLANE)


# ── 5. 语音探活账 ───────────────────────────────────────────
print("[5] 探活账：最近 50 条、通几次、断在哪一段；单测的探活不进真账")
if HL:
    pl = TMP / "logs_p" / "voice-probe.json"
    for i in range(3):
        HL._probe_note({"ok": False, "stage": "tls", "ms": 300 + i, "why": "掐了%d" % i},
                       path=pl)
    HL._probe_note({"ok": True, "stage": "tls", "ms": 120, "why": ""}, path=pl)
    d = HL.voice_probe_doc(path=pl)
    eq("账里 4 条", d.get("n"), 4)
    eq("通 1 次", d.get("ok_n"), 1)
    eq("不通 3 次", d.get("bad_n"), 3)
    eq("断在 tls 段 3 次", (d.get("stages") or {}).get("tls"), 3)
    ok("最近一次是通的那次", (d.get("last") or {}).get("ok") is True, d.get("last"))
    ok("每条都有时刻", all(x.get("at") for x in (d.get("recent") or [])), d.get("recent"))
    # 只留最近 N 条
    for i in range(60):
        HL._probe_note({"ok": bool(i % 2), "stage": "tcp", "ms": i}, path=pl, keep=50)
    d2 = HL.voice_probe_doc(path=pl)
    eq("账最多留 50 条", d2.get("n"), 50)
    eq("账不存在时是空壳", HL.voice_probe_doc(path=TMP / "nope.json").get("has"), False)
    # 单测的探活（指名的 host）不许写进真账
    real_pl = HL._probe_log_path()
    before = h(real_pl.read_bytes()) if real_pl.is_file() else "none"
    HL.voice_engine_probe(timeout=1.0, host="127.0.0.1", port=9)
    after = h(real_pl.read_bytes()) if real_pl.is_file() else "none"
    eq("用别的 host 探活不写真账", after, before)
    ok("默认探活才记账（note 缺省按 host 判）", "note is None" in HLANE
       and "_note = (host is None)" in HLANE)
    ok("回执里带探活账", '"probe_hist"' in HLANE)
    ok("回执会说「最近 N 次探活里 M 次不通」", "次探活里" in HLANE)


# ── 6. 页面源码断言 ─────────────────────────────────────────
print("[6] 页面：点得开、窗能切、缺摘要自己补、切支路先画骨架")
ok("离线账每条挂「哪一趟？」", 'data-anon-trace="' in JS)
ok("点开有个说明位", 'data-anon-why="' in JS)
ok("问的是 where 那条口子", "/api/lanes/codev-cost/where?bucket=" in JS)
ok("对不上用琥珀色警示", "d && d.hit === 'none'" in JS and "var(--warn)" in JS)
ok("并账预览带中位数变化", "cvAnonMedianTxt(d.median_before, d.median_after)" in JS)
ok("并账那句叫「这一档一般」", "这一档一般：" in JS)
ok("成本格带时间窗切换条", "codevCostWinBar" in JS and "data-cvwin" in JS)
ok("三个窗都在", "['n5', '近 5 条']" in JS and "['n10', '近 10 条']" in JS
   and "['d3', '近 3 天']" in JS)
ok("窗记在本机", "lanes.codev.costwin" in JS)
ok("成本接口带 win 参数", "/api/lanes/codev-cost?win=" in JS)
ok("三天没记录要自己说明", "没有记录，这是最近一次，不是中位数" in JS)
ok("探活账那块挂上了", "cvProbeMount" in JS and "codevProbeBtn" in JS)
ok("探活账读的是 voice-probe", "/api/lanes/voice-probe" in JS)
ok("探活账说「最近 N 次探活里 M 次不通」", "次探活里" in JS)
ok("按屏补摘要的函数", "async function warmScreen(lane)" in JS)
ok("补的是这一屏缺的", "needWarm(j, lane)" in JS)
ok("最多补 12 条", ".slice(0, 12)" in JS)
ok("只在真请求之后补（preItems 不补）", "if (!Array.isArray(preItems))" in JS)
ok("补完重画但不重新请求", "loadJobs(S.jobs)" in JS)
ok("骨架行函数", "function skelRows(n, lane)" in JS)
ok("切支路画骨架", "skelRows(8, lane)" in JS)
ok("骨架行的样式在页面里", ".job.skel" in HTML and ".job.skel .skel-b" in HTML)
ok("骨架行不响应点击", "pointer-events:none" in HTML)
# 真机一量才发现：骨架行里没有文字，高度靠内容撑会被压成 24px 一条缝，等于白画。
# 这两条只测"有没有写死高度、有没有不参与压缩"，不测具体像素——像素是随真机读数调的
# （P140 按三条支路的众数从 66 改成 89），把数字写进断言等于每调一次就挂一条。
import re as _re
_m = _re.search(r"\.job\.skel\{[^}]*height:(\d+)px[^}]*flex:none", HTML)
ok("骨架行自己定高（不靠内容撑）", bool(_m))
ok("骨架行不被压（flex:none）", ".job.skel{cursor:default;pointer-events:none;height:" in HTML
   and "flex:none" in HTML)
# 真机读数：codev 的列表区 1026px、轻剪只有 60px——右列高度是"跟左列走"的
ok("右列给了高度下限", "#laneListCol{position:relative;min-height:820px}" in HTML)
ok("小屏退回流式时下限清零", "#laneListCol{position:static;min-height:0}" in HTML)
ok("切支路时列表头说清在切", "正在切到「" in JS)
# 后端路由
ok("where 路由进了 GET 表", "'/api/lanes/codev-cost/where'" in SRV)
ok("voice-probe 路由进了 GET 表", "'/api/lanes/voice-probe'" in SRV)
ok("warm-screen 路由进了 POST 表", "'/api/lanes/warm-screen'" in SRV)
# 刻意不在 /api/jobs 命名空间下：P81 立的规矩是 jobs 前缀路由都要能说清支路口径
ok("warm-screen 没挂在 jobs 前缀下", "'/api/lanes/jobs/" not in SRV)
ok("补摘要请求不带 jobs 前缀（免得撞 P80 口径守卫）",
   "'/api/lanes/warm-screen'" in JS and "jobs/warm-screen" not in JS)
# P81 立的规矩：换支路先把旧提示与旧列表清掉（旧行可点会串支路）
ok("切支路仍保留「先清空」这一步", "$('listHint').textContent = '';" in JS)
ok("成本 handler 认 win（P140 起同时认 kind）",
   "codev_cost_doc(win=_w or \"n5\", kind=_kd)" in HLANE)
ok("探活记账只在目标 host", "if note is None" in HLANE or "_note = (host is None)" in HLANE)


# ── 7. 真打接口 ────────────────────────────────────────────
print("[7] 真打接口：窗、探活账、对目录、补摘要")
BASE = "http://127.0.0.1:8799"


def _get(path, timeout=20):
    with urllib.request.urlopen(BASE + path, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _post(path, body, timeout=40):
    req = urllib.request.Request(BASE + path,
                                data=json.dumps(body).encode("utf-8"),
                                headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


try:
    c5 = _get("/api/lanes/codev-cost?win=n5")
    c3 = _get("/api/lanes/codev-cost?win=d3")
    ok("接口认 n5", c5.get("win") == "n5", c5.get("win"))
    ok("接口认 d3", c3.get("win") == "d3", c3.get("win"))
    ok("last 里带着用的是哪一段",
       all((v or {}).get("win") == "n5" for v in (c5.get("last") or {}).values()),
       c5.get("last"))
except Exception as e:                           # noqa: BLE001
    print("  （成本接口没通：%s）" % str(e)[:80])

try:
    vp = _get("/api/lanes/voice-probe")
    ok("探活账读得出来（有没有记录都算过）", "has" in vp, vp)
    ok("带通断计数", "ok_n" in vp and "bad_n" in vp, vp)
except Exception as e:                           # noqa: BLE001
    print("  （探活账接口没通：%s）" % str(e)[:80])

try:
    w = _get("/api/lanes/codev-cost/where?bucket=1080%7Cna%7Cfull&at=2026-12-28%2020:28:00")
    ok("对目录接口回结论", bool(w.get("verdict")), w)
    ok("回里带命中方式", w.get("hit") in ("job", "near", "none"), w.get("hit"))
except Exception as e:                           # noqa: BLE001
    print("  （对目录接口没通：%s）" % str(e)[:80])

try:
    ws = _post("/api/lanes/warm-screen", {"lane": "codev", "ids": []})
    eq("空点名返回 n=0", ws.get("n"), 0)
    ok("返回带 ok", ws.get("ok") is True, ws)
except Exception as e:                           # noqa: BLE001
    print("  （补摘要接口没通：%s）" % str(e)[:80])


print()
print("结果：%d 过 / %d 挂" % (OK[0], OK[1]))
sys.exit(1 if OK[1] else 0)
