#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P185 从 talk.py 拆出的T1 旁白 → T2 配音 → T3 排期 → T35 稿声对齐

拆出原因：talk.py 到 2284 行、64 个函数，T5 一个函数就 239 行，改一处要翻半本书。
按函数级依赖图（0 个多节点强连通分量）切成 core / view / beats / probe / finalcache /
steps_text / steps_board / motion / finalize 九块，本文件是 steps_text 块。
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
    _json,
)
from .beats import (  # noqa: F401  P185 拆分后按依赖图引用
    _attach,
    _beat_note_files,
    _begin,
    _end,
    _force,
    _fresh,
    _skip,
    _t2_dead,
)

# ── T1 口播稿 ─────────────────────────────────────────────────────────────
def _t1_narration(ctx):
    name = "T1 口播稿"
    out = ctx.output_path / "narration.json"
    if ctx.resume and not _force(ctx, "t1") and _fresh(out, [ctx.output_path / "input.txt"],
                                                       json_ok=True):
        _skip(ctx, name, "narration.json 比 input.txt 新，沿用不重写")
        return

    st = _begin(ctx, name)
    text = ctx.text or ""
    if not text.strip() and (ctx.output_path / "input.txt").exists():
        text = (ctx.output_path / "input.txt").read_text(encoding="utf-8")
    sents = talk_core.split_sentences(text)
    if not sents:
        _end(ctx, st, "fail", stderr="口播稿为空：input.txt 没有可用句子")
        ctx.errors.append("T1 口播稿: 口播稿为空")
        return

    # 提案（P31）：这次确认过的预估落成 proposal.json，详情页才有东西可对。
    # 写失败/稿不一致都只记 warning，绝不因此不跑——提案是台账，不是闸门。
    try:
        from lanes import proposal as _pz
        _pz.record(ctx)
    except Exception as _pe:
        ctx.warnings.append("T1 口播稿: 提案没落盘（%s），任务照跑" % _pe)

    rows = []
    for i, s in enumerate(sents, start=1):
        rows.append({"i": i, "text": s,
                     "chars": talk_core._plain_len(s),
                     "type": talk_core.classify_prop(s, i - 1)})
    doc = {"version": talk_core.VERSION,
           "title": _guess_title(rows),
           "sentences": rows,
           "chars": sum(r["chars"] for r in rows)}
    # P57：原子写（这是 T1 的产物，续跑按它判"已完成"；半截 JSON 会让后续全部读空）
    publish.atomic_write_json(out, doc)
    _end(ctx, st, "ok", stdout="%d 句 / %d 字" % (len(rows), doc["chars"]))


def _guess_title(rows):
    if not rows:
        return ""
    t = rows[0]["text"]
    return t[:24] + ("…" if len(t) > 24 else "")


# ── T2 语音轨 ─────────────────────────────────────────────────────────────
def baseline_file(ctx):
    """节奏画像从哪来：模板（tpl:<id>）> cfg.talk_baseline 路径 > 本 run 目录。

    返回 Path 或 None。路径写成相对路径时按项目根解析（和 reverse 的 reverse_src 一致）。
    """
    raw = str(_cfg(ctx, "talk_baseline", "") or "").strip().strip('"')
    if raw:
        try:
            from lanes import baselines as _bl
            tpl = _bl.resolve(raw)
        except Exception:
            tpl = None
        if tpl:
            return tpl
        p = Path(raw).expanduser()
        if not p.is_absolute():
            p = SCRIPTS_DIR.parent / p
        if p.is_file():
            return p
        # 指到拆片任务的产出目录时，自动补文件名
        if p.is_dir() and (p / "pace_baseline.json").is_file():
            return p / "pace_baseline.json"
    p = ctx.output_path / "pace_baseline.json"
    return p if p.is_file() else None


