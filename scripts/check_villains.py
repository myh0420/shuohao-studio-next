# -*- coding: utf-8 -*-
"""四层反派校验（2026-12-19，借 0xsline/short-drama 的反派结构）

短剧留人靠「反派层层加压」，只有一个小反派被打脸，三集之后观众就腻。
约定（写进 ① 大纲提示词）：反派的 `role` 以 `【L1】`~`【L4】` 开头标层级，正派不标。

  【L1】每集级小反派  当集登场当集解决，负责爽点
  【L2】中反派        全剧必须赢主角一次（主角吃实质亏），否则紧张感是纸面的
  【L3】大反派        明面最大威胁，贯穿多集
  【L4】隐藏反派      真身后段才揭开，至少 3 集留下可回溯伏笔

校验项（确定性、零依赖）：
  V1 四层齐不齐（缺哪层报哪层）
  V2 L2 有没有「赢过主角」的证据（beats 的 setup/payoff 里同时出现其名与失利词）
  V3 L4 伏笔够不够（提及 L4 的集数 ≥3）
  V4 L4 不能与 L3 是同一个人（合并了就只剩三层）
  V0 旧大纲（完全没有层级标注）只报一条提示，不报四条缺失

用法：
  python scripts/check_villains.py --run output/run-xxx
  python scripts/check_villains.py --outline <outline.json>
  python scripts/check_villains.py --selftest
"""
import argparse
import json
import os
import re
import sys

ROLE_RE = re.compile(r"^\s*(?:【|\[)\s*L\s*([1-4])\s*(?:】|\])")
LOSS_WORDS = ("重创", "受伤", "失手", "落败", "败退", "夺走", "被夺", "落入", "被俘",
              "压制", "击退", "重挫", "失去", "断了", "废了", "吃瘪", "吃亏")
TIER_CN = {"1": "L1 每集级小反派", "2": "L2 中反派", "3": "L3 大反派", "4": "L4 隐藏反派"}
L4_MIN_CLUES = 3


def _load(p):
    try:
        return json.loads(open(p, encoding="utf-8").read())
    except Exception:
        return None


def villains_of(outline):
    """返回 {"1": [{id,name,role}], ..., "4": [...]}，只收 role 带层级前缀的角色。"""
    out = {k: [] for k in "1234"}
    for c in (outline or {}).get("characters") or []:
        if not isinstance(c, dict):
            continue
        m = ROLE_RE.match(str(c.get("role") or ""))
        if not m:
            continue
        out[m.group(1)].append({"id": c.get("id"), "name": str(c.get("name") or ""),
                                "role": str(c.get("role") or "")})
    return out


def _episodes_mentioning(outline, name):
    """梗概里提到该角色名的集号集合（伏笔计数用）。"""
    eps = set()
    if not name:
        return eps
    for ep in (outline or {}).get("episodes") or []:
        epno = ep.get("ep")
        for key in ("synopsis", "hook", "suspense"):
            if name in str(ep.get(key) or ""):
                eps.add(epno)
                break
    return eps


def _l2_win_evidence(outline, name):
    """beats 里同时出现 L2 名字与「失利词」的条目。"""
    hits = []
    if not name:
        return hits
    for b in (outline or {}).get("beats") or []:
        txt = "%s %s" % (b.get("setup") or "", b.get("payoff") or "")
        if name in txt and any(w in txt for w in LOSS_WORDS):
            hits.append(b.get("id") or b.get("episode"))
    return hits


def check_villains(outline):
    """返回 issues：{level, code, msg}。level ∈ error/warn/info。"""
    issues = []

    def add(level, code, msg):
        issues.append({"level": level, "code": code, "msg": msg})

    if not isinstance(outline, dict):
        add("error", "V0", "outline.json 读不出来或不是对象")
        return issues

    vs = villains_of(outline)
    total = sum(len(v) for v in vs.values())
    if total == 0:
        add("info", "V0", "没有任何角色标了【L1】~【L4】（旧大纲），跳过层级校验；"
                          "下次由 ① 按新提示词生成后才会带层级")
        return issues

    # V1 四层齐不齐
    for k in "1234":
        if not vs[k]:
            lvl = "warn" if k in "34" else "info"
            add(lvl, "V1", "缺 %s：%s" % (TIER_CN[k], {
                "1": "没有当集解决的小反派，爽点会没有对手",
                "2": "没有中反派，全剧缺一次「主角真的吃亏」",
                "3": "没有贯穿的大反派，中段没有压力源",
                "4": "没有隐藏反派，后段没有反转底牌",
            }[k]))

    # V2 L2 必须赢过一次
    for v in vs["2"]:
        ev = _l2_win_evidence(outline, v["name"])
        if not ev:
            add("warn", "V2", "%s（%s）在 beats 里没有「赢过主角」的记录："
                              "中反派一次都不赢，所谓威胁只是台词说的" % (v["name"], v["id"]))

    # V3 L4 伏笔数
    for v in vs["4"]:
        eps = _episodes_mentioning(outline, v["name"])
        if len(eps) < L4_MIN_CLUES:
            add("warn", "V3", "%s（%s）只在前 %d 集被提到（需 ≥%d 集），"
                              "揭开时观众无法回溯，反转会显得硬凑"
                % (v["name"], v["id"], len(eps), L4_MIN_CLUES))

    # V4 L4 与 L3 不能同一人（按 id 和名字双判：LLM 常给同一角色两个 id）
    l3_ids = {v["id"] for v in vs["3"]}
    l3_names = {v["name"] for v in vs["3"] if v["name"]}
    for v in vs["4"]:
        if v["id"] in l3_ids or (v["name"] and v["name"] in l3_names):
            add("warn", "V4", "%s 同时被标成 L3 与 L4：合并后只剩三层，隐藏反派要另有其人"
                % v["name"])

    if not issues:
        add("info", "V0", "四层反派齐全：L1 %d / L2 %d / L3 %d / L4 %d"
            % (len(vs["1"]), len(vs["2"]), len(vs["3"]), len(vs["4"])))
    return issues


