# -*- coding: utf-8 -*-
"""P140 单测：对上了能跳过去 / 账动过的历史有出口 / 只算整片只算试片 /
探活按段给结论 / 补摘要失败留痕 / 骨架行按支路给高。

跑法（项目根目录为 cwd，PYTHONPATH 含 scripts、webapp、tests/lanes）：
    python tests/lanes/selftest_p140_batch.py

这一批六条都是"把上一批留下的半句话接上"：
  * P139 的「哪一趟？」只说"对上了/没对上"——对上了要能跳过去，没对上要给出最近一趟；
  * 账被并过、剔过、分过桶，页面上一直没有出口，事后没人说得清"这一档的数怎么变的"；
  * 同一个桶里混着 40 秒整片和 1 秒探针，中位数偏小却看着正常——给口径开关；
  * 探活账只报"3 次不通"，`tls` 段和 `tcp` 段是两件完全不同的事，要说清该怎么办；
  * 补摘要失败的条目从数字里消失，成了"看不出有没有失败"——失败要点名、行上要挂字；
  * 骨架行统一 66px，切到口播那一瞬列表会"长出来"一截——按支路给高。
"""
import hashlib
import importlib
import json
import os
import sys
import tempfile
import time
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
TMP = Path(tempfile.mkdtemp(prefix="p140ut_"))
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


def mk_cost(path, buckets, at="2026-12-29 09:00:00"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"v": 1, "at": at, "buckets": buckets},
                               ensure_ascii=False, indent=1), encoding="utf-8")


# ── 1. 「哪一趟？」对上之后能跳过去、对不上给最近一趟 ───────────────
print("[1] 对回去：近处没有时用宽窗找最近的一趟（结论原文不改）")
if HL:
    out = TMP / "output"
    out.mkdir(parents=True, exist_ok=True)
    t_run = time.mktime(time.strptime("2026-12-29 19:30:00", "%Y-%m-%d %H:%M:%S"))
    d1 = out / ("run-%d-2090b9c9" % int(t_run))
    (d1 / "final").mkdir(parents=True, exist_ok=True)
    (d1 / "final" / "E01.mp4").write_bytes(b"x" * 4096)

    # 账在 19:00：离起跑 30 分钟——±5 分钟对不上，6 小时宽窗里能对上
    r1 = HL.cost_where_trace(bucket="1080|na|full", at="2026-12-29 19:00:00",
                             root=str(out))
    eq("近处对不上：hit=none", r1.get("hit"), "none")
    ok("近处对不上时结论原文不改（仍说查不到）",
       "多半是单测" in str(r1.get("verdict")) or "脚本" in str(r1.get("verdict")),
       r1.get("verdict"))
    w1 = r1.get("widen") or {}
    eq("宽窗找到了那一趟", w1.get("name"), d1.name)
    eq("宽窗给出差多少秒（正数＝晚起的）", w1.get("gap"), 1800)
    ok("宽窗也带成片大小", (w1.get("mb") or 0) > 0, w1)
    eq("宽窗缺省 6 小时", r1.get("wide"), 21600)

    # 宽窗关掉：什么都不给（单测/旧调用不会突然多出一段话）
    r2 = HL.cost_where_trace(bucket="1080|na|full", at="2026-12-29 19:00:00",
                             root=str(out), wide=0)
    eq("wide=0 就不给宽窗结果", r2.get("widen"), None)

    # 超过宽窗：还是 None（不能"总能找到点什么"，那就是在编答案）
    r3 = HL.cost_where_trace(bucket="1080|na|full", at="2026-12-29 09:00:00",
                             root=str(out))
    eq("差 10 小时超出宽窗：不给", r3.get("widen"), None)

    # 近处能对上时不该再多给一段宽窗（两句话会互相打架）
    r4 = HL.cost_where_trace(bucket="1080|na|full", at="2026-12-29 19:30:10",
                             root=str(out))
    eq("近处对上了", r4.get("hit"), "near")
    eq("对上了就不再给宽窗", r4.get("widen"), None)


