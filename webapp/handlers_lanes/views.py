"""handlers_lanes/views.py — 目录索引 / 反推视图 / 复跑预测（P191 从 handlers_lanes.py 拆出）。

来源：webapp/handlers_lanes.py 原 L3842–L4609，逐字搬运。唯一改动是把 server 侧的裸名
（jobs / jobs_lock / PROJECT_ROOT / load_config / _json_safe / publish / _jr / _detaicache）
写成 `_deps.xxx`——测试打桩只有 deps 一处落点，拆包不会出现「各持一份副本」。
`tests/_src.py` 的 src_norm() 会把 `_deps.` 前缀剥掉再比，所以按原字面写的静态断言照旧成立。

⚠ 禁止重跑 .tmp/p191_split3.py：一次性迁移脚本，读切前快照；重跑会覆盖此后新增的业务。
"""

from pathlib import Path
import fnmatch
import json
import os
import threading
import time


def _fs_stat(p):
    """一个文件在盘上的样子（不存在也要返回一行，前端才能显示"缺"而不是空白）。"""
    try:
        st = Path(p).stat()
        return {"name": Path(p).name, "bytes": int(st.st_size),
                "at": time.strftime("%m-%d %H:%M", time.localtime(st.st_mtime)), "ok": True}
    except Exception:
        return {"name": Path(p).name, "bytes": 0, "at": "", "ok": False}


def _count_in(d, pat):
    try:
        return sum(1 for _ in Path(d).glob(pat))
    except Exception:
        return 0


# ── P168：一次 scandir 顶掉一串 stat ─────────────────────────────────────
# `_talk_disk` 原来对 8 个文件各调一次 Path.stat()、再对 4 个目录各 glob 一遍。
# 光 frames 下 60 张 s*.png 就是 60 次独立系统调用；机械盘上一次约 1ms，
# 这块 320–360ms 里大半是它（P166 量过）。scandir 是"枚举目录"那一趟，
# 条目自带名字与属性（Windows 上就是 FindFirstFile 返回的那份数据），一次拿全。
def _dir_index(d):
    """目录快照：{文件名: (bytes, mtime, 是不是文件)}。目录不存在就给空表，不抛。"""
    out = {}
    try:
        with os.scandir(str(d)) as it:
            for e in it:
                try:
                    st = e.stat()
                    out[e.name] = (int(st.st_size), float(st.st_mtime), bool(e.is_file()))
                except OSError:
                    out[e.name] = (0, 0.0, False)
    except OSError:
        return out
    return out


def _stat_in(idx, name):
    """从 `_dir_index` 的快照里读一行，形状与 `_fs_stat` 一致（不存在也要有一行）。"""
    v = idx.get(name)
    if not v:
        return {"name": name, "bytes": 0, "at": "", "ok": False}
    return {"name": name, "bytes": int(v[0]),
            "at": time.strftime("%m-%d %H:%M", time.localtime(v[1])),
            "ok": bool(v[2])}


def _count_idx(idx, pat):
    """从快照里按通配数个数（只数普通文件，目录不算）。"""
    return sum(1 for k, v in idx.items() if v[2] and fnmatch.fnmatch(k, pat))


# ── P169：大目录的快照留一小会儿 ──────────────────────────────────────────
# 一条口播的 frames/html 有 13501 个 jpg，`os.scandir` 走一趟 230ms（机械盘）。
# 而 "点开明细 → 点预测 → 再点回明细" 是连着发生的，中间目录根本没有变化。
#
# 缓存只管**计数**这一件事，不管单个文件。原因：目录 mtime 只在"增删条目"时变，
# 改文件内容不变 —— 拿快照里的 st_size 去报"成片 61.0MB"就有可能报旧值。
# 所以 `_talk_disk` 里那 8 个关键文件仍旧逐个真 stat（8 次 5ms，可接受），
# 只有"这个目录里有几个 mp3 / 几张图"这种只看集合的计数走快照。
_DIR_IX_CACHE: dict = {}
_DIR_IX_LOCK = threading.Lock()
_DIR_IX_TTL = 20.0


def _dir_index_cached(d):
    """`_dir_index` 的短缓存版：目录 mtime 没变、且 20 秒内问过，就直接用那份。"""
    p = str(d)
    try:
        dmt = float(os.stat(p).st_mtime)
    except OSError:
        dmt = None
    now = time.time()
    if dmt is not None:
        with _DIR_IX_LOCK:
            hit = _DIR_IX_CACHE.get(p)
        if hit and hit[0] == dmt and (now - hit[1]) < _DIR_IX_TTL:
            return dict(hit[2])
    idx = _dir_index(p)
    if dmt is not None:
        with _DIR_IX_LOCK:
            if len(_DIR_IX_CACHE) > 64:
                _DIR_IX_CACHE.clear()
            _DIR_IX_CACHE[p] = (dmt, now, idx)
    return dict(idx)


