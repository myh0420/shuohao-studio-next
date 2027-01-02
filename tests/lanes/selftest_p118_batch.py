# -*- coding: utf-8 -*-
"""P118 单测：不收后顺手补算·时间线往回翻·条高 auto 两条真机·并排看画面·名单跨片抄·P112 真跑。

跑法（项目根目录为 cwd，需要 node；并排图那一项会真调 ffmpeg 取一帧）：
    python tests/lanes/selftest_p118_batch.py

这一批六条里有四条是"页面上一段字 + 一个按钮"，最容易写成源码断言。
凡是能真跑的都真跑：名单接口喂真 ctx 与真临时目录、时间线账用临时 root 现造现读、
页面那块抽进 node 用假 DOM 真渲染一遍、并排图真取帧真落 PNG。
"""
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _src import src_of, src_path  # noqa: E402  P191：读碎片拼接

from _fixtures import need  # noqa: E402  P192：缺历史产物夹具就 SKIP，不当失败
need("output/_tests/p96/gate3_9x16", why='p118 拿成片量裁切')
os.environ.setdefault("LANES_ROOT", str(ROOT))

import _js  # noqa: E402
import codev_render as cr  # noqa: E402
import handlers_lanes as H  # noqa: E402
import try_aspect as TA  # noqa: E402
import warn_history as WH  # noqa: E402

JS = src_of("static/lanes.js")
HL = src_path("handlers_lanes.py").read_text(encoding="utf-8")
TRY = (ROOT / "scripts" / "try_aspect.py").read_text(encoding="utf-8")
P112 = (ROOT / "tests" / "lanes" / "selftest_p112_batch.py").read_text(encoding="utf-8")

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


class _Ctx:
    """假 ctx：handler 只用 ctx.m.group(1) 与 ctx.data。"""

    def __init__(self, jid, data=None):
        self.m = re.match(r"(.*)", str(jid))
        self.data = data if data is not None else {}


class _Srv:
    def __init__(self):
        self.sent = None
        self.code = None

    def _send_json(self, obj, code=200):
        self.sent = obj
        self.code = code


# ── 1. 点「不收」之后顺手补算 ───────────────────────────────────────────
print("\n── 1. 名单改了，按钮就在旁边（真渲染一遍那块）──")
# 不抽 esc：它那行里有 `/"/g` 这种带引号的正则字面量，const_of 会把引号当成字符串开头，
# 一吃就吃到文件末尾（P118 现场踩到，抽出来是空串）。这里在 harness 里给一个等价实现，
# 被测的是"长不长按钮"，不是转义函数本身。
ESC_JS = ("const esc = (s) => String(s == null ? '' : s)"
          ".replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')"
          ".replace(/\\\"/g, '&quot;').replace(/'/g, '&#39;');")
_rr = _js.func_of(JS, "nosplitRerender")
# func_of 是从 "function 名(" 起抽的，会把前面的 async 一起切掉；这个函数体里有 await，
# 不补回来 node 直接 SyntaxError（P118 现场踩到）。
if _rr and "async function nosplitRerender" in JS:
    _rr = "async " + _rr
_parts = [_js.func_of(JS, "nosplitOfferRerender"), _rr]
ok("两个函数都抽得出来", all(p for p in _parts), [bool(p) for p in _parts])
_body = ESC_JS + """
const tail = { children: [], innerHTML: '', appendChild(c) { this.children.push(c); } };
const $ = (id) => (id === 'nosplitTail' ? tail : null);
const document = { createElement() {
  const el = { style: {}, dataset: {}, _t: '', title: '',
    set textContent(v) { this._t = v; }, get textContent() { return this._t; },
    addEventListener(ev, fn) { this._on = fn; } };
  return el;
} };
nosplitOfferRerender('jid1', '「续渲」已不收');
const tip = tail.children[0], btn = tail.children[1];
out = {
  n: tail.children.length,
  tip: tip ? tip.textContent : '',
  btn: btn ? btn.textContent : '',
  title: btn ? btn.title : '',
  hasOn: !!(btn && btn._on),
  cls: btn ? btn.className : '',
};
"""
_r, _e = _js.run_node(_parts, _body)
ok("这块在 node 里跑得通", _r is not None, _e)
if _r:
    eq("一次性长出两个东西（一句话 + 一颗按钮）", _r.get("n"), 2)
    ok("那句话点明「帧还是旧的」", "帧还是旧的" in str(_r.get("tip")), _r.get("tip"))
    eq("按钮就叫「顺手补算整段」", _r.get("btn"), "顺手补算整段")
    ok("按钮带代价说明（整段最稳、比只补一镜贵）", "整段" in str(_r.get("title")), _r.get("title"))
    ok("按钮挂了点击", _r.get("hasOn") is True)
    ok("按钮带 nosplit-rr 这个类（真机截图按它定位）", "nosplit-rr" in str(_r.get("cls")))