# ── 2. 只算整片 / 只算试片 ────────────────────────────────────
print("[2] 口径开关：同一桶里整片与试片分开算，计数照实报")
if HL:
    real = TMP / "logs_a" / "codev-cost.json"
    rows = []
    for i in range(8):
        rows.append({"at": "2026-12-29 10:%02d:00" % i, "job": "job%04d" % i,
                     "sec": 40.0 + i, "mb": 5.0 + i})
    # 三条 1 秒探针，其中一条显式写了 kind=try，另两条老账没写（按 sec 现算）
    rows.append({"at": "2026-12-29 11:00:00", "job": "p1", "sec": 1.0, "mb": 0.002,
                 "kind": "try"})
    rows.append({"at": "2026-12-29 11:01:00", "job": "p2", "sec": 1.0, "mb": 0.002})
    rows.append({"at": "2026-12-29 11:02:00", "job": "p3", "sec": 1.5, "mb": 0.003})
    mk_cost(real, {"1080|na|full": rows})

    dall = HL.codev_cost_doc(limit=10, path=real, win="n10")
    eq("都算：kind 为空", dall.get("kind"), "")
    kn = (dall.get("kind_n") or {}).get("1080|na|full") or {}
    eq("计数：整片 8 条", kn.get("full"), 8)
    eq("计数：试片 3 条（两条老账按 sec 现算）", kn.get("try"), 3)

    dfull = HL.codev_cost_doc(limit=10, path=real, win="n10", kind="full")
    eq("只算整片：条数 8", dfull["last"]["1080|na|full"]["n"], 8)
    eq("只算整片：中位数还是 40 出头", int(round(dfull["last"]["1080|na|full"]["sec"])), 44)
    dtry = HL.codev_cost_doc(limit=10, path=real, win="n10", kind="try")
    eq("只算试片：条数 3", dtry["last"]["1080|na|full"]["n"], 3)
    eq("只算试片：中位数 1 秒", int(round(dtry["last"]["1080|na|full"]["sec"])), 1)
    ok("两种口径的中位数确实不是一个数（混算会偏小）",
       dfull["last"]["1080|na|full"]["sec"] > dtry["last"]["1080|na|full"]["sec"] * 10)

    # 一般来说：这一档没有试片时照实报"空"，但 has 仍是 True（账里不是没有东西）
    real2 = TMP / "logs_a" / "only-full.json"
    mk_cost(real2, {"1080|na|full": rows[:3]})
    d2 = HL.codev_cost_doc(limit=10, path=real2, win="n10", kind="try")
    eq("这一档没有试片：buckets 空", d2.get("buckets"), {})
    eq("这一档没有试片：has 仍为 True（账里有东西，只是没这种片）", d2.get("has"), True)
    eq("不认识的 kind 当作都算", HL.codev_cost_doc(limit=10, path=real2,
                                                 kind="weird").get("kind"), "")


