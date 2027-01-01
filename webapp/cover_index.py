"""覆盖账的汇总索引（P170）：371 个 run 目录里只有 19 个有 `cover.json`。

## 问题

列表那六个字「覆盖 465 · 继承 180」（P109）来自每个 run 目录里的 `cover.json`。
只有打开过详情页的目录才有这份文件 —— 实测 371 个目录里 19 个有（5%）。
而列表为这 5% 付出了 **371 次 `is_file`**：新进程、冷目录项下一共 13.7 秒
（371 × 约 37 ms，机械盘随机 stat 就是这个量级），第二轮页缓存热了才降到 0.3 秒。

这也解释了那两次"偶发"：一次列表 11 秒、一次 28 秒 —— 都不是算得慢，是
系统缓存被别人冲刷掉之后，重新去 371 个目录里找 352 个不存在的文件。

## 做法

1. 写侧登记：详情页算完顺手落 `cover.json` 时（P109 那一步），同时登进索引。
   以后新目录都是"有就有、一次登记"。
2. 读侧只读索引这一份（走 `file_index` 的 mtime 复用），列表不再问目录。
3. 老数据由 `backfill()` 一次性补：**一次 scandir 看名字**，不逐路径 stat。

## 边界

- 索引里没有 = "这个目录还没有覆盖账"，不是"覆盖 0"。语义与 `cover.json` 不存在一致。
- 索引按 rel 记；目录被删就 prune。要逐个真问用 `SHUOHAO_NO_COVER_INDEX=1`。
- backfill 是后台动作（预热线程里跑），**不挡首屏**：还没补到的行最多这一次不挂标记。
"""

import json
import os
import time
from pathlib import Path

import file_index

NAME = "cover_index.json"
VER = 1
MAX_ROWS = 6000


def jobs_dir():
    return Path(__file__).resolve().parent / ".jobs"


def project_root():
    return Path(__file__).resolve().parent.parent


def path_of(jobs_dir_=None):
    return Path(jobs_dir_ or jobs_dir()) / NAME


def on():
    return str(os.environ.get("SHUOHAO_NO_COVER_INDEX", "") or "").strip().lower() \
        not in ("1", "true", "on", "yes")


def _empty():
    return {"v": VER, "entries": {}}


def load(jobs_dir_=None):
    return file_index.load(path_of(jobs_dir_), VER, _empty)


def _row(d):
    try:
        span = int(d.get("span") or 0)
    except Exception:
        span = 0
    if span <= 0:
        return None
    return {"span": span,
            "rendered": int(d.get("rendered_span") or 0),
            "copied": int(d.get("copied_span") or 0),
            "rounds": int(d.get("rounds") or 0),
            "last_at": str(d.get("last_at") or "")}


def rel_of(out_dir):
    """绝对 run 目录 → 项目内相对写法（列表里就是这么记的）。越界返回空串。"""
    try:
        p = Path(out_dir).resolve()
        root = project_root().resolve()
        return str(p.relative_to(root))
    except Exception:
        return ""


def register(out_dir, doc, jobs_dir_=None):
    """详情页写完 `cover.json` 之后调一次。返回是否写进了索引。"""
    if not on():
        return False
    rel = rel_of(out_dir)
    if not rel:
        return False
    row = _row(doc if isinstance(doc, dict) else {})
    if row is None:
        return False
    try:
        idx = load(jobs_dir_)
        ent = idx.setdefault("entries", {})
        ent[rel] = row
        if len(ent) > MAX_ROWS:
            _trim(ent)
        return save(idx, jobs_dir_)
    except Exception:
        return False


def _trim(ent):
    rows = sorted(ent.items(), key=lambda kv: str((kv[1] or {}).get("last_at") or ""))
    for k, _ in rows[:len(ent) - MAX_ROWS]:
        ent.pop(k, None)


