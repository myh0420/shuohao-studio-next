# -*- coding: utf-8 -*-
"""任务详情「制作参数」的**真值解析**：产物 > run 快照 > 任务记录 > 默认值。

为什么需要这一层
----------------
详情弹窗原来直接渲染 ``job.config``。但 ``job.config`` 是**任务创建那一刻**
把 config.json 与请求体合并出来的快照：对分步任务 / 续跑任务来说，请求体里
常常只带一个空白表单（index.html 里写死 ``value="5"`` / ``value="120"``），
于是快照里就是全局默认值 5 集 / 120 秒，而这次 run 真正使用的是大纲里的
10 集 × 90 秒、分镜里每集 90.0 秒、交付规格 lock 下来的 720P。

后果不止是「看着不对」：``syncFormFromJobCfg`` 会把它回填进表单，用户再点
「重跑 / 续跑」时前端就以这份默认值为基线提交，任务语义会被静默改掉。

解析顺序（逐字段独立判断，不整份取一源）
--------------------------------------
1. 产物（最硬）：``storyboard/delivery-spec.json``（交付规格锁）→
   ``storyboard/board.json``（分镜实测）→ ``outline/outline.json``（大纲参数）→
   ``storyboard/style-lock.json``（画风锁）
2. ``run.json`` 的 ``config``（该 run 创建时落盘的快照，跨重启可读）
3. ``job.config``（任务记录）
4. 全局默认值 —— 只有到这一步才用，并标 ``source=default``，前端如实显示「默认值」

每个字段都带 ``source`` 与中文来源标签，前端据此判断「这是实测 / 记录 / 未记录」，
再也不会把默认值当成用户设置展示。
"""
import json
import threading
from pathlib import Path

# 缓存：{输出目录: (签名, 解析结果)}。签名取相关文件的 (mtime, size)，
# ⑨⑪⑫ 会不断改写这些文件，签名一变就重新解析；详情接口每 2s 轮询也不怕。
_CACHE = {}
_CACHE_LOCK = threading.Lock()

_ART_FILES = (
    "run.json",
    "outline/outline.json",
    "storyboard/board.json",
    "storyboard/delivery-spec.json",
    "storyboard/style-lock.json",
)

SRC_LABELS = {
    "artifact": "分镜/交付实测",
    "spec": "交付规格锁",
    "style": "画风锁",
    "outline": "大纲参数",
    "run": "run 快照",
    "job": "任务记录",
    "default": "全局默认值",
    "unknown": "未记录",
}


def _read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return None


def _signature(base):
    sig = []
    for rel in _ART_FILES:
        p = base / rel
        try:
            st = p.stat()
            sig.append((rel, int(st.st_mtime), st.st_size))
        except OSError:
            sig.append((rel, 0, 0))
    return tuple(sig)


def _mode(values):
    """出现最多的值；并列时取更大者（更保守，不会被个别短段拉偏）。"""
    if not values:
        return None
    counts = {}
    for v in values:
        counts[v] = counts.get(v, 0) + 1
    return max(counts.items(), key=lambda kv: (kv[1], kv[0]))[0]


def _episode_seconds_from_board(board):
    """分镜里每集 cut 秒数之和；返回 (mode, 明细 dict)。"""
    per = {}
    for ep in (board.get("episodes") or []):
        epno = ep.get("ep")
        try:
            total = sum(float((c or {}).get("seconds") or 0)
                        for s in (ep.get("segments") or [])
                        for c in (s.get("cuts") or []))
        except (TypeError, ValueError):
            total = 0.0
        if epno is not None and total > 0:
            per[int(epno)] = round(total, 1)
    return (_mode(list(per.values())), per)


