# -*- coding: utf-8 -*-
"""P99 单测：前缀点数 · 跨轮累计等待 · 留档上限 · 帧数并排 · 跨轮续渲 · 改动摘要。

跑法（与其它批次一致）：
  set PYTHONNOUSERSITE=1 & set PYTHONPATH=<root>\\scripts;<root>\\webapp
  set LANES_ROOT=<root> & python tests\\lanes\\selftest_p99_batch.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of, src_path    # noqa: E402  P184：codev.py 已拆成 7 个模块；P191 拆包后读碎片拼接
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
from lanes import codev as cv  # noqa: E402

HL = src_path("handlers_lanes.py").read_text(encoding="utf-8")
JS = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
SC = (ROOT / "scripts" / "scene_render_pw.js").read_text(encoding="utf-8")
CVS = src_of("lanes/codev.py")


def _edit(fps=1, shots=None, frames=None):
    sh = shots or [
        {"i": 1, "type": "title", "t0": 0.0, "t1": 1.0, "dur": 1.0, "text": "一"},
        {"i": 2, "type": "bars", "t0": 1.0, "t1": 2.0, "dur": 1.0,
         "title": "采样", "items": [{"label": "采样", "value": "42"}]},
        {"i": 3, "type": "quote", "t0": 2.0, "t1": 3.0, "dur": 1.0, "text": "三"},
    ]
    n = frames if frames is not None else int(round(sh[-1]["t1"] * fps))
    return {"fps": fps, "total_sec": float(sh[-1]["t1"]), "w": 1080, "h": 1920,
            "ar": "9:16", "style": "signal", "frames": n, "title": "P99", "shots": sh}


# ── 1. 逐镜指纹 ─────────────────────────────────────────────────────
print("── 1. 逐镜指纹 ──")
E = _edit()
s1 = cp.shot_sig(E["shots"][1])
eq("同内容同指纹", s1, cp.shot_sig(dict(E["shots"][1])))
eq("指纹 10 位十六进制", len(s1), 10)
ok("指纹是纯十六进制", all(c in "0123456789abcdef" for c in s1), s1)
eq("只改 i 不改指纹", s1, cp.shot_sig(dict(E["shots"][1], i=9)))
eq("改 idx 不改指纹", s1, cp.shot_sig(dict(E["shots"][1], idx=9)))
ok("改 items 里的值就换指纹",
   s1 != cp.shot_sig(dict(E["shots"][1],
                          items=[{"label": "采样", "value": "43"}])))
ok("改 title 就换指纹", s1 != cp.shot_sig(dict(E["shots"][1], title="采样2")))
eq("三镜三个指纹", len(cp.shot_sigs(E)), 3)
eq("没 shots 时是空表", cp.shot_sigs({}), [])
eq("指纹表稳定（跑两次一样）", cp.shot_sigs(E), cp.shot_sigs(E))

# ── 2. 第一处变的是哪一镜 ────────────────────────────────────────────
print("── 2. 第一处变了哪一镜 ──")
SIGS = cp.shot_sigs(E)
eq("全一样 → 0", cp.first_changed_shot(E, SIGS), 0)
E2 = _edit()
E2["shots"][2] = dict(E2["shots"][2], text="三三")
eq("改第 3 镜 → 3", cp.first_changed_shot(E2, SIGS), 3)
E3 = _edit()
E3["shots"][0] = dict(E3["shots"][0], text="一一")
eq("改第 1 镜 → 1", cp.first_changed_shot(E3, SIGS), 1)
eq("上一份指纹是 None → 0（没得比）", cp.first_changed_shot(E, None), 0)
eq("上一份指纹长度不同 → 0（换过表，不能信）",
   cp.first_changed_shot(E, SIGS[:2]), 0)
eq("没有 shots → 0", cp.first_changed_shot({}, []), 0)

# ── 3. 一镜从第几帧起 ───────────────────────────────────────────────
print("── 3. 镜 → 帧 ──")
eq("第 1 镜从 0 帧起", cp.frame_of_shot(E, 1), 0)
eq("第 2 镜从 1 帧起（fps=1）", cp.frame_of_shot(E, 2), 1)
eq("第 3 镜从 2 帧起", cp.frame_of_shot(E, 3), 2)
E30 = _edit(fps=30)
eq("fps=30 时第 3 镜从第 60 帧起（t0=2.0s）", cp.frame_of_shot(E30, 3), 60)
eq("镜号超范围 → 0", cp.frame_of_shot(E, 9), 0)
eq("镜号 0 → 0", cp.frame_of_shot(E, 0), 0)

# ── 4. 改动摘要（40 字） ────────────────────────────────────────────
print("── 4. 改动摘要 ──")
d1 = cp.patch_digest(["items"], E["shots"][1], 2)
ok("摘要以「第2镜」开头", d1.startswith("第2镜"), d1)
ok("摘要带柱的名字和值（label=value）", "采样" in d1 and "42" in d1, d1)
ok("摘要不超 40 字", len(d1) <= 40, "%d 字：%s" % (len(d1), d1))
d2 = cp.patch_digest(["text"], {"text": "很长的标题" * 20}, 3)
ok("长文本被截到 40 字", len(d2) <= 40, d2)
ok("截断后仍带镜号", d2.startswith("第3镜"), d2)
d3 = cp.patch_digest(["text"], {"text": ""}, 2)
eq("字段是空串就不写进摘要", d3, "第2镜")
d4 = cp.patch_digest([], E["shots"][1], 1)
eq("没改字段时只有镜号", d4, "第1镜")
ok("摘要压掉换行", "\n" not in cp.patch_digest(["text"], {"text": "a\nb"}, 1))

# ── 5. 前缀点数 ─────────────────────────────────────────────────────
print("── 5. 前缀点数 ──")
with tempfile.TemporaryDirectory(prefix="p99_pre_") as td:
    fd = Path(td) / "frames"
    fd.mkdir()
    for i in range(0, 10):
        (fd / ("%05d.jpg" % i)).write_bytes(b"x")
    eq("10 帧齐 → 不缺", cv.prefix_missing(fd, 10), [])
    eq("只数 start 之前（start=0 一帧都不看）", cv.prefix_missing(fd, 0), [])
    (fd / "00004.jpg").unlink()
    eq("少第 4 帧 → [4]", cv.prefix_missing(fd, 10), [4])
    (fd / "00000.jpg").unlink()
    eq("少第 0、4 帧 → [0,4]", cv.prefix_missing(fd, 10), [0, 4])
    (fd / "00000.png").write_bytes(b"x")
    eq("有 png 顶上也算在（不误报）", cv.prefix_missing(fd, 10), [4])
    eq("start 超过盘上帧数也不抛（缺的都算）",
       cv.prefix_missing(fd, 12), [4, 10, 11])

# ── 6. 这一趟从哪渲：五种理由 ────────────────────────────────────────
print("── 6. render_plan 五种理由 ──")
with tempfile.TemporaryDirectory(prefix="p99_plan_") as td:
    out = Path(td)
    fd = out / "frames"
    # 6a 盘上没帧 → 整段
    fd.mkdir()
    st, fs, why, note = cv.render_plan(out, E, fd)
    eq("盘上没帧 → start 0", st, 0)
    eq("盘上没帧 → why=full", why, "full")
    ok("盘上没帧 → 有说明", bool(note), note)
    # 铺 3 帧 + 上一趟的指纹
    for i in range(0, 3):
        (fd / ("%05d.jpg" % i)).write_bytes(b"x")
    SIGS3 = cp.shot_sigs(E)
    (fd / "frames.json").write_text(json.dumps({"shot_sigs": SIGS3}), encoding="utf-8")
    # 6b 全一样、帧齐 → 一帧不渲
    st, fs, why, note = cv.render_plan(out, E, fd)
    eq("全一样且帧齐 → start None（一帧不渲）", st, None)
    eq("全一样 → why=none", why, "none")
    # 6c 全一样但帧不齐 → 整段
    (fd / "00002.jpg").unlink()
    st, fs, why, note = cv.render_plan(out, E, fd)
    eq("内容没变但帧不齐 → 整段", (st, why), (0, "full"))
    ok("帧不齐的说明里有帧数", "2/3" in note, note)
    (fd / "00002.jpg").write_bytes(b"x")
    # 6d 改第 3 镜 → 从第 2 帧续渲（fingerprint 路线）
    E3b = _edit()
    E3b["shots"][2] = dict(E3b["shots"][2], text="三三")
    st, fs, why, note = cv.render_plan(out, E3b, fd)
    eq("按指纹：改第 3 镜从第 2 帧起", (st, fs, why), (2, 3, "hash"))
    # 6e 老任务（frames.json 没指纹）→ 退回记账
    (fd / "frames.json").write_text(json.dumps({"frames": 3}), encoding="utf-8")
    (out / "gate.json").write_text(json.dumps({"events": [
        {"ev": "patch", "shot": 2, "fields": ["items"]}]}), encoding="utf-8")
    st, fs, why, note = cv.render_plan(out, E, fd)
    eq("没指纹 + 记了第 2 镜 → 从第 1 帧起", (st, fs, why), (1, 2, "patch"))
    # 6f 前缀缺帧 → 退回整段并说明
    (fd / "00000.jpg").unlink()
    st, fs, why, note = cv.render_plan(out, E, fd)
    eq("前缀缺帧 → 整段", (st, why), (0, "prefix"))
    ok("前缀缺帧的说明点名第几帧", "第 0 帧" in note, note)
    # 6g 没帧数（老表）→ 整段，不猜
    (fd / "00000.jpg").write_bytes(b"x")
    eq("edit 没有 frames → 整段", cv.render_plan(out, dict(E, frames=0), fd)[0], 0)

# ── 7. 续渲一次，frames.json 要记住指纹与理由 ────────────────────────
print("── 7. 续渲的账落盘 ──")
with tempfile.TemporaryDirectory(prefix="p99_led_") as td:
    fd = Path(td) / "frames"
    fd.mkdir()
    for i in range(0, 5):
        (fd / ("%05d.jpg" % i)).write_bytes(b"x")
    static = {"frames": 5, "rendered": 2, "copied": 0, "sec_forces": 0}
    doc = cr.write_ledgers(E, fd, static, "jpg", 1234, True, 6,
                           start=2, why="hash", sigs=cp.shot_sigs(E))
    eq("frames.json 里盘上真有 5 帧", doc.get("frames"), 5)
    eq("frames.json 里 expect 是表要的 3 帧", doc.get("expect"), 3)
    eq("落盘 shot_sigs 三串", doc.get("shot_sigs"), cp.shot_sigs(E))
    eq("落盘 render_start", (doc.get("codev") or {}).get("render_start"), 2)
    eq("落盘 render_why", (doc.get("codev") or {}).get("render_why"), "hash")
    on_disk = json.loads((fd / "frames.json").read_text(encoding="utf-8"))
    eq("盘上的 frames.json 也带 shot_sigs", on_disk.get("shot_sigs"), cp.shot_sigs(E))
    eq("盘上的 render_why 也在", (on_disk.get("codev") or {}).get("render_why"), "hash")
    doc2 = cr.write_ledgers(E, fd, static, "jpg", 10, True, 6)
    eq("不传 sigs 时 shot_sigs 为 None（不是空表）", doc2.get("shot_sigs"), None)
    eq("不传 start 默认 0", (doc2.get("codev") or {}).get("render_start"), 0)
    eq("不传 why 默认空串", (doc2.get("codev") or {}).get("render_why"), "")

# ── 8. 跨轮累计等待 ─────────────────────────────────────────────────
print("── 8. 跨轮累计等待 ──")
with tempfile.TemporaryDirectory(prefix="p99_wait_") as td:
    out = Path(td)
    cv._gate_log(out, "open")
    cv._gate_log(out, "patch", shot=2, fields=["items"])
    cv._gate_log(out, "confirm", waited=12.5, waited_total=12.5)
    g = json.loads((out / "gate.json").read_text(encoding="utf-8"))
    eq("第一轮：顶层 waited_total=12.5", g.get("waited_total"), 12.5)
    eq("第一轮：顶层 waited=12.5", g.get("waited"), 12.5)
    # 换账 → 累计带过去
    doc = cv.gate_rotate(out)
    eq("换账后 round=2", doc.get("round"), 2)
    eq("换账后 waited_before=12.5", doc.get("waited_before"), 12.5)
    eq("换账后事件清空", doc.get("events"), [])
    ok("旧账被改名留档（不是删）", any(out.glob("gate.prev*.json")),
       str(list(out.glob("gate.prev*.json"))))
    # 第二轮：再等 7.5 秒
    cv._gate_log(out, "open")
    cv._gate_log(out, "confirm", waited=7.5,
                 waited_total=round(float(doc.get("waited_before") or 0) + 7.5, 1))
    g2 = json.loads((out / "gate.json").read_text(encoding="utf-8"))
    eq("第二轮：顶层 waited_total=20.0（跨轮相加）", g2.get("waited_total"), 20.0)
    eq("第二轮：这一轮只有 7.5", g2.get("waited"), 7.5)
    eq("第二轮：waited_before 还在（12.5）", g2.get("waited_before"), 12.5)
    # 事件在 confirm 之后还有 render 时，顶层 waited_total 不能被"最后一条事件"挤掉
    cv._gate_log(out, "render", start_frames=150, total_frames=450, why="hash")
    g3 = json.loads((out / "gate.json").read_text(encoding="utf-8"))
    eq("追加 render 之后顶层 waited_total 仍读得到", g3.get("waited_total"), 20.0)
    eq("最后一条事件是 render", (g3.get("events") or [{}])[-1].get("ev"), "render")
    # 再换一轮：累加要接着滚（新一轮只带 in 的 waited_before，不含本轮 waited）
    doc3 = cv.gate_rotate(out)
    eq("第三轮 waited_before=20.0（12.5+7.5 滚过来，不重头也不算两遍）",
       doc3.get("waited_before"), 20.0)
    eq("换账后的新账没有 waited_total（这一轮还没结果）",
       doc3.get("waited_total"), None)
    cv._gate_log(out, "open")
    cv._gate_log(out, "confirm", waited=5.0,
                 waited_total=round(float(doc3.get("waited_before") or 0) + 5.0, 1))
    g4 = json.loads((out / "gate.json").read_text(encoding="utf-8"))
    eq("第三轮：三条片加起来 25.0 秒", g4.get("waited_total"), 25.0)

# ── 8b. 柱子越界必须当场拒（真机撞出来的"改了却没改"） ──────────────
print("── 8b. 柱子越界要拒 ──")
_DOC = {"shots": [{"type": "bars", "t0": 0.0, "t1": 5.0,
                   "items": [{"k": "采样", "v": 0.42}, {"k": "续期", "v": 0.61}]}]}
_ok_doc, _ok_app, _ok_pb = cp.patch_source(_DOC, 1, {"items": [{"k": "采样", "v": 0.9},
                                                             {"k": "续期", "v": 0.61}]})
ok("0–1 以内的值能改过", _ok_doc is not None and not _ok_pb, str(_ok_pb))
eq("改过的值原样进源表", _ok_app.get("items", [{}])[0].get("v"), 0.9)
_bad_doc, _bad_app, _bad_pb = cp.patch_source(_DOC, 1, {"items": [{"k": "采样", "v": 64}]})
eq("v=64 直接拒（返回 None）", _bad_doc, None)
ok("拒绝理由点名 0–1", any("0–1" in x for x in _bad_pb), str(_bad_pb))
_bad2, _, _bad2_pb = cp.patch_source(_DOC, 1, {"items": [{"k": "采样", "v": "abc"}]})
eq("v 不是数字也拒", _bad2, None)
ok("非数字的理由点名「不是数字」", any("不是数字" in x for x in _bad2_pb), str(_bad2_pb))
_bad3, _, _bad3_pb = cp.patch_source(_DOC, 1, {"items": [{"k": "采样", "v": -0.1}]})
eq("v=-0.1 也拒", _bad3, None)
ok("负值的理由也点名 0–1", any("0–1" in x for x in _bad3_pb), str(_bad3_pb))
ok("页面遇「改了却一帧没渲」有专门说法", "这一轮改完的内容和上一趟一模一样" in JS)

# ── 9. 采样表留档上限 ───────────────────────────────────────────────
print("── 9. 留档上限 ──")
print("── 9. 留档上限 ──")
eq("留档上限是 6", cv.CODEV_SAMPLE_KEEP, 6)
ok("修剪用 glob + 排序 + 切尾巴", 'contact.sample.r*.jpg' in CVS
   and "_old[:-_keep]" in CVS)
ok("运行期删文件走 runlock._safe_unlink（不裸删）",
   "from runlock import _safe_unlink" in CVS)
ok("修剪整段有 try（删不掉不该拦主链）",
   "                _rm(str(_p))" in CVS and "    except Exception:\n        pass" in CVS)

# ── 10. 逐帧器的续渲起点缺帧守卫 ─────────────────────────────────────
print("── 10. 逐帧器守卫 ──")
ok("起点大于 0 才检查（第一趟不该查）", "if (start > 0) {" in SC)
ok("缺帧报 RENDER_START_MISSING", "RENDER_START_MISSING" in SC)
ok("缺帧退出码是 2（与普通失败分开）", "process.exit(2)" in SC)
ok("检查的是 start-1 那一帧", "const prevIdx = start - 1" in SC)
ok("jpg/png 都认", '".png"' in SC and '".jpg"' in SC)
ok("先要求 --start 必须配 --keep 1", "--start 必须配 --keep 1" in SC)
ok("render() 把这句话翻成人话", "续渲起点缺帧" in
   (ROOT / "scripts" / "codev_render.py").read_text(encoding="utf-8"))

# ── 11. 接口与页面（白名单 / 帧数并排 / 三种续渲说法） ───────────────
print("── 11. 接口与页面 ──")
ok("门账事件白名单带 digest", '"digest", "why", "note"' in HL)
ok("门账带 waited_before", '"waited_before": doc.get("waited_before")' in HL)
ok("导出的账写「改成了」", '("digest", "改成了")' in HL)
ok("导出的账写「理由」", '("why", "理由")' in HL)
ok("理由码翻成人话（内容没变）", '"none": "内容没变"' in HL)
ok("人话一行里有「一帧没渲」", "一帧没渲（内容没变）" in HL)
ok("人话一行里有「续渲自第 N 帧」", "续渲自第 %s 帧" in HL)
ok("人话一行里有「前缀打回整段」", "续渲被前缀打回整段" in HL)
ok("累计等待写「含前几轮」", "（含前几轮 %.1fs）" in HL)
ok("ledger.json 的 render 带 why", '"why": e.get("why") or ""' in HL)
ok("ledger.json 单列 waited 三项", '"waited": {"this_round"' in HL)
ok("详情给 render_why", '"render_why": _render_why' in HL)
ok("详情给 render_note", '"render_note": _render_note' in HL)
ok("页面帧行并排两个数", "这一趟造 " in JS and "帧（续渲）" in JS)
ok("页面一帧没渲有专门说法", "g.render_why === 'none'" in JS)
ok("页面前缀缺帧有专门说法", "打回整段" in JS)

print("=" * 60)
print("P99 单测：%d 通过 / %d 失败" % (len(PASS), len(FAIL)))
if FAIL:
    print("失败项：" + "；".join(FAIL))
    sys.exit(1)
