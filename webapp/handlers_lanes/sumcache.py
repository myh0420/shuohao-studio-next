"""handlers_lanes/sumcache.py — 列表摘要的并行缓存与落盘账（P191 从 handlers_lanes.py 拆出）。

来源：webapp/handlers_lanes.py 原 L972–L1485，逐字搬运。唯一改动是把 server 侧的裸名
（jobs / jobs_lock / PROJECT_ROOT / load_config / _json_safe / publish / _jr / _detaicache）
写成 `_deps.xxx`——测试打桩只有 deps 一处落点，拆包不会出现「各持一份副本」。
`tests/_src.py` 的 src_norm() 会把 `_deps.` 前缀剥掉再比，所以按原字面写的静态断言照旧成立。

⚠ 禁止重跑 .tmp/p191_split3.py：一次性迁移脚本，读切前快照；重跑会覆盖此后新增的业务。
"""

from pathlib import Path
import os
import threading
import time
from .detail import _job_out_dir
from .summaries import _codev_summary, _reverse_summary, _script_head_of, _talk_summary


_SUM_TTL = 8.0            # 秒：跑着/排队的片，摘要最多旧这么久
_SUM_TTL_DONE = 600.0     # 秒：跑完的片摘要不会再变（重跑会改目录 mtime → 签名失效）
_SUM_CACHE = {}           # (函数名, str(目录)) -> (签名, 时刻, 数据, ttl)
_SUM_LOCK = threading.Lock()
_SUM_POOL = None          # 懒建的线程池（IO 密集，核数不是瓶颈）
_SUM_WORKERS = 12
_SIG_TTL = 2.0            # 秒：同一次列表请求里同一个目录只 scandir 一次
_SIG_CACHE = {}           # str(目录) -> (签名, 时刻)

# ── P170：摘要账留在盘上 ────────────────────────────────────────────────
# 上面那份 `_SUM_CACHE` 只在进程里。服务一重启就是空的，于是"打开支路工作台"要
# 重新付一遍全量：口播 226 条实测 20.1 秒、代码视频 65 条 10.6 秒、拆片 100 条 7.5 秒。
# 而这些片的摘要九成跑完就不变了（签名 = 目录 mtime + 直接子项数）。
#
# 为什么不"每条一份文件"：P77 已经算过这笔账 —— 这台机器上一次小文件 open+read
# 要 2–4 ms，四百份就是 1.5 秒以上，"索引只是把 15 次 stat 换成 1 次读文件"，白干。
# 所以照 P77 的结论**合成一份**：`.cache/lane_sum/index.json`，一次读、全内存。
_SUM_DISK_VER = 1
_SUM_DISK_MAX = 2000       # 条目上限（全库四百多条 × 两三个函数，够）
_SUM_DISK_EVERY = 30.0     # 秒：写盘节流（请求线程里不要每批都落一次盘）
_SUM_DISK = {"doc": None, "dirty": 0, "at": 0.0, "saved": 0}

# P170：这一屏的摘要是"内存里有 / 盘上有 / 真读了一遍"各几条。
# 为什么要把这三档分开说：只报"摘要 452 毫秒"看不出该往哪修 ——
# 内存命中占多数说明缓存在工作，真算占多数说明签名一直在变（那片还在写）。
_SUM_STAT = {"mem": 0, "disk": 0, "live": 0}
_MISS = object()           # `_sum_disk_get` 的"盘上没有"哨兵（空字符串是有效值）


def _cacheable(v):
    return isinstance(v, (dict, str, int, float, bool))


def _clone(v):
    """缓存交出去的永远是复制品：调用方会拿它 update 列表项。"""
    return dict(v) if isinstance(v, dict) else v


def _sum_stat():
    return dict(_SUM_STAT)


def _sum_disk_path():
    return Path(__file__).resolve().parents[1] / ".cache" / "lane_sum" / "index.json"


def _sum_disk_on():
    """盘上摘要账的开关（默认开）。关掉就退回"每次重启都全量重算"的老样子。"""
    return str(os.environ.get("SHUOHAO_NO_SUM_DISK", "") or "").strip().lower() \
        not in ("1", "true", "on", "yes")


