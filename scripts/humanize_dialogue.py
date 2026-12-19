# -*- coding: utf-8 -*-
"""台词「去 AI 味」检测（2026-12-19，借 blader/humanizer 的写作痕迹清单）

② 的台词由 LLM 产出，观众对 AI 腔极其敏感，但项目此前没有任何一道工序管这件事。
本脚本对 script.json 的台词做**确定性**检测，只报问题、不改原稿：

  H1 句长齐整   同集台词句长标准差 < 2.5 → 读起来像排比，不像人在说话
  H2 同头排比   连续 ≥3 句用同样的两字开头（「我…我…我…」）
  H3 万能过渡   「于是/然后/接着/随后/此时/与此同时」密度 > 0.15
  H4 AI 高频词   「不禁/缓缓/微微/似乎/仿佛/竟然/顿时/一丝/一抹…」密度 > 0.10
  H5 重复句     同一句台词出现 ≥2 次（跨集去重后仍重复）
  H6 说破潜台词  台词里「因为…所以/我知道你…」密度 > 0.20（把该演的说出来了）

`--rewrite` 会调一次 LLM 生成改写建议，写到 humanized.json，**不覆盖 script.json**，
人工确认后再回灌。默认只检测。

用法：
  python scripts/humanize_dialogue.py --run output/run-xxx
  python scripts/humanize_dialogue.py --script <script.json> [--rewrite] [--out <file>]
  python scripts/humanize_dialogue.py --selftest
"""
import argparse
import json
import os
import re
import statistics
import sys

AI_WORDS = ("不禁", "不由得", "缓缓", "微微", "似乎", "仿佛", "竟然", "顿时",
            "瞬间", "一丝", "一抹", "轻轻地", "淡淡地", "若有所思", "意味深长")
TRANSITIONS = ("于是", "然后", "接着", "随后", "此时", "与此同时", "而后", "紧接着")
EXPLAIN_PAT = re.compile(r"(因为|所以|我知道你|你以为你|其实你)")
STD_MIN = 2.5
TRANS_DENSITY_MAX = 0.15
AI_DENSITY_MAX = 0.10
EXPLAIN_DENSITY_MAX = 0.20
PARALLEL_RUN = 3
_BLANK = re.compile(r"\s+")


def _nz(s):
    return len(_BLANK.sub("", str(s or "")))


def _lines_of(script):
    """抽出台词：{ep, sceneId, speaker, line}。三种节拍形态都认。"""
    out = []
    for ep in (script or {}).get("episodes") or []:
        for sc in ep.get("scenes") or []:
            for b in sc.get("flow") or []:
                if not isinstance(b, dict):
                    continue
                ln = b.get("line")
                if isinstance(ln, str) and ln.strip():
                    out.append({"ep": ep.get("ep"), "sceneId": sc.get("sceneId"),
                                "speaker": b.get("speaker"), "line": ln.strip()})
                d = b.get("dlg")
                if isinstance(d, dict):
                    for spk, v in d.items():
                        if str(v or "").strip():
                            out.append({"ep": ep.get("ep"), "sceneId": sc.get("sceneId"),
                                        "speaker": spk, "line": str(v).strip()})
    return out


def _dens(words, text):
    n = _nz(text)
    if not n:
        return 0.0
    hit = sum(text.count(w) for w in words)
    return hit / float(n)


def _words_ratio(words, lines):
    """按「句」算占比：多少比例的台词里出现该类词。
    不用字数密度——短台词里 5 个过渡词除以 40 字只有 0.12，会漏判；按句算 5/6 一眼就是过度使用。"""
    if not lines:
        return 0.0
    return sum(1 for x in lines if any(w in x["line"] for w in words)) / float(len(lines))


def _explain_ratio(lines):
    if not lines:
        return 0.0
    return sum(1 for x in lines if EXPLAIN_PAT.search(x["line"])) / float(len(lines))


