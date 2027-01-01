"""探活账的汇总索引（P170）：491 条任务里只有 16 条真的探过。

## 问题

列表每一行现在要问两次磁盘：`job_frames_dead(jid)` 与 `job_frames_dead_n(jid)`，
各自 `_alive_doc()` 一次 —— 也就是**同一份 `.alive` 被 open 两遍**，而 475 条
根本没有这份文件，于是变成 862 次"问一下在不在"。实测（新进程、冷目录项）：

    第一次问（dead）     4002 ms
    第二次问（dead_n）   1005 ms
    合计                 5.0 秒，全部花在找 862 个里不存在的 846 个

命中率 3%（16/491），却按 100% 付费。这就是这一批要收的口子。

## 做法

1. 索引 build 的时候**不逐个问**：`.alive` 全在 `.jobs` 这一层，一次
   `os.scandir` 就能把 16 个都列出来（一次目录读，几毫秒），不用 491 次 `is_file`。
2. 写入侧（`job_runtime.frames_alive_mark` 写完 `.alive`）顺手登记一行，索引
   从此跟着走，不需要谁去扫。
3. 列表侧一条任务**只查一次**，两个字段一起出：`ok(jid)` 返回
   `(dead, dead_n, at)`，不再让同一个文件被读两遍。

## 边界

- 索引里没有 = "没探过"，不是"探过且通"。这条不能反。
- 索引文件在、条目不在，就**不再**去问磁盘（这正是省下来的那 862 次）。
  要逐个真问的场合（排查、单测）用 `SHUOHAO_NO_ALIVE_INDEX=1`。
- 索引按任务 id 记，任务被删就 prune；条目数超过上限按最旧丢。
"""

import os
import time
from pathlib import Path

import file_index

NAME = "alive_index.json"
VER = 1
MAX_ROWS = 4000

# 本轮统计：问了多少次、其中多少次真的找到了文件（给诊断用）
_STAT = {"asked": 0, "hit": 0, "built": 0}


def jobs_dir():
    return Path(__file__).resolve().parent / ".jobs"


def path_of(jobs_dir_=None):
    return Path(jobs_dir_ or jobs_dir()) / NAME


def on():
    """索引开关（默认开）。关掉就退回"逐个 is_file"，只在排查时用。"""
    return str(os.environ.get("SHUOHAO_NO_ALIVE_INDEX", "") or "").strip().lower() \
        not in ("1", "true", "on", "yes")


def _empty():
    return {"v": VER, "entries": {}}


def load(jobs_dir_=None):
    return file_index.load(path_of(jobs_dir_), VER, _empty)


def build_from_dir(jobs_dir_=None):
    """一次 scandir 把已有 `.alive` 全读进来。返回条数。

    这是**唯一**允许"看目录"的地方：`.jobs` 这一层文件不多（几百），
    一次 scandir 就够；而不是对 491 个任务名逐个 stat。
    """
    d = Path(jobs_dir_ or jobs_dir())
    idx = _empty()
    ent = idx["entries"]
    try:
        with os.scandir(str(d)) as it:
            for e in it:
                n = e.name
                if not n.endswith(".alive") or not e.is_file():
                    continue
                try:
                    import json
                    doc = json.loads(Path(e.path).read_text(encoding="utf-8") or "{}")
                except Exception:
                    continue
                if not isinstance(doc, dict) or "ok" not in doc:
                    continue
                ent[n[:-6]] = _row(doc)
    except Exception:
        return 0
    _STAT["built"] = len(ent)
    if ent:
        save(idx, jobs_dir_)
    return len(ent)


def _row(doc):
    dead = doc.get("dead") or []
    try:
        n = len(dead)
    except TypeError:
        n = 0
    return {"ok": bool(doc.get("ok")), "dead_n": int(n),
            "at": str(doc.get("at") or ""),
            "by": str(doc.get("by") or ""),
            "picks": len(doc.get("picks") or [])}


def _ensure(jobs_dir_=None):
    """索引还没建过就先建一次（scandir，几毫秒）。"""
    p = path_of(jobs_dir_)
    if p.is_file():
        return load(jobs_dir_)
    idx = _empty()
    idx["entries"] = {}
    build_from_dir(jobs_dir_)
    return load(jobs_dir_)


def ok(job_id, jobs_dir_=None, idx=None):
    """一条任务的探活结论 → `(dead, dead_n, at)`。没探过一律 `(None, None, "")`。

    `idx` 传已 `load()` 好的那份，一次列表里 491 行只读一遍索引 —— 每次现读会让
    491 行各 stat 一次文件（实测 1546 ms，全在问"这个文件变了没"）。
    """
    if not on():
        try:
            import job_runtime as _jr
            d = _jr.job_frames_dead(job_id)
            n = _jr.job_frames_dead_n(job_id)
            return d, n, ""
        except Exception:
            return None, None, ""
    _STAT["asked"] += 1
    if idx is None:
        idx = _ensure(jobs_dir_)
    row = (idx.get("entries") or {}).get(job_id)
    if row is None:
        return None, None, ""
    _STAT["hit"] += 1
    dead = True if (row.get("dead_n") or 0) > 0 else (False if row.get("ok") else True)
    return dead, int(row.get("dead_n") or 0), str(row.get("at") or "")


def register(job_id, doc, jobs_dir_=None):
    """`frames_alive_mark` 写完 `.alive` 之后调一次（不改变它的返回值）。"""
    if not on() or not job_id or not isinstance(doc, dict):
        return False
    try:
        idx = _ensure(jobs_dir_)
        ent = idx.setdefault("entries", {})
        ent[str(job_id)] = _row(doc)
        if len(ent) > MAX_ROWS:
            _trim(ent)
        return save(idx, jobs_dir_)
    except Exception:
        return False


def _trim(ent):
    """超过上限按 `at` 最旧丢（没有时间的先丢）。"""
    rows = sorted(ent.items(), key=lambda kv: str((kv[1] or {}).get("at") or ""))
    for k, _ in rows[:len(ent) - MAX_ROWS]:
        ent.pop(k, None)


def prune(keep_ids, jobs_dir_=None):
    """丢掉 jobs 里已经没有的任务 id。返回删除条数。"""
    idx = _ensure(jobs_dir_)
    ent = idx.get("entries") or {}
    keep = {str(x) for x in (keep_ids or [])}
    drop = [k for k in list(ent.keys()) if k not in keep]
    for k in drop:
        ent.pop(k, None)
    if drop:
        save(idx, jobs_dir_)
    return len(drop)


def save(idx, jobs_dir_=None):
    return file_index.save(path_of(jobs_dir_), idx, VER)


def clear(jobs_dir_=None):
    file_index.drop(path_of(jobs_dir_))


def stat():
    """本轮问了多少次、命中几次（诊断浮层说"找 862 次、命中 35"就靠它）。"""
    return dict(_STAT, rows=len((load().get("entries") or {})))


def reset_stat():
    for k in _STAT:
        _STAT[k] = 0


def now_stamp():
    return time.strftime("%Y-%m-%d %H:%M:%S")
