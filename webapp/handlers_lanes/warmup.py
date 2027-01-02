"""handlers_lanes/warmup.py — 摘要预热（全库 / 单屏）（P191 从 handlers_lanes.py 拆出）。

来源：webapp/handlers_lanes.py 原 L2994–L3176，逐字搬运。唯一改动是把 server 侧的裸名
（jobs / jobs_lock / PROJECT_ROOT / load_config / _json_safe / publish / _jr / _detaicache）
写成 `_deps.xxx`——测试打桩只有 deps 一处落点，拆包不会出现「各持一份副本」。
`tests/_src.py` 的 src_norm() 会把 `_deps.` 前缀剥掉再比，所以按原字面写的静态断言照旧成立。

⚠ 禁止重跑 .tmp/p191_split3.py：一次性迁移脚本，读切前快照；重跑会覆盖此后新增的业务。
"""

from pathlib import Path
import os
import time
from . import deps as _deps
from .detail import _job_out_dir
from .sumcache import _sum_disk_flush, _sum_disk_stat, _sum_many, _sum_pool, _sum_ttl_of, _warm_pick_lanes, _warm_pool
from .summaries import _codev_summary, _reverse_summary, _script_head_of, _talk_summary
from .timebook import lane_visit_weights


def warm_summaries():
    """把三条重支路的列表摘要先读进缓存（服务起来后、没人点页面时跑，P126）。

    为什么要预热：切到口播支路第一次要等 0.7 秒，全是"226 条 × 几个小 JSON"的
    冷读。这段时间服务闲着，挪到这里既不影响谁，又能让第一屏直接吃热缓存。
    跑完就退，不留线程；失败也只是列表回到"冷一次"而已。

    P127：不再"全都热"。任务库涨到几千条以后，把每条都预热等于启动就扫一遍全盘，
    预热自己成了新的慢点。现在只热"最近改过的那些"——人打开页面看的就是它们；
    更老的那些第一次被访问时再算（冷一次几百毫秒，没人会察觉）。
    正在跑/排队的**一律热**：它们的状态每几秒就变，正是最该热的。
    """
    import lane_scope
    # P171：先替用户把那 1.5 秒付掉。验片账的键要问"ffprobe 在哪、证人能不能跑"
    # （实测 1500 ms，`which` 在 Windows 上把 PATH 每个目录 × 每个 PATHEXT 都 exists 一遍），
    # 这一段在一个进程里只值一次钱，以前是"谁第一个点开口播明细谁掏"，且付在点击路径上。
    try:
        from lanes import talk as _talk_env
        _talk_env.key_env()
    except Exception:
        pass
    with _deps.jobs_lock:
        rows = [(jid, dict(j)) for jid, j in _deps.jobs.items()]
    try:
        # P170：名额从 120 放到 480。P127 当时的理由是"库涨到几千条时全量预热等于
        # 扫一遍全盘"，而盘账（`.cache/lane_sum`）把这件事变成了**一次性投资**：
        # 账上已经有的直接抄（几乎不花时间），只有签变了的那几条才真读。
        # 所以现在"预热全量"比"只热 120 条、剩下每次打开都冷一遍"更省。
        cap = int(os.environ.get("SHUOHAO_WARM_MAX") or 600)
    except (TypeError, ValueError):
        cap = 600
    ent = []
    for jid, j in rows:
        od = _job_out_dir(j)
        if od is None:
            continue
        st = str(j.get("status") or "")
        hot = st in ("running", "queued", "")
        try:
            mt = od.stat().st_mtime
        except OSError:
            mt = 0.0
        ent.append((0 if hot else 1, -mt, jid, j, od, lane_scope.lane_of(j)))
    ent.sort()
    # P128：按支路分名额（每支路保底最近 20 条，余量按条数比例）。
    # 全局一刀切 120 条的代价是"成本从启动挪到每支路第一次打开"（reverse 首次 2.3 秒）。
    try:
        _floor = int(os.environ.get("SHUOHAO_WARM_FLOOR") or 20)
    except (TypeError, ValueError):
        _floor = 20
    # P129：名额按"条数 × 最近七天的访问权重"分（权重来自 logs/lane-visit.json，
    # 谁在被打开谁多分一点）。保底那一段不受权重影响，冷门支路照样有底。
    try:
        _wts = lane_visit_weights()
    except Exception:
        _wts = {}
    picked, skipped, _stat = _warm_pick_lanes(ent, cap, floor_each=_floor, weight=_wts)
    todo = []
    n = 0
    for jid, j, od, _cold, lane in picked:
        ttl = _sum_ttl_of(j)
        if lane == "talk":
            todo.append((("w", n), _talk_summary, od, ttl))
            n += 1
            todo.append((("wh", n), _script_head_of, od, ttl))
            n += 1
        elif lane in ("reverse", "codev"):
            fn = _reverse_summary if lane == "reverse" else _codev_summary
            todo.append((("w", n), fn, od, ttl))
            n += 1
    t0 = time.time()
    got = _sum_many(todo, pool=_warm_pool())
    # P170：预热算完的摘要直接落盘 —— 不然这一趟暖的只是本进程那份内存，
    # 下次重启又从头再算一遍（这正是"装完第一次打开要 20 秒"的来源）。
    try:
        _sum_disk_flush(force=True)
    except Exception:
        pass
    return {"n": len(todo), "got": len(got), "ms": round((time.time() - t0) * 1000.0, 1),
            "all": len(ent), "jobs": len(picked), "skip": skipped, "cap": cap,
            "floor": _floor, "per_lane": _stat.get("per_lane") or {},
            "weighted": bool(_stat.get("weighted")), "weights": _wts,
            "disk": _sum_disk_stat(),
            "hot_pool": True}


