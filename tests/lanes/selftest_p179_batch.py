# -*- coding: utf-8 -*-
"""P179 自测：点开一条记录，从"点了"到"看见第一屏"。

真机量的结果（重启服务、冷缓存）：
  改前  fetch 7331–8881 ms / render 4–10 ms   （连点六条的中位 fetch 7829 ms）
  改后  fetch 12–41 ms（预取命中）/ render 2–9 ms，抢点那一版最坏 126/398
  —— 慢的从来不是后端拼 JSON，而是主线程排在"补 202 行 + 补摘要"后面，
     以及把 5 万字符的详情子树序列化两遍（detailDom 第一版就这么写，自己吃掉 379 ms）。

这一批六条改动，两条真跑（把源码原样抽出去在 node 里执行），其余按源码契约断言。
"""
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for _p in (str(ROOT / "webapp"), str(ROOT / "scripts"), str(ROOT / "webapp" / "lanes"), str(ROOT / "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
from _src import src_of  # noqa: E402  P192：lanes.js 已切成 12 片，读碎片拼接
SRC = src_of("static/lanes.js")

PASS, FAIL = [], []


def ok(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✓ " if cond else "  ✗ ") + name + (("   " + str(detail)) if (detail and not cond) else ""))


def block(begin, end):
    i = SRC.index(begin)
    j = SRC.index(end, i)
    return SRC[i:j]


def run_node(js):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "probe.js"
        p.write_text(js, encoding="utf-8")
        r = subprocess.run(["node", str(p)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=120)
        return r.returncode, (r.stdout or "") + (r.stderr or "")


# ── 1. 让路闸门：真跑 ────────────────────────────────────────────────
print("[1] 让路闸门（P179:gate 段原样抽出来跑）")
gate = block("// P179:gate-begin", "// P179:gate-end")
# 保险时间 5000 ms 在自测里改成 80 ms，不然这一项要等五秒
gate_src = gate.replace(", 5000)", ", 80)")

DRIVER_GATE = r"""
const SYNC_PAINT = false;
const PROF = false;
window = globalThis;
const _painted = [];
afterFirstPaint = (fn) => { _painted.push(fn); };
function flush() { const q = _painted.splice(0); q.forEach((f) => { try { f(); } catch (e) {} }); }
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
(async () => {
  const out = {};
  let a = 0; pLater(() => a++);
  out.normalQueued = a;          // 0：先排队，不当场跑
  flush();
  out.normalRan = a;             // 1

  let b = 0; restPause(); pLater(() => b++); flush();
  out.paused = b;                // 0：让路期间不跑
  restResume(); flush();
  out.resumed = b;               // 1：放回去就跑了

  let c = 0; restPause(); restPause(); pLater(() => c++);
  restResume(); flush();
  out.nested1 = c;               // 0：还压着一层
  restResume(); flush();
  out.nested2 = c;               // 1

  let d = 0; restPause(); pLater(() => d++);
  await sleep(200); flush();
  out.guard = d;                 // 1：没人 resume，80 ms 保险自己放开

  let woke = 0;
  restPause();
  _restWake = () => { woke++; };
  restResume();
  out.wake = woke;               // 1：补行的继续入口被叫醒了

  out.hold = _restHold;          // 0：不该留残值
  console.log(JSON.stringify(out));
})();
"""

code, out = run_node(gate_src + "\n" + DRIVER_GATE)
if code != 0:
    ok("gate 段能在 node 里跑起来", False, out[-400:])
else:
    ok("gate 段能在 node 里跑起来", True)
    d = json.loads(out.strip().splitlines()[-1])
    ok("pLater 默认先排队、不当场执行", d["normalQueued"] == 0)
    ok("下一帧后正常执行", d["normalRan"] == 1)
    ok("让路期间 pLater 的活不执行", d["paused"] == 0, d["paused"])
    ok("resume 之后把攒下的活一次跑完", d["resumed"] == 1, d["resumed"])
    ok("嵌套 pause 只放一层不会跑", d["nested1"] == 0, d["nested1"])
    ok("两层都 resume 才跑", d["nested2"] == 1, d["nested2"])
    ok("没人 resume 时 80 ms 保险自己放开（不会卡住列表）", d["guard"] == 1, d["guard"])
    ok("resume 会叫醒补行的继续入口", d["wake"] == 1, d["wake"])
    ok("结束后计数归零，不留残值", d["hold"] == 0, d["hold"])

ok("补行 step 顶部先看闸门再干活",
   "if (_restHold > 0) { _restWake = step; return; }" in SRC)
ok("闸门挡的是补行（step），不是整段 appendRest",
   SRC.index("if (_restHold > 0) { _restWake = step; return; }")
   < SRC.index("if (busy) return;                   // 滚到底与下一帧可能一起到"))

# ── 2. 划过预取：真跑 ────────────────────────────────────────────────
print("[2] 划过预取（P179:pref 段原样抽出来跑）")
pref = block("// P179:pref-begin", "// P179:pref-end")

DRIVER_PREF = r"""
const S = { jobs: [{ id: 'a1', lane: 'talk' }, { id: 'b2', lane: 'codev' }], lane: 'talk' };
const _calls = [];
const jget = (u) => { _calls.push(u); return Promise.resolve({}); };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
(async () => {
  const out = {};
  prefetchDetail('a1'); prefetchDetail('a1');
  out.dup = _calls.length;                       // 2：详情 + predict 各一次，第二次全跳过
  out.detail = _calls[0];
  out.predict = _calls[1];
  await sleep(10);
  prefetchDetail('b2');                          // codev 支路不取 predict
  out.codev = _calls.length - 2;                 // 1
  out.codevUrl = _calls[2];
  _prefAt['a1'] = Date.now() - 31000;            // 假装过了半分钟
  prefetchDetail('a1');
  out.again = _calls.length;                     // 5：3 笔之后又发两笔
  console.log(JSON.stringify(out));
})();
"""

code, out = run_node(pref + "\n" + DRIVER_PREF)
if code != 0:
    ok("pref 段能在 node 里跑起来", False, out[-400:])
else:
    ok("pref 段能在 node 里跑起来", True)
    d = json.loads(out.strip().splitlines()[-1])
    ok("同一条连点两次只预取一轮（半分钟内不重复发）", d["dup"] == 2, d["dup"])
    ok("预取打的是 talk 明细接口", d["detail"].endswith("/a1/talk"), d["detail"])
    ok("预取同时把「再跑一次」也提前问", d["predict"].endswith("/a1/predict"), d["predict"])
    ok("codev 支路不预取 predict", d["codev"] == 1 and d["codevUrl"].endswith("/b2/codev"),
       (d["codev"], d["codevUrl"]))
    ok("过了半分钟会重新预取", d["again"] == 5, d["again"])

ok("hover 委托挂在列表容器上（不是每行一份）",
   "box.addEventListener('mouseover', onJobsOver)" in SRC)
ok("划过去不停住就不预取（180 ms 才动手）",
   "setTimeout(() => prefetchDetail(jid), 180)" in SRC)

# ── 3. 详情缓存与顺序 ────────────────────────────────────────────────
print("[3] 同一条再点：缓存与顺序")
i_cache = SRC.index("S.detailDom && S.detailDom.jid === jid")
i_lane = SRC.index("const laneOf = (S.jobs.find(x => x.id === jid) || {}).lane || S.lane;")
i_pause = SRC.index("restPause();   // 这一屏拿到之前")
ok("缓存复用排在支路检查之后（换支路不会露旧卡片）", i_cache > i_lane)
ok("骨架与回显排在缓存之后（否则缓存命中也被骨架盖掉）", i_pause > i_cache)
ok("缓存窗口 8 秒", "Date.now() - S.detailDom.at) < 8000" in SRC)
ok("缓存只记 jid/at/data，不序列化 DOM 子树",
   "S.detailDom = { jid, at: Date.now(), data: d };" in SRC)
ok("close 不再清空详情 DOM（重拼一次的代价是 300+ ms）",
   "$('detailBody').innerHTML = '';" not in SRC[SRC.index("function close()"):SRC.index("function close()") + 900])
ok("缓存命中会 resume（不留残值把列表卡住）",
   re.search(r"S\.lastDetail = S\.detailDom\.data;\n\s*restResume\(\);",
             SRC[SRC.index("S.lastDetail = S.detailDom.data;"):]) is not None)

# ── 4. 打点与回显 ────────────────────────────────────────────────────
print("[4] 打点与点击即回显")
for mark in ("lanes:detFetch", "lanes:detRender", "lanes:detPaint"):
    ok("有 " + mark + " 打点", mark in SRC)
ok("每次点开都记一笔 fetch/render/total", "window.__p179D = window.__p179D || []" in SRC)
ok("detPaint 用 afterFirstPaint 记（render 返回不等于人看见）",
   "afterFirstPaint(() => {" in SRC[SRC.index("pmark('lanes:detRender')"):][:400])
ok("点击瞬间用行上的数据先立标题", "rowMeta.title || rowMeta.script_head || jid" in SRC)
ok("状态翻成人话（在跑/排队/已完成/失败）", "running: '在跑', queued: '排队'" in SRC)
ok("detailDom 的 detPaint 先注册、补行后注册（画面别排在补行后面）",
   SRC.index("afterFirstPaint(() => {") < SRC.index("restResume();   // 这一屏已经落地"))

print()
print("P179 自测：%d 通过 / %d 失败" % (len(PASS), len(FAIL)))
if FAIL:
    for f in FAIL:
        print("  失败：" + f)
    sys.exit(1)
