# -*- coding: utf-8 -*-
"""⑨ 视频「连败 5 段 → 冷却 20 分钟 → 重试到全部完成」守卫（2026-11-26）。

旧策略：连续 5 段失败即熔断，本次任务余下段全部跳过。上游队满时 90 段里
白丢 80+ 段，用户得手动「单集重跑」逐段补。新策略：失败段重新入队，
连败 5 段冷却一轮（默认 20 分钟）后继续，直到队列清空。

判据：
  [1] 冷却默认 1200s；cfg.video_fail_cooldown_sec 可覆盖，非法/<=0 回落
  [2] 调度纯函数：成功不重排也不清零、失败累计，第 5 次失败触发冷却并清零
      （2026-12-19 起，中途成功不再重置累计——队列满时是「大面积失败＋零星成功」，
       按连续计数永远到不了阈值，实测 13 段 9 败一次冷却都没触发）
  [3] 多轮模拟：失败段不丢、队列最终清空、冷却轮次正确
  [4] 冷却等待：分片 sleep、刷心跳（看门狗 45min 无进度会杀任务）、
      倒计时可见、step 完成态
  [5] 冷却期间点停止：几秒内抛 _PipelineCancelled、step 标 cancelled
  [6] 结构锁：主循环是 while _queue + requeue，旧的 for/break 熔断已移除

用法：python scripts/selftest_video_retry.py
"""
import ast
import sys
import time as _real_time
from collections import deque
from pathlib import Path

# 统一路径锚点：tests/_paths.py 按标志文件向根，测试挪到更深层级也不会断。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, SCRIPTS as HERE, WEBAPP  # noqa: E402
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # tests/（P187：让 _src 可 import）
from _src import src_of  # noqa: E402  P187：拆包后按碎片拼回原文件文本
import board_video as board             # noqa: E402
import board_video               # noqa: E402
from job_runtime import _PipelineCancelled   # noqa: E402

passed = 0
failures = []


def check(cond, label, detail=""):
    global passed
    if cond:
        passed += 1
        print("  ✓ " + label)
    else:
        failures.append(label)
        print("  ✗ " + label + (("  ← " + detail) if detail else ""))


class FakeClock:
    """可注入的时钟：sleep 只推进虚拟时间，不真的等 20 分钟。"""

    def __init__(self, start=1000.0):
        self.t = start
        self.sleeps = []

    def time(self):
        return self.t

    def sleep(self, sec):
        self.sleeps.append(sec)
        self.t += sec

    def strftime(self, fmt):
        return _real_time.strftime(fmt)


def with_fake_clock(fn):
    clk = FakeClock()
    board_video.deps.time = clk
    try:
        return fn(clk)
    finally:
        board_video.deps.time = _real_time


print("[1] 冷却时长配置")
check(board.VIDEO_FAIL_STREAK == 5, "连败阈值默认 5 段", str(board.VIDEO_FAIL_STREAK))
check(board.VIDEO_COOLDOWN_SEC == 1200, "冷却默认 20 分钟", str(board.VIDEO_COOLDOWN_SEC))
check(board._video_cooldown_sec({}) == 1200, "cfg 空 → 1200s")
check(board._video_cooldown_sec({"video_fail_cooldown_sec": 45}) == 45, "cfg 整数覆盖")
check(board._video_cooldown_sec({"video_fail_cooldown_sec": "45"}) == 45, "cfg 字符串数字覆盖")
check(board._video_cooldown_sec({"video_fail_cooldown_sec": "abc"}) == 1200, "cfg 非法值回落默认")
for _bad in (0, -5):
    check(board._video_cooldown_sec({"video_fail_cooldown_sec": _bad}) == 1200,
          "cfg %s → 回落默认（禁止零冷却空转）" % _bad)

print("[2] 调度纯函数")
f = board._video_retry_on_result
check(f(0, 5, True) == (0, False, False), "成功 → 不重排")
check(f(3, 5, True) == (3, False, False),
      "中途成功 → 不重排、也不清零累计失败数（队列满时成败交错，清零会让冷却永不触发）")
check(f(0, 5, False) == (1, True, False), "第 1 次失败 → streak=1、重排队、不冷却")
check(f(3, 5, False) == (4, True, False), "第 4 次失败 → streak=4、不冷却")
check(f(4, 5, False) == (0, True, True), "第 5 次失败 → 重排队 + 触发冷却 + 清零")

print("[3] 多轮调度模拟（失败段不丢、队列清空）")
segs = [{"segment": "E01-%02d" % i} for i in range(7)]
q = deque(segs)
first_fail = {s["segment"] for s in segs[:5]}
streak = cools = attempts = 0
seen = set()
while q:
    s = q.popleft()
    attempts += 1
    seen.add(s["segment"])
    ok = s["segment"] not in first_fail
    if not ok:
        first_fail.discard(s["segment"])
    streak, requeue, cool = f(streak, 5, ok)
    if requeue:
        q.append(s)
    if cool:
        cools += 1
