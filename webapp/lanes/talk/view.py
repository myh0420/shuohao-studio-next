#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P185 从 talk.py 拆出的只读视图：从盘上还原一条口播记录的 steps / 分镜 / 成片账

拆出原因：talk.py 到 2284 行、64 个函数，T5 一个函数就 239 行，改一处要翻半本书。
按函数级依赖图（0 个多节点强连通分量）切成 core / view / beats / probe / finalcache /
steps_text / steps_board / motion / finalize 九块，本文件是 view 块。
函数体与原文件逐字一致，只是搬了位置。

依赖 `core`。对外统一由 talk.py 门面 re-export，`from lanes.talk import xxx` 一行不用改。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import talk_core
import check_talk
import publish                       # P57：产物发布契约（临时文件 → 校验 → 原子换名）
from pipeline import Step
from job_runtime import _PipelineCancelled

from lanes import snapshot as _snap
from lanes import media_bridge as _mb   # P36：P30 原语层接线（失败自动退回旧实现）
from lanes import heartbeat as _hb      # P60：阶段心跳（"第几帧/多久没动"，失败静默）


from .core import (  # noqa: F401  P185 拆分后按依赖图引用
    _STEP_KEY,
)

def _shot_image(out, sid):
    """帧图优先（烧了字幕），没有就用图板原图。"""
    for sub in ("frames", "boards"):
        p = Path(out) / sub / (str(sid) + ".png")
        if p.is_file():
            return p
    return None


def _view_from_disk(out):
    """目录现状 → 详情页要的结构（和快照里存的结构一致，前端只需要认一套）。"""
    out = Path(out)
    voice = _snap.json_or_empty(out / "voice.json")
    plan = _snap.json_or_empty(out / "shot_plan.json")
    rep = _snap.json_or_empty(out / "talk_report.json")
    metrics = rep.get("metrics") or {}
    info = rep.get("info") or {}

    shots = []
    for sh in (plan.get("shots") or []):
        sid = str(sh.get("id") or "")
        img = _shot_image(out, sid)
        shots.append({
            "id": sid,
            "prop": sh.get("prop") or "",
            "board": sh.get("board") or "",
            "in": float(sh.get("in") or 0),
            "out": float(sh.get("out") or 0),
            "dur": float(sh.get("dur") or 0),
            "from_sentence": sh.get("from_sentence") or 0,
            "to_sentence": sh.get("to_sentence") or 0,
            "effects": sh.get("effects") or [],
            "image_rel": str(img.relative_to(out)).replace("\\", "/") if img else "",
        })

    def shots_of(idx):
        return [x["id"] for x in shots
                if int(x["from_sentence"] or 0) <= idx <= int(x["to_sentence"] or 0)]

    sentences = []
    for n in (voice.get("sentences") or []):
        i = int(n.get("i") or 0)
        sentences.append({
            "i": i,
            "text": n.get("text") or "",
            "start": float(n.get("start") or 0),
            "end": float(n.get("end") or 0),
            "dur": float(n.get("dur") or 0),
            "chars": n.get("chars") or len(n.get("text") or ""),
            "silent": bool(n.get("silent")),
            "shots": shots_of(i),
        })

    mp4 = out / "final" / "E01.mp4"
    # P159：背景层账。T4 早就会把 `art/<镜号>.png` 贴到版式下面（P84），压暗与对比度
    # 也是自适应（P86），但「这一版几镜带图」只落在 frames/t4.json 里，页面从来没提过。
    # 后果是没放素材的片子看着"本来就该这么素"，人也就不知道把图放进去画面就有场景。
    _t4 = _snap.json_or_empty(out / "frames" / "t4.json") or {}
    _t4c = _t4.get("child") or {}
    _art = {"n": _t4c.get("art_n"), "shots": len(shots or []),
            "fallback": _t4c.get("art_fallback_n"),
            "mode": _t4.get("mode") or ""}
    checks = {
        "ok": rep.get("ok"),
        "problems": rep.get("problems") or [],
        "warnings": rep.get("warnings") or [],
        "coverage_pct": (metrics.get("coverage") or {}).get("pct"),
        "missing_cues": (metrics.get("coverage") or {}).get("missing") or [],
        "av_drift_sec": (metrics.get("av") or {}).get("drift_sec"),
        "av_tolerance": (metrics.get("av") or {}).get("tolerance"),
        "silence_pct": round((metrics.get("silence") or {}).get("ratio") * 100, 1)
        if (metrics.get("silence") or {}).get("ratio") is not None else None,
        "silence_max_run": (metrics.get("silence") or {}).get("max_run"),
        "lufs": (metrics.get("loudness") or {}).get("lufs"),
        "tp": (metrics.get("loudness") or {}).get("tp"),
        "cps": (metrics.get("pace") or {}).get("cps"),
        # P159 成片体检：这几格由 lanes/mediacheck.py 落在 info.media 里。
        # 前端只读这些平面字段，不必自己再钻 media 的嵌套；spans 留给详情展开。
        "media": (info.get("media") or None),
        "black_longest": ((info.get("media") or {}).get("black") or {}).get("longest"),
        "black_total": ((info.get("media") or {}).get("black") or {}).get("total"),
        "hum": ((info.get("media") or {}).get("hum") or {}).get("hum"),
        "zcr": ((info.get("media") or {}).get("hum") or {}).get("zcr"),
        "av_track_diff": (info.get("media") or {}).get("av_diff"),
        # P159 背景层：几镜贴了插画底（0/n = 这一版是纯色底，不是画风问题，是没放素材）
        "art": _art,
        "shots": metrics.get("shots"),
        "at": rep.get("at") or "",
    }
    return {
        "voice": {
            "engine": voice.get("engine") or "",
            "voice": voice.get("voice") or "",
            "rate": voice.get("rate") or "",
            "gap": voice.get("gap") or 0,
            "total_sec": voice.get("total_sec") or 0,
            "concat_drift": voice.get("concat_drift") or 0,
            "cps": voice.get("cps"),
            "silent_count": voice.get("silent_count") or 0,
        },
        "plan": {
            "ar": plan.get("ar") or "",
            "style_set": plan.get("style_set") or "",
            "min_shot": plan.get("min_shot") or 0,
            "max_shot": plan.get("max_shot") or 0,
            "total_sec": plan.get("total_sec") or 0,
        },
        "narration": {
            "chars": _snap.json_or_empty(out / "narration.json").get("chars") or 0,
            "count": len(_snap.json_or_empty(out / "narration.json").get("sentences") or []),
        },
        "sentences": sentences,
        "shots": shots,
        "checks": checks,
        "report": {
            "at": rep.get("at") or "",
            "ok": rep.get("ok"),
            "problems": rep.get("problems") or [],
            "warnings": rep.get("warnings") or [],
            "info": info,
        },
        "final": {
            "mp4_bytes": mp4.stat().st_size if mp4.is_file() else 0,
            "ass": (out / "final" / "E01.ass").is_file(),
            "duration": info.get("total_sec") or voice.get("total_sec") or 0,
        },
    }


