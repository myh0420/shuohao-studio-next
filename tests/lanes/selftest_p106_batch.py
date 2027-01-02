# -*- coding: utf-8 -*-
"""P106 单测：累计渲账·值级聚合·盖没盖掉·按比点探活·落盘·代价提示。

跑法（项目根目录为 cwd）：
    python tests/lanes/selftest_p106_batch.py
"""
import json
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of, src_path    # noqa: E402  P184：codev.py 已拆成 7 个模块；P191 拆包后读碎片拼接；P191 拆包后读碎片拼接
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "webapp"))
os.environ.setdefault("LANES_ROOT", str(ROOT))

import codev_md  # noqa: E402
import codev_render as cr  # noqa: E402

from lanes.codev import (CODEV_PROBE_GRAD_MIN,  # noqa: E402
                         _changed_items, _item_same)

MDS = (ROOT / "scripts" / "codev_md.py").read_text(encoding="utf-8")
JS = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
HL = src_path("handlers_lanes.py").read_text(encoding="utf-8")
HJ = (src_path("handlers_jobs.py")).read_text(encoding="utf-8")
SVS = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
JRS = (ROOT / "webapp" / "job_runtime.py").read_text(encoding="utf-8")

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
            "style": "signal", "frames": int(round(t * fps)), "title": "P106",
            "shots": shots}


# ── 1. 累计渲账 ────────────────────────────────────────────────────
print("\n── 1. 累计渲账：所有轮次加起来烧了多少 ──")
R = [{"ev": "render", "total_frames": 465, "start_frames": 180},
     {"ev": "render", "total_frames": 465, "start_frames": 0},
     {"ev": "render", "total_frames": 465, "start_frames": 465, "why": "none"}]
cum = codev_md._cum_stats(R, 465)
eq("算到 3 轮", cum["rounds"], 3)
eq("真渲帧 = 各轮 (整段-起渲) 之和", cum["rendered"], 285 + 465 + 0)
eq("复用帧 = 各轮起渲之和", cum["copied"], 180 + 0 + 465)
eq("累计帧 = 各轮整段之和", cum["frames"], 465 * 3)
eq("真渲占比（一位小数）", cum["pct"], 53.8)
eq("没有渲染事件就是 0 轮", codev_md._cum_stats([], 465)["rounds"], 0)
_c2 = codev_md._cum_stats([{"ev": "render", "start_frames": 100}], 300)
eq("旧账没 total_frames 时退回整段帧数", _c2["frames"], 300)
eq("旧账真渲 = 整段 - 起渲", _c2["rendered"], 200)
_c3 = codev_md._cum_stats([{"ev": "render", "start_frames": 999,
                            "total_frames": 465}], 465)
eq("起渲帧写超了按整段夹住（不出现负的真渲）", _c3["rendered"], 0)
eq("非渲染事件不算进去",
   codev_md._cum_stats([{"ev": "patch", "shot": 1}], 465)["rounds"], 0)

with tempfile.TemporaryDirectory(prefix="p106_cum_") as td:
    out = Path(td)
    E = _edit(1, dur=6.0, fps=10)
    (out / "edit.json").write_text(json.dumps(E, ensure_ascii=False), encoding="utf-8")
    (out / "frames").mkdir()
    (out / "frames" / "frames.json").write_text(json.dumps({
        "v": 1, "frames": 60, "expect": 60, "ext": "jpg",
        "probe_plan": cr.probe_plan(E), "probe_cap": cr.probe_cap(E)}),
        encoding="utf-8")
    (out / "gate.prev1.json").write_text(json.dumps({"events": [
        {"at": "2026-12-26 09:00:00", "ev": "render", "why": "full",
         "start_frames": 0, "total_frames": 60}]}), encoding="utf-8")
    (out / "gate.json").write_text(json.dumps({
        "round": 2, "exit": "confirm",
        "events": [{"at": "2026-12-26 10:00:00", "ev": "render", "why": "hash",
                    "start_frames": 30, "total_frames": 60}]}), encoding="utf-8")
    body, card = codev_md.build(out)
    ok("索引概览有「累计渲」这一行", "| 累计渲 |" in body, body[:1200])
    ok("累计那行写轮数与真渲帧数", "2 轮里真渲 90 帧" in body, body[:1200])
    ok("累计那行写复用帧数", "复用 30 帧" in body, body[:1200])
    ok("卡片不多出第五行（四行之内）", len(card) <= 5, card)

