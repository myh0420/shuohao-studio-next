"""分镜提案（P31）：提交前把"这段稿会切成几句、每句多长、总共多久"算清楚。

为什么非要有它：面板上原来那份"预计时长"是前端拍的——CPS 表里 +18% 记 4.6 字/秒，
可真跑（edge-tts · 云希 · +18%）实测是 3.52 字/秒。同一段 26 字的稿，面板说 6.0s，
真跑 7.75s，差 23%。一个"预计"差两成，拿它排片子、卡时长就是被骗。

这里的口径：
  * 每句时长 = max(0.6, 字数 / cps)，句间留 gap —— 与 `talk_core.estimate_voice` 同一套
    算式（T2 的 stub 兜底就走那条路，两边必须一致，否则"提案"和"兜底"互相打脸）；
  * cps 优先用真跑量到的：本目录 voice.json（同音色同语速）> 历史缓存 > 按基线反推；
  * 量不到就写在 note 里，绝不把 5.6 字/秒这种乐观值当结论端上去。

提案是"只读估算"：不调 TTS、不渲染图板、不写任何产物。写盘只发生在两处——
T2 跑完把实测 cps 记进缓存（`record_cps`），T1 把这次确认过的提案存成 proposal.json。
"""

import json
import time
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parent.parent.parent
CACHE_FILE = ROOT / ".cache" / "cps_measured.json"
VERSION = 1

# 反推自 2026-12-21 的真跑：云希 +18%、26 字、7.392s 有效语音 = 3.517 字/秒。
# 没量过任何音色时才用它（并明确标注），量过之后一律用实测。
BASE_CPS = 2.98
MAX_CACHE_PER_KEY = 40


def _read_json(p, default=None):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return default


def rate_pct(rate):
    """'+18%' → 18.0；'auto'/空/认不出 → None（调用方决定退回什么）。"""
    s = str(rate or "").strip()
    if len(s) >= 2 and s[-1] == "%" and s[0] in "+-" and s[1:-1].isdigit():
        return float(s[1:-1]) * (1 if s[0] == "+" else -1)
    return None


def _key(engine, voice, rate):
    return "%s|%s|%s" % (engine, voice, rate)


def _cache():
    d = _read_json(CACHE_FILE, {}) or {}
    return d if isinstance(d, dict) else {}


def _measured(out_dir, voice, rate, engine):
    """本目录上次真跑的 cps——最可信的一份，因为音色/语速都验过是同一套。"""
    v = _read_json(Path(out_dir) / "voice.json")
    if not isinstance(v, dict) or not v.get("sentences"):
        return None
    if str(v.get("engine") or "") in ("", "stub", "stub-estimate"):
        return None
    if voice and v.get("voice") and str(v["voice"]) != voice:
        return None
    if rate and v.get("rate") and str(v["rate"]) != str(rate):
        return None
    sents = [s for s in (v.get("sentences") or []) if not s.get("silent")]
    chars = sum(int(s.get("chars") or 0) for s in sents)
    sec = sum(float(s.get("dur") or 0) for s in sents)
    if chars <= 0 or sec <= 0:
        return None
    return {"cps": round(chars / sec, 3), "chars": chars, "sec": round(sec, 3),
            "n": len(sents)}


def record_cps(out_dir, engine="edge-tts"):
    """T2 跑完把这次实测的 cps 记进缓存（按 音色|语速 归档，取中位数用）。

    返回写进去的那条记录的键（写失败返回 ""）。
    只记真 TTS：stub 的时长是算出来的，记进去等于自己给自己背书。
    """
    v = _read_json(Path(out_dir) / "voice.json")
    if not isinstance(v, dict) or not v.get("sentences"):
        return ""
    eng = str(v.get("engine") or "")
    if eng in ("", "stub", "stub-estimate"):
        return ""
    voice, rate = str(v.get("voice") or ""), str(v.get("rate") or "")
    if not voice:
        return ""
    m = _measured(out_dir, voice, rate, eng)
    if not m:
        return ""
    key = _key(eng or engine, voice, rate)
    doc = _cache()
    arr = doc.get(key)
    arr = arr if isinstance(arr, list) else []
    # 句级样本（字数, 时长）比一个 cps 有用得多：拟合要靠它，短句/长句才不会被一个
    # 常数一刀切（见 _fit 的注释）。
    pairs = [[int(x.get("chars") or 0), round(float(x.get("dur") or 0), 3)]
             for x in (v.get("sentences") or []) if not x.get("silent")]
    arr.append({"cps": m["cps"], "chars": m["chars"], "sec": m["sec"], "n": m["n"],
                "sents": pairs[-60:],
                "at": time.strftime("%Y-%m-%d %H:%M:%S")})
    doc[key] = arr[-MAX_CACHE_PER_KEY:]
    try:
        CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        CACHE_FILE.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        return ""
    return key


