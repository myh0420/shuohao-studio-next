#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""分镜域（P4 从 server.py 抽出，定义与原处逐字一致）：
⑦ 分镜切镜 / 调度与站位 / ⑨ 关键帧 / ⑨ 视频 / ⑧ 报告。

依赖方向：app_state + job_runtime + story_bible + cast_anchor + grade_concat
          → 本模块 → server。本模块不 import server，可独立 import 单测。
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

_WEBAPP_DIR = Path(__file__).parent.resolve()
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
_CAMERA_MOVES_JSCAM = {
    'Static Shot': '固定', 'Push In': '推', 'Pull Out': '拉', 'Pan Left': '左摇',
    'Pan Right': '右摇', 'Truck Left': '左移', 'Truck Right': '右移', 'Tilt Up': '仰摇',
    'Tilt Down': '俯摇', 'Pedestal Up': '升', 'Pedestal Down': '降', 'Arc Shot': '环绕',
    'Tracking Shot': '跟拍', 'Shake Slightly': '轻微晃动', 'Shake Strongly': '强烈晃动',
    'POV': '主观视角', 'Roll Clockwise': '顺旋', 'Roll Counterclockwise': '逆旋',
}


SHOT_SIZES_ZH = {
    'extreme-wide': '大远景', 'wide': '全景', 'medium': '中景',
    'close': '特写', 'extreme-close': '大特写',
}


_VIDEO_NO_REF_FAMILIES = {"minimax_h3", "comfyui_local"}


_BANNED_FOR_SHOT = [
    re.compile(r'\d+(?:\.\d+)?\s*(?:[–\-~至到]\s*\d+(?:\.\d+)?\s*)?秒|\d{1,2}:\d{2}'),
    re.compile(r'【镜头|镜头\s*\d'),
    re.compile(r'@\s*\[?图片|<Picture|\[Shot|<\/?d>'),
    re.compile(r'[{}<>（）]'),
]


_VIDEO_PROMPT_BY_FAMILY = {
    "agnes": "agnes",
    "media-gateway": "agnes",
    "ark": "seedance",
    "volc": "seedance",
    "seedance": "seedance",
    "minimax_h3": "h3",
}


_SB_MJS = SKILLS_DIR / "novel-storyboard" / "scripts" / "novel-storyboard.mjs"


_SHOT_SIZES = set(SHOT_SIZES_ZH.keys())


CUT_CONTINUITY_LINE = (
    "本镜延续上一镜的人物站位与朝向关系：人物彼此的相对方位、面向与所处空间位置保持不变；"
    "仅机位、景别、构图可按本镜设定改变，画面中的左右/前后/正侧随新机位重新排布，"
    "不得因此改动人物相互之间的站位与朝向。"
)


CAMERA_MOVES_ZH = {
    'Static Shot': '固定', 'Push In': '推', 'Pull Out': '拉', 'Zoom In': '变焦推',
    'Zoom Out': '变焦拉', 'Pan Left': '左摇', 'Pan Right': '右摇', 'Truck Left': '左移',
    'Truck Right': '右移', 'Tilt Up': '仰摇', 'Tilt Down': '俯摇', 'Pedestal Up': '升',
    'Pedestal Down': '降', 'Arc Shot': '环绕', 'Tracking Shot': '跟拍',
    'Shake Slightly': '轻微晃动', 'Shake Strongly': '强烈晃动', 'POV': '主观视角',
    'Roll Clockwise': '顺旋', 'Roll Counterclockwise': '逆旋',
}


_STABILITY = {'stable', 'slight-shake', 'handheld'}


def _staging_has_manual_placements(staging_file):
    """判断 staging.json 是否含用户手动摆位（places 里有 present 且 item 非空）。
    用于全量重跑时决定是否保留手动编辑、跳过 ⑤ 重新生成。"""
    try:
        d = json.loads(Path(staging_file).read_text(encoding="utf-8"))
    except Exception:
        return False
    scenes = d.get("scenes") if isinstance(d, dict) else None
    if scenes is None:
        scenes = d if isinstance(d, list) else []
    for sc in scenes:
        for p in (sc.get("places") or []):
            if p.get("present") and p.get("item"):
                return True
    return False


def _video_profile_family(profile_name, models_cfg=None):
    """解析 profile 的底层引擎族名，与 provider_gen 判引擎共用同一口径。

    优先读显式 provider；老 profile 没写 provider 时用 profile 名；自定义名两者
    都没有时按 video.model_id / api_base 关键词推断（如 my-h3 → minimax_h3）。
    判定逻辑在 scripts/model_manifest.py，board 与 provider_gen 都调它，避免
    「提示词选 A 协议、引擎却用 B 适配器」的漂移。
    """
    try:
        cfg = models_cfg if models_cfg is not None else json.loads(
            (PROJECT_ROOT / "config" / "models.json").read_text(encoding="utf-8"))
    except Exception:
        cfg = {}
    try:
        return resolve_engine_family(profile_name, cfg, kind="video")
    except Exception:
        return str(profile_name or "").strip().lower()


def _assign_seconds(n, T, dlg, hi=5, dialogue_ceiling=10):
    """返回 n 个整数秒数，总和尽量贴近目标 T；每个分镜秒数 ≥ 其覆盖台词所需秒数。

    - 纯画面分镜（无台词）：秒数锁定在 [2, hi]（hi 由用户「每段时长」决定，默认 5）。
    - 带台词的分镜：允许放宽到「能装下台词」的上限 = min(dialogue_ceiling, ceil(dlg+0.3))，
      这样 dialogue-fit 门天然成立（短剧里长台词单机位 6–10 秒是常态，不该被 2–5 秒硬压）。
    dialogue_ceiling 默认 10，是单条长台词镜头的上限（超过则视为脚本台词本身过长，交给门提示）。
    """
    lo = 2
    hi = max(lo + 1, int(hi))
    dialogue_ceiling = max(hi + 1, int(dialogue_ceiling))
    if n <= 0:
        return []
    T = max(n * lo, min(n * hi, int(round(T))))

    def _dlg(i):
        return (dlg[i] or 0) if i < len(dlg) else 0

    def _cap(i):
        # 该分镜的秒数上限：有长台词时放宽到能装下台词，否则守 hi
        d = _dlg(i)
        if d <= hi:
            return hi
        return min(dialogue_ceiling, _math.ceil(d + 0.3))

    # 先按台词需求给每个分镜一个下限（带长台词者放宽到能装下）
    vals = [max(lo, min(_cap(i), _math.ceil(_dlg(i) + 0.3))) for i in range(n)]
    s = sum(vals)
    # 目标秒数不得低于已分配的台词下限之和
    T = max(s, min(T, n * hi))
    rem = T - s
    i = 0
    guard = 0
    while rem != 0 and guard < 20000:
        guard += 1
        if rem > 0:
            if vals[i] < _cap(i):
                vals[i] += 1
                rem -= 1
            i = (i + 1) % n
        else:
            if vals[i] > lo:
                vals[i] -= 1
                rem += 1
            i = (i + 1) % n
    return vals


def _sanitize_shot_names(text, names):
    """把文本里的角色名替换为「人物N」占位符（干净格式，不含原名）。"""
    if not text or not names:
        return text
    # 按长度降序，避免长名前缀截断短名字
    subs = sorted([(nm, "人物N") for nm in names if nm], key=lambda x: -len(x[0]))
    for old, new in subs:
        text = text.replace(old, new)
    return text


def _roll_call_assign_enabled(cfg=None):
    """点名制修补开关：cfg.roll_call_assign > env SHUOHAO_ROLL_CALL_ASSIGN > 默认开。"""
    v = (cfg or {}).get("roll_call_assign", None)
    if v is None:
        v = os.environ.get("SHUOHAO_ROLL_CALL_ASSIGN", "1")
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() not in ("0", "false", "off", "no", "")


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


def _is_offscreen_line(speaker, on_screen_chars):
    """判断一句台词是否为「画面里的人没在说」：说话人不在画面角色里。

    - speaker 为空 → False（说不清，按画内处理，不误伤老 run）
    - VO / 画外 / 旁白等标记 → True
    - 有 speaker 但该镜头画面角色里没有这个人 → True（电话那头 / 画外音）
    - 画面角色信息缺失（空列表）→ False（没把握，保守不标）
    """
    sp = str(speaker or "").strip()
    if not sp:
        return False
    if sp.upper() in ("VO", "O.S", "OS") or any(
            k in sp for k in ("画外", "旁白", "心声", "画外音")):
        return True
    chars = {str(x).strip() for x in (on_screen_chars or []) if str(x).strip()}
    if not chars:
        return False
    return sp not in chars