# ── 自测 ────────────────────────────────────────────
def _selftest():
    passed, fails = 0, []

    def ck(cond, label, detail=""):
        nonlocal passed
        if cond:
            passed += 1
        else:
            fails.append(label + (" " + detail if detail else ""))

    def mk(roles, beats=None, eps=None):
        return {"characters": [{"id": "C%02d" % (i + 1), "name": n, "role": r}
                               for i, (n, r) in enumerate(roles)],
                "beats": beats or [], "episodes": eps or []}

    good = mk(
        [("执法长老", "【L1】当集被打脸的宗门执法者"),
         ("夺念死士", "【L2】宗主暗桩，中段重创主角"),
         ("玄衡叟", "【L3】伪善宗主，明面最大威胁"),
         ("执棋人", "【L4】幕后真身，后段揭开")],
        beats=[{"id": "B02", "setup": "夺念死士伏击", "payoff": "主角被重创，失去衡律之力"}],
        eps=[{"ep": 1, "synopsis": "执棋人留下一枚黑子"}, {"ep": 2, "synopsis": "又见执棋人的棋局"},
             {"ep": 3, "synopsis": "执棋人现身"}] + [{"ep": i, "synopsis": "推进"} for i in (4, 5)],
    )
    iss = check_villains(good)
    codes = {i["code"] for i in iss if i["level"] != "info"}
    ck(codes == set(), "齐四层且证据充分 → 无告警", str([i["msg"][:40] for i in iss]))
    ck(any("四层反派齐全" in i["msg"] for i in iss), "全绿时给一句汇总")
    ck(len(villains_of(good)["2"]) == 1, "按 role 前缀分层")

    no4 = mk([("执法长老", "【L1】小反派"), ("夺念死士", "【L2】中反派"),
              ("玄衡叟", "【L3】大反派")],
             beats=[{"setup": "夺念死士伏击", "payoff": "主角被重创"}])
    ck(any(i["code"] == "V1" and "L4" in i["msg"] for i in check_villains(no4)), "缺 L4 报 V1")

    weak2 = mk([("执法长老", "【L1】小反派"), ("夺念死士", "【L2】中反派"),
                ("玄衡叟", "【L3】大反派"), ("执棋人", "【L4】真身")],
               beats=[{"id": "B02", "setup": "死士出场", "payoff": "主角反杀"}],
               eps=[{"ep": i, "synopsis": "执棋人"} for i in (1, 2, 3)])
    ck(any(i["code"] == "V2" for i in check_villains(weak2)), "L2 没赢过 → V2")

    few3 = mk([("执法长老", "【L1】x"), ("夺念死士", "【L2】y"), ("玄衡叟", "【L3】z"), ("执棋人", "【L4】w")],
              beats=[{"setup": "死士", "payoff": "主角被重创"}],
              eps=[{"ep": 1, "synopsis": "执棋人"}, {"ep": 2, "synopsis": "无事"}])
    ck(any(i["code"] == "V3" for i in check_villains(few3)), "L4 只出现 2 集 → V3")

    same = mk([("执法长老", "【L1】x"), ("夺念死士", "【L2】y"), ("玄衡叟", "【L3】z"), ("玄衡叟", "【L4】w")],
              beats=[{"setup": "死士", "payoff": "主角被重创"}],
              eps=[{"ep": i, "synopsis": "玄衡叟"} for i in (1, 2, 3)])
    ck(any(i["code"] == "V4" for i in check_villains(same)), "L3 与 L4 同一人 → V4")

    old = {"characters": [{"id": "C01", "name": "平安", "role": "主角"}], "episodes": [], "beats": []}
    old_iss = check_villains(old)
    ck(len(old_iss) == 1 and old_iss[0]["code"] == "V0", "旧大纲只报一条 V0",
       str([i["code"] for i in old_iss]))
    ck(check_villains(None)[0]["code"] == "V0", "坏输入报 V0")
    ck(ROLE_RE.match("【L2】x") and ROLE_RE.match("[L4] y") and not ROLE_RE.match("【L5】z"),
       "前缀解析（全角/半角，只认 L1~L4）")

    print("\n四层反派自测：%d 项通过，%d 项失败" % (passed, len(fails)))
    for f in fails:
        print("  FAIL " + f)
    return 0 if not fails else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run")
    ap.add_argument("--outline")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()

    if a.selftest:
        sys.exit(_selftest())

    p = a.outline or (os.path.join(a.run, "outline", "outline.json") if a.run else None)
    if not p or not os.path.exists(p):
        ap.error("需要 --run 或 --outline，且文件存在")
    iss = check_villains(_load(p))
    if a.json:
        print(json.dumps(iss, ensure_ascii=False, indent=2))
        return
    mark = {"error": "✗", "warn": "△", "info": "ℹ"}
    for i in iss:
        print("%s %s %s" % (mark.get(i["level"], "?"), i["code"], i["msg"]))
    w = len([i for i in iss if i["level"] == "warn"])
    e = len([i for i in iss if i["level"] == "error"])
    print("\n结果：%d error / %d warn" % (e, w))
    sys.exit(0 if e == 0 else 1)


if __name__ == "__main__":
    main()