def clear_dir_index_cache():
    """给单测用：清空目录快照缓存。"""
    with _DIR_IX_LOCK:
        _DIR_IX_CACHE.clear()


def _bytes_text(n):
    n = float(n or 0)
    if n >= 1024 * 1024:
        return "%.1fMB" % (n / 1048576.0)
    if n >= 1024:
        return "%.0fKB" % (n / 1024.0)
    return "%dB" % int(n)


def _state_of(marks, key, exists):
    """这一行该显示什么（P21 定口径，P22 抽出来给两个支路共用）。

    「缺」优先于「沿用」：快照说沿用了、盘上文件却没了，那是记录与事实不一致，
    不能因为记录写着 skip 就把这一行说成"还好"。这种情况另行告警。
    """
    if not exists:
        return "缺"
    m = str((marks or {}).get(key) or "").strip().lower()
    if m == "skip":
        return "沿用"
    if m in ("ok", "warn"):
        return "重算"
    # P28：全静音那次 T2 是 fail，第一版这行渲染成「—」——产物在、步骤却失败了，
    # 一个破折号读起来像"没记"，把"这一步没做成"吞掉了。
    if m in ("fail", "failed", "error"):
        return "失败"
    return "—"


def _rev_marks(marks):
    """P25 把接触表拆成 r2 之后，老快照里的 r2 是「节奏画像」。

    不搬家的话，打开一条 P24 之前的拆片任务，页面会把「画像沿用」写成「接触表沿用」——
    记录没错，是标签错位。判据：有 r3 就是新口径，没有就是老口径。
    """
    m = dict(marks or {})
    if m and "r3" not in m and "r2" in m:
        m["r3"] = m.pop("r2")
    return m


def _reverse_disk(out_dir, view, marks):
    """拆片侧「目录里有什么 · 这次用了什么」（P22）。

    拆片只有两个产物，但接触表不在 R1/R2 判据里：删掉它自检只报 △、详情照样
    说"可用"。这一块把"文件在不在、两份数是不是同一条片"摆到明面上。
    """
    out = Path(out_dir)
    marks = _rev_marks(marks)
    probe = view.get("probe") or {}
    base = view.get("pace") or {}
    media = probe.get("media") or {}
    stats = probe.get("shot_stats") or {}
    adv = base.get("advice") or {}
    f_probe = _fs_stat(out / "probe.json")
    f_sheet = _fs_stat(out / "probe" / "contact_sheet.jpg")
    f_pace = _fs_stat(out / "pace_baseline.json")

    items = []
    if f_probe["ok"]:
        brief1 = "probe.json · %d 镜 / %.2fs" % (int(stats.get("count") or 0),
                                                float(media.get("total_sec") or 0))
    else:
        brief1 = "缺 probe.json（R1 没落下产物）"
    items.append({"key": "r1", "label": "探测切片", "brief": brief1,
                  "state": _state_of(marks, "r1", f_probe["ok"])})

    if f_sheet["ok"]:
        brief_s = "probe/contact_sheet.jpg · %d 镜总览 / %s" % (
            int(stats.get("count") or 0), _bytes_text(f_sheet["bytes"]))
    else:
        brief_s = "缺 probe/contact_sheet.jpg（R2 没画；点「↻ 重算这一步」只补这一张）"
    items.append({"key": "r2", "label": "接触表", "brief": brief_s,
                  "state": _state_of(marks, "r2", f_sheet["ok"])})

    if f_pace["ok"]:
        brief2 = "pace_baseline.json · %d 镜" % int(base.get("shots") or 0)
        if adv.get("min_shot") is not None or adv.get("max_shot") is not None:
            brief2 += " min %.2fs / max %.2fs" % (float(adv.get("min_shot") or 0),
                                                 float(adv.get("max_shot") or 0))
        if adv.get("rate_pct") not in (None, ""):
            brief2 += " / %+.0f%%" % float(adv.get("rate_pct"))
    else:
        brief2 = "缺 pace_baseline.json（R3 没落下产物）"
    items.append({"key": "r3", "label": "节奏画像", "brief": brief2,
                  "state": _state_of(marks, "r3", f_pace["ok"])})

    alerts = []
    if f_probe["ok"] and not f_sheet["ok"]:
        alerts.append({"level": "warn",
                       "text": "接触表不见了：probe/contact_sheet.jpg —— P25 起它自己就是一步，"
                               "点「↻ 重算这一步 · 接触表」只补这一张，不用重探参考片"})
    if f_pace["ok"] and not f_probe["ok"]:
        alerts.append({"level": "bad",
                       "text": "有节奏画像却没有 probe.json —— 镜数/切点无从复核，这份画像是孤证"})
    if f_probe["ok"] and not f_pace["ok"]:
        alerts.append({"level": "warn",
                       "text": "有抽样分析却没有 pace_baseline.json —— 口播侧取不到这份基线"})
    n_probe = int(stats.get("count") or 0)
    n_pace = int(base.get("shots") or 0)
    if n_probe and n_pace and n_probe != n_pace:
        alerts.append({"level": "bad",
                       "text": "节奏画像 %d 镜 ≠ 抽样分析 %d 镜 —— 两份不是同一条片算出来的" % (n_pace, n_probe)})
    src_p = str(probe.get("src") or "")
    src_b = str(base.get("src") or "")
    if src_p and src_b and Path(src_p).name != Path(src_b).name:
        alerts.append({"level": "bad",
                       "text": "节奏画像的参考片 ≠ 抽样分析的参考片（%s / %s）"
                               % (Path(src_b).name, Path(src_p).name)})
    if src_p and not Path(src_p).is_file():
        alerts.append({"level": "warn",
                       "text": "参考片已不在原处：%s —— 不强制的话会沿用旧画像，再跑会直接失败" % src_p})

    return {"items": items, "alerts": alerts,
            "counts": {"shots": n_probe, "pace_shots": n_pace,
                       "sheet": bool(f_sheet["ok"])}}


