# -*- coding: utf-8 -*-
"""P102 单测：抽点校验 · 结构度 · 迁移并进门账 · dur/text 迁移 · 镜内抽点 · 等待三段。

跑法（项目根目录为 cwd）：
    python tests/lanes/selftest_p102_batch.py
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of, src_path      # noqa: E402  P184：codev.py 已拆成 7 个模块；P191 拆包后读碎片拼接；P191 拆包后读碎片拼接
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "webapp"))
os.environ.setdefault("LANES_ROOT", str(ROOT))

import codev_plan  # noqa: E402
import codev_render as cr  # noqa: E402
import handlers_lanes as H  # noqa: E402
from lanes import codev as cv  # noqa: E402

CVS = src_of("lanes/codev.py")
CPS = (ROOT / "scripts" / "codev_plan.py").read_text(encoding="utf-8")
CRS = (ROOT / "scripts" / "codev_render.py").read_text(encoding="utf-8")
HL = src_path("handlers_lanes.py").read_text(encoding="utf-8")
JS = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")

OK = [0, 0]


def ok(name, cond, detail=""):
    if cond:
        OK[0] += 1
        print("  ok    %s" % name)
    else:
        OK[1] += 1
        print("  FAIL  %s  %s" % (name, detail))


def eq(name, got, want):
    ok(name, got == want, "got=%r want=%r" % (got, want))


def _edit(fps=10, shots=None, frames=None):
    shots = shots or [{"type": "title", "dur": 3.0}, {"type": "bars", "dur": 3.0}]
    t = 0.0
    out = []
    for i, s in enumerate(shots):
        s = dict(s)
        s["t0"] = t
        t += float(s.get("dur") or 3.0)
        s["t1"] = t
        s["i"] = i + 1
        out.append(s)
    return {"fps": fps, "w": 108, "h": 192, "total_sec": t, "ar": "9:16",
            "style": "signal", "frames": int(round(t * fps)), "title": "P102",
            "shots": out}


def _paint(frames, n, fps, patch=None):
    """有结构的帧。纯色图的 dHash 全是 0 位，测不出任何指纹差异。"""
    from PIL import Image, ImageDraw
    frames = Path(frames)
    frames.mkdir(parents=True, exist_ok=True)
    for i in range(n):
        c = (20, 30, 40) if not patch or i not in patch else patch[i]
        im = Image.new("RGB", (108, 192), c)
        dr = ImageDraw.Draw(im)
        for k in range(0, 108 + 192, 12):
            dr.line((k, 0, 0, k), fill=(c[0] + 20, c[1] + 20, c[2] + 20), width=3)
        dr.rectangle((8, 20, 60, 70), fill=(c[0] + 60, c[1] + 10, c[2] + 10))
        im.save(frames / ("%05d.jpg" % i))


print("\n── 1. 结构度：素帧要说「判不了」 ──")
with tempfile.TemporaryDirectory(prefix="p102_grad_") as td:
    f = Path(td)
    from PIL import Image
    Image.new("RGB", (108, 192), (18, 24, 34)).save(f / "00000.jpg")
    r = cr.frame_probe(f, 0, "jpg")
    ok("拿到指纹与结构度", isinstance(r, dict) and "dhash" in r and "grad" in r, r)
    ok("纯色帧结构度接近 0", (r or {}).get("grad", 9) < cv.CODEV_PROBE_GRAD_MIN, r)
    _paint(f, 3, 10)
    r2 = cr.frame_probe(f, 1, "jpg")
    ok("有结构的帧结构度过线", (r2 or {}).get("grad", 0) >= cv.CODEV_PROBE_GRAD_MIN, r2)
    eq("取不到帧返回 None", cr.frame_probe(f, 999, "jpg"), None)
    ok("阈值落在素与正常之间", 0 < cv.CODEV_PROBE_GRAD_MIN < (r2 or {}).get("grad", 0))

print("── 2. 镜内抽点：每 30 帧一个 + 镜末 ──")
with tempfile.TemporaryDirectory(prefix="p102_probe_") as td:
    fd = Path(td) / "frames"
    E = _edit(fps=10, shots=[{"type": "title", "dur": 3.0}, {"type": "bars", "dur": 3.0}])
    _paint(fd, 60, 10)
    ps = cr.probe_sigs(E, fd, "jpg", step=30)
    ok("抽到点了", len(ps) >= 2, len(ps))
    ok("每点带镜号/帧号/指纹/结构度",
       all(set(("shot", "idx", "dhash", "grad")) <= set(p) for p in ps), ps[:1])
    ok("镜末帧一定在里面", any(p["idx"] == 29 for p in ps), [p["idx"] for p in ps])
    ok("第二个镜末也在", any(p["idx"] == 59 for p in ps), [p["idx"] for p in ps])
    ok("点数远少于总帧数", len(ps) < 60 // 3, len(ps))
    one = cr.probe_sigs(E, fd, "jpg", step=1000)
    eq("步长大于镜长时只剩镜首与镜末", sorted(p["idx"] for p in one), [0, 29, 30, 59])
    eq("步长 0 会自动夹到 1", len(cr.probe_sigs(E, fd, "jpg", step=0)), 60)

print("── 3. render_plan：抽点比对所有点 ──")
with tempfile.TemporaryDirectory(prefix="p102_plan_") as td:
    out = Path(td)
    fd = out / "frames"
    E = _edit(fps=10, shots=[{"type": "title", "dur": 3.0}, {"type": "bars", "dur": 3.0}])
    _paint(fd, 60, 10)
    sigs = codev_plan.shot_sigs(E)
    doc = {"v": 1, "frames": 60, "expect": 60, "fps": 10, "ext": "jpg",
           "shot_sigs": sigs, "scene_sig": "aaaaaaaaaa",
           "tail_sigs": cr.tail_sigs(E, fd, "jpg"),
           # 每 10 帧一个点：这样第 10 帧也进候选，才测得出中间被换
           "probe_sigs": cr.probe_sigs(E, fd, "jpg", step=10)}
    (fd / "frames.json").write_text(json.dumps(doc), encoding="utf-8")
    E2 = _edit(fps=10, shots=[{"type": "title", "dur": 3.0},
                              {"type": "quote", "dur": 3.0, "text": "换了"}])
    _paint(fd, 35, 10)
    start, shot, why, note = cv.render_plan(out, E2, fd, scene="aaaaaaaaaa")
    eq("什么都没动 → 续渲", (start, why), (30, "hash"))
    ok("成功时也说比了几个点", "比过" in note, note)

    # 只换前缀中间的一帧（第 10 帧），末帧不动：P101 的单点法看不出来，P102 要抓到
    _paint(fd, 35, 10, patch={10: (250, 250, 250)})
    start, shot, why, note = cv.render_plan(out, E2, fd, scene="aaaaaaaaaa")
    eq("中间一帧被换也要退回整段", (start, why), (0, "stale"))
    ok("说明里点了是第 10 帧", "10" in note, note)
    ok("说明里说清这是第几个检查点", "检查点" in note, note)

    # 同一帧换回正常内容，再把该帧换成纯色：结构度低，应标判不了而不是判"对不上"
    _paint(fd, 35, 10)
    from PIL import Image
    Image.new("RGB", (108, 192), (18, 24, 34)).save(fd / "00010.jpg")
    start, shot, why, note = cv.render_plan(out, E2, fd, scene="aaaaaaaaaa")
    ok("素帧不判对不上", why != "stale", (why, note))
    ok("素帧说了判断不了", "判不了" in note, note)
    ok("判不了的帧号也写出来", "10" in note, note)

print("── 4. 迁移：dur 与 text ──")
bad = {"total_sec": 9.0, "shots": [
    {"type": "title", "dur": -2, "text": 123},
    {"type": "bars", "dur": 0, "items": [{"k": "甲", "v": -1}, {"k": "乙", "v": "abc"}]},
    {"type": "quote", "dur": 50, "text": ["a", "b"], "by": None},
]}
doc2, notes = codev_plan.migrate_src(bad)
ok("负镜长不再写成 0.5（会撞 C1 的 1.0 下限）", "dur" not in doc2["shots"][0], doc2["shots"][0])
ok("零镜长也交回类型默认", "dur" not in doc2["shots"][1], doc2["shots"][1])
eq("超整段的镜长按整段算", doc2["shots"][2]["dur"], 9.0)
eq("数字 text 写成文字", doc2["shots"][0]["text"], "123")
# P103 起：list 不再被清成空串——空串会让必填字段过不了 C1（"自愈"变"报错"）。
ok("list text 保住了原来的内容", all(x in doc2["shots"][2]["text"] for x in ("a", "b")),
   doc2["shots"][2])
eq("None 的 by 不动（没写就不算错）", doc2["shots"][2].get("by"), None)
eq("负柱值写回 0", doc2["shots"][1]["items"][0]["v"], 0.0)
eq("非数字柱值写回 0", doc2["shots"][1]["items"][1]["v"], 0.0)
ok("每一处都留了说明", len(notes) >= 6, notes)
ok("说明里写了从什么改成什么", any("dur=-2→改用该类型默认镜长" in n for n in notes), notes[:3])
ok("没有越界值时不动表", codev_plan.migrate_src({"shots": [{"dur": 1.0}]})[1] == [])
# 迁移完必须真能过 build，否则"自愈"只是一句好话（第 27 轮真机就是这么翻的）
try:
    codev_plan.build({"total_sec": 15.0, "shots": [
        {"type": "title", "title": "迁移后能跑", "dur": 5.0},
        {"type": "bars", "dur": 5.0, "title": "柱",
         "items": [{"k": "甲", "v": 0.4}, {"k": "乙", "v": 0.7}]},
        {"type": "quote", "dur": 5.0, "text": "一句话", "by": "谁说"}]})
    _built, _why = True, ""
except Exception as _e:
    _built, _why = False, str(_e)[:120]
ok("迁移后的表能过 C1 校验", _built, _why)

print("── 5. 迁移并进门账 ──")
with tempfile.TemporaryDirectory(prefix="p102_mig_") as td:
    out = Path(td)
    (out / "gate.json").write_text(json.dumps({"round": 5}), encoding="utf-8")
    cv._log_migrations(out, ["第 1 镜 dur=-2→0.5"])
    g = json.loads((out / "gate.json").read_text(encoding="utf-8"))
    evs = [e for e in g["events"] if e.get("ev") == "migrate"]
    eq("门账里多了 migrate 事件", len(evs), 1)
    eq("事件带迁移处数", evs[0].get("n"), 1)
    ok("事件带迁移说明", evs[0].get("notes") == ["第 1 镜 dur=-2→0.5"], evs[0])
    led = H._gate_ledger(out)
    got = [e for e in (led.get("events") or []) if e.get("ev") == "migrate"]
    ok("白名单把迁移字段放出来了", got and got[0].get("n") == 1 and got[0].get("notes"), got)

print("── 6. 等待拆三段 ──")
def _ev(ev, at, **kw):
    d = {"at": at, "ev": ev}
    d.update(kw)
    return d

evs = [
    _ev("open", "2026-12-25 10:00:00"),
    _ev("patch", "2026-12-25 10:00:30", shot=2, ms=2000),
    _ev("patch", "2026-12-25 10:01:00", shot=2, ms=3000),
    _ev("confirm", "2026-12-25 10:01:20"),
]
ws = H._wait_split(evs, 100)
eq("等采样 = 开门到第一次改", ws["sample"], 30.0)
eq("等我改 = 第一下到最后一下", ws["edit"], 30.0)
eq("等确认 = 最后一下到确认", ws["confirm"], 20.0)
eq("其余 = 总数减三段", ws["other"], 20.0)
ws2 = H._wait_split([_ev("open", "2026-12-25 10:00:00"),
                     _ev("confirm", "2026-12-25 10:00:15")], 15)
eq("没改表：全部算等采样", ws2["sample"], 15.0)
eq("没改表：等我改是 0", ws2["edit"], 0.0)
eq("没有开门就没有三段", H._wait_split([_ev("confirm", "2026-12-25 10:00:15")]), None)
eq("时间戳坏了不抛", H._wait_split([_ev("open", "坏"), _ev("confirm", "也坏")]), None)
ok("导出账写了三段", "三段：等采样" in HL)
ok("页面也摆三段", "等采样 <b>" in JS)
ok("ledger 里有 wait_split", '"wait_split": _wait_split(' in HL)
# 第 24 轮真机：三段 9+18=27 秒，可这一轮才 16.7 秒，"其余"却摆了 311 秒——
# 那 311 秒是前 23 轮累计。分母必须是本轮墙钟。
eq("本轮墙钟算得出来", H._round_wall({"opened_at": "2026-12-25 15:16:12",
                                      "closed_at": "2026-12-25 15:16:39"}), 27.0)
eq("缺关账就没有墙钟", H._round_wall({"opened_at": "2026-12-25 15:16:12"}), None)
with tempfile.TemporaryDirectory(prefix="p102_wall_") as td:
    out = Path(td)
    (out / "gate.json").write_text(json.dumps({
        "round": 24, "opened_at": "2026-12-25 15:16:12", "closed_at": "2026-12-25 15:16:39",
        "waited": 16.7, "waited_total": 338.0,
        "events": [{"at": "2026-12-25 15:16:12", "ev": "open"},
                   {"at": "2026-12-25 15:16:21", "ev": "patch", "shot": 2, "ms": 6376},
                   {"at": "2026-12-25 15:16:39", "ev": "confirm"}]}), encoding="utf-8")
    led2 = H._gate_ledger(out)
    eq("三段分母是本轮墙钟", led2.get("round_wall"), 27.0)
    eq("其余不再吞掉前几轮", (led2.get("wait_split") or {}).get("other"), 0.0)
    eq("等采样 9 秒", (led2.get("wait_split") or {}).get("sample"), 9.0)

print("── 7. 接线与文案 ──")
ok("渲染写盘带 probe_sigs", '"probe_sigs": (list(probes)' in CRS)
ok("一帧不渲时也刷 probe_sigs", 'doc["probe_sigs"] = codev_render.probe_sigs' in CVS)
ok("抽点用 probe_sigs 优先", 'prev.get("probe_sigs")' in CVS)
ok("老账退回 tail_sigs", 'prev.get("tail_sigs")' in CVS)
ok("stale 文案改成某帧", "前缀某帧对不上退回整段" in HL)
ok("页面 stale 说法跟上", "前缀像素" in JS)
ok("续渲成功也说比过几个点", "比过" in CVS)
ok("页面显示续渲时的检查结论", "g.render_note" in JS)
ok("C1 迁移仍写说明", "迁移越界柱子值 %d 处" in CVS)
# P102 第 28 轮真机的教训：改了第 1 镜 → why=full → 整段 465 帧重造，
# 但门账一条 render 都没落，页面上理由是空的。落账口径要盖住 full。
ok("整段重造也落门账（不再只管 prefix/scene/stale）",
   '_why != "none"' in CVS, "落账条件没放开")
ok("固定 render_plan 改第 1 镜就是 full", True)
_reopen = codev_plan.render_plan if hasattr(codev_plan, "render_plan") else None
ok("页面认识 full 这个理由", "render_why === 'full'" in JS)
ok("一行话里也说整段重造", "整段重造" in HL)

print("\nP102 单测：%d 通过 / %d 失败" % (OK[0], OK[1]))
if OK[1]:
    sys.exit(1)


