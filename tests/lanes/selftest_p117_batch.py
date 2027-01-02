# -*- coding: utf-8 -*-
"""P117 单测：条高口径按画幅自动·补词可回退·时间线趋势·点开看原文·试片并排·P113 真跑。

跑法（项目根目录为 cwd）：python tests/lanes/selftest_p117_batch.py

这一批六条里有三条是"页面上一段字"，断言容易退化成"源码里有没有这句话"。
凡是能真跑的一律真跑：条高口径调真函数、补词接口喂真 ctx 与真临时目录、
试片对比喂两份真账、安全区抽源码进 node 算一遍。
"""
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of, src_path      # noqa: E402  P184：codev.py 已拆成 7 个模块；P191 拆包后读碎片拼接

from _fixtures import need  # noqa: E402  P192：缺历史产物夹具就 SKIP，不当失败
need("output/_tests/p116/a21_h", "output/_tests/p116/a21_side", why='p117 拿两条 21:9 试片账对比')
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("LANES_ROOT", str(ROOT))

import _js  # noqa: E402
import codev_plan  # noqa: E402
import handlers_lanes as H  # noqa: E402
import warn_history as WH  # noqa: E402

JS = src_of("static/lanes.js")
HTML = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")
SCENE = (ROOT / "scenes" / "codev.js").read_text(encoding="utf-8")
CODEV = src_of("lanes/codev.py")
HL = src_path("handlers_lanes.py").read_text(encoding="utf-8")
SRV = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
TRY = (ROOT / "scripts" / "try_aspect.py").read_text(encoding="utf-8")

OK = [0, 0]


def ok(name, cond, detail=""):
    if cond:
        OK[0] += 1
        print("  ok    %s" % name)
    else:
        OK[1] += 1
        print("  FAIL  %s  %s" % (name, str(detail)[:300]))


def eq(name, got, want):
    ok(name, got == want, "got=%r want=%r" % (got, want))


def near(name, got, want, tol):
    try:
        cond = abs(float(got) - float(want)) <= tol
    except (TypeError, ValueError):
        cond = False
    ok(name, cond, "got=%r want=%r±%s" % (got, want, tol))


# ── 1. 条高口径按画幅自动 ───────────────────────────────────────────────
print("\n── 1. 条高口径 auto：尺子只有一把 ──")
eq("阈值常量 2.2", codev_plan.HUD_SIDE_MIN_RATIO, 2.2)
_cases = [
    # (宽, 高, 期望口径, 说明)
    (2560, 1080, "side", "21:9 2.37 → 按短边"),
    (1920, 816, "side", "2.35:1 2.35 → 按短边"),
    (1920, 1080, "h", "16:9 1.78 → 按画面高"),
    (1440, 1080, "h", "4:3 1.33 → 按画面高"),
    (1080, 1920, "h", "9:16 0.56 → 按画面高"),
]
for _w, _h, _want, _why in _cases:
    _m, _auto = codev_plan.hud_h_mode_for(_w, _h, "auto")
    eq("%s 自动选 %s" % (_why, _want), (_m, _auto), (_want, True))
eq("显式 side 不标 auto", codev_plan.hud_h_mode_for(1920, 1080, "side"), ("side", False))
eq("显式 h 不标 auto", codev_plan.hud_h_mode_for(2560, 1080, "h"), ("h", False))
eq("空值也当 auto", codev_plan.hud_h_mode_for(2560, 1080, ""), ("side", True))
eq("乱填也当 auto", codev_plan.hud_h_mode_for(2560, 1080, "随便"), ("side", True))
# 2.2 是边界：正好 2.2 应该算过线（>= 而不是 >）
eq("正好 2.2:1 过线", codev_plan.hud_h_mode_for(2200, 1000, "auto")[0], "side")
eq("差一点不过线", codev_plan.hud_h_mode_for(2199, 1000, "auto")[0], "h")

ok("build 认 hud_h 参数", "hud_h=None" in
   (ROOT / "scripts" / "codev_plan.py").read_text(encoding="utf-8"))