# ── 3. 账动过的历史 ──────────────────────────────────────────
print("[3] 账动过的历史：并入 / 剔除 / 分桶三种条目都能读成一行")
if HL:
    ap = TMP / "logs_b" / "codev-cost-merge.json"
    hist = [
        {"at": "2026-12-27 10:00:00", "dry": False, "backup": "b1.json",
         "plan": [{"from": "1080|na", "n": 10, "moved": {"full": 7, "try": 3},
                   "to": ["1080|na|full", "1080|na|try"]}]},
        {"at": "2026-12-28 20:11:02", "dry": False, "backup": "b2.json",
         "dropped": [{"bucket": "1080|na|full", "at": "x", "job": ""}]},
        {"at": "2026-12-29 20:14:00", "dry": False, "backup": "b3.json",
         "absorb": [{"bucket": "1080|na|full", "at": "a"}, {"bucket": "1080|na|try",
                                                             "at": "b"}],
         "move_n": 2, "squeezed_n": 2, "skip_n": 0,
         "median_before": {"1080|na|full": {"n": 2, "sec": 35.0, "mb": 4.0}},
         "median_after": {"1080|na|full": {"n": 3, "sec": 30.0, "mb": 4.5}}},
        {"at": "2026-12-29 21:00:00", "noise": True},
    ]
    ap.parent.mkdir(parents=True, exist_ok=True)
    ap.write_text(json.dumps(hist, ensure_ascii=False, indent=1), encoding="utf-8")
    d = HL.cost_merge_hist(path=ap)
    eq("四条里认得出三条（没动静的那条不进表）", d.get("n"), 3)
    rows = d.get("rows") or []
    eq("新的在上", (rows[0].get("at"), rows[0].get("kind")),
       ("2026-12-29 20:14:00", "absorb"))
    eq("并入那条报几件", rows[0].get("n"), 2)
    eq("并入那条报挤掉几条", rows[0].get("squeezed_n"), 2)
    eq("并入那条带并前中位数", (rows[0].get("median_before") or {}).get(
        "1080|na|full", {}).get("sec"), 35.0)
    eq("剔除那条报一条", (rows[1].get("kind"), rows[1].get("n")), ("drop", 1))
    eq("剔除那条的中文名", rows[1].get("kind_txt"), "剔掉坏条目")
    eq("分桶那条按旧键条数算", (rows[2].get("kind"), rows[2].get("n")), ("rebucket", 10))
    eq("分桶那条的中文名", rows[2].get("kind_txt"), "旧键重新分桶")
    eq("limit 生效", len(HL.cost_merge_hist(path=ap, limit=2).get("rows") or []), 2)
    eq("审计文件不存在时是空壳", HL.cost_merge_hist(path=TMP / "nope.json").get("has"), False)
    # 以后并账要把"挤掉几条 / 跳过几条"也写进审计（老条目没有就算了，不编）
    ok("并账审计新记 squeezed_n / skip_n",
       '"squeezed_n": out.get("squeezed_n")' in HLANE
       and '"skip_n": out.get("skip_n")' in HLANE)


# ── 4. 探活按段给结论 ───────────────────────────────────────
print("[4] 探活结论：tls 段与 tcp 段不是一回事，各给各的话")
if HL:
    def probe_hist(tag, seq):
        p = TMP / "logs_c" / ("probe-%s.json" % tag)
        p.parent.mkdir(parents=True, exist_ok=True)
        hist = [{"at": "2026-12-29 10:%02d:00" % i, "ok": bool(o), "stage": st,
                 "ms": 300, "why": ""} for i, (o, st) in enumerate(seq)]
        p.write_text(json.dumps(hist, ensure_ascii=False, indent=1), encoding="utf-8")
        return HL.voice_probe_doc(path=p)

    d1 = probe_hist("tls", [(False, "tls"), (False, "tls"), (False, "tls")])
    eq("全 tls：结论段位说 tls", "tls 段" in str(d1.get("verdict")), True)
    eq("全 tls：求出连续 3 次", d1.get("streak"), 3)
    eq("全 tls：要红", d1.get("tone"), "bad")
    ok("全 tls：先说不是音色填错", "不是音色" in str(d1.get("advice")), d1.get("advice"))
    ok("全 tls：别反复点也说了", "别反复点" in str(d1.get("advice")), d1.get("advice"))

    d2 = probe_hist("tcp", [(False, "tcp"), (False, "tcp")])
    ok("全 tcp：结论说连不上那台机器", "连不上" in str(d2.get("verdict")), d2.get("verdict"))
    ok("全 tcp：指向网络/代理", "网络" in str(d2.get("advice"))
       or "代理" in str(d2.get("advice")), d2.get("advice"))

    d3 = probe_hist("mix", [(False, "tcp"), (False, "tls")])
    eq("混合：要琥珀色", d3.get("tone"), "warn")
    ok("混合：两个段都报出来", "tcp" in str(d3.get("verdict"))
       and "tls" in str(d3.get("verdict")), d3.get("verdict"))

    d4 = probe_hist("ok", [(False, "tls"), (True, "tls")])
    eq("最近一次通：要绿色", d4.get("tone"), "ok")
    eq("最近一次通：连续不通清零", d4.get("streak"), 0)
    ok("最近一次通：说能合成", "能合成" in str(d4.get("advice")), d4.get("advice"))
    eq("最近一次通：记下上次通的时刻", d4.get("last_ok_at"), "2026-12-29 10:01:00")

    eq("空账：结论为空、tone=none",
       (HL.voice_probe_doc(path=TMP / "nope2.json").get("verdict"),
        HL.voice_probe_doc(path=TMP / "nope2.json").get("tone")), ("", "none"))


