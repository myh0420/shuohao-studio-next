# -*- coding: utf-8 -*-
"""P120 单测：音色放行地域口音·配乐三种底子·语速自适应与句前留白·念法就地改·试片比上一次·接触表按镜折·名单按来源批量撤。

跑法（项目根目录为 cwd，需要 node；不联网、不调 edge-tts）：
    python tests/lanes/selftest_p120_batch.py

这一批七条都尽量真跑：语速挑档走真函数、念法覆盖表走真文件、三个接口走真 handler
（任务库用 `H.deps.jobs._cache` 造假任务，绝不写进真任务库）、`--against` 的判据用真账比、
接触表的格子账用真 `build` 出不带图的一轮。只有页面那两段（念法块 / 按镜折）抽进
node 用假 DOM 真渲染，因为"存完那一行状态要变"这种事实只有在真渲染里才看得见。
"""
import json
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of, src_norm, src_path    # noqa: E402  P184：codev.py 已拆成 7 个模块；P191 拆包后读碎片拼接

from _fixtures import need  # noqa: E402  P192：缺历史产物夹具就 SKIP，不当失败
need("output/_tests/p120", why='p120 读 beds.json')
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("LANES_ROOT", str(ROOT))

import _js  # noqa: E402
import codev_contact as CC  # noqa: E402
import codev_music as CM  # noqa: E402
import codev_voice as CV  # noqa: E402
import handlers_lanes as H  # noqa: E402
import try_aspect as TA  # noqa: E402
import voice_track as VT  # noqa: E402

JS = src_of("static/lanes.js")
CO = src_of("lanes/codev.py")
SRV = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
BE = src_norm("handlers_jobs.py")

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


# esc 抽不出来：那行里有带引号的正则字面量（/"/g），const_of 会把引号当字符串开头。
ESC_JS = ("const esc = (s) => String(s == null ? '' : s)"
          ".replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')"
          ".replace(/\\\"/g, '&quot;').replace(/'/g, '&#39;');")


# ── 1. 口播报错：地域音色不是"非法 id"────────────────────────────────
print("\n── 1. 地域音色放行（用户报的那个错）──")
for v in ("zh-CN-liaoning-XiaobeiNeural", "zh-CN-shaanxi-XiaoniNeural",
          "zh-CN-YunxiNeural", "zh-HK-WanLungNeural", "zh-TW-HsiaoChenNeural"):
    ok("认 %s" % v, VT.voice_ok(v)[0] is True, v)
for v in ("zh-CN-Yunxi", "张三的声音", "zh-CN-liaoning-xiaobei", "Neural"):
    ok("不认 %r" % v, VT.voice_ok(v)[0] is False, v)
# 空串不是"非法 id"，是"没填，用默认"——这两件事在页面上长得不一样
eq("空串落到默认音色", VT.norm_voice(""), "zh-CN-YunxiNeural")
eq("空串不报错（当没填）", VT.voice_why(""), "")
# 别名：按长度降序匹配，「云希-四川」不能被「云希」截走
eq("云希-四川 不吃成云希", VT.norm_voice("云希-四川"), "zh-CN-sichuan-YunxiNeural")
eq("小北 认出来", VT.norm_voice("小北"), "zh-CN-liaoning-XiaobeiNeural")
eq("云健 认出来", VT.norm_voice("云健"), "zh-CN-YunjianNeural")
eq("原样 id 不动", VT.norm_voice("zh-CN-YunxiNeural"), "zh-CN-YunxiNeural")
_w = VT.voice_why("zh-CN-Yunxi")
ok("voice_why 说得出缺什么", "Neural" in _w, _w)
ok("voice_why 对合法 id 是空", VT.voice_why("zh-CN-YunxiNeural") == "",
   VT.voice_why("zh-CN-YunxiNeural"))
