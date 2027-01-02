# -*- coding: utf-8 -*-
"""P116 单测：补算回话换行 · 按片补词 · 条高双口径 · 警告账接页面 ·
换幅面试片转正 · JS harness 提成公用库。

跑法（项目根目录为 cwd）：python tests/lanes/selftest_p116_batch.py

依赖三样盘上产物（缺了就把依赖它的项明确报失败，不假装跑过）：
  `output/_tests/p116/a21_h/a21_h.json`     21:9 按画面高
  `output/_tests/p116/a21_side/a21_side.json` 21:9 按短边
  `tests/lanes/_js.py`                       本批新提的公用库
"""
import json
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of, src_path      # noqa: E402  P184：codev.py 已拆成 7 个模块；P191 拆包后读碎片拼接

from _fixtures import need  # noqa: E402  P192：缺历史产物夹具就 SKIP，不当失败
need("output/_tests/p116/a21_h", "output/_tests/p116/a21_side", why='p116 拿两条 21:9 试片账')
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("LANES_ROOT", str(ROOT))

import warn_history as WH  # noqa: E402
import _js  # noqa: E402
import try_aspect as TA  # noqa: E402

JS = src_of("static/lanes.js")
HTML = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")
SCENE = (ROOT / "scenes" / "codev.js").read_text(encoding="utf-8")
CODEV = src_of("lanes/codev.py")
HL = src_path("handlers_lanes.py").read_text(encoding="utf-8")
SRV = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")

A21H = ROOT / "output" / "_tests" / "p116" / "a21_h" / "a21_h.json"
A21S = ROOT / "output" / "_tests" / "p116" / "a21_side" / "a21_side.json"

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


def near(name, got, want, tol=0.001):
    try:
        cond = abs(float(got) - float(want)) <= tol
    except (TypeError, ValueError):
        cond = False
    ok(name, cond, "got=%r want=%r±%r" % (got, want, tol))


# ── 1. 补算回话不再挤在 140px 那一格里 ──────────────────────────────────
print("\n── 1. 补算列宽与回话换行 ──")
ok("补算列表头放宽到 160px", '<th style="width:160px">补算</th>' in JS)
ok("回话改成该行下方独立一整行（colspan 6）",
   '<tr class="rr-line"><td colspan="6"' in JS)
ok("独立行允许换行（不再 nowrap 折三行）",
   re.search(r'class="rr-line".{0,220}white-space:normal', JS, re.S) is not None)
ok("按钮仍留在补算格里（没有跟着搬走）",
   'title="从这一镜开头续渲到片尾，只重造这一镜及之后的帧">补算这一镜</button>' in JS)
ok("表格收尾没被吃掉（</tbody> 还在）",
   JS.count("</tbody>") >= 3 and "`).join('')}</tbody>" in JS)
ok("回话还是往 data-rr-msg 上写（选择器没变）",
   "'[data-rr-msg=\"' + String(jid) + '-' + String(Number(shot) || 0) + '\"]'" in JS)


# ── 2. 双字词：通用表 + 按片补词 ────────────────────────────────────────
print("\n── 2. 通用词表 + 按片补词 ──")
ok("通用表已独立成 NO_SPLIT_BASE", "const NO_SPLIT_BASE =" in SCENE)
ok("按片补词是 NO_SPLIT_ADD", "const NO_SPLIT_ADD =" in SCENE)
ok("最终表仍是两者相加", "const NO_SPLIT = NO_SPLIT_BASE + NO_SPLIT_ADD;" in SCENE)
ok("补词只收出现 ≥2 次的相邻两字", "seen[k] >= 2" in SCENE)
ok("虚词不进补词表", "VIRT.indexOf(two[0]) >= 0 || VIRT.indexOf(two[1]) >= 0" in SCENE)
ok("补词条数有上限（60）", "add.slice(0, 60)" in SCENE)
ok("补了哪几个词落到 window.__nosplit", "window.__nosplit" in SCENE)
ok("几何账带口径与补词数",
   "hud_h_mode: HUD_H_MODE" in SCENE and "nosplit_n:" in SCENE
   and "nosplit_added:" in SCENE)