def _segment_seconds_from_board(board):
    """每段（cut）秒数的分布：展示用「4/5/8/9/10（均值 7.6）」。"""
    vals = []
    for ep in (board.get("episodes") or []):
        for s in (ep.get("segments") or []):
            for c in (s.get("cuts") or []):
                try:
                    v = float((c or {}).get("seconds") or 0)
                except (TypeError, ValueError):
                    v = 0.0
                if v > 0:
                    vals.append(round(v, 1))
    if not vals:
        return None
    uniq = sorted(set(vals))
    avg = round(sum(vals) / len(vals), 1)
    return {
        "value": " / ".join(("%g" % u) for u in uniq) + ("（均值 %.1fs）" % avg),
        "raw": uniq,
        "avg": avg,
        "count": len(vals),
    }


def snapshot(output_dir):
    """读一个 run 目录里的全部真值来源（带交叉校验信息）。结果按文件签名缓存。"""
    if not output_dir:
        return {}
    base = Path(output_dir)
    sig = _signature(base)
    key = str(base)
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit and hit[0] == sig:
            return hit[1]

    run_json = _read_json(base / "run.json") or {}
    outline = _read_json(base / "outline" / "outline.json") or {}
    board = _read_json(base / "storyboard" / "board.json") or {}
    spec = _read_json(base / "storyboard" / "delivery-spec.json") or {}
    style = _read_json(base / "storyboard" / "style-lock.json") or {}

    per_mode, per_detail = _episode_seconds_from_board(board) if board else (None, {})
    board_eps = len([e for e in (board.get("episodes") or []) if e.get("ep") is not None])
    board_segments = sum(len([s for s in (ep.get("segments") or []) if s.get("id")])
                         for ep in (board.get("episodes") or []))
    spec_per = spec.get("perEpisodeSeconds") or {}
    try:
        spec_per_mode = _mode([round(float(v), 1) for v in spec_per.values()])
    except (TypeError, ValueError):
        spec_per_mode = None

    snap = {
        "base": str(base),
        "cfg": (run_json.get("config") or {}),
        "run_json": run_json,
        "outline_params": (outline.get("params") or {}),
        "outline_episodes": len(outline.get("episodes") or []),
        "board_episodes": board_eps,
        "board_segments": board_segments,
        "board_aspect": board.get("aspectRatio") or "",
        "board_per_episode_seconds": per_mode,
        "board_per_episode_detail": per_detail,
        "board_segment_seconds": _segment_seconds_from_board(board) if board else None,
        "spec": spec,
        "spec_episode_count": spec.get("episode_count"),
        "spec_segments": spec.get("segments"),
        "spec_per_episode_seconds": spec_per_mode,
        "spec_resolution": spec.get("resolution") or "",
        "spec_aspect": spec.get("aspectRatio") or "",
        "spec_title": spec.get("title") or "",
        "style_genre": style.get("genre") or "",
        "style_look": style.get("look") or "",
        "style_aspect": style.get("aspectRatio") or "",
        "has_artifacts": bool(board or spec or outline),
    }
    with _CACHE_LOCK:
        _CACHE[key] = (sig, snap)
    return snap


def _pick(*candidates):
    """按优先级取第一个有值的 (值, 来源)。candidates 为 (值, 来源) 元组。

    0 视同「没有值」：集数/秒数/段数为 0 只可能是文件缺失或解析失败，
    不能拿它盖掉后面更可信的来源（曾经因此把「无产物目录」显示成 0 集）。
    """
    for val, src in candidates:
        if val is None or val == "" or val == [] or val == {} or val == 0:
            continue
        return val, src
    return None, "unknown"


