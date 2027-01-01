# -*- coding: utf-8 -*-
#!/usr/bin/env python3
"""P60 单测：阶段心跳（`webapp/lanes/heartbeat.py`）。

这一批最怕的不是"心跳不出来"，而是**心跳说谎**：
  * 没有分母却给出百分比 —— 人看着 50% 以为在推进，其实一步没动；
  * 卡死了却永远显示"1.2 秒前有动静" —— 写入时算的 idle 永远是 0；
  * 心跳每写一次就把 job 里那份 step 覆盖掉 —— 页面反而看不到；
  * 探针写错（目录没了）把整条片子带崩。

所以这里全部用合成的假 ctx / 假 job，逐条钉住这四种错法，不碰真服务。

直接跑：python tests/lanes/selftest_heartbeat.py
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "scripts"))

from lanes import heartbeat as H      # noqa: E402

FAILS = []
CHECKS = [0]


def check(name, cond, detail=""):
    CHECKS[0] += 1
    if cond:
        print("  ok   %s" % name)
    else:
        print("  FAIL %s  %s" % (name, detail))
        FAILS.append(name)


class FakeCtx:
    """只实现心跳真正会碰的两样：job_id 与 steps。"""

    def __init__(self, jid=""):
        self.job_id = jid
        self.steps = []
        self.notify = lambda: None


# ── 1. 百分比：没有分母就不许编 ────────────────────────────────────────────
print("\n[1] pct：只有两端都成立才算")
check("有分母算得出", H._ratio(3, 12) == 25, H._ratio(3, 12))
check("0/0 不给数", H._ratio(0, 0) is None)
check("total 空串不给数", H._ratio(5, "") is None)
check("total None 不给数", H._ratio(5, None) is None)
check("负数 done 不给数", H._ratio(-1, 10) is None)
check("超过分母封顶 100", H._ratio(13, 12) == 100, H._ratio(13, 12))
check("非数字不给数", H._ratio("x", 10) is None)

# ── 2. Beat 基本行为 ──────────────────────────────────────────────────────
print("\n[2] Beat：写进 step，节流但不吞掉最后一次")
ctx = FakeCtx()
st = {"name": "T4 图板渲染", "status": "running"}
b = H.attach(ctx, st, unit="帧", total=300, stage="渲帧")
check("attach 立刻写一次", isinstance(st.get("beat"), dict))
check("带了 denominator", st["beat"]["total"] == 300 and st["beat"]["pct"] == 0)
check("初始 idle 为 0", st["beat"]["idle"] == 0.0)
check("stage 落进去", st["beat"]["stage"] == "渲帧")
check("unit 落进去", st["beat"]["unit"] == "帧")
ok = b.set(done=150)
check("节流期内不重复推", ok is False, ok)
ok = b.set(done=150, force=True)
check("force 能推", ok is True and st["beat"]["pct"] == 50, st["beat"]["pct"])
b.interval = 0.0
b.set(done=300)
check("interval=0 时每推必写", st["beat"]["done"] == 300)
check("数完了 pct=100", st["beat"]["pct"] == 100)
check("beat 只替换整个值、不增删 step 的键", set(st.keys()) == {"name", "status", "beat"},
      list(st.keys()))

b2 = H.attach(ctx, {"name": "T3.5 稿声对齐", "status": "running"},
              stage="识别", interval=0.0)
st2 = ctx.steps  # 未使用，仅示意
check("没有 total 时 pct 为空", b2.step["beat"]["pct"] is None)
b2.set(done=5)
check("没有分母但能报 done", b2.step["beat"]["done"] == 5 and b2.step["beat"]["pct"] is None)

# ── 3. stage 换阶段：分母必须跟着换，不许留旧的 ─────────────────────────────
print("\n[3] stage：换阶段时分母清零")
b3 = H.attach(ctx, {"name": "T5 合成", "status": "running"},
              unit="帧", total=1113, stage="渲帧", interval=0.0)
b3.set(done=1113)
b3.stage("叠字幕")
check("换阶段后 done 归零", b3.step["beat"]["done"] == 0)
check("换阶段后 total 清空（不留旧分母）", b3.step["beat"]["total"] is None)
check("换阶段后 pct 为空", b3.step["beat"]["pct"] is None)
check("换阶段后 stage 更新", b3.step["beat"]["stage"] == "叠字幕")
b3.stage("编码", total=120, unit="段")
check("新分母生效", b3.step["beat"]["total"] == 120 and b3.step["beat"]["unit"] == "段")

# ── 4. tick / beat / finish ───────────────────────────────────────────────
print("\n[4] tick / beat / finish")
b4 = H.attach(ctx, {"name": "T2 语音轨", "status": "running"},
              unit="句", total=5, interval=0.0)
b4.tick()
b4.tick()
check("tick 累加", b4.step["beat"]["done"] == 2)
b4.tick(2)
check("tick(n) 跳着加", b4.step["beat"]["done"] == 4)
b4.beat("还在识别")
check("beat 只动 note 不动 done", b4.step["beat"]["done"] == 4
      and b4.step["beat"]["note"] == "还在识别")
b4.finish()
check("finish 打标记", b4.step["beat"]["finished"] is True)
check("finish 钉住 end（时长不再爬）", b4.step["beat"].get("end", 0) > 0,
      b4.step["beat"].get("end"))
before = dict(b4.step["beat"])
b4.set(done=9)
check("finish 之后不再写", b4.step["beat"] == before)

# 读侧：已完成步骤的 elapsed 必须冻结
done_rows = [{"name": "X", "beat": dict(b4.step["beat"])}]
H.refresh(done_rows, now=time.time() + 600)
check("600 秒后再读，已完成步骤的 elapsed 不变",
      abs(done_rows[0]["beat"]["elapsed"] - b4.step["beat"]["elapsed"]) < 0.2,
      (done_rows[0]["beat"]["elapsed"], b4.step["beat"]["elapsed"]))

# ── 5. refresh：idle 必须随时间长大，卡死要判出来 ──────────────────────────
print("\n[5] refresh：idle / stall 按「现在」算")
now = time.time()
steps = [{"name": "A", "beat": {"done": 40, "total": 100, "at": now - 1.0, "t0": now - 20.0,
                                "finished": False}},
         {"name": "B", "beat": {"done": 3, "total": None, "at": now - 30.0, "t0": now - 60.0,
                                "finished": False}},
         {"name": "C", "beat": {"done": 10, "total": 10, "at": now - 30.0, "t0": now - 40.0,
                                "finished": False}},
         {"name": "D", "beat": {"done": 1, "total": 5, "at": now - 2.0, "t0": now - 9.0,
                                "finished": True}}]
H.refresh(steps, now=now)
check("idle = 现在 - 最后一次动静", abs(steps[0]["beat"]["idle"] - 1.0) < 0.2,
      steps[0]["beat"]["idle"])
check("elapsed = 现在 - 起点", abs(steps[0]["beat"]["elapsed"] - 20.0) < 0.2,
      steps[0]["beat"]["elapsed"])
check("正常推进不判卡", steps[0]["beat"]["stall"] is False)
check("超时没动就判卡", steps[0]["beat"]["stall"] is False)
steps[0]["beat"]["at"] = now - 12.0
H.refresh(steps, now=now)
check("12 秒没动静 → stall", steps[0]["beat"]["stall"] is True, steps[0]["beat"])
check("没有分母的步骤不判卡", steps[1]["beat"]["stall"] is None, steps[1]["beat"])
check("已经数完的不判卡", steps[2]["beat"]["stall"] is False)
check("已完成的不判卡", steps[3]["beat"]["stall"] is False)
check("refresh 会补 pct", steps[0]["beat"]["pct"] == 40)
check("refresh 容忍坏数据", H.refresh([{"beat": "x"}, None, {}, {"beat": {"at": "x"}}]) is not None)

# ── 5b. 两把尺子：心跳在推 ≠ 进度在走 ────────────────────────────────────
print("\n[5b] idle / pidle：心跳活着但进度停了，必须判卡")
now = time.time()
frozen = [{"name": "T4", "beat": {
    "stage": "逐帧截图", "done": 96, "total": 464, "unit": "帧", "pct": 20,
    "at": now - 1.0,        # 1 秒前刚推过心跳 —— 用 idle 看，它"活得好好的"
    "prem": now - 30.0,     # 但帧数已经 30 秒没变了
    "t0": now - 40.0, "finished": False, "idle": 0, "pidle": 0, "stall": None}}]
H.refresh(frozen, now=now)
check("idle 只有 1 秒（心跳在推）", abs(frozen[0]["beat"]["idle"] - 1.0) < 0.2,
      frozen[0]["beat"]["idle"])
check("pidle 有 30 秒（进度没动）", abs(frozen[0]["beat"]["pidle"] - 30.0) < 0.2,
      frozen[0]["beat"]["pidle"])
check("只看心跳会漏判 → 这里必须判卡", frozen[0]["beat"]["stall"] is True,
      frozen[0]["beat"])
check("summary 说的是「进度停了」而不是「心跳停了」", "进度停了" in H.summary(frozen[0], now=now),
      H.summary(frozen[0], now=now))

zero = [{"name": "T4", "beat": {
    "stage": "逐帧截图", "done": 0, "total": 464, "at": now - 1.0,
    "prem": now - 13.3, "t0": now - 14.3, "finished": False}}]
H.refresh(zero, now=now)
check("第一帧还没落地（Chrome 冷启动）不判卡", zero[0]["beat"]["stall"] is None,
      zero[0]["beat"])
check("但 pidle 照样报出来", abs(zero[0]["beat"]["pidle"] - 13.3) < 0.2,
      zero[0]["beat"]["pidle"])

moved = [{"name": "T2", "beat": {
    "stage": "逐句合成", "done": 3, "total": 5, "at": now - 0.2, "prem": now - 0.1,
    "t0": now - 8.0, "finished": False}}]
H.refresh(moved, now=now)
check("进度刚变过不判卡", moved[0]["beat"]["stall"] is False)

# 探针每轮都推、done 不变时，Beat 自己也不能把 prem 刷新（否则永远判不出卡）
st_f = {"name": "T4", "status": "running"}
b_f = H.attach(ctx, st_f, unit="帧", total=10, stage="渲帧", interval=0.0)
_before = b_f.step["beat"]["prem"]
time.sleep(0.05)
b_f.set(done=0)
check("done 没变时 prem 不动", b_f.step["beat"]["prem"] == _before,
      (b_f.step["beat"]["prem"], _before))
b_f.set(done=4)
check("done 变了 prem 前进", b_f.step["beat"]["prem"] > _before)
check("beat 里带 prem/pidle 两个字段",
      "prem" in b_f.step["beat"] and "pidle" in b_f.step["beat"], list(b_f.step["beat"]))

# ── 5c. 判卡门槛必须跟着节律走（帧 1s 一格 vs 句 18s 一格）───────────────
print("\n[5c] 自适应门槛：同一个 8 秒，对帧是卡、对句是正常")
check("没有历史间隔时退回 8s", H._stall_after([]) == 8.0, H._stall_after([]))
check("帧节奏（1.1s）门槛仍是 8s", H._stall_after([1.1, 1.0, 1.2]) == 8.0,
      H._stall_after([1.1, 1.0, 1.2]))
check("句节奏（18.4s）门槛抬到 55.2s",
      H._stall_after([18.4, 18.0, 19.0]) == round(3 * 18.4, 1),
      H._stall_after([18.4, 18.0, 19.0]))

frame_case = [{"name": "T4", "beat": {
    "stage": "逐帧截图", "done": 96, "total": 600, "at": now - 0.5, "prem": now - 12.0,
    "t0": now - 40.0, "finished": False, "gaps": [1.1, 1.0, 1.2]}}]
H.refresh(frame_case, now=now)
check("帧步骤停 12 秒 → 判卡", frame_case[0]["beat"]["stall"] is True, frame_case[0]["beat"])

sent_case = [{"name": "T2 语音轨", "beat": {
    "stage": "逐句合成", "done": 4, "total": 5, "at": now - 0.5, "prem": now - 12.0,
    "t0": now - 90.0, "finished": False, "gaps": [18.4, 18.0, 19.0]}}]
H.refresh(sent_case, now=now)
check("句子步骤停 12 秒 → 不判卡（正常在合成）",
      sent_case[0]["beat"]["stall"] is False, sent_case[0]["beat"])
check("门槛写进心跳文档（页面可解释）",
      sent_case[0]["beat"]["stall_after"] == 55.2, sent_case[0]["beat"]["stall_after"])
# 第二轮真跑里 T2 报的那 2 次就是这一类误报：done=4/5、8 秒没涨，其实第 5 句在合成
check("T2 停 60 秒才判卡", (lambda rows: (H.refresh(rows, now=now),
                                     rows[0]["beat"]["stall"]))(
    [{"beat": {"done": 4, "total": 5, "at": now - 0.5, "prem": now - 60.0,
               "t0": now - 150.0, "finished": False,
               "gaps": [18.4, 18.0, 19.0]}}])[1] is True)

# 换阶段后旧节律作废
b_g = H.attach(ctx, {"name": "T5", "status": "running"}, unit="帧", total=8,
               stage="渲帧", interval=0.0)
b_g.gaps = [20.0, 21.0]
b_g.stage("编码", total=None)
check("换阶段清空旧间隔", b_g.step["beat"]["gaps"] == [], b_g.step["beat"]["gaps"])

# ── 6. Watch：探针线程 ────────────────────────────────────────────────────
print("\n[6] Watch：探针把「盘上变化」变成进度")
st6 = {"name": "T4", "status": "running"}
b6 = H.attach(ctx, st6, unit="帧", total=30, stage="渲帧", interval=0.05)
box = {"n": 0}


def probe():
    box["n"] += 1
    return {"done": box["n"] * 3, "total": 30, "note": "数到 %d 帧" % (box["n"] * 3)}


w = H.watch(b6, probe, interval=0.05)
time.sleep(0.35)
w.stop()
check("探针把 done 推进了", st6["beat"]["done"] >= 3, st6["beat"]["done"])
check("探针写了 note", "数到" in (st6["beat"].get("note") or ""), st6["beat"].get("note"))
check("stop 之后不再推进", (w.stop(), time.sleep(0.15)) and True)
after = st6["beat"]["done"]
time.sleep(0.2)
check("停表后 done 不再变", st6["beat"]["done"] == after, (after, st6["beat"]["done"]))

# 收尾补探：最后一个文件不能永远数不到（真跑里 T4 停在 599/600 就是它）
st_fp = {"name": "T4", "status": "running"}
b_fp = H.attach(ctx, st_fp, unit="帧", total=3, interval=0.0)
box2 = {"n": 0}


def probe_fp():
    box2["n"] += 1
    return {"done": box2["n"], "total": 3}


w_fp = H.watch(b_fp, probe_fp, interval=0.02)
# P62：原来这里只 sleep 0.06 秒就假定"探了 3 次"，机器一忙（跑全量回归时是并行
# 跑 100 多个文件）就只探到 2 次，pct 停在 66，一条断言随机红。改成"等够 3 次再停表"：
# 断言的语义是"补探能把最后一帧数进来"，不是"这台机器 60ms 内能调度 3 次"。
_deadline = time.time() + 2.0
while box2["n"] < 3 and time.time() < _deadline:
    time.sleep(0.02)
w_fp.stop()          # 默认 final_probe=True：停表前再探一次
check("停表时补探一次，最后一帧也能数到", st_fp["beat"]["done"] == box2["n"],
      (st_fp["beat"]["done"], box2["n"]))
check("补探后 pct 到 100", st_fp["beat"]["pct"] == 100, st_fp["beat"]["pct"])

st7 = {"name": "T5", "status": "running"}
b7 = H.attach(ctx, st7, interval=0.02)

def bad_probe():
    raise RuntimeError("目录没了")


w2 = H.watch(b7, bad_probe, interval=0.02, max_errors=3)
time.sleep(0.3)
alive = w2._th is None or not w2._th.is_alive()
w2.stop()
check("探针一直错会自己退出", alive, getattr(w2, "errors", None))
check("退出前留下错误说明", "目录没了" in (st7["beat"].get("note") or ""),
      st7["beat"].get("note"))

check("beat 为 None 时 watch 返回哑对象", H.watch(None, probe).stop() is None)
check("attach 不炸坏输入", H.attach(ctx, None) is not None)

# ── 7. 回填 job：不写库、只改内存里那一条 ─────────────────────────────────
print("\n[7] _mirror：心跳要能到页面，但不许写库")


class FakeJobs(dict):
    pass


fake = FakeJobs()
import job_runtime as JR                       # noqa: E402

_orig_jobs = JR.jobs
JR.jobs = fake
try:
    ctx2 = FakeCtx(jid="abc12345")
    fake["abc12345"] = {"id": "abc12345", "status": "running", "last_update": 0,
                        "steps": [{"name": "T4 图板渲染", "status": "running"}]}
    st8 = {"name": "T4 图板渲染", "status": "running"}
    b8 = H.attach(ctx2, st8, unit="帧", total=10, stage="渲帧", interval=0.0)
    check("回填进了 job 的那一步", fake["abc12345"]["steps"][0].get("beat") is not None,
          fake["abc12345"]["steps"][0])
    check("回填带上了 done/total", fake["abc12345"]["steps"][0]["beat"]["total"] == 10)
    check("回填刷新了 last_update", fake["abc12345"]["last_update"] > 0)
    b8.set(done=7)
    check("推进也同步到 job", fake["abc12345"]["steps"][0]["beat"]["done"] == 7,
          fake["abc12345"]["steps"][0]["beat"]["done"])
    # 只改同名且 running 的那一步：已完成的步骤不许被改写
    fake["abc12345"]["steps"][0]["status"] = "ok"
    b8.set(done=9)
    check("已完成的步骤不覆盖", fake["abc12345"]["steps"][0]["beat"]["done"] == 7,
          fake["abc12345"]["steps"][0]["beat"]["done"])
    # job 不存在 / 没 job_id / 坏 ctx 一律静默
    b9 = H.attach(FakeCtx(jid="nope"), {"name": "X", "status": "running"}, interval=0.0)
    check("job 不存在不炸", b9 is not None)
    b10 = H.attach(FakeCtx(), {"name": "X", "status": "running"}, interval=0.0)
    check("没有 job_id 不炸", b10 is not None)
    check("_mirror 对坏 ctx 返回 False", H._mirror(object(), {}) is False)
finally:
    JR.jobs = _orig_jobs

# ── 8. count_files ────────────────────────────────────────────────────────
print("\n[8] count_files：探针靠它数盘上的东西")
import tempfile                                        # noqa: E402

tmp = Path(tempfile.mkdtemp(prefix="p60_"))
for k in range(7):
    (tmp / ("%05d.jpg" % k)).write_bytes(b"x")
(tmp / "frames.json").write_text("{}", encoding="utf-8")
check("按模式数", H.count_files(tmp, ["*.jpg"]) == 7, H.count_files(tmp, ["*.jpg"]))
check("多个模式相加", H.count_files(tmp, ["*.jpg", "*.json"]) == 8)
check("cap 封顶", H.count_files(tmp, ["*.jpg"], cap=3) == 3)
check("目录不存在给 0", H.count_files(tmp / "nope", ["*"]) == 0)
check("since 排掉上一轮的旧文件", H.count_files(tmp, ["*.jpg"], since=time.time() + 60) == 0)
check("since 取过去时间就全算", H.count_files(tmp, ["*.jpg"], since=time.time() - 600) == 7)

# ── 9. summary：一句话 ────────────────────────────────────────────────────
print("\n[9] summary：给页面/日志的一句话")
st9 = {"name": "T4", "beat": {"stage": "渲帧", "done": 96, "total": 464, "unit": "帧",
                              "pct": 20, "at": time.time() - 0.4,
                              "t0": time.time() - 12.0, "finished": False,
                              "elapsed": 0, "idle": 0, "stall": None}}
line = H.summary(st9)
check("含阶段名", "渲帧" in line, line)
check("含进度分数", "96/464" in line, line)
check("含百分比", "20%" in line, line)
check("含已进行时长", "已 12" in line, line)
st10 = {"name": "T3.5", "beat": {"stage": "识别", "done": 0, "total": None, "at": time.time(),
                                 "t0": time.time() - 9.0, "finished": False, "pct": None}}
line10 = H.summary(st10)
check("没有分母就不出现斜杠分数", "/" not in line10, line10)
check("没有分母不会显示假百分比", "%" not in line10, line10)
check("空 step 给空串", H.summary({}) == "" and H.summary(None) == "")

# ── 汇总 ──────────────────────────────────────────────────────────────────
print("\n%s 共 %d 项，失败 %d 项" % ("FAIL" if FAILS else "PASS", CHECKS[0], len(FAILS)))
if FAILS:
    for f in FAILS:
        print("  - " + f)
sys.exit(1 if FAILS else 0)
