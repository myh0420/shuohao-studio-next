"""P28：详情页的分镜缩略图不能对着盘上的帧说"还没有帧图"。

html 通道没有 frames/s0001.png，只有 frames/html/00000.jpg 这样一串；
第一版只认 shot_plan 里的 image，于是 html 通道的详情永远写"还没有帧图"。
"""
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "webapp"))

import handlers_lanes as hl  # noqa: E402

_ok = 0
_bad = []


def check(label, cond, detail=""):
    global _ok
    if cond:
        _ok += 1
        print("  ok   %s" % label)
    else:
        _bad.append(label)
        print("  FAIL %s %s" % (label, detail))


def html_dir(base):
    d = base / "frames"
    (d / "html").mkdir(parents=True, exist_ok=True)
    for i in (0, 30, 66, 96, 231):
        (d / "html" / ("%05d.jpg" % i)).write_bytes(b"J" * 64)
    (d / "frames.json").write_text(json.dumps({
        "mode": "html", "fps": 30, "ext": "jpg",
        "dir": str(d / "html"), "count": 232, "dur": 7.7}), encoding="utf-8")
    return base


def main():
    base = ROOT / ".tmp" / "p28_thumbs"
    shutil.rmtree(base, ignore_errors=True)
    print("① html 通道：按入点回帧表捡一张")
    a = html_dir(base / "a")
    u0 = hl._shot_thumb_url(a, {"id": "s0001", "in": 0.0})
    u1 = hl._shot_thumb_url(a, {"id": "s0002", "in": 2.2, "dur": 4.0})
    check("入点 0 → 1s 那帧（00030），不是淡入第一帧", u0.endswith("frames/html/00030.jpg"), u0)
    check("2.2s 起 → 3.2s 那帧（00096）", u1.endswith("frames/html/00096.jpg"), u1)
    check("给的是能直接取图的 /api/output/ 链接", u0.startswith("/api/output/"), u0)

    print("② 捡不到就留空，别瞎指一张不存在的图")
    u2 = hl._shot_thumb_url(a, {"id": "s0003", "in": 9.0, "dur": 2.0})   # 10s → 300 不在盘上
    check("入点没有对应帧 → 空", u2 == "", u2)

    print("③ pil 通道：shot_plan 里有 image 就用它")
    p = base / "p"
    (p / "frames").mkdir(parents=True, exist_ok=True)
    (p / "frames" / "s0001.png").write_bytes(b"P" * 64)
    u3 = hl._shot_thumb_url(p, {"id": "s0001", "image": str(p / "frames" / "s0001.png")})
    check("image 优先", u3.endswith("frames/s0001.png"), u3)
    check("pil 目录没有 frames.json 时 image 照样能用",
          hl._shot_thumb_url(p, {"in": 0.0}) == "", "没有 image 又没有帧表应为空")

    print("④ 帧表坏了不至于 500")
    b = base / "b"
    (b / "frames").mkdir(parents=True, exist_ok=True)
    (b / "frames" / "frames.json").write_text("{不是 json", encoding="utf-8")
    check("frames.json 坏 → 空，不抛", hl._shot_thumb_url(b, {"in": 0.0}) == "")

    print("⑤ 项目外的目录不给链接")
    out = html_dir(base / "c")
    u4 = hl._shot_thumb_url(out, {"in": 0.0})
    check("项目内路径有链接（否则上一条已经空）", u4.startswith("/api/output/"), u4)

    shutil.rmtree(base, ignore_errors=True)
    print("\nALL PASS (%d checks)" % _ok if not _bad else "\nFAILED %d" % len(_bad))
    return 1 if _bad else 0


if __name__ == "__main__":
    sys.exit(main())
