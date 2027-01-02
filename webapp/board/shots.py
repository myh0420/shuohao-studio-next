#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P186 从 board.py 拆出的镜头内容：清洗、fix_cut、H3 中文提示词、blocking 合并

拆出原因：board.py 到 2031 行、44 个函数，⑦ 分镜一步就横跨装配、洗提示词、校验、落盘四件事。
按函数级依赖图（0 个多节点强连通分量）切成 core / plan / shots / episodes / checks / report /
generate 七块，本文件是 shots 块。函数体与原文件逐字一致，只是搬了位置。

依赖 `core`。对外统一由 board.py 门面 re-export，`from board import xxx` 一行不用改。
"""

import json
import math as _math
import os
import re
import subprocess
import sys
import time
import uuid
import threading
from pathlib import Path

_WEBAPP_DIR = Path(__file__).resolve().parents[1]
if str(_WEBAPP_DIR) not in sys.path:
    sys.path.insert(0, str(_WEBAPP_DIR))

from app_state import NODE, PROJECT_ROOT, SCRIPTS_DIR, SKILLS_DIR, JOBS_DIR, CONFIG_FILE
# P5 增强名字解析检查发现：_generate_storyboard_agnes 的嵌套修复闭包会用到
# _llm_chat / _loads_llm，generate_videos_for_board 用 time.strftime 记步骤时间；
# P4 搬运时漏了这三个 import（只在特定分支运行时才 NameError）。
from text_utils import _loads_llm
from llm import _llm_chat, llm_concurrency, parallel_map
from qc_loop import parse_qc_results, pick_first_frame
from runlock import _safe_unlink

# grade_concat 在 scripts/ 下；server.py 启动时插过，独立 import 时这里补上。
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from job_runtime import (
    _PipelineCancelled, _check_cancelled, _current_job_id, _job_cancelled, run_checked,
    _beat_job,
)
from story_bible import build_bible, generic_look
from cast_anchor import looks_group as _looks_group_char
from grade_concat import _find_ffmpeg, _find_ffprobe, _grade_single_clip
# 引擎族判定：与 provider_gen 共用，确保提示词协议与底层引擎一致
from model_manifest import resolve_engine_family
# 告警 sidecar：报告页顶部的「执行告警」面板读它（run_warnings 零依赖）
from run_warnings import write_run_warnings
from upstream_health import write_upstream_health

from board_video import _wait_keyframe_async  # noqa: F401


from .core import (  # noqa: F401  P186 拆分后按依赖图引用
    CAMERA_MOVES_ZH,
    CUT_CONTINUITY_LINE,
    SHOT_SIZES_ZH,
    _BANNED_FOR_SHOT,
    _CAMERA_MOVES_JSCAM,
    _SHOT_SIZES,
    _STABILITY,
    _as_int_pair,
    _ep_no,
    _h3_time,
    _is_offscreen_line,
)

def _sanitize_shot_names(text, names):
    """把文本里的角色名替换为「人物N」占位符（干净格式，不含原名）。"""
    if not text or not names:
        return text
    # 按长度降序，避免长名前缀截断短名字
    subs = sorted([(nm, "人物N") for nm in names if nm], key=lambda x: -len(x[0]))
    for old, new in subs:
        text = text.replace(old, new)
    return text
def _sanitize_shot(shot, banned):
    s = shot or ''
    for rx in _BANNED_FOR_SHOT:
        s = rx.sub('', s)
    for name in banned:
        s = s.replace(name, '')
    return re.sub(r'\s+', ' ', s).strip()
def _fix_cut(cut, scene_chars, banned, scene_ctx=None, recipe_allow=None):
    size = cut.get('size')
    if size not in _SHOT_SIZES:
        size = 'medium'
    cam = cut.get('camera')
    if cam not in _CAMERA_MOVES_JSCAM:
        cam = 'Static Shot'
    chars = [c for c in (cut.get('characters') or []) if c in scene_chars]
    if not chars:
        chars = list(scene_chars[:3])
    frame = (cut.get('frame') or '').strip()
    zh = SHOT_SIZES_ZH[size]
    if zh not in frame:
        frame = (frame + f'（{zh}）') if frame else f'{zh}镜头'
    # 【场景锚】把 art.json 的场景名 + 视觉锚点钉进每一镜的 frame。
    # 不钉的话，同一座「演武台」在 10 个镜头里会长出 10 种样子——因为模型每镜都在即兴发挥，
    # 而 ④b 出的场景图以前根本没被任何下游消费，等于美术白花钱。
    if scene_ctx:
        _sname = (scene_ctx.get('name') or '').strip()
        _anchor = (scene_ctx.get('anchor') or '').strip()
        if _sname and _sname not in frame:
            frame = f'{_sname}：{frame}' if frame else _sname
        if _anchor and _anchor not in frame:
            frame = f'{frame}（环境锚点：{_anchor}）'
    shot = _sanitize_shot(cut.get('shot') or '', banned)
    if not shot or not re.search(r'[一-鿿]', shot):
        shot = f'{_CAMERA_MOVES_JSCAM[cam]}，画面缓缓推进。'
    stab = cut.get('stability')
    if stab not in _STABILITY:
        stab = 'stable'
    out = {
        'size': size, 'camera': cam, 'characters': chars,
        'frame': frame, 'shot': shot,
        'lens': (cut.get('lens') or '').strip() or '50mm 标准，中浅景深',
        'cameraPosition': (cut.get('cameraPosition') or '').strip() or '平视正面',
        'composition': (cut.get('composition') or '').strip() or '三分法',
        'eyeline': (cut.get('eyeline') or '').strip() or '对方面部',
        'focus': (cut.get('focus') or '').strip() or '锁定主体上半身',
        'stability': stab,
        'note': str(cut.get('note') or '').strip(),
    }
    # recipe 是可选字段：这里是白名单重建 cut，不显式透传的话 LLM 写的 id 会被抹掉。
    # recipe_allow 为空（功能关闭 / 卡库没装）时一个字都不写，旧产物零扰动。
    rid = str(cut.get('recipe') or '').strip()
    if recipe_allow and rid in recipe_allow:
        out['recipe'] = rid
    # 表演/情绪层（借鉴 omniailab-ai-director 的 ACTING/EMOTION 前置层）：
    # 白名单重建 cut 时必须透传，否则 ⑦ 只重切一集就把这两层抹掉，
    # 下游 agnes/seedance 提示词退回「只有动作、没有表演」。
    for k in ('acting', 'emotion'):
        v = _sanitize_shot(str(cut.get(k) or ''), banned).strip()
        if v:
            out[k] = v[:120]
    # P2 点名制：fix-roll-call 写在 cut 上的字段同样必须透传，否则单集重切会把
    # 出场点名/群演数量抹掉，validate 的三道门立刻重新挂红（老坑：_fix_cut 白名单）。
    for k in ('rollCall', 'extrasCount', 'extrasVariants', 'extras', 'extrasLabel', 'extrasWhere'):
        v = cut.get(k)
        if v is not None and v != '':
            out[k] = v
    return out
def _build_blocking(names):
    if not names:
        return '空镜，无人物走位。'
    if len(names) == 1:
        return f'{names[0]}居画面中央偏左，正面朝向镜头，身姿微侧。'
    if len(names) == 2:
        return f'{names[0]}居左、{names[1]}居右，相向而立，间距约一臂。'
    return f'{names[0]}居左、{names[1]}居右、{names[2]}立于二人之后，三人相向，构成三角站位。'
def _sanitize_blocking_for_h3(blocking, names):
    """进 h3Prompt 前把走位句里的角色名（含群演称呼）换成「人物 N」。
    H3 的 prompt-no-names 门判定台词之外的正文，staging 走位句常带真名，
    不脱敏会整段撞门。群演称呼不是 cast 名字，门查不到，一并脱敏。"""
    s = (blocking or "").strip()
    if not s:
        return s
    # 按长度降序排，避免长名字先被短名字截半（例如「玄衡叟」先于「玄衡」改）
    subs: list[tuple[str, str]] = []
    for i, nm in enumerate(names or [], start=1):
        if nm:
            subs.append((nm, f"人物 {i}"))
    if not subs:
        # cast 为空时兜底匹配常见群演称呼（逗号/括号之后才算独立词，防误伤地名）
        groups = ["执事长老", "执法长老", "夺念死士", "弟子们", "弟子", "侍卫",
                  "门人", "左右", "随从", "侍从", "众人"]
        seen = set()
        for g in groups:
            m = re.search(rf"{re.escape(g)}[,，、\s（(]", s)
            if m and g not in seen:
                seen.add(g)
                subs.append((g, "人物N"))
    # 稳定替换（不破坏原文标点间距）
    for old, new in subs:
        s = s.replace(old, new)
    return s
def _blocking_strangers(blocking, scene, cast_info):
    """走位句里出现「本场剧本 cast 之外」的角色名时返回该名字，否则返回空串。

    正常情况走位句由 staging 的 places（id→name）确定性拼出，只含本场 cast；
    出现外人就说明 staging/seed 的映射串了集（历史 bug：拿 sceneId 当全局键，
    每集都有 S01 → E01 套用了 E02 的走位句与角色）。这里做最后一道校验，
    宁可回落到「按本段出场角色重建」的模板，也不让错的人名流进提示词。
    """
    txt = str(blocking or '')
    if not txt or not isinstance(cast_info, dict):
        return ''
    allowed_ids = set(scene.get('characters') or [])
    allowed = {str((cast_info.get(c) or {}).get('name') or '') for c in allowed_ids}
    allowed.discard('')
    if not allowed:
        # 本场没有登记角色（空场 / 群戏 / cast 还没建）：无从判断谁该出场，不拦。
        return ''
    strangers = [str((info or {}).get('name') or '')
                 for info in cast_info.values()
                 if str((info or {}).get('name') or '')
                 and str(info.get('name')) not in allowed
                 and str(info.get('name')) in txt]
    if not strangers:
        return ''
    strangers.sort(key=len, reverse=True)   # 长名优先，避免短名子串误判
    return strangers[0]
def _merge_staging_blocking(sb, board, cast_info=None):
    """把 seed 阶段从 novel-staging 算好的开场走位句（board 里 episodes[].seedScenes[].blocking）
    并入「重解析剧本」的 sbep['scenes']，供 _assemble_episode 取用。

    ⚠ 主键必须是 (集, 场景序号)，不能只用 sceneId：sceneId 只是「本集第几个布景」，
    每集都会出现 S01，同一集里两场也可能都叫 S01。旧版 `mapping[sceneId] = blocking`
    会让后一集的走位句覆盖前一集——实测 E01 的走位句被 E02 覆盖，E01 凭空出现
    E02 才有的角色（执法长老被玄衡叟顶替），下游 ⑦ 切镜 / ⑨ 提示词跟着错。
    sceneId 仅在 (集, 序号) 都取不到时作回退。
    """
    if not isinstance(board, dict):
        return
    by_idx = {}
    by_id = {}
    for ep in board.get('episodes', []) or []:
        epno = _ep_no(ep.get('ep'))
        for _i, sc in enumerate(ep.get('seedScenes', []) or [], 1):
            blk = sc.get('blocking')
            if not blk:
                continue
            idx = sc.get('sceneIndex') if sc.get('sceneIndex') is not None else _i
            sid = sc.get('sceneId')
            if epno is not None:
                # 值里带上 sceneId：合并时若与剧本该场次的 sceneId 对不上，
                # 说明场景顺序漂移（staging 与剧本不是同一份场景表），宁可不套用。
                by_idx[(epno, _ep_no(idx) or idx)] = (sid, blk)
                if sid:
                    by_id.setdefault((epno, sid), blk)
            elif sid:
                # 老 board 没有 ep 字段：只能按 sceneId 兜底（首见优先，避免后写覆盖）
                by_id.setdefault((None, sid), blk)
    if not by_idx and not by_id:
        return []
    warnings = []
    for epno, sbep in sb.items():
        if not isinstance(sbep, dict):
            continue
        _ep = _ep_no(epno)
        for _i, sc in enumerate(sbep.get('scenes', []) or [], 1):
            idx = sc.get('sceneIndex') if sc.get('sceneIndex') is not None else _i
            sid = sc.get('sceneId')
            blk = ''
            hit = by_idx.get((_ep, idx)) if _ep is not None else None
            if hit:
                _sid, _blk = hit
                if not _sid or not sid or _sid == sid:
                    blk = _blk
                else:
                    warnings.append("E%s 第%s场 sceneId 与 staging 不一致（剧本 %s / 站位 %s），"
                                    "跳过该场走位句" % (_ep if _ep is not None else epno, idx, sid, _sid))
            if not blk and sid:
                blk = by_id.get((_ep, sid)) if _ep is not None else by_id.get((None, sid))
            if not blk:
                continue
            # 最后一道校验：走位句只允许出现本场剧本 cast 里的角色，否则不采用
            # （不采用 → 下游回落 _build_blocking(本段出场角色)，人名一定对）。
            bad = _blocking_strangers(blk, sc, cast_info)
            if bad:
                warnings.append("E%s 第%s场走位句含本场未出场角色「%s」，已改为按出场角色重建"
                                % (_ep if _ep is not None else epno, idx, bad))
                continue
            sc['blocking'] = blk
    return warnings
def _build_h3_zh(seg, line_beats, names=None):
    cuts = seg.get("cuts") or []
    n = len(cuts)
    starts = [0.0]
    for c in cuts:
        try:
            starts.append(starts[-1] + float(c.get("seconds", 3)))
        except Exception:
            starts.append(starts[-1] + 3.0)
    starts = starts[:-1]
    if n <= 1:
        align = "目标视频在 0.00 秒处完全参照图 1（来自镜头 1）。"
    else:
        parts = [f"图 {i+1}（来自镜头 {i+1}）对齐目标视频 {starts[i]:.2f} 秒处" for i in range(n)]
        align = "参考图与目标视频的对齐——" + "；".join(parts) + "。"
    blocks = []
    for i, c in enumerate(cuts):
        cam = CAMERA_MOVES_ZH.get(c.get("camera"), "固定")
        if i == 0:
            marker = "[镜头 1]"
        else:
            marker = f"[镜头 {i+1}] 于 {_h3_time(starts[i])}，"
        dlg = ""
        cue_hint = ""  # 画外音/电话那头的台词：提示视频模型画面人物唇形闭合
        frm, to = _as_int_pair(c.get("beats"))
        for entry in line_beats:
            bn, txt = entry[0], entry[1]
            sp = entry[2] if len(entry) > 2 else ""
            if frm <= bn <= to:
                dlg += f" <d>[Chinese] {txt}</d>"
                # 说话人不在画面里（画外音/电话）却让画面人物开口，口型就会
                # 和「按 script speaker 配音」对不上。规范写法：唇形完全闭合。
                # 标记放在 <d> 外，保证 finalize._dialogue_tags 抽出的仍是纯台词。
                if _is_offscreen_line(sp, c.get("characters")):
                    cue_hint += "；以画外音说，画面人物唇形完全闭合、嘴部不动"
        # shot 描述也脱敏，避免自由叙述段出现角色名
        shot_text = (c.get('shot') or '')
        if names:
            shot_text = _sanitize_shot_names(shot_text, names)
        blocks.append(f"{marker}{cam}，{shot_text}{cue_hint}{dlg}")
        if i > 0:
            blocks.append("【镜头连续性】" + CUT_CONTINUITY_LINE)
    desc = "\n".join(blocks)
    sound = (seg.get("soundscape") or "").strip() or "风声与远处雾气流动声"
    music = (seg.get("music") or "").strip() or "无"
    head = align
    blocking = (seg.get("blocking") or "").strip()
    if blocking:
        # 走位句（多来自 ⑥ staging）带真名，必须脱敏后再进 h3Prompt：
        # h3Prompt 有 prompt-no-names 门，名字进去就整段被拦。
        # board 段级的 blocking 字段仍保留真名（Seedance / roll-call 要用）。
        if names:
            blocking = _sanitize_blocking_for_h3(blocking, names)
        head += "\n\n【人物关系与构图逻辑】" + blocking
    return f"{head}\n\n整体视听描述：\n{desc}\n\n整体音景：{sound}\n\n非叙事配乐：{music}"
