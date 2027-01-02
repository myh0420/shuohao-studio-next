#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P186 从 board.py 拆出的剧情装配：分集装配、剧创提示词、剧本 beat 解析与站位刷新

拆出原因：board.py 到 2031 行、44 个函数，⑦ 分镜一步就横跨装配、洗提示词、校验、落盘四件事。
按函数级依赖图（0 个多节点强连通分量）切成 core / plan / shots / episodes / checks / report /
generate 七块，本文件是 episodes 块。函数体与原文件逐字一致，只是搬了位置。

依赖 `core`、`plan`、`shots`。对外统一由 board.py 门面 re-export，`from board import xxx` 一行不用改。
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
    _ep_cut_count,
    _line_chars,
)
from .plan import (  # noqa: F401  P186 拆分后按依赖图引用
    _assign_seconds,
    _distribute_beats,
    _group_segments,
    _normalize_recipes,
)
from .shots import (  # noqa: F401  P186 拆分后按依赖图引用
    _build_blocking,
    _build_h3_zh,
    _fix_cut,
)

def _script_line_beats(script_file):
    """返回 {(ep, sceneIndex): [(beatNo, text, speaker), ...]}，用于 h3Prompt 的 <d> 块。

    speaker 必须带出来：画外音/电话那头的人台词若照样让画面人物开口，
    口型就会和配音对不上（配音按 script 的 speaker 取音色）。speaker 为空
    时仍返回空串，_build_h3_zh 按「说不清是谁 → 当画内」保守处理，零扰动。
    """
    try:
        s = json.loads(Path(script_file).read_text(encoding="utf-8"))
    except Exception:
        return {}
    out = {}
    for ep in s.get("episodes") or []:
        for i, sc in enumerate(ep.get("scenes", [])):
            lbs = []
            for j, b in enumerate(sc.get("flow", [])):
                if isinstance(b, dict) and isinstance(b.get("line"), str):
                    lbs.append((j + 1, b["line"], str(b.get("speaker") or "")))
            if lbs:
                out[(ep.get("ep"), i + 1)] = lbs
    return out
