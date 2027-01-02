# -*- coding: utf-8 -*-
#!/usr/bin/env python3
"""P56 单测：T6 加一条「进度条真的在动」的硬指标 + 条高按帧高自适应。

为什么这批要单测这四件事：

1. **画面上没有指标 = 账面全绿**。P52/P53/P54 三批的问题全在画面里（条冻 4s、撞上限
   22 次、整条没叠上去），而 T6 原来的三项硬指标（字幕像素 / 音画偏差 / 静音占比）一个
   都没红。这条新指标必须能"复现四种命运"：正解 8px 跳、无条、冻 4s 末端跳 447px、
   上限 6 帧跳 54px——四条历史成片就是夹具。
2. **量法必须能落到 1px**。`crop + scale=1:1 + signalstats.YAVG` 只有 8bit 量化，一条
   4px 条每帧只涨 0.46 个亮度级，好片会被算成"冻了 56%"（P54 实测）。所以钉住
   rawvideo + numpy 逐列阈值的做法，别让后来者"顺手简化"回 YAVG。
3. **条高不能写死 4px**。4px 在 1080 高里占 0.37%，在 1920 高里只占 0.21%——竖屏被平台
   二次编码一抹就没了。0.0035×H 让横屏仍是 4px（老片口径不变）、竖屏变 7px，而且
   画布/叠层/渲染器三处必须用同一个数。
4. **单元判定要能单独打**。`judge_hud()` 是纯函数：给一组数就能验门槛，不必真跑 ffmpeg。

逐条钉住：
  - bar_height 的四种帧高 + 坏值兜底；bar_graph 的条高/三段结构/无盘符
  - core.js 的 HUD_BAR_H（两处 fillRect 都在用，`H - 4` 已消失）
  - 渲染器 --hud-bar-h → data → frames.json 的接线；talk.py 的 _hud_cfg 四元组与钉死值
  - judge_hud 的 ok/no_bar/jump/frozen/error/倒退/抽稀 七种输入
  - 四条夹具成片实测（8px / 无条 / 447px+80% / 54px+65%）
  - run_checks 端到端：好片 ok=True、坏片 ok=False 且 problems 里点名"进度条"

直接跑：python tests/lanes/selftest_talk_hud_motion.py
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of, src_path    # noqa: E402  P185：talk.py 已拆成 9 个模块；P191 拆包后读碎片拼接

from _fixtures import need  # noqa: E402  P192：缺历史产物夹具就 SKIP，不当失败
need("output/_tests/p47/talkp54c", "output/_tests/p47/talkp54a", "output/_tests/p47/talkp52e", "output/_tests/p47/talkp53a", why='talk_hud_motion 拿四个 talk 试片')
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "webapp" / "lanes"))

import hud_overlay as HO              # noqa: E402
import check_talk as CT               # noqa: E402

FAILS = []
CHECKS = [0]


def check(name, cond, detail=""):
    CHECKS[0] += 1
    if cond:
        print("  ok   %s" % name)
    else:
        print("  FAIL %s  %s" % (name, detail))
        FAILS.append(name)


def _src(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


FIX = ROOT / "output" / "_tests" / "p47"
STYLE = {"rule": "#2a303a", "accent": "#c9a227"}


class FakeCtx:
    def __init__(self, **cfg):
        self.cfg = cfg


# ── ① 条高公式 ─────────────────────────────────────────────────────────
print("[1] 条高按帧高取比例（横屏仍是 4px，竖屏不再是一根发丝）")
check("1080 高 → 4px（横屏口径与 P54 完全一致）", HO.bar_height(1080) == 4,
      HO.bar_height(1080))
check("1920 高 → 7px（竖屏）", HO.bar_height(1920) == 7, HO.bar_height(1920))
check("1440 高 → 5px", HO.bar_height(1440) == 5, HO.bar_height(1440))
check("720 高 → 落回下限 4px", HO.bar_height(720) == 4, HO.bar_height(720))
check("0/None/坏值 → 下限 4px",
      HO.bar_height(0) == 4 and HO.bar_height(None) == 4 and HO.bar_height("x") == 4)
check("比例可覆盖（0.01×1080 = 11px）", HO.bar_height(1080, ratio=0.01) == 11,
      HO.bar_height(1080, ratio=0.01))
check("下限可覆盖（lo=6 时 1080 也给 6px）", HO.bar_height(1080, lo=6) == 6)

# ── ② 叠层串 ───────────────────────────────────────────────────────────
print("[2] bar_graph 按条高生成，结构不变")
fc7 = HO.bar_graph(1920, 1920, 8.436, STYLE, bar_h=7)
fc4 = HO.bar_graph(1920, 1080, 8.436, STYLE)
check("条带尺寸用 7px", "s=1920x7:r=30" in fc7, fc7[:120])
check("底线 drawbox 用 7px", "drawbox=x=0:y=ih-7:w=iw:h=7" in fc7)
check("overlay 落点也 7px", "y=H-7:" in fc7)
check("1920 高不传条高 → 自动 7px", "s=1920x7:r=30" in fc7 and "y=H-7:" in fc7)
check("1080 高不传条高 → 自动 4px", "s=1920x4:r=30" in fc4 and "y=ih-4:w=iw:h=4" in fc4)
check("三段结构（条 / 底线 / overlay）", fc7.count(";") == 2, fc7.count(";"))
check("末尾仍是 format=yuv420p[vout]", fc7.rstrip().endswith("format=yuv420p[vout]"))
check("串里不出现盘符路径", not any(t in fc7 for t in ("E:", "C:", ":\\")))
check("没有 min()（逗号是 filtergraph 分隔符）", "min(" not in fc7)
check("note() 带帧高时说 7px", "7px" in HO.note(8.436, height=1920), HO.note(8.436, height=1920))
check("note() 不带帧高时按 4px 写（老口径）", "4px" in HO.note(8.436))

# ── ③ core.js ─────────────────────────────────────────────────────────
print("[3] 画布侧用同一个 HUD_BAR_H")
core = _src("scenes/core.js")
check("定义了 HUD_BAR_H", "const HUD_BAR_H =" in core)
check("按帧高 0.0035 推（与 hud_overlay 同公式）", "H * 0.0035" in core)
check("底线用 HUD_BAR_H", "ctx.fillRect(0, H - HUD_BAR_H, W, HUD_BAR_H)" in core)
check("进度条用 HUD_BAR_H", "clamp(t / Math.max(0.1, D.total), 0, 1), HUD_BAR_H)" in core)
check("画布里不再有写死的 `H - 4`", "H - 4" not in core)

# ── ④ 渲染器 / talk.py 接线 ────────────────────────────────────────────
print("[4] 条高从配置一路传到画布与叠层")
rh_src = _src("scripts/talk_render_html.py")
check("渲染器有 --hud-bar-h", '"--hud-bar-h"' in rh_src)
check("build_data 收 hud_bar_h", "def build_data(plan, voice, style, size, fps, hud_bar=True, hud_bar_h=0" in rh_src)
check("data 里落 hud_bar_h", '"hud_bar_h": int(hud_bar_h or 0)' in rh_src)
check("frames.json 落 hud_bar_h", '"hud_bar_h": int(data.get("hud_bar_h") or 0)' in rh_src)

import talk_render_html as RH         # noqa: E402

plan = {"total_sec": 8.0, "shots": [{"id": "s1", "board": "claim-board",
                                     "from_sentence": 1, "to_sentence": 1,
                                     "in": 0.0, "out": 8.0, "dur": 8.0}]}
voice = {"sentences": [{"i": 1, "text": "第一句。"}], "title": "t"}
d7 = RH.build_data(plan, voice, STYLE, (1080, 1920), 30, hud_bar=False, hud_bar_h=7)
check("build_data 把 7 带进 data", d7.get("hud_bar_h") == 7, d7.get("hud_bar_h"))
d0 = RH.build_data(plan, voice, STYLE, (1080, 1920), 30, hud_bar=False)
check("不传条高时 data 里是 0（= 让画布自己算）", d0.get("hud_bar_h") == 0)

talk = src_of("lanes/talk.py")
check("talk.py 有 _hud_bar_h()", "def _hud_bar_h(ctx, height=None):" in talk)
check("talk_bar_h 可钉死，0 = 自动", 'int(_cfg(ctx, "talk_bar_h", 0) or 0)' in talk)
check("_hud_cfg 返回四元组", "return hb, mc, _hud_bar_h(ctx), note" in talk)
check("T4 把条高传给渲染器", '"--hud-bar-h", str(_bh)' in talk)
check("T5 读 frames.json 的 hud_bar_h（老片兜底按帧高推）",
      'int(meta.get("hud_bar_h") or 0) or _hud.bar_height(int(_sz[1]))' in talk)
check("T5 把条高交给 bar_graph", "bar_h=_bh)" in talk)

import talk as TK                     # noqa: E402

c_auto_vert = FakeCtx(aspect_ratio="9:16")
c_auto_land = FakeCtx(aspect_ratio="16:9")
c_pin = FakeCtx(aspect_ratio="9:16", talk_bar_h=6)
c_pin0 = FakeCtx(aspect_ratio="9:16", talk_bar_h=0)
check("9:16 自动 → 7px", TK._hud_bar_h(c_auto_vert) == 7, TK._hud_bar_h(c_auto_vert))
check("16:9 自动 → 4px", TK._hud_bar_h(c_auto_land) == 4)
check("talk_bar_h=6 钉死 6px", TK._hud_bar_h(c_pin) == 6)
check("talk_bar_h=0 等于自动", TK._hud_bar_h(c_pin0) == 7)
check("_hud_cfg 四元组（默认 0/不限长/竖屏 7px）",
      TK._hud_cfg(c_auto_vert) == (False, -1, 7, ""), TK._hud_cfg(c_auto_vert))
check("_hud_cfg 互锁仍在（画布画条 + 不限长 → 压回 0.2s）",
      TK._hud_cfg(FakeCtx(talk_hud_bar=1, aspect_ratio="9:16"))[1] == 0)

ht = src_path("handlers_lanes.py").read_text(encoding="utf-8")  # P191：原单文件已拆 21 碎片
check("T4 行多了机器可读的 data（capped/sec_forces 不进列表行）",
      "def _t4_data(job):" in ht and 'r["data"] = extra' in ht)
check("_t4_data 抽这六个数",
      all(('"%s"' % k) in ht for k in ("max_copy", "capped", "sec_forces", "copied")))

# ── ⑤ judge_hud（纯函数）──────────────────────────────────────────────
print("[5] judge_hud 七种输入")
okm = {"verdict": "ok", "max_jump_px": 8, "max_jump_steps": 1.05, "frozen_pct": 0.0,
       "frozen": 0, "series": 253, "stride": 1, "step_px": 7.59, "fps": 30, "samples": 253}
check("正解 → 无 problem", CT.judge_hud(okm) == ([], []), CT.judge_hud(okm))
nb = {"verdict": "no_bar", "contrast": 5.0, "width_max": 0, "width_px": 1920}
p, _ = CT.judge_hud(nb)
check("没条 → problem 点名「没有进度条」", len(p) == 1 and "没有进度条" in p[0], p)
jp = dict(okm, verdict="jump", max_jump_px=447, max_jump_steps=58.9)
p, _ = CT.judge_hud(jp)
check("跳 58.9 步 → problem 报跳变", len(p) == 1 and "跳变 447px" in p[0], p)
fz = dict(okm, verdict="frozen", frozen_pct=79.8, frozen=201, series=253)
p, _ = CT.judge_hud(fz)
check("冻 79.8% → problem 报冻帧", len(p) == 1 and "冻帧 80%" in p[0], p)
both = dict(jp, frozen_pct=64.7, frozen=163, series=253)
p, _ = CT.judge_hud(both)
check("跳变与冻帧同时超标 → 两条都报（不因为先命中一个就漏报）",
      len(p) == 2 and "跳变" in p[0] and "冻帧" in p[1], p)
check("探针跑不起来 → 只 warn 不判死", CT.judge_hud({"error": "没有 numpy"}) == ([], ["底部进度条检测没跑成：没有 numpy"]))
bk = dict(okm, back_steps=3)
p, w = CT.judge_hud(bk)
check("有倒退 → warn（复用/拼接把时间轴拉回去）", p == [] and "倒退" in w[0], w)
sd = dict(okm, stride=4, step_px=0.8, max_jump_steps=2.0)
p, w = CT.judge_hud(sd)
check("长片抽稀 → warn 说明按几帧判一次", p == [] and "每 4 帧抽一次" in w[0], w)
check("空输入不炸", CT.judge_hud({}) == ([], []))

# ── ⑥ 四条夹具成片实测 ─────────────────────────────────────────────────
print("[6] 四条历史成片：正解 / 无条 / 冻 4s / 撞上限")
EV = {"talkp54c": 8.436, "talkp54a": 8.436, "talkp52e": 8.436, "talkp53a": 8.436}
got = {}
for jid in EV:
    mp4 = FIX / jid / "final" / "E01.mp4"
    if not mp4.is_file():
        check("夹具存在 %s" % jid, False, str(mp4))
        continue
    got[jid] = CT.probe_hud_motion(mp4, total=EV[jid], w=1920)

m = got.get("talkp54c") or {}
check("talkp54c（P54 正解）→ ok", m.get("verdict") == "ok", m.get("verdict"))
check("talkp54c 最大跳变 8px ≈ 1.1 步（P54 取证 8px）",
      m.get("max_jump_px") == 8 and 1.0 <= (m.get("max_jump_steps") or 0) <= 1.2,
      (m.get("max_jump_px"), m.get("max_jump_steps")))
check("talkp54c 冻帧 0%（P54 取证 0/252）", m.get("frozen") == 0 and m.get("frozen_pct") == 0.0)
check("talkp54c 条宽收到末帧 ~1912px", (m.get("width_last") or 0) >= 1900, m.get("width_last"))
check("talkp54c step_px ≈ 7.59（1920/(8.436×30)）",
      abs((m.get("step_px") or 0) - 7.59) < 0.02, m.get("step_px"))

m = got.get("talkp54a") or {}
p, _ = CT.judge_hud(m)
check("talkp54a（P54 事故：条没叠上）→ no_bar", m.get("verdict") == "no_bar", m.get("verdict"))
check("talkp54a 判死并点名没条", len(p) == 1 and "没有进度条" in p[0], p)
check("talkp54a 亮度极差只有个位数（真没画条）", (m.get("contrast") or 99) < 12, m.get("contrast"))

m = got.get("talkp52e") or {}
check("talkp52e（条冻 4s）→ jump", m.get("verdict") == "jump", m.get("verdict"))
check("talkp52e 最大跳变 447px（P54 取证 448/447）",
      440 <= (m.get("max_jump_px") or 0) <= 455, m.get("max_jump_px"))
check("talkp52e 折合 58~59 帧步长", 55 <= (m.get("max_jump_steps") or 0) <= 62,
      m.get("max_jump_steps"))
check("talkp52e 冻帧 ~72%（P74 起按窗口净位移数，不再是逐帧差分）",
      68 <= (m.get("frozen_pct") or 0) <= 78, m.get("frozen_pct"))

m = got.get("talkp53a") or {}
check("talkp53a（上限 6 帧）→ jump", m.get("verdict") == "jump", m.get("verdict"))
check("talkp53a 最大跳变 54px（P53 实测 54px）",
      48 <= (m.get("max_jump_px") or 0) <= 60, m.get("max_jump_px"))
check("talkp53a 折合 7 帧步长", 6.0 <= (m.get("max_jump_steps") or 0) <= 8.0,
      m.get("max_jump_steps"))
check("talkp53a 冻帧 ~39%（P74 起按窗口净位移数，3 个采样点一窗）",
      34 <= (m.get("frozen_pct") or 0) <= 45, m.get("frozen_pct"))

# ── ⑦ 端到端 run_checks ───────────────────────────────────────────────
print("[7] run_checks 端到端（指标进 metrics、坏片 problems 里点名）")
if (FIX / "talkp54c" / "voice.json").is_file():
    rep = CT.run_checks(FIX / "talkp54c", pixel=True, quiet=True)
    mm = (rep.get("metrics") or {}).get("hud") or {}
    check("好片 metrics 里有 hud", mm.get("verdict") == "ok", mm.get("verdict"))
    check("好片 ok=True（新指标不误杀）", rep.get("ok") is True, rep.get("problems"))
    txt = CT.fmt_report(rep)
    check("fmt_report 打出一行进度条", "进度条" in txt and "帧步长" in txt, txt[-200:])
else:
    check("talkp54c 有 voice.json（端到端前置）", False)

if (FIX / "talkp52e" / "voice.json").is_file():
    rep = CT.run_checks(FIX / "talkp52e", pixel=True, quiet=True)
    probs = rep.get("problems") or []
    hit = [x for x in probs if "进度条" in x]
    check("冻住的片子 ok=False", rep.get("ok") is False)
    check("problems 里点名进度条", bool(hit), probs)
    check("同一片也报了冻帧", any("冻帧" in x for x in probs), probs)
else:
    check("talkp52e 有 voice.json（端到端前置）", False)

# ── ⑧ 阈值与摆放 ───────────────────────────────────────────────────────
print("[8] 阈值集中、检查点摆在正确位置")
check("HUD_JUMP_STEPS = 3.0（用户给的硬指标）", CT.HUD_JUMP_STEPS == 3.0)
check("HUD_FROZEN_MAX = 10%（用户给的硬指标）", abs(CT.HUD_FROZEN_MAX - 0.10) < 1e-9)
check("HUD_BAR_H = 4（探针只取底部 4 行）", CT.HUD_BAR_H == 4)
check("长片按帧数封顶抽（1920 宽 20MB 量级）", CT.HUD_FRAMES_MAX == 3000)
cs = _src("scripts/check_talk.py")
check("run_checks 里 ⑤ 是进度条、⑥ 才是语速",
      cs.index("# ⑤ 底部进度条") < cs.index("# ⑥ 语速"))
check("探针不再跟 pixel 绑死（P73 拆出 hud 开关）",
      'if media and hud and media.get("w"):' in cs
      and 'elif not pixel:\n        metrics["hud"] = {"skipped": True}' not in cs)
check("--no-hud 才跳过，且写明原因",
      '"--no-hud"' in cs and '"why": "--no-hud"' in cs)
check("run_checks 收 hud 参数", "pixel=True, quiet=False, hud=True" in cs)

print()
print("=" * 60)
if FAILS:
    print("失败 %d / %d 项：" % (len(FAILS), CHECKS[0]))
    for f in FAILS:
        print("  - " + f)
    sys.exit(1)
print("全部通过：%d 项" % CHECKS[0])