# ── 2. 值级聚合：改的是第几根柱 ─────────────────────────────────────
print("\n── 2. 改表聚合到「第几根柱」 ──")
eq("柱号认列表", codev_md._as_items_idx({"item_idx": [3, 3, 4]}), [3, 4])
eq("柱号认逗号串", codev_md._as_items_idx({"item_idx": "2,3"}), [2, 3])
eq("柱号认单个整数", codev_md._as_items_idx({"item_idx": 1}), [1])
eq("柱号认空值", codev_md._as_items_idx({}), [])
eq("柱号滤掉 0 与负数", codev_md._as_items_idx({"item_idx": [0, -1, 2]}), [2])

EVS = [
    {"at": "2026-12-26 09:00:00", "ev": "patch", "shot": 2,
     "fields": ["items"], "item_idx": [3]},
    {"at": "2026-12-26 09:05:00", "ev": "patch", "shot": 2,
     "fields": ["items"], "item_idx": [3]},
    {"at": "2026-12-26 09:30:00", "ev": "patch", "shot": 2,
     "fields": ["items"], "item_idx": [1]},
    {"at": "2026-12-26 09:40:00", "ev": "patch", "shot": 1, "fields": ["text"]},
]
det = codev_md._patch_detail(EVS)
eq("第 2 镜改 3 次", det[2]["n"], 3)
eq("第 3 根柱被改 2 次", det[2]["items"].get(3), 2)
eq("第 1 根柱被改 1 次", det[2]["items"].get(1), 1)
eq("没有柱号的事件不编（第 1 镜 0 根）", det[1]["items"], {})
_line = codev_md._patch_line(det[2])
ok("改表那行落到第几根柱", "第 3 根柱 2 次" in _line, _line)
ok("柱号跟在字段后面（不是另起一句）", "items 3 次，第 3 根柱 2 次" in _line, _line)
ok("柱号按次数排序（多的在前）",
   _line.index("第 3 根柱") < _line.index("第 1 根柱"), _line)
ok("没有柱号时退回只写字段",
   "第 1 根柱" not in codev_md._patch_line(det[1]), codev_md._patch_line(det[1]))

eq("同一根柱、值差一点点不算改", _item_same({"k": "a", "v": 0.4},
                                       {"k": "a", "v": 0.4 + 1e-9}), True)
eq("值差 0.02 算改", _item_same({"k": "a", "v": 0.40}, {"k": "a", "v": 0.42}), False)
eq("标签变了算改", _item_same({"k": "a", "v": 0.4}, {"k": "b", "v": 0.4}), False)
eq("字符串值按字面比", _item_same({"k": "a", "v": "0.42"}, {"k": "a", "v": "0.42"}), True)
eq("_changed_items 认出第 1 根变了",
   _changed_items({"items": [{"k": "a", "v": 0.4}, {"k": "b", "v": 0.6}]},
                  {"items": [{"k": "a", "v": 0.42}, {"k": "b", "v": 0.6}]}), [1])
eq("_changed_items 认出多出一根",
   _changed_items({"items": [{"k": "a", "v": 0.4}]},
                  {"items": [{"k": "a", "v": 0.4}, {"k": "c", "v": 0.5}]}), [2])
eq("_changed_items 没改就是空",
   _changed_items({"items": [{"k": "a", "v": 0.4}]},
                  {"items": [{"k": "a", "v": 0.4}]}), [])
eq("_changed_items 表里没柱也不炸", _changed_items(None, None), [])