else:
    for _n in ("一次性长出两个东西（一句话 + 一颗按钮）", "那句话点明「帧还是旧的」",
               "按钮就叫「顺手补算整段」", "按钮带代价说明（整段最稳、比只补一镜贵）",
               "按钮挂了点击", "按钮带 nosplit-rr 这个类（真机截图按它定位）"):
        ok(_n + "（node 没跑起来）", False)

ok("只有真改了名单才给这颗按钮", "j.changed !== false" in JS)
ok("补算走的是整段（shot 0）", "JSON.stringify({ shot: 0 })" in JS)
ok("回话写在自己那一行，不借探活那一格",
   "nosplitTail" in JS and "_rrSay(jid, 0" not in JS.split("async function nosplitRerender")[1].split("async function")[0]
   if "async function nosplitRerender" in JS else False)
ok("两颗新按钮都导出了", "nosplitRerender, copyNosplit, moreWarnHist" in JS)

# ── 2. 时间线往回翻（账里真读一遍）────────────────────────────────────
print("\n── 2. 更早的那几次一直在账里，给个入口就行 ──")
_r2 = Path(tempfile.mkdtemp(prefix="p118_wh_"))
try:
    (_r2 / "output" / "a").mkdir(parents=True)
    (_r2 / "output" / "c").mkdir(parents=True)
    _led = {"rows": [
        {"at": "2026-12-26 10:00:00", "dir": "output\\a", "ok": True,
         "problems": [], "warnings": [], "metrics": {}},
        {"at": "2026-12-26 11:00:00", "dir": "output\\b", "ok": False,
         "problems": ["别处的脏账"], "warnings": [], "metrics": {}},
        {"at": "2026-12-26 12:00:00", "dir": "output\\a", "ok": False,
         "problems": ["p1", "p2"], "warnings": ["w1"],
         "metrics": {"hud": {"verdict": "bad", "probe_widths": "span"},
                     "loud": {"lufs": -15.5}}},
    ], "at": "2026-12-26 12:30:00"}
    (_r2 / "output" / "_warn_history.json").write_text(
        json.dumps(_led, ensure_ascii=False), encoding="utf-8")

    _m = {}
    _rows = WH.rows_for(_r2, "output\\a", meta=_m)
    eq("账里有这一片：取到 2 条", len(_rows), 2)
    eq("标成来自账", _m.get("from"), "ledger")
    eq("全盘账多少条", _m.get("ledger_n"), 3)
    eq("全盘账几个目录", _m.get("dirs_n"), 2)
    eq("带账的落盘时刻", _m.get("ledger_at"), "2026-12-26 12:30:00")
    eq("只取这一片的（别处的脏账不混进来）", [str(x.get("dir")) for x in _rows],
       ["output\\a", "output\\a"])
    ok("按时刻排好了", str(_rows[0].get("at")) < str(_rows[1].get("at")))
    eq("原文带过来了", _rows[1].get("problems"), ["p1", "p2"])

    (_r2 / "output" / "c" / "codev_report.json").write_text(json.dumps({
        "at": "2026-12-26 13:00:00", "ok": True, "problems": [], "warnings": [],
        "metrics": {}}, ensure_ascii=False), encoding="utf-8")
    _m2 = {}
    _rows2 = WH.rows_for(_r2, "output\\c", meta=_m2)
    eq("账里没有就现读这一片", _m2.get("from"), "report")
    eq("现读也能给出一条", len(_rows2), 1)

    _m3 = {}
    _rows3 = WH.rows_for(_r2, "output\\nowhere", meta=_m3)
    eq("两边都没有就说没有", (_m3.get("from"), len(_rows3)), ("none", 0))
    eq("没有也照实报全盘规模", _m3.get("ledger_n"), 3)

    _m4 = {}
    _r4rows = WH.rows_for(_r2, "output\\a")
    eq("不传 meta 也照样读得出来（老调用方不受影响）", len(_r4rows), 2)
    eq("不传 meta 时 meta 里什么都不多出来", _m4, {})