def _sum_disk_load():
    """惰性读一次盘上那份账（mtime 复用，见 file_index）。"""
    doc = _SUM_DISK.get("doc")
    if doc is not None:
        return doc
    if not _sum_disk_on():
        doc = {"v": _SUM_DISK_VER, "entries": {}}
        _SUM_DISK["doc"] = doc
        return doc
    try:
        import file_index
        doc = file_index.load(_sum_disk_path(), _SUM_DISK_VER,
                              lambda: {"v": _SUM_DISK_VER, "entries": {}})
    except Exception:
        doc = {"v": _SUM_DISK_VER, "entries": {}}
    if not isinstance(doc.get("entries"), dict):
        doc["entries"] = {}
    _SUM_DISK["doc"] = doc
    return doc


def _sum_disk_get(name, out_dir, sig):
    """盘上有没有这一条、签名是否还是那个签名。命中返回数据副本，否则 `_MISS`。

    用哨兵而不是 None：稿头这类结果可能是空字符串，而"空字符串"是**有效答案**
    （这一片确实没有可读的稿头），不能跟"盘上没这条"混成一个值。
    """
    if not _sum_disk_on():
        return _MISS
    row = (_sum_disk_load().get("entries") or {}).get("%s|%s" % (name, str(out_dir)))
    if not isinstance(row, dict):
        return _MISS
    try:
        if [int(x) for x in (row.get("sig") or [])] != [int(x) for x in sig]:
            return _MISS
    except Exception:
        return _MISS
    data = row.get("data")
    if isinstance(data, dict) and "_raw" in data:
        return _clone(data.get("_raw"))
    if not isinstance(data, dict):
        return _MISS
    return _clone(data)


def _sum_disk_put(name, out_dir, sig, ttl, data):
    """把一条摘要记进内存那份盘账（不落盘，交给 `_sum_disk_flush`）。"""
    if not _sum_disk_on():
        return
    doc = _sum_disk_load()
    ent = doc.setdefault("entries", {})
    # 非 dict 的结果（稿头那种字符串）包一层 `{"_raw": …}` 再落盘：
    # 不包的话，`_sum_disk_get` 认不出它，"算过的稿头"下次照样真读一遍
    # （实测口播那边 226 条稿头每次列表都重读，正好是摘要段的一半）。
    if isinstance(data, dict):
        stored = _clone(data)
    else:
        stored = {"_raw": data}
    ent["%s|%s" % (name, str(out_dir))] = {"sig": [int(x) for x in sig],
                                          "ttl": float(ttl),
                                          "at": round(time.time(), 1),
                                          "data": stored}
    _SUM_DISK["dirty"] += 1
    if len(ent) > _SUM_DISK_MAX:
        rows = sorted(ent.items(), key=lambda kv: float((kv[1] or {}).get("at") or 0))
        for k, _ in rows[:len(ent) - _SUM_DISK_MAX]:
            ent.pop(k, None)


def _sum_disk_flush(force=False, pool=None):
    """落盘（节流）。返回是否真写了。

    节流 30 秒：一次全量列表会让 452 条摘要变成脏，每批都落一次盘（约 1MB）
    等于把省下来的读盘又还回去。所以攒着，30 秒写一次；`force=True` 用于单测。
    """
    if not _sum_disk_on():
        return False
    if not _SUM_DISK.get("dirty"):
        return False
    now = time.time()
    if not force and (now - float(_SUM_DISK.get("at") or 0)) < _SUM_DISK_EVERY:
        return False
    doc = _sum_disk_load()
    _SUM_DISK["at"] = now
    _SUM_DISK["dirty"] = 0
    # 快照：写盘期间别的线程还会往账里塞新条目，先拷一份再序列化，
    # 免得写到一半 dict 被改（写出去半条怪账）。
    snap = {"v": _SUM_DISK_VER, "entries": dict(doc.get("entries") or {})}

    def _write():
        try:
            import file_index
            if file_index.save(_sum_disk_path(), snap, _SUM_DISK_VER):
                _SUM_DISK["saved"] = int(_SUM_DISK.get("saved") or 0) + 1
                return True
        except Exception:
            pass
        # 写不成就把"脏"还回去，下一次还有机会
        _SUM_DISK["dirty"] = int(_SUM_DISK.get("dirty") or 0) + 1
        return False

    # 有低优先池就丢进去（1MB 的写不必让这次响应多等），否则就地写。
    if pool is not None and not force:
        try:
            pool.submit(_write)
            return True
        except Exception:
            pass
    return _write()