def _voice_reusable(out, engine):
    """上次的 voice.json 还值不值得沿用（P28）。

    两个"看着新、其实是废的"状态要挡住，否则续跑会把静音片当成品继续往下做：
      * 上次整条轨一句都没出声（全部等长静音）—— 成片没声音；
      * 这次要 edge-tts，上次却是 stub 降级出来的估算轨。
    用户自己就选了 stub 的情况不算（那是他要的"先看节奏"）。
    """
    try:
        v = _json(out)
    except Exception:
        return True                    # 读不出来就当能沿用，交给 _fresh/mtime 判
    if str(engine) != "edge-tts":
        return True
    sents = v.get("sentences") or []
    n = len(sents)
    silent = int(v.get("silent_count") or 0)
    if n and silent >= n:
        return False
    if str(v.get("engine") or "") != "edge-tts":
        return False
    return True


def _t2_voice(ctx):
    name = "T2 语音轨"
    out = ctx.output_path / "voice.json"
    engine = str(_cfg(ctx, "talk_engine", "stub"))
    if ctx.resume and not _force(ctx, "t2") and _fresh(out, [ctx.output_path / "narration.json"]):
        if _voice_reusable(out, engine):
            _skip(ctx, name, "voice.json 比 narration.json 新，沿用不重合成")
            return
        # 不沿用要说出来：否则用户只会看到"这次怎么又跑了 T2"
        ctx.warnings.append("T2 语音轨: 上次那份 voice.json 是静音轨（engine=stub 或整条全静音），"
                            "这次不沿用，重合成")
    rate = str(_cfg(ctx, "talk_rate", "+18%") or "+18%")
    base_f = baseline_file(ctx)
    params = talk_core.pace_from_baseline(_json(base_f), default_cps=5.6) if base_f else {}
    # 语速：表单选「跟随基线」时用 reverse 量到的 rate；基线没有字幕就退回 +18%
    if rate.lower() in ("auto", "baseline", "follow"):
        rate = params.get("rate") or "+18%"
        ctx.notify()
    args = [sys.executable, str(SCRIPTS_DIR / "voice_track.py"),
            "--narration", str(ctx.output_path / "narration.json"),
            "--out", str(out),
            "--audio-dir", str(ctx.output_path / "voice"),
            "--engine", engine,
            "--voice", str(_cfg(ctx, "talk_voice", "zh-CN-YunxiNeural")),
            "--rate", rate,
            "--cps", str(_cfg(ctx, "talk_cps", 5.6)),
            "--gap", str(_cfg(ctx, "talk_gap", 0.18))]
    # P60：这一步按句合成，盘上每落一个 s0001.mp3 就是一句。句数从稿子里数，
    # 数不到就不给分母（宁可不报百分比，也不拿"猜的 186"当分母）。
    try:
        _n_sent = len((_json(ctx.output_path / "narration.json") or {}).get("sentences") or [])
    except Exception:
        _n_sent = 0
    r = ctx.run(name, args, timeout=1800, beat={
        "stage": "逐句合成", "unit": "句", "total": (_n_sent or None),
        "probe": _beat_note_files(ctx.output_path / "voice", ["s*.mp3"],
                                  _n_sent or None, "逐句合成",
                                  since=time.time()),
    })
    if r is None:
        return
    # 实测 cps 入库（P31）：下次提案就有"真跑量到的"字/秒可用，不必再拍 5.6。
    # 只记真 TTS（stub 的时长是算出来的，记进去等于自己给自己背书）。
    try:
        from lanes import proposal as _pz
        _pz.record_cps(ctx.output_path, engine)
    except Exception:
        pass
    # 把引擎降级这件事显式告诉用户，别让"没声音"变成黑盒
    try:
        v = _json(out)
        if engine == "edge-tts" and v.get("engine") != "edge-tts":
            ctx.warnings.append("T2 语音轨: edge-tts 不可用，已降级为 %s（无真人声，仅时间轴）"
                                % v.get("engine"))
        # 语速用没用到基线，写在步骤行上（否则"改了基线没变化"无从判断）
        src = "基线" if (params and rate == params.get("rate")) else "表单"
        ctx.steps[-1]["stdout"] = "%s · %s" % (rate, src)
        # 有句子没合成出来（已用等长静音占位）：这一步不能报 ok。
        # 旧行为是静音也照报 ok，成片里某句没声音却看不出来（run-1797771630）。
        silent = int(v.get("silent_count") or 0)
        total = len(v.get("sentences") or [])
        if silent > 0:
            ids = [r.get("i") for r in (v.get("sentences") or []) if r.get("silent")]
            all_silent = bool(total) and silent >= total
            if engine == "edge-tts" and all_silent:
                # 整条轨一句都没出声：这不是"提醒"，是这条片子废了（P28）。
                # 以前只报 warn，任务照样 done，成片没声音却算成功交付。
                ctx.steps[-1]["status"] = "fail"
                ctx.steps[-1]["stderr"] = ("%d 句一句都没出声（第 %s 句），整条音轨是等长静音占位；"
                                           "成片不会有声音 —— 换音色或修好 edge-tts 后重跑"
                                           % (silent, ",".join(str(x) for x in ids[:8])))
                ctx.errors.append("T2 语音轨: %s（engine=%s，实际=%s）"
                                  % (ctx.steps[-1]["stderr"], engine, v.get("engine")))
            else:
                ctx.steps[-1]["status"] = "warn"
                ctx.steps[-1]["stderr"] = ("%d 句未合成出声（第 %s 句），已补等长静音占位；"
                                           "字幕仍在，建议重跑或换音色"
                                           % (silent, ",".join(str(x) for x in ids[:8])))
            ctx.warnings.append("T2 语音轨: %s" % ctx.steps[-1]["stderr"])
        ctx.notify()
    except Exception:
        pass


