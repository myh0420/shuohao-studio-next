#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⑩ 角色漂移检测的闭环辅助：纯函数 + 命令构造（webapp / CLI 共用）。

为什么单独成模块
----------------
⑩ 的真实依赖只有「⑧ 关键帧 PNG」+「③ 十视图身份圣经卡」+「frames/E*/manifest.json」，
全部在 ⑧ 结束时齐备，与 ⑨ 视频、⑪ 合集、seedance-manifest.json 都无关。
旧版把 ``seedance-manifest.json`` 的存在当开关（那是 ⑨ export 的产物），
于是 QC 被硬绑在视频之后，且结果无人消费。

本模块只做决策与 argv 构造，不执行网络/子进程；由 webapp 的 Step 与
scripts/qc_loop_cli.py 各自负责执行，保证三端同一套判定逻辑。

帧名约定：frames/E01/E01-01-c1.png（集-段-镜头，全局唯一），
可由文件名反解出 --cut 重出参数与 ⑨ 视频段的首帧。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

IMG_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
FRAME_RE = re.compile(r"^(E\d{2}-\d{2})-c(\d+)\.png$", re.IGNORECASE)
# undetermined = 两图都无可比对锚点，⑩ 不判漂移、不阻断、不触发重出；
# 与 pass 同档，但单独保留以便在报告里显示「证据不足」。
_RANK = {"pass": 0, "undetermined": 0, "warn": 1, "fail": 2, "error": 3}


