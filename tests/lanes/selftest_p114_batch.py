# -*- coding: utf-8 -*-
"""P114 单测：判冻口径转强（面积法量宽 + 条加高）· 补算回话归位 · 标题孤字断排
· 渲染参数 shot→ext · 补算跑完自动刷 · 响度偏低 1 LU 的真因与修正。

跑法（项目根目录为 cwd）：python tests/lanes/selftest_p114_batch.py

依赖两样真机产物：
  `output/_tests/p96/gate3_9x16/final/E01.mp4`（465 帧 1080×1920，条 10px）
  `output/_tests/p114/orphan/frames/00045.jpg`（孤字试片的第 45 帧）
缺了就把依赖它的项明确报失败，不假装跑过。
"""
import inspect
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of, src_path      # noqa: E402  P184：codev.py 已拆成 7 个模块；P191 拆包后读碎片拼接

from _fixtures import need  # noqa: E402  P192：缺历史产物夹具就 SKIP，不当失败
need("output/_tests/p96/gate3_9x16", "output/_tests/p114/orphan", why='p114 拿成片与孤字帧')
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "webapp"))
os.environ.setdefault("LANES_ROOT", str(ROOT))

import check_talk  # noqa: E402
import codev_render as cr  # noqa: E402
import handlers_lanes as H  # noqa: E402

JS = src_of("static/lanes.js")
HTML = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")
CT = (ROOT / "scripts" / "check_talk.py").read_text(encoding="utf-8")
SCENE = (ROOT / "scenes" / "codev.js").read_text(encoding="utf-8")
CODEV = src_of("lanes/codev.py")
HL = src_path("handlers_lanes.py").read_text(encoding="utf-8")
SRV = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")

OUT = ROOT / "output" / "_tests" / "p96" / "gate3_9x16"
MP4 = OUT / "final" / "E01.mp4"
HAS_MP4 = MP4.is_file()
SHOT45 = ROOT / "output" / "_tests" / "p114" / "orphan" / "frames" / "00045.jpg"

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


def near(name, got, want, tol):
    try:
        cond = abs(float(got) - float(want)) <= tol
    except (TypeError, ValueError):
        cond = False
    ok(name, cond, "got=%r want=%r±%r" % (got, want, tol))


# ── 1. 面积法量宽：把边缘过渡折成小数 ──────────────────────────────────
print("\n── 1. 面积法量宽（_hud_span_widths_sub） ──")
try:
    import numpy as np
    HAS_NP = True
except Exception:
    HAS_NP = False

if HAS_NP:
    # 造一条"每帧变宽"的带子：宽 3/60/120/150，右端各留一列半覆盖（亮度 110）。
    # 一条 200 宽的画布、条从第 10 列起；条内 200、底色 20。
    W2, H2, N2 = 200, 4, 5
    img = np.full((N2, H2, W2), 20, dtype=np.uint8)
    for i, wd in enumerate([0, 3, 60, 120, 150]):
        if wd:
            img[i, :, 10:10 + wd] = 200
            img[i, :, 10 + wd] = 110
    ws, bg, hi, thr = check_talk._hud_span_widths_sub(img.tobytes(), W2, H2, 10)
    eq("算出每帧一个宽度", len(ws), N2)
    near("底色取到 20", bg, 20.0, 0.6)
    near("条色取到 200（条内固定段，不被背景拉低）", hi, 200.0, 0.6)
    near("条宽 0 的那帧给 0", ws[0], 0.0, 0.05)
    near("条宽 3 + 半列 → 3.5（小数，不是 3 也不是 4）", ws[1], 3.5, 0.12)
    near("条宽 60 + 半列 → 60.5", ws[2], 60.5, 0.12)
    near("条宽 150 + 半列 → 150.5", ws[4], 150.5, 0.12)
    near("两帧之间差 57px（60.5 − 3.5，半列也算进去）", ws[2] - ws[1], 57.0, 0.12)
    # 空白画布不该崩，且要老实说"量不出来"（返回空序列，不是拿 0 冒充）
    _blank = check_talk._hud_span_widths_sub(bytes(W2 * H2 * 2), W2, H2, 0)
    ok("整幅同色时返回空（没法量）", isinstance(_blank, tuple) and len(_blank[0]) == 0, _blank)
    _oob = check_talk._hud_span_widths_sub(img.tobytes(), W2, H2, 9999)
    ok("左端给越界也不崩（返回空，不硬凑宽度）",
       isinstance(_oob, tuple) and len(_oob[0]) == 0, "len=%r" % (len(_oob[0]) if _oob else -1))
