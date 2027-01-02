#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P185 从 talk.py 拆出的图像动效：PIL 摇移/缩放、动效指纹、响度归一

拆出原因：talk.py 到 2284 行、64 个函数，T5 一个函数就 239 行，改一处要翻半本书。
按函数级依赖图（0 个多节点强连通分量）切成 core / view / beats / probe / finalcache /
steps_text / steps_board / motion / finalize 九块，本文件是 motion 块。
函数体与原文件逐字一致，只是搬了位置。

依赖 `core`、`beats`、`probe`。对外统一由 talk.py 门面 re-export，`from lanes.talk import xxx` 一行不用改。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import talk_core
import check_talk
import publish                       # P57：产物发布契约（临时文件 → 校验 → 原子换名）
from pipeline import Step
from job_runtime import _PipelineCancelled

from lanes import snapshot as _snap
from lanes import media_bridge as _mb   # P36：P30 原语层接线（失败自动退回旧实现）
from lanes import heartbeat as _hb      # P60：阶段心跳（"第几帧/多久没动"，失败静默）


from .core import (  # noqa: F401  P185 拆分后按依赖图引用
    _cfg,
    _clip_sem,
)
from .beats import (  # noqa: F401  P185 拆分后按依赖图引用
    _force,
    _fresh,
)
from .probe import (  # noqa: F401  P185 拆分后按依赖图引用
    _clip_ok,
)
from app_state import safe_unlink  # noqa: F401  P187 运行期安全删除

# ── T5 合成 ───────────────────────────────────────────────────────────────
_PIL_ZOOM = 1.03     # 推/拉幅度：3% 线性。再大就会啃掉 _FIT_W 留的那 2% 版心
_PIL_SUPER = 2       # 超采样倍数：先放大再 zoompan，"缩下来"才不会把 1px 网格插成条带
# 中间片段是"半成品"：后面还要被 T5 合成用 crf20 再压一遍，所以在这一代追画质
# 没有意义，该省的是时间。实测同一张细网格图板（5.15s / 1080×1920 / 2× 超采样）：
#   veryfast/c16 2.81s 1.00MB  ·  ultrafast/c18+still 2.25s 5.83MB  ·  PSNR 50.2dB
# 13 镜省下 7s 上下；代价是中间片段体积 ×6（跑完就跟产出目录一起删，不进成片）。
_PIL_CRF = 18
_PIL_PRESET = "ultrafast"
_PIL_TUNE = ["-tune", "stillimage"]   # 单张静帧铺时长：stillimage 的码率分配更合适

# 按板型定推拉方向：这几类板有明确语义，别交给"奇偶交替"随手决定。
#   in  = 推近（往前走 / 把数字逼近观众）        out = 拉远（揭示环境、把人放到画面里）
# 表里没有的板（hook / chapter / claim / quote / compare）继续奇偶交替——那几类
# 都是"一整块注意力"，推或拉都成立，交替反而让整片有呼吸。
_MOTION_DIR = {
    "timeline-rail": "in",   # 时间在往前走
    "flow-steps": "in",      # 步骤在推进
    "route-map": "in",       # 动线在逼近终点
    "data-card": "in",       # 巨号数字推近压场
    "stat-grid": "in",
    "place-map": "out",      # 先给地点、再拉开交代位置关系
    "person-card": "out",    # 从脸退到全身，观众才看清"这是谁"
}


def _motion_dir(board, idx, mode="semantic"):
    """这一镜是推近还是拉远。

    mode 由镜头配方（P32）给：semantic=按板型表 + 其余奇偶交替（原行为）；
    all-in=每镜都推近（短视频钩子，镜头一直往里走）；alternate=纯奇偶交替
    （不看板型，适合"只想让画面有点呼吸"的纪录片感）。
    """
    mode = str(mode or "semantic")
    if mode == "all-in":
        return "in"
    if mode == "alternate":
        return "in" if idx % 2 == 0 else "out"
    return _MOTION_DIR.get(str(board or ""), "in" if idx % 2 == 0 else "out")