def analyze(script):
    """返回 {summary:{score,level,...}, issues:[{rule,ep,sceneId,speaker,line,detail}]}"""
    lines = _lines_of(script)
    issues = []
    if not lines:
        return {"summary": {"score": 0.0, "level": "⛔", "lines": 0,
                            "reason": "没有可检测的台词"}, "issues": []}

    # H1 句长齐整（按集算标准差，再取均值）
    stds = []
    by_ep = {}
    for x in lines:
        by_ep.setdefault(x["ep"], []).append(_nz(x["line"]))
    for ep, lens in by_ep.items():
        if len(lens) >= 4:
            sd = statistics.pstdev(lens)
            stds.append(sd)
            if sd < STD_MIN:
                issues.append({"rule": "H1", "ep": ep, "detail":
                               "台词句长标准差 %.2f < %.1f（句句差不多长，像排比）" % (sd, STD_MIN)})
    score = 10.0
    if stds and min(stds) < STD_MIN:
        score -= 2

    # H2 同头排比
    run, prev_head = 0, None
    for i, x in enumerate(lines):
        head = x["line"][:2]
        run = run + 1 if head == prev_head else 1
        prev_head = head
        if run == PARALLEL_RUN:
            issues.append({"rule": "H2", "ep": x["ep"], "sceneId": x["sceneId"],
                           "line": x["line"], "detail":
                           "连续 %d 句以「%s」开头（排比堆叠，台词会显得假）" % (run, head)})
            score -= 1
            break

    # H3/H4/H6 按「命中句占比」算（比字数密度稳，短台词不会被稀释）
    d_trans = _words_ratio(TRANSITIONS, lines)
    d_ai = _words_ratio(AI_WORDS, lines)
    d_exp = _explain_ratio(lines)
    if d_trans > TRANS_DENSITY_MAX:
        issues.append({"rule": "H3", "detail":
                       "%.0f%% 的台词带万能过渡词（于是/然后/接着/随后）> %.0f%%，最像 AI 的痕迹"
                       % (d_trans * 100, TRANS_DENSITY_MAX * 100)})
        score -= 2
    if d_ai > AI_DENSITY_MAX:
        hits = [w for w in AI_WORDS if any(w in x["line"] for x in lines)]
        issues.append({"rule": "H4", "detail":
                       "%.0f%% 的台词带 AI 高频词 > %.0f%%，命中：%s"
                       % (d_ai * 100, AI_DENSITY_MAX * 100, "、".join(hits[:8]))})
        score -= 2
    if d_exp > EXPLAIN_DENSITY_MAX:
        issues.append({"rule": "H6", "detail":
                       "%.0f%% 的台词在说破潜台词 > %.0f%%（该演的用嘴说出来了）"
                       % (d_exp * 100, EXPLAIN_DENSITY_MAX * 100)})
        score -= 1

    # H5 重复句
    seen = {}
    for x in lines:
        key = re.sub(r"[\s，。！？、；：\"「」『』…—]+", "", x["line"])
        if len(key) < 6:
            continue
        if key in seen:
            issues.append({"rule": "H5", "ep": x["ep"], "sceneId": x["sceneId"],
                           "line": x["line"], "detail":
                           "与第 %s 集台词完全重复（原样复用，观众会听出来）" % seen[key]})
            score -= 0.5
        else:
            seen[key] = x["ep"]

    score = max(0.0, min(10.0, score))
    level = "ℹ️" if score >= 8 else ("⚠️" if score >= 5 else "⛔")
    return {"summary": {"score": round(score, 2), "level": level, "lines": len(lines),
                        "chars": sum(_nz(x["line"]) for x in lines),
                        "stdMean": round(sum(stds) / len(stds), 2) if stds else None,
                        "transRatio": round(d_trans, 3), "aiRatio": round(d_ai, 3),
                        "explainRatio": round(d_exp, 3)},
            "issues": issues}


# ── 可选改写建议（不覆盖原稿） ────────────────────────
def build_rewrite_prompt(lines, max_lines=30):
    src = "\n".join("%d. [%s] %s" % (i + 1, x.get("speaker") or "-", x["line"])
                    for i, x in enumerate(lines[:max_lines]))
    return ("下面是一段短剧台词。请只改写「有明显 AI 腔」的句子：句长过于齐整、"
            "连续同头排比、滥用于是/然后/不禁/缓缓/竟然、把潜台词直接说破。\n"
            "硬要求：保留原意与信息量、保留说话人、每句不超过 35 字、不加解释性旁白、"
            "口语化但符合古装语境。\n"
            "输出严格 JSON 数组：[{\"i\": 序号, \"new\": \"改写后的台词\"}]，没问题的句子不要输出。\n\n"
            "台词：\n%s" % src)


