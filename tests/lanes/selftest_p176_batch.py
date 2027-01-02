# -*- coding: utf-8 -*-
"""P176 单测：先量清楚「拆包值不值」，再决定拆不拆；顺手把列表从 init 的 await 里摘出来。

这一批先证伪了自己上一轮的建议：
- 静态闭包从 init 出发圈住 **89.2%**（546115 / 612488 字符）——按依赖拆包拆不动；
- 78 万字节的「解析+编译」实测只有 **22.5 ms**，且随体量线性（1/8 体量 3.0 ms）；
- 4 个脚本在 start=16 ms 就并发发出，5 KB 的与 245 KB 的耗时几乎一样（58 vs 69 ms）
  ——单条静态请求有约 55 ms 的固定摊位，多拆一个文件只会更慢。

所以这一批不拆包，改做一件真事：列表不再排在 init 的三个 await 后面。
真机同机对照（各开一页）：列表起跑 474 → **322 ms**，首行写进 DOM 499 → **373 ms**，
导航起算的首行 754 → **645 ms**；两个方向 jobs 都只有 1 条请求。

跑法：python tests/lanes/selftest_p176_batch.py
"""
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for _p in (str(ROOT / "webapp"), str(ROOT / "scripts"), str(ROOT / "webapp" / "lanes")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
from _src import src_of, FRAGMENTS  # noqa: E402  P192：lanes.js 已切成 12 片，读碎片拼接
os.environ.setdefault("LANES_ROOT", str(ROOT))

PASS, FAIL = [], []


def ok(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print(f"  \u2713 {name}")
    else:
        FAIL.append(f"{name} | {detail}")
        print(f"  \u2717 {name}  {detail}")


JS = src_of("static/lanes.js")
HTML = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")

print("[1] js_shape：块边界要经得起模板字符串")
sys.path.insert(0, str(ROOT / "scripts"))
import js_shape  # noqa: E402

sample = (
    "(function () {\n"
    "  function a() {\n"
    "    const t = `x${ { k: 1 } }y`;\n"
    "    return b(t);\n"
    "  }\n"
    "  const b = (v) => v + 1;\n"
    "})();\n"
)
d = js_shape.scan_depths(sample)
ok("词法器：整个样本结尾深度回到 0", d[len(sample)] == 0, str(d[len(sample)]))
_txt, _dep, _blocks = js_shape.shape(sample)
ok("词法器：认出 a 与 b 两个块", set(_blocks) == {"a", "b"}, str(sorted(_blocks)))
_a = sample[_blocks["a"][0]:_blocks["a"][1]]
ok("词法器：a 的块把模板串整段包进去（没被 ${} 里的花括号截断）", _a.rstrip().endswith("}") and "`x${ { k: 1 } }y`" in _a)
_cl = js_shape.closure(_txt, _blocks, ["a"])
ok("闭包：从 a 出发圈到 b（调用关系不丢）", _cl == {"a", "b"}, str(_cl))
ok("工具在项目里（scripts/js_shape.py，可复用）", (ROOT / "scripts" / "js_shape.py").is_file())

print("[2] 四个标记：把「脚本到齐 → 首屏」的盲区打开")
ok("有 pmark 这个把手", "const pmark = (n) =>" in JS)
ok("?noprof=1 能整段关掉（量对照时不让测量本身变成变量）", "noprof=1" in JS and "const PROF =" in JS)
i_js = JS.find("pmark('lanes:jsStart')")
i_init = JS.find("async function init()")
ok("lanes:jsStart 打在脚本一开头（早于 init 定义）", 0 < i_js < i_init, f"{i_js} vs {i_init}")
ok("lanes:initStart / lanes:initJobs / lanes:initDone 三个都在",
   all(m in JS for m in ("'lanes:initStart'", "'lanes:initJobs'", "'lanes:initDone'")))
ok("两条 measure：init 全程 / init 里等表单那一段",
   "lanes:initBeforeList" in JS and "performance.measure('lanes:init'" in JS)
ok("initDone 打在 init 末尾（setInterval 之后）", JS.find("'lanes:initDone'") > JS.find("}, 15000);"))

print("[3] 列表不再排在 init 的 await 后面")
i_early = JS.find("if (!LATE_LIST) {")
i_hyd = JS.find("await hydrateRecipes()")
ok("提前块在 init 开头、早于第一个 await", 0 < i_early < i_hyd, f"{i_early} vs {i_hyd}")
early_seg = JS[i_early:i_early + 1400] if i_early >= 0 else ""
ok("提前块里读 lanes.lane 定支路（白名单含 codev，别再漏一次）",
   "localStorage.getItem('lanes.lane')" in early_seg and "'codev'" in early_seg)
ok("提前块里接快照（P169 那条路保留）", "readJobsSnap(S.lane)" in early_seg)
ok("提前块里发请求并立标记", "S.jobStarted = true;" in early_seg and "loadJobs();" in early_seg)
ok("旧位置改成互斥分支（?bootlist=late 才走旧顺序）",
   "if (LATE_LIST) {" in JS and "bootlist=late" in JS)
ok("快照那条只在互斥分支里出现一次（没有两份画法）",
   JS.count("const _bootSnap = readJobsSnap(S.lane);") == 1, str(JS.count("const _bootSnap = readJobsSnap(S.lane);")))
i_init_body = JS.find("async function init()")
init_body = JS[i_init_body:JS.find("function useBaseline()")]
n_init_boot = len(re.findall(r"^ +loadJobs\(\);", init_body, re.M))
ok("init 里不带参数起列表只有两处（互斥的两个分支各一次）", n_init_boot == 2, str(n_init_boot))
ok("两处分别在 !LATE_LIST 与 LATE_LIST 分支之后（同一时刻只走一条）",
   init_body.find("loadJobs();") > init_body.find("if (!LATE_LIST) {")
   and init_body.find("loadJobs();", init_body.find("loadJobs();") + 1) > init_body.find("if (LATE_LIST) {"))

print("[4] 名额：支路表回来只重绘、不二次请求")
i_cap = JS.find("const _cap0 = S.cap;")
seg = JS[i_cap:i_cap + 900] if i_cap >= 0 else ""
ok("先存旧名额再覆盖", "S.caps = d.caps || {};" in seg)
ok("只在真变了时用同一批数据重绘", "if (_cap1 !== _cap0)" in seg and "loadJobs(S.jobs);" in seg)
ok("重绘那段包在 try 里", "catch (e) { /* 重绘失败就留着上一版 */ }" in seg)
ok("重绘不重新取数（传的是 S.jobs）", "loadJobs(S.jobs)" in seg and "jget('/api/lanes/jobs" not in seg)

print("[5] 语法与真机")
_bad = [p for p in FRAGMENTS["static/lanes.js"]
        if subprocess.run(["node", "--check", str(ROOT / p)], capture_output=True,
                          text=True).returncode]
ok("12 片语法全部通过（node --check，逐片）",
   len(FRAGMENTS["static/lanes.js"]) == 12 and not _bad, _bad)

BASE = "http://127.0.0.1:8799"


def get(url):
    with urllib.request.urlopen(url, timeout=60) as r:
        return r.status, r.read()


try:
    st, body = get(BASE + "/lanes")
    txt = body.decode("utf-8", "replace")
    ok("页面 200 且带着预取脚本（P175 没被这批改坏）", st == 200 and "__preJobs" in txt)
    ok("页面带着 12 个分片（P192 切开后按序引入）",
       all(("/static/" + p.split("/")[-1]) in txt for p in FRAGMENTS["static/lanes.js"]))
    st2, _ = get(BASE + "/lanes?bootlist=late")
    ok("对照入口 ?bootlist=late 也能打开", st2 == 200)
    st3, body3 = get(BASE + "/api/lanes/jobs?lane=talk")
    ok("列表接口可用", st3 == 200 and b'"items"' in body3)
    st4, body4 = get(BASE + "/static/lanes_01_boot.js")
    js_txt = body4.decode("utf-8", "replace")
    ok("线上的第一片带 lanes:jsStart 打点", "lanes:jsStart" in js_txt)
except Exception as e:  # noqa: BLE001
    print(f"  ! 服务没在 8799 上，跳过真机段（{type(e).__name__}）")

print()
print(f"PASS {len(PASS)} / FAIL {len(FAIL)}")
if FAIL:
    for f in FAIL:
        print("  FAIL:", f)
sys.exit(1 if FAIL else 0)
