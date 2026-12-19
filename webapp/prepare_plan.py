#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""prepare_plan.py — ⑨ 投产清单（prepare）与参数漂移校验。

借 drama-skills 的纪律（2026-12-19）：
    建 job → prepare 展示「要提多少段 / 什么画幅 / 什么模型 / 最坏等多久」
    → 用户明确确认 → 才 run；参数一变，旧确认作废，必须重新确认。

为什么需要它：
    以前点「开始制作」直接进 ⑨ 提交，段数、画幅、模型、最坏等待都不给人看。
    段数被切镜悄悄放大（1 集 90 秒实测出 13 段，不是 6 段）、或画幅还是横屏
    而目标是竖屏，都要等烧完才发现。找回机制只管「崩了之后」，管不了「提交前」。

本模块零模型调用、零写盘，只读 cfg / models.json / 可选 board.json：
    build_plan()       → 人看 + 前端渲染的清单（items 为逐行展示用）
    plan_hash()        → 对「会花钱的参数」做规范化 sha256，参数一变 hash 即变
    check_confirmed()  → 拿提交时带来的 hash 与现场重算比对，给出差异项名
    segments_from_board() → 已有 board.json 时取真实段数

⚠ 段数是「估算」还是「实测」必须让用户看见：
    - 新建任务（① 还没跑）：按 单集秒数 / 8 估算，items 里标「预估」；
    - 续跑/阶段运行（board.json 已在）：取 board 里 segments 的真实条数，标「实测」。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import sys

_ASPECT_UTIL = None


def _load_aspect_util():
    """拿 aspect_util（画幅唯一真源）。它住在 scripts/，进程未注入该路径时自己补。"""
    global _ASPECT_UTIL
    if _ASPECT_UTIL is not None:
        return _ASPECT_UTIL
    try:
        import aspect_util as _au
        _ASPECT_UTIL = _au
        return _au
    except Exception:
        pass
    try:
        _scripts = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
        if _scripts not in sys.path:
            sys.path.insert(0, _scripts)
        import aspect_util as _au
        _ASPECT_UTIL = _au
        return _au
    except Exception:
        return None

# 段数估算的单段秒数：run-1797644660 实测 90 秒 / 13 段 ≈ 6.9 秒/段。
# 取 8.0 是「宁可高估一段，不让人以为比实际便宜」。
SEG_SEC_ESTIMATE = 8.0

# 参与 hash 的字段：只有这些变了才需要重新确认（改画风、改提示词不算）。
_HASH_KEYS = (
    "episodes", "episode_seconds", "aspect", "resolution", "segments_total",
    "skip_video", "video_profile", "submit_mode", "inflight",
    "tail_frame", "first_frame", "ref_mode", "ref_keyframe", "grade",
)


def _as_int(v, default):
    try:
        n = int(float(v))
        return n if n > 0 else default
    except (TypeError, ValueError):
        return default


def _as_float(v, default):
    try:
        n = float(v)
        return n if n > 0 else default
    except (TypeError, ValueError):
        return default


def _as_bool(v, default=False):
    if v is None or v == "":
        return default
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "on", "是", "开")


def segments_from_board(run_dir):
    """从 <run>/storyboard/board.json 取真实段数。

    返回 (per_ep: {ep_no: n}, total: int, ok: bool)。
    board 不存在/损坏时返回 ({}, 0, False)，调用方据此退回估算。
    """
    if not run_dir:
        return {}, 0, False
    p = os.path.join(str(run_dir), "storyboard", "board.json")
    if not os.path.isfile(p):
        return {}, 0, False
    try:
        with open(p, "r", encoding="utf-8") as f:
            board = json.load(f)
    except Exception:
        return {}, 0, False
    per_ep = {}
    for ep in (board.get("episodes") or []):
        try:
            no = int(ep.get("ep") or 0)
        except (TypeError, ValueError):
            continue
        if no <= 0:
            continue
        per_ep[no] = len(ep.get("segments") or [])
    total = sum(per_ep.values())
    return per_ep, total, bool(per_ep)


