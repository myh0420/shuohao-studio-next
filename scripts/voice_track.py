#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T2 语音轨：把 narration.json 合成成句级时间轴 voice.json（+ 可选音频文件）。

P0 阶段行为：
  * --engine stub（默认）→ 只按字速估算时长，不发声、不联网，产出 voice.json；
  * --engine edge-tts    → 逐句真合成（需要安装 edge-tts）；未安装时**自动降级**为
    stub 并在 stderr 留一行告警，退出码仍为 0 —— 支路骨架不因缺依赖而断。
  * --engine none        → 不给时间轴，直接失败（由调用方决定是否降级）。

为什么单独成脚本而不是写进 webapp：
  1. 逐句合成是长静默操作（120 句 × 1.5s），放子进程才吃得到现有的取消/超时机制；
  2. 将来换 kokoro / 8796 网关只改这一个文件，不动支路代码。

用法：
  python voice_track.py --narration run/narration.json --out run/voice.json \
      --audio-dir run/voice --engine stub --cps 5.6
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.resolve()))
import talk_core  # noqa: E402


def _log(msg):
    sys.stderr.write("[voice] %s\n" % msg)
    sys.stderr.flush()


def _ffprobe_dur(path):
    exe = shutil.which("ffprobe") or "ffprobe"
    try:
        r = subprocess.run(
            [exe, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", str(path)],
            capture_output=True, text=True, timeout=30,
            encoding="utf-8", errors="replace")
        return float((r.stdout or "").strip() or 0.0)
    except Exception:
        return 0.0


def _ensure_edge_tts():
    """拿到 edge_tts 模块；拿不到就抛异常（由调用方降级）。

    为什么要这段：本项目在部分受控环境里被注入 `PYTHONNOUSERSITE=1`
    （例如豆包任务模式的 shell），解释器会**忽略用户级 site-packages**，
    而 edge_tts 恰恰装在那里（%APPDATA%\\Python\\Python313\\site-packages）。
    表现是"明明 pip show 装好了，import 却 ModuleNotFoundError"。
    这里显式把用户级目录补进 sys.path，只在缺包时生效，不动全局环境。
    """
    try:
        import edge_tts  # noqa: F401
        return edge_tts
    except Exception:
        pass
    try:
        import site
        for p in (site.getusersitepackages(),):
            if p and os.path.isdir(p) and p not in sys.path:
                sys.path.append(p)
    except Exception:
        pass
    import edge_tts  # noqa: F401  二次尝试，仍失败则向上抛
    return edge_tts


def _silence(mp3_path, dur):
    """生成一段与估算时长等长的静音 mp3，用来顶替合成失败的句子。

    为什么必须补静音而不是"跳过这一句"：整条音轨是按句级时间轴拼的，跳过一句
    会让后面的句子整体前移，画面时间轴不变 → 音画错位（实测把 4.31s 的第一句
    丢掉，字幕与语音就差了整整一句）。补同长静音则时间轴与画面严格对齐，
    代价只是这一句没声音，且 voice.json 里会标 silent 由 T2 报 warn。
    """
    dur = max(0.2, float(dur or 0.0))
    r = _run_ff(["-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono",
                 "-t", "%.3f" % dur, "-c:a", "libmp3lame", "-q:a", "9",
                 str(mp3_path)])
    return (r.returncode == 0 and Path(mp3_path).exists()
            and _ffprobe_dur(mp3_path) > 0.05)


# 音色别名（P27）：P26 冷跑实测踩到的真坑 —— 传“云健”给 edge-tts，
# 它不认中文名，每句都报 `Invalid voice '云健'.`，3 次重试后整条轨降级成静音，
# 前端却只看到一条绿色的“完成”。UI 下拉传的是 voice id 所以没露出来，
# 批量脚本/手填中文名就会静音出片。这里把常见中文名换成 id。
# P120：音色 id 有两种长法。常见的是三段 `zh-CN-YunxiNeural`；方言音色多一段
# 地域，形如 `zh-CN-liaoning-XiaobeiNeural`（东北官话小北）、`zh-CN-shaanxi-XiaoniNeural`。
# 老正则只认三段，于是"从下拉里选了小北"反而提交失败——下拉是向 edge-tts
# 实时要的，它给什么就该认什么。这里把地域段列为可选，其余保持严格：
# 语言段 2–3 字母、地区段 2–3 大写、可选地域段 2–10 小写、名字 2–30 位字母数字，末尾 Neural。
_VOICE_ID_RE = re.compile(
    r"^[a-z]{2,3}-[A-Z]{2,3}(?:-[a-z]{2,10})?-[A-Za-z0-9]{2,30}Neural$")
# 三段式（老写法）单独留一个判据：报错文案要能说清"你填的是哪种、少写了什么"。
_VOICE_ID_PLAIN_RE = re.compile(r"^[a-z]{2,3}-[A-Z]{2,3}-[A-Za-z0-9]{2,30}Neural$")
_VOICE_ID_REGION_RE = re.compile(
    r"^[a-z]{2,3}-[A-Z]{2,3}-([a-z]{2,10})-[A-Za-z0-9]{2,30}Neural$")
_VOICE_ALIASES = (
    ("云希", "zh-CN-YunxiNeural"),
    ("云健", "zh-CN-YunjianNeural"),
    ("晓晓", "zh-CN-XiaoxiaoNeural"),
    ("晓伊", "zh-CN-XiaoyiNeural"),
    ("云扬", "zh-CN-YunyangNeural"),
    ("云枫", "zh-CN-YunfengNeural"),
    # 方言音色（P120）：下拉里显示的是中文名，手填中文名时也得认
    ("小北", "zh-CN-liaoning-XiaobeiNeural"),
    ("晓妮", "zh-CN-shaanxi-XiaoniNeural"),
    ("云登", "zh-CN-henan-YundengNeural"),
    ("云翔", "zh-CN-shandong-YunxiangNeural"),
    ("云希-四川", "zh-CN-sichuan-YunxiNeural"),
)


def norm_voice(voice):
    """把“云健”这类中文名换成 edge-tts 的 voice id；认不出的原样返回。"""
    v = str(voice or "").strip()
    if not v:
        return "zh-CN-YunxiNeural"
    if _VOICE_ID_RE.match(v):
        return v
    # P120：别名按长度降序试，"云希-四川"不能先被"云希"截走
    for alias, vid in sorted(_VOICE_ALIASES, key=lambda kv: -len(kv[0])):
        if alias in v:
            return vid
    return v


def voice_ok(voice):
    """音色能不能被 edge-tts 认出来（纯形状判断，不联网）。"""
    v = norm_voice(voice)
    return bool(_VOICE_ID_RE.match(v)), v


def voice_why(voice):
    """形状不认时给一句能照着改的话；认得就返回空串。

    P120 现场：人从下拉里选了 `zh-CN-liaoning-XiaobeiNeural`，老判据只认三段，
    报「不是 voice id」——**下拉给的就是这个 id**。所以这里要分清"少写了段"
    还是"压根不像 id"，而不是一律说"不像"。
    """
    v = norm_voice(voice)
    if _VOICE_ID_RE.match(v):
        return ""
    if not v:
        return "音色是空的"
    if _VOICE_ID_REGION_RE.match(v):
        return ""      # 地域段写法本身没问题（正则已认，这里只是兜底）
    hint = "形如 zh-CN-YunxiNeural（三段）或 zh-CN-liaoning-XiaobeiNeural（带地域段）"
    # 「像 id 的前半段」才配说"你少了哪一段"；「张三的声音」这种要先说"这不像 id"
    looks_like_id = bool(re.match(r"^[a-z]{2,3}-[A-Z]{2,3}-", v))
    if not looks_like_id:
        return "音色 %r 不像 voice id：%s，从下拉里挑一个" % (v, hint)
    if "Neural" not in v:
        return "音色 %r 少了结尾的 Neural：%s" % (v, hint)
    if v.count("-") < 2:
        return "音色 %r 段数不够（要「语言-地区-名字Neural」）：%s" % (v, hint)
    return "音色 %r 不是 edge-tts 的 voice id：%s" % (v, hint)


def _synth_edge(text, out_path, voice, rate="+0%", pitch="+0Hz", tries=3):
    """单句合成。edge-tts 是异步库，这里每次一个事件循环（句数不多，够用）。

    重试为什么必须有：edge-tts 走微软的公共 WebSocket，偶发返回
    `NoAudioReceived: No audio was received`（同一句话隔几秒再合成又正常，
    实测稳定复现不了）。旧实现一次失败就放弃 → 该句被当成静音，音轨被截短，
    镜头表跟着塌成 0 秒镜。这里改成「换一条新连接重试」，仍失败才由上层补静音。
    """
    edge_tts = _ensure_edge_tts()

    async def _go():
        comm = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch)
        await comm.save(str(out_path))

    last = None
    for k in range(max(1, int(tries))):
        try:
            fp = Path(out_path)
            if fp.exists():
                try:
                    fp.unlink()
                except Exception:
                    pass
            asyncio.run(_go())
            dur = _ffprobe_dur(out_path) if out_path.exists() else 0.0
            if dur > 0.05:
                if k:
                    _log("第 %s 句第 %d 次重试成功" % (Path(out_path).stem, k + 1))
                return dur
            last = RuntimeError("空音频（0.0s）")
        except Exception as e:  # NoAudioReceived / 网络抖动 / 连接被掐
            last = e
        if k + 1 < tries:
            time.sleep(1.2 * (k + 1))
    raise last if last else RuntimeError("合成失败")


