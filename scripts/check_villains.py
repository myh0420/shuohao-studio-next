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
# 失利词：必须收「主角真的吃亏」的说法。首版只有「断了/废了」，
# 实测 B02 写的是「肋骨断裂，右手废」，两个都没匹配上 → 误报 V2。宁可多收几个同义词。
#
# 2026-12-19 按题材补全：原表 22 个词几乎全是武侠玄幻口径（吐血/断骨/压在），
# 现代题材最典型的损失一个都不在表里——「公司破产」「被开除」「当众退婚」
# 会被判成「中反派没赢过」，属于误报。分三组按题材收，命中任一组即算。
LOSS_WORDS_ACTION = ("重创", "重挫", "重伤", "受伤", "断裂", "断了", "断骨", "废", "吐血",
                     "失手", "落败", "败退", "夺走", "被夺", "落入", "被俘", "压制",
                     "击退", "失去", "吃瘪", "吃亏", "压在", "按倒", "击倒", "打翻")
LOSS_WORDS_MODERN = ("破产", "破产清算", "被开除", "开除", "解雇", "失业", "退婚", "被退婚",
                     "身败名裂", "被封杀", "封杀", "败诉", "断供", "欠债", "负债",
                     "查封", "被查封", "冻结", "被冻结", "流拍", "撤资", "股价崩",
                     "失去工作", "被夺权", "夺权", "被免职", "免职")
LOSS_WORDS_SETBACK = ("计划落空", "落空", "泡汤", "泡了汤", "功亏一篑", "满盘皆输",
                      "溃败", "覆灭", "失利", "失守", "全线崩", "赔光", "输掉", "输了")
LOSS_WORDS = LOSS_WORDS_ACTION + LOSS_WORDS_MODERN + LOSS_WORDS_SETBACK

# ── 按题材取词（2026-12-19）──────────────────────────────────────────────
# 武侠的「吐血断骨」和都市的「破产被开除」不是同一套判据：只用全集，
# 仙侠剧本里写「被免职」也会算中反派赢（松但不错）；只用单组会漏判。
# 所以分三组，题材到词组由 webapp/config.json 的 villain_loss 段决定，
# 配置读不到 / 写错组名 → 一律退回全集，绝不因为配置缺失而漏判。
LOSS_SETS = {
    "action": LOSS_WORDS_ACTION,
    "modern": LOSS_WORDS_MODERN,
    "setback": LOSS_WORDS_SETBACK,
}
DEFAULT_LOSS_SETS = ("action", "modern", "setback")
# 内置的题材规则。config.json 被 .gitignore 排除（里面有 key），新环境里没有
# villain_loss 段——所以默认规则必须写进代码，配置只负责覆盖，不能是唯一来源。
DEFAULT_GENRE_RULES = (
    {"match": ("仙", "玄", "修", "武", "江湖", "古装", "奇幻", "末世", "宫斗"),
     "sets": ("action", "setback")},
    {"match": ("都市", "现代", "商战", "职场", "校园", "婚恋", "娱乐圈", "医", "家族"),
     "sets": ("modern", "action", "setback")},
    {"match": ("悬疑", "刑侦", "犯罪", "谍", "惊悚"),
     "sets": ("action", "modern", "setback")},
)
# 别名里不能当标识的泛称（「老者」保留：实测 L4 叫「无姓老者」，正文写「灰袍老者」）
_STOP_ALIAS = {"弟子", "长老", "掌门", "宗主", "众人", "反派", "少年", "少女"}
TIER_CN = {"1": "L1 每集级小反派", "2": "L2 中反派", "3": "L3 大反派", "4": "L4 隐藏反派"}
L4_MIN_CLUES = 3


# 暗示型伏笔天然不点名（实测 LLM 写的是「影子中隐含第二人轮廓」）。这些词只能算线索，
# 不能算实名命中——所以纯代称命中最高只给 info，不替人下结论。
HINT_WORDS = ("第二人", "影子", "阴影", "轮廓", "身影")


def _episodes_hinting(outline):
    """梗概里出现强暗示词（疑似 L4 痕迹、但没点名）的集号。"""
    eps = set()
    for ep in (outline or {}).get("episodes") or []:
        txt = "%s %s %s" % (ep.get("synopsis") or "", ep.get("hook") or "",
                            ep.get("suspense") or "")
        if any(h in txt for h in HINT_WORDS):
            eps.add(ep.get("ep"))
    return eps


