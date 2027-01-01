#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""数字人形象库（伪口播）：静态形象 + 口型微动。

为什么走这条路
--------------
MuseTalk 那条门禁没过（改动过的 fork 嘴唇不张合，帧间均差 0.147/0.296 对阈值 0.6）。
硬啃模型要先修对齐层或换 ≥12G 显存的机器，两件都不是这一批能定的。于是按原方案退到
「静态形象 + 口型微动」：形象是**画出来的**，嘴开合由**音频包络**驱动——不跑任何生成模型，
逐帧确定性，口型必然与声音对齐（对齐由算法保证，不是碰巧对上）。

三条边界（写在这里，也写在画面上）
----------------------------------
1. **不是真人**。形象是程序化绘制的示意人像，画面上常驻「示意 · 非真人」角标。
2. **不换脸**。不带任何真人照片、不做人脸替换。
3. **确定性**。同一 t 同一嘴开度，帧可复现；包络来自音频本身，不随机抖动。

对外三个入口
------------
    PERSONAS                        内置形象表（六套）
    envelope(wav, fps, total)       音频 → 每帧嘴开度（0..1）
    render_clip(pid, wav, out_mp4)  渲一整条试片（mp4 带音轨），返回取证字典
"""
from __future__ import annotations

import json
import math
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path

try:
    from PIL import Image, ImageDraw, ImageFilter, ImageFont
except Exception as _e:  # pragma: no cover
    Image = None
    _PIL_ERR = _e

ROOT = Path(__file__).resolve().parent.parent.parent  # webapp/lanes -> 项目根
FONT_CANDIDATES = [
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
]

# 六套形象。三件事分开写：脸型、发型、配件；颜色只给主色与强调色两个。
# 这样"再加一套"只是加一条，不是加一段绘制代码。
PERSONAS = [
    {"id": "archivist", "name": "档案员", "face": "square", "hair": "short", "glasses": True,
     "skin": "#cbb7a6", "hair_color": "#2b2f36", "coat": "#3d4550", "accent": "#c9a227",
     "note": "方脸、短发、细框眼镜；冷灰外套配琥珀领线"},
    {"id": "narrator", "name": "旁白者", "face": "oval", "hair": "cap", "glasses": False,
     "skin": "#d7c2ae", "hair_color": "#1f2937", "coat": "#243244", "accent": "#39c2d7",
     "note": "椭圆脸、压檐帽；深蓝外套配青色领线"},
    {"id": "nightshift", "name": "夜班", "face": "oval", "hair": "long", "glasses": False,
     "skin": "#c9b3a4", "hair_color": "#33202e", "coat": "#2d2438", "accent": "#a06bd0",
     "note": "长发剪影、椭圆脸；暗紫外套配淡紫领线"},
    {"id": "witness", "name": "见证者", "face": "round", "hair": "short", "glasses": True,
     "skin": "#e0c6ae", "hair_color": "#3a2c24", "coat": "#4a3b2e", "accent": "#e0a458",
     "note": "圆脸、短发、粗框；暖褐外套配琥珀领线"},
    {"id": "anchor", "name": "播报", "face": "square", "hair": "short", "glasses": False,
     "skin": "#d3bda9", "hair_color": "#20262e", "coat": "#1e3a3c", "accent": "#4ec9a7",
     "note": "硬朗下颌、短发；深青外套配薄荷领线"},
    {"id": "scribe", "name": "速记", "face": "round", "hair": "bun", "glasses": False,
     "skin": "#dcc4ad", "hair_color": "#3b2a22", "coat": "#3a3226", "accent": "#d97757",
     "note": "圆脸、盘发；墨褐外套配陶土领线"},
]

BY_ID = {p["id"]: p for p in PERSONAS}


_FONT_CACHE = {}


def _font(size):
    """字体按字号缓存。

    为什么要缓存：`ImageFont.truetype` 每次都要打开并解析字体文件（这机器上的中文字体
    二十几兆），一帧要三次；155 帧就是四百多次开文件——实测这一项比画图本身还贵。
    """
    key = int(size)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    for c in FONT_CANDIDATES:
        if Path(c).is_file():
            try:
                f = ImageFont.truetype(c, key)
                _FONT_CACHE[key] = f
                return f
            except Exception:
                continue
    f = ImageFont.load_default()
    _FONT_CACHE[key] = f
    return f


def library():
    """给界面/接口用的形象库清单（不含任何本机路径）。"""
    return {"count": len(PERSONAS), "note": "静态形象 + 口型微动，非真人",
            "items": [dict(p) for p in PERSONAS]}


# P166：工具路径走 media.base 的进程级缓存（裸 shutil.which 每调一次就遍历一遍 PATH）。
try:  # scripts/ 不在路径里时退回原实现
    from media.base import which_cached as _which
except Exception:  # noqa: BLE001
    _which = shutil.which


def _win():
    exe = _which("ffmpeg")
    if exe:
        return exe
    # 兄弟工具目录里的便携版（项目根的上一级），不写死盘符与用户名
    for c in (str(ROOT.parent / "OpenMontage" / "tools" / "ffmpeg" / "ffmpeg.exe"),):
        if Path(c).is_file():
            return c
    return "ffmpeg"


def read_wav_mono(path):
    """16 位单声道 wav → (样本列表, 采样率)。不是这种格式就先过一遍 ffmpeg。"""
    path = Path(path)
    try:
        with wave.open(str(path), "rb") as w:
            ok = (w.getnchannels() == 1 and w.getsampwidth() == 2)
            if ok:
                rate = w.getframerate()
                raw = w.readframes(w.getnframes())
                import array
                arr = array.array("h")
                arr.frombytes(raw)
                return list(arr), rate
    except Exception:
        pass
    tmp = Path(tempfile.mkdtemp(prefix="p163wav_")) / "a.wav"
    subprocess.run([_win(), "-y", "-hide_banner", "-loglevel", "error", "-i", str(path),
                    "-ac", "1", "-ar", "16000", "-acodec", "pcm_s16le", str(tmp)], check=True)
    with wave.open(str(tmp), "rb") as w:
        import array
        arr = array.array("h")
        arr.frombytes(w.readframes(w.getnframes()))
        rate = w.getframerate()
    shutil.rmtree(tmp.parent, ignore_errors=True)
    return list(arr), rate


def envelope(wav, fps=30, total=None, lo=0.12, hi=1.0):
    """音频 → 每帧嘴开度。

    三步：分帧算 RMS → 按 95 分位归一（不吃单个爆音）→ 指数平滑（嘴不会一格一跳）。
    0 对应闭嘴（不是张一半），所以最后映射到 [lo, hi] 而不是 [0,1]。
    """
    samples, rate = read_wav_mono(wav)
    dur = len(samples) / float(rate or 16000)
    total = float(total or dur)
    n = max(1, int(round(total * fps)))
    win = max(1, int(round(rate / float(fps))))
    raw = []
    for i in range(n):
        a = int(i * win)
        b = min(len(samples), a + win)
        if b <= a:
            raw.append(0.0)
            continue
        s = 0
        for v in samples[a:b]:
            s += v * v
        raw.append(math.sqrt(s / (b - a)))
    if not raw:
        return [lo] * n, {"dur": dur, "rate": rate, "peak_p95": 0.0, "speech_ratio": 0.0}
    ordered = sorted(raw)
    p95 = ordered[int(len(ordered) * 0.95) - 1] or 0.0
    norm = [min(1.0, (v / p95) if p95 else 0.0) for v in raw]
    # 平滑：alpha 0.55 —— 再小嘴就黏住不动，再大就开始抽筋
    sm = []
    prev = 0.0
    for v in norm:
        prev = prev + (v - prev) * 0.55
        sm.append(prev)
    out = [lo + (hi - lo) * (v ** 0.75) for v in sm]
    loud = sum(1 for v in norm if v > 0.18) / float(n)
    return out, {"dur": dur, "rate": rate, "peak_p95": round(p95, 1),
                 "speech_ratio": round(loud, 3), "raw": [round(v, 3) for v in norm],
                 "smoothed": [round(v, 3) for v in sm]}


def _pearson(a, b):
    n = min(len(a), len(b))
    if n < 3:
        return 0.0
    ma = sum(a[:n]) / n
    mb = sum(b[:n]) / n
    num = sum((a[i] - ma) * (b[i] - mb) for i in range(n))
    da = math.sqrt(sum((a[i] - ma) ** 2 for i in range(n)))
    db = math.sqrt(sum((b[i] - mb) ** 2 for i in range(n)))
    return 0.0 if not da or not db else num / (da * db)


def _hex(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def _mix(c1, c2, k):
    a, b = _hex(c1) if isinstance(c1, str) else c1, _hex(c2) if isinstance(c2, str) else c2
    return tuple(int(a[i] + (b[i] - a[i]) * k) for i in range(3))


def _shade(c, k):
    """k<0 变暗，k>0 变亮。"""
    base = _hex(c) if isinstance(c, str) else c
    if k < 0:
        return _mix(base, (0, 0, 0), -k)
    return _mix(base, (255, 255, 255), k)


_BG_CACHE = {}


def _background(p, size):
    """背景只算一次。每帧现算一次 90px 半径的高斯模糊，240 帧就是白烧十几秒。"""
    key = (p["id"], size)
    if key in _BG_CACHE:
        return _BG_CACHE[key]
    W, H = size
    base = Image.new("RGB", (W, H), _shade(p["coat"], -0.82))
    glow = Image.new("RGB", (W, H), _shade(p["coat"], -0.82))
    gd = ImageDraw.Draw(glow)
    cx, cy = W // 2, int(H * 0.34)
    for r, k in ((int(W * 0.95), 0.10), (int(W * 0.62), 0.16), (int(W * 0.34), 0.22)):
        gd.ellipse([cx - r, cy - r, cx + r, cy + r], fill=_mix(p["coat"], p["accent"], k))
    img = Image.blend(base, glow.filter(ImageFilter.GaussianBlur(W // 12)), 0.85)
    _BG_CACHE[key] = img
    return img


def draw_frame(p, t, mouth, blink=0.0, size=(1080, 1920)):
    """画一帧。mouth 0..1 是嘴开度，blink 0..1 是闭眼程度。"""
    W, H = size
    img = _background(p, size).copy()
    d = ImageDraw.Draw(img)

    # 呼吸：整块人像随 t 上下 2px（不是抖动，是慢呼吸）
    br = math.sin(t * 2 * math.pi * 0.22) * 2.0

    # 身体：肩线一条圆角梯形，领口压一条强调色
    sw = int(W * 0.62)
    top = int(H * 0.60 + br)
    body = [W // 2 - sw // 2, top, W // 2 + sw // 2, H + 40]
    d.rounded_rectangle(body, radius=int(W * 0.10), fill=_hex(p["coat"]))
    d.polygon([(W // 2 - int(W * 0.10), top + 6), (W // 2, top + int(H * 0.055)),
               (W // 2 + int(W * 0.10), top + 6), (W // 2, top + int(H * 0.10))],
              fill=_shade(p["coat"], -0.35))
    d.line([(W // 2 - int(W * 0.10), top + 8), (W // 2, top + int(H * 0.058)),
            (W // 2 + int(W * 0.10), top + 8)], fill=_hex(p["accent"]), width=max(3, W // 260))

    # 颈
    nw = int(W * 0.13)
    d.rounded_rectangle([W // 2 - nw, top - int(H * 0.065), W // 2 + nw, top + 8],
                        radius=int(W * 0.03), fill=_shade(p["skin"], -0.22))

    # 头：三种脸型
    hw = int(W * (0.198 if p["face"] != "round" else 0.216))
    hh = int(W * (0.252 if p["face"] != "round" else 0.244))
    hcx, hcy = W // 2, int(H * 0.40 + br)
    box = [hcx - hw, hcy - hh, hcx + hw, hcy + hh]
    rad = int(hw * (0.98 if p["face"] == "round" else (0.55 if p["face"] == "square" else 0.86)))
    d.rounded_rectangle(box, radius=rad, fill=_hex(p["skin"]))

    # 头发：短发/长发/帽子/盘发
    hc = _hex(p["hair_color"])
    if p["hair"] in ("short", "long", "bun"):
        # 头顶一顶发：椭圆贴着头的上沿、宽度约等于头宽，露额头——盖到眼睛就是头盔
        d.ellipse([box[0] - int(hw * 0.04), box[1] - int(hh * 0.10),
                   box[2] + int(hw * 0.04), box[1] + int(hh * 0.50)], fill=hc)
        if p["hair"] != "short":
            for sx in (box[0] - int(hw * 0.09), box[2] - int(hw * 0.31)):
                d.rounded_rectangle([sx, box[1] + int(hh * 0.30), sx + int(hw * 0.40),
                                     box[3] - int(hh * 0.16)], radius=int(hw * 0.18), fill=hc)
            if p["hair"] == "bun":
                d.ellipse([hcx - int(hw * 0.24), box[1] - int(hh * 0.34), hcx + int(hw * 0.24),
                           box[1] + int(hh * 0.02)], fill=hc)
    else:  # cap
        d.rounded_rectangle([box[0] - 6, box[1] - int(hh * 0.16), box[2] + 6, box[1] + int(hh * 0.40)],
                            radius=int(hw * 0.55), fill=hc)
        d.rounded_rectangle([box[0] - int(hw * 0.16), box[1] + int(hh * 0.26), box[2] + int(hw * 0.16),
                             box[1] + int(hh * 0.40)], radius=int(hw * 0.14), fill=_shade(hc, -0.25))

    # 眉 + 眼（眨眼把眼高收到 12%）。眼白 + 瞳孔，比一个黑块更不像贴纸
    eye_y = hcy - int(hh * 0.10)
    ew, eh = int(hw * 0.26), max(3, int(hh * 0.078 * (1 - 0.86 * blink)))
    for sgn in (-1, 1):
        ex = hcx + sgn * int(hw * 0.43)
        d.ellipse([ex - ew, eye_y - eh, ex + ew, eye_y + eh], fill=(246, 243, 238))
        if eh > 5:
            pr = max(2, int(eh * 0.52))
            d.ellipse([ex - pr, eye_y - pr, ex + pr, eye_y + pr], fill=_shade(p["hair_color"], 0.10))
        d.line([(ex - ew, eye_y - int(hh * 0.13)), (ex + ew, eye_y - int(hh * 0.16))],
               fill=hc, width=max(2, W // 400))

    # 鼻
    d.line([(hcx, eye_y + int(hh * 0.02)), (hcx - int(hw * 0.05), eye_y + int(hh * 0.20))],
           fill=_shade(p["skin"], -0.28), width=max(2, W // 420))

    # 眼镜
    if p["glasses"]:
        for sgn in (-1, 1):
            ex = hcx + sgn * int(hw * 0.42)
            d.rounded_rectangle([ex - int(ew * 1.25), eye_y - int(eh * 2.4),
                                 ex + int(ew * 1.25), eye_y + int(eh * 2.4)],
                                radius=int(ew * 0.4), outline=_shade(p["hair_color"], 0.25),
                                width=max(2, W // 340))
        d.line([(hcx - int(hw * 0.10), eye_y), (hcx + int(hw * 0.10), eye_y)],
               fill=_shade(p["hair_color"], 0.25), width=max(2, W // 380))

    # 嘴：这就是口型。宽度钉死，只动高度与圆角——张嘴时嘴更像「圆」而不是「扁三角」。
    mw = int(hw * 0.38)
    mh = max(4, int(hw * 0.085 + mouth * hw * 0.24))
    myc = hcy + int(hh * 0.50)
    d.rounded_rectangle([hcx - mw, myc - mh // 2, hcx + mw, myc + mh // 2],
                        radius=max(3, mh // 2), fill=_shade(p["skin"], -0.72))
    if mouth > 0.18:  # 张嘴到一定程度才画上排牙，闭合时不画（闭合还画白条最假）
        d.rounded_rectangle([hcx - int(mw * 0.66), myc - mh // 2,
                             hcx + int(mw * 0.66), myc - mh // 2 + max(2, int(mh * 0.26))],
                            radius=max(2, mh // 6), fill=_mix(p["skin"], (255, 255, 255), 0.90))
    # 下唇：一条比嘴宽的浅弧，嘴张得越大越淡（不然像画了个下巴）
    d.arc([hcx - int(mw * 1.10), myc - int(mh * 0.6), hcx + int(mw * 1.10), myc + int(mh * 0.9)],
          20, 160, fill=_shade(p["skin"], -0.16), width=max(2, W // 500))

    # 角标：名字 + 一句声明。声明不是装饰，是这件事的性质。
    f1, f2, f3 = _font(max(20, W // 34)), _font(max(16, W // 46)), _font(max(15, W // 54))
    d.text((W // 2, int(H * 0.085)), p["name"], font=f1, fill=_mix(p["coat"], (255, 255, 255), 0.92),
           anchor="mm")
    d.text((W // 2, int(H * 0.085) + max(30, W // 24)), "示意形象 · 非真人", font=f3,
           fill=_hex(p["accent"]), anchor="mm")
    bar_y = H - int(H * 0.045)
    d.rectangle([0, bar_y, W, bar_y + max(3, H // 420)], fill=_hex(p["coat"]))
    d.rectangle([0, bar_y, int(W * (0.02 + 0.96 * min(1.0, t / 5.2))), bar_y + max(3, H // 420)],
                fill=_hex(p["accent"]))
    d.text((W // 2, bar_y - max(18, H // 90)), "静态形象 + 口型微动", font=f2,
           fill=_mix(p["coat"], (255, 255, 255), 0.55), anchor="mm")
    return img


def render_clip(pid, wav, out_mp4, size=(1080, 1920), fps=30, tail_pause=1.0, progress=None):
    """渲一整条试片：逐帧画 → ffmpeg 编码 → 把音轨接上 → 回读取证。"""
    if Image is None:  # pragma: no cover
        raise RuntimeError("缺 Pillow：%s" % _PIL_ERR)
    p = BY_ID.get(pid)
    if not p:
        raise KeyError("没有这个形象：%s" % pid)
    env, meta = envelope(wav, fps=fps)
    total = len(env) / float(fps) + float(tail_pause or 0)
    n = int(round(total * fps))
    out_mp4 = Path(out_mp4)
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="p163fr_"))
    try:
        mouths = []
        for i in range(n):
            t = i / float(fps)
            m = env[i] if i < len(env) else 0.12
            # 眨眼：每 3.7 秒一次，闭 0.12 秒；相位固定，不随机
            ph = (t % 3.7)
            bl = 1.0 if ph < 0.12 else 0.0
            draw_frame(p, t, m, bl, size).save(tmp / ("%05d.jpg" % (i + 1)),
                                               quality=85, subsampling=2)
            mouths.append(round(m, 3))
            if progress and i % 30 == 0:
                progress(i + 1, n)
        # `-af apad` + `-shortest`：音频短于画面时补静音补到画面长度。
        # 反过来（不加 apad 直接 -shortest）会被音频截断——155 帧被切成 125 帧，
        # 尾留的那 1 秒静默整段消失，表现为「视频只有 4.18 秒」。
        cmd = [_win(), "-y", "-hide_banner", "-loglevel", "error",
               "-framerate", str(fps), "-i", str(tmp / "%05d.jpg"), "-i", str(wav),
               "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "20",
               "-c:a", "aac", "-b:a", "160k", "-af", "apad", "-shortest", str(out_mp4)]
        subprocess.run(cmd, check=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    raw_env, _ = envelope(wav, fps=fps)
    return {"id": pid, "name": p["name"], "note": p["note"], "mp4": str(out_mp4),
            "frames": n, "fps": fps, "size": "%dx%d" % size, "seconds": round(total, 2),
            "src": {k: v for k, v in meta.items() if k not in ("raw", "smoothed")},
            "mouth_series": mouths,
            # 与「这一路音频的原始 RMS」比，不是与自己的输出比：单调映射自比必然接近 1
            "mouth_vs_audio_r": round(_pearson(mouths, meta["raw"]), 3),
            "mouth_min": round(min(mouths), 3), "mouth_max": round(max(mouths), 3),
            "mouth_range": round(max(mouths) - min(mouths), 3)}


def assoc_report(mouths, raw):
    """把「嘴动没动」与「跟声音对不对」分成两个数，别再拿一个模糊结论糊过去。"""
    r = _pearson(list(mouths), list(raw))
    return {"pearson": round(r, 3), "mouth_range": round(max(mouths) - min(mouths), 3),
            "verdict": "同步" if r >= 0.6 and (max(mouths) - min(mouths)) >= 0.25 else "不同步"}


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--json":
        print(json.dumps(library(), ensure_ascii=False, indent=1))
