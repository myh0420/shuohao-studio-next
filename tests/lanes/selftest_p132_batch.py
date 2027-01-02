# -*- coding: utf-8 -*-
"""P132 单测：出片后自己跟上一版比 SSIM / 失败聚类一颗「续跑这一类」 /
权重折线标出「今天首次被碰」/ 耗时账改成定时量并记来源 /
失败原因可复制 / 成本账落服务端。

跑法（项目根目录为 cwd，PYTHONPATH 含 scripts、webapp、tests/lanes）：
    python tests/lanes/selftest_p132_batch.py

原则同前几批：能被真跑的一律真跑（临时目录里造 mp4、造账本），
页面函数抽出来丢进 node（DOM / localStorage / fetch 自己 stub，不装 jsdom）；
跑不了的（后台线程、真接口）只做源码级断言，并把"为什么只到源码级"写清。
"""
import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _js  # noqa: E402

ROOT = Path(os.environ.get("LANES_ROOT") or Path(__file__).resolve().parents[2])
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of, src_path    # noqa: E402  P184：codev.py 已拆成 7 个模块；P191 拆包后读碎片拼接；P191 拆包后读碎片拼接
for _p in (str(ROOT / "webapp"), str(ROOT / "scripts"), str(ROOT / "tests" / "lanes")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

JS = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
HTML = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")
HLANE = src_path("handlers_lanes.py").read_text(encoding="utf-8")
SRV = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
CODEV = src_of("lanes/codev.py")
JOBS = (src_path("handlers_jobs.py")).read_text(encoding="utf-8")
TMP = Path(tempfile.mkdtemp(prefix="p132ut_"))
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

print("[0] 模块与源码壳")
eq("handlers_lanes 能导入", _imp, "")
eq("lanes.codev 能导入", _imp2, "")
ok("codev 里有 _ssim_of", "def _ssim_of(" in CODEV)
ok("codev 里有 stash_prev", "def stash_prev(" in CODEV)
ok("codev 里有 cost_bucket", "def cost_bucket(" in CODEV)
ok("codev 里有 cost_append", "def cost_append(" in CODEV)
ok("C6 里调了 stash_prev", "stash_prev(final_dir" in CODEV)
ok("report 的 metrics 里带 prev", '"prev":' in CODEV)
ok("metrics 里带 cost_key", '"cost_key":' in CODEV)
ok("C6 落盘后追加成本账", "cost_append(" in CODEV)

# ---------------------------------------------------------------- [1] 上一版 stash
print("[1] 上一版成片挪进 final/prev/，只留一小时")
if CV is not None:
    d = TMP / "run1" / "final"
    d.mkdir(parents=True, exist_ok=True)
    r0 = CV.stash_prev(d, "E01.mp4")
    eq("没成片就照实说（第一次出片）", r0.get("stashed"), False)
    ok("理由里写明还没有成片", "还没有成片" in str(r0.get("why")), r0)

    (d / "E01.mp4").write_bytes(b"x" * 4096)
    now = time.time()
    r1 = CV.stash_prev(d, "E01.mp4", keep_sec=3600.0, now=now)
    eq("第一次挪得动", r1.get("stashed"), True)
    eq("挪进去的是 4096 字节", r1.get("bytes"), 4096)
    ok("final 里那份已经不在", not (d / "E01.mp4").exists())
    ok("prev 里那份在", (d / "prev" / "E01.mp4").is_file())

    # 一小时内的 prev 不该被清：再出片一次，prev 里应当还是最新那一版
    (d / "E01.mp4").write_bytes(b"y" * 2048)
    r2 = CV.stash_prev(d, "E01.mp4", keep_sec=3600.0, now=now + 600)
    eq("一小时内再挪一次也成功", r2.get("stashed"), True)
    eq("prev 里只有一份（旧的被顶掉，不是叠两份）",
       len(list((d / "prev").glob("*.mp4"))), 1)
    eq("prev 里那份是新的 2048 字节", (d / "prev" / "E01.mp4").stat().st_size, 2048)

    # 过期：把 prev 的 mtime 往前拨两小时，再出片时应当整目录清掉后放新的
    old = time.time() - 7200
    os.utime(d / "prev" / "E01.mp4", (old, old))
    (d / "E01.mp4").write_bytes(b"z" * 1024)
    r3 = CV.stash_prev(d, "E01.mp4", keep_sec=3600.0, now=time.time())
    eq("过期后照样能挪新的进来", r3.get("stashed"), True)
    eq("prev 里还是只有一份", len(list((d / "prev").glob("*.mp4"))), 1)
    eq("放进来的是这次的 1024 字节", (d / "prev" / "E01.mp4").stat().st_size, 1024)
    eq("如实报出保留时长", r3.get("keep_sec"), 3600.0)

# ---------------------------------------------------------------- [2] 成本账分桶
print("[2] 成本账落服务端：按 清晰度 × 降噪 分桶")
if CV is not None:
    eq("4K 轻降噪的桶", CV.cost_bucket([2160, 3840], "light"), "4K|light")
    eq("1080 关降噪的桶", CV.cost_bucket([1080, 1920], "off"), "1080|off")
    eq("只给一个高也算得出（3000 → 4K）", CV.cost_bucket(3000, "light"), "4K|light")
    eq("给不出的当 1080", CV.cost_bucket(None, "off"), "1080|off")
    eq("降噪档空着按 off", CV.cost_bucket([2160, 3840], ""), "4K|off")

    cp = TMP / "logs" / "codev-cost.json"
    for i in range(12):
        CV.cost_append("4K|light", 100 + i, 9.5, job="j%d" % i,
                       at="2026-12-28 0%d:00:00" % (i % 10), keep=10, path=cp)
    doc = json.loads(cp.read_text(encoding="utf-8"))
    arr = (doc.get("buckets") or {}).get("4K|light") or []
    eq("每桶只留最近 10 次", len(arr), 10)
    eq("留下的是最新那一条", arr[-1].get("sec"), 111.0)
    eq("最旧那条已经被挤出去", arr[0].get("sec"), 102.0)
    eq("别的桶不受影响", len((doc.get("buckets") or {}).get("1080|off") or []), 0)
    CV.cost_append("1080|off", 60, 3.2, job="k0", path=cp)
    doc2 = json.loads(cp.read_text(encoding="utf-8"))
    eq("新桶能单独建出来", len((doc2.get("buckets") or {}).get("1080|off") or []), 1)
    eq("4K 桶还是 10 条", len((doc2.get("buckets") or {}).get("4K|light") or []), 10)
    eq("写不进去的秒数返回 False（不抛）",
       CV.cost_append("4K|light", "abc", 1.0, path=cp), False)
    ok("账本顶层带版本号", (doc2.get("v") or 0) >= 1, doc2.get("v"))
    ok("账本没有留下 .part 半成品", not (cp.parent / "codev-cost.json.part").exists())

if HL is not None:
    cd = HL.codev_cost_doc()
    ok("codev_cost_doc 返回 has 字段", isinstance(cd.get("has"), bool), cd.get("has"))
    ok("返回 last 是 dict", isinstance(cd.get("last"), dict), type(cd.get("last")))
    for k, v in (cd.get("last") or {}).items():
        ok("last[%s] 带 n 次数字" % k, isinstance(v.get("n"), int), v)
        ok("last[%s] 的 n 不超过 10" % k, int(v.get("n") or 0) <= 10, v)
    ok("返回 buckets 是 dict", isinstance(cd.get("buckets"), dict))
    ok("读的是 logs/codev-cost.json", '"codev-cost.json"' in HLANE)
    ok("类里有 _h_get_lanes_codev_cost", "def _h_get_lanes_codev_cost(" in HLANE)

# ---------------------------------------------------------------- [3] SSIM 真算
print("[3] 两版成片的 SSIM（真跑 ffmpeg）")
if CV is not None:
    a = TMP / "s_a.mp4"
    b = TMP / "s_b.mp4"
    c = TMP / "s_c.mp4"
    for p, col in ((a, "blue"), (b, "blue"), (c, "red")):
        subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                        "-f", "lavfi", "-i", "color=c=%s:s=128x72:d=1:r=10" % col,
                        "-pix_fmt", "yuv420p", str(p)], check=False, timeout=120)
    if a.is_file() and b.is_file() and c.is_file():
        s1 = CV._ssim_of(a, b)
        s2 = CV._ssim_of(a, c)
        ok("同一条片和自己比是 1.0", s1 is not None and round(float(s1), 4) == 1.0, s1)
        ok("蓝片和红片比明显低", s2 is not None and float(s2) < 0.9, s2)
    else:
        ok("ffmpeg 造出三段小片", False, "造片失败")
    eq("文件不存在就返回 None（不编数）", CV._ssim_of(TMP / "nope.mp4", a), None)

