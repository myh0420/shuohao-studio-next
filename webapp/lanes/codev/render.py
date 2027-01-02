#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P184 从 codev.py 拆出的渲染：render_plan、高清混排、版本停靠、SSIM 质检、时长探针

拆出原因：codev.py 到 3457 行、68 个函数，改一处要翻半本书；C6 一个函数就 561 行。
按函数级依赖图（0 个强连通分量）切成 core / gate / edit / render / prev / cost / steps
七块，本文件是 render 块。函数体与原文件逐字一致，只是搬了位置。

依赖 core、gate。对外统一由 codev.py 门面 re-export，`from lanes.codev import xxx` 一行不用改。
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
    CODEV_PROBE_GRAD_MIN,
)
from .gate import (  # noqa: F401  P184 拆分后按依赖图引用
    patch_min_shot,
    prefix_missing,
)
from app_state import safe_unlink  # noqa: F401  P187 运行期安全删除

def render_plan(out_dir, edit, frames, ext="jpg", scene=None, detail=None):
    """这一趟从第几帧起渲，以及为什么（P99 / P100）。

    返回 `(start, from_shot, why, note)`：
    - `start = 0`：整段渲（第一次跑、内容全变了、没有可复用的前缀）
    - `start = None`：一帧都不用渲（每一镜的指纹和上一趟一样，帧也在，绘制内核也没变）
    - `why`：`full` / `hash` / `patch` / `none` / `prefix` / `scene` / `stale`

    `detail`（P103）：传一个空字典进来，函数会写进去这一趟「比过哪几个点、哪几个帧
    判不了」——结构化清单，而不是只在说明里写一句话。页面要能一条条摆出来。
    """
    out = Path(out_dir)
    frames = Path(frames)
    total = int(edit.get("frames") or 0)
    if total <= 0:
        return 0, 0, "full", ""
    prev = {}
    try:
        prev = json.loads((frames / "frames.json").read_text(encoding="utf-8")) or {}
    except Exception:
        prev = {}
    # P100：先比绘制内核。表一个字没改、但画帧的 JS 改了，也必须整段重造——
    # 否则新代码画的画面永远出不来，而账上还写着"按指纹比对、省 100%"。
    # `scene=None` = 调用方没算，自己算；`scene=""` = 调用方算不出来，这一项不比。
    try:
        cur_scene = scene if scene is not None else codev_render.scene_sig()
    except Exception:
        cur_scene = ""
    prev_scene = prev.get("scene_sig")
    if cur_scene and prev_scene and cur_scene != prev_scene:
        return (0, 0, "scene",
                "画帧内核变了（%s → %s）→ 整段重造" % (prev_scene, cur_scene))
    prev_sigs = prev.get("shot_sigs")
    sigs = codev_plan.shot_sigs(edit)
    # 盘上有没有帧？一张都没有就没有"前缀"可言。
    have = len([x for x in frames.glob("[0-9]*.*")
                if x.suffix.lower() in (".jpg", ".png")]) if frames.is_dir() else 0
    if have <= 0:
        return 0, 0, "full", "盘上还没有帧"
    if isinstance(prev_sigs, list) and len(prev_sigs) == len(sigs):
        changed = codev_plan.first_changed_shot(edit, prev_sigs)
        if not changed:
            if have >= total:
                return None, 0, "none", "每一镜都和上一趟一样，帧也齐"
            return 0, 0, "full", "内容没变但帧不齐（盘上 %d/%d）" % (have, total)
        start = codev_plan.frame_of_shot(edit, changed)
        why = "hash"
        from_shot = changed
    else:
        # 老任务：frames.json 里没有逐镜指纹。退回 P98 的记账法，并说明这是兜底。
        from_shot = patch_min_shot(out)
        if not from_shot:
            return 0, 0, "full", "没有逐镜指纹、这一轮也没改表"
        start = codev_plan.frame_of_shot(edit, from_shot)
        why = "patch"
    if start <= 0 or start >= total:
        return 0, 0, "full", "起点算出来是 %s（整段才 %d 帧）" % (start, total)
    miss = prefix_missing(frames, start, ext)
    if miss:
        return (0, 0, "prefix",
                "前缀缺 %d 帧（最早缺第 %d 帧）→ 退回整段，省不了" % (len(miss), miss[0]))
    # P101：文件在、内核也没变，还不算数——前缀末帧的内容也得是那一版画出来的。
    # 换过编码参数、手工替过帧、上一版画法留下的帧，文件名全都对得上。
    # P102：只看起点前一帧，中间某帧被换就漏了。改成按前缀长度取三个点
    # （末尾 / 3/4 / 1/2，外加 1/4），每点都比一次；并且每点还看结构度，
    # 太素的帧 dHash 本身就不可信，标"判不了"，不假装查过。
    # 代价：多的几个点是毫秒级；比整段重造四十秒便宜三个数量级。
    _plan_probe_note = ""
    try:
        probes = [p for p in (prev.get("probe_sigs") or []) if isinstance(p, dict)]
        if not probes:
            # 老账没有镜内抽点，退回 P101 的每镜末帧
            probes = [dict(t) for t in (prev.get("tail_sigs") or []) if isinstance(t, dict)]
        if probes:
            picked, unclear, checked = [], [], []
            for want in sorted({start - 1, start - start // 4, start - start // 2,
                                start - start * 3 // 4} - {0}):
                if want <= 0:
                    continue
                near = None
                for p in probes:
                    try:
                        i = int(p.get("idx"))
                    except Exception:
                        continue
                    if i >= start:
                        continue
                    if near is None or abs(i - want) < abs(int(near.get("idx")) - want):
                        near = p
                if near is not None and near not in picked:
                    picked.append(near)
            for p in picked:
                idx = int(p.get("idx") or 0)
                now = codev_render.frame_probe(frames, idx, ext)
                was = str(p.get("dhash") or "")
                grad = min(float(p.get("grad") or 0), float((now or {}).get("grad") or 0))
                if not now or not was:
                    continue
                if grad < CODEV_PROBE_GRAD_MIN:
                    # 判不了就说判不了：这帧基本都是同色，指纹算两次都可能不同。
                    unclear.append(idx)
                    if detail is not None:
                        detail.setdefault("unclear", []).append(
                            {"idx": idx, "grad": round(grad, 2),
                             "why": "结构度低于 %.1f，同色区域太多，指纹不可信" % CODEV_PROBE_GRAD_MIN})
                        detail.setdefault("checked", []).append(
                            {"idx": idx, "grad": round(grad, 2), "ok": None})
                    continue
                if now.get("dhash") != was:
                    if detail is not None:
                        detail.setdefault("checked", []).append(
                            {"idx": idx, "grad": round(grad, 2), "ok": False,
                             "old": was, "new": now.get("dhash")})
                        detail["stale_at"] = idx
                    return (0, 0, "stale",
                            "前缀第 %d 帧内容对不上（检查点 %d/%d，%s → %s）→ 退回整段"
                            % (idx, picked.index(p) + 1, len(picked), was,
                               now.get("dhash")))
                if detail is not None:
                    detail.setdefault("checked", []).append(
                        {"idx": idx, "grad": round(grad, 2), "ok": True})
            _plan_probe_note = ""
            if picked:
                _plan_probe_note = "前缀比过 %d 个点" % len(picked)
                if unclear:
                    _plan_probe_note += "（其中 %d 个帧太素、判不了：第 %s 帧）" % (
                        len(unclear), "、".join(str(x) for x in unclear[:3]))
            if detail is not None:
                detail["checked_count"] = len(picked)
                detail["unclear_count"] = len(unclear)
    except Exception:
        _plan_probe_note = ""
    return start, from_shot, why, _plan_probe_note


# ── C4 逐帧 ───────────────────────────────────────────────────────────────
def _park_versions(frames):
    """把 `frames/sample_prev` 临时挪到 `frames` 旁边（P97-1f，P98 已澄清原因）。

    **注意（P98 自查纠正）**：逐帧器清理只删输出目录**顶层**的图片，不递归，
    所以 `sample_prev` 里的文件本来不会丢。这里挪一下是防御（万一清理口径变化），
    不是"整段渲会清空子目录"的根因修法；根因见 `versions_any`（取错镜）。
    挪到 `<out>/versions_park`，渲完再挪回来（同名合并，不覆盖）。
    """
    frames = Path(frames)
    src = frames / "sample_prev"
    if not src.is_dir():
        return None
    dst = frames.parent / "versions_park"
    try:
        if dst.exists():
            for p in list(dst.glob("*")):
                try:
                    p.replace(src / p.name)
                except Exception:
                    pass
        dst.mkdir(parents=True, exist_ok=True)
        src.replace(dst / "sample_prev")
        return dst / "sample_prev"
    except Exception:
        return None


def _unpark_versions(frames, parked):
    """渲完把版本帧挪回 `frames/sample_prev`（合并：原有同名的不动）。"""
    if parked is None:
        return
    frames = Path(frames)
    dst = frames / "sample_prev"
    try:
        dst.mkdir(parents=True, exist_ok=True)
        for p in list(Path(parked).glob("*")):
            tgt = dst / p.name
            if not tgt.exists():
                try:
                    p.replace(tgt)
                except Exception:
                    pass
    except Exception:
        pass


def _render_hi_mixed(ctx, edit, frames, out, hi, shot, reuse, max_copy):
    """P126：按镜 4K 的渲染段。

    顺序不能反：低清整段先渲（它是"缺帧兜底"的唯一来源），再点名几镜按 4K 补渲，
    最后其余帧放大到 4K 画幅。反过来做的话，4K 帧会被低清渲的"清目录"删掉。
    """
    import codev_hi
    lo = dict(edit)
    # 低清那一遍固定折半（4K → 1080，1080 → 540）。只为"有个底子可放大"，
    # 不追求好看：这些帧最终不会进成片，会被放大后覆盖。
    lo["w"] = max(2, int(edit["w"]) // 2)
    lo["h"] = max(2, int(edit["h"]) // 2)
    lo_dir = out / "frames_lo"
    codev_render.render(lo, lo_dir, reuse=reuse, max_copy=max_copy, ext=shot)
    # 上一轮留在 frames 里的帧必须清掉：这一档每次整段重造，旧帧留着会混尺寸、混镜内容，
    # 编码器按第一帧的尺寸读整个序列，剩下的帧会被硬拉——出来是糊的，还查不出原因。
    for p in frames.glob("*.*"):
        if p.suffix.lower() in (".jpg", ".jpeg", ".png"):
            try:
                safe_unlink(p)
            except Exception:                     # noqa: BLE001
                pass
    doc = codev_hi.promote(edit, hi, lo_dir, frames, ext=shot,
                           reuse=reuse, max_copy=max_copy)
    codev_hi.write_note(out, doc)
    return doc


# ── C6 合成 + 质检 ────────────────────────────────────────────────────────
def _probe_dur(path):
    import subprocess
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                            "-of", "default=nw=1:nk=1", str(path)],
                           capture_output=True, text=True, timeout=120)
        return float((r.stdout or "0").strip() or 0)
    except Exception:
        return 0.0


def _ssim_of(a, b, timeout=600):
    """两条成片之间的全片 SSIM（0–1，1 = 看不出差别）。

    P132：口径与长片基线的 `--ssim-pair` 完全一致——都取 ffmpeg `ssim` 滤镜那行
    里的 `All:` 数，不按镜取平均、不做缩放对齐。两处各留一份实现是故意的：
    长片基线那个脚本要能被单独拷走跑，少一个 import 就少一次"跑不起来"。
    """
    import re as _re
    import subprocess
    try:
        r = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(a), "-i", str(b),
                            "-lavfi", "ssim", "-f", "null", "-"],
                           capture_output=True, text=True, timeout=timeout)
    except Exception:
        return None
    m = _re.search(r"All:([0-9.]+)", (r.stderr or "") + (r.stdout or ""))
    return float(m.group(1)) if m else None


