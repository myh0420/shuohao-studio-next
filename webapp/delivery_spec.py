# -*- coding: utf-8 -*-
"""delivery_spec.py — 交付规格锁：把「要交付成什么样」在 ⑦ 就钉住，在 ⑫ 对账。

为什么需要（2026-12-17）：
    集数、每集目标时长、画幅、分辨率档这几件事，在跑的过程中会被改（改配置续跑、
    单集重切、换画幅）。成片出来才发现「说好 10 集 90 秒，实际 9 集 78 秒、有一段
    是 9:16」时，返工代价最大。这里在 ⑦ 落锁，⑫ 用实际文件（ffprobe）对账，
    差异只告警不阻断——成片已经生成，报错也救不回来，但能让人立刻知道差在哪。

纯函数 + 只读探测；ffprobe 不可用时只做「文件数量/集号覆盖」这层对账，不假装验过。
"""
import json
import subprocess
import time
from pathlib import Path

SPEC_FILE = "delivery-spec.json"
# 每集时长容差：成片可能因帧对齐差几帧；超过 max(2s, 3%) 才算差异。
DUR_TOL_ABS = 2.0
DUR_TOL_RATIO = 0.03


def _read_json(p):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return None


def _seg_seconds(seg):
    try:
        v = float(seg.get("seconds") or 0)
    except (TypeError, ValueError):
        v = 0.0
    if not v:
        for c in (seg.get("cuts") or []):
            try:
                v += float(c.get("seconds") or 0)
            except (TypeError, ValueError):
                continue
    return round(v, 2)


def spec_of(board, cfg=None):
    """从 board + 配置推导「本次该交付什么」。集号与每集目标时长都保留下来。"""
    board = board or {}
    cfg = cfg or {}
    eps = []
    total = 0.0
    segs = 0
    for ep in (board.get("episodes") or []):
        if not isinstance(ep, dict):
            continue
        try:
            no = int(ep.get("ep"))
        except (TypeError, ValueError):
            continue
        secs = round(sum(_seg_seconds(s) for s in (ep.get("segments") or [])
                         if isinstance(s, dict)), 2)
        segs += len([s for s in (ep.get("segments") or []) if isinstance(s, dict)])
        total += secs
        eps.append({"ep": no, "seconds": secs,
                    "targetSeconds": ep.get("targetSeconds")})
    eps.sort(key=lambda x: x["ep"])
    return {
        "episodes": [e["ep"] for e in eps],
        "episode_count": len(eps),
        "segments": segs,
        "seconds": round(total, 2),
        "perEpisodeSeconds": {str(e["ep"]): e["seconds"] for e in eps},
        "perEpisodeTarget": {str(e["ep"]): e["targetSeconds"] for e in eps
                             if e.get("targetSeconds") is not None},
        "aspectRatio": board.get("aspectRatio") or "",
        "resolution": cfg.get("default_resolution") or "",
        "title": board.get("source") or "",
    }


