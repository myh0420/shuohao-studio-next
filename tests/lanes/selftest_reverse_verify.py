#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P12 单测：拆片支路的产物验真。

测 webapp/lanes/reverse.py 里三个新函数：
  probe_ok         probe.json 能不能沿用（内容自洽 + 量的是当前这条片）
  pace_ok          pace_baseline.json 能不能沿用（数值齐全 + 与 probe 同一份画像）
  checks_reverse   交付自检（原来只判"文件在、size>0"，坏文件也报「画像齐全」）

为什么要这层：R1/R2 原来的复用判据是「文件存在且非空」和「pace 比 probe 新」。
2026-12-21 实测两种坏形状都能骗过去：
  ① reverse_probe.py 最后一次性 write_text，停在中途 → 半截 JSON（size>0）；
  ② 参考片在同一路径被重新导出 → probe.json 比它旧，R1 仍说"已存在，不重算"。

直接跑：  python tests/lanes/selftest_reverse_verify.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "scripts"))

from lanes import reverse as rv  # noqa: E402

FAILS = []
CHECKS = [0]


def check(name, cond, detail=""):
    CHECKS[0] += 1
    if cond:
        print("  ok   %s" % name)
    else:
        FAILS.append("%s %s" % (name, detail))
        print("  FAIL %s %s" % (name, detail))


def _probe_doc(src="", shots=7, total=36.94, sheet=""):
    shots = int(shots)
    return {
        "version": 1,
        "src": str(src),
        "media": {"w": 1080, "h": 1920, "total_sec": total, "fps": 30, "has_audio": True},
        "cuts": [{"t": 3.0 * i} for i in range(max(0, shots - 1))],
        "cut_sources": {"scene": 5, "diff": 4, "merged": max(0, shots - 1)},
        "shots": [{"i": i + 1, "in": 3.0 * i, "out": 3.0 * (i + 1), "dur": 3.0}
                  for i in range(shots)],
        "shot_stats": {"count": shots, "avg": 3.0, "min": 3.0, "max": 3.0,
                       "p10": 2.5, "p50": 3.0, "p90": 3.5},
        "cut_rate_per_10s": [3, 3, 3],
        "silence": {"ratio": 0.1},
        "loudness": {"lufs": -14.2, "tp": -1.1},
        "speech": {"cps": 6.1, "chars": 900, "speech_sec": 148.0},
        "subtitle": {"file": "", "kind": "", "cues": 0},
        "sheet": str(sheet),
    }


def _pace_doc(probe, **over):
    st = probe.get("shot_stats") or {}
    ad = {"min_shot": 2.5, "max_shot": 3.5, "hook_cuts_20s": 6, "hook_cuts_3s": 1,
          "talk_rate": "+12%", "talk_rate_pct": 12.0, "talk_rate_source": "baseline",
          "talk_cps_hint": 6.1, "lufs_target": -14.2, "note": "x"}
    ad.update(over)
    return {
        "version": 1,
        "src": probe.get("src") or "",
        "total_sec": float((probe.get("media") or {}).get("total_sec") or 0),
        "shots": int(st.get("count") or 0),
        "avg_shot_sec": 3.0,
        "advice": ad,
    }


def _write(path, doc):
    Path(path).write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    return Path(path)


def _truncate_json(path, keep=0.5):
    """把 JSON 砍掉后半截：等价于 write_text 写到一半被停。"""
    p = Path(path)
    data = p.read_text(encoding="utf-8")
    p.write_text(data[:max(1, int(len(data) * keep))], encoding="utf-8")
    return p


