# -*- coding: utf-8 -*-
"""P125 单测：改稿过滤 / 连念 / 卡点记时刻 / 裁块拉框 / 音效上列表 / 4K 代价。

跑法（项目根目录为 cwd）：
    python tests/lanes/selftest_p125_batch.py

原则同前几批：纯函数真跑（`apply_tweak` 的回填、`join_clips` 的拼字节、`hit_at` 的
秒数、PIL 时间条的三态、zoom 的框换算都真跑），页面只做宽松正则，真库只碰
`jobs._cache` 并在末尾清掉。
"""
import json
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _src import src_path  # noqa: E402  P191：读碎片拼接

import _js  # noqa: E402
import codev_draft as CD  # noqa: E402
import codev_export_art as EA  # noqa: E402
import codev_music as CM  # noqa: E402
import codev_voice as CV  # noqa: E402
import handlers_lanes as HL  # noqa: E402

JS = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
HTML = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")
HLANE = src_path("handlers_lanes.py").read_text(encoding="utf-8")
DRAFT_SRC = (ROOT / "scripts" / "codev_draft.py").read_text(encoding="utf-8")
VOICE_SRC = (ROOT / "scripts" / "codev_voice.py").read_text(encoding="utf-8")
MUSIC_SRC = (ROOT / "scripts" / "codev_music.py").read_text(encoding="utf-8")
ART_SRC = (ROOT / "scripts" / "codev_export_art.py").read_text(encoding="utf-8")

TMP = Path(tempfile.mkdtemp(prefix="p125ut_"))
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


# ---------------------------------------------------------------- ① 改稿过滤

PREV = {"title": "旧稿", "shots": [
    {"type": "title", "dur": 3.0, "title": "标题", "kicker": "K"},
    {"type": "kpi", "dur": 3.0, "num": "3", "label": "数字"},
    {"type": "bars", "dur": 3.0, "title": "柱", "items": [{"k": "a", "v": 1.0}]},
    {"type": "line", "dur": 3.0, "title": "线", "points": [1.0, 0.5]},
    {"type": "steps", "dur": 3.0, "title": "步", "items": ["甲", "乙"]},
]}


def copy_prev():
    return json.loads(json.dumps(PREV))


print("\n[① 改稿过滤]")
eq("TWEAK_DIFF_MAX 是 0.6", CD.TWEAK_DIFF_MAX, 0.6)
ok("_shot_key 不吃 dur", CD._shot_key({"type": "kpi", "dur": 3.0, "num": "1"})
   == CD._shot_key({"type": "kpi", "dur": 9.9, "num": "1"}),
   CD._shot_key({"type": "kpi", "dur": 3.0, "num": "1"}))
ok("_shot_key 不吃 trans", CD._shot_key({"type": "kpi", "trans": "fade", "num": "1"})
   == CD._shot_key({"type": "kpi", "num": "1"}))
ok("_shot_key 吃内容", CD._shot_key({"type": "kpi", "num": "1"})
   != CD._shot_key({"type": "kpi", "num": "2"}))

# 模型报了 touched=[2]：第 2 镜放行，其余连 dur/trans 一起按上一版还原
doc = copy_prev()
doc["shots"][1]["num"] = "10"
doc["shots"][0]["title"] = "标题（模型自己改了字）"   # 内容也动了
doc["shots"][0]["dur"] = 9.0            # 模型顺手改了别人的时长
doc["shots"][0]["trans"] = "wipe"       # 还补了个转场
doc["touched"] = [2]
d2, notes, info = CD.apply_tweak(PREV, doc, touched=doc.get("touched"))
eq("touched 只认第 2 镜", info["touched"], [2])
eq("by=model", info["by"], "model")
eq("第 2 镜放行", d2["shots"][1]["num"], "10")
near("第 1 镜 dur 被还原", d2["shots"][0]["dur"], 3.0)
ok("第 1 镜 trans 被抹掉", "trans" not in d2["shots"][0], d2["shots"][0])
eq("第 1 镜的字也还原了", d2["shots"][0]["title"], "标题")
eq("filled 记下了第 1 镜", info["filled"], [1])
ok("note 说了哪镜被回填", any("回填" in x and "第 1 镜" in x for x in notes), notes)
ok("touched 不留在表里", "touched" not in d2, sorted(d2.keys()))

