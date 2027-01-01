"""P30：媒体原语层（scripts/media）——每个动作都要真跑，不许 mock ffmpeg。

mock 掉的正是最容易错的地方：切点误差、响度 -inf、字幕路径被盘符吃掉、
concat 规格不一致却 exit 0。所以这里现场用 lavfi 造素材，全部真跑。

跑法：
    PYTHONPATH=<root>\scripts <项目 python> tests\lanes\selftest_media.py
"""
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import media as M  # noqa: E402

OUT = ROOT / "output" / "_tests" / "p30"
FIX = OUT / "fixtures"
FF = M.ffmpeg_exe()

_ok = 0
_bad = []
_cases = []


def check(label, cond, detail=""):
    global _ok
    if cond:
        _ok += 1
        print("  ok   %s" % label)
    else:
        _bad.append(label)
        print("  FAIL %s %s" % (label, detail))


def record(name, r, note=""):
    """把每次原语调用的真实结果记下来，最后写成 report.json 给证据页用。"""
    _cases.append({
        "name": name,
        "note": note,
        "action": getattr(r, "action", ""),
        "ok": bool(getattr(r, "ok", False)),
        "seconds": getattr(r, "seconds", 0),
        "output": getattr(r, "output", None),
        "error": getattr(r, "error", None),
        "warning": list(getattr(r, "warning", []) or []),
        "raw_cmd": getattr(r, "raw_cmd", None),
        "meta": {k: v for k, v in (getattr(r, "meta", {}) or {}).items() if k != "raw"},
    })
    return r


def gen(name, args, timeout=120):
    dest = FIX / name
    cmd = [FF, "-y", "-hide_banner", "-loglevel", "error"] + [str(a) for a in args] + [str(dest)]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timeout)
    if r.returncode != 0:
        raise SystemExit("造素材失败 %s：%s" % (name, (r.stderr or "")[-600:]))
    return dest


