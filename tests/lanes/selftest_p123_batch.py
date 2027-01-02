# -*- coding: utf-8 -*-
"""P123 单测：一句大白话起草 / 音效层 / 4K 开关 / 音色试听 / 导分轨。

跑法（项目根目录为 cwd，不联网、不动真任务库）：
    python tests/lanes/selftest_p123_batch.py

三条原则同前几批：
  * 纯函数真跑（起草的归一、音效的合成、剪辑表的放大都是纯计算，读源码猜不出行为）；
  * 页面结构只做"宽松正则 + 顺序"断言；
  * 涉及网络与真库的地方一律打桩：起草的 chat 注入假模型，音色试听只测拒绝分支
    （合法音色会真调 edge-tts，单测不许联网），导分轨在临时目录里真跑。
"""
import hashlib
import json
import re
import shutil
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of, src_path    # noqa: E402  P184：codev.py 已拆成 7 个模块；P191 拆包后读碎片拼接；P191 拆包后读碎片拼接
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _js  # noqa: E402
import codev_draft as CD  # noqa: E402
import codev_plan as CP  # noqa: E402
import codev_sfx as SFX  # noqa: E402
import handlers_lanes as HL  # noqa: E402

JS = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
HTML = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")
SRV = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
COD = src_of("lanes/codev.py")
HJOB = (src_path("handlers_jobs.py")).read_text(encoding="utf-8")
HLANE = src_path("handlers_lanes.py").read_text(encoding="utf-8")
DRAFT_SRC = (ROOT / "scripts" / "codev_draft.py").read_text(encoding="utf-8")

TMP = Path(tempfile.mkdtemp(prefix="p123ut_"))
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


def block(name, text):
    got = _js.func_of(JS, name) if text == "func" else _js.const_of(JS, name)
    ok("抽得到 %s" % name, bool(got))
    return got


# 一张完全合规、总时长正好 25.0 秒的六镜表（起草的"已合规"基准）
GOOD = {"title": "为什么睡够八小时还是困", "shots": [
    {"type": "title", "dur": 4, "title": "睡够八小时还是困", "kicker": "睡眠",
     "sub": "不是时长的问题"},
    {"type": "kpi", "dur": 4, "num": 7.5, "label": "平均睡眠", "unit": "小时",
     "cap": "这个数已经够了"},
    {"type": "bars", "dur": 5, "title": "真正拉低清醒度的",
     "items": [{"k": "中断", "v": 0.62}, {"k": "深睡不足", "v": 0.41},
               {"k": "起床时机", "v": 0.28}]},
    {"type": "line", "dur": 5, "title": "一周里的清醒度",
     "points": [3, 4, 6, 5, 7, 6], "labels": ["一", "二", "三", "四", "五", "六"]},
    {"type": "steps", "dur": 4, "title": "三步改掉",
     "items": ["固定起床点", "早晨见光", "午后不碰咖啡"]},
    {"type": "quote", "dur": 3, "text": "睡够不等于睡好。", "by": "睡眠门诊"},
]}


def deep(obj):
    return json.loads(json.dumps(obj))


# ── 1. 起草：提示词把字段上限照抄进约束 ─────────────────────────────
print("\n── 1. 起草：提示词里写的是真上限（抄错一个数，模型就一直写出过不了表的表）──")

P = CD.build_prompt("为什么睡够八小时还是困", seconds=25, shots=7)
ok("提示词带上了主题", "为什么睡够八小时还是困" in P)
ok("提示词带上了目标秒数与镜数", ("25" in P) and ("7" in P))
for _n, _why in ((26, "title 26"), (22, "kicker 22"), (42, "sub 42"),
                 (18, "label 18"), (48, "cap 48"), (32, "bars title 32"),
                 (14, "柱名 14"), (16, "步骤 16")):
    ok("提示词写了 %s 字上限" % _why, str(_n) in P, _n)
ok("提示词写明了柱子要 2–8 条", "2–8" in P or "2-8" in P)
ok("提示词写明了柱子量的是占比", "0–1" in P or "0-1" in P or "占比" in P)
eq("秒数上下限取的是剪辑表的同一组常量", (CD.SEC_MIN, CD.SEC_MAX), (CP.TOTAL_MIN, CP.TOTAL_MAX))
ok("六种类型全在提示词里", all(t in P for t in CP.SHOT_TYPES))
P2 = CD.build_prompt("x", brief="只讲通勤场景")
ok("brief 非空时进了提示词", "只讲通勤场景" in P2)
ok("超长 topic 被裁到 ≤200", len(CD.build_prompt("啊" * 500)) < 4000)