def _sum_disk_stat():
    ent = _sum_disk_load().get("entries") or {}
    return {"rows": len(ent), "dirty": int(_SUM_DISK.get("dirty") or 0),
            "saved": int(_SUM_DISK.get("saved") or 0),
            "file": str(_sum_disk_path()),
            "on": _sum_disk_on()}


def _sum_pool():
    global _SUM_POOL
    if _SUM_POOL is None:
        from concurrent.futures import ThreadPoolExecutor
        _SUM_POOL = ThreadPoolExecutor(max_workers=_SUM_WORKERS, thread_name_prefix="lanes-sum")
    return _SUM_POOL


def _dir_sig(d, ttl=None):
    """目录签名：只认目录自身的 `mtime_ns`。

    为什么只认这一样（P170 的第二个发现）：以前是 `(mtime_ns, 直接子项数)`，
    "子项数"那一半要多一次 `os.scandir` —— 452 个目录就是 452 次目录枚举，
    冷启动时要 **723 ms**（摘要那一段总共 864 ms，八成是它）。而子项数能挡的
    "删一个又建一个同名文件"这种情况，目录 mtime 一样会变（增删必改 mtime），
    所以它本来就是冗余的；真正它挡不住的那种（子目录里的文件被覆盖写）它也挡不住，
    那一类一直是由 `_sum_drop` 点名作废兜的（见 `_sum_drop` 的注释）。

    memo 记多久按这一行是什么片来定：跑完的片目录不会再变，记 10 分钟；
    跑着的照旧 2 秒（每个阶段都在改写）。
    """
    key = str(d)
    now = time.time()
    hold = _SIG_TTL if ttl is None else max(_SIG_TTL, float(ttl))
    with _SUM_LOCK:
        hit = _SIG_CACHE.get(key)
        if hit and (now - hit[1]) < (hit[2] if len(hit) > 2 else _SIG_TTL):
            return hit[0]
    try:
        sig = (int(d.stat().st_mtime_ns),)
    except OSError:
        sig = (0,)
    with _SUM_LOCK:
        _SIG_CACHE[key] = (sig, now, hold)
        if len(_SIG_CACHE) > 1200:
            for k in list(_SIG_CACHE.keys())[:200]:
                _SIG_CACHE.pop(k, None)
    return sig


def _sum_cached(name, fn, out_dir, ttl=_SUM_TTL):
    """带短缓存的摘要调用：同一目录在 TTL 内只真读一次盘。

    交出去的一律是复制品——调用方会拿它去 update 列表项，共用同一个 dict
    会让"这一条"的字段糊到"那一条"上。

    TTL 分两档：跑完的片摘要不会再变（除非重跑，而重跑会改目录 mtime → 签名失效），
    可以缓存十分钟；还在跑/排队的片每个阶段都在改写，只留 2 秒，别让列表显示旧账。

    P170：内存没命中时**再翻一次盘上那份账**（`.cache/lane_sum/index.json`）。
    这是"服务重启后第一次打开支路工作台要 20 秒"的直接解药 —— 账在盘上，
    重启不丢；签名没变就直接用，变了才真读。
    """
    if out_dir is None:
        return fn(out_dir)
    key = (name, str(out_dir))
    sig = _dir_sig(out_dir, ttl)
    now = time.time()
    with _SUM_LOCK:
        hit = _SUM_CACHE.get(key)
        if hit and hit[0] == sig and (now - hit[1]) < hit[3]:
            _SUM_STAT["mem"] += 1
            return _clone(hit[2])
    # 盘上那份：签名相等才认（跑着的片 ttl 每轮都变，签名也会变，自然不认）
    disk = _sum_disk_get(name, out_dir, sig)
    if disk is not _MISS:
        with _SUM_LOCK:
            _SUM_CACHE[key] = (sig, now, disk, ttl)
        _SUM_STAT["disk"] += 1
        return _clone(disk)
    data = fn(out_dir)
    _SUM_STAT["live"] += 1
    # P170：以前这里只收 dict，于是 `_script_head_of`（返回字符串）**从来不进缓存** ——
    # 口播/拆片每一行都挂着它，226 条就是每次列表都真读一遍 `input.txt`。
    # 一半的摘要在"算完就扔"。现在字符串/数字也照收（盘上存成 `{"_raw": …}`）。
    if _cacheable(data):
        with _SUM_LOCK:
            _SUM_CACHE[key] = (sig, now, _clone(data), ttl)
            # 缓存只留最近的一批：全库四百多条任务，1200 条够用，也不会无限涨
            if len(_SUM_CACHE) > 1200:
                for k in list(_SUM_CACHE.keys())[:200]:
                    _SUM_CACHE.pop(k, None)
        _sum_disk_put(name, out_dir, sig, ttl, data)
    return data


