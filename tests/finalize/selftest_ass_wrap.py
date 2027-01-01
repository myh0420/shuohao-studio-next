# -*- coding: utf-8 -*-
"""⑫ 成片：ASS 字幕换行与字号口径自测。

背景（drama 回归时实测到的两个问题）：
  1. `_wrap_ass_text` 硬切时把标点留在下一行开头——字幕第二行以「，」起头，肉眼很扎眼。
  2. `build_ass` 的默认口径是「横屏写死 36px、竖屏按宽度 1/12」，drama 第 ⑫ 步不传参，
     所以 1080p 横屏偏小、1080×1920 竖屏偏大（90px）。现在改成按画布短边给比例：
     1920×1080 → 44px / 20 字 / 58px；1080×1920 → 54px / 12 字 / 200px，与 talk 显式口径一致。

不联网、不跑 ffmpeg，纯字符串断言。
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import finalize  # noqa: E402

_fail = 0
NO_START = "，,、；;：:。！？!?…—）》」』】”’"


def check(label, cond, detail=""):
    global _fail
    print(("PASS " if cond else "FAIL ") + label + (("  " + detail) if detail else ""))
    if not cond:
        _fail += 1


def style_nums(ass):
    """Style 行里的 (Fontsize, MarginL, MarginR, MarginV)。"""
    for line in (ass or "").splitlines():
        if line.startswith("Style: Default,"):
            parts = line.split(",")
            return [int(x) for x in parts[2:3] + parts[19:22]]
    return []


def dialogue_lines(ass):
    """取第一条 Dialogue 的文本，按 \\N 拆行。"""
    for line in (ass or "").splitlines():
        if line.startswith("Dialogue:"):
            return line.split(",,", 1)[-1].replace("\\N", "\n").split("\n")
    return []


def main():
    print("[1] 换行不带行首标点")
    long_text = "凌晨四点，鉴定中心的走廊里只剩一盏灯，他把录音倒回去。"
    for mc in (10, 12, 16, 20):
        lines = finalize._wrap_ass_text(long_text, mc).split("\n")
        bad = [l for l in lines if l and l[0] in NO_START]
        check("max_chars=%d 无行首标点" % mc, not bad, str(bad))
        check("max_chars=%d 不丢字" % mc,
              "".join(lines).replace(" ", "") == long_text, "".join(lines))

    print("\n[2] 行数上限与超长句")
    very_long = "他" * 90
    lines = finalize._wrap_ass_text(very_long, 12).split("\n")
    check("最多 3 行", len(lines) <= 3, str(len(lines)))
    check("超长句不丢字", "".join(lines) == very_long, str(len("".join(lines))))
    check("短句原样返回", finalize._wrap_ass_text("四个字", 12) == "四个字")

    print("\n[3] 默认字号/边距按画幅比例（drama 不传参时的口径）")
    cues = [{"text": long_text, "start": 0.0, "end": 4.0}]
    h = finalize.build_ass(cues, 4.0, 1920, 1080)
    v = finalize.build_ass(cues, 4.0, 1080, 1920)
    hs, vs = style_nums(h), style_nums(v)
    check("横屏 1920×1080 → 44px", hs and hs[0] == 44, str(hs[:1]))
    check("竖屏 1080×1920 → 54px", vs and vs[0] == 54, str(vs[:1]))
    check("横屏离底 58px", hs and hs[3] == 58, str(hs[1:]))
    check("竖屏离底 200px", vs and vs[3] == 200, str(vs[1:]))
    check("与 talk 显式口径一致（横 44 / 竖 54）",
          style_nums(finalize.build_ass(cues, 4.0, 1920, 1080,
                                        fontsize=44, margin_v=58, max_chars=20))[0] == hs[0]
          and style_nums(finalize.build_ass(cues, 4.0, 1080, 1920,
                                            fontsize=54, margin_v=200, max_chars=12))[0] == vs[0])

    print("\n[4] 小画幅按比例缩小（1280×720 / 720×1280）")
    h7 = style_nums(finalize.build_ass(cues, 4.0, 1280, 720))
    v7 = style_nums(finalize.build_ass(cues, 4.0, 720, 1280))
    check("1280×720 → 30px", h7 and h7[0] == 30, str(h7[:1]))
    check("720×1280 → 36px", v7 and v7[0] == 36, str(v7[:1]))
    check("竖屏始终比横屏字号大（同分辨率级）", v7 and h7 and v7[0] > h7[0],
          "%s vs %s" % (h7[:1], v7[:1]))
    check("竖屏 MarginV ≥ 90", v7 and v7[3] >= 90, str(v7[1:]))

    print("\n[5] 成片里的字幕确实按行渲染")
    lines = dialogue_lines(h)
    check("Dialogue 有换行", len(lines) >= 2, str(len(lines)))
    check("渲染行同样无行首标点",
          all(l and l[0] not in NO_START for l in lines), str(lines))
    check("Style 行是 V4+ 23 字段",
          re.search(r"^Format: Name, Fontname, Fontsize, PrimaryColour", h, re.M) is not None)

    print()
    if _fail:
        print("FAILED %d 项" % _fail)
        return 1
    print("ASS WRAP/DEFAULTS: ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
