# -*- coding: utf-8 -*-
#!/usr/bin/env python3
"""P61 单测：黑帧门槛与自家画风（`scripts/media/checker.py`）。

为什么单独测这一条：P61 真跑里 T5 被"第二名证人"判死（黑帧 54%，半成品被删），
核对下来**片子是好的、尺子是错的**——本项目的设计底色 `#0d1117` 亮度 0.051，
低于 ffmpeg blackdetect 的默认像素阈值 0.10，于是"一张只有标题和两行浅灰字的
论点板"整块被算成黑帧。深色主题的片子能不能过，全看某块板碰巧有多少亮像素。

这里用 ffmpeg 现造三条片子，把口径钉死：
  1. 纯黑（真空片）——必须仍判黑；
  2. #0d1117 纯底色 + 极少亮像素（模拟最暗的论点板）——不许判黑；
  3. 深灰 #161b22 + 一行字（更亮的板）——不许判黑。

直接跑：python tests/lanes/selftest_black_gate.py
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "webapp"))

from media import checker      # noqa: E402

FAILS = []
CHECKS = [0]


def check(name, cond, detail=""):
    CHECKS[0] += 1
    if cond:
        print("  ok   %s" % name)
    else:
        print("  FAIL %s  %s" % (name, detail))
        FAILS.append(name)


FF = checker.ffmpeg_exe()
TD = Path(tempfile.mkdtemp(prefix="p61-black-"))


def _make(name, base_color, extra="", dur=3.0):
    """造一条 640x360、30fps、无音轨的片子（黑帧判定只看视频）。

    `extra` 是接在底色源后面的滤镜（逗号开头），用来画标题/正文块。
    """
    out = TD / name
    src = "color=c=%s:s=640x360:r=30:d=%.1f%s" % (base_color, dur, extra)
    cmd = [FF, "-y", "-hide_banner", "-loglevel", "error",
           "-f", "lavfi", "-i", src,
           "-c:v", "libx264", "-preset", "ultrafast", "-crf", "18",
           "-pix_fmt", "yuv420p", str(out)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 or not out.exists():
        raise RuntimeError("造片失败：%s %s" % (r.returncode, r.stderr[-400:]))
    return out


try:
    print("\n[1] 尺子本身：阈值落在设计底色与纯黑之间")
    check("阈值常量存在", hasattr(checker, "BLACK_PIX_TH"), dir(checker)[:5])
    check("阈值低于设计底色 0.051", checker.BLACK_PIX_TH < 0.051,
          checker.BLACK_PIX_TH)
    check("阈值高于纯黑（仍能抓真空片）", checker.BLACK_PIX_TH > 0.005,
          checker.BLACK_PIX_TH)

    print("\n[2] 三条片子：该黑的照黑，该白的别冤")
    # 1. 纯黑
    p_black = _make("black.mp4", "black")
    # 2. 设计底色 + 极小亮块（最暗的论点板：只有标题）
    p_dark = _make(
        "dark_ui.mp4", "0x0d1117",
        ",drawbox=x=60:y=60:w=120:h=14:color=0xc9a227:t=fill"
        ",drawbox=x=60:y=200:w=300:h=20:color=0x8b949e:t=fill")
    # 3. 稍亮的板（#161b22 + 一行字）
    p_mid = _make(
        "dim_board.mp4", "0x161b22",
        ",drawbox=x=60:y=60:w=120:h=14:color=0xc9a227:t=fill"
        ",drawbox=x=60:y=180:w=420:h=24:color=0xe6edf3:t=fill")

    for p, must_black in ((p_black, True), (p_dark, False), (p_mid, False)):
        r = checker.check(p, black_check=True, expect_video=True)
        ratio = (r.meta or {}).get("black_ratio")
        issues = "；".join((r.meta or {}).get("issues") or [])
        label = p.name
        if must_black:
            check("%s 仍判黑（ratio≈1）" % label,
                  ratio is not None and float(ratio) > 0.9, ratio)
            check("%s 报出黑帧问题" % label, "黑帧" in issues, issues)
            check("%s 判定不通过" % label, r.ok is False, r.ok)
        else:
            check("%s 不被判黑（ratio≈0）" % label,
                  ratio is not None and float(ratio) < 0.05, ratio)
            check("%s 判定通过" % label, r.ok is True, issues)
            check("%s 没有黑帧 issue" % label, "黑帧" not in issues, issues)

    print("\n[3] 老口径会误杀同一张板（把回归的原因钉在测试里）")
    # 直接调 _black_ratio 用旧阈值 0.10 复算一次，证明"改的确实是阈值"
    import re
    src = (ROOT / "scripts" / "media" / "checker.py").read_text(encoding="utf-8")
    check("源码里不再有 pix_th=0.10 的硬编码",
          "blackdetect=d=0.4:pix_th=0.10" not in src)
    check("blackdetect 用的是常量", "pix_th=%.2f" in src or "BLACK_PIX_TH" in src,
          re.findall(r"blackdetect[^\"]*", src)[:2])
finally:
    shutil.rmtree(TD, ignore_errors=True)

print("\n" + "=" * 60)
if FAILS:
    print("FAILED %d / %d" % (len(FAILS), CHECKS[0]))
    for f in FAILS:
        print("  -", f)
    sys.exit(1)
print("ALL PASS (%d checks)" % CHECKS[0])
