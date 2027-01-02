#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P184 从 codev.py 拆出的六步管线：C1 剪辑表 → C2 场景 → C3 接触表 → C4 逐帧 → C5 配乐 → C6 合成质检

拆出原因：codev.py 到 3457 行、68 个函数，改一处要翻半本书；C6 一个函数就 561 行。
按函数级依赖图（0 个强连通分量）切成 core / gate / edit / render / prev / cost / steps
七块，本文件是 steps 块。函数体与原文件逐字一致，只是搬了位置。

依赖 core、cost、edit、gate、prev、render。对外统一由 codev.py 门面 re-export，`from lanes.codev import xxx` 一行不用改。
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
    CODEV_RENEW_MAX,
    CODEV_SAMPLE_KEEP,
    _aborted,
    _cfg,
    _denoise_of,
    _edit_raw,
    _flag,
    _gate_log,
    _scale_of,
)
from .gate import (  # noqa: F401  P184 拆分后按依赖图引用
    _gate_by,
    _nosplit_block,
    edit_shots,
    gate_prev,
)
from .edit import (  # noqa: F401  P184 拆分后按依赖图引用
    _log_migrations,
    _save_v00,
)
from .render import (  # noqa: F401  P184 拆分后按依赖图引用
    SSIM_BUDGET_SEC_DEFAULT,
    _park_versions,
    _render_hi_mixed,
    _ssim_by_shot_timed,
    _ssim_of,
    _unpark_versions,
    render_plan,
)
from . import render as _render  # P184：_probe_dur 改按模块引用，见 C6 收尾处的注释
from .prev import (  # noqa: F401  P184 拆分后按依赖图引用
    PREV_KEEP_DEFAULT,
    prev_dir_stat,
    prev_keep_sec,
    stash_prev,
)
from .cost import (  # noqa: F401  P184 拆分后按依赖图引用
    cost_append,
    cost_bucket,
)
from app_state import safe_unlink  # noqa: F401  P187 运行期安全删除

def _c1_edit(ctx):
    out = ctx.output_path
    sheets = out / "edit_src.json"
    raw = _edit_raw(ctx)
    if str(raw).strip():
        publish.atomic_write_text(sheets, str(raw))
    elif not sheets.is_file():
        ctx.errors.append("C1 剪辑表: 没有剪辑表（codev_edit 为空，目录里也没有 edit_src.json）")
        return
    ar = str(_cfg(ctx, "aspect_ratio", "9:16"))
    fps = _cfg(ctx, "codev_fps", 30)
    style = _cfg(ctx, "codev_style", codev_plan.STYLE_DEFAULT)
    # P91 试片：`codev_preview` 是"只渲前几秒"。0/空 = 渲整段。
    # 越界的值一律夹到 1–6，不因为一个手抖的 300 把人拖进一条 300 秒的试片。
    try:
        pv = float(_cfg(ctx, "codev_preview", 0) or 0)
    except (TypeError, ValueError):
        pv = 0.0
    if pv > 0:
        pv = min(codev_plan.PREVIEW_MAX, max(codev_plan.PREVIEW_MIN, pv))
    else:
        pv = 0.0
    # P100：历史源表里可能还躺着被旧逻辑夹过的越界柱子值。先显式迁移（并记账），
    # 再交给 build。不迁移的话这批老任务在 P100 之后会直接跑不动。
    _mig = []
    try:
        _raw_doc = json.loads(sheets.read_text(encoding="utf-8"))
        _raw_doc2, _mig = codev_plan.migrate_src(_raw_doc)
        if _mig:
            publish.atomic_write_json(sheets, _raw_doc2)
    except Exception:
        _mig = []
    if _mig:
        _log_migrations(out, _mig)
    try:
        edit = codev_plan.build(sheets.read_text(encoding="utf-8"), ar=ar, fps=fps,
                                style=style, preview=pv,
                                hud_h=_cfg(ctx, "codev_hud_h_mode", "auto"),
                                scale=_scale_of(ctx))
    except codev_plan.EditError as e:
        for p in e.problems[:12]:
            ctx.errors.append("C1 剪辑表: " + p)
        return
    est = codev_plan.estimate(edit)
    edit["estimate"] = est
    # P117：这一片"不收"掉的补词。只影响场景里自动补词那一步，不改时间轴，
    # 所以放在 build 之后塞进去最省事——build 不用知道这件事。
    _blk = _nosplit_block(out)
    if _blk:
        edit["nosplit_block"] = _blk
    publish.atomic_write_json(out / "edit.json", edit)
    if ctx.steps:
        ctx.steps[-1]["stdout"] = ("%d 镜 / %.2fs / %dx%d / %d fps / 风格 %s / %s"
                                   % (len(edit["shots"]), edit["total_sec"], edit["w"],
                                      edit["h"], edit["fps"], edit["style"], est["est_text"])
                                   + ("（试片：整段 %.2fs 截到 %.2fs）"
                                      % (edit.get("preview_of") or 0, edit["total_sec"])
                                      if edit.get("preview_sec") else "")
                                   # P100：迁移过就说，别让人以后看到"表里的 64 怎么变 1.0 了"
                                   + ("（迁移越界柱子值 %d 处：%s）"
                                      % (len(_mig), "、".join(_mig[:3]))
                                      if _mig else ""))
    ctx.notify()


# ── C2 场景 ───────────────────────────────────────────────────────────────
def _c2_scene(ctx):
    out = ctx.output_path
    if not (out / "edit.json").is_file():
        ctx.errors.append("C2 场景: 缺 edit.json（C1 没跑成）")
        return
    edit = json.loads((out / "edit.json").read_text(encoding="utf-8"))
    html = codev_render.build_html(edit, out)
    if ctx.steps:
        ctx.steps[-1]["stdout"] = ("scene.html（%.1f KB，%d 镜，%d 帧待渲；页面自包含）"
                                   % (html.stat().st_size / 1024.0, len(edit["shots"]),
                                      edit.get("frames") or 0))
    ctx.notify()


