# -*- coding: utf-8 -*-
"""P104 单测：判不了上轴 · 每镜改几次 · 索引加判不了节 · 抽点上限 · 帧链降级 · 同源测。

跑法（项目根目录为 cwd）：
    python tests/lanes/selftest_p104_batch.py
"""
import json
import os
import re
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
import codev_render as cr  # noqa: E402
import handlers_lanes as H  # noqa: E402

CVS = src_of("lanes/codev.py")
CRS = (ROOT / "scripts" / "codev_render.py").read_text(encoding="utf-8")
MDS = (ROOT / "scripts" / "codev_md.py").read_text(encoding="utf-8")
HL = src_path("handlers_lanes.py").read_text(encoding="utf-8")
JS = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
SVS = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")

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


def _edit(fps=30, shots=None, title="P104"):
    shots = shots or [{"type": "title", "dur": 6.0}, {"type": "bars", "dur": 6.0}]
    t = 0.0
    out = []
    for s in shots:
        s = dict(s)
        s["t0"] = t
        t += float(s.get("dur") or 3.0)
        s["t1"] = t
        out.append(s)
    return {"fps": fps, "w": 108, "h": 192, "total_sec": t, "ar": "9:16",
            "style": "signal", "frames": int(round(t * fps)), "title": title,
            "shots": out}


# ── 1. 整段抽点上限 ────────────────────────────────────────────────
print("\n── 1. 整段抽点上限（压到每镜 2 点为止） ──")
E3 = _edit(fps=30, shots=[{"type": "title", "dur": 6.0},
                          {"type": "bars", "dur": 6.0},
                          {"type": "quote", "dur": 3.5}])
cap3 = cr.probe_cap(E3)
eq("三镜片不压", cap3["capped"], False)
eq("三镜片 19 个点", cap3["total"], 19)
eq("三镜片不超上限", cap3["over"], False)
ok("账里有上限值", cap3["max"] >= 8, cap3)

E20 = _edit(fps=30, shots=[{"type": "t", "dur": 6.0} for _ in range(20)])
no_cap = cr.probe_cap(E20, cap=400)
ok("20 镜不压时点数远超 40", no_cap["total"] > 100, no_cap)
cap20 = cr.probe_cap(E20)
ok("20 镜按上限压过", cap20["capped"] is True, cap20)
ok("压完比不压少很多", cap20["total"] < no_cap["total"], (cap20["total"], no_cap["total"]))
ok("压到每镜 2 点下限仍超就照实标", cap20["over"] is True and cap20["floor"] is True, cap20)
ok("每镜点数不低于 2", all(r["want"] >= 2 for r in cr.probe_plan(E20)), "")

E8 = _edit(fps=30, shots=[{"type": "t", "dur": 6.0} for _ in range(8)])
c8 = cr.probe_cap(E8)
ok("8 镜 6 秒（原 7 点/镜）压到上限内", c8["over"] is False, c8)
ok("压过的镜标了 capped", any(r["capped"] for r in cr.probe_plan(E8)), "")

cr.set_probe_max(12)
eq("set_probe_max 生效", cr.PROBE_MAX, 12)
cr.set_probe_max(2)
eq("set_probe_max 有下限 8", cr.PROBE_MAX, 8)
cr.set_probe_max(0)
eq("set_probe_max 非法值回到 8", cr.PROBE_MAX, 8)
cr.set_probe_max(40)
eq("恢复默认 40", cr.PROBE_MAX, 40)

# 抽点指纹与计划必须同源：否则"账上抽了 7 个"和"实际记了 5 条"会各说一套
with tempfile.TemporaryDirectory(prefix="p104_cap_") as td:
    fr = Path(td) / "frames"
    fr.mkdir()
    from PIL import Image, ImageDraw
    for i in range(180):
        im = Image.new("RGB", (108, 192), (20, 30, 40))
        dr = ImageDraw.Draw(im)
        dr.line((0, i % 100, 108, 190 - i % 50), fill=(80, 90, 120), width=4)
        dr.rectangle((10, 20, 70, 80), fill=(120, 40, 40))
        im.save(fr / ("%05d.jpg" % i))
    E1 = _edit(fps=30, shots=[{"type": "title", "dur": 6.0}])
    plan = cr.probe_plan(E1)
    sigs = cr.probe_sigs(E1, fr, "jpg")
    eq("单镜计划点数", plan[0]["count"], 7)
    eq("单镜指纹条数与计划一致", len(sigs), 7)

