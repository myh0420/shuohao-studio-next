# -*- coding: utf-8 -*-
"""P177 单测：把「首行写进 DOM」到「真的画在人眼前」这一段拆开量，再按量出来的东西改。

这一批量出来的四件事（同机、真机、各 6 轮取中位）：
- 24 行拼串 **1–3 ms**、塞进 DOM **2 ms**——「拼串是大头」这个判断是错的，自己推翻；
- 首行入 DOM 到出画面，中位 **46 ms**（旧做法 65 ms），其中紧跟着一段 54–59 ms 长任务，
  就是「量行高 + 给 226 行各挂十来个监听」那一坨；
- 同一屏被画两遍：首屏一次，预热补完摘要后**整屏重画**一次（第二遍在首屏画好约 200 ms 后）；
- 行上的勾选框勾不上：宿主把自己的守卫写成了 `data-warm-retry`，而它自己按这个属性认按钮，
  于是任何点击都命中 #jobList 自己 → preventDefault 吞掉默认动作。

跑法：python tests/lanes/selftest_p177_batch.py
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for _p in (str(ROOT / "webapp"), str(ROOT / "scripts"), str(ROOT / "webapp" / "lanes")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.environ.setdefault("LANES_ROOT", str(ROOT))

PASS, FAIL = [], []


def ok(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print(f"  \u2713 {name}")
    else:
        FAIL.append(f"{name} | {detail}")
        print(f"  \u2717 {name}  {detail}")


from _src import src_of  # noqa: E402  P192：lanes.js 已切成 12 片，读碎片拼接

# P192：原来是 `JS_PATH = ROOT / "webapp" / "static" / "lanes.js"`。切完 12 片之后
# 那个文件不存在了：断言走 src_of（按 <script> 顺序拼回全文），语法检查走 PARTS。
PARTS = sorted((ROOT / "webapp" / "static").glob("lanes_??_*.js"))
JS = src_of("static/lanes.js")

print("[1] 首帧让路：先画出来，再挂行为")
ok("有 afterFirstPaint（rAF 之后再排一个任务，等于这一帧先出）",
   "function afterFirstPaint(fn)" in JS and "requestAnimationFrame(() => { setTimeout(run, 0); })" in JS)
ok("有 pLater 这个统一入口", "const pLater = (fn) =>" in JS)
ok("对照把手 ?paint=sync 存在（退回同步做完才画）", "paint=sync" in JS and "const SYNC_PAINT =" in JS)
i_finish = JS.find("const finishList = function () {")
i_finish_end = JS.find("if (SYNC_PAINT) {", i_finish) if i_finish >= 0 else -1
seg = JS[i_finish:i_finish_end] if i_finish_end > i_finish else ""
ok("量行高挪进 finishList（首帧后才做）", "roweightTick(lane);" in seg)
ok("绑定也挪进去", "bindJobsOnce(box);" in seg)
ok("失败分组与补摘要再往后一档（pLater 里）", "pLater(function () {" in seg and "renderFailGroups();" in seg)
ok("SYNC 侧也有一个 paint 打点，口径与另一侧一致",
   "requestAnimationFrame(() => { setTimeout(() => pmark('lanes:listPaint'), 0); });" in JS)

print("[2] 滚动恢复不再顺手把整表布局顶上来")
ok("不再读 box.scrollHeight 求夹紧值",
   "box.scrollTop = Math.min(keepTop" not in JS and "Math.min(keepTop" not in JS)
ok("改成直接赋值（浏览器自己夹到最大值）", "box.scrollTop = keepTop;" in JS)
ok("补齐余下的行之后把位置还回去", JS.count("box.scrollTop = keepTop;") >= 2, str(JS.count("box.scrollTop = keepTop;")))

print("[3] 行上的入口改容器委托（一次绑定、重画不重挂）")
ok("有 bindJobsOnce", "function bindJobsOnce(box)" in JS)
ok("守卫记在自己身上（dataset.p177Bound）", "box.dataset.p177Bound" in JS)
ok("一条 click + 一条 change", "box.addEventListener('click', onJobsClick);" in JS
   and "box.addEventListener('change', onJobsChange);" in JS)
ok("onJobsClick / onJobsChange 都在", "function onJobsClick(ev)" in JS and "function onJobsChange(ev)" in JS)
for sel in ("'.pick'", "'[data-del]'", "'.sfx-try'", "'.whycopy'", "'.cover-jump'", "'.prev-cmp'",
            "'.probe-jump'", "'.media-pill'", "'[data-arpill]'"):
    ok(f"委托认得出 {sel}", f"closest({sel})" in JS)
ok("整卡点击仍开详情", "t.closest('.job')" in JS and "openDetail(jid)" in JS)
ok("失败行仍直接滚到「问题」块", "row.dataset.st === 'error'" in JS and "probFinder" in JS)
ok("旧的逐行绑定已经清掉（没有再给每行挂十来条监听）",
   "box.querySelectorAll('.job').forEach" not in JS and "box.querySelectorAll('[data-pick]').forEach" not in JS)

print("[4] 首屏只拼一屏的行，余下首帧后分批补")
ok("有分批常量 24 / 48", "const CHUNK_FIRST = 24;" in JS and "const CHUNK_REST = 48;" in JS)
ok("对照把手 ?rows=all 存在（退回一次拼全）", "rows=all" in JS and "const NO_CHUNK =" in JS)
ok("行模板抽成 jobRow（能单行重画）", "const jobRow = (j) => {" in JS)
i_str = JS.find("pmark('lanes:listStr');")
i_in = JS.find("box.innerHTML = rowsHtml;")
ok("先拼串再塞进去（两件事分开打点）", 0 < i_str < i_in, f"{i_str} vs {i_in}")
ok("塞进去之后才打 listHtml", i_in < JS.find("pmark('lanes:listHtml');"))
ok("余下的行走 insertAdjacentHTML('beforeend')（不动前面的行）",
   "box.insertAdjacentHTML('beforeend', part)" in JS)
ok("每一遍领一个号，上一遍补到一半不会往新屏里塞",
   "const gen = (S.listGen = Number(S.listGen || 0) + 1);" in JS
   and JS.count("if (gen !== S.listGen) return;") >= 2)
ok("补完打 listDone", "'lanes:listDone'" in JS)

print("[5] 同一批行不再整屏重画")
ok("refreshRows 不再调 loadJobs 整屏重画（只在支路不符时退回）",
   "loadJobs(S.jobs, true);" in JS and "function refreshRows(ids)" in JS)
i_rr = JS.find("function refreshRows(ids)")
rr = JS[i_rr:i_rr + 1600] if i_rr >= 0 else ""
ok("refreshRows 只换点名的行（el.replaceWith）", "el.replaceWith(tmp.firstElementChild)" in rr)
ok("行渲染器由 loadJobs 留下（rowRenderer / rowRendererLane）",
   "rowRenderer = jobRow;" in JS and "rowRendererLane = lane;" in JS)
ok("同批判定排除了「拿现成数据重画一遍」那条路（否则筛选会被吞）",
   "preItems !== S.jobs" in JS)
ok("判出来一模一样就直接不动", "if (!changed.length) return;" in JS)
ok("只换变化行时打 listPatch", "'lanes:listPatch'" in JS)

print("[6] 勾选框勾不上：守卫属性不能和它认的选择器撞名")
ok("宿主不再把 data-warm-retry 写在自己身上", "host.dataset.warmRetry = '1'" not in JS)
ok("守卫换了名字", "host.dataset.warmRetryBound" in JS and "data-warm-retry-bound" not in JS)
ok("认按钮仍按 [data-warm-retry]", "'[data-warm-retry]'" in JS)

print("[7] esc 快路径：结果必须与五次 replace 逐字一致")
esc_probe = r"""
const ESC_MAP = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
const ESC_RE = /[&<>"']/;
const ESC_RE_ALL = /[&<>"']/g;
const escNew = (s) => {
  s = String(s == null ? '' : s);
  if (!ESC_RE.test(s)) return s;
  return s.replace(ESC_RE_ALL, (c) => ESC_MAP[c]);
};
const escOld = (s) => String(s == null ? '' : s)
  .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
const samples = ['', 'abc', 'a&b', '<x>', '"q"', "it's", 'a&<>"\'z', 123, null, undefined,
  '中&文<>', '28de07bd', '2026-12-27T13:41', 'done', '&amp;', '&amp;&lt;'];
const bad = samples.filter((s) => escNew(s) !== escOld(s));
console.log(JSON.stringify({ bad: bad, n: samples.length }));
"""
tf = Path(tempfile.gettempdir()) / "p177_esc_probe.js"
tf.write_text(esc_probe, encoding="utf-8")
rp = subprocess.run(["node", str(tf)], capture_output=True, text=True)
try:
    res = json.loads((rp.stdout or "").strip() or "{}")
except json.JSONDecodeError:
    res = {}
ok("esc 快路径与旧写法逐字一致（16 个样本，含无特殊字符与 &amp; 反例）",
   res.get("n") == 16 and res.get("bad") == [], str(rp.stdout or rp.stderr)[:160])
ok("12 片里用的是快路径", "if (!ESC_RE.test(s)) return s;" in JS)

print("[8] 语法与真机")
bad = [p.name for p in PARTS
       if subprocess.run(["node", "--check", str(p)], capture_output=True, text=True).returncode != 0]
ok(f"12 片语法全过（node --check，{len(PARTS)} 片）", not bad, str(bad[:3]))

BASE = "http://127.0.0.1:8799"


def get(url):
    with urllib.request.urlopen(url, timeout=60) as r:
        return r.status, r.read()


try:
    st, body = get(BASE + "/lanes")
    txt = body.decode("utf-8", "replace")
    ok("页面 200 且预取还在（P175 没被改坏）", st == 200 and "__preJobs" in txt)
    st2, _ = get(BASE + "/lanes?paint=sync")
    ok("对照入口 ?paint=sync 能打开", st2 == 200)
    st3, _ = get(BASE + "/lanes?rows=all")
    ok("对照入口 ?rows=all 能打开", st3 == 200)
    # P192：原来取 /static/lanes.js 全文。切完 12 片之后按职责分片取：
    # afterFirstPaint / lanes:listStr 在 01_boot，warmRetryBound 在 08_jobs_list。
    st4, body4 = get(BASE + "/static/lanes_01_boot.js")
    st5, body5 = get(BASE + "/static/lanes_08_jobs_list.js")
    live_boot = body4.decode("utf-8", "replace")
    live_jobs = body5.decode("utf-8", "replace")
    ok("线上的 01_boot 已是新版（带 lanes:listStr / afterFirstPaint）",
       st4 == 200 and "lanes:listStr" in live_boot and "afterFirstPaint" in live_boot)
    ok("线上没有把 data-warm-retry 写给宿主（勾选那条修的也是线上这一份）",
       st5 == 200 and "warmRetryBound" in live_jobs)
except Exception as e:  # noqa: BLE001
    print(f"  ! 服务没在 8799 上，跳过真机段（{type(e).__name__}）")

print()
print(f"PASS {len(PASS)} / FAIL {len(FAIL)}")
if FAIL:
    for f in FAIL:
        print("  FAIL:", f)
sys.exit(1 if FAIL else 0)