# ── 2. 起草：从模型回话里抽 JSON ──────────────────────────────────
print("\n── 2. 起草：抽 JSON（模型爱带前后缀、爱加围栏、爱写到一半断掉）──")

J = '{"title":"t","shots":[{"type":"title","dur":3,"title":"a"}]}'
d, e = CD.extract_json(J)
ok("裸 JSON 抽得到", isinstance(d, dict) and not e)
d, e = CD.extract_json("```json\n" + J + "\n```")
ok("```json 围栏抽得到", isinstance(d, dict), e)
d, e = CD.extract_json("好的，我来分析一下这个主题。\n\n" + J + "\n\n希望有帮助。")
ok("前后有废话也抽得到", isinstance(d, dict), e)
d, e = CD.extract_json('{"title":"t","shots":[{"type":"title"')
ok("断掉的 JSON 报错不抛异常", d is None and bool(e), (d, e))
d, e = CD.extract_json("[1,2,3]")
ok("顶层是数组 → 不收", d is None and bool(e), (d, e))
d, e = CD.extract_json("")
ok("空回话 → 不收", d is None and bool(e))


# ── 3. 起草：coerce 的四类修都留痕 ────────────────────────────────
print("\n── 3. 起草：机器改了什么必须留一条 note（静默改表比改错更坏）──")

doc, notes = CD.coerce(deep(GOOD), seconds=25, shots_max=8)
eq("合规表一条 note 都不该有", notes, [])
eq("合规表 6 镜原样保留", len(doc["shots"]), 6)
eq("合规表总时长仍是 25", round(sum(s["dur"] for s in doc["shots"]), 2), 25.0)

many = {"title": "x", "shots": deep(GOOD)["shots"] * 3}
doc, notes = CD.coerce(many, seconds=25, shots_max=8)
eq("18 镜按上限砍到 8", len(doc["shots"]), 8)
ok("砍镜写了 note", any("超出上限" in x for x in notes), notes)

doc, notes = CD.coerce({"title": "x", "shots": [
    {"type": "kpi", "num": 3.2, "label": "a"},
    {"type": "quote", "text": "b"},
    {"type": "title", "title": "c"}]}, seconds=25)
ok("缺 dur 按类型补并留痕", any("没给时长" in x for x in notes), notes)
ok("kpi 补的是 4.0 秒（按类型给默认，不让人猜）",
   any("按 4.0 秒补" in x for x in notes), notes)
ok("quote 补的是 3.5 秒", any("按 3.5 秒补" in x for x in notes), notes)
ok("缺 trans 补成默认值", all(s["trans"] == CP.TRANS_DEFAULT for s in doc["shots"]))
ok("三镜都补了 dur，三条 note 一条不少", len(notes) >= 3, len(notes))

doc, notes = CD.coerce({"title": "x", "shots": [
    {"type": "bars", "dur": 5, "items": [{"k": "a", "v": 30}, {"k": "b", "v": 60}]},
    {"type": "quote", "dur": 5, "text": "x"},
    {"type": "title", "dur": 5, "title": "y"}]}, seconds=25)
eq("百分数柱子换成占比", [it["v"] for it in doc["shots"][0]["items"]], [0.3, 0.6])
ok("换占比留了 note", any("百分数" in x for x in notes), notes)

doc, notes = CD.coerce({"title": "x", "shots": [
    {"type": "bars", "dur": 5, "items": [{"k": "a", "v": 30}, {"k": "b", "v": 0.6}]},
    {"type": "quote", "dur": 5, "text": "x"},
    {"type": "title", "dur": 5, "title": "y"}]}, seconds=25)
eq("有一条第 ≤1 就一个都不动", [it["v"] for it in doc["shots"][0]["items"]], [30, 0.6])

doc, notes = CD.coerce({"title": "x", "shots": [
    {"type": "title", "dur": 10, "title": "a"},
    {"type": "quote", "dur": 10, "text": "b"},
    {"type": "kpi", "dur": 10, "num": 1, "label": "c"}]}, seconds=25)
