"""handlers_lanes/rerun.py — 支路续跑材料与续跑回执（P191 从 handlers_lanes.py 拆出）。

来源：webapp/handlers_lanes.py 原 L769–L971，逐字搬运。唯一改动是把 server 侧的裸名
（jobs / jobs_lock / PROJECT_ROOT / load_config / _json_safe / publish / _jr / _detaicache）
写成 `_deps.xxx`——测试打桩只有 deps 一处落点，拆包不会出现「各持一份副本」。
`tests/_src.py` 的 src_norm() 会把 `_deps.` 前缀剥掉再比，所以按原字面写的静态断言照旧成立。

⚠ 禁止重跑 .tmp/p191_split3.py：一次性迁移脚本，读切前快照；重跑会覆盖此后新增的业务。
"""

from pathlib import Path
import json
import time
from . import deps as _deps
from .detail import LANE_RERUN_LANES, _read_json


def _rerun_src_path(raw):
    """config 里的路径类材料 → 绝对路径。

    解析口径跟各支路自己跑时一致（reverse 相对 `scripts` 的父、cut 相对 `webapp`
    的父，两者都是项目根），所以这里统一按 PROJECT_ROOT 拼——同一份 config
    在两处解析出两个路径，是"续跑明明该跑却报源片不存在"的经典来源。
    """
    p = Path(str(raw or "").strip().strip('"')).expanduser()
    if str(p) and not p.is_absolute():
        p = Path(_deps.PROJECT_ROOT) / p
    return p


def lane_rerun_material(lane, cfg, out_dir):
    """这条任务照原样再跑一遍，材料够不够。返回 (ok, payload, why)。

    why 非空就是 409 那句话：要同时说清**缺什么**和**只能怎么补**，
    只说"不能续跑"等于让人去猜。payload 进 `rerun.json`，事后能答"当时凭什么跑"。

    老任务（P16 之前没有 req 快照）的路径可能只留在盘上：reverse 在 `probe.json.src`、
    cut 在 `plan.json` 的 `src` / `edits_raw`，所以 config 缺时退一层去盘上找。
    """
    lane = str(lane or "")
    cfg = dict(cfg or {})
    if lane not in LANE_RERUN_LANES:
        return False, {}, ("支路「%s」没有续跑口（现有：%s）"
                           % (lane or "未知", "、".join(LANE_RERUN_LANES)))
    out = Path(out_dir) if out_dir is not None else None

    if lane == "codev":
        src = str(cfg.get("codev_edit") or "").strip()
        if not src:
            return False, {}, ("这条任务没留下可重放的剪辑表（config 里没有 codev_edit），"
                               "只能回表单重提一张表")
        return True, {"what": "剪辑表", "from": "config:codev_edit",
                      "bytes": len(src.encode("utf-8"))}, ""

    if lane == "talk":
        txt = ""
        try:
            p = (out / "input.txt") if out is not None else None
            if p is not None and p.is_file():
                txt = p.read_text(encoding="utf-8")
        except Exception:
            txt = ""
        if not txt.strip():
            return False, {}, ("这条任务盘上没有口播稿（input.txt 空或不在），"
                               "只能回表单把稿子重填一次")
        return True, {"what": "口播稿", "from": "input.txt",
                      "bytes": len(txt.encode("utf-8"))}, ""

    if lane == "reverse":
        raw = str(cfg.get("reverse_src") or "").strip()
        if not raw and out is not None:
            try:
                raw = str((_read_json(out / "probe.json", {}) or {}).get("src") or "")
            except Exception:
                raw = ""
        if not raw:
            return False, {}, ("这条任务没记下参考片路径（config 里没有 reverse_src），"
                               "只能回表单重指一次")
        sp = _rerun_src_path(raw)
        if not sp.is_file():
            return False, {}, ("参考片不在了：%s（挪走或删了，就回表单重指一次）"
                               % str(sp)[-120:])
        try:
            _nb = sp.stat().st_size
        except Exception:
            _nb = 0
        return True, {"what": "参考片", "from": "config:reverse_src",
                      "path": str(sp), "bytes": _nb}, ""

    # cut：源片 + 剪辑单两样都得在，缺哪样说哪样（合成一句"材料不全"等于没说）
    raw = str(cfg.get("cut_src") or "").strip()
    edits = str(cfg.get("cut_edits") or "")
    if out is not None and (not raw or not edits.strip()):
        try:
            _plan = _read_json(out / "plan.json", {}) or {}
            if not raw:
                raw = str(_plan.get("src") or "").strip()
            if not edits.strip():
                edits = str(_plan.get("edits_raw") or "")
        except Exception:
            pass
    if not edits.strip():
        return False, {}, ("这条任务的剪辑单是空的（config 里没有 cut_edits），"
                           "只能回表单把单子重填一次")
    if not raw:
        return False, {}, ("这条任务没记下源片路径（config 里没有 cut_src），"
                           "只能回表单重指一次")
    sp = _rerun_src_path(raw)
    if not sp.is_file():
        return False, {}, ("源片不在了：%s（挪走或删了，就回表单重指一次）" % str(sp)[-120:])
    try:
        _nb = sp.stat().st_size
    except Exception:
        _nb = 0
    return True, {"what": "源片 + 剪辑单", "from": "config:cut_src+cut_edits",
                  "path": str(sp), "bytes": _nb}, ""


