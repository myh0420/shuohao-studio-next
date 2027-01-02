#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P185 从 talk.py 拆出的步骤节拍：begin/attach/beat_done/end、force/skip、快照刷写

拆出原因：talk.py 到 2284 行、64 个函数，T5 一个函数就 239 行，改一处要翻半本书。
按函数级依赖图（0 个多节点强连通分量）切成 core / view / beats / probe / finalcache /
steps_text / steps_board / motion / finalize 九块，本文件是 beats 块。
函数体与原文件逐字一致，只是搬了位置。

依赖 `core`、`view`。对外统一由 talk.py 门面 re-export，`from lanes.talk import xxx` 一行不用改。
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
    _cfg,
)
from . import view as _view  # P185：走模块引用，测试打桩才能打到真身

def _beat_note_files(dir_path, patterns, total=None, stage="", since=None):
    """给 `ctx.run(beat=...)` 用的探针：数目录里落了多少个文件当进度（P60）。

    为什么不解析子进程 stdout：node 那侧逐帧打印的是 `  帧 12/464`（无方括号，
    现有 `[12/464]` 正则抓不到），改子进程格式又要连带改它的单测；而"帧文件写在盘上"
    是既成事实，父进程从另一条线程数得清清楚楚，也不受 stdout 缓冲影响。

    `since` 必须传（一般是"提交这一刻"）：目录里可能还躺着上一轮的帧，不排除掉就会
    先显示 100%（实际一帧没渲）、再随着子进程清旧帧一路倒退。
    """
    def _probe():
        return {"done": _hb.count_files(dir_path, patterns, since=since),
                "total": total, "stage": stage or None}
    return _probe


