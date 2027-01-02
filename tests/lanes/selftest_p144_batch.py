# -*- coding: utf-8 -*-
"""P144 单测：过期那句自己可点 / 骨架那句点开看账 / 列表告警支路名可点且写明冷热 /
旁白账摊开与单条撤 / 成本账样本不足要明说 / 搜索框三种前缀。

跑法（项目根目录为 cwd，PYTHONPATH 含 scripts、webapp、tests/lanes）：
    python tests/lanes/selftest_p144_batch.py

这一批六条都是"上一批把话写出来了，但话里那件事还得人自己去做"：
  * P143 说过期了就"可以点一次「哪一趟？」"——那就等于让人自己去找那一行；
  * P143 骨架那句给了两个数，没给"这两个数怎么来的、就这么准吗"的出口；
  * P128 的告警只报"reverse 慢了 9 倍"，名字不可点，也没说这一期是冷还是定时量的；
  * P143 把旁白失败账落盘了，页面上却只露最近一条，其余十几条谁也看不见；
  * P143 成本格写了"整片 10 条 / 试片 0 条"，那个 0 看不出是"还没拍"还是"不准"；
  * P122 的搜索框只会整条串搜，写"语音"会把标题里带"语音"的也搜进来。
"""
import importlib
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _src import src_of  # noqa: E402  P192：lanes.js 已切成 12 片，读碎片拼接
import _js  # noqa: E402

