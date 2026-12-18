# -*- coding: utf-8 -*-
"""⑫ 成片：ASS 字幕字体族名的跨平台自测。

背景：`build_ass` 原来把 `Microsoft YaHei` 写死在 Style 行里。mac / Linux 上
libass 按「族名」匹配字体，找不到就只有两种结果：回落默认字体（中文变方块）
或者干脆不出字。这里把三平台映射与覆盖钩子钉死，防止以后再退回硬编码。

不联网、不跑 ffmpeg，纯字符串断言。
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import finalize  # noqa: E402

_fail = 0
_cues = [{"text": "长老，山门已破。", "start": 0.0, "end": 2.0},
         {"text": "随我迎敌。", "start": 2.0, "end": 4.0}]


def check(label, cond, detail=""):
    global _fail
    print(("PASS " if cond else "FAIL ") + label + (("  " + detail) if detail else ""))
    if not cond:
        _fail += 1


def style_line(ass):
    for line in (ass or "").splitlines():
        if line.startswith("Style: Default,"):
            return line
    return ""


def with_platform(plat, fn):
    old = sys.platform
    sys.platform = plat
    try:
        return fn()
    finally:
        sys.platform = old


def main():
    saved = os.environ.pop("SHUOHAO_ASS_FONT", None)
    try:
        # 1) 三平台默认映射
        check("Windows 用 Microsoft YaHei",
              with_platform("win32", finalize.ass_font_name) == "Microsoft YaHei")
        check("macOS 用 PingFang SC（不是 YaHei）",
              with_platform("darwin", finalize.ass_font_name) == "PingFang SC")
        check("Linux 用 Noto Sans CJK SC",
              with_platform("linux", finalize.ass_font_name) == "Noto Sans CJK SC")
        check("未知平台回落 sans-serif",
              with_platform("freebsd13", finalize.ass_font_name) == "sans-serif")

        # 2) 环境变量覆盖（含空串/空白不算覆盖）
        os.environ["SHUOHAO_ASS_FONT"] = "Source Han Sans SC"
        check("SHUOHAO_ASS_FONT 可覆盖",
              with_platform("linux", finalize.ass_font_name) == "Source Han Sans SC")
        os.environ["SHUOHAO_ASS_FONT"] = "   "
        check("空白覆盖被忽略",
              with_platform("linux", finalize.ass_font_name) == "Noto Sans CJK SC")
        os.environ.pop("SHUOHAO_ASS_FONT", None)

        # 3) 真正写进 ASS 的 Style 行跟着平台走
        for plat, font in (("win32", "Microsoft YaHei"),
                           ("darwin", "PingFang SC"),
                           ("linux", "Noto Sans CJK SC")):
            ass = with_platform(plat, lambda: finalize.build_ass(_cues, 4.0, 720, 1280))
            line = style_line(ass)
            check("%s：Style 行用 %s" % (plat, font), ("," + font + ",") in line, line)

        # 4) 回归护栏：Style 行里不能再出现写死的族名常量
        src = (ROOT / "scripts" / "finalize.py").read_text(encoding="utf-8")
        hard = [ln for ln in src.splitlines()
                if "Style: Default,Microsoft YaHei" in ln]
        check("finalize.py 不再写死 Microsoft YaHei", not hard, str(hard[:1]))

        # 5) 覆盖值也要真的写进 ASS（不是只影响返回值）
        os.environ["SHUOHAO_ASS_FONT"] = "Source Han Sans SC"
        ass = with_platform("linux", lambda: finalize.build_ass(_cues, 4.0, 1280, 720))
        check("覆盖值写进 Style 行", ",Source Han Sans SC," in style_line(ass),
              style_line(ass))
        os.environ.pop("SHUOHAO_ASS_FONT", None)
    finally:
        os.environ.pop("SHUOHAO_ASS_FONT", None)
        if saved is not None:
            os.environ["SHUOHAO_ASS_FONT"] = saved

    print("\n%s  ass-font selftest: %d failed" % ("FAIL" if _fail else "OK", _fail))
    return 1 if _fail else 0


if __name__ == "__main__":
    sys.exit(main())