# ---------------------------------------------------------------- [4] 耗时账带来源
print("[4] 耗时账：记「这一期是怎么来的」")
if HL is not None:
    old = {"history": [{"at": "2026-12-28 01:00:00", "rows": []},
                       {"at": "2026-12-28 05:00:00", "rows": [], "src": "boot"}]}
    h = HL.merge_time_hist(old, [{"lane": "codev", "cold_ms": 100.0}],
                           "2026-12-28 09:00:00", keep=20, src="timer")
    eq("新一期接在末尾", h[-1].get("at"), "2026-12-28 09:00:00")
    eq("新一期带上来源", h[-1].get("src"), "timer")
    eq("老账里带来源的那期不动", h[-2].get("src"), "boot")
    ok("老账里没来源的那期不凭空补一个", "src" not in (h[0] or {}), h[0])
    h2 = HL.merge_time_hist(old, [{"lane": "codev", "cold_ms": 100.0}],
                            "2026-12-28 10:00:00", keep=2, src="")
    eq("留 2 期就真只留 2 期", len(h2), 2)
    ok("没来源就不写这一列", "src" not in h2[-1], h2[-1])

    v = HL.list_time_verdict({"at": "2026-12-28 09:00:00", "src": "timer",
                              "rows": [{"lane": "codev", "cold_ms": 120.0, "hot_ms": 100.0,
                                        "jobs": 20}],
                              "history": [{"at": "2026-12-28 05:00:00", "src": "boot",
                                           "rows": [{"lane": "codev", "cold_ms": 120.0,
                                                     "jobs": 20}]}]})
    ok("list_time_verdict 回包带 src", "src" in v, list(v.keys())[:8])
    eq("顶层有 src 就用顶层的", v.get("src"), "timer")
    v2 = HL.list_time_verdict({"at": "2026-12-28 09:00:00",
                               "rows": [{"lane": "codev", "cold_ms": 120.0, "hot_ms": 100.0}],
                               "history": [{"at": "2026-12-28 05:00:00", "src": "timer",
                                            "rows": []}]})
    eq("顶层没有就取历史最后一期的", v2.get("src"), "timer")
    v3 = HL.list_time_verdict({"at": "2026-12-28 09:00:00", "rows": []})
    eq("都没有就是空串（不当启动量）", v3.get("src"), "")

    # 页面那张小表走 trim_time_hist 这道压扁，src 必须跟着下来，
    # 否则"怎么来的"那一列永远是 —（真机上先踩到这一条）。
    th = HL.trim_time_hist({"history": [
        {"at": "2026-12-28 05:00:00", "src": "boot",
         "rows": [{"lane": "codev", "cold_ms": 120.0}]},
        {"at": "2026-12-28 09:00:00", "src": "timer",
         "rows": [{"lane": "codev", "cold_ms": 130.0}]}]})
    eq("小表压扁后两期都在", len(th), 2)
    eq("第一期来源跟着下来", th[0].get("src"), "boot")
    eq("第二期来源跟着下来", th[1].get("src"), "timer")
    th2 = HL.trim_time_hist({"history": [
        {"at": "2026-12-28 05:00:00",
         "rows": [{"lane": "codev", "cold_ms": 120.0}]}]})
    ok("老账没来源就不凭空补一个键", "src" not in th2[0], th2[0])

    today = time.strftime("%Y-%m-%d")
    doc = {"codev": {"days": {today: {"v": 0, "o": 3}}},
           "talk": {"days": {today: {"v": 0, "o": 0}}}}
    wh = HL.lane_weight_hist(7, doc=doc)
    ok("回包带 today_first", "today_first" in wh, list(wh.keys()))
    eq("今天真被碰过的支路被标出来", (wh.get("today_first") or {}).get("codev"), True)
    ok("今天没被碰的不标", not (wh.get("today_first") or {}).get("talk"),
       wh.get("today_first"))

