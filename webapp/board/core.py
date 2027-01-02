#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P186 从 board.py 拆出的常量口径与配置读取：机位/景别/禁令、recipe 索引、roll-call 参数、视频族判定

拆出原因：board.py 到 2031 行、44 个函数，⑦ 分镜一步就横跨装配、洗提示词、校验、落盘四件事。
按函数级依赖图（0 个多节点强连通分量）切成 core / plan / shots / episodes / checks / report /
generate 七块，本文件是 core 块。函数体与原文件逐字一致，只是搬了位置。

依赖 （无：本模块是底座）。对外统一由 board.py 门面 re-export，`from board import xxx` 一行不用改。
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
def _roll_call_assign_enabled(cfg=None):
    """点名制修补开关：cfg.roll_call_assign > env SHUOHAO_ROLL_CALL_ASSIGN > 默认开。"""
    v = (cfg or {}).get("roll_call_assign", None)
    if v is None:
        v = os.environ.get("SHUOHAO_ROLL_CALL_ASSIGN", "1")
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() not in ("0", "false", "off", "no", "")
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
def _shots_args():
    """给 novel-storyboard 命令追加 --shots <卡片目录>；卡库不可用则不追加。"""
    d = _shot_recipes_dir()
    return ["--shots", str(d)] if d else []
def _h3_time(t):
    t = max(0.0, float(t))
    m = int(t // 60); s = int(t % 60); ms = int(round((t - int(t)) * 1000))
    return f"{m:02d}:{s:02d}.{ms:03d}"
def _video_prompt_kind(family):
    return _VIDEO_PROMPT_BY_FAMILY.get(str(family or "").lower(), "agnes")
def _ep_cut_count(sbep, avg_sec=5):
    target = sbep['targetSeconds']
    # 每 cut 平均约 avg_sec 秒（由用户「每段时长」决定），据此推算切镜数
    N = max(1, round(target / max(2, avg_sec - 0.4)))
    if target:
        N = max(_math.ceil(target / max(5, avg_sec)), min(N, _math.floor(target / 2)))
    return N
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
def _as_int_pair(v):
    try:
        return (int(v[0]), int(v[1]))
    except Exception:
        return (0, 0)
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
