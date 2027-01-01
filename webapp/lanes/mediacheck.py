# -*- coding: utf-8 -*-
"""成片体检（P159）：黑帧、静音段、音画时长差、低频长音（就是耳朵说的「一直嗡」）。

为什么单开一份、不塞进 check_talk：

  * 口播 T6（`scripts/check_talk.py`）量的是字幕覆盖率 / 音画偏差 / 静音占比 /
    响度 / 进度条；代码视频 C6 量的是响度与进度条。两边都没有下面三件事——
  * 画面整段全黑（编码出错、合成丢了画面、素材本身黑）；
  * 某一段彻底没声，以及「有能量、几乎零过零」的低频长音；
  * 视频轨与音频轨差半秒以上。

它们共同的特点：**脚本不查就永远不报，人一放就听/看出来了**。所以合成之后
统一交这里过一遍，结论分两级回去：`problems` 参与交付合格判定，
`warnings` 只提示不拦（提示也有用——「一直嗡」只会进 warnings，但它正是
用户报过的那件事）。

阈值都是保守值，宁可漏报不误报：口播片里现场留白本来就多，把 1.5 秒留白
判成缺陷，页面天天红，人就不看了。
"""

import json
import re
import subprocess
import time
from pathlib import Path

# 黑帧：单段达到这个长度才算「画面黑了」（0.8 秒在人眼上很明显）
BLACK_BAD = 0.8
BLACK_WARN = 0.3
# 静音：单段够长就算缺陷；全片占比过半更严重
SIL_LONG_BAD = 3.0
SIL_LONG_WARN = 1.5
SIL_RATIO_BAD = 0.60
SIL_RATIO_WARN = 0.35
# 音画：两条轨的时长差（秒）
AV_BAD = 0.35
AV_WARN = 0.15
# 低频长音：有能量（RMS 高于阈值）但过零率极低 = 一路嗡嗡，没有语言起伏
HUM_ZCR = 0.02
HUM_RMS_DB = -38.0
# 单镜最短：不到这个长度，字幕会一闪就没（TTS 快、句子短时最容易撞上）
SHOT_MIN = 1.6

# P160：门限可配。默认值写在这张表里，真源是 config/media_check.json——
# 不同片型要的松紧不一样（儿童向能忍更长的留白，科普片不能），
# 把这些数留在代码里，就等于让所有人用同一把尺。
DEFAULTS = {
    "black_bad": BLACK_BAD, "black_warn": BLACK_WARN,
    "sil_long_bad": SIL_LONG_BAD, "sil_long_warn": SIL_LONG_WARN,
    "sil_ratio_bad": SIL_RATIO_BAD, "sil_ratio_warn": SIL_RATIO_WARN,
    "av_bad": AV_BAD, "av_warn": AV_WARN,
    "hum_zcr": HUM_ZCR, "hum_rms_db": HUM_RMS_DB,
    "shot_min": SHOT_MIN,
}
CFG_FILE = Path(__file__).resolve().parent.parent.parent / "config" / "media_check.json"
# P161：门限按片型分档。同一把尺量三种片本来就不合理：
#   talk  ——口播片，现场留白本来就多，静音段要放宽；单镜不能太短（字幕要读完）
#   codev ——代码视频，画面一直在动，黑帧更致命；旁白可能整段没有
#   short ——短视频 / 试片，总长只有几十秒，3 秒静音就占了一半
# 档名写在账里（final_checks.json 的 profile），重检时按同一档量，不会"换个入口换个结论"。
_PROFILES = ("talk", "codev", "short")
_CFG = {}                  # 档名 -> {"mtime":..., "data":...}，各档各缓存，互不顶掉


