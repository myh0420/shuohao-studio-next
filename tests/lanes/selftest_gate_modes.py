# -*- coding: utf-8 -*-
#!/usr/bin/env python3
"""P62 单测：闸门三档（off / warn / kill）与连环中止预算。

P61 的闸门只有"开/关"，而"开"就等于杀进程。真跑里它一次都没误杀，但那是因为
门槛巧合地合适；换一台被 Defender 扫盘的机器，"只想知道它停了"的人就会被迫
承受"替我杀掉"的副作用。所以档位要分开：

  * `off`    —— 一律不建线程（P60 行为，默认）；
  * `warn`   —— 判到卡就落一条 `warn` 事件 + 步骤上挂 `stall_warned`，**绝不杀**；
  * `kill`   —— 先记后杀（P61 行为）。

外加一条跨步骤的账：`AbortBudget`。单步闸门只看自己，磁盘一慢会连续判死好几步，
每一步单看都"合规"，合起来却把整条片子拆成半截——这个账只有跨步骤才算得出来。

直接把门槛压到 1 秒来测（`hb.STALL_SEC`），否则每一项都要等 8 秒。
直接跑：python tests/lanes/selftest_gate_modes.py
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "webapp"))

from lanes import heartbeat as hb      # noqa: E402

FAILS = []
CHECKS = [0]


def check(name, cond, detail=""):
    CHECKS[0] += 1
    if cond:
        print("  ok   %s" % name)
    else:
        print("  FAIL %s  %s" % (name, detail))
        FAILS.append(name)


TD = Path(tempfile.mkdtemp(prefix="p62-gate-"))
SRC_STALL = hb.STALL_SEC


def _ctx(out_dir=None):
    class C:
        job_id = ""
        steps = []
    c = C()
    if out_dir:
        c.output_path = str(out_dir)
    return c


def _beat(out_dir=None, total=600, done=300):
    """造一个"已经起步、还没数完"的步骤——这是唯一会被判卡的状态。"""
    st = {"name": "T4 图板渲染", "status": "running"}
    b = hb.attach(_ctx(out_dir), st, unit="帧", total=total, stage="逐帧截图",
                  interval=0.2, name="T4 图板渲染")
    b.set(done=done, force=True)
    return b, st


print("[1] gate_mode 解析：认不出来的值一律降级成 off")
CASES = [
    ({}, "off"), (None, "off"), ({"beat_abort": ""}, "off"),
    ({"beat_abort": "0"}, "off"), ({"beat_abort": "false"}, "off"),
    ({"beat_abort": "off"}, "off"), ({"beat_abort": "关"}, "off"),
    ({"beat_abort": "warn"}, "warn"), ({"beat_abort": "WARN"}, "warn"),
    ({"beat_abort": "warn-only"}, "warn"), ({"beat_abort": "只告警"}, "warn"),
    ({"beat_abort": "1"}, "kill"), ({"beat_abort": "true"}, "kill"),
    ({"beat_abort": "on"}, "kill"), ({"beat_abort": "kill"}, "kill"),
    ({"beat_abort": "maybe"}, "off"), ({"beat_abort": "2"}, "off"),
]
for cfg, want in CASES:
    got = hb.gate_mode(cfg)
    check("gate_mode(%r) == %s" % (cfg, want), got == want, "got %r" % got)

print("[2] gate_cfg：宽限/预算/窗口的默认值与显式值")
gc = hb.gate_cfg({})
check("默认 mode=off", gc["mode"] == "off")
check("默认宽限 30s", gc["grace"] == hb.ABORT_GRACE == 30.0)
check("默认预算 2 步", gc["max_steps"] == hb.ABORT_MAX_STEPS == 2)
check("默认窗口 180s", gc["window"] == hb.ABORT_WINDOW == 180.0)
gc2 = hb.gate_cfg({"beat_abort": "kill", "beat_abort_grace": "5",
                   "beat_abort_budget": "1", "beat_abort_window": "60"})
check("显式值生效", (gc2["mode"], gc2["grace"], gc2["max_steps"], gc2["window"])
      == ("kill", 5.0, 1, 60.0), str(gc2))
gc3 = hb.gate_cfg({"beat_abort": "warn", "beat_abort_grace": "-3",
                   "beat_abort_budget": "0"})
check("负宽限夹到 0", gc3["grace"] == 0.0, str(gc3["grace"]))
check("预算最小 1", gc3["max_steps"] == 1, str(gc3["max_steps"]))

print("[3] warn 档：判到卡也不杀，只落 warn 事件 + 步骤标记")
hb.STALL_SEC = 1.0            # 把门槛压到 1s，否则每项都要等 8s
d = TD / "warn"
b, st = _beat(d)
killed = []
b.set(done=300, force=True)   # 最后一次"动"就停在这
g = hb.guard(b, kill=lambda: killed.append(1), grace=0, interval=0.2, mode="warn")
time.sleep(2.6)
check("warn 档没有调 kill", killed == [], str(killed))
check("warn 档 aborted 保持 False", g.aborted is False)
check("warn 档记了 warned=1", g.warned == 1, str(g.warned))
check("步骤上挂了 stall_warned", (st.get("beat") or {}).get("stall_warned") is True,
      str(st.get("beat")))
check("步骤没有被钉成 finished", not (st.get("beat") or {}).get("finished"))
check("原因写清了门槛与宽限", "门槛" in (g.reason or ""), g.reason)
g.stop()
rows = [json.loads(x) for x in (d / hb.LEDGER_NAME).read_text(encoding="utf-8").splitlines() if x.strip()]
warns = [r for r in rows if r["ev"] == "warn"]
check("台账里有 1 条 warn 事件", len(warns) == 1, str(len(warns)))
check("warn 事件带 pidle 与门槛", (warns and warns[0].get("pidle") is not None
                                and warns[0].get("stall_after") == 1.0), str(warns[:1]))
check("warn 事件不写 abort", not [r for r in rows if r["ev"] == "abort"])
check("没有 .aborted.json（告警不算中止）", not (d / hb.ABORT_MARK).exists())

print("[4] warn 档只告警一次：卡着不重复刷台账")
b2, _st2 = _beat(TD / "warn2")
g2 = hb.guard(b2, kill=None, grace=0, interval=0.2, mode="warn")
time.sleep(2.4)
rows2 = [json.loads(x) for x in (TD / "warn2" / hb.LEDGER_NAME).read_text(
    encoding="utf-8").splitlines() if x.strip()]
check("2.4s（12 个判卡周期）只写 1 条 warn",
      len([r for r in rows2 if r["ev"] == "warn"]) == 1,
      str(len([r for r in rows2 if r["ev"] == "warn"])))
g2.stop()

print("[5] kill 档：同一个状态照旧先记后杀，abort 与 warn 不混")
b3, st3 = _beat(TD / "kill")
killed3 = []
g3 = hb.guard(b3, kill=lambda: killed3.append(1), grace=0, interval=0.2, mode="kill")
time.sleep(2.2)
check("kill 档调了 kill 一次", killed3 == [1], str(killed3))
check("kill 档 aborted=True", g3.aborted is True)
check("kill 档 warned 保持 0", g3.warned == 0, str(g3.warned))
check("步骤钉成 aborted", (st3.get("beat") or {}).get("aborted") is True)
# `.aborted.json` 由 ctx.run 写（它知道产物在哪），闸门自己只负责"记 + 杀"。
# 这一条钉的是分层：Guard 不该越过 ctx 去动产出目录。
check("闸门自己不写 .aborted.json（分层）", not (TD / "kill" / hb.ABORT_MARK).exists())
rows3 = [json.loads(x) for x in (TD / "kill" / hb.LEDGER_NAME).read_text(
    encoding="utf-8").splitlines() if x.strip()]
check("kill 档写的是 abort 事件", [r for r in rows3 if r["ev"] == "abort"] != [])
check("kill 档不写 warn 事件", not [r for r in rows3 if r["ev"] == "warn"])
g3.stop()

print("[6] AbortBudget：窗口内够数就封盘，窗口过了自动解封")
bud = hb.AbortBudget(max_steps=2, window=60)
check("第 1 枪不封盘", bud.hit(now=1000.0) is False)
check("第 2 枪封盘", bud.hit(now=1010.0) is True)
check("封盘后 blocked_now 为真", bud.blocked_now(now=1020.0) is True)
check("窗口内仍封盘（50s 后）", bud.blocked_now(now=1060.0) is True)
check("窗口过后自动解封（70s 后）", bud.blocked_now(now=1075.0) is False)
check("解封后可以重新计", bud.hit(now=1080.0) is False)
check("第二枪又封盘", bud.hit(now=1085.0) is True)
check("reason 说清是环境问题", "环境问题" in bud.reason(), bud.reason())
bud1 = hb.AbortBudget(max_steps=1, window=60)
check("预算 1 步：第一枪就封", bud1.hit(now=5.0) is True)
bud0 = hb.AbortBudget(max_steps=0, window=0)
check("预算 0 被夹成 1", bud0.max_steps == 1)
check("窗口 0 被夹成 1s", bud0.window == 1.0)

print("[7] off 档：不给 beat 建闸门（哑对象，属性齐全）")
ng = hb.guard(None, kill=lambda: None, mode="kill")
check("beat=None 返回哑对象", ng.aborted is False and ng.warned == 0)
check("哑对象 stop 不炸", ng.stop() is not None or True)
gc_off = hb.gate_cfg({"beat_abort": "off"})
check("off 档 mode 是 off", gc_off["mode"] == "off")

hb.STALL_SEC = SRC_STALL
print()
if FAILS:
    print("失败 %d 项：%s" % (len(FAILS), "、".join(FAILS)))
    sys.exit(1)
print("全部通过：%d 项" % CHECKS[0])