def _assemble_episode(epno, sbep, creative, cast_info, line_beats, art_info, banned, seg_sec=10,
                      recipe_cards=None):
    target = sbep['targetSeconds']
    scenes = sbep['scenes']
    total_beats = sum(len(s['beats']) for s in scenes) or 1
    # 单切（cut）长度上限锁定 2–5 秒（短剧注意力节奏），不再把「每段时长」当成单切长度；
    # 用户设定的「每段时长」只决定一个 segment（一次生成）的长度，段内自动切成多个 2–5 秒分镜。
    cut_target = max(2, min(int(seg_sec), 5))
    N = _ep_cut_count(sbep, avg_sec=cut_target)
    # 防御：cut 数不能多于拍数——否则 _distribute_beats 会把同一拍分给多个 cut，
    # 踩「节拍恰好一次、连续认领」门。每镜至少认领 1 拍，所以 N 上限 = 总拍数。
    # （真实剧本的拍数本就由 targetSeconds 决定，N 通常远小于总拍数；此上限只在
    #  拍数异常偏少时才生效，此时宁可少切几镜、把每镜秒数控制在 2–seg_sec s 内。）
    N = min(N, total_beats)
    # 每场分镜数（按拍数比例），至少 1，且不超过该场拍数
    scene_cuts = []
    assigned = 0
    for si, s in enumerate(scenes):
        cap = len(s['beats']) or 1
        if si == len(scenes) - 1:
            c = max(1, min(N - assigned, cap))
        else:
            c = max(1, min(round(N * len(s['beats']) / total_beats), cap))
            assigned += c
        scene_cuts.append(c)
    total_cuts = sum(scene_cuts)
    # 建槽（不含秒数）
    slots = []
    for si, s in enumerate(scenes):
        bnds = _distribute_beats(
            len(s['beats']), scene_cuts[si],
            beat_secs=[(b.get('seconds') if b.get('kind') == 'line' else 0) for b in s['beats']],
            dialogue_ceiling=10)
        for (frm, to) in bnds:
            dlg = sum(b['seconds'] for b in s['beats'][frm - 1:to] if b['kind'] == 'line')
            slots.append({'sceneIndex': s['sceneIndex'], 'sceneId': s['sceneId'],
                          'beats': [frm, to], 'dlg': dlg})
    secs = _assign_seconds(total_cuts, target, [sl['dlg'] for sl in slots], hi=cut_target)
    for i, sl in enumerate(slots):
        sl['seconds'] = secs[i]
    # 绑定 LLM 创意（按时间顺序 zip，不足则循环复用）
    n_cr = len(creative)
    for i, sl in enumerate(slots):
        cr = creative[i % n_cr] if n_cr else {}
        scene_chars = next((s['characters'] for s in scenes if s['sceneIndex'] == sl['sceneIndex']), [])
        sl.update(_fix_cut(cr, scene_chars, banned, art_info.get(sl['sceneId']),
                           recipe_allow=recipe_cards))
        # 同框 > 3 人自动补拆解说明（note）：模型漏给或 prompt 未要求时也能过质量门
        if len(sl.get('characters') or []) > 3 and not str(sl.get('note') or '').strip():
            _names = []
            for c in sl['characters']:
                ci = cast_info.get(c)
                _names.append((ci.get('name') if isinstance(ci, dict) else ci) or c)
            sl['note'] = '同框%d人拆解：%s，分组出镜、前后景错开避免同帧拥挤' % (len(_names), '、'.join(_names))
    # 配方引用收敛：只留一定能过连排门的。分组逻辑本身不动——跨段 / 格数不够
    # 的 run 整组降级为不引用，比撑大段长撞 segment-cap 门更稳。
    _normalize_recipes(slots, recipe_cards, max_sec=min(int(seg_sec), 15))
    # 分段：段长上限取「每段时长 × 1.5」，让一段可含 1–2 个分镜、又不会过长
    seg_groups = _group_segments(slots, max_sec=min(int(seg_sec), 15), max_cuts=5)
    segments = []
    seen_scenes = set()
    # 收集本集所有角色名（blocking 描述整场站位，可能涉及当前 segment 未出镜的角色）
    all_ep_names = list(dict.fromkeys(
        cast_info.get(c, {}).get('name', c)
        for s in scenes
        for c in (s.get('characters') or [])
        if cast_info.get(c)
    ))
    for gi, grp in enumerate(seg_groups):
        seg_id = f'E{epno:02d}-{gi + 1:02d}'
        scene_idx = grp[0]['sceneIndex']
        scene = next((s for s in scenes if s['sceneIndex'] == scene_idx), None)
        # segment 内出现的角色（用于点名/站位模板），和全场景所有角色（用于脱敏）分开
        seg_names = [cast_info.get(c, {}).get('name', c)
                     for c in dict.fromkeys(sum((g.get('characters', []) for g in grp), []))]
        # 开场走位：每场第一段用 staging 的走位句（若有），其余段落回落模板，
        # 避免把「开场站位」错配到中后段（staging 只描述开场）
        if scene_idx not in seen_scenes and scene and scene.get('blocking'):
            blocking = scene['blocking']
        else:
            blocking = _build_blocking(seg_names)
        seen_scenes.add(scene_idx)
        sound = '风声与衣料摩擦声，远处水声回荡'
        lb = line_beats.get((epno, scene_idx), [])
        # 脱敏用 ALL names（含本场 staging 里出现但本 segment cuts 里没出场的人物）
        h3 = _build_h3_zh({'cuts': grp, 'blocking': blocking,
                           'soundscape': sound, 'music': '无'}, lb,
                          names=all_ep_names)
        segments.append({'id': seg_id, 'sceneIndex': scene_idx,
                         'blocking': blocking, 'soundscape': sound, 'music': '无',
                         'h3Prompt': h3, 'cuts': grp})
    return segments