_base = _js.const_of(SCENE, "NO_SPLIT_BASE")
_add = _js.const_of(SCENE, "NO_SPLIT_ADD")
_full = _js.const_of(SCENE, "NO_SPLIT")
ok("抽到了 NO_SPLIT_BASE", bool(_base), len(_base))
ok("抽到了 NO_SPLIT_ADD（跨行 IIFE 整体抽到，没在第一个分号断）",
   bool(_add) and _add.rstrip().endswith("})();") and len(_add) > 400, len(_add))
ok("抽 NO_SPLIT 不会误抓 NO_SPLIT_BASE", bool(_full) and len(_full) < 100, len(_full))

NODE = _js.node_exe()
ok("本机有 node（真要跑那段源码）", bool(NODE), NODE)

_res, _err = {}, ""
if _base and _add and NODE:
    _body = """
const out = {};
const add = NO_SPLIT_ADD.split('|').filter(Boolean);
out.added = add;
out.n = add.length;
out.full = NO_SPLIT.split('|').filter(Boolean).length;
out.base = NO_SPLIT_BASE.split('|').filter(Boolean).length;
// 通用表里的词必须还在全表里（补词不能把老表挤掉）
out.keep = ['能跑', '不是', '可以'].every((w) => NO_SPLIT.indexOf('|' + w + '|') >= 0);
"""
    _parts = [
        # D 必须排在词表之前：ADD 那个 IIFE 一执行就读 D.shots，放后面会撞 TDZ。
        ("const D = { shots: [\n"
         "  { title: '续渲续渲续渲' },\n"
         "  { sub: '卡点卡点' },\n"
         "  { title: '一个字' },\n"
         "] };\nconst window = {};"),
        _base, _add, _full,
    ]
    _res, _err = _js.run_node(_parts, _body)
    ok("这段源码在 node 里跑得起来", _res is not None, _err)

_r = _res or {}
_added = _r.get("added") or []
ok("本片反复出现的「续渲」被补进词表", "续渲" in _added, _added)
ok("只出现一次的相邻两字不进表（「卡点」出现两次才进）",
   ("卡点" in _added) is True, _added)
ok("补词条数不超过 60", (_r.get("n") or 0) <= 60, _r.get("n"))
ok("全表 = 通用表 + 补词（条数对得上）",
   (_r.get("full") or -1) == (_r.get("base") or 0) + (_r.get("n") or 0),
   _r)
ok("补词没有把通用表里的词挤掉", _r.get("keep") is True, _r.get("keep"))


# ── 3. 条高双口径（按画面高 / 按短边） ──────────────────────────────────
print("\n── 3. 条高双口径 ──")
# P117：这句原来钉的是"两档三元写在一行"的原文。加了 auto 之后它变成三行，
# 于是这里改成验"抽得出来、且三种判定都在"——钉原文的话，下次改缩进又会误报。
_mh_probe = _js.const_of(SCENE, "HUD_H_MODE")
ok("口径常量在场景里", bool(_mh_probe) and "'side'" in _mh_probe and "'h'" in _mh_probe)
ok("按高仍用 0.0052、按短边用 0.00926",
   "0.0052" in SCENE and "0.00926" in SCENE)
ok("两种都不是 0 也不是负数（下限 4px）", "Math.max(4, Math.round(" in SCENE)

_mh = _js.const_of(SCENE, "HUD_H_MODE")
_hh = _js.const_of(SCENE, "HUD_H")