# 只改了时长与转场、没报清单：不算"动过"，也不该记 filled（回填是无声的）
doc = copy_prev()
doc["shots"][0]["dur"] = 9.0
doc["shots"][0]["trans"] = "wipe"
d2, notes, info = CD.apply_tweak(PREV, doc, touched=None)
eq("只动 dur/trans 时 touched 空", info["touched"], [])
eq("只动 dur/trans 时 filled 空", info["filled"], [])
eq("by=none", info["by"], "none")
near("dur 还是被还原了", d2["shots"][0]["dur"], 3.0)

# 模型没报清单：按内容差异兜底
doc = copy_prev()
doc["shots"][3]["title"] = "线（新的）"
doc["shots"][0]["dur"] = 5.0            # 只有时长变了，不算内容差异
d2, notes, info = CD.apply_tweak(PREV, doc, touched=None)
eq("diff 兜底认出第 4 镜", info["touched"], [4])
eq("by=diff", info["by"], "diff")
eq("只有时长变化不算动", [4], info["touched"])
ok("diff 兜底有 note", any("按内容比对" in x for x in notes), notes)

# 几乎整表重写：要专门提醒
doc = copy_prev()
for i, sh in enumerate(doc["shots"]):
    sh["title"] = "改过%s" % i
    if sh.get("type") == "kpi":
        sh["num"] = "99"
d2, notes, info = CD.apply_tweak(PREV, doc, touched=None)
eq("五镜全变 → touched 五镜", len(info["touched"]), 5)
ok("整表重写有提醒", any("几乎重写" in x for x in notes), notes)
ok("提醒里带 5/5", any("5/5" in x for x in notes), notes)

# 镜数对齐：多了砍尾、少了补尾
doc = copy_prev()
doc["shots"].append({"type": "title", "dur": 3.0, "title": "总结"})
doc["touched"] = [1]
d2, notes, info = CD.apply_tweak(PREV, doc, touched=doc["touched"])
eq("多给一镜被砍回 5", len(d2["shots"]), 5)
ok("砍尾有 note", any("砍掉" in x for x in notes), notes)

doc = copy_prev()
doc["shots"] = doc["shots"][:3]
doc["touched"] = [1]
d2, notes, info = CD.apply_tweak(PREV, doc, touched=doc["touched"])
eq("少给两镜被补齐", len(d2["shots"]), 5)
eq("补的是上一版第 4 镜", d2["shots"][3], PREV["shots"][3])
ok("补齐有 note", any("补齐" in x for x in notes), notes)

# touched 里的脏值：字符串、越界、重复
doc = copy_prev()
doc["shots"][4]["title"] = "步（新）"
d2, notes, info = CD.apply_tweak(PREV, doc, touched=["2", "2", "9", "零", "-1"])
eq("脏值被清洗", info["touched"], [2])
eq("越界的 9 不认", "9" in [str(x) for x in info["touched"]], False)

