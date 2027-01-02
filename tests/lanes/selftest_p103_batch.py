# -*- coding: utf-8 -*-
"""P103 单测：抽点自适应 · 比点结构化 · CODEV.md 索引 · 白名单 · 迁移链路测 · 前端接线。

跑法（项目根目录为 cwd）：
    python tests/lanes/selftest_p103_batch.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of, src_path      # noqa: E402  P184：codev.py 已拆成 7 个模块；P191 拆包后读碎片拼接；P191 拆包后读碎片拼接
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "webapp"))
os.environ.setdefault("LANES_ROOT", str(ROOT))

import codev_md  # noqa: E402
import codev_plan  # noqa: E402
import codev_render as cr  # noqa: E402
import handlers_lanes as H  # noqa: E402
from lanes import codev as cv  # noqa: E402

CVS = src_of("lanes/codev.py")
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


def _edit(fps=10, shots=None, title="P103"):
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
            "style": "signal", "frames": int(round(t * fps)), "title": title,
            "shots": out}


def _paint(frames, n, patch=None):
    """有结构的帧：纯色图的 dHash 全是 0 位，测不出任何差异。"""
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


# ── 1. 抽点按镜长自适应 ─────────────────────────────────────────────
print("\n── 1. 抽点按镜长自适应（2–8 个） ──")
E = _edit(fps=10, shots=[{"type": "title", "dur": 1.0},   # 10 帧：短镜
                         {"type": "bars", "dur": 12.0},   # 120 帧：长镜
                         {"type": "quote", "dur": 3.0}])  # 30 帧：中镜
plan = cr.probe_plan(E)
eq("每镜一行", len(plan), 3)
eq("短镜至少 2 个点", plan[0]["want"], 2)
eq("长镜封顶 8 个点", plan[1]["want"], 8)
eq("中镜点数跟着秒数走", plan[2]["want"], 3)
ok("短镜点数不超过帧数", plan[0]["count"] <= plan[0]["span"], plan[0])
ok("长镜步长明显大于 1", plan[1]["step"] > 8, plan[1])
ok("步长永远 ≥1", all(r["step"] >= 1 for r in plan), plan)
ok("点数夹在 2–8（帧数够时）", all(2 <= r["want"] <= 8 for r in plan), plan)
# 帧数不够的镜：不为 3 帧去抽 8 个点
E3 = _edit(fps=10, shots=[{"type": "title", "dur": 0.3}])
p3 = cr.probe_plan(E3)
ok("三帧的镜最多抽三帧", p3[0]["count"] <= 3, p3)

with tempfile.TemporaryDirectory(prefix="p103_plan_") as td:
    fd = Path(td) / "frames"
    _paint(fd, 160)
    got = cr.probe_sigs(E, fd, "jpg")
    want_n = sum(r["count"] for r in plan)
    eq("实际抽到的点等于计划总数", len(got), want_n)
    ok("每点带镜号/帧号/指纹/结构度",
       all(set(("shot", "idx", "dhash", "grad")) <= set(p) for p in got), got[:1])
    ok("长镜抽到的点确实比短镜多",
       len([p for p in got if p["shot"] == 2]) > len([p for p in got if p["shot"] == 1]),
       [p["shot"] for p in got])
    ok("显式 step 仍然优先（排查用）",
       len(cr.probe_sigs(E, fd, "jpg", step=1000)) == 6,
       len(cr.probe_sigs(E, fd, "jpg", step=1000)))

# ── 2. 比点结构化：checked / unclear / stale_at ──────────────────────
print("── 2. 比点结构化清单 ──")
with tempfile.TemporaryDirectory(prefix="p103_checked_") as td:
    out = Path(td)
    fd = out / "frames"
    E2 = _edit(fps=10, shots=[{"type": "title", "dur": 3.0}, {"type": "bars", "dur": 3.0}])
    _paint(fd, 60)
    doc = {"v": 1, "frames": 60, "expect": 60, "fps": 10, "ext": "jpg",
           "shot_sigs": codev_plan.shot_sigs(E2),
           "scene_sig": "aaaaaaaaaa",
           "tail_sigs": cr.tail_sigs(E2, fd, "jpg"),
           "probe_sigs": cr.probe_sigs(E2, fd, "jpg", step=10)}
    (fd / "frames.json").write_text(json.dumps(doc), encoding="utf-8")
    E2b = _edit(fps=10, shots=[{"type": "title", "dur": 3.0},
                               {"type": "quote", "dur": 3.0, "text": "换了"}])

    det = {}
    start, shot, why, note = cv.render_plan(out, E2b, fd, scene="aaaaaaaaaa", detail=det)
    eq("没改内容 → 续渲", why, "hash")
    ok("清单里有比过的点", len(det.get("checked") or []) >= 2, det)
    ok("没改动时每个点都标对上了",
       all(c.get("ok") is True for c in det.get("checked") or []), det.get("checked"))
    ok("清单带比了几个点", int(det.get("checked_count") or 0) >= 2, det)
    ok("不打 detail 也不报错（向后兼容）",
       cv.render_plan(out, E2b, fd, scene="aaaaaaaaaa")[2] == "hash")

    # 中间一帧被换：要点得出是哪一帧、旧新值都给
    _paint(fd, 35, patch={10: (250, 250, 250)})
    det2 = {}
    start, shot, why, note = cv.render_plan(out, E2b, fd, scene="aaaaaaaaaa", detail=det2)
    eq("中间帧被换 → stale", why, "stale")
    ok("清单标出了是哪一帧", det2.get("stale_at") == 10, det2)
    bad = [c for c in det2.get("checked") or [] if c.get("ok") is False]
    ok("那一点记成不一样，且带旧新指纹",
       bad and bad[0].get("old") and bad[0].get("new"), bad)

    # 素帧：判不了要单列，不混成"对上了"
    # 两个前提缺一不可：① 帧要齐（不齐会先判"帧不齐"就返回）；
    # ② 表要有一镜变了（每镜指纹全一样时会直接判"内容没变、一帧不渲"，根本走不到比点）。
    # 第二次写这条测试又栽在②上。
    _paint(fd, 60)  # 先全部画成有结构的帧
    from PIL import Image as _I  # _paint 里的 patch 仍会画线，素帧只能直接覆盖
    _I.new("RGB", (108, 192), (18, 24, 34)).save(fd / "00010.jpg")  # 第 10 帧纯色
    doc["probe_sigs"] = [dict(p) for p in doc["probe_sigs"]]
    (fd / "frames.json").write_text(json.dumps(doc), encoding="utf-8")
    det3 = {"checked": [], "unclear": []}
    _s3, _sh3, _w3, _n3 = cv.render_plan(out, E2b, fd, scene="aaaaaaaaaa", detail=det3)
    ok("素帧进 unclear 而不是判成对",
       any(c.get("ok") is None for c in det3.get("checked") or []), (det3, _w3, _n3))
    ok("unclear 每条写清为什么", all(c.get("why") for c in det3.get("unclear") or []), det3)
    ok("素帧不当成内容变了", _w3 == "hash", (_w3, _n3))

# ── 3. 落账与白名单 ────────────────────────────────────────────────
print("── 3. 比点进账、白名单放行 ──")
ok("C4 落账时带 checked", '_ev["checked"]' in CVS)
ok("C4 落账时带 unclear", '_ev["unclear"]' in CVS)
with tempfile.TemporaryDirectory(prefix="p103_led_") as td:
    out = Path(td)
    cv._gate_log(out, "render", ms=1200, start_frames=150, total_frames=450,
                 saved_pct=33.3, from_shot=2, why="hash", note="前缀比过 4 个点",
                 checked=[{"idx": 149, "grad": 6.2, "ok": True},
                          {"idx": 30, "grad": 0.5, "ok": None}],
                 unclear=[{"idx": 30, "grad": 0.5, "why": "太素"}],
                 checked_count=4, unclear_count=1)
    led = H._gate_ledger(out)
    evs = [e for e in (led.get("events") or []) if e.get("ev") == "render"]
    ok("账里能读回比点", evs and len(evs[0].get("checked") or []) == 2, evs)
    ok("账里能读回判不了", evs and len(evs[0].get("unclear") or []) == 1, evs)
    ok("账里带比了几个点", evs and evs[0].get("checked_count") == 4, evs)

# ── 4. CODEV.md 分层索引 ───────────────────────────────────────────
print("── 4. CODEV.md 分层索引 ──")
with tempfile.TemporaryDirectory(prefix="p103_md_") as td:
    out = Path(td)
    E4 = _edit(fps=10, shots=[
        {"type": "title", "dur": 6.0, "kicker": "K", "title": "标题"},
        {"type": "bars", "dur": 6.0, "title": "柱子",
         "items": [{"k": "甲", "v": 0.75}, {"k": "乙", "v": 0.42}]},
        {"type": "quote", "dur": 3.5, "text": "一句话", "by": "某人"}])
    (out / "edit.json").write_text(json.dumps(E4, ensure_ascii=False), encoding="utf-8")
    (out / "frames").mkdir()
    fm = {"v": 1, "frames": 155, "expect": 155, "fps": 10, "total_sec": 15.5,
          "ext": "jpg", "scene_sig": "3319169b6c",
          "codev": {"static": {"rendered": 105, "copied": 0}},
          "probe_plan": cr.probe_plan(E4)}
    (out / "frames" / "frames.json").write_text(json.dumps(fm), encoding="utf-8")
    (out / "gate.json").write_text(json.dumps({
        "round": 3, "exit": "confirm",
        "events": [{"at": "2026-12-25 10:00:00", "ev": "render", "why": "hash",
                    "start_frames": 60, "saved_pct": 61.3,
                    "note": "前缀比过 4 个点"}]}, ensure_ascii=False), encoding="utf-8")
    (out / "codev_report.json").write_text(json.dumps({
        "ok": True,
        "info": {"final": "E01.mp4", "shots": 3, "total_sec": 15.5, "fps": 10},
        "metrics": {"mp4_sec": 15.5, "mp4_bytes": 2198588, "final": "E01.mp4"}},
        ensure_ascii=False), encoding="utf-8")

    body, card = codev_md.build(out)
    for head in ("## 卡片", "## 概览", "## 时间线", "## 每镜"):
        ok("索引有「%s」这一层" % head.replace("## ", ""), head in body)
    ok("卡片 3–6 行", 3 <= len(card) <= 6, card)
    ok("卡片不带 markdown 记号", all("##" not in c and "|" not in c for c in card), card)
    ok("卡片写了镜数", "3 镜" in card[0], card)
    ok("卡片写了续渲与省帧", any("续渲" in c and "61.3" in c for c in card), card)
    ok("卡片写了门开过几轮", any("门开过 3 轮" in c for c in card), card)
    ok("时间线每镜一行", body.count("| 1 | title") == 1 and body.count("| 3 | quote") == 1, body[-600:])
    ok("每镜一节", body.count("### 第 ") == 3, body.count("### 第 "))
    ok("概览写了画帧内核", "3319169b6c" in body)
    ok("概览写了真渲帧数", "105" in body)
    ok("柱子百分比写成数", "甲 75%" in body and "乙 42%" in body, body[-900:])
    ok("抽点计划进了每镜", "抽点：" in body)
    ok("索引里没有任何盘符路径",
       not any(x in body for x in ("E:\\", "C:\\", "Users", "AppData")), "")
    ok("索引声明不手改", "不手改" in body)

# ── 5. 详情接口把新字段端出来 ───────────────────────────────────────
print("── 5. 详情接口端出新字段 ──")
for key in ('"render_checked"', '"render_unclear"', '"checked_count"',
            '"probe_plan"', '"frames_url"', '"frame_ext"',
            '"md_card"', '"md_url"'):
    ok("payload 有 %s" % key.strip('"'), key in HL)
ok("导出账有比点那一行", "比点：" in HL)
ok("导出账写明字节只做参考", "字节只做参考" in HL)
ok("C6 落 CODEV.md", "codev_md" in CVS and "CODEV.md" in CVS)
ok("索引生成失败不判任务失败", "ctx.warnings.append" in CVS.split("CODEV.md")[-1][:400], "")

# ── 6. 迁移链路测：坏表 → 迁移 → 真能过 C1 ──────────────────────────
print("── 6. 迁移链路测（坏表 → 迁移 → 过 C1） ──")
bad = {
    "title": "链路测", "total_sec": 0,
    "shots": [
        {"type": "title", "dur": -3, "text": 123, "title": ["不是文字"]},
        {"type": "bars", "dur": 999, "title": "柱",
         "items": [{"k": "甲", "v": 2}, {"k": "乙", "v": "x"}, {"k": "丙", "v": -1}]},
        {"type": "quote", "dur": 6.0, "text": "一句话", "by": "某人"},
        {"type": "steps", "dur": 6.0, "items": ["一", "二"]},
    ]}
clean, notes = codev_plan.migrate_src(json.loads(json.dumps(bad)))
ok("迁移留了说明", len(notes) >= 5, notes)
ok("负镜长交回默认", "dur" not in clean["shots"][0], clean["shots"][0])
eq("超上限镜长夹到上限", clean["shots"][1]["dur"], codev_plan.SHOT_MAX)
eq("v=2 夹到 1", clean["shots"][1]["items"][0]["v"], 1.0)
eq("v 非数字写 0", clean["shots"][1]["items"][1]["v"], 0.0)
eq("v 负数写 0", clean["shots"][1]["items"][2]["v"], 0.0)
eq("数字 text 写成文字", clean["shots"][0]["text"], "123")
ok("list title 不再被清成空串（空串过不了必填）",
   clean["shots"][0]["title"] not in ("", None) and "不是文字" in clean["shots"][0]["title"],
   clean["shots"][0]["title"])
_built, _why = False, ""
try:
    _edit_out = codev_plan.build(clean, ar="9:16", fps=30, style="signal")
    _built = True
    ok("迁移后总时长达标", float(_edit_out.get("total_sec") or 0) >= codev_plan.TOTAL_MIN,
       _edit_out.get("total_sec"))
    ok("迁移后镜数不变", len(_edit_out.get("shots") or []) == 4,
       _edit_out.get("shots"))
    ok("迁移后每镜都在 1.0–12.0 之间",
       all(codev_plan.SHOT_MIN <= float(s.get("dur") or 0) <= codev_plan.SHOT_MAX
           for s in (_edit_out.get("shots") or [])),
       [(s.get("type"), s.get("dur")) for s in (_edit_out.get("shots") or [])])
    ok("迁移后柱值都在 0–1",
       all(0.0 <= float(it.get("v") or 0) <= 1.0
           for s in (_edit_out.get("shots") or [])
           for it in (s.get("items") or []) if isinstance(it, dict)))
except Exception as _e:
    _why = str(_e)[:200]
ok("坏表迁移后真能过 C1（不是只有返回值对）", _built, _why)

# ── 7. 前端接线 ────────────────────────────────────────────────────
print("── 7. 前端接线 ──")
ok("有拼帧地址的函数", "const frameHref" in JS)
ok("帧号补零到五位", "padStart(5, '0')" in JS or 'padStart(5, "0")' in JS)
ok("帧号用新窗口打开", "target=\"_blank\"" in JS)
ok("有比点清单块", "probeBlock" in JS and "render_checked" in JS)
ok("有判不了清单块", "render_unclear" in JS)
ok("有抽点计划表", "probe_plan" in JS)
ok("首页有索引卡片块", "mdBlock" in JS and "md_card" in JS)
ok("卡片块插在详情最上面", JS.index("${mdBlock}") < JS.index("${gateBlock}"), "")
ok("比点块插在续渲说明之后", JS.index("${whyBlock}") < JS.index("${probeBlock}"), "")
ok("成片那行标了字节只做参考", "字节只做参考" in JS)

print("\n%s  P103：%d 通过 / %d 失败" % ("全绿" if not OK[1] else "有失败", OK[0], OK[1]))
sys.exit(1 if OK[1] else 0)
