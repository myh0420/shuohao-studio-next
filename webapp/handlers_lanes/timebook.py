"""handlers_lanes/timebook.py — 时间判官 / 支路访问记账（P191 从 handlers_lanes.py 拆出）。

来源：webapp/handlers_lanes.py 原 L1486–L1767，逐字搬运。唯一改动是把 server 侧的裸名
（jobs / jobs_lock / PROJECT_ROOT / load_config / _json_safe / publish / _jr / _detaicache）
写成 `_deps.xxx`——测试打桩只有 deps 一处落点，拆包不会出现「各持一份副本」。
`tests/_src.py` 的 src_norm() 会把 `_deps.` 前缀剥掉再比，所以按原字面写的静态断言照旧成立。

⚠ 禁止重跑 .tmp/p191_split3.py：一次性迁移脚本，读切前快照；重跑会覆盖此后新增的业务。
"""

from pathlib import Path
import json
import threading
import time


def list_time_verdict(doc, factor=3.0, floor_ms=300.0, need=3, per_floor=1.2):
    """P128：列表耗时有没有退化（读 `logs/list-time.json` 的历史）。

    为什么要有这条判据：P127 起每启动一次就量一遍六支路的冷/热耗时，账有了四期，
    但**没人看**——list-speed.png 是画给人看的，页面上什么都没有。而"某支路突然慢到
    三倍"是那种"不报就没人发现、发现时已经慢了一周"的事。

    口径：
      * 只看**冷**耗时（热耗时本来就是缓存的产物，受预热影响大）；
      * 历史不足 `need` 期就不判——一两期说不出"平常是多少"；
      * 中位数比均值稳：某一期赶上开机扫盘，均值会被它带偏；
      * 现在 > max(`floor_ms`, `factor` × 平常) 才算退化。`floor_ms` 是"绝对值太小就别报"
        （codev 平常 35ms，涨到 120ms 是三倍但对人没影响）。
    返回 `{at, rows:[{lane, now_ms, typical_ms, ratio, alarm}], alarms:[...]}`。
    """
    d = doc if isinstance(doc, dict) else {}
    hist = [h for h in (d.get("history") or [])
            if isinstance(h, dict) and isinstance(h.get("rows"), list)]
    now_rows = None
    if isinstance(d.get("rows"), list):
        now_rows = d.get("rows")
        at = d.get("at") or ""
    elif hist:
        now_rows = hist[-1].get("rows")
        at = hist[-1].get("at") or ""
    else:
        return {"at": "", "rows": [], "alarms": [], "need": int(need)}
    past = [h for h in hist if (h.get("at") or "") != (at or "")]
    # P132：这一期是"启动时量的"还是"定时量的"。两把尺子量出来的数不能当同一列读——
    # 启动那趟是冷启动刚过、缓存全空；定时那趟可能刚有人翻过列表、缓存还是热的。
    src = str(d.get("src") or "")
    if not src and hist:
        src = str((hist[-1] or {}).get("src") or "")
    if not past and hist:
        # 老账没有顶层 rows，只有 history：最后一期就是"现在"，前面几期才是"平常"
        past = hist[:-1]
    by_lane = {}
    for h in past:
        for r in (h.get("rows") or []):
            lane = str((r or {}).get("lane") or "")
            try:
                v = float((r or {}).get("cold_ms"))
            except (TypeError, ValueError):
                continue
            # P131：顺手把那条账的"条数"也带上。条数缺/为 0 的期次在下面只用毫秒，
            # 不当成"每条 0 毫秒"——老账没有这一列，那是**不知道**，不是"没有任务"。
            try:
                j = float((r or {}).get("jobs"))
            except (TypeError, ValueError):
                j = None
            if j is not None and j <= 0:
                j = None
            if lane and v > 0:
                by_lane.setdefault(lane, []).append((v, j))
    rows, alarms = [], []
    for r in (now_rows or []):
        lane = str((r or {}).get("lane") or "")
        if not lane:
            continue
        try:
            now = float((r or {}).get("cold_ms"))
        except (TypeError, ValueError):
            continue
        try:
            now_jobs = int((r or {}).get("jobs"))
        except (TypeError, ValueError):
            now_jobs = None
        if now_jobs is not None and now_jobs <= 0:
            now_jobs = None
        pairs = by_lane.get(lane) or []
        vals = sorted(p[0] for p in pairs)
        pers = sorted(p[0] / p[1] for p in pairs if p[1])
        item = {"lane": lane, "now_ms": round(now, 1), "typical_ms": None,
                "ratio": None, "alarm": False, "samples": len(vals),
                "now_jobs": now_jobs, "now_per": None, "typical_per": None,
                "unit": "ms", "per_samples": len(pers)}
        if len(vals) >= int(need):
            med = vals[len(vals) // 2] if len(vals) % 2 else (
                (vals[len(vals) // 2 - 1] + vals[len(vals) // 2]) / 2.0)
            item["typical_ms"] = round(med, 1)
            # P131：能按"每条多少毫秒"判就按每条判。
            # 440 条读 292 毫秒和 30 条读 292 毫秒是两回事：前者一切正常，
            # 后者是真的慢了。只在**当期和历史期都有条数**时才换尺子，
            # 换不动就老实退回绝对毫秒，并在 unit 上写明用的是哪把尺子。
            per_now = (now / now_jobs) if now_jobs else None
            if per_now is not None and len(pers) >= int(need):
                med_per = pers[len(pers) // 2] if len(pers) % 2 else (
                    (pers[len(pers) // 2 - 1] + pers[len(pers) // 2]) / 2.0)
                item["unit"] = "per_job"
                item["now_per"] = round(per_now, 3)
                item["typical_per"] = round(med_per, 3)
                item["ratio"] = round(per_now / med_per, 2) if med_per > 0 else None
                item["alarm"] = bool(per_now > max(float(per_floor), float(factor) * med_per))
            else:
                item["ratio"] = round(now / med, 2) if med > 0 else None
                item["alarm"] = bool(now > max(float(floor_ms), float(factor) * med))
            if item["alarm"]:
                alarms.append(item)
        rows.append(item)
    return {"at": at, "rows": rows, "alarms": alarms, "need": int(need),
            "factor": float(factor), "floor_ms": float(floor_ms),
            "per_floor": float(per_floor), "src": src}


# ── P129/P130：支路访问记账（预热名额的权重来源）────────────────────────────
# 预热按条数分是"按库存分"，真正该热的是**人正在打开的那个支路**。这里只记次数与末次
# 时刻，落盘节流（60 秒且攒够 1 次 / 或攒够 20 次）——这个函数走在列表请求主路径上，
# 每来一次就写一次盘会把"打开列表"自己变慢，那就成了为了快而慢。
#
# P130 两处改：
# ① 信号分两种。打开支路只是路过（列表页一进来就触发），点开某条详情才是真要干这件事，
#    所以后者按 3 条算。权重 = 1 + min(近七天"打开 + 3×点开", 6)，仍有 1–7 的天花板。
# ② 账从"累计次数"改成"逐日计数"。原来 n 是开天辟地累计的，开一年权重永远是 7，
#    "最近打开"四个字会慢慢变成"曾经打开"。现在按天记，权重只看最近 7 天，
#    30 天前的日账自动清掉（账本不该无限长）。
_VISIT_LOCK = threading.Lock()
_VISIT = {"doc": None, "dirty": 0, "t": 0.0}
_VISIT_KEEP_DAYS = 30        # 日账保留天数
_VISIT_WINDOW_DAYS = 7       # 权重只看最近这么多天
_VISIT_OPEN_WEIGHT = 3       # 点开某条 = 打开支路的 3 倍
_VISIT_MAX_BONUS = 6         # 权重上限 7


def _visit_path():
    return Path(__file__).resolve().parents[2] / "logs" / "lane-visit.json"


def _visit_today():
    return time.strftime("%Y-%m-%d")


def _visit_load():
    try:
        d = json.loads(_visit_path().read_text(encoding="utf-8"))
        return {k: v for k, v in (d.get("lanes") or {}).items() if isinstance(v, dict)}
    except Exception:
        return {}


def _visit_save(doc):
    try:
        p = _visit_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"v": 2, "lanes": doc}, ensure_ascii=False, indent=1),
                     encoding="utf-8")
    except Exception:
        pass


def _visit_trim(rec, keep_days=_VISIT_KEEP_DAYS, today=None):
    """把某支路的日账裁到最近 keep_days 天。返回同一个 dict（就地改）。"""
    days = rec.get("days")
    if not isinstance(days, dict) or not days:
        rec["days"] = {} if not isinstance(days, dict) else days
        return rec
    try:
        base = time.mktime(time.strptime(today or _visit_today(), "%Y-%m-%d"))
    except Exception:
        return rec
    cut = base - (max(1, int(keep_days)) - 1) * 86400.0
    for k in list(days.keys()):
        try:
            t = time.mktime(time.strptime(str(k), "%Y-%m-%d"))
        except Exception:
            days.pop(k, None)
            continue
        if t < cut:
            days.pop(k, None)
    return rec


def lane_visit_note(lane, kind="visit"):
    """记一次"某支路被打开"（kind=visit）或"点开了某一条"（kind=open）。

    空 lane（= 全部）不记：它不是某一条支路。
    日账形如 `{"2026-12-27": {"v": 3, "o": 1}}`；支路行上仍保留累计的 n / last，
    是给人看"这条支路一共被碰过多少次"的，权重不读它。
    """
    lane = str(lane or "").strip()
    if not lane or lane == "all":
        # 空 = 全部；"all" 是前端"全部页签"传下来的同一个意思。它不是一个支路，
        # 记进来只会让账多一行永不被预热选中的记录。
        return
    key = "o" if str(kind or "").strip().lower() == "open" else "v"
    with _VISIT_LOCK:
        doc = _VISIT["doc"]
        if doc is None:
            doc = _VISIT["doc"] = _visit_load()
        rec = doc.setdefault(lane, {})
        if not isinstance(rec.get("days"), dict):
            # 老格式（只有 n / last）：不搬那个累计数——把它塞进某一天，正是这一条要修的病。
            # 只保留"那天开过"这一个事实，从今天重新开始按天记。
            old_last = str(rec.get("last") or "")
            rec["days"] = {}
            if old_last:
                try:
                    _d = time.strftime("%Y-%m-%d", time.strptime(old_last, "%Y-%m-%d %H:%M:%S"))
                    rec["days"][_d] = {"v": 1, "o": 0}
                except Exception:
                    pass
        day = rec["days"].setdefault(_visit_today(), {"v": 0, "o": 0})
        try:
            day[key] = int(day.get(key) or 0) + 1
        except (TypeError, ValueError):
            day[key] = 1
        try:
            rec["n"] = int(rec.get("n") or 0) + 1
        except (TypeError, ValueError):
            rec["n"] = 1
        rec["last"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _visit_trim(rec)
        _VISIT["dirty"] += 1
        now = time.time()
        if _VISIT["dirty"] >= 20 or (now - (_VISIT["t"] or 0.0) >= 60.0):
            _visit_save(doc)
            _VISIT["dirty"] = 0
            _VISIT["t"] = now


def lane_visit_weights(days=None, doc=None):
    """最近 N 天（默认 7）的权重：`1 + min(打开 + 3×点开, 6)`，没碰过 = 1（不在表里）。

    上限 7：保底 20 条已经保证冷门支路不至于饿死，余量该偏向常用的，但不能偏到
    "别的支路一条都分不到"。只看窗口内的日账——超出窗口的天数不计，这正是
    "最近打开"与"曾经打开"的区别。
    """
    win = _VISIT_WINDOW_DAYS if days is None else int(days)
    if isinstance(doc, dict):
        d = doc
    else:
        # 盘上的账是节流落盘的（60 秒 / 20 次），内存里那份才是最新的。
        # 不先看内存，就会出"刚点开一条、接口报回来的权重还是旧的"这种事——
        # P130 单跑接口时就撞到了：连点两次，两次都是 4.0。
        d = _VISIT["doc"] if isinstance(_VISIT["doc"], dict) else _visit_load()
    if not isinstance(d, dict):
        return {}
    today = _visit_today()
    try:
        base = time.mktime(time.strptime(today, "%Y-%m-%d"))
    except Exception:
        return {}
    cut = base - (max(1, int(win)) - 1) * 86400.0
    out = {}
    for lane, rec in d.items():
        # 只认 dict 行。账文件的顶层还带 v / lanes 两个键，传错了（把整份 doc 当 lanes）
        # 也不该炸——单测就踩过这个，AttributeError。
        if not isinstance(rec, dict):
            continue
        days_rec = rec.get("days")
        v = o = 0
        if isinstance(days_rec, dict):
            for k, cell in days_rec.items():
                if not isinstance(cell, dict):
                    continue
                try:
                    t = time.mktime(time.strptime(str(k), "%Y-%m-%d"))
                except Exception:
                    continue
                if t < cut:
                    continue
                try:
                    v += int(cell.get("v") or 0)
                except (TypeError, ValueError):
                    pass
                try:
                    o += int(cell.get("o") or 0)
                except (TypeError, ValueError):
                    pass
        else:
            # 老格式只有 n / last：窗口内给 1.0 的底（不搬累计数，理由见 lane_visit_note）
            try:
                t = time.mktime(time.strptime(str(rec.get("last") or ""), "%Y-%m-%d %H:%M:%S"))
            except Exception:
                t = 0.0
            v = 1 if t >= cut else 0
        score = v + _VISIT_OPEN_WEIGHT * o
        if score <= 0:
            continue
        out[str(lane)] = 1.0 + min(float(_VISIT_MAX_BONUS), float(score))
    return out


