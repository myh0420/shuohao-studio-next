"""P35：一键填单（lanes/cutlist.py + POST /api/lanes/cut/plan）单测。

三条硬要求，逐条钉住：
1. 出的单能被 cut 支路的解析器**原样读懂**（口径一致，不是另一套写法）；
2. 撤切点/可能切在句中这些"机器改过你单子"的事实，必须逐条列出来，不许悄悄丢；
3. 没有转录、没有建议、片长读不到时**不出假单**（ok=False + why）。

跑法：
    PYTHONPATH=<root>\webapp;<root>\scripts <项目 python> tests\lanes\selftest_cutlist.py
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

from _src import src_path      # noqa: E402  (P191 拆包后读碎片拼接)；P191 拆包后读碎片拼接；P191 拆包后读碎片拼接
from lanes import cutlist as CL          # noqa: E402
from lanes.cut import parse_edits        # noqa: E402

OUT = ROOT / "output" / "_tests" / "p35"
OUT.mkdir(parents=True, exist_ok=True)
SAMPLE = ROOT / "output" / "_tests" / "p33-src" / "E01_36s.mp4"
P33_READ = ROOT / "output" / "_tests" / "p33" / "selftest-read" / "read.json"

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


def doc(dur=20.0, cuts=(), transcribed=True, sentences=4):
    return {
        "media": {"dur": dur},
        "stats": {"dur": dur, "transcribed": transcribed, "sentences": sentences},
        "suggestions": [{"t": t, "kind": "留白中点", "conf": c, "why": "留白 %.2fs" % 0.5,
                         "sil_dur": 0.5, "sentence_end": True}
                        for t, c in cuts],
    }


def main():
    t0 = time.time()
    tmp = Path(tempfile.mkdtemp(prefix="p35_"))
    try:
        # ── 1. 基本：切点 → 段，段数与总长对得上 ──────────────────
        d = doc(20.0, [(5.0, "high"), (10.0, "high"), (15.0, "high")])
        r = CL.build(d)
        check("基本：3 个切点 → 4 段", r["ok"] and len(r["ranges"]) == 4, r.get("stats"))
        check("基本：总长等于片长", abs(r["stats"]["sum_dur"] - 20.0) < 0.02, r["stats"]["sum_dur"])
        check("基本：首段从 0 开始、末段到片尾",
              r["ranges"][0]["start"] == 0.0 and abs(r["ranges"][-1]["end"] - 20.0) < 1e-6,
              r["ranges"][:1] + r["ranges"][-1:])
        check("基本：文本四行、每行 起-止",
              len(r["text"].splitlines()) == 4 and "-" in r["text"].splitlines()[0], r["text"])
        back, err = CL.parse_back(r["text"])
        check("基本：出的单能被 cut 解析器原样读懂（口径一致）",
              err == "" and len(back) == 4, err)

        # ── 2. 最短段：不许剪成机关枪，撤掉的刀要逐条记账 ─────────
        d2 = doc(20.0, [(1.2, "high"), (1.8, "mid"), (10.0, "high")])
        r2 = CL.build(d2, min_shot=1.0)
        check("最短段：0.6s 那段被并掉（3 段而不是 4 段）",
              len(r2["ranges"]) == 3, r2["stats"])
        check("最短段：撤掉的切点被记下来（不是悄悄丢）",
              len(r2["merged"]) == 1 and "撤掉" in r2["merged"][0]["reason"], r2["merged"])
        check("最短段：优先撤 conf=mid 那一刀（先保住留白够的）",
              abs(r2["merged"][0]["t"] - 1.8) < 1e-6, r2["merged"][0]["t"])
        check("最短段：所有段都 ≥ min_shot",
              all(x["dur"] >= 1.0 - 1e-6 for x in r2["ranges"]), [x["dur"] for x in r2["ranges"]])
        check("最短段：text 也被同步（不是留着旧单）",
              len(r2["text"].splitlines()) == len(r2["ranges"]), r2["text"])
        r2b = CL.build(d2, min_shot=3.0)
        check("最短段：把阈值抬到 3s，段数进一步减少且不违反阈值",
              len(r2b["ranges"]) < len(r2["ranges"])
              and all(x["dur"] >= 3.0 - 1e-6 for x in r2b["ranges"]),
              [x["dur"] for x in r2b["ranges"]])

        # ── 3. mid 要带出来：可能切在句中的刀必须计数并写进 note ───
        d3 = doc(20.0, [(6.0, "mid"), (12.0, "high")])
        r3 = CL.build(d3)
        check("mid：计数为 1", r3["stats"]["mid_marks"] == 1, r3["stats"])
        check("mid：marks 里保留原始 why（凭什么切这儿）",
              r3["marks"][0]["why"].startswith("留白"), r3["marks"][0])
        check("mid：note 明确提醒会切在字上", "可能切在句中" in r3["note"], r3["note"])

        # ── 4. 边界与拒绝：不出假单 ──────────────────────────────
        r4 = CL.build(doc(0.0, [(1.0, "high")]))
        check("拒绝：片长读不到 → ok=False", r4["ok"] is False and "片长" in r4["why"], r4["why"])
        r5 = CL.build(doc(20.0, []))
        check("拒绝：没有建议切点 → ok=False", r5["ok"] is False and "没有可用切点" in r5["why"],
              r5["why"])
        r6 = CL.build(doc(20.0, [(0.1, "high"), (19.95, "high")]))
        check("边界：贴片头片尾的切点被剔掉（0.4s 内不要）", r6["ok"] is False, r6)
        r7 = CL.build(doc(20.0, [(5.0, "high"), (5.05, "high"), (5.1, "high")]))
        check("去重：三个几乎同一个位置的切点只留一个",
              r7["ok"] and len(r7["ranges"]) == 2, r7["ranges"])

        # ── 5. 上限：超了要按可信度取舍 ─────────────────────────
        many = [(float(i), "mid" if (i // 2) % 2 else "high") for i in range(2, 18, 2)]
        r8 = CL.build(doc(20.0, many), max_cuts=3)
        check("上限：max_cuts=3 只留 3 刀", r8["stats"]["cuts_kept"] == 3, r8["stats"])
        check("上限：留的优先 high（低可信度先让位）",
              all(c["conf"] == "high" for c in r8["marks"]),
              [c["conf"] for c in r8["marks"]])

        # ── 6. 真实数据：拿 P33 那份 read.json 出的单 ────────────
        real = json.loads(P33_READ.read_text(encoding="utf-8"))
        rr = CL.build(real)
        check("真数据：能出单", rr["ok"], rr.get("why"))
        check("真数据：段数 = 切点数 + 1",
              len(rr["ranges"]) == rr["stats"]["cuts_kept"] + 1, rr["stats"])
        check("真数据：总长 ≈ 33.77s", abs(rr["stats"]["sum_dur"] - 33.77) < 0.05,
              rr["stats"]["sum_dur"])
        back2, err2 = CL.parse_back(rr["text"])
        check("真数据：出的单能被解析器读懂且段数一致",
              err2 == "" and len(back2) == len(rr["ranges"]), err2)
        check("真数据：每一段都 ≥ 1.0s（最短段规则生效）",
              all(x["dur"] >= 1.0 - 1e-6 for x in rr["ranges"]),
              [x["dur"] for x in rr["ranges"]])
        rec("real", summary=CL.summarize(rr), stats=rr["stats"], text=rr["text"])
        print("    真单：", CL.summarize(rr))
        print("    ----\n" + rr["text"] + "\n    ----")

        # ── 7. 集成：真跑一次 analyze（走 P33 缓存）→ 出单 ──────
        if SAMPLE.is_file():
            from lanes import reverse_read as R
            out_dir = OUT / "read-e2e"
            if out_dir.exists():
                shutil.rmtree(out_dir, ignore_errors=True)
            before = R.fingerprint(SAMPLE.parent)
            doc2 = R.analyze(SAMPLE, out_dir=out_dir, model="small", use_probe=False)
            after = R.fingerprint(SAMPLE.parent)
            check("集成：analyze 成功且源目录零写入",
                  doc2.get("ok") and before["digest"] == after["digest"],
                  (doc2.get("ok"), doc2.get("note")))
            r9 = CL.build(doc2)
            check("集成：从真 read.json 出单成功", r9["ok"], r9.get("why"))
            check("集成：read.json 落在 out_dir 里",
                  (out_dir / "read.json").is_file())
            check("集成：切出来的段加起来不超片长",
                  r9["stats"]["sum_dur"] <= float(doc2["media"]["dur"]) + 0.02, r9["stats"])
            rec("e2e", summary=CL.summarize(r9), at=doc2.get("at"))
        else:
            check("集成：样片存在（缺了就跳过真跑）", False, str(SAMPLE))

        # ── 8. 接口契约：handler 存在、路由在表里、明写没提交 ────
        srv = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
        hd = src_path("handlers_lanes.py").read_text(encoding="utf-8")
        check("接口：路由已注册", "'/api/lanes/cut/plan', '_h_post_cut_plan'" in srv)
        check("接口：handler 存在", "def _h_post_cut_plan" in hd)
        check("接口：返回体里明写 submitted=False / wrote_video=False",
              '"submitted": False' in hd and '"wrote_video": False' in hd)
        check("接口：读不到源片时 5xx（不假成功）", 'error=doc.get("note")' in hd)

        report = {"ok": _ok, "fail": len(_bad), "failed": _bad, "cases": _cases,
                  "sec": round(time.time() - t0, 1),
                  "at": time.strftime("%Y-%m-%d %H:%M:%S")}
        (OUT / "selftest.json").write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                           encoding="utf-8")
        print("\n%d 项通过 / %d 项失败 · %.1fs" % (_ok, len(_bad), time.time() - t0))
        if _bad:
            print("失败项：" + "；".join(_bad))
        return 0 if not _bad else 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