else:
    for _ in ("算出每帧一个宽度", "底色取到 20", "条色取到 200（条内固定段，不被背景拉低）"):
        ok(_ + "（没 numpy）", False, "没有 numpy")

ok("面积法的等效量化台阶是 0.2px", float(check_talk.HUD_SUB_QUANT) == 0.2)
ok("负增量容限有上限（超过就退回整数尺子）",
   float(check_talk.HUD_SUB_NEG_MAX) == 0.02)

# ── 2. 真机上：尺子换成面积法、窗口缩回 2、口径提示消失 ────────────────
print("\n── 2. 真机判据：窗口 2 帧、无「口径偏弱」 ──")
print("  真机成片：%s" % ("在" if HAS_MP4 else "缺（依赖它的项会失败）"))
M = {}
if HAS_MP4:
    M = check_talk.probe_hud_motion(MP4, total=15.5, w=1080, h=1920,
                                   bar_zone=check_talk.HUD_ZONE_RATIO)
    eq("走的是面积法", M.get("probe_widths"), "span_sub")
    near("量化台阶报 0.2px", M.get("quant_px"), 0.2, 0.001)
    eq("判冻窗口缩回 2 帧（P113 是 3）", M.get("freeze_window"), 2)
    near("冻帧阈值 = 半个窗口的理论位移", M.get("frozen_thr_px"), 1.93, 0.06)
    eq("冻帧 0 个", M.get("frozen"), 0)
    ok("逐帧比的点够多", int(M.get("frozen_cmp") or 0) > 400, M.get("frozen_cmp"))
    near("末帧基本铺满", M.get("fill_pct"), 100.0, 1.0)
    near("推进率 1.0", M.get("rate_ratio"), 1.0, 0.02)
    ok("最大跳变 ≤ 3 帧步长", float(M.get("max_jump_steps") or 9) <= 3.0,
       M.get("max_jump_steps"))
    ok("跳变像素只留两位小数（不把浮点精度漏到页面）",
       len(str(M.get("max_jump_px")).split(".")[-1]) <= 2, M.get("max_jump_px"))
    p2, w2 = check_talk.judge_hud(M)
    ok("没有「判冻口径偏弱」（P113 那条警告已消）",
       not any("口径偏弱" in x for x in w2), w2)
    eq("也没别的毛病", p2, [])
    ok("没有退回整数尺子的说明", not M.get("sub_note"), M.get("sub_note"))

    # 老路必须不变：不传 h/bar_zone，条不贴底 → 仍判 no_bar
    M0 = check_talk.probe_hud_motion(MP4, total=15.5, w=1080)
    eq("不传定位时仍走「从第 0 列量」", M0.get("probe_widths"), "from_zero")
    eq("不传定位时仍判没有条（老结论不动）", M0.get("verdict"), "no_bar")
else:
    for _ in ("走的是面积法", "量化台阶报 0.2px", "判冻窗口缩回 2 帧（P113 是 3）",
              "冻帧 0 个", "末帧基本铺满", "没有「判冻口径偏弱」（P113 那条警告已消）"):
        ok(_ + "（缺成片）", False, "没有 E01.mp4")

# ── 3. 判语：口径偏弱只在"尺子真粗"时才报 ────────────────────────────
print("\n── 3. judge_hud 的「口径偏弱」条件 ──")
_base = {"contrast": 90.0, "width_max": 890, "bar_full_px": 896, "verdict": "ok",
         "step_px": 1.93, "quant_px": 0.2, "freeze_window": 2, "frozen_pct": 0.0,
         "frozen": 0, "frozen_cmp": 463, "max_jump_steps": 1.0, "max_jump_px": 2.0,
         "fill_pct": 99.8, "rate_ratio": 1.0, "samples": 465, "fps": 30.0,
         "stride": 1, "series": 465, "back_steps": 0}
_, w_a = check_talk.judge_hud(dict(_base))
ok("细尺子（quant 0.2 / 窗口 2）不报口径弱", not any("口径偏弱" in x for x in w_a), w_a)
_coarse = dict(_base, quant_px=2.0, freeze_window=3)
_, w_b = check_talk.judge_hud(_coarse)
ok("粗尺子（quant 2 / 窗口 3）照报（P113 老行为守住）",
   any("口径偏弱" in x for x in w_b), w_b)