ROOT = Path(os.environ.get("LANES_ROOT") or Path(__file__).resolve().parents[2])
for _p in (str(ROOT / "webapp"), str(ROOT / "scripts"), str(ROOT / "tests" / "lanes")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

JS = src_of("static/lanes.js")
HTML = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")
TMP = Path(tempfile.mkdtemp(prefix="p144ut_"))
OK = [0, 0]

LS_STUB = """
var LS = {};
var localStorage = {
  getItem: function (k) { return Object.prototype.hasOwnProperty.call(LS, k) ? LS[k] : null; },
  setItem: function (k, v) { LS[k] = String(v); },
  removeItem: function (k) { delete LS[k]; }
};
function esc(s) { return String(s == null ? '' : s); }
"""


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
    HL = importlib.import_module("handlers_lanes")
except Exception as e:                          # noqa: BLE001
    HL = None
    print("导入失败：%s" % e)


# ── 1. 过期那句自己就是按钮 ────────────────────────────────────
print("[1] 对账读数过期那句：点它当场重对一次")
if _js.node_exe():
    parts = [LS_STUB,
             _js.func_of(JS, "cvWideAgeTxt"),
             "var cvWideCost = {};",
             "function cvWideBar() { cvWideBarN += 1; }",
             "var cvWideBarN = 0;",
             "function cvWideKey() { return '6h'; }",
             "function cvWideSec() { return 21600; }",
             "function cvAnonDoc() { return { rows: [{ bucket: 'a|on|full', at: '2026-12-20 10:00:00', job: 'abc' }] }; }",
             "function jobNote() {}",
             "var cvWideAgainBusy = false;",
             "function $(id) { return null; }",
             "var lastUrl = '';",
             "async function jget(u) { lastUrl = u; return { scanned: 7, ms: 3, hit: 'hit' }; }",
             "async " + _js.func_of(JS, "cvWideAgain")]

    got, err = _js.run_node(parts, """
      var now = Date.now();
      cvWideCost['6h'] = { scanned: 190, ms: 8, at: now - 1000 * 60 * 60 * 6 };
      var fresh = cvWideAgeTxt('6h');
      cvWideCost['6h'] = { scanned: 190, ms: 8, at: now - 1000 * 60 * 60 * 24 * 3 };
      var old = cvWideAgeTxt('6h');
      await cvWideAgain();
      out = { fresh: fresh, old: old, url: lastUrl, cost: cvWideCost['6h'],
              bars: cvWideBarN, busy: cvWideAgainBusy };
    """, async_wrap=True)
    ok("过期分支算得出来", bool(got) and isinstance(got.get("old"), str), err)
    if got:
        eq("一天以内不唠叨", got.get("fresh"), "")
        ok("三天前那句里带可点的「点这里重对一次」",
           "点这里重对一次" in str(got.get("old")) and "data-wide-again" in str(got.get("old")),
           str(got.get("old")))
        ok("那句里不再只写「可以点一次「哪一趟？」」照旧等人自己去找",
           "哪一趟" not in str(got.get("old")), str(got.get("old")))
        cost = got.get("cost") or {}
        eq("重对之后扫目录数与毫秒换成本次的", (cost.get("scanned"), cost.get("ms")), (7, 3))
        ok("重对之后时刻换新（不是原来那个三天前）",
           float(cost.get("at") or 0) > (__import__("time").time() - 60) * 1000, cost.get("at"))
        ok("重对之后档位行重画了一次", int(got.get("bars") or 0) >= 1, got.get("bars"))
        eq("重对之后不再卡在 busy 上", got.get("busy"), False)
        ok("重对走的是同一支对账接口，且带上了当前档位的宽窗",
           "codev-cost/where" in str(got.get("url")) and "wide=21600" in str(got.get("url")),
           got.get("url"))
else:
    print("  跳过：这台的 node 不在 PATH 上")


# ── 2. 骨架那句点开看账 ───────────────────────────────────────
print("[2] 骨架那句：点开看这一路最近几次是怎么量的")
if _js.node_exe():
    # P145：roweightBriefHtml 后来开始调 roweightRestTxt 了。手写 func_of 清单
    # 一漏就是 ReferenceError（报的却是被抽的那个函数），所以这里改成按依赖自动抽。
    parts = [LS_STUB] + _js.pull(JS, ["roweightNoteTxt", "roweightBriefHtml"]) + ["var S = {};"]
    BRIEF = [
        {"at": "2026-12-29 14:28:36", "rows": 24, "mode": 147, "second": 118,
         "n_mode": 9, "n_second": 5, "heights": 24},
        {"at": "2026-12-29 15:37:10", "rows": 24, "mode": 147, "second": 118,
         "n_mode": 12, "n_second": 5, "heights": 24},
        {"at": "2026-12-29 15:37:24", "rows": 24, "mode": 147, "second": 118,
         "n_mode": 9, "n_second": 5, "heights": 24},
    ]
    got, err = _js.run_node(parts, (
        "S = { lane: 'codev', roweight: { lane: 'codev', has: true, mode: 147, second: 118,\n"
        "  rows: 24, samples: 3, at: '2026-12-29 15:37:24',\n"
        "  heights: [148,147,147,118,118,148,118,143,113,118,118,142,142,142,148,"
        "147,147,147,147,147,147,147,171,171],\n"
        "  brief: %s } };\n"
        "var t = roweightNoteTxt('codev');\n"
        "var h = roweightBriefHtml('codev');\n"
        "S.roweight.brief = [];\n"
        "var t2 = roweightNoteTxt('codev');\n"
        "var h2 = roweightBriefHtml('codev');\n"
        "out = { t: t, h: h, t2: t2, h2: h2 };" % json.dumps(BRIEF)))
    ok("有账时那句照旧给两档比例", bool(got) and "147 占 9" in str(got.get("t")), err)
    if got:
        ok("那句后面挂了「这是怎么量出来的」",
           "这是怎么量出来的" in str(got.get("t")) and "data-rowex" in str(got.get("t")),
           got.get("t"))
        h = str(got.get("h") or "")
        ok("展开后逐次列出采样（3 次都在）", h.count("行 →") == 3, h)
        ok("每次都能看出这次两档各占几行", "147 占 12" in h, h)
        ok("最后一次标了「骨架按的就是这一次」", "骨架按的就是这一次" in h, h)
        eq("只标最后一次，不是每次都标", h.count("骨架按的就是这一次"), 1)
        ok("写清了为什么两档要差 8 像素",
           "差 8 像素" in h or "8 像素" in h, h)
        ok("没有账时不挂那颗点子（点了也没东西看）", "这是怎么量出来的" not in str(got.get("t2")),
           got.get("t2"))
        eq("没有账时展开层是空的", str(got.get("h2") or ""), "")
else:
    print("  跳过：这台的 node 不在 PATH 上")


# ── 3. 列表告警：支路名可点 + 写明这一期是冷还是定时 ─────────────
print("[3] 列表耗时告警：支路名能点过去，行首写明这一期是怎么量的")
if _js.node_exe():
    parts = [LS_STUB, _js.func_of(JS, "ltLaneLink"), _js.func_of(JS, "ltSrcTxt")]
    got, err = _js.run_node(parts, """
      out = { link: ltLaneLink('reverse'), boot: ltSrcTxt('boot'),
              timer: ltSrcTxt('timer'), none: ltSrcTxt('') };
    """)
    ok("支路名拼得出来", bool(got), err)
    if got:
        ok("支路名带跳转标记（点了能切过去）",
           "data-lane-jump" in str(got.get("link")) and "reverse" in str(got.get("link")),
           got.get("link"))
        eq("启动量的写「启动时量的」", got.get("boot"), "（这一期是启动时量的）")
        eq("定时量的写「定时量的」", got.get("timer"), "（这一期是定时量的）")
        eq("不知道就不写", got.get("none"), "")
else:
    print("  跳过：这台的 node 不在 PATH 上")


# ── 4. 旁白账摊开与单条撤 ─────────────────────────────────────
print("[4] 旁白失败账：摊开全部条目、能单条撤")
if _js.node_exe():
    parts = [LS_STUB,
             _js.const_of(JS, "VOXFAIL_KEY"),
             _js.const_of(JS, "VOXFAIL_KEEP"),
             _js.func_of(JS, "voxFailLoad"),
             _js.func_of(JS, "voxFailSave"),
             _js.func_of(JS, "voxFailDropOne"),
             _js.func_of(JS, "voxFailList"),
             "var S = {};",
             "function cvVoiceFailNote() { return { bad: '语音引擎没通', verdict: '断在 tls 段', advice: '等一会儿', at: '12-29 15:37' }; }",
             _js.func_of(JS, "cvVoiceFailRow")]
    got, err = _js.run_node(parts, """
      LS['lanes.codev.voxfail'] = JSON.stringify({
        'a1b2c3d4': { at: '12-29 09:00', bad: '语音引擎没通' },
        'a1b2c3d4e5f6a7b8': { at: '12-29 15:37', bad: '语音引擎没通', verdict: '断在 tls 段' },
        'zz99': { at: '12-28 20:00', bad: '同名文件占着' }
      });
      S = {};
      var list = voxFailList();
      var row = cvVoiceFailRow({ job: { id: 'a1b2c3d4e5f6a7b8' } });
      var dropped = voxFailDropOne('zz99');
      var after = voxFailList();
      var gone = voxFailDropOne('zz99');
      out = { list: list, row: row, dropped: dropped, after: after, gone: gone,
              kept: JSON.parse(LS['lanes.codev.voxfail']) };
    """)
    ok("账读得回来", bool(got), err)
    if got:
        lst = got.get("list") or []
        eq("按时刻倒序（最近那条在前）", [x.get("key") for x in lst][0], "a1b2c3d4e5f6a7b8")
        eq("三条都在（不是只露最近一条）", len(lst), 3)
        row = str(got.get("row") or "")
        ok("详情那行挂出「账里还有 3 条」", "账里还有 3 条" in row, row)
        ok("那颗入口指向摊开那层", "cvVoiceFailMore" in row, row)
        ok("撤掉一条后账里少一条", got.get("dropped") is True and len(got.get("after") or []) == 2,
           (got.get("dropped"), len(got.get("after") or [])))
        eq("再撤同一条返回 false（不假装成功）", got.get("gone"), False)
        ok("撤掉真的落了盘", "zz99" not in (got.get("kept") or {}), got.get("kept"))
        ok("没被撤的两条还在盘上", "a1b2c3d4" in (got.get("kept") or {}), got.get("kept"))
else:
    print("  跳过：这台的 node 不在 PATH 上")


# ── 5. 成本账样本不足 ───────────────────────────────────────
print("[5] 成本账：这一档的条数太少时明说别当准数")
if _js.node_exe():
    parts = [LS_STUB, _js.func_of(JS, "cvCostSampleWarn")]
    got, err = _js.run_node(parts, """
      out = { one: cvCostSampleWarn(1), two: cvCostSampleWarn(2),
              three: cvCostSampleWarn(3), zero: cvCostSampleWarn(0),
              neg: cvCostSampleWarn(-1) };
    """)
    ok("算得出来", bool(got), err)
    if got:
        ok("1 条时说明只有 1 条", "只有 1 条垫着" in str(got.get("one")), got.get("one"))
        ok("2 条时也说明", "只有 2 条垫着" in str(got.get("two")), got.get("two"))
        eq("够 3 条就不再唠叨", got.get("three"), "")
        eq("0 条不写（那不是不准，是还没拍）", got.get("zero"), "")
        eq("负数也不写", got.get("neg"), "")
        ok("提示用的是警示色，不是跟正文一个颜色",
           "var(--warn)" in str(got.get("one")), got.get("one"))
else:
    print("  跳过：这台的 node 不在 PATH 上")


# ── 6. 搜索框三种前缀 ───────────────────────────────────────
print("[6] 搜索框：原因 / 目录 / 标题 三种前缀只搜那一栏")
if _js.node_exe():
    parts = [LS_STUB,
             _js.func_of(JS, "qTerms"),
             _js.const_of(JS, "Q_PREFIXES") if _js.const_of(JS, "Q_PREFIXES") else "var Q_PREFIXES = {};",
             _js.func_of(JS, "qPrefixTerm"),
             _js.func_of(JS, "qPrefixHay"),
             "function stOfWord(t) { return ''; }",
             "function jobHay(j) { return [j.id, j.title, j.script_head, j.error, j.note,"
             " j.tail, j.output_rel, j.output].filter(function (v) { return v != null && v !== ''; })"
             ".join(' ').toLowerCase(); }",
             _js.func_of(JS, "jobMatchQ")]
    got, err = _js.run_node(parts, """
      var hitTitle = { id: 'aa11', title: '语音校准怎么调', status: 'done', error: '' };
      var hitWhy = { id: 'bb22', title: '第九层', status: 'error', error: '语音引擎不可用：音色不对' };
      var hitDir = { id: 'cc33', title: '别的', status: 'done', output_rel: 'output/p89/ui_9x16' };
      out = {
        t1: qPrefixTerm('原因:语音'), t2: qPrefixTerm('目录:p89'), t3: qPrefixTerm('标题:第九层'),
        t4: qPrefixTerm('原因：语音'), t5: qPrefixTerm('随便:语音'), t6: qPrefixTerm('名字'),
        m1: jobMatchQ(hitWhy, '原因:语音'), m2: jobMatchQ(hitTitle, '原因:语音'),
        m3: jobMatchQ(hitDir, '目录:p89'), m4: jobMatchQ(hitTitle, '目录:p89'),
        m5: jobMatchQ(hitTitle, '标题:语音'), m6: jobMatchQ(hitWhy, '标题:语音'),
        m7: jobMatchQ(hitWhy, '原因:'),
        bare: jobMatchQ(hitTitle, '语音')
      };
    """)
    ok("前缀解析得出来", bool(got), err)
    if got:
        eq("半角冒号认", (got.get("t1") or {}).get("k"), "why")
        eq("全角冒号也认（中文输入法打出来是这个）", (got.get("t4") or {}).get("k"), "why")
        eq("目录前缀", (got.get("t2") or {}).get("k"), "dir")
        eq("标题前缀", (got.get("t3") or {}).get("k"), "title")
        eq("不认识的词前缀不当前缀", got.get("t5"), None)
        eq("没有冒号的普通词不当前缀", got.get("t6"), None)
        eq("原因:语音 命中「因为语音挂掉」的那条", got.get("m1"), True)
        eq("原因:语音 不命中只有标题带语音的那条", got.get("m2"), False)
        eq("目录:p89 命中输出目录里带 p89 的", got.get("m3"), True)
        eq("目录:p89 不命中标题里带 p89 的", got.get("m4"), False)
        eq("标题:语音 命中标题带语音的", got.get("m5"), True)
        eq("标题:语音 不命中只有原因带语音的", got.get("m6"), False)
        eq("光敲前缀不筛（等于没写）", got.get("m7"), True)
        eq("不带前缀仍是整条串搜（老用法不变）", got.get("bare"), True)
else:
    print("  跳过：这台的 node 不在 PATH 上")


# ── 7. 骨架账的 brief 由后端算，口径与 mode/second 同源 ─────────────
print("[7] 后端：骨架账多回一份最近几次的摘要")
if HL is not None:
    seed = {"v": 1, "lanes": {"codev": {"at": "2026-12-29 15:37:24", "samples": [
        {"at": "2026-12-29 14:28:36", "heights": [147, 118, 147, 118, 148]},
        {"at": "2026-12-29 15:37:10", "heights": [147, 147, 147, 118, 118, 113]},
        {"at": "2026-12-29 15:37:24", "heights": [147, 147, 147, 118]},
    ]}}}
    p = TMP / "roweight.json"
    p.write_text(json.dumps(seed, ensure_ascii=False), encoding="utf-8")
    d = HL.roweight_doc(lane="codev", path=str(p))
    brief = d.get("brief") or []
    eq("三次采样都在 brief 里", len(brief), 3)
    eq("brief 只写摘要，不带原始行高（一次二三十个数没人读）",
       any("heights" in b and isinstance(b.get("heights"), list) for b in brief), False)
    if brief:
        last = brief[-1]
        eq("最后一次那笔的两档（147 出现三次，是众数）", (last.get("mode"), last.get("n_mode")), (147, 3))
        eq("次档与 mode 差 ≥8 像素才认", last.get("second"), 118)
        eq("总行数按这一次的采样算", last.get("rows"), 4)
        eq("时刻原样带上（截到分由页面做）", last.get("at"), "2026-12-29 15:37:24")
    # 两个高度出现次数一样时取小的那个（口径写在函数注释里，这里钉一次）
    tie = {"v": 1, "lanes": {"codev": {"at": "", "samples": [
        {"at": "t1", "heights": [147, 147, 118, 118]}]}}}
    p3 = TMP / "roweight3.json"
    p3.write_text(json.dumps(tie), encoding="utf-8")
    b3 = (HL.roweight_doc(lane="codev", path=str(p3)).get("brief") or [{}])[-1]
    eq("两档打平时取小的那一个（同一口径，不随采样顺序变）", b3.get("mode"), 118)
    eq("空账时 brief 是空数组（不是缺键）",
       HL.roweight_doc(lane="codev", path=str(TMP / "nope.json")).get("brief"), [])
    eq("未知支路也是空数组",
       HL.roweight_doc(lane="zzz", path=str(p)).get("brief"), [])
    # 只留最近 6 次：多塞几次，看第一笔被挤掉
    many = {"v": 1, "lanes": {"codev": {"at": "", "samples": [
        {"at": "t%d" % i, "heights": [100 + (i % 3) * 20] * 3} for i in range(9)]}}}
    p2 = TMP / "roweight2.json"
    p2.write_text(json.dumps(many), encoding="utf-8")
    b2 = HL.roweight_doc(lane="codev", path=str(p2)).get("brief") or []
    eq("brief 最多只给最近 6 次", len(b2), 6)
    eq("留下的是最后那 6 次", (b2[0].get("at"), b2[-1].get("at")), ("t3", "t8"))
else:
    print("  跳过：handlers_lanes 导不进来")


# ── 8. 页面上的字 ───────────────────────────────────────────
print("[8] 页面：搜索框把三种前缀写进说明")
ok("占位提示里给了 原因: 的例子", "原因:" in HTML)
ok("占位提示里给了 目录: 的例子", "目录:" in HTML)
ok("占位提示里给了 标题: 的例子", "标题:" in HTML)
ok("# 开头只搜 id 这条老用法还在", "# 开头只搜 id" in HTML)
ok("title 里也说清了「按空格分词、全部命中才算」", "全部命中才算" in HTML)

print("")
print("P144 单测：%d 过 / %d 挂（临时目录 %s）" % (OK[0], OK[1], TMP))
if OK[1]:
    sys.exit(1)