# ── 「再跑一次会怎样」预测（P23）────────────────────────────────────────
# 目录并排只回答"盘上有什么"，可用户真正要判断的是"我改了这个再交一次，哪几步会重算"。
# 预测必须用**跑的时候那套判据本身**（lanes.talk._fresh / lanes.reverse.probe_ok …），
# 不能另写一份近似逻辑：两份逻辑一旦分叉，预测就会开始撒谎，比不预测更糟。
def _truthy(v):
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "on")


# 参数变了、判据却不看参数 —— 这是 P19「2 秒跑完、数一个没变」的根因。
# 预测里必须点名，否则用户改了参数还以为这次会按新参数重跑。
_PRED_LABELS = {
    "talk_voice": "音色", "talk_rate": "语速", "talk_style": "美术风格",
    "talk_motion": "镜头动效", "talk_render": "渲染通道", "talk_engine": "语音引擎",
    "talk_baseline": "参考基线",
    "talk_recipe": "镜头配方", "talk_zoom": "动效幅度", "talk_dir": "推拉方向",
    "reverse_scene": "切镜灵敏度", "reverse_sheet": "接触表镜数",
    "reverse_sheet_on": "接触表开关", "reverse_compare": "闭环比对",
}


# 这些值是"没指定/交给机器定"，不是用户改了参数，别在变更里点名
_AUTO_VALS = {"": True, "auto": True, "默认": True}


def _param_changes(prev_req, params, keys):
    """这次要用的参数 vs 上次跑记下的参数：只报**变了**的那几个（含旧→新）。"""
    prev_req = prev_req or {}
    params = params or {}
    out = []
    for k in keys:
        if k not in params:
            continue
        if str(params.get(k) or "").strip().lower() in _AUTO_VALS:
            continue
        if str(prev_req.get(k) or "").strip().lower() in _AUTO_VALS:
            # auto 是"没指定"，auto→html 不等于"改了通道"：判据本来就按实际 mode 比
            continue
        a = prev_req.get(k)
        b = params.get(k)
        if a is None and b in (None, ""):
            continue
        if str(a if a is not None else "").strip() == str(b if b is not None else "").strip():
            continue
        out.append({"key": k, "label": _PRED_LABELS.get(k, k),
                    "from": "" if a is None else str(a), "to": "" if b is None else str(b)})
    return out


def _pred_row(key, label, action, note):
    return {"key": key, "label": label, "action": action, "note": note}


def _cascade(rows, lane):
    """上游一步要重算/缺，下游就不可能沿用。

    真跑起来上游会覆写产物、mtime 变新，下游的"比上游新"判据必然失效。
    预测如果只按当前盘面各自算一遍，就会给出"R1 重算、R2 沿用"这种不存在的组合。

    但"下游"必须按判据的真实依赖算（_PRED_EDGES），不能按步骤顺序一把推下去：
    拆片的 R2 只写接触表、不碰 probe.json，它重画不会让 R3 的
    "pace 比 probe 新"失效。按顺序推会凭空说出一个不会发生的重算。
    """
    edges = _PRED_EDGES.get(str(lane or ""), {})
    dirty = [r["key"] for r in rows if r["action"] in ("重算", "缺")]
    changed = True
    while changed:
        changed = False
        for r in rows:
            if r["key"] in dirty:
                continue
            if any(r["key"] in edges.get(k, ()) for k in dirty):
                r["action"] = "重算"
                r["note"] = "上游有步骤要重算，产物会变新 —— 这一步跟着重做"
                dirty.append(r["key"])
                changed = True
    return rows