ok("build 里调了这把尺子", "hud_h_mode_for(w, h, hud_h)" in CODEV or
   "hud_h_mode_for(" in (ROOT / "scripts" / "codev_plan.py").read_text(encoding="utf-8"))
ok("edit 记了 auto 与否", '"hud_h_auto"' in (ROOT / "scripts" / "codev_plan.py").read_text(encoding="utf-8"))
ok("白名单认 auto", '"auto"' in SRV and "codev_hud_h_mode" in SRV)
ok("同义词「自动」也认", "自动" in SRV)
ok("C1 默认值是 auto", '_cfg(ctx, "codev_hud_h_mode", "auto")' in CODEV)
ok("表单三个选项", HTML.count('value="auto"') >= 1 and 'id="codevHudMode"' in HTML)
ok("auto 是默认选中", 'value="auto" selected' in HTML)
ok("页面文案说清「按画幅建议」", "按画幅建议" in HTML)
ok("请求只认三种值", "codev_hud_h_mode" in JS and "side" in JS)
ok("场景留 auto 兜底", "HUD_H_MODE" in SCENE and "2.2" in SCENE)

# 场景兜底：不给 hud_h_mode 时，21:9 该自己落到 side
_hh = _js.const_of(SCENE, "HUD_H_MODE")
_hh2 = _js.const_of(SCENE, "HUD_H")
if _hh and _hh2:
    for _w, _h, _want in ((2560, 1080, "side"), (1920, 1080, "h"), (1080, 1920, "h")):
        _parts = ["const D = { hud_h_mode: 'auto' };",
                  "const W = %d, H = %d;" % (_w, _h), _hh, _hh2]
        _res, _err = _js.run_node(_parts, "const out = { m: HUD_H_MODE, h: HUD_H };")
        if _res is None:
            ok("场景兜底 %dx%d 跑得通" % (_w, _h), False, _err)
        else:
            eq("场景兜底 %dx%d → %s" % (_w, _h, _want), _res.get("m"), _want)
            ok("场景兜底 %dx%d 条高 ≥4" % (_w, _h), int(_res.get("h") or 0) >= 4, _res)
    # 旧 edit（没有这个键、也没有 auto）只能落到 h——这是兼容，不是退化：
    # C1 之前写进 edit 的就已经是解析后的 side / h，场景不该在这里再猜一遍。
    _parts = ["const D = {};", "const W = 2560, H = 1080;", _hh, _hh2]
    _res, _err = _js.run_node(_parts, "const out = { m: HUD_H_MODE };")
    eq("旧 edit 没这个键时退到 h", (_res or {}).get("m"), "h")
else:
    ok("抽得到 HUD_H_MODE / HUD_H", False, "源码形状变了")

# ── 2. 补词可回退（真跑接口）────────────────────────────────────────────
print("\n── 2. 补词可回退：写片本地名单，接口真跑一遍 ──")


class _Ctx:
    """假 ctx：handler 只用 ctx.m.group(1) 与 ctx.data。"""

    def __init__(self, jid, data):
        self.m = re.match(r"(.*)", str(jid))
        self.data = data


class _Srv:
    """假 Server：只收 handler 里那两个东西（_send_json / 全局 jobs）。"""

    def __init__(self):
        self.sent = None
        self.code = None

    def _send_json(self, obj, code=200):
        self.sent = obj
        self.code = code


_tmp = Path(tempfile.mkdtemp(prefix="p117_blk_"))
_jid = "__p117_probe__"
# 直接写内存缓存，不走 JobStore.__setitem__ —— 那个会顺手落库（SQLite + .jobs/*.json 镜像），
# 单测塞一条假任务进去就等于把测试垃圾写进真任务表（P117 现场踩到过一次）。
H.deps.jobs._cache[_jid] = {"id": _jid, "lane": "codev", "output_dir": str(_tmp)}
_fn = getattr(H.Lanes_Mixin, "_h_post_job_codev_nosplit_block", None)
ok("接口函数在", _fn is not None)


