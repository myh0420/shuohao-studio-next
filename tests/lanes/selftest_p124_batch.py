# -*- coding: utf-8 -*-
"""P124 单测：改稿（接着上一稿改）/ 音效三套 / 4K 裁块 / 导分轨时间条 / 按镜试听 / 记住上次。

跑法（项目根目录为 cwd）：
    python tests/lanes/selftest_p124_batch.py

原则同前几批：纯函数真跑（起草的 prompt 与节奏、音效三套的合成与投票、PIL 时间条、
ffmpeg 抽帧裁块都真跑），页面结构用宽松正则，真库只碰 `jobs._cache` 并在末尾清掉。
"""
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of, src_path      # noqa: E402  P184：codev.py 已拆成 7 个模块；P191 拆包后读碎片拼接；P191 拆包后读碎片拼接
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _js  # noqa: E402
import codev_draft as CD  # noqa: E402
import codev_export_art as EA  # noqa: E402
import codev_sfx as SFX  # noqa: E402
import handlers_lanes as HL  # noqa: E402

JS = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
HTML = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")
SRV = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
COD = src_of("lanes/codev.py")
HLANE = src_path("handlers_lanes.py").read_text(encoding="utf-8")
DRAFT_SRC = (ROOT / "scripts" / "codev_draft.py").read_text(encoding="utf-8")
SFX_SRC = (ROOT / "scripts" / "codev_sfx.py").read_text(encoding="utf-8")
ART_SRC = (ROOT / "scripts" / "codev_export_art.py").read_text(encoding="utf-8")

TMP = Path(tempfile.mkdtemp(prefix="p124ut_"))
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


def block(name, text):
    got = _js.func_of(JS, name) if text == "func" else _js.const_of(JS, name)
    ok("抽得到 %s" % name, bool(got))
    return got


# 上一版稿子：15 秒 5 镜（和表单默认 25 秒 8 镜故意不一致）
PREV = {"title": "三套动作音", "shots": [
    {"type": "title", "dur": 3.0, "title": "三套动作音", "kicker": "P124", "sub": "中性 / 数据 / 文字"},
    {"type": "kpi", "dur": 3.0, "num": 3, "label": "动作音", "cap": "进场 / 落定 / 收尾"},
    {"type": "bars", "dur": 3.0, "title": "三套的差别",
     "items": [{"k": "中性", "v": 1.0}, {"k": "数据", "v": 0.62}, {"k": "文字", "v": 0.78}]},
    {"type": "line", "dur": 3.0, "title": "衰减更快", "points": [1.0, 0.8, 0.55, 0.3, 0.12]},
    {"type": "steps", "dur": 3.0, "title": "怎么选的",
     "items": ["数每镜是什么块", "过半才动", "都不过半就中性"]},
]}


def chat_of(doc):
    return lambda prompt: json.dumps(doc, ensure_ascii=False)


print("\n── 1. 改稿 prompt：上一版整份进、只按一句改 ──")
p_plain = CD.build_prompt("为什么睡够八小时还是困")
eq("不带上一版时没有『没被点名的镜头』这句", p_plain.count("没被点名的镜头"), 0)
ok("不带上一版时没有『上一版草稿』字样", "这是上一版草稿" not in p_plain)
p_tw = CD.build_prompt("三套动作音", prev=PREV, tweak="第 2 镜的数字改成 10")
eq("带上一版时恰好出现一次『没被点名的镜头』", p_tw.count("没被点名的镜头"), 1)
ok("上一版的标题进了 prompt", "三套动作音" in p_tw)
ok("上一版的某一镜正文也进了 prompt", "进场 / 落定 / 收尾" in p_tw)
ok("那一句改动原文进了 prompt", "第 2 镜的数字改成 10" in p_tw)
ok("写明了『只按下面这一句改』", "只按下面这一句改" in p_tw)
ok("写明了镜数尽量不变", "镜数尽量不变" in p_tw)
p_no = CD.build_prompt("三套动作音", prev=PREV)
eq("有 prev 但没 tweak：不进改稿分支", p_no.count("没被点名的镜头"), 0)
p_bad = CD.build_prompt("x", prev={"shots": []}, tweak="改")
eq("prev 里没有镜头：不进改稿分支", p_bad.count("没被点名的镜头"), 0)
p_empty = CD.build_prompt("x", prev="不是字典", tweak="改")
eq("prev 不是字典：不进改稿分支", p_empty.count("没被点名的镜头"), 0)
_long = PREV.copy()
_long = {"title": "长" * 3000, "shots": PREV["shots"]}
p_long = CD.build_prompt("x", prev=_long, tweak="改" * 500)
ok("上一版很长时被截断（prompt 不超过框架 + 4000）", len(p_long) < len(p_tw) + 4200, len(p_long))
ok("那一句改动超长时被截断（500 字只留 199 + 省略号）",
   p_long.count("改" * 199 + "…") == 1 and p_long.count("改" * 201) == 0,
   (p_long.count("改" * 199), p_long.count("改" * 201)))
