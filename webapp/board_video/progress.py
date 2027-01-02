#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P187 从 board_video.py 拆出的进度与熔断：连续失败计数、冷却等待、步骤 stdout 合并

拆出原因：board_video.py 到 1909 行、41 个顶层符号，其中 generate_videos_for_board 一个函数
就占 994 行；② 视频段的预算/参考图/进度/清单/异步结算五件事全挤在同一个文件里，
每加一种兜底都要在 1900 行里找落点。按函数级依赖图切成 budget / probe / refs / progress /
catalog / asyncflow / generate 七块（组级 DAG 无环），本文件是 progress 块。
函数体与原文件逐字一致，只是搬了位置。

依赖 （无）。对外统一由 board_video.py 门面 re-export，`import board_video` 一行不用改。

打桩纪律（P187）：本包所有对 time / job_runtime / grade_concat 的访问都走 `deps.xxx`
（`from . import deps as _deps`），不要在子模块里各自 import 这几个名字 ——
否则拆包后同一个名字会有好几份副本，测试打一处只改到一份，桩静默失效。
"""

import json
import re
import subprocess
import sys
from pathlib import Path

_WEBAPP_DIR = Path(__file__).resolve().parents[1]
if str(_WEBAPP_DIR) not in sys.path:
    sys.path.insert(0, str(_WEBAPP_DIR))

from app_state import PROJECT_ROOT, SCRIPTS_DIR, SKILLS_DIR
# P5 增强名字解析检查发现：_generate_storyboard_agnes 的嵌套修复闭包会用到
# _llm_chat / _loads_llm，generate_videos_for_board 用 time.strftime 记步骤时间；
# P4 搬运时漏了这三个 import（只在特定分支运行时才 NameError）。
from qc_loop import parse_qc_results, pick_first_frame

# grade_concat 在 scripts/ 下；server.py 启动时插过，独立 import 时这里补上。
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from job_runtime import _PipelineCancelled, _current_job_id  # noqa: F401
from grade_concat import _grade_single_clip  # noqa: F401
from . import deps as _deps  # noqa: F401  P187 打桩入口



# 告警 sidecar：报告页顶部的「执行告警」面板读它（run_warnings 零依赖）

# 拆分遗留：video helpers defined in board.py，在需要处做 lazy import（避免循环导入）

VIDEO_FAIL_STREAK = 5


def _video_retry_on_result(streak, threshold, ok):
    """纯函数：一段视频结束后的调度决策 → (new_streak, requeue, cooldown)。

    失败 → 一定重新入队；失败**累计**到阈值再触发一次冷却（并非“连续”）。

    为什么是累计而不是连续：2026-12-19 实测 13 段里 4 成 9 败，但成败交错
    （03✗04✗05✗06✗07✓08✗09✗10✓11✗…），旧的「成功即清零」让 streak 永远到不了 5，
    冷却重排一次都没触发，9 段素材直接作废。队列满的典型形态就是「大面积失败＋零星成功」，
    连续计数在这个分布下等于永远不触发。
    成功不清零：它不重排、不占额度，只是不能把已经攒下的失败账抹掉；冷却轮开始时由调用方置 0。
    抽成纯函数是为了让这条链能脱离 8765 独立单测。
    """
    if ok:
        return int(streak), False, False
    n = int(streak) + 1
    if n >= int(threshold):
        return 0, True, True
    return n, True, False


def _video_cooldown(seconds, job_id, steps, _notify, *, reason="", pending=(),
                    round_no=1, tick=5, sleep_fn=None, beat_fn=None, cancel_fn=None):
    """连败后的冷却等待：分片 sleep + 心跳 + 取消检查 + 倒计时进度。

    看门狗 45min 无进度会杀任务，20 分钟冷却必须持续刷 last_update；
    用户点「停止」也必须几秒内生效，不能睡满 20 分钟才响应。
    sleep_fn / beat_fn / cancel_fn 仅供单测注入，生产走 time.sleep /
    _beat_job / _check_cancelled。
    """
    seconds = max(0, int(seconds or 0))
    tick = max(1, min(int(tick or 5), 30))
    _sleep = sleep_fn or _deps.time.sleep
    _beat = beat_fn or _deps._beat_job
    _cancel = cancel_fn or (lambda jid, where: _deps._check_cancelled(jid, where))
    _jid = job_id or _current_job_id()
    _names = "、".join(str(x) for x in list(pending)[:12])
    _suffix = ("：" + _names) if _names else ""
    _t0 = _deps.time.time()
    step = {
        "name": "⑨视频·冷却等待(第%d轮)" % int(round_no),
        "status": "running",
        "started_at": _deps.time.strftime("%Y-%m-%d %H:%M:%S"),
        "stdout": ("%s；%d 分钟后自动重试，共 %d 段待处理%s"
                   % (reason, int(seconds / 60), len(pending), _suffix)),
    }
    steps.append(step)
    try:
        _notify()
    except Exception:
        pass
    try:
        _next_ui = 0.0
        while True:
            _left = seconds - (_deps.time.time() - _t0)
            if _left <= 0:
                break
            _cancel(_jid, "⑨视频冷却等待")
            try:
                _beat(_jid)
            except Exception:
                pass
            _sleep(min(float(tick), float(_left)))
            if _deps.time.time() >= _next_ui:
                step["stdout"] = ("冷却中 %.1f/%.1f 分钟；%d 段待重试%s（点「停止」可立即中断）"
                                  % ((_deps.time.time() - _t0) / 60.0, seconds / 60.0,
                                     len(pending), _suffix))
                _next_ui = _deps.time.time() + 30
                try:
                    _notify()
                except Exception:
                    pass
        _cancel(_jid, "⑨视频冷却等待")
        step["status"] = "ok"
        # 结束态也要留着原因/段名 —— 前端只显示最终 stdout，覆盖掉就成了
        # 「冷却完了」却不知道刚才为什么失败、下一轮重试哪些段。
        step["stdout"] = ("%s；冷却 %.0f 分钟结束，开始第 %d 轮重试（%d 段待处理）%s"
                          % (reason, seconds / 60.0, int(round_no) + 1,
                             len(pending), _suffix))
    except _PipelineCancelled:
        step["status"] = "cancelled"
        step["stderr"] = "冷却期间收到停止信号"
        step["finished_at"] = _deps.time.strftime("%Y-%m-%d %H:%M:%S")
        try:
            _notify()
        except Exception:
            pass
        raise
    step["finished_at"] = _deps.time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        _notify()
    except Exception:
        pass
    return True


def _merge_step_stdout(step, result_stdout, limit=2000):
    """把本次 stdout 并入 step，保留 rc=3 分支已写入的「已提交异步」说明。

    2026-11-27 实锤：原写法 `steps[-1]["stdout"] = steps[-1]["stdout"] or ...`
    在 rc!=3（正常出片 rc=0、或失败 rc=1）时，新建的 step 字典里根本没有
    `stdout` 键 → KeyError('stdout') → 被外层 except 吞成 status=error，步骤详情
    字面显示 `'stdout'`，⑨ 导出与全部同步视频段被误判失败（视频其实已出片）。
    用 .get() 读，键不存在时回落本次 stdout，两种退出码都不再抛。
    """
    return (step.get("stdout") or (result_stdout or "")[:limit])[:limit]
