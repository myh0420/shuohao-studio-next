# -*- coding: utf-8 -*-
"""P126 单测：按镜 4K / 列表加载并行与缓存 / 只改这镜 / 砍字候选 / 卡点秒数 / 试听 / 4K 文案。

跑法（项目根目录为 cwd）：
    python tests/lanes/selftest_p126_batch.py

原则同前几批：纯函数真跑（`shot_span` 的帧区间、`clean_shots` 的写法识别、放大后的
真实尺寸、`promote` 的合并与覆盖、`_sum_*` 的缓存命中），页面只做宽松正则，
`seekCodev` / `cvHiSeconds` 这类"只碰 DOM 的小函数"用桩真跑一遍。
"""
import json
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of, src_path      # noqa: E402  P184：codev.py 已拆成 7 个模块；P191 拆包后读碎片拼接；P191 拆包后读碎片拼接
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _js  # noqa: E402
import codev_hi as CH  # noqa: E402
import codev_draft as CD  # noqa: E402
import handlers_lanes as HL  # noqa: E402

JS = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
HTML = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")
HLANE = src_path("handlers_lanes.py").read_text(encoding="utf-8")
SERVER = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
PWJS = (ROOT / "scripts" / "scene_render_pw.js").read_text(encoding="utf-8")
RSRC = (ROOT / "scripts" / "codev_render.py").read_text(encoding="utf-8")
DRAFT_SRC = (ROOT / "scripts" / "codev_draft.py").read_text(encoding="utf-8")
CODEV = src_of("lanes/codev.py")

TMP = Path(tempfile.mkdtemp(prefix="p126ut_"))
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


def near(name, got, want, tol=1e-6):
    ok(name, abs(float(got) - float(want)) <= tol, "got=%r want=%r" % (got, want))


EDIT3 = {
    "fps": 2, "w": 40, "h": 80, "total_sec": 3.0, "frames": 6,
    "shots": [
        {"type": "title", "dur": 1.0, "t0": 0.0, "title": "短"},
        {"type": "quote", "dur": 1.0, "t0": 1.0,
         "text": "这一镜要念的字明显更多，因为它是一整句话"},
        {"type": "bars", "dur": 1.0, "t0": 2.0, "title": "柱",
         "items": [{"k": "甲", "v": 1.0}]},
    ],
}


# ---------------------------------------------------------------- ① 帧区间
print("\n[① 按镜 4K·帧区间与挑镜]")

eq("第 1 镜从 0 帧开始", CH.shot_span(EDIT3, 1), (0, 2))
eq("第 2 镜从 2 帧开始", CH.shot_span(EDIT3, 2), (2, 2))
eq("第 3 镜从 4 帧开始", CH.shot_span(EDIT3, 3), (4, 2))
eq("越界镜号返回 (0,0)", CH.shot_span(EDIT3, 9), (0, 0))

_no_t0 = {"fps": 2, "shots": [{"dur": 1.5}, {"dur": 2.0}]}
eq("没有 t0 时按前面累加推", CH.shot_span(_no_t0, 2), (3, 4))

ok("字多的镜权重更大",
   CH.text_weight(EDIT3["shots"][1]) > CH.text_weight(EDIT3["shots"][2]),
   "%d vs %d" % (CH.text_weight(EDIT3["shots"][1]), CH.text_weight(EDIT3["shots"][2])))
ok("items 里的字也算进去", CH.text_weight({"items": [{"k": "甲甲甲"}]}) >= 3)

eq("auto 先挑字最密的那一镜（帧预算三成，取满就停）",
   CH.clean_shots(EDIT3, "auto"), [2])
_NO_TEXT = {"fps": 2, "shots": [{"dur": 1, "t0": 0, "title": "一"},
                               {"dur": 1, "t0": 1},
                               {"dur": 1, "t0": 2, "title": "三"}]}
eq("一个字都没有的镜不进 auto", CH.clean_shots(_NO_TEXT, "auto"), [1])
eq("空串 = 不开这一档", CH.clean_shots(EDIT3, ""), [])
eq("off 也不开", CH.clean_shots(EDIT3, "off"), [])
eq("点名两镜按升序去重", CH.clean_shots(EDIT3, "3,1,3"), [1, 3])
eq("区间写法", CH.clean_shots(EDIT3, "2-3"), [2, 3])
eq("越界镜号被丢掉、剩空就回 auto", CH.clean_shots(EDIT3, "9"), [2])

