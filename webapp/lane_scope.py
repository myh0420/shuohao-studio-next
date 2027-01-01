# -*- coding: utf-8 -*-
"""lane_scope.py — 支路口径的唯一入口（P80）。

背景：`jobs` 是**一张表、四个工作台共用**。P79 之前，谁读这张表都全量拿，
于是主站「剧情短剧」页里 9 成是口播/拆片/轻剪的任务；P79 给各入口加了过滤，
但"哪些入口该过滤、缺省是什么"散在 6 个文件里，靠记性维持一致 —— 这正是
第六处漏的温床（P79 就是漏了轻剪徽标和清理表格的支路列）。

这一版把口径收成一处：
1. `lane_of` / `norm_scope` / `match` / `filter_rows` 是纯函数，好单测；
2. `ENDPOINTS` 登记每个消费点的**缺省口径**，调用方必须写出自己的名字
   （`scope_for("jobs.list", raw)`），这样 grep 就能证明"每个入口都表过态"；
3. `journal()` 把每次取数的口径记一行到 `.jobs/list_scope.jsonl`（滚动上限），
   以后排查"列表怎么突然少了/慢了"时，先看这笔账：是口径变了还是数据变了。

口径取值：
- `all`：不过滤；
- `lanes`：除剧情短剧以外的所有支路（支路工作台的缺省视角）；
- 具体支路名：只看这一条；
- 空串：按该入口的缺省。
"""
import json
import os
import threading
import time
from pathlib import Path

LANE_DRAMA = "drama"
LANE_ORDER = ("drama", "talk", "codev", "reverse", "cut", "persona")
LANE_LABELS = {
    "drama": "剧情短剧",
    "talk": "图形口播",
    "codev": "代码视频",
    "reverse": "拆片分析",
    "cut": "轻剪辑",
    "persona": "数字人",
}
SCOPE_ALL = "all"
SCOPE_LANES = "lanes"

# 每个消费点的缺省口径。写在这里就是"表过态"：新增入口必须来这张表加一行，
# 否则 tests/lanes/selftest_p80_batch.py 的守卫项会失败。
ENDPOINTS = {
    "jobs.list": SCOPE_ALL,      # GET /api/jobs —— 公用接口，桌面壳/脚本在用，不能改缺省
    "lanes.jobs": SCOPE_LANES,   # GET /api/lanes/jobs —— 支路工作台，缺省不含 drama
    "jobs.delete": SCOPE_ALL,    # DELETE /api/jobs —— 只有显式传 lane 才收窄
    "job.restart": LANE_DRAMA,   # POST /api/job/<id>/restart —— 支路一律拒
    "watchdog": LANE_DRAMA,      # 兜底看门狗 —— 支路不许自动拉起
    "runs.gc": SCOPE_ALL,        # POST /api/runs/gc —— 清盘全局，行上标 lane
    "trend": LANE_DRAMA,         # ⑩ 质量趋势 —— 只算主线 run
}

JOURNAL_NAME = "list_scope.jsonl"
JOURNAL_CAP = 400          # 保留行数
_TRIM_SLACK = 40           # 超过 cap+slack 才重写一次，避免每行都读全文件
# P81：写放大治理。2 秒一次轮询、同一口径同一规模，没必要每行都落盘；
# 30 秒内同 (入口, 口径) 且行数/全表规模都没变 → 跳过。口径变了、数据变了、
# 或过了 30 秒的心跳点，照写不误。可用环境变量覆盖（0=每行都写）。
JOURNAL_THROTTLE_SEC = 30.0
_J_LOCK = threading.Lock()
_J_STATE = {"path": "", "lines": -1}
_J_LAST = {}               # (endpoint, scope) -> (写入时刻, rows, 全表条数)


def _throttle_sec():
    try:
        v = float(os.environ.get("SHUOHAO_SCOPE_LOG_SEC", "") or JOURNAL_THROTTLE_SEC)
    except Exception:
        v = JOURNAL_THROTTLE_SEC
    return max(0.0, v)


def lane_of(job):
    """任务属于哪个支路。null 一律算剧情短剧。

    `lane` 是后加的列，老行没有值，而老行本来就是短剧任务。把它们当"未知支路""，
    一旦按支路过滤就会整批消失 —— 那不是过滤，是数据丢失的观感。
    """
    return str((job or {}).get("lane") or LANE_DRAMA).strip().lower()


def norm_scope(raw, default=SCOPE_ALL):
    """把请求参数归一成口径。空串 → 该入口的缺省；`*`/`any` → all。"""
    s = str(raw or "").strip().lower()
    if not s:
        return default
    if s in ("*", "any"):
        return SCOPE_ALL
    return s


