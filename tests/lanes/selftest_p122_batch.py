# -*- coding: utf-8 -*-
"""P122 单测：各支路任务列表的查找与删除（单删 + 勾选批删，六条支路共用一套）。

跑法（项目根目录为 cwd，需要 node；不联网、不动真任务库）：
    python tests/lanes/selftest_p122_batch.py

三条原则同前几批：
  * 纯函数抽进 node 真跑（搜索规则的边界全在纯函数里，读源码猜不出行为）；
  * 页面结构只做"宽松正则 + 顺序"断言（按源码原样字符串比对会因为以后加一个属性就红）；
  * 删除接口走真 handler，但把 cascade 打成桩 —— 真删会往任务库里写，
    单测不许碰真数据。
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from _src import src_of  # noqa: E402  P192：lanes.js 已切成 12 片，读碎片拼接
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _js  # noqa: E402
import handlers_jobs as HJ  # noqa: E402

JS = src_of("static/lanes.js")
HTML = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")

OK = [0, 0]


def ok(name, cond, detail=""):
    if cond:
        OK[0] += 1
        print("  ok    %s" % name)
    else:
        OK[1] += 1
        print("  FAIL  %s  %s" % (name, str(detail)[:300]))


def eq(name, got, want):
    ok(name, got == want, "got=%r want=%r" % (got, want))


def block(name, text):
    """抽一段源码。抽不到要显式红，不能静默跳过（跳过等于没验）。"""
    got = _js.func_of(JS, name) if text == "func" else _js.const_of(JS, name)
    ok("抽得到 %s" % name, bool(got))
    return got


# ── 1. 查找规则（node 真跑）───────────────────────────────────────
print("\n── 1. 查找规则：id / 标题 / 状态词 / 多词 AND ──")

PARTS = [
    # P144 起 jobMatchQ 多认「原因:/目录:/标题:」三种前缀，替身要跟着补齐
    block("Q_PREFIXES", "const"),
    block("qPrefixTerm", "func"),
    block("qPrefixHay", "func"),
    block("Q_ST_WORDS", "const"),
    block("Q_ST_LOOKUP", "const"),
    block("stOfWord", "func"),
    block("outLabel", "func"),
    block("jobHay", "func"),
    block("qTerms", "func"),
    block("jobMatchQ", "func"),
    block("filterJobs", "func"),
    block("cvKindOfJob", "func"),
    block("pickSummary", "func"),
    block("delLine", "func"),
]

# P145：这一批的替身名单要静态核一遍"还漏了谁"。理由很实在——P144 那批改共用
# 查找函数时，替身里没有新加的两个前缀函数，一跑就是 44 条红，而报错只说
# "qPrefixTerm is not defined"，看不出"这一套替身一共少了几样、补哪几样就够"。
# 现在这条断言先把名单算一遍：只要源码里定义了、名单里没给，这里先红，
# 并且把人该补的名字直接写出来。DOM/状态那几个是这套测法自己桩的，不算漏。
Q_NAMES = ["Q_PREFIXES", "qPrefixTerm", "qPrefixHay", "Q_ST_WORDS", "Q_ST_LOOKUP",
           "stOfWord", "outLabel", "jobHay", "qTerms", "jobMatchQ", "filterJobs",
           "cvKindOfJob", "pickSummary", "delLine"]
_GAP = _js.missing_deps(JS, Q_NAMES, ignore=_js.HARNESS_STUBS)
ok("替身名单没有静态缺口（源码里有、这里没抽的都算漏）", not _GAP["need"],
   "漏了：%s" % _GAP["need"])
ok("这套替身不欠外部依赖（欠了只能打桩，抽源码抽不出来）", not _GAP["ghost"],
   "缺外部：%s" % _GAP["ghost"])

BODY = r"""
const rows = [
  {id: 'aaa111', title: 'P102 迁移', status: 'done', script_head: '这一片讲抽点'},
  {id: 'bbb222', title: '等名额', status: 'queued', queue_note: '队列第 2 位'},
  {id: 'ccc333', title: '故意弄坏的一条', status: 'failed', error: 'EditError: 表没通过'},
  {id: 'ddd444', title: '正在跑的', status: 'running', output_rel: 'output/x/ddd444'},
  {id: 'eee555', title: '排队这件事讲完了', status: 'done'},
];
const ids = (arr) => arr.map((j) => j.id);
const out = {};
out.all = ids(filterJobs(rows, ''));
out.all_blank = ids(filterJobs(rows, '   '));
out.copy = (function () {
  const a = filterJobs(rows, '');
  a.push({id: 'zzz'});
  return rows.length;
})();
out.by_id_part = ids(filterJobs(rows, 'ccc'));
out.by_hash = ids(filterJobs(rows, '#ccc'));
out.hash_only_id = ids(filterJobs(rows, '#P102'));
out.hash_empty = ids(filterJobs(rows, '#'));
out.title_ci = ids(filterJobs(rows, 'p102'));
out.and_hit = ids(filterJobs(rows, 'aaa 迁移'));
out.and_miss = ids(filterJobs(rows, 'ccc 抽点'));
out.st_run = ids(filterJobs(rows, '跑'));
out.st_run2 = ids(filterJobs(rows, '在跑'));
out.st_queue = ids(filterJobs(rows, '排队'));
out.st_done = ids(filterJobs(rows, '完成'));
out.st_done2 = ids(filterJobs(rows, '好了'));
out.st_fail = ids(filterJobs(rows, '失败'));
out.st_cancel = ids(filterJobs(rows, '停了'));
out.en_run = ids(filterJobs(rows, 'running'));
out.hay_err = jobHay(rows[2]).indexOf('editerror') >= 0;
out.hay_null = jobHay(null);
out.hay_sep = jobHay(rows[0]).indexOf('\u0001') >= 0;
out.hay_out = jobHay({id: 'x', output: 'output\\_tests\\p58\\cut1'}).indexOf('p58') >= 0;
out.lbl = outLabel('output\\_tests\\p58\\cut1');
out.lbl_fwd = outLabel('output/_tests/p96/gate3_9x16');
out.lbl_short = outLabel('cut1');
out.lbl_none = outLabel('');
out.lbl_null = outLabel(null);
out.lbl_tail = outLabel('output\\_tests\\p58\\cut1\\');
out.match_blank = jobMatchQ(rows[0], '');
out.terms = qTerms('  a  b ');
out.ps = pickSummary(rows, new Set(['aaa111', 'ddd444', 'zzz999']));
out.ps_arr = pickSummary(rows, ['bbb222']);
out.ps_empty = pickSummary(rows, new Set());
out.ps_null = pickSummary(null, new Set(['a']));
out.dl_empty = delLine({});
out.dl_null = delLine(null);
out.dl_mix = delLine({deleted: 3, cascade: 2, cancelled: 1});
out.dl_clear = delLine({deleted: 0, skipped_running: 4});
out.dl_one = delLine({deleted: 1});
"""
res, err = _js.run_node(PARTS, BODY)
ok("纯函数在 node 里跑得通", res is not None, err)
if res is None:
    res = {}

eq("空串返回全部（保序）", res.get("all"), ["aaa111", "bbb222", "ccc333", "ddd444", "eee555"])
eq("只有空格也算空查询", len(res.get("all_blank") or []), 5)
eq("返回的是新数组，不污染 S.jobs", res.get("copy"), 5)
eq("按 id 片段找", res.get("by_id_part"), ["ccc333"])
eq("# 前缀按 id 找", res.get("by_hash"), ["ccc333"])
eq("# 只认 id，不认标题里的 P102", res.get("hash_only_id"), [])
eq("光一个 # 等于没写", len(res.get("hash_empty") or []), 5)
eq("标题不区分大小写", res.get("title_ci"), ["aaa111"])
eq("多词是 AND（都命中）", res.get("and_hit"), ["aaa111"])
eq("多词是 AND（一个不中就空）", res.get("and_miss"), [])
eq("「跑」= running", res.get("st_run"), ["ddd444"])
eq("「在跑」也 = running", res.get("st_run2"), ["ddd444"])
# 这一条是本批最要紧的边界：标题里写着「排队」但状态是 done，不能被当成排队任务
eq("「排队」只认状态是 queued 的那条", res.get("st_queue"), ["bbb222"])
eq("「完成」= done", res.get("st_done"), ["aaa111", "eee555"])
eq("「好了」也 = done", res.get("st_done2"), ["aaa111", "eee555"])
eq("「失败」= failed", res.get("st_fail"), ["ccc333"])
eq("「停了」= cancelled", res.get("st_cancel"), [])
eq("英文状态名照样认", res.get("en_run"), ["ddd444"])
ok("hay 里有错误原文", res.get("hay_err") is True)
eq("hay 对 null 给空串", res.get("hay_null"), "")
ok("hay 用 \\u0001 分词，防拼出假命中", res.get("hay_sep") is True)
ok("hay 收了产出目录，能按 p58 找人", res.get("hay_out") is True)
# 行标题兜底：轻剪辑/代码视频没有口播稿，靠产出目录认人
eq("产出目录名砍掉 output/_tests", res.get("lbl"), "p58 / cut1")
eq("正斜杠写法也一样", res.get("lbl_fwd"), "p96 / gate3_9x16")
eq("只有一段就原样给", res.get("lbl_short"), "cut1")
eq("空串给空串", res.get("lbl_none"), "")
eq("null 不炸", res.get("lbl_null"), "")
eq("结尾带斜杠也吃得下", res.get("lbl_tail"), "p58 / cut1")
ok("空查询恒真", res.get("match_blank") is True)
eq("查询串按空白拆词", res.get("terms"), ["a", "b"])

_ps = res.get("ps") or {}
eq("选中计数：命中 2 条", _ps.get("n"), 2)
eq("选中计数：其中 1 条在跑", _ps.get("running"), 1)
eq("选中计数：1 条已不在列表里", _ps.get("missing"), 1)
eq("pickSummary 也吃普通数组", (res.get("ps_arr") or {}).get("n"), 1)
eq("空选中三件套都是 0", (res.get("ps_empty") or {}), {"n": 0, "running": 0, "missing": 0, "ids": []})
eq("pickSummary 对 null 列表不炸", (res.get("ps_null") or {}).get("n"), 0)

ok("全零回话说「一条都没删」", "一条都没删" in (res.get("dl_empty") or ""), res.get("dl_empty"))
ok("delLine 对 null 不炸", isinstance(res.get("dl_null"), str), res.get("dl_null"))
_dl = res.get("dl_mix") or ""
ok("混批回话说了删几条", "删了 3 条" in _dl, _dl)
ok("混批回话说了连带子任务", "子任务 2 条" in _dl, _dl)
ok("混批回话说了在跑的先停、记录还在", ("在跑" in _dl and "记录还在" in _dl), _dl)
_clear = res.get("dl_clear") or ""
ok("清空回话说了跳过运行中的", "没动" in _clear, _clear)
ok("单条回话只说删了 1 条", (res.get("dl_one") or "") == "删了 1 条", res.get("dl_one"))


# ── 2. 页面结构（宽松正则 + 顺序）────────────────────────────────
print("\n── 2. 工具条、行内勾选与删除键 ──")

for tag in ('id="jobTools"', 'id="jobQ"', 'id="jobQClear"', 'id="jobSelAll"',
            'id="jobDelSel"', 'id="jobNote"'):
    ok("页面上有 %s" % tag, tag in HTML)

ok("工具条有输入框样式", re.search(r"#jobTools input\[type=search\]\s*\{", HTML) is not None)
ok("勾选框有样式", ".job .pick" in HTML)
ok("行内删除键有样式", ".job .job-del" in HTML)
ok("删除键按下态有样式", ".job .job-del.arm" in HTML)
ok("回话区分成功与失败色", "#jobNote.ok" in HTML and "#jobNote.err" in HTML)
ok("搜索框占位提到状态词",
   re.search(r'id="jobQ"[^>]*placeholder="[^"]*状态', HTML, re.S) is not None)
ok("删除选中按钮默认不可点",
   re.search(r'id="jobDelSel"[^>]*disabled', HTML) is not None)

ok("有 DELETE 的封装", re.search(r"const jdel = async \(url, body\) =>", JS) is not None)
ok("封装用的是 DELETE 方法", "method: 'DELETE'" in JS)
ok("单删打的是单条接口",
   "'/api/job/' + encodeURIComponent(id)" in JS)
ok("批删打的是批量接口并带 ids", "jdel('/api/jobs', { ids: ids })" in JS)

ok("列表按搜索词筛", "const shown = filterJobs(S.jobs, q);" in JS)
ok("渲染用的是筛出来的那些行",
   "const firstRows = NO_CHUNK ? shown : shown.slice(0, CHUNK_FIRST);" in JS
   and "const rowsHtml = firstRows.map(jobRow).join('');" in JS
   and "box.innerHTML = rowsHtml;" in JS)
ok("筛空与一条都没有分开写", "没有匹配「" in JS)
ok("重画后把滚动位置还回去", "box.scrollTop = keepTop" in JS)
ok("筛出的计数进了抬头", "筛出 ' + shown.length + ' / 共 '" in JS)
ok("行标题拿产出目录兜底（轻剪辑 61 条不再全长一个样）",
   JS.count("outLabel(j.output_rel || j.output)") >= 2,
   JS.count("outLabel(j.output_rel || j.output)"))

_tpl = JS[JS.find('data-pick='):]
_tpl = _tpl[:4000]
_i_pick = JS.find('data-pick=')
_i_thumb = JS.find('${thumb}', _i_pick)
_i_del = JS.find('data-del=', _i_pick)
ok("行模板里有勾选框", _i_pick > 0)
ok("行模板里有删除键", _i_del > 0)
ok("勾选框在缩略图之前", 0 < _i_pick < _i_thumb, (_i_pick, _i_thumb))
ok("删除键在缩略图之后（贴行尾）", _i_del > _i_thumb, (_i_del, _i_thumb))
ok("删除键 title 说清只删记录",
   re.search(r'data-del=[^>]*\n?\s*title="[^"]*只删', JS, re.S) is not None)
ok("勾选框点击不冒泡", re.search(r"closest\('\.pick'\)\)\s*return;", JS) is not None)
ok("删除键点击不冒泡", re.search(r"closest\('\[data-del\]'\)[\s\S]{0,80}stopPropagation", JS) is not None)

ok("两段式确认窗口是 3 秒", "const DEL_ARM_MS = 3000;" in JS)
ok("第一次点只是举手（改文案不改请求）", "btn.textContent = '确认删';" in JS)
ok("在跑的那条只停不删（按 action 区分）", "res.action !== 'cancelled'" in JS)
ok("删掉当前打开的那条时关详情", re.search(r"clearTimeout\(S\.timer\);\s*close\(\);", JS) is not None)
ok("批删先预览（预览里有在跑几条）", "条还在跑（会先停下来" in JS)
ok("批删预览会说过期时间", "秒内有效" in JS)
ok("选中数的按钮文案带数字", "('删除选中 ' + n + ' 条')" in JS)

# P155：这一段中间多了几句注释与「今天来这一路第几趟」的合并句（口径没变），把窗口放宽
ok("切支路清勾选", re.search(r"S\.lane = lane;[\s\S]{0,900}S\.pick = new Set\(\);", JS) is not None)
ok("切支路恢复该支路的搜索词", "S.q = String(S.qByLane[lane] || '')" in JS)
ok("搜索词写回按支路的账", "S.qByLane[S.lane] = q;" in JS)
ok("输入框里 Esc 只清搜索不关详情", re.search(r"if \(e\.key === 'Escape'\) \{\s*e\.stopPropagation\(\)", JS) is not None)
ok("搜索是防抖的", re.search(r"setTimeout\(\(\) => setQ\(qEl\.value\), 120\)", JS) is not None)

_ui = JS[JS.find("window.LanesUI = {"):]
for name in ("setQ", "selectShown", "delSel", "syncPickUI",
             "jobHay", "qPrefixTerm", "qPrefixHay", "jobMatchQ", "filterJobs", "pickSummary", "delLine", "outLabel"):
    ok("导出 %s（截图脚本与单测要用）" % name, re.search(r"[\s,]" + name + r"[\s,]", _ui) is not None)

ok("三条出口都同步选中态", JS.count("syncPickUI();") >= 4, JS.count("syncPickUI();"))
ok("状态词表里有「已取消」", "'已取消'" in JS)
ok("行上状态词按长词优先匹配", "rows.sort((a, b) => b[0].length - a[0].length);" in JS)


# ── 3. 删除接口（真 handler，cascade 打桩）────────────────────────
print("\n── 3. 单删与批删的入参（级联打成桩，不写真任务库）──")

_seen = {}
_origin = (HJ.deps._delete_jobs_cascade, getattr(HJ, "_cancel_job_runtime", None),
           getattr(HJ, "_save_job", None))


def _stub_cascade(ids, clear_all=False, clear_lane=""):
    _seen["ids"] = [str(x) for x in ids]
    _seen["clear_all"] = bool(clear_all)
    _seen["lane"] = clear_lane
    return {"deleted": len(ids), "cascade": 1, "cancelled": 0,
            "skipped_running": 0, "promoted": 0}


class _Ctx:
    def __init__(self, jid="", data=None, body=None):
        self.m = re.match(r"(.*)", str(jid))
        self.data = data if data is not None else {}
        self.body = body if body is not None else ""


class _Srv:
    def __init__(self):
        self.sent = None
        self.code = None

    def _send_json(self, obj, code=200):
        self.sent = obj
        self.code = code


def _call(fn, jid="", data=None):
    s = _Srv()
    fn(s, _Ctx(jid, data))
    return s


try:
    HJ.deps._delete_jobs_cascade = _stub_cascade
    HJ.deps._cancel_job_runtime = lambda *a, **k: None
    if hasattr(HJ, "_save_job"):
        HJ.deps._save_job = lambda *a, **k: None

    HJ.deps.jobs._cache["t_p122done"] = {"id": "t_p122done", "status": "done", "lane": "cut"}
    HJ.deps.jobs._cache["t_p122run"] = {"id": "t_p122run", "status": "running", "lane": "codev"}

    _hd = getattr(HJ.Jobs_Mixin, "_h_delete_job", None)
    _hs = getattr(HJ.Jobs_Mixin, "_h_delete_jobs", None)
    ok("单删接口挂得上", _hd is not None)
    ok("批删接口挂得上", _hs is not None)

    if _hd:
        _seen.clear()
        s = _call(_hd, "nope_p122")
        eq("删不存在的 id 返回 404", s.code, 404)
        ok("404 回话说了任务不存在", "不存在" in ((s.sent or {}).get("error") or ""))

        _seen.clear()
        s = _call(_hd, "t_p122done")
        eq("删已完成的走真删", (s.code, (s.sent or {}).get("action")), (200, "deleted"))
        eq("单删只把这一个 id 交给级联", _seen.get("ids"), ["t_p122done"])
        eq("单删不带 clear_all", _seen.get("clear_all"), False)
        eq("单删回话带上了连带数", (s.sent or {}).get("cascade"), 1)

        _seen.clear()
        s = _call(_hd, "t_p122run")
        eq("删在跑的只改状态", (s.code, (s.sent or {}).get("action")), (200, "cancelled"))
        eq("在跑的那条没进级联（记录要留着）", _seen.get("ids"), None)
        eq("在跑的这条 deleted 是 0", (s.sent or {}).get("deleted"), 0)
        eq("在跑的这条 cancelled 是 1", (s.sent or {}).get("cancelled"), 1)

    if _hs:
        _seen.clear()
        s = _call(_hs, data={"ids": ["a1", "b2"]})
        eq("批删走通", s.code, 200)
        eq("批删把 ids 原样传下去", _seen.get("ids"), ["a1", "b2"])
        eq("批删默认不是清空", _seen.get("clear_all"), False)
        eq("不清空时不带支路", _seen.get("lane"), "")

        _seen.clear()
        s = _call(_hs, data={"clear_all": True, "lane": "Cut"})
        eq("清空且指定支路", (_seen.get("clear_all"), _seen.get("lane")), (True, "cut"))
        eq("清空回话带跳过数", "skipped_running" in (s.sent or {}), True)

        _seen.clear()
        s = _call(_hs, data={"clear_all": True})
        eq("清空不带支路时是空串（= 全清，旧行为）", _seen.get("lane"), "")

        _seen.clear()
        s = _call(_hs, data={})
        eq("空 body 不会误删", _seen.get("ids"), [])
        eq("空 body 也不算清空", _seen.get("clear_all"), False)
finally:
    HJ.deps._delete_jobs_cascade, HJ.deps._cancel_job_runtime, _old_save = _origin
    if _old_save is not None:
        HJ.deps._save_job = _old_save
    HJ.deps.jobs._cache.pop("t_p122done", None)
    HJ.deps.jobs._cache.pop("t_p122run", None)

ok("假任务已从缓存里清掉", "t_p122done" not in HJ.deps.jobs._cache)


# ── 4. 汇总 ───────────────────────────────────────────────────────
print("\n" + "=" * 56)
print("P122 单测：%d 项通过 / %d 项失败（共 %d 项）"
      % (OK[0], OK[1], OK[0] + OK[1]))
print("=" * 56)
sys.exit(1 if OK[1] else 0)
