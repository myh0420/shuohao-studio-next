#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P186 从 board.py 拆出的校验与锁：board 校验、硬检查、交付锁、风格锁、变更集

拆出原因：board.py 到 2031 行、44 个函数，⑦ 分镜一步就横跨装配、洗提示词、校验、落盘四件事。
按函数级依赖图（0 个多节点强连通分量）切成 core / plan / shots / episodes / checks / report /
generate 七块，本文件是 checks 块。函数体与原文件逐字一致，只是搬了位置。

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
    _SB_MJS,
    _roll_call_assign_enabled,
    _shots_args,
)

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
