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

# P43：进程内第一行时间戳。启动慢有两个来源——解释器/模块导入（在它之前）与
# init_runtime/_load_jobs/注入 mixin（在它之后），分开记才看得出该动哪一段。
_T_PROC = time.time()
_LAUNCH_EPOCH = None
try:
    _LAUNCH_EPOCH = float(os.environ.get("SHUOHAO_LAUNCH_EPOCH") or 0) or None
except Exception:
    _LAUNCH_EPOCH = None

import math as _math
import uuid
import subprocess
import shutil
import base64
import hashlib
import hmac
import gzip
import ipaddress
import secrets
import random
import copy
import atexit
import threading
from collections.abc import MutableMapping
from http.server import HTTPServer, ThreadingHTTPServer, BaseHTTPRequestHandler
# 模块级 import：`from urllib.parse import ...` 不会绑定 `urllib` 这个名字，
# 而多处函数体里用 `urllib.error.HTTPError` 兜底，只在函数内 local import 时
# 其它函数会 NameError（曾导致 ⑤剧本 trimming 直接崩）。这里统一绑定。
import urllib.request
import urllib.error
from urllib.parse import urlparse, parse_qs, quote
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
# 画布连边写回后的受影响资产分析（纯 diff）：区分「只换序→只重拼合集」与
# 「改了镜头内容→关键帧+视频也要重出」。写回 handler 用它落 writeback-impact.json。
from storyboard_impact import compute_writeback_impact  # noqa: E402
# P0-3 usage 记账：任务收尾时从 <run>/.usage.jsonl 汇总落 job["usage"] 入 SQLite。
from usage_ledger import summary as _usage_summary  # noqa: E402 (SCRIPTS_DIR 已在 path)
# 运行时依赖解析 / 预检（ffmpeg、node、Pillow 的可移植定位）。/api/system/deps 用它。
import runtime_deps as _runtime_deps  # noqa: E402
# 世界观设定锚（story bible）：题材/年代/服制/禁现代元素的**单一来源**。
# 任何环节（②角色 / ③圣经卡 / ⑦分镜）需要"这是古代中国仙侠世界"这类约束时，一律从这里取。
from story_bible import (  # noqa: E402
    build_bible, bible_block, lint_costume, apply_fixes, fallback_rewrite, generic_look,
)
from cast_anchor import (  # noqa: E402
    resolve_and_remember as _resolve_cast_spec, looks_group as _looks_group_char,
)
# P80：支路口径的唯一入口。本文件与 handlers_* 里一律 `lane_scope.xxx(...)`，
# 不再各自写 `(job.get("lane") or "drama") == ...`。
import lane_scope  # noqa: E402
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
from job_mirror import MirrorWriter  # noqa: E402
from job_runtime import (  # noqa: E402
    _ACTIVE_PROCS, _ACTIVE_PROCS_LOCK, _PipelineCancelled, _TLS, _cancel_job_runtime,
    _check_cancelled, _clear_active_procs, _current_job_id, _job_cancelled, _job_gate_log_dir,
    _job_worker_alive, _kill_proc_tree, _register_proc, _set_current_job, _unregister_proc,
    bind_jobs, run_checked, system_exit_message
)
from creative import (  # noqa: E402
    _OVERRUN_RE, _SHORTFALL_RE, _episode_seconds, _extend_script_agnes, _fix_script_gates, _generate_outline_agnes, _generate_script_agnes,
    _match_scene_by_idx, _parse_overrun, _parse_shortfall, _script_validate, _sync_scene_characters, _trim_script_agnes, _with_scene_index
)
from creative_cast import _DETAIL_PARTS, _DETAIL_SLOTS, _GENDER_FEMALE_WORDS, _GENDER_MALE_WORDS, _MAX_DETAILS, _compose_mob_sheet, _detail_slot_guess, _ensure_en_text, _fill_cast_persona, _fill_source, _fit_contain, _fix_cast_gender, _fix_details, _gen_intake_agnes, _gen_mob_members, _infer_gender_from_source, _mob_sheet_valid, _mob_sheet_version_file, _normalize_intake, _repair_intake_costume  # noqa: E402
from creative_art import _fill_art_scenes  # noqa: E402
from board import (  # noqa: E402
    CAMERA_MOVES_ZH, SHOT_SIZES_ZH, _BANNED_FOR_SHOT, _CAMERA_MOVES_JSCAM, _SHOT_SIZES,
    _STABILITY, _as_int_pair, _assemble_episode, _assign_seconds, _build_blocking,
    _build_h3_zh, _creative_prompt, _distribute_beats, _enrich_agnes_prompts, _ep_cut_count,
    _fix_cut, _generate_keyframes, _generate_storyboard_agnes, _group_segments, _h3_time,
    _line_chars, _merge_staging_blocking, _parse_script_beats,
    _refresh_board_blocking_from_staging, _render_run_reports, _sanitize_shot,
    _script_line_beats, _staging_has_manual_placements, _validate_board,
)
from board_video import generate_videos_for_board, list_board_seg_ids, plan_missing_video_segs, seg_ids_to_eps  # noqa: E402

# P5：流水线 Step 编排（业务实现已移出 server.py）
from pipeline import build_context, Runner  # noqa: E402
from pipeline_steps import PIPELINE  # noqa: E402


def _json_safe(o, _depth=0):
    """把 NaN / ±Infinity 洗成 None（浏览器只认有限数），其余原样。"""
    if _depth > 12:
        return o
    if isinstance(o, float):
        return o if _math.isfinite(o) else None
    if isinstance(o, dict):
        return {k: _json_safe(v, _depth + 1) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_json_safe(v, _depth + 1) for v in o]
    return o


def _is_local_origin(origin):
    """CORS 白名单：只认本机来源，供 apps/canvas (8080/8087) 或 file:// 跨域写回。

    file:// 页面发出的 Origin 是字符串 "null"；本机服务的 Origin 形如
    http://127.0.0.1:8087 / http://localhost:8080。外站一律 False。
    """
    s = str(origin or "").strip()
    if s == "null":
        return True
    m = re.match(r"^https?://(127\.0\.0\.1|localhost)(?::\d+)?/?$", s)
    return bool(m)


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


def resolve_output_dir(raw, *, must_exist=False):
    """把前端传来的产出目录收敛成 PROJECT_ROOT 内的绝对路径。

    返回 (Path, None) 成功，或 (None, 错误文案) 拒绝。相对路径按 PROJECT_ROOT
    拼（8765 的 CWD 是 webapp/，裸 resolve 会多拼一层 webapp）；绝对路径也
    必须落在项目内，否则可越界建目录/写文件。项目根本身不接受——任务必须
    落在 output/ 之类的子目录里，否则会污染整个仓库。
    """
    s = str(raw or "").strip()
    if not s:
        return None, "需要 output_dir"
    try:
        p = Path(s)
        p = (p if p.is_absolute() else Path(PROJECT_ROOT) / p).resolve()
    except Exception:
        return None, "产出目录路径无效"
    if not _is_within(p, PROJECT_ROOT):
        return None, "产出目录必须在项目目录内（%s）" % PROJECT_ROOT
    if p == Path(PROJECT_ROOT).resolve():
        return None, "产出目录不能是项目根目录"
    if must_exist and not p.is_dir():
        return None, "产出目录不存在"
    return p, None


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
    # 画幅口径：16:9（默认）/ 9:16（竖屏投稿）/ 1:1。⑦分镜→⑧关键帧→⑨视频→⑫字幕
    # 全链读这一个键；不放进白名单会在 _sanitize_cfg 里被丢掉，表现就是"选了竖屏没用"。
    "aspect_ratio",
    "skip_video_generation", "skip_drift_qc", "force_restage", "video_grade",
    "episode_grade", "video_first_frame", "video_tail_frame", "video_submit_mode",
    "video_ref_mode", "video_ref_keyframe", "video_ref_max", "video_ref_hint",
    "video_only_changed",
    # 画风锁：画风设定变了是否强制重出关键帧（默认关，只告警不烧钱）
    "style_lock_enforce",
    "video_max_inflight", "character_full_turn_views",
    "ten_view_refs", "ten_view_mode", "ten_view_direct_priority", "https_proxy",
    # ⑧关键帧的角色参考图来源：classic（默认，face-front/front-full）| tenview（十视图派生的单人参考图）
    "keyframe_ref_source",
    # 漂移检测（⑩）预算：按规模动态算的基础上允许手动覆盖
    "drift_qc_timeout", "drift_qc_concurrency", "drift_qc_per_check_timeout",
    "drift_qc_idle_timeout",
    "drift_qc_api_base", "drift_qc_model",
    # ⑫ 成片 TTS：配置中心 defaults.tts_profile 为准；任务级显式覆盖要在续跑时保住。
    # 注意 tts_key 是密钥，绝不在此持久化（沿用上方「密钥由 load_config 重新提供」的约定）。
    "tts_engine", "tts_voice", "skip_finalize_audio",
    # ⑫ 成片音轨来源：auto（默认，⑪合集带 ⑨ 模型原声就沿用）/ model / tts / none
    "final_audio_source",
    # ⑫ 口型：auto（默认，只有原声缺失被迫 TTS 重配时才跑 MuseTalk）/ none / musetalk
    "final_lipsync",
    # 口播支路（lane=talk）：入站合并与持久化走同一份白名单，少一个键就会
    # 出现「表单选了音色/节奏，跑起来还是默认值」——和 aspect_ratio 当年同一类坑。
    "talk_engine", "talk_voice", "talk_rate", "talk_cps", "talk_gap",
    "talk_style", "talk_min_shot", "talk_max_shot", "talk_baseline",
    # T4 渲染通道：pil（默认，Pillow 静帧，一镜一张）/ html（Chrome 逐帧，板会动）。
    # talk_shot 只对 html 生效：jpg 约 99–197ms/帧，png 约 3 倍慢但边缘更净。
    "talk_render", "talk_shot",
    # T5 镜头内动效（只对 pil 生效）：kenburns（默认，3% 缓慢推/拉交替）/ still（纯静帧）
    "talk_motion",
    # T5 镜头配方（P32）：talk_recipe 是一个 id，服务端展开成下面两个显式键落进
    # job.config——不能只存 id，否则前端改了 config/shot_recipes.json，旧任务
    # 详情页显示的"用了哪套镜头"会跟着变，等于篡改历史。
    "talk_recipe", "talk_zoom", "talk_dir",
    # 分镜提案（P31）：前端确认过的提案整份塞进来（JSON 字符串），T1 落成
    # output_dir/proposal.json 并和真正的稿核对句数。放白名单里，外部调用
    # 也能带提案；不要它就不写，一切照旧。
    "talk_proposal",
    # P86：背景层（插画）四个键。P84 就把功能做进 T4 了，却一直没能从表单/API 传进来：
    # 键不在白名单 → `_sanitize_cfg` 直接丢掉 → 真跑永远 art_n=0（P86 真机提交时撞到，
    # 表现是"我把插画目录填了，跑完一镜都没有"，日志里一句报错都没有）。
    # talk_art=0 关掉；talk_art_dir 指插画目录（缺图自动回落纯色底）；
    # talk_art_scrim 显式钉住压暗值（给了它就不再自适应）；talk_art_auto=0 关自适应。
    "talk_art", "talk_art_dir", "talk_art_scrim", "talk_art_auto",
    # P87：压到最暗仍不够 → 该镜退回纯色底（默认 1；0 = 画面优先，糊也认）
    "talk_art_fallback",
    # P110：一条片最多配几张插画（0 = 不限，默认 6）。这是"张数上限"而不是"花费开关"：
    # 插画现在由代码渲染，不调模型；但用户拿去给外部模型出图时，张数就是花钱的笔数。
    # 键必须进白名单 —— 不进就是"填了不生效、还不报错"（P86/P87 各撞过一回）。
    "talk_art_max",
    # P88：程序化氛围层（纯色底时的光斑/颗粒/扫描线）。四个键必须进白名单——
    # P87 刚捞过一类"两条路都进不来"的键（读了但既不在白名单也不在 config.json），
    # 表现是"表单填了没生效"，比报错难查得多。
    "talk_scene", "talk_scene_strength", "talk_scene_seed", "talk_scene_quant",
    # P89：支路 codev（代码视频）。剪辑表本身就是入参，所以它要一个能装几 KB 文本
    # 的白名单键；其余四个是渲染口径（风格/帧率/截图格式/静帧复用）。
    "codev_edit", "codev_style", "codev_fps", "codev_shot", "codev_reuse", "codev_max_copy",
    # P90：配乐与接触表两个门 + 配乐种子。种子要能钉住：同种子同波形，
    # 才敢说"这次成片和上次只差在画面"。
    "codev_music", "codev_music_seed", "codev_contact",
    # P91：试片秒数（0=整段）与卡点强度（0–1）。两个都是"先花小钱看一眼"的旋钮：
    # preview 决定渲多少，intensity 决定这条片子有多少存在感。
    "codev_preview", "codev_music_intensity",
    # P120：铺底的合成方式（pad / piano / pulse）。它不是音色滤镜，是"占不占人声
    # 频段"的选择；认不出的值在 C5 回退 pad。
    "codev_music_bed",
    # P100：采样表留档上限（2–20）。重开几十轮才看得出 6 份够不够，
    # 写死成常量就得改代码重启。
    "codev_sample_keep",
    # P112：历史判不了的点那张附表最多画几行（2–20，默认 6）。
    # 和 sample_keep 同一类：这是"一屏能看几行"的观感参数，不该写死在代码里。
    "codev_sheet_rows",
    # P114：成片目标响度（LUFS，负值）。C5 的底乐按 RMS 归一，落到真 LUFS 上会低约 1 LU；
    # 合成时按这个数拉一道 loudnorm，"量"与"改"共用同一个目标。传 0 = 不做。
    "codev_loud_target",
    # P116：进度条条高的口径。h = 按画面高（默认，竖屏那条 10px 就是它）；
    # side = 按短边（超宽画幅上更稳，系数单列）。只影响画面，不影响判据。
    "codev_hud_h_mode",
    # P104：整段抽点上限。镜头一多，"每秒一个点"就不再便宜了——
    # 20 镜按秒抽是 140 个点，每点都要开图算指纹。默认 40，压到每镜 2 点为下限。
    "codev_probe_max",
    # P105：上限守不住时，压到每镜还剩几个点就停。默认 2（这一镜中间至少还有一个点），
    # 给 1 表示"宁可稀疏也要把上限压住"——抽样已经稀到看不出中间变化，所以必须显式开。
    "codev_probe_floor",
    # P92：接触表当门。gate=1 时管线渲完接触表就停下来等人点头，
    # gate_wait 是它最多愿意等多久（秒）。默认关——门是给人用的，不是给流水线添堵。
    "codev_gate", "codev_gate_wait",
    # P119：代码视频的旁白。voice=0 关掉（退回只有配乐）；音色与语速按片可覆盖，
    # 全局默认走 codev_voice.VOICE_DEFAULT / RATE_DEFAULT。不放进白名单就是
    # 「表单里能填、跑起来还是默认值」——和当年 talk_voice 同一类坑。
    "codev_voice", "codev_voice_name", "codev_voice_rate",
    # P120：语速自适应（按句占镜长挑档）与句前留白（毫秒）。
    "codev_voice_fit", "codev_voice_gap_ms",
    # P123：音效层（三个动作音叠进底乐）与它的总增益（0–2）；输出倍率（1=原档，2=4K）。
    # 三个都只影响"这一片长什么样"，不进任何判据——所以放白名单即可，不用另加校验。
    "codev_sfx", "codev_sfx_gain", "codev_scale",
    # P124：音效套子（auto / pad / data / soft）。auto 按镜型投票，钉死则改手感。
    "codev_sfx_kit",
    # P126：按镜 4K —— 哪几镜真渲 4K（""/auto/"2,5,7"/"2-4"）。空串=不开，
    # 那就是整片按 codev_scale 走。这个键不进白名单的话会静默失效（P86/P87 各撞过一次），
    # 而它的失效方式最阴：画面照出、只是清晰度偷偷退回整片放大。
    "codev_hi_shots",
    # P129：4K 档的降噪开关（light / off）。蓝本跟 codev_scale 同一类：
    # 只影响"这一片长什么样"，不进判据；但**不进白名单就静默失效**——
    # 表现是页面选 off、后端照旧加降噪，账里 denoise_mode 还写着 light。
    "codev_denoise",
    # P133：出片时那份"上一版对照片"留多久（off / 1h / manual）。不进白名单就是
    # 表单里选了 off、盘上还在留一份 1.8MB 的 mp4——"选了没生效"里最难发现的那类。
    "codev_prev_keep",
    # P135：逐镜 SSIM 的预算（秒）。0 / 留空＝不设上限。这一键要是漏了白名单，
    # 表单填的预算会被丢掉，后端永远按默认 90 秒掐——"填了没生效"那一类，
    # 而且它只在超预算时才显形，平时看不出来（P87 对账就是为这类键设的）。
    "codev_ssim_budget_sec",
    # P87 对账结果：下面 9 个键 `lanes/*.py` 里都在读，但既不在白名单、
    # 也不在 config.json —— 也就是**两条路都进不来**，等于写死的常量。
    # 影响不是"少个开关"：`talk_static_reuse=0` 这种对照实验只能手敲命令行，
    # `talk_bar_h`（P85 定的 4/5/7/8px）永远调不了，"竖屏 4px 偏细"这类问题
    # 在界面上根本没法试。
    "talk_hud_bar", "talk_bar_h", "talk_max_copy", "talk_probe_ttl",
    "talk_static_reuse", "talk_static_diff", "talk_shot_quality", "talk_shot_cdp",
    "cut_workers",
    # html 通道的 Chrome 实例池上限（0 = 不限）：多个 talk 任务并行时钉住并发浏览器数
    "chrome_pool",
    # T5 片段并发编码名额（0 = 不限，默认 3）：13 镜彼此独立，顺序编只用到一个 x264；
    # 进程内共享同一个池，两条口播并行时不会各自开满把机器塞死。
    "clip_workers",
    # 拆片触表抽帧的总池（默认 4）：每条 reverse 任务是独立子进程，进程内信号量管不到，
    # 所以由 lanes/reverse.py 按这个池 ÷ 支路上限算出 `--sheet-workers` 发下去。
    "sheet_pool",
    # 拆片支路（lane=reverse）：入参是参考片路径 + 两个检测旋钮；同一个坑——
    # 不进白名单就会"表单填了没生效"。路径本身也允许走这里，省得只认 input.txt。
    "reverse_src", "reverse_ass", "reverse_scene", "reverse_sheet",
    "reverse_sheet_on", "reverse_compare",
    # 拆片「忽略已有产物重算」：续跑默认沿用合格的 probe.json / pace_baseline.json，
    # 但用户改了切镜灵敏度再跑、或想复核同一片时，这条得能强制重算（P18）
    "reverse_force",
    # 轻剪辑支路（lane=cut，P34）：源片 + 剪辑单（一行一条 0-3.2）+ 重编码质量。
    # 这条是唯一会写盘的 lane，产物只落自己的 output_dir；源目录靠指纹前后比对兜住。
    "cut_src", "cut_edits", "cut_crf",
    # 口播「忽略已有产物重算」：T1–T5 每步都是"产物比上游新就沿用"，
    # 同一目录只改语速/音色再交一次会整条 skip（2 秒完成、数不变）。P19（P18 的同一套改法）
    "talk_force",
    # P59 稿声对齐（T3.5）：开关、模型、气口门槛，以及"字幕断行用不用它"。
    # 不进白名单的表现会很隐蔽——align.json 根本不生成，字幕悄悄回落按字数断行。
    "talk_align", "talk_align_model", "talk_align_gap", "talk_sub_align",
    # 只重跑某一步（P24）：预测说"这 5 步会沿用"之后，人常常只想让其中一步失效
    # （比如图板缺一张）。整条 force 会把稿子/语音一起重做，太贵；这一档只关那一步的判据。
    "talk_force_step", "reverse_force_step",
    # ⑨ 续跑语义：已有非空 mp4 的段默认跳过重烧（点名重出/关掉此键才会重跑）
    "video_skip_existing",
    # ⑨ 视频两段预算（秒）：提交阶段（排队/队满退避/换通道，默认 360）与已提交后的
    # 收片等待（默认 900）。上游队列积压时段的真实耗时差异极大，运行中要能按平台
    # 高峰调，不放进白名单就只能在代码里改常量。
    "video_max_wait", "video_poll_wait",
    # ⑩ QC 闭环：自动重出轮数 / 未通过时的门禁策略 / 误报容忍帧数
    "qc_regen_rounds", "qc_fail_action", "qc_block_max_fails",
    # LLM 调用超时/重试/总预算；逐集并发路数（⑤剧本 / ⑦分镜切镜，1=串行）
    "llm_timeout", "llm_tries", "llm_total_budget", "llm_concurrency",
    # P70 LLM 侧同因熔断：开关 / 同因次数阈值 / 窗口秒数（超窗口自动放一次探针）
    "llm_circuit", "llm_circuit_n", "llm_circuit_window",
    # P73 ⑨ 派发前闸门：子进程流水账显示上游已开闸时，后面的段不再起子进程去撞
    # （跳过不等于失败，收尾会汇总一条 warn；窗口内才算「还在开闸」）
    "video_circuit_skip", "video_circuit_skip_window",
    # P74 ⑨ 跨 run 开闸记忆：上一次 run 刚撞开的指纹，多久之内仍算"上游还坏着"
    # （单位小时，0=关掉记忆，只看本 run 的流水账）
    "video_circuit_memory_hours", "video_circuit_probe",
    # 并发（多线程）旋钮：⑧关键帧出图 / ③十视图 composite 分格；配置页可设
    "keyframe_concurrency", "tenview_concurrency",
    # ②角色档案分批合并：每 K 个角色一次 LLM 调用（减少请求数；1=旧逐角色串行，cap 8）
    "cast_persona_batch",
    # ⑦切镜按镜头配方卡构图（默认开；0=不引用配方，行为等价旧版）
    "recipe_assign",
    # P3-4.1：跨 run 资产复用来源（相对/绝对 output/ 下目录）；只影响 build_context 的复制
    "reuse_from",
    # ⑫ 投稿包：目标平台口径（douyin/hongguo/bilibili）与「要不要上采样到平台尺寸」。
    # upscale 默认关：720p 竖屏可直接投，上采样只让容器达标、画质不变好且要重编码。
    "submission_platform", "submission_upscale",
]


