# -*- coding: utf-8 -*-
"""剧集五维评分（2026-12-19，借 0xsline/short-drama 的量化评分制）

⑩ 现有质检只能判「过/不过」和**帧级** 0~100 分，缺一层「这一集到底成不成」的量化。
本脚本对 script.json 做**确定性**五维打分（各 10 分，总分 50），三级结论 ⛔/⚠️/ℹ️：

  节奏 pacing   台词密度是否落在 1.9~3.4 字/秒；动作拍是否挤爆时长
  爽点 payoff   hook / cliff / 爽点标注 / 开场即爆点
  台词 dialogue 台词量够不够、单句是否超长、对话句数
  格式 format   场次结构、角色挂载、id 唯一、节拍形态合法
  连贯性 cont.  相邻集角色交集、集内首尾角色呼应、钩子与上集悬念咬合

**为什么不用模型打分**：模型评分不可复现，同一份剧本每跑一次结论都变，没法当门禁。
规则分只回答「有没有硬伤」，美学判断仍交给人和 ⑩ 的视觉层。

用法：
  python scripts/score_story.py --run output/run-1797644660-711a6773
  python scripts/score_story.py --script <script.json> [--outline <outline.json>]
  python scripts/score_story.py --selftest
"""
import argparse
import json
import os
import re
import sys

DENSITY_MIN = 1.9
DENSITY_MAX = 3.4
LINE_MAX = 35
MIN_LINES = 8
HOOK_DUP_MAX = 0.45    # 相邻两集 hook 用词重叠 ≥ 45% → 同一钩子复用
HOOK_HEAD_SAME = 6     # 或开头 6 字完全相同（同一套开场模板）
HOOK_DUP_PENALTY = 2.0
LEVEL_BLOCK = 4.0      # 五维均分 < 4 → ⛔
LEVEL_WARN = 7.0       # < 7 → ⚠️
_BLANK = re.compile(r"\s+")
_NONCJK = re.compile(r"[^\u4e00-\u9fff]")


def _kw(s):
    """中文 2-gram 集合。
    不用 {2,4} 贪婪切词：短句会切出「演武台上／长老扬鞭」这种长块，'
    '相似度被稀释（改一个字就掉到 0.33），2-gram 才能稳定反映用词重合。"""
    t = _NONCJK.sub("", str(s or ""))
    return set(t[i:i + 2] for i in range(len(t) - 1))


def _hook_jaccard(a, b):
    """2-gram Jaccard，仅作参考指标。"""
    ka, kb = _kw(a), _kw(b)
    if not ka or not kb:
        return 0.0
    return len(ka & kb) / float(len(ka | kb))


def _hook_overlap(a, b):
    """重叠系数 = 交集 / 较短一方。
    hook 常常一长一短，Jaccard 会被长句稀释（实测同源两段只有 0.38），
    除以较短一方才能反映「短的那段有多少是复用来的」。"""
    ka, kb = _kw(a), _kw(b)
    if not ka or not kb:
        return 0.0
    return len(ka & kb) / float(min(len(ka), len(kb)))


def _hook_head(a, n=HOOK_HEAD_SAME):
    return str(a or "").strip()[:n]


def _nz(s):
    """非空白字符数：台词量与 §剧本口径的统计方式保持一致（标点也算）。"""
    return len(_BLANK.sub("", str(s or "")))


def _flow_stats(flow):
    """把一个场景的 flow 拆成 (动作拍数, 台词列表)。beat 可能是 action 或 dlg。"""
    actions, lines = 0, []
    for b in flow or []:
        if not isinstance(b, dict):
            continue
        if b.get("action"):
            actions += 1
        # 台词节拍的真实形态是 {"speaker": "C05", "line": "...", "delivery": "..."}
        # （2026-12-19 按 run-1797644660 实测校正）；旧版只认 dlg，导致台词恒为 0。
        ln = b.get("line")
        if isinstance(ln, str) and ln.strip():
            lines.append(ln)
        d = b.get("dlg")
        if isinstance(d, dict):
            lines.extend(str(v or "") for v in d.values())
        elif isinstance(d, str) and d.strip():
            lines.append(d)
    return actions, [x for x in lines if x.strip()]


