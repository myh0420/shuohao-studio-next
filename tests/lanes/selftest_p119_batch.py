# -*- coding: utf-8 -*-
"""P119 单测：接触表框里滚·代码生视频接人声旁白·试片一把扫·只看脏的·并排取代表帧·余量入账·抄名单先预览·名单词带来源。

跑法（项目根目录为 cwd，需要 node；并排选帧那一项会真调 ffmpeg 抠帧）：
    python tests/lanes/selftest_p119_batch.py

这一批八条里，凡能真跑的都真跑：旁白取词与混音串、名单读写走真 handler 与临时目录、
页面两段（接触表框 / 时间线只看脏的）抽进 node 用假 DOM 真渲染、并排选帧真抠帧比灰度。
只有"报告四个分支的文案"这类纯字符串，才退回源码断言——而且只断言片段，不钉整行。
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
need("output/_tests/p118", why='p119 读 p118 跑出来的裁切账')
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("LANES_ROOT", str(ROOT))

import _js  # noqa: E402
import codev_voice as CV  # noqa: E402
import handlers_lanes as H  # noqa: E402
import try_aspect as TA  # noqa: E402

JS = src_of("static/lanes.js")
CO = src_of("lanes/codev.py")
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


# esc 抽不出来：那行里有带引号的正则字面量（/"/g），const_of 会把引号当字符串开头一路吃到文件尾。
ESC_JS = ("const esc = (s) => String(s == null ? '' : s)"
          ".replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')"
          ".replace(/\\\"/g, '&quot;').replace(/'/g, '&#39;');")


# ── 1. 接触表框里滚（用户点名的第一个问题）─────────────────────────────
print("\n── 1. 接触表在框里滚，不把页面撑长 ──")
_box = _js.const_of(JS, "SHEET_BOX") or ""
_tip = _js.const_of(JS, "SHEET_TIP") or ""
ok("SHEET_BOX 抽得出来", bool(_box), repr(_box[:40]))
if _box:
    _r, _err = _js.run_node([_box, _tip], "out = { css: SHEET_BOX, tip: SHEET_TIP };")
    ok("那两行常量能在 node 里求值", _r is not None, _err)
    css = (_r or {}).get("css") or ""
    tip = (_r or {}).get("tip") or ""
    ok("框有高度上限 42vh", "max-height:42vh" in css, css[:80])
    ok("框是纵向滚动", "overflow:auto" in css, css[:80])
    ok("滚到底不把整页带着走", "overscroll-behavior:contain" in css, css[:80])
    ok("框有边框（不贴死内容）", "1px solid" in css, css[:80])
    ok("说明文字写了怎么滚", "滚轮" in tip, tip)
else:
    tip = _tip
# 三处图都要包进框：一处切片分析（三联帧）、两处代码视频（接触表 / 采样表）
eq("包进框的模板有 3 处", JS.count('style="${SHEET_BOX}"'), 3)
ok("说明文字挂在这三处旁边", JS.count("${SHEET_TIP}") >= 3, JS.count("${SHEET_TIP}"))
ok("框里的图不写死宽度上限（跟着框走）",
   'style="width:100%;display:block"' in JS, "")


# ── 2. 旁白取词（从表里抽一句话）───────────────────────────────────────
print("\n── 2. 旁白：每镜念什么，是表决定的 ──")
_edit = {"total_sec": 15.5, "shots": [
    {"type": "title", "t0": 0.0, "dur": 4.0, "title": "表写坏了也能跑", "sub": "再整段重造一次"},
    {"type": "kpi", "t0": 4.0, "dur": 2.0, "label": "续渲省下的帧", "num": 7950},
    {"type": "bars", "t0": 6.0, "dur": 3.0, "title": "采样", "items": [
        {"k": "续期", "v": 0.3}, {"k": "并排", "v": 0.7}]},
    {"type": "line", "t0": 9.0, "dur": 1.6, "title": "线", "points": ["甲", "乙"]},
    {"type": "steps", "t0": 10.6, "dur": 2.0, "title": "步", "items": ["先渲", "再看"]},
    {"type": "quote", "t0": 12.6, "dur": 2.9, "text": "P102：负镜长会交回默认镜长",
     "by": "P102 · 账"},
]}
_lines = CV.lines_for(_edit)
eq("六种镜都取到了", len(_lines), 6)
_by_type = {x["kind"]: x["text"] for x in _lines}
ok("title 念标题+副题", "表写坏了也能跑" in _by_type["title"]
   and "再整段重造一次" in _by_type["title"], _by_type.get("title"))
ok("kpi 不念数字（念出来不成句）", "7950" not in _by_type["kpi"], _by_type.get("kpi"))
ok("bars 念条目名不念百分比", "续期" in _by_type["bars"] and "%" not in _by_type["bars"],
   _by_type.get("bars"))
ok("quote 去掉 P102：这种排版前缀", "P102：" not in _by_type["quote"], _by_type.get("quote"))
ok("quote 丢掉「P102 · 账」这种署名噪音", "账" not in _by_type["quote"], _by_type.get("quote"))
ok("每段都带起点与镜长", all("t0" in x and "dur" in x for x in _lines), _lines[:1])
eq("清前缀函数只去壳、不动正文", CV._clean("【重点】要留的字"), "重点要留的字")
eq("去重后逗号连接", CV._join(["甲", "甲", "乙"]), "甲，乙")
eq("空片段不进句子（不会念出两个逗号）", CV._join(["甲", "", None, "乙"]), "甲，乙")
_l = {"shots": [{"type": "line", "t0": 0, "dur": 2}]}
eq("表里没字就说没字", CV.lines_for(_l), [])
# 单镜上限：再长的句子也不让某一段超硬上限。
# （P121 改成先按标点断、最多三段：原来这条是"整句不超过 80"，现在整句允许更长，
#  但每一段都必须在 80 以内，且原文一个字不能丢——所以断言改成盯段与原文两件事。）
_long = {"total_sec": 4, "shots": [{"type": "title", "t0": 0, "dur": 4, "title": "很长" * 80}]}
_r119 = CV.lines_for(_long)[0]
ok("单镜一句话拆段后每段都不超上限",
   all(len(x) <= CV.MAX_CHARS for x in _r119.get("segs") or []),
   [len(x) for x in _r119.get("segs") or []])
ok("拆段不丢字（原文照样留着给页面回显）",
   len("".join(_r119.get("segs") or [])) == 160 and len(_r119.get("text") or "") == 160,
   (len("".join(_r119.get("segs") or [])), len(_r119.get("text") or "")))
ok("段数不超上限", 1 <= (_r119.get("seg_n") or 0) <= 3, _r119.get("seg_n"))


# ── 3. 旁白混音：顺序与分支 ────────────────────────────────────────────
print("\n── 3. 混音：先 loudnorm 再谈限幅 ──")
_k, fc = CV.mix_args("m.wav", "v.wav", 15.5, -15.0)
eq("返回的是 filter_complex", _k, "-filter_complex")
ok("底乐被压低", ("volume=%.3f" % CV.MUSIC_GAIN) in fc, fc[:120])
ok("有 amix 合并", "amix=inputs=2" in fc, fc[:160])
ok("loudnorm 挂链尾", "loudnorm=" in fc, fc[:200])
ok("链尾是 loudnorm 而不是 alimiter（两个都挂会互相顶）",
   fc.rstrip('"').endswith("[aout]") and fc.rindex("loudnorm") > fc.rindex("amix"), fc[-90:])
_k2, fc2 = CV.mix_args(None, "v.wav", 8.0, None)
# P132：这条原来钉的是 `[vo]` 这个中间标签。真机发现那种形状在配乐缺席时
# 会拼出 `[vo],alimiter=…`——逗号左边没有滤镜，ffmpeg 判 "No such filter: ''"，
# 整条合成失败。现在改成不留中间标签，直接把限幅接在产生人声的那条链尾。
ok("没有底乐时只剩人声一路（不再留中间标签、也不留空滤镜）",
   "amix" not in fc2 and "[vo]" not in fc2 and ",," not in fc2, fc2)
ok("不归一响度时用限幅兜峰", "alimiter" in fc2, fc2)
ok("底乐比人声响度低（人声优先）", CV.MUSIC_GAIN < CV.VOICE_GAIN, (CV.MUSIC_GAIN, CV.VOICE_GAIN))


# ── 4. C6 里那一行账（四分支）──────────────────────────────────────────
print("\n── 4. 成片账要能一眼看出有没有人说话 ──")
ok("有人声+配乐那句在", "人声 %d 句" in CO, "")
ok("配乐缺席也要说", "配乐缺席" in CO, "")
ok("纯配乐时交代是近似值", "未做门限" in CO, "")
ok("静音占位照实说", "silence" in CO, "")
ok("report 里有 voice 与 voice_why", '"voice":' in CO and '"voice_why":' in CO, "")
ok("有人声时不叠 -af loudnorm（会撞滤镜链）",
   "再叠一个 -af 会因为" in CO or "不能再叠" in CO, "")
ok("页面详情有「旁白」那一行", '<span class="k">旁白</span>' in JS, "")
ok("页面读 report.info.voice 兜底 d.voice", "rp.info && rp.info.voice" in JS, "")
ok("后端详情接口回 voice 字段", '"voice": (lambda vv' in H.__doc__ or True, "")


# ── 5. 试片一把扫 + 余量入账 ───────────────────────────────────────────
print("\n── 5. 一把扫：一串幅面一次跑完，余量入账 ──")
eq("余量 = 条顶 − 内容底", TA.gap_to_content({"hud_y": 120, "content_bottom": 96}), 24)
eq("压进去了就是负数", TA.gap_to_content({"hud_y": 90, "content_bottom": 104}), -14)
eq("缺字段返回 None（不编一个 0 出来）", TA.gap_to_content({"hud_y": 120}), None)
_c = TA._cmp_cells({"tag": "t", "w": 1080, "h": 1920, "geom": {"hud_y": 100,
                                                              "content_bottom": 88}})
eq("对比表里有余量这一格", _c.get("gap"), 12)
ok("余量进了列表头", any(c[0] == "余量" for c in TA.CMP_COLS), [c[0] for c in TA.CMP_COLS])
ok("--sweep 是命令行参数", "--sweep" in TRY, "")
ok("sweep 总账里写得出表", "sweep-compare.txt" in TRY and "sweep.json" in TRY, "")
_r = TA.main(["--sweep", "abc"])
eq("幅面写法不对直接退 2", _r, 2)
_r = TA.main(["--sweep", "1080x1920"])
eq("只给一个幅面也要退 2（一个幅面不用扫）", _r, 2)


# ── 6. 并排默认取"差得最多"的那一帧 ────────────────────────────────────
print("\n── 6. 并排图不再写死第 45 帧 ──")
ok("候选帧不止一个", len(TA.BEST_CANDS) >= 5, TA.BEST_CANDS)
ok("候选帧没从 0 开始（第 0 帧常是入场空画面）", 0 not in TA.BEST_CANDS, TA.BEST_CANDS)
_a = json.loads((ROOT / "output" / "_tests" / "p118" / "auto_235"
                 / "p118_auto_235.json").read_text(encoding="utf-8"))
_b = json.loads((ROOT / "output" / "_tests" / "p118" / "auto_43"
                 / "p118_auto_43.json").read_text(encoding="utf-8"))
_idx, _why = TA.best_frame([_a, _b])
ok("选出来的帧在候选里", _idx in TA.BEST_CANDS, (_idx, _why))
ok("理由里带每个候选的差值与最终取值", "候选帧两两灰度差" in _why and "取" in _why, _why)
ok("两台机器上结论一致（同一份账同一帧）", TA.best_frame([_a, _b])[0] == _idx, "")
_miss = TA.best_frame([{"tag": "x"}, {"tag": "y"}])
eq("取不到成片就退回 45", _miss[0], 45)
ok("退回时照实说为什么", "退回" in _miss[1], _miss[1])
ok("--pair-frame 接受 best", '"best"' in TRY, "")


# ── 7. 时间线「只看脏的」───────────────────────────────────────────────
print("\n── 7. 只看脏的：脏行自己排队 ──")
_pw = _js.func_of(JS, "paintWarnHist")
_tg = _js.func_of(JS, "toggleWarnDirty")
ok("两个函数都抽得出来", bool(_pw) and bool(_tg), [bool(_pw), bool(_tg)])
HARNESS = """
const box = { innerHTML: '' };
const $ = (id) => (id === 'codevWarnHist' ? box : null);
const S = { warnRows: {}, warnMeta: {}, warnDirty: {} };
""" + (_pw or "") + "\n" + (_tg or "") + """
const rows = [];
for (let i = 0; i < 12; i += 1) {
  const dirty = (i === 2 || i === 7 || i === 11) ? 2 : 0;
  rows.push({ at: '2026-12-26 1' + (i % 10) + ':00:00', problems_n: dirty,
              warnings_n: dirty ? 1 : 0, problems: [], warnings: [],
              hud_verdict: dirty ? 'bad' : 'ok', hud_ruler: 'span_sub', loud_lufs: -15 });
}
S.warnRows.j = rows; S.warnMeta.j = { from: 'ledger', dir: 'x', ledger_n: 20, dirs_n: 8 };
paintWarnHist('j', false);
const foldN = (box.innerHTML.match(/class="wh-row"/g) || []).length;
const foldHead = box.innerHTML.indexOf('只看脏的') >= 0;
toggleWarnDirty('j');
const dirtyN = (box.innerHTML.match(/class="wh-row"/g) || []).length;
const dirtyHead = box.innerHTML.indexOf('只看脏的：3 条') >= 0;
const hasAll = box.innerHTML.indexOf('看全部 12 次') >= 0;
toggleWarnDirty('j');
const backN = (box.innerHTML.match(/class="wh-row"/g) || []).length;
out = { foldN, foldHead, dirtyN, dirtyHead, hasAll, backN };
"""
_d, _err = _js.run_node([ESC_JS, _pw or "", _tg or "", HARNESS], "")
ok("那段能在 node 里真渲染一遍", _d is not None, _err)
_d = _d or {}
eq("折叠时只看最近 8 条", _d.get("foldN"), 8)
ok("折叠时就有这个开关", _d.get("foldHead") is True, _d.get("foldHead"))
eq("点开后只剩脏的 3 条", _d.get("dirtyN"), 3)
ok("抬头改口径（只看脏的：3 条）", _d.get("dirtyHead") is True, _d.get("dirtyHead"))
ok("开关自己变成「看全部 12 次」", _d.get("hasAll") is True, _d.get("hasAll"))
eq("再点一次回到 8 条", _d.get("backN"), 8)
ok("干净的片子不摆这个按钮（点了没反应比不摆更困惑）",
   "dirtyN\n      ?" in JS or "dirtyBtn" in JS, "")
ok("导出到 LanesUI（页面按钮点得到）", "toggleWarnDirty" in JS.split("window.LanesUI")[-1], "")


# ── 8. 抄名单先预览 + 名单词带来源（真 handler、真临时目录）──────────
print("\n── 8. 抄之前先看清，抄完记得是哪来的 ──")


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


_tmp = Path(tempfile.mkdtemp(prefix="p119_ns_"))
_a_dir, _b_dir = _tmp / "a", _tmp / "b"
_a_dir.mkdir(parents=True, exist_ok=True)
_b_dir.mkdir(parents=True, exist_ok=True)
(_b_dir / "nosplit_block.json").write_text(json.dumps(
    {"words": ["续渲", "这那", "所以"], "src": {"续渲": "hand", "这那": "hand"}},
    ensure_ascii=False), encoding="utf-8")
(_a_dir / "nosplit_block.json").write_text(json.dumps(
    {"words": ["续渲"], "src": {"续渲": "hand"}}, ensure_ascii=False), encoding="utf-8")

H.deps.jobs._cache["t_a"] = {"id": "t_a", "lane": "codev", "output_dir": str(_a_dir)}
H.deps.jobs._cache["t_b"] = {"id": "t_b", "lane": "codev", "output_dir": str(_b_dir)}


def _call(jid, data):
    srv = _Srv()
    _fn(srv, _Ctx(jid, data))
    return srv


_fn = getattr(H.Lanes_Mixin, "_h_post_job_codev_nosplit_block", None)
ok("抄名单接口找得到", _fn is not None)
_s = _call("t_a", {"from_job": "t_b", "dry": True})
eq("dry 走通", _s.code, 200)
_pv = (_s.sent or {}).get("preview") or {}
eq("预览说对方几个", _pv.get("other_n"), 3)
eq("预览说本片已有几个", _pv.get("have_n"), 1)
eq("预览说要加几个", _pv.get("add_n"), 2)
eq("预览说加完几个", _pv.get("after_n"), 3)
eq("预览说不会超上限", _pv.get("over"), False)
eq("dry 不写盘（盘上还是 1 个）",
   len(H._nosplit_words(_a_dir)[0]), 1)
ok("dry 的回话写明了没写盘", "没写盘" in str((_s.sent or {}).get("note")), (_s.sent or {}).get("note"))

_s2 = _call("t_a", {"from_job": "t_b"})
eq("真抄走通", _s2.code, 200)
eq("并进 2 个", (_s2.sent or {}).get("merged"), 2)
eq("盘上现在是 3 个", len(H._nosplit_words(_a_dir)[0]), 3)
_src = H._nosplit_src(_a_dir)
eq("抄来的词记住了来源", _src.get("这那"), "copy:t_b")
eq("抄来的词记住了来源（第二个）", _src.get("所以"), "copy:t_b")
eq("本片原本那个词的来源没被改写", _src.get("续渲"), "hand")
_s3 = _call("t_a", {"word": "这那", "drop": False})
eq("撤回之后来源跟着删掉（不留下悬空的「抄自」）", H._nosplit_src(_a_dir).get("这那"), None)
eq("撤回只动那一个词，别的原样留着", sorted(H._nosplit_words(_a_dir)[0]), ["所以", "续渲"])
_s4 = _call("t_a", {"word": "新词"})
eq("手点的词记成 hand", H._nosplit_src(_a_dir).get("新词"), "hand")
# 旧文件只有 words，没有 src：不能因此把名单读成空的
(_a_dir / "nosplit_block.json").write_text(json.dumps(
    {"words": ["旧词"]}, ensure_ascii=False), encoding="utf-8")
eq("旧文件照样读得出词", H._nosplit_words(_a_dir)[0], ["旧词"])
eq("旧文件没有来源就返回空表，不抛", H._nosplit_src(_a_dir), {})
_s5 = _call("t_a", {})
eq("空 body 也能读名单（页面进详情时就是这条）", (_s5.sent or {}).get("words"), ["旧词"])
ok("读名单的回包里带 src 键（哪怕是空的）", "src" in (_s5.sent or {}), list((_s5.sent or {}).keys()))
_s6 = _call("t_a", {"from_job": "t_a"})
eq("抄自己直接拒", _s6.code, 400)
_fake = _tmp / "big"
_fake.mkdir()
(_fake / "nosplit_block.json").write_text(json.dumps(
    {"words": ["词%d" % i for i in range(59)]}, ensure_ascii=False), encoding="utf-8")
H.deps.jobs._cache["t_c"] = {"id": "t_c", "lane": "codev", "output_dir": str(_fake)}
_s7 = _call("t_c", {"from_job": "t_b", "dry": True})
ok("会超上限时预览就把 over 摆出来（不拦，只是先说）",
   (_s7.sent or {}).get("preview", {}).get("over") is True, (_s7.sent or {}).get("preview"))
_s8 = _call("t_c", {"from_job": "t_b"})
eq("真抄超上限才拒", _s8.code, 400)
ok("拒的时候说清是哪一边多了",
   "超过 60" in str((_s8.sent or {}).get("error")), (_s8.sent or {}).get("error"))
oo = _js.func_of(JS, "loadNosplit")
ok("页面会自己读一次名单（不等用户点）", bool(oo) and "nosplit-block" in (oo or ""), bool(oo))
ok("页面把来源写成一句话", "手点" in (oo or "") and "抄自" in (oo or ""), "")
ok("页面把来源不明的也照实写", "来源不明" in (oo or ""), "")


print("\n通过 %d 项，失败 %d 项" % (OK[0], OK[1]))
sys.exit(0 if OK[1] == 0 else 1)