# 谁坏了谁会跟着坏：这张表必须和真跑时的判据一致，不能按"步骤顺序"想当然。
# 拆片侧的 r2（接触表）写完不碰 probe.json，所以它重画不会把 r3（画像）拖下来；
# 反过来 r1 重探会同时把 r2 和 r3 打翻（两张判据都拿 probe.json 的 mtime 比）。
_PRED_EDGES = {
    "talk": {"t1": ("t2", "t3", "t4", "t5"), "t2": ("t3", "t4", "t5"),
             "t3": ("t4", "t5"), "t4": ("t5",)},
    "reverse": {"r1": ("r2", "r3")},
}


def _down_map(rows, lane):
    """点「↻ 重算这一步」会把谁一起拖下来（P25）。

    只列"现在会沿用、点了就会重算"的那些下游：已经要重算的不必再提，
    质检（t6）每次都跑也不必提。前端拿它在按钮旁边直接写「连带 成片」，
    省掉"点完才发现还顺带重烧了成片"的意外。
    """
    edges = _PRED_EDGES.get(str(lane or ""), {})
    out = {}
    for r in rows:
        tails = edges.get(r["key"], ())
        out[r["key"]] = [x["label"] for x in rows
                         if x["key"] in tails and x["action"] == "沿用"]
    return out


def _pred_summary(rows, durs=None):
    reuse = [r for r in rows if r["action"] == "沿用"]
    redo = [r for r in rows if r["action"] == "重算"]
    miss = [r for r in rows if r["action"] == "缺"]
    if not rows:
        text = ""
    elif len(reuse) == len(rows):
        text = "预计 %d 步全部沿用（几秒就能跑完，数都是上次的）" % len(rows)
    elif not reuse:
        text = "预计 %d 步全部重算" % len(rows)
    else:
        text = "预计沿用 %d 步（%s），重算 %d 步（%s）" % (
            len(reuse), "、".join(r["label"] for r in reuse),
            len(redo), "、".join(r["label"] for r in redo) or "—")
    est_text = _est_text(rows, durs)
    return {"reuse": len(reuse), "redo": len(redo), "miss": len(miss), "text": text,
            "est_text": est_text,
            "est_sec": round(sum(float(r.get("est") or 0) for r in rows), 1)}