def step_marks(steps):
    """job.steps → {"t1": "ok", "t2": "cancelled"}。

    快照里只记到"跑完/跳过"的那几步；取消/超时是运行时在外面补的半步，
    要拿 job 当前的 steps 覆盖一遍，详情才不会把"取消"说成"没记录"。
    """
    marks = {}
    for st in (steps or []):
        key = _STEP_KEY.get(str(st.get("name") or "").split(" ")[0])
        if key:
            marks[key] = st.get("status") or ""
    return marks


def load_talk_view(out_dir, jid, limit=8):
    """详情页数据源：本条 job 的快照 > 目录现状。

    返回 {"voice","plan","narration","sentences","shots","checks","report","final",
          "snapshot","runs","marks","notes"}；`shots[].image` 是绝对路径（没有图就是空串）。
    """
    out = Path(out_dir)
    snapdoc = _snap.read_snap(out, jid)
    used = bool(snapdoc.get("_snapshot"))
    if used:
        view = {
            "voice": snapdoc.get("voice") or {},
            "plan": snapdoc.get("plan") or {},
            "narration": snapdoc.get("narration") or {},
            "sentences": snapdoc.get("sentences") or [],
            "shots": snapdoc.get("shots") or [],
            "checks": snapdoc.get("checks") or {},
            "report": snapdoc.get("report") or {},
            "final": snapdoc.get("final") or {},
            "req": snapdoc.get("req") or {},
        }
    else:
        view = _view_from_disk(out)

    shots = []
    for sh in view["shots"]:
        img = ""
        rel = sh.get("image_rel") or ""
        if rel:
            p = out / rel
            if p.is_file():
                img = str(p)
        elif sh.get("id"):
            p2 = _shot_image(out, sh["id"])
            img = str(p2) if p2 else ""
        row = {k: sh.get(k) for k in ("id", "prop", "board", "in", "out", "dur",
                                      "from_sentence", "to_sentence", "effects")}
        row["image"] = img
        shots.append(row)
    view["shots"] = shots
    view["snapshot"] = used
    view.setdefault("req", {})
    view["marks"] = snapdoc.get("marks") or {}
    view["notes"] = snapdoc.get("notes") or {}
    view["runs"] = _snap.runs(out, current=jid, limit=limit)
    # 和"这个目录上一次跑"比一比：改稿到底有没有用，一屏看得出来
    try:
        prev = _snap.prev_run(out, current=jid, limit=limit)
        if prev:
            cur = {
                "sentences": len(view.get("sentences") or []),
                "shots": len(view.get("shots") or []),
                "total_sec": float((view.get("voice") or {}).get("total_sec") or 0)
                or float((view.get("plan") or {}).get("total_sec") or 0),
                "mp4_bytes": int((view.get("final") or {}).get("bytes")
                                 or (view.get("final") or {}).get("mp4_bytes") or 0),
            }
            view["diff"] = _snap.diff(_snap.read_snap(out, prev["id"]), cur)
            view["diff"]["prev_jid"] = prev["id"]
        else:
            view["diff"] = {}
    except Exception:
        view["diff"] = {}
    return view