# ── P135：续跑尝试的回执 ────────────────────────────────────
# 原来只有"起跑成功"会在 rerun.json 里留一条；被 400/409 挡回去的那些尝试
# **一个字都不落盘**。人记得自己点过三次续跑、页面只说"材料不足"、翻目录又什么都没有，
# 于是只能靠回忆——"到底点过没有、报的什么"成了不可查的事。
# 这里给每次尝试都留一条：什么时候、放没放行、为什么、给了什么状态码。
# 环形留 20 条：这是排障账，不是审计账，多了只会把详情页撑长。
RERUN_TRY_KEEP = 20


def rerun_try_log(out_dir, ok, why="", http=0, lane="", jid="", by="", n=None):
    """往产出目录的 `rerun_try.json` 追加一条尝试回执。写不进去不算失败。"""
    if out_dir is None:
        return None
    try:
        p = Path(out_dir) / "rerun_try.json"
        hist = []
        try:
            old = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(old, list):
                hist = old
        except Exception:
            hist = []
        rec = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "ok": bool(ok),
               "http": int(http or 0), "why": str(why or "")[:200],
               "lane": str(lane or ""), "by": str(by or "")[:40]}
        if n is not None:
            rec["n"] = int(n)
        hist.append(rec)
        p.write_text(json.dumps(hist[-max(1, int(RERUN_TRY_KEEP)):],
                                ensure_ascii=False, indent=1), encoding="utf-8")
        return rec
    except Exception:
        return None


def rerun_try_read(out_dir, limit=5):
    """最近几条尝试（新的在后）。没有就返回空列表，不编。"""
    if out_dir is None:
        return []
    try:
        p = Path(out_dir) / "rerun_try.json"
        old = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(old, list):
            return []
        return [r for r in old if isinstance(r, dict)][-max(1, int(limit)):]
    except Exception:
        return []



def rerun_try_group(rows):
    """P136：把一串尝试回执折成"起了几次 / 被挡几次、都为什么"。

    为什么需要折：真机上一条失败任务被点了 6 次，详情里就是 6 行几乎一样的字
    （5 条「已起跑（第 n 次）」+ 1 条「还在跑」）。6 行里只有两条信息，
    其余四行是同一句话的第 n 次复述——列表越点越长，人反而不看了。
    折法：放行的按条数汇总（附最后一次的时刻与第几次），挡下的按原因归类。
    """
    oks, bads = [], []
    for r in (rows or []):
        if not isinstance(r, dict):
            continue
        (oks if r.get("ok") else bads).append(r)
    by_why = {}
    for r in bads:
        # 归类的键取原因开头一段：同一句话里"第 n 次"和"（running）"会变，
        # 按整句归会变成 6 个类，等于没归。
        w = str(r.get("why") or "").strip()
        key = w.split("（")[0].split("，")[0][:24] or ("HTTP %s" % (r.get("http") or "?"))
        cell = by_why.get(key) or {"why": key, "n": 0, "http": int(r.get("http") or 0),
                                   "last": "", "note": w[:120]}
        cell["n"] += 1
        cell["last"] = str(r.get("at") or cell["last"])
        if len(w) > len(cell["note"]):
            cell["note"] = w[:120]
        by_why[key] = cell
    last_ok = oks[-1] if oks else {}
    # P137：「起了几次」与「这次为什么能起」是两件事。原来结论句里塞着
    # 「第 5 次」——那是回执里的序号（同一句话重复写了几遍），不是"第几次尝试"
    # 的有效信息，混在结论里只会让人以为续跑被限了次数。这里把它剥出来单独给。
    def _why_ok(r):
        w = str((r or {}).get("why") or "").strip()
        cut = w.split("（")[0].split("，")[0][:24]
        return cut or ("HTTP %s" % ((r or {}).get("http") or "?"))
    return {
        "n": len(oks) + len(bads),
        "ok_n": len(oks),
        "bad_n": len(bads),
        "ok_last": {"at": str(last_ok.get("at") or ""),
                    "n": last_ok.get("n")},
        "ok_first_at": str((oks[0] or {}).get("at") or "") if oks else "",
        "ok_why": _why_ok(last_ok) if oks else "",
        "bad": sorted(by_why.values(), key=lambda c: -c["n"]),
    }


# ── P126：列表摘要的并行与短缓存 ────────────────────────────
# 症状：切到口播支路要等 1.4 秒（226 条），拆片 0.43 秒，而切片/剧情只有 30 毫秒。
# 差异全落在"每条任务都要读几个小 JSON"上——单条口播摘要实测 15.6ms，乘 226 条就是
# 三秒半；再叠上页面同时在拉两百多张缩略图（ThreadingHTTPServer 每请求一线程，
# GIL 互相抢），浏览器里实测涨到 2.2 秒。
# 两条都不改语义：摘要内容一个字段都不动，只是"别一条一条排队读、也别同一条连读两遍"。