def build_qc_manifest(frames_dir):
    """聚合 frames/E*/manifest.json 为 scan 需要的 {帧名: [角色]} 映射。

    【帧→角色只认「画内实际在场角色」】
    ⑧ 的 manifest.characters 是「出图要注入哪些参考图」的清单：除了分镜
    声明的 cut.characters，它还会从画面描述文本里按角色名（甚至名字前 2 字）
    「补人」最多 2 个以保证服装/长相锁定。实测「林玥公寓玄关」这类地点名
    会把角色「林玥」补进只有男主陆沉的画面，⑩ 遂拿女性圣经卡去比男主帧 →
    八维全 5/5 假 fail。新 run 由 agnes_keyframes.py 另写 onScreenCharacters
    （= 分镜声明 / @角色 精确注入的角色），本函数优先读它；旧 run 没有该
    字段才回退 characters，保证已落盘的 manifest 仍可用。

    同时写「带扩展名 / 不带扩展名」双键，兼容 scan 的两种查找方式。
    返回 (mapping, total_checks)；不写盘，由调用方决定落点。
    """
    root = Path(frames_dir)
    mapping = {}
    total = 0
    for mf in sorted(root.glob("E*/manifest.json")):
        try:
            data = json.loads(mf.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        for key, val in data.items():
            if not isinstance(val, dict):
                continue
            # 下划线前缀 = 元信息键（如 _missingRefs 缺参考图告警），不是帧条目。
            # 以前没有这类键，加这条是为了防止元信息被当成「画内角色」读出假漂移。
            if str(key).startswith("_"):
                continue
            src = (val.get("onScreenCharacters") if "onScreenCharacters" in val
                   else val.get("characters"))
            if not src:
                continue
            chars = [str(c) for c in src if c]
            if not chars:
                continue
            total += len(chars)
            k = str(key)
            fname = str(val.get("file") or (k if k.lower().endswith(tuple(IMG_EXT)) else k + ".png"))
            mapping[fname] = chars
            mapping[k] = chars
    return mapping, total


def parse_qc_results(path):
    """解析 qc-results.json（list of rows）→ (by_frame, fail_frames, warn_frames)。

    同一帧有多个角色时取「最差」结论；error / 非标准 level 一律按最差处理，
    避免 VLM 超时被当成通过而漏重出。
    """
    p = Path(path)
    try:
        rows = json.loads(p.read_text(encoding="utf-8")) if p.exists() else []
    except Exception:
        rows = []
    by_frame = {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        frame = str(row.get("frame") or "").strip()
        if not frame:
            continue
        level = str(row.get("level") or "").lower()
        if level not in _RANK or row.get("error"):
            level = "error"
        try:
            mx = int(row.get("max") or 0)
        except (TypeError, ValueError):
            mx = 0
        cur = {
            "level": level, "max": mx,
            "charName": str(row.get("charName") or ""),
            "reasons": list(row.get("reasons") or []),
        }
        old = by_frame.get(frame)
        if (old is None or _RANK[level] > _RANK[old["level"]]
                or (level == old["level"] and mx > old["max"])):
            by_frame[frame] = cur
    fails = sorted(f for f, v in by_frame.items() if v["level"] in ("fail", "error"))
    warns = sorted(f for f, v in by_frame.items() if v["level"] == "warn")
    return by_frame, fails, warns


def frame_to_cut(frame_name):
    """'E01-01-c2.png' → {'ep':1,'seg':'E01-01','cut':2,'spec':'E01-01:2'}。"""
    m = FRAME_RE.match(Path(str(frame_name)).name)
    if not m:
        return None
    seg, cut = m.group(1), int(m.group(2))
    return {"ep": int(seg[1:3]), "seg": seg, "cut": cut, "spec": f"{seg}:{cut}"}


def plan_regen(fail_frames, frames_dir=None):
    """把 fail 帧按集分组为 agnes_keyframes.py 的 --cut 参数。

    返回 {ep:int → [spec,...]}；无法反解或磁盘上找不到该帧的条目跳过
    （QC 结果可能是旧 run 残留，别拿它去覆盖别的目录）。
    """
    out = {}
    for frame in fail_frames or []:
        info = frame_to_cut(frame)
        if not info:
            continue
        if frames_dir is not None:
            p = Path(frames_dir) / f"E{info['ep']:02d}" / Path(str(frame)).name
            if not p.exists():
                continue
        out.setdefault(info["ep"], [])
        if info["spec"] not in out[info["ep"]]:
            out[info["ep"]].append(info["spec"])
    return {ep: specs for ep, specs in sorted(out.items()) if specs}


def write_recheck_manifest(mapping, fail_frames, path):
    """从全量 qc-manifest 中挑出待复检帧，写成只含这些帧的临时 manifest。

    scan 加 --manifest-only 后就只检这些帧，不用把 200 帧重新烧一遍 vision。
    """
    want = set()
    for f in fail_frames or []:
        name = Path(str(f)).name
        want.add(name)
        if name.lower().endswith(tuple(IMG_EXT)):
            want.add(name.rsplit(".", 1)[0])
    subset = {k: v for k, v in (mapping or {}).items() if k in want}
    Path(path).write_text(json.dumps(subset, ensure_ascii=False, indent=1), encoding="utf-8")
    return len(subset)


def merge_results(base_path, recheck_path):
    """把复检结果按 (frame, charName) 覆盖回主结果，返回合并后的 rows。"""
    def _load(p):
        try:
            v = json.loads(Path(p).read_text(encoding="utf-8"))
            return v if isinstance(v, list) else []
        except Exception:
            return []
    rows = _load(base_path)
    fresh = _load(recheck_path)
    idx = {}
    for i, r in enumerate(rows):
        if isinstance(r, dict):
            idx[(str(r.get("frame") or ""), str(r.get("charName") or ""))] = i
    for r in fresh:
        if not isinstance(r, dict):
            continue
        key = (str(r.get("frame") or ""), str(r.get("charName") or ""))
        if key in idx:
            rows[idx[key]] = r
        else:
            idx[key] = len(rows)
            rows.append(r)
    Path(base_path).write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    return rows


def pick_first_frame(frames_dir, seg_id, qc_state=None, require_pass=True, allow_unknown=False):
    """⑨ 视频首帧：找该段的第一张关键帧。

    require_pass=True 且给了 qc_state 时，只接受 ⑩ 结论为 pass/warn/undetermined 的帧；
    undetermined = 两图都无可比对锚点、不判漂移，与 pass/warn 一样不阻断 ⑨；
    allow_unknown=True 时，qc_state 里没有记录的帧按“未检”放行（单集重切/新帧还没跑 ⑩
    的常见情况）；显式 fail/error 仍跳过。
    整段都不合格就返回 None（调用方回退文生视频，不拿漂移帧去生成视频）。
    """
    info = frame_to_cut(f"{seg_id}-c1.png")
    ep = info["ep"] if info else None
    if ep is None:
        m = re.match(r"^E(\d{2})-", str(seg_id))
        ep = int(m.group(1)) if m else None
    if ep is None:
        return None
    d = Path(frames_dir) / f"E{ep:02d}"
    cands = sorted(d.glob(f"{seg_id}-c*.png"))
    for p in cands:
        if not require_pass:
            return str(p)
        state = (qc_state or {}).get(p.name)
        if state:
            if state.get("level") in ("pass", "warn", "undetermined"):
                return str(p)
            continue
        if allow_unknown:
            return str(p)
    return None


def gate_decision(by_frame, cfg):
    """最终门禁：返回 {'block', 'fails', 'summary'}。

    qc_fail_action=report（默认）永远不阻断；=block 且仍有 fail/error 帧才阻断
    ⑨/⑪。qc_block_max_fails 可给误报留一点容忍度。
    """
    action = str((cfg or {}).get("qc_fail_action") or "report").lower()
    fails = sorted(f for f, v in (by_frame or {}).items() if v["level"] in ("fail", "error"))
    try:
        tolerate = max(0, int((cfg or {}).get("qc_block_max_fails") or 0))
    except (TypeError, ValueError):
        tolerate = 0
    blocked = bool(action == "block" and len(fails) > tolerate)
    summary = (f"共 {len(by_frame or {})} 帧受检，{len(fails)} 帧未通过"
               f"（策略 {action}，容忍 {tolerate}）")
    return {"block": blocked, "fails": fails, "summary": summary}


def scan_argv(node, qc_script, frames_dir, manifest_path, out_path, concurrency=3):
    return [str(node), str(qc_script), "scan", str(frames_dir),
            "--manifest", str(manifest_path), "--manifest-only",
            "--concurrency", str(max(1, int(concurrency))),
            "--out", str(out_path)]


def regen_argv(python, kf_script, board_file, cast_dir, scene_props_dir,
               frames_dir, ep, cut_specs, profile="", concurrency=1, gap=4.0):
    args = [str(python), str(kf_script),
            "--storyboard", str(board_file),
            "--refs", str(cast_dir),
            "--scenes", str(scene_props_dir),
            "--outdir", str(Path(frames_dir) / f"E{int(ep):02d}"),
            "--ep", str(int(ep)),
            "--cut", *[str(s) for s in cut_specs],
            "--force",
            "--concurrency", str(max(1, min(8, int(concurrency)))),
            "--gap", str(max(0.0, float(gap))),
            # QC 重出是同步步骤：跑在流水线 env 下会继承回调三要素，
            # 不显式关掉就会 202 秒退，调用方拿着「成功」却还没有图。
            "--async-mode", "sync"]
    if profile:
        args += ["--profile", str(profile)]
    return args