eq("总时长 30 → 缩到 25（残差留给最后一镜，±0.06 内）",
   abs(round(sum(s["dur"] for s in doc["shots"]), 2) - 25.0) < 0.06,
   True)
ok("缩放留了 note 且写明原值", any("按比例缩放" in x for x in notes), notes)

doc, notes = CD.coerce({"title": "x", "shots": [
    {"type": "title", "dur": 40, "title": "a"},
    {"type": "quote", "dur": 5, "text": "b"},
    {"type": "kpi", "dur": 5, "num": 1.5, "label": "c"}]}, seconds=25)
ok("单镜超 12 秒被夹回", doc["shots"][0]["dur"] <= CP.SHOT_MAX + 1e-9, doc["shots"][0])

doc, notes = CD.coerce({"title": "x", "shots": [
    {"type": "hero", "dur": 4, "title": "不认识的类型"},
    {"type": "title", "dur": 4, "title": "a"},
    {"type": "quote", "dur": 4, "text": "b"},
    {"type": "kpi", "dur": 4, "num": 2, "label": "c"}]}, seconds=25)
eq("不认识的类型被丢掉", len(doc["shots"]), 3)
ok("丢类型留了 note", any("不认识" in x for x in notes), notes)

doc, notes = CD.coerce({"title": "x", "shots": [
    {"type": "title", "dur": 4, "title": "a"},
    {"type": "hero", "dur": 4, "title": "b"}]}, seconds=25)
ok("有效镜少于 3 个 → 整张不收", doc is None)
ok("少镜的 note 说了下限", any("少于下限" in x for x in notes), notes)

doc, notes = CD.coerce({"title": "x"}, seconds=25)
ok("没有 shots → 不收", doc is None)
doc, notes = CD.coerce("不是对象", seconds=25)
ok("草稿不是对象 → 不收", doc is None)
doc, notes = CD.coerce({"title": "x", "shots": [1, 2, 3,
                                                {"type": "title", "dur": 4, "title": "a"},
                                                {"type": "quote", "dur": 4, "text": "b"},
                                                {"type": "kpi", "dur": 4, "num": 3, "label": "c"}]},
                       seconds=25)
eq("非对象的镜头被丢掉", len(doc["shots"]), 3)


# ── 4. 起草：check 交给 C1，draft 的两次尝试 ─────────────────────
print("\n── 4. 起草：判据只有 C1 一套；重试只改约束不重新发散 ──")

edit, probs = CD.check(deep(GOOD))
ok("合规表过 C1", edit is not None and not probs, probs)
eq("过完 C1 的帧数与时长自洽", edit["frames"], int(round(edit["total_sec"] * edit["fps"])))

bad = deep(GOOD)
bad["shots"][2]["items"] = [{"k": "只有一条", "v": 0.5}]
edit, probs = CD.check(bad)
ok("柱子只有 1 条 → C1 拒", edit is None and bool(probs))
ok("拒的理由原样来自 C1", any("2–8" in p for p in probs), probs)

_calls = []


def _chat_two(texts):
    def _c(prompt):
        _calls.append(len(prompt))
        return texts[min(len(_calls) - 1, len(texts) - 1)]
    return _c


_calls.clear()
res = CD.draft("为什么睡够八小时还是困", _chat_two(["好的，我先分析一下……", json.dumps(deep(GOOD), ensure_ascii=False)]))
ok("第一趟抽不出 JSON、第二趟成功", res["ok"] is True, res["problems"])
eq("用了 2 趟", res["tries"], 2)
ok("第二趟的提示词更长（追加了只输出 JSON 的约束）", _calls[1] > _calls[0], _calls)
ok("成功时带上了过完 C1 的表", bool(res["edit"] and res["edit"].get("shots")))
ok("成功时 notes 是列表", isinstance(res["notes"], list))

_calls.clear()
res = CD.draft("x", _chat_two(["胡话", "还是胡话"]))
ok("两趟都抽不出 → 失败但给出问题", res["ok"] is False and bool(res["problems"]))
eq("失败时不带表", res["edit"], None)
eq("失败时 tries 记到上限", res["tries"], 2)

res = CD.draft("", _chat_two(["{}"]))
ok("主题为空直接拒，不去调模型", res["ok"] is False and res["tries"] == 0)
ok("主题为空说了原因", any("主题" in p for p in res["problems"]), res["problems"])