# ── 3. 历史判不了的点：现在盖掉了没有 ───────────────────────────────
print("\n── 3. 「历史上判不了」的帧现在长什么样 ──")
eq("门槛与管线同值", codev_md.GRAD_MIN, CODEV_PROBE_GRAD_MIN)

with tempfile.TemporaryDirectory(prefix="p106_cov_") as td:
    from PIL import Image
    out = Path(td)
    fr = out / "frames"
    fr.mkdir()
    # 第 0 帧：纯色（结构度≈0，和当时判不了时一个样）
    Image.new("RGB", (108, 192), (13, 17, 23)).save(fr / "00000.jpg")
    # 第 1 帧：竖条纹（有结构，模拟"被后面的重造盖掉"）
    im = Image.new("RGB", (108, 192), (13, 17, 23))
    px = im.load()
    for x in range(108):
        if x % 6 < 3:
            for y in range(192):
                px[x, y] = (230, 237, 243)
    im.save(fr / "00001.jpg")
    hist = [{"idx": 0, "rounds": [32], "last": "2026-12-25 17:39"},
            {"idx": 1, "rounds": [34], "last": "2026-12-25 18:00"},
            {"idx": 9, "rounds": [37], "last": "2026-12-25 18:10"}]
    cov = codev_md._cover_state(out, hist, "jpg")
    eq("纯色那帧仍是 alive", cov[0]["state"], "alive")
    eq("有条纹那帧判为 covered", cov[1]["state"], "covered")
    eq("盘上没有那帧判为 gone", cov[9]["state"], "gone")
    ok("alive 的文案直说问题还在", "问题还在" in codev_md._cover_text(cov[0]),
       codev_md._cover_text(cov[0]))
    ok("covered 的文案说被盖掉", "盖掉" in codev_md._cover_text(cov[1]),
       codev_md._cover_text(cov[1]))
    ok("gone 的文案不装懂", "说不清" in codev_md._cover_text(cov[9]),
       codev_md._cover_text(cov[9]))
    eq("没有历史就不算（省一次读盘）", codev_md._cover_state(out, []), {})

    # 段落级：历史那一节要带上覆盖结论
    E = _edit(1, dur=6.0, fps=10)
    (out / "edit.json").write_text(json.dumps(E, ensure_ascii=False), encoding="utf-8")
    (out / "frames" / "frames.json").write_text(json.dumps({
        "v": 1, "frames": 60, "expect": 60, "ext": "jpg",
        "probe_plan": cr.probe_plan(E), "probe_cap": cr.probe_cap(E)}),
        encoding="utf-8")
    (out / "gate.prev32.json").write_text(json.dumps({"events": [
        {"at": "2026-12-25 17:39:00", "ev": "render", "why": "hash",
         "start_frames": 30, "total_frames": 60,
         "unclear": [{"idx": 0, "grad": 0.0, "why": "结构度低于 0.8"}]}]}),
        encoding="utf-8")
    (out / "gate.json").write_text(json.dumps({
        "round": 33, "exit": "confirm",
        "events": [{"at": "2026-12-25 19:00:00", "ev": "render", "why": "hash",
                    "start_frames": 30, "total_frames": 60, "unclear": []}]}),
        encoding="utf-8")
    body, _card = codev_md.build(out)
    ok("历史那行写了现在的结构度或状态",
       ("现在这一帧结构度" in body) or ("盘上已经没有这一帧" in body), body[-900:])
    ok("历史段落给出「已被盖掉 / 还是同色 / 盘上没有」的汇总",
       "按现在的帧看" in body, body[-900:])

# ── 4. 探活按比点位置 + 结果落盘 ────────────────────────────────────
print("\n── 4. 探活探「比点那几张」，并把结论落盘 ──")
ok("探活函数收比点清单",
   re.search(r"async function probeFrameAlive\(base, ext, total, jid, checked", JS) is not None,
   "（P109 又追加了一个可选的来源参数，这里不再钉死右括号）")