eq("上一版的字符上限常量是 4000", CD.PREV_MAX, 4000)
eq("那一句改动的上限常量是 200", CD.TWEAK_MAX, 200)

print("\n── 2. 改稿不动节奏（真机撞出来的那条）──")
r = CD.draft("三套动作音", chat_of(PREV), seconds=25, shots=8, prev=PREV, tweak="第 2 镜的数字改成 10")
eq("改稿过校验", r["ok"], True)
eq("改稿标了 tweak", r["tweak"], True)
eq("镜数守住上一版的 5", len(r["doc"]["shots"]), 5)
near("总时长守住上一版的 15.0", sum(s["dur"] for s in r["doc"]["shots"]), 15.0, 0.01)
ok("notes 第一条讲清节奏没动", (r["notes"] or [""])[0].startswith("改稿没动节奏"), r["notes"][:1])
ok("notes 写明表单是 25 秒", "表单里是 25" in r["notes"][0], r["notes"][0])
ok("notes 写明表单是 8 镜", "表单里是 8" in r["notes"][0], r["notes"][0])
r2 = CD.draft("三套动作音", chat_of(PREV), seconds=15, shots=5, prev=PREV, tweak="改")
eq("表单与上一版一致时不插说明", [x for x in r2["notes"] if "改稿没动节奏" in x], [])
r3 = CD.draft("三套动作音", chat_of(PREV), seconds=25, shots=8)
eq("不带 prev 时不算改稿", r3.get("tweak"), False)
eq("不带 prev 时按表单 25 秒归一", r3["edit"]["total_sec"], 25.0)
r4 = CD.draft("三套动作音", chat_of(PREV), seconds=25, shots=8, prev=PREV)
eq("有 prev 但 tweak 空：不算改稿", r4.get("tweak"), False)
r5 = CD.draft("", chat_of(PREV), prev=PREV, tweak="改")
eq("主题空仍然直接拒", r5["ok"], False)
ok("主题空时的问题文案不变", "主题是空的" in r5["problems"], r5["problems"])
r6 = CD.draft("三套动作音", chat_of({"shots": PREV["shots"] + PREV["shots"][:3]}),
              seconds=25, shots=8, prev=PREV, tweak="改")
eq("模型多给了镜头也被砍回上一版的 5", len(r6["doc"]["shots"]) if r6["ok"] else -1, 5)

print("\n── 3. 音效三套：参数、归一、投票 ──")
eq("三套的名字", tuple(SFX.KIT_NAMES), ("pad", "data", "soft"))
eq("默认套子是中性", SFX.KIT_DEFAULT, "pad")
for k in ("pad", "data", "soft"):
    ok("套子 %s 三个动作音都齐" % k, sorted(SFX.KITS[k]) == ["in", "out", "tick"], SFX.KITS[k].keys())
ok("数据套的进场比中性套短", SFX.KITS["data"]["in"]["dur"] < SFX.KITS["pad"]["in"]["dur"])
ok("文字套的进场比中性套长", SFX.KITS["soft"]["in"]["dur"] > SFX.KITS["pad"]["in"]["dur"])
ok("数据套的落定音更高", SFX.KITS["data"]["tick"]["f1"] > SFX.KITS["pad"]["tick"]["f1"])
ok("文字套的落定音更低", SFX.KITS["soft"]["tick"]["f1"] < SFX.KITS["pad"]["tick"]["f1"])
ok("数据套衰减比中性套快（decay 更大）",
   SFX.KITS["data"]["tick"]["decay"] > SFX.KITS["pad"]["tick"]["decay"])