def _selftest():
    passed, fails = 0, []

    def ck(cond, label, detail=""):
        nonlocal passed
        if cond:
            passed += 1
        else:
            fails.append(label + (" " + detail if detail else ""))

    def mk(lines, ep=1):
        flow = [{"speaker": "C01", "line": x} for x in lines]
        return {"episodes": [{"ep": ep, "scenes": [{"sceneId": "S01", "characters": ["C01"],
                                                    "flow": flow}]}]}

    # 正常台词：长短错落、无 AI 词
    ok = mk(["你来了。", "嗯。", "外面雨大，先进来把湿衣服换了，别站在门口吹风。",
             "不用，我说两句就走。", "那你路上小心，巷口那段没灯。"])
    r = analyze(ok)
    ck(r["summary"]["level"] == "ℹ️", "自然台词判清爽", r["summary"]["level"])
    ck(r["summary"]["lines"] == 5, "台词条数正确", str(r["summary"]["lines"]))

    # 齐整 + AI 词 + 过渡词
    bad = mk(["我不禁想起从前。", "然后我缓缓转身。", "接着我似乎看见了光。",
              "于是我微微抬头。", "随后我不由得笑了。", "此时我竟然想哭。"])
    r2 = analyze(bad)
    ck(r2["summary"]["score"] < 6, "AI 腔明显 → 低分", str(r2["summary"]["score"]))
    rules = {i["rule"] for i in r2["issues"]}
    ck("H4" in rules, "抓到 AI 高频词")
    ck("H3" in rules, "抓到万能过渡词")
    ck("H1" in rules, "抓到句长齐整")

    # 同头排比
    par = mk(["我知道你在想什么。", "我知道你不会信。", "我知道你恨我。", "我知道。"])
    r3 = analyze(par)
    ck(any(i["rule"] == "H2" for i in r3["issues"]), "抓到连续同头排比")

    # 重复句
    dup = mk(["退后，衡律非人力可驭。", "退后，衡律非人力可驭。"])
    r4 = analyze(dup)
    ck(any(i["rule"] == "H5" for i in r4["issues"]), "抓到重复台词")

    # 说破潜台词
    exp = mk(["我这样做是因为你从来不信我。", "所以我才一直瞒着你。", "因为你在，我才不敢说。"])
    r5 = analyze(exp)
    ck(any(i["rule"] == "H6" for i in r5["issues"]), "抓到说破潜台词")

    # 空剧本
    r6 = analyze({"episodes": []})
    ck(r6["summary"]["level"] == "⛔", "空剧本判 ⛔")

    # 兼容旧 dlg 结构
    old = {"episodes": [{"ep": 1, "scenes": [{"sceneId": "S01", "flow": [
        {"dlg": {"C01": "先走，别回头。"}}]}]}]}
    ck(analyze(old)["summary"]["lines"] == 1, "兼容旧 dlg 结构")

    # 改写 prompt 不泄漏内部字段
    p = build_rewrite_prompt([{"speaker": "C01", "line": "我不禁笑了。"}])
    ck("不禁" in p and "JSON" in p and "35 字" in p, "改写 prompt 含约束")

    print("\n去 AI 味自测：%d 项通过，%d 项失败" % (passed, len(fails)))
    for f in fails:
        print("  FAIL " + f)
    return 0 if not fails else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run")
    ap.add_argument("--script")
    ap.add_argument("--rewrite", action="store_true", help="生成改写建议（需 LLM，不覆盖原稿）")
    ap.add_argument("--out")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()

    if a.selftest:
        sys.exit(_selftest())

    sp = a.script or (os.path.join(a.run, "script", "script.json") if a.run else None)
    if not sp or not os.path.exists(sp):
        ap.error("需要 --run 或 --script，且文件存在")
    script = json.loads(open(sp, encoding="utf-8").read())
    rep = analyze(script)

    if a.rewrite:
        lines = _lines_of(script)
        hit_idx = [i for i, x in enumerate(lines)
                   if any(i2.get("line") == x["line"] for i2 in rep["issues"])]
        target = [lines[i] for i in hit_idx][:30] or lines[:30]
        if not target:
            print("没有需要改写的台词")
            return
        try:
            sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "webapp"))
            from creative import _call_agnes_text
            from llm import _llm_spec
        except Exception as e:
            print("无法加载 LLM（%s）；本步只做检测，不改写" % e)
            return
        spec = _llm_spec()
        if not spec:
            print("未配置对话模型，跳过改写")
            return
        cfg = {}
        raw = _call_agnes_text(build_rewrite_prompt(target), cfg, spec, max_tokens=2048) or ""
        rep["rewrite"] = {"promptLines": len(target), "raw": raw[:4000]}
        print("已生成改写建议（未写入 script.json）")

    out = a.out or (os.path.join(a.run, "script", "humanized.json") if a.run else None)
    if out:
        os.makedirs(os.path.dirname(out), exist_ok=True)
        open(out, "w", encoding="utf-8").write(json.dumps(rep, ensure_ascii=False, indent=2))
    if a.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return
    s = rep["summary"]
    print("去 AI 味：%s %.2f/10（%d 句 / %d 字）"
          % (s["level"], s["score"], s.get("lines", 0), s.get("chars", 0)))
    if s.get("stdMean") is not None:
        print("  句长标准差均值 %.2f（<%.1f 会显得齐整）｜过渡词 %.3f ｜AI 词 %.3f ｜说破 %.3f"
              % (s["stdMean"], STD_MIN, s.get("transDensity", 0),
                 s.get("aiDensity", 0), s.get("explainDensity", 0)))
    for i in rep["issues"][:12]:
        loc = "第%s集%s" % (i.get("ep"), (" " + i["sceneId"]) if i.get("sceneId") else "")
        print("  · [%s] %s %s" % (i["rule"], loc, i["detail"]))
        if i.get("line"):
            print("      「%s」" % i["line"])
    sys.exit(0 if s["level"] != "⛔" else 1)


if __name__ == "__main__":
    main()
