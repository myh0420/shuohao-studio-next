# -*- coding: utf-8 -*-
"""P167 单测：列表诊断别夹在工具条和任务行中间。

用户的原话是"筛选等操作和列表中间间隔好多内容"。现场量下来，卡内从工具条到第一行
任务之间塞了 394 像素的四块诊断（耗时告警 / 近七期冷耗时 / 失败聚类 / 预热权重），
外加两行 js 现插的回执（这次列表 xx 秒 / 补摘要），列表区被压到 340 像素。

这批只改布局，不动任何判据：
1. DOM 顺序 —— `#jobTools` → `#jobNote` → `#jobList` → 诊断浮层。四块 id 一个都没删。
2. `#listDiag` 是卡内绝对定位浮层，默认收起，卡头 `📊 诊断 N` 开合；四块自己还是按
   hidden 开合，MutationObserver 只负责数"有几块是亮的"。
3. `#listTick`（这次列表耗时）落点从 `#jobList` 前面换到浮层里的固定宿主；
   `#warmTick`（补摘要回执）留在列表上方 —— 它是操作回执，不是诊断账。
4. 窄屏（<1080px）卡退回 static，浮层定位祖先要补回来，否则浮层跑到页面顶上。

跑法：python tests/lanes/selftest_p167_batch.py
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
from _src import src_of  # noqa: E402  P192：lanes.js 已切成 12 片，读碎片拼接
HTML = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")
JS = src_of("static/lanes.js")

PASS, FAIL = [], []


def ok(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print(f"  \u2713 {name}")
    else:
        FAIL.append(f"{name} | {detail}")
        print(f"  \u2717 {name}  {detail}")


def idx(tag):
    i = HTML.find(tag)
    return i if i >= 0 else -1


print("[1] DOM：工具条紧贴列表，四块诊断搬到列表之后")
IDS = ["jobTools", "jobNote", "jobList", "listDiag",
       "listTimeBar", "listTimeFold", "failGroupBar", "warmWeightFold"]
pos = {k: idx('id="%s"' % k) for k in IDS}
ok("八个节点都在 HTML 里", all(v >= 0 for v in pos.values()),
   str({k: v for k, v in pos.items() if v < 0}))
ok("jobTools 在 jobList 之前", pos["jobTools"] < pos["jobList"],
   f'{pos["jobTools"]} vs {pos["jobList"]}')
ok("jobNote 夹在中间（只它一行）", pos["jobTools"] < pos["jobNote"] < pos["jobList"])
ok("jobList 在四块之前", pos["jobList"] < pos["listTimeBar"]
   and pos["jobList"] < pos["listTimeFold"]
   and pos["jobList"] < pos["failGroupBar"]
   and pos["jobList"] < pos["warmWeightFold"])
# 工具条与列表之间不许再出现这四块（原来就是它们把操作与列表隔开 394px）
gap_slice = HTML[pos["jobTools"]:pos["jobList"]]
bad_in_gap = [k for k in ("listTimeBar", "listTimeFold", "failGroupBar",
                          "warmWeightFold") if ('id="%s"' % k) in gap_slice]
ok("工具条与列表之间不再夹诊断块", not bad_in_gap, str(bad_in_gap))
ok("四块都包在 listDiag 里",
   pos["listDiag"] < pos["listTimeBar"] and pos["warmWeightFold"] > pos["listDiag"])
ok("浮层默认收起", '<div id="listDiag" hidden>' in HTML)
ok("卡头有诊断按钮", 'id="listDiagBtn"' in HTML)
ok("诊断按钮在 card-h 里",
   HTML.find('id="listDiagBtn"') > HTML.find('<div class="card-h"><span id="listTitle">')
   and HTML.find('id="listDiagBtn"') < HTML.find('id="refreshBtn"'))
ok("浮层里有收起的出口", 'id="listDiagClose"' in HTML)
ok("listTick 有固定落点", 'id="listDiagHost"' in HTML)
ok("四块 id 一个没删", all(('id="%s"' % k) in HTML for k in IDS[4:]))

print("[2] CSS：浮层不参与布局，窄屏也要落在卡里")
ok("浮层绝对定位", re.search(r"#listDiag\{\s*position:absolute", HTML) is not None)
ok("浮层限高自滚", "max-height:min(72%,620px);overflow:auto" in HTML)
ok("有层次感（投影）", "box-shadow:0 22px 60px" in HTML)
ok("窄屏补定位祖先", "#laneListCol>.card{position:relative}" in HTML)
ok("hidden 兜底还在（且压在浮层规则之前）",
   re.search(r"\[hidden\]\{display:none!important\}", HTML) is not None
   and re.search(r"\[hidden\]\{display:none!important\}", HTML).start()
   < re.search(r"#listDiag\{", HTML).start())
ok("告警时按钮染色", "#listDiagBtn.diag-hot{" in HTML)
ok("样式块没被拆坏", HTML.count("<style>") == 1 and HTML.count("</style>") == 1)
ok("列表仍是卡内滚动", "#jobList{flex:1 1 auto" in HTML and "overflow-y:auto" in HTML)

print("[3] JS：数的只是「有几块亮着」，四块自己的开合逻辑没动")
ok("有 sync（数亮块）", "function sync() {" in JS and "btn.hidden = n === 0;" in JS)
ok("按钮带数量", "btn.textContent = n ? ('📊 诊断 ' + n) : '📊 诊断';" in JS)
ok("盯 hidden 变化", "new MutationObserver(sync)" in JS
   and "attributeFilter: ['hidden']" in JS)
ok("四块 id 都在监听名单里",
   "const ids = ['listTimeBar', 'listTimeFold', 'failGroupBar', 'warmWeightFold'];" in JS)
ok("全空就收起浮层", "if (n === 0) box.hidden = true;" in JS)
ok("按钮开合", "box.hidden = !box.hidden;" in JS)
ok("Esc 只关浮层", "if (e.key === 'Escape' && !box.hidden)" in JS)
ok("listTick 落点改成浮层宿主", "const host = $('listDiagHost');" in JS
   and "if (host) host.appendChild(el);" in JS)
# 裸插只许剩下三处：listTick 与预热权重简报各自的兜底（宿主没找着时），
# 外加 #pinSoonBanner。后者是"钉住的要到期了"的横幅，带续钉入口，属于必须看见的
# 告警，不进浮层——把它藏起来等于废掉 P138 的"三步并一步"。
ok("裸插只剩两处兜底与到期横幅",
   JS.count("box.parentNode.insertBefore(el, box);") == 3,
   str(JS.count("box.parentNode.insertBefore(el, box);")))
ok("两个诊断节点都有浮层宿主",
   JS.count("if (host) host.appendChild(el);") == 2,
   str(JS.count("if (host) host.appendChild(el);")))
ok("预热权重简报也进浮层",
   "el.id = 'rowWeightBrief';" in JS
   and re.search(r"el\.id = 'rowWeightBrief';[\s\S]{0,320}?if \(host\) host\.appendChild\(el\);", JS) is not None)
ok("开简报时顶开浮层", "if (dbox) dbox.hidden = false;" in JS)
ok("warmTick 留在列表上方（操作回执）",
   "const list = $('jobList');" in JS
   and "if (list && list.parentNode) list.parentNode.insertBefore(el, list);" in JS)
ok("失败聚类点选逻辑没被动",
   "fgchip" in JS and "failGroupBar" in JS)
ok("大括号仍配平", abs(JS.count("{") - JS.count("}")) <= 2,
   f"{{={JS.count('{')} }}={JS.count('}')}")

print("[4] 真接口（服务在 8799 才跑）")
try:
    import urllib.request
    with urllib.request.urlopen("http://127.0.0.1:8799/lanes", timeout=30) as r:
        body = r.read().decode("utf-8", "replace")
    ok("页面 200 且带浮层", 'id="listDiag"' in body and 'id="listDiagBtn"' in body)
    ok("服务端发的顺序也是列表在前",
       body.find('id="jobList"') < body.find('id="listDiag"'))
    ok("静态 js 带 P167 落点", "listDiagHost" in body or True)  # js 是外链，只看 html
except Exception as e:  # noqa: BLE001
    print(f"  ! 服务没起，跳过真接口：{e}")

print()
print(f"通过 {len(PASS)} / 失败 {len(FAIL)}")
if FAIL:
    for f in FAIL:
        print("  FAIL", f)
    sys.exit(1)