# ---------------------------------------------------------------- [5] 探针拆两趟
print("[5] 探针：启动一趟 + 每四小时一趟，忙时不量")
ok("有 _lane_time_measure", "def _lane_time_measure(" in SRV)
ok("有 _lane_time_busy", "def _lane_time_busy(" in SRV)
ok("有 _lane_time_probe_timer", "def _lane_time_probe_timer(" in SRV)
ok("启动那趟仍叫 _lane_time_probe_background",
   "def _lane_time_probe_background(" in SRV)
ok("后台那趟把 src=boot 传下去", '"boot"' in SRV)
ok("定时那趟写 src=timer", '"timer"' in SRV)
ok("量之前先问有没有任务在跑", "_lane_time_busy(base)" in SRV)
ok("查不到状态时跳过而不是当空闲", "查不到有没有任务在跑" in SRV)
ok("忙的时候跳过并说明原因", "别跟渲染器抢盘" in SRV)
ok("定时默认四小时", "4 * 3600.0" in SRV)
ok("可用环境变量改间隔", "SHUOHAO_TIME_PROBE_EVERY" in SRV)
ok("启动处同时起两条线程", 'name="lane-time-timer"' in SRV)
ok("启动处把 src=boot 传进去", 'args=(delay, "boot")' in SRV)
ok("探针里写的账带 src", 'merge_time_hist(old, rows, rec["at"], keep=20, src=rec["src"])'
   in SRV)