_w2 = VT.voice_why("张三的声音")
ok("voice_why 对胡写给两种写法", ("zh-CN-YunxiNeural" in _w2) and ("地域" in _w2 or "四段" in _w2), _w2)
ok("codev 提交也校验音色", 'elif lane == "codev"' in BE and "codev_voice_name" in BE)
# 页面下拉说明里有地域音色的中文名（否则选得到、看不懂）
ok("地域音色有中文名", "东北" in H._VOICE_DESC.get("zh-CN-liaoning-XiaobeiNeural", ""),
   H._VOICE_DESC.get("zh-CN-liaoning-XiaobeiNeural"))


# ── 2. 配乐三种底子 ─────────────────────────────────────────────────
print("\n── 2. 配乐三种底子 + 峰值保护 ──")
eq("三档底子的名字", list(CM.BED_KINDS), ["pad", "piano", "pulse"])
eq("默认底子还是 pad（不替人改现状）", CM.BED_DEFAULT, "pad")
for fn in ("_pluck", "_sub", "_zc", "_hp_rms_db"):
    ok("%s 在" % fn, hasattr(CM, fn))
# 峰值保护：RMS 归一之后必须再夹一道，否则 pulse 实测过 0dBFS
ok("峰值保护阈值写在源码里（−0.5dBFS）", "0.9451" in
   (ROOT / "scripts" / "codev_music.py").read_text(encoding="utf-8"))