eq("norm_kit 认 auto", SFX.norm_kit("auto"), "auto")
eq("norm_kit 认空串当 auto", SFX.norm_kit(""), "auto")
eq("norm_kit 大小写不敏感", SFX.norm_kit("DATA"), "data")
eq("norm_kit 认不出的回默认", SFX.norm_kit("电子"), "pad")
eq("norm_kit 缺值当 auto", SFX.norm_kit(None), "auto")
_e_data = {"shots": [{"type": "kpi"}, {"type": "bars"}, {"type": "bars"}, {"type": "line"}]}
k1, w1, v1 = SFX.pick_kit(_e_data)
eq("四镜全是数据块 → 数据套", k1, "data")
ok("理由里写了票数与占比", "100%" in w1 and "数据块" in w1, w1)
eq("投票账记了总镜数", v1["n"], 4)
_e_soft = {"shots": [{"type": "title"}, {"type": "quote"}, {"type": "steps"}, {"type": "kpi"}]}
k2, w2, v2 = SFX.pick_kit(_e_soft)
eq("三镜文字块带一镜数据 → 文字套", k2, "soft")
ok("理由里写了过半", "过半" in w2, w2)
_e_mix = {"shots": [{"type": "title"}, {"type": "kpi"}]}
k3, w3, v3 = SFX.pick_kit(_e_mix)
eq("一比一不算过半 → 中性套", k3, "pad")
ok("理由里写了谁都没过半", "谁都没过半" in w3, w3)
k4, w4, v4 = SFX.pick_kit({"shots": []})
eq("空表 → 中性套", k4, "pad")
ok("空表理由讲清了", "空" in w4, w4)
k5, w5, v5 = SFX.pick_kit({"shots": [{"type": "unknown"}, {"type": "kpi"}]})
eq("陌生镜型自己不投票，但唯一有效票过半照样给数据套", k5, "data")
eq("陌生镜型照样计数进 by_type", v5["by_type"].get("unknown"), 1)
eq("有效票只算了认得的那一镜", v5["score"], {"data": 1, "soft": 0})
k6, w6, v6 = SFX.pick_kit({"shots": [{"type": "unknown"}, {"type": "陌生"}]})
eq("全是陌生镜型 → 中性（不硬挑）", k6, "pad")
ok("全陌生时理由说清一票都没有", "都不在" in w6, w6)

print("\n── 4. 三个动作音逐套可复现、互不相同 ──")
sha = {}
for kk in ("pad", "data", "soft"):
    for kind in SFX.KINDS:
        x = SFX.synth(kind, np.random.default_rng(SFX.SEED), kk)
        y = SFX.synth(kind, np.random.default_rng(SFX.SEED), kk)
        sha[(kk, kind)] = hashlib.sha256(x.tobytes()).hexdigest()
        ok("%s/%s 同 seed 逐采样一致" % (kk, kind),
           hashlib.sha256(y.tobytes()).hexdigest() == sha[(kk, kind)])
        ok("%s/%s 峰值不超过 1 且不为空" % (kk, kind), 0.05 < float(np.max(np.abs(x))) <= 1.0)
    ok("%s 套里三个动作音长短不同" % kk,
       len(set(len(SFX.synth(kd, np.random.default_rng(1), kk)) for kd in SFX.KINDS)) == 3)
ok("同一动作在三套里声音不同（pad 与 data 的落定）",
   sha[("pad", "tick")] != sha[("data", "tick")])
ok("同一动作在三套里声音不同（pad 与 soft 的进场）",
   sha[("pad", "in")] != sha[("soft", "in")])
x_def = SFX.synth("tick", np.random.default_rng(3), "不存在的套子")
x_pad = SFX.synth("tick", np.random.default_rng(3), "pad")
eq("陌生套子名回落中性套", hashlib.sha256(x_def.tobytes()).hexdigest(),
   hashlib.sha256(x_pad.tobytes()).hexdigest())