def _l4_min(outline):
    """短剧只有 2~3 集时，「≥3 集」等于要求每集都有痕迹——这是合理的，不是苛刻。
    取 min(3, 集数)：3 集剧要求 3 处，10 集剧也只要求 3 处。"""
    n = len((outline or {}).get("episodes") or [])
    return min(L4_MIN_CLUES, n) if n else L4_MIN_CLUES


def _load(p):
    try:
        return json.loads(open(p, encoding="utf-8").read())
    except Exception:
        return None


_VCACHE = {"done": False, "cfg": {}}


def villain_cfg():
    """读 webapp/config.json 的 villain_loss 段（缓存一次）。"""
    if _VCACHE["done"]:
        return _VCACHE["cfg"]
    cfg = {}
    try:
        p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "webapp", "config.json")
        cfg = json.loads(open(p, encoding="utf-8").read()).get("villain_loss") or {}
    except Exception:
        cfg = {}
    _VCACHE["cfg"] = cfg if isinstance(cfg, dict) else {}
    _VCACHE["done"] = True
    return _VCACHE["cfg"]


def loss_words_for(genre=None, cfg=None):
    """按题材挑损失词。

    命中 genre_rules 里第一条（match 任一子串出现在 genre 里）就用它的 sets；
    否则用 default_sets。配置缺失、sets 全是未知组名、extra_words 也为空时，
    退回全集 LOSS_WORDS——宁可判松，不能让检查器因为配置问题变成瞎的。
    """
    c = cfg if isinstance(cfg, dict) else villain_cfg()
    g = str(genre or "")
    sets = None
    for rule in (c.get("genre_rules") or DEFAULT_GENRE_RULES):
        if not isinstance(rule, dict):
            continue
        if any(str(m) and str(m) in g for m in (rule.get("match") or [])):
            sets = rule.get("sets")
            break
    if not sets:
        sets = c.get("default_sets") or DEFAULT_LOSS_SETS
    words = []
    for name in sets:
        words.extend(LOSS_SETS.get(name) or ())
    words.extend(str(w).strip() for w in (c.get("extra_words") or []) if str(w).strip())
    return tuple(words) or LOSS_WORDS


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


def _aliases(name):
    """角色的可匹配称呼。全名之外补一个两字尾名：
    实测 L4 叫「无姓老者」，正文写「灰袍老者」，只按全名统计会得到 0 集 → 误报 V3。"""
    name = str(name or "").strip()
    out = {name} if name else set()
    if len(name) >= 4:
        tail = name[-2:]
        if tail not in _STOP_ALIAS:
            out.add(tail)
    return {x for x in out if len(x) >= 2}


def _episodes_mentioning(outline, name):
    """梗概里提到该角色的集号集合（伏笔计数用）。"""
    eps = set()
    alias = _aliases(name)
    if not alias:
        return eps
    for ep in (outline or {}).get("episodes") or []:
        epno = ep.get("ep")
        for key in ("synopsis", "hook", "suspense"):
            txt = str(ep.get(key) or "")
            if any(a in txt for a in alias):
                eps.add(epno)
                break
    return eps


def _l2_win_evidence(outline, name, loss_words=None):
    """beats 里同时出现 L2 称呼与「失利词」的条目。"""
    hits = []
    words = loss_words or LOSS_WORDS
    alias = _aliases(name)
    if not alias:
        return hits
    for b in (outline or {}).get("beats") or []:
        txt = "%s %s" % (b.get("setup") or "", b.get("payoff") or "")
        if any(a in txt for a in alias) and any(w in txt for w in words):
            hits.append(b.get("id") or b.get("episode"))
    return hits


