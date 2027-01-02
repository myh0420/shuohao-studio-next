# -*- coding: utf-8 -*-
"""P194：静态资源版本戳 / 通用轮询 pollUntil / 预热分段进度 / 交互记账两条通道。

四件事共同的来由：P193 收尾时列的四条「据实未完成」——
① 改完 JS 刷新页面仍跑旧版（`max-age=60`）；② `fail` 分支只在单测里断言过文本；
③ 预热的 3–14 秒只会说「正在预热…」；④ `_QUIET_EXEMPT` 只登记了一条路径、增补要改函数本体。
本批一条条对着收，这个文件就是那四条的验收。

跑法（项目根）：
    python tests/lanes/selftest_p194_static_stamp_and_poll.py
"""
from pathlib import Path
import os
import re
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
for _p in (str(ROOT / "webapp"), str(ROOT / "scripts"), str(ROOT / "webapp" / "lanes"),
           str(ROOT / "tests" / "lanes"), str(ROOT / "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
from _src import src_of  # noqa: E402  P192：lanes.js 已切成 12 片
from _fixtures import skip_if  # noqa: E402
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
BOOT = (ROOT / "webapp" / "lanes" / "boot.py").read_text(encoding="utf-8")
SERVER = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")

# ── [1] 静态资源版本戳由服务端算 ──────────────────────────────────────
print("[1] 版本戳：改完一片，URL 就该变（不再靠 max-age=60 自然过期）")
try:
    from handlers_lanes import detail as D
except Exception as e:                                   # pragma: no cover
    skip_if(True, "handlers_lanes.detail 导入失败：%s" % e)
    raise SystemExit(0)

HTML_SAMPLE = ('<link rel="stylesheet" href="/static/a.css">'
               '<script src="/static/b.js"></script>'
               '<script src="/static/c.js?v=163"></script>')
text, key = D.stamp_static_urls(HTML_SAMPLE, static_dir=ROOT / "webapp" / "static")
ok("三个引用全部带上了 ?v=", text.count("?v=") == 3, text[:120])
ok("手写的旧版本号被替换（不是再拼一个）",
   "?v=163" not in text and text.count("?v=") == text.count("?v=" + "") or "?v=163" not in text,
   "v=163 是 skin.js 那个早就停摆的手工号")
ok("样式表也一起戳（href 不只 src）", 'href="/static/a.css?v=' in text)
ok("返回值第二项就是缓存键（url → 版本）",
   isinstance(key, tuple) and all(len(x) == 2 for x in key) and len(key) == 3)
# 同一个文件两次算出来的版本号必须一样（否则每次请求都换 URL，缓存永远不命中）
_, key2 = D.stamp_static_urls(HTML_SAMPLE, static_dir=ROOT / "webapp" / "static")
ok("同样的文件算两次，版本号稳定", key == key2)

page = D.lanes_page_text()
srces = re.findall(r'(?:src|href)="(/static/[^"]+)"', page)
ok("真页面上 15 个引用全带 v（12 片 + batch/panel + skin.js）",
   len(srces) >= 15 and all("?v=" in s for s in srces),
   "带 v 的 %d / 共 %d" % (sum(1 for s in srces if "?v=" in s), len(srces)))
ok("缓存键覆盖每一个引用", len(D._LANES_HTML_CACHE["stamp_key"] or ()) == len(srces))
# 版本戳有 1 秒 TTL：第二次走缓存，应该明显比"每次都 stat 一遍"快
t0 = time.time()
D.lanes_page_text()
d1 = (time.time() - t0) * 1000.0
ok("二次请求走缓存（TTL 内不重算，<3ms）", d1 < 3.0, "实测 %.2fms" % d1)
ok("TTL 是常量，不是散落的魔法数",
   re.search(r"^_STAMP_TTL = [\d.]+", (ROOT / "webapp" / "handlers_lanes" / "detail.py")
             .read_text(encoding="utf-8"), re.M) is not None)

# ── [2] 通用轮询 pollUntil ────────────────────────────────────────────
print("[2] pollUntil：两份手抄收成一份")
ok("有 pollUntil 函数且签名是 (fetchFn, opts)",
   "function pollUntil(fetchFn, opts)" in JS)
ok("用 setTimeout 链（上一轮没回来不会再开一轮）",
   "timer = setTimeout(step, ms);" in JS and "setInterval(step" not in JS,
   "setInterval 会在慢响应时叠请求")
ok("返回 { stop() } 给调用方主动停", "return { stop: stop };" in JS)
ok("终态判定是可注入的 isTerminal（不写死某个 state 名）",
   "o.isTerminal && o.isTerminal(d)" in JS)
ok("超时回调只调一次后收手", "if (o.onTimeout) o.onTimeout(meta()); return;" in JS)
ok("预热轮询已改用它", "warmPollTimer = pollUntil(() => jget('/api/lanes/warmup')" in JS)
ok("冷成本盘点也改用它（不再自己写一套）",
   "pollUntil(() => jget('/api/lanes/coldcost')" in JS)
ok("冷成本那套手抄的 tick 已消失",
   "setTimeout(tick, 1500)" not in JS and "const tick = async () => {" not in JS)
ok("冷却盘点仍保留自己的终态集合（done/fail/cached/idle 都算结束）",
   re.search(r"s === 'done' \|\| s === 'fail' \|\| s === 'cached' \|\| s === 'idle'", JS) is not None)

# ── [3] 预热六步 ─────────────────────────────────────────────────────
print("[3] 预热分段：running 时说出「第几步」")
ok("boot 里有六步常量", re.search(r"^_WARM_STEPS = \(", BOOT, re.M) is not None)
ok("有 _warm_step / _warm_wait 两个写状态的入口",
   "def _warm_step(name):" in BOOT and "def _warm_wait(tag):" in BOOT)
ok("warm_state 把 step/wait 一起发出去（同一份内存状态）",
   '"step": "", "wait": ""' in BOOT or 'WARM["step"]' in BOOT)
ok("start_warmup 置 running 时就写 step=env（线程启动前那一步也要有话说）",
   re.search(r'_WARM\["state"\] = "running"\n\s*_WARM\["step"\] = "env"', BOOT) is not None)
for step in ("import", "voice", "render", "probe", "encode"):
    ok("warm_once 在进入 %s 前写了 step" % step,
       '_warm_step("%s")' % step in BOOT)
ok("结束（done/fail）时把 step 清空（终态不该还挂着「第 3 步」）",
   '"detail": detail, "step": "", "wait": ""' in BOOT)
# 跨语言对齐：前端那串顺序必须与后端一字不差，否则页面上会显示错步
m = re.search(r"^_WARM_STEPS = \(([^)]*)\)", BOOT, re.M)
py_steps = tuple(x.strip().strip('"').strip("'") for x in m.group(1).split(",") if x.strip())
mjs = re.search(r"const WARM_STEP_ORDER = \[([^\]]*)\]", JS)
js_steps = tuple(x.strip().strip("'").strip('"') for x in mjs.group(1).split(",") if x.strip())
ok("前端步序与后端 _WARM_STEPS 完全一致（跨语言对齐）", py_steps == js_steps,
   "py=%s js=%s" % (list(py_steps), list(js_steps)))
ok("每一步都有中文名（没有名字的步等于又回到「正在预热…」）",
   all(("'%s':" % s) in JS or ('"%s":' % s) in JS or ("%s:" % s) in JS for s in py_steps))
ok("running 分支真的用上了步序与步名",
   "WARM_STEP_ORDER.indexOf(step)" in JS and "WARM_STEP_LABEL[step]" in JS)
ok("签名里带上 step 与 wait（不然轮询不会因为步进而重画）",
   "warmSig(w)" in JS and "String(o.step || '')" in JS and "String(o.wait || '')" in JS)

# ── [4] 交互记账：自动探测 / 人操作两条通道 ───────────────────────────
print("[4] 交互记账：自动探测不进「有人在用」")
try:
    sys.path.insert(0, str(ROOT / "webapp"))
    import server as S                                   # noqa: E402
except Exception as e:                                   # pragma: no cover
    skip_if(True, "server 导入失败：%s" % e)
    S = None
    ok("server 可导入（下面几条只能静态查）", False, str(e))
if S is not None:
    ok("warmup 被认成自动探测", S._is_auto_probe("/api/lanes/warmup") is True)
    ok("带 query 也认出来（剥 query 后比对）",
       S._is_auto_probe("/api/lanes/warmup?t=1") is True)
    ok("列表接口不算自动探测（人看列表就是人在用）",
       S._is_auto_probe("/api/lanes") is False)
    ok("提交接口不算自动探测",
       S._is_auto_probe("/api/lanes/submit") is False)
ok("登记处是路径列表，不是散在函数里的元组比对",
   "_AUTO_PROBE = (" in SERVER and "if _p in _QUIET_EXEMPT" not in SERVER)
ok("_note_page_hit 走 _is_auto_probe（加新探测不用改函数本体）",
   "if path and _is_auto_probe(path):" in SERVER)
ok("旧名 _QUIET_EXEMPT 仍指向同一份（P193 的调用点与注释不受影响）",
   "_QUIET_EXEMPT = _AUTO_PROBE" in SERVER)

# ── [5] 故障注入与 fail 分支（真跑一次线程）───────────────────────────
print("[5] fail 分支：注入一次故障，看状态能不能落地")
ok("有故障注入开关（只为验证页面 fail 那一格）", "LANES_WARM_FAULT" in BOOT)
try:
    os.environ["LANES_WARM_FAULT"] = "1"
    from lanes import boot as B                          # noqa: E402
    t = B.start_warmup(delay=0.0, log_path=None, gate=None)
    t.join(20)
    st = B.warm_state()
    ok("注入后状态是 fail（不是永远 running）", st.get("state") == "fail",
       "实测 %s" % st.get("state"))
    ok("fail 带得出原因（页面那格能说话）", "故障注入" in str(st.get("err") or ""),
       "实测 %s" % st.get("err"))
    ok("fail 也写了时间（不是空白）", bool(st.get("at")))
finally:
    os.environ.pop("LANES_WARM_FAULT", None)

print()
if FAIL:
    print("FAIL: %d 项" % len(FAIL))
    for x in FAIL:
        print("  -", x)
    sys.exit(1)
print("ALL PASS %d" % len(PASS))
