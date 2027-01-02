# -*- coding: utf-8 -*-
"""P100 单测：内核指纹 · 越界值拒绝与迁移 · 改表时间与纯等待 · 留档上限进配置 · 摘要带前后值。

跑法（与其它批次一致）：
  set PYTHONNOUSERSITE=1 & set PYTHONPATH=<root>\\scripts;<root>\\webapp
  set LANES_ROOT=<root> & python tests\\lanes\\selftest_p100_batch.py
"""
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

HL = src_path("handlers_lanes.py").read_text(encoding="utf-8")
JS = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
CVS = src_of("lanes/codev.py")
SVS = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
CRS = (ROOT / "scripts" / "codev_render.py").read_text(encoding="utf-8")


def _why_branch():
    """把"哪些出口会落渲染事件"从源码里读出来。

    钉字面量（'elif _why in ("prefix", "scene")'）在 P101 加 stale 时会误报——
    行为没退化，只是多了一个出口。所以解析元组内容，只看集合。
    P102 起条件改成了排除法（只要理由不是 none 就落），那种写法下回一个
    特殊标记 ALL，表示"除了 none 全落"。
    """
    import re
    if re.search(r'elif _why and _why != "none"', CVS):
        return {"ALL"}          # 排除法：覆盖所有已知出口
    m = re.search(r'elif _why in \(([^)]*)\)', CVS)
    if not m:
        return set()
    return {x.strip().strip('"').strip("'") for x in m.group(1).split(",") if x.strip()}


def _edit(fps=1, shots=None, frames=None):
    sh = shots or [
        {"i": 1, "type": "title", "t0": 0.0, "t1": 1.0, "dur": 1.0, "text": "一"},
        {"i": 2, "type": "bars", "t0": 1.0, "t1": 2.0, "dur": 1.0,
         "title": "采样", "items": [{"k": "采样", "v": 0.42}, {"k": "续期", "v": 0.61}]},
        {"i": 3, "type": "quote", "t0": 2.0, "t1": 3.0, "dur": 1.0, "text": "三"},
    ]
    n = frames if frames is not None else int(round(sh[-1]["t1"] * fps))
    return {"fps": fps, "total_sec": float(sh[-1]["t1"]), "w": 1080, "h": 1920,
            "ar": "9:16", "style": "signal", "frames": n, "title": "P100", "shots": sh}


# ── 1. 画帧内核的指纹 ───────────────────────────────────────────────
print("── 1. 内核指纹 ──")
_real_scenes = cr.SCENES_DIR
with tempfile.TemporaryDirectory(prefix="p100_sc_") as td:
    sd = Path(td)
    (sd / "codev.js").write_text("// A\n", encoding="utf-8")
    (sd / "core.js").write_text("// core\n", encoding="utf-8")
    cr.SCENES_DIR = sd
    s1 = cr.scene_sig()
    eq("指纹 10 位", len(s1), 10)
    ok("指纹是纯十六进制", all(c in "0123456789abcdef" for c in s1), s1)
    eq("同内容同指纹", s1, cr.scene_sig())
    (sd / "codev.js").write_text("// A changed\n", encoding="utf-8")
    s2 = cr.scene_sig()
    ok("codev.js 改一个字就换指纹", s2 != s1, "%s vs %s" % (s1, s2))
    (sd / "codev.js").write_text("// A\n", encoding="utf-8")
    eq("改回去指纹也回得去", cr.scene_sig(), s1)
    (sd / "core.js").write_text("// core2\n", encoding="utf-8")
    ok("core.js 改了也算", cr.scene_sig() != s1)
    (sd / "core.js").write_text("// core\n", encoding="utf-8")
    _one = cr.scene_sig(files=("codev.js",))
    eq("只算一个文件也稳定", _one, cr.scene_sig(files=("codev.js",)))
    ok("只算一个文件与算两个不同（不会把两件事混成一个数）", _one != s1, "%s vs %s" % (_one, s1))
    (sd / "codev.js").unlink()
    ok("文件缺了也不抛、仍给 10 位", len(cr.scene_sig()) == 10)
cr.SCENES_DIR = _real_scenes
ok("真场景目录算得出指纹", len(cr.scene_sig()) == 10)