# ── 5. 补摘要失败留痕 ───────────────────────────────────────
print("[5] 补摘要：补上的与没补上的都点名，加起来的账要对得上")
if HL:
    good = TMP / "output" / "run-1700000001-beef1234"
    good.mkdir(parents=True, exist_ok=True)
    (good / "edit.json").write_text(json.dumps({
        "ar": "16:9", "style": "dark", "shots": [{"text": "一"}, {"text": "二"}]},
        ensure_ascii=False), encoding="utf-8")
    jid_ok = "ut-p140-ok"
    jid_bad = "ut-p140-bad"
    jid_noout = "ut-p140-noout"
    HL.deps.jobs[jid_ok] = {"id": jid_ok, "lane": "codev", "status": "done",
                       "output_dir": str(good), "output_rel": str(good)}
    # 目录不存在：派得出去、读不出东西 → 必须报"没补上"
    HL.deps.jobs[jid_bad] = {"id": jid_bad, "lane": "codev", "status": "done",
                        "output_dir": str(TMP / "output" / "nope-dir")}
    # 连产出目录都没有：连派都派不出去，也不能从"要补几条"里悄悄消失
    HL.deps.jobs[jid_noout] = {"id": jid_noout, "lane": "codev", "status": "done"}
    try:
        r = HL.warm_screen(lane="codev", ids=[jid_ok, jid_bad, jid_noout])
        eq("派出去两段（有目录的两条都派了）", r.get("n"), 2)
        eq("补上的算一条", r.get("ok_n"), 1)
        eq("没补上的算两条", r.get("fail_n"), 2)
        ids = [x.get("id") for x in (r.get("fail") or [])]
        ok("失败里点名了目录不存在那条", jid_bad in ids, ids)
        ok("失败里也点名了没有产出目录那条", jid_noout in ids, ids)
        eq("没有产出目录那条的段数是 0（说明它没被派出去）",
           [x.get("segs") for x in (r.get("fail") or []) if x.get("id") == jid_noout], [0])
        eq("warm 里只有补上的那条", sorted((r.get("warm") or {}).keys()), [jid_ok])
        eq("ids 与 warm 一致", sorted(r.get("ids") or []), [jid_ok])
    finally:
        for k in (jid_ok, jid_bad, jid_noout):
            HL.deps.jobs.pop(k, None)


# ── 6. 骨架行按支路给高 + 前端各处的接线 ─────────────────────
print("[6] 页面接线：骨架按支路、口径开关、能跳过去、历史出口、探活结论、补摘要失败")
ok("骨架行按支路取高", "function skelRows(n, lane)" in JS)
ok("口播与反推用高行", "(lane === 'talk' || lane === 'reverse') ? ' skel-tall'" in JS)
ok("切支路把支路名传进去", "skelRows(8, lane)" in JS)
# 高度这两条按 P140 的真机读数改过：原先是按"缩略图 43 + 留白"估的 66 / 84，
# 真机三条支路众数都是 89（口播 190/226、反推 95/100），估的那两档一换真内容就长一截。
ok("高行样式在页面里（真机众数 89）", ".job.skel.skel-tall{height:89px}" in HTML)
ok("普通行也是 89（估的 66 偏低）", ".job.skel{cursor:default;pointer-events:none;height:89px" in HTML)