def _enrich_agnes_prompts(board, sb, cfg=None):
    """在 board.json 的每个 segment 上内联生成 Agnes 自然语言提示词（agnesPrompt），
    复用 scripts/convert-to-agnes.py 的转换逻辑，免去流水线之外再单独跑一次 CLI。

    cfg 里的 genre/look 必须传下去：视频 prompt 的风格前缀按题材生成，
    否则都市悬疑题材会被写死的「古装仙侠」前缀带偏（实测 83 段全变古装）。"""
    try:
        agn = None
        for cand in (SCRIPTS_DIR / "convert-to-agnes.py", SCRIPTS_DIR / "convert_to_agnes.py"):
            if cand.exists():
                import importlib.util
                spec = importlib.util.spec_from_file_location("convert_to_agnes", str(cand))
                agn = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(agn)
                break
        if agn is None:
            raise FileNotFoundError("scripts/convert-to-agnes.py 未找到")
        agnes_prompt_from_segment = agn.agnes_prompt_from_segment
        agnes_prompts_from_segment = getattr(agn, "agnes_prompts_from_segment", None)
        video_style_prefix = getattr(agn, "video_style_prefix", None)
        _c = cfg or {}
        # 与 pipeline.py 的题材解析同源：outline.params.genre > cfg.genre > 默认仙侠
        _genre = ((board.get("outline") or {}).get("params") or {}).get("genre") or _c.get("default_genre") or _c.get("genre") or ""
        _look = _c.get("look") or _c.get("default_look") or ""
        _style = video_style_prefix(
            _genre, _look,
            board.get("aspectRatio") or _c.get("aspect_ratio") or "16:9",
        ) if video_style_prefix else None
    except Exception as e:
        print(f"[agnes] 无法加载 convert-to-agnes：{e}", file=sys.stderr)
        return
    for ep in board.get("episodes") or []:
        sbep = sb.get(ep.get("ep"))
        scenes = sbep["scenes"] if isinstance(sbep, dict) else []
        for seg in ep.get("segments") or []:
            scene = None
            try:
                scene = scenes[seg.get("sceneIndex", 1) - 1]
            except Exception:
                scene = None
            try:
                seg["agnesPrompt"] = agnes_prompt_from_segment(seg, scene, style=_style)
                # 「编辑/延长/替换上一段」这类措辞会被上游判成 video edit/extend 任务，
                # 接着 duration / ratio 直接报错（2026-12-19 实测）。源头在 shot 正文，
                # 这里只报出命中位置、不改写文案（自动改写会把分镜师本意搞丢）。
                _fb = getattr(agn, "find_forbidden_edit_words", None)
                _hits = _fb(seg.get("agnesPrompt") or "") if _fb else []
                if _hits:
                    print("[agnes] 段 %s 提示词含禁用措辞「%s」，可能被上游判成视频编辑/延长任务"
                          % (seg.get("id"), "」「".join(_hits)), file=sys.stderr)
                # 双段提示词（借鉴 canvas-director 的「首帧/运动分开下单」）：
                # 首帧段只写第 0 秒静态画面，运动段只写这几秒怎么动。
                # ⑨ 有 keyframe 参考图时只发运动段（构图已由图锁住）；
                # 没图时回落整段 agnesPrompt。两条都落盘，看板与排障都能直接看。
                if agnes_prompts_from_segment:
                    _split = agnes_prompts_from_segment(seg, scene, style=_style)
                    seg["agnesFirstFramePrompt"] = _split.get("first_frame", "")
                    seg["agnesMotionPrompt"] = _split.get("motion", "")
            except Exception as e:
                print(f"[agnes] 段 {seg.get('id')} 转换失败：{e}", file=sys.stderr)
                seg["agnesPrompt"] = ""
                seg["agnesFirstFramePrompt"] = ""
                seg["agnesMotionPrompt"] = ""
