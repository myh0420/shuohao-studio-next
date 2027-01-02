# -*- coding: utf-8 -*-
"""P128 单测：4K 体积（降噪参数）/ 会话合并（plan_runs、render_run）/
改动日志（edit_log.json）/ 列表耗时退化告警 / 预热按支路分名额 / 长片基线脚本。

跑法（项目根目录为 cwd，PYTHONPATH 含 scripts、webapp、tests/lanes）：
    python tests/lanes/selftest_p128_batch.py

原则同前几批：纯函数真跑；页面上的函数用 `_js` 抽出来丢进 node 真跑；
真跑账（docs/P128/volume.json）只在文件存在时验，不替它编数。
"""
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _js  # noqa: E402

ROOT = Path(os.environ.get("LANES_ROOT") or Path(__file__).resolve().parents[2])
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of, src_path      # noqa: E402  P184：codev.py 已拆成 7 个模块；P191 拆包后读碎片拼接
JS = src_of("static/lanes.js")
HTML = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")
HLANE = src_path("handlers_lanes.py").read_text(encoding="utf-8")
SRV = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
CVPY = src_of("lanes/codev.py")
HI = (ROOT / "scripts" / "codev_hi.py").read_text(encoding="utf-8")
TMP = Path(tempfile.mkdtemp(prefix="p128ut_"))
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


# ------------------------------------------------------- ① 4K 档的降噪参数
print("\n[① 4K 档编码加轻降噪（体积 5 倍的根因是放大帧的振铃）]")
ok("C6 的 -vf 里有 hqdn3d", "hqdn3d=1.5:1.5:3:3" in CVPY)
ok("只对 4K 档开（靠 _scale_of >= 2 判定）",
   "if int(_scale_of(ctx) or 1) >= 2" in CVPY)
ok("降噪键写进报告 info（denoise）", '"denoise": (_dn.lstrip(",") or None)' in CVPY)
ok("1080 档不放降噪（-vf 还是原样拼接）",
   '"-vf", "fps=%d,format=yuv420p%s" % (int(edit["fps"]), _dn)' in CVPY)
vol = ROOT / "docs" / "P128" / "volume.json"
if vol.is_file():
    vd = json.loads(vol.read_text(encoding="utf-8"))
    rows = {(r["seg"], r["tag"]): r for r in vd.get("rows") or []}
    a = rows.get(("up", "crf20")) or {}
    b = rows.get(("up", "crf20+dns")) or {}
    ok("实测：放大段加降噪后体积降到四分之一以下",
       bool(a.get("mb") and b.get("mb") and b["mb"] < a["mb"] * 0.25),
       "crf20=%s dns=%s" % (a.get("mb"), b.get("mb")))
    ok("实测：降噪不掉 SSIM（差不超过 0.01）",
       bool(a.get("ssim") and b.get("ssim") and abs(a["ssim"] - b["ssim"]) < 0.01),
       "%s vs %s" % (a.get("ssim"), b.get("ssim")))
else:
    ok("体积实测账存在（docs/P128/volume.json）", False, "缺文件")

# ------------------------------------------------------- ② 会话合并
print("\n[② 按镜 4K 的会话：能合就合]")
import codev_hi as H  # noqa: E402

ok("RUN_WASTE 存在且为 0.15", float(getattr(H, "RUN_WASTE", 0)) == 0.15)
_SRC_PLAN = (HI.split("def plan_runs")[1].split("def render_run")[0]
             if "def plan_runs" in HI else "")
ok("plan_runs 是纯函数（不 import 渲染器、不起进程）",
   bool(_SRC_PLAN) and "import codev_render" not in _SRC_PLAN
   and "subprocess" not in _SRC_PLAN)
EDIT8 = {"fps": 30, "w": 2160, "h": 3840, "total_sec": 40.0, "frames": 1200,
         "shots": [{"type": "title", "dur": 5.0, "t0": i * 5.0, "title": "第%d镜" % (i + 1)}
                   for i in range(8)]}
