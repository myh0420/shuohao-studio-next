#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按 job 存"这一次运行的数"，给详情页当数据源。

为什么要有这个模块：续跑/复用都是**同一个产出目录接着写**（`ctx.output_path` 不变），
`voice.json`、`shot_plan.json`、`talk_report.json`、`probe.json` 这些文件记的是
"目录当前状态"，不是"某一次任务的状态"。于是换稿重跑之后打开上一条任务的详情，
看到的是最后一次的数——界面在说假话（P12 §8.2 登记，P13 先在拆片支路修掉）。

约定：
    <产出目录>/.snapshots/<job_id>.json

* 一条 job 一个文件；同一条 job 里多个步骤各写一次，**字典级合并**（后来的步骤不删前面写的）。
* 写快照是纯附带动作：任何异常都吞掉，坏快照不影响出片。
* 读不出来（写一半/被外部改坏）时按"没有快照"处理，调用方退回目录现状。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

SNAP_DIR = ".snapshots"


def json_or_empty(path):
    """读 JSON；不存在或读不出来都返回 {}（详情页宁可少显示，不能整页崩）。"""
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else {}
    except Exception:
        return {}


def snap_path(out_dir, jid):
    return Path(out_dir) / SNAP_DIR / ("%s.json" % str(jid or "adhoc"))


def read_snap(out_dir, jid):
    return json_or_empty(snap_path(out_dir, jid))


def merge(out_dir, jid, part, lane="", started_at="", resume=False):
    """把一段数据并进 <out>/.snapshots/<jid>.json。返回是否写成功（失败不抛）。"""
    try:
        p = snap_path(out_dir, jid)
        cur = json_or_empty(p)
        for k, v in (part or {}).items():
            if isinstance(v, dict) and isinstance(cur.get(k), dict):
                cur[k].update(v)
            else:
                cur[k] = v
        cur["_snapshot"] = {
            "jid": str(jid or "adhoc"),
            "lane": lane or (cur.get("_snapshot") or {}).get("lane") or "",
            "started_at": started_at or (cur.get("_snapshot") or {}).get("started_at") or "",
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "resume": bool(resume),
        }
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(cur, ensure_ascii=False, indent=1), encoding="utf-8")
        return True
    except Exception:
        return False


def brief(doc):
    """一份快照 → 能拿来比的几个数（缺的给 0，不抛）。"""
    doc = doc or {}
    narr = doc.get("narration") or {}
    voice = doc.get("voice") or {}
    run = doc.get("run") or {}
    final = doc.get("final") or {}
    meta = doc.get("_snapshot") or {}
    return {
        "sentences": int(narr.get("count") or len(doc.get("sentences") or []) or 0),
        "chars": int(narr.get("chars") or 0),
        "shots": int(run.get("shots") or len(doc.get("shots") or []) or 0),
        "total_sec": float(run.get("total_sec") or voice.get("total_sec") or 0),
        "mp4_bytes": int(final.get("mp4_bytes") or 0),
        "note": str(run.get("note") or ""),
        "at": str(meta.get("started_at") or meta.get("at") or ""),
    }


def prev_run(out_dir, current=None, limit=8):
    """`current` 那条之前的那次跑（没有就 None）。要的是"上一次"，不是"最新一次"。"""
    rs = runs(out_dir, current=current, limit=limit)
    idx = next((i for i, r in enumerate(rs) if r.get("current")), -1)
    if idx <= 0:
        return None
    return rs[idx - 1]


def _fmt_delta(delta, digits):
    if digits:
        return ("%+." + str(digits) + "f") % delta
    return "%+d" % delta


# 口播要看这四个数：句数 / 图板 / 时长 / 成片（成片按 MB 比）
TALK_SPEC = [
    ("sentences", "句数", 0, "句", 1.0),
    ("shots", "图板", 0, "个", 1.0),
    ("total_sec", "时长", 2, "s", 1.0),
    ("mp4_bytes", "成片", 2, "MB", 1048576.0),
]


def diff_nums(a, b, spec):
    """两组数按 spec 逐项比 → items。两边都是 0 的项不出现（没数据就别占一行）。

    `dir` 只表示方向（up/down/flat），不代表好坏：数变多不一定更好，界面不该替用户判。
    """
    a, b = a or {}, b or {}
    items = []
    for key, label, digits, unit, scale in spec:
        av = float(a.get(key) or 0) / scale
        bv = float(b.get(key) or 0) / scale
        if not av and not bv:
            continue
        d = bv - av
        if digits:
            d = round(d, digits)
        items.append({
            "key": key, "label": label, "unit": unit, "digits": digits,
            "a": round(av, digits) if digits else int(av),
            "b": round(bv, digits) if digits else int(bv),
            "delta": d,
            "delta_text": _fmt_delta(d, digits),
            "dir": "flat" if abs(d) < (0.5 * 10 ** -digits if digits else 0.5)
            else ("up" if d > 0 else "down"),
        })
    return items


def diff(prev_doc, cur):
    """口播用：快照 → 四个数比一比 → {"items":[...], "same":bool}。"""
    a = brief(prev_doc)
    b = dict(brief({}))
    b.update(cur or {})
    items = diff_nums(a, b, TALK_SPEC)
    same = bool(items) and all(it["dir"] == "flat" for it in items)
    return {"items": items, "same": same, "prev": {
        "jid": str((prev_doc.get("_snapshot") or {}).get("jid") or ""),
        "at": a["at"] or "",
        "note": a["note"] or "",
        "sentences": a["sentences"],
        "shots": a["shots"],
        "total_sec": a["total_sec"],
    }}


def runs(out_dir, current=None, limit=8, pick=None):
    """这个产出目录跑过几次：按开始时间升序，最多 limit 条（最新的在最后）。

    `at` 缺失（写一半的快照）就用文件时间兜底——否则这种文件永远排在最前面，
    读起来像"最早跑的那次"。

    `pick(doc, at)`：可选，让各支路补自己的字段（拆片要 shots/min_shot/max_shot，
    口播默认那几个就够）。**放在这里而不是各支路各写一遍**——P20 之前 reverse.py
    自己抄了一份几乎一样的循环，两份各自演化，坏快照的兜底逻辑已经开始不一样。
    """
    out = []
    d = Path(out_dir) / SNAP_DIR
    if not d.is_dir():
        return out
    for p in d.glob("*.json"):
        doc = json_or_empty(p)
        meta = doc.get("_snapshot") or {}
        run = doc.get("run") or {}
        at = meta.get("started_at") or meta.get("at") or ""
        if not at:
            try:
                at = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(p.stat().st_mtime))
            except OSError:
                at = ""
        row = {
            "id": p.stem,
            "at": at,
            "shots": run.get("shots") or 0,
            "total_sec": run.get("total_sec") or 0,
            "note": run.get("note") or "",
            "resume": bool(meta.get("resume")),
            "current": p.stem == str(current),
        }
        if pick is not None:
            try:
                extra = pick(doc, at) or {}
                row.update({k: v for k, v in extra.items() if k not in row or row[k] in (0, "", None)})
            except Exception:
                pass
        out.append(row)
    out.sort(key=lambda r: r.get("at") or "")
    return out[-limit:]
