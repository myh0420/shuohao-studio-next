"""一份汇总索引的读法（P170）：一次读盘，之后的请求读内存。

## 为什么要这一层

列表是轮询接口（前端每 2 秒一次，切支路再来一次）。P77 的 `list_index.json`
解决了"每行都去问磁盘"，但每**次请求**仍然要把那份 161KB 从头读一遍 —— 在
`x-list-compute-ms=1` 的情况下，请求总耗时仍有 1.3 秒，其中一部分就是这个
"读一份没变的文件"。

索引只在两种时刻变：写入（`save`）与外部改动（人工删了目录、脚本重写）。
所以读的时候比一下 **(mtime_ns, size)**：没变就直接返回上次解析好的那份。

## 为什么不用"永不过期"

因为这份缓存是**进程内**的，而写索引可能发生在别的线程（预热线程）甚至别的
进程（脚本）。只靠"我自己写过所以我知道"不足以保证一致，所以每次都要 stat
一次 —— 一次 stat 是微秒级，而 161KB 的 read+parse 是毫秒级，差三个数量级。
"""

import json
import os
import threading
import time
from pathlib import Path

_LOCK = threading.Lock()
_CACHE = {}          # str(path) -> (stamp, obj)   stamp = (mtime_ns, size)
_STAMP = {}          # str(path) -> (stamp, at)    短节流：别在同一次列表里反复 stat
_STAMP_TTL = 0.5     # 秒


def _stamp_raw(p):
    """一律真 stat（写完盘之后必须用这个，否则节流会把旧戳返回给刚写完的人）。"""
    try:
        st = p.stat()
        return (int(st.st_mtime_ns), int(st.st_size))
    except Exception:
        return None


def _stamp(p):
    """(mtime_ns, size)，**0.5 秒内不重复 stat**。

    为什么还要这一层：一次列表要查 491 行 × 两份索引，每行都 stat 一次就是 982 次
    系统调用 —— 实测 alive_index 491 次查询 1546 ms、cover_index 868 ms，全花在
    "问一下这个文件变了没"。0.5 秒内问过就不再问：外部刚改写的索引最多晚半秒被看到，
    而列表本来就是两秒轮询一次，晚半秒没人感知得到。
    """
    key = str(p)
    now = time.time()
    with _LOCK:
        hit = _STAMP.get(key)
    if hit and (now - hit[1]) < _STAMP_TTL:
        return hit[0]
    try:
        st = p.stat()
        stamp = (int(st.st_mtime_ns), int(st.st_size))
    except Exception:
        stamp = None
    with _LOCK:
        _STAMP[key] = (stamp, now)
    return stamp


def load(path, ver, empty):
    """读一份 json 索引 → dict；不存在/读坏/版本不符一律返回 `empty()` 的新对象。"""
    p = Path(path)
    key = str(p)
    stamp = _stamp(p)
    if stamp is None:
        return empty()
    with _LOCK:
        hit = _CACHE.get(key)
    if hit is not None and hit[0] == stamp:
        # 命中：返回同一份对象是**故意**的（调用方只读）。要改的人自己 copy。
        # 但版本号要现校一次：这份缓存可能是"上一个版本写的"留下的，
        # 换了版本号之后必须当空账处理，否则旧结构会被当成新账用。
        try:
            if int(hit[1].get("v") or 0) == ver:
                return hit[1]
        except Exception:
            pass
    obj = empty()
    try:
        raw = json.loads(p.read_text(encoding="utf-8", errors="replace"))
        if isinstance(raw, dict) and int(raw.get("v") or 0) == ver:
            obj = raw
    except Exception:
        obj = empty()
    with _LOCK:
        _CACHE[key] = (stamp, obj)
    return obj


def save(path, obj, ver):
    """原子替换写回，并立刻把缓存换成刚写出去的那份（省掉下一次的 stat 重读）。"""
    p = Path(path)
    tmp = p.with_name(p.name + ".%d.tmp" % os.getpid())
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        doc = dict(obj)
        doc["v"] = ver
        doc["at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        tmp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        tmp.replace(p)
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass
        return False
    with _LOCK:
        _st = _stamp_raw(p)
        _CACHE[str(p)] = (_st, doc)
        _STAMP[str(p)] = (_st, time.time())
    return True


def drop(path):
    """把某个文件的缓存丢掉（单测、或确认要被外部改写时用）。"""
    with _LOCK:
        if path is None:
            _CACHE.clear()
            _STAMP.clear()
        else:
            _CACHE.pop(str(Path(path)), None)
            _STAMP.pop(str(Path(path)), None)


def cached_paths():
    """当前缓存着哪些文件（单测与诊断用）。"""
    with _LOCK:
        return sorted(_CACHE.keys())
