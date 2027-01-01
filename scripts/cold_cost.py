#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P49：冷成本盘点——哪些"第一次才贵"的钱值得搬进服务启动预热。

为什么要有它：P48 只靠一次偶然的观察（talk 首个提交 941ms、第二次 1.6ms）就找到了
语音探测这一个冷成本。这种捡法靠运气，捡不全，也说不清"还有几笔"。这里把候选逐条
放进**各自全新的子进程**里计时——预热的价值等于"第一次付多少"，而第一次只在新进程
里存在；同一个进程里量第二次，量到的是缓存，不是成本。

用法：
    python scripts/cold_cost.py                # 全部候选，每条跑两遍（冷盘 / 热盘）
    python scripts/cold_cost.py --only voice   # 只跑名字里带 voice 的
    python scripts/cold_cost.py --json out.json

口径与免责：
- 机器负载会显著影响绝对值（本项目所在机器常有别的程序占 30–100% CPU），所以结论
  只看**量级**（几十毫秒 / 几百毫秒 / 秒级），并附两遍的离散度。
- 每条探针都是一个独立的 `python -c`：它的"第一次"是真第一次。
- 不改任何代码、不写进产出目录，只读 + 打印 + 落一份 JSON。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# 让本文件既能被 tests 直接 import，也能独立 `python scripts/cold_cost.py` 跑
if str(ROOT / "webapp") not in sys.path:
    sys.path.insert(0, str(ROOT / "webapp"))

# 每条探针：name → 在子进程里执行的源码。约定最后一行 print 一个 JSON。
# `_t()` 只量它包住的那一段，不含解释器启动时间（那是每条命令都要付的固定税）。
PROBES = {
    "import:numpy": """
import time
t=time.perf_counter(); import numpy; ms=(time.perf_counter()-t)*1000
print(json.dumps({"ms":round(ms,1),"note":numpy.__version__}))
""",
    "import:PIL": """
import time
t=time.perf_counter(); import PIL; from PIL import Image; ms=(time.perf_counter()-t)*1000
print(json.dumps({"ms":round(ms,1),"note":PIL.__version__}))
""",
    "font:msyh-20px": """
import time
from PIL import ImageFont
t=time.perf_counter(); ImageFont.truetype(r"C:\\Windows\\Fonts\\msyh.ttc",20); ms=(time.perf_counter()-t)*1000
print(json.dumps({"ms":round(ms,1),"note":"中文字体一次加载"}))
""",
    "import:edge_tts": """
import time
t=time.perf_counter(); import edge_tts; ms=(time.perf_counter()-t)*1000
print(json.dumps({"ms":round(ms,1),"note":getattr(edge_tts,"__version__","")}))
""",
    "import:voice_track": """
import time
t=time.perf_counter(); import voice_track; ms=(time.perf_counter()-t)*1000
print(json.dumps({"ms":round(ms,1),"note":"edge-tts 封装层"}))
""",
    "import:lanes.talk": """
import time
t=time.perf_counter(); from lanes import talk; ms=(time.perf_counter()-t)*1000
print(json.dumps({"ms":round(ms,1),"note":"连带 talk_core/check_talk/pipeline"}))
""",
    "call:voice_status（含导入）": """
import time
t=time.perf_counter()
from lanes import talk
ok,msg=talk.voice_status("edge-tts","")
ms=(time.perf_counter()-t)*1000
print(json.dumps({"ms":round(ms,1),"note":"%s %s"%(ok,str(msg)[:60])}))
""",
    "import:pydub": """
import time
t=time.perf_counter(); import pydub; ms=(time.perf_counter()-t)*1000
print(json.dumps({"ms":round(ms,1),"note":""}))
""",
    "import:librosa": """
import time
t=time.perf_counter(); import librosa; ms=(time.perf_counter()-t)*1000
print(json.dumps({"ms":round(ms,1),"note":librosa.__version__}))
""",
    "import:faster_whisper": """
import time
t=time.perf_counter(); import faster_whisper; ms=(time.perf_counter()-t)*1000
print(json.dumps({"ms":round(ms,1),"note":"只导入，不加载模型"}))
""",
    "import:lanes.cut+registry": """
import time
t=time.perf_counter()
from lanes import registry, cut
_=registry.checks_for("cut")
ms=(time.perf_counter()-t)*1000
print(json.dumps({"ms":round(ms,1),"note":"P42 预热已付这笔"}))
""",
    "import:submit_timing": """
import time
t=time.perf_counter(); import submit_timing; ms=(time.perf_counter()-t)*1000
print(json.dumps({"ms":round(ms,1),"note":""}))
""",
    # 这一条不量某个模块，而是回答下一个问题：服务启动预热（quick 模式）跑完之后，
    # 上面这些候选还有哪些是"没导入过"的。付过的钱不该再算一次成本。
    "after:预热后仍缺哪些": """
import time
t=time.perf_counter()
from lanes import boot
boot.warm_once(quick=True)
ms=(time.perf_counter()-t)*1000
import sys
cand={"numpy":"numpy","PIL":"PIL","edge_tts":"edge_tts","voice_track":"voice_track",
      "lanes.talk":"lanes.talk","pydub":"pydub","librosa":"librosa","faster_whisper":"faster_whisper",
      "lanes.cut":"lanes.cut","submit_timing":"submit_timing"}
missing=sorted(n for n,m in cand.items() if m not in sys.modules)
print(json.dumps({"ms":round(ms,1),"note":"预热后仍缺：%s"%(",".join(missing) or "无"),
                  "missing":missing}))
""",
    "sub:ffprobe -version": """
import time,subprocess,json
exe=os.environ.get("COLD_FFPROBE")
t=time.perf_counter(); r=subprocess.run([exe,"-version"],capture_output=True); ms=(time.perf_counter()-t)*1000
print(json.dumps({"ms":round(ms,1),"note":"rc=%d"%r.returncode}))
""",
    "sub:ffmpeg 0.2s 空片": """
import time,subprocess,json,tempfile,os
exe=os.environ.get("COLD_FFMPEG")
tmp=os.path.join(tempfile.gettempdir(),"_cold_cost_%d.mp4"%os.getpid())
t=time.perf_counter()
r=subprocess.run([exe,"-y","-v","error","-f","lavfi","-i","color=c=black:s=64x64:r=30:d=0.2",
                  "-c:v","libx264","-preset","veryfast","-pix_fmt","yuv420p",tmp],capture_output=True)
ms=(time.perf_counter()-t)*1000
try: os.remove(tmp)
except Exception: pass
print(json.dumps({"ms":round(ms,1),"note":"rc=%d（P42 预热已付）"%r.returncode}))
""",
}