def _zoom_of(ctx):
    """推拉幅度：配方或手填的 talk_zoom，缺省仍是 3%。越界一律夹回安全区间。"""
    try:
        z = float(_cfg(ctx, "talk_zoom", _PIL_ZOOM))
    except (TypeError, ValueError):
        z = _PIL_ZOOM
    return max(1.0, min(1.08, z))


def _dir_mode_of(ctx):
    d = str(_cfg(ctx, "talk_dir", "semantic") or "semantic")
    return d if d in ("semantic", "all-in", "alternate") else "semantic"


def _motion_sig(ctx, frames, size):
    """动效片段的"配方指纹"。配方变了就必须重编，不能拿旧片段凑（只比 mtime 会漏）。"""
    import hashlib
    _dm = _dir_mode_of(ctx)
    body = {
        "v": 5,                      # v5：幅度/方向可配（P32 镜头配方），旧片段必须重编
        "zoom": _zoom_of(ctx),
        "dirmode": _dm,
        "super": _PIL_SUPER,
        "size": list(size),
        "crf": _PIL_CRF,
        "preset": _PIL_PRESET,
        "tune": list(_PIL_TUNE),
        "dir": [_motion_dir(f.get("board"), i, _dm) for i, f in enumerate(frames)],
        "durs": [round(float(f["dur"]), 3) for f in frames],
        "files": [Path(f["file"]).name for f in frames],
    }
    return hashlib.md5(json.dumps(body, sort_keys=True).encode()).hexdigest()[:16]