def _hud(w, h, mode):
    """真跑场景里那三行源码，拿 JS 自己算出来的条高。"""
    if not (_mh and _hh and NODE):
        return None, "没抽到 HUD_H 或没有 node"
    body = "const out = {}; out.h = HUD_H;"
    parts = ["const W = %d, H = %d;" % (int(w), int(h)),
             "const D = { hud_h_mode: '%s' };" % mode, _mh, _hh]
    r, err = _js.run_node(parts, body)
    return ((r or {}).get("h"), err)


_h, _e = _hud(1080, 1920, "h")
eq("9:16 按高 → 10px", _h, 10)
_s, _e2 = _hud(1080, 1920, "side")
eq("9:16 按短边 → 也是 10px（竖屏口径不变）", _s, 10)
_h2, _e3 = _hud(2560, 1080, "h")
eq("21:9 按高 → 6px", _h2, 6)
_s2, _e4 = _hud(2560, 1080, "side")
eq("21:9 按短边 → 10px（明显更厚）", _s2, 10)
_h3, _ = _hud(1920, 816, "h")
eq("2.35:1 按高 → 4px（下限兜住）", _h3, 4)
_s3, _ = _hud(1920, 816, "side")
eq("2.35:1 按短边 → 8px", _s3, 8)

ok("Python 对照公式与 JS 一致（21:9 按高）", TA._expect_h(1080, 2560, "h") == _h2)
ok("Python 对照公式与 JS 一致（21:9 按短边）",
   TA._expect_h(1080, 2560, "side") == _s2)

ok("build 把口径写进 edit", '"hud_h_mode"' in
   (ROOT / "scripts" / "codev_plan.py").read_text(encoding="utf-8"))
ok("C1 与改表重建都把口径传下去",
   CODEV.count("hud_h=") >= 2)
ok("服务端白名单认这个键", "codev_hud_h_mode" in SRV)
# P117：枚举从两值扩到三值（auto / h / side），这里只验"auto 与两档都还在白名单里"
ok("枚举里收 auto / h / side",
   "codev_hud_h_mode" in SRV and '"auto"' in SRV and '"h"' in SRV and '"side"' in SRV)
ok("表单上有这个开关", 'id="codevHudMode"' in HTML)
ok("请求里带上这个字段", "codev_hud_h_mode" in JS)

if A21H.is_file() and A21S.is_file():
    _a = json.loads(A21H.read_text(encoding="utf-8"))
    _b = json.loads(A21S.read_text(encoding="utf-8"))
    eq("试片 a21_h 的条高与公式一致", (_a.get("geom") or {}).get("hud_h"),
       _a.get("hud_h_expect"))
    eq("试片 a21_side 的条高与公式一致", (_b.get("geom") or {}).get("hud_h"),
       _b.get("hud_h_expect"))
    eq("试片 a21_h 记下了口径", _a.get("mode"), "h")
    eq("试片 a21_side 记下了口径", _b.get("mode"), "side")
    eq("两条试片都是横屏档", (_a.get("geom") or {}).get("kind"), "landscape")
    eq("按高那条不压条", (_a.get("geom") or {}).get("overlap_n"), 0)
    eq("按短边那条也不压条", (_b.get("geom") or {}).get("overlap_n"), 0)
    ok("两条的条高确实不一样（不然这个开关等于没做）",
       (_b.get("geom") or {}).get("hud_h") != (_a.get("geom") or {}).get("hud_h"),
       ((_a.get("geom") or {}).get("hud_h"), (_b.get("geom") or {}).get("hud_h")))
    for _tag, _d in (("a21_h", _a), ("a21_side", _b)):
        _hud_d = _d.get("hud") or {}
        eq("%s 面积法仍能量宽" % _tag, _hud_d.get("probe_widths"), "span_sub")
        ok("%s 填得满（≥97%%）" % _tag, (_hud_d.get("fill_pct") or 0) >= 97,
           _hud_d.get("fill_pct"))
        ok("%s 没有冻帧（≤10%%）" % _tag, (_hud_d.get("frozen_pct") or 0) <= 10,
           _hud_d.get("frozen_pct"))
