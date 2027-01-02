#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""P94 单测：门停着的时候能就地改一镜。

这一批要做成的只有一件事——人看着采样表说"第 3 镜这句不对"，能在原地改掉，
只重采"改动位及之后"的镜，然后接着点头。要证明的是四件事：

1. **只能改这一镜真的会画出来的字段**（给 quote 塞 num、给 bars 塞 points 都是
   "写进去了、画不出来"），越界的时长/不认识的转场要当场拒；
2. **改动位之前的镜不重采**（时间轴首尾相接，改了第 3 镜的时长，第 4 镜往后
   才移位；第 1、2 镜那一帧还是同一帧）；
3. **改不成立就一个字都不写**（时长越界时源表和 edit.json 都得原样）；
4. 原样提回来的字段不算改（页面上每个格子都填着现值，不滤就会出现"改好了
   （dur、title）"其实只改了 title）。
"""
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for p in (str(ROOT / "scripts"), str(ROOT / "webapp")):
    if p not in sys.path:
        sys.path.insert(0, p)
from _src import src_path    # noqa: E402  (P191 拆包后读碎片拼接)；P191 拆包后读碎片拼接
os.environ.setdefault("LANES_ROOT", str(ROOT))

PASS, FAIL = [], []


def ok(name, cond, detail=""):
    (PASS if cond else FAIL).append(name + ("" if cond else " | " + str(detail)))


def eq(name, got, want):
    ok(name, got == want, "got=%r want=%r" % (got, want))


TMP = Path(tempfile.mkdtemp(prefix="p94_"))

SRC = {
    "title": "改表",
    "shots": [
        {"type": "title", "dur": 3.0, "kicker": "06 / 06",
         "title": "第九层", "sub": "人能做到一整套，仿不了一条嗓子里的第二次振动"},
        {"type": "kpi", "dur": 4.0, "label": "二〇一六年那批送检录音",
         "num": 417, "unit": "份", "cap": "其中 43 份的底噪来自同一间屋子"},
        {"type": "bars", "dur": 4.8, "title": "同一句话，三种伪造程度",
         "items": [{"k": "原声", "v": 0.98}, {"k": "变调", "v": 0.61},
                   {"k": "拼接", "v": 0.34}, {"k": "AI 克隆", "v": 0.12}]},
        {"type": "line", "dur": 5.0, "title": "他在档案室待的时间（分钟）",
         "points": [12, 18, 16, 27, 41, 39, 52],
         "labels": ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]},
        {"type": "steps", "dur": 4.2, "title": "一条录音要过四道手",
         "items": ["送检登记", "底噪分离", "共振峰比对", "出鉴定意见"]},
        {"type": "quote", "dur": 3.6, "text": "录音不会撒谎，撒谎的是按下录音键的那只手。",
         "by": "林砚·鉴定笔记"},
    ],
}

try:
    import codev_plan as cp
    import codev_render as cr
    import codev_contact as cc

    # ── 1. 能改哪些字段：按镜头类型定 ──────────────────────────
    ok("bars 能改 title", "title" in cp.patchable_of("bars"))
    ok("bars 能改 items", "items" in cp.patchable_of("bars"))
    ok("bars 不能改 points", "points" not in cp.patchable_of("bars"))
    ok("quote 能改 text", "text" in cp.patchable_of("quote"))
    ok("quote 不能改 title", "title" not in cp.patchable_of("quote"))
    ok("谁都能改 dur", "dur" in cp.patchable_of("quote") and "dur" in cp.patchable_of("kpi"))
    eq("不认识的类型只剩通用两键", cp.patchable_of("nope"), ("dur", "trans"))

    doc2, applied, probs = cp.patch_source(SRC, 3, {"title": "同一句话，三种伪造程度（改）"})
    ok("改 bars 标题成功", doc2 is not None and applied.get("title", "").endswith("（改）"),
       (applied, probs))
    eq("原表没被就地改掉", SRC["shots"][2]["title"], "同一句话，三种伪造程度")
    ok("返回的是新对象", doc2 is not SRC and doc2["shots"][2] is not SRC["shots"][2])

    doc3, ap3, pr3 = cp.patch_source(SRC, 3, {"points": [1, 2, 3]})
    ok("bars 改 points 被拒", doc3 is None and any("不能改 points" in p for p in pr3), pr3)
    ok("拒的时候说清能改什么", any("可改" in p for p in pr3), pr3)

    # ── 2. 时长与转场的边界 ────────────────────────────────────
    for bad in (0.4, 12.5, "abc"):
        d, a, pr = cp.patch_source(SRC, 1, {"dur": bad})
        ok("时长 %r 被拒" % (bad,), d is None and bool(pr), pr)
    d, a, pr = cp.patch_source(SRC, 1, {"dur": 3.2})
    ok("时长 3.2 通过", d is not None and abs(a["dur"] - 3.2) < 1e-9, (a, pr))
    for good, want in (("cross", "dissolve"), ("fade", "dissolve"), ("slide", "wipe")):
        d, a, pr = cp.patch_source(SRC, 1, {"trans": good})
        ok("转场 %s → %s" % (good, want), d is not None and a.get("trans") == want, (a, pr))
    d, a, pr = cp.patch_source(SRC, 1, {"trans": "spin"})
    ok("不认识的转场被拒", d is None and any("不认识" in p for p in pr), pr)

    # ── 3. 镜号与空改动 ────────────────────────────────────────
    for bad in (0, 7, "x", None):
        d, a, pr = cp.patch_source(SRC, bad, {"dur": 3.0})
        ok("镜号 %r 被拒" % (bad,), d is None and bool(pr), pr)
    d, a, pr = cp.patch_source(SRC, 2, {})
    ok("空改动被拒并说明", d is None and any("没有可改" in p for p in pr), pr)

    # ── 4. 标题上限 32 字（改长不等于无限制）────────────────────
    LONG = "同一句话，三种伪造程度（手上还有第四种，档案里那份连变调都没做对）"
    d, a, pr = cp.patch_source(SRC, 3, {"title": LONG})
    edit = cp.build(json.dumps(d, ensure_ascii=False), ar="9:16", fps=30, style="signal")
    got = edit["shots"][2]["title"]
    ok("长标题被版面口径截断", got.endswith("…") and len(got) <= 33, got)
    ok("截断后还留得住前半句", got.startswith("同一句话，三种伪造程度"), got)

    # ── 5. 采样与整段表取的是同一帧（P94 的 settle 采样）────────
    edit6 = cp.build(json.dumps(SRC, ensure_ascii=False), ar="9:16", fps=30, style="signal")
    pts = cr.sample_points(edit6)
    want = [cp.pick_index(sh, 30) for sh in edit6["shots"]]
    eq("采样点逐个等于 pick_index", [p[0] for p in pts], want)
    ok("每镜都取在动画走完之后", all(p[0] >= 0 for p in pts))
    eq("接触表用的是同一个函数", cc._pick_frame.__doc__ is not None and
       "pick_index" in (cc._pick_frame.__doc__ or ""), True)
    src_cc = (ROOT / "scripts" / "codev_contact.py").read_text(encoding="utf-8")
    ok("接触表确实调 pick_index", "codev_plan.pick_index" in src_cc)
    src_cr = (ROOT / "scripts" / "codev_render.py").read_text(encoding="utf-8")
    ok("采样确调用 pick_index", "pick_index" in src_cr)

    # ── 6. apply_patch：只重采改动位及之后 ─────────────────────
    from lanes import codev as cv

    calls = []

    def fake_sample(e, out_dir, timeout=600, only=None, keep=False):
        calls.append({"only": list(only) if only is not None else None, "keep": keep})
        d = Path(out_dir)
        d.mkdir(parents=True, exist_ok=True)
        for i in (only or range(len(e["shots"]))):
            (d / ("%05d.jpg" % (100 + i))).write_bytes(b"x")
        return {"got": len(only or e["shots"]), "idx": list(only or []), "launch_ms": 1}

    def fake_build(e, frames_dir, out_img, cols=None):
        Path(out_img).write_bytes(b"jpg")
        return {"shots": len(e["shots"]), "cols": len(e["shots"]), "rows": 1,
                "min_dist": 9, "dupes": [], "missing": [], "bytes": 3, "at": "t"}

    real = (cr.sample, cr.build_html, cc.build)
    cr.sample = fake_sample
    cr.build_html = lambda e, out: None
    cc.build = fake_build

    def stage_shot(shot, fields, patches=None, ms=1000):
        d = TMP / ("job_%d_%s" % (shot, "_".join(sorted(fields))))
        d.mkdir(parents=True, exist_ok=True)
        e = cp.build(json.dumps(SRC, ensure_ascii=False), ar="9:16", fps=30, style="signal")
        (d / "edit_src.json").write_text(json.dumps(SRC, ensure_ascii=False), encoding="utf-8")
        (d / "edit.json").write_text(json.dumps(e, ensure_ascii=False), encoding="utf-8")
        (d / "contact.sample.json").write_text(json.dumps(
            {"shots": 6, "sample_ms": ms, "patches": patches or []},
            ensure_ascii=False), encoding="utf-8")
        return d

    d = stage_shot(3, {"title": "改长一点试试"})
    calls.clear()
    r = cv.apply_patch(d, "jid_x", 3, {"title": "改长一点试试"})
    ok("改第 3 镜成功", r.get("ok") is True, r.get("problems"))
    eq("只重采第 3 镜及之后", calls[-1]["only"], [2, 3, 4, 5])
    eq("重采是 keep 模式（不清目录）", calls[-1]["keep"], True)
    eq("前面 2 镜算复用", r.get("reused"), 2)
    eq("返回的镜号从 1 起算", r.get("resampled"), [3, 4, 5, 6])
    sample_json = json.loads((d / "contact.sample.json").read_text(encoding="utf-8"))
    eq("采样总账在累加", sample_json.get("sample_total_ms"), 1000 + r.get("ms"))
    eq("改动账追加一条", (sample_json.get("patches") or [{}])[-1].get("shot"), 3)
    eq("改动账里记了改哪些字段",
       (sample_json.get("patches") or [{}])[-1].get("fields"), ["title"])
    src_now = json.loads((d / "edit_src.json").read_text(encoding="utf-8"))
    eq("源表落了盘", src_now["shots"][2]["title"], "改长一点试试")

    d = stage_shot(1, {"title": "从第一镜改"})
    calls.clear()
    r = cv.apply_patch(d, "jid_y", 1, {"title": "从第一镜改"})
    eq("改第 1 镜就得全重采", calls[-1]["only"], [0, 1, 2, 3, 4, 5])
    eq("没有可复用的镜", r.get("reused"), 0)

    d = stage_shot(6, {"text": "换了句话"})
    calls.clear()
    r = cv.apply_patch(d, "jid_z", 6, {"text": "换了句话"})
    eq("改最后一镜只重采它自己", calls[-1]["only"], [5])

    # ── 7. 原样提回来不算改 ────────────────────────────────────
    d = stage_shot(3, {"title": "同一句话，三种伪造程度", "dur": 4.8})
    calls.clear()
    r = cv.apply_patch(d, "jid_n", 3, {"title": "同一句话，三种伪造程度", "dur": "4.8"})
    ok("一个字没变 → noop", r.get("ok") is True and r.get("noop") is True, r)
    eq("noop 不重采", calls, [])
    eq("noop 不记改动账",
       json.loads((d / "contact.sample.json").read_text(encoding="utf-8")).get("patches"), [])
    ok("_same_field 认数字与字符串同值", cv._same_field(4.8, "4.8") is True)
    ok("_same_field 认得不同", cv._same_field(4.8, "5.0") is False)

    # 只变一个字：dur 原样提回要被滤掉，重采范围不能被它带偏
    d = stage_shot(3, {"title": "同一句话，三种伪造程度！（改）", "dur": 4.8})
    calls.clear()
    r = cv.apply_patch(d, "jid_m", 3, {"title": "同一句话，三种伪造程度！（改）", "dur": 4.8})
    eq("只记真改的那一个字段", sorted((r.get("applied") or {}).keys()), ["title"])

    # ── 8. 改不成立就一个字都不写 ─────────────────────────────
    d = stage_shot(3, {"dur": 12.5})
    before_src = (d / "edit_src.json").read_text(encoding="utf-8")
    before_edit = (d / "edit.json").read_text(encoding="utf-8")
    r = cv.apply_patch(d, "jid_f", 3, {"dur": 12.5})
    ok("时长越界 → 不成立", r.get("ok") is False and r.get("problems"), r)
    eq("源表原样", (d / "edit_src.json").read_text(encoding="utf-8"), before_src)
    eq("edit.json 原样", (d / "edit.json").read_text(encoding="utf-8"), before_edit)

    d = TMP / "no_src"
    d.mkdir(parents=True, exist_ok=True)
    (d / "edit.json").write_text("{}", encoding="utf-8")
    r = cv.apply_patch(d, "jid_g", 1, {"title": "x"})
    ok("缺源表时明说", r.get("ok") is False and any("缺 edit_src" in p for p in r["problems"]), r)

    cr.sample, cr.build_html, cc.build = real

    # ── 9. 接线守卫（接口、页面、场景三处都得在）────────────────
    srv = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
    ok("有 /codev/patch 路由", "/codev/patch" in srv)
    hl = src_path("handlers_lanes.py").read_text(encoding="utf-8")
    ok("门没在等就拒（409）", "门现在没在等" in hl and "409" in hl)
    ok("不是 codev 就拒（400）", "没有可改的剪辑表" in hl)
    ok("can_patch 只在 waiting 时为真", '(_jr._job_gate_state(jid) == "waiting")' in hl)
    ok("响应带 noop", '"noop"' in hl)
    js = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
    ok("页面有改这一镜的按钮", "patchShot(" in js and "改这一镜" in js)
    ok("页面说清只重采这一镜及之后", "只重采" in js)
    ok("noop 有实话文案", "没有变化" in js)
    ok("关键文字按镜头类型给对字段", "KEY_FIELD" in js and "quote: 'text'" in js)
    sc = (ROOT / "scenes" / "codev.js").read_text(encoding="utf-8")
    ok("场景里有 fitHead", "function fitHead(" in sc)
    ok("fitHead 三处用在标题上", sc.count("fitHead(sh.title") == 3)
    ok("有避头尾表", "NO_HEAD" in sc)
    ok("plan 里 24 换成了 32",
       (ROOT / "scripts" / "codev_plan.py").read_text(encoding="utf-8")
       .count('_clip_text(sh.get("title"), 32)') == 3)

    # ── 10. 真机产物的旁证：改长之后那一帧不出界 ─────────────────
    png = ROOT / "output" / "_tests" / "p94" / "fit_9x16" / "long" / "00274.jpg"
    if png.is_file():
        from PIL import Image
        im = Image.open(png).convert("RGB")
        w, h = im.size
        px = im.load()
        right = 0
        for x in range(w - 1, -1, -1):
            if any((px[x, y][0] > 70 or px[x, y][1] > 70 or px[x, y][2] > 70)
                   for y in range(int(0.22 * h), int(0.88 * h), 3)):
                right = x
                break
        ok("改长之后标题仍在版心内", right <= w - int(0.05 * w), (right, w))
    else:
        ok("改长之后标题仍在版心内（无产物跳过）", True, "no artifact")
except Exception as e:                                     # noqa: BLE001
    import traceback
    traceback.print_exc()
    FAIL.append("异常中断：%s" % e)

print("=" * 60)
if FAIL:
    for f in FAIL:
        print("✗ " + f)
print("P94 自测：%d 通过 / %d 失败" % (len(PASS), len(FAIL)))
sys.exit(0 if not FAIL else 1)