# ── 2. 内核变了就整段重造 ───────────────────────────────────────────
print("── 2. render_plan：内核变了 ──")
with tempfile.TemporaryDirectory(prefix="p100_plan_") as td:
    out = Path(td)
    fd = out / "frames"
    fd.mkdir()
    E = _edit()
    for i in range(0, 3):
        (fd / ("%05d.jpg" % i)).write_bytes(b"x")
    base = {"shot_sigs": cp.shot_sigs(E), "scene_sig": "aaaaaaaaaa"}
    (fd / "frames.json").write_text(json.dumps(base), encoding="utf-8")
    st, fs, why, note = cv.render_plan(out, E, fd, scene="bbbbbbbbbb")
    eq("内核变了 → 整段", (st, fs, why), (0, 0, "scene"))
    ok("说明里带新旧两个指纹", "aaaaaaaaaa" in note and "bbbbbbbbbb" in note, note)
    st, fs, why, note = cv.render_plan(out, E, fd, scene="aaaaaaaaaa")
    eq("内核没变 + 表没变 → 一帧不渲", (st, why), (None, "none"))
    # 内核变了优先于"表变了"：先说清为什么整段，不让"从第几镜"抢话
    E2 = _edit()
    E2["shots"][2] = dict(E2["shots"][2], text="三三")
    st, fs, why, note = cv.render_plan(out, E2, fd, scene="bbbbbbbbbb")
    eq("两个都变 → 报内核（整段的理由更靠前）", why, "scene")
    # 老任务没有 scene_sig：不能因为"多了个键"就整段
    (fd / "frames.json").write_text(json.dumps({"shot_sigs": cp.shot_sigs(E)}),
                                    encoding="utf-8")
    eq("老账没有内核指纹 → 不误判", cv.render_plan(out, E, fd, scene="cccccccccc")[2], "none")
    # 没传内核指纹 → 跳过这项比对
    (fd / "frames.json").write_text(json.dumps(base), encoding="utf-8")
    eq("不传内核 → 不比", cv.render_plan(out, E, fd, scene="")[2], "none")

# ── 3. 柱子越界：build 拒，历史源表迁移 ──────────────────────────────
print("── 3. 越界拒绝与迁移 ──")
_doc = {"title": "t", "shots": [
    {"type": "bars", "dur": 5.0, "items": [{"k": "采样", "v": 0.42}, {"k": "并排", "v": 64}]}]}
try:
    cp.build(json.dumps(_doc, ensure_ascii=False), ar="9:16", fps=30)
    ok("v=64 让 build 抛 EditError", False, "没抛")
except cp.EditError as e:
    ok("v=64 让 build 抛 EditError", True)
    ok("拒绝理由点名占比与 0–1",
       any("0–1" in x and "占比" in x for x in e.problems), str(e.problems))
_doc_ok = {"title": "t", "shots": [
    {"type": "bars", "dur": 5.0, "items": [{"k": "采样", "v": 0.42}, {"k": "并排", "v": 0.9}]},
    {"type": "quote", "dur": 5.0, "text": "补一段"},
    {"type": "quote", "dur": 5.0, "text": "再补一段"}]}
try:
    _e2 = cp.build(json.dumps(_doc_ok, ensure_ascii=False), ar="9:16", fps=30)
    eq("0–1 以内的值照收", _e2["shots"][0]["items"][1]["v"], 0.9)
except cp.EditError as e:
    ok("0–1 以内的值照收", False, str(e.problems))
_mig_doc = {"title": "t", "shots": [
    {"type": "bars", "dur": 5.0,
     "items": [{"k": "采样", "v": 0.42}, {"k": "并排", "v": "64"}, {"k": "续期", "v": 2}]}]}
_d2, _notes = cp.migrate_src(_mig_doc)
eq("两处越界都迁到 1.0",
   [_d2["shots"][0]["items"][1]["v"], _d2["shots"][0]["items"][2]["v"]], [1.0, 1.0])