def _pil_motion(ctx, frames, size):
    """pil 静帧 → 每镜一条"缓慢推近 / 拉远"的小片（Ken Burns）。

    一镜一张 PNG 铺时长是 pil 通道最大的短板：画面完全不动，就是 PPT 式卡点。
    这里不逐帧重渲图板（那要 30× 的 Pillow 调用），只在 ffmpeg 里对已渲好的静帧
    做 3% 的线性推/拉——视觉上"镜头在动"，成本是每镜 2s 上下的短编码。
    方向由 `_motion_dir()` 定：时间轴/流程/动线/数字类一律推近（"在往前走"），
    地点/人物类一律拉远（"把环境交待出来"），其余板按镜序奇偶交替，整片不朝一个
    方向一直漂。幅度与方向策略可被镜头配方（P32，`talk_zoom` / `talk_dir`）覆盖：
    3 分钟片按 1.02 更稳、15 秒钩子按 1.06 更抓人——但幅度超过 3% 会啃版心，
    配方层已经带了告警。

    **先 2 倍超采样再 zoompan**：图板本身只有 1080 宽，直接放大 3% 会把 1px 的网格线
    插成 1–2px 不等宽，暗底上看着像横条带；先把画布 lanczos 放大到 2160×3840 再裁切
    缩放，网格线与字缘都是"缩下来"的，实测干净（每镜 1.5s→2.3s，整片多约 10s）。

    返回片段的绝对路径列表（按镜序）；任何一步失败返回 []，由调用方回落到静帧 concat。

    逐镜一条 ffmpeg（不是"13 输入 + 13 输出"的大命令）：实测后者 45s 片要 103s，
    因为 13 路 zoompan 同时在跑，PNG 解码与缩放争内存带宽；逐镜约 2.3s/镜。
    代价是任务面板里多几行 T5 动效步骤，换来的是更快、更可取消、单镜失败不连坐。
    """
    w, h = size
    clips_dir = ctx.output_path / "frames" / "clips"
    clips_dir.mkdir(parents=True, exist_ok=True)
    outs = [clips_dir / ("%03d.mp4" % (i + 1)) for i in range(len(frames))]
    total = len(outs)

    # 配方指纹对不上就把旧片段全删：宁可重编，也不要"改了参数但成片没变"
    sig = _motion_sig(ctx, frames, size)
    stamp = clips_dir / ".build"
    old_sig = stamp.read_text(encoding="utf-8").strip() if stamp.exists() else ""
    if old_sig != sig:
        for p in clips_dir.glob("*.mp4"):
            safe_unlink(p)
        # P57：原子写。这个指纹是"片段属于哪套配方"的唯一凭据，半截写下去等于指纹乱码，
        # 下一轮就会把所有片段当过期全删重编（白烧一遍）。
        publish.atomic_write_text(stamp, sig)
    # 指纹是 md5，人看不懂；旁边留一份"这套镜头长什么样"，T5 的沿用判断
    # 才能说清"上次 3% / 这次 5%"，而不是只报一句"指纹不一致"。
    try:
        publish.atomic_write_json(clips_dir / ".build.json", {
            "zoom": round(_zoom_of(ctx), 4), "dir": _dir_mode_of(ctx),
            "at": time.strftime("%Y-%m-%d %H:%M:%S")}, indent=None)
    except Exception:
        pass

    # 13 镜片段并发编码：每镜是一条独立 ffmpeg，顺序跑只用到一个 x264。
    # 名额走进程内共享信号量（`clip_workers`，默认 3），两条口播并行时共用，
    # 不会各自开满；0 表示不限。
    try:
        _workers = max(0, int(_cfg(ctx, "clip_workers", 3) or 0))
    except (TypeError, ValueError):
        _workers = 3
    _sem = _clip_sem(_workers)

    _zoom = _zoom_of(ctx)
    _dm = _dir_mode_of(ctx)

    def _build_args(i, f, out):
        src = Path(f["file"])
        dur = float(f["dur"])
        n = max(2, int(round(dur * 30)))
        if _motion_dir(f.get("board"), i, _dm) == "in":
            z = "1+%.4f*on/%d" % (_zoom - 1.0, n)
        else:
            z = "%.4f-%.4f*on/%d" % (_zoom, _zoom - 1.0, n)
        vf = ("scale=%d:%d:flags=lanczos,"
              "zoompan=z='%s':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
              ":d=1:s=%dx%d:fps=30,format=yuv420p"
              % (w * _PIL_SUPER, h * _PIL_SUPER, z, w, h))
        args = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-loop", "1", "-framerate", "30", "-t", "%.3f" % dur,
                "-i", str(src.resolve()), "-vf", vf,
                "-an", "-c:v", "libx264", "-preset", _PIL_PRESET, "-crf", str(_PIL_CRF)]
        args += list(_PIL_TUNE) + ["-pix_fmt", "yuv420p", "-r", "30", str(out)]
        return args

    def _one(i, f, out):
        """编一镜。返回 (镜号, ok / "skip" / "cancel")。"""
        # 复用条件必须验内容：只看 mtime 会把上次停掉时写了一半的片段当成品（见 _clip_ok）
        if not _force(ctx, "t5") and _fresh(out, [Path(f["file"])]) and _clip_ok(out, f["dur"]):
            return i, "skip"
        if _sem is not None:
            _sem.acquire()
        try:
            if getattr(ctx, "is_cancelled", lambda: False)():
                return i, "cancel"
            ctx.run("T5 动效 %02d/%02d" % (i + 1, total),
                    _build_args(i, f, out), timeout=180)
        except _PipelineCancelled:
            return i, "cancel"
        finally:
            if _sem is not None:
                _sem.release()
        return i, ("ok" if _fresh(out, []) else "bad")

    todo = [(i, f, outs[i]) for i, f in enumerate(frames)]
    _mark = len(getattr(ctx, "steps", []) or [])
    if _workers > 1 and len(todo) > 1:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(_workers, len(todo))) as ex:
            results = list(ex.map(lambda p: _one(*p), todo))
    else:
        results = [_one(*p) for p in todo]

    # 并发时线程起跑有几十毫秒抖动，步骤会以 01/03/02 的顺序落进面板。
    # 名字里带零填充序号，按名字排回来即可（只重排本次新增的那一段，不碰前面的步骤）。
    _steps = getattr(ctx, "steps", None)
    if isinstance(_steps, list) and _workers > 1 and len(_steps) > _mark:
        _seg = _steps[_mark:]
        _steps[_mark:] = sorted(_seg, key=lambda s: str(s.get("name") or ""))
        if hasattr(ctx, "notify"):
            ctx.notify()

    if any(r[1] == "cancel" for r in results):
        raise _PipelineCancelled("T5 动效编码时任务被取消")
    bad = [r[0] + 1 for r in results if r[1] == "bad"]
    if bad:
        ctx.warnings.append("T5 合成: 第 %s 镜动效编码失败，本次回落静帧 concat"
                            % "、".join(str(b) for b in bad))
        return []
    return outs


