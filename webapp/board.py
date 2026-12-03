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
# 告警 sidecar：报告页顶部的「执行告警」面板读它（run_warnings 零依赖）
from run_warnings import write_run_warnings


# ── ⑨ 视频：模型族 → 提示词协议 / 参考图能力 ─────────────────────
# 历史上 ⑨ 无论 profile 是哪个引擎都发 agnesPrompt，把 h3Prompt / seedance.md
# 只当报告与导出产物。换模型却不换协议 = 用 Agnes 的自然语言喂 H3/Seedance，
# 两边的特有语法（<Picture k> 对齐 / 【镜头N】字段表）全用不上。
# 这里按 profile 的 provider 族选提示词源；agnes / media-gateway 保持原样零扰动。
_VIDEO_PROMPT_BY_FAMILY = {
    "agnes": "agnes",
    "media-gateway": "agnes",
    "ark": "seedance",
    "volc": "seedance",
    "seedance": "seedance",
    "minimax_h3": "h3",
}


def _video_profile_family(profile_name, models_cfg=None):
    """读 config/models.json 里 profile 的 provider 字段（引擎族名）。
    读不到时回落到 profile 名本身，行为与旧版一致。"""
    try:
        cfg = models_cfg if models_cfg is not None else json.loads(
            (PROJECT_ROOT / "config" / "models.json").read_text(encoding="utf-8"))
        p = (cfg.get("profiles") or {}).get(profile_name) or {}
        return str(p.get("provider") or profile_name or "").strip().lower()
    except Exception:
        return str(profile_name or "").strip().lower()


def _video_prompt_kind(family):
    return _VIDEO_PROMPT_BY_FAMILY.get(str(family or "").lower(), "agnes")


# 类级不支持参考图的引擎；profile.video.ref_field 显式配置时视为部署方已确证契约。
_VIDEO_NO_REF_FAMILIES = {"minimax_h3", "comfyui_local"}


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


# ──────────────────────────────────────────────────────────────
# ⑦ 分镜切镜：把 seed 骨架交给 LLM 切成 segments/cuts，
#    再确定性构造 h3Prompt（zh），跑 validate 反馈闭环。
# ──────────────────────────────────────────────────────────────
SHOT_SIZES_ZH = {
    'extreme-wide': '大远景', 'wide': '全景', 'medium': '中景',
    'close': '特写', 'extreme-close': '大特写',
}
CAMERA_MOVES_ZH = {
    'Static Shot': '固定', 'Push In': '推', 'Pull Out': '拉', 'Zoom In': '变焦推',
    'Zoom Out': '变焦拉', 'Pan Left': '左摇', 'Pan Right': '右摇', 'Truck Left': '左移',
    'Truck Right': '右移', 'Tilt Up': '仰摇', 'Tilt Down': '俯摇', 'Pedestal Up': '升',
    'Pedestal Down': '降', 'Arc Shot': '环绕', 'Tracking Shot': '跟拍',
    'Shake Slightly': '轻微晃动', 'Shake Strongly': '强烈晃动', 'POV': '主观视角',
    'Roll Clockwise': '顺旋', 'Roll Counterclockwise': '逆旋',
}