# 配置中心的「运行旋钮」：重启/阶段续跑时必须以当前全局值为准。
# 旧任务保存的 config 是创建那一刻的快照，若让它覆盖全局值，用户在配置页
# 把 QC 并发从 6 改成 2 后点「重启」仍会按 6 跑（实测）。只覆盖这几个旋钮，
# 集数/单集时长/画风等任务语义仍按原有继承规则保持同 run 一致。
_GLOBAL_TUNING_CFG_KEYS = frozenset({
    "drift_qc_timeout", "drift_qc_concurrency",
    "drift_qc_per_check_timeout", "drift_qc_idle_timeout",
})


def _apply_global_tuning(cfg, glob_cfg):
    """把配置中心当前的运行旋钮写回 cfg（任务快照不能压过它）。"""
    for k in _GLOBAL_TUNING_CFG_KEYS:
        if k in glob_cfg and glob_cfg[k] not in (None, ""):
            cfg[k] = glob_cfg[k]


# 口播支路的枚举型旋钮：取值必须能落到脚本/登记表的真实选项上。
# 白名单只过滤"键"，不过滤"值"——曾经有个外部调用把 talk_engine 写成 "edge"
# （真名是 edge-tts），白名单照收，一路传到 voice_track.py 的 argparse 才炸，
# T2 失败后 T3/T4/T5 连环缺文件，报错点离病因隔了四步。这里统一收口：
# 先规范化别名，规范化后仍不合法就丢掉该键（由 lane 默认值兜底）。
_LANE_ENUM_CFG = {
    "talk_engine": (
        ("edge-tts", "stub", "none"),
        {"edge": "edge-tts", "edgetts": "edge-tts", "edge_tts": "edge-tts", "edgetts-": "edge-tts"},
    ),
    "talk_render": (
        ("auto", "pil", "html"),
        {"pillow": "pil", "chrome": "html", "playwright": "html", "pw": "html",
         "": "auto", "default": "auto"},
    ),
    "talk_shot": (
        ("jpg", "png"),
        {"jpeg": "jpg"},
    ),
    # P89：codev 的配色与截图格式。同义词要在这里就吃掉——不然选了个不认识的
    # 风格名会被 codev_plan 静默退回默认，界面上就成了"选了没生效"。
    "codev_style": (
        ("signal", "archive", "cold"),
        {"default": "signal", "": "signal", "green": "signal", "warm": "archive",
         "amber": "archive", "blue": "cold", "ice": "cold"},
    ),
    "codev_shot": (
        ("jpg", "png"),
        {"jpeg": "jpg"},
    ),
    # P116：条高口径。P117：多一档 auto（按画幅自己选）。
    # 写错的名一律归到 auto（默认），别让它悄悄传进场景变成未定义。
    "codev_hud_h_mode": (
        ("auto", "h", "side"),
        {"": "auto", "自动": "auto", "auto": "auto", "建议": "auto",
         "height": "h", "h": "h", "短边": "side", "side": "side"},
    ),
    # P133：出片时那份"上一版对照片"留多久。off = 出片即删（不占体积）；
    # 1h = 同一天改两版还能对着看；manual = 留 30 天当参照。
    # 认不出的名字归到默认 1h——这是"留删"的口径，填错就当没填，不该让提交失败。
    "codev_prev_keep": (
        ("off", "1h", "manual"),
        {"": "1h", "0": "off", "no": "off", "never": "off", "关": "off", "不留": "off",
         "1": "1h", "hour": "1h", "一小时": "1h", "1小时": "1h",
         "keep": "manual", "manual": "manual", "手动": "manual", "留": "manual"},
    ),
    "talk_motion": (
        ("kenburns", "still"),
        {"motion": "kenburns", "kb": "kenburns", "zoom": "kenburns", "pan": "kenburns",
         "off": "still", "none": "still", "static": "still", "": "still"},
    ),
    # 配方展开出来的方向策略（P32）：给外部调用也留同义词，别让 "allin" 一路传到
    # talk.py 才被 `_dir_mode_of` 悄悄退回 semantic（选了没生效＝页面撒谎）。
    "talk_dir": (
        ("semantic", "all-in", "alternate"),
        {"": "semantic", "auto": "semantic", "by-board": "semantic", "board": "semantic",
         "allin": "all-in", "all_in": "all-in", "in": "all-in", "always-in": "all-in",
         "alt": "alternate", "odd-even": "alternate", "oddeven": "alternate"},
    ),
}

# 数值型旋钮：白名单只过滤键，值要靠这里收口。talk_zoom 是推拉倍率，
# 1.0=不动、>1.08 画面糊；越界一律夹回区间（夹后的值写进 job.config，
# 详情页看到的就是实际生效值，不是表单里那个数）。
_LANE_NUM_CFG = {
    "talk_zoom": (1.0, 1.08),
    # P86：压暗强度。0 = 不压（图上直接压字，几乎必糊），1 = 压成纯色底；
    # 越界夹回 [0, 1]，免得外部调用传 55 之类把画面压成一块黑还查不出原因。
    "talk_art_scrim": (0.0, 1.0),
    # P87：这批新登记的键各自都要有区间，否则外部传 9999 会一路传进脚本
    # P110：插画张数上限，0 = 不限，最多 40 张（一片 40 张已经远超口播的镜数）
    "talk_art_max": (0.0, 40.0),
    "talk_bar_h": (0.0, 60.0),        # 0 = 按帧高自动（0.0035×H，最少 4px）
    "talk_max_copy": (-1.0, 600.0),   # -1 = 不限；0 = 自动；其余封顶 600 帧
    "talk_probe_ttl": (0.0, 86400.0),  # 探针缓存有效期（秒）
    "talk_static_diff": (0.0, 24.0),   # 判"跟上一帧一样"的灰度差阈值（0–255）
    "talk_shot_quality": (40.0, 100.0),
    # P88：氛围层。强度 0 = 与老片逐像素一致的死平底色；种子要能被固定下来
    # （同种子同画面是 P52 静帧复用的前提）；跳格 0.05–10s，太小就每帧真渲。
    "talk_scene_strength": (0.0, 1.0),
    "talk_scene_seed": (0.0, 99999.0),
    "talk_scene_quant": (0.05, 10.0),
    # P89：codev 帧率只认这五档（24/25/30/50/60 之外的会被 codev_plan 打回 30，
    # 这里先夹一次是为了让"传了 120"在进配置时就被截住，而不是等到 C1 才改口径）
    "codev_fps": (12.0, 60.0),
    "codev_max_copy": (0.0, 300.0),
    # P90：配乐种子（同种子同波形）
    "codev_music_seed": (0.0, 99999.0),
    # P91：试片 0–6 秒（0 = 整段）；卡点强度 0–1（0 只有提示音，1 重拍）
    "codev_preview": (0.0, 6.0),
    "codev_music_intensity": (0.0, 1.0),
    # P92：确认门最多等多久。5 秒是下限（比这更短的门等于没等），1800 是上限
    # （半小时还没人看，说明人不在，继续占着工作槽才是浪费）
    "codev_gate_wait": (5.0, 1800.0),
    # P100：采样表留档上限。少于 2 份就没法"和上一轮比"，多于 20 份纯占盘
    "codev_sample_keep": (2.0, 20.0),
    # P104：整段抽点上限。8 是"一条三镜片子本来就要十来个点"的下限，
    # 400 以上再抽就等于每个点都查、抽样省钱的意义没了
    "codev_probe_max": (8.0, 400.0),
    "codev_probe_floor": (0.0, 2.0),
    # P112：附表行数。1 行等于没表，20 行以上图会高到要滚三屏，看不出"左旧右新"
    "codev_sheet_rows": (2.0, 20.0),
    # P114：目标响度。−30…−6 是有意义的区间（−6 以上就不是"底乐"是"噪音"）；
    # 0 与正数按"关掉"处理，见 codev._c6_final 里的夹取。
    "codev_loud_target": (-30.0, 0.0),
    "cut_workers": (0.0, 32.0),
}


def _normalize_lane_enum(key, value):
    """返回规范化后的值；无法识别时返回 None（调用方丢键走默认）。"""
    num = _LANE_NUM_CFG.get(key)
    if num:
        try:
            v = float(value)
        except (TypeError, ValueError):
            return None
        lo, hi = num
        return max(lo, min(hi, v))
    spec = _LANE_ENUM_CFG.get(key)
    if not spec:
        return value
    allowed, alias = spec
    if value is None:
        return None
    v = str(value).strip().lower()
    v = alias.get(v, v)
    return v if v in allowed else None


def _sanitize_cfg(cfg):
    if not isinstance(cfg, dict):
        return {}
    out = {k: cfg[k] for k in _PIPELINE_CFG_KEYS if k in cfg}
    for k in list(out):
        if k in _LANE_ENUM_CFG or k in _LANE_NUM_CFG:
            v = _normalize_lane_enum(k, out[k])
            if v is None:
                out.pop(k)
            else:
                out[k] = v
    return out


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


# _save_job 在 jobs_lock 内被调用：这里只入队快照，磁盘写挪到后台线程，
# 避免每一步都持全局锁做 os.replace。SQLite 仍同步写，是权威数据源。
_mirror_writer = MirrorWriter(_mirror_job_json)
_mirror_writer.start()
atexit.register(_mirror_writer.stop)

# ── P76：镜像对账从"启动路径"挪到"端口起来之后" ───────────────────────
# 为什么要挪：对账要读几百个 <jid>.json 镜像，本身只是个**修复**动作，不是服务的
# 前置条件；可它原本排在 bind 之前，于是磁盘一抖（实时防护首触、索引器抢 IO），
# 外面看到的就是"进程活着、端口不应答、日志一片空白"，只能干等。
# 现在：SQLite 正常 → 先 bind 先服务，对账交给后台线程；SQLite 不可用 → 仍然同步
# 从镜像恢复（那时候镜像就是唯一数据源，等它是对的）。
# 想退回旧时序：环境变量 SHUOHAO_MIRRORS_SYNC=1。
_MIRROR_SYNC_LOCK = threading.Lock()
_MIRROR_SYNC_DEFERRED = {"want": False}
_MIRROR_SYNC_DONE = threading.Event()
_MIRROR_SYNC_RESULT = {}


def _maybe_attach_usage(job):
    """任务进入终态时，从 <run>/.usage.jsonl 汇总 token/调用次数挂到 job['usage']。

    P0-3：账本由 provider_gen 子进程与 webapp 内的 LLM 调用边跑边追加；这里在
    收尾（含 error/cancelled）时汇总一次，让「每个 run 花了多少」随任务入 SQLite。
    全程零副作用：读失败/无账本 → usage 保持空，绝不影响保存。
    """
    if str(job.get("status") or "") not in ("done", "error", "cancelled"):
        return
    od = job.get("output_dir") or ""
    if not od:
        return
    try:
        import os as _os
        s = _usage_summary(_os.path.join(str(od), ".usage.jsonl"))
        if isinstance(s, dict) and (s.get("calls") or s.get("total_tokens")):
            job["usage"] = s
            try:
                from run_manifest import update_usage
                update_usage(od, usage=s)
            except Exception:
                pass
    except Exception:
        pass