def _c4_frames(ctx):
    out = ctx.output_path
    ep = out / "edit.json"
    if not ep.is_file():
        ctx.errors.append("C4 逐帧: 缺 edit.json（C1 没跑成）")
        return
    # P93：门没过就一帧都不该渲——这正是"把门挪到采样之前"的全部意义。
    if _aborted(ctx):
        if ctx.steps:
            ctx.steps[-1]["stdout"] = "跳过（确认门没通过：整段一帧都没渲）"
        ctx.notify()
        return
    edit = json.loads(ep.read_text(encoding="utf-8"))
    frames = out / "frames"
    reuse = _flag(ctx, "codev_reuse", True)
    try:
        max_copy = int(_cfg(ctx, "codev_max_copy", 6))
    except (TypeError, ValueError):
        max_copy = 6
    shot = str(_cfg(ctx, "codev_shot", "jpg")).strip().lower()
    if shot not in ("jpg", "png"):
        shot = "jpg"
    # P104：抽点总量上限。镜头多的时候"每秒一个点"会把成本推起来，
    # 上限按配置来（默认 40），压到每镜 2 点为下限就停。
    try:
        codev_render.set_probe_max(int(_cfg(ctx, "codev_probe_max", 40)))
    except Exception:
        pass
    # P105：上限守不住时，每镜最少留几个点。默认 2；给 1 是显式选择"稀疏但守住上限"。
    try:
        codev_render.set_probe_floor(int(_cfg(ctx, "codev_probe_floor", 2)))
    except Exception:
        pass
    t0 = time.time()
    # P98：改过表就只从"最早改动那一镜的第一帧"往后渲。
    # P99：起点不再只认"这一轮改了哪一镜"，而是**逐镜比对指纹**——
    # 上一轮改了却没渲（门超时、任务被停）的情况，按记账走会把旧内容留在片子里。
    # 顺带解决两件事：根本没改就不渲（0 秒出片），前缀帧缺了就退回整段。
    # P100：还要比"画帧内核"（scenes/*.js）。表没变、代码变了，也得整段重造。
    _scene = ""
    try:
        _scene = codev_render.scene_sig()
    except Exception:
        _scene = ""
    _probe_detail = {}
    _start, _from_shot, _why, _plan_note = render_plan(out, edit, frames, shot,
                                                       scene=_scene, detail=_probe_detail)
    _skip = (_start is None)
    if _skip:
        _start = 0
    # P126：按镜 4K。整片 4K 是 2.53 倍时间，而 4K 真正值钱的只有"字"——所以这一档
    # 只点名几镜按 4K 真渲，其余帧放大到同一画幅。成片仍是统一 4K，差别写进 frames/hi.json。
    # 这一档不吃续渲：低清整段重渲是它的前提，跟"只渲改动那一镜"是两套省法，混用会出错。
    _hi = []
    _hi_spec = str(_cfg(ctx, "codev_hi_shots", "") or "").strip()
    if _hi_spec:
        try:
            import codev_hi as _ch
            _hi = _ch.clean_shots(edit, _hi_spec)
        except Exception as e:                    # noqa: BLE001
            ctx.warnings.append("按镜 4K：看不懂「%s」（%s），本条按原档渲"
                                % (_hi_spec, str(e)[:80]))
            _hi = []
    if _hi:
        # P126：点名镜几乎盖满全片时，混渲的代价（低清整段先渲一遍）就白花了。
        # 实测 18 秒 5 镜表 auto 挑 4 镜 = 450/540 帧，按镜 4K 跑 300.0 秒，
        # 而整片 4K 只要 198.7 秒 —— 这种情形直接退回整片 4K，并在警告里写明白，
        # 否则用户只会看到"开了按镜反而更慢"，却不知道为什么。
        try:
            import codev_hi as _chx
            _hit = sum((_chx.shot_span(edit, _n)[1] for _n in _hi), 0)
            _allf = int(edit.get("frames") or 0) or 1
            if _hit >= _allf * _chx.HI_GIVEUP_SHARE:
                ctx.warnings.append(
                    "按镜 4K：点名的 %d 镜覆盖了 %d/%d 帧（≥八成），混渲反而更慢，本条按整片 4K 渲"
                    % (len(_hi), _hit, _allf))
                _hi = []
        except Exception:                        # noqa: BLE001
            pass
    if _hi:
        _skip = False
        _start = 0
    _parked = _park_versions(frames)
    try:
        if _skip:
            try:
                _prev = json.loads((frames / "frames.json").read_text(encoding="utf-8")) or {}
            except Exception:
                _prev = {}
            ext = str(_prev.get("ext") or shot)
            static = (_prev.get("codev") or {}).get("static") or {}
            log = ""
        elif _hi:
            _hi_doc = _render_hi_mixed(ctx, edit, frames, out, _hi, shot, reuse, max_copy)
            ext = "png" if shot == "png" else "jpg"
            static = {"rendered": _hi_doc.get("hi_frames") or 0,
                      "copied": _hi_doc.get("up_frames") or 0,
                      "hi": _hi_doc}
            log = ""
        else:
            ext, static, log = codev_render.render(edit, frames, reuse=reuse,
                                                   max_copy=max_copy, ext=shot,
                                                   start=_start)
    finally:
        _unpark_versions(frames, _parked)
    # P126：按镜 4K 的账（没有这一档就是 None）。下面两处都要用，所以在这里取一次。
    _hd = (static or {}).get("hi") if isinstance(static, dict) else None
    # P113：压条自检。版面是 JS 里量的（每个内容块都过 vAnchor），Python 侧只能读回来。
    # 竖屏底边这一批切到短边 20% 之后，这条警告就是"切了值但版式没跟上"的报警器。
    _g = (static or {}).get("geom") or {}
    if _g:
        _on = int(_g.get("overlap_n") or 0)
        if _on > 0:
            ctx.warnings.append(
                "有内容压到进度条上：%d 次（最多越过 %s px，首次在第 %s 秒）——"
                "竖屏底边已切到 %s，标题要改短或字号调小"
                % (_on, _g.get("overlap_worst"), _g.get("overlap_first_t"),
                   _g.get("safe_bottom")))
    # 逐镜指纹落盘（P99）：下一次渲之前靠它判断"哪几镜还作数"。
    sigs = codev_plan.shot_sigs(edit)
    if _skip:
        doc = {}
        try:
            doc = json.loads((frames / "frames.json").read_text(encoding="utf-8")) or {}
        except Exception:
            doc = {}
        doc["shot_sigs"] = sigs
        # P100：一帧不渲的时候也要把内核指纹写回去，否则下一次比较永远是"内核变了"。
        if _scene:
            doc["scene_sig"] = _scene
        # P101：尾帧指纹同理，续渲前要靠它验"前缀帧还是那一版"。
        try:
            doc["tail_sigs"] = codev_render.tail_sigs(edit, frames, ext)
        except Exception:
            pass
        # P102：镜内每 30 帧一个指纹，续渲前按几个点比，中间被换也能抓到。
        try:
            doc["probe_sigs"] = codev_render.probe_sigs(edit, frames, ext)
        except Exception:
            pass
        doc.setdefault("v", 1)
        doc["frames"] = codev_render.frame_stats(frames, ext)
        doc["expect"] = int(edit.get("frames") or 0)
        try:
            publish.atomic_write_json(frames / "frames.json", doc)
        except Exception:
            pass
    else:
        doc = codev_render.write_ledgers(edit, frames, static, ext,
                                        int((time.time() - t0) * 1000), reuse, max_copy,
                                        start=_start, why=_why, sigs=sigs, scene=_scene)
    # P108：出片后给每个比点帧补一份 v00。第一次出片时它就等于"当时"，
    # 后面改表重采只加 vNN、不动 v00，并排图才一直有左边那张。
    try:
        _e2 = "jpg"
        try:
            _e2 = str((json.loads((frames / "frames.json").read_text(encoding="utf-8"))
                       or {}).get("ext") or "jpg")
        except Exception:
            _e2 = "jpg"
        _save_v00(out, edit, _e2)
    except Exception:
        pass    # 列表缩略图：不取第 0 帧（那一帧只有底和 HUD，题头还没淡入，看着像"什么都没画"），
    # 取第一镜动画走完那一下（0.55s 处）——门脸要能看出这是条什么片子。
    try:
        fps0 = int(edit.get("fps") or 30)
        idx = int(min(max(0, (doc.get("frames") or 1) - 1), round(fps0 * 0.55)))
        first = frames / ("%05d.%s" % (idx, ext))
        if first.is_file():
            import shutil as _sh
            _sh.copyfile(str(first), str(out / "poster.jpg"))
    except Exception:
        pass
    if doc["frames"] != doc["expect"]:
        ctx.errors.append("C4 逐帧: 帧数对不上（盘上 %d / 账上 %d）"
                          % (doc["frames"], doc["expect"]))
    _tail = ""
    if _skip:
        _tail = "　· 一帧没渲（%s）" % (_plan_note or "内容没变")
    elif _start > 0:
        _tail = "　· 续渲自第 %d 帧（省 %d 帧）" % (
            _start, max(0, int(doc.get("expect") or 0) - _start))
    elif _plan_note:
        _tail = "　· %s" % _plan_note
        # P101：这条最容易引起误会——"我只改了一行注释，怎么整段重造了"。
        if _why == "scene":
            _tail += "（只有注释级改动也会走这条：内核按文件内容算指纹，不猜改的是什么）"
    if ctx.steps:
        # P126：按镜 4K 这一档必须自己说一句"哪几镜是真 4K"。不说的话，成片看起来
        # 跟整片 4K 一模一样，人只会觉得"这次怎么快了"——省在哪里、哪几镜还是放大的，
        # 只有行上这句话能交代。
        _hi_txt = ""
        if _hi and isinstance(_hd, dict):
            _hi_txt = "　· 按镜 4K：%d 镜真渲（%s）/ %d 帧放大 / %.1fs" % (
                len([x for x in (_hd.get("hi") or []) if x.get("ok")]),
                ",".join("第%d镜" % int(x.get("shot") or 0)
                         for x in (_hd.get("hi") or []) if x.get("ok")) or "无",
                _hd.get("up_frames") or 0, (_hd.get("ms") or 0) / 1000.0)
        ctx.steps[-1]["stdout"] = ("%d/%d 帧（%s）· 真渲 %s · 复制 %s · %.1fs%s%s"
                                   % (doc["frames"], doc["expect"], ext,
                                      (static or {}).get("rendered"),
                                      (static or {}).get("copied"),
                                      time.time() - t0, _tail, _hi_txt))
    # P98：续渲的省账写进门账——"这次只渲了 300/450 帧，省了 33%"要能查到，
    # 否则下次有人问"改一镜到底省没省"，只能靠感觉。
    # P99：一帧没渲、被前缀点数打回整段，也要落一条，别让"这一轮为什么还是 41 秒"没交代。
    try:
        _n = int(doc.get("expect") or 0) or 0
        _ev = {}
        if _skip:
            _ev = {"start_frames": _n, "total_frames": _n, "saved_pct": 100.0,
                   "from_shot": 0, "why": "none"}
        elif _start > 0:
            # P102：续渲成功也要把"前缀比过几个点、有几个帧判不了"带出来。
            # 不带的话页面上永远是空白，人以为没查过。
            _ev = {"start_frames": _start, "total_frames": _n,
                   "saved_pct": (round(100.0 * _start / _n, 1) if _n else None),
                   "from_shot": _from_shot, "why": _why, "note": _plan_note}
        # P100：`scene` 跟 `prefix` 一样要落一条——两种都是"整段重造、一秒没省"，
        # 但理由完全不同（代码变了 vs 帧缺了）。不落的话详情页读出来是空，
        # 人只看到"又是 61 秒"，问不出为什么。第 14 轮真机就是这么漏的。
        # P102：`full`（起点算出来就是第 0 帧、盘上帧不齐、没有指纹）同样是
        # "整段重造"，也一样必须落——第 28 轮真机就是这个缺口：改了第 1 镜，
        # 465 帧整段重造，门账里一条 render 都没有，页面上理由是空的。
        elif _why and _why != "none":
            _ev = {"start_frames": 0, "total_frames": _n, "saved_pct": 0.0,
                   "from_shot": 0, "why": _why, "note": _plan_note}
        if _ev:
            # P103：把「比过哪几个点、哪几帧判不了」当作结构化清单落账，
            # 不只留一句说明。页面上要能一条条摆出来，而不是读一段话。
            if _probe_detail:
                _ev["checked"] = _probe_detail.get("checked") or []
                if _probe_detail.get("unclear"):
                    _ev["unclear"] = _probe_detail.get("unclear")
                if _probe_detail.get("checked_count"):
                    _ev["checked_count"] = _probe_detail.get("checked_count")
                if _probe_detail.get("unclear_count"):
                    _ev["unclear_count"] = _probe_detail.get("unclear_count")
                if _probe_detail.get("stale_at") is not None:
                    _ev["stale_at"] = _probe_detail.get("stale_at")
            _gate_log(out, "render", ms=int((time.time() - t0) * 1000), **_ev)
        # P126：按镜 4K 的账单独落一条，不和续渲账混。两类省法完全不同：
        # 续渲省的是"这一轮渲几帧"，按镜 4K 省的是"每帧按多大渲"。
        if _hi and isinstance(_hd, dict):
            _gate_log(out, "hi4k",
                      ms=int(_hd.get("ms") or 0),
                      shots=[int(x.get("shot") or 0) for x in (_hd.get("hi") or [])
                              if x.get("ok")],
                      hi_frames=_hd.get("hi_frames") or 0,
                      up_frames=_hd.get("up_frames") or 0,
                      size=[_hd.get("w"), _hd.get("h")],
                      miss_n=_hd.get("miss_n") or 0,
                      why=_hd.get("why") or "")
    except Exception:
        pass
    ctx.notify()
    return doc