def _fit(samples):
    """dur = a + b·chars 的最小二乘拟合；样本太少或字数太挤就返回 None。

    为什么非得拟合：edge-tts 每句都有固定开销（起句留白 + 收尾），一句 8 字和一句
    24 字的"字/秒"能差四成。只用单一 cps 常数时，短句稿会被高估两成（实测提案
    18.2s / 真跑 14.1s，-22%），长句稿又会低估。稳定的是 b（每字多少秒），
    a 是每句的固定成本，两者都得有。
    """
    pts = [(float(c), float(d)) for c, d in samples if c and d]
    if len(pts) < 6:
        return None
    xs = [p[0] for p in pts]
    if max(xs) - min(xs) < 5:
        return None
    n = len(pts)
    sx = sum(x for x, _ in pts)
    sy = sum(y for _, y in pts)
    sxx = sum(x * x for x, _ in pts)
    sxy = sum(x * y for x, y in pts)
    den = n * sxx - sx * sx
    if den <= 0:
        return None
    b = (n * sxy - sx * sy) / den
    a = (sy - b * sx) / n
    if b <= 0:
        return None
    return {"a": round(max(0.0, a), 3), "b": round(b, 4), "n": n,
            "cps": round(1.0 / b, 2)}


def _samples_of(arr):
    out = []
    for e in arr or []:
        for x in (e.get("sents") or []):
            if isinstance(x, (list, tuple)) and len(x) == 2:
                out.append((x[0], x[1]))
    return out


def cps_choice(out_dir=None, params=None):
    """这次的预估模型，以及凭什么。

    四档：真跑拟合 > 本目录实测 > 历史中位数 > 基线反推。前两档才有资格叫"估得准"；
    后两档会在 note / warns 里说清，不让一个 5.6 字/秒的乐观值冒充结论。
    """
    p = params or {}
    engine = str(p.get("talk_engine") or "edge-tts")
    voice = str(p.get("talk_voice") or "zh-CN-YunxiNeural")
    rate = str(p.get("talk_rate") or "+18%")
    note_auto = ""
    if rate.lower() in ("auto", "baseline", "follow"):
        note_auto = "语速选了「跟随基线」，预估按 +18% 算；实际以基线里的 rate 为准"
        rate = "+18%"

    arr = _cache().get(_key(engine, voice, rate)) or []
    fit = _fit(_samples_of(arr))
    if fit:
        return {"kind": "linear", "a": fit["a"], "b": fit["b"], "cps": fit["cps"],
                "source": "fit", "rate": rate,
                "note": ("按历史 %d 次真跑共 %d 句拟合：每句约 %.2fs + 每字 %.3fs"
                         % (len(arr), fit["n"], fit["a"], fit["b"])),
                "samples": fit["n"], "auto_note": note_auto}

    if out_dir:
        m = _measured(out_dir, voice, rate, engine)
        if m:
            return {"kind": "cps", "cps": m["cps"], "source": "measured", "rate": rate,
                    "note": ("按本目录上次真跑量得 %.2f 字/秒（%d 句 / %d 字 / %.2fs 有效语音）"
                             % (m["cps"], m["n"], m["chars"], m["sec"])),
                    "samples": 1, "auto_note": note_auto}

    vals = [float(x.get("cps")) for x in arr if isinstance(x, dict) and x.get("cps")]
    if vals:
        med = round(median(vals), 3)
        return {"kind": "cps", "cps": med, "source": "cache", "rate": rate,
                "note": "按历史 %d 次真跑的中位数 %.2f 字/秒（这个音色/语速）" % (len(vals), med),
                "samples": len(vals), "auto_note": note_auto}

    pct = rate_pct(rate)
    cps = round(BASE_CPS * (1 + (pct or 0) / 100.0), 3)
    return {"kind": "cps", "cps": cps, "source": "base", "rate": rate,
            "note": ("这个音色/语速还没量过，按基线反推 %.2f 字/秒（真跑后会自动校准）" % cps),
            "samples": 0, "auto_note": note_auto}