def load_cfg(force=False, profile=""):
    """读门限配置。文件不在 / 读不动 / 某个键不是数字时，逐键回落默认值。

    不抛错：体检是收尾动作，配置写坏不该让一条已经出好的片子报错——
    坏在哪儿记在 `bad` 里，报告照写「这次用的是默认值」。

    `profile`（P161）：要哪一档。先按顶层键，再按 `profiles.<档名>` 覆盖——
    分档必须赢，因为顶层那十一键是 P160 就写满的公共值，反过来的话分档永远不生效。
    档名不认识 / 配置里没这一档时按默认门限走，并在 `bad` 里说一声。
    """
    want = str(profile or "").strip().lower()
    name = want if want in _PROFILES else ""
    try:
        mtime = CFG_FILE.stat().st_mtime
    except OSError:
        return dict(DEFAULTS, bad=[], file=None, profile=name)
    hit = _CFG.get(name) or {}
    if not force and hit.get("mtime") == mtime and hit.get("data") is not None:
        return hit["data"]
    cfg, bad = dict(DEFAULTS), []
    try:
        raw = json.loads(CFG_FILE.read_text(encoding="utf-8-sig"))
    except Exception as e:                      # noqa: BLE001
        raw = {}
        bad.append("读不动：%s" % str(e)[:80])
    if not isinstance(raw, dict):
        bad.append("顶层不是对象，按默认门限")
        raw = {}
    prof = (raw.get("profiles") or {}) if isinstance(raw.get("profiles"), dict) else {}
    if want and not name:
        bad.append("不认识这一档：%s（只认 %s），按默认门限"
                   % (want, "/".join(_PROFILES)))
    elif name and name not in prof:
        bad.append("配置里没有 %s 这一档，按默认门限" % name)
    # 顺序要紧：先套顶层，再套这一档。分档必须赢——顶层这十一键在 P160 就写满了，
    # 要是顶层优先，任何分档都会被那组公共值整个压掉，等于白加。
    for src in [raw] + ([prof.get(name)] if isinstance(prof.get(name), dict) else []):
        for k in DEFAULTS:
            if k not in src:
                continue
            try:
                cfg[k] = float(src[k])
            except (TypeError, ValueError):
                bad.append("%s 不是数字：%r" % (k, src[k]))
    cfg["bad"] = bad
    cfg["file"] = str(CFG_FILE.name)
    cfg["profile"] = name
    _CFG[name] = {"mtime": mtime, "data": cfg}
    return cfg



def _ff(args, timeout=300):
    """跑一条 ffmpeg/ffprobe，返回 (code, stdout, stderr)。跑不起来返回 (-1, '', 原因)。"""
    try:
        r = subprocess.run(args, capture_output=True, timeout=timeout)
        return (r.returncode,
                (r.stdout or b"").decode("utf-8", "replace"),
                (r.stderr or b"").decode("utf-8", "replace"))
    except Exception as e:                      # noqa: BLE001 - 探针不该拖垮合成
        return -1, "", "跑不起来：%s" % e


def _durs(path):
    """返回 (视频轨秒数, 音频轨秒数)；读不到的那一路是 None。"""
    code, out, _ = _ff(["ffprobe", "-v", "error", "-show_entries",
                        "stream=codec_type,duration", "-of", "json", str(path)], timeout=120)
    v = a = None
    if code == 0 and out.strip():
        try:
            for s in (json.loads(out).get("streams") or []):
                d = s.get("duration")
                if d in (None, "N/A"):
                    continue
                if s.get("codec_type") == "video" and v is None:
                    v = float(d)
                elif s.get("codec_type") == "audio" and a is None:
                    a = float(d)
        except Exception:                       # noqa: BLE001
            pass
    return v, a


def probe_black(path, min_sec=0.2):
    """黑帧段。`min_sec` 是 ffmpeg 的下限，低于它的段直接不报。"""
    d = max(0.2, float(min_sec or 0.2))
    code, _, err = _ff(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path),
                        "-vf", "blackdetect=d=%.2f:pix_th=0.10" % d,
                        "-an", "-f", "null", "-"])
    spans = []
    for m in re.finditer(r"black_start:\s*([\d.]+)\s+black_end:\s*([\d.]+)"
                         r"\s+black_duration:\s*([\d.]+)", err):
        spans.append({"start": round(float(m.group(1)), 2),
                      "end": round(float(m.group(2)), 2),
                      "dur": round(float(m.group(3)), 2)})
    return {"spans": spans, "n": len(spans),
            "total": round(sum(s["dur"] for s in spans), 2),
            "longest": round(max([s["dur"] for s in spans] or [0.0]), 2),
            "error": (err.strip().splitlines() or [""])[-1][:120] if code != 0 else ""}