check(len(q) == 0, "所有段最终都完成，队列清空", "left=%d" % len(q))
check(seen == {s["segment"] for s in segs}, "7 段全部被处理过（没有漏段）")
check(attempts == 12, "7 段 + 5 次重试 = 12 次尝试", str(attempts))
check(cools == 1, "5 连败只触发 1 次冷却", str(cools))

# 永久失败场景：段必须一直留在队列里（不再「跳过」），冷却按每 5 次一轮
q2 = deque(segs[:5])
streak = cools = 0
for _ in range(10):
    s = q2.popleft()
    streak, requeue, cool = f(streak, 5, False)
    if _ < 2:
        check(requeue, "失败段重排队（第 %d 次）" % (_ + 1))
    if requeue:
        q2.append(s)
    if cool:
        cools += 1
check(len(q2) == 5, "连续失败时 5 段始终在队列（不丢段）", str(len(q2)))
check(cools == 2, "10 连败触发 2 轮冷却", str(cools))

print("[4] 冷却等待：分片 / 心跳 / 可见进度")


def _normal_wait(clk):
    beats, notices, steps = [], [], []
    board_video._video_cooldown(
        31, "J-TEST", steps, lambda: notices.append(1),
        reason="上游队列满", pending=["E01-01", "E01-02"],
        round_no=2, tick=5,
        sleep_fn=clk.sleep, beat_fn=lambda j: beats.append(j),
        cancel_fn=lambda j, w: None)
    return beats, notices, steps


beats, notices, steps = with_fake_clock(_normal_wait)
check(steps[0]["name"] == "⑨视频·冷却等待(第2轮)", "冷却 step 带轮次", steps[0]["name"])
check("上游队列满" in steps[0]["stdout"] and "E01-01" in steps[0]["stdout"],
      "冷却 step 写明原因与待重试段", steps[0]["stdout"])
check(steps[0]["status"] == "ok" and bool(steps[0]["finished_at"]), "冷却结束 step 转 ok")
check("开始第 3 轮重试" in steps[0]["stdout"], "stdout 告知下一轮", steps[0]["stdout"])
check(len(beats) == 7, "每次分片都刷心跳（7 次）", str(len(beats)))
check(all(b == "J-TEST" for b in beats), "心跳写的是本 job id")
check(notices and len(notices) >= 2, "倒计时进度会通知前端", str(len(notices)))


clk = FakeClock()
board_video.deps.time = clk
try:
    board_video._video_cooldown(31, "", [], lambda: None, tick=5,
                                sleep_fn=clk.sleep, beat_fn=lambda j: None,
                                cancel_fn=lambda j, w: None)
finally:
    board_video.deps.time = _real_time
check(clk.sleeps == [5, 5, 5, 5, 5, 5, 1],
      "分片 sleep 不超过 tick（5×6 + 1）", str(clk.sleeps))

print("[5] 冷却期间点停止")


def _cancel_wait(clk):
    calls = []
    steps = []

    def cancel(jid, where):
        if len(calls) >= 2:
            raise _PipelineCancelled("用户停止")
        calls.append(where)

    raised = False
    try:
        board_video._video_cooldown(1200, "J-TEST", steps, lambda: None, tick=5,
                                    sleep_fn=clk.sleep, beat_fn=lambda j: None,
                                    cancel_fn=cancel)
    except _PipelineCancelled:
        raised = True
    return raised, steps


raised, csteps = with_fake_clock(_cancel_wait)
check(raised, "停止信号冒泡为 _PipelineCancelled")
check(csteps[-1]["status"] == "cancelled", "取消时 step 标 cancelled", csteps[-1]["status"])

clk2 = FakeClock()
board_video.deps.time = clk2
try:
    n = [0]

    def cancel2(jid, where):
        n[0] += 1
        if n[0] >= 3:
            raise _PipelineCancelled("用户停止")

    try:
        board_video._video_cooldown(1200, "J-TEST", [], lambda: None, tick=5,
                                    sleep_fn=clk2.sleep, beat_fn=lambda j: None,
                                    cancel_fn=cancel2)
    except _PipelineCancelled:
        pass
finally:
    board_video.deps.time = _real_time
check(len(clk2.sleeps) <= 3 and sum(clk2.sleeps) <= 15,
      "几秒内响应停止，不会睡满 20 分钟", str(clk2.sleeps))

