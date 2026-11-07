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
    _proxy_alive, list_profiles, profile_usable, get_fallback_chain,
)
from llm import (  # noqa: E402
    effective_proxy, _llm_spec, _llm_spec_for, _vision_spec, _vision_chat_base,
    _diagnose_img_failure, _llm_spec_chain, _llm_chat, _call_agnes_text,
)
# 电影质感（去 AI 图感）+ 分集合集 的共享实现：避免 webapp 与 CLI 流水线各写一份
sys.path.insert(0, str(SCRIPTS_DIR))
from grade_concat import (  # noqa: E402  (import 依赖 SCRIPTS_DIR 已就位)
    _GRADE_FULL, _GRADE_NOISELESS, _find_ffmpeg, _ffmpeg_run,
    _write_episodes_html, _grade_single_clip, _encode_episode_graded,
    concatenate_episode_videos,
)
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
JOBS_DIR.mkdir(parents=True, exist_ok=True)
jobs_lock = threading.Lock()

# ★ 单实例锁必须在打开 jobs.db 之前取得。第二个 server.py 若在 bind 端口前
#   就实例化 JobDB、跑迁移、再执行 _load_jobs()，会把主服务所有 running 任务
#   标成 error 并写脏同一个库（Windows SO_REUSEADDR 甚至允许双进程同时 listen）。
#   锁是文件句柄级的，进程被强杀会自动释放，不会留下陈旧锁文件。
_SERVER_SINGLETON = try_singleton_lock(JOBS_DIR / "server.lock")

from jobdb import JobDB  # noqa: E402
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

    def __init__(self, db):
        self._db = db
        self._cache = {}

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
        return "<JobStore %d jobs, db=%s>" % (len(self._cache), self._db.db_path)

    def clear(self):
        """只清运行态缓存，绝不动数据库（启动重载用）。"""
        self._cache.clear()

    def reload(self, include_archived=False):
        """从唯一数据源重新加载 active 任务到内存缓存。"""
        self._cache = {j["id"]: j for j in self._db.list_active_jobs(include_archived)}
        return len(self._cache)


jobs = JobStore(JOBDB)   # id → job dict；持久化由 JobStore 代理到 SQLite

