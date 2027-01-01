#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P0 验收：talk 支路端到端冒烟（真跑子进程 + Pillow + ffmpeg）。

覆盖四件事（方案 §11 的 1/2/3/4）：
  1. 全链跑通：T1→T6，产出 narration/voice/shot_plan/frames/final E01.mp4；
  2. 音画对齐：mp4 实测时长 ≈ voice.total_sec；句覆盖率 100%；
  3. 取消：job 标记 _cancel 后，Step 边界立刻中断且不产生半成品；
  4. 续跑：resume=True 再跑一次，六步全部 skip（不重烧）。

直接跑：  python tests/smoke_talk_lane.py
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "scripts"))

SAMPLE = (
    "二〇一六年冬天，城西那间录音棚里只留了一台老式卡座。"
    "技术员把磁带倒回第四分十二秒，听见背景里有一声很轻的咳嗽。"
    "那不是配音演员的声音，现场也没有第三个人。"
    "换句话说，这盘母带在送审之前，被人重新录过一遍。"
    "第一种可能，是剪辑师为了遮盖杂音，顺手补录了环境声。"
    "第二种可能，是他根本不知道那一段里藏着另一条声纹。"
    "我们对比了三段频谱，重合度只有百分之四十七。"
    "这个数字很尴尬：它既不像同一个人，也不像完全的陌生人。"
    "「他说话的时候，喉咙里像卡着一粒沙子。」鉴定人这样描述。"
    "最后我们把磁带放进恒温箱，等了整整六个小时。"
    "磁带转起来的那一刻，所有人都听见了第二个呼吸。"
    "案子到这里，其实才刚刚开始。"
)

FAILS = []


def check(name, cond, detail=""):
    print(("  ok   " if cond else "  FAIL ") + name + ((" " + detail) if detail else ""))
    if not cond:
        FAILS.append(name + " " + detail)


def ffprobe_dur(path):
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                            "-of", "default=nw=1:nk=1", str(path)],
                           capture_output=True, text=True, timeout=60,
                           encoding="utf-8", errors="replace")
        return float((r.stdout or "0").strip() or 0)
    except Exception:
        return 0.0


def run_once(out_dir, cfg, text=SAMPLE, resume=False, job_id=None, cb=None):
    import server
    return server.run_lane("talk", text, str(out_dir), cfg, None,
                           progress_callback=cb, resume=resume, job_id=job_id)


