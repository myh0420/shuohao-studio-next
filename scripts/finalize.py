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
      [--no-audio] [--no-aigc-label] [--aigc-producer ...]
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
# 男声只有 Yunxi/Yunjian/Yunyang 三个成年音色，配角循环复用；女声按角色分。
_EDGE_VOICES = {
    "C01": "zh-CN-YunxiNeural",
    "C02": "zh-CN-XiaoxiaoNeural",
    "C03": "zh-CN-YunjianNeural",
    "C04": "zh-CN-YunyangNeural",
    "C05": "zh-CN-XiaoyiNeural",
    "C06": "zh-CN-YunxiNeural",
    "C07": "zh-CN-YunjianNeural",
    "C08": "zh-CN-XiaoxiaoNeural",
    "C09": "zh-CN-YunyangNeural",
}
_EDGE_FEMALE = ["zh-CN-XiaoxiaoNeural", "zh-CN-XiaoyiNeural"]
_EDGE_MALE = ["zh-CN-YunxiNeural", "zh-CN-YunjianNeural", "zh-CN-YunyangNeural"]
_EDGE_DEFAULT = "zh-CN-XiaoxiaoNeural"
# Edge 只有 8 个 zh-CN 音色，9 个角色必然复用；用轻微音高偏移把同音色的配角区分开。
_EDGE_PITCH = {
    "C01": "+0Hz",
    "C02": "+0Hz",
    "C03": "-8Hz",
    "C04": "+0Hz",
    "C05": "+8Hz",
    "C06": "+18Hz",
    "C07": "-18Hz",
    "C08": "+22Hz",
    "C09": "+10Hz",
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


def load_cast_voices(cast_path, engine="kokoro"):
    """从 cast.json 建立「角色 id → 音色/姓名」映射。

    没有 cast.json（老 run / 手写任务）时返回空映射，调用方回落到 --voice。
    角色音色优先用内置表；未知角色按性别轮流取池，保证同剧不同角色不撞音色。
    engine 决定用 Edge 还是 Kokoro 音色表，不能把 zm_009 传给 Edge。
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
        if cid in fixed:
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
            n = len(tags)
            for j in range(n):
                starts.append(cursor + seg_dur * j / n)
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
        ok = synth_line(c["text"], p, engine, v, api_key, gateway_base, pitch, rate, volume)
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
            ok = synth_line(c["text"], p, engine, v, api_key, gateway_base,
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
        # 有分镜时间轴就用对应镜头起点；没有就退回均分。
        # 字幕只写台词，不把 C01 这种内部角色 id 当前缀。
        start = float(c.get("start", i * slot))
        end = float(c.get("end", (i + 1) * slot if i < n - 1 else duration))
        start = max(0.0, min(float(duration), start))
        end = max(start + 0.2, min(float(duration), end))
        events.append("Dialogue: %s,%s,%s" % (ass_time(start), ass_time(end),
                                               esc_ass(c["text"])))
    return "\n".join(events) + "\n"


def finalize_episode(ep_mp4, cues, out_path, engine, voice, api_key, gateway_base, tmp,
                     voice_map=None, board_ep=None, seg_durations=None):
    dur = ffprobe_duration(ep_mp4)
    if dur <= 0:
        log("  跳过（无法获取时长）：%s" % ep_mp4)
        return False
    cues = attach_timings(cues, board_ep, dur, seg_durations=seg_durations)
    audio_wav = os.path.join(tmp, "audio.wav")
    clips = build_audio(cues, engine, voice, api_key, gateway_base, tmp, voice_map)
    if clips and not ARGS.no_audio:
        # 先量实际配音长度，再生成字幕：字幕结束时间跟着声音走。
        plan_clip_timings(clips, dur)
    has_sub = bool(cues)
    sub_file = None
    if has_sub:
        ass = build_ass(cues, dur)
        if ass:
            sub_file = os.path.join(tmp, "sub.ass")
            open(sub_file, "w", encoding="utf-8").write(ass)
    has_audio = mix_audio(clips, audio_wav, dur) if (clips and not ARGS.no_audio) else False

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
                # 统一响度：Edge/Kokoro 原始音量偏低，手机外放容易听不清；
                # -16 LUFS 是短视频常用目标，TP=-2.0 给 AAC 编码留余量防削波。
                "[1:a]loudnorm=I=-16:TP=-2.0:LRA=11,apad,atrim=0:%f[a]" % dur,
                "-map", "[a]", "-c:a", "aac"]
    else:
        cmd += ["-c:a", "copy"]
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
    log("  ✓ 成片：%s （字幕=%s 配音=%s 时长=%.1fs AIGC标识=%s）" %
        (out_path, has_sub, has_audio, dur, bool(meta_args)))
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
    ap.add_argument("--no-audio", action="store_true", help="只烧字幕不出声")
    ap.add_argument("--ep", default="", help="只重出指定集，逗号分隔：E10 或 E01,E02（默认全部）")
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
    if apargs.tts != "none" and not apargs.no_audio:
        log("TTS 引擎：%s（base=%s，模型 %s，不可用时自动降级为仅字幕）" %
            (apargs.tts, tts_base, apargs.tts_model or "tts-1"))
    else:
        log("音频：关闭（仅字幕/透传）")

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
