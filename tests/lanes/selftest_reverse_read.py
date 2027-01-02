"""P33：拆片只读增强（lanes/reverse_read.py + scripts/asr_transcribe.py + 三个接口）单测。

不 mock 关键环节：
- 真样片 output/_tests/p33-src/E01_36s.mp4（33.8s，台词写在 E01_truth.txt）真跑一遍：
  转录、静音段、建议切点、三段账、与台词的字符相似度，全部拿真产物验；
- 源目录零写入用真 sha256 前后比对（把样片复制到临时目录再跑，跑完数文件）；
- 「没引擎」这条也真跑：只把 engine_status 换成假的 False，走完整 analyze，
  验界面口径（backend=none / 句子空 / 切点仍有 / 告警说要装引擎）。

跑法：
    PYTHONPATH=<root>\webapp;<root>\scripts <项目 python> tests\lanes\selftest_reverse_read.py
"""
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "scripts"))

from _src import src_path    # noqa: E402  (P191 拆包后读碎片拼接)；P191 拆包后读碎片拼接
from lanes import reverse_read as R   # noqa: E402

OUT = ROOT / "output" / "_tests" / "p33"
SRC = ROOT / "output" / "_tests" / "p33-src"
SAMPLE = SRC / "E01_36s.mp4"
TRUTH = SRC / "E01_truth.txt"
OUT.mkdir(parents=True, exist_ok=True)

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


def fake_doc(segs, sils, dur=20.0):
    return {"src": "X:/a/E01.mp4", "media": {"dur": dur},
            "sentences": segs, "silences": sils, "suggestions": []}


def seg(i, start, end, text="一句话"):
    return {"i": i, "start": start, "end": end, "text": text,
            "chars": len(text), "cps": 4.0}