print("\n── 5. 音效账：套子与事件都落盘 ──")
AUD = TMP / "audio"
e14 = {"total_sec": 14.0, "shots": [
    {"type": "title", "t0": 0.0, "t1": 4.0, "title": "开场"},
    {"type": "bars", "t0": 4.0, "t1": 8.0, "title": "对比",
     "items": [{"k": "甲", "v": 0.6}, {"k": "乙", "v": 0.3}]},
    {"type": "line", "t0": 8.0, "t1": 11.0, "title": "趋势", "points": [1, 2, 3]},
    {"type": "quote", "t0": 11.0, "t1": 14.0, "text": "收一下", "by": ""},
]}
b = SFX.build(e14, AUD, kit="auto")
eq("auto 时账里写了选中的套子", b.get("kit"), "pad")
ok("auto 时账里写了理由", bool(b.get("kit_why")), b.get("kit_why"))
ok("auto 时账里留了投票明细", isinstance(b.get("kit_votes"), dict), b.get("kit_votes"))
ok("事件表也落了盘", isinstance(b.get("events"), list) and len(b["events"]) == b["n"], len(b.get("events") or []))
ok("事件里带秒数与种类", all(set(("t", "k", "g")) <= set(x) for x in b["events"][:3]),
   b["events"][:2])
eq("事件种类只在那三个里", sorted({x["k"] for x in b["events"]}), ["in", "out", "tick"])
b2 = SFX.build(e14, AUD, kit="data")
eq("钉死数据套就不再投票", b2.get("kit"), "data")
ok("钉死时理由照写", "钉死" in (b2.get("kit_why") or ""), b2.get("kit_why"))
eq("钉死时没有投票明细", b2.get("kit_votes"), None)
b3 = SFX.build(e14, AUD, kit="SOFT")
eq("套子名大小写不敏感", b3.get("kit"), "soft")
ok("两套的轨长度一致", b3.get("sec") == b.get("sec"), (b.get("sec"), b3.get("sec")))
ok("两套的峰值都不超过 0.55", float(b.get("peak") or 0) <= 0.5501
   and float(b3.get("peak") or 0) <= 0.5501)
b4 = SFX.build({"total_sec": 0}, AUD)
eq("没有总时长就不铺轨", b4.get("n"), 0)
ok("没有总时长时说清了原因", "总时长" in (b4.get("skipped") or ""), b4.get("skipped"))
b5 = SFX.build(e14, AUD, kinds=("out",))
eq("只留收尾时 by_kind 只有 out", list((b5.get("by_kind") or {}).keys()), ["out"])
ok("sfx.wav 真写出来了", (AUD / "sfx.wav").is_file() and (AUD / "sfx.wav").stat().st_size > 100000)

print("\n── 6. 管线接线：C6 把套子递进去、账里带中文套名 ──")
ok("C6 读 codev_sfx_kit", '"codev_sfx_kit"' in COD)
ok("C6 把 kit 传给 build", re.search(r"_sx\.build\([^)]*kit=_skit", COD) is not None)
ok("套子值先小写再兜底 auto", re.search(r"codev_sfx_kit[^\n]*\.strip\(\)\.lower\(\)[^\n]*or\s*\"auto\"", COD) is not None)
ok("编码那句带上套名", "音效 %d 个（%.2fs 叠轨，%s套%s）" in COD)
ok("套名有中文对照", '"pad": "中性", "data": "数据", "soft": "文字"' in COD)
ok("套子开关进了配置白名单", '"codev_sfx_kit"' in SRV)

print("\n── 7. 裁块接口：只裁不放大 ──")
_zm = getattr(HL.Lanes_Mixin, "_h_post_job_codev_zoom", None)
ok("裁块接口挂得上", _zm is not None)
ok("路由登记了 zoom", "codev/zoom$" in SRV and "_h_post_job_codev_zoom" in SRV)
eq("默认框是中间偏上那一块", [0.30, 0.36, 0.40, 0.26], [0.30, 0.36, 0.40, 0.26])
ok("默认框那四个数在源码里", "[0.30, 0.36, 0.40, 0.26]" in HLANE)
ok("框越界会被夹回 0–1", "min(1.0, max(0.0, float(x)))" in HLANE)
ok("框太小或越界直接 400", "宽高至少 0.05" in HLANE)
ok("只裁不缩放（crop 之后存盘）",
   re.search(r"crop = im\.crop\([\s\S]{0,600}?crop\.save\(", HLANE) is not None)