# 并发句数。edge-tts 每句是一次独立 WebSocket 往返，等待时间远大于本地开销：
# 13 句顺序跑实测 61s（整条 pil 流水线才 102s，T2 一个人吃掉六成）。
# 4 路并发把它压到 15–20s；再往上加容易被对端限流，收益也到顶了。
_TTS_WORKERS = 4


def _synth_parallel(rows, audio_dir, voice, rate):
    """全部句子并发合成，返回 {句号: {"dur", "file"} 或 {"err"}}。

    失败按句回传（不抛）：上层照旧给失败句补「等长静音占位」，时间轴不动。
    `TALK_TTS_WORKERS=1` 可退回顺序模式（对端限流时的逃生口）。
    """
    import concurrent.futures as _cf

    def one(row):
        fp = audio_dir / ("s%04d.mp3" % row["i"])
        try:
            return row["i"], {"dur": _synth_edge(row["text"], fp, voice, rate=rate),
                              "file": str(fp).replace("\\", "/")}
        except Exception as e:      # NoAudioReceived / 网络抖动 / 连接被掐
            return row["i"], {"err": e}

    try:
        workers = max(1, int(os.environ.get("TALK_TTS_WORKERS") or _TTS_WORKERS))
    except (TypeError, ValueError):
        workers = _TTS_WORKERS
    out = {}
    if workers <= 1 or len(rows) <= 1:
        for row in rows:
            i, r = one(row)
            out[i] = r
        return out
    with _cf.ThreadPoolExecutor(max_workers=min(workers, len(rows))) as ex:
        for i, r in ex.map(one, rows):
            out[i] = r
    return out