def probe_silence(path, noise_db=-35, min_sec=0.5):
    """静音段（`silencedetect`）。`noise_db=-35` 比默认 -60 严：-60 只抓到数字静音，
    「没人声但底噪在」整段是抓不到的，而那正是「片子听着空」的样子。"""
    code, _, err = _ff(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path),
                        "-af", "silencedetect=noise=%ddB:d=%.2f" % (int(noise_db), max(0.5, min_sec)),
                        "-vn", "-f", "null", "-"])
    spans, cur = [], None
    for line in err.splitlines():
        m = re.search(r"silence_start:\s*(-?[\d.]+)", line)
        if m:
            cur = {"start": max(0.0, float(m.group(1))), "end": None, "dur": None}
            continue
        m = re.search(r"silence_end:\s*(-?[\d.]+)\s*\|\s*silence_duration:\s*([\d.]+)", line)
        if m and cur is not None:
            cur["end"] = round(float(m.group(1)), 2)
            cur["dur"] = round(float(m.group(2)), 2)
            cur["start"] = round(cur["start"], 2)
            spans.append(cur)
            cur = None
    if cur is not None:            # 静音一直持续到片尾：ffmpeg 不给 silence_end
        spans.append({"start": round(cur["start"], 2), "end": None, "dur": None})
    total = sum((s["dur"] or 0.0) for s in spans)
    longest = max([(s["dur"] or 0.0) for s in spans] or [0.0])
    return {"spans": spans[:20], "n": len(spans), "total": round(total, 2),
            "longest": round(longest, 2), "noise_db": int(noise_db),
            "open_tail": bool(cur is not None),
            "error": (err.strip().splitlines() or [""])[-1][:120] if code != 0 else ""}


def probe_hum(path):
    """低频长音判据：RMS 够响但过零率极低 = 有能量、没有语言起伏。

    这就是「一直嗡嗡」的机械描述：一段和弦长音 RMS −22 dB、过零率 0.002；
    真人说话过零率通常在 0.05 以上（口播实测 0.05–0.12）。只看响度分不出来，
    得看波形穿过零点的频次。
    """
    code, _, err = _ff(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path),
                        "-af", "astats=metadata=1:reset=0", "-vn", "-f", "null", "-"])
    rms = zcr = None
    for m in re.finditer(r"RMS level dB:\s*(-?[\d.]+|-inf)", err):
        v = m.group(1)
        rms = None if v == "-inf" else float(v)
    for m in re.finditer(r"Zero crossings rate:\s*([\d.]+)", err):
        zcr = float(m.group(1))
    hum = (rms is not None and zcr is not None and rms > HUM_RMS_DB and zcr < HUM_ZCR)
    return {"rms_db": rms, "zcr": zcr, "hum": hum,
            "thr": {"zcr": HUM_ZCR, "rms_db": HUM_RMS_DB},
            "error": (err.strip().splitlines() or [""])[-1][:120] if code != 0 else ""}


