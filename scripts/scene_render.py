#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Chromium 场景渲染器（POC）：把 HTML/Canvas 场景逐帧截成 PNG，再与语音合成 MP4。

为什么走这条路：talk 支路现在的图板是 PIL 画的静态图 + Ken Burns，动不起来，也做不了
"Vox / Kurzgesagt 那种运动图形"。本机没有 playwright/puppeteer 依赖包，也没有 npm 网络，
但**系统 Chrome 的无头截图是通的**，所以用最朴素的方式驱动：

    每一帧 = 一次 `chrome --headless --screenshot`，时间由 URL 参数 `?t=` 传入，
    页面渲染成**时间的纯函数**（不用 rAF），因此帧与帧之间绝对可复现、可并行。

用法：
    python scripts/scene_render.py --audio output/_tests/persona-gate-demo/in.wav \
        --out output/_tests/chrome-scene --fps 30 --size 1080x1920

产出：
    <out>/scene.html        本次渲染用的场景（自包含，无外链）
    <out>/frames/%05d.png   逐帧 PNG
    <out>/scene.mp4         与音频合成的成片
"""
from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def find_chrome():
    """找本机 Chrome 可执行文件；找不到返回 None。

    为什么不再写死路径：原来钉的是某个用户目录下的 chrome.exe，换台机器
    （或换用户）就必然失败，而失败点是"T4 渲到一半才报错"。这里按
    环境变量 → 常见安装位置 → PATH 的顺序找，Windows / macOS / Linux 都覆盖。
    `SHUOHAO_CHROME` / `CHROME_PATH` 可显式指定（便携版、绿色版、多版本共存时用）。
    """
    cands = [os.environ.get("SHUOHAO_CHROME"), os.environ.get("CHROME_PATH")]
    local = os.environ.get("LOCALAPPDATA") or ""
    pf = os.environ.get("PROGRAMFILES") or r"C:\Program Files"
    pf86 = os.environ.get("PROGRAMFILES(X86)") or r"C:\Program Files (x86)"
    if local:
        cands.append(str(Path(local) / "Google" / "Chrome" / "Application" / "chrome.exe"))
    cands += [
        str(Path(pf) / "Google" / "Chrome" / "Application" / "chrome.exe"),
        str(Path(pf86) / "Google" / "Chrome" / "Application" / "chrome.exe"),
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/usr/bin/google-chrome", "/usr/bin/google-chrome-stable",
        "/usr/bin/chromium", "/usr/bin/chromium-browser",
    ]
    for c in cands:
        if c and Path(c).is_file():
            return Path(c)
    from shutil import which
    for name in ("chrome", "google-chrome", "chromium"):
        p = which(name)
        if p:
            return Path(p)
    return None


CHROME = find_chrome()

HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<style>html,body{margin:0;padding:0;background:#0B0D10;overflow:hidden}</style>
</head><body>
<canvas id="c" width="__W__" height="__H__"></canvas>
<script>
const W = __W__, H = __H__, DUR = __DUR__;
const AMP = __AMP__;                       // 每帧的音频能量 0..1
const KICKER = __KICKER__;
const TITLE  = __TITLE__;
const CAPTION= __CAPTION__;

const cv = document.getElementById('c');
const g = cv.getContext('2d');
const FONT_SERIF = 'Georgia, "SimSun", "Songti SC", serif';
const FONT_SANS  = '"Microsoft YaHei", "PingFang SC", system-ui, sans-serif';

// 稳定伪随机：同一个 i 永远同一个值，保证帧可复现
function rnd(i){ const x = Math.sin(i * 12.9898) * 43758.5453; return x - Math.floor(x); }

function drawAt(t){
  const p = Math.min(1, Math.max(0, t / DUR));
  // 底：竖向渐变 + 细网格
  const bg = g.createLinearGradient(0, 0, 0, H);
  bg.addColorStop(0, '#0C0F14'); bg.addColorStop(0.55, '#0B0D10'); bg.addColorStop(1, '#07080B');
  g.fillStyle = bg; g.fillRect(0, 0, W, H);
  g.strokeStyle = 'rgba(255,255,255,0.035)'; g.lineWidth = 1;
  const step = W / 12;
  for (let x = step; x < W; x += step){ g.beginPath(); g.moveTo(x, 0); g.lineTo(x, H); g.stroke(); }

  const M = Math.round(W * 0.083);              // 统一页边距
  const accent = '#E8C07D';                     // 暖金（悬疑档案感）

  // 顶部 kicker
  g.globalAlpha = Math.min(1, t / 0.35);
  g.fillStyle = accent; g.font = `600 ${Math.round(W*0.021)}px ${FONT_SANS}`;
  g.textBaseline = 'top';
  g.fillText(KICKER.split('').join(' '), M, M);

  // 右上角时间码
  const sec = Math.floor(t), fr = Math.floor((t - sec) * 100);
  g.textAlign = 'right';
  g.fillStyle = 'rgba(255,255,255,0.40)';
  g.font = `500 ${Math.round(W*0.019)}px ${FONT_SANS}`;
  g.fillText(`00:${String(sec).padStart(2,'0')}.${String(fr).padStart(2,'0')}`, W - M, M);
  g.textAlign = 'left';

  // 大标题：入场 0.15–0.75s
  const k = Math.min(1, Math.max(0, (t - 0.15) / 0.6));
  const ease = 1 - Math.pow(1 - k, 3);
  g.save();
  g.globalAlpha = ease;
  g.translate(0, (1 - ease) * H * 0.035);
  g.fillStyle = '#F4F1EA';
  g.font = `700 ${Math.round(W*0.155)}px ${FONT_SERIF}`;
  g.fillText(TITLE, M, H * 0.30);
  g.restore();

  // 标题下划线（跟随入场生长）
  g.globalAlpha = ease; g.fillStyle = accent;
  g.fillRect(M, H * 0.30 + Math.round(W*0.155) * 1.32, Math.round(W * 0.30 * ease), Math.max(2, Math.round(H*0.0022)));
  g.globalAlpha = 1;

  // 音频条：每帧一根，最新在右，历史向左推
  const fi = Math.round(t * __FPS__);
  const bars = 56, bw = W * 0.0085, gap = bw * 0.75;
  const totalW = bars * (bw + gap);
  const bx0 = (W - totalW) / 2;
  const baseY = H * 0.72, maxH = H * 0.16;
  for (let i = 0; i < bars; i++){
    const idx = Math.max(0, fi - (bars - 1 - i));
    let a = AMP[Math.min(AMP.length - 1, idx)] || 0;
    a = Math.pow(a, 0.75) * (0.55 + 0.45 * rnd(i * 7 + 3));
    const hh = Math.max(maxH * 0.035, a * maxH);
    const x = bx0 + i * (bw + gap);
    g.fillStyle = i > bars - 6 ? accent : 'rgba(232,192,125,' + (0.28 + 0.55 * a) + ')';
    g.fillRect(x, baseY - hh / 2, bw, hh);
  }

  // 字幕：打字机（1.0s 起，逐字）
  const typed = Math.max(0, Math.min(CAPTION.length, Math.floor((t - 1.0) / 0.055)));
  if (typed > 0){
    g.fillStyle = 'rgba(244,241,234,0.90)';
    g.font = `500 ${Math.round(W*0.042)}px ${FONT_SANS}`;
    g.fillText(CAPTION.slice(0, typed), M, H * 0.83);
  }

  // 底部进度线
  const pw = (W - 2 * M) * p;
  g.fillStyle = 'rgba(255,255,255,0.10)';
  g.fillRect(M, H - M * 0.62, W - 2 * M, Math.max(2, Math.round(H*0.0018)));
  g.fillStyle = accent;
  g.fillRect(M, H - M * 0.62, pw, Math.max(2, Math.round(H*0.0018)));

  // 暗角
  const vg = g.createRadialGradient(W/2, H*0.45, W*0.20, W/2, H*0.45, W*0.95);
  vg.addColorStop(0, 'rgba(0,0,0,0)'); vg.addColorStop(1, 'rgba(0,0,0,0.55)');
  g.fillStyle = vg; g.fillRect(0, 0, W, H);
}

const q = new URLSearchParams(location.search);
window.drawAt = drawAt;                    // 给 playwright 逐帧调用用
drawAt(parseFloat(q.get('t') || '0'));
</script></body></html>
"""