def _loudnorm_af(ctx, src, target=-14.0, tp=-1.5, lra=11.0):
    """两遍 loudnorm：先量 measured_*，再线性补偿，才能真正落到 -14.0±0.2。

    单遍（动态式）实测只到 -15.1 LUFS，且会让底噪随段起伏。
    量测失败（ffmpeg 缺 loudnorm、解析不到 JSON）就退回单遍，不让 T5 挂。
    """
    try:
        import subprocess as _sp
        # P36：量测腿先走原语层（media.audio.measure，含 -inf / 无音轨的人话失败），
        # af 模板仍由这里拼——那是 T5 的口径，不经原语改写。
        m = _mb.loudnorm_measured(src, target=target, tp=tp, lra=lra)
        if m is not None:
            af = ("loudnorm=I=%s:TP=%s:LRA=%s:measured_I=%s:measured_TP=%s"
                  ":measured_LRA=%s:measured_thresh=%s:offset=%s:linear=true:print_format=summary"
                  % (target, tp, lra, m["input_i"], m["input_tp"], m["input_lra"],
                     m["input_thresh"], m.get("target_offset", "0.0")))
            return af
        r = _sp.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(src),
                     "-af", "loudnorm=I=%s:TP=%s:LRA=%s:print_format=json" % (target, tp, lra),
                     "-f", "null", "-"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                    timeout=180)
        blob = r.stderr or ""
        i, j = blob.find("{"), blob.rfind("}")
        m = json.loads(blob[i:j + 1])
        af = ("loudnorm=I=%s:TP=%s:LRA=%s:measured_I=%s:measured_TP=%s"
              ":measured_LRA=%s:measured_thresh=%s:offset=%s:linear=true:print_format=summary"
              % (target, tp, lra, m["input_i"], m["input_tp"], m["input_lra"],
                 m["input_thresh"], m.get("target_offset", "0.0")))
        return af
    except Exception as e:
        ctx.warnings.append("T5 合成: loudnorm 两遍量测失败（%s），退回单遍" % e)
        return "loudnorm=I=%s:TP=%s:LRA=%s" % (target, tp, lra)


def _motion_stale(ctx, frames, size):
    """成片里那套动效，和这次要用的配方是不是同一套？

    只看 mtime 会漏掉"只改了配方"：frames.json 没变、voice.json 没变，成片也还是
    新的，于是 T5 直接沿用——用户把幅度从 3% 改到 5%，成片一帧没变，任务却显示
    「完成」。这个函数就是那条"改了必须重编"的判据，返回一句人话（不一致）或 ""。
    """
    clips_dir = ctx.output_path / "frames" / "clips"
    stamp = clips_dir / ".build"
    old = stamp.read_text(encoding="utf-8").strip() if stamp.exists() else ""
    motion = str(_cfg(ctx, "talk_motion", "kenburns") or "kenburns").lower()
    has_clips = any(clips_dir.glob("*.mp4")) if clips_dir.is_dir() else False
    if motion != "kenburns":
        return "成片里是上次的推/拉片段，这次选了静止：重拼" if has_clips else ""
    if not old:
        return "有图板但没有动效指纹（旧版本产物）：重编" if frames else ""
    if old == _motion_sig(ctx, frames, size):
        return ""
    info = {}
    try:
        p = clips_dir / ".build.json"
        if p.exists():
            info = json.loads(p.read_text(encoding="utf-8")) or {}
    except Exception:
        info = {}
    return ("镜头动效与成片里那套不一致（上次 %s%% · %s → 这次 %.0f%% · %s）：重编"
            % (round((float(info.get("zoom") or 1.03) - 1) * 100),
               info.get("dir") or "?",
               (_zoom_of(ctx) - 1) * 100, _dir_mode_of(ctx)))
