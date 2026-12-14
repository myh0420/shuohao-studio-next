#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⑫ TTS 引擎选择自测：显式选择优先、未指定时自动优选。

锁住：
  [1] 用户显式选 kokoro → 保持 kokoro + base 8880，不被 edge 覆盖；
  [2] 用户显式选 gateway → 保持 gateway（别名 tts-gateway 归一）；
  [3] 任务级 cfg.tts_engine 覆盖配置页 tts_profile.engine；
  [4] 未显式指定 + edge 可用 → edge-tts；edge 不可用 + kokoro 可用 → kokoro；
  [5] 未指定且都不可用 → 仍回落 edge-tts（旧默认，交给 finalize 降级）。

用法：python tests/webapp/selftest_tts_engine_choice.py
"""
import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parents[1]
ROOT = TESTS.parent
sys.path.insert(0, str(TESTS))
sys.path.insert(0, str(ROOT / "webapp"))
from _paths import WEBAPP  # noqa: E402
sys.path.insert(0, str(WEBAPP))

import pipeline_steps as P  # noqa: E402

passed = 0
failed = []


def check(cond, msg, detail=""):
    global passed
    if cond:
        passed += 1
    else:
        failed.append("%s %s" % (msg, detail))


def main():
    edge_yes = lambda: True
    edge_no = lambda: False
    kok_yes = lambda: True
    kok_no = lambda: False

    # [1] 显式 kokoro：即使 edge 可用也不切走
    got = P._resolve_tts_engine({}, {"engine": "kokoro"}, edge_yes, kok_yes)
    check(got == ("kokoro", "http://127.0.0.1:8880"),
          "显式 kokoro 应保持 kokoro+8880", str(got))
    got = P._resolve_tts_engine({"tts_engine": "kokoro-local"}, {}, edge_yes, kok_no)
    check(got[0] in ("kokoro-local",) and got[1] == "http://127.0.0.1:8880",
          "显式 kokoro-local 应尊重", str(got))

    # [2] 显式 gateway / 别名归一
    got = P._resolve_tts_engine({}, {"engine": "gateway"}, edge_yes, kok_yes)
    check(got == ("gateway", ""), "显式 gateway 不应被 edge 覆盖", str(got))
    got = P._resolve_tts_engine({}, {"engine": "tts-gateway"}, edge_yes, kok_yes)
    check(got[0] == "gateway", "tts-gateway 别名应归一为 gateway", str(got))

    # [3] 任务级覆盖配置页
    got = P._resolve_tts_engine({"tts_engine": "kokoro"}, {"engine": "edge-tts"}, edge_yes, kok_yes)
    check(got[0] == "kokoro", "任务级 tts_engine 应覆盖配置页", str(got))

    # [4] 未指定：自动优选
    got = P._resolve_tts_engine({}, {}, edge_yes, kok_yes)
    check(got == ("edge-tts", ""), "未指定+edge可用→edge-tts", str(got))
    got = P._resolve_tts_engine({}, {}, edge_no, kok_yes)
    check(got == ("kokoro", "http://127.0.0.1:8880"),
          "未指定+edge不可用+kokoro可用→kokoro", str(got))

    # [5] 都不可用 → 回落 edge-tts（finalize 自会降级）
    got = P._resolve_tts_engine({}, {}, edge_no, kok_no)
    check(got == ("edge-tts", ""), "都不可用→回落 edge-tts", str(got))

    print("passed=%d failed=%d" % (passed, len(failed)))
    for f in failed:
        print("FAIL:", f)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
