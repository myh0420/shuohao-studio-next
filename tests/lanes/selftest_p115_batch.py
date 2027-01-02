# -*- coding: utf-8 -*-
"""P115 单测：响度偏高就压 · 补算轮询退避 · 列表尺子微标 · 换幅面条高 ·
双字词不被折行劈开 · 警告历史逐批记账。

跑法（项目根目录为 cwd）：python tests/lanes/selftest_p115_batch.py

依赖两样真机产物（缺了就把依赖它的项明确报失败，不假装跑过）：
  `output/_tests/p115/4x3/frames/00045.jpg`（1440×1080 试片）
  `.tmp/p115_aspect.json`（两条试片的几何与逐帧账）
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
need("output/_tests/p115/4x3", why='p115 拿 4:3 试片帧')
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("LANES_ROOT", str(ROOT))

import warn_history as WH  # noqa: E402
import _js  # noqa: E402  P116：抽源码 + 跑 node 的公用库（原先是本文件里手拼的）

JS = src_of("static/lanes.js")
HTML = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")
SCENE = (ROOT / "scenes" / "codev.js").read_text(encoding="utf-8")
CODEV = src_of("lanes/codev.py")
HL = src_path("handlers_lanes.py").read_text(encoding="utf-8")

ASPECT = ROOT / ".tmp" / "p115_aspect.json"
SHOT43 = ROOT / "output" / "_tests" / "p115" / "4x3" / "frames" / "00045.jpg"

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


# ── 1. 响度：偏高就压（对称路径） ────────────────────────────────────────
print("\n── 1. 响度偏高就压 ──")
ok("代码里分了上下两个方向", '_dir = "down"' in CODEV and '_dir = "up"' in CODEV)
ok("压的方向有 −3 dB 上限", 'max(_delta, -3.0)' in CODEV)
ok("补的方向仍有 +4 dB 上限", 'min(_delta, 4.0)' in CODEV)
ok("回压时不再夹 dBTP（压完峰只会更低）",
   '_delta = max(_delta, -3.0)' in CODEV and CODEV.count('-1.5 - float(_tp0)') == 1)
ok("账上写清方向与压了多少", '"dir": _dir' in CODEV and '"press_db"' in CODEV)
ok("日志会说「回压」而不只是「回正」",
   '"C6 响度" + ("回正" if _dir == "up" else "回压")' in CODEV)


def _plan(now, target=-15.0, tp=None):
    """把 codev.py 里那段算术原样复刻一遍，验它算出来的增量对不对。"""
    delta = target - now
    d = "up"
    if delta >= 0:
        if tp is not None:
            delta = min(delta, -1.5 - float(tp))
        delta = min(delta, 4.0)
    else:
        d = "down"
        delta = max(delta, -3.0)
    return delta, d


near("偏高 2 LU → 压 2 dB", _plan(-13.0)[0], -2.0, 1e-9)
eq("偏高 2 LU → 方向是 down", _plan(-13.0)[1], "down")
near("偏高 6 LU → 只压 3 dB（不硬按）", _plan(-9.0)[0], -3.0, 1e-9)
near("偏低 2 LU → 补 2 dB", _plan(-17.0)[0], 2.0, 1e-9)
eq("偏低 2 LU → 方向是 up", _plan(-17.0)[1], "up")
near("偏低 6 LU → 只补 4 dB", _plan(-21.0)[0], 4.0, 1e-9)
near("补的时候被 dBTP 卡住（峰 −2.0 只允许再抬 0.5）",
     _plan(-17.0, tp=-2.0)[0], 0.5, 1e-9)
near("压的时候不受 dBTP 约束", _plan(-13.0, tp=-0.5)[0], -2.0, 1e-9)

# ── 2. 补算轮询：分段退避 + 继续探 ───────────────────────────────────────
print("\n── 2. 补算轮询不再两分钟就下结论 ──")
ok("有分段退避表", "RR_GAPS = [3, 5, 10, 20]" in JS)
ok("每一档探 6 次", "RR_PER = 6" in JS)
ok("watchRerender 收轮次参数（继续探能接着探）",
   "async function watchRerender(jid, shot, round)" in JS)
ok("给出「继续探」按钮", "继续探" in JS)
ok("按钮带自己的记号，别和「回主站」那种 ghost 混在一起",
   'data-rr-more' in JS and "ghost rr-more" in JS)
ok("继续探再点会把轮次 +1 交回去", "watchRerender(jid, shot, round + 1)" in JS)
# 旧文案是 `⏳ 探了两分钟还没跑完。…`；新文案是「第 N 轮已等 M 秒还没跑完，它仍在后台跑」，
# 所以只钉旧句子的开头，别把新句子一起误伤。
ok("不再写「⏳ 探了两分钟…」这种替人下的结论", "⏳ 探了两分钟" not in JS)
ok("退避总量够长（≥ 3 分钟）", (3 + 5 + 10 + 20) * 6 >= 180,
   "%d 秒" % ((3 + 5 + 10 + 20) * 6))

# ── 3. 列表行的尺子微标 ─────────────────────────────────────────────────
print("\n── 3. 尺子微标 ──")
ok("后端把尺子名字吐到列表", 'out["hud_ruler"] = _pw' in HL)
ok("后端把不能量时的说明也带上", 'out["hud_ruler_note"]' in HL)
ok("行上挂了 ruler 标记", "bits.push('ruler:'" in JS)
ok("渲染成圆点", 'class="ruler-dot' in JS)
ok("退回整数尺子时是空心圈", "hollow" in JS and ".ruler-dot.hollow" in HTML)
ok("鼠标停上去说清是哪把尺子",
   "面积法：条右端的过渡像素按覆盖率折成小数" in JS and "退回了整数尺子" in JS)

# ── 4. 换幅面：条高与版面 ───────────────────────────────────────────────
print("\n── 4. 换幅面条高（4:3 与 2.35:1） ──")


def hud_h_of(h):
    return max(4, round(h * 0.0052))


eq("1920 高 → 10px", hud_h_of(1920), 10)
eq("1080 高 → 6px", hud_h_of(1080), 6)
eq("816 高 → 4px（下限兜住）", hud_h_of(816), 4)
eq("720 高 → 4px（下限兜住）", hud_h_of(720), 4)
eq("360 高 → 仍给 4px（不给出 2px 的细条）", hud_h_of(360), 4)
ok("场景里就是这个公式",
   # P116：条高改成双口径，按画面高那一路的系数仍是 0.0052，只是外面多了一层
   # "按高还是按短边"的三元。"按高"这一侧必须还留着这两个数，否则 P115 量的
   # 4:3 / 2.35:1 那两张图跟现在的代码对不上。
   "0.0052" in SCENE and "0.00926" in SCENE
   and "Math.max(4, Math.round(" in SCENE
   and "HUD_H_MODE === 'side' ? Math.min(W, H) : H" in SCENE)

if ASPECT.is_file():
    _a = json.loads(ASPECT.read_text(encoding="utf-8"))
    for tag, w, h in (("4x3", 1440, 1080), ("wide235", 1920, 816)):
        d = _a.get(tag) or {}
        g = d.get("geom") or {}
        hud = d.get("hud") or {}
        eq("%s 的条高与公式一致" % tag, g.get("hud_h"), hud_h_of(h))
        eq("%s 是横屏档" % tag, g.get("kind"), "landscape")
        ok("%s 条顶在内容底边之下（不压条）" % tag,
           (g.get("hud_y") or 0) > (g.get("content_bottom") or 0),
           "hud_y=%r content_bottom=%r" % (g.get("hud_y"), g.get("content_bottom")))
        eq("%s 压条 0 次" % tag, g.get("overlap_n"), 0)
        eq("%s 面积法在这幅面上仍能量" % tag, hud.get("probe_widths"), "span_sub")
        ok("%s 填得满（≥97%%）" % tag, (hud.get("fill_pct") or 0) >= 97,
           hud.get("fill_pct"))
    ok("4:3 试片的第 45 帧在盘上", SHOT43.is_file(), str(SHOT43))
else:
    ok("两条试片的账在盘上", False, str(ASPECT))

# ── 5. 双字词不被折行劈开（真跑 scenes/codev.js 里的 textLines） ────────
print("\n── 5. 双字词不被折行劈开 ──")
# P116：抽源码与跑 node 的部分改用 tests/lanes/_js.py。
# 原先这里手拼 harness，漏带一个模块级常量就会整段 ReferenceError、断言全空，
# 而输出看着像"没有失败"——这是 P113–P115 三批都踩过一遍的坑。
_jsSrc = _js.func_of(SCENE, "textLines")
_nsSrc = _js.const_of(SCENE, "NO_SPLIT")
ok("从场景里抽到了 textLines", bool(_jsSrc))
ok("从场景里抽到了词表 NO_SPLIT", bool(_nsSrc))
ok("词表里收了「能跑」这类真词", "|能跑|" in SCENE)
ok("词表用竖线包起来，避免误配（「不是」不会命中「不就是」）",
   "indexOf('|' + tail + ch + '|')" in SCENE)

NODE = _js.node_exe()
ok("本机有 node（真要跑那段源码）", bool(NODE), NODE)

_res, _err = {}, ""
if _jsSrc and _nsSrc and NODE:
    _body = """