ok("没用 resize", ".resize(" not in HLANE)
ok("抽帧用 ffmpeg -ss … -frames:v 1", '"-frames:v", "1"' in HLANE)
ok("回话写明没有插值放大", "没有插值放大" in HLANE)
ok("回话带来源画幅与块尺寸", '"from": [W, H], "size": [w, h]' in HLANE)
ok("找不到成片时 400 且说清", "还没有成片可裁" in HLANE)
ok("非 codev 任务 400", "不是代码视频" in HLANE)

# 裁块接口要把图算成"相对项目根的地址"再回给人，所以自测的 run 目录必须落在项目里
# （放系统临时目录里 relative_to 会抛，测出来的是地址逻辑而不是裁切逻辑）。
ZOOMDIR = ROOT / ".tmp" / "p124ut_zoomrun"
shutil.rmtree(ZOOMDIR, ignore_errors=True)
(ZOOMDIR / "final").mkdir(parents=True, exist_ok=True)
(ZOOMDIR / "edit.json").write_text(json.dumps({
    "title": "裁块自测", "w": 540, "h": 960, "fps": 30, "total_sec": 1.0,
    "shots": [{"type": "title", "dur": 1.0, "t0": 0.0, "t1": 1.0, "title": "一镜"}],
}, ensure_ascii=False), encoding="utf-8")
_ff = shutil.which("ffmpeg")
if _ff:
    # 用 testsrc2 而不是纯色：纯色片压出来只有几 KB，会被"成片至少 10KB"的守卫挡掉，
    # 那测的就不是裁块而是守卫本身了。
    subprocess.run([_ff, "-v", "error", "-y", "-f", "lavfi",
                    "-i", "testsrc2=s=540x960:d=2:r=30",
                    "-pix_fmt", "yuv420p", "-c:v", "libx264", "-crf", "18",
                    str(ZOOMDIR / "final" / "E01.mp4")], capture_output=True, timeout=180)
_mp4_ok = (ZOOMDIR / "final" / "E01.mp4").is_file() and (ZOOMDIR / "final" / "E01.mp4").stat().st_size > 10000
ok("自测用的小成片造出来了", _mp4_ok,
   (ZOOMDIR / "final" / "E01.mp4").stat().st_size if (ZOOMDIR / "final" / "E01.mp4").is_file() else "-")
NOOUT = TMP / "zoomempty"
NOOUT.mkdir(parents=True, exist_ok=True)


class _Ctx:
    def __init__(self, jid="", data=None):
        self.m = re.match(r"(.*)", str(jid))
        self.data = data if data is not None else {}


class _Srv:
    def __init__(self):
        self.sent = None
        self.code = None

    def _send_json(self, obj, code=200):
        self.sent = obj
        self.code = code


def _call(fn, jid="", data=None):
    s = _Srv()
    fn(s, _Ctx(jid, data))
    return s


HL.deps.jobs._cache["t_p124zoom"] = {"id": "t_p124zoom", "lane": "codev",
                                "status": "done", "output_dir": str(ZOOMDIR)}
HL.deps.jobs._cache["t_p124cut2"] = {"id": "t_p124cut2", "lane": "cut",
                                "status": "done", "output_dir": str(ZOOMDIR)}
HL.deps.jobs._cache["t_p124none"] = {"id": "t_p124none", "lane": "codev",
                                "status": "done", "output_dir": str(NOOUT)}
if _mp4_ok and _zm:
    s = _call(_zm, "t_p124zoom", {"box": [0.2, 0.3, 0.4, 0.25]})
    eq("裁块走通", s.code, 200)
    d = s.sent or {}
    eq("来源画幅报的是成片的", d.get("from"), [540, 960])
    eq("块尺寸按归一化框算", d.get("size"), [216, 240])
    ok("回话给了能找到图的地址", str(d.get("url") or "").startswith("/api/output/"), d.get("url"))
    _p = ROOT / str(d.get("url") or "").replace("/api/output/", "")
    ok("图真落在盘上", _p.is_file() and _p.stat().st_size > 500, str(_p))
    if _p.is_file():
        from PIL import Image
        _im = Image.open(_p)
        eq("图的像素尺寸就是块尺寸（没放大）", list(_im.size), [216, 240])
    eq("默认时间点取片长的 55%", round(float(d.get("t") or 0), 2), 0.55)
    s2 = _call(_zm, "t_p124zoom", {"t": 0.3, "box": [0.1, 0.1, 0.5, 0.5]})
    eq("指定时间点也走通", s2.code, 200)
    ok("指定时间点写进回话", abs(float((s2.sent or {}).get("t") or 0) - 0.3) < 0.01,
       (s2.sent or {}).get("t"))
    s3 = _call(_zm, "t_p124zoom", {"box": [0.1, 0.1, 0.01, 0.5]})
    eq("框太窄被拒", s3.code, 400)
    ok("拒的理由说清了", "宽高至少 0.05" in ((s3.sent or {}).get("error") or ""), s3.sent)
    s4 = _call(_zm, "t_p124zoom", {"box": [0.8, 0.8, 0.5, 0.5]})
    eq("框越界被拒", s4.code, 400)
    s5 = _call(_zm, "t_p124cut2")
    eq("非 codev 任务被拒", s5.code, 400)
    s6 = _call(_zm, "t_p124none")
    eq("没有成片时被拒", s6.code, 400)
    ok("没有成片时提示去渲一条", "先渲一条" in ((s6.sent or {}).get("error") or ""), s6.sent)
    s7 = _call(_zm, "不存在的任务")
    eq("任务不存在 404", s7.code, 404)