ok("调用处把比点清单传进去", re.search(r"probeFrameAlive\(frBase, frExt,[^;]*pChecked\)",
                              JS) is not None, "")
ok("比点多于 4 个时取首/中/次末/末", "want[want.length - 2]" in JS)
ok("没有比点才退回首/中/末", "picks = [0, Math.floor((n - 1) / 2), n - 1]" in JS)
ok("探活结论回传落盘", "/codev/probe" in JS and "picks: picks" in JS)
ok("落盘带 dead 清单（死了哪几个点）", "dead: okDead" in JS)
ok("全通才算通（不再「过半就算通」）", "okDead.length === 0" in JS,
   "")
ok("过关不再用 hits 过半判据", "hits >= Math.ceil" not in JS, "")
ok("逐点降级（只废掉死链那几个）", "deadSet.has(idxOf(a))" in JS)
ok("部分死时表头改成「部分图打不开」", "帧（部分图打不开）" in JS)
ok("提示行写清死了第几帧", "个点打不开（第" in JS)
ok("页面内存也记死了几个（列表行不必等接口）", "S.frameDeadN[jid] = ok ? 0 : okDead.length" in JS)
ok("先落盘再刷列表（反过来列表会少个数）",
   JS.index("dead: okDead") < JS.index("if (was !== S.frameDead[jid]) loadJobs()"))
ok("后端有这条接口", "codev/probe" in SVS and "_h_post_job_codev_probe" in HL)
ok("落盘写在 <jid>.alive", '"%s.alive"' in JRS or ".alive" in JRS)
ok("列表接口端出 frames_dead", '"frames_dead": _fd' in HJ)
ok("列表接口还端出死了几个", '"frames_dead_n": _fdn' in HJ)
# P170：两个字段改成"一次查表出两个"，不再把同一份 .alive 读两遍
ok("两个字段来自同一次查账（P170）",
   "alive_index.ok(jid, idx=_alive_idx)" in HJ and "_fd, _fdn" in HJ)
ok("列表行读服务端的结论（不再只看内存）", "j.frames_dead === true" in JS)
ok("列表行写清死了几个点", "个比点帧打不开" in JS)

import job_runtime as jr  # noqa: E402

JID = "p106selftest0001"
d1 = jr.frames_alive_mark(JID, True, picks=[0, 30], hits=2)
eq("落盘返回那份账", d1["ok"], True)
eq("通的时候列表不挂标记", jr.job_frames_dead(JID), False)
eq("全通时死了 0 个", jr.job_frames_dead_n(JID), 0)
d2 = jr.frames_alive_mark(JID, False, picks=[30, 90, 120, 179], hits=2, dead=[30, 120])
eq("部分死也算不通（不把死链说成好的）", jr.job_frames_dead(JID), True)
eq("数得清死了几个点", jr.job_frames_dead_n(JID), 2)
eq("落盘记住死了哪几个帧号", d2["dead"], [30, 120])
jr.frames_alive_mark(JID, False, picks=[30, 90], hits=0)
eq("整批不通也挂标记", jr.job_frames_dead(JID), True)
eq("整批不通时说成全部", jr.job_frames_dead_n(JID), 2)
eq("没探过的任务返回 None（不替它下结论）", jr.job_frames_dead("p106nosuchjob"), None)
eq("没探过也数不出几个", jr.job_frames_dead_n("p106nosuchjob"), None)
try:
    p = jr._alive_path(JID)
    if p is not None and p.is_file():
        p.unlink()
    eq("清掉之后回到「没探过」", jr.job_frames_dead(JID), None)
except Exception:
    ok("清掉临时落盘文件", False)

# ── 5. 每镜 1 点的代价提示 ──────────────────────────────────────────
print("\n── 5. 每镜 1 点这一档的代价写在开关旁边 ──")
ok("页面有代价提示", "这一镜中间换没换看不出来" in JS)
ok("提示只在 floor_to=1 时出现", "Number(pCap.floor_to) === 1" in JS)
ok("提示带警示样式", "已开到每镜 1 点" in JS)