def _ssim_by_shot(new_mp4, prev_mp4, shots, max_shots=None, timeout=120):
    """逐镜 SSIM：整片掉 0.4% 到底掉在哪一镜？这是把问号换成镜号的那一步。

    P133：整片那个数只回答"掉了没有"，不回答"改哪一镜改坏的"。剪辑表里每一镜都有
    `dur`，按累计起止把两版各切一段出来单独比，就能指到镜号。切段用同一条时间轴，
    两版同一位置各切一刀——所以它比的是"这一镜的画面"而不是"整片重排”。

    P134：`max_shots` 默认改成 **None = 全部镜**。P133 只比前六镜，理由是"诊断不必
    全量"；但真机上 8 镜的长片一旦掉在后半段，那条结论就变成"整片掉了 0.4%，逐镜
    都很好"——比不答更误导。

    P135：全镜放开的代价这一批才量。真账里 3 镜用掉 1.2 秒上下，按每镜 0.4 秒线性推，
    12 镜就是 5 秒——**这点代价值得付，不该设上限**。所以这一版把 `_ssim_by_shot_timed`
    的预算默认给到 90 秒，只防"片子特别长 + 机器特别忙"那种极端情形；
    真触发时账里照实写"比到第 k 镜就停"，不糊成"逐镜都好"。
    这个函数保留旧签名（返回 list），单测与老调用点都不用改。
    """
    return _ssim_by_shot_timed(new_mp4, prev_mp4, shots, max_shots=max_shots,
                               timeout=timeout, budget_sec=None)["rows"]


