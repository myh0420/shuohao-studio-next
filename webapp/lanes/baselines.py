#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""支路基线模板库：把一条参考片量出来的 `pace_baseline.json` 存成可复用的模板。

为什么需要它：拆片任务的产出落在 `output/run-xxx/` 里，路径长、还会被 GC 清掉；
口播每新建一条都要重新填一遍路径。存成模板后，口播表单里选一个名字即可。

存储：`<PROJECT_ROOT>/baselines/<id>.json`
  * 正文就是 pace_baseline.json 原样内容（talk 那边一个字段都不用改）；
  * 多一个 `_template` 段记元信息（名称、来源 run、来源片、建立时间）。
  * 用环境变量 `SHUOHAO_BASELINES_DIR` 可以改目录（单测用临时目录，绝不写项目里）。

命名：`tpl:<id>`。talk 的 `talk_baseline` 既接受文件路径，也接受 `tpl:<id>`；
裸 `<id>`（不带 tpl: 前缀且不是现存文件）也按模板解析，方便前端手输。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent.parent      # 项目根（webapp/lanes/ → 上两级）
_SAFE = re.compile(r"[^A-Za-z0-9_-]+")


def tpl_dir():
    """模板目录；可用 SHUOHAO_BASELINES_DIR 覆盖（单测/多环境隔离）。"""
    env = os.environ.get("SHUOHAO_BASELINES_DIR")
    d = Path(env) if env else (_ROOT / "baselines")
    d.mkdir(parents=True, exist_ok=True)
    return d


def make_id(name):
    """名字 → 稳定 id：保留 ASCII 字母数字，其余折叠成 -；全中文名则用短哈希。"""
    s = _SAFE.sub("-", (name or "").strip()).strip("-").lower()
    if len(s) >= 2:
        return s[:48]
    return "b" + hashlib.sha1((name or "").encode("utf-8")).hexdigest()[:8]


def _unique(d, base):
    p = d / (base + ".json")
    if not p.exists():
        return base
    for i in range(2, 100):
        cand = "%s-%d" % (base, i)
        if not (d / (cand + ".json")).exists():
            return cand
    return "%s-%d" % (base, int(time.time()))


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def health(doc):
    """一份模板文件能不能直接给口播用：返回问题列表（空 = 健康）。

    为什么要有它：`list_templates()` 原来把"读不出来的 JSON / 没有 advice 的 JSON"
    直接跳过——模板从下拉框里**凭空消失**，用户既看不见也不知道该删。
    """
    if not isinstance(doc, dict):
        return ["顶层不是对象"]
    probs = []
    adv = doc.get("advice")
    mn = mx = None
    if not isinstance(adv, dict):
        probs.append("缺 advice（口播读不到 min/max_shot、语速、响度）")
        adv = {}
    else:
        miss = [k for k in ("min_shot", "max_shot", "lufs_target") if adv.get(k) is None]
        if miss:
            probs.append("advice 缺 %s" % "/".join(miss))
        mn, mx = _num(adv.get("min_shot")), _num(adv.get("max_shot"))
        if mn is not None and mx is not None and not (0 < mn <= mx):
            probs.append("镜长区间不合理（min %.2f / max %.2f）" % (mn, mx))
    shots = doc.get("shots")
    if not isinstance(shots, int) or shots < 1:
        probs.append("镜数无效（%r）" % (shots,))
    total = _num(doc.get("total_sec"))
    if not total or total <= 0:
        probs.append("片长无效（%r）" % (doc.get("total_sec"),))
    avg = _num(doc.get("avg_shot_sec"))
    if not avg or avg <= 0:
        probs.append("均镜长无效（%r）" % (doc.get("avg_shot_sec"),))
    elif mn is not None and mx is not None and not (mn - 1.0 <= avg <= mx + 1.0):
        probs.append("均镜长 %.2fs 落在区间 %.2f–%.2fs 之外" % (avg, mn, mx))
    return probs