def _refresh_board_blocking_from_staging(board_file, staging_file, script_file,
                                         outline_file, art_file, cast_file, env, steps, _notify):
    """用当前 staging.json 重算开场走位句，刷新 board.json 的 seedScenes.blocking，
    但保留已有 segments（供单集重跑使用，不影响其他集的成片结构）。"""
    import subprocess as _sp
    board_path = Path(board_file)
    # 固定临时名曾被同目录里并行的另一路流水线覆盖 / 提前 unlink；
    # 带上 job_id + 随机后缀后，各任务各用各的临时文件。
    tmp = board_path.parent / ("_reseed_tmp-%s-%s.json"
                               % (_current_job_id() or "cli", uuid.uuid4().hex[:6]))
    # 画幅跟已有 board 走：这里只是刷新走位句，若把 9:16 的看板重新 seed 成 16:9，
    # 后续 ⑧ 关键帧 / ⑨ 视频会按横屏重出，用户看到的画面会突然变宽。
    try:
        _prev = json.loads(board_path.read_text(encoding="utf-8"))
        _asp = _prev.get("aspectRatio") or "16:9"
    except Exception:
        _asp = "16:9"
    seed_args = ["node", str(SKILLS_DIR / "novel-storyboard" / "scripts" / "novel-storyboard.mjs"),
                 "seed", str(script_file), "--staging", str(staging_file), "--aspect", _asp,
                 "--outline", str(outline_file), "--art", str(art_file), "--cast", str(cast_file)]
    steps.append({"name": "⑦刷新走位", "status": "running"})
    _notify()
    try:
        r = run_checked(_current_job_id(), seed_args, timeout=300,
                        cwd=str(PROJECT_ROOT), env=env)
        if r.returncode != 0 or not r.stdout.strip():
            steps[-1]["status"] = "warn"
            steps[-1]["stderr"] = (r.stderr or r.stdout or "")[:300]
            _notify()
            return
        tmp.write_text(r.stdout, encoding="utf-8")
        real = json.loads(board_path.read_text(encoding="utf-8"))
        fresh = json.loads(tmp.read_text(encoding="utf-8"))
        fmap = {}
        for ep in fresh.get("episodes") or []:
            for _i, sc in enumerate(ep.get("seedScenes", []), 1):
                # 按 (ep, sceneIndex) 而非 (ep, sceneId) 建键：同集重复 sceneId（如五个 S03）时，
                # 每一场次各自保留自己的开场走位句，不再互相覆盖（旧键会只命中末场）。
                _key = (ep.get("ep"), sc.get("sceneIndex") if sc.get("sceneIndex") is not None else _i)
                fmap[_key] = sc.get("blocking")
        n = 0
        for ep in real.get("episodes") or []:
            for _i, sc in enumerate(ep.get("seedScenes", []), 1):
                _key = (ep.get("ep"), sc.get("sceneIndex") if sc.get("sceneIndex") is not None else _i)
                blk = fmap.get(_key)
                if blk:
                    sc["blocking"] = blk
                    n += 1
        board_path.write_text(json.dumps(real, ensure_ascii=False, indent=2), encoding="utf-8")
        _safe_unlink(tmp)
        steps[-1]["status"] = "ok"
        steps[-1]["stdout"] = f"已刷新 {n} 个场景的开场走位句"
    except Exception as e:
        steps[-1]["status"] = "error"
        steps[-1]["stderr"] = str(e)[:300]
    _notify()
def _parse_script_beats(script_file):
    """返回 {ep: {'targetSeconds':int, 'scenes':[{sceneIndex,sceneId,lighting,characters,props,beats:[{n,kind,seconds,text}]}]}}"""
    try:
        s = json.loads(Path(script_file).read_text(encoding='utf-8'))
    except Exception:
        return {}
    out = {}
    for ep in s.get('episodes', []):
        scenes = []
        for i, sc in enumerate(ep.get('scenes', [])):
            beats = []
            for j, b in enumerate(sc.get('flow', [])):
                if isinstance(b, dict) and isinstance(b.get('line'), str):
                    txt = b['line']
                    beats.append({'n': j + 1, 'kind': 'line', 'seconds': round(_line_chars(txt) / 4.5, 1), 'text': txt})
                else:
                    act = b.get('action') if isinstance(b, dict) else str(b)
                    beats.append({'n': j + 1, 'kind': 'action', 'seconds': 2.5, 'text': act})
            scenes.append({'sceneIndex': i + 1, 'sceneId': sc.get('sceneId'),
                           'lighting': sc.get('lighting', ''),
                           'characters': sc.get('characters', []) or [],
                           'props': sc.get('props', []) or [],
                           'beats': beats})
        out[ep.get('ep')] = {'targetSeconds': ep.get('targetSeconds') or 120, 'scenes': scenes}
    return out