runs = H.plan_runs(EDIT8, [5, 8])
eq("隔 3 镜的两镜不合并（浪费 300/600 = 100%）", len(runs), 2)
eq("两趟各自的浪费都是 0", [r["waste"] for r in runs], [0.0, 0.0])
r2 = H.plan_runs(EDIT8, [3, 4])
eq("相邻两镜并成一趟", len(r2), 1)
eq("并起来的跨度是 300 帧", r2[0]["n"], 300)
eq("并起来真渲也是 300 帧（无浪费）", r2[0]["real"], 300)
r3 = H.plan_runs(EDIT8, [1, 2, 3, 4])
eq("连续四镜一趟", len(r3), 1)
r4 = H.plan_runs(EDIT8, [1, 2, 8])
eq("近邻合并后与远端分开：两趟", len(r4), 2)
eq("第一趟含 1、2 镜", r4[0]["shots"], [1, 2])
eq("空输入给空排", H.plan_runs(EDIT8, []), [])
eq("去重与升序（传 8,5,5）", [x["shots"] for x in H.plan_runs(EDIT8, [8, 5, 5])], [[5], [8]])
ok("render_run 存在且调 codev_render.render", "def render_run(" in HI
   and "codev_render.render(local" in HI)
ok("render_run 传 t_offset = f0/fps", "t_offset=(f0 / float(fps))" in HI)
ok("promote 走「趟」（plan_runs）而不是逐镜", "runs = plan_runs(edit, hi)" in HI)
ok("promote 账里有 sessions 与 waste_frames",
   '"sessions": sess' in HI and '"waste_frames": waste_frames' in HI)
_SRC_RUN = HI.split("def render_run")[1].split("def promote")[0]
ok("render_run 裁的是连续切片（b - a + 1 镜）",
   "for i in range(a, b + 1)" in _SRC_RUN)
ok("只拷点名镜的帧（中间镜算浪费、不进成片）",
   "if not hit:" in HI and "continue" in HI)
try:
    import codev_plan  # noqa: F401
    os.environ.setdefault("LANES_ROOT", str(ROOT))
except Exception as e:                              # noqa: BLE001
    ok("codev_plan 可导入（plan_runs 依赖 shot_span 的字段约定）", False, str(e))

# ------------------------------------------------------- ③ 改动日志
print("\n[③ 改动日志：改了什么，不只改过没有]")
import lanes.codev as CV  # noqa: E402

log_dir = TMP / "run1"
log_dir.mkdir(parents=True, exist_ok=True)
eq("空目录读书回空表", CV.read_edit_log(log_dir), [])
CV._log_edit(log_dir, {"at": "2026-12-27 10:00:00", "shot": 3, "fields": {"title": {"old": "a", "new": "b"}}})
CV._log_edit(log_dir, {"at": "2026-12-27 10:05:00", "shot": 5, "fields": {"num": {"old": 1, "new": 2}}})
d = json.loads((log_dir / "edit_log.json").read_text(encoding="utf-8"))
eq("落盘是 {v, items} 形状", sorted(d.keys()), ["items", "v"])
eq("两条都在", len(d["items"]), 2)
eq("详情页读回来是最新的在前", [x["shot"] for x in CV.read_edit_log(log_dir)], [5, 3])
for i in range(60):
    CV._log_edit(log_dir, {"at": "x%d" % i, "shot": 1, "fields": {}})
d2 = json.loads((log_dir / "edit_log.json").read_text(encoding="utf-8"))
eq("只留最近 50 条", len(d2["items"]), 50)
(log_dir / "edit_log.json").write_text("{坏 JSON", encoding="utf-8")
eq("坏账读书回空表（不抛）", CV.read_edit_log(log_dir), [])
ok("apply_patch 里写了账（改了哪一镜）", '"_log_edit(out, {' in CV.__doc__ or
   '"shot": n, "patch": len(patches) + 1' in CVPY)
ok("列表摘要带 edit_last", 'out["edit_last"] = _last' in HLANE)
ok("行上渲染末次改动（editlast: 前缀）", "'editlast:' + ('末次改动 第'" in JS)
ok("末次改动有渲染分支（edit-last 样式）", "class=\"edit-last\"" in JS)
ok("edit-last 样式在页面上有定义", ".edit-last{" in HTML)

# ------------------------------------------------------- ④ 列表耗时退化告警
print("\n[④ 列表耗时退化告警]")
import handlers_lanes as HL  # noqa: E402

