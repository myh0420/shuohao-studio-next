#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P187 从 board_video.py 拆出的board 段清单：待渲段枚举、集号映射、画幅隔离、复查段确认

拆出原因：board_video.py 到 1909 行、41 个顶层符号，其中 generate_videos_for_board 一个函数
就占 994 行；② 视频段的预算/参考图/进度/清单/异步结算五件事全挤在同一个文件里，
每加一种兜底都要在 1900 行里找落点。按函数级依赖图切成 budget / probe / refs / progress /
catalog / asyncflow / generate 七块（组级 DAG 无环），本文件是 catalog 块。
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
import time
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

from job_runtime import (
    _PipelineCancelled, _check_cancelled, _current_job_id, run_checked,
    _beat_job,
)
from grade_concat import _find_ffmpeg, _find_ffprobe, _grade_single_clip



def list_board_seg_ids(board_file):
    """从 board.json 按 episode 顺序列出全部段 id（如 E01-01、E01-02）。
    纯函数、只读磁盘，供「只补未生成」与自测直接调用。读不到返回 []。"""
    try:
        data = json.loads(Path(board_file).read_text(encoding="utf-8"))
    except Exception:
        return []
    ids = []
    for ep in data.get("episodes") or []:
        for sg in ep.get("segments") or []:
            sid = str(sg.get("id") or "").strip()
            if sid and sid not in ids:
                ids.append(sid)
    return ids


def plan_missing_video_segs(board_file, frames_dir, min_bytes=1):
    """算出「还没生成成功」的视频段：board 里每个段对应 frames/<id>.mp4，
    文件不存在或小于 min_bytes 都算缺失。返回 (missing, existing) 两个有序列表。
    纯函数（只读磁盘），供 /api/regen-missing-videos 与自测共用。

    min_bytes 默认 1（空文件也算没生成）；判断口径与 ⑨ 主循环产出判据一致。
    """
    frames_dir = Path(frames_dir)
    missing, existing = [], []
    for sid in list_board_seg_ids(board_file):
        mp4 = frames_dir / (sid + ".mp4")
        try:
            ok = mp4.is_file() and mp4.stat().st_size >= min_bytes
        except OSError:
            ok = False
        (existing if ok else missing).append(sid)
    return missing, existing


def seg_ids_to_eps(seg_ids):
    """从段 id（如 E01-03、E12-01）提取集号列表（int，去重保序）；解析不出的忽略。
    用于「补缺失 / 单段重出」后只重拼受影响的集。纯函数，可直测。"""
    eps = []
    for sid in seg_ids or []:
        m = re.match(r"^E(\d+)-", str(sid))
        if m:
            ep = int(m.group(1))
            if ep not in eps:
                eps.append(ep)
    return eps


def quarantine_old_aspect_videos(frames_dir):
    """把旧画幅的段视频改名为 ``*.old-aspect.mp4``，返回改名条数。

    ⑦ 改画幅后旧段视频仍是旧宽高，⑨ 的「已有就沿用」会把它们拼进新片。
    改名 = 隔离：沿用判定失效（文件不在原名上）、⑪ 也找不到旧文件，
    但原文件仍在磁盘上可回溯。重复调用幂等（已隔离的跳过）。
    """
    moved = 0
    d = Path(frames_dir)
    if not d.is_dir():
        return 0
    for v in sorted(d.glob("E*-*.mp4")):
        if v.name.endswith(".old-aspect.mp4"):
            continue
        t = v.with_name(v.name[:-4] + ".old-aspect.mp4")
        try:
            if not t.exists():
                v.rename(t)
                moved += 1
        except Exception:
            pass
    return moved


def _confirmed_segments(run_dir):
    """读用户在投产清单里确认过的段数（<run>/.plan-confirm.json）。

    创建任务时由 /api/run 落盘（只有前端带 plan_hash 的提交才有）。老任务没有
    这个文件 → 返回 None → 不做漂移检查，行为与从前一字不差。
    """
    try:
        p = Path(run_dir) / ".plan-confirm.json"
        if not p.is_file():
            return None
        d = json.loads(p.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else None
    except Exception:
        return None


def _check_confirmed_segments(board_file, steps, _notify, only_eps=None, only_segs=None):
    """⑨ 段数漂移闸门：实际段数 > 确认段数 → 阻断提交（返回 True 表示已阻断）。

    为什么要有它（2026-12-19）：
        清单里报的是「预估 12 段」，⑦ 切镜可能切成 20 段。用户是按 12 段点的确认，
        多出的 8 段就是没人审过的花费。这里在提交前拦一次，差多少写得清清楚楚。
        少花（actual < want）一律放行——省下的不算事故。
    单集/单段重跑只提交子集，不与全量确认值比对，直接放行。
    """
    if only_eps or only_segs:
        return False
    try:
        run_dir = Path(board_file).parent.parent
        conf = _confirmed_segments(run_dir)
        if not conf:
            return False
        want = int(conf.get("segments") or 0)
        if want <= 0:
            return False
        board = json.loads(Path(board_file).read_text(encoding="utf-8"))
        actual = sum(len(e.get("segments") or []) for e in board.get("episodes") or [])
    except Exception:
        return False
    if actual <= want:
        return False
    steps.append({"name": "⑨投产确认", "status": "error",
                  "plan_gate": {"want": want, "actual": actual},
                  "stderr": ("实际段数 %d 超过确认时的 %d 段（多出 %d 段）：⑦ 重切把段数放大了，"
                             "为不超出确认过的花费，本次没有提交任何段。请先确认新的段数再跑本步。"
                             % (actual, want, actual - want))})
    try:
        _notify()
    except Exception:
        pass
    return True