def check_villains(outline, loss_words=None):
    """返回 issues：{level, code, msg}。level ∈ error/warn/info。

    loss_words 不传就按大纲 params.genre 从 config 的 villain_loss 段取；
    取不到用全集。所以同一份大纲「仙侠」和「都市」的 V2 判据可以不同。
    """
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
    _words = loss_words or loss_words_for(((outline or {}).get("params") or {}).get("genre"))
    for v in vs["2"]:
        ev = _l2_win_evidence(outline, v["name"], _words)
        if not ev:
            add("warn", "V2", "%s（%s）在 beats 里没有「赢过主角」的记录："
                              "中反派一次都不赢，所谓威胁只是台词说的" % (v["name"], v["id"]))

    # V3 L4 伏笔数。分两档：
    #   实名命中 ≥ need          → 不报
    #   实名不足但「实名+代称」够 → info（替人判断会假阴，必须人工确认代称指谁）
    #   连代称都不够            → warn（真缺）
    need = _l4_min(outline)
    hint = _episodes_hinting(outline)
    for v in vs["4"]:
        named = _episodes_mentioning(outline, v["name"])
        eff = named | hint
        if len(named) >= need:
            continue
        if len(eff) >= need:
            add("info", "V3", "%s（%s）实名只命中 %d 集，另有代称疑似指它（合计 %d 集）——"
                             "请人工确认这些痕迹确指它，否则揭开时观众回溯不到"
                % (v["name"], v["id"], len(named), len(eff)))
        else:
            add("warn", "V3", "%s（%s）只在 %d 集留下痕迹（需 ≥%d 集，含代称），"
                              "揭开时观众无法回溯，反转会显得硬凑"
                % (v["name"], v["id"], len(eff), need))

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

    # 实测回归：这两个误报是真实跑出来的，钉住防止再犯
    ck("老者" in _aliases("无姓老者"), "别名：无姓老者 → 老者",
       str(_aliases("无姓老者")))
    ck(not any(a in _aliases("执法长老") for a in ("长老",)), "泛称不当别名",
       str(_aliases("执法长老")))
    re_out = {"characters": [{"id": "C04", "name": "裴照", "role": "【L2】敌宗天才"},
                             {"id": "C05", "name": "无姓老者", "role": "【L4】幕后"}],
              "beats": [{"id": "B02", "setup": "裴照突袭", "payoff": "沈砚肋骨断裂，右手废"}],
              "episodes": [{"ep": 1, "synopsis": "碑前有个灰袍老者讨水"},
                           {"ep": 2, "synopsis": "灰袍老者夜访柴房"},
                           {"ep": 3, "synopsis": "老者现身"}]}
    re_iss = check_villains(re_out)
    ck(not any(i["code"] == "V2" for i in re_iss), "「断裂/废」算失利证据",
       str([i["msg"][:40] for i in re_iss]))
    ck(not any(i["code"] == "V3" for i in re_iss), "「灰袍老者」算 L4 伏笔",
       str([i["msg"][:40] for i in re_iss]))

    # 现代题材口径：原词表全是武侠玄幻口径（吐血/断骨/压在），
    # 都市商战的「破产 / 被开除」会被判成「中反派没赢过」——真实误报，钉住。
    modern = {"characters": [{"id": "C01", "name": "陆沉", "role": "主角"},
                             {"id": "C04", "name": "裴正", "role": "【L2】竞对集团董事长"},
                             {"id": "C05", "name": "老K", "role": "【L4】幕后"}],
              "beats": [{"id": "B03", "setup": "裴正截走最后一笔投资",
                         "payoff": "陆沉公司破产，被董事会开除"}],
              "episodes": [{"ep": 1, "synopsis": "老K的影子"}, {"ep": 2, "synopsis": "老K的传言"},
                           {"ep": 3, "synopsis": "老K现身"}]}
    m_iss = check_villains(modern)
    ck(not any(i["code"] == "V2" for i in m_iss), "「破产/开除」算现代题材失利证据",
       str([i["msg"][:40] for i in m_iss]))

    # 按题材取词：同一句「破产」，仙侠不算损失、都市算。
    # cfg={} 模拟新克隆环境（config.json 被 gitignore，没这段配置），必须仍分题材。
    ck("破产" not in loss_words_for("仙侠古风", cfg={}), "仙侠词表不含都市损失词")
    ck("破产" in loss_words_for("都市商战", cfg={}), "都市词表含破产")
    ck(len(loss_words_for("", cfg={})) == len(LOSS_WORDS), "题材未知 → 退回全集")
    ck(len(loss_words_for("都市", cfg={"genre_rules": [{"match": ["都市"], "sets": ["无此组"]}]}))
       == len(LOSS_WORDS), "组名写错 → 退回全集（不能变成零个词）")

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
