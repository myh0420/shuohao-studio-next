#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本地语音转写（P33 拆片只读增强）：媒体 → 句级时间轴 JSON。

只做一件事：把声音变成带时间的句子。不碰源文件，不写源目录。

引擎：faster-whisper（装在 <项目>/.deps/asr，用 --deps 指过去；模型缓存在 .deps/models）。
  pip install --target .deps/asr faster-whisper
  HF_ENDPOINT=https://hf-mirror.com  # 国内下模型要走镜像，直连 huggingface.co 会超时

用法：
  python asr_transcribe.py --src a.mp4 --out a.asr.json
  python asr_transcribe.py --check          # 只报引擎在不在、模型下没下，不转写

输出（stdout 也是这份 JSON）：
  {"ok":true,"backend":"faster-whisper","model":"small","lang":"zh","dur":33.8,
   "segments":[{"i":0,"start":0.42,"end":3.18,"text":"…","chars":23,"cps":4.9}],
   "elapsed_ms":12345,"engine":{"version":"1.2.1","deps":"…","model_dir":"…"}}

退出码：
  0 成功；2 参数/文件问题；3 引擎没装；4 模型下不下来；5 转写出错
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DEPS = ROOT / ".deps" / "asr"
DEFAULT_MODEL_DIR = ROOT / ".deps" / "models"


def _ffprobe_dur(path):
    exe = "ffprobe"
    try:
        out = subprocess.run(
            [exe, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nk=1:nw=1", str(path)],
            capture_output=True, text=True, timeout=60,
        )
        return round(float((out.stdout or "0").strip() or 0), 3)
    except Exception:
        return 0.0


def _decode(path, sr=16000):
    """自己用 ffmpeg 解成 float32 单声道，再交给模型。

    不走 faster-whisper 自带的 decode_audio（它用 av.open(metadata_errors=...)），
    新版 PyAV 已经删掉这个参数，一传就炸「open() got an unexpected keyword
    argument 'metadata_errors'」。解码这一步 ffmpeg 本来就比 PyAV 稳。
    """
    import numpy as np
    r = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-vn", "-ac", "1",
         "-ar", str(sr), "-f", "s16le", "-"],
        capture_output=True, timeout=1800,
    )
    if r.returncode != 0 or not r.stdout:
        raise RuntimeError("解码失败：%s" % (r.stderr or b"")[-200:].decode("utf-8", "replace"))
    return np.frombuffer(r.stdout, np.int16).astype(np.float32) / 32768.0


def _load(deps):
    """把 --target 装的包接进 sys.path，再 import faster_whisper。

    用 append 而不是 insert(0)：项目解释器自带的 numpy 等优先，避免 --target 里
    那份把主环境顶掉（版本不一致时 ctranslate2 会直接崩）。
    """
    deps = Path(deps)
    if deps.is_dir() and str(deps) not in sys.path:
        sys.path.append(str(deps))
    try:
        import faster_whisper  # noqa: F401
        from faster_whisper import WhisperModel  # noqa: F401
    except Exception as e:
        return None, None, "引擎没装好：%s（%s）" % (str(e)[:160], deps)
    return faster_whisper, WhisperModel, ""


def _engine_info(fw, deps, model_dir):
    return {
        "backend": "faster-whisper",
        "version": getattr(fw, "__version__", "?"),
        "deps": str(deps),
        "model_dir": str(model_dir),
    }


def check(deps, model_dir):
    fw, _wm, err = _load(deps)
    if err:
        print(json.dumps({"ok": False, "backend": "faster-whisper", "note": err,
                          "deps": str(deps), "model_dir": str(model_dir)},
                         ensure_ascii=False, indent=2))
        return 3
    have = []
    md = Path(model_dir)
    if md.is_dir():
        have = sorted(p.name for p in md.iterdir() if p.is_dir())
    doc = {"ok": True, "backend": "faster-whisper", "version": getattr(fw, "__version__", "?"),
           "deps": str(deps), "model_dir": str(model_dir), "cached_models": have,
           "note": ("已缓存 %d 个模型" % len(have)) if have else "引擎在，模型还没下（首次转写会下载）"}
    print(json.dumps(doc, ensure_ascii=False, indent=2))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default="")
    ap.add_argument("--out", default="")
    ap.add_argument("--model", default="small")
    ap.add_argument("--lang", default="zh")
    ap.add_argument("--deps", default=str(DEFAULT_DEPS))
    ap.add_argument("--model-dir", default=str(DEFAULT_MODEL_DIR))
    ap.add_argument("--beam", type=int, default=5)
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args(argv)

    if a.check:
        return check(a.deps, a.model_dir)

    if not a.src or not a.out:
        print(json.dumps({"ok": False, "note": "缺 --src / --out"}, ensure_ascii=False))
        return 2
    src = Path(a.src)
    if not src.is_file():
        print(json.dumps({"ok": False, "note": "源文件不存在：%s" % src}, ensure_ascii=False))
        return 2
    out = Path(a.out)
    if out.resolve().parent == src.resolve().parent:
        print(json.dumps({"ok": False, "note": "拒绝把产物写进源目录（只读支路）"},
                         ensure_ascii=False))
        return 2

    fw, WhisperModel, err = _load(a.deps)
    if err:
        print(json.dumps({"ok": False, "note": err}, ensure_ascii=False, indent=2))
        return 3

    # 镜像：只在用户没显式指定时补上，保证国内能下到模型
    os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    Path(a.model_dir).mkdir(parents=True, exist_ok=True)

    t0 = time.time()
    try:
        model = WhisperModel(a.model, device="cpu", compute_type="int8",
                             download_root=str(a.model_dir))
    except Exception as e:
        print(json.dumps({"ok": False, "note": "模型加载失败：%s" % str(e)[:300],
                          "hint": "HF_ENDPOINT=https://hf-mirror.com；或先把模型放到 %s"
                                  % a.model_dir}, ensure_ascii=False, indent=2))
        return 4

    try:
        audio = _decode(src)
    except Exception as e:
        print(json.dumps({"ok": False, "note": "解码出错：%s" % str(e)[:300]},
                         ensure_ascii=False, indent=2))
        return 5

    try:
        segs, info = model.transcribe(
            audio, language=(a.lang or None), beam_size=a.beam,
            vad_filter=True, vad_parameters={"min_silence_duration_ms": 300},
            condition_on_previous_text=False,
        )
        rows = []
        for i, s in enumerate(segs):
            text = (s.text or "").strip()
            if not text:
                continue
            dur = max(0.01, float(s.end) - float(s.start))
            chars = len([c for c in text if not c.isspace()])
            rows.append({
                "i": len(rows), "start": round(float(s.start), 3), "end": round(float(s.end), 3),
                "text": text, "chars": chars, "cps": round(chars / dur, 2),
            })
    except Exception as e:
        print(json.dumps({"ok": False, "note": "转写出错：%s" % str(e)[:300]},
                         ensure_ascii=False, indent=2))
        return 5

    doc = {
        "ok": True, "backend": "faster-whisper", "model": a.model,
        "lang": getattr(info, "language", a.lang),
        "lang_prob": round(float(getattr(info, "language_probability", 0) or 0), 3),
        "dur": _ffprobe_dur(src), "segments": rows,
        "elapsed_ms": int((time.time() - t0) * 1000),
        "engine": _engine_info(fw, a.deps, a.model_dir),
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(doc, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
