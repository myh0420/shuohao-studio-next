#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P187 从 board_video.py 拆出的参考图：拼装、合并、上限、三种提示词、project.json 回写

拆出原因：board_video.py 到 1909 行、41 个顶层符号，其中 generate_videos_for_board 一个函数
就占 994 行；② 视频段的预算/参考图/进度/清单/异步结算五件事全挤在同一个文件里，
每加一种兜底都要在 1900 行里找落点。按函数级依赖图切成 budget / probe / refs / progress /
catalog / asyncflow / generate 七块（组级 DAG 无环），本文件是 refs 块。
函数体与原文件逐字一致，只是搬了位置。

依赖 （无）。对外统一由 board_video.py 门面 re-export，`import board_video` 一行不用改。

打桩纪律（P187）：本包所有对 time / job_runtime / grade_concat 的访问都走 `deps.xxx`
（`from . import deps as _deps`），不要在子模块里各自 import 这几个名字 ——
否则拆包后同一个名字会有好几份副本，测试打一处只改到一份，桩静默失效。
"""

import json
import re
import subprocess
import sys
import time
from pathlib import Path

_WEBAPP_DIR = Path(__file__).resolve().parents[1]
if str(_WEBAPP_DIR) not in sys.path:
    sys.path.insert(0, str(_WEBAPP_DIR))

from app_state import PROJECT_ROOT, SCRIPTS_DIR, SKILLS_DIR
# P5 增强名字解析检查发现：_generate_storyboard_agnes 的嵌套修复闭包会用到
# _llm_chat / _loads_llm，generate_videos_for_board 用 time.strftime 记步骤时间；
# P4 搬运时漏了这三个 import（只在特定分支运行时才 NameError）。
from qc_loop import parse_qc_results, pick_first_frame

# grade_concat 在 scripts/ 下；server.py 启动时插过，独立 import 时这里补上。
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from job_runtime import (
    _PipelineCancelled, _check_cancelled, _current_job_id, run_checked,
    _beat_job,
)
from grade_concat import _find_ffmpeg, _find_ffprobe, _grade_single_clip



# ⑨ 多图参考的图序说明（仅在「关键帧排第一」时加到 prompt 首行）。
# 各家视频模型对无标注的多图输入理解不一，明确写出顺序比让模型自己猜稳。
_REF_IMAGE_HINT = ("参考图顺序：第 1 张是本镜首帧构图，其后依次为人物形象与场景参考；"
                   "第 1 张继承构图、站位与起始姿态，其后的图只继承人物长相、发型、服装、"
                   "道具与场景陈设；不继承各自原有的背景、人物姿势、光线与构图——这些一律按本段文字重新生成。\n")
# 没有关键帧时的图序说明（人物+场景吃满预算，关键帧未加入）：
# 不能再说「第 1 张是首帧构图」，否则模型会把第 1 张人物图当成首帧沿用。
_REF_IMAGE_HINT_NO_KF = ("参考图依次为人物形象与场景参考；只继承人物长相、发型、服装、道具与场景陈设，"
                         "不继承参考图里原有的背景、人物姿势、光线与构图——这些一律按本段文字重新生成。\n")
# 只有场景图（空镜/该段无角色定妆）时的图序说明。
_REF_IMAGE_HINT_SCENE = ("参考图为本镜场景参考；继承场景陈设、光线与色调，"
                         "不继承其中的人物与动作——人物按本段文字单独生成。\n")

# 硬上限：agnes /v1/videos 的 images 最多 5 张（400 max_images:5，2026-12-17 实测）。
# 与图片链路（6 张）不是同一预算；provider_gen 里还有一道 `_cap_video_refs` 兜底。
VIDEO_REF_HARD_CAP = 5


def _rel_ref_path(p, run_root=None):
    """参考图路径尽量写成相对 run 根的 posix 路径，便于换机器/搬目录后仍能追溯。

    不在 run 根下面（例如用户手填的绝对路径）就原样保留，不编造相对路径。
    """
    s = str(p or "")
    if not s:
        return ""
    if not run_root:
        return s.replace("\\", "/")
    try:
        return Path(s).resolve().relative_to(Path(run_root).resolve()).as_posix()
    except Exception:
        return s.replace("\\", "/")


def _refs_from_args(ref_args, run_root=None):
    """把 provider_gen 的参考图参数还原成可追溯的 refs 字典。

    `--ref-image` 单图 → {"image": 路径}；`--ref-images` 多图（H3 按 <Picture k> 顺序）
    → {"images": [路径, ...]}。没挂参考图返回 {}——不写假数据，`{}` 就是「本次纯文生视频」。

    这两个参数是真正决定引擎行为的入口，所以 refs 只认它们，不认 prompt 文本里的 @图片N。
    """
    args = [str(a) for a in (ref_args or [])]
    single = ""
    multi = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--ref-image" and i + 1 < len(args):
            single = args[i + 1]
            i += 2
            continue
        if a == "--ref-images" and i + 1 < len(args):
            multi = [x for x in args[i + 1].split(",") if x.strip()]
            i += 2
            continue
        i += 1
    if multi:
        return {"images": [_rel_ref_path(x.strip(), run_root) for x in multi]}
    if single:
        return {"image": _rel_ref_path(single, run_root)}
    return {}


def _merge_refs(existing, actual):
    """把实际用的参考图路径并进既有 refs，保留 `declared`（seedance.md 的 @图片N 图注）。

    声明归声明（每张图代表谁），实际归实际（这段真传了哪个文件），两者不互相覆盖。
    """
    base = {}
    if isinstance(existing, dict):
        for k, v in existing.items():
            if k in ("image", "images"):
                continue        # 旧值由本次实际结果替换
            if v:
                base[k] = v
    for k, v in (actual or {}).items():
        if v:
            base[k] = v
    return base


def _assemble_ref_list(keyframe, char_refs, scene_ref, max_refs=6):
    """⑨ 多图参考的组图顺序与上限：**人物+场景优先，关键帧只在还有余量时加入**。

    2026-12-17 用户拍板的优先级（原策略是「关键帧必保、砍人物」，反了）：
      - 人物定妆与场景图是人物长相、服装、陈设一致性的唯一来源，先占满预算；
      - 关键帧只锁「这一镜的起始构图」，属于增量信息：预算还空一格才加，
        人物+场景已经吃满上限就不加（否则必然超限被上游 400 或被迫砍人物）。
    因此有 4 个角色 + 1 个场景时（=5）不再塞关键帧；2 人物 + 场景（=3）时
    会得到「关键帧 → 人物 → 人物 → 场景」4 张。

    去重保序：同一张图（例如空镜的关键帧恰好就是场景图）不重复喂。
    """
    kf = str(keyframe or "").strip()
    chars = [str(c).strip() for c in (char_refs or []) if str(c or "").strip()]
    sc = str(scene_ref or "").strip()
    try:
        cap = int(max_refs)
    except (TypeError, ValueError):
        cap = 6
    cap = max(2, cap)
    # ① 人物 + 场景先站队（去重保序）
    seen, base = set(), []
    for p in chars + ([sc] if sc else []):
        if p not in seen:
            seen.add(p)
            base.append(p)
    # 人物+场景自己超限：保场景（末位锚点）、砍掉靠后的人物
    if len(base) > cap:
        room = cap - (1 if sc else 0)
        base = [p for p in base if p != sc][:max(0, room)] + ([sc] if sc else [])
    # ② 还有余量才把关键帧插到最前（图序说明依赖「第 1 张 = 首帧构图」）
    if kf and kf not in base and len(base) + 1 <= cap:
        return [kf] + base
    return base


def _pj_set_prompt(path, prompt):
    """把真正发出的 prompt 写回 prompt json（refs 不动）；返回是否真的写了。"""
    p = Path(path)
    try:
        if not p.exists():
            return False
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return False
    if not isinstance(data, dict) or data.get("prompt") == prompt:
        return False
    data["prompt"] = prompt
    try:
        p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return True
    except Exception:
        return False


def _pj_update_refs(path, actual):
    """把 refs 写回 prompt json（prompt/其它字段一字不动）；返回是否真的写了。

    文件不存在、内容不是对象、或 refs 没变化时都返回 False（不产生无意义写盘）。
    """
    p = Path(path)
    try:
        if not p.exists():
            return False
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return False
    if not isinstance(data, dict):
        return False
    new_refs = _merge_refs(data.get("refs"), actual)
    if data.get("refs") == new_refs:
        return False
    data["refs"] = new_refs
    try:
        p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return True
    except Exception:
        return False


def _pick_split_prompt(prompt_kind, ref_kf_first, split, base):
    """双段提示词的选择：返回 (真正发送的文本, 是否用了运动段)。

    关键帧已作第 1 张参考图时，第 0 秒构图由图片锁住，文本只发运动段——
    否则「首帧描述 + 图」双份静态信息会让模型倾向复读首帧不动。
    没有关键帧 / 非 agnes 族 / 没有双段字段时一律原样返回 base，旧行为零扰动。
    """
    motion = str((split or {}).get("motion") or "")
    if prompt_kind == "agnes" and ref_kf_first and motion:
        return motion, True
    return base, False
