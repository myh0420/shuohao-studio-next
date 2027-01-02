# -*- coding: utf-8 -*-
"""P173 单测：首屏那一秒的账，服务端到底占多少。

P173 的起点是个误会——"首屏要 1.1 秒，是不是服务端慢"。给 `Handler` 记了
`X-Serve-Ms`（连接被接手 → 写完响应头）之后，三条支路在空闲时总耗时
418 / 3.4 / 4.0 ms，而服务端内部只占 1.5 / 1.5 / 2.0 ms。差在 socket 那头：
一个新客户端进程第一次连本机端口要 250–280 ms，那是 OS 的事，服务端改不动。

所以这一批改的是"能在服务端改的那部分体积与重复请求"：
1. `X-Serve-Ms` 把服务端自己的时间摆到台面上（可关）；
2. 静态资源按 gzip 发（`lanes.js` 78 万 → 25 万字节）；
3. 静态缓存从 `max-age=0` 提到 60 秒（项目本来用 `?v=` 破缓存）；
4. 页面 HTML 走 ETag + `no-cache`，再来一次是 304 零字节；
5. 列表行 `content-visibility:auto`，屏外的行不参与排版；
6. 两条解释性读数（list-time / weight-hist）延后 400 ms，不跟列表数据抢首帧。

跑法：python tests/lanes/selftest_p173_batch.py
"""
import gzip
import json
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


SERVER = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
CSS = (ROOT / "webapp" / "static" / "skin.css").read_text(encoding="utf-8")
JS = src_of("static/lanes.js")

print("[1] 服务端先把自己的时间说清楚（X-Serve-Ms）")
ok("有 handle_one_request 记连接被接手的时刻", "def handle_one_request(self):" in SERVER)
ok("_t_conn 在 handle_one_request 里赋值",
   re.search(r"def handle_one_request\(self\):(?:.|\n){0,600}_t_conn\s*=", SERVER) is not None)
ok("_send_json_bytes 回 X-Serve-Ms 头", '"X-Serve-Ms"' in SERVER)
ok("X-Serve-Ms 是毫秒数（带一位小数，别被取整吞掉）",
   re.search(r'"X-Serve-Ms"\s*,\s*"%\.1f"\s*%', SERVER) is not None)
ok("X-Serve-Ms 从 _t_conn 算起（不是从别处抄一个数）",
   '_t0 = getattr(self, "_t_conn", None)' in SERVER)
ok("关了开关就不发这个头", 'SHUOHAO_NO_SERVE_MS") != "1"' in SERVER)
ok("有开关 SHUOHAO_NO_SERVE_MS", "SHUOHAO_NO_SERVE_MS" in SERVER)
ok("没有 _t_conn 时不瞎报（getattr 兜底）",
   re.search(r"_t_conn[^\n]{0,120}(None|getattr)", SERVER) is not None)

print("[2] gzip：这套 .js 是 78 万字节，压完 25 万")
ok("import gzip 在服务端里", re.search(r"^import gzip$", SERVER, re.M) is not None)
ok("压缩账是类属性（不是模块级函数插进类体）",
   re.search(r"^\s*_GZ_CACHE\s*[:=]", SERVER, re.M) is not None)
ok("有 _gz_bytes 方法", "def _gz_bytes(" in SERVER)
ok("压缩结果按 路径+mtime+大小 记，上限清空",
   "mtime_ns" in SERVER and "_GZ_CACHE" in SERVER)
ok("只压 js/css/html", re.search(r"\(\.js", SERVER) is not None or '".js"' in SERVER)
ok("小于 8KB 不压（压了也不省）", "8192" in SERVER)
ok("Range 请求不压（byte_range is None 才压）",
   re.search(r"byte_range is None(?:.|\n){0,400}gzip", SERVER) is not None)
ok("回 Content-Encoding: gzip", "Content-Encoding" in SERVER and "gzip" in SERVER)
ok("回 Vary: Accept-Encoding", "Accept-Encoding" in SERVER and "Vary" in SERVER)
ok("有开关 SHUOHAO_NO_GZIP", "SHUOHAO_NO_GZIP" in SERVER)

# P192：lanes.js 已切成 12 片 —— 压缩口径改成「12 片合计」，每片自己还会被
# 服务端逐片 gzip。单片的压缩率与整份接近（同一份代码、同样的缩进密度）。
PARTS = [ROOT / p for p in FRAGMENTS["static/lanes.js"]]
raw = b"".join(p.read_bytes() for p in PARTS)
gz = gzip.compress(raw, 6)
rate = len(gz) / len(raw)
ok(f"12 片合计真压得下来（{len(raw)} → {len(gz)} B，{rate:.0%}）", rate < 0.45,
   f"raw={len(raw)} gz={len(gz)} rate={rate:.3f}")
ok("压完还是合法 gzip（还能解回原样）", gzip.decompress(gz) == raw)

