# -*- coding: utf-8 -*-
#!/usr/bin/env python3
"""P52 单测：每帧多少钱 + 这些帧里有多少是重复的。

为什么单测这个：这一批的全部结论都建在"这 253 帧里有 244 帧一样"上，而这个数
只由三件事决定——比的是哪两张、在什么尺度上比、阈值多宽。任何一处松了，接下去
就会照着假数据去砍渲染，砍掉的正好是观众能看出来的动。
逐条钉住：
  - 一模一样的帧算重复；差一点点的算"轻动"；真变了的算"在动"
  - 首帧永远不算重复（没有上一帧可比）
  - 每镜聚合按 frames.json 的 in/out 落到对应镜
  - 每帧毫秒来自同目录 timing.json；没有就 None（不瞎猜）
  - 坏图算"读不出"，整轮不崩
  - html 通道读 <frames>/html，pil 通道读 <frames> 本身
  - 前端/后端接线：JS 有 --reuse-static 与两条安全线，python 侧有开关

直接跑：python tests/lanes/selftest_talk_frame_stats.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of, src_path    # noqa: E402  P185：talk.py 已拆成 9 个模块；P191 拆包后读碎片拼接
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "scripts"))

import talk_frame_stats as FS          # noqa: E402

FAILS = []
CHECKS = [0]


def check(name, cond, detail=""):
    CHECKS[0] += 1
    if cond:
        print("  ok   %s" % name)
    else:
        FAILS.append("%s %s" % (name, detail))
        print("  FAIL %s %s" % (name, detail))


def frame(path, rgb=(20, 20, 20), size=(160, 90), noise=0):
    """造一张图；noise>0 时叠一点随机噪声（模拟"动了一点点"）。"""
    a = np.zeros((size[1], size[0], 3), dtype=np.uint8)
    a[:, :] = rgb
    if noise:
        rng = np.random.default_rng(noise)
        a = np.clip(a.astype(np.int16) + rng.integers(-noise, noise + 1, a.shape),
                    0, 255).astype(np.uint8)
    Image.fromarray(a).save(path, quality=92)


def build(d, n=20, static_head=10, moving=5, channel="html"):
    """前 static_head 帧同一张图 → 接着 moving 帧每帧都变 → 剩下的又静止不动。"""
    img_dir = Path(d) / "html" if channel == "html" else Path(d)
    img_dir.mkdir(parents=True, exist_ok=True)
    ext = "jpg" if channel == "html" else "png"
    head = (20, 20, 20)
    for i in range(n):
        p = img_dir / ("%05d.%s" % (i, ext))
        if i < static_head:
            frame(p, head)
        elif i < static_head + moving:
            frame(p, (20 + (i - static_head + 1) * 40, 20, 20))    # 每帧都变
        else:
            frame(p, (20 + moving * 40, 20, 20))                    # 停在最后一帧
    fps = 10
    meta = {"mode": channel, "fps": fps, "ar": "16:9", "size": [1920, 1080],
            "ext": ext, "dir": str(img_dir).replace("\\", "/"), "count": n,
            "dur": n / fps,
            "frames": [{"id": "s0001", "board": "hook-title", "in": 0.0, "out": n / fps / 2,
                        "dur": n / fps / 2},
                       {"id": "s0002", "board": "claim-board", "in": n / fps / 2,
                        "out": n / fps, "dur": n / fps / 2}]}
    (Path(d) / "frames.json").write_text(json.dumps(meta), encoding="utf-8")
    (Path(d) / "timing.json").write_text(json.dumps(
        {"channel": channel, "frames": n, "import_ms": 200.0,
         "work_ms": 1000.0, "per_frame_ms": 50.0}), encoding="utf-8")
    return Path(d)


def main():
    print("① 一样 / 轻动 / 在动 三档分得清")
    with tempfile.TemporaryDirectory() as td:
        d = build(td, n=20, static_head=10, moving=5)
        rep = FS.analyze(d)
        check("帧数对", rep["count"] == 20, str(rep["count"]))
        check("读得出 20 帧", rep["decoded"] == 20, str(rep["decoded"]))
        check("前 9 帧算重复（首帧不算）+ 末尾 5 帧也算", rep["same"] == 14, str(rep["same"]))
        check("中间 5 帧算在动", rep["moving"] == 5, str(rep["moving"]))
        check("重复占比按已解码帧算", abs(rep["same_pct"] - 70.0) < 0.01, str(rep["same_pct"]))
        check("重复帧数 = 估算省下的帧数", rep["reuse_frames"] == rep["same"])
        check("每帧毫秒来自 timing.json", rep["per_frame_ms"] == 50.0, str(rep["per_frame_ms"]))
        check("省下的毫秒 = 每帧 × 重复帧", rep["est_save_ms"] == round(50.0 * 14, 1),
              str(rep["est_save_ms"]))
        check("最长静止段 10 帧（含段首那帧，重复 9 次）", rep["longest_static"] == 10,
              str(rep["longest_static"]))

        print("①b 每镜聚合按 in/out 落位")
        shots = {s["id"]: s for s in rep["per_shot"]}
        check("两镜都在", set(shots) == {"s0001", "s0002"}, str(set(shots)))
        check("s0001 拿 10 帧", shots["s0001"]["n"] == 10, str(shots["s0001"]))
        check("s0002 拿 10 帧", shots["s0002"]["n"] == 10, str(shots["s0002"]))
        check("s0001 里 9 帧重复（首帧除外）", shots["s0001"]["same"] == 9,
              str(shots["s0001"]))
        check("s0002 里 5 帧在动、5 帧重复", shots["s0002"]["moving"] == 5
              and shots["s0002"]["same"] == 5, str(shots["s0002"]))
        check("每镜带 board 名", shots["s0002"]["board"] == "claim-board",
              str(shots["s0002"].get("board")))

    print("② 轻动单独一档，不混进重复")
    with tempfile.TemporaryDirectory() as td:
        d = build(td, n=6, static_head=3, moving=0)
        img = Path(d) / "html"
        base = np.zeros((90, 160, 3), dtype=np.uint8)
        base[:, :] = (20, 20, 20)
        Image.fromarray(base).save(img / "00003.jpg", quality=92)
        b2 = base.astype(np.int16) + 2          # 全图 +2：平均绝对差 2 → "轻动"（阈值 3）
        Image.fromarray(np.clip(b2, 0, 255).astype(np.uint8)).save(img / "00004.jpg", quality=92)
        Image.fromarray(np.clip(b2, 0, 255).astype(np.uint8)).save(img / "00005.jpg", quality=92)
        rep = FS.analyze(d)
        check("差 2 记成轻动", rep["tiny"] == 1, str((rep["tiny"], rep["same"], rep["moving"])))
        check("轻动不算重复（不拿它省渲染）", rep["reuse_frames"] == rep["same"],
              str((rep["same"], rep["reuse_frames"])))

    print("③ 坏图不崩，只记「读不出」")
    with tempfile.TemporaryDirectory() as td:
        d = build(td, n=6, static_head=3, moving=0)
        (Path(d) / "html" / "00003.jpg").write_text("这不是图", encoding="utf-8")
        rep = FS.analyze(d)
        check("坏图计进 broken", rep["broken"] == 1, str(rep["broken"]))
        check("已解码帧数少一个", rep["decoded"] == 5, str(rep["decoded"]))
        check("总数仍是文件数", rep["count"] == 6, str(rep["count"]))

    print("④ 没有 timing.json / frames.json 也不瞎猜")
    with tempfile.TemporaryDirectory() as td:
        d = build(td, n=4, static_head=2, moving=0)
        (Path(d) / "timing.json").unlink()
        (Path(d) / "frames.json").unlink()
        rep = FS.analyze(d)
        check("没 timing → 每帧毫秒 None", rep["per_frame_ms"] is None, str(rep["per_frame_ms"]))
        check("没 timing → 省下毫秒 None", rep["est_save_ms"] is None, str(rep["est_save_ms"]))
        check("没 frames.json → fps 退 30", rep["fps"] == 30.0, str(rep["fps"]))
        check("没 frames.json → 每镜聚合成一镜 ?", [s["id"] for s in rep["per_shot"]] == ["?"],
              str(rep["per_shot"]))

    print("⑤ pil 通道：图直接铺在 frames 下")
    with tempfile.TemporaryDirectory() as td:
        d = build(td, n=4, static_head=2, moving=0, channel="pil")
        rep = FS.analyze(d)
        check("认出 pil 通道", rep["channel"] == "pil", rep["channel"])
        check("读了 4 张 png", rep["count"] == 4, str(rep["count"]))
        check("四帧全一样 → 重复 3 帧（首帧除外）", rep["same"] == 3, str(rep["same"]))

    print("⑥ 接线：JS 的两条安全线 + python 的开关")
    js = (ROOT / "scripts" / "scene_render_pw.js").read_text(encoding="utf-8")
    check("JS 认识 --reuse-static", 'arg("reuse-static"' in js)
    check("JS 有 canvas 指纹", "getImageData" in js and "64" in js)
    check("安全线一：取不到 canvas 就退化", "取不到 canvas 指纹" in js)
    check("安全线二：canvas 纯色（DOM 场景）也退化", "近似纯色" in js)
    check("复用是复制字节，不重新截图", "fs.copyFileSync(prevDst, dst)" in js)
    check("给 python 汇报一行 STATIC_REUSE", 'console.log("STATIC_REUSE "' in js)
    py = (ROOT / "scripts" / "talk_render_html.py").read_text(encoding="utf-8")
    check("python 侧把 STATIC_REUSE 解析出来", '"STATIC_REUSE "' in py)
    check("这行不打到控制台", "别打到控制台" in py)
    check("timing.json 记每帧毫秒", '"per_frame_ms"' in py)
    check("timing.json 记真渲/复制帧数", '"rendered"' in py and '"copied"' in py)
    tk = src_of("lanes/talk.py")
    check("talk.py 传 --reuse-static", '"--reuse-static"' in tk)
    check("talk.py 有 talk_static_reuse 开关", 'talk_static_reuse' in tk)
    check("talk.py 有 talk_static_diff 阈值", 'talk_static_diff' in tk)
    hl = src_path("handlers_lanes.py").read_text(encoding="utf-8")
    check("页面脚注写每帧毫秒", '每帧 %s" % _fmt_ms(' in hl)
    check("页面脚注写复制了多少帧", "（复制 %d/%d 帧）" in hl)
    check("页面脚注把起浏览器单独列出来", "起浏览器 %s" in hl)
    check("页面脚注把渲帧循环单独列出来", "+ 渲帧 %s" in hl)
    check("页面脚注复用关掉时说清", "（静帧复用关掉了）" in hl)


    print()
    if FAILS:
        print("FAILED %d / %d" % (len(FAILS), CHECKS[0]))
        for x in FAILS:
            print("  -", x)
        return 1
    print("ALL PASS (%d checks)" % CHECKS[0])
    return 0


if __name__ == "__main__":
    sys.exit(main())