# coerce(renorm=False)：不许按总时长归一改每一镜的 dur
raw = {"title": "t", "shots": [
    {"type": "title", "dur": 2.0, "title": "a"},
    {"type": "kpi", "dur": 2.0, "num": "1", "label": "b"},
    {"type": "bars", "dur": 2.0, "title": "c", "items": [{"k": "x", "v": 0.6}]},
    {"type": "line", "dur": 2.0, "title": "d", "points": [1.0, 0.4]},
    {"type": "steps", "dur": 2.0, "title": "e", "items": ["甲", "乙"]},
]}
c1, n1 = CD.coerce(json.loads(json.dumps(raw)), seconds=30, shots_max=8, renorm=True)
c2, n2 = CD.coerce(json.loads(json.dumps(raw)), seconds=30, shots_max=8, renorm=False)
ok("coerce 两次都出表", c1 is not None and c2 is not None, (n1, n2))
tot1 = sum(x["dur"] for x in c1["shots"])
tot2 = sum(x["dur"] for x in c2["shots"])
ok("renorm=True 会往目标时长拉", abs(tot1 - 30) < 1.0, tot1)
near("renorm=False 不动 dur", tot2, 10.0, 0.02)
ok("renorm=True 有归一 note", any("按比例缩放" in x for x in n1), n1)
ok("renorm=False 没有归一 note", not any("按比例缩放" in x for x in n2), n2)

# draft 的返回值里带 touched/filled/tweak_by/total_after（不打网络的路径：改稿分支靠替身）
src = DRAFT_SRC
for k in ('"touched"', '"filled"', '"tweak_by"', '"total_after"'):
    ok("draft 返回带 %s" % k, k in src)
ok("build_prompt 要求模型自报 touched", "touched" in src and "程序会按这个清单" in src)
ok("改稿分支 renorm=not _tw", "renorm=not _tw" in src)
ok("touched 从原始 doc 取", "doc.get(\"touched\")" in src)


# ---------------------------------------------------------------- ② 连念

print("\n[② 连念 2–3 镜]")


def make_wav(path, sec, rate=24000):
    """造一条单声道 24k 的静音 wav，长度 sec 秒。"""
    n = int(rate * sec)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * n)
    return path


def wav_sec(path):
    with wave.open(str(path), "rb") as w:
        return w.getnframes() / float(w.getframerate())


a = make_wav(TMP / "a.wav", 1.0)
b = make_wav(TMP / "b.wav", 0.6)
c = make_wav(TMP / "c.wav", 0.4)
dst = TMP / "chain.wav"
r = CV.join_clips([str(a), str(b), str(c)], str(dst), gap_ms=80)
ok("join_clips ok", r.get("ok"), r)
eq("三段（segments 是各段秒数）", len(r.get("segments") or []), 3)
near("段一 1.0", (r.get("segments") or [0])[0], 1.0, 0.02)
near("拼起来 = 1.0+0.6+0.4+0.16", r.get("sec"), 2.16, 0.06)
near("真文件长度对得上", wav_sec(dst), 2.16, 0.06)
ok("字节数写了", r.get("bytes", 0) > 0, r.get("bytes"))
ok("临时目录没留", not list(TMP.glob("_jt_*")), list(TMP.glob("_jt_*")))
r2 = CV.join_clips([str(a), str(b)], str(TMP / "two.wav"), gap_ms=0)
near("gap=0 时正好是两段之和", r2.get("sec"), 1.6, 0.04)
r3 = CV.join_clips([], str(TMP / "no.wav"), gap_ms=80)
ok("空清单不 ok", not r3.get("ok"), r3)
ok("空清单有 err", bool(r3.get("err")), r3)

ok("_voice_chain 在 voice_try 之前", HLANE.index("def _voice_chain")
   < HLANE.index("def _h_post_lanes_codev_voice_try"))
ok("连念要 edit 才让过", "连念要带上剪辑表" in HLANE)
ok("最多 3 镜", "一次最多连念 3 镜" in HLANE)
ok("连念回 segments", '"segments"' in HLANE)
ok("连念有空句兜底", "空的" in HLANE or "缺字" in HLANE)
ok("join_clips 有 GAP_MS_DEFAULT 默认", "gap_ms=GAP_MS_DEFAULT" in VOICE_SRC)


# ---------------------------------------------------------------- ③ 卡点记时刻

print("\n[③ 卡点记时刻]")