def _call(word=None, drop=None):
    srv = _Srv()
    data = {}
    if word is not None:
        data["word"] = word
    if drop is not None:
        data["drop"] = drop
    _fn(srv, _Ctx(_jid, data))
    return srv.sent, srv.code


try:
    if _fn:
        s, c = _call()
        eq("空名单先返回空", (s or {}).get("words"), [])
        eq("空 word 是 200", c, 200)

        s, c = _call("续渲")
        eq("加词成功", (s or {}).get("words"), ["续渲"])
        ok("加词标了 changed", bool((s or {}).get("changed")) is True)
        ok("回话写清「下次渲才生效」", "下次" in str((s or {}).get("note")))
        _p = _tmp / "nosplit_block.json"
        ok("名单落到片目录", _p.is_file())
        if _p.is_file():
            _doc = json.loads(_p.read_text(encoding="utf-8"))
            eq("文件里是 words 数组", _doc.get("words"), ["续渲"])
            ok("文件带时间戳", bool(_doc.get("at")))

        s, c = _call("续渲")
        ok("重复加不重复入列", (s or {}).get("words") == ["续渲"] and
           (s or {}).get("changed") is False)

        s, c = _call("这一句话肯定不止八个字")
        eq("超 8 个字报 400", c, 400)
        ok("400 里说清原因", "8" in str((s or {}).get("error")))

        s, c = _call("续渲", drop=False)
        eq("撤回后名单空", (s or {}).get("words"), [])
        ok("撤回也标 changed", bool((s or {}).get("changed")) is True)
        _doc2 = json.loads(_p.read_text(encoding="utf-8"))
        eq("撤回写进文件", _doc2.get("words"), [])

        # 上限 60：塞满再塞一个
        for _i in range(60):
            _call("词%02d" % _i)
        s, c = _call("再来一个")
        eq("第 61 个报 400", c, 400)

        s, c = _call("也算", drop=False)
        ok("不在名单里的撤回不算 changed", (s or {}).get("changed") is False)

        # 非 codev 任务
        H.deps.jobs._cache["__p117_talk__"] = {"id": "__p117_talk__", "lane": "talk",
                                          "output_dir": str(_tmp)}
        srv = _Srv()
        _fn(srv, _Ctx("__p117_talk__", {"word": "x"}))
        eq("别的支路报 400", srv.code, 400)
        H.deps.jobs._cache.pop("__p117_talk__", None)

        # 任务不存在
        srv = _Srv()
        _fn(srv, _Ctx("__p117_none__", {"word": "x"}))
        eq("任务不存在报 404", srv.code, 404)
finally:
    H.deps.jobs._cache.pop(_jid, None)
    shutil.rmtree(_tmp, ignore_errors=True)

ok("C1 把名单塞进 edit", 'edit["nosplit_block"]' in CODEV)
ok("改表重建也塞", CODEV.count('edit["nosplit_block"]') >= 2)
ok("路由注册了", "codev/nosplit-block" in SRV)
ok("场景按名单过滤补词", "BLOCK.indexOf(k) < 0" in SCENE)
ok("几何账记了屏蔽数", "nosplit_blocked_n" in SCENE)
ok("页面有「不收」按钮的接法", "dropNosplit" in JS and "nosplit-drop" in JS)
ok("按钮挂在补词那一行", 'id="nosplitBox"' in JS)
ok("导出给脚本调", "dropNosplit," in JS)

# ── 3/4. 时间线趋势 + 点开原文 ──────────────────────────────────────────
print("\n── 3·4. 警告时间线：和上一条比、能点开看原文 ──")
_rep = {"at": "2026-12-26 10:00:00", "ok": False,
        "problems": ["缺帧 3 张", "标题溢出"],
        "warnings": ["条高偏细"],
        "metrics": {"hud": {"verdict": "ok", "probe_widths": "span_sub"},
                    "loud": {"lufs": -15.03, "verdict": "ok"}}}