def _run_ff(args, timeout=120):
    exe = shutil.which("ffmpeg") or "ffmpeg"
    return subprocess.run([exe, "-y", "-hide_banner", "-loglevel", "error"] + args,
                          capture_output=True, text=True, timeout=timeout,
                          encoding="utf-8", errors="replace")


def _concat_full(rows, gap, out_path):
    """把逐句 mp3 拼成整条音轨（句间插 gap 秒静音）。

    为什么要转 wav 再拼：mp3 与 anullsrc 的编码参数不同，concat 解复用器要求
    同一套参数；统一转 44.1k/立体声/pcm_s16le 后拼接最稳，也不引入额外依赖。
    返回 (路径, 实测时长)；任何一步失败返回 (None, 0)。
    """
    files = [r for r in rows if r.get("file") and Path(r["file"]).exists()]
    if not files:
        return None, 0.0
    tmp = Path(out_path).parent / "_concat"
    tmp.mkdir(parents=True, exist_ok=True)
    gap_wav = tmp / "gap.wav"
    try:
        _run_ff(["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
                 "-t", "%.3f" % max(0.0, float(gap or 0.0)),
                 "-c:a", "pcm_s16le", str(gap_wav)])
        wavs = []
        for r in files:
            w = tmp / ("w%04d.wav" % int(r["i"]))
            _run_ff(["-i", str(r["file"]), "-ar", "44100", "-ac", "2",
                     "-c:a", "pcm_s16le", str(w)])
            wavs.append(w)
        lst = tmp / "concat.txt"
        lines = []
        for k, w in enumerate(wavs):
            if k:
                lines.append("file '%s'" % str(gap_wav).replace("\\", "/"))
            lines.append("file '%s'" % str(w).replace("\\", "/"))
        lst.write_text("\n".join(lines) + "\n", encoding="utf-8")
        _run_ff(["-f", "concat", "-safe", "0", "-i", str(lst),
                 "-c:a", "aac", "-b:a", "160k", "-ar", "44100", str(out_path)])
        return (str(out_path).replace("\\", "/"), _ffprobe_dur(out_path))
    except Exception as e:
        _log("整条音轨拼接失败（%s），成片将回落为静音轨" % e)
        return None, 0.0
    finally:
        try:
            shutil.rmtree(tmp, ignore_errors=True)
        except Exception:
            pass