def build(text, params=None, out_dir=None):
    """算一份提案。只读：不调 TTS、不写盘。

    返回的 sentences 就是 T1 会切出来的句子（同一个 `talk_core.split_sentences`），
    每句带字数、板型、预估时长与起止；total_sec 是预计成片时长。
    """
    import talk_core

    p = dict(params or {})
    raw = str(text or "")
    sents = talk_core.split_sentences(raw)
    ch = cps_choice(out_dir, p)
    cps = float(ch.get("cps") or BASE_CPS)
    if ch.get("kind") == "linear":
        a0, b0 = float(ch["a"]), float(ch["b"])

        def _dur_of(n):
            return max(0.6, round(a0 + b0 * n, 3))
    else:
        def _dur_of(n):
            return max(0.6, round(n / cps, 3))
    try:
        gap = float(p.get("talk_gap") if p.get("talk_gap") not in (None, "") else 0.18)
    except (TypeError, ValueError):
        gap = 0.18
    gap = max(0.0, gap)

    base = {"ok": True, "version": VERSION, "lane": "talk",
            "cps": cps, "cps_source": ch["source"], "cps_note": ch["note"],
            "model": ({"kind": "linear", "a": ch.get("a"), "b": ch.get("b")}
                      if ch.get("kind") == "linear" else {"kind": "cps", "cps": cps}),
            "cps_samples": ch.get("samples") or 0, "rate": ch.get("rate") or "",
            "gap": gap, "chars": 0, "count": 0, "total_sec": 0.0, "est_shots": 0,
            "sentences": [], "warns": [], "out_dir": str(out_dir or "")}
    if not sents:
        base.update({"ok": False, "error": "口播稿为空：一行可用句子都没有"})
        return base

    rows, cursor = [], 0.0
    for i, s in enumerate(sents, start=1):
        n = talk_core._plain_len(s)
        dur = _dur_of(n)
        rows.append({"i": i, "text": s, "chars": n,
                     "type": talk_core.classify_prop(s, i - 1),
                     "est_sec": dur, "est_start": round(cursor, 3)})
        cursor = round(cursor + dur + gap, 3)
    total = round(rows[-1]["est_start"] + rows[-1]["est_sec"], 3)
    chars_sum = sum(r["chars"] for r in rows)
    # 线性模型下 1/b 只是"边际字速"，拿它当 cps 显示会让人以为一句 20 字只要 2.8s。
    # 这里换成"整段有效字/秒"，和界面上的时长对得上。
    if ch.get("kind") == "linear":
        spoken = total - gap * (len(rows) - 1)
        cps = round(chars_sum / spoken, 2) if spoken > 0 else cps
    base.update({"sentences": rows, "count": len(rows),
                 "chars": chars_sum, "total_sec": total})

    # 预计几块图板：和 T3 用同一套 plan_shots（估不准也不该另发明一套口径）
    try:
        voice = talk_core.estimate_voice([r["text"] for r in rows], voice=str(
            p.get("talk_voice") or "zh-CN-YunxiNeural"), cps=cps, gap=gap,
            rate=str(ch.get("rate") or ""))
        plan = talk_core.plan_shots(
            voice, style=str(p.get("talk_style") or "mystery-dossier"),
            ar=str(p.get("aspect_ratio") or "16:9"),
            min_shot=float(p.get("talk_min_shot") or 4.5),
            max_shot=float(p.get("talk_max_shot") or 12.0))
        base["est_shots"] = len(plan.get("shots") or [])
    except Exception as e:
        base["warns"].append("预计图板数算不出来：%s" % e)

    if ch.get("auto_note"):
        base["warns"].append(ch["auto_note"])
    if ch["source"] == "base":
        base["warns"].append("这个音色/语速还没量过：预估可能偏乐观（实测 +18% 云希约 3.5 字/秒）")
    if total < 3:
        base["warns"].append("整片预计不到 3 秒：钩子还没立住就结束了")
    short = [r for r in rows if r["chars"] <= 4]
    if short:
        base["warns"].append("%d 句不到 5 个字（第 %s 句），图板上会显得空"
                             % (len(short), ",".join(str(r["i"]) for r in short[:6])))
    long = [r for r in rows if r["chars"] > 40]
    if long:
        base["warns"].append("%d 句超过 40 字（第 %s 句），一镜读不完"
                             % (len(long), ",".join(str(r["i"]) for r in long[:6])))
    return base