const out = {};
// 每行 3 个字（maxW=300）。'的表能跑' 这一折本来会把「能跑」劈成两行。
out.split = textLines('的表能跑', 'x', 300);
// 反例：'能不能' 不是词表里的词，'能' 起行是正常的，别乱带。
out.fine = textLines('这一步能不能过', 'x', 300);
// 虚词不误伤：'也' 单独起行在中文里完全正常（每行 2 字，'也' 正好落在行首）。
out.wei = textLines('我不知道也能理解', 'x', 200);
// 每行只放得下 1 个字时不硬带（带了也放不下）。
out.tight = textLines('能跑', 'x', 100);
"""
    # P116 把词表拆成 BASE + 按片补词 ADD，两张都要带上；ADD 是个 IIFE，
    # 会扫 `D.shots` 并往 `window.__nosplit` 上挂东西，所以 D 与 window 也得给。
    _parts = [
        # D / window 必须排在词表之前：ADD 那个 IIFE 一执行就读 D.shots，
        # 把 const D 放在后面会撞 TDZ（"Cannot access 'D' before initialization"）。
        "const D = { shots: [] };\nconst window = {};",
        _js.const_of(SCENE, "NO_HEAD"),
        _js.const_of(SCENE, "NO_TAIL"),
        _js.const_of(SCENE, "NO_SPLIT_BASE"),
        _js.const_of(SCENE, "NO_SPLIT_ADD"),
        _js.const_of(SCENE, "NO_SPLIT"),
        _jsSrc,
    ]
    _res, _err = _js.run_node(_parts, _body)
    ok("这段源码在 node 里跑得起来", _res is not None, _err)

_sp = (_res or {}).get("split") or []
eq("「能跑」被劈开时：断成两行", len(_sp), 2)
eq("「能跑」整块落在第二行", _sp[-1] if _sp else "", "能跑")
eq("上一行剩两个字（没被带成孤字）", _sp[0] if _sp else "", "的表")
eq("整句一个字都没丢", "".join(_sp), "的表能跑")

_fn = (_res or {}).get("fine") or []
eq("不是词的「能」照旧起行，不硬带", "".join(_fn), "这一步能不能过")
ok("「能」起行这件事本身被允许（词表没把它当词尾）",
   any(ln.startswith("能") for ln in _fn[1:]) or len(_fn) <= 2, _fn)

_wv = (_res or {}).get("wei") or []
ok("「也」可以单独起行（虚词不是断词）",
   any(ln.startswith("也") for ln in _wv[1:]) or len(_wv) <= 2, _wv)
eq("虚词那段也没丢字", "".join(_wv), "我不知道也能理解")

_tg = (_res or {}).get("tight") or []
eq("每行只放得下 1 个字时老实分行", _tg, ["能", "跑"])

# ── 6. 警告历史逐批记账 ─────────────────────────────────────────────────
print("\n── 6. 警告历史 ──")
ok("脚本在盘上", (ROOT / "scripts" / "warn_history.py").is_file())
_rows = WH.collect(ROOT)
ok("扫到出片账（≥1 条）", len(_rows) >= 1, len(_rows))
ok("每条都带时刻与条数",
   all(("at" in r and "problems_n" in r and "warnings_n" in r) for r in _rows))
ok("按时刻排好序", [r["at"] for r in _rows] == sorted(r["at"] for r in _rows))
ok("能说人话总结", bool(WH.summary(_rows)), WH.summary(_rows)[:60])

_tmp = ROOT / ".tmp" / "p115_wh_probe.json"
_tmp.write_text(json.dumps({
    "before": {"at": "2026-12-26 10:00:00", "ok": True,
               "problems": [], "warnings": ["甲", "乙", "丙"],
               "metrics": {"hud": {"verdict": "ok"}, "loud": {"lufs": -17.06}}},
    "after": {"at": "2026-12-26 11:00:00", "ok": True,
              "problems": [], "warnings": [],
              "metrics": {"hud": {"verdict": "ok", "probe_widths": "span_sub"},
                          "loud": {"lufs": -15.03, "verdict": "ok"}}},
}, ensure_ascii=False), encoding="utf-8")
_r2 = WH.collect(ROOT, [("探针", str(_tmp))])
_ext = [r for r in _r2 if r["src"] == "extra"]
eq("一次性跑的两段都并进来了", len(_ext), 2)
eq("改前那段记下 3 条提醒", _ext[0]["warnings_n"] if _ext else -1, 3)
eq("改后那段是 0 条", _ext[1]["warnings_n"] if len(_ext) > 1 else -1, 0)
ok("并进来的行标了来源，不冒充盘上出片",
   all(r["src"] == "extra" for r in _ext))
try:
    _tmp.unlink()
except OSError:
    pass

print("\n" + "=" * 60)
print("P115 单测：%d 通过 / %d 失败" % (OK[0], OK[1]))
if OK[1]:
    sys.exit(1)
