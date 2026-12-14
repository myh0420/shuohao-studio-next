#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⑨ 视频提示词协议跟随模型族的自测。

锁住：
  [1] 显式 provider 优先（media-gateway / openai 等新建 profile）；
  [2] 老 profile 无 provider 时按 profile 名判族（agnes/seedance/ark/minimax_h3）；
  [3] 自定义 profile 名 + model_id 关键词能判对（my-h3 / my-seedance / my-doubao）；
  [4] ark 的 doubao-seedance 不被 seedance 关键词抢走（火山协议 ≠ fal 协议）；
  [5] board._video_profile_family 与 provider_gen 判引擎走同一函数，提示词与引擎一致；
  [6] _video_prompt_kind 把各族映射到正确协议，未知族回落 agnes。

用法：python tests/webapp/selftest_video_prompt_family.py
"""
import json
import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parents[1]
ROOT = TESTS.parent
sys.path.insert(0, str(TESTS))
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "webapp"))

from _paths import WEBAPP  # noqa: E402
sys.path.insert(0, str(WEBAPP))

from model_manifest import resolve_engine_family  # noqa: E402
import board  # noqa: E402

passed = 0
failed = []


def check(cond, msg, detail=""):
    global passed
    if cond:
        passed += 1
    else:
        failed.append("%s %s" % (msg, detail))


def cfg_with(**profiles):
    return {"profiles": profiles}


def main():
    # [1] 显式 provider 优先，且 volc 归一为 ark
    check(resolve_engine_family("media-gateway-video", cfg_with(
        **{"media-gateway-video": {"provider": "media-gateway", "video": {"model_id": "agnes-video-2.5-flash"}}})) == "media-gateway",
        "显式 provider=media-gateway 应优先于 model_id 的 agnes 关键词")
    check(resolve_engine_family("volc-custom", cfg_with(
        **{"volc-custom": {"provider": "volc", "video": {"model_id": "x"}}})) == "ark",
        "显式 provider=volc 应归一为 ark")

    # [2] 老 profile：无 provider，靠名字
    for name, expect in (("agnes", "agnes"), ("seedance", "seedance"),
                         ("ark", "ark"), ("minimax_h3", "minimax_h3")):
        check(resolve_engine_family(name, cfg_with(**{name: {"video": {"model_id": "x"}}})) == expect,
              "老 profile %s 应按名字判族" % name)

    # [3] 自定义名 + model_id 关键词
    cases = {
        "my-h3": ("h3", "minimax_h3"),
        "video-007": ("fast-h3-preview", "minimax_h3"),
        "seed-custom": ("seedance-2.5", "seedance"),
        "dou-bao": ("doubao-seedance-2-0", "ark"),
        "agnes-copy": ("agnes-video-2.5-flash", "agnes"),
    }
    for name, (mid, expect) in cases.items():
        got = resolve_engine_family(name, cfg_with(**{name: {"video": {"model_id": mid}}}))
        check(got == expect, "自定义 profile %s(model_id=%s) 应判为 %s" % (name, mid, expect), "got=%s" % got)

    # [4] doubao-seedance 先判 ark，不被 seedance 关键词抢
    check(resolve_engine_family("ark-copy", cfg_with(**{
        "ark-copy": {"video": {"model_id": "doubao-seedance-2-0-250615"}}})) == "ark",
        "doubao-seedance 应判 ark（火山），不是 seedance（fal）")

    # [5] board 与共享判定一致（board 提示词族 = provider_gen 引擎族）
    bcfg = cfg_with(**{"my-h3": {"video": {"model_id": "h3"}}})
    check(board._video_profile_family("my-h3", bcfg) == "minimax_h3",
          "board._video_profile_family 应复用共享判定")

    # [6] 提示词协议映射
    for fam, expect in (("agnes", "agnes"), ("media-gateway", "agnes"),
                        ("minimax_h3", "h3"), ("ark", "seedance"),
                        ("volc", "seedance"), ("seedance", "seedance"),
                        ("comfyui_local", "agnes"), ("unknown", "agnes")):
        check(board._video_prompt_kind(fam) == expect,
              "族 %s 应映射到提示词 %s" % (fam, expect),
              "got=%s" % board._video_prompt_kind(fam))

    print("passed=%d failed=%d" % (passed, len(failed)))
    for f in failed:
        print("FAIL:", f)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