def main():
    if not FF:
        raise SystemExit("找不到 ffmpeg，P30 的测试必须真跑，不能 mock")
    if OUT.exists():
        shutil.rmtree(OUT)
    FIX.mkdir(parents=True, exist_ok=True)

    print("① 登记表 / 工具")
    check("REGISTRY 有 10 个动作", len(M.REGISTRY) == 10, M.names())
    desc = M.describe()
    check("describe 每项都有中文名和参数说明",
          all(d["label"] and d["args"] and d["returns"] for d in desc))
    check("registry.get 取得到 cut", callable(M.get("cut")))
    try:
        M.get("nope")
        bad = False
    except KeyError as e:
        bad = "没有这个原语" in str(e)
    check("registry.get 取不到时说人话", bad)
    check("ffmpeg / ffprobe 都在", M.require_tools() == "", M.require_tools())

    print("② 造素材（lavfi，真文件）")
    src = gen("src.mp4", ["-f", "lavfi", "-i", "testsrc2=size=320x240:rate=30:duration=3",
                          "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=3",
                          "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                          "-ac", "2", "-shortest"])
    noaudio = gen("noaudio.mp4", ["-f", "lavfi", "-i", "testsrc2=size=320x240:rate=30:duration=2",
                                  "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an"])
    black = gen("black.mp4", ["-f", "lavfi", "-i", "color=c=black:size=320x240:rate=30:duration=1.5",
                              "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an"])
    audio_only = gen("audio.m4a", ["-f", "lavfi", "-i", "sine=frequency=440:duration=1.5",
                                   "-c:a", "aac"])
    silence = gen("silence.mp4", [
        "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=30:duration=4",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=1",
        "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo:d=2",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=1",
        "-filter_complex", "[1:a][2:a][3:a]concat=n=3:v=0:a=1[a]",
        "-map", "0:v", "-map", "[a]", "-t", "4",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac"], timeout=180)
    zero = FIX / "zero.mp4"
    zero.write_bytes(b"")
    trunc = FIX / "truncated.mp4"
    raw = src.read_bytes()
    trunc.write_bytes(raw[: int(len(raw) * 0.55)])
    srt = FIX / "caps.srt"
    srt.write_text("1\n00:00:00,200 --> 00:00:01,200\n第一句字幕\n\n"
                   "2\n00:00:01,300 --> 00:00:02,800\n第二句，用来验证换行与行首标点\n",
                   encoding="utf-8")
    check("5 个视频 + 1 个音频 + 0 字节 + 截断件都造好了",
          all(p.exists() for p in (src, noaudio, black, audio_only, silence, zero, trunc)))

    print("③ probe：三种量不出来要分开")
    r = record("probe 正常", M.probe(src))
    check("probe 正常 ok", r.ok, r.error)
    check("时长 ≈ 3s", abs(float(r.meta["dur"]) - 3.0) < 0.15, r.meta.get("dur"))
    check("画布 320x240", (r.meta["video"]["width"], r.meta["video"]["height"]) == (320, 240))
    check("帧率 30", abs(float(r.meta["video"]["fps"]) - 30.0) < 0.2, r.meta["video"].get("fps"))
    check("有音轨", r.meta["has_audio"] is True)
    check("raw_cmd 是 ffprobe 命令行", "ffprobe" in (r.raw_cmd or ""), r.raw_cmd)
    r = record("probe 0 字节", M.probe(zero))
    check("0 字节 fail 且说「0 字节」", (not r.ok) and "0 字节" in (r.error or ""), r.error)
    r = record("probe 不存在", M.probe(FIX / "nope.mp4"))
    check("不存在 fail 且说「不存在」", (not r.ok) and "不存在" in (r.error or ""), r.error)
    r = record("probe 截断件", M.probe(trunc))
    check("截断件判坏（不是 ok）", not r.ok, r.error)
    r = record("dur_of", M.probe(audio_only))
    check("纯音频也能量（has_video=False / has_audio=True）",
          r.ok and not r.meta["has_video"] and r.meta["has_audio"])

    print("④ cut：精准切 / 关键帧 / 三种坏参数")
    dest = OUT / "cut_precise.mp4"
    r = record("cut precise 0.5→1.5", M.cut(src, 0.5, 1.5, dest))
    check("precise ok", r.ok, r.error)
    check("切出 1.0s（±0.2）", abs(float(r.meta["dur"]) - 1.0) <= 0.2, r.meta["dur"])
    check("meta 记了切点", r.meta.get("start") == 0.5 and r.meta.get("end") == 1.5)
    check("raw_cmd 里有 -ss 和 ffmpeg", "ffmpeg" in (r.raw_cmd or "") and "-ss" in (r.raw_cmd or ""))
    r = record("cut keyframe 1.0→2.0", M.cut(src, 1.0, 2.0, OUT / "cut_kf.mp4", mode="keyframe"))
    check("keyframe ok", r.ok, r.error)
    r = record("cut 终点<=起点", M.cut(src, 2.0, 2.0))
    check("终点不在起点之后 → fail 且说清", (not r.ok) and "之后" in (r.error or ""), r.error)
    r = record("cut 起点越界", M.cut(src, 9.0, 10.0))
    check("起点到片尾 → fail 且给源时长", (not r.ok) and "片尾" in (r.error or ""), r.error)
    r = record("cut 源不存在", M.cut(FIX / "nope.mp4", 0, 1))
    check("源不存在 → fail", (not r.ok) and "不存在" in (r.error or ""), r.error)
    r = record("cut 终点超时长", M.cut(src, 2.2, 9.0, OUT / "cut_over.mp4"))
    check("终点超时长 → ok 但给警告", r.ok and any("按片尾截" in w for w in r.warning), r.warning)

    print("⑤ audio：响度 -inf 必须判失败，归一要复量")
    r = record("loudness 正常", M.loudness(src))
    check("量出 LUFS", r.ok and isinstance(r.meta.get("lufs"), (int, float)), r.meta.get("lufs"))
    check("LUFS 在合理区间", r.ok and -30 < float(r.meta["lufs"]) < 0, r.meta.get("lufs"))
    r = record("loudness 无音轨", M.loudness(noaudio))
    check("无音轨 → fail 且说「没有音轨」", (not r.ok) and "没有音轨" in (r.error or ""), r.error)
    r = record("loudness_norm -16", M.loudness_norm(src, OUT / "norm.mp4", target=-16.0))
    check("归一 ok", r.ok, r.error)
    check("归一后复量到位（±3）",
          r.ok and r.meta.get("after_lufs") is not None and abs(float(r.meta["after_lufs"]) + 16.0) <= 3.0,
          r.meta.get("after_lufs"))
    r = record("strip_silence 带画面", M.strip_silence(silence, OUT / "nosilence_bad.mp4"))
    check("带画面直接剪 → 拒绝并解释音画会错位",
          (not r.ok) and "音画错位" in (r.error or ""), r.error)
    r = record("extract_audio", M.extract_audio(silence, OUT / "silence_audio.m4a"))
    check("抽音轨 ok", r.ok, r.error)
    check("抽出的是纯音频", r.ok and not r.meta.get("has_video") and r.meta.get("has_audio"))
    audible = r.output
    r = record("strip_silence 纯音频", M.strip_silence(audible, OUT / "nosilence.m4a"))
    check("纯音频剪静音 ok", r.ok, r.error)
    check("剪完比原来短 1s 以上",
          r.ok and float(r.meta.get("dur") or 0) < float(r.meta.get("before_dur") or 0) - 1.0,
          (r.meta.get("before_dur"), r.meta.get("dur")))

    print("⑥ caption：cues 走 build_ass，srt 走拷贝 + cwd")
    cues = [{"text": "第一句字幕", "start": 0.2, "end": 1.2},
            {"text": "第二句，用来验证换行与行首标点", "start": 1.3, "end": 2.8}]
    r = record("caption cues", M.caption_burn(src, cues, OUT / "cap_cues.mp4"))
    check("cues 烧字幕 ok", r.ok, r.error)
    check("产出时长不变（±0.2）", r.ok and abs(float(r.meta["dur"]) - 3.0) <= 0.2, r.meta.get("dur"))
    check("复用了 build_ass（subs 说明里有）", "build_ass" in (r.meta.get("subs") or ""), r.meta.get("subs"))
    check("字幕副本留在盘上", bool(r.meta.get("subs_used")) and Path(r.meta["subs_used"]).is_file())
    r = record("caption srt", M.caption_burn(src, srt, OUT / "cap_srt.mp4"))
    check("srt 烧字幕 ok", r.ok, r.error)
    check("srt 用的是 cwd 相对文件名（不含盘符）",
          r.ok and ":" not in (r.raw_cmd or "").split("subtitles=")[-1].split(":force")[0][:3],
          r.raw_cmd)
    r = record("caption 空 cues", M.caption_burn(src, [], OUT / "cap_empty.mp4"))
    check("空字幕 → fail 且说「空」", (not r.ok) and "空" in (r.error or ""), r.error)
    r = record("caption 无画面", M.caption_burn(audio_only, cues, OUT / "cap_audio.mp4"))
    check("没有画面 → fail 且说「画面」", (not r.ok) and "画面" in (r.error or ""), r.error)

    print("⑦ aspect / concat / check")
    r = record("fit_aspect 180x320", M.fit_aspect(src, 180, 320, OUT / "fit_180x320.mp4"))
    check("适配 ok", r.ok, r.error)
    check("出来正好 180x320",
          (r.meta["video"]["width"], r.meta["video"]["height"]) == (180, 320),
          r.meta.get("video"))
    r = record("fit_aspect 181x321（奇数）", M.fit_aspect(src, 181, 321, OUT / "fit_182x322.mp4"))
    check("奇数尺寸自动补到偶数", r.ok and (r.meta["video"]["width"], r.meta["video"]["height"]) == (182, 322),
          r.meta.get("video"))
    r = record("concat 同规格两段", M.concat([src, noaudio], OUT / "concat_ok.mp4"))
    check("同规格（都 320x240@30，但一段有声一段无声）→ 拒绝",
          not r.ok and "音轨" in (r.error or ""), r.error)
    same1 = M.cut(src, 0.0, 1.0, OUT / "same1.mp4")
    same2 = M.cut(src, 1.0, 2.0, OUT / "same2.mp4")
    check("先切出两条同规格片段", same1.ok and same2.ok, (same1.error, same2.error))
    r = record("concat 同规格", M.concat([same1.output, same2.output], OUT / "concat_2s.mp4"))
    check("拼接 ok", r.ok, r.error)
    check("总时长 ≈ 2s（±0.3）", r.ok and abs(float(r.meta["dur"]) - 2.0) <= 0.3, r.meta.get("dur"))
    r = record("concat 混合画幅", M.concat([same1.output, str(OUT / "fit_180x320.mp4")], OUT / "concat_bad.mp4"))
    check("画幅不一致 → 拒绝并点名", (not r.ok) and "规格不一致" in (r.error or ""), r.error)

    r = record("check 好片", M.check(src, want_dur=3.0, expect_audio=True))
    check("好片 ok 且 issues 为空", r.ok and r.meta.get("issues") == [], r.meta.get("issues"))
    r = record("check 时长不符", M.check(src, want_dur=10.0))
    check("时长不符 → fail 且给差值", (not r.ok) and "时长" in (r.error or ""), r.error)
    r = record("check 要求有声但静音", M.check(noaudio, expect_audio=True))
    check("要声没声 → fail", (not r.ok) and "没有音轨" in (r.error or ""), r.error)
    r = record("check 黑帧", M.check(black, black_check=True))
    check("黑帧占比高 → fail 且说「黑帧」", (not r.ok) and "黑帧" in (r.error or ""), r.error)
    r = record("check 0 字节", M.check(zero))
    check("0 字节 → fail 且说「空文件」", (not r.ok) and "空文件" in (r.error or ""), r.error)

    print("⑧ 汇总")
    total = round(sum(float(c["seconds"] or 0) for c in _cases), 2)
    # 真正跑命令的动作，成功时必须把命令行带回来（页面要能展开）
    need_cmd = {"cut", "caption_burn", "fit_aspect", "concat", "loudness_norm",
                "strip_silence", "extract_audio"}
    missing = [c["name"] for c in _cases
               if c["ok"] and c["action"] in need_cmd and not c["raw_cmd"]]
    check("会跑命令的动作都带回了 raw_cmd", not missing, missing)
    report = {
        "phase": "P30",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "checks": {"ok": _ok, "bad": len(_bad), "failed": _bad},
        "counts": {"cases": len(_cases), "ok": sum(1 for c in _cases if c["ok"]),
                   "fail": sum(1 for c in _cases if not c["ok"])},
        "seconds": total,
        "cases": _cases,
        "registry": M.describe(),
    }
    (OUT / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("  报告：%s（%d 次原语调用，命令合计 %.1fs）" % (OUT / "report.json", len(_cases), total))
    print("\nALL PASS (%d checks)" % _ok if not _bad else "\nFAILED %d / %d" % (len(_bad), _ok + len(_bad)))
    return 0 if not _bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