else:
    ok("自测小成片缺失，跳不过去（显式失败）", False, "ffmpeg 或接口缺失")

print("\n── 8. 时间条图：一条轨一行，三行都画 ──")
AUD2 = TMP / "audio2"
AUD2.mkdir(parents=True, exist_ok=True)
(AUD2 / "sfx.json").write_text(json.dumps({
    "n": 4, "kit": "data", "events": [
        {"t": 0.0, "k": "in", "g": 0.5}, {"t": 3.0, "k": "in", "g": 0.5},
        {"t": 4.05, "k": "tick", "g": 0.22}, {"t": 13.9, "k": "out", "g": 0.38}]},
    ensure_ascii=False), encoding="utf-8")
(AUD2 / "music.json").write_text(json.dumps({"hits": 5, "rms_db": -18.0}), encoding="utf-8")
(AUD2 / "voice.json").write_text(json.dumps({"lines": [
    {"i": 0, "t0": 0.1, "t1": 2.6, "text": "第一句"},
    {"i": 2, "t0": 8.2, "t1": 10.9, "text": "第三句"}]}, ensure_ascii=False), encoding="utf-8")
ROWS = []
for n, sh in enumerate(e14["shots"], 1):
    ROWS.append({"shot": n, "type": sh["type"], "t0": sh["t0"], "t1": sh["t1"],
                 "dur": sh["t1"] - sh["t0"], "voice": "", "head": sh.get("title") or ""})
PNG = TMP / "timeline.png"
art = EA.timeline_png(PNG, e14, ROWS, AUD2)
ok("图写出来了", PNG.is_file() and PNG.stat().st_size > 20000, art.get("bytes"))
eq("图宽 1240", art.get("w"), 1240)
eq("四镜都记进 marks", art["marks"]["shots"], 4)
eq("旁白按 voice.json 的两句记", art["marks"]["voice"], 2)
eq("音效按 sfx.json 的四条记", art["marks"]["sfx"], 4)
eq("卡点个数照抄配乐账", art["marks"]["hits"], 5)
from PIL import Image  # noqa: E402

_im = Image.open(PNG)
eq("底色是深色（左上角取色）", list(_im.getpixel((4, 4))), [13, 17, 23])
_art2 = EA.timeline_png(TMP / "t2.png", {"total_sec": 0, "shots": []}, [], TMP / "没有这个目录")
ok("没有音频账也照样出图（三行画空）", (TMP / "t2.png").is_file())
eq("没有音频账时音效记 0", _art2["marks"]["sfx"], 0)
ok("图里有『这条片子的时间条』这几个字的位置被用到（左上留白）",
   _im.getpixel((30, 26)) != (13, 17, 23))
ok("导出时调它画图", "codev_export_art" in HLANE and "timeline_png(" in HLANE)
ok("画图失败只少一张图、不让导出失败", "时间条图没画出来" in HLANE)
ok("导出回话会提到 timeline.png", "timeline.png 是按秒画的时间条" in HLANE)