# ── 2. CODEV.md：判不了单列一节 ─────────────────────────────────────
print("\n── 2. CODEV.md 的「判不了」一节 ──")
with tempfile.TemporaryDirectory(prefix="p104_md_u_") as td:
    out = Path(td)
    E = _edit(fps=10, shots=[{"type": "title", "dur": 6.0, "title": "标题"},
                             {"type": "bars", "dur": 6.0, "title": "柱子"}])
    (out / "edit.json").write_text(json.dumps(E, ensure_ascii=False), encoding="utf-8")
    (out / "frames").mkdir()
    (out / "frames" / "frames.json").write_text(json.dumps({
        "v": 1, "frames": 120, "expect": 120, "fps": 10, "total_sec": 12.0, "ext": "jpg",
        "scene_sig": "abcdef1234", "probe_plan": cr.probe_plan(E),
        "probe_cap": cr.probe_cap(E)}), encoding="utf-8")
    (out / "gate.json").write_text(json.dumps({
        "round": 2, "exit": "confirm",
        "events": [
            {"at": "2026-12-25 09:00:00", "ev": "patch", "shot": 2, "fields": ["items"]},
            {"at": "2026-12-25 09:05:00", "ev": "patch", "shot": 2, "fields": ["items"]},
            {"at": "2026-12-25 09:09:00", "ev": "render", "why": "hash", "start_frames": 60,
             "saved_pct": 50.0, "note": "前缀比过 4 个点",
             "checked": [{"idx": 30, "grad": 6.1, "ok": True},
                         {"idx": 60, "grad": 0.2, "ok": None}],
             "unclear": [{"idx": 60, "grad": 0.2, "why": "结构度低于 0.8，同色区域太多，指纹不可信"}],
             "checked_count": 4, "unclear_count": 1},
        ]}, ensure_ascii=False), encoding="utf-8")

    body, card = codev_md.build(out)
    ok("有「判不了」这一节", "## 判不了" in body)
    ok("判不了那节列出帧号", "第 60 帧" in body)
    ok("判不了那节写了结构度", "0.2" in body)
    ok("判不了那节写了要人眼复核", "人眼" in body, body[-500:])
    ok("卡片带上判不了个数", any("判不了 1 个" in c for c in card), card)
    ok("卡片仍是 3–5 行", 3 <= len(card) <= 5, card)

with tempfile.TemporaryDirectory(prefix="p104_md_n_") as td:
    out = Path(td)
    (out / "edit.json").write_text(json.dumps(E, ensure_ascii=False), encoding="utf-8")
    (out / "frames").mkdir()
    (out / "frames" / "frames.json").write_text(json.dumps({
        "v": 1, "frames": 120, "expect": 120, "fps": 10, "total_sec": 12.0, "ext": "jpg",
        "probe_plan": cr.probe_plan(E)}), encoding="utf-8")
    (out / "gate.json").write_text(json.dumps({
        "round": 1, "exit": "confirm",
        "events": [{"at": "2026-12-25 09:00:00", "ev": "render", "why": "full",
                    "start_frames": 0, "saved_pct": 0.0, "note": "整段"}]},
        ensure_ascii=False), encoding="utf-8")
    body2, card2 = codev_md.build(out)
    ok("没有判不了也照样有这一节", "## 判不了" in body2)
    ok("没有判不了就直说", "没有判不了" in body2, body2[-400:])
    ok("没判不了时卡片不挂这一句", not any("判不了" in c for c in card2), card2)

# ── 3. CODEV.md：每镜改过几次 ──────────────────────────────────────
print("\n── 3. 每镜改过几次 ──")
ok("时间线有「改表」这一列", "| 抽点 | 改表 |" in body)
ok("改过的镜写次数", "| 2 次" in body or "2 次 |" in body, body[:1200])
ok("每镜那节写改表次数", "- 改表：2 次" in body, "")
ok("每镜那节写最近一次时间", "12-25 09:05" in body, "")
ok("没改过的镜也写", "- 改表：没改过" in body, "")
eq("改表次数按镜统计（不是总数）", codev_md._patch_stats(
    [{"ev": "patch", "shot": 2}, {"ev": "patch", "shot": 2},
     {"ev": "patch", "shot": 1}])[0].get(2), 2)
eq("没有 patch 事件时返回空", codev_md._patch_stats([])[0], {})

