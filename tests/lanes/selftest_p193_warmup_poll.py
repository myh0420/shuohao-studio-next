# -*- coding: utf-8 -*-
"""P193 单测：启动预热那一格，不能一直挂着「正在预热…」。

## 起因

真机上页面顶部那条 sysstrip 一直显示「正在预热…」，而服务端 `/api/lanes` 早就回了
`state: "done"`（14287.9ms，23:31:24 完成）。根因不在预热本身，在前端**只画一次**：
首屏那次 `/api/lanes` 如果撞在预热还没跑完的时刻（开着页面等冷启最常见），
前端就把 running 那句画上去，而预热跑完**不会主动通知页面** —— 于是这句话挂到
用户手动刷新为止。P192 之前也这样，只是没人盯那么久。

## 修法与这个测试盯的四件事

1. **服务端**要有一条极轻的单格接口 `/api/lanes/warmup`（不读盘、不扫目录），
   页面轮询它不产生任何副作用成本。
2. **前端** running 分支必须**起轮询**，done / fail / idle 分支必须**停轮询** ——
   只加接口不停止，等于每开一次页面留一个 1.5 秒的定时器。
3. 轮询**自限**：60 秒（40 次）还没结论要明说「还在预热」，不能又一个假状态挂到底。
4. **真服务**上这条接口真的活着，且回得够小（< 2KB）。

跑法：python tests/lanes/selftest_p193_warmup_poll.py
"""
import json
import os
import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for _p in (str(ROOT / "webapp"), str(ROOT / "scripts"), str(ROOT / "webapp" / "lanes"),
           str(ROOT / "tests" / "lanes")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
from _src import src_of  # noqa: E402  P192：lanes.js 已切成 12 片
sys.path.insert(0, str(ROOT / "tests"))
from _fixtures import skip_if  # noqa: E402  P192：缺前置就 SKIP，别报假红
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
MIXIN = (ROOT / "webapp" / "handlers_lanes" / "mixins_lanes.py").read_text(encoding="utf-8")
JS = src_of("static/lanes.js")

print("[1] 服务端：一条极轻的单格接口")
ok("路由表里有 /api/lanes/warmup",
   "'/api/lanes/warmup', '_h_get_lanes_warmup'" in SERVER)
ok("mixin 里有 handler 本体",
   "def _h_get_lanes_warmup(self, ctx)" in MIXIN, "方法名与路由表对不上")
ok("handler 读的是 boot.warm_state()（同一份内存状态，不另算）",
   "warm_state()" in MIXIN and "from lanes import boot as _bmod" in MIXIN)
ok("读不到就退回 idle，不 500（页面不该因为这一格挂掉）",
   '"state": "idle"' in MIXIN)
# 轻：不许在这条 handler 里碰盘。handler 段单独切出来看，避免误伤同文件别的方法。
seg = MIXIN.split("def _h_get_lanes_warmup(self, ctx):", 1)[1].split("\n    def ", 1)[0]
ok("handler 里没有 open( / read_text / glob（必须不读盘）",
   not re.search(r"\bopen\(|read_text\(|\bglob\(", seg), "轻接口就该只抄内存")
ok("handler 直接 _send_json，不拼别的字段",
   "self._send_json(st)" in seg)

print("[2] 前端：没到终态就一直追，到终态才停")
ok("有 startWarmPoll / stopWarmPoll / paintWarm 三个函数",
   all(s in JS for s in ("function startWarmPoll()", "function stopWarmPoll()",
                         "function paintWarm(w)")))
ok("轮询打的正是新接口", "/api/lanes/warmup" in JS)
ok("轮询有次数上限常量（自限，不许无限挂）",
   re.search(r"const WARM_POLL_MAX = \d+", JS) is not None)
ok("上限按 60 秒折算（1.5s × 40）",
   re.search(r"const WARM_POLL_MS = (\d+);", JS).group(1) == "1500"
   and re.search(r"const WARM_POLL_MAX = (\d+);", JS).group(1) == "40")
ok("重复调用 startWarmPoll 不会叠第二个定时器",
   "if (warmPollTimer) return;" in JS, "叠了就会越开越多，关页面才停")
# P194：轮询从"自己 setInterval"收成通用 pollUntil，断言随实现换形态（语义同一条：
# 轮询回调里只能用"只画"的 paintWarm，不能回调 warmLine，否则 60 秒预算会被清零）。
ok("轮询里用 paintWarm 重画（而不是回调 warmLine）",
   "paintWarm(w);" in JS.split("warmPollTimer = pollUntil(", 1)[1],
   "回调里再走 warmLine 会把 60 秒预算清零")
# warmLine 的收尾必须在**任何状态**都追，只在终态才停。
# 注意：全文里 "if (st === 'done') {" 先出现在**列表行状态渲染**那一带，
# 所以必须先把范围收到 warmLine 函数体内再切分支，否则测的是一段别人的代码。
WARMLINE = JS.split("function warmLine(w) {", 1)[1] if "function warmLine(w) {" in JS else ""
ok("warmLine 到终态才停轮询",
   re.search(r"if \(st === 'done' \|\| st === 'fail'\) stopWarmPoll\(\);", WARMLINE) is not None,
   "没这行就是本批那个 bug 原样复现")
ok("warmLine 其余状态（含 idle）都起轮询",
   re.search(r"^\s*else startWarmPoll\(\);", WARMLINE, re.M) is not None,
   "idle 不追的话，服务刚起那几百毫秒会把页面钉在「没预热」")
# P194：签名从"只记 state"扩成"state|step|wait"，因为 running 期间步进也要重画。
ok("warmLine 把当前状态记给轮询用（变了才重画）",
   "warmLastState = warmSig(w);" in WARMLINE)
ok("paintWarm 的 done 分支带语音/图板两笔（页面能说清钱花在哪）",
   "voice_ms" in JS and "render_ms" in JS)
ok("超时后有明说，不再假装还在正常预热",
   "预热还没结论" in JS and "logs/warmup.log" in JS)
ok("定时器句柄与上次状态都是模块级变量",
   re.search(r"^let warmPollTimer = 0;", JS, re.M) is not None
   and re.search(r"^let warmLastState = '';", JS, re.M) is not None)

print("[3] 真服务：这条接口活着，且回得够小")
URL = "http://127.0.0.1:8799/api/lanes/warmup"
try:
    with urllib.request.urlopen(URL, timeout=8) as r:
        raw = r.read()
        code = r.status
except Exception as e:                                    # noqa: BLE001
    skip_if(True, "服务没在 8799 上跑（%s）—— 真机端到端留给报告里的实测一节" % str(e)[:60])
    raw, code = b"", 0
if raw:
    ok("HTTP 200", code == 200, f"code={code}")
    try:
        d = json.loads(raw.decode("utf-8"))
    except Exception as e:                                # noqa: BLE001
        d = {}
        ok("返回是 JSON", False, str(e)[:80])
    if d:
        ok("带 state 字段", "state" in d, str(d)[:120])
        ok("state 是四个已知值之一",
           d.get("state") in ("idle", "running", "done", "fail"), str(d.get("state")))
        ok("够轻（< 2KB，不夹 items）", len(raw) < 2048, f"{len(raw)} 字节")
        ok("没有 items 字段（它是单格，不是列表）", "items" not in d)
        if d.get("state") == "done":
            ok("done 时带 ms/at（页面能直接画「✓ 已完成 …ms」）",
               "ms" in d and "at" in d)

print()
if FAIL:
    print(f"PASS {len(PASS)} / FAIL {len(FAIL)}")
    for f in FAIL:
        print("  ! " + f)
    sys.exit(1)
print(f"ALL PASS {len(PASS)}")