ok("口径三档都在", "['', '都算']" in JS and "['full', '只算整片']" in JS
   and "['try', '只算试片']" in JS)
ok("口径记在本机", "lanes.codev.costkind" in JS)
ok("成本请求带 kind", "&kind=' + encodeURIComponent(cvCostKind())" in JS)
ok("口径条挂在成本格下", "cvCostKindBar" in JS and "data-cvkind" in JS)
ok("口径条报两种片子的条数", "整片 ' + Number(c.full || 0) + ' 条 / 试片 '" in JS)
ok("handler 认 kind", "kind=_kd" in HLANE)
ok("cost doc 认 kind", 'def codev_cost_doc(limit=10, path=None, win="n5", kind=""):' in HLANE)

ok("对上了给「跳到那条片」", "data-trace-jump=" in JS)
ok("找不到那条任务就照实说", "任务列表里没有它" in JS)
ok("对不上时给最近的一趟", "d && d.hit === 'none' && d.widen" in JS)
ok("差距写成「X 分钟 / X 小时 Y 分」", "function cvGapTxt(sec)" in JS)
ok("宽窗结果也在悬停里交代", "'；近处没有时再看 '" in JS)
ok("where 接口认 wide", 'ctx.qs.get(k, [""])[0]' in HLANE and "wide=_wv" in HLANE)

ok("账动过的历史有出口", "cvHistMount" in JS and "codevHistList" in JS)
ok("历史读的是 history 口子", "/api/lanes/codev-cost/history?limit=20" in JS)
ok("历史里报挤掉几条", "· 挤掉 ' + Number(r.squeezed_n) + ' 条旧的" in JS)
ok("历史里报读数变化", "cvAnonMedianTxt(r.median_before, r.median_after)" in JS)
ok("history 路由进了 GET 表", "'/api/lanes/codev-cost/history'" in SRV)

ok("探活结论上色", "d.tone || 'none'" in JS and "var(--ok)" in JS)
ok("探活先说结论再说下一步", "d.verdict" in JS and "d.advice" in JS)
ok("最近一次通就别再说「M 次不通」当标题", "最近一次通了" in JS)

ok("补摘要失败留痕的函数", "function warmFailLine(j)" in JS)
# 名字撞车的护栏：P50 的启动预热状态条也叫 warmLine，同一作用域后声明的会把它盖掉，
# 列表行于是每行渲染出一个 undefined（P140 真机截图撞到的正是这个）。
ok("没和 P50 的 warmLine 撞名", "function warmLine(j)" not in JS)
ok("失败那行挂「摘要没补上」", "摘要没补上" in JS)
ok("补摘要那行的字样式在页面里", ".warmfail{" in HTML)
ok("顶上那行报成功/失败", "'补摘要：成功 ' + n + ' / 失败 ' + f" in JS)
ok("切支路清掉上一支的失败记录", "S.warmFail = new Set();" in JS)
ok("服务端回失败点名", '"fail": fail, "fail_n": len(fail)' in HLANE)

