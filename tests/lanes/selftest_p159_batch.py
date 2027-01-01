# -*- coding: utf-8 -*-
"""P159 单测：成片体检（黑帧 / 静音 / 音画差 / 低频长音）接进两条支路 /
口播背景层账上页面 / 短视频配方从 4 条拆成 8 条。

跑法（在项目根）：
    set PYTHONNOUSERSITE=1
    set PYTHONPATH=<root>\\scripts;<root>\\webapp;<root>\\tests\\lanes
    python tests\\lanes\\selftest_p159_batch.py
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of  # noqa: E402  P184：codev.py 已拆成 7 个模块
sys.path.insert(0, str(HERE))
for _p in (str(ROOT / "webapp"), str(ROOT / "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

OK = [0, 0]
JS = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
TALK_SRC = (ROOT / "webapp" / "lanes" / "talk.py").read_text(encoding="utf-8")
CODEV_SRC = src_of("lanes/codev.py")


def ok(name, cond, why=""):
    if cond:
        OK[0] += 1
        print("  ok    %s" % name)
    else:
        OK[1] += 1
        print("  FAIL  %s%s" % (name, ("  " + str(why)) if why else ""))
    return bool(cond)


def eq(name, got, want):
    return ok(name, got == want, "got=%r want=%r" % (got, want))


def _ff(args):
    r = subprocess.run(args, capture_output=True)
    return r.returncode


def _clip(path, video="color=c=0x203040:s=128x72:d=2", audio=None):
    a = ["-f", "lavfi", "-i", "color=c=0x203040:s=128x72:d=2"]
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", video]
    if audio:
        cmd += ["-f", "lavfi", "-i", audio, "-shortest"]
    else:
        cmd += ["-an"]
    cmd += ["-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast",
            "-c:a", "aac", "-ar", "44100", str(path)]
    return _ff(cmd) == 0


# ── 1. 配方：4 条拆成 8 条 ──────────────────────────────────────────────
print("[1] 短视频配方 4 → 8 条")
from lanes import recipes  # noqa: E402

data = recipes.load(force=True)
ids = recipes.ids()
eq("配方条数是 8", len(ids), 8)
for _i in ("hook_3s", "fast_cut", "caption_card", "cta_end"):
    ok("新拆的 %s 在表里" % _i, _i in ids)
ok("旧 hook_fast 还在（老任务续跑不能断）", "hook_fast" in ids)
ok("explainer_slow / documentary / still_clean 一个没丢",
   all(x in ids for x in ("explainer_slow", "documentary", "still_clean")))
_h3 = recipes.resolve("hook_3s")
eq("hook_3s 幅度 7%", round(_h3["zoom"], 3), 1.07)
ok("hook_3s 每镜推近", _h3["dir"] == "all-in")
ok("hook_3s 超出安全线要报警（贴边字会被切）", len(_h3["warns"]) == 1,
   _h3["warns"])
_cap = recipes.resolve("caption_card")
eq("caption_card 只推 1.5%", round(_cap["zoom"], 3), 1.015)
_bad_dur = [r["id"] for r in data["recipes"]
            if any(k in r for k in ("dur", "sec", "length", "shot_sec"))]
ok("配方里没有任何时长字段（配方改时长会让音画错位）", not _bad_dur, _bad_dur)
try:
    recipes.resolve("hook_3")
    ok("未知配方要抛错（不许静默回落）", False)
except recipes.RecipeError as e:
    ok("未知配方抛 RecipeError", "hook_3" in str(e))

# ── 2. 判据：纯字典，不跑 ffmpeg ─────────────────────────────────────────
print("[2] 判据（problems 参与交付合格，warnings 只提示）")
from lanes import mediacheck as mc  # noqa: E402

BASE = {"exists": True, "bytes": 1_000_000, "has_video": True, "has_audio": True,
        "video_sec": 20.0, "audio_sec": 20.0, "av_diff": 0.0,
        "black": {"spans": [], "n": 0, "total": 0.0, "longest": 0.0},
        "silence": {"spans": [], "n": 0, "total": 0.0, "longest": 0.0},
        "hum": {"rms_db": -20.0, "zcr": 0.08, "hum": False}}


def doc(**kw):
    d = json.loads(json.dumps(BASE))
    for k, v in kw.items():
        if k in ("black", "silence", "hum") and isinstance(v, dict):
            d[k].update(v)
        else:
            d[k] = v
    return d


_v = mc.judge(BASE)
ok("干净片判通过", _v["ok"] and not _v["problems"], _v)
_v = mc.judge({"exists": False})
ok("文件不在 → 不合格并说清", (not _v["ok"]) and "不在" in _v["problems"][0], _v)
_v = mc.judge(doc(has_audio=False))
ok("没有音轨 → problems 说「一点声都没有」",
   any("没有音轨" in x for x in _v["problems"]), _v["problems"])
_v = mc.judge(doc(black={"spans": [{"start": 3.0, "end": 4.4, "dur": 1.4}],
                       "n": 1, "total": 1.4, "longest": 1.4}))
ok("黑 1.4 秒 → 判缺陷", any("全黑" in x for x in _v["problems"]), _v["problems"])
ok("黑帧那句话说清第几秒起多久",
   any("第 3.0s 起 1.4s" in x for x in _v["problems"]), _v["problems"])
_v = mc.judge(doc(black={"spans": [{"start": 8.0, "end": 8.5, "dur": 0.5}],
                       "n": 1, "total": 0.5, "longest": 0.5}))
ok("黑 0.5 秒只 warning 不判缺陷",
   _v["ok"] and any("几乎全黑" in x for x in _v["warnings"]), _v)
_v = mc.judge(doc(silence={"spans": [{"start": 2.0, "end": 6.5, "dur": 4.5}],
                          "n": 1, "total": 4.5, "longest": 4.5}))
ok("静音 4.5 秒 → 判缺陷", any("彻底没声" in x for x in _v["problems"]), _v["problems"])
_v = mc.judge(doc(silence={"spans": [{"start": 2.0, "end": 4.0, "dur": 2.0}],
                          "n": 1, "total": 2.0, "longest": 2.0}))
ok("静音 2 秒只 warning", _v["ok"] and any("静音" in x for x in _v["warnings"]), _v)
_v = mc.judge(doc(silence={"spans": [], "n": 0, "total": 8.0, "longest": 1.0},
                  audio_sec=20.0))
ok("总静音占四成（没人声时间长）warning 一条",
   _v["ok"] and any("没人声" in x for x in _v["warnings"]), _v)
_v = mc.judge(doc(silence={"spans": [], "n": 0, "total": 8.0, "longest": 1.0}), want_voice=False)
ok("纯配乐片（want_voice=False）不拿没人声说事", not any("没人声" in x for x in _v["warnings"]), _v)
_v = mc.judge(doc(av_diff=0.42))
ok("音画差 0.42s → 判缺陷", any("音画差" in x for x in _v["problems"]), _v["problems"])
_v = mc.judge(doc(av_diff=0.18))
ok("音画差 0.18s 只 warning", _v["ok"] and any("容差里" in x for x in _v["warnings"]), _v)
_v = mc.judge(doc(hum={"rms_db": -22.0, "zcr": 0.003, "hum": True}))
ok("低频长音 → warning 里说「一直嗡」",
   any("嗡" in x for x in _v["warnings"]), _v["warnings"])
ok("「一直嗡」不判缺陷（只会提示）", _v["ok"], _v["problems"])
_v = mc.judge(doc(hum={"rms_db": -55.0, "zcr": 0.001, "hum": False}))
ok("够静又平的长音不算（-55dB 听不出来）", not any("嗡" in x for x in _v["warnings"]), _v)

# ── 3. 真跑 ffmpeg：探针能读出来 ──────────────────────────────────────────
print("[3] 真跑 ffmpeg（2 秒小片，验证探针不是空转）")
tmp = Path(tempfile.mkdtemp(prefix="p159_"))
_norm = tmp / "norm.mp4"
_hum = tmp / "hum.mp4"
_noau = tmp / "noaudio.mp4"
ok("造正常片（噪声当人声：过零率高）",
   _clip(_norm, audio="anoisesrc=d=2:c=pink:r=44100:a=0.2"))
ok("造低频长音片（200Hz 正弦）",
   _clip(_hum, audio="sine=frequency=200:duration=2"))
ok("造无音轨片", _clip(_noau))
if (_norm.is_file() and _hum.is_file() and _noau.is_file()):
    _d = mc.probe(_norm)
    ok("正常片：两条轨都读到", _d["has_video"] and _d["has_audio"],
       (_d["has_video"], _d["has_audio"]))
    ok("正常片：时长 2 秒上下", 1.6 <= float(_d["video_sec"] or 0) <= 2.6, _d["video_sec"])
    ok("正常片：没有黑帧", float(_d["black"]["longest"] or 0) < 0.8, _d["black"])
    ok("正常片：过零率读到了且不判长音", _d["hum"]["zcr"] is not None
       and not _d["hum"]["hum"], _d["hum"])
    _h = mc.probe(_hum)
    ok("低频 200Hz：判成长音", _h["hum"]["hum"] is True, _h["hum"])
    _n = mc.probe(_noau)
    ok("无音轨片：has_audio=False", _n["has_audio"] is False, _n.get("audio_sec"))
    ok("无音轨片：judge 判不合格",
       any("没有音轨" in x for x in mc.judge(_n)["problems"]))
    _black = tmp / "black.mp4"
    if _clip(_black, video="color=c=black:s=128x72:d=2", audio="sine=frequency=440:duration=2") \
            and _black.is_file():
        _b = mc.probe(_black)
        ok("全黑片：黑帧段被量出来（≥1.5 秒）",
           float(_b["black"]["longest"] or 0) >= 1.5, _b["black"])
else:
    ok("造片失败，跳过第 3 段（本机没 ffmpeg？）", False, str(tmp))

# ── 4. CLI 复检口 ────────────────────────────────────────────────────────
print("[4] 单独复检口 scripts/check_media.py")
CLI = ROOT / "scripts" / "check_media.py"
ok("复检脚本在", CLI.is_file())
if _norm.is_file():
    rc = _ff([sys.executable, str(CLI), str(_norm), "--json"])
    eq("对正常片 --json 退出码 0", rc, 0)
    rc2 = _ff([sys.executable, str(CLI), str(_noau)])
    eq("对无音轨片退出码 1（不合格）", rc2, 1)
    rc3 = _ff([sys.executable, str(CLI), str(tmp / "nope.mp4")])
    eq("文件不在退出码 2", rc3, 2)

# ── 5. 两条支路都接上了 ─────────────────────────────────────────────────
print("[5] 接线：codev C6 与 talk T6 共用同一份体检")
ok("codev 里 import mediacheck", "import mediacheck as _mc" in CODEV_SRC)
ok("codev 报告写 metrics.media", 'report["metrics"]["media"] = _md' in CODEV_SRC)
ok("codev 体检问题并进 problems", 'report["problems"].append(_x)' in CODEV_SRC)
ok("codev 按 has_voice 判（纯配乐片不拿没人声说事）",
   "want_voice=bool(has_voice)" in CODEV_SRC)
ok("codev 体检挂了不拖垮出片",
   "成片体检没跑成" in CODEV_SRC and "noqa: BLE001" in CODEV_SRC)
ok("talk T6 里 import mediacheck", "import mediacheck as _mc" in TALK_SRC)
ok("talk 报告写 info.media", 'info["media"] = _md' in TALK_SRC)
ok("talk 体检问题并进 problems", 'problems.append(_x)' in TALK_SRC)
ok("talk 体检只在成片存在时跑", '_mp4.is_file()' in TALK_SRC)
ok("talk 快照把 media 交给前端", '"media": (info.get("media") or None)' in TALK_SRC)
ok("talk 快照把背景层账交给前端", '"art": _art,' in TALK_SRC)
ok("背景层账从 frames/t4.json 读（不是猜的）",
   '_snap.json_or_empty(out / "frames" / "t4.json")' in TALK_SRC)

# ── 6. 前端把这三件事显示出来 ───────────────────────────────────────────
print("[6] 前端：口播黑帧/起伏/背景层 + 代码视频成片体检")
ok("口播质检有「黑帧」一格", "黑帧" in JS)
ok("口播质检有「声音起伏」（过零率）", "过零率" in JS)
ok("口播质检有「背景层 N/镜数」", "${n}/${art.shots} 镜带底图" in JS)
ok("背景层为 0 时明说没有插画素材", "这次没有插画素材" in JS)
ok("背景层退纯色底也要说几镜", "已退纯色底" in JS)
ok("代码视频详情有「成片体检」一行", "成片体检" in JS)
ok("代码视频把「像一直嗡」挂出来", "像一直嗡" in JS)
ok("代码视频黑帧 ≥0.8s 标「判缺陷」", "判缺陷" in JS)
ok("代码视频静音 ≥3s 标「判缺陷」", "badSil" in JS)

print("\n%d/%d 通过" % (OK[0], OK[0] + OK[1]))
sys.exit(0 if OK[1] == 0 else 1)