finally:
    shutil.rmtree(_r2, ignore_errors=True)

ok("handler 把来源三件事交出去",
   all(k in HL for k in ('"from": meta.get("from")', '"ledger_n"', '"ledger_dirs_n"', '"ledger_at"')))
ok("页面照实说这两句", "从盘上那条全局账" in JS and "全局账里还没有这一片" in JS)

_wh_jid = "__p118_wh__"
_out = ROOT / "output" / "_tests" / "p96" / "gate3_9x16"
H.deps.jobs._cache[_wh_jid] = {"id": _wh_jid, "lane": "codev", "output_dir": str(_out)}
try:
    _fn = getattr(H.Lanes_Mixin, "_h_get_job_codev_warn_history", None)
    ok("warn-history 接口在", _fn is not None)
    if _fn and _out.is_dir():
        _s = _Srv()
        _fn(_s, _Ctx(_wh_jid))
        _d = _s.sent or {}
        eq("接口 200", _s.code, 200)
        ok("返回体带 from", _d.get("from") in ("ledger", "report", "none"), _d.get("from"))
        ok("返回体带全盘规模", isinstance(_d.get("ledger_n"), int), _d.get("ledger_n"))
        ok("返回体还带 dir", "dir" in _d, list(_d.keys())[:8])
        # P161：这一条原来写的是「盘上有账文件 → from 必是 ledger」，可这是错的：
        # 账文件在，不等于账里存着这一片。真跑全量回归时，各单测的临时跑会把 400 行的
        # 环形容量刷满（目录全是 run），这一片早就被挤出去了，那时 from 如实回 report。
        # 改成自己摆一条账进去问，再撤掉账里那一条问，两个分支都量到，且不靠历史。
        _led = ROOT / "output" / "_warn_history.json"
        _led_bak = _led.read_text(encoding="utf-8") if _led.is_file() else None
        try:
            _rel = str(_out.relative_to(ROOT))
            _doc = json.loads(_led_bak) if _led_bak else {"rows": [], "n": 0}
            if not isinstance(_doc, dict):
                _doc = {"rows": [], "n": 0}
            _doc.setdefault("rows", []).append(
                {"at": "2026-01-01 00:00:00", "dir": _rel, "src": "output",
                 "ok": True, "problems_n": 0, "warnings_n": 0})
            _led.parent.mkdir(parents=True, exist_ok=True)
            _led.write_text(json.dumps(_doc, ensure_ascii=False), encoding="utf-8")
            _s2 = _Srv()
            _fn(_s2, _Ctx(_wh_jid))
            _d2 = _s2.sent or {}
            eq("账里真有这一片时，from 是 ledger", _d2.get("from"), "ledger")
            eq("切出来的就是账里摆的那一条", len(_d2.get("rows") or []), 1)
            # 撤掉摆进去的那条，剩下就是真实账（可能没这一片）
            _led.write_text(_led_bak if _led_bak else json.dumps({"rows": [], "n": 0}),
                            encoding="utf-8")
            _s3 = _Srv()
            _fn(_s3, _Ctx(_wh_jid))
            _d3 = _s3.sent or {}
            ok("账里没这一片时，from 就不是 ledger（不替人猜）",
               _d3.get("from") in ("report", "none"), _d3.get("from"))
        finally:
            if _led_bak is None:
                try:
                    _led.unlink()
                except Exception:
                    pass
            else:
                _led.write_text(_led_bak, encoding="utf-8")
    else:
        ok("（缺 output/_tests/p96/gate3_9x16，这一条跳过）", False, str(_out))