def _begin(ctx, name):
    st = {"name": name, "status": "running",
          "started_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    ctx.steps.append(st)
    ctx.notify()
    return st


# P61：直接 attach 的步骤（T3.5/T6，不走 ctx.run）要有人收尾。
# 不记句柄的后果是实测出来的：保活线程在步骤结束后还在每秒写台账，T3.5 明明 10 秒
# 就跑完，台账里却有 49 行、跨度 52 秒——比"没有台账"更坏，因为它看起来像真的。
_BEATS = {}


def _attach(ctx, st, **kw):
    """attach 的心跳必须能被 `_beat_done` 找到并收尾，所以句柄记在这里。"""
    b = _hb.attach(ctx, st, **kw)
    if b is not None:
        _BEATS[id(st)] = b
    return b


def _beat_done(st):
    """这一步结束了：心跳按"已完成"收尾（不再算停滞）。重复调用无害。

    `end` 必须钉住时间：读接口每次都用"现在"重算 elapsed，不钉的话一条 5 分钟前
    完成的步骤会显示"已 620.4s"（P60 第二轮在 T3.5 上实测到 182s→还在涨）。
    """

    b = st.get("beat") if isinstance(st, dict) else None
    if isinstance(b, dict):
        b["finished"] = True
        b["stall"] = False
        # 用"现在"，不是 b["at"]：stage-only 的步骤（T3.5/T6）中途没有探针，
        # at 还停在起步那一刻，拿它当结束时间会算出"已 0s"（真实 12 秒）。
        b["end"] = time.time()
    beat = _BEATS.pop(id(st), None)
    if beat is not None:
        try:
            beat.finish()      # 停保活线程 + 台账写 finish + 关台账
        except Exception:
            pass


def _end(ctx, st, status="ok", stdout="", stderr=""):
    _beat_done(st)
    st["status"] = status
    st["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    if stdout:
        st["stdout"] = str(stdout)[:2000]
    if stderr:
        st["stderr"] = str(stderr)[:2000]
        if status in ("warn", "fail"):
            ctx.warnings.append("%s: %s" % (st["name"], str(stderr)[:160]))
    _snap_flush(ctx)          # 每步跑完记一笔"这次跑出来的数"（失败不影响出片）
    ctx.notify()


_STEP_KEYS = ("t1", "t2", "t3", "t35", "t4", "t5", "t6")


def _force_step(ctx):
    """「只重跑这一步」（talk_force_step）——P24。

    为什么在 P19 的"整条重算"之外还要这一档：预测说出"这 5 步会沿用"之后，
    人真正想做的往往只有一件——"图板那张缺了，我要它重渲，别的别动"。
    整条 force 会把口播稿、语音轨一起重做（多花十几秒，还换了一版语音），太贵。

    这一档只让**这一步**的 skip 判据失效；下游照常按"产物比上游新就沿用"自动跟着重算
    （上游产物必然变新），所以不需要再单独点名下游。
    """
    v = (getattr(ctx, "cfg", None) or {}).get("talk_force_step")
    k = str(v or "").strip().lower()
    return k if k in _STEP_KEYS else ""


def _force(ctx, key=None):
    """「忽略已有产物重算」（talk_force）——P19；P24 起可按步骤（key='t4'）单独放行。

    talk 的每一步（T1 稿 / T2 语音 / T3 编排 / T4 图板 / T5 成片与逐镜片段）
    都靠"产物比上游新就沿用"来省时间。同一个目录只改语速、音色、动效再交一次，
    于是整条链全 skip、2 秒"完成"、数一个没变——分不清是"参数没影响"还是"根本没重算"。
    勾了 force 就让这些判据一律失效，照常跑一遍、覆盖写，不需要人先去删文件。
    兼容 True / "1" / "true" / "yes" 几种写法（前端传布尔，配置文件可能传字符串）。
    """
    v = (getattr(ctx, "cfg", None) or {}).get("talk_force")
    if isinstance(v, bool):
        on = v
    else:
        on = str(v).strip().lower() in ("1", "true", "yes", "on")
    if on:
        return True
    return bool(key) and _force_step(ctx) == key


def _skip(ctx, name, why):
    ctx.steps.append({"name": name, "status": "skip", "stderr": why,
                      "finished_at": time.strftime("%Y-%m-%d %H:%M:%S")})
    _snap_flush(ctx)          # 跳过也是一次"结论"，写进快照才看得出哪步沿用了
    ctx.notify()


def _t2_dead(ctx):
    """T2 是不是"一句都没出声"（P29）。

    P28 之前这只是一条 warn，流程继续把 186 帧渲完、把 6 秒静音片烧出来，
    90 秒里有 80 秒花在一条已知没声音的成片上。这里给后面每一步一个统一闸门：
    看了 T2 的结论再说要不要动手。
    """
    for st in reversed(list(getattr(ctx, "steps", None) or [])):
        if str(st.get("name") or "").startswith("T2"):
            return st.get("status") == "fail"
    return False


def _fresh(target, deps=(), json_ok=False):
    """target 比所有 deps 都新、且**内容能读**才算"已完成"。deps 缺失时返回 False。

    P57：以前只看 mtime + 非空。写端是 `write_text`（先截断再流式写），进程被打断时
    盘上留下的半截文件"又新又非空"，续跑就把它当成品——P54 之前 T5 被停过一次，
    `final/` 里两条没有 moov 的片段正是这么混进来的。所以：
      * 目标是 JSON 时（json_ok=True）必须能解析，半截 JSON 一律不算完成；
      * 目标是非 JSON 时仍然只判存在+非空，长度/时长的判定交给各自的 `_clip_ok` / `_probe`。
    """
    t = Path(target)
    if not t.exists() or t.stat().st_size <= 0:
        return False
    if json_ok and publish.read_json(t) is None:
        return False
    tm = t.stat().st_mtime
    for d in deps:
        p = Path(d)
        if not p.exists():
            return False
        if p.stat().st_mtime > tm:
            return False
    return True
_SNAP_ROWS = 300
# 快照里最多记多少字原始稿：够重跑（一集口播通常几百字），又不会把快照写成几 MB
_REQ_TEXT_MAX = 200000          # 句子/分镜各留多少行：够看全一条 40s 片，也不至于把快照撑到 MB


def _step_durs(steps):
    """这次运行每步花了多久（秒）→ {"t1": 8.0, ...}；跳过的不记（P26）。"""
    out = {}
    for st in (steps or []):
        if not isinstance(st, dict):
            continue
        key = _STEP_KEY.get(str(st.get("name") or "").split(" ")[0])
        if not key or st.get("status") in ("skip", "cancelled"):
            continue
        a, b = st.get("started_at"), st.get("finished_at")
        if not (a and b):
            continue
        try:
            d = (time.mktime(time.strptime(str(b), "%Y-%m-%d %H:%M:%S"))
                 - time.mktime(time.strptime(str(a), "%Y-%m-%d %H:%M:%S")))
        except Exception:
            continue
        out[key] = max(0.0, round(float(d), 1))
    return out


def _snap_flush(ctx):
    """把这一次跑出来的数并进快照。任何异常都吞掉——它坏了不能影响出片。"""
    try:
        out = Path(ctx.output_path)
        v = _view._view_from_disk(out)
        marks, notes = {}, {}
        for st in (getattr(ctx, "steps", None) or []):
            key = _STEP_KEY.get(str(st.get("name") or "").split(" ")[0])
            if not key:
                continue
            marks[key] = st.get("status") or ""
            brief = (st.get("stderr") or st.get("stdout") or "").strip()
            if brief:
                notes[key] = brief.replace("\n", " ")[:160]
        head = ""
        for sn in v["sentences"][:1]:
            head = (sn.get("text") or "")[:28]
        steps = getattr(ctx, "steps", None) or [{}]
        # 「这条是拿什么参数跑的」——重跑/对照要靠它，所以连原始文本一起记
        req = {}
        for k in ("aspect_ratio", "talk_render", "talk_baseline", "talk_engine",
                  "talk_voice", "talk_rate", "talk_gap", "talk_min_shot",
                  "talk_max_shot", "talk_motion", "talk_style", "talk_shot",
                  # 镜头配方（P32）：详情页/续跑要能回答"这条到底用了哪套镜头"
                  "talk_recipe", "talk_zoom", "talk_dir"):
            val = _cfg(ctx, k, "")
            req[k] = "" if val is None else str(val)
        req["talk_force"] = bool(_force(ctx))     # 这一条是不是"忽略产物重算"（P19）
        req["talk_force_step"] = _force_step(ctx)  # P24：只点了某一步重跑时记下来
        txt = getattr(ctx, "text", "") or ""
        if txt:
            req["text"] = txt[:_REQ_TEXT_MAX]
        part = {
            "req": req,
            "narration": v["narration"],
            "voice": v["voice"],
            "plan": v["plan"],
            "sentences": v["sentences"][:_SNAP_ROWS],
            "shots": v["shots"][:_SNAP_ROWS],
            "checks": v["checks"],
            "report": v["report"],
            "final": v["final"],
            "marks": marks,
            "notes": notes,
            "durs": _step_durs(steps),
            "run": {"shots": len(v["shots"]), "total_sec": v["final"]["duration"] or 0,
                    "note": head},
        }
        _snap.merge(out, getattr(ctx, "job_id", ""), part, lane="talk",
                    started_at=(steps[0] or {}).get("started_at") or "",
                    resume=bool(getattr(ctx, "resume", False)))
    except Exception:
        pass