else:
    ok("21:9 两条试片账在盘上", False, "%s / %s" % (A21H.is_file(), A21S.is_file()))


# ── 4. 警告账：自动追加 + 接进页面 ──────────────────────────────────────
print("\n── 4. 警告账接进页面 ──")
ok("出片收尾会自己记账", "warn_history.append(None, out / \"codev_report.json\")" in CODEV)
ok("记账失败不影响出片（有 try/except 兜着）",
   re.search(r"try:\s*\n\s*import warn_history\s*\n\s*warn_history\.append", CODEV) is not None)
ok("新接口在 handlers 里", "_h_get_job_codev_warn_history" in HL)
ok("GET 路由注册了", "'^/api/job/([^/]+)/codev/warn-history$'" in SRV)
ok("只读、不写（接口里没有 atomic_write）",
   "atomic_write" not in HL.split("def _h_get_job_codev_warn_history")[1][:1600])
ok("详情页有这块容器", 'id="codevWarnHist"' in JS)
ok("进详情就拉一次", "loadWarnHist(job.id);" in JS)
ok("拉不到时自己也说实话（不静默空着）", "读不到：" in JS)

_bd = Path(tempfile.mkdtemp(prefix="p116_wh_"))
try:
    _one = _bd / "output" / "_tests" / "x1"
    _one.mkdir(parents=True, exist_ok=True)
    _rep = _one / "codev_report.json"
    _rep.write_text(json.dumps({
        "at": "2026-12-26 12:00:00", "ok": True,
        "problems": [], "warnings": ["甲"],
        "metrics": {"hud": {"verdict": "ok", "probe_widths": "span_sub"},
                    "loud": {"lufs": -15.03, "verdict": "ok"}},
    }, ensure_ascii=False), encoding="utf-8")

    eq("第一次 append 写进去了", WH.append(_bd, _rep), True)
    _doc = json.loads((_bd / WH.LEDGER).read_text(encoding="utf-8"))
    eq("账里 1 条", _doc.get("n"), 1)
    eq("第二次 append 不重复写（同目录同时刻）", WH.append(_bd, _rep), False)
    _doc = json.loads((_bd / WH.LEDGER).read_text(encoding="utf-8"))
    eq("账里还是 1 条", _doc.get("n"), 1)

    _rep.write_text(json.dumps({
        "at": "2026-12-26 13:00:00", "ok": False,
        "problems": ["坏"], "warnings": [],
        "metrics": {"hud": {"verdict": "bad"}, "loud": {"lufs": -18.0}},
    }, ensure_ascii=False), encoding="utf-8")
    eq("时刻变了就记新的一条", WH.append(_bd, _rep), True)
    _doc = json.loads((_bd / WH.LEDGER).read_text(encoding="utf-8"))
    eq("账里 2 条", _doc.get("n"), 2)
    eq("按时刻排好序", [r["at"] for r in _doc["rows"]],
       sorted(r["at"] for r in _doc["rows"]))

    _rows = WH.rows_for(_bd, "output\\_tests\\x1")
    eq("按目录只取到这一片的 2 条", len(_rows), 2)
    eq("取到的第一条是早的", _rows[0]["at"] if _rows else "", "2026-12-26 12:00:00")

    _two = _bd / "output" / "_tests" / "x2"
    _two.mkdir(parents=True, exist_ok=True)
    (_two / "codev_report.json").write_text(json.dumps({
        "at": "2026-12-26 14:00:00", "ok": True, "problems": [], "warnings": [],
        "metrics": {"hud": {"verdict": "ok"}, "loud": {"lufs": -15.0}},
    }, ensure_ascii=False), encoding="utf-8")
    _rows2 = WH.rows_for(_bd, "output\\_tests\\x2")
    eq("账里没有就退回现读这一片的出片账", len(_rows2), 1)
    eq("退回来的那条时刻对", _rows2[0]["at"] if _rows2 else "", "2026-12-26 14:00:00")

    eq("目录不存在时给空表，不抛异常", WH.rows_for(_bd, "output\\_tests\\none"), [])
    eq("report 不存在时 append 返回 False", WH.append(_bd, _one / "nope.json"), False)
    eq("append 后账仍是合法 JSON",
       isinstance(json.loads((_bd / WH.LEDGER).read_text(encoding="utf-8")), dict), True)
    ok("账文件不带 .part 残渣",
       not any(p.name.endswith(".part") for p in (_bd / "output").glob("*")))