ok("口径提示里写出占比与窗口",
   any("占台阶" in x and "窗口" in x for x in w_b), w_b)
_big = dict(_base, step_px=5.0, quant_px=2.0, freeze_window=3)
_, w_c = check_talk.judge_hud(_big)
ok("台阶本来就够大时不报（不是「台阶小」就一律报）",
   not any("口径偏弱" in x for x in w_c), w_c)

# ── 4. 条加高：一个数说了算 ────────────────────────────────────────────
print("\n── 4. 条高 7→10px，且只有一个来源 ──")
ok("提成常量 HUD_H", "const HUD_H =" in SCENE)
ok("按短边 0.0052 算（1920 → 10）", "0.0052" in SCENE)
ok("下限 4px", re.search(r"const HUD_H = Math\.max\(4,", SCENE) is not None)
ok("画条用它", "const bh = HUD_H;" in SCENE)
ok("几何账也用它（不再各写一个 0.0035）", "hud_h: HUD_H" in SCENE)
ok("旧公式不再被使用（只在注释里留了一句来历）", "H * 0.0035)" not in SCENE)
if HAS_MP4:
    _fj = json.loads((OUT / "frames" / "frames.json").read_text(encoding="utf-8"))
    _g = ((_fj.get("codev") or {}).get("static") or {}).get("geom") or {}
    eq("帧账里的条高是 10", _g.get("hud_h"), 10)
    eq("条顶位置没被条高带动", _g.get("hud_y"), 1716)
    eq("内容底边仍在条上方", _g.get("content_bottom"), 1704)
    eq("没有内容压条", _g.get("overlap_n"), 0)

# ── 5. 标题孤字：末行不许只剩一个字 ────────────────────────────────────
print("\n── 5. 孤字断排（真跑 scenes/codev.js 里的 textLines） ──")
_m = re.search(r"function textLines\(text, font, maxW\) \{[\s\S]*?\n  \}\n", SCENE)
ok("从场景里抽到了 textLines", _m is not None)
# P115 起折行还会查一张「双字词表」（防把词劈成两行），抽源码跑的时候得把它一起带上，
# 否则那段函数在 node 里会因为没有 NO_SPLIT 直接抛错、所有断行断言一起变空。
# P116 起词表拆成 NO_SPLIT_BASE + NO_SPLIT_ADD（后者是个扫本片文字的函数），
# 三块都要带；那个函数一执行就读 D.shots 并往 window 上挂东西，D 与 window 也得给，
# 而且必须排在词表之前——放后面会撞暂时性死区。
# 坑：只带 NO_SPLIT 那一行，node 报的是 "NO_SPLIT_BASE is not defined"，
# 断言全空、看起来像"没有失败"，这是这几批反复踩到的那一个。
_ns = re.search(r"const NO_SPLIT = [\s\S]*?;\n", SCENE)
ok("从场景里抽到了词表 NO_SPLIT", _ns is not None)


def _const(name):
    m = re.search(r"const " + name + r" = [\s\S]*?;\n", SCENE)
    return m.group(0) if m else ""


_base = _const("NO_SPLIT_BASE")
_add = re.search(r"const NO_SPLIT_ADD = \(function \(\) \{[\s\S]*?\}\)\(\);\n", SCENE)
_add = _add.group(0) if _add else ""
ok("抽到了 NO_SPLIT_BASE", bool(_base))
ok("抽到了 NO_SPLIT_ADD（跨行 IIFE 整体抽到）",
   bool(_add) and _add.rstrip().endswith("})();"), len(_add))
