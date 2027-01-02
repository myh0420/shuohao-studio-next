# -*- coding: utf-8 -*-
"""P145 单测：单测替身的依赖边界 / 摊开层说清"六次之外还有" / 告警就地摊开 /
成本格说还差几片 / 第四种前缀 状态: 与四颗钉子 / 重对成功后那句会自己收。

跑法（在项目根）：
    set PYTHONNOUSERSITE=1
    set PYTHONPATH=<root>\\scripts;<root>\\webapp;<root>\\tests\\lanes
    python tests\\lanes\\selftest_p145_batch.py
"""
import importlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))
from _src import src_of  # noqa: E402  P192：lanes.js 已切成 12 片，读碎片拼接

import _js  # noqa: E402

OK = [0, 0]
JS = src_of("static/lanes.js")

LS_STUB = r"""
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


# ── 1. 单测替身的依赖边界 ─────────────────────────────────────────
print("[1] 替身边界：抽一个函数，要知道它还欠谁")
ok("抽得到模块级定义表", len(_js.module_defs(JS)) > 200, len(_js.module_defs(JS)))
# P192：这里原来断言「这一文件是 2 空格那档」（lanes.js 那时是 IIFE，模块级缩进 2）。
# 切成 12 片平铺到 script 顶层后模块级就是 0 缩进。断言改成「按它自己的层级认得出来」——
# 先算出真实值，再拿它去抽一个已知函数、验抽出来的是整函数，而不是把 0/2 写死。
_IND = _js.module_indent(JS)
ok("模块级缩进认得出来（P192 平铺后是 0 空格那档）", _IND == 0, _IND)
ok("认出来的缩进能抽出整函数（不是抽空串）",
   bool(_js.func_of(JS, "paintWarnHist")), _js.func_of(JS, "paintWarnHist")[:40])
ok("函数体内的局部 const 不算模块级定义",
   "lastUrl" not in _js.module_defs(JS) and "rows" not in _js.module_defs(JS))

_D = _js.deps_of(JS, "jobMatchQ")
ok("jobMatchQ 的依赖里有四个前缀函数/常量",
   {"Q_PREFIXES", "qPrefixTerm", "qPrefixHay"} <= _D, sorted(_D))
ok("依赖是递归的（Q_ST_LOOKUP 是 Q_ST_WORDS 算出来的，两个都要在）",
   {"Q_ST_WORDS", "Q_ST_LOOKUP", "stOfWord"} <= _D, sorted(_D))
ok("不会无限递归（互相调用的一对也能收敛）", isinstance(_D, set) and len(_D) < 40, len(_D))

_GAP = _js.missing_deps(JS, ["jobMatchQ"])
ok("只抽 jobMatchQ 时，静态能报出漏了哪些", 
   {"qPrefixTerm", "qPrefixHay", "Q_PREFIXES"} <= set(_GAP["need"]), _GAP["need"])
ok("DOM/状态那几个桩掉的名字不算漏（$ / S / store）",
   not ({"$", "S", "store"} & set(_GAP["need"])), _GAP["need"])
_GAP2 = _js.missing_deps(JS, ["jobMatchQ"], ignore=set())
ok("把 ignore 清空后它们会回来（说明 ignore 是显式的那一层）",
   "$" in set(_GAP2["need"]), _GAP2["need"])
ok("这套替身不欠源码之外的东西", not _GAP["ghost"], _GAP["ghost"])

_PULL = _js.pull(JS, ["jobMatchQ"])
_PULL_TXT = "\n".join(_PULL)
ok("pull 把依赖一起带出来了", len(_PULL) >= 8, len(_PULL))
ok("带出来的块里真有前缀三件", 
   all(x in _PULL_TXT for x in ("const Q_PREFIXES", "function qPrefixTerm", "function qPrefixHay")))
ok("const 排在 function 前面（const 不提升）",
   _PULL and _PULL[0].lstrip().startswith("const"))

if _js.node_exe():
    # 这一条是这套工具的"自己验自己"：用 pull 一把抽出 jobMatchQ 全套，
    # 不给别的桩，能跑通就说明依赖真的齐了——P144 那次 44 条红正是缺这一步。
    parts = [LS_STUB] + _js.pull(JS, ["jobMatchQ"])
    got, err = _js.run_node(parts, """
      var rows = [
        {id: 'a1', title: '第九层', status: 'failed', error: '语音引擎没通'},
        {id: 'b2', title: 'P90 迁移', status: 'done', output_rel: 'output/x/p90'},
        {id: 'c3', title: '这条标题里写着失败', status: 'done'}
      ];
      out = {
        why: rows.filter(function (r) { return jobMatchQ(r, '原因:语音'); }).map(function (r) { return r.id; }),
        stz: rows.filter(function (r) { return jobMatchQ(r, '状态:失败'); }).map(function (r) { return r.id; }),
        all: rows.filter(function (r) { return jobMatchQ(r, ''); }).length
      };
    """)
    ok("pull 出来的那套依赖在 node 里跑得通（不报 ReferenceError）", bool(got), err)
    if got:
        eq("原因:语音 只命中原因里有的那条", got.get("why"), ["a1"])
        eq("状态:失败 只命中真的 failed 那条", got.get("stz"), ["a1"])
        eq("空查询仍是全部", got.get("all"), 3)


# ── 2. 摊开层末尾说清"六次之外还有" ───────────────────────────────
print("[2] 骨架那句摊开后：再往前几次没列，得说出来")
if _js.node_exe():
    parts = [LS_STUB, _js.func_of(JS, "roweightRestTxt"), "var S = {};"]
    got, err = _js.run_node(parts, """
      S = { roweight: { samples: 9, first_at: '2026-12-28 09:12:41' } };
      var nine = roweightRestTxt(6);
      S = { roweight: { samples: 6, first_at: '2026-12-28 09:12:41' } };
      var equal = roweightRestTxt(6);
      S = { roweight: { samples: 2, first_at: '' } };
      var few = roweightRestTxt(6);
      S = { roweight: { samples: 9, first_at: '' } };
      var nofirst = roweightRestTxt(6);
      S = { roweight: { samples: 6, all_n: 9, first_at: '2026-12-28 09:12:41' } };
      var alln = roweightRestTxt(6);
      S = {};
      var none = roweightRestTxt(6);
      out = { nine: nine, equal: equal, few: few, nofirst: nofirst, none: none,
              alln: alln };
    """)
    ok("算得出来", bool(got), err)
    if got:
        nine = str(got.get("nine") or "")
        ok("写了总量与没列的条数", "一共量过 9 次" in nine and "再往前 3 次没列" in nine, nine)
        ok("写了最早一次的时刻", "最早一次是 12-28 09:12" in nine, nine)
        ok("账里只留 6 条、累计 9 次时照样说得出「再往前 3 次没列」"
           "（只听 samples 就永远说不出这句）",
           "一共量过 9 次" in str(got.get("alln") or "")
           and "再往前 3 次没列" in str(got.get("alln") or ""), got.get("alln"))
        eq("六次正好等于总量时不出这句（没有可省的）", got.get("equal"), "")
        eq("采样比展示的还少也不硬凑", got.get("few"), "")
        ok("没有最早时刻就只报条数，不编一个时间",
           "一共量过 9 次" in str(got.get("nofirst") or "")
           and "最早一次" not in str(got.get("nofirst") or ""), got.get("nofirst"))
        eq("一路没量过就整句不出现", got.get("none"), "")


# ── 3. 告警就地摊开：这 N 期都多少，并标出"这一期" ─────────────────
print("[3] 列表告警：就地摊开这 N 期，把这一期标出来")
if _js.node_exe():
    HIST = [
        {"at": "2026-12-29 09:00:00", "jobs": 62, "src": "boot",
         "rows": [{"lane": "codev", "cold_ms": 305}, {"lane": "reverse", "cold_ms": 292}]},
        {"at": "2026-12-29 15:37:00", "jobs": 65, "src": "timer",
         "rows": [{"lane": "codev", "cold_ms": 340}, {"lane": "reverse", "cold_ms": 780}]},
        {"at": "2026-12-29 16:04:00", "jobs": 65, "src": "boot",
         "rows": [{"lane": "codev", "cold_ms": 318}, {"lane": "reverse", "cold_ms": 2268}]},
    ]
    parts = [LS_STUB,
             _js.const_of(JS, "LT_LANES"),
             _js.func_of(JS, "ltHasKey"),
             _js.func_of(JS, "ltGapHeadTxt"),
             _js.func_of(JS, "ltFoldHtml")]
    got, err = _js.run_node(parts, (
        "var hist = %s;\n"
        "var marked = ltFoldHtml(hist, '2026-12-29 16:04:00');\n"
        "var plain = ltFoldHtml(hist);\n"
        "out = { m: marked, p: plain };" % json.dumps(HIST)))
    ok("画得出来", bool(got), err)
    if got:
        m = str(got.get("m") or "")
        p = str(got.get("p") or "")
        eq("只标一行「这一期」", m.count("← 这一期"), 1)
        ok("标在 16:04 那一行（就是告警说的那期）",
           "16:04:00" in m and m.find("16:04:00") < m.find("← 这一期"), m[:200])
        ok("那一行还有底色（不然十九行里还是找不到）", "background:rgba(224,168,74" in m, m[:200])
        ok("不传这一期就不标（列表顶上那块折叠表照旧）", "← 这一期" not in p)
        ok("两档颜色分得开（>1s 红、>300ms 黄）",
           "var(--bad)" in m and ("var(--gold)" in m or "var(--fg2)" in m), m[:300])
        ok("「怎么来的」那一列还在（启动 / 定时）", "启动" in m and "定时" in m)

ok("告警条里挂上了就地摊开那颗", "data-ltinline" in JS)
ok("摊开的那张表套在 <details open> 里（summary 单摆不出折叠）",
   "<details open" in JS and "ltFoldHtml(x.history, at)" in JS)


# ── 4. 成本格：还差几片、大约还要多久 ─────────────────────────────
print("[4] 成本格「别当准数」后面：还差几片、大约还要多久")
if _js.node_exe():
    parts = [LS_STUB, _js.const_of(JS, "CV_COST_ENOUGH"), _js.func_of(JS, "cvCostGap"),
             # P146 起 cvCostGap 末尾会接一句"这一档最近一次是什么时候跑的"，
             # 手里这个函数也要一起抽进来——手写清单漏新依赖，正是这一批报告里写过的那种坑。
             _js.func_of(JS, "cvCostAgoTxt"),
             # P147 起那句换成了可点版本（点开摊这一档最近三条），链上又多了两个函数
             _js.func_of(JS, "cvCostAgoHtml"),
             _js.func_of(JS, "cvAgoRows"),
             "var S = {};", "function cvCostKey() { return 'k'; }"]
    got, err = _js.run_node(parts, """
      S = { codevCost: { buckets: { 'k': [{sec: 41}, {sec: 55}] } } };
      var one = cvCostGap(2, 'k');
      var zero = cvCostGap(0, 'k');
      var three = cvCostGap(3, 'k');
      var ten = cvCostGap(10, 'k');
      S = { codevCost: { buckets: { 'k': [] } } };
      var nosec = cvCostGap(1, 'k');
      S = { codevCost: {} };
      var nobucket = cvCostGap(2, 'k');
      out = { one: one, zero: zero, three: three, ten: ten, nosec: nosec, nob: nobucket };
    """)
    ok("算得出来", bool(got), err)
    if got:
        one = str(got.get("one") or "")
        ok("差 1 片说得出来", "还差 1 片" in one, one)
        ok("按这一档片长中位数估了时间（41 / 55 取 55 那一档算作中位）",
           "大约还要" in one and ("秒" in one or "分钟" in one), one)
        eq("已经够三条就不吭声", got.get("three"), "")
        eq("十条更不吭声", got.get("ten"), "")
        eq("一条都没有时不在这句里说（那是另一句的事）", got.get("zero"), "")
        ns = str(got.get("nosec") or "")
        ok("这一档还没记过片长：只说差几片，不猜时间",
           "还差 2 片" in ns and "大约" not in ns, ns)
        ok("账里没有这一桶也只是不估时间，不炸", "还差 1 片" in str(got.get("nob") or ""),
           got.get("nob"))


# ── 5. 第四种前缀 状态: 与四颗钉子 ────────────────────────────────
print("[5] 状态:前缀（等值）与输入框边上那四颗钉子")
P5 = ["jobMatchQ"]                                    # 依赖由 pull 自己带
if _js.node_exe():
    parts = [LS_STUB] + _js.pull(JS, P5)
    got, err = _js.run_node(parts, """
      var rows = [
        {id: 'f1', title: '这条标题里写着失败', status: 'done', error: ''},
        {id: 'f2', title: '普通一条', status: 'failed', error: 'C6 合成: 成片不完整'},
        {id: 'f3', title: '正在跑', status: 'running'},
        {id: 'f4', title: 'P58 那条', status: 'queued'}
      ];
      var pick = function (q) {
        return rows.filter(function (r) { return jobMatchQ(r, q); })
                   .map(function (r) { return r.id; });
      };
      out = {
        st_cn: pick('状态:失败'),
        st_en: pick('状态:failed'),
        st_bs: pick('状态：失败'),
        st_only: pick('状态:'),
        bare: pick('失败'),
        st_done: pick('状态:完成'),
        id_hash: pick('#f2'),
        why: pick('原因:C6')
      };
    """)
    ok("跑得通", bool(got), err)
    if got:
        eq("状态:失败 只认真 failed 那条（标题里写着失败但状态 done 的不算）",
           got.get("st_cn"), ["f2"])
        eq("状态:failed 与中文同义", got.get("st_en"), ["f2"])
        eq("全角冒号也认", got.get("st_bs"), ["f2"])
        eq("光一个前缀等于没写", got.get("st_only"), ["f1", "f2", "f3", "f4"])
        eq("不带前缀的「失败」仍是状态词语义（只认 status=failed 那条）",
           got.get("bare"), ["f2"])
        eq("状态:完成 = done", got.get("st_done"), ["f1"])
        eq("#f2 仍只按 id 找", got.get("id_hash"), ["f2"])
        eq("原因:C6 仍按原因找", got.get("why"), ["f2"])

ok("前缀表里有第四种", "'状态': 'st'" in JS)
ok("四颗钉子的文案与前缀同源（各写一份早晚会漏一处）",
   "Q_PREFIX_HINTS" in JS and "data-qpre" in JS)
ok("钉子是按 Q_PREFIX_HINTS 生成的，不是写死在 HTML 里",
   "Q_PREFIX_HINTS.map" in JS and "jobQPre" in (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8"))
ok("qPrefixPick 插在光标处并把光标停在冒号后面",
   # P146 把光标变量从 at 改叫 caret（同一件事：插完/撤完都把光标放回插入点）。
   # 断言跟着改写的名字走，不迁就旧名——旧名留着会让人以为还是"只插不撤"那版。
   "setSelectionRange(caret, caret)" in JS)
ok("插完只发一次输入事件，不另造一条写账的路",
   "dispatchEvent(new Event('input'" in JS and "qPrefixPick(b.getAttribute('data-qpre'))" in JS)
ok("qPrefixPick 已导出（不然点了没反应，截图上还看不出来）",
   "qPrefixPick," in JS[JS.find("window.LanesUI = {"):])


# ── 6. 重对成功之后那句会自己收 ───────────────────────────────────
print("[6] 点过「点这里重对一次」之后：给一句会自己走开的回话")
if _js.node_exe():
    parts = [LS_STUB,
             _js.func_of(JS, "jobNote"),
             _js.func_of(JS, "jobNoteAuto"),
             "var jobNoteAutoT = null;",
             "function $(id) { return id === 'jobNote' ? NOTE : null; }",
             "var NOTE = { hidden: true, className: 'hint', textContent: '', dataset: {}, "
             "appendChild: function () {}, set className(v) { this._c = v; }, "
             "get className() { return this._c || 'hint'; } };",
             # P146 起 jobNoteAuto 会给回话挂一只手（"还想再看一遍"），jobNote 造那只手要用
             # document.createElement。桩里给个最小 document 就够：不必真挂到 DOM 上，
             # 这一节要验的是文字、颜色档与自动收起标记。
             "var document = { createElement: function () { "
             "return { textContent: '', href: '', className: '', onclick: null }; } };",
             "function cvWideBar() {}",
             "var cvWideCost = {};",
             "function cvWideKey() { return '6h'; }",
             "function cvWideSec() { return 21600; }",
             "function cvAnonDoc() { return { rows: [{ bucket: 'a|on|full', at: 'x', job: 'j' }] }; }",
             "var cvWideAgainBusy = false;",
             "var lastUrl = '';",
             "async function jget(u) { lastUrl = u; return { scanned: 190, ms: 5 }; }",
             "async " + _js.func_of(JS, "cvWideAgain")]
    got, err = _js.run_node(parts, """
      await cvWideAgain();
      var after = NOTE.textContent;
      var autoMark = NOTE.dataset.auto;
      out = { note: after, auto: autoMark, cls: NOTE.className };
    """, async_wrap=True)
    ok("跑得通", bool(got), err)
    if got:
        n = str(got.get("note") or "")
        ok("回了话说重对成功", "已重对" in n, n)
        ok("回话里带这次扫了多少目录、多少毫秒", "190" in n and "5ms" in n, n)
        ok("标上了自动收起（三秒后走开，不占着那一行）", got.get("auto") == "1", got.get("auto"))
        ok("回话是绿色的那一档（成功色，不是报错色）", "ok" in str(got.get("cls") or ""),
           got.get("cls"))
ok("jobNoteAuto 里真的是 3000ms 起的定时", "Math.max(500, Number(ms) || 3000)" in JS)
ok("jobNoteAuto 已导出", "jobNoteAuto," in JS[JS.find("window.LanesUI = {"):])
ok("重对失败那条路仍旧走报错（成功与失败不能同一句）",
   "重对不成" in JS)


# ── 7. 后端：摊开层的"一共量过几次 / 最早一次" ─────────────────────
print("[7] 后端把一共量过几次与最早一次一起回给页面")
if HL is not None:
    SAMP = [{"at": "2026-12-28 09:12:41", "heights": [147, 118]},
            {"at": "2026-12-29 14:28:36", "heights": [147, 147, 118]},
            {"at": "2026-12-29 16:09:12", "heights": [147, 118, 147]}]
    tmp = Path(HERE) / "_p145_roweight.json"
    tmp.write_text(json.dumps({"v": 1, "lanes": {"codev": {
        "at": "2026-12-29 16:09:12", "samples": SAMP}}}), encoding="utf-8")
    try:
        d = HL.roweight_doc("codev", path=tmp)
        eq("samples 是全部次数", d.get("samples"), 3)
        eq("first_at 是最早那次的时刻", d.get("first_at"), "2026-12-28 09:12:41")
        ok("brief 仍只给最近几条（不多给，页面上铺不下）", len(d.get("brief") or []) == 3)
        ok("空账里也有 first_at 这个键（前端不用判 undefined）",
           "first_at" in HL.roweight_doc("codev", path=Path(HERE) / "_p145_none.json"))
        tmp.write_text(json.dumps({"v": 1, "lanes": {"codev": {
            "at": "2026-12-29 16:09:12", "samples": []}}}), encoding="utf-8")
        d2 = HL.roweight_doc("codev", path=tmp)
        eq("一次都没量过时 first_at 是空串", d2.get("first_at"), "")
        # P145 补：写盘这头得有一个"只增不减"的累计数，否则 samples 被裁到 6 条后
        # 页面就永远说不出"再往前几次没列"——那不是显示问题，是账里真没存。
        tmp2 = Path(HERE) / "_p145_rec.json"
        try:
            tmp2.unlink()
        except OSError:
            pass
        try:
            for _ in range(3):
                HL.roweight_record("codev", [147, 118, 143], path=tmp2)
            ds = HL.roweight_doc("codev", path=tmp2)
            eq("量三次：累计 3 次", ds.get("all_n"), 3)
            eq("量三次：明细也 3 条", ds.get("samples"), 3)
            first = ds.get("first_at")
            HL.roweight_record("codev", [147, 118], path=tmp2, keep=1)
            dk = HL.roweight_doc("codev", path=tmp2)
            eq("裁到只剩 1 条明细后，累计仍是 4 次", dk.get("all_n"), 4)
            eq("裁到只剩 1 条明细", dk.get("samples"), 1)
            eq("最早一次不受裁剪影响", dk.get("first_at"), first)
            ok("裁过之后累计与明细差 3（页面据此说「再往前 3 次没列」）",
               int(dk.get("all_n") or 0) - int(dk.get("samples") or 0) == 3)
        finally:
            try:
                tmp2.unlink()
            except OSError:
                pass
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
else:
    print("  跳过：handlers_lanes 没导进来")


print("\nP145 单测：%d 过 / %d 挂（共 %d）" % (OK[0], OK[1], OK[0] + OK[1]))
sys.exit(1 if OK[1] else 0)