def get(rel, jobs_dir_=None, idx=None):
    """列表行要的那四个数；没有就 None（与 `cover.json` 不存在时一样）。

    `idx` 传已 `load()` 好的那份：一次列表 491 行各读一遍索引会让每行都 stat
    一次文件（实测 868 ms）。传进来就只查 dict。
    """
    if not rel:
        return None
    if not on():
        return _get_live(rel)
    if idx is None:
        idx = load(jobs_dir_)
    row = (idx.get("entries") or {}).get(str(rel))
    if not isinstance(row, dict):
        return None
    return {"span": int(row.get("span") or 0),
            "rendered": int(row.get("rendered") or 0),
            "copied": int(row.get("copied") or 0),
            "rounds": int(row.get("rounds") or 0)}


def _get_live(rel):
    """开关关掉时的老路（逐个 is_file + 读）。只在排查/单测里用。"""
    try:
        p = project_root() / str(rel) / "cover.json"
        if not p.is_file():
            return None
        row = _row(json.loads(p.read_text(encoding="utf-8")) or {})
        if row is None:
            return None
        return {"span": row["span"], "rendered": row["rendered"],
                "copied": row["copied"], "rounds": row["rounds"]}
    except Exception:
        return None


def backfill(jobs_dir_=None, gate=None, root=None):
    """一次性补老数据：**看目录名**，不逐路径 stat。

    `output/` 下扫一层；`output/_tests/` 再下一层（那里是各个 case 目录）。
    `gate(i)` 每到一次目录边界问一句"现在要不要让路"（预热那套），返回 True 就停。
    返回 (扫到几个 cover.json, 跳过几个, 是否被打断)。
    """
    root = Path(root or project_root())
    out = root / "output"
    found = skipped = 0
    ent_new = {}
    if not out.is_dir():
        return 0, 0, False
    i = 0

    def scan(dir_):
        nonlocal found, skipped, i
        i += 1
        if gate is not None:
            try:
                if gate(i):
                    return True
            except Exception:
                pass
        try:
            with os.scandir(str(dir_)) as it:
                names = {e.name for e in it}
        except Exception:
            return False
        if "cover.json" not in names:
            skipped += 1
            return False
        try:
            d = json.loads((Path(dir_) / "cover.json").read_text(encoding="utf-8") or "{}")
        except Exception:
            return False
        rel = rel_of(dir_)
        row = _row(d) if rel else None
        if row is not None:
            ent_new[rel] = row
            found += 1
        return False

    try:
        with os.scandir(str(out)) as it:
            subs = [e.path for e in it if e.is_dir()]
    except Exception:
        return 0, 0, False
    for p in subs:
        if os.path.basename(p) == "_tests":
            # `_tests` 下面不是平的：`_tests/p132/prev-xxxx` 才是真目录（P132 那些"上一版"
            # 对比 case 就长这样）。以前只往下钻一层，等于把这一批老数据全漏了
            # ——单测里 `backfill` 对 `_tests/p132/prev-x` 直接返回"跳过 1 个"就是这么来的。
            try:
                with os.scandir(p) as it:
                    deeper = [e.path for e in it if e.is_dir()]
            except Exception:
                deeper = []
            for q in deeper:
                if scan(q):                      # case 目录自己也可能有一份
                    return found, skipped, True
                try:
                    with os.scandir(q) as it:
                        leaves = [e.path for e in it if e.is_dir()]
                except Exception:
                    leaves = []
                for leaf in leaves:
                    if scan(leaf):
                        return found, skipped, True
        else:
            if scan(p):
                return found, skipped, True
    if on() and ent_new:
        try:
            idx = load(jobs_dir_)
            ent = idx.setdefault("entries", {})
            added = 0
            for k, v in ent_new.items():
                if k not in ent:
                    ent[k] = v
                    added += 1
            if added:
                save(idx, jobs_dir_)
        except Exception:
            pass
    return found, skipped, False


def prune(keep_rels, jobs_dir_=None):
    idx = load(jobs_dir_)
    ent = idx.get("entries") or {}
    keep = {str(x) for x in (keep_rels or [])}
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


def stat(jobs_dir_=None):
    return {"rows": len((load(jobs_dir_).get("entries") or {})),
            "at": time.strftime("%Y-%m-%d %H:%M:%S")}