ok("起草层不落库：源码里没有写任务库的动作",
   re.search(r"save_job|jobs\.add|jobs\[|atomic_write|publish\.", DRAFT_SRC) is None)
ok("起草层不写盘：没有 open(...w)", re.search(r"open\([^)]*['\"]w", DRAFT_SRC) is None)
ok("重试提示明说只输出 JSON", "只输出一个 JSON" in CD._RETRY_HINT)


# ── 5. 音效：事件表 ──────────────────────────────────────────────
print("\n── 5. 音效：只在观众会期待一声的地方放 ──")

EDIT = {"total_sec": 14.0, "shots": [
    {"type": "title", "t0": 0.0, "t1": 3.0},
    {"type": "kpi", "t0": 3.0, "t1": 7.0},
    {"type": "bars", "t0": 7.0, "t1": 11.0,
     "items": [{"k": "a", "v": 0.5}, {"k": "b", "v": 0.3}, {"k": "c", "v": 0.2}]},
    {"type": "quote", "t0": 11.0, "t1": 14.0},
]}
EV = SFX.events(EDIT)
eq("事件数 = 4 进场 + 1 数字落定 + 3 柱 + 1 收尾", len(EV), 9)
eq("按时间升序", [e[0] for e in EV], sorted(e[0] for e in EV))
eq("第一条是 0 秒的进场", EV[0], (0.0, "in", 0.5))
eq("收尾在总长 − 0.25 秒", EV[-1], (13.75, "out", 0.38))
eq("kpi 的落定在镜内 1.05 秒", [e for e in EV if e[1] == "tick"][0][0], 4.05)
_tk = [e for e in EV if e[1] == "tick"]
eq("三条柱子各自落定（0.85 秒后、间隔 0.13）",
   [round(x[0], 3) for x in _tk[1:]], [7.85, 7.98, 8.11])
ok("柱子落定比数字落定轻（0.85 倍）",
   round(_tk[1][2] / _tk[0][2], 3) == 0.85, (_tk[0][2], _tk[1][2]))

_two = {"total_sec": 6.0, "shots": [
    {"type": "title", "t0": 0.0, "t1": 3.0},
    {"type": "title", "t0": 0.02, "t1": 6.0},
]}
eq("同类型 20ms 内合并成一个", len([e for e in SFX.events(_two) if e[1] == "in"]), 1)
eq("空表没有事件", SFX.events({}), [])
eq("没有镜头就没有收尾（不凭 total_sec 硬造一声）", SFX.events({"total_sec": 3.0}), [])


# ── 6. 音效：三个动作音的合成是确定的 ─────────────────────────────
print("\n── 6. 音效：零素材、同 seed 逐采样可复现 ──")

_a, _b = SFX.synth("in"), SFX.synth("in")
eq("进场音两次合成逐字节一致",
   hashlib.sha256(_a.tobytes()).hexdigest()[:12],
   hashlib.sha256(_b.tobytes()).hexdigest()[:12])
eq("进场音 0.34 秒", len(_a), int(0.34 * SFX.RATE))
eq("落定音 0.075 秒", len(SFX.synth("tick")), int(0.075 * SFX.RATE))
eq("收尾音 0.55 秒", len(SFX.synth("out")), int(0.55 * SFX.RATE))
ok("三个音都在 (−1,1) 内", all(float(np.max(np.abs(SFX.synth(k)))) <= 1.0
                                for k in SFX.KINDS))
