#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SQLite 任务状态库 —— **任务状态的唯一持久化数据源**。

设计原则（与 huobao-drama 思路一致，但仅借架构不借代码，CC BY-NC-SA 4.0 合规）：
- 表：jobs / projects / episodes / characters / shots / assets / tasks / meta
  - jobs       顶层任务（状态、配置、步骤、错误、主子层级），server.py 只从这里读写
  - episodes   每集元数据
  - characters 角色 → 文件夹 / 圣经卡 映射（供 @角色名 解析 + 素材库筛选）
  - shots      镜头目录（每个镜头一行）
  - assets     生成产物（图/视频/十视图/场景）含缩略图/海报帧路径
  - tasks      每个镜头的执行记录：pending/running/failed/success + 错误 + 重试次数
  - meta       一次性迁移标记（键值对）
- 单源切换（2026-11-06）：`.jobs/*.json` 不再作为权威来源、也不再被写入，
  只在首次切换时读一次、把权威记录灌进 jobs 表；DB 里其余历史镜像标
  `archived=1` 软归档（列表默认不显示，数据不删除）。`meta.json_consolidated`
  保证收敛只跑一次。
- 所有写操作都包在 try/except + 可重入锁里：多线程（HTTP 请求 / worker / 看门狗）
  共用一个连接时串行化，且 DB 故障不向调用方抛异常。
- 运行时字段（`_thread` / `_cancel` 等 `_` 前缀）由 server.py 留在内存缓存，
  upsert_job 只取白名单字段，绝不会试图序列化 Thread 对象。

仅用标准库（sqlite3 / json / time / threading），无第三方依赖。
"""

import json
import os
import sqlite3
import threading
import time


_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id               TEXT PRIMARY KEY,
    status           TEXT,
    output_rel       TEXT,
    output_dir       TEXT,
    config_json      TEXT,
    started_at       TEXT,
    finished_at      TEXT,
    last_update      REAL,
    fallback_enabled INTEGER,
    fallback_restarts INTEGER,
    errors_json      TEXT,
    warnings_json    TEXT,
    steps_json       TEXT,
    novel_text       TEXT,
    parent_id        TEXT,          -- 主任务 id；分步任务/续跑任务挂在主任务下
    run_kind         TEXT,          -- main=主任务 / stage=六步向导分步 / restart=续跑重跑
    stage_plan       TEXT,          -- 分步任务本次跑的阶段（JSON 数组）
    mode             TEXT,          -- auto=一键成片 / step=步进手动（两种运行模式并存）
    archived         INTEGER DEFAULT 0,  -- 1=历史镜像软归档，列表默认不显示但数据保留
    usage_json       TEXT,          -- P0-3 usage 汇总（token/调用次数，JSON；缺则 {}
    lane             TEXT           -- 支路口径：drama / talk / reverse / persona（缺省按 drama）
);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS projects (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    key        TEXT UNIQUE,
    name       TEXT,
    root       TEXT,
    created_at REAL
);

CREATE TABLE IF NOT EXISTS episodes (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id     TEXT,
    ep_index   INTEGER,
    title      TEXT,
    scene_idx  INTEGER
);

CREATE TABLE IF NOT EXISTS characters (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id     TEXT,
    name       TEXT,
    folder     TEXT,
    asset_json TEXT
);

CREATE TABLE IF NOT EXISTS shots (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id     TEXT,
    shot_key   TEXT UNIQUE,
    ep_index   INTEGER,
    seg_id     TEXT,
    cut_idx    INTEGER,
    kind       TEXT,
    char_names TEXT,
    created_at REAL
);

CREATE TABLE IF NOT EXISTS assets (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id      TEXT,
    kind        TEXT,
    char_or_shot TEXT,
    path        TEXT,
    thumb_path  TEXT,
    poster_path TEXT,
    created_at  REAL
);

CREATE TABLE IF NOT EXISTS tasks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id      TEXT,
    shot_key    TEXT,
    action      TEXT,
    status      TEXT,
    error       TEXT,
    retries     INTEGER,
    output_path TEXT,
    created_at  REAL,
    updated_at  REAL
);
CREATE INDEX IF NOT EXISTS idx_tasks_job     ON tasks(job_id);
CREATE INDEX IF NOT EXISTS idx_tasks_shot    ON tasks(shot_key);
CREATE INDEX IF NOT EXISTS idx_tasks_status  ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_shots_job     ON shots(job_id);
CREATE INDEX IF NOT EXISTS idx_assets_job    ON assets(job_id);
CREATE INDEX IF NOT EXISTS idx_chars_job     ON characters(job_id);
CREATE INDEX IF NOT EXISTS idx_eps_job       ON episodes(job_id);
-- jobs 的 parent_id / output_rel / archived 索引不放在这里：老库此时还没补这些列，
-- executescript 遇到 "no such column: parent_id" 会整段抛异常，让 JobDB.ok=False，
-- 之后所有 upsert 都被静默吞掉（表现为「SQLite 根本没在存」）。
-- 这些索引改到补列之后单独创建，见 __init__。
"""


