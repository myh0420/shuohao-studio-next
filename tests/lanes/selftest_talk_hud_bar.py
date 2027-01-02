# -*- coding: utf-8 -*-
#!/usr/bin/env python3
"""P54 单测：把常驻 HUD 拆成两半——进度条交给 ffmpeg，画布里只留按秒跳的时间码。

为什么这批要单测这三件事：

1. **drawbox 不能逐帧改宽度**。这是本批最贵的教训：`drawbox=w='iw*t/T'` 看着天经地义，
   实测只在 configure 时求值一次（320 宽测试片在 0.5/1/2/3s 处量到的条宽全是 320），
   而且表达式里连 `n` 都没有（报 `Unknown function in 'n/(4*30)'`）。所以必须钉住"用
   overlay 滑入"这条路，别让后来者"顺手简化"回 drawbox。
2. **滤镜串里不许出现盘符绝对路径**。`ass=` 带 `E:\\...` 被吃是历史坑，整条项目因此
   一律 cwd + 相对路径。HUD 叠层是同一类拼接，得同样钉住。
3. **两个开关必须互锁**。`talk_hud_bar=1`（画布里画条）+ `talk_max_copy=-1`（不限长）
   这个组合会把 P52 冻进度条的 bug 原样带回来，所以 `_hud_cfg()` 必须把 -1 压回 0.2s。

逐条钉住：
  - 滤镜串结构：3 段、色号/尺寸/时长/表达式都对、末尾 `format=yuv420p[vout]`
  - 没有 min()（逗号是 filtergraph 分隔符）、没有盘符路径、没有 drawbox 动态宽度
  - bar_width_at 与 core.js 的 `W*clamp(t/total,0,1)` 同口径（含端点与越界）
  - _hud_cfg 的四种组合 + 坏值兜底
  - JS / 渲染器 / T5 / 脚注 四处接线都在

直接跑：python tests/lanes/selftest_talk_hud_bar.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of, src_path    # noqa: E402  P185：talk.py 已拆成 9 个模块；P191 拆包后读碎片拼接
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "scripts"))
# talk.py 在 webapp/lanes 下，但它自己的 import 走 PYTHONPATH；这里只要找到 talk 这个模块
sys.path.insert(0, str(ROOT / "webapp" / "lanes"))

import hud_overlay as HO              # noqa: E402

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


class FakeCtx:
    def __init__(self, **cfg):
        self.cfg = cfg


# ── ① 样式与色号 ───────────────────────────────────────────────────────
# 先把"模块放对地方"钉住：服务进程的 PYTHONPATH 只有 scripts 与 webapp，不包含
# webapp/lanes。第一次接线时把 hud_overlay.py 放在了 webapp/lanes 下，结果 T5 里
# `import hud_overlay` 直接 ModuleNotFoundError——而且被"叠不上就降级"的兜底吞成一条
# warning，成片整整少了一条进度线，账面还是绿的。这条单测就是那次踩坑的钉子。
check("叠层模块在 scripts/ 下（服务的 PYTHONPATH 只含 scripts 与 webapp）",
      Path(HO.__file__).resolve().parent.name == "scripts", HO.__file__)
check("样式表路径能从 scripts/ 解析到 webapp/lanes/styles_talk.json",
      HO._STYLE_PATH.is_file(), str(HO._STYLE_PATH))

st = HO.style_of("mystery-dossier")
check("取到悬疑档案的强调色", st.get("accent") == "#c9a227", str(st.get("accent")))
check("取到悬疑档案的底线色", st.get("rule") == "#2a303a", str(st.get("rule")))
check("不认识的样式名退回 mystery-dossier",
      HO.style_of("no-such-style").get("accent") == "#c9a227")
check("样式表读不到时返回空字典不抛异常",
      HO.style_of("mystery-dossier", path=ROOT / "no_such.json") in ({}, st))
check("#rrggbb → 0xrrggbb", HO._hex("#c9a227", "0x000000") == "0xc9a227")
check("大写十六进制也转（大小写统一，滤镜串才好比对）",
      HO._hex("#C9A227", "0x000000") == "0xc9a227")
check("已经是 0x 前缀就只补低位", HO._hex("0xc9a227", "0x000000") == "0xc9a227")
check("颜色名原样给（red 之类）", HO._hex("red", "0x000000") == "red")
check("空值用默认", HO._hex("", "0x2a303a") == "0x2a303a")
check("None 用默认", HO._hex(None, "0x2a303a") == "0x2a303a")

# ── ② 滤镜串结构 ───────────────────────────────────────────────────────
fc = HO.bar_graph(1920, 1080, 8.4, st, base="fps=30,ass=final/E01.ass")
segs = fc.split(";")
check("滤镜串是三段（造条 / 铺底线+口径 / 滑入）", len(segs) == 3, fc)
check("第一段是等宽强调色长条（1920x4，30fps，活到 8.4s）",
      segs[0] == "color=c=0xc9a227:s=1920x4:r=30:d=8.400[hudbar]", segs[0])
check("第二段带上游口径（fps=30 + 字幕）",
      segs[1].startswith("[0:v]fps=30,ass=final/E01.ass,drawbox="), segs[1])
check("底线用 rule 色 + 0.85 透明度 + 贴底 4px",
      "y=ih-4:w=iw:h=4:color=0x2a303a@0.85:t=fill" in segs[1], segs[1])
check("底线是静态整条（w=iw，不是动态宽度）", "w=iw" in segs[1])
check("第三段用 overlay 滑入，不用 drawbox 改宽度",
      "[hudbg][hudbar]overlay=" in segs[2] and "drawbox" not in segs[2], segs[2])
check("滑入表达式按 t/8.400 推（t=0 全在画外）",
      "x='-w+w*t/8.400'" in segs[2], segs[2])
check("贴底叠（y=H-4）", "y=H-4" in segs[2])
check("末帧结束就停（eof_action=pass）", "eof_action=pass" in segs[2])
check("最后转 yuv420p 并给固定输出标签", segs[2].endswith("format=yuv420p[vout]"), segs[2])
check("不用 min()（逗号会被 filtergraph 当分隔符）", "min(" not in fc)
check("没有盘符绝对路径", ":\\" not in fc and ":/" not in fc, fc)
check("没有 \\\\ 转义残留", "\\\\" not in fc)
check("标签就那几个（hudbar×2 / hudbg×2 / 0:v / vout，共 6 对方括号）",
      fc.count("[") == 6 and fc.count("[hudbar]") == 2 and "[vout]" in fc
      and "[0:v]" in fc, fc)
check("竖屏也按帧宽造条（1080 宽；P56 起条高按帧高 0.0035 得 7px）",
      "s=1080x7" in HO.bar_graph(1080, 1920, 8.4, st, base="fps=30"))
check("无字幕时口径不带多余逗号",
      "[0:v]fps=30,drawbox=" in HO.bar_graph(1920, 1080, 8.4, st, base="fps=30"))
check("换样式换色号（编辑半调 accent=#c0392b）",
      "c=0xc0392b" in HO.bar_graph(1920, 1080, 8.4, HO.style_of("editorial-halftone"),
                                   base="fps=30"))
for bad, why in (((1920, 1080, 0), "total=0"), ((1920, 1080, -1), "total<0"),
                 ((0, 1080, 8.4), "width=0")):
    try:
        HO.bar_graph(*bad, st, base="fps=30")
        check("坏参数要报错（%s）" % why, False)
    except ValueError:
        check("坏参数要报错（%s）" % why, True)
    except Exception as e:
        check("坏参数要报错（%s）" % why, False, repr(e))

# ── ③ 条宽口径（必须和 core.js 的 W*clamp(t/total,0,1) 一致）────────────
check("t=0 → 0px", HO.bar_width_at(0, 1920, 8.4) == 0)
check("t=total/2 → 一半（960px）", HO.bar_width_at(4.2, 1920, 8.4) == 960)
check("t=total → 满宽（1920px）", HO.bar_width_at(8.4, 1920, 8.4) == 1920)
check("t 越界不超满宽", HO.bar_width_at(99, 1920, 8.4) == 1920)
check("t 为负不倒退", HO.bar_width_at(-1, 1920, 8.4) == 0)
check("每帧步长 ≈ 7.6px（1920/(8.4*30)）",
      abs(HO.bar_width_at(1 / 30.0, 1920, 8.4) - 8) <= 1)
check("坏参数返回 0 而不是抛异常", HO.bar_width_at("x", 1920, 8.4) == 0)
check("note() 说清 4px 和总时长", "4px" in HO.note(8.4) and "8.4" in HO.note(8.4))

# ── ④ 两个开关互锁 ─────────────────────────────────────────────────────
import talk as T                      # noqa: E402

hb, mc, bh, wn = T._hud_cfg(FakeCtx())
check("默认：进度条交给合成（hud_bar=False）", hb is False)
check("默认：连复制不限长（-1）", mc == -1)
check("默认：没有告警", wn == "")

hb, mc, bh, wn = T._hud_cfg(FakeCtx(talk_hud_bar=1))
check("画布里画条时 hud_bar=True", hb is True)
check("画布里画条时把 -1 压回 0（0.2s 自动上限）", mc == 0)
check("互锁要留一句 warning", "0.2s" in wn and "冻住" in wn, wn)

hb, mc, bh, wn = T._hud_cfg(FakeCtx(talk_hud_bar=1, talk_max_copy=6))
check("画布里画条 + 显式上限 6：原样保留", (hb, mc, wn) == (True, 6, ""))
check("条高跟着帧高走（默认 16:9 → 4px）", bh == 4)
check("竖屏 9:16 → 7px", T._hud_cfg(FakeCtx(aspect_ratio="9:16"))[2] == 7)
check("talk_bar_h=6 钉死 6px", T._hud_cfg(FakeCtx(talk_bar_h=6))[2] == 6)

hb, mc, bh, _ = T._hud_cfg(FakeCtx(talk_hud_bar=0, talk_max_copy=6))
check("合成画条 + 显式上限 6：原样保留", (hb, mc) == (False, 6))

hb, mc, bh, _ = T._hud_cfg(FakeCtx(talk_hud_bar=0, talk_max_copy=0))
check("合成画条 + 0（自动 0.2s）：原样保留", (hb, mc) == (False, 0))

check("字符串 'False' 也当关", T._hud_cfg(FakeCtx(talk_hud_bar="False"))[0] is False)
check("字符串 '1' 当开", T._hud_cfg(FakeCtx(talk_hud_bar="1"))[0] is True)
check("坏值 talk_max_copy='abc' 兜底成 -1",
      T._hud_cfg(FakeCtx(talk_max_copy="abc"))[1] == -1)
check("_hud_cfg 不写 ctx.cfg（只读）",
      (lambda c: (T._hud_cfg(c), c.cfg)[1])(FakeCtx(talk_hud_bar=0)).get("talk_hud_bar") == 0)

# ── ⑤ 接线：JS / 渲染器 / T5 / 脚注 ─────────────────────────────────────
js = _src("scripts/scene_render_pw.js")
check("JS 有整秒边界开关 --hud-second", 'arg("hud-second"' in js)
check("JS 有 secForces 计数", "secForces" in js)
check("JS 的复制条件里带上整秒边界", "!secChanged" in js)
check("JS 上报 sec_forces", "sec_forces: secForces" in js)

core = _src("scenes/core.js")
check("core.js 有 HUD_BAR 开关", "const HUD_BAR = D.hud_bar !== false;" in core)
check("core.js 的进度条被 HUD_BAR 包住（P56 起高度走 HUD_BAR_H）",
      "if (HUD_BAR) {" in core and "ctx.fillRect(0, H - HUD_BAR_H, W, HUD_BAR_H);" in core)
check("core.js 仍画时间码（只摘进度条，不摘整块 HUD）", "tc(t)" in core)

th = _src("scripts/talk_render_html.py")
check("build_data 收 hud_bar", "def build_data(plan, voice, style, size, fps, hud_bar=True, hud_bar_h=0" in th)
check("data 里带 hud_bar", '"hud_bar": bool(hud_bar),' in th)
check("frames.json 记 hud_bar", '"hud_bar": bool(hud_bar),' in th)
check("render() 收 hud_bar", "hud_bar: bool = True, hud_second: bool = True" in th)
check("render() 收 hud_second", "hud_second: bool = True" in th)
check("传 --hud-second 给 JS", '"--hud-second"' in th)
check("main 有 --hud-bar", 'ap.add_argument("--hud-bar", default="1"' in th)
check("timing.json 写 sec_forces", '"sec_forces"' in th)
check("timing.json 写 hud_bar", '"hud_bar": _hud_bar' in th)

tk = src_of("lanes/talk.py")
check("talk.py 有 _hud_cfg", "def _hud_cfg(ctx):" in tk)
check("talk.py 传 --hud-bar", '"--hud-bar"' in tk)
check("talk.py 默认 talk_hud_bar=0", '_cfg(ctx, "talk_hud_bar", 0)' in tk)
check("talk.py 默认 talk_max_copy=-1", '_cfg(ctx, "talk_max_copy", -1)' in tk)
check("T5 只在 hud_bar=False 时叠层", 'meta.get("hud_bar") is False' in tk)
check("T5 走 filter_complex（overlay 挂不进 -vf）", '"-filter_complex", _fc' in tk)
check("T5 显式 map [vout] 与 1:a", '"-map", "[vout]", "-map", "1:a"' in tk)
check("T5 帧宽以 frames.json 的 size 为准", 'meta.get("size") or [_w, _h]' in tk)
check("t4 账里带 sec_forces", '"sec_forces", "hud_bar"' in tk)

# ── ⑥ 脚注真拼一遍 ─────────────────────────────────────────────────────
import handlers_lanes as HL           # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="p54note_"))
(TMP / "frames").mkdir(parents=True)


def _write_t4(child):
    (TMP / "frames" / "t4.json").write_text(json.dumps(
        {"mode": "html", "probe_ms": 1500.0, "probe_cached": True,
         "wall_ms": 13000.0, "child": child}, ensure_ascii=False), encoding="utf-8")


CHILD = {"channel": "html", "import_ms": 195.3, "work_ms": 13068.5, "frames": 253,
         "per_frame_ms": 40.4, "loop_ms": 10220, "launch_ms": 1692,
         "rendered": 69, "copied": 184, "reuse_on": True,
         "draw_ms": 396, "thumb_ms": 1757, "shot_ms": 4800,
         "thumb_per_ms": 6.94, "shot_per_ms": 69.6, "shot_cdp": False,
         "thumb_px": 576, "max_copy": -1, "capped": 0,
         "sec_forces": 1, "hud_bar": False}
_write_t4(dict(CHILD))
note = HL._t4_note({"output_dir": str(TMP)})
check("脚注写「连复制不限长」", "连复制不限长" in note, note)
check("脚注写「底部进度条交给合成画」", "底部进度条交给合成画" in note, note)
check("脚注写整秒边界强制渲的帧数", "整秒边界强制真渲 1 帧" in note, note)
check("脚注同时提到画布里的时间码（说明为什么能不限长）",
      "画布里只剩按秒跳的时间码" in note, note)

_write_t4(dict(CHILD, hud_bar=True, sec_forces=None, max_copy=6, capped=22))
note2 = HL._t4_note({"output_dir": str(TMP)})
check("画布里画条时脚注不提「交给合成画」", "底部进度条交给合成画" not in note2, note2)
check("画布里画条时脚注仍写连复制上限", "连复制上限 6 帧" in note2, note2)

# 老账（P54 之前的 t4.json 没有 hud_bar 字段）：不能崩，也不能编一句"交给合成"
_write_t4({"channel": "html", "import_ms": 180.0, "work_ms": 9000.0, "frames": 253,
           "per_frame_ms": 60.0, "loop_ms": 9000, "launch_ms": 2000,
           "rendered": 253, "copied": 0, "reuse_on": False})
note3 = HL._t4_note({"output_dir": str(TMP)})
check("老账没 hud_bar 字段也不崩", "每帧 60ms" in note3, note3)
check("老账不编「进度条交给合成画」", "底部进度条交给合成画" not in note3, note3)

print()
if FAILS:
    print("FAILED %d / %d" % (len(FAILS), CHECKS[0]))
    for f in FAILS:
        print("  - %s" % f)
    sys.exit(1)
print("ALL PASS (%d checks)" % CHECKS[0])