# ── C3 接触表（渲后门）────────────────────────────────────────────────────
def _c3_contact(ctx):
    """P90：每镜收尾帧拼一张接触表。

    位置说明：它排在 C4 之后，却叫 C3——因为它**用帧**，不用表。编号沿用方案里
    的 C3"接触表门"，但真正能拼的前提是盘上有帧。名字里带"渲后门"三个字，
    免得下次有人以为顺序错了。
    """
    name = "C3 接触表"
    out = ctx.output_path
    ep = out / "edit.json"
    if not ep.is_file():
        ctx.errors.append("C3 接触表: 缺 edit.json（C1 没跑成）")
        return
    if _aborted(ctx):
        if ctx.steps:
            ctx.steps[-1]["stdout"] = "跳过（确认门没通过，没整段帧可拼）"
        ctx.notify()
        return
    if not _flag(ctx, "codev_contact", True):
        if ctx.steps:
            ctx.steps[-1]["stdout"] = "跳过（codev_contact=0）"
        ctx.notify()
        return
    edit = json.loads(ep.read_text(encoding="utf-8"))
    import codev_contact
    try:
        info = codev_contact.build(edit, out / "frames", out / "contact.jpg")
    except Exception as e:
        # 接触表是"给人看"的门，它坏了不该拦出片：报一声，C6 照跑
        ctx.errors.append("C3 接触表: 拼图失败（%s）" % str(e)[:120])
        return
    publish.atomic_write_json(out / "contact.json", info)
    if info.get("missing"):
        ctx.errors.append("C3 接触表: %d 格取不到帧（%s）"
                          % (len(info["missing"]),
                             "、".join("第%d格" % x["i"] for x in info["missing"][:6])))
    if ctx.steps:
        ctx.steps[-1]["stdout"] = ("%d 镜 → %d×%d 格 · %d KB · 相邻镜最小差 %s"
                                   % (info["shots"], info["cols"], info["rows"],
                                      info["bytes"] // 1024,
                                      info.get("min_dist") if info.get("min_dist") is not None else "—")
                                   + (" · %d 对相邻镜几乎一样" % len(info["dupes"])
                                      if info.get("dupes") else ""))
    ctx.notify()
    return info