# P135：逐镜比这一段的预算。90 秒对 12 镜（约 5 秒）是十几倍余量，
# 只有在"片子 12 镜 + 机器被别的活占满"时才会碰到；碰到就停手并记账。
SSIM_BUDGET_SEC_DEFAULT = 90.0


def _ssim_by_shot_timed(new_mp4, prev_mp4, shots, max_shots=None, timeout=120,
                        budget_sec=SSIM_BUDGET_SEC_DEFAULT):
    """逐镜 SSIM + 用时账。返回 `{rows, ms, n, shots, degraded, why}`。

    为什么要"用时"这一格：P134 把上限放开以后，页面只说"逐镜 8 镜全比"，
    却没人知道这 8 镜花了多久。这一批真量了一次（3 镜 1.2 秒、每镜约 0.4 秒），
    于是才敢说"12 镜约 5 秒，值得付"。没有这个数就只能猜，猜的结果通常是
    "为了保险把上限调回 6"——那又把 P134 修掉的误导带回来。

    预算超了就停手：`degraded=True`，`why` 里写"比到第几镜用掉多少秒"。
    停手不是失败，是"这一格只能给到这儿"，账里必须说出来。
    """
    t_start = time.time()
    rows = []
    t0 = 0.0
    _all = list(shots or [])
    try:
        _cap = len(_all) if max_shots in (None, "", 0) else max(1, int(max_shots))
    except (TypeError, ValueError):
        _cap = len(_all)
    lst = _all[:_cap]
    degraded, why = False, ""
    budget = None
    try:
        if budget_sec not in (None, "", 0):
            budget = float(budget_sec)
    except (TypeError, ValueError):
        budget = None
    for i, s in enumerate(lst):
        if budget is not None and (time.time() - t_start) > budget:
            degraded = True
            why = ("逐镜比到第 %d 镜已用 %.1f 秒，超过预算 %g 秒，剩下 %d 镜没比"
                   % (len(rows), time.time() - t_start, budget, len(lst) - len(rows)))
            break
        try:
            d = float((s or {}).get("dur") or 0)
        except (TypeError, ValueError):
            d = 0.0
        if d <= 0.1:
            t0 += max(0.0, d)
            continue
        one = None
        try:
            r = subprocess.run(
                ["ffmpeg", "-hide_banner",
                 "-ss", "%.3f" % t0, "-t", "%.3f" % d, "-i", str(new_mp4),
                 "-ss", "%.3f" % t0, "-t", "%.3f" % d, "-i", str(prev_mp4),
                 "-lavfi", "ssim", "-f", "null", "-"],
                capture_output=True, text=True, timeout=timeout)
            m = re.search(r"All:([0-9.]+)", (r.stderr or "") + (r.stdout or ""))
            one = float(m.group(1)) if m else None
        except Exception:
            one = None
        rows.append({"i": i + 1, "t0": round(t0, 2), "dur": round(d, 2), "ssim": one})
        t0 += d
    return {"rows": rows, "ms": int(round((time.time() - t_start) * 1000)),
            "n": len(rows), "shots": len(lst), "degraded": degraded, "why": why}