def _shot_recipes_dir():
    if os.environ.get("SHUOHAO_SHOT_RECIPES", "1").strip().lower() in ("0", "false", "off"):
        return None
    raw = os.environ.get("SHUOHAO_SHOT_RECIPES_DIR") or str(
        SKILLS_DIR / "shot-recipes" / "references" / "cards")
    d = Path(raw)
    try:
        if d.is_dir() and any(d.glob("*.md")):
            return d
    except OSError:
        pass
    return None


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


def _shots_args():
    """给 novel-storyboard 命令追加 --shots <卡片目录>；卡库不可用则不追加。"""
    d = _shot_recipes_dir()
    return ["--shots", str(d)] if d else []


def _normalize_recipes(slots, cards_by_id, max_sec):
    """把 LLM 给的 recipe 建议收敛成「一定能过连排门」的引用。

    只改 sl['recipe']：无效 id 清空、跨场断开、超出卡片 cuts 区间的长 run 截断、
    会被 _group_segments 拆到不同段的 run 整组降级。分组逻辑本身不动——
    与其强行把段撑大违反 segment-cap 门，不如降级为不引用。
    """
    if not cards_by_id:
        for sl in slots:
            sl.pop('recipe', None)
        return
    for sl in slots:
        rid = str(sl.get('recipe') or '').strip()
        if rid in cards_by_id:
            sl['recipe'] = rid
        else:
            sl.pop('recipe', None)
    # 预演一次分组，记住每格会落进第几段；连排门是「段内连续同 id」判的
    gid = {}
    for gi, grp in enumerate(_group_segments(slots, max_sec=max_sec, max_cuts=5)):
        for sl in grp:
            gid[id(sl)] = gi
    i, n = 0, len(slots)
    while i < n:
        rid = slots[i].get('recipe') or ''
        if not rid:
            i += 1
            continue
        j = i
        while (j + 1 < n and slots[j + 1].get('recipe') == rid
               and slots[j + 1].get('sceneIndex') == slots[i].get('sceneIndex')):
            j += 1
        run = j - i + 1
        cuts = (cards_by_id.get(rid) or {}).get('cuts') or [1, 1]
        try:
            lo, hi = int(cuts[0]), int(cuts[1]) if len(cuts) > 1 else int(cuts[0])
        except (TypeError, ValueError, IndexError):
            lo, hi = 1, 1
        segs = {gid.get(id(slots[k])) for k in range(i, j + 1)}
        if run < lo or len(segs) > 1:
            # 连排不够格 / 跨段 → 整组降级，不伪造镜头
            for k in range(i, j + 1):
                slots[k].pop('recipe', None)
        elif run > hi:
            # creative[i % n_cr] 循环复用可能让一整集都挂同一张卡，截断到卡片上限
            for k in range(i + hi, j + 1):
                slots[k].pop('recipe', None)
        i = j + 1