eq("迁移说明两条", len(_notes), 2)
ok("说明里有镜号与柱名", "第 1 镜" in _notes[0] and "并排" in _notes[0], str(_notes))
ok("说明里保留了原值 64", "64" in _notes[0], _notes[0])
_clean = {"title": "t", "shots": [{"type": "bars", "items": [{"k": "a", "v": 0.5}]}]}
_d3, _n3 = cp.migrate_src(_clean)
eq("干净的表不迁移", _n3, [])
eq("不迁移时原值不动", _d3["shots"][0]["items"][0]["v"], 0.5)
eq("非 dict 原样返回", cp.migrate_src("x"), ("x", []))
eq("没有 shots 也不炸", cp.migrate_src({"shots": None})[1], [])

# ── 4. 摘要要带"从什么改成什么" ─────────────────────────────────────
print("── 4. 摘要前后值 ──")
D = cp.patch_digest(["dur"], {"dur": 6.0, "type": "bars"}, 2, old={"dur": 5.0})
ok("时长写「5.0→6.0s」", "5.0→6.0" in D, D)
ok("时长前面有「时长」", "时长" in D, D)
T = cp.patch_digest(["trans"], {"trans": "dissolve"}, 3, old={"trans": "cut"})
ok("转场写「cut→dissolve」", "cut→dissolve" in T, T)
S = cp.patch_digest(["dur"], {"dur": 5.0}, 1, old={"dur": 5.0})
eq("值没变就只写现值", S, "第1镜 dur=5.0")
N = cp.patch_digest(["dur"], {"dur": 6.0}, 1)
eq("没有旧值时只写现值", N, "第1镜 dur=6.0")
I = cp.patch_digest(["items"], {"items": [{"k": "并排", "v": 0.9}]}, 2)
eq("柱子仍是「名字=值」", I, "第2镜 柱=并排=0.9")
ok("摘要仍不超 40 字", len(D) <= 40 and len(T) <= 40 and len(I) <= 40)

# ── 5. 改表时间与纯等待分开 ─────────────────────────────────────────
print("── 5. 改表时间与纯等待 ──")
with tempfile.TemporaryDirectory(prefix="p100_led_") as td:
    out = Path(td)
    cv._gate_log(out, "open")
    cv._gate_log(out, "patch", shot=2, fields=["items"], ms=10665)
    cv._gate_log(out, "patch", shot=3, fields=["text"], ms=2335)
    cv._gate_log(out, "confirm", waited=12.8, waited_total=45.0)
    cv._gate_log(out, "render", start_frames=150, total_frames=450, why="hash")
    led = H._gate_ledger(out)
    eq("edit_ms = 两处改表之和", led.get("edit_ms"), 13000)
    eq("sample_total_ms 与 edit_ms 同源", led.get("sample_total_ms"), 13000)
    one = H._gate_one_line(json.loads((out / "gate.json").read_text(encoding="utf-8")))
    ok("人话里带「改表 13.0s」", "改表 13.0s" in one, one)
    ok("人话里仍带一共", "一共 45.0s" in one, one)
    ok("人话里带续渲自第 150 帧", "续渲自第 150 帧" in one, one)
    # 内核变了的那句人话
    cv._gate_log(out, "render", why="scene", note="内核变了")
    one2 = H._gate_one_line(json.loads((out / "gate.json").read_text(encoding="utf-8")))
    ok("人话里带「画帧内核变了」", "画帧内核变了" in one2, one2)
ok("导出账里有「改表 / 纯等待」那一行", "其中：改表 %.1f 秒 · 纯等待 %.1f 秒" in HL)
ok("ledger.json 里 render 带 why", '"why": e.get("why") or ""' in HL)

# 跨轮累计：必须接上一轮的墙钟总数，不能接「before + 最后一次续期之后」
with tempfile.TemporaryDirectory(prefix="p100_carry_") as td:
    out = Path(td)
    (out / "gate.json").write_text(json.dumps({
        "v": 1, "round": 13, "reopens_total": 13, "opened_at": "2026-12-25 13:45:02",
        "waited": 9.9, "waited_before": 104.3, "waited_total": 140.0,
        "events": [{"ev": "open"}]}), encoding="utf-8")
    _new = cv.gate_rotate(out)
    eq("换账接的是上一轮墙钟总数", _new.get("waited_before"), 140.0)
    eq("不再吃掉续期之前那段", _new.get("waited_before") != 114.2, True)
    (out / "gate.json").write_text(json.dumps({
        "v": 1, "round": 1, "opened_at": "x", "waited": 5.0,
        "waited_before": 10.0, "events": [{"ev": "open"}]}), encoding="utf-8")
    _new2 = cv.gate_rotate(out)
    eq("老账没有总数 → 退回相加", _new2.get("waited_before"), 15.0)