def _ep_lines(ep):
    out = []
    for sc in ep.get("scenes") or []:
        _a, ls = _flow_stats(sc.get("flow"))
        out.extend(ls)
    return out


def _clamp(v, lo=0.0, hi=10.0):
    return max(lo, min(hi, float(v)))


def score_episode(ep, params=None, prev_ep=None):
    """返回 {"pacing","payoff","dialogue","format","continuity","notes":[...]}"""
    p = params or {}
    cps = float(p.get("charsPerSecond") or 3.2)
    asec = float(p.get("actionSeconds") or 2.5)
    try:
        target = float(ep.get("targetSeconds") or 0)
    except (TypeError, ValueError):
        target = 0.0
    scenes = ep.get("scenes") or []
    lines = _ep_lines(ep)
    dlg_chars = sum(_nz(x) for x in lines)
    actions = sum(_flow_stats(sc.get("flow"))[0] for sc in scenes)
    notes = []

    # ── 节奏 ──
    pacing = 10.0
    if target > 0:
        density = dlg_chars / target
        if density < DENSITY_MIN:
            pacing = _clamp(10.0 * density / DENSITY_MIN)
            notes.append("台词密度 %.2f 字/秒低于下限 %.1f（台词被动作挤空）" % (density, DENSITY_MIN))
        elif density > DENSITY_MAX:
            pacing = _clamp(10.0 - (density - DENSITY_MAX) * 4)
            notes.append("台词密度 %.2f 字/秒高于上限 %.1f（语速会爆，配音塞不下）" % (density, DENSITY_MAX))
        max_beats = max(6.0, (target * 0.5) / asec * 1.15)
        if actions > max_beats:
            pacing = _clamp(pacing - min(4.0, (actions - max_beats) * 0.6))
            notes.append("动作拍 %d 超过上限 %.0f（时长被动作吃光）" % (actions, max_beats))
    else:
        pacing = 5.0
        notes.append("缺 targetSeconds，节奏无法判定")

    # ── 爽点 ──
    payoff = 0.0
    if _nz(ep.get("hook")) >= 15:
        payoff += 3
    else:
        notes.append("hook 过短或缺失（开场钩子立不住）")
    if _nz(ep.get("cliff")) >= 10:
        payoff += 3
    else:
        notes.append("cliff 过短或缺失（断集没有钩子）")
    beats_claimed = ep.get("beatsClaimed") or []
    if isinstance(beats_claimed, list) and beats_claimed:
        payoff += 2
    else:
        notes.append("beatsClaimed 为空（没标注本集爽点类型）")
    hb = ep.get("hookBeat")
    if isinstance(hb, list) and hb and hb[0] == 1:
        payoff += 2
    else:
        notes.append("hookBeat 不在第 1 场（开场没爆点）")
    # 高潮位置：最后一集的 cliff 应最强；单集时不做此判
    payoff = _clamp(payoff)

    # ── 台词 ──
    dialogue = 0.0
    floor = target * DENSITY_MIN if target > 0 else 0
    if dlg_chars >= floor and floor > 0:
        dialogue += 4
    elif floor > 0:
        dialogue += 4.0 * (dlg_chars / floor)
        notes.append("台词 %d 字低于下限 %.0f 字" % (dlg_chars, floor))
    over = [x for x in lines if _nz(x) > LINE_MAX]
    if lines:
        ratio = 1.0 - len(over) / float(len(lines))
        dialogue += 3.0 * ratio
        if over:
            notes.append("%d/%d 句超过 %d 字（配音会赶）" % (len(over), len(lines), LINE_MAX))
    if len(lines) >= MIN_LINES:
        dialogue += 3
    else:
        dialogue += 3.0 * (len(lines) / float(MIN_LINES))
        notes.append("对话只有 %d 句（少于 %d 句，像旁白不像戏）" % (len(lines), MIN_LINES))
    dialogue = _clamp(dialogue)

    # ── 格式 ──
    fmt = 0.0
    if len(scenes) >= 2:
        fmt += 3
    else:
        notes.append("只有 %d 场（单场撑不起一集）" % len(scenes))
    with_chars = [sc for sc in scenes if sc.get("characters")]
    fmt += 3.0 * (len(with_chars) / float(len(scenes))) if scenes else 0
    if scenes and len(with_chars) < len(scenes):
        notes.append("%d 场没有挂角色" % (len(scenes) - len(with_chars)))
    ids = [str(sc.get("sceneId") or "") for sc in scenes]
    if len(ids) == len(set(ids)) and all(ids):
        fmt += 2
    else:
        notes.append("sceneId 缺失或重复：%s" % ids)
    bad_beats = 0
    for sc in scenes:
        for b in sc.get("flow") or []:
            # 合法节拍三种形态：动作 {action} / 台词 {speaker,line} / 兼容旧 {dlg}
            if not (isinstance(b, dict) and (b.get("action") or b.get("dlg") or b.get("line"))):
                bad_beats += 1
    if bad_beats == 0:
        fmt += 2
    else:
        notes.append("%d 个节拍既无 action 也无 dlg" % bad_beats)
    fmt = _clamp(fmt)

    # ── 连贯性 ──
    cont = 0.0
    cur_ids = set()
    for sc in scenes:
        cur_ids.update(sc.get("characters") or [])
    if prev_ep is not None:
        prev_ids = set()
        for sc in prev_ep.get("scenes") or []:
            prev_ids.update(sc.get("characters") or [])
        inter = cur_ids & prev_ids
        if inter:
            cont += 4
        else:
            notes.append("与上一集无任何共同角色（断线，观众会以为换剧）")
        # 钩子咬合：本集 hook 与上集 cliff 共享关键词
        pk = _kw(prev_ep.get("cliff"))
        ck = _kw(ep.get("hook"))
        if pk & ck:
            cont += 3
        else:
            notes.append("本集 hook 与上集 cliff 无关键词咬合（承接感弱）")
    else:
        cont += 6  # 首集无前情，给基础分
    if scenes:
        head = set(scenes[0].get("characters") or [])
        tail = set(scenes[-1].get("characters") or [])
        if head & tail:
            cont += 3
        elif head and tail:
            notes.append("首尾场角色无交集（结尾换了批人，收束感弱）")
    cont = _clamp(cont, 0.0, 10.0)

    return {"pacing": round(pacing, 1), "payoff": round(payoff, 1),
            "dialogue": round(dialogue, 1), "format": round(fmt, 1),
            "continuity": round(cont, 1), "notes": notes}