# 差距写法与那句 HTML 都真跑一遍：这几句是给人在页面上读的，不能只是"源码里有"
if _js.node_exe():
    parts = [_js.func_of(JS, "cvGapTxt"), _js.func_of(JS, "cvJobOfDirJob"),
             _js.func_of(JS, "cvTraceHtml"),
             "const S = { jobs: [{ id: '2090b9c9aaaa' }, { id: 'other' }] };",
             "const esc = (s) => String(s == null ? '' : s).replace(/&/g, '&amp;')"
             ".replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/\"/g, '&quot;');"]
    body = ("out = {"
            " g1: cvGapTxt(45), g2: cvGapTxt(600), g3: cvGapTxt(11520),"
            " g4: cvGapTxt(-90), g5: cvGapTxt(200000),"
            " near: cvTraceHtml({hit: 'near', verdict: '这个时刻前后 5 分钟里起过一次跑',"
            "   cands: [{name: 'run-1-2090b9c9', job: '2090b9c9', mb: 1.5}]}),"
            " ghost: cvTraceHtml({hit: 'near', verdict: '对上了',"
            "   cands: [{name: 'run-9-deadbeef', job: 'deadbeef', mb: 0.4}]}),"
            " none: cvTraceHtml({hit: 'none', verdict: '查不到',"
            "   widen: {name: 'run-2-2090b9c9', job: '2090b9c9', gap: -5400}}),"
            " empty: cvTraceHtml({hit: 'none', verdict: '查不到', widen: null})"
            "};")
    got, err = _js.run_node(parts, body)
    ok("差距三档、负号都在", bool(got), err)
    if got:
        eq("45 秒写秒", got.get("g1"), "45 秒")
        eq("600 秒写分钟", got.get("g2"), "10 分钟")
        eq("11520 秒写小时分钟", got.get("g3"), "3 小时 12 分")
        eq("负数取绝对值", got.get("g4"), "2 分钟")
        eq("超过一天写天", got.get("g5"), "2 天")
        near = str(got.get("near") or "")
        ok("对上了有跳转链接", "data-trace-jump=\"2090b9c9aaaa\"" in near, near)
        ok("跳转链接上带 id 短名", "跳到那条片（2090b9c9）" in near, near)
        ok("列表里没有那条任务就照实说",
           "任务列表里没有它" in str(got.get("ghost") or ""), got.get("ghost"))
        nonetxt = str(got.get("none") or "")
        ok("对不上时给「最近的一趟」", "最近的一趟是 1 小时 30 分 之前起的" in nonetxt
           or "最近的一趟是 1 小时 30 分" in nonetxt, nonetxt)
        ok("对不上但宽窗那条在列表里：也给跳转", "data-trace-jump" in nonetxt, nonetxt)
        ok("连宽窗都没有就只留原话", "最近的一趟" not in str(got.get("empty") or ""),
           got.get("empty"))
else:
    ok("本机有 node（这几句要真跑）", False, "没有 node")


# ── 7. 真打接口 ────────────────────────────────────────────
print("[7] 真打接口：口径、历史、宽窗都能读出话")
try:
    import urllib.request

    def gj(u):
        with urllib.request.urlopen(u, timeout=8) as r:
            return json.loads(r.read().decode("utf-8"))

    d = gj("http://127.0.0.1:8799/api/lanes/codev-cost?win=n5&kind=full")
    eq("成本接口认 kind", d.get("kind"), "full")
    ok("成本接口带计数", isinstance(d.get("kind_n"), dict), d.get("kind_n"))
    hist = gj("http://127.0.0.1:8799/api/lanes/codev-cost/history?limit=5")
    ok("历史接口有回包", isinstance(hist.get("rows"), list), hist.get("n"))
    ok("历史接口每条都有 kind_txt",
       all(x.get("kind_txt") for x in (hist.get("rows") or [])), hist.get("rows"))
    wd = gj("http://127.0.0.1:8799/api/lanes/codev-cost/where?bucket=x&at=2026-12-29%2010:00:00"
            "&wide=60")
    eq("where 接口认 wide", wd.get("wide"), 60)
    p = gj("http://127.0.0.1:8799/api/lanes/voice-probe")
    ok("探活接口带结论", "verdict" in p and "advice" in p, list(p.keys()))
    ok("探活接口带上色档", p.get("tone") in ("ok", "warn", "bad", "none"), p.get("tone"))
except Exception as e:                          # noqa: BLE001
    ok("服务在 8799 上（这几条要真打）", False, e)


print("")
print("P140 单测：%d 过 / %d 挂" % (OK[0], OK[1]))
sys.exit(1 if OK[1] else 0)