def lock(storyboard_dir, spec):
    """写锁并返回 {state: new|same|changed, prev}。changed 时保留改前值供告警。"""
    d = Path(storyboard_dir)
    prev = _read_json(d / SPEC_FILE)
    cur = dict(spec)
    cur["locked_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    state = "new" if not prev else "same"
    if prev:
        keys = ("episode_count", "segments", "aspectRatio", "resolution")
        if any(prev.get(k) != cur.get(k) for k in keys):
            state = "changed"
    try:
        d.mkdir(parents=True, exist_ok=True)
        if state != "same":
            (d / SPEC_FILE).write_text(json.dumps(cur, ensure_ascii=False, indent=2),
                                       encoding="utf-8")
    except Exception:
        pass
    return {"state": state, "prev": prev, "now": cur}


def load(storyboard_dir):
    return _read_json(Path(storyboard_dir) / SPEC_FILE)


def _probe(path):
    try:
        from grade_concat import _find_ffprobe
    except Exception:
        return None
    exe = _find_ffprobe()
    if not exe:
        return None
    try:
        r = subprocess.run([exe, "-v", "error", "-select_streams", "v:0",
                            "-show_entries", "stream=width,height:format=duration",
                            "-of", "json", str(path)],
                           capture_output=True, text=True, timeout=30)
        if r.returncode != 0:
            return None
        data = json.loads(r.stdout or "{}")
        st = (data.get("streams") or [{}])[0]
        w, h = int(st.get("width") or 0), int(st.get("height") or 0)
        dur = float((data.get("format") or {}).get("duration") or 0)
        return {"width": w, "height": h, "duration": dur} if w and h else None
    except Exception:
        return None


def _episode_video(run_root, ep):
    root = Path(run_root)
    for p in (root / "final" / ("E%02d_final.mp4" % ep),
              root / "frames" / "episodes" / ("E%02d.mp4" % ep)):
        if p.exists():
            return p
    return None


def verify(run_root, spec=None):
    """实际交付 vs 锁：返回 {issues:[(ep,kind,msg)], covered:[ep], missing:[ep], probed:bool}。"""
    root = Path(run_root)
    spec = spec or load(root / "storyboard")
    if not spec:
        return {"issues": [], "covered": [], "missing": [], "probed": False, "locked": False}
    issues = []
    covered, missing = [], []
    want_eps = [int(x) for x in (spec.get("episodes") or [])]
    probed = False
    aspect = str(spec.get("aspectRatio") or "")
    per = spec.get("perEpisodeSeconds") or {}
    for ep in want_eps:
        vid = _episode_video(root, ep)
        if not vid:
            missing.append(ep)
            continue
        covered.append(ep)
        pr = _probe(vid)
        if not pr:
            continue
        probed = True
        w, h = pr["width"], pr["height"]
        if aspect == "16:9" and not (w / float(h) > 1.6):
            issues.append((ep, "画幅", "实测 %dx%d，锁定 16:9" % (w, h)))
        elif aspect == "9:16" and not (h / float(w) > 1.6):
            issues.append((ep, "画幅", "实测 %dx%d，锁定 9:16" % (w, h)))
        dec = float(per.get(str(ep)) or 0)
        tol = max(DUR_TOL_ABS, dec * DUR_TOL_RATIO)
        if dec and abs(pr["duration"] - dec) > tol:
            issues.append((ep, "时长", "实测 %.1fs，分镜合计 %.1fs（容差 %.1fs）"
                           % (pr["duration"], dec, tol)))
    return {"issues": issues, "covered": covered, "missing": missing,
            "probed": probed, "locked": True, "spec": spec}


def describe_lock(res):
    now = res.get("now") or {}
    prev = res.get("prev") or {}
    if res["state"] == "new":
        return "交付规格已锁定：%d 集 / %d 段 / %s / %s" % (
            now.get("episode_count", 0), now.get("segments", 0),
            now.get("aspectRatio") or "-", now.get("seconds") or 0)
    if res["state"] == "changed":
        def fmt(d):
            return "%d 集/%d 段/%s" % (d.get("episode_count", 0), d.get("segments", 0),
                                      d.get("aspectRatio") or "-")
        return "交付规格已变：%s → %s（成片需按新规格重出）" % (fmt(prev), fmt(now))
    return ""


def describe_verify(res):
    if not res.get("locked"):
        return "未找到交付规格锁（旧 run），本轮只做文件计数"
    hit = len(res.get("covered") or [])
    miss = res.get("missing") or []
    msg = "%d/%d 集有整集视频" % (hit, len((res.get("spec") or {}).get("episodes") or []))
    if miss:
        msg += "；缺集：" + "、".join("E%02d" % x for x in miss[:8]) + (" …" if len(miss) > 8 else "")
    if res.get("issues"):
        msg += "；规格差异 %d 项：" % len(res["issues"]) + "；".join(
            "E%02d %s %s" % (i[0], i[1], i[2]) for i in res["issues"][:4])
    elif res.get("probed"):
        msg += "；画幅与时长实测一致"
    return msg