# ── C3s 采样表（P93）─────────────────────────────────────────────────────
def _c3s_sample(ctx):
    """渲每镜那一帧、拼一张"样片表"，用来当门看的东西（P93）。

    P92 的门站在整段渲完之后：它拦住的是合成，不拦渲帧。这一批把它往前挪——
    只渲每镜收尾前那 1 帧（6 镜就是 6 帧，含起浏览器约 8 秒），表先出来，
    人点头了才渲 756 帧。

    取帧位置必须与 `codev_contact._pick_frame` 一致（`round(t1*fps)-2`）：
    门的表与整段的表如果是两套取法，就等于"点头的是 A、渲出来的是 B"。
    """
    name = "C3s 采样表"
    out = ctx.output_path
    if not _flag(ctx, "codev_gate", False):
        if ctx.steps:
            ctx.steps[-1]["stdout"] = "跳过（门没开：不采样，直接渲整段）"
        ctx.notify()
        return
    if _aborted(ctx):
        if ctx.steps:
            ctx.steps[-1]["stdout"] = "跳过（确认门没通过）"
        ctx.notify()
        return
    ep = out / "edit.json"
    if not ep.is_file():
        ctx.errors.append("C3s 采样表: 缺 edit.json（C1 没跑成）")
        return
    edit = json.loads(ep.read_text(encoding="utf-8"))
    # P106：抽点上限/下限要先设好再算计划。原来只有 C4 才设，C3s 算出来的计划
    # 会退回默认 40/2——同一个任务前后两处报不同口径。
    try:
        codev_render.set_probe_max(int(_cfg(ctx, "codev_probe_max", 40)))
        codev_render.set_probe_floor(int(_cfg(ctx, "codev_probe_floor", 2)))
    except Exception:
        pass
    sample_dir = out / "frames" / "sample"
    t0 = time.time()
    # P96：第一次采样顺手测"这一类型的动画到底几秒走完"（只在缓存里没有该类型时才测）。
    # 每镜多渲两帧，测完记住；下次挑帧就用实测值，而不是场景代码里读出来的经验值。
    probe = []
    try:
        probe = codev_render.probe_times(edit)
    except Exception:
        probe = []
    try:
        try:
            rinfo = codev_render.sample(edit, sample_dir, extra_times=probe)
        except TypeError:
            # 执行器不认 extra_times（测试替身、或换了实现）时退回原调用：
            # 探针只是"顺手多测一帧"，不该因此把整张表打死（P96 回归撞到过）。
            probe = []
            rinfo = codev_render.sample(edit, sample_dir)
    except Exception as e:
        # 采样失败不该把整条任务打死：门退化成"没有表可看"，交回给 C3b 自己说清
        ctx.errors.append("C3s 采样表: 采样失败（%s）" % str(e)[:160])
        if ctx.steps:
            ctx.steps[-1]["status"] = "fail"
        ctx.notify()
        return
    import codev_contact
    try:
        info = codev_contact.build(edit, sample_dir, out / "contact.sample.jpg")
    except Exception as e:
        ctx.errors.append("C3s 采样表: 拼图失败（%s）" % str(e)[:160])
        return
    info["sample"] = rinfo
    info["sample_ms"] = int((time.time() - t0) * 1000)
    # P106：抽点计划只依赖剪辑表，门阶段就该算好并落盘。
    # 不落的话，新任务第一次到门时「每镜抽几个点、到没到每镜 1 点」全空——
    # 而「每镜 1 点」的代价提示恰恰要在人点头之前看见（点头之后才渲整段）。
    try:
        info["probe_plan"] = codev_render.probe_plan(edit)
        info["probe_cap"] = codev_render.probe_cap(edit)
    except Exception as _pe:
        info["probe_plan"] = []
        info["probe_cap"] = {"error": str(_pe)[:120]}
    # P96：实测停留的结论也落盘——"表里取的这一帧是不是动画已经走完的那一帧"，
    # 是这张表可信度的前提，不能只留在日志里。
    try:
        info["settle"] = codev_render.measure_settle(edit, sample_dir)
    except Exception as e:
        info["settle"] = {"error": str(e)[:120]}
    # P94：采样到底值不值得，把两个数摆在一起，而不是加一个"自动跳过"的开关。
    # 页面上看到"采样 14.3s / 整段预计 237s（6%）"，这个问题自己就答了。
    est = edit.get("estimate") or codev_plan.estimate(edit)
    info["cost"] = {"sample_ms": info["sample_ms"],
                    "est_full_sec": int(est.get("est_sec") or 0),
                    "frames": int(edit.get("frames") or 0),
                    "pct": (round(100.0 * info["sample_ms"] / 1000.0 / float(est["est_sec"]), 1)
                            if est.get("est_sec") else None)}
    publish.atomic_write_json(out / "contact.sample.json", info)
    # P98：每轮的采样表留一份档名（contact.sample.r<轮次>.jpg）。
    # 采样表是"这一轮看上去什么节奏"的唯一凭据，覆盖掉就再也比不出来了。
    try:
        _rnd = int((gate_prev(out) or {}).get("round") or 1)
        _arch = out / ("contact.sample.r%d.jpg" % _rnd)
        if (out / "contact.sample.jpg").is_file():
            import shutil as _sh2
            _sh2.copyfile(str(out / "contact.sample.jpg"), str(_arch))
            info["round"] = _rnd
            info["archive"] = _arch.name
            publish.atomic_write_json(out / "contact.sample.json", info)
            # P99：留档只留最近 CODEV_SAMPLE_KEEP 份。每份 40 KB 上下，
            # 一条任务重开几十轮就会堆出一堆没人看的旧表；但删之前得想清楚
            # 「还要不要跟上一版比」——留 6 份够比到"上上上版"。
            _old = []
            for _p in out.glob("contact.sample.r*.jpg"):
                try:
                    _old.append((int(_p.stem.split(".r")[-1]), _p))
                except Exception:
                    continue
            _old.sort()
            # P100：上限进配置（2–20）。只有一条任务重开几十轮时才看得出来这个数合不合适，
            # 写死成常量就得改代码再重启。
            try:
                _keep = int(_cfg(ctx, "codev_sample_keep", CODEV_SAMPLE_KEEP) or CODEV_SAMPLE_KEEP)
            except (TypeError, ValueError):
                _keep = CODEV_SAMPLE_KEEP
            _keep = max(2, min(20, _keep))
            if len(_old) > _keep:
                from runlock import _safe_unlink as _rm
                for _r, _p in _old[:-_keep]:
                    # 运行期不裸删：安全守卫会用 SystemExit 表达"需要确认"，
                    # 那会把这个线程直接带走（见 runlock._safe_unlink 的注释）。
                    _rm(str(_p))
    except Exception:
        pass
    if info.get("missing"):
        ctx.errors.append("C3s 采样表: %d 格取不到帧（%s）"
                          % (len(info["missing"]),
                             "、".join("第%d格" % x["i"] for x in info["missing"][:6])))
    if ctx.steps:
        ctx.steps[-1]["stdout"] = ("采样 %s 帧 / %.1fs → 表 %d×%d 格 · %d KB"
                                   % (rinfo.get("got"), time.time() - t0,
                                      info["cols"], info["rows"], info["bytes"] // 1024))
    ctx.notify()
    return info


def _c3b_gate(ctx):
    """把"先看表、再烧整段"做成一道**会停下来的门**。

    P91 的试片是"我主动先看 3 秒"；这一批是"管线自己停在接触表上等你点头"。
    两者的区别不是省多少，而是**谁来发起**：试片要人记得点，门不需要人记得。

    三个出口，一个都不许含糊：
      * 确认 → 继续烧；门票是一份磁盘文件（`webapp/.jobs/<jid>.gate`），
        所以等确认期间重启服务，点过的头不会白点。
      * 取消 → 抛 `_PipelineCancelled`，走主链统一的取消收尾（不是"失败"）。
      * 超时 → 写清"等了多少秒、没人确认"，并把后面两步跳过。
        **不能**默认放行：一道默认放行的门等于没有门，只是多花了等待时间。
    """
    name = "C3b 确认门"
    out = ctx.output_path
    if not _flag(ctx, "codev_gate", False):
        if ctx.steps:
            ctx.steps[-1]["stdout"] = "跳过（codev_gate=0：渲完直接合成）"
        ctx.notify()
        return
    # P93：门看的是**采样表**（每镜 1 帧），不是整段接触表——整段还没渲。
    # 兼容旧路径：万一 C3s 没跑成（采样失败），退回看整段接触表（P92 的行为）。
    sample = (out / "contact.sample.json")
    if sample.is_file():
        which = "采样表（每镜 1 帧，整段还没渲）"
    elif (out / "contact.json").is_file():
        which = "整段接触表（没采样到，退回渲后门）"
    else:
        # 没有表就没有"看什么"，门只能放行——但要说清为什么放行
        if ctx.steps:
            ctx.steps[-1]["stdout"] = "放行（没有 contact.sample.json / contact.json，没东西可看）"
        ctx.notify()
        return
    try:
        wait = float(_cfg(ctx, "codev_gate_wait", 900))
    except (TypeError, ValueError):
        wait = 900.0
    wait = min(1800.0, max(5.0, wait))
    jid = str(getattr(ctx, "job_id", "") or "")
    import job_runtime as _jr
    if _jr._job_gate_ok(jid):
        if ctx.steps:
            ctx.steps[-1]["stdout"] = "已确认过（门票在），直接烧整段"
        ctx.notify()
        return
    _jr._set_gate_state(jid, "waiting")
    t0 = time.time()
    open_t0 = t0
    deadline = t0 + wait
    renewals = 0
    # P99：前面几轮等的时间一起算进来（换账时记在 waited_before）。
    # "这条片一共让我等了两分半"才是人想知道的数；"这一轮 17 秒"只是其中一段。
    _carry = 0.0
    try:
        _carry = float((json.loads((out / "gate.json").read_text(encoding="utf-8")) or {})
                       .get("waited_before") or 0)
    except Exception:
        _carry = 0.0
    if ctx.steps:
        ctx.steps[-1]["stdout"] = ("等确认：看一眼%s，最多等 %d 秒" % (which, int(wait)))
    # P94：开门的这一刻就落账。等着急的人、事后复盘的人，都要能查到
    # "几点开的门 / 中间改了几处 / 谁把它推过去 / 一共等了多久"。
    _sj = {}
    try:
        _sj = json.loads((out / "contact.sample.json").read_text(encoding="utf-8"))
    except Exception:
        _sj = {}
    _gate_log(out, "open", sheet=("sample" if sample.is_file() else "full"),
              wait_sec=int(wait), shots=len(edit_shots(out)),
              sample_ms=_sj.get("sample_ms"), sample_total_ms=_sj.get("sample_total_ms"),
              cost=_sj.get("cost"))
    ctx.notify()
    is_cancelled = getattr(ctx, "is_cancelled", None)
    last_notify = 0.0
    rev_seen = 0
    try:
        rev_seen = _jr._job_gate_rev(jid)
    except Exception:
        rev_seen = 0
    while time.time() < deadline:
        if _jr._job_gate_ok(jid):
            _jr._set_gate_state(jid, "confirmed")
            waited = time.time() - t0
            _gate_log(out, "confirm", waited=round(waited, 1),
                      waited_total=round(_carry + time.time() - open_t0, 1), renewals=renewals,
                      by=_gate_by(jid, "ui"))
            if ctx.steps:
                ctx.steps[-1]["stdout"] = ("确认了（等了 %.1f 秒%s）→ 继续烧整段"
                                           % (waited,
                                              "，续期 %d 次" % renewals if renewals else ""))
            ctx.notify()
            return
        # P94：门还停着的时候，人可能就地改了某一镜。改完要立刻在这句话里说出来——
        # 否则屏幕上还是"等确认"，人以为自己那一下没生效，又点一遍或干脆取消。
        # P95：改表同时给这一轮续一次期。理由很直白：人正在动手的时候，那 600 秒
        # 不是"没人理"，而是"有人在改"——按原来的截止时间把他掐掉，等于惩罚认真。
        # 但续期有上限（`CODEV_RENEW_MAX`）：一直改下去的门不是门，是个开着的窗口。
        try:
            rev_now = _jr._job_gate_rev(jid)
        except Exception:
            rev_now = rev_seen
        if rev_now != rev_seen:
            rev_seen = rev_now
            note = _jr._job_gate_rev_note(jid)
            if renewals < CODEV_RENEW_MAX:
                renewals += 1
                t0 = time.time()
                deadline = t0 + wait
                _gate_log(out, "renew", renewals=renewals, wait_sec=int(wait),
                          waited_total=round(_carry + t0 - open_t0, 1))
                if ctx.steps:
                    ctx.steps[-1]["stdout"] = (
                        "表改过了（%s）→ 重采完了，门再给 %d 秒（第 %d 次续期，最多 %d 次）"
                        % (note or "一镜", int(wait), renewals, CODEV_RENEW_MAX))
            else:
                _gate_log(out, "renew_denied", renewals=renewals,
                          left_sec=round(max(0.0, deadline - time.time()), 1))
                if ctx.steps:
                    ctx.steps[-1]["stdout"] = (
                        "表改过了（%s）→ 已经续期 %d 次，门不再延长（这一轮还剩 %.0f 秒）"
                        % (note or "一镜", renewals, max(0.0, deadline - time.time())))
            ctx.notify()
        if callable(is_cancelled) and is_cancelled():
            _jr._set_gate_state(jid, "cancelled")
            _gate_log(out, "cancel", waited=round(time.time() - t0, 1),
                      waited_total=round(_carry + time.time() - open_t0, 1), renewals=renewals)
            raise _jr._PipelineCancelled("确认门被取消")
        # 每 2 秒刷一次进度：页面上要能看见"还在等"，而不是一个不动的 running
        if time.time() - last_notify > 2.0:
            last_notify = time.time()
            if ctx.steps:
                ctx.steps[-1]["stdout"] = ("等确认 %.0f / %d 秒（看一眼%s）"
                                           % (time.time() - t0, int(wait), which))
            ctx.notify()
        time.sleep(0.5)
    _jr._set_gate_state(jid, "timeout")
    ctx._gate_abort = True
    waited = time.time() - t0
    _gate_log(out, "timeout", waited=round(waited, 1), wait_sec=int(wait),
              waited_total=round(_carry + time.time() - open_t0, 1), renewals=renewals)
    # 台账上那句 verdict 由主链按"没抛异常就是 ok"给，跟"门没过"是两回事。
    # 这里补一行自己的 note：谁翻 .beat.jsonl，都得看见"没人确认"，而不是一个干净的 ok。
    try:
        from lanes import heartbeat as _hbk
        _hbk.mark_stage(out, name, ev="note", gate="timeout",
                        waited=round(waited, 1), wait_sec=int(wait))
    except Exception:
        pass
    msg = ("C3b 确认门: 等了 %.0f 秒没人确认（这一轮上限 %d 秒，续期 %d 次，"
           "从开门算一共 %.0f 秒）→ 不烧整段。"
           "确认按钮在详情页；要关掉这道门就把 codev_gate 设 0。"
           % (waited, int(wait), renewals, time.time() - open_t0))
    ctx.errors.append(msg)
    if ctx.steps:
        ctx.steps[-1]["status"] = "fail"
        ctx.steps[-1]["stderr"] = msg
    ctx.notify()


# ── C5 配乐（P90）─────────────────────────────────────────────────────────
def _c5_music(ctx):
    """按镜边界生成底乐：每镜一次卡点、长音 pad、卡点处侧链压 pad。

    P89 的静音占位（anullsrc）不是"错"，但它把"画面切了、耳朵没提示"这件事
    藏起来了。这一批换成真配乐；`codev_music=0` 时仍回落到静音占位（对照实验
    要能跑得起来），并在报告里把 audio 写成 silence，不冒充"有配乐"。
    """
    out = ctx.output_path
    ep = out / "edit.json"
    if not ep.is_file():
        ctx.errors.append("C5 配乐: 缺 edit.json（C1 没跑成）")
        return
    if _aborted(ctx):
        if ctx.steps:
            ctx.steps[-1]["stdout"] = "跳过（确认门没通过，不烧整段）"
        ctx.notify()
        return
    if not _flag(ctx, "codev_music", True):
        if ctx.steps:
            ctx.steps[-1]["stdout"] = "跳过（codev_music=0 → C6 用静音占位）"
        ctx.notify()
        return
    edit = json.loads(ep.read_text(encoding="utf-8"))
    import codev_music
    try:
        seed = int(_cfg(ctx, "codev_music_seed", codev_music.SEED))
    except (TypeError, ValueError):
        seed = codev_music.SEED
    # P91：卡点强度 0–1。越界夹回默认，不因为一个手抖的 5 把整条音轨顶爆。
    try:
        inten = float(_cfg(ctx, "codev_music_intensity", codev_music.DEFAULT_INTENSITY))
    except (TypeError, ValueError):
        inten = codev_music.DEFAULT_INTENSITY
    if not (0.0 <= inten <= 1.0):
        inten = codev_music.DEFAULT_INTENSITY
    # P120：铺底。认不出的值回退 pad（并在账里写出实际用的是哪个）。
    # P121：`auto` 也要放行——它在 C5 里由 pick_bed 翻成具体一档，不是"认不出的值"。
    bed = codev_music.norm_bed(_cfg(ctx, "codev_music_bed", codev_music.BED_DEFAULT))
    try:
        info = codev_music.render(edit, out / "audio" / "music.wav",
                                  style=edit.get("style"), seed=seed, intensity=inten,
                                  bed=bed)
    except Exception as e:
        ctx.errors.append("C5 配乐: 生成失败（%s）" % str(e)[:120])
        return
    publish.atomic_write_json(out / "audio" / "music.json", info)
    if ctx.steps:
        _why = info.get("bed_why") or ""
        ctx.steps[-1]["stdout"] = ("%d 次卡点 / %.2fs / RMS %s dBFS · 峰值 %s · 强度 %.2f（卡点 ×%.2f、侧链 %s dB）"
                                   " · 铺底 %s（zc %.3f / 300Hz 以上 %s dB）· %.1f MB · %dms%s"
                                   % (info["hits"], info["sec"], info["rms_db"],
                                      info["peak_db"], info.get("intensity") or 0,
                                      info.get("hit_gain") or 1, info.get("duck_db"),
                                      info.get("bed") or "pad", info.get("zc") or 0,
                                      info.get("hp300_db"), info["bytes"] / 1048576.0,
                                      info["gen_ms"],
                                      ("　｜　自动挑的：" + _why) if _why else ""))
    ctx.notify()
    return info


def _c6_final(ctx):
    name = "C6 合成质检"
    out = ctx.output_path
    if _aborted(ctx):
        if ctx.steps:
            ctx.steps[-1]["stdout"] = "跳过（确认门没通过，不烧整段）"
        ctx.notify()
        return
    # P129：C1 的表不合格时（比如总时长越界），C1 只往 errors 里塞一句话，步骤仍是 ok；
    # 结果 C6 在这里拿 FileNotFoundError 崩掉，任务 error 字段却是空的 —— 用户看到
    # "失败了"但没有任何原因。前后两步都该在这里明说缺什么。
    if not (out / "edit.json").is_file():
        ctx.errors.append("C6 合成质检: 缺 edit.json（C1 剪辑表没通过，先看上面那一步的报错）")
        return
    if not (out / "frames" / "frames.json").is_file():
        ctx.errors.append("C6 合成质检: 缺 frames/frames.json（C4 逐帧没渲成）")
        return
    edit = json.loads((out / "edit.json").read_text(encoding="utf-8"))
    frames = out / "frames"
    fmeta = json.loads((frames / "frames.json").read_text(encoding="utf-8"))
    ext = fmeta.get("ext") or "jpg"
    total = float(edit["total_sec"])
    final_dir = out / "final"
    final_dir.mkdir(parents=True, exist_ok=True)
    # 试片（P91）单独一个文件名：同一条目录里先渲试片、再渲整段时，
    # 两者不能互相覆盖——"我看过的那 3 秒"和"最终那条 25 秒"是两份产物。
    pv = float(edit.get("preview_sec") or 0)
    mp4_name = "preview.mp4" if pv > 0 else "E01.mp4"
    mp4 = final_dir / mp4_name
    # P132：出片前先把上一版成片挪进 final/prev/。挪在这一步是因为下面 ctx.run 一开
    # 就会覆盖 final/<name>——挪晚一步，旧片已经被新片盖掉，所谓"上一版"就没了。
    # P133：留不留、留多久由表单的 `codev_prev_keep` 定（off / 1h / manual），
    # 账里写生效口径——填了 off 却还看见一份对照片，人只会以为设置没生效。
    try:
        _pkm = str(_cfg(ctx, "codev_prev_keep", PREV_KEEP_DEFAULT) or PREV_KEEP_DEFAULT)
    except Exception:
        _pkm = PREV_KEEP_DEFAULT
    _prev = stash_prev(final_dir, mp4_name, keep_sec=prev_keep_sec(_pkm),
                       job_dir=out, mode=_pkm)
    # 音轨：C5 生成了 audio/music.wav 就用它；没有就回落静音占位（anullsrc）。
    # 两条路都给一条"有音轨"的输出——下游把无音轨当成坏文件这件事，P89 已经踩过。
    music = out / "audio" / "music.wav"
    mj = {}
    try:
        mj = json.loads((out / "audio" / "music.json").read_text(encoding="utf-8"))
    except Exception:
        mj = {}
    has_music = music.is_file() and music.stat().st_size > 44100
    if not has_music:
        music = None
    # P123 音效层：进场 / 数字落定 / 收尾三个动作音，先叠进底乐再交给 C6。
    # 为什么并进 music 而不是单开一路输入：上面的混音链（voice 在场时走
    # mix_args 的 filter_complex、不在场时走 -af loudnorm）是两条互斥分支，
    # 再塞第三个输入就得同时改这两条 + 响度 + "缺输入"回落三处。并轨以后
    # C6 看到的仍是一条 music，判据一处不动。
    sfxj = {}
    if _flag(ctx, "codev_sfx", True) and music is not None:
        try:
            import codev_sfx as _sx
            try:
                _sgain = float(_cfg(ctx, "codev_sfx_gain", 1.0))
            except (TypeError, ValueError):
                _sgain = 1.0
            # 越界不拒，夹回 0–2：这是个"手感"旋钮，填错不该让整条片子交不出来。
            _sgain = max(0.0, min(2.0, _sgain))
            # P124：套子（中性/数据/文字）。auto 交给 codev_sfx 按镜型投票，
            # 投票结果与理由一并落进 sfx.json，页面和账上都能复核。
            _skit = str(_cfg(ctx, "codev_sfx_kit", "auto")).strip().lower() or "auto"
            sfxj = _sx.build(edit, out / "audio", gain=_sgain, kit=_skit)
            if sfxj.get("n"):
                _mx = _sx.mix_bed(music, out / "audio" / "sfx.wav",
                                  out / "audio" / "bed.wav", sfx_gain=1.0)
                sfxj.update(_mx)
                music = out / "audio" / "bed.wav"
            else:
                sfxj["note"] = sfxj.get("skipped") or "这张表没有可落音效的动作"
            publish.atomic_write_json(out / "audio" / "sfx.json", sfxj)
        except Exception as e:              # noqa: BLE001 - 音效是加分项，不该拖垮成片
            sfxj = {"error": str(e)[:160]}
            ctx.warnings.append("C6 音效: 叠轨失败（%s），本条按纯配乐出片" % str(e)[:120])
    # P119 C7：旁白。表里每一镜本来就写着"这一镜说什么"（title/sub、points、quote 原文），
    # 但成片一直只有一层和弦长音——过零率 0.0216，人声缺席，听感就是一片嗡。
    # 这里把表上的字念出来、按镜起点铺轨，再和底乐混。没字 / 合成失败就回落纯配乐，
    # 原因写进账（报告里那一行 audio 会照实说"只有配乐"，不冒充有人声）。
    voice = out / "audio" / "voice.wav"
    vj = {}
    voice_why = ""
    if _flag(ctx, "codev_voice", True):
        try:
            import codev_voice as _cv
            try:
                _vgap = int(float(_cfg(ctx, "codev_voice_gap_ms", _cv.GAP_MS_DEFAULT)))
            except (TypeError, ValueError):
                _vgap = _cv.GAP_MS_DEFAULT
            vj = _cv.build(edit, out / "audio",
                           voice=str(_cfg(ctx, "codev_voice_name", _cv.VOICE_DEFAULT)
                                     or _cv.VOICE_DEFAULT),
                           rate=str(_cfg(ctx, "codev_voice_rate", _cv.RATE_DEFAULT)
                                    or _cv.RATE_DEFAULT),
                           fit=_flag(ctx, "codev_voice_fit", True),
                           gap_ms=_vgap)
            publish.atomic_write_json(out / "audio" / "voice.json", vj)
            voice_why = vj.get("skipped") or ""
        except Exception as e:
            vj = {"error": str(e)[:200]}
            voice_why = "合成失败：%s" % str(e)[:120]
    else:
        voice_why = "codev_voice=0（关掉了）"
    has_voice = voice.is_file() and voice.stat().st_size > 44100
    if not has_voice:
        voice = None
    # P136：这次有没有"本来该有、结果没有"的旁白。两条不算：表里没字可念、
    # 人自己把 codev_voice 关了——那两种是"本来就不要人声"，不是掉了。
    _voice_lost = ""
    if not has_voice:
        _vwtxt = str(voice_why or "")
        if _vwtxt and ("没有可念的字" not in _vwtxt) and ("关掉了" not in _vwtxt):
            _voice_lost = _vwtxt[:160]
    # P114：响度目标，就在合成这一步钉。
    # 为什么在这儿而不是 C5：C5 的底乐按 **RMS −18 dBFS** 归一（它自己账上写的是
    # "近似 −16 LUFS，未做 BS.1770 门限"）。RMS 与真 LUFS 差的正是 K 加权与门限——
    # 安静段被门限剔掉以后读数会往上走，于是"RMS −18"落到真 LUFS 上是 −17.06，
    # 比声称的低 1 LU。这不是量错，是两把尺子。既然 C6 末尾已经用 probe_loudness
    # 按真 LUFS 量成片，那就让"改"和"量"共用同一个数：合成时 loudnorm 拉到目标，
    # 量的时候拿同一个目标算偏差。传 0 表示不做（老行为，静音占位也不受影响）。
    try:
        _lufs = float(_cfg(ctx, "codev_loud_target", -15.0))
    except (TypeError, ValueError):
        _lufs = -15.0
    if _lufs > -6.0:          # 0 / 正数 / 明显不合理的值都当"关掉"，不能拉成 0 LUFS
        _lufs = 0.0
    # P133：混音链在进长编码之前先自己空跑一遍。
    # 这一批的病根就是"一串拼错的 filter 要等整片编码完才炸"，而耳朵听到的是
    # "没声音 / 一直嗡嗡"。用两三个 anullsrc 假输入跑 0.2 秒，滤镜图合不合法当场知道
    # （0.3–1 秒的代价，换掉一次八九十秒白跑）。不合法就回落纯配乐——宁可交一条
    # 只有配乐的片子，也不要交一条"报错但看起来像成品"的空音轨。
    _mix_ok, _mix_msg = True, ""
    if voice is not None:
        try:
            import codev_voice as _cv0
            _fk, _fc = _cv0.mix_args(str(music) if music else None, str(voice),
                                     total, _lufs or None)
            _mix_ok, _mix_msg = _cv0.validate_mix(_fc, 3 if music is not None else 2)
        except Exception as e:                    # noqa: BLE001 - 验不了就不拦
            ctx.warnings.append("C6 混音链自检没跑成：%s" % str(e)[:120])
        if not _mix_ok:
            ctx.warnings.append("C6 旁白混音链不合法（%s），本条按纯配乐出片" % _mix_msg)
            voice_why = "混音链自检没过，已回落纯配乐：%s" % _mix_msg
            voice = None
            has_voice = False
            _voice_lost = voice_why
    args = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-framerate", str(int(edit["fps"])),
            "-i", str(frames / ("%05d." + ext))]
    if music is not None:
        # -stream_loop -1：配乐比成片短一点点（欠 1 帧级别）时不至于音轨先断
        args += ["-stream_loop", "-1", "-i", str(music)]
    if voice is not None:
        args += ["-i", str(voice)]
    if music is None and voice is None:
        args += ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo"]
    args += ["-map", "0:v:0"]
    if voice is not None:
        import codev_voice as _cv
        # 有人声时不接 -af：混音已经写在 filter_complex 里，loudnorm 也挂在链尾，
        # 再叠一个 -af 会因为"已存在滤镜链"直接报错。
        args += list(_cv.mix_args(str(music) if music else None, str(voice), total,
                                  _lufs or None))
        args += ["-map", "[aout]"]
    else:
        args += ["-map", "1:a:0"]
    # P128：4K 档轻降噪。离线压测（docs/P128/volume.json）同一批放大帧：
    # crf20 直编 9.43 MB/120 帧，加 hqdn3d=1.5:1.5:3:3 后 1.70 MB（降 82%），
    # SSIM 0.9886 对 0.9898（差 0.0012，肉眼不可辨）；真渲段 1.33→0.80 MB 也不掉。
    # 吃码率的是"低清经 LANCZOS 放大上来的插值振铃"，那本来就不该有——
    # 所以这不是拿画质换体积，是把噪点去了。只对 4K 档开，1080 档少一个变量。
    # P129：给开关。实拍纹理素材（石材 / 布料 / 纸纹扫描）被抹平一点就不划算，
    # 那种片子把 `codev_denoise` 填 off；默认 light，账里写最终生效的那一档。
    _dn, _dn_mode = "", "na"
    try:
        if int(_scale_of(ctx) or 1) >= 2:
            _dn_mode = _denoise_of(ctx)
            if _dn_mode == "light":
                _dn = ",hqdn3d=1.5:1.5:3:3"
    except Exception:                       # noqa: BLE001 - 认不出档位就别动画面
        _dn, _dn_mode = "", "na"
    args += ["-t", "%.3f" % total,
             "-vf", "fps=%d,format=yuv420p%s" % (int(edit["fps"]), _dn)]
    if _lufs and voice is None:
        # 单遍 loudnorm：不做第一遍测量（那要多解码一次整条音轨）。TP −1.5 给 AAC
        # 编码留余量——这一条在 P112 扫的十条成片里已经验过，AAC 后真峰几乎不动。
        args += ["-af", "loudnorm=I=%.1f:TP=-1.5:LRA=11" % _lufs]
    args += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
             "-c:a", "aac", "-b:a", "160k", "-ar", "44100",
             "-movflags", "+faststart", str(mp4)]
    _sfx_tag = ""
    if sfxj.get("n"):
        _sfx_tag = " · 音效 %d 个（%.2fs 叠轨，%s套%s）" % (
            sfxj["n"], sfxj.get("sec") or 0,
            {"pad": "中性", "data": "数据", "soft": "文字"}.get(sfxj.get("kit") or "", "中性"),
            "，出口限幅" if sfxj.get("clipped") else "")
    _note = (("旁白 %d 句 + 配乐 %d 卡点" % (vj.get("n") or 0, mj.get("hits") or 0))
             if (has_voice and has_music) else
             (("旁白 %d 句（配乐缺席）" % (vj.get("n") or 0)) if has_voice else
              (("配乐 %d 次卡点 · RMS %s dBFS" % (mj.get("hits") or 0, mj.get("rms_db")))
               if has_music else "静音占位（codev_music=0 且没有旁白）")))
    ctx.run(name, args, timeout=1800, cwd=str(out),
            beat={"stage": "编码 %dx%d · %d 帧" % (edit["w"], edit["h"], fmeta.get("frames") or 0),
                  "note": _note + _sfx_tag})
    st = ctx.steps[-1] if ctx.steps else None

    # 不信 exit code：按"成片时长对不对"验。半成品必须删掉，别留在 final/ 冒充成品。
    # P184：这里走 `_render.` 而不是裸名，拆包后 `_probe_dur` 的真身在 render.py，
    # 裸名会在 steps 的命名空间里留一份 import 副本，单测把桩打到 render 上就打不中。
    dur = _render._probe_dur(mp4)
    ok = mp4.is_file() and dur >= total - 0.35
    if not ok:
        try:
            if mp4.is_file():
                safe_unlink(mp4)
        except Exception:
            pass
        if st is not None and st.get("status") in ("ok", "warn"):
            st["status"] = "fail"
            st["stderr"] = "成片不完整：探到 %.2fs / 应为 %.2fs（已删半成品）" % (dur, total)
        ctx.errors.append("C6 合成: 成片不完整（%.2fs / 应 %.2fs）" % (dur, total))
        ctx.notify()
        return

    # P132：这条片自己的「上一版 vs 这一版」。算不出来就照实写为什么——
    # 不许把"没有旧片"糊成 1.0000，也不许把长片基线那趟的数借过来冒充自己的。
    _prev_ssim, _prev_why = None, ""
    _by_shot, _worst, _bs_td = [], None, {}
    if _prev.get("stashed"):
        _pm = final_dir / "prev" / mp4_name
        _prev_ssim = _ssim_of(mp4, _pm)
        if _prev_ssim is None:
            _prev_why = "ffmpeg 没报出 All: 数（两版尺寸/帧率对不上时也会这样）"
        else:
            # P133：整片那个数只说"掉了没有"。再按镜切段比一遍，回答"掉在哪一镜"。
            # P135：顺带把这一段用掉的时间记下来——"放开到全镜值不值"这个问题
            # 只能用真数回答，不然下次有人会凭手感把上限调回 6。
            try:
                _bs_bud = float(_cfg(ctx, "codev_ssim_budget_sec", SSIM_BUDGET_SEC_DEFAULT))
            except (TypeError, ValueError):
                _bs_bud = SSIM_BUDGET_SEC_DEFAULT
            _bs_td = _ssim_by_shot_timed(mp4, _pm, edit.get("shots") or [],
                                        budget_sec=_bs_bud)
            _by_shot = _bs_td.get("rows") or []
            _ok = [r for r in _by_shot if r.get("ssim") is not None]
            if _ok:
                _worst = min(_ok, key=lambda r: float(r["ssim"]))
            if _bs_td.get("degraded"):
                ctx.warnings.append("C6 逐镜比超预算：%s" % _bs_td.get("why"))
    else:
        _prev_why = _prev.get("why") or "没有上一版可留"

    cj = {}
    try:
        cj = json.loads((out / "contact.json").read_text(encoding="utf-8"))
    except Exception:
        cj = {}
    # 音轨这一行要能一眼看出"有没有人说话"。只写 music 的卡点数，会让人以为
    # 一条只有和弦的片子是"有配乐"的正常成品。
    if has_voice and has_music:
        _audio_desc = ("人声 %d 句 / %.2fs（超长截断 %d 处） + 配乐 %d 卡点 · RMS %s dBFS"
                       % (vj.get("n") or 0, vj.get("speech_sec") or 0,
                          vj.get("over_n") or 0, mj.get("hits") or 0, mj.get("rms_db")))
    elif has_voice:
        _audio_desc = ("人声 %d 句 / %.2fs（超长截断 %d 处） · 配乐缺席"
                       % (vj.get("n") or 0, vj.get("speech_sec") or 0, vj.get("over_n") or 0))
    elif has_music:
        _audio_desc = ("music（%d 次卡点 · RMS %s dBFS · 强度 %s · 近似 −16 LUFS 未做门限）"
                       % (mj.get("hits") or 0, mj.get("rms_db"),
                          mj.get("intensity") if mj.get("intensity") is not None else "—"))
    else:
        _audio_desc = "silence（codev_music=0 且没有旁白）"
    # P123：音效是"叠在配乐上"的一层，不是第四条音轨——账号里跟在后面写，
    # 免得有人把"有音效"读成"有独立音轨"。
    if sfxj.get("n"):
        _audio_desc += " ＋ 音效 %d 个（%s）" % (
            sfxj["n"], " / ".join("%s×%d" % (k, v) for k, v in sorted((sfxj.get("by_kind") or {}).items())))
    # P132：成本落一份到服务端账（logs/codev-cost.json），按"清晰度档|降噪档"分桶。
    # 页面表单的「比上次提交」原来只读浏览器 localStorage，换浏览器就丢——现在两份都读，
    # 服务端有同档记录就优先用它，没有才退回本机记忆。
    # P133：桶键再带「整片 / 试片」。1 秒试片与 15 秒整片挤在一个桶里，"比上次多几秒"
    # 就成了拿两种东西相减。`dur` 是探出来的真实成片时长，不是表上的 total。
    _cost_key = cost_bucket([edit["w"], edit["h"]], _dn_mode, dur)
    report = {
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "ok": True, "problems": [], "warnings": [],
        "info": {"lane": "codev", "shots": len(edit["shots"]),
                 "total_sec": total, "fps": edit["fps"],
                 "size": [edit["w"], edit["h"]],
                 "frames": fmeta.get("frames"),
                 "rendered": (fmeta.get("codev") or {}).get("static", {}).get("rendered"),
                 "copied": (fmeta.get("codev") or {}).get("static", {}).get("copied"),
                 "style": edit.get("style"),
                 # P128：4K 档编码时到底加没加降噪。体积是一个数，原因是另一个数——
                 # 只记体积的话，下次看见 81MB 又会以为是管线坏了。
                 # P129：`denoise_mode` 是"这一档选的是什么"（light / off），
                 # `denoise` 是"实际加进去的滤镜串"——1080 档两者分别是 off / None。
                 "denoise": (_dn.lstrip(",") or None),
                 "denoise_mode": _dn_mode,
                 # P91：试片要留两个数——这条多长、整段本来多长。
                 # 只写"3.0s"的话，日后看报告会以为表就值 3 秒。
                 "preview_sec": pv or None,
                 "preview_of": edit.get("preview_of"),
                 "final": mp4_name,
                 "audio": _audio_desc,
                 "voice": ({"n": vj.get("n"), "sec": vj.get("sec"),
                            "speech_sec": vj.get("speech_sec"),
                            "over_n": vj.get("over_n") or 0,
                            "trim_n": vj.get("trim_n") or 0,
                            "engine": vj.get("engine"), "name": vj.get("voice"),
                            "gen_ms": vj.get("gen_ms"),
                            "lines": [{"i": x.get("i"), "t0": x.get("t0"),
                                       "voice_sec": x.get("voice_sec"),
                                       "overrun_ms": x.get("overrun_ms"),
                                       "text": x.get("text")}
                                      for x in (vj.get("lines") or [])]}
                           if has_voice else None),
                 "voice_why": (None if has_voice else (voice_why or "没有可念的字")),
                 # P134：混音链自检的结论也进账。以前它只在 ctx.warnings 里留一句，
                 # 而警告是按时间排的、跟具体哪条片不绑定——列表行没法据此说
                 # "这条掉了旁白"。ok=False 时前端挂「纯配乐」胶囊，msg 进 title。
                 # P136：自检过了、旁白却没来，也是"纯配乐"的一种。P134 只把
                 # `ok=False` 当信号，于是"音色填错 / 引擎连不上 → 合成失败"这条路
                 # 在列表上一点痕迹都没有：片子看着正常，只是没人说话。
                 # 两件事分开记：`voice_lost` 只在"本该有人声却没成"时才非空。
                 "mix": {"ok": bool(_mix_ok), "msg": _mix_msg or "",
                         "voice_lost": _voice_lost},
                 "music": ({k: mj.get(k) for k in ("hits", "sec", "rms_db", "peak_db",
                                                   "bytes", "gen_ms", "root_hz", "seed",
                                                   "intensity", "hit_gain", "duck_db")}
                           if has_music else None),
                 "contact": ({"shots": cj.get("shots"), "cols": cj.get("cols"),
                              "rows": cj.get("rows"), "min_dist": cj.get("min_dist"),
                              "dupes": len(cj.get("dupes") or [])}
                             if cj else None)},
        "metrics": {"mp4_sec": round(dur, 3), "mp4_bytes": mp4.stat().st_size,
                    "final": mp4_name,
                    "cost_key": _cost_key,
                    # P132：这条片自己的上一版比对。stashed=False 时 why 说清为什么没得比；
                    # ssim=None 时 ssim_why 说清算没算成——两栏都不许留空冒充。
                    "prev": {"stashed": bool(_prev.get("stashed")),
                             "why": _prev.get("why") or "",
                             "bytes": _prev.get("bytes"),
                             "keep_sec": _prev.get("keep_sec"),
                             # P133：留档口径（off / 1h / manual）照实写。人填了 off 却还
                             # 在盘上看见一份对照片，那才是"设置了没生效"。
                             "keep_mode": _prev.get("keep_mode") or _pkm,
                             "ssim": _prev_ssim,
                             "ssim_why": _prev_why,
                             # P133：逐镜比。整片只说"掉了没有"，这一格说"掉在哪一镜"。
                             # 比不出来的镜 ssim 为 null，不拿整片那个数往下填。
                             "by_shot": _by_shot,
                             # P135：逐镜这一段用掉多少毫秒、比了几镜、全场几镜、
                             # 有没有因超预算提前停手。四格缺一，页面上那句话就说不全。
                             "by_shot_ms": _bs_td.get("ms"),
                             "by_shot_n": _bs_td.get("n"),
                             "by_shot_all": _bs_td.get("shots"),
                             "by_shot_degraded": bool(_bs_td.get("degraded")),
                             "by_shot_why": _bs_td.get("why") or "",
                             "worst": ({"i": _worst.get("i"), "ssim": _worst.get("ssim"),
                                        "t0": _worst.get("t0")} if _worst else None),
                             # P132 补：从别的任务目录复制过来的，得写清是哪条、什么时候，
                             # 这样"比的是同一条片子的上一次"和"比我自己的上一版"能分开看。
                             "from_job": _prev.get("from_job"),
                             "from_at": _prev.get("from_at"),
                             "same_run": _prev.get("same_run", True),
                             # P134：prev 这一格花掉多少盘。口径（留 30 天）说不了体积，
                             # 一份 4K 整片就是 6 MB 级——报出来，人才知道值不值。
                             "dir": (_prev.get("dir") or prev_dir_stat(final_dir)),
                             "trimmed": _prev.get("trimmed") or []}},
    }
    # P113：进度条是不是真的在动——C6 以前只验"时长对不对"，画面上没人管。
    # 代码生成支路的条不贴底、也不从第 0 列起（实测离底 53px、从第 92 列起），
    # 所以必须带 bar_zone 先定位再量；不定位的话结论是"底部没有进度条"（片子明明在动）。
    try:
        import check_talk
        _hm = check_talk.probe_hud_motion(mp4, total=dur, w=int(edit["w"]),
                                          h=int(edit["h"]), bar_zone=check_talk.HUD_ZONE_RATIO)
        _hp, _hw = check_talk.judge_hud(_hm)
        report["metrics"]["hud"] = {k: _hm.get(k) for k in
                                    ("verdict", "samples", "fps", "stride", "step_px",
                                     "width_first", "width_max", "width_last",
                                     "bar_full_px", "fill_pct", "rate_ratio",
                                     "max_jump_px", "max_jump_steps", "frozen",
                                     "frozen_pct", "frozen_cmp", "freeze_window",
                                     "frozen_max_pct", "frozen_thr_px",
                                     "quant_px", "back_steps", "params_line",
                                     "probe_widths", "bar_off", "bar_h", "bar_left",
                                     "bg", "hi", "thr", "contrast", "error", "sub_note")}
        # P114：面积法在这条片子上站不住时会自带一句"退回整数尺子"。它是尺子的说明，
        # 不是片子的毛病，所以只进 warnings，不进 problems。
        if _hm.get("sub_note"):
            _hw = list(_hw or []) + [_hm["sub_note"]]
        report["metrics"]["hud"]["problems"] = _hp
        report["metrics"]["hud"]["warnings"] = _hw
        report["problems"] += _hp
        report["warnings"] += _hw
        # 条判死（跳变/冻帧/没条）就是把"画面没在动"翻成未通过；旧片子不受影响——
        # 只有这一次跑到这里的产物才会带这个结论。
        report["ok"] = not report["problems"]
    except Exception as e:
        report["warnings"].append("进度条检测没跑成：%s" % e)
    # P113：响度也进 C6。以前只有口播支路量响度，代码生成的片子有配乐却没人量——
    # 一条 −20 LUFS 的片子照样算合格，直到人拿手机放出来才发现听不见。
    # 静音占位（anullsrc）时 loudnorm 报 -inf，probe_loudness 会落 None，不误报。
    try:
        import check_talk as _ct2
        _ld = _ct2.probe_loudness(mp4, target=(_lufs or -14.0), lo=-16.0, hi=-12.0)
        # P114：量完不对就当场回正。loudnorm 单遍是"边看边调"，实测会留 0.5–1 LU 的偏差
        # （这条拉到 I=−15 量出来是 −15.67，离合格下限只剩 0.33）。既然只差一个小数，
        # 就不重编码画面：`-c:v copy` + 一条 `volume` 增益，几秒钟的事，画质一分不掉。
        # 上限两道：不允许把真峰顶过 −1.5 dBTP，也不允许一次补超过 4 dB（差这么多说明
        # 素材本身有问题，硬拉只会把底噪一起抬起来，留给人看）。
        if _lufs and _ld.get("lufs") is not None:
            _now = float(_ld["lufs"])
            _tp0 = _ld.get("tp")
            _delta = _lufs - _now
            _dir = "up"
            if _delta >= 0:
                # 偏轻：往上补。两道闸：不许把真峰顶过 −1.5 dBTP，也不许一次补超过 4 dB
                # （差这么多说明素材本身有问题，硬拉只会把底噪一起抬起来，留给人看）。
                if isinstance(_tp0, (int, float)):
                    _delta = min(_delta, -1.5 - float(_tp0))
                _delta = min(_delta, 4.0)
            else:
                # P115：偏高就对称地压回来。以前这条路只补不压，超上限的片子只能报
                # 「偏响」交给人——可差 1–2 LU 明明能自己按回去。
                # 压的时候峰只会更低，不用再夹 TP；但一次最多压 3 dB：
                # 压得更狠说明素材录得太满，那是前面几步的事，不该在这一步硬按，
                # 否则底噪和房间感会一起翻上来。
                _dir = "down"
                _delta = max(_delta, -3.0)
            if abs(_delta) >= 0.3:
                _tmp = mp4.with_name(mp4.stem + ".fix" + mp4.suffix)
                _a2 = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                       "-i", str(mp4), "-map", "0:v:0", "-map", "0:a:0?",
                       "-c:v", "copy", "-af", "volume=%.2fdB" % _delta,
                       "-c:a", "aac", "-b:a", "160k", "-ar", "44100",
                       "-movflags", "+faststart", str(_tmp)]
                try:
                    ctx.run("C6 响度" + ("回正" if _dir == "up" else "回压"),
                            _a2, timeout=600, cwd=str(out))
                    if _tmp.is_file() and _tmp.stat().st_size > 10_000:
                        # 同目录 os.replace 是原子的；别先 unlink 再 replace（P96 踩过）
                        _tmp.replace(mp4)
                        _ld2 = _ct2.probe_loudness(mp4, target=_lufs,
                                                   lo=-16.0, hi=-12.0)
                        if _ld2 and _ld2.get("lufs") is not None:
                            _ld2["gain_db"] = round(_delta, 2)
                            _ld2["before"] = {"lufs": _now, "tp": _tp0}
                            _ld = _ld2
                            _fixd = {"gain_db": round(_delta, 2),
                                     "before_lufs": _now, "dir": _dir}
                            if _dir == "down":
                                _fixd["press_db"] = round(-_delta, 2)
                            report["metrics"]["loud_fix"] = _fixd
                    else:
                        report["warnings"].append(
                            "响度%s没产出可用文件（%.1f LU 偏差留着）"
                            % ("回正" if _dir == "up" else "回压", _delta))
                except Exception as e:
                    report["warnings"].append(
                        "响度%s失败：%s" % ("回正" if _dir == "up" else "回压",
                                           str(e)[:120]))
        if _ld:
            report["metrics"]["loud"] = _ld
            # 真峰单独一条：区间内的"响度合适"不代表没削波，平台二次压缩还会再顶一次。
            _tp = _ld.get("tp")
            if isinstance(_tp, (int, float)) and _tp > -1.0:
                report["warnings"].append(
                    "真峰 %.2f dBTP，超过 −1.0：上传平台二次压缩后容易削波，"
                    "配乐可以再降 1 dB" % _tp)
            if _ld.get("verdict") in ("quiet", "loud") and _ld.get("hint"):
                report["warnings"].append(_ld["hint"])
            report["ok"] = not report["problems"]
    except Exception as e:
        report["warnings"].append("响度没量成：%s" % e)
    # P159：成片体检——黑帧 / 静音段 / 音画时长差 / 低频长音。
    # 上面那一段响度只回答「够不够响」；这三件事回答「有没有画面、有没有声、
    # 声音是不是一直在嗡」。最后一条是用户原话报过的（「一直嗡嗡的」），
    # 判据是过零率而不是响度：一段和弦长音 RMS 够、起伏为零，只看响度永远合格。
    try:
        import mediacheck as _mc
        # P161：门限按片型取。试片（只渲前几秒）走 short 档——全片十来秒，
        # 用整片那把尺量它，静音 3 秒就等于占了三分之一，会天天报红。
        _mprof = "short" if edit.get("preview_sec") else "codev"
        _md = _mc.probe(mp4, with_hum=True)
        # P160：单镜过短从表上判（这一趟真渲的那张表），不是从帧数推
        try:
            _md["shots"] = _mc.probe_shots(edit.get("shots"), profile=_mprof)
        except Exception:
            pass
        _mcfg = _mc.load_cfg(profile=_mprof)
        _mv = _mc.judge(_md, want_voice=bool(has_voice), cfg=_mcfg, profile=_mprof)
        report["metrics"]["media"] = _md
        # 体检单开一份账（final_checks.json），可被"重新体检"单独刷新
        _mc.write_record(out, _md, _mv, _mcfg, profile=_mprof)
        for _x in _mv["problems"]:
            if _x not in report["problems"]:
                report["problems"].append(_x)
        for _x in _mv["warnings"]:
            if _x not in report["warnings"]:
                report["warnings"].append(_x)
        report["ok"] = not report["problems"]
    except Exception as e:          # noqa: BLE001 - 体检是收尾项，不该让出好的片报错
        report["warnings"].append("成片体检没跑成：%s" % str(e)[:120])
    publish.atomic_write_json(out / "codev_report.json", report)
    # P132：出片成功才记成本——失败的那趟没有"这一档多少秒"可言，记进去只会把
    # 平均值拉歪。写失败吞掉：记账不该让出好的片报错。
    try:
        _cr = cost_append(_cost_key, dur, mp4.stat().st_size / 1048576.0,
                          job=getattr(ctx, "job_id", "") or "",
                          # P136：逐镜比那一段的用时一起记，下一批的"建议值"就从这里取。
                          bs={"ms": _bs_td.get("ms"), "n": _bs_td.get("n"),
                              "all": _bs_td.get("shots")})
        # P137：没工作号的出片（离线 / 试片 / 测试跑）账被分到另一本去了。
        # 这件事必须说出来——不说，人下次看"这一档一般多少"变准了也不知道为什么，
        # 反过来某天发现"我刚出片怎么账里没这条"也会以为记账坏了。
        if isinstance(_cr, dict) and _cr.get("anon"):
            report["warnings"].append(
                "这一趟没有工作号（离线 / 试片 / 测试跑）：成本记进 logs/%s，"
                "没算进「这一档一般多少」" % (_cr.get("to") or "codev-cost-test.json"))
            publish.atomic_write_json(out / "codev_report.json", report)
    except Exception:
        pass
    # P116：这一趟跑完就把自己记进警告账，不再靠人记得去跑一遍脚本。
    # 失败一律吞掉——记账是收尾动作，不能因为它写不进去就让出好的片报错。
    try:
        import warn_history
        warn_history.append(None, out / "codev_report.json")
    except Exception:
        pass
    # P103：顺手落一份 CODEV.md 分层索引（卡片 / 概览 / 时间线 / 每镜）。
    # 失败不影响出片——索引是给人看的，片子才是产物。
    try:
        import codev_md
        # P113：附表行数按这条任务的配置设一次，再拼附表。不设的话附表永远按默认 6 行，
        # 表单里填的 10 就成了"填了没生效"——那正是 P89 在 codev_style 上踩过的坑。
        try:
            codev_md.set_sheet_rows(_cfg(ctx, "codev_sheet_rows", 6))
        except Exception:
            pass
        _body, _card = codev_md.build(out, edit)
        _p = out / "CODEV.md"
        _tmp = out / "CODEV.md.part"
        _tmp.write_text(_body, encoding="utf-8")
        _tmp.replace(_p)
        publish.atomic_write_json(out / "codev_md.json", {"card": _card, "file": "CODEV.md",
                                                          "bytes": len(_body.encode("utf-8"))})
    except Exception as e:
        ctx.warnings.append("C6 索引没生成：%s" % e)
    if st is not None and st.get("status") == "ok":
        st["stdout"] = ("%s（%.1f MB / %.2fs / %d 帧 / %s）%s"
                        % (mp4_name, mp4.stat().st_size / 1048576.0, dur,
                           fmeta.get("frames") or 0,
                           ("配乐 %d 卡点" % (mj.get("hits") or 0)) if has_music else "静音占位",
                           (" · 试片（整段 %.2fs）" % (edit.get("preview_of") or 0)) if pv else ""))
    ctx.notify()