ok("build 认 bed 参数", "bed=None" in (ROOT / "scripts" / "codev_music.py").read_text(encoding="utf-8"))
ok("C5 读 codev_music_bed", "codev_music_bed" in CO)
ok("bed 进白名单", '"codev_music_bed"' in SRV)
ok("页面有底子下拉", 'id="codevBed"' in
   (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8"))
_beds = ROOT / "output" / "_tests" / "p120" / "beds.json"
if _beds.is_file():
    _bl = json.loads(_beds.read_text(encoding="utf-8"))
    _by = {str(x.get("bed")): x for x in _bl if isinstance(x, dict)}
    ok("三档都真跑过账", {"pad", "piano", "pulse"} <= set(_by.keys()), sorted(_by.keys()))
    ok("pulse 那条记了峰值保护", bool((_by.get("pulse") or {}).get("peak_guard")) is True,
       (_by.get("pulse") or {}).get("peak_guard"))
    ok("piano 的 300Hz 以上能量比 pad 高",
       float((_by.get("piano") or {}).get("hp300_db", -99)) >
       float((_by.get("pad") or {}).get("hp300_db", -99)),
       ((_by.get("pad") or {}).get("hp300_db"), (_by.get("piano") or {}).get("hp300_db")))
    ok("三档都归一在 −18dBFS 附近（RMS 口径）",
       all(abs(float((_by.get(k) or {}).get("rms_db", 0)) + 18) < 2.2 for k in _by),
       {k: (_by[k] or {}).get("rms_db") for k in _by})
else:
    ok("三档账在（真跑过）", False, "缺 beds.json")


# ── 3. 语速自适应 + 句前留白 ─────────────────────────────────────────
print("\n── 3. 语速按句长挑档、句前留白 ──")
eq("每秒字数基准", CV.CPS, 4.6)
eq("慢档界线", CV.FIT_SLOW_AT, 0.55)
eq("快档界线", CV.FIT_FAST_AT, 0.95)
eq("默认留白", CV.GAP_MS_DEFAULT, 80)
# 短句占镜长比例低 → 放慢；长句占比高 → 加快；居中不变
r1, q1 = CV._rate_for("短句", 3.0, "+0%", True, 0.08)
eq("短句放慢", (r1, round(q1, 2)), ("-12%", 0.15))
r2, q2 = CV._rate_for("这一镜写了差不多十四个字的一句话", 2.0, "+0%", True, 0.08)
eq("长句加快", (r2, round(q2, 1)), ("+12%", 1.8))
r3, q3 = CV._rate_for("正常长度的一句话大概就是这样", 3.0, "+0%", True, 0.08)
eq("正常句子落在快档（1.04 过 0.95）", r3, "+12%")
eq("显式填了语速就一个都不动", CV._rate_for("短句", 3.0, "+8%", True, 0.08)[0], "+8%")
eq("关掉自适应就全用原语速", CV._rate_for("短句", 3.0, "+0%", False, 0.08)[0], "+0%")
# 留白是"晚一点起"，可用时长要扣掉它——不扣就会把最后 80ms 当超长去截
# （P121 把一镜拆成多段后，这里的半径从"镜的 dur"变成"这一段的 sdur"，判据本身没变）
_VOI = (ROOT / "scripts" / "codev_voice.py").read_text(encoding="utf-8")
ok("_fit 的可用时长扣留白", 'max(0.2, sdur - gap_s)' in _VOI or 'max(0.2, r["dur"] - gap_s)' in _VOI)
ok("adelay 起点也加上留白", "p[\"t0\"] + gap_s" in
   (ROOT / "scripts" / "codev_voice.py").read_text(encoding="utf-8"))
ok("C6 传 fit", 'fit=_flag(ctx, "codev_voice_fit", True)' in CO)
ok("C6 传 gap", "codev_voice_gap_ms" in CO)
for k in ('"codev_voice_fit"', '"codev_voice_gap_ms"'):
    ok("白名单有 %s" % k, k in SRV)


# ── 4. 念法覆盖表（就地改）──────────────────────────────────────────
print("\n── 4. 念法：每镜念什么能就地改 ──")
_ed = {"total_sec": 9.0, "shots": [
    {"type": "title", "title": "开场这句", "sub": "副标题", "t0": 0, "t1": 3},
    {"type": "bars", "title": "条形", "items": [{"k": "甲"}, {"k": "乙"}], "t0": 3, "t1": 6},
    {"type": "quote", "text": "第三句原话", "by": "P102 · 账", "t0": 6, "t1": 9},
]}
_auto = CV.lines_for(_ed)
eq("自动抽句条数", len(_auto), 3)
eq("自动抽句：署名里的编号不带", _auto[2]["text"], "第三句原话")
eq("自动抽句 over 全 False", [r["over"] for r in _auto], [False, False, False])
_ov = CV.lines_for(_ed, overrides={"0": "我改的念法", "1": ""})
eq("覆盖一镜、清掉一镜：条数变 2", len(_ov), 2)
eq("覆盖的那镜念的是人写的", _ov[0]["text"], "我改的念法")
ok("覆盖的那镜记了来源与原来那句", _ov[0]["over"] is True and _ov[0].get("auto") == "开场这句，副标题",
   (_ov[0].get("over"), _ov[0].get("auto")))
eq("被清掉的那镜不在列表里", [r["i"] for r in _ov], [0, 2])
# 覆盖表读文件：坏文件当空表（不能因为一个坏 json 让整条旁白哑掉）
_tmp = Path(tempfile.mkdtemp(prefix="p120_vt_"))
(_tmp / "voice_text.json").write_text("{坏 json", encoding="utf-8")
eq("坏覆盖表当空", CV.read_text_overrides(_tmp), {})
(_tmp / "voice_text.json").write_text(json.dumps({"texts": {"2": "x", "3": 5}}), encoding="utf-8")
eq("只收字符串值", CV.read_text_overrides(_tmp), {"2": "x"})


# ── 5. 念法接口（真 handler）────────────────────────────────────────
class _Ctx:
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


_out = Path(tempfile.mkdtemp(prefix="p120_job_"))
(_out / "edit.json").write_text(json.dumps(_ed, ensure_ascii=False), encoding="utf-8")
(_out / "audio").mkdir(exist_ok=True)
H.deps.jobs._cache["t_vt"] = {"id": "t_vt", "lane": "codev", "output_dir": str(_out)}
H.deps.jobs._cache["t_talk"] = {"id": "t_talk", "lane": "talk", "output_dir": str(_out)}


def _call(fn, jid, data):
    srv = _Srv()
    fn(srv, _Ctx(jid, data))
    return srv


_fnv = getattr(H.Lanes_Mixin, "_h_post_job_codev_voice_text", None)
ok("念法接口挂得上", _fnv is not None)
if _fnv:
    s = _call(_fnv, "t_vt", {})
    eq("空 body 只是读", (s.code, (s.sent or {}).get("n")), (200, 0))
    s = _call(_fnv, "t_vt", {"shot": 0, "text": "手写一句"})
    eq("设一镜", (s.code, (s.sent or {}).get("act")), (200, "set"))
    s = _call(_fnv, "t_vt", {"shot": 1, "text": ""})
    eq("空串是「不念」不是「恢复」", (s.sent or {}).get("act"), "clear")
    eq("空串写进了表", (s.sent or {}).get("texts", {}).get("1"), "")
    s = _call(_fnv, "t_vt", {"shot": 1, "restore": True})
    eq("restore 才删覆盖", (s.sent or {}).get("act"), "restore")
    ok("restore 之后那一镜不在表里", "1" not in ((s.sent or {}).get("texts") or {}),
       (s.sent or {}).get("texts"))
    # 三态表要三种都在：重新铺一遍（set 一镜 + 清一镜），上一段已经把覆盖删干净了
    _call(_fnv, "t_vt", {"shot": 0, "text": "手写一句"})
    _call(_fnv, "t_vt", {"shot": 1, "text": ""})
    s = _call(_fnv, "t_vt", {"shot": 9, "text": "x"})
    eq("镜号越界拦下", s.code, 400)
    s = _call(_fnv, "t_vt", {"shot": 0, "text": "字" * 81})
    eq("超 80 字拦下", s.code, 400)
    s = _call(_fnv, "t_vt", {"shot": "x"})
    eq("shot 不是数拦下", s.code, 400)
    s = _call(_fnv, "t_talk", {"shot": 0, "text": "x"})
    eq("不是 codev 任务拦下", s.code, 400)
    s = _call(_fnv, "没这片", {"shot": 0, "text": "x"})
    eq("任务不在 404", s.code, 404)
    # 详情里的三态表：被清成"不念"的镜也要在（否则页面上再也改不回来）
    _rows = H._codev_voice_rows(_out)
    eq("三态表按镜列全", [r["i"] for r in _rows], [0, 1, 2])
    eq("三态值", [r["state"] for r in _rows], ["set", "off", "auto"])


# ── 6. 试片和上一次比 ───────────────────────────────────────────────
print("\n── 6. 试片结果能和上一次比 ──")
_d1 = {"w": 1080, "h": 1920, "tag": "a", "mode": "auto", "mode_resolved": "h",
       "geom": {"hud_h": 10, "pad_top": 12, "overlap_n": 0},
       "hud": {"fill_pct": 98.9, "frozen_pct": 0, "probe_widths": "span_sub",
               "max_jump_steps": 1.02},
       "problems": [], "warnings": [], "shots": [1, 2]}
_d2 = json.loads(json.dumps(_d1))
ok("同一份账比出来是一致的",
   TA.diff_verdict(_d1, _d2).startswith("和上一次完全一致"), TA.diff_verdict(_d1, _d2))
_d2["geom"]["hud_h"] = 6
_d2["hud"]["max_jump_steps"] = 1.44
_v = TA.diff_verdict(_d1, _d2)
ok("条高变了要说出来", "条高 10 → 6" in _v, _v)
ok("跳步变了要说出来", "跳步 1.02 → 1.44" in _v, _v)
ok("没变的不冒充变动", "填充%" not in _v, _v)
# 已经是行（sweep.json 的 items）的，不能再化一次，否则 size/tag 会丢
_cell = {"tag": "x", "size": "1080x1920", "hud_h": 10, "fill": 98.9}
eq("行形态原样用", TA._as_cells(_cell).get("size"), "1080x1920")
# sweep 总账按同幅面挑
_sw = {"items": [{"tag": "1080x1920_h", "size": "1080x1920", "hud_h": 10},
                 {"tag": "1920x1080_h", "size": "1920x1080", "hud_h": 6}]}
eq("按幅面挑得到", TA._pick_from_sweep(_sw, 1920, 1080)["hud_h"], 6)
eq("挑不到回 None", TA._pick_from_sweep(_sw, 1080, 1080), None)
eq("不是总账也回 None", TA._pick_from_sweep({"a": 1}, 1, 1), None)
# find_prev 必须排除本次那份，否则永远"一致"
_pd = Path(tempfile.mkdtemp(prefix="p120_prev_"))
(_pd / "tag_a.json").write_text("{}", encoding="utf-8")
(_pd / "other.json").write_text("{}", encoding="utf-8")
eq("排除本次同名那份", TA.find_prev(_pd, "tag_a").name, "other.json")
(_pd / "other.json").unlink()
eq("只剩本次那份就回 None", TA.find_prev(_pd, "tag_a"), None)
ok("--against 挂在参数上", "--against" in (ROOT / "scripts" / "try_aspect.py").read_text(encoding="utf-8"))


# ── 7. 接触表按镜折 ────────────────────────────────────────────────
print("\n── 7. 接触表按镜折 ──")
eq("标题行高度写进账", CC.LABEL_H, 46)
_ed2 = {"w": 1080, "h": 1920, "fps": 30, "style": "tech", "shots": [
    {"type": "title", "title": "一", "t0": 0, "t1": 2},
    {"type": "line", "title": "二", "points": ["a"], "t0": 2, "t1": 4},
]}
_fr = Path(tempfile.mkdtemp(prefix="p120_ct_"))
_info = CC.build(_ed2, _fr, _fr / "c.jpg")
eq("账里有 label_h", _info.get("label_h"), CC.LABEL_H)
eq("账里有格子尺寸", _info.get("tile"), [300, 533])
eq("每镜一格", len(_info.get("cells") or []), 2)
ok("缺帧的格子在 missing 里", len(_info.get("missing") or []) == 2,
   _info.get("missing"))
_HS = src_path("handlers_lanes.py").read_text(encoding="utf-8")
ok("详情把 tile / label_h / cells 都给出去",
   ('"tile": c.get("tile")' in _HS) and ('"label_h": c.get("label_h")' in _HS)
   and ('"cells": c.get("cells") or []' in _HS))
# 页面：按镜折那块是真的按 cols/tile 算位置，不是随便铺
ok("页面按 cols 求列", "k % cols" in JS)
ok("页面按 tile+label 求行", "(th + lh)" in JS)
ok("第一块默认展开、别的收着", "k === 0 ? ' open' : ''" in JS)
ok("整张图仍然保留（门要整段一眼）", "SHEET_BOX" in JS and "整张还在上面那个框里" in JS)


# ── 8. 名单按来源批量撤 ────────────────────────────────────────────
print("\n── 8. 名单按来源批量撤 ──")
_nd = Path(tempfile.mkdtemp(prefix="p120_ns_"))
(_nd / "nosplit_block.json").write_text(json.dumps({
    "words": ["续渲", "这那", "所以"],
    "src": {"续渲": "hand", "这那": "copy:d76d46c5", "所以": "copy:d76d46c5"}},
    ensure_ascii=False), encoding="utf-8")
H.deps.jobs._cache["t_ns"] = {"id": "t_ns", "lane": "codev", "output_dir": str(_nd)}
_fnn = getattr(H.Lanes_Mixin, "_h_post_job_codev_nosplit_block", None)
ok("名单接口挂得上", _fnn is not None)
if _fnn:
    s = _call(_fnn, "t_ns", {"undo_from": "d76d46c5", "dry": True})
    eq("预览不写盘", (s.code, (s.sent or {}).get("dry")), (200, True))
    eq("预览说得清撤几个", ((s.sent or {}).get("preview") or {}).get("hit_n"), 2)
    _disk = json.loads((_nd / "nosplit_block.json").read_text(encoding="utf-8"))
    eq("盘上还是 3 个", len(_disk["words"]), 3)
    s = _call(_fnn, "t_ns", {"undo_from": "d76d46c5"})
    eq("真撤走通", (s.code, (s.sent or {}).get("n")), (200, 1))
    eq("撤掉的是抄来的两个", sorted((s.sent or {}).get("removed") or []), ["所以", "这那"])
    eq("手点的没动", (s.sent or {}).get("words"), ["续渲"])
    eq("来源表跟着清", (s.sent or {}).get("src"), {"续渲": "hand"})
    _disk = json.loads((_nd / "nosplit_block.json").read_text(encoding="utf-8"))
    eq("盘上真的只剩 1 个", _disk["words"], ["续渲"])
    s = _call(_fnn, "t_ns", {"undo_from": "d76d46c5"})
    eq("再撤一次不报错也不改", (s.code, (s.sent or {}).get("removed")), (200, []))
    s = _call(_fnn, "t_ns", {"undo_from": "copy:d76d46c5", "dry": True})
    eq("带前缀也给认", (s.code, (s.sent or {}).get("from_src")), (200, "copy:d76d46c5"))
    # 单点撤（老路）不能被新分支挡住
    s = _call(_fnn, "t_ns", {"word": "续渲", "drop": False})
    eq("老路还能撤回单点", (s.code, (s.sent or {}).get("words")), (200, []))


# ── 9. 页面两段（把模板真拼一遍）──────────────────────────────────
# 为什么不整函数跑：renderCodevDetail 是自己写 DOM 的（$('detailHead').innerHTML = …），
# 在无 DOM 的 node 里第一步就 ReferenceError。所以只抽出这一批新加的两段模板与它们的
# 依赖（vtN / vtState / vtextBlock / ctCells / ctTile / ctFold），拼出字符串来断言。
# 渲染得对不对仍以真机截图为证，这里只保证"数据 → 模板"这条路没写歪。
print("\n── 9. 页面：念法块与按镜折的模板真拼 ──")


def _slice(src, start, end_marker):
    i = src.find(start)
    if i < 0:
        return ""
    j = src.find(end_marker, i)
    if j < 0:
        return ""
    return src[i:j + len(end_marker)]


_S_VTN = "const vtN = vtRows.filter((r) => r.state !== 'auto').length;"
_S_VTSTATE = _slice(JS, "const vtState = {", "};")
_S_VTBLOCK = _slice(JS, "const vtextBlock = vtRows.length ?", "</details>` : '';")
_S_CELLS = _slice(JS, "const ctCells = (ct", "[];")
_S_TILE = _slice(JS, "const ctTile = (ct", "null;")
_S_CTFOLD = _slice(JS, "const ctFold = (ct", "</details>`; })() : '';")
for _n, _v in (("vtN", _S_VTN), ("vtState", _S_VTSTATE), ("vtextBlock", _S_VTBLOCK),
               ("ctCells", _S_CELLS), ("ctTile", _S_TILE), ("ctFold", _S_CTFOLD)):
    ok("%s 抽得出来" % _n, bool(_v), _v[:60])

if all([_S_VTN, _S_VTSTATE, _S_VTBLOCK, _S_CELLS, _S_TILE, _S_CTFOLD]):
    # 数据得排在 parts 最前：parts 先于 body 执行，放 body 里就是"暂时性死区"。
    _DATA = r"""
const job = { id: 'j1' };
const vtRows = [ { i: 0, auto: '自动那句', text: '我写的', state: 'set' },
                 { i: 1, auto: '第二句', text: '', state: 'off' },
                 { i: 2, auto: '第三句', text: '第三句', state: 'auto' } ];
const ct = { jpg_url: '/x.jpg', shots: 5, cols: 2, tile: [300, 533], label_h: 46,
  cells: [ { i: 1, type: 'title', idx: 22 },
           { i: 2, type: 'bars', idx: 226, dist_prev: 18 },
           { i: 3, type: 'line', idx: 300, err: '帧不存在' } ],
  dupes: [ { i: 2 } ], missing: [ { i: 3 } ] };
"""
    body = r"""
out = { ok: true };
const a = vtextBlock, b = ctFold;
out.hasVt = a.indexOf('念法：每镜念什么') >= 0;
out.vtInputs = (a.match(/id="vt\d"/g) || []).length;
out.vtStates = (a.match(/>改过<\/span>/g) || []).length + '|' + (a.match(/>不念<\/span>/g) || []).length
             + '|' + (a.match(/>自动<\/span>/g) || []).length;
out.vtHeadN = /改过 \d+ 镜/.test(a);
out.saveBtn = (a.match(/saveVoiceText\('j1',\d,this\)/g) || []).length;
out.restoreBtn = (a.match(/saveVoiceText\('j1',\d,this,true\)/g) || []).length;
out.hasFold = b.indexOf('按镜看') >= 0;
out.foldN = (b.match(/<details/g) || []).length;
out.foldFirstOpen = /<details open[A-Za-z0-9="\s-]*style="margin:4px 0"/.test(b);
out.onlyOneOpen = (b.match(/<details open/g) || []).length;
out.sheetStill = b.indexOf('整张还在上面那个框里') >= 0;
out.offByTile = b.indexOf('left:0px;top:0px') >= 0;
out.row2 = b.indexOf('top:-579px') >= 0;
out.missingBad = b.indexOf('缺帧') >= 0;
out.dupeWarn = b.indexOf('跟上镜几乎一样') >= 0;
out.sheetW = b.indexOf('width:600px') >= 0;
out.lvl3 = (b.match(/镜3/g) || []).length;
"""
    got, err = _js.run_node([ESC_JS, _DATA, _S_VTN, _S_VTSTATE, _S_VTBLOCK, _S_CELLS,
                             _S_TILE, _S_CTFOLD], body)
    ok("两段模板跑得通", got is not None, err)
    if got:
        ok("念法块拼出来了", got.get("hasVt"), got)
        eq("三镜三个输入框", got.get("vtInputs"), 3)
        eq("三态各一（改过/不念/自动）", got.get("vtStates"), "1|1|1")
        ok("抬头带改过几镜", got.get("vtHeadN"), got)
        eq("每镜都有存按钮", got.get("saveBtn"), 3)
        eq("每镜都有自动按钮", got.get("restoreBtn"), 3)
        ok("按镜折拼出来了", got.get("hasFold"), got)
        eq("三镜三块（外层不算）", (got.get("foldN") or 0) - 0, 4)
        ok("第一块默认展开", got.get("foldFirstOpen"), got)
        eq("只展开一块", got.get("onlyOneOpen"), 1)
        ok("整张那句提示还在", got.get("sheetStill"), got)
        ok("第一格偏移为 0", got.get("offByTile"), got)
        ok("第二行偏移 = 533+46", got.get("row2"), got)
        ok("缺帧的块标了缺帧", got.get("missingBad"), got)
        ok("整图宽度 = 300×2", got.get("sheetW"), got)
        ok("第三镜也在", (got.get("lvl3") or 0) >= 1, got)


# ── 10. 配置键登记（不登记就是"两条路都进不来"）────────────────────
print("\n── 10. 新键登记与页面接线 ──")
for k in ("codev_music_bed", "codev_voice_fit", "codev_voice_gap_ms"):
    ok("白名单有 %s" % k, k in SRV, k)
_pipe = src_path("handlers_lanes.py").read_text(encoding="utf-8")
import server as SV  # noqa: E402  import 不启服务；只是拿白名单那张表
for k in ("codev_music_bed", "codev_voice_fit", "codev_voice_gap_ms"):
    ok("_PIPELINE_CFG_KEYS 有 %s" % k, k in SV._PIPELINE_CFG_KEYS, k)
ok("页面 payload 带 codev_music_bed", "codev_music_bed" in JS)
ok("页面导出 saveVoiceText", "saveVoiceText," in JS)
ok("页面导出 undoNosplitFrom", "undoNosplitFrom," in JS)


print("\n==== P120 单测 %d 项全过 ====" % OK[0] if not OK[1]
      else "\n==== P120 单测：过 %d · 败 %d ====" % (OK[0], OK[1]))
sys.exit(1 if OK[1] else 0)
