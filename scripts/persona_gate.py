#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""persona 支路门禁实验（P5）：一条脸 + 一句话，跑本地 MuseTalk，量“嘴到底动没动”。

为什么要有这个脚本：persona（数字人出镜）是三条支路里风险最高的一条——它不像
talk 那样只画图板，也不像 reverse 那样只读数，它要真跑 3.4GB 权重的口型模型。
按方案 v1 的约定，**先用单句做门禁**：能对上口型才立项，跑不动就明确不立项，
不要先写一整套 persona 流水线再发现机器带不动。

用法（都能省，默认用 MuseTalk 自带 demo 图 + 一句内置台词）：

    python scripts/persona_gate.py
    python scripts/persona_gate.py --face E:\\path\\face.png --text "这是要念的一句话"
    python scripts/persona_gate.py --face a.mp4 --audio b.wav --out output/_tests/persona-gate

产出（--out 目录下）：
    in.wav          合成/指定的音频
    result.mp4      MuseTalk 输出（原音频 + 重绘嘴部）
    frames/*.png    抽帧（用于算嘴部运动）
    gate.json       verdict / 运动量 / 耗时 / 失败原因，供报告与 registry 引用

判定口径（不靠肉眼看视频）：
    1) 输出 mp4 存在且时长与音频差 < 0.35s（口型模型常见的“吞尾”要拦住）
    2) 帧间差异的**重心落在画面下半部中间**（嘴在脸下半部），否则可能是整帧抖动
    3) 帧间平均差 > 0.6（0–255 灰度），且最大帧差 > 2.0
    三条全过才算 PASS；任何一条不过都写进 reasons，且退出码 1。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

# 兄弟工具目录（项目根的上一级）：MuseTalk 仓库与它的运行环境都在那里。
# 不写死盘符与用户名，项目挪盘/换机器只要保持同级布局就能跑；环境变量可覆盖。
AI_ROOT = ROOT.parent
MUSETALK_ROOT = Path(os.environ.get("MUSETALK_ROOT", str(AI_ROOT / "MuseTalk")))
MUSETALK_PY = Path(os.environ.get("MUSETALK_PYTHON", str(AI_ROOT / "lipsync-env" / "python.exe")))
DEFAULT_FACE = MUSETALK_ROOT / "assets" / "demo" / "man" / "man.png"
DEFAULT_TEXT = "凌晨四点，鉴定中心的走廊里只剩一盏灯。"
DEFAULT_VOICE = "zh-CN-YunxiNeural"

# 判定阈值（本机 GTX 1060 6G 标定，见 docs/P5-persona门禁实验.md）
DIFF_MEAN_MIN = 0.6
DIFF_MAX_MIN = 2.0
DUR_TOL = 0.35


def log(msg):
    print(msg, flush=True)


def run(cmd, cwd=None, timeout=3600):
    return subprocess.run([str(c) for c in cmd], cwd=str(cwd) if cwd else None,
                          capture_output=True, text=True, timeout=timeout)


def ffprobe_dur(p):
    r = run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", p], timeout=60)
    try:
        return float((r.stdout or "").strip())
    except Exception:
        return 0.0


def tts(text, out_wav, voice=DEFAULT_VOICE, rate="+18%"):
    """edge-tts 一句话；失败抛错（门禁实验不接受静音假成功）。"""
    import asyncio
    try:
        import edge_tts
    except Exception:
        import site
        site.addsitedir(site.getusersitepackages())
        import edge_tts
    mp3 = str(out_wav) + ".mp3"

    async def _go():
        c = edge_tts.Communicate(text, voice, rate=rate)
        await c.save(mp3)

    asyncio.run(_go())
    r = run(["ffmpeg", "-y", "-v", "error", "-i", mp3, "-ar", "16000", "-ac", "1", out_wav], timeout=120)
    Path(mp3).unlink(missing_ok=True)
    if r.returncode != 0 or not Path(out_wav).is_file():
        raise RuntimeError("TTS 转 wav 失败：%s" % (r.stderr or "")[-200:])
    return ffprobe_dur(out_wav)


def extract_frames(mp4, out_dir, fps=5, w=360):
    out_dir.mkdir(parents=True, exist_ok=True)
    r = run(["ffmpeg", "-y", "-v", "error", "-i", mp4,
             "-vf", "fps=%d,scale=%d:-2" % (fps, w),
             str(out_dir / "%03d.png")], timeout=180)
    if r.returncode != 0:
        raise RuntimeError("抽帧失败：%s" % (r.stderr or "")[-200:])
    return sorted(out_dir.glob("*.png"))


def mouth_motion(frames):
    """返回 (mean_diff, max_diff, cx_ratio, cy_ratio, n_pairs)。

    只比相邻帧：静态底图 + 只重绘嘴部时，差异只可能来自嘴。
    重心用“差异加权坐标”算，落在画面下半部中间才像嘴。
    """
    import numpy as np
    from PIL import Image

    arrs = []
    for p in frames:
        with Image.open(p) as im:
            arrs.append(np.asarray(im.convert("L"), dtype=np.float32))
    if len(arrs) < 3:
        return 0.0, 0.0, 0.0, 0.0, 0
    h, w = arrs[0].shape
    diffs, sums, wsum = [], [], None
    for a, b in zip(arrs, arrs[1:]):
        d = np.abs(b - a)
        diffs.append(float(d.mean()))
        sums.append(float(d.max()))
        wsum = d if wsum is None else wsum + d
    tot = float(wsum.sum()) or 1.0
    ys, xs = np.nonzero(wsum > 8.0)          # 只统计明显变化的像素
    if len(xs) == 0:
        return sum(diffs) / len(diffs), max(sums), 0.0, 0.0, len(diffs)
    weights = wsum[ys, xs]
    cx = float((xs * weights).sum() / weights.sum()) / w
    cy = float((ys * weights).sum() / weights.sum()) / h
    return sum(diffs) / len(diffs), max(sums), cx, cy, len(diffs)


def build_cfg(work, face, audio):
    cfg = {"gate": {"video_path": str(Path(face).resolve()),
                    "audio_path": str(Path(audio).resolve()),
                    "bbox_shift": 0}}
    p = work / "tasks.json"
    p.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def muse_infer(work, cfg_path, result_dir, log_path=None, float16=False):
    """跑 MuseTalk 推理，**实时**把子进程输出落到 muse.log。

    早先用 capture_output 一次性收，进程卡住时完全瞎——这次改成逐行 tee：
    既能看见它走到哪一步（导入 / 加载权重 / 逐帧推理），也能事后留证。
    顺带每 30s 打一行心跳，避免“以为挂了其实在跑”。
    """
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    env.setdefault("PYTHONIOENCODING", "utf-8")
    log_path = Path(log_path or (Path(result_dir).parent / "muse.log"))
    t0 = time.time()
    cmd = [str(MUSETALK_PY), "-u", "-m", "scripts.inference",
           "--inference_config", str(cfg_path),
           "--result_dir", str(result_dir), "--batch_size", "4"]
    if float16:
        cmd.append("--use_float16")
    with open(log_path, "w", encoding="utf-8", errors="replace") as fh:
        p = subprocess.Popen(cmd, cwd=str(MUSETALK_ROOT), env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, encoding="utf-8", errors="replace", bufsize=1)
        last_beat = t0
        assert p.stdout is not None
        for line in p.stdout:
            fh.write(line)
            fh.flush()
            s = line.rstrip()
            if s:
                log("  | " + s[:160])
            now = time.time()
            if now - last_beat >= 30:
                last_beat = now
                log("  …仍在跑 %.0fs" % (now - t0))
        p.wait(timeout=3600)
    dt = time.time() - t0
    outs = sorted(Path(result_dir).glob("*.mp4"))
    tail = ""
    try:
        tail = "\n".join(Path(log_path).read_text(encoding="utf-8", errors="replace").splitlines()[-20:])
    except Exception:
        pass

    class _R:
        returncode = p.returncode
        stdout = tail
        stderr = ""

    return (outs[0] if outs else None), dt, _R()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--face", default=str(DEFAULT_FACE), help="一张正脸图，或一段正脸视频")
    ap.add_argument("--text", default=DEFAULT_TEXT)
    ap.add_argument("--audio", default="", help="给了就直接用，不跑 TTS")
    ap.add_argument("--voice", default=DEFAULT_VOICE)
    ap.add_argument("--out", default=str(ROOT / "output" / "_tests" / "persona-gate"))
    ap.add_argument("--float16", action="store_true",
                    help="给 MuseTalk 传 --use_float16（6G 显存必开，省一半显存、也快一倍）")
    a = ap.parse_args()

    out = Path(a.out)
    work = out / "work"
    work.mkdir(parents=True, exist_ok=True)
    res_dir = out / "result"
    res_dir.mkdir(parents=True, exist_ok=True)

    gate = {"face": str(a.face), "text": a.text, "verdict": "FAIL", "reasons": []}
    log("== persona 门禁实验 ==")
    log("脸：%s" % a.face)
    if not Path(a.face).is_file():
        gate["reasons"].append("脸文件不存在：%s" % a.face)
        _dump(out, gate)
        return 1
    if not MUSETALK_PY.is_file():
        gate["reasons"].append("MuseTalk 解释器缺失：%s" % MUSETALK_PY)
        _dump(out, gate)
        return 1

    wav = out / "in.wav"
    if a.audio:
        wav = Path(a.audio)
        if not wav.is_file():
            gate["reasons"].append("音频不存在：%s" % a.audio)
            _dump(out, gate)
            return 1
        gate["audio_sec"] = round(ffprobe_dur(wav), 3)
    else:
        try:
            gate["audio_sec"] = round(tts(a.text, wav, a.voice), 3)
            log("TTS 完成：%.2fs（%s）" % (gate["audio_sec"], wav))
        except Exception as e:
            gate["reasons"].append("TTS 失败：%s" % e)
            _dump(out, gate)
            return 1
    if (gate.get("audio_sec") or 0) < 1.0:
        gate["reasons"].append("音频太短（%.2fs），量不出运动" % (gate.get("audio_sec") or 0))
        _dump(out, gate)
        return 1

    cfg_path = build_cfg(work, a.face, wav)
    log("MuseTalk 推理中（第一次要加载 3.4GB 权重 + 本机 scipy/librosa 导入很慢，耐心等）…")
    mp4, dt, r = muse_infer(work, cfg_path, res_dir, log_path=out / "muse.log",
                            float16=a.float16)
    gate["infer_sec"] = round(dt, 1)
    if mp4 is None:
        tail = (r.stderr or r.stdout or "")[-800:]
        gate["reasons"].append("MuseTalk 没产出 mp4")
        gate["muse_tail"] = tail
        log("失败，日志尾部：\n" + tail)
        _dump(out, gate)
        return 1

    gate["result_mp4"] = str(mp4)
    gate["result_sec"] = round(ffprobe_dur(mp4), 3)
    log("产出：%s（%.2fs，耗时 %.0fs）" % (mp4, gate["result_sec"], dt))

    frames = extract_frames(mp4, out / "frames")
    mean_d, max_d, cx, cy, pairs = mouth_motion(frames)
    gate.update({"frames": len(frames), "pairs": pairs,
                 "diff_mean": round(mean_d, 3), "diff_max": round(max_d, 3),
                 "cx": round(cx, 3), "cy": round(cy, 3)})

    if abs((gate["result_sec"] or 0) - (gate.get("audio_sec") or 0)) > DUR_TOL:
        gate["reasons"].append("音画时长差 %.2fs（>%.2f）" % (
            abs((gate["result_sec"] or 0) - (gate.get("audio_sec") or 0)), DUR_TOL))
    if mean_d < DIFF_MEAN_MIN:
        gate["reasons"].append("帧间平均差 %.2f 太小（<%.1f），嘴基本没动" % (mean_d, DIFF_MEAN_MIN))
    if max_d < DIFF_MAX_MIN:
        gate["reasons"].append("最大帧差 %.2f 太小（<%.1f）" % (max_d, DIFF_MAX_MIN))
    if not (0.30 <= cx <= 0.70 and cy >= 0.45):
        gate["reasons"].append("运动重心 (%.2f, %.2f) 不在画面下半部中间，可能整帧抖" % (cx, cy))

    gate["verdict"] = "PASS" if not gate["reasons"] else "FAIL"
    _dump(out, gate)
    log("")
    log("结论：%s" % gate["verdict"])
    log("  帧间平均差 %.2f / 最大 %.2f，重心 x=%.2f y=%.2f（%d 对帧）"
        % (mean_d, max_d, cx, cy, pairs))
    log("  音频 %.2fs → 成片 %.2fs，推理 %.0fs" % (gate.get("audio_sec") or 0,
                                                   gate.get("result_sec") or 0, dt))
    for x in gate["reasons"]:
        log("  ✗ " + x)
    return 0 if gate["verdict"] == "PASS" else 1


def _dump(out, gate):
    (out / "gate.json").write_text(json.dumps(gate, ensure_ascii=False, indent=2),
                                   encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
