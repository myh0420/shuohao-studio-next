#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P185 从 talk.py 拆出的T4 图板：HTML 探针、逐板出图、接触表

拆出原因：talk.py 到 2284 行、64 个函数，T5 一个函数就 239 行，改一处要翻半本书。
按函数级依赖图（0 个多节点强连通分量）切成 core / view / beats / probe / finalcache /
steps_text / steps_board / motion / finalize 九块，本文件是 steps_board 块。
函数体与原文件逐字一致，只是搬了位置。

依赖 `core`、`beats`。对外统一由 talk.py 门面 re-export，`from lanes.talk import xxx` 一行不用改。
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
    SCRIPTS_DIR,
    _cfg,
    _chrome_sem,
    _hud_bar_h,
    _hud_cfg,
    _json,
)
from .beats import (  # noqa: F401  P185 拆分后按依赖图引用
    _beat_note_files,
    _force,
    _fresh,
    _skip,
    _t2_dead,
)

# ── T4 图板渲染 ───────────────────────────────────────────────────────────
# P51：探针缓存。`_html_probe_ok()` 是**真的起一次 Chrome**（node + playwright +
# 一个浏览器），实测 5.7–16.9s，而它问的问题每台机器一天都不变一次："这台机器能不能
# 走 html 通道"。P50 之前它是每条 talk 任务都问一遍——比预热里省下来的那 700ms
# 贵一个数量级，却一直没人记账。这里按"同一台机器同一份脚本"缓存答案。
_PROBE_CACHE = {}          # key -> {"ok":bool,"why":str,"at":float}
_PROBE_LOCK = threading.Lock()
_PROBE_STAT = {"ms": None, "cached": False, "at": 0.0}     # 最近一次探针的账，给 T4 用
PROBE_TTL_OK = 600.0       # 通了：10 分钟内不再探（机器不会自己把 Chrome 卸了）
PROBE_TTL_BAD = 120.0      # 没通：2 分钟后重探（可能刚装好 node_modules / Chrome）


def _probe_key(js, node, chrome):
    """缓存键必须含"会让答案变的东西"：脚本本身（mtime）、node、Chrome、NODE_PATH。

    少了 NODE_PATH 就会出现"用户在别的项目里装了 playwright、重启服务后探针仍说没有"
    ——缓存命中了一个已经过时的结论，比不缓存更坏。
    """
    try:
        jm = round(js.stat().st_mtime, 3)
    except Exception:
        jm = 0
    return (str(js), jm, node or "", str(chrome or ""), os.environ.get("NODE_PATH", ""))


def _html_probe_ok(ttl=None):
    """html 通道的本机前置：node + 场景脚本 + playwright 能驱动 Chrome。

    为什么要真的起一次 Chrome 而不是"看文件在不在"：playwright 模块可能装在
    别的项目里（本机是 VoiceStudio 的 node_modules），换机器就是没有；
    Chrome 也可能只装了 Edge。探针失败就把 T4 回落 Pillow，别让整条任务在
    T4 渲到一半才失败（那一失败 T5 也没了，用户只看到"出片失败"）。

    P51：结论进进程内缓存（通 10 分钟 / 不通 2 分钟）。`ttl<=0` 关掉缓存——
    改完环境想立刻验一次，或者单测要"每次都真探"，都用这个口子。
    """
    js = SCRIPTS_DIR / "scene_render_pw.js"
    if not js.is_file():
        return False, "缺 scripts/scene_render_pw.js"
    node = shutil.which("node")
    if not node:
        return False, "找不到 node"
    try:
        import scene_render as _sr  # noqa: F401  只为复用 find_chrome
        ch = _sr.find_chrome()
    except Exception:
        ch = None
    key = _probe_key(js, node, ch)
    ttl_ok = PROBE_TTL_OK if ttl is None else float(ttl)
    if ttl is None:
        ttl_bad = PROBE_TTL_BAD
    elif ttl_ok <= 0:
        ttl_bad = 0.0                     # 关缓存：失败也不记
    else:
        ttl_bad = min(ttl_ok, PROBE_TTL_BAD)   # 失败结论永远比通的结论过期得快
    now = time.time()
    if ttl_ok > 0:
        with _PROBE_LOCK:
            hit = _PROBE_CACHE.get(key)
        if hit:
            ttl_use = ttl_ok if hit["ok"] else ttl_bad
            if ttl_use > 0 and (now - hit["at"]) < ttl_use:
                _PROBE_STAT.update({"ms": 0.0, "cached": True, "at": now})
                return hit["ok"], hit["why"]

    args = [node, str(js), "--probe"]
    if ch:
        args += ["--chrome", str(ch)]
    t0 = time.perf_counter()
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=120)
    except Exception as e:
        ok, why = False, "探针异常：%s" % (str(e)[:100])
    else:
        if r.returncode == 0:
            ok, why = True, ""
        else:
            tail = ((r.stdout or "") + (r.stderr or "")).strip().splitlines()
            ok, why = False, (tail[-1] if tail else "rc=%s" % r.returncode)[:140]
    ms = round((time.perf_counter() - t0) * 1000, 1)
    _PROBE_STAT.update({"ms": ms, "cached": False, "at": now})
    if ttl_ok > 0:
        with _PROBE_LOCK:
            _PROBE_CACHE[key] = {"ok": ok, "why": why, "at": now}
            # 机换不了，但脚本/env 会换：只留最近 8 条，别让字典无限长
            if len(_PROBE_CACHE) > 8:
                for k in sorted(_PROBE_CACHE, key=lambda k: _PROBE_CACHE[k]["at"])[:-8]:
                    _PROBE_CACHE.pop(k, None)
    return ok, why