def _save_job(jid, job):
    """双保险写库：SQLite 优先；任一成功即不丢。

    SQLite 写失败时回退 JSON 镜像（启动对账会补回 SQLite）；两者都失败才真丢，
    此时会告警。不再静默吞掉写库异常。
    """
    jid = str(jid or job.get("id") or "").strip()
    if not jid:
        # 空 id 会在库里写出一行「永远不可能被 API 引用到」的记录（id 是主键），
        # 每次启动清理都要再删一遍。直接拒绝并打印调用栈，免得脏行反复出现。
        try:
            import traceback as _tb
            print("   ⚠ _save_job 拒绝空 id 写入，调用栈：%s"
                  % "".join(_tb.format_stack()[-5:-1]))
        except Exception:
            pass
        return False
    job["id"] = jid
    # P130：`errors` 是列表（全部原因），`error` 是列表行上那一句。以前只写列表，
    # 于是支路挂掉时列表行永远显示「失败（原因未回传）」——原因一直在详情里，
    # 只是没有别名送到列表。这里在落库前把终态的最后一句镜像过去，一处改完覆盖全部写点。
    try:
        _errs = job.get("errors")
        if str(job.get("status") or "") == "error" and isinstance(_errs, list) and _errs:
            job["error"] = str(_errs[-1])[:400]
    except Exception:
        pass
    _maybe_attach_usage(job)
    db_ok = False
    try:
        db_ok = JOBDB.upsert_job(_persist_safe(job))
    except Exception as e:
        print("   ⚠ 任务 %s SQLite 写失败：%s（已回退 JSON 镜像）" % (jid, str(e)[:160]))
    except SystemExit as e:
        # safe-delete 守卫的 SystemExit：写库链路里任何一步都不能把调用方线程带走。
        print("   ⚠ 任务 %s SQLite 写被守卫中断：%s" % (jid, str(e)[:160]))
    try:
        # 只入队，不触盘：同 jid 的连续快照由 MirrorWriter 合并为最新一条。
        json_ok = _mirror_writer.submit(jid, job)
    except SystemExit as e:
        print("   ⚠ 任务 %s JSON 镜像入队被守卫中断：%s" % (jid, str(e)[:160]))
        json_ok = False
    if not db_ok and json_ok:
        print("   ⓘ 任务 %s 已排入 JSON 镜像（SQLite 不可用时可恢复）" % jid)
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

    P76：返回一份计数（补备份 / 镜像更新回库 / 库回写镜像 / 仅镜像有而补回），
    后台线程把它写进 logs/mirror-sync.json —— 对账现在不在启动路径上，得留个可以
    事后核对的账，否则"挪走了"就等于"看不见了"。
    """
    import glob
    stats = {"mirrors": 0, "backup": 0, "json_newer": 0, "db_newer": 0,
             "restored": 0, "error": ""}
    json_jobs = {}
    for fp in glob.glob(str(JOBS_DIR / "*.json")):
        try:
            d = json.loads(Path(fp).read_text(encoding="utf-8"))
        except Exception:
            continue
        if d.get("archived"):
            continue
        json_jobs[d.get("id") or Path(fp).stem] = d
    stats["mirrors"] = len(json_jobs)
    _slap_hook("lj.mirrors.read")
    for jid, job in list(jobs.items()):   # jobs 此时 = SQLite active
        jj = json_jobs.pop(jid, None)
        lu_db = float(job.get("last_update", 0) or 0)
        if jj is None:
            # P43：缺镜像也是"补备份"，交给 job_mirror 的后台线程写，别在启动路径上同步落盘
            _mirror_writer.submit(jid, job)
            stats["backup"] += 1
        else:
            lu_json = float(jj.get("last_update", 0) or 0)
            if lu_json > lu_db:
                try:                              # JSON 更新（SQLite 曾静默丢写）→ 补回
                    JOBDB.upsert_job(_persist_safe(jj))
                    with jobs_lock:               # P76：后台跑，写内存要在锁里
                        jobs[jid] = JOBDB.get_active_job(jid) or job
                    stats["json_newer"] += 1
                except Exception:
                    pass
            elif lu_db - lu_json > 1e-6:
                # 只有"库比镜像新"才需要改盘；时间戳相同说明这份镜像是同源写出的，
                # 以前无条件重写导致每次启动都要写 300+ 个文件（冷启动 37s 的主因）。
                _mirror_writer.submit(jid, job)
                stats["db_newer"] += 1
    for jid, jj in json_jobs.items():             # 仅 JSON 有、SQLite 无 → 补回
        try:
            JOBDB.upsert_job(_persist_safe(jj))
            stats["restored"] += 1
        except Exception:
            pass
    _slap_hook("lj.mirrors.fix")
    return stats


def _mirror_slow_sec():
    """对账"算慢"的门槛（秒）。默认 30，`SHUOHAO_MIRROR_SLOW_SEC` 可覆盖。"""
    try:
        v = float(os.environ.get("SHUOHAO_MIRROR_SLOW_SEC", "") or 0)
    except Exception:
        v = 0.0
    return v if v > 0 else 30.0


def _mirror_sync_background(delay=0.3):
    """P76：端口已应答之后再对账；结果落 logs/mirror-sync.json 并打印一行。

    `delay` 让 main() 先把 banner 和 startup.json 写完，也留出第一次 /api/ping 的
    时间窗 —— 目的就是让"能应答"早于"账修完"。
    """
    if delay and delay > 0:
        time.sleep(delay)
    t0 = time.time()
    st = {}
    try:
        with _MIRROR_SYNC_LOCK:
            st = _sync_job_mirrors() or {}
    except Exception as e:                      # noqa: BLE001
        st = {"error": str(e)[:200]}
    out = dict(st)
    _el_ms = round((time.time() - t0) * 1000.0, 1)
    out.update({"pid": os.getpid(),
                "total_ms": _el_ms,
                "slow": _el_ms > _mirror_slow_sec() * 1000.0,
                "at": time.strftime("%Y-%m-%d %H:%M:%S")})
    _MIRROR_SYNC_RESULT.clear()
    _MIRROR_SYNC_RESULT.update(out)
    try:
        _sp = Path(__file__).resolve().parent.parent / "logs" / "mirror-sync.json"
        _sp.parent.mkdir(parents=True, exist_ok=True)
        _sp.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        pass
    try:
        print("   ⓘ 后台镜像对账完成：%.0f ms（读 %d 个镜像，补备份 %d、库回写 %d、"
              "补回内存 %d、补回库 %d）%s"
              % (out.get("total_ms") or 0, out.get("mirrors") or 0,
                 out.get("backup") or 0, out.get("db_newer") or 0,
                 out.get("json_newer") or 0, out.get("restored") or 0,
                 ("　⚠ " + out["error"]) if out.get("error") else ""))
    except Exception:
        pass
    # 对账补回来的记录没走过启动时的树回填，补一次；没补回东西就不白跑。
    if out.get("json_newer") or out.get("restored"):
        try:
            _backfill_job_tree()
        except Exception:
            pass
    _MIRROR_SYNC_DONE.set()
    return out


def _start_mirror_sync_bg():
    """main() 在 bind 完成后调用；没被延后（同步模式/SQLite 不可用）就返回 None。"""
    if not _MIRROR_SYNC_DEFERRED.get("want"):
        return None
    _MIRROR_SYNC_DEFERRED["want"] = False
    t = threading.Thread(target=_mirror_sync_background, name="mirror-sync",
                         daemon=True)
    t.start()
    # P77：慢的自曝。看门狗和对账同一个开关走 —— 对账不跑就没有"慢"可报。
    try:
        threading.Thread(target=_mirror_sync_watchdog,
                         args=(_mirror_slow_sec(), 5.0),
                         name="mirror-sync-watchdog", daemon=True).start()
    except Exception:
        pass
    return t


# ── P168：让预热给页面让路 ─────────────────────────────────────────────
# P166 记过一笔：服务刚起的那半分钟里，列表就绪 32.6 s、明细 2.13 s、predict 35.5 s；
# 预热跑完才回到 2.8 / 1.22 / 1.45。原因不是预热本身慢，是它和页面请求在同一块机械盘上
# 抢 IO，而且抢在最难看的时刻——人刚打开界面。
# 这里不砍预热（它省的是"第一次点支路"的冷成本），只给它加一道门：
# 页面上安静满 3 秒才动手；一直有人用就一直等，最多等 90 秒后照跑（不能饿死）。
# 静默阈值取 3 秒，是因为列表自己 15 秒轮询一次，两次之间的空档足够插进来。
_LAST_PAGE_HIT = [0.0]

# P193：这几条是页面"只看不用"的探测，不该算"有人在用页面"。
# 起因是一次真机闭环：P193 加了「未到终态每 1.5 秒问一次预热状态」的轮询，
# 而本门判的就是"页面安静满 3 秒"，于是这条 1.5 秒一次的探测**自己把门顶住了** ——
# 预热一路等到 90 秒上限才照跑，页面那头看起来就是"一直没预热"。
# 只读探测不代表有人在操作，豁免掉；真正会打断人的那些（列表、明细、提交）照记。
#
# P194：把"一条白名单"收成"两条通道"。之前 `_note_page_hit` 里写死一个元组的比对，
# 下次加自动轮询就得改这个函数本体 —— 现在只登记路径，函数不用动：
#   · 自动探测（_AUTO_PROBE / _AUTO_PROBE_PREFIX）：页面自己定时发、无人操作 → 不记
#   · 人操作（其余全部）：列表、明细、提交、删除、点按钮 → 记
# 判据只有一句：**没有这条请求，用户会觉得"我点了没反应"吗？** 不会 → 自动探测。
_AUTO_PROBE = ("/api/lanes/warmup",)        # 精确路径（P193 那条单格探测）
_AUTO_PROBE_PREFIX = ()                     # 前缀族：成族出现时登记，如 "/api/jobs/progress"
_QUIET_EXEMPT = _AUTO_PROBE                 # 旧名保留：P193 的测试与注释按这个名字读


def _is_auto_probe(path):
    """这条请求是不是"页面自己发的探测"（不算有人在用页面）。"""
    try:
        p = urlparse(str(path)).path.rstrip("/") or "/"
    except Exception:
        return False
    if p in _AUTO_PROBE:
        return True
    return any(p.startswith(x) for x in _AUTO_PROBE_PREFIX)


def _note_page_hit(path=None):
    """记一笔"刚有人在用页面"。在所有请求入口调一次，几乎零成本。

    P194：自动探测不记（走 `_is_auto_probe`），其余一律记。新增自动轮询只需在
    `_AUTO_PROBE` 里加一条路径，不必再改这个函数。
    """
    if path and _is_auto_probe(path):
        return
    _LAST_PAGE_HIT[0] = time.time()


def _warm_quiet(idle=3.0, cap=90.0, tag=""):
    """等到页面静下来再动手。返回 True 表示确实等到了安静，False 表示等满上限放行。"""
    if idle <= 0:
        return True
    t0 = time.time()
    while True:
        now = time.time()
        if now - _LAST_PAGE_HIT[0] >= idle:
            return True
        if now - t0 >= cap:
            try:
                print("   ⓘ 预热(%s)等满 %.0f 秒仍有人在用页面，照跑" % (tag or "?", cap))
            except Exception:
                pass
            return False
        time.sleep(1.0)


def warm_checkpoint(i, every=6, quiet=1.0, nap=0.15, cap=8.0, tag=""):
    """预热循环里的让路点：每 `every` 个看一次页面有没有动静。

    只是"让人先走"，不是取消预热：页面安静满 `quiet` 秒才继续；一直在用就一直等，
    每个检查点最多等 `cap` 秒（否则有人持续刷页面时预热永远跑不完，等于白配）。
    返回 True 表示这个检查点确实等过。
    """
    if every and (i % every):
        return False
    waited = 0.0
    while True:
        last = float(_LAST_PAGE_HIT[0])
        if not last or (time.time() - last) >= quiet:
            return waited > 0.0
        if waited >= cap:
            try:
                print("   ⓘ 预热(%s)检查点等满 %.0f 秒，先走一步" % (tag or "?", cap))
            except Exception:
                pass
            return True
        time.sleep(nap)
        waited += nap


# ── P77：列表视图索引（L2）的后台预热与自曝 ──────────────────────────────
_LIST_VIEW_WARM = {"done": False, "result": {}}


def _warm_list_views_background(delay=20.0):
    """端口起来之后补写各 run 的 `list_view.json`。

    为什么不在 run 收尾时写：收尾点在好几条支路上（主 worker / 单集重跑 / 续跑），
    逐个挂钩子容易漏；而这些索引本来就是"上次算出来的答案"，晚一秒写没人受影响。
    这里一次性补，跑完把账落 `logs/list-view.json`。

    `delay` 让第一次 /api/ping 和第一屏列表先跑完 —— 它不该跟启动抢磁盘。
    P168：delay 从 1.2 提到 20 秒，再加一道"页面安静才动手"的门。1.2 秒的时候人
    正在等首屏，这块预热正好在最难看的时刻抢盘。
    """
    if delay and delay > 0:
        time.sleep(delay)
    _warm_quiet(3.0, 90.0, "list-view")
    t0 = time.time()
    try:
        import handlers_jobs as _hj
        with jobs_lock:
            snap = {jid: dict(j) for jid, j in jobs.items()}
        st = _hj._warm_list_views(snap) or {}
    except Exception as e:                      # noqa: BLE001
        st = {"error": str(e)[:200]}
    st["total_ms"] = round((time.time() - t0) * 1000.0, 1)
    st["pid"] = os.getpid()
    st["at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    _LIST_VIEW_WARM["result"] = dict(st)
    _LIST_VIEW_WARM["done"] = True
    try:
        _sp = Path(__file__).resolve().parent.parent / "logs" / "list-view.json"
        _sp.parent.mkdir(parents=True, exist_ok=True)
        _sp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        pass
    try:
        print("   ⓘ 列表视图索引：补写 %d 份、跳过 %d 份（共 %.0f ms）%s"
              % (st.get("built") or 0, st.get("skipped") or 0,
                 st.get("total_ms") or 0,
                 ("　⚠ " + st["error"]) if st.get("error") else ""))
    except Exception:
        pass
    return st


def _start_list_view_warm():
    t = threading.Thread(target=_warm_list_views_background, name="list-view-warm",
                         daemon=True)
    t.start()
    return t


def _warm_lane_sums_background(delay=3.0):
    """P126：把三条重支路的列表摘要先读进缓存。

    切到口播支路第一次要等 0.7 秒（226 条 × 每个任务读几个小 JSON，实测单条 15.6ms），
    而这段时间服务是空着的。预热完，第一屏直接吃热缓存；摘要本身的"缓存能活多久"
    由 handlers_lanes._sum_ttl_of 决定（跑完的十分钟、跑着的两秒）。
    失败只是"列表回到冷一次"，不该影响服务，所以整段吞异常只留一行日志。
    """
    time.sleep(max(0.0, float(delay)))
    # P168：与人抢盘的那半分钟，宁可让第一屏吃冷缓存，也不要把 IO 抢在页面请求前面。
    _warm_quiet(3.0, 90.0, "sum-warm")
    try:
        from handlers_lanes import warm_summaries
        res = warm_summaries()
        try:
            _lp = Path(__file__).resolve().parent.parent / "logs" / "sum-warm.json"
            _lp.parent.mkdir(parents=True, exist_ok=True)
            _lp.write_text(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M:%S"),
                                       "delay_sec": delay, **res},
                                      ensure_ascii=False, indent=1), encoding="utf-8")
        except Exception:
            pass
        print("   ✓ 列表摘要已预热：%s 条 / %.1f 秒" % (res.get("n"), (res.get("ms") or 0) / 1000.0))
    except Exception as _e:
        print("   ⚠ 列表摘要预热失败：%s" % str(_e)[:120])


def _start_lane_sum_warm(delay=20.0):
    t = threading.Thread(target=_warm_lane_sums_background, args=(delay,),
                         name="lane-sum-warm", daemon=True)
    t.start()
    return t


def _lane_time_busy(base):
    """有没有任务在跑 / 排队。

    P132 定时量用它做闸门：有人正在等片子时去量列表，量到的不是"列表多快"，
    是"列表在跟渲染器抢盘"。查不到状态就返回 None（当成"不知道"，不当"空闲"）。
    """
    try:
        import urllib.request
        with urllib.request.urlopen(base + "/api/jobs", timeout=60) as r:
            js = json.loads(r.read().decode("utf-8")) or []
    except Exception:
        return None
    if not isinstance(js, list):
        return None
    return any(str((x or {}).get("status") or "") in ("running", "queued", "pending")
               for x in js if isinstance(x, dict))


def _lane_time_measure(src="boot"):
    """量一遍"六个支路的列表接口各要多久"，把这一期并进 `logs/list-time.json`。

    冷热怎么分：同一个支路连打两发，第一发是冷（缓存多半在上一轮已过期），
    第二发热。不额外 sleep——启动阶段的缓存本来就该是冷的，这才是人要面对的第一次。
    账落在 logs/list-time.json，保留最近 20 期，涨了就能看出是哪一支退化了。

    P132：`src` 记"这一期是怎么来的"——boot（启动量的）/ timer（定时量的）。
    两把尺子量出来的数不能当同一列读：启动那趟是冷启动刚过、缓存全空；
    定时那趟可能刚有人翻过列表，缓存还有余温。写清来源，读的人才不会拿两个口径比。
    """
    import urllib.request
    port = os.environ.get("SHUOHAO_WEBAPP_PORT") or "8765"  # P188：兜底与 start-webapp.bat 的默认端口对齐（原写 8799 是媒体网关的口）
    base = "http://127.0.0.1:%s" % port
    rows = []
    for ln in ("talk", "reverse", "codev", "cut", "drama", ""):
        q = ("?lane=" + ln) if ln else ""
        vals, nb, cnt = [], 0, -1
        for _ in range(2):
            t0 = time.perf_counter()
            with urllib.request.urlopen(base + "/api/lanes/jobs" + q, timeout=180) as r:
                b = r.read()
            vals.append(round((time.perf_counter() - t0) * 1000.0, 1))
            nb = len(b)
            # P130：顺手记这一支路当期有多少条任务。耗时数字离开"条数"就没有解释力——
            # 冷读 300 条要 4 秒和冷读 30 条要 4 秒，是两种病。解析失败就记 -1（未知）。
            try:
                cnt = len((json.loads(b.decode("utf-8")) or {}).get("items") or [])
            except Exception:
                cnt = -1
        rows.append({"lane": ln or "全部", "cold_ms": vals[0], "hot_ms": vals[1],
                     "bytes": nb, "jobs": cnt})
    rec = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "delay_sec": None,
           "src": str(src or ""), "rows": rows}
    _lp = Path(__file__).resolve().parent.parent / "logs" / "list-time.json"
    _lp.parent.mkdir(parents=True, exist_ok=True)
    old = None
    try:
        old = json.loads(_lp.read_text(encoding="utf-8"))
    except Exception:
        old = None
    try:
        from handlers_lanes import merge_time_hist
        rec["history"] = merge_time_hist(old, rows, rec["at"], keep=20, src=rec["src"])
    except Exception:
        rec["history"] = [{"at": rec["at"], "rows": rows, "src": rec["src"]}]
    _lp.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
    worst = max(rows, key=lambda r: r["cold_ms"])
    print("   ✓ 列表耗时账（%s）：冷最慢 %s %d ms · 全部 %d/%d ms"
          % (src or "?", worst["lane"], worst["cold_ms"], rows[-1]["cold_ms"], rows[-1]["hot_ms"]))
    return rec


def _lane_time_probe_background(delay=45.0, src="boot"):
    """P127：启动后自己量一遍，落一份带时间戳的账；P132 起改由 _lane_time_measure 干活。

    为什么要它：P126 把列表从 1521ms 压到 100ms 出头，是一次改动的结果；
    但这类数字一旦只存在报告里，下次变慢就没人知道——退化是慢慢发生的，
    等有人抱怨"列表又卡了"再回头查，往往已经隔了好几批。
    自己量还有一个好处：量的就是**这个进程**的真实冷热（预热有没有生效、
    缓存有没有被撑掉），不是事后手敲命令行量出来的另一套数。
    """
    time.sleep(max(0.0, float(delay)))
    # P168：量列表耗时本身就是"自己发请求、自己读盘"，跟人抢盘量出来的是排队不是速度。
    _warm_quiet(5.0, 120.0, "time-probe")
    try:
        _lane_time_measure(src)
    except Exception as _e:
        print("   ⚠ 列表耗时账没量成：%s" % str(_e)[:120])


def _lane_time_probe_timer(interval=4 * 3600.0):
    """P132：每 `interval` 秒量一次，只在没任务跑的时候量。

    为什么不能只靠"启动量一次"：机器一直开着就没有新数据，账永远停在"那天开机那趟"，
    而要看的恰恰是"这一周有没有慢慢变慢"。
    为什么只在空闲时量：见 `_lane_time_busy`；量完的期次带 `src=timer`，页面能分别读。
    """
    port = os.environ.get("SHUOHAO_WEBAPP_PORT") or "8765"  # P188：兜底与 start-webapp.bat 的默认端口对齐（原写 8799 是媒体网关的口）
    base = "http://127.0.0.1:%s" % port
    while True:
        time.sleep(max(60.0, float(interval)))
        try:
            busy = _lane_time_busy(base)
            if busy is None:
                print("   · 定时量跳过（查不到有没有任务在跑）")
                continue
            if busy:
                print("   · 定时量跳过（有任务在跑，别跟渲染器抢盘）")
                continue
            _lane_time_measure("timer")
        except Exception as _e:
            print("   ⚠ 定时量没成：%s" % str(_e)[:120])


def _start_lane_time_probe(delay=45.0, every=None):
    t = threading.Thread(target=_lane_time_probe_background, args=(delay, "boot"),
                         name="lane-time-probe", daemon=True)
    t.start()
    # P132：定了时就再挂一条常驻线程；every<=0 表示只要启动那一趟。
    try:
        ev = os.environ.get("SHUOHAO_TIME_PROBE_EVERY")
        sec = float(ev) if ev not in (None, "") else (4 * 3600.0 if every is None else float(every))
    except (TypeError, ValueError):
        sec = 4 * 3600.0
    if sec and sec > 0:
        threading.Thread(target=_lane_time_probe_timer, args=(sec,),
                         name="lane-time-timer", daemon=True).start()
    return t


def _mirror_sync_watchdog(limit_sec=30.0, tick=5.0):
    """P77：对账慢的时候自己说出来，别等人去翻 17 分钟的空白日志。

    做法是"边跑边写侧车"：超过 `limit_sec` 还没完成，就把 `running/slow/elapsed_ms`
    写进 `logs/mirror-sync.json`，每 `tick` 秒刷一次。完成时由
    `_mirror_sync_background` 正常覆盖成最终结果（带 `slow` 标记）。
    这样"慢"是可见的，而不是只能从"端口一直不响应"反推。
    """
    t0 = time.time()
    while not _MIRROR_SYNC_DONE.wait(tick):
        el = time.time() - t0
        if el < limit_sec:
            continue
        try:
            _sp = Path(__file__).resolve().parent.parent / "logs" / "mirror-sync.json"
            _sp.parent.mkdir(parents=True, exist_ok=True)
            _sp.write_text(json.dumps({
                "running": True, "slow": True,
                "elapsed_ms": round(el * 1000.0, 1),
                "limit_sec": limit_sec, "pid": os.getpid(),
                "at": time.strftime("%Y-%m-%d %H:%M:%S"),
            }, ensure_ascii=False, indent=1), encoding="utf-8")
        except Exception:
            pass
        return          # 写一次就够：这一轮已经被判慢了，再刷也只是一样的内容
    return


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


# 小说名缓存：outline 一旦生成就不再变，但 /api/jobs 每 2s 轮询一次，
# 每次读 outline.json 会让任务多 / 磁盘慢时白读盘。按 (mtime_ns, size) 失效。
_NOVEL_TITLE_CACHE = {}


def novel_title_from_output(rel, limit=40):
    """从 <run>/outline/outline.json 的 source 取小说名，给任务列表区分任务用。

    任务卡片以前只显示 job id + run 目录名（run-<时间戳>-<随机串>），
    多个任务挤在一起根本分不清哪条是哪本小说。大纲 JSON 里的 source 字段
    就是 LLM 从原文推断的书名（如「平安如意渡仙途」），直接复用，不再另存。

    纯函数式：只读磁盘、返回 str，不抛异常、不改 outline。
    outline 还没生成（任务刚起步）或 source 为空时返回空串，前端不显示。
    """
    if not rel:
        return ""
    try:
        base = (PROJECT_ROOT / rel).resolve()
        if not _is_within(base, PROJECT_ROOT):
            return ""
        p = base / "outline" / "outline.json"
        if not p.is_file():
            return ""
        st = p.stat()
        stamp = (st.st_mtime_ns, st.st_size)
        hit = _NOVEL_TITLE_CACHE.get(str(p))
        if hit and hit[0] == stamp:
            return hit[1]
        data = json.loads(p.read_text(encoding="utf-8"))
        title = str(data.get("source") or "").strip()
        if len(title) > limit:
            title = title[:limit]
        _NOVEL_TITLE_CACHE[str(p)] = (stamp, title)
        return title
    except Exception:
        return ""


def _job_output_flags(rel):
    """任务产出目录里「报告/分镜报告/合集页」是否真的存在。

    以前前端只要看到 output 就无条件生成 target=_blank 链接，文件没生成时
    点开新标签只回一句 JSON 404，用户会以为「报告按钮坏了/点了没反应」。
    这里把可用性一并下发给前端，让它把未生成的入口显示成禁用态。
    """
    out = {"output_name": "", "report_ready": False,
           "storyboard_report_ready": False, "staging_report_ready": False,
           "episodes_ready": False, "delivery_ready": False,
           "board_ready": False, "board_json_ready": False, "animatic_ready": False,
           "submission_ready": False,
           "qc_ready": False,
           "cast_ready": False, "art_ready": False}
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
        # ⑫ 交付页：给合作方看的「结果页」（分集播放+规格核验+下载），
        # 之前只在 run 目录里，界面上没有任何入口，用户只能去翻文件夹。
        out["delivery_ready"] = (base / "delivery.html").is_file()
        # ⑦ 分镜看板 board.html：逐镜时间码 + 首帧/运动双段提示词 + 一键复制。
        # 它一直被渲在 run 目录里，界面上却没有任何入口——只能靠翻文件夹或记事本打开，
        # 等于做了没人找得到。board_json_ready 用来区分「没跑过⑦」和「跑了但没渲看板」：
        # 后者给「生成看板」按钮按需补渲。
        out["board_ready"] = (base / "storyboard" / "board.html").is_file()
        out["board_json_ready"] = (base / "storyboard" / "board.json").is_file()
        # 分镜动态预览（Animatic）：animatic/index.html 是逐集播放页，mp4 与它同目录。
        # 与 board_ready 一样分两态：有 board.json 才能在界面上按需现生成。
        out["animatic_ready"] = (base / "animatic" / "index.html").is_file()
        # 投稿包：成片 + 封面 + 逐集标题/简介/标签 + 平台规格核对，一集一个文件方便整包上传。
        out["submission_ready"] = (base / "submission" / "index.html").is_file()
        out["qc_ready"] = (base / "qc-report.html").is_file()
        # P3-4.1：新建任务页的「复用已有资产」下拉据此过滤，不把空资产 run 当来源。
        # cast 以元数据 cast.json 为判据：只有目录没有 cast.json 时 ② 仍需重建，
        # 不应在 UI 上显示成“角色可复用”。
        out["cast_ready"] = (base / "characters" / "cast.json").is_file()
        out["art_ready"] = (base / "art" / "art.json").is_file()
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


def _inherit_run_params(cfg, data, parent_id, glob_cfg, fallback_cfg=None):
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
      4. 例外：配置中心的运行旋钮（QC 并发/预算）跟随当前全局值；旧任务的快照
         不能把刚改过的全局设置压回去（除非前端带 _cfg_override 明确指定）。

    只取 _PIPELINE_CFG_KEYS 白名单里的键：主任务 config 在内存里含 api_key，
    绝不能整份继承。
    """
    pcfg = (jobs.get(parent_id) or {}).get("config") if parent_id else {}
    if not pcfg:
        # 父任务不在内存（服务重启后该 run 的主任务记录缺失、或 parent_id 还没回填）
        # → 退回读产出目录里的 run.json 快照。它是主任务创建时落盘的真值，跨重启可读。
        # 没有这条兜底时，这种分步任务会静默继承 config.json 的全局默认值（5 集/120 秒）。
        pcfg = dict(fallback_cfg or {})
    if not pcfg:
        return
    override = bool(data.get("_cfg_override"))
    if not override:
        _apply_global_tuning(cfg, glob_cfg)
    for k in _PIPELINE_CFG_KEYS:
        if k == "stage_plan" or k in _GLOBAL_TUNING_CFG_KEYS:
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