def gen_hits(dur, shots):
    """照 codev_music 的口径造一批镜起点，只为验 hit_at 的形状。"""
    out = []
    t = 0.0
    for sh in shots:
        out.append(round(t, 3))
        t += float(sh.get("dur") or 0)
    return out


shots = PREV["shots"]
# 真跑一次配乐太贵（要 ffmpeg 合成 + 归一），这里只验"落账"和"读账画图"两段
fake_audio = TMP / "audio"
fake_audio.mkdir(parents=True, exist_ok=True)
hits_at = gen_hits(15.0, shots)
(fake_audio / "music.json").write_text(json.dumps(
    {"mono": False, "sec": 15.0, "hits": len(hits_at), "hit_at": hits_at,
     "ticks": len(hits_at), "style": "signal", "bed": "pad"}, ensure_ascii=False),
    encoding="utf-8")
rows = [{"shot": i + 1, "dur": s["dur"], "voice": 0} for i, s in enumerate(shots)]
png = TMP / "timeline_hit.png"
res = EA.timeline_png(str(png), PREV, rows, fake_audio, width=1240)
marks = (res or {}).get("marks") or {}
ok("时间条落了 png", png.is_file() and png.stat().st_size > 8000, png.stat().st_size if png.is_file() else 0)
eq("marks 记到 hit_at 的点数", marks.get("hit_at"), len(hits_at))
eq("marks 也记 hits", marks.get("hits"), len(hits_at))

# 只有 hits 没有 hit_at：退回底条，不画真线
(fake_audio / "music.json").write_text(json.dumps(
    {"hits": 4, "ticks": 4, "sec": 15.0}, ensure_ascii=False), encoding="utf-8")
png2 = TMP / "timeline_nohit.png"
marks2 = ((EA.timeline_png(str(png2), PREV, rows, fake_audio, width=1240) or {}).get("marks") or {})
eq("没 hit_at 时 marks.hit_at=0", marks2.get("hit_at"), 0)
eq("hits 还在", marks2.get("hits"), 4)
ok("两张图字节不同", png2.stat().st_size != png.stat().st_size,
   (png2.stat().st_size, png.stat().st_size))

(fake_audio / "music.json").write_text(json.dumps({"mono": True}, ensure_ascii=False),
                                       encoding="utf-8")
png3 = TMP / "timeline_none.png"
marks3 = ((EA.timeline_png(str(png3), PREV, rows, fake_audio, width=1240) or {}).get("marks") or {})
eq("没配乐时 hits=0", marks3.get("hits"), 0)
ok("三态各画出一张", png3.is_file() and png3.stat().st_size > 6000,
   png3.stat().st_size if png3.is_file() else 0)

ok("codev_music 落 hit_at", '"hit_at"' in MUSIC_SRC)
ok("hit_at 与 hits 同源（hits_at）", "hits_at" in MUSIC_SRC)
ok("导出说明有卡点秒数段", "配乐卡点落在第几秒" in HLANE)
ok("导出 note 是四行", "四行分别是" in HLANE)
ok("时间条注释写了三态", "hit_at" in ART_SRC and ("时刻未记" in ART_SRC or "三态" in ART_SRC))


# ---------------------------------------------------------------- ④ 裁块拉框

print("\n[④ 裁块自己拉框]")


def run_js(body, parts=None):
    """抽 lanes.js 里的函数丢进 node 跑；返回 (json, err)。"""
    if parts is None:
        parts = [_js.func_of(JS, "cvZoomRect"), _js.func_of(JS, "cvZoomStep")]
    return _js.run_node(parts, body)


