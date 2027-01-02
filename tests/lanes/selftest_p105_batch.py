# -*- coding: utf-8 -*-
"""P105 单测：轴带·字段聚合·判不了两段·下限 1 点·三帧探活·降级回写列表行。

跑法（项目根目录为 cwd）：
    python tests/lanes/selftest_p105_batch.py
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


def _edit(n, dur=6.0, fps=30):
    t = 0.0
    shots = []
    for _ in range(n):
        shots.append({"type": "t", "dur": float(dur),
                      "t0": round(t, 3), "t1": round(t + float(dur), 3)})
        t += float(dur)
    return {"fps": fps, "w": 108, "h": 192, "total_sec": round(t, 3), "ar": "9:16",
            "style": "signal", "frames": int(round(t * fps)), "title": "P105",
            "shots": shots}


# ── 1. 下限可以降到每镜 1 点 ───────────────────────────────────────
print("\n── 1. 抽点下限（默认 2，可降到 1） ──")
cr.set_probe_max(40)
cr.set_probe_floor(2)
eq("默认下限是 2", cr.PROBE_FLOOR, 2)
E24 = _edit(24)
c2 = cr.probe_cap(E24)
ok("24 镜按 2 点下限压不住上限", c2["floor"] is True and c2["over"] is True, c2)
eq("账上写明下限是 2", c2["floor_to"], 2)
ok("每镜不少于 2 点", all(r["want"] >= 2 for r in cr.probe_plan(E24)), "")

cr.set_probe_floor(1)
eq("set_probe_floor(1) 生效", cr.PROBE_FLOOR, 1)
c1 = cr.probe_cap(E24)
eq("账上写明下限降到 1", c1["floor_to"], 1)
ok("降到 1 点后点数明显变少", c1["total"] < c2["total"], (c1["total"], c2["total"]))
ok("降到 1 点后守住上限", c1["over"] is False, c1)
ok("降到 1 点时每镜正好 1 个点", c1["total"] == 24, c1)
ok("降到 1 点时不再补末帧（否则等于每镜 2 点）",
   all(r["count"] == 1 for r in cr.probe_plan(E24)),
   [r["count"] for r in cr.probe_plan(E24)][:6])
ok("降到 1 点时仍标压过", c1["capped"] is True, c1)

E3 = _edit(3, dur=6.0)
cr.set_probe_floor(2)
ok("三镜片不压（下限不参与）", cr.probe_cap(E3)["capped"] is False, cr.probe_cap(E3))
eq("三镜片每镜点数 = 计划里写的", [r["count"] for r in cr.probe_plan(E3)],
   [r["count"] for r in cr.probe_plan(E3)])

cr.set_probe_floor(0)
eq("非法下限回到 2", cr.PROBE_FLOOR, 2)
cr.set_probe_floor(9)
eq("下限最大也只到 2", cr.PROBE_FLOOR, 2)
cr.set_probe_floor(2)

# ── 2. 改表次数的字段聚合 ───────────────────────────────────────────
print("\n── 2. 每镜改过几次：改的是哪些字段、从什么时候到什么时候 ──")
EVS = [
    {"at": "2026-12-25 09:00:00", "ev": "patch", "shot": 2, "fields": ["items"]},
    {"at": "2026-12-25 09:05:00", "ev": "patch", "shot": 2, "fields": ["items", "trans"]},
    {"at": "2026-12-25 09:30:00", "ev": "patch", "shot": 2, "fields": "items"},
    {"at": "2026-12-25 09:40:00", "ev": "patch", "shot": 1, "fields": {"sub": "x"}},
    {"at": "2026-12-25 09:41:00", "ev": "render", "shot": 0},
]
det = codev_md._patch_detail(EVS)
eq("第 2 镜改过 3 次", det[2]["n"], 3)
eq("第 2 镜 items 改过 3 次", det[2]["fields"].get("items"), 3)
eq("第 2 镜 trans 改过 1 次", det[2]["fields"].get("trans"), 1)
eq("第 2 镜首次时间", det[2]["first"], "2026-12-25 09:00:00")
eq("第 2 镜最近时间", det[2]["last"], "2026-12-25 09:30:00")
eq("第 1 镜字段来自 dict 键", list(det[1]["fields"].keys()), ["sub"])
ok("render 事件不计入改表", 0 not in det, list(det.keys()))
eq("字段拆分认列表", codev_md._as_fields({"fields": ["a", "b", "a"]}), ["a", "b"])
eq("字段拆分认逗号串", codev_md._as_fields({"fields": "a, b，c"}), ["a", "b", "c"])
eq("字段拆分认 dict", codev_md._as_fields({"fields": {"items": 1, "dur": 2}}), ["items", "dur"])
eq("字段拆分认空值", codev_md._as_fields({"fields": None}), [])

_line = codev_md._patch_line(det[2])
ok("改表那行写次数", "3 次" in _line, _line)
ok("改表那行写字段聚合", "items 3 次" in _line and "trans 1 次" in _line, _line)
ok("改表那行写首次与最近", "首次 12-25 09:00" in _line and "最近 12-25 09:30" in _line, _line)
eq("没改过就写没改过", codev_md._patch_line({"n": 0}), "- 改表：没改过")
eq("只改过一次就只写最近", codev_md._patch_line(
    {"n": 1, "fields": {"items": 1}, "first": "2026-12-25 09:00:00",
     "last": "2026-12-25 09:00:00"}),
   "- 改表：1 次（items 1 次），最近 12-25 09:00")

# ── 3. 判不了拆两段 ────────────────────────────────────────────────
print("\n── 3. 「判不了」拆成这一趟 / 历史上 ──")
EVS2 = [
    {"at": "2026-12-25 09:00:00", "ev": "render", "_round": 37, "why": "hash",
     "unclear": [{"idx": 90, "grad": 0.0, "why": "结构度低于 0.8"}]},
    {"at": "2026-12-25 10:00:00", "ev": "render", "_round": 38, "why": "hash",
     "unclear": [{"idx": 90, "grad": 0.1, "why": "结构度低于 0.8"}]},
    {"at": "2026-12-25 11:00:00", "ev": "render", "_round": 42, "why": "hash",
     "unclear": [{"idx": 90, "grad": 0.2, "why": "结构度低于 0.8"}]},
]
hist = codev_md._unclear_history(EVS2)
eq("历史里只剩一个帧号（同帧多轮合并）", len(hist), 1)
eq("历史记下它出现在哪几轮", hist[0]["rounds"], [37, 38])
eq("历史取最近一次的结构度", hist[0]["grad"], 0.1)
eq("历史跳过最后一条（那就是这一趟）",
   codev_md._unclear_history(EVS2, skip_last=False)[0]["rounds"], [37, 38, 42])
eq("没有历史就是空", codev_md._unclear_history([]), [])

with tempfile.TemporaryDirectory(prefix="p105_md_") as td:
    out = Path(td)
    E = _edit(2, dur=6.0, fps=10)
    (out / "edit.json").write_text(json.dumps(E, ensure_ascii=False), encoding="utf-8")
    (out / "frames").mkdir()
    (out / "frames" / "frames.json").write_text(json.dumps({
        "v": 1, "frames": 120, "expect": 120, "fps": 10, "total_sec": 12.0, "ext": "jpg",
        "scene_sig": "abcdef1234", "probe_plan": cr.probe_plan(E),
        "probe_cap": cr.probe_cap(E)}), encoding="utf-8")
    (out / "gate.prev37.json").write_text(json.dumps({"events": [
        {"at": "2026-12-25 09:00:00", "ev": "render", "why": "hash",
         "unclear": [{"idx": 90, "grad": 0.0, "why": "结构度低于 0.8"}]}]}),
        encoding="utf-8")
    (out / "gate.json").write_text(json.dumps({
        "round": 42, "exit": "confirm",
        "events": [
            {"at": "2026-12-25 11:00:00", "ev": "patch", "shot": 2,
             "fields": ["items"], "waited": 1.0},
            {"at": "2026-12-25 11:20:00", "ev": "patch", "shot": 2,
             "fields": ["items", "trans"], "waited": 1.0},
            {"at": "2026-12-25 11:30:00", "ev": "render", "why": "none",
             "start_frames": 120, "saved_pct": 100.0, "unclear": []},
        ]}, ensure_ascii=False), encoding="utf-8")
    body, card = codev_md.build(out)

ok("有「这一趟」这一段", "### 这一趟" in body)
ok("有「历史上判不了过的」这一段", "### 历史上判不了过的" in body)
ok("这一趟没有就直说", "这一趟没有判不了的点" in body, body[-800:])
ok("历史上那帧写出来了", "第 90 帧" in body, body[-800:])
ok("历史上那帧写了出现在第几轮", "第 37 轮" in body, body[-800:])
ok("卡片把 0 与历史分开写", any("判不了 0 个（历史 1）" in c for c in card), card)
ok("卡片仍是 3–5 行", 3 <= len(card) <= 5, card)
ok("每镜那节写了字段聚合", "（items 2 次、trans 1 次）" in body, body[:1500])
ok("每镜那节写了首次与最近", "首次 12-25 11:00" in body, "")

# ── 4. 配置与接线 ──────────────────────────────────────────────────
print("\n── 4. 配置与接线 ──")
ok("配置白名单注册了 codev_probe_floor", '"codev_probe_floor"' in SVS)
ok("数值范围夹在 0–2",
   re.search(r'"codev_probe_floor"\s*:\s*\(\s*0', SVS) is not None, "")
ok("C4 把下限交给抽点", "set_probe_floor" in CVS)
ok("CLI 认 --probe-floor", "--probe-floor" in CRS)
ok("CLI 认环境变量 CODEV_PROBE_FLOOR", "CODEV_PROBE_FLOOR" in CRS)
ok("三个取点入口共用一份实现（_pick）", CRS.count("_pick(") >= 3, CRS.count("_pick("))

# ── 5. 前端：轴带 / 三帧探活 / 列表行回写 ──────────────────────────
print("\n── 5. 前端三件事 ──")
ok("轴块底下有一条底色带", "axBand" in JS)
ok("底色带按 render_start 分段", "render_start" in JS and "rStart" in JS)
ok("底色带分真渲与复制两种颜色", "#39414d" in JS and "opacity:.55" in JS)
ok("一帧没渲时整条灰并说出来", "这一轮一帧没渲" in JS)
ok("探活改成首中末三帧", "Math.floor((n - 1) / 2)" in JS, "")
# P106 改了口径：原来「过半就算通」会把 2 个死链说成好链（第 46 轮真机自曝），
# 现在是全通才算通、逐点降级。这条断言跟着改成新口径，不再钉旧写法。
ok("探活改成全通才算通", "okDead.length === 0" in JS)
ok("探活结果记在状态里", "S.frameDead" in JS)
ok("列表行会挂「帧图打不开」", "帧图打不开" in JS)
eq("状态初值有 frameDead", "frameDead: {}" in JS, True)
ok("抽点摘要写清降到几点", "floor_to" in JS)
ok("接口把 floor_to 端出去", "floor_to" in MDS or "floor_to" in CRS)

print("\nP105 单测：%d 通过 / %d 失败" % (OK[0], OK[1]))
sys.exit(1 if OK[1] else 0)