def _h3_time(t):
    t = max(0.0, float(t))
    m = int(t // 60); s = int(t % 60); ms = int(round((t - int(t)) * 1000))
    return f"{m:02d}:{s:02d}.{ms:03d}"


def _as_int_pair(v):
    try:
        return (int(v[0]), int(v[1]))
    except Exception:
        return (0, 0)


def _script_line_beats(script_file):
    """返回 {(ep, sceneIndex): [(beatNo, text), ...]} 的台词拍，用于 h3Prompt 的 <d> 块。"""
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
                    lbs.append((j + 1, b["line"]))
            if lbs:
                out[(ep.get("ep"), i + 1)] = lbs
    return out


# 同段相邻镜头的站位连贯约束：与 scripts/convert-to-agnes.py、
# skills/novel-storyboard/scripts/novel-storyboard.mjs 的同名常量保持一致
# （selftest_video_staging_continuity.py 锁定三者逐字相同）。
CUT_CONTINUITY_LINE = (
    "本镜延续上一镜的人物站位与朝向关系：人物彼此的相对方位、面向与所处空间位置保持不变；"
    "仅机位、景别、构图可按本镜设定改变，画面中的左右/前后/正侧随新机位重新排布，"
    "不得因此改动人物相互之间的站位与朝向。"
)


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
        frm, to = _as_int_pair(c.get("beats"))
        for (bn, txt) in line_beats:
            if frm <= bn <= to:
                dlg += f" <d>[Chinese] {txt}</d>"
        # shot 描述也脱敏，避免自由叙述段出现角色名
        shot_text = (c.get('shot') or '')
        if names:
            shot_text = _sanitize_shot_names(shot_text, names)
        blocks.append(f"{marker}{cam}，{shot_text}{dlg}")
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


def _sanitize_shot_names(text, names):
    """把文本里的角色名替换为「人物N」占位符（干净格式，不含原名）。"""
    if not text or not names:
        return text
    # 按长度降序，避免长名前缀截断短名字
    subs = sorted([(nm, f"人物N") for nm in names if nm], key=lambda x: -len(x[0]))
    for old, new in subs:
        text = text.replace(old, new)
    return text


# ── 镜头配方卡库（shot-recipes，可选上游）────────────────────────────
# 卡库装在 skills/shot-recipes/references/cards；装了就自动挂给 novel-storyboard
# 的 validate / render，让 shot-recipe 门从「未检」变成真检。没装时不挂，行为零扰动。
# 高级用法：SHUOHAO_SHOT_RECIPES_DIR 覆盖目录、SHUOHAO_SHOT_RECIPES=0 关闭挂载。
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


def _shots_args():
    """给 novel-storyboard 命令追加 --shots <卡片目录>；卡库不可用则不追加。"""
    d = _shot_recipes_dir()
    return ["--shots", str(d)] if d else []


# ── ⑦ 切镜按配方卡出分镜（生产端）──────────────────────────────────
# 门早在 novel-storyboard.mjs 里（id / 必备短语 / 多格连排），缺的只是「谁往
# cut 写 recipe」。这里做三件事：给 LLM 一张紧凑卡索引、把它的建议收敛成
# 一定能过门的引用、validate 前跑一次幂等修补。
# 开关：配置页 recipe_assign（默认 1）> env SHUOHAO_RECIPE_ASSIGN > 默认开。
# 关掉时下面四个入口全部零扰动：不注入、不透传、不编排、不修补。
_SB_MJS = SKILLS_DIR / "novel-storyboard" / "scripts" / "novel-storyboard.mjs"


def _recipe_assign_enabled(cfg=None):
    v = (cfg or {}).get("recipe_assign", None)
    if v is None:
        v = os.environ.get("SHUOHAO_RECIPE_ASSIGN", "1")
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() not in ("0", "false", "off", "no", "")


def _roll_call_assign_enabled(cfg=None):
    """点名制修补开关：cfg.roll_call_assign > env SHUOHAO_ROLL_CALL_ASSIGN > 默认开。"""
    v = (cfg or {}).get("roll_call_assign", None)
    if v is None:
        v = os.environ.get("SHUOHAO_ROLL_CALL_ASSIGN", "1")
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() not in ("0", "false", "off", "no", "")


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


# ──────────────────────────────────────────────────────────────
# ⑦ 分镜切镜（混合型）：LLM 只产出每镜「创意内容」平面数组，
#    结构（节拍全覆盖 / 时长 / 分段 / 段号 / 构图字段 / h3）由代码确定性重组。
# ──────────────────────────────────────────────────────────────
_SHOT_SIZES = set(SHOT_SIZES_ZH.keys())
_CAMERA_MOVES_JSCAM = {
    'Static Shot': '固定', 'Push In': '推', 'Pull Out': '拉', 'Pan Left': '左摇',
    'Pan Right': '右摇', 'Truck Left': '左移', 'Truck Right': '右移', 'Tilt Up': '仰摇',
    'Tilt Down': '俯摇', 'Pedestal Up': '升', 'Pedestal Down': '降', 'Arc Shot': '环绕',
    'Tracking Shot': '跟拍', 'Shake Slightly': '轻微晃动', 'Shake Strongly': '强烈晃动',
    'POV': '主观视角', 'Roll Clockwise': '顺旋', 'Roll Counterclockwise': '逆旋',
}
_STABILITY = {'stable', 'slight-shake', 'handheld'}
_BANNED_FOR_SHOT = [
    re.compile(r'\d+(?:\.\d+)?\s*(?:[–\-~至到]\s*\d+(?:\.\d+)?\s*)?秒|\d{1,2}:\d{2}'),
    re.compile(r'【镜头|镜头\s*\d'),
    re.compile(r'@\s*\[?图片|<Picture|\[Shot|<\/?d>'),
    re.compile(r'[{}<>（）]'),
]


def _line_chars(t):
    return len(re.sub(r'\s+', '', t or ''))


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


def _merge_staging_blocking(sb, board):
    """把 seed 阶段从 novel-staging 算好的开场走位句（board 里 episodes[].seedScenes[].blocking）
    按 sceneId 并入「重解析剧本」的 sbep['scenes']，供 _assemble_episode 取用。
    staging 没填（places 未定）或没有 --staging 时不动，后续回落 _build_blocking 模板。"""
    if not isinstance(board, dict):
        return
    mapping = {}
    for ep in board.get('episodes', []) or []:
        for sc in ep.get('seedScenes', []) or []:
            sid = sc.get('sceneId')
            blk = sc.get('blocking')
            if sid and blk:
                mapping[sid] = blk
    if not mapping:
        return
    for sbep in sb.values():
        if not isinstance(sbep, dict):
            continue
        for sc in sbep.get('scenes', []) or []:
            sid = sc.get('sceneId')
            if sid in mapping:
                sc['blocking'] = mapping[sid]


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
    seed_args = ["node", str(SKILLS_DIR / "novel-storyboard" / "scripts" / "novel-storyboard.mjs"),
                 "seed", str(script_file), "--staging", str(staging_file), "--aspect", "16:9",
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


def _ep_cut_count(sbep, avg_sec=5):
    target = sbep['targetSeconds']
    # 每 cut 平均约 avg_sec 秒（由用户「每段时长」决定），据此推算切镜数
    N = max(1, round(target / max(2, avg_sec - 0.4)))
    if target:
        N = max(_math.ceil(target / max(5, avg_sec)), min(N, _math.floor(target / 2)))
    return N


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
             '"lens":"35mm 广角","cameraPosition":"C01+平视","composition":"三分法",'
             '"eyeline":"前方雾气","focus":"锁定 C01 全身","stability":"stable"'
             + (',"recipe":""' if recipe_index else '') + '}, ...]')
    return '\n'.join(p)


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
        video_style_prefix = getattr(agn, "video_style_prefix", None)
        _c = cfg or {}
        # 与 pipeline.py 的题材解析同源：outline.params.genre > cfg.genre > 默认仙侠
        _genre = ((board.get("outline") or {}).get("params") or {}).get("genre") or _c.get("default_genre") or _c.get("genre") or ""
        _look = _c.get("look") or _c.get("default_look") or ""
        _style = video_style_prefix(_genre, _look) if video_style_prefix else None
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
            except Exception as e:
                print(f"[agnes] 段 {seg.get('id')} 转换失败：{e}", file=sys.stderr)
                seg["agnesPrompt"] = ""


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
    _merge_staging_blocking(sb, board)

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
        problems = _validate_board(board_file, script_file, outline_file, cast_file,
                                   recipe_cards_dir=fix_dir, cfg=cfg)
        if problems:
            steps.append({"name": f"⑦分镜(单集重切 E{only_ep:02d})", "status": "warn",
                          "stderr": "校验提示：" + "；".join(problems[:6])})
        else:
            n = len(all_segments.get(only_ep, []))
            steps.append({"name": f"⑦分镜(单集重切 E{only_ep:02d})", "status": "ok",
                          "stdout": f"已重切 E{only_ep:02d}，{n} 段"})
        _notify()
        return

    _conc = llm_concurrency(cfg)
    for attempt in range(3):
        all_segments = {}
        # 各集切镜互不依赖（单集 prompt 只吃该集剧本场景 + 静态角色/美术字典），
        # 按 llm_concurrency 并发；结果按集号回填，与旧串行版本顺序一致。
        # 外层这 3 轮 validate 重试保持不变：不过校验时整批重切。
        todo = []
        for ep in board.get("episodes") or []:
            epno = ep.get("ep")
            sbep = sb.get(epno)
            if not sbep:
                all_segments[epno] = ep.get("segments") or []
            else:
                todo.append((epno, sbep))
        results = parallel_map(todo, lambda pair: _cut_episode(pair[0], pair[1]), _conc)
        cut_errs = []
        for (epno, _sbep), r in zip(todo, results):
            if r is None:
                all_segments[epno] = None
                cut_errs.append(f"E{epno:02d} 并发调度异常")
            else:
                all_segments[epno] = r[0]
                if r[1]:
                    cut_errs.append(str(r[1])[:160])
        # 汇总告警只由主线程写 steps / 调 _notify
        if cut_errs:
            steps.append({"name": "⑦分镜(切镜)", "status": "warn",
                          "stderr": "；".join(cut_errs[:4])})
            _notify()

        for ep in board.get("episodes") or []:
            ep["segments"] = all_segments.get(ep.get("ep"), ep.get("segments") or [])
        board["promptLang"] = "zh"
        _enrich_agnes_prompts(board, sb, cfg=cfg)
        board_path.write_text(json.dumps(board, ensure_ascii=False, indent=2), encoding="utf-8")

        problems = _validate_board(board_file, script_file, outline_file, cast_file,
                                   recipe_cards_dir=fix_dir, cfg=cfg)
        if not problems:
            nseg = sum(len(e.get("segments") or []) for e in board.get("episodes") or [])
            ncut = sum(len(s.get("cuts", [])) for e in board.get("episodes") or [] for s in e.get("segments") or [])
            steps.append({"name": "⑦分镜(切镜)", "status": "ok",
                          "stdout": f"切镜成功，{nseg} 段 / {ncut} 个分镜，校验通过"})
            _notify(); return
        last_problems = problems
        steps.append({"name": f"⑦分镜(切镜) 第{attempt + 1}轮", "status": "warn",
                      "stderr": "校验未完全通过：" + "；".join(problems[:6])})
        _notify()

    total_segs = sum(len(e.get("segments") or []) for e in board.get("episodes") or [])
    if total_segs:
        steps.append({"name": "⑦分镜(切镜)", "status": "ok",
                      "stderr": f"已生成 {total_segs} 段，但仍有 {len(last_problems or [])} 项校验未过（已尽力修正，render 继续）："
                                + "；".join((last_problems or [])[:6])})
    else:
        steps.append({"name": "⑦分镜(切镜)", "status": "warn", "stderr": "切镜失败：模型未产出 segments"})
    _notify()

# ── ⑨ 视频失败调度（2026-11-26）────────────────────────────────────────────
# 旧策略「连败 5 段即熔断、余下段跳过」在上游队满/配额耗尽时会把本次任务
# 后面几十段全丢掉。改为：失败段重新入队，连败 5 段冷却 20 分钟再来一轮，
# 直到队列清空（用户要求「延迟 20 分钟再重试直到所有完成」）。
VIDEO_FAIL_STREAK = 5
VIDEO_COOLDOWN_SEC = 20 * 60
# 冷却轮数软上限：默认 12 轮 ≈ 4 小时。上游真挂了（额度耗尽/key 全失效）
# 时无限重试只会让任务永远 running；到点后停止重试已失败段，但**队列里
# 尚未尝试过的段仍各跑一次**，避免又变成「白丢后面 80 段」。
VIDEO_FAIL_MAX_ROUNDS = 12


def _video_max_rounds(cfg):
    """最大冷却轮数：cfg.video_fail_max_rounds 可覆盖；0 = 不设上限（一直重试）；
    非法/缺省回落 12。"""
    raw = (cfg or {}).get("video_fail_max_rounds", None)
    if raw is None or raw == "":
        return VIDEO_FAIL_MAX_ROUNDS
    try:
        n = int(raw)
        return n if n >= 0 else VIDEO_FAIL_MAX_ROUNDS
    except (TypeError, ValueError):
        return VIDEO_FAIL_MAX_ROUNDS


def _video_cooldown_sec(cfg):
    """冷却时长：cfg.video_fail_cooldown_sec 可覆盖；非法/<=0 回落 20 分钟。"""
    try:
        n = int((cfg or {}).get("video_fail_cooldown_sec") or 0)
        if n > 0:
            return n
    except (TypeError, ValueError):
        pass
    return VIDEO_COOLDOWN_SEC


def _video_retry_on_result(streak, threshold, ok):
    """纯函数：一段视频结束后的调度决策 → (new_streak, requeue, cooldown)。

    成功 → 连败清零、不再入队；失败 → 一定重新入队，连败到阈值时再清零并
    触发一次冷却。抽成纯函数是为了让这条链能脱离 8765 独立单测。
    """
    if ok:
        return 0, False, False
    n = int(streak) + 1
    if n >= int(threshold):
        return 0, True, True
    return n, True, False


def _video_cooldown(seconds, job_id, steps, _notify, *, reason="", pending=(),
                    round_no=1, tick=5, sleep_fn=None, beat_fn=None, cancel_fn=None):
    """连败后的冷却等待：分片 sleep + 心跳 + 取消检查 + 倒计时进度。

    看门狗 45min 无进度会杀任务，20 分钟冷却必须持续刷 last_update；
    用户点「停止」也必须几秒内生效，不能睡满 20 分钟才响应。
    sleep_fn / beat_fn / cancel_fn 仅供单测注入，生产走 time.sleep /
    _beat_job / _check_cancelled。
    """
    seconds = max(0, int(seconds or 0))
    tick = max(1, min(int(tick or 5), 30))
    _sleep = sleep_fn or time.sleep
    _beat = beat_fn or _beat_job
    _cancel = cancel_fn or (lambda jid, where: _check_cancelled(jid, where))
    _jid = job_id or _current_job_id()
    _names = "、".join(str(x) for x in list(pending)[:12])
    _suffix = ("：" + _names) if _names else ""
    _t0 = time.time()
    step = {
        "name": "⑨视频·冷却等待(第%d轮)" % int(round_no),
        "status": "running",
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "stdout": ("%s；%d 分钟后自动重试，共 %d 段待处理%s"
                   % (reason, int(seconds / 60), len(pending), _suffix)),
    }
    steps.append(step)
    try:
        _notify()
    except Exception:
        pass
    try:
        _next_ui = 0.0
        while True:
            _left = seconds - (time.time() - _t0)
            if _left <= 0:
                break
            _cancel(_jid, "⑨视频冷却等待")
            try:
                _beat(_jid)
            except Exception:
                pass
            _sleep(min(float(tick), float(_left)))
            if time.time() >= _next_ui:
                step["stdout"] = ("冷却中 %.1f/%.1f 分钟；%d 段待重试%s（点「停止」可立即中断）"
                                  % ((time.time() - _t0) / 60.0, seconds / 60.0,
                                     len(pending), _suffix))
                _next_ui = time.time() + 30
                try:
                    _notify()
                except Exception:
                    pass
        _cancel(_jid, "⑨视频冷却等待")
        step["status"] = "ok"
        # 结束态也要留着原因/段名 —— 前端只显示最终 stdout，覆盖掉就成了
        # 「冷却完了」却不知道刚才为什么失败、下一轮重试哪些段。
        step["stdout"] = ("%s；冷却 %.0f 分钟结束，开始第 %d 轮重试（%d 段待处理）%s"
                          % (reason, seconds / 60.0, int(round_no) + 1,
                             len(pending), _suffix))
    except _PipelineCancelled:
        step["status"] = "cancelled"
        step["stderr"] = "冷却期间收到停止信号"
        step["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        try:
            _notify()
        except Exception:
            pass
        raise
    step["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        _notify()
    except Exception:
        pass
    return True


def _merge_step_stdout(step, result_stdout, limit=2000):
    """把本次 stdout 并入 step，保留 rc=3 分支已写入的「已提交异步」说明。

    2026-11-27 实锤：原写法 `steps[-1]["stdout"] = steps[-1]["stdout"] or ...`
    在 rc!=3（正常出片 rc=0、或失败 rc=1）时，新建的 step 字典里根本没有
    `stdout` 键 → KeyError('stdout') → 被外层 except 吞成 status=error，步骤详情
    字面显示 `'stdout'`，⑨ 导出与全部同步视频段被误判失败（视频其实已出片）。
    用 .get() 读，键不存在时回落本次 stdout，两种退出码都不再抛。
    """
    return (step.get("stdout") or (result_stdout or "")[:limit])[:limit]


def list_board_seg_ids(board_file):
    """从 board.json 按 episode 顺序列出全部段 id（如 E01-01、E01-02）。
    纯函数、只读磁盘，供「只补未生成」与自测直接调用。读不到返回 []。"""
    try:
        data = json.loads(Path(board_file).read_text(encoding="utf-8"))
    except Exception:
        return []
    ids = []
    for ep in data.get("episodes") or []:
        for sg in ep.get("segments") or []:
            sid = str(sg.get("id") or "").strip()
            if sid and sid not in ids:
                ids.append(sid)
    return ids


def plan_missing_video_segs(board_file, frames_dir, min_bytes=1):
    """算出「还没生成成功」的视频段：board 里每个段对应 frames/<id>.mp4，
    文件不存在或小于 min_bytes 都算缺失。返回 (missing, existing) 两个有序列表。
    纯函数（只读磁盘），供 /api/regen-missing-videos 与自测共用。

    min_bytes 默认 1（空文件也算没生成）；判断口径与 ⑨ 主循环产出判据一致。
    """
    frames_dir = Path(frames_dir)
    missing, existing = [], []
    for sid in list_board_seg_ids(board_file):
        mp4 = frames_dir / (sid + ".mp4")
        try:
            ok = mp4.is_file() and mp4.stat().st_size >= min_bytes
        except OSError:
            ok = False
        (existing if ok else missing).append(sid)
    return missing, existing


def seg_ids_to_eps(seg_ids):
    """从段 id（如 E01-03、E12-01）提取集号列表（int，去重保序）；解析不出的忽略。
    用于「补缺失 / 单段重出」后只重拼受影响的集。纯函数，可直测。"""
    eps = []
    for sid in seg_ids or []:
        m = re.match(r"^E(\d+)-", str(sid))
        if m:
            ep = int(m.group(1))
            if ep not in eps:
                eps.append(ep)
    return eps


def generate_videos_for_board(board_file, frames_dir, script_file, cast_dir, cfg, vid_profile, env, steps, _notify, vid_fb="", only_eps=None, job_id=None, only_segs=None):
    """⑨ 视频生成：把 board 的 segments 导出 seedance manifest，再逐段出视频。
    only_eps 非空时只重出指定集的视频（用于单集重跑），其余集不动。
    only_segs 非空时只重出指定段 id（如 ['E01-01','E03-02']，用于「只补未生成」/
    单段重出），优先级高于 only_eps；两者都不传才全量。"""
    import subprocess as _sp
    # 单段硬超时 vs provider 内部预算：预算留 60s 余量给进程启动/写盘，
    # provider_gen 会在预算内自行收尾并把机会让给备用模型，硬超时只作兜底。
    VIDEO_SEG_TIMEOUT = 300
    VIDEO_MAX_WAIT = 240
    # 上游配额耗尽时「90 段串行逐段空等」曾白烧约 100 分钟、产出 0 个 mp4。
    # 2026-11-26 起不再熔断跳过：失败段重排队，连败 5 段冷却 20 分钟再重试，
    # 直到队列清空。冷却时长可由 cfg.video_fail_cooldown_sec 覆盖，随时可点停止。
    frames_dir = Path(frames_dir)
    frames_dir.mkdir(parents=True, exist_ok=True)
    if cfg.get("skip_video_generation", False):
        return

    # ⑨ 视频异步（与 ④b/⑧ 同一套 P10 回调）：启用后每段「提交即释放」，网关出完直接
    # POST 回调写 frames/<seg>.mp4；不再用一条连接死等 5~10 分钟被自己的预算/看门狗切断。
    # 取不到 key 或 SHUOHAO_IMG_ASYNC=0 时参数为空 → provider_gen 走原来那条轮询路，
    # payload 与行为逐字不变（本地 ComfyUI / 直连 agnes 等不支持回调的引擎会自然跳过）。
    _async_args = []
    _submit_mode = str(cfg.get("video_submit_mode") or "auto").lower()
    if _submit_mode not in ("auto", "sync", "async"):
        _submit_mode = "auto"
    # B：异步最大在途窗口（0=不限，保持现状「全提完再统一 settle」）。
    # 仅异步提交路径（段 rc=3）会用；同步/直连本来就一段一段提，自动忽略。
    try:
        _inflight_limit = int(cfg.get("video_max_inflight") or 0)
    except (TypeError, ValueError):
        _inflight_limit = 0
    if _inflight_limit < 0:
        _inflight_limit = 0
    try:
        import img_cb as _img_cb
        _ca, _async_dir = _img_cb.cli_args_for(frames_dir.parent)
        if _ca:
            # 有网关回调可用。auto/async 走「提交即释放、等推送落盘」；
            # sync 走「一段出完再提交下一段」的原同步串行（不附加回调参数，
            # provider_gen 便回到原地轮询出片的旧行为）。
            if _submit_mode == "sync":
                _async_args = []
                steps.append({"name": "⑨视频提交模式", "status": "ok",
                              "stdout": "video_submit_mode=sync：强制同步串行（一段出完再提交下一段）；"
                                         "尾帧续接可用"})
                _notify()
            else:
                _async_args = list(_ca) + ["--async-mode", "async"]
                _tag = "强制多线程异步" if _submit_mode == "async" else "自动（配了回调→异步提交）"
                steps.append({"name": "⑨视频提交模式", "status": "ok",
                              "stdout": "video_submit_mode=%s：%s；提交即释放，等网关回调落盘（%s）"
                                         "；尾帧续接在异步提交下不生效"
                                         % (_submit_mode, _tag, _async_dir or "-")})
                _notify()
        else:
            # 直连上游（无 8799 回调）：天然同步串行，与 video_submit_mode 无关。
            if _submit_mode == "async":
                steps.append({"name": "⑨视频提交模式", "status": "warn",
                              "stdout": "video_submit_mode=async 但当前无网关回调（直连上游）→"
                                         "回落同步串行；尾帧续接可用"})
                _notify()
    except Exception:
        _async_args = []
    _pending_async = []     # [(seg_id, out_mp4)]：已提交、等回调的段

    def _step(name, args, out_file=None, timeout=300):
        # ⑨ 视频循环此前完全不查取消标记：任务被标 cancelled 后仍一段接一段出视频，
        # 每段还卡满 300s 超时，能继续烧几小时。启动前 + 运行中都查一次。
        _check_cancelled(job_id or _current_job_id(), name)
        steps.append({"name": name, "status": "running",
                      "started_at": time.strftime("%Y-%m-%d %H:%M:%S")})
        _notify()
        try:
            r = run_checked(job_id, args, timeout=timeout,
                            cwd=str(PROJECT_ROOT), env=env)
            # 退出码 3 = 「已提交异步」（provider_gen video 专用约定），不是失败：
            # 既不能算成功（文件还没来，质感/合集不能跑），也不能触发连续失败冷却。
            ok = r.returncode in (0, 3)
            steps[-1]["status"] = "ok" if ok else "warn"
            if r.returncode == 3:
                steps[-1]["queued"] = True
                steps[-1]["stdout"] = ((r.stdout or "")
                                       + "\n（退出码 3：已提交异步，等网关回调落盘）")[:2000]
            steps[-1]["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            steps[-1]["stdout"] = _merge_step_stdout(steps[-1], r.stdout)
            steps[-1]["stderr"] = (r.stderr or "")[:2000]
            if out_file and r.stdout:
                Path(out_file).parent.mkdir(parents=True, exist_ok=True)
                Path(out_file).write_text(r.stdout, encoding="utf-8")
            _notify()
            return r.stdout
        except subprocess.TimeoutExpired:
            steps[-1]["status"] = "timeout"
            steps[-1]["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            steps[-1]["stderr"] = f"超过 {timeout}s 未结束"
            _notify()
            return None
        except _PipelineCancelled:
            # 必须继续冒泡：若在这里吞掉，外层 for 循环会接着出下一段视频。
            steps[-1]["status"] = "cancelled"
            steps[-1]["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            steps[-1]["stderr"] = "任务已取消"
            _notify()
            raise
        except Exception as e:
            steps[-1]["status"] = "error"
            steps[-1]["stderr"] = str(e)[:500]
            _notify()
            return None

    export_args = ["node", str(SKILLS_DIR / "novel-storyboard" / "scripts" / "novel-storyboard.mjs"),
                   "export", str(board_file), "--script", str(script_file), "--protocol", "seedance"]
    if cast_dir and Path(cast_dir).exists():
        export_args += ["--char-refs", str(cast_dir)]
    export_args += ["--out", str(frames_dir)]
    _step("⑨导出seedance", export_args)
    manifest_file = frames_dir / "seedance-manifest.json"
    if not manifest_file.exists():
        return

    # 按模型族选提示词源：agnes/media-gateway 沿用 agnesPrompt（零扰动）；
    # minimax_h3 用 ⑦ 内联的 h3Prompt（含 <Picture k> 对齐指令与切点时刻）；
    # seedance 族用 ⑨ export 出的 seedance.md（【镜头N】结构化字段表，不写秒数）。
    _vid_family = _video_profile_family(vid_profile)
    _prompt_kind = _video_prompt_kind(_vid_family)
    _ref_ok, _ref_why = _video_ref_capable(vid_profile, _vid_family)
    _ref_cap_warned = False
    _board_agnes = {}   # agnesPrompt（原路径，零扰动）
    _board_h3 = {}      # h3Prompt（H3 用）
    _board_segs = {}    # segment 原对象（H3 多图要读 cuts[].frame）
    try:
        _b = json.loads(Path(board_file).read_text(encoding="utf-8"))
        for _ep in _b.get("episodes") or []:
            for _sg in _ep.get("segments") or []:
                _sid = _sg.get("id")
                if not _sid:
                    continue
                _board_segs[_sid] = _sg
                if _sg.get("agnesPrompt"):
                    _board_agnes[_sid] = _sg["agnesPrompt"]
                if _sg.get("h3Prompt"):
                    _board_h3[_sid] = _sg["h3Prompt"]
    except Exception:
        pass
    steps.append({"name": "⑨提示词协议", "status": "ok",
                  "stdout": ("video_profile=%s → provider族=%s → prompt=%s"
                             % (vid_profile, _vid_family or "(未识别)", _prompt_kind))})
    _notify()

    # P1-5 尾帧续接：cfg.video_tail_frame（默认 False）→ 段 N+1 优先用同场景段 N 的
    # 尾帧作首帧（比场景图/关键帧连贯）。默认关闭=与现有行为一字不差。
    # 注意：开关必须在「建映射」之前求值，否则映射块读到未定义名直接 NameError。
    _tail_frame_on = bool(cfg.get("video_tail_frame"))
    _tail_used = 0

    # P1-5 尾帧续接：建「段 → 同场景前一段」映射（只跨同 sceneIndex、同集），
    # 以及「段 → 尾帧落点」frames/<seg>/tail-frame.png。只在开关开启时构建。
    _tail_prev = {}
    if _tail_frame_on:
        try:
            _tail_prev = _build_tail_prev(
                json.loads(Path(board_file).read_text(encoding="utf-8")))
        except Exception:
            _tail_prev = {}

    # sceneIndex → 场景名：⑨ 可选把场景图作为首帧（config.video_first_frame）
    _scene_name_by_idx = {}
    try:
        _art = json.loads((Path(frames_dir).parent / "art" / "art.json").read_text(encoding="utf-8"))
        _id2name = {str(s.get("id")): str(s.get("name") or s.get("id"))
                    for s in (_art.get("scenes") or []) if s.get("id")}
        _bp = json.loads(Path(board_file).read_text(encoding="utf-8"))
        for _ep in _bp.get("episodes") or []:
            for _sc in _ep.get("scenes", []):
                if _sc.get("sceneIndex") is not None and _sc.get("sceneId") in _id2name:
                    _scene_name_by_idx[_sc["sceneIndex"]] = _id2name[_sc["sceneId"]]
    except Exception:
        _scene_name_by_idx = {}

    # ⑨ 首帧模式（⑩ 前移后才可能生效）：
    #   off/False      纯文生视频（默认，兼容旧行为）
    #   scene/True     ④b 场景图作首帧（旧 video_first_frame=true）
    #   keyframe       ⑧ 关键帧作首帧；若 ⑩ 出过报告，只取 pass/warn 的帧
    #   qc_passed      严格模式：没有 QC 结果或该段帧未通过，就不给首帧（回退文生视频）
    _vff = cfg.get("video_first_frame")
    _vff_s = str(_vff).lower() if _vff not in (None, False) else ""
    _vff_mode = ("scene" if _vff is True or _vff_s in ("true", "scene", "1") else
                 "qc_passed" if _vff_s in ("qc_passed", "qc", "pass") else
                 "keyframe" if _vff_s in ("keyframe", "frame") else "off")
    _qc_state = {}
    if _vff_mode in ("keyframe", "qc_passed"):
        try:
            _qc_state, _, _ = parse_qc_results(frames_dir.parent / "qc-results.json")
        except Exception:
            _qc_state = {}
    _ff_used, _ff_skipped = 0, 0

    # only_segs 优先（精确到段，用于只补未生成 / 单段重出）；否则 only_eps 按集过滤。
    # 两者都不传时 allowed=None → 全量。
    allowed = None
    if only_segs:
        allowed = set(str(x) for x in only_segs)
    elif only_eps:
        allowed = set()
        try:
            _b = json.loads(Path(board_file).read_text(encoding="utf-8"))
            for _ep in _b.get("episodes") or []:
                if _ep.get("ep") in only_eps:
                    for _sg in _ep.get("segments") or []:
                        allowed.add(_sg.get("id"))
        except Exception:
            allowed = None

    def _grade_one(seg_id, out_video, vstat):
        """单段电影质感（三层：eq + vignette + noise）。

        从主循环里抽出来是为了**异步段也能补做**：回调落盘时视频早已不在本轮
        生成窗口内，不抽出来就只能给同步生成的段做质感。
        前置门：只有 mp4 真的存在且非空才跑 ffmpeg（上游失败/预算耗尽时绝不启动）。
        """
        if not cfg.get("video_grade", True):
            return
        _p = Path(out_video)
        if vstat == "ok" and _p.exists() and _p.stat().st_size > 0:
            vid_path = _p.resolve()
            _ffmpeg = _find_ffmpeg()
            if _ffmpeg:
                # 不用 _step(..., [])：空 argv 交给 run_checked → subprocess 在 Windows
                # 抛 [WinError 87]，凭空多一条 error step。这里手动插占位再回填状态。
                _qname = f"⑨质感-{seg_id}"
                _qstep = {"name": _qname, "status": "running",
                          "started_at": time.strftime("%Y-%m-%d %H:%M:%S")}
                steps.append(_qstep)
                _notify()
                _qok = _grade_single_clip(_ffmpeg, vid_path, vid_path, steps, _qname, True)
                _qstep["status"] = "ok" if _qok else "warn"
                _qstep["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                _notify()
            else:
                steps.append({"name": f"⑨质感-{seg_id}", "status": "warn",
                              "stderr": "未找到 ffmpeg，跳过单段重编码"})
        else:
            steps.append({"name": f"⑨质感-{seg_id}", "status": "skip",
                          "stderr": "视频未产出（上游失败/预算耗尽），跳过质感，待修好上游后续跑"})
            _notify()

    try:
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
        # 失败段重新入队，连败 5 段冷却 20 分钟再来一轮，直到队列清空。
        # 队满/配额耗尽是暂时性的，直接熔断会把本次任务后面几十段全丢掉。
        from collections import deque as _deque
        _queue = _deque(seg for seg in manifest
                        if allowed is None or seg.get("segment") in allowed)
        _consec_fail = 0
        _cool_round = 0
        _cooldown_sec = _video_cooldown_sec(cfg)
        _max_rounds = _video_max_rounds(cfg)
        _give_up = False        # 到上限后：不再重排失败段，但剩余未试过的段照常跑
        _limit_notified = False  # 上限告警只写一次，避免后续失败刷屏
        _failed_segs = []       # 最终放弃的段（写进收尾告警）
        while _queue:
            seg = _queue.popleft()
            seg_id = seg.get("segment", "")
            # 每段的显式检查点：即使某一步的异常被吞掉，也不会继续往下一段烧钱
            _check_cancelled(job_id or _current_job_id(), f"⑨视频-{seg_id}")
            seedance_md = frames_dir / seg_id / "seedance.md"
            prompt_json = frames_dir / seg_id / ("%s-prompt.json" % _prompt_kind)
            prompt_text = ""
            if _prompt_kind == "agnes":
                # 原路径逐字保留：优先 ⑦ 内联 agnesPrompt，否则 seedance.md 转 agnes
                if _board_agnes.get(seg_id):
                    prompt_json.write_text(json.dumps({"prompt": _board_agnes[seg_id], "refs": {}}, ensure_ascii=False, indent=2), encoding="utf-8")
                elif seedance_md.exists():
                    _conv_args = [sys.executable, str(SCRIPTS_DIR / "convert-to-agnes.py"),
                                  "--seedance", str(seedance_md), "--out", str(prompt_json)]
                    # 与 ⑦ 内联生成同一题材来源：CLI 兜底路径不能退回写死的古装前缀。
                    _genre = ((cfg or {}).get("default_genre") or (cfg or {}).get("genre") or "")
                    _look = ((cfg or {}).get("look") or (cfg or {}).get("default_look") or "")
                    if _genre or _look:
                        _conv_args += ["--genre", _genre, "--look", _look]
                    run_checked(job_id, _conv_args,
                                timeout=60, env=env, cwd=str(PROJECT_ROOT))
                if prompt_json.exists():
                    try:
                        prompt_text = json.loads(prompt_json.read_text(encoding="utf-8")).get("prompt", "")
                    except Exception:
                        prompt_text = ""
            elif _prompt_kind == "h3":
                # H3 官方协议：正文手写 h3Prompt（含 <Picture k> 对齐与切点时刻）。
                # 未生成时回落 agnesPrompt 并显式告警，不静默用错协议。
                prompt_text = _board_h3.get(seg_id) or ""
                if not prompt_text:
                    prompt_text = _board_agnes.get(seg_id) or ""
                    steps.append({"name": "⑨提示词回落", "status": "warn",
                                  "stderr": "%s 缺 h3Prompt，已回落 agnesPrompt（H3 对齐指令不可用）" % seg_id})
                    _notify()
                prompt_json.write_text(json.dumps({"prompt": prompt_text, "refs": {}}, ensure_ascii=False, indent=2), encoding="utf-8")
                # 兼容旧 CLI（resume_videos / run-full-pipeline）硬编码读 agnes-prompt.json
                (frames_dir / seg_id / "agnes-prompt.json").write_text(
                    json.dumps({"prompt": prompt_text, "refs": {}}, ensure_ascii=False, indent=2), encoding="utf-8")
            else:  # seedance 族：直接发 export 出的结构化镜头表，不写秒数
                if seedance_md.exists():
                    prompt_text = seedance_md.read_text(encoding="utf-8")
                elif _board_segs.get(seg_id, {}).get("blocking"):
                    # 兜底：从 board 段字段拼一份最小结构化文本（无 seedance.md 时）
                    _sg = _board_segs[seg_id]
                    prompt_text = "【人物关系与构图逻辑】%s\n%s" % (
                        _sg.get("blocking") or "", (seg.get("prompt") or ""))
                else:
                    prompt_text = _board_agnes.get(seg_id) or ""
                    steps.append({"name": "⑨提示词回落", "status": "warn",
                                  "stderr": "%s 缺 seedance.md，已回落 agnesPrompt" % seg_id})
                    _notify()
                prompt_json.write_text(json.dumps({"prompt": prompt_text, "refs": {}}, ensure_ascii=False, indent=2), encoding="utf-8")
                (frames_dir / seg_id / "agnes-prompt.json").write_text(
                    json.dumps({"prompt": prompt_text, "refs": {}}, ensure_ascii=False, indent=2), encoding="utf-8")
            if prompt_text:
                dur = min(max(int(seg.get("seconds", 10)), 4), 12)
                out_video = frames_dir / f"{seg_id}.mp4"
                # provider_gen 内部对每个片段随机挑一个 key
                # 首帧参考图：scene=④b 场景图；keyframe/qc_passed=⑧ 关键帧（⑩ 通过后）。
                # 部分模型不支持 image 模式，provider_gen 内部会自动回落文生视频。
                _ref_args = []
                # P1-5 尾帧续接：同场景上一段的末帧（若已落盘）优先作首帧，
                # 比场景图/关键帧更连贯。仅当开关开、引擎支持参考图、尾帧确在才命中。
                _tail_hit = ""
                if _tail_frame_on and _ref_ok:
                    _prev = _tail_prev.get(seg_id)
                    if _prev:
                        _tp = Path(frames_dir) / _prev / "tail-frame.png"
                        if _tp.exists() and _tp.stat().st_size > 0:
                            _tail_hit = str(_tp)
                            _ref_args = ["--ref-image", str(_tp)]
                            _tail_used += 1
                if not _tail_hit:
                    if _vff_mode != "off" and not _ref_ok:
                        # 首帧模式开着但引擎不支持：明确记一条，不再假装生效。
                        # provider_gen 也会在 set_ref_image 时打 [warn] 到步骤 stderr；
                        # 这里再加一条汇总级步骤，报告顶部告警面板能直接看到。
                        if not _ref_cap_warned:
                            steps.append({"name": "⑨首帧参考图(不可用)", "status": "warn",
                                          "stderr": _ref_why + "；本次按纯文生视频生成"})
                            _ref_cap_warned = True
                            _notify()
                    elif _vff_mode == "scene":
                        _sname = _scene_name_by_idx.get(seg.get("sceneIndex"))
                        if _sname:
                            _scp = Path(frames_dir) / "scenes" / f"{_sname}.png"
                            if _scp.exists():
                                _ref_args = ["--ref-image", str(_scp)]
                    elif _vff_mode in ("keyframe", "qc_passed"):
                        _strict = _vff_mode == "qc_passed" or bool(_qc_state)
                        _kfp = pick_first_frame(frames_dir, seg_id,
                                                _qc_state if _strict else None,
                                                require_pass=_strict)
                        if _kfp:
                            _ref_args = ["--ref-image", _kfp]
                            _ff_used += 1
                        else:
                            _ff_skipped += 1
                # H3 的 h3Prompt 用 <Picture k> 对齐每段各 cut；按 cut 序号把该段
                # 所有关键帧按序传入，让对齐指令有实际图片可指。仅在 ref_field
                # 已配置（provider 真支持多图）时才传，否则上面已记「不可用」告警。
                if _prompt_kind == "h3" and _ref_ok and _vff_mode in ("keyframe", "qc_passed"):
                    # seg_id 形如 E01-01 → 帧在 frames/E01/E01-01-cN.png
                    _ep_dir = Path(frames_dir) / seg_id.split("-")[0] if "-" in seg_id else Path(frames_dir)
                    _seg_frames = sorted(_ep_dir.glob(f"{seg_id}-c*.png"))
                    if len(_seg_frames) > 1:
                        _ref_args += ["--ref-images", ",".join(str(p) for p in _seg_frames)]
                _step(f"⑨视频-{seg_id}", [sys.executable, str(SCRIPTS_DIR / "provider_gen.py"), "video",
                                          "--profile", vid_profile, "--prompt", prompt_text,
                                          "--out", str(out_video), "--duration", str(dur),
                                          "--resolution", cfg.get("default_resolution", "720P"),
                                          "--fallback-profiles", vid_fb,
                                          "--max-wait", str(VIDEO_MAX_WAIT),
                                          *_async_args,
                                          *_ref_args], timeout=VIDEO_SEG_TIMEOUT)
                # 失败调度：段重新入队到队尾，连败到阈值就冷却一轮再来。
                # 必须在 ⑨质感 step 插入之前读 steps[-1]，否则读到的是质感步骤。
                _vstat = steps[-1].get("status")
                _queued = bool(steps[-1].get("queued"))
                _consec_fail, _requeue, _cool = _video_retry_on_result(
                    _consec_fail, VIDEO_FAIL_STREAK, _vstat == "ok")
                # 先判上限再决定要不要重排：到上限的那一段本身也要记为放弃，
                # 不能先 append 再关闭重试（否则它会永远留在队列里转）。
                _hit_limit = bool(_cool and _max_rounds and _cool_round >= _max_rounds)
                if _hit_limit:
                    _give_up = True
                if _requeue and not _give_up:
                    _queue.append(seg)      # 失败段留到下一轮，不跳过、不丢段
                elif _requeue:
                    _failed_segs.append(seg_id)
                if _cool:
                    _verr = (steps[-1].get("stderr") or steps[-1].get("stdout") or "")[:220]
                    if _hit_limit:
                        if not _limit_notified:
                            steps.append({
                                "name": "⑨视频·重试上限",
                                "status": "warn",
                                "stderr": ("已冷却重试 %d 轮（约 %.1f 小时）仍有段失败：%s。"
                                           "按 cfg.video_fail_max_rounds=%d 停止重试；"
                                           "放弃的段不再重排，队列剩余 %d 段仍会各尝试一次。"
                                           "若上游需要更久，调大该值；设 0 则无限重试。"
                                           % (_cool_round,
                                              _cool_round * _cooldown_sec / 3600.0,
                                              _verr, _max_rounds, len(_queue))),
                            })
                            _notify()
                            _limit_notified = True
                        continue
                    _cool_round += 1
                    _video_cooldown(
                        _cooldown_sec, job_id, steps, _notify,
                        reason=("连续 %d 段视频失败，最后一因：%s；上游多半是队列满/配额耗尽"
                                % (VIDEO_FAIL_STREAK, _verr)),
                        pending=[s.get("segment", "") for s in _queue],
                        round_no=_cool_round)
                    continue
                # 已提交异步：文件还在网关队列里，本轮不做质感；收口阶段等回调落盘后
                # 由 `_settle_video_async` 统一补做（否则会报「未产出」的假 skip）。
                if _queued:
                    _pending_async.append((seg_id, out_video))
                    # B：异步最大在途窗口（_inflight_limit>0 才启用；0=现状「全提完再统一 settle」）。
                    # 本段已提交、已计入在途；达到上限就原地等到任一回调/轮询落盘
                    # （在途数回落到 < 上限）才放行下一段，避免上百段一次性打爆上游。
                    # 预算耗尽仍未腾出名额则照常继续提交（退化为全量提交，不丢段、不死等）。
                    if _inflight_limit > 0:
                        _inflight_drain(frames_dir.parent, _inflight_limit,
                                        job_id, _notify)
                    continue
                # ⑨后加：若 video_grade 开，则对单段再叠加电影质感（_GRADE 三层：eq + vignette + noise）
                # 前置门：只有视频真正产出 mp4 才叠加质感。上游配额耗尽/队列满时 out_video
                # 根本不存在，旧代码无条件跑 ffmpeg 降级阶梯 → 3 条 "No such file" 噪声。
                # 失败段已重排队，此处不再记 skip（20 分钟一轮会刷屏且误导）。
                _grade_one(seg_id, out_video, _vstat)
                # P1-5：段同步出片成功（含质感重编码后的最终 mp4）→ 抽末帧备给
                # 同场景下一段作首帧。抽不出静默回落，不影响出片。
                if _tail_frame_on and _vstat == "ok":
                    _extract_tail_frame(frames_dir, seg_id, out_video)
        if _failed_segs:
            steps.append({
                "name": "⑨视频·未完成段",
                "status": "warn",
                "stderr": ("重试上限后仍有 %d 段未产出：%s。"
                           "可用「单集重跑」补跑，或调大 cfg.video_fail_max_rounds 后重跑本步。"
                           % (len(_failed_segs), "、".join(_failed_segs[:20]))),
            })
            _notify()
        # ⑨ 异步收口：所有段都提交完后一次性等回调（不是每段等），
        # 于是总耗时≈最慢一段，而不是「段数 × 超时」。
        if _pending_async:
            _settle_video_async(frames_dir, _pending_async, cfg, steps, _notify,
                                job_id=job_id, grade_one=_grade_one,
                                tail_frame_on=_tail_frame_on)
        if _vff_mode != "off":
            steps.append({"name": "⑨首帧模式", "status": "ok",
                          "stdout": (f"video_first_frame={_vff_mode}：{_ff_used} 段使用首帧参考图，"
                                     f"{_ff_skipped} 段回退文生视频；⑩ 结论覆盖 {len(_qc_state)} 帧")})
            _notify()
        if _tail_frame_on:
            steps.append({"name": "⑨尾帧续接", "status": "ok",
                          "stdout": (f"video_tail_frame=on：{_tail_used} 段以同场景上段尾帧作首帧"
                                     f"（比场景图/关键帧连贯）；其余段回落 {_vff_mode or '纯文'}")})
            _notify()
    except _PipelineCancelled:
        steps.append({"name": "⑨视频生成", "status": "cancelled", "stderr": "任务已取消"})
        _notify()
        raise
    except Exception as e:
        steps.append({"name": "⑨视频生成", "status": "error", "stderr": str(e)[:300]})
        _notify()


def _build_tail_prev(board_obj):
    """P1-5：建「段 id → 同集同场景内的前一段 id」映射。

    只有同集（ep）且同 sceneIndex 的相邻段才续接：跨场景（换景）或跨集
    （时间/地点跳）串尾帧会穿帮，故不链。同一场景内按分镜顺序串成链：
    E01-02→E01-01、E01-03→E01-02 ……

    返回 {段id: 前一段id}；每场景首段不在映射里（没有前段）。
    数据异常（board 结构不合法）返回 {}，调用方静默回落。
    """
    if not isinstance(board_obj, dict):
        return {}
    prev_of = {}
    last_in_scene = {}
    for ep in board_obj.get("episodes") or []:
        if not isinstance(ep, dict):
            continue
        epn = ep.get("ep")
        for sg in ep.get("segments") or []:
            if not isinstance(sg, dict):
                continue
            sid = sg.get("id")
            if not sid:
                continue
            key = (epn, sg.get("sceneIndex"))   # 同集 + 同场景才续接
            prev_id = last_in_scene.get(key)
            if prev_id:
                prev_of[str(sid)] = str(prev_id)
            last_in_scene[key] = sid
    return prev_of


def _inflight_drain(run_dir, limit, job_id=None, _notify=None, budget_s=1800, poll_every=5):
    """B：异步提交节奏保护。已提交到 limit 段在途时，原地等到任一回调/轮询落盘
    （在途数 < limit）才放行下一段，避免上百段一次性全塞进网关队列打爆上游。

    只读 img_cb 的「视频」kind 记录在途数（status 非 done/failed），每 poll_every 秒
    刷一次心跳；任务取消立刻冒泡 _PipelineCancelled；预算耗尽仍未腾出名额则返回
    False，调用方照常继续提交（退化为现状「全提完再 settle」，不丢段、不死等）。
    默认 limit=0 时本函数根本不会被调用（零扰动）。返回 True=腾出名额 / False=预算耗尽。
    """
    import img_cb as _icb
    try:
        total = int(budget_s or 0)
    except (TypeError, ValueError):
        total = 1800
    t0 = time.time()
    while True:
        if job_id is not None:
            _check_cancelled(job_id, "⑨视频·在途窗口")
        try:
            _beat_job(job_id)
        except Exception:
            pass
        try:
            inflight = sum(1 for r in _icb.list_records(run_dir)
                           if str(r.get("kind") or "") == "视频"
                           and r.get("status") not in ("done", "failed"))
        except Exception:
            inflight = 0
        if inflight < limit:
            return True
        if time.time() - t0 >= total:
            return False
        try:
            _notify()
        except Exception:
            pass
        time.sleep(poll_every)


def _extract_tail_frame(frames_dir, seg_id, out_video):
    """P1-5：从已产出的段视频抽末帧 → frames/<seg>/tail-frame.png。

    稳健取法：ffprobe 拿时长 → 从（时长-0.1s）精确取 1 帧（≈末帧）；
    拿不到时长/无 ffprobe 时退回 ffmpeg `-sseof -0.1`。失败/无 ffmpeg/空文件
    静默回落返回 None，绝不阻断出片——尾帧只是下一段的「可选」首帧来源，
    抽不出就回落到场景图/关键帧首帧逻辑。
    """
    try:
        _p = Path(out_video)
        if not (_p.exists() and _p.stat().st_size > 0):
            return None
        _ffmpeg = _find_ffmpeg()
        if not _ffmpeg:
            return None
        _dst = Path(frames_dir) / seg_id / "tail-frame.png"
        _dst.parent.mkdir(parents=True, exist_ok=True)
        # 定位 ffprobe（grade_concat 现成的解析器，比手搓路径可靠）
        _probe = _find_ffprobe()
        _ss = None
        if _probe:
            try:
                _dur = subprocess.run(
                    [_probe, "-v", "error", "-show_entries", "format=duration",
                     "-of", "default=nw=1:nk=1", str(_p)],
                    capture_output=True, text=True, timeout=30)
                if _dur.returncode == 0 and _dur.stdout.strip():
                    _ss = max(0.0, float(_dur.stdout.strip()) - 0.1)
            except Exception:
                _ss = None
        if _ss is not None:
            # -ss 放 -i 之后=精确定位（解码到该时刻取 1 帧，短视频也快）
            _r = subprocess.run(
                [_ffmpeg, "-y", "-i", str(_p), "-ss", "%.3f" % _ss,
                 "-frames:v", "1", str(_dst)],
                capture_output=True, text=True, timeout=120)
        else:
            _r = subprocess.run(
                [_ffmpeg, "-y", "-sseof", "-0.1", "-i", str(_p),
                 "-frames:v", "1", str(_dst)],
                capture_output=True, text=True, timeout=120)
        if _r.returncode == 0 and _dst.exists() and _dst.stat().st_size > 0:
            return str(_dst)
    except Exception:
        pass
    return None


def _settle_video_async(frames_dir, pending, cfg, steps, _notify, job_id=None, grade_one=None,
                       tail_frame_on=False):
    """⑨ 视频异步收口：等网关回调把已提交的段写进 frames/<seg>.mp4。

    pending: [(seg_id, out_path)]，返回 (done, left_seg_ids)。

    为什么先提交完再统一等：每段一个子进程、提交只要几秒，真正的耗时在网关出片。
    旧做法是逐段「请求 + 轮询」，一条连接要挂 5~10 分钟，撞上我方 240s 预算/看门狗
    就被切断，网关却还在出 —— 成品永远送不回来（2026-11-26 现象）。
    现在提交完立刻释放连接，等回调或 `img_cb.wait_pending` 的 poll_url 兜底。
    """
    try:
        import img_cb
    except Exception:
        return 0, [s for s, _ in pending]
    if not pending:
        return 0, []
    run_dir = Path(frames_dir).parent
    try:
        budget = int(cfg.get("video_async_budget") or 1800)
    except (TypeError, ValueError):
        budget = 1800

    step = {"name": "⑨视频异步等待", "status": "running",
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "stdout": "已提交 %d 段，等网关回调落盘（预算 %ds）" % (len(pending), budget)}
    steps.append(step)
    try:
        _notify()
    except Exception:
        pass

    def _tick(done, total, left):
        step["stdout"] = "视频异步：已完成 %d/%d，仍等 %d 段（%s）" % (
            done, total, len(left), "、".join(sorted(left)[:12]))

    def _stop():
        # 只抛不返回 True：取消要立刻冒泡成 _PipelineCancelled，
        # 而不是让 wait_pending 当成「正常结束」继续往下走。
        if job_id:
            _check_cancelled(job_id, "⑨视频异步等待")
        return False

    try:
        done, left = img_cb.wait_pending(run_dir, budget, on_tick=_tick,
                                         should_stop=_stop, kinds=("视频",))
    except _PipelineCancelled:
        step["status"] = "cancelled"
        step["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        try:
            _notify()
        except Exception:
            pass
        raise
    except Exception as e:
        step["status"] = "warn"
        step["stderr"] = ("等待回调异常：%s" % str(e)[:200])
        step["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        try:
            _notify()
        except Exception:
            pass
        return 0, [s for s, _ in pending]

    left_set = set(str(x) for x in (left or []))
    arrived = 0
    for seg_id, out in pending:
        _st = None
        for s in reversed(steps):
            if s.get("name") == "⑨视频-%s" % seg_id:
                _st = s
                break
        _p = Path(out)
        if _p.exists() and _p.stat().st_size > 0:
            arrived += 1
            if _st is not None:
                _st.pop("queued", None)
                _st["status"] = "ok"
                _st["stdout"] = ((_st.get("stdout") or "")
                                 + "\n（已由网关回调落盘：%s）" % _p.name)[:2000]
            if grade_one:
                grade_one(seg_id, out, "ok")
            # P1-5：异步段落盘后补抽尾帧（下一段可能拿它当首帧）
            if tail_frame_on:
                _extract_tail_frame(frames_dir, seg_id, out)
        else:
            if _st is not None:
                _st["status"] = "warn"
                _st["stderr"] = ("预算耗尽仍未回调落盘；网关可能仍在出片，"
                                 "稍后重跑本步（未落盘的段会重新提交）")[:2000]

    if left_set:
        step["status"] = "warn"
        step["stderr"] = ("预算耗尽，仍有 %d 段未落盘：%s\n"
                          "【怎么处理】网关任务仍在内存里时，重跑本步会再次提交；"
                          "也可先看 8799 的 /admin/async-tasks 确认状态"
                          % (len(left_set), "、".join(sorted(left_set)[:20])))
    else:
        step["status"] = "ok"
        step["stdout"] = "视频异步全部落盘（%d 段，经网关回调）" % arrived
    step["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        _notify()
    except Exception:
        pass
    return arrived, sorted(left_set)


def _wait_keyframe_async(frames_dir, ep, budget_s, steps, _notify, job_id=None):
    """⑧ 本集异步收口：等网关回调把 202 的帧写进 frames/E##/，返回 (完成数, 剩余 key)。

    与 ④b 共用 img_cb.wait_pending（含 poll_url 兜底）。board 不能 import
    pipeline_steps（反向依赖），所以这里只做薄封装：步骤记账 + 取消检查。
    """
    try:
        import img_cb
    except Exception:
        return 0, []
    run_dir = Path(frames_dir).parent
    pref = "E%02d-" % int(ep)
    match = lambda rec, p=pref: str(rec.get("asset_id") or "").startswith(p)

    step = {"name": "⑧关键帧异步等待-E%02d" % int(ep), "status": "running",
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "stdout": "等待网关回调落盘（预算 %ds）" % budget_s}
    steps.append(step)
    try:
        _notify()
    except Exception:
        pass

    def _tick(done, total, left):
        step["stdout"] = "关键帧异步：已完成 %d/%d，仍等 %d 帧（%s）" % (
            done, total, len(left), "、".join(sorted(left)[:10]))

    try:
        done, left = img_cb.wait_pending(run_dir, budget_s, on_tick=_tick,
                                         kinds=("关键帧",), match=match)
    except Exception as e:
        step["status"] = "warn"
        step["stderr"] = str(e)[:200]
        step["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        try:
            _notify()
        except Exception:
            pass
        return 0, []

    if left:
        step["status"] = "warn"
        step["stderr"] = ("预算耗尽，仍有 %d 帧未回调落盘：%s\n"
                          "【怎么处理】可稍后单步重跑本集关键帧（已出的帧会跳过）"
                          % (len(left), "、".join(sorted(left))))
    else:
        step["status"] = "ok"
        step["stdout"] = "本集关键帧异步全部落盘（%d 帧）" % done
    step["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        _notify()
    except Exception:
        pass
    return done, left


def _generate_keyframes(board_file, cast_dir, scene_props_dir, frames_dir, cfg, agnes_pool, env, steps, _notify, only_eps=None, job_id=None):
    """关键帧生成（图片）：把 board.json 每个 cut 落成一张关键帧，供分镜/视频参考。

    独立于 ⑨ 视频：即使 skip_video_generation，关键帧仍生成（它们是图片，不是成片 mp4）。
    依赖：agnes 图片 key、cast/<角色>/asset.json（定妆图）、可选 scene-props（场景图，缺失则跳过）。
    """
    kf = SKILLS_DIR / "character-refs" / "scripts" / "agnes_keyframes.py"
    if not kf.exists():
        steps.append({"name": "⑨关键帧", "status": "skip", "stderr": "agnes_keyframes.py 不存在"})
        _notify()
        return
    frames_dir = Path(frames_dir)
    try:
        _b = json.loads(Path(board_file).read_text(encoding="utf-8"))
        eps = only_eps or [e.get("ep") for e in _b.get("episodes") or []]
    except Exception:
        return
    for ep in eps:
        if not ep:
            continue
        _check_cancelled(job_id or _current_job_id(), f"⑨关键帧-E{ep}")
        outdir = frames_dir / f"E{int(ep):02d}"
        args = [sys.executable, str(kf),
                "--storyboard", str(board_file),
                "--refs", str(cast_dir),
                "--scenes", str(scene_props_dir),
                "--outdir", str(outdir),
                "--ep", str(ep)]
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
        try:
            r = run_checked(job_id, args, timeout=1800,
                            cwd=str(PROJECT_ROOT), env=env)
            steps.append({"name": f"⑨关键帧-E{int(ep):02d}",
                          "status": "ok" if r.returncode == 0 else "warn",
                          "stdout": (r.stdout or "")[-600:], "stderr": (r.stderr or "")[-600:]})
        except subprocess.TimeoutExpired:
            steps.append({"name": f"⑨关键帧-E{int(ep):02d}", "status": "timeout", "stderr": "超过 1800s 未结束"})
        except _PipelineCancelled:
            steps.append({"name": f"⑨关键帧-E{int(ep):02d}", "status": "cancelled", "stderr": "任务已取消"})
            _notify()
            raise
        except Exception as e:
            steps.append({"name": f"⑨关键帧-E{int(ep):02d}", "status": "error", "stderr": str(e)[:300]})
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
                        steps.append({"name": f"⑨关键帧-E{int(ep):02d}·补登记",
                                      "status": "ok" if r2.returncode == 0 else "warn",
                                      "stdout": (r2.stdout or "")[-600:]})
                    except Exception as e:
                        steps.append({"name": f"⑨关键帧-E{int(ep):02d}·补登记",
                                      "status": "warn", "stderr": str(e)[:200]})
                    _notify()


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