rect_src = _js.func_of(JS, "cvZoomRect")
ok("抽到 cvZoomRect", "cvZoomRect" in rect_src and "zoomBoxLbl" in rect_src, rect_src[:120])
step_src = _js.func_of(JS, "cvZoomStep")
ok("抽到 cvZoomStep", "1.25" in step_src or "0.8" in step_src, step_src[:160])
pick_src = _js.func_of(JS, "cvZoomPick")
ok("抽到 cvZoomPick", "getBoundingClientRect" in pick_src, pick_src[:160])
import re as _re
_m = _re.search(r"CV_ZOOM_BOX\s*=\s*\[([^\]]+)\]", JS)
eq("默认框四个数", [float(x) for x in _m.group(1).split(",")] if _m else None,
   [0.30, 0.36, 0.40, 0.26])
ok("localStorage 键名固定", "lanes.codev.zoom" in JS)

# 点整帧：框中心挪到点击点，宽高不变
body = """
const cvZoom = { box: [0.30, 0.36, 0.40, 0.26], t: null, jid: null };
let saved = 0;
function cvZoomSave() { saved += 1; }
function $(id) {
  if (id === 'zoomFrame') {
    return { getBoundingClientRect: () => ({ left: 0, top: 0, width: 800, height: 600 }) };
  }
  return { textContent: '', style: {} };
}
cvZoomPick({ clientX: 400, clientY: 300 });
const out = { box: cvZoom.box.slice(), lbl: '', saved };
"""
got, err = run_js(body, [_js.func_of(JS, "cvZoomRect"), _js.func_of(JS, "cvZoomPick")])
ok("cvZoomPick 跑得起来", got is not None, err)
if got:
    bx = got["box"]
    near("点正中 → 框也居中", bx[0] + bx[2] / 2, 0.5, 0.02)
    near("宽高不变（宽）", bx[2], 0.40, 1e-9)
    near("宽高不变（高）", bx[3], 0.26, 1e-9)
    eq("挪了框就存（P125 真机撞出来的）", got.get("saved"), 1)

# 框大一档：宽高同比例放大、中心不动
body2 = """
const cvZoom = { box: [0.30, 0.36, 0.40, 0.26], t: 1.1, jid: 'x' };
let saved = 0;
function cvZoomSave() { saved += 1; }
function $(id) { return { textContent: '', style: {} }; }
cvZoomStep(1);
const out = { box: cvZoom.box.slice(), saved };
"""
got2, err2 = run_js(body2, [_js.func_of(JS, "cvZoomRect"), _js.func_of(JS, "cvZoomStep")])
ok("cvZoomStep 跑得起来", got2 is not None, err2)
if got2:
    b2 = got2["box"]
    near("大一档宽 = 0.40×1.25", b2[2], 0.5, 1e-6)
    near("大一档高 = 0.26×1.25", b2[3], 0.325, 1e-6)
    near("中心没动（x）", b2[0] + b2[2] / 2, 0.5, 0.01)
    near("中心没动（y）", b2[1] + b2[3] / 2, 0.49, 0.02)
    eq("步进也存", got2.get("saved"), 1)


# 镜号输入解析：`3` / `1,2,3` / `1-3` / `1 2 3` 都收（P125 连念的入口）
body3 = """
const out = {
  one: cvShotList('3'),
  csv: cvShotList('1,2,3'),
  dash: cvShotList('2-4'),
  space: cvShotList('1 2 3'),
  cn: cvShotList('1，3'),
  cap: cvShotList('1-9'),
  junk: cvShotList('abc,0,-2'),
  empty: cvShotList('  '),
};
"""
got3, err3 = run_js(body3, [_js.func_of(JS, "cvShotList")])
ok("cvShotList 跑得起来", got3 is not None, err3)
if got3:
    eq("单个数", got3["one"], [3])
    eq("逗号三镜", got3["csv"], [1, 2, 3])
    eq("区间 2-4", got3["dash"], [2, 3, 4])
    eq("空格分隔", got3["space"], [1, 2, 3])
    eq("中文逗号", got3["cn"], [1, 3])
    eq("超上限只留 3 个", got3["cap"], [1, 2, 3])
    eq("脏字符丢掉", got3["junk"], [])
    eq("空串给空数组", got3["empty"], [])



