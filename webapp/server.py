#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
shuohao-studio Web API 服务器
-------------------------------
纯 stdlib，零依赖。提供 HTTP API 供前端调用，
把小说原文一键生成视频。

端口：8765（可通过 --port 修改）

API 端点：
  GET  /                    返回前端 HTML
  GET  /api/config          读取配置
  POST /api/config          保存配置
  POST /api/run             提交任务（阻塞等待完成）
  POST /api/upload/docx     上传并解析 .docx 文件
  GET  /api/job/<id>        查询任务状态（轮询）
  GET  /api/jobs            列出所有任务
  GET  /api/output/<path>   下载产出文件
"""
import sys
import os
import json
import re
import time
import math as _math
import uuid
import subprocess
import shutil
import base64
import hashlib
import random
import copy
import threading
from collections.abc import MutableMapping
from http.server import HTTPServer, ThreadingHTTPServer, BaseHTTPRequestHandler
# 模块级 import：`from urllib.parse import ...` 不会绑定 `urllib` 这个名字，
# 而多处函数体里用 `urllib.error.HTTPError` 兜底，只在函数内 local import 时
# 其它函数会 NameError（曾导致 ④剧本 trimming 直接崩）。这里统一绑定。
import urllib.request
import urllib.error
from urllib.parse import urlparse, parse_qs
# 模型「协议族」注册表：新增模型时按族自动填默认端点 + 提示词模版格式；
# 同时给每个 profile 标注底层 engine（provider），build_provider 据此选适配代码。
import model_families as _mf
from pathlib import Path

# ── 控制台编码兜底（关键稳定性修复）─────────────────────
# Windows 下本进程被 Electron / bat 拉起时，stdout/stderr 落到 GBK(cp936) 代码页；
# 一旦 print 含 emoji（🎬💠✅⚠✓✗ 等）即抛 UnicodeEncodeError 让进程直接崩溃，
# 表现为「8765 起不来 → electron 弹出『Web 服务启动失败』」。这里把流编码统一为
# utf-8 并启用 errors='replace'，保证任何字符都能安全打印、进程永不再因打印崩。
for _stream in (sys.stdout, sys.stderr):
    try:
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        # 极端情况下连 reconfigure 都不可用，退而求其次：后续打印改走 ascii 安全的兜底
        pass

# ── 路径与共享状态：统一定义在 app_state.py（P3a，单一归属避免锁/缓存分裂）──
# 先确保同目录模块可导入（Electron 可能以其它 cwd 拉起 server.py）
if str(Path(__file__).parent.resolve()) not in sys.path:
    sys.path.insert(0, str(Path(__file__).parent.resolve()))
from app_state import (  # noqa: E402
    HERE, PROJECT_ROOT, SKILLS_DIR, SCRIPTS_DIR, NODE,
    CONFIG_FILE, MODELS_FILE, CAST_INTAKES_DIR, CREDENTIALS_FILE, MASTER_KEY_FILE,
    MASTER_KEY_ENV, PLACEHOLDER_KEYS, JOBS_DIR, _config_lock, _proxy_probe_cache,
    _PROXY_PROBE_TTL, KeyPool,
)
# P3b 抽出的无状态模块：可独立 import 单测，不触发 server.lock / JobDB 初始化
from text_utils import (  # noqa: E402
    parse_docx, _repair_json, _loads_llm, _rescue_truncated_json, _close_brackets,
    _normalize_outline, _sanitize_en, _strip_cjk_from_en, _extract_llm_content,
)
from creds import (  # noqa: E402
    get_master_key, _agnes_keymaterial, encrypt_secret, decrypt_secret, resolve_key,
    mask_key, resolve_profile_keys, load_creds_raw, load_creds, load_models,
    visible_creds,
    _proxy_alive, list_profiles, profile_usable, get_fallback_chain,
)
from llm import (  # noqa: E402
    effective_proxy, _llm_spec, _llm_spec_for, _vision_spec, _vision_chat_base,
    _diagnose_img_failure, _llm_spec_chain, _llm_chat, _call_agnes_text,
)
# 角色描述可编辑文本 <-> asset 结构化字段（角色重出改描述用）
from char_desc import describe as _char_desc_describe, apply_description as _char_desc_apply  # noqa: E402
# 电影质感（去 AI 图感）+ 分集合集 的共享实现：避免 webapp 与 CLI 流水线各写一份
sys.path.insert(0, str(SCRIPTS_DIR))
from grade_concat import (  # noqa: E402  (import 依赖 SCRIPTS_DIR 已就位)
    _GRADE_FULL, _GRADE_NOISELESS, _find_ffmpeg, _ffmpeg_run,
    _write_episodes_html, _grade_single_clip, _encode_episode_graded,
    concatenate_episode_videos,
)
# ⑩ QC 判定与重出清单构造（纯函数、无网络/子进程）；「重试失败镜头」在
# tasks 表无生成失败记录时，用它把「QC 未通过」的帧补进重出清单。
from qc_loop import parse_qc_results, plan_regen  # noqa: E402
# 运行时依赖解析 / 预检（ffmpeg、node、Pillow 的可移植定位）。/api/system/deps 用它。
import runtime_deps as _runtime_deps  # noqa: E402
# 世界观设定锚（story bible）：题材/年代/服制/禁现代元素的**单一来源**。
# 任何环节（②角色 / ⑥圣经卡 / ⑦分镜）需要"这是古代中国仙侠世界"这类约束时，一律从这里取。
from story_bible import (  # noqa: E402
    build_bible, bible_block, lint_costume, apply_fixes, fallback_rewrite, generic_look,
)
from cast_anchor import (  # noqa: E402
    resolve_and_remember as _resolve_cast_spec, looks_group as _looks_group_char,
)
# 角色权威造型设定目录说明见 app_state.py（CAST_INTAKES_DIR）。
# LLM 会自动编造配饰（实测给沈砚加了「银色项圈」，而设定是无颈坠），
# 对必须严控一致性的角色，在这里放手写 intake，流水线会优先采用、不再交给 LLM 推断。

# 任务级隔离原语：原子写 / 跨进程独占锁 / 服务单实例锁。
# server.py 既可能被 `python webapp/server.py` 启动，也可能被 Electron 以
# 其它 cwd 拉起；显式把自身目录挂进 sys.path，保证 runlock 一定可导入。
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from runlock import (  # noqa: E402
    atomic_write_text, atomic_write_json, ExclusiveLock, try_singleton_lock,
    _safe_unlink,
)

# ── P4 领域模块：业务实现与 HTTP / 编排解耦（三者都不 import server）──────
from job_runtime import (  # noqa: E402
    _ACTIVE_PROCS, _ACTIVE_PROCS_LOCK, _PipelineCancelled, _TLS, _cancel_job_runtime,
    _check_cancelled, _clear_active_procs, _current_job_id, _job_cancelled, _job_gate_log_dir,
    _job_worker_alive, _kill_proc_tree, _register_proc, _set_current_job, _unregister_proc,
    bind_jobs, run_checked
)
from creative import (  # noqa: E402
    _DETAIL_PARTS, _DETAIL_SLOTS, _GENDER_FEMALE_WORDS, _GENDER_MALE_WORDS, _MAX_DETAILS,
    _OVERRUN_RE, _SHORTFALL_RE, _compose_mob_sheet, _detail_slot_guess, _ensure_en_text,
    _episode_seconds, _extend_script_agnes, _fill_art_scenes, _fill_cast_persona, _fill_source,
    _fit_contain, _fix_cast_gender, _fix_details, _fix_script_gates, _gen_intake_agnes,
    _gen_mob_members, _generate_outline_agnes, _generate_script_agnes,
    _infer_gender_from_source, _match_scene_by_idx, _mob_sheet_valid, _mob_sheet_version_file,
    _normalize_intake, _parse_overrun, _parse_shortfall, _repair_intake_costume,
    _script_validate, _sync_scene_characters, _trim_script_agnes, _with_scene_index
)
from board import (  # noqa: E402
    CAMERA_MOVES_ZH, SHOT_SIZES_ZH, _BANNED_FOR_SHOT, _CAMERA_MOVES_JSCAM, _SHOT_SIZES,
    _STABILITY, _as_int_pair, _assemble_episode, _assign_seconds, _build_blocking,
    _build_h3_zh, _creative_prompt, _distribute_beats, _enrich_agnes_prompts, _ep_cut_count,
    _fix_cut, _generate_keyframes, _generate_storyboard_agnes, _group_segments, _h3_time,
    _line_chars, _merge_staging_blocking, _parse_script_beats,
    _refresh_board_blocking_from_staging, _render_run_reports, _sanitize_shot,
    _script_line_beats, _staging_has_manual_placements, _validate_board,
    generate_videos_for_board
)

# P5：流水线 Step 编排（业务实现已移出 server.py）
from pipeline import build_context, Runner  # noqa: E402
from pipeline_steps import PIPELINE  # noqa: E402


def _is_within(child, parent):
    """判断 child 是否真的位于 parent 目录内（路径语义，非字符串前缀）。

    字符串 startswith 的坑：parent=.../shuohao-studio-next 时，
    .../shuohao-studio-next-evil/x 也会「startswith」成功 → 越权读文件。
    """
    try:
        return Path(child).resolve().is_relative_to(Path(parent).resolve())
    except AttributeError:  # Python < 3.9 兜底
        c = str(Path(child).resolve())
        p = str(Path(parent).resolve())
        return c == p or c.startswith(p + os.sep)


# ── 任务存储：SQLite 主 + JSON 镜像双保险（2026-11-07 起）─────────────
# 旧架构「.jobs/*.json 权威 + jobs.db 并行镜像」会漂移；曾切到「SQLite 唯一」，
# 但 SQLite 静默丢写（schema 索引顺序陷阱 / JobDB 初始化失败 ok=False）会让内存
# 状态不落库、重启丢数据。现改为：每次落库同时写 jobs.db（权威）与
# JOBS_DIR/<jid>.json（镜像），任一成功即不丢；启动时 SQLite 可用则双向对账
# （用 JSON 补回静默丢失的记录、用 SQLite 修齐镜像），SQLite 彻底不可用则从
# JSON 镜像全量恢复内存。本质是「加回原来的 JSON 存储方式做双保险 + 同步」。
# ★ P6（2026-11-08）：以上「有 I/O / 锁副作用」的组装动作全部收进 init_runtime()。
#   模块导入时只准备纯内存占位 —— import server 不再 mkdir、不抢 server.lock、
#   不建 jobs.db、不跑迁移、不起线程。领域函数与 HTTP handler 因此可以直接
#   import 单测，验证不必再用 AST 把函数抠到隔离 globals 里 exec。
from jobdb import JobDB  # noqa: E402

jobs_lock = threading.Lock()      # 纯内存，无副作用
JOBDB = None                      # init_runtime() 里绑定 JobDB 实例
_SERVER_SINGLETON = None          # init_runtime() 里取得单实例锁
_RUNTIME_READY = False            # 显式组装是否完成（重入保护）


def init_runtime(jobs_dir=None):
    """P6 Composition Root：显式组装运行时资源，只由 main()（或单测）调用。

    import 本模块不会执行这里任何一行。顺序硬约束：先 mkdir → 先取单实例锁，
    再打开 SQLite（否则第二个 server.py 会在 bind 端口前把 running 任务标 error）。
    返回 True 表示组装完成；False 表示已有实例在跑，调用方应直接退出。
    """
    global JOBS_DIR, JOBDB, _SERVER_SINGLETON, _RUNTIME_READY
    if _RUNTIME_READY:
        return True
    import app_state as _app_state
    if jobs_dir is not None:
        JOBS_DIR = Path(jobs_dir)
        # app_state 是路径常量的单一归属；board.py 按值绑定过 JOBS_DIR，一并显式注入
        _app_state.JOBS_DIR = JOBS_DIR
        import board as _board
        _board.JOBS_DIR = JOBS_DIR
    else:
        JOBS_DIR = _app_state.JOBS_DIR
    JOBS_DIR.mkdir(parents=True, exist_ok=True)

    # ★ 单实例锁必须在打开 jobs.db 之前取得。取锁失败立刻返回，连库都不碰，
    #   避免第二个进程跑迁移/对账写脏主服务的 jobs.db（旧版取锁失败仍会建库）。
    #   锁是文件句柄级的，进程被强杀会自动释放，不会留下陈旧锁文件。
    _SERVER_SINGLETON = try_singleton_lock(JOBS_DIR / "server.lock")
    if _SERVER_SINGLETON is None:
        return False

    JOBDB = JobDB(JOBS_DIR / "jobs.db")
    if not JOBDB.ok:
        print("   ⚠ SQLite 任务库初始化失败：%s（任务状态将无法持久化）" % JOBDB._last_error)
    try:
        # 库完全为空时先把历史 JSON 灌进来（全新安装/删库重建的场景）
        _migrated = JOBDB.migrate_from_jobs_dir(JOBS_DIR)
        if _migrated:
            print("   ⓘ 已从 .jobs/*.json 迁移 %d 个任务到 SQLite" % _migrated)
        # 一次性收敛：JSON 里的任务成为唯一 active 集合，DB 里其余历史镜像软归档
        _imp, _arch, _ran = JOBDB.consolidate_from_json(JOBS_DIR)
        if _ran:
            print("   ⓘ SQLite 单源切换：%d 条 active，%d 条历史镜像已软归档（数据未删）"
                  % (_imp, _arch))
    except Exception as _e:
        print("   ⚠ 任务库迁移异常：%s" % str(_e)[:200])

    # JobStore 对象身份在 import 时就固定并已注入取消层；这里只换 db，绝不换对象，
    # 否则 job_runtime.jobs / pipeline 会指向旧 store，状态静默分裂。
    jobs.bind_db(JOBDB)
    _RUNTIME_READY = True
    return True


class JobStore(MutableMapping):
    """任务表的 DB 代理，让几十处 `jobs[...]` 用法保持原样但持久化唯一走 SQLite。

    - 磁盘：`jobs.db` 的 jobs 表（唯一权威）。
    - 内存：`_cache` 是同一批 job dict 的共享引用，HTTP 线程 / pipeline worker /
      看门狗都改同一个对象；`_thread`、`_cancel`、`_proc` 这类不可序列化的运行时
      字段只存在这里，upsert_job 走白名单，不会尝试写进 DB。
    - 赋值 / 删除立即落库，避免「改了内存忘了 _save_job」导致重启丢状态。
    - `clear()` 被刻意覆写为「只清缓存」：MutableMapping 默认实现会逐条 pop，
      启动重载时那会把整个数据库删空。
    """

    def __init__(self, db=None):
        # P6：导入期先造空壳（零 I/O），db 由 init_runtime() 通过 bind_db() 注入
        self._db = db
        self._cache = {}

    def bind_db(self, db):
        """P6：显式注入 JobDB，保持 JobStore 对象身份不变。

        取消层（job_runtime）与编排层（pipeline）持有的是同一个 store 引用，
        换 db 时绝不能换成新 store，否则两处状态静默分裂。
        """
        self._db = db
        return self

    def __getitem__(self, jid):
        return self._cache[jid]

    def __setitem__(self, jid, job):
        job.setdefault("id", jid)
        self._cache[jid] = job
        # 双保险落库（SQLite + JSON 镜像），SQLite 不可用也不静默丢状态
        _save_job(jid, job)

    def __delitem__(self, jid):
        del self._cache[jid]
        try:
            self._db.delete_job(jid)
        except Exception:
            pass

    def __iter__(self):
        return iter(self._cache)

    def __len__(self):
        return len(self._cache)

    def __repr__(self):
        return "<JobStore %d jobs, db=%s>" % (
            len(self._cache), getattr(self._db, "db_path", None))

    def clear(self):
        """只清运行态缓存，绝不动数据库（启动重载用）。"""
        self._cache.clear()

    def reload(self, include_archived=False):
        """从唯一数据源重新加载 active 任务到内存缓存。"""
        self._cache = {j["id"]: j for j in self._db.list_active_jobs(include_archived)}
        return len(self._cache)


jobs = JobStore(JOBDB)   # P6：先造空壳；init_runtime() 里 bind_db() 只换 db 不换对象

# P4：把同一个 JobStore 引用注入取消层，避免 job_runtime 与 server 状态分裂。
# P6：改在导入期完成注入（纯赋值、零副作用）；之后 bind_db() 不改变对象身份。
bind_jobs(jobs, jobs_lock)


def _job_file(jid):
    """历史 JSON 备份路径（仅删除遗留备份时用，不再作为数据源）。"""
    return JOBS_DIR / f"{jid}.json"


# 持久化到 .jobs 时，只保留「流水线参数」类配置，绝不存 api_key / api_keys 等密钥。
# 重启续跑时，密钥改由 load_config()（当前 config.json / 环境变量）重新提供，
# 流水线参数由这里落盘的 sanitized config 覆盖默认值，保证续跑的集数/画风等与原任务一致。
_PIPELINE_CFG_KEYS = [
    "default_episodes", "default_duration", "default_episode_seconds",
    "default_genre", "default_look",
    "default_resolution", "default_duration_seconds", "skip_scene_props",
    "skip_video_generation", "skip_drift_qc", "force_restage", "video_grade",
    "episode_grade", "video_first_frame", "character_full_turn_views",
    "ten_view_refs", "ten_view_mode", "ten_view_direct_priority", "https_proxy",
    # ⑧关键帧的角色参考图来源：classic（默认，face-front/front-full）| tenview（十视图派生的单人参考图）
    "keyframe_ref_source",
    # 漂移检测（⑩）预算：按规模动态算的基础上允许手动覆盖
    "drift_qc_timeout", "drift_qc_concurrency", "drift_qc_per_check_timeout",
    "drift_qc_api_base", "drift_qc_model",
    # ⑫ 成片 TTS：配置中心 defaults.tts_profile 为准；任务级显式覆盖要在续跑时保住。
    # 注意 tts_key 是密钥，绝不在此持久化（沿用上方「密钥由 load_config 重新提供」的约定）。
    "tts_engine", "tts_voice", "skip_finalize_audio",
    # ⑩ QC 闭环：自动重出轮数 / 未通过时的门禁策略 / 误报容忍帧数
    "qc_regen_rounds", "qc_fail_action", "qc_block_max_fails",
    # LLM 调用超时/重试/总预算；逐集并发路数（④剧本 / ⑦分镜切镜，1=串行）
    "llm_timeout", "llm_tries", "llm_total_budget", "llm_concurrency",
    # 并发（多线程）旋钮：⑧关键帧出图 / ⑥十视图 composite 分格；配置页可设
    "keyframe_concurrency", "tenview_concurrency",
    # ②角色档案分批合并：每 K 个角色一次 LLM 调用（减少请求数；1=旧逐角色串行，cap 8）
    "cast_persona_batch",
    # ⑦切镜按镜头配方卡构图（默认开；0=不引用配方，行为等价旧版）
    "recipe_assign",
]


def _sanitize_cfg(cfg):
    if not isinstance(cfg, dict):
        return {}
    return {k: cfg[k] for k in _PIPELINE_CFG_KEYS if k in cfg}


def _persist_safe(job):
    """生成可入库的浅副本：config 脱敏、stage_plan 兜底。

    JobStore.__setitem__ 与 _save_job 共用，确保「唯一数据源」之后再没有人
    把 load_config() 里的 api_key / api_keys 顺手写进 jobs.db。
    `_` 前缀的运行时对象（_thread/_cancel/_proc）由 upsert_job 白名单挡掉。
    """
    safe = dict(job)
    cfg = safe.get("config")
    if isinstance(cfg, dict):
        safe["config"] = _sanitize_cfg(cfg)
        if not safe.get("stage_plan"):
            safe["stage_plan"] = list(cfg.get("stage_plan") or [])
    return safe


def _mirror_job_json(jid, job):
    """双保险：把任务状态原子写入 JOBS_DIR/<jid>.json 镜像。

    SQLite 不可用 / 静默失败时，这是唯一可回读的数据源；启动时与 SQLite
    双向对账（_sync_job_mirrors），把库里静默丢掉的记录补回，避免单点损坏丢数据。
    原子写：先写临时文件再 os.replace，绝不让读取方看到半成品。

    ⚠ 不要在 replace 之前 unlink 旧文件（2026-11-17 修）：
    os.replace 本身就原子覆盖目标，不需要先删。
    而在 WorkBuddy 环境里服务进程带着 PYTHONPATH=.../vendor/shim，
    sitecustomize.py 会劫持 os.unlink/os.remove → 走 safe-delete 守卫；
    同一 session 下的删除计数累积到阈值后守卫返回非零，
    sitecustomize 用 raise SystemExit(1) 表达「需要确认」——
    SystemExit 不是 Exception 子类，except Exception 捕不到，
    于是「保存任务状态」这一步会把整个线程静默杀掉：
    看门狗线程与 job 线程同时消失、job 永远挂在 running、
    .jobs/_<jid>.json.tmp 残留、没有任何 traceback。
    去掉 unlink 后整条保存链路不再触发删除守卫。
    """
    try:
        safe = _persist_safe(job)
        for k in list(safe.keys()):
            if k.startswith("_"):
                safe.pop(k, None)   # _thread/_cancel/_proc 不可序列化，只在内存
        tmp = JOBS_DIR / ("_%s.json.tmp" % jid)
        tmp.write_text(json.dumps(safe, ensure_ascii=False), encoding="utf-8")
        final = JOBS_DIR / ("%s.json" % jid)
        # os.replace 原子覆盖，无需先 unlink（见上方说明）。
        os.replace(str(tmp), str(final))
        return True
    except Exception as e:
        print("   ⚠ 任务 %s JSON 镜像写失败：%s" % (jid, str(e)[:120]))
        return False
    except SystemExit as e:
        # SystemExit 不属于 Exception，但同样不能让它杀掉线程
        # （safe-delete 守卫用 SystemExit 表达「需要确认」）。
        print("   ⚠ 任务 %s JSON 镜像写被守卫中断：%s" % (jid, str(e)[:120]))
        return False


def _save_job(jid, job):
    """双保险写库：SQLite 优先；任一成功即不丢。

    SQLite 写失败时回退 JSON 镜像（启动对账会补回 SQLite）；两者都失败才真丢，
    此时会告警。不再静默吞掉写库异常。
    """
    job.setdefault("id", jid)
    db_ok = False
    try:
        db_ok = JOBDB.upsert_job(_persist_safe(job))
    except Exception as e:
        print("   ⚠ 任务 %s SQLite 写失败：%s（已回退 JSON 镜像）" % (jid, str(e)[:160]))
    except SystemExit as e:
        # safe-delete 守卫的 SystemExit：写库链路里任何一步都不能把调用方线程带走。
        print("   ⚠ 任务 %s SQLite 写被守卫中断：%s" % (jid, str(e)[:160]))
    try:
        json_ok = _mirror_job_json(jid, job)
    except SystemExit as e:
        print("   ⚠ 任务 %s JSON 镜像写被守卫中断：%s" % (jid, str(e)[:160]))
        json_ok = False
    if not db_ok and json_ok:
        print("   ⓘ 任务 %s 已落 JSON 镜像（SQLite 不可用时可恢复）" % jid)
    return db_ok or json_ok


def _load_from_json_mirrors():
    """SQLite 彻底不可用时，从 JSON 镜像全量恢复到内存（不触盘、不丢数据）。"""
    import glob
    n = 0
    for fp in glob.glob(str(JOBS_DIR / "*.json")):
        try:
            d = json.loads(Path(fp).read_text(encoding="utf-8"))
        except Exception:
            continue
        jid = d.get("id") or Path(fp).stem
        if d.get("archived"):
            continue
        d["id"] = jid
        for k in list(d.keys()):
            if k.startswith("_"):
                d.pop(k, None)
        jobs._cache[jid] = d
        n += 1
    print("   ⓘ SQLite 不可用：已从 JSON 镜像恢复 %d 个活跃任务到内存" % n)


def _sync_job_mirrors():
    """启动对账：SQLite（权威）与 JOBS_DIR/<jid>.json 镜像互相补齐最新版。

    修复历史「SQLite 静默丢写」导致库里缺记录、或 JSON 镜像落后于 SQLite 的问题。
    仅对未归档任务做双向同步；归档记录不动（避免复活历史镜像）。
    """
    import glob
    json_jobs = {}
    for fp in glob.glob(str(JOBS_DIR / "*.json")):
        try:
            d = json.loads(Path(fp).read_text(encoding="utf-8"))
        except Exception:
            continue
        if d.get("archived"):
            continue
        json_jobs[d.get("id") or Path(fp).stem] = d
    for jid, job in list(jobs.items()):   # jobs 此时 = SQLite active
        jj = json_jobs.pop(jid, None)
        lu_db = float(job.get("last_update", 0) or 0)
        if jj is None:
            _mirror_job_json(jid, job)            # SQLite 新 → 写 JSON
        else:
            lu_json = float(jj.get("last_update", 0) or 0)
            if lu_json > lu_db:
                try:                              # JSON 更新（SQLite 曾静默丢写）→ 补回
                    JOBDB.upsert_job(_persist_safe(jj))
                    jobs[jid] = JOBDB.get_active_job(jid) or job
                except Exception:
                    pass
            else:
                _mirror_job_json(jid, job)        # SQLite 新/等 → 修齐 JSON
    for jid, jj in json_jobs.items():             # 仅 JSON 有、SQLite 无 → 补回
        try:
            JOBDB.upsert_job(_persist_safe(jj))
        except Exception:
            pass


def _delete_job_record(jid):
    """从唯一数据源删除任务；顺带清理历史 .json 备份，避免两份数据再分叉。"""
    try:
        JOBDB.delete_job(jid)
    except Exception:
        pass
    f = _job_file(jid)
    if f.exists():
        _safe_unlink(f)   # 删不掉就留着，不影响 SQLite 里的权威记录


# ── 多任务隔离：产出目录独占占用（进程内 + 跨进程）────────────────────
# 用户会同时跑好几个不同任务。内存态由 jobs_lock 保护，但文件系统此前没有锁：
# 秒级时间戳目录名会碰撞，六步向导 / 重启 / 单集重跑又会「按设计」复用同一个
# output_dir，两路 run_pipeline 就能同时写同一份 outline/board/frames/report。
# 这里给每个产出目录加独占占用：
#   * 进程内：_run_owners 记录 key -> {jid, ref, lock, label}
#   * 跨进程：run 目录内 .run.lock 的文件句柄独占锁（进程退出自动释放）
# 同一个 jid 的内部动作（主任务 + 失败镜头重试）用 ref 计数重入；
# 不同 jid 一律拒绝，前端拿到 409 与占用者 id，绝不静默串数据。
_run_guard_lock = threading.Lock()
_run_owners = {}                        # run_key -> {"jid","ref","lock","label"}
_restart_inflight = set()               # 手动重启 vs 看门狗 fallback 的互斥
_log_lock = threading.Lock()             # 全局异常日志的追加


def _dir_job_owner(output_dir):
    """读产出目录归属的 jid（acquire_run 写入的 .jobid）。

    用于「复用已结束任务目录」的防误覆盖检测：若目录里已记着别的 jid，
    且本次不是续跑/阶段运行，就在 /api/run 处自动加 -<新jid> 后缀另起目录，
    避免把旧任务的成果覆盖掉。无标记（空目录/早期版本目录）返回 ''。
    """
    try:
        p = Path(output_dir) / ".jobid"
        if p.exists():
            return p.read_text(encoding="utf-8").strip()
    except Exception:
        pass
    return ""


def _run_key(output_dir):
    """把路径规范化成占用表 key：绝对 + Windows 大小写不敏感 + 去尾分隔符。"""
    try:
        p = str(Path(output_dir).resolve())
    except Exception:
        p = str(output_dir)
    p = p.rstrip("/\\")
    return p.lower() if os.name == "nt" else p


def _new_job_id():
    """生成不与现有任务冲突的 id（uuid4 截 8 位，碰撞时重抽）。"""
    while True:
        jid = str(uuid.uuid4())[:8]
        with jobs_lock:
            if jid not in jobs:
                return jid


def acquire_run(output_dir, jid, label=""):
    """占用产出目录，返回 (ok, msg)。同一 jid 重入计数，不同 jid 拒绝。"""
    key = _run_key(output_dir)
    with _run_guard_lock:
        owner = _run_owners.get(key)
        if owner and owner["jid"] != jid:
            return False, ("产出目录正被任务 %s 占用（%s），请等它结束或换一个目录"
                           % (owner["jid"], owner.get("label") or "运行中"))
        if owner:
            owner["ref"] += 1
            return True, ""
        try:
            Path(output_dir).mkdir(parents=True, exist_ok=True)
        except Exception as e:
            return False, "产出目录无法创建：%s" % str(e)[:160]
        lk = ExclusiveLock(Path(output_dir) / ".run.lock")
        if not lk.acquire():
            return False, "产出目录正被另一个服务进程占用（.run.lock 已加锁），请稍后重试"
        # 标记目录归属当前 jid：用于「复用已结束任务目录」的防误覆盖检测。
        # 仅在本进程已取得独占后才写，避免与并发占用者互相覆盖。
        try:
            (Path(output_dir) / ".jobid").write_text(jid, encoding="utf-8")
        except Exception:
            pass
        _run_owners[key] = {"jid": jid, "ref": 1, "lock": lk, "label": label}
        return True, ""


def release_run(output_dir, jid):
    """释放占用；只减本 jid 的计数，归零才真正放开跨进程锁。"""
    key = _run_key(output_dir)
    lk = None
    with _run_guard_lock:
        owner = _run_owners.get(key)
        if not owner or owner["jid"] != jid:
            return False
        owner["ref"] -= 1
        if owner["ref"] <= 0:
            _run_owners.pop(key, None)
            lk = owner["lock"]
    if lk is not None:
        lk.release()
    return True


def run_owner(output_dir):
    key = _run_key(output_dir)
    with _run_guard_lock:
        o = _run_owners.get(key)
        return dict(o) if o else None


def _run_conflicts(output_dir, jid):
    """有没有别的活跃任务占用这个目录。

    只查本进程的占用表（所有 worker 都经 acquire_run 登记），不再查 jobs 表：
    本函数可能在 jobs_lock 内被调用，再取同一把普通 Lock 会自锁。跨进程的
    占用由 .run.lock 文件句柄锁在 acquire_run 里判定。
    """
    owner = run_owner(output_dir)
    if owner and owner["jid"] != jid:
        return owner["jid"]
    return ""


def _find_char_asset(out_dir, role):
    """按角色名定位 cast/<角色>/asset.json（与单项重出的定位规则一致）。

    先按 cast.json 对齐别名，再在 cast/ 下按目录名/asset.name 匹配；找不到返回 None。
    """
    cast_dir = Path(out_dir) / "cast"
    role_name = str(role or "").strip()
    cast_json = Path(out_dir) / "characters" / "cast.json"
    if cast_json.exists():
        try:
            cd = json.loads(cast_json.read_text(encoding="utf-8"))
            for c in cd.get("characters") or []:
                if str(c.get("name") or "") == role_name or str(c.get("id") or "") == role_name:
                    role_name = str(c.get("name") or role_name)
                    break
        except Exception:
            pass
    # 1) 直接按角色名做目录名
    direct = cast_dir / role_name / "asset.json"
    if direct.exists():
        return direct
    # 2) 扫描所有 asset.json 按 name 匹配
    if cast_dir.is_dir():
        for cand in cast_dir.glob("*/asset.json"):
            try:
                a = json.loads(cand.read_text(encoding="utf-8"))
            except Exception:
                continue
            if str(a.get("name") or "") == role_name:
                return cand
    return None



def _job_log_dir(output_dir):
    """每任务独立日志目录；失败时退回 webapp/ 下的兜底目录。"""
    try:
        d = Path(output_dir)
        d.mkdir(parents=True, exist_ok=True)
        return str(d)
    except Exception:
        return str(HERE)


def _log_pipeline_error(jid, output_dir, text):
    """异常堆栈写进本任务自己的目录；全局日志只留一行带 jid 的索引。"""
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    with _log_lock:
        try:
            with open(os.path.join(_job_log_dir(output_dir), ".pipeline_err.log"),
                      "a", encoding="utf-8") as f:
                f.write("=== %s %s ===\n%s\n" % (jid, stamp, text))
        except Exception:
            pass
        try:
            with open(os.path.join(str(HERE), ".pipeline_err.log"),
                      "a", encoding="utf-8") as f:
                f.write("%s 任务 %s 异常，详见 %s/.pipeline_err.log\n"
                        % (stamp, jid, _run_key(output_dir)))
        except Exception:
            pass


def _job_output_flags(rel):
    """任务产出目录里「报告/分镜报告/合集页」是否真的存在。

    以前前端只要看到 output 就无条件生成 target=_blank 链接，文件没生成时
    点开新标签只回一句 JSON 404，用户会以为「报告按钮坏了/点了没反应」。
    这里把可用性一并下发给前端，让它把未生成的入口显示成禁用态。
    """
    out = {"output_name": "", "report_ready": False,
           "storyboard_report_ready": False, "staging_report_ready": False,
           "episodes_ready": False}
    if not rel:
        return out
    try:
        base = (PROJECT_ROOT / rel).resolve()
        if not _is_within(base, PROJECT_ROOT):
            return out
        out["output_name"] = base.name
        out["report_ready"] = (base / "report.html").is_file()
        out["storyboard_report_ready"] = (base / "storyboard" / "storyboard-report.html").is_file()
        out["staging_report_ready"] = (base / "staging" / "staging-report.html").is_file()
        out["episodes_ready"] = (base / "frames" / "episodes.html").is_file()
    except Exception:
        pass
    return out


# ── 主任务 / 子任务层级 ─────────────────────────────────
# 六步向导单步重跑、重启续跑都会「沿用同一个 output 目录 + 新建一条任务记录」。
# 以前所有记录平级，列表里分不清哪个是主任务，详情也都指向同一份报告，看起来像重复任务。
# 现在按「产出目录」分组：最早的一条是 main，后续都是它的子任务（stage / restart）。
def _job_tree_meta(job):
    cfg = job.get("config") or {}
    return {
        "parent_id": job.get("parent_id") or "",
        "run_kind": job.get("run_kind") or "main",
        "stage_plan": list(job.get("stage_plan") or cfg.get("stage_plan") or []),
        "mode": job.get("mode") or "auto",
    }


def _looks_like_stage_run(job):
    """老记录的 stage_plan 被脱敏白名单过滤掉了，用「(阶段跳过)」步骤反推。"""
    if (job.get("config") or {}).get("stage_plan"):
        return True
    return any("(阶段跳过)" in str(s.get("name") or "")
               for s in (job.get("steps") or []))


def _same_output(rel_a, rel_b):
    return str(rel_a or "").replace("\\", "/").rstrip("/") == \
           str(rel_b or "").replace("\\", "/").rstrip("/")


def _resolve_parent(output_rel, stage_plan=None):
    """新建任务时判定它该挂到谁下面；必须在 jobs_lock 内调用。"""
    key = str(output_rel or "").replace("\\", "/").rstrip("/")
    if not key:
        return "", "main"
    group = sorted(
        ((str(j.get("started_at") or ""), jid) for jid, j in jobs.items()
         if jid and _same_output(j.get("output_rel"), key) and not j.get("parent_id")),
        key=lambda it: it[0],
    )
    if not group:
        return "", "main"
    return group[0][1], ("stage" if stage_plan else "restart")


def _inherit_run_params(cfg, data, parent_id, glob_cfg):
    """同一 run 续跑 / 跑下一阶段时，继承主任务实际用的参数（尤其单集时长、集数）。

    历史坑：前端表单里的单集时长只活在 DOM 里，而 episodeSeconds 的默认值写死在
    index.html（value="120"），全站没有一处赋过值 → 页面一刷新，输入框就回到 120；
    续跑请求带过来的是「被重置后的默认值」，后端 cfg = load_config() 又正好是 120，
    于是 90 秒的任务被静默改成了 120 秒（实测：主任务 90s，前 3 个子任务 90s，
    第 4 个起变 120s）。

    规则：
      0. 前端续跑时会直接把主任务的完整 config 作为 base 传回（含 _cfg_override 标记）；
         若前端已发 _cfg_override=1 → 不再对任何字段做强制覆盖（用户已明确控制）。
      1. 请求没带的键 → 用主任务的值
      2. 请求带了但恰好等于全局默认值、主任务值不同、且没有显式 _cfg_override
         → 判为「表单被重置」，仍用主任务的值
      3. 其余（用户明确改了 / 全新任务）→ 用请求的值

    只取 _PIPELINE_CFG_KEYS 白名单里的键：主任务 config 在内存里含 api_key，
    绝不能整份继承。
    """
    if not parent_id:
        return
    pcfg = (jobs.get(parent_id) or {}).get("config") or {}
    if not pcfg:
        return
    override = bool(data.get("_cfg_override"))
    for k in _PIPELINE_CFG_KEYS:
        if k == "stage_plan":
            continue
        pv = pcfg.get(k)
        if pv in (None, ""):
            continue
        if k in data:
            if override:
                continue          # 用户明确改过 → 听用户的
            gv = glob_cfg.get(k)
            # 兼容 bool：float(True)=1.0/float(False)=0.0 语义正确但写法脆弱；
            # 改为直接比较，与类型无关
            dv = data[k]
            try:
                same_as_global = dv == gv
                diff_from_parent = dv != pv
            except TypeError:
                same_as_global = diff_from_parent = False
            if same_as_global and diff_from_parent:
                cfg[k] = pv          # 表单被重置 → 回到主任务的值
            # 否则保留请求值（用户明确改了）
        else:
            cfg[k] = pv              # 请求没带 → 继承主任务


def _collect_descendants(root_ids):
    """沿 parent_id 递归收集整棵子树（不含 root 自身），BFS + seen 防脏数据成环。

    分步/续跑任务可能又挂了新的分步/续跑（列表详情里已有 8 层 BFS），只收直接一层
    会留下孙任务孤儿。必须在 jobs_lock 内调用。
    """
    out, seen = [], set(root_ids)
    queue = [str(x) for x in root_ids]
    while queue:
        cur = queue.pop(0)
        for cid, c in jobs.items():
            if not cid or cid in seen:
                continue
            if (c.get("parent_id") or "") == cur:
                seen.add(cid)
                out.append(cid)
                queue.append(cid)
    return out


def _living_ancestor(cid, deleted_ids):
    """找该任务往上第一个仍存活的祖先 id；整条链都断了返回 ''。"""
    seen = {cid}
    cur = jobs.get(cid)
    while cur:
        pid = cur.get("parent_id") or ""
        if not pid or pid in seen:
            return ""
        if pid not in deleted_ids and pid in jobs:
            return pid
        seen.add(pid)
        cur = jobs.get(pid)
    return ""


def _reparent_orphans(deleted_ids):
    """级联删除后，把「父已删但自己还在」的记录重新挂好，避免列表出现孤儿主任务。

    正常情况下整棵子树都被删光，会走到这里的只有运行中（被取消而保留）的任务：
    worker 仍在跑时绝不能 pop，否则 _is_cancelled() 读不到标记会一路跑完。
    有存活祖先就挂回祖先；整条链都断了才按产出目录归组，最早的一条升为主。
    必须在 jobs_lock 内调用。
    """
    if not deleted_ids:
        return 0
    orphans = [(cid, j) for cid, j in jobs.items()
               if cid not in deleted_ids and (j.get("parent_id") or "") in deleted_ids]
    if not orphans:
        return 0
    rootless = []
    changed = 0
    for cid, j in orphans:
        anchor = _living_ancestor(cid, deleted_ids)
        if anchor:
            j["parent_id"] = anchor
            if j.get("run_kind") == "main":
                j["run_kind"] = "stage" if _looks_like_stage_run(j) else "restart"
        else:
            rootless.append((str(j.get("started_at") or ""), cid, j))
    groups = {}
    for _, cid, j in rootless:
        key = str(j.get("output_rel") or "").replace("\\", "/").rstrip("/") or cid
        groups.setdefault(key, []).append((str(j.get("started_at") or ""), cid, j))
    for members in groups.values():
        members.sort(key=lambda it: (it[0], it[1]))
        new_main = members[0][1]
        for idx, (_, cid, j) in enumerate(members):
            if idx == 0:
                j["parent_id"] = ""
                j["run_kind"] = "main"
            else:
                j["parent_id"] = new_main
                if j.get("run_kind") == "main":
                    j["run_kind"] = "stage" if _looks_like_stage_run(j) else "restart"
    for cid, j in orphans:
        _save_job(cid, j)
        changed += 1
    return changed


def _delete_jobs_cascade(target_ids, clear_all=False):
    """删除任务 = 删除它和它的整棵子树（分步/续跑/孙任务），不再把子任务扶正为主任务。

    以前删主任务会调用 _reparent_children 把最早的子任务提升成 main，用户看到的是
    「主任务删了、下面子任务顶上来」，观感就像根本没删。现在主任务一旦删除，同目录
    的所有重跑记录一并删除 —— 它们共用同一份产出目录，本来也不该单独留在列表里。

    例外（沿用既有语义，不能破坏运行时安全）：运行中/worker 仍活着的任务只标记取消、
    保留记录，否则 pop 掉后 _is_cancelled() 失效，后台会把剩余步骤全跑完。
    clear_all（清空列表）继续跳过运行中任务，只清已结束的。

    必须在 jobs_lock 内调用。返回统计 dict。
    """
    if clear_all:
        # 清空本身已覆盖全部任务，不需要再扩展后代
        targets = list(jobs.keys())
        explicit = set(targets)
    else:
        explicit = {str(x) for x in target_ids}
        # 只有「会被真正删除」的任务才作为级联根：显式选中的运行中任务只是停止、
        # 主记录还在，它的子任务不该被顺手删掉。
        deletable_roots = []
        for x in target_ids:
            j = jobs.get(str(x))
            if j and j.get("status") != "running" and not _job_worker_alive(j):
                deletable_roots.append(str(x))
        targets = list(dict.fromkeys(
            [str(x) for x in target_ids] + _collect_descendants(deletable_roots)))
    deleted = cascade = cancelled = skipped_running = 0
    deleted_ids = set()
    for jid in targets:
        job = jobs.get(jid)
        if not job:
            continue
        if job.get("status") == "running" or _job_worker_alive(job):
            if clear_all:
                # 清空只清理已结束的任务，绝不顺手杀掉正在产出中间产物的任务
                skipped_running += 1
                continue
            job["status"] = "cancelled"
            job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            _cancel_job_runtime(jid, job)
            _save_job(jid, job)
            cancelled += 1
            continue
        jobs.pop(jid, None)       # 从 jobs.db 删除
        _delete_job_record(jid)   # 清历史 .json 备份
        deleted_ids.add(jid)
        if jid in explicit:
            deleted += 1
        else:
            cascade += 1
    promoted = _reparent_orphans(deleted_ids)
    return {"deleted": deleted, "cascade": cascade, "cancelled": cancelled,
            "skipped_running": skipped_running, "promoted": promoted}


def _backfill_job_tree():
    """把历史（无 parent_id）任务按产出目录归组，补齐主/子关系。幂等，可重复启动。"""
    groups = {}
    for jid, j in jobs.items():
        if not jid or not j.get("output_rel"):
            continue
        key = str(j["output_rel"]).replace("\\", "/").rstrip("/")
        groups.setdefault(key, []).append((jid, j))
    changed = 0
    for members in groups.values():
        members.sort(key=lambda it: (str(it[1].get("started_at") or ""), it[0]))
        main_id = members[0][0]
        for jid, j in members:
            need = False
            if jid == main_id:
                # 顶层任务也要显式写 parent_id="" / stage_plan=[]，
                # 否则 JSON 里缺字段，接口每次都要靠 .get 兜底，SQLite 镜像也不整齐。
                if j.get("parent_id") != "":
                    j["parent_id"] = ""; need = True
                if j.get("run_kind") != "main":
                    j["run_kind"] = "main"; need = True
                if "stage_plan" not in j:
                    j["stage_plan"] = []; need = True
            else:
                if j.get("parent_id") != main_id:
                    j["parent_id"] = main_id; need = True
                # 早期 _save_job 会把 run_kind 默认写成 "main"，只判空会漏掉这类记录
                if not j.get("run_kind") or j.get("run_kind") == "main":
                    j["run_kind"] = "stage" if _looks_like_stage_run(j) else "restart"
                    need = True
                if "stage_plan" not in j:
                    j["stage_plan"] = list((j.get("config") or {}).get("stage_plan") or [])
                    need = True
            if need:
                _save_job(jid, j)
                changed += 1
    if changed:
        print(f"   ⓘ 已为 {changed} 条历史任务补上主/子层级（同一产出目录共用主任务）")
    return changed


def _load_jobs():
    """启动时加载任务状态（双保险数据源）。

    - SQLite 可用：从 jobs.db 加载 active 任务，再与 JSON 镜像双向对账，把静默
      丢失的记录补回 SQLite；
    - SQLite 不可用：从 JOBS_DIR/<jid>.json 镜像全量恢复内存，绝不空库启动。
    【重启残留清理】上次进程强杀遗留的「僵尸 running」标 error 并写双保险落库。
    """
    jobs.clear()          # 只清运行态缓存，绝不删库
    if not JOBDB.ok:
        # ★ 双保险：SQLite 彻底不可用，从 JSON 镜像恢复，绝不空库启动
        _load_from_json_mirrors()
    else:
        jobs.reload()          # 从 SQLite 全量加载 active 记录
        _sync_job_mirrors()    # 与 JSON 镜像对账：补回静默丢失的记录 / 修齐镜像
    reaped = 0
    for jid, job in list(jobs.items()):
        if job.get("status") == "running":
            job["status"] = "error"
            job["finished_at"] = job.get("finished_at") or time.strftime("%Y-%m-%d %H:%M:%S")
            errs = list(job.get("errors") or [])
            errs.append("任务在上一次服务进程退出时被中断（非正常结束），进度已保留，可重新发起")
            job["errors"] = errs
            _save_job(jid, job)   # 双保险落库
            reaped += 1
    if reaped:
        print(f"   ⚠ 清理了 {reaped} 个上次进程遗留的「运行中」任务（已标记为失败）")
    _backfill_job_tree()
    if JOBDB.ok:
        try:
            archived = JOBDB.job_count() - JOBDB.active_job_count()
            if archived:
                print(f"   ⓘ 另有 {archived} 条历史镜像已软归档（保留在库，列表默认不显示）")
        except Exception:
            pass
    return len(jobs)


# ── 看门狗：防止任务永久卡在「运行中」 ──────────────────
WATCHDOG_INTERVAL = 60          # 巡检周期（秒）
WATCHDOG_STALL_SEC = 45 * 60    # 连续多久没有进度更新就判定卡死
FALLBACK_MAX_RESTARTS = 100      # 兜底守护单次任务最多自动续跑次数（防死循环）
FALLBACK_COOLDOWN_SEC = 15       # 失败转 error 后至少冷却 N 秒再自动续跑（避免快速失败空转）


def _watchdog_loop():
    """后台巡检：①工作线程已死但状态没落盘 → 判失败；②长期无进度 → 判卡死；
    ③开启了「兜底守护」且已 error/cancelled 的任务 → 自动重启续跑（不干等死模型）。

    ①② 以前都只能靠人肉发现；③ 是把原先「常驻外部脚本」内建进 webapp，
    且仅对显式开启兜底的任务生效 —— 不开启就不会自动动任何任务。
    """
    while True:
        try:
            time.sleep(WATCHDOG_INTERVAL)
            now = time.time()
            fallback_candidates = []
            with jobs_lock:
                for jid, job in list(jobs.items()):
                    if job.get("status") == "running":
                        th = job.get("_thread")
                        if th is not None and not th.is_alive():
                            job["status"] = "error"
                            job["errors"] = list(job.get("errors") or []) + [
                                "任务线程已退出但没有写入结果（可能被异常终止），已标记失败"]
                            job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                            job["last_update"] = now
                            _save_job(jid, job)
                            continue
                        last = float(job.get("last_update") or 0)
                        if last and (now - last) > WATCHDOG_STALL_SEC:
                            mins = int((now - last) / 60)
                            job["status"] = "error"
                            job["errors"] = list(job.get("errors") or []) + [
                                f"已 {mins} 分钟没有任何进度更新，判定为卡死并强制终止运行"
                                f"（最后一次步骤见列表；若是外部 API 长时间无响应，可重新发起该步或单集重跑）"]
                            job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                            job["last_update"] = now
                            job["_stalled"] = True
                            # 真正停止工作：通知 worker 不再启动新步骤，并杀掉当前卡住的子进程。
                            # 旧逻辑只改状态不改 _cancel、也不 terminate，导致记录标 error 但 worker
                            # 仍在跑（继续调用 LLM 网关）——表现就是「任务失败却还在调 Free LLM 网关」。
                            _cancel_job_runtime(jid, job)
                            _save_job(jid, job)
                        continue
                    # 兜底守护：error 且用户开启的，自动重启续跑
                    # 注意：仅对「自发失败(error)」的任务自动重启；用户主动取消(cancelled)
                    # 的任务绝不被看门狗复活 —— 否则「取消」会被自动续跑悄悄推翻，造成
                    # 「我没取消却一直在跳/重跑」的错觉。手动 🔄重启仍允许 cancelled（见 _do_restart）。
                    # 重启上限可配置（webapp/config.json 的 fallback_max_restarts）：
                    # 上游持续故障时，默认 100 次 × 每次几分钟 = 几小时假死循环。
                    try:
                        _max_restarts = int(load_config().get("fallback_max_restarts")
                                            or FALLBACK_MAX_RESTARTS)
                    except Exception:
                        _max_restarts = FALLBACK_MAX_RESTARTS
                    # 确定性质检阻断（如美术 10 道门修补后仍有未过项）不该被兜底守护复活：
                    # 同一份输入重启多少次结果都一样，只会空转到上限。用户改好数据后手动
                    # 重启仍然可用（不落任何持久开关，错误文本变了就自动恢复续跑）。
                    _det_block = any("美术质量门修补后仍有未过项" in str(e)
                                     for e in (job.get("errors") or []))
                    if (job.get("status") == "error"
                            and job.get("fallback_enabled")
                            and not _det_block
                            and int(job.get("fallback_restarts", 0) or 0) < _max_restarts):
                        fin = job.get("finished_at")
                        # 冷却：失败刚发生不要立刻重启，避免失败过快时空转
                        if fin:
                            try:
                                ft = time.mktime(time.strptime(fin, "%Y-%m-%d %H:%M:%S"))
                            except Exception:
                                ft = 0
                            if now - ft < FALLBACK_COOLDOWN_SEC:
                                continue
                        fallback_candidates.append(jid)
            # 在锁外执行重启（_do_restart 内部会加锁，避免重入死锁）
            for jid in fallback_candidates:
                try:
                    ok, msg = _do_restart(jid)
                    if ok:
                        sys.stderr.write("[fallback] 任务 %s 由兜底守护自动重启续跑 (#%d)\n"
                                         % (jid, jobs.get(jid, {}).get("fallback_restarts", 0)))
                except Exception as e:
                    sys.stderr.write("[fallback] 重启 %s 失败: %s\n" % (jid, str(e)[:120]))
        except SystemExit as e:
            # 看门狗自身绝不能因为一次 SystemExit 就消失：
            # safe-delete 守卫在 _save_job → 删旧 .json 时会抛 SystemExit，
            # 它不属于 Exception，会让整个 while 循环退出 ——
            # 于是没有任何人再判「线程死了」/「卡死」，任务永远挂在 running。
            sys.stderr.write("[watchdog] 被安全守卫中断（SystemExit），本轮跳过: %s\n"
                             % str(e)[:160])
            continue
        except Exception:
            continue


def _start_watchdog():
    t = threading.Thread(target=_watchdog_loop, name="job-watchdog", daemon=True)
    t.start()
    return t


def _do_restart(jid):
    """对 error/cancelled 的任务重启续跑（复用 output_dir + config，resume 跳过已完成阶段）。

    返回 (ok, msg)。供 REST 端点与「兜底守护」看门狗共用。
    手动点击与看门狗自动续跑可能同一秒撞上，这里先按 jid 串行化，
    避免两次重启各自起一个 worker 写同一目录。
    """
    with _run_guard_lock:
        if jid in _restart_inflight:
            return False, "该任务正在重启中，请稍候"
        _restart_inflight.add(jid)
    try:
        return _do_restart_locked(jid)
    finally:
        with _run_guard_lock:
            _restart_inflight.discard(jid)


def _do_restart_locked(jid):
    """重启的实际执行体；只允许经 _do_restart 进入。"""
    with jobs_lock:
        job = jobs.get(jid)
        if not job:
            return False, "任务不存在"
        if job.get("status") not in ("error", "cancelled"):
            return False, "仅 error/cancelled 状态可重启（当前：%s）" % job.get("status")
        # ★ 旧 worker 仍活着就绝不起新 worker。以前是 join(timeout=8) 后无条件放行，
        #   但子进程超时上限可达 1800s，8 秒几乎必然等不到 → 新旧两路同时写同一目录。
        #   现在只发停止信号并明确拒绝，让用户/看门狗下一轮再试。
        _old = job.get("_thread")
        if _old is not None and getattr(_old, "is_alive", lambda: False)():
            _cancel_job_runtime(jid, job)
            return False, "旧工作线程仍在运行（已发出停止信号），请等它结束后再重启"
        # ★ 同一产出目录被别的任务占用时拒绝，不与设计上的「续跑复用目录」冲突：
        #   复用只在没有别的活跃任务时才允许。
        _pre_dir = job.get("output_dir") or (
            str(PROJECT_ROOT / job["output_rel"]) if job.get("output_rel") else "")
        _conf = _run_conflicts(_pre_dir, jid) if _pre_dir else ""
        if _conf:
            return False, "产出目录正被任务 %s 占用，无法重启" % _conf
        # output_dir 可能未落盘（旧任务只存了 output_rel），从 PROJECT_ROOT 拼回绝对路径
        output_dir = job.get("output_dir") or ""
        if not output_dir and job.get("output_rel"):
            output_dir = str((PROJECT_ROOT / job["output_rel"]).resolve())
        # config 落盘时已脱敏（无 api_key）；密钥改由 load_config() 重新提供，
        # 流水线参数用落盘的 sanitized config 覆盖默认值，保证续跑的集数/画风等与原任务一致。
        # ★ stage_plan 被 _sanitize_cfg 白名单剔除（只存在 job 顶层或原始 config），必须单独恢复：
        #   否则六步向导的分步子任务点「重启」时门控全开，会跑成全量 ①~⑪，
        #   把「只重跑本阶段」的语义冲掉，范围与主任务重启再无区别。
        stage_plan = list(job.get("stage_plan") or (job.get("config") or {}).get("stage_plan") or [])
        cfg = dict(load_config())
        cfg.update(_sanitize_cfg(job.get("config")))
        if stage_plan:
            cfg["stage_plan"] = stage_plan
        else:
            # 全量主任务 / 续跑任务：清掉 config.json 里可能残留的 stage_plan，避免误限门控
            cfg.pop("stage_plan", None)
        # 重启沿用原任务的 mode；私有标志在 _restart_run() 里用 cfg 副本注入。
        if not output_dir or not Path(output_dir).exists():
            return False, "产出目录不存在，无法重启"
        # 占用目录直到新 worker 收尾（release 在 _restart_run 的 finally 里）。
        # 同一 jid 的旧占用已随旧 worker 结束释放；这里无论首次还是重入都要登记。
        _ok, _msg = acquire_run(output_dir, jid, "重启续跑")
        if not _ok:
            return False, _msg
        _clear_active_procs(jid)
        # 恢复原始输入：续跑若 output_dir 缺 outline.json（如本次中断在大纲生成前），
        # 需把 input.txt 原文读回作为 novel_text 传入，run_pipeline 会据此切分章节并
        # 调用 LLM 重新生成大纲，否则每次重启都会因「无大纲」秒失败回 error。
        novel_text = job.get("novel_text") or ""
        if not novel_text:
            _nf = Path(output_dir) / "input.txt"
            if _nf.exists():
                try:
                    novel_text = _nf.read_text(encoding="utf-8", errors="replace")
                except Exception:
                    novel_text = ""
        job["status"] = "running"
        job["steps"] = []
        job["errors"] = []
        job["warnings"] = []
        job["finished_at"] = None
        job["started_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        job["last_update"] = time.time()
        job["_cancel"] = False
        job["fallback_restarts"] = int(job.get("fallback_restarts", 0) or 0) + 1
        _save_job(jid, job)

    def _restart_run():
        _run_cfg = dict(cfg)
        if job.get("mode") == "step":
            _run_cfg["_step_mode"] = True

        def cb(steps):
            with jobs_lock:
                if jid not in jobs:
                    return
                job["steps"] = steps
                job["last_update"] = time.time()
                _save_job(jid, job)
        try:
            result = run_pipeline(novel_text, output_dir, _run_cfg, None, progress_callback=cb, resume=True, job_id=jid)
            with jobs_lock:
                if jid not in jobs:
                    return
                job["steps"] = result.get("steps", [])
                job["warnings"] = result.get("warnings", [])
                if result.get("errors"):
                    job["status"] = "error"
                    job["errors"] = result["errors"]
                else:
                    job["status"] = "done"
                job["result"] = result
                job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                job["last_update"] = time.time()
                _save_job(jid, job)
        except Exception as e:
            with jobs_lock:
                if jid not in jobs:
                    return
                job["status"] = "error"
                job["errors"] = [str(e)]
                job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                _save_job(jid, job)
        finally:
            # 无论成功/失败/被删除，都必须把目录占用与子进程句柄还回去，
            # 否则其它任务会永远被这个已经结束的任务挡在门外。
            _clear_active_procs(jid)
            release_run(output_dir, jid)

    # 旧线程已在函数开头确认死亡；这里只需在锁内复位运行态并登记新线程，
    # 不再有「锁外写共享 job dict」的窗口（看门狗读的是同一把锁）。
    # 若登记/启动之间抛异常，必须把刚拿到的目录占用还回去，否则会永久挡住别人。
    _started = False
    try:
        with jobs_lock:
            if jid not in jobs:
                return False, "任务记录已被删除，无法重启"
            job["_cancel"] = False
            job["status"] = "running"
            job["finished_at"] = None
            _th = threading.Thread(target=_restart_run, daemon=True)
            job["_thread"] = _th      # 看门狗据此判断线程是否还活着（不落盘）
            _save_job(jid, job)
        _th.start()
        _started = True
        return True, "running"
    finally:
        if not _started:
            release_run(output_dir, jid)


# 默认配置
DEFAULT_CONFIG = {
    "agnes_api_key": "",
    "agnes_api_keys": [],
    # 出站代理（可选）。留空 = 直连。
    # ⚠ 不要在这里写死一个「偶尔才开」的本地代理端口：代理不在线时所有出站请求
    #   都会卡到超时（实测 127.0.0.1:61613 未监听 → LLM/QC 全部 timed out）。
    #   需要代理时填一个**当时确实在跑**的地址；代码侧还有 _proxy_alive() 存活探测兜底。
    "https_proxy": "",
    "default_episodes": 5,
    # 单集时长的唯一真相源：秒。UI / outline / 剧本 targetSeconds / 分镜全部按秒对齐。
    "default_episode_seconds": 120,
    # 遗留字段：旧任务、旧 config.json、CLI 预览命令里的「分钟」。仅作兼容换算输入，
    # 不再参与任何计算；新建任务会同时写入它（= 秒 / 60）供外部脚本读取。
    "default_duration": 2,
    "default_genre": "仙侠古风",
    "default_look": "xianxia-cinematic",
    "default_resolution": "720P",
    "default_duration_seconds": 10,
    # 视频电影质感开关（去 AI 图感，参考「用 ffmpeg 去掉 AI 图感」一文）：
    # video_grade：⑨ 单段视频生成后是否重编码加 _GRADE（默认开，开销≈每段+10~20s）
    # episode_grade：⑪ 合集步骤是否对成片叠加 _GRADE（默认开）
    "video_grade": True,
    "episode_grade": True,
    # ⑨ 视频首帧模式。⑩ 已前移到 ⑧ 之后，QC 结果终于能被 ⑨ 消费：
    #   false/off        纯文生视频（旧行为）
    #   true/scene       ③b 场景图作首帧
    #   keyframe（默认） ⑧ 关键帧作首帧，⑩ 判定未通过的帧自动回退文生视频
    #   qc_passed        严格版：没有 ⑩ 结论就不给首帧
    # 部分模型不支持 image 模式，provider_gen 会自动回落文生视频并打印 warn。
    "video_first_frame": "keyframe",
    # 角色卡「转身展示」那一排图（侧面 / 背面）：分镜与视频都不消费它们，
    # 十视图身份圣经卡只依赖 front-full + face-front。默认跳过省 2 次出图；
    # 需要时在 config.json 设 character_full_turn_views: true。
    "character_full_turn_views": False,
    # 十视图参考图模式：both（默认，front-full + face-front 双参考：衣服靠锚点、脸和发饰靠大头照）
    # / face（只挂 face-front：脸/发型/发饰锁最死，但全身人的下装鞋履背面会失去参照）
    # / front（只挂 front-full：衣服最稳，发饰和脸容易各区不一致）。
    "ten_view_refs": "both",
    # ⑥ 十视图生成模式（配置页「十视图模式」下拉）：
    #   composite（默认） 分格生成 + 代码拼贴 + 锚图驱动（稳、可 --only 单格补跑，~18 次请求/角色）
    #   direct            直接生成自动档（整卡一次出图）：两子模式按 ten_view_direct_priority
    #                     排序依次尝试（默认图生图优先[带 face-front 锁身份，1923 合格/1312 换桶]
    #                     → 纯文本兜底；可切 txtonly 纯文本优先）→ 全链失败自动回退 composite 保底。
    #                     请求数 18→1~3，但失去单格补跑能力、仅 agnes 系稳；失败前会先烧 1~3 次。
    "ten_view_mode": "composite",
    # direct（直接生成）内部的子模式优先级，仅 ten_view_mode=direct 时生效：
    #   img2img（默认） 图生图优先（带 face-front 定妆图锁身份，1923 合格 / 1312 换桶）→ 纯文本兜底
    #   txtonly         纯文本优先（不传图、更干净省请求）→ 图生图兜底
    # 经 env TEN_VIEW_DIRECT_PRIORITY 透传给 studio_direct.py；非法值脚本内归一回 img2img。
    # composite 模式完全不受此项影响。
    "ten_view_direct_priority": "img2img",
    # ⑧关键帧的角色参考图来源：
    #   classic（默认） 特写用 face-front、中/远景用 front-full（两张图各自独立出图，可能对不上）
    #   tenview          特写用 ten-view-face（十视图左区大头）、中/远景用 ten-view-full（中区正面全身），
    #                    两者出自同一张十视图圣经卡 → 身份强一致；十视图缺失自动回落 classic。
    "keyframe_ref_source": "classic",
    # ⑩ 漂移检测预算（可选覆盖，不填则按比对组数动态计算）：
    # drift_qc_concurrency       并发比对数（默认 3，配置页「并发设置」可设）
    # drift_qc_per_check_timeout 单组比对超时秒数（默认 60）
    # drift_qc_timeout           整步超时秒数（默认 = 组数 ÷ 并发 × 单组超时 + 300）
    # drift_qc_api_base/model    覆盖 QC 用的 vision 端点与模型
    # drift_qc_api_base/model 默认走 config/models.json 的 vision_profile（缺省回退 llm_profile），
    # 当前默认 free-llm-gateway / agnes-2.5-flash；⑩ 会按 failover.vision_order 注入整条视觉链
    "drift_qc_concurrency": 3,
    "drift_qc_per_check_timeout": 60,
    # ⑩ QC 闭环（前移到 ⑧ 之后才成立）：
    # qc_regen_rounds     未通过帧按定妆图重出并只复检这些帧的轮数（0=只出报告，上限 3）
    # qc_fail_action      report=只报告（默认）/ block=复检仍不过就阻断 ⑨视频与 ⑪合集
    # qc_block_max_fails  block 模式下容忍的未通过帧数，给 VLM 误报留余量
    "qc_regen_rounds": 1,
    "qc_fail_action": "report",
    "qc_block_max_fails": 0,
    # LLM 调用（大纲/剧本/切镜…）的超时、重试与**总预算**：
    # 总预算用于卡住「N 个模型 × 3 次重试 × 单次超时」把步骤拖成几十分钟假死的情况。
    "llm_timeout": 180,
    "llm_tries": 3,
    "llm_total_budget": 900,
    # ── 并发（多线程）旋钮：配置页「并发设置」卡片可设，全部保持历史默认零扰动 ──
    # ④剧本 / ⑦分镜切镜的逐集 LLM 并发路数（1=完全串行，上限 6）。
    # 集与集之间无上下文依赖；实际收益还受上游网关并发上限约束。
    "llm_concurrency": 3,
    # ⑧关键帧并发出图（agnes_keyframes.py --concurrency，1=串行，上限 8）。
    # 同集各 cut 零依赖；可由环境变量 SHUOHAO_KEYFRAME_CONCURRENCY 覆盖（优先级更高）。
    "keyframe_concurrency": 4,
    # ⑥十视图 composite 分格并发出图（studio_tenview.py --concurrency，1=串行，上限 8）。
    # 只影响 composite；direct 整卡串行不受此项影响。旧版 pipeline 未透传=恒用脚本默认 3，
    # 现在从 config 读并透传，默认仍是 3 → 行为零扰动。
    "tenview_concurrency": 3,
    # ②角色档案「分批合并」每批角色数：K 个角色一次 LLM 调用，请求数 N→ceil(N/K)。
    # 只减少请求数、不引入并发；批失败/漏吐自动降级为逐角色串行重试，补全率不降。
    # 1=退回旧「每角色一次」行为；上限 8（单批输出 = K×单角色 schema，再大必截断）。
    "cast_persona_batch": 4,
    # ⑦ 切镜是否按 shot-recipes 配方卡出分镜（配置页「镜头配方」可设，默认开）。
    # 1=开：给切镜 LLM 一张紧凑卡索引，cut 写 recipe，validate 前幂等修补必备短语；
    # 0=关：不注入、不透传、不编排、不修补，新跑产物与旧版逐字一致。
    # 环境变量 SHUOHAO_RECIPE_ASSIGN 可覆盖；卡库没装时两边都自动回落为关。
    "recipe_assign": 1,
    # 兜底守护单任务自动续跑次数上限（防上游持续故障时的无限重启循环）
    "fallback_max_restarts": 100,
}

# ── agnes API Key：密文存储 + 多 key 随机分配 ──────────
# 密文方案：标准库 SHA-256-CTR 流式异或（无第三方依赖）。
# 主密钥从环境变量 SHUOHAO_MASTER_KEY 取，绝不落盘；config.json 只存 enc: 密文。




















# ── 工具函数 ──────────────────────────────────────────

def load_config():
    # 全局配置是跨任务共享的：读也要与写互斥，否则会读到 atomic_write 之前的
    # 半截 JSON，或读到 UI 另一个请求刚改的 profile。
    with _config_lock:
        if CONFIG_FILE.exists():
            try:
                c = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
                return {**DEFAULT_CONFIG, **c}
            except Exception:
                pass
        return dict(DEFAULT_CONFIG)


def save_config(cfg):
    with _config_lock:
        atomic_write_json(CONFIG_FILE, cfg)


# ── 出站代理存活探测 ──────────────────────────────────
# 背景：config.json 里的 https_proxy 曾经默认写死一个「偶尔才开」的本地代理端口，
# 代理不在线时 urllib 会一直等到超时（实测 127.0.0.1:61613 未监听 →
# LLM 切镜 / QC 视觉比对全部 timed out，且错误信息误导为「模型挂了」）。
# 这里在真正走代理前先探一下端口：通就用，不通就直接连并告警，绝不干等。









def save_models(cfg):
    with _config_lock:
        atomic_write_json(MODELS_FILE, cfg)




def save_creds(creds):
    with _config_lock:
        atomic_write_json(CREDENTIALS_FILE, creds)


def get_model_by_profile(profile_name, model_type):
    """按指定 profile（而非默认 profile）取某个类型的模型配置。"""
    cfg = load_models()
    profiles = cfg.get("profiles", {}) or {}
    profile = profiles.get(profile_name)
    if not profile:
        return None
    model_cfg = profile.get(model_type)
    if not model_cfg:
        return None
    pool = resolve_profile_keys(profile_name)
    if not pool:
        env_name = model_cfg.get("env_key") or ""
        env_val = os.environ.get(env_name, "") if env_name else ""
        if env_val and env_val not in PLACEHOLDER_KEYS:
            pool = KeyPool([env_val])
    raw_list = load_creds_raw(profile_name)
    masked = [mask_key(resolve_key(r)) for r in raw_list]
    return {
        "name": profile_name,
        "label": profile.get("label", profile_name),
        "tag": profile.get("tag", ""),
        "api_base": profile.get("api_base", ""),
        "model_id": model_cfg.get("model_id", ""),
        "endpoint": model_cfg.get("endpoint", ""),
        "api_key": pool.pick() if pool else "",
        "api_key_set": bool(pool),
        "api_key_count": len(pool._keys) if pool else 0,
        "api_key_masked": masked,
    }






















def get_model(model_type):
    """获取当前激活的模型（含多 key 随机池）。"""
    cfg = load_models()
    defaults = cfg.get("defaults", {})
    profile_name = defaults.get(f"{model_type}_profile") or defaults.get(f"{model_type}_model")
    if not profile_name:
        return None
    profiles = cfg.get("profiles", {})
    if profile_name not in profiles:
        return None
    profile = profiles[profile_name]
    model_cfg = profile.get(model_type)
    if not model_cfg:
        return None
    # 密钥池：优先 credentials.json 多 key；空则回退 env_key 环境变量
    pool = resolve_profile_keys(profile_name)
    if not pool:
        env_key_name = model_cfg.get("env_key") or ""
        env_val = os.environ.get(env_key_name, "") if env_key_name else ""
        if env_val and env_val not in PLACEHOLDER_KEYS:
            pool = KeyPool([env_val])
    raw_list = load_creds_raw(profile_name)
    masked = [mask_key(resolve_key(r)) for r in raw_list]
    return {
        "name": profile_name,
        "label": profile.get("label", profile_name),
        "tag": profile.get("tag", ""),
        "api_base": profile.get("api_base", ""),
        "model_id": model_cfg.get("model_id", ""),
        "endpoint": model_cfg.get("endpoint", ""),
        "api_key": pool.pick(),
        "api_key_set": bool(pool),
        "api_key_count": len(pool._keys),
        "api_key_masked": masked,
    }


























def run_pipeline(novel_text, output_dir, cfg, outline_data=None, progress_callback=None, resume=False, job_id=None):
    """运行流水线（P5：委托给 Step 编排器）。

    业务实现见 ``pipeline_steps.py``（16 个 Step），上下文与编排见 ``pipeline.py``。
    签名、返回值、stage_plan / resume / 取消 / 门控行为与 P5 前完全一致。
    """
    return Runner(PIPELINE).run(build_context(
        novel_text, output_dir, cfg, outline_data, progress_callback, resume, job_id))

# ── 缩略图工具（画廊/批量为关键帧、场景、道具生成 400px webp 缩略图）────

def _scan_thumb_items(out_dir, subdir, kind):
    """扫描 <out_dir>/<subdir> 下的 *_thumb.webp，返回画廊条目（缩略图+原图路径）。

    regenId：单项重出要用的标识。
      scene/prop → art.json 里的条目 id（S01/P02）；文件名叫场景名 slug，反查回 id。
      keyframe  → 镜头 id（E01-02:3），由文件名 E01-02-c3 解析。
    """
    from urllib.parse import quote
    items = []
    d = os.path.join(out_dir, subdir)
    if not os.path.isdir(d):
        return items
    # 场景/道具：文件名（slug）→ art.json id 的反查表
    id_by_name = {}
    art_file = os.path.join(out_dir, "art", "art.json")
    if kind in ("scene", "prop") and os.path.exists(art_file):
        try:
            _art = json.loads(Path(art_file).read_text(encoding="utf-8"))
            _bucket = _art.get("scenes" if kind == "scene" else "props") or []
            for _x in _bucket:
                _sid = str(_x.get("id") or "").strip()
                _nm = str(_x.get("name") or _sid).strip()
                if not _sid:
                    continue
                for _k in (_sid, _nm,
                           re.sub(r'[\s/\\:*?"<>|·]+', '-', _nm).strip('-') or _sid):
                    id_by_name.setdefault(str(_k), _sid)
        except Exception:
            pass
    for fn in sorted(os.listdir(d)):
        if not fn.endswith("_thumb.webp"):
            continue
        base = fn[:-len("_thumb.webp")]
        full = os.path.join(d, base + ".png")
        if not os.path.exists(full):
            continue
        rel_thumb = os.path.relpath(os.path.join(d, fn), PROJECT_ROOT).replace("\\", "/")
        rel_full = os.path.relpath(full, PROJECT_ROOT).replace("\\", "/")
        regen_id = ""
        if kind in ("scene", "prop"):
            regen_id = id_by_name.get(base, "")
        elif kind == "keyframe":
            # E01-02-c3 → E01-02:3
            _m = re.match(r'^(E\d+-\d+)-c(\d+)$', base)
            if _m:
                regen_id = "%s:%s" % (_m.group(1), _m.group(2))
        items.append({
            "kind": kind,
            "name": base,
            "regenId": regen_id,
            "thumb": "/api/output/" + quote(rel_thumb),
            "full": "/api/output/" + quote(rel_full),
        })
    return items


def _make_thumb_dir(out_dir, subdir, made):
    """为 <out_dir>/<subdir> 下所有 .png 生成 400px 宽缩略图（已存在则跳过）。"""
    from PIL import Image as _PILImage
    d = os.path.join(out_dir, subdir)
    if not os.path.isdir(d):
        return made
    for fn in sorted(os.listdir(d)):
        if not fn.endswith(".png") or fn.endswith("_thumb.webp"):
            continue
        src = os.path.join(d, fn)
        dst = os.path.join(d, fn[:-4] + "_thumb.webp")
        if os.path.exists(dst):
            continue
        try:
            im = _PILImage.open(src).convert("RGB")
            w, h = im.size
            if w > 400:
                nh = int(round(h * 400 / w))
                im = im.resize((400, nh), _PILImage.LANCZOS)
            im.save(dst, "WEBP", quality=82)
            made += 1
        except Exception:
            pass
    return made


def _copy_scene_to_frames(art_file, props_dir, scenes_dir, scene_id):
    """场景图重出后归位到 frames/scenes/（与 ③b 同规则：文件名按 slug 清洗后的场景名）。"""
    import re as _re
    import shutil as _sh
    try:
        art = json.loads(Path(art_file).read_text(encoding="utf-8"))
    except Exception:
        return False
    sc = next((x for x in (art.get("scenes") or []) if str(x.get("id") or "") == str(scene_id)), None)
    if not sc:
        return False
    nm = str(sc.get("name") or scene_id).strip()
    _safe = re.sub(r'[\s/\\:*?"<>|·]+', '-', nm).strip('-') or str(scene_id)
    try:
        Path(scenes_dir).mkdir(parents=True, exist_ok=True)
        for _src in (Path(props_dir) / f"{scene_id}.png",
                     Path(props_dir) / f"{nm}.png",
                     Path(props_dir) / f"{_safe}.png"):
            if _src.exists():
                _sh.copyfile(_src, Path(scenes_dir) / f"{_safe}.png")
                return True
    except OSError:
        return False
    return False


def _scene_cuts_for_id(board_file, scene_id):
    """从 board.json 里找出引用了该场景的全部镜头（seg_id, cut_idx）。"""
    try:
        b = json.loads(Path(board_file).read_text(encoding="utf-8"))
    except Exception:
        return []
    out = []
    for ep in b.get("episodes") or []:
        # 场景 id → sceneIndex 映射（分镜里两种都可能出现）
        scene_index = None
        for ss in ep.get("seedScenes") or []:
            if str(ss.get("sceneId") or "") == str(scene_id):
                scene_index = ss.get("sceneIndex")
                break
        for seg in ep.get("segments") or []:
            seg_scene = seg.get("sceneIndex")
            use = (scene_index is not None and seg_scene == scene_index)
            if not use and str(seg.get("sceneId") or "") == str(scene_id):
                use = True
            if not use:
                continue
            for i, _c in enumerate(seg.get("cuts") or [], start=1):
                out.append((seg.get("id"), i))
    return out


def _regen_keyframes_for_scene(jid, out_dir, board_file, cast_dir, scenes_dir,
                               scene_id, env, steps):
    """场景图重出后，把引用该场景的关键帧一并重出（否则画面新旧混搭）。"""
    cuts = _scene_cuts_for_id(board_file, scene_id)
    if not cuts:
        steps.append({"name": "重出受影响关键帧", "status": "warn",
                      "stderr": "没找到引用场景 %s 的镜头，跳过连带重出" % scene_id})
        return 0
    by_ep = {}
    for seg_id, idx in cuts:
        seg_part = str(seg_id or "")
        ep = 1
        m = re.match(r'E(\d+)', seg_part)
        if m:
            try:
                ep = int(m.group(1))
            except ValueError:
                ep = 1
        by_ep.setdefault(ep, []).append("%s:%d" % (seg_part, idx))
    n = 0
    for ep, specs in sorted(by_ep.items()):
        outdir = os.path.join(str(out_dir), "frames", "E%02d" % ep)
        args = [sys.executable,
                str(SKILLS_DIR / "character-refs" / "scripts" / "agnes_keyframes.py"),
                "--storyboard", str(board_file), "--refs", str(cast_dir),
                "--scenes", str(scenes_dir), "--outdir", outdir,
                "--ep", str(ep), "--force", "--cut"] + specs + [
                "--jobdb", str(JOBS_DIR / "jobs.db"), "--job-id", jid]
        try:
            run_checked(jid, args, timeout=1800, cwd=str(PROJECT_ROOT), env=env)
            n += len(specs)
        except Exception as e:
            steps.append({"name": "重出受影响关键帧-E%02d" % ep, "status": "warn",
                          "stderr": str(e)[:300]})
    steps.append({"name": "重出受影响关键帧", "status": "ok",
                  "stdout": "场景 %s 变更 → 连带重出 %d 个镜头" % (scene_id, n)})
    return n


def _regen_character_tenview(jid, asset_path, char_dir, cfg, env, steps,
                              role_name, cast_dir):
    """角色十视图重出：按当前模式分派。

    composite（默认）：gen-studio --only <分区>，可只补跑某区（单区重出）。
    direct：整卡一次生成，没有分区概念 → gen-direct --force 重出整卡。
    分区缺省为 None = 全部重出。
    """
    import subprocess as _sp
    mjs = SKILLS_DIR / "character-refs" / "scripts" / "character-refs.mjs"
    mode = str((cfg or {}).get("ten_view_mode") or "composite").strip().lower()
    only = str((cfg or {}).get("ten_view_only") or "").strip() or None
    if only and only not in ("left", "mid", "expr", "macro", "back"):
        only = None
    models_cfg = load_models()
    _defaults = models_cfg.get("defaults", {}) or {}
    img_profile = _defaults.get("image_profile", "agnes")
    if mode == "direct":
        args = ["node", str(mjs), "gen-direct", str(asset_path), "--force",
                "--profile", img_profile]
        steps.append({"name": "重出十视图 %s" % role_name, "status": "running",
                      "stdout": "直接生成模式 → 整卡重出（direct 无分区补跑能力）"})
    else:
        args = ["node", str(mjs), "gen-studio", str(asset_path), "--force",
                "--profile", img_profile]
        if only:
            args += ["--only", only]
        steps.append({"name": "重出十视图 %s" % role_name, "status": "running",
                      "stdout": "代码拼接模式 → %s" % (("补跑分区 " + only) if only else "全部重出")})
    r = _sp.run(args, cwd=str(PROJECT_ROOT), env=env,
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=2400)
    ok = (r.returncode == 0)
    steps.append({"name": "重出十视图 %s" % role_name,
                  "status": "ok" if ok else "error",
                  "stdout": (r.stdout or "")[-500:],
                  "stderr": (r.stderr or "")[-500:]})
    # 派生参考图（十视图派生的 ten-view-face / ten-view-full）
    if ok:
        try:
            import importlib.util as _ilu
            _sp2 = _ilu.spec_from_file_location(
                "tenview_refs", str(SKILLS_DIR / "character-refs" / "scripts" / "tenview_refs.py"))
            _tvr = _ilu.module_from_spec(_sp2)
            _sp2.loader.exec_module(_tvr)
            _refs = _tvr.derive_refs(str(char_dir), log=lambda *a: None)
            _tvr.register_views(str(asset_path), _refs, log=lambda *a: None)
        except Exception as e:
            steps.append({"name": "派生十视图参考图", "status": "warn", "stderr": str(e)[:200]})
    return ok


def _regen_char_view(jid, asset_path, view, env, steps, role_name):
    """单个定妆视图重出（face-front / front-full / side-full / back-full / face-45）。

    走 character-refs.mjs gen <asset> <view>：已在 views 里的视图再出一次就是新版本（重出）。
    """
    import subprocess as _sp
    mjs = SKILLS_DIR / "character-refs" / "scripts" / "character-refs.mjs"
    models_cfg = load_models()
    _defaults = models_cfg.get("defaults", {}) or {}
    img_profile = _defaults.get("image_profile", "agnes")
    args = ["node", str(mjs), "gen", str(asset_path), view, "--profile", img_profile]
    r = _sp.run(args, cwd=str(PROJECT_ROOT), env=env,
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1200)
    ok = (r.returncode == 0)
    steps.append({"name": "重出定妆视图 %s(%s)" % (role_name, view),
                  "status": "ok" if ok else "error",
                  "stdout": (r.stdout or "")[-500:],
                  "stderr": (r.stderr or "")[-500:]})
    return ok


def _regen_keyframe(jid, out_dir, board_file, cast_dir, scenes_dir, cut_id,
                    env, steps, cfg=None):
    """单个关键帧重出。cut_id 形如 E01-02:3（段:序号）。"""
    import subprocess as _sp
    m = re.match(r'^E(\d+)-[^:]*:(\d+)$', str(cut_id).strip())
    if not m:
        steps.append({"name": "重出关键帧", "status": "error",
                      "stderr": "镜头 id 格式应为 E01-02:3（段号:镜号），收到 %s" % cut_id})
        return False
    ep = int(m.group(1))
    outdir = os.path.join(str(out_dir), "frames", "E%02d" % ep)
    args = [sys.executable,
            str(SKILLS_DIR / "character-refs" / "scripts" / "agnes_keyframes.py"),
            "--storyboard", str(board_file), "--refs", str(cast_dir),
            "--scenes", str(scenes_dir), "--outdir", outdir,
            "--ep", str(ep), "--force", "--cut", str(cut_id),
            "--jobdb", str(JOBS_DIR / "jobs.db"), "--job-id", jid]
    r = _sp.run(args, cwd=str(PROJECT_ROOT), env=env,
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800)
    ok = (r.returncode == 0)
    steps.append({"name": "重出关键帧 %s" % cut_id,
                  "status": "ok" if ok else "error",
                  "stdout": (r.stdout or "")[-500:],
                  "stderr": (r.stderr or "")[-500:]})
    return ok


# ── 请求上下文 + 路由表（P2）：新增接口 = 表加一行 + 写一个 _h_* 方法 ──────────
class _Req:
    """一次请求的显式上下文，取代 handler 方法里的隐式局部变量。"""
    __slots__ = ("path", "qs", "data", "body", "content_type", "m", "command")
    def __init__(self, path, qs=None, data=None, body=b"{}", content_type="", m=None, command=""):
        self.path = path; self.qs = qs or {}; self.data = data if data is not None else {}
        self.body = body; self.content_type = content_type; self.m = m; self.command = command

# GET 路由（顺序与原 if 链一致，正则路由按顺序匹配）
_GET_ROUTES = [
    ('exact', ('/', '/index.html'), '_h_get_root'),
    ('prefix', '/static/', '_h_get_static'),
    ('exact', '/api/config', '_h_get_config'),
    ('exact', '/api/models', '_h_get_models'),
    ('exact', '/api/models/families', '_h_get_model_families'),
    ('exact', '/api/skills', '_h_get_skills'),
    ('regex', '^/api/skills/([A-Za-z0-9_-]+)/snapshots/([A-Za-z0-9._-]+\\.md)$', '_h_get_skill_snapshot'),
    ('regex', '^/api/skills/([A-Za-z0-9_-]+)/snapshots$', '_h_get_skill_snapshots'),
    ('regex', '^/api/skills/([A-Za-z0-9_-]+)$', '_h_get_skill_md'),
    ('exact', '/api/models/credentials', '_h_get_credentials'),
    ('exact', '/api/models/master-key', '_h_get_master_key'),
    ('exact', '/api/system/deps', '_h_get_system_deps'),
    ('exact', '/api/jobs/archived', '_h_get_jobs_archived'),
    ('exact', '/api/jobs', '_h_get_jobs'),
    ('exact', '/api/tasks', '_h_get_tasks'),
    ('regex', '^/api/job/([^/]+)$', '_h_get_job'),
    ('regex', '^/api/job/([^/]+)/log$', '_h_get_job_log'),
    ('regex', '^/api/job/([^/]+)/keyframes$', '_h_get_job_keyframes'),
    ('regex', '^/api/job/([^/]+)/scenes$', '_h_get_job_scenes'),
    ('regex', '^/api/job/([^/]+)/characters$', '_h_get_job_characters'),
    ('regex', '^/api/job/([^/]+)/characters/([^/]+)/description$', '_h_get_char_description'),
    ('regex', '^/api/job/([^/]+)/props$', '_h_get_job_props'),
    ('regex', '^/api/output/(.+)$', '_h_get_output'),
]

# POST 路由（顺序与原 if 链一致，正则路由按顺序匹配）
_POST_ROUTES = [
    ('multipart', '/api/upload/docx', '_h_post_upload_docx'),
    ('exact', '/api/regen-episode', '_h_post_regen_episode'),
    ('exact', '/api/regen-asset', '_h_post_regen_asset'),
    ('exact', '/api/staging/save', '_h_post_staging_save'),
    ('exact', '/api/config', '_h_post_config'),
    ('exact', '/api/models/default', '_h_post_model_default'),
    ('exact', '/api/models/failover', '_h_post_failover'),
    ('exact', '/api/models/enabled', '_h_post_models_enabled'),
    ('exact', '/api/models/api-base', '_h_post_models_apibase'),
    ('exact', '/api/models/profile', '_h_post_model_profile'),
    ('exact', '/api/models/master-key', '_h_post_master_key'),
    ('exact', '/api/models/credentials', '_h_post_credentials'),
    ('exact', '/api/models/credentials/batch', '_h_post_credentials_batch'),
    ('exact', '/api/models/credentials/test', '_h_post_credentials_test'),
    ('exact', '/api/models/credentials/reveal', '_h_post_credentials_reveal'),
    ('exact', '/api/models/probe', '_h_post_models_probe'),
    ('regex', '^/api/skills/([A-Za-z0-9_-]+)/save$', '_h_post_skill_save'),
    ('regex', '^/api/skills/([A-Za-z0-9_-]+)/restore$', '_h_post_skill_restore'),
    ('exact', '/api/models/test', '_h_post_models_test'),
    ('regex', '^/api/job/([^/]+)/restart$', '_h_post_job_restart'),
    ('regex', '^/api/job/([^/]+)/fallback$', '_h_post_job_fallback'),
    ('regex', '^/api/job/([^/]+)/retry-failed-shots$', '_h_post_retry_failed_shots'),
    ('regex', '^/api/job/([^/]+)/keyframes$', '_h_post_job_keyframes'),
    ('regex', '^/api/job/([^/]+)/make-thumbs$', '_h_post_make_thumbs'),
    ('exact', '/api/run', '_h_post_run'),
]

# DELETE 路由（顺序与原 if 链一致，正则路由按顺序匹配）
_DELETE_ROUTES = [
    ('regex', '^/api/job/([^/]+)$', '_h_delete_job'),
    ('exact', '/api/regen-episode', '_h_delete_regen_episode'),
    ('exact', '/api/jobs', '_h_delete_jobs'),
]


# ── HTTP Handler ──────────────────────────────────────

class Handler(BaseHTTPRequestHandler):
    """简单 REST API handler。"""

    def log_message(self, format, *args):
        # 静默日志，避免控制台刷屏
        pass

    def _send_json(self, data, status=200):
        # default=str 兜底：将来再有不可序列化对象混进响应，降级成字符串而不是整个接口 500
        body = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path, mime="application/octet-stream"):
        if not path.exists():
            self._send_json({"error": "文件不存在"}, 404)
            return
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def _send_html(self, html):
        # Inject runtime values into the HTML template
        html = html.replace('${PROJECT_ROOT}', str(PROJECT_ROOT))
        body = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def _h_get_root(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        self._send_html(_load_html_page())
        return

    def _h_get_static(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        # 静态资源（i18n.js 等）：只放行 static/ 下的单个文件名，禁止子路径与穿越
        fname = path[len("/static/"):]
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", fname or ""):
            self._send_json({"error": "非法文件名"}, 400)
            return
        static_root = (HERE / "static").resolve()
        full = (static_root / fname).resolve()
        if not full.is_file() or static_root not in full.parents:
            self._send_json({"error": "文件不存在"}, 404)
            return
        mime = ("application/javascript; charset=utf-8" if full.suffix == ".js"
                else "text/css; charset=utf-8" if full.suffix == ".css"
                else "image/png" if full.suffix == ".png"
                else "image/svg+xml" if full.suffix == ".svg"
                else "application/octet-stream")
        self._send_file(full, mime)
        return

    def _h_get_config(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        self._send_json({
            **load_config(),
            "project_root": str(PROJECT_ROOT),
        })
        return

    def _h_get_models(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        if self.command == "GET":
            self._send_json({
                "profiles": list_profiles(),
                "defaults": load_models().get("defaults", {}),
                "failover": load_models().get("failover", {}),
                "current_image": get_model("image"),
                "current_video": get_model("video"),
                "current_llm": get_model("llm"),
            })
        else:
            self._send_json({"error": "Method not allowed"}, 405)
        return

    def _h_get_model_families(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        try:
            self._send_json({"families": _mf.list_families()})
        except Exception as e:
            self._send_json({"error": str(e)}, 500)
        return

    def _h_get_skills(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        # ── SKILL.md 在线编辑 ──────────────────────────────
        items = []
        if SKILLS_DIR.is_dir():
            for d in sorted(SKILLS_DIR.iterdir()):
                if not d.is_dir():
                    continue
                md = d / "SKILL.md"
                items.append({
                    "name": d.name,
                    "has_skill_md": md.is_file(),
                    "size": md.stat().st_size if md.is_file() else 0,
                    "mtime": int(md.stat().st_mtime) if md.is_file() else 0,
                    "snapshots": len(list((d / ".snapshots").glob("SKILL-*.md"))) if (d / ".snapshots").is_dir() else 0,
                })
        self._send_json({"items": items, "root": str(SKILLS_DIR)})
        return

    def _h_get_skill_snapshot(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        snap = (SKILLS_DIR / m.group(1) / ".snapshots" / m.group(2)).resolve()
        snapdir = (SKILLS_DIR / m.group(1) / ".snapshots").resolve()
        if snapdir not in snap.parents or not snap.is_file():
            self._send_json({"error": "快照不存在"}, 404)
            return
        self._send_json({"name": m.group(2), "content": snap.read_text(encoding="utf-8", errors="replace"),
                         "mtime": int(snap.stat().st_mtime)})
        return

    def _h_get_skill_snapshots(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        sd = SKILLS_DIR / m.group(1)
        snapdir = sd / ".snapshots"
        snaps = []
        if snapdir.is_dir():
            for f in sorted(snapdir.glob("SKILL-*.md"), key=lambda p: p.stat().st_mtime, reverse=True):
                snaps.append({"name": f.name, "size": f.stat().st_size,
                              "mtime": int(f.stat().st_mtime), "rel": str(f.relative_to(sd)).replace(os.sep, "/")})
        self._send_json({"items": snaps[:50]})
        return

    def _h_get_skill_md(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        md = SKILLS_DIR / m.group(1) / "SKILL.md"
        if not md.is_file():
            self._send_json({"error": f"SKILL.md 不存在: {m.group(1)}"}, 404)
            return
        self._send_json({"name": m.group(1), "content": md.read_text(encoding="utf-8", errors="replace"),
                         "mtime": int(md.stat().st_mtime)})
        return

    def _h_get_credentials(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        if self.command == "GET":
            creds = load_creds()
            out = {}
            for name in creds.keys():
                # 统一走 visible_creds，与测试/回填/编辑/删除共用同一套展示下标
                vis = visible_creds(name)
                out[name] = {
                    "count": len(vis),
                    "masked": [mask_key(k) for _, k in vis],
                }
            self._send_json({
                "master_key_set": bool(get_master_key()),
                "profiles": out,
            })
            return
        self._send_json({"error": "Method not allowed"}, 405)
        return

    def _h_get_master_key(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        mk = get_master_key()
        src = "none"
        if MASTER_KEY_FILE.exists():
            try:
                d = json.loads(MASTER_KEY_FILE.read_text(encoding="utf-8"))
                if (d.get("master_key") or "").strip():
                    src = "file"
            except Exception:
                pass
        if src == "none" and os.environ.get(MASTER_KEY_ENV, ""):
            src = "env"
        self._send_json({
            "set": bool(mk),
            "masked": (mk[:4] + "***" + mk[-2:]) if len(mk) > 6 else ("***" if mk else ""),
            "source": src,
        })
        return

    def _h_get_system_deps(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        try:
            rep = _runtime_deps.collect()
        except Exception as _e:  # noqa: BLE001
            self._send_json({"ok": False, "missing": ["预检异常"],
                             "items": [], "error": str(_e)}, status=500)
            return
        try:
            rep["endpoints"] = {"host": self.server.server_address[0],
                                "port": self.server.server_address[1]}
        except Exception:  # noqa: BLE001
            pass
        self._send_json(rep)
        return

    def _h_get_jobs_archived(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        rows = JOBDB.list_jobs()
        self._send_json([
            {"id": r.get("id"), "status": r.get("status"),
             "output_rel": r.get("output_rel") or "",
             "started_at": r.get("started_at") or "",
             "archived": int(r.get("archived") or 0)}
            for r in rows if int(r.get("archived") or 0) == 1
        ])
        return

    def _h_get_jobs(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        with_steps = (qs.get("with_steps", ["0"])[0] or "0") not in ("0", "", "false")
        with jobs_lock:
            child_count = {}
            for j in jobs.values():
                pid = j.get("parent_id") or ""
                if pid:
                    child_count[pid] = child_count.get(pid, 0) + 1
            result = []
            for jid, j in jobs.items():
                rel = j.get("output_rel", "")
                item = {
                    "id": jid,
                    "status": j["status"],
                    "output": rel,
                    "started_at": j.get("started_at", ""),
                    "finished_at": j.get("finished_at", ""),
                    "child_count": child_count.get(jid, 0),
                }
                item.update(_job_tree_meta(j))
                if with_steps:
                    item["steps"] = [{"name": s.get("name", ""), "status": s.get("status", "")}
                                     for s in (j.get("steps") or [])]
                result.append(item)
        # 磁盘 stat 移到锁外：任务多/磁盘慢时，_job_output_flags 会占住全局锁，
        # 阻塞所有 worker 的进度落库，还会拖慢 Electron 的健康检查。
        for item in result:
            item.update(_job_output_flags(item.get("output", "")))
        result.sort(key=lambda x: x["started_at"], reverse=True)
        self._send_json(result)
        return

    def _h_get_tasks(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        jid = (qs.get("job") or [None])[0]
        failed_only = (qs.get("failed") or ["0"])[0] in ("1", "true", "yes")
        with jobs_lock:
            out = {}
            if jid:
                out["tasks"] = (JOBDB.get_failed_tasks(jid) if failed_only
                                else JOBDB.get_tasks(jid))
                out["stats"] = JOBDB.task_stats(jid)
            else:
                out["stats_by_job"] = {
                    j["id"]: JOBDB.task_stats(j["id"]) for j in JOBDB.list_jobs()}
        self._send_json(out)
        return

    def _h_get_job(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        jid = m.group(1)
        with jobs_lock:
            job = jobs.get(jid)
            if not job:
                parent = None
                children = []
                sibling_count = 0
            else:
                pid = job.get("parent_id") or ""
                p = jobs.get(pid)
                parent = ({"id": pid, "status": p.get("status", ""),
                           "started_at": p.get("started_at", ""),
                           "run_kind": _job_tree_meta(p)["run_kind"]} if p else None)
                # 详情要能看到「整棵子树」，不是只看直接一层：分步/续跑任务可能又挂了新的
                # 分步/续跑。BFS 保证父在子前、按开始时间升序；seen 防脏数据成环，depth 供前端缩进。
                children = []
                seen = {jid}
                queue = [(jid, 0)]
                all_items = sorted(jobs.items(),
                                   key=lambda it: str(it[1].get("started_at") or ""))
                while queue:
                    cur_pid, depth = queue.pop(0)
                    if depth >= 8:      # 防御性上限，异常深链不拖慢接口
                        continue
                    for cid, c in all_items:
                        if c.get("parent_id") != cur_pid or cid in seen:
                            continue
                        seen.add(cid)
                        meta = _job_tree_meta(c)
                        children.append({
                            "id": cid, "status": c.get("status", ""),
                            "started_at": c.get("started_at", ""),
                            "run_kind": meta["run_kind"],
                            "stage_plan": meta["stage_plan"],
                            "parent_id": cur_pid, "depth": depth + 1,
                        })
                        queue.append((cid, depth + 1))
                sibling_count = sum(1 for cid, c in jobs.items()
                                    if cid != jid and (c.get("parent_id") or "") == pid)
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        # 剔除运行时内部字段：_thread 是 Thread 对象（看门狗判断线程存活用），
        # _cancel 是停止标记，均不落盘也不能序列化给前端，否则 GET /api/job 直接 500。
        pub = {k: v for k, v in job.items() if not k.startswith("_")}
        # 前端详情弹窗/向导统一读 job.output，而磁盘只存 output_rel；
        # 以前没补这个别名，详情里的「产出目录」显示 —、报告/合集按钮整块不渲染。
        pub["output"] = pub.get("output") or pub.get("output_rel") or ""
        pub.update(_job_output_flags(pub["output"]))
        pub.update(_job_tree_meta(job))
        pub["parent"] = parent
        pub["children"] = children
        pub["sibling_count"] = sibling_count
        self._send_json(pub)
        return

    def _h_get_job_log(self, ctx):
        """任务实时日志（增量读取）。

        ?offset=<字节游标>&max=<本次最多返回字节>
        返回 {text, offset, next_offset, size, eof, exists, status}。
        按「完整行」切分：从 offset 读到末尾（或 max 上限），只返回到最后一个
        \n，next_offset 落在行尾，避免多字节 UTF-8 被游标拦腰截断。
        """
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        jid = m.group(1)
        with jobs_lock:
            job = jobs.get(jid)
            status = job.get("status", "") if job else ""
            out_dir = (job.get("output_dir") or "") if job else ""
            if job and not out_dir and job.get("output_rel"):
                out_dir = str(PROJECT_ROOT / job["output_rel"])
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        try:
            offset = max(0, int((qs.get("offset") or ["0"])[0]))
        except Exception:
            offset = 0
        try:
            max_bytes = int((qs.get("max") or ["131072"])[0])
        except Exception:
            max_bytes = 131072
        max_bytes = max(4096, min(524288, max_bytes))

        log_path = os.path.join(out_dir, "run.log") if out_dir else ""
        base = {"offset": offset, "next_offset": offset, "size": 0,
                "eof": True, "exists": False, "status": status, "text": ""}
        if not log_path or not os.path.isfile(log_path):
            self._send_json(base)
            return
        try:
            size = os.path.getsize(log_path)
            base["size"] = size
            base["exists"] = True
            # 任务重启会清空重写日志，游标超过文件长度时从头来
            if offset >= size:
                base["next_offset"] = size
                base["eof"] = True
                self._send_json(base)
                return
            with open(log_path, "rb") as f:
                f.seek(offset)
                chunk = f.read(max_bytes)
            # 只截到最后一个完整换行：多字节字符不会被游标切开
            nl = chunk.rfind(b"\n")
            if nl < 0 and len(chunk) >= max_bytes:
                # 单行超过本次上限（如整段 JSON 一次打印）：整段尾读再找换行，
                # 否则游标会永远卡住。仅这种罕见情形读全量。
                with open(log_path, "rb") as f:
                    f.seek(offset)
                    chunk = f.read()
                nl = chunk.rfind(b"\n")
            if nl < 0:
                # 这一批还没有完整的行（超长行刚写到一半），等下次再取
                base["next_offset"] = offset
                base["eof"] = (offset + len(chunk)) >= size
                self._send_json(base)
                return
            text = chunk[:nl + 1].decode("utf-8", errors="replace")
            consumed = nl + 1
            base["text"] = text
            base["next_offset"] = offset + consumed
            base["eof"] = (offset + len(chunk)) >= size
        except Exception as e:
            base["error"] = str(e)[:200]
        self._send_json(base)
        return

    def _h_get_job_keyframes(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        # ── 关键帧相册（GET）：扫描 frames 目录返回缩略图/原图路径（供前端快速画廊）──
        jid = m.group(1)
        with jobs_lock:
            job = jobs.get(jid)
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        out_dir = job.get("output_dir") or (
            str(PROJECT_ROOT / job["output_rel"]) if job.get("output_rel") else "")
        frames = os.path.join(out_dir, "frames")
        items = []
        if os.path.isdir(frames):
            from urllib.parse import quote
            for ep_dir in sorted(os.listdir(frames)):
                ed = os.path.join(frames, ep_dir)
                if not os.path.isdir(ed):
                    continue
                for fn in sorted(os.listdir(ed)):
                    if fn.endswith("_thumb.webp"):
                        base = fn[:-len("_thumb.webp")]
                        full = os.path.join(ed, base + ".png")
                        if not os.path.exists(full):
                            continue
                        rel_thumb = os.path.relpath(os.path.join(ed, fn), PROJECT_ROOT).replace("\\", "/")
                        rel_full = os.path.relpath(full, PROJECT_ROOT).replace("\\", "/")
                        items.append({
                            "ep": ep_dir, "name": base,
                            # 镜头 id：E01-02-c3 → E01-02:3（单项重出用）
                            "regenId": ("%s:%s" % (base.rsplit("-c", 1)[0], base.rsplit("-c", 1)[1])
                                        if "-c" in base else ""),
                            "thumb": "/api/output/" + quote(rel_thumb),
                            "full": "/api/output/" + quote(rel_full),
                        })
        self._send_json({"items": items, "has_frames": os.path.isdir(frames)})
        return

    def _h_get_job_characters(self, ctx):
        """── 角色十视图画廊（GET）：cast/<角色>/default/ten-view*.png ──"""
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        jid = m.group(1)
        with jobs_lock:
            job = jobs.get(jid)
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        out_dir = job.get("output_dir") or (
            str(PROJECT_ROOT / job["output_rel"]) if job.get("output_rel") else "")
        from urllib.parse import quote
        items = []
        cast_root = Path(out_dir) / "cast"
        if cast_root.is_dir():
            for role_dir in sorted(cast_root.iterdir()):
                if not role_dir.is_dir():
                    continue
                default_dir = role_dir / "default"
                if not default_dir.is_dir():
                    continue
                tv = None
                for cand in sorted(default_dir.glob("ten-view.v*.png")):
                    tv = cand
                if not tv:
                    continue
                rel_full = os.path.relpath(tv, PROJECT_ROOT).replace("\\", "/")
                thumb = tv.with_name(tv.stem + "_thumb.webp")
                if not thumb.exists():
                    _make_thumb_dir(str(out_dir), os.path.join("cast", role_dir.name, "default"), 0)
                items.append({
                    "kind": "character",
                    "name": role_dir.name,
                    "regenId": role_dir.name,
                    "thumb": ("/api/output/" + quote(os.path.relpath(thumb, PROJECT_ROOT).replace("\\", "/"))
                              if thumb.exists() else "/api/output/" + quote(rel_full)),
                    "full": "/api/output/" + quote(rel_full),
                    "hasTenView": True,
                })
        self._send_json({"items": items, "has_characters": bool(items)})
        return

    def _h_get_char_description(self, ctx):
        """── 角色可编辑描述（GET）：供「重出时改描述」弹窗预填 ──"""
        from urllib.parse import unquote
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        # 角色名含中文，前端用 encodeURIComponent 编码进 URL path，必须解码后才能匹配 asset.json。
        jid, role = unquote(m.group(1)), unquote(m.group(2))
        with jobs_lock:
            job = jobs.get(jid)
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        out_dir = job.get("output_dir") or (
            str(PROJECT_ROOT / job["output_rel"]) if job.get("output_rel") else "")
        asset_path = _find_char_asset(Path(out_dir), role)
        if not asset_path:
            self._send_json({"error": "找不到角色「%s」的 asset.json" % role}, 404)
            return
        try:
            from char_desc import load_asset
            asset = load_asset(str(asset_path))
            text = _char_desc_describe(asset)
        except Exception as e:
            self._send_json({"error": "读取角色描述失败: %s" % e}, 500)
            return
        self._send_json({"role": role, "description": text,
                         "hint": "修改【】后的英文描述（出图只认英文）；改完点重出即生效。"})
        return

    def _h_get_job_scenes(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        # ── 场景相册（GET）：frames/scenes 下缩略图 ──
        jid = m.group(1)
        with jobs_lock:
            job = jobs.get(jid)
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        out_dir = job.get("output_dir") or (
            str(PROJECT_ROOT / job["output_rel"]) if job.get("output_rel") else "")
        items = _scan_thumb_items(out_dir, "frames/scenes", "scene")
        self._send_json({"items": items, "has_scenes": os.path.isdir(os.path.join(out_dir, "frames/scenes"))})
        return

    def _h_get_job_props(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        # ── 道具相册（GET）：scene-props 下缩略图 ──
        jid = m.group(1)
        with jobs_lock:
            job = jobs.get(jid)
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        out_dir = job.get("output_dir") or (
            str(PROJECT_ROOT / job["output_rel"]) if job.get("output_rel") else "")
        items = _scan_thumb_items(out_dir, "scene-props", "prop")
        self._send_json({"items": items, "has_props": os.path.isdir(os.path.join(out_dir, "scene-props"))})
        return

    def _h_get_output(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        from urllib.parse import unquote
        rel = unquote(m.group(1))
        # 安全：只允许 ../../ 之外的路径
        if ".." in rel or rel.startswith("/"):
            self._send_json({"error": "非法路径"}, 400)
            return
        full = (Path(PROJECT_ROOT) / rel).resolve()
        # 目录归属判断必须用「路径语义」而非字符串前缀：
        # PROJECT_ROOT=.../shuohao-studio-next 时，字符串 startswith 会把
        # 同级的 .../shuohao-studio-next-evil/x 误判为「在根目录内」。
        if not full.is_file() or not _is_within(full, PROJECT_ROOT):
            self._send_json({"error": "越权访问"}, 403)
            return
        mime = "text/html" if rel.endswith(".html") else "application/json" if rel.endswith(".json") else "video/mp4" if rel.endswith(".mp4") else "application/octet-stream"
        self._send_file(full, mime)
        return

    def _dispatch(self, routes, ctx):
        """按路由表顺序分发；命中即调用对应 _h_* 方法并返回 True。"""
        for kind, pattern, name in routes:
            m = None
            if kind == "exact":
                hit = (ctx.path in pattern) if isinstance(pattern, tuple) else (ctx.path == pattern)
            elif kind == "prefix":
                hit = ctx.path.startswith(pattern)
            elif kind == "multipart":
                hit = ctx.content_type.startswith("multipart/form-data") and ctx.path == pattern
            elif kind == "regex":
                m = re.match(pattern, ctx.path)
                hit = bool(m)
            else:
                hit = False
            if hit:
                ctx.m = m
                getattr(self, name)(ctx)
                return True
        return False

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = parse_qs(parsed.query)
        ctx = _Req(path=path, qs=qs, command=self.command)
        if self._dispatch(_GET_ROUTES, ctx):
            return
        self._send_json({"error": "Not found"}, 404)

    def _h_post_upload_docx(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        boundary = None
        if "boundary=" in content_type:
            boundary = content_type.split("boundary=", 1)[1].strip('"')
        if not boundary:
            self._send_json({"error": "缺少 boundary"}, 400)
            return
        # 解析 multipart
        parts = body.split(b"--" + boundary.encode())
        file_data = None
        filename = "upload.docx"
        for part in parts:
            if b"\r\n\r\n" in part:
                headers, data = part.split(b"\r\n\r\n", 1)
                # 提取文件名
                for h in headers.decode("latin-1").split("\n"):
                    if "filename=" in h:
                        filename = h.split("filename=", 1)[1].strip().strip('"\'')
                # 去除尾部边界标记
                if data.endswith(b"\r\n"):
                    data = data[:-2]
                if len(data) > 100:
                    file_data = data
                    break
        if not file_data:
            self._send_json({"error": "未找到文件数据"}, 400)
            return
        if not filename.lower().endswith(".docx"):
            self._send_json({"error": "仅支持 .docx 文件"}, 400)
            return
        result = parse_docx(file_data)
        if result["ok"]:
            self._send_json({"ok": True, "content": result["content"], "filename": filename})
        else:
            self._send_json(result, 500)
        return

    def _h_post_regen_episode(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        return self._handle_regen_episode(data)

    def _h_post_config(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        try:
            cfg = load_config()
            cfg.update(data)
            save_config(cfg)
            # 代理可达性随保存一并回报：填了「不在运行的代理」立刻能看见，
            # 不用等下一次出图才以「模型超时」的形式暴露问题。
            _p = (cfg.get("https_proxy") or "").strip()
            _alive = _proxy_alive(_p) if _p else True
            self._send_json({"ok": True, "proxy": _p, "proxy_alive": _alive})
        except Exception as e:
            self._send_json({"ok": False, "error": str(e)[:200]}, 500)
        return

    def _h_post_model_default(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        model_type = data.get("type")
        profile_name = data.get("profile")
        if model_type in ("image", "video", "llm", "vision", "tts") and profile_name:
            cfg = load_models()
            cfg.setdefault("defaults", {})
            cfg["defaults"][f"{model_type}_profile"] = profile_name
            save_models(cfg)
            self._send_json({"ok": True, "type": model_type, "profile": profile_name})
        else:
            self._send_json({"error": "Invalid parameters"}, 400)
        return

    def _h_post_failover(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        cfg = load_models()
        fo = cfg.setdefault("failover", {})
        if "enabled" in data:
            fo["enabled"] = bool(data["enabled"])
        profiles = cfg.get("profiles") or {}
        valid = set(profiles.keys())
        # vision 复用 llm 能力段（profile 里没有独立的 `vision` 键）
        cap_key = {"vision": "llm"}
        for t in ("llm", "image", "video", "vision"):
            key = "%s_order" % t
            if key in data:
                raw = data[key]
                if not isinstance(raw, list):
                    raw = []
                cap = cap_key.get(t, t)
                sup = set(n for n, p in profiles.items()
                          if isinstance(p, dict) and p.get(cap))
                fo[key] = [n for n in raw if n in valid and n in sup]
        save_models(cfg)
        self._send_json({"ok": True, "failover": fo})
        return

    def _h_post_models_enabled(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        name = (data.get("profile") or "").strip()
        if not name:
            self._send_json({"error": "profile 必填"}, 400)
            return
        enabled = bool(data.get("enabled", True))
        cfg = load_models()
        profiles = cfg.get("profiles") or {}
        if name not in profiles:
            self._send_json({"error": "未知的 profile: %s" % name}, 404)
            return
        # 停用的模型不参与任何生成链路（creds.py 的 get_fallback_chain /
        # profile_usable 已强制过滤）；这里只负责持久化该开关。
        profiles[name]["enabled"] = enabled
        save_models(cfg)
        self._send_json({"ok": True, "profile": name, "enabled": enabled})
        return

    def _h_post_models_apibase(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        name = (data.get("profile") or "").strip()
        if not name:
            self._send_json({"error": "profile 必填"}, 400)
            return
        api_base = (data.get("api_base") or "").strip()
        cfg = load_models()
        profiles = cfg.get("profiles") or {}
        if name not in profiles:
            self._send_json({"error": "未知的 profile: %s" % name}, 404)
            return
        # 仅修改该模型的 API Base（留空则清空，回落协议族默认地址）。
        # 不动该 profile 的其它配置（key、能力、标签等）。
        profiles[name]["api_base"] = api_base
        save_models(cfg)
        self._send_json({"ok": True, "profile": name, "api_base": api_base})
        return

    def _h_post_model_profile(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        name = (data.get("name") or "").strip()
        family = (data.get("family") or "").strip()
        label = (data.get("label") or "").strip()
        if not name or not family:
            self._send_json({"error": "name 与 family 必填"}, 400)
            return
        if not _mf.get_family(family):
            self._send_json({"error": "未知的协议族: %s" % family}, 400)
            return
        overrides = {
            "api_base": (data.get("api_base") or "").strip(),
            "env_key": (data.get("env_key") or "").strip() or None,
        }
        for cap in ("llm", "image", "video"):
            cv = data.get(cap) or {}
            if isinstance(cv, dict) and (cv.get("endpoint") or cv.get("model_id")):
                overrides[cap] = {
                    "endpoint": (cv.get("endpoint") or "").strip(),
                    "model_id": (cv.get("model_id") or "").strip(),
                }
        try:
            prof = _mf.build_profile_from_family(family, name, label, overrides)
        except Exception as e:
            self._send_json({"error": "构建 profile 失败: %s" % e}, 400)
            return
        cfg = load_models()
        cfg.setdefault("profiles", {})
        cfg["profiles"][name] = prof
        # 同步写入 credentials 空位（若该 profile 已有 key 则保留）
        creds = load_creds()
        if name not in creds:
            creds[name] = ""
            save_creds(creds)
        save_models(cfg)
        self._send_json({"ok": True, "name": name, "profile": prof})
        return

    def _h_post_master_key(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        new_key = (data.get("master_key") or "").strip()
        if not new_key:
            self._send_json({"error": "Missing master_key"}, 400)
            return
        # 检查是否已有加密凭据——更换主密钥会让旧密文无法解密
        creds = load_creds()
        has_encrypted = False
        for name, raw in creds.items():
            if isinstance(raw, str):
                raw = [raw]
            if isinstance(raw, list):
                for r in raw:
                    if isinstance(r, str) and r.startswith("enc:"):
                        has_encrypted = True
                        break
            if has_encrypted:
                break
        if has_encrypted and not data.get("confirm"):
            self._send_json({
                "error": "检测到已有加密凭据，更换主密钥会导致旧密文无法解密",
                "need_confirm": True,
            }, 409)
            return
        # 写入文件
        with _config_lock:
            atomic_write_json(MASTER_KEY_FILE, {"master_key": new_key})
        # 限制权限（Windows 上 chmod 无效，仅作参考）
        try:
            os.chmod(MASTER_KEY_FILE, 0o600)
        except Exception:
            pass
        self._send_json({"ok": True, "masked": new_key[:4] + "***" + new_key[-2:] if len(new_key) > 6 else "***"})
        return

    def _h_post_credentials(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        profile_name = data.get("profile")
        if not profile_name:
            self._send_json({"error": "Missing profile name"}, 400)
            return
        action = data.get("action", "")
        index = data.get("index")
        api_key = (data.get("key") or "").strip()
        creds = load_creds()
        raw = creds.get(profile_name)
        if isinstance(raw, str):
            raw = [raw]
        if not isinstance(raw, list):
            raw = []
        master = get_master_key() or ""
        # 前端 index 是「展示下标」（已滤占位符），映射回原始 raw 下标，
        # 保证编辑/删除精确命中用户看到的那一条（凭据混有占位符时不会错位）。
        vis = visible_creds(profile_name)
        if action == "clear":
            raw = []
        elif action == "delete" and isinstance(index, int):
            if 0 <= index < len(vis):
                ri = vis[index][0]
                raw = raw[:ri] + raw[ri + 1:]
            else:
                self._send_json({"error": "index 越界"}, 400)
                return
        elif api_key:
            if not master:
                self._send_json({"error": "未配置主密钥 SHUOHAO_MASTER_KEY，无法加密保存（密钥将以明文形式被拒绝）"}, 400)
                return
            enc = encrypt_secret(api_key, master)
            if isinstance(index, int):
                if not (0 <= index < len(vis)):
                    self._send_json({"error": "index 越界"}, 400)
                    return
                raw[vis[index][0]] = enc  # 替换指定行
            else:
                raw.append(enc)          # 新增
        else:
            self._send_json({"error": "Missing key or valid action"}, 400)
            return
        creds[profile_name] = raw
        save_creds(creds)
        shown = [mask_key(resolve_key(r)) for r in raw if resolve_key(r) not in PLACEHOLDER_KEYS]
        self._send_json({"ok": True, "count": len(shown), "masked": shown})
        return

    def _h_post_credentials_batch(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        profile_name = data.get("profile")
        keys_raw = data.get("keys")
        if not profile_name:
            self._send_json({"error": "Missing profile name"}, 400)
            return
        if not isinstance(keys_raw, list) or not keys_raw:
            self._send_json({"error": "Missing keys list"}, 400)
            return
        master = get_master_key() or ""
        if not master:
            self._send_json({"error": "未配置主密钥 SHUOHAO_MASTER_KEY，无法加密保存"}, 400)
            return
        creds = load_creds()
        raw = creds.get(profile_name)
        if isinstance(raw, str):
            raw = [raw]
        if not isinstance(raw, list):
            raw = []
        added = 0
        for k in keys_raw:
            k = (str(k) or "").strip()
            if not k or k in PLACEHOLDER_KEYS:
                continue
            enc = encrypt_secret(k, master)
            raw.append(enc)
            added += 1
        creds[profile_name] = raw
        save_creds(creds)
        self._send_json({
            "ok": True,
            "added": added,
            "count": len(raw),
            "masked": [mask_key(resolve_key(r)) for r in raw],
        })
        return

    def _h_post_credentials_test(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        profile_name = data.get("profile")
        if not profile_name:
            self._send_json({"error": "Missing profile"}, 400)
            return
        cfg = load_models()
        profiles = cfg.get("profiles", {})
        if profile_name not in profiles:
            self._send_json({"error": "Profile not found"}, 404)
            return
        # key 来源：① 显式传 key（兼容「测一段新 key」）；
        # ② 只传 index → 用已保存的当前 key（配置页「测试」按钮的默认行为）。
        key_val = (data.get("key") or "").strip()
        index = data.get("index")
        if not key_val and isinstance(index, int):
            vis = visible_creds(profile_name)
            if not (0 <= index < len(vis)):
                self._send_json({"error": "index 越界"}, 400)
                return
            key_val = vis[index][1]
        if not key_val:
            self._send_json({"error": "Missing key or valid index"}, 400)
            return
        profile = profiles[profile_name]
        # 优先用请求里指定的类型；没指定就按 image → video → llm 的顺序找该 profile 支持的第一个
        model_type = (data.get("type") or "").strip()
        if model_type not in ("image", "video", "llm") or not profile.get(model_type):
            model_type = ("image" if profile.get("image")
                          else "video" if profile.get("video")
                          else "llm" if profile.get("llm") else None)
        if not model_type:
            self._send_json({"error": "Profile has no image/video/llm config"}, 400)
            return
        model_cfg = profile.get(model_type) or {}
        base = (profile.get("api_base") or "").rstrip("/")
        endpoint = (model_cfg.get("endpoint") or "").lstrip("/")
        model_id = model_cfg.get("model_id", "")
        url = f"{base}/{endpoint}" if base and endpoint else ""
        if not url:
            self._send_json({"error": "Profile missing api_base or endpoint"}, 400)
            return
        try:
            import urllib.request
            import urllib.error
            if model_type == "image":
                payload = json.dumps({
                    "model": model_id,
                    "prompt": "test",
                    "size": "1024x1024",
                    "n": 1,
                }).encode()
                req = urllib.request.Request(
                    url, data=payload,
                    headers={"Authorization": f"Bearer {key_val}", "Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=15) as resp:
                    result = json.loads(resp.read())
                    self._send_json({"ok": True, "profile": profile_name, "type": model_type,
                                     "status": resp.status, "result": str(result)[:200]})
            elif model_type == "video":
                payload = json.dumps({
                    "model": model_id,
                    "prompt": "test",
                    "duration": 3,
                }).encode()
                req = urllib.request.Request(
                    url, data=payload,
                    headers={"Authorization": f"Bearer {key_val}", "Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=20) as resp:
                    body_text = resp.read().decode("utf-8", errors="replace")[:300]
                    self._send_json({"ok": True, "profile": profile_name, "type": model_type,
                                     "status": resp.status, "result": body_text})
            else:
                # 对话模型用极短的一次提问测连通性，成本远低于出图/出视频
                payload = json.dumps({
                    "model": model_id,
                    "messages": [{"role": "user", "content": "say OK"}],
                    "max_tokens": 8,
                }).encode()
                req = urllib.request.Request(
                    url, data=payload,
                    headers={"Authorization": f"Bearer {key_val}", "Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=20) as resp:
                    body_text = resp.read().decode("utf-8", errors="replace")[:300]
                    self._send_json({"ok": True, "profile": profile_name, "type": model_type,
                                     "status": resp.status, "result": body_text})
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="replace")[:300]
            self._send_json({"ok": False, "profile": profile_name, "type": model_type,
                             "status": e.code, "error": err_body})
        except Exception as e:
            self._send_json({"ok": False, "profile": profile_name, "type": model_type,
                             "error": str(e)[:300]})
        return

    def _h_post_credentials_reveal(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        profile_name = data.get("profile")
        index = data.get("index")
        if not profile_name or not isinstance(index, int):
            self._send_json({"error": "Missing profile or index"}, 400)
            return
        vis = visible_creds(profile_name)
        if not (0 <= index < len(vis)):
            self._send_json({"error": "index 越界"}, 400)
            return
        # 仅供配置页「编辑」弹窗回填当前明文；走 POST，明文不出现在 URL / 访问日志。
        self._send_json({"ok": True, "profile": profile_name, "index": index,
                         "key": vis[index][1], "masked": mask_key(vis[index][1])})
        return

    def _h_post_models_probe(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        # 轻量连通探测：只 GET api_base（3s 超时），不真发生成请求——
        # 能力表里逐行点「探测」用；真出图的连通测试走 /api/models/test。
        profile_name = (data.get("profile") or "").strip()
        cfg = load_models()
        profiles = cfg.get("profiles", {})
        if not profile_name or profile_name not in profiles:
            self._send_json({"error": "Profile not found"}, 404)
            return
        p = profiles[profile_name]
        base = (p.get("api_base") or "").rstrip("/")
        if not base:
            self._send_json({"error": "Profile missing api_base"}, 400)
            return
        import time as _t
        import urllib.request as _ur
        t0 = _t.time()
        ok = False
        detail = ""
        try:
            req = _ur.Request(base, method="GET")
            with _ur.urlopen(req, timeout=3) as _r:
                ok = True
                detail = "HTTP %d" % _r.status
        except Exception as e:
            detail = str(e)[:120]
        self._send_json({
            "ok": ok, "profile": profile_name, "api_base": base,
            "latency_ms": int((_t.time() - t0) * 1000), "detail": detail,
        })
        return

    def _h_post_skill_save(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        # ── SKILL.md 保存 / 快照恢复 ──────────────────────
        name = m.group(1)
        md = SKILLS_DIR / name / "SKILL.md"
        content = data.get("content")
        if not md.is_file():
            self._send_json({"error": f"SKILL.md 不存在: {name}"}, 404)
            return
        if not isinstance(content, str):
            self._send_json({"error": "缺少 content 字段"}, 400)
            return
        # 写入前自动快照（保留最近 20 份）
        snapdir = md.parent / ".snapshots"
        snapdir.mkdir(exist_ok=True)
        ts = time.strftime("%Y%m%d-%H%M%S")
        snap = snapdir / f"SKILL-{ts}.md"
        n = 1
        while snap.exists():
            snap = snapdir / f"SKILL-{ts}-{n}.md"
            n += 1
        shutil.copy2(md, snap)
        olds = sorted(snapdir.glob("SKILL-*.md"), key=lambda p: p.stat().st_mtime)
        for f in olds[:-20]:
            _safe_unlink(f)   # 快照删不掉就留着，最多多占一点磁盘
        md.write_text(content, encoding="utf-8", newline="\n")
        self._send_json({"ok": True, "saved": str(md.relative_to(PROJECT_ROOT)),
                         "snapshot": snap.name})
        return

    def _h_post_skill_restore(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        name = m.group(1)
        md = SKILLS_DIR / name / "SKILL.md"
        rel = data.get("snapshot") or ""
        snap = (SKILLS_DIR / name / rel).resolve()
        # 防路径穿越：必须在 .snapshots 目录内且是 .md
        if (md.parent / ".snapshots") not in snap.parents or snap.suffix != ".md" or not snap.is_file():
            self._send_json({"error": "无效的快照路径"}, 400)
            return
        # 恢复前也快照当前版本，防误恢复
        snapdir = md.parent / ".snapshots"
        ts = time.strftime("%Y%m%d-%H%M%S")
        cur_snap = snapdir / f"SKILL-{ts}-pre-restore.md"
        shutil.copy2(md, cur_snap)
        shutil.copy2(snap, md)
        self._send_json({"ok": True, "restored": snap.name, "backup": cur_snap.name})
        return

    def _h_post_models_test(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        model_type = data.get("type", "image")
        profile_name = data.get("profile")
        model = None
        if profile_name:
            model = get_model_by_profile(profile_name, model_type)
        if model is None:
            model = get_model(model_type)
        if not model:
            self._send_json({"error": "Model not configured"}, 404)
            return
        if not model["api_key_set"]:
            self._send_json({"error": "API Key not set", "model": model})
            return
        try:
            import urllib.request
            base = model["api_base"].rstrip("/")
            endpoint = model["endpoint"].lstrip("/")
            url = f"{base}/{endpoint}"
            if model_type == "image":
                payload = json.dumps({
                    "model": model["model_id"],
                    "prompt": "test",
                    "size": "1024x1024",
                    "n": 1,
                }).encode()
            elif model_type == "llm":
                # 对话模型用极短的一次提问做连通性测试（比图片便宜得多）
                payload = json.dumps({
                    "model": model["model_id"],
                    "messages": [{"role": "user", "content": "say OK"}],
                    "max_tokens": 8,
                }).encode()
            else:
                payload = None
            if payload is None:
                self._send_json({"ok": True, "model": model, "note": "视频模型暂无轻量测试端点，跳过实际请求"})
                return
            req = urllib.request.Request(
                url, data=payload,
                headers={"Authorization": f"Bearer {model['api_key']}", "Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                result = json.loads(resp.read())
                # 回包里不要带明文 key：get_model 会返回真实密钥，这里脱敏后再返回
                safe_model = dict(model)
                safe_model["api_key"] = mask_key(model.get("api_key", ""))
                self._send_json({"ok": True, "model": safe_model, "status": resp.status,
                                 "result": str(result)[:200]})
        except Exception as e:
            self._send_json({"ok": False, "model": model, "error": str(e)[:300]})
        return

    def _h_post_job_restart(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        # ── 重启续跑 ──────────────────────────────────────────────────────────────
        # 对 error/cancelled 的任务，复用其 output_dir 与 config 重新跑；已完成阶段
        # （⑥tenview/⑦分镜/⑤站位/①大纲 等）按 resume 跳过，从断点继续。
        # 外部 API（如 Agnes 图队列 503 过载）导致中断后，可一键重启接着干。
        jid = m.group(1)
        with jobs_lock:
            _j = jobs.get(jid)
            plan = list(_j.get("stage_plan") or []) if _j else []
            kind = (_j.get("run_kind") or "") if _j else ""
        ok, msg = _do_restart(jid)
        if not ok:
            self._send_json({"error": msg}, 400)
            return
        # 把本次重启的实际范围回给前端：分步子任务只重跑点名阶段，主任务/续跑是全量从断点续跑。
        # 极老的分步任务 stage_plan 曾因脱敏白名单丢成 []，无法还原成「只跑某阶段」，
        # 这时不猜、明确标记 plan_missing，让前端提示改用六步向导 ▶ 而不是误导成"分步重启"。
        scope = "stage" if (plan and kind == "stage") else "full"
        plan_missing = bool(kind == "stage" and not plan)
        self._send_json({"id": jid, "status": "running", "restart": True,
                         "scope": scope, "stage_plan": plan,
                         "plan_missing": plan_missing})
        return

    def _h_post_job_fallback(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        # ── 兜底守护开关 ──────────────────────────────────────────────────────────
        # 仅当本任务开启后才会在 error/cancelled 时由看门狗自动重启续跑（不会自动启动全局守护）。
        jid = m.group(1)
        enabled = bool((data or {}).get("enabled", True))
        with jobs_lock:
            job = jobs.get(jid)
            if not job:
                self._send_json({"error": "任务不存在"}, 404)
                return
            job["fallback_enabled"] = enabled
            _save_job(jid, job)
        self._send_json({"id": jid, "fallback_enabled": enabled})
        return

    def _h_post_retry_failed_shots(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        # ── 重试失败的关键帧镜头（按 tasks 表 status='failed' + action='keyframe_gen'）────
        # 只重跑失败的镜头，不重跑整个任务；按集分组后每集一次 agnes_keyframes.py（--cut 多值）。
        # 后台线程执行，HTTP 立即返回。
        jid = m.group(1)
        with jobs_lock:
            job = jobs.get(jid)
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        out_dir = job.get("output_dir") or (
            str(PROJECT_ROOT / job["output_rel"]) if job.get("output_rel") else "")
        board = os.path.join(out_dir, "storyboard", "board.json")
        cast = os.path.join(out_dir, "cast")
        scenes = os.path.join(out_dir, "scene-props")

        # ── 来源 A：生成阶段失败（tasks.status='failed'）──────────────
        # shot_key 形如 E01-01-c1 → 按集分组，cut 参数 = E01-01:1
        failed = JOBDB.get_failed_tasks(jid, action="keyframe_gen") if JOBDB.ok else []
        by_ep = {}
        n_gen = 0
        for t in failed:
            sk = t.get("shot_key") or ""
            seg_part, _, idx_part = sk.rpartition("-c")
            if not seg_part or not idx_part.isdigit():
                continue
            try:
                ep = int(seg_part.split("-")[0].lstrip("E"))
            except Exception:
                continue
            spec = "%s:%s" % (seg_part, idx_part)
            bucket = by_ep.setdefault(ep, [])
            if spec not in bucket:
                bucket.append(spec)
                n_gen += 1

        # ── 来源 B：QC 质检未通过（qc-results.json level=fail）────────
        # 旧逻辑只查 tasks.failed，而详情里「N 帧未通过」是 ⑩ 漂移检测的
        # 结论：那些帧图片已成功生成、tasks 里是 success，于是按钮秒回
        # retried=0、不启动任何子进程 → 网关零调用、观感「点了没反应」。
        # 这里复用 ⑩ 自动重出同一套 parse_qc_results + plan_regen 补清单。
        n_qc = 0
        qc_file = os.path.join(out_dir, "qc-results.json")
        if os.path.exists(qc_file):
            try:
                _by_frame, _qc_fails, _qc_warns = parse_qc_results(qc_file)
                _qc_plan = plan_regen(_qc_fails, os.path.join(out_dir, "frames"))
                for ep, specs in _qc_plan.items():
                    bucket = by_ep.setdefault(ep, [])
                    for spec in specs:
                        if spec not in bucket:
                            bucket.append(spec)
                            n_qc += 1
            except Exception as e:
                sys.stderr.write("retry-failed-shots qc-plan error: %s\n" % e)

        if not by_ep:
            self._send_json({
                "ok": True, "retried": 0, "gen_failed": 0, "qc_failed": 0,
                "msg": "没有可重跑的镜头（生成失败 0 个、QC 未通过 0 个）",
                "hint": "「生成失败」= 出图报错的镜头；「QC 未通过」= 漂移检测判 fail 的帧，两者分开记账。",
            })
            return
        if not os.path.exists(board):
            self._send_json({"error": "找不到 board.json，无法重试"}, 400)
            return
        n_total = sum(len(v) for v in by_ep.values())
        # 失败镜头重跑同样要占用产出目录：主任务还在跑时允许（同一 jid 重入），
        # 别的任务占用时拒绝，避免两路写同一批 frames。
        _conf = _run_conflicts(out_dir, jid)
        if _conf:
            self._send_json({"error": "产出目录正被任务 %s 占用，请稍后重跑失败镜头" % _conf,
                             "conflict": True}, 409)
            return
        _ok, _msg = acquire_run(out_dir, jid, "失败镜头重跑")
        if not _ok:
            self._send_json({"error": _msg, "conflict": True}, 409)
            return
        env = os.environ.copy()
        # 以前这里只 copy 了裸环境，没有主密钥/代理/官方 key，子进程解密
        # credentials.json 会失败，表现为「重试点了没反应」。与主流水线对齐。
        _mk = get_master_key()
        if _mk:
            env[MASTER_KEY_ENV] = _mk
        _pr = effective_proxy(job.get("config") or {})
        if _pr:
            env["HTTPS_PROXY"] = _pr
            env["HTTP_PROXY"] = _pr
        # P1 失败感知 key 账本：失败镜头重跑也拉 agnes_keyframes（复用 provider_gen 池），
        # 与主流水线同口径落本任务目录，延续既有冷却记忆。
        env["SHUOHAO_KEYPOOL_STATE"] = str(Path(out_dir) / ".keypool-state.json")
        try:
            _pool = resolve_profile_keys("agnes")
            if _pool:
                env["AGNES_API_KEY"] = _pool.pick()
        except Exception:
            pass

        def _run_retry():
            _TLS.job_id = jid
            try:
                for ep, cuts in sorted(by_ep.items()):
                    outdir = os.path.join(out_dir, "frames", "E%02d" % ep)
                    args = [sys.executable,
                            str(SKILLS_DIR / "character-refs" / "scripts" / "agnes_keyframes.py"),
                            "--storyboard", board, "--refs", cast, "--scenes", scenes,
                            "--outdir", outdir, "--ep", str(ep), "--force",
                            "--cut"] + cuts + [
                            "--jobdb", str(JOBS_DIR / "jobs.db"), "--job-id", jid]
                    try:
                        run_checked(jid, args, timeout=1800,
                                    cwd=str(PROJECT_ROOT), env=env)
                    except Exception as e:
                        sys.stderr.write("retry-failed-shots ep%d error: %s\n" % (ep, e))
            finally:
                _clear_active_procs(jid)
                release_run(out_dir, jid)

        threading.Thread(target=_run_retry, daemon=True).start()
        _parts = []
        if n_gen:
            _parts.append("生成失败 %d 个" % n_gen)
        if n_qc:
            _parts.append("QC 未通过 %d 个" % n_qc)
        self._send_json({
            "ok": True, "retried": n_total,
            "gen_failed": n_gen, "qc_failed": n_qc,
            "msg": "已启动重跑 %d 个镜头（%s）" % (n_total, "、".join(_parts) or "来源未分类"),
        })
        return

    def _h_post_regen_asset(self, ctx):
        """── 单项资产重出（报告页/步骤列表的「重出」小按钮）────────────────────
        POST /api/regen-asset
          { output_dir, kind: scene|prop|character|keyframe, id, prompt?, cascade? }

        kind=scene/prop   → provider_gen.py image --only <id>（改提示词则先写回 art.json）
        kind=character    → 十视图重出：composite 走 gen-studio --only <分区>（可单区补跑），
                            direct 走 gen-direct --force（整卡重出，direct 无分区概念）
        kind=keyframe     → agnes_keyframes.py --cut <seg>:<idx> --force（单镜重出）

        cascade=true（默认）：场景图重出后，引用该场景的关键帧一并重出（否则新旧混搭）。
        """
        data = ctx.data or {}
        output_dir = data.get("output_dir") or ""
        kind = str(data.get("kind") or "").strip().lower()
        target_id = str(data.get("id") or "").strip()
        new_prompt = data.get("prompt")
        new_description = data.get("description")  # 角色改描述（可编辑文本），仅 character/charview
        cascade = data.get("cascade")
        cascade = True if cascade is None else bool(cascade)

        if not output_dir:
            self._send_json({"error": "需要 output_dir"}, 400)
            return
        if kind not in ("scene", "prop", "character", "charview", "keyframe"):
            self._send_json({"error": "kind 只能是 scene/prop/character/charview/keyframe"}, 400)
            return
        if not target_id:
            self._send_json({"error": "需要 id（场景/道具 id、角色名、或 镜头 id）"}, 400)
            return

        # 相对路径按 PROJECT_ROOT 拼（8765 进程 CWD 是 webapp/，裸 resolve 会多拼一层）
        _out = Path(output_dir)
        out_dir = (_out if _out.is_absolute() else Path(PROJECT_ROOT) / _out).resolve()
        if not out_dir.is_dir():
            self._send_json({"error": "产出目录不存在"}, 400)
            return

        art_file = out_dir / "art" / "art.json"
        cast_dir = out_dir / "cast"
        board_file = out_dir / "storyboard" / "board.json"
        scenes_dir = out_dir / "frames" / "scenes"
        props_dir = out_dir / "scene-props"

        cfg = load_config()
        models_cfg = load_models()
        _defaults = models_cfg.get("defaults", {}) or {}
        img_profile = _defaults.get("image_profile", "agnes")
        img_fb = ",".join([p for p in get_fallback_chain("image", models_cfg)
                           if p and p != img_profile and profile_usable(p, "image", models_cfg)])

        # 提示词改写（仅 scene/prop）：写回 art.json 的 image.prompt
        if new_prompt is not None and kind in ("scene", "prop"):
            if not art_file.exists():
                self._send_json({"error": "缺少 art.json，无法改提示词"}, 400)
                return
            try:
                art = json.loads(art_file.read_text(encoding="utf-8"))
            except Exception as e:
                self._send_json({"error": "读 art.json 失败: %s" % e}, 400)
                return
            bucket = art.get("scenes" if kind == "scene" else "props") or []
            hit = next((x for x in bucket if str(x.get("id") or "") == target_id), None)
            if not hit:
                self._send_json({"error": "art.json 里没有 %s" % target_id}, 400)
                return
            hit.setdefault("image", {})["prompt"] = str(new_prompt).strip()
            try:
                art_file.write_text(json.dumps(art, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception as e:
                self._send_json({"error": "写回 art.json 失败: %s" % e}, 400)
                return

        # 角色十视图：定位 asset.json（角色目录名可能与角色名不同，用 cast.json 对齐）
        asset_path = None
        char_dir = None
        char_view = str(data.get("view") or "").strip()
        if kind in ("character", "charview"):
            asset_path = _find_char_asset(out_dir, target_id)
            if asset_path:
                char_dir = asset_path.parent
            if not asset_path:
                self._send_json({"error": "找不到角色「%s」的 asset.json" % target_id}, 400)
                return
            if kind == "charview" and char_view not in (
                    "face-front", "front-full", "side-full", "back-full", "face-45"):
                self._send_json({"error": "view 只能是 face-front/front-full/side-full/back-full/face-45"}, 400)
                return
            # 改描述：把可编辑文本写回 asset.json（resolvedDescription + layers/outfits 两处同步），
            # 必须在登记后台任务之前写，worker 重出时才读到新描述。
            if new_description is not None:
                try:
                    from char_desc import load_asset, save_asset
                    _asset = load_asset(str(asset_path))
                    _changed = _char_desc_apply(_asset, str(new_description))
                    if not _changed:
                        self._send_json({"error": "描述文本没有可识别的修改（格式应为【身份】... 每行一段）"}, 400)
                        return
                    save_asset(str(asset_path), _asset)
                except Exception as e:
                    self._send_json({"error": "写回角色描述失败: %s" % e}, 400)
                    return

        if kind == "keyframe":
            if not board_file.exists():
                self._send_json({"error": "缺少 board.json，无法重出关键帧"}, 400)
                return

        # 登记后台任务（挂在发起它的任务下，便于在列表里看进度）
        jid = _new_job_id()
        try:
            output_rel = str(out_dir.relative_to(PROJECT_ROOT))
        except ValueError:
            output_rel = str(out_dir)
        job = {
            "id": jid, "status": "running", "config": dict(cfg),
            "output_dir": str(out_dir), "output_rel": output_rel,
            "steps": [], "errors": [], "warnings": [],
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S"), "finished_at": None,
            "result": None, "last_update": time.time(), "_cancel": False,
            "stage_plan": ["单项重出"],
            "title": "重出 %s %s" % ({"scene": "场景", "prop": "道具",
                                     "character": "十视图", "charview": "定妆视图",
                                     "keyframe": "关键帧"}.get(kind, kind), target_id),
        }
        _conf = _run_conflicts(str(out_dir), jid)
        if _conf:
            self._send_json({"error": "产出目录正被任务 %s 占用，请稍后再试" % _conf, "conflict": True}, 409)
            return
        _ok, _msg = acquire_run(str(out_dir), jid, "单项重出")
        if not _ok:
            self._send_json({"error": _msg, "conflict": True}, 409)
            return

        env = os.environ.copy()
        _mk = get_master_key()
        if _mk:
            env[MASTER_KEY_ENV] = _mk
        _pr = effective_proxy(cfg)
        if _pr:
            env["HTTPS_PROXY"] = _pr
            env["HTTP_PROXY"] = _pr
        env["SHUOHAO_KEYPOOL_STATE"] = str(out_dir / ".keypool-state.json")
        try:
            _pool = resolve_profile_keys("agnes")
            if _pool:
                env["AGNES_API_KEY"] = _pool.pick()
        except Exception:
            pass

        steps = []
        label = {"scene": "场景", "prop": "道具", "character": "十视图",
                 "charview": "定妆视图", "keyframe": "关键帧"}[kind]

        def _run_regen():
            _TLS.job_id = jid
            try:
                if kind in ("scene", "prop"):
                    args = [sys.executable, str(SCRIPTS_DIR / "provider_gen.py"), "image",
                            "--profile", img_profile, "--art", str(art_file),
                            "--outdir", str(props_dir), "--only", target_id]
                    if img_fb:
                        args += ["--fallback-profiles", img_fb]
                    run_checked(jid, args, timeout=600, cwd=str(PROJECT_ROOT), env=env)
                    # 场景图双写归位到 frames/scenes/（与 ③b 同规则：slug 清洗后的文件名）
                    if kind == "scene":
                        _copy_scene_to_frames(art_file, props_dir, scenes_dir, target_id)
                    steps.append({"name": "重出%s %s" % (label, target_id), "status": "ok",
                                  "stdout": "已重出 %s %s" % (label, target_id)})
                    if cascade and kind == "scene":
                        _regen_keyframes_for_scene(jid, out_dir, board_file, cast_dir,
                                                   scenes_dir, target_id, env, steps)
                elif kind == "character":
                    _regen_character_tenview(jid, asset_path, char_dir, cfg, env, steps,
                                             target_id, cast_dir)
                elif kind == "charview":
                    _regen_char_view(jid, asset_path, char_view, env, steps, target_id)
                elif kind == "keyframe":
                    _regen_keyframe(jid, out_dir, board_file, cast_dir, scenes_dir,
                                    target_id, env, steps, cfg)
            except Exception as e:
                steps.append({"name": "重出%s %s" % (label, target_id), "status": "error",
                              "stderr": str(e)[:400]})
            finally:
                _clear_active_procs(jid)
                release_run(str(out_dir), jid)
                with jobs_lock:
                    if jid in jobs:
                        job = jobs[jid]
                        job["status"] = ("error" if any(s.get("status") in ("error", "fail")
                                                        for s in steps) else "done")
                        job["steps"] = steps
                        job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                        job["last_update"] = time.time()
                        _save_job(jid, job)

        with jobs_lock:
            jobs[jid] = job
            _save_job(jid, job)
        threading.Thread(target=_run_regen, daemon=True).start()
        self._send_json({"ok": True, "id": jid, "msg": "已启动重出 %s %s" % (label, target_id)})
        return

    def _h_post_staging_save(self, ctx):
        """站位报告里的「保存到任务」：把页面拖拽后的 staging.json 写回 run 目录。

        POST /api/staging/save
          { output_rel: "output/run-xxx", staging: {...} }
        output_rel 是报告页从自身 /api/output/ URL 反推出的 run 目录相对路径。
        写回后立刻重渲染 staging-report.html，让报告内嵌的 ORIGINAL 基准与文件一致
        ——否则新标签打开还是旧报告、localStorage 的脏标记 KEY 也对不上。
        原子替换（os.replace）规避 WorkBuddy safe-delete 守卫；失败不动原文件。
        """
        data = ctx.data or {}
        rel = str(data.get("output_rel") or "").strip().replace("\\", "/")
        staging = data.get("staging")
        if not rel:
            self._send_json({"error": "需要 output_rel"}, 400)
            return
        if ".." in rel.split("/") or rel.startswith("/"):
            self._send_json({"error": "非法路径"}, 400)
            return
        if not isinstance(staging, dict) or not isinstance(staging.get("scenes"), list):
            self._send_json({"error": "staging 数据不合法（缺少 scenes 数组）"}, 400)
            return
        base = (Path(PROJECT_ROOT) / rel).resolve()
        if not _is_within(base, Path(PROJECT_ROOT)) or not base.is_dir():
            self._send_json({"error": "产出目录不存在或越权"}, 403)
            return
        staging_file = base / "staging" / "staging.json"
        report_file = base / "staging" / "staging-report.html"
        if not staging_file.is_file():
            self._send_json({"error": "staging.json 不存在，无法保存"}, 400)
            return
        # 原子写：临时文件 + os.replace。绝不先删（safe-delete 守卫会 raise SystemExit）。
        tmp = staging_file.with_name("staging.save-%s.tmp" % uuid.uuid4().hex[:8])
        try:
            tmp.write_text(json.dumps(staging, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(str(tmp), str(staging_file))
        except SystemExit:
            self._send_json({"error": "写回被系统守卫拦截，原文件未改动"}, 500)
            return
        except Exception as e:
            self._send_json({"error": "写回失败: %s" % str(e)[:200]}, 500)
            return
        # 重渲染报告：让内嵌原始数据和「已保存」基准刷新。失败不影响已写回的 json，
        # 只提示用户重开报告可能仍是旧基准（下次跑⑧报告步骤会重渲染）。
        rd = "已保存到 staging.json"
        try:
            env = os.environ.copy()
            env["SHUOHAO_SKILLS_DIR"] = str(SKILLS_DIR)
            r = subprocess.run(
                [NODE, str(SKILLS_DIR / "novel-staging" / "scripts" / "novel-staging.mjs"),
                 "render", str(staging_file), "--html"],
                cwd=str(base), env=env, capture_output=True, text=True, timeout=120)
            if r.returncode == 0 and r.stdout.strip():
                rtmp = report_file.with_name("staging-report-%s.tmp" % uuid.uuid4().hex[:8])
                rtmp.write_text(r.stdout, encoding="utf-8")
                os.replace(str(rtmp), str(report_file))
                rd += "，报告已刷新"
            else:
                rd += "（报告刷新失败，重开页面可能仍是旧内容）"
        except Exception:
            rd += "（报告刷新失败，重开页面可能仍是旧内容）"
        self._send_json({"ok": True, "msg": rd})
        return

    def _h_post_job_keyframes(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        # ── 关键帧相册：扫描 frames 目录，返回缩略图/原图路径（供前端快速画廊）────
        jid = m.group(1)
        with jobs_lock:
            job = jobs.get(jid)
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        out_dir = job.get("output_dir") or (
            str(PROJECT_ROOT / job["output_rel"]) if job.get("output_rel") else "")
        frames = os.path.join(out_dir, "frames")
        items = []
        if os.path.isdir(frames):
            from urllib.parse import quote
            for ep_dir in sorted(os.listdir(frames)):
                ed = os.path.join(frames, ep_dir)
                if not os.path.isdir(ed):
                    continue
                for fn in sorted(os.listdir(ed)):
                    if fn.endswith("_thumb.webp"):
                        base = fn[:-len("_thumb.webp")]
                        full = os.path.join(ed, base + ".png")
                        if not os.path.exists(full):
                            continue
                        rel_thumb = os.path.relpath(os.path.join(ed, fn), PROJECT_ROOT).replace("\\", "/")
                        rel_full = os.path.relpath(full, PROJECT_ROOT).replace("\\", "/")
                        items.append({
                            "ep": ep_dir, "name": base,
                            # 镜头 id：E01-02-c3 → E01-02:3（单项重出用）
                            "regenId": ("%s:%s" % (base.rsplit("-c", 1)[0], base.rsplit("-c", 1)[1])
                                        if "-c" in base else ""),
                            "thumb": "/api/output/" + quote(rel_thumb),
                            "full": "/api/output/" + quote(rel_full),
                        })
        self._send_json({"items": items, "has_frames": os.path.isdir(frames)})
        return

    def _h_post_make_thumbs(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        # ── 为旧任务补生成关键帧缩略图（*_thumb.webp）──────────────────────────────
        jid = m.group(1)
        with jobs_lock:
            job = jobs.get(jid)
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        out_dir = job.get("output_dir") or (
            str(PROJECT_ROOT / job["output_rel"]) if job.get("output_rel") else "")
        made = 0
        # 关键帧（frames/E01/...）
        frames = os.path.join(out_dir, "frames")
        if os.path.isdir(frames):
            for ep_dir in sorted(os.listdir(frames)):
                ed = os.path.join(frames, ep_dir)
                if os.path.isdir(ed):
                    made = _make_thumb_dir(out_dir, os.path.join("frames", ep_dir), made)
        # 场景图（frames/scenes/...）
        made = _make_thumb_dir(out_dir, "frames/scenes", made)
        # 道具图（scene-props/...）
        made = _make_thumb_dir(out_dir, "scene-props", made)
        self._send_json({"ok": True, "made": made, "msg": "已生成 %d 张缩略图（关键帧+场景+道具）" % made})
        return

    def _h_post_run(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        novel_text = data.get("novel_text", "")
        outline_data = data.get("outline_data")
        # 六步向导：stage_plan 指定「只跑这些阶段」（到既有 output_dir 续跑），
        # 此时不需要再传小说/大纲——目录里已有 outline.json，①大纲走「沿用」分支。
        stage_plan = data.get("stage_plan")
        stage_plan = [str(s) for s in stage_plan] if isinstance(stage_plan, list) and stage_plan else None
        # 运行模式：auto（一键成片）/ step（步进手动）。后端逻辑不依赖它——
        # 步进由前端逐段 stage_plan 驱动，这里仅作任务元数据记录，供前端区分两种交互。
        mode = data.get("mode") or "auto"
        if mode not in ("auto", "step"):
            mode = "auto"
        # 「按新参数重生成大纲」只对 project 节点有意义；运行期私有键用 cfg 副本注入，
        # 不落 job.config（避免被 /api/job 序列化、或写进产物目录的配置快照）。
        regen_outline = bool(data.get("regen_outline")) and bool(stage_plan) and "project" in stage_plan

        # 必须有小说文本或大纲文件（阶段运行除外：产物已在目录里）
        if not novel_text.strip() and not outline_data and not stage_plan:
            self._send_json({"error": "请提供小说文本或上传 outline.json"}, 400)
            return

        jid = _new_job_id()          # 先取唯一 id，目录名也带上它
        output_dir = data.get("output_dir", "")
        if not output_dir:
            # ★ 秒级时间戳会碰撞：同一秒提交两个任务时，两条 job 指向同一个
            #   run-<ts> 目录，outline/board/frames/report 会被两路流水线写串。
            #   加上 jid 后缀后目录天然唯一；显式传入的目录则靠下面的占用锁把关。
            output_dir = str(PROJECT_ROOT / "output" /
                             ("run-%d-%s" % (int(time.time()), jid)))
        else:
            # ★ 加固：用户手填了「某已完成任务」的目录（里面有别的 jid 的 .jobid），
            #   且不是续跑/阶段运行（resume 或 stage_plan 都是有意的复用）→ 自动
            #   加 -<jid> 后缀另起目录，杜绝误覆盖旧任务成果，保证各任务各用各的。
            _owner = _dir_job_owner(output_dir)
            _reuse_intended = bool(data.get("reuse")) or bool(data.get("resume")) or bool(stage_plan)
            if _owner and _owner != jid and not _reuse_intended:
                output_dir = "%s-%s" % (output_dir.rstrip("/\\"), jid)
        try:
            output_dir = str(Path(output_dir).resolve())
        except Exception:
            pass
        # 存相对路径（供前端拼接 URL），绝对路径供内部使用
        try:
            output_rel = str(Path(output_dir).relative_to(PROJECT_ROOT))
        except ValueError:
            output_rel = output_dir

        cfg = load_config()
        # 合并请求参数前先留一份全局默认：后面用来判断「前端带来的值是不是
        # 表单被页面刷新重置后的默认值」（见 _inherit_run_params）。
        _glob_cfg = dict(cfg)
        # 合并请求参数
        for k in ["default_episodes", "default_duration", "default_episode_seconds",
                   "default_genre",
                   "default_look", "default_resolution", "default_duration_seconds",
                   "skip_scene_props", "skip_video_generation", "skip_drift_qc",
                   "force_restage", "video_grade", "episode_grade",
                   "video_first_frame", "qc_regen_rounds", "qc_fail_action",
                   "qc_block_max_fails"]:
            if k in data:
                cfg[k] = data[k]
        if stage_plan:
            cfg["stage_plan"] = stage_plan
            # 阶段运行必须续跑模式：沿用 outline/cast/board 等既有产物，只重跑目标阶段
            resume = True
        else:
            cfg.pop("stage_plan", None)  # config.json 里就算有也别影响全量跑
            resume = bool(data.get("resume"))
        # 步进模式的「尾部跳过抑制」标志在 run_job() 里用 cfg 副本注入，
        # 不写进 job.config（否则会被 /api/job 序列化、也可能落进 run 目录的 config.json）。
        job = {
            "id": jid,
            "status": "running",
            "config": cfg,
            "output_dir": output_dir,
            "output_rel": output_rel,
            "steps": [],
            "errors": [],      # 致命错误：只有这类才判任务失败
            "warnings": [],    # 非致命告警：任务算成功，但要让人看见
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "finished_at": None,
            "result": None,
            "last_update": time.time(),   # 看门狗用：最后一次进度更新时间
            "_cancel": False,  # 运行时标记，前端可触发停止
            "fallback_enabled": False,    # 兜底守护：默认关闭，需用户在任务上手动开启
            "fallback_restarts": 0,      # 兜底自动续跑次数（防死循环）
            "stage_plan": list(stage_plan or []),
            "mode": mode,
        }
        conflict_msg = ""
        with jobs_lock:
            # ★ 目录独占：不同 jid 一律拒绝，包括「显式传入一个正在跑的
            #   output_dir」「六步向导在主任务没结束时又发起单步重跑」。
            #   占用检查与登记必须在同一把锁内完成，避免检查完被别人抢先。
            _conf = _run_conflicts(output_dir, jid)
            if _conf:
                conflict_msg = ("产出目录正被任务 %s 占用，请等它结束或改用新目录"
                                % _conf)
            else:
                _ok, _msg = acquire_run(output_dir, jid,
                                        "全链路" if not stage_plan else "六步向导单步")
                if not _ok:
                    conflict_msg = _msg
                else:
                    # 沿用已有产出目录 = 分步任务/续跑任务，挂到该目录的主任务下；
                    # 全新目录才是主任务。必须在锁内判定，避免两次启动互相抢主。
                    parent_id, run_kind = _resolve_parent(output_rel, stage_plan)
                    job["parent_id"] = parent_id
                    job["run_kind"] = run_kind if parent_id else "main"
                    # 同一 run 的各阶段必须用同一套参数（尤其单集时长）：表单被页面
                    # 刷新重置后静默回落成全局默认值，会把 90 秒的任务改成 120 秒。
                    # 在这里以主任务实际用的参数为基线纠正（job["config"] 是 cfg 的
                    # 同一份引用，随后 _save_job 会把纠正后的值落盘）。
                    _inherit_run_params(cfg, data, parent_id, _glob_cfg)
                    jobs[jid] = job
                    _save_job(jid, job)
        if conflict_msg:
            self._send_json({"error": conflict_msg, "conflict": True}, 409)
            return

        # 异步执行
        def run_job():
            # 运行期参数用副本：_step_mode 只给 Runner 看，不进 job.config / 产物目录。
            _run_cfg = dict(cfg)
            if mode == "step":
                _run_cfg["_step_mode"] = True
            if regen_outline:
                _run_cfg["_regen_outline"] = True

            def cb(steps):
                with jobs_lock:
                    if jid not in jobs:
                        return
                    job["steps"] = steps
                    job["last_update"] = time.time()
                    _save_job(jid, job)
            try:
                result = run_pipeline(novel_text, output_dir, _run_cfg, outline_data, progress_callback=cb, resume=resume, job_id=jid)
                with jobs_lock:
                    if jid not in jobs:
                        return
                    if job.get("_stalled"):
                        # 已被看门狗判定为卡死并强制终止：保持 error，不要被 worker 收尾覆盖成 done/cancelled
                        job["status"] = "error"
                        if not job.get("errors"):
                            job["errors"] = ["任务被看门狗判定为卡死并已强制终止"]
                        job["finished_at"] = job.get("finished_at") or time.strftime("%Y-%m-%d %H:%M:%S")
                        job["last_update"] = time.time()
                        _save_job(jid, job)
                        return
                    if job.get("_cancel"):
                        job["status"] = "cancelled"
                        job["errors"] = ["用户已取消"]
                        job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                        _save_job(jid, job)
                        return
                    job["steps"] = result.get("steps", [])
                    job["warnings"] = result.get("warnings", [])
                    # 只有 errors（致命）非空才算失败；warnings 只做提醒。
                    # 以前任何一处非致命失败（单个角色卡出图失败、某集视频段超时）都会
                    # 把整个任务判失败，用户看到「失败」但 90% 产物其实是好的。
                    if result.get("errors"):
                        job["status"] = "error"
                        job["errors"] = result["errors"]
                    else:
                        job["status"] = "done"
                    job["result"] = result
                    job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    job["last_update"] = time.time()
                    _save_job(jid, job)
            except SystemExit as e:
                # SystemExit 不属于 Exception。WorkBuddy 的 safe-delete 守卫用它表达
                # 「删除需要确认」，一旦在流水线里触发就会跳过下面的 except Exception，
                # 整个 job 线程静默退出 → 任务永远挂在 running、没有任何 traceback。
                # 这里显式接住，落成 error，让用户看得见「哪一步出的问题」。
                _sys_msg = "流水线被安全守卫中断（SystemExit）: %s" % str(e)[:200]
                try:
                    _log_pipeline_error(jid, output_dir, _sys_msg)
                except Exception:
                    pass
                with jobs_lock:
                    if jid in jobs:
                        job["status"] = "error"
                        job["errors"] = [_sys_msg]
                        job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                        job["last_update"] = time.time()
                        try:
                            _save_job(jid, job)
                        except Exception:
                            pass
            except Exception as e:
                import traceback as _tb
                _tb_text = "".join(_tb.format_exception(type(e), e, e.__traceback__))
                # 堆栈写进本任务自己的目录，全局日志只留一行索引：
                # 多任务同时异常时不再把所有堆栈交错混进同一个文件。
                _log_pipeline_error(jid, output_dir, _tb_text)
                with jobs_lock:
                    if jid not in jobs:                        return
                    if job.get("_stalled"):
                        # 看门狗已判「长时间无进度=卡死」并强制终止：保持 error + 它写入的
                        # 「已 N 分钟没有任何进度更新」真实原因。看门狗杀子进程会置 _cancel，
                        # 若落到下面 _cancel 分支就会覆盖成 cancelled/「用户已取消」，
                        # 误导用户以为是自己点了停止（f21296b7 的 ⑩ 漂移检测正是此坑）。
                        # 正常收尾分支 2774 早有同样保护，这里 except 路径此前漏了。
                        job["status"] = "error"
                        if not job.get("errors"):
                            job["errors"] = ["任务被看门狗判定为卡死并已强制终止"]
                    elif job.get("_cancel") or isinstance(e, _PipelineCancelled):
                        # 用户停止（_cancel 标记 / 填充循环抛出的取消异常）→ 落 cancelled，
                        # 不能进下面的 error 分支把状态又翻成失败。
                        job["status"] = "cancelled"
                        job["errors"] = ["用户已取消"]
                    else:
                        job["status"] = "error"
                        job["errors"] = [str(e)]
                        job["traceback"] = _tb_text[-4000:]
                    job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    _save_job(jid, job)
            finally:
                _clear_active_procs(jid)
                release_run(output_dir, jid)

        _deleted = False
        with jobs_lock:
            if jid in jobs:
                _th = threading.Thread(target=run_job, daemon=True)
                job["_thread"] = _th   # 看门狗据此判断线程是否还活着（不落盘）
            else:
                _deleted = True
        if _deleted:
            release_run(output_dir, jid)
            self._send_json({"error": "任务记录已被删除"}, 409)
            return
        _th.start()
        # 注意：这里绝不能再来一次 Thread(...).start()——之前多了一行，
        # 每个任务会被跑两遍（双倍 LLM 调用、两路同时写同一 output 目录、进度互相覆盖）。
        self._send_json({"id": jid, "status": "running"})
        return

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/")
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length) if length > 0 else b"{}"
        content_type = self.headers.get("Content-Type", "")
        try:
            data = json.loads(body.decode("utf-8"))
        except Exception:
            data = {}
        ctx = _Req(path=path, data=data, body=body, content_type=content_type, command=self.command)
        if self._dispatch(_POST_ROUTES, ctx):
            return
        self._send_json({"error": "Not found"}, 404)

    def _handle_regen_episode(self, data):
        """单集重切共用处理：POST /api/regen-episode（前端现行）与旧 DELETE 语义都走这里。

        改为后台任务：同步做必要预检（缺文件/缺模型立即 400），随后登记一条 job 记录并在
        后台线程跑「⑦重切 + ⑨重出该集视频 + ⑪重拼合集 + ⑧补报告」，期间 steps 实时落库，
        前端任务列表/详情即可看到进度（不再卡在按钮上无反馈）。HTTP 立即返回 job id。
        """
        output_dir = data.get("output_dir")
        parent_jid = data.get("parent_jid") or ""
        try:
            episode = int(data.get("episode"))
        except (TypeError, ValueError):
            self._send_json({"error": "需要整数 episode"}, 400)
            return
        if not output_dir:
            self._send_json({"error": "需要 output_dir"}, 400)
            return
        # 读取前端传来的质感开关（单集重跑时沿用当前 UI 选择）
        cfg_patch = {}
        for k in ("video_grade", "episode_grade"):
            if k in data:
                cfg_patch[k] = bool(data[k])
        # 前端传来的是相对 output_rel（如 output/run-xxx），而 8765 进程 CWD 是
        # webapp/（start-webapp.bat 里 cd /d "%~dp0"），裸 Path().resolve() 会多拼
        # 一层 webapp → board.json 找不到 → 单集重跑在预检就 400、没建任务没调网关。
        # 与全项目其它 handler 统一口径：相对路径按 PROJECT_ROOT 拼，绝对路径保持原样。
        _out = Path(output_dir)
        output_path = (_out if _out.is_absolute() else Path(PROJECT_ROOT) / _out).resolve()
        board_file = output_path / "storyboard" / "board.json"
        staging_file = output_path / "staging" / "staging.json"
        if not board_file.exists():
            self._send_json({"error": "未找到 board.json，请先完整跑一次流水线"}, 400)
            return
        if not staging_file.exists():
            self._send_json({"error": "未找到 staging.json"}, 400)
            return
        script_file = output_path / "script" / "script.json"
        outline_file = output_path / "outline" / "outline.json"
        cast_file = output_path / "characters" / "cast.json"
        art_file = output_path / "art" / "art.json"
        cast_dir = output_path / "cast"
        for f in (script_file, outline_file, cast_file, art_file):
            if not f.exists():
                self._send_json({"error": "缺少 %s，无法重切" % f.name}, 400)
                return
        llm_spec = _llm_spec()
        if not llm_spec:
            self._send_json({"error": "需要先配置对话模型(llm_profile)才能重切分镜"}, 400)
            return
        try:
            output_rel = str(output_path.relative_to(PROJECT_ROOT))
        except ValueError:
            output_rel = str(output_path)
        cfg = load_config()
        for k in ("video_grade", "episode_grade"):
            if k in cfg_patch:
                cfg[k] = cfg_patch[k]
        models_cfg = load_models()
        _defaults = models_cfg.get("defaults", {}) or {}
        vid_profile = _defaults.get("video_profile", "agnes")
        vid_chain = get_fallback_chain("video", models_cfg)
        vid_fb = ",".join([p for p in vid_chain
                           if p and p != vid_profile and profile_usable(p, "video", models_cfg)])

        # 登记后台任务（挂到发起它的任务下，便于在列表里看进度）
        jid = _new_job_id()
        job = {
            "id": jid,
            "status": "running",
            "config": dict(cfg),
            "output_dir": str(output_path),
            "output_rel": output_rel,
            "steps": [],
            "errors": [],
            "warnings": [],
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "finished_at": None,
            "result": None,
            "last_update": time.time(),
            "_cancel": False,
            "fallback_enabled": False,
            "fallback_restarts": 0,
            "stage_plan": ["⑦分镜(切镜)", "⑨视频生成", "⑪合集视频"],
            "title": "单集重跑 E%02d" % episode,
        }
        conflict_msg = ""
        with jobs_lock:
            # 单集重跑会写 storyboard/frames/report，绝不能与主任务并行。
            _conf = _run_conflicts(str(output_path), jid)
            if _conf:
                conflict_msg = "产出目录正被任务 %s 占用，单集重跑需等它结束" % _conf
            else:
                _ok, _msg = acquire_run(str(output_path), jid, "单集重跑 E%02d" % episode)
                if not _ok:
                    conflict_msg = _msg
                else:
                    parent_id, run_kind = _resolve_parent(output_rel, job["stage_plan"])
                    # 前端在详情弹窗里点，父任务就是当前任务，优先用前端给的（更准确）
                    if parent_jid and jobs.get(parent_jid):
                        parent_id, run_kind = parent_jid, "stage"
                    job["parent_id"] = parent_id
                    job["run_kind"] = run_kind if parent_id else "main"
                    jobs[jid] = job
                    _save_job(jid, job)
        if conflict_msg:
            self._send_json({"error": conflict_msg, "conflict": True}, 409)
            return

        def _worker():
            _TLS.job_id = jid
            steps = job["steps"]
            def _notify():
                with jobs_lock:
                    if jid not in jobs:
                        return
                    job["steps"] = steps
                    job["last_update"] = time.time()
                    _save_job(jid, job)
            try:
                env = os.environ.copy()
                _mk = get_master_key()
                if _mk:
                    env[MASTER_KEY_ENV] = _mk
                _proxy2 = effective_proxy(cfg)
                if _proxy2:
                    env["HTTPS_PROXY"] = _proxy2
                    env["HTTP_PROXY"] = _proxy2
                # P1 失败感知 key 账本：与主流程同口径落本任务目录，⑨ 视频子进程共享冷却记忆。
                env["SHUOHAO_KEYPOOL_STATE"] = str(output_path / ".keypool-state.json")
                # 先用当前 staging 刷新 board 的走位句（保留 segments 不动）
                _refresh_board_blocking_from_staging(str(board_file), str(staging_file), str(script_file),
                                                     str(outline_file), str(art_file), str(cast_file),
                                                     env, steps, _notify)
                # ⑦ 单集重切（会用刷新后的走位句），其余集 segments 保持不变；
                # 段长用 cfg 的「每段时长」，单切长度自动锁定 2–5 秒。
                seg_duration = int(cfg.get("default_duration_seconds", 10) or 10)
                _generate_storyboard_agnes(str(script_file), str(outline_file), str(cast_file), str(art_file),
                                           str(board_file), cfg, llm_spec, steps, _notify,
                                           seg_duration=seg_duration, only_ep=episode)
                # ⑨ 仅重出该集视频
                generate_videos_for_board(str(board_file), output_path / "frames", str(script_file),
                                          cast_dir, cfg, vid_profile, env, steps, _notify,
                                          vid_fb=vid_fb, only_eps=[episode])
                # ⑪ 仅重拼该集合集视频（frames/episodes/E0x.mp4 + 播放页）
                concatenate_episode_videos(str(board_file), output_path / "frames", cfg, steps, _notify,
                                           only_eps=[episode])
                # 报告补渲染：把该集新关键帧/视频反映进各报告
                frames_root = output_path / "frames"
                if frames_root.exists() and any(frames_root.glob("*/*.png")):
                    _render_run_reports(output_path, steps, tag="⑧报告·补渲染", env=env)
                with jobs_lock:
                    if jid not in jobs:
                        return
                    if job.get("_stalled"):
                        # 看门狗判卡死并强杀：保持 error + 真实卡死原因，不被下面
                        # _cancel 覆盖成「用户已取消」（与主 worker 收尾分支同逻辑）。
                        job["status"] = "error"
                        if not job.get("errors"):
                            job["errors"] = ["任务被看门狗判定为卡死并已强制终止"]
                    elif job.get("_cancel"):
                        job["status"] = "cancelled"
                        job["errors"] = ["用户已取消"]
                    else:
                        job["status"] = "done"
                    job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    job["last_update"] = time.time()
                    _save_job(jid, job)
            except Exception as e:
                import traceback as _tb
                _t = "".join(_tb.format_exception(type(e), e, e.__traceback__))
                with jobs_lock:
                    if jid not in jobs:
                        return
                    if job.get("_stalled"):
                        job["status"] = "error"
                        if not job.get("errors"):
                            job["errors"] = ["任务被看门狗判定为卡死并已强制终止"]
                    elif job.get("_cancel"):
                        job["status"] = "cancelled"
                        job["errors"] = ["用户已取消"]
                    else:
                        job["status"] = "error"
                        job["errors"] = [str(e)]
                        job["traceback"] = _t[-4000:]
                    job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    _save_job(jid, job)
            finally:
                _clear_active_procs(jid)
                release_run(str(output_path), jid)

        _deleted = False
        with jobs_lock:
            if jid in jobs:
                _th = threading.Thread(target=_worker, daemon=True)
                job["_thread"] = _th
            else:
                _deleted = True
        if _deleted:
            release_run(str(output_path), jid)
            self._send_json({"error": "任务记录已被删除"}, 409)
            return
        _th.start()
        self._send_json({"ok": True, "id": jid, "episode": episode,
                         "msg": "已提交后台重跑，可在任务列表查看进度"})
        return

    def _h_delete_job(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        jid = m.group(1)
        with jobs_lock:
            job = jobs.get(jid)
            if not job:
                self._send_json({"error": "任务不存在"}, 404)
                return
            # worker 仍活着就必须走取消分支，不能按「已结束」删掉内存记录：
            # 状态可能已被上一次停止写成 cancelled，但 ⑨ 视频循环仍在跑；
            # 一旦 pop，worker 的 _is_cancelled() 永远读不到取消标记。
            # 此时主记录还在，子任务当然也不连带删。
            if job.get("status") == "running" or _job_worker_alive(job):
                job["status"] = "cancelled"
                job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                # 一次性杀掉该 job 所有在册子进程树（⑨视频/关键帧/报告等），
                # 不再只 terminate 单个 _proc —— 那正是停止后视频继续生成的原因。
                _cancel_job_runtime(jid, job)
                _save_job(jid, job)
                self._send_json({"ok": True, "id": jid, "action": "cancelled",
                                 "deleted": 0, "cascade": 0, "cancelled": 1})
                return
            # 主任务连同整棵子任务树一起删除；运行中后代由 cascade 安全地改为停止。
            res = _delete_jobs_cascade([jid])
            self._send_json({"ok": True, "id": jid, "action": "deleted",
                             "deleted": res["deleted"], "cascade": res["cascade"],
                             "cancelled": res["cancelled"], "promoted": res["promoted"]})
        return

    def _h_delete_regen_episode(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        # ── 单集重跑：用当前 staging.json 重切该集分镜 + 只重出该集视频（不碰 ①–⑤）──
        return self._handle_regen_episode(data)

    def _h_delete_jobs(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        # 批量删除 / 清空：删除主任务时连带删除它的整棵分步/续跑子树。
        # 运行中任务保留「停止而非删除」的既有语义（原因见 _delete_jobs_cascade）。
        body = data if isinstance(data, dict) else {}
        ids = body.get("ids") or []
        clear_all = bool(body.get("clear_all", False))
        with jobs_lock:
            res = _delete_jobs_cascade(ids, clear_all=clear_all)
        self._send_json({"ok": True, "deleted": res["deleted"],
                         "cascade": res["cascade"], "cancelled": res["cancelled"],
                         "skipped_running": res["skipped_running"],
                         "promoted": res["promoted"]})
        return

    def do_DELETE(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/")
        _len = int(self.headers.get("Content-Length", 0) or 0)
        try:
            data = json.loads(self.rfile.read(_len).decode("utf-8")) if _len > 0 else {}
        except Exception:
            data = {}
        if not isinstance(data, dict):
            data = {}
        ctx = _Req(path=path, data=data, command=self.command)
        if self._dispatch(_DELETE_ROUTES, ctx):
            return
        self._send_json({"error": "Not found"}, 404)


# ── 前端 HTML ─────────────────────────────────────────

HTML_PAGE_PATH = HERE / "static" / "index.html"
_HTML_CACHE = {"mtime": 0.0, "text": ""}


def _load_html_page():
    """前端页面拆到独立静态文件 webapp/static/index.html（便于维护，改 HTML 不必动 server.py 大段代码）。
    按 mtime 缓存；保留 ${PROJECT_ROOT} 注入。"""
    global _HTML_CACHE
    with _config_lock:
        try:
            mtime = HTML_PAGE_PATH.stat().st_mtime
            if mtime != _HTML_CACHE["mtime"]:
                _HTML_CACHE["text"] = HTML_PAGE_PATH.read_text(encoding="utf-8")
                _HTML_CACHE["mtime"] = mtime
        except Exception:
            if not _HTML_CACHE["text"]:
                _HTML_CACHE["text"] = "<h1>前端页面缺失：webapp/static/index.html</h1>"
        return _HTML_CACHE["text"]



# ── 主函数 ──────────────────────────────────────────

def main():
    import argparse
    ap = argparse.ArgumentParser(description='短剧制作流水线 Web 服务器')
    ap.add_argument('--port', type=int, default=8765, help='监听端口（默认 8765）')
    ap.add_argument('--host', default='127.0.0.1', help='绑定地址（默认 127.0.0.1）')
    args = ap.parse_args()

    # P6：运行时资源在此显式组装（import 时零副作用）。init_runtime() 内部
    # 先取单实例锁再打开 jobs.db；取锁失败直接退出，连库都不碰。
    if not init_runtime():
        print("ⓘ 已有一个 Web 服务实例在运行（.jobs/server.lock 被占用）。")
        print("  本进程直接退出，避免误标运行中的任务、双写 jobs.db 或抢占同一产出目录。")
        return
    _load_jobs()
    _start_watchdog()
    # ThreadingHTTPServer：每请求一线程。单线程版里任何慢请求（出图探测、
    # 大目录扫描、管道轮询）都会卡住整个 UI；共享状态已由 jobs_lock 保护。
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"🎬 短剧制作流水线 Web UI")
    print(f"   地址: http://{args.host}:{args.port}")
    print(f"   已加载 {len(jobs)} 个任务（唯一数据源：{JOBDB.db_path}）")
    print(f"   按 Ctrl+C 停止\n")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
        server.server_close()


if __name__ == '__main__':
    main()
