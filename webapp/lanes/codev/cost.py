#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P184 从 codev.py 拆出的成本账：追加、分桶、合并计划/执行/撤销

拆出原因：codev.py 到 3457 行、68 个函数，改一处要翻半本书；C6 一个函数就 561 行。
按函数级依赖图（0 个强连通分量）切成 core / gate / edit / render / prev / cost / steps
七块，本文件是 cost 块。函数体与原文件逐字一致，只是搬了位置。

依赖 （无）。对外统一由 codev.py 门面 re-export，`from lanes.codev import xxx` 一行不用改。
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


_COST_KEEP = 10


def _cost_path():
    return Path(__file__).resolve().parents[3] / "logs" / "codev-cost.json"


# P133：整片与试片分不分得开，全看这条线。代码视频的剪辑表有硬约束
# 总时长 15–60 秒，试片是表头那一小段（`preview_sec`，常见 1–3 秒）。
# 3.5 秒这条线两边都不会误伤：最短的整片是 15 秒，最长的试片也不过 6 秒。
_TRY_SEC = 3.5


def cost_bucket(size, dn_mode, dur=None):
    """成本桶的键：清晰度档 + 降噪档（+ 整片/试片），形如 `4K|light|full`。

    P132：以前这份成本只活在浏览器 localStorage 里，换浏览器、清缓存就没了；
    落到服务端后按桶分开记——1080 与 4K 的"每秒多少 MB"不是一个量级，
    混成一个数会让下次填表时看见一个既不像 1080 也不像 4K 的鬼数。

    P133：再分一层「整片 / 试片」。真机账里 5 条 `1080|na` 躺着一条 1 秒的试片
    和三条 15 秒整片——秒数与体积差一个量级，算出来的"每秒多少 MB"谁都不像。
    不传 `dur` 就还是两段老形状（调用方没给时长时不该凭空猜），这样老的调用点
    与老的账都不会因为多一段而错位。
    """
    h = 0
    try:
        if isinstance(size, (list, tuple)) and len(size) > 1:
            h = int(float(size[1]))
        else:
            h = int(float(size))
    except (TypeError, ValueError):
        h = 0
    key = ("4K" if h >= 2000 else "1080") + "|" + (str(dn_mode or "off") or "off")
    if dur is None:
        return key
    try:
        d = float(dur)
    except (TypeError, ValueError):
        return key
    return key + ("|try" if d <= _TRY_SEC else "|full")


def cost_kind(dur):
    """这一条算整片还是试片（与 cost_bucket 第三段同一把尺子）。"""
    try:
        return "try" if float(dur) <= _TRY_SEC else "full"
    except (TypeError, ValueError):
        return "full"


# P135：两段旧键（`1080|na`）合并进三段新键（`1080|na|full` / `1080|na|try`）。
# 为什么要这个：P133 加了第三段之后，老账里那 10 条两段键还在——页面上"1080 档
# 上次出片 15 秒"读的是新键，老键那 10 条真账就再也读不到了；而直接删又不行，
# 那是真跑出来的数。合并是"按同一把尺子重新分桶"，不是"重新猜"。
# 默认 dry-run：账是唯一的历史，手滑一次就没了。必须 body 里写 `confirm: true` 才真改。
def cost_merge_plan(path=None, keep=_COST_KEEP):
    """算出"旧键里的每一条该并到哪个新键"，不动盘。返回 `(doc, buckets, plan)`。"""
    p = Path(path) if path else _cost_path()
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        doc = {}
    if not isinstance(doc, dict):
        doc = {}
    buckets = doc.get("buckets") if isinstance(doc.get("buckets"), dict) else {}
    buckets = {str(k): list(v) for k, v in buckets.items() if isinstance(v, list)}
    plan = []
    for k, rows in buckets.items():
        parts = k.split("|")
        if len(parts) != 2:
            continue
        moved = {"full": 0, "try": 0}
        for r in rows:
            if not isinstance(r, dict):
                continue
            moved[cost_kind(r.get("sec"))] += 1
        plan.append({"from": k, "n": len(rows), "moved": moved,
                     "to": ["%s|full" % k, "%s|try" % k]})
    return doc, buckets, plan