def _sum_many(todo, pool=None):
    """并行跑一批摘要。todo: [(key, fn, out_dir, ttl)] → {key: dict}。

    这些都是"打开一个小文件、解析 2KB JSON"的活，单条 16ms 里九成在等文件系统；
    12 路并发把 226 条从 3.6 秒压到半秒以内，语义一点不改。

    `pool` 可以换一个池：**预热必须用自己的池**。P127 实测到过这个坑——预热和
    在线请求共用一个 12 线程池时，服务刚起那一会儿预热把名额占满，首发列表的
    摘要全在排队，口播支路第一次打开实测 15.2 秒（预热跑完后再开是 544ms）。
    """
    todo = [r for r in todo if r[2] is not None]
    if not todo:
        return {}
    out = {}
    if len(todo) == 1:
        k, fn, d, _ttl = todo[0]
        out[k] = _sum_cached(fn.__name__, fn, d, _ttl)
        return out
    pool = pool or _sum_pool()
    futs = {}
    for k, fn, d, _ttl in todo:
        futs[pool.submit(_sum_cached, fn.__name__, fn, d, _ttl)] = k
    for fu, k in list(futs.items()):
        try:
            out[k] = fu.result(timeout=60)
        except Exception:
            out[k] = {}
    # P170：这一批算出来的摘要攒着，到点再落一次盘（节流 30 秒）。
    # 就地写而不是丢线程池：写成功才把"脏"清零（`_sum_disk_flush` 里回滚），
    # 派给后台线程会出现"账清了、文件没写、进程正好退出"那种假成功。
    try:
        if _SUM_DISK.get("dirty"):
            _sum_disk_flush()
    except Exception:
        pass
    return out


def _sum_drop(out_dir):
    """点名作废某个目录的摘要缓存（P136）。

    签名只认目录自身的 mtime 与直接子项数，所以"往 `final/prev/` 里写了个 pin.json"
    这种子目录里的改动不会让签名变——钉住之后十分钟内列表还按"没钉"显示，
    人会以为按钮没生效。写这类子目录里的状态文件之后，由写入方点名作废一次。
    """
    if out_dir is None:
        return 0
    s = str(out_dir)
    n = 0
    with _SUM_LOCK:
        for k in [k for k in _SUM_CACHE.keys() if k[1] == s]:
            _SUM_CACHE.pop(k, None)
            n += 1
        _SIG_CACHE.pop(s, None)
    return n


_WARM_POOL = None