# 判读阈值（按量级，不按绝对值）：几十毫秒属于噪声，谁都不该为它改架构。
NOISE_MS = 30.0
WORTH_MS = 300.0

# 每条候选探针量的是"哪个模块/哪段子进程"——用来判断服务启动预热是否已经替它付过。
MODULE_OF = {
    "import:numpy": "numpy", "import:PIL": "PIL", "import:edge_tts": "edge_tts",
    "import:voice_track": "voice_track", "import:lanes.talk": "lanes.talk",
    "call:voice_status（含导入）": "lanes.talk",
    "import:pydub": "pydub", "import:librosa": "librosa",
    "import:faster_whisper": "faster_whisper",
    "import:lanes.cut+registry": "lanes.cut", "import:submit_timing": "submit_timing",
}


def _prelude():
    """所有探针共用的头部：json/os 预导入，且 PYTHONPATH 由调用方注入。"""
    return "import json,os\n"


def run_probe(name, code, timeout=240):
    env = dict(os.environ)
    env.setdefault("PYTHONNOUSERSITE", "1")
    # 子进程也要能 import lanes / webapp 下的模块
    env["PYTHONPATH"] = os.pathsep.join(
        [str(ROOT / "scripts"), str(ROOT / "webapp")]
        + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))
    t0 = time.perf_counter()
    try:
        r = subprocess.run([sys.executable, "-c", _prelude() + code],
                           capture_output=True, text=True, timeout=timeout, env=env,
                           cwd=str(ROOT))
    except subprocess.TimeoutExpired:
        return {"ok": False, "ms": None, "err": "超时 %ds" % timeout,
                "wall_ms": round((time.perf_counter() - t0) * 1000.0, 1)}
    wall = round((time.perf_counter() - t0) * 1000.0, 1)
    line = ""
    for ln in (r.stdout or "").strip().splitlines()[::-1]:
        if ln.strip().startswith("{"):
            line = ln.strip()
            break
    if r.returncode != 0 or not line:
        return {"ok": False, "ms": None, "wall_ms": wall,
                "err": ((r.stderr or "").strip().splitlines() or ["rc=%d" % r.returncode])[-1][:200]}
    try:
        d = json.loads(line)
    except Exception:
        return {"ok": False, "ms": None, "wall_ms": wall, "err": "输出不是 JSON"}
    return {"ok": True, "ms": float(d.get("ms") or 0.0), "note": str(d.get("note") or ""),
            "wall_ms": wall}


def verdict(ms):
    if ms is None:
        return "跑不起来"
    if ms < NOISE_MS:
        return "噪声（<30ms）"
    if ms < WORTH_MS:
        return "可选：预热或短 TTL 缓存"
    return "值得进预热"