def _predict_talk(out_dir, params):
    """口播：照 T1..T6 各自的 skip 判据算一遍，什么都不写盘。"""
    from lanes.talk import _fresh, _final_ok
    out = Path(out_dir)
    params = params or {}
    force = _truthy(params.get("talk_force") or params.get("force"))
    fstep = str(params.get("talk_force_step") or "").strip().lower()
    rows = []

    def step(key, label, target, deps, reuse_why, miss_why):
        t = out / target
        if not t.is_file() or t.stat().st_size <= 0:
            rows.append(_pred_row(key, label, "缺", miss_why))
            return
        if force:
            rows.append(_pred_row(key, label, "重算", "勾了「忽略已有产物（强制重算）」"))
            return
        if fstep == key:
            # P24：人明确点了「重算这一步」，判据不再省它
            rows.append(_pred_row(key, label, "重算", "你点了「重算这一步」（只这一步失效，下游跟着重做）"))
            return
        d = [out / x for x in deps]
        if _fresh(t, d):
            rows.append(_pred_row(key, label, "沿用", reuse_why))
        else:
            rows.append(_pred_row(key, label, "重算", "上游 %s 比它新（或上游缺），判据要求重做"
                                  % "、".join(deps)))

    step("t1", "口播稿", "narration.json", ["input.txt"],
         "narration.json 比 input.txt 新", "没有 narration.json（T1 没跑）")
    step("t2", "语音轨", "voice.json", ["narration.json"],
         "voice.json 比 narration.json 新", "没有 voice.json（T2 没合成）")
    step("t3", "图形编排", "shot_plan.json", ["voice.json"],
         "shot_plan.json 比 voice.json 新", "没有 shot_plan.json（T3 没排）")
    step("t4", "图板", "frames/frames.json", ["shot_plan.json"],
         "frames.json 比 shot_plan.json 新", "没有 frames/frames.json（T4 没渲）")
    step("t5", "成片", "final/E01.mp4", ["frames/frames.json", "voice.json"],
         "final/E01.mp4 比 frames/voice 新", "没有 final/E01.mp4（T5 没合成）")

    # T4 还有一条：渲染通道和上次不一样就必须重渲（P6 的通道切换）
    want = str(params.get("talk_render") or "").strip().lower()
    r4 = next((r for r in rows if r["key"] == "t4"), None)
    try:
        prev_mode = str((json.loads((out / "frames" / "frames.json").read_text(encoding="utf-8"))
                         or {}).get("mode") or "pil").lower()
    except Exception:
        prev_mode = ""
    if r4 and want in ("pil", "html") and r4["action"] == "沿用" and prev_mode and prev_mode != want:
        r4["action"] = "重算"
        r4["note"] = "上次是 %s 通道，这次要 %s —— 通道变了必须重渲" % (prev_mode, want)
    elif r4 and want == "auto" and prev_mode:
        # auto 由本机能力决定（有 Chrome 走 html）。预测只能说到这儿，别把"会沿用"说死
        r4["note"] += "；通道 auto 到跑的时候才解析（上次是 %s，若解析成 html 会重渲）" % prev_mode

    # T5 还有一条：成片得真的能读、时长对得上（半截 mp4 会被判成"能用"的老坑）
    r5 = next((r for r in rows if r["key"] == "t5"), None)
    if r5 and r5["action"] == "沿用":
        try:
            tot = float((json.loads((out / "voice.json").read_text(encoding="utf-8")) or {})
                        .get("total_sec") or 0)
        except Exception:
            tot = 0.0
        ok, note = _final_ok(out / "final" / "E01.mp4", tot)
        if ok is False:
            r5["action"] = "重算"
            r5["note"] = "已有成片不完整（%s），会按半成品重烧" % note

    _cascade(rows, "talk")
    rows.append(_pred_row("t6", "质检", "重算", "质检每次都重跑，不复用上次的结论"))

    changes = _param_changes(params.get("_prev_req"), params,
                             ["talk_voice", "talk_rate", "talk_style", "talk_motion",
                              "talk_render", "talk_engine", "talk_baseline",
                              "talk_recipe", "talk_zoom", "talk_dir"])
    # 配方/幅度/方向变了 → 动效片段与成片都得重编（P32）。不能只看"键变了没"：
    # 上次没记配方时等价于默认 3%/semantic，得比展开后的实际值，否则预检说
    # "参数没变"、T5 却整段重编——预测和事实对不上，页面就在撒谎。
    _pr = params.get("_prev_req") or {}
    try:
        _now = {"motion": str(params.get("talk_motion") or "kenburns").lower(),
                "zoom": round(float(params.get("talk_zoom") or 1.03), 4),
                "dir": str(params.get("talk_dir") or "semantic")}
        _then = {"motion": str(_pr.get("talk_motion") or "kenburns").lower(),
                 "zoom": round(float(_pr.get("talk_zoom") or 1.03), 4),
                 "dir": str(_pr.get("talk_dir") or "semantic")}
    except (TypeError, ValueError):
        _now, _then = {}, {}
    if _now and _now != _then and r5 is not None:
        if r5["action"] == "沿用":
            r5["action"] = "重算"
        r5["note"] = ("镜头动效 %.0f%%/%s → %.0f%%/%s：动效片段与成片都要重编"
                      % ((_then["zoom"] - 1) * 100, _then["dir"],
                         (_now["zoom"] - 1) * 100, _now["dir"]))
        r4n = next((r for r in rows if r["key"] == "t4"), None)
        if r4n is not None and r4n["action"] == "沿用":
            r4n["note"] += "；图板本身不受配方影响"
        if params.get("talk_recipe") and not any(c.get("key") == "talk_recipe" for c in changes):
            changes.insert(0, {"key": "talk_recipe", "label": "镜头配方",
                               "from": str(_pr.get("talk_recipe") or ""),
                               "to": str(params.get("talk_recipe") or "")})

    pred = _pred_summary(rows, (params or {}).get("_durs"))
    pred.update({"rows": rows, "changes": changes, "down": _down_map(rows, "talk"),
                 "force": force, "force_key": "talk_force",
                 "force_step": fstep, "step_key": "talk_force_step"})
    return pred