def _warn(ctx, msg):
    """往 ctx.warnings 里加一句。

    别写 `_warn(ctx, ...)`：空列表是假值，
    `[] or []` 得到的是一个新的空表，那句话就丢进虚空了——单测就是这么抓到的。
    """
    try:
        arr = getattr(ctx, "warnings", None)
        if arr is not None:
            arr.append(msg)
    except Exception:
        pass


def record(ctx, doc=None):
    """把这次确认过的提案落到 output_dir/proposal.json（T1 调用）。

    写入的是一份"当时的结论"，不和今天的 cps 缓存联动——详情页要拿它和真跑对比，
    事后校准把历史改掉，等于篡改记录。
    """
    import talk_core

    cfg = getattr(ctx, "cfg", None) or {}
    raw = cfg.get("talk_proposal")
    if not raw:
        return None
    try:
        doc = json.loads(raw) if isinstance(raw, str) else dict(raw or {})
    except Exception as e:
        _warn(ctx, "T1 口播稿: 提案解析失败（%s），按原稿照跑" % e)
        return None
    if not isinstance(doc, dict) or not doc.get("sentences"):
        _warn(ctx, "T1 口播稿: 提案里没有句子，按原稿照跑")
        return None
    # 提案的稿和真正要跑的稿必须对得上；对不上就说明白，别让详情页拿旧提案去"验真"
    actual = talk_core.split_sentences(str(getattr(ctx, "text", "") or ""))
    prop_sents = [str((s or {}).get("text") or "") for s in (doc.get("sentences") or [])]
    out = {"version": VERSION,
           "est_total_sec": doc.get("total_sec"),
           "est_count": doc.get("count") or len(prop_sents),
           "chars": doc.get("chars"),
           "cps": doc.get("cps"), "cps_source": doc.get("cps_source"),
           "model": doc.get("model"),
           "cps_note": doc.get("cps_note"), "rate": doc.get("rate"), "gap": doc.get("gap"),
           "sentences": [{"i": s.get("i"), "text": s.get("text"), "chars": s.get("chars"),
                          "est_sec": s.get("est_sec"), "type": s.get("type")}
                         for s in (doc.get("sentences") or [])],
           "actual_count": len(actual),
           "text_matches": prop_sents == actual,
           "recorded_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    try:
        p = Path(ctx.output_path) / "proposal.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception as e:
        _warn(ctx, "T1 口播稿: 提案没写进目录（%s）" % e)
        return None
    if not out["text_matches"]:
        _warn(ctx, 
            "T1 口播稿: 提案里的稿和这次提交的不一致（提案 %d 句 / 这次 %d 句），"
            "按这次的稿跑；详情页的提案对比只作参考" % (out["est_count"], out["actual_count"]))
    return out


def verify(out_dir):
    """详情页用：提案估了多少、真跑多少、差几成。没提案就直说"没记"。"""
    d = Path(out_dir or "")
    prop = _read_json(d / "proposal.json")
    voice = _read_json(d / "voice.json")
    if not isinstance(prop, dict):
        return {"has": False, "text": "这条没记提案（P31 之前跑的任务都没有）"}
    est = prop.get("est_total_sec")
    act = (voice or {}).get("total_sec") if isinstance(voice, dict) else None
    out = {"has": True, "est_total_sec": est, "actual_total_sec": act,
           "est_count": prop.get("est_count"), "actual_count": prop.get("actual_count"),
           "cps": prop.get("cps"), "cps_source": prop.get("cps_source"),
           "cps_note": prop.get("cps_note"), "recorded_at": prop.get("recorded_at"),
           "text_matches": prop.get("text_matches")}
    if not est or act is None:
        out["text"] = "提案估 %.1fs，但还没有 voice.json 可对（T2 没跑完）" % float(est or 0)
        out["level"] = "unknown"
        return out
    est, act = float(est), float(act)
    diff = act - est
    pct = (diff / est * 100.0) if est else 0.0
    out.update({"diff_sec": round(diff, 3), "diff_pct": round(pct, 1),
                "level": "ok" if abs(pct) <= 10 else "warn"})
    txt = "提案 %.1fs → 实际 %.1fs（%+.1f%%）" % (est, act, pct)
    if prop.get("est_count") and prop.get("actual_count") \
            and int(prop["est_count"]) != int(prop["actual_count"]):
        txt += "；句数也对不上（提案 %s 句 / 实际 %s 句）" % (prop["est_count"], prop["actual_count"])
    if abs(pct) > 10:
        txt += "：超 10%，预估口径该校准了"
    out["text"] = txt
    return out
