#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P186 从 board.py 拆出的排期分配：秒数分配、beat 分发、recipe 归一、镜头分段

拆出原因：board.py 到 2031 行、44 个函数，⑦ 分镜一步就横跨装配、洗提示词、校验、落盘四件事。
按函数级依赖图（0 个多节点强连通分量）切成 core / plan / shots / episodes / checks / report /
generate 七块，本文件是 plan 块。函数体与原文件逐字一致，只是搬了位置。

依赖 （无）。对外统一由 board.py 门面 re-export，`from board import xxx` 一行不用改。
"""

import json
import math as _math
import os
import re
import subprocess
import sys
import time
import uuid
import threading
from pathlib import Path

_WEBAPP_DIR = Path(__file__).resolve().parents[1]
if str(_WEBAPP_DIR) not in sys.path:
    sys.path.insert(0, str(_WEBAPP_DIR))

from app_state import NODE, PROJECT_ROOT, SCRIPTS_DIR, SKILLS_DIR, JOBS_DIR, CONFIG_FILE
# P5 增强名字解析检查发现：_generate_storyboard_agnes 的嵌套修复闭包会用到
# _llm_chat / _loads_llm，generate_videos_for_board 用 time.strftime 记步骤时间；
# P4 搬运时漏了这三个 import（只在特定分支运行时才 NameError）。
from text_utils import _loads_llm
from llm import _llm_chat, llm_concurrency, parallel_map
from qc_loop import parse_qc_results, pick_first_frame
from runlock import _safe_unlink

# grade_concat 在 scripts/ 下；server.py 启动时插过，独立 import 时这里补上。
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from job_runtime import (
    _PipelineCancelled, _check_cancelled, _current_job_id, _job_cancelled, run_checked,
    _beat_job,
)
from story_bible import build_bible, generic_look
from cast_anchor import looks_group as _looks_group_char
from grade_concat import _find_ffmpeg, _find_ffprobe, _grade_single_clip
# 引擎族判定：与 provider_gen 共用，确保提示词协议与底层引擎一致
from model_manifest import resolve_engine_family
# 告警 sidecar：报告页顶部的「执行告警」面板读它（run_warnings 零依赖）
from run_warnings import write_run_warnings
from upstream_health import write_upstream_health

from board_video import _wait_keyframe_async  # noqa: F401



def _assign_seconds(n, T, dlg, hi=5, dialogue_ceiling=10):
    """返回 n 个整数秒数，总和尽量贴近目标 T；每个分镜秒数 ≥ 其覆盖台词所需秒数。

    - 纯画面分镜（无台词）：秒数锁定在 [2, hi]（hi 由用户「每段时长」决定，默认 5）。
    - 带台词的分镜：允许放宽到「能装下台词」的上限 = min(dialogue_ceiling, ceil(dlg+0.3))，
      这样 dialogue-fit 门天然成立（短剧里长台词单机位 6–10 秒是常态，不该被 2–5 秒硬压）。
    dialogue_ceiling 默认 10，是单条长台词镜头的上限（超过则视为脚本台词本身过长，交给门提示）。
    """
    lo = 2
    hi = max(lo + 1, int(hi))
    dialogue_ceiling = max(hi + 1, int(dialogue_ceiling))
    if n <= 0:
        return []
    T = max(n * lo, min(n * hi, int(round(T))))

    def _dlg(i):
        return (dlg[i] or 0) if i < len(dlg) else 0

    def _cap(i):
        # 该分镜的秒数上限：有长台词时放宽到能装下台词，否则守 hi
        d = _dlg(i)
        if d <= hi:
            return hi
        return min(dialogue_ceiling, _math.ceil(d + 0.3))

    # 先按台词需求给每个分镜一个下限（带长台词者放宽到能装下）
    vals = [max(lo, min(_cap(i), _math.ceil(_dlg(i) + 0.3))) for i in range(n)]
    s = sum(vals)
    # 目标秒数不得低于已分配的台词下限之和
    T = max(s, min(T, n * hi))
    rem = T - s
    i = 0
    guard = 0
    while rem != 0 and guard < 20000:
        guard += 1
        if rem > 0:
            if vals[i] < _cap(i):
                vals[i] += 1
                rem -= 1
            i = (i + 1) % n
        else:
            if vals[i] > lo:
                vals[i] -= 1
                rem += 1
            i = (i + 1) % n
    return vals
def _normalize_recipes(slots, cards_by_id, max_sec):
    """把 LLM 给的 recipe 建议收敛成「一定能过连排门」的引用。

    只改 sl['recipe']：无效 id 清空、跨场断开、超出卡片 cuts 区间的长 run 截断、
    会被 _group_segments 拆到不同段的 run 整组降级。分组逻辑本身不动——
    与其强行把段撑大违反 segment-cap 门，不如降级为不引用。
    """
    if not cards_by_id:
        for sl in slots:
            sl.pop('recipe', None)
        return
    for sl in slots:
        rid = str(sl.get('recipe') or '').strip()
        if rid in cards_by_id:
            sl['recipe'] = rid
        else:
            sl.pop('recipe', None)
    # 预演一次分组，记住每格会落进第几段；连排门是「段内连续同 id」判的
    gid = {}
    for gi, grp in enumerate(_group_segments(slots, max_sec=max_sec, max_cuts=5)):
        for sl in grp:
            gid[id(sl)] = gi
    i, n = 0, len(slots)
    while i < n:
        rid = slots[i].get('recipe') or ''
        if not rid:
            i += 1
            continue
        j = i
        while (j + 1 < n and slots[j + 1].get('recipe') == rid
               and slots[j + 1].get('sceneIndex') == slots[i].get('sceneIndex')):
            j += 1
        run = j - i + 1
        cuts = (cards_by_id.get(rid) or {}).get('cuts') or [1, 1]
        try:
            lo, hi = int(cuts[0]), int(cuts[1]) if len(cuts) > 1 else int(cuts[0])
        except (TypeError, ValueError, IndexError):
            lo, hi = 1, 1
        segs = {gid.get(id(slots[k])) for k in range(i, j + 1)}
        if run < lo or len(segs) > 1:
            # 连排不够格 / 跨段 → 整组降级，不伪造镜头
            for k in range(i, j + 1):
                slots[k].pop('recipe', None)
        elif run > hi:
            # creative[i % n_cr] 循环复用可能让一整集都挂同一张卡，截断到卡片上限
            for k in range(i + hi, j + 1):
                slots[k].pop('recipe', None)
        i = j + 1
def _group_segments(slots, max_sec=15, max_cuts=5):
    segs = []
    cur = []
    cur_sec = 0
    for c in slots:
        if cur and (cur_sec + c['seconds'] > max_sec or len(cur) >= max_cuts
                    or cur[0]['sceneIndex'] != c['sceneIndex']):
            segs.append(cur)
            cur = []
            cur_sec = 0
        cur.append(c)
        cur_sec += c['seconds']
    if cur:
        segs.append(cur)
    return segs
def _distribute_beats(B, n, beat_secs=None, dialogue_ceiling=10):
    """把 1..B 连续切成 n 段（每段 [from,to]，1-based，连号不漏）。

    beat_secs 可选：第 i 拍的台词秒数（非台词给 0）。给了之后，若按拍号均分
    出现「某段台词累计 > dialogue_ceiling」的超载段，就用 DP 在同样 n 段内
    重划分边界，最小化最大段台词负载——让长台词各自成镜，而不是被均分硬绑
    进同一 cut 触发 dialogue-fit 门失败（越过 ceiling 的 load 装不进任何镜头）。

    只在「有超载」时才重排：没有超载 / 没给 secs 时维持原均分，避免无谓改动
    每镜认领的拍号（那会连带改变 LLM 生成的画面/H3 提示词与拍子的对应）。
    """
    if n <= 0:
        return []
    if B <= 0:
        return []
    bounds = []
    for j in range(1, n + 1):
        start = (B * (j - 1)) // n + 1
        end = max(start, (B * j) // n)
        bounds.append([start, end])
    bounds[-1][1] = B
    bounds = [(a, b) for a, b in bounds]

    if not beat_secs or n >= B:
        return bounds
    secs = [float(beat_secs[i]) if i < len(beat_secs) and beat_secs[i] else 0.0 for i in range(B)]
    cap = max(1.0, float(dialogue_ceiling))
    prefix = [0.0] * (B + 1)
    for i in range(B):
        prefix[i + 1] = prefix[i] + secs[i]

    def _over(bds):
        return any(prefix[b] - prefix[a - 1] > cap + 1e-9 for a, b in bds)

    if not _over(bounds):
        return bounds

    # DP：dp[k][i] = 前 i 拍切成 k 段时的最小「最大段负载」；同时记录切点以便回溯。
    # 约束每段至少 1 拍（j 从 k-1 起、到 i-1 止），保证段数恰好 n、连号不漏。
    INF = float("inf")
    prev = [INF] * (B + 1)
    choice = [[0] * (B + 1) for _ in range(n + 1)]
    for i in range(1, B + 1):
        prev[i] = prefix[i]  # k=1：整段
    for k in range(2, n + 1):
        cur = [INF] * (B + 1)
        for i in range(k, B + 1):  # 前 i 拍切成 k 段，至少 k 拍
            best, best_j = INF, k - 1
            for j in range(k - 1, i):  # 末段 [j+1, i]，前 k-1 段占 [1, j]
                v = max(prev[j], prefix[i] - prefix[j])
                if v < best - 1e-9:
                    best, best_j = v, j
            cur[i] = best
            choice[k][i] = best_j
        prev = cur

    if prev[B] == INF or prev[B] > cap + 1e-9:
        # 即便最优切分也超 ceiling（例如单句台词本身就 > ceiling）→ 那是台词
        # 本身过长，交给 line-length / dialogue-fit 门提示，不在这里硬切。
        return bounds

    out = []
    i = B
    for k in range(n, 0, -1):
        j = choice[k][i] if k > 1 else 0
        out.append((j + 1, i))
        i = j
    out.reverse()
    return out