def _delete_jobs_cascade(target_ids, clear_all=False, clear_lane=""):
    """删除任务 = 删除它和它的整棵子树（分步/续跑/孙任务），不再把子任务扶正为主任务。

    以前删主任务会调用 _reparent_children 把最早的子任务提升成 main，用户看到的是
    「主任务删了、下面子任务顶上来」，观感就像根本没删。现在主任务一旦删除，同目录
    的所有重跑记录一并删除 —— 它们共用同一份产出目录，本来也不该单独留在列表里。

    例外（沿用既有语义，不能破坏运行时安全）：运行中/worker 仍活着的任务只标记取消、
    保留记录，否则 pop 掉后 _is_cancelled() 失效，后台会把剩余步骤全跑完。
    clear_all（清空列表）继续跳过运行中任务，只清已结束的。

    P79：`clear_lane` 非空时，清空只动这个支路（缺省空 = 全部，行为与从前一致）。
    理由：任务队列是四个支路公用的，而主站只显示剧情短剧 —— 在主线点「清空」把
    口播那 200 多条记录一起删掉，等于跨工作台误删。

    必须在 jobs_lock 内调用。返回统计 dict。
    """
    if clear_all:
        # 清空本身已覆盖全部任务，不需要再扩展后代
        # P80：口径交给 lane_scope（入口名 jobs.delete）。缺省 all 与从前一致；
        # 传具体支路才收窄；"lanes" 表示"只清支路、留剧情短剧"。
        import lane_scope as _ls
        _lane = _ls.scope_for("jobs.delete", clear_lane)
        if _lane != _ls.SCOPE_ALL:
            targets = [jid for jid, j in jobs.items() if _ls.match(j, _lane)]
        else:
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
            _cancel_job_runtime(jid, job, source="删除任务（级联停止运行中的任务）")
            _save_job(jid, job)
            cancelled += 1
            continue
        jobs.pop(jid, None)       # 从 jobs.db 删除
        _delete_job_record(jid)   # 清历史 .json 备份
        # P93：确认门的门票跟着任务走。门票是 40 字节的小文件，但"删了任务票还在"
        # 会攒成一个只增不减的目录，而且下次同一个 id 复用时会被当"已经点过"。
        try:
            from job_runtime import _gate_ticket_path
            _t = _gate_ticket_path(jid)
            if _t is not None and _t.is_file():
                _safe_unlink(str(_t))
        except Exception:
            pass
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


# P43：启动打点的"插针"。main() 把 _slap 挂进来，_load_jobs 里的分段就能
# 记进同一份启动账；没挂（单测/被 import）时是空操作。
_STARTUP_LAP = {"fn": None}


def _slap_hook(key):
    fn = _STARTUP_LAP.get("fn")
    if fn:
        try:
            fn(key)
        except Exception:
            pass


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
        _slap_hook("lj.from_json")
    else:
        jobs.reload()          # 从 SQLite 全量加载 active 记录
        _slap_hook("lj.reload")
        # P76：对账默认延后到 bind 之后（见 _mirror_sync_background 的说明）。
        # 要退回"先对账再开端口"的老时序，把 SHUOHAO_MIRRORS_SYNC 设成 1。
        if os.environ.get("SHUOHAO_MIRRORS_SYNC") == "1":
            # P77：同步模式下也留一份账（以前这里的统计直接丢掉了，事后无从核对）。
            _st_sync = _sync_job_mirrors()    # 与 JSON 镜像对账：补回静默丢失的记录 / 修齐镜像
            try:
                _MIRROR_SYNC_RESULT.clear()
                _MIRROR_SYNC_RESULT.update(dict(_st_sync or {}, mode="sync"))
            except Exception:
                pass
            _MIRROR_SYNC_DONE.set()
        else:
            _MIRROR_SYNC_DEFERRED["want"] = True
        _slap_hook("lj.mirrors")
    # ── lane 回填（2026-12-20）────────────────────────────
    # lane 以前只活在内存 job dict 里，jobs.db 没有这一列：服务一重启，口播任务就被
    # 当成 drama（列表徽章错、_restart_run 还会走错管线）。落盘真源是 run 目录的 .lane，
    # 读它补回并立刻写库；读不到就保持空，由调用方按 drama 兜底。
    _lane_fixed = 0
    for _jid, _job in list(jobs.items()):
        if _job.get("lane"):
            continue
        _out = _job.get("output_dir") or (
            str(PROJECT_ROOT / _job["output_rel"]) if _job.get("output_rel") else "")
        _lane = ""
        if _out:
            try:
                _lane = (Path(_out) / ".lane").read_text(encoding="utf-8").strip()
            except Exception:
                _lane = ""
        if _lane:
            _job["lane"] = _lane
            try:
                _save_job(_jid, _job)
            except Exception:
                pass
            _lane_fixed += 1
    if _lane_fixed:
        print(f"   ⓘ 回填了 {_lane_fixed} 个任务的 lane（读 run 目录 .lane）")
    _slap_hook("lj.lane")
    reaped = 0
    for jid, job in list(jobs.items()):
        _st = job.get("status")
        # queued 也要收：排队是 _wait_for_slot() 在 worker 线程里每秒探名额，
        # 进程一换线程就没了 —— 不清会永远挂在「排队」并且挡住后面人的位次计算。
        if _st not in ("running", "queued"):
            continue
        job["status"] = "error"
        job["finished_at"] = job.get("finished_at") or time.strftime("%Y-%m-%d %H:%M:%S")
        errs = list(job.get("errors") or [])
        errs.append("任务在排队时服务重启，等待名额的线程已不存在，不会自动起跑；请重新发起"
                    if _st == "queued" else
                    "任务在上一次服务进程退出时被中断（非正常结束），进度已保留，可重新发起")
        job["errors"] = errs
        _save_job(jid, job)   # 双保险落库
        reaped += 1
    if reaped:
        print(f"   ⚠ 清理了 {reaped} 个上次进程遗留的「运行中/排队」任务（已标记为失败）")
    _slap_hook("lj.reap")
    # 归档记录不进 jobs 内存，上面的循环够不着它们，只能直接在库层面收。
    if JOBDB.ok:
        try:
            _reaped2, _dropped = JOBDB.reap_orphan_rows()
            if _reaped2 or _dropped:
                print(f"   ⚠ 库层清理：{_reaped2} 条归档「运行中」已标失败，{_dropped} 条空 id 脏记录已删")
        except Exception as _e:
            print(f"   ⚠ 库层脏记录清理失败：{str(_e)[:120]}")
    _backfill_job_tree()
    _slap_hook("lj.tree")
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
FALLBACK_MAX_RESTARTS = 5        # 兜底守护单次任务最多自动续跑次数（防死循环）；原 100 次 × 15s 会空转数小时烧付费网关
FALLBACK_COOLDOWN_SEC = 15       # 失败转 error 后至少冷却 N 秒再自动续跑（避免快速失败空转）