def _h3_time(t):
    t = max(0.0, float(t))
    m = int(t // 60); s = int(t % 60); ms = int(round((t - int(t)) * 1000))
    return f"{m:02d}:{s:02d}.{ms:03d}"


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


def _group_segments(slots, max_sec=15, max_cuts=5):
    segs = []
    cur = []
    cur_sec = 0
    for c in slots:
        if cur and (cur_sec + c['seconds'] > max_sec or len(cur) >= max_cuts
                    or cur[0]['sceneIndex'] != c['sceneIndex']):
            segs.append(cur)
            cur = []
            cur_sec = 0
        cur.append(c)
        cur_sec += c['seconds']
    if cur:
        segs.append(cur)
    return segs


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


def _validate_board(board_file, script_file, outline_file, cast_file, recipe_cards_dir=None, cfg=None):
    """跑 novel-storyboard validate，返回违规列表（空=通过）。不传 --char-refs，
    以免尚未出齐圣经卡的角色造成假失败。装了 shot-recipes 卡库时自动挂 --shots，
    让配方门真检（没有配方引用的分镜只提示、不算失败）。
    recipe_cards_dir 非空时先在 validate 之前跑一次幂等修补：⑦ 只有「整批重切 3 轮」，
    配方门一挂就是三倍 LLM 成本，而重切并不保证修得好。挂点放在这里可同时覆盖
    「全量三轮重切」与「单集重切」两条路径。"""
    if recipe_cards_dir:
        fix_args = [NODE, str(_SB_MJS), "fix-recipes", str(board_file),
                    "--shots", str(recipe_cards_dir)]
        try:
            fr = run_checked(_current_job_id(), fix_args, timeout=120)
            if fr.returncode != 0:
                print("[配方修补] 失败（不阻断校验）：%s" % (fr.stderr or "")[:200], file=sys.stderr)
        except _PipelineCancelled:
            raise
        except Exception as e:
            print("[配方修补] 异常（不阻断校验）：%s" % e, file=sys.stderr)
    # P2 点名制（A10 模糊量词 / A11 群演数量 / 出场点名）三个门都带确定性修复端。
    # 与 fix-recipes 同构：validate 之前幂等写回，避免「诊断挂一片，整批重切三轮也修不好」。
    # 默认常开；cfg.roll_call_assign=0 / env SHUOHAO_ROLL_CALL_ASSIGN=0 可关掉（旧行为逐字一致）。
    if _roll_call_assign_enabled(cfg):
        rc_args = [NODE, str(_SB_MJS), "fix-roll-call", str(board_file)]
        if Path(cast_file).exists():
            rc_args += ["--cast", str(cast_file)]
        # 【根治站位】把 staging.json 的 places 一并透传给 roll-call.mjs，让它写入
        # cut.stagingPlaces（含真实 side/item/facing/posture），下游 agnes_keyframes
        # 读它渲染点名段；staging 缺失时不加参数、不动旧行为。
        # 位置从 board_file 反推 run 根目录：board 恒为 <run>/storyboard/board.json，
        # 所以 parent.parent 就是 run 目录。**不能引用调用方的 output_path** ——
        # _validate_board 的签名里没有这个参数，误用会直接 NameError 打断整条 ⑦。
        _sf = Path(board_file).resolve().parent.parent / "staging" / "staging.json"
        if _sf.exists():
            rc_args += ["--staging", str(_sf)]
        try:
            rr = run_checked(_current_job_id(), rc_args, timeout=120)
            if rr.returncode != 0:
                print("[点名制修补] 失败（不阻断校验）：%s" % (rr.stderr or "")[:200], file=sys.stderr)
        except _PipelineCancelled:
            raise
        except Exception as e:
            print("[点名制修补] 异常（不阻断校验）：%s" % e, file=sys.stderr)
    args = [NODE, str(SKILLS_DIR / "novel-storyboard" / "scripts" / "novel-storyboard.mjs"),
            "validate", str(board_file), "--script", str(script_file)] + _shots_args()
    # 三门只在生成链点名时真检；关掉时显式 --no-roll-call，避免 env 默认值把它偷偷打开
    args.append("--roll-call" if _roll_call_assign_enabled(cfg) else "--no-roll-call")
    if Path(outline_file).exists():
        args += ["--outline", str(outline_file)]
    if Path(cast_file).exists():
        args += ["--cast", str(cast_file)]
    try:
        r = run_checked(_current_job_id(), args, timeout=120)
    except Exception as e:
        return [f"validate 调用失败：{e}"]
    if r.returncode == 0:
        return []
    problems = []
    for line in r.stderr.splitlines():
        if line.startswith("  ") and line[2:].strip():
            problems.append(line[2:].strip())
    if not problems:
        for line in (r.stderr + r.stdout).splitlines():
            t = line.strip()
            if t and not t.startswith("✓") and "通过" not in t:
                problems.append(t)
    return problems


def _board_hard_check(board_file, script_file, cast_file, art_file, steps, _notify,
                      cfg=None, job_id=None, env=None):
    """分镜硬校验 + 单文件看板（skills/novel-storyboard/scripts/board.mjs）。

    四类**结构性**错误（重复镜号 / 缺失引用 / 时长合计 / 前后镜出入点）与 22 道
    质量门互补：那些门管「分镜内容合不合规范」，这四类一出现下游一定跑不对。
    同时产出 storyboard/board.html（单文件离线看板，左列时间码、右列双段提示词）。

    返回硬错误列表（空=通过）。看板本身失败不阻断 ⑦——看板是交付物，不是校验前提。
    """
    bm = SKILLS_DIR / "novel-storyboard" / "scripts" / "board.mjs"
    if not bm.exists():
        return []
    run_root = Path(board_file).resolve().parent.parent
    common = [str(board_file), "--script", str(script_file)]
    if cast_file and Path(cast_file).exists():
        common += ["--cast", str(cast_file)]
    if art_file and Path(art_file).exists():
        common += ["--art", str(art_file)]
    # 定妆图在 ⑦ 时通常还没出（⑧ 之后才有），所以只传 cast.json、不传 --cast-dir：
    # 那类「缺 front-full」的检查留给 ⑨ 真取图时再由本脚本手动跑。
    step = {"name": "⑦分镜硬校验", "status": "running"}
    steps.append(step)
    _notify()
    errors = []
    try:
        r = run_checked(job_id or _current_job_id(),
                        [NODE, str(bm), "check", *common, "--json"],
                        timeout=120, cwd=str(PROJECT_ROOT), env=env)
        if r.returncode not in (0, 1):
            step["status"] = "warn"
            step["stderr"] = "硬校验脚本执行失败（不阻断）：%s" % ((r.stderr or r.stdout or "")[:240])
            _notify()
            return []
        try:
            data = json.loads(r.stdout)
            errors = ["[%s] %s" % (e.get("code"), e.get("detail")) for e in (data.get("errors") or [])]
            stats = data.get("stats") or {}
        except Exception:
            stats = {}
    except _PipelineCancelled:
        raise
    except Exception as e:
        step["status"] = "warn"
        step["stderr"] = "硬校验异常（不阻断）：%s" % e
        _notify()
        return []

    if errors:
        step["status"] = "error"
        step["stderr"] = ("硬校验 %d 项未过：" % len(errors)) + "；".join(errors[:8])
    else:
        step["status"] = "ok"
        step["stdout"] = ("%s 集 / %s 段 / %s 镜 / %s 秒；四类硬校验全过"
                          % (stats.get("episodes", "?"), stats.get("segments", "?"),
                             stats.get("cuts", "?"), stats.get("seconds", "?")))
    _notify()

    # 看板：校验不过也照渲——正好把问题和分镜摆在一页里看
    html = run_root / "storyboard" / "board.html"
    try:
        rr = run_checked(job_id or _current_job_id(),
                         [NODE, str(bm), "render", *common,
                          "--frames", str(run_root / "frames"),
                          "--title", str((cfg or {}).get("title") or Path(board_file).stem)],
                         timeout=120, cwd=str(PROJECT_ROOT), env=env)
        if rr.returncode == 0 and html.exists():
            steps.append({"name": "⑦分镜看板", "status": "ok",
                          "stdout": "单文件离线看板：storyboard/board.html（逐镜时间码 + 首帧/运动提示词 + 一键复制）"})
        else:
            steps.append({"name": "⑦分镜看板", "status": "warn",
                          "stderr": "看板渲染失败（不阻断）：%s" % ((rr.stderr or rr.stdout or "")[:240])})
    except _PipelineCancelled:
        raise
    except Exception as e:
        steps.append({"name": "⑦分镜看板", "status": "warn", "stderr": "看板渲染异常（不阻断）：%s" % e})
    _notify()
    return errors


def render_board_html(run_root, title=None, job_id=None, env=None):
    """按需重渲 storyboard/board.html（不跑硬校验，只出看板）。

    用途：界面上「🖼 分镜看板」的兜底入口。老 run（看板功能上线前跑的）只有
    board.json、没有 board.html，点链接只会拿到 404；这里用同一份 board.mjs
    render 就地补出来，省得让用户自己开终端敲命令。

    返回 {"ok": bool, "path": str, "msg": str}。失败不抛，交给调用方提示。
    """
    run_root = Path(run_root)
    board_file = run_root / "storyboard" / "board.json"
    bm = SKILLS_DIR / "novel-storyboard" / "scripts" / "board.mjs"
    if not board_file.is_file():
        return {"ok": False, "path": "", "msg": "分镜 JSON 不存在（⑦ 还没跑过），无法生成看板"}
    if not bm.exists():
        return {"ok": False, "path": "", "msg": "看板脚本缺失：%s" % bm}
    script_file = run_root / "script" / "script.json"
    cast_file = run_root / "characters" / "cast.json"
    art_file = run_root / "art" / "art.json"
    # 标题：优先用小说名（outline.source）——按需渲的入口拿不到 ⑦ 那次的内存 cfg，
    # 若直接退化到 run 目录名，页面标题就变成「run-1797427721-5c72a912 · 分镜看板」，
    # 用户一眼分不清是哪部戏。交付规格里的 title 是同一来源的备份。
    if not title:
        for cand, key in ((run_root / "outline" / "outline.json", "source"),
                          (run_root / "storyboard" / "delivery-spec.json", "title")):
            try:
                title = (json.loads(cand.read_text(encoding="utf-8")) or {}).get(key) or ""
            except Exception:
                title = ""
            if title:
                break
    cmd = [NODE, str(bm), "render", str(board_file)]
    if script_file.is_file():
        cmd += ["--script", str(script_file)]
    if cast_file.is_file():
        cmd += ["--cast", str(cast_file)]
    if art_file.is_file():
        cmd += ["--art", str(art_file)]
    cmd += ["--frames", str(run_root / "frames"),
            "--title", str(title or run_root.name)]
    html = run_root / "storyboard" / "board.html"
    try:
        r = run_checked(job_id or _current_job_id(), cmd,
                        timeout=180, cwd=str(PROJECT_ROOT), env=env)
    except Exception as e:
        return {"ok": False, "path": "", "msg": "看板渲染异常：%s" % e}
    if r.returncode != 0 or not html.is_file():
        return {"ok": False, "path": "",
                "msg": "看板渲染失败：%s" % ((r.stderr or r.stdout or "")[:240])}
    return {"ok": True, "path": str(html), "msg": "已生成分镜看板"}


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


def _video_prompt_kind(family):
    return _VIDEO_PROMPT_BY_FAMILY.get(str(family or "").lower(), "agnes")


def _distribute_beats(B, n, beat_secs=None, dialogue_ceiling=10):
    """把 1..B 连续切成 n 段（每段 [from,to]，1-based，连号不漏）。

    beat_secs 可选：第 i 拍的台词秒数（非台词给 0）。给了之后，若按拍号均分
    出现「某段台词累计 > dialogue_ceiling」的超载段，就用 DP 在同样 n 段内
    重划分边界，最小化最大段台词负载——让长台词各自成镜，而不是被均分硬绑
    进同一 cut 触发 dialogue-fit 门失败（越过 ceiling 的 load 装不进任何镜头）。

    只在「有超载」时才重排：没有超载 / 没给 secs 时维持原均分，避免无谓改动
    每镜认领的拍号（那会连带改变 LLM 生成的画面/H3 提示词与拍子的对应）。
    """
    if n <= 0:
        return []
    if B <= 0:
        return []
    bounds = []
    for j in range(1, n + 1):
        start = (B * (j - 1)) // n + 1
        end = max(start, (B * j) // n)
        bounds.append([start, end])
    bounds[-1][1] = B
    bounds = [(a, b) for a, b in bounds]

    if not beat_secs or n >= B:
        return bounds
    secs = [float(beat_secs[i]) if i < len(beat_secs) and beat_secs[i] else 0.0 for i in range(B)]
    cap = max(1.0, float(dialogue_ceiling))
    prefix = [0.0] * (B + 1)
    for i in range(B):
        prefix[i + 1] = prefix[i] + secs[i]

    def _over(bds):
        return any(prefix[b] - prefix[a - 1] > cap + 1e-9 for a, b in bds)

    if not _over(bounds):
        return bounds

    # DP：dp[k][i] = 前 i 拍切成 k 段时的最小「最大段负载」；同时记录切点以便回溯。
    # 约束每段至少 1 拍（j 从 k-1 起、到 i-1 止），保证段数恰好 n、连号不漏。
    INF = float("inf")
    prev = [INF] * (B + 1)
    choice = [[0] * (B + 1) for _ in range(n + 1)]
    for i in range(1, B + 1):
        prev[i] = prefix[i]  # k=1：整段
    for k in range(2, n + 1):
        cur = [INF] * (B + 1)
        for i in range(k, B + 1):  # 前 i 拍切成 k 段，至少 k 拍
            best, best_j = INF, k - 1
            for j in range(k - 1, i):  # 末段 [j+1, i]，前 k-1 段占 [1, j]
                v = max(prev[j], prefix[i] - prefix[j])
                if v < best - 1e-9:
                    best, best_j = v, j
            cur[i] = best
            choice[k][i] = best_j
        prev = cur

    if prev[B] == INF or prev[B] > cap + 1e-9:
        # 即便最优切分也超 ceiling（例如单句台词本身就 > ceiling）→ 那是台词
        # 本身过长，交给 line-length / dialogue-fit 门提示，不在这里硬切。
        return bounds

    out = []
    i = B
    for k in range(n, 0, -1):
        j = choice[k][i] if k > 1 else 0
        out.append((j + 1, i))
        i = j
    out.reverse()
    return out


def _ep_cut_count(sbep, avg_sec=5):
    target = sbep['targetSeconds']
    # 每 cut 平均约 avg_sec 秒（由用户「每段时长」决定），据此推算切镜数
    N = max(1, round(target / max(2, avg_sec - 0.4)))
    if target:
        N = max(_math.ceil(target / max(5, avg_sec)), min(N, _math.floor(target / 2)))
    return N


def _build_blocking(names):
    if not names:
        return '空镜，无人物走位。'
    if len(names) == 1:
        return f'{names[0]}居画面中央偏左，正面朝向镜头，身姿微侧。'
    if len(names) == 2:
        return f'{names[0]}居左、{names[1]}居右，相向而立，间距约一臂。'
    return f'{names[0]}居左、{names[1]}居右、{names[2]}立于二人之后，三人相向，构成三角站位。'


def _recipe_index(cards_dir):
    """读卡库的紧凑索引（只含 kind: recipe）。由 node recipe-index 输出纯 JSON，
    卡解析只有 novel-storyboard.mjs 一份实现；读不到就返回空表，不阻断切镜。"""
    if not cards_dir:
        return []
    try:
        r = run_checked(_current_job_id(),
                        [NODE, str(_SB_MJS), "recipe-index", "--shots", str(cards_dir)],
                        timeout=60)
        if r.returncode != 0 or not (r.stdout or "").strip():
            return []
        data = json.loads(r.stdout)
        return [x for x in data if isinstance(x, dict) and x.get("id")] if isinstance(data, list) else []
    except _PipelineCancelled:
        raise
    except Exception as e:
        print("[配方索引] 读取失败（按未挂载处理）：%s" % e, file=sys.stderr)
        return []


def _line_chars(t):
    return len(re.sub(r'\s+', '', t or ''))


def _video_ref_capable(profile_name, family, models_cfg=None):
    """⑨ 首帧模式与 provider 能力对账：返回 (是否能用参考图, 原因)。
    与 provider_gen.VideoProvider.capability() 同一口径——不在这里另造规则。"""
    fam = str(family or "").lower()
    if fam not in _VIDEO_NO_REF_FAMILIES:
        return True, ""
    try:
        cfg = models_cfg if models_cfg is not None else json.loads(
            (PROJECT_ROOT / "config" / "models.json").read_text(encoding="utf-8"))
        v = ((cfg.get("profiles") or {}).get(profile_name) or {}).get("video") or {}
        if str(v.get("ref_field") or "").strip():
            return True, ""
    except Exception:
        pass
    return False, ("%s 默认不支持首帧参考图（ref_mode=none）；如需启用，"
                   "在 config/models.json 的 profile.video 里配置 ref_field" % (fam))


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


def _recipe_assign_enabled(cfg=None):
    v = (cfg or {}).get("recipe_assign", None)
    if v is None:
        v = os.environ.get("SHUOHAO_RECIPE_ASSIGN", "1")
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() not in ("0", "false", "off", "no", "")


def _ep_no(v):
    """把 1 / "1" / "E01" / "e1" 统一成 int；无法解析返回 None。"""
    if v is None:
        return None
    if isinstance(v, int):
        return v
    s = str(v).strip().lstrip("Ee")
    s = s.split("-")[0]
    return int(s) if s.isdigit() else None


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


def _render_run_reports(output_path, steps=None, tag="⑧报告", env=None, job_id=None):
    """渲染 run 目录的全部 HTML 报告（分镜/角色/美术/站位 + 汇总总报告）。

    落点约定（修复 2026-11-04「分镜页占用了根 report.html、汇总报告消失」）：
      - 根 report.html          = shuohao-report 合成的【汇总总报告】（大纲/角色/美术/剧本/分镜 五面板）
                                   前端「📄 打开报告」按钮即指向它。
      - storyboard/storyboard-report.html = 分镜独立报告（不再覆盖根 report.html）
      - characters/characters-report.html = 角色独立报告
      - art/art-report.html               = 美术独立报告
      - staging/staging-report.html       = 站位独立报告

    cwd=run 目录：报告里图片 src 写成相对 run 目录的路径，报告挪走才不断；
    各渲染器自带回落（frames/、frames/scenes/、cast/<角色>/ten-view 最新版本）。"""
    output_path = Path(output_path).resolve()
    board = output_path / "storyboard" / "board.json"
    script_json = output_path / "script" / "script.json"
    cast_json = output_path / "characters" / "cast.json"
    art_json = output_path / "art" / "art.json"
    staging_json = output_path / "staging" / "staging.json"
    outline_json = output_path / "outline" / "outline.json"
    qc_results_json = output_path / "qc-results.json"
    cast_dir = output_path / "cast"
    frames = output_path / "frames"
    episodes_json = frames / "episodes.json"
    jobs = []
    # 注意：各「独立报告」渲染器把 HTML 输出到 stdout，需要本函数写盘（write_stdout=True）；
    # 而 shuohao-report 的 report.mjs 自己把汇总 HTML 写到 --out 文件、stdout 仅打印进度日志，
    # 因此不能再用 r.stdout 覆盖它（否则会把 1MB 汇总报告覆盖成几行日志）。
    # job 三元组 = (args, 输出路径, 是否把 stdout 写入输出路径)
    # ① 分镜独立报告 → storyboard/ 子目录（归位，不再覆盖根 report.html）
    if board.exists() and script_json.exists():
        (output_path / "storyboard").mkdir(parents=True, exist_ok=True)
        args = [NODE, str(SKILLS_DIR / "novel-storyboard" / "scripts" / "novel-storyboard.mjs"),
                "render", str(board), "--script", str(script_json), "--html", "--frames", str(frames)] + _shots_args()
        # 与 ⑦ validate 同一个开关：否则报告里三门永远标「未检」，
        # 明明生成链已 fix-roll-call 写回并真检过（2026-11-28 用户实测反馈）。
        args += _render_roll_call_args()
        if cast_dir.exists():
            args += ["--char-refs", str(cast_dir)]
        jobs.append((args, output_path / "storyboard" / "storyboard-report.html", True))
    # ② 角色 / 美术 / 站位 独立报告 → 各自子目录
    if cast_json.exists():
        args = [NODE, str(SKILLS_DIR / "novel-characters" / "scripts" / "novel-characters.mjs"),
                "render", str(cast_json), "--html"]
        if cast_dir.exists():
            args += ["--char-refs", str(cast_dir)]
        # 渲染器把图路径算成相对 cast.json 所在目录，报告必须写在它旁边
        jobs.append((args, cast_json.parent / "characters-report.html", True))
    if art_json.exists():
        # 同上：图路径相对 art.json 所在目录。
        # 【必须带 --cast】否则 novel-art 的「提示词不含角色名」门永远拿不到角色名，
        # 报告里显示「未提供 cast.json，本门跳过（视为通过）」的假 ✓。
        _art_args = [NODE, str(SKILLS_DIR / "novel-art" / "scripts" / "novel-art.mjs"),
                     "render", str(art_json), "--html"]
        if cast_json.exists():
            _art_args += ["--cast", str(cast_json)]
        jobs.append((_art_args, art_json.parent / "art-report.html", True))
    if staging_json.exists():
        jobs.append(([NODE, str(SKILLS_DIR / "novel-staging" / "scripts" / "novel-staging.mjs"),
                      "render", str(staging_json), "--html"], output_path / "staging" / "staging-report.html", True))
    # 统一方位检视器（apps/canvas）：第⑧步静态产物，单文件全内联，双击即看、不依赖 8087。
    # 缺 staging.json 时渲染器自行降级为「无站位基准」简版，不猜坐标、不让整步报告失败。
    if board.exists():
        (output_path / "staging").mkdir(parents=True, exist_ok=True)
        jobs.append(([NODE, str(PROJECT_ROOT / "apps" / "canvas" / "render-orientation-report.mjs"),
                      str(output_path)], output_path / "staging" / "orientation-report.html", True))
    # ③ 汇总总报告 → 根 report.html（shuohao-report 把各段渲染合成单页，前端「打开报告」指向它）
    #    给了哪几段就出哪几个面板；缺某段不影响其它面板。SHUOHAO_SKILLS_DIR 必须指向项目 skills/。
    #    write_stdout=False：report.mjs 已自写 --out 文件，stdout 是进度日志，不能再覆盖。
    pane_args = [NODE, str(SKILLS_DIR / "shuohao-report" / "scripts" / "report.mjs"),
                 "--out", str(output_path / "report.html"), "--lang", "zh"]
    # 告警面板：把当前 steps 里的 warn/error/fail/timeout 落成 sidecar 交给报告渲染器。
    # 流水线运行时 _notify() 也在实时刷新这份文件，报告渲染后新产生的告警
    # 会在页面打开时被 fetch 覆盖（⑪合集 / ⑫成片 的告警就是这种）。
    _warn_file = write_run_warnings(output_path, steps)
    if _warn_file:
        pane_args += ["--warnings", str(_warn_file)]
    # P71 上游健康表：与告警 sidecar 同一个位置、同一个时机落盘。
    # 这样报告重渲染时顺手刷新"哪些上游被关过闸、省了多少次"，前端详情页也读它。
    try:
        write_upstream_health(output_path)
    except Exception:
        pass
    # P73：健康表也要进报告顶部。以前只有任务详情弹窗能看见"谁被关过闸"，
    # 而验收只看 report.html —— 报告全绿、实际撞了三次同因被跳过，这种情况得消掉。
    _health_file = output_path / "upstream_health.json"
    if _health_file.is_file():
        pane_args += ["--health", str(_health_file)]
    pane_present = False
    if outline_json.exists():
        pane_args += ["--outline", str(outline_json)]; pane_present = True
    if cast_json.exists():
        pane_args += ["--cast", str(cast_json)]; pane_present = True
    if art_json.exists():
        pane_args += ["--art", str(art_json)]; pane_present = True
    if script_json.exists():
        pane_args += ["--script", str(script_json)]; pane_present = True
    if staging_json.exists():
        pane_args += ["--staging", str(staging_json)]; pane_present = True
    if board.exists():
        pane_args += ["--storyboard", str(board)]; pane_present = True
    if episodes_json.exists():
        pane_args += ["--video", str(episodes_json)]; pane_present = True
    final_json = output_path / "final" / "episodes.json"
    if final_json.exists():
        pane_args += ["--final", str(final_json)]; pane_present = True
    # 画布连边写回的影响清单：有就挂（顶部常驻面板，提示哪些集要重拼/哪些段要重出）。
    # 清单由 /api/storyboard/save 落盘，/api/reconcat 处理后清空 action，重渲染即消失。
    impact_json = output_path / "storyboard" / "writeback-impact.json"
    if impact_json.exists():
        pane_args += ["--impact", str(impact_json)]
    # ⑩漂移检测面板：qc-results.json 在 run 根（不在 frames/），有就挂。
    # 过去这里漏传 --qc → 总报告永远没有 QC 面板，只有独立 qc-report.html。
    if qc_results_json.exists():
        pane_args += ["--qc", str(qc_results_json)]; pane_present = True
    if pane_present:
        jobs.append((pane_args, output_path / "report.html", False))
    env = env or os.environ.copy()
    env["SHUOHAO_SKILLS_DIR"] = str(SKILLS_DIR)
    for args, out, write_stdout in jobs:
        # 任务已停止就别再逐个渲染（一次 5 份报告，每份最多 300s）
        if _job_cancelled(job_id or _current_job_id()):
            return
        # 分镜报告落在 storyboard/ 子目录，而渲染器按 cwd 计算图片相对路径。
        # 若 cwd 用 run 根，src 会写成 frames/E01/...，浏览器却按
        # storyboard/frames/E01/... 解析 → 关键帧全断。汇总总报告自己会 rebase，不受影响。
        job_cwd = out.parent if out.name == "storyboard-report.html" else output_path
        try:
            r = run_checked(job_id, args, timeout=300,
                            cwd=str(job_cwd), env=env)
            if r.returncode == 0:
                if write_stdout:
                    # 渲染器把 HTML 输出到 stdout，由本函数落盘
                    out.write_text(r.stdout, encoding="utf-8")
                else:
                    # 汇总报告由 report.mjs 自写 --out；仅做存在性/非空校验，绝不回写 stdout
                    if not out.exists() or out.stat().st_size < 1024:
                        raise RuntimeError("汇总报告未生成或过小（可能 report.mjs 静默失败）")
                if steps is not None:
                    # 一个 job 一条、且带上产物名；以前五条全叫「⑧报告」，日志里看着像重复执行
                    steps.append({"name": f"{tag} · {out.name}", "status": "ok", "stdout": f"→ {out.name}"})
            elif steps is not None:
                steps.append({"name": f"{tag} · {out.name}", "status": "warn", "stderr": (r.stderr or "")[:300]})
        except _PipelineCancelled:
            raise
        except Exception as e:
            if steps is not None:
                steps.append({"name": f"{tag} · {out.name}", "status": "warn", "stderr": str(e)[:300]})


def _as_int_pair(v):
    try:
        return (int(v[0]), int(v[1]))
    except Exception:
        return (0, 0)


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


def _failed_eps_from_problems(problems, valid_eps):
    """从 validate 文本里点名失败集：E01 / E01-01#1 / 第 1 集 都认。

    解析不出来（如 validate 调用异常、全局门）时返回空集，调用方按全量重切兜底。
    """
    out = set()
    valid = {int(x) for x in (valid_eps or []) if str(x).isdigit()}
    for p in problems or []:
        s = str(p)
        for m in re.finditer(r'(?<![A-Za-z])E(\d{1,3})(?=[^0-9]|$)|第\s*(\d{1,3})\s*集', s):
            try:
                n = int(m.group(1) or m.group(2))
            except (TypeError, ValueError):
                continue
            if not valid or n in valid:
                out.add(n)
    return out


def _lock_delivery_spec(board, board_path, cfg, steps, _notify):
    """交付规格锁：⑦ 落盘时把「几集/几段/画幅/分辨率」钉住，⑫ 再拿实际成片对账。

    只锁不阻断：规格变了往往是用户主动改的，这里做的是「让变化可见」。
    """
    try:
        try:
            import delivery_spec as DS
        except ImportError:
            from webapp import delivery_spec as DS
        res = DS.lock(Path(board_path).parent, DS.spec_of(board, cfg))
        msg = DS.describe_lock(res)
        if not msg:
            return
        steps.append({"name": "⑦交付规格锁", "status": "ok" if res["state"] == "new" else "warn",
                      "stdout" if res["state"] == "new" else "stderr": msg})
    except Exception as e:
        steps.append({"name": "⑦交付规格锁", "status": "warn",
                      "stderr": "规格锁写入失败（不阻断）：%s" % e})
    _notify()


def _check_style_lock(board, board_path, cfg, steps, _notify, outline_file=None):
    """画风锁：题材/画风/画幅变了就告警，并给 ⑧ 留一条「旧资产失效」记录。

    只告警不删资产：改一下 look 试一版很常见，删了就白烧钱。真正强制重出由
    配置 style_lock_enforce 决定（⑧ 读 style-stale.json 决定加不加 --force）。
    """
    try:
        try:
            import style_lock as SL
        except ImportError:
            from webapp import style_lock as SL
        sb_dir = Path(board_path).parent
        genre = (cfg or {}).get("genre") or ""
        look = (cfg or {}).get("look") or ""
        # 题材以 outline.params 为准：⑦ 的设定锚（bible）就是从那里取的，
        # 只看 cfg 会把「任务级题材」和「默认题材」当成两次不同设定，误报画风失效。
        try:
            _op = (json.loads(Path(outline_file).read_text(encoding="utf-8"))
                   .get("params") or {}) if outline_file else {}
            genre = _op.get("genre") or genre
            look = _op.get("look") or look
        except Exception:
            pass
        aspect = board.get("aspectRatio") or (cfg or {}).get("aspect_ratio") or ""
        res = SL.check(sb_dir, SL.signature(genre, look, aspect), genre, look, aspect)
        if res["state"] == "same":
            return
        SL.record(sb_dir, res)
        if res["state"] == "new":
            steps.append({"name": "⑦风格锁", "status": "ok",
                          "stdout": "已锁定画风设定：%s / %s / %s" % (genre or "-", look or "-",
                                                                aspect or "-")})
        else:
            counts = SL.affected_assets(sb_dir.parent)
            steps.append({"name": "⑦风格锁", "status": "warn",
                          "stderr": SL.describe(res, counts)})
    except Exception as e:
        steps.append({"name": "⑦风格锁", "status": "warn",
                      "stderr": "画风锁检查失败（不阻断）：%s" % e})
    _notify()


def _record_change_set(board, board_path, prev_hashes, steps, _notify, label="⑦变更集"):
    """给刚写盘的 board 记一份段指纹与变更集（失败不阻断 ⑦）。

    prev_hashes 必须是「本轮开始前」的磁盘指纹：⑦ 内部会因重切重写多次 board，
    用写盘前的实时文件对比会把同一轮的重试算成改动。
    """
    try:
        try:
            from change_set import record, summarize
        except ImportError:
            from webapp.change_set import record, summarize
        diff = record(board, Path(board_path).parent, prev=prev_hashes)
        steps.append({"name": label, "status": "ok",
                      "stdout": summarize(diff)
                                + "（开 video_only_changed 时 ⑨ 只跑新增/改动段）"})
    except Exception as e:
        steps.append({"name": label, "status": "warn",
                      "stderr": "变更集统计失败（不阻断）：%s" % e})
    _notify()


def _generate_storyboard_agnes(script_file, outline_file, cast_file, art_file, board_file,
                               cfg, llm_spec, steps, _notify, seg_duration=10, only_ep=None,
                               bible=None):
    board_path = Path(board_file)
    if not board_path.exists():
        steps.append({"name": "⑦分镜(切镜)", "status": "skip", "stderr": "board.json 不存在（seed 失败）"})
        _notify(); return
    # 设定锚兜底：单集重跑等入口没传 bible 时按 cfg 现推一份，避免角色 look 变空串后模型乱画
    if not bible:
        try:
            _o = json.loads(Path(outline_file).read_text(encoding="utf-8"))
            _g = ((_o.get("params") or {}).get("genre") or cfg.get("genre") or "仙侠古风")
        except Exception:
            _g = cfg.get("genre") or "仙侠古风"
        bible = build_bible(genre=_g, look=cfg.get("look") or "")
    board = json.loads(board_path.read_text(encoding="utf-8"))
    # 本轮开始前的段指纹（变更集的基准）：必须在任何 board_path.write_text 之前取。
    try:
        try:
            from change_set import load_hashes as _load_hashes
        except ImportError:
            from webapp.change_set import load_hashes as _load_hashes
        prev_hashes = _load_hashes(board_path.parent)
    except Exception:
        prev_hashes = {}

    # 镜头配方（可选生产端）：配置页 recipe_assign 关掉、卡库没装、或索引读不到时
    # 下面四个入口全部走旧路径，行为零扰动。索引只含机器字段，卡片正文不进 prompt。
    cards_dir = _shot_recipes_dir() if _recipe_assign_enabled(cfg) else None
    recipe_idx = _recipe_index(cards_dir) if cards_dir else []
    recipe_cards = {c['id']: c for c in recipe_idx}
    fix_dir = cards_dir if recipe_idx else None

    cast_info = {}
    try:
        cd = json.loads(Path(cast_file).read_text(encoding="utf-8"))
        for c in cd.get("characters", []):
            look = ((c.get("persona", {}) or {}).get("appearance")
                    or (c.get("image", {}) or {}).get("prompt") or "")
            if not look.strip():
                # 空外貌 = 模型完全自由发挥（历史事故：分镜里人物造型跳变）
                look = generic_look(bible, c.get("name", ""))
            # 群体角色（宗门众弟子…）在分镜里必须是「多人」，不能写成单人特写；
            # 这类角色没有十视图参考图，靠这句话防止模型画成一个主角。
            if bool(c.get("isGroup")) or _looks_group_char(c.get("name") or ""):
                look = (look + "（群体角色：画面必须出现多名装束一致的成员，"
                               "不可画成单人特写或英雄式构图）").strip()
            cast_info[c.get("id")] = {"name": c.get("name", c.get("id")), "look": look}
    except Exception:
        pass

    art_info = {}
    try:
        ad = json.loads(Path(art_file).read_text(encoding="utf-8"))
        for sc in ad.get("scenes", []):
            lit = sc.get("lighting")
            if isinstance(lit, list):
                lit = lit[0] if lit else ""
            _anch = sc.get("anchors") or []
            if isinstance(_anch, str):
                _anch = [_anch]
            # 锚点只取前 3 条：太多会把提示词塞满，模型反而抓不住重点。
            # 锚点元素既可能是纯字符串，也可能是 {'name':..,'desc':..} dict（art 阶段产物）。
            # dict 必须渲染成自然语言（取 desc 优先、name 兜底），否则 str() 会把
            # "{'name': ...}" 这种 Python 字面量泄漏进提示词，模型无法据此摆站位。
            def _anchor_text(a):
                if isinstance(a, dict):
                    return str(a.get("desc") or a.get("name") or "").strip()
                return str(a).strip()
            _anchor = "、".join(_anchor_text(a) for a in _anch[:3] if _anchor_text(a))
            art_info[sc.get("id")] = {"name": sc.get("name", ""), "lighting": lit or "",
                                      "summary": sc.get("summary", ""), "anchor": _anchor}
    except Exception:
        pass

    banned = set()
    ep_warnings = {}
    try:
        od = json.loads(Path(outline_file).read_text(encoding="utf-8"))
        for c in od.get("characters", []):
            if c.get("name"):
                banned.add(c["name"])
            for a in c.get("aliases", []):
                banned.add(a)
        # 按集取出预警清单，供 _creative_prompt 注入切镜约束
        for e in od.get("episodes", []):
            if not isinstance(e, dict) or not isinstance(e.get("warnings"), list):
                continue
            try:
                ep_warnings[int(e.get("ep"))] = [str(w) for w in e["warnings"] if w]
            except (TypeError, ValueError):
                pass
    except Exception:
        pass
    for c in cast_info.values():
        banned.add(c["name"])

    line_beats = _script_line_beats(script_file)
    sb = _parse_script_beats(script_file)

    # 把 seed 阶段算好的 staging 开场走位句并入剧本场景，供切镜时取用
    _blk_warn = _merge_staging_blocking(sb, board, cast_info)
    if _blk_warn:
        steps.append({"name": "⑦走位(已纠正)", "status": "warn",
                      "stderr": "；".join(_blk_warn[:4])})
        _notify()

    if not llm_spec:
        steps.append({"name": "⑦分镜(切镜)", "status": "warn",
                      "stderr": "未配置对话模型（llm_profile），跳过切镜，board 仅有骨架"})
        _notify(); return
    if not board.get("episodes"):
        steps.append({"name": "⑦分镜(切镜)", "status": "warn", "stderr": "board 没有 episodes（seed 失败）"})
        _notify(); return

    def _warn_of(epno):
        try:
            return ep_warnings.get(int(epno)) or []
        except (TypeError, ValueError):
            return ep_warnings.get(epno) or []

    def _cut_episode(epno, sbep):
        """单集切镜 worker：只碰局部变量，返回 (segments, error)。

        并发下不能在这里 append steps / 调 _notify —— 那两个是主线程独占的
        共享状态；失败信息由主线程统一汇总成一条告警。
        """
        N = _ep_cut_count(sbep, avg_sec=seg_duration)
        prompt = _creative_prompt(epno, sbep["scenes"], N, cast_info, art_info,
                                  _warn_of(epno), recipe_index=recipe_idx)
        try:
            content = _llm_chat(prompt, cfg, llm_spec, max_tokens=12000, temperature=0.7, tries=3)
        except Exception as e:
            return None, f"E{epno:02d} LLM 调用失败：{e}"
        creative = _loads_llm(content)
        if isinstance(creative, dict):
            creative = creative.get("cuts") or creative.get("cuts_flat") or []
        if not isinstance(creative, list):
            creative = []
        return _assemble_episode(epno, sbep, creative, cast_info, line_beats, art_info, banned,
                                 seg_sec=seg_duration, recipe_cards=recipe_cards), ""

    last_problems = None

    # ── 单集重切模式（regen-episode）：只重切目标集，保留其他集的 segments ──
    if only_ep is not None:
        all_segments = {ep.get("ep"): ep.get("segments") or [] for ep in board.get("episodes") or []}
        target = next((e for e in board.get("episodes") or [] if e.get("ep") == only_ep), None)
        if target and sb.get(only_ep):
            segs, cut_err = _cut_episode(only_ep, sb[only_ep])
            if segs is not None:
                all_segments[only_ep] = segs
            else:
                steps.append({"name": f"⑦分镜(单集重切 E{only_ep:02d})", "status": "warn",
                              "stderr": cut_err or "LLM 切镜失败，保留原 segments"})
        else:
            steps.append({"name": f"⑦分镜(单集重切 E{only_ep:02d})", "status": "warn",
                          "stderr": "board 无该集或剧本无对应场景，跳过"})
        for ep in board.get("episodes") or []:
            ep["segments"] = all_segments.get(ep.get("ep"), ep.get("segments") or [])
        board["promptLang"] = "zh"
        _enrich_agnes_prompts(board, sb, cfg=cfg)
        board_path.write_text(json.dumps(board, ensure_ascii=False, indent=2), encoding="utf-8")
        _record_change_set(board, board_path, prev_hashes, steps, _notify,
                           label=f"⑦变更集(E{only_ep:02d})")
        _check_style_lock(board, board_path, cfg, steps, _notify, outline_file=outline_file)
        _lock_delivery_spec(board, board_path, cfg, steps, _notify)
        problems = _validate_board(board_file, script_file, outline_file, cast_file,
                                   recipe_cards_dir=fix_dir, cfg=cfg)
        _hard = _board_hard_check(board_file, script_file, cast_file, art_file,
                                  steps, _notify, cfg=cfg)
        if problems:
            steps.append({"name": f"⑦分镜(单集重切 E{only_ep:02d})", "status": "warn",
                          "stderr": "校验提示：" + "；".join(problems[:6])})
        elif _hard:
            steps.append({"name": f"⑦分镜(单集重切 E{only_ep:02d})", "status": "error",
                          "stderr": "硬校验未过：" + "；".join(_hard[:6])})
        else:
            n = len(all_segments.get(only_ep, []))
            steps.append({"name": f"⑦分镜(单集重切 E{only_ep:02d})", "status": "ok",
                          "stdout": f"已重切 E{only_ep:02d}，{n} 段"})
        _notify()
        return

    _conc = llm_concurrency(cfg)
    _all_ep_nos = []
    for _ep in board.get("episodes") or []:
        try:
            _all_ep_nos.append(int(_ep.get("ep")))
        except (TypeError, ValueError):
            continue
    retry_eps = None
    # 「重切失败集」的实时 running 行必须在本轮收尾时回翻状态。
    # 旧实现只 append running、收尾只写「第N轮」那条，running 原行永久留在 steps 里；
    # 前端 core.js 的 _jobProgressParts() 只看 steps 有没有 running、不看 job.status，
    # 于是任务已完成仍在列表/详情显示「正在执行」（2026-12-19 报障 run-1797644660-711a6773）。
    _open_rounds = []

    def _close_rounds(final, note=""):
        for _s in _open_rounds:
            if _s.get("status") == "running":
                _s["status"] = final
                if note and not _s.get("stderr"):
                    _s["stderr"] = note
                _s["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _open_rounds.clear()

    for attempt in range(3):
        # 各集切镜互不依赖（单集 prompt 只吃该集剧本场景 + 静态角色/美术字典），
        # 按 llm_concurrency 并发；结果按集号回填，与旧串行版本顺序一致。
        # 第 2/3 轮只重切 validate 点名的失败集；解析不出集号才退回全量重切。
        if attempt == 0:
            retry_eps = None
        else:
            retry_eps = _failed_eps_from_problems(last_problems or [], _all_ep_nos)
            if not retry_eps:
                steps.append({"name": "⑦分镜(切镜)", "status": "warn",
                              "stderr": "上一轮校验失败但无法定位失败集，退回全量重切"})
                _notify()
                retry_eps = None
            else:
                _round_st = {"name": "⑦分镜(切镜)", "status": "running",
                             "stdout": "只重切失败集：" + ", ".join(f"E{x:02d}" for x in sorted(retry_eps))}
                steps.append(_round_st)
                _open_rounds.append(_round_st)
                _notify()
        all_segments = {}
        todo = []
        for ep in board.get("episodes") or []:
            epno = ep.get("ep")
            all_segments[epno] = ep.get("segments") or []
            sbep = sb.get(epno)
            if sbep and (retry_eps is None or epno in retry_eps):
                todo.append((epno, sbep))
        results = parallel_map(todo, lambda pair: _cut_episode(pair[0], pair[1]), _conc)
        cut_errs = []
        for (epno, _sbep), r in zip(todo, results):
            if r is None:
                if retry_eps is None:
                    all_segments[epno] = None
                cut_errs.append(f"E{epno:02d} 并发调度异常")
            else:
                all_segments[epno] = r[0]
                if r[1]:
                    cut_errs.append(str(r[1])[:160])
        # 汇总告警只由主线程写 steps / 调 _notify（保留非目标集上一轮 segments）
        if cut_errs:
            steps.append({"name": "⑦分镜(切镜)", "status": "warn",
                          "stderr": "；".join(cut_errs[:4])})
            _notify()

        for ep in board.get("episodes") or []:
            ep["segments"] = all_segments.get(ep.get("ep"), ep.get("segments") or [])
        board["promptLang"] = "zh"
        _enrich_agnes_prompts(board, sb, cfg=cfg)
        board_path.write_text(json.dumps(board, ensure_ascii=False, indent=2), encoding="utf-8")
        _record_change_set(board, board_path, prev_hashes, steps, _notify)
        _check_style_lock(board, board_path, cfg, steps, _notify, outline_file=outline_file)
        _lock_delivery_spec(board, board_path, cfg, steps, _notify)

        problems = _validate_board(board_file, script_file, outline_file, cast_file,
                                   recipe_cards_dir=fix_dir, cfg=cfg)
        if not problems:
            # 四类结构性硬校验（重复镜号/缺失引用/时长合计/前后镜出入点）只在
            # 内容门全过之后跑：它查的是「JSON 结构对不对」，不是「这段该怎么切」。
            # 不过就整轮收口（error 状态 + 看板照渲），不再触发下一轮重切——
            # 结构错误重切也不一定修得好，且会把「只重切失败集」拖成全量重切。
            _hard = _board_hard_check(board_file, script_file, cast_file, art_file,
                                      steps, _notify, cfg=cfg)
            if not _hard:
                nseg = sum(len(e.get("segments") or []) for e in board.get("episodes") or [])
                ncut = sum(len(s.get("cuts", [])) for e in board.get("episodes") or [] for s in e.get("segments") or [])
                _close_rounds("ok", "本轮切镜成功，校验通过")
                steps.append({"name": "⑦分镜(切镜)", "status": "ok",
                              "stdout": f"切镜成功，{nseg} 段 / {ncut} 个分镜，校验通过"})
                _notify(); return
            _close_rounds("error", "本轮分镜硬校验未过，详见下一行")
            steps.append({"name": "⑦分镜(切镜)", "status": "error",
                          "stderr": f"分镜硬校验未过（{len(_hard)} 项），已保留本次结果供修："
                                    + "；".join(_hard[:6])})
            _notify(); return
        last_problems = problems
        # 本轮结束（还要继续重切）：先收掉本轮的 running 行，再进下一轮，
        # 否则每多跑一轮就多一条永久 running，前端会一直显示「正在执行」。
        _close_rounds("warn", "本轮校验未过，已进入下一轮重切")
        steps.append({"name": f"⑦分镜(切镜) 第{attempt + 1}轮", "status": "warn",
                      "stderr": "校验未完全通过：" + "；".join(last_problems[:6])})
        _notify()

    total_segs = sum(len(e.get("segments") or []) for e in board.get("episodes") or [])
    # 三轮都没走到上面的 return：这里兜底收掉可能残留的 running 行（异常/取消路径
    # 由接口层 _fix_zombie_steps 再兜一层，保证前端不会挂「正在执行」）。
    _close_rounds("warn", "已到重切上限，详见下方校验项")
    if total_segs:
        steps.append({"name": "⑦分镜(切镜)", "status": "ok",
                      "stderr": f"已生成 {total_segs} 段，但仍有 {len(last_problems or [])} 项校验未过（已尽力修正，render 继续）："
                                + "；".join((last_problems or [])[:6])})
    else:
        steps.append({"name": "⑦分镜(切镜)", "status": "warn", "stderr": "切镜失败：模型未产出 segments"})
    _notify()


def _generate_keyframes(board_file, cast_dir, scene_props_dir, frames_dir, cfg, agnes_pool, env, steps, _notify, only_eps=None, job_id=None):
    """关键帧生成（图片）：把 board.json 每个 cut 落成一张关键帧，供分镜/视频参考。

    独立于 ⑨ 视频：即使 skip_video_generation，关键帧仍生成（它们是图片，不是成片 mp4）。
    依赖：agnes 图片 key、cast/<角色>/asset.json（定妆图）、可选 scene-props（场景图，缺失则跳过）。
    """
    kf = SKILLS_DIR / "character-refs" / "scripts" / "agnes_keyframes.py"
    if not kf.exists():
        steps.append({"name": "⑧关键帧", "status": "skip", "stderr": "agnes_keyframes.py 不存在"})
        _notify()
        return
    frames_dir = Path(frames_dir)
    # 画风锁：⑦ 发现画风设定变了（style-stale.json 未处理）且 style_lock_enforce 打开时，
    # 给每集加 --force——否则脚本按「帧内容没变就 skip」复用旧画风的图，新设定永远进不来。
    _force_style = False
    try:
        try:
            import style_lock as _SL
        except ImportError:
            from webapp import style_lock as _SL
        _force_style = _SL.should_force(Path(board_file).parent, cfg)
    except Exception:
        _force_style = False
    _style_failed = False
    if _force_style:
        steps.append({"name": "⑧画风锁", "status": "warn",
                      "stderr": "画风设定已变：本次强制重出关键帧（style_lock_enforce）"})
        _notify()
    try:
        _b = json.loads(Path(board_file).read_text(encoding="utf-8"))
        eps = only_eps or [e.get("ep") for e in _b.get("episodes") or []]
    except Exception:
        return
    # 画幅：以 board.json 为准（⑦ 按本次口径切的分镜），缺省再退配置/16:9。
    # 关键帧尺寸必须跟分镜同口径——竖屏分镜若仍出 1280×720 关键帧，
    # ⑨ 视频会把横图塞进竖画幅，主体直接被裁掉两侧。
    try:
        import aspect_util as _AU
        _aspect = _AU.from_board(_b, _AU.norm((cfg or {}).get("aspect_ratio") or "16:9"))
        _kf_size = _AU.size_str(_aspect, (cfg or {}).get("default_resolution") or "720P")
    except Exception:
        _aspect, _kf_size = "16:9", "1280x720"
    for ep in eps:
        if not ep:
            continue
        _check_cancelled(job_id or _current_job_id(), f"⑧关键帧-E{ep}")
        outdir = frames_dir / f"E{int(ep):02d}"
        args = [sys.executable, str(kf),
                "--storyboard", str(board_file),
                "--refs", str(cast_dir),
                "--scenes", str(scene_props_dir),
                "--outdir", str(outdir),
                "--ep", str(ep),
                "--size", _kf_size,
                "--aspect", _aspect]
        if _force_style:
            args.append("--force")
        # 同一集内各 cut 互不依赖 → 并发出图。默认 4（脚本侧硬上限 8，网关有
        # queue_full / rate_limited 冷却），设 1 即回到逐张串行。可用配置
        # cfg.keyframe_concurrency 或环境变量 SHUOHAO_KEYFRAME_CONCURRENCY 调整。
        # 注意：脚本默认仍是 1，只有本调用侧显式传参才开启 —— 老版本 server 进程
        # 拉起的子进程不会突然改变行为，正在跑的任务零扰动。
        try:
            kf_conc = int(os.environ.get("SHUOHAO_KEYFRAME_CONCURRENCY")
                          or (cfg or {}).get("keyframe_concurrency") or 4)
        except (TypeError, ValueError):
            kf_conc = 4
        args += ["--concurrency", str(max(1, min(8, kf_conc)))]
        # 角色参考图来源开关：classic（旧行为，face-front/front-full）| tenview
        # （十视图派生的单人参考图，合并成 1 张、少传图防漂移）。
        # 优先级 cfg.keyframe_ref_source > env SHUOHAO_KEYFRAME_REF_SOURCE > 默认 classic。
        # 脚本默认仍是 classic，只有本调用侧显式传参才切换 → 老任务零扰动。
        try:
            _rf_src = str(os.environ.get("SHUOHAO_KEYFRAME_REF_SOURCE")
                          or (cfg or {}).get("keyframe_ref_source") or "classic").strip().lower()
        except Exception:
            _rf_src = "classic"
        if _rf_src not in ("classic", "tenview"):
            _rf_src = "classic"
        args += ["--ref-source", _rf_src]
        # 可选：把每镜头 task 记录写入 SQLite（供「重试失败」使用）。库不可用时自动跳过。
        if job_id:
            args += ["--jobdb", str(JOBS_DIR / "jobs.db"), "--job-id", str(job_id)]
        env["AGNES_API_KEY"] = agnes_pool.pick() if agnes_pool else (os.environ.get("AGNES_API_KEY") or "")
        # 异步兜底（P10 契约）：网关一张图 8~9 分钟，同步会超时断连、图白烧。
        # 传回调参数后超预算的帧由网关 202 + 回调直写目标 png；本集跑完在这里等收口，
        # 晚到的帧再跑一遍同一命令补缩略图/manifest（已存在的帧自动 skip，很便宜）。
        try:
            import img_cb
            _ka_args, _ka_dir = img_cb.cli_args_for(frames_dir.parent)
        except Exception:
            _ka_args, _ka_dir = [], None
        if _ka_args:
            args = args + _ka_args
        # 本集出图可能十几分钟（16 张 / 并发 4，单张 20~140s）。旧版把「⑧关键帧-E01」
        # 这一行**放到 run_checked 返回之后**才 append —— 整个出图期间步骤表里没有
        # 任何该步骤的记录，界面只剩上一行 ⑦，看着像「关键帧没有步骤信息、卡住了」
        # （2026-12-17 报障）。这里先挂 running 行，结束后就地翻状态，不新增重复行。
        _st_name = f"⑧关键帧-E{int(ep):02d}"
        _st = {"name": _st_name, "status": "running",
               "started_at": time.strftime("%Y-%m-%d %H:%M:%S")}
        steps.append(_st)
        _notify()
        try:
            r = run_checked(job_id, args, timeout=1800,
                            cwd=str(PROJECT_ROOT), env=env,
                            # 脚本逐张打 `[done/total]`，交给前端进度条 + ETA
                            progress_label=_st_name,
                            # 慢帧（网关排队可达数分钟）不该被固定 1800s 预算误杀
                            progress_idle_timeout=900)
            _st["status"] = "ok" if r.returncode == 0 else "warn"
            if r.returncode != 0:
                _style_failed = True
            _st["stdout"] = (r.stdout or "")[-600:]
            _st["stderr"] = (r.stderr or "")[-600:]
        except subprocess.TimeoutExpired:
            _st["status"] = "timeout"
            _st["stderr"] = "超过 1800s 未结束"
        except _PipelineCancelled:
            _st["status"] = "cancelled"
            _st["stderr"] = "任务已取消"
            _st["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            _notify()
            raise
        except Exception as e:
            _st["status"] = "error"
            _st["stderr"] = str(e)[:300]
        _st["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _notify()

        # ── 异步收口：等本集被 202 的帧落盘，再补一遍缩略图/manifest ──────────
        if _ka_dir is not None:
            _ep_pref = "E%02d-" % int(ep)
            _kf_match = lambda rec, p=_ep_pref: str(rec.get("asset_id") or "").startswith(p)
            if any(True for _r in img_cb.list_records(frames_dir.parent)
                   if _kf_match(_r) and _r.get("status") not in ("done", "failed")):
                _done_n, _left = _wait_keyframe_async(frames_dir, int(ep), 1800, steps, _notify, job_id)
                if _done_n:
                    # 晚到的帧：再跑一遍（已存在的 skip → 只补 thumb/manifest）
                    try:
                        # 补登记用强制同步：收口已结束，若再撞 202 就没人等第二轮回调了。
                        r2 = run_checked(job_id, args + ["--async-mode", "sync"],
                                         timeout=900, cwd=str(PROJECT_ROOT), env=env)
                        steps.append({"name": f"⑧关键帧-E{int(ep):02d}·补登记",
                                      "status": "ok" if r2.returncode == 0 else "warn",
                                      "stdout": (r2.stdout or "")[-600:]})
                    except Exception as e:
                        steps.append({"name": f"⑧关键帧-E{int(ep):02d}·补登记",
                                      "status": "warn", "stderr": str(e)[:200]})
                    _notify()

    # 强制重出全部成功才把失效记录标成已处理：中途失败时保留，下次 ⑧ 继续强制。
    if _force_style and not _style_failed:
        try:
            try:
                import style_lock as _SL2
            except ImportError:
                from webapp import style_lock as _SL2
            _SL2.mark_handled(Path(board_file).parent)
            steps.append({"name": "⑧画风锁", "status": "ok",
                          "stdout": "画风失效记录已处理，后续 ⑧ 恢复按帧内容复用"})
            _notify()
        except Exception:
            pass


def _render_roll_call_args(cfg=None):
    """报告渲染与 ⑦ validate 用同一套点名制开关（cfg > env > 默认开）。

    报告里三门过去一律显示「未提供 --roll-call，未检」：生成链 `_validate_board`
    明明挂了 `--roll-call` 且 fix-roll-call 已写回 cut，只有报告渲染这条路径漏传。
    board.py 不 import server（依赖方向约定），这里直接读 CONFIG_FILE 的
    roll_call_assign；读不到就退回 env/默认，与 `_roll_call_assign_enabled` 一致。
    """
    if cfg is None:
        try:
            cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            cfg = {}
    return ["--roll-call" if _roll_call_assign_enabled(cfg) else "--no-roll-call"]


