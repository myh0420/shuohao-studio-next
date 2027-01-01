# -*- coding: utf-8 -*-
"""P160 单测：体检结论上列表行 / 独立体检账 final_checks.json / 一键重检接口 /
单镜过短进体检 / 代码视频主题上详情 / 体检门限可配。

跑法（在项目根）：
    set PYTHONNOUSERSITE=1
    set PYTHONPATH=<root>\\scripts;<root>\\webapp;<root>\\tests\\lanes
    python tests\\lanes\\selftest_p160_batch.py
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
for _p in (str(ROOT / "webapp"), str(ROOT / "webapp" / "lanes"), str(ROOT / "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

OK = [0, 0]
JS = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
HTML = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")
TALK_SRC = (ROOT / "webapp" / "lanes" / "talk.py").read_text(encoding="utf-8")
CODEV_SRC = src_of("lanes/codev.py")
HAND_SRC = (ROOT / "webapp" / "handlers_lanes.py").read_text(encoding="utf-8")
SRV_SRC = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")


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
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
           "-f", "lavfi", "-i", video]
    if audio:
        cmd += ["-f", "lavfi", "-i", audio, "-shortest"]
    else:
        cmd += ["-an"]
    cmd += ["-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast",
            "-c:a", "aac", "-ar", "44100", str(path)]
    return _ff(cmd) == 0


def _fresh_cfg():
    """每次重新读配置（缓存按 mtime，测试里改成同一 mtime 会命中旧值）。"""
    import mediacheck as _mc
    return _mc.load_cfg(force=True)


# ── 1. 门限可配：读文件 / 缺键回落 / 坏值记账 ─────────────────────────────
print("[1] 门限配置")
import mediacheck as MC                                    # noqa: E402

cfg = _fresh_cfg()
eq("真文件读到了（shot_min 1.6）", round(cfg["shot_min"], 2), 1.6)
eq("没有坏键", cfg["bad"], [])
ok("键齐（11 个门限）", all(k in cfg for k in (
    "black_bad", "black_warn", "sil_long_bad", "sil_long_warn",
    "sil_ratio_bad", "sil_ratio_warn", "av_bad", "av_warn",
    "hum_zcr", "hum_rms_db", "shot_min")), sorted(cfg))
ok("默认表与文件同值", all(
    round(float(cfg[k]), 6) == round(float(MC.DEFAULTS[k]), 6) for k in MC.DEFAULTS),
    [(k, cfg[k], MC.DEFAULTS[k]) for k in MC.DEFAULTS
     if round(float(cfg[k]), 6) != round(float(MC.DEFAULTS[k]), 6)])

_tmpd = Path(tempfile.mkdtemp())
_orig = MC.CFG_FILE
MC.CFG_FILE = _tmpd / "nope.json"
MC._CFG.update({"mtime": None, "data": None})
c0 = MC.load_cfg(force=True)
eq("文件不在 → 回落默认且 file=None", c0["file"], None)
eq("文件不在 → 不算坏键", c0["bad"], [])

MC.CFG_FILE = _tmpd / "bad.json"
MC.CFG_FILE.write_text(json.dumps({"shot_min": "一点六", "black_bad": 1.4}),
                       encoding="utf-8")
MC._CFG.update({"mtime": None, "data": None})
c1 = MC.load_cfg(force=True)
eq("坏值回落默认", round(c1["shot_min"], 2), 1.6)
eq("好值生效", round(c1["black_bad"], 2), 1.4)
eq("坏键被记下", c1["bad"], ["shot_min 不是数字：'一点六'"])

MC.CFG_FILE.write_text("{ 这不是 json", encoding="utf-8")
MC._CFG.update({"mtime": None, "data": None})
c2 = MC.load_cfg(force=True)
ok("坏 JSON 不抛错，全回落默认", round(c2["shot_min"], 2) == 1.6 and
   c2["bad"] and c2["bad"][0].startswith("读不动"))
MC.CFG_FILE = _orig
MC._CFG.update({"mtime": None, "data": None})

# ── 2. judge 用 cfg 而不是硬编码常量 ────────────────────────────────────
print("[2] 判据跟着门限走")
_doc = {"exists": True, "has_video": True, "has_audio": True,
        "video_sec": 10.0, "audio_sec": 10.0, "av_diff": 0.0,
        "black": {"longest": 0.5, "total": 0.5, "n": 1, "spans": [{"start": 1.0, "dur": 0.5}]},
        "silence": {"longest": 0.2, "total": 0.2, "n": 1, "spans": [{"start": 4.0, "dur": 0.2}]},
        "hum": {"hum": False, "zcr": 0.09, "rms_db": -20.0}}
loose = {"black_bad": 0.8, "black_warn": 0.3, "sil_long_bad": 3.0, "sil_long_warn": 1.5,
         "sil_ratio_bad": 0.60, "sil_ratio_warn": 0.35, "av_bad": 0.35, "av_warn": 0.15,
         "hum_zcr": 0.02, "hum_rms_db": -38.0, "shot_min": 1.6}
strict = dict(loose, black_bad=0.4, black_warn=0.2)
j_loose = MC.judge(_doc, cfg=loose)
j_strict = MC.judge(_doc, cfg=strict)
ok("默认门限下 0.5 秒黑帧只是警告", j_loose["ok"] and
   any("几乎全黑" in x for x in j_loose["warnings"]), j_loose)
ok("收紧到 0.4 就判缺陷", (not j_strict["ok"]) and
   any("画面全黑" in x for x in j_strict["problems"]), j_strict)
eq("同一份探针、两套门限、两套结论", j_loose["problems"], [])

# ── 3. 单镜过短 ─────────────────────────────────────────────────────────
print("[3] 单镜过短")
sh = MC.probe_shots([{"id": 1, "dur": 2.4}, {"id": 2, "dur": 0.9},
                     {"i": 3, "sec": 1.0}, {"i": 4, "t0": 0.0, "t1": 2.0},
                     {"id": 5}, "不是字典"], min_sec=1.6)
eq("统计镜数", sh["n"], 6)
eq("挑出 2 镜（dur 0.9 / sec 1.0）", [x["i"] for x in sh["too_short"]], [2, 3])
ok("t0/t1 算得出 2.0 秒不误判", all(x["i"] != 4 for x in sh["too_short"]), sh)
eq("读不出时长的跳过、不猜", len([x for x in sh["too_short"] if x["i"] == 5]), 0)
sh0 = MC.probe_shots(None, min_sec=1.6)
eq("没有表 → 空结果", (sh0["n"], sh0["too_short"]), (0, []))
_d2 = dict(_doc, shots=sh)
j2 = MC.judge(_d2, cfg=loose)
ok("单镜过短进 problems", any("短于 1.6 秒" in x for x in j2["problems"]), j2["problems"])
ok("problems 里点了镜号", any("第 2 镜 0.9s" in x for x in j2["problems"]), j2["problems"])

# ── 4. write_record：独立一份账 ─────────────────────────────────────────
print("[4] final_checks.json")
out = Path(tempfile.mkdtemp())
rec = MC.write_record(out, _d2, j2, loose)
p = out / "final_checks.json"
ok("文件落盘", p.is_file())
ok("没有 .tmp 残留", not (out / "final_checks.json.tmp").exists())
got = json.loads(p.read_text(encoding="utf-8"))
eq("ok 跟着判据", got["ok"], False)
ok("problems 原样带过去", any("短于 1.6 秒" in x for x in got["problems"]))
ok("门限记进账（含 shot_min）", round(float(got["cfg"]["shot_min"]), 2) == 1.6)
ok("不带 bad / file 两个内部键", "bad" not in got["cfg"] and "file" not in got["cfg"])
ok("探针原样保留", got["media"]["black"]["longest"] == 0.5)
ok("cfg_bad 是列表", isinstance(got["cfg_bad"], list))
ok("返回值和落盘一致", (rec or {}).get("at") == got["at"])
# 覆盖写：第二次记录应当是第二条，不是追加
rec2 = MC.write_record(out, {"exists": True}, {"ok": True, "problems": [], "warnings": []}, loose)
got2 = json.loads(p.read_text(encoding="utf-8"))
eq("覆盖而不是追加", got2["at"], (rec2 or {}).get("at"))
eq("新结论替旧结论", got2["ok"], True)

# ── 5. 接线：两条支路写账 / 列表行字段 / 接口 / 页面 ─────────────────────
print("[5] 接线")
ok("talk T6 调 write_record", "write_record(ctx.output_path" in TALK_SRC)
ok("talk T6 取 shot_plan 判单镜", "probe_shots(_plan.get(\"shots\")" in TALK_SRC)
ok("codev C6 调 write_record", "write_record(out, _md, _mv, _mcfg" in CODEV_SRC)
ok("codev C6 按 edit 的表判单镜", "probe_shots(edit.get(\"shots\")" in CODEV_SRC)
ok("两条支路都过 cfg 给 judge", "cfg=_mcfg" in TALK_SRC and "cfg=_mcfg" in CODEV_SRC)
ok("后端有 _media_into", "def _media_into(out, out_dir)" in HAND_SRC)
ok("codev 摘要接了 _media_into", "_media_into(out, out_dir)" in HAND_SRC)
ok("talk 摘要接了 _media_into", "_media_into(_ret, out_dir)" in HAND_SRC)
ok("后端只读 final_checks.json，不重探片", 'final_checks.json' in HAND_SRC
   and '_fc = _read_json(path, {})' in HAND_SRC)
ok("路由注册了 media-check", "'^/api/job/([^/]+)/media-check$'" in SRV_SRC)
ok("handler 存在", "def _h_post_job_media_check" in HAND_SRC)
ok("重检不重跑管线（只 probe + write_record）",
   "restart" not in HAND_SRC.split("def _h_post_job_media_check")[1].split("def _h_post_job_codev_prev_pin")[0]
   and "write_record" in HAND_SRC.split("def _h_post_job_media_check")[1].split("def _h_post_job_codev_prev_pin")[0])
ok("前端 codev 行挂 media 胶囊", "bits.push('media:'" in JS)
ok("前端口播行也挂 media 胶囊", "P160：成片体检也上口播行" in JS)
ok("前端渲染 case（可点）", "class=\"media-pill${_bad ? ' bad' : ''}\"" in JS)
ok("胶囊点击开详情并滚到 mediaBlock", "'#mediaAgain'" in JS and "document.getElementById('mediaBlock')" in JS)
ok("详情里两个 mediaBlock（口播 + codev）", JS.count('id="mediaBlock"') == 2, JS.count('id="mediaBlock"'))
ok("详情里有重新体检按钮", JS.count('id="mediaAgain"') == 2, JS.count('id="mediaAgain"'))
ok("codev 详情显示主题", '<span class="k">主题</span>' in JS)
eq("CSS 有 .media-pill", ".media-pill{" in HTML, True)
ok("CSS 有 bad 态", ".media-pill.bad{" in HTML)
ok("CSS 可点（hover 亮）", ".media-pill:hover" in HTML)

# ── 6. 真跑：造一条片子，从探针到记账一条线 ───────────────────────────────
print("[6] 真跑 ffmpeg")
tmp = Path(tempfile.mkdtemp())
mp4 = tmp / "E01.mp4"
made = _clip(mp4, video="color=c=0x101820:s=128x72:d=2",
             audio="sine=frequency=320:duration=2")
ok("造片成功", made and mp4.is_file())
md = MC.probe(mp4, with_hum=True)
eq("有视频轨", md["has_video"], True)
eq("有音轨", md["has_audio"], True)
ok("时长约 2 秒", 1.5 < float(md["video_sec"]) < 2.6, md.get("video_sec"))
md["shots"] = MC.probe_shots([{"id": 1, "dur": 1.2}, {"id": 2, "dur": 0.8}], min_sec=1.6)
judged = MC.judge(md, want_voice=True, cfg=MC.load_cfg())
ok("两镜全过短 → 进 problems", any("短于 1.6 秒" in x for x in judged["problems"]), judged)
rec3 = MC.write_record(tmp, md, judged, MC.load_cfg())
ok("真片子的账也落盘", (tmp / "final_checks.json").is_file() and rec3 is not None)
eq("账里的具名门限是文件里的值", round(float(rec3["cfg"]["shot_min"]), 2), 1.6)
# 纯配乐片不许拿"大半时间没声"说事
sil = dict(md, silence={"longest": 5.0, "total": 6.0, "n": 2,
                        "spans": [{"start": 0.0, "dur": 5.0}, {"start": 7.0, "dur": 1.0}]},
           audio_sec=10.0)
j_v = MC.judge(sil, want_voice=True, cfg=MC.load_cfg())
j_nv = MC.judge(sil, want_voice=False, cfg=MC.load_cfg())
ok("有人声时 5 秒静音判缺陷", any("彻底没声" in x for x in j_v["problems"]), j_v)
ok("纯配乐片不判「大半没声」", all("没人声" not in x for x in j_nv["warnings"]), j_nv)

print("\n%d/%d" % (OK[0], OK[0] + OK[1]))
sys.exit(0 if OK[1] == 0 else 1)
