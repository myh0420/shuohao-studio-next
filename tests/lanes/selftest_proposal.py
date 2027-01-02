"""P31：分镜提案（lanes/proposal.py + /api/lanes/proposal + T1 落盘）单测。

不 mock 关键环节：
- 估算模型走真函数，四档来源（拟合 / 本目录实测 / 缓存中位数 / 基线反推）各造一份真数据；
- `record()/verify()` 走真文件读写，提案与真跑的差值是拿 output/_tests/p31/e2e4 的
  真产物算的（那条任务是 edge-tts 真跑出来的）；
- 服务端只验白名单和路由表，不启服务。

跑法：
    PYTHONPATH=<root>\webapp;<root>\scripts <项目 python> tests\lanes\selftest_proposal.py
"""
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of  # noqa: E402  P185：talk.py 已拆成 9 个模块

from _fixtures import need  # noqa: E402  P192：缺历史产物夹具就 SKIP，不当失败
need("output/_tests/p31/e2e4", why='proposal 读 p31 端到端产物')
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "scripts"))

from lanes import proposal as P        # noqa: E402
import talk_core                        # noqa: E402

OUT = ROOT / "output" / "_tests" / "p31"
OUT.mkdir(parents=True, exist_ok=True)
REAL = OUT / "e2e4"

_ok = 0
_bad = []
_cases = []


def check(label, cond, detail=""):
    global _ok
    if cond:
        _ok += 1
        print("  ok   %s" % label)
    else:
        _bad.append(label)
        print("  FAIL %s %s" % (label, detail))


def rec(name, **kw):
    _cases.append(dict(name=name, **kw))


class Ctx:
    """`proposal.record()` 真正用到的那几样。"""

    def __init__(self, out, cfg, text=""):
        self.output_path = Path(out)
        self.cfg = dict(cfg)
        self.text = text
        self.warnings = []


def voice_doc(chars, durs, engine="edge-tts", voice="zh-CN-YunxiNeural", rate="+18%"):
    sents, cursor = [], 0.0
    for i, (c, d) in enumerate(zip(chars, durs), start=1):
        sents.append({"i": i, "text": "句%d" % i, "chars": c, "file": "",
                      "start": round(cursor, 3), "dur": d, "end": round(cursor + d, 3),
                      "gap_before": 0.18 if i > 1 else 0.0, "silent": False})
        cursor += d + 0.18
    return {"version": 1, "engine": engine, "voice": voice, "rate": rate,
            "cps": round(sum(chars) / sum(durs), 3) if sum(durs) else 0,
            "gap": 0.18, "total_sec": round(cursor + 0.18 - 0.18, 3), "sentences": sents}


def write_json(p, doc):
    Path(p).parent.mkdir(parents=True, exist_ok=True)
    Path(p).write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")