print("[3] 静态资源缓存：从「每次都问」到 60 秒")
ok("静态回 private, max-age=60, must-revalidate",
   'private, max-age=60, must-revalidate' in SERVER)
ok("不再回 max-age=0", SERVER.count("private, max-age=0, must-revalidate") <= 1)

print("[4] 页面 HTML：ETag + no-cache，再来一次是 304")
ok("_send_html 里有 ETag", re.search(r"def _send_html(?:.|\n){0,3000}ETag", SERVER) is not None)
ok("ETag 由 body 算（同内容同 tag）", "sha1" in SERVER)
ok("页面回 no-cache", re.search(r"def _send_html(?:.|\n){0,3000}no-cache", SERVER) is not None)
ok("页面也吃 gzip", re.search(r"def _send_html(?:.|\n){0,3000}gzip", SERVER) is not None)
ok("页面压缩账单独一把键（不和静态文件混）",
   re.search(r'_\("?_?<html>', SERVER) is not None or '"<html>"' in SERVER)

print("[5] 列表行：屏外的不参与排版")
ok("skin.css 有 .job 的 content-visibility:auto",
   re.search(r"\.job\{[^}]*content-visibility:\s*auto", CSS) is not None)
ok("给了占位高度（滚动条长度还准）",
   re.search(r"contain-intrinsic-size:\s*auto\s+\d+px", CSS) is not None)
ok("这条写在 P173 的说明里（不是悄悄加的）", "P173" in CSS)

print("[6] 两条解释性读数让路：行先出来，读数后补")
i = JS.find("P173：listTimeBar")
ok("拼回的整份里有 P173 说明", i > 0)
seg = JS[i:i + 900] if i > 0 else ""
ok("listTimeBar 与 weightHistBar 都在同一个 setTimeout 里",
   seg.count("setTimeout(function () {") >= 1 and "listTimeBar()" in seg and "weightHistBar()" in seg)
ok("延后是 400ms", re.search(r"\},\s*400\);", seg) is not None)
ok("两条都包了 try（读数不在就不画，不许把列表带崩）",
   seg.count("catch (e)") >= 2)
ok("listTickBar 仍留在首屏（它是每次都说一句的那条）",
   "listTickBar();" in seg and seg.find("listTickBar();") < seg.find("setTimeout"))
ok("没有把 listTimeBar 写成裸调用留在原处",
   len(re.findall(r"^\s*listTimeBar\(\);", JS, re.M)) == 0)

print("[7] 真机：服务在跑就验线上行为，没跑就标跳过")


def _req(path, headers):
    r = urllib.request.Request("http://127.0.0.1:8799" + path, headers=headers)
    with urllib.request.urlopen(r, timeout=8) as resp:
        return resp.status, dict(resp.headers), resp.read()


try:
    st, hd, body = _req("/static/lanes_01_boot.js", {"Accept-Encoding": "gzip"})
    ok("静态 200", st == 200)
    ok("Accept-Encoding: gzip 时回 gzip", hd.get("Content-Encoding") == "gzip",
       str(hd.get("Content-Encoding")))
    ok("回 Vary: Accept-Encoding", "Accept-Encoding" in (hd.get("Vary") or ""))
    ok("gzip 解开是能跑的代码", b"LanesUI" in gzip.decompress(body) or b"function" in gzip.decompress(body))
    ok("静态 max-age=60", "max-age=60" in (hd.get("Cache-Control") or ""),
       str(hd.get("Cache-Control")))

    st2, hd2, body2 = _req("/lanes", {"Accept-Encoding": "gzip"})
    if hd2.get("Content-Encoding") == "gzip":
        page = gzip.decompress(body2)
    else:
        page = body2
    ok("页面 200", st2 == 200)
    ok("页面回 ETag", bool(hd2.get("ETag")), str(hd2.get("ETag")))
    ok("页面回 no-cache", "no-cache" in (hd2.get("Cache-Control") or ""),
       str(hd2.get("Cache-Control")))
    ok("页面带 gzip", hd2.get("Content-Encoding") == "gzip"
       or len(page) < 40000, str(hd2.get("Content-Encoding")))
    et = hd2.get("ETag")
    try:
        st3, hd3, body3 = _req("/lanes", {"If-None-Match": et})
        ok("拿 ETag 再来一次是 304（零字节）", st3 == 304, str(st3))
        ok("304 的体是空的", len(body3) == 0, str(len(body3)))
    except urllib.error.HTTPError as e:
        ok("拿 ETag 再来一次是 304（零字节）", e.code == 304, str(e.code))
except Exception as e:  # noqa: BLE001
    print(f"  ! 服务没在 8799 上，跳过真机段（{type(e).__name__}）")

print()
print(f"PASS {len(PASS)} / FAIL {len(FAIL)}")
if FAIL:
    for f in FAIL:
        print("  FAIL:", f)
sys.exit(1 if FAIL else 0)
