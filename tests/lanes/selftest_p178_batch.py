# -*- coding: utf-8 -*-
"""P178 单测：余下 202 行怎么补。这一批只动一件事——「出画面之后到补齐之间」那一段。

量出来的（同机交替、真机、中位）：
- P177 的「一批一等帧」补完 202 行要 145 ms，其中真正的活只有 19 ms，剩下全在等帧；
- 一次补完只需 28–36 ms 一个任务，出画面→补齐 74 ms（对照 145 ms），批次数 5 → 1；
- 头一批 48 行只要 3–6 ms——所以「超预算就退回分批」这条保护要加个条件：只有
  「超预算 且 后面还排着两批以上」才退，否则等的那一帧比直接塞完更贵（实测等过 600 ms）。

跑法：python tests/lanes/selftest_p178_batch.py
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for _p in (str(ROOT / "webapp"), str(ROOT / "scripts"), str(ROOT / "webapp" / "lanes"),
           str(ROOT / "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
from _src import src_of  # noqa: E402  P192：lanes.js 已切成 12 片，读碎片拼接
os.environ.setdefault("LANES_ROOT", str(ROOT))

PASS, FAIL = [], []


def ok(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print(f"  \u2713 {name}")
    else:
        FAIL.append(f"{name} | {detail}")
        print(f"  \u2717 {name}  {detail}")


def eq(name, got, want, detail=""):
    ok(name, got == want, f"{got!r} != {want!r} {detail}")


JS = src_of("static/lanes.js")
# 12 片从 _src 的登记里取，不要用 glob —— static/ 下还躺着 lanes_batch.js / lanes_panel.js
# 这两个老文件，glob("lanes_*.js") 会数出 14 个。
from _src import FRAGMENTS  # noqa: E402
PARTS = [ROOT / p for p in FRAGMENTS["static/lanes.js"]]

print("[1] 常量和把手")
ok("一次补完是默认（REST_ALL）", "const REST_ALL =" in JS)
ok("对照把手 ?rest=chunk 存在（退回一批一等帧）", "rest=chunk" in JS)
ok("慢线阈值是常量不是魔数", "const REST_SLOW_MS = 25;" in JS)
ok("P177 的两个分批常量还在（对照侧要用）",
   "const CHUNK_FIRST = 24;" in JS and "const CHUNK_REST = 48;" in JS)
ok("?rows=all 那个老把手没被本批动掉", "const NO_CHUNK =" in JS and "rows=all" in JS)

print("[2] 补行改成「预算内尽量一次塞完」")
i_ar = JS.find("(function appendRest() {")
ok("appendRest 还在（结构没换）", i_ar >= 0)
i_end = JS.find("pLater(step);", i_ar) if i_ar >= 0 else -1
i_close = JS.find("})();", i_end) if i_end > 0 else -1
SNIP = JS[i_ar:i_close + 5] if (i_ar >= 0 and i_close > i_ar) else ""
ar = SNIP
ok("是一段 while，不是一批就撒手", "while (i < restRows.length) {" in ar)
ok("每批仍是 48 行（慢机才刹得住）",
   "const take = Math.min(CHUNK_REST, restRows.length - i);" in ar)
ok("对照侧仍是一批一等帧", "if (mode === 'chunk') break;" in ar)
ok("慢机保护带「后面还排着两批以上」这个条件",
   "> REST_SLOW_MS && (restRows.length - i) > CHUNK_REST * 2" in ar)
ok("账里能看出走的哪条路", "mode = 'slow';" in ar)
ok("busy 守卫（下一帧与滚到底同时到只认一个）",
   "let busy = false;" in ar and "if (busy) return;" in ar)
ok("代次守卫还在（上一遍不许往新屏里塞）", ar.count("if (gen !== S.listGen) return;") >= 2)
ok("插入仍是 beforeend（不动前面的行）", "box.insertAdjacentHTML('beforeend', part)" in ar)

print("[3] 慢机中途滚到底：当场补，不等下一帧")
ok("挂了 scroll 监听", "box.addEventListener('scroll', onNearEnd, { passive: true });" in ar)
ok("只剩不足一屏才触发", "if (rest > 120) return;" in ar)
ok("判的是已渲染末尾的距离", "rest = box.scrollHeight - box.scrollTop - box.clientHeight;" in ar)
ok("补完把监听摘掉", "box.removeEventListener('scroll', onNearEnd);" in ar)
ok("onNearEnd 里也认代次", "if (gen !== S.listGen || i >= restRows.length) return;" in ar)

print("[4] 补完不再把人拽回原处")
ok("补行前记下当前位置", "const topBefore = (function () {" in ar)
ok("只在位置没被动过时才还（4 px 容差）", "Math.abs(box.scrollTop - topBefore) <= 4" in ar)
ok("归还那行仍写着 keepTop", "box.scrollTop = keepTop;" in ar)

print("[5] 账只在 PROF 下记")
ok("批次账挂在 window.__p178R", "window.__p178R = window.__p178R || []" in JS)
ok("记账整段在 if (PROF) 里", "if (PROF) {" in ar and "window.__p178R.push" in ar)
ok("每段一条 lanes:restBatch 打点", "pmark('lanes:restBatch');" in ar)

print("[6] 真跑：把 appendRest 原样抽出来，用桩驱动")
ok("抽得出 appendRest 整段",
   SNIP.startswith("(function appendRest() {") and SNIP.endswith("})();"), SNIP[:60])

HARNESS = r"""
function scenario(o) {
  const marks = [];
  const pmark = (n) => marks.push(n);
  const queue = [];
  const pLater = (fn) => { queue.push(fn); };
  const S = { listGen: 1 };
  const gen = S.listGen;
  const PROF = true;
  const window = {};
  let fakeT = 0;
  const performance = { now: () => { fakeT += o.stepCost; return fakeT; } };
  const restRows = Array.from({ length: o.rest }, (_, i) => ({ id: String(i + 1) }));
  function jobRow() { return '<div class="job"></div>'; }
  const CHUNK_REST = 48;
  const REST_ALL = o.restAll !== false;
  const REST_SLOW_MS = 25;
  const keepTop = o.keepTop;
  // P179：appendRest 的 step 顶部新增了「详情在路上就先让路」的计数闸门，
  // 这里给 0 表示不拦（本批测的是补行本身，让路由 P179 自己的用例覆盖）。
  let _restHold = 0;
  let _restWake = null;
  const inserts = [];
  let scrollHandler = null;
  const box = {
    scrollHeight: o.scrollHeight === undefined ? 2000 : o.scrollHeight,
    scrollTop: o.scrollTop0 === undefined ? 0 : o.scrollTop0,
    clientHeight: 800,
    insertAdjacentHTML: (pos, html) => { inserts.push([pos, html.length]); },
    addEventListener: (ev, fn) => { if (ev === 'scroll') scrollHandler = fn; },
    removeEventListener: () => { scrollHandler = null; },
  };
__SNIP__
  return {
    firstTick: () => { if (queue.length) queue.shift()(); },
    runAll: () => { while (queue.length) queue.shift()(); },
    qlen: () => queue.length,
    box: box,
    fire: () => { if (scrollHandler) scrollHandler(); },
    hasScroll: () => !!scrollHandler,
    acc: () => window.__p178R || [],
    marks: marks,
    inserts: inserts,
  };
}