def _now():
    return time.time()


# SQLite 故障日志：30 秒限流，避免磁盘满/库锁定时每条 SQL 都写一行把日志撑爆。
# 只追加、不抛出——原有「DB 故障降级、不中断流水线」的语义保持不变。
_DB_LOG_LAST = 0.0
_DB_LOG_MIN_GAP = 30.0


def _log_db_error(op, sql, exc, *, now=None, log_path=None):
    """把 SQLite 异常落到 .jobs/jobdb-error.log；失败静默，绝不向上抛。

    ``now`` / ``log_path`` 仅供自测注入，生产调用一律用默认值。
    返回是否真的写了一条（限流期内返回 False）。
    """
    global _DB_LOG_LAST
    t = time.monotonic() if now is None else now
    if t - _DB_LOG_LAST < _DB_LOG_MIN_GAP:
        return False
    _DB_LOG_LAST = t
    try:
        if log_path is None:
            d = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".jobs")
            os.makedirs(d, exist_ok=True)
            log_path = os.path.join(d, "jobdb-error.log")
        with open(log_path, "a", encoding="utf-8") as f:
            f.write("%s [%s] %s: %s\n" % (
                time.strftime("%Y-%m-%d %H:%M:%S"), op,
                str(sql)[:160].replace("\n", " "), str(exc)[:240]))
        return True
    except Exception:
        return False