def _write_t4(frames_dir, rec):
    """P51：T4 这一段自己的账落成 `frames/t4.json`（探针 / 子进程自付 / 墙钟）。

    为什么单独一个文件而不是塞进 frames.json：frames.json 是"渲了什么"的清单，
    它是给 T5 消费的产物；这份是"花了什么"的账，给页面和复盘看。混在一起，
    下游一改清单格式就会顺手把账弄丢。
    """
    try:
        d = Path(frames_dir)
        d.mkdir(parents=True, exist_ok=True)
        rec = dict(rec or {})
        rec.setdefault("at", time.strftime("%Y-%m-%d %H:%M:%S"))
        # P57：原子写。详情页每 2 秒读一次这个文件拼 T4 脚注，写到一半被读到就是
        # "那一行脚注凭空消失"（异常被 except 吞掉），比报错更难查。
        publish.atomic_write_json(d / "t4.json", rec)
        return rec
    except Exception:
        return {}


def _finish_t4(frames_dir, mode, probe_ms, probe_cached, wall_ms):
    """渲染跑完：把探针、子进程的 timing.json、墙钟并成一份账。"""
    child = {}
    try:
        child = json.loads((Path(frames_dir) / "timing.json").read_text(encoding="utf-8"))
    except Exception:
        child = {}
    keys = ("channel", "import_ms", "work_ms", "proc_ms", "frames",
            "per_frame_ms", "loop_ms", "launch_ms", "rendered", "copied", "reuse_on",
            "draw_ms", "thumb_ms", "shot_ms",
            # P53：单价 + 通道（指纹 32×18 页内直比 / 截图走 CDP optimizeForSpeed）
            "thumb_per_ms", "shot_per_ms", "shot_cdp", "shot_quality", "thumb_px",
            # P53：连复制上限与撞上限次数（HUD 是每帧变的，复用必须限长）
            "max_copy", "capped",
            # P54：整秒边界强制真渲的次数 + 底部进度条由谁画（False = 交给 T5 的 ffmpeg）
            "sec_forces", "hud_bar", "hud_bar_h",
            # P84：背景层几镜带插画、等图等了多久（None = 这次没插画）
            # P86：再加每镜压暗清单与自适应开关（两条通道同名字段）
            "art_n", "art", "art_scrims", "art_auto", "art_fallback_n",
            # P88：氛围层账（on / strength / seed / quant / recipe）
            "scene")
    return _write_t4(frames_dir, {
        "mode": mode,
        "probe_ms": None if probe_ms is None else round(float(probe_ms), 1),
        "probe_cached": bool(probe_cached),
        "wall_ms": round(float(wall_ms), 1),
        "child": {k: child.get(k) for k in keys} if child else {},
    })