print("[6] 重试软上限：到点停，但不丢未试过的段")
check(board.VIDEO_FAIL_MAX_ROUNDS == 12, "默认 12 轮（约 4 小时）", str(board.VIDEO_FAIL_MAX_ROUNDS))
check(board._video_max_rounds({}) == 12, "cfg 空 → 12")
check(board._video_max_rounds({"video_fail_max_rounds": 3}) == 3, "cfg 整数覆盖")
check(board._video_max_rounds({"video_fail_max_rounds": "3"}) == 3, "cfg 字符串数字覆盖")
check(board._video_max_rounds({"video_fail_max_rounds": 0}) == 0, "0 = 不设上限（一直重试）")
check(board._video_max_rounds({"video_fail_max_rounds": "abc"}) == 12, "cfg 非法值回落 12")
check(board._video_max_rounds({"video_fail_max_rounds": -1}) == 12, "cfg 负数回落 12")

# 复刻主循环决策：7 段里前 5 段永久失败、后 2 段成功；上限 1 轮。
# 期望：冷却 1 轮后放弃这 5 段，但队列清空、后 2 段已跑过、告警只写一次。
all_segs = [{"segment": "S%d" % i} for i in range(7)]
q3 = deque(all_segs)
streak = cool_round = 0
give_up = failed_count = notified = 0
failed3, attempts3 = [], []
while q3:
    seg = q3.popleft()
    sid = seg["segment"]
    attempts3.append(sid)
    ok = sid in ("S5", "S6")
    streak, requeue, cool = f(streak, 5, ok)
    hit = bool(cool and 1 and cool_round >= 1)
    if hit:
        give_up = 1
    if requeue and not give_up:
        q3.append(seg)
    elif requeue:
        failed3.append(sid)
    if cool:
        if hit:
            if not notified:
                notified = 1
            continue
        cool_round += 1
        continue
check(len(q3) == 0, "到上限后队列仍清空（不会永远转）", str(len(q3)))
check(set(attempts3) == {s["segment"] for s in all_segs},
      "7 段全部至少试过一次（没白丢未尝试的段）")
check(attempts3.index("S6") < attempts3.index("S0", 7),
      "上限触发前，后面的成功段已经跑完")
check(set(failed3) == {"S%d" % i for i in range(5)} and len(failed3) == 5,
      "永久失败的 5 段全部记为放弃（顺序随队列轮转）", str(failed3))
check(notified == 1, "上限告警只写一次（不刷屏）")
check(attempts3.count("S0") >= 2, "放弃前确实重试过", str(attempts3.count("S0")))

print("[7] 结构锁（主循环不再熔断）")
src = src_of("board_video.py")
tree = ast.parse(src)
fn = next(n for n in tree.body
          if isinstance(n, ast.FunctionDef) and n.name == "generate_videos_for_board")
body = ast.get_source_segment(src, fn) or ""
check("while _queue:" in body, "主循环改成 while _queue（可多轮）")
check("_queue.append(seg)" in body, "失败段重新入队")
check("_video_cooldown(" in body, "连败触发冷却")
check("for _seg_i" not in body, "旧的 enumerate for 循环已移除")
check(not any(isinstance(n, ast.Break) for n in ast.walk(fn)),
      "函数内不再有 break（不会再跳段）")
check("VIDEO_FAIL_CIRCUIT" not in body, "旧熔断常量已移除")
check("_video_max_rounds(cfg)" in body and "_hit_limit" in body,
      "软上限决策进入主循环")
check("⑨视频·重试上限" in body and "⑨视频·未完成段" in body,
      "上限与未完成段都有明确告警 step")
check("_limit_notified" in body, "上限告警有一次性标记")

# ── [7] 崩溃找回：上次进程已提交上游、但没落盘的段，重启后不能再提一遍 ──
import tempfile  # noqa: E402
import img_cb    # noqa: E402

_tmp = Path(tempfile.mkdtemp(prefix="vh-recover-"))
(_tmp / "frames").mkdir()
img_cb.async_dir(_tmp).mkdir(parents=True, exist_ok=True)
(_tmp / "frames" / "E01-02.mp4").write_bytes(b"x" * 32)   # 已落盘：不该再等
img_cb.write_record(_tmp, {"task_id": "r@1", "run_id": "r", "asset_id": "E01-01",
                           "kind": "视频", "dest": str(_tmp / "frames" / "E01-01.mp4")})
img_cb.write_record(_tmp, {"task_id": "r@2", "run_id": "r", "asset_id": "E01-02",
                           "kind": "视频", "dest": str(_tmp / "frames" / "E01-02.mp4")})
img_cb.write_record(_tmp, {"task_id": "r@3", "run_id": "r", "asset_id": "E01-01",
                           "kind": "关键帧", "dest": str(_tmp / "frames" / "E01-01-c1.png")})
_got = board._recover_pending_async(_tmp)
check(_got == [("E01-01", str(_tmp / "frames" / "E01-01.mp4"))],
      "找回已提交未落盘的视频段（已落盘、非视频不返回）", str(_got))
check(board._recover_pending_async(_tmp / "nope") == [], "无 .img-async 目录时安全返回空")

print("\n结果：%d 项通过，%d 项失败" % (passed, len(failures)))
if failures:
    for name in failures:
        print("  FAIL " + name)
    sys.exit(1)