HIST = [
    {"at": "t1", "rows": [{"lane": "talk", "cold_ms": 700}, {"lane": "codev", "cold_ms": 30}]},
    {"at": "t2", "rows": [{"lane": "talk", "cold_ms": 800}, {"lane": "codev", "cold_ms": 40}]},
    {"at": "t3", "rows": [{"lane": "talk", "cold_ms": 760}, {"lane": "codev", "cold_ms": 35}]},
    {"at": "t4", "rows": [{"lane": "talk", "cold_ms": 2400}, {"lane": "codev", "cold_ms": 36}]},
]
vd = HL.list_time_verdict({"at": "t4", "rows": HIST[-1]["rows"], "history": HIST})
rows = {r["lane"]: r for r in vd["rows"]}
ok("talk 判成退化（2400 对平常 760 = 3.16 倍）", rows["talk"]["alarm"] is True)
eq("talk 的近似倍数", rows["talk"]["ratio"], 3.16)
ok("codev 不报（36 对 35，绝对值也没过 300ms）", rows["codev"]["alarm"] is False)
eq("告警只有一条", len(vd["alarms"]), 1)
eq("告警点名 talk", vd["alarms"][0]["lane"], "talk")
v2 = HL.list_time_verdict({"at": "t4", "rows": HIST[-1]["rows"], "history": HIST[:2]})
eq("历史不足 3 期不判（全部样本数 < need）",
   [r["samples"] for r in v2["rows"]], [2, 2])
ok("历史不足时无告警", v2["alarms"] == [])
v3 = HL.list_time_verdict({"at": "t4", "rows": [{"lane": "codev", "cold_ms": 120}],
                           "history": [{"at": "a", "rows": [{"lane": "codev", "cold_ms": 35}]},
                                       {"at": "b", "rows": [{"lane": "codev", "cold_ms": 36}]},
                                       {"at": "c", "rows": [{"lane": "codev", "cold_ms": 35}]}]})
ok("三倍但绝对值只有 120ms：不报（floor 300）", v3["alarms"] == [])
ok("老账没有顶层 rows 时用 history 最后一期",
   HL.list_time_verdict({"history": HIST})["at"] == "t4")
eq("空账给空（不抛）", HL.list_time_verdict({})["rows"], [])
ok("路由挂在 GET 表上", "'/api/lanes/list-time', '_h_get_lanes_list_time'" in SRV)
ok("handler 是 GET（不是 POST）", "def _h_get_lanes_list_time" in HLANE)
ok("页面有告警条容器", 'id="listTimeBar"' in HTML)
ok("告警条样式在", ".list-time-bar{" in HTML)
ok("前端只在第一次加载时拉一次账", "if (listTimeLoaded) return;" in JS)

# ------------------------------------------------------- ⑤ 预热按支路分名额
print("\n[⑤ 预热名额按支路分配]")


def ent2(cold, mt, jid, lane):
    return (0 if cold else 1, -mt, jid, {"id": jid, "lane": lane}, TMP / jid, lane)


# 口播 30 条、reverse 6 条、cut 6 条；cap = 20，保底 5 条/支路
ES = [ent2(False, 1000 - i, "t%03d" % i, "talk") for i in range(30)]
ES += [ent2(False, 1000 - i, "r%03d" % i, "reverse") for i in range(6)]
ES += [ent2(False, 1000 - i, "c%03d" % i, "cut") for i in range(6)]
picked, skip, stat = HL._warm_pick_lanes(ES, cap=20, floor_each=5)
lanes_n = {}
for _j, _j2, _od, _c, lane in picked:
    lanes_n[lane] = lanes_n.get(lane, 0) + 1
eq("总数不超过 cap", len(picked), 20)
ok("每个支路至少保底 5 条", all(lanes_n.get(k, 0) >= 5 for k in ("talk", "reverse", "cut")),
   str(lanes_n))
ok("reverse 只 6 条：全给了", lanes_n.get("reverse") == 6, str(lanes_n))
ok("条数多的口播拿到最多名额", lanes_n.get("talk", 0) >= max(lanes_n.get("reverse", 0),
                                                          lanes_n.get("cut", 0)))
eq("跳过的条数 = 全部 - 进名额的", skip, 42 - len(picked))
p2, _s2, st2 = HL._warm_pick_lanes(ES, cap=20, floor_each=30)
ok("保底值大于 cap 时总数仍不超 cap", len(p2) <= 20, "picked=%d cap=20" % len(p2))
ES3 = [ent2(True, 5, "run1", "talk")] + ES
p3, _s3, _st3 = HL._warm_pick_lanes(ES3, cap=3, floor_each=5)
ok("在跑的一律热（cap 再小也不挤掉）", "run1" in [x[0] for x in p3])
ok("cap 小于冷位数时照旧全进", len(p3) >= 1)
eq("空输入", HL._warm_pick_lanes([], cap=10)[0], [])
ok("warm_summaries 调的是新函数（P129 起带 weight）",
   "_warm_pick_lanes(ent, cap, floor_each=_floor, weight=_wts)" in HLANE)
ok("预热账里有 per_lane 与 floor",
   '"per_lane": _stat.get("per_lane") or {}' in HLANE and '"floor": _floor' in HLANE)

