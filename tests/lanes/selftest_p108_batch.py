# -*- coding: utf-8 -*-
"""P108 单测：柱级轨迹·缺账轮在干什么·v00 快照·探活时刻落盘·门阶段轴块·继承去重。

跑法（项目根目录为 cwd）：
    python tests/lanes/selftest_p108_batch.py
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
import codev_render  # noqa: E402
from lanes.codev import _v00_targets, _save_v00, _frames_ext  # noqa: E402

MDS = (ROOT / "scripts" / "codev_md.py").read_text(encoding="utf-8")
JS = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
HL = src_path("handlers_lanes.py").read_text(encoding="utf-8")
CVS = src_of("lanes/codev.py")
RT = (ROOT / "webapp" / "job_runtime.py").read_text(encoding="utf-8")

OK = [0, 0]

try:
    from PIL import Image
    HAS_PIL = True
except Exception:
    HAS_PIL = False


def ok(name, cond, detail=""):
    if cond:
        OK[0] += 1
        print("  ok    %s" % name)
    else:
        OK[1] += 1
        print("  FAIL  %s  %s" % (name, detail))


def eq(name, got, want):
    ok(name, got == want, "got=%r want=%r" % (got, want))


# ── 1. 柱级轨迹（_track_text）────────────────────────────────────────
print("\n── 1. 柱级轨迹：一根柱从多少一路改到多少 ──")
T = [
    {"i": 1, "k": "采样", "from": 0.42, "to": 0.44, "at": "10:00"},
    {"i": 1, "k": "采样", "from": 0.44, "to": 0.47, "at": "10:10"},
    {"i": 1, "k": "采样", "from": 0.47, "to": 0.49, "at": "10:20"},
]
eq("三改连成一条链（首尾相接就一路接下去）", codev_md._track_text(T), "0.42→0.44→0.47→0.49")
eq("只改一次就一段", codev_md._track_text(T[:1]), "0.42→0.44")
eq("断开处另起一段（不硬接成一串）",
   codev_md._track_text([T[0], {"i": 1, "from": 0.55, "to": 0.60}]),
   "0.42→0.44；0.55→0.6")
eq("空轨迹就是空串", codev_md._track_text([]), "")
eq("非 dict 的垃圾跳过", codev_md._track_text([None, "x", T[0]]), "0.42→0.44")
eq("from 是 None 就写个破折号（不编一个数）",
   codev_md._track_text([{"from": None, "to": 0.5}]), "—→0.5")
# 账里累积成 tracks
det = codev_md._patch_detail([
    {"ev": "patch", "shot": 2, "at": "10:00", "fields": ["items"], "item_idx": [1],
     "item_delta": [{"i": 1, "k": "采样", "from": 0.42, "to": 0.44}]},
    {"ev": "patch", "shot": 2, "at": "10:10", "fields": ["items"], "item_idx": [1],
     "item_delta": [{"i": 1, "k": "采样", "from": 0.44, "to": 0.47}]},
])
tr = (det.get(2) or {}).get("tracks") or {}
eq("账上按柱号留下两条轨迹点", len(tr.get(1) or []), 2)
eq("轨迹连起来读", codev_md._track_text(tr.get(1)), "0.42→0.44→0.47")
eq("最后一次差量仍单独留一份（P107 的 deltas 没被顶掉）",
   (det.get(2) or {}).get("deltas"), {1: {"k": "采样", "from": 0.44, "to": 0.47, "at": "10:10"}})
line = codev_md._patch_line(det.get(2))
ok("人话那行写的是整条轨迹", "0.42→0.44→0.47" in line, line)

# ── 2. 缺账轮当时在干什么（_gap_detail / _gap_text）────────────────────
print("\n── 2. 缺账的那几轮当时在干什么 ──")
EV = [
    {"ev": "patch", "shot": 2, "at": "10:00:01", "_round": 1,
     "fields": ["items"], "item_idx": [1]},
    {"ev": "patch", "shot": 2, "at": "10:00:09", "_round": 1,
     "fields": ["title"], "item_idx": []},
    {"ev": "renew", "at": "10:00:09", "_round": 1},
    {"ev": "open", "at": "09:59:00", "_round": 2},
    {"ev": "open", "at": "09:59:30", "_round": 3},
    {"ev": "patch", "at": "09:59:40", "_round": 3,
     "fields": ["items"], "item_idx": [2]},
    {"ev": "confirm", "at": "09:59:50", "_round": 3},
    {"ev": "render", "at": "10:00:30", "_round": 4, "total_frames": 90, "start_frames": 0},
]
gaps = codev_md._gap_detail(EV, [1, 2, 3, 5])
eq("点了几轮就答几轮", len(gaps), 4)
eq("第 1 轮：改表 2 次、续期 1 次", (gaps[0]["patch"], gaps[0]["renew"]), (2, 1))
eq("第 1 轮没有确认", gaps[0]["confirm"], 0)
eq("第 1 轮最近一条取最晚的", gaps[0]["last"], "10:00:09")
ok("第 1 轮说成「改表 2 次、续期 1 次，没确认」",
   codev_md._gap_text(gaps[0]) == "改表 2 次、续期 1 次，没确认", codev_md._gap_text(gaps[0]))
ok("第 2 轮：只开过门", codev_md._gap_text(gaps[1]) == "开过门，没确认", codev_md._gap_text(gaps[1]))
ok("第 3 轮：改过表也确认了（但没留下渲染账）",
   "确认过" in codev_md._gap_text(gaps[2]) and "没确认" not in codev_md._gap_text(gaps[2]),
   codev_md._gap_text(gaps[2]))
ok("第 5 轮一条事件都没有就照实说",
   "一条事件都没有" in codev_md._gap_text(gaps[3]), codev_md._gap_text(gaps[3]))
eq("没点名的轮不出现", [g["round"] for g in gaps], [1, 2, 3, 5])
eq("_round 缺失的事件不计（不猜它是第几轮）",
   codev_md._gap_detail([{"ev": "patch", "at": "10:00"}], [1])[0]["patch"], 0)
ok("接口把每轮的说明也拼好端出去", 'cum["gap_detail"] = codev_md._gap_detail' in HL)
ok("页面能列出每轮在干什么", "cum.gap_detail.map(" in JS)
ok("索引里也有这一节", "缺账的那几轮当时在干什么" in MDS)

# ── 3. v00 快照（_v00_targets / _save_v00 / _frames_ext）──────────────
print("\n── 3. 每个比点帧存一份 v00 ──")
EDIT = {"fps": 30, "w": 108, "h": 192, "total_sec": 6.0, "ar": "9:16",
        "shots": [{"type": "title", "dur": 3.0, "t0": 0.0, "t1": 3.0},
                  {"type": "bars", "dur": 3.0, "t0": 3.0, "t1": 6.0}]}
tg = _v00_targets(EDIT)
ok("两镜都出点", len(tg) >= 4, tg)
eq("第一镜第一点是第 0 帧（与抽点同一套规矩）", tg[0], (1, 0))
eq("镜号是 1 起（和账上一致）", [x[0] for x in tg][:1], [1])
eq("点数与抽点计划的实际点数对得上",
   len(tg), sum(r["count"] for r in codev_render.probe_plan(EDIT)))
ok("末帧一定在里（前缀末帧被换要能发现）", (1, 89) in tg, tg)
ok("第二镜从第 90 帧起", (2, 90) in tg, tg[:12])
ok("帧号不是步长/点数的误用（曾经把 _pick 的返回值当帧号）", 8 not in [x[1] for x in tg][:2], tg[:4])

with tempfile.TemporaryDirectory() as td:
    out = Path(td)
    fr = out / "frames"
    fr.mkdir()
    if HAS_PIL:
        for i in (0, 45, 89, 90, 135, 179):
            Image.new("RGB", (16, 16), (i % 250, 20, 20)).save(fr / ("%05d.jpg" % i))
    (fr / "frames.json").write_text(json.dumps({"frames": 180, "ext": "jpg"}), encoding="utf-8")
    n1 = _save_v00(out, EDIT, "jpg")
    ok("存下了盘上真有的那几个点", n1 >= 4, n1)
    ok("文件名按 <镜>_p<帧>_v00.jpg", (fr / "sample_prev" / "00001_p00000_v00.jpg").is_file())
    n2 = _save_v00(out, EDIT, "jpg")
    eq("再存一次不覆盖（v00 是「第一次长什么样」，后面改了也不动）", n2, 0)
    eq("ext 从 frames.json 读，不是猜的", _frames_ext(out), "jpg")
    (fr / "00000.jpg").write_bytes(b"\xff\xd8old")
    eq("已存在就不再动它", _save_v00(out, EDIT, "jpg"), 0)
    ok("ext 读不到就给默认值", _frames_ext(Path(td) / "nope") == "jpg")

ok("_pick 返回的是 (步长, 点数)，注释写明不许再当帧号用",
   "不是帧号" in CVS)
ok("改表时趁 frames 还是改表前那版就存",
   "改表前那一版" in CVS or "还是改表前" in CVS)
ok("出片后也补一次（第一次出片时它就是「当时」）", "_save_v00(out, edit, _e2)" in CVS)

# ── 4. 探活时刻落盘（job_runtime.job_frames_alive + payload + 前端）────
print("\n── 4. 「上次探于」跨刷新/重启还是同一句话 ──")
ok("runtime 端出 at/ok/dead/picks/hits", "def job_frames_alive(" in RT)
ok("详情 payload 带 frames_alive", '"frames_alive": _jr.job_frames_alive(jid)' in HL)
ok("页面接住服务端那份账", "const srvAlive = ((d.gate || {}).frames_alive) || null;" in JS)
# P109 有意改了优先级：时刻、点数、来源必须出自同一份账，
# 否则会出现"时间取本屏、点数取旧账"的错配。所以服务端那份存在就优先它。
ok("时刻与点数同源：服务端那份优先、没有才用本屏的",
   "String(srv.at || local || '')" in JS)
ok("没探过照实说「还没探过」", "还没探过：点「再探一次」" in JS)
ok("服务端那份存在 S.aliveSrv", "aliveSrv: {}," in JS)

# ── 5. 门阶段也有轴块（单点镜底纹要真被看见）──────────────────────────
print("\n── 5. 门前也能看见轴与单点镜底纹 ──")
ok("轴块不再要求先有比点（否则门前整块不渲）", "if (pPlan.length) {" in JS)
ok("门阶段标题改成计划口径", "这一趟打算在片子的哪儿抽点" in JS)
ok("门阶段不冒充「整段都重渲了」", "这一轮还没出片：上面这块是按<b>抽点计划</b>画的" in JS)
ok("门阶段说明带底纹的镜只抽 1 点", "带底纹的镜只抽 1 个点（中间换没换看不出来）" in JS)
ok("门阶段图例换成「按计划抽点」", "按计划抽点（还没出片）" in JS)
ok("门阶段报计划点数", "计划 ${pPlan.reduce(" in JS)
ok("有比点时文案仍是「只画真比过的点」", "只画这一趟真比过的" in JS)

# ── 6. 继承按帧去重（_cum_stats）────────────────────────────────────
print("\n── 6. 累计：相加是工作量，去重才是覆盖 ──")
EV2 = [
    {"ev": "render", "at": "10:00", "total_frames": 465, "start_frames": 0, "why": "full"},
    {"ev": "render", "at": "10:10", "total_frames": 465, "start_frames": 180, "why": "patch"},
    {"ev": "render", "at": "10:20", "total_frames": 465, "start_frames": 180, "why": "patch"},
    {"ev": "render", "at": "10:30", "total_frames": 465, "start_frames": 465, "why": "none"},
]
c = codev_md._cum_stats(EV2, 465, 4)
eq("相加仍是工作量（三轮各 465 帧）", c["rendered"], 465 + 285 + 285 + 0)
eq("继承相加也是各轮相加", c["copied"], 0 + 180 + 180 + 465)
eq("真渲并集 = 整段 465 帧", c["rendered_span"], 465)
eq("继承并集取最大起渲帧、且不把「整段没渲」算进来", c["copied_span"], 180)
eq("整段帧数用传进来的总帧数", c["span"], 465)
c2 = codev_md._cum_stats([
    {"ev": "render", "at": "10:00", "total_frames": 100, "start_frames": 40, "why": "patch"},
    {"ev": "render", "at": "10:10", "total_frames": 100, "start_frames": 70, "why": "patch"},
], 100, 2)
eq("两段区间接得上就合并成一段", c2["rendered_span"], 60)
eq("继承取最大前缀", c2["copied_span"], 70)
c3 = codev_md._cum_stats([
    {"ev": "render", "at": "10:00", "total_frames": 100, "start_frames": 70, "why": "patch"},
    {"ev": "render", "at": "10:10", "total_frames": 100, "start_frames": 40, "why": "patch"},
], 100, 2)
eq("顺序乱了也合得上（区间先排序）", c3["rendered_span"], 60)
ok("索引写「按帧号去重」那一行", "按帧号去重" in MDS)
ok("页面上也写去重口径", "按帧号去重：整段" in JS)
ok("页面上说明相加不是覆盖", "不是覆盖" in JS)

# ── 7. 端到端：成稿里三件事都在 ─────────────────────────────────────
print("\n── 7. 端到端：轨迹、缺账轮在干什么、去重都在成稿里 ──")
with tempfile.TemporaryDirectory() as td:
    out = Path(td)
    (out / "frames").mkdir()
    if HAS_PIL:
        Image.new("RGB", (108, 192), (20, 20, 20)).save(out / "frames" / "00000.jpg")
    edit = {"fps": 30, "w": 108, "h": 192, "total_sec": 6.0, "ar": "9:16",
            "style": "signal", "title": "P108",
            "shots": [{"type": "title", "dur": 6.0, "t0": 0.0, "t1": 6.0,
                       "items": [{"k": "采样", "v": 0.49}]}]}
    (out / "edit.json").write_text(json.dumps(edit, ensure_ascii=False), encoding="utf-8")
    (out / "frames" / "frames.json").write_text(json.dumps(
        {"frames": 180, "expect": 180, "ext": "jpg", "fps": 30, "total_sec": 6.0,
         "probe_plan": [{"shot": 1, "count": 2, "f0": 0, "f1": 180, "step": 179}],
         "codev": {"static": {"rendered": 180, "copied": 0}}}, ensure_ascii=False),
        encoding="utf-8")
    gate = {"round": 4, "exit": "confirm", "events": [
        {"ev": "open", "at": "2026-12-26 09:00:00"},
        {"ev": "patch", "shot": 1, "fields": ["items"], "at": "2026-12-26 09:01:00",
         "item_idx": [1], "item_delta": [{"i": 1, "k": "采样", "from": 0.44, "to": 0.47}]},
        {"ev": "patch", "shot": 1, "fields": ["items"], "at": "2026-12-26 09:02:00",
         "item_idx": [1], "item_delta": [{"i": 1, "k": "采样", "from": 0.47, "to": 0.49}]},
        {"ev": "render", "at": "2026-12-26 09:03:00", "total_frames": 180,
         "start_frames": 60, "why": "patch"},
        {"ev": "confirm", "at": "2026-12-26 09:04:00"}]}
    (out / "gate.json").write_text(json.dumps(gate, ensure_ascii=False), encoding="utf-8")
    body, card = codev_md.build(out)
    ok("成稿把两次改连成一条轨迹", "0.44→0.47→0.49" in body, body[:300])
    ok("成稿有「缺账的那几轮当时在干什么」", "缺账的那几轮当时在干什么" in body)
    ok("成稿有按帧号去重那一行", "按帧号去重" in body)
    ok("成稿有累计三段", "累计渲（三段）" in body)
    ok("卡片仍出得来", len(card) >= 3, card)

print("\nP108 单测：%d 通过 / %d 失败" % (OK[0], OK[1]))
sys.exit(1 if OK[1] else 0)
