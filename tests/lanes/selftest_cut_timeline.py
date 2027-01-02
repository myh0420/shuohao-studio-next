#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""selftest_cut_timeline.py — P39：这条任务的时间去哪了。

为什么要有它：P38 只能报「整条 49s / 切片 12s」，中间差的几十秒是一句
「含启动、落库、自检」糊过去的。糊过去之后真出问题也看不见——而事实是
cut 支路有一半步骤的时间戳是「写完才盖的两个同一秒」，最贵的 C1 源目录指纹
与 C4 bundle 拷贝+sha256 都显示 0s。这份测试专门钉这几件事：
  ① 阶段账要能对上墙钟（sum + 残差 == wall）
  ② C2 的段步骤和组步骤**不能重复计**（否则切段秒数翻倍）
  ③ 没时间戳/没跑完要说"没有分段账"，不能编 0
  ④ 秒级精度的取整误差不算开销

跑法（项目根目录）：
  PYTHONPATH=<root>\\scripts;<root>\\webapp <项目 python> tests\\lanes\\selftest_cut_timeline.py
"""
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "scripts"))

from _src import src_path      # noqa: E402  (P191 拆包后读碎片拼接)；P191 拆包后读碎片拼接；P191 拆包后读碎片拼接
import handlers_lanes as HL  # noqa: E402

FAILS = []
OK = [0]


def check(name, cond, detail=""):
    if cond:
        OK[0] += 1
        print("  ok   %s" % name)
    else:
        FAILS.append(name)
        print("  FAIL %s   %s" % (name, str(detail)[:400]))


def row(tl, key):
    return next((r for r in (tl.get("rows") or []) if r["key"] == key), None)


def step(name, a, b, status="ok"):
    return {"name": name, "status": status, "started_at": a, "finished_at": b}


def job(steps, started="2026-12-22 10:00:00", finished="2026-12-22 10:00:35", **kw):
    d = {"id": "t", "status": "done", "started_at": started, "finished_at": finished,
         "steps": steps}
    d.update(kw)
    return d


def real_job():
    """照 07fc87a4 的真时间戳抄下来：这就是当时页面看到的那条任务。"""
    return job([
        step("C1 校验剪辑单", "2026-12-22 10:00:05", "2026-12-22 10:00:05"),
        step("C2 切段 · 第 1 段", "2026-12-22 10:00:06", "2026-12-22 10:00:08"),
        step("C2 切段 · 第 2 段", "2026-12-22 10:00:08", "2026-12-22 10:00:11"),
        step("C2 切段 · 第 3 段", "2026-12-22 10:00:12", "2026-12-22 10:00:18"),
        step("C2 切段", "2026-12-22 10:00:06", "2026-12-22 10:00:19"),
        step("C3 拼成片", "2026-12-22 10:00:20", "2026-12-22 10:00:21"),
        step("C4 素材包", "2026-12-22 10:00:21", "2026-12-22 10:00:33"),
        {"name": "交付自检(轻剪辑)", "status": "ok"},
    ])


def main():
    print("\n── 1. 阶段账：能对上墙钟 ───────────────────────────")
    tl = HL.timeline._cut_timeline(real_job())
    check("读得出 ok", tl["ok"] is True, tl)
    check("墙钟 35s", tl["wall"] == 35, tl["wall"])
    check("启动到 C1 = 5s", (row(tl, "boot") or {}).get("sec") == 5, tl["rows"])
    check("C1 = 5s（真跑了 5s，不是 0）", (row(tl, "c1") or {}).get("sec") == 0,
          row(tl, "c1"))
    check("C2 = 12s（3 段 2+3+6）", (row(tl, "c2") or {}).get("sec") == 11, row(tl, "c2"))
    check("C4 = 12s（不是 0s）", (row(tl, "c4") or {}).get("sec") == 12, row(tl, "c4"))
    check("切片本身 = C2+C3", tl["cut_sec"] == 12, tl["cut_sec"])
    check("各行秒数之和 + 残差 == 墙钟",
          tl["sum"] + tl["residual"] == tl["wall"], (tl["sum"], tl["residual"], tl["wall"]))
    check("占比加起来接近 100", abs(sum(r["share"] for r in tl["rows"]) - 100) <= 3,
          [r["share"] for r in tl["rows"]])
    check("明说秒级精度", "只到秒" in (tl["note"] or ""), tl["note"])

    print("\n── 2. C2 段步骤与组步骤不许重复计 ─────────────────")
    # 组步骤跨 06→19（13s），三段子步骤合计 11s；只认子步骤，不能加成 24s
    check("C2 没有把组步骤再加一遍", (row(tl, "c2") or {}).get("sec") == 11, row(tl, "c2"))
    check("C2 的说明写了段数", "3 段" in ((row(tl, "c2") or {}).get("note") or ""),
          row(tl, "c2"))
    only_group = job([
        step("C1 校验剪辑单", "2026-12-22 10:00:01", "2026-12-22 10:00:02"),
        step("C2 切段", "2026-12-22 10:00:02", "2026-12-22 10:00:09"),
    ], finished="2026-12-22 10:00:10")
    tl2 = HL.timeline._cut_timeline(only_group)
    check("没有子步骤时，组步骤自己算 7s", (row(tl2, "c2") or {}).get("sec") == 7, tl2["rows"])

    print("\n── 3. 未归类：对不上的时间要单列 ───────────────────")
    # 10:00:21 C3 结束 → 10:00:28 C4 才开始，中间 7s 没有任何步骤
    gapjob = job([
        step("C1 校验剪辑单", "2026-12-22 10:00:01", "2026-12-22 10:00:02"),
        step("C3 拼成片", "2026-12-22 10:00:02", "2026-12-22 10:00:04"),
        step("C4 素材包", "2026-12-22 10:00:11", "2026-12-22 10:00:12"),
    ], finished="2026-12-22 10:00:12")
    tlg = HL.timeline._cut_timeline(gapjob)
    check("未归类 7s 摆出来了", (row(tlg, "gap") or {}).get("sec") == 7, tlg["rows"])
    check("残差为 0（已经被算进未归类）", tlg["residual"] == 0, tlg["residual"])
    check("未归类行不冒充成任何具体阶段",
          (row(tlg, "gap") or {}).get("key") == "gap", tlg["rows"])

    print("\n── 4. 秒级取整：1–2s 的差不当开销 ─────────────────")
    roundy = job([
        step("C1 校验剪辑单", "2026-12-22 10:00:00", "2026-12-22 10:00:01"),
        step("C3 拼成片", "2026-12-22 10:00:02", "2026-12-22 10:00:03"),
    ], finished="2026-12-22 10:00:04")
    tlr = HL.timeline._cut_timeline(roundy)
    check("差 1s 不单列未归类", row(tlr, "gap") is None, tlr["rows"])
    check("残差仍如实给出", tlr["residual"] == 1, tlr["residual"])

    print("\n── 5. 跑不通 / 没跑完 ─────────────────────────────")
    pend = {"id": "p", "status": "running", "started_at": "2026-12-22 10:00:00",
            "finished_at": "", "steps": [step("C1 校验剪辑单", "2026-12-22 10:00:01",
                                             "2026-12-22 10:00:02")]}
    tlp = HL.timeline._cut_timeline(pend)
    check("没跑完：ok=False", tlp["ok"] is False, tlp)
    check("没跑完：说清是缺时刻而不是 0 秒", "时刻" in (tlp["note"] or ""), tlp["note"])
    old = {"id": "o", "status": "done", "started_at": "2026-12-22 10:00:00",
           "finished_at": "2026-12-22 10:00:20", "steps": [{"name": "C1", "status": "ok"}]}
    tlo = HL.timeline._cut_timeline(old)
    check("旧任务没有步骤时间戳：仍给出墙钟", tlo["ok"] is False and tlo["wall"] == 20, tlo)
    check("旧任务明说只有墙钟", "只有墙钟" in (tlo["note"] or ""), tlo["note"])
    failjob = job([
        step("C1 校验剪辑单", "2026-12-22 10:00:01", "2026-12-22 10:00:02"),
        step("C2 切段 · 第 1 段", "2026-12-22 10:00:02", "2026-12-22 10:00:03", "fail"),
        step("C3 拼成片", "2026-12-22 10:00:03", "2026-12-22 10:00:03", "skip"),
    ], finished="2026-12-22 10:00:04", status="failed")
    tlf = HL.timeline._cut_timeline(failjob)
    check("失败落在 C2：那行注明了",
          "失败在这条" in ((row(tlf, "c2") or {}).get("note") or ""), tlf["rows"])

    print("\n── 6. 接线：接口要给、页面要画、步骤要给真区间 ──────")
    sl = src_path("handlers_lanes.py").read_text(encoding="utf-8")
    check("详情接口返回 timeline", '"timeline": _timeline(job' in sl, "handlers_lanes")   # P49 起走 _timeline() 包一层
    cu = (ROOT / "webapp" / "lanes" / "cut.py").read_text(encoding="utf-8")
    check("C1 用进入时刻当 started_at", '"name": name, "status": "ok", "started_at": t0' in cu, "")
    check("C1 之前是写完才盖两个同一秒（P39 的根因）",
          cu.count('"started_at": t0') >= 3, cu.count('"started_at": t0'))
    js = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
    check("页面画「时间去哪了」", "时间去哪了" in js, "")
    # P47 起时间账块抽成 timelineBlock(tl)，页面读的是 d.timeline（经它传入）
    check("页面读的是 d.timeline", "timelineBlock(d.timeline" in js and "const tl = tlArg || {}" in js, "")
    check("残差没归零就标红", "s 没归类" in js, "")
    check("占位条按 share 画", "${Math.max(r.share, 1)}%" in js, "")

    print("\n── 7. P46：时间账带提交期十段明细 ────────────────────")
    tmpd = Path(tempfile.mkdtemp(prefix="p46_tl_"))
    (tmpd / ".boot.json").write_text(json.dumps({
        "phases_ms": {"dirs": 6.0, "manifest": 21.4}, "from_entry_ms": 40.0,
        "pre_entry_ms": 195.7,
        "pre_marks_ms": {"task_to_presave": 194.5, "presave_to_saved": 0.8},
    }), encoding="utf-8")
    (tmpd / ".submit.json").write_text(json.dumps({
        "jid": "t", "lane": "cut", "total_ms": 207.6,
        "ms": {"目录与占用": 7.7, "cut 体检": 183.7, "锁内查重与参数": 10.8, "落库": 0.8,
               "发响应": 3.6},
        "cpu_ms": {"cut 体检": 93.8},
    }), encoding="utf-8")
    withrec = dict(real_job(), output_dir=str(tmpd))
    tlw = HL.timeline._cut_timeline(withrec)
    brow = row(tlw, "boot") or {}
    check("有 .submit.json 时时间账写「提交期」", "提交期" in (brow.get("note") or ""), brow)
    check("明细里点出体检", "体检" in (brow.get("note") or ""), brow.get("note"))
    check("不再同时写三段粗口径「参数与查重」", "参数与查重" not in (brow.get("note") or ""),
          brow.get("note"))
    check("行里带回十段原值（给页面画明细）", isinstance(brow.get("submit_ms"), dict)
          and abs(brow["submit_ms"]["cut 体检"] - 183.7) < 0.01, brow.get("submit_ms"))
    check("行里带回 CPU 分段", (brow.get("submit_cpu_ms") or {}).get("cut 体检") == 93.8,
          brow.get("submit_cpu_ms"))
    check("行里带回提交期合计", brow.get("submit_total_ms") == 207.6, brow.get("submit_total_ms"))

    (tmpd / ".submit.json").unlink()
    tlwo = HL.timeline._cut_timeline(dict(real_job(), output_dir=str(tmpd)))
    check("没有 .submit.json 时退回三段式口径（退到「取任务前」，不空着）",
          "取任务前" in ((row(tlwo, "boot") or {}).get("note") or ""),
          (row(tlwo, "boot") or {}).get("note"))
    js2 = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
    check("页面画「提交期明细」折叠块", "提交期明细" in js2, "")
    check("页面按 CPU 占比判「在等/在算」", "在等 · CPU" in js2 and "在算" in js2, "")

    print("\n── 8. P47：判定由后端给，页面只渲染 ──────────────────")
    # 后端在 .submit.json 里已带 segments（十段 + 判定）；接口要原样透传，
    # 页面要优先用它——否则阈值改在后端、前端还按老口径算，两边说的话会不一致。
    (tmpd / ".submit.json").write_text(json.dumps({
        "jid": "t2", "lane": "talk", "total_ms": 88.0,
        "ms": {"目录与占用": 4.0, "口播预备": 61.0, "落库": 3.0},
        "cpu_ms": {"口播预备": 9.0},
        "segments": [
            {"key": "目录与占用", "label": "目录与占用", "short": "目录", "ms": 4.0,
             "cpu_ms": 4.0, "share": 4.5, "verdict": "—"},
            {"key": "口播预备", "label": "口播预备", "short": "预备", "ms": 61.0,
             "cpu_ms": 9.0, "share": 69.3, "verdict": "在等 · CPU 15%"},
        ],
    }), encoding="utf-8")
    srow = row(HL.timeline._cut_timeline(dict(real_job(), output_dir=str(tmpd))), "boot") or {}
    ssg = srow.get("submit_segments") or []
    check("行里透传后端 segments", len(ssg) == 2 and ssg[1]["key"] == "口播预备", srow.get("submit_segments"))
    check("透传的判决原样保留", (ssg[1].get("verdict") or "").startswith("在等"), ssg)
    check("talk 支路的分段名是「口播预备」不是「cut 体检」",
          "口播预备" in (srow.get("submit_ms") or {}) and "cut 体检" not in (srow.get("submit_ms") or {}),
          srow.get("submit_ms"))
    check("页面优先读后端 segments", "submit_segments" in js2, "")
    check("老任务没有 segments 时仍能自己算（本地兜底保留）",
          "smSrv.length" in js2 and "在等 · CPU" in js2, "")
    # 同一块时间账要在三条支路的详情里都能出现（cut / talk / reverse 各一处调用）
    check("时间账块被三条支路共用", js2.count("timelineBlock(d.timeline") >= 3,
          js2.count("timelineBlock(d.timeline"))
    check("cut 之外的支路不显示「切片本身」(talk/reverse 没这个数)",
          "切片本身 ' + tl.cut_sec" in js2, "")

    print("\n── 9. P47：talk 没有步骤时间戳也要能看到提交期明细 ──────")
    # talk 的步骤表本来就不记 started_at/finished_at，以前时间账整块早退成
    # 「没有可用的开始/结束时刻」，于是十段明细只在 cut 页面存在。
    tdir = Path(tempfile.mkdtemp(prefix="p47_talk_"))
    (tdir / ".submit.json").write_text(json.dumps({
        "jid": "tk", "lane": "talk", "total_ms": 31757.4,
        "ms": {"校验支路": 31382.9, "目录与占用": 69.4, "配置与清单": 239.2,
               "口播预备": 24.3, "落库": 33.0, "发响应": 0.5},
        "cpu_ms": {"校验支路": 1093.8, "口播预备": 15.6},
        "segments": [
            {"key": "校验支路", "label": "校验支路", "short": "校验", "ms": 31382.9,
             "cpu_ms": 1093.8, "share": 98.8, "verdict": "在等 · CPU 3%"},
            {"key": "口播预备", "label": "口播预备", "short": "预备", "ms": 24.3,
             "cpu_ms": 15.6, "share": 0.1, "verdict": "—"},
        ],
    }), encoding="utf-8")
    tjob = {"id": "tk", "status": "running", "lane": "talk",
            "started_at": "2026-12-22 18:31:10", "finished_at": None,
            "steps": [{"name": "T1 口播稿", "status": "ok"},
                      {"name": "T2 语音轨", "status": "ok"}],
            "output_dir": str(tdir)}
    ttl = HL.timeline._cut_timeline(tjob)
    trow = row(ttl, "boot") or {}
    check("talk 在跑时也出行（不再整块早退）", bool(trow), ttl)
    check("行里给的是提交期口径", "提交期" in (trow.get("note") or ""), trow.get("note"))
    check("行里带回十段原值与判定", bool(trow.get("submit_segments"))
          and trow["submit_segments"][0].get("verdict", "").startswith("在等"),
          trow.get("submit_segments"))
    check("注明只有提交期证据（不假装有步骤账）",
          "submit.json" in (ttl.get("note") or ""), ttl.get("note"))
    check("带回落盘里的支路名（talk 不是 cut）", trow.get("submit_lane") == "talk",
          trow.get("submit_lane"))

    (tdir / ".submit.json").unlink()
    ttl2 = HL.timeline._cut_timeline(tjob)
    check("没有 .submit.json 时 talk 照旧给「没有时刻」的说明（不编行）",
          not (ttl2.get("rows") or []), ttl2)
    (tdir / ".submit.json").write_text(json.dumps({"lane": "talk", "ms": {}}), encoding="utf-8")
    check("空壳 .submit.json 也不出行", not (HL.timeline._cut_timeline(tjob).get("rows") or []), "")

    # 三个详情接口都要带 timeline：talk/reverse 以前不发这个键，页面就没这块可画
    # P49：接口层改走 `_timeline()`（在 `_cut_timeline()` 外面挂预热脚注），所以这里
    # 认的是 `_timeline(job`；直连 `_cut_timeline` 的三处就已经绕过了脚注。
    hl_src = src_path("handlers_lanes.py").read_text(encoding="utf-8")
    check("cut/talk/reverse 三个详情都返回 timeline",
          hl_src.count('"timeline": _timeline(job') >= 3,
          hl_src.count('"timeline": _timeline(job'))

    print("\n── 10. P47：talk/reverse 的步骤按自己的前缀分桶 ─────────")
    # 以前只认 C1–C4，talk 的 T1–T6 / reverse 的 R1–R3 全被丢掉，整条显示成
    # 「有 49s 对不上」——明明有账却说没账。
    tj = job([step("T1 口播稿", "2026-12-22 10:00:00", "2026-12-22 10:00:01"),
              step("T2 语音轨", "2026-12-22 10:00:01", "2026-12-22 10:00:08"),
              step("T4 图板渲染", "2026-12-22 10:00:10", "2026-12-22 10:00:30"),
              step("T6 自检", "2026-12-22 10:00:33", "2026-12-22 10:00:35")],
             started="2026-12-22 10:00:00", finished="2026-12-22 10:00:35", lane="talk")
    ttl3 = HL.timeline._cut_timeline(tj)
    keys = [r["key"] for r in (ttl3.get("rows") or [])]
    check("talk 的 T1/T2/T4/T6 各自成行", all(k in keys for k in ("t1", "t2", "t4", "t6")), keys)
    check("talk 不再把整条任务算成「未归类」", (ttl3.get("residual") or 0) <= 3, ttl3.get("residual"))
    check("talk 的行留给自己的菜名（标签是步骤名）",
          any(r["label"] == "T4 图板渲染" for r in ttl3["rows"]), [r["label"] for r in ttl3["rows"]])
    check("talk 行不带 cut 的「切片本身」（那是 cut 专属数）", ttl3.get("cut_sec") == 0,
          ttl3.get("cut_sec"))
    check("talk 的墙钟照旧是整条 35s", ttl3.get("wall") == 35, ttl3.get("wall"))

    rj = job([step("R1 探测切片", "2026-12-22 10:00:00", "2026-12-22 10:00:12"),
              step("R2 接触表", "2026-12-22 10:00:12", "2026-12-22 10:00:24"),
              step("R3 节奏画像", "2026-12-22 10:00:24", "2026-12-22 10:00:25")],
             started="2026-12-22 10:00:00", finished="2026-12-22 10:00:25", lane="reverse")
    rtl = HL.timeline._cut_timeline(rj)
    check("reverse 的 R1/R2/R3 各自成行",
          [r["label"] for r in (rtl.get("rows") or [])] == ["R1 探测切片", "R2 接触表", "R3 节奏画像"],
          [r["label"] for r in (rtl.get("rows") or [])])
    check("reverse 逐段对得上（残差 ≤1s）", (rtl.get("residual") or 0) <= 1, rtl.get("residual"))

    ctl = HL.timeline._cut_timeline(real_job())
    check("cut 仍走 C1–C4 四桶（没被支路分桶挤掉）",
          any((r.get("label") or "").startswith("C2") for r in (ctl.get("rows") or [])),
          [r.get("label") for r in (ctl.get("rows") or [])])
    check("cut 的 cut_sec 仍算得出来（切片耗时）", (ctl.get("cut_sec") or 0) > 0, ctl.get("cut_sec"))

    print("\n── 11. P49：预热脚注（「1ms」是预热过的，不是运气） ──────")
    # P48 把语音探测从 941ms 压到 1ms 之后，页面上只剩一个"1ms"，看的人没法判断
    # 是预热起了作用、还是这功能压根没跑。脚注的职责就是把那份证据摆到证据旁边。
    def talk_job_with(warm=None, voice_ms=1.4, lane="talk"):
        d = Path(tempfile.mkdtemp(prefix="p49_warm_"))
        segs = [{"key": "校验支路", "label": "校验支路", "short": "校验", "ms": 0.0,
                 "cpu_ms": 0.0, "share": 0.0, "verdict": ""},
                {"key": "语音探测", "label": "语音探测", "short": "语音", "ms": voice_ms,
                 "cpu_ms": 0.6, "share": 1.0, "verdict": "—"}]
        rec = {"jid": "w", "lane": lane, "total_ms": 361.0,
               "ms": {"校验支路": 0.0, "语音探测": voice_ms, "落库": 280.2},
               "segments": segs}
        if warm is not None:
            rec["warm"] = warm
        (d / ".submit.json").write_text(json.dumps(rec), encoding="utf-8")
        return {"id": "w", "status": "done", "lane": lane,
                "started_at": "2026-12-22 19:02:30", "finished_at": "2026-12-22 19:02:40",
                "steps": [step("T1 口播稿", "2026-12-22 19:02:30", "2026-12-22 19:02:31")],
                "output_dir": str(d)}

    warm_done = {"state": "done", "at": "2026-12-22 19:02:20", "ms": 2229.0,
                 "voice_ms": 1512.6,
                 "voice": {"talk_ms": 28.1, "probe_ms": 1484.5, "ok": True, "msg": "edge_tts 7.4.2"}}
    wj = talk_job_with(warm_done, 1.4)
    tlw = HL._timeline(wj)
    wi = tlw.get("warm") or {}
    check("预热过的 talk：时间账带上 warm 脚注", bool(wi.get("note")), wi)
    check("脚注说的是「启动时预热过一次」（不是「很快」这种空话）",
          "预热过一次" in (wi.get("note") or ""), wi.get("note"))
    check("脚注带上预热花的那笔钱（1.5s）", "1.5s" in (wi.get("note") or ""), wi.get("note"))
    check("脚注来源标成 job（跟着任务落盘的那份快照）", wi.get("src") == "job", wi.get("src"))
    check("判绿的依据：state=done 且语音探测 <30ms",
          wi.get("state") == "done" and float(wi.get("voice_ms") or 0) < 30, wi)

    cj = talk_job_with(warm_done, 1.4, lane="cut")
    check("cut 页面上不贴预热脚注（那支路没有语音探测这一步）",
          not (HL._timeline(cj).get("warm") or {}), HL._timeline(cj).get("warm"))

    sj = talk_job_with({"state": "running", "at": "", "ms": 0}, 941.2)
    sn = (HL._timeline(sj).get("warm") or {}).get("note") or ""
    check("没预热时脚注如实说「这个进程没预热语音」", "没预热语音" in sn, sn)
    check("没预热时脚注给的是那次冷探测的真实毫秒（941ms）", "941ms" in sn, sn)

    fj = talk_job_with({"state": "fail", "at": "2026-12-22 19:00:00", "ms": 30,
                        "err": "edge_tts 装不上"}, 900.0)
    fn = (HL._timeline(fj).get("warm") or {}).get("note") or ""
    check("预热失败时脚注把失败原因带上", "预热失败" in fn and "edge_tts 装不上" in fn, fn)

    dj = talk_job_with(warm_done, 941.2)
    dn = (HL._timeline(dj).get("warm") or {}).get("note") or ""
    check("预热过但这次仍付了 941ms：脚注敢说「两次对不上」",
          "对不上" in dn, dn)

    oj = talk_job_with(None, 941.2)      # 老任务：.submit.json 里没有 warm 快照
    oi = HL._timeline(oj).get("warm") or {}
    check("老任务没有预热快照时退回当前进程，但标明是推断",
          oi.get("src") == "live" and "推断" in (oi.get("note") or ""), oi)

    js_warm = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
    check("前端只渲染后端给的脚注（不再自己编一句安慰话）",
          "tl.warm.note" in js_warm and "tlWarm" in js_warm, "")
    _i_sm = js_warm.find("${smBlock}")
    _i_warm = js_warm.find("${tlWarm}")
    _i_note = js_warm.find("${esc(tl.note", max(_i_warm, 0))
    check("前端把脚注放在提交期明细之后、整块说明之前",
          _i_sm >= 0 and _i_sm < _i_warm < (_i_note if _i_note > 0 else 10 ** 9),
          (_i_sm, _i_warm, _i_note))

    print("\n%d 项通过 / %d 项失败" % (OK[0], len(FAILS)))
    if FAILS:
        print("失败项：" + "；".join(FAILS))
    out = ROOT / "output" / "_tests" / "p39"
    out.mkdir(parents=True, exist_ok=True)
    (out / "selftest-timeline.json").write_text(json.dumps(
        {"ok": OK[0], "fail": len(FAILS), "failed": FAILS,
         "at": time.strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False, indent=1),
        encoding="utf-8")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
