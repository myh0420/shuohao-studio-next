"""handlers_lanes/weighthist.py — 成本剔除 / 权重历史 / 时间历史裁剪（P191 从 handlers_lanes.py 拆出）。

来源：webapp/handlers_lanes.py 原 L2792–L2993，逐字搬运。唯一改动是把 server 侧的裸名
（jobs / jobs_lock / PROJECT_ROOT / load_config / _json_safe / publish / _jr / _detaicache）
写成 `_deps.xxx`——测试打桩只有 deps 一处落点，拆包不会出现「各持一份副本」。
`tests/_src.py` 的 src_norm() 会把 `_deps.` 前缀剥掉再比，所以按原字面写的静态断言照旧成立。

⚠ 禁止重跑 .tmp/p191_split3.py：一次性迁移脚本，读切前快照；重跑会覆盖此后新增的业务。
"""

from pathlib import Path
import json
import os
import shutil
import time
from .timebook import _VISIT, _VISIT_MAX_BONUS, _VISIT_OPEN_WEIGHT, _visit_load, _visit_today


def _cost_path():
    return Path(__file__).resolve().parents[2] / "logs" / "codev-cost.json"


def cost_drop_rows(picks, path=None, confirm=False):
    """把体检列出来的几条从账里剔掉（P137）。`confirm=False` 只回"要剔哪几条"。

    备份与审计走的是和"合并/撤销"同一套命名（`codev-cost.bak-<时间>.json`），
    所以剔错了还能在页面上用「撤销（5s）」那条路恢复——不必再教一遍怎么拷备份。
    """
    from lanes import codev as _cvd
    p = Path(path) if path else (Path(__file__).resolve().parents[2]
                                 / "logs" / "codev-cost.json")
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {"ok": False, "why": "账读不出来"}
    if not isinstance(doc, dict):
        return {"ok": False, "why": "账不是一份对象"}
    buckets = doc.get("buckets") if isinstance(doc.get("buckets"), dict) else {}
    want = []
    for x in (picks or []):
        if not isinstance(x, dict):
            continue
        want.append((str(x.get("bucket") or ""), str(x.get("at") or ""),
                     str(x.get("job") or "")))
    if not want:
        return {"ok": False, "why": "没给要剔哪几条"}
    hit, miss, new = [], [], {}
    for k, rows in buckets.items():
        if not isinstance(rows, list):
            new[k] = rows
            continue
        keep = []
        for r in rows:
            key = (str(k), str((r or {}).get("at") or ""), str((r or {}).get("job") or ""))
            if key in want:
                hit.append({"bucket": k, "at": key[1], "job": key[2]})
            else:
                keep.append(r)
        new[k] = keep
    for w in want:
        if not any(h["bucket"] == w[0] and h["at"] == w[1] and h["job"] == w[2] for h in hit):
            miss.append({"bucket": w[0], "at": w[1], "job": w[2]})
    out = {"ok": True, "dry_run": not bool(confirm), "drop_n": len(hit),
           "will": hit, "miss": miss, "backup": "", "audit": "",
           "at": time.strftime("%Y-%m-%d %H:%M:%S"), "buckets_after": {}}
    if not hit:
        out["ok"] = False
        out["why"] = "这几条在账里找不到（可能已经剔过了）"
        return out
    out["buckets_after"] = {k: (len(v) if isinstance(v, list) else 0) for k, v in new.items()}
    if not confirm:
        return out
    try:
        bak = p.parent / ("codev-cost.bak-%s.json" % time.strftime("%Y%m%d-%H%M%S"))
        if p.is_file():
            shutil.copy2(str(p), str(bak))
            out["backup"] = bak.name
        payload = {"v": 1, "buckets": new, "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                   "dropped": hit}
        tmp = p.with_name(p.name + ".part")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(str(tmp), str(p))
    except Exception as e:                       # noqa: BLE001
        return {"ok": False, "why": "写账失败：%s" % str(e)[:120]}
    try:
        ap = p.parent / "codev-cost-merge.json"
        hist = []
        try:
            hist = json.loads(ap.read_text(encoding="utf-8")) or []
        except Exception:
            hist = []
        if not isinstance(hist, list):
            hist = []
        hist.append({"at": out["at"], "dry": False, "backup": out["backup"],
                     "dropped": hit})
        ap.write_text(json.dumps(hist[-40:], ensure_ascii=False, indent=1), encoding="utf-8")
        out["audit"] = ap.name
    except Exception:
        pass
    return out


def lane_weight_hist(days=7, doc=None):
    """P131：近 N 天**每天**各支路的权重曲线，给页面画一条小折线。
    某天的权重 = 1 + min(那天往前数 N 天窗口内的「打开 + 3×点开」, 6)。
    为什么按"截至那天"算、而不是把今天的总账摊给每一天：这条曲线要回答的是
    "这条支路这几天是不是一直在被用"。用今天的账反推，七个点会全部相等——
    那就等于又画了一遍现在那个数字，白画。
    """
    win = max(1, int(days or 7))
    if isinstance(doc, dict):
        d = doc
    else:
        d = _VISIT["doc"] if isinstance(_VISIT["doc"], dict) else _visit_load()
    today = _visit_today()
    try:
        base = time.mktime(time.strptime(today, "%Y-%m-%d"))
    except Exception:
        return {"dates": [], "lanes": {}, "window": win}
    dates = [time.strftime("%Y-%m-%d", time.localtime(base - (win - 1 - i) * 86400.0))
             for i in range(win)]
    out = {}
    first_today = {}
    for lane, rec in (d or {}).items():
        if not isinstance(rec, dict):
            continue
        cells = rec.get("days") if isinstance(rec.get("days"), dict) else {}
        series = []
        for dt in dates:
            try:
                t_end = time.mktime(time.strptime(dt, "%Y-%m-%d"))
            except Exception:
                t_end = base
            t_start = t_end - (win - 1) * 86400.0
            score = 0
            for k, cell in cells.items():
                if not isinstance(cell, dict):
                    continue
                try:
                    t = time.mktime(time.strptime(str(k), "%Y-%m-%d"))
                except Exception:
                    continue
                if t < t_start or t > t_end:
                    continue
                try:
                    score += int(cell.get("v") or 0) + _VISIT_OPEN_WEIGHT * int(cell.get("o") or 0)
                except (TypeError, ValueError):
                    pass
            series.append(round(1.0 + min(float(_VISIT_MAX_BONUS), float(score)), 2))
        # P132：今天是不是"第一次被碰"。判据两样都要：今天这一格**真有记录**，
        # 且末点比前一点高。只看"末点 > 前点"会把"昨天碰了一下、今天没碰"的线也标上
        # （窗口一滑，前天那笔掉出去，末点反而更高），那就说反了。
        _cell_today = cells.get(today) if isinstance(cells.get(today), dict) else {}
        try:
            _n_today = (int(_cell_today.get("v") or 0)
                        + _VISIT_OPEN_WEIGHT * int(_cell_today.get("o") or 0))
        except (TypeError, ValueError):
            _n_today = 0
        if _n_today > 0 and len(series) >= 2 and series[-1] > series[-2]:
            first_today[str(lane)] = True
        out[str(lane)] = series
    return {"dates": dates, "lanes": out, "window": win,
            "today": today, "today_first": first_today}


def merge_time_hist(old, rows, at, keep=20, src=""):
    """P127：把这一次量的列表耗时并进历史，只留最近 keep 期。
    `old` 是上一次落盘的整份账（可能是 None 或损坏的 dict）；`rows` 是这一期的行。
    只保留 `at` 与 `rows` 两样，别的（历史自己的历史）不再嵌套，免得越滚越大。
    P132：`src` 是"这一期是怎么来的"（boot = 启动量的 / timer = 定时量的）。
    老账没有这一列就照旧不写，免得把"不知道"写成"启动量的"。
    """
    hist = []
    if isinstance(old, dict):
        h = old.get("history")
        if isinstance(h, list):
            hist = [x for x in h if isinstance(x, dict) and x.get("at")]
        elif old.get("at") and isinstance(old.get("rows"), list):
            hist = [{"at": old.get("at"), "rows": old.get("rows")}]
    item = {"at": at, "rows": rows}
    if src:
        item["src"] = str(src)
    hist.append(item)
    return hist[-max(1, int(keep)):]


def trim_time_hist(doc, keep=7):
    """P129：把耗时账里的历史压成"近 keep 期 × {期次, 支路冷耗时}"，给页面画小表。

    为什么不直接把 history 原样下发：账里一期 6 行，还带 bytes / delay 之类页面
    根本不用的字段；20 期原样下发就是"为了画一张 7 行的小表，传 20 期的账"。
    这里一次压到位，顺手把坏行剔掉（老账早期版本可能没有 cold_ms）。
    """
    keep = max(1, int(keep))
    out = []
    for h in [x for x in ((doc or {}).get("history") or []) if isinstance(x, dict)][-keep:]:
        rows, n_all = [], None
        for r in (h.get("rows") or []):
            try:
                rows.append({"lane": str(r.get("lane") or ""),
                             "cold_ms": round(float(r.get("cold_ms")), 1)})
            except (TypeError, ValueError, AttributeError):
                continue
            # P130：那一期"全部"那条的任务数 = 当期任务总数。老账没有这一列，
            # 就留 None（页面画"–"），不拿 rows 的条数冒充——两者不是一个意思。
            if str(r.get("lane") or "") == "全部":
                try:
                    n_all = int(r.get("jobs"))
                except (TypeError, ValueError):
                    n_all = None
        if rows:
            item = {"at": h.get("at") or "", "rows": rows, "jobs": n_all}
            # P132：这一期是怎么来的也要跟着下去，否则页面那列"怎么来的"永远是 —。
            # 老账没有 src 就不写这个键（页面画 —，不替它猜成"启动量的"）。
            if h.get("src"):
                item["src"] = str(h.get("src"))
            out.append(item)
    return out