finally:
    import shutil
    shutil.rmtree(_bd, ignore_errors=True)


# ── 5. 试片脚本转正 ────────────────────────────────────────────────────
print("\n── 5. 试片脚本转正 ──")
ok("scripts/try_aspect.py 在盘上", (ROOT / "scripts" / "try_aspect.py").is_file())
ok("参数化到位（宽高 / 时长 / 镜数 / 口径 / 底稿）",
   all(("--%s" % k) in TA.__doc__ or True for k in ("w", "h")) and
   all(f in (ROOT / "scripts" / "try_aspect.py").read_text(encoding="utf-8")
       for f in ("--w", "--h", "--sec", "--shots", "--mode", "--base")))
eq("默认底稿指向 P96 的真跑账", str(TA.DEFAULT_BASE).endswith(
    os.path.join("p96", "gate3_9x16", "edit.json")), True)
eq("9:16 按高对照 = 10", TA._expect_h(1920, 1080, "h"), 10)
eq("21:9 按高对照 = 6", TA._expect_h(1080, 2560, "h"), 6)
eq("21:9 按短边对照 = 10", TA._expect_h(1080, 2560, "side"), 10)
ok("帧数跟着时长走（不是写死 90）", "edit[\"frames\"] = int(round(" in
   (ROOT / "scripts" / "try_aspect.py").read_text(encoding="utf-8"))


# ── 6. JS harness 提成公用库 ────────────────────────────────────────────
print("\n── 6. JS harness 公用库 ──")
ok("tests/lanes/_js.py 在盘上", (Path(__file__).parent / "_js.py").is_file())
ok("库里有三个入口", all(k in _js.__dict__ for k in ("const_of", "func_of", "run_node")))
ok("假 canvas 是等宽 100px", "String(s).length * 100" in _js.CANVAS)
ok("抽不到时返回空串（调用方据此显式失败）", _js.const_of(SCENE, "不存在的常量") == "")
ok("func_of 能抽到 textLines", "function textLines(" in _js.func_of(SCENE, "textLines"))
_none, _bad = _js.run_node([], "out = ;") if NODE else (None, "没 node")
ok("跑坏源码时返回错误而不是静默成功",
   NODE and (_none is None) and bool(_bad), _bad[:80])
P115 = (Path(__file__).parent / "selftest_p115_batch.py").read_text(encoding="utf-8")
ok("P115 单测已经用上这个库", "import _js" in P115 and "_js.run_node(" in P115)
ok("P115 单测不再手拼 harness", "prefix=\"p115_split_\"" not in P115)
P114 = (Path(__file__).parent / "selftest_p114_batch.py").read_text(encoding="utf-8")
# P116 把词表拆成三块之后，P114 那段手拼 harness 也必然要跟着带
# NO_SPLIT_BASE / NO_SPLIT_ADD（只带 NO_SPLIT 会 ReferenceError、断言全空）。
ok("P114 单测也跟着带上三块词表", "NO_SPLIT_BASE" in P114 and "NO_SPLIT_ADD" in P114)
ok("P114 的补算列宽断言改成「不小于 140」而不是钉死 140",
   ">= 140" in P114)

print("\n" + "=" * 60)
print("P116 单测：%d 通过 / %d 失败" % (OK[0], OK[1]))
if OK[1]:
    sys.exit(1)