def _creative_prompt(epno, scenes_ctx, N, cast_info, art_info, ep_warnings=None, recipe_index=None):
    p = []
    p.append(
        f'你是一名 AI 短剧分镜师。第 {epno} 集需要切成约 {N} 个分镜（cut）。请只输出一个 JSON 数组，'
        f'含恰好 {N} 个分镜对象（按剧本时间顺序，从开场到结尾），每个对象描述该分镜的创意内容。'
        '不要输出 segments、不要输出 beats、不要输出 seconds、不要解释、不要 markdown 代码块。\n')
    p.append(
        '每个分镜对象字段（严格如下）：\n'
        '- size: 英文枚举，从 [extreme-wide, wide, medium, close, extreme-close] 选一\n'
        '- camera: 英文枚举，从 [Static Shot, Push In, Pull Out, Pan Left, Pan Right, Truck Left, Truck Right, Tilt Up, Tilt Down, Pedestal Up, Pedestal Down, Arc Shot, Tracking Shot, Shake Slightly, Shake Strongly, POV, Roll Clockwise, Roll Counterclockwise] 选一\n'
        '- characters: 该分镜画内人物，用本场 C 编号数组（如 ["C01","C02"]），空镜给 []\n'
        '- frame: 分镜图提示词（中文，必含景别中文词：大远景/全景/中景/特写/大特写，以及【角色资料】里本剧角色的中文名），写构图、姿态、动作瞬间、光线氛围；不要重写外貌长相\n'
        '- shot: Seedance 镜头正文（中文，通用身份，用「一名短发男子」「一名戴帽女子」这类不带任何专属道具/外貌的指代，禁止写角色真名、禁止写秒数/时间、禁止写「镜头1」之类编号、禁止写 {} <> （）符号）\n'
        '- acting: 可见微表演（中文，≤60 字，按时间顺序写身体拍得到的细节：呼吸、眼神、手指、肩背、下颌、步伐、吞咽等；禁止只写「愤怒」「悲伤」这类情绪标签，禁止写角色真名）\n'
        '- emotion: 情绪因果（中文，≤40 字，写清「因为什么、此刻想达成什么」，例如「被当众定罪，想撑住最后体面」；禁止写角色真名）\n'
        '- lens: 焦距说明，如 \'50mm 标准，中浅景深\'\n'
        '- cameraPosition: 机位，如 \'C01+平视\'\n'
        '- composition: 构图，如 \'三分法\' / \'中心构图\' / \'对角线\' / \'对称\'\n'
        '- eyeline: 视线落点，如 \'对方面部\'\n'
        '- focus: 焦点，如 \'锁定 C01 上半身\'\n'
        '- stability: 稳定性枚举，从 [stable, slight-shake, handheld] 选一\n'
        '- note: 拆解说明（仅当 characters 超过 3 人时必填，其余留空字符串）：用一句话说明同框人物的前后景分组与出场顺序，例如「前排 C01 与 C02 对峙，后排 C03 隐于柱后，分组出镜」；≤3 人直接给空字符串 ""\n')
    if recipe_index:
        p.append('- recipe: 可空字符串。仅当这一镜确实按某张镜头配方卡构图时才填卡 id（必须从下方索引里选），'
                 '否则给空字符串 ""。填了 id 就必须在 frame 里原样写出该卡「必备」栏的全部中文短语。\n')
    # 【示例去小说化】旧版 few-shot 用某部样例小说的角色名与专属道具，
    # LLM 会照抄进分镜正文，进而污染出图与 ⑩ 漂移检测。一律换成中性占位。
    p.append('示例中的角色一律用【角色资料】里的真实中文名替换，切勿照抄任何示例人物或道具。\n')
    if recipe_index:
        # 只给机器字段：卡片正文带具体作品的人物 / 道具 / 示例帧，塞进 prompt
        # 会把刚清掉的「样例小说写死污染」原样请回来。
        p.append('\n【镜头配方卡索引（可选，只填 id）】')
        p.append('绝不引用卡片正文里的任何示例人物、道具或作品名；索引之外的 id 一律不填。')
        p.append('标了 2 格及以上的配方，必须让连续多个分镜填同一个 id；凑不够格数就整组别填。')
        for c in recipe_index:
            zh = '、'.join(str(x).strip() for x in (c.get('must_phrases_zh') or []) if str(x).strip())
            cuts = c.get('cuts') or [1, 1]
            try:
                lo, hi = int(cuts[0]), int(cuts[1]) if len(cuts) > 1 else int(cuts[0])
            except (TypeError, ValueError):
                lo, hi = 1, 1
            rng = ('%d–%d 格' % (lo, hi)) if hi != lo else ('%d 格' % lo)
            p.append('- %s｜%s｜%s｜必备：%s' % (c.get('id'), c.get('name') or c.get('id'), rng, zh or '（无）'))
    p.append(f'\n本集共 {N} 个分镜，请严格输出 {N} 个。\n')
    # 生成难点来自 outline.json 的 episodes[].warnings（由 novel-outline fix-warnings
    # 自动登记）。以前预警清单只出现在报告里、从不参与生成；这里把它变成切镜约束，
    # 让「已进预警清单」这件事真的对出图产生影响。
    if ep_warnings:
        _advice = {
            '人群': '群体场面必须多人分组出镜（前后景分层 / 错峰入场），不要写成单人英雄式特写；characters 超过 3 人时 note 必须给出拆解方案',
            '雨戏': '雨丝方向、湿度、发衣贴附与地面反光跨镜头保持一致，避免连续多个雨中特写',
            '手部特写': '手部/指尖动作单独给一个稳定特写镜头，frame 写清手型、持物与光线，不要和面部特写挤在同一镜',
            '肢体接触': '保持人物相对位置、遮挡关系与接触点跨镜头连贯，避免左右手与前后关系跳变',
        }
        p.append('【本集生成难点（预警清单已登记，切镜时逐条针对性规避）】')
        for w in ep_warnings:
            p.append(f'- {w}：{_advice.get(w, "按难点拆解镜头，避免高崩坏率的连续特写")}')
    p.append('【角色资料】')
    for cid, c in cast_info.items():
        p.append(f'- {cid} = {c["name"]}：{c["look"]}')
    p.append('\n【本集逐场底稿（按时间顺序，分镜请对应其覆盖的节拍）】')
    for sc in scenes_ctx:
        _sid = sc.get('sceneId')
        # 容错：模型可能把 S03 拆成 S03A..S03E 子场景，art.json 只按基础 id（S03）存美术设定。
        # 直接查找 miss 时回退到去掉末尾字母的基础 id，避免该场丢失光照/场景名锚点。
        art = (art_info.get(_sid)
               or (art_info.get(_sid[:-1]) if isinstance(_sid, str) and _sid[-1:].isalpha() else None)
               or {})
        p.append(f'\n场 {sc["sceneIndex"]}（{sc["sceneId"]}）光照：{sc["lighting"] or art.get("lighting","")}；'
                 f'场景：{art.get("name","")} {art.get("summary","")}')
        p.append(f'  本场人物：{sc["characters"]}；道具：{sc["props"]}')
        p.append(f'  节拍（{len(sc["beats"])} 拍）：')
        for b in sc['beats']:
            p.append(f'    [{b["n"]}] {b["kind"]}：{b["text"]}')
    p.append('\n只输出 JSON 数组，例：'
             '[{"size":"wide","camera":"Static Shot","characters":["C01"],'
             '"frame":"全景，本场主角立于崖边","shot":"一名短发男子缓步走向雾中",'
             '"acting":"男子喉结动了一下，视线先落在对方手上，再慢慢抬起","emotion":"被当众点破，想稳住表情",'
             '"lens":"35mm 广角","cameraPosition":"C01+平视","composition":"三分法",'
             '"eyeline":"前方雾气","focus":"锁定 C01 全身","stability":"stable"'
             + (',"recipe":""' if recipe_index else '') + '}, ...]')
    return '\n'.join(p)