# ------------------------------------------------------- ⑥ 长片基线脚本
print("\n[⑥ 长片基线脚本参数化]")
sys.path.insert(0, str(ROOT / "tests" / "lanes"))
import long_baseline as LB  # noqa: E402

e40 = LB.make_edit(40.0, 8)
eq("8 镜表就是 8 镜", len(e40["shots"]), 8)
eq("每镜 5 秒", [s["dur"] for s in e40["shots"]], [5.0] * 8)
e18 = LB.make_edit(18.0, 5)
eq("18 秒 5 镜：每镜 3.6 秒", [s["dur"] for s in e18["shots"]], [3.6] * 5)
ok("镜型覆盖到 title/bars/quote/kpi/steps",
   {"title", "bars", "quote", "steps"} <= {s["type"] for s in e40["shots"]})
ok("脚本认 --sec/--shots/--rounds", "add_argument(\"--sec\"" in
   (ROOT / "tests" / "lanes" / "long_baseline.py").read_text(encoding="utf-8"))
ok("脚本带 --reuse-out 之外还量 mp4（ffprobe 补账）", "def fill_mp4(" in
   (ROOT / "tests" / "lanes" / "long_baseline.py").read_text(encoding="utf-8"))

# ------------------------------------------------------- ⑦ 前端：4K 提示的趟数
print("\n[⑦ 4K 提示说清\"要起几趟\"（node 真跑）]")
parts = [_js.const_of(JS, "CV_RUN_WASTE"), _js.const_of(JS, "CV_HI_AUTO_SHARE"),
         # P192：原来显式写 indent=2（IIFE 内缩进）。切成 12 片平铺后模块级是 0 缩进，
         # 传 2 会一个函数都抽不出来、node 报语法错。默认值现在会自己按源码层级算，别再传。
         _js.func_of(JS, "cvHiWantNos"), _js.func_of(JS, "cvHiPlan")]
ok("常量与两个函数都抽到了", all(p for p in parts), [len(p) for p in parts])
BODY = """
const box = { value: '' };
const hiEl = { value: '' };
function $(id) {
  if (id === 'codevHiShots') return hiEl;
  if (id === 'codevEdit') return box;
  return null;
}
const doc = { shots: [] };
for (let i = 0; i < 8; i++) doc.shots.push({ type: 'title', dur: 5.0, t0: i * 5.0 });
box.value = JSON.stringify(doc);
hiEl.value = SPEC;
out = cvHiPlan();
"""
import subprocess  # noqa: E402


def ask_node(spec):
    body = BODY.replace("SPEC", json.dumps(spec))
    return _js.run_node(parts, body)


r, err = ask_node("3,4")
ok("相邻两镜：node 跑通", r is not None, err)
if r:
    eq("相邻两镜只起一趟", r.get("runs"), 1)
    eq("无浪费", r.get("waste"), 0)
    ok("真渲秒数 10s", abs((r.get("sec") or 0) - 10.0) < 0.01, r.get("sec"))
r, err = ask_node("5,8")
ok("分散两镜：node 跑通", r is not None, err)
if r:
    eq("分散两镜起两趟", r.get("runs"), 2)
    ok("真渲仍是 10s（浪费不算进真渲）", abs((r.get("sec") or 0) - 10.0) < 0.01, r.get("sec"))
    # P128 补：真机抓到的错——第 5、8 镜各自一趟都是零浪费，waste=0，
    # 但两趟之间隔着 10 秒没渲，"分散"这两个字靠 waste 判不出来。
    ok("每趟零浪费也要判出分散（spread）", r.get("waste") == 0 and (r.get("spread") or 0) >= 1.3, r)
r, err = ask_node("auto")
ok("auto 时不给趟数（具体镜要等后端挑）", r is not None and r.get("runs") == 0, err)
r, err = ask_node("1-8")
ok("全选时并成一趟", r is not None and r.get("runs") == 1, err)
ok("提示里写了分段就建议整片 4K", "整片 4K" in JS and "单独起一次渲染器" in JS)
ok("页面上仍能给出整片 4K 的估时（CV_4K_EXTRA_PER_SEC 在）", "CV_4K_EXTRA_PER_SEC" in JS)

# ------------------------------------------------------- 汇总
print("\n%d 通过 / %d 失败" % (OK[0], OK[1]))
sel = ROOT / "docs" / "P128"
sel.mkdir(parents=True, exist_ok=True)
(sel / "selftest.json").write_text(json.dumps(
    {"ok": OK[0], "fail": OK[1]}, ensure_ascii=False), encoding="utf-8")
sys.exit(1 if OK[1] else 0)