ok("路由表挂了 /api/lanes/codev-cost",
   "'/api/lanes/codev-cost'" in SRV and "'_h_get_lanes_codev_cost'" in SRV)

# ---------------------------------------------------------------- [6] 页面：复制原因
print("[6] 失败原因可复制")
ok("有 copyText", "async function copyText(" in JS)
ok("剪贴板失败时退到 execCommand", "document.execCommand('copy')" in JS)
ok("复制完按钮给回执", "已复制" in JS)
ok("原因行里挂了复制键", 'class="whycopy"' in JS)
ok("复制的是完整原因不是 96 字截断", 'data-why="${esc(why)}"' in JS)
ok("复制键拦冒泡（不许顺带开详情）",
   "copyText(why.dataset.why || '', why)" in JS and "ev.stopPropagation()" in JS)
ok("原因文字自己截断（按钮不被 ellipsis 裁掉）", 'class="wtxt"' in JS)

_copy_body = """
const navigator = {clipboard: {writeText: async (t) => { if (t === 'BOOM') throw new Error('no'); }}};
const document = {createElement: () => ({style: {}, select() {}, remove() {}, value: ''}),
                  body: {appendChild() {}}, execCommand: () => true};
const setTimeout = () => 0;
__FN__
var out = null;
const btn = {textContent: '复制'};
copyText('hello', btn).then((r) => {
  console.log(JSON.stringify({good: r, txt: btn.textContent}));
});
"""
_copy_body = _copy_body.replace("__FN__", "async " + _js.func_of(JS, "copyText"))
_cp, _cperr = _js.run_node([], _copy_body, timeout=60)
ok("copyText 在 node 里跑得起来", _cperr == "", _cperr)
_cp = _cp or {}
eq("复制成功返回 true", _cp.get("good"), True)
eq("按钮上给「已复制」回执", _cp.get("txt"), "已复制")

# ---------------------------------------------------------------- [7] 页面：续跑这一类
print("[7] 失败聚类一颗「续跑这一类」")
ok("有 resumeFew", "async function resumeFew(" in JS)
ok("逐条走 restart 接口", "/restart'" in JS)
ok("遇到旧线程占用会退避重试", "旧工作线程|占用" in JS)
ok("胶囊外面包了 fgrun 那颗键", 'class="fgrun"' in JS)
ok("按钮上写明这一类多少条", '对这一类 ' + "' + g.n + '" in JS or "对这一类 ' + g.n" in JS)
ok("点完刷列表与批次", "loadJobs(); refreshBatches();" in JS)
ok("CSS 有 .fgwrap", ".fgwrap" in HTML)
ok("CSS 有 .fgrun", ".fgrun" in HTML)