def _resolve_video(cfg, models_cfg):
    """⑨ 实际会用的视频口径：profile / 提交模式 / 在途数。"""
    _d = (models_cfg or {}).get("defaults") or {}
    profile = str(_d.get("video_profile") or "agnes")
    # 提交模式：auto 只有在配了 8799 回调时才真异步；直连上游恒同步串行（见 server.py 1522）
    mode = str(cfg.get("video_submit_mode") or "auto").strip().lower()
    cb = str(cfg.get("video_callback_base") or os.environ.get("SHUOHAO_CALLBACK_BASE") or "").strip()
    if mode == "sync":
        mode_eff = "sync"
    elif mode == "async":
        mode_eff = "async" if cb else "sync"
    else:
        mode_eff = "async" if cb else "sync"
    inflight = _as_int(cfg.get("video_max_inflight"), 1)
    if mode_eff == "sync":
        inflight = 1      # 同步串行：一段一段来，在途数恒为 1
    return {
        "profile": profile,
        "submit_mode": mode_eff,
        "submit_mode_raw": mode,
        "callback_configured": bool(cb),
        "inflight": inflight,
        "tail_frame": _as_bool(cfg.get("video_tail_frame"), False),
        "first_frame": _as_bool(cfg.get("video_first_frame"), False),
        "ref_mode": str(cfg.get("video_ref_mode") or ""),
        "ref_keyframe": _as_bool(cfg.get("video_ref_keyframe"), True),
        "grade": str(cfg.get("video_grade") or ""),
    }


def build_plan(data=None, cfg=None, models_cfg=None, run_dir=None, aspect_util=None):
    """算出投产清单。data 与 /api/run 的入站同口径（可为空）。

    返回 dict，字段即前端要展示的东西；不抛异常（读不到就退回默认 + notes 说明）。
    """
    data = data or {}
    cfg = cfg or {}
    notes = []
    warnings = []

    episodes = _as_int(cfg.get("default_episodes"), 5)
    ep_seconds = _as_int(cfg.get("default_episode_seconds") or cfg.get("default_duration"), 120)
    skip_video = _as_bool(cfg.get("skip_video_generation"), False)

    # ── 画幅 ──
    _aspect = str(cfg.get("aspect_ratio") or "16:9")
    _res = str(cfg.get("default_resolution") or "720P")
    if aspect_util is None:
        aspect_util = _load_aspect_util()
    if aspect_util is not None:
        aspect = aspect_util.norm(_aspect)
        size = aspect_util.size_str(aspect, _res)
        aspect_label = aspect_util.label(aspect)
        platform_hint = aspect_util.PLATFORM_HINT.get(aspect, "")
    else:
        aspect, size, aspect_label, platform_hint = _aspect, "1280x720", _aspect, ""
        notes.append("未能加载 aspect_util，画幅按原样显示")

    # ── 段数：board 实测优先，否则估算 ──
    per_ep, real_total, real_ok = segments_from_board(run_dir)
    if real_ok and real_total > 0:
        seg_total = real_total
        seg_source = "measured"
        est_per_ep = per_ep
        if ep_seconds:
            pass
    else:
        per_n = max(1, int(math.ceil(float(ep_seconds) / SEG_SEC_ESTIMATE)))
        seg_total = per_n * episodes
        seg_source = "estimated"
        est_per_ep = {i: per_n for i in range(1, episodes + 1)}
        notes.append("段数为预估（%d 集 × 单集约 %d 段，按 %.0f 秒/段）；"
                     "①~⑦ 切完镜后会以 board.json 实际段数复核" %
                     (episodes, per_n, SEG_SEC_ESTIMATE))

    vid = _resolve_video(cfg, models_cfg)

    # ── 最坏等待：段数 × 单段提交预算（排队/退避），再按在途数并行折算 ──
    seg_budget = _as_int(cfg.get("video_max_wait"), 360)
    worst = int(math.ceil(seg_total / float(max(1, vid["inflight"])) * seg_budget))
    best = int(math.ceil(seg_total / float(max(1, vid["inflight"])) * 45))

    # ── 风险提示 ──
    if skip_video:
        notes.append("本次已勾选「跳过视频生成」：⑨ 不会提交任何段，清单里的段数与耗时仅供 ⑦ 参考")
    if vid["submit_mode_raw"] == "async" and not vid["callback_configured"]:
        warnings.append("选了异步提交但没配 8799 回调，实际会退回同步串行（在途数按 1 算）")
    if vid["tail_frame"] and vid["submit_mode"] == "async":
        warnings.append("尾帧续接在异步提交下本轮不生效（上一段还没出片），需要连贯请切「同步串行」")
    if aspect == "16:9":
        warnings.append("横屏成片投抖音/红果会被加黑边；竖屏投稿请把画幅切成 9:16")
    if seg_total >= 40:
        warnings.append("本次要提交 %d 段，量大：建议先跑 1 集验证画风与口型，再全量" % seg_total)

    plan = {
        "episodes": episodes,
        "episode_seconds": ep_seconds,
        "aspect": aspect,
        "aspect_label": aspect_label,
        "platform_hint": platform_hint,
        "resolution": _res,
        "size": size,
        "segments_total": seg_total,
        "segments_per_ep": {str(k): v for k, v in sorted(est_per_ep.items())},
        "segments_source": seg_source,
        "skip_video": skip_video,
        "video": vid,
        "budget": {
            "segments": seg_total,
            "worst_sec": worst,
            "best_sec": best,
            "seg_budget_sec": seg_budget,
            "note": "最坏=每段都撞满提交预算 %ds；乐观=每段 45s。实际取决于上游队列" % seg_budget,
        },
        "notes": notes,
        "warnings": warnings,
    }
    plan["hash"] = plan_hash(plan)
    plan["items"] = _items(plan)
    return plan


