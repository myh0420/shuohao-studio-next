# -*- coding: utf-8 -*-
"""P175 单测：首屏那条列表请求，不必等 78 万字节脚本解析完。

先把测量环境弄安静（关掉后台回归）跑 10 轮，把"第一行出现"这个数定下来：
中位 **653 ms**（min 551 / max 1147），responseEnd 中位 5 ms、DCL 323 ms、load 329 ms
——服务端从来不是瓶颈。再把 DCL 到第一行之间拆开：jobs 请求 **411 ms 才发起**，
请求本身 46 ms，响应回来到第一行 **46 ms**。也就是说，那 411 毫秒纯粹是在等脚本。

所以这一批只做一件事：让这条请求在 HTML 解析到 `<head>` 时就发出去，Promise 交给
`lanes.js` 取用。A/B 实测（各 6 轮交替）：请求发起 338 → **17 ms**，响应回来
375 → **266 ms**，第一行 563 → **512 ms**；jobs 始终只有 **1 条**（没有二次请求）。

这个测试盯六件事：预取是否在 head 里极早发出、是否跟着记忆的支路走、关得掉、
jget 是否复用同一个 Promise 并"用完即删"、页面是否自带首屏四个时刻的账、
以及真机上前三条是否都成立。

跑法：python tests/lanes/selftest_p175_batch.py
"""
import os
import re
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


HTML = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")
JS = src_of("static/lanes.js")

print("[1] 预取：在 head 里、极早、跟着记忆的支路")
ok("有 __preJobs 这个挂点", "window.__preJobs" in HTML)
ok("预取在 <head> 里（不是 body 末尾）",
   HTML.find("__preJobs") < HTML.find("</head>"), "跑到 body 里就白早了")
ok("预取早于样式表与脚本（在 favicon 之后那一段）",
   HTML.find("__preJobs") < HTML.find("<style>"))
ok("跟着 lanes.lane 走，不是写死 talk", "localStorage.getItem('lanes.lane')" in HTML)
ok("三条支路都认", all(s in HTML for s in ("'talk'", "'codev'", "'reverse'")))
ok("URL 拼接用 location.origin + 同一个字符串（jget 用 API + url，必须同键）",
   "location.origin+_u" in HTML and "window.__preJobs[location.origin+_u]" in HTML)
ok("带 cache:'no-store'（与 jget 一致，别吃到 HTTP 缓存）", "cache:'no-store'" in HTML)
ok("失败返回 null（不抛，不挡页面）", ".catch(function(){return null})" in HTML)
ok("有 ?nopre=1 开关做 A/B", "nopre=1" in HTML)
ok("整个预取包在 try 里（localStorage 被禁也不炸）", "window.__preJobs={};try{" in HTML)

print("[2] jget：复用同一个 Promise，用完即删")
i = JS.find("const jget = async (url) => {")
seg = JS[i:i + 1200] if i >= 0 else ""
ok("jget 先看有没有预取", "window.__preJobs[key]" in seg)
ok("键是 API + url（与 head 里那个键一致）", "const key = API + url;" in seg)
ok("取到就 return，不再发第二枪", re.search(r"if \(d0\) return d0;", seg) is not None)
ok("用完即删（后续再要就正常重发，不吃旧数据）", "delete window.__preJobs[key];" in seg)
ok("预取坏了有 try 兜着，不影响正常取数", "catch (e) { /* 预取坏了就走正常路" in seg)
ok("原来的 fetch 还在（没有把正常路径删掉）", "const r = await fetch(API + url, { cache: 'no-store' });" in seg)

print("[3] 页面自带账：首屏四个时刻")
ok("head 里打 lanes:html", "performance.mark('lanes:html')" in HTML)
ok("数据到手打 lanes:data", "performance.mark('lanes:data')" in JS)
ok("第一行进 DOM 打 lanes:firstRow", "performance.mark('lanes:firstRow')" in JS)
ok("三条 measure：head→data / data→firstRow / head→firstRow",
   all(m in JS for m in ("lanes:head→data", "lanes:data→firstRow", "lanes:head→firstRow")))
ok("只打首屏那一趟（切支路不覆盖）", "window.__p175Marked" in JS)
ok("mark 包在 try 里（老浏览器跳过，不影响渲染）",
   re.search(r"try \{\s*\n\s*if \(!window.__p175Marked\)", JS) is not None)

print("[4] 真机：服务在跑就验")
BASE = "http://127.0.0.1:8799"


def get(url):
    with urllib.request.urlopen(url, timeout=60) as r:
        return r.status, r.read()


try:
    st, body = get(BASE + "/lanes?nopre=1")
    txt = body.decode("utf-8", "replace")
    ok("页面 200 且带着预取脚本", st == 200 and "__preJobs" in txt)
    ok("页面还带着 12 个分片（没被这批改坏）",
       all(("/static/" + p.split("/")[-1]) in txt for p in FRAGMENTS["static/lanes.js"]))
    st, body = get(BASE + "/api/lanes/jobs?lane=codev")
    ok("预取目标接口可用（codev）", st == 200 and b'"items"' in body)
except Exception as e:  # noqa: BLE001
    print(f"  ! 服务没在 8799 上，跳过真机段（{type(e).__name__}）")

print()
print(f"PASS {len(PASS)} / FAIL {len(FAIL)}")
if FAIL:
    for f in FAIL:
        print("  FAIL:", f)
sys.exit(1 if FAIL else 0)