def main():
    t0 = time.time()
    tmp = Path(tempfile.mkdtemp(prefix="p31_cache_"))
    real_cache = P.CACHE_FILE
    P.CACHE_FILE = tmp / "cps.json"          # 别动真缓存：测试要造极端样本
    try:
        # ── 1. 语速解析 ──
        check("rate_pct('+18%') == 18", P.rate_pct("+18%") == 18.0)
        check("rate_pct('-10%') == -10", P.rate_pct("-10%") == -10.0)
        check("rate_pct('auto') 认不出 → None", P.rate_pct("auto") is None)
        check("rate_pct('') 认不出 → None", P.rate_pct("") is None)

        text = "第一条，镜头先说要紧。\n第二条，节奏别拖泥。\n第三条，末尾留个钩子。"
        sents = talk_core.split_sentences(text)

        # ── 2. 基线档（什么都没量过）──
        d0 = P.build(text, {"talk_rate": "+18%"}, None)
        check("切句与 T1 同口径", [s["text"] for s in d0["sentences"]] == sents)
        check("没有样本时用基线反推（记明来源）", d0["cps_source"] == "base", d0["cps_source"])
        check("基线 cps = 2.98 × 1.18", abs(d0["cps"] - 3.516) < 0.01, d0["cps"])
        check("没量过就明说可能偏乐观", any("没量过" in w for w in d0["warns"]), d0["warns"])
        check("总时长 = 各句时长 + 句间 gap",
              abs(d0["total_sec"] - (sum(s["est_sec"] for s in d0["sentences"])
                                     + 0.18 * (len(sents) - 1))) < 0.02, d0["total_sec"])
        check("每句都带板型（第 1 句必是钩子）",
              d0["sentences"][0]["type"] == "hook" and all(s["type"] for s in d0["sentences"]))
        check("预估图板数 ≥1（和 T3 同一套 plan_shots）", d0["est_shots"] >= 1, d0["est_shots"])
        check("est_start 单调递增", all(d0["sentences"][i]["est_start"]
                                        < d0["sentences"][i + 1]["est_start"]
                                        for i in range(len(d0["sentences"]) - 1)))
        rec("base", total=d0["total_sec"], cps=d0["cps"], shots=d0["est_shots"])

        # ── 3. 本目录实测档 ──
        d_meas = tmp / "dir_measured"
        write_json(d_meas / "voice.json", voice_doc([9, 8, 9], [2.544, 2.376, 2.472]))
        dm = P.build(text, {"talk_rate": "+18%"}, str(d_meas))
        check("本目录有真跑 → 用实测 cps", dm["cps_source"] == "measured", dm["cps_source"])
        check("实测 cps = 26 / 7.392", abs(dm["cps"] - 3.517) < 0.01, dm["cps"])
        check("实测档不再喊'没量过'", not any("没量过" in w for w in dm["warns"]), dm["warns"])
        check("实测档的整段时长≈真跑 7.752（同稿同音色）",
              abs(dm["total_sec"] - 7.752) < 0.05, dm["total_sec"])
        rec("measured", total=dm["total_sec"], cps=dm["cps"])

        d_stub = tmp / "dir_stub"
        write_json(d_stub / "voice.json", voice_doc([9, 8, 9], [2.5, 2.5, 2.5], engine="stub"))
        ds = P.build(text, {"talk_rate": "+18%"}, str(d_stub))
        check("stub 轨道不采信（那是算出来的，不能当实测）",
              ds["cps_source"] != "measured", ds["cps_source"])

        d_other = tmp / "dir_other"
        write_json(d_other / "voice.json", voice_doc([9, 8, 9], [2.5, 2.4, 2.5],
                                                    voice="zh-CN-XiaoxiaoNeural"))
        do = P.build(text, {"talk_rate": "+18%"}, str(d_other))
        check("音色不同 → 不拿别人的实测", do["cps_source"] != "measured", do["cps_source"])
        write_json(d_other / "voice.json", voice_doc([9, 8, 9], [2.5, 2.4, 2.5], rate="+35%"))
        dr = P.build(text, {"talk_rate": "+18%"}, str(d_other))
        check("语速不同 → 不拿别人的实测", dr["cps_source"] != "measured", dr["cps_source"])

        # ── 4. 缓存中位数档 ──
        P.CACHE_FILE = tmp / "cps_mid.json"
        write_json(P.CACHE_FILE, {"edge-tts|zh-CN-YunxiNeural|+18%": [
            {"cps": 4.5, "chars": 62, "sec": 13.5, "n": 4},
            {"cps": 4.9, "chars": 89, "sec": 18.5, "n": 5},
        ]})
        dmid = P.build(text, {"talk_rate": "+18%"}, None)
        check("只有整段 cps 时取中位数", dmid["cps_source"] == "cache" and abs(dmid["cps"] - 4.7) < 0.01,
              (dmid["cps_source"], dmid["cps"]))
        check("中位数档的 note 写着取样次数", "2 次" in dmid["cps_note"], dmid["cps_note"])

        # ── 5. 拟合档 ──
        P.CACHE_FILE = tmp / "cps_fit.json"
        pairs = [[6, 2.1], [9, 2.6], [15, 3.35], [24, 4.8], [8, 2.35], [30, 5.8], [12, 2.95]]
        write_json(P.CACHE_FILE, {"edge-tts|zh-CN-YunxiNeural|+18%": [
            {"cps": 5.0, "chars": 104, "sec": 21.0, "n": 7, "sents": pairs}]})
        dfit = P.build(text, {"talk_rate": "+18%"}, None)
        check("句级样本够 6 句 → 走拟合", dfit["cps_source"] == "fit", dfit["cps_source"])
        check("拟合模型 a>0、b>0",
              dfit["model"]["kind"] == "linear" and dfit["model"]["a"] > 0 and dfit["model"]["b"] > 0,
              dfit["model"])
        check("拟合档每句时长按 a+b·chars 算",
              all(abs(s["est_sec"] - max(0.6, round(dfit["model"]["a"]
                                                    + dfit["model"]["b"] * s["chars"], 3))) < 0.01
                  for s in dfit["sentences"]))
        check("拟合档的 note 说清'每句多少 + 每字多少'",
              "每字" in dfit["cps_note"] and "每句" in dfit["cps_note"], dfit["cps_note"])
        rec("fit", model=dfit["model"], note=dfit["cps_note"], total=dfit["total_sec"])

        # _fit 的边界：样本太少 / 字数全一样
        check("样本 <6 句 → 不拟合", P._fit(pairs[:5]) is None)
        check("字数没有跨度 → 不拟合", P._fit([[10, 2.5]] * 8) is None)
        fk = P._fit([[10 + i * 3, 1.2 + 0.15 * (10 + i * 3)] for i in range(8)])
        check("拟合能还原已知的 a=1.2 / b=0.15",
              fk and abs(fk["a"] - 1.2) < 0.02 and abs(fk["b"] - 0.15) < 0.005, fk)

        # 音色不同时连缓存也不认
        P.CACHE_FILE = tmp / "cps_fit2.json"
        write_json(P.CACHE_FILE, {"edge-tts|zh-CN-XiaoxiaoNeural|+18%": [
            {"cps": 5.0, "chars": 104, "sec": 21.0, "n": 7, "sents": pairs}]})
        dmiss = P.build(text, {"talk_rate": "+18%", "talk_voice": "zh-CN-YunxiNeural"}, None)
        check("缓存按音色归档：别人的样本不算", dmiss["cps_source"] == "base", dmiss["cps_source"])

        # ── 6. 空稿 / 极端稿 ──
        de = P.build("   ", {}, None)
        check("空稿：ok=False 且有 error", de["ok"] is False and "空" in de["error"], de.get("error"))
        short = P.build("就一句。", {"talk_rate": "+18%"}, None)
        check("太短的稿会给告警", short["ok"] and any("不到 3 秒" in w for w in short["warns"]),
              short["warns"])

        # ── 7. record()：提案落盘 ──
        P.CACHE_FILE = tmp / "cps_rec.json"
        d_ctx = tmp / "dir_ctx"
        ctx = Ctx(d_ctx, {"talk_proposal": json.dumps(d0, ensure_ascii=False)}, text)
        out = P.record(ctx)
        check("没有提案就不写文件", P.record(Ctx(tmp / "dir_none", {}, text)) is None)
        check("有提案 → 落 proposal.json", (d_ctx / "proposal.json").is_file() and out is not None)
        saved = json.loads((d_ctx / "proposal.json").read_text(encoding="utf-8"))
        check("落盘的是预估总时长（不是真跑值）",
              abs(saved["est_total_sec"] - d0["total_sec"]) < 0.001, saved["est_total_sec"])
        check("稿一致时 text_matches=True", saved["text_matches"] is True, saved)
        ctx2 = Ctx(tmp / "dir_mismatch", {"talk_proposal": json.dumps(d0, ensure_ascii=False)},
                   "完全不一样的一段稿子，而且句数也不一样。")
        P.record(ctx2)
        saved2 = json.loads((tmp / "dir_mismatch" / "proposal.json").read_text(encoding="utf-8"))
        check("稿不一致 → text_matches=False 且给 warning",
              saved2["text_matches"] is False and any("不一致" in w for w in ctx2.warnings),
              ctx2.warnings)
        ctx3 = Ctx(tmp / "dir_bad", {"talk_proposal": "{不是 json"}, text)
        check("坏 JSON → 不写文件、只告警",
              P.record(ctx3) is None and any("解析失败" in w for w in ctx3.warnings), ctx3.warnings)

        # ── 8. verify()：提案 vs 真跑 ──
        check("没有 proposal.json → 直说没记",
              P.verify(tmp / "nowhere")["has"] is False
              and "没记" in P.verify(tmp / "nowhere")["text"])
        v_unknown = tmp / "v_unknown"
        write_json(v_unknown / "proposal.json", {"est_total_sec": 10.0, "est_count": 2})
        check("提案还在、voice.json 没出来 → level=unknown",
              P.verify(v_unknown)["level"] == "unknown", P.verify(v_unknown))

        def make_pair(name, est, act, est_n=2, act_n=2):
            d = tmp / name
            write_json(d / "proposal.json", {"est_total_sec": est, "est_count": est_n,
                                             "actual_count": act_n, "cps_note": "x"})
            write_json(d / "voice.json", {"total_sec": act, "sentences": [{"i": 1}]})
            return P.verify(d)

        v_ok = make_pair("v_ok", 10.0, 10.5)
        check("差 5% → level=ok", v_ok["level"] == "ok" and abs(v_ok["diff_pct"] - 5.0) < 0.1, v_ok)
        v_warn = make_pair("v_warn", 10.0, 13.0)
        check("差 30% → level=warn 且写明超 10%",
              v_warn["level"] == "warn" and "超 10%" in v_warn["text"], v_warn["text"])
        v_cnt = make_pair("v_cnt", 10.0, 10.2, est_n=4, act_n=3)
        check("句数对不上也写出来", "句数" in v_cnt["text"], v_cnt["text"])
        v_neg = make_pair("v_neg", 20.0, 14.1)
        check("低估也照实写负号", v_neg["diff_pct"] < 0 and "-" in v_neg["text"], v_neg["text"])
        rec("verify", ok=v_ok["text"], warn=v_warn["text"], neg=v_neg["text"])

        # ── 9. 真产物验收：e2e4 的提案 vs 真跑 ≤10% ──
        if (REAL / "proposal.json").is_file() and (REAL / "voice.json").is_file():
            rv = P.verify(REAL)
            check("真跑验收：提案与真跑误差 ≤10%%（e2e4 实际 %s）" % rv.get("diff_pct"),
                  abs(float(rv.get("diff_pct") or 0)) <= 10, rv)
            check("真跑验收：句数一致（提案 5 句 / 实际 5 句）",
                  rv.get("est_count") == rv.get("actual_count") == 5, rv)
            rec("real_e2e4", proposal=rv)
        else:
            check("真跑产物 e2e4 存在（proposal.json + voice.json）", False, str(REAL))

        # ── 10. 服务端：白名单 + 路由 ──
        import server as S
        snap = S._sanitize_cfg({"talk_proposal": "{}", "some_private": 1})
        check("talk_proposal 能过落库白名单", snap.get("talk_proposal") == "{}"
              and "some_private" not in snap, snap)
        posts = [r[1] for r in S._POST_ROUTES]
        check("POST /api/lanes/proposal 已注册", "/api/lanes/proposal" in posts, posts[-4:])
        src = src_of("lanes/talk.py")
        check("T1 会落提案、T2 会记实测 cps",
              "_pz.record(ctx)" in src and "_pz.record_cps(ctx.output_path" in src)
    finally:
        P.CACHE_FILE = real_cache
        shutil.rmtree(tmp, ignore_errors=True)

    total = time.time() - t0
    report = {
        "phase": "P31",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "checks": {"ok": _ok, "bad": len(_bad), "failed": _bad},
        "seconds": round(total, 1),
        "cases": _cases,
        "cache_real": real_cache.read_text(encoding="utf-8") if real_cache.is_file() else "",
    }
    (OUT / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("  报告：%s（%.1fs）" % (OUT / "report.json", total))
    print("\nALL PASS (%d checks)" % _ok if not _bad
          else "\nFAILED %d / %d" % (len(_bad), _ok + len(_bad)))
    return 0 if not _bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