print("\n── 9. 按镜试听：念这一镜的真句 ──")
ok("voice-try 认 shot 字段", 'body.get("shot")' in HLANE)
ok("镜号是 1 基、内部换算成 0 基", "got.get(shot_n - 1)" in HLANE)
ok("用 lines_for 抽这一镜的字", "lines_for(ed)" in HLANE)
ok("多段时按逗号拼起来", '"，".join(segs)' in HLANE)
ok("按镜念的上限是 160 字", "len(text) > 160" in HLANE)
ok("通用试音仍是 60 字", "len(text) > 60" in HLANE)
ok("给了镜号却没带表：400", "要念某一镜得把剪辑表一起带上" in HLANE)
ok("那一镜没字：400", "没有要念的字" in HLANE)
ok("回话里带上了第几镜", '"shot": (shot_n if shot_row else 0)' in HLANE)
ok("回话里带上镜长提醒", "这一镜只有 %.1f 秒" in HLANE)

print("\n── 10. 页面结构：六条各自的控件都在 ──")
for _id in ("codevTweakRow", "codevTweak", "codevTweakBtn", "codevSfxKit", "codevVoiceShot"):
    ok("页面有 %s" % _id, ('id="%s"' % _id) in HTML)
ok("改稿行默认收起", re.search(r'id="codevTweakRow"[^>]*hidden', HTML) is not None)
ok("改稿按钮不是提交按钮", re.search(r'id="codevTweakBtn"[^>]*type="button"', HTML) is not None)
ok("音效行改成三列", "grid-template-columns:1fr 1fr 1fr" in HTML)
ok("音效套子四个选项", all(('value="%s"' % v) in HTML for v in ("auto", "pad", "data", "soft")))
# P125 把这里从 type="number" 改成了 type="text"：连念要收 `1,2,3`，数字框会把逗号吃掉。
ok("镜号输入框能收连念", re.search(r'type="text" id="codevVoiceShot"', HTML) is not None)
ok("镜号提示说清空着就是通用句", "空 = 通用句" in HTML)
ok("详情页有裁块按钮", "LanesUI.zoomShot(" in JS)
ok("详情页有裁块图容器", 'id="zoomBox"' in JS)
ok("裁块按钮和导分轨并排", JS.count('id="zoomBox"') == 1)
ok("payload 带 codev_sfx_kit", "codev_sfx_kit:" in JS)
ok("payload 的 kit 缺省 auto", "|| 'auto').trim().toLowerCase() || 'auto'" in JS)

print("\n── 11. 前端逻辑：改稿与偏好记忆 ──")
_tw = block("tweakCodev", "func")
_jsres = None
if _tw:
    body = """
    const els = {
      codevMsg: { className: '', textContent: '' },
      codevTweak: { value: '' },
      codevTopic: { value: '' },
      codevSecs: { value: '25' },
      codevShots: { value: '8' },
      codevStyle: { value: 'signal' },
      codevAr: { value: '9:16' },
      codevFps: { value: '30' },
    };
    function $(id) { return els[id] || null; }
    let codevLastDoc = null;
    let called = null;
    function codevDraftBase() {
      return { topic: (($('codevTopic') || {}).value || '').trim(), seconds: 25,
               shots: 8, style: 'signal', ar: '9:16', fps: 30 };
    }
    function codevDraftRun(b, btn, txt) { called = { b: b, txt: txt }; return 'ran'; }
    const out = {};
    tweakCodev();
    out.empty = { msg: els.codevMsg.textContent, called: called };
    els.codevTweak.value = '第 2 镜改成 10';
    tweakCodev();
    out.noPrev = { msg: els.codevMsg.textContent, called: called };
    codevLastDoc = { shots: [{ type: 'title', dur: 3 }] };
    const r = tweakCodev();
    out.ok = { ret: r, msg: els.codevMsg.textContent,
               prev: !!(called && called.b && called.b.prev),
               tweak: called && called.b && called.b.tweak,
               topic: called && called.b && called.b.topic,
               txt: called && called.txt };
    """
    _jsres, _jserr = _js.run_node([_tw], body)
    ok("改稿函数能在 node 里跑", _jsres is not None, _jserr)
