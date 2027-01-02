#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⑩ 漂移检测超时三件套回归：逐组落盘 / 断点续跑 / 进度续期 / 不假绿。

全部使用临时合成数据（假帧图 + 假圣经卡 + --dry-run），不联网、不依赖任何小说。
"""
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "webapp")]

from job_runtime import run_checked  # noqa: E402

passed = 0
failed = []


def check(cond, label, detail=""):
    global passed
    if cond:
        passed += 1
    else:
        failed.append(label + (" :: " + detail if detail else ""))


NODE = "node"
QC = ROOT / "skills" / "character-qc" / "scripts" / "character-qc.mjs"
OUT_DIR = ROOT / "output"
OUT_DIR.mkdir(exist_ok=True)

with tempfile.TemporaryDirectory(dir=str(OUT_DIR), prefix="selftest-qc-") as td:
    tmp = Path(td)
    cast = tmp / "cast" / "甲" / "default"
    cast.mkdir(parents=True)
    (cast.parent / "asset.json").write_text(
        json.dumps({"id": "C01", "name": "甲"}, ensure_ascii=False), encoding="utf-8")
    (cast / "ten-view.v1.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)

    frames = tmp / "frames" / "E01"
    frames.mkdir(parents=True)
    names = ["E01-01-c1.png", "E01-02-c1.png"]
    for n in names:
        (frames / n).write_bytes(b"\x89PNG\r\n\x1a\n" + b"1" * 64)
    manifest = tmp / "qc-manifest.json"
    manifest.write_text(json.dumps({n: ["甲"] for n in names}, ensure_ascii=False), encoding="utf-8")
    out = tmp / "qc-results.json"
    marker = tmp / "qc-results.json.complete"

    base = [NODE, str(QC), "scan", str(frames), "--char-refs", str(tmp / "cast"),
            "--manifest", str(manifest), "--manifest-only", "--dry-run",
            "--concurrency", "2", "--out", str(out)]

    # [1] 正常跑完：结果 + 完成标记
    r = subprocess.run(base, capture_output=True, text=True, cwd=str(ROOT), timeout=60)
    check(r.returncode == 0, "dry-run scan 成功", (r.stderr or "")[:200])
    rows = json.loads(out.read_text(encoding="utf-8")) if out.exists() else []
    check(len(rows) == 2 and all(x.get("dryRun") for x in rows), "两组结果都落盘", str(rows)[:200])
    check(marker.exists(), "整步跑完才写 .complete 标记")

    # [2] 模拟被看门狗打断：只留一组结果、没有完成标记 → --resume 跳过已完成组
    partial = [rows[0]]
    out.write_text(json.dumps(partial, ensure_ascii=False), encoding="utf-8")
    marker.unlink()
    r2 = subprocess.run(base + ["--resume"], capture_output=True, text=True,
                        cwd=str(ROOT), timeout=60)
    check(r2.returncode == 0, "续跑成功", (r2.stderr or "")[:200])
    check("跳过 1/2" in (r2.stdout or ""), "续跑跳过已完成组", (r2.stdout or "")[:300])
    rows2 = json.loads(out.read_text(encoding="utf-8"))
    check(len(rows2) == 2, "续跑后结果补齐", str(rows2)[:200])
    check(marker.exists(), "续跑完成后补写 .complete 标记")

# [3] 有进度时按 idle 续期：固定预算 1s 也不该杀掉持续出结果的 1.4s 步骤
prog = ("import time;print('[1/2] a',flush=True);time.sleep(0.6);"
        "print('[2/2] b',flush=True);time.sleep(0.3)")
t0 = time.monotonic()
r3 = run_checked(None, [sys.executable, "-c", prog], timeout=1,
                 progress_idle_timeout=4, progress_label="selftest")
elapsed = time.monotonic() - t0
check(r3.returncode == 0 and elapsed > 1.0, "有进度不会被固定预算误杀",
      "rc=%s elapsed=%.2f" % (r3.returncode, elapsed))

# [4] 没有任何新结果时仍按 idle 杀掉，并报真实等待时长
prog2 = "import time;print('[1/3] a',flush=True);time.sleep(5)"
t1 = time.monotonic()
try:
    run_checked(None, [sys.executable, "-c", prog2], timeout=1,
                progress_idle_timeout=2, progress_label="selftest")
    check(False, "无进展时判超时", "没有抛 TimeoutExpired")
except subprocess.TimeoutExpired as e:
    waited = time.monotonic() - t1
    # P188：上限从 4.0 放宽到 4.9。这条本来是负载敏感的红点 —— idle 只有 2s，判据却要求
    # 2.0~4.0 之间落点，机器一忙（进程启动 + 看门狗轮询各占几十毫秒到几百毫秒）就假红。
    # 上限仍然卡在「被杀的进程自己要睡 5 秒」之前：真的等它自然结束就是 5.0s+，
    # 所以 4.9 这条线还保得住「是按 idle 杀掉、不是等它自己结束」的语义。
    check(1.6 <= waited <= 4.9, "无进展时按 idle 判超时", "waited=%.2f" % waited)
    check(1.5 <= float(e.timeout) <= 4.9, "异常里带真实等待时长", str(e.timeout))

# [5] 源码守门：流水线真的接上了续跑/续期，且超时后不再假绿
ps = (ROOT / "webapp" / "pipeline_steps.py").read_text(encoding="utf-8")
check("qc_args += [\"--resume\"]" in ps, "未完成结果自动带 --resume")
check("progress_idle_timeout=idle_timeout" in ps, "看门狗接上进度续期")
check("qc_out is None or not qc_results.exists()" in ps, "超时后不再继续跑 QC 结论")
check("for _nm in (\"⑩QC四层验收\", \"⑩QC结论\", \"⑩QC报告\")" in ps,
      "未拿到结果时后续 QC 步骤标为跳过")
jr = (ROOT / "webapp" / "job_runtime.py").read_text(encoding="utf-8")
check("deadline = time.monotonic() + _idle" in jr, "每次进度前进重置截止时间")
mjs = QC.read_text(encoding="utf-8")
check("await flushResults(out, results)" in mjs, "逐组原子落盘")
check("writeFileSync(marker" in mjs, "完成标记只在整步结束时写")

print("\n" + "=" * 60)
if failed:
    print("FAILED %d / %d" % (len(failed), passed + len(failed)))
    for f_ in failed:
        print("  - " + f_)
    sys.exit(1)
print("ALL PASS：%d 项" % passed)
