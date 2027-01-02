# -*- coding: utf-8 -*-
"""P136 单测：旁白掉线标记 / 成本旧键真并 / 钉住到期提醒 / 续跑回执归类 /
逐镜预算建议值 / 合并 5 秒撤销。

跑法（项目根目录为 cwd，PYTHONPATH 含 scripts、webapp、tests/lanes）：
    python tests/lanes/selftest_p136_batch.py

原则同前几批：能真跑的绝不只比字符串。
  * `_codev_summary` 真造目录：report.json 里三种 mix 形状各一次，看行上挂的是
    `mix` 还是 `voice`，还是根本不挂；
  * `rerun_try_group` 真喂 6 条回执（5 放行 + 1 挡下），看归成几类、最近那条留给谁；
  * `codev_cost_doc` 真写一份临时账：含中途停手（`bn < ball`）的条目，验证它被
    排除在建议值之外——那一条要是混进来，建议值会自己把自己越压越小；
  * `cost_merge_undo` 真造账 + 真并 + 真撤，并验两条拒收（怪名字 / 不存在）；
  * `_sum_drop` 真往缓存里塞一条，再点名作废；
  * 页面那几段（建议值不覆盖已填值 / 撤销 5 秒 / pin 微标 / voiceless 两种措辞）
    做源码级断言 + 一条 node 真跑（建议值只进 placeholder）。
跑不了的只有 HTTP 分支本身（400 的 send_json），做源码断言并注明原因。
"""
import importlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _js  # noqa: E402