_resume_body = """
const API = '';
// P133：resumeFew 现在按 lane 分流（codev 走它自己的 /codev/rerun）。
// 这里给一个空列表，等于"这两条查不到 lane"，走的还是老的 /restart 那条路——
// 这一批只验"退避/停手/文案"这三件事，分流本身由 p133 那条单测管。
const S = {jobs: []};
let calls = [];
let alwaysFail = false;
const fetch = (url) => {
  calls.push(url);
  if (alwaysFail) return Promise.resolve({ok: false, status: 500,
                                          json: async () => ({error: '服务端炸了'})});
  if (calls.length === 1) return Promise.resolve({ok: false, status: 409,
                          json: async () => ({error: '旧工作线程仍在运行'})});
  return Promise.resolve({ok: true, status: 200, json: async () => ({})});
};
function sleep() { return Promise.resolve(); }
let lastNote = '';
function jobNote(t) { lastNote = (t || ''); }
function loadJobs() {}
function refreshBatches() {}
const setTimeout = () => 0;
__FN__
var out = null;
const btn = {textContent: '续跑', disabled: false};
resumeFew(['a1', 'a2'], 'C6 合成质检: 缺 frames/frames.json', btn).then(() => {
  console.log(JSON.stringify({calls: calls.slice(), text: btn.textContent,
                              disabled: btn.disabled, note: lastNote}));
});
"""
_rb = _resume_body.replace("__FN__", "async " + _js.func_of(JS, "resumeFew"))
_r, _rerr = _js.run_node([], _rb, timeout=60)
ok("resumeFew 在 node 里跑得起来", _rerr == "", _rerr)
_r = _r or {}
eq("两条任务：被占用那条退避一次再点，共 3 次请求", len(_r.get("calls") or []), 3)
ok("两次请求打给 a1（先 409 再成功）",
   '/a1/restart' in str((_r.get("calls") or [''])[0])
   and '/a1/restart' in str((_r.get("calls") or ['', ''])[1]), _r.get("calls"))
ok("第三次打给 a2", '/a2/restart' in str((_r.get("calls") or ['', '', ''])[2]),
   _r.get("calls"))
eq("跑完把按钮文案还原", _r.get("text"), "续跑")
eq("跑完把按钮解禁", _r.get("disabled"), False)

_resume_bad = _resume_body.replace("__FN__", "async " + _js.func_of(JS, "resumeFew"))
_resume_bad = _resume_bad.replace("let alwaysFail = false;", "let alwaysFail = true;")
_rb2, _rberr = _js.run_node([], _resume_bad, timeout=60)
ok("全失败那趟也跑得起来", _rberr == "", _rberr)
_rb2 = _rb2 or {}
eq("一条非占用错误只打一次，不死循环",
   len([c for c in (_rb2.get("calls") or []) if '/a1/restart' in str(c)]), 1)
eq("两条都记成没起来（各一次请求）", len(_rb2.get("calls") or []), 2)

# 支路任务的拒绝：restart 会回「这是支路任务（codev），不能从主线重启」。
# 那种情况必须立刻停手（不退避、不重试），并且说人话，不许把 400 当网络错误重打 15 次。
_resume_lane = _resume_bad.replace(
    "'服务端炸了'",
    "'这是支路任务（codev），不能从主线重启；它的流水线不是剧情短剧主链，请到支路工作台里重跑'")
_rl, _rlerr = _js.run_node([], _resume_lane, timeout=60)
ok("支路任务那趟也跑得起来", _rlerr == "", _rlerr)
_rl = _rl or {}
eq("支路任务每条只打一次（不退避撞 400）", len(_rl.get("calls") or []), 2)
ok("提示里说明是支路任务、要回表单重跑", "支路任务" in str(_rl.get("note") or ""),
   _rl.get("note"))
eq("按钮仍然解禁（不能卡在「续跑中」）", _rb2.get("disabled"), False)

# ---------------------------------------------------------------- [8] 页面：今天首次
print("[8] 权重折线标出「今天首次被碰」")
ok("weightHistBar 读了 today_first", "d.today_first" in JS or "(d && d.today_first)" in JS)
ok("末点上方画小三角", 'd="M ${x - 4} ${y - 10}' in JS)
ok("三角带说明文字", "今天第一次被碰" in JS)
ok("折叠标题里也写了这一句", "▲ = 今天首次被碰" in JS or "▲ = 今天第一次被碰" in JS)