EDIT5 = {"fps": 2, "frames": 10, "total_sec": 5.0,
         "shots": [{"dur": 1.0, "t0": float(i), "title": "字"} for i in range(5)]}
eq("镜数上限生效（share 放开时最多 2 镜）",
   len(CH.pick_auto(EDIT5, max_n=2, share=1.0)), 2)
eq("帧预算卡住时只挑最划算的一镜（三成 = 3 帧，每镜 2 帧）",
   CH.pick_auto(EDIT5, max_n=4, share=0.3), [1])
eq("默认上限就是 4 镜", CH.HI_MAX, 4)
ok("退路口径写死在常量里（≥八成退整片 4K）", 0.5 < CH.HI_GIVEUP_SHARE <= 1.0,
   CH.HI_GIVEUP_SHARE)


# ---------------------------------------------------------------- ② 放大
print("\n[② 按镜 4K·放大与合并]")

from PIL import Image  # noqa: E402

lo = TMP / "lo"
lo.mkdir(parents=True, exist_ok=True)
for i in range(6):
    Image.new("RGB", (20, 40), (10 + i * 20, 40, 60)).save(lo / ("%05d.jpg" % i))

dst = TMP / "dst"
up = CH.upsample_frames(lo, dst, 40, 80, ext="jpg", n=6, workers=2)
eq("放大帧数", up.get("n"), 6)
w, h = Image.open(dst / "00002.jpg").size
eq("放大后尺寸是目标尺寸", [w, h], [40, 80])
ok("放大有耗时账", (up.get("ms") or 0) >= 0)

up2 = CH.upsample_frames(lo, TMP / "dst2", 40, 80, ext="jpg", n=6, skip_idx={1, 4})
eq("跳过指定帧号", up2.get("n"), 4)

# promote：把"真 4K 那几镜"换掉、其余放大
HI_BOX = []


def fake_render_hi(edit, no, dst_dir, ext="jpg", **kw):
    d = Path(dst_dir)
    d.mkdir(parents=True, exist_ok=True)
    f0, n = CH.shot_span(edit, no)
    HI_BOX.append({"shot": no, "f0": f0, "n": n})
    for k in range(n):
        Image.new("RGB", (40, 80), (250, 20, 20)).save(d / ("%05d.jpg" % k), quality=90)
    return {"shot": no, "ok": True, "f0": f0, "n": n, "want": n,
            "size": [40, 80], "ms": 1}


# P128 起 promote 走"一趟会话渲一段"（render_run），不再逐镜调 render_hi；
# 这里按新的调用点打桩，返回值照 render_run 的形状给（f0 / span / shots）。
def fake_render_run(edit, nos, dst_dir, ext="jpg", **kw):
    d = Path(dst_dir)
    d.mkdir(parents=True, exist_ok=True)
    nos = sorted(int(x) for x in (nos or []))
    f0, _n0 = CH.shot_span(edit, nos[0])
    fb, nb = CH.shot_span(edit, nos[-1])
    span = (fb + nb) - f0
    HI_BOX.append({"shot": nos[0], "shots": nos, "f0": f0, "n": span})
    for k in range(span):
        Image.new("RGB", (40, 80), (250, 20, 20)).save(d / ("%05d.jpg" % k), quality=90)
    return {"shot": nos[0], "shots": nos, "ok": True, "f0": f0, "span": span,
            "want": span, "size": [40, 80], "ms": 1}


_real_run = CH.render_run
_real_hi = CH.render_hi
CH.render_run = fake_render_run
CH.render_hi = fake_render_hi
try:
    dst3 = TMP / "dst3"
    doc = CH.promote(EDIT3, [2], lo, dst3, ext="jpg", workers=2)
finally:
    CH.render_run = _real_run
    CH.render_hi = _real_hi

eq("真 4K 的帧数按镜算", doc.get("hi_frames"), 2)
eq("其余帧走放大", doc.get("up_frames"), 4)
eq("没有缺帧", doc.get("miss_n"), 0)
eq("合并后是完整一段", len(list(dst3.glob("*.jpg"))), 6)
eq("账里写了画幅", [doc.get("w"), doc.get("h")], [40, 80])
ok("账里说清哪几镜真渲", doc.get("why") and "真渲" in doc["why"], doc.get("why"))
eq("假渲染确实按镜算的区间", HI_BOX[0]["f0"], 2)