def main():
    import server  # noqa: F401  导入一次，确认服务端依赖链没被改坏

    stamp = time.strftime("%Y%m%d-%H%M%S")
    out_dir = ROOT / "output" / "_tests" / ("talk-p0-" + stamp)
    cfg = {
        "talk_engine": "stub",
        "talk_voice": "zh-CN-YunxiNeural",
        "talk_cps": 5.6,
        "talk_gap": 0.18,
        "talk_style": "mystery-dossier",
        "aspect_ratio": "16:9",
    }

    shots_seen = {"max": 0}
    def cb(steps):
        shots_seen["max"] = max(shots_seen["max"], len(steps))

    print("[1] 全链跑通 →", out_dir)
    t0 = time.time()
    res = run_once(out_dir, cfg, cb=cb)
    cost = time.time() - t0

    steps = res.get("steps") or []
    print("    步骤：")
    for s in steps:
        print("      %-12s %-8s %s" % (s.get("name", ""), s.get("status", ""),
                                       (s.get("stdout") or s.get("stderr") or "")[:70]))
    check("无致命错误", not res.get("errors"), str(res.get("errors")))
    check("六步齐全", len([s for s in steps if s.get("name", "").startswith("T")]) >= 6,
          "实际 %d" % len(steps))
    check("全部 ok/warn（无 fail）",
          all(s.get("status") in ("ok", "warn", "skip") for s in steps),
          str([(s.get("name"), s.get("status")) for s in steps if s.get("status") not in ("ok", "warn", "skip")]))
    check("进度回调被多次调用", shots_seen["max"] >= 3, "max steps=%d" % shots_seen["max"])

    for f in ("narration.json", "voice.json", "shot_plan.json",
              "frames/frames.json", "final/E01.mp4", "talk_report.json", ".lane"):
        check("产物存在 %s" % f, (out_dir / f).exists())

    voice = json.loads((out_dir / "voice.json").read_text(encoding="utf-8"))
    plan = json.loads((out_dir / "shot_plan.json").read_text(encoding="utf-8"))
    mp4 = out_dir / "final" / "E01.mp4"
    dur = ffprobe_dur(mp4) if mp4.exists() else 0.0
    print("    句数=%d 镜头=%d 音轨=%.2fs 成片=%.2fs 耗时=%.1fs"
          % (len(voice.get("sentences") or []), len(plan.get("shots") or []),
             voice.get("total_sec") or 0, dur, cost))
    check("成片时长≈音轨（±0.35s）", abs(dur - float(voice.get("total_sec") or 0)) <= 0.35,
          "%.3f vs %.3f" % (dur, voice.get("total_sec") or 0))
    check("成片 > 200KB", mp4.exists() and mp4.stat().st_size > 200 * 1024)

    from talk_core import validate_plan
    probs = validate_plan(plan, voice)
    check("音画对齐校验通过", not probs, str(probs))

    print("[2] 续跑：resume=True 时 T1–T5 应全部 skip（T6 自检按设计每次重跑）")
    t1 = time.time()
    res2 = run_once(out_dir, cfg, resume=True)
    steps2 = res2.get("steps") or []
    by_name = {s.get("name"): s.get("status") for s in steps2}
    skipped = [n for n, st in by_name.items() if st == "skip"]
    print("    步骤：%s" % ", ".join("%s=%s" % (n, st) for n, st in by_name.items()))
    check("T1–T5 全部 skip", all(by_name.get(n) == "skip"
                                for n in ("T1 口播稿", "T2 语音轨", "T3 图形编排",
                                          "T4 图板渲染", "T5 合成")), str(by_name))
    check("skip 数 >= 5", len(skipped) >= 5, "skip=%d" % len(skipped))
    check("T6 自检仍执行", by_name.get("T6 自检") in ("ok", "warn"), str(by_name.get("T6 自检")))
    check("续跑变快（< 首跑一半）", (time.time() - t1) < max(3.0, cost / 2),
          "%.1fs" % (time.time() - t1))

    print("[3] 取消：任务标记 _cancel 后 Step 边界即中断")
    import job_runtime as jr
    jobs_dir = ROOT / "webapp" / ".jobs"
    jobs_dir.mkdir(parents=True, exist_ok=True)   # 独立跑测试时 jobdb 未绑定，避免镜像写失败
    jid = "cancel-test-%s" % stamp
    with jr.jobs_lock:
        jr.jobs[jid] = {"id": jid, "_cancel": True, "status": "running"}
    out_dir2 = ROOT / "output" / "_tests" / ("talk-cancel-" + stamp)
    res3 = run_once(out_dir2, cfg, job_id=jid)
    steps3 = res3.get("steps") or []
    print("    步骤：%s" % ", ".join("%s=%s" % (s.get("name"), s.get("status")) for s in steps3))
    check("取消后无 ok 步骤",
          not any(s.get("status") in ("ok", "running") for s in steps3),
          str([(s.get("name"), s.get("status")) for s in steps3]))
    check("取消后未产出成片", not (out_dir2 / "final" / "E01.mp4").exists())
    with jr.jobs_lock:
        jr.jobs.pop(jid, None)
    for p in jobs_dir.glob("_*%s*" % jid):
        try:
            p.unlink()
        except Exception:
            pass

    print()
    if FAILS:
        print("FAILED %d 项：" % len(FAILS))
        for f in FAILS:
            print("  - " + f)
        return 1
    print("P0 SMOKE: ALL PASS")
    print("样例目录：%s" % out_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
