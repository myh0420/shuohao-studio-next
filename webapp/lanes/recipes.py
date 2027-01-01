#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""镜头配方（P32）：把「动效强度 / 方向策略」收成几套能叫出名字的参数。

真源：`<PROJECT_ROOT>/config/shot_recipes.json`。这里**只**放镜头动效参数，
不放镜长 / 转场 / BGM 卡点：镜长由 T3 的 TTS 语音决定，配方一动时长，音画
立刻错位；转场与字幕样式在 finalize 里，属于 T5/T6 的另一摊事。

为什么要有这一层：动效参数原来只有 `talk_motion` 一个两值开关（kenburns / still），
推拉幅度写死 3%、方向写死在 `_MOTION_DIR` 表里。想「换一种镜头感」只能改代码。
配方把「幅度 + 方向 + 动不动」打成一包，前端一个下拉，参数字面写进任务快照，
详情页能回答「这条片到底用了哪套镜头」。

契约：
- 未知配方 id 一律抛 `RecipeError`（400），不静默回落——和 `aspect_ratio` 当年
  「选了竖屏没用」是同一类坑：静默回落＝页面在撒谎。
- 配方展开后写 `talk_motion / talk_zoom / talk_dir` 三个显式键，落进 job.config，
  续跑/详情页/`_motion_sig` 都读得到。
- 配方不改镜长：本模块没有任何时长字段，单测里也钉住这一条。
"""
from __future__ import annotations

import json
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent.parent      # 项目根（webapp/lanes/ → 上两级）
_FILE = _ROOT / "config" / "shot_recipes.json"

MOTIONS = ("kenburns", "still")
DIRS = ("semantic", "all-in", "alternate")
ZOOM_MIN, ZOOM_MAX = 1.0, 1.08          # 1.0=不动；>1.08 画面糊得没法看
SAFE_ZOOM_MAX = 1.03                    # _FIT_W 只留 2% 版心：再大就啃到贴边文字

_CACHE = {"mtime": None, "data": None}


class RecipeError(ValueError):
    """配方不存在 / 字段非法。调用方要显式 400，不许兜底成默认值。"""


def _norm(raw, idx):
    """校验一条配方；返回 (配方 dict, [告警])。非法抛 RecipeError。"""
    if not isinstance(raw, dict):
        raise RecipeError("第 %d 条配方不是对象" % (idx + 1))
    rid = str(raw.get("id") or "").strip()
    if not rid or any(c in rid for c in " \t/\\"):
        raise RecipeError("第 %d 条配方的 id 非法：%r" % (idx + 1, rid))
    motion = str(raw.get("motion") or "kenburns").strip()
    if motion not in MOTIONS:
        raise RecipeError("配方 %s 的 motion 非法：%s（可选：%s）"
                          % (rid, motion, "/".join(MOTIONS)))
    try:
        zoom = float(raw.get("zoom", 1.03))
    except (TypeError, ValueError):
        raise RecipeError("配方 %s 的 zoom 不是数字" % rid)
    if not (ZOOM_MIN <= zoom <= ZOOM_MAX):
        raise RecipeError("配方 %s 的 zoom 越界：%s（允许 %.2f–%.2f）"
                          % (rid, zoom, ZOOM_MIN, ZOOM_MAX))
    if motion == "still" and zoom > 1.001:
        raise RecipeError("配方 %s 写了 still 又给 zoom=%s：静止片不会有推拉" % (rid, zoom))
    dmode = str(raw.get("dir") or "semantic").strip()
    if dmode not in DIRS:
        raise RecipeError("配方 %s 的 dir 非法：%s（可选：%s）"
                          % (rid, dmode, "/".join(DIRS)))
    warns = []
    if zoom > SAFE_ZOOM_MAX + 1e-9:
        warns.append("幅度 %.0f%% 超过安全线 %.0f%%：画面左右各裁 %.1f%%，贴边文字可能被切"
                     % ((zoom - 1) * 100, (SAFE_ZOOM_MAX - 1) * 100, (zoom - 1) * 50))
    return {
        "id": rid,
        "name": str(raw.get("name") or rid).strip(),
        "desc": str(raw.get("desc") or "").strip(),
        "motion": motion,
        "zoom": round(zoom, 4),
        "dir": dmode,
        "zoom_pct": round((zoom - 1) * 100, 1),
        "warns": warns,
    }, warns


def load(force=False):
    """读并校验配方文件。按 mtime 缓存：改了 json 不用重启服务。"""
    try:
        mtime = _FILE.stat().st_mtime
    except OSError:
        raise RecipeError("配方文件不存在：%s" % _FILE)
    if not force and _CACHE["mtime"] == mtime and _CACHE["data"] is not None:
        return _CACHE["data"]
    try:
        raw = json.loads(_FILE.read_text(encoding="utf-8-sig"))
    except Exception as e:
        raise RecipeError("配方文件读不动：%s" % str(e)[:160])
    items = raw.get("recipes") if isinstance(raw, dict) else raw
    if not isinstance(items, list) or not items:
        raise RecipeError("配方文件里没有 recipes 数组")
    out, seen = [], set()
    for i, r in enumerate(items):
        rec, _w = _norm(r, i)
        if rec["id"] in seen:
            raise RecipeError("配方 id 重复：%s" % rec["id"])
        seen.add(rec["id"])
        out.append(rec)
    try:
        safe = float(raw.get("safe_zoom_max", SAFE_ZOOM_MAX))
    except (TypeError, ValueError):
        safe = SAFE_ZOOM_MAX
    data = {"recipes": out, "safe_zoom_max": safe, "file": str(_FILE),
            "mtime": mtime}
    _CACHE.update({"mtime": mtime, "data": data})
    return data


def list_recipes():
    """给前端/接口用：不含内部字段，带 warn 让页面能把代价说出来。"""
    return [dict(r) for r in load()["recipes"]]


def ids():
    return [r["id"] for r in load()["recipes"]]


def resolve(rid):
    """按 id 取配方；空 id 返回 None；未知 id 抛 RecipeError。"""
    rid = str(rid or "").strip()
    if not rid:
        return None
    for r in load()["recipes"]:
        if r["id"] == rid:
            return dict(r)
    raise RecipeError("未知镜头配方：%s（可选：%s）" % (rid, "、".join(ids())))


def expand(cfg):
    """把 `talk_recipe` 展开成 talk_motion / talk_zoom / talk_dir。

    返回 (新 cfg 副本, 说明行, 告警列表)。没有配方就原样返回，不动任何键。
    """
    cfg = dict(cfg or {})
    rec = resolve(cfg.get("talk_recipe"))
    if not rec:
        return cfg, "", []
    cfg["talk_motion"] = rec["motion"]
    cfg["talk_zoom"] = rec["zoom"]
    cfg["talk_dir"] = rec["dir"]
    cfg["talk_recipe"] = rec["id"]
    note = "镜头配方：%s（%s · 幅度 %.0f%%）" % (
        rec["name"],
        "推拉" if rec["motion"] == "kenburns" else "静止",
        rec["zoom_pct"])
    return cfg, note, list(rec.get("warns") or [])


def describe(rid):
    rec = resolve(rid)
    if not rec:
        return "自定义（手选动效）"
    return "%s · %s · 幅度 %.0f%%" % (
        rec["name"],
        {"semantic": "方向按板型", "all-in": "每镜推近", "alternate": "推拉交替"}[rec["dir"]],
        rec["zoom_pct"])