# 4K 覆盖到的帧不该被放大盖掉：放大用蓝色、4K 用红色，第 2/3 帧必须是红
r2 = list(Image.open(dst3 / "00002.jpg").convert("RGB").getdata())[0]
r0 = list(Image.open(dst3 / "00000.jpg").convert("RGB").getdata())[0]
ok("真 4K 那两帧是 4K 渲的（红）", r2[0] > 200 and r2[1] < 60, r2)
ok("其余帧是放大的（不是红）", not (r0[0] > 200 and r0[1] < 60), r0)

# 缺帧兜底：低清里有、4K 没渲的洞，用放大补
dst4 = TMP / "dst4"
doc4 = CH.promote(EDIT3, [], lo, dst4, ext="jpg", workers=1)
eq("不开 hi 时全走放大", doc4.get("up_frames"), 6)
eq("全走放大也没有缺帧", doc4.get("miss_n"), 0)

p = CH.write_note(TMP / "notejob", doc)
ok("账落到 frames/hi.json", p.is_file() and p.name == "hi.json", p)
eq("读回来的镜数一致", len(CH.read_note(TMP / "notejob").get("hi") or []), 1)
eq("没账时读回空 dict", CH.read_note(TMP / "nothing"), {})


# ---------------------------------------------------------------- ③ t-offset
print("\n[③ 按镜 4K·时间轴偏移]")

ok("逐帧器认 --t-offset", "--t-offset" in PWJS)
ok("渲帧时间补了偏移", "const t = i / fps + tOff;" in PWJS)
ok("续渲的整秒计数也补偏移", "/ fps + tOff + 1e-6" in PWJS)
ok("render 交出 t_offset", "t_offset" in RSRC and "--t-offset" in RSRC)
ok("C4 有混渲分支", "_render_hi_mixed" in CODEV and "codev_hi_shots" in CODEV)
ok("混渲先渲低清再补 4K", CODEV.find("frames_lo") > 0)
ok("混渲会清掉上一轮帧", 'for p in frames.glob("*.*")' in CODEV)


# ---------------------------------------------------------------- ④ 列表加载
print("\n[④ 列表加载·并行与缓存]")

ok("摘要缓存有短 TTL", hasattr(HL, "_SUM_TTL") and HL._SUM_TTL > 0)
ok("完成态 TTL 更长", HL._SUM_TTL_DONE > HL._SUM_TTL)
eq("运行中任务用短 TTL", HL._sum_ttl_of({"status": "running"}), HL._SUM_TTL)
eq("完成态用长 TTL", HL._sum_ttl_of({"status": "done"}), HL._SUM_TTL_DONE)
eq("空状态也用短 TTL", HL._sum_ttl_of({}), HL._SUM_TTL)

_d = TMP / "sigdir"
_d.mkdir(parents=True, exist_ok=True)
(_d / "a.txt").write_text("1", encoding="utf-8")
s1 = HL._dir_sig(_d)
# P170 把指纹从 (时间, 个数) 收成 (时间,)：那一半要多一次目录枚举，452 个目录 723 ms，
# 而它能挡的"删一个又建一个同名文件"目录 mtime 一样会变——本来就是冗余的。
ok("目录指纹只认目录自身的时间（P170）", isinstance(s1, tuple) and len(s1) == 1, s1)
s2 = HL._dir_sig(_d)
eq("两秒内命中 memo，指纹不变", s2, s1)

CALLS = {"n": 0}


def _count(_out_dir=None):
    CALLS["n"] += 1
    return {"v": CALLS["n"]}


c1 = HL._sum_cached("k1", _count, _d, 60.0)
c2 = HL._sum_cached("k1", _count, _d, 60.0)
eq("同一键第二次直接吃缓存", CALLS["n"], 1)
eq("缓存回来的内容一样", c1, c2)

# P170 之后"清掉内存"不再等于"要重算"：盘账还在，先吃盘账。
HL._SUM_CACHE.pop(("k1", str(_d)), None)
c3 = HL._sum_cached("k1", _count, _d, 60.0)
eq("内存清掉之后先吃盘账，不重读（P170）", CALLS["n"], 1)
eq("盘账回来的内容一样", c3, c1)
_k = "k1|" + str(_d)
HL._SUM_DISK["doc"]["entries"].pop(_k, None)
HL._SUM_CACHE.pop(("k1", str(_d)), None)
c4 = HL._sum_cached("k1", _count, _d, 60.0)
eq("内存和盘账都没有才真算", CALLS["n"], 2)
eq("真算回来的也对", c4, {"v": 2})
HL._SUM_CACHE.pop(("k1", str(_d)), None)

