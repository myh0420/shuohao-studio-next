# -*- coding: utf-8 -*-
"""P121 单测：说明文字对比度·底子按片型自动选·长句断句·念法模板跨片·试片比声音·按镜看只看问题·名单来源表。

跑法（项目根目录为 cwd，需要 node；不联网、不调 edge-tts）：
    python tests/lanes/selftest_p121_batch.py

两条原则和上一批一致：
  * 能真跑的绝不读源码猜：对比度用真公式算、断句用真函数切、模板用真文件存读、
    名单来源表走真 handler（任务库用 `H.deps.jobs._cache` 造假任务，不写进真任务库）；
  * 只有"模板字符串拼出来长什么样"这种事实抽进 node 真拼一遍，因为拼歪了源码里看不出来。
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
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("LANES_ROOT", str(ROOT))

import _js  # noqa: E402
import codev_music as CM  # noqa: E402
import codev_voice as CV  # noqa: E402
import contrast as CT  # noqa: E402
import handlers_lanes as H  # noqa: E402
import try_aspect as TA  # noqa: E402
import voice_text_tpl as VT  # noqa: E402

JS = src_of("static/lanes.js")
HTML = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")
CO = src_of("lanes/codev.py")
SRV = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
HL = src_path("handlers_lanes.py").read_text(encoding="utf-8")
MUS = (ROOT / "scripts" / "codev_music.py").read_text(encoding="utf-8")
VOI = (ROOT / "scripts" / "codev_voice.py").read_text(encoding="utf-8")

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


def between(x, lo, hi):
    return lo <= x <= hi


# ── 1. 说明文字对比度 ────────────────────────────────────────────────
print("\n── 1. 说明文字对比度（用户报的那块看不清）──")
# 三个解析入口：短 hex / 长 hex+alpha / rgb(a)
eq("认 #rgb", CT.parse_color("#fff"), (255, 255, 255, 1.0))
eq("认 #rrggbb", CT.parse_color("#12161b"), (18, 22, 27, 1.0))
eq("认带 alpha 的 hex", CT.parse_color("#00000080")[3], 0x80 / 255.0)
eq("认 rgba()", CT.parse_color("rgba(1, 2, 3, 0.5)"), (1, 2, 3, 0.5))
eq("认不出的返回 None", CT.parse_color("var(--fg3)"), None)
eq("transparent 不算颜色", CT.parse_color("transparent"), None)
# WCAG 的两个端点：同色 1.0、黑白 21.0
eq("同色 1:1", round(CT.ratio("#123456", "#123456"), 4), 1.0)
eq("黑白 21:1", round(CT.ratio("#000000", "#ffffff"), 2), 21.0)
# 用户截图里那几行：旧灰在卡片底上不到 4.5，新的要到 6 以上
_old = CT.ratio("#6b7683", "#12161b")
_new = CT.ratio("#98a3b0", "#12161b")
ok("旧灰确实不达标（%.2f < 4.5）" % _old, _old < 4.5, _old)
ok("新灰过我们自定的 6.0（%.2f）" % _new, _new >= 6.0, _new)
ok("新灰在页面底上也够（%.2f）" % CT.ratio("#98a3b0", "#0b0d10"),
   CT.ratio("#98a3b0", "#0b0d10") >= 6.0)
# 层级还要分得出来：主文字 > 次要 > 说明，三级亮度不能挤在一起
_l1 = CT.rel_lum(CT.parse_color("#e8eaed"))
_l2 = CT.rel_lum(CT.parse_color("#b6c0cc"))
_l3 = CT.rel_lum(CT.parse_color("#98a3b0"))
ok("三级亮度是递减的（%.3f > %.3f > %.3f）" % (_l1, _l2, _l3), _l1 > _l2 > _l3)
# 半透明前景要先合成：不合成会把 50% 白的黑底算成 21:1
ok("半透明前景被合成过",
   abs(CT.ratio("rgba(255,255,255,0.5)", "#000000") - 21.0) > 3,
   CT.ratio("rgba(255,255,255,0.5)", "#000000"))
eq("does-not-care 粗体大字门槛 3.0", CT.need_ratio(24, False), 3.0)
eq("小字门槛 4.5", CT.need_ratio(12, False), 4.5)
eq("18.66px 粗体也算大字", CT.need_ratio(19, True), 3.0)
ok("verdict 说清差多少", "差" in CT.verdict("#6b7683", "#12161b", 12)[1],
   CT.verdict("#6b7683", "#12161b", 12))
ok("verdict 达标时直说够", "够" in CT.verdict("#98a3b0", "#12161b", 12)[1],
   CT.verdict("#98a3b0", "#12161b", 12))
# 建议值必须真的达标——"建议一个也不达标的颜色"比不提供更坏
_sug = CT.suggest_lighter("#12161b", 12)
ok("建议的灰自己达标（%s）" % _sug,
   _sug is not None and CT.ratio(_sug, "#12161b") >= CT.COMFORT_SMALL - 1e-9, _sug)
# 源码：变量真的换了、装饰色单独留了一档、11.5px 一处不剩
ok("页面 --fg3 提亮", "--fg3:#98a3b0" in HTML, "--fg3 未改")
ok("页面 --fg2 提亮", "--fg2:#b6c0cc" in HTML, "--fg2 未改")
ok("装饰色单独一档 --fg4", "--fg4:#6b7683" in HTML)
eq("前端不再有 11.5px 小字", JS.count("font-size:11.5px") + HTML.count("font-size:11.5px"), 0)
ok("说明字 12px 且带行高", ".field .hint{color:var(--fg3);font-size:12px" in HTML)
ok("对比度判据模块存在", (ROOT / "scripts" / "contrast.py").is_file())


# ── 2. 铺底按片型自动选 ─────────────────────────────────────────────
print("\n── 2. 三档底子按片型自动选 ──")
eq("auto 不是合成方式（不进 BED_KINDS）", CM.BED_AUTO in CM.BED_KINDS, False)
eq("默认还是 pad（手工那条路不变）", CM.BED_DEFAULT, "pad")
for raw, want in (("auto", "auto"), ("自动", "auto"), ("", "auto"),
                  ("PAD", "pad"), ("piano ", "piano"), ("pulse", "pulse"),
                  ("胡写的", "pad"), (None, "pad")):
    eq("norm_bed(%r)" % (raw,), CM.norm_bed(raw), want)
# 数据类过半 → pulse
_ed_data = {"total_sec": 6, "shots": [
    {"type": "bars", "t0": 0, "t1": 2}, {"type": "kpi", "t0": 2, "t1": 4},
    {"type": "table", "t0": 4, "t1": 6}]}
b, why, votes = CM.pick_bed(_ed_data)
eq("全是数据块 → pulse", b, "pulse")
ok("理由里写了数（%s）" % why[:40], "过半" in why and "3" in why, why)
eq("票数记全了", votes.get("score"), {"pulse": 3, "piano": 0, "pad": 0})
# 文字类过半 → piano
_ed_text = {"total_sec": 6, "shots": [
    {"type": "quote", "t0": 0, "t1": 2}, {"type": "line", "t0": 2, "t1": 4},
    {"type": "list", "t0": 4, "t1": 6}]}
b2, why2, _v2 = CM.pick_bed(_ed_text)
eq("全是文字块 → piano", b2, "piano")
ok("理由点了文字块（%s）" % why2[:30], "文字块" in why2, why2)
# 谁都没过半 → pad（三镜各一类是最常见的片子）
_ed_mix = {"total_sec": 6, "shots": [
    {"type": "title", "t0": 0, "t1": 2}, {"type": "bars", "t0": 2, "t1": 4},
    {"type": "quote", "t0": 4, "t1": 6}]}
b3, why3, _v3 = CM.pick_bed(_ed_mix)
eq("三镜各一类 → pad", b3, "pad")
ok("理由说了谁都没过半（%s）" % why3[:36], "没过半" in why3, why3)
# 一半一半不算过半：2 个数据块 + 2 个文字块
_ed_half = {"shots": [{"type": "bars"}, {"type": "kpi"}, {"type": "quote"}, {"type": "line"}]}
eq("各占一半不算过半 → pad", CM.pick_bed(_ed_half)[0], "pad")
# 陌生 type 不投票，但也不能把结论带偏
_ed_odd = {"shots": [{"type": "bars"}, {"type": "bars"}, {"type": "bogus"}]}
eq("陌生 type 不投票，数据块 2/2 → pulse", CM.pick_bed(_ed_odd)[0], "pulse")
eq("陌生 type 在 by_type 里留痕", (CM.pick_bed(_ed_odd)[2]["by_type"] or {}).get("bogus"), 1)
eq("全是陌生 type → pad", CM.pick_bed({"shots": [{"type": "x"}]})[0], "pad")
eq("空镜表 → pad", CM.pick_bed({"shots": []})[0], "pad")
ok("空镜表的理由说了空", "空" in CM.pick_bed({"shots": []})[1])
# 真跑一次合成：3 秒片、auto → 账里三项都在
_ed_run = {"total_sec": 3.0, "style": "signal", "shots": [
    {"type": "bars", "t0": 0, "t1": 1.5}, {"type": "kpi", "t0": 1.5, "t1": 3.0}]}
_info = CM.build(_ed_run, bed="auto")
eq("auto 真跑出来的底子是 pulse", _info.get("bed"), "pulse")
eq("账里记了用户要的 auto", _info.get("bed_want"), "auto")
eq("账里标了这是自动挑的", _info.get("bed_auto"), True)
ok("账里带理由与票数", bool(_info.get("bed_why")) and isinstance(_info.get("bed_votes"), dict),
   (_info.get("bed_why"), _info.get("bed_votes")))
ok("峰值保护仍在（auto 不绕路）", "peak_guard" in _info and "peak_db" in _info)
# 手工三档不受影响
for b4 in ("pad", "piano", "pulse"):
    i4 = CM.build(_ed_run, bed=b4)
    eq("手工 %s 原样生效" % b4, (i4.get("bed"), i4.get("bed_auto")), (b4, False))
eq("胡写的值回退 pad 且写清原因",
   (CM.build(_ed_run, bed="nope").get("bed"), "回退" in (CM.build(_ed_run, bed="nope").get("bed_why") or "")),
   ("pad", True))
ok("C5 用 norm_bed 收口（不再自己写一遍回退）", "codev_music.norm_bed" in CO)
ok("页面下拉有 auto", 'value="auto"' in HTML)
ok("页面默认选中 auto", 'value="auto" selected' in HTML)
ok("payload 放行 auto", "v === 'piano' || v === 'pulse' || v === 'auto'" in JS)


# ── 3. 长句按标点断 ────────────────────────────────────────────────
print("\n── 3. 长句自动断句（不再一刀切）──")
eq("舒适长度是 40", CV.SPLIT_AT, 40)
eq("最多断三段", CV.MAX_SEGS, 3)
eq("短句不动", CV.split_long("一句话"), (["一句话"], None))
_long = ("这一镜的标题写得非常长，长到一句话念不完，得在逗号那里喘口气才行，"
         "不然一口气念完会憋得慌，而且语速只能压到很快才放得下")
_s, _tr = CV.split_long(_long)
ok("长句被切成两段以上", len(_s) >= 2, _s)
eq("字一个没丢", len("".join(_s)), len(_long))
ok("断点落在标点上（%r…）" % _s[0][-1:], _s[0][-1:] in "，。；：！？、")
eq("没触发硬切", _tr, None)
# 一句里一个标点都没有：只能按字数硬切（这一条是没办法，不是常规）
_nb = "字" * 100
_s2, _tr2 = CV.split_long(_nb)
ok("无标点长句被硬切成多段", len(_s2) >= 2, [len(x) for x in _s2])
eq("无标点也不丢字", sum(len(x) for x in _s2), 100)
ok("每段都不超过舒适长度", all(len(x) <= CV.SPLIT_AT for x in _s2), [len(x) for x in _s2])
# 太碎的相邻段会并起来：三个逗号各 2 字，不该切成三块
_short = "我，你，他，她说了一句话说得挺长的这一句其实只有十来个字"
_s3, _ = CV.split_long(_short)
ok("碎句会合并（%d 段）" % len(_s3), len(_s3) <= 2, _s3)
# 超长且段数过多：并进末段，最多三段
_many = "，".join(["这一段大概十个字左右"] * 12)
_s4, _tr4 = CV.split_long(_many)
ok("最多三段", len(_s4) <= CV.MAX_SEGS, [len(x) for x in _s4])
ok("超长段才会被截断并记原长", _tr4 is not None or all(len(x) <= CV.MAX_CHARS for x in _s4),
   (_tr4, [len(x) for x in _s4]))
# 时间按字数分：末段吃掉全部剩余，三段加起来正好等于镜长
_row = {"text": "abc", "segs": ["一二三四", "五六七八", "九十"], "t0": 2.0, "dur": 6.0}
_w = CV.seg_windows(_row)
eq("三段", len(_w), 3)
eq("起点从镜起点开始", _w[0][1], 2.0)
eq("三段时长加起来正好是镜长", round(sum(x[2] for x in _w), 6), 6.0)
ok("字数多的段分到的时长更长", _w[0][2] > _w[2][2], _w)
ok("段间无缝（下一段起点 = 上一段终点）",
   abs(_w[1][1] - (_w[0][1] + _w[0][2])) < 1e-6, _w)
eq("没有 segs 时退化成一整段",
   [(x[0], x[2]) for x in CV.seg_windows({"text": "整句", "t0": 0, "dur": 2.5})],
   [("整句", 2.5)])
# lines_for：每行都带上 segs / seg_n
_edv = {"total_sec": 9.0, "shots": [
    {"type": "title", "title": "短", "sub": "", "t0": 0, "t1": 3},
    {"type": "quote", "text": _long, "t0": 3, "t1": 9}]}
_rows = CV.lines_for(_edv)
eq("两镜两句", len(_rows), 2)
eq("短的那句一段", _rows[0].get("seg_n"), 1)
ok("长的那句多段", (_rows[1].get("seg_n") or 0) >= 2, _rows[1].get("seg_n"))
eq("原文一字不丢", _rows[1].get("text"), _long)
ok("build 用段级序号命名（不同镜不会撞同一个文件）", 'seg / ("s%02d.mp3" % seq)' in VOI)
ok("build 记了断句账", '"split_n"' in VOI and '"seg_n"' in VOI)
ok("回话说清了断句", "长句断句" in VOI)


# ── 4. 念法表跨片搬模板 ────────────────────────────────────────────
print("\n── 4. 念法表跨片搬成模板 ──")
_td = Path(tempfile.mkdtemp(prefix="p121_vt_"))
os.environ["SHUOHAO_VT_TPL_DIR"] = str(_td)
eq("模板目录认环境变量", VT.tpl_dir(), _td)
eq("中文名给短哈希 id", VT.make_id("木鱼第一季念法")[:3], "vt-")
eq("英文名给可读 id", VT.make_id("MuYu S1"), "vt-muyu-s1")
_it = VT.save("木鱼第一季念法", {"0": "续渲染", "1": "", "2": "第一百零二批"}, from_job="j1")
eq("存了 3 条", _it.get("n"), 3)
eq("其中 1 条不念", _it.get("off"), 1)
eq("要念的 2 条", _it.get("on"), 2)
eq("落盘了一个文件", len(list(_td.glob("*.json"))), 1)
_ld = VT.load(_it["id"])
eq("读回来内容一致", _ld.get("texts"), {"0": "续渲染", "1": "", "2": "第一百零二批"})
eq("读回来带来源与时间", (_ld.get("from_job"), bool(_ld.get("at"))), ("j1", True))
_ls = VT.list_templates()
eq("列表 1 个", len(_ls), 1)
eq("列表带词数", (_ls[0].get("n"), _ls[0].get("off")), (3, 1))
# 同名覆盖，不生成 v2
VT.save("木鱼第一季念法", {"0": "只留一句"})
eq("同名覆盖不新增文件", len(list(_td.glob("*.json"))), 1)
eq("同名覆盖后只剩 1 条", VT.load(_it["id"]).get("texts"), {"0": "只留一句"})
# 空表不许存（存一个空模板毫无意义，还会在列表里占位）
try:
    VT.save("空的", {})
    ok("空表存不了", False)
except ValueError as e:
    ok("空表存不了（%s）" % str(e)[:24], "念法" in str(e))
try:
    VT.save("", {"0": "x"})
    ok("没名字存不了", False)
except ValueError:
    ok("没名字存不了", True)
# id 穿越
try:
    VT.load("../../etc/passwd")
    ok("非法 id 被拦", False)
except ValueError:
    ok("非法 id 被拦", True)
# 套用：fill 只补空的，replace 才盖
_cur = {"0": "我这一片写的", "5": "本片独有"}
_new, _acct = VT.merge_into(_cur, {"0": "模板那句", "1": "模板第二条"}, mode="fill")
eq("fill 不盖已有的", _new.get("0"), "我这一片写的")
eq("fill 补了空的那条", _new.get("1"), "模板第二条")
eq("fill 的账（补 1、盖 0、留 1 是本片独有那条）",
   (_acct.get("filled"), _acct.get("overwritten"), _acct.get("keep")), (1, 0, 1))
_new2, _acct2 = VT.merge_into(_cur, {"0": "模板那句"}, mode="replace")
eq("replace 盖掉已有", _new2.get("0"), "模板那句")
eq("replace 的账", (_acct2.get("filled"), _acct2.get("overwritten")), (0, 1))
eq("本片独有的不被模板删掉", _new2.get("5"), "本片独有")
eq("删模板", VT.delete(_it["id"]), True)
eq("删完列表空", VT.list_templates(), [])
eq("删不存在的返回 False", VT.delete("vt-none"), False)


# ── 5. 模板接口（真 handler）──────────────────────────────────────
print("\n── 5. 念法模板四个动作走真接口 ──")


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


def _call(fn, jid, data):
    s = _Srv()
    fn(s, _Ctx(jid, data))
    return s


_jd = Path(tempfile.mkdtemp(prefix="p121_vtj_"))
(_jd / "audio").mkdir(parents=True, exist_ok=True)
(_jd / "edit.json").write_text(json.dumps({"shots": [{"type": "title"} for _ in range(3)]}),
                               encoding="utf-8")
(_jd / "audio" / "voice_text.json").write_text(json.dumps({
    "texts": {"0": "这一片这么念", "1": ""}, "at": "2026-12-26 21:00:00"},
    ensure_ascii=False), encoding="utf-8")
H.deps.jobs._cache["t_vtp"] = {"id": "t_vtp", "lane": "codev", "output_dir": str(_jd)}
_fv = getattr(H.Lanes_Mixin, "_h_post_job_codev_voice_tpl", None)
ok("模板接口挂得上", _fv is not None)
if _fv:
    s = _call(_fv, "t_vtp", {"list": True})
    eq("列模板走通", s.code, 200)
    eq("列模板带回本片当前表", (s.sent or {}).get("texts"), {"0": "这一片这么念", "1": ""})
    s = _call(_fv, "t_vtp", {"save": "P121 取证念法"})
    eq("存模板走通", (s.code, (s.sent or {}).get("act")), (200, "save"))
    _id = (s.sent or {}).get("item", {}).get("id")
    ok("回话说了存了几条", "2 条念法" in ((s.sent or {}).get("note") or ""),
       (s.sent or {}).get("note"))
    # 换一片：三镜，只有第 3 镜写过
    _jd2 = Path(tempfile.mkdtemp(prefix="p121_vtj2_"))
    (_jd2 / "audio").mkdir(parents=True, exist_ok=True)
    (_jd2 / "edit.json").write_text(json.dumps({"shots": [{"type": "title"} for _ in range(3)]}),
                                    encoding="utf-8")
    (_jd2 / "audio" / "voice_text.json").write_text(json.dumps({"texts": {"2": "本片写的"}},
                                                               ensure_ascii=False),
                                                    encoding="utf-8")
    H.deps.jobs._cache["t_vtp2"] = {"id": "t_vtp2", "lane": "codev", "output_dir": str(_jd2)}
    s = _call(_fv, "t_vtp2", {"apply": _id, "dry": True})
    eq("套用预览不写盘", (s.code, (s.sent or {}).get("act")), (200, "apply-dry"))
    eq("预览说会补几处", ((s.sent or {}).get("acct") or {}).get("filled"), 2)
    _disk2 = json.loads((_jd2 / "audio" / "voice_text.json").read_text(encoding="utf-8"))
    eq("盘上没动", _disk2.get("texts"), {"2": "本片写的"})
    s = _call(_fv, "t_vtp2", {"apply": _id})
    eq("真套走通", (s.code, (s.sent or {}).get("act")), (200, "apply"))
    eq("套完 3 条", (s.sent or {}).get("n"), 3)
    eq("本片原来那条没被盖掉",
       ((s.sent or {}).get("texts") or {}).get("2"), "本片写的")
    eq("模板里的两条补进来了",
       ((s.sent or {}).get("texts") or {}).get("0"), "这一片这么念")
    _disk2 = json.loads((_jd2 / "audio" / "voice_text.json").read_text(encoding="utf-8"))
    eq("真写盘了", len(_disk2.get("texts") or {}), 3)
    # 镜数不够的片：超出镜数的键不套，并报出来
    _jd3 = Path(tempfile.mkdtemp(prefix="p121_vtj3_"))
    (_jd3 / "audio").mkdir(parents=True, exist_ok=True)
    (_jd3 / "edit.json").write_text(json.dumps({"shots": [{"type": "title"}]}), encoding="utf-8")
    H.deps.jobs._cache["t_vtp3"] = {"id": "t_vtp3", "lane": "codev", "output_dir": str(_jd3)}
    s = _call(_fv, "t_vtp3", {"apply": _id, "dry": True})
    eq("超出镜数的键被跳过", ((s.sent or {}).get("acct") or {}).get("skipped"), 1)
    ok("回话说清了跳过几个", "超出这一片" in ((s.sent or {}).get("note") or ""),
       (s.sent or {}).get("note"))
    s = _call(_fv, "t_vtp3", {"delete": _id})
    eq("删模板走通", ((s.code, (s.sent or {}).get("act"))[0], (s.sent or {}).get("ok")),
       (200, True))
    s = _call(_fv, "t_vtp3", {"save": "   "})
    eq("空名字被拒", s.code, 400)
    s2 = _call(_fv, "nope", {"list": True})
    eq("任务不存在给 404", s2.code, 404)
    ok("路由登记了", "/codev/voice-tpl" in SRV)


# ── 6. 试片对比扩到声音 ────────────────────────────────────────────
print("\n── 6. 试片对比带上声音三项 ──")
_keys = [k for k, _n in TA.AGAINST_KEYS]
for k in ("voice_sec", "lufs", "zc"):
    ok("参与判定的有 %s" % k, k in _keys, _keys)
_cols = [k for _t, k, _w in TA.CMP_COLS]
for k in ("voice_sec", "lufs", "zc"):
    ok("表里有 %s 列" % k, k in _cols, _cols)
eq("量不到响度时返回两个 None", TA.measure_lufs(str(ROOT / "no-such-file.mp4")), (None, None))
eq("没有声音数据的账返回 None", TA.audio_cells(None, None), None)
_ac = TA.audio_cells(None, str(Path(tempfile.mkdtemp(prefix="p121_au_"))))
eq("空目录什么都量不到", _ac, None)
_ad = Path(tempfile.mkdtemp(prefix="p121_au2_"))
(_ad / "voice.json").write_text(json.dumps({"speech_sec": 7.5}), encoding="utf-8")
(_ad / "music.json").write_text(json.dumps({"zc": 0.0437, "bed": "pulse"}), encoding="utf-8")
_ac2 = TA.audio_cells(None, str(_ad))
eq("人声时长读得到", _ac2.get("voice_sec"), 7.5)
eq("底子过零率读得到", _ac2.get("zc"), 0.0437)
eq("底子档也带出来", _ac2.get("bed"), "pulse")
eq("没给音轨时响度仍是 None", _ac2.get("lufs"), None)
# 对比句：声音变了要算进"变了 n 项"
_v = TA.diff_verdict({"audio": {"voice_sec": 7.586, "lufs": -16.0}},
                     {"audio": {"voice_sec": 6.1, "lufs": -16.0}})
ok("人声时长变了要说出来（%s）" % _v[:40], "人声时长" in _v, _v)
_v2 = TA.diff_verdict({"audio": {"voice_sec": 7.586, "lufs": -16.0}},
                      {"audio": {"voice_sec": 7.586, "lufs": -14.2}})
ok("响度变了要说出来（%s）" % _v2[:40], "响度" in _v2, _v2)
_v3 = TA.diff_verdict({"audio": None}, {"audio": None})
ok("两边都没量声音时不算变化（%s）" % _v3[:26], "完全一致" in _v3, _v3)
ok("命令行有 --audio", '"--audio"' in (ROOT / "scripts" / "try_aspect.py").read_text(encoding="utf-8"))
ok("命令行有 --audio-dir",
   '"--audio-dir"' in (ROOT / "scripts" / "try_aspect.py").read_text(encoding="utf-8"))
ok("账里存了 audio 块", '"audio": audio_cells(audio, audio_dir)' in
   (ROOT / "scripts" / "try_aspect.py").read_text(encoding="utf-8"))


# ── 7. 按镜看：只展开出问题的 ──────────────────────────────────────
print("\n── 7. 按镜看只展开出问题的 ──")
ok("外层有 id=ctFold", 'id="ctFold"' in JS)
ok("只是改 open，不隐藏块", "el.open = isBad" in JS and "display:none" not in
   JS[JS.find("function ctOnlyBad"):JS.find("function ctOnlyBad") + 900])
ok("每块带出没出问题的标记", 'data-ctbad="${cbad}"' in JS)
ok("每块带镜号，好定位", 'data-cti="${esc(c.i)}"' in JS)
ok("有一颗只展开出问题的键", "只展开出问题的" in JS)
ok("有一颗全折起", "全折起" in JS)
ok("没问题时直说没可展开的", "都没问题" in JS)
ok("按钮不走原生 confirm（渲染器会卡死）",
   "confirm(" not in JS[JS.find("function ctOnlyBad"):JS.find("function ctOnlyBad") + 900])
ok("两个函数都导出到 LanesUI", "ctOnlyBad," in JS and "ctExpandAll," in JS)


# ── 8. 名单来源表 ─────────────────────────────────────────────────
print("\n── 8. 名单来源管理表（可一次撤多批）──")
_src = H._nosplit_sources(["续渲", "这那", "所以", "老词"],
                          {"续渲": "hand", "这那": "copy:d76d46c5",
                           "所以": "copy:d76d46c5"}, "2026-12-26 21:00:00")
eq("三个来源", len(_src), 3)
eq("手点的排最前", _src[0].get("kind"), "hand")
eq("手点 1 个", _src[0].get("n"), 1)
eq("抄来的合并成一批", (_src[1].get("src"), _src[1].get("n")), ("copy:d76d46c5", 2))
eq("来源不明单独一行", (_src[2].get("kind"), _src[2].get("n")), ("unknown", 1))
eq("整份表的时间带出来了", _src[0].get("at_file"), "2026-12-26 21:00:00")
eq("抄来的带来源片", _src[1].get("from_job"), "d76d46c5")
eq("空名单没有来源行", H._nosplit_sources([], {}), [])
# 真接口：一次撤两批
_nd = Path(tempfile.mkdtemp(prefix="p121_ns_"))
(_nd / "nosplit_block.json").write_text(json.dumps({
    "words": ["续渲", "这那", "所以", "另外"],
    "src": {"续渲": "hand", "这那": "copy:d76d46c5", "所以": "copy:d76d46c5",
            "另外": "copy:836ff678"},
    "at": "2026-12-26 21:10:00"}, ensure_ascii=False), encoding="utf-8")
H.deps.jobs._cache["t_ns2"] = {"id": "t_ns2", "lane": "codev", "output_dir": str(_nd)}
_fn = getattr(H.Lanes_Mixin, "_h_post_job_codev_nosplit_block", None)
if _fn:
    s = _call(_fn, "t_ns2", {})
    eq("只看名单也带来源表", len((s.sent or {}).get("sources") or []), 3)
    eq("只看名单带写入时间", (s.sent or {}).get("at_file"), "2026-12-26 21:10:00")
    s = _call(_fn, "t_ns2", {"undo_src": ["d76d46c5", "836ff678"], "dry": True})
    eq("多来源预览不写盘", ((s.code, (s.sent or {}).get("dry"))[0], (s.sent or {}).get("dry")),
       (200, True))
    eq("预览数对了（2+1）", ((s.sent or {}).get("preview") or {}).get("hit_n"), 3)
    _d = json.loads((_nd / "nosplit_block.json").read_text(encoding="utf-8"))
    eq("预览后盘上还是 4 个", len(_d.get("words") or []), 4)
    s = _call(_fn, "t_ns2", {"undo_src": ["d76d46c5", "836ff678"]})
    eq("真撤走通", (s.code, (s.sent or {}).get("n")), (200, 1))
    eq("撤掉三批里的三个",
       sorted((s.sent or {}).get("removed") or []), ["另外", "所以", "这那"])
    eq("手点那个没动", (s.sent or {}).get("words"), ["续渲"])
    _d = json.loads((_nd / "nosplit_block.json").read_text(encoding="utf-8"))
    eq("盘上真的只剩手点那个", _d.get("words"), ["续渲"])
    # 手点要撤必须显式写 hand
    s = _call(_fn, "t_ns2", {"undo_src": ["hand"], "dry": True})
    eq("显式写 hand 才算上它", ((s.sent or {}).get("preview") or {}).get("hit_n"), 1)
    s = _call(_fn, "t_ns2", {"undo_src": []})
    eq("空列表不当成全撤（走老路返回名单）", (s.code, (s.sent or {}).get("n")), (200, 1))
    s = _call(_fn, "t_ns2", {"undo_from": "d76d46c5"})
    eq("老的单来源路还能走", (s.code, (s.sent or {}).get("removed")), (200, []))
ok("页面有来源表渲染", "function renderNosplitSources" in JS)
ok("表里有勾选", 'type="checkbox" data-nsrc' in JS)
ok("手点那批默认不勾（防误触）", "${s.kind === 'hand' ? '' : ' checked'}" in JS)
ok("一个都没勾时什么都不做", "一个都没勾就什么都不做" in JS)
ok("撤完会顺手给补算入口", "nosplitOfferRerender(jid, '名单变了')" in JS)
ok("导出 undoNosplitSrc", "undoNosplitSrc," in JS)


# ── 9. 页面模板真拼（只抽这一批新加的两段）───────────────────────
print("\n── 9. 页面：念法模板那一行与来源表真拼 ──")


def _slice(src, start, end_marker):
    i = src.find(start)
    if i < 0:
        return ""
    j = src.find(end_marker, i)
    if j < 0:
        return ""
    return src[i:j + len(end_marker)]


_S_VT = _slice(JS, "const vtextBlock = vtRows.length ?", "</details>` : '';")
_S_VTSTATE = _slice(JS, "const vtState = {", "};")
# P192：原来用 `_slice(..., "\n  }")` 收尾 —— 那条边界写死「2 空格 + 右花括号」，
# 是 IIFE 里函数的收尾形态。lanes.js 切成 12 片平铺后收尾变成 `\n}`，`_slice` 找不到就返回空串。
# 改走 `_js.func_of`，它按这块源码自己的模块级缩进算（见 `_js.module_indent`）。
_S_SRC = _js.func_of(JS, "renderNosplitSources")
ok("念法块抽得出来", bool(_S_VT), _S_VT[:50])
ok("来源表函数抽得出来", bool(_S_SRC), _S_SRC[:50])
if _S_VT and _S_VTSTATE and _S_SRC:
    _DATA = r"""