def fallback_max_restarts(cfg):
    """兜底守护的自动重启上限：config.json 的 fallback_max_restarts 可覆盖默认值。

    空值 / 0 / 非法值一律回落默认，避免手滑写成 0 反而把守护关掉却看不出原因。
    """
    try:
        return int((cfg or {}).get("fallback_max_restarts") or FALLBACK_MAX_RESTARTS)
    except Exception:
        return FALLBACK_MAX_RESTARTS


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
                            # 线程没了不代表子进程也没了：SystemExit 漏出的场景里
                            # provider_gen 派生的 ffmpeg/网关子进程仍在烧钱、run 目录
                            # 锁也没释放。必须与下面的「卡死」分支一样做完整收尾，
                            # 否则其它任务会一直 409，直到 45 分钟后才被卡死分支扫到。
                            _cancel_job_runtime(jid, job, source="看门狗：工作线程已退出")
                            _clear_active_procs(jid)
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
                            _cancel_job_runtime(jid, job, source="看门狗：长时间无进度判卡死")
                            _save_job(jid, job)
                        continue
                    # 兜底守护：error 且用户开启的，自动重启续跑
                    # 注意：仅对「自发失败(error)」的任务自动重启；用户主动取消(cancelled)
                    # 的任务绝不被看门狗复活 —— 否则「取消」会被自动续跑悄悄推翻，造成
                    # 「我没取消却一直在跳/重跑」的错觉。手动 🔄重启仍允许 cancelled（见 _do_restart）。
                    # 重启上限可配置（webapp/config.json 的 fallback_max_restarts）：
                    # 上游持续故障时，默认 5 次即停；需要更多请显式配置。
                    _max_restarts = fallback_max_restarts(load_config())
                    # 确定性质检阻断（如美术 10 道门修补后仍有未过项）不该被兜底守护复活：
                    # 同一份输入重启多少次结果都一样，只会空转到上限。用户改好数据后手动
                    # 重启仍然可用（不落任何持久开关，错误文本变了就自动恢复续跑）。
                    _det_block = any("美术质量门修补后仍有未过项" in str(e)
                                     for e in (job.get("errors") or []))
                    if (job.get("status") == "error"
                            and job.get("fallback_enabled")
                            and not _det_block
                            # P79：支路任务不归这条看门狗管。它只会走 _restart_run（剧情短剧
                            # 主链），拿口播/拆片的 run 目录去跑 ①~⑪，等于把别人的产出目录
                            # 当短剧重做一遍；支路的重跑在自己的工作台里。
                            # P80：口径问 lane_scope（入口名 watchdog），别在这里再写一遍
                            # `== "drama"` —— 第五个消费点又自己表态，正是上一批漏的来源。
                            and lane_scope.allows("watchdog", job)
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
        # P79：支路任务的重启不归主链管。这个函数最后会走 _restart_run()，也就是
        # 剧情短剧 ①~⑪ 主链 —— 拿一条口播/拆片任务的 run 目录去跑短剧流水线，
        # 会往人家目录里写大纲/分镜/视频，产出一地鸡毛。支路重跑请在 /lanes 里做。
        # P80：判断问 lane_scope（入口名 job.restart），本文件不再自带支路分支。
        if not lane_scope.allows("job.restart", job):
            return False, ("这是支路任务（%s），不能从主线重启；它的流水线不是剧情短剧主链，"
                           "请到支路工作台里重跑" % (lane_scope.lane_of(job),))
        if job.get("status") not in ("error", "cancelled"):
            return False, "仅 error/cancelled 状态可重启（当前：%s）" % job.get("status")
        # ★ 旧 worker 仍活着就绝不起新 worker。以前是 join(timeout=8) 后无条件放行，
        #   但子进程超时上限可达 1800s，8 秒几乎必然等不到 → 新旧两路同时写同一目录。
        #   现在只发停止信号并明确拒绝，让用户/看门狗下一轮再试。
        _old = job.get("_thread")
        if _old is not None and getattr(_old, "is_alive", lambda: False)():
            _cancel_job_runtime(jid, job, source="重启前停止旧工作线程")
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
        glob_cfg = dict(load_config())
        cfg = dict(glob_cfg)
        cfg.update(_sanitize_cfg(job.get("config")))
        # 旧任务的 config 快照不能压过配置中心刚改过的运行旋钮（QC 并发/预算）。
        _apply_global_tuning(cfg, glob_cfg)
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
            # 续跑必须按原任务的支路分发：口播任务拿去跑 drama 会当成小说切章
            result = run_lane(job.get("lane") or "drama", novel_text, output_dir,
                              _run_cfg, None, progress_callback=cb, resume=True, job_id=jid)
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
        except SystemExit as e:
            # SystemExit 不是 Exception 子类：safe-delete 守卫触发时线程会静默消失，
            # 任务永远挂 running、前端无限轮询。必须显式写 error 终态（finally 仍会
            # 清子进程句柄和目录占用）。
            _sys_msg = system_exit_message(e, "重启续跑")
            with jobs_lock:
                if jid not in jobs:
                    return
                job["status"] = "error"
                job["errors"] = [_sys_msg]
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
    #   true/scene       ④b 场景图作首帧
    #   keyframe（默认） ⑧ 关键帧作首帧，⑩ 判定未通过的帧自动回退文生视频
    #   qc_passed        严格版：没有 ⑩ 结论就不给首帧
    # 部分模型不支持 image 模式，provider_gen 会自动回落文生视频并打印 warn。
    "video_first_frame": "keyframe",
    # ⑨ 视频提交模式：auto=现状（网关配了回调走异步推送，否则同步串行）；
    # sync=强制同步串行（一段出完再提下一段）；async=强制异步提交+等网关推送。
    # 直连上游（无 8799 回调）恒为同步串行，此值不改变行为。
    "video_submit_mode": "auto",
    # ⑨ 视频最大在途段数（仅 video_submit_mode=async 生效）：一次最多在途 N 段
    # （已提交、未落盘），任一回调/轮询落盘才补提下一段，避免 110 段一次性全塞进
    # 网关队列把上游打爆。0=不限（现状：主循环全提完再统一 settle）。
    # 同步/直连本来就一段一段提，此值自动忽略。受网关各组 max_concurrency 闸门约束
    # （设得比网关并行度大也不会更快，只起「提交节奏保护」作用）。
    "video_max_inflight": 0,
    # 尾帧续接（P1-5）：开启后段 N 出片成功即抽末帧（frames/<seg>/tail-frame.png），
    # 同场景下一段优先以它作 --ref-image 首帧（比场景图/关键帧更连贯）。
    # 默认 False=完全旧行为；换场景/跨集不链，尾帧缺失自动回落现有首帧逻辑。
    "video_tail_frame": False,
    # 多图参考模式：reference=文字提示词 + 出场角色定妆图 + 本段场景图（不锁首帧，
    # 画面按提示词重画）；默认关=沿用首帧/场景图逻辑。仅 agnes 直连 profile 生效，
    # 8799 网关不转发 images、上游也拒绝 reference_images（见 provider_gen 注释）。
    "video_ref_mode": "off",
    # reference 模式里是否把 ⑧ 关键帧排在 images 第一位（锁本镜构图）。默认开：
    # 只传人物+场景时构图完全交给提示词，跨镜头容易跳；关=只传人物定妆图+场景图。
    "video_ref_keyframe": True,
    # reference 模式单段参考图上限（关键帧+人物+场景）：超限按「关键帧→人物→场景」
    # 优先级截断，先砍人物图。视频链路是 5 张硬上限（不是图片的 6 张）：
    # agnes /v1/videos 收第 6 张就整段 400 `images cannot contain more than 5 items`。
    "video_ref_max": 5,
    # reference 模式是否在 prompt 首行写图序说明（图1=首帧构图，其后=人物/场景）。
    # 默认开；关掉则参考图无文字标注，构图可能被提示词重画掉。
    "video_ref_hint": True,
    # ⑨ 只重跑变更段：读 ⑦ 写的 storyboard/change-set.json，只提交新增/改动的段。
    # 默认关（零扰动）：重切一集后默认全量重跑最稳，但会白烧未改段的配额。
    "video_only_changed": False,
    # 画风锁强制：画风/题材/画幅变了之后，⑧ 是否给关键帧脚本加 --force 重出。
    # 默认关（只告警）：改 look 试一版很常见，自动重出会把整集关键帧白烧一遍。
    "style_lock_enforce": False,
    # 角色卡「转身展示」那一排图（侧面 / 背面）：分镜与视频都不消费它们，
    # 十视图身份圣经卡只依赖 front-full + face-front。默认跳过省 2 次出图；
    # 需要时在 config.json 设 character_full_turn_views: true。
    "character_full_turn_views": False,
    # 十视图参考图模式：both（默认，front-full + face-front 双参考：衣服靠锚点、脸和发饰靠大头照）
    # / face（只挂 face-front：脸/发型/发饰锁最死，但全身人的下装鞋履背面会失去参照）
    # / front（只挂 front-full：衣服最稳，发饰和脸容易各区不一致）。
    "ten_view_refs": "both",
    # ③ 十视图生成模式（配置页「十视图模式」下拉）：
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
    # drift_qc_idle_timeout      连续多少秒没有新结果才判超时（默认 900，有进度就续期）
    # drift_qc_api_base/model    覆盖 QC 用的 vision 端点与模型
    # drift_qc_api_base/model 默认走 config/models.json 的 vision_profile（缺省回退 llm_profile），
    # 当前默认 free-llm-gateway / agnes-2.5-flash；⑩ 会按 failover.vision_order 注入整条视觉链
    "drift_qc_concurrency": 3,
    "drift_qc_per_check_timeout": 60,
    "drift_qc_idle_timeout": 900,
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
    # P70：LLM 侧同因熔断（跟出图那侧 P68 同一个判据：类型 · 主机，连续 n 次就停手）。
    # 区别是这里按主机分桶，且一条链全被关闸时立刻抛错，不再逐集盲撞。
    "llm_circuit": "on",
    "llm_circuit_n": 3,
    "llm_circuit_window": 900,
    # P73：⑨ 派发前闸门。子进程流水账里 15 分钟内有同因开闸记录，后面的段就不起进程了。
    # 默认开：一次上游持续故障时不至于十段各烧一遍 300s 超时；想退回旧行为设 off。
    "video_circuit_skip": "on",
    "video_circuit_skip_window": 900,
    # P74：跨 run 记忆的小时数。默认 6——够覆盖"当天反复重跑同一份稿子"，
    # 又不至于把隔夜的旧故障当现状（上游恢复后最多再等 6 小时就自动重新尝试）。
    "video_circuit_memory_hours": 6,
    # P75：闸开之后还放一段真跑去验一次（"复查段"）。跑通说明上游恢复了，闸当场解开；
    # 跑不通就保持开闸。代价固定为"最多白跑一段"，默认开；设 off 退回"全跳过"。
    "video_circuit_probe": "on",
    # ── 并发（多线程）旋钮：配置页「并发设置」卡片可设，全部保持历史默认零扰动 ──
    # ⑤剧本 / ⑦分镜切镜的逐集 LLM 并发路数（1=完全串行，上限 6）。
    # 集与集之间无上下文依赖；实际收益还受上游网关并发上限约束。
    "llm_concurrency": 3,
    # ⑧关键帧并发出图（agnes_keyframes.py --concurrency，1=串行，上限 8）。
    # 同集各 cut 零依赖；可由环境变量 SHUOHAO_KEYFRAME_CONCURRENCY 覆盖（优先级更高）。
    "keyframe_concurrency": 4,
    # ③十视图 composite 分格并发出图（studio_tenview.py --concurrency，1=串行，上限 8）。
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
    "fallback_max_restarts": 5,
    # 同时允许运行的主任务数。1=一次只跑一个（默认，避免两个 run 抢网关/CPU）；
    # 0=关闭闸门，保持旧版“可以同时起多个 run”的行为。分步/续跑任务同样受限。
    "max_concurrent_jobs": 1,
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


def run_lane(lane, text, output_dir, cfg, outline_data=None,
             progress_callback=None, resume=False, job_id=None, job_start=None,
             boot_marks=None):
    """按支路分发（三条支路共用一个 Runner）。

    drama  : 逐字走上面的 run_pipeline —— 16 步、门控、resume 语义一行不变；
    talk   : lanes.talk 的 T1–T6，上下文由 build_lane_context 给最小闭包面；
    其余   : 未启用的支路一律抛错，绝不静默回落到 drama（那会把口播稿当小说切章）。

    job_start：任务的开始时刻（epoch 秒，可选）。给了就把「任务开始 → 进入这里」
    这半段单独记成 pre_entry_ms，P42 的时间账靠它把 boot 摊成子项。
    boot_marks：调度侧打的三个时间戳（t_entry/t_slot/t_call），用来把 pre_entry 再摊开。
    """
    _lane = str(lane or "drama")
    if _lane == "drama":
        return run_pipeline(text, output_dir, cfg, outline_data,
                            progress_callback, resume, job_id)

    _entry = time.time()          # 冷导入也算进 boot：trace 的起点要在 import 之前
    from lanes import boot as _boot
    from lanes import registry as _registry
    from lanes.context import build_lane_context

    tr = _boot.BootTrace(job_start, entry=_entry, marks=boot_marks)

    spec = _registry.get(_lane)          # 未知 lane → KeyError，由调用方转 400
    if not spec.get("enabled"):
        raise RuntimeError("支路 %s 尚未启用" % _lane)
    tr.lap("import")

    _ctx = build_lane_context(_lane, text, output_dir, cfg,
                              progress_callback, resume, job_id, trace=tr)
    _checks = _registry.checks_for(_lane)
    tr.lap("checks")
    if _checks:
        _ctx.checks_fn = _checks
    # 支路标记落到产出目录：重启后人工排查/前端判定都不必去翻 jobs.db
    try:
        (Path(output_dir) / ".lane").write_text(_lane, encoding="utf-8")
    except Exception:
        pass
    tr.lap("marker")
    _steps = _registry.steps_for(_lane)
    tr.lap("steps")
    # 交接给 Runner 之前把自己摊平：之后 process 里发生什么都与本文件无关
    tr.dump(output_dir, lane=_lane, job_id=job_id)
    _t_run0 = time.time()
    try:
        return Runner(_steps).run(_ctx)
    finally:
        # P58：不管成功还是半路抛错，都把"这一跑产了什么"记进同一份 run.json。
        # 半路失败的那次更需要台账——不然第二天看到的只是一堆来历不明的文件。
        try:
            from run_manifest import finish_run
            finish_run(output_dir, lane=_lane,
                       started_epoch=float(job_start or _t_run0),
                       job_id=job_id, resumed=bool(resume),
                       duration_sec=time.time() - _t_run0)
        except Exception:
            pass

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
    """场景图重出后归位到 frames/scenes/（与 ④b 同规则：文件名按 slug 清洗后的场景名）。"""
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
    ('prefix', '/api/thumb/', '_h_get_thumb'),     # P174：封面缩图（同目录落盘复用）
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
    ('exact', '/api/jobs/scope-log', '_h_get_jobs_scope_log'),
    ('exact', '/api/jobs', '_h_get_jobs'),
    # 轻量存活探针：桌面壳就绪检查用（不给它 /api/jobs——那条在有 400+ 任务时要 2.5s+）
    ('exact', '/api/ping', '_h_get_ping'),
    # P77：启动账（对账/索引预热到哪了、慢不慢）。只读内存状态，可被反复轮询。
    ('exact', '/api/boot', '_h_get_boot'),
    ('exact', '/api/tasks', '_h_get_tasks'),
    ('regex', '^/api/job/([^/]+)$', '_h_get_job'),
    # 支路工作台（P3 前端）：页面 + 支路注册表 + 只读任务列表 + 口播句级时间轴。
    # 全部只读；提交仍走既有 POST /api/run。新增 adapter 见 handlers_lanes.py。
    ('exact', '/lanes', '_h_get_lanes_page'),
    ('exact', '/api/lanes', '_h_get_lanes'),
    # P193：启动预热状态单格。页面在 running 时轮询它，避免「正在预热…」一直挂着
    # 等用户手动刷新（预热跑完不会主动通知页面）。不读盘，只抄内存里那份。
    ('exact', '/api/lanes/warmup', '_h_get_lanes_warmup'),
    ('exact', '/api/lanes/jobs', '_h_get_lanes_jobs'),
    # P128：列表耗时账（启动时自己量的六支路冷/热耗时）+ 退化告警。
    # 页面顶部那条"哪一支慢了三倍"就从这里读，只读账、不现量。
    ('exact', '/api/lanes/list-time', '_h_get_lanes_list_time'),
    # P131：预热权重的逐日曲线。只读访问账，回答"这条支路这几天一直在被用，
    # 还是只有今天被点开过一次"——只看今天的总权重看不出这件事。
    ('exact', '/api/lanes/weight-hist', '_h_get_lanes_weight_hist'),
    ('exact', '/api/lanes/codev-cost', '_h_get_lanes_codev_cost'),
    # P139：离线账里的一条对回产出目录（只读目录名，不写盘）
    ('exact', '/api/lanes/codev-cost/where', '_h_get_lanes_codev_cost_where'),
    # P140：账动过的历史（并入离线账 / 剔掉坏条目 / 旧键重新分桶），只读
    ('exact', '/api/lanes/codev-cost/history', '_h_get_lanes_codev_cost_history'),
    # P139：语音引擎探活历史（最近 50 条）。只读账，不现探。
    ('exact', '/api/lanes/voice-probe', '_h_get_lanes_voice_probe'),
    # P142：骨架高度按这一路的实测账取（最近 6 次采样的众数/次众数），只读
    ('exact', '/api/lanes/roweight', '_h_get_lanes_roweight'),
    # 基线模板库：拆片产出的 pace_baseline.json 存成可复用模板，口播选名字即可
    ('exact', '/api/lanes/precheck', '_h_get_lanes_precheck'),
    ('exact', '/api/lanes/voices', '_h_get_lane_voices'),
    ('exact', '/api/lanes/recipes', '_h_get_lane_recipes'),
    ('exact', '/api/lanes/baselines', '_h_get_lane_baselines'),
    # P50 冷成本盘点：GET 读状态 / ?run=1 起一轮（后台线程，约 30–60 秒）
    ('exact', '/api/lanes/coldcost', '_h_get_lanes_coldcost'),
    # P163 创作库：数字人形象库 + 模板模型。页面 + 四个只读口 + 一条生成口。
    ('exact', '/lanes/studio', '_h_get_studio_page'),
    ('exact', '/api/lanes/persona', '_h_get_lanes_persona'),
    ('exact', '/api/lanes/persona/thumb', '_h_get_lanes_persona_thumb'),
    ('exact', '/api/lanes/templates', '_h_get_lanes_templates'),
    ('exact', '/api/lanes/templates/plan', '_h_get_lanes_templates_plan'),
    # P33 拆片只读增强：GET 只报引擎在不在；分析走 POST（要跑 ASR，几十秒）
    ('exact', '/api/lanes/reverse/read', '_h_get_reverse_read'),
    ('regex', '^/api/job/([^/]+)/talk$', '_h_get_job_talk'),
    # P166：「再跑一次会怎样」单独一条。明细不再替它等那三次验片（约 4.9 秒）。
    ('regex', '^/api/job/([^/]+)/predict$', '_h_get_job_predict'),
    ('regex', '^/api/job/([^/]+)/reverse$', '_h_get_job_reverse'),
    ('regex', '^/api/job/([^/]+)/cut$', '_h_get_job_cut'),
    # P89：代码视频详情。**不复用 talk 那条**：它读的是"句子/图板/音轨"，
    # codev 没有句子也没有音轨，硬塞过去只会得到一屏空值（P79 那类混显的另一面）。
    ('regex', '^/api/job/([^/]+)/codev$', '_h_get_job_codev'),
    # P97：门的账导成纯文本（一行摘要 + 逐条事件），给批次报告存档用。
    ('regex', '^/api/job/([^/]+)/codev/ledger\\.txt$', '_h_get_job_codev_ledger'),
    # P98：同一份账的机器可读版——别的脚本要读，不该去解析人话那几行。
    ('regex', '^/api/job/([^/]+)/codev/ledger\\.json$', '_h_get_job_codev_ledger_json'),
    # P114：补算进度。页面受理完要自己盯着它跑完，不该让人手动点刷新；
    # 走这条窄口子只读 `rerender.json`（几百字节），不去拉整份详情。
    ('regex', '^/api/job/([^/]+)/codev/rerender$', '_h_get_job_codev_rerender'),
    # P116：这一片自己的警告时间线（只读账，不扫盘）
    ('regex', '^/api/job/([^/]+)/codev/warn-history$', '_h_get_job_codev_warn_history'),
    # P126：列表行喇叭——从这一片已落盘的 audio/sfx.wav 切 3 秒套子样例。
    # 必须是 GET（页面上的 <a> 和 Audio.src 都走 GET）；第一版插进 POST 表，
    # 表现是点喇叭 404、回话「♪ 听不了」，接口本身没问题，是路由挂错了表。
    ('regex', '^/api/job/([^/]+)/codev/sfx-sample$', '_h_get_job_codev_sfx_sample'),
    # P58 产物台账：GET 只读清单；?verify=1 顺手拿盘上的实际文件核一遍
    ('regex', '^/api/job/([^/]+)/manifest$', '_h_get_job_manifest'),
    ('regex', '^/api/job/([^/]+)/log$', '_h_get_job_log'),
    ('regex', '^/api/job/([^/]+)/keyframes$', '_h_get_job_keyframes'),
    ('regex', '^/api/job/([^/]+)/videos$', '_h_get_job_videos'),
    ('regex', '^/api/job/([^/]+)/scenes$', '_h_get_job_scenes'),
    ('regex', '^/api/job/([^/]+)/characters$', '_h_get_job_characters'),
    ('regex', '^/api/job/([^/]+)/characters/([^/]+)/description$', '_h_get_char_description'),
    ('regex', '^/api/job/([^/]+)/props$', '_h_get_job_props'),
    ('regex', '^/api/output/(.+)$', '_h_get_output'),
    ('exact', '/api/doc', '_h_get_doc'),
    # 跨 run 质量趋势：数据接口 + 页面（页面首次访问时自动生成，避免死链）
    ('exact', '/api/quality-trend', '_h_get_quality_trend'),
    ('exact', '/trend', '_h_get_trend_page'),
    ('regex', '^/api/image-task/([^/]+)$', '_h_get_image_task'),
]