def _level(avg):
    if avg < LEVEL_BLOCK:
        return "⛔"
    if avg < LEVEL_WARN:
        return "⚠️"
    return "ℹ️"


def score_story(script, outline=None):
    """返回 {summary, episodes}。summary.total 为五维均分（0~10）。"""
    eps = (script or {}).get("episodes") or []
    params = (script or {}).get("params") or {}
    rows = []
    prev = None
    prev_hook = None
    for ep in eps:
        d = score_episode(ep, params, prev_ep=prev)
        # 跨集「同一悬念连卡」检测（借 0xsline/short-drama 的弃剧红线）：
        # 文案层判据——用词大幅复用、或开场照抄同一模板。语义层雷同仍需人看。
        if prev_hook is not None:
            j = _hook_overlap(prev_hook, ep.get("hook"))
            same_head = _hook_head(prev_hook) and _hook_head(prev_hook) == _hook_head(ep.get("hook"))
            if j >= HOOK_DUP_MAX or same_head:
                d["continuity"] = round(max(0.0, d["continuity"] - HOOK_DUP_PENALTY), 1)
                why = ("用词重叠 %.0f%%" % (j * 100)) if j >= HOOK_DUP_MAX else ("开场前 %d 字完全相同" % HOOK_HEAD_SAME)
                d["notes"].append("本集 hook 与上集 %s（同一钩子连卡，应换视角或换场景）" % why)
        vals = [d[k] for k in ("pacing", "payoff", "dialogue", "format", "continuity")]
        avg = sum(vals) / len(vals)
        rows.append({"ep": ep.get("ep"), "targetSeconds": ep.get("targetSeconds"),
                     "dims": {k: d[k] for k in ("pacing", "payoff", "dialogue", "format", "continuity")},
                     "total": round(avg, 2), "level": _level(avg), "notes": d["notes"]})
        prev = ep
        prev_hook = ep.get("hook")
    if not rows:
        return {"summary": {"episodes": 0, "total": 0.0, "level": "⛔",
                            "reason": "script.json 里没有 episodes"},
                "episodes": []}
    total = sum(r["total"] for r in rows) / len(rows)
    worst = min(rows, key=lambda r: r["total"])
    return {"summary": {"episodes": len(rows), "total": round(total, 2),
                        "level": _level(total), "worstEp": worst["ep"],
                        "worstTotal": worst["total"]},
            "episodes": rows}