def warm_sum_disk(jobs_map=None, gate=None, batch=20, cap_jobs=0):
    """P170：空闲时把"摘要账"先算一遍并落盘 —— 别让第一次打开去付全款。

    为什么要有这一步：摘要账落在盘上（`_sum_disk_*`）之后，第二次重启是免费的了，
    但**第一次**（盘上还是空的）仍旧要 20 秒。而"第一次"恰好就是装完、重启完、
    人正想打开看看的时候。所以趁页面安静，把 226 + 65 + 100 条的摘要先用低优先池
    过一遍，写完落盘；以后每一次打开都是抄账。

    `gate(i)` 每到一批问一句"现在要不要让路"（P168 那套），返回 True 就让一步。
    `cap_jobs` 只预热前 N 个任务（调试/限流用），0 = 全部。
    """
    t0 = time.time()
    if jobs_map is None:
        try:
            from server import jobs as _J
            from server import jobs_lock as _LK
            with _LK:
                jobs_map = {jid: dict(j) for jid, j in _J.items()}
        except Exception as e:                   # noqa: BLE001
            return {"error": str(e)[:160]}
    todo = []
    try:
        import lane_scope as _lsc
    except Exception:
        _lsc = None
    for jid, j in jobs_map.items():
        od = _job_out_dir(j)
        if not od:
            continue
        ttl = _sum_ttl_of(j)
        try:
            ln = _lsc.lane_of(j) if _lsc is not None else str(j.get("lane") or "")
        except Exception:
            ln = str(j.get("lane") or "")
        if ln == "talk":
            todo.append((("sum", jid), _talk_summary, od, ttl))
            todo.append((("head", jid), _script_head_of, od, ttl))
        elif ln == "codev":
            todo.append((("sum", jid), _codev_summary, od, ttl))
        elif ln == "reverse":
            todo.append((("sum", jid), _reverse_summary, od, ttl))
            todo.append((("head", jid), _script_head_of, od, ttl))
    if cap_jobs:
        todo = todo[:max(1, int(cap_jobs)) * 3]
    done = paused = 0
    for i in range(0, len(todo), batch):
        chunk = todo[i:i + batch]
        try:
            _sum_many(chunk, pool=_warm_pool())
        except Exception:
            pass
        done += len(chunk)
        if gate is not None:
            try:
                if gate(i // batch + 1):
                    paused += 1
            except Exception:
                pass
    try:
        flushed = _sum_disk_flush(force=True)
    except Exception:
        flushed = False
    return {"rows": len(todo), "done": done, "paused": paused,
            "flush": bool(flushed), "disk": _sum_disk_stat(),
            "total_ms": round((time.time() - t0) * 1000.0, 1)}


def _warm_pool():
    """预热专用的池（4 线程）：岗位少、优先级低，抢不到也不该挡住在线请求。"""
    global _WARM_POOL
    if _WARM_POOL is None:
        from concurrent.futures import ThreadPoolExecutor
        _WARM_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="lanes-warm")
    return _WARM_POOL


def _sum_ttl_of(job):
    """这一条摘要能缓存多久：跑完的片十分钟，跑着的两秒（P126）。"""
    st = str((job or {}).get("status") or "")
    return _SUM_TTL if st in ("running", "queued", "") else _SUM_TTL_DONE


def _warm_pick(ent, cap):
    """P127：预热挑哪些任务。抽成纯函数是为了能单测"限额真的生效、在跑的没被挤掉"。

    `ent` 是 `(cold, -mtime, jid, job, out_dir)` 的列表，已排序或未排序都行（这里再排一次）。
    第 1 位是**冷位**：0 在跑/排队，1 是已经跑完的。别写成 hot 位——初版就是
    `(0 if hot else 1)` 配 `if hot`，0 在 Python 里是假，"在跑的一律热"变成
    "跑完的一律热"，限额形同虚设（P127 单测当场抓出来的）。
    规则只有两条：冷位 0 的一律热；其余按"目录越新越优先"，到 cap 就停。
    返回 (picked, skipped)；picked 里的元素是 `(jid, job, out_dir, cold)`。
    """
    picked, skipped = [], 0
    for cold, negmt, jid, j, od in sorted(ent):
        if (not cold) or len(picked) < cap:
            picked.append((jid, j, od, cold))
        else:
            skipped += 1
    return picked, skipped