finally:
    H.deps.jobs._cache.pop(_wh_jid, None)

# ── 3. 页面那块真渲染：8 条折叠 → 12 条展开 ─────────────────────────────
print("\n── 3. 往回翻那块页面：折叠 8 条、展开 12 条 ──")
_rows12 = []
for _i in range(12):
    _dirty = max(0, 3 - _i)
    _rows12.append({
        "at": "2026-12-26 %02d:00:00" % (9 + _i), "dir": "x", "ok": _dirty == 0,
        "problems_n": _dirty, "warnings_n": 1 if _dirty else 0,
        "problems": ["p%d" % _i] if _dirty else [], "warnings": ["w"] if _dirty else [],
        "hud_verdict": "bad" if _dirty else "ok", "hud_ruler": "span_sub", "loud_lufs": -15.0,
    })
_p_parts = [_js.func_of(JS, "paintWarnHist")]
ok("时间线那块也抽得出来", all(_p_parts), [bool(p) for p in _p_parts])
_p_body = ESC_JS + """
const el = { innerHTML: '' };
const $ = (id) => (id === 'codevWarnHist' ? el : null);
const S = { warnRows: { j: __ROWS__ }, warnMeta: { j: { from: 'ledger', ledger_n: 26, dirs_n: 15, dir: 'output/x' } } };
paintWarnHist('j', false);
const folded = el.innerHTML;
paintWarnHist('j', true);
const opened = el.innerHTML;
const cnt = (s, t) => s.split(t).length - 1;
out = {
  foldedRows: cnt(folded, 'class="wh-row"'),
  foldedBtn: /展开更早的 (\\d+) 次/.test(folded) ? folded.match(/展开更早的 (\\d+) 次/)[1] : '',
  foldedHead: /只列最近 (\\d+) 次/.test(folded) ? folded.match(/只列最近 (\\d+) 次/)[1] : '',
  foldedSep: cnt(folded, '以上是更早的'),
  openedRows: cnt(opened, 'class="wh-row"'),
  openedSep: cnt(opened, '以上是更早的 4 次'),
  openedFade: cnt(opened, 'rgba(255,255,255,0.045)'),
  openedBtn: opened.indexOf('展开更早的') >= 0,
  openedHead: /只列最近/.test(opened),
  fromTxt: opened.indexOf('从盘上那条全局账') >= 0,
  scaleTxt: opened.indexOf('全局账 26 条 / 15 个目录') >= 0,
};
""".replace("__ROWS__", json.dumps(_rows12, ensure_ascii=False))
_r3, _e3 = _js.run_node(_p_parts, _p_body)
ok("时间线那块在 node 里跑得通", _r3 is not None, _e3)
if _r3:
    eq("折叠时只画 8 行", _r3.get("foldedRows"), 8)
    eq("折叠时按钮说「展开更早的 4 次」", _r3.get("foldedBtn"), "4")
    eq("折叠时抬头注明只列 8 次", _r3.get("foldedHead"), "8")
    eq("折叠时没有分界行", _r3.get("foldedSep"), 0)
    eq("展开后 12 行全在", _r3.get("openedRows"), 12)
    eq("展开后有一句分界", _r3.get("openedSep"), 1)
    eq("展开后 4 行压淡底", _r3.get("openedFade"), 4)
    ok("展开后按钮消失", _r3.get("openedBtn") is False)
    ok("展开后抬头不再写「只列最近 N 次」", _r3.get("openedHead") is False)
    ok("来源那句在", _r3.get("fromTxt") is True)
    ok("全盘规模也在", _r3.get("scaleTxt") is True)
else:
    for _n in ("折叠时只画 8 行", "折叠时按钮说「展开更早的 4 次」", "折叠时抬头注明只列 8 次",
               "折叠时没有分界行", "展开后 12 行全在", "展开后有一句分界", "展开后 4 行压淡底",
               "展开后按钮消失", "展开后抬头不再写「只列最近 N 次」", "来源那句在", "全盘规模也在"):
        ok(_n + "（node 没跑起来）", False)