# ── T3 图形编排 ───────────────────────────────────────────────────────────
def _t3_plan(ctx):
    name = "T3 图形编排"
    if _t2_dead(ctx):
        _skip(ctx, name, "T2 一句都没出声，这一步没跑（省算力，别烧一条静音片）")
        return
    out = ctx.output_path / "shot_plan.json"
    voice_f = ctx.output_path / "voice.json"
    if ctx.resume and not _force(ctx, "t3") and _fresh(out, [voice_f], json_ok=True):
        _skip(ctx, name, "shot_plan.json 比 voice.json 新，沿用不重排")
        return

    st = _begin(ctx, name)
    if not voice_f.exists():
        _end(ctx, st, "fail", stderr="voice.json 缺失，无法编排（T2 未完成）")
        ctx.errors.append("T3 图形编排: 缺 voice.json")
        return
    voice = _json(voice_f)

    # 节奏画像（有就用，没有走默认）：cfg.talk_baseline 优先，其次本 run 目录
    params = {"cps": 5.6, "min_shot": float(_cfg(ctx, "talk_min_shot", 4.5)),
              "max_shot": float(_cfg(ctx, "talk_max_shot", 12.0))}
    base_f = baseline_file(ctx)
    pace_src = "默认"
    if base_f:
        try:
            params.update(talk_core.pace_from_baseline(
                _json(base_f), default_cps=voice.get("cps") or 5.6,
                default_min=params["min_shot"], default_max=params["max_shot"]))
            pace_src = "基线(%s)" % params.get("pace_source", "?")
        except Exception as e:
            ctx.warnings.append("T3 图形编排: pace_baseline 读取失败（%s），用默认节奏" % e)

    plan = talk_core.plan_shots(
        voice,
        style=str(_cfg(ctx, "talk_style", "mystery-dossier")),
        ar=str(_cfg(ctx, "aspect_ratio", "16:9")),
        min_shot=params["min_shot"], max_shot=params["max_shot"])
    problems = talk_core.validate_plan(plan, voice)
    # P57：原子写（T3 产物 + T4/T5 的输入，半截 JSON 会让下游全部读空）
    publish.atomic_write_json(out, plan)

    msg = "%d 句 → %d 镜（%.1fs）%s%.1f–%.1fs"
    msg = msg % (len(voice.get("sentences") or []), len(plan["shots"]),
                 plan.get("total_sec") or 0, ("· " + pace_src + " ") if base_f else "· 默认 ",
                 params["min_shot"], params["max_shot"])
    if problems:
        _end(ctx, st, "warn", stdout=msg, stderr="；".join(problems))
    else:
        _end(ctx, st, "ok", stdout=msg)