# POST 路由（顺序与原 if 链一致，正则路由按顺序匹配）
_POST_ROUTES = [
    ('multipart', '/api/upload/docx', '_h_post_upload_docx'),
    ('exact', '/api/regen-episode', '_h_post_regen_episode'),
    ('exact', '/api/regen-asset', '_h_post_regen_asset'),
    ('exact', '/api/image-callback', '_h_post_image_callback'),
    ('exact', '/api/staging/save', '_h_post_staging_save'),
    ('exact', '/api/storyboard/save', '_h_post_storyboard_save'),
    ('exact', '/api/doc/save', '_h_post_doc_save'),
    ('exact', '/api/reconcat', '_h_post_reconcat'),
    ('exact', '/api/config', '_h_post_config'),
    ('exact', '/api/quality-trend', '_h_post_quality_trend'),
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
    ('regex', '^/api/job/([^/]+)/regen-missing-videos$', '_h_post_regen_missing_videos'),
    ('regex', '^/api/job/([^/]+)/regen-video-seg$', '_h_post_regen_video_seg'),
    ('regex', '^/api/job/([^/]+)/confirm-plan$', '_h_post_confirm_plan'),
    ('regex', '^/api/job/([^/]+)/keyframes$', '_h_post_job_keyframes'),
    ('regex', '^/api/job/([^/]+)/make-thumbs$', '_h_post_make_thumbs'),
    ('regex', '^/api/job/([^/]+)/render-board$', '_h_post_render_board'),
    ('regex', '^/api/job/([^/]+)/animatic$', '_h_post_animatic'),
    ('regex', '^/api/job/([^/]+)/submission$', '_h_post_submission'),
    ('exact', '/api/prepare', '_h_post_prepare'),
    ('exact', '/api/lanes/baselines/save', '_h_post_lane_baseline_save'),
    ('exact', '/api/lanes/proposal', '_h_post_lane_proposal'),
    ('exact', '/api/lanes/baselines/delete', '_h_post_lane_baseline_delete'),
    ('exact', '/api/lanes/reverse/read', '_h_post_reverse_read'),
    ('exact', '/api/lanes/reverse/preview', '_h_post_reverse_preview'),
    # P35：把 P33 的建议切点排成剪辑单（只出字，不建任务、不切片）
    ('exact', '/api/lanes/cut/plan', '_h_post_cut_plan'),
    # P163：渲一条形象试片（写盘，所以是 POST；同步十几秒，没有外部模型可排）
    ('exact', '/api/lanes/persona/clip', '_h_post_lanes_persona_clip'),
    ('exact', '/api/runs/gc', '_h_post_runs_gc'),
    ('exact', '/api/run', '_h_post_run'),
    # P92：接触表确认门的"点头"接口。POST 而不是 GET——它改的是运行时状态。
    ('regex', '^/api/job/([^/]+)/confirm$', '_h_post_job_confirm'),
    # P130："点开了某一条"的记账口（只记事实，不改任务）。轮询不调它。
    ('regex', '^/api/job/([^/]+)/open-note$', '_h_post_job_open_note'),
    # P160：对已出片的成片单独重跑体检（写 final_checks.json），不重跑管线。
    ('regex', '^/api/job/([^/]+)/media-check$', '_h_post_job_media_check'),
    # P94：门停着的时候就地改一镜。改的是源表 + 重采受影响的镜，不出新任务。
    ('regex', '^/api/job/([^/]+)/codev/patch$', '_h_post_job_codev_patch'),
    # P97：出片后仍可"再改一镜重出"——收走旧门票、从 C1 重跑到 C6，不新建任务。
    ('regex', '^/api/job/([^/]+)/codev/reopen$', '_h_post_job_codev_reopen'),
    # P133：支路任务自己的续跑口（失败聚类那颗「↻ 续跑」对支路不再是死路）。
    # 与 reopen 分工：reopen 要盘上有表（改完再出），rerun 只认 job.config（挂了照原样再来）。
    # P134：铺到全部四条支路。codev 那条旧路径留着（老前端/老脚本还在打），
    # 它现在是只放 codev 的薄壳；前端一律走下面这条通用的。
    ('regex', '^/api/job/([^/]+)/codev/rerun$', '_h_post_job_codev_rerun'),
    ('regex', '^/api/job/([^/]+)/rerun$', '_h_post_job_lane_rerun'),
    # P135：prev 里「钉住这一版 / 解钉」。与留档口径分层：口径管默认留多久，钉管点名留哪份。
    ('regex', '^/api/job/([^/]+)/codev/prev-pin$', '_h_post_job_codev_prev_pin'),
    # P106：前端探完帧图把结论回传，服务端落一份 `<jid>.alive`——刷新、重启之后
    # 列表行与详情仍然是同一句话。
    ('regex', '^/api/job/([^/]+)/codev/probe$', '_h_post_job_codev_probe'),
    # P111：缺账轮的"再对一次账"——补完归档账之后就地重算，不必重启服务或重开详情。
    ('regex', '^/api/job/([^/]+)/codev/recheck$', '_h_post_job_codev_recheck'),
    # P117：这一片"不收"某个自动补词（写片本地 nosplit_block.json）
    ('regex', '^/api/job/([^/]+)/codev/nosplit-block$', '_h_post_job_codev_nosplit_block'),
    # P120：这一片某一镜"念什么"（覆盖表写 audio/voice_text.json）
    ('regex', '^/api/job/([^/]+)/codev/voice-text$', '_h_post_job_codev_voice_text'),
    # P121：把这一片的念法表存成模板 / 列模板 / 套到这一片 / 删模板
    ('regex', '^/api/job/([^/]+)/codev/voice-tpl$', '_h_post_job_codev_voice_tpl'),
    # P123：一句大白话 → 剪辑表草稿（只回文本，不建任务）+ 音色试听 + 导分轨清单
    ('exact', '/api/lanes/codev/draft', '_h_post_lanes_codev_draft'),
    ('exact', '/api/lanes/codev/voice-try', '_h_post_lanes_codev_voice_try'),
    # P135：成本账两段旧键并进三段新键。默认 dry-run（只预览），body 写 confirm 才真改。
    # 落在 POST 表里才对：GET 那边没有这条，前端点「确认并进来」会拿到 404（现场踩过）。
    ('exact', '/api/lanes/codev-cost/merge', '_h_post_lanes_codev_cost_merge'),
    # P136：合并之后的 5 秒撤销口（从备份恢复）。同样必须落在 POST 表里。
    ('exact', '/api/lanes/codev-cost/merge-undo', '_h_post_lanes_codev_cost_merge_undo'),
    # P137：成本账体检挑出来的坏条目，确认后剔掉（备份 + 审计，同 merge 一套命名）
    ('exact', '/api/lanes/codev-cost/drop', '_h_post_lanes_codev_cost_drop'),
    # P138：把离线账（没工作号那一本）里的条目并回真账。同理两击：先看要搬几条。
    ('exact', '/api/lanes/codev-cost/absorb', '_h_post_lanes_codev_cost_absorb'),
    # P139：只补"这一屏缺的那几条"摘要（不是整批预热）。画完列表再问，回来只更新这几行。
    ('exact', '/api/lanes/warm-screen', '_h_post_lanes_warm_screen'),
    # P142：画完列表把这一屏的真行高报上来（记账，只留最近 6 次）
    ('exact', '/api/lanes/roweight', '_h_post_lanes_roweight'),
    # P143：人主动点「再探一次」——现探三秒，结果落账，回执带这一把的读数
    ('exact', '/api/lanes/voice-probe', '_h_post_lanes_voice_probe'),
    # P137：只重做旁白那一轨，画面 -c:v copy 原样搬（不重渲帧）
    ('regex', '^/api/job/([^/]+)/codev/remix-voice$', '_h_post_job_codev_remix_voice'),
    ('regex', '^/api/job/([^/]+)/codev/export$', '_h_post_job_codev_export'),
    # P124：从成片里裁一块原像素看清晰度（4K 与 1080 的差别就靠它一眼判）
    ('regex', '^/api/job/([^/]+)/codev/zoom$', '_h_post_job_codev_zoom'),
    # P113：只重算某一镜（"改过没重算"那一行就地补算）。后台线程跑续渲，立刻返回。
    ('regex', '^/api/job/([^/]+)/codev/render$', '_h_post_job_codev_render'),
]

# DELETE 路由（顺序与原 if 链一致，正则路由按顺序匹配）
_DELETE_ROUTES = [
    ('regex', '^/api/job/([^/]+)$', '_h_delete_job'),
    ('exact', '/api/regen-episode', '_h_delete_regen_episode'),
    ('exact', '/api/jobs', '_h_delete_jobs'),
]


# ── 前端 HTML（必须在 class Handler 前定义，供 mixin import 使用）──────────────────

HTML_PAGE_PATH = HERE / "static" / "index.html"
_HTML_CACHE = {"mtime": 0.0, "text": ""}


def _load_html_page():
    """前端页面拆到独立静态文件 webapp/static/index.html（便于维护，改 HTML 不必动 server.py 大段代码）。
    按 mtime 缓存；保留 ${PROJECT_ROOT} 注入。"""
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


# ── HTTP Handler ──────────────────────────────────────

# 访问令牌：只有 --host 非 loopback 时才启用；默认 127.0.0.1 行为完全不变。
# 回调端点走自己的 HMAC，不在这里拦（否则 0.0.0.0 绑定后子进程回调会被 401）。
_ACCESS_TOKEN = ""
_AUTH_EXEMPT_PATHS = ("/api/image-callback",)
_ACCESS_COOKIE = "shuohao_token"


def _is_loopback_host(host):
    h = str(host or "").strip().strip("[]")
    if h in ("", "localhost"):
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except Exception:
        return False


def _resolve_access_token(host):
    """非 loopback 时返回令牌：优先 SHUOHAO_ACCESS_TOKEN，否则生成一次性令牌。"""
    if _is_loopback_host(host):
        return ""
    tok = (os.environ.get("SHUOHAO_ACCESS_TOKEN") or "").strip()
    if not tok:
        tok = secrets.token_urlsafe(24)
        os.environ["SHUOHAO_ACCESS_TOKEN"] = tok
    return tok