# 布尔/枚举型旋钮：这些只可能来自任务记录或 run 快照，产物里看不出来。
# 缺失时明确标「未记录」，不再用 False/默认值冒充「用户设置」。
FLAG_SPECS = [
    ("skip_scene_props", "跳过场景/道具出图", lambda v: "是" if v else "否"),
    ("skip_video_generation", "跳过视频生成", lambda v: "是" if v else "否"),
    ("skip_drift_qc", "跳过漂移检测", lambda v: "是" if v else "否"),
    ("video_first_frame", "⑨ 首帧模式", None),
    ("video_ref_mode", "⑨ 参考图模式",
     lambda v: "多图参考（人物+场景）" if v == "reference" else (v or "关")),
    ("video_ref_max", "⑨ 参考图上限（张）", None),
    ("video_skip_existing", "⑨ 续跑跳过已有片段", lambda v: "是" if v else "否"),
    ("final_audio_source", "⑫ 成片音轨",
     lambda v: ({"auto": "自动（有原声沿用模型台词）", "model": "沿用分镜原声",
                 "tts": "TTS 重配", "none": "仅字幕"}).get(v, v)),
    ("final_lipsync", "⑫ 口型", lambda v: ({"auto": "自动判定", "none": "不跑",
                                          "musetalk": "MuseTalk"}).get(v, v)),
    ("qc_regen_rounds", "⑩ 自动重出轮数", None),
    ("qc_fail_action", "⑩ 未通过策略", lambda v: "阻断 ⑨/⑪" if v == "block" else "仅报告"),
    ("video_grade", "⑨ 单段视频加电影质感", lambda v: "是" if v else "否"),
    ("episode_grade", "⑪ 合集视频加电影质感", lambda v: "是" if v else "否"),
]

ASPECT_LABELS = {
    "16:9": "16:9 横屏（B站/西瓜/审片）",
    "9:16": "9:16 竖屏（抖音/红果投稿）",
    "1:1": "1:1 方图（信息流素材）",
}

LOOK_LABELS = {
    "xianxia-cinematic": "仙侠电影感", "realistic-studio": "写实工作室", "anime": "动漫",
    "3d-pixar": "3D皮克斯", "pixel-art": "像素风", "ink3d-guofeng": "水墨3D国风",
}