const res = {};
{
  const A = scenario({ stepCost: 1, rest: 202, keepTop: 500 });
  A.firstTick();
  res.A = { acc: A.acc(), q: A.qlen(), ins: A.inserts.length,
            done: A.marks.indexOf('lanes:listDone') >= 0, scroll: A.hasScroll(), top: A.box.scrollTop };
}
{
  const B = scenario({ stepCost: 20, rest: 202, keepTop: 500 });
  B.firstTick();
  res.B = { acc: B.acc(), q: B.qlen() };
}
{
  const C = scenario({ stepCost: 20, rest: 202, keepTop: 500 });
  C.firstTick();
  const qAfterFirst = C.qlen();
  const nAfterFirst = C.acc().length;
  C.box.scrollHeight = 360;          // 已渲染的末尾就在眼前
  C.fire();
  const qAfterFire = C.qlen();
  const nAfterFire = C.acc().length;
  C.runAll();
  res.C = { qAfterFirst, qAfterFire, nAfterFirst, nAfterFire, q: C.qlen(),
            done: C.marks.indexOf('lanes:listDone') >= 0, scroll: C.hasScroll(), acc: C.acc() };
}
{
  const D = scenario({ stepCost: 20, rest: 202, keepTop: 500, scrollTop0: 20 });
  D.firstTick();
  D.box.scrollTop = 300;             // 人已经滚开了
  D.runAll();
  res.D = { top: D.box.scrollTop, done: D.marks.indexOf('lanes:listDone') >= 0 };
}
{
  const E = scenario({ stepCost: 1, rest: 202, restAll: false });
  E.firstTick();
  res.E = { acc: E.acc(), q: E.qlen(), ins: E.inserts.length };
}
console.log(JSON.stringify(res));
"""

tf = Path(tempfile.gettempdir()) / "p178_rest_probe.js"
tf.write_text(HARNESS.replace("__SNIP__", SNIP), encoding="utf-8")
rp = subprocess.run(["node", str(tf)], capture_output=True, text=True)
res = {}
ok("桩驱动跑得起来", rp.returncode == 0, (rp.stderr or "")[:220])
try:
    res = json.loads((rp.stdout or "").strip().splitlines()[-1] if rp.stdout.strip() else "{}")
except (json.JSONDecodeError, IndexError):
    res = {}

A = res.get("A") or {}
B = res.get("B") or {}
C = res.get("C") or {}
D = res.get("D") or {}
E = res.get("E") or {}

eq("快机：一段里连插 5 次（48 行一批）", A.get("ins"), 5)
ok("快机：只跑了一段（账里一条 'all'）", len(A.get("acc") or []) == 1, A.get("acc"))
eq("快机：账里是 all / 202 行", (A.get("acc") or [[None, None]])[0][:2], ["all", 202])
eq("快机：没有下一段", A.get("q"), 0)
ok("快机：打了 listDone", A.get("done") is True)
ok("快机：补完把 scroll 监听摘了", A.get("scroll") is False)
eq("快机：位置按 keepTop 还回去（人没动过）", A.get("top"), 500)

ok("慢机：第一段就刹住（没塞完 202）", ((B.get("acc") or [[None, None]])[0][1] or 999) < 202, B.get("acc"))
ok("慢机：账里记的是 slow", (B.get("acc") or [[None, None]])[0][0] == "slow", B.get("acc"))
eq("慢机：还留着下一段（让出一帧）", B.get("q"), 1)

eq("滚到底前确实还有一段排着", C.get("qAfterFirst"), 1)
ok("滚到底之后当场又补了一段（不再等帧）",
   C.get("nAfterFire") is not None and C.get("nAfterFire") > (C.get("nAfterFirst") or 0), C)
ok("滚到底之后最终补齐并打 listDone", C.get("done") is True)
ok("补齐后 scroll 监听摘掉", C.get("scroll") is False)

eq("人已经滚开时，补完不许把他拽回原处", D.get("top"), 300)
ok("人滚开的那趟也补齐了", D.get("done") is True)

eq("对照侧（?rest=chunk）第一段只塞 48 行", (E.get("acc") or [[None, None]])[0][:2], ["chunk", 48])
eq("对照侧还留着下一段", E.get("q"), 1)

print("[7] 语法与真机入口")
_bad = [p.name for p in PARTS
        if subprocess.run(["node", "--check", str(p)], capture_output=True, text=True).returncode]
ok("12 片语法全部通过（node --check，逐片）", len(PARTS) == 12 and not _bad, _bad)

import urllib.request

BASE = "http://127.0.0.1:8799"


def _part_ok(name):
    """分片能不能取到（200）。取不到就返回 False，不抛。"""
    try:
        with urllib.request.urlopen(BASE + "/static/" + name, timeout=30) as r:
            return r.status == 200 and len(r.read()) > 0
    except Exception:  # noqa: BLE001
        return False

try:
    with urllib.request.urlopen(BASE + "/lanes", timeout=60) as r:
        st = r.status
    ok("页面 200", st == 200)
    with urllib.request.urlopen(BASE + "/lanes?rest=chunk", timeout=60) as r2:
        ok("对照入口 ?rest=chunk 能打开", r2.status == 200)
    with urllib.request.urlopen(BASE + "/static/lanes_01_boot.js", timeout=60) as r3:
        live = r3.read().decode("utf-8", "replace")
    ok("线上的分片是第一片（块注释写着 1/12）", "1/12" in live, live[:60])
    ok("站上 12 个分片都发得出来",
       all(_part_ok(p.name) for p in PARTS))
    ok("整份拼回里的 ?rest=chunk 这个把手还在", "rest=chunk" in JS)
except Exception as e:  # noqa: BLE001
    print(f"  ! 服务没在 8799 上，跳过真机段（{type(e).__name__}）")

print()
print(f"PASS {len(PASS)} / FAIL {len(FAIL)}")
if FAIL:
    for f in FAIL:
        print("  FAIL:", f)
sys.exit(1 if FAIL else 0)