# ── 自测 ────────────────────────────────────────────
def _selftest():
    passed, fails = 0, []

    def ck(cond, label, detail=""):
        nonlocal passed
        if cond:
            passed += 1
        else:
            fails.append(label + (" " + detail if detail else ""))

    good_ep = {
        "ep": 1, "targetSeconds": 90,
        "hook": "演武台上长老的鞭影即将落下，角落里的废柴少年忽然抬手，一道气劲打断了挥鞭。",
        "cliff": "长老坠台，台下弟子的目光里浮起对平安身份的恐惧。",
        "beatsClaimed": ["打脸反转"], "hookBeat": [1, 1],
        "scenes": [
            {"sceneId": "S01", "characters": ["C01", "C02"],
             "flow": [{"action": "长老扬鞭"}, {"dlg": {"C01": "住手，你可知罪？"}},
                      {"action": "平安抬手"}, {"dlg": {"C02": "我知罪，但不认。"}},
                      {"action": "气劲崩开"}]},
            {"sceneId": "S02", "characters": ["C01", "C02"],
             "flow": [{"dlg": {"C01": "你到底是谁"}}, {"action": "平安抬头"},
                      {"dlg": {"C02": "一个你惹不起的人。"}}, {"action": "全场死寂"}]},
        ],
    }
    # 把台词补到 171 字以上，模拟合格集
    filler = ("这一鞭含死气三成，如意经脉已碎，绝无生还可能。他指尖弹出的气劲，竟能隔空封锁长老修为？"
              "台下弟子屏息，没人敢信一个废柴能接下这一击，长老的手在抖，鞭身死气开始倒卷。")
    for sc in good_ep["scenes"]:
        sc["flow"].append({"dlg": {"C01": filler}})
    r = score_episode(good_ep, {"charsPerSecond": 3.2, "actionSeconds": 2.5})
    ck(r["pacing"] >= 8, "合格集节奏 >=8", str(r["pacing"]))
    ck(r["payoff"] == 10, "四要素齐全 → 爽点满分", str(r["payoff"]))
    ck(r["format"] == 10, "两场两角色合法 → 格式满分", str(r["format"]))
    ck(r["continuity"] >= 6, "首集连贯性给基础分", str(r["continuity"]))

    thin = json.loads(json.dumps(good_ep))
    thin["scenes"][0]["flow"] = [{"action": "站着"}, {"dlg": {"C01": "嗯"}}]
    thin["scenes"][1]["flow"] = [{"action": "走开"}]
    r2 = score_episode(thin, {"charsPerSecond": 3.2, "actionSeconds": 2.5})
    ck(r2["pacing"] < 3, "台词极少 → 节奏低分", str(r2["pacing"]))
    ck(r2["dialogue"] < 4, "台词极少 → 台词低分", str(r2["dialogue"]))
    ck(any("台词" in n for n in r2["notes"]), "指出台词不足")

    bad = json.loads(json.dumps(good_ep))
    bad["hook"] = "短"
    bad["cliff"] = ""
    bad["beatsClaimed"] = []
    bad["hookBeat"] = [3, 1]
    bad["scenes"][1]["characters"] = []
    r3 = score_episode(bad, {"charsPerSecond": 3.2, "actionSeconds": 2.5})
    ck(r3["payoff"] <= 4, "钩子/悬念/标注/开场全缺 → 爽点低分", str(r3["payoff"]))
    ck(r3["format"] < 10, "有一场没角色 → 格式扣分", str(r3["format"]))

    rep = score_story({"params": {"charsPerSecond": 3.2}, "episodes": [good_ep]})
    ck(rep["summary"]["episodes"] == 1, "汇总集数正确")
    ck(rep["summary"]["level"] in ("ℹ️", "⚠️", "⛔"), "给出三级结论", rep["summary"]["level"])
    ck(rep["episodes"][0]["dims"]["payoff"] == 10, "分集保留五维明细")

    empty = score_story({"episodes": []})
    ck(empty["summary"]["level"] == "⛔", "空剧本判 ⛔")

    ck(_level(3.9) == "⛔" and _level(5.0) == "⚠️" and _level(8.0) == "ℹ️", "阈值分级正确")
    ck(_nz(" 一 二\n三 ") == 3, "非空白字符统计正确")

    # 第二集与第一集无共同角色 → 连贯性扣分
    ep2 = json.loads(json.dumps(good_ep))
    ep2["ep"] = 2
    for sc in ep2["scenes"]:
        sc["characters"] = ["C09"]
    r4 = score_episode(ep2, {"charsPerSecond": 3.2}, prev_ep=good_ep)
    # 丢掉「角色延续」那 4 分，最多只能拿 6（咬合 3 + 首尾呼应 3）
    ck(r4["continuity"] <= 6, "与上集无共同角色 → 连贯性下降", str(r4["continuity"]))

    # 同一 hook 连卡（P2：借 short-drama 的弃剧红线）
    ep3 = json.loads(json.dumps(good_ep))
    ep3["ep"] = 3
    rep3 = score_story({"params": {"charsPerSecond": 3.2}, "episodes": [good_ep, ep3]})
    c3 = rep3["episodes"][1]["dims"]["continuity"]
    ck(c3 < 8.5, "相邻集 hook 相同 → 连贯性扣 2", str(c3))
    ck(any("连卡" in n for n in rep3["episodes"][1]["notes"]), "提示同一悬念连卡")
    ck(_hook_overlap("演武台上长老扬鞭", "演武台上长老扬刀") >= HOOK_DUP_MAX, "相似 hook 判重合",
       str(_hook_overlap("演武台上长老扬鞭", "演武台上长老扬刀")))
    ck(_hook_overlap("演武台上长老扬鞭", "雨夜巷口的脚步声") < 0.2, "无关 hook 判不重合")
    ck(_hook_jaccard("演武台", "演武台") == 1.0, "完全相同 → 相似度 1")

    print("\n五维评分自测：%d 项通过，%d 项失败" % (passed, len(fails)))
    for f in fails:
        print("  FAIL " + f)
    return 0 if not fails else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", help="run 目录，自动取 script/script.json")
    ap.add_argument("--script")
    ap.add_argument("--outline")
    ap.add_argument("--out")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()

    if a.selftest:
        sys.exit(_selftest())

    sp = a.script or (os.path.join(a.run, "script", "script.json") if a.run else None)
    if not sp or not os.path.exists(sp):
        ap.error("需要 --run 或 --script，且文件存在")
    op = a.outline or (os.path.join(a.run, "outline", "outline.json") if a.run else None)
    script = json.loads(open(sp, encoding="utf-8").read())
    outline = None
    if op and os.path.exists(op):
        outline = json.loads(open(op, encoding="utf-8").read())
    rep = score_story(script, outline)

    if a.out:
        open(a.out, "w", encoding="utf-8").write(json.dumps(rep, ensure_ascii=False, indent=2))
    if a.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return
    s = rep["summary"]
    print("五维评分：%s 总分 %.2f/10（%d 集，最差第 %s 集 %.2f）"
          % (s["level"], s["total"], s.get("episodes", 0), s.get("worstEp"), s.get("worstTotal", 0)))
    for r in rep["episodes"]:
        d = r["dims"]
        print("  第%-2s集 %s %.2f ｜ 节奏%.1f 爽点%.1f 台词%.1f 格式%.1f 连贯%.1f"
              % (r["ep"], r["level"], r["total"], d["pacing"], d["payoff"],
                 d["dialogue"], d["format"], d["continuity"]))
        for n in r["notes"][:4]:
            print("      · " + n)
    sys.exit(0 if s["level"] != "⛔" else 1)


if __name__ == "__main__":
    main()