class JobDB:
    """轻量 SQLite 封装。失败静默（不中断流水线）。"""

    def __init__(self, db_path):
        self.db_path = str(db_path)
        # 单连接被 HTTP 线程 / pipeline worker / 看门狗共用，sqlite3 不允许同一
        # connection 上的并发 cursor 交错；全部读写串行化（RLock 支持嵌套调用）。
        self._lock = threading.RLock()
        self._last_error = ""
        try:
            os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
            # busy_timeout 显式拉长：WAL 下多进程/多线程同时写时，默认的 5s
            # 太容易撞 database is locked，而 _exec 会静默吞掉这个错误 → 丢状态。
            self._conn = sqlite3.connect(self.db_path, timeout=15,
                                         check_same_thread=False)
            self._conn.execute("PRAGMA busy_timeout=15000")
            self._conn.execute("PRAGMA journal_mode=WAL")
            # P44：WAL 下默认 synchronous=FULL，每次 commit 都要等一次 fsync。实测提交期
            # 「落库」一段 685ms 墙钟、本线程 CPU 0ms —— 时间全花在等盘上（机器同时跑
            # 别的东西时更糟）。WAL + NORMAL 只在 checkpoint 时 fsync：掉电最多丢最后几条
            # 提交（库里仍是完整一致的状态），而这里的「最后几条」还有 webapp/.jobs/*.json
            # 镜像做第二份，启动对账会补回来。要旧行为可 SHUOHAO_DB_SYNC=FULL。
            _sync_pragma = "FULL" if os.environ.get("SHUOHAO_DB_SYNC", "").upper() == "FULL" else "NORMAL"
            self._conn.execute("PRAGMA synchronous=%s" % _sync_pragma)
            self._conn.executescript(_SCHEMA)
            # 老库没有层级/归档三列：CREATE TABLE IF NOT EXISTS 不会改已有表，必须显式补列。
            # 逐列探测，重复启动/多进程同时启动都不会报错。
            _cols = {r[1] for r in self._conn.execute("PRAGMA table_info(jobs)").fetchall()}
            for _col, _ddl in (("parent_id", "TEXT"), ("run_kind", "TEXT"),
                               ("stage_plan", "TEXT"), ("mode", "TEXT"),
                               ("archived", "INTEGER DEFAULT 0"),
                               ("usage_json", "TEXT"),
                               # 支路口径（2026-12-20）：此前 lane 只活在内存里，服务一重启
                               # row_to_job 就没这个键 → 口播任务被当成 drama，续跑也会走错管线。
                               ("lane", "TEXT")):
                if _col not in _cols:
                    try:
                        self._conn.execute("ALTER TABLE jobs ADD COLUMN %s %s" % (_col, _ddl))
                    except Exception:
                        # 并发启动/被别的进程锁住时不要拖垮整个 JobDB
                        pass
            # 补列完成后才能建依赖新列的索引；逐个容错，索引失败不影响主流程
            for _idx in ("CREATE INDEX IF NOT EXISTS idx_jobs_parent ON jobs(parent_id)",
                         "CREATE INDEX IF NOT EXISTS idx_jobs_output ON jobs(output_rel)",
                         "CREATE INDEX IF NOT EXISTS idx_jobs_archived ON jobs(archived)"):
                try:
                    self._conn.execute(_idx)
                except Exception:
                    pass
            self._conn.commit()
            self.ok = True
        except Exception as e:  # pragma: no cover
            self._conn = None
            self.ok = False
            self._last_error = str(e)[:200]
            _log_db_error("init", _SCHEMA[:120], e)

    # ── 底层 ──────────────────────────────────────────────
    def _exec(self, sql, params=()):
        if not self.ok:
            return False
        with self._lock:
            try:
                self._conn.execute(sql, params)
                self._conn.commit()
                return True
            except Exception as e:
                self._last_error = str(e)[:200]
                _log_db_error("exec", sql, e)
                try:
                    self._conn.rollback()
                except Exception:
                    pass
                return False

    def _query(self, sql, params=()):
        if not self.ok:
            return []
        with self._lock:
            try:
                cur = self._conn.execute(sql, params)
                cols = [d[0] for d in cur.description]
                return [dict(zip(cols, row)) for row in cur.fetchall()]
            except Exception as e:
                self._last_error = str(e)[:200]
                _log_db_error("query", sql, e)
                return []

    def close(self):
        if getattr(self, "_conn", None) is not None:
            with self._lock:
                try:
                    self._conn.close()
                except Exception:
                    pass
                self._conn = None
                self.ok = False

    # ── jobs ──────────────────────────────────────────────
    def upsert_job(self, job):
        """job 为 server.py 中内存 job dict 的脱敏子集。"""
        if not str(job.get("id") or "").strip():
            # id 是主键，空 id 写进去就是一行谁也用不到的脏数据（列表/统计里还有它）。
            self._last_error = "upsert_job: empty id"
            return False
        data = {
            "id": job.get("id", ""),
            "status": job.get("status"),
            "output_rel": job.get("output_rel", ""),
            "output_dir": job.get("output_dir", ""),
            "config_json": json.dumps(job.get("config") or {}, ensure_ascii=False),
            "started_at": job.get("started_at", ""),
            "finished_at": job.get("finished_at") or "",
            "last_update": float(job.get("last_update", 0) or 0),
            "fallback_enabled": 1 if job.get("fallback_enabled") else 0,
            "fallback_restarts": int(job.get("fallback_restarts", 0) or 0),
            "errors_json": json.dumps(job.get("errors") or [], ensure_ascii=False),
            "warnings_json": json.dumps(job.get("warnings") or [], ensure_ascii=False),
            "steps_json": json.dumps(job.get("steps") or [], ensure_ascii=False),
            "novel_text": job.get("novel_text") or "",
            "parent_id": job.get("parent_id") or "",
            "run_kind": job.get("run_kind") or "main",
            "stage_plan": json.dumps(job.get("stage_plan") or [], ensure_ascii=False),
            "mode": job.get("mode") or "auto",
            "archived": int(job.get("archived", 0) or 0),
            "usage_json": json.dumps(job.get("usage") or {}, ensure_ascii=False),
            "lane": job.get("lane") or "drama",
        }
        sql = (
            "INSERT INTO jobs(id,status,output_rel,output_dir,config_json,started_at,"
            "finished_at,last_update,fallback_enabled,fallback_restarts,errors_json,"
            "warnings_json,steps_json,novel_text,parent_id,run_kind,stage_plan,mode,archived,usage_json,lane) VALUES("
            ":id,:status,:output_rel,:output_dir,:config_json,:started_at,:finished_at,"
            ":last_update,:fallback_enabled,:fallback_restarts,:errors_json,"
            ":warnings_json,:steps_json,:novel_text,:parent_id,:run_kind,:stage_plan,:mode,:archived,:usage_json,:lane) "
            "ON CONFLICT(id) DO UPDATE SET "
            "status=excluded.status,output_rel=excluded.output_rel,output_dir=excluded.output_dir,"
            "config_json=excluded.config_json,started_at=excluded.started_at,finished_at=excluded.finished_at,"
            "last_update=excluded.last_update,fallback_enabled=excluded.fallback_enabled,"
            "fallback_restarts=excluded.fallback_restarts,errors_json=excluded.errors_json,"
            "warnings_json=excluded.warnings_json,steps_json=excluded.steps_json,"
            "novel_text=excluded.novel_text,parent_id=excluded.parent_id,"
            "run_kind=excluded.run_kind,stage_plan=excluded.stage_plan,"
            "mode=excluded.mode,archived=excluded.archived,usage_json=excluded.usage_json,"
            "lane=excluded.lane"
        )
        return self._exec(sql, data)

    @staticmethod
    def row_to_job(row):
        """把数据库行还原成 server.py 的内存 job dict（JSON 列反序列化）。"""
        def _j(key, default):
            try:
                v = json.loads(row.get(key) or "")
                return v if v is not None else default
            except Exception:
                return default
        return {
            "id": row.get("id") or "",
            "status": row.get("status") or "",
            "output_rel": row.get("output_rel") or "",
            "output_dir": row.get("output_dir") or "",
            "config": _j("config_json", {}),
            "started_at": row.get("started_at") or "",
            "finished_at": row.get("finished_at") or "",
            "last_update": float(row.get("last_update") or 0),
            "fallback_enabled": bool(row.get("fallback_enabled")),
            "fallback_restarts": int(row.get("fallback_restarts") or 0),
            "errors": _j("errors_json", []),
            "warnings": _j("warnings_json", []),
            "steps": _j("steps_json", []),
            "novel_text": row.get("novel_text") or "",
            "parent_id": row.get("parent_id") or "",
            "run_kind": row.get("run_kind") or "main",
            "stage_plan": _j("stage_plan", []),
            "mode": row.get("mode") or "auto",
            "archived": int(row.get("archived") or 0),
            "usage": _j("usage_json", {}),
            # 老库（lane 列刚补上）里这一列是 NULL → 只有显式写了才保留，
            # 否则留给上层按 ".lane" 文件/默认 drama 兜底。
            "lane": (row.get("lane") or ""),
        }

    def get_job(self, jid):
        """原始行（供调用方看列名/做统计）。要内存 dict 用 get_active_job。"""
        rows = self._query("SELECT * FROM jobs WHERE id=?", (jid,))
        return rows[0] if rows else None

    def get_active_job(self, jid):
        rows = self._query("SELECT * FROM jobs WHERE id=? AND archived=0", (jid,))
        return self.row_to_job(rows[0]) if rows else None

    def list_jobs(self):
        """全部原始行（含归档），供 /api/tasks 等按 id 做统计映射。"""
        return self._query("SELECT * FROM jobs ORDER BY last_update DESC, id DESC")

    def list_active_jobs(self, include_archived=False):
        """任务列表的权威来源：默认只返回未归档记录。"""
        sql = ("SELECT * FROM jobs " + ("" if include_archived else "WHERE archived=0 ")
               + "ORDER BY last_update DESC, id DESC")
        return [self.row_to_job(r) for r in self._query(sql)]

    def active_job_count(self):
        rows = self._query("SELECT COUNT(*) AS n FROM jobs WHERE archived=0")
        return rows[0]["n"] if rows else 0

    def reap_orphan_rows(self, note=""):
        """收掉库里两类启动清理摸不到的脏记录，返回 (收掉的running, 删掉的空id行)。

        ① 归档记录不进内存（jobs.reload 只加载 active），server.py 那段「僵尸 running
           标 error」的循环遍历的是内存，永远碰不到它们 —— 2025-11 那 3 条就是这么
           在库里躺了一个月，统计/看板上一直算「运行中」。
        ② 主键为空的记录不可能被任何 API 引用到，纯垃圾行（曾有一次 upsert 传了空 id）。
        """
        note = note or "任务在上一次服务进程退出时被中断（非正常结束），进度已保留，可重新发起"
        reaped = 0
        for row in self._query("SELECT id, errors_json FROM jobs WHERE status='running' AND archived=1"):
            try:
                errs = json.loads(row.get("errors_json") or "[]")
                if not isinstance(errs, list):
                    errs = []
            except Exception:
                errs = []
            errs.append(note)
            if self._exec(
                "UPDATE jobs SET status='error', "
                "finished_at=COALESCE(NULLIF(finished_at,''), ?), errors_json=? WHERE id=?",
                (time.strftime("%Y-%m-%d %H:%M:%S"), json.dumps(errs, ensure_ascii=False), row["id"]),
            ):
                reaped += 1
        # _exec 只回「语句跑没跑成功」，不代表删到了行；先数一遍再删，否则日志会
        # 永远谎报「1 条空 id 已删」（本轮实测踩到：库里其实早就没有空 id 了）。
        _cnt = self._query("SELECT COUNT(*) AS n FROM jobs WHERE id='' OR id IS NULL")
        dropped = 0
        if _cnt and _cnt[0]["n"]:
            dropped = 1 if self._exec("DELETE FROM jobs WHERE id='' OR id IS NULL") else 0
        return reaped, dropped

    # ── meta（一次性迁移标记）────────────────────────────
    def get_meta(self, key, default=""):
        rows = self._query("SELECT value FROM meta WHERE key=?", (key,))
        return rows[0]["value"] if rows else default

    def set_meta(self, key, value):
        return self._exec(
            "INSERT INTO meta(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))

    def consolidate_from_json(self, jobs_dir):
        """单源切换的一次性收敛：JSON 里的任务成为唯一 active 集合。

        旧架构是「JSON 权威 + SQLite 并行镜像」，两边数量会漂移（本机 SQLite
        有 28 条早期镜像，JSON 只剩 2 条）。切成单源后若直接读 DB，列表会
        突然冒出 26 条用户早就不关心的老任务。这里把 DB 里所有记录软归档，
        再用 JSON 覆盖出 active 记录 —— 数据一条不删，列表保持用户熟悉的两条。
        meta.json_consolidated 保证只跑一次；之后 JSON 完全不再参与。
        """
        if self.get_meta("json_consolidated") == "1":
            return (0, 0, False)
        import glob
        authoritative = {}
        for fp in glob.glob(os.path.join(str(jobs_dir), "*.json")):
            try:
                with open(fp, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                continue
            jid = data.get("id") or os.path.splitext(os.path.basename(fp))[0]
            data["id"] = jid
            data["archived"] = 0
            authoritative[jid] = data
        before = self.job_count()
        if before:
            self._exec("UPDATE jobs SET archived=1 WHERE archived=0")
        for data in authoritative.values():
            self.upsert_job(data)
        self.set_meta("json_consolidated", "1")
        archived = self.job_count() - self.active_job_count()
        return (len(authoritative), max(0, archived), True)

    def delete_job(self, jid):
        # jobs 表主键列名是 id（其余明细表才是 job_id）。以前把 jobs 一起塞进
        # "WHERE job_id=?" 循环，SQLite 报 no such column 又被 _exec 静默吞掉，
        # 结果「删任务」只删了 JSON，SQLite 里永远留一条残影。
        # 一个事务删干净：以前 6 条语句各自 commit，中途失败会留下「主记录
        # 已删、明细还在」的半删状态。
        if not self.ok:
            return False
        with self._lock:
            try:
                self._conn.execute("DELETE FROM jobs WHERE id=?", (jid,))
                for t in ("episodes", "characters", "shots", "assets", "tasks"):
                    self._conn.execute("DELETE FROM %s WHERE job_id=?" % t, (jid,))
                self._conn.commit()
                return True
            except Exception as e:
                self._last_error = str(e)[:200]
                _log_db_error("delete_job jid=%s" % jid, "DELETE FROM jobs", e)
                try:
                    self._conn.rollback()
                except Exception:
                    pass
                return False

    def job_count(self):
        rows = self._query("SELECT COUNT(*) AS n FROM jobs")
        return rows[0]["n"] if rows else 0

    # ── projects ──────────────────────────────────────────
    def set_project(self, key, name, root):
        sql = ("INSERT INTO projects(key,name,root,created_at) VALUES(?,?,?,?) "
               "ON CONFLICT(key) DO UPDATE SET name=excluded.name, root=excluded.root")
        return self._exec(sql, (key, name, root, _now()))

    # ── episodes / characters ─────────────────────────────
    def upsert_episode(self, job_id, ep_index, title, scene_idx):
        self._exec("DELETE FROM episodes WHERE job_id=? AND ep_index=?",
                   (job_id, ep_index))
        return self._exec(
            "INSERT INTO episodes(job_id,ep_index,title,scene_idx) VALUES(?,?,?,?)",
            (job_id, ep_index, title, scene_idx))

    def upsert_character(self, job_id, name, folder, asset_json=None):
        self._exec("DELETE FROM characters WHERE job_id=? AND name=?",
                   (job_id, name))
        return self._exec(
            "INSERT INTO characters(job_id,name,folder,asset_json) VALUES(?,?,?,?)",
            (job_id, name, folder,
             json.dumps(asset_json or {}, ensure_ascii=False)))

    def list_characters(self, job_id):
        return self._query("SELECT * FROM characters WHERE job_id=?", (job_id,))

    # ── shots ─────────────────────────────────────────────
    def upsert_shot(self, job_id, shot_key, ep_index, seg_id, cut_idx, kind,
                    char_names=None):
        self._exec("DELETE FROM shots WHERE shot_key=?", (shot_key,))
        return self._exec(
            "INSERT INTO shots(job_id,shot_key,ep_index,seg_id,cut_idx,kind,char_names,created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (job_id, shot_key, ep_index, seg_id, cut_idx, kind,
             json.dumps(char_names or [], ensure_ascii=False), _now()))

    # ── assets ────────────────────────────────────────────
    def upsert_asset(self, job_id, kind, char_or_shot, path, thumb_path=None,
                     poster_path=None):
        return self._exec(
            "INSERT INTO assets(job_id,kind,char_or_shot,path,thumb_path,poster_path,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (job_id, kind, char_or_shot, path, thumb_path, poster_path, _now()))

    def list_assets(self, job_id, kind=None):
        if kind:
            return self._query(
                "SELECT * FROM assets WHERE job_id=? AND kind=? ORDER BY id",
                (job_id, kind))
        return self._query("SELECT * FROM assets WHERE job_id=? ORDER BY id", (job_id,))

    # ── tasks（重试底座）──────────────────────────────────
    def upsert_task(self, job_id, shot_key, action, status, error=None,
                    retries=0, output_path=None):
        """每条镜头 × 每个动作一行。按 (job_id, shot_key, action) 更新。

        SELECT 判定 + INSERT/UPDATE 必须在同一把锁内完成：以前 _query 与 _exec
        分两次拿锁，两个任务线程可同时看到「没有这一行」并各插一条重复记录。
        """
        if not self.ok:
            return False
        now = _now()
        with self._lock:
            try:
                cur = self._conn.execute(
                    "SELECT id, retries FROM tasks WHERE job_id=? AND shot_key=? AND action=?",
                    (job_id, shot_key, action))
                rows = cur.fetchall()
                if rows:
                    tid = rows[0][0]
                    prev_retries = rows[0][1] or 0
                    new_retries = max(prev_retries, retries)
                    self._conn.execute(
                        "UPDATE tasks SET status=?, error=?, retries=?, output_path=?, updated_at=? "
                        "WHERE id=?",
                        (status, error, new_retries, output_path, now, tid))
                else:
                    self._conn.execute(
                        "INSERT INTO tasks(job_id,shot_key,action,status,error,retries,output_path,created_at,updated_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?)",
                        (job_id, shot_key, action, status, error, retries,
                         output_path, now, now))
                self._conn.commit()
                return True
            except Exception as e:
                self._last_error = str(e)[:200]
                _log_db_error("upsert_task %s/%s" % (job_id, shot_key),
                              "UPSERT tasks", e)
                try:
                    self._conn.rollback()
                except Exception:
                    pass
                return False

    def get_failed_tasks(self, job_id, action=None):
        if action:
            return self._query(
                "SELECT * FROM tasks WHERE job_id=? AND action=? AND status='failed' "
                "ORDER BY shot_key", (job_id, action))
        return self._query(
            "SELECT * FROM tasks WHERE job_id=? AND status='failed' ORDER BY shot_key",
            (job_id,))

    def get_tasks(self, job_id, action=None):
        if action:
            return self._query(
                "SELECT * FROM tasks WHERE job_id=? AND action=? ORDER BY shot_key",
                (job_id, action))
        return self._query(
            "SELECT * FROM tasks WHERE job_id=? ORDER BY shot_key", (job_id,))

    def task_stats(self, job_id):
        rows = self._query(
            "SELECT status, COUNT(*) AS n FROM tasks WHERE job_id=? GROUP BY status",
            (job_id,))
        return {r["status"]: r["n"] for r in rows}

    # ── 迁移：从 .jobs/*.json 导入 ─────────────────────────
    def migrate_from_jobs_dir(self, jobs_dir):
        """库为空时，把历史 .jobs/*.json 灌进 jobs 表。返回导入数量。"""
        if self.job_count() > 0:
            return 0
        import glob
        count = 0
        for fp in glob.glob(os.path.join(str(jobs_dir), "*.json")):
            try:
                with open(fp, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                continue
            jid = data.get("id") or os.path.splitext(os.path.basename(fp))[0]
            data["id"] = jid
            if self.upsert_job(data):
                count += 1
        return count


if __name__ == "__main__":
    import sys
    here = os.path.dirname(os.path.abspath(__file__))
    db = JobDB(os.path.join(here, ".jobs", "jobs.db"))
    n = db.migrate_from_jobs_dir(os.path.join(here, ".jobs"))
    print("ok=%s migrated=%d total_jobs=%d" % (db.ok, n, db.job_count()))