# P4：把同一个 JobStore 引用注入取消层，避免 job_runtime 与 server 状态分裂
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
    "ten_view_refs", "https_proxy",
    # 漂移检测（⑩）预算：按规模动态算的基础上允许手动覆盖
    "drift_qc_timeout", "drift_qc_concurrency", "drift_qc_per_check_timeout",
    "drift_qc_api_base", "drift_qc_model",
    # LLM 调用超时/重试/总预算
    "llm_timeout", "llm_tries", "llm_total_budget",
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
    """
    try:
        safe = _persist_safe(job)
        for k in list(safe.keys()):
            if k.startswith("_"):
                safe.pop(k, None)   # _thread/_cancel/_proc 不可序列化，只在内存
        tmp = JOBS_DIR / ("_%s.json.tmp" % jid)
        tmp.write_text(json.dumps(safe, ensure_ascii=False), encoding="utf-8")
        final = JOBS_DIR / ("%s.json" % jid)
        if final.exists():
            final.unlink()
        os.replace(str(tmp), str(final))
        return True
    except Exception as e:
        print("   ⚠ 任务 %s JSON 镜像写失败：%s" % (jid, str(e)[:120]))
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
    json_ok = _mirror_job_json(jid, job)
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
    try:
        f = _job_file(jid)
        if f.exists():
            f.unlink()
    except Exception:
        pass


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
           "storyboard_report_ready": False, "episodes_ready": False}
    if not rel:
        return out
    try:
        base = (PROJECT_ROOT / rel).resolve()
        if not _is_within(base, PROJECT_ROOT):
            return out
        out["output_name"] = base.name
        out["report_ready"] = (base / "report.html").is_file()
        out["storyboard_report_ready"] = (base / "storyboard" / "storyboard-report.html").is_file()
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


def _reparent_children(jid, exclude=None):
    """主任务记录被删除后，子任务不能变孤儿：最早的子任务升为主，其余挂到它下面。

    exclude：本次一并被删除的 id 集合（批量删除时别把已删记录提升成幽灵主任务）。
    必须在 jobs_lock 内调用；_save_job 自身不加锁，不会死锁。
    """
    skip = set(exclude or ())
    kids = sorted(
        ((str(j.get("started_at") or ""), cid, j) for cid, j in jobs.items()
         if j.get("parent_id") == jid and cid not in skip),
        key=lambda it: it[0],
    )
    if not kids:
        return 0
    new_main = kids[0][1]
    for idx, (_, cid, j) in enumerate(kids):
        if idx == 0:
            j["parent_id"] = ""
            j["run_kind"] = "main"
        else:
            j["parent_id"] = new_main
            if j.get("run_kind") == "main":
                j["run_kind"] = "stage" if _looks_like_stage_run(j) else "restart"
        _save_job(cid, j)
    return len(kids)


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
                    if (job.get("status") == "error"
                            and job.get("fallback_enabled")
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
        def cb(steps):
            with jobs_lock:
                if jid not in jobs:
                    return
                job["steps"] = steps
                job["last_update"] = time.time()
                _save_job(jid, job)
        try:
            result = run_pipeline(novel_text, output_dir, cfg, None, progress_callback=cb, resume=True, job_id=jid)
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
    # ⑨ 是否把 ③b 场景图作为视频首帧（image-to-video）。默认关：部分模型不支持 image 模式，
    # provider_gen 会打印 warn 并自动回落文生视频。想锁死场景一致性时可开。
    "video_first_frame": False,
    # 角色卡「转身展示」那一排图（侧面 / 背面）：分镜与视频都不消费它们，
    # 十视图身份圣经卡只依赖 front-full + face-front。默认跳过省 2 次出图；
    # 需要时在 config.json 设 character_full_turn_views: true。
    "character_full_turn_views": False,
    # 十视图参考图模式：both（默认，front-full + face-front 双参考：衣服靠锚点、脸和发饰靠大头照）
    # / face（只挂 face-front：脸/发型/发饰锁最死，但全身人的下装鞋履背面会失去参照）
    # / front（只挂 front-full：衣服最稳，发饰和脸容易各区不一致）。
    "ten_view_refs": "both",
    # ⑩ 漂移检测预算（可选覆盖，不填则按比对组数动态计算）：
    # drift_qc_concurrency       并发比对数（默认 3）
    # drift_qc_per_check_timeout 单组比对超时秒数（默认 60）
    # drift_qc_timeout           整步超时秒数（默认 = 组数 ÷ 并发 × 单组超时 + 300）
    # drift_qc_api_base/model    覆盖 QC 用的 vision 端点与模型
    # drift_qc_api_base/model 默认走 config/models.json 的 llm_profile（agnes-2.5-flash）
    "drift_qc_concurrency": 3,
    "drift_qc_per_check_timeout": 60,
    # LLM 调用（大纲/剧本/切镜…）的超时、重试与**总预算**：
    # 总预算用于卡住「N 个模型 × 3 次重试 × 单次超时」把步骤拖成几十分钟假死的情况。
    "llm_timeout": 180,
    "llm_tries": 3,
    "llm_total_budget": 900,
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
    """运行流水线（确定性编排）。

    说明：novel-outline / novel-characters / novel-art / novel-script / novel-staging
    的「内容生成」需要 LLM，本服务器只做确定性编排——把上游产物（outline.json 等）
    喂给各 skill 的 seed / validate / render，并跑可选的 出图 / 视频 / 漂移检测。
    因此大纲（outline.json）必须由调用方提供（前端「上传 outline.json」或 AI 技能产出），
    服务器不再尝试自动生成（旧的 --input 已被 skill 移除）。

    所有步骤均使用列表式 subprocess（不走 shell），跨平台（Windows cmd.exe 也能跑），
    stdout 重定向用 out_file 参数捕获写入，替代原 shell 的 `>` / `| Out-File`。
    """
    import subprocess
    # 绑定本 worker 线程的 job_id：老函数（validate/seed/报告/重试镜头等）没显式传
    # job_id 时，run_checked 会从这里取，取消信号才能覆盖全部子进程。
    _set_current_job(job_id)

    output_path = Path(output_dir).resolve()
    output_path.mkdir(parents=True, exist_ok=True)
    for sub in ("outline", "characters", "art", "script", "staging"):
        (output_path / sub).mkdir(parents=True, exist_ok=True)

    novel_file = output_path / "input.txt"
    # 续跑且文件已存在时跳过重写：novel_text 为空，重写只会覆盖为空串且无意义，
    # 还会触碰可能被外部进程（如 sandbox-center 句柄泄漏）锁死的路径导致续跑秒退。
    if novel_text or not (resume and novel_file.exists()):
        novel_file.write_text(novel_text or "", encoding="utf-8")

    env = os.environ.copy()
    # 门控日志落到本任务目录，多个任务同时跑时不再混进项目根的 .gates.jsonl。
    env["SHUOHAO_GATE_LOG_DIR"] = str(output_path)

    # ── agnes key 解析：配置优先，环境变量回退；支持多 key 随机分配 + 密文存储 ──
    # 1) 收集配置中的 key（单个 agnes_api_key 或列表 agnes_api_keys，支持 enc: 密文）
    raw_sources = []
    if cfg.get("agnes_api_keys"):
        raw_sources += [str(x) for x in cfg["agnes_api_keys"]]
    if cfg.get("agnes_api_key"):
        raw_sources.append(str(cfg["agnes_api_key"]))
    # 2) 逐个解密/校验，过滤占位符
    resolved = []
    for r in raw_sources:
        k = resolve_key(r)
        if k and k not in PLACEHOLDER_KEYS:
            resolved.append(k)
    # 3) 配置优先：配置里只要有一个可用 key，就忽略环境变量；否则回退到 AGNES_API_KEY
    if not resolved:
        env_val = os.environ.get("AGNES_API_KEY", "") or ""
        if env_val and env_val not in PLACEHOLDER_KEYS:
            resolved.append(env_val)
    # ── 对话模型（LLM）：大纲 / 角色设定 / 剧本 / 补拍裁剪等所有内容生成都走它 ──
    # 用的是 config/models.json 的 llm_profile，与图片/视频同一套 profile + 多 key 池机制。
    llm_spec = _llm_spec()
    has_agnes = bool(llm_spec)
    # character-refs 等子脚本（⑥圣经卡/十视图）直连 apihub.agnes-ai.com，必须拿
    # 「agnes 官方 profile」的 key。绝不能用 llm_spec["pool"]：默认对话模型已切到本机
    # 8787 免 Key 网关（free-llm-gateway），其池里是占位串 "local"，注入后官方 API 会回
    # HTTP 401 Invalid token —— 表现为 ⑥gen-* 全部失败、face-front 报「还没有锚点」、
    # 十视图补跑空转十几分钟，而前端只看到被截断的「HTTP 40」，极难定位。
    agnes_pool = resolve_profile_keys("agnes")
    if not agnes_pool:
        # credentials.json 没配 agnes 时，回退 config.json / 环境变量里解析出的 key
        agnes_pool = KeyPool(resolved)
    if bool(agnes_pool):
        env["AGNES_API_KEY"] = agnes_pool.pick()

    # ── 图片/视频 profile 的多 key 池（用于 ③b / ⑨，按 config/models.json 的默认 profile 随机取 key）──
    models_cfg = load_models()
    _defaults = models_cfg.get("defaults", {}) or {}
    img_profile = _defaults.get("image_profile", "agnes")
    vid_profile = _defaults.get("video_profile", "agnes")
    # 故障转移链：默认 profile 在前，其余「支持该类型且真的能调用」的模型在后。
    # 主 profile 超时/503/排队时，provider_gen 会按此顺序自动切到下一个模型继续。
    img_chain = get_fallback_chain("image", models_cfg)
    vid_chain = get_fallback_chain("video", models_cfg)
    # 只把真正可用的备用模型传下去：上游日志不再刷「跳过 xxx（无可用 key）」，
    # 故障转移链里究竟剩几个、是哪几个，一眼可见。
    img_fb = ",".join([p for p in img_chain
                       if p and p != img_profile and profile_usable(p, "image", models_cfg)])
    vid_fb = ",".join([p for p in vid_chain
                       if p and p != vid_profile and profile_usable(p, "video", models_cfg)])
    # 可用性按「链上是否有可调用的 provider」判定，兼容免 key 的本地网关。
    has_img = profile_usable(img_profile, "image", models_cfg) or bool(img_fb)
    has_vid = profile_usable(vid_profile, "video", models_cfg) or bool(vid_fb)

    _proxy = effective_proxy(cfg)   # 代理探不通就直接连，避免子进程卡到超时
    if _proxy:
        env["HTTPS_PROXY"] = _proxy
        env["HTTP_PROXY"] = _proxy

    # provider_gen.py（③b场景道具 / ⑨视频）解密 credentials.json 依赖该环境变量，
    # 必须显式注入子进程，否则它拿不到主密钥 → 解不出 key → 报「profile 无可用 key」。
    _mk = get_master_key()
    if _mk:
        env[MASTER_KEY_ENV] = _mk

    steps = []
    errors = []      # 致命：缺大纲 / 剧本完全失败 —— 只有这些才判任务失败
    warnings = []    # 非致命：单角色卡失败、某集出图缺失、某段视频超时 —— 任务算成功但要提醒

    def _notify():
        if progress_callback:
            # 给尚无时间字段的步骤补上完成时刻（run() 包裹的子进程步骤已带 started_at/finished_at，
            # 这里只覆盖判断型 / LLM 填充等同步步骤，使其不再显示前端 new Date() 的实时时间）
            for _s in steps:
                if "ts" not in _s and "started_at" not in _s and "finished_at" not in _s:
                    _s["ts"] = time.strftime("%Y-%m-%d %H:%M:%S")
            # 深拷贝：以前 list(steps) 只是浅拷贝，内层步骤 dict 仍被 worker 与
            # /api/jobs 的 GET 线程共享，会读到「status 已翻、其它字段没补」的撕裂状态，
            # _save_job 里的 json.dumps 也可能撞上 dictionary changed size。
            progress_callback(copy.deepcopy(steps))

    def _is_cancelled():
        """看门狗/用户取消信号：读内存中的 job 对象，避免只改磁盘 JSON 而 worker 看不见。"""
        try:
            with jobs_lock:
                j = jobs.get(job_id)
                return bool(j and j.get("_cancel"))
        except Exception:
            return False

    def run(name, args, out_file=None, strict=True, timeout=300, cwd=None):
        """执行一步：args 为列表（不走 shell）。
        out_file 非空时把 stdout 捕获写入该文件（替代 shell 的 `>` 重定向）。
        cwd 缺省为项目根；报告渲染等需要以产出目录为 cwd（图相对路径才对）时传入覆盖。
        strict=False 时非 0 退出记为 warn 且不计入 errors（用于 checkup / chunk 等）。

        停止机制：①每步开始前检查 _cancel，已被取消则跳过该步；②用 Popen 替代 run，
        把子进程句柄挂到 job["_proc"]，看门狗判卡死时可 terminate 正在卡住的进程，
        而不是只改状态、留着 worker 继续跑（旧行为）。"""
        if _is_cancelled():
            steps.append({"name": name, "status": "cancelled",
                          "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                          "finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                          "stderr": "任务已取消，跳过该步骤"})
            if progress_callback:
                progress_callback(copy.deepcopy(steps))
            return None
        steps.append({"name": name, "status": "running",
                      "started_at": time.strftime("%Y-%m-%d %H:%M:%S")})
        try:
            # run_checked：启动前查取消、句柄登记到全局表、运行期间每 0.3s 查取消，
            # 命中即杀整个进程树。旧版这里用裸 Popen + communicate(timeout)，
            # 用户点停止后只能干等本步超时/自然结束。
            r = run_checked(job_id, args, timeout=timeout,
                            cwd=cwd or str(PROJECT_ROOT), env=env)
            stdout, stderr = r.stdout, r.stderr
            ok = r.returncode == 0
            steps[-1]["status"] = "ok" if ok else ("warn" if not strict else "fail")
            steps[-1]["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            steps[-1]["stdout"] = (stdout or "")[:2000]
            steps[-1]["stderr"] = (stderr or "")[:2000]
            if progress_callback:
                progress_callback(copy.deepcopy(steps))
            if not ok and strict:
                errors.append(f"{name}: {(stderr or stdout or '')[:500]}")
                return None
            if out_file and stdout:
                Path(out_file).parent.mkdir(parents=True, exist_ok=True)
                Path(out_file).write_text(stdout, encoding="utf-8")
            return stdout
        except subprocess.TimeoutExpired:
            # run_checked 已杀掉进程树，这里只补状态
            steps[-1]["status"] = "timeout"
            steps[-1]["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            steps[-1]["stderr"] = f"超过 {timeout}s 未结束，已中止"
            if progress_callback:
                progress_callback(copy.deepcopy(steps))
            if strict:
                errors.append(f"{name}: 超时（{timeout}s）")
            return None
        except _PipelineCancelled:
            steps[-1]["status"] = "cancelled"
            steps[-1]["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            steps[-1]["stderr"] = "任务已取消"
            if progress_callback:
                progress_callback(copy.deepcopy(steps))
            raise
        except Exception as e:
            steps[-1]["status"] = "error"
            steps[-1]["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            if progress_callback:
                progress_callback(copy.deepcopy(steps))
            if strict:
                errors.append(f"{name}: {str(e)[:500]}")
            return None

    NODE = "node"
    look = cfg.get("default_look", "xianxia-cinematic")
    genre = cfg.get("default_genre", "仙侠古风")
    # 【增强①】题材×画风自动推荐：根据题材类型自动选择匹配的画风预设
    # 来源：《AIGC角色资产卡提取专家》规范附录「各题材‑画风映射词库」
    _GENRE_LOOK_MAP = {
        "仙侠古风": "xianxia-cinematic",
        "武侠": "wuxia",
        "古装": "xianxia-cinematic",
        "玄幻": "xianxia-cinematic",
        "都市复仇": "realistic-cinematic",
        "现代悬疑": "realistic-cinematic",
        "甜宠恋爱": "anime",
        "年代怀旧": "vintage",
        "末世": "realistic-cinematic",
        "无限流": "anime",
        "民国谍战": "vintage",
        "克苏鲁": "realistic-cinematic",
        "赛博奇幻": "cyberpunk",
        "都市职场": "realistic-cinematic",
        "二次元": "anime",
        "轻小说": "anime",
        "港风": "vintage",
    }
    if genre in _GENRE_LOOK_MAP:
        recommended = _GENRE_LOOK_MAP[genre]
        # 仅当用户未手动指定 look 时才自动推荐
        if cfg.get("default_look") == "xianxia-cinematic" and genre != "仙侠古风":
            look = recommended
            steps.append({"name": f"⑥画风推荐({genre}→{look})", "status": "ok"})
            _notify()
    episodes_n = int(cfg.get("default_episodes", 5) or 5)
    seg_duration = int(cfg.get("default_duration_seconds", 10) or 10)

    # ① outline：必须由调用方提供（AI 技能产出 / 前端上传）
    outline_file = output_path / "outline" / "outline.json"
    if outline_data:
        try:
            parsed = json.loads(outline_data) if isinstance(outline_data, str) else outline_data
            # 单集时长以新建任务页填的秒数为唯一口径，写回大纲 params。
            # 否则 ④seed（读 minutesPerEpisode×60）、④LLM（读 secondsPerEpisode）、
            # ⑤站位 / ⑦分镜（读 targetSeconds）会各算各的，秒数对不上。
            if isinstance(parsed, dict):
                _ep_sec = _episode_seconds(cfg, parsed)
                _p = parsed.get("params")
                if not isinstance(_p, dict):
                    _p = {}
                    parsed["params"] = _p
                _p["secondsPerEpisode"] = _ep_sec
                _p["minutesPerEpisode"] = round(_ep_sec / 60, 6)
            outline_file.write_text(json.dumps(parsed, ensure_ascii=False, indent=2), encoding="utf-8")
            steps.append({"name": "①大纲(上传)", "status": "running"})
            _notify()
            run("①大纲校验", [NODE, str(SKILLS_DIR / "novel-outline" / "scripts" / "novel-outline.mjs"), "checkup", str(outline_file)], strict=False)
            steps[-1]["status"] = "ok"
            _notify()
            ep = (parsed.get("params") or {}).get("episodes")
            if isinstance(ep, int) and ep > 0:
                episodes_n = ep
        except Exception as e:
            steps.append({"name": "①大纲", "status": "fail", "stderr": str(e)[:300]})
            _notify()
            errors.append("①大纲: outline.json 解析失败 - " + str(e)[:300])
            return {"steps": steps, "errors": errors, "warnings": warnings,
                    "output_dir": str(output_path)}
    elif outline_file.exists():
        steps.append({"name": "①大纲(沿用)", "status": "ok"})
        _notify()
        try:
            ep = (json.loads(outline_file.read_text(encoding="utf-8")).get("params") or {}).get("episodes")
            if isinstance(ep, int) and ep > 0:
                episodes_n = ep
        except Exception:
            pass
    else:
        if novel_text.strip():
            run("①切分章节", [NODE, str(SKILLS_DIR / "novel-outline" / "scripts" / "novel-outline.mjs"), "chunk", str(novel_file), str(output_path / "volumes")], strict=False)
            # 尝试用 agnes API 生成大纲
            if has_agnes:
                outline_gen, outline_err = _generate_outline_agnes(novel_text, cfg, outline_file, llm_spec)
                if outline_gen:
                    steps.append({"name": "①大纲(AGNES生成)", "status": "ok"})
                    _notify()
                else:
                    errors.append(f"①大纲: AGNES 生成大纲失败 — {outline_err or '未知错误'}")
            else:
                errors.append("①大纲: 未提供 outline.json，且未配置 AGNES API Key，无法自动生成。"
                              "请先在「上传 outline.json」处上传由 AI 生成的大纲，或在配置页配置 AGNES Key。")
        else:
            errors.append("①大纲: 未提供小说原文或 outline.json，无法开始")
        if errors:
            return {"steps": steps, "errors": errors, "warnings": warnings,
                    "output_dir": str(output_path)}

    # ①b 世界观设定锚（story bible）：从大纲 params.genre + 当前 look 推导一次，
    # 之后 ②角色档案 / ⑥圣经卡 / ⑦分镜 全部注入同一份，避免各环节各写一套约束。
    try:
        _ol_bible = json.loads(outline_file.read_text(encoding="utf-8"))
    except Exception:
        _ol_bible = {}
    _genre_bible = ((_ol_bible.get("params") or {}).get("genre")
                    or cfg.get("genre") or "仙侠古风")
    bible = build_bible(genre=_genre_bible, look=cfg.get("look") or look)
    steps.append({"name": f"①设定锚({bible['genre']}→{bible['profile']})", "status": "ok",
                  "stdout": f"服制规范 {len(bible['costume_rules'])} 条 / 禁项 {len(bible['forbidden'])} 条"})
    _notify()

    # ⓪ 三端编排一致性自检：.ps1 / .sh / webapp 的参数与步骤是否漂移。
    # 之所以放在最前面，是因为历史事故几乎都是「改了一处忘另两处」：
    # .sh 没有 --resolution 静默丢参数、.sh 没有 ⑪ 合集永不生成、新开关只在 webapp 生效。
    # 静态比对成本 0.2 秒，比事后从成片倒推便宜得多。
    try:
        _cp = run_checked(_current_job_id(),
                          [sys.executable, str(SCRIPTS_DIR / "check_parity.py"), "--json"],
                          timeout=60, cwd=str(PROJECT_ROOT))
        _cprep = json.loads(_cp.stdout or "{}")
        _cpi = _cprep.get("issues") or []
        if _cpi:
            _msg = "；".join(i.get("msg", "") for i in _cpi[:6])
            steps.append({"name": "⓪编排自检", "status": "warn",
                          "stderr": f"三端漂移 {len(_cpi)} 处：{_msg}"})
            warnings.append(f"⓪编排自检: 三端漂移 {len(_cpi)} 处（{_msg}）")
        else:
            steps.append({"name": "⓪编排自检", "status": "ok",
                          "stdout": "三端参数无漂移，①~⑪ 步骤齐全"})
    except Exception as e:
        steps.append({"name": "⓪编排自检", "status": "warn",
                      "stderr": f"自检未执行（{str(e)[:120]}）"})
    _notify()

    # ── 向导阶段门（stage gating）────────────────────────────────────
    # 六步向导：project(①)→script(④)→assets(②③⑥)→storyboard(⑤⑦)→generate(⑧⑨)→assembly(⑩⑪)。
    # stage_plan 未提供时所有门全开 = 原全量流水线（100% 向后兼容）。
    # 提供时只跑列表内阶段；各阶段产物落同一 output_dir，配合 resume 断点续跑/回退重跑。
    _WIZARD_ALIASES = {
        "project":    [],
        "script":     ["script"],
        "assets":     ["characters", "art", "assets_chars"],
        "storyboard": ["storyboard_pre", "storyboard"],
        "generate":   ["keyframes", "videos"],
        "assembly":   ["qc", "concat", "finalize"],
    }

    def _stage_on(key):
        plan = cfg.get("stage_plan")
        if not plan:
            return True
        keys = set()
        for _s in plan:
            keys.add(_s)
            keys.update(_WIZARD_ALIASES.get(_s, []))
        return key in keys

    def _stage_requested(key):
        """本次 stage_plan 是否「明确点名」要重跑该门控阶段。

        六步向导阶段运行会强制 resume=True（沿用既有产物），但 resume 的
        「文件已存在就跳过」语义会把用户点名要重跑的阶段一并吃掉
        （实测：点『⑤⑦ 分镜』→ ⑦分镜被『沿用』跳过，等于没重跑）。
        因此 resume 的三处跳过判断都要排除被点名的阶段：
          断点续跑（兜底重启 / 显式 resume）→ 照旧跳过；
          阶段重跑（stage_plan 点名）→ 强制重做该阶段产物。
        """
        return bool(cfg.get("stage_plan")) and _stage_on(key)

    def _stage_skip(label, key):
        steps.append({"name": f"{label}(阶段跳过)", "status": "skip",
                      "stderr": f"本次运行 stage_plan 不含 {key}，该段产物未重做（沿用目录已有文件）"})
        _notify()

    # 门控所需产物路径统一定义（各区域内部有同名赋值，等价无害）：
    # 后续区域（⑤⑦⑧⑨⑩⑪）引用这些变量，对应阶段被跳过时才不会 NameError。
    cast_file = output_path / "characters" / "cast.json"
    art_file = output_path / "art" / "art.json"
    script_file = output_path / "script" / "script.json"
    staging_file = output_path / "staging" / "staging.json"
    cast_dir = output_path / "cast"
    board_file = output_path / "storyboard" / "board.json"
    # 大纲数组规范化挪到门控之前：script/assets 单独开时 outline 也必须已修好（幂等）
    _normalize_outline(outline_file)
    if _stage_on("characters"):
        # ② characters：seed 直接产出 cast.json 骨架（完整填充需 LLM，见 novel-characters 技能）
        # 先纠正大纲里被模型输出成字符串的数组字段（如 characters[].from），避免 seed 崩溃
        _normalize_outline(outline_file)
        cast_file = output_path / "characters" / "cast.json"
        run("②角色", [NODE, str(SKILLS_DIR / "novel-characters" / "scripts" / "novel-characters.mjs"), "seed", str(outline_file)], out_file=str(cast_file))
        # ②b 角色档案 LLM 填充：seed 只写 seedNote，persona.identity/appearance 全空。
        # 不补这一步，⑥intake 只能靠名字瞎猜（死士首领被画成现代刺客），⑦分镜的 look 也是空串。
        # 先在列表里挂一个 running 步骤，覆盖整个 LLM 填充期，
        # 否则填充期间没有 step 处于 running，前端会一直显示「启动中…」
        _fill_step = {"name": "②角色档案(LLM填充)", "status": "running",
                      "started_at": time.strftime("%Y-%m-%d %H:%M:%S")}
        steps.append(_fill_step)
        _notify()
        try:
            _n_fill, _fill_note = _fill_cast_persona(cast_file, outline_file, bible, cfg, llm_spec,
                                                     steps, _notify, should_stop=_is_cancelled)
            _fill_step["status"] = "ok" if _n_fill else "warn"
            _fill_step["stdout"] = _fill_note
        except _PipelineCancelled as _pc:
            _fill_step["status"] = "cancelled"
            _fill_step["stderr"] = str(_pc)
            _fill_step["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            _notify()
            raise
        except Exception as e:
            _fill_step["status"] = "warn"
            _fill_step["stderr"] = str(e)[:200]
        _fill_step["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _notify()
    else:
        _stage_skip("②角色", "characters")

    if _stage_on("art"):
        # ③ art：seed 直接产出 art.json 骨架
        art_file = output_path / "art" / "art.json"
        run("③美术", [NODE, str(SKILLS_DIR / "novel-art" / "scripts" / "novel-art.mjs"), "seed", str(outline_file)], out_file=str(art_file))
        # ③a 美术设定 LLM 填充：seed 只给场景名，summary/lighting/image.prompt 全空；
        # 不补这一步，③b 出图会因「无提示词」静默跳过（步骤还显示 ok），场景图 0 张。
        # 先挂 running 步骤覆盖整个 LLM 填充期（否则期间前端显示「启动中…」）
        _fill_step = {"name": "③美术设定(LLM填充)", "status": "running",
                      "started_at": time.strftime("%Y-%m-%d %H:%M:%S")}
        steps.append(_fill_step)
        _notify()
        try:
            _n_art, _art_note = _fill_art_scenes(art_file, outline_file, bible, cfg, llm_spec,
                                                steps, _notify, should_stop=_is_cancelled)
            _fill_step["status"] = "ok" if _n_art else "warn"
            _fill_step["stdout"] = _art_note
        except _PipelineCancelled as _pc:
            _fill_step["status"] = "cancelled"
            _fill_step["stderr"] = str(_pc)
            _fill_step["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            _notify()
            raise
        except Exception as e:
            _fill_step["status"] = "warn"
            _fill_step["stderr"] = str(e)[:200]
        _fill_step["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _notify()

        # ③b 场景/道具出图（按配置的图像 profile 多 key 随机；默认 agnes）
        if has_img and not cfg.get("skip_scene_props", False):
            # 每张图 agnes 约 50~60s，排队/SSL 抖动还会重试；旧版沿用 run() 默认 300s，
            # 4 张场景图必然被打满 → 子进程被 kill、只落盘前 2 张，后面报「(缺图)」。
            # 按待出图数量动态给超时（每张 150s + 下限 600s），避免无谓中断。
            _want_pre = 0
            try:
                _art_pre = json.loads(art_file.read_text(encoding="utf-8"))
                for _s in (_art_pre.get("scenes") or []) + (_art_pre.get("props") or []):
                    if ((_s.get("image") or {}).get("prompt") or "").strip():
                        _want_pre += 1
            except Exception:
                _want_pre = 0
            _img_timeout = max(600, _want_pre * 150)
            _b_step_idx = len(steps)
            run("③b场景道具", [sys.executable, str(SCRIPTS_DIR / "provider_gen.py"), "image",
                                "--profile", img_profile, "--art", str(art_file),
                                "--outdir", str(output_path / "scene-props"),
                                "--fallback-profiles", img_fb],
                timeout=_img_timeout)
            # 静默跳过检测：provider_gen 遇到空提示词只写 stderr、退出码仍是 0，
            # 不检查就会出现「步骤 ok、实际 0 张图」的假成功（实测踩过）。
            try:
                _art_now = json.loads(art_file.read_text(encoding="utf-8"))
                _want = sum(1 for s in (_art_now.get("scenes") or [])
                            if ((s.get("image") or {}).get("prompt") or "").strip())
                _want += sum(1 for s in (_art_now.get("props") or [])
                             if ((s.get("image") or {}).get("prompt") or "").strip())
                _got = len(list((output_path / "scene-props").glob("*.png"))) \
                    if (output_path / "scene-props").exists() else 0
                if _want and _got < _want:
                    # 把 ③b 子进程里记录的真实失败原因透传出来。以前只写
                    # 「出图接口失败或提示词为空」，把 429 配额耗尽 / 401 凭据失效 /
                    # 400 工作流占位符全埋了 —— 用户看到 ✗ 却完全不知道该修哪里。
                    _b_err = ""
                    for _s in steps[_b_step_idx:]:
                        if _s.get("name") == "③b场景道具":
                            _b_err = ((_s.get("stderr") or "") + "\n" + (_s.get("stdout") or "")).strip()
                            break
                    _brief = _b_err.replace("\n", " | ")
                    if len(_brief) > 900:
                        _brief = _brief[:900] + "…"
                    _hint = _diagnose_img_failure(_b_err)
                    steps.append({"name": "③b场景道具(缺图)", "status": "warn",
                                  "stderr": (f"应出 {_want} 张，实出 {_got} 张。\n"
                                             f"【原因】{_brief or '（子进程未输出错误）'}\n"
                                             f"【怎么处理】{_hint}")})
                    _notify()
            except Exception:
                pass

            # 场景图双写到 frames/scenes/<场景名>.png。
            # provider_gen 只写 scene-props/（按 id 命名 S01.png），而下游都在找 frames/scenes/：
            # scripts/gen_frames_v3.py、agnes_keyframes.py（--scenes）与报告页的图引用路径各不相同，
            # 结果就是「美术出了图，谁也没用上」。这里统一落一份，两条链都能拿到。
            # 文件名要按 novel-art / novel-storyboard 的 slug() 同规则清洗：实测场景名
            # 「青阳城上空/失衡虚空」带斜杠，直接当文件名会让 copyfile 抛 FileNotFoundError，
            # 且整批循环当场中断——第四张及之后的场景图全丢，美术页就少一张图。
            try:
                import re as _re
                import shutil as _sh
                _art_copy = json.loads(art_file.read_text(encoding="utf-8"))
                _scenes_out = output_path / "frames" / "scenes"
                _scenes_out.mkdir(parents=True, exist_ok=True)
                _copied = 0
                for _sc in _art_copy.get("scenes") or []:
                    _id = str(_sc.get("id") or "").strip()
                    _nm = str(_sc.get("name") or _id).strip()
                    if not _id or not _nm:
                        continue
                    _safe = _re.sub(r'[\s/\\:*?"<>|·]+', '-', _nm).strip('-') or _id
                    try:
                        for _src in ((output_path / "scene-props" / f"{_id}.png"),
                                     (output_path / "scene-props" / f"{_nm}.png"),
                                     (output_path / "scene-props" / f"{_safe}.png")):
                            if _src.exists():
                                _sh.copyfile(_src, _scenes_out / f"{_safe}.png")
                                _copied += 1
                                break
                    except OSError as _e:
                        # 单张失败不能拖累其余场景
                        steps.append({"name": "③c场景图归位", "status": "warn",
                                      "stderr": f"{_nm}: {str(_e)[:120]}"})
                        _notify()
                if _copied:
                    steps.append({"name": "③c场景图归位", "status": "ok",
                                  "stdout": f"已同步 {_copied} 张场景图到 frames/scenes/（供关键帧与报告引用）"})
                    _notify()
            except Exception as e:
                steps.append({"name": "③c场景图归位", "status": "warn", "stderr": str(e)[:160]})
                _notify()

    else:
        _stage_skip("③美术", "art")
    if _stage_on("script"):
        # ④ script：seed 直接产出 script.json 骨架，再用 agnes LLM 填充完整 scenes/beats
        script_file = output_path / "script" / "script.json"
        run("④剧本", [NODE, str(SKILLS_DIR / "novel-script" / "scripts" / "novel-script.mjs"), "seed", str(outline_file), "--eps", f"1-{episodes_n}"], out_file=str(script_file))
        if has_agnes and script_file.exists():
            # 先挂 running 步骤，覆盖整个逐集 LLM 填充期（否则 10 分钟填充期间
            # 没有 step 处于 running，前端会一直显示「启动中…」，但实际 LLM 在反复调用）
            _fill_step = {"name": "④剧本(LLM填充)", "status": "running",
                          "started_at": time.strftime("%Y-%m-%d %H:%M:%S")}
            steps.append(_fill_step)
            _notify()
            try:
                script_gen, script_err = _generate_script_agnes(outline_file, script_file, cfg, llm_spec,
                                                                should_stop=_is_cancelled)
            except _PipelineCancelled as _pc:
                _fill_step["status"] = "cancelled"
                _fill_step["stderr"] = str(_pc)
                _fill_step["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                _notify()
                raise
            if script_gen:
                # 先把「说话人不在本场」「缺 hookBeat 认领」这类可确定性修的质量门本地对齐掉
                try:
                    _init_script = json.loads(Path(script_file).read_text(encoding="utf-8"))
                    if _fix_script_gates(_init_script, outline_file, art_file):
                        Path(script_file).write_text(
                            json.dumps(_init_script, ensure_ascii=False, indent=2), encoding="utf-8")
                except Exception:
                    pass
                if script_err:
                    # 逐集生成下，个别集失败只 warn 不判失败（其余集已正常产出）
                    steps.append({"name": "④剧本(部分集用骨架)", "status": "warn",
                                  "stderr": str(script_err)[:300]})
                _fill_step["status"] = "ok"
                _notify()
                # 时长闭环：④的 LLM 产出长度波动很大（实测同一份输入在 75s~157s 之间跳），
                # 单靠提示词里的节拍下限治不了——把 validate 实测出的差额喂回去定向补拍 / 裁剪。
                for attempt in range(3):
                    ok_v, val_txt = _script_validate(script_file, SKILLS_DIR, outline_file, art_file)
                    if ok_v:
                        break
                    under = _parse_shortfall(val_txt)
                    over = _parse_overrun(val_txt)
                    if under:
                        fixed, note = _extend_script_agnes(script_file, under, cfg, llm_spec)
                        label = "补拍"
                    elif over:
                        fixed, note = _trim_script_agnes(script_file, over, cfg, llm_spec)
                        label = "裁剪"
                    else:
                        break  # 不是时长问题，交给下面的正式校验记录
                    if not fixed:
                        steps.append({"name": f"④剧本{label}(第{attempt + 1}轮)",
                                      "status": "warn", "stderr": str(note)[:300]})
                        _notify()
                        break
                    # 增删节拍后，hookBeat 与说话人名单可能失效，再对齐一次
                    try:
                        _s1 = json.loads(Path(script_file).read_text(encoding="utf-8"))
                        if _fix_script_gates(_s1, outline_file, art_file):
                            Path(script_file).write_text(
                                json.dumps(_s1, ensure_ascii=False, indent=2), encoding="utf-8")
                    except Exception:
                        pass
                    steps.append({"name": f"④剧本{label}(第{attempt + 1}轮)", "status": "ok",
                                  "stdout": str(note)[:300]})
                    _notify()
                # 重新校验填充（含补拍）后的剧本
                _validate_cmd = [NODE, str(SKILLS_DIR / "novel-script" / "scripts" / "novel-script.mjs"), "validate", str(script_file)]
                if Path(outline_file).exists():
                    _validate_cmd += ["--outline", str(outline_file)]
                if Path(art_file).exists():
                    _validate_cmd += ["--art", str(art_file)]
                run("④剧本校验", _validate_cmd, strict=False)
            else:
                _fill_step["status"] = "warn"
                _fill_step["stderr"] = f"LLM 填充失败 — {script_err or '未知错误'}，使用骨架继续"
                _notify()
                errors.append(f"④剧本: LLM 填充失败 — {script_err or '未知错误'}，使用骨架继续")

    else:
        _stage_skip("④剧本", "script")
    if _stage_on("storyboard_pre"):
        # ⑤ staging：seed 产出 staging.json 骨架。
        # 若已存在且含用户手动摆位，则跳过重新生成以保留编辑（除非 force_restage 强制重建）。
        staging_file = output_path / "staging" / "staging.json"
        if ((resume and not _stage_requested("storyboard_pre") and staging_file.exists())
                or (staging_file.exists() and _staging_has_manual_placements(staging_file)
                    and not cfg.get("force_restage"))):
            steps.append({"name": "⑤站位", "status": "skip",
                          "stderr": "检测到手动摆位，跳过重新生成以保留编辑（开启 force_restage 可强制重建）"})
            _notify()
        else:
            run("⑤站位", [NODE, str(SKILLS_DIR / "novel-staging" / "scripts" / "novel-staging.mjs"), "seed", str(script_file), "--art", str(art_file), "--outline", str(outline_file)], out_file=str(staging_file))

    else:
        _stage_skip("⑤站位", "storyboard_pre")
    if _stage_on("assets_chars"):
        # ⑥ character-refs 十视图圣经卡（需要 agnes key）
        cast_dir = output_path / "cast"
        if has_agnes:
            cast_dir.mkdir(parents=True, exist_ok=True)
            try:
                cast_data = json.loads(cast_file.read_text(encoding="utf-8"))
                for ch in cast_data.get("characters", []):
                    char_name = ch.get("name") or ch.get("id") or "角色"
                    # 重启续跑：该角色十视图拼贴已完成（ten-view.v1.png 存在即拼贴成功）则跳过整段，
                    # 避免重做出图 —— Agnes 常 503，重跑既耗时又易再次中断
                    # 阶段重跑（六步向导点名 assets）时不跳过：用户明确要重出角色卡
                    if (resume and not _stage_requested("assets_chars")
                            and (cast_dir / char_name / "default" / "ten-view.v1.png").exists()):
                        steps.append({"name": f"⑥ten-view-{char_name}", "status": "skip",
                                      "stdout": "已完成（重启续跑跳过）"})
                        _notify()
                        continue
                    intake_file = cast_dir / f"{char_name}-intake.json"
                    # 群体角色（「宗门众弟子」「黑衣人群」）：十视图对一群人没有意义，
                    # 硬按单人画会得到「一个穿弟子服的年轻人」，与分镜里的「一群弟子」对不上。
                    # 策略：intake 改写为群体描述 + 只出 front-full 群像，跳过十视图（省 15 张图）。
                    is_group = bool(ch.get("isGroup")) or _looks_group_char(char_name)

                    # 造型设定优先级：用户权威设定 > 本次已有的 intake > LLM 推断。
                    # 必须保留这个顺序——LLM 会凭空造配饰，一旦覆盖就再也回不到设定。
                    #
                    # 【名字稳定化】LLM 每次跑给同一个角色起的名可能不同（死士统领 / 死士首领 /
                    # 夺念死士），按文件名精确查会让手写设定静默失效 → 造型漂移。
                    # 改走 cast_anchor 五级解析（精确名 → 别名表 → 文件内 aliases → characterId →
                    # 核心词相似），命中非精确级时自动把「本次名 → 权威文件」写进 _aliases.json。
                    intake = None
                    try:
                        _spec_file, _spec, _spec_why = _resolve_cast_spec(
                            CAST_INTAKES_DIR, char_name, ch.get("id"))
                    except Exception as e:
                        _spec_file, _spec, _spec_why = None, None, ""
                        steps.append({"name": f"⑥设定-{char_name}", "status": "warn",
                                      "stderr": f"权威设定解析异常（{str(e)[:120]}），回退到 LLM 推断"})
                        _notify()
                    if _spec_file is not None:
                        try:
                            if isinstance(_spec, dict) and any(
                                    k in _spec for k in ("identity", "outfit", "outfits", "layers")):
                                # 手写的设定同样过一遍规范化，避免格式细节导致校验失败
                                intake = _normalize_intake(_spec)
                                steps.append({"name": f"⑥设定-{char_name}", "status": "ok",
                                              "stdout": f"采用 config/cast-intakes/{_spec_file.name}"
                                                        f"（{_spec_why}）"})
                                _notify()
                        except Exception as e:
                            steps.append({"name": f"⑥设定-{char_name}", "status": "warn",
                                          "stderr": f"读取权威设定失败（{e}），回退到 LLM 推断"})
                            _notify()
                    if intake is None and intake_file.exists():
                        try:
                            intake = _normalize_intake(
                                json.loads(intake_file.read_text(encoding="utf-8")))
                        except Exception:
                            intake = None
                    if intake is None:
                        # 用 LLM 从角色基本信息生成 intake（identity/face/hair/outfit），
                        # 注入世界观设定锚：否则模型按"刺客"的现代刻板印象编出露肩皮靴（死士首领事故）
                        intake = _gen_intake_agnes(ch, char_name, look, cfg, llm_spec, bible=bible)
                    if not intake:
                        warnings.append(f"⑥圣经卡-{char_name}: LLM 生成 intake 失败，已跳过该角色的出图")
                        continue
                    intake["name"] = char_name
                    if is_group:
                        # 群体角色：把单人描述改写成「一群同款装束的人」，并打标供下游识别。
                        intake["group"] = True
                        _id_block = intake.get("identity")
                        if isinstance(_id_block, dict):
                            _id_en = str(_id_block.get("en") or "").strip()
                            _id_tx = str(_id_block.get("text") or "").strip()
                            # 旧文案写的是 "identically dressed ... same hairstyle"，等于主动要求
                            # 模型把同一张脸复制 7 份（用户实测 front-full.v2.png 一眼假）。
                            # 现在：服制必须统一，但每个人的脸/年龄/发型/身材必须不同。
                            _stale = any(k in _id_en.lower() for k in
                                         ("identically dressed", "same hairstyle", "no single hero"))
                            if "group of" not in _id_en.lower() or _stale:
                                _id_block["en"] = (
                                    f"a disciplined group of 6 to 8 members of the same unit "
                                    f"({_id_en or char_name}), standing shoulder to shoulder, "
                                    f"wearing the IDENTICAL sect uniform and color palette, "
                                    f"but every member is a clearly DIFFERENT individual: distinct "
                                    f"face shapes and facial features, different ages from early "
                                    f"twenties to late forties, different hairstyles and hair "
                                    f"lengths, different heights and builds. Absolutely NO cloned "
                                    f"or repeated faces, NO copy-pasted identical person, "
                                    f"NO single hero figure in focus")
                            if "群" not in _id_tx or _stale:
                                _id_block["text"] = (
                                    f"同一支队伍中 6-8 名成员并列而立（{_id_tx or char_name}），"
                                    f"同款服制、同色系，但每人面貌、年龄、发型、高矮胖瘦各不相同，"
                                    f"严禁同一张脸复制多份，画面不以某一人为主角")
                        steps.append({"name": f"⑥群体-{char_name}", "status": "ok",
                                      "stdout": "识别为群体角色：出群像、跳过十视图（对一群人生成表情九宫格无意义）"})
                        _notify()
                    # 服化道闸门：拦现代/西式元素（无袖紧身、系带皮靴、拉链、战术装备…）
                    try:
                        _c_ok, _c_note = _repair_intake_costume(intake, bible, cfg, llm_spec, char_name)
                        if _c_note:
                            steps.append({"name": f"⑥服化道校验-{char_name}",
                                          "status": "ok" if _c_ok else "warn", "stdout": _c_note})
                            _notify()
                    except Exception as e:
                        steps.append({"name": f"⑥服化道校验-{char_name}", "status": "warn",
                                      "stderr": str(e)[:160]})
                        _notify()
                    _strip_cjk_from_en(intake)  # 兜底：清掉英文穿搭字段残留的中日韩字符，避免⑥圣经卡 new 校验失败→asset.json 缺失
                    # 清中文会把「本来就是纯中文的 en」清成空串 → new 报「outfit.bottom 缺英文」
                    # → 不写 asset.json → 后面 gen / 十视图 / 补跑全部 ENOENT
                    # （执法长老 7 连 warn 的根因）。清空之后必须立刻补英文兜底，顺序不能反。
                    _ensure_en_text(intake)
                    intake_file.write_text(json.dumps(intake, ensure_ascii=False, indent=2), encoding="utf-8")
                    env["AGNES_API_KEY"] = agnes_pool.pick()
                    run(f"⑥圣经卡-{char_name}", [NODE, str(SKILLS_DIR / "character-refs" / "scripts" / "character-refs.mjs"), "new", str(intake_file), "--out", str(cast_dir), "--look", look], strict=False)
                    # 出图：先生成锚点+第二档（front-full/face-front/side-full/back-full），
                    # 十视图圣经卡依赖锚点，必须在锚点就绪后再出，否则会报“还没有锚点”。
                    # 出图逐视图分步跑：一次 gen 出 4 张时，任一视图卡住（或 agnes 排队重试）
                    # 就会把整步拖到超时，且进度完全不可见。拆开后每步一张图、独立超时预算。
                    mjs = str(SKILLS_DIR / "character-refs" / "scripts" / "character-refs.mjs")
                    asset_path = str(cast_dir / char_name / "asset.json")
                    # side-full / back-full 只用于角色卡页面的「转身展示」那一排图，
                    # 分镜与视频都不消费它们（ten-view 只依赖 front-full + face-front）。
                    # 默认跳过省 2 次出图；需要时在 config.json 设 character_full_turn_views: true。
                    # 用本次任务的配置快照（cfg）而不是重新读盘：既省一次 IO，
                    # 也避免「运行途中改了 config.json → 同批次角色表现不一致」。
                    turn_views = ("side-full", "back-full") if cfg.get("character_full_turn_views") else ()
                    for view in ("front-full", "face-front", *turn_views):
                        env["AGNES_API_KEY"] = agnes_pool.pick()
                        run(f"⑥gen-{char_name}({view})", [NODE, mjs, "gen", asset_path, view],
                            strict=False, timeout=900)
                    env["AGNES_API_KEY"] = agnes_pool.pick()
                    # 十视图参考图模式透传给 character-refs（TEN_VIEW_REFS 环境变量优先于 skill 自己的配置）
                    env["TEN_VIEW_REFS"] = str(cfg.get("ten_view_refs") or "both")
                    # 十视图走「成功逻辑版」gen-studio（分格生成+代码拼贴+锚图驱动；右区六格统一正面只换表情）。
                    # 出图引擎跟随当前 image_profile（前端选的）：--profile 透传给 studio_tenview.py，
                    # 它按 profile 走对应 API（agnes / ark 火山 / openai / comfyui_local），成功逻辑引擎无关。
                    # 旧版为单图一次性生成（gen ten-view）；若 gen-studio 不可用（缺 studio_tenview.py
                    # 或该 profile 无 key），自动回退旧的 gen ten-view。
                    _studio_tv = SKILLS_DIR / "character-refs" / "scripts" / "studio_tenview.py"
                    # 该 image_profile 是否有可用 key（comfyui 无需 key）
                    _img_ok = bool(agnes_pool) or img_profile == "comfyui_local" or bool(os.environ.get("AGNES_API_KEY"))
                    if is_group:
                        # 群体角色：不画十视图（对某一个人的六种表情对群体无意义，还会白烧 15 张图）。
                        # 改为生成 N 个面貌各异的成员定妆图，再**合成成单张**带编号 contact sheet
                        # （mob-sheet.v1.png）——参考图有硬上限（Qwen 工作流最多 3 张/镜头），
                        # 群演只占 1 张额度；差异靠 sheet 编号 + 关键帧按镜头哈希指定「本镜第 k 张脸为主」。
                        _gen_mob_members(cast_dir, char_name, asset_path, mjs, agnes_pool, env, run, cfg, steps, _notify)
                        steps.append({"name": f"⑥ten-view-{char_name}", "status": "skip",
                                      "stdout": "群体角色不需要十视图：改用单张成员表 mob-sheet 作参考图（仅占 1 张额度）"})
                        _notify()
                    elif _studio_tv.exists() and _img_ok:
                        # 仍保留 agnes key 兜底（studio_tenview.py 回退 agnes 时需要）
                        env["AGNES_API_KEY"] = agnes_pool.pick()
                        run(f"⑥ten-view-{char_name}", [NODE, mjs, "gen-studio", asset_path,
                                                        "--profile", img_profile],
                            strict=False, timeout=2400)
                    else:
                        # 回退：直接 gen ten-view（让模型一次生成完整十视图，预算给到 1800s）
                        run(f"⑥ten-view-{char_name}", [NODE, mjs, "gen", asset_path, "ten-view"],
                            strict=False, timeout=1800)
                    env.pop("TEN_VIEW_REFS", None)
                    # ⑥ 失败补跑：agnes 偶发 503（image queue is full），gen 内部重试耗尽仍可能缺图。
                    # 检测本角色必需视图是否齐全，缺失则退避后补跑。
                    # 【重要】ten-view 的补跑必须走 gen-studio（分格生成：只补缺失格 → 重新拼贴），
                    # 绝不能用旧 gen ten-view（模型一次画整张卡）覆盖 —— 实测（c0601fc2/执法长老）：
                    # expr4 缺格 → 拼贴跳过 → 补跑用 gen ten-view 画了两遍整张卡，扭头背面/红脸/换人全出来。
                    # 另：旧逻辑 for 循环 + if 会把 ten-view 补跑跑两遍（v1/v2 双版本），已合并为一次。
                    # 群体角色只要求 front-full（群像），不追十视图，否则会陷入永远补不齐的补跑循环。
                    _req_views = ["front-full", "face-front"] if is_group else \
                        ["front-full", "face-front", "ten-view"]
                    _missing = [v for v in _req_views
                                if not (cast_dir / char_name / "default" / f"{v}.v1.png").exists()]
                    if _missing:
                        env["AGNES_API_KEY"] = agnes_pool.pick()
                        time.sleep(30)
                        # 先补 front-full / face-front（锚点与参照，studio 拼贴依赖它们）
                        for _v in ("front-full", "face-front"):
                            if _v in _missing:
                                run(f"⑥补跑-{char_name}({_v})", [NODE, mjs, "gen", asset_path, _v],
                                    strict=False, timeout=900)
                        if "ten-view" in _missing or "face-front" in _missing:
                            env["AGNES_API_KEY"] = agnes_pool.pick()
                            env["TEN_VIEW_REFS"] = str(cfg.get("ten_view_refs") or "both")
                            time.sleep(20)
                            if _studio_tv.exists() and _img_ok:
                                # gen-studio 不带 --force：已有格全部 skip，只画缺失格，最后重拼成卡
                                run(f"⑥补跑-{char_name}(ten-view·studio)", [NODE, mjs, "gen-studio", asset_path,
                                    "--profile", img_profile], strict=False, timeout=2400)
                            else:
                                # studio 不可用才退回旧单图生成（只跑一次）
                                run(f"⑥补跑-{char_name}(ten-view)", [NODE, mjs, "gen", asset_path, "ten-view"],
                                    strict=False, timeout=1800)
                            env.pop("TEN_VIEW_REFS", None)
            except Exception as e:
                steps.append({"name": "⑥圣经卡", "status": "skip", "stderr": str(e)[:200]})
                _notify()

    else:
        _stage_skip("⑥圣经卡", "assets_chars")
    if _stage_on("storyboard"):
        # ⑦ storyboard：seed 直接产出 board.json；若已生成圣经卡则注入 --char-refs
        board_file = output_path / "storyboard" / "board.json"
        sb_args = [NODE, str(SKILLS_DIR / "novel-storyboard" / "scripts" / "novel-storyboard.mjs"), "seed", str(script_file), "--staging", str(staging_file), "--aspect", "16:9", "--eps", f"1-{episodes_n}", "--outline", str(outline_file), "--art", str(art_file), "--cast", str(cast_file)]
        if cast_dir.exists():
            sb_args += ["--char-refs", str(cast_dir)]
        if resume and not _stage_requested("storyboard") and board_file.exists():
            steps.append({"name": "⑦分镜(沿用)", "status": "skip",
                          "stdout": "board.json 已存在（重启续跑跳过）"})
            _notify()
        else:
            run("⑦分镜", sb_args, out_file=str(board_file))
            # ⑦ 切镜：把 seed 骨架交给 LLM 切成 segments/cuts，再确定性构造 h3Prompt 并跑 validate 闭环
            _generate_storyboard_agnes(str(script_file), str(outline_file), str(cast_file), str(art_file),
                                       str(board_file), cfg, llm_spec, steps, _notify, seg_duration=seg_duration,
                                       bible=bible)

    else:
        _stage_skip("⑦分镜", "storyboard")
    if _stage_on("keyframes"):
        # ⑨关键帧（图片）：独立于视频，skip_video 也生成（分镜参考图，非成片）
        if has_agnes:
            _generate_keyframes(str(board_file), cast_dir, output_path / "scene-props",
                                output_path / "frames", cfg, agnes_pool, env, steps, _notify, job_id=job_id)
            _render_run_reports(output_path, steps, tag="⑧报告·补渲染（关键帧后）", env=env, job_id=job_id)

    else:
        _stage_skip("⑧关键帧", "keyframes")
    # ⑧ report：分镜 + 角色 + 美术 + 站位四份报告（cwd=run 目录，图相对路径才对）
    _render_run_reports(output_path, steps, tag="⑧报告", env=env, job_id=job_id)

    if _stage_on("videos"):
        # ⑨ 视频生成（按配置的视频 profile 多 key 随机；默认 agnes）
        # 抽出为独立函数，供全量重跑与「单集重跑」共用
        if has_vid:
            generate_videos_for_board(str(board_file), output_path / "frames", str(script_file),
                                      cast_dir, cfg, vid_profile, env, steps, _notify,
                                      vid_fb=vid_fb, only_eps=None, job_id=job_id)
            # 关键帧/视频落地后补渲染全部报告，把「未生成」占位换成真图
            if (output_path / "frames").exists() and any((output_path / "frames").glob("*/*.png")):
                _render_run_reports(output_path, steps, tag="⑧报告·补渲染（出图后）", env=env, job_id=job_id)

    else:
        _stage_skip("⑨视频", "videos")
    if _stage_on("concat"):
        # ⑪ 合集视频：把每集的 segment 视频拼成一条完整 mp4（frames/episodes/E0x.mp4 + 播放页）
        _check_cancelled(job_id or _current_job_id(), "⑪合集视频")
        if has_vid:
            concatenate_episode_videos(str(board_file), output_path / "frames", cfg, steps, _notify)

    else:
        _stage_skip("⑪合集", "concat")
    if _stage_on("qc"):
        _check_cancelled(job_id or _current_job_id(), "⑩漂移检测")
        # ⑩ 漂移检测：复用「多模型配置中心」的 vision_profile（默认回退 llm_profile → agnes）。
        # 不再硬绑 agnes——可在配置中心「模型选择」里把漂移检测单独指定到任意 OpenAI 兼容视觉模型。
        # 本函数内没有现成的 frames 变量，
        # 之前误用 frames_dir（那是 generate_videos_for_board 的入参名）→ 走到这里必 NameError。
        frames = output_path / "frames"
        vision_spec = _vision_spec()
        if vision_spec and not cfg.get("skip_drift_qc", False) and (frames / "seedance-manifest.json").exists():
            # 帧→角色真映射在 frames/E*/manifest.json（{key:{file,characters}}）；
            # seedance-manifest.json 是段级附件清单（列表），传给 scan 永远查不到
            # → 旧行为退化为「每帧×全部角色」比对，60 帧能烧出 360 次 vision 调用（这就是 300s 看门狗超时的根因）。
            qc_manifest = {}
            total_checks = 0  # 按「帧×角色」实际比对组累加，不靠双键数 //2（键名==file 时会减半）
            for _mf in sorted(frames.glob("E*/manifest.json")):
                try:
                    with open(_mf, "r", encoding="utf-8") as _f:
                        _m = json.load(_f)
                    if not isinstance(_m, dict):
                        continue
                    for _k, _v in _m.items():
                        if isinstance(_v, dict) and _v.get("characters"):
                            _chars = list(_v["characters"])
                            total_checks += len(_chars)
                            _fname = str(_v.get("file") or f"{_k}.png")
                            qc_manifest[_fname] = _chars
                            qc_manifest[str(_k)] = _chars  # 带扩展名/不带扩展名双键，scan 两种查找都命中
                except Exception:
                    pass
            qc_manifest_path = frames / "qc-manifest.json"
            if qc_manifest:
                with open(qc_manifest_path, "w", encoding="utf-8") as _f:
                    json.dump(qc_manifest, _f, ensure_ascii=False, indent=1)
                qc_args = [NODE, str(SKILLS_DIR / "character-qc" / "scripts" / "character-qc.mjs"), "scan", str(frames),
                           "--manifest", str(qc_manifest_path), "--manifest-only",
                           "--out", str(output_path / "qc-results.json")]
            else:  # 旧 run 没有分集 manifest：退回旧参数（全角色比对），但有动态超时兜底
                qc_args = [NODE, str(SKILLS_DIR / "character-qc" / "scripts" / "character-qc.mjs"), "scan", str(frames),
                           "--manifest", str(frames / "seedance-manifest.json"),
                           "--out", str(output_path / "qc-results.json")]
                total_checks = 0
            if cast_dir.exists():
                qc_args += ["--char-refs", str(cast_dir)]
            # 串行 vision 比对每组 15~60s，固定 300s 看门狗必杀 → 按任务规模动态算超时。
            drift_conc = max(1, int(cfg.get("drift_qc_concurrency", 3)))
            per_check = max(10, int(cfg.get("drift_qc_per_check_timeout", 60)))
            drift_timeout = int(cfg.get("drift_qc_timeout") or max(900, (total_checks or 40) * per_check // drift_conc + 300))
            qc_args += ["--concurrency", str(drift_conc)]
            # 接通 vision 后端：走 vision_profile（默认 agnes-2.5-flash，可在配置中心改）。
            # backends.mjs 只认 CQ_* 环境变量；drift_qc_api_base/model 仍可作单任务覆盖。
            env["CQ_API_BASE"] = str(cfg.get("drift_qc_api_base") or _vision_chat_base(vision_spec))
            env["CQ_API_MODEL"] = str(cfg.get("drift_qc_model") or vision_spec["model_id"])
            env["CQ_API_KEY"] = vision_spec["pool"].pick()
            run("⑩漂移检测", qc_args, timeout=drift_timeout)
            steps[-1]["stdout"] = (steps[-1].get("stdout") or "") + f"\n（后端 {vision_spec['name']} / 超时预算 {drift_timeout}s：{total_checks or '?'} 组比对 ÷ 并发 {drift_conc} × {per_check}s/组 + 冗余）"
            run("⑩QC报告", [NODE, str(SKILLS_DIR / "character-qc" / "scripts" / "character-qc.mjs"), "report", str(output_path / "qc-results.json"), "--out", str(output_path / "qc-report.html")])

    else:
        _stage_skip("⑩漂移检测", "qc")
    if _stage_on("finalize"):
        # ⑫ 成片(finalize)：TTS 配音 + 字幕烧录 + 音轨混流 → 有声成片。
        # 放在所有视觉步骤之后；无 TTS 引擎时自动降级为「仅字幕烧录」静默成片。
        _fin_args = [sys.executable, str(SCRIPTS_DIR / "finalize.py"),
                     "--board", str(board_file), "--script", str(script_file),
                     "--frames", str(output_path / "frames"),
                     "--out", str(output_path / "final"),
                     "--tts", str(cfg.get("tts_engine") or "edge-tts")]
        if cfg.get("tts_voice"):
            _fin_args += ["--voice", str(cfg.get("tts_voice"))]
        if cfg.get("tts_key"):
            _fin_args += ["--tts-key", str(cfg.get("tts_key"))]
        if cfg.get("skip_finalize_audio"):
            _fin_args += ["--no-audio"]
        _eps_dir = output_path / "frames" / "episodes"
        _have_eps = list(_eps_dir.glob("E*.mp4")) if _eps_dir.exists() else []
        if has_vid and _have_eps:
            run("⑫成片(finalize)", _fin_args, timeout=1800)
            if (output_path / "final").exists() and any((output_path / "final").glob("*.mp4")):
                steps.append({"name": "⑫成片", "status": "ok",
                              "stdout": "已生成带字幕/配音的成品到 final/（详见 final/final.log）"})
                _notify()
            else:
                steps.append({"name": "⑫成片(finalize)", "status": "warn",
                              "stderr": "finalize.py 未产出 mp4（可能 TTS/字幕均不可用，已降级跳过音频）"})
                _notify()
        else:
            steps.append({"name": "⑫成片(finalize)", "status": "skip",
                          "stderr": "没有可用的合集视频（需先跑 ⑨视频 + ⑪合集），跳过 finalize"})
            _notify()
    else:
        _stage_skip("⑫成片", "finalize")
    # 把「非致命但需要人看」的步骤统一汇总成 warnings：
    # 前端以前只显示「完成/失败」，warn 步骤要展开长列表才能发现，等于没有。
    _seen = set(warnings)
    for _st in steps:
        if _st.get("status") in ("warn", "timeout", "fail"):
            _n = _st.get("name", "")
            if _n and _n not in _seen:
                _seen.add(_n)
                warnings.append(f"{_n}: 未完全成功（{_st.get('status')}），详见步骤输出")

    return {
        "steps": steps,
        "errors": errors,
        "warnings": warnings,
        "output_dir": str(output_path),
        "output_path": str(output_path),
    }

# ── 缩略图工具（画廊/批量为关键帧、场景、道具生成 400px webp 缩略图）────

def _scan_thumb_items(out_dir, subdir, kind):
    """扫描 <out_dir>/<subdir> 下的 *_thumb.webp，返回画廊条目（缩略图+原图路径）。"""
    from urllib.parse import quote
    items = []
    d = os.path.join(out_dir, subdir)
    if not os.path.isdir(d):
        return items
    for fn in sorted(os.listdir(d)):
        if not fn.endswith("_thumb.webp"):
            continue
        base = fn[:-len("_thumb.webp")]
        full = os.path.join(d, base + ".png")
        if not os.path.exists(full):
            continue
        rel_thumb = os.path.relpath(os.path.join(d, fn), PROJECT_ROOT).replace("\\", "/")
        rel_full = os.path.relpath(full, PROJECT_ROOT).replace("\\", "/")
        items.append({
            "kind": kind,
            "name": base,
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
    ('regex', '^/api/job/([^/]+)/keyframes$', '_h_get_job_keyframes'),
    ('regex', '^/api/job/([^/]+)/scenes$', '_h_get_job_scenes'),
    ('regex', '^/api/job/([^/]+)/props$', '_h_get_job_props'),
    ('regex', '^/api/output/(.+)$', '_h_get_output'),
]

# POST 路由（顺序与原 if 链一致，正则路由按顺序匹配）
_POST_ROUTES = [
    ('multipart', '/api/upload/docx', '_h_post_upload_docx'),
    ('exact', '/api/regen-episode', '_h_post_regen_episode'),
    ('exact', '/api/config', '_h_post_config'),
    ('exact', '/api/models/default', '_h_post_model_default'),
    ('exact', '/api/models/failover', '_h_post_failover'),
    ('exact', '/api/models/profile', '_h_post_model_profile'),
    ('exact', '/api/models/master-key', '_h_post_master_key'),
    ('exact', '/api/models/credentials', '_h_post_credentials'),
    ('exact', '/api/models/credentials/batch', '_h_post_credentials_batch'),
    ('exact', '/api/models/credentials/test', '_h_post_credentials_test'),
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
            for name, raw in creds.items():
                if isinstance(raw, str):
                    raw = [raw]
                if not isinstance(raw, list):
                    raw = []
                # 过滤占位符，只展示真实 key
                real = [r for r in raw if resolve_key(r) not in PLACEHOLDER_KEYS]
                out[name] = {
                    "count": len(real),
                    "masked": [mask_key(resolve_key(r)) for r in real],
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
                            "thumb": "/api/output/" + quote(rel_thumb),
                            "full": "/api/output/" + quote(rel_full),
                        })
        self._send_json({"items": items, "has_frames": os.path.isdir(frames)})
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
        if model_type in ("image", "video", "llm", "vision") and profile_name:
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
        for t in ("llm", "image", "video"):
            key = "%s_order" % t
            if key in data:
                raw = data[key]
                if not isinstance(raw, list):
                    raw = []
                sup = set(n for n, p in profiles.items()
                          if isinstance(p, dict) and p.get(t))
                fo[key] = [n for n in raw if n in valid and n in sup]
        save_models(cfg)
        self._send_json({"ok": True, "failover": fo})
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
        if action == "clear":
            raw = []
        elif action == "delete" and isinstance(index, int):
            if 0 <= index < len(raw):
                raw = raw[:index] + raw[index + 1:]
            else:
                self._send_json({"error": "index 越界"}, 400)
                return
        elif api_key:
            if not master:
                self._send_json({"error": "未配置主密钥 SHUOHAO_MASTER_KEY，无法加密保存（密钥将以明文形式被拒绝）"}, 400)
                return
            enc = encrypt_secret(api_key, master)
            if isinstance(index, int) and 0 <= index < len(raw):
                raw[index] = enc
            else:
                raw.append(enc)
        else:
            self._send_json({"error": "Missing key or valid action"}, 400)
            return
        creds[profile_name] = raw
        save_creds(creds)
        self._send_json({"ok": True, "count": len(raw), "masked": [mask_key(resolve_key(r)) for r in raw]})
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
        key_val = (data.get("key") or "").strip()
        if not profile_name or not key_val:
            self._send_json({"error": "Missing profile or key"}, 400)
            return
        cfg = load_models()
        profiles = cfg.get("profiles", {})
        if profile_name not in profiles:
            self._send_json({"error": "Profile not found"}, 404)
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
        creds[profile_name] = raw
        save_creds(creds)
        self._send_json({"ok": True, "count": len(raw), "masked": [mask_key(resolve_key(r)) for r in raw]})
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
            try:
                f.unlink()
            except OSError:
                pass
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
        failed = JOBDB.get_failed_tasks(jid, action="keyframe_gen") if JOBDB.ok else []
        if not failed:
            self._send_json({"ok": True, "retried": 0, "msg": "没有失败的关键帧镜头"})
            return
        out_dir = job.get("output_dir") or (
            str(PROJECT_ROOT / job["output_rel"]) if job.get("output_rel") else "")
        board = os.path.join(out_dir, "storyboard", "board.json")
        cast = os.path.join(out_dir, "cast")
        scenes = os.path.join(out_dir, "scene-props")
        if not os.path.exists(board):
            self._send_json({"error": "找不到 board.json，无法重试"}, 400)
            return
        # shot_key 形如 E01-01-c1 → 按集分组，cut 参数 = E01-01:1
        by_ep = {}
        for t in failed:
            sk = t.get("shot_key") or ""
            seg_part, _, idx_part = sk.rpartition("-c")
            if not seg_part or not idx_part.isdigit():
                continue
            try:
                ep = int(seg_part.split("-")[0].lstrip("E"))
            except Exception:
                continue
            by_ep.setdefault(ep, []).append("%s:%s" % (seg_part, idx_part))
        if not by_ep:
            self._send_json({"ok": True, "retried": 0, "msg": "无有效失败镜头 key"})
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
        self._send_json({"ok": True, "retried": n_total,
                         "msg": "已启动重跑 %d 个失败镜头" % n_total})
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
        # 合并请求参数
        for k in ["default_episodes", "default_duration", "default_episode_seconds",
                   "default_genre",
                   "default_look", "default_resolution", "default_duration_seconds",
                   "skip_scene_props", "skip_video_generation", "skip_drift_qc",
                   "force_restage", "video_grade", "episode_grade"]:
            if k in data:
                cfg[k] = data[k]
        if stage_plan:
            cfg["stage_plan"] = stage_plan
            # 阶段运行必须续跑模式：沿用 outline/cast/board 等既有产物，只重跑目标阶段
            resume = True
        else:
            cfg.pop("stage_plan", None)  # config.json 里就算有也别影响全量跑
            resume = bool(data.get("resume"))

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
                    jobs[jid] = job
                    _save_job(jid, job)
        if conflict_msg:
            self._send_json({"error": conflict_msg, "conflict": True}, 409)
            return

        # 异步执行
        def run_job():
            def cb(steps):
                with jobs_lock:
                    if jid not in jobs:
                        return
                    job["steps"] = steps
                    job["last_update"] = time.time()
                    _save_job(jid, job)
            try:
                result = run_pipeline(novel_text, output_dir, cfg, outline_data, progress_callback=cb, resume=resume, job_id=jid)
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
            except Exception as e:
                import traceback as _tb
                _tb_text = "".join(_tb.format_exception(type(e), e, e.__traceback__))
                # 堆栈写进本任务自己的目录，全局日志只留一行索引：
                # 多任务同时异常时不再把所有堆栈交错混进同一个文件。
                _log_pipeline_error(jid, output_dir, _tb_text)
                with jobs_lock:
                    if jid not in jobs:
                        return
                    if job.get("_cancel") or isinstance(e, _PipelineCancelled):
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
        output_path = Path(output_dir).resolve()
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
                    if job.get("_cancel"):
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
                    if job.get("_cancel"):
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
            if job:
                # worker 仍活着就必须走取消分支，不能按「已结束」删掉内存记录：
                # 状态可能已被上一次停止写成 cancelled，但 ⑨ 视频循环仍在跑；
                # 一旦 pop，worker 的 _is_cancelled() 永远读不到取消标记。
                if job.get("status") == "running" or _job_worker_alive(job):
                    job["status"] = "cancelled"
                    job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    # 一次性杀掉该 job 所有在册子进程树（⑨视频/关键帧/报告等），
                    # 不再只 terminate 单个 _proc —— 那正是停止后视频继续生成的原因。
                    _cancel_job_runtime(jid, job)
                    _save_job(jid, job)
                    self._send_json({"ok": True, "id": jid, "action": "cancelled"})
                    return
                # 已完成/失败的任务直接删除：JobStore.pop 会从唯一数据源
                # jobs.db 删行；再清掉历史 .json 备份，避免两份数据重新分叉。
                jobs.pop(jid, None)
                _delete_job_record(jid)
                # 删主任务后，把它的分步/续跑子任务提升，避免出现指向空父的孤儿
                promoted = _reparent_children(jid)
                self._send_json({"ok": True, "id": jid, "action": "deleted",
                                 "promoted": promoted})
            else:
                self._send_json({"error": "任务不存在"}, 404)
        return

    def _h_delete_regen_episode(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        # ── 单集重跑：用当前 staging.json 重切该集分镜 + 只重出该集视频（不碰 ①–⑤）──
        return self._handle_regen_episode(data)

    def _h_delete_jobs(self, ctx):
        path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m
        # 批量删除 / 清空
        body = data if isinstance(data, dict) else {}
        ids = body.get("ids") or []
        clear_all = bool(body.get("clear_all", False))
        deleted, cancelled, skipped_running = 0, 0, 0
        deleted_ids = set()
        with jobs_lock:
            targets = list(jobs.keys()) if clear_all else ids
            for jid in targets:
                job = jobs.get(jid)
                if not job:
                    continue
                if job.get("status") == "running" or _job_worker_alive(job):
                    if clear_all:
                        # 清空只清理已结束的任务；运行中任务正在产出宝贵的中间产物，
                        # 绝不允许「清空列表」这种「顺手清理」动作把正在跑的任务整个杀掉
                        # （这正是此前「我没取消任务，后面却整段被跳过」的根因：点了清空，
                        # 后端对运行中任务执行了 _cancel，导致剩余步骤全部 skipped）。
                        # 运行中任务保留在列表里继续跑；用户若真要停，用明确的「⏹ 停止」按钮。
                        skipped_running += 1
                        continue
                    # 显式按 id 删除一个运行中任务 = 用户明确的停止意图 → 标记取消。
                    # 【不要 pop】worker 的 _is_cancelled() 靠 jobs[jid]["_cancel"] 感知取消；
                    # 旧版 pop 掉之后取消信号失效，后台会把剩余步骤全部跑完（状态却是已取消）。
                    job["status"] = "cancelled"
                    job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    _cancel_job_runtime(jid, job)
                    _save_job(jid, job)
                    cancelled += 1
                    continue
                else:
                    jobs.pop(jid, None)       # 从 jobs.db 删除
                    _delete_job_record(jid)   # 清历史 .json 备份
                    deleted_ids.add(jid)
                    deleted += 1
            # 循环结束后统一整理父子：只针对「父已删、子仍在」的关系。
            # 放在循环里会导致父子同时被删时把已删记录提升成幽灵主任务。
            promoted = 0
            for jid in deleted_ids:
                promoted += _reparent_children(jid, exclude=deleted_ids)
        self._send_json({"ok": True, "deleted": deleted, "cancelled": cancelled,
                         "skipped_running": skipped_running, "promoted": promoted})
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

    # 单实例锁在模块导入时已取得（早于 JobDB 初始化），这里只检查。
    if _SERVER_SINGLETON is None:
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
