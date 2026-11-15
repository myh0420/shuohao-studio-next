#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
finalize.py — 把静音短片拼成「有声成片」。

职责：
  1. 从 script.json 抽取每集对白/旁白（按集聚合），作为字幕 + 配音文本。
  2. 用可插拔 TTS 引擎把每行文本合成语音（edge-tts 免费免密钥默认 / 本机 8796 网关 gateway / none）。
     ⚠️ gateway 模式依赖独立的 TTS 网关（现 8796，tts/tts-gateway.py）提供 /v1/audio/speech；
     网关内部按自己的引擎链（bosonai→edge-tts→kokoro）取首个成功者，本项目只负责传
     input / voice / model / response_format；请求体的 model 不参与网关的引擎选择，
     各引擎还可能覆盖 model 或忽略 voice（bosonai 即两者都做）。
     合成前先 GET 探测一次：404 则明确告警并跳过整集配音；网络异常不妄判，保留逐行降级。
     ⚠️ Agnes（apihub）不提供 TTS 端点（2026-11-15 实测 GET /v1/audio/speech → 404
     Invalid URL），故不再是可选引擎；旧命令 --tts agnes 会明确告警并降级为仅字幕。
  3. 生成 ASS 字幕，并用 ffmpeg 烧录字幕 + 混流配音 → 输出 final/E0x_final.mp4。

降级策略（保证总能出"成片"）：
  - 无 TTS 引擎可用 → 仅烧录字幕（仍是有字幕的成片）。
  - 无对白文本（script.json 无 dialogue 字段）→ 直接透传静音视频。
  - 单集 ffmpeg 失败 → 记日志跳过该集，不影响其余集。

用法（由 server.py 的 ⑫ 步骤调用）：
  python finalize.py --board <board.json> --script <script.json> \
      --frames <run/frames> --out <run/final> --tts edge-tts \
      [--voice ...] [--tts-key ...] [--tts-model ...] [--gateway-base ...] \
      [--no-audio] [--sub-only]