def main():
    tmp = Path(tempfile.mkdtemp(prefix="p12-verify-"))
    src = tmp / "film.mp4"
    src.write_bytes(b"\x00" * 4096)          # 只要存在 + 有 mtime，不做解码
    probe_p = tmp / "probe.json"
    pace_p = tmp / "pace_baseline.json"

    doc = _probe_doc(src=src, shots=7)
    _write(probe_p, doc)

    print("\n── probe_ok：文件在 ≠ 文件能用 ──")
    ok, note = rv.probe_ok(probe_p, src)
    check("完整且对准当前片 → 可用", ok is True, note)
    check("说明里带镜数与时长", "7 镜" in note and "36.9" in note, note)
    check("不传 src 时只验内容", rv.probe_ok(probe_p)[0] is True)

    ok, note = rv.probe_ok(tmp / "nope.json")
    check("不存在的 probe → 不可用", ok is False, note)
    check("原因写「文件不存在」", "不存在" in note, note)

    empty = tmp / "empty.json"
    empty.write_bytes(b"")
    ok, note = rv.probe_ok(empty)
    check("空文件 → 不可用", ok is False, note)
    check("原因写「空的」", "空的" in note, note)

    trunc = _write(tmp / "trunc.json", doc)
    _truncate_json(trunc, 0.5)
    ok, note = rv.probe_ok(trunc, src)
    check("写了一半的 JSON → 不可用（本次要修的形状①）", ok is False, note)
    check("原因提示「写到一半」", "写到一半" in note, note)

    broken = _write(tmp / "nokey.json", {k: v for k, v in doc.items() if k != "shot_stats"})
    ok, note = rv.probe_ok(broken, src)
    check("缺 shot_stats → 不可用", ok is False, note)
    check("原因点名缺哪个键", "shot_stats" in note, note)

    bad_count = _write(tmp / "badcount.json", dict(doc, shot_stats=dict(doc["shot_stats"], count=9)))
    ok, note = rv.probe_ok(bad_count, src)
    check("镜数对不上（count=9 / shots=7）→ 不可用", ok is False, note)
    check("原因写「镜数对不上」", "镜数对不上" in note, note)

    zero = _write(tmp / "zero.json", dict(doc, media=dict(doc["media"], total_sec=0)))
    ok, note = rv.probe_ok(zero, src)
    check("没量出时长（0s）→ 不可用", ok is False, note)

    other_src = tmp / "other.mp4"
    other_src.write_bytes(b"\x00" * 4096)
    ok, note = rv.probe_ok(probe_p, other_src)
    check("probe 量的是另一条片 → 不可用", ok is False, note)
    check("原因点名那条片", "film.mp4" in note, note)

    now = Path(probe_p).stat().st_mtime
    os.utime(probe_p, (now - 300, now - 300))       # probe 比参考片旧 = 同路径换过内容
    ok, note = rv.probe_ok(probe_p, src)
    check("参考片比 probe 新 → 不可用（本次要修的形状②）", ok is False, note)
    check("原因写「参考片比 probe.json 新」", "参考片比" in note, note)
    os.utime(probe_p, (now + 60, now + 60))
    check("probe 比参考片新 → 可用", rv.probe_ok(probe_p, src)[0] is True)

    d_bytes = dict(doc, src_bytes=999999)
    _write(probe_p, d_bytes)
    ok, note = rv.probe_ok(probe_p, src)
    check("probe 记的字节数与参考片不符 → 不可用（copy 保留 mtime 也拦得住）",
          ok is False, note)
    check("原因写「不一致」", "不一致" in note, note)
    d_bytes2 = dict(doc, src_bytes=src.stat().st_size)
    _write(probe_p, d_bytes2)
    check("probe 记的字节数与参考片一致 → 可用", rv.probe_ok(probe_p, src)[0] is True)
    _write(probe_p, doc)

    print("\n── pace_ok：数值齐全 + 与 probe 同一份画像 ──")
    _write(pace_p, _pace_doc(doc))
    ok, note = rv.pace_ok(pace_p, doc)
    check("完整画像 → 可用", ok is True, note)
    check("说明里带镜长与语速", "2.50" in note and "+12%" in note, note)

    ok, note = rv.pace_ok(tmp / "nope-pace.json", doc)
    check("不存在 → 不可用", ok is False, note)

    tp = _write(tmp / "pace-trunc.json", _pace_doc(doc))
    _truncate_json(tp, 0.5)
    ok, note = rv.pace_ok(tp, doc)
    check("写了一半的画像 → 不可用", ok is False, note)

    noadv = _write(tmp / "pace-noadv.json", {k: v for k, v in _pace_doc(doc).items() if k != "advice"})
    ok, note = rv.pace_ok(noadv, doc)
    check("缺 advice → 不可用", ok is False, note)

    nolufs = _write(tmp / "pace-nolufs.json",
                    _pace_doc(doc, lufs_target=None))
    ok, note = rv.pace_ok(nolufs, doc)
    check("advice 缺 lufs_target → 不可用", ok is False, note)
    check("原因点名缺哪个键", "lufs_target" in note, note)

    inv = _write(tmp / "pace-inv.json", _pace_doc(doc, min_shot=9.0, max_shot=3.0))
    ok, note = rv.pace_ok(inv, doc)
    check("min_shot > max_shot → 不可用", ok is False, note)

    old = _write(tmp / "pace-old.json", dict(_pace_doc(doc), shots=11))
    ok, note = rv.pace_ok(old, doc)
    check("画像镜数 11 与 probe 7 对不上 → 不可用", ok is False, note)
    check("原因写「镜数」", "镜数" in note, note)

    dur = _write(tmp / "pace-dur.json", dict(_pace_doc(doc), total_sec=180.0))
    ok, note = rv.pace_ok(dur, doc)
    check("画像时长 180s 与 probe 36.9s 对不上 → 不可用", ok is False, note)

    print("\n── checks_reverse：交付自检不许说假话 ──")
    (tmp / "probe").mkdir(exist_ok=True)
    sheet = tmp / "probe" / "contact_sheet.jpg"
    sheet.write_bytes(b"\xff\xd8\xff" + b"\x00" * 2048)
    d2 = _probe_doc(src=src, shots=7, sheet=sheet)
    _write(probe_p, d2)
    _write(pace_p, _pace_doc(d2))
    steps = []
    rv.checks_reverse(steps, tmp)
    check("两份都好 → 自检 ok", steps and steps[-1]["status"] == "ok", str(steps[-1:]))
    check("文案带镜数 / 画像 / 接触表",
          all(k in (steps[-1].get("stdout") or "") for k in ("probe", "画像", "接触表")),
          steps[-1].get("stdout"))

    sheet.unlink()
    steps = []
    rv.checks_reverse(steps, tmp)
    check("接触表被删 → 自检 warn", steps[-1]["status"] == "warn", str(steps[-1:]))
    check("原因写「接触表不见了」", "接触表不见了" in (steps[-1].get("stderr") or ""),
          steps[-1].get("stderr"))

    d3 = _probe_doc(src=src, shots=7)
    _write(probe_p, d3)
    _truncate_json(probe_p, 0.5)
    steps = []
    rv.checks_reverse(steps, tmp)
    check("probe 写了一半 → 自检 warn（修前会报「画像齐全」）",
          steps[-1]["status"] == "warn", str(steps[-1:]))
    check("原因写「读不出来」", "读不出来" in (steps[-1].get("stderr") or ""),
          steps[-1].get("stderr"))

    _write(probe_p, d3)
    _write(pace_p, {k: v for k, v in _pace_doc(d3).items() if k != "advice"})
    steps = []
    rv.checks_reverse(steps, tmp)
    check("画像缺 advice → 自检 warn", steps[-1]["status"] == "warn", str(steps[-1:]))

    _write(pace_p, _pace_doc(d3))
    steps = [{"name": "R1 抽样分析", "status": "cancelled"}]
    rv.checks_reverse(steps, tmp)
    check("任务被取消 → 自检 skip，不判产物", steps[-1]["status"] == "skip", str(steps[-1:]))

    print("")
    if FAILS:
        print("REVERSE VERIFY UNIT: %d 项失败" % len(FAILS))
        for f in FAILS:
            print("   - " + f)
        return 1
    print("REVERSE VERIFY UNIT: ALL PASS（%d 项通过，0 项失败）" % CHECKS[0])
    return 0


if __name__ == "__main__":
    sys.exit(main())