# 跨轮：历史账（gate.prev*.json）里的改动也要算进去，否则重开门一次就把"改过几次"清零
with tempfile.TemporaryDirectory(prefix="p104_prev_") as td:
    out = Path(td)
    (out / "gate.json").write_text(json.dumps({"events": [
        {"at": "2026-12-25 11:00:00", "ev": "patch", "shot": 3}]}), encoding="utf-8")
    (out / "gate.prev1.json").write_text(json.dumps({"events": [
        {"at": "2026-12-25 10:00:00", "ev": "patch", "shot": 3},
        {"at": "2026-12-25 10:20:00", "ev": "patch", "shot": 3},
        {"at": "2026-12-25 10:30:00", "ev": "patch", "shot": 1}]}), encoding="utf-8")
    evs = codev_md._gate_events(out)
    eq("合并后事件按时间升序", [e.get("at") for e in evs],
       ["2026-12-25 10:00:00", "2026-12-25 10:20:00",
        "2026-12-25 10:30:00", "2026-12-25 11:00:00"])
    pn2, pl2 = codev_md._patch_stats(evs)
    eq("跨轮后第 3 镜改过 3 次", pn2.get(3), 3)
    eq("最近一次取全局最大时间", pl2.get(3), "2026-12-25 11:00:00")

# ── 4. 概览里的抽点上限 ────────────────────────────────────────────
print("── 4. 概览里写清抽点上限 ──")
ok("概览有「抽点上限」一行", "| 抽点上限 |" in body)
ok("上限行写了上限与实际", "上限 40" in body and "实际" in body, "")

# ── 5. 帧账与接口把上限端出来 ──────────────────────────────────────
print("── 5. 帧账与接口 ──")
ok("frames.json 落 probe_cap", '"probe_cap": probe_cap(edit)' in CRS.replace("'", '"'))
ok(
    "probe_cap 带 over / floor 两个键",
    "over" in CRS.split("def probe_cap")[-1][:800] and "floor" in CRS.split("def probe_cap")[-1][:800],
    "")
ok("配置里注册了 codev_probe_max", "codev_probe_max" in SVS)
ok("数值范围夹在 8–400", re.search(r'"codev_probe_max"\s*:\s*\(\s*8', SVS) is not None, "")
ok("C4 把配置传给抽点", "set_probe_max" in CVS)
ok("payload 有 probe_cap", '"probe_cap"' in HL)

# ── 6. 索引与页面同源 ─────────────────────────────────────────────
print("── 6. 索引与页面同源 ──")
# 卡片行与 md 里「## 卡片」下的 - 行必须一一对应
_sec = body.split("## 卡片")[1].split("## 概览")[0]
_md_lines = [ln[2:].strip() for ln in _sec.splitlines() if ln.startswith("- ")]
eq("md 卡片区行数 = 返回的 card 行数", len(_md_lines), len(card))
ok("md 卡片区与返回 card 逐行同文", _md_lines == card, (_md_lines, card))
ok("后端用 codev_md.build 重算卡片（不自己拼）",
   re.search(r"_body,\s*_card\s*=\s*_cmd\.build\(", HL) is not None, "")
ok("重算结果覆盖落盘卡片", re.search(r"_md_card\s*=\s*_card", HL) is not None, "")
eq("页面只有一个卡片拼装点", JS.count("const mdCard = "), 1)
ok("页面渲染卡片走 esc", re.search(r"mdCard\.map\([^)]*esc\(", JS) is not None, "")
ok("索引里没有任何盘符路径",
   not any(x in body for x in ("E:\\", "C:\\", "Users", "AppData")), "")

# ── 7. 前端：轴块与帧链降级 ────────────────────────────────────────
print("── 7. 前端轴块与帧链降级 ──")
ok("有轴块", "axisBlock" in JS)
ok("轴块插在门块之后", JS.index("${gateBlock}") < JS.index("${axisBlock}"), "")
ok("轴上只画比过的点", "pChecked.filter" in JS)
ok("轴点带 tooltip", 'data-frame-dot="1"' in JS and "title=" in JS)
ok("轴块写了按帧数分镜", "按帧数分镜" in JS)
ok("帧链接带 data-frame 标记", 'data-frame="1"' in JS)
ok("有探活函数", "probeFrameAlive" in JS)
ok("探活用 GET 带 Range（本服务不支持 HEAD，会返 501）",
   ("Range: 'bytes=0-0'" in JS) or ('Range: "bytes=0-0"' in JS))
ok("探活认 206", "status === 206" in JS)
ok("探活失败把链接换成纯文本", "a.replaceWith(tip)" in JS)
ok("探活失败改掉表头那句「可点开看」", "帧（图打不开）" in JS)
ok("探活失败插一句说明", "帧目录可能已被清理或移走" in JS)
ok("探活失败也标轴点", 'i[data-frame-dot="1"]' in JS)
ok("渲染完就探一次", "probeFrameAlive(frBase, frExt" in JS)
ok("抽点计划摘要写上限", "pCap.max" in JS and "上限" in JS)

print("\nP104 单测：%d 通过 / %d 失败" % (OK[0], OK[1]))
sys.exit(1 if OK[1] else 0)
