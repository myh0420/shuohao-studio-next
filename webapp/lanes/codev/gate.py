#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P184 从 codev.py 拆出的门禁与版本：gate open/prev/rotate/rounds、versions、补丁最小镜数、分镜表

拆出原因：codev.py 到 3457 行、68 个函数，改一处要翻半本书；C6 一个函数就 561 行。
按函数级依赖图（0 个强连通分量）切成 core / gate / edit / render / prev / cost / steps
七块，本文件是 gate 块。函数体与原文件逐字一致，只是搬了位置。

依赖 core。对外统一由 codev.py 门面 re-export，`from lanes.codev import xxx` 一行不用改。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

import codev_plan
import codev_render
import publish
from pipeline import Step

from .core import (  # noqa: F401  P184 拆分后按依赖图引用
    _GATE_LOCK,
)

def gate_open(out_dir):
    """门是不是"开着却没人等"：gate.json 有 opened_at、没有 exit。

    P97 用它判断"这条任务的门是半路断的"——服务重启会把等门的线程带走，
    盘上的账却停在一半：既没有 confirm 也没有 timeout。这种门点确认也不会继续，
    页面必须直说，并给出"重开门"这条路。
    """
    try:
        doc = json.loads((Path(out_dir) / "gate.json").read_text(encoding="utf-8"))
    except Exception:
        return False
    return bool(doc.get("opened_at")) and not doc.get("exit")


def _gate_by(jid, default="ui"):
    """这次点确认/改表是谁按的：`ui`（页面按钮）/ `api`（脚本或接口）/ 调用方自带的名字。

    P98：账里只写"详情页按钮"等于没写——同一台机器上既有页面、也有取证脚本，
    事后要能分清"是人点的"还是"脚本推的"。
    """
    try:
        import job_runtime as _jrb
        v = _jrb._job_gate_by(jid)
        if v:
            return str(v)[:24]
    except Exception:
        pass
    return default


def patch_min_shot(out_dir):
    """这一轮改过表的最早一镜（1 起）；没改过返回 0。

    P98 续渲要它：改第 3 镜就只需要从第 3 镜的第一帧往后渲。
    P99 起它退成**兜底**：真正的起点按 `frames.json` 里存的逐镜指纹比出来
    （见 `render_plan`）。记账只在"盘上还没有指纹"时用，比如老任务第一次续渲。
    """
    try:
        doc = json.loads((Path(out_dir) / "gate.json").read_text(encoding="utf-8"))
    except Exception:
        return 0
    shots = []
    for e in (doc.get("events") or []):
        if e.get("ev") != "patch":
            continue
        try:
            s = int(e.get("shot") or 0)
        except Exception:
            s = 0
        if s > 0:
            shots.append(s)
    return min(shots) if shots else 0


def prefix_missing(frames, start, ext="jpg"):
    """续渲起点之前缺了哪几帧（P99）。

    续渲靠"前缀帧还在盘上"这个前提。前提破了不会报错，只会做出开头空一段的片——
    这种错最难查：片能播、时长对、账上还写着成功。所以渲之前必须点数。
    """
    frames = Path(frames)
    miss = []
    for i in range(0, max(0, int(start))):
        if not ((frames / ("%05d.%s" % (i, ext))).is_file()
                or (frames / ("%05d.jpg" % i)).is_file()
                or (frames / ("%05d.png" % i)).is_file()):
            miss.append(i)
    return miss


def versions_any(out_dir):
    """找出"版本帧最多"的那一镜，返回 (镜号, 版本列表)（P98）。

    为什么要扫目录而不是信"最后一次改表是哪一镜"：P97 真机撞到过——重开门之后
    改表记录被清了，详情就去问第 1 镜要版本，可版本在第 3 镜，于是"看全部 N 版"
    明明有文件却空着。问题的根子是"问错了镜"，不是"文件没了"。
    """
    d = Path(out_dir) / "frames" / "sample_prev"
    if not d.is_dir():
        return 0, []
    best = {}
    for p in sorted(d.glob("*_p*_v*.jpg")):
        name = p.name
        try:
            shot_no = int(name.split("_p", 1)[0])
            ver = int(name.rsplit("_v", 1)[1].split(".")[0])
        except Exception:
            continue
        best.setdefault(shot_no, []).append({"ver": ver, "file": name})
    if not best:
        return 0, []
    shot_no = max(best, key=lambda k: (len(best[k]), k))
    return shot_no, sorted(best[shot_no], key=lambda x: x["ver"])