def amp_envelope(wav: Path, fps: int, dur: float) -> list[float]:
    """用 ffmpeg 解成 8k 单声道 s16 再算逐帧 RMS（不依赖 numpy/audioop）。"""
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(wav), "-ac", "1", "-ar", "8000",
                          "-f", "s16le", "-"], capture_output=True, check=True).stdout
    import array
    samples = array.array("h")
    samples.frombytes(raw[:len(raw) // 2 * 2])
    win = 8000 // fps
    n = max(1, int(math.ceil(dur * fps)))
    out = []
    for i in range(n):
        seg = samples[i * win:(i + 1) * win]
        if not seg:
            out.append(0.0)
            continue
        ss = 0
        for s in seg:
            ss += s * s
        out.append(math.sqrt(ss / len(seg)) / 32768.0)
    peak = max(out) or 1.0
    return [round(min(1.0, v / peak), 4) for v in out]


def build_html(out_dir: Path, w: int, h: int, dur: float, fps: int, amp: list[float],
               kicker: str, title: str, caption: str) -> Path:
    html = (HTML
            .replace("__W__", str(w)).replace("__H__", str(h))
            .replace("__DUR__", f"{dur:.3f}").replace("__FPS__", str(fps))
            .replace("__AMP__", json.dumps(amp))
            .replace("__KICKER__", json.dumps(kicker, ensure_ascii=False))
            .replace("__TITLE__", json.dumps(title, ensure_ascii=False))
            .replace("__CAPTION__", json.dumps(caption, ensure_ascii=False)))
    p = out_dir / "scene.html"
    p.write_text(html, encoding="utf-8")
    return p


def render_frames(html: Path, frames_dir: Path, w: int, h: int, fps: int, dur: float) -> list[Path]:
    """慢通道：每帧冷启动一次 Chrome（无依赖，但约 8–11 秒一帧，只留作兜底）。"""
    frames_dir.mkdir(parents=True, exist_ok=True)
    for old in frames_dir.glob("*.png"):
        old.unlink()
    n = max(1, int(round(dur * fps)))
    url = html.resolve().as_uri()
    t0 = time.time()
    saved = []
    for i in range(n):
        t = i / fps
        dst = frames_dir / f"{i:05d}.png"
        subprocess.run([str(CHROME), "--headless=new", "--disable-gpu", "--no-sandbox",
                        "--hide-scrollbars", "--force-device-scale-factor=1",
                        "--default-background-color=00000000",
                        f"--window-size={w},{h}", "--virtual-time-budget=120",
                        f"--screenshot={dst}", f"{url}?t={t:.4f}"],
                       capture_output=True)
        if not dst.is_file():
            raise RuntimeError("第 %d 帧没截出来：t=%.3f" % (i, t))
        saved.append(dst)
        if i % 15 == 0:
            print("  帧 %d/%d  已用 %.1fs" % (i + 1, n, time.time() - t0), flush=True)
    print("  帧渲染完成：%d 帧 / %.1fs（%.2fs 一帧）" % (n, time.time() - t0, (time.time() - t0) / n), flush=True)
    return saved


def render_frames_pw(html: Path, frames_dir: Path, w: int, h: int, fps: int, dur: float,
                     shot: str = "jpg") -> str:
    """快通道：playwright 复用同一个 Chrome。PNG 约 250ms/帧，JPEG 约 80ms/帧。"""
    js = ROOT / "scripts" / "scene_render_pw.js"
    if not js.is_file():
        raise RuntimeError("缺 %s" % js)
    r = subprocess.run(["node", str(js), "--html", str(html), "--out", str(frames_dir),
                        "--fps", str(fps), "--dur", f"{dur:.3f}", "--size", "%dx%d" % (w, h),
                        "--shot", shot],
                       capture_output=True, text=True)
    for line in (r.stdout or "").splitlines():
        print(line, flush=True)
    if r.returncode != 0:
        raise RuntimeError("playwright 渲染失败：" + ((r.stderr or r.stdout or "")[-400:]))
    return "png" if shot == "png" else "jpg"


def mux(frames_dir: Path, wav: Path, out_mp4: Path, fps: int, ext: str = "png") -> None:
    cmd = ["ffmpeg", "-y", "-v", "error", "-framerate", str(fps),
           "-i", str(frames_dir / ("%05d." + ext)), "-i", str(wav),
           "-c:v", "libx264", "-preset", "medium", "-crf", "18",
           "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-shortest", str(out_mp4)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("合成失败：" + (r.stderr or "")[-300:])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--audio", required=True)
    ap.add_argument("--out", default=str(ROOT / "output" / "_tests" / "chrome-scene"))
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--size", default="1080x1920")
    ap.add_argument("--kicker", default="声纹追凶 · 第一章")
    ap.add_argument("--title", default="凌晨四点")
    ap.add_argument("--caption", default="鉴定中心的走廊里只剩一盏灯")
    ap.add_argument("--renderer", choices=("playwright", "chrome"), default="playwright",
                    help="playwright=复用同一个 Chrome（快）；chrome=每帧冷启动（兜底）")
    ap.add_argument("--shot", choices=("jpg", "png"), default="jpg",
                    help="playwright 截图格式：jpg 约 80ms/帧，png 约 250ms/帧")
    a = ap.parse_args()

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    w, h = (int(x) for x in a.size.lower().split("x"))
    wav = Path(a.audio)
    dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                               "-of", "default=nw=1:nk=1", str(wav)],
                              capture_output=True, text=True).stdout.strip())
    print("音频 %.3fs，画幅 %dx%d，%d fps → 预计 %d 帧" % (dur, w, h, a.fps, round(dur * a.fps)), flush=True)

    amp = amp_envelope(wav, a.fps, dur)
    html = build_html(out, w, h, dur, a.fps, amp, a.kicker, a.title, a.caption)
    print("场景已生成：%s（音频包络 %d 点）" % (html, len(amp)), flush=True)
    if a.renderer == "playwright":
        ext = render_frames_pw(html, out / "frames", w, h, a.fps, dur, shot=a.shot)
    else:
        render_frames(html, out / "frames", w, h, a.fps, dur)
        ext = "png"
    mp4 = out / "scene.mp4"
    mux(out / "frames", wav, mp4, a.fps, ext=ext)
    print("成片：%s（%.2f MB）" % (mp4, mp4.stat().st_size / 1048576), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