_p_body2 = ESC_JS + """
const el = { innerHTML: '' };
const $ = (id) => (id === 'codevWarnHist' ? el : null);
const S = { warnRows: { j: __ROWS__ }, warnMeta: { j: { from: 'report', ledger_n: 0, dirs_n: 0 } } };
paintWarnHist('j', false);
out = { rows: (el.innerHTML.split('class="wh-row"').length - 1),
        btn: el.innerHTML.indexOf('展开更早的') >= 0,
        rep: el.innerHTML.indexOf('全局账里还没有这一片') >= 0 };
""".replace("__ROWS__", json.dumps(_rows12[:5], ensure_ascii=False))
_r4, _e4 = _js.run_node(_p_parts, _p_body2)
ok("5 条的情形也跑得通", _r4 is not None, _e4)
if _r4:
    eq("5 条就全画 5 行", _r4.get("rows"), 5)
    ok("5 条不给「展开更早」", _r4.get("btn") is False)
    ok("账里没有这一片就照实说", _r4.get("rep") is True)

# ── 4. 条高 auto：2.35:1 与 4:3 两条真机账 ──────────────────────────────
print("\n── 4. auto 那条线两侧都实测过 ──")
_cases = [("auto_235", 1920, 816, "side", 8), ("auto_43", 1440, 1080, "h", 6)]
for _tag, _w, _h, _want, _bar in _cases:
    _p = ROOT / "output" / "_tests" / "p118" / _tag / ("p118_%s.json" % _tag)
    ok("%s 的账在盘上" % _tag, _p.is_file(), str(_p))
    if not _p.is_file():
        continue
    _d = json.loads(_p.read_text(encoding="utf-8"))
    eq("%s 幅面对" % _tag, (_d.get("w"), _d.get("h")), (_w, _h))
    eq("%s 口径给的是 auto" % _tag, _d.get("mode"), "auto")
    eq("%s 场景真判成 %s" % (_tag, _want), _d.get("mode_resolved"), _want)
    eq("%s 条高 %dpx" % (_tag, _bar), int((_d.get("geom") or {}).get("hud_h") or 0), _bar)
    # 量出来的数跟设计值不必严丝合缝：探测按"过阈值的核心行"数，边缘那两行亮度减半就不计了。
    # 要看的是"真量到了、且没有量成别的量级"。
    _bh = int((_d.get("hud") or {}).get("bar_h") or 0)
    ok("%s 真量到条了（%dpx，设计 %dpx，允许边缘行不计）" % (_tag, _bh, _bar),
       1 <= _bh <= _bar, _bh)
    ok("%s 没有压条" % _tag, int((_d.get("geom") or {}).get("overlap_n") or 0) == 0)
    ok("%s 填充过 97%%" % _tag, float((_d.get("hud") or {}).get("fill_pct") or 0) > 97.0)
    _fz = (_d.get("hud") or {}).get("frozen_pct")
    ok("%s 没判冻（frozen_pct=%s）" % (_tag, _fz), _fz is None or float(_fz) < 0.101, _fz)
    eq("%s 尺子" % _tag, (str((_d.get("hud") or {}).get("probe_widths") or "").startswith("span")), True)
    eq("%s 问题与提醒都空" % _tag, ((_d.get("problems") or []), (_d.get("warnings") or [])), ([], []))
    ok("%s 账里记了成片目录（并排图要用）" % _tag, bool(_d.get("out")), _d.get("out"))
    ok("%s 账里记了 fps" % _tag, bool(_d.get("fps")), _d.get("fps"))

# ── 5. 并排看画面（真取帧、真落图）──────────────────────────────────────
print("\n── 5. 并排图：同一帧、原尺寸剖面 ──")
ok("并排函数在", "def pair_frames(" in TRY and "def _grab_frame(" in TRY)
ok("剖面的锚是 hud_y 不是画底", "hy - 24" in TRY and 'g.get("hud_y")' in TRY)
ok("取帧是精确定位（-ss 在 -i 后面）", TRY.find('"-i", str(mp4), "-ss"') > 0)
_pdocs = []
for _tag in ("p118_auto_235", "p118_auto_43"):
    _p = ROOT / "output" / "_tests" / "p118" / ("auto_%s" % _tag.split("_")[-1]) / (_tag + ".json")
    if _p.is_file():
        _pdocs.append(json.loads(_p.read_text(encoding="utf-8")))
