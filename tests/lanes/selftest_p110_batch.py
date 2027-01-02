# -*- coding: utf-8 -*-
"""P110 单测：留档审计·最后真算时刻·探活耗时·推断对出口·覆盖可点·插画上限。

跑法（项目根目录为 cwd）：
    python tests/lanes/selftest_p110_batch.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "webapp"))
from _src import src_path  # noqa: E402  P191：读碎片拼接
os.environ.setdefault("LANES_ROOT", str(ROOT))

import codev_md  # noqa: E402

MDS = (ROOT / "scripts" / "codev_md.py").read_text(encoding="utf-8")
JS = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
HL = src_path("handlers_lanes.py").read_text(encoding="utf-8")
RT = (ROOT / "webapp" / "job_runtime.py").read_text(encoding="utf-8")
TVS = (ROOT / "scripts" / "talk_visual.py").read_text(encoding="utf-8")
TAS = (ROOT / "scripts" / "talk_art.py").read_text(encoding="utf-8")

OK = [0, 0]


def ok(name, cond, detail=""):
    if cond:
        OK[0] += 1
        print("  ok    %s" % name)
    else:
        OK[1] += 1
        print("  FAIL  %s  %s" % (name, detail))


def wj(p, obj):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    return p


def touch(p, data=b"x"):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


def ev(at, **kw):
    d = {"at": at}
    d.update(kw)
    return d


# ── 1. 缺账轮的形态：推断和对账共用一份判据 ────────────────────────────
print("\n── 1. 缺账轮先算形态，推断与对账都读它 ──")
ok("确认过没渲染 = confirm_no_render",
   codev_md._gap_kind({"confirm": 1, "render": 0}) == "confirm_no_render")
ok("改过没确认 = patch_no_confirm",
   codev_md._gap_kind({"patch": 2}) == "patch_no_confirm")
ok("只开过门 = open_only", codev_md._gap_kind({"open": 1}) == "open_only")
ok("一条事件都没有 = empty", codev_md._gap_kind({}) == "empty")
ok("有渲染账就不推 = render", codev_md._gap_kind({"render": 1}) == "render")
ok("推断文本仍按四态给", "确认了却没开始渲" in codev_md._gap_guess({"confirm": 1}))
ok("有渲染账时推断为空", codev_md._gap_guess({"render": 1}) == "")

# ── 2. 推断与门的出口对账 ─────────────────────────────────────────────
print("\n── 2. 推断和门怎么退的对一遍 ──")
r = codev_md._exit_check("confirm_no_render", "timeout")
ok("确认过却超时退 → 判为对不上", r["verdict"] == "odds", r)
ok("对不上那句话点出「超时不是确认」", "超时" in r["text"] and "确认" in r["text"])
r = codev_md._exit_check("confirm_no_render", "confirm")
ok("确认过且确认退 → 对得上", r["verdict"] == "ok", r)
r = codev_md._exit_check("patch_no_confirm", "timeout")
ok("改完没确认且超时退 → 对得上", r["verdict"] == "ok", r)
r = codev_md._exit_check("patch_no_confirm", "confirm")
ok("说是没确认、门却是确认退 → 判为推断错了", r["verdict"] == "odds" and "推断错" in r["text"], r)
r = codev_md._exit_check("open_only", "timeout")
ok("只开门且超时退 → 对得上", r["verdict"] == "ok")
r = codev_md._exit_check("confirm_no_render", "")
ok("账上没写出口 → 照实说对不上，不硬判", r["verdict"] == "none" and "没写出口" in r["text"], r)
ok("没有推断就没有对账", codev_md._exit_check("render", "timeout")["text"] == "")

# ── 3. 每轮门的出口：当前账与归档账都要读到 ────────────────────────────
print("\n── 3. 每轮门的出口读得全 ──")
with tempfile.TemporaryDirectory() as td:
    out = Path(td)
    wj(out / "gate.json", {"round": 5, "exit": "timeout", "events": []})
    wj(out / "gate.prev3.json", {"exit": "confirm", "events": []})
    wj(out / "gate.prev1.json", {"exit": "", "events": []})
    ex = codev_md._gate_exits(out)
    ok("当前账按它的 round 记出口", ex.get(5) == "timeout", ex)
    ok("归档账按文件名记出口", ex.get(3) == "confirm", ex)
    ok("没写出口的那一轮不硬塞一个值", 1 not in ex, ex)

# ── 4. 缺账轮明细挂上出口与对账结论 ────────────────────────────────────
print("\n── 4. 缺账轮明细里带出口与对账 ──")
evs = [ev("2026-12-26 02:00:00", ev="patch", shot=2, _round=1),
       ev("2026-12-26 02:01:00", ev="confirm", shot=2, _round=1),
       ev("2026-12-26 03:00:00", ev="patch", shot=2, _round=2),
       ev("2026-12-26 04:00:00", ev="render", _round=3, total_frames=90, start_frames=0)]
gs = codev_md._gap_detail(evs, [1, 2], {1: "timeout", 2: "timeout"})
ok("两轮都出明细", len(gs) == 2, gs)
g1 = gs[0]
ok("第 1 轮形态是「确认了却没渲」", g1["kind"] == "confirm_no_render", g1)
ok("第 1 轮出口带上了", g1["exit"] == "timeout", g1)
ok("第 1 轮对账判为对不上", g1["exit_verdict"] == "odds", g1)
g2 = gs[1]
ok("第 2 轮对账判为对得上", g2["exit_verdict"] == "ok", g2)
ok("有渲染账的第 3 轮不进缺账名单", all(x["round"] != 3 for x in gs))

# ── 5. 留档审计：哪几帧有旧图、哪几帧没有 ──────────────────────────────
print("\n── 5. 留档审计一次数清 ──")
with tempfile.TemporaryDirectory() as td:
    out = Path(td)
    sp = out / "frames" / "sample_prev"
    touch(sp / "1_p00090_v00.jpg")
    touch(sp / "1_p00090_v03.jpg")
    touch(sp / "2_p00120_v02.jpg")
    hist = [{"idx": 90}, {"idx": 120}, {"idx": 200}]
    a = codev_md._archive_audit(out, hist)
    ok("三个判不了的点都进审计", a["total"] == 3, a)
    ok("两帧有旧图、一帧没有", a["has_old"] == 2 and a["no_old"] == 1, a)
    ok("第 90 帧记了两份旧图", [r for r in a["rows"] if r["idx"] == 90][0]["n"] == 2, a["rows"])
    ok("第 90 帧的版本是 v00 与 v03",
       [r for r in a["rows"] if r["idx"] == 90][0]["vers"] == [0, 3], a["rows"])
    ok("版本集合去重且升序", a["vers"] == [0, 2, 3], a["vers"])
    ok("有一帧是第一次渲的样子（v00）", a["first_n"] == 1, a)
    ok("没有 frames 目录也不炸", codev_md._archive_audit(out / "nope", hist)["total"] == 3)
    txt = codev_md._archive_text(a)
    ok("审计那句话同时报有档与没档", "2" in txt and "1" in txt and "没有" in txt, txt)
    ok("版本写成 v00 形式", "v00" in txt and "v03" in txt, txt)
    a2 = codev_md._archive_audit(out, [{"idx": 200}])
    ok("一帧都没旧图时照实说", "一个旧快照都没留" in codev_md._archive_text(a2),
       codev_md._archive_text(a2))
    ok("没有历史判不了的点就什么都不写", codev_md._archive_text({"total": 0}) == "")

# ── 6. 覆盖到什么时候：每帧最后一次真算 ────────────────────────────────
print("\n── 6. 覆盖到什么时候按帧算 ──")
evs = [
    ev("2026-12-25 18:00:00", ev="render", total_frames=90, start_frames=0),
    ev("2026-12-26 02:00:00", ev="render", total_frames=90, start_frames=30),
    ev("2026-12-26 08:00:00", ev="render", total_frames=90, start_frames=60),
]
w = codev_md._cover_when(evs, 90)
ok("整段帧数照传进来的算", w["frames"] == 90, w)
ok("90 帧都被真算过", w["done"] == 90, w)
ok("最久没被重算的是前 30 帧", w["oldest_n"] == 30, w)
ok("它们最后一次真算在第一轮", w["oldest"] == "2026-12-25 18:00:00", w)
ok("最后一趟真算覆盖 30 帧", w["newest_n"] == 30, w)
ok("最新时刻取最后一轮", w["newest"] == "2026-12-26 08:00:00", w)
# 只在继承前缀里出现过、从没真算的帧
evs2 = [ev("2026-12-26 09:00:00", ev="render", total_frames=90, start_frames=60)]
w2 = codev_md._cover_when(evs2, 90)
ok("前 60 帧一帧没真算（只在继承里）", w2["never"] == 60, w2)
ok("真算过的是后 30 帧", w2["done"] == 30, w2)
ok("短区间被夹到整段内（start>total 不越界）",
   codev_md._cover_when([ev("2026-12-26 09:00:00", ev="render",
                            total_frames=10, start_frames=99)], 90) == {})
ok("没有渲染事件就返回空", codev_md._cover_when([], 90) == {})
ok("帧数为 0 就返回空", codev_md._cover_when(evs, 0) == {})
t = codev_md._cover_when_text(w)
ok("那句话带「最久没被重算」和「最后一趟」",
   "最久没被重算" in t and "最后一趟真算" in t, t)
ok("只在继承里的帧数也说出来",
   "前缀" in codev_md._cover_when_text(w2), codev_md._cover_when_text(w2))

# ── 7. 索引里出现这两节，并把两份小账落盘 ──────────────────────────────
print("\n── 7. 成稿里看得见，账也落盘 ──")
with tempfile.TemporaryDirectory() as td:
    out = Path(td)
    wj(out / "edit.json", {"title": "P110 取证", "ar": "9:16", "fps": 30,
                           "total_sec": 3.0,
                           "shots": [{"type": "title", "title": "一是", "dur": 3.0,
                                      "t0": 0, "t1": 3.0}]})
    wj(out / "frames" / "frames.json", {"frames": 90, "expect": 90, "ext": "jpg",
                                        "codev": {"static": {"rendered": 60, "copied": 30}}})
    touch(out / "frames" / "sample_prev" / "1_p00030_v00.jpg")
    wj(out / "gate.json", {"round": 4, "exit": "timeout",
                           "events": [ev("2026-12-26 03:00:00", ev="patch", shot=1, _round=3),
                                      ev("2026-12-26 03:30:00", ev="render", _round=4,
                                         total_frames=90, start_frames=0,
                                         unclear=[])]})
    # 前两轮是"缺账"的：各自留一份归档账，出口都是超时退。
    wj(out / "gate.prev1.json", {"exit": "timeout",
                                 "events": [ev("2026-12-25 23:00:00", ev="patch", shot=1, _round=1)]})
    wj(out / "gate.prev2.json", {"exit": "timeout",
                                 "events": [ev("2026-12-26 01:00:00", ev="confirm", shot=1, _round=2)]})
    # 历史判不了的点要落在"不是最后一趟"的那一次渲染上，否则会被当成这一趟。
    wj(out / "gate.prev3.json", {"exit": "confirm",
                                 "events": [ev("2026-12-26 02:00:00", ev="render", _round=3,
                                               total_frames=90, start_frames=0,
                                               unclear=[{"idx": 30, "grad": 0.2, "why": "同色"}])]})
    body, card = codev_md.build(out)
    ok("概览里有「覆盖到什么时候」", "覆盖到什么时候" in body)
    ok("概览句子带最后一趟真算的时刻", "最后一趟真算" in body)
    ok("缺账轮那句后面跟了「对账：」", "对账：" in body)
    ok("对账那句点出超时退", "超时" in body)
    ok("判不了那节有留档审计那句话", "留档审计" in body or "旧快照" in body, body[-800:])
    ok("archive_audit.json 落盘", (out / "archive_audit.json").is_file())
    ok("cover_when.json 落盘", (out / "cover_when.json").is_file())
    _wa = json.loads((out / "cover_when.json").read_text(encoding="utf-8"))
    ok("落盘的覆盖时刻带 newest_n", int(_wa.get("newest_n") or 0) > 0, _wa)
    _aa = json.loads((out / "archive_audit.json").read_text(encoding="utf-8"))
    ok("落盘的审计带 rows", isinstance(_aa.get("rows"), list) and _aa["rows"], _aa)

# ── 8. 探活账收逐点耗时 ───────────────────────────────────────────────
print("\n── 8. 探活账记每点花了多久 ──")
import job_runtime as jr  # noqa: E402

JID = "p110_selftest_alive"
_p = jr._alive_path(JID)
try:
    if _p is not None and Path(_p).exists():
        Path(_p).unlink()
except Exception:
    pass
doc = jr.frames_alive_mark(JID, True, picks=[0, 45, 89], hits=3,
                          dead=[], by="ui",
                          ms=[{"idx": 0, "ms": 41.25}, {"idx": 45, "ms": 800},
                              {"idx": 89, "ms": "bad"}, {"idx": 90}])
ok("正常的两点被记下来", len(doc.get("ms") or []) == 2, doc.get("ms"))
ok("毫秒保留一位小数", doc["ms"][0]["ms"] == 41.2 or doc["ms"][0]["ms"] == 41.3, doc["ms"][0])
ok("非数字的耗时被丢掉", all(isinstance(m["ms"], (int, float)) for m in doc["ms"]))
back = jr.job_frames_alive(JID)
ok("回读带 ms", isinstance(back.get("ms"), list) and len(back["ms"]) == 2, back)
ok("回读仍带 by", back.get("by") == "ui", back)
# 负耗时单独用一个任务号：同一个号再落一次会把上面那份账整个覆盖掉。
JID2 = "p110_selftest_alive2"
_p2 = jr._alive_path(JID2)
d2 = jr.frames_alive_mark(JID2, True, picks=[1], ms=[{"idx": 1, "ms": -5}])
ok("负耗时不收", d2.get("ms") is None, d2)
for _pp in (_p, _p2):
    try:
        if _pp is not None and Path(_pp).exists():
            Path(_pp).unlink()
    except Exception:
        pass
ok("探活接口把 ms 收下并回传",
   'ms = d.get("ms") if isinstance(d.get("ms"), list) else []' in HL
   and '"ms": doc.get("ms") or []' in HL)
ok("落盘函数签名带 ms", "def frames_alive_mark(job_id, ok, picks=None, hits=None, dead=None, by=\"\", ms=None)" in RT)

# ── 9. 列表摘要带末次真算与上限 ───────────────────────────────────────
print("\n── 9. 列表行要有「末次真算」和插画上限 ──")
try:
    import handlers_lanes as hl  # noqa: E402
    with tempfile.TemporaryDirectory() as td:
        out = Path(td)
        wj(out / "edit.json", {"title": "t", "ar": "9:16", "fps": 30, "total_sec": 3.0,
                               "shots": [{"type": "title", "dur": 3.0}]})
        wj(out / "frames" / "frames.json", {"frames": 90, "art_n": 3,
                                            "art": {"scrim": 0.65, "auto": True,
                                                    "fallback_n": 0, "max": 6},
                                            "art_max": 6})
        wj(out / "cover.json", {"span": 90, "rendered_span": 60, "copied_span": 30,
                                "rounds": 3, "last_at": "2026-12-26 08:00:00",
                                "oldest_n": 30, "never": 0})
        s = hl._codev_summary(out)
        ok("摘要里 cover 带末次真算时刻",
           (s.get("cover") or {}).get("last_at") == "2026-12-26 08:00:00", s.get("cover"))
        ok("摘要里 cover 带最久没重算的帧数",
           int((s.get("cover") or {}).get("oldest_n") or 0) == 30, s.get("cover"))
        s2 = hl._talk_summary(out)
        ok("口播摘要带插画上限", int(s2.get("art_max") or 0) == 6, s2.get("art_max"))
except Exception as e:  # pragma: no cover - 环境缺依赖时照实报
    ok("列表摘要可导入", False, repr(e))

# ── 10. 插画上限：plan 里定，两条通道都受约束 ─────────────────────────
print("\n── 10. 每片最多几张插画 ──")
import talk_visual as tv  # noqa: E402
import talk_art as ta  # noqa: E402

ok("默认上限是 6 张", tv.ART_MAX_DEFAULT == 6)
with tempfile.TemporaryDirectory() as td:
    run = Path(td)
    wj(run / "narration.json", {"sentences": [{"i": i, "text": "第%d句" % i} for i in range(1, 21)]})
    sh = [{"id": "s%02d" % i, "from_sentence": i, "to_sentence": i, "dur": 3.0,
           "board": "hook-title" if i == 1 else "chapter-card"} for i in range(1, 21)]
    wj(run / "shot_plan.json", {"ar": "9:16", "shots": sh})
    d = tv.plan_run(run, cover=1.0, max_n=6)
    ok("覆盖率想画 20 张时被上限压到 6", d["n_draw"] == 6, d["n_draw"])
    ok("记下「想画几张」", d["n_want"] == 20, d.get("n_want"))
    ok("记下「砍掉几张」", d["n_cut"] == 14, d.get("n_cut"))
    ok("plan 里落 max_n", d["max_n"] == 6)
    d2 = tv.plan_run(run, cover=1.0, max_n=0)
    ok("0 = 不限（老行为）", d2["n_draw"] == 20 and d2["n_cut"] == 0, (d2["n_draw"], d2["n_cut"]))
    d3 = tv.plan_run(run, cover=0.1, max_n=6)
    ok("覆盖率本就少于上限时不砍", d3["n_draw"] == 2 and d3["n_cut"] == 0,
       (d3["n_draw"], d3["n_cut"]))
    ok("CLI 有 --max 且默认 6", '"--max"' in TVS and 'default=ART_MAX_DEFAULT' in TVS)
    ok("plan 默认也写 6", "max_n=ART_MAX_DEFAULT" in TVS)

    # art_map 按 plan 的 max_n 截断
    for i in range(1, 21):
        touch(run / "art" / ("s%02d.png" % i))
    wj(run / "visual_plan.json", {"style": "mystery-dossier", "max_n": 6,
                                  "shots": [{"id": "s%02d" % i} for i in range(1, 21)]})
    ids = ["s%02d" % i for i in range(1, 21)]
    am = ta.art_map(run, ids=ids)
    ok("有 20 张图、上限 6 就只用前 6 张", len(am) == 6, len(am))
    ok("用的是镜序前 6 镜", sorted(am.keys()) == ids[:6], sorted(am.keys()))
    wj(run / "visual_plan.json", {"style": "mystery-dossier",
                                  "shots": [{"id": "s%02d" % i} for i in range(1, 21)]})
    ok("plan 没写 max_n 时保持老行为（不截）", len(ta.art_map(run, ids=ids)) == 20)
    wj(run / "visual_plan.json", {"style": "mystery-dossier", "max_n": 0,
                                  "shots": [{"id": "s%02d" % i} for i in range(1, 21)]})
    ok("max_n=0 也不截", len(ta.art_map(run, ids=ids)) == 20)

# ── 11. 页面上的六处改法 ──────────────────────────────────────────────
print("\n── 11. 页面看得见 ──")
ok("覆盖那个数是链接（jump: 前缀）", "bits.push('jump:' + cvTxt)" in JS)
ok("列表渲染时把 jump: 换成可点链接", "class=\"cover-jump\"" in JS)
ok("点了先开详情再滚过去", "scrollIntoView" in JS and "covBlock" in JS)
ok("覆盖块与轴块都有 id 可定位", 'id="covBlock"' in JS and 'id="axisBlock"' in JS)
ok("列表行有「末次真算」", "'末次真算 '" in JS)
ok("列表行插画带上限", "'/ 上限 '" in JS)
ok("轴块有「覆盖到什么时候」那一行", "覆盖到什么时候：" in JS)
ok("缺账轮下有「对账：」一句", "对账：${esc(String(g.exit_check))}" in JS)
ok("对不上的那种用红色", "g.exit_verdict === 'odds'" in JS)
ok("并排图块里有留档审计那一行", "留档审计：" in JS)
ok("没旧档的帧会点名", "没有旧档的那几帧" in JS)
ok("探活那句话带最慢一点", "最慢一点" in JS)
ok("慢盘有提示阈值", "帧目录可能在慢盘上" in JS)
ok("探活会逐点量毫秒并上传", "ms: msRows" in JS and "performance.now" in JS)

print("\nP110 单测：%d 通过 / %d 失败" % (OK[0], OK[1]))
sys.exit(1 if OK[1] else 0)