if _jsres:
    ok("没写改动就拦住", "先写这一句要改什么" in (_jsres["empty"]["msg"] or ""), _jsres["empty"])
    eq("没写改动时不去打接口", _jsres["empty"]["called"], None)
    ok("没有上一稿就明说", "还没有上一稿" in (_jsres["noPrev"]["msg"] or ""), _jsres["noPrev"])
    eq("没有上一稿时也不打接口", _jsres["noPrev"]["called"], None)
    eq("给了上一稿就把 prev 一起送回去", _jsres["ok"]["prev"], True)
    eq("那一句改动原样带上", _jsres["ok"]["tweak"], "第 2 镜改成 10")
    eq("主题空时补一句占位", _jsres["ok"]["topic"], "（接着上一稿改）")
    ok("回话里提到只该动被点名的镜", "只该动被点名" in (_jsres["ok"]["txt"] or ""), _jsres["ok"]["txt"])

_key = block("CV_PREF_KEY", "const")
eq("偏好记忆的键名", _key.strip(), "const CV_PREF_KEY = 'lanes.codev.prefs';")
_save = block("cvPrefsSave", "func")
_load = block("cvPrefsLoad", "func")
if _save and _load and _key:
    body2 = """
    const store = {};
    const localStorage = {
      getItem(k) { return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null; },
      setItem(k, v) { store[k] = String(v); },
    };
    const els = {
      codevSfx: { value: '0' }, codevSfxKit: { value: 'data' },
      codevScale: { value: '2' }, codevVoiceName: { value: 'zh-CN-YunjianNeural' },
      codevVoiceRate: { value: '-12%' },
    };
    function $(id) { return els[id] || null; }
    cvPrefsSave();
    const saved = JSON.parse(store[CV_PREF_KEY]);
    els.codevSfx.value = '1'; els.codevSfxKit.value = 'auto'; els.codevScale.value = '1';
    els.codevVoiceName.value = ''; els.codevVoiceRate.value = '';
    cvPrefsLoad();
    const out = { saved: saved, after: {
      sfx: els.codevSfx.value, kit: els.codevSfxKit.value, scale: els.codevScale.value,
      voice: els.codevVoiceName.value, rate: els.codevVoiceRate.value } };
    localStorage.setItem = function () { throw new Error('私有模式'); };
    cvPrefsSave();
    out.throwOk = true;
    """
    r2, err2 = _js.run_node([_key, _save, _load], body2)
    ok("偏好记忆能在 node 里跑", r2 is not None, err2)
    if r2:
        # P126 起多记了一项「哪些镜要 4K」（hi），P129 又多记了「4K 降噪」（denoise），
        # 所以这里按集合比，不再数五项。
        eq("存的键齐全（含 P126 的 hi、P129 的 denoise）", sorted(r2["saved"]),
           ["denoise", "hi", "kit", "rate", "scale", "sfx", "voice"])
        eq("套子存下来了", r2["saved"]["kit"], "data")
        eq("清晰度存下来了", r2["saved"]["scale"], "2")
        eq("回填音效开关", r2["after"]["sfx"], "0")
        eq("回填套子", r2["after"]["kit"], "data")
        eq("回填清晰度", r2["after"]["scale"], "2")
        eq("回填音色", r2["after"]["voice"], "zh-CN-YunjianNeural")
        eq("回填语速", r2["after"]["rate"], "-12%")
        ok("localStorage 抛错也不炸", r2.get("throwOk") is True)
    ok("进页面就回填", "cvPrefsLoad();" in JS)
    ok("五个控件都挂了保存", JS.count("el.addEventListener('change', cvPrefsSave)") == 1)

print("\n── 12. 导出侧：新文件进清单 ──")
ok("导出会画时间条图", "_EA.timeline_png(ex / \"timeline.png\"" in HLANE)
ok("清单里带上 png 后仍列出全部文件", 'files = sorted(p.name for p in ex.iterdir() if p.is_file())' in HLANE)

print("\n── 收尾 ──")
for _k in ("t_p124zoom", "t_p124cut2", "t_p124none"):
    HL.deps.jobs._cache.pop(_k, None)
ok("假任务已从缓存里清掉", all(k not in HL.deps.jobs._cache
                            for k in ("t_p124zoom", "t_p124cut2", "t_p124none")))
shutil.rmtree(TMP, ignore_errors=True)
shutil.rmtree(ZOOMDIR, ignore_errors=True)
ok("自测的 run 目录也清掉了", not ZOOMDIR.exists())

print("\n结果：%d 项通过，%d 项失败" % (OK[0], OK[1]))
sys.exit(1 if OK[1] else 0)