ok("凑到两份账", len(_pdocs) >= 2, len(_pdocs))
if len(_pdocs) >= 2:
    _d5 = Path(tempfile.mkdtemp(prefix="p118_pair_"))
    try:
        _png = _d5 / "pair.png"
        _got = TA.pair_frames(_pdocs, _png, idx=45)
        ok("图落盘了", _png.is_file() and _png.stat().st_size > 20000, _png.stat().st_size if _png.is_file() else 0)
        eq("返回的就是那个路径", str(_got), str(_png))
        from PIL import Image
        _im = Image.open(_png).convert("RGB")
        eq("宽 1240", _im.size[0], 1240)
        ok("高够放下两份", _im.size[1] > 700, _im.size[1])
        _px = [_im.getpixel((x, y)) for x in range(50, 1200, 90) for y in range(60, _im.size[1], 60)]
        ok("不是一张纯色图（说明画面真贴上去了）", len(set(_px)) > 40, len(set(_px)))
        ok("颜色是深底那套（13,17,23 附近）", min(p[0] for p in _px) < 40, min(_px))
        # 取不到成片时不许拿别的帧冒充
        _bad = {"tag": "nope", "w": 1920, "h": 1080, "mp4": "根本没有这个.mp4", "out": str(_d5)}
        eq("没有成片就返回 False", TA._grab_frame(_bad, 45, _d5 / "x.jpg"), False)
        ok("tmp 帧没留下来（失败的没写半张）", not (_d5 / "x.jpg").is_file())
    finally:
        shutil.rmtree(_d5, ignore_errors=True)

# ── 6. 名单从别的片抄过来（真跑接口）──────────────────────────────────
print("\n── 6. 一套素材切好几片，名单不用再点一遍 ──")
_base = Path(tempfile.mkdtemp(prefix="p118_copy_"))
_a = _base / "a"
_b = _base / "b"
_a.mkdir()
_b.mkdir()
(_a / "nosplit_block.json").write_text(json.dumps(
    {"words": ["续渲", "这那", "所以", "其实"], "at": "2026-12-26 18:00:00"},
    ensure_ascii=False), encoding="utf-8")
_ja, _jb = "__p118_a__", "__p118_b__"
H.deps.jobs._cache[_ja] = {"id": _ja, "lane": "codev", "output_dir": str(_a)}
H.deps.jobs._cache[_jb] = {"id": _jb, "lane": "codev", "output_dir": str(_b)}
_fn2 = getattr(H.Lanes_Mixin, "_h_post_job_codev_nosplit_block", None)
ok("抄名单接口在", _fn2 is not None)


def _call2(jid, data):
    s = _Srv()
    _fn2(s, _Ctx(jid, data))
    return (s.sent or {}), s.code


