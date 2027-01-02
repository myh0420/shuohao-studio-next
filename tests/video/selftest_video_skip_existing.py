#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⑨ 续跑语义：已有成片的段不该被重新提交（2026-12-17）。"""

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "webapp"), str(ROOT / "scripts")]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # tests/（P187：让 _src 可 import）
from _src import src_of  # noqa: E402  P187：拆包后按碎片拼回原文件文本

from board_video import reuse_existing_video as R  # noqa: E402

passed = 0
failed = []


def check(cond, label):
    global passed
    if cond:
        passed += 1
    else:
        failed.append(label)


with tempfile.TemporaryDirectory() as td:
    ok = Path(td) / "E01-01.mp4"
    empty = Path(td) / "E01-02.mp4"
    missing = Path(td) / "E01-03.mp4"
    ok.write_bytes(b"x" * 1024)
    empty.write_bytes(b"")

    check(R({}, ok) is True, "有非空 mp4 → 沿用（默认开）")
    check(R({}, empty) is False, "空文件 → 不沿用（重出）")
    check(R({}, missing) is False, "没有 mp4 → 正常生成")
    check(R({}, ok, explicit_targets=True) is False, "点名重出的段 → 即使有也重跑")
    for off in ("false", "0", "off", "no", "FALSE"):
        check(R({"video_skip_existing": off}, ok) is False, "video_skip_existing=%s → 全量重烧" % off)
    for on in (True, 1, "true", "yes", ""):
        check(R({"video_skip_existing": on}, ok) is True, "video_skip_existing=%r → 仍沿用" % (on,))

src = src_of("board_video.py")
check("reuse_existing_video(cfg, out_video, _explicit_targets)" in src,
      "⑨ 主循环调用该判定")
check("_explicit_targets = bool(only_segs or only_eps)" in src,
      "only_segs/only_eps 被视为显式重出")
check("⑨续跑沿用" in src, "跳过的段有一条汇总步骤，不静默")
check("video_skip_existing" in (ROOT / "webapp" / "server.py").read_text(encoding="utf-8"),
      "配置键进 server 白名单（重启/续跑不丢）")

print("=" * 56)
if failed:
    print("FAILED %d / %d" % (len(failed), passed + len(failed)))
    for f in failed:
        print("  - " + f)
    sys.exit(1)
print("ALL PASS：%d 项" % passed)