def gate_rounds(out_dir):
    """把每一个门的账（这一轮 + 各 gate.prev<n>.json）读成一段一段（P98）。

    返回按轮次升序的列表，每轮带：档名、轮次、开门/关账时间、出口、改表次数、
    等了多少秒、重开累计。给"门的总览图"和 `ledger.json` 用。
    """
    out = Path(out_dir)
    files = []
    cur = out / "gate.json"
    if cur.is_file():
        files.append(cur)
    for p in sorted(out.glob("gate.prev*.json")):
        files.append(p)
    rounds = []
    for p in files:
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        evs = doc.get("events") or []
        patches = [e for e in evs if e.get("ev") == "patch"]
        # 同一镜改了两处，镜号只该出现一次——"改 3 处（第 3、3、3 镜）"读起来像三个镜。
        _shots = []
        for e in patches:
            if e.get("shot") is not None and e.get("shot") not in _shots:
                _shots.append(e.get("shot"))
        rounds.append({
            "file": p.name,
            "round": int(doc.get("round") or 1),
            "opened_at": doc.get("opened_at") or "",
            "closed_at": doc.get("closed_at") or "",
            "exit": doc.get("exit") or "",
            "patches": len(patches),
            "patch_shots": _shots,
            "waited": doc.get("waited"),
            "reopens_total": doc.get("reopens_total"),
        })
    rounds.sort(key=lambda r: (r.get("round") or 1, r.get("opened_at") or ""))
    return rounds


def versions(out_dir, shot_no):
    """这一镜留下的每一版帧（按第几次改排序）。给"看全部 N 版"用。"""
    d = Path(out_dir) / "frames" / "sample_prev"
    if not d.is_dir():
        return []
    pre = "%05d_p" % int(shot_no)
    out = []
    for p in sorted(d.glob(pre + "*_v*.jpg")):
        try:
            ver = int(p.name.rsplit("_v", 1)[1].split(".")[0])
        except Exception:
            continue
        out.append({"ver": ver, "file": p.name})
    return out


def reopen_count(out_dir):
    """这条任务重开过几次门（累计值，跨轮次）。"""
    try:
        doc = json.loads((Path(out_dir) / "gate.json").read_text(encoding="utf-8"))
    except Exception:
        return 0
    # 换过账的（有 reopens_total）用累计值；没换过账的（P96 的老任务）数事件。
    t = doc.get("reopens_total")
    if t is not None:
        try:
            return int(t)
        except Exception:
            pass
    return sum(1 for e in (doc.get("events") or []) if e.get("ev") == "reopen")


def gate_prev(out_dir):
    """当前这份门账是第几轮、上一轮的账收到了哪个文件名（P97-1c）。"""
    try:
        doc = json.loads((Path(out_dir) / "gate.json").read_text(encoding="utf-8"))
    except Exception:
        return {}
    out = {}
    try:
        out["round"] = int(doc.get("round") or 1)
    except Exception:
        out["round"] = 1
    if doc.get("prev"):
        out["prev"] = str(doc["prev"])
    return out