NODE = shutil.which("node")
ok("本机有 node（真要跑那段源码）", bool(NODE), NODE)
if _m and _ns and _base and _add and NODE:
    _src = _m.group(0)
    _harness = """
const D = { shots: [] };
const window = {};
const NO_HEAD = '，。、；：！？）」』”’,.!?;:)]}…';
const NO_TAIL = '（「『“‘《([{';
%s
%s
%s
const g = { font: '', measureText(s) { return { width: String(s).length * 100 }; } };
%s
const out = {};
out.orphan = textLines('表写坏了也能', 'x', 500);
out.fits = textLines('表写坏了', 'x', 500);
out.two = textLines('表写', 'x', 100);
out.punc = textLines('表写坏了，能跑', 'x', 500);
console.log(JSON.stringify(out));
""" % (_base, _add, _ns.group(0), _src)
    _tmpd = tempfile.mkdtemp(prefix="p114_orphan_")
    try:
        _f = Path(_tmpd) / "t.js"
        _f.write_text(_harness, encoding="utf-8")
        _r = subprocess.run([NODE, str(_f)], capture_output=True, text=True, timeout=60)
        _res = json.loads((_r.stdout or "{}").strip().splitlines()[-1]) if _r.stdout.strip() else {}
        ok("这段源码在 node 里跑得起来", bool(_res),
           ("" if _res else (_r.stderr or "").strip()[:200]))
    finally:
        shutil.rmtree(_tmpd, ignore_errors=True)
    _orphan = _res.get("orphan") or []
    eq("6 个字挤 5 格：变成两行", len(_orphan), 2)
    eq("末行不再是孤字（2 个字）", len(_orphan[-1]) if _orphan else 0, 2)
    eq("整句一个字都没丢", "".join(_orphan), "表写坏了也能")
    eq("上一行还剩 4 个字", _orphan[0] if _orphan else "", "表写坏了")
    _fits = _res.get("fits") or []
    ok("放得下的句子不被动（一行）", len(_fits) == 1, _fits)
    _two = _res.get("two") or []
    eq("每行只放得下 1 个字时不挪（挪了会长出 2 字行）", _two, ["表", "写"])
    _punc = _res.get("punc") or []
    ok("标点不顶行首的规矩没被破坏",
       all(not (ln[:1] in '，。、；：！？' and i) for i, ln in enumerate(_punc)), _punc)
    ok("真实试片帧在盘上（孤字那镜的第 45 帧）", SHOT45.is_file(), str(SHOT45))
else:
    for _ in ("6 个字挤 5 格：变成两行", "末行不再是孤字（2 个字）", "整句一个字都没丢"):
        ok(_ + "（跑不了 node）", False, "")

# ── 6. 渲染参数 shot → ext（兼容旧名） ─────────────────────────────────
print("\n── 6. render() 的帧扩展名参数改名 ──")
_sig = inspect.signature(cr.render)
ok("签名里有 ext", "ext" in _sig.parameters)
eq("ext 的默认值是 jpg", _sig.parameters["ext"].default, "jpg")
ok("签名里留着 shot（兼容旧调用）", "shot" in _sig.parameters)
eq("旧的 shot 默认 None（不写就不覆盖）", _sig.parameters["shot"].default, None)
ok("函数体里真的会用它覆盖 ext", "if shot is not None" in inspect.getsource(cr.render))
ok("返回的扩展名按 ext 判", '"png" if ext == "png"' in inspect.getsource(cr.render))
ok("C4 调用点改成 ext=", "max_copy=max_copy, ext=shot" in CODEV)
ok("补算调用点改成 ext=", "max_copy=6,\n                    ext=str(edit.get(\"ext\") or \"jpg\")" in HL)
ok("子进程 CLI 仍然是 --shot（那是逐帧器的参数，不是这个）",
   '"--shot", ext' in inspect.getsource(cr.render))

# ── 7. 补算回话挂到自己那行 + 跑完自动刷 ──────────────────────────────
print("\n── 7. 补算：回话归位、跑完自己刷 ──")
ok("补算单元格有回话槽", 'data-rr-msg=' in JS)
ok("回话优先写行内", "_rrSlot" in JS and "_rrSay" in JS)
ok("行内找不到才退回顶上那行", "const el = $('probeAliveAt');" in JS)
ok("不再往详情末尾 append 提示条", "body.appendChild(tip)" not in JS)
ok("受理后开始盯着", "watchRerender(jid, sn)" in JS)
# P115 把"每 3 秒探一次、40 次封顶"换成了分段退避 + 到顶给「继续探」，
# 这两项随之改成新契约：节奏还在，但不写死成 3 秒、也不再封在 40 次。
ok("轮询还在（探的节奏有出处）", "RR_GAPS" in JS and "RR_PER" in JS)
ok("不再写死 3 秒一次、40 次封顶", "i < 40" not in JS and "setTimeout(res, 3000)" not in JS)
ok("跑完自动重开详情", "await openDetail(jid)" in JS)
ok("窄口子路由注册了", "codev/rerender" in SRV)
ok("handler 是类方法", hasattr(H.Lanes_Mixin, "_h_get_job_codev_rerender"))
ok("没有记录时回 none 而不是 404", '"status": "none"' in HL)
# P116：列宽从 140 → 160，且回话搬出格子、改成该行下方独立一行（colspan 6）。
# 这里只断言"还够宽"这件事本身：小于 140 就是回退。
_rr_th = re.search(r'<th style="width:(\d+)px">补算</th>', JS)
ok("补算列加宽了（回话要放得下）",
   bool(_rr_th) and int(_rr_th.group(1)) >= 140,
   _rr_th.group(1) if _rr_th else "没找到表头")