def main(argv=None):
    ap = argparse.ArgumentParser(description="冷成本盘点：每条候选在全新子进程里量第一次")
    ap.add_argument("--only", default="", help="只跑名字里含该子串的探针")
    ap.add_argument("--json", default="", help="把结果写到这个路径（默认 output/_tests/p49/cold-cost.json）")
    ap.add_argument("--repeat", type=int, default=2, help="每条跑几遍（默认 2：冷盘 / 热盘）")
    a = ap.parse_args(argv)

    names = [n for n in PROBES if not a.only or a.only.lower() in n.lower()]
    if not names:
        print("没有匹配的探针：%s" % a.only)
        return 2

    # ffmpeg / ffprobe 的路径跟项目里其它地方用同一份解析（避免"盘点说 3s、实际用另一个 exe"）
    try:
        from lanes import cut as _CUT
        os.environ.setdefault("COLD_FFPROBE", _CUT._exe("ffprobe"))
        os.environ.setdefault("COLD_FFMPEG", _CUT._exe("ffmpeg"))
    except Exception:
        os.environ.setdefault("COLD_FFPROBE", "ffprobe")
        os.environ.setdefault("COLD_FFMPEG", "ffmpeg")

    bench = [n for n in names if n.startswith("after:")]
    cands = [n for n in names if not n.startswith("after:")]

    missing = None
    bench_ms = None
    for n in bench:
        r = run_probe(n, PROBES[n])
        if r.get("ok"):
            bench_ms = r.get("ms")
            missing = set()
            try:
                # note 里带着缺失清单，真正的列表在 JSON 里，但 run_probe 只回传 note；
                # 这里再解析一次（保持 run_probe 简单，不动它的返回形状）。
                import re as _re
                m = _re.search(r"预热后仍缺：(.*)$", r.get("note") or "")
                missing = set(x for x in (m.group(1).split(",") if m else []) if x and x != "无")
            except Exception:
                missing = None
            print("预热（quick）跑完：%s，仍未导入：%s"
                  % ("-" if bench_ms is None else "%.0fms" % bench_ms,
                     "、".join(sorted(missing)) or "无"))
        else:
            print("预热基准跑不起来：%s" % (r.get("err") or ""))

    print("冷成本盘点 · 每条在全新子进程里量第一次 · %d 条 × %d 遍" % (len(cands), a.repeat))
    print("%-26s %10s %10s  %-22s %s" % ("候选", "第1遍", "第2遍", "量级判读", "预热后"))
    print("-" * 96)
    out = []
    for n in cands:
        runs = []
        for _ in range(max(1, a.repeat)):
            runs.append(run_probe(n, PROBES[n]))
        good = [r["ms"] for r in runs if r.get("ok")]
        first = runs[0]["ms"] if runs and runs[0].get("ok") else None
        second = runs[1]["ms"] if len(runs) > 1 and runs[1].get("ok") else None
        note = (runs[0].get("note") if runs else "") or ""
        if not runs[0].get("ok"):
            note = runs[0].get("err") or ""
        paid = ""
        mod = MODULE_OF.get(n)
        if missing is not None and mod:
            paid = "不用再付" if mod not in missing else "仍要付"
        def f(x):
            return "-" if x is None else ("%.0fms" % x)
        print("%-26s %10s %10s  %-22s %-6s %s" % (n, f(first), f(second),
                                                  verdict(first), paid, note[:38]))
        out.append({"probe": n, "ok": bool(runs and runs[0].get("ok")),
                    "first_ms": first, "second_ms": second,
                    "best_ms": (min(good) if good else None),
                    "spread_ms": (round(max(good) - min(good), 1) if len(good) > 1 else None),
                    "verdict": verdict(first), "module": mod,
                    "after_warm": paid, "note": note})
    print("-" * 96)
    hot = [x for x in out if x["ok"] and (x["first_ms"] or 0) >= NOISE_MS]
    hot.sort(key=lambda x: -(x["first_ms"] or 0))
    print("值得看的：%s" % ("、".join("%s %.0fms" % (x["probe"], x["first_ms"]) for x in hot[:6]) or "无"))
    left = [x for x in hot if x.get("after_warm") == "仍要付"]
    print("预热之后仍然要付的：%s"
          % ("、".join("%s %.0fms" % (x["probe"], x["first_ms"]) for x in left) or "无"))
    print("口径：绝对值随机器负载浮动（本机常被别的程序占 30–100%% CPU），只看量级；"
          "「第1遍 / 第2遍」是两次独立冷进程，差得多说明盘缓存或负载在变。")

    dest = Path(a.json) if a.json else (ROOT / "output" / "_tests" / "p49" / "cold-cost.json")
    dest.parent.mkdir(parents=True, exist_ok=True)
    payload = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "python": sys.version.split()[0],
               "noise_ms": NOISE_MS, "worth_ms": WORTH_MS,
               "repeat": a.repeat, "warm_quick_ms": bench_ms,
               "missing_after_warm": sorted(missing) if missing is not None else None,
               "items": out}
    dest.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    shown = dest.relative_to(ROOT).as_posix() if dest.is_relative_to(ROOT) else str(dest)
    print("写 %s" % shown)
    return 0


if __name__ == "__main__":
    sys.exit(main())