class Handler(BaseHTTPRequestHandler):
    """简单 REST API handler。Mixin 方法将在模块加载后动态注入。"""

    def log_message(self, format, *args):
        # 静默日志，避免控制台刷屏
        pass

    def _send_auth_cookie(self):
        """首次用 ?token= 打开页面后种 HttpOnly Cookie，后续 fetch 自动带。"""
        if not getattr(self, "_set_token_cookie", False):
            return
        self._set_token_cookie = False
        self.send_header(
            "Set-Cookie",
            "%s=%s; Path=/; HttpOnly; SameSite=Lax" % (_ACCESS_COOKIE, _ACCESS_TOKEN))

    def _request_token(self):
        qs = parse_qs(urlparse(self.path).query)
        return (qs.get("token") or [""])[0] or \
               (self.headers.get("X-Auth-Token") or "") or \
               (self.headers.get("Authorization") or "").replace("Bearer ", "", 1).strip() or \
               self._cookie_token()

    def _cookie_token(self):
        raw = self.headers.get("Cookie") or ""
        for part in raw.split(";"):
            if "=" not in part:
                continue
            k, v = part.split("=", 1)
            if k.strip() == _ACCESS_COOKIE:
                return v.strip().strip('"')
        return ""

    def _check_access(self):
        """非 loopback 绑定才鉴权；默认 127.0.0.1 完全不变。"""
        if not _ACCESS_TOKEN:
            return True
        path = urlparse(self.path).path.rstrip("/") or "/"
        if path in _AUTH_EXEMPT_PATHS:
            return True
        tok = self._request_token()
        if tok and hmac.compare_digest(str(tok), str(_ACCESS_TOKEN)):
            qs = parse_qs(urlparse(self.path).query)
            if qs.get("token") and self.command == "GET":
                self._set_token_cookie = True
            return True
        self._send_json({
            "error": "unauthorized",
            "hint": "非 loopback 绑定需要访问令牌：用 /?token=<SHUOHAO_ACCESS_TOKEN> 打开一次，或带 X-Auth-Token 头",
        }, 401)
        return False

    def handle_one_request(self):
        """P173：记一个"这条连接被接手"的时刻。

        为的是把 P172 那笔"进程内第一条明细 250–300 ms"拆开：这笔钱到底在
        我们自己的代码里，还是在连接被接手之前。`X-Serve-Ms` 就是这个时刻到
        "把响应头写完"的毫秒数，客户端总耗时减去它，剩下的都在 socket 那一头。
        """
        self._t_conn = time.perf_counter()
        return super().handle_one_request()

    def _send_json_bytes(self, body, headers=None):
        """发一份**已经序列化好的** JSON 字节（P171）。

        为什么要有这一条：口播明细一条 45 KB、60 镜 83 句，组装一次 250 ms 里
        有一部分是 `json.dumps` 本身。明细在一次浏览里会被反复点开（切支路、切回来、
        刷新），而内容根本没变——序列化结果可以连字节一起留下来，直接吐出去。
        调用方负责保证 `body` 是通过与 `_send_json` 相同规则（`_json_safe` + `default=str`）
        产生的，否则 `NaN` 之类会漏出去。
        """
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        origin = self.headers.get("Origin") or ""
        if origin and _is_local_origin(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        for _k, _v in (headers or {}).items():
            self.send_header(str(_k), str(_v))
        # P173：这一段是"从这条连接被接手，到我把响应头写完"的毫秒数。
        # 与客户端总耗时相减，就能分清哪部分是我们的代码、哪部分在 socket 那头。
        _t0 = getattr(self, "_t_conn", None)
        if _t0 is not None and os.environ.get("SHUOHAO_NO_SERVE_MS") != "1":
            self.send_header("X-Serve-Ms", "%.1f" % ((time.perf_counter() - _t0) * 1000.0))
        self._send_auth_cookie()
        self.end_headers()
        self.wfile.write(body)
        _note_page_hit(self.path)     # P193：探测路径（/api/lanes/warmup）在这里也被豁免

    def _send_json(self, data, status=200, headers=None):
        # default=str 兜底：将来再有不可序列化对象混进响应，降级成字符串而不是整个接口 500
        # allow_nan=False 需要先把 NaN/±Infinity 洗掉：python 的 json.dumps 默认会写出
        # `NaN` / `-Infinity`，浏览器 JSON.parse 一律视为非法 → 整个接口在前端解析失败
        # （P28 实测：静音成片的响度是 -inf，点开详情白屏）。这里递归洗成 null。
        body = json.dumps(_json_safe(data), ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        # 本机画布（apps/canvas，8080/8087）跨域调用写回端点时回显 Origin。
        # 只认 127.0.0.1/localhost 的任意端口 + file://(null)，外站一律不回显 → 浏览器拦截。
        # 仅加响应头，不改变任何既有接口的行为。
        origin = self.headers.get("Origin") or ""
        if origin and _is_local_origin(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        # P77：可选的附加响应头（目前只有 /api/jobs 用它回一份服务端耗时，
        # 免得"接口慢"只能在客户端连网络一起量，分不清是服务端还是传输）。
        for _k, _v in (headers or {}).items():
            self.send_header(str(_k), str(_v))
        self._send_auth_cookie()
        self.end_headers()
        self.wfile.write(body)
        # P168：请求"结束"也算一次动静。只在入口记一笔的话，一个跑了 3 秒的请求
        # 在后 2 秒里就不算活跃了，预热正好在这段插进来接着抢盘。
        _note_page_hit(self.path)     # P193：同上，探测路径豁免

    def do_OPTIONS(self):
        # 画布从 8087 跨域 POST /api/storyboard/save 的预检；只放行本机来源。
        origin = self.headers.get("Origin") or ""
        if not _is_local_origin(origin):
            self._send_json({"error": "forbidden origin"}, 403)
            return
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Auth-Token")
        self.send_header("Access-Control-Max-Age", "86400")
        self.send_header("Vary", "Origin")
        self.end_headers()

    @staticmethod
    def _parse_byte_range(header, size):
        """解析单段 Range；返回 (start, end)，非法返回 False，无 Range 返回 None。"""
        h = (header or "").strip()
        if not h:
            return None
        m = re.match(r"^bytes=(\d*)-(\d*)$", h)
        if not m:
            return False
        a, b = m.groups()
        if not a and not b:
            return False
        try:
            if a:
                start = int(a)
                end = int(b) if b else size - 1
                if start > end or start >= size:
                    return False
                end = min(end, size - 1)
            else:
                suffix = int(b)
                if suffix <= 0:
                    return False
                start = max(0, size - suffix)
                end = size - 1
        except Exception:
            return False
        return (start, end)

    _GZ_CACHE = {}          # (路径, mtime, 体积) -> gzip 之后的字节

    def _gz_bytes(self, path, st):
        """P173：把一份文本资源压成 gzip，按（路径, mtime, 体积）记住。

        loopback 上的传输不是瓶颈，但 784 KB 的 `lanes.js` 每次刷新都要重新走
        一遍内核与浏览器的解码，压到 200 KB 上下是实打实的；改文件之后 mtime 变，
        键跟着变，不会把旧字节发出去。
        """
        key = (str(path), int(st.st_mtime_ns), int(st.st_size))
        hit = Handler._GZ_CACHE.get(key)
        if hit is not None:
            return hit
        try:
            out = gzip.compress(path.read_bytes(), 6)
        except Exception:                       # noqa: BLE001
            return None
        if len(Handler._GZ_CACHE) > 40:
            Handler._GZ_CACHE.clear()
        Handler._GZ_CACHE[key] = out
        return out

    def _send_file(self, path, mime="application/octet-stream", cache=None):
        if not path.exists() or not path.is_file():
            self._send_json({"error": "文件不存在"}, 404)
            return
        st = path.stat()
        size = st.st_size
        etag = '"%x-%x"' % (st.st_mtime_ns, size)
        # P173：以前是 max-age=0 + must-revalidate，等于每次刷新都要回源问一趟（304 也要 28 ms）。
        # 这些文件改完之后 mtime 与体积都会变 → ETag 跟着变，再加上页面里本来就有 ?v= 版本号，
        # 所以给 60 秒免验证是安全的：真改了就换 ETag，浏览器拿到的是新字节。
        # P174：缩图那份是"原图 + 档位"算出来的，原图不变它就不变，调用方可以传更长的缓存头。
        if not cache:
            cache = "private, max-age=60, must-revalidate"

        inm = (self.headers.get("If-None-Match") or "").strip()
        if inm and (inm == "*" or etag in [x.strip() for x in inm.split(",")]):
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", cache)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", "0")
            self._send_auth_cookie()
            self.end_headers()
            return

        range_header = (self.headers.get("Range") or "").strip()
        if range_header:
            if_range = (self.headers.get("If-Range") or "").strip()
            if if_range and if_range != etag:
                range_header = ""  # 文件已变，按完整文件返回
        byte_range = self._parse_byte_range(range_header, size) if range_header else None
        if byte_range is False:
            self.send_response(416)
            self.send_header("Content-Range", "bytes */%d" % size)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", "0")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("ETag", etag)
            self._send_auth_cookie()
            self.end_headers()
            return

        # P173：文本资源整份发的时候压一遍。带 Range 的不压——压了就算不出偏移。
        if (byte_range is None and size >= 8192
                and path.suffix in (".js", ".css", ".html")
                and "gzip" in (self.headers.get("Accept-Encoding") or "").lower()
                and os.environ.get("SHUOHAO_NO_GZIP") != "1"):
            _gz = self._gz_bytes(path, st)
            if _gz is not None:
                self.send_response(200)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Vary", "Accept-Encoding")
                self.send_header("Content-Length", str(len(_gz)))
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", cache)
                self._send_auth_cookie()
                self.end_headers()
                try:
                    self.wfile.write(_gz)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass
                return

        if byte_range:
            start, end = byte_range
            length = end - start + 1
            self.send_response(206)
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        else:
            start, length = 0, size
            self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("ETag", etag)
        self.send_header("Cache-Control", cache)
        self._send_auth_cookie()
        self.end_headers()
        if not length:
            return
        try:
            with open(path, "rb") as f:
                f.seek(start)
                remain = length
                while remain > 0:
                    chunk = f.read(min(65536, remain))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remain -= len(chunk)
                if remain > 0:
                    # 文件在发送途中被截断：宁可断开，也不让 keep-alive 客户端等满 Content-Length。
                    self.close_connection = True
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return

    def _send_html(self, html):
        # Inject runtime values into the HTML template
        html = html.replace('${PROJECT_ROOT}', str(PROJECT_ROOT))
        body = html.encode("utf-8")
        # P173：这一页 76 KB，以前是 no-store 加 no-cache——每次刷新整份重下。
        # 现在给 ETag 并允许缓存（no-cache 的意思是"可以存、但每次要问一句"），
        # 问的结果通常是 304、零字节；再对 Accept-Encoding 认 gzip 的压一遍。
        etag = '"d%s"' % hashlib.sha1(body).hexdigest()[:16]
        inm = (self.headers.get("If-None-Match") or "").strip()
        if inm and (inm == "*" or etag in [x.strip() for x in inm.split(",")]):
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", "0")
            self._send_auth_cookie()
            self.end_headers()
            return
        gz = None
        if (len(body) >= 8192 and "gzip" in (self.headers.get("Accept-Encoding") or "").lower()
                and os.environ.get("SHUOHAO_NO_GZIP") != "1"):
            key = ("<html>", etag)
            gz = Handler._GZ_CACHE.get(key)
            if gz is None:
                try:
                    gz = gzip.compress(body, 6)
                except Exception:               # noqa: BLE001
                    gz = None
                if gz is not None:
                    if len(Handler._GZ_CACHE) > 40:
                        Handler._GZ_CACHE.clear()
                    Handler._GZ_CACHE[key] = gz
        out = gz if gz is not None else body
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        if gz is not None:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(out)))
        self.send_header("ETag", etag)
        self.send_header("Cache-Control", "no-cache")
        self._send_auth_cookie()
        self.end_headers()
        self.wfile.write(out)
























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
                try:
                    getattr(self, name)(ctx)
                except BaseException as e:
                    # 兜底：handler 抛任何异常（含 SystemExit）都不能掐断连接，
                    # 否则浏览器只看到 "Failed to fetch"，服务端还查不到原因。
                    import traceback as _tb
                    _s = "".join(_tb.format_exception(type(e), e, e.__traceback__))
                    try:
                        with (JOBS_DIR / "_handler_error.log").open("a", encoding="utf-8") as _f:
                            _f.write("\n=== %s %s ===\n%s\n" % (
                                getattr(self, "command", "?"), getattr(ctx, "path", "?"), _s))
                    except BaseException:
                        pass
                    try:
                        self._send_json({"error": "处理异常: %s: %s" % (type(e).__name__, e)}, 500)
                    except BaseException:
                        pass
                return True
        return False

    def do_GET(self):
        if not self._check_access():
            return
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = parse_qs(parsed.query)
        ctx = _Req(path=path, qs=qs, command=self.command)
        _note_page_hit(path)      # P168：有人在用页面，预热先靠边（P193：只读探测豁免）
        if self._dispatch(_GET_ROUTES, ctx):
            return
        self._send_json({"error": "Not found"}, 404)


























    def do_POST(self):
        if not self._check_access():
            return
        _note_page_hit(self.path)  # P168：有人在用页面，预热先靠边（P193：只读探测豁免）
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/")
        content_type = self.headers.get("Content-Type", "")
        raw_len = self.headers.get("Content-Length")
        if raw_len in (None, ""):
            length = 0
        else:
            try:
                length = int(raw_len)
            except (TypeError, ValueError):
                self._send_json({"error": "非法 Content-Length"}, 400)
                return
        if length < 0:
            self._send_json({"error": "非法 Content-Length"}, 400)
            return
        limit = 64 * 1024 * 1024 if content_type.startswith("multipart/form-data") else 8 * 1024 * 1024
        if length > limit:
            # 不读 body：连接上还有未消费的字节，必须丢弃，避免被当成下一个请求解析。
            self.close_connection = True
            self._send_json({
                "error": "请求体过大（%d 字节，上限 %d）" % (length, limit),
            }, 413)
            return
        body = self.rfile.read(length) if length > 0 else b"{}"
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
        后台线程跑「⑦重切 + ⑧重出该集关键帧 + ⑨重出该集视频 + ⑪重拼合集 + ⑧补报告」，
        期间 steps 实时落库，前端任务列表/详情即可看到进度（不再卡在按钮上无反馈）。
        HTTP 立即返回 job id。
        """
        output_dir = data.get("output_dir")
        parent_jid = data.get("parent_jid") or ""
        script_only = data.get("script_only") in (True, 1, "1", "true", "True")
        from_script = script_only or data.get("from_script") in (True, 1, "1", "true", "True")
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
        # 统一走 resolve_output_dir：相对按 PROJECT_ROOT 拼，绝对也只准落在项目内。
        output_path, _dir_err = resolve_output_dir(output_dir)
        if _dir_err:
            self._send_json({"error": _dir_err}, 400)
            return
        board_file = output_path / "storyboard" / "board.json"
        staging_file = output_path / "staging" / "staging.json"
        # script_only 只重生 ⑤ 剧本，不依赖 board/staging；其余单集重跑仍要求完整产物。
        if not script_only:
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
        if from_script and not script_file.exists():
            self._send_json({"error": "缺少 script/script.json，无法重生本集剧本"}, 400)
            return
        if script_only:
            for f in (script_file, outline_file):
                if not f.exists():
                    self._send_json({"error": "缺少 %s，无法重生本集剧本" % f.name}, 400)
                    return
        else:
            for f in (script_file, outline_file, cast_file, art_file):
                if not f.exists():
                    self._send_json({"error": "缺少 %s，无法重切" % f.name}, 400)
                    return
        llm_spec = _llm_spec()
        if not llm_spec:
            self._send_json({"error": "需要先配置对话模型(llm_profile)才能%s" %
                             ("重生本集剧本" if script_only else "重切分镜")}, 400)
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
        # 单集重跑的 ⑧ 关键帧：与主流水线同口径，优先 agnes 官方 key 池；
        # 没有时由 _generate_keyframes 回退进程环境里的 AGNES_API_KEY / 本地网关。
        agnes_pool = resolve_profile_keys("agnes")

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
            "stage_plan": (["⑤剧本(单集)"] if script_only else
                           ((["⑤剧本(单集)"] if from_script else [])
                            + ["⑦分镜(切镜)", "⑧关键帧", "⑨视频生成", "⑪合集视频"])),
            "title": (("单集剧本重生 E%02d" % episode) if script_only else
                      (("单集重跑 E%02d + 剧本" % episode) if from_script else ("单集重跑 E%02d" % episode))),
        }
        conflict_msg = ""
        with jobs_lock:
            # 单集重跑会写 storyboard/frames/report，绝不能与主任务并行。
            _conf = _run_conflicts(str(output_path), jid)
            if _conf:
                conflict_msg = "产出目录正被任务 %s 占用，单集重跑需等它结束" % _conf
            else:
                _ok, _msg = acquire_run(str(output_path), jid,
                                        ("单集剧本重生 E%02d" % episode) if script_only else ("单集重跑 E%02d" % episode))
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
                if agnes_pool:
                    env["AGNES_API_KEY"] = agnes_pool.pick()
                # 第一次显式要求时才重生本集剧本；默认 False，保持既有“只重切不碰剧本”语义。
                if from_script:
                    from script_regen import regen_episode
                    regen_episode(output_path, episode, cfg, llm_spec, steps, _notify,
                                  should_stop=lambda: bool(job.get("_cancel") or job.get("_stalled")))
                if script_only:
                    # 只重生剧本：不碰 ⑦/⑧/⑨；用户随后可自己按需重切或走完整单集重跑。
                    with jobs_lock:
                        if jid not in jobs:
                            return
                        job["status"] = "done"
                        job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                        job["last_update"] = time.time()
                        _save_job(jid, job)
                    return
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
                # ⑧ 仅重出该集关键帧：⑦ 重切会重排 segment ID，旧帧可能错配；
                # 不补这一步，⑨ 会拿旧帧或直接退化文生视频。关键帧脚本自己按
                # promptSha/refsSha 只重出变了的 cut，未变化的帧仍然跳过。
                _generate_keyframes(str(board_file), cast_dir, output_path / "scene-props",
                                    output_path / "frames", cfg, agnes_pool, env, steps, _notify,
                                    only_eps=[episode], job_id=jid)
                # ⑨ 仅重出该集视频
                generate_videos_for_board(str(board_file), output_path / "frames", str(script_file),
                                          cast_dir, cfg, vid_profile, env, steps, _notify,
                                          vid_fb=vid_fb, only_eps=[episode])
                # ⑪ 仅重拼该集合集视频（frames/episodes/E0x.mp4 + 播放页）
                # keep_other_manifest=True：否则 episodes.json/html 会被写成「只含本集」，
                # 其他集的合集入口在画布/播放页整块消失（mp4 还在，只是清单里没了）。
                concatenate_episode_videos(str(board_file), output_path / "frames", cfg, steps, _notify,
                                           only_eps=[episode], keep_other_manifest=True)
                # 单集重跑只覆盖 ⑦⑧⑨⑪，⑩漂移检测与⑫成片（字幕/TTS/调色）仍是旧版。
                # 不自动补：⑫ 没有按集粒度、重跑会把全集 TTS 重做一遍，代价大且可能不是本意。
                steps.append({"name": "⑩⑫(本次未重跑)", "status": "skip",
                              "stderr": ("单集重跑只重出该集片段与合集：⑩ 漂移检测结果、"
                                         "⑫ 成片（字幕/TTS/调色）保持旧版；需要时请单跑 ⑩ / ⑫。")})
                _notify()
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
                         "from_script": from_script, "script_only": script_only,
                         "msg": "已提交后台重跑，可在任务列表查看进度"})
        return




    def do_DELETE(self):
        if not self._check_access():
            return
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/")
        raw_len = self.headers.get("Content-Length")
        try:
            _len = int(raw_len) if raw_len not in (None, "") else 0
        except (TypeError, ValueError):
            self._send_json({"error": "非法 Content-Length"}, 400)
            return
        if _len < 0:
            self._send_json({"error": "非法 Content-Length"}, 400)
            return
        if _len > 8 * 1024 * 1024:
            self.close_connection = True
            self._send_json({"error": "请求体过大"}, 413)
            return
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

# ── 主函数 ──────────────────────────────────────────

# ★ 退出码约定：调用方（桌面壳 main.js、启动脚本、排障的人）要靠退出码分辨
#   「为什么没起来」，光看 stdout 不够——进程以 0 退出时，父进程只能猜。
#   0 = 正常结束（Ctrl+C / 服务跑满生命周期）
#   3 = 已有实例在跑（.jobs/server.lock 被占用）。这不是故障，是「一个目录只允许一个服务」
#       —— 与端口无关，所以换端口照样会拿到这个码。
#   其它非 0 = 真的启动失败（依赖缺失、端口被别的程序占、初始化异常），必须看日志。
EXIT_LOCK_HELD = 3


def _cfg_audit_bg():
    """配置键对账（`topic 25 分组` 里那些「配置里有、代码里没读」的键）。

    P165：原来这段是 `main()` 内联在 `serve_forever()` 之前的同步调用，实测 3.31–3.44 秒
    （157 个源码文件逐个读 + 正则）。端口已经 listen 却没人 accept，外面 ping 连得上
    但等不到响应（本机一次 /api/ping 因此挂了 17.48 秒，同一接口 curl 只要 89 ms），
    而桌面端必须等 ping 通过才切主页面 —— 整段都成了白屏。现在挪到后台线程：
    结果照样打印、照样落 `logs/cfg-audit.json`，只是不再挡启动。

    P166：函数从 `main()` 内部提到了模块级。原因不是"风格"：`selftest_boot_exitcode.py`
    用「`if not init_runtime():` 之后连续缩进的行」来取"抢锁失败分支"，嵌套 def 连同
    它体内的 `return` 被算作该分支的内容，于是那条「分支里没有裸 return」的回归断言
    误报。放到模块级后，分支文本里只剩真正那几行，断言恢复本来要守的东西。
    """
    _t0 = time.time()
    try:
        import cfg_audit as _cfa
        _txt = _cfa.line(_cfa.audit(PROJECT_ROOT))
    except Exception as _e:      # noqa: BLE001
        print("   ⚠ 配置键对账没跑成：%s" % str(_e)[:120])
        return
    _ms = round((time.time() - _t0) * 1000.0, 1)
    print("   " + _txt + "（后台 %.0f ms）" % _ms)
    try:
        _ap = Path(PROJECT_ROOT) / "logs" / "cfg-audit.json"
        _ap.parent.mkdir(parents=True, exist_ok=True)
        _ap.write_text(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M:%S"),
                                   "ms": _ms, "line": _txt},
                                  ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        pass


def main():
    global _ACCESS_TOKEN
    # P43：启动分段打点。只写本地 logs/startup.json，不参与任何业务判定；
    # 外部测得的"就开始到能应答"与这里的 module_import/bind 一减，就知道
    # 时间花在解释器、导入、还是初始化上。
    _st = {"pid": os.getpid(), "t_proc": _T_PROC,
           "proc_from_launch_ms": (round((_T_PROC - _LAUNCH_EPOCH) * 1000.0, 1)
                                   if _LAUNCH_EPOCH else None),
           "parts": {}}
    _st_last = _T_PROC

    def _slap(key):
        nonlocal _st_last
        now = time.time()
        _st["parts"][key] = round((now - _st_last) * 1000.0, 1)
        _st_last = now
        return _st["parts"][key]

    import argparse
    ap = argparse.ArgumentParser(description='短剧制作流水线 Web 服务器')
    ap.add_argument('--port', type=int, default=8765, help='监听端口（默认 8765）')
    ap.add_argument('--host', default='127.0.0.1', help='绑定地址（默认 127.0.0.1）')
    args = ap.parse_args()
    _slap("module_import")     # 第一行到进 main：模块导入 + argparse

    # 端口回写到环境变量：④b 的异步回调地址（http://127.0.0.1:<port>/api/image-callback）
    # 由 pipeline_steps 拼出来，它拿不到 argparse 的结果，只能经环境变量共享。
    # 用 --port 改端口时回调才不至于打错地方。
    os.environ["SHUOHAO_WEBAPP_PORT"] = str(args.port)
    # 回调地址的 host 也从启动参数取（--host 0.0.0.0 时回调仍打 127.0.0.1 更稳，
    # 但显式绑定的具体地址优先，避免多网卡机器上打错回环）
    if args.host and args.host not in ("0.0.0.0", "::"):
        os.environ["SHUOHAO_WEBAPP_HOST"] = str(args.host)
    else:
        os.environ.setdefault("SHUOHAO_WEBAPP_HOST", "127.0.0.1")

    # 非 loopback 绑定才启用访问令牌；127.0.0.1 / ::1 / localhost 完全不变。
    _ACCESS_TOKEN = _resolve_access_token(args.host)

    # P6：运行时资源在此显式组装（import 时零副作用）。init_runtime() 内部
    # 先取单实例锁再打开 jobs.db；取锁失败直接退出，连库都不碰。
    if not init_runtime():
        print("ⓘ 已有一个 Web 服务实例在运行（.jobs/server.lock 被占用）。")
        print("  本进程直接退出，避免误标运行中的任务、双写 jobs.db 或抢占同一产出目录。")
        # 必须非 0：旧版这里 return，进程以 0 退出，父进程无法区分「抢锁失败」
        # 与「正常收工」，只能干等超时。现在 3 = 锁被占用，父进程可 1 秒内直说。
        sys.stdout.flush()
        sys.exit(EXIT_LOCK_HELD)
    _slap("runtime")           # 单实例锁 + 打开 jobs.db
    _STARTUP_LAP["fn"] = _slap
    _load_jobs()
    _slap_hook("lj.done")      # 收尾打印计数（跟下一段分开算）
    _STARTUP_LAP["fn"] = None
    _slap("load_jobs")         # 327 条记录连 steps_json 一起装进内存
    # P7: init_runtime 绑定 JOBDB、_load_jobs 装载任务后再注入 mixin，
    # 保证 mixin 里 `from server import` 拿到的是已初始化的同一套全局。
    _inject_handler_mixins()
    _slap("mixins")            # 导入 handlers_* 并注入（这一步最容易埋慢导入）
    _start_watchdog()
    _slap("watchdog")
    # ThreadingHTTPServer：每请求一线程。单线程版里任何慢请求（出图探测、
    # 大目录扫描、管道轮询）都会卡住整个 UI；共享状态已由 jobs_lock 保护。
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    _slap("bind")              # 真正占端口：这一步之后外面就能连上
    print("🎬 短剧制作流水线 Web UI")
    print(f"   地址: http://{args.host}:{args.port}")
    if _ACCESS_TOKEN:
        print("   ⚠ 非 loopback 绑定已启用访问令牌（回调端点仍走原 HMAC，不受影响）")
        print(f"   令牌: {_ACCESS_TOKEN}")
        print(f"   首次打开: http://127.0.0.1:{args.port}/?token={quote(_ACCESS_TOKEN)}")
        print("   也可用环境变量 SHUOHAO_ACCESS_TOKEN 固定令牌，或用 X-Auth-Token 头调用 API")
    print(f"   已加载 {len(jobs)} 个任务（唯一数据源：{JOBDB.db_path}）")
    # P87：配置键对账。只要有键"两条路都进不来"就在启动横幅里点名——这类洞
    # （P84 的 talk_art_*）没有报错、没有告警，只表现为"填了没反应"，不主动说就永远查不到。
    # P165：但这一步并不便宜——实测 3.31–3.44 秒（157 个源码文件逐个读 + 正则），
    # 而它就排在 serve_forever 之前：端口已经 listen，却没人 accept，外面 ping 连得上
    # 但等不到响应（本机一次 /api/ping 因此挂了 17.48 秒，同一接口 curl 只要 89 ms），
    # 桌面端又必须等 ping 通过才切主页面 → 整段都成了白屏。
    # 现在挪到后台线程：结果照样打印、照样落 logs/cfg-audit.json，只是不再挡启动。
    # 关掉用 SHUOHAO_NO_CFG_AUDIT=1。
    if os.environ.get("SHUOHAO_NO_CFG_AUDIT") == "1":
        print("   ⓘ 配置键对账：已跳过（SHUOHAO_NO_CFG_AUDIT=1）")
    else:
        threading.Thread(target=_cfg_audit_bg, name="cfg-audit", daemon=True).start()
    print("   按 Ctrl+C 停止\n")

    # P43：启动账落盘（只记毫秒与时间戳，不写盘符/用户名）。ready_epoch 是
    # "端口已占、马上 serve_forever" 的时刻，外部拿它和"首次能应答"相减即可。
    try:
        _st["total_ms"] = round((time.time() - _T_PROC) * 1000.0, 1)
        _st["ready_epoch"] = time.time()
        _st["at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        # P165：cfg_audit 不再算进 total（已挪后台）。写清楚，免得后来看账的人
        # 以为"启动突然快了 3 秒"是被谁偷工了。
        _st["deferred"] = ["cfg_audit"]
        _sp = Path(__file__).resolve().parent.parent / "logs" / "startup.json"
        _sp.parent.mkdir(parents=True, exist_ok=True)
        _sp.write_text(json.dumps(_st, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        pass

    # P76：端口已经能应答了，镜像对账这时候才在后台开始跑 —— 它慢不该让人看不见界面。
    # 有它没它只影响"镜像补齐"这件修复动作的完成时间，不影响服务可用性。
    try:
        _start_mirror_sync_bg()
    except Exception as _e:
        print("   ⚠ 后台镜像对账未启动：%s" % str(_e)[:120])
    # P77：列表视图索引（L2）预热。放在对账之后起，两者都只在后台抢一点磁盘；
    # 目的是让"重启后打开界面的第一屏"不必再把 412 个 run 真算一遍。
    if os.environ.get("SHUOHAO_NO_LIST_VIEW") != "1":
        try:
            _start_list_view_warm()
        except Exception as _e:
            print("   ⚠ 列表视图索引未预热：%s" % str(_e)[:120])
    # P126：任务列表摘要预热（口播 226 条 / 拆片 100 条 / 代码视频 37 条）。
    # 与上面那条同一个理由：这段冷成本不该让"重启后第一次点支路"来承担。
    # 关掉用 SHUOHAO_NO_SUM_WARM=1。
    if os.environ.get("SHUOHAO_NO_SUM_WARM") != "1":
        try:
            _start_lane_sum_warm(delay=20.0)
        except Exception as _e:
            print("   ⚠ 列表摘要未预热：%s" % str(_e)[:120])
    # P127：启动后自己量一遍六个支路的列表耗时（冷/热各一发），落 logs/list-time.json。
    # 延到 25 秒是等预热跑完、也避开"刚重启就有人点页面"那一小段，量到的不是排队。
    # 关掉用 SHUOHAO_NO_TIME_PROBE=1。
    if os.environ.get("SHUOHAO_NO_TIME_PROBE") != "1":
        try:
            _start_lane_time_probe(delay=60.0)
        except Exception as _e:
            print("   ⚠ 列表耗时账未启动：%s" % str(_e)[:120])
    # P42：端口已经起来之后再预热（导入支路 + 一次 ffprobe + 一次 0.2s 编码）。
    # 目的是把"新进程第一次"的冷成本挪到没人用服务的时候，别让第一条任务替它买单。
    # 失败只写一行日志，不影响服务可用性；关掉用 SHUOHAO_NO_WARMUP=1。
    if os.environ.get("SHUOHAO_NO_WARMUP") != "1":
        try:
            from lanes import boot as _bootmod

            # P168：导入预热是所有预热里最重的一笔（实测 7.6 秒，把 edge_tts / numpy /
            # faster_whisper 这些一次拉进来）。原来 delay 0.5 秒就开跑，正撞在首屏请求上。
            # 现在先等 6 秒、再等页面安静下来；它的收益是"第一次任务不用现付"，
            # 晚十秒开跑不影响这个收益，但早十秒开跑会让人以为界面卡了。
            def _prime_self():
                """P172：进程的第一个 HTTP 请求要现付 240 ms。

                实测（重启后立刻、且预热早已跑完再做）：静态页 /lanes 237 ms、
                口播明细 245 ms、拆片 15 ms、代码视频 16 ms——与路径无关，只跟
                "是不是本进程第一发"有关；第二发起就是 13–17 ms。这一笔不该让
                "重启后第一次点开某条明细"的人付，这里在预热线程里先打一发自身
                请求把它付掉。关掉用 SHUOHAO_NO_PRIME_HTTP=1。
                """
                import urllib.request as _u
                port = server.server_address[1] if server.server_address else 8799
                port = int(port)
                for _path, _tag in (("/lanes", "页面首字节"),
                                    ("/api/jobs", "任务表首次读")):
                    t0 = time.perf_counter()
                    try:
                        with _u.urlopen("http://127.0.0.1:%d%s" % (port, _path), timeout=30) as r:
                            r.read()
                        print("   ✓ 首请求已预热（%s）：%.0f ms" % (_tag, (time.perf_counter() - t0) * 1000.0))
                    except Exception as _e:      # noqa: BLE001
                        print("   ⚠ 首请求预热（%s）没成：%s" % (_tag, str(_e)[:100]))

            def _boot_warm_quiet(mod=_bootmod,
                                 log=str(Path(__file__).resolve().parent.parent
                                         / "logs" / "warmup.log")):
                time.sleep(4.0)          # 首屏这一屏先让出去（sleep 必须在后台线程里，不能挡 serve_forever）
                if os.environ.get("SHUOHAO_NO_PRIME_HTTP") != "1":
                    _prime_self()
                _warm_quiet(3.0, 90.0, "boot-warm")
                try:
                    mod.start_warmup(delay=0.2, log_path=log, gate=_warm_quiet)
                except Exception as _e:      # noqa: BLE001
                    print("   ⚠ 预热未启动：%s" % str(_e)[:120])

            threading.Thread(target=_boot_warm_quiet, name="boot-warm-quiet",
                             daemon=True).start()
        except Exception as _e:
            print("   ⚠ 预热未启动：%s" % str(_e)[:120])
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
        server.server_close()



# ── P7: 动态注入 Handler mixin 方法（避免循环导入）──────────────────────────────
def _inject_handler_mixins():
    """运行时把 mixin 方法注入 Handler 类。

    ⚠ 关键（2026-11-24 回归修复）：mixin 文件顶部是 `from server import jobs, JOBDB …`。
    用 `python server.py` 直接启动时主模块名是 `__main__`，sys.modules 里没有 `server`，
    该 import 会把 server.py **二次加载成独立模块**，导致 jobs/JOBDB 等全局出现两套：
    主程序 _load_jobs() 填的是 __main__ 那套（有任务），mixin 的 _h_* 读的是第二套（空），
    表现为「任务列表全没了」（数据其实一条没丢，都在 jobs.db）。
    这里先把当前主模块注册成 `server` 别名，确保 mixin import 拿到同一套全局。
    """
    import sys
    _main_mod = sys.modules.get('__main__')
    # 仅在以脚本方式启动（__main__ 就是本模块）时注册别名；
    # 若已被 import 为 server 模块，sys.modules['server'] 已存在且是自身，不动。
    if 'server' not in sys.modules and _main_mod is not None and getattr(_main_mod, 'Handler', None) is Handler:
        sys.modules['server'] = _main_mod

    from handlers_jobs import Jobs_Mixin
    from handlers_config import Config_Mixin
    from handlers_image_cb import ImageCallback_Mixin
    from handlers_lanes import Lanes_Mixin
    from handlers_studio import Studio_Mixin

    # 注入 mixin 的所有自定义方法（排除 dunder）。
    # ⚠ 2026-12-03 回归修复：旧版白名单只有 _h_*/_icb_*，新增的内部 helper
    #   （如 _spawn_video_seg_job，下划线开头但非 _h_/_icb_）不会被注入 →
    #   handler 里 `self._spawn_video_seg_job(...)` 抛 AttributeError →
    #   do_POST 无兜底 → 连接被切断 → 前端只看到 "Failed to fetch"（极难定位）。
    #   改为注入所有非 dunder 可调用成员，任何 helper 都不会再漏。
    for mixin_cls in [Jobs_Mixin, Config_Mixin, ImageCallback_Mixin, Lanes_Mixin, Studio_Mixin]:
        for attr_name in dir(mixin_cls):
            if attr_name.startswith('__') and attr_name.endswith('__'):
                continue
            attr = getattr(mixin_cls, attr_name)
            if callable(attr):
                setattr(Handler, attr_name, attr)

# 立即注入 mixin
# 注意：在 main() 中调用，避免模块加载时循环导入


if __name__ == '__main__':
    main()