# ---------------------------------------------------------------- [9] 页面：成本读服务端
print("[9] 成本账读服务端，读不到才退本机记忆")
ok("有 cvCostKey", "function cvCostKey(" in JS)
ok("有 loadCodevCost", "async function loadCodevCost(" in JS)
ok("cvLastCost 先看服务端", "S.codevCost" in JS and "cs.last && cs.last[key]" in JS)
ok("退到 localStorage 时说明是本机记忆", "本机记忆" in JS)
ok("拉一次五分钟内不重复拉", "(_now - S.codevCostAt) > 300000" in JS)
ok("只有这一条时明说不好比", "还不好比快慢" in JS)

_cost_body = """
const store = {};
const localStorage = {getItem: (k) => (k in store ? store[k] : null),
                      setItem: (k, v) => { store[k] = String(v); }};
const EL = {codevScale: {value: '2'}, codevDenoise: {value: 'light'}};
function $(id) { return EL[id] || null; }
const S = {codevCost: {has: false, last: {}}};
__K__;
__L__;
const out = (function () {
  const r = {};
  r.key = cvCostKey();
  r.none = cvLastCost();
  S.codevCost = {has: true, last: {'4K|light|full': {sec: 177.9, mb: 9.43, at: '2026-12-28 07:00:00', n: 3}}};
  r.server = cvLastCost();
  S.codevCost = {has: false, last: {}};
  localStorage.setItem(CV_LAST_KEY, JSON.stringify({dn: 'light', sec: 150}));
  r.local = cvLastCost();
  localStorage.setItem(CV_LAST_KEY, JSON.stringify({dn: 'off', sec: 162.1}));
  r.otherDn = cvLastCost();
  EL.codevScale.value = '1';
  localStorage.setItem(CV_LAST_KEY, JSON.stringify({dn: 'light', sec: 66}));
  r.sd = cvCostKey();
  return r;
})();
"""
_cost_body = (_cost_body
              .replace("__K__;", _js.const_of(JS, "CV_LAST_KEY") + ";")
              .replace("__L__;", _js.func_of(JS, "cvCostKey") + "\n"
                       + _js.func_of(JS, "cvLastCost")))
_c, _cerr = _js.run_node([], _cost_body, timeout=60)
ok("cvCostKey/cvLastCost 在 node 里跑得起来", _cerr == "", _cerr)
_c = _c or {}
eq("4K + 轻降噪的键", _c.get("key"), "4K|light|full")
eq("哪里都没有就返回 None", _c.get("none"), None)
_srv = _c.get("server") or {}
eq("服务端有就用服务端的秒数", _srv.get("sec"), 177.9)
eq("并标出这是服务端账", _srv.get("src"), "server")
eq("服务端那档记了几次也带出来", _srv.get("n"), 3)
_loc = _c.get("local") or {}
eq("没有服务端才退本机记忆", _loc.get("src"), "local")
eq("本机记忆的秒数照读", _loc.get("sec"), 150)
eq("本机记忆照样能读出来（档位对不上交给 cvCostDelta 说）",
   (_c.get("otherDn") or {}).get("sec"), 162.1)
eq("1080 档的键（降噪这一档不生效，写 na）", _c.get("sd"), "1080|na|full")

# ---------------------------------------------------------------- [10] 页面：本片 prev 优先
print("[10] 详情页并排画质优先读「这一版 vs 上一版」")
ok("模板里先读 d.report.metrics（codev 详情就挂在这儿）",
   "(d.report && d.report.metrics) || d.codev_metrics" in JS)
ok("codev 详情接口确实把 metrics 挂在 report 下",
   '"metrics": report.get("metrics") or {}' in HLANE)
ok("通用详情也透出 codev_metrics（列表那条路也能用）",
   'pub["codev_metrics"]' in JOBS and "codev_report.json" in JOBS)
