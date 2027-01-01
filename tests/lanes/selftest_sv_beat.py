# -*- coding: utf-8 -*-
#!/usr/bin/env python3
"""P63 单测：把心跳壳接到短视频主链的步骤执行器上。

背景：三条支路的长步骤都是子进程（ffmpeg / whisper / Chrome），所以有分母可数、
有进程可杀。短视频主链相反——长步骤几乎都是**进程内的网络等待**（LLM 填几十张
角色卡、图像接口连出十张图、视频接口等一分钟一段），既没有子进程也没有可数文件，
剩下的问题只有"它还在不在"。`StepShell` 就是回答这一个问题的：每秒一行台账。

这一组不跑真模型，用假 Step 复现主链的调用形状（Runner 里 `step.run(ctx)`，
步骤自己往 `ctx.steps` 里 append 字典）：

  1. 壳能等到步骤出现再挂（步骤先 sleep 再 append 也不丢）；
  2. 台账里确实是每秒一行、且只有本步的名字；
  3. 收尾有 `finish`，不会拖到下一步（P61 就漏在这里，T3.5 写了 52 秒）；
  4. `beat_steps=0` 时一行都不写；
  5. 步骤抛异常，壳照样收尾（否则任务失败后线程还在写台账）；
  6. 两个相邻步骤各归各的名字，台账里不串味。

直接跑：python tests/lanes/selftest_sv_beat.py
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


TD = Path(tempfile.mkdtemp(prefix="p63-sv-"))


class Ctx:
    def __init__(self, out_dir, cfg=None):
        self.steps = []
        self.output_path = str(out_dir)
        self.job_id = ""
        self.cfg = cfg or {}


def rows(out_dir):
    p = Path(out_dir) / hb.LEDGER_NAME
    if not p.is_file():
        return []
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def run_step(ctx, label, work, delay_append=0.0, boom=False):
    """复现主链形状：壳先起，步骤过一会儿才 append 自己。"""
    sh = hb.step_shell(ctx, since=len(ctx.steps), name=label)
    sh.start()
    try:
        if delay_append:
            time.sleep(delay_append)
        st = {"name": label, "status": "running"}
        ctx.steps.append(st)
        work()
        if boom:
            raise RuntimeError("模拟这一步炸了")
        st["status"] = "ok"
    finally:
        sh.stop()
    return sh


print("[1] 步骤延迟 0.8s 才落库：壳要等它，不能空转也不能漏")
ctx = Ctx(TD / "late")
sh = run_step(ctx, "⑤分镜", lambda: time.sleep(2.4), delay_append=0.8)
time.sleep(0.2)
rs = rows(TD / "late")
check("壳确实挂上过（ever）", sh.ever is True)
check("台账行数 ≥3（0.8s 后开始，2.4s 里每秒一行）", len(rs) >= 3, len(rs))
check("每行都是这一步的名字", {r["step"] for r in rs} == {"⑤分镜"}, {r["step"] for r in rs})
check("有 finish 事件", [r for r in rs if r["ev"] == "finish"] != [])
beat_rows = [r for r in rs if r["ev"] == "beat"]
check("beat 行带得出 elapsed", all("elapsed" in r for r in beat_rows))
check("无分母的步骤 pct 是 None", all(r.get("pct") is None for r in beat_rows))
check("步骤上挂过 beat 文档", isinstance((ctx.steps[0] or {}).get("beat"), dict))
elapsed = [r["elapsed"] for r in beat_rows]
check("elapsed 单调不减", elapsed == sorted(elapsed), elapsed)
# 最后一行是 finish 之前补推的那次（收尾要把终值钉住），它距上一条只有零点几秒，
# 不算"心跳间隔"。这里只看收尾前的心跳节律。
mid = elapsed[:-1]
gaps = [round(mid[i + 1] - mid[i], 1) for i in range(len(mid) - 1)]
check("相邻心跳约 1s（0.6–1.8）", all(0.6 <= g <= 1.8 for g in gaps), gaps)

print("[2] 收尾之后不再写：壳停了就是停了")
n_before = len(rows(TD / "late"))
time.sleep(1.6)
check("停表后行数不变", len(rows(TD / "late")) == n_before,
      (n_before, len(rows(TD / "late"))))

print("[3] beat_steps=0：一行都不写（cfg 关得掉）")
ctx2 = Ctx(TD / "off", cfg={"beat_steps": "0"})
sh2 = run_step(ctx2, "④场景图", lambda: time.sleep(1.2))
check("哑壳 ever/attached 都是 False", sh2.ever is False and sh2.attached is False)
check("台账文件不存在", not (TD / "off" / hb.LEDGER_NAME).exists())
check("步骤上没有 beat 文档", not (ctx2.steps[0] or {}).get("beat"))

print("[4] 步骤抛异常：壳照样收尾，最后一行是 finish")
ctx3 = Ctx(TD / "boom")
t0 = time.time()
try:
    run_step(ctx3, "⑧关键帧", lambda: time.sleep(1.6), boom=True)
except RuntimeError:
    pass
took = time.time() - t0
rs3 = rows(TD / "boom")
check("异常没有把壳卡住（<3.5s）", took < 3.5, took)
check("异常后仍有 finish", [r for r in rs3 if r["ev"] == "finish"] != [])
check("最后一行是 finish", rs3[-1]["ev"] == "finish", rs3[-1]["ev"])
n3 = len(rs3)
time.sleep(1.4)
check("异常后不再写", len(rows(TD / "boom")) == n3)

print("[5] 相邻两步各归各名：台账里不串味")
ctx4 = Ctx(TD / "two")
run_step(ctx4, "②角色", lambda: time.sleep(1.6))
run_step(ctx4, "③圣经卡", lambda: time.sleep(1.6))
rs4 = rows(TD / "two")
names = [r["step"] for r in rs4]
check("两个步骤名都出现", set(names) == {"②角色", "③圣经卡"}, set(names))
check("两个步骤各有 finish", len([r for r in rs4 if r["ev"] == "finish"]) == 2,
      len([r for r in rs4 if r["ev"] == "finish"]))
# 串味的典型表现：②的 beat 行夹在③的 finish 之后（壳没有及时收手）
order = [(r["step"], r["ev"]) for r in rs4]
first_finish = order.index(("②角色", "finish"))
check("②的 finish 之后不再有②的 beat",
      not any(s == "②角色" and e == "beat" for s, e in order[first_finish:]))

print("[6] 读端直接可用：read_series 认出这两步")
ser = hb.read_series(TD / "two")
check("两条序列都在", set(ser) == {"②角色", "③圣经卡"}, set(ser))
check("每条至少 1 点", all(len(v) >= 1 for v in ser.values()), {k: len(v) for k, v in ser.items()})
check("无分母记 -1", all(p[1] == -1 for v in ser.values() for p in v))

print("[7] 探针可选：给了就写 done/total，没给就不编")
ctx5 = Ctx(TD / "probe")
box = {"n": 0}


def work5():
    for _ in range(3):
        box["n"] += 1
        time.sleep(0.7)


sh5 = hb.step_shell(ctx5, since=0, name="④c场景图归位",
                    probe=lambda: {"done": box["n"], "total": 3})
sh5.start()
st5 = {"name": "④c场景图归位", "status": "running"}
ctx5.steps.append(st5)
work5()
sh5.stop()
rs5 = rows(TD / "probe")
pcts = [r.get("pct") for r in rs5 if r["ev"] == "beat"]
check("探针有分母时记了百分比", any(p is not None for p in pcts), pcts)
check("最后一个 beat 到 100", pcts and pcts[-1] == 100, pcts)

print("[8] 一两秒的短步骤也要留痕（主链一半步骤是这种）")
ctx6 = Ctx(TD / "short")
sh6 = hb.step_shell(ctx6, since=0, name="①大纲校验")
sh6.start()
st6 = {"name": "①大纲校验", "status": "running"}
ctx6.steps.append(st6)
time.sleep(0.6)
sh6.stop()
rs6 = rows(TD / "short")
check("0.6s 的步骤也有台账行（至少开工那一行 + finish）", len(rs6) >= 2, len(rs6))
check("短步骤同样有 finish", rs6[-1]["ev"] == "finish", rs6[-1]["ev"])

print("[9] 换挂：一个大步里先后跑两个子步骤，壳要跟着挪（P63 只盯第一个）")
ctx7 = Ctx(TD / "swap")
sh7 = hb.step_shell(ctx7, since=0, name="①大纲")
sh7.start()
stA = {"name": "①切分章节", "status": "running"}
ctx7.steps.append(stA)
time.sleep(1.3)
stA["status"] = "ok"
# 中间空一拍（子步骤已 ok、下一个还没 append），壳不能把这口气算到 A 头上
time.sleep(0.6)
stB = {"name": "①大纲(AGNES生成)", "status": "running"}
ctx7.steps.append(stB)
time.sleep(1.6)
stB["status"] = "ok"
sh7.stop()
rs7 = rows(TD / "swap")
nm7 = [r["step"] for r in rs7]
check("两个子步骤都进了台账", set(nm7) == {"①切分章节", "①大纲(AGNES生成)"}, set(nm7))
check("两个子步骤各有 finish",
      len([r for r in rs7 if r["ev"] == "finish"]) == 2,
      len([r for r in rs7 if r["ev"] == "finish"]))
order7 = [(r["step"], r["ev"]) for r in rs7]
i7 = order7.index(("①切分章节", "finish"))
check("A 的 finish 之后不再有 A 的 beat",
      not any(s == "①切分章节" and e == "beat" for s, e in order7[i7:]))

print("[10] Step 边界行：主线程写 in/out，时长一定读得到")
d10 = TD / "stage"
hb.mark_stage(d10, "①大纲", "step_in", job="j10")
time.sleep(0.35)
hb.mark_stage(d10, "①大纲", "step_out", span=0.4, verdict="ok", job="j10")
st10 = hb.read_stages(d10)
check("读端认出这一步", "①大纲" in st10, list(st10))
check("时长用的是主线程量到的值", abs((st10["①大纲"]["span"] or 0) - 0.4) < 0.05,
      st10["①大纲"]["span"])
check("结局记成 ok", st10["①大纲"]["verdict"] == "ok", st10["①大纲"]["verdict"])
# 同名大步重跑一次：取最后一次，别把两遍加起来
hb.mark_stage(d10, "①大纲", "step_in", job="j10")
hb.mark_stage(d10, "①大纲", "step_out", span=12.4, verdict="ok", job="j10")
st10b = hb.read_stages(d10)
check("重跑取最后一次", st10b["①大纲"]["span"] == 12.4, st10b["①大纲"]["span"])

print("[11] 心跳空洞：调度把线程饿住时，写侧要自己交代")
ctx8 = Ctx(TD / "hole")
st8 = {"name": "⑨视频", "status": "running"}
ctx8.steps.append(st8)
sh8 = hb.step_shell(ctx8, since=0, name="⑨视频")
sh8.start()
time.sleep(0.9)
# 造一次 31.5 秒的调度饥饿（真跑里就是 138s / 174s 那种）
base = float(sh8.stamps[0][0] if sh8.stamps else time.time() - 31.5)
sh8.stamps = [(base, '⑨视频'), (base + 31.5, '⑨视频')]
sh8.stop()
rs8 = rows(TD / "hole")
holes = [r for r in rs8 if r["ev"] == "hole"]
check("写了 hole 事件", len(holes) == 1, len(holes))
check("hole 带了 gap（≥30s）", holes and float(holes[0]["gap"]) >= 30,
      holes[0]["gap"] if holes else None)
check("步骤上也挂了 beat_hole", float(st8.get("beat_hole") or 0) >= 30, st8.get("beat_hole"))
check("没空洞的目录里不该出现 hole", not [r for r in rows(TD / "late") if r["ev"] == "hole"])

print("[12] 步骤时长与空洞读端：一条 warn 得说清「多久 / 几拍 / 空了几秒」")
sp12 = hb.read_step_spans(TD / "two")
check("两步都读到了", set(sp12) == {"②角色", "③圣经卡"}, set(sp12))
check("每步时长 ≥1.0s（收尾时那次补推也算）", all((v.get("span") or 0) >= 1.0 for v in sp12.values()),
      {k: v.get("span") for k, v in sp12.items()})
check("每步至少 1 拍", all((v.get("beats") or 0) >= 1 for v in sp12.values()),
      {k: v.get("beats") for k, v in sp12.items()})
check("没有空洞的步骤 hole 为 0", all(not v.get("hole") for v in sp12.values()),
      {k: v.get("hole") for k, v in sp12.items()})
sp12b = hb.read_step_spans(TD / "hole")
check("有空洞的步骤 hole 读得回来（≥30）",
      float((sp12b.get("⑨视频") or {}).get("hole") or 0) >= 30,
      sp12b.get("⑨视频"))

print()
if FAILS:
    print("失败 %d 项：%s" % (len(FAILS), "、".join(FAILS)))
    sys.exit(1)
print("全部通过：%d 项" % CHECKS[0])



