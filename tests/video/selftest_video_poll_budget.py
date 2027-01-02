# -*- coding: utf-8 -*-
"""⑨ 视频「已提交就等满，不被提交预算掐断」（2026-12-10 事故回归）。

现场：⑨视频-E01-01..05 全部 △「生成预算 240s」，⑨质感 全部跳过，本地 0 个 mp4；
而同时间的视频网关日志里一排「✓ 完成（4m43s / 6m42s）」。原因是每段总预算只有
240s：504 段里还没提交上的在 503/120s 退避里烧完，已经提交上的在轮询途中被掐断——
网关照样把片子出完，我们早已放弃，成品永远回不来。

判据：
  [1] video_poll_wait 默认 900，SHUOHAO_VIDEO_POLL_WAIT 可覆盖，非法回落默认
  [2] _begin_poll_phase 只在「提交成功之后」放宽 deadline：短预算被拉长、长预算不缩短、
      传 0 不动
  [3] 回归模拟：240s 提交预算 + 400s 出片，不调会抛「预算耗尽」，调了能等到
  [4] 提交阶段仍是快速失败（队列满不在本地空睡）
  [5] 五个视频 provider 的轮询循环都调用了 _begin_poll_phase（结构锁）
  [6] board_video._seg_wait_budget：默认 900、cfg 可覆盖、非法回落、负值夹到 60

用法：python tests/video/selftest_video_poll_budget.py
"""
import ast
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, WEBAPP  # noqa: E402

sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # tests/（P187：让 _src 可 import）
from _src import src_of  # noqa: E402  P187：拆包后按碎片拼回原文件文本
import provider_gen as pg   # noqa: E402
import board_video as board  # noqa: E402

passed = 0
failures = []


def check(cond, label, detail=""):
    global passed
    if cond:
        passed += 1
    else:
        failures.append("%s %s" % (label, detail))


class FakeClock:
    """替掉 provider_gen 的 time：让「等 400 秒」在测试里瞬间完成。"""

    def __init__(self):
        self.now = 1_000_000.0
        self.slept = 0.0

    def time(self):
        return self.now

    def sleep(self, s):
        self.now += float(s)
        self.slept += float(s)


def _with_clock(fn):
    real = pg.state.time
    clk = FakeClock()
    pg.state.time = clk
    try:
        return fn(clk)
    finally:
        pg.state.time = real
        pg.state._DEADLINE = None


def test_poll_wait():
    old = os.environ.pop("SHUOHAO_VIDEO_POLL_WAIT", None)
    try:
        check(pg.video_poll_wait() == 900, "收片预算默认 900s", str(pg.video_poll_wait()))
        os.environ["SHUOHAO_VIDEO_POLL_WAIT"] = "1200"
        check(pg.video_poll_wait() == 1200, "环境变量可覆盖", str(pg.video_poll_wait()))
        os.environ["SHUOHAO_VIDEO_POLL_WAIT"] = "abc"
        check(pg.video_poll_wait() == 900, "非法值回落 900", str(pg.video_poll_wait()))
        os.environ["SHUOHAO_VIDEO_POLL_WAIT"] = "0"
        check(pg.video_poll_wait() == 900, "0 视为未配置", str(pg.video_poll_wait()))
    finally:
        os.environ.pop("SHUOHAO_VIDEO_POLL_WAIT", None)
        if old is not None:
            os.environ["SHUOHAO_VIDEO_POLL_WAIT"] = old


def test_begin_poll_phase():
    def run(clk):
        # 无预算（max_wait=0 = 无限）时不该被改成有限值
        pg.state._DEADLINE = None
        pg._begin_poll_phase(0)
        check(pg.state._DEADLINE is None, "sec=0 时不改 deadline", str(pg.state._DEADLINE))

        # 短预算被拉长
        pg.state._DEADLINE = clk.now + 240
        pg._begin_poll_phase()
        check(abs(pg.state._DEADLINE - (clk.now + 900)) < 1e-6,
              "240s 提交预算 → 收片阶段拉长到 now+900",
              "%.0f" % (pg.state._DEADLINE - clk.now))

        # 长预算不缩短
        pg.state._DEADLINE = clk.now + 5000
        pg._begin_poll_phase()
        check(abs(pg.state._DEADLINE - (clk.now + 5000)) < 1e-6,
              "更长的 deadline 不被收片预算缩短", "%.0f" % (pg.state._DEADLINE - clk.now))

        # 显式秒数
        pg.state._DEADLINE = clk.now + 60
        pg._begin_poll_phase(300)
        check(abs(pg.state._DEADLINE - (clk.now + 300)) < 1e-6,
              "显式 sec 生效", "%.0f" % (pg.state._DEADLINE - clk.now))
    _with_clock(run)


def test_regression_240s_budget():
    """事故本体：240s 总预算 vs 400s 出片。"""
    def run(clk):
        pg.state._DEADLINE = clk.now + 240
        raised = ""
        try:
            while True:
                pg.errors._budget_sleep(8)      # 模拟每 8 秒轮询一次
                if clk.now > 1_000_000.0 + 400:
                    break
        except RuntimeError as e:
            raised = str(e)
        check("预算耗尽" in raised, "不调收片预算：400s 出片在 240s 被掐断", raised[:60])
        check(clk.slept < 245, "掐断发生在预算附近（不是白等 400s）", "%.0f" % clk.slept)

    _with_clock(run)

    def run2(clk):
        pg.state._DEADLINE = clk.now + 240
        pg._begin_poll_phase()           # 提交成功后调用
        raised = ""
        try:
            while clk.now < 1_000_000.0 + 400:
                pg.errors._budget_sleep(8)
        except RuntimeError as e:
            raised = str(e)
        check(not raised, "调了收片预算：400s 出片能等到", raised[:60])

    _with_clock(run2)