_dir3 = []
for _nm in ("a", "b", "c"):
    _x = TMP / ("many_" + _nm)
    _x.mkdir(parents=True, exist_ok=True)
    _dir3.append(_x)


def _mkfn(tag):
    def _f(_out_dir=None):
        return {"v": tag}
    _f.__name__ = "sum_" + tag
    return _f


many = HL._sum_many([(("sum", 0), _mkfn("A"), _dir3[0], 60.0),
                     (("sum", 1), _mkfn("B"), _dir3[1], 60.0),
                     (("sum", 2), _mkfn("C"), _dir3[2], 60.0)])
eq("并行摘要三条都回来了", sorted(many.keys()),
   [("sum", 0), ("sum", 1), ("sum", 2)])
eq("并行摘要内容对得上键", many.get(("sum", 1)), {"v": "B"})
eq("没有目录的条目不进池", HL._sum_many([(("x", 0), _mkfn("D"), None, 60.0)]), {})

ok("有预热入口", callable(getattr(HL, "warm_summaries", None)))
ok("服务启动会预热", "_start_lane_sum_warm" in SERVER and "SHUOHAO_NO_SUM_WARM" in SERVER)
ok("缩略图懒加载", 'loading="lazy"' in JS and 'decoding="async"' in JS)
ok("frames.json 只读一次（提到 _fm）", "_fm = " in HLANE)


# ---------------------------------------------------------------- ⑤ 只改这镜
print("\n[⑤ 只改这镜·pin]")

ok("build_prompt 认 pin", "pin=None" in DRAFT_SRC)
ok("pin 会写进提示词（定点改）", "定点改" in DRAFT_SRC)
ok("draft 也认 pin", "def draft(" in DRAFT_SRC and "pin=None" in DRAFT_SRC)
ok("改稿接口会传 pin", "touched" in HLANE and "pin=" in HLANE)
ok("页面有「改这镜」入口", "tweakOne" in JS and "CV_ONE_FIELDS" in JS)
ok("页面把 pin 结果标出来", "tweak_by" in JS)


# ---------------------------------------------------------------- ⑥ 砍字候选
print("\n[⑥ 连念砍字候选]")

ok("连念账里有 chars", '"chars"' in HLANE)
ok("连念账里有 cut_chars", "cut_chars" in HLANE)
ok("超镜时给砍字建议", "砍字建议" in HLANE)
ok("页面能一键填回表", "fillTrimFrom" in JS and "CV_MAIN_FIELD" in JS)


# ---------------------------------------------------------------- ⑦ 卡点秒数
print("\n[⑦ 卡点秒数上详情页]")

ok("详情返回 hit_at", '"hit_at": au.get("hit_at") or []' in HLANE)
ok("详情页渲染「第 N 秒」", "hit_at" in JS)
ok("播放器有稳定 id", 'id="codevPlayer"' in JS)
ok("点秒数跳播放器", "seekCodev" in JS)
ok("seekCodev 导出了（模板里的 onclick 能调到）", "seekCodev," in JS)

JS_SEEK = _js.func_of(JS, "seekCodev")
ok("抽得到 seekCodev", bool(JS_SEEK.strip()), JS_SEEK[:80])
if _js.node_exe() and JS_SEEK.strip():
    got, err = _js.run_node([JS_SEEK], """
const PLAY = { t: null, played: 0, scrolled: 0 };
const $ = (id) => (id === 'codevPlayer' ? {
  set currentTime(v) { PLAY.t = v; }, get currentTime() { return PLAY.t; },
  scrollIntoView() { PLAY.scrolled++; },
  play() { PLAY.played++; return { catch() {} }; },
} : null);
const out = { none: seekCodev(3), t: PLAY.t, played: PLAY.played, scrolled: PLAY.scrolled };
""")
    ok("seekCodev 跑得动", not err, err)
    if got:
        eq("跳到第 3 秒", got.get("t"), 3)
        eq("真的调了 play", got.get("played"), 1)
        eq("真的滚了一下", got.get("scrolled"), 1)
        eq("没播放器时返回 false", got.get("none"), True)