# ── 6. 留档上限进配置 ───────────────────────────────────────────────
print("── 6. 留档上限可配 ──")
ok("白名单里有 codev_sample_keep", '"codev_sample_keep"' in SVS)
ok("数值范围 2–20", '"codev_sample_keep": (2.0, 20.0)' in SVS)
ok("codev.py 读配置而不是只读常量", '_cfg(ctx, "codev_sample_keep"' in CVS)
ok("读出来夹在 2–20", "max(2, min(20, _keep))" in CVS)
ok("常量仍是默认值", "CODEV_SAMPLE_KEEP = 6" in CVS)

# ── 7. 落盘：一帧不渲的分支也要写内核指纹 ────────────────────────────
print("── 7. 落盘 ──")
with tempfile.TemporaryDirectory(prefix="p100_w_") as td:
    fd = Path(td) / "frames"
    fd.mkdir()
    for i in range(0, 3):
        (fd / ("%05d.jpg" % i)).write_bytes(b"x")
    doc = cr.write_ledgers(_edit(), fd, {"frames": 3}, "jpg", 10, True, 6,
                           start=0, why="scene", sigs=[], scene="abcdef1234")
    eq("frames.json 落 scene_sig", doc.get("scene_sig"), "abcdef1234")
    eq("why 也落盘", (doc.get("codev") or {}).get("render_why"), "scene")
    doc2 = cr.write_ledgers(_edit(), fd, {"frames": 3}, "jpg", 10, True, 6, sigs=[])
    ok("不传 scene 时自己算一个", len(str(doc2.get("scene_sig"))) == 10)
ok("一帧不渲的分支也写 scene_sig", 'doc["scene_sig"] = _scene' in CVS)
# P103：调用被拆成两行（多了一个 detail 参数），断言改成正则认跨行——
# 这是本项目第七次因为"钉一行源码的字面量"而误报。
import re as _re
ok("_c4 把内核指纹传进 render_plan",
   _re.search(r"render_plan\(out,\s*edit,\s*frames,\s*shot.*?scene=_scene", CVS, _re.S) is not None)

# ── 8. 页面与接口 ───────────────────────────────────────────────────
print("── 8. 页面与接口 ──")
ok("页面有「整段重造」的说法", "g.render_why === 'scene'" in JS and "整段重造" in JS)
ok("页面仍有一帧没渲的说法", "g.render_why === 'none'" in JS)
ok("页面仍有前缀打回的说法", "打回整段" in JS)
ok("导出账写「改成了」", '("digest", "改成了")' in HL)
ok("导出账理由表里有内核那条", '"none": "内容没变"' in HL and "前缀缺帧退回整段" in HL)
ok("导出账把 scene 翻成人话", '"scene": "画帧内核变了，整段重造"' in HL)
# 第 14 轮真机撞出来的：内核变了那条渲染事件没落，详情 render_why 读成空。
_bw = _why_branch()
ok("内核变了也落渲染事件", "ALL" in _bw or _bw >= {"prefix", "scene"}, sorted(_bw))
ok("渲染事件带说明", '"why": _why, "note": _plan_note' in CVS)
ok("apply_patch 把旧镜传给摘要", "old=cur" in CVS)
ok("C1 迁移后把源表写回", "publish.atomic_write_json(sheets, _raw_doc2)" in CVS)
ok("C1 步骤账里写明迁移几处", "迁移越界柱子值 %d 处" in CVS)

print("=" * 60)
print("P100 单测：%d 通过 / %d 失败" % (len(PASS), len(FAIL)))
if FAIL:
    print("失败项：" + "；".join(FAIL))
    sys.exit(1)