const esc = (s) => String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;')
  .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
const job = { id: 'j9' };
const vtN = 1;
const vtRows = [ { i: 0, auto: 'a', text: 'b', state: 'set' } ];
"""
    _BODY = r"""
out = { ok: true };
const $ = (id) => null;
const vtextBlock_ = vtextBlock;
out.tplName = vtextBlock_.indexOf('id="vtTplName"') >= 0;
out.tplPick = vtextBlock_.indexOf('id="vtTplPick"') >= 0;
out.saveTpl = vtextBlock_.indexOf("saveVoiceTpl('j9',this)") >= 0;
out.applyTpl = vtextBlock_.indexOf("applyVoiceTpl('j9',this,true)") >= 0;
out.msg = vtextBlock_.indexOf('id="vtTplMsg"') >= 0;
out.sayCross = vtextBlock_.indexOf('跨片搬') >= 0;
"""
    _got, _err = _js.run_node([_DATA, _S_VTSTATE, _S_VT], _BODY)
    ok("念法块拼得通", _got is not None, _err)
    if _got:
        for k in ("tplName", "tplPick", "saveTpl", "applyTpl", "msg", "sayCross"):
            ok("念法块有 %s" % k, _got.get(k), _got)
    # 来源表：用假 DOM 捕一次 innerHTML
    _BODY2 = r"""