def warm_screen(lane="", ids=None, pool=None):
    """P139：只补"这一屏缺的那几条"的摘要，不是整批预热。

    以前预热是启动时按名额扫一遍（最多 120 条），人打开时还会剩几条没热到：
    切过去看到的就是几行"没有摘要"的空卡，滚到哪儿都一样。这里反过来——
    列表已经画出来之后，把这一屏里"摘要还是空"的那几条补上，回来只更新这几行。
    条数上限由调用方给（页面给 12 条）：这一屏缺二十条时，先补看得见的那几条。
    """
    import lane_scope
    want = [str(x) for x in (ids or []) if str(x or "").strip()]
    if not want:
        return {"ok": True, "n": 0, "ids": [], "warm": {}, "ok_n": 0, "fail": [],
                "fail_n": 0, "ms": 0.0}
    with _deps.jobs_lock:
        rows = [(jid, dict(_deps.jobs[jid])) for jid in want if jid in _deps.jobs]
    todo = []
    # P140：每个 jid 派了几段、属于哪个支路，也记一份——回来的时候要靠它判"到底补上没补上"。
    plan, lane_of = {}, {}
    # P142：产出目录也记一份。回来时"没补上"要能说出是哪一种没补上——
    # 取不到目录、目录不在盘上、目录在但没摘要文件，三种人要做的事完全不同。
    od_of = {}
    for jid, j in rows:
        ln = lane_scope.lane_of(j) or str(lane or "")
        # P142：`lane_scope.lane_of` 认不出支路时会给 'drama'，而这里只处理
        # 口播 / 代码视频 / 反推三路。老任务（没有 lane 字段）会因此被静默跳过，
        # 既不进"补上了"也不进"没补上"——失败率看起来永远是 0。认不出就用调用方给的支路。
        if ln not in ("talk", "codev", "reverse"):
            ln = str(lane or "")
        lane_of[jid] = ln
        od = _job_out_dir(j)
        od_of[jid] = od
        if od is None:
            # 取不到产出目录：这一段连派都派不出去，回来一定要说成"没补上"，
            # 不能悄悄从"要补几条"里消失（那会让失败率看起来永远是 0）。
            plan[jid] = 0
            continue
        ttl = _sum_ttl_of(j)
        if ln == "talk":
            todo.append((("s1", jid), _talk_summary, od, ttl))
            todo.append((("s2", jid), _script_head_of, od, ttl))
            plan[jid] = 2
        elif ln == "codev":
            todo.append((("s1", jid), _codev_summary, od, ttl))
            plan[jid] = 1
        elif ln == "reverse":
            todo.append((("s1", jid), _reverse_summary, od, ttl))
            todo.append((("s2", jid), _script_head_of, od, ttl))
            plan[jid] = 2
    t0 = time.time()
    got = _sum_many(todo, pool=pool or _sum_pool())
    warm = {}
    for k, v in (got or {}).items():
        try:
            tag, jid = k[0], k[1]
        except Exception:
            continue
        slot = warm.setdefault(jid, {})
        if tag == "s1" and isinstance(v, dict):
            slot.update(v)
        elif tag == "s2":
            slot["script_head"] = v or ""
    # P140：页面只知道"要补的几条里有几条补回来了"，不知道另外那几条为什么没回来。
    # 现在把"没补上"的也点出来（id + 派了几段）。一律报"没补上"，人只会当成偶发。
    ok_ids, fail = [], []
    for jid, segs in plan.items():
        slot = warm.get(jid) or {}
        hit = bool(slot)
        if lane_of.get(jid) in ("talk", "reverse"):
            # 口播 / 反推真正要的是那一行开场白；只有场记那半段回来也不算补上
            hit = bool(str(slot.get("script_head") or "").strip()) or bool(
                [k for k in slot if k != "script_head"])
        elif lane_of.get(jid) == "codev":
            # P142：只判"回来一个 dict"是不够的——空目录也会拼出一个全是空串和 0 的
            # 摘要（title 空、shots 0、frames 无），`bool(dict)` 为真，于是这条被
            # 当成"补上了"，而它明明什么都读不到。要有实字段才算补上。
            hit = any(slot.get(k) not in (None, "", 0) for k in
                      ("frames", "shots", "total_sec", "style", "ar", "music", "contact", "title"))
        if hit:
            ok_ids.append(jid)
        else:
            # P142：没补上要说清是哪一种。三种原因人要做的事完全不同：
            # 没有目录 → 看这条任务为什么没落盘；目录不在 → 盘上被清过；
            # 目录在但没摘要 → 这一趟真没写出摘要（试片 / 早期目录 / 还在写）。
            _od = od_of.get(jid)
            if not segs:
                _why = "这条任务没有产出目录"
            elif _od is None or not Path(_od).is_dir():
                _why = "产出目录在盘上不在了"
            else:
                _why = "目录里没有可读的摘要文件"
            fail.append({"id": jid, "segs": segs, "why": _why})
    return {"ok": True, "n": len(todo), "ids": ok_ids,
            "warm": {k: v for k, v in warm.items() if k in ok_ids},
            "ok_n": len(ok_ids), "fail": fail, "fail_n": len(fail),
            "ms": round((time.time() - t0) * 1000.0, 1)}