"""
import argparse
import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile

LOG = []
# 由 main() 填充；配置页「模型选择 → TTS 模型」的 model_id 经 --tts-model 传进来。
ARGS = None


def log(msg):
    line = msg if isinstance(msg, str) else repr(msg)
    LOG.append(line)
    print(line, flush=True)


def _tmp_root():
    """临时目录重定向到仓库内 .tmp（E 盘），避免写 C 盘 AppData/Local/Temp。"""
    here = os.path.dirname(os.path.abspath(__file__))
    root = os.path.dirname(here)  # scripts/ -> 仓库根
    d = os.path.join(root, ".tmp")
    os.makedirs(d, exist_ok=True)
    return d


def ffprobe_duration(path):
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
            capture_output=True, text=True, timeout=60)
        return float(out.stdout.strip())
    except Exception as e:
        log("  ffprobe 取时长失败 %s: %s" % (path, e))
        return 0.0


def ass_time(sec):
    sec = max(0.0, float(sec))
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = sec % 60
    return "%d:%02d:%06.2f" % (h, m, s)


def esc_ass(text):
    t = str(text or "")
    t = t.replace("\\", "\\\\")
    t = t.replace("{", "\\{").replace("}", "\\}")
    t = t.replace(",", "，")  # ASS 以逗号分隔字段，避免破坏
    t = t.replace("\n", "\\N")
    return t


# ── 对白/旁白抽取（对 script.json 结构容忍）────────────────────────────
_DIALOGUE_KEYS = ("dialogue", "line", "text", "speech", "words", "narration", "content")
_SPEAKER_KEYS = ("speaker", "char", "character", "role", "who")


def _collect_cues_from_obj(obj, ep_hint=None):
    """递归收集对白文本，返回 [ {text, speaker} ... ]（保持出现顺序）。"""
    cues = []
    if isinstance(obj, dict):
        # 直接命中对白字段
        for dk in _DIALOGUE_KEYS:
            if dk in obj and isinstance(obj[dk], str) and obj[dk].strip():
                sp = ""
                for sk in _SPEAKER_KEYS:
                    if obj.get(sk):
                        sp = str(obj.get(sk))
                        break
                cues.append({"text": obj[dk].strip(), "speaker": sp})
        for v in obj.values():
            cues.extend(_collect_cues_from_obj(v, ep_hint))
    elif isinstance(obj, list):
        for v in obj:
            cues.extend(_collect_cues_from_obj(v, ep_hint))
    return cues


def extract_cues(script_path):
    """返回 { '1': [ {text, speaker}, ... ], '2': [...] } 按集号。"""
    by_ep = {}
    try:
        data = json.load(open(script_path, encoding="utf-8"))
    except Exception as e:
        log("读取 script.json 失败: %s" % e)
        return by_ep
    eps = data.get("episodes") if isinstance(data, dict) else None
    if not isinstance(eps, list):
        return by_ep
    for ep in eps:
        if not isinstance(ep, dict):
            continue
        epno = str(ep.get("ep") or ep.get("episode") or "?")
        cues = _collect_cues_from_obj(ep)
        if cues:
            by_ep[epno] = cues
    return by_ep


# ── TTS 引擎（各自可失败降级）────────────────────────────────────────
def _tts_edge(text, out_path, voice):
    import edge_tts  # 可能未安装 → ImportError 触发降级
    asyncio = __import__("asyncio")
    v = voice or "zh-CN-XiaoxiaoNeural"
    comm = edge_tts.Communicate(text, v)
    asyncio.get_event_loop().run_until_complete(comm.save(str(out_path)))
    return True


def _tts_http(text, out_path, url, api_key, voice):
    import urllib.request
    payload = json.dumps({"input": text, "voice": voice or "default",
                          "model": (getattr(ARGS, "tts_model", "") or "tts-1"),
                          "response_format": "mp3"}).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={
        "Content-Type": "application/json",
        "Authorization": "Bearer " + (api_key or ""),
    })
    with urllib.request.urlopen(req, timeout=60) as resp:
        audio = resp.read()
    if not audio:
        raise RuntimeError("TTS 返回空音频")
    open(out_path, "wb").write(audio)
    return True


_GATEWAY_TTS_CACHE = {}


def gateway_tts_supported(gateway_base=None):
    """TTS 网关（默认 8796，独立 TTS 网关）是否真的提供 /v1/audio/speech（一次 GET 探测 + 进程内缓存）。

    旧 free-llm-gateway 实测：do_POST 除 admin 路径外把**所有**路径都当 chat
    completions 处理，GET /v1/audio/speech 直接 404 not found，POST 过去则回
    「field messages is required」。旧版 --tts gateway 会对每行对白发一次注定
    失败的 POST，最后静默降级成无配音。这里在合成前先判定，404 就明确告警并
    跳过整集配音；网络异常时不擅自判定端点不存在，保留原来的逐行降级行为。
    """
    base = (gateway_base or os.environ.get("TTS_GATEWAY")
            or "http://127.0.0.1:8796").rstrip("/")
    if base in _GATEWAY_TTS_CACHE:
        return _GATEWAY_TTS_CACHE[base]
    import urllib.request
    import urllib.error
    ok = True
    try:
        req = urllib.request.Request(base + "/v1/audio/speech", method="GET")
        with urllib.request.urlopen(req, timeout=5) as resp:
            ok = getattr(resp, "status", 200) < 500
    except urllib.error.HTTPError as e:
        ok = e.code != 404
    except Exception:
        ok = True  # 网关暂时不可达 ≠ 端点不存在，交给 synth_line 原来的降级逻辑
    _GATEWAY_TTS_CACHE[base] = ok
    return ok


def synth_line(text, out_path, engine, voice, api_key, gateway_base):
    try:
        if engine == "edge-tts":
            return _tts_edge(text, out_path, voice)
        if engine in ("agnes",):
            # 历史遗留选项：Agnes 平台只有 chat/image/video，没有 /v1/audio/speech。
            # build_audio() 已在入口明确告警并整集跳过，这里不再对每行发注定 404 的 POST。
            return False
        if engine in ("gateway",):
            base = gateway_base or os.environ.get("TTS_GATEWAY", "http://127.0.0.1:8796")
            return _tts_http(text, out_path, base.rstrip("/") + "/v1/audio/speech",
                             api_key or "", voice)
        # none / 未知 → 不合成
        return False
    except Exception as e:
        log("  TTS 合成失败（%s）：%s" % (engine, e))
        return False


def build_audio(cues, engine, voice, api_key, gateway_base, tmp):
    """合成所有对白为音频片段，返回片段路径列表（失败项缺失）。"""
    if engine in (None, "none", "off"):
        return []
    if engine == "agnes":
        log("  [tts] Agnes 不提供 TTS 端点（2026-11-15 实测 GET /v1/audio/speech → 404 Invalid URL），"
            "--tts agnes 已停用；已跳过配音，请改用 --tts edge-tts（默认）或 --tts gateway（本机 8796）")
        return []
    if engine == "gateway" and not gateway_tts_supported(gateway_base):
        log("  [tts] 网关未提供 /v1/audio/speech（GET 404），--tts gateway 当前不可用；"
            "已跳过配音，请改用 --tts edge-tts（默认）或检查 8796 TTS 网关")
        return []
    clips = []
    for i, c in enumerate(cues):
        p = os.path.join(tmp, "tts_%03d.mp3" % i)
        ok = synth_line(c["text"], p, engine, voice, api_key, gateway_base)
        if ok and os.path.exists(p) and os.path.getsize(p) > 0:
            clips.append(p)
        else:
            log("  第 %d 行配音跳过：%s" % (i, c["text"][:20]))
    return clips


def concat_audio(clips, out_wav, target_dur):
    """把多段 mp3 拼成一条 wav，并裁剪/补静音到 target_dur 秒。"""
    if not clips:
        return False
    list_file = os.path.join(os.path.dirname(out_wav), "_ttslist.txt")
    with open(list_file, "w", encoding="utf-8") as f:
        for c in clips:
            f.write("file '%s'\n" % os.path.abspath(c).replace("\\", "/"))
    # 拼接 + 限速/补静音到目标时长
    cmd = [
        "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", list_file,
        "-af", "apad,atrim=0:%f" % target_dur, "-ar", "44100", "-ac", "1", out_wav
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    try:
        os.remove(list_file)
    except Exception:
        pass
    if r.returncode != 0:
        log("  音频拼接失败: " + (r.stderr or "")[-300:])
        return False
    return os.path.exists(out_wav) and os.path.getsize(out_wav) > 0


def build_ass(cues, duration):
    if not cues or duration <= 0:
        return None
    n = len(cues)
    slot = duration / n
    events = ["[Script Info]", "ScriptType: v4.00", "PlayResX: 1280", "PlayResY: 720",
              "", "[V4+ Styles]",
              "Format: Name, Fontname, Fontsize, PrimaryColour, Outline, Shadow, Bold, Alignment, MarginV",
              "Style: Default,Microsoft YaHei,36,&H00FFFFFF,&H00000000,&H00000000,0,2,40",
              "", "[Events]", "Format: Start, End, Text"]
    for i, c in enumerate(cues):
        start = i * slot
        end = (i + 1) * slot if i < n - 1 else duration
        prefix = ("【%s】" % c["speaker"]) if c.get("speaker") else ""
        events.append("Dialogue: %s,%s,%s" % (ass_time(start), ass_time(end),
                                               esc_ass(prefix + c["text"])))
    return "\n".join(events) + "\n"


def finalize_episode(ep_mp4, cues, out_path, engine, voice, api_key, gateway_base, tmp):
    dur = ffprobe_duration(ep_mp4)
    if dur <= 0:
        log("  跳过（无法获取时长）：%s" % ep_mp4)
        return False
    has_sub = bool(cues)
    sub_file = None
    if has_sub:
        ass = build_ass(cues, dur)
        if ass:
            sub_file = os.path.join(tmp, "sub.ass")
            open(sub_file, "w", encoding="utf-8").write(ass)
    audio_wav = os.path.join(tmp, "audio.wav")
    clips = build_audio(cues, engine, voice, api_key, gateway_base, tmp)
    has_audio = concat_audio(clips, audio_wav, dur) if (clips and not ARGS.no_audio) else False

    vf = []
    if sub_file:
        # 用相对路径（去掉 Windows 盘符冒号，避免 ffmpeg filtergraph 把冒号当成选项分隔符，
        # 否则绝对路径 E:/... 必现 original_size 解析错误）；跨盘时退化为绝对路径（单引号包裹）
        try:
            sub_path = os.path.relpath(sub_file, os.getcwd()).replace("\\", "/")
        except ValueError:
            sub_path = sub_file.replace("\\", "/").replace("'", "'\\''")
        vf.append("subtitles=filename='%s'" % sub_path)
    cmd = ["ffmpeg", "-y", "-i", str(ep_mp4)]
    if has_audio:
        cmd += ["-i", audio_wav]
    if vf:
        cmd += ["-vf", ",".join(vf)]
    cmd += ["-map", "0:v:0"]
    if has_audio:
        # 仅映射滤波后的音频 [a]，避免与原始 1:a:0 重复成两条音轨
        cmd += ["-filter_complex",
                "[1:a]apad,atrim=0:%f[a]" % dur, "-map", "[a]", "-c:a", "aac"]
    else:
        cmd += ["-c:a", "copy"]
    cmd += ["-c:v", "libx264", "-preset", "fast", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out_path)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if r.returncode != 0:
        log("  ffmpeg 合成失败 %s: %s" % (out_path, (r.stderr or "")[-300:]))
        return False
    log("  ✓ 成片：%s （字幕=%s 配音=%s 时长=%.1fs）" % (out_path, has_sub, has_audio, dur))
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--board", required=True)
    ap.add_argument("--script", required=True)
    ap.add_argument("--frames", required=True, help="frames 目录（内含 episodes/E0x.mp4）")
    ap.add_argument("--out", required=True, help="final 输出目录")
    ap.add_argument("--tts", default="edge-tts", help="edge-tts / gateway / none（agnes 已停用：无 TTS 端点）")
    ap.add_argument("--voice", default="")
    ap.add_argument("--tts-key", default="")
    ap.add_argument("--tts-model", default="", help="TTS 模型 ID（配置页 tts_profile 的 model_id；缺省 tts-1）")
    ap.add_argument("--gateway-base", default="")
    ap.add_argument("--no-audio", action="store_true", help="只烧字幕不出声")
    apargs = ap.parse_args()
    global ARGS
    ARGS = apargs

    frames_dir = apargs.frames
    out_dir = apargs.out
    os.makedirs(out_dir, exist_ok=True)
    eps_dir = os.path.join(frames_dir, "episodes")
    if not os.path.isdir(eps_dir):
        log("未找到合集视频目录：%s" % eps_dir)
        return 1

    cues_by_ep = extract_cues(apargs.script)
    log("从 script.json 抽取到对白集数：%d" % len(cues_by_ep))
    if apargs.tts != "none" and not apargs.no_audio:
        log("TTS 引擎：%s（模型 %s，不可用时自动降级为仅字幕）" % (apargs.tts, apargs.tts_model or "tts-1"))
    else:
        log("音频：关闭（仅字幕/透传）")

    ep_files = sorted(glob.glob(os.path.join(eps_dir, "E*.mp4")))
    if not ep_files:
        log("合集目录无 E*.mp4：%s" % eps_dir)
        return 1

    done = 0
    with tempfile.TemporaryDirectory(dir=_tmp_root()) as tmp:
        for ep_mp4 in ep_files:
            base = os.path.splitext(os.path.basename(ep_mp4))[0]  # E01
            epno = base.lstrip("E").split("-")[0]
            cues = cues_by_ep.get(epno) or cues_by_ep.get(str(int(epno))) or []
            out_mp4 = os.path.join(out_dir, base + "_final.mp4")
            log("── 处理 %s（对白 %d 行）" % (base, len(cues)))
            if finalize_episode(ep_mp4, cues, out_mp4, apargs.tts, apargs.voice,
                                apargs.tts_key, apargs.gateway_base, tmp):
                done += 1

    # 生成播放页
    items = sorted(glob.glob(os.path.join(out_dir, "*_final.mp4")))
    html = ["<html><head><meta charset='utf-8'><title>成片</title></head><body><h2>成片 final/</h2>"]
    for it in items:
        html.append("<p><a href='%s'>%s</a></p>" % (os.path.basename(it), os.path.basename(it)))
    html.append("</body></html>")
    open(os.path.join(out_dir, "episodes.html"), "w", encoding="utf-8").write("\n".join(html))

    log("完成：%d/%d 集合成为片，输出到 %s" % (done, len(ep_files), out_dir))
    # 写日志副本
    try:
        open(os.path.join(out_dir, "final.log"), "w", encoding="utf-8").write("\n".join(LOG))
    except Exception:
        pass
    return 0 if done else 2


if __name__ == "__main__":
    sys.exit(main())
