#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""selftest_cut_reconcile.py — P38：体检说的话 vs 真跑出来的东西。

为什么要有这份测试：对账这一块最怕"两边都算错、于是看起来对上了"
（P36 的桥接层就吃过这个亏：单测拿已接线的函数和它自己比，5 项全绿）。
所以这里刻意不用 `_precheck` 的返回值当"实际值"，全部用手写的假数据喂进
`_cut_reconcile`，逐条问它"这种情况你判不判得出来"。

跑法（项目根目录）：
  PYTHONPATH=<root>\\scripts;<root>\\webapp <项目 python> tests\\lanes\\selftest_cut_reconcile.py
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "scripts"))

import handlers_lanes as HL  # noqa: E402
from _src import src_norm, src_of, src_path      # noqa: E402  P189：handlers_jobs 已拆子包；P191 拆包后读碎片拼接；P191 拆包后读碎片拼接

SAMPLE = ROOT / "output" / "_tests" / "p33-src" / "E01_36s.mp4"
GOOD = "0-3.2\n7.8-12\n20.4-end"
BAD = "0-2\n1-3\n40-50"
FAILS = []
OK = [0]


def check(name, cond, detail=""):
    if cond:
        OK[0] += 1
        print("  ok   %s" % name)
    else:
        FAILS.append(name)
        print("  FAIL %s   %s" % (name, str(detail)[:400]))


def near(a, b, tol=0.05):
    try:
        return abs(float(a) - float(b)) <= tol
    except (TypeError, ValueError):
        return False


def snap(seg=3, want=20.77, src_audio=True, verdict="empty", title="还没填输出目录",
         gates=(), est=13, prev_final=None):
    return {"at": "2026-12-22 09:00:00", "verdict": verdict, "title": title,
            "hint": "", "alerts": [{"level": "bad", "text": t, "gate": True} for t in gates],
            "facts": [], "predict": {"est_sec": est},
            "plan": {"src": str(SAMPLE), "src_name": SAMPLE.name, "src_dur": 33.766,
                     "src_audio": src_audio, "seg": seg, "want_sec": want,
                     "edits": GOOD, "err": ""},
            "prev_final": prev_final}


def ranges_of(n, dur=6.9):
    return [{"i": i + 1, "start": i, "end": i + 1, "dur": dur,
             "actual_dur": dur, "bytes": 1024} for i in range(n)]


def tally(want=20.77, actual=20.77, final=20.79):
    return {"want_sec": want, "actual_sec": actual, "final_sec": final,
            "final_vs_actual": round(final - actual, 3),
            "parts": 3, "parts_missing": 0}


def job(status="ok", started="2026-12-22 09:00:00", finished="2026-12-22 09:00:13", error=""):
    return {"id": "t", "status": status, "started_at": started,
            "finished_at": finished, "error": error}


def row(rec, key):
    return next((r for r in (rec.get("rows") or []) if r["key"] == key), None)