def _predict_reverse(out_dir, params):
    """拆片：R1/R2 两条判据原样复用；外加"参数变了但判据不看参数"的点名。"""
    from lanes.reverse import probe_ok, pace_ok, sheet_ok, _json_doc, SCRIPTS_DIR
    out = Path(out_dir)
    params = params or {}
    force = _truthy(params.get("reverse_force") or params.get("force"))
    fstep = str(params.get("reverse_force_step") or "").strip().lower()
    rows = []

    pf, pacef = out / "probe.json", out / "pace_baseline.json"
    src = str(params.get("reverse_src") or "").strip()
    gone = ""
    if src:
        # 和真正跑的时候同一个解析口径（反向 resolve_src）：相对路径按项目根解析
        sp = Path(src).expanduser()
        if not sp.is_absolute():
            sp = SCRIPTS_DIR.parent / sp
        if not sp.is_file():
            gone = str(sp)
        else:
            src = str(sp.resolve())
    else:
        try:
            src = str((json.loads(pf.read_text(encoding="utf-8")) or {}).get("src") or "")
        except Exception:
            src = ""

    if gone:
        rows.append(_pred_row("r1", "探测切片", "重算",
                              "参考片不存在：%s —— 提交上去 R1 会直接失败" % gone))
    elif not pf.is_file():
        rows.append(_pred_row("r1", "探测切片", "缺", "没有 probe.json（R1 没跑）"))
    elif force:
        rows.append(_pred_row("r1", "探测切片", "重算", "勾了「忽略已有产物（强制重算）」"))
    elif fstep == "r1":
        rows.append(_pred_row("r1", "探测切片", "重算",
                              "你点了「重算这一步」（重探参考片，接触表与画像跟着重做）"))
    else:
        try:
            want_scene = float(params.get("reverse_scene") or 0.30)
        except Exception:
            want_scene = 0.30
        ok, info = probe_ok(pf, src if src else None, want_scene=want_scene)
        rows.append(_pred_row("r1", "探测切片", "沿用" if ok else "重算",
                              ("probe.json 可用（%s）" % info) if ok
                              else "probe.json 不能沿用：%s" % info))

    pd, _pwhy = _json_doc(pf)      # 接触表与画像都拿它复核，先读一次
    # R2 接触表（P25 从 R1 里拆出来）：只认这张图本身
    sf = out / "probe" / "contact_sheet.jpg"
    sheet_on = params.get("reverse_sheet_on")
    if sheet_on is not None and not _truthy(sheet_on):
        rows.append(_pred_row("r2", "接触表", "缺",
                              "接触表开关关着，这次不画（详情那栏会空着）"))
    elif force:
        rows.append(_pred_row("r2", "接触表", "重算", "勾了「忽略已有产物（强制重算）」"))
    elif fstep == "r2":
        rows.append(_pred_row("r2", "接触表", "重算",
                              "你点了「重算这一步」（只补这一张图，probe 与画像不动）"))
    elif not sf.is_file():
        rows.append(_pred_row("r2", "接触表", "缺", "没有 probe/contact_sheet.jpg（R2 没画）"))
    else:
        sok, sinfo = sheet_ok(out, pd)
        try:
            newer = sf.stat().st_mtime >= pf.stat().st_mtime
        except OSError:
            newer = False
        if sok and newer:
            rows.append(_pred_row("r2", "接触表", "沿用",
                                  "接触表可用（%s）且比 probe.json 新" % sinfo))
        else:
            rows.append(_pred_row("r2", "接触表", "重算",
                                  "接触表不能沿用：%s" % (sinfo if not sok else "比 probe.json 旧")))

    if not pacef.is_file():
        rows.append(_pred_row("r3", "节奏画像", "缺", "没有 pace_baseline.json（R3 没跑）"))
    elif force:
        rows.append(_pred_row("r3", "节奏画像", "重算", "勾了「忽略已有产物（强制重算）」"))
    elif fstep == "r3":
        rows.append(_pred_row("r3", "节奏画像", "重算",
                              "你点了「重算这一步」（只重算画像；probe 与接触表不动）"))
    elif pd is None:
        rows.append(_pred_row("r3", "节奏画像", "重算", "缺可用的 probe.json，画像没法判"))
    else:
        ok, info = pace_ok(pacef, pd)
        try:
            newer = pacef.stat().st_mtime >= pf.stat().st_mtime
        except OSError:
            newer = False
        if ok and newer:
            rows.append(_pred_row("r3", "节奏画像", "沿用",
                                  "pace_baseline.json 可用（%s）且比 probe.json 新" % info))
        else:
            rows.append(_pred_row("r3", "节奏画像", "重算",
                                  "画像不能沿用：%s" % (info if not ok else "比 probe.json 旧")))

    _cascade(rows, "reverse")

    # 接触表镜数/开关/闭环仍不在判据里：改了照样沿用，必须明说。
    # 切镜灵敏度 P26 起已进判据（probe_ok 比 params.scene_tau），不再列在这里——
    # 否则上面那行会写"判据不看参数、仍会沿用"，与下面 R1 判成重算自相矛盾。
    changes = _param_changes(params.get("_prev_req"), params,
                             ["reverse_sheet", "reverse_sheet_on", "reverse_compare"])
    pred = _pred_summary(rows, (params or {}).get("_durs"))
    pred.update({"rows": rows, "changes": changes, "down": _down_map(rows, "reverse"),
                 "force": force, "force_key": "reverse_force",
                 "force_step": fstep, "step_key": "reverse_force_step"})
    return pred


def _last_req(out_dir):
    """这个目录最近一次跑记下的参数（拿去和"这次填的表"对照，才说得清哪几个参数变了）。"""
    d = Path(out_dir) / ".snapshots"
    try:
        files = sorted(d.glob("*.json"), key=lambda x: x.stat().st_mtime)
    except Exception:
        return {}, ""
    for f in reversed(files):
        try:
            doc = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        req = doc.get("req") or {}
        if isinstance(req, dict) and req:
            return req, str(doc.get("jid") or f.stem)
    return {}, ""


