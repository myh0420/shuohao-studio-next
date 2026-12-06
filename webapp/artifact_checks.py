#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""下游过期检查 + 交付完整度（只提示，不自动重跑、不清产物）。

约束来自 ARCHITECTURE.md §13.4：
  * 字段级 diff → 字段到步骤映射 → 传递 + 指纹截断；
  * ⑨ 视频只标记失效，不自动清空已出片；
  * 默认关闭、零副作用。

这里做最小闭环：文件 mtime + 段 ID 级比对，结果写成 steps 里的 warn 条目，
报告页的「执行告警」面板会自动展示；不修改任何业务产物。
"""
import json
import time
from pathlib import Path

_STALE_STEP = "下游过期检查"
_DELIVERY_STEP = "交付完整度"


def _mtime(path):
    try:
        return Path(path).stat().st_mtime
    except Exception:
        return 0.0


def _load_board(output_path):
    try:
        return json.loads((Path(output_path) / "storyboard" / "board.json").read_text(encoding="utf-8"))
    except Exception:
        return None


def _ep_label(ep):
    s = str(ep).strip()
    if s.upper().startswith("E"):
        return s.upper()
    try:
        return "E%02d" % int(float(s))
    except Exception:
        return s


def _segments(board):
    out = []
    for ep in (board or {}).get("episodes") or []:
        epno = ep.get("ep")
        for seg in ep.get("segments") or []:
            sid = str(seg.get("id") or "").strip()
            if sid:
                out.append((epno, sid))
    return out


def _set_step(steps, name, status, stdout="", stderr=""):
    """同名步骤原位更新，避免 _notify 高频调用把 steps 越堆越长。"""
    for st in steps:
        if isinstance(st, dict) and st.get("name") == name:
            st["status"] = status
            if stdout:
                st["stdout"] = stdout
            else:
                st.pop("stdout", None)
            if stderr:
                st["stderr"] = stderr
            else:
                st.pop("stderr", None)
            return
    steps.append({"name": name, "status": status,
                  **({"stdout": stdout} if stdout else {}),
                  **({"stderr": stderr} if stderr else {})})


def _drop_step(steps, name):
    for i, st in enumerate(list(steps)):
        if isinstance(st, dict) and st.get("name") == name:
            steps.pop(i)


def collect_staleness(output_path):
    """返回 [{"kind":..., "detail":...}]；只读文件 mtime，不解析业务语义。"""
    out = []
    base = Path(output_path)
    board = base / "storyboard" / "board.json"
    script = base / "script" / "script.json"
    board_m = _mtime(board)
    script_m = _mtime(script)
    if board_m and script_m and script_m > board_m + 1e-6:
        out.append({"kind": "storyboard",
                    "detail": "script.json 比 board.json 新：分镜可能过期，先重跑 ⑦ 再重出 ⑧/⑨"})

    frames = base / "frames"
    if board_m and frames.is_dir():
        stale_eps = []
        for mf in sorted(frames.glob("E*/manifest.json")):
            if board_m > _mtime(mf) + 1e-6:
                stale_eps.append(mf.parent.name)
        if stale_eps:
            out.append({"kind": "keyframes",
                        "detail": "board.json 比关键帧 manifest 新：关键帧可能过期（%s）"
                                  % "、".join(stale_eps[:20])})

        stale_segs = []
        for _epno, sid in _segments(_load_board(output_path)):
            mp4 = frames / ("%s.mp4" % sid)
            if mp4.is_file() and board_m > _mtime(mp4) + 1e-6:
                stale_segs.append(sid)
        if stale_segs:
            out.append({"kind": "videos",
                        "detail": "board.json 比段视频新：视频可能过期（%d 段：%s）"
                                  % (len(stale_segs), "、".join(stale_segs[:30]))})
    return out


def collect_delivery(output_path):
    """预期集/段 vs 实际关键帧/段视频/合集；没有 board 时返回 None。"""
    board = _load_board(output_path)
    if not isinstance(board, dict):
        return None
    segs = _segments(board)
    expected_eps = [_ep_label(ep.get("ep")) for ep in (board.get("episodes") or [])
                    if ep.get("ep") is not None]
    expected_sids = [sid for _ep, sid in segs]

    frames = Path(output_path) / "frames"
    pngs = []
    mp4s = set()
    ep_mp4s = set()
    if frames.is_dir():
        pngs = [p.name for p in frames.glob("E*/*.png") if not p.name.endswith("_thumb.webp")]
        for p in frames.glob("*.mp4"):
            try:
                if p.stat().st_size > 0:
                    mp4s.add(p.stem)
            except Exception:
                pass
        ep_dir = frames / "episodes"
        if ep_dir.is_dir():
            for p in ep_dir.glob("E*.mp4"):
                try:
                    if p.stat().st_size > 0:
                        ep_mp4s.add(p.stem)
                except Exception:
                    pass

    missing_kf = []
    for sid in expected_sids:
        if not any(n.startswith(sid + "-c") for n in pngs):
            missing_kf.append(sid)
    missing_mp4 = [sid for sid in expected_sids if sid not in mp4s]
    missing_ep = [ep for ep in expected_eps if ep not in ep_mp4s] if expected_eps else []

    has_short = bool(missing_kf or missing_mp4 or missing_ep)
    detail = []
    if missing_ep:
        detail.append("缺 %d 集：%s" % (len(missing_ep), "、".join(missing_ep[:20])))
    if missing_mp4:
        detail.append("缺 %d 段视频：%s" % (len(missing_mp4), "、".join(missing_mp4[:30])))
    if missing_kf:
        detail.append("缺 %d 段关键帧：%s" % (len(missing_kf), "、".join(missing_kf[:30])))
    return {
        "expected_eps": len(expected_eps),
        "expected_segs": len(expected_sids),
        "keyframes": len(pngs),
        "mp4": len(mp4s),
        "episodes": len(ep_mp4s),
        "missing_eps": missing_ep,
        "missing_segs": missing_mp4,
        "missing_kf": missing_kf,
        "status": "warn" if has_short else "ok",
        "stdout": ("预期 %d 集 / %d 段；关键帧 %d 张；段视频 %d 段；合集 %d 集"
                   % (len(expected_eps), len(expected_sids), len(pngs), len(mp4s), len(ep_mp4s))),
        "stderr": "；".join(detail),
    }


def append_run_checks(steps, output_path, include_delivery=False):
    """把过期/完整度写进 steps；任何异常都静默，不影响主流程。"""
    if not isinstance(steps, list):
        return
    try:
        stale = collect_staleness(output_path)
        if stale:
            _set_step(steps, _STALE_STEP, "warn",
                      stderr="；".join(x["detail"] for x in stale))
        else:
            _drop_step(steps, _STALE_STEP)
    except Exception:
        pass
    if not include_delivery:
        return
    try:
        d = collect_delivery(output_path)
        if not d:
            return
        _set_step(steps, _DELIVERY_STEP, d["status"],
                  stdout=d["stdout"], stderr=d["stderr"])
    except Exception:
        pass