try:
    _s, _c = _call2(_jb, {"from_job": _ja})
    eq("抄成功是 200", _c, 200)
    eq("并进来 4 个", _s.get("merged"), 4)
    eq("一个没跳过", _s.get("skipped"), 0)
    eq("名单就是对方那四个", _s.get("words"), ["续渲", "这那", "所以", "其实"])
    eq("回话里报了是抄谁", _s.get("from_job"), _ja)
    ok("回话写清「下次渲才生效」", "下次" in str(_s.get("note")))
    _doc = json.loads((_b / "nosplit_block.json").read_text(encoding="utf-8"))
    eq("真落到这一片的目录", _doc.get("words"), ["续渲", "这那", "所以", "其实"])
    ok("落盘带时间", bool(_doc.get("at")))

    _s, _c = _call2(_jb, {"from_job": _ja})
    eq("再抄一次不重复加", (_c, _s.get("merged"), _s.get("skipped")), (200, 0, 4))
    eq("回话说一个不缺", _s.get("words"), ["续渲", "这那", "所以", "其实"])
    ok("回话不装成「并进了」", "没改动" in str(_s.get("note")), _s.get("note"))

    _s, _c = _call2(_jb, {"from_job": _jb})
    eq("抄自己拒掉", _c, 400)
    ok("拒的理由说得清", "抄自己" in str(_s.get("error")), _s.get("error"))

    _s, _c = _call2(_jb, {"from_job": "根本没有这一片"})
    eq("抄不存在的拒掉", _c, 400)

    _s, _c = _call2(_ja, {"from_job": _jb})
    eq("对方和本片一样时也不重复", (_c, _s.get("merged")), (200, 0))

    # 60 上限：本片先塞 58 个，对方 4 个词里有 3 个是本片没有的 → 58+3=61 要拒
    _cwords = ["词%02d" % i for i in range(58)]
    (_b / "nosplit_block.json").write_text(json.dumps({"words": _cwords}, ensure_ascii=False),
                                          encoding="utf-8")
    (_a / "nosplit_block.json").write_text(json.dumps(
        {"words": ["续渲", "这那", "所以", "词00"]}, ensure_ascii=False), encoding="utf-8")
    _s, _c = _call2(_jb, {"from_job": _ja})
    eq("超过 60 个就拒", _c, 400)
    ok("拒的时候把三个数都写出来",
       all(x in str(_s.get("error")) for x in ("61", "58", "3")), _s.get("error"))
    _doc2 = json.loads((_b / "nosplit_block.json").read_text(encoding="utf-8"))
    eq("拒了就不许动盘上的名单", _doc2.get("words"), _cwords)

    # 读坏的名单当空表（不 500、也不把坏文件当 4 个词）
    _broken = _base / "broken"
    _broken.mkdir()
    (_broken / "nosplit_block.json").write_text("{这不是 json", encoding="utf-8")
    _ws, _pp = H._nosplit_words(_broken)
    eq("坏文件当空表", _ws, [])
    eq("路径照样给回来", str(_pp), str(_broken / "nosplit_block.json"))
    # 老格式（裸数组）也认
    (_broken / "nosplit_block.json").write_text('["续渲", " "]', encoding="utf-8")
    _ws2, _ = H._nosplit_words(_broken)
    eq("裸数组也读得出来，空串剔掉", _ws2, ["续渲"])
finally:
    H.deps.jobs._cache.pop(_ja, None)
    H.deps.jobs._cache.pop(_jb, None)
    shutil.rmtree(_base, ignore_errors=True)

ok("页面用页内输入框，不弹原生 prompt", 'id="nosplitFrom"' in JS and "window.prompt" not in JS)

# ── 7. P112 的确定性迁到真跑 ───────────────────────────────────────────
print("\n── 7. P112 的「同一份表跑两次」改成真抽两遍 ──")
ok("P112 里多了一节 4b",
   "4b. 打点确定性" in P112)
ok("那节真抽（probe_sigs 跑两遍）", P112.count("probe_sigs(EDIT, _FR") >= 2)
ok("比对帧号与指纹两样", '"两次帧号一模一样"' in P112 and '"两次指纹一模一样"' in P112)
ok("反证指纹不是常数", "不同帧抽出的指纹不全相同" in P112)
ok("越界帧不许凭空造指纹", "不存在的帧不产出指纹" in P112)

_fr = ROOT / "output" / "_tests" / "p96" / "gate3_9x16" / "frames"
if _fr.is_dir():
    _edit = json.loads((ROOT / "output" / "_tests" / "p96" / "gate3_9x16" / "edit.json")
                       .read_text(encoding="utf-8"))
    _a1 = cr.probe_sigs(_edit, _fr, picks=[0, 30])
    _a2 = cr.probe_sigs(_edit, _fr, picks=[0, 30])
    eq("这里再抽一遍：帧号一致", [x["idx"] for x in _a1], [x["idx"] for x in _a2])
    eq("这里再抽一遍：指纹一致", [x.get("dhash") for x in _a1], [x.get("dhash") for x in _a2])
    ok("点到点带来源", all(x.get("src") for x in _a1), _a1[:1])
else:
    ok("（缺 p96 帧目录，这一条跳过）", False, str(_fr))

print("\nP118 单测：%d 通过 / %d 失败" % (OK[0], OK[1]))
sys.exit(0 if OK[1] == 0 else 1)