def _last_durs(out_dir):
    """这个目录最近一次跑，每步各花了多少秒（P26）。

    来源只能是快照里的 durs（P26 起写）——盘上的 mtimes 只能看出先后，
    看不出"这一步本身跑了多久"。没有就返回 {}，预测照旧不标耗时。
    """
    d = Path(out_dir) / ".snapshots"
    try:
        files = sorted(d.glob("*.json"), key=lambda x: x.stat().st_mtime)
    except Exception:
        return {}
    for f in reversed(files):
        try:
            doc = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        durs = doc.get("durs")
        if isinstance(durs, dict) and durs:
            return {str(k): float(v) for k, v in durs.items()
                    if isinstance(v, (int, float)) and v >= 0}
    return {}


def _est_text(rows, durs):
    """按上次每步耗时，估算"这次要重算的那几步"一共大概几秒。

    只用有记录的步骤：第一次跑（没有快照）就老实说"没底"，不编数字。
    """
    durs = durs or {}
    parts, total, unknown = [], 0.0, 0
    for r in rows:
        if r.get("action") == "沿用":
            continue
        sec = durs.get(str(r.get("key") or ""))
        r["est"] = round(float(sec), 1) if sec is not None else None
        if sec is None:
            unknown += 1
            continue
        total += float(sec)
        parts.append("%s ~%ds" % (r.get("label") or r.get("key"), max(1, round(float(sec)))))
    if not parts:
        return ""
    head = "预计耗时约 %ds（%s）" % (max(1, round(total)), "、".join(parts))
    if unknown:
        head += "；另有 %d 步没跑过，计不进" % unknown
    return head


def _with_predict(disk, lane, out_dir, req):
    """目录块 + 「再按上次这套参数跑一次会怎样」（详情页用：参数来自这条任务的 req）。"""
    try:
        if isinstance(req, dict) and req:
            req = dict(req)
            req["_prev_req"] = req
        disk["predict"] = _predict(lane, out_dir, req or {})
    except Exception as e:
        disk["predict"] = {"rows": [], "changes": [], "text": "预测失败：%s" % e}
    return disk


def _predict(lane, out_dir, params=None):
    """给体检/详情用：这个目录 + 这套参数，现在再交一次会怎么跑。"""
    out = Path(out_dir)
    if not out.is_dir():
        return {"rows": [], "changes": [], "reuse": 0, "redo": 0, "miss": 0,
                "text": "目录还不存在，这次会从零跑一遍", "force": False, "force_key": ""}
    if isinstance(params, dict) and "_durs" not in params:
        params = dict(params)
        params["_durs"] = _last_durs(out)
    _lane = str(lane or "talk").strip()
    if _lane == "reverse":
        return _predict_reverse(out, params)
    if _lane == "cut":
        return _predict_cut(out, params)
    return _predict_talk(out, params)


def _predict_cut(out_dir, params):
    """轻剪辑：如实说"没有沿用"，别拿"会沿用几步"骗人。

    C1–C4 里 C2 每次都先 `parts/*.mp4` 全删再重切（P34 的实现），
    C1 每次重写 plan.json——这条支路压根没有 skip 判据。
    所以这里的预测只有一句：**提交就从头切一遍**，代价写在 est_text 里。
    """
    out = Path(out_dir)
    params = params or {}
    rows = [
        _pred_row("c1", "校验剪辑单", "重算", "C1 每次都重写 plan.json（会把上次那张单覆盖掉）"),
        _pred_row("c2", "切段", "重算", "C2 每次先删空 parts/ 再逐段重切"),
        _pred_row("c3", "拼成片", "重算", "C3 依赖 C2 的片段，必然重做"),
        _pred_row("c4", "素材包", "重算", "C4 逐段算 sha256，必然重做"),
    ]
    has_final = (out / "final" / "E01.mp4").is_file()
    secs = 0.0
    try:
        pj = json.loads((out / "plan.json").read_text(encoding="utf-8")) or {}
        secs = float(sum(float(r.get("dur") or 0) for r in (pj.get("ranges") or [])) or 0)
    except Exception:
        secs = 0.0
    est_sec = max(6, int(secs * 0.45 + 4)) if secs else 0
    est = ("这条片子约 %.1fs，实测逐段重编码 + 拼接约 %ds（1080×1920，i7-8750H）"
           % (secs, est_sec)) if secs else ""
    text = "剪这一支路没有沿用判据：提交就从校验重跑到素材包"
    if has_final:
        text += "；这个目录里已有的成片与片段会被覆盖"
    return {"rows": rows, "changes": [], "reuse": 0, "redo": len(rows), "miss": 0,
            "text": text, "est_text": est, "est_sec": est_sec,
            "force": False, "force_key": "",
            "caution": ""}