out = { ok: true };
const box = { innerHTML: '' };
const $ = (id) => (id === 'nosplitSrcBox' ? box : null);
renderNosplitSources('j9', [
  { src: 'hand', kind: 'hand', n: 1, words: ['续渲'] },
  { src: 'copy:d76d46c5', kind: 'copy', from_job: 'd76d46c5', n: 2, words: ['这那', '所以'] }
], '2026-12-26 21:10:00', 3);
const h = box.innerHTML;
out.rows = (h.match(/data-nsrc=/g) || []).length;
out.handUnchecked = /data-nsrc="hand"\s+style="vertical-align:-2px"/.test(h);
out.copyChecked = h.indexOf('data-nsrc="copy:d76d46c5" checked') >= 0;
out.cnt = h.indexOf('2 个来源') >= 0 && h.indexOf('共 3 个词') >= 0;
out.at = h.indexOf('2026-12-26 21:10:00') >= 0;
out.words = h.indexOf('这那、所以') >= 0;
out.btn = h.indexOf("undoNosplitSrc('j9', this, true)") >= 0;
"""
    _g2, _e2 = _js.run_node([_DATA, _S_SRC], _BODY2)
    ok("来源表跑得通", _g2 is not None, _e2)
    if _g2:
        eq("两个来源两行", _g2.get("rows"), 2)
        ok("手点那行默认不勾", _g2.get("handUnchecked"), _g2)
        ok("抄来的那行默认勾上", _g2.get("copyChecked"), _g2)
        ok("抬头写了来源数与总词数", _g2.get("cnt"), _g2)
        ok("写了整份表的时间", _g2.get("at"), _g2)
        ok("列了词", _g2.get("words"), _g2)
        ok("有撤选中的键", _g2.get("btn"), _g2)


print("\n==== P121 单测 %d 项全过 ====" % OK[0] if not OK[1]
      else "\n==== P121 单测：过 %d · 败 %d ====" % (OK[0], OK[1]))
sys.exit(1 if OK[1] else 0)