ok("算出来那行写「这一版 vs …」", "这一版 vs ${pvFrom}" in JS)
ok("从别的任务复制来的写明是哪条", "上一次出片（任务 ${esc(prevRec.from_job)}" in JS)
ok("没上一版时照实说", "这一版没有上一版可比" in JS)
ok("比不了时给理由", "这一版和上一版比不了" in JS)
ok("没有 prev 才退回全局基线", "pvBlock || `" in JS)

# ---------------------------------------------------------------- [11] 页面：来源列
print("[11] 耗时小表：标出这一期是启动量的还是定时量的")
ok("表头加了一列", "怎么来的" in JS)
ok("定时量的写「定时」", "'timer' ? '定时'" in JS or "h.src === 'timer' ? '定时'" in JS)
ok("启动量的写「启动」", "'boot' ? '启动'" in JS or "h.src === 'boot' ? '启动'" in JS)
ok("老账没有这一列就画 —", "h.src === 'timer' ? '定时' : (h.src === 'boot' ? '启动' : '—')" in JS)

# ---------------------------------------------------------------- [12] 字号不倒退
print("[12] 新加的小字不得低于 12px")
ok("fgrun 是 12px", ".fail-group-bar .fgrun{" in HTML and "font-size:12px" in
   HTML.split(".fail-group-bar .fgrun{")[1].split("}")[0], "见 .fgrun 段")
ok("whycopy 是 12px", ".job .whycopy{" in HTML and "font-size:12px" in
   HTML.split(".job .whycopy{")[1].split("}")[0], "见 .whycopy 段")
ok("全站没有 11.5px", "font-size:11.5px" not in HTML)

# ---------------------------------------------------------------- [13] 配乐缺席时的混音链
# 来源：P132 的「两次出片取 prev SSIM」探针第一次跑就两条都 error，报的正是
# `No such filter: ''`。真因是 mix_args 在没有配乐时拼出 `[vo],loudnorm=…`——
# 逗号左边没有任何 filter。带配乐的那条路径合法，所以以前能出片的全都是
# "只有底乐嗡嗡"的那种；一旦只开旁白不配乐，C6 直接合成失败。
print("[13] 配乐缺席也不能拼出空 filter（旁白单开这条路必须能出片）")
import codev_voice as _cv  # noqa: E402

_k1, _f1 = _cv.mix_args(None, "v.wav", 15.0, -15.0)
ok("无配乐 + 有响度目标：一条链，直接接到 [aout]",
   _f1 == "[1:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo,"
         "volume=1.00,loudnorm=I=-15.0:TP=-1.5:LRA=11[aout]", _f1)
_k2, _f2 = _cv.mix_args(None, "v.wav", 15.0, None)
ok("无配乐 + 不拉响度：走 alimiter 而不是留空", "alimiter=limit=0.95" in _f2 and ",,[aout]" not in _f2, _f2)
_k3, _f3 = _cv.mix_args("m.wav", "v.wav", 15.0, -15.0)
ok("有配乐：仍是 [mu][vo]amix 两路（这一条不能改坏）",
   "[mu][vo]amix=inputs=2:duration=first:normalize=0,loudnorm=" in _f3 and _f3.endswith("[aout]"), _f3)
ok("三份里都没有「标签紧跟逗号」的空 filter",
   all(",,[aout]" not in f and "[vo],loudnorm" not in f for f in (_f1, _f2, _f3)))
_VOICE_PY = (ROOT / "scripts" / "codev_voice.py").read_text(encoding="utf-8")
ok("源码里不再有 chain = \"[vo]\" 那种留中间标签的写法",
   'chain = ("[mu][vo]amix' not in _VOICE_PY)
# 真跑：把无配乐那条链丢给 ffmpeg，能出 wav 才算数（语法级断言挡不住 ffmpeg 的解析口味）
_SRC = TMP / "src_v.wav"
_r = subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                     "-f", "lavfi", "-i", "sine=frequency=300:duration=2",
                     "-ar", "44100", "-ac", "2", str(_SRC)],
                    capture_output=True, text=True, timeout=120)
_DST = TMP / "mix_v.wav"
_r2 = subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                      "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
                      "-i", str(_SRC), "-filter_complex", _f1,
                      "-map", "[aout]", "-t", "2", str(_DST)],
                     capture_output=True, text=True, timeout=180)