def build(narration, out_json, audio_dir, engine, voice, rate, cps, gap):
    sents = [s.get("text", "") for s in (narration.get("sentences") or [])]
    if not sents:
        raise SystemExit("[voice] narration.json 没有句子，T2 中止")

    voice = norm_voice(voice)   # “云健”→zh-CN-YunjianNeural（P27）

    # 先按估算铺一版时间轴（也是 edge-tts 失败时的兜底结果）
    est = talk_core.estimate_voice(sents, voice=voice, cps=cps, gap=gap, engine="stub-estimate")
    rows = est["sentences"]

    if engine == "edge-tts":
        try:
            _ensure_edge_tts()
        except Exception as e:
            _log("edge-tts 不可用（%s: %s），已降级为 stub 估算轨"
                 % (type(e).__name__, e))
            engine = "stub"
        if engine == "edge-tts":
            audio_dir = Path(audio_dir)
            audio_dir.mkdir(parents=True, exist_ok=True)
            # 先把所有句子并发合成（网络等待重叠起来），再按句序排时间轴：
            # 时间轴必须顺序累加，合成可以并行，两件事分开。
            got = _synth_parallel(rows, audio_dir, voice, rate)
            cursor = 0.0
            ok = 0
            for row in rows:
                fp = audio_dir / ("s%04d.mp3" % row["i"])
                try:
                    _r = got.get(row["i"]) or {}
                    if _r.get("err"):
                        raise _r["err"]
                    dur = float(_r.get("dur") or 0.0)
                    if dur <= 0.05:
                        raise RuntimeError("空音频")
                    row["file"] = _r.get("file") or str(fp).replace("\\", "/")
                    row["dur"] = round(dur, 3)
                    row["start"] = round(cursor, 3)
                    row["end"] = round(cursor + dur, 3)
                    row["gap_before"] = round(gap, 3) if row["i"] > 1 else 0.0
                    cursor = row["end"] + (gap if row["i"] < len(rows) else 0.0)
                    ok += 1
                except Exception as e:
                    _log("第 %d 句合成失败（%s），补等长静音占位（保住时间轴）"
                         % (row["i"], e))
                    # 占位时长取"这一句本来的估算时长"，但起止必须按**当前游标**
                    # 重算：失败句如果沿用估算表里的 start/end，前面的句子一旦
                    # 实际时长与估算不同，游标就会跟时间轴脱钩（实测差 1.54s，
                    # 拼接后音画整体错位）。
                    ph = float(row.get("dur") or (row["end"] - row["start"]) or 0.8)
                    dur = ph
                    if _silence(fp, ph):
                        row["file"] = str(fp).replace("\\", "/")
                        dur = _ffprobe_dur(fp) or ph
                    else:
                        _log("第 %d 句静音占位也失败，该句将不出声" % row["i"])
                    row["dur"] = round(dur, 3)
                    row["start"] = round(cursor, 3)
                    row["end"] = round(cursor + dur, 3)
                    row["silent"] = True
                    cursor = row["end"] + (gap if row["i"] < len(rows) else 0.0)
            _log("edge-tts 完成 %d/%d 句" % (ok, len(rows)))
            if ok == 0:
                _log("全部失败，整体降级为 stub")
                engine = "stub"
                rows = est["sentences"]

    est.update({
        "version": talk_core.VERSION,
        "engine": engine if engine != "edge-tts" else "edge-tts",
        "voice": voice,
        "rate": rate,
        "cps": cps,
        "gap": gap,
        "sentences": rows,
        "total_sec": round(float(rows[-1]["end"]), 3) if rows else 0.0,
        "silent_count": sum(1 for r in rows if r.get("silent")),
    })

    # 真合成时再拼一条完整音轨：成片的音频主轴就是它，T5 直接混流，不再造静音
    if engine == "edge-tts":
        full_path = Path(out_json).parent / "voice" / "full.m4a"
        full_path.parent.mkdir(parents=True, exist_ok=True)
        full, fdur = _concat_full(rows, gap, full_path)
        if full and fdur > 0.2:
            est["full"] = full
            est["full_dur"] = round(fdur, 3)
            # 以实拼音轨时长为权威值：镜头表按它收口，音画才不会差几十毫秒
            est["total_sec"] = round(fdur, 3)
            drift = fdur - float(rows[-1]["end"])
            est["concat_drift"] = round(drift, 3)
            if abs(drift) > 0.25:
                _log("拼接时长与句级时间轴差 %.2fs（已按实拼值收口）" % drift)
        else:
            _log("未生成整条音轨，成片将回落为静音轨")

    out_json = Path(out_json)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(est, ensure_ascii=False, indent=1), encoding="utf-8")
    return est


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--narration", required=True)
    ap.add_argument("--out", required=True, help="voice.json 输出路径")
    ap.add_argument("--audio-dir", default="")
    ap.add_argument("--engine", default="stub", choices=["stub", "edge-tts", "none"])
    ap.add_argument("--voice", default="zh-CN-YunxiNeural")
    ap.add_argument("--rate", default="+0%")
    ap.add_argument("--cps", type=float, default=5.6, help="字/秒，缺省 5.6")
    ap.add_argument("--gap", type=float, default=0.18, help="句间停顿秒")
    a = ap.parse_args(argv)

    if a.engine == "none":
        raise SystemExit("[voice] engine=none：本任务不需要语音轨，T2 应被上游跳过")

    narration = json.loads(Path(a.narration).read_text(encoding="utf-8"))
    audio_dir = a.audio_dir or str(Path(a.out).parent / "voice")
    res = build(narration, a.out, audio_dir, a.engine, a.voice, a.rate, a.cps, a.gap)
    print(json.dumps({
        "engine": res["engine"],
        "sentences": len(res["sentences"]),
        "total_sec": res["total_sec"],
        "silent_count": res.get("silent_count", 0),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
