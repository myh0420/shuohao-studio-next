"""列表视图索引（P77）：把「列表每行要的三样磁盘事实」汇总成**一个**文件。

## 先讲一次失败的尝试

第一版是"跟着 run 走"：每个 run 目录里放一份 `list_view.json`。想法很顺（索引随 run
删除、不用清理），量出来却是**没用**：

- 412 行里 383 行命中索引，服务端仍然是 **1.9 秒**（P76 的真算是 2.3 秒，只快 0.4 秒）；
- 原因不在"算得慢"，在**打开文件本身**：这台机器上一次小文件 open+read+parse 要 2–4 ms
  （实时防护 + 索引器），383 个文件就是 1 秒多。索引只是把"15 次 stat"换成"1 次读文件"，
  固定成本没变。

所以真正的解法不是"给每行做缓存"，而是**把 412 行合成一次读**。

## 现在的做法

`.jobs/list_index.json` 一份汇总：`rel → {fin, flags, title, health}`。

- 请求进来读**一次**这个文件（几毫秒），其余全是内存查表；
- 命中条件是目录级指纹 `fin` 相等（`finished_at` 的最大值）。重跑会改这个值 → 自动失效；
- 目录里还有任务在跑 → 不读也不写索引（那目录正在被写，缓存一定是错的）；
- 没命中的行照旧真算，算完塞回内存那份索引；请求结束时有改动就原子写回一次；
- `?fresh=1` 忽略索引、全量真算，并把索引整体重写（用户删了产出目录时用它）。

单实例由 `.jobs/server.lock` 保证（一个 LANES_ROOT 只允许一个服务），所以并发写这个
文件只需要"原子替换"，不需要跨进程锁。
"""

import json
import os
import time
from pathlib import Path

VIEW_NAME = "list_index.json"
VIEW_VER = 1
TERMINAL = ("done", "error", "cancelled")
MAX_BYTES = 4 * 1024 * 1024      # 412 行 × 约 1KB 远不到；超了就当读坏了，重建


def index_path(jobs_dir):
    return Path(jobs_dir) / VIEW_NAME


def at_on():
    """条目的 `at` 时间戳要不要写（P78：默认关，`SHUOHAO_LIST_IDX_AT=1` 打开）。"""
    return str(os.environ.get("SHUOHAO_LIST_IDX_AT", "") or "").strip().lower() \
        in ("1", "true", "on", "yes")


def load(jobs_dir):
    """读汇总索引 → `{"v":1,"entries":{...}}`。不存在/读坏/版本不符一律返回空索引。

    P170：读盘走 `file_index` 的 mtime 复用 —— 列表是轮询接口，那份 161KB 每次请求
    都从头 read+parse 一遍纯属白花（索引只在写入时才变）。带 size 上限判断：
    超过 `MAX_BYTES` 当读坏，直接重建。
    """
    p = index_path(jobs_dir)
    try:
        if p.is_file() and p.stat().st_size > MAX_BYTES:
            return {"v": VIEW_VER, "entries": {}}
    except Exception:
        return {"v": VIEW_VER, "entries": {}}
    import file_index
    d = file_index.load(p, VIEW_VER, lambda: {"v": VIEW_VER, "entries": {}})
    if not isinstance(d.get("entries"), dict):
        d["entries"] = {}
    # 返回**浅拷贝**：`file_index` 给的可能是缓存里那份共享对象，而调用方会
    # `put` 改它（`ent[rel] = new` 是整值替换，浅拷贝够）。多个请求线程各拿一份，
    # 就不会互相看到对方这一轮塞进来的中间态。
    return {"v": VIEW_VER, "entries": dict(d.get("entries") or {})}


def get(idx, rel, fin):
    """取一行的三样事实；没有/指纹不符返回 None。"""
    try:
        e = (idx.get("entries") or {}).get(rel)
        if not isinstance(e, dict):
            return None
        if str(e.get("fin") or "") != str(fin or ""):
            return None
        if not isinstance(e.get("flags"), dict):
            return None
        return e
    except Exception:
        return None


def put(idx, rel, fin, flags, novel_title, health):
    """写入内存索引（不落盘）。返回 True 表示内容有变化、需要写回。

    P78：条目里的 `at`（"这条是几点算的"）默认**不写**。302 个条目 × 19 字符 ≈ 19KB，
    而它只有一个用途——排查时看一眼新旧；真要就直接看文件本身的 mtime。
    需要它的人设 `SHUOHAO_LIST_IDX_AT=1`（排查期打开，平时关着省体积）。
    """
    ent = idx.setdefault("entries", {})
    old = ent.get(rel) or {}
    new = {"fin": str(fin or ""), "flags": flags or {},
           "title": str(novel_title or ""), "health": health or {}}
    if at_on():
        new["at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    if old.get("fin") == new["fin"] and old.get("flags") == new["flags"] \
            and old.get("title") == new["title"] and old.get("health") == new["health"] \
            and old.get("at") == new.get("at"):
        return False
    ent[rel] = new
    return True


def prune(idx, keep_rels):
    """丢掉 jobs 里已经不存在的 rel（任务被删/产出目录改了名）。返回删除条数。"""
    ent = idx.get("entries") or {}
    drop = [k for k in list(ent.keys()) if k not in keep_rels]
    for k in drop:
        ent.pop(k, None)
    return len(drop)


def save(jobs_dir, idx):
    """原子写回。失败不影响列表（下次请求再算再写）。

    P78：`SHUOHAO_LIST_IDX_AT` 关着时，顺手把老索引里遗留的 `at` 剪掉 ——
    下一次写回就把 19KB 还回来，不需要单独跑一次清理。

    P170：落盘交给 `file_index.save`（原子替换 + 立刻把内存缓存换成刚写的那份），
    省掉下一次请求的读盘与 stat 落差。注意它写出去的是**浅拷贝后的 entries**，
    调用方那份 `idx` 里的 `at` 剪枝要自己做（下面照做，保持语义不变）。
    """
    p = index_path(jobs_dir)
    ent = idx.get("entries") or {}
    if not at_on():
        ent = {k: ({kk: vv for kk, vv in (v or {}).items() if kk != "at"}
                   if isinstance(v, dict) else v) for k, v in ent.items()}
        idx["entries"] = ent
    import file_index
    return file_index.save(p, {"v": VIEW_VER, "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                               "entries": ent}, VIEW_VER)
