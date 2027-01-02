#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P186 从 board.py 拆出的报告页：board.html 渲染与 ⑧ 运行报告

拆出原因：board.py 到 2031 行、44 个函数，⑦ 分镜一步就横跨装配、洗提示词、校验、落盘四件事。
按函数级依赖图（0 个多节点强连通分量）切成 core / plan / shots / episodes / checks / report /
generate 七块，本文件是 report 块。函数体与原文件逐字一致，只是搬了位置。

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
    _render_roll_call_args,
    _shots_args,
)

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