# ── 8. 响度：真因是 RMS ≠ LUFS，修法是"改和量共用一个目标" ────────────
print("\n── 8. 响度目标与合格区间分开 ──")
_psig = inspect.signature(check_talk.probe_loudness)
ok("probe_loudness 能单独给合格下限", "lo" in _psig.parameters)
ok("也能单独给上限", "hi" in _psig.parameters)
if HAS_MP4:
    _L = check_talk.probe_loudness(MP4, target=-15.0, lo=-16.0, hi=-12.0)
    eq("合格区间固定在 −16…−12（不随目标漂）", _L.get("range"), [-16.0, -12.0])
    near("目标仍是 −15", _L.get("target"), -15.0, 0.01)
    ok("落在区间内就判 ok", _L.get("verdict") == "ok", _L)
    ok("读数在区间里", -16.0 <= float(_L.get("lufs") or -99) <= -12.0, _L.get("lufs"))
    _L2 = check_talk.probe_loudness(MP4, target=-11.0, lo=-16.0, hi=-12.0)
    eq("目标挪到 −11 也不动合格区间", _L2.get("range"), [-16.0, -12.0])
    _L3 = check_talk.probe_loudness(MP4, target=-15.0, lo=-12.0, hi=-16.0)
    eq("上下限传反了当没传（回落到 ±2）", _L3.get("range"), [-17.0, -13.0])
else:
    for _ in ("合格区间固定在 −16…−12（不随目标漂）", "落在区间内就判 ok"):
        ok(_ + "（缺成片）", False, "没有 E01.mp4")
ok("合成时按目标拉 loudnorm", "loudnorm=I=%.1f:TP=-1.5:LRA=11" in CODEV)
ok("量的时候用同一个目标", "target=(_lufs or -14.0)" in CODEV)
ok("量完偏了就当场回正（只动音频，画面 copy）",
   '"-c:v", "copy", "-af", "volume=%.2fdB"' in CODEV)
ok("回正有削波保护（不顶过 −1.5 dBTP）", "-1.5 - float(_tp0)" in CODEV)
ok("回正有幅度上限（一次不超过 4 dB）", "_delta = min(_delta, 4.0)" in CODEV)
ok("回正的账落进报告", '"loud_fix"' in CODEV)
ok("目标响度成了可配的键", '"codev_loud_target"' in SRV)
ok("配置夹取区间留在 −30…0", '"codev_loud_target": (-30.0, 0.0)' in SRV)
ok("表单里有这个输入框", 'id="codevLoudTarget"' in HTML)
ok("提交时带上（0 不会被默认值吞掉）",
   "String(el.value).trim() === ''" in JS and "codev_loud_target" in JS)

_fj = OUT / "codev_report.json"
if _fj.is_file():
    _rep = json.loads(_fj.read_text(encoding="utf-8"))
    _ld = ((_rep.get("metrics") or {}).get("loud") or {})
    ok("报告里有响度", bool(_ld), _ld)
    ok("报告里的合格区间是 −16…−12", _ld.get("range") == [-16.0, -12.0], _ld.get("range"))
    ok("报告里没留「偏轻」警告",
       not any("偏轻" in x for x in (_rep.get("warnings") or [])), _rep.get("warnings"))

# ── 9. 页面接线 ───────────────────────────────────────────────────────
print("\n── 9. 页面与接口 ──")
ok("详情写明用了面积法", "面积法" in JS)
ok("详情按 span 前缀判断（span_int 也算）", "indexOf('span') === 0" in JS)
ok("条高单位仍写 px", "hud.bar_h" in JS)
ok("报告里把 sub_note 带出来", '"sub_note"' in CODEV)
ok("sub_note 只进 warnings 不进 problems", '_hw = list(_hw or []) + [_hm["sub_note"]]' in CODEV)

print("\nP114 单测：%d 通过 / %d 失败" % (OK[0], OK[1]))
sys.exit(1 if OK[1] else 0)