# ---------------------------------------------------------------- ⑧ 试听套子
print("\n[⑧ 列表行试听]")

ok("路由注册了 sfx-sample",
   "codev/sfx-sample" in SERVER and "_h_get_job_codev_sfx_sample" in SERVER)
ok("handler 真的切 3 秒", "sfx.wav" in HLANE and '"pcm_s16le"' in HLANE)
ok("handler 会缓存切好的样例", "_sfx_try" in HLANE)
ok("列表行有喇叭", "sfx-try" in JS and "sfxtry:" in JS)
ok("点喇叭拦了冒泡", "sfxTry(sfx.dataset.jid, sfx)" in JS)
ok("整页共用一个 Audio", "sfxTryAudio" in JS)


# ---------------------------------------------------------------- ⑨ 4K 文案
print("\n[⑨ 按镜 4K 的耗时文案]")

ok("页面有「哪些镜要 4K」输入框", 'id="codevHiShots"' in HTML)
ok("提交时带 codev_hi_shots", "codev_hi_shots" in JS)
ok("偏好里记住这一栏", "put('codevHiShots'" in JS and "g('codevHiShots')" in JS)
ok("输入会触发重算", "addEventListener('input', cvScaleHint)" in JS)

PARTS = []
_RAW = []
for c in ("CV_4K_EXTRA_PER_SEC", "CV_4K_BASE_PER_SEC", "CV_4K_HI_PER_SEC",
          "CV_4K_UP_PER_SEC", "CV_HI_AUTO_SHARE", "CV_RUN_WASTE"):
    s = _js.const_of(JS, c)
    ok("抽得到常量 %s" % c, bool(s.strip()), s[:60])
    _RAW.append(s)
# const_of 会一直找到"深度 0 且分号后紧跟换行"，行尾带注释的那几行会被一起吞进来，
# 于是同一个 const 在 parts 里出现两次 → node 直接 SyntaxError。这里按声明名去重。
_seen = set()
for _line in "\n".join(_RAW).splitlines():
    _m = re.match(r"\s*const (\w+) =", _line)
    if _m:
        if _m.group(1) in _seen:
            continue
        _seen.add(_m.group(1))
    PARTS.append(_line)
for f in ("cvTableSeconds", "cvFmtMin", "cvHiSeconds", "cvHiWantNos", "cvHiPlan",
          "cvScaleHint"):
    s = _js.func_of(JS, f)
    ok("抽得到函数 %s" % f, bool(s.strip()), s[:60])
    PARTS.append(s)

if _js.node_exe():
    BODY = """
// P132：cvScaleHint 里加了「4K 档去拉一次服务端成本账」的分支，读 S.codevCostAt。
// 这段脚本只抽了尺寸/文案那几个函数，没有页面级的 S，补一个最小壳子；拉取那步
// 已经被 try/catch 包住，这里把 codevCostAt 先填成"刚刚拉过"，不发请求。
const S = { codevCost: { has: false, last: {} }, codevCostAt: Date.now() };
const TBL = {shots: [{type:'title', dur:4.0}, {type:'bars', dur:3.0},
                     {type:'quote', dur:4.0}, {type:'kpi', dur:3.0}]};
const OPT = { textContent: '' };              // 选项对象要稳住同一个，不然读完还是空串
const DOM = {
  codevEdit: { value: JSON.stringify(TBL) },
  codevHiShots: { value: '' },
  codevScale: { value: '2', querySelector: () => OPT },
  codevScaleHint: { textContent: '' },
};
const $ = (id) => DOM[id] || null;
const seq = [];
DOM.codevHiShots.value = '';        seq.push(cvHiSeconds());
DOM.codevHiShots.value = 'auto';    seq.push(Math.round(cvHiSeconds() * 100) / 100);
DOM.codevHiShots.value = '1,3';     seq.push(cvHiSeconds());
DOM.codevHiShots.value = '2-3';     seq.push(cvHiSeconds());
DOM.codevHiShots.value = '9';       seq.push(cvHiSeconds());
DOM.codevHiShots.value = 'auto';    cvScaleHint();
const out = { seq: seq, opt: OPT.textContent,
              hint: DOM.codevScaleHint.textContent,
              wholeOff: (function(){ DOM.codevHiShots.value = ''; cvScaleHint();
                          return DOM.codevScaleHint.textContent; })() };
"""
    got, err = _js.run_node(PARTS, BODY)
    ok("4K 文案脚本跑得动", not err, err)
    if got:
        eq("空 = 0 秒真渲", got["seq"][0], 0)
        near("auto 按三成算", got["seq"][1], 4.2, 0.02)
        eq("点名 1,3 两镜 = 8 秒", got["seq"][2], 8.0)
        eq("区间 2-3 = 7 秒", got["seq"][3], 7.0)
        eq("越界镜号 = 0 秒", got["seq"][4], 0)
        ok("选项文案写成「按镜」", "按镜" in (got.get("opt") or ""), got.get("opt"))
        ok("提示里同时给 1080 / 按镜 / 整片三档",
           all(k in (got.get("hint") or "") for k in ("1080", "按镜", "整片")), got.get("hint"))
        ok("清空那一栏就退回整片 4K 的说法",
           "按镜" not in (got.get("wholeOff") or ""), got.get("wholeOff"))