def effective(output_dir, job_cfg=None):
    """解析一个任务的「制作参数」真值。

    返回 ``{"fields": [...], "sources": {...}, "has_artifacts": bool,
    "warnings": [...]}``；``fields`` 的每一项：
    ``{key, label, value, display, source, source_label}``。
    """
    job_cfg = job_cfg or {}
    snap = snapshot(output_dir)
    run_cfg = snap.get("cfg") or {}
    fields = []

    def add(key, label, value, source, display=None):
        fields.append({
            "key": key,
            "label": label,
            "value": value,
            "display": display if display is not None else value,
            "source": source,
            "source_label": SRC_LABELS.get(source, source),
        })

    # ① 集数：交付规格 > 分镜 > 大纲 > run 快照 > 任务记录 > 默认
    v, s = _pick(
        (snap.get("spec_episode_count"), "spec"),
        (snap.get("board_episodes"), "artifact"),
        (snap.get("outline_episodes"), "outline"),
        (run_cfg.get("default_episodes"), "run"),
        (job_cfg.get("default_episodes"), "job"),
    )
    if v is not None:
        add("episodes", "集数", v, s)

    # ② 单集时长：交付规格 > 分镜实测 > 大纲 > run 快照 > 任务记录
    v, s = _pick(
        (snap.get("spec_per_episode_seconds"), "spec"),
        (snap.get("board_per_episode_seconds"), "artifact"),
        (snap.get("outline_params", {}).get("secondsPerEpisode"), "outline"),
        (run_cfg.get("default_episode_seconds"), "run"),
        (job_cfg.get("default_episode_seconds"), "job"),
        ((round(float(job_cfg["default_duration"]) * 60, 1)
          if job_cfg.get("default_duration") not in (None, "") else None), "job"),
    )
    if v is not None:
        add("episode_seconds", "单集时长（秒）", v, s)

    # ③ 题材 / 画风：画风锁与大纲是这部片子的定义，优先于创建时快照
    v, s = _pick(
        (snap.get("style_genre"), "style"),
        (snap.get("outline_params", {}).get("genre"), "outline"),
        (run_cfg.get("default_genre"), "run"),
        (job_cfg.get("default_genre"), "job"),
    )
    if v is not None:
        add("genre", "题材", v, s)

    v, s = _pick(
        (snap.get("style_look"), "style"),
        (run_cfg.get("default_look"), "run"),
        (job_cfg.get("default_look"), "job"),
    )
    if v is not None:
        add("look", "画风预设", v, s, LOOK_LABELS.get(v, v))

    # ④ 分辨率 / 画幅：交付规格锁是成片实际规格
    res, s = _pick(
        (snap.get("spec_resolution"), "spec"),
        (run_cfg.get("default_resolution"), "run"),
        (job_cfg.get("default_resolution"), "job"),
    )
    aspect = snap.get("spec_aspect") or snap.get("board_aspect") or snap.get("style_aspect")
    if res:
        add("resolution", "视频分辨率", res, s,
            (res + ("（%s）" % aspect if aspect else "")))

    # ④b 画幅：单独一行。分辨率行里虽然带了括注，但「16:9 还是 9:16」决定能不能
    # 直接投平台，用户问过一次就说明它不该藏在括号里。来源同分辨率：产物实测算硬。
    asp, s = _pick(
        (snap.get("spec_aspect"), "spec"),
        (snap.get("board_aspect"), "artifact"),
        (run_cfg.get("aspect_ratio"), "run"),
        (job_cfg.get("aspect_ratio"), "job"),
    )
    if asp:
        add("aspect_ratio", "画幅", asp, s, ASPECT_LABELS.get(asp, asp))

    # ⑤ 每段时长 / 段数：分镜实测
    seg = snap.get("board_segment_seconds")
    v, s = _pick(
        ((seg or {}).get("value"), "artifact"),
        (run_cfg.get("default_duration_seconds"), "run"),
        (job_cfg.get("default_duration_seconds"), "job"),
    )
    if v is not None:
        add("segment_seconds", "每段时长（秒）", v, s)

    v, s = _pick(
        (snap.get("spec_segments"), "spec"),
        (snap.get("board_segments"), "artifact"),
    )
    if v is not None:
        add("segments", "分镜段数", v, s)

    # ⑥ 运行旋钮：只在任务记录 / run 快照里有，缺失就如实标「未记录」
    for key, label, fmt in FLAG_SPECS:
        if key in job_cfg and job_cfg.get(key) not in (None, ""):
            val, src = job_cfg.get(key), "job"
        elif key in run_cfg and run_cfg.get(key) not in (None, ""):
            val, src = run_cfg.get(key), "run"
        else:
            val, src = None, "unknown"
        if src == "unknown":
            add(key, label, None, "unknown", "未记录")
        else:
            add(key, label, val, src, fmt(val) if fmt else val)

    warnings = []
    # 交叉校验：任务记录里的集数/秒数与产物不符时明确说出来，避免"看着像参数被改"
    jc_eps = job_cfg.get("default_episodes")
    if jc_eps not in (None, "") and snap.get("board_episodes") \
            and int(jc_eps) != int(snap.get("board_episodes")):
        warnings.append("任务记录写着 %s 集，分镜里实际是 %s 集；本页按分镜显示"
                        % (jc_eps, snap.get("board_episodes")))
    jc_sec = job_cfg.get("default_episode_seconds")
    if jc_sec not in (None, "") and snap.get("board_per_episode_seconds") \
            and abs(float(jc_sec) - float(snap["board_per_episode_seconds"])) > 0.5:
        warnings.append("任务记录写着每集 %ss，分镜实测 %ss；本页按分镜显示"
                        % (jc_sec, snap["board_per_episode_seconds"]))
    if not snap.get("has_artifacts"):
        warnings.append("该目录还没有分镜/交付产物，参数只能取任务记录与默认值")

    return {
        "fields": fields,
        "sources": {f["key"]: f["source"] for f in fields},
        "has_artifacts": snap.get("has_artifacts", False),
        "warnings": warnings,
        "title": snap.get("spec_title") or "",
    }


def effective_value(output_dir, job_cfg, key):
    """取单个字段的生效值（表单回填用）。找不到返回 None。"""
    for f in effective(output_dir, job_cfg).get("fields") or []:
        if f.get("key") == key and f.get("source") not in ("unknown",):
            return f.get("value")
    return None