def _art_args(ctx):
    """背景层与压暗的命令行参数：两条通道**同一份**（P86 收口）。

    以前两条通道各写一行 `--art-scrim _cfg(..., 0.55)`，后果比"重复"严重：
    `--art-scrim` 是"人显式指定的值"，给了它脚本就不再自动抬档 —— 于是 P85 做的
    自适应压暗在真跑里**一次都没生效过**（真机复看：T4 账上永远是 0.55）。
    现在的规矩：
    * 只有用户/配置真的写了 `talk_art_scrim` 才传 `--art-scrim`（传了 = 钉死，听人的）；
    * 没写就什么都不传，让脚本从 0.55 起按阶梯自己抬；
    * `talk_art_auto=0` 显式关掉自适应（等价于钉在默认档）。
    """
    args = []
    scrim = _cfg(ctx, "talk_art_scrim", None)
    if scrim not in (None, ""):
        args += ["--art-scrim", str(scrim)]
    if str(_cfg(ctx, "talk_art_auto", 1)) in ("0", "False", "false", "no", "off"):
        args += ["--no-auto-scrim", "1"]
    # P87：抬到最暗仍不够就读不清字 → 这一镜退回纯色底（默认开）。
    # 关掉的意思是"画面优先，糊也认"，用来做对照或复查老片。
    if str(_cfg(ctx, "talk_art_fallback", 1)) in ("0", "False", "false", "no", "off"):
        args += ["--no-art-fallback", "1"]
    return args


def _scene_args(ctx):
    """程序化氛围层的命令行参数（P88）：两条通道**同一份**，理由同 _art_args。

    以前"两条通道各写一份参数"已经栽过一次（`--art-scrim` 被默认值钉死，自适应
    一次没生效）。这一层更怕这个：一条通道有光斑、另一条没有，就会出现
    "同一版计划、两条通道两种底色"的片子，而账上都写 scene=true。
    """
    args = []
    if str(_cfg(ctx, "talk_scene", 1)) in ("0", "False", "false", "no", "off"):
        args += ["--no-scene", "1"]
    st = _cfg(ctx, "talk_scene_strength", None)
    if st not in (None, ""):
        args += ["--scene-strength", str(st)]
    sd = _cfg(ctx, "talk_scene_seed", None)
    if sd not in (None, ""):
        args += ["--scene-seed", str(int(float(sd)))]
    q = _cfg(ctx, "talk_scene_quant", None)
    if q not in (None, ""):
        args += ["--scene-quant", str(q)]
    return args