def main():
    t0 = time.time()
    tmp = Path(tempfile.mkdtemp(prefix="p33_"))
    real_engine = R.engine_status
    try:
        # ── 1. 指纹：只读不变、写一个字节就变 ─────────────────────
        d = tmp / "fp"
        d.mkdir()
        (d / "a.mp4").write_bytes(b"AAAA")
        (d / "b.txt").write_text("b", encoding="utf-8")
        f1 = R.fingerprint(d)
        f2 = R.fingerprint(d)
        check("指纹：同一目录两次一致（只读不改指纹）", f1["digest"] == f2["digest"], f1)
        check("指纹：数到 2 个文件", f1["count"] == 2, f1)
        (d / "c.mp4").write_bytes(b"C")
        f3 = R.fingerprint(d)
        check("指纹：多一个文件就变（证明能抓住写入）", f3["digest"] != f1["digest"], f3)
        (d / "c.mp4").write_bytes(b"CC")
        f4 = R.fingerprint(d)
        check("指纹：同文件改内容也变", f4["digest"] != f3["digest"], f4)
        rec("fingerprint", before=f1["digest"], after_add=f3["digest"])

        # ── 2. 区间并集 / 三段账的加法 ───────────────────────────
        u = R._union([(0, 2), (1.5, 3), (5, 6)])
        check("并集：重叠合并成 0–3 + 5–6", [list(x) for x in u] == [[0, 3], [5, 6]], u)
        check("并集：空输入给空", R._union([]) == [])

        # ── 3. 与台词对账 ───────────────────────────────────────
        acc1 = R.accuracy("今天我们拆一条片。", [seg(0, 0, 1, "今天我们拆一条片")])
        check("对账：一字不差 = 1.0", abs(acc1["match_ratio"] - 1.0) < 1e-6 and acc1["ok"], acc1)
        acc2 = R.accuracy("今天我们拆一条片", [seg(0, 0, 1, "今天我们猜一条骗")])
        check("对账：错两个字 < 1 且仍达标", 0.6 < acc2["match_ratio"] < 1.0, acc2)
        check("对账：空台词返回 None（不编一个 0 分）", R.accuracy("", []) is None)
        check("对账：一个字都没认出 → 0 分且不达标",
              R.accuracy("今天我们拆一条片", [])["ok"] is False)

        # ── 4. 建议切点：句中换气必须被挡掉 ─────────────────────
        segs = [seg(0, 0.5, 3.0, "第一句话"), seg(1, 3.6, 7.0, "第二句话")]
        sils = [{"start": 1.2, "end": 1.7, "dur": 0.5, "edge": False},   # 句中
                {"start": 3.05, "end": 3.55, "dur": 0.5, "edge": False},  # 句间
                {"start": 0.0, "end": 0.5, "dur": 0.5, "edge": True}]     # 片头
        sug, meta = R.suggest(segs, sils, 8.0)
        ts = [round(s["t"], 2) for s in sug]
        check("切点：句中换气（1.2–1.7）被挡掉",
              all(abs(t - 1.45) > 0.02 for t in ts), ts)
        check("切点：句间留白中点（3.3）入选", any(abs(t - 3.3) < 0.02 for t in ts), ts)
        check("切点：片头留白（edge）不入选", all(t > 0.4 for t in ts), ts)
        check("切点：meta 说清挡了几条", meta["dropped_inside_sentence"] == 1, meta)
        check("切点：每条都带 why / before / after / cmd",
              all(s.get("why") and s.get("cmd") and ("before" in s) for s in sug), sug)

        # ── 5. 切点上限与去重 ─────────────────────────────────
        many = [seg(i, i * 1.0, i * 1.0 + 0.6, "句") for i in range(30)]
        many_sil = [{"start": i * 1.0 + 0.62, "end": i * 1.0 + 0.95, "dur": 0.33, "edge": False}
                    for i in range(30)]
        s2, m2 = R.suggest(many, many_sil, 30.0)
        check("切点：最多 8 条", len(s2) <= R.MAX_SUGGEST, len(s2))
        check("切点：相邻两条至少差 0.30s",
              all(s2[i + 1]["t"] - s2[i]["t"] >= 0.30 - 1e-9 for i in range(len(s2) - 1)),
              [s["t"] for s in s2])
        check("切点：太短（0.33s）的留白算高分候选但不越上限",
              m2["kept"] == len(s2) and m2["candidates"] >= 8, m2)

        # ── 6. 命令预览：认得的说法 ──────────────────────────────
        doc = fake_doc([seg(0, 0.5, 2.0, "第一句话"), seg(1, 2.6, 5.0, "第二句话"),
                        seg(2, 5.5, 9.0, "第三句话")],
                       [{"start": 2.0, "end": 2.6, "dur": 0.6, "edge": False},
                        {"start": 5.0, "end": 5.5, "dur": 0.5, "edge": False}])
        p1 = R.preview("从第 3 句开始", doc)
        check("预览：第 3 句 → 用它的起点 5.50 做 -ss",
              p1["ok"] and p1["commands"] and "-ss 5.50" in p1["commands"][0]["cmd"], p1["commands"][:1])
        check("预览：同时给出相反的切法（只留前 2 句）", len(p1["commands"]) == 2, p1["commands"])
        p2 = R.preview("在 12.5 秒切一刀", doc)
        check("预览：12.5s 超出片长（20s 内合法）→ 给前后两段",
              p2["ok"] and len(p2["commands"]) == 2, p2)
        p3 = R.preview("每 8 秒切一段", doc)
        check("预览：每 8 秒 → 3 段，且不再额外塞一个 8s 切点",
              p3["ok"] and len(p3["commands"]) == 3, [c["label"] for c in p3.get("commands", [])])
        p4 = R.preview("去掉静音", doc)
        check("预览：去掉静音只剪 ≥0.50s 的（两段都够长 → 1 条）",
              p4["ok"] and len(p4["commands"]) == 1 and "≥0.50s" in p4["commands"][0]["label"],
              p4.get("commands"))
        p5 = R.preview("帮我做得燃一点", doc)
        check("预览：没听懂就明说，且不生成任何命令", (not p5["ok"]) and p5["commands"] == [], p5)
        check("预览：没听懂时把认得说法列出来", "从第 3 句开始" in (p5.get("note") or ""), p5)
        p6 = R.preview("从第 9 句开始", doc)
        check("预览：第 9 句超界 → 报「只转出 3 句」，不瞎猜", (not p6["ok"]) and "3 句" in p6["note"], p6)
        check("预览：只出命令预览（写明一条都没执行）",
              all(("没执行" in (d.get("note") or "")) for d in (p1, p3, p4)), p1.get("note"))
        rec("preview", cut=p2["commands"], every=[c["label"] for c in p3["commands"]])

        # ── 7. 拒绝路径 ─────────────────────────────────────────
        bad1 = R.analyze(str(tmp / "nope.mp4"), out_dir=str(tmp / "o1"))
        check("拒绝：源文件不存在", bad1["ok"] is False and "不存在" in bad1["note"], bad1.get("note"))
        wav_like = tmp / "a.mp3"
        wav_like.write_bytes(b"ID3")
        bad2 = R.analyze(str(wav_like), out_dir=str(tmp / "o2"))
        check("拒绝：音频不当参考片", bad2["ok"] is False and "只认视频" in bad2["note"], bad2.get("note"))
        bad3 = R.analyze(str(SAMPLE), out_dir=str(SAMPLE.parent))
        check("拒绝：产物目录不能等于源目录", bad3["ok"] is False and "源目录" in bad3["note"],
              bad3.get("note"))

        # ── 8. 真样片：整条读一遍 ────────────────────────────────
        check("样片在（33.8s / 已知台词）", SAMPLE.is_file() and TRUTH.is_file(), str(SAMPLE))
        if SAMPLE.is_file():
            out2 = OUT / "selftest-read"
            before_names = sorted(p.name for p in SRC.iterdir())
            doc2 = R.analyze(str(SAMPLE), out_dir=str(out2), truth=str(TRUTH))
            after_names = sorted(p.name for p in SRC.iterdir())
            check("真跑：ok=True", doc2.get("ok") is True, doc2.get("note"))
            check("真跑：源目录零写入（sha256 前后一致）",
                  doc2["zero_write"]["ok"] and doc2["zero_write"]["before"] == doc2["zero_write"]["after"],
                  doc2["zero_write"])
            check("真跑：源目录文件表没多没少", before_names == after_names, after_names)
            check("真跑：read.json 落在 out_dir",
                  (out2 / "read.json").is_file())
            st = doc2["stats"]
            check("真跑：检出 ≥10 句（实际 %s 句）" % st["sentences"], st["sentences"] >= 10, st)
            check("真跑：和台词相似度 ≥85%%（实际 %.1f%%）" % (st and (doc2["accuracy"]["match_ratio"] * 100)),
                  doc2["accuracy"]["ok"] and doc2["accuracy"]["match_ratio"] >= 0.85, doc2["accuracy"])
            add_up = st["speech_sec"] + st["silence_sec"] + st["other_sec"]
            check("真跑：三段账能加回片长（%.2f vs %.2f）" % (add_up, st["dur"]),
                  abs(add_up - st["dur"]) <= 0.06, st)
            check("真跑：净说话 < 句子覆盖（换气没被算两遍）",
                  st["speech_sec"] < st["covered_sec"], st)
            check("真跑：两个语速都给（说话时 / 含停顿）",
                  st["cps"] and st["cps_overall"] and st["cps"] > st["cps_overall"], st)
            check("真跑：建议切点 ≥3 条（实际 %s）" % len(doc2["suggestions"]),
                  len(doc2["suggestions"]) >= 3, len(doc2["suggestions"]))
            check("真跑：每条建议都落在 0.4s–(片长-0.4s) 之间",
                  all(0.4 <= s["t"] <= st["dur"] - 0.4 for s in doc2["suggestions"]),
                  [s["t"] for s in doc2["suggestions"]])
            check("真跑：每条建议都能说出两边是什么话",
                  all(s["before"] or s["after"] for s in doc2["suggestions"]))
            check("真跑：引擎写进产物（backend=faster-whisper）",
                  doc2["engine"]["backend"] == "faster-whisper" and doc2["engine"]["ok"], doc2["engine"])
            sug_meta = doc2["suggest_meta"]
            check("真跑：句中换气被挡掉 ≥1 条（实际 %s）" % sug_meta["dropped_inside_sentence"],
                  sug_meta["dropped_inside_sentence"] >= 1, sug_meta)
            rec("real_read", stats=st, accuracy=doc2["accuracy"],
                suggestions=[{"t": s["t"], "kind": s["kind"], "why": s["why"]} for s in doc2["suggestions"]])

            # ── 9. 没引擎：只有时间轴，句子留空，页面要知道 ────────
            R.engine_status = lambda refresh=False: {   # noqa: ARG005
                "ok": False, "backend": "faster-whisper", "note": "测试里假装没装"}
            try:
                doc3 = R.analyze(str(SAMPLE), out_dir=str(OUT / "selftest-noengine"))
            finally:
                R.engine_status = real_engine
            check("没引擎：句子为空但没崩", doc3["ok"] and doc3["sentences"] == [], doc3.get("note"))
            check("没引擎：静音段照样有", len(doc3["silences"]) >= 5, len(doc3["silences"]))
            check("没引擎：切点照样给", len(doc3["suggestions"]) >= 3, len(doc3["suggestions"]))
            check("没引擎：告警明说要装引擎",
                  any("引擎" in w for w in doc3["warns"]), doc3["warns"])
            check("没引擎：engine.ok=False（不当成功后默默降级）",
                  doc3["engine"]["ok"] is False and doc3["engine"]["backend"] == "none",
                  doc3["engine"])
            rec("no_engine", warns=doc3["warns"], cuts=len(doc3["suggestions"]))

        # ── 10. 服务端接线 ───────────────────────────────────────
        import server as S
        gets = [r[1] for r in S._GET_ROUTES]
        posts = [r[1] for r in S._POST_ROUTES]
        check("GET /api/lanes/reverse/read 已注册", "/api/lanes/reverse/read" in gets)
        check("POST /api/lanes/reverse/read 已注册", "/api/lanes/reverse/read" in posts)
        check("POST /api/lanes/reverse/preview 已注册", "/api/lanes/reverse/preview" in posts)
        hs = src_path("handlers_lanes.py").read_text(encoding="utf-8")
        for name in ("_h_get_reverse_read", "_h_post_reverse_read", "_h_post_reverse_preview"):
            check("handler %s 在（Lanes_Mixin）" % name, ("def %s(self" % name) in hs)
        js = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
        html = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")
        check("页面有「读一遍」按钮并接上事件",
              'id="revReadBtn"' in html and "revReadBtn').addEventListener" in js)
        check("页面把「源目录零写入」显示出来", "源目录零写入" in js and "zero_write" in js)
        check("页面写明命令预览不执行任何命令", "一条都不执行" in js)
        module_src = (ROOT / "webapp" / "lanes" / "reverse_read.py").read_text(encoding="utf-8")
        check("只读模块不 import server（解耦，可单测）",
              "import server" not in module_src)
    finally:
        R.engine_status = real_engine
        shutil.rmtree(tmp, ignore_errors=True)

    total = time.time() - t0
    report = {
        "phase": "P33",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "checks": {"ok": _ok, "bad": len(_bad), "failed": _bad},
        "seconds": round(total, 1),
        "cases": _cases,
    }
    (OUT / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("  报告：%s（%.1fs）" % (OUT / "report.json", total))
    print("\nALL PASS (%d checks)" % _ok if not _bad
          else "\nFAILED %d / %d" % (len(_bad), _ok + len(_bad)))
    return 0 if not _bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