def _summary(tpl_id, doc):
    meta = doc.get("_template") or {}
    adv = doc.get("advice") or {}
    probs = health(doc)
    return {
        "problems": probs,
        "broken": bool(probs),
        "id": tpl_id,
        "name": meta.get("name") or tpl_id,
        "created_at": meta.get("created_at") or "",
        "from_run": meta.get("from_run") or "",
        "src": doc.get("src") or "",
        "shots": doc.get("shots") or 0,
        "total_sec": doc.get("total_sec") or 0,
        "avg_shot_sec": doc.get("avg_shot_sec") or 0,
        "min_shot": adv.get("min_shot"),
        "max_shot": adv.get("max_shot"),
        "talk_rate": adv.get("talk_rate") or "",
        "lufs_target": adv.get("lufs_target"),
        "speech_rate_cps": doc.get("speech_rate_cps"),
        "aspect_ratio": meta.get("aspect_ratio") or "",
    }


def list_templates():
    """全部模板（新的排前面）。坏文件不再"消失"，而是带着原因列出来。

    坏模板以前被静默跳过：下拉框里看不到，用户既不知道它坏，也没机会删。
    现在它们照样出现在列表里（`broken: true` + `problems`），前端标红并可删。
    """
    out = []
    for p in tpl_dir().glob("*.json"):
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except Exception as e:
            out.append({
                "id": p.stem, "name": p.stem, "created_at": "", "from_run": "",
                "src": "", "shots": 0, "total_sec": 0, "avg_shot_sec": 0,
                "min_shot": None, "max_shot": None, "talk_rate": "",
                "lufs_target": None, "speech_rate_cps": None, "aspect_ratio": "",
                "broken": True,
                "problems": ["读不出来（%s）" % str(e)[:80]],
            })
            continue
        if not isinstance(doc, dict):
            out.append({"id": p.stem, "name": p.stem, "created_at": "", "from_run": "",
                        "src": "", "shots": 0, "total_sec": 0, "avg_shot_sec": 0,
                        "min_shot": None, "max_shot": None, "talk_rate": "",
                        "lufs_target": None, "speech_rate_cps": None,
                        "aspect_ratio": "", "broken": True,
                        "problems": ["顶层不是对象"]})
            continue
        out.append(_summary(p.stem, doc))
    out.sort(key=lambda x: x.get("created_at") or "", reverse=True)
    return out


def get_template(tpl_id):
    p = tpl_dir() / ("%s.json" % tpl_id)
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def save_template(baseline, name="", from_run="", tpl_id=None, aspect_ratio=""):
    """把一份 pace_baseline 字典存成模板，返回摘要。已存在同名 id 时自动加 -2。

    `aspect_ratio`（"16:9"/"9:16"）记进 `_template`：口播选模板时能顺手把画幅也切对，
    否则拿 16:9 参考片的基线配 9:16 画幅，镜长节奏对不上还会浪费一次出片。
    """
    if not isinstance(baseline, dict) or not (baseline.get("advice") or baseline.get("avg_shot_sec")):
        raise ValueError("不是 pace_baseline.json（缺 advice 与 avg_shot_sec）")
    d = tpl_dir()
    name = (name or Path(str(baseline.get("src") or "baseline")).stem or "baseline").strip()
    base = make_id(tpl_id or name)
    tid = _unique(d, base) if not tpl_id else base
    doc = dict(baseline)
    doc["_template"] = {
        "id": tid,
        "name": name,
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "from_run": from_run or "",
        "source": str(baseline.get("src") or ""),
        "aspect_ratio": str(aspect_ratio or ""),
    }
    (d / ("%s.json" % tid)).write_text(json.dumps(doc, ensure_ascii=False, indent=1),
                                       encoding="utf-8")
    return _summary(tid, doc)


def delete_template(tpl_id):
    p = tpl_dir() / ("%s.json" % tpl_id)
    if not p.is_file():
        return False
    p.unlink()
    return True


def resolve(ref):
    """`tpl:<id>` / 裸 `<id>` / 普通路径 → 可读的模板文件 Path（找不到返回 None）。

    只负责"模板"这一半；文件路径那一半留给调用方（它还要处理相对项目根）。
    """
    s = str(ref or "").strip().strip('"')
    if not s:
        return None
    if s.startswith("tpl:"):
        p = tpl_dir() / ("%s.json" % s[4:].strip())
        return p if p.is_file() else None
    if ("/" in s or "\\" in s or s.lower().endswith(".json")):
        return None
    p = tpl_dir() / ("%s.json" % s)
    return p if p.is_file() else None
