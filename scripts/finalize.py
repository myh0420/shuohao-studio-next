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
  3. 生成 ASS 字幕，并用 ffmpeg 烧录字幕 + 混流配音 → 输出 final/E0x_final.mp4，
     并按国标 GB 45438-2025 在成片元数据里写一份 AIGC 隐式标识（--no-aigc-label 可关）。

降级策略（保证总能出"成片"）：
  - 无 TTS 引擎可用 → 仅烧录字幕（仍是有字幕的成片）。
  - 无对白文本（script.json 无 dialogue 字段）→ 直接透传静音视频。
  - 单集 ffmpeg 失败 → 记日志跳过该集，不影响其余集。

用法（由 server.py 的 ⑫ 步骤调用）：
  python finalize.py --board <board.json> --script <script.json> \
      --frames <run/frames> --out <run/final> --tts edge-tts \
      [--voice ...] [--tts-key ...] [--tts-model ...] [--gateway-base ...] \
      [--no-audio] [--no-aigc-label] [--aigc-producer ...] [--lipsync none|musetalk]
"""
import argparse
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

LOG = []
# 由 main() 填充；配置页「模型选择 → TTS 模型」的 model_id 经 --tts-model 传进来。
ARGS = None

# ── 本地口型（MuseTalk）────────────────────────────────────────────
# 默认关闭；--lipsync musetalk 才启用。路径可用环境变量覆盖，不写死到业务代码里。
# 默认值按「同级目录布局」推导：本文件在 <项目根>\scripts\，上一级是放兄弟工具的目录。
_AI_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_MUSETALK_ROOT = os.environ.get("MUSETALK_ROOT", os.path.join(_AI_ROOT, "MuseTalk"))
_MUSETALK_PYTHON = os.environ.get(
    "MUSETALK_PYTHON", os.path.join(_AI_ROOT, "lipsync-env", "python.exe"))

# ── AIGC 隐式标识（P0-4）───────────────────────────────────────────
# 依据《人工智能生成合成内容标识办法》第五条 + GB 45438-2025 附录 E：
#   在成片文件元数据里写一份隐式标识，含「生成属性 / 服务提供者 / 内容编号」等要素。
#   附录 E 格式：{"AIGC": {"Label": "1", "ContentProducer": ..., "ProduceID": ...,
#                          "ReservedCode1": ..., "ContentPropagator": ...,
#                          "PropagateID": ..., "ReservedCode2": ...}}
#   Label="1" = 属于生成合成内容；首次写入时传播者=生产者、传播编号=内容编号。
# 只写一份（国标 6.1c）：MP4 容器里同时写标准 comment 字段 + AIGC 自定义键，
# 两者值相同、语义上是同一条标识，便于任何扫描器读到（comment 无需特殊开关，
# AIGC 自定义键需 movflags +use_metadata_tags）。
# 本工具是本地单机使用，无对外服务编码：producer 用可配置名称，默认 "shuohao-studio"；
# ProduceID 由 run 目录 + 集名派生稳定 UUID，保证同一内容重导编号不变、可追溯。
_AIGC_PRODUCER_DEFAULT = "shuohao-studio"
_AIGC_NAMESPACE = uuid.UUID("6ba7b810-9dad-11d1-80b4-00c04fd430c8")  # 固定命名空间，编号稳定


def aigc_label(producer, content_id):
    """返回国标附录 E 的隐式标识 dict（仅生成，不落盘）。"""
    p = str(producer or _AIGC_PRODUCER_DEFAULT)
    cid = str(content_id or "")
    return {"AIGC": {
        "Label": "1",                       # 1=属于生成合成内容
        "ContentProducer": p,               # 生成合成服务提供者名称或编码
        "ProduceID": cid,                   # 服务提供者对该内容的唯一编号
        "ReservedCode1": "",                # 预留字段 1
        "ContentPropagator": p,             # 首次写入：传播者 = 生产者
        "PropagateID": cid,                 # 首次写入：传播编号 = 内容编号
        "ReservedCode2": "",                # 预留字段 2
    }}


def aigc_content_id(out_path):
    """由输出文件名（含 run 标识）派生稳定内容编号（UUID5）。"""
    seed = os.path.abspath(str(out_path)).replace("\\", "/")
    return str(uuid.uuid5(_AIGC_NAMESPACE, seed))


def aigc_metadata_args(label):
    """把隐式标识转成 ffmpeg -metadata 参数；MP4 自定义键需 use_metadata_tags。"""
    val = json.dumps(label, ensure_ascii=False, separators=(",", ":"))
    # comment：标准标签，任何 MP4 解析器可见（值里含 AIGC 关键词即可满足合规）。
    # AIGC：自定义键，需 +use_metadata_tags；由 finalize_episode 合并进 movflags。
    return ["-metadata", "comment=" + val, "-metadata", "AIGC=" + val]


def log(msg):
    line = msg if isinstance(msg, str) else repr(msg)
    LOG.append(line)
    print(line, flush=True)


def _tmp_root():
    """临时目录重定向到仓库内 .tmp，避免写系统临时目录。"""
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


def ffprobe_size(path):
    """取视频宽高（用于字幕画布）。取不到就返回 (0, 0)，调用侧退回 16:9 口径。"""
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height",
             "-of", "csv=p=0:s=x", str(path)],
            capture_output=True, text=True, timeout=60)
        w, h = (out.stdout or "").strip().splitlines()[0].split("x")[:2]
        return int(w), int(h)
    except Exception as e:
        log("  ffprobe 取分辨率失败 %s: %s" % (path, e))
        return 0, 0


def ass_time(sec):
    # ASS 时间是 H:MM:SS.cc（两位百分秒）。旧写法 "%06.2f" 会输出 004.00，
    # libass 对三位秒数容错但不同版本行为不一致，这里按总百分秒归一化。
    cs = max(0, int(round(float(sec) * 100)))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return "%d:%02d:%02d.%02d" % (h, m, s, cs)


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

# 角色音色：Kokoro-82M v1.1-zh 的 zf_（女）/ zm_（男）音色。
# 为什么不用 8796 网关：网关引擎链首选 bosonai，而 bosonai 配置了 omit_voice=true，
# 同一集所有台词会被同一个音色念完，voice 参数实际无效。Kokoro 按请求收 voice，
# 且本机 8880 就有 103 个中文音色，适合按角色区分。
_KOKORO_VOICES = {
    "C01": "zm_009",  # 陆沉：中低音、克制
    "C02": "zf_002",  # 苏晓：清亮、偏快
    "C03": "zm_030",  # 陈敬山：低、慢
    "C04": "zm_014",  # 赵凯：中音、嗓门大
    "C05": "zf_005",  # 林玥：轻、急
    "C06": "zm_020",  # 周成：沙哑、疲惫
    "C07": "zm_034",  # 老吴：低、老派
    "C08": "zf_017",  # 沈玉：清薄、微哑
    "C09": "zm_012",  # 执勤警员：平直、中性
}
_KOKORO_FEMALE = ["zf_001", "zf_003", "zf_006", "zf_017", "zf_023", "zf_032"]
_KOKORO_MALE = ["zm_009", "zm_010", "zm_013", "zm_020", "zm_030", "zm_034"]
_KOKORO_DEFAULT = "zf_001"

# Edge-TTS 中文音色：清晰度明显高于 Kokoro 中文小模型，作为默认引擎。
# 线上实际只有 8 个 zh-CN 音色（2 方言 + 1 童声 + 5 常规），不够 9+ 角色各一个；
# 固定表尽量让主要角色音色不重复，配角再靠音高/语速偏移区分。
# 2026-12-14 实测 list_voices：XiaochenNeural 已下线，勿加回（会 1007）。
_EDGE_VOICES = {
    "C01": "zh-CN-YunxiNeural",
    "C02": "zh-CN-XiaoxiaoNeural",
    "C03": "zh-CN-YunjianNeural",
    "C04": "zh-CN-YunyangNeural",
    "C05": "zh-CN-XiaoyiNeural",
    "C06": "zh-CN-liaoning-XiaobeiNeural",  # 东北女声，配硬朗/爽快配角
    "C07": "zh-CN-YunxiaNeural",            # 童声，配少年/年轻配角
    "C08": "zh-CN-XiaoxiaoNeural",
    "C09": "zh-CN-shaanxi-XiaoniNeural",    # 陕西方言，配年长/接地气配角
}
# 扩充池：常规 5 + 方言 2 + 童声 1 = 线上全部 8 个 zh-CN 音色。
# 方言/童声放到池尾，未知角色优先拿常规音色，避免主角一开口就是方言。
_EDGE_FEMALE = ["zh-CN-XiaoxiaoNeural", "zh-CN-XiaoyiNeural",
                "zh-CN-liaoning-XiaobeiNeural", "zh-CN-shaanxi-XiaoniNeural",
                "zh-CN-YunxiaNeural"]
_EDGE_MALE = ["zh-CN-YunxiNeural", "zh-CN-YunjianNeural", "zh-CN-YunyangNeural"]
_EDGE_DEFAULT = "zh-CN-XiaoxiaoNeural"
# 同音色配角用轻微音高偏移区分（方言/童声本身辨识度高，偏移 0）。
_EDGE_PITCH = {
    "C01": "+0Hz",
    "C02": "+0Hz",
    "C03": "-8Hz",
    "C04": "+0Hz",
    "C05": "+8Hz",
    "C06": "+0Hz",
    "C07": "+0Hz",
    "C08": "+22Hz",   # 与 C02 同音色，靠音高拉开
    "C09": "+0Hz",
}
_EDGE_VOICE_CACHE = {}
# 每个角色的基础语速：主角别太播音腔，老人放慢，年轻配角略快。
_EDGE_RATE = {
    "C01": "+4%", "C02": "+6%", "C03": "-2%", "C04": "+5%", "C05": "+7%",
    "C06": "+7%", "C07": "-4%", "C08": "+8%", "C09": "+4%",
}


def _pct_value(v):
    try:
        return int(str(v or "0").replace("%", "").replace("+", ""))
    except Exception:
        return 0


def _line_rate(text, base_rate):
    """按句尾/停顿给单句加一点语速变化，避免整集一个匀速播音腔。"""
    n = _pct_value(base_rate)
    t = str(text or "")
    if t.rstrip().endswith(("？", "?")):
        n += 4
    elif t.rstrip().endswith(("！", "!")):
        n += 6
    if "……" in t or "..." in t:
        n -= 6
    if t.count("，") + t.count(",") >= 2:
        n -= 2
    if len(t) >= 28:
        n -= 3
    n = max(-12, min(12, n))
    return "%+d%%" % n


def _shift_pitch(pitch, delta):
    try:
        n = int(str(pitch or "+0Hz").replace("Hz", "").replace("+", ""))
    except Exception:
        n = 0
    return "%+dHz" % max(-30, min(40, n + delta))


def _line_pitch(text, base_pitch):
    """问句略上扬、感叹句略抬、省略号略压，给 TTS 一点“说话”的起伏。"""
    t = str(text or "").rstrip()
    d = 4 if t.endswith(("？", "?")) else (2 if t.endswith(("！", "!")) else 0)
    if "……" in t or "..." in t:
        d -= 3
    return _shift_pitch(base_pitch, d)


def split_tts_clauses(text, max_chars=18):
    """把一句长台词按标点切成短句，交给 TTS 逐段读。

    Edge/Kokoro 一次吞一整句时会自己“匀速念完”，标点停顿很短；切成 6–18 字的
    短语再拼接，能在逗号/分号处得到真实停顿，听感更接近对话而不是播音。
    不切人名、不切省略号；切完仍然太长的片段按 max_chars 硬切，避免一口气读 30 字。
    """
    t = re.sub(r"\s+", "", str(text or "").strip())
    if not t:
        return []
    raw = re.split(r"(?<=[，,、；;：:])", t)
    parts = []
    for seg in raw:
        seg = seg.strip()
        if not seg:
            continue
        # 太短的片段并到上一段，避免“嗯，/好。”这种碎片化
        if parts and len(seg) < 5 and len(parts[-1]) + len(seg) <= max_chars:
            parts[-1] += seg
            continue
        while len(seg) > max_chars:
            cut = max(seg.rfind(p, 0, max_chars) for p in "，,、；;：:")
            if cut < 6:
                cut = max_chars - 1
            parts.append(seg[:cut + 1])
            seg = seg[cut + 1:]
        if seg:
            parts.append(seg)
    return parts or [t]


def _concat_clause_audio(paths, out_path, gap=0.18):
    """把逐段合成的 mp3 用短静音拼回一条，保留每段尾音。"""
    if not paths:
        return False
    if len(paths) == 1:
        shutil.copyfile(paths[0], out_path)
        return True
    cmd = ["ffmpeg", "-y"]
    for p in paths:
        cmd += ["-i", p]
    fs = []
    for i in range(len(paths)):
        fs.append("[%d:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=mono,"
                  "apad=pad_dur=%.2f[a%d]" % (i, gap, i))
    fs.append("".join("[a%d]" % i for i in range(len(paths))) +
              "concat=n=%d:v=0:a=1[out]" % len(paths))
    cmd += ["-filter_complex", ";".join(fs), "-map", "[out]",
            "-c:a", "libmp3lame", "-q:a", "4", out_path]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        log("  断句拼接失败，回退整句：%s" % (r.stderr or "")[-200:])
        return False
    return os.path.exists(out_path) and os.path.getsize(out_path) > 0


def synth_cue(text, out_path, engine, voice, api_key, gateway_base, pitch="", rate="", volume=""):
    """按短句合成后拼回一句；失败回退整句，保证不会因为断句把台词弄丢。"""
    if engine != "edge-tts":
        return synth_line(text, out_path, engine, voice, api_key, gateway_base, pitch, rate, volume)
    parts = split_tts_clauses(text)
    if len(parts) <= 1:
        return synth_line(text, out_path, engine, voice, api_key, gateway_base, pitch, rate, volume)
    tmp_parts = []
    for j, part in enumerate(parts):
        p = out_path + ".p%02d.mp3" % j
        ok = synth_line(part, p, engine, voice, api_key, gateway_base, pitch, rate, volume)
        if not ok or not os.path.exists(p) or os.path.getsize(p) <= 0:
            for q in tmp_parts:
                try:
                    os.remove(q)
                except OSError:
                    pass
            return synth_line(text, out_path, engine, voice, api_key, gateway_base, pitch, rate, volume)
        tmp_parts.append(p)
    ok = _concat_clause_audio(tmp_parts, out_path)
    for q in tmp_parts:
        try:
            os.remove(q)
        except OSError:
            pass
    if not ok:
        return synth_line(text, out_path, engine, voice, api_key, gateway_base, pitch, rate, volume)
    return True
_DEFAULT_TTS_BASE = "http://127.0.0.1:8880"


def _edge_voice_set():
    """Edge 云端当前真实可用的 zh-CN 音色集合；取不到就返回 None（不阻断合成）。

    2026-12-09 实测：`zh-CN-XiaochenNeural` 已不在 list_voices 里，强行合成会
    1007「connection closed before sending any audio」。所以角色表里的音色必须先
    和线上清单核对，缺失的按性别回落到默认音色，不能等到整集合成时才逐行静音。
    """
    if "zh" in _EDGE_VOICE_CACHE:
        return _EDGE_VOICE_CACHE["zh"]
    names = None
    try:
        import asyncio
        import edge_tts
        vs = asyncio.run(edge_tts.list_voices())
        names = {v.get("ShortName") for v in vs
                 if str(v.get("Locale") or "").lower().startswith("zh-cn")}
        if not names:
            names = None
    except Exception as e:
        log("  [tts] 读取 Edge 音色清单失败（不阻断合成）：%s" % e)
    _EDGE_VOICE_CACHE["zh"] = names
    return names


def _explicit_voice(c, use_edge):
    """读 cast.json 里用户显式指定的 TTS 音色（优先级高于内置固定表）。

    支持三种写法（都可选，命中任一即用）：
      - 角色顶层 ttsVoice / tts_voice：字符串，直接作为当前引擎音色 id；
      - voice.ttsVoice / voice.tts_voice：同上；
      - voice.edge / voice.kokoro：按引擎分开指定，避免给 Edge 传 zm_009 这类错音色。

    这样用户想给某角色固定一个独特音色，不必改代码里的固定表，改 cast.json 即可。
    """
    keys = ("edge",) if use_edge else ("kokoro",)
    voice_obj = c.get("voice") if isinstance(c.get("voice"), dict) else {}
    for k in keys:
        v = voice_obj.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    for src in (c, voice_obj):
        for k in ("ttsVoice", "tts_voice"):
            v = src.get(k)
            if isinstance(v, str) and v.strip():
                return v.strip()
    return ""


def load_cast_voices(cast_path, engine="kokoro"):
    """从 cast.json 建立「角色 id → 音色/姓名」映射。

    没有 cast.json（老 run / 手写任务）时返回空映射，调用方回落到 --voice。
    音色优先级：cast.json 显式指定（ttsVoice / voice.edge|kokoro） > 内置固定表
    > 按性别轮流取池。engine 决定用 Edge 还是 Kokoro 音色表，不能把 zm_009 传给 Edge。
    """
    mapping = {}
    if not cast_path or not os.path.isfile(cast_path):
        return mapping
    use_edge = str(engine or "").lower().startswith("edge")
    fixed = _EDGE_VOICES if use_edge else _KOKORO_VOICES
    female_pool = _EDGE_FEMALE if use_edge else _KOKORO_FEMALE
    male_pool = _EDGE_MALE if use_edge else _KOKORO_MALE
    try:
        data = json.load(open(cast_path, encoding="utf-8"))
    except Exception as e:
        log("读取 cast.json 失败，角色音色回落单音色: %s" % e)
        return mapping
    chars = data.get("characters") if isinstance(data, dict) else None
    if not isinstance(chars, list):
        return mapping
    fi = mi = 0
    for c in chars:
        if not isinstance(c, dict):
            continue
        cid = str(c.get("id") or "").strip()
        if not cid:
            continue
        persona = c.get("persona") if isinstance(c.get("persona"), dict) else {}
        gender = str(persona.get("gender") or "").lower()
        explicit = _explicit_voice(c, use_edge)
        if explicit:
            voice = explicit
        elif cid in fixed:
            voice = fixed[cid]
        elif gender in ("female", "f", "女"):
            voice = female_pool[fi % len(female_pool)]
            fi += 1
        else:
            voice = male_pool[mi % len(male_pool)]
            mi += 1
        if use_edge:
            valid = _edge_voice_set()
            if valid and voice not in valid:
                fallback = _EDGE_DEFAULT if gender in ("female", "f", "女") else "zh-CN-YunxiNeural"
                log("  [tts] %s 的音色 %s 当前不可用，回落 %s" % (cid, voice, fallback))
                voice = fallback
        mapping[cid] = {"name": str(c.get("name") or cid), "voice": voice,
                        "gender": gender, "importance": str(c.get("importance") or ""),
                        "pitch": (_EDGE_PITCH.get(cid, "+0Hz") if use_edge else ""),
                        "rate": (_EDGE_RATE.get(cid, "+0%") if use_edge else "")}
    return mapping


def _dialogue_tags(segment):
    """取一个分镜段里按顺序出现的 <d>…</d> 台词标签。"""
    text = str((segment or {}).get("h3Prompt") or "")
    return re.findall(r"<d>\s*(?:\[[^\]]*\]\s*)?(.*?)</d>", text, re.S)


def frame_segment_durations(frames_dir, base):
    """按实际落盘的 E01-01.mp4… 顺序量每个分镜段的真实时长。

    board.json 的 cuts[].seconds 是理论值，实际生成的视频段常多 0.3~0.5 秒；
    整集按理论值缩放会让中后段台词整体漂移，听起来就是「声音比画面慢半拍」。
    这里优先用真实分段时长，取不到再退回 board。
    """
    paths = sorted(glob.glob(os.path.join(frames_dir, base + "-*.mp4")))
    if not paths:
        return []
    durs = [ffprobe_duration(p) for p in paths]
    if not durs or any(d <= 0 for d in durs):
        return []
    return durs


def attach_timings(cues, board_ep, duration, seg_durations=None):
    """把台词按分镜段里的 <d> 标签顺序落到时间轴。

    分镜段是「这段画面 + 这段台词」的最小单位，段内有多条台词就均分段时长。
    这样配音从对应镜头开始，而不是从 0 秒把所有台词连续念完；口型仍不是逐帧
    forced alignment，但不会出现「人物还没开口，声音已经念到下一场」。
    标签数量与 cues 不一致时退回全集均分，保证不因分镜缺失丢台词。
    """
    if not cues:
        return cues
    segs = (board_ep or {}).get("segments") if isinstance(board_ep, dict) else None
    if not isinstance(segs, list) or not segs:
        return _even_timings(cues, duration)
    starts = []
    cursor = 0.0
    total = 0.0
    for idx, seg in enumerate(segs):
        cuts = seg.get("cuts") if isinstance(seg, dict) else None
        try:
            seg_dur = sum(float(c.get("seconds") or 0) for c in (cuts or []))
        except Exception:
            seg_dur = 0.0
        if seg_durations and idx < len(seg_durations):
            seg_dur = float(seg_durations[idx])
        if seg_dur <= 0:
            seg_dur = 0.0
        tags = _dialogue_tags(seg)
        if tags:
            # 段内多句按字数比例分配起点，不再平分：一句 4 字「嗯？我知道」
            # 和一句 30 字长台词占同样时长，会让短句声音等半天、长句被 atempo
            # 逼到 1.4x。字数与配音时长近似成正比（charsPerSecond 口径），
            # 分配后 plan_clip_timings 再按真实 TTS 时长微调 end。
            weights = [max(1, len(re.sub(r"\s+", "", str(t)))) for t in tags]
            wsum = float(sum(weights)) or 1.0
            acc = 0.0
            for j in range(len(tags)):
                starts.append(cursor + seg_dur * acc / wsum)
                acc += weights[j]
        cursor += seg_dur
        total += seg_dur
    if len(starts) != len(cues) or total <= 0:
        return _even_timings(cues, duration)
    scale = (float(duration) / total) if duration > 0 else 1.0
    for i, c in enumerate(cues):
        c["start"] = max(0.0, min(float(duration or 0), starts[i] * scale))
        nxt = starts[i + 1] * scale if i + 1 < len(starts) else float(duration or 0)
        c["end"] = max(c["start"] + 0.2, nxt)
    return cues


def _even_timings(cues, duration):
    n = len(cues)
    slot = float(duration or 0) / n if n else 0
    for i, c in enumerate(cues):
        c["start"] = i * slot
        c["end"] = (i + 1) * slot if i < n - 1 else float(duration or 0)
    return cues


def ffprobe_has_audio(path):
    """成品是否真有 audio 流；探测失败按 False（调用方已另有 probe_ok 口径）。"""
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "a:0",
             "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, timeout=20)
        return r.returncode == 0 and "audio" in (r.stdout or "").lower()
    except Exception:
        return False


def resolve_lipsync(pref, audio_src, has_ours_audio):
    """是否跑本地口型（MuseTalk）。返回 (要不要跑, 不跑的理由)。

    口径（2026-12-17 定）：⑨ 模型直出的视频自带人声，口型是模型自己画出来的，
    这时再套 MuseTalk 只会把已经对好的嘴形重新掰一遍，纯属负收益。所以：
      - 沿用原声（audio_src=model）→ 一律不跑，理由写清楚；
      - 只有「合集没音轨、被迫用 TTS 重配」这种口型必然对不上的情况 → auto 才跑；
      - 没有我们自己的音轨可对口（has_ours_audio=False）→ 不跑（没有目标音轨）。
    显式 musetalk 也遵守前两条：没有音轨不硬跑。
    """
    p = str(pref or "auto").strip().lower()
    if p in ("none", "off", "false", "0"):
        return False, "口型关闭（lipsync=none）"
    if audio_src == "model":
        return False, "沿用 ⑨ 模型原声，口型由出片模型决定"
    if not has_ours_audio:
        return False, "本集没有可对口的配音音轨"
    return True, ""


def resolve_audio_source(pref, ep_has_audio):
    """⑫ 成片音轨来源：model=沿用合集原声；tts=TTS 重配；none=只烧字幕。

    为什么要 model：⑨ 的提示词里带 `台词：「…」`，模型直出的分段 mp4 自带人声，
    ⑪ 拼接也已保留该音轨。若 ⑫ 再叠一层 TTS，同一句台词会被念两遍、且 TTS 的
    时间轴与模型口型对不上。所以有原声时默认沿用原声（auto → model），
    只有合集确实没音轨时才退回 TTS，保证「不会产出无声成片」。
    """
    p = str(pref or "auto").strip().lower()
    if p in ("none", "off", "mute", "silent"):
        return "none"
    if p == "tts":
        return "tts"
    # model / auto：合集有音轨就沿用（默认），没有则退回 TTS
    return "model" if ep_has_audio else "tts"


def _audio_pref():
    """从命令行取音轨来源偏好；旧的 --no-audio 视为 none。"""
    if ARGS is None:
        return "auto"
    if getattr(ARGS, "no_audio", False):
        return "none"
    return getattr(ARGS, "audio_source", "auto") or "auto"


def plan_clip_timings(clips, duration):
    """让字幕结束时间和实际配音长度一致，而不是一直挂到分镜段结束。

    旧版 cue.end 来自分镜段时长：一句 2 秒的台词也占满 7 秒字幕，下一句
    2 秒又占 10 秒，听感就是「声音和字幕对不上」。这里逐条量 TTS 实际时长：
      - 比镜头段短 → 字幕到配音结束就消失；
      - 比镜头段长 → 先 ≤1.4x 加速，仍超长才裁到段尾。
    同时把 rate/trim 写回 cue，mix_audio 不再重复探测。
    """
    for path, cue in clips or []:
        start = max(0.0, float(cue.get("start") or 0))
        try:
            slot = max(0.2, float(cue.get("end") or 0) - start)
        except Exception:
            slot = max(0.2, float(duration or 0) - start)
        clip_dur = ffprobe_duration(path)
        rate = 1.0
        trim = 0.0
        if clip_dur > slot * 1.02:
            rate = min(1.4, clip_dur / slot)
            if clip_dur / rate > slot:
                trim = slot
        audio_dur = min(slot, clip_dur / rate) if trim else clip_dur / rate
        cue["_rate"] = rate
        cue["_trim"] = trim
        cue["end"] = min(float(duration or 0), start + max(0.2, audio_dur)) if duration else start + max(0.2, audio_dur)
    return clips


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
def _tts_edge(text, out_path, voice, pitch="", rate="", volume=""):
    import edge_tts  # 可能未安装 → ImportError 触发降级
    import asyncio
    import time
    v = voice or "zh-CN-XiaoxiaoNeural"
    p = pitch or "+0Hz"
    r = rate or "+0%"
    vol = volume or "+0%"
    last = None
    for attempt in range(4):
        try:
            comm = edge_tts.Communicate(text, v, pitch=p, rate=r, volume=vol)
            asyncio.run(comm.save(str(out_path)))
            if os.path.exists(out_path) and os.path.getsize(out_path) > 0:
                return True
            last = RuntimeError("Edge-TTS 返回空音频")
        except Exception as e:
            last = e
        if os.path.exists(out_path):
            try:
                os.remove(out_path)
            except OSError:
                pass
        # 1007 / 连接被对端关闭通常是云端临时限流，退避后重试，避免整行静音
        if attempt < 3:
            time.sleep(1.5 * (attempt + 1))
    raise last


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


def synth_line(text, out_path, engine, voice, api_key, gateway_base, pitch="", rate="", volume=""):
    try:
        if engine == "edge-tts":
            return _tts_edge(text, out_path, voice, pitch, rate, volume)
        if engine in ("agnes",):
            # 历史遗留选项：Agnes 平台只有 chat/image/video，没有 /v1/audio/speech。
            # build_audio() 已在入口明确告警并整集跳过，这里不再对每行发注定 404 的 POST。
            return False
        if engine in ("gateway", "kokoro", "kokoro-local"):
            base = gateway_base or os.environ.get("TTS_GATEWAY", _DEFAULT_TTS_BASE)
            if engine == "gateway":
                base = gateway_base or os.environ.get("TTS_GATEWAY", "http://127.0.0.1:8796")
            return _tts_http(text, out_path, base.rstrip("/") + "/v1/audio/speech",
                             api_key or "", voice)
        # none / 未知 → 不合成
        return False
    except Exception as e:
        log("  TTS 合成失败（%s）：%s" % (engine, e))
        return False


def build_audio(cues, engine, voice, api_key, gateway_base, tmp, voice_map=None):
    """合成所有对白为音频片段，返回 [(片段路径, cue)]（失败项缺失）。

    每个 cue 按 speaker 取角色音色；没有映射时回落到 --voice。Kokoro 引擎下
    非 zf_/zm_ 的旧 voice（如 zh-CN-XiaoxiaoNeural）会由服务端自动映射到默认中文音色。

    不变量：speaker 只能来自 script 的 flow[].speaker（extract_cues → _collect_cues），
    绝不能用分镜画面的 characters —— 画外音/电话那头说话时画面是另一个人，
    用画面角色取音色就会让「声音、画面人物、字幕」三者看着全对不上。
    """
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
    voice_map = voice_map or {}
    clips = []
    failed = []
    seen = set()
    for i, c in enumerate(cues):
        sp = str(c.get("speaker") or "")
        info = voice_map.get(sp) or {}
        v = info.get("voice") or voice
        pitch = _line_pitch(c["text"], info.get("pitch") or "")
        rate = _line_rate(c["text"], info.get("rate") or "+0%")
        volume = "+4%" if str(c["text"]).rstrip().endswith(("！", "!")) else "+0%"
        if engine in ("kokoro", "kokoro-local") and not str(v or "").lower().startswith(("zf_", "zm_")):
            v = _KOKORO_DEFAULT
        # 同一角色同一音色只记一次，日志里能看到实际分配，不刷几十行。
        if sp and sp not in seen:
            seen.add(sp)
            log("  音色：%s → %s（%s %s %s）" % (sp, info.get("name") or sp, v or "默认", pitch or "", rate or ""))
        p = os.path.join(tmp, "tts_%03d.mp3" % i)
        ok = synth_cue(c["text"], p, engine, v, api_key, gateway_base, pitch, rate, volume)
        if ok and os.path.exists(p) and os.path.getsize(p) > 0:
            clips.append((p, c))
        else:
            failed.append((i, c, p, v))
            log("  第 %d 行首次配音失败：%s" % (i, c["text"][:20]))
    # 整集合成完再补一次失败行：Edge 云端偶发 1007/限流，隔几秒重试通常就过，
    # 避免某几句永久静音、观众只看到字幕没有声音。
    if failed and engine == "edge-tts":
        time.sleep(2.5)
        for i, c, p, v in failed:
            info = voice_map.get(str(c.get("speaker") or "")) or {}
            ok = synth_cue(c["text"], p, engine, v, api_key, gateway_base,
                            _line_pitch(c["text"], info.get("pitch") or ""),
                            _line_rate(c["text"], info.get("rate") or "+0%"),
                            "+4%" if str(c["text"]).rstrip().endswith(("！", "!")) else "+0%")
            if ok and os.path.exists(p) and os.path.getsize(p) > 0:
                clips.append((p, c))
                log("  第 %d 行补配成功" % i)
            else:
                log("  第 %d 行配音跳过：%s" % (i, c["text"][:20]))
    clips.sort(key=lambda x: float(x[1].get("start") or 0))
    return clips


def concat_audio(clips, out_wav, target_dur):
    """把多段 mp3 顺序拼成一条 wav，并裁剪/补静音到 target_dur 秒。"""
    if not clips:
        return False
    list_file = os.path.join(os.path.dirname(out_wav), "_ttslist.txt")
    with open(list_file, "w", encoding="utf-8") as f:
        for c in clips:
            p = c[0] if isinstance(c, (tuple, list)) else c
            f.write("file '%s'\n" % os.path.abspath(p).replace("\\", "/"))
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


def mix_audio(clips, out_wav, target_dur):
    """按 cue.start 把每段配音放到时间轴，再混成一条音轨。

    这是「角色音色 + 台词对位」的关键：旧版把 10 段台词从 0 秒连续 concat，
    画面走到第二场时声音可能已经念到第五场。这里用 anullsrc 铺底、每段 adelay
    到分镜台词起点，最后 amix。没有 start 的 cue 退回顺序 concat。
    """
    timed = []
    for item in clips or []:
        if not isinstance(item, (tuple, list)) or len(item) < 2:
            continue
        path, cue = item[0], item[1]
        if "start" in cue:
            timed.append((path, max(0.0, float(cue.get("start") or 0)), cue))
    if not timed:
        return concat_audio(clips, out_wav, target_dur)

    cmd = ["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
           "-t", "%.3f" % target_dur]
    for path, _, _ in timed:
        cmd += ["-i", path]
    filters = []
    mix_inputs = ["[0:a]"]
    for i, (_, start, cue) in enumerate(timed, start=1):
        ms = int(round(start * 1000))
        rate = float(cue.get("_rate", 1.0) or 1.0)
        tempo = "atempo=%.4f," % rate if rate > 1.01 else ""
        trim = ""
        trim_s = float(cue.get("_trim", 0) or 0)
        if trim_s > 0:
            trim = "atrim=0:%.3f,asetpts=PTS-STARTPTS," % trim_s
        filters.append(
            "[%d:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=mono,"
            "%s%sadelay=%d:all=1[a%d]" % (i, tempo, trim, ms, i))
        mix_inputs.append("[a%d]" % i)
    filters.append(
        "%samix=inputs=%d:duration=first:dropout_transition=0:normalize=0,"
        "apad,atrim=0:%.3f[aout]" % ("".join(mix_inputs), len(timed) + 1, target_dur))
    cmd += ["-filter_complex", ";".join(filters), "-map", "[aout]",
            "-ar", "44100", "-ac", "1", out_wav]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if r.returncode != 0:
        log("  音频对位混流失败，退回顺序拼接: " + (r.stderr or "")[-300:])
        return concat_audio(clips, out_wav, target_dur)
    return os.path.exists(out_wav) and os.path.getsize(out_wav) > 0


def _wrap_ass_text(text, max_chars=18, max_lines=3):
    """按标点/长度给字幕换行，避免 35 字长句在 36px 字号下横向溢出。

    两个刻意的细节：
      * 硬切（找不到合适标点）时把紧随其后的标点一起带走，否则下一行会以「，」
        「、」开头——中文排版里叫行首标点，肉眼很扎眼（drama 回归时实测到）。
      * 超过 max_lines 的剩余并到末行，宁可末行略长也不丢字。
    """
    t = str(text or "").strip()
    if len(t) <= max_chars:
        return t
    # 不允许出现在行首的字符：标点、收尾引号/括号
    _NO_LINE_START = "，,、；;：:。！？!?…—）》」』】”’,.;:!?)"
    lines, rest = [], t
    while rest and len(lines) < max_lines:
        if len(rest) <= max_chars:
            lines.append(rest)
            rest = ""
            break
        cut = max(rest.rfind(p, 0, max_chars) for p in "，,、；;：:。！？!?")
        if cut < 6:
            cut = max_chars - 1
            while cut + 1 < len(rest) and rest[cut + 1] in _NO_LINE_START:
                cut += 1
        lines.append(rest[:cut + 1])
        rest = rest[cut + 1:]
    if rest:
        lines[-1] += rest
    return "\n".join(lines)


# ── ASS 字幕字体：libass 匹配的是「字体族名」，不是文件路径 ──────────────
# 原来这里写死 `Microsoft YaHei`。Windows 上没问题，但 macOS / Linux 上 libass
# 找不到该族名就会回落到默认字体，中文常被渲染成方块或极瘦的字形（三平台打包时发现）。
# 这里给三平台各自系统自带的中文字体族名，并允许用 SHUOHAO_ASS_FONT 覆盖。
# 注意：值必须是「族名」（如 "PingFang SC"），不是 msyh.ttc 这种文件名。
_ASS_FONT_BY_PLATFORM = {
    "win32": "Microsoft YaHei",
    "darwin": "PingFang SC",
    "linux": "Noto Sans CJK SC",
}


def ass_font_name():
    """ASS 字幕要用的字体族名；环境变量 SHUOHAO_ASS_FONT 优先。"""
    env = (os.environ.get("SHUOHAO_ASS_FONT") or "").strip()
    if env:
        return env
    return _ASS_FONT_BY_PLATFORM.get(sys.platform, "sans-serif")


def build_ass(cues, duration, video_w=0, video_h=0,
              fontsize=None, margin_v=None, max_chars=None):
    """字幕轨道。PlayRes 跟实际画面走，竖屏别再用 1280×720 的画布。

    libass 会按 PlayRes 缩放字号到实际分辨率，但**换行宽度按字符数**算：
    1280 宽的画布 18 字/行，在 720 宽的竖屏里会横向溢出（一屏只能放下约 10 字）。
    所以默认字号 / 每行字数 / 离底边距都按画布短边与画幅比例算（见下方三行），
    横屏 1920×1080 → 44px / 20 字 / 58px，竖屏 1080×1920 → 54px / 12 字 / 200px。

    三个可选参数（fontsize / margin_v / max_chars）留给调用方按实际成片分辨率
    精调——传了就用，没传就按上面的比例规则推。
    """
    if not cues or duration <= 0:
        return None
    n = len(cues)
    slot = duration / n
    try:
        w = int(video_w or 0)
        h = int(video_h or 0)
    except (TypeError, ValueError):
        w = h = 0
    if w <= 0 or h <= 0:
        w, h = 1280, 720
    vertical = h > w
    if max_chars is None:
        # 每行字数按画布宽度给：1080 宽竖屏 12 字、1280 宽横屏 16 字、1920 宽横屏 20 字
        max_chars = (12 if w >= 900 else 10) if vertical else (20 if w >= 1600 else 16)
    if fontsize is None:
        # 字号按「画面短边」的固定比例算，横竖屏各一套（实测标定值见 talk.py：
        # 1920×1080 → 44px、1080×1920 → 54px），保证同一产品两种画幅看起来一样大。
        fontsize = int(round(h * 0.041)) if not vertical else int(round(w * 0.050))
    if margin_v is None:
        # 离底边距同样按比例：横屏 1080 → 58px，竖屏 1920 → 200px（竖屏要给平台 UI 留位）
        margin_v = int(round(h * 0.054)) if not vertical else int(round(h * 0.104))
    # ── 为什么用「标准」样式块，而不是自造 9 个字段 ──────────────────────────
    # 原来是 "Format: Name, Fontname, Fontsize, PrimaryColour, Outline, Shadow, Bold,
    # Alignment, MarginV" 这种自造字段表。libass 虽然吃得下（只在日志里 warn
    # "custom format line(s)"），但字段错位会让字号被当成别的量纲解释：
    # 实测 PlayRes 1920×1080 + Fontsize 44，屏幕上量到的字高只有 14px（约 1/3）。
    # 换成 V4+ 标准 23 字段 + BorderStyle=1(描边) 后，Fontsize 就是真像素高。
    margin_h = max(40, int(w * 0.04))
    events = ["[Script Info]", "ScriptType: v4.00+",
              "PlayResX: %d" % w, "PlayResY: %d" % h,
              "WrapStyle: 0", "ScaledBorderAndShadow: yes",
              "", "[V4+ Styles]",
              "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
              "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, "
              "ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
              "Alignment, MarginL, MarginR, MarginV, Encoding",
              "Style: Default,%s,%d,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,"
              "0,0,0,0,100,100,0,0,1,%.1f,1,2,%d,%d,%d,1"
              % (ass_font_name(), fontsize, max(1.6, fontsize * 0.06),
                 margin_h, margin_h, margin_v),
              "", "[Events]",
              "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    for i, c in enumerate(cues):
        # 有分镜时间轴就用对应镜头起点；没有就退回均分。
        # 字幕只写台词，不把 C01 这种内部角色 id 当前缀。
        start = float(c.get("start", i * slot))
        end = float(c.get("end", (i + 1) * slot if i < n - 1 else duration))
        start = max(0.0, min(float(duration), start))
        end = max(start + 0.2, min(float(duration), end))
        events.append("Dialogue: 0,%s,%s,Default,,0,0,0,,%s"
                      % (ass_time(start), ass_time(end),
                         esc_ass(_wrap_ass_text(c["text"], max_chars))))
    return "\n".join(events) + "\n"


def lip_sync_episode(ep_mp4, frames_dir, base, audio_wav, tmp):
    """用本地 MuseTalk 按镜头重做口型，返回新视频路径；不可用时返回 None。

    MuseTalk 一次进程只加载一次模型，配置里可以放多个 task，所以按分镜切成
    E01-01… 后一次性批处理，避免每个镜头都重新加载 3GB 权重。
    只替换画面，音轨仍用 finalize 的整集混音，保证口型与台词时间轴同源。
    """
    if not os.path.isfile(_MUSETALK_PYTHON):
        log("  [口型] 未找到 MuseTalk 解释器：%s（跳过口型，保留原画面）" % _MUSETALK_PYTHON)
        return None
    shots = sorted(glob.glob(os.path.join(frames_dir, base + "-*.mp4")))
    if len(shots) < 1:
        log("  [口型] 未找到分镜 %s-*.mp4（跳过口型）" % base)
        return None
    ep_dur = ffprobe_duration(ep_mp4)
    durs = [ffprobe_duration(s) for s in shots]
    total = sum(d for d in durs if d > 0)
    if ep_dur <= 0 or total <= 0:
        log("  [口型] 分镜/合集时长不可读（跳过口型）")
        return None
    scale = ep_dur / total
    work = os.path.join(tmp, "lipsync")
    res_dir = os.path.join(work, "results")
    os.makedirs(res_dir, exist_ok=True)

    tasks = {}
    cursor = 0.0
    for i, (shot, d) in enumerate(zip(shots, durs)):
        if d <= 0:
            continue
        seg = d * scale
        a = os.path.join(work, "%s-%02d.wav" % (base, i + 1))
        r = subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-ss", "%.3f" % cursor, "-t", "%.3f" % seg,
             "-i", audio_wav, "-ar", "16000", "-ac", "1", a],
            capture_output=True, text=True, timeout=120)
        cursor += seg
        if r.returncode != 0 or not os.path.exists(a):
            log("  [口型] 切分镜音频失败 %s：%s" % (os.path.basename(shot), (r.stderr or "")[-160:]))
            return None
        tasks["s%02d" % (i + 1)] = {"video_path": os.path.abspath(shot),
                                     "audio_path": os.path.abspath(a), "bbox_shift": 0}
    if not tasks:
        return None
    cfg = os.path.join(work, "tasks.json")
    open(cfg, "w", encoding="utf-8").write(json.dumps(tasks, ensure_ascii=False, indent=2))

    log("  [口型] MuseTalk 批处理 %d 个镜头（模型只加载一次，预计 10–20 分钟）…" % len(tasks))
    t0 = time.time()
    r = subprocess.run(
        [_MUSETALK_PYTHON, "-m", "scripts.inference", "--inference_config", cfg,
         "--result_dir", res_dir, "--batch_size", "4"],
        cwd=_MUSETALK_ROOT, capture_output=True, text=True, timeout=3600)
    if r.returncode != 0:
        log("  [口型] MuseTalk 失败（保留原画面）：%s" % (r.stderr or r.stdout or "")[-400:])
        return None

    # 按镜头顺序收集结果；没检测到脸的镜头（输出缺失/过小）回退原片。
    seq = []
    for i, shot in enumerate(shots):
        sb = os.path.splitext(os.path.basename(shot))[0]
        out = os.path.join(res_dir, "%s_%s-%02d.mp4" % (sb, base, i + 1))
        if os.path.exists(out) and os.path.getsize(out) > 10240:
            seq.append(out)
        else:
            log("  [口型] %s 未产出（可能无正脸），回退原镜头" % sb)
            seq.append(shot)
    if len(seq) != len(shots):
        return None
    list_file = os.path.join(work, "concat.txt")
    with open(list_file, "w", encoding="utf-8") as f:
        for p in seq:
            f.write("file '%s'\n" % os.path.abspath(p).replace("\\", "/"))
    merged = os.path.join(work, base + "_lipsync.mp4")
    r = subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", list_file,
         "-an", "-c:v", "libx264", "-crf", "18", "-preset", "fast",
         "-pix_fmt", "yuv420p", "-r", "24",
         "-vf", "scale=1280:720:force_original_aspect_ratio=decrease,"
                "pad=1280:720:(ow-iw)/2:(oh-ih)/2", merged],
        capture_output=True, text=True, timeout=1800)
    if r.returncode != 0 or not os.path.exists(merged):
        log("  [口型] 合并失败（保留原画面）：%s" % (r.stderr or "")[-300:])
        return None
    log("  [口型] 完成 %.1f 分钟：%s" % ((time.time() - t0) / 60.0, merged))
    return merged


def finalize_episode(ep_mp4, cues, out_path, engine, voice, api_key, gateway_base, tmp,
                     voice_map=None, board_ep=None, seg_durations=None):
    dur = ffprobe_duration(ep_mp4)
    if dur <= 0:
        log("  跳过（无法获取时长）：%s" % ep_mp4)
        return False
    cues = attach_timings(cues, board_ep, dur, seg_durations=seg_durations)
    audio_wav = os.path.join(tmp, "audio.wav")
    # 音轨来源：合集已带 ⑨ 模型原声（含台词）时默认沿用它，不再叠 TTS；
    # 只有合集没音轨（老产物/混合缺失）时才退回 TTS。
    _ep_has_audio = ffprobe_has_audio(ep_mp4)
    audio_src = resolve_audio_source(_audio_pref(), _ep_has_audio)
    if str(_audio_pref()).strip().lower() in ("model", "auto") and not _ep_has_audio:
        log("  合集无音轨 → 退回 TTS 配音（否则会是无声成片）")
    clips = build_audio(cues, engine, voice, api_key, gateway_base, tmp, voice_map) \
        if audio_src == "tts" else []
    if clips:
        # 先量实际配音长度，再生成字幕：字幕结束时间跟着声音走。
        plan_clip_timings(clips, dur)
    has_sub = bool(cues)
    sub_file = None
    if has_sub:
        # 字幕画布跟实际画面走（竖屏收窄换行、放大字号），否则 9:16 会横向溢出
        _vw, _vh = ffprobe_size(ep_mp4)
        ass = build_ass(cues, dur, _vw, _vh)
        if ass:
            sub_file = os.path.join(tmp, "sub.ass")
            open(sub_file, "w", encoding="utf-8").write(ass)
    has_tts = mix_audio(clips, audio_wav, dur) if clips else False
    _ls_run, _ls_why = resolve_lipsync(getattr(ARGS, "lipsync", "auto"), audio_src, has_tts)
    if _ls_run:
        ls = lip_sync_episode(ep_mp4, os.path.dirname(os.path.dirname(ep_mp4)), os.path.basename(ep_mp4)[:-4],
                              audio_wav, tmp)
        if ls:
            ep_mp4 = ls
    elif audio_src == "model":
        log("  [音轨] 沿用 ⑨ 模型原声（含对白），未跑 TTS 与口型")
    elif _ls_why:
        log("  [口型] 跳过 MuseTalk：%s" % _ls_why)

    sub_path = ""
    if sub_file:
        # 用相对路径（去掉 Windows 盘符冒号，避免 ffmpeg filtergraph 把冒号当成选项分隔符，
        # 否则绝对路径 E:/... 必现 original_size 解析错误）；跨盘时退化为绝对路径（单引号包裹）
        try:
            sub_path = os.path.relpath(sub_file, os.getcwd()).replace("\\", "/")
        except ValueError:
            sub_path = sub_file.replace("\\", "/").replace("'", "'\\''")
    cmd = ["ffmpeg", "-y", "-i", str(ep_mp4)]
    if has_tts:
        cmd += ["-i", audio_wav]
    fc = []
    if sub_path:
        fc.append("[0:v]subtitles=filename='%s'[v]" % sub_path)
    else:
        fc.append("[0:v]null[v]")
    if has_tts:
        # 统一响度：Edge 原始音量偏低，手机外放听不清。-14 LUFS 接近短视频平台口径，
        # 先压缩收窄动态（对白更实、不“板正”），再 loudnorm，最后 alimiter 防 AAC 削波。
        fc.append(
            "[1:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
            "acompressor=threshold=0.1:ratio=2.5:attack=8:release=200:makeup=1.4,"
            "loudnorm=I=-14:TP=-1.5:LRA=9,alimiter=limit=0.84,apad,atrim=0:%.3f[a]" % dur)
        cmd += ["-filter_complex", ";".join(fc), "-map", "[v]", "-map", "[a]",
                "-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
    elif audio_src == "model":
        # 沿用合集原声：同样过一遍响度链（模型的输出电平不统一，直接 copy 会忽大忽小），
        # 但不做 acompressor 以外的重排，保持台词与画面的原始时间关系。
        fc.append(
            "[0:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
            "loudnorm=I=-14:TP=-1.5:LRA=9,alimiter=limit=0.84,apad,atrim=0:%.3f[a]" % dur)
        cmd += ["-filter_complex", ";".join(fc), "-map", "[v]", "-map", "[a]",
                "-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
    else:
        cmd += ["-filter_complex", ";".join(fc), "-map", "[v]", "-c:a", "copy"]
    # AIGC 隐式标识（P0-4）：默认写入；--no-aigc-label 关闭。
    # 写入失败不阻断成片：若带标识的命令失败，原样去掉标识参数重试一次。
    aigc_on = not getattr(ARGS, "no_aigc_label", False)
    meta_args = []
    if aigc_on:
        try:
            meta_args = aigc_metadata_args(
                aigc_label(getattr(ARGS, "aigc_producer", _AIGC_PRODUCER_DEFAULT),
                           aigc_content_id(out_path)))
        except Exception as e:
            log("  AIGC 隐式标识生成失败，跳过标识：%s" % e)
            meta_args = []
    cmd += ["-c:v", "libx264", "-preset", "fast", "-pix_fmt", "yuv420p"]
    if meta_args:
        # +use_metadata_tags 让 AIGC 自定义键在 MP4 容器里落盘（comment 标准键无需此开关）
        cmd += meta_args + ["-movflags", "+faststart+use_metadata_tags"]
    else:
        cmd += ["-movflags", "+faststart"]
    cmd += [str(out_path)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if r.returncode != 0 and meta_args:
        # 标识写入失败 → 去掉标识相关参数重试，保证成片优先（零副作用兜底）
        log("  带 AIGC 标识的 ffmpeg 失败，降级为不带标识重试：%s" % (r.stderr or "")[-200:])
        retry = [c for c in cmd if c not in meta_args]
        retry = [("+faststart" if c == "+faststart+use_metadata_tags" else c) for c in retry]
        r = subprocess.run(retry, capture_output=True, text=True, timeout=600)
    if r.returncode != 0:
        log("  ffmpeg 合成失败 %s: %s" % (out_path, (r.stderr or "")[-300:]))
        return False
    log("  ✓ 成片：%s （字幕=%s 音轨=%s 时长=%.1fs AIGC标识=%s）" %
        (out_path, has_sub, ("TTS" if has_tts else ("合集原声" if audio_src == "model" else "无")),
         dur, bool(meta_args)))
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--board", required=True)
    ap.add_argument("--script", required=True)
    ap.add_argument("--cast", default="", help="角色卡 cast.json（按 speaker id 分配角色音色）")
    ap.add_argument("--frames", required=True, help="frames 目录（内含 episodes/E0x.mp4）")
    ap.add_argument("--out", required=True, help="final 输出目录")
    ap.add_argument("--tts", default="edge-tts", help="edge-tts / kokoro / gateway / none（agnes 已停用：无 TTS 端点）")
    ap.add_argument("--voice", default="")
    ap.add_argument("--tts-key", default="")
    ap.add_argument("--tts-model", default="", help="TTS 模型 ID（配置页 tts_profile 的 model_id；缺省 tts-1）")
    ap.add_argument("--tts-base", default="", help="Kokoro/网关 TTS 的 base URL；缺省 kokoro=8880，gateway=8796")
    ap.add_argument("--gateway-base", default="", help="兼容旧参数：gateway 模式的 8796 地址")
    ap.add_argument("--no-audio", action="store_true", help="只烧字幕不出声（等价 --audio-source none）")
    ap.add_argument("--audio-source", default="auto", choices=["auto", "model", "tts", "none"],
                    help="成片音轨来源：auto=合集有原声就沿用（默认，避免与⑨模型念的台词重叠）/ "
                         "model=强制沿用合集原声（无音轨时退回 TTS）/ tts=TTS 重配 / none=只烧字幕")
    ap.add_argument("--ep", default="", help="只重出指定集，逗号分隔：E10 或 E01,E02（默认全部）")
    ap.add_argument("--lipsync", default="auto", choices=["none", "auto", "musetalk"],
                    help="本地口型：auto=只在被迫用 TTS 重配（原声缺失、口型必然对不上）时才跑；"
                         "musetalk=同上但显式指定；none=永不跑。有模型原声时一律不跑")
    ap.add_argument("--no-aigc-label", action="store_true",
                    help="不写入 AIGC 隐式标识元数据（默认按国标 GB 45438-2025 写入）")
    ap.add_argument("--aigc-producer", default=_AIGC_PRODUCER_DEFAULT,
                    help="AIGC 隐式标识里的服务提供者名称（默认 %s）" % _AIGC_PRODUCER_DEFAULT)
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
    voice_map = load_cast_voices(apargs.cast, apargs.tts) if apargs.cast else {}
    if voice_map:
        log("角色音色：%d 个角色（cast=%s）" % (len(voice_map), apargs.cast))
    else:
        log("角色音色：未提供/未读到 cast.json，回落到 --voice %s" % (apargs.voice or "(默认)"))
    board_by_ep = {}
    try:
        bd = json.load(open(apargs.board, encoding="utf-8"))
        for e in (bd.get("episodes") or []):
            key = str(e.get("ep") or e.get("episode") or e.get("id") or "").lstrip("Ee")
            if key.isdigit():
                key = str(int(key))
            if key:
                board_by_ep[key] = e
        log("分镜时间轴：%d 集" % len(board_by_ep))
    except Exception as e:
        log("读取 board.json 失败，台词退回全集均分：%s" % e)
    tts_base = apargs.tts_base or (apargs.gateway_base if apargs.tts == "gateway" else _DEFAULT_TTS_BASE)
    _src_pref = "none" if apargs.no_audio else (apargs.audio_source or "auto")
    log("音轨来源：%s（auto/model 优先沿用⑨分段的模型原声，合集无音轨才退回 TTS）" % _src_pref)
    if _src_pref in ("auto", "tts") and apargs.tts != "none":
        log("TTS 引擎：%s（base=%s，模型 %s，不可用时自动降级为仅字幕）" %
            (apargs.tts, tts_base, apargs.tts_model or "tts-1"))
    elif _src_pref == "none":
        log("音频：关闭（仅字幕）")

    ep_files = sorted(glob.glob(os.path.join(eps_dir, "E*.mp4")))
    if apargs.ep:
        def _epkey(v):
            v = v.strip().lstrip("Ee").split("-")[0]
            return str(int(v)) if v.isdigit() else v
        wanted = {_epkey(e) for e in apargs.ep.split(",") if e.strip()}
        ep_files = [p for p in ep_files
                    if _epkey(os.path.splitext(os.path.basename(p))[0]) in wanted]
        log("仅重出：%s" % ", ".join(sorted(wanted)))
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
            seg_durations = frame_segment_durations(frames_dir, base)
            if seg_durations:
                log("  分镜段：按实际视频 %d 段计时（不按 board 理论值）" % len(seg_durations))
            log("── 处理 %s（对白 %d 行）" % (base, len(cues)))
            if finalize_episode(ep_mp4, cues, out_mp4, apargs.tts, apargs.voice,
                                apargs.tts_key, tts_base, tmp, voice_map=voice_map,
                                board_ep=board_by_ep.get(epno) or board_by_ep.get(str(int(epno)) if epno.isdigit() else epno),
                                seg_durations=seg_durations):
                done += 1

    # 生成播放页与清单：主报告的「成片」面板读 episodes.json，独立页也能直接播。
    items = sorted(glob.glob(os.path.join(out_dir, "*_final.mp4")))
    manifest = []
    for it in items:
        name = os.path.basename(it)
        manifest.append({
            "file": name,
            "url": name,
            "ep": name.split("_")[0],
            "duration": round(ffprobe_duration(it), 2),
            "audio": ffprobe_has_audio(it),
            "size": os.path.getsize(it) if os.path.exists(it) else 0,
        })
    open(os.path.join(out_dir, "episodes.json"), "w", encoding="utf-8").write(
        json.dumps({"episodes": manifest, "count": len(manifest)}, ensure_ascii=False, indent=2))
    html = ["<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>",
            "<meta name='viewport' content='width=device-width,initial-scale=1'>",
            "<title>成片播放</title><style>",
            "body{margin:0;background:#0b1220;color:#e6edf7;font:15px/1.6 system-ui,'Microsoft YaHei'}",
            ".wrap{max-width:960px;margin:0 auto;padding:24px}",
            "h1{font-size:22px;margin:0 0 4px}.sub{color:#8fa3bf;margin:0 0 20px}",
            ".ep{background:#121c2e;border:1px solid #1e2d45;border-radius:12px;padding:14px;margin:14px 0}",
            ".ep h2{font-size:16px;margin:0 0 10px}.ep video{width:100%;border-radius:8px;background:#000}",
            ".meta{color:#8fa3bf;font-size:13px;margin-top:8px}",
            ".warn{color:#ffb86b}.ok{color:#5ee0a0}",
            "</style></head><body><div class='wrap'><h1>成片 final/</h1>",
            "<p class='sub'>共 %d 集 · 角色音色按 cast.json 分配 · 字幕按分镜台词段定位</p>" % len(items)]
    for it in items:
        name = os.path.basename(it)
        dur = ffprobe_duration(it)
        has_a = ffprobe_has_audio(it)
        html.append("<section class='ep'><h2>%s</h2>" % name)
        html.append("<video controls preload='metadata' src='%s'></video>" % name)
        html.append("<div class='meta'>时长 %.1fs · 音轨 <span class='%s'>%s</span></div>" %
                    (dur, "ok" if has_a else "warn", "有声" if has_a else "静音"))
        html.append("</section>")
    html.append("</div></body></html>")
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