def _warm_pick_lanes(ent, cap, floor_each=20, weight=None):
    """P128：预热名额按支路分配（替代 P127 的"全局 120 条按时间取"）。

    为什么改：P127 的账把代价说得很清楚——全局限额之后，**成本从"每次启动"挪到了
    "每个支路第一次打开"**（reverse 首次 2304.6ms，因为它 100 条里有一批没进预热名单）。
    原因是全局按 mtime 排序取前 120 条，条数多的支路（口播 226 条）把名额占完了，
    reverse / cut 只分到零头。

    现在两条规则：
      1. 在跑/排队的一律热（它们的状态每几秒就变，正是最该热的）；
      2. 其余按支路分：每支路先保底 `floor_each` 条（按目录越新越优先），
         剩下的名额按各支路"要热的条数 × 权重"比例分（最大余数法，不用浮点比较）。
    P129 加的 `weight`：纯按条数分会让"某支路条数多但它三天没打开过"照样吃掉大半余量；
    传入 `{lane: 权重}` 后余量按"条数 × 权重"分（权重来自最近七天的访问次数，
    见 `lane_visit_weights`），保底那段不受影响——保底就是"谁冷门也不至于被饿死"。
    `ent` 的元素是 `(cold, -mtime, jid, job, out_dir, lane)`。
    返回 `(picked, skipped, stat)`；`picked` 元素是 `(jid, job, out_dir, cold, lane)`。
    """
    rows = sorted(ent)
    picked, rest = [], []
    for cold, negmt, jid, j, od, lane in rows:
        if not cold:
            picked.append((jid, j, od, cold, lane))
        else:
            rest.append((negmt, jid, j, od, lane))
    cap = max(0, int(cap))
    left = max(0, cap - len(picked))
    by = {}
    for negmt, jid, j, od, lane in rest:
        by.setdefault(lane, []).append((negmt, jid, j, od))
    for lane in by:
        by[lane].sort()
    floor_each = max(0, int(floor_each))
    quota = {lane: min(len(items), floor_each) for lane, items in by.items()}
    # 保底总和本身也可能超过 cap（比如名额只剩 5 条、保底写 20）：那就按"配额大的先砍"
    # 砍到不超过 left。单测当场抓过这一条：floor_each=30 / cap=20 时原来放出去 42 条，
    # 限额等于没生效——和 P127 那个"冷位写成热位"是同一类错（看代码像对的，数不对）。
    while sum(quota.values()) > left and any(v > 0 for v in quota.values()):
        lane = max(quota, key=lambda k: quota[k])
        quota[lane] -= 1
    used = sum(quota.values())
    extra = max(0, left - used)
    if extra > 0:
        def _w(lane):
            # 权重兜底 1.0：账里没这个支路（从没打开过）就按普通条数分。
            try:
                return max(1.0, float((weight or {}).get(lane) or 1.0))
            except (TypeError, ValueError):
                return 1.0
        mass = {lane: _w(lane) * len(items) for lane, items in by.items()}
        total_n = sum(mass.values())
        if total_n > 0:
            # 最大余数法：先给整数部分，再按余数从大到小补，最后差的按支路名字排序补，
            # 保证"分出去的名额正好等于 extra"——用浮点乘法会出现少分 1 条的情况。
            share = {}
            rema = []
            for lane, items in by.items():
                exact = extra * mass[lane] / float(total_n)
                base = int(exact)
                share[lane] = min(base, len(items) - quota[lane])
                rema.append((exact - base, lane))
            left2 = extra - sum(share.values())
            for _r, lane in sorted(rema, key=lambda x: (-x[0], x[1])):
                if left2 <= 0:
                    break
                room = len(by[lane]) - quota[lane] - share[lane]
                if room > 0:
                    share[lane] += 1
                    left2 -= 1
            for lane in share:
                quota[lane] += share[lane]
    skipped = 0
    per = {}
    for lane, items in by.items():
        take = quota.get(lane, 0)
        for i, (negmt, jid, j, od) in enumerate(items):
            if i < take:
                picked.append((jid, j, od, 1, lane))
            else:
                skipped += 1
        per[lane] = {"picked": min(take, len(items)), "all": len(items)}
        # P129：权重写进账，"为什么这个支路多分了 3 条"要能查。
        # 写的是**实际参与分配的那个权重**（下限 1.0）：单测抓过一处不一致——
        # 分配时把 -3 抬到 1.0，账里却照原样写 -3.0，同一份账上两个数对不上。
        if weight:
            try:
                per[lane]["w"] = round(max(1.0, float(weight.get(lane) or 1.0)), 2)
            except (TypeError, ValueError):
                pass
    stat = {"cap": cap, "cold": len(picked) - sum(per[l]["picked"] for l in per),
            "picked": sum(per[l]["picked"] for l in per), "skip": skipped,
            "floor_each": floor_each, "per_lane": per,
            "weighted": bool(weight)}
    return picked, skipped, stat