# ── 6. 接线与口径 ──────────────────────────────────────────────────
print("\n── 6. 接线与口径 ──")
ok("接口把累计账端出去", '"render_cum": _render_cum(out_dir)' in HL)
ok("累计账有轻缓存（账没变不重算）", "_CUM_CACHE" in HL and "sig" in HL)
ok("轮询不重扫归档（按 mtime + 份数判）", "gate.prev*.json" in HL)
ok("链上事件白名单放了 item_idx", '"item_idx"' in HL)
ok("改表时算动的是第几根柱", "item_idx=_changed_items(" in
   src_of("lanes/codev.py"))
ok("累计那行只在有轮次时写", 'if cum.get("rounds")' in MDS)
ok("覆盖判定只在有历史时读盘", "if not hist:" in MDS)

# ── 7. 门阶段就得看得见抽点计划（第 45 轮真机自曝）───────────────
# 新任务第一次到门时 frames.json 还没写（C4 在门后才渲整段），
# 抽点计划原来整段空着——「到没到每镜 1 点」这件事恰恰要在点头之前看见。
print("\n── 7. 门阶段看得见抽点计划（不再等 frames.json）──")
CVS = src_of("lanes/codev.py")
ok("C3s 就把抽点计划写进采样表", 'info["probe_plan"] = codev_render.probe_plan(edit)' in CVS)
ok("C3s 也算上限账", 'info["probe_cap"] = codev_render.probe_cap(edit)' in CVS)
ok("C3s 之前先按配置设上限/下限（否则退回默认 40/2）",
   CVS.index('set_probe_max(int(_cfg(ctx, "codev_probe_max", 40)))')
   < CVS.index('info["probe_plan"] = codev_render.probe_plan(edit)'))
ok("改表后的计划跟着重算（不沿用旧镜长）",
   CVS.count('info["probe_plan"] = codev_render.probe_plan(edit)') >= 2)
ok("改表计划重算用接口传进来的 cfg",
   'cfg=(job.get("config") or {})' in HL and "def apply_patch(out_dir, jid, shot_no, fields, by=\"api\", cfg=None)" in CVS)
ok("gate 段按 frames.json → 采样表回落",
   '_smp = _rj("contact.sample.json", {})' in HL
   and "for _src in (fmeta or {}, _smp)" in HL)
ok("没有帧就不探活（不冤枉还没出片的任务）",
   "const nFr = Number((d.frames || {}).frames || 0)" in JS and "if (nFr > 0) {" in JS)
ok("帧数为 0 时清掉旧标记", "S.frameDeadN[job.id] = 0" in JS)

# 真跑一遍：24 镜 60 秒的表，下限 1 点必须守住 40
_cr_save = (cr.PROBE_MAX, cr.PROBE_FLOOR)
try:
    cr.set_probe_max(40)
    cr.set_probe_floor(1)
    shots = [{"type": "title", "t0": i * 2.5, "t1": (i + 1) * 2.5} for i in range(24)]
    _edit = {"fps": 30, "shots": shots, "frames": 1800}
    _cap = cr.probe_cap(_edit)
    ok("24 镜 × 2.5 秒：下限 1 点守住上限 40",
       _cap["total"] == 24 and _cap["over"] is False and _cap["floor_to"] == 1,
       str(_cap))
    ok("每镜 1 点时不再补末帧（补了就等于 2 点）",
       all(r["count"] == 1 for r in cr.probe_plan(_edit)), "")
    cr.set_probe_floor(2)
    _cap2 = cr.probe_cap(_edit)
    ok("下限 2 点同一张表就守不住（48 点 > 40）",
       _cap2["total"] == 72 and _cap2["over"] is True, str(_cap2))
finally:
    cr.set_probe_max(_cr_save[0])
    cr.set_probe_floor(_cr_save[1])

print("\nP106 单测：%d 通过 / %d 失败" % (OK[0], OK[1]))
sys.exit(1 if OK[1] else 0)
