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

# ── 路径 ──────────────────────────────────────────────
HERE = Path(__file__).parent.resolve()
PROJECT_ROOT = HERE.parent
SKILLS_DIR = PROJECT_ROOT / "skills"
NODE = "node"
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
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
CONFIG_FILE = HERE / "config.json"
MODELS_FILE = HERE.parent / "config" / "models.json"
# 角色权威造型设定目录：config/cast-intakes/<角色名>.json
# LLM 会自动编造配饰（实测给沈砚加了「银色项圈」，而设定是无颈坠），
# 对必须严控一致性的角色，在这里放手写 intake，流水线会优先采用、不再交给 LLM 推断。
CAST_INTAKES_DIR = HERE.parent / "config" / "cast-intakes"
CREDENTIALS_FILE = HERE / "credentials.json"
MASTER_KEY_FILE = HERE / "master_key.json"

# 任务级隔离原语：原子写 / 跨进程独占锁 / 服务单实例锁。
# server.py 既可能被 `python webapp/server.py` 启动，也可能被 Electron 以
# 其它 cwd 拉起；显式把自身目录挂进 sys.path，保证 runlock 一定可导入。
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from runlock import (  # noqa: E402
    atomic_write_text, atomic_write_json, ExclusiveLock, try_singleton_lock,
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
JOBS_DIR = HERE / ".jobs"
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
_config_lock = threading.RLock()        # config/models/credentials/master_key 的读改写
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


def _clear_active_procs(job_id):
    """任务收尾：清掉已退出子进程的句柄，避免重启后新旧两路进程混在同一集合。"""
    if not job_id:
        return
    with _ACTIVE_PROCS_LOCK:
        s = _ACTIVE_PROCS.get(job_id)
        if s:
            for p in list(s):
                try:
                    if p.poll() is not None:
                        s.discard(p)
                except Exception:
                    s.discard(p)
            if not s:
                _ACTIVE_PROCS.pop(job_id, None)


def _job_gate_log_dir(job_id):
    """从任务记录取它的产出目录，供子脚本把 .gates.jsonl 写到各自 run 里。

    只读 _cache 的单次 get（CPython dict 原子操作，不需要 jobs_lock）：
    run_checked 可能在已经持有 jobs_lock 的调用栈里被间接触发，这里再取锁会自锁。
    """
    if not job_id:
        return ""
    try:
        j = jobs._cache.get(job_id)
    except Exception:
        return ""
    if not j:
        return ""
    d = j.get("output_dir") or ""
    if not d and j.get("output_rel"):
        d = str(PROJECT_ROOT / j["output_rel"])
    return d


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
PLACEHOLDER_KEYS = {"", "test", "sk-test123", "fal-test"}
MASTER_KEY_ENV = "SHUOHAO_MASTER_KEY"


def get_master_key():
    """获取主密钥：优先读 master_key.json 文件，其次回退环境变量 SHUOHAO_MASTER_KEY。"""
    if MASTER_KEY_FILE.exists():
        try:
            d = json.loads(MASTER_KEY_FILE.read_text(encoding="utf-8"))
            k = (d.get("master_key") or "").strip()
            if k:
                return k
        except Exception:
            pass
    return os.environ.get(MASTER_KEY_ENV, "") or ""


def _agnes_keymaterial(master: str, salt: bytes, length: int) -> bytes:
    """由主密钥派生指定长度的密钥流（SHA-256 计数器模式）。"""
    out = b""
    i = 0
    while len(out) < length:
        out += hashlib.sha256(master.encode("utf-8") + salt + i.to_bytes(4, "big")).digest()
        i += 1
    return out[:length]


def encrypt_secret(plaintext: str, master: str) -> str:
    """把明文 key 加密为 enc:<base64> 形式，可安全写入配置文件。"""
    salt = os.urandom(16)
    data = plaintext.encode("utf-8")
    ks = _agnes_keymaterial(master, salt, len(data))
    ct = bytes(a ^ b for a, b in zip(data, ks))
    return "enc:" + base64.b64encode(salt + ct).decode("ascii")


def decrypt_secret(token: str, master: str) -> str:
    blob = base64.b64decode(token[4:])
    salt, ct = blob[:16], blob[16:]
    ks = _agnes_keymaterial(master, salt, len(ct))
    return bytes(a ^ b for a, b in zip(ct, ks)).decode("utf-8")


def resolve_key(raw):
    """解析单个 key：明文原样返回；enc: 密文用 SHUOHAO_MASTER_KEY 解密。
    主密钥缺失或解密失败返回空串（后续回退到环境变量）。"""
    if not raw:
        return ""
    if isinstance(raw, str) and raw.startswith("enc:"):
        master = get_master_key() or ""
        if not master:
            return ""
        try:
            return decrypt_secret(raw, master)
        except Exception:
            return ""
    return raw


class KeyPool:
    """多个 key 时按随机分配；单 key 直接返回；空池返回空串。"""

    def __init__(self, keys):
        self._keys = [k for k in keys if k]

    def pick(self):
        if not self._keys:
            return ""
        if len(self._keys) == 1:
            return self._keys[0]
        return random.choice(self._keys)

    def __bool__(self):
        return bool(self._keys)

    def __len__(self):
        return len(self._keys)


def mask_key(key):
    """脱敏显示：sk-aaaaaaaaaa... -> sk-aa***aa"""
    if not key:
        return ""
    if len(key) <= 8:
        return key[:2] + "***"
    return key[:6] + "***" + key[-2:]


def resolve_profile_keys(profile):
    """读取某 profile 的密钥池（支持明文或 enc: 密文，自动解密 + 过滤占位符）。
    返回 KeyPool；多 key 时每次 pick() 随机取一个。"""
    creds = load_creds()
    raw = creds.get(profile)
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return KeyPool([])
    keys = []
    for r in raw:
        k = resolve_key(r)
        if k and k not in PLACEHOLDER_KEYS:
            keys.append(k)
    return KeyPool(keys)


def load_creds_raw(profile):
    """返回某 profile 的原始 key 列表（密文或明文），供脱敏展示。"""
    creds = load_creds()
    raw = creds.get(profile)
    if isinstance(raw, str):
        return [raw]
    if isinstance(raw, list):
        return raw
    return []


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
_PROXY_PROBE_TTL = 60.0      # 探测结果缓存秒数（避免每个请求都探一次）
_proxy_probe_cache = {}       # {proxy_url: (alive: bool, checked_at: float)}


def _proxy_alive(proxy_url, ttl=_PROXY_PROBE_TTL):
    """探测代理端口是否在监听。返回 True/False；未配置代理视为 True（直连）。

    失败不会抛异常——探测本身失败时按「不可用」处理（宁可直连也不要卡死）。
    """
    if not proxy_url:
        return True
    now = time.time()
    with _config_lock:
        hit = _proxy_probe_cache.get(proxy_url)
        if hit and (now - hit[1]) < ttl:
            return hit[0]
    alive = False
    try:
        from urllib.parse import urlparse as _up
        _p = _up(proxy_url)
        _host = _p.hostname or "127.0.0.1"
        _port = _p.port or (443 if _p.scheme == "https" else 80)
        import socket as _socket
        with _socket.create_connection((_host, _port), timeout=1.5):
            alive = True
    except Exception:
        alive = False
    with _config_lock:
        _proxy_probe_cache[proxy_url] = (alive, now)
    if not alive:
        sys.stderr.write("[proxy] 代理 %s 不可达，本次请求改为直连\n" % proxy_url)
    return alive


def effective_proxy(cfg):
    """从任务配置里取可用代理：配置了但探不通 → 返回空串（直连）。"""
    p = (cfg or {}).get("https_proxy", "") if isinstance(cfg, dict) else ""
    if not p:
        return ""
    return p if _proxy_alive(p) else ""


# ── 模型配置 ──────────────────────────────────────────

def load_models():
    with _config_lock:
        if MODELS_FILE.exists():
            try:
                return json.loads(MODELS_FILE.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {"profiles": {}, "defaults": {}, "credentials": {}, "proxy": {}}


def save_models(cfg):
    with _config_lock:
        atomic_write_json(MODELS_FILE, cfg)


def load_creds():
    with _config_lock:
        if CREDENTIALS_FILE.exists():
            try:
                return json.loads(CREDENTIALS_FILE.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {}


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


def _llm_spec():
    """取当前「对话/工具调用」用的 LLM 模型配置（config/models.json 的 llm_profile）。

    与 image / video 完全同一套 profile + 多 key 池机制，只是类型换成 llm。
    返回 None 表示没有可用的 LLM（没有配 profile 或没有可用 key）。
    """
    cfg = load_models()
    defaults = cfg.get("defaults", {}) or {}
    profiles = cfg.get("profiles", {}) or {}
    name = defaults.get("llm_profile") or defaults.get("llm_model") or "agnes"
    profile = profiles.get(name)
    if not profile or not profile.get("llm"):
        # 配置里的 llm_profile 不可用（改过 profile / 不支持 llm）时，找任意带 llm 且配好了的
        for pn, p in profiles.items():
            if isinstance(p, dict) and p.get("llm") and resolve_profile_keys(pn):
                name, profile = pn, p
                break
        else:
            profile = None
    if not profile or not profile.get("llm"):
        return None
    m = profile.get("llm") or {}
    pool = resolve_profile_keys(name)
    if not pool:
        env_name = m.get("env_key") or ""
        env_val = os.environ.get(env_name, "") if env_name else ""
        if env_val and env_val not in PLACEHOLDER_KEYS:
            pool = KeyPool([env_val])
    if not pool:
        return None
    return {
        "name": name,
        "label": profile.get("label", name),
        "api_base": (profile.get("api_base") or "").rstrip("/"),
        "endpoint": "/" + (m.get("endpoint") or "chat/completions").lstrip("/"),
        "model_id": m.get("model_id") or "",
        "pool": pool,
    }


def _llm_spec_for(profile_name):
    """取指定 profile 的 LLM spec（带多 key 池）。配不上返回 None。"""
    cfg = load_models()
    profiles = cfg.get("profiles", {}) or {}
    profile = profiles.get(profile_name)
    if not profile or not profile.get("llm"):
        return None
    m = profile.get("llm") or {}
    pool = resolve_profile_keys(profile_name)
    if not pool:
        env_name = m.get("env_key") or ""
        env_val = os.environ.get(env_name, "") if env_name else ""
        if env_val and env_val not in PLACEHOLDER_KEYS:
            pool = KeyPool([env_val])
    if not pool:
        return None
    return {
        "name": profile_name,
        "label": profile.get("label", profile_name),
        "api_base": (profile.get("api_base") or "").rstrip("/"),
        "endpoint": "/" + (m.get("endpoint") or "chat/completions").lstrip("/"),
        "model_id": m.get("model_id") or "",
        "pool": pool,
    }


def _vision_spec():
    """取⑩漂移检测用的视觉大模型配置（config/models.json 的 vision_profile）。

    漂移检测 = OpenAI 兼容的 vision chat completions，复用「带 llm 能力、模型支持看图」的 profile。
    默认回退链：vision_profile → llm_profile → agnes（旧配置只有 agnes 时仍可用，向后兼容）。
    返回 None 表示该后端不可用（无 profile 或无可用 key）。
    """
    cfg = load_models()
    defaults = cfg.get("defaults", {}) or {}
    profiles = cfg.get("profiles", {}) or {}
    name = defaults.get("vision_profile") or defaults.get("llm_profile") or "agnes"
    profile = profiles.get(name)
    if not profile or not profile.get("llm"):
        # 配置里的 vision/llm_profile 不可用（改过 profile / 不支持 llm）时，找任意带 llm 且配好 key 的
        for pn, p in profiles.items():
            if isinstance(p, dict) and p.get("llm") and resolve_profile_keys(pn):
                name, profile = pn, p
                break
        else:
            profile = None
    if not profile or not profile.get("llm"):
        return None
    m = profile.get("llm") or {}
    pool = resolve_profile_keys(name)
    if not pool:
        env_name = m.get("env_key") or ""
        env_val = os.environ.get(env_name, "") if env_name else ""
        if env_val and env_val not in PLACEHOLDER_KEYS:
            pool = KeyPool([env_val])
    if not pool:
        return None
    return {
        "name": name,
        "label": profile.get("label", name),
        "api_base": (profile.get("api_base") or "").rstrip("/"),
        "endpoint": "/" + (m.get("endpoint") or "chat/completions").lstrip("/"),
        "model_id": m.get("model_id") or "",
        "pool": pool,
    }


def _vision_chat_base(spec):
    """把 profile 的 api_base + llm.endpoint 拼成 backends.mjs 期望的 OpenAI 兼容 base。

    backends.mjs 会自己追加 '/chat/completions'，所以这里要把 endpoint 末尾的
    '/chat/completions' 剥掉（agnes: …/v1；openai: …/v1；本地网关: …/v1）。
    """
    if not spec:
        return ""
    ep = (spec.get("endpoint") or "/chat/completions")
    if ep.endswith("/chat/completions"):
        ep = ep[: -len("/chat/completions")]
    return (spec.get("api_base", "").rstrip("/") + ep).rstrip("/")


def profile_usable(name, model_type, models_cfg=None):
    """判断某个 profile 在该类型上是否真的能被调用（供故障转移链过滤）。

    免 key 引擎（本机 8788/8789 媒体网关、ComfyUI）压根没有外部凭据，
    不能用「key 池非空」判定 —— 历史上 has_vid = bool(vid_pool) 全靠
    credentials.json 里的 "local" 占位串恰好没被 PLACEHOLDER_KEYS 收进去
    才侥幸为 True；一旦把 "local" 当占位符过滤，⑨视频/⑪合集会被整段跳过。
    """
    cfg = models_cfg or load_models()
    p = (cfg.get("profiles") or {}).get(name) or {}
    spec = p.get(model_type)
    if not spec:
        return False
    prov = p.get("provider") or name
    if prov in ("media-gateway", "comfyui_local"):
        return True
    if bool(resolve_profile_keys(name)):
        return True
    ek = spec.get("env_key") or ""
    ev = os.environ.get(ek, "") if ek else ""
    return bool(ev and ev not in PLACEHOLDER_KEYS)


def _diagnose_img_failure(err_text):
    """把 ③b 子进程的原始错误翻译成「该做什么」的可操作提示。

    通用根因（不针对某本小说）：出图链是「本地网关 → 云端 agnes → 本地 ComfyUI」
    三层故障转移，任何一层挂了都表现为「0 张图」。以前告警只说「接口失败或提示词为空」，
    用户无法区分是 key 过期、网关上游空了、还是 ComfyUI 没加载模型。
    """
    t = err_text or ""
    low = t.lower()
    hints = []
    if "401" in t or "unauthorized" in low:
        hints.append("云端凭据 401：在 webapp/credentials.json（或配置中心）更新 agnes 的 API key；"
                     "本机 8787/8788 网关的免 Key 链路不受影响")
    if "429" in t or "配额" in t or "配额耗尽" in t or "insufficient_quota" in low or "所有图片上游均不可用" in t:
        hints.append("本地媒体网关 429 上游配额耗尽：8788 当前没有可用图片上游（常见是只剩一个已挂的 "
                     "local-comfyui 成员），需配上游 key 或修复 local-comfyui 后重启网关；"
                     "注意网关 /v1/models 列出的模型名只是路由表，不代表真有可用上游")
    if "400" in t or "bad request" in low or "checkpoint" in low:
        hints.append("ComfyUI 400：确认 8188 已启动且在界面加载过 checkpoint；"
                     "provider_gen 现在会运行时探测真实 ckpt 名，不再用占位符")
    if "comfyui 未启动" in low or "connection refused" in low or "无法读取 checkpoint" in t:
        hints.append("本地 ComfyUI 不可达：启动 8188 并在界面加载模型，可作为前两层全挂时的兜底")
    if "无提示词" in t or "跳过" in t and "prompt" in low:
        hints.append("存在空提示词：重跑 ③美术设定补 image.prompt（大纲→③→③b 链路）")
    if not hints:
        hints.append("检查 ③b 步骤的完整 stderr；若三层出图模型全挂，优先修 agnes key 与 8788 网关上游")
    hints.append("修好后可用「单步重跑 ③b」补图，无需整本重跑（沿用同一 run 目录）")
    return "；".join(hints)


def get_fallback_chain(model_type, models_cfg=None):
    """返回该类型（llm/image/video）的模型使用顺序（profile 名列表）。

    顺序 = failover.<type>_order（若配置且非空）
           否则 [默认 profile] + 其他「支持该类型且有可用 key」的 profile。
    若 failover.enabled=false，则只返回默认 profile（不转移）。
    """
    models_cfg = models_cfg or load_models()
    defaults = models_cfg.get("defaults", {}) or {}
    fo = models_cfg.get("failover", {}) or {}
    if not fo.get("enabled", True):
        primary = defaults.get(f"{model_type}_profile")
        return [primary] if primary else []
    explicit = fo.get(f"{model_type}_order") or []
    if explicit:
        return [p for p in explicit if p]
    primary = defaults.get(f"{model_type}_profile")
    out = []
    if primary:
        out.append(primary)
    profiles = models_cfg.get("profiles", {}) or {}
    for name, p in profiles.items():
        if name == primary:
            continue
        if not isinstance(p, dict) or not p.get(model_type):
            continue
        # 需要有可用 key（credentials 或环境变量）
        pool = resolve_profile_keys(name)
        if pool:
            out.append(name)
            continue
        env_name = (p.get(model_type) or {}).get("env_key")
        env_val = os.environ.get(env_name, "") if env_name else ""
        if env_val and env_val not in PLACEHOLDER_KEYS:
            out.append(name)
    return out


def _llm_spec_chain(cfg=None):
    """LLM 故障转移用：按优先级排序的 LLM spec 列表（默认在前，其余有 key 的在后）。

    注意：cfg 参数是**任务配置**（webapp/config.json 快照，含 https_proxy 等），
    不是模型配置。故障转移链必须基于 config/models.json 的 profiles/defaults 计算，
    历史上误传任务配置 → get_fallback_chain 读到空 profiles → 链退化成只剩默认模型，
    「模型挂了自动切下一个」形同虚设（实测报错「已尝试 1 个模型」）。
    因此这里**始终**以 load_models() 为准；传入的 cfg 若含 'profiles' 才予采纳。
    """
    models_cfg = (cfg if isinstance(cfg, dict) and cfg.get("profiles") else None) or load_models()
    names = get_fallback_chain("llm", models_cfg)
    specs = []
    for n in names:
        try:
            sp = _llm_spec_for(n)
            if sp:
                specs.append(sp)
        except Exception:
            pass
    if not specs:
        d = _llm_spec()
        if d:
            specs.append(d)
    return specs


def _extract_llm_content(body_text):
    """从 chat completions 响应里取正文，兼容「推理型模型只给 reasoning_content」的情况。

    实测：本机轮询网关（8787）会自行换模型（如 google/gemma-4-31b-it 这类推理模型），
    当 max_tokens 偏小时全部预算被 reasoning_content 吃掉，message.content 为空 →
    原来的 `["message"]["content"]` 直接 KeyError，错误信息还误导成「调用失败」。
    现在按 content → reasoning_content → 报错 的顺序兜底，并在报错里点明真正原因。
    """
    try:
        data = json.loads(body_text)
    except Exception as e:
        raise RuntimeError("LLM 响应不是合法 JSON: %s" % str(e)[:120])
    try:
        msg = (data.get("choices") or [{}])[0].get("message") or {}
    except Exception:
        msg = {}
    content = msg.get("content")
    if isinstance(content, list):          # 少数网关返回 content 数组分段
        content = "".join(str(c.get("text", "")) if isinstance(c, dict) else str(c) for c in content)
    if content and str(content).strip():
        return content
    reasoning = msg.get("reasoning_content") or msg.get("reasoning") or ""
    if reasoning and str(reasoning).strip():
        # 推理内容本身也是有效文本（至少不会让流程崩），标注来源便于排查
        return str(reasoning)
    finish = ((data.get("choices") or [{}])[0] or {}).get("finish_reason") or "?"
    raise RuntimeError(
        "LLM 返回空正文（content 为空，finish_reason=%s，model=%s）"
        "——多为 max_tokens 偏小被 reasoning 占满，调大 max_tokens 或换非推理模型"
        % (finish, data.get("model") or "?"))


def _llm_chat(prompt, cfg, spec, max_tokens=8192, temperature=0.7, tries=3):
    """统一的 LLM 对话调用：大纲 / 剧本 / 角色设定 / 补拍裁剪全部走这里。

    支持故障转移：若传入的 spec（或默认 LLM）失败，会按 config/models.json 的
    failover 顺序自动切换到下一个「支持 LLM 且有可用 key」的模型继续，不干等死模型。

    超时/预算可配置（webapp/config.json）：
      llm_timeout        单次请求超时秒数（默认 180）
      llm_tries          每个模型的重试次数（默认 3）
      llm_total_budget   整条故障转移链的总预算秒数（默认 900）。
                         预算耗尽即放弃剩余模型并报错，避免「N 个模型 × 3 次 × 180s」
                         把一个步骤拖成几十分钟的假死（实测上游超时会触发这条）。
    """
    import urllib.request
    import urllib.error

    _t = (cfg or {}) if isinstance(cfg, dict) else {}
    try:
        timeout = max(10, int(_t.get("llm_timeout") or 180))
    except Exception:
        timeout = 180
    try:
        tries = max(1, min(10, int(_t.get("llm_tries") or tries)))
    except Exception:
        tries = tries or 3
    try:
        total_budget = max(timeout, int(_t.get("llm_total_budget") or 900))
    except Exception:
        total_budget = 900
    deadline = time.time() + total_budget

    # 构造故障转移链：优先用调用方指定的 spec，再追加其余可用 LLM
    if spec:
        chain = [spec]
        for s in _llm_spec_chain(cfg):
            if s.get("name") != spec.get("name"):
                chain.append(s)
    else:
        chain = _llm_spec_chain(cfg)
    if not chain:
        raise RuntimeError("未配置可用的 LLM 模型（模型配置页的「对话模型」）")

    overall_err = "未知错误"
    for sp in chain:
        # 预算耗尽：不再试后续模型（避免整链把步骤拖死）
        if time.time() > deadline:
            overall_err += " | 总预算 %ds 已耗尽，跳过后续模型" % total_budget
            sys.stderr.write("[llm] %s\n" % overall_err)
            break
        try:
            _url = sp["api_base"] + sp["endpoint"]
            _payload = json.dumps({
                "model": sp["model_id"],
                "messages": [{"role": "user", "content": prompt}],
                "max_tokens": max_tokens,
                "temperature": temperature,
            }).encode("utf-8")
            last_err = "未知错误"
            for attempt in range(tries):
                if time.time() > deadline:
                    last_err = "总预算 %ds 已耗尽" % total_budget
                    break
                api_key = sp["pool"].pick()
                req = urllib.request.Request(
                    _url, data=_payload,
                    headers={"Authorization": "Bearer " + api_key, "Content-Type": "application/json"},
                    method="POST",
                )
                try:
                    proxy = effective_proxy(cfg)
                    if proxy:
                        opener = urllib.request.build_opener(
                            urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
                        with opener.open(req, timeout=timeout) as resp:
                            body = resp.read().decode("utf-8")
                    else:
                        with urllib.request.urlopen(req, timeout=timeout) as resp:
                            body = resp.read().decode("utf-8")
                    return _extract_llm_content(body)
                except urllib.error.HTTPError as e:
                    last_err = "HTTP %s: %s" % (e.code, e.read().decode("utf-8", "replace")[:200])
                except Exception as e:
                    last_err = str(e)[:200]
                if attempt < tries - 1:
                    sys.stderr.write("[llm:%s] 第 %d 次调用失败（%s），重试中\n" % (sp.get("name"), attempt + 1, last_err))
                    _sleep = 5 * (attempt + 1)
                    if time.time() + _sleep > deadline:
                        # 退避也会超出总预算 → 不再等，直接进入下一个模型
                        last_err += "（预算不足，未再重试）"
                        break
                    time.sleep(_sleep)
            overall_err = "模型 %s: %s" % (sp.get("name"), last_err)
            sys.stderr.write("[llm] 模型 %s 连续失败，尝试故障转移下一个模型\n" % sp.get("name"))
        except Exception as e:
            overall_err = "模型 %s: %s" % (sp.get("name"), str(e)[:200])
    raise RuntimeError("LLM 调用失败（已尝试 %d 个模型）: %s" % (len(chain), overall_err))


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


def list_profiles():
    """列出所有可用 profile。"""
    cfg = load_models()
    profiles = cfg.get("profiles", {})
    defaults = cfg.get("defaults", {})
    creds = load_creds()
    result = []
    for name, p in profiles.items():
        has_img = bool(p.get("image"))
        has_vid = bool(p.get("video"))
        has_llm = bool(p.get("llm"))
        pool_img = resolve_profile_keys(name) if p.get("image") else None
        pool_vid = resolve_profile_keys(name) if p.get("video") else None
        pool_llm = resolve_profile_keys(name) if p.get("llm") else None
        env_img = (p.get("image") or {}).get("env_key")
        env_vid = (p.get("video") or {}).get("env_key")
        env_llm = (p.get("llm") or {}).get("env_key")
        img_key = bool(pool_img) or bool(env_img and os.environ.get(env_img, ""))
        vid_key = bool(pool_vid) or bool(env_vid and os.environ.get(env_vid, ""))
        llm_key = bool(pool_llm) or bool(env_llm and os.environ.get(env_llm, ""))
        # 区分 key 来源：credentials(配置文件) / env(环境变量) / none
        if img_key or vid_key or llm_key:
            if (pool_img and len(pool_img) > 0) or (pool_vid and len(pool_vid) > 0) or (pool_llm and len(pool_llm) > 0):
                key_source = "credentials"
            else:
                key_source = "env"
        else:
            key_source = "none"
        result.append({
            "name": name,
            "label": p.get("label", name),
            "tag": p.get("tag", ""),
            "api_base": p.get("api_base", ""),
            "supports_image": has_img,
            "supports_video": has_vid,
            "supports_llm": has_llm,
            "supports_vision": has_llm,  # 漂移检测走 vision chat（= llm 能力）
            "is_default_image": defaults.get("image_profile") == name,
            "is_default_video": defaults.get("video_profile") == name,
            "is_default_llm": defaults.get("llm_profile") == name,
            "is_default_vision": defaults.get("vision_profile") == name,
            "has_api_key": img_key or vid_key or llm_key,
            "key_source": key_source,
        })
    return result


def parse_docx(data):
    """解析 .docx 文件，返回纯文本内容。"""
    try:
        import io
        from docx import Document
        doc = Document(io.BytesIO(data))
        # 提取所有段落文本
        paragraphs = [p.text for p in doc.paragraphs if p.text.strip()]
        # 提取表格文本
        tables = []
        for table in doc.tables:
            for row in table.rows:
                row_text = " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
                if row_text:
                    tables.append(row_text)
        # 合并内容
        content = "\n".join(paragraphs)
        if tables:
            content += "\n\n" + "\n".join(tables)
        return {"ok": True, "content": content}
    except ImportError:
        return {"ok": False, "error": "python-docx 未安装，请运行: pip install python-docx"}
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}


def parse_docx(data):
    """解析 .docx 文件，返回纯文本内容。"""
    try:
        import io
        from docx import Document
        doc = Document(io.BytesIO(data))
        # 提取所有段落文本
        paragraphs = [p.text for p in doc.paragraphs if p.text.strip()]
        # 提取表格文本
        tables = []
        for table in doc.tables:
            for row in table.rows:
                row_text = " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
                if row_text:
                    tables.append(row_text)
        # 合并内容
        content = "\n".join(paragraphs)
        if tables:
            content += "\n\n" + "\n".join(tables)
        return {"ok": True, "content": content}
    except ImportError:
        return {"ok": False, "error": "python-docx 未安装，请运行: pip install python-docx"}
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}


def _repair_json(text):
    """修复 LLM 输出的常见 JSON 错误，并尽力从截断/损坏的输出中恢复。"""
    if not text or not text.strip():
        return None
    text = text.strip()
    # 去掉 Markdown 围栏
    text = re.sub(r'^```(?:json)?\s*', '', text)
    text = re.sub(r'\s*```$', '', text)
    # 去掉单行注释
    text = re.sub(r'//[^\n]*', '', text)
    # 去掉多行注释
    text = re.sub(r'/\*.*?\*/', '', text, flags=re.DOTALL)
    # 修复尾逗号（,} 或 ,]）
    text = re.sub(r',\s*}', '}', text)
    text = re.sub(r',\s*]', ']', text)
    # 尝试直接解析
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # 尝试提取第一个 { 或 [ 开始的 JSON 块
    for start_char, end_char in [('{', '}'), ('[', ']')]:
        start = text.find(start_char)
        if start == -1:
            continue
        end = text.rfind(end_char)
        if end > start:
            try:
                return json.loads(text[start:end + 1])
            except json.JSONDecodeError:
                continue
    # 截断/损坏恢复：尽力补闭合引号与括号
    return _rescue_truncated_json(text)


def _loads_llm(content):
    """把 LLM 输出稳妥地转成 Python 对象。

    `_repair_json` 返回的是「已解析好的对象」，只有极少数兜底路径才返回未解析的文本。
    所以这里两种形态都要能吃，避免调用方再套一层 json.loads 时撞上
    "the JSON object must be str, bytes or bytearray, not dict"。
    """
    if isinstance(content, (dict, list)):
        return content
    if isinstance(content, (bytes, bytearray)):
        content = content.decode("utf-8", errors="replace")
    if not isinstance(content, str):
        return None
    repaired = _repair_json(content)
    if isinstance(repaired, (dict, list)):
        return repaired
    if isinstance(repaired, str):
        try:
            return json.loads(repaired)
        except Exception:
            return None
    return None


def _rescue_truncated_json(text):
    """从可能被截断的 JSON 文本中尽力恢复。返回解析后的对象或 None。"""
    for open_ch, close_ch in [('{', '}'), ('[', ']')]:
        start = text.find(open_ch)
        if start == -1:
            continue
        body = _close_brackets(text[start:])
        if body is not None:
            try:
                return json.loads(body)
            except json.JSONDecodeError:
                pass
    return None


def _close_brackets(body):
    """body 以 { 或 [ 开头，可能截断。

    逐字符扫描，跟踪字符串/转义状态与括号深度，在末尾补闭合引号与括号，
    使被截断（如输出在字符串中途或对象中途被切断）的 JSON 可解析。
    返回修复后的字符串；若无法修复返回 None。"""
    stack = []          # 未闭合的开括号 { [
    in_string = False
    escape = False
    i = 0
    n = len(body)
    last_meaningful = -1
    while i < n:
        ch = body[i]
        if in_string:
            if escape:
                escape = False
            elif ch == '\\':
                escape = True
            elif ch == '"':
                in_string = False
            i += 1
            continue
        if ch == '"':
            in_string = True
        elif ch == '{' or ch == '[':
            stack.append(ch)
        elif ch == '}' or ch == ']':
            if stack:
                stack.pop()
        if not ch.isspace():
            last_meaningful = i
        i += 1
    # 若末尾仍处于字符串内，说明该字符串被截断，补一个闭合引号
    if in_string:
        body = body + '"'
    # 若末尾是一个不完整的键名（如 "...\"tex" 后直接截断），直接丢弃该残键
    # 情形：去掉可能的尾逗号后，最后一个字符是未闭合的引号（已补）之前是键名，
    # 但无法判断，这里用更稳妥的做法：若补引号后末尾形如 "xxx" 且无后续值，
    # 尝试再截掉这个残键。
    body = re.sub(r',\s*$', '', body.rstrip())
    # 末尾若是单独的 "..." 残键（前一个是 , 或 {），截掉它
    body = re.sub(r'([,\{]\s*)"[^"]*"$', r'\1', body)
    body = re.sub(r',\s*$', '', body.rstrip())
    # 按栈逆序补闭合括号（{ -> }, [ -> ]）
    close_map = {'{': '}', '[': ']'}
    while stack:
        body = body + close_map[stack.pop()]
    if body and body[0] in '{[':
        return body
    return None


def _normalize_outline(outline_file):
    """把 agnes / 上传的大纲里本应是数组却被模型输出成字符串的字段纠正为数组。

    典型问题：characters[].from 被输出成字符串（如 "原著主角"），而 novel-characters
    的 seed 命令会执行 (c.from ?? []).join('、')，字符串没有 join 方法会直接崩溃。
    这里在 seed 之前统一纠正，避免整条流水线在 ②角色 步失败。"""
    p = Path(outline_file)
    if not p.exists():
        return
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return

    def as_list(v):
        if v is None:
            return []
        if isinstance(v, list):
            return v
        return [v]

    for k in ("characters", "scenes", "beats", "episodes"):
        if k in data and not isinstance(data.get(k), list):
            data[k] = as_list(data[k])
    for ch in (data.get("characters") or []):
        if isinstance(ch, dict):
            ch["from"] = as_list(ch.get("from"))
            for ak in ("characterIds", "sceneIds", "propIds", "warnings"):
                if ak in ch and not isinstance(ch.get(ak), list):
                    ch[ak] = as_list(ch[ak])
    ad = data.get("adaptation") or {}
    if isinstance(ad, dict):
        for ak in ("keep", "cut", "merge", "risks"):
            if ak in ad and not isinstance(ad.get(ak), list):
                ad[ak] = as_list(ad[ak])
    for ep in (data.get("episodes") or []):
        if isinstance(ep, dict):
            for ak in ("characterIds", "sceneIds", "propIds", "warnings"):
                if ak in ep and not isinstance(ep.get(ak), list):
                    ep[ak] = as_list(ep[ak])

    try:
        p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def _episode_seconds(cfg=None, outline=None):
    """单集时长（秒）—— 全链路唯一口径；任何调用点都不许再自己 ×60。

    优先级（秒优先、旧分钟字段兜底）：
      1. cfg["default_episode_seconds"]   新建任务页填的秒数（唯一真相源）
      2. outline.params.secondsPerEpisode 上传/沿用大纲自带的秒数
      3. outline.params.minutesPerEpisode skills 传统字段，秒化
      4. outline["minutesPerEpisode"]     极老格式（根级）
      5. cfg["default_duration"]          旧任务 / 旧 config.json 的分钟数
      6. 120                              默认 2 分钟
    ⚠ 大纲时长字段在 `params` 里，不在根级。旧代码只读根级导致这一路恒回退到 cfg。
    """
    cfg = cfg or {}
    outline = outline or {}
    p = outline.get("params") or {}
    candidates = (
        (cfg.get("default_episode_seconds"), 1),
        (p.get("secondsPerEpisode"), 1),
        (p.get("minutesPerEpisode"), 60),
        (outline.get("minutesPerEpisode"), 60),
        (cfg.get("default_duration"), 60),
    )
    for v, mul in candidates:
        if v in (None, "", 0):
            continue
        try:
            n = int(round(float(v) * mul))
        except (TypeError, ValueError):
            continue
        if n > 0:
            return n
    return 120


def _generate_outline_agnes(novel_text, cfg, outline_file, spec=None):
    """用 LLM（模型配置里的「对话模型」）从小说原文生成 outline.json。"""
    episodes_n = int(cfg.get("default_episodes", 5) or 5)
    genre = cfg.get("default_genre", "仙侠古风")
    look = cfg.get("default_look", "xianxia-cinematic")
    ep_sec = _episode_seconds(cfg)

    spec = spec or _llm_spec()
    if not spec:
        return False, ("未配置可用的对话模型（LLM）。请在「配置 → 模型选择 → 对话模型」选择一个 profile，"
                       "并在 API Key 管理中给它配置至少一个可用 Key。")

    # 截断过长原文
    text = novel_text[:60000]

    prompt = f"""你是一个短剧改编大纲师。请把下面的小说原文改编成 {episodes_n} 集、每集 {ep_sec} 秒（约 {ep_sec / 60:.1f} 分钟）的短剧大纲。

题材：{genre}
画风：{look}

输出严格 JSON，不要任何 Markdown 围栏、不要解释文字。JSON 结构如下：
{{
  "source": "小说名（从原文推断）",
  "lang": "zh",
  "params": {{
    "episodes": {episodes_n},
    "secondsPerEpisode": {ep_sec},
    "minutesPerEpisode": {round(ep_sec / 60, 6)},
    "genre": "{genre}",
    "adaptMode": "抽核",
    "preferences": []
  }},
  "adaptation": {{
    "core": "一句话核心剧情",
    "keep": [{{"what": "保留的内容", "why": "原因"}}],
    "cut": [{{"what": "砍掉的内容", "why": "原因"}}],
    "merge": [{{"what": "合并的角色/线", "why": "原因"}}],
    "risks": [{{"what": "风险点", "plan": "应对方案"}}]
  }},
  "characters": [
    {{"id": "C01", "name": "角色名", "role": "定位描述", "tier": "lead|support|functional", "arc": "人物弧（lead/support必填）", "from": ["原著对应"]}}
  ],
  "scenes": [
    {{"id": "S01", "name": "场景名", "primary": true, "reusePlan": "复用计划"}}
  ],
  "beats": [
    {{"id": "B01", "type": "爽点类型", "weight": "major|minor", "episode": 1, "setup": "铺垫", "payoff": "收获"}}
  ],
  "props": [
    {{"id": "P01", "name": "道具名", "function": "这件道具承载的剧情功能（必填，一句话）", "beatIds": ["B01"], "firstEp": 1}}
  ],
  "episodes": [
    {{"ep": 1, "synopsis": "本集梗概", "hook": "钩子", "suspense": "悬念", "sceneIds": ["S01"], "characterIds": ["C01"], "propIds": ["P01"], "crowdPlan": "人群安排", "warnings": []}}
  ]
}}

要求：
- characters 的 tier 只能是 lead/support/functional 三档，lead ≤5人，support ≤10人
- episodes 数组长度必须等于 {episodes_n}
- 每集必须有 hook 和 suspense
- beats 的 episode 字段必须在 1-{episodes_n} 范围内
- 所有 id 必须唯一且符合格式（C01/S01/B01/P01 等）
- props 列出本剧关键叙事道具（≤8 件），每件含 id(P01)、name、function（戏剧功能，必填）、beatIds（关联节拍）、firstEp（首现集）；episodes 里的 propIds 必须引用这里定义的 id
- 严格输出 JSON，不要任何前缀后缀

小说原文：
{text}"""

    last_err = "未知错误"
    # 重试：LLM 偶尔会返回截断或格式异常的响应，重试通常能拿到完整 JSON
    for attempt in range(3):
        try:
            content = _llm_chat(prompt, cfg, spec, max_tokens=8192)
            outline = _repair_json(content)
            if outline is None:
                last_err = f"LLM 返回的 JSON 无法解析（原始内容前120字符: {content[:120]}）"
            else:
                outline_file.parent.mkdir(parents=True, exist_ok=True)
                outline_file.write_text(json.dumps(outline, ensure_ascii=False, indent=2), encoding="utf-8")
                return True, None
        except Exception as e:
            last_err = str(e)
        sys.stderr.write(f"[outline-gen] 第 {attempt + 1} 次尝试失败: {last_err}\n")
    return False, last_err[:200]


class _PipelineCancelled(Exception):
    """用户点击「⏹ 停止」：LLM 填充等长耗时的**进程内**循环（非子进程，_proc terminate 杀不到）
    收到取消信号后抛出，立即中断流水线。run_job 的兜底 except 会把它落成 cancelled 而非 error。"""


# ── 通用子进程取消层（2026-11-05）──────────────────────────────────────
# 旧行为：DELETE /api/job 只置 job["_cancel"]=True 并 terminate job["_proc"]，
# 而 job["_proc"] 只在 run_pipeline 内层 run() 里挂过。⑨视频 / ⑨关键帧 / ⑧报告等
# 模块级函数各自用 subprocess.run 起子进程，既不登记句柄、循环里也不查取消标记，
# 于是「任务已取消」后视频仍一段接一段生成（每段还卡满 300s 超时），能继续烧几小时。
# 现在所有耗时子进程统一走 run_checked：①启动前查取消 ②句柄登记到全局表
# ③运行期间每 0.3s 查取消，命中即杀整个进程树并抛 _PipelineCancelled
# ④用户点停止/看门狗判卡死时，_cancel_job_runtime 一次性杀掉该 job 所有在册进程。
_ACTIVE_PROCS = {}            # job_id -> set(Popen)
_ACTIVE_PROCS_LOCK = threading.Lock()
_TLS = threading.local()      # worker 线程上下文：让没显式传 job_id 的老函数也能被取消


def _set_current_job(job_id):
    _TLS.job_id = job_id


def _current_job_id():
    return getattr(_TLS, "job_id", None)


def _job_cancelled(job_id):
    """读内存里的取消标记。job_id 为空/未知时一律视为未取消，兼容 CLI 与单集重跑。"""
    if not job_id:
        return False
    try:
        with jobs_lock:
            j = jobs.get(job_id)
            return bool(j and j.get("_cancel"))
    except Exception:
        return False


def _kill_proc_tree(proc):
    """强杀进程及其子孙。proc.kill() 只杀主进程，provider_gen 派生的 ffmpeg /
    网关请求子进程会变孤儿继续烧钱；Windows 用 taskkill /T /F 才干净。"""
    if proc is None:
        return
    try:
        if proc.poll() is not None:
            return
    except Exception:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/pid", str(proc.pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=8)
        else:
            proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _register_proc(job_id, proc):
    if job_id:
        with _ACTIVE_PROCS_LOCK:
            _ACTIVE_PROCS.setdefault(job_id, set()).add(proc)
    # 兼容看门狗/旧代码读 job["_proc"]
    try:
        with jobs_lock:
            j = jobs.get(job_id) if job_id else None
            if j is not None:
                j["_proc"] = proc
    except Exception:
        pass


def _unregister_proc(job_id, proc):
    if job_id:
        with _ACTIVE_PROCS_LOCK:
            s = _ACTIVE_PROCS.get(job_id)
            if s:
                s.discard(proc)
                if not s:
                    _ACTIVE_PROCS.pop(job_id, None)
    try:
        with jobs_lock:
            j = jobs.get(job_id) if job_id else None
            if j is not None and j.get("_proc") is proc:
                j["_proc"] = None
    except Exception:
        pass


def _cancel_job_runtime(job_id, job=None):
    """停止任务：置取消标记 + 立即杀掉该 job 所有在册子进程树。

    杀进程放到后台线程，避免调用方持有 jobs_lock 时 taskkill 卡住整个 API；
    run_checked 自身的 0.3s 轮询是竞态兜底（停止瞬间刚登记的新进程也会自行退出）。
    """
    if job is not None:
        job["_cancel"] = True
    with _ACTIVE_PROCS_LOCK:
        procs = list(_ACTIVE_PROCS.get(job_id) or ()) if job_id else []

    def _kill_all():
        for p in procs:
            _kill_proc_tree(p)

    if procs:
        threading.Thread(target=_kill_all, daemon=True).start()


def _check_cancelled(job_id, where=""):
    """不走子进程的密集循环也要有取消检查点。"""
    if _job_cancelled(job_id):
        raise _PipelineCancelled(f"任务已取消（{where or '流水线中断'}）")


def _job_worker_alive(job):
    """worker 线程是否仍活着。状态可能已被上一轮「停止」写成 cancelled，
    但线程仍在跑 ⑨ 视频 —— 此时若按「已结束任务」直接删掉内存记录，
    worker 的 _is_cancelled() 就读不到标记，会一路跑完全部分镜。"""
    th = job.get("_thread") if isinstance(job, dict) else None
    return bool(th is not None and getattr(th, "is_alive", lambda: False)())


def run_checked(job_id, args, timeout=300, env=None, cwd=None):
    """可被用户停止的子进程执行器，返回 subprocess.CompletedProcess。

    取消 → 抛 _PipelineCancelled；超时 → 抛 subprocess.TimeoutExpired（与旧
    subprocess.run 一致）。用后台线程读管道，避免输出写满管道时阻塞、
    同时主循环仍能响应取消。
    """
    job_id = job_id or _current_job_id()
    if _job_cancelled(job_id):
        raise _PipelineCancelled("任务已取消")
    # 质检门日志按任务隔离：子脚本默认写 cwd/.gates.jsonl，而 cwd 大多是固定的
    # PROJECT_ROOT，多任务并发会把所有门的失败交错追加进同一个文件。
    # 不修改调用方传入的 env（多个步骤共用同一个 dict），只在副本上补。
    _gd = _job_gate_log_dir(job_id)
    if env is None:
        env = os.environ.copy()
    else:
        env = dict(env)
    if _gd:
        env.setdefault("SHUOHAO_GATE_LOG_DIR", _gd)
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0
    proc = subprocess.Popen(
        args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace",
        cwd=cwd, env=env, creationflags=flags,
    )
    _register_proc(job_id, proc)
    out_buf, err_buf = [], []

    def _drain(stream, buf):
        try:
            buf.append(stream.read())
        except Exception:
            pass
        finally:
            try:
                stream.close()
            except Exception:
                pass

    threads = [threading.Thread(target=_drain, args=(proc.stdout, out_buf), daemon=True),
               threading.Thread(target=_drain, args=(proc.stderr, err_buf), daemon=True)]
    for t in threads:
        t.start()
    cancelled = False
    timed_out = False
    deadline = time.monotonic() + (timeout or 300)
    try:
        while proc.poll() is None:
            if _job_cancelled(job_id):
                cancelled = True
                _kill_proc_tree(proc)
                break
            if time.monotonic() >= deadline:
                timed_out = True
                _kill_proc_tree(proc)
                break
            time.sleep(0.3)
        try:
            proc.wait(timeout=10)
        except Exception:
            pass
        for t in threads:
            t.join(timeout=2)
    finally:
        _unregister_proc(job_id, proc)
    stdout = "".join(out_buf)
    stderr = "".join(err_buf)
    if cancelled:
        raise _PipelineCancelled("任务已取消")
    if timed_out:
        raise subprocess.TimeoutExpired(args, timeout, output=stdout, stderr=stderr)
    rc = proc.returncode
    if rc is None:      # 极端情况：wait 没拿到退出码，绝不能当成成功
        rc = -1
    return subprocess.CompletedProcess(args, rc, stdout, stderr)


def _generate_script_agnes(outline_file, script_file, cfg, spec, should_stop=None):
    """用 LLM（模型配置里的「对话模型」）从 outline.json 生成完整剧本（填充 scenes/beats）。

    逐集生成（每集一次调用）。之前是一次性让模型吐全部集的 JSON，
    集数一多必然撞 max_tokens 被截断（实测 10 集时输出停在 `"ep`），整份剧本作废。
    现在按集循环：单集失败重试 3 次，仍失败只把那一集换成骨架，其余集照常产出。
    """
    if not spec:
        return False, "未配置可用的对话模型（LLM）"

    try:
        if hasattr(outline_file, 'read_text'):
            outline = json.loads(outline_file.read_text(encoding="utf-8"))
        else:
            outline = json.loads(Path(outline_file).read_text(encoding="utf-8"))
    except Exception as e:
        return False, f"读取 outline.json 失败: {e}"

    # 骨架（④剧本 seed 已产出）：作为容器，保留 params / 集数 / 单集兜底
    try:
        skeleton = json.loads(Path(script_file).read_text(encoding="utf-8"))
    except Exception:
        skeleton = {}

    # 每集目标秒数统一由 _episode_seconds() 给出（秒），不再自己 ×60。
    # 旧代码读 outline 根级的 minutesPerEpisode（实际在 params 里）恒为 0 → 一直回退 cfg。
    _target = _episode_seconds(cfg, outline)
    # 校验器估时方式：动作节拍约 2.5s/拍、台词约 4.5 字/秒；按 0.9 折算动作节拍下限，
    # 实测 0.75 算出来的下限偏小会欠时长（落在 ±15% 门之外），0.9 能进 102~138s 的通过区间。
    _min_beats = max(4, int(_target / 2.5 * 0.9))
    _max_beats = max(_min_beats + 2, int(_target / 2.5 * 1.1))
    _lo = int(round(_target * 0.85))
    _hi = int(round(_target * 1.15))

    # ── id 目录：让模型只从既有 id 里挑，避免自造 S09/C12 之类 ──
    def _catalog(items, label):
        parts = []
        for it in items or []:
            if not isinstance(it, dict):
                continue
            iid = str(it.get("id") or "").strip()
            if not iid:
                continue
            nm = str(it.get("name") or "").strip()
            parts.append(f"{iid}={nm}" if nm else iid)
        return f"{label}: " + "、".join(parts) if parts else ""

    catalog = "\n".join(x for x in (
        _catalog(outline.get("characters"), "角色"),
        _catalog(outline.get("scenes"), "场景"),
        _catalog(outline.get("props"), "道具"),
    ) if x) or "（大纲未提供 id 清单，按 S01/C01/P01 顺序自行编号并保持一致）"

    # ── 允许的 sceneId 集合：只认大纲给出的纯 S+数字 id。
    #    根因修复：模型有时把同一置景拆成多机位场次时，自造 S03A/S03B 之类带字母后缀的
    #    sceneId（prompt 的 3c/3d 要求「拆多场」但只给一个 sceneId，模型为区分就加后缀）。
    #    这些越界 id 写进 script.json 后，下游美术锚点（art.json 只按基础 id 存）整体 miss。
    #    故在生成源头把关：凡不在允许集合、但能剥出基础 id（S03A→S03）的，一律归一化回基础 id。
    allowed_scene_ids = {str(s.get("id") or "").strip() for s in (outline.get("scenes") or [])
                         if str(s.get("id") or "").strip()}
    _SCENEID_SUFFIX_RE = re.compile(r'^(S\d+)[A-Za-z0-9_.-]*$')
    def _norm_scene_id(sid):
        sid = str(sid or "").strip()
        if not sid:
            return sid
        if sid in allowed_scene_ids:
            return sid
        m = _SCENEID_SUFFIX_RE.match(sid)
        if m and m.group(1) in allowed_scene_ids:
            return m.group(1)
        return sid

    # ── 大纲里每集的资料：synopsis/hook/suspense/sceneIds/characterIds/propIds ──
    out_eps = {}
    for _i, _e in enumerate(outline.get("episodes") or [], 1):
        if not isinstance(_e, dict):
            continue
        try:
            _no = int(_e.get("ep") or _i)
        except (TypeError, ValueError):
            _no = _i
        out_eps[_no] = _e

    # 集数以骨架为准（用户填的集数），大纲缺该集时用空 dict
    skel_eps = [e for e in (skeleton.get("episodes") or []) if isinstance(e, dict)]
    ep_numbers = []
    for e in skel_eps:
        try:
            ep_numbers.append(int(e.get("ep")))
        except (TypeError, ValueError):
            continue
    if not ep_numbers:
        ep_numbers = sorted(out_eps) or [1]
    total = len(ep_numbers)

    def _build_prompt(ep_no, eo):
        scene_ids = eo.get("sceneIds") or []
        char_ids = eo.get("characterIds") or []
        prop_ids = eo.get("propIds") or []
        ep_info = {
            "ep": ep_no,
            "synopsis": eo.get("synopsis") or "",
            "hook": eo.get("hook") or "",
            "suspense": eo.get("suspense") or "",
            "sceneIds": scene_ids,
            "characterIds": char_ids,
            "propIds": prop_ids,
            "crowdPlan": eo.get("crowdPlan") or "",
        }
        return f"""你是一个短剧剧本师。这次只写【第 {ep_no} 集 / 共 {total} 集】的 scenes 与 beats。

输出严格 JSON（一个单集对象），不要 Markdown 围栏、不要解释文字。结构：
{{
  "ep": {ep_no},
  "targetSeconds": {_target},
  "hook": "开场钩子说明（不是台词，是效果描述）",
  "cliff": "结尾悬念说明",
  "beatsClaimed": ["爽点类型"],
  "hookBeat": [场号, 拍号],
  "scenes": [
    {{
      "sceneId": "S01",
      "lighting": "光照状态名（可省略）",
      "characters": ["C01"],
      "props": ["P01"],
      "flow": [
        {{"action": "叙述体画面描述，一拍一件事。不许出现引号台词"}},
        {{"speaker": "C01", "line": "台词本体，单句≤35字", "delivery": "表演提示（可省略）"}}
      ]
    }}
  ]
}}

本集大纲：
{json.dumps(ep_info, ensure_ascii=False, indent=2)}

可用 id 清单（只能用这些 id，不得自造）：
{catalog}

硬规则：
1. targetSeconds 必须是 {_target}（= 单集时长 {_target} 秒，来自大纲 secondsPerEpisode），不许写成别的值
2. 必须有 hook（开场钩子效果说明）和 cliff（结尾悬念说明）
3. 至少 1 个 scene，每个 scene 至少 1 个动作节拍
3b. 全集动作节拍总数写满 {_min_beats}~{_max_beats} 个。估时口径：动作节拍约 2.5 秒/拍，
    台词约 4.5 字/秒。目标是让本集估时落在 {_lo}~{_hi} 秒之间（{_target} 秒的 ±15%），
    低于 {_lo} 秒或高于 {_hi} 秒都过不了时长质量门——宁可适当多写动作节拍，但别为了凑时长注水重复。
3c. 本集至少 3 个 scene（同一场景内的连续戏可拆成 2-3 个机位场次），把 {_min_beats} 拍分摊到各场（拆出的多场全部写同一个 sceneId，不要用 A/B/C 之类后缀去区分场次）；
    单场一次性堆 20 拍以上不算合格。收尾前必须交出至少 {_min_beats} 拍。
3d. 若大纲只给了 1 个 sceneId，就重复用这个 sceneId 写满 {_min_beats} 拍（拆成多个连续场次，全部用同一个 sceneId，严禁加 A/B/C 后缀），
    不要因为"只有一个场景"就只写十几拍。
3e. 输出前自检一遍：把所有 flow 里的动作项与台词项加总，总数必须 ≥ {_min_beats}。
    不足就继续往下写动作拍，绝不允许在达标前收尾。
4. 动作节拍一拍一件事，叙述体，不许出现引号台词
5. 台词节拍：speaker 是角色 id（C01 格式），line 单句 ≤35 字
6. 最后一拍必须是悬念（没说完的话、没解释的动作、来历不明的响）
7. 钩子要在运动中给（奔跑、追赶、挣脱、猛地按住），不是静物特写
8. hookBeat 认领钩子位置，格式 [场号, 拍号]，必须在前 3 拍内
9. beatsClaimed 里的每个爽点，这一集里必须有连续节拍在兑现
10. 场次切换要合理，人物位置不能跳变（上一拍还在 A，下一拍不能已经在 B）
11. 台词短、动作密，超过四句连续对白就闷
12. 本集只用大纲给出的 sceneIds/characterIds/propIds，其它 id 一律不许出现；sceneId 只许是大纲给的纯「S+数字」（如 S03），绝不许写成 S03A、S03-2、S03_2 这类带字母/符号的变体——同一置景拆成多机位场次时仍统一写同一个 sceneId。
13. 每一句台词（speaker/line/delivery）都必须写进所属 scene 的 flow 数组里，绝不能把台词写成与 flow 并列的 scene 层级键（例如 scene 上直接挂 speaker/line）。

只输出这一集的 JSON 对象。"""

    def _pick_episode(obj):
        """从模型返回的对象里抠出单集对象。"""
        if isinstance(obj, list):
            for it in obj:
                got = _pick_episode(it)
                if got:
                    return got
            return None
        if not isinstance(obj, dict):
            return None
        for key in ("episodes", "episode", "script", "data", "result"):
            v = obj.get(key)
            if isinstance(v, (dict, list)):
                got = _pick_episode(v)
                if got:
                    return got
        return obj if obj.get("scenes") else None

    def _clean_episode(ep_obj, ep_no):
        """规范化单集：补 ep/targetSeconds，过滤非法 scene/flow，确保非空。"""
        if not isinstance(ep_obj, dict):
            return None
        scenes = [s for s in (ep_obj.get("scenes") or []) if isinstance(s, dict) and s.get("sceneId")]
        if not scenes:
            return None
        clean_scenes = []
        for s in scenes:
            s = dict(s)
            # 根因修复：归一化 sceneId（S03A→S03），剥掉模型自造的字母/符号后缀，
            # 防止越界 id 写进 script.json 后下游美术锚点整体 miss。
            _sid = _norm_scene_id(s.get("sceneId"))
            if not _sid:
                continue
            s["sceneId"] = _sid
            flow = []
            for f in (s.get("flow") or []):
                if not isinstance(f, dict):
                    continue
                if f.get("action") or (f.get("speaker") and f.get("line")):
                    flow.append(f)
            # ── 修复：模型偶尔把台词写成 scene 层级的 stray 键（漏进 flow），三种表现：
            #   ① 整条台词（speaker+line+delivery）全在 scene 层 → 台词整句丢失；
            #   ② 台词在 flow 内、仅 delivery 漏在 scene 层 → 语气提示丢失；
            #   ③ 用 dialogue/lines 整块键放台词 → 被整体忽略。
            #   下游只扫 flow，scene 层的这些键会被忽略，故统一在此归位。
            _stray_sp = s.pop("speaker", None)
            _stray_ln = s.pop("line", None)
            _stray_dl = s.pop("delivery", None)
            if _stray_ln and (_stray_sp or _stray_dl):
                # 整条台词漏在 scene 层 → 作为新 flow 项补回（否则该句对白凭空消失）
                flow.append({"speaker": _stray_sp, "line": _stray_ln, "delivery": _stray_dl})
            elif _stray_dl and flow and isinstance(flow[-1], dict) and flow[-1].get("speaker") \
                    and not flow[-1].get("delivery"):
                # 仅 delivery 漏出，且最后一条 flow 是同人台词 → 归位到那条台词
                flow[-1]["delivery"] = _stray_dl
            for _dk in ("dialogue", "lines", "dialog"):
                _blk = s.pop(_dk, None)
                if isinstance(_blk, list):
                    for _d in _blk:
                        if isinstance(_d, dict) and (_d.get("line") or _d.get("speaker")):
                            flow.append({"speaker": _d.get("speaker"),
                                         "line": _d.get("line"),
                                         "delivery": _d.get("delivery")})
            if not flow:
                continue
            s["flow"] = flow
            clean_scenes.append(s)
        if not clean_scenes:
            return None
        ep_obj = dict(ep_obj)
        ep_obj["ep"] = ep_no
        try:
            ep_obj["targetSeconds"] = int(ep_obj.get("targetSeconds") or _target)
        except (TypeError, ValueError):
            ep_obj["targetSeconds"] = _target
        ep_obj["scenes"] = clean_scenes
        ep_obj.pop("episodes", None)
        return ep_obj

    def _fallback_episode(eo, ep_no):
        """单集彻底失败时的骨架：大纲信息拼一条最小可跑的集，保证下游不中断。"""
        sid = (eo.get("sceneIds") or ["S01"])[0]
        chars = [c for c in (eo.get("characterIds") or []) if c][:2]
        synopsis = (eo.get("synopsis") or eo.get("hook") or "").strip()
        flow = [
            {"action": (synopsis or "本集开场的动作画面")[:80]},
            {"action": "人物在此场推进本集主要冲突"},
            {"action": "冲突升级，局面暂时失控"},
            {"action": "留下未解释的动作或声响收尾"},
        ]
        return {
            "ep": ep_no,
            "targetSeconds": _target,
            "hook": eo.get("hook") or "",
            "cliff": eo.get("suspense") or eo.get("hook") or "",
            "beatsClaimed": [],
            "hookBeat": [1, 1],
            "scenes": [{"sceneId": sid, "characters": chars, "props": [], "flow": flow}],
            "_fallback": True,
        }

    episodes_out = []
    failed = []
    for idx, ep_no in enumerate(ep_numbers, 1):
        # 用户点「停止」：逐集生成一集要几十秒~几分钟，必须在集与集之间响应取消
        if should_stop and should_stop():
            raise _PipelineCancelled("用户取消（④剧本 LLM 填充中断）")
        eo = out_eps.get(ep_no) or {}
        prompt = _build_prompt(ep_no, eo)
        ep_obj, last_err = None, ""
        for attempt in range(3):
            try:
                content = _llm_chat(prompt, cfg, spec, max_tokens=8192)
                ep_obj = _clean_episode(_pick_episode(_repair_json(content)), ep_no)
                if ep_obj:
                    # 救回来的残缺集：输出没以 }/] 收尾且节拍数远低于下限 → 重试
                    _beats = sum(len(s.get("flow") or []) for s in ep_obj["scenes"])
                    _tail = (content or "").strip().rstrip("`").rstrip()
                    if not _tail.endswith(("}", "]")) and _beats < _min_beats:
                        ep_obj = None
                        last_err = f"疑似被截断（仅 {_beats} 拍 < {_min_beats}），重试"
                if ep_obj:
                    break
                last_err = last_err or f"JSON 不可用（前120字符: {content[:120]}）"
            except Exception as e:
                last_err = str(e)[:160]
            sys.stderr.write(f"[script-gen] 第 {ep_no} 集第 {attempt + 1} 次失败: {last_err}\n")
            if attempt < 2:
                time.sleep(3 * (attempt + 1))
        if ep_obj:
            episodes_out.append(ep_obj)
            sys.stderr.write(f"[script-gen] 第 {ep_no}/{total} 集 ✓（{len(ep_obj['scenes'])} 场）\n")
        else:
            failed.append(ep_no)
            episodes_out.append(_fallback_episode(eo, ep_no))
            sys.stderr.write(f"[script-gen] 第 {ep_no}/{total} 集 ✗ 用骨架顶替: {last_err}\n")

    script = {
        "source": skeleton.get("source") or outline.get("source") or "",
        "lang": skeleton.get("lang") or "zh",
        "params": skeleton.get("params") or {
            "charsPerSecond": 4.5, "actionSeconds": 2.5,
            "tolerance": 0.15, "maxLineChars": 35,
        },
        "episodes": episodes_out,
    }
    sf = Path(script_file) if not hasattr(script_file, 'write_text') else script_file
    sf.parent.mkdir(parents=True, exist_ok=True)
    sf.write_text(json.dumps(script, ensure_ascii=False, indent=2), encoding="utf-8")

    if failed and len(failed) == total:
        return False, f"全部 {total} 集 LLM 生成失败：{last_err}"
    if failed:
        return True, f"第 {'、'.join(map(str, failed))} 集生成失败，已用骨架顶替"
    return True, None


def _fill_source(f):
    """给 intake 的某个字段补上合法的 source。"""
    if not isinstance(f, dict):
        return
    if f.get("source") not in ("stated", "inferred", "default"):
        f["source"] = "inferred"


def _sanitize_en(x):
    """清理所有 en 字段：去掉中日韩字符、画风词、推断标记，避免 new 命令校验失败。"""
    STYLE = re.compile(
        r'\b(anime|cartoon|manga|realistic|photorealistic|cinematic|3d|render|rendering|cgi|'
        r'painting|illustration|concept art|octane|unreal|hyperrealistic)\b', re.I)
    CJK = re.compile(r'[\u3000-\u9fff\uff00-\uffef]')

    def clean(s):
        if not isinstance(s, str):
            return s
        s = CJK.sub('', s)
        s = s.replace('(inferred)', '').replace('（推断）', '')
        s = STYLE.sub('', s)
        s = re.sub(r'\s{2,}', ' ', s).strip().strip(' ,.;')
        return s

    for path in ("identity", "face", "hair", "backCue"):
        if isinstance(x.get(path), dict) and 'en' in x[path]:
            x[path]['en'] = clean(x[path]['en'])
    o = x.get("outfit")
    if isinstance(o, dict):
        for sub in ("top", "bottom"):
            if isinstance(o.get(sub), dict) and 'en' in o[sub]:
                o[sub]['en'] = clean(o[sub]['en'])
        for d in (o.get("details") or []):
            if isinstance(d, dict) and 'en' in d:
                d['en'] = clean(d['en'])


# ── outfit.details 的合法性修复（对齐 intakeProblems 的规则）──
_DETAIL_SLOTS = ("hair", "neck", "sleeve", "feet")
_DETAIL_PARTS = ("hair", "neck", "hands", "waist", "body", "feet")
_MAX_DETAILS = 8


def _detail_slot_guess(d):
    """按 text/en 的关键词猜 slot，猜不出返回 ''. """
    blob = (str(d.get("text", "")) + " " + str(d.get("en", ""))).lower()
    if any(k in blob for k in ("鞋", "靴", "shoe", "boot")):
        return "feet"
    if any(k in blob for k in ("袖", "sleeve", "cuff")):
        return "sleeve"
    if any(k in blob for k in ("领", "巾", "neck", "collar", "scarf")):
        return "neck"
    if any(k in blob for k in ("发", "簪", "hair", "hairpin")):
        return "hair"
    return ""


def _fix_details(x):
    """把 outfit.details 修到能过 intakeProblems：丢无效项、补合法 slot、槽位去重、控制条数。"""
    name = str(x.get("name", "")).strip()
    o = x.get("outfit")
    if not isinstance(o, dict):
        return
    det = o.get("details")
    if not isinstance(det, list):
        o["details"] = []
        return
    seen = set()
    out = []
    custom_n = 0
    for d in det:
        if not isinstance(d, dict):
            continue
        en = str(d.get("en", "")).strip()
        tx = str(d.get("text", "")).strip()
        # en（出图）与 text（报告）都必须非空，缺任一就只能丢弃该项
        if not en or not tx:
            continue
        if name and name in en:
            en = en.replace(name, "the character").strip()
        if not en.startswith("Zoom in to "):
            en = re.sub(r'\b(close-?up|zoom|macro|extreme)\b', '', en, flags=re.I)
            en = re.sub(r'\s{2,}', ' ', en).strip().strip(' ,.;')
        if not en:
            continue
        d["en"] = en
        d["text"] = tx
        _fill_source(d)
        slot = str(d.get("slot", "")).strip()
        cid = str(d.get("id", "")).strip()
        part = str(d.get("part", "")).strip()
        user_custom = (
            slot == "custom"
            and bool(re.fullmatch(r'[a-z0-9-]+', cid))
            and cid not in _DETAIL_SLOTS      # id 不能与默认槽位同名
            and part in _DETAIL_PARTS
            and ("custom:" + cid) not in seen
        )
        if user_custom:
            # 用户在 config/cast-intakes 里手写的自定义槽位：原样保留语义化 id，
            # 别把它改成 extra-N——id 会出现在确认表和报告里，是给人认的。
            key = "custom:" + cid
        elif slot in _DETAIL_SLOTS and slot not in seen:
            d["slot"] = slot
            key = slot
        else:
            g = _detail_slot_guess(d)
            if g in _DETAIL_SLOTS and g not in seen:
                d["slot"] = g
                key = g
            else:
                # 归到自定义槽位：id 只允许小写字母/数字/连字符，part 需在合法列表内
                custom_n += 1
                cid = "extra-%d" % custom_n
                d["slot"] = "custom"
                d["id"] = cid
                d["part"] = "waist" if any(
                    k in (tx + " " + en).lower() for k in ("腰", "waist", "belt")) else "hands"
                key = "custom:%s" % cid
        if key in seen:
            continue
        seen.add(key)
        out.append(d)
        if len(out) >= _MAX_DETAILS:
            break
    o["details"] = out


def _ensure_en_text(x):
    """identity / face / hair / top / bottom 的 en 若被清洗成空，兜底填中性英文，
    避免 intakeProblems 判「缺英文」让整张圣经卡失败（宁可描述朴素也不能整 steps 挂掉）。"""
    ident = x.get("identity") if isinstance(x.get("identity"), dict) else {}
    # 兜底英文描述别写死 male：性别未知时用中性词，避免污染后续锚图提示词
    g = ident.get("gender") or "person"
    try:
        age = int(ident.get("age"))
    except (TypeError, ValueError):
        age = 30
    for k, fb in (("identity", "a %d-year-old %s character" % (age, g)),
                  ("face", "an ordinary %s face" % g),
                  ("hair", "ordinary %s hair" % g),
                  ("backCue", "a plain neutral background")):
        f = x.get(k)
        if isinstance(f, dict):
            if not str(f.get("en", "")).strip():
                f["en"] = fb
            if not str(f.get("text", "")).strip():
                f["text"] = "（模型未给出，自动兜底）"
            _fill_source(f)
    o = x.get("outfit")
    if isinstance(o, dict):
        for sub, fb in (("top", "a simple %s upper garment" % g),
                        ("bottom", "a simple %s lower garment" % g)):
            f = o.get(sub)
            if isinstance(f, dict):
                if not str(f.get("en", "")).strip():
                    f["en"] = fb
                if not str(f.get("text", "")).strip():
                    f["text"] = "（模型未给出，自动兜底）"
                _fill_source(f)


def _normalize_intake(x):
    """把 agnes 产出的 intake 修正为 character-refs 的 INTAKE_TEMPLATE 结构。

    主要修复：details 对象→数组、补 identity.age/gender/source、补各字段 source、
    清理 en 字段中的中文/画风词/推断标记，尽量满足 intakeProblems 校验，
    避免 new 命令因格式不符而崩溃。"""
    if not isinstance(x, dict):
        return None
    x.setdefault("lang", "zh")
    x["lang"] = "zh"

    # identity：补 age / gender / source
    ident = x.get("identity")
    if isinstance(ident, dict):
        g = str(ident.get("gender", "")).strip().lower()
        if g not in ("male", "female"):
            blob = (str(ident.get("text", "")) + " " + str(ident.get("en", ""))).lower()
            g = "female" if any(w in blob for w in ("女", "woman", "female", "girl", "少女", "女子", "女学生", "姑娘", "姐")) else "male"
            ident["gender"] = g
        try:
            age = int(ident.get("age"))
        except (TypeError, ValueError):
            age = None
        if not (isinstance(age, int) and 1 <= age <= 110):
            m = re.search(r'(\d{1,3})\s*岁|(\d{1,3})\s*(?:years|y/o|岁)', str(ident.get("text", "")) + " " + str(ident.get("en", "")), re.I)
            age = int(m.group(1) or m.group(2)) if m else 30
            ident["age"] = max(1, min(110, age))
        if ident.get("source") not in ("stated", "inferred", "default"):
            ident["source"] = "inferred"
        if ident.get("source") == "default":
            ident["source"] = "inferred"
    else:
        x["identity"] = {"age": 30, "gender": "male", "en": "", "text": "", "source": "inferred"}

    for k in ("face", "hair"):
        if not isinstance(x.get(k), dict):
            x[k] = {"en": "", "text": "", "source": "inferred"}
        else:
            _fill_source(x[k])

    # outfit
    o = x.get("outfit")
    if not isinstance(o, dict):
        x["outfit"] = {"id": "default", "label": "常态",
                       "top": {"en": "", "text": "", "source": "inferred"},
                       "bottom": {"en": "", "text": "", "source": "inferred"}, "details": []}
        o = x["outfit"]
    else:
        for sub in ("top", "bottom"):
            if not isinstance(o.get(sub), dict):
                o[sub] = {"en": "", "text": "", "source": "inferred"}
            else:
                _fill_source(o[sub])
        det = o.get("details")
        if isinstance(det, dict):
            arr = []
            for slot, val in det.items():
                if isinstance(val, dict):
                    val.setdefault("slot", slot)
                    _fill_source(val)
                    arr.append(val)
                else:
                    arr.append({"slot": slot, "en": str(val), "text": str(val), "source": "inferred"})
            o["details"] = arr
        elif not isinstance(det, list):
            o["details"] = []
        else:
            for d in o["details"]:
                if isinstance(d, dict):
                    _fill_source(d)

    bc = x.get("backCue")
    if isinstance(bc, dict):
        if not (str(bc.get("en", "")).strip() or str(bc.get("text", "")).strip()):
            # backCue 可省：若模型留空，直接删除，避免 new 命令校验失败
            x.pop("backCue", None)
        else:
            _fill_source(bc)

    _sanitize_en(x)
    _fix_details(x)
    _ensure_en_text(x)
    return x


def _gen_intake_agnes(ch, char_name, look, cfg, spec, bible=None):
    """用 LLM（模型配置里的「对话模型」）从角色基本信息生成 character-refs 的 intake 字段。

    bible：世界观设定锚（story_bible.build_bible 的产物）。注入后模型才知道
    「这是古代中国仙侠世界、死士该穿交领长袍布靴」，否则会按"刺客"的现代刻板印象
    编出露肩无袖+系带皮靴（实战事故：死士首领）。
    """
    if not spec:
        return None
    _bible_txt = bible_block(bible) if bible else ""

    # cast.json 真实结构：{id,name,importance,aliases,oneLiner,persona:{gender,ageRange,
    # identity,appearance,personality,temperament,motivation,arc,relationships,evidence},
    # image:{...},voice:{...},seedNote}
    # 旧代码读的是 ch["role"] / ch["arc"] / ch["tier"] / ch["from"] —— 这四个键在 cast.json
    # 里根本不存在，于是喂给 LLM 的只有角色名，性别只能靠猜（「死士统领」被猜成 female）。
    p = ch.get("persona") or {}
    role = (ch.get("role") or p.get("identity") or ch.get("oneLiner")
            or ch.get("seedNote") or "")
    arc = ch.get("arc") or p.get("arc") or ""
    tier = ch.get("tier") or ch.get("importance") or "support"
    _from_raw = ch.get("from") or ch.get("aliases") or []
    from_src = [str(v) for v in _from_raw] if isinstance(_from_raw, list) else [str(_from_raw)]

    # 已定性别（若有）：LLM 必须照抄，不许改写
    _given_gender = str(p.get("gender") or ch.get("gender") or "").strip().lower()
    given_gender = _given_gender if _given_gender in ("male", "female") else ""
    # 原文/大纲的确定性标注优先级最高：若 ② 把 gender 判错，这里必须能纠正，
    # 否则错误会被「强制照抄」锁死进 asset.json → 十视图 → 关键帧（如意变男的链路）。
    _source_gender = _infer_gender_from_source(
        ch.get("from"), ch.get("aliases"), ch.get("seedNote"), ch.get("oneLiner"),
        p.get("identity"), p.get("appearance"), p.get("temperament"),
        p.get("relationships"), p.get("evidence"))
    if _source_gender:
        given_gender = _source_gender

    def _short(v, n=160):
        if v is None:
            return ""
        if isinstance(v, (list, tuple)):
            parts = []
            for x in v:
                if isinstance(x, dict):
                    parts.append("，".join(str(y) for y in x.values() if y))
                else:
                    parts.append(str(x))
            v = "；".join(parts)
        elif isinstance(v, dict):
            v = "；".join(f"{k}:{y}" for k, y in v.items() if y)
        return str(v).strip()[:n]

    _profile = [
        ("身份", _short(p.get("identity"))),
        ("年龄区间", _short(p.get("ageRange"))),
        ("外貌", _short(p.get("appearance"))),
        ("性情", _short(p.get("personality"))),
        ("气质", _short(p.get("temperament"))),
        ("动机", _short(p.get("motivation"))),
        ("关系", _short(p.get("relationships"))),
        ("原文依据", _short(p.get("evidence"))),
        ("大纲备注", _short(ch.get("seedNote"), 220)),
    ]
    profile_block = "\n".join(f"- {k}：{v}" for k, v in _profile if v)
    if profile_block:
        profile_block = "\n【角色原始资料】\n" + profile_block + "\n"
    gender_hint = ""
    if given_gender:
        gender_hint = (f"\n【已定性别】{given_gender}（依据原文/大纲的明确标注，identity.gender 必须照抄，"
                       f"不得改写，en/text 两个字段都要与之保持一致）\n")
    else:
        gender_hint = ("\n【性别未定】没有可采信的原文标注，请严格依据原文依据与人物关系判定，"
                       "不要照抄下面 JSON 示例里的占位写法。\n")

    prompt = f"""你是一个角色设定师。请根据下面的角色信息，生成 character-refs 技能需要的 intake JSON（严格遵循下面给定的结构，不要增减字段）。

角色名：{char_name}
定位：{role}
人物弧：{arc or '（可省）'}
分档：{tier}
来源：{', '.join(from_src) if from_src else '原创'}
画风：{look}
{profile_block}{gender_hint}{_bible_txt}

输出严格 JSON，不要任何 Markdown 围栏、不要解释文字。结构如下：
{{
  "name": "{char_name}",
  "lang": "zh",
  "source": "出处，可省",
  "identity": {{
    "age": 30,
    "gender": "按判定填 male 或 female",
    "en": "一句完整英文人物介绍：年龄、性别、族裔、年代、身份（纯英文）",
    "text": "中文版：年龄、性别、族裔、年代、身份",
    "source": "stated"
  }},
  "face": {{
    "en": "脸型、眼、眉、鼻、嘴、肤色、有辨识度的面部特征（纯英文）",
    "text": "中文版",
    "source": "inferred"
  }},
  "hair": {{
    "en": "发色、长短、发型、发饰（纯英文）",
    "text": "中文版",
    "source": "inferred"
  }},
  "outfit": {{
    "id": "default",
    "label": "常态",
    "top": {{"en": "上装、领口、袖子状态（纯英文）", "text": "中文版", "source": "inferred"}},
    "bottom": {{"en": "下装与鞋袜（纯英文，可省则空串）", "text": "中文版（可省则空串）", "source": "inferred"}},
    "details": [
      {{"slot": "hair", "en": "发饰细节（纯英文）", "text": "发饰细节", "source": "inferred"}},
      {{"slot": "neck", "en": "颈饰细节（纯英文）", "text": "颈饰细节", "source": "inferred"}},
      {{"slot": "sleeve", "en": "袖子细节（纯英文）", "text": "袖子细节", "source": "inferred"}},
      {{"slot": "feet", "en": "鞋袜细节（纯英文）", "text": "鞋袜细节", "source": "inferred"}}
    ]
  }},
  "backCue": {{
    "en": "背面才看到的东西（纯英文，可省则空串）",
    "text": "中文版（可省则空串）",
    "source": "inferred"
  }}
}}

硬性要求（违反会导致后续出错）：
- identity.age 必须是整数（1-110），gender 只能是 "male" 或 "female"
- **性别判定（最容易错，务必按顺序）**：① 若上面给了「已定性别」，直接照抄，不许改；
  ② 若角色资料 / 原文依据里明确写了性别（女主/男主、他/她、少女/少年、女子/男子、兄弟/姐妹等），
  一律按原文，**绝不允许把「女主 / 少女 / 姑娘 / 她」判成 male**；
  ③ 都没有时，才按称谓与身份合理推断：古风仙侠语境下「统领」「首领」「队长」「长老」「宗主」
  「掌门」「死士」「护卫」「掌柜」「师父」等中性偏男性称谓可推 male（防止「死士统领」被猜成 female），
  但情形 ③ 不得覆盖 ①/② 的任何明确线索。情形 ③ 时 identity.source 标 "inferred"
- identity.en / identity.text 里的性别描述必须与 identity.gender 一致（male 用 man/he/his，female 用 woman/she/her），
  面部描述（face）也要与性别一致，不得出现「棱角男性面庞」配 female 这种自相矛盾
- **服化道必须符合上面的【世界观设定锚】**：outfit.top / bottom / details、hair、face、backCue 里写的每一件
  衣物配饰，都要是该时代该地域真实存在的东西。**严禁**出现设定锚「绝对禁止出现」清单里的任何元素
  （尤其：无袖/露肩紧身、系带皮靴/战术靴、拉链、纽扣衬衫、牛仔裤、战术装备、西装领带）。
  若要表现"刺客/死士"，用「玄色窄袖夜行劲装 + 交领 + 布靴 + 束发蒙面巾」这类古制说法，
  绝不能用现代特工/忍者/西幻刺客的造型词汇（sleeveless / tactical / lace-up boots 等一律禁止）
- details 必须是数组（用 [ ]），每个元素含 slot / en / text / source 四个字段；slot 用 hair / neck / sleeve / feet（或 custom）
- 所有 en 字段必须是纯英文，绝不能出现中文、绝不能出现角色名（{char_name}）、绝不能出现画风词（anime、photorealistic、cinematic、realistic 等）、绝不能出现 "(inferred)" 这类标记文字
- 所有 text 字段用中文
- source 字段只能是 "stated" 或 "inferred"（身份三件套 age/gender/年代不能用 default）
- 严格输出 JSON，不要任何前缀后缀"""

    last_err = "未知错误"
    for attempt in range(3):
        try:
            content = _llm_chat(prompt, cfg, spec, max_tokens=8192)
            intake = _repair_json(content)
            if intake is not None:
                return _normalize_intake(intake)
            last_err = f"JSON 解析失败（截断或格式错误）: {content[:120]}"
        except Exception as e:
            last_err = str(e)
        sys.stderr.write(f"[intake-gen] {char_name} 第 {attempt + 1} 次尝试失败: {last_err}\n")
    return None


def _repair_intake_costume(intake, bible, cfg, spec, char_name=""):
    """服化道闸门（确定性 + LLM 兜底）：拦下 intake 里的现代/西式元素。

    返回 (ok, note)。ok=False 表示仍有残留（记 warn，不阻断流水线）。
    """
    if not intake or not bible or not bible.get("is_ancient_cn"):
        return True, ""
    issues = lint_costume(intake)
    if not issues:
        return True, ""
    _hits = "、".join(sorted({h for i in issues for h in (i["hard"] + i["soft"])}))
    n_llm = 0
    # ① LLM 定向改写：只重写越界字段，保持原意（刺客→夜行劲装，皮靴→布靴）
    if spec:
        try:
            fields = "\n".join(f'- `{i["path"]}`: {i["value"]}' for i in issues)
            prompt = f"""你是古装/仙侠剧组服装指导。下面这个角色的英文造型描述里混进了现代或西式元素，
请在不改变人物身份、气质、功能（刺客/护卫/长老等）的前提下，把它们改写成该世界观里真实存在的古制说法。

{bible_block(bible)}

需要改写的字段：
{fields}

要求：
- 只输出 JSON 对象，键是字段路径（原样照抄，如 "outfits.default.bottom"），值是改写后的纯英文描述
- 保留原描述里的颜色、材质倾向、装饰位置，只替换不符合古代中国服制的剪裁/鞋靴/配件
- 例：sleeveless fitted assassin tunic → 玄色交领窄袖夜行劲装；
  knee-high black leather boots → 黑色布制皂靴；
  tactical harness → 束带；garrote wires → 细索（藏于袖中）
- 不要解释，不要 Markdown 围栏

只输出 JSON："""
            content = _llm_chat(prompt, cfg, spec, max_tokens=1600)
            data = _repair_json(content)
            if isinstance(data, dict):
                n_llm = apply_fixes(intake, {k: v for k, v in data.items()
                                             if isinstance(v, str) and k in {i["path"] for i in issues}})
        except Exception:
            n_llm = 0
    # ② 确定性兜底：LLM 没改掉的，按替换表硬换
    left = lint_costume(intake)
    n_fb = fallback_rewrite(intake, left) if left else 0
    left = lint_costume(intake)
    parts = []
    if n_llm:
        parts.append(f"LLM改写{n_llm}处")
    if n_fb:
        parts.append(f"兜底替换{n_fb}处")
    note = f"{char_name}: 拦截 {len(issues)} 处越界（{_hits}）→ " + ("、".join(parts) or "无改动")
    if left:
        note += f"；仍残留 {len(left)} 处"
        return False, note
    return True, note


def _strip_cjk_from_en(obj):
    """递归清除 intake 中所有 `en` 字段里残留的中日韩字符。

    ⑥圣经卡 `character-refs.mjs new` 会校验英文穿搭字段不能含中文，否则不写 asset.json，
    导致后续 gen/十视图全步 ENOENT（实测平安/夺念死士/青阳宗众弟子因此没出图）。
    _repair_intake_costume 的 LLM/兜底改写仍可能漏网，这里做最后一道确定性兜底。
    """
    import re as _re
    _CJK = _re.compile(r"[\u3000-\u303f\u3400-\u4dbf\u4e00-\u9fff\uff00-\uffef]")
    if isinstance(obj, dict):
        for k, v in list(obj.items()):
            if k == "en" and isinstance(v, str):
                obj[k] = _CJK.sub("", v).strip()
            else:
                _strip_cjk_from_en(v)
    elif isinstance(obj, list):
        for item in obj:
            _strip_cjk_from_en(item)
    return obj


def _fit_contain(im, cw, ch):
    """把图等比缩放到 (cw,ch) 内（contain），居中贴到白底，返回新图。"""
    from PIL import Image  # 独立函数内自行导入：模块级没有 Image（_compose_mob_sheet 才局部 import）
    im = im.copy()
    im.thumbnail((cw, ch), Image.LANCZOS)
    bg = Image.new("RGB", (cw, ch), (255, 255, 255))
    bg.paste(im, ((cw - im.width) // 2, (ch - im.height) // 2))
    return bg


def _mob_sheet_valid(sheet_path, n):
    """判断已存在的 mob-sheet 是「真有成员图」还是「只有编号条、格子全灰」的坏表。

    历史事故：gen 输出的是 front-full.v3/v4，而旧版写死读 front-full.v1.png，
    12 次生图全白跑 → 合成出 6 个纯灰格（约 8KB）却照样登记成功；续跑逻辑
    见 sheet 存在就 skip，坏表永远修不好。这里用「内容区像素方差」识别并强制重拼。
    """
    from PIL import Image, ImageStat
    import os as _os
    try:
        p = str(sheet_path)
        # 不能按文件大小判：白底人像表压缩后也可能很小，但内容是真的。
        # 纯靠每个格子的像素方差识别「灰格占位」。
        if not _os.path.exists(p) or _os.path.getsize(p) == 0:
            return False
        im = Image.open(p).convert("RGB")
        n = max(1, int(n or 6))
        cell_w, cell_h, pad, label_h = 360, 460, 14, 30
        cols = max(1, min(3 if n > 4 else 2, (im.width - pad) // (cell_w + pad)))
        good = 0
        for idx in range(n):
            c, r = idx % cols, idx // cols
            x = pad + c * (cell_w + pad)
            y = pad + r * (cell_h + label_h + pad) + label_h
            if x + cell_w > im.width or y + cell_h > im.height:
                break
            st = ImageStat.Stat(im.crop((x, y, x + cell_w, y + cell_h)).resize((60, 60)))
            if max(st.stddev) > 3:   # 纯灰格 stddev≈0；真实人像 >>3
                good += 1
        return good >= max(1, (n + 1) // 2)
    except Exception:
        return False


def _mob_sheet_version_file(vpath):
    """从 gen 回写的 asset.json 里取本次真正产出的 front-full 文件名。

    gen 的 recordVersion 会按资产里已有版本递增（deepcopy 自已有 v1/v2 的主资产
    → 实际写 front-full.v3.png，补跑再写 v4）。旧版写死 v1 导致一张都拿不到。
    """
    try:
        a = json.loads(Path(vpath).read_text(encoding="utf-8"))
        vers = ((a.get("outfits") or {}).get("default", {}).get("views") or {}).get("front-full", {}).get("versions") or []
        f = (vers[-1].get("file") or "").replace("\\", "/")
        return f or None
    except Exception:
        return None


def _compose_mob_sheet(member_paths, sheet_path, n):
    """把 N 张成员定妆图拼成一张带编号的 contact sheet（mob-sheet.v1.png）。
    每个群演只占 1 张参考图额度；编号供关键帧按镜头哈希指定「本镜以第 k 张脸为主」。
    n 应传「实际成功生成的成员数」，避免 focal 指向空格。"""
    from PIL import Image, ImageDraw, ImageFont
    import os as _os
    cols = 3 if n > 4 else 2
    rows = (n + cols - 1) // cols
    cell_w, cell_h = 360, 460
    pad = 14
    label_h = 30
    canvas_w = cols * cell_w + (cols + 1) * pad
    canvas_h = rows * (cell_h + label_h) + (rows + 1) * pad
    canvas = Image.new("RGB", (canvas_w, canvas_h), (238, 238, 238))
    draw = ImageDraw.Draw(canvas)
    font = None
    for _fp in ("C:/Windows/Fonts/arial.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        if _os.path.exists(_fp):
            try:
                font = ImageFont.truetype(_fp, 20)
                break
            except Exception:
                font = None
    if font is None:
        font = ImageFont.load_default()
    for idx in range(n):
        mp = member_paths[idx] if idx < len(member_paths) else None
        c = idx % cols
        r = idx // cols
        x = pad + c * (cell_w + pad)
        y = pad + r * (cell_h + label_h + pad)
        draw.rectangle([x, y, x + cell_w, y + label_h], fill=(205, 205, 205))
        draw.text((x + 10, y + 4), str(idx + 1), fill=(20, 20, 20), font=font)
        im_y = y + label_h
        if mp and _os.path.exists(mp):
            im = Image.open(mp).convert("RGB")
            im = _fit_contain(im, cell_w, cell_h)
            canvas.paste(im, (x, im_y))
        else:
            canvas.paste(Image.new("RGB", (cell_w, cell_h), (220, 220, 220)), (x, im_y))
    sheet_path = Path(sheet_path)
    sheet_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(sheet_path)


def _gen_mob_members(cast_dir, char_name, asset_path, mjs, agnes_pool, env, run_fn, cfg, steps, notify):
    """为群体角色生成 N 个共享同款服制、但脸型/发型/年龄各异的成员定妆图，
    再合成成**一张**带编号的 contact sheet（mob-sheet.v1.png）作为唯一参考图，
    使每个群演只占 1 张参考图额度（而非 N 张），解决「传入参考图数量有限」的约束；
    关键帧端按镜头哈希指定「本镜以第 k 张脸为主」，保留跨镜头差异。

    N 由 config.mob_members 控制（默认 6）。合成成功后删除独立成员图，最小化体积。
    重启续跑时若 mob-sheet 已存在则整步跳过；缺失成员自动补跑后重拼。
    PIL 不可用时兜底：退回登记 member-01..N 视图（旧逻辑），保证仍可用。
    """
    import shutil as _shutil
    from copy import deepcopy as _deepcopy
    n = max(2, int(cfg.get("mob_members", 6) or 6))
    out_dir = cast_dir / char_name / "default"
    out_dir.mkdir(parents=True, exist_ok=True)
    sheet_path = out_dir / "mob-sheet.v1.png"
    try:
        asset = json.loads(Path(asset_path).read_text(encoding="utf-8"))
    except Exception as e:
        steps.append({"name": f"⑥mob-{char_name}", "status": "warn", "stderr": f"读 asset 失败: {e}"})
        notify()
        return
    # 续跑判定：sheet 存在、已登记视图、且人数与当前配置一致 → 跳过。
    # 若只改了 config.mob_members，旧 sheet 的人数对不上，删掉重拼（避免配置改了却不生效）。
    _registered = ((asset.get("outfits") or {}).get("default", {}).get("views") or {}).get("mob-sheet")
    _old_n = int((asset.get("mob") or {}).get("sheetCount", 0) or 0)
    if sheet_path.exists() and _registered:
        # 空白灰格表（历史上 src 版本写错造成的假成功）必须作废重拼，不能因为
        # 「文件存在 + 已登记」就 skip，否则坏表永远修不好。
        _valid = _mob_sheet_valid(sheet_path, _old_n or n)
        if _valid and _old_n in (0, n):  # 0 = 历史 sheet（未记人数），按当前配置信任
            steps.append({"name": f"⑥mob-{char_name}", "status": "skip",
                          "stdout": f"群体成员表已合并为单张参考图（{n} 人），跳过"})
            notify()
            return
        try:
            sheet_path.unlink()
            steps.append({"name": f"⑥mob-{char_name}", "status": "ok",
                          "stdout": ("旧成员表为空白灰格（未拿到成员图），作废并重拼"
                                     if not _valid else f"人数由 {_old_n} 改为 {n}，旧成员表作废并重拼")})
            notify()
        except Exception as e:
            sys.stderr.write(f"[mob-sheet] 删除旧表失败: {e}\n")
    faces = ["round", "oval", "long", "square", "heart-shaped", "angular"]
    hairs = ["short neat hair", "medium hair in a topknot", "long hair tied back",
             "close-cropped hair", "hair with a short forelock", "shoulder-length hair"]
    ages = [22, 28, 35, 41, 25, 31, 38, 46]
    zh_face = ["圆脸", "鹅蛋脸", "长脸", "方脸", "心形脸", "棱角脸"]
    zh_hair = ["短发利落", "发髻中发", "长发束后", "寸头", "额前短刘海", "及肩发"]
    # 每任务独立临时目录：固定名 _mob_tmp 会在 finally 里 rmtree，
    # 并行任务会把对方刚写好的 member-*-asset.json 一起删掉。
    tmp_root = cast_dir / char_name / ("_mob_tmp-%s-%s"
                                       % (_current_job_id() or "cli", uuid.uuid4().hex[:6]))
    tmp_root.mkdir(parents=True, exist_ok=True)
    try:
        for i in range(1, n + 1):
            dst = out_dir / ("member-%02d.v1.png" % i)
            if dst.exists():
                continue
            variant = _deepcopy(asset)
            vid = variant.setdefault("layers", {}).setdefault("identity", {})
            fi = faces[(i - 1) % len(faces)]
            hi = hairs[(i - 1) % len(hairs)]
            ai = ages[(i - 1) % len(ages)]
            vid["en"] = (f"A single {char_name} disciple of the same sect, variant {i} of {n}: "
                         f"{fi} face, {hi}, about {ai} years old, dressed in the identical sect uniform "
                         f"as the other disciples but with a distinct face")
            vid["text"] = (f"同一支队伍中第 {i} 名弟子（与群像同款服制），面貌各异："
                           f"{zh_face[(i - 1) % len(zh_face)]}、{zh_hair[(i - 1) % len(zh_hair)]}、约 {ai} 岁")
            vpath = tmp_root / ("member-%02d-asset.json" % i)
            Path(vpath).write_text(json.dumps(variant, ensure_ascii=False, indent=1), encoding="utf-8")
            if agnes_pool:
                env["AGNES_API_KEY"] = agnes_pool.pick()
            run_fn(f"⑥gen-{char_name}(member-{i:02d})",
                   [NODE, mjs, "gen", str(vpath), "front-full"], strict=False, timeout=900)
            # gen 按资产已有版本递增写文件（v3/v4…），不能写死 v1。
            _vf = _mob_sheet_version_file(vpath)
            src = (tmp_root / _vf) if _vf else None
            if src and src.exists() and src.stat().st_size > 10000:
                _shutil.copy(src, dst)
        # 补跑缺失成员（agnes 偶发 503）
        for i in range(1, n + 1):
            dst = out_dir / ("member-%02d.v1.png" % i)
            if dst.exists():
                continue
            time.sleep(20)
            vpath = tmp_root / ("member-%02d-asset.json" % i)
            if not vpath.exists():
                continue
            if agnes_pool:
                env["AGNES_API_KEY"] = agnes_pool.pick()
            run_fn(f"⑥补跑-{char_name}(member-{i:02d})",
                   [NODE, mjs, "gen", str(vpath), "front-full"], strict=False, timeout=900)
            _vf = _mob_sheet_version_file(vpath)
            src = (tmp_root / _vf) if _vf else None
            if src and src.exists() and src.stat().st_size > 10000:
                _shutil.copy(src, dst)
        # 3) 只把「真实拿到」的成员图拼进 sheet；缺的格不占位，避免 focal 指向空白格。
        member_paths = [out_dir / ("member-%02d.v1.png" % i) for i in range(1, n + 1)]
        valid_paths = [p for p in member_paths
                       if p.exists() and p.stat().st_size > 10000]
        made = len(valid_paths)
        if made == 0:
            # 一张都没拿到：绝不生成/登记「六个灰格」的假成功表（历史事故根因）。
            # 清掉可能已存在的坏表与 mob-sheet 视图，让下游回退 front-full 并明确告警。
            try:
                sheet_path.unlink()
            except Exception:
                pass
            try:
                _a = json.loads(Path(asset_path).read_text(encoding="utf-8"))
                _v = _a.setdefault("outfits", {}).setdefault("default", {}).setdefault("views", {})
                _v.pop("mob-sheet", None)
                _a.setdefault("mob", {})["sheetCount"] = 0
                Path(asset_path).write_text(json.dumps(_a, ensure_ascii=False, indent=1), encoding="utf-8")
            except Exception as e:
                sys.stderr.write(f"[mob-sheet] 清理坏表登记失败: {e}\n")
            steps.append({"name": f"⑥mob-{char_name}", "status": "warn",
                          "stderr": f"0/{n} 张成员图落盘（gen 未产出或文件为空），已作废空白成员表；"
                                    f"关键帧将回退 front-full。检查 ⑥gen-{char_name}(member-*) 的报错"})
            notify()
            return
        sheet_ok = False
        try:
            _compose_mob_sheet(valid_paths, sheet_path, made)
            sheet_ok = sheet_path.exists() and _mob_sheet_valid(sheet_path, made)
        except Exception as e:
            sys.stderr.write(f"[mob-sheet] {char_name} 合成失败: {e}\n")
        if not sheet_ok:
            # 兜底：PIL 不可用时按旧逻辑登记 member-* 视图
            asset2 = json.loads(Path(asset_path).read_text(encoding="utf-8"))
            views = asset2.setdefault("outfits", {}).setdefault("default", {}).setdefault("views", {})
            for i in range(1, n + 1):
                fn = "member-%02d.v1.png" % i
                key = "member-%02d" % i
                if (out_dir / fn).exists() and key not in views:
                    views[key] = {
                        "current": 1,
                        "versions": [{"v": 1, "id": f"{char_name}/default/{key}/v1", "file": f"default/{fn}",
                                      "model": "custom:agnes", "seed": 0,
                                      "prompt": "", "negativePrompt": "", "refs": [], "notes": [], "gates": []}],
                    }
            Path(asset_path).write_text(json.dumps(asset2, ensure_ascii=False, indent=1), encoding="utf-8")
            steps.append({"name": f"⑥mob-{char_name}", "status": "warn" if made < n else "ok",
                          "stdout": f"群体成员 {made}/{n} 人（PIL 不可用，退回登记 member-* 视图）"})
            notify()
            return
        # 4) 合成成功：删除独立成员图，只保留合成表，最小化体积与参考图数量
        for mp in member_paths:
            try:
                mp.unlink()
            except Exception:
                pass
        asset2 = json.loads(Path(asset_path).read_text(encoding="utf-8"))
        views = asset2.setdefault("outfits", {}).setdefault("default", {}).setdefault("views", {})
        # 清掉旧版遗留的 member-* 视图：分图已删，留着会变成悬空引用，
        # 也会让「只登记 1 张参考图」的意图落空（历史 run 重跑时尤其需要）。
        for k in [k for k in views if k.startswith("member-")]:
            views.pop(k, None)
        fn = "mob-sheet.v1.png"
        if "mob-sheet" not in views:
            views["mob-sheet"] = {
                "current": 1,
                "versions": [{"v": 1, "id": f"{char_name}/default/mob-sheet/v1", "file": f"default/{fn}",
                              "model": "custom:agnes", "seed": 0,
                              "prompt": "", "negativePrompt": "", "refs": [], "notes": [], "gates": []}],
            }
        # 记录「实际成功」的成员数，供关键帧按镜头哈希轮选「本镜以第 k 张脸为主」。
        # 用 made 而非 n：缺图时 focal 不会落在空白格上。
        asset2.setdefault("mob", {})["sheetCount"] = made
        Path(asset_path).write_text(json.dumps(asset2, ensure_ascii=False, indent=1), encoding="utf-8")
        steps.append({"name": f"⑥mob-{char_name}", "status": "ok" if made == n else "warn",
                      "stdout": f"群体成员合并为单张参考图 mob-sheet（{made}/{n} 张各异面孔，仅占 1 张参考图额度）"})
        notify()
    finally:
        _shutil.rmtree(tmp_root, ignore_errors=True)


# 结构化原文线索：大纲 characters[].from 常直接写「女主 / 男主」，这是最高优先级信号，
# 不该交给 LLM 猜（实测同一份 input.txt，旧 run 判 female、新 run 判 male，evidence 里
# 明明还写着「来源标注为女主」→ 性别错误一直传到 asset.json / 十视图 / 关键帧）。
_GENDER_FEMALE_WORDS = ("女主", "少女", "女子", "姑娘", "女性", "女弟子", "师妹", "小姐",
                        "公主", "皇后", "妃子", "母亲", "女儿", "姐姐", "妹妹", "她")
_GENDER_MALE_WORDS = ("男主", "少年", "男子", "男性", "男弟子", "师兄", "公子", "少爷",
                      "父亲", "儿子", "哥哥", "弟弟", "他")


def _infer_gender_from_source(*texts):
    """从原文/大纲/角色卡的确定性线索判性别，返回 'male' / 'female' / ''（无线索或冲突）。"""
    blob = " ".join(str(t) for t in texts if t)
    # 「其他/他人」里的「他」不是性别线索，先剔除，避免把中性文本误判成 male
    for w in ("其他", "其它", "他人", "他方", "排他"):
        blob = blob.replace(w, "")
    f = any(w in blob for w in _GENDER_FEMALE_WORDS)
    m = any(w in blob for w in _GENDER_MALE_WORDS)
    if f and not m:
        return "female"
    if m and not f:
        return "male"
    return ""


def _fix_cast_gender(cast, outline=None, steps=None, notify=None):
    """②角色档案填充后的**性别自愈门**：persona.gender 与原文/大纲线索矛盾时按原文纠正。

    只认确定性线索（女主/男主/少女/少年/女子/男子…），线索冲突或全无时保持原值不动，
    避免把「死士统领」这类中性称谓硬改成女性。纠正结果会作为 ② 的一个步骤显示。
    """
    o_chars = {c.get("name"): c for c in ((outline or {}).get("characters") or [])}
    fixed = []
    for c in cast.get("characters", []):
        name = c.get("name") or c.get("id")
        p = c.setdefault("persona", {})
        oc = o_chars.get(name) or {}
        g = _infer_gender_from_source(
            oc.get("from"), oc.get("role"), oc.get("arc"),
            c.get("from"), c.get("aliases"), c.get("seedNote"), c.get("oneLiner"),
            p.get("identity"), p.get("appearance"), p.get("temperament"),
            p.get("motivation"), p.get("arc"), p.get("relationships"), p.get("evidence"))
        cur = str(p.get("gender") or "").strip().lower()
        if g and cur != g:
            p["gender"] = g
            fixed.append(f"{name}: {cur or '空'}→{g}")
    if fixed and steps is not None:
        steps.append({"name": "②角色档案(性别自愈)", "status": "ok",
                      "stdout": "依据原文/大纲纠正性别：" + "、".join(fixed)})
        if notify:
            notify()
    return fixed


def _fill_cast_persona(cast_file, outline_file, bible, cfg, spec, steps, notify=None, should_stop=None):
    """②角色 的 LLM 填充步：把 cast.json 里空着的 persona 补全。

    为什么必须有这一步：② seed 只写 seedNote，persona.identity/appearance 全空；
    下游 ⑥圣经卡（intake）和 ⑦分镜（角色 look）都从这里取外貌，取到空串就只能让模型
    自由发挥——这是「死士首领被画成现代刺客」「分镜画面跑偏」的源头。
    """
    if not spec:
        return 0, "（无 LLM 配置，跳过 persona 填充）"
    try:
        cast = json.loads(Path(cast_file).read_text(encoding="utf-8"))
    except Exception as e:
        return 0, f"读取 cast.json 失败: {e}"
    try:
        outline = json.loads(Path(outline_file).read_text(encoding="utf-8"))
    except Exception:
        outline = {}
    o_chars = {c.get("name"): c for c in (outline.get("characters") or [])}
    filled = 0
    for c in cast.get("characters", []):
        # 用户点「停止」：每个角色一次 LLM 调用，循环之间响应取消
        if should_stop and should_stop():
            raise _PipelineCancelled("用户取消（②角色档案 LLM 填充中断）")
        name = c.get("name") or c.get("id")
        p = c.setdefault("persona", {})
        if (p.get("identity") or "").strip() and (p.get("appearance") or "").strip():
            continue  # 已有内容，不覆盖（可能来自上传的 cast 或人工修订）
        oc = o_chars.get(name) or {}
        # 大纲 characters[].from 里的「女主 / 男主」是结构化事实，直接定性别，
        # 不让 LLM 按「神子/天才弟子」这类中性称谓去猜（如意被判成 male 的根因）。
        declared_gender = _infer_gender_from_source(
            oc.get("from"), oc.get("role"), oc.get("arc"),
            c.get("from"), c.get("seedNote"), c.get("oneLiner"))
        if declared_gender:
            p["gender"] = declared_gender
        gender_block = (
            f"\n【已定性别】{declared_gender}（原文/大纲明确标注，gender 必须照抄，"
            f"identity / appearance / evidence 都不得与之矛盾）\n" if declared_gender else "")
        prompt = f"""你是短剧角色设定师。请补全下面这个角色的档案（persona），供后续生成角色形象与分镜使用。

角色：{name}（{c.get('id')}，{c.get('importance') or oc.get('tier') or 'support'}）
大纲定位：{oc.get('role') or p.get('identity') or c.get('seedNote') or '（未提供）'}
人物弧：{oc.get('arc') or p.get('arc') or '（可省）'}
来源：{'、'.join(oc.get('from') or c.get('aliases') or []) or '原创'}
{bible_block(bible)}{gender_block}
输出严格 JSON（不要 Markdown 围栏、不要解释）：
{{
  "gender": "male 或 female",
  "ageRange": "如 25-30",
  "identity": "一句话身份，中文，40 字内",
  "appearance": "外貌与常服，中文，120 字内；必须符合上面的服制规范，写清发式、衣袍、鞋履、随身配饰",
  "personality": ["性格关键词 3-5 个"],
  "temperament": "气质一句",
  "motivation": "动机一句",
  "relationships": ["与主要人物的关系，一句一条"],
  "evidence": ["来自原文/大纲的依据短句；无依据的字段写「（原文未描写，按设定锚推断）」"]
}}

硬性要求：
- appearance 里**绝不能**出现现代/西式元素（无袖紧身、系带皮靴、拉链、战术装备、西装等），
  只能是设定锚允许的古代中国服制；刺客/死士要写成「玄色窄袖夜行劲装、交领、布靴、束发表情」
- 原文没写外貌时，按「角色身份 + 设定锚」合理推断，并在 evidence 里注明是推断
- 所有字段都要填，不许留空；只输出 JSON"""

        ok = False
        for attempt in range(2):
            try:
                content = _llm_chat(prompt, cfg, spec, max_tokens=1600)
                data = _repair_json(content)
                if not isinstance(data, dict):
                    continue
                for k in ("gender", "ageRange", "identity", "appearance", "temperament", "motivation"):
                    v = data.get(k)
                    if isinstance(v, str) and v.strip():
                        p[k] = v.strip()
                for k in ("personality", "relationships", "evidence"):
                    v = data.get(k)
                    if isinstance(v, list) and v:
                        p[k] = [str(x) for x in v if str(x).strip()]
                # 原文标注优先于 LLM 输出：LLM 偶尔会忽略【已定性别】重新猜一遍
                if declared_gender:
                    p["gender"] = declared_gender
                if p.get("appearance"):
                    ok = True
                    filled += 1
                    # 顺手把 image.prompt 也补上，供只读 image.prompt 的下游使用
                    img = c.setdefault("image", {})
                    if not (img.get("prompt") or "").strip():
                        img["prompt"] = p["appearance"]
                    break
            except Exception as e:
                sys.stderr.write(f"[persona-fill] {name} 第 {attempt+1} 次失败: {e}\n")
        if steps is not None:
            steps.append({"name": f"②角色档案-{name}", "status": "ok" if ok else "warn",
                          "stdout": (p.get("appearance") or "")[:80]})
            if notify:
                notify()
    # 二级自愈：即使 LLM 把 gender 写反，也按原文/大纲/evidence 的确定性线索纠正回来。
    # 放在写回之前，保证 ⑥圣经卡读到的是正确性别。
    _fix_cast_gender(cast, outline, steps, notify)
    try:
        Path(cast_file).write_text(json.dumps(cast, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception as e:
        sys.stderr.write(f"[persona-fill] 写回失败: {e}\n")
    return filled, f"补全 {filled} 个角色的 persona"


def _fill_art_scenes(art_file, outline_file, bible, cfg, spec, steps, notify=None, should_stop=None):
    """③美术 的 LLM 填充步：把 art.json 里空着的场景 summary/lighting/image.prompt 补全。

    为什么必须有：③ seed 只产出场景名（summary=""、image.prompt=""），
    ③b 出图时遇到空提示词会**静默跳过**（只写 stderr，步骤仍显示 ok），
    实测一个 run 5 个场景 0 张图——分镜与关键帧手里没有任何场景参考，全靠模型自由发挥。
    """
    if not spec:
        return 0, "（无 LLM 配置，跳过美术填充）"
    try:
        art = json.loads(Path(art_file).read_text(encoding="utf-8"))
    except Exception as e:
        return 0, f"读取 art.json 失败: {e}"
    try:
        outline = json.loads(Path(outline_file).read_text(encoding="utf-8"))
    except Exception:
        outline = {}
    eps_meta = {e.get("ep"): e for e in (outline.get("episodes") or [])}
    filled = 0
    for sc in art.get("scenes") or []:
        # 用户点「停止」：每个场景一次 LLM 调用，循环之间响应取消
        if should_stop and should_stop():
            raise _PipelineCancelled("用户取消（③美术设定 LLM 填充中断）")
        img = sc.setdefault("image", {})
        if (img.get("prompt") or "").strip():
            continue
        _eps = (sc.get("usage") or {}).get("episodes") or []
        _beats = (sc.get("usage") or {}).get("beats") or []
        _ctx = "；".join(f"第{e}集：{(eps_meta.get(e) or {}).get('synopsis', '')[:40]}"
                        for e in _eps[:4] if eps_meta.get(e))
        prompt = f"""你是短剧美术指导。请为下面这个场景写美术设定，用于 AI 出图，作为全剧背景基准。

场景：{sc.get('name')}（{sc.get('id')}）
出现集数：{_eps or '（未标注）'}
相关剧情节拍：{'、'.join(_beats) or '（未标注）'}
剧情上下文：{_ctx or '（未提供）'}
大纲备注：{sc.get('seedNote') or '（无）'}
{bible_block(bible)}
输出严格 JSON（不要 Markdown 围栏、不要解释）：
{{
  "summary": "一句话场景描述，中文，40 字内",
  "anchors": ["画面里必须固定出现的元素，3-5 条，中文"],
  "lighting": ["光位/色温/氛围，2-3 条，中文"],
  "image": {{
    "prompt": "纯英文出图提示词：建筑形制、材质、陈设、光线、氛围、景别；必须符合上面的世界观设定锚",
    "negativePrompt": "英文反向词：modern buildings, power lines, cars, glass curtain wall, plastic, neon sign, air conditioner, signage, text, watermark"
  }}
}}

硬性要求：
- prompt 必须是纯英文，且**绝不能**出现现代/西式建筑元素（玻璃幕墙、电线杆、空调外机、路灯、汽车、
  霓虹灯、塑料、现代家具）；建筑形制用中式古建语汇（飞檐、斗拱、青瓦、木构、石阶、丹陛、回廊）
- 风格要与「{bible.get('genre')}」一致；只输出 JSON"""
        ok = False
        for attempt in range(2):
            try:
                content = _llm_chat(prompt, cfg, spec, max_tokens=1200)
                data = _repair_json(content)
                if not isinstance(data, dict):
                    continue
                if isinstance(data.get("summary"), str) and data["summary"].strip():
                    sc["summary"] = data["summary"].strip()
                for k in ("anchors", "lighting"):
                    v = data.get(k)
                    if isinstance(v, list) and v:
                        sc[k] = [str(x) for x in v if str(x).strip()]
                im = data.get("image") if isinstance(data.get("image"), dict) else {}
                if im.get("prompt"):
                    img["prompt"] = str(im["prompt"]).strip()
                    if im.get("negativePrompt"):
                        img["negativePrompt"] = str(im["negativePrompt"]).strip()
                    ok = True
                    filled += 1
                    break
            except Exception as e:
                sys.stderr.write(f"[art-fill] {sc.get('id')} 第 {attempt+1} 次失败: {e}\n")
        if steps is not None:
            steps.append({"name": f"③美术设定-{sc.get('name') or sc.get('id')}",
                          "status": "ok" if ok else "warn",
                          "stdout": (sc.get("summary") or "")[:60]})
            if notify:
                notify()
    # 道具同样需要填充：③ seed 只产出 props 骨架（id/name），image.prompt 由本步补全；
    # 否则 ③b 出图遇到空提示词静默跳过 → 道具 0 张。与场景同逻辑，逐件补 prompt。
    filled_props = 0
    for pr in art.get("props") or []:
        if should_stop and should_stop():
            raise _PipelineCancelled("用户取消（③美术设定 LLM 填充中断）")
        img = pr.setdefault("image", {})
        if (img.get("prompt") or "").strip():
            continue
        _pr_eps = (pr.get("usage") or {}).get("episodes") or []
        _pr_ctx = "；".join(f"第{e}集：{(eps_meta.get(e) or {}).get('synopsis', '')[:40]}"
                           for e in _pr_eps[:4] if eps_meta.get(e))
        prompt = f"""你是短剧美术指导。请为下面这件叙事道具写美术设定，用于 AI 出图（道具参考图：纯白背景、无人物、无手持它的手）。

道具：{pr.get('name')}（{pr.get('id')}）
戏剧功能：{pr.get('summary') or '（未标注）'}
出现集数：{_pr_eps or '（未标注）'}
剧情上下文：{_pr_ctx or '（未提供）'}
{ ('关联场景：' + '、'.join(pr.get('relatedScenes') or [])) if pr.get('relatedScenes') else '' }
大纲备注：{pr.get('seedNote') or '（无）'}
{bible_block(bible)}
输出严格 JSON（不要 Markdown 围栏、不要解释）：
{{
  "summary": "一句话道具描述，中文，30 字内",
  "scale": "手持级 / 桌面级 / 家具级 三者之一（按真实尺寸）",
  "anchors": ["画面里必须固定出现的元素，3-5 条，中文"],
  "states": [{{"state": "常态", "prompt": "纯英文出图提示词：材质、形制、尺寸、色泽、光泽，纯白背景无人"}}],
  "image": {{
    "prompt": "纯英文出图提示词：材质、形制、尺寸、色泽、光泽；必须含尺度短语（handheld-scale / tabletop-scale / furniture-scale）；纯白背景、无人、无手",
    "negativePrompt": "英文反向词：person, human, hand, fingers, people, text, watermark, colored background"
  }}
}}

硬性要求：
- prompt 必须是纯英文；必须含尺度短语避免被画成家具尺寸；纯白背景、绝不可出现人或手
- 风格要与「{bible.get('genre')}」一致；只输出 JSON"""
        ok = False
        for attempt in range(2):
            try:
                content = _llm_chat(prompt, cfg, spec, max_tokens=1000)
                data = _repair_json(content)
                if not isinstance(data, dict):
                    continue
                if isinstance(data.get("summary"), str) and data["summary"].strip():
                    pr["summary"] = data["summary"].strip()
                if isinstance(data.get("scale"), str) and data["scale"].strip():
                    pr["scale"] = data["scale"].strip()
                for k in ("anchors", "states"):
                    v = data.get(k)
                    if isinstance(v, list) and v:
                        pr[k] = v if k == "states" else [str(x) for x in v if str(x).strip()]
                im = data.get("image") if isinstance(data.get("image"), dict) else {}
                if im.get("prompt"):
                    img["prompt"] = str(im["prompt"]).strip()
                    if im.get("negativePrompt"):
                        img["negativePrompt"] = str(im["negativePrompt"]).strip()
                    ok = True
                    filled_props += 1
                    break
            except Exception as e:
                sys.stderr.write(f"[art-fill] {pr.get('id')} 第 {attempt+1} 次失败: {e}\n")
        if steps is not None:
            steps.append({"name": f"③美术设定-{pr.get('name') or pr.get('id')}",
                          "status": "ok" if ok else "warn",
                          "stdout": (pr.get("summary") or "")[:40]})
            if notify:
                notify()
    try:
        Path(art_file).write_text(json.dumps(art, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception as e:
        sys.stderr.write(f"[art-fill] 写回失败: {e}\n")
    return filled, f"补全 {filled} 个场景 + {filled_props} 件道具的美术设定"


def _script_validate(script_file, skills_dir, outline_file=None, art_file=None):
    """跑 novel-script validate，返回 (ok, 合并后的输出文本)。不走 run()，避免污染 steps。
    outline_file / art_file 存在时追加 --outline / --art，启用角色引用、爽点认领、场景光照道具对账。"""
    import subprocess
    cmd = ["node", str(skills_dir / "novel-script" / "scripts" / "novel-script.mjs"), "validate", str(script_file)]
    if outline_file and Path(outline_file).exists():
        cmd += ["--outline", str(outline_file)]
    if art_file and Path(art_file).exists():
        cmd += ["--art", str(art_file)]
    try:
        r = run_checked(_current_job_id(), cmd, timeout=120, cwd=str(PROJECT_ROOT))
        return r.returncode == 0, ((r.stdout or "") + "\n" + (r.stderr or ""))
    except Exception as e:
        return False, str(e)


_SHORTFALL_RE = re.compile(
    r'第\s*(\d+)\s*集欠\s*([\d.]+)\s*秒\s*[（(]\s*估\s*([\d.]+)s\s*/\s*目标\s*(\d+)s', re.I)


def _parse_shortfall(text):
    """从 validate 输出里解析「第 N 集欠 X 秒（估 Es / 目标 Ts）」。"""
    out = []
    for m in _SHORTFALL_RE.finditer(text or ""):
        try:
            out.append({"ep": int(m.group(1)), "short": float(m.group(2)),
                        "est": float(m.group(3)), "target": int(m.group(4))})
        except (TypeError, ValueError):
            continue
    return out


_OVERRUN_RE = re.compile(
    r'第\s*(\d+)\s*集超\s*([\d.]+)\s*秒\s*[（(]\s*估\s*([\d.]+)s\s*/\s*目标\s*(\d+)s', re.I)


def _parse_overrun(text):
    """从 validate 输出里解析「第 N 集超 X 秒（估 Es / 目标 Ts）」。"""
    out = []
    for m in _OVERRUN_RE.finditer(text or ""):
        try:
            out.append({"ep": int(m.group(1)), "over": float(m.group(2)),
                        "est": float(m.group(3)), "target": int(m.group(4))})
        except (TypeError, ValueError):
            continue
    return out


def _call_agnes_text(prompt, cfg, spec, max_tokens=16384):
    """调对话模型的 chat completions，返回正文文本（统一走模型配置里的 llm_profile）。"""
    return _llm_chat(prompt, cfg, spec, max_tokens=max_tokens)


def _match_scene_by_idx(scenes, sid, sidx=None):
    """在单集 scenes 列表里定位目标 scene，支持同集重复 sceneId 时按场次序号精确命中。

    sid: sceneId（必填）；sidx: 场次序号(sceneIndex，1-based，可选)。
    - 提供且能匹配 sceneIndex → 精确命中该场次（修复「只命中首场景」隐患）；
    - 否则回退到第一个匹配 sceneId 的场景（旧行为），保证下游不整乱。
    脚本 scenes 本身可能没持久化 sceneIndex，按列表位置 1-based 派生。
    """
    sid = str(sid or "").strip()
    if not sid:
        return None
    best = None
    for i, s in enumerate(scenes, 1):
        if str(s.get("sceneId", "")).strip() != sid:
            continue
        if sidx is not None and int(s.get("sceneIndex", i)) == int(sidx):
            return s
        if best is None:
            best = s
    return best


def _with_scene_index(script):
    """返回给 LLM 看的副本：给每个 scene 补上 1-based sceneIndex，便于模型在重复 sceneId 时
    用 sceneIndex 精确指向某一场次（原始 script.json 不持久化 sceneIndex，这里只用于 prompt）。"""
    import copy
    sc = copy.deepcopy(script)
    for ep in sc.get("episodes") or []:
        for i, s in enumerate(ep.get("scenes") or [], 1):
            s["sceneIndex"] = i
    return sc


def _trim_script_agnes(script_file, problems, cfg, spec):
    """④剧本超时长时，让 LLM 挑出可以删掉的动作节拍（按节拍下标删，保留结尾悬念与钩子）。"""
    if not spec:
        return False, "未配置可用的对话模型（LLM）"
    try:
        script = json.loads(Path(script_file).read_text(encoding="utf-8"))
    except Exception as e:
        return False, f"读取 script.json 失败: {e}"

    need = "\n".join(
        f"- 第 {p['ep']} 集：现在估 {p['est']} 秒 / 目标 {p['target']} 秒，超出 {p['over']} 秒"
        for p in problems)
    # 每集开头给一份「场次 → 节拍下标」清单，避免模型数错位置
    index_lines = []
    for ep in script.get("episodes") or []:
        for si, sc in enumerate(ep.get("scenes") or []):
            flow = sc.get("flow") or []
            sidx = si + 1
            index_lines.append(
                f"第 {ep.get('ep')} 集 场次序号{sidx}({sc.get('sceneId')})：共 {len(flow)} 拍，下标 0~{max(0, len(flow) - 1)} —— "
                + " / ".join((b.get("action") or b.get("line") or "")[:14] for b in flow)[:400])
    index_txt = "\n".join(index_lines)
    # 模型通常不会如数全删（实测只删掉要求的 6~7 成），这里按比例多要一些；
    # 少删了下一轮再来，多删了会落到「欠时长」，闭环里还有补拍兜底。
    need_beats = int(round(max(p['over'] for p in problems) / 2.5 * 1.5)) + 2

    prompt = f"""你写的短剧剧本有几集写太长了，需要删掉一部分动作节拍。

超出情况：
{need}

估时口径：动作节拍约 2.5 秒/拍，台词约 4.5 字/秒（每字约 0.22 秒）。
所以要删掉大约 {need_beats} 拍动作节拍。

下面是当前剧本的「场次 → 节拍下标」清单：
{index_txt}

只输出要**删除**的节拍，严格 JSON，不要 Markdown 围栏、不要解释。结构：
```json
{{
    "remove": [
    {{"ep": 1, "sceneIndex": 1, "sceneId": "S01", "beatIndex": [3, 5]}}
  ]
}}
```

硬规则：
1. beatIndex 用 **0 开始的数组下标**（第一拍是 0）
2. ep、sceneId、sceneIndex 照抄上面的清单（sceneIndex 是该场在集内的 1-based 序号，同集重复 sceneId 时用来区分不同场次），不要新造
3. 只删**动作**节拍（action），不要删台词节拍——台词是信息，动作重复才是冗余
4. 绝对不要删每一集的最后一拍（那是悬念收尾）和第一拍（那是钩子具象）
5. 优先删同义反复的环境描写、重复的位置移动这一类没有信息增量的动作"""

    try:
        content = _call_agnes_text(prompt, cfg, spec)
    except urllib.error.HTTPError as e:
        return False, f"HTTP {e.code}: {e.read().decode('utf-8', errors='replace')[:300]}"
    except Exception as e:
        return False, str(e)[:300]

    rm = _loads_llm(content)
    if not isinstance(rm, dict):
        return False, f"裁剪 JSON 解析失败（原文前120字符: {str(content)[:120]}）"

    items = rm.get("remove") if isinstance(rm, dict) else None
    if not isinstance(items, list) or not items:
        return False, "裁剪返回为空或格式不对"

    removed = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            ep_no = int(item.get("ep"))
        except (TypeError, ValueError):
            continue
        idxs = item.get("beatIndex")
        if not isinstance(idxs, list) or not idxs:
            continue
        tgt_ep = next((e for e in (script.get("episodes") or []) if int(e.get("ep", -1)) == ep_no), None)
        if tgt_ep is None:
            continue
        scenes = tgt_ep.get("scenes") or []
        sid = str(item.get("sceneId", "")).strip()
        sidx = item.get("sceneIndex")
        try:
            sidx = int(sidx)
        except (TypeError, ValueError):
            sidx = None
        tgt_scene = _match_scene_by_idx(scenes, sid, sidx)
        if tgt_scene is None:
            continue
        flow = tgt_scene.get("flow")
        if not isinstance(flow, list) or len(flow) <= 2:
            continue  # 太短，删了会伤结构
        is_last_scene = tgt_scene is scenes[-1]
        drop = set()
        for i in idxs:
            try:
                i = int(i)
            except (TypeError, ValueError):
                continue
            if i < 0 or i >= len(flow):
                continue
            if i == 0:
                continue                      # 第一拍是钩子具象，不删
            if is_last_scene and i == len(flow) - 1:
                continue                      # 最后一拍是悬念收尾，不删
            drop.add(i)
        if not drop:
            continue
        tgt_scene["flow"] = [b for i, b in enumerate(flow) if i not in drop]
        removed += len(drop)

    if not removed:
        return False, "没有可删的节拍（下标对不上或都在保护位）"

    _sync_scene_characters(script)
    Path(script_file).write_text(json.dumps(script, ensure_ascii=False, indent=2), encoding="utf-8")
    return True, f"删除 {removed} 个节拍"


def _sync_scene_characters(script):
    """把台词里出现的 speaker 补进所在场次的 characters 名单。

    模型（尤其是补拍时）常给某场写了台词却没把角色加进 characters，
    会触发「说话人在本场人物里」这条质量门。这个是确定性问题，本地对齐即可。
    返回补齐的数量。"""
    fixed = 0
    for ep in script.get("episodes") or []:
        for sc in ep.get("scenes") or []:
            flow = sc.get("flow")
            if not isinstance(flow, list):
                continue
            chars = sc.get("characters")
            if not isinstance(chars, list):
                chars = []
            have = {str(c).strip() for c in chars}
            missing = []
            for beat in flow:
                if not isinstance(beat, dict):
                    continue
                sp = str(beat.get("speaker", "")).strip()
                if sp and sp not in have:
                    have.add(sp)
                    missing.append(sp)
            if missing:
                sc["characters"] = chars + missing
                fixed += len(missing)
    return fixed


def _fix_script_gates(script, outline_file=None, art_file=None):
    """把能通过规则判断、不需要再问 LLM 的质量门问题本地修掉（确定性跨文件对账）。

    覆盖 ④剧本校验 的全部可自愈项：
    - 说话人不在本场人物里 → 补齐（_sync_scene_characters）
    - 缺 hookBeat 认领 → 兜底 [1, 1]
    - 钩子开场偏晚（本集内拍序超出 hookWindow）→ 把 hookBeat 认领拨回本集早拍，满足冷开场节奏门
    - 大纲爽点逐集认领 → 剧本每集 beatsClaimed 自动并入大纲要求的爽点类型
    - 角色引用对账大纲 → 场景人物与说话人只保留大纲登记过的角色；未登记者从人物名单移除、
      其台词改标画外音 VO（避免「说话人在本场」与「角色引用对账」互相打架）
    - 场景/光照/道具对账美术 → 剧本用到的光照状态补登进美术设定；未登记道具从场景引用移除
    返回修复说明列表。"""
    msgs = []
    n = _sync_scene_characters(script)
    if n:
        msgs.append(f"补齐 {n} 处「说话人不在本场人物里」")
    # 大纲 / 美术设定（用于跨文件对账，缺失则跳过相应项）
    outline = None
    art = None
    try:
        if outline_file and Path(outline_file).exists():
            outline = json.loads(Path(outline_file).read_text(encoding="utf-8"))
    except Exception:
        outline = None
    try:
        if art_file and Path(art_file).exists():
            art = json.loads(Path(art_file).read_text(encoding="utf-8"))
    except Exception:
        art = None

    episodes = script.get("episodes") or []

    # 大纲爽点逐集认领：剧本每集认领大纲要求的爽点类型
    if outline:
        due_by_ep = {}
        for b in (outline.get("beats") or []):
            epn = b.get("episode")
            t = b.get("type")
            if epn is not None and t:
                due_by_ep.setdefault(int(epn), set()).add(t)
        for ep in episodes:
            due = due_by_ep.get(int(ep.get("ep") or 0), set())
            claimed = set(ep.get("beatsClaimed") or [])
            miss = due - claimed
            if miss:
                ep["beatsClaimed"] = sorted(claimed | miss)
                msgs.append(f"第 {ep.get('ep')} 集补爽点认领：{sorted(miss)}")

    # 角色引用对账大纲
    if outline:
        cast_ids = {c.get("id") for c in (outline.get("characters") or []) if c.get("id")}
        for ep in episodes:
            for sc in (ep.get("scenes") or []):
                chars = sc.get("characters") or []
                kept = [c for c in chars if c in cast_ids]
                if len(kept) != len(chars):
                    dropped = sorted(set(chars) - cast_ids)
                    sc["characters"] = kept
                    msgs.append(f"第 {ep.get('ep')} 集 {sc.get('sceneId')} 角色对账：移除未登记角色 {dropped}")
                for b in (sc.get("flow") or []):
                    if not isinstance(b, dict):
                        continue
                    sp = b.get("speaker")
                    if sp and sp not in cast_ids and sp != "VO":
                        b["speaker"] = "VO"
                        msgs.append(f"第 {ep.get('ep')} 集 {sc.get('sceneId')} 说话人「{sp}」非登记角色→画外音")

    # 场景/光照/道具对账美术
    if art:
        scene_map = {s.get("id"): s for s in (art.get("scenes") or [])}
        prop_ids = {p.get("id") for p in (art.get("props") or []) if p.get("id")}
        art_dirty = False
        for ep in episodes:
            for sc in (ep.get("scenes") or []):
                ref = scene_map.get(sc.get("sceneId"))
                if not ref:
                    continue
                lit = sc.get("lighting")
                if isinstance(lit, str) and lit:
                    existing = {l.get("state") for l in (ref.get("lighting") or [])}
                    if lit not in existing:
                        ref.setdefault("lighting", []).append({
                            "state": lit,
                            "prompt": f"Lighting state '{lit}' auto-registered from script usage; keep the scene's established mood and color grade",
                        })
                        art_dirty = True
                        msgs.append(f"第 {ep.get('ep')} 集 {sc.get('sceneId')} 光照「{lit}」登记进美术设定")
                props = sc.get("props") or []
                for pid in props:
                    if not pid or pid in prop_ids:
                        continue
                    # 剧本引用了但美术设定没登记的道具：自动补登进 art.json（而非移除引用），
                    # 让 ③ 美术填充步能拿到骨架、③b 出图能生成。与光照对账同逻辑（双向对齐）。
                    art.setdefault("props", []).append({
                        "id": pid, "name": pid, "summary": "",
                        "scale": "", "anchors": [], "states": [],
                        "relatedScenes": [sc.get("sceneId")], "carriedBy": [],
                        "image": {"prompt": "", "negativePrompt": "", "sheet": "", "tags": []},
                        "usage": {"episodes": [ep.get("ep")], "beats": []},
                    })
                    prop_ids.add(pid)
                    art_dirty = True
                    msgs.append(f"第 {ep.get('ep')} 集 {sc.get('sceneId')} 道具对账：补登未登记道具 {pid} 到美术设定（待③填充提示词）")
        if art_dirty:
            try:
                Path(art_file).write_text(json.dumps(art, ensure_ascii=False, indent=2), encoding="utf-8")
                msgs.append("美术设定已补登光照状态 / 未登记道具")
            except Exception:
                pass

    # hookBeat：兜底 + 冷开场节奏（本集内拍序超出窗口则拨回早拍）
    for ep in episodes:
        hb = ep.get("hookBeat")
        scenes = ep.get("scenes") or []
        beat_count = len(scenes[0].get("flow") or []) if scenes else 0
        valid = (isinstance(hb, list) and len(hb) == 2
                 and isinstance(hb[0], int) and isinstance(hb[1], int)
                 and 1 <= hb[0] <= len(scenes))
        if valid:
            scene = scenes[hb[0] - 1]
            valid = 1 <= hb[1] <= len(scene.get("flow") or [])
        if not valid and beat_count:
            ep["hookBeat"] = [1, 1]
            msgs.append(f"第 {ep.get('ep')} 集补 hookBeat 认领")
            continue
        # 已认领但落点偏晚（本集内拍序 > hookWindow）：拨回本集早拍以满足冷开场门
        if valid:
            hook_window = int((script.get("params") or {}).get("hookWindow", 3) or 3)
            pos = hb[1]
            for i in range(hb[0] - 1):
                pos += len(scenes[i].get("flow") or [])
            if pos > hook_window:
                ep["hookBeat"] = [1, 1]
                msgs.append(f"第 {ep.get('ep')} 集钩子开场偏晚（第 {pos} 拍），hookBeat 认领拨回本集早拍")
    return msgs


def _extend_script_agnes(script_file, problems, cfg, spec):
    """④剧本时长不够时，把实测欠的秒数喂回 LLM，让它在保留原节拍的前提下追加动作节拍。

    让模型按 (ep, sceneId, sceneIndex) 追加 flow 项，由本函数做本地合并——避免整份剧本重生成导致内容丢失。
    """
    if not spec:
        return False, "未配置可用的对话模型（LLM）"
    try:
        script = json.loads(Path(script_file).read_text(encoding="utf-8"))
    except Exception as e:
        return False, f"读取 script.json 失败: {e}"

    need = "\n".join(
        f"- 第 {p['ep']} 集：现在估 {p['est']} 秒 / 目标 {p['target']} 秒，还欠 {p['short']} 秒"
        for p in problems)
    script_json = json.dumps(_with_scene_index(script), ensure_ascii=False, indent=2)

    prompt = f"""你写的短剧剧本有几集时长不够，需要在**不改动已有节拍**的前提下补足。

不足情况：
{need}

估时口径：动作节拍约 2.5 秒/拍，台词约 4.5 字/秒（即每字约 0.22 秒）。
据此把上面欠的秒数换算成要补的节拍数（一般补 {int(round(max(p['short'] for p in problems) / 2.5)) + 2} 拍左右起步）。

下面是当前剧本原文（请照里面的 sceneId 追加，保持人物位置与剧情连贯）：
{script_json}

只输出要**追加**的部分，严格 JSON，不要 Markdown 围栏、不要解释。结构：
```json
{{
  "add": [
    {{
      "ep": 1,
      "sceneIndex": 1,
      "sceneId": "S01",
      "flow": [
        {{"action": "叙述体画面描述，一拍一件事，不许出现引号台词"}},
        {{"speaker": "C01", "line": "台词本体，单句≤35字", "delivery": "表演提示（可省略）"}}
      ]
    }}
  ]
}}
```

硬规则：
1. ep、sceneId、sceneIndex 必须与上面剧本里的完全一致（照抄；sceneIndex 是该场在集内的 1-based 序号，同集重复 sceneId 时用于区分不同场次），不要新造 sceneId
2. 追加的节拍接在该 sceneId 原有 flow 的后面，剧情要顺着往下走，不许复述已有内容
3. flow 项只能有两种：动作项 {{"action": "..."}} 或台词项 {{"speaker": "...", "line": "...", "delivery": "..."}}
4. 每集最后一拍若还是原剧本的收尾，就让它继续保留——不要给结局收尾之后再补内容
5. speaker 必须是原文里出现过的角色 id（C01 格式）；line 单句 ≤35 字
6. 连续对白不要超过四句，中间一定要穿插动作节拍"""

    try:
        content = _llm_chat(prompt, cfg, spec, max_tokens=16384)
    except urllib.error.HTTPError as e:
        return False, f"HTTP {e.code}: {e.read().decode('utf-8', errors='replace')[:300]}"
    except Exception as e:
        return False, str(e)[:300]

    add = _loads_llm(content)
    if not isinstance(add, dict):
        return False, f"补拍 JSON 解析失败（原文前120字符: {str(content)[:120]}）"

    items = add.get("add") if isinstance(add, dict) else None
    if not isinstance(items, list) or not items:
        return False, "补拍返回为空或格式不对"

    # 本地合并：按 ep + sceneId 追加 flow，找不到场景就挂到该集最后一个场景
    eps = script.get("episodes") or []
    added = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            ep_no = int(item.get("ep"))
        except (TypeError, ValueError):
            continue
        flow = item.get("flow")
        if not isinstance(flow, list) or not flow:
            continue
        tgt_ep = next((e for e in eps if int(e.get("ep", -1)) == ep_no), None)
        if tgt_ep is None:
            continue
        scenes = tgt_ep.get("scenes") or []
        if not scenes:
            continue
        sid = str(item.get("sceneId", "")).strip()
        sidx = item.get("sceneIndex")
        try:
            sidx = int(sidx)
        except (TypeError, ValueError):
            sidx = None
        tgt_scene = _match_scene_by_idx(scenes, sid, sidx) or scenes[-1]
        tgt_scene.setdefault("flow", [])
        if not isinstance(tgt_scene["flow"], list):
            tgt_scene["flow"] = []
        tgt_scene["flow"].extend(flow)
        added += len(flow)

    if not added:
        return False, "补拍内容没能合并进剧本（ep / sceneId 对不上）"

    # 补拍的台词可能来自本场次 characters 名单里没有的角色，顺手对齐，避免触发「说话人不在本场」质量门
    _sync_scene_characters(script)

    Path(script_file).write_text(json.dumps(script, ensure_ascii=False, indent=2), encoding="utf-8")
    return True, f"追加 {added} 个节拍"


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


def _build_h3_zh(seg, line_beats):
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
        blocks.append(f"{marker}{cam}，{c.get('shot','')}{dlg}")
    desc = "\n".join(blocks)
    sound = (seg.get("soundscape") or "").strip() or "风声与远处雾气流动声"
    music = (seg.get("music") or "").strip() or "无"
    return f"{align}\n\n整体视听描述：\n{desc}\n\n整体音景：{sound}\n\n非叙事配乐：{music}"


def _validate_board(board_file, script_file, outline_file, cast_file):
    """跑 novel-storyboard validate，返回违规列表（空=通过）。不传 --char-refs，
    以免尚未出齐圣经卡的角色（如父亲）造成假失败。"""
    args = [NODE, str(SKILLS_DIR / "novel-storyboard" / "scripts" / "novel-storyboard.mjs"),
            "validate", str(board_file), "--script", str(script_file)]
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


def _distribute_beats(B, n):
    """把 1..B 连续切成 n 段（每段 [from,to]，1-based，连号不漏）。"""
    if n <= 0:
        return []
    bounds = []
    for j in range(1, n + 1):
        start = (B * (j - 1)) // n + 1
        end = max(start, (B * j) // n)
        bounds.append([start, end])
    bounds[-1][1] = B
    return [(a, b) for a, b in bounds]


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


def _fix_cut(cut, scene_chars, banned, scene_ctx=None):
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
    # 而 ③b 出的场景图以前根本没被任何下游消费，等于美术白花钱。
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
    return {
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


def _build_blocking(names):
    if not names:
        return '空镜，无人物走位。'
    if len(names) == 1:
        return f'{names[0]}居画面中央偏左，正面朝向镜头，身姿微侧。'
    if len(names) == 2:
        return f'{names[0]}居左、{names[1]}居右，相向而立，间距约一臂。'
    return f'{names[0]}居左、{names[1]}居右、{names[2]}立于二人之后，三人相向，构成三角站位。'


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
        try:
            tmp.unlink()
        except Exception:
            pass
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


def _creative_prompt(epno, scenes_ctx, N, cast_info, art_info):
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
        '- frame: 分镜图提示词（中文，必含景别中文词：大远景/全景/中景/特写/大特写，以及角色名如「沈砚」「苏泠」），写构图、姿态、动作瞬间、光线氛围；不要重写外貌长相\n'
        '- shot: Seedance 镜头正文（中文，通用身份，用「一名持石刀的男子」「颈悬素玉坠的女子」这类说法，禁止写角色真名、禁止写秒数/时间、禁止写「镜头1」之类编号、禁止写 {} <> （）符号）\n'
        '- lens: 焦距说明，如 \'50mm 标准，中浅景深\'\n'
        '- cameraPosition: 机位，如 \'沈砚+平视\'\n'
        '- composition: 构图，如 \'三分法\' / \'中心构图\' / \'对角线\' / \'对称\'\n'
        '- eyeline: 视线落点，如 \'对方面部\'\n'
        '- focus: 焦点，如 \'锁定沈砚上半身\'\n'
        '- stability: 稳定性枚举，从 [stable, slight-shake, handheld] 选一\n'
        '- note: 拆解说明（仅当 characters 超过 3 人时必填，其余留空字符串）：用一句话说明同框人物的前后景分组与出场顺序，例如「前排玄衡叟与执法长老对峙，后排死士首领隐于柱后，分组出镜」；≤3 人直接给空字符串 ""\n')
    p.append(f'\n本集共 {N} 个分镜，请严格输出 {N} 个。\n')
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
             '"frame":"全景，沈砚立于崖边","shot":"一名持石刀的男子缓步走向雾中",'
             '"lens":"35mm 广角","cameraPosition":"沈砚+平视","composition":"三分法",'
             '"eyeline":"前方雾气","focus":"锁定沈砚全身","stability":"stable"}, ...]')
    return '\n'.join(p)


def _assemble_episode(epno, sbep, creative, cast_info, line_beats, art_info, banned, seg_sec=10):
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
        bnds = _distribute_beats(len(s['beats']), scene_cuts[si])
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
        sl.update(_fix_cut(cr, scene_chars, banned, art_info.get(sl['sceneId'])))
        # 同框 > 3 人自动补拆解说明（note）：模型漏给或 prompt 未要求时也能过质量门
        if len(sl.get('characters') or []) > 3 and not str(sl.get('note') or '').strip():
            _names = []
            for c in sl['characters']:
                ci = cast_info.get(c)
                _names.append((ci.get('name') if isinstance(ci, dict) else ci) or c)
            sl['note'] = '同框%d人拆解：%s，分组出镜、前后景错开避免同帧拥挤' % (len(_names), '、'.join(_names))
    # 分段：段长上限取「每段时长 × 1.5」，让一段可含 1–2 个分镜、又不会过长
    seg_groups = _group_segments(slots, max_sec=min(int(seg_sec), 15), max_cuts=5)
    segments = []
    seen_scenes = set()
    for gi, grp in enumerate(seg_groups):
        seg_id = f'E{epno:02d}-{gi + 1:02d}'
        scene_idx = grp[0]['sceneIndex']
        scene = next((s for s in scenes if s['sceneIndex'] == scene_idx), None)
        names = [cast_info.get(c, {}).get('name', c)
                 for c in dict.fromkeys(sum((g.get('characters', []) for g in grp), []))]
        # 开场走位：每场第一段用 staging 的走位句（若有），其余段落回落模板，
        # 避免把「开场站位」错配到中后段（staging 只描述开场）
        if scene_idx not in seen_scenes and scene and scene.get('blocking'):
            blocking = scene['blocking']
        else:
            blocking = _build_blocking(names)
        seen_scenes.add(scene_idx)
        sound = '风声与衣料摩擦声，远处水声回荡'
        lb = line_beats.get((epno, scene_idx), [])
        h3 = _build_h3_zh({'cuts': grp, 'soundscape': sound, 'music': '无'}, lb)
        segments.append({'id': seg_id, 'sceneIndex': scene_idx,
                         'blocking': blocking, 'soundscape': sound, 'music': '无',
                         'h3Prompt': h3, 'cuts': grp})
    return segments


def _enrich_agnes_prompts(board, sb):
    """在 board.json 的每个 segment 上内联生成 Agnes 自然语言提示词（agnesPrompt），
    复用 scripts/convert-to-agnes.py 的转换逻辑，免去流水线之外再单独跑一次 CLI。"""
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
                seg["agnesPrompt"] = agnes_prompt_from_segment(seg, scene)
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
            # 锚点只取前 3 条：太多会把提示词塞满，模型反而抓不住重点
            _anchor = "、".join(str(a).strip() for a in _anch[:3] if str(a).strip())
            art_info[sc.get("id")] = {"name": sc.get("name", ""), "lighting": lit or "",
                                      "summary": sc.get("summary", ""), "anchor": _anchor}
    except Exception:
        pass

    banned = set()
    try:
        od = json.loads(Path(outline_file).read_text(encoding="utf-8"))
        for c in od.get("characters", []):
            if c.get("name"):
                banned.add(c["name"])
            for a in c.get("aliases", []):
                banned.add(a)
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

    def _cut_episode(epno, sbep):
        N = _ep_cut_count(sbep, avg_sec=seg_duration)
        prompt = _creative_prompt(epno, sbep["scenes"], N, cast_info, art_info)
        try:
            content = _llm_chat(prompt, cfg, llm_spec, max_tokens=12000, temperature=0.7, tries=3)
        except Exception as e:
            steps.append({"name": "⑦分镜(切镜)", "status": "warn", "stderr": f"LLM 调用失败：{e}"})
            _notify(); return None
        creative = _loads_llm(content)
        if isinstance(creative, dict):
            creative = creative.get("cuts") or creative.get("cuts_flat") or []
        if not isinstance(creative, list):
            creative = []
        return _assemble_episode(epno, sbep, creative, cast_info, line_beats, art_info, banned, seg_sec=seg_duration)

    last_problems = None

    # ── 单集重切模式（regen-episode）：只重切目标集，保留其他集的 segments ──
    if only_ep is not None:
        all_segments = {ep.get("ep"): ep.get("segments") or [] for ep in board.get("episodes") or []}
        target = next((e for e in board.get("episodes") or [] if e.get("ep") == only_ep), None)
        if target and sb.get(only_ep):
            segs = _cut_episode(only_ep, sb[only_ep])
            if segs is not None:
                all_segments[only_ep] = segs
            else:
                steps.append({"name": f"⑦分镜(单集重切 E{only_ep:02d})", "status": "warn",
                              "stderr": "LLM 切镜失败，保留原 segments"})
        else:
            steps.append({"name": f"⑦分镜(单集重切 E{only_ep:02d})", "status": "warn",
                          "stderr": "board 无该集或剧本无对应场景，跳过"})
        for ep in board.get("episodes") or []:
            ep["segments"] = all_segments.get(ep.get("ep"), ep.get("segments") or [])
        board["promptLang"] = "zh"
        _enrich_agnes_prompts(board, sb)
        board_path.write_text(json.dumps(board, ensure_ascii=False, indent=2), encoding="utf-8")
        problems = _validate_board(board_file, script_file, outline_file, cast_file)
        if problems:
            steps.append({"name": f"⑦分镜(单集重切 E{only_ep:02d})", "status": "warn",
                          "stderr": "校验提示：" + "；".join(problems[:6])})
        else:
            n = len(all_segments.get(only_ep, []))
            steps.append({"name": f"⑦分镜(单集重切 E{only_ep:02d})", "status": "ok",
                          "stdout": f"已重切 E{only_ep:02d}，{n} 段"})
        _notify()
        return

    for attempt in range(3):
        all_segments = {}
        for ep in board.get("episodes") or []:
            epno = ep.get("ep")
            sbep = sb.get(epno)
            if not sbep:
                all_segments[epno] = ep.get("segments") or []
                continue
            all_segments[epno] = _cut_episode(epno, sbep)

        for ep in board.get("episodes") or []:
            ep["segments"] = all_segments.get(ep.get("ep"), ep.get("segments") or [])
        board["promptLang"] = "zh"
        _enrich_agnes_prompts(board, sb)
        board_path.write_text(json.dumps(board, ensure_ascii=False, indent=2), encoding="utf-8")

        problems = _validate_board(board_file, script_file, outline_file, cast_file)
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

def generate_videos_for_board(board_file, frames_dir, script_file, cast_dir, cfg, vid_profile, env, steps, _notify, vid_fb="", only_eps=None, job_id=None):
    """⑨ 视频生成：把 board 的 segments 导出 seedance manifest，再逐段出视频。
    only_eps 非空时只重出指定集的视频（用于单集重跑），其余集不动。"""
    import subprocess as _sp
    # 单段硬超时 vs provider 内部预算：预算留 60s 余量给进程启动/写盘，
    # provider_gen 会在预算内自行收尾并把机会让给备用模型，硬超时只作兜底。
    VIDEO_SEG_TIMEOUT = 300
    VIDEO_MAX_WAIT = 240
    # 上游配额耗尽时「90 段串行逐段空等」曾白烧约 100 分钟、产出 0 个 mp4。
    # 连续失败达到阈值就熔断，写一条明确告警，剩下的段留给修好上游后续跑。
    VIDEO_FAIL_CIRCUIT = 5
    frames_dir = Path(frames_dir)
    frames_dir.mkdir(parents=True, exist_ok=True)
    if cfg.get("skip_video_generation", False):
        return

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
            ok = r.returncode == 0
            steps[-1]["status"] = "ok" if ok else "warn"
            steps[-1]["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            steps[-1]["stdout"] = (r.stdout or "")[:2000]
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

    # 优先复用 ⑦分镜内联生成的 agnesPrompt（board.json），免去再单独跑 convert-to-agnes.py
    _board_agnes = {}
    try:
        _b = json.loads(Path(board_file).read_text(encoding="utf-8"))
        for _ep in _b.get("episodes") or []:
            for _sg in _ep.get("segments") or []:
                if _sg.get("agnesPrompt"):
                    _board_agnes[_sg.get("id")] = _sg["agnesPrompt"]
    except Exception:
        pass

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

    # only_eps 过滤：只重出指定集的 segment
    allowed = None
    if only_eps:
        allowed = set()
        try:
            _b = json.loads(Path(board_file).read_text(encoding="utf-8"))
            for _ep in _b.get("episodes") or []:
                if _ep.get("ep") in only_eps:
                    for _sg in _ep.get("segments") or []:
                        allowed.add(_sg.get("id"))
        except Exception:
            allowed = None

    try:
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
        _consec_fail = 0
        for _seg_i, seg in enumerate(manifest):
            seg_id = seg.get("segment", "")
            # 每段的显式检查点：即使某一步的异常被吞掉，也不会继续往下一段烧钱
            _check_cancelled(job_id or _current_job_id(), f"⑨视频-{seg_id}")
            if allowed is not None and seg_id not in allowed:
                continue
            seedance_md = frames_dir / seg_id / "seedance.md"
            prompt_json = frames_dir / seg_id / "agnes-prompt.json"
            if _board_agnes.get(seg_id):
                prompt_json.write_text(json.dumps({"prompt": _board_agnes[seg_id], "refs": {}}, ensure_ascii=False, indent=2), encoding="utf-8")
            elif seedance_md.exists():
                run_checked(job_id, [sys.executable, str(SCRIPTS_DIR / "convert-to-agnes.py"),
                                     "--seedance", str(seedance_md), "--out", str(prompt_json)],
                            timeout=60, env=env, cwd=str(PROJECT_ROOT))
            if prompt_json.exists():
                pobj = json.loads(prompt_json.read_text(encoding="utf-8"))
                prompt_text = pobj.get("prompt", "")
                dur = min(max(int(seg.get("seconds", 10)), 4), 12)
                out_video = frames_dir / f"{seg_id}.mp4"
                # provider_gen 内部对每个片段随机挑一个 key
                # 首帧参考图（可选，config.video_first_frame 默认关）：
                # 把 ③b 出的场景图当首帧，同一场景的分镜空间/光比才锁得住。
                # 默认关是因为部分模型不支持 image 模式；provider_gen 内部有自动回落。
                _ref_args = []
                if cfg.get("video_first_frame"):
                    _sname = _scene_name_by_idx.get(seg.get("sceneIndex"))
                    if _sname:
                        _scp = Path(frames_dir) / "scenes" / f"{_sname}.png"
                        if _scp.exists():
                            _ref_args = ["--ref-image", str(_scp)]
                _step(f"⑨视频-{seg_id}", [sys.executable, str(SCRIPTS_DIR / "provider_gen.py"), "video",
                                          "--profile", vid_profile, "--prompt", prompt_text,
                                          "--out", str(out_video), "--duration", str(dur),
                                          "--resolution", cfg.get("default_resolution", "720P"),
                                          "--fallback-profiles", vid_fb,
                                          "--max-wait", str(VIDEO_MAX_WAIT),
                                          *_ref_args], timeout=VIDEO_SEG_TIMEOUT)
                # 连续失败熔断：上游配额耗尽 / 队列满时逐段空等只会白烧数小时。
                # 必须在 ⑨质感 step 插入之前读 steps[-1]，否则读到的是质感步骤。
                _vstat = steps[-1].get("status")
                if _vstat == "ok":
                    _consec_fail = 0
                else:
                    _consec_fail += 1
                    if _consec_fail >= VIDEO_FAIL_CIRCUIT:
                        _verr = (steps[-1].get("stderr") or steps[-1].get("stdout") or "")[:220]
                        steps.append({
                            "name": "⑨视频·熔断",
                            "status": "warn",
                            "stderr": (f"连续 {_consec_fail} 段视频生成失败，最后一因：{_verr}。"
                                       f"视频上游多半是配额耗尽 / 队列满，已跳过余下 "
                                       f"{max(0, len(manifest) - _seg_i - 1)} 段，避免逐段空等。"
                                       "修好上游后可用「单集重跑」续跑，或勾「跳过视频生成」先出关键帧。"),
                        })
                        _notify()
                        break
                # ⑨后加：若 video_grade 开，则对单段再叠加电影质感（_GRADE 三层：eq + vignette + noise）
                if cfg.get("video_grade", True):
                    vid_path = out_video.resolve()
                    _ffmpeg = _find_ffmpeg()
                    if _ffmpeg:
                        _step(f"⑨质感-{seg_id}", [])
                        _grade_single_clip(_ffmpeg, vid_path, vid_path, steps, f"⑨质感-{seg_id}", True)
                    else:
                        steps.append({"name": f"⑨质感-{seg_id}", "status": "warn",
                                      "stderr": "未找到 ffmpeg，跳过单段重编码"})
    except _PipelineCancelled:
        steps.append({"name": "⑨视频生成", "status": "cancelled", "stderr": "任务已取消"})
        _notify()
        raise
    except Exception as e:
        steps.append({"name": "⑨视频生成", "status": "error", "stderr": str(e)[:300]})
        _notify()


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
        # 可选：把每镜头 task 记录写入 SQLite（供「重试失败」使用）。库不可用时自动跳过。
        if job_id:
            args += ["--jobdb", str(JOBS_DIR / "jobs.db"), "--job-id", str(job_id)]
        env["AGNES_API_KEY"] = agnes_pool.pick() if agnes_pool else (os.environ.get("AGNES_API_KEY") or "")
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
    cast_dir = output_path / "cast"
    frames = output_path / "frames"
    jobs = []
    # 注意：各「独立报告」渲染器把 HTML 输出到 stdout，需要本函数写盘（write_stdout=True）；
    # 而 shuohao-report 的 report.mjs 自己把汇总 HTML 写到 --out 文件、stdout 仅打印进度日志，
    # 因此不能再用 r.stdout 覆盖它（否则会把 1MB 汇总报告覆盖成几行日志）。
    # job 三元组 = (args, 输出路径, 是否把 stdout 写入输出路径)
    # ① 分镜独立报告 → storyboard/ 子目录（归位，不再覆盖根 report.html）
    if board.exists() and script_json.exists():
        (output_path / "storyboard").mkdir(parents=True, exist_ok=True)
        args = [NODE, str(SKILLS_DIR / "novel-storyboard" / "scripts" / "novel-storyboard.mjs"),
                "render", str(board), "--script", str(script_json), "--html", "--frames", str(frames)]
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
    # ③ 汇总总报告 → 根 report.html（shuohao-report 把各段渲染合成单页，前端「打开报告」指向它）
    #    给了哪几段就出哪几个面板；缺某段不影响其它面板。SHUOHAO_SKILLS_DIR 必须指向项目 skills/。
    #    write_stdout=False：report.mjs 已自写 --out 文件，stdout 是进度日志，不能再覆盖。
    pane_args = [NODE, str(SKILLS_DIR / "shuohao-report" / "scripts" / "report.mjs"),
                 "--out", str(output_path / "report.html"), "--lang", "zh"]
    pane_present = False
    if outline_json.exists():
        pane_args += ["--outline", str(outline_json)]; pane_present = True
    if cast_json.exists():
        pane_args += ["--cast", str(cast_json)]; pane_present = True
    if art_json.exists():
        pane_args += ["--art", str(art_json)]; pane_present = True
    if script_json.exists():
        pane_args += ["--script", str(script_json)]; pane_present = True
    if board.exists():
        pane_args += ["--storyboard", str(board)]; pane_present = True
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