def test_submit_phase_still_fast_fail():
    """收片预算只放宽「已提交之后」：提交阶段该失败还是失败。"""
    def run(clk):
        pg.state._DEADLINE = clk.now + 240
        raised = ""
        try:
            pg.errors._budget_sleep(300)        # 提交阶段要多等 300s > 剩余预算
        except RuntimeError as e:
            raised = str(e)
        check("预算耗尽" in raised, "提交阶段仍快速失败（不空睡）", raised[:60])
    _with_clock(run)


def test_poll_call_sites():
    tree = ast.parse(src_of("scripts/provider_gen.py"))
    calls = [n for n in ast.walk(tree)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
             and n.func.id == "_begin_poll_phase"]
    check(len(calls) == 5, "五个视频 provider 都调用了收片预算", "实际 %d" % len(calls))

    owners = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_generate_with_key":
            if any(isinstance(c, ast.Call) and isinstance(c.func, ast.Name)
                   and c.func.id == "_begin_poll_phase" for c in ast.walk(node)):
                owners.append(node.name)
    check(len(owners) == 5, "调用点位于各 provider 的 _generate_with_key 内", str(len(owners)))


def test_seg_wait_budget():
    check(board._seg_wait_budget({}) == 360, "提交预算默认 360（队满时快速失败、留足 fallback）",
          str(board._seg_wait_budget({})))
    check(board._seg_wait_budget(None) == 360, "cfg 为 None 也回落 360")
    check(board._seg_wait_budget({"video_max_wait": 600}) == 600, "cfg 可覆盖提交预算")
    check(board._seg_wait_budget({"video_max_wait": "600"}) == 600, "字符串数字也认")
    check(board._seg_wait_budget({"video_max_wait": "abc"}) == 360, "非法值回落 360")
    check(board._seg_wait_budget({"video_max_wait": 0}) == 360, "0 视为未配置")
    check(board._seg_wait_budget({"video_max_wait": -5}) == 60, "负值夹到 60 下限")
    check(board._seg_wait_budget({"video_max_wait": 10}) == 60, "过小值夹到 60 下限")
    check(board._seg_wait_budget({"video_max_wait": 99999}) == 1800, "过大值夹到 1800")


def test_seg_poll_budget():
    check(board._seg_poll_budget({}) == 900, "收片预算默认 900", str(board._seg_poll_budget({})))
    check(board._seg_poll_budget(None) == 900, "cfg 为 None 也回落 900")
    check(board._seg_poll_budget({"video_poll_wait": 1200}) == 1200, "cfg 可覆盖收片预算")
    check(board._seg_poll_budget({"video_poll_wait": "abc"}) == 900, "非法值回落 900")
    check(board._seg_poll_budget({"video_poll_wait": 0}) == 900, "0 视为未配置")
    check(board._seg_poll_budget({"video_poll_wait": 5}) == 60, "过小值夹到 60 下限")
    check(board._seg_poll_budget({"video_poll_wait": 99999}) == 3600, "过大值夹到 3600")


def test_board_wires_env_and_timeout():
    """父进程硬超时必须 ≥ 两份预算之和，且收片预算要下发给子进程。"""
    src = src_of("board_video.py")
    check("SHUOHAO_VIDEO_POLL_WAIT" in src, "收片预算通过环境变量下发给 provider_gen")
    tree = ast.parse(src)
    fn = next((n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)
               and n.name == "generate_videos_for_board"), None)
    check(fn is not None, "找到 generate_videos_for_board")
    if fn is None:
        return
    assigned = {}
    for n in ast.walk(fn):
        if isinstance(n, ast.Assign):
            for t in n.targets:
                if isinstance(t, ast.Name) and t.id in ("VIDEO_MAX_WAIT", "VIDEO_POLL_WAIT",
                                                        "VIDEO_SEG_TIMEOUT"):
                    assigned[t.id] = n.value
    check(isinstance(assigned.get("VIDEO_SEG_TIMEOUT"), ast.BinOp),
          "硬超时由预算算出（不是写死常量）")
    names = {n.id for n in ast.walk(fn) if isinstance(n, ast.Name)}
    check({"VIDEO_MAX_WAIT", "VIDEO_POLL_WAIT"} <= names, "两份预算都在函数内使用")


def main():
    test_poll_wait()
    test_begin_poll_phase()
    test_regression_240s_budget()
    test_submit_phase_still_fast_fail()
    test_poll_call_sites()
    test_seg_wait_budget()
    test_seg_poll_budget()
    test_board_wires_env_and_timeout()
    total = passed + len(failures)
    if failures:
        print("selftest_video_poll_budget: %d/%d passed" % (passed, total))
        for f in failures:
            print("  ✗", f)
        return 1
    print("selftest_video_poll_budget: %d/%d passed" % (passed, total))
    return 0


if __name__ == "__main__":
    sys.exit(main())
