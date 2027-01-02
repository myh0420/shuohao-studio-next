# -*- coding: utf-8 -*-
"""P101 单测：内核指纹上页面 · 前缀末帧校验 · 改表跨度 · 迁移账 · scene 帧数并排 · 注释级提示。"""
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of, src_path      # noqa: E402  P184：codev.py 已拆成 7 个模块；P191 拆包后读碎片拼接；P191 拆包后读碎片拼接
for p in (ROOT / "scripts", ROOT / "webapp"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
os.environ.setdefault("LANES_ROOT", str(ROOT))
os.environ.setdefault("PYTHONNOUSERSITE", "1")

PASS, FAIL = [], []


def ok(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print("  ok    %s" % name)
    else:
        FAIL.append(name)
        print("  FAIL  %s  %s" % (name, detail))


def eq(name, got, want):
    ok(name, got == want, "got=%r want=%r" % (got, want))


import codev_plan as cp  # noqa: E402
import codev_render as cr  # noqa: E402
import handlers_lanes as H  # noqa: E402
from lanes import codev as cv  # noqa: E402
from PIL import Image  # noqa: E402

JS = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
CVS = src_of("lanes/codev.py")
HL = src_path("handlers_lanes.py").read_text(encoding="utf-8")
CRS = (ROOT / "scripts" / "codev_render.py").read_text(encoding="utf-8")


def _edit(fps=10, dur=1.0, n=3):
    shots = []
    for i in range(n):
        shots.append({"i": i + 1, "type": "title", "t0": i * dur, "t1": (i + 1) * dur,
                      "dur": dur, "text": "第%d镜" % (i + 1)})
    return {"fps": fps, "total_sec": float(n * dur), "w": 1080, "h": 1920,
            "ar": "9:16", "style": "signal", "frames": int(round(n * dur * fps)),
            "title": "P101", "shots": shots}


def _paint(frames, n, fps, color=(20, 30, 40), patch=None):
    """画有纹理的帧。

    纯色图的 dHash 全是 0 位（P77 就踩过这个坑），拿纯色测"换了内容指纹会变"
    永远测不出来——不是代码坏了，是测试图没有结构。
    """
    from PIL import ImageDraw
    frames = Path(frames)
    frames.mkdir(parents=True, exist_ok=True)
    for i in range(n):
        c = color
        if patch and i in patch:
            c = patch[i]
        im = Image.new("RGB", (108, 192), c)
        dr = ImageDraw.Draw(im)
        # 每帧固定的斜纹：结构稳定、可比、又不是纯色
        for k in range(0, 108 + 192, 12):
            dr.line((k, 0, 0, k), fill=(c[0] + 20, c[1] + 20, c[2] + 20), width=3)
        dr.rectangle((8, 20, 60, 70), fill=(c[0] + 60, c[1] + 10, c[2] + 10))
        im.save(frames / ("%05d.jpg" % i))


# ── 1. 尾帧指纹 ────────────────────────────────────────────────────
print("── 1. 尾帧 dHash ──")
with tempfile.TemporaryDirectory(prefix="p101_tail_") as td:
    fd = Path(td) / "frames"
    E = _edit()
    _paint(fd, 30, 10)
    tails = cr.tail_sigs(E, fd, "jpg")
    eq("三镜三条尾帧指纹", len(tails), 3)
    eq("尾帧下标 = t1*fps-1", [t["idx"] for t in tails], [9, 19, 29])
    eq("镜号从 1 起", [t["shot"] for t in tails], [1, 2, 3])
    ok("指纹是 16 位十六进制",
       all(len(t["dhash"]) == 16 and all(c in "0123456789abcdef" for c in t["dhash"])
           for t in tails), tails[0])
    ok("单帧指纹与列表里的一致",
       cr.frame_dhash(fd, 9, "jpg") == tails[0]["dhash"])
    # 换掉第 29 帧的内容：指纹必须变（用有结构的图，纯色的 dHash 恒为 0）
    _paint(fd, 30, 10, patch={29: (240, 240, 240)})
    tails2 = cr.tail_sigs(E, fd, "jpg")
    ok("帧内容换了指纹就变", tails2[2]["dhash"] != tails[2]["dhash"],
       "%s vs %s" % (tails[2]["dhash"], tails2[2]["dhash"]))
    ok("别的镜不受影响", tails2[0]["dhash"] == tails[0]["dhash"])
    ok("缺帧跳过、不抛", cr.frame_dhash(fd, 999, "jpg") == "")

# ── 2. 前缀末帧对不上就整段 ─────────────────────────────────────────
print("── 2. render_plan：stale ──")
with tempfile.TemporaryDirectory(prefix="p101_stale_") as td:
    out = Path(td)
    fd = out / "frames"
    E = _edit()
    _paint(fd, 30, 10)
    tails = cr.tail_sigs(E, fd, "jpg")
    # 表变第 3 镜 → 起点 20 → 比的是 idx<20 的最近一条（第 2 镜的 19）
    E2 = _edit()
    E2["shots"][2] = dict(E2["shots"][2], text="换了")
    (fd / "frames.json").write_text(json.dumps({
        "shot_sigs": cp.shot_sigs(E), "scene_sig": "aaaaaaaaaa", "tail_sigs": tails}),
        encoding="utf-8")
    st, fs, why, note = cv.render_plan(out, E2, fd, scene="aaaaaaaaaa")
    eq("尾帧没动 → 正常续渲", (st, why), (20, "hash"))
    # 把第 19 帧换成完全不同的画面，模拟"文件名在、内容不是这一版"
    _paint(fd, 30, 10, patch={19: (250, 250, 250)})
    st, fs, why, note = cv.render_plan(out, E2, fd, scene="aaaaaaaaaa")
    eq("尾帧内容变了 → 退回整段", (st, fs, why), (0, 0, "stale"))
    ok("说明里带帧号与新旧指纹", ("第 19 帧" in note) and ("→" in note), note)
    # 老账没有 tail_sigs：不误判
    (fd / "frames.json").write_text(json.dumps({
        "shot_sigs": cp.shot_sigs(E), "scene_sig": "aaaaaaaaaa"}), encoding="utf-8")
    eq("没有尾帧指纹的账不误判", cv.render_plan(out, E2, fd, scene="aaaaaaaaaa")[2], "hash")
    # 内核变了还是要先报内核
    (fd / "frames.json").write_text(json.dumps({
        "shot_sigs": cp.shot_sigs(E), "scene_sig": "aaaaaaaaaa", "tail_sigs": tails}),
        encoding="utf-8")
    eq("内核变了仍然先报内核", cv.render_plan(out, E2, fd, scene="bbbbbbbbbb")[2], "scene")

# ── 3. 落盘：写完账就有尾帧指纹 ─────────────────────────────────────
print("── 3. 落盘 ──")
with tempfile.TemporaryDirectory(prefix="p101_w_") as td:
    fd = Path(td) / "frames"
    E = _edit()
    _paint(fd, 30, 10)
    doc = cr.write_ledgers(E, fd, {"frames": 30}, "jpg", 10, True, 6, sigs=cp.shot_sigs(E))
    eq("frames.json 落 tail_sigs", len(doc.get("tail_sigs") or []), 3)
    doc2 = cr.write_ledgers(E, fd, {"frames": 30}, "jpg", 10, True, 6,
                            tails=[{"shot": 1, "idx": 9, "dhash": "0" * 16}])
    eq("显式传 tails 就用传入的", doc2["tail_sigs"], [{"shot": 1, "idx": 9, "dhash": "0" * 16}])
ok("一帧不渲的分支也刷尾帧指纹", 'doc["tail_sigs"] = codev_render.tail_sigs' in CVS)
ok("write_ledgers 支持 tails 参数", "tails=None" in CRS)

# ── 4. 改表跨度 ────────────────────────────────────────────────────
print("── 4. 改表跨度 ──")
p1 = {"at": "2026-12-25 14:00:00", "ms": 2000}
p2 = {"at": "2026-12-25 14:00:12", "ms": 3000}
ms, span = H._edit_span([p1, p2])
eq("接口耗时是相加", ms, 5000)
eq("跨度含中间那段时间", span, 12000 + 5000)
eq("只有一条时跨度=耗时", H._edit_span([p1]), (2000, 2000))
eq("没有改表就是 0", H._edit_span([]), (0, 0))
eq("时间戳坏了不抛", H._edit_span([{"at": "坏", "ms": 1000}]), (1000, 1000))
with tempfile.TemporaryDirectory(prefix="p101_span_") as td:
    out = Path(td)
    cv._gate_log(out, "open")
    cv._gate_log(out, "patch", shot=2, fields=["items"], ms=2000)
    cv._gate_log(out, "patch", shot=3, fields=["text"], ms=3000)
    cv._gate_log(out, "confirm", waited=20.0, waited_total=40.0)
    led = H._gate_ledger(out)
    eq("账里 edit_ms 仍是接口耗时", led.get("edit_ms"), 5000)
    ok("账里多了 edit_span_ms", int(led.get("edit_span_ms") or 0) >= 5000,
       led.get("edit_span_ms"))
    one = H._gate_one_line(json.loads((out / "gate.json").read_text(encoding="utf-8")))
    ok("人话里带改表秒", "改表 5.0s" in one, one)
ok("导出账有「跨度」那一行", "跨度 %.1f 秒（第一下到最后一下）" in HL)
ok("跨度不大时不重复报", "if _sp > _e + 0.5:" in HL)
# 人话那份有跨度、机器读的那份没有，等于同一件事两处不一致（P100 白名单漏键的同类）
ok("ledger.json 也带 edit.span_ms", '"edit": {"ms": led.get("edit_ms")' in HL)
# 迁移记录只在 C1 那一步的说明里，跑完 job 快照只留最后一步 → 事后查不到。盘上那份要端出来。
ok("详情接口端出 migrations", '"migrations": _migs' in HL)
ok("页面显示源表迁移过几次", "源表迁移过" in JS)

# ── 5. 迁移账 ──────────────────────────────────────────────────────
print("── 5. 迁移账 ──")
with tempfile.TemporaryDirectory(prefix="p101_mig_") as td:
    out = Path(td)
    (out / "gate.json").write_text(json.dumps({"round": 7}), encoding="utf-8")
    cv._log_migrations(out, ["第 1 镜 并排=64→1.0", "第 1 镜 续期=2→1.0"])
    mj = json.loads((out / "migrations.json").read_text(encoding="utf-8"))
    eq("记了一条", len(mj["items"]), 1)
    eq("带上轮次", mj["items"][0]["round"], 7)
    eq("带上条数", mj["items"][0]["n"], 2)
    ok("带上原话", "64→1.0" in mj["items"][0]["notes"][0], mj["items"][0])
    cv._log_migrations(out, ["第 2 镜 柱=3→1.0"])
    mj2 = json.loads((out / "migrations.json").read_text(encoding="utf-8"))
    eq("跨轮累积成两条", len(mj2["items"]), 2)
    for i in range(45):
        cv._log_migrations(out, ["x%d" % i])
    mj3 = json.loads((out / "migrations.json").read_text(encoding="utf-8"))
    eq("只留最近 40 条", len(mj3["items"]), 40)
    ok("留的是最新的", mj3["items"][-1]["notes"][0] == "x44", mj3["items"][-1])
ok("C1 调了迁移账", "_log_migrations(out, _mig)" in CVS)

# ── 6. 详情与页面 ──────────────────────────────────────────────────
print("── 6. 详情与页面 ──")
ok("详情给内核指纹（当前内核）", '"scene_sig_now": _scene_now' in HL)
ok("详情给内核指纹（这一趟的）", '"scene_sig": _scene_sig' in HL)
ok("详情给「一致吗」", '"scene_sig_same"' in HL)
ok("详情给上一趟起渲帧", '"render_prev_start": _render_prev_start' in HL)
ok("上一趟起渲帧取自倒数第二条 render", "_renders[-2].get(\"start_frames\")" in HL)
ok("页面常态显示内核指纹", "画帧内核 <code>" in JS)
ok("页面说了「与当前代码一致」", "与当前代码一致" in JS)
ok("页面说了「下一趟会整段重造」", "下一趟会整段重造" in JS)
ok("页面有 stale 说法", "g.render_why === 'stale'" in JS and "前缀末帧" in JS)
ok("scene 分支说这一趟造多少帧", "上一趟只造了" in JS)
ok("页面续渲原因改成了先算变量", "let whyBlock" in JS and "${whyBlock}" in JS)
ok("导出账把 stale 翻成人话", "前缀某帧对不上退回整段" in HL)
ok("人话里有 stale 那句", "前缀某帧对不上，退回整段" in HL)
ok("C4 步骤提示注释级改动", "只有注释级改动也会走这条" in CVS)
# stale 是新出口，但它也必须落门账——P100 第 14 轮就是"真渲了、账里没这条"。
# P102 起落账条件改成排除法（只要理由不是 none 就落），所以这里两种写法都认：
# 枚举里有 stale，或者干脆排除了 none。钉死枚举会在加一种理由时误报（已经误报三次）。
import re as _re  # noqa: E402
_m = _re.search(r'elif _why(?: in \(([^)]*)\)| and _why != "none")', CVS)
_whys = ({x.strip().strip('"').strip("'") for x in _m.group(1).split(",")}
         if (_m and _m.group(1)) else set())
ok("stale 也落渲染事件",
   ("stale" in _whys) or bool(_m and not _m.group(1)), sorted(_whys) or "排除法：只要不是 none 就落")

print("=" * 60)
print("P101 单测：%d 通过 / %d 失败" % (len(PASS), len(FAIL)))
if FAIL:
    print("失败项：" + "；".join(FAIL))
    sys.exit(1)