print("\n[⑤ 音效上列表]")
ok("后端出了 sfx 字段", 'out["sfx"]' in HLANE)
ok("sfx 读的是 audio/sfx.json", 'audio" / "sfx.json' in HLANE or 'audio" "sfx.json' in HLANE)
ok("sfx 一带套名", "套" in HLANE.split('out["sfx"]')[1][:400])
ok("前端字段白名单有 sfx", "j.sfx" in JS)
# P126：音效那一项改成了可点的（点一下切 3 秒试听），带 sfxtry: 前缀
ok("行上真的渲染了音效（可点试听）", "bits.push('sfxtry:' + j.sfx)" in JS)
ok("音效那一项渲染成能点的元素", 'class="sfx-try"' in JS)


# 用一个假 out_dir 真跑一次摘要函数（只验 sfx 这一段）
def fake_job_dir(with_sfx=True, kit="data", n=10):
    d = Path(tempfile.mkdtemp(prefix="p125sfx_", dir=str(TMP)))
    (d / "audio").mkdir(parents=True, exist_ok=True)
    body = {"n": n, "by_kind": {"in": 5}, "kit": kit, "kit_why": "过半",
            "events": [{"at": i * 0.1} for i in range(n)]}
    if not with_sfx:
        body = {"n": 0, "events": []}
    (d / "audio" / "sfx.json").write_text(json.dumps(body, ensure_ascii=False),
                                          encoding="utf-8")
    (d / "edit.json").write_text(json.dumps(PREV, ensure_ascii=False),
                                 encoding="utf-8")
    (d / "job.json").write_text(json.dumps({"lane": "codev"}, ensure_ascii=False),
                                encoding="utf-8")
    return d


d1 = fake_job_dir(True, "data", 10)
s1 = HL._codev_summary(d1)
eq("摘要里真的写了音效", s1.get("sfx"), "10 个 · 数据套")
eq("摘要的 shots 照旧", s1.get("shots"), 5)

d2 = fake_job_dir(True, "soft", 3)
eq("文字套文案", HL._codev_summary(d2).get("sfx"), "3 个 · 文字套")

d3 = fake_job_dir(False)
s3 = HL._codev_summary(d3)
ok("没有音效时整条不出现", not s3.get("sfx"), s3.get("sfx"))

d4 = fake_job_dir(True, "weird", 2)
eq("套名不认识时只报个数", HL._codev_summary(d4).get("sfx"), "2 个")


# ---------------------------------------------------------------- ⑥ 4K 代价

print("\n[⑥ 4K 长片耗时]")
sp = ROOT / "docs" / "P125" / "speed.json"
if sp.is_file():
    spd = json.loads(sp.read_text(encoding="utf-8"))
    runs = spd.get("runs") or []
    ok("两次都跑了", len(runs) == 2, len(runs))
    s1080 = next((r for r in runs if r.get("scale") == 1), {})
    s4k = next((r for r in runs if r.get("scale") == 2), {})
    ok("1080 是 done", s1080.get("status") == "done", s1080.get("status"))
    ok("4K 是 done", s4k.get("status") == "done", s4k.get("status"))
    if s4k.get("sec") and s1080.get("sec"):
        near("ratio 与两次秒数自洽", spd.get("ratio"),
             round(s4k["sec"] / s1080["sec"], 2), 0.02)
        ok("ratio 落在 1.5–8 之间（离谱就该查）",
           1.5 <= spd.get("ratio", 0) <= 8, spd.get("ratio"))
else:
    ok("speed.json 存在（测速没跑就别假装有）", False, "缺 docs/P125/speed.json")


# ---------------------------------------------------------------- 收尾

print("\n清理临时目录 %s" % TMP)
shutil.rmtree(str(TMP), ignore_errors=True)
print("\nP125：通过 %d，失败 %d" % (OK[0], OK[1]))
sys.exit(0 if OK[1] == 0 else 1)