def main():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        # 对账要拿"盘上真有的成片"当依据，所以先给它一片真的（内容无所谓）
        (tmp / "final").mkdir()
        (tmp / "final" / "E01.mp4").write_bytes(b"x" * 100)

        print("\n── 1. _cut_numbers：一组数只有一个来源 ──────────────")
        n = HL._cut_numbers(None, {"cut_src": str(SAMPLE), "cut_edits": GOOD})
        check("好单：没目录也算得出 3 段", n["seg"] == 3, n)
        check("好单：总长约 20.77s", near(n["want_sec"], 20.77), n["want_sec"])
        check("好单：片长读到 33.77s", near(n["src_dur"], 33.766, 0.05), n["src_dur"])
        check("好单：认出源片有音轨", n["src_audio"] is True, n)
        check("好单：没有 err", n["err"] == "", n["err"])

        n = HL._cut_numbers(None, {"cut_src": str(SAMPLE), "cut_edits": BAD})
        check("坏单：err 带 C1 原话（越界 + 重叠）",
              "剪辑单过不了 C1" in n["err"] and "40-50" in n["err"], n["err"])
        check("坏单：不编段数（seg 留 0）", n["seg"] == 0, n["seg"])

        n = HL._cut_numbers(None, {"cut_edits": GOOD})
        check("没源片：err 说没有源片路径", n["err"] == "没有源片路径", n["err"])

        n = HL._cut_numbers(None, {"cut_src": str(SAMPLE) + ".nope", "cut_edits": GOOD})
        check("源片不存在：err 里带路径", "源片不存在" in n["err"], n["err"])

        n = HL._cut_numbers(None, {"cut_src": str(SAMPLE), "cut_edits": "  "})
        check("空单：err 说没有剪辑单", n["err"] == "没有剪辑单", n["err"])

        # 老目录：表单什么都不带也要能从 plan.json 里读出那张单
        d = tmp / "old"
        (d / "parts").mkdir(parents=True)
        (d / "plan.json").write_text(json.dumps({
            "src": str(SAMPLE), "edits_raw": GOOD,
            "ranges": [{"dur": 3.2}, {"dur": 4.2}, {"dur": 13.366}]},
            ensure_ascii=False), encoding="utf-8")
        n = HL._cut_numbers(d, {})
        check("老目录：退回 plan.json 那张单（3 段）", n["seg"] == 3, n)

        # P37 的体检也要跟着用同一份数
        p = HL._precheck("cut", "", {"cut_src": str(SAMPLE), "cut_edits": GOOD})
        check("体检：返回值带 plan 数（seg/want_sec）",
              (p.get("plan") or {}).get("seg") == 3
              and near((p.get("plan") or {}).get("want_sec"), 20.77), p.get("plan"))
        p2 = HL._precheck("talk", "", {})
        check("体检：别的支路 plan 是 None（不硬塞）", p2.get("plan") is None, p2.get("plan"))

        # 空目录 + 好单：该判 empty（不是"上次没跑完"）。
        # P38 实测踩过：剪辑单那两行状态是「—」，把 any_file 顶成 True → 误判 partial。
        empty_dir = tmp / "empty"
        empty_dir.mkdir()
        p3 = HL._precheck("cut", str(empty_dir), {"cut_src": str(SAMPLE), "cut_edits": GOOD})
        check("空目录+好单：判 empty（不是「上次没跑完」）",
              p3["verdict"] == "empty", (p3["verdict"], p3["title"]))

        print("\n── 2. 对账：没有记录就说没有 ──────────────────────")
        rec = HL._cut_reconcile(job(), None, {}, [], tally(), {}, tmp)
        check("老任务（无快照）：ok=False", rec["ok"] is False, rec)
        check("老任务：note 说清是 P38 之前跑的", "P38" in (rec.get("note") or ""), rec)
        rec = HL._cut_reconcile(job(), {"error": "precheck 炸了"}, {}, [], tally(), {}, tmp)
        check("快照出错：ok=False 且把错误带出来",
              rec["ok"] is False and "precheck 炸了" in (rec.get("note") or ""), rec)

        print("\n── 3. 对账：全对上 ───────────────────────────────")
        fin = {"dur": 20.79, "has_audio": True, "bytes": 2150000}
        rec = HL._cut_reconcile(job(), snap(), {}, ranges_of(3), tally(), fin, tmp)
        check("齐全：ok=True", rec["ok"] is True, rec)
        check("齐全：段数 ok", (row(rec, "seg") or {}).get("state") == "ok", rec["rows"])
        check("齐全：要多少 ok", (row(rec, "want") or {}).get("state") == "ok", rec["rows"])
        check("齐全：成片时长 ok", (row(rec, "final") or {}).get("state") == "ok", rec["rows"])
        check("齐全：音轨 ok", (row(rec, "audio") or {}).get("state") == "ok", rec["rows"])
        check("齐全：summary 说都兑现了", "兑现" in (rec.get("summary") or ""), rec.get("summary"))
        check("齐全：bad/warn 都是 0", rec["bad"] == 0 and rec["warn"] == 0, rec)
        # 任务成功状态在任务表里是 done；只认 ok 的话每条成功的片子都会假红（P38 实测）
        rec = HL._cut_reconcile(job(status="done"), snap(), {}, ranges_of(3), tally(), fin, tmp)
        check("齐全：status=done 也算跑通（不假红）",
              (row(rec, "verdict") or {}).get("state") == "ok", rec["rows"])

        print("\n── 4. 对账：话没兑现要红 ─────────────────────────")
        rec = HL._cut_reconcile(job(), snap(), {}, ranges_of(2), tally(), fin, tmp)
        check("段数不符：seg 判 bad", (row(rec, "seg") or {}).get("state") == "bad", rec["rows"])
        check("段数不符：summary 说 N 条没兑现", "没兑现" in (rec.get("summary") or ""), rec["summary"])

        rec = HL._cut_reconcile(job(), snap(want=20.77),
                                {}, ranges_of(3), tally(want=18.0, actual=18.0, final=18.0),
                                {"dur": 18.0, "has_audio": True}, tmp)
        check("要的秒数被改过：want 判 bad",
              (row(rec, "want") or {}).get("state") == "bad", rec["rows"])

        rec = HL._cut_reconcile(job(), snap(), {}, ranges_of(3),
                                tally(final=22.0, actual=22.0), {"dur": 22.0, "has_audio": True}, tmp)
        check("成片比单子长 1.2s：final 判 bad",
              (row(rec, "final") or {}).get("state") == "bad", rec["rows"])

        rec = HL._cut_reconcile(job(), snap(), {}, ranges_of(3), tally(),
                                {"dur": 20.79, "has_audio": False}, tmp)
        check("源片有音轨、成片静音：audio 判 bad",
              (row(rec, "audio") or {}).get("state") == "bad", rec["rows"])

        print("\n── 5. 对账：覆盖承诺 ─────────────────────────────")
        ov = tmp / "ov"
        (ov / "final").mkdir(parents=True)
        f = ov / "final" / "E01.mp4"
        f.write_bytes(b"x" * 100)
        st = f.stat()
        old = {"bytes": 100, "mtime": round(st.st_mtime, 3)}
        rec = HL._cut_reconcile(job(), snap(prev_final=old, verdict="warn",
                                            title="产物齐全，但有几处值得先看一眼"),
                                {}, ranges_of(3), tally(), {"dur": 20.79, "has_audio": True}, ov)
        check("说会覆盖、文件没变：overwrite 判 bad",
              (row(rec, "overwrite") or {}).get("state") == "bad", rec["rows"])
        time.sleep(0.02)
        f.write_bytes(b"y" * 4096)
        rec = HL._cut_reconcile(job(), snap(prev_final=old, verdict="warn",
                                            title="产物齐全，但有几处值得先看一眼"),
                                {}, ranges_of(3), tally(), {"dur": 20.79, "has_audio": True}, ov)
        check("说会覆盖、真的换成了新文件：overwrite 判 ok",
              (row(rec, "overwrite") or {}).get("state") == "ok", rec["rows"])
        f.unlink()
        rec = HL._cut_reconcile(job(), snap(prev_final=old), {}, ranges_of(3), tally(),
                                {"dur": 20.79, "has_audio": True}, ov)
        check("说会覆盖、成片却没了：overwrite 判 bad",
              (row(rec, "overwrite") or {}).get("state") == "bad", rec["rows"])

        print("\n── 6. 对账：体检判决的兑现 ───────────────────────")
        rec = HL._cut_reconcile(job(status="failed", finished="2026-12-22 09:00:05"),
                                snap(verdict="partial", title="这张单现在提交会被拒",
                                     gates=("剪辑单过不了 C1：第 3 条超出片长",)),
                                {}, [], tally(want=0, actual=0, final=0), {}, tmp)
        check("说会被拒、真没跑通：verdict 判 ok（说得对）",
              (row(rec, "verdict") or {}).get("state") == "ok", rec["rows"])
        rec = HL._cut_reconcile(job(), snap(verdict="partial", title="这张单现在提交会被拒",
                                            gates=("剪辑单过不了 C1：第 3 条超出片长",)),
                                {}, ranges_of(3), tally(),
                                {"dur": 20.79, "has_audio": True}, tmp)
        check("说会被拒、结果跑通了：verdict 判 warn（判据漂了）",
              (row(rec, "verdict") or {}).get("state") == "warn", rec["rows"])
        rec = HL._cut_reconcile(job(status="failed", finished="2026-12-22 09:00:03"),
                                snap(), {}, [], tally(want=0, actual=0, final=0), {}, tmp)
        check("说没问题、结果没跑通：verdict 判 bad",
              (row(rec, "verdict") or {}).get("state") == "bad", rec["rows"])

        print("\n── 7. 对账：耗时只作参考 ─────────────────────────")
        # 先在盘上造出"第 1 段 → 成片"之间 2s 的间隔，让 work 行有真数据可比
        tw = tmp / "tw"
        (tw / "parts").mkdir(parents=True)
        (tw / "final").mkdir()
        p1 = tw / "parts" / "01.mp4"
        p1.write_bytes(b"a" * 10)
        old_t = time.time() - 2
        os.utime(p1, (old_t, old_t))
        (tw / "final" / "E01.mp4").write_bytes(b"b" * 20)
        rec = HL._cut_reconcile(job(finished="2026-12-22 09:00:40"), snap(est=13),
                                {}, ranges_of(3), tally(),
                                {"dur": 20.79, "has_audio": True}, tw)
        check("切片 2s / 估 13s：work 判 ok",
              (row(rec, "work") or {}).get("state") == "ok", rec["rows"])
        check("墙钟 40s 只作 info（不拿它判切片快慢）",
              (row(rec, "wall") or {}).get("state") == "info", rec["rows"])
        check("墙钟行明说「慢不等于切片慢」",
              "不等于切片慢" in ((row(rec, "wall") or {}).get("note") or ""), rec["rows"])
        os.utime(p1, (time.time() - 200, time.time() - 200))
        rec = HL._cut_reconcile(job(), snap(est=13), {}, ranges_of(3), tally(),
                                {"dur": 20.79, "has_audio": True}, tw)
        check("切片慢了 15 倍：work 判 bad",
              (row(rec, "work") or {}).get("state") == "bad", rec["rows"])
        # 「没估计」和「估计不准」是两件事：新目录里还没 plan.json，
        # 旧实现 est_sec 恒 0，快照存下来跑完就永远没得对。
        pc = HL._precheck("cut", str(tmp / "no-such-dir"),
                          {"cut_src": str(SAMPLE), "cut_edits": GOOD})
        check("新目录 + 好单：体检也给出耗时估计",
              int((pc.get("predict") or {}).get("est_sec") or 0) > 0, pc.get("predict"))
        check("这个估计按「这张单 20.77s」算，约 13s",
              near((pc.get("predict") or {}).get("est_sec"), 13, 3),
              pc.get("predict"))
        rec = HL._cut_reconcile(job(finished="2026-12-22 09:00:20"),
                                {"predict": {"est_sec": 0}, "plan": {}, "alerts": []},
                                {}, ranges_of(3), tally(),
                                {"dur": 20.79, "has_audio": True}, tmp)
        check("估计为 0 时不画耗时行（不拿 0 当标准去判红）",
              row(rec, "work") is None and row(rec, "wall") is None, rec["rows"])

        # 「记录说的」不等于「盘上有的」：只拿 plan.json 比 plan.json 会判"全兑现"
        gone = tmp / "gone"
        (gone / "final").mkdir(parents=True)
        rec = HL._cut_reconcile(job(), snap(), {}, ranges_of(3), tally(),
                                {"dur": 20.79, "has_audio": True}, gone)
        check("plan 记着成片、盘上没有：final 判 bad",
              (row(rec, "final") or {}).get("state") == "bad", rec["rows"])
        check("那一行明说「不在盘上了」",
              "不在盘上" in ((row(rec, "final") or {}).get("note") or ""), rec["rows"])
        check("成片都不在了，就别再断言音轨对不对",
              row(rec, "audio") is None, rec["rows"])
        check("这时 summary 必须是「有 1 条没兑现」",
              rec["summary"] == "有 1 条没兑现", rec["summary"])

        print("\n── 8. 接线：快照要落、接口要给、页面要画 ──────────")
        sj = (src_path("handlers_jobs.py")).read_text(encoding="utf-8")
        check("提交时给 cut 存体检快照",
              'if lane == "cut":' in sj and 'job["precheck"] = {' in sj, "handlers_jobs")
        check("快照失败也照常提交（try/except 包住）",
              'job["precheck"] = {"error"' in sj, "handlers_jobs")
        check("快照里带 prev_final（覆盖对账要用）", '"prev_final": _prev_final' in sj, "")
        check("快照也落产出目录（任务表没有这一列，重启会丢）",
              'os.path.join(output_dir, "precheck.json")' in sj, "handlers_jobs")
        sl = src_path("handlers_lanes.py").read_text(encoding="utf-8")
        check("详情接口返回 reconcile",
              '"reconcile": _cut_reconcile(' in sl, "")
        check("详情页读不到内存快照时读盘上的 precheck.json",
              'out_dir / "precheck.json"' in sl, "handlers_lanes")
        check("成片只留在记录里也要报（plan 说有、盘上没有）",
              "但 final/E01.mp4 不在盘上" in sl, "handlers_lanes")
        js = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
        check("详情页画「体检说的 / 实际做的」", "体检说的 / 实际做的" in js, "")
        check("没有快照时明说「没有可对账的记录」", "没有可对账的记录" in js, "")
        check("页面读的是 d.reconcile（不是自己再算一遍）", "const rec = d.reconcile" in js, "")

    print("\n%d 项通过 / %d 项失败" % (OK[0], len(FAILS)))
    if FAILS:
        print("失败项：" + "；".join(FAILS))
    out = ROOT / "output" / "_tests" / "p38"
    out.mkdir(parents=True, exist_ok=True)
    (out / "selftest-reconcile.json").write_text(json.dumps(
        {"ok": OK[0], "fail": len(FAILS), "failed": FAILS,
         "at": time.strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False, indent=1),
        encoding="utf-8")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
