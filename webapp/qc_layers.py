# -*- coding: utf-8 -*-
"""qc_layers.py —— 四层验收（L1 硬伤 / L2 一致性 / L3 连续性 / L4 情绪）+ 抽卡预算。

文章的两条核心结论在这里落地：

1. **顺序不可颠倒，权重 30/30/20/20**：只过 L1+L2 恰好 60 分，是及格线不是交付线。
   L1 任一项硬伤 → 整镜作废；L3「单看每镜都合格，连起来才发现不对」，
   所以必须把同段相邻帧成对（c1-c2、c2-c3…）并排检查，不能逐镜孤立看。
2. **抽卡预算是可管理的指标**：普通单人 3、双人 5、群像 3–8 人 12、
   8 人以上 20、特写 4。超预算不是运气差，是提示词或资产有问题；
   三个诊断信号（同一处连崩 5 次 / 每次崩点不同 / 脸每次不同）要能自动报出来。

【与现有 ⑩ 的关系：默认零扰动】
- 本模块只写 `qc-layers.json`（诊断报告）与 `qc-l3-pairs.json`（L3 成对检查计划），
  不改 `qc-results.json`、不改 fail/pass 判定、不重出任何帧；
- `gate_decision()` 的旧逻辑一行不动；新门禁 `qc_layer_min_score` 默认关闭，
  只有配置页显式设值且 `qc_fail_action=block` 才生效；
- L2 直接复用 ⑧/⑩ 已有的 8 维漂移分数（不额外烧 VLM），
  L1/L3/L4 在没有 VLM 观测时如实标「未检」，不冒充通过。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

LAYER_WEIGHTS = {"L1": 30, "L2": 30, "L3": 20, "L4": 20}
LAYER_ITEMS = {
    "L1": ("五官错位", "手指数量", "画面内文字", "影子方向", "材质崩坏"),
    "L2": ("骨相", "三处特征", "发型", "服装", "标志物", "年龄感"),
    "L3": ("人数", "伤势", "污渍", "天色", "光源", "道具损毁"),
    "L4": ("表情", "视线"),
}
LAYER_ORDER = ("L1", "L2", "L3", "L4")
PASS_LINE = 60
NO_ANCHOR_MARK = ("无可比对锚点", "证据不足", "两图均未见", "无法比对")

# L2 的 8 维 → 文章 L2 六项（骨相 / 三处特征 / 发型 / 服装 / 标志物 / 年龄感）
L2_DIM_MAP = {
    "骨相": "face_shape",
    "三处特征": "features",
    "发型": "hair",
    "服装": "costume",
    "标志物": "accessory",
    "年龄感": "age_aura",
}

# 抽卡预算（次）。超预算不是「再来一次」，是停下来诊断。
BUDGETS = {"single": 3, "duo": 5, "group": 12, "large": 20, "close": 4}

_FRAME_RE = re.compile(r"^(E\d{2}-\d{2})-c(\d+)\.png$", re.IGNORECASE)


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def _items_from_rows(raw, layer, default_ok=True):
    """把 VLM 观测规整成 [{item, ok, note}]；只认本层的白名单项。"""
    items = []
    white = LAYER_ITEMS[layer]
    if isinstance(raw, dict):
        raw = raw.get("items")
    if not isinstance(raw, list):
        return items
    for x in raw:
        if isinstance(x, dict):
            name = str(x.get("item") or "").strip()
            ok = bool(x.get("ok", default_ok))
            note = str(x.get("note") or "").strip()
        elif isinstance(x, str):
            name, ok, note = x.strip(), not default_ok, ""
        else:
            continue
        if name and name in white and name not in [i["item"] for i in items]:
            items.append({"item": name, "ok": ok, "note": note})
    return items


def _layer_result(layer, items, score=None, invalid=False):
    w = LAYER_WEIGHTS[layer]
    checked = bool(items)
    if score is None:
        score = round(w * sum(1 for i in items if i["ok"]) / len(items)) if items else 0
    return {
        "score": _clamp(int(score), 0, w),
        "max": w,
        "checked": checked,
        "items": items,
        "invalid": bool(invalid and checked),
    }


def l2_items(row):
    """从 ⑩ 已有 8 维漂移分数构造 L2 六项（零额外 VLM 请求）。"""
    scores = row.get("scores") if isinstance(row, dict) else {}
    if not isinstance(scores, dict):
        scores = {}
    out = []
    for zh, dim in L2_DIM_MAP.items():
        cell = scores.get(dim) or {}
        note = str(cell.get("note") or "")
        undetermined = any(k in note for k in NO_ANCHOR_MARK)
        try:
            s = int(cell.get("score") or 0)
        except (TypeError, ValueError):
            s = 0
        out.append({"item": zh, "ok": undetermined or s <= 2,
                    "note": note or f"{dim} {s}/5"})
    return out


def l2_score(row):
    """没有逐维分数时按 max 兜底：0 漂移=30 分，5 分漂移=0 分。"""
    try:
        mx = _clamp(int(row.get("max") or 0), 0, 5)
    except (TypeError, ValueError):
        mx = 5
    return round(LAYER_WEIGHTS["L2"] * (1 - mx / 5))


def frame_layers(row, pair_items=None):
    """单帧四层结果。L2 永远可算；其余只在有观测/成对计划时才算「已检」。"""
    row = row if isinstance(row, dict) else {}
    obs = row.get("layers") if isinstance(row.get("layers"), dict) else {}
    res = {}
    # L1：任一项硬伤 → 整镜作废
    l1 = _items_from_rows(obs.get("L1"), "L1", default_ok=True)
    hard = any(not i["ok"] for i in l1)
    res["L1"] = _layer_result("L1", l1,
                              score=(0 if hard else None), invalid=hard)
    # L2：复用 8 维分数；有显式 VLM 观测则以观测为准
    l2_obs = _items_from_rows(obs.get("L2"), "L2", default_ok=True)
    l2 = l2_obs or l2_items(row)
    score = None if l2_obs else (l2_score(row) if not row.get("error") and not row.get("dryRun") else 0)
    res["L2"] = _layer_result("L2", l2, score=score)
    # L3：必须成对；计划里有观测才记已检，否则如实「未检」
    l3 = _items_from_rows(pair_items if pair_items is not None else obs.get("L3"),
                          "L3", default_ok=True)
    res["L3"] = _layer_result("L3", l3)
    # L4：表情/视线，没有 VLM 观测就未检
    l4 = _items_from_rows(obs.get("L4"), "L4", default_ok=True)
    res["L4"] = _layer_result("L4", l4)
    return res


def score_frame(row, pair_items=None):
    """汇总单帧：score / checkedWeight / normalized / complete / invalid。"""
    layers = frame_layers(row, pair_items)
    score = sum(v["score"] for v in layers.values())
    checked_weight = sum(LAYER_WEIGHTS[k] for k, v in layers.items() if v["checked"])
    incomplete = [k for k, v in layers.items() if not v["checked"]]
    return {
        "frame": str(row.get("frame") or ""),
        "charName": str(row.get("charName") or ""),
        "level": str(row.get("level") or ""),
        "layers": layers,
        "score": score,
        "checkedWeight": checked_weight,
        "normalized": round(score / checked_weight * 100) if checked_weight else 0,
        "unchecked": incomplete,
        "complete": checked_weight == sum(LAYER_WEIGHTS.values()),
        "invalid": any(v["invalid"] for v in layers.values()),
        "passLine": score >= PASS_LINE,
    }


def adjacent_pairs(frame_names):
    """同段相邻帧成对：E01-01-c1/c2/c3 → (c1,c2)、(c2,c3)。

    L3 只比相邻帧：跨段/跨集本来就可以换场换光，逐镜孤立看更看不出连续性。
    """
    groups = {}
    for f in frame_names or []:
        name = Path(str(f)).name
        m = _FRAME_RE.match(name)
        if not m:
            continue
        groups.setdefault(m.group(1), []).append((int(m.group(2)), name))
    out = []
    for seg in sorted(groups):
        seq = sorted(groups[seg])
        for i in range(len(seq) - 1):
            a, b = seq[i][1], seq[i + 1][1]
            out.append({"seg": seg, "from": seq[i][0], "to": seq[i + 1][0],
                        "a": a, "b": b, "checked": False, "issues": []})
    return out


def continuity_precheck(pair, manifest=None, board_meta=None):
    """L3 的确定性预检：人数 / 场景 / 光源变化（有结构化事实才算，不猜画面）。

    返回 [{item, ok, note}]，只覆盖能确定性判断的项；
    VLM 成对检查（伤势/污渍/天色/道具损毁）在 character-qc pair-scan 里补。
    """
    items = []
    mf = manifest or {}
    a, b = pair.get("a"), pair.get("b")
    ca = mf.get(a) or mf.get(Path(str(a)).stem) or []
    cb = mf.get(b) or mf.get(Path(str(b)).stem) or []
    if isinstance(ca, dict):
        ca = ca.get("onScreenCharacters") or ca.get("characters") or []
    if isinstance(cb, dict):
        cb = cb.get("onScreenCharacters") or cb.get("characters") or []
    if ca and cb and len(ca) != len(cb):
        items.append({"item": "人数", "ok": False,
                      "note": f"相邻帧上屏人数 {len(ca)}→{len(cb)}，需并排核对"})
    elif ca and cb:
        items.append({"item": "人数", "ok": True, "note": f"两帧均 {len(cb)} 人"})
    meta = board_meta or {}
    ma, mb = meta.get(a) or {}, meta.get(b) or {}
    for key, item in (("sceneIndex", "天色"), ("lighting", "光源")):
        va, vb = ma.get(key), mb.get(key)
        if va is not None and vb is not None and str(va) != str(vb):
            items.append({"item": item, "ok": False,
                          "note": f"{key} 由「{va}」变「{vb}」，需并排核对是否切场"})
    return items


def score_rows(rows, pair_results=None, manifest=None, board_meta=None, board=None):
    """把 qc-results.json 的 rows 变成完整分层报告（纯函数）。"""
    rows = [r for r in (rows or []) if isinstance(r, dict)]
    # 同一帧多角色取最差 L2（与 parse_qc_results 的口径一致）
    by_frame = {}
    for r in rows:
        f = str(r.get("frame") or "")
        if not f:
            continue
        cand = score_frame(r)
        old = by_frame.get(f)
        if old is None or cand["layers"]["L2"]["score"] < old["layers"]["L2"]["score"]:
            by_frame[f] = cand
    names = sorted(by_frame)
    pairs = adjacent_pairs(names)

    # L3：先跑确定性预检，再用 VLM 成对结果覆盖/补齐
    obs_by_pair = {}
    for p in (pair_results or []):
        if isinstance(p, dict):
            obs_by_pair[(str(p.get("a") or ""), str(p.get("b") or ""))] = p
    for p in pairs:
        pre = continuity_precheck(p, manifest, board_meta)
        obs = obs_by_pair.get((p["a"], p["b"]))
        merged = {i["item"]: i for i in pre}
        if obs:
            for i in _items_from_rows(obs.get("items"), "L3", default_ok=True):
                merged[i["item"]] = i
            p["checked"] = bool(obs.get("ok", True)) or bool(obs.get("items"))
            p["note"] = str(obs.get("summary") or obs.get("note") or "")
            p["backend"] = str(obs.get("backend") or "")
        items = list(merged.values())
        p["issues"] = [i for i in items if not i["ok"]]
        p["items"] = items
        p["source"] = "vlm" if obs else ("precheck" if items else "")
        p["checked"] = bool(items)
        for f in (p["a"], p["b"]):
            if f in by_frame and items:
                cur = score_frame({"frame": f, "charName": by_frame[f]["charName"]}, items)
                # 只替换 L3 层，其余层保留原结果
                by_frame[f]["layers"]["L3"] = cur["layers"]["L3"]

    frames = []
    for f in names:
        c = by_frame[f]
        layers = c["layers"]
        c["score"] = sum(v["score"] for v in layers.values())
        c["checkedWeight"] = sum(LAYER_WEIGHTS[k] for k, v in layers.items() if v["checked"])
        c["normalized"] = round(c["score"] / c["checkedWeight"] * 100) if c["checkedWeight"] else 0
        c["unchecked"] = [k for k, v in layers.items() if not v["checked"]]
        c["complete"] = c["checkedWeight"] == sum(LAYER_WEIGHTS.values())
        c["invalid"] = any(v["invalid"] for v in layers.values())
        c["passLine"] = c["score"] >= PASS_LINE
        frames.append(c)

    avg = round(sum(f["score"] for f in frames) / len(frames), 1) if frames else 0
    summary = {
        "frames": len(frames),
        "avgScore": avg,
        "passLine": PASS_LINE,
        "passLineFrames": sum(1 for f in frames if f["complete"] and f["passLine"] and not f["invalid"]),
        "completeFrames": sum(1 for f in frames if f["complete"]),
        "invalidFrames": sum(1 for f in frames if f["invalid"]),
        "pairs": len(pairs),
        "pairsChecked": sum(1 for p in pairs if p["checked"]),
        "pairsWithIssues": sum(1 for p in pairs if p["issues"]),
        "unchecked": {k: sum(1 for f in frames if k in f["unchecked"]) for k in LAYER_ORDER},
        "text": (f"四层验收 {len(frames)} 帧：平均 {avg}/100（L1/L2 各 30、L3/L4 各 20，"
                 f"60 分只是及格线）；L1 作废 {sum(1 for f in frames if f['invalid'])} 帧，"
                 f"四层全检 {sum(1 for f in frames if f['complete'])} 帧，"
                 f"相邻帧成对 {len(pairs)} 组（已检 {sum(1 for p in pairs if p['checked'])}，"
                 f"有连续性疑点 {sum(1 for p in pairs if p['issues'])}）"),
    }
    return {"layers": {"weights": LAYER_WEIGHTS, "items": LAYER_ITEMS, "passLine": PASS_LINE},
            "summary": summary, "frames": frames, "pairs": pairs,
            "budget": budget_report(board) if board else None}


def score_file(qc_results, frames_dir, out_path, pairs_out=None, l3_path=None,
               manifest=None, board_meta=None, board=None):
    """落盘 qc-layers.json 与 L3 成对计划；不修改任何既有结果文件。"""
    def _load(p, default):
        try:
            return json.loads(Path(p).read_text(encoding="utf-8"))
        except Exception:
            return default
    rows = _load(qc_results, [])
    l3 = _load(l3_path, []) if l3_path else []
    if isinstance(l3, dict):
        l3 = l3.get("pairs") or l3.get("rows") or []
    mf = manifest
    if isinstance(manifest, (str, Path)):
        mf = _load(manifest, {})
    bm = board_meta
    if isinstance(board_meta, (str, Path)):
        bm = _load(board_meta, {})
    bd = board
    if isinstance(board, (str, Path)):
        bd = _load(board, {})
    names = [str(r.get("frame")) for r in rows if isinstance(r, dict) and r.get("frame")]
    if not names and frames_dir:
        root = Path(frames_dir)
        names = [p.name for p in sorted(root.glob("E*/*.png")) if _FRAME_RE.match(p.name)]
    report = score_rows(rows, l3, mf, bm, bd)
    pairs = report["pairs"] or adjacent_pairs(names)
    report["pairs"] = pairs
    Path(out_path).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if pairs_out:
        Path(pairs_out).write_text(json.dumps(pairs, ensure_ascii=False, indent=2), encoding="utf-8")
    return report["summary"]


def layer_decision(report, cfg):
    """可选硬门禁：默认完全关闭，行为与旧 gate_decision 一致。"""
    action = str((cfg or {}).get("qc_fail_action") or "report").lower()
    try:
        min_score = int((cfg or {}).get("qc_layer_min_score") or 0)
    except (TypeError, ValueError):
        min_score = 0
    frames = (report or {}).get("frames") or []
    if action != "block" or min_score <= 0:
        return {"block": False, "fails": [], "summary": "分层门禁未启用（qc_layer_min_score=0）"}
    fails = sorted(f["frame"] for f in frames
                   if f.get("complete") and (f.get("invalid") or f.get("score", 0) < min_score))
    return {"block": bool(fails), "fails": fails,
            "summary": f"分层门禁：{len(fails)} 帧低于 {min_score}/100 或 L1 作废（策略 {action}）"}


# ------------------------------------------------------------------ 抽卡预算 / 诊断信号
def budget_for(n_people, size=""):
    """返回 (预算次数, 镜头类型)。"""
    try:
        n = max(0, int(n_people))
    except (TypeError, ValueError):
        n = 0
    s = str(size or "").lower()
    if s in ("close", "extreme-close", "特写", "大特写"):
        return BUDGETS["close"], "特写"
    if n == 0:
        return BUDGETS["single"], "空镜"
    if n == 1:
        return BUDGETS["single"], "普通单人镜"
    if n == 2:
        return BUDGETS["duo"], "双人对手戏"
    if n <= 8:
        return BUDGETS["group"], "群像 3–8 人"
    return BUDGETS["large"], "大场面 8 人以上（建议拆成多个小群像再合成）"


def budget_report(board):
    """按 board.json 的 cuts 统计每集/全片的抽卡预算。"""
    eps = (board or {}).get("episodes") if isinstance(board, dict) else None
    if not isinstance(eps, list):
        return None
    out = {"byKind": {}, "byEpisode": [], "total": 0, "shots": 0}
    for ep in eps:
        n_shots = 0
        n_budget = 0
        for seg in (ep or {}).get("segments") or []:
            for cut in (seg or {}).get("cuts") or []:
                b, kind = budget_for(len((cut or {}).get("characters") or []), (cut or {}).get("size"))
                out["byKind"][kind] = out["byKind"].get(kind, 0) + 1
                n_shots += 1
                n_budget += b
        out["byEpisode"].append({"ep": (ep or {}).get("ep"), "shots": n_shots, "budget": n_budget})
        out["total"] += n_budget
        out["shots"] += n_shots
    return out


def diagnose(attempts, board=None):
    """三个诊断信号 + 超预算提示。attempts: [{frame, attempt, issue, face_changed, budget}]。

    board 只用于给「没有逐帧预算字段」的旧数据一个全片粗阈值（预算表在 budget_for）。
    """
    by_frame = {}
    for a in attempts or []:
        if not isinstance(a, dict):
            continue
        by_frame.setdefault(str(a.get("frame") or ""), []).append(a)
    fallback_limit = 0
    if isinstance(board, dict) and isinstance(board.get("episodes"), list):
        br = budget_report(board) or {}
        if br.get("shots"):
            fallback_limit = max(1, round(br.get("total", 0) / br["shots"]))
    signals = []
    for frame, arr in sorted(by_frame.items()):
        issues = [str(x.get("issue") or "").strip() for x in arr]
        # 信号 1：连续五次崩在同一处
        run, prev = 1, None
        for s in issues:
            if s and s == prev:
                run += 1
            else:
                run, prev = 1, s
            if run >= 5:
                signals.append({"code": "same-spot", "frame": frame,
                                "detail": f"连续 5 次都崩在「{s}」——那一处写错了，改提示词别再抽"})
                break
        # 信号 2：每次崩的地方都不同
        uniq = [s for s in set(issues) if s]
        if len(arr) >= 3 and len(uniq) >= max(3, int(len(arr) * 0.8)):
            signals.append({"code": "scattered", "frame": frame,
                            "detail": "每次崩的地方都不同——提示词太糊，先收紧描述再抽"})
        # 信号 3：脸每次都不一样
        if sum(1 for x in arr if x.get("face_changed")) >= 3:
            signals.append({"code": "face-unstable", "frame": frame,
                            "detail": "脸每次都不一样——参考图没生效，检查定妆照是否被真正喂进去"})
        # 超预算
        try:
            limit = max([int(x.get("budget") or 0) for x in arr] + [0]) or fallback_limit
        except (TypeError, ValueError):
            limit = fallback_limit
        if limit and len(arr) > limit:
            signals.append({"code": "over-budget", "frame": frame,
                            "detail": f"已抽 {len(arr)} 次超预算 {limit} 次——停下来诊断，别边抽边改"})
    return signals


def _selftest():
    n = 0

    def ok(c, label):
        nonlocal n
        n += 1
        if not c:
            raise AssertionError("FAIL " + label)

    ok(LAYER_WEIGHTS == {"L1": 30, "L2": 30, "L3": 20, "L4": 20}, "权重 30/30/20/20")
    ok(PASS_LINE == 60, "60 分及格线")
    row = {"frame": "E01-01-c1.png", "charName": "甲", "level": "pass", "max": 0,
           "scores": {"face_shape": {"score": 0, "note": ""}, "features": {"score": 1, "note": ""},
                      "hair": {"score": 0, "note": ""}, "costume": {"score": 0, "note": ""},
                      "accessory": {"score": 0, "note": "两图均未见配饰 · 无可比对锚点"},
                      "age_aura": {"score": 0, "note": ""}}}
    f = score_frame(row)
    ok(f["layers"]["L2"]["checked"] and f["layers"]["L2"]["score"] == 30, "L2 满分 30")
    ok(not f["complete"] and f["unchecked"] == ["L1", "L3", "L4"], "未检层如实标注")
    ok(f["score"] == 30 and f["normalized"] == 100, "只检 L2 时归一化 100 但绝对分 30")
    ok(not f["passLine"], "只过 L2 不到 60 分")
    bad = {"frame": "E01-01-c2.png", "charName": "甲", "level": "fail", "max": 4,
           "layers": {"L1": {"items": [{"item": "手指数量", "ok": False, "note": "六指"}]},
                      "L3": {"items": [{"item": "人数", "ok": False, "note": "2→3"}]},
                      "L4": {"items": [{"item": "表情", "ok": True}, {"item": "视线", "ok": True}]}}}
    b = score_frame(bad)
    ok(b["invalid"] and b["layers"]["L1"]["score"] == 0, "L1 硬伤整镜作废且 0 分")
    ok(b["layers"]["L3"]["score"] == 0 and b["layers"]["L4"]["score"] == 20, "L3 命中 0 / L4 满分 20")
    rep = score_rows([row, bad], manifest={"E01-01-c1.png": ["甲"], "E01-01-c2.png": ["甲", "乙"]})
    ok(rep["summary"]["frames"] == 2 and rep["summary"]["invalidFrames"] == 1, "汇总统计")
    ok(len(rep["pairs"]) == 1 and rep["pairs"][0]["a"].endswith("c1.png"), "相邻帧成对")
    ok(any(i["item"] == "人数" and not i["ok"] for i in rep["pairs"][0]["issues"]), "人数变化被 L3 预检抓到")
    pairs = adjacent_pairs(["E01-01-c1.png", "E01-01-c2.png", "E01-01-c3.png", "E01-02-c1.png", "x.png"])
    ok(len(pairs) == 2 and pairs[0]["seg"] == "E01-01" and pairs[1]["a"].endswith("c2.png"), "只同段相邻成对")
    ok(budget_for(1, "medium") == (3, "普通单人镜") and budget_for(2, "") == (5, "双人对手戏"), "预算单人/双人")
    ok(budget_for(4, "medium") == (12, "群像 3–8 人") and budget_for(9, "")[0] == 20, "预算群像/大场面")
    ok(budget_for(1, "close") == (4, "特写"), "预算特写")
    sig = diagnose([{"frame": "f1", "attempt": i, "issue": "左眉疤"} for i in range(5)])
    ok(any(s["code"] == "same-spot" for s in sig), "同处连崩 5 次信号")
    sig2 = diagnose([{"frame": "f2", "attempt": i, "issue": s} for i, s in enumerate(["a", "b", "c"])]
                    + [{"frame": "f3", "attempt": i, "face_changed": True} for i in range(3)])
    ok(any(s["code"] == "scattered" for s in sig2) and any(s["code"] == "face-unstable" for s in sig2), "另两个信号")
    ok(layer_decision(rep, {})["block"] is False, "默认不启用分层门禁")
    complete_bad = {"frames": [{"frame": "f", "complete": True, "invalid": False, "score": 40}]}
    ok(layer_decision(complete_bad, {"qc_fail_action": "block", "qc_layer_min_score": 60})["block"] is True,
       "显式设阈值后低分帧被拦")
    ok(layer_decision(complete_bad, {"qc_fail_action": "report", "qc_layer_min_score": 60})["block"] is False,
       "report 策略永不阻断")
    print(f"SELF_TEST PASS ({n} 项)")
    return n


if __name__ == "__main__":
    _selftest()