def gate_rotate(out_dir):
    """重开门之前，把上一轮的门账收起来，另起一份新账（P97-1c）。

    真机撞出来的：门票（`.jobs/<jid>.gate`）被 `gate_reset` 收走了，可门的账
    （产出目录里的 `gate.json`）还留在原地，新一轮的 `open` 直接追加进去。于是
    "重开门"之后导出的账里，上一轮的"确认放行"和这一轮的"开门"混在同一份，
    开门时间还是上一轮的——人看不出哪一轮是哪一轮，这份账等于白记。

    做法：旧账改名成 `gate.prev<n>.json`（运行期不裸删，安全守卫也这么要求），
    写一份新账，只带 `round` / `reopens_total`（累计次数，新账里只剩这一轮，次数
    得靠它接上）/ `prev`（上一轮的档名）/ 空的 `events`。返回这份新账。
    """
    with _GATE_LOCK:
        out = Path(out_dir)
        p = out / "gate.json"
        old = {}
        try:
            old = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(old, dict):
                old = {}
        except Exception:
            old = {}
        try:
            total = int(old.get("reopens_total") or 0)
        except Exception:
            total = 0
        if not total:
            total = sum(1 for e in (old.get("events") or []) if e.get("ev") == "reopen")
        prev_name = ""
        has_old = bool(old.get("opened_at") or old.get("events"))
        if has_old:
            n = 1
            while (out / ("gate.prev%d.json" % n)).exists():
                n += 1
            prev_name = "gate.prev%d.json" % n
            try:
                p.replace(out / prev_name)
            except Exception:
                prev_name = ""
        doc = {"v": 1, "round": (int(old.get("round") or 1) + 1) if old else 1,
               "reopens_total": total, "events": []}
        # P99：跨轮累计等待要接上。换账之后"这一轮等了多久"是新账在算，
        # 但"这条任务为了这部片一共等了多久"得跨轮相加，否则导出永远写着 0。
        # P100：接的必须是上一轮的**墙钟总数** `waited_total`，不是
        # `waited_before + waited`——后者里的 `waited` 只算"最后一次续期之后"，
        # 一轮里续期过一次，续期之前那几十秒就被吃了。第 13 轮真机就是这么丢的
        # 25.8 秒（104.3+9.9=114.2，而那一轮实际是 140.0）。老账没有
        # `waited_total` 时才退回那个近似算法。
        try:
            _tot = old.get("waited_total")
            if _tot is None:
                _tot = float(old.get("waited_before") or 0) + float(old.get("waited") or 0)
            _carry = float(_tot)
        except Exception:
            _carry = 0.0
        doc["waited_before"] = round(_carry, 1)
        if prev_name:
            doc["prev"] = prev_name
        try:
            publish.atomic_write_json(p, doc)
        except Exception:
            pass
        return doc


def edit_shots(out_dir):
    try:
        e = json.loads((Path(out_dir) / "edit.json").read_text(encoding="utf-8"))
        return list(e.get("shots") or [])
    except Exception:
        return []


def _short_table(edit):
    """要不要因为"表太短"跳过采样？这一批的答案是：不跳，只把数摆出来。

    P93 的报告里留过一条"短表采样不划算"。真去算这笔账：合法表的下限是
    `TOTAL_MIN=15 秒`，30fps 就是 450 帧；本机实测整段渲染 0.34 秒/帧 → 至少
    153 秒。而采样一镜一帧总开销 14～53 秒（含起浏览器）。省下来的仍是 100 秒以上，
    **没有哪张合法表便宜到不值得采样**。
    所以不加"自动跳过"的开关：那个开关只会在某些表上悄悄把门拆掉，而它省下的
    从来不是大头。这里改成把两个数一起交给页面（见 `_c3s_sample` 的 `cost`）。
    """
    return False


# ── C1 剪辑表 ─────────────────────────────────────────────────────────────
def _nosplit_block(out):
    """P117：这一片被"不收"掉的自动补词（片本地，一个 run 一份）。

    为什么会需要：P116 让词表自己扫本片文字补词，补得对不对没人能预先保证。
    出现"某个词收进来反而把一行断坏"的时候，唯一办法是改源码删——那就等于
    每一片都要人守着。这里给一个本地黑名单：页面上一颗「不收」写进
    `nosplit_block.json`，下次渲染场景就跳过它。
    """
    p = Path(out) / "nosplit_block.json"
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return []
    words = doc.get("words") if isinstance(doc, dict) else doc
    if not isinstance(words, list):
        return []
    return [str(w) for w in words if str(w or "").strip()]