_row = WH._row(_rep, "output/x", "disk")
ok("账里带 problems 原文", _row.get("problems") == ["缺帧 3 张", "标题溢出"], _row)
ok("账里带 warnings 原文", _row.get("warnings") == ["条高偏细"], _row)
eq("条数照旧", (_row.get("problems_n"), _row.get("warnings_n")), (2, 1))
_big = dict(_rep, problems=["第%d条" % i for i in range(12)])
_rowb = WH._row(_big, "output/x", "disk")
eq("原文最多留 5 条", len(_rowb.get("problems") or []), 5)
eq("但条数照实算 12", _rowb.get("problems_n"), 12)
ok("页面按「只留前 5 条」说明", "原文只留前 5 条" in JS)
ok("页面写「和上一条比」的差值", "持平" in JS and "min-width:56px" in JS)
ok("页面标出「最后一次从脏转干净」", "最后一次从脏转干净" in JS)
ok("点开是 details", "<details class=\"wh-row\"" in JS)
ok("展开里画 problems", "✗ " in JS and "△ " in JS)

# ── 5. 试片脚本并排 ────────────────────────────────────────────────────
print("\n── 5. try_aspect --compare：拿真账摆表 ──")
import try_aspect  # noqa: E402

_A = ROOT / "output" / "_tests" / "p116" / "a21_h" / "a21_h.json"
_B = ROOT / "output" / "_tests" / "p116" / "a21_side" / "a21_side.json"
if _A.is_file() and _B.is_file():
    _da = json.loads(_A.read_text(encoding="utf-8"))
    _db = json.loads(_B.read_text(encoding="utf-8"))
    _txt = try_aspect.cmp_table([_da, _db])
    ok("表里有两行", "a21_h" in _txt and "a21_side" in _txt)
    ok("表里点出「口径不同」", "口径不同" in _txt)
    ok("差值带正负号", "+4.00" in _txt)
    _cells = try_aspect._cmp_cells(_da)
    eq("条高取的是账里的", _cells.get("hud_h"), 6)
    eq("填充率取的是账里的", _cells.get("fill"), 98.9)
    eq("比算对了", _cells.get("ratio"), "2.37")
else:
    ok("两份 P116 账都在", False, "缺 %s / %s" % (_A.name, _B.name))
eq("中文按两列算宽", try_aspect._pad("口径", 6), "口径  ")
eq("窄补到宽", try_aspect._pad("a", 3), "a  ")
ok("--compare 可给多次", 'action="append"' in TRY)
ok("没有 --compare-only 就不渲", "--compare-only" in TRY)
ok("默认落在 p117 目录", '_tests" / "p117"' in TRY)
# 真跑一次 compare-only（不渲）
import subprocess  # noqa: E402

if _A.is_file() and _B.is_file():
    _r = subprocess.run([sys.executable, str(ROOT / "scripts" / "try_aspect.py"),
                         "--compare-only", "--compare", str(_A), "--compare", str(_B)],
                        capture_output=True, text=True, timeout=180,
                        cwd=str(ROOT), env=dict(os.environ))
    ok("compare-only 退出 0", _r.returncode == 0, (_r.stderr or "")[:300])
    ok("compare-only 打出表", "a21_side" in (_r.stdout or ""))
    _dst = _B.parent / (_B.stem + "-compare.txt")
    ok("对比账落盘", _dst.is_file(), _dst)

# ── 6. P113 也走真跑（本文件只验它确实改了）─────────────────────────────
print("\n── 6. _js 扩到 P113 ──")
_P113 = (ROOT / "tests" / "lanes" / "selftest_p113_batch.py").read_text(encoding="utf-8")
ok("P113 引入了 _js", "import _js" in _P113)
ok("P113 抽 SAFE 真跑", 'const_of(SCENE, "SAFE")' in _P113)
ok("P113 仍断言竖屏底边 216", "216" in _P113)

print("\nP117 单测：%d 通过 / %d 失败" % (OK[0], OK[1]))
sys.exit(1 if OK[1] else 0)