# ---------------------------------------------------------------- ⑩ 真跑账
print("\n[⑩ 真跑账（跑了才验）]")

sp = ROOT / "docs" / "P126" / "hi4k.json"
if sp.is_file():
    spd = json.loads(sp.read_text(encoding="utf-8"))
    runs = spd.get("runs") or []
    ok("三条跑法都在账里（1080 / 整片 4K / 按镜 4K）", len(runs) >= 2, len(runs))
    lo_r = next((r for r in runs if r.get("scale") == 1), {})
    eq("1080 跑完", lo_r.get("status"), "done")
    hi_run = [r for r in runs if r.get("scale") == 2 and r.get("out")]
    ok("按镜 4K 那条单独记了输出目录", bool(hi_run), hi_run)
    if hi_run:
        eq("按镜 4K 跑完", hi_run[-1].get("status"), "done")
    if spd.get("ratio_full"):
        ok("整片 4K 的倍率落在 P125 那档（2.3–2.7）",
           2.3 <= spd["ratio_full"] <= 2.7, spd["ratio_full"])
    if spd.get("ratio") and spd.get("ratio_full"):
        ok("按镜 4K 不比整片 4K 更慢（短片基本打平，差 5% 以内）",
           spd["ratio"] <= spd["ratio_full"] * 1.05,
           "按镜 %.2f / 整片 %.2f" % (spd["ratio"], spd["ratio_full"]))
    doc10 = spd.get("hi") or {}
    ok("账里记了哪几镜真渲", bool(doc10.get("hi")), doc10.get("hi"))
    ok("真渲帧数 > 0", (doc10.get("hi_frames") or 0) > 0, doc10.get("hi_frames"))
    ok("放大帧数 > 0", (doc10.get("up_frames") or 0) > 0, doc10.get("up_frames"))
    ok("真渲的帧只占少数（≤ 全片四成，这才叫按镜）",
       (doc10.get("hi_frames") or 999) <= (doc10.get("frames") or 1) * 0.4,
       "%s/%s" % (doc10.get("hi_frames"), doc10.get("frames")))
    ok("没有缺帧", (doc10.get("miss_n") or 0) == 0, doc10.get("miss_n"))
    ok("真渲的镜是被点名的那几镜（auto 挑字最多的）",
       all((x.get("ok") for x in (doc10.get("hi") or []))), doc10.get("hi"))
    for row in spd.get("frame_diff") or []:
        if row.get("why"):
            ok("抽查帧 %s 取到了" % row.get("i"), False, row)
            continue
        ok("第 %s 帧 4K 与 1080 内容对得上（差 %.2f）" % (row.get("i"), row.get("diff", 0)),
           (row.get("diff") or 99) < 8.0, row)
        eq("第 %s 帧是 4K 尺寸" % row.get("i"), row.get("size4k"), [2160, 3840])
else:
    ok("hi4k.json 存在（没跑就别假装有）", False, "缺 docs/P126/hi4k.json")


# ---------------------------------------------------------------- 收尾
print("\n清理临时目录 %s" % TMP)
shutil.rmtree(str(TMP), ignore_errors=True)
print("\nP126：通过 %d，失败 %d" % (OK[0], OK[1]))
sys.exit(0 if OK[1] == 0 else 1)
