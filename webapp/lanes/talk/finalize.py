#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P185 从 talk.py 拆出的T5 合成 → T6 质检

拆出原因：talk.py 到 2284 行、64 个函数，T5 一个函数就 239 行，改一处要翻半本书。
按函数级依赖图（0 个多节点强连通分量）切成 core / view / beats / probe / finalcache /
steps_text / steps_board / motion / finalize 九块，本文件是 finalize 块。
函数体与原文件逐字一致，只是搬了位置。

依赖 `core`、`beats`、`finalcache`、`motion`。对外统一由 talk.py 门面 re-export，`from lanes.talk import xxx` 一行不用改。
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
    _json,
)
from .beats import (  # noqa: F401  P185 拆分后按依赖图引用
    _attach,
    _begin,
    _end,
    _force,
    _fresh,
    _skip,
    _t2_dead,
)
from . import finalcache as _finalcache  # P185：走模块引用，测试打桩才能打到真身
from .motion import (  # noqa: F401  P185 拆分后按依赖图引用
    _loudnorm_af,
    _motion_stale,
    _pil_motion,
)
from app_state import safe_unlink  # noqa: F401  P187 运行期安全删除

def _t5_assemble(ctx):
    name = "T5 合成"
    if _t2_dead(ctx):
        _skip(ctx, name, "T2 一句都没出声，这一步没跑（省算力，别烧一条静音片）")
        return
    final_dir = ctx.output_path / "final"
    out_mp4 = final_dir / "E01.mp4"
    frames_f = ctx.output_path / "frames" / "frames.json"
    voice_f = ctx.output_path / "voice.json"
    # 跳过判断要连"成片能不能用"一起验：只看 mtime 会把上次停在 T5 的半截 mp4
    # 当成品（画面只到几秒、后面全黑，而任务显示完成）。总时长先从 voice.json 取，
    # 取不到就当量不了（_final_ok 返回 None），退回旧行为。
    _tot0 = 0.0
    if voice_f.exists():
        try:
            _tot0 = float((_json(voice_f) or {}).get("total_sec") or 0)
        except Exception:
            _tot0 = 0.0
    if ctx.resume and not _force(ctx, "t5") and _fresh(out_mp4, [frames_f, voice_f]):
        _ok, _note = _finalcache._final_ok(out_mp4, _tot0)
        # 配方变了（幅度/方向/动不动）也要重编：成片"比上游新"不代表它用的是这套镜头。
        _stale = ""
        try:
            _meta0 = _json(frames_f)
            if (_meta0 or {}).get("mode") != "html":
                _fr0 = [f for f in (_meta0.get("frames") or []) if Path(f["file"]).exists()]
                _ar0 = str(_cfg(ctx, "aspect_ratio", "16:9"))
                _sz0 = (1080, 1920) if _ar0 == "9:16" else (1920, 1080)
                _stale = _motion_stale(ctx, _fr0, _sz0)
        except Exception:
            _stale = ""
        if _ok is not False and not _stale:
            _skip(ctx, name, "final/E01.mp4 比 frames/voice 新，沿用不重烧")
            return
        if _ok is False:
            ctx.warnings.append("T5 合成: 已有成片不完整（%s），按半成品重烧" % _note)
        elif _stale:
            ctx.warnings.append("T5 合成: %s（旧片段会按指纹作废）" % _stale)
        ctx.notify()

    if not frames_f.exists():
        ctx.steps.append({"name": name, "status": "fail",
                          "finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                          "stderr": "frames.json 缺失（T4 未完成）"})
        ctx.notify()
        ctx.errors.append("T5 合成: 缺 frames.json")
        return
    meta = _json(frames_f)
    is_html = (meta.get("mode") == "html")
    if is_html:
        # html 通道产的是整条时间轴的 JPEG 序列（frames/html/%05d.jpg），
        # 不是"一镜一张 + duration 清单"，所以不走 concat demuxer。
        _ext = meta.get("ext") or "jpg"
        _cnt = int(meta.get("count") or 0)
        seq_dir = ctx.output_path / "frames" / "html"
        if _cnt <= 0 or not (seq_dir / ("00000." + _ext)).exists():
            ctx.steps.append({"name": name, "status": "fail",
                              "finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                              "stderr": "帧序列缺失或不完整（T4 html 通道未跑完）"})
            ctx.notify()
            ctx.errors.append("T5 合成: 帧序列缺失")
            return
        frames = []
    else:
        frames = [f for f in (meta.get("frames") or []) if Path(f["file"]).exists()]
        if not frames:
            ctx.steps.append({"name": name, "status": "fail",
                              "finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                              "stderr": "没有任何图板文件"})
            ctx.notify()
            ctx.errors.append("T5 合成: 无图板")
            return
    voice = _json(voice_f) if voice_f.exists() else {}
    total = float(voice.get("total_sec") or meta.get("dur")
                  or sum(float(f["dur"]) for f in frames))

    # concat 清单：每帧带 duration，末帧重复一次（concat 解复用的既有约定）
    list_f = ctx.output_path / "frames" / "concat.txt"
    _ar = str(_cfg(ctx, "aspect_ratio", "16:9"))
    _w, _h = (1080, 1920) if _ar == "9:16" else (1920, 1080)
    # pil 的镜头内动效：静帧 → 缓慢推/拉小片，再按顺序拼。html 自己逐帧渲染，不掺和。
    motion = str(_cfg(ctx, "talk_motion", "kenburns") or "kenburns").lower()
    clips = []
    if not is_html and motion == "kenburns":
        clips = _pil_motion(ctx, frames, (_w, _h))
    if clips:
        lines = []
        for p in clips:
            lines.append("file '%s'" % str(p.resolve()).replace("\\", "/"))
        publish.atomic_write_text(list_f, "\n".join(lines) + "\n")   # P57：concat 清单不许半截
    elif not is_html:
        lines = []
        for f in frames:
            p = str(Path(f["file"]).resolve()).replace("\\", "/")
            lines.append("file '%s'" % p)
            lines.append("duration %.3f" % float(f["dur"]))
        lines.append("file '%s'" % str(Path(frames[-1]["file"]).resolve()).replace("\\", "/"))
        publish.atomic_write_text(list_f, "\n".join(lines) + "\n")   # P57：concat 清单不许半截

    # 有真音轨就用真音轨（T2 拼好的整条 voice/full.m4a）；没有才造静音占位
    _full = voice.get("full")
    if _full and Path(_full).exists():
        audio_in = ["-i", str(_full)]
        audio_note = "真音轨 %s" % Path(_full).name
        # 与 drama 的 ⑫ 口径一致：-14 LUFS / TP -1.5（YouTube 标准）。
        # 单遍 loudnorm 是动态式，实测只能落到 -15.1；改两遍：先量 measured_*，再线性补偿。
        audio_af = ["-af", _loudnorm_af(ctx, Path(_full))]
    else:
        audio_in = ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo"]
        audio_af = []
        audio_note = "静音占位（未生成音轨）"
        if voice.get("engine") == "edge-tts":
            ctx.warnings.append("T5 合成: 有真语音但缺整条音轨，本次成片为静音")

    # ── 字幕：优先用 T3.5 的对齐断行，没有就回落到"句级 + 按字数断" ──────────
    final_dir.mkdir(parents=True, exist_ok=True)
    ass_rel, sub_note = None, "无字幕"
    _sents = voice.get("sentences") or []
    if _sents:
        try:
            import finalize as _fin
            _ar = str(_cfg(ctx, "aspect_ratio", "16:9"))
            # PlayRes 直接给成片分辨率，字号/边距按像素给：libass 的 PlayRes→帧缩放
            # 实测不是干净的等比（720×1280 画布投到 1080×1920 时字号偏小、贴底过近），
            # 干脆让 PlayRes == 帧尺寸，比例因子恒为 1，横竖屏各自调一套数字。
            if _ar == "9:16":
                _fs, _mv, _mc = 54, 200, 12     # 竖屏：字号 54px、离底 200px、每行 12 字
            else:
                _fs, _mv, _mc = 44, 58, 20      # 横屏：字号 44px、离底 58px、每行 20 字
            cues, sub_src = None, "句级"
            # P59：对齐表能用就用它的断行——每一行都断在真人换气的地方，
            # 而不是"第 20 个字"。用不用由 align_script 自己判（覆盖率不够会给空表）。
            if str(_cfg(ctx, "talk_sub_align", 1)).strip().lower() not in ("0", "false", "off", "no"):
                try:
                    import align_script as _al
                    _adoc = _json(ctx.output_path / "align.json") if (
                        ctx.output_path / "align.json").is_file() else None
                    _acues = _al.lines_as_cues(_adoc) if _adoc else []
                    if _acues:
                        cues, sub_src = _acues, "对齐"
                except Exception as e:
                    ctx.warnings.append("T5 合成: 对齐断行不可用（%s），回落句级字幕" % str(e)[:120])
            if not cues:
                cues = [{"text": s.get("text", ""),
                         "start": float(s.get("start") or 0.0),
                         "end": float(s.get("end") or 0.0)} for s in _sents]
            ass_text = _fin.build_ass(cues, total, _w, _h,
                                      fontsize=_fs, margin_v=_mv, max_chars=_mc)
            if ass_text:
                publish.atomic_write_text(final_dir / "E01.ass", ass_text)     # P57：ass 原子落盘
                ass_rel = "final/E01.ass"      # 相对路径：避开 Windows 盘符在 filter 里的转义坑
                sub_note = "字幕 %d 条（%s）" % (len(cues), sub_src)
        except Exception as e:
            ctx.warnings.append("T5 合成: 字幕生成失败（%s），本次不带字幕" % e)

    final_dir.mkdir(parents=True, exist_ok=True)
    # 顺序要紧：先把画面铺成恒定 30fps，再交给 libass 叠字幕。
    # 若 ass 在 fps 之前，concat+静帧的每一镜只有一个 PTS（镜首），完全落在该镜内部的
    # 字幕时间窗永远等不到一次 ass 求值，于是"整句字幕不出现"（P2 实测踩坑）。
    # html 通道本身已经是 30fps 序列，fps 滤镜退化成直通，保留是为了两条通道共用一套口径。
    _vf = "fps=30," + ("ass=%s," % ass_rel if ass_rel else "") + "format=yuv420p"
    # P54：底部进度条如果没画在画布里，就在这一步补上。
    # 判断依据是 T4 落的 frames.json（hud_bar=false 才补），不是配置——配置可以中途改，
    # 帧序列已经是既成事实，按帧走才不会给"画布里本来就有的片子"再叠一条。
    _hud_note, _fc = "", None
    if meta.get("hud_bar") is False:
        try:
            import hud_overlay as _hud
            # 顺序固定：fps → 字幕 → 底线 drawbox → 滑入式进度条 → format，全部在
            # 一个 filter_complex 里走完（进度条要 overlay 两个输入，-vf 挂不下）。
            _base = "fps=30," + ("ass=%s," % ass_rel if ass_rel else "")
            # 帧宽以 frames.json 为准（配置里的 aspect 可能和实际渲出来的帧不一致）
            _sz = meta.get("size") or [_w, _h]
            # P55：条高以 frames.json 为准（画布画也用同一个数），老片没这个键就按帧高推
            _bh = int(meta.get("hud_bar_h") or 0) or _hud.bar_height(int(_sz[1]))
            _fc = _hud.bar_graph(int(_sz[0]), int(_sz[1]), total,
                                 _hud.style_of(meta.get("style")),
                                 base=_base.rstrip(","), bar_h=_bh)
            _hud_note = "进度条由合成画"
        except Exception as e:
            # 叠不上就退化成"画布里也没画、成片也没有"：片子还能看，只是少一条进度线，
            # 所以只记 warning，不让 T5 失败。
            ctx.warnings.append("T5 合成: 进度条叠不上（%s），本片底部没有进度线" % e)
    if is_html:
        # 相对路径 + cwd：和 ass= 同一个理由（盘符在 filter/输入里都要转义）
        _src = "frames/html/%05d." + _ext
        _v_in = ["-framerate", "30", "-i", _src]
    else:
        _v_in = ["-f", "concat", "-safe", "0", "-i", str(list_f)]
    _out_args = []
    if _fc:
        # 有叠层就走 filter_complex：视频取 [vout]，音频仍走 1 号输入（-af 照旧生效）
        _out_args = ["-filter_complex", _fc, "-map", "[vout]", "-map", "1:a"]
    else:
        _out_args = ["-vf", _vf]
    args = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"] + _v_in + audio_in + audio_af + [
            "-t", "%.3f" % total] + _out_args + [
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-c:a", "aac", "-b:a", "160k", "-ar", "44100",
            "-movflags", "+faststart", str(out_mp4)]
    # cwd 切到产出目录：ass= 才能用相对路径（含盘符的绝对路径要在 filter 里双重转义）
    _n0 = len(ctx.steps)
    # P60：这一步只有一个 ffmpeg 进程，没有可以数的东西 —— 只报"编码中 + 已跑多久"，
    # 不编百分比（编了也没有人能从页面上分辨真假）。
    ctx.run(name, args, timeout=1800, cwd=str(ctx.output_path), beat={
        "stage": "编码 %dx%d %s" % (_w, _h, "· 帧序列合成" if is_html else "· 图板拼接"),
        "note": "%s / %s" % (audio_note, sub_note),
    })
    _st5 = ctx.steps[_n0] if len(ctx.steps) > _n0 else None

    # ── 组装完必须验画面，不信 exit code ──────────────────────────────────
    # ffmpeg 遇到打不开的 concat 输入只打一行 "moov atom not found" 就跳过该片、
    # 仍然 exit 0（2026-12-21 实测）。所以这里按"画面到没到 total"来判，
    # 不让 T5 报 ok、也不让半成品留在 final/E01.mp4 冒充成片。
    _ok, _note = _finalcache._final_ok(out_mp4, total)
    if _ok is False:
        try:
            if out_mp4.exists():
                safe_unlink(out_mp4)      # 半成品删掉：留在 final/ 会被当成成品拿走
        except Exception:
            pass
        if _st5 is not None and _st5.get("status") in ("ok", "warn"):
            # ffmpeg 自己报了成功（exit 0），是画面不够长才暴露的：把这一步改判失败
            _st5["status"] = "fail"
            _st5["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            _st5["stderr"] = "成片不完整：%s（已删除半成品）" % _note
            ctx.errors.append("T5 合成: 成片不完整（%s）" % _note)
        elif _st5 is not None:
            # 本来就是失败/超时：保留原来的报错，只补一句画面结论
            _st5["stderr"] = ((_st5.get("stderr") or "")
                              + "；成片不完整（%s）" % _note)[:2000]
        ctx.notify()
        return

    if out_mp4.exists() and _st5 is not None and _st5.get("status") == "ok":
        _st5["stdout"] = "final/E01.mp4 (%.1f MB, %.1fs / %s, %s, %s%s)" % (
            out_mp4.stat().st_size / 1048576.0, total, _note, audio_note, sub_note,
            ("，" + _hud_note) if _hud_note else "")
        ctx.notify()


# ── 字幕是否真的烧进画面（看像素，不信 ASS 文件）──────────────────────────
def _sub_coverage(mp4, cues, band=(0.80, 1.00), step_fps=4.0, ymax_thr=160):
    """兼容旧调用：实现在 scripts/check_talk.py，P4 之后质检逻辑全部收口到那里。

    P2 踩过的坑：`ass` 排在 `fps` 之前时，整句字幕一次都不渲染，而 T5 仍报"字幕 N 条"，
    ASS 文件也好好躺着。所以自检必须看像素，不能看文件在不在。
    返回 (bad_idx_list, 采样帧数)。
    """
    r = check_talk.probe_sub_coverage(mp4, cues, band=band, step_fps=step_fps,
                                      ymax_thr=ymax_thr)
    return r.get("missing") or [], r.get("samples") or 0


# ── T6 自检 ───────────────────────────────────────────────────────────────
def _t6_check(ctx):
    """T6 = 跑一遍 check_talk：字幕覆盖率 / 音画偏差 / 静音占比 三项硬指标 + 辅助项。

    质检逻辑不写在这里：`scripts/check_talk.py` 既能被 T6 调，也能单独对任意 run 目录复检
    （`python scripts/check_talk.py <run_dir>`），避免"只有跑整条管线才能验"的死角。
    """
    name = "T6 自检"
    # 闸门必须在 _begin 之前：先 _begin 再 _skip 会留下一条"running"，
    # pipeline 收尾时把它补成 warn「任务已结束但该步骤未回传结果」，同一步出现两行。
    if _t2_dead(ctx):
        _skip(ctx, name, "T2 一句都没出声，这一步没跑（省算力，别烧一条静音片）")
        return
    st = _begin(ctx, name)
    # P60：自检要真解码采样（一条 12s 片约 6–10s），只报"在检 + 已等多久"。
    # P61：keepalive 同上——没有探针的步骤也要每秒在台账里留一行。
    _attach(ctx, st, stage="解码采样：字幕 / 音画 / 静音",
               note="一次复检调用，没有更细的进度", keepalive=True)
    try:
        rep = check_talk.run_checks(ctx.output_path, pixel=True, quiet=True)
        metrics = rep.get("metrics") or {}
        info = {
            "sentences": (metrics.get("pace") or {}).get("sentences")
            or len((_json(ctx.output_path / "voice.json") or {}).get("sentences") or []),
            "shots": (metrics.get("shots") or {}).get("count") or 0,
            "total_sec": (metrics.get("av") or {}).get("voice_sec") or 0,
            "engine": (metrics.get("pace") or {}).get("engine"),
            "mp4_bytes": (ctx.output_path / "final" / "E01.mp4").stat().st_size
            if (ctx.output_path / "final" / "E01.mp4").exists() else 0,
            "subtitles": (ctx.output_path / "final" / "E01.ass").exists(),
            # 三项核心指标原样落盘，前端直接读，不必再跑一遍 ffmpeg
            "coverage_pct": (metrics.get("coverage") or {}).get("pct"),
            "av_drift_sec": (metrics.get("av") or {}).get("drift_sec"),
            "silence_pct": round((metrics.get("silence") or {}).get("ratio") * 100, 1)
            if (metrics.get("silence") or {}).get("ratio") is not None else None,
            "silence_max_run": (metrics.get("silence") or {}).get("max_run"),
            "lufs": (metrics.get("loudness") or {}).get("lufs"),
            "tp": (metrics.get("loudness") or {}).get("tp"),
            "cps": (metrics.get("pace") or {}).get("cps"),
            # P55：底部进度条「真的在动」——画面类硬指标，和上面三项并列落盘
            "hud_verdict": (metrics.get("hud") or {}).get("verdict"),
            "hud_max_jump_px": (metrics.get("hud") or {}).get("max_jump_px"),
            "hud_jump_steps": (metrics.get("hud") or {}).get("max_jump_steps"),
            "hud_frozen_pct": (metrics.get("hud") or {}).get("frozen_pct"),
            "hud_bar_px": (metrics.get("hud") or {}).get("width_last"),
            # P87：条"长度"两个数（末帧填充率 / 推进速率）。列表行不显示，
            # 详情页和复查要用——它们回答的是"条画到哪了"，不是"条卡不卡"。
            "hud_fill_pct": (metrics.get("hud") or {}).get("fill_pct"),
            "hud_rate_ratio": (metrics.get("hud") or {}).get("rate_ratio"),
            # P87：插画降级镜数（压到最暗仍不够，已退回纯色底）
            "art_fallback_n": (metrics.get("art") or {}).get("fallback_n"),
            # 兼容 P2 的旧键：老报告/老前端还在读它
            "sub_coverage": {
                "samples": (metrics.get("coverage") or {}).get("samples"),
                "missing_cues": (metrics.get("coverage") or {}).get("missing") or [],
            },
        }
        problems = list(rep.get("problems") or [])
        for w in rep.get("warnings") or []:
            ctx.warnings.append("T6 质检: " + w)
    except Exception as e:
        problems.append("自检异常：%s" % e)
        metrics = {}

    # P159：成片体检（黑帧 / 静音段 / 音画时长差 / 低频长音）。T6 原来量的是三率
    # 一响度，所以「画面黑了半秒」「末尾 4 秒没人声」这两件事从来没人报——
    # 它们不影响覆盖率，也不影响响度，但人一放就看见了。
    # 与 codev 共用 lanes/mediacheck.py：同一套阈值，两条支路的结论才能横着比。
    try:
        _mp4 = ctx.output_path / "final" / "E01.mp4"
        if _mp4.is_file():
            import mediacheck as _mc
            _md = _mc.probe(_mp4, with_hum=True)
            # P160：单镜过短也算体检项——镜短到 1.5 秒，字幕一闪就没，人读不完。
            # 取的是 shot_plan 里那一版（这一趟真正渲的那份），不是稿子里的句子。
            try:
                _plan = _json(ctx.output_path / "shot_plan.json") or {}
                _md["shots"] = _mc.probe_shots(_plan.get("shots"), profile="talk")
            except Exception:
                pass
            _mcfg = _mc.load_cfg(profile="talk")
            _mv = _mc.judge(_md, want_voice=True, cfg=_mcfg, profile="talk")
            info["media"] = _md
            # 体检单开一份账（final_checks.json）：它认的是"这条成片此刻什么状态"，
            # 可以被单独重检刷新，而 talk_report 记的是"这一趟跑成什么样"。
            _mc.write_record(ctx.output_path, _md, _mv, _mcfg, profile="talk")
            for _x in _mv["problems"]:
                if _x not in problems:
                    problems.append(_x)
            for _x in _mv["warnings"]:
                ctx.warnings.append("T6 体检: " + _x)
    except Exception as e:          # noqa: BLE001 - 体检是收尾项，不该改写 T6 的结论
        ctx.warnings.append("T6 体检没跑成：%s" % str(e)[:120])

    report = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "info": info,
              "metrics": metrics, "problems": problems, "ok": not problems}
    try:
        # P57：原子写（详情页/复检脚本都会读它，半截 JSON 会让"质检结论"凭空消失）
        publish.atomic_write_json(ctx.output_path / "talk_report.json", report)
    except Exception:
        pass

    if problems:
        _end(ctx, st, "warn", stdout=json.dumps(info, ensure_ascii=False),
             stderr="；".join(problems))
    else:
        _end(ctx, st, "ok", stdout=json.dumps(info, ensure_ascii=False))