# ── T3.5 稿声对齐 ─────────────────────────────────────────────────────────
def _t35_align(ctx):
    """P59：把"稿子里的第几个字"钉到"成片第几秒"（`align.json`）。

    为什么单独一步而不是塞进 T3：它要真跑一遍 ASR（本机 small 模型，10 秒音频约
    12–16 秒墙钟），是整个口播链里第二贵的一步；单独成步，页面能看见它在花时间，
    也能单独 force 重跑（`talk_force_step=t35`），不必连累编排和渲图。

    失败一律不阻断：引擎没装、模型下不下来、识别覆盖率太低，都只写一条 warn 和一句
    warning，T5 会自动回落到"句级字幕 + 按字数断行"的老路子。
    """
    name = "T3.5 稿声对齐"
    if _t2_dead(ctx):
        _skip(ctx, name, "T2 一句都没出声，没有可对齐的声音")
        return
    if str(_cfg(ctx, "talk_align", 1)).strip().lower() in ("0", "false", "off", "no"):
        _skip(ctx, name, "talk_align=0，这一步不跑（字幕按句级 + 字数断行）")
        return
    out = ctx.output_path / "align.json"
    narr_f = ctx.output_path / "narration.json"
    voice_f = ctx.output_path / "voice.json"
    if ctx.resume and not _force(ctx, "t35") and _fresh(out, [narr_f, voice_f], json_ok=True):
        _skip(ctx, name, "align.json 比稿子和语音轨都新，沿用不重算")
        return

    st = _begin(ctx, name)
    # P60：整条 ASR 是一次不可分解的调用（10–19s，首次还要载模型），盘上没有任何
    # 中间产物可以数，所以只报"在识别 + 已等多久"，不编百分比。
    # P61：keepalive —— 这 16 秒里没有任何探针，不保活台账就只有"开始/结束"两行，
    # 事后复盘时"慢在载模型还是慢在识别"的问题依然没法回答。
    _attach(ctx, st, stage="载入模型 / 整条识别",
               note="一次 ASR 调用，没有更细的进度", keepalive=True)
    if not (narr_f.exists() and voice_f.exists()):
        _end(ctx, st, "warn", stderr="缺 narration.json / voice.json，对齐做不了")
        return
    audio = None
    try:
        v = _json(voice_f)
        audio = v.get("full") or ""
    except Exception:
        audio = ""
    if not audio or not Path(audio).is_file():
        _end(ctx, st, "warn", stderr="没有整条音轨（voice/full.m4a），对不了")
        return

    _ar = str(_cfg(ctx, "aspect_ratio", "16:9"))
    max_chars = 12 if _ar == "9:16" else 20
    model = str(_cfg(ctx, "talk_align_model", "small") or "small")
    t0 = time.perf_counter()
    try:
        import align_script as _al
        doc = _al.run_align(narr_f, voice_f, audio, model_name=model,
                            max_chars=max_chars, min_gap=float(_cfg(ctx, "talk_align_gap", 0.15)))
    except Exception as e:                 # run_align 号称不抛，真抛了也不能带崩任务
        _end(ctx, st, "warn", stderr="对齐异常：%s" % str(e)[:160])
        return
    sec = round(time.perf_counter() - t0, 1)
    publish.atomic_write_json(out, doc)    # P57：产物进台账，半截 JSON 会让 T5 读空

    s = doc.get("summary") or {}
    if doc.get("ok"):
        _end(ctx, st, "ok",
             stdout="%s · 覆盖 %.1f%%（%d/%d 字，同音 %s）· 气口 %s · 断行 %s 条 · %.1fs" % (
                 model, (s.get("cover") or 0) * 100, s.get("matched") or 0, s.get("chars") or 0,
                 s.get("homo"), s.get("stops"), s.get("lines"), sec))
    else:
        _end(ctx, st, "warn", stderr=str(doc.get("why") or "对齐没成")[:200],
             stdout="%s · %.1fs" % (model, sec))