ok("三个音都不是直流", all(float(np.max(np.abs(SFX.synth(k)))) > 0.1 for k in SFX.KINDS))
_tail = float(np.sqrt(np.mean(np.square(_a[-len(_a) // 10:]))))
_head = float(np.sqrt(np.mean(np.square(_a[:len(_a) // 10]))))
ok("进场音是衰减的（尾段比头段轻）", _tail < _head, (_head, _tail))
eq("音效种类只有三个（不多铺）", SFX.KINDS, ("in", "tick", "out"))


# ── 7. 音效：铺轨与叠轨 ──────────────────────────────────────────
print("\n── 7. 音效：铺一条与成片等长的轨，再叠进底乐（出口限幅）──")


def w16(path, data, sr=44100):
    """写一条 16bit 立体声 wav（单声道会被复制成两声道）。"""
    x = np.asarray(data, dtype=np.float32)
    if x.ndim == 1:
        x = np.stack([x, x], axis=1)
    pcm = (np.clip(x, -1.0, 1.0) * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())
    return path


AUD = TMP / "audio"
aud = SFX.build(EDIT, AUD)
eq("铺轨事件数与事件表一致", aud["n"], 9)
eq("按种类分别计数", aud["by_kind"], {"in": 4, "tick": 4, "out": 1})
ok("写了 sfx.wav", (AUD / "sfx.wav").is_file())
ok("峰值不越 0.55（它只负责点，不负责铺）", aud["peak"] <= 0.5501, aud["peak"])
with wave.open(str(AUD / "sfx.wav"), "rb") as w:
    eq("轨道长度与成片等长", w.getnframes(), int(round(14.0 * SFX.RATE)))
    eq("规格与配乐一致（44.1k 立体声 16bit）",
       (w.getframerate(), w.getnchannels(), w.getsampwidth()), (44100, 2, 2))

aud2 = SFX.build(EDIT, TMP / "audio_in", kinds=("in",))
eq("只开进场时只铺进场", aud2["by_kind"], {"in": 4})
eq("只开进场的事件数", aud2["n"], 4)
aud3 = SFX.build({"shots": []}, TMP / "audio_none")
eq("表里没有总时长 → 不铺（返回跳过原因）", aud3.get("n"), 0)
ok("跳过原因写清楚了", bool(aud3.get("skipped")), aud3)

MUS = w16(TMP / "music.wav", 0.3 * np.sin(2 * np.pi * 220 * np.arange(44100 * 2) / 44100.0))
mx = SFX.mix_bed(MUS, AUD / "sfx.wav", TMP / "bed.wav", sfx_gain=1.0)
ok("叠轨出了 bed.wav", (TMP / "bed.wav").is_file())
eq("没超 0.99 就不限幅", mx["clipped"], False)
ok("叠过之后峰值抬高", mx["peak_in"] > 0.3, mx["peak_in"])

_LOUD = w16(TMP / "loud.wav", 0.9 * np.ones(44100 * 2, dtype=np.float32))
mx2 = SFX.mix_bed(_LOUD, AUD / "sfx.wav", TMP / "bed2.wav", sfx_gain=3.0)
eq("超 0.99 会整体限幅并记账", mx2["clipped"], True)
ok("限幅前先记下原始峰值（超了 0.99）", mx2["peak_in"] > 0.99, mx2["peak_in"])
with wave.open(str(TMP / "bed2.wav"), "rb") as w:
    _pcm = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
ok("落到盘上的峰值也确实被压住了", float(np.max(np.abs(_pcm))) <= 0.9901,
   float(np.max(np.abs(_pcm))))

w16(TMP / "sr22.wav", np.zeros(22050, dtype=np.float32), sr=22050)
try:
    SFX.mix_bed(TMP / "sr22.wav", AUD / "sfx.wav", TMP / "bed3.wav")
    ok("采样率不一致要拒", False)
except ValueError as e:
    ok("采样率不一致要拒", "采样率" in str(e), e)


# ── 8. 4K：只乘基座，只收 1/2 ────────────────────────────────────
print("\n── 8. 4K：乘的是基座宽高，版式与安全区自动跟上 ──")

e1 = CP.build(json.dumps(GOOD, ensure_ascii=False), scale=1)
e2 = CP.build(json.dumps(GOOD, ensure_ascii=False), scale=2)
eq("原档 1080×1920", (e1["w"], e1["h"], e1["scale"]), (1080, 1920, 1))
eq("4K 是 2160×3840", (e2["w"], e2["h"], e2["scale"]), (2160, 3840, 2))
eq("4K 的帧数不变（只翻像素不翻帧）", (e2["frames"], e2["total_sec"]), (e1["frames"], e1["total_sec"]))
e3 = CP.build(json.dumps(GOOD, ensure_ascii=False), ar="16:9", scale=2)
eq("横屏 4K 是 3840×2160", (e3["w"], e3["h"]), (3840, 2160))
e4 = CP.build(json.dumps(GOOD, ensure_ascii=False), scale=3)
eq("3 倍不认，回原档（认了就是等一夜）", (e4["w"], e4["scale"]), (1080, 1))
e5 = CP.build(json.dumps(GOOD, ensure_ascii=False), scale="x")
eq("认不出的值也回原档", e5["scale"], 1)

_src = src_of("lanes/codev.py")
ok("C1 把倍率传给 build", re.search(r"codev_plan\.build\([\s\S]{0,400}scale=_scale_of\(ctx\)", _src) is not None)
ok("改表重建时继承旧倍率（掉了就与已渲帧尺寸不一致）",
   'old.get("scale") or 1' in _src)


def _sc(v=None):
    import importlib
    cv = importlib.import_module("lanes.codev")
    cfg = {} if v is None else {"codev_scale": v}
    return cv._scale_of(type("C", (), {"cfg": cfg})())


eq("_scale_of 认 2", _sc("2"), 2)
eq("_scale_of 认 1", _sc(1), 1)
eq("_scale_of 认 3 时回 1（3 倍以上等于等一夜）", _sc("3"), 1)
eq("_scale_of 缺键回 1", _sc(), 1)
eq("_scale_of 乱填回 1", _sc("x"), 1)


# ── 9. 接线：三条路由、三个配置键、MIME ──────────────────────────
print("\n── 9. 接线：路由 / 配置键 / 输出 MIME ──")

for _r in ("/api/lanes/codev/draft", "/api/lanes/codev/voice-try"):
    ok("路由注册了 %s" % _r, _r in SRV)
ok("导分轨的路由是带 id 的正则", re.search(r"\^/api/job/\(\[\^/\]\+\)/codev/export\$", SRV) is not None)
for _k in ("codev_sfx", "codev_sfx_gain", "codev_scale"):
    ok("配置键 %s 进了白名单" % _k, ('"%s"' % _k) in SRV)
ok("输出的 wav 有 MIME（不然 <audio> 拒播）", "audio/wav" in HJOB)
ok("输出的 mp3 有 MIME", "audio/mpeg" in HJOB)

ok("C6 里先建音效轨", "codev_sfx" in COD and ".build(" in COD)
ok("C6 里把音效叠进底乐", "_sx.mix_bed(" in COD)
ok("叠过之后 music 指向 bed.wav", 'music = out / "audio" / "bed.wav"' in COD)
ok("音效账落盘成 sfx.json", 'audio" / "sfx.json"' in COD)
ok("音效失败只记警告不拖垮成片",
   re.search(r"# noqa: BLE001 - 音效是加分项[\s\S]{0,200}ctx\.warnings\.append", COD) is not None)
ok("音频那句人话账里带音效", "＋ 音效 %d 个" in COD or "音效 %d 个（in×" in COD)
ok("编码那句 beat 也带音效", "_sfx_tag" in COD)


# ── 10. 导分轨（真 handler，临时产出目录）────────────────────────
print("\n── 10. 导分轨：真写三个文件，但不碰任何既有产物 ──")

OUTD = TMP / "run" / "p123ut"
(OUTD / "audio").mkdir(parents=True, exist_ok=True)
(OUTD / "final").mkdir(parents=True, exist_ok=True)
(OUTD / "edit.json").write_text(json.dumps({
    "title": "导分轨自测", "w": 1080, "h": 1920, "fps": 30, "total_sec": 3.0,
    "shots": [{"type": "title", "dur": 3.0, "t0": 0.0, "t1": 3.0, "title": "第一镜"}],
}, ensure_ascii=False), encoding="utf-8")
(OUTD / "audio" / "music.wav").write_bytes(b"RIFF0000WAVE")
(OUTD / "audio" / "sfx.wav").write_bytes(b"RIFF0000WAVE")
(OUTD / "audio" / "bed.wav").write_bytes(b"RIFF0000WAVE")
(OUTD / "audio" / "voice.wav").write_bytes(b"RIFF0000WAVE")
(OUTD / "audio" / "voice.json").write_text(json.dumps(
    {"lines": [{"i": 0, "text": "这一镜念的字"}]}, ensure_ascii=False), encoding="utf-8")
(OUTD / "final" / "E01.mp4").write_bytes(b"00")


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


_exp = getattr(HL.Lanes_Mixin, "_h_post_job_codev_export", None)
ok("导分轨接口挂得上", _exp is not None)

HL.deps.jobs._cache["t_p123exp"] = {"id": "t_p123exp", "lane": "codev",
                               "status": "done", "output_dir": str(OUTD)}
HL.deps.jobs._cache["t_p123cut"] = {"id": "t_p123cut", "lane": "cut",
                               "status": "done", "output_dir": str(OUTD)}
try:
    if _exp:
        s = _call(_exp, "t_p123exp")
        eq("导分轨走通", s.code, 200)
        # P124 起 export/ 里多一张 timeline.png（按秒画的时间条图）。这条用例的前提
        # 跟着改：三份清单文件仍在，poured 的第四份是图，不是替代品。
        _files = sorted((s.sent or {}).get("files") or [])
        ok("三份清单文件都写了", all(x in _files for x in
                                    ("timeline.csv", "timeline.json", "导入说明.md")), _files)
        ok("P124 起多一张时间条图", "timeline.png" in _files, _files)
        eq("镜数报的是表里的", (s.sent or {}).get("shots"), 1)
        _t = (s.sent or {}).get("tracks") or {}
        eq("五条轨都登记上了", sorted(_t), sorted(["配乐", "音效（已叠进配乐）",
                                                    "混好的底乐", "旁白", "成片"]))
        _csv = (OUTD / "export" / "timeline.csv").read_text(encoding="utf-8-sig")
        ok("CSV 头行是七列", _csv.splitlines()[0].startswith("shot,type,t0,t1,dur,voice,head"), _csv[:80])
        ok("CSV 里带上了这一镜念的字", "这一镜念的字" in _csv)
        _g = (OUTD / "export" / "导入说明.md").read_text(encoding="utf-8")
        ok("说明里写了序列尺寸", "1080×1920" in _g)
        ok("说明里写了 44.1k", "44.1k" in _g)
        ok("说明里写了三条轨怎么摆", "人声轨" in _g and "配乐轨" in _g)
        ok("回话明说不是剪映工程", "不是剪映工程" in ((s.sent or {}).get("note") or ""))
        _tj = json.loads((OUTD / "export" / "timeline.json").read_text(encoding="utf-8"))
        eq("timeline.json 记了 fps", _tj.get("fps"), 30)

        s = _call(_exp, "t_p123cut")
        eq("非 codev 支路拒", s.code, 400)
        s = _call(_exp, "nope_p123")
        eq("不存在的任务 404", s.code, 404)
finally:
    HL.deps.jobs._cache.pop("t_p123exp", None)
    HL.deps.jobs._cache.pop("t_p123cut", None)

ok("假任务已从缓存里清掉", "t_p123exp" not in HL.deps.jobs._cache)


# ── 11. 两个新接口的入参边界（不联网）────────────────────────────
print("\n── 11. 起草与试听的入参边界（网络部分打桩或走拒绝分支）──")

_dft = getattr(HL.Lanes_Mixin, "_h_post_lanes_codev_draft", None)
_vt = getattr(HL.Lanes_Mixin, "_h_post_lanes_codev_voice_try", None)
ok("起草接口挂得上", _dft is not None)
ok("试听接口挂得上", _vt is not None)

if _dft:
    s = _call(_dft, "", {})
    eq("不给主题就 400", s.code, 400)
    ok("400 说清要写什么", "topic" in ((s.sent or {}).get("error") or ""))

    import llm as _llm
    _old_spec = _llm._llm_spec
    _old_chat = _llm._llm_chat
    try:
        _llm._llm_spec = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("没配模型"))
        s = _call(_dft, "", {"topic": "随便讲点什么"})
        eq("模型不在就 503", s.code, 503)
        _e = (s.sent or {}).get("error") or ""
        ok("503 明说手写表那条路没变", "手写剪辑表那条路一步没变" in _e, _e)

        _llm._llm_spec = lambda *a, **k: {"name": "stub"}
        _llm._llm_chat = lambda prompt, cfg, spec, **k: json.dumps(deep(GOOD), ensure_ascii=False)
        s = _call(_dft, "", {"topic": "为什么睡够八小时还是困", "seconds": 25, "shots": 7})
        eq("起草接口走通", s.code, 200)
        _d = s.sent or {}
        ok("回话带 ok", _d.get("ok") is True, _d.get("problems"))
        ok("回话带可直接填框的 JSON 文本", isinstance(_d.get("src"), str) and '"shots"' in _d["src"])
        ok("回话带模型名", _d.get("model") == "stub")
        ok("起草边界：只回文本，不建任务", "job" not in _d and "id" not in _d)

        _llm._llm_chat = lambda prompt, cfg, spec, **k: "对不起我做不到"
        s = _call(_dft, "", {"topic": "x"})
        eq("模型答非所问也回 200（让人看见问题）", s.code, 200)
        ok("失败时 problems 非空", bool((s.sent or {}).get("problems")), s.sent)
    finally:
        _llm._llm_spec = _old_spec
        _llm._llm_chat = _old_chat

if _vt:
    s = _call(_vt, "", {"voice": "这不是个音色 id"})
    eq("非法音色 400（不联网）", s.code, 400)
    ok("400 说了怎么填", "voice id" in ((s.sent or {}).get("error") or "")
       or "下拉" in ((s.sent or {}).get("error") or ""), (s.sent or {}).get("error"))

ok("试听落到 _voice_try 目录", "_voice_try" in HLANE)
ok("edge-tts 吐 mp3，存的就是 mp3", ".mp3" in HLANE)


# ── 12. 前端：三块新表单 + 三个新动作 ────────────────────────────
print("\n── 12. 前端：起草行 / 音效与清晰度 / 音色试听 / 导分轨按钮 ──")

for _id in ("codevTopic", "codevSecs", "codevShots", "codevDraftBtn",
            "codevSfx", "codevScale", "codevVoiceName", "codevVoiceRate",
            "codevVoiceTryBtn", "codevVoiceTryBox"):
    ok("页面上有 #%s" % _id, ('id="%s"' % _id) in HTML)

ok("起草按钮 type=button（不触发表单提交）",
   re.search(r'id="codevDraftBtn" type="button"', HTML) is not None)
ok("试听按钮 type=button", re.search(r'id="codevVoiceTryBtn" type="button"', HTML) is not None)
ok("音效下拉默认是开", re.search(r'id="codevSfx"[\s\S]{0,160}<option value="1" selected>', HTML) is not None)
ok("清晰度默认是原档", re.search(r'id="codevScale"[\s\S]{0,200}<option value="1" selected>', HTML) is not None)
ok("语速默认是自动（空值）", re.search(r'id="codevVoiceRate">\s*<option value="" selected>', HTML) is not None)

_draft = block("draftCodev", "func")
_try = block("tryCodevVoice", "func")
_expjs = block("exportTracks", "func")
ok("起草只填空不提交", "api/run" not in (_draft or "") and "submitCodev" not in (_draft or ""))
# P124 把"打接口 + 填表 + 显示 note"抽进了 codevDraftRun（起草与改稿共用一条路），
# 所以这两条从 draftCodev 挪到它身上查；draftCodev 只剩"校验主题 + 调它"。
_draft_run = block("codevDraftRun", "func")
ok("起草打的是 draft 接口", "/api/lanes/codev/draft" in (_draft_run or ""))
ok("起草把机器改过的 note 显示出来", "notes" in (_draft_run or ""))
ok("起草那条路仍只填表不提交", "api/run" not in (_draft_run or ""))
ok("试听打的是 voice-try 接口", "/api/lanes/codev/voice-try" in (_try or ""))
ok("试听就地播放", "<audio" in (_try or ""))
ok("试听控件做了暗底适配", "invert(" in (_try or ""))
ok("导分轨打的是 export 接口", "/codev/export" in (_expjs or ""))
ok("导分轨按钮只在有成品时出现", "fin.mp4_url" in JS)

ok("提交时带上音效开关", "codev_sfx:" in JS)
ok("提交时带上清晰度（只认 2）", "codev_scale:" in JS)
ok("音色留空就不覆盖全局（不传空串）", "codev_voice_name" in JS and "codev_voice_rate" in JS)
ok("音色/语速空值会被 JSON 丢掉", re.search(r"codev_voice_name[\s\S]{0,80}undefined", JS) is not None)

_ui = JS[JS.find("window.LanesUI = {"):]
for _n in ("draftCodev", "tryCodevVoice", "exportTracks"):
    ok("导出 %s" % _n, re.search(r"[\s,]" + _n + r"[\s,]", _ui) is not None)

ok("详情页里插的是导分轨块", "expBlock" in JS)
ok("导分轨块在成片播放器之后", re.search(r"\$\{v\}[\s\S]{0,400}expBlock", JS) is not None)


# ── 13. 汇总 ─────────────────────────────────────────────────────
print("\n" + "=" * 56)
print("P123 单测：%d 项通过 / %d 项失败（共 %d 项）"
      % (OK[0], OK[1], OK[0] + OK[1]))
print("=" * 56)
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if OK[1] else 0)