def scope_for(endpoint, raw=None):
    """取某个入口本次生效的口径（缺省来自 ENDPOINTS）。"""
    if endpoint not in ENDPOINTS:
        # 没登记的入口不许"顺手用一下"：宁可报错，也不要出现第五种缺省
        raise KeyError("未登记的支路口径入口：%s" % endpoint)
    return norm_scope(raw, ENDPOINTS[endpoint])


def match(job, scope):
    """这一行是否落在给定范围内。"""
    s = norm_scope(scope)
    if s == SCOPE_ALL:
        return True
    if s == SCOPE_LANES:
        return lane_of(job) != LANE_DRAMA
    return lane_of(job) == s


def allows(endpoint, job, raw=None):
    """某个入口能不能碰这条任务（重启、看门狗这类"固定口径"入口用它）。"""
    return match(job, scope_for(endpoint, raw))


def filter_rows(rows, scope):
    """按口径筛一层（dict 或 list 都行；dict 保持键）。"""
    if isinstance(rows, dict):
        return {k: v for k, v in rows.items() if match(v, scope)}
    return [r for r in rows if match(r, scope)]


def count_by_lane(rows):
    """口径账里那串计数：drama/talk/reverse/cut/... 各多少。"""
    out = {}
    it = rows.values() if isinstance(rows, dict) else rows
    for j in it:
        k = lane_of(j)
        out[k] = out.get(k, 0) + 1
    return out


def _count_lines(p):
    try:
        with open(p, "rb") as f:
            return f.read().count(b"\n")
    except FileNotFoundError:
        return 0
    except Exception:
        return 0


def _trim(p, cap):
    """只留最后 cap 行。写临时文件再 os.replace —— 半截账比没账更误导。"""
    try:
        lines = Path(p).read_text(encoding="utf-8", errors="replace").splitlines()
        keep = lines[-cap:] if cap > 0 else []
        tmp = Path(str(p) + ".tmp")
        tmp.write_text("\n".join(keep) + ("\n" if keep else ""), encoding="utf-8")
        os.replace(tmp, p)
    except Exception:
        pass


def journal(jobs_dir, endpoint, scope, rows, ms=0, extra=None, cap=JOURNAL_CAP,
            now=None, throttle=None):
    """记一行取数账。永远不抛：账是排查工具，不能反过来把接口打挂。

    P81：默认节流（30 秒 / 同入口同口径同规模）。返回 True 表示真的写了，
    False 表示被节流跳过 —— 调用方不需要关心，但单测要靠它验行为。
    """
    try:
        d = Path(jobs_dir)
        p = d / JOURNAL_NAME
        t = time.time() if now is None else float(now)
        th = _throttle_sec() if throttle is None else max(0.0, float(throttle))
        _all = (extra or {}).get("all")
        _key = (str(endpoint), str(scope))
        _prev = _J_LAST.get(_key)
        if (_prev and th > 0 and (t - _prev[0]) < th
                and _prev[1] == int(rows) and _prev[2] == _all):
            return False
        _J_LAST[_key] = (t, int(rows), _all)
        rec = {
            "t": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)),
            "ep": endpoint,
            "scope": scope,
            "rows": int(rows),
            "ms": int(ms),
        }
        if extra:
            for k, v in extra.items():
                rec[k] = v
        line = json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n"
        key = str(p)
        with _J_LOCK:
            if _J_STATE["path"] != key:
                _J_STATE["path"] = key
                _J_STATE["lines"] = _count_lines(p)
            d.mkdir(parents=True, exist_ok=True)
            with open(p, "a", encoding="utf-8") as f:
                f.write(line)
            _J_STATE["lines"] += 1
            if _J_STATE["lines"] > cap + _TRIM_SLACK:
                _trim(p, cap)
                _J_STATE["lines"] = _count_lines(p)
        return True
    except Exception:
        return False


def journal_state(jobs_dir, cap=JOURNAL_CAP):
    """(当前行数, 上限)：给响应头 X-Jobs-Scope-Log 用，不读文件。"""
    p = str(Path(jobs_dir) / JOURNAL_NAME)
    with _J_LOCK:
        if _J_STATE["path"] != p:
            _J_STATE["path"] = p
            _J_STATE["lines"] = _count_lines(p)
        return _J_STATE["lines"], cap


def read_journal(jobs_dir, n=20):
    """读最近 n 行（新的在后）。坏行跳过，不抛。"""
    p = Path(jobs_dir) / JOURNAL_NAME
    try:
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    except Exception:
        lines = []
    if n and n > 0:
        lines = lines[-n:]
    out = []
    for ln in lines:
        ln = ln.strip()
        if not ln:
            continue
        try:
            out.append(json.loads(ln))
        except Exception:
            continue
    return out


def lane_labels():
    return dict(LANE_LABELS)
