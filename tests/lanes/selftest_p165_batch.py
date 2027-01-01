# -*- coding: utf-8 -*-
"""P165 单测：启动体验（骨架 / 直探活 / 审计后台化 / 首屏快照）。

四个要点，各对应本批一个真问题：

1. **探活的超时要覆盖建连**：`http.get` 的 `req.setTimeout()` 只在 socket 有活动时算，
   服务端口 listen 了但还没 accept 时会一直挂着（本机实测一次 /api/ping 17.48 秒，
   同一接口 curl 89 ms）。改成 net 自己发请求、外层一个定时器兜全过程。
2. **不该挡路的别挡在关键路径上**：`findListenerPid`（netstat 3.46 秒）只用日志需要，
   `cfg_audit.audit()`（3.31–3.44 秒）只是对账——两者以前都在 serve_forever / loadApp 之前。
3. **首屏要有内容感**：启动页从一张纯文字卡改成同款骨架（侧栏/四张卡/列表行/进度），
   底色也从亮白改深空（首帧要 1–3.5 秒，之前那段时间就是一片白）。
4. **统计卡先画上次的快照**：`/api/jobs` 要 0.2–2.7 秒，等它回来才画就是四张空卡。

跑法：python tests/lanes/selftest_p165_batch.py
"""
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for p in (str(ROOT / "scripts"), str(ROOT / "webapp")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.environ.setdefault("LANES_ROOT", str(ROOT))

PASS, FAIL = [], []


def ok(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print(f"  \u2713 {name}")
    else:
        FAIL.append(f"{name} | {detail}")
        print(f"  \u2717 {name}  {detail}")


MAIN = (ROOT / "webapp" / "electron" / "main.js").read_text(encoding="utf-8")
SRV = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
CFG = (ROOT / "webapp" / "static" / "config.js").read_text(encoding="utf-8")
LANES_HTML = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")
BOOT_JS = (ROOT / "webapp" / "static" / "boot.js").read_text(encoding="utf-8")


print("[1] 探活改成直连，超时覆盖建连")
ch = MAIN[MAIN.index("function checkHealth"):]
ch = ch[:ch.index("\n}\n") + 3]
ok("用 net.connect 直探端口", "net.connect({ host: '127.0.0.1', port: PORT })" in ch)
ok("不再用 http.get 打 ping", "http.get(" not in ch, ch[:200])
ok("外层定时器兜全过程", "setTimeout(() => finish(false), timeoutMs)" in ch)
ok("只认 HTTP 200 状态行", r"^HTTP\/1\.[01] 200" in ch)
ok("头部 require 了 net", re.search(r"const net = require\('net'\);", MAIN) is not None)

print("[2] 不挡关键路径")
ok("findListenerPid 不再 await 在 loadApp 前",
   "reusedServerPid = await findListenerPid" not in MAIN,
   "仍阻塞主页面切换")
ok("改成 then 补日志", "findListenerPid(PORT).then((pid) =>" in MAIN)
i_bind = SRV.index('_slap("bind")')
i_serve = SRV.index("server.serve_forever()")
mid = SRV[i_bind:i_serve]
# 注意：_cfg_audit_bg 的函数体也落在这段文本里，所以不能简单搜 "_cfa.audit("；
# 真正要禁的是「主路径直接打印对账结果」这一句（它是以前卡 3.3 秒的那行）。
ok("serve_forever 前不再直接打印对账",
   'print("   " + _cfa.line(_cfa.audit(' not in mid,
   "审计结果仍在主路径上同步打印")
ok("审计挪进后台线程", "def _cfg_audit_bg()" in SRV and 'name="cfg-audit"' in SRV)
ok("后台审计结果落盘", '"cfg-audit.json"' in SRV)
ok("留了关掉的开关", 'SHUOHAO_NO_CFG_AUDIT' in SRV)
ok("启动账标注 deferred", '"deferred"' in SRV)

print("[3] 启动页是同款骨架")
m = re.search(r"const STARTUP_HTML = `([\s\S]*?)`;", MAIN)
ok("能抽出模板", m is not None)
if m:
    html = m.group(1)
    ok("四张统计卡骨架", html.count('class="card"') == 4, str(html.count('class="card"')))
    ok("列表行骨架", html.count('class="row"') == 5, str(html.count('class="row"')))
    ok("侧栏七项", html.count('<span class="dot"></span>') == 7, str(html.count('<span class="dot"></span>')))
    # default 那套由 :root 承担（骨架页不需要一条空的 data-skin="default" 规则）
    ok("八套皮肤变量都在（default 走 :root）",
       all(f'data-skin="{s}"' in html for s in
           ('amber', 'comic', 'console', 'ember', 'film', 'neon', 'paper'))
       and ':root{--bg:' in html)
    ok("页面自己数秒数", "setInterval(function(){" in html and "_bt=Date.now()" in html)
    ok("探活次数可外部更新", "window.__bootAtt" in html)
    ok("反引号没漏（模板里不许有）", html.count("`") == 0, str(html.count("`")))
ok("首帧底色改深空", "backgroundColor: '#0a0d12'" in MAIN)
ok("骨架最短展示可配", "SHUOHAO_BOOT_MIN_MS" in MAIN)
ok("最小展示默认 600ms", re.search(r"SHUOHAO_BOOT_MIN_MS \|\| '600'", MAIN) is not None)

print("[4] 首屏先画上次快照")
ok("有快照 key", "shuohao.stats.v1" in CFG)
ok("paint 定义", "function paintStatsSnapshot()" in CFG)
ok("save 定义", "function saveStatsSnapshot(" in CFG)
i_paint = CFG.index("paintStatsSnapshot();")
i_fetch = CFG.index("await fetch(jobsUrl('with_steps=1'))")
ok("先画后请（顺序对）", i_paint < i_fetch, f"paint@{i_paint} fetch@{i_fetch}")
# 认调用处（带分号），不是函数定义（定义本来就在 fetch 之前）
ok("请求回来才写快照",
   CFG.index("saveStatsSnapshot(total, done, running, error);") > i_fetch)
ok("boot.js 仍触发首屏", "loadDashboard();" in BOOT_JS)

print("[5] 支路页顶栏占位")
ok("laneTabs 有加载占位", 'id="laneTabs"><span class="lane-tab"' in LANES_HTML)

print("[6] 启动账真值（服务跑过才有）")
sj = ROOT / "logs" / "startup.json"
if sj.exists():
    st = json.loads(sj.read_text(encoding="utf-8"))
    ok("startup.json 有 deferred", st.get("deferred") == ["cfg_audit"], str(st.get("deferred")))
    parts = sum(v or 0 for v in (st.get("parts") or {}).values())
    total = st.get("total_ms") or 0
    ok("分段账与 total 对得上（缺口 < 500ms）", abs(total - parts) < 500,
       f"parts={parts:.0f} total={total:.0f}")
else:
    print("  （没有 logs/startup.json，跳过——先用 --port 起一次服务再跑本项）")

print()
print(f"P165 单测：{len(PASS)} 过 / {len(FAIL)} 败")
if FAIL:
    for f in FAIL:
        print("  败：", f)
    sys.exit(1)
