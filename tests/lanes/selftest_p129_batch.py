# -*- coding: utf-8 -*-
"""P129 单测：4K 降噪开关 / 预热名额按"最近打开"加权 / 近七期耗时小表 /
详情页改动日志 / 长片基线脚本 --compare / crf22+降噪这一格。

跑法（项目根目录为 cwd，PYTHONPATH 含 scripts、webapp、tests/lanes）：
    python tests/lanes/selftest_p129_batch.py

原则同前几批：纯函数真跑；页面上的函数用 `_js` 抽出来丢进 node 真跑；
真跑账（docs/P129/volume2.json）只在文件存在时验，不替它编数。
"""
import importlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _js  # noqa: E402

ROOT = Path(os.environ.get("LANES_ROOT") or Path(__file__).resolve().parents[2])
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of, src_path      # noqa: E402  P184：codev.py 已拆成 7 个模块；P191 拆包后读碎片拼接；P191 拆包后读碎片拼接
for _p in (str(ROOT / "webapp"), str(ROOT / "scripts"), str(ROOT / "tests" / "lanes")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

JS = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
HTML = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")
HLANE = src_path("handlers_lanes.py").read_text(encoding="utf-8")
CVPY = src_of("lanes/codev.py")
LB = (ROOT / "tests" / "lanes" / "long_baseline.py").read_text(encoding="utf-8")
TMP = Path(tempfile.mkdtemp(prefix="p129ut_"))
OK = [0, 0]

ESC_JS = ("const esc = (s) => String(s == null ? '' : s)"
          ".replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')"
          ".replace(/\\\"/g, '&quot;').replace(/'/g, '&#39;');")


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


# ---------------------------------------------------------------- 模块导入
try:
    HL = importlib.import_module("handlers_lanes")
    _imp = ""
except Exception as e:                                   # noqa: BLE001
    HL, _imp = None, str(e)[:200]
try:
    CV = importlib.import_module("lanes.codev")
    _imp2 = ""
except Exception as e:                                   # noqa: BLE001
    CV, _imp2 = None, str(e)[:200]
try:
    LBm = importlib.import_module("long_baseline")
    _imp3 = ""
except Exception as e:                                   # noqa: BLE001
    LBm, _imp3 = None, str(e)[:200]
try:
    VP = importlib.import_module("volume_probe")
    _imp4 = ""
except Exception as e:                                   # noqa: BLE001
    VP, _imp4 = None, str(e)[:200]

print("\n[0 模块导入]")
ok("handlers_lanes 可导入", HL is not None, _imp)
ok("lanes.codev 可导入", CV is not None, _imp2)
ok("long_baseline 可导入", LBm is not None, _imp3)
ok("volume_probe 可导入", VP is not None, _imp4)


# ------------------------------------------------- ① 4K 降噪开关（light / off）
print("\n[① 4K 降噪开关：默认 light，能关成 off]")
if CV is not None:
    eq("不给键 = light（默认）", CV._denoise_of(SimpleNamespace(cfg={})), "light")
    eq("cfg 缺这个支路 = light", CV._denoise_of(SimpleNamespace(cfg={"codev_scale": 2})), "light")
    eq("显式 light", CV._denoise_of(SimpleNamespace(cfg={"codev_denoise": "light"})), "light")
    eq("显式 off", CV._denoise_of(SimpleNamespace(cfg={"codev_denoise": "off"})), "off")
    eq("大写 OFF 也认", CV._denoise_of(SimpleNamespace(cfg={"codev_denoise": "OFF"})), "off")
    eq("0 当 off", CV._denoise_of(SimpleNamespace(cfg={"codev_denoise": "0"})), "off")
    eq("中文「关」也认", CV._denoise_of(SimpleNamespace(cfg={"codev_denoise": "关"})), "off")
    eq("拼错 / 陌生值回 light", CV._denoise_of(SimpleNamespace(cfg={"codev_denoise": "lite"})), "light")
    eq("空串回 light", CV._denoise_of(SimpleNamespace(cfg={"codev_denoise": "  "})), "light")
    eq("None 回 light", CV._denoise_of(SimpleNamespace(cfg={"codev_denoise": None})), "light")
ok("C6 只在 light 时拼降噪串", 'if _dn_mode == "light":' in CVPY
   and '_dn = ",hqdn3d=1.5:1.5:3:3"' in CVPY)
ok("1080 档不读开关（_dn_mode 停在 na）", '_dn, _dn_mode = "", "na"' in CVPY)
ok("账里写最终生效档位（denoise_mode）", '"denoise_mode": _dn_mode' in CVPY)
ok("账里同时写实际滤镜串（denoise）", '"denoise": (_dn.lstrip(",") or None)' in CVPY)


# ------------------------------------------------ ② 预热名额按访问加权
print("\n[② 预热名额：条数 × 最近打开的权重]")
if HL is not None:
    def _ent(n, lane, t0=0):
        return [(1, -(t0 + i), "%s%03d" % (lane, i), {"status": "done"}, None, lane)
                for i in range(n)]

    def _lanes_stats(picked, lane):
        return len([1 for _j, _o, _d, _c, l in picked if l == lane])

    ent = _ent(100, "talk") + _ent(100, "reverse")
    picked, skipped, stat = HL._warm_pick_lanes(ent, 120, floor_each=20)
    pt, pr = _lanes_stats(picked, "talk"), _lanes_stats(picked, "reverse")
    eq("无权重：两路同条数 → 名额对半", (pt, pr), (60, 60))
    eq("无权重：总数正好等于 cap", len(picked), 120)
    eq("stat.weighted = False", stat.get("weighted"), False)

    picked, skipped, stat = HL._warm_pick_lanes(ent, 120, floor_each=20,
                                                weight={"talk": 7.0, "reverse": 1.0})
    pt, pr = _lanes_stats(picked, "talk"), _lanes_stats(picked, "reverse")
    eq("talk 权重 7 / reverse 1 → 90 / 30", (pt, pr), (90, 30))
    eq("加权后总数仍等于 cap", len(picked), 120)
    eq("stat.weighted = True", stat.get("weighted"), True)
    eq("per_lane 记下权重（talk）", stat["per_lane"]["talk"].get("w"), 7.0)
    eq("per_lane 记下权重（reverse）", stat["per_lane"]["reverse"].get("w"), 1.0)

    picked, _sk, _st = HL._warm_pick_lanes(ent, 120, floor_each=20,
                                           weight={"talk": 7.0, "reverse": 1.0})
    ok("权重不让任一支路掉到 0", _lanes_stats(picked, "reverse") > 0)

    # 保底不吃权重：条数少的冷门支路先拿到 20 条（下限，不是上限——余量还会再给一点）。
    ent2 = _ent(100, "talk") + _ent(30, "cut")
    _p, _s, st2 = HL._warm_pick_lanes(ent2, 120, floor_each=20, weight={"talk": 7.0})
    ok("冷门支路保底到手（cut ≥ 20）", st2["per_lane"]["cut"]["picked"] >= 20,
       st2["per_lane"]["cut"]["picked"])
    ok("冷门支路没被权重挤光", st2["per_lane"]["cut"]["picked"] >= 20
       and st2["per_lane"]["talk"]["picked"] > 20)

    # 名额不够时，保底总和超 cap 仍要砍到 cap 以内（P128 抓过的同类错，回归一遍）。
    _p, _s, st3 = HL._warm_pick_lanes(ent, 5, floor_each=20, weight={"talk": 7.0})
    eq("保底总和超 cap 时砍到 cap（不再放出 42 条）", len(_p), 5)
    eq("stat.picked 与实际条数一致", st3["picked"], 5)
    ok("_warm_pick_lanes 接受 weight 形参", "weight=None" in HLANE)

    # 坏权重不炸：给个字符串、给负数。
    _p, _s, st4 = HL._warm_pick_lanes(ent, 120, floor_each=20, weight={"talk": "x"})
    ok("坏权重的支路不写 w（当 1.0 用）", st4["per_lane"].get("talk", {}).get("w") is None,
       st4["per_lane"].get("talk"))
    _p, _s, st5 = HL._warm_pick_lanes(ent, 40, floor_each=20, weight={"talk": -3})
    eq("负权重被抬到 1.0 再写账（与分配一致）", st5["per_lane"].get("talk", {}).get("w"), 1.0)
else:
    ok("② 跳过（模块没导入）", False, _imp)


# ------------------------------------------------ ③ 访问账（lane-visit.json）
print("\n[③ 访问记账：记次数与末次时刻，权重有上限]")
if HL is not None:
    _vp = TMP / "lane-visit.json"
    HL.timebook._visit_path = lambda: _vp                      # 打桩到临时目录
    HL._VISIT.update({"doc": None, "dirty": 0, "t": 0.0})
    HL.lane_visit_note("talk")
    ok("第一次记就落盘（t=0 时 60 秒节流立刻满足）", _vp.is_file())
    doc = json.loads(_vp.read_text(encoding="utf-8"))
    eq("账文件带版本号（P130 起是 2：按天记）", doc.get("v"), 2)
    eq("talk 记了 1 次", doc["lanes"]["talk"]["n"], 1)
    ok("记了末次时刻", len(str(doc["lanes"]["talk"].get("last"))) >= 16)

    for _ in range(7):
        HL.lane_visit_note("talk")
    HL._visit_save(HL._VISIT["doc"])                   # 节流中，显式落一次
    doc = json.loads(_vp.read_text(encoding="utf-8"))
    eq("累计到 8 次", doc["lanes"]["talk"]["n"], 8)

    w = HL.lane_visit_weights(doc=doc["lanes"])
    eq("8 次 → 权重 7（1+min(n,6)）", w.get("talk"), 7.0)
    eq("没开过的支路不在表里（调用端兜底 1.0）", w.get("reverse"), None)
    ok("传整份文档（顶层带 v / lanes）也不炸", isinstance(HL.lane_visit_weights(doc=doc), dict))

    HL.lane_visit_note("")
    HL.lane_visit_note(None)
    doc = json.loads(_vp.read_text(encoding="utf-8"))
    ok("空 lane 不记账（全部 ≠ 某一支路）", "" not in doc["lanes"] and len(doc["lanes"]) == 1)

    # 上次打开是 10 天前 → 权重回到 1.0（"最近七天"才有加成）
    # P130 改了口径：老格式只把 last 那天记 1 次，所以窗口外干脆不出现这条，
    # 调用方拿到的缺省仍是 1.0。这里按新口径断言"不出现"，不再要求一个 1.0 的键。
    old = {"talk": {"n": 30, "last": time.strftime("%Y-%m-%d %H:%M:%S",
                                                   time.localtime(time.time() - 10 * 86400))}}
    eq("十天没开 → 窗口外不出现（缺省 1.0）", HL.lane_visit_weights(doc=old).get("talk"), None)
    # P130：老格式的累计次数不搬。今天那条 last 只算 1 次打开 → 1 + 1 = 2.0，
    # 而不是按 9999 次顶到封顶。
    eq("老账的累计次数不搬（9999 次也只算 1 次打开）",
       HL.lane_visit_weights(doc={"talk": {
           "n": 9999, "last": time.strftime("%Y-%m-%d %H:%M:%S")}}).get("talk"), 2.0)
    eq("坏时刻字符串 → 不出现（缺省 1.0）",
       HL.lane_visit_weights(doc={"talk": {"n": 5, "last": "??"}}).get("talk"), None)

    _vp.write_text("{ 这不是 json", encoding="utf-8")
    eq("账坏了当没有（不抛）", HL._visit_load(), {})
    ok("列表接口会记账", "lane_visit_note(ctx.qs.get(\"lane\", [\"\"])[0])" in HLANE)
    ok("预热真把权重传下去", "weight=_wts" in HLANE and "lane_visit_weights()" in HLANE)
    ok("预热摘要带 weighted / weights", '"weighted": bool(_stat.get("weighted")), "weights": _wts' in HLANE)
else:
    ok("③ 跳过（模块没导入）", False, _imp)


# ------------------------------------------------ ④ 近七期耗时小表（后端压账）
print("\n[④ 近七期耗时小表：只给页面要的两列]")
if HL is not None:
    hist = []
    for i in range(20):
        hist.append({"at": "2026-12-%02d 10:00:00" % (i + 1),
                     "rows": [{"lane": "talk", "cold_ms": 100 + i * 10, "bytes": 123},
                              {"lane": "reverse", "cold_ms": 128.04}]})
    doc = {"at": hist[-1]["at"], "history": hist}
    out = HL.trim_time_hist(doc)
    eq("20 期压成 7 期", len(out), 7)
    eq("留的是最新的 7 期", out[-1]["at"], "2026-12-20 10:00:00")
    eq("每期只剩 lane / cold_ms 两列",
       sorted(out[0]["rows"][0].keys()), ["cold_ms", "lane"])
    eq("cold_ms 保留一位小数", out[0]["rows"][1]["cold_ms"], 128.0)
    eq("空账 → 空表", HL.trim_time_hist({}), [])
    eq("None → 空表", HL.trim_time_hist(None), [])
    bad = {"history": [{"at": "x", "rows": [{"lane": "talk"}, {"lane": "cut", "cold_ms": "abc"},
                                            {"lane": "drama", "cold_ms": 5}]}]}
    eq("坏行被剔掉，好行留下", len(HL.trim_time_hist(bad)[0]["rows"]), 1)
    eq("全部坏行的期次整期不出现",
       len(HL.trim_time_hist({"history": [{"at": "x", "rows": [{"lane": "talk"}]}]})), 0)
    ok("list-time 接口下发了 history", 'v["history"] = trim_time_hist(doc)' in HLANE)
    ok("页面上有折叠小表的容器", 'id="listTimeFold"' in HTML)
    ok("小表默认收起（不带 open）", '<details id="listTimeFold" class="hint" hidden' in HTML)
    ok("表内自己滚（不撑长页面）", "max-height:190px;overflow:auto" in JS)
else:
    ok("④ 跳过（模块没导入）", False, _imp)


print("\n[④-b 小表渲染真跑（node）]")
_lt = _js.func_of(JS, "ltFoldHtml")
# P151 起表头那句由 ltGapHeadTxt 出，ltFoldHtml 里直接调它；单抽 ltFoldHtml 少了这个就是语法错
_lt_head = _js.func_of(JS, "ltGapHeadTxt")
_lt_haskey = _js.func_of(JS, "ltHasKey")
_lanes_const = _js.const_of(JS, "LT_LANES")
ok("ltFoldHtml 抽得出来", bool(_lt), repr(_lt[:60]))
ok("LT_LANES 抽得出来", bool(_lanes_const), repr(_lanes_const[:60]))
if _lt and _lanes_const:
    res, err = _js.run_node([ESC_JS, _lanes_const, _lt_haskey, _lt_head, _lt], """
    const hist = [
      {at: '2026-12-20 21:00:00', rows: [{lane: 'talk', cold_ms: 680.4}, {lane: 'reverse', cold_ms: 128.0}]},
      {at: '2026-12-21 09:00:00', rows: [{lane: 'talk', cold_ms: 3958.6}, {lane: 'reverse', cold_ms: 210.0}]}
    ];
    const html = ltFoldHtml(hist);
    out = {len: html.length, hasTable: html.includes('<table'), has3k: html.includes('3959'),
           twoRows: (html.match(/<tr/g) || []).length, newestFirst: html.indexOf('12-21') < html.indexOf('12-20'),
           empty: ltFoldHtml([])};
    """)
    if res is None:
        ok("node 跑得起来", False, err)
    else:
        ok("node 跑得起来", True)
        ok("空历史 → 空串（容器整个收起）", res.get("empty") == "")
        ok("画出了表格", res.get("hasTable") is True, res)
        eq("两期 + 表头 = 3 个 tr", res.get("twoRows"), 3)
        ok("越新在上", res.get("newestFirst") is True)
        ok("毫秒数四舍五入到整数", res.get("has3k") is True, res.get("has3k"))


# ------------------------------------------------ ⑤ 详情页改动日志
print("\n[⑤ 详情页改动日志：20 条、三种状态说清楚]")
ok("详情页有改动日志块", "elogBlock" in JS and "${elogBlock}" in JS)
ok("没有账文件时明说「当时没记」", "这一片建于改动记账之前" in JS)
ok("有账但空时也说清楚", "还没有改过任何镜头" in JS)
ok("标题给条数", "改动日志：最近 ${rows.length} 条" in JS)
ok("旧值 → 新值两色区分", 'color:var(--bad)' in JS and 'color:var(--okc)' in JS)
ok("一条一行：时刻 / 镜 / 字段", "镜' + shot" in JS.replace('"', "'"))
ok("日志区自己滚（最多 260px）", "max-height:260px;overflow:auto" in JS)
ok("后端下发 edit_log_has", '"edit_log_has": bool((out_dir / "edit_log.json").is_file())' in HLANE)
ok("前端按 has=false 分支", "d.edit_log_has === false" in JS)


# ------------------------------------------------ ⑥ 表单：4K 降噪开关接线
print("\n[⑥ 表单接线：codevDenoise 进提交、记偏好]")
ok("表单有 4K 降噪 select", 'id="codevDenoise"' in HTML)
ok("默认选 light", '<option value="light" selected>' in HTML)
ok("只有两档（light / off）", HTML.count('<option value="off"') >= 1 and 'value="heavy"' not in HTML)
ok("提交带 codev_denoise", "codev_denoise:" in JS and "codevDenoise" in JS)
ok("不带就缺省 light", ".trim().toLowerCase() || 'light'" in JS)
ok("偏好记忆含 denoise", "denoise: g('codevDenoise')" in JS)
ok("还原偏好时回填", "put('codevDenoise', p.denoise)" in JS)
ok("改了就存偏好", "'codevHiShots', 'codevDenoise'" in JS)
ok("提示写清「只对 4K 档生效」", "只对 4K 档生效" in HTML)


# ------------------------------------------------ ⑦ long_baseline --compare
print("\n[⑦ 长片基线脚本 --compare：同 scale + 同 hi 才并排]")
ok("有 --compare 参数", '"--compare"' in LB)
ok("有 --vs 别名", '"--vs"' in LB)
ok("有 --denoise 参数", '"--denoise"' in LB)
ok("compare 写进新账（vs 字段）", 'doc["vs"] = vs' in LB)
if LBm is not None:
    old = {"when": "2026-12-26 21:25:00", "runs": [
        {"scale": 1, "hi": "", "sec": 100.0, "bytes": 1000000},
        {"scale": 2, "hi": "", "sec": 400.0, "bytes": 8000000},
        {"scale": 2, "hi": "auto", "sec": 394.1, "bytes": 15438767, "denoise": "hqdn3d=1.5:1.5:3:3"}]}
    new = {"when": "2026-12-27 10:00:00", "runs": [
        {"scale": 1, "hi": "", "sec": 90.0, "bytes": 900000, "denoise": "light"},
        {"scale": 2, "hi": "auto", "sec": 360.0, "bytes": 14000000, "denoise": "light"}]}
    op = TMP / "old.json"
    op.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
    vs = LBm.compare_docs(new, "", str(op), TMP / "new.json")
    eq("比出两行（1080 + 4khi）", len(vs.get("rows") or []), 2)
    r0 = (vs["rows"][0] if vs.get("rows") else {})
    eq("1080 秒差 −10%", r0.get("sec_pct"), -10.0)
    eq("1080 体积差 −10%", r0.get("bytes_pct"), -10.0)
    ok("旧账 1080 那轮没记降噪 → 写「（未记）」", r0.get("denoise_old") == "（未记）",
       r0.get("denoise_old"))
    ok("旧账 4K 那轮记了滤镜串 → 照抄", (vs["rows"][1].get("denoise_old")
                                          if len(vs.get("rows") or []) > 1 else "")
       == "hqdn3d=1.5:1.5:3:3", vs.get("rows"))
    eq("整片 4K 那轮没出现在新账里 → 不并排", len([r for r in (vs.get("rows") or []) if r.get("hi") == ""]), 1)
    eq("账路径记成相对路径", str(vs.get("doc") or "").replace("\\", "/").endswith("old.json"), True)
    eq("旧账时刻带上", vs.get("when"), "2026-12-26 21:25:00")

    vs2 = LBm.compare_docs({"runs": [{"scale": 2, "hi": "2,5", "sec": 1, "bytes": 1}]},
                           "", str(op), TMP / "new.json")
    eq("hi 不同 → 一行都不比", vs2.get("rows"), [])
    vs3 = LBm.compare_docs(new, "", str(TMP / "nope.json"), TMP / "new.json")
    eq("账不存在 → 空（不抛）", vs3, {})

    # auto：同目录挑 when 最新的一份，且要跳过自己
    aw = TMP / "auto"
    aw.mkdir(exist_ok=True)
    (aw / "a.json").write_text(json.dumps({"when": "2026-12-25 10:00:00", "runs": [
        {"scale": 1, "hi": "", "sec": 200.0, "bytes": 2000000}]}), encoding="utf-8")
    (aw / "b.json").write_text(json.dumps({"when": "2026-12-27 09:00:00", "runs": [
        {"scale": 1, "hi": "", "sec": 100.0, "bytes": 1000000}]}), encoding="utf-8")
    me = aw / "me.json"
    me.write_text(json.dumps({"when": "2026-12-27 10:00:00", "runs": []}), encoding="utf-8")
    vs4 = LBm.compare_docs({"runs": [{"scale": 1, "hi": "", "sec": 95.0, "bytes": 950000}]},
                           "auto", "", me)
    eq("auto 挑最近的一份（b 而不是 a）", vs4.get("when"), "2026-12-27 09:00:00")
    eq("auto 不拿自己比自己", vs4.get("rows") and vs4["rows"][0].get("sec_old"), 100.0)
else:
    ok("⑦ 跳过（模块没导入）", False, _imp3)


# ------------------------------------------------ ⑧ crf22 + 降噪这一格
print("\n[⑧ crf22 + 降噪：参数表与压测账]")
if VP is not None:
    tags = [t for t, _e in VP.COMBOS]
    ok("组合表里有 crf22+dns", "crf22+dns" in tags, tags)
    ok("组合表里有 crf21+dns（对照用）", "crf21+dns" in tags)
    ok("降噪串与成片一致", VP.DNS == "hqdn3d=1.5:1.5:3:3", VP.DNS)
    ok("crf22+dns 真的把 crf 22 传下去",
       ["-crf", "22", "-dns", VP.DNS] in [e for _t, e in VP.COMBOS])
else:
    ok("⑧ 跳过（模块没导入）", False, _imp4)
_v2 = ROOT / "docs" / "P129" / "volume2.json"
if _v2.is_file():
    vj = json.loads(_v2.read_text(encoding="utf-8"))
    rows = vj.get("rows") or []
    ok("账里两段都量了", sorted({r["seg"] for r in rows}) == ["hi", "up"], rows[:2])
    by = {(r["seg"], r["tag"]): r for r in rows}
    ok("两段都有 crf22+dns", ("up", "crf22+dns") in by and ("hi", "crf22+dns") in by)
    if ("up", "crf22+dns") in by and ("up", "crf20") in by:
        ok("crf22+dns 比 crf20 小", by[("up", "crf22+dns")]["mb"] < by[("up", "crf20")]["mb"],
           (by[("up", "crf22+dns")]["mb"], by[("up", "crf20")]["mb"]))
        ok("体积比与实测一致（≤0.5）",
           by[("up", "crf22+dns")].get("ratio", 9) and by[("up", "crf22+dns")]["ratio"] <= 0.5,
           by[("up", "crf22+dns")].get("ratio"))
    if ("hi", "crf22+dns") in by:
        ok("SSIM 仍 ≥0.98（画质没掉下去）", (by[("hi", "crf22+dns")].get("ssim") or 0) >= 0.98,
           by[("hi", "crf22+dns")].get("ssim"))
else:
    ok("压测账还没生成（不编数，只记一条）", True, "docs/P129/volume2.json 不在盘上")


# ------------------------------------------- ⑨ C6 缺账时的早退（错误要能读）
print("\n[⑨ C6 拿不到账时：报一句人话，而不是 FileNotFoundError]")
ok("C6 先看 edit.json 在不在",
   'if not (out / "edit.json").is_file():' in CVPY)
ok("C6 也守着 frames/frames.json",
   'if not (out / "frames" / "frames.json").is_file():' in CVPY)
ok("报的是「先看上面那一步」而不是抛栈",
   "C1 剪辑表没通过，先看上面那一步的报错" in CVPY)
if CV is not None:
    _empty = TMP / "c6empty"
    _empty.mkdir(exist_ok=True)
    _ctx = SimpleNamespace(output_path=_empty, errors=[], warnings=[],
                           steps=[{"stdout": ""}], notify=lambda: None,
                           _gate_abort=False, cfg={})
    _threw = ""
    try:
        CV._c6_final(_ctx)
    except Exception as e:                               # noqa: BLE001
        _threw = str(e)[:120]
    eq("缺 edit.json 时不抛异常", _threw, "")
    ok("errors 里落下可读的一句",
       bool(_ctx.errors) and "缺 edit.json" in _ctx.errors[0], _ctx.errors)
    # 只缺帧账：edit.json 有了，frames.json 还是没有 → 第二条消息
    (_empty / "edit.json").write_text(json.dumps({"total_sec": 16.5, "shots": []}),
                                      encoding="utf-8")
    _ctx2 = SimpleNamespace(output_path=_empty, errors=[], warnings=[],
                            steps=[{"stdout": ""}], notify=lambda: None,
                            _gate_abort=False, cfg={})
    _threw2 = ""
    try:
        CV._c6_final(_ctx2)
    except Exception as e:                               # noqa: BLE001
        _threw2 = str(e)[:120]
    eq("缺 frames.json 时也不抛", _threw2, "")
    ok("第二个缺口的消息是「C4 没渲成」",
       bool(_ctx2.errors) and "C4 逐帧没渲成" in _ctx2.errors[0], _ctx2.errors)
    # 门没过时仍然走"跳过"，不该被这两条检查抢在前面
    _ctx3 = SimpleNamespace(output_path=_empty, errors=[], warnings=[],
                            steps=[{"stdout": ""}], notify=lambda: None,
                            _gate_abort=True, cfg={})
    CV._c6_final(_ctx3)
    eq("门没过 → 不产生 error", _ctx3.errors, [])
    ok("门没过 → 步骤说明写「跳过」", "跳过" in _ctx3.steps[-1]["stdout"],
       _ctx3.steps[-1]["stdout"])
else:
    ok("⑨ 跳过（模块没导入）", False, _imp2)


print("\n合计：%d 项通过，%d 项失败" % (OK[0], OK[1]))
json.dump({"ok": OK[0], "fail": OK[1]},
          open(ROOT / "docs" / "P129" / "selftest.json", "w", encoding="utf-8")
          if (ROOT / "docs" / "P129").is_dir() else open(os.devnull, "w", encoding="utf-8"),
          ensure_ascii=False)
sys.exit(1 if OK[1] else 0)