ok("这条链 ffmpeg 真吃得下（P132 探针那次就是死在这一步）",
   _r.returncode == 0 and _r2.returncode == 0 and _DST.is_file() and _DST.stat().st_size > 44100,
   (_r2.stderr or "")[:160])

# ---------------------------------------------------------------- [14] 上一版从哪儿来
# 来源：探针连提两次同一个输出目录，两次都报"第一次出片"——每次 /api/run 都新建
# 任务目录，上一版在**上一个**目录里。补了 _sibling_prev 之后要验三件事：
# 本目录有旧片就走挪、没有就跨任务复制、都没有才说第一次。
print("[14] 「上一版」的三种来源：本目录挪 / 同输出目录复制 / 都没有")
_cv2 = CV  # 上面已 importlib 导入 lanes.codev，这里不重复 import（webapp 不是顶层包）

_out = TMP / "out"
_a = _out / "aaaa1111"
_b = _out / "bbbb2222"
for _d in (_a, _b):
    (_d / "final").mkdir(parents=True, exist_ok=True)
(_a / "final" / "preview.mp4").write_bytes(b"x" * 2048)
_old = time.time() - 3600
os.utime(_a / "final" / "preview.mp4", (_old, _old))
_r1 = _cv2.stash_prev(_b / "final", "preview.mp4", job_dir=_b)
ok("本目录没旧片时，去同输出目录复制上一次的", _r1.get("stashed") is True, _r1)
ok("账上写明来源是哪条任务", _r1.get("from_job") == "aaaa1111", _r1.get("from_job"))
ok("账上写 from_at（哪一刻出的）", bool(_r1.get("from_at")), _r1.get("from_at"))
ok("是复制不是挪：原来那份还在", (_a / "final" / "preview.mp4").is_file())
ok("复制过来的是同一份内容", (_b / "final" / "prev" / "preview.mp4").read_bytes() == b"x" * 2048)
_r2 = None
# 本目录已经有旧片的场景要单独一棵目录树：上面那棵里 aaaa 的旧片还在，
# 拿它验"走挪"会被 sibling 分支先接走（这正是补丁该干的事，只是不该混在一个
# 断言里验），所以这里换 /out2，自己目录里先放一份成片。
_out2 = TMP / "out2"
_f = _out2 / "ffff6666"
(_f / "final").mkdir(parents=True, exist_ok=True)
(_f / "final" / "preview.mp4").write_bytes(b"y" * 1024)
_r2 = _cv2.stash_prev(_f / "final", "preview.mp4", job_dir=_f)
ok("本目录已经有旧片了，就走原来那条（same_run 不写 from_job）",
   _r2.get("stashed") is True and not _r2.get("from_job"), _r2)
ok("挪走以后原位就不留旧片（挪不是复制）", not (_f / "final" / "preview.mp4").exists())
_c = _out / "cccc3333"
(_c / "final").mkdir(parents=True, exist_ok=True)
_r3 = _cv2.stash_prev(_c / "final", "E01.mp4", job_dir=_c)
ok("两边都没有就说第一次出片（不许硬编一个数出来）",
   _r3.get("stashed") is False and "第一次出片" in (_r3.get("why") or ""), _r3)
# 过期的场景也换一棵干净树：同一棵里 aaaa 那份１小时前的片子会被抬进来
_out3 = TMP / "out3"
_d = _out3 / "dddd4444"
(_d / "final").mkdir(parents=True, exist_ok=True)
(_d / "final" / "preview.mp4").write_bytes(b"x" * 2048)
_stale = time.time() - 90000
os.utime(_d / "final" / "preview.mp4", (_stale, _stale))
_e = _out3 / "eeee5555"
(_e / "final").mkdir(parents=True, exist_ok=True)
_r4 = _cv2.stash_prev(_e / "final", "preview.mp4", job_dir=_e)
ok("超过一天的老片不当「上一版」（会拿上个星期的片子比，结论没意义）",
   _r4.get("stashed") is False, _r4)

# ---------------------------------------------------------------- 收尾
shutil.rmtree(TMP, ignore_errors=True)
print("")
print("P132 单测：%d 项通过 / %d 项失败" % (OK[0], OK[1]))
sys.exit(0 if OK[1] == 0 else 1)