def cost_merge_apply(confirm=False, path=None, keep=_COST_KEEP):
    """把两段旧键并进三段新键。`confirm=False` 只预览。

    返回 `{ok, dry_run, plan, need_confirm, backup, audit, at, buckets_after}`。
    合并是幂等的：目标键里已有同 `at` + 同 `job` 的一条就不再重复放。
    """
    p = Path(path) if path else _cost_path()
    doc, buckets, plan = cost_merge_plan(p, keep)
    out = {"ok": True, "dry_run": not bool(confirm), "plan": plan,
           "need_confirm": bool(plan) and not bool(confirm), "backup": "",
           "audit": "", "at": time.strftime("%Y-%m-%d %H:%M:%S"),
           "buckets_after": {}}
    if not plan:
        out["why"] = "账里没有两段旧键，不用并"
        return out
    new = {k: list(v) for k, v in buckets.items()}
    for item in plan:
        k = item["from"]
        rows = new.pop(k, [])
        for r in rows:
            if not isinstance(r, dict):
                continue
            to = "%s|%s" % (k, cost_kind(r.get("sec")))
            arr = new.get(to) if isinstance(new.get(to), list) else []
            dup = any((str(x.get("at") or "") == str(r.get("at") or "")
                       and str(x.get("job") or "") == str(r.get("job") or ""))
                      for x in arr if isinstance(x, dict))
            if not dup:
                arr.append(r)
            new[to] = sorted(arr, key=lambda x: str(x.get("at") or ""))[-max(1, int(keep)):]
    if not confirm:
        out["buckets_after"] = {k: len(v) for k, v in new.items()}
        return out
    try:
        base = p.parent
        base.mkdir(parents=True, exist_ok=True)
        bak = base / ("codev-cost.bak-%s.json" % time.strftime("%Y%m%d-%H%M%S"))
        if p.is_file():
            shutil.copy2(str(p), str(bak))
            out["backup"] = bak.name
        payload = {"v": 1, "buckets": new,
                   "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                   "merged_from": [x["from"] for x in plan]}
        tmp = p.with_name(p.name + ".part")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(str(tmp), str(p))
    except Exception as e:
        out["ok"] = False
        out["why"] = "写账失败：%s" % str(e)[:120]
        return out
    # 审计：谁在什么时候把哪几个键并掉了、每条进了哪个桶。留一份，以后看见桶里
    # 突然多了几条"来路不明"的账，能翻到这一行。
    try:
        ap = p.parent / "codev-cost-merge.json"
        hist = []
        try:
            hist = json.loads(ap.read_text(encoding="utf-8")) or []
        except Exception:
            hist = []
        if not isinstance(hist, list):
            hist = []
        hist.append({"at": out["at"], "dry": False, "backup": out["backup"],
                     "plan": plan})
        ap.write_text(json.dumps(hist[-40:], ensure_ascii=False, indent=1),
                      encoding="utf-8")
        out["audit"] = ap.name
    except Exception:
        pass
    out["buckets_after"] = {k: len(v) for k, v in new.items()}
    return out


def cost_merge_undo(backup, path=None, dry=False):
    """P136：把账从某份备份恢复回来（撤掉刚刚那一次合并）。

    调用方给的是**文件名**（`codev-cost.bak-20261228-171500.json`），不是路径——
    只认 `logs/` 下、以 `codev-cost.bak-` 开头、以 `.json` 结尾的那一种，
    别的一概不接（这条口是给"手滑"用的，不是通用文件恢复口）。
    恢复前先把当前账再存一份 `.undo-` 备份：撤销本身也可能点错。

    P137：`dry=True` 只报"会用哪份备份、覆盖几条"——撤销动的也是唯一那份账，
    点下去之前得先让人看见将被覆盖的是几条。`delta` 是"备份比现账多几条"，
    负数表示现账比备份多（撤销会丢掉现账多出来的那些）。
    """
    p = Path(path) if path else _cost_path()
    name = Path(str(backup or "")).name
    if not (name.startswith("codev-cost.bak-") and name.endswith(".json")):
        return {"ok": False, "why": "只认 codev-cost.bak-*.json 这种备份"}
    src = p.parent / name
    if not src.is_file():
        return {"ok": False, "why": "备份不在了：%s" % name}

    def _n_rows(q):
        try:
            d = json.loads(q.read_text(encoding="utf-8"))
            b = d.get("buckets") if isinstance(d, dict) else {}
            return {str(k): len(v) for k, v in (b or {}).items() if isinstance(v, list)}
        except Exception:
            return {}

    back_rows, now_rows = _n_rows(src), _n_rows(p)
    out = {"ok": True, "from": name, "at": time.strftime("%Y-%m-%d %H:%M:%S"),
           "kept": "", "audit": "", "dry_run": bool(dry),
           "rows_backup": back_rows, "rows_now": now_rows,
           "delta": sum(back_rows.values()) - sum(now_rows.values())}
    if dry:
        return out
    try:
        if p.is_file():
            keep = p.parent / ("codev-cost.undo-%s.json" % time.strftime("%Y%m%d-%H%M%S"))
            shutil.copy2(str(p), str(keep))
            out["kept"] = keep.name
        tmp = p.with_name(p.name + ".part")
        shutil.copy2(str(src), str(tmp))
        os.replace(str(tmp), str(p))
    except Exception as e:
        out["ok"] = False
        out["why"] = "恢复失败：%s" % str(e)[:120]
        return out
    try:
        ap = p.parent / "codev-cost-merge.json"
        hist = []
        try:
            hist = json.loads(ap.read_text(encoding="utf-8")) or []
        except Exception:
            hist = []
        if not isinstance(hist, list):
            hist = []
        hist.append({"at": out["at"], "dry": False, "undo": name,
                     "kept": out["kept"]})
        ap.write_text(json.dumps(hist[-40:], ensure_ascii=False, indent=1),
                      encoding="utf-8")
        out["audit"] = ap.name
    except Exception:
        pass
    return out


def cost_append(bucket, sec, mb, job="", at=None, keep=_COST_KEEP, path=None, bs=None):
    """把这一档「多少秒 / 多少 MB」记进服务端账，每桶只留最近 keep 次。

    写失败返回 False 而不是抛：记账是收尾动作，不能因为它写不进去就让出好的片报错。

    P136：顺带记下这条片「逐镜比」用掉多少毫秒、比了几镜（`bms` / `bn` / `ball`）。
    下一批要给表单那句「留空还是填多少」一个依据，而依据只能从真跑出来的数里取——
    让用户自己从 90 猜，等于把这个旋钮变成了盲填。老条目没有这三格，读的时候按缺省跳过。

    P137：**没有工作号的出片不进这本账**。真账里 22 条有 18 条是 `25.2 秒 / 0.002 兆`，
    它们一个工作号都没有——是离线跑、试片脚本、单测留下的账，成片只有个空壳（2 KB）。
    混在真账里，这一档的中位数就成了 0.002 兆，「这一档一般多少」整句话是假的。
    这些账不丢，另存 `logs/codev-cost-test.json`（同样按桶留 10 条），查得到、不算进这一档。
    返回 `True`（写成了）与 `{"anon": True, "to": ...}` 互不冲突：前者是旧契约，
    C6 现在读后者的 `anon` 往 warnings 里补一句，免得人以为"没记账"。
    """
    anon = not str(job or "").strip()
    p = Path(path) if path else _cost_path()
    if anon:
        p = p.parent / "codev-cost-test.json"
    doc = {}
    try:
        doc = json.loads(p.read_text(encoding="utf-8")) or {}
    except Exception:
        doc = {}
    if not isinstance(doc, dict):
        doc = {}
    buckets = doc.get("buckets") if isinstance(doc.get("buckets"), dict) else {}
    arr = buckets.get(bucket) if isinstance(buckets.get(bucket), list) else []
    try:
        rec = {"at": at or time.strftime("%Y-%m-%d %H:%M:%S"),
               "job": str(job or ""),
               "sec": round(float(sec), 1), "mb": round(float(mb), 3),
               "kind": cost_kind(sec)}
    except (TypeError, ValueError):
        return False
    if isinstance(bs, dict) and bs.get("ms") is not None:
        try:
            rec["bms"] = int(bs.get("ms") or 0)
            rec["bn"] = int(bs.get("n") or 0)
            rec["ball"] = int(bs.get("all") or 0)
        except (TypeError, ValueError):
            pass
    arr.append(rec)
    buckets[str(bucket)] = arr[-max(1, int(keep)):]
    out = {"v": 1, "buckets": buckets, "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".part")
        tmp.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)
    except Exception:
        return False
    return {"anon": bool(anon), "to": ("codev-cost-test.json" if anon else p.name)}