def _fmt_min(sec):
    try:
        sec = int(sec)
    except (TypeError, ValueError):
        return "-"
    if sec < 60:
        return "%d 秒" % sec
    m, s = divmod(sec, 60)
    if m < 60:
        return "%d 分 %02d 秒" % (m, s)
    h, m = divmod(m, 60)
    return "%d 小时 %02d 分" % (h, m)


def _grade_label(g):
    """video_grade 可能是布尔/0-1/档位名，统一翻成人话，别把 True 直接怼给用户。"""
    if g is None or g == "":
        return "不叠加"
    s = str(g).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return "开（按配置中心质感档）"
    if s in ("0", "false", "no", "off"):
        return "关"
    return str(g)


def _items(plan):
    """逐行清单：前端直接渲染，不自己拼字符串（避免前后端口径漂移）。"""
    v = plan["video"]
    seg_label = "实测" if plan["segments_source"] == "measured" else "预估"
    rows = [
        {"key": "episodes", "label": "集数 × 单集时长",
         "value": "%d 集 × %d 秒" % (plan["episodes"], plan["episode_seconds"])},
        {"key": "segments", "label": "⑨ 视频段数（%s）" % seg_label,
         "value": "%d 段" % plan["segments_total"],
         "detail": "、".join("E%s:%d" % (k, n) for k, n in
                            list(plan["segments_per_ep"].items())[:12])},
        {"key": "aspect", "label": "画幅 / 成片尺寸",
         "value": "%s · %s" % (plan["aspect"], plan["size"]),
         "detail": plan["platform_hint"]},
        {"key": "model", "label": "视频模型",
         "value": v["profile"] or "未设置",
         "detail": "回退链按配置中心 models.json 的顺序"},
        {"key": "submit", "label": "提交方式 / 在途",
         "value": "%s · 在途 %d" % ("异步回调" if v["submit_mode"] == "async" else "同步串行",
                                    v["inflight"]),
         "detail": "" if v["callback_configured"] else "未配 8799 回调，只能是同步串行"},
        {"key": "frames", "label": "首帧 / 尾帧续接",
         "value": "首帧%s · 尾帧%s" % ("开" if v["first_frame"] else "关",
                                   "开" if v["tail_frame"] else "关")},
        {"key": "grade", "label": "质感处理",
         "value": _grade_label(v["grade"])},
        {"key": "budget", "label": "最坏等待（交片）",
         "value": _fmt_min(plan["budget"]["worst_sec"]),
         "detail": "乐观 %s；%s" % (_fmt_min(plan["budget"]["best_sec"]),
                                 plan["budget"]["note"])},
    ]
    if plan["skip_video"]:
        rows.insert(1, {"key": "skip_video", "label": "视频生成",
                        "value": "已跳过（不提交任何段）"})
    return rows


def plan_hash(plan):
    """对「会花钱的参数」做规范化 sha256（取前 16 位）。

    只取 _HASH_KEYS：改画风、改提示词、改 QC 轮数都不该让用户重新确认。
    """
    payload = {}
    for k in _HASH_KEYS:
        if k in plan:
            payload[k] = plan[k]
        elif k in (plan.get("video") or {}):
            payload[k] = plan["video"][k]
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def check_confirmed(confirmed_hash, plan):
    """提交时带来的 hash 与现场重算比对。

    返回 (ok, msg)。ok=False 时 msg 直接给用户看，说明哪几项变了。
    """
    confirmed_hash = str(confirmed_hash or "").strip()
    if not confirmed_hash:
        return False, "没有确认记录：请先看投产清单再提交"
    fresh = plan.get("hash") or plan_hash(plan)
    if confirmed_hash == fresh:
        return True, ""
    # 不猜哪项变了（hash 不可逆），让调用方重开清单对比即可；
    # 这里只把当前口径写出来，用户一眼能看出是不是自己改过参数。
    return False, ("确认过的参数已变化（画幅/段数/集数/模型等任一改动都会让旧确认作废）："
                   "现在为 %d 集 × %d 秒 · %s · %s · %d 段，请重新查看清单后再提交"
                   % (plan["episodes"], plan["episode_seconds"], plan["aspect"],
                      plan["video"]["profile"], plan["segments_total"]))


if __name__ == "__main__":
    cfg = {"default_episodes": 1, "default_episode_seconds": 90, "aspect_ratio": "9:16"}
    import pprint
    pprint.pprint(build_plan({}, cfg, {"defaults": {"video_profile": "agnes-cn"}}))