def probe(path, with_hum=True):
    """一次探完。返回的 dict 直接可以落进报告，键名给前端读。

    文件不在 / 读不出流时也返回结构完整的 dict（`exists` / `has_video` /
    `has_audio` 三个布尔说清缺什么），调用方不必再判空——探针返回 None 的写法
    在 `media_bridge.probe_clip` 那边已经吃过一次亏（三态混用）。
    """
    p = Path(str(path))
    doc = {"path": p.name, "exists": p.is_file(),
           "bytes": p.stat().st_size if p.is_file() else 0,
           "has_video": False, "has_audio": False,
           "video_sec": None, "audio_sec": None, "av_diff": None,
           "black": {"spans": [], "n": 0, "total": 0.0, "longest": 0.0},
           "silence": {"spans": [], "n": 0, "total": 0.0, "longest": 0.0},
           "hum": {"rms_db": None, "zcr": None, "hum": False},
           "checked_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    if not doc["exists"]:
        doc["error"] = "文件不在"
        return doc
    v, a = _durs(p)
    doc["video_sec"], doc["audio_sec"] = v, a
    doc["has_video"] = v is not None
    doc["has_audio"] = a is not None
    if v is not None and a is not None:
        doc["av_diff"] = round(a - v, 3)
    if v is not None:
        doc["black"] = probe_black(p)
    if a is not None:
        doc["silence"] = probe_silence(p)
        if with_hum:
            doc["hum"] = probe_hum(p)
    return doc


def _spans_txt(spans, limit=3):
    """把段写成「第 3.2s 起 1.4 秒」，最多列 limit 段。"""
    out = []
    for s in spans[:limit]:
        if s.get("dur") is None:
            out.append("第 %.1fs 起到片尾一直没声" % float(s.get("start") or 0))
        else:
            out.append("第 %.1fs 起 %.1fs" % (float(s.get("start") or 0), float(s["dur"])))
    return "、".join(out)


def probe_shots(shots, min_sec=None, profile=""):
    """单镜时长：把短于门限的镜挑出来。

    两种表都吃——口播的 shot 是 `{id, dur}`，代码视频的是 `{i, sec}` 或 `{t0, t1}`。
    读不出时长的镜直接跳过，不猜：猜出来的「第 3 镜 0.0 秒」比不报更糟。
    `profile`（P161）：单镜下限按片型取（短视频的单镜本来就短）。
    """
    m = float(min_sec if min_sec is not None else load_cfg(profile=profile)["shot_min"])
    bad = []
    for s in (shots or []):
        if not isinstance(s, dict):
            continue
        sec = s.get("dur")
        if sec is None:
            sec = s.get("sec")
        if sec is None and s.get("t0") is not None and s.get("t1") is not None:
            try:
                sec = float(s["t1"]) - float(s["t0"])
            except (TypeError, ValueError):
                sec = None
        try:
            sec = float(sec)
        except (TypeError, ValueError):
            continue
        if sec > 0 and sec + 1e-6 < m:
            bad.append({"i": s.get("id") or s.get("i") or "?", "sec": round(sec, 2)})
    return {"n": len(shots or []), "too_short": bad, "min_sec": m}


def write_record(out_dir, doc, judged, cfg=None, profile=""):
    """把一次体检落成 `final_checks.json`（独立于 talk_report / codev_report）。

    为什么单开一份：报告是「这一趟跑成什么样」的快照，重跑就整体改写；
    体检是「这条成片此刻什么状态」，会被单独重检（不重跑管线）刷新。
    两份账混在一起，重检一次就得动报告，报告里的 ok 也跟着变——
    那就不再是「这一趟跑成了没」的记录了。
    """
    use = cfg if cfg is not None else load_cfg(profile=profile)
    rec = {"at": time.strftime("%Y-%m-%d %H:%M:%S"),
           "ok": bool((judged or {}).get("ok")),
           "problems": list((judged or {}).get("problems") or []),
           "warnings": list((judged or {}).get("warnings") or []),
           "media": doc or {},
           # P161：账里必须记下"按哪一档量的"。同一部片换档重检会得到不同结论，
           # 不记档名，两条结论摆在一起就成了自相矛盾。
           "profile": str(use.get("profile") or profile or ""),
           "cfg": {k: v for k, v in use.items() if k not in ("bad", "file")},
           "cfg_file": use.get("file"),
           "cfg_bad": list(use.get("bad") or [])}
    try:
        d = Path(out_dir)
        d.mkdir(parents=True, exist_ok=True)
        tmp = d / "final_checks.json.tmp"
        tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(d / "final_checks.json")
    except Exception:                      # noqa: BLE001 - 记账失败不该拖垮出片
        return None
    return rec


def judge(doc, want_voice=True, cfg=None, profile=""):
    """把探针结果翻成人话，分 problems / warnings 两级。

    `want_voice`：这条片子本该有人声（口播必真，代码视频看有没有旁白）。
    False 时「大半时间没声」不判缺陷——纯配乐片本来就没有人声段。
    `cfg`：门限（见 `load_cfg`）。不传就按配置文件，再缺就按模块默认值。
    `profile`（P161）：`cfg` 没给时按哪一档取门限。
    """
    c = cfg if cfg is not None else load_cfg(profile=profile)
    problems, warnings = [], []
    if not doc or not doc.get("exists"):
        return {"ok": False, "problems": ["成片不在，没法体检"], "warnings": []}
    if not doc.get("has_video"):
        problems.append("这条片子没有视频轨（只有音轨或空文件）")
    if not doc.get("has_audio"):
        problems.append("这条片子没有音轨（放出来只有画面，一点声都没有）")
    # 黑帧
    bl = doc.get("black") or {}
    longest = float(bl.get("longest") or 0.0)
    if longest >= c["black_bad"]:
        problems.append("画面全黑了一段：%s" % _spans_txt(
            [s for s in (bl.get("spans") or []) if (s.get("dur") or 0) >= c["black_bad"]]))
    elif longest >= c["black_warn"]:
        warnings.append("画面有 %.1f 秒几乎全黑（%s）" % (
            longest, _spans_txt([s for s in (bl.get("spans") or [])
                                 if (s.get("dur") or 0) >= c["black_warn"]])))
    # 静音段
    si = doc.get("silence") or {}
    asec = float(doc.get("audio_sec") or 0.0)
    sil_long = float(si.get("longest") or 0.0)
    sil_tot = float(si.get("total") or 0.0)
    ratio = (sil_tot / asec) if asec > 0 else 0.0
    if doc.get("has_audio"):
        if ratio >= c["sil_ratio_bad"] or sil_long >= c["sil_long_bad"]:
            problems.append("有 %.1f 秒彻底没声（占全片 %.0f%%）：%s" % (
                sil_long, ratio * 100, _spans_txt(
                    [s for s in (si.get("spans") or []) if (s.get("dur") or 0) >= 1.0])))
        elif sil_long >= c["sil_long_warn"]:
            warnings.append("有 %.1f 秒静音（%s），这段是不是本该有旁白？" % (
                sil_long, _spans_txt([s for s in (si.get("spans") or [])
                                      if (s.get("dur") or 0) >= c["sil_long_warn"]])))
        if want_voice and c["sil_ratio_warn"] <= ratio < c["sil_ratio_bad"]:
            warnings.append("全片 %.0f%% 的时间没人声，听着容易空" % (ratio * 100))
    # 音画时长差
    diff = doc.get("av_diff")
    if isinstance(diff, (int, float)):
        if abs(diff) >= c["av_bad"]:
            problems.append("音画差 %.2fs（画面 %.2fs / 声音 %.2fs）：片子越长越明显" % (
                diff, float(doc.get("video_sec") or 0), float(doc.get("audio_sec") or 0)))
        elif abs(diff) >= c["av_warn"]:
            warnings.append("音画差 %.2fs，还在容差里但偏大" % diff)
    # 低频长音
    hm = doc.get("hum") or {}
    if hm.get("hum") or (hm.get("rms_db") is not None and hm.get("zcr") is not None
                         and float(hm["rms_db"]) > c["hum_rms_db"]
                         and float(hm["zcr"]) < c["hum_zcr"]):
        warnings.append("全程是低频长音（过零率 %.3f、响度 %.1f dB）：听着像一直嗡，"
                        "多半是配乐盖住了旁白，或者旁白根本没生成" % (
                            float(hm.get("zcr") or 0.0), float(hm.get("rms_db") or 0.0)))
    # 单镜过短（P160）：镜短到一定程度，字幕一闪就没，人根本读不完
    sh = doc.get("shots") or {}
    too = list(sh.get("too_short") or [])
    if too:
        problems.append("有 %d 镜短于 %.1f 秒（%s）：字幕会一闪就没" % (
            len(too), float(sh.get("min_sec") or c["shot_min"]),
            "、".join("第 %s 镜 %.1fs" % (x.get("i"), float(x.get("sec") or 0)) for x in too[:3])))
    return {"ok": not problems, "problems": problems, "warnings": warnings}