def _t4_boards(ctx):
    """两条渲染通道，同一份 shot_plan：

    * `auto`：先用 `scene_render_pw.js --probe` 探一次（node + playwright + Chrome
      都能起），通了走 html、不通回落 pil 并记一条 warn（默认值）；
    * `pil`：Pillow 一镜一张静帧——快、稳、依赖少；12 类板都有专属版式，T5 再给每镜
      做 3% 的缓慢推/拉（`talk_motion=kenburns`，默认），没有板内生长/数数动画；
    * `html`：HTML/Canvas 场景，整条时间轴按 fps 逐帧截图，板会呼吸/生长/数数，
      还能做镜间淡入。实测 1080×1920 约 197ms/帧、1920×1080 约 99ms/帧，
      一条 37s 片子约 110s，可量产（见 docs/Chromium场景渲染POC.md）。
    """
    name = "T4 图板渲染"
    plan_f = ctx.output_path / "shot_plan.json"
    if _t2_dead(ctx):
        _skip(ctx, name, "T2 一句都没出声，这一步没跑（省算力，别烧一条静音片）")
        return
    frames_dir = ctx.output_path / "frames"
    mode = str(_cfg(ctx, "talk_render", "auto") or "auto").lower()
    probe_ms, probe_cached = None, False
    # auto：本机能跑 Chrome 就用 html（板会动），跑不了就静默回落 pil。
    # 这样"默认配置"在任何机器上都出得来片，而不是默认 html 却在没 Chrome
    # 的机器上直接失败、或默认 pil 让所有人只看到退化版式。
    if mode == "auto":
        ok, why = _html_probe_ok(float(_cfg(ctx, "talk_probe_ttl", PROBE_TTL_OK)))
        probe_ms, probe_cached = _PROBE_STAT.get("ms"), bool(_PROBE_STAT.get("cached"))
        mode = "html" if ok else "pil"
        if not ok:
            ctx.warnings.append("T4 图板渲染: html 通道不可用（%s），已回落 Pillow 图板；"
                                "版式齐全、T5 会给每镜做缓慢推/拉，但没有板内生长/数数动画" % why)
        ctx.notify()
    if ctx.resume and not _force(ctx, "t4") and _fresh(frames_dir / "frames.json", [plan_f],
                                                       json_ok=True):
        try:
            prev = (_json(frames_dir / "frames.json") or {}).get("mode") or "pil"
        except Exception:
            prev = "pil"
        if prev == mode:
            _write_t4(frames_dir, {"mode": prev, "skipped": True})
            _skip(ctx, name, "frames.json 比 shot_plan.json 新，沿用不重渲")
            return

    if mode == "html":
        # P54：进度条归属 + 连复制上限一起判（画布里画条时不许放开不限长）
        _hb, _mc, _bh, _hud_wn = _hud_cfg(ctx)
        if _hud_wn:
            ctx.warnings.append("T4 图板渲染: " + _hud_wn)
        args = [sys.executable, str(SCRIPTS_DIR / "talk_render_html.py"),
                "--plan", str(plan_f),
                "--voice", str(ctx.output_path / "voice.json"),
                "--out", str(frames_dir),
                "--style-file", str(Path(__file__).resolve().parents[1] / "styles_talk.json"),
                "--style", str(_cfg(ctx, "talk_style", "mystery-dossier")),
                "--ar", str(_cfg(ctx, "aspect_ratio", "16:9")),
                "--fps", "30",
                "--shot", str(_cfg(ctx, "talk_shot", "jpg") or "jpg"),
                # P52：静帧复用（默认开）。关掉就是逐帧全渲——对照实验用 talk_static_reuse=0
                "--reuse-static", "0" if not _cfg(ctx, "talk_static_reuse", 1) else "1",
                "--static-diff", str(_cfg(ctx, "talk_static_diff", 0.02)),
                # P53：截图走 CDP optimizeForSpeed（--shot-cdp 0 可回退），质量只动编码不动像素
                "--shot-quality", str(_cfg(ctx, "talk_shot_quality", 94)),
                "--shot-cdp", "0" if str(_cfg(ctx, "talk_shot_cdp", 0)) in ("0", "False", "false", "") else "1",
                # P53：连续复制上限（帧）。0 = 按 0.2s×fps 自动算；-1 = 不限（复现 P52 老行为）
                # P54：默认 -1（不限）。理由：进度条已搬出画布，画布里只剩按秒跳的时间码，
                # 而整秒边界由 --hud-second 硬拦，再限长就是白烧截图（P53 的 cap6 = 每 6 帧
                # 必真渲一次，loop 14.0s；放开后 same 配置 loop 10.2s，且进度条一帧都不冻）。
                "--max-copy", str(_mc),
                # P54：底部进度条由 ffmpeg 画（0，默认）/ 画布画（1）。搬出去之后画布里只剩
                # "按秒跳"的时间码，整秒边界由 --hud-second 硬拦，内容层就能放开不限长复用。
                "--hud-bar", "1" if _hb else "0",
                # P55：条高（px）。这里给的是**算好的数**（`talk_bar_h` 钉死就用它，否则按
                # 帧高 0.0035 推）。T5 叠层读 frames.json 的 hud_bar_h 用同一个数，
                # 两条通道不会一厚一薄。
                "--hud-bar-h", str(_bh)]
        # P84：背景层。默认"有就贴"——`<run>/art/<镜号>.png` 或 `.art-cache` 里有图就贴，
        # 没有就是纯色底，所以老任务一个参数不传也还是原样。talk_art=0 可整体关掉。
        # P86：压暗参数改由 _art_args 统一给（两条通道同一份），没配就交给脚本自适应。
        args += _art_args(ctx)
        # P88：氛围层参数也走一个出口（两条通道同一份）
        args += _scene_args(ctx)
        _art_on = str(_cfg(ctx, "talk_art", 1)) not in ("0", "False", "false", "no", "off", "")
        if not _art_on:
            args += ["--no-art", "1"]
        _art_dir = str(_cfg(ctx, "talk_art_dir", "") or "")
        if _art_dir:
            args += ["--art-dir", _art_dir]
        # Chrome 实例池：html 通道一条任务独占一个 headless Chrome（逐帧截图），
        # 多个任务同时开就会各自拖着一整个浏览器抢 CPU/内存。这里用进程内信号量
        # 把并发的 Chrome 数钉在 chrome_pool（默认 2），排不上的任务在 T4 门口等，
        # 而不是把 4 个 Chrome 一起开出来互相拖慢。
        _sem = _chrome_sem(_cfg(ctx, "chrome_pool", 2))
        _t_wait = time.time()
        if _sem is not None:
            print("   [T4] 等待 Chrome 名额（池上限 %s）" % _cfg(ctx, "chrome_pool", 2), flush=True)
            _sem.acquire()
            _waited = time.time() - _t_wait
            if _waited > 1.0:
                print("   [T4] 拿到 Chrome 名额，排队 %.1fs" % _waited, flush=True)
        try:
            # 整条渲：一镜要重来就是整条重来，所以给足超时（1113 帧约 110s，留 4 倍余量）
            _t_render = time.perf_counter()
            # P60：逐帧截图是最该有心跳的一步（一条 37s 片要 100 多秒）。总帧数按
            # 音轨总时长 × 30 算，数不到就是 None；探针数 frames/html 里落了多少帧文件。
            try:
                _tot = float((_json(ctx.output_path / "voice.json") or {}).get("total_sec") or 0)
            except Exception:
                _tot = 0.0
            _n_fr = int(round(_tot * 30)) if _tot > 0 else None
            _ext_pat = "*." + (str(_cfg(ctx, "talk_shot", "jpg") or "jpg").lower())
            ctx.run(name, args, timeout=3600, beat={
                "stage": "逐帧截图", "unit": "帧", "total": _n_fr,
                "probe": _beat_note_files(frames_dir / "html", [_ext_pat],
                                          _n_fr, "逐帧截图", since=time.time()),
            })
            _wall = (time.perf_counter() - _t_render) * 1000
        finally:
            if _sem is not None:
                _sem.release()
        _finish_t4(frames_dir, mode, probe_ms, probe_cached, _wall)
        return

    args = [sys.executable, str(SCRIPTS_DIR / "talk_render.py"),
            "--plan", str(plan_f),
            "--voice", str(ctx.output_path / "voice.json"),
            "--out", str(frames_dir),
            "--style-file", str(Path(__file__).resolve().parents[1] / "styles_talk.json"),
            "--style", str(_cfg(ctx, "talk_style", "mystery-dossier")),
            "--ar", str(_cfg(ctx, "aspect_ratio", "16:9"))]
    # P84：与 html 通道同一套背景层配置（同一份 _art_args，免得切通道画面就变）
    args += _art_args(ctx)
    # P88：氛围层同一份参数（切通道不许换底色）
    args += _scene_args(ctx)
    if str(_cfg(ctx, "talk_art", 1)) in ("0", "False", "false", "no", "off", ""):
        args += ["--no-art", "1"]
    _art_dir2 = str(_cfg(ctx, "talk_art_dir", "") or "")
    if _art_dir2:
        args += ["--art-dir", _art_dir2]
    # P86 捞到的一条旧账：pil 通道从来没跟 T5 说过"进度条我没画"。
    # T5 的判据是 frames.json 的 hud_bar === false 才补画；pil 的 frames.json 里
    # 压根没有这个键 → 永远补不上，成片底部一条 4px 的条都没有，而 T6 从 P73 起
    # 就一直报"底部没有进度条"，只是没人当成 bug 看（以为是自己没开）。
    # pil 是静帧通道，画不出每帧变化的条，所以这里如实报 false：交给 T5 画。
    # pil 分支也要条高（T5 叠层要和 T4 用同一个数），但 pil 是静帧、条只能由合成画，
    # 所以这里只取条高，不走 _hud_cfg 里那些 html 专用的项（P86 修 _bh 未定义）。
    _bh = _hud_bar_h(ctx)
    _hud_want = str(_cfg(ctx, "talk_hud_bar", 0)) not in ("0", "False", "false", "")
    if _hud_want:
        ctx.warnings.append("T4 图板渲染: pil 通道用静帧，进度条交给合成层画（talk_hud_bar 只对 html 生效）")
    args += ["--hud-bar", "0", "--hud-bar-h", str(_bh)]
    _t_render = time.perf_counter()
    ctx.run(name, args, timeout=900)
    _finish_t4(frames_dir, mode, probe_ms, probe_cached, (time.perf_counter() - _t_render) * 1000)