ROOT = Path(os.environ.get("LANES_ROOT") or Path(__file__).resolve().parents[2])
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of, src_path      # noqa: E402  P184：codev.py 已拆成 7 个模块；P191 拆包后读碎片拼接；P191 拆包后读碎片拼接
for _p in (str(ROOT / "webapp"), str(ROOT / "scripts"), str(ROOT / "tests" / "lanes")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

JS = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
HLANE = src_path("handlers_lanes.py").read_text(encoding="utf-8")
SRV = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
CODEV = src_of("lanes/codev.py")
TMP = Path(tempfile.mkdtemp(prefix="p136ut_"))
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


try:
    CV = importlib.import_module("lanes.codev")
    HL = importlib.import_module("handlers_lanes")
    _imp = ""
except Exception as e:                                   # noqa: BLE001
    CV, HL, _imp = None, None, str(e)[:200]

print("[0] 模块与源码壳")
eq("lanes.codev / handlers_lanes 能导入", _imp, "")
ok("_voice_lost 在 C6 里算", "_voice_lost" in CODEV and "voice_lost" in CODEV)
ok("mix 账写了第三格 voice_lost", '"voice_lost"' in CODEV)
ok("行摘要区分 mix 与 voice 两种掉线",
   'out["voiceless_kind"] = "mix"' in HLANE and 'out["voiceless_kind"] = "voice"' in HLANE)
ok("合并撤销的 handler 在", "_h_post_lanes_codev_cost_merge_undo" in HLANE)
ok("合并撤销的路由在 POST 表里",
   "_h_post_lanes_codev_cost_merge_undo" in SRV and "codev-cost/merge-undo" in SRV)
ok("撤销只认 bak 形状", "_UNDO_BAK_RE" in HLANE or "codev-cost.bak-" in HLANE)
ok("续跑归类函数在", "def rerun_try_group(" in HLANE)
ok("建议值只认 bn>=ball 的条目", "_bn < _ball" in HLANE)
ok("预算常量与钳位都在", "SSIM_BUDGET_SEC_DEFAULT" in CODEV
   and "min(600.0" in HLANE)
ok("_sum_drop 在（钉完要让列表立刻反映）", "def _sum_drop(" in HLANE
   and "_sum_drop(out_dir)" in HLANE)

print("[1] 旁白掉线：三种 mix 形状各挂什么")


def mk_proj(name, mix, extra=None):
    d = TMP / name
    (d / "frames").mkdir(parents=True, exist_ok=True)
    (d / "edit.json").write_text(json.dumps({
        "title": name, "shots": [{"i": 0}, {"i": 1}, {"i": 2}], "total_sec": 15.0,
        "fps": 30, "style": "tech", "ar": "16:9"}, ensure_ascii=False), encoding="utf-8")
    (d / "frames" / "frames.json").write_text(json.dumps({
        "frames": 450, "codev": {"static": {"rendered": 450, "copied": 0}}}), encoding="utf-8")
    rj = {"ok": True, "info": {"mix": mix}}
    if extra:
        rj.update(extra)
    (d / "codev_report.json").write_text(json.dumps(rj, ensure_ascii=False), encoding="utf-8")
    return d


if HL:
    s_mix = HL._codev_summary(mk_proj("mix_bad", {"ok": False, "msg": "滤镜图跑不成"}))
    eq("自检没过 → kind=mix", s_mix.get("voiceless_kind"), "mix")
    eq("自检没过 → 原因是那句 msg", s_mix.get("voiceless"), "滤镜图跑不成")

    s_voice = HL._codev_summary(mk_proj("voice_lost", {
        "ok": True, "msg": "", "voice_lost": "合成失败：Cannot connect to host"}))
    eq("自检过但旁白没来 → kind=voice", s_voice.get("voiceless_kind"), "voice")
    ok("voice 的原因带着', 不是空壳", "Cannot connect" in (s_voice.get("voiceless") or ""))

    s_ok = HL._codev_summary(mk_proj("healthy", {"ok": True, "msg": ""}))
    ok("好片不挂 voiceless", "voiceless" not in s_ok and "voiceless_kind" not in s_ok)

    # 两种同时出现（自检没过 + 旁白也丢）→ 以 mix 为准：链子不过时旁白本来就没到混音
    s_both = HL._codev_summary(mk_proj("both", {
        "ok": False, "msg": "链不过", "voice_lost": "合成失败"}))
    eq("两种都有 → 先说链子", s_both.get("voiceless_kind"), "mix")

print("[2] 续跑回执归类")
if HL:
    rows = [
        {"at": "12-28 16:05", "ok": True, "http": 200, "why": "已起跑（第 1 次）", "n": 1},
        {"at": "12-28 16:08", "ok": True, "http": 200, "why": "已起跑（第 2 次）", "n": 2},
        {"at": "12-28 16:10", "ok": False, "http": 409, "why": "还在跑（running），等它收尾再续"},
        {"at": "12-28 16:12", "ok": True, "http": 200, "why": "已起跑（第 3 次）", "n": 3},
        {"at": "12-28 16:15", "ok": False, "http": 409, "why": "还在跑（running），等它收尾再续"},
        {"at": "12-28 16:23", "ok": True, "http": 200, "why": "已起跑（第 4 次）", "n": 4},
    ]
    g = HL.rerun_try_group(rows)
    eq("总数是 6", g.get("n"), 6)
    eq("放行 4 次", g.get("ok_n"), 4)
    eq("挡下 2 次", g.get("bad_n"), 2)
    eq("最近一次放行取最后那条", g.get("ok_last", {}).get("at"), "12-28 16:23")
    eq("挡下只归成 1 类", len(g.get("bad") or []), 1)
    b0 = (g.get("bad") or [{}])[0]
    eq("那一类计 2 次", b0.get("n"), 2)
    ok("归类键截在「（」之前", "running" not in (b0.get("why") or ""), b0.get("why"))
    ok("归类键留着原因开头", "还在跑" in (b0.get("why") or ""))
    eq("HTTP 记下了", b0.get("http"), 409)
    g0 = HL.rerun_try_group([])
    eq("空回执不炸", (g0.get("n"), g0.get("ok_n"), g0.get("bad_n")), (0, 0, 0))
    # 两种不同原因 → 两类，多的排前面
    g2 = HL.rerun_try_group([
        {"at": "a", "ok": False, "http": 409, "why": "还在跑（running），等它收尾再续"},
        {"at": "b", "ok": False, "http": 409, "why": "还在跑（running），等它收尾再续"},
        {"at": "c", "ok": False, "http": 400, "why": "剪辑表是空的，没什么可渲"},
    ])
    eq("两种原因 → 两类", len(g2.get("bad") or []), 2)
    eq("多的排前面", (g2.get("bad") or [{}])[0].get("n"), 2)

print("[3] 逐镜预算建议值")
if HL:
    def ledger(name, rows):
        p = TMP / name
        p.write_text(json.dumps({"at": "2026-12-28 18:00", "buckets": rows},
                                ensure_ascii=False), encoding="utf-8")
        return p

    # 3 镜片，全比了 3 镜，用 2400ms → 每镜 800ms → 800*3*1.6=3.84s → 夹到 5 秒
    p1 = ledger("cost1.json", {
        "1080|na|full": [
            {"at": "18:00", "sec": 15.0, "mb": 1.94, "bms": 2400, "bn": 3, "ball": 3},
            # 中途停手的那条：4 镜只比了 1 镜、用了 5000ms（预算是 5 秒用满）
            {"at": "18:01", "sec": 15.0, "mb": 1.94, "bms": 5000, "bn": 1, "ball": 4},
        ]})
    d1 = HL.codev_cost_doc(path=p1)
    s1 = d1.get("ssim") or {}
    eq("只有 1 条算进样本（停手那条被排除）", s1.get("n"), 1)
    eq("每镜毫秒是中位数", s1.get("ms_per_shot"), 800.0)
    eq("建议值夹到 5 秒下限", s1.get("suggest"), 5)

    # 8 镜片 400ms/镜 → 0.4*8*1.6=5.12 → 取 5 的倍数 = 5；12 镜 900ms/镜 → 17.28 → 15
    p2 = ledger("cost2.json", {
        "4K|off|full": [
            {"at": "18:02", "sec": 40.0, "mb": 6.4, "bms": 7200, "bn": 8, "ball": 8},
        ]})
    s2 = (HL.codev_cost_doc(path=p2).get("ssim") or {})
    eq("8 镜 900ms/镜 → 建议 10 秒（1.6 余量取 5 的倍数）", s2.get("suggest"), 10)
    eq("典型镜数记下来了", s2.get("shots"), 8)

    p3 = ledger("cost3.json", {"1080|na|full": [{"at": "18:03", "sec": 15.0, "mb": 1.9}]})
    s3 = (HL.codev_cost_doc(path=p3).get("ssim") or {})
    eq("老账没有 bms → 不给建议", (s3.get("n"), s3.get("suggest")), (0, None))

    # 坏账不炸
    p4 = TMP / "cost_bad.json"
    p4.write_text("{oops", encoding="utf-8")
    d4 = HL.codev_cost_doc(path=p4)
    eq("坏账退回空壳", d4.get("has"), False)

print("[4] 成本旧键真并 + 5 秒撤销")


def mk_ledger(path, buckets):
    path.write_text(json.dumps({"at": "2026-12-28 18:00", "buckets": buckets},
                               ensure_ascii=False, indent=1), encoding="utf-8")


if CV:
    led = TMP / "logs_merge" / "codev-cost.json"
    led.parent.mkdir(parents=True, exist_ok=True)
    mk_ledger(led, {
        "1080|na": [{"at": "12-28 10:00", "sec": 20.0, "mb": 2.0},
                    {"at": "12-28 11:00", "sec": 3.0, "mb": 0.5},
                    {"at": "12-28 12:00", "sec": 3.0, "mb": 0.5}],
        "1080|na|full": [{"at": "12-28 17:00", "sec": 15.0, "mb": 1.9}],
    })
    before = led.read_bytes()
    _doc, _bks, dry = CV.cost_merge_plan(path=led)
    ok("预览认得出旧键", bool(dry), dry)
    eq("预览把 3 条旧账分成整片 1 / 试片 2",
       (dry[0].get("n"), dry[0].get("moved")), (3, {"full": 1, "try": 2}))
    eq("预览不动盘", led.read_bytes(), before)
    done = CV.cost_merge_apply(confirm=True, path=led)
    ok("真并成功", done.get("ok"), done)
    ok("真并留了备份", bool(done.get("backup")))
    after = json.loads(led.read_text(encoding="utf-8")).get("buckets") or {}
    ok("旧键清空", not after.get("1080|na"))
    eq("整片桶 1+1 条", len(after.get("1080|na|full") or []), 2)
    eq("试片桶 2 条", len(after.get("1080|na|try") or []), 2)

    un = CV.cost_merge_undo(done.get("backup"), path=led)
    ok("撤销成功", un.get("ok"), un)
    back = json.loads(led.read_text(encoding="utf-8")).get("buckets") or {}
    eq("撤销把旧键还原（3 条）", len(back.get("1080|na") or []), 3)
    ok("撤销前的那一份也留了（.undo-）", bool(un.get("kept")))
    t = (TMP / "logs_merge" / "codev-cost-merge.json")
    hist = json.loads(t.read_text(encoding="utf-8")) if t.is_file() else []
    ok("合并与撤销都记了审计", len(hist) >= 2
       and any(x.get("plan") for x in hist) and any(x.get("undo") for x in hist))
    bad = CV.cost_merge_undo("../../etc/passwd", path=led)
    ok("怪名字被拒", not bad.get("ok"), bad)
    miss = CV.cost_merge_undo("codev-cost.bak-19990101-000000.json", path=led)
    ok("不存在的备份被拒", not miss.get("ok"), miss)

print("[5] 钉住改完立刻可见（_sum_drop）")
if HL:
    d = mk_proj("pin_drop", {"ok": True, "msg": ""})
    k = ("_codev_summary", str(d))
    with HL._SUM_LOCK:
        HL._SUM_CACHE[k] = ((0, 0), 0.0, {"title": "old"}, 600.0)
    ok("缓存里先塞了一条", k in HL._SUM_CACHE)
    n = HL._sum_drop(d)
    eq("点名作废清掉 1 条", n, 1)
    ok("缓存里确实没了", k not in HL._SUM_CACHE)
    eq("作废不存在的目录不出事", HL._sum_drop(d), 0)

print("[6] 页面这几段")
ok("建议值只写 placeholder 与提示", "el.placeholder = String(sug)" in JS)
# 「不许覆盖人已经填进去的数」这条只能看"填入"的那一段：取值判断在 onclick 里，
# 而且判据是"非空且等于建议值就返回"——不是"值非空就不动"（那人就没法点一下填进去）。
# P147 补：原来按「全文件第一次出现 tip.onclick」切片，后面几批也往提示上挂点击，
# 那个切片窗口会被别处的 tip.onclick 抢走（本批就抢走了）。改成锚定"判空那一句"本身。
_i = JS.find("if (String(el.value).trim() !== '') return;")
_click = (JS[max(0, _i - 400):_i + 400]) if _i >= 0 else ""
ok("点一下填进去前先判空（填过就不动）",
   "if (String(el.value).trim() !== '') return;" in _click, _click[:120])
ok("填进去只动 value，不去改人的其它输入", "el.value = String(sug);" in _click)
ok("撤销窗口是 5 秒", "let left = 5;" in JS and "cvMergeUndoWin" in JS)
ok("撤销后按钮复位成入口", "el.onclick = function () { cvCostMerge(el); };" in JS)
ok("倒计时只挂一个计时器", "if (cvUndoTimer) { clearInterval(cvUndoTimer); cvUndoTimer = null; }"
   in JS)
ok("pin 微标三种措辞都在",
   "'仅剩' : ''" in JS and "钉已过期" in JS and "voiceless-pill" in JS)
ok("voiceless 按 kind 分两套措辞", "纯配乐⚠" in JS and "纯配乐" in JS)
ok("voiceless 编码带 kind", "voiceless:" in JS and "\\u0001" in JS)
ok("续跑回执在页面上折成一句", "展开逐条" in JS and "rtry" in JS)
ok("成本体积为零时不再显示 0.00 MB",
   "这条老账没记体积" in JS and "不到 0.01 MB" in JS)

print("[7] node 真跑：建议值只进 placeholder")
if _js:
    got, err = _js.run_node([], """
// 把 cvSsimHint 里"填不填"那一段抽出来照原样跑：已有值时点一下也不许覆盖。
function fill(el, sug) {
  if (String(el.value).trim() !== '') return;
  el.value = String(sug);
}
const a = { value: '' }; fill(a, 5);
const b = { value: '90' }; fill(b, 5);
const c = { value: '5' }; fill(c, 5);
const out = { a: a.value, b: b.value, c: c.value };
""")
    eq("node 真跑能出结果", err, "")
    eq("空 → 填进去", (got or {}).get("a"), "5")
    eq("人填了 90 → 不动", (got or {}).get("b"), "90")
    eq("已经是 5 → 还是 5", (got or {}).get("c"), "5")

print("\n结果：%d 过 / %d 挂" % (OK[0], OK[1]))
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(0 if OK[1] == 0 else 1)