def _cut_disk(out_dir):
    """「目录里有什么」：剪辑单 / 片段 / 成片 / 素材包 四行，外加两条真告警。

    只读盘。告警只写"能判死"的：段数和 parts 数对不上、有成片没剪辑单这种。
    """
    out = Path(out_dir)
    pj = None
    try:
        pj = json.loads((out / "plan.json").read_text(encoding="utf-8")) or {}
    except Exception:
        pj = None
    parts = sorted((out / "parts").glob("*.mp4")) if (out / "parts").is_dir() else []
    final = out / "final" / "E01.mp4"
    bundle = out / "bundle" / "edit.json"
    ranges = (pj or {}).get("ranges") or []
    items, alerts = [], []

    def fs(p):
        try:
            return p.stat().st_size if p.is_file() else 0
        except OSError:
            return 0

    items.append({"key": "c1", "label": "剪辑单",
                  "brief": ("%d 段 · 共 %.2fs" % (len(ranges),
                                                  sum(float(r.get("dur") or 0) for r in ranges)))
                  if ranges else ("plan.json 在（内容读不出）" if (out / "plan.json").is_file() else "—"),
                  "state": "重算" if ranges else "缺"})
    items.append({"key": "c2", "label": "切段",
                  "brief": ("%d 段片段 · %.1f MB" % (len(parts),
                                                     sum(fs(p) for p in parts) / 1048576.0))
                  if parts else "—",
                  "state": "重算" if parts else "缺"})
    items.append({"key": "c3", "label": "成片",
                  "brief": ("final/E01.mp4 · %.2f MB" % (fs(final) / 1048576.0)) if fs(final) else "—",
                  "state": "重算" if fs(final) else "缺"})
    items.append({"key": "c4", "label": "素材包",
                  "brief": "bundle/edit.json 在" if fs(bundle) else "—",
                  "state": "重算" if fs(bundle) else "缺"})

    if ranges and len(parts) and len(parts) != len(ranges):
        alerts.append({"level": "bad",
                       "text": "剪辑单写着 %d 段，parts/ 里只有 %d 个片段 —— 上次切到一半断了"
                               % (len(ranges), len(parts))})
    if not ranges and (parts or fs(final)):
        alerts.append({"level": "bad",
                       "text": "有片段/成片但没有 plan.json —— 这目录不是这条支路剪的，或者被删过"})
    if ranges and fs(final):
        # 单子对不上时最有用的信息：这次提交会把上次的成片覆盖掉
        alerts.append({"level": "warn",
                       "text": "这个目录已经有成片（final/E01.mp4）；提交会覆盖它和 parts/"})
    return {"items": items, "alerts": alerts}


# ── 音色表（P28）──────────────────────────────────────────────────────
# 以前 UI 只有 4 个硬编码音色（云希/云健/晓晓/晓伊），而 edge-tts 实际有几十个
# 中文音色。这里向 edge-tts 要一份真的，缓存 7 天；拉不到就退回内置 4 个并说明原因
# —— 宁可说"只有兜底 4 个"，也不假装列表是完整的。
_VOICE_TTL = 7 * 86400
_VOICE_CN = {
    "zh-CN-YunxiNeural": "云希", "zh-CN-YunjianNeural": "云健",
    "zh-CN-XiaoxiaoNeural": "晓晓", "zh-CN-XiaoyiNeural": "晓伊",
    "zh-CN-YunyangNeural": "云扬", "zh-CN-YunfengNeural": "云枫",
    "zh-CN-YunhaoNeural": "云皓", "zh-CN-YunjieNeural": "云杰",
    "zh-CN-YunxiaNeural": "云夏", "zh-CN-YunyeNeural": "云野",
    "zh-CN-XiaochenNeural": "晓辰", "zh-CN-XiaohanNeural": "晓涵",
    "zh-CN-XiaomengNeural": "晓梦", "zh-CN-XiaomoNeural": "晓墨",
    "zh-CN-XiaoqiuNeural": "晓秋", "zh-CN-XiaoruiNeural": "晓睿",
    "zh-CN-XiaoshuangNeural": "晓双", "zh-CN-XiaoyanNeural": "晓颜",
    "zh-CN-XiaoyouNeural": "晓悠", "zh-CN-XiaozhenNeural": "晓甄",
}
_VOICE_FALLBACK = [
    {"id": "zh-CN-YunxiNeural", "label": "云希 · 男声（沉稳叙述）", "gender": "Male",
     "locale": "zh-CN", "recommended": True},
    {"id": "zh-CN-YunjianNeural", "label": "云健 · 男声（低哑悬疑）", "gender": "Male",
     "locale": "zh-CN", "recommended": True},
    {"id": "zh-CN-XiaoxiaoNeural", "label": "晓晓 · 女声（清亮）", "gender": "Female",
     "locale": "zh-CN", "recommended": True},
    {"id": "zh-CN-XiaoyiNeural", "label": "晓伊 · 女声（年轻）", "gender": "Female",
     "locale": "zh-CN", "recommended": True},
]


