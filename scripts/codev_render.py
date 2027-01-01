#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""C2 场景 + C4 逐帧：把 edit.json 渲成整条 JPEG 帧序列（P89，支路 codev）。

和 talk 的 html 通道（`talk_render_html.py`）是什么关系：
  * **不共用图板语言**。talk 的 drawAt 是"一句话一块板"，codev 的 drawAt 是"一镜一个
    镜头语言"（数字滚动、条形生长、折线描出、节点依次点亮）。硬塞进同一个 drawAt
    会逼着两边互相将就。
  * **共用逐帧器**。截图那一段（复用同一个 Chrome、32×18 指纹判静帧、整秒强制真渲、
    CDP optimizeForSpeed、STATIC_REUSE 账）已经在 `scene_render_pw.js` 里调好了，
    codev 直接调它，不再写第二份。

产出（自包含，删掉 scripts/ 也能重放）：
    <out>/scene.html          本次渲染用的场景（codev.js 与 edit.json 都内联）
    <out>/frames/%05d.jpg     逐帧
    <out>/frames.json         帧数/尺寸/fps/场景账（hud_bar=true：进度条在画布里）
    <out>/frames/timing.json  逐帧器自己的时间账（真渲/复制/整秒强制）

用法：
  python codev_render.py --edit run/edit.json --out run/frames --ar 9:16 --fps 30
  python codev_render.py --edit run/edit.json --out run/frames --no-reuse 1   # 关静帧复用
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from PIL import Image

SCRIPTS_DIR = Path(__file__).resolve().parent
ROOT = SCRIPTS_DIR.parent
SCENES_DIR = ROOT / "scenes"
PW_JS = SCRIPTS_DIR / "scene_render_pw.js"

import codev_plan

SHELL = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>__TITLE__</title>
<style>html,body{margin:0;padding:0;background:__BG__;overflow:hidden}
canvas{display:block}</style>
</head><body>
<canvas id="c" width="__W__" height="__H__"></canvas>
<script>window.D = __DATA__;</script>
<script>
__JS__
</script>
</body></html>
"""


def scene_sig(files=None):
    """场景内核的指纹（P100）：画帧的那些 JS 改没改。

    为什么要这个：P99 的续渲只比"表里的字"。表没变、但 `scenes/codev.js` 的绘制逻辑
    改了（比如柱子高度算法、题头淡入曲线），指纹一比"内容没变"→ 一帧不渲 →
    新代码画的画面永远出不来，而账上写着"按指纹比对、省 100%"。

    这是"悄悄错"里最难查的一类：片能播、时长对、账漂亮，只有人眼看得出"怎么没变"。
    所以把内核内容的 md5 也落进 frames.json，跟逐镜指纹一起比；一变就整段重造。

    只算渲染真正用到的东西（`build_html` 内联的那份 JS + 场景目录下的公共内核），
    不把整个 scenes/ 都算进去——加一个没人引用的文件不该让所有人的片子重渲。
    """
    import hashlib
    names = files if files is not None else ("codev.js", "core.js")
    h = hashlib.md5()
    for n in names:
        p = SCENES_DIR / n
        try:
            if p.is_file():
                h.update(n.encode("utf-8"))
                h.update(p.read_bytes())
        except Exception:
            continue
    return h.hexdigest()[:10]


def build_html(edit, out_dir: Path, js=None):
    """把 edit.json 与 codev.js 内联成一张自包含页面。"""
    body = js if js is not None else (SCENES_DIR / "codev.js").read_text(encoding="utf-8")
    style = codev_plan.STYLES.get(edit.get("style") or codev_plan.STYLE_DEFAULT,
                                 codev_plan.STYLES[codev_plan.STYLE_DEFAULT])
    html = (SHELL
            .replace("__TITLE__", (edit.get("title") or "codev").replace("<", ""))
            .replace("__BG__", style.get("bg2") or "#070a0e")
            .replace("__W__", str(int(edit["w"])))
            .replace("__H__", str(int(edit["h"])))
            .replace("__DATA__", json.dumps(edit, ensure_ascii=False))
            .replace("__JS__", body))
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / "scene.html"
    p.write_text(html, encoding="utf-8")
    return p


def _parse_static(stdout):
    m = re.search(r"STATIC_REUSE (\{.*\})", stdout or "")
    if not m:
        return {}
    try:
        return json.loads(m.group(1))
    except Exception:
        return {}


def _parse_geom(stdout):
    """P113：从逐帧器输出里取几何账（`GEOM {...}` 一行）。

    取不到返回 {}——老场景没有 window.__geom，这不是错误，是"这一条没量"。
    返回里的 overlap_n > 0 表示渲染过程中有内容块的实际底边越过了进度条顶边，
    这是"标题压住进度条"唯一能自动抓住的办法：版面是 JS 里量的，Python 侧不知道。
    """
    m = re.search(r"GEOM (\{[^\n]*\})", stdout or "")
    if not m:
        return {}
    try:
        d = json.loads(m.group(1))
    except Exception:
        return {}
    return d if isinstance(d, dict) else {}


def sample_points(edit, only=None):
    """每一镜取哪一帧做采样（P93 起；P94 改为按镜头类型挑点）。

    取的位置必须和 C3 接触表完全一致——**同一个函数 `codev_plan.pick_index`**。
    P93 的做法是两边各写一遍 `round(t1*fps)-2` 再靠单测对着看；P94 把做法收成
    一处实现：不一致不再是"要记得测"，而是"写不出来"。
    """
    fps = int(edit.get("fps") or 30)
    pts = []
    for i, sh in enumerate(edit.get("shots") or []):
        if only is not None and i not in only:
            continue
        idx = codev_plan.pick_index(sh, fps)
        pts.append((idx, idx / float(fps)))
    return pts


def sample(edit, out_dir: Path, timeout=600, only=None, keep=False, extra_times=None):
    """采样渲：只渲每镜那一帧（P93）。返回账；失败抛 RuntimeError。

    `only`（P94）：只渲指定镜（0 起算的下标列表）。就地改表之后只重采受影响的镜——
    改动位之前的镜绝对时间没变，它们的采样帧就是同一帧，重渲一遍纯属浪费。
    `keep`（P94）：不清目录。逐帧器默认会把 out 目录里的图片清空，那样"只渲几镜"
    就等于把其余几格删了，门上的表当场变成"缺帧"。**这两个参数要一起用。**
    `extra_times`（P96）：额外要渲的时刻（秒）。用来测"这一镜的动画到底几秒走完"，
    见 `measure_settle`。这些时刻渲出来的帧不进接触表，只用来跟采样帧比 dHash。
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    html = build_html(edit, out_dir.parent)
    pts = sample_points(edit, only=only)
    if not pts:
        raise RuntimeError("没有要采样的镜（only=%r）" % (only,))
    times = ",".join("%.4f" % t for _, t in pts)
    extra = [float(t) for t in (extra_times or [])]
    if extra:
        times += "," + ",".join("%.4f" % t for t in extra)
    args = ["node", str(PW_JS), "--html", str(html), "--out", str(out_dir),
            "--fps", str(int(edit["fps"])), "--dur", "%.3f" % float(edit["total_sec"]),
            "--size", "%dx%d" % (int(edit["w"]), int(edit["h"])),
            "--shot", "jpg", "--no-art", "1", "--times", times]
    if keep:
        args += ["--keep", "1"]
    r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    out = (r.stdout or "") + (r.stderr or "")
    if r.returncode != 0:
        tail = out.strip().splitlines()[-1][:300] if out.strip() else "无输出"
        raise RuntimeError("采样渲染失败：" + tail)
    m = re.search(r"SAMPLES (\{.*\})", out)
    info = {}
    if m:
        try:
            info = json.loads(m.group(1))
        except Exception:
            info = {}
    info["want"] = len(pts)
    info["files"] = ["%05d.jpg" % i for i, _ in pts]
    info["idx"] = [i for i, _ in pts]
    info["only"] = sorted(only) if only is not None else None
    info["extra"] = extra
    return info


def probe_times(edit, only=None):
    """每镜"再多看两帧"的时刻（P96）：settle 之后 0.18 秒、以及收尾帧。

    只给"这一镜的动画可能还没走完"留证据：如果 settle 那一帧和 0.18 秒后那一帧
    是同一张图，说明它早就定住了；不相同、但 0.18 秒后跟收尾帧相同，说明差的
    就是这 0.18 秒；两帧都不同，说明这一镜到收尾都还在动，经验值这一镜不适用。
    """
    fps = int(edit.get("fps") or 30)
    out = []
    for i, sh in enumerate(edit.get("shots") or []):
        if only is not None and i not in only:
            continue
        try:
            s = codev_plan.settle_sec(sh)
            if s is None:
                continue
            t0 = float(sh.get("t0") or 0.0)
            t1 = float(sh.get("t1") or (t0 + float(sh.get("dur") or 0.0)))
            mid = min(t1 - codev_plan.SAMPLE_TAIL / float(fps), t0 + s + 0.18)
            end = t1 - codev_plan.SAMPLE_TAIL / float(fps)
            for t in (mid, end):
                if t > t0 + s + 0.001:
                    out.append(round(t, 4))
        except Exception:
            continue
    seen, uniq = set(), []
    for t in out:
        k = round(t * 1000)
        if k not in seen:
            seen.add(k)
            uniq.append(t)
    return uniq


def measure_settle(edit, out_dir, only=None):
    """比对探针帧，把"这一镜几秒真的定住"实测出来并记进缓存（P96）。

    返回 `{"types": [...], "shots": [{"shot":i, "kind":"same/slide/late/unknown",
    "measured":秒 或 None}], "cached": {...}}`。失败只回空账，不影响出片。
    """
    out_dir = Path(out_dir)
    cache0 = codev_plan.settle_cache()
    shots = list(edit.get("shots") or [])
    scope = [i for i in range(len(shots)) if only is None or i in only]
    # 只测"缓存里还没有的类型"：实测一次就够了，每次改表都测等于把省下的时间还回去。
    kinds = []
    for i in scope:
        typ = str(shots[i].get("type") or "").strip().lower()
        if typ and typ not in cache0 and codev_plan.settle_sec(shots[i]) is not None:
            if typ not in kinds:
                kinds.append(typ)
    r = {"types": kinds, "shots": [], "cached": {}}
    if not kinds:
        return r
    try:
        import codev_contact
    except Exception:
        return r
    fps = int(edit.get("fps") or 30)
    ext = "jpg"

    def _h(idx):
        p = out_dir / ("%05d.%s" % (idx, ext))
        if not p.is_file():
            return None
        try:
            im = Image.open(p).convert("RGB")
            # 只看"画面主体"：底部那条进度条每帧都在涨，整幅比 dHash 会一直判"还在动"，
            # 把动画早就定住的一镜误判成没定住——那样这份实测就永远写不进缓存。
            w, h = im.size
            im = im.crop((0, int(h * 0.06), w, int(h * 0.86)))
            return codev_contact.dhash(im)
        except Exception:
            return None

    for i in scope:
        sh = shots[i]
        typ = str(sh.get("type") or "").strip().lower()
        if typ not in kinds:
            continue
        try:
            s = codev_plan.settle_sec(sh)
            t0 = float(sh.get("t0") or 0.0)
            t1 = float(sh.get("t1") or (t0 + float(sh.get("dur") or 0.0)))
            if s is None:
                continue
            idx_settle = codev_plan.pick_index(sh, fps)
            idx_mid = int(round((t0 + s + 0.18) * fps))
            idx_end = int(round(t1 * fps)) - codev_plan.SAMPLE_TAIL
            if idx_mid <= idx_settle or idx_mid > idx_end:
                r["shots"].append({"shot": i + 1, "type": typ, "kind": "tooshort",
                                   "measured": None})
                continue
            h1, h2, h3 = _h(idx_settle), _h(idx_mid), _h(idx_end)
            if not (h1 and h2 and h3):
                r["shots"].append({"shot": i + 1, "type": typ, "kind": "noframes",
                                   "measured": None})
                continue
            if h1 == h2:
                kind, sec = "same", s
            elif h2 == h3:
                kind, sec = "late", s + 0.18
            else:
                kind, sec = "moving", None
            rec = codev_plan.remember_settle(typ, sec) if sec else None
            if rec:
                r["cached"][typ] = rec
            r["shots"].append({"shot": i + 1, "type": typ, "kind": kind,
                               "measured": (round(sec, 3) if sec else None)})
        except Exception:
            continue
    return r


def render(edit, frames_dir: Path, reuse=True, max_copy=6, ext="jpg", timeout=3600, start=0,
           shot=None, t_offset=0.0):
    """逐帧渲染。返回 (ext, static 账)。失败抛 RuntimeError（带最后几行输出）。

    `start`（P98）：从第几帧开始渲。改一镜只需要重渲"这一镜及之后"——前面的帧
    时间没变、内容也没变，重渲一遍纯属白烧。用 start 一定同时传 `--keep 1`，
    否则逐帧器清理输出目录时会把前缀帧删掉，成片开头就短了一截（那是坏片，不是省帧）。

    `ext`（P114 改名）：这个参数一直叫 `shot`，装的却是**帧扩展名**（"jpg"/"png"）。
    "第几镜"在补算接口的 body 里也叫 `shot`（`{"shot": 2}` = 第 2 镜），同一个词在
    两层是两个意思——`render(..., shot=2)` 会被当成"存成 .2 格式"的帧。现在正名 `ext`；
    老调用点写 `shot=` 仍然认（当 ext 用），但不建议再用。
    """
    frames_dir = Path(frames_dir)
    # P114：兼容旧关键字。只认 ext 之外的第二个名字，值不为空就覆盖 ext。
    if shot is not None and str(shot).strip():
        ext = str(shot)
    ext = (str(ext or "jpg").strip().lstrip(".") or "jpg")
    try:
        start = int(start or 0)
    except (TypeError, ValueError):
        start = 0
    if start < 0:
        start = 0
    html = build_html(edit, frames_dir.parent)
    args = ["node", str(PW_JS), "--html", str(html), "--out", str(frames_dir),
            "--fps", str(int(edit["fps"])), "--dur", "%.3f" % float(edit["total_sec"]),
            "--size", "%dx%d" % (int(edit["w"]), int(edit["h"])), "--shot", ext,
            "--reuse-static", "1" if reuse else "0",
            "--max-copy", str(int(max_copy)), "--hud-second", "1", "--no-art", "1"]
    if start > 0:
        args += ["--start", str(start), "--keep", "1"]
    # P126：按镜 4K 时，这一段的时间轴是"只含这一镜"的，画面里的时间码/进度条要按
    # 整条算，所以把这一段在整条里的起点传下去（不传就每段都从 00:00 重新数）。
    try:
        _toff = float(t_offset or 0)
    except (TypeError, ValueError):
        _toff = 0.0
    if _toff > 0:
        args += ["--t-offset", "%.3f" % _toff]
    r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    out = (r.stdout or "") + (r.stderr or "")
    if r.returncode != 0:
        # P99：续渲起点缺帧是"注定做出坏片"的错，必须指名道姓地说，
        # 不能混成一句"逐帧渲染失败：……"。
        if "RENDER_START_MISSING" in out:
            raise RuntimeError("续渲起点缺帧：第 %d 帧没有，不能从半路开拍" % max(0, start - 1))
        raise RuntimeError("逐帧渲染失败：" + out.strip().splitlines()[-1][:300]
                           if out.strip() else "逐帧渲染失败（无输出）")
    static = _parse_static(out)
    if isinstance(static, dict):
        static["start"] = start
        static["skipped"] = start
        # P113：几何账（条顶 / 内容可用底边 / 压条次数）。场景没暴露就不挂这一块——
        # 老场景渲出来的片子没有这份账，页面按"没有"显示，不拿默认值冒充量过。
        g = _parse_geom(out)
        if g:
            static["geom"] = g
    return ("png" if ext == "png" else "jpg"), static, out


def frame_stats(frames_dir: Path, ext="jpg"):
    """数一数盘上真有几张帧 —— 不信逐帧器自己报的数。"""
    try:
        n = len(list(Path(frames_dir).glob("*." + ext)))
    except Exception:
        n = 0
    return n


def _img_grad(im):
    """画面结构度（P102）：灰度相邻像素差的均值，0–255 尺度。

    为什么要这个数：dHash 比的是"相邻像素谁亮"，一帧大面积同色时那些比较全是噪声，
    指纹每次算出来都可能不同——不是画面变了，是这帧本来就没有可比的结构。
    实测本项目的片子里，正常画帧在 1.8–6.5，几乎纯色的帧只有 0.5。
    """
    try:
        g = im.convert("L").resize((180, 320))
        px = g.load()
        w, h = g.size
        s = n = 0
        for y in range(0, h - 1, 2):
            for x in range(0, w - 2, 2):
                s += abs(px[x, y] - px[x + 2, y])
                n += 1
        return round((s / float(n)) if n else 0.0, 2)
    except Exception:
        return 0.0


def frame_probe(frames_dir, idx, ext="jpg"):
    """某一帧的指纹 + 结构度（P102）。取不到帧返回 None。

    只比"画面主体"：底部进度条每帧都在涨，不裁掉会永远不同。
    """
    try:
        import codev_contact
        from PIL import Image
    except Exception:
        return None
    p = Path(frames_dir) / ("%05d.%s" % (int(idx), ext))
    if not p.is_file():
        p = Path(frames_dir) / ("%05d.jpg" % int(idx))
    if not p.is_file():
        return None
    try:
        im = Image.open(p).convert("RGB")
        w, h = im.size
        box = im.crop((0, int(h * 0.06), w, int(h * 0.86)))
        return {"dhash": "%016x" % codev_contact.dhash(box),
                "grad": _img_grad(box)}
    except Exception:
        return None


def frame_dhash(frames_dir, idx, ext="jpg"):
    """某一帧的 dHash（P101）。只比"画面主体"，底部进度条每帧都在涨，不裁掉会永远不同。"""
    r = frame_probe(frames_dir, idx, ext)
    return (r or {}).get("dhash") or ""


PROBE_MAX = 40
PROBE_FLOOR = 2


def set_probe_max(n):
    """整段抽点上限（P104）。由管线按配置调一次，CLI 也可用 --probe-max / 环境变量给。

    下限 8（一条三镜的片子本来就要十来个点），上限 400（再多就该改抽样策略了）。
    """
    global PROBE_MAX
    try:
        PROBE_MAX = max(8, min(400, int(n)))
    except (TypeError, ValueError):
        pass
    return PROBE_MAX


def set_probe_floor(n):
    """压到每个镜头还剩几个点就停（P105）。默认 2，开了「宁可稀疏也要守住上限」是 1。

    2 的意思是「不动中间帧就判不了这一镜」；1 的意思是「这一镜只留首尾其一」，
    抽样已经稀到看不出中间变化，所以只在上限守不住时由人显式打开，账上会写清。
    """
    global PROBE_FLOOR
    try:
        PROBE_FLOOR = 1 if int(n) == 1 else 2   # 0 和乱值都当“没给”，回到默认 2
    except (TypeError, ValueError):
        pass
    return PROBE_FLOOR


def _pick(f0, f1, want):
    """一镜按“想要几个点”算出步长与实际落到的点数（P105 抽出来，三处共用一份）。

    补末帧（`f1-1`）是 P101 留下的规矩：前缀末帧被换掉，抽点里必须有它才能发现。
    但 `want<=1` 是 P105 新增的“稀到只剩一个点”档，这时不补——补了就等于每镜 2 点，
    上一层说的“降到每镜 1 点守住上限”就没发生过。
    """
    span = max(1, f1 - f0)
    want = max(1, int(want))
    step = max(1, int(round(span / float(want))))
    idxs = list(range(f0, max(f0 + 1, f1), step))
    if want > 1 and (f1 - 1) >= f0:
        idxs.append(f1 - 1)
    return step, len(set(idxs))


def _probe_rows(edit, cap=None):
    """每镜抽几个点、步长多少（P103），再加上整段点数上限（P104）。

    P102 是"每 30 帧一个点"，等于每秒一个：1 秒的短镜只剩两个点（起点和末帧），
    12 秒的长镜要抽十二个。两头都不合适。P103 改成按镜长取：
    - 点数目标 ≈ 这一镜的秒数（一秒一个点），夹在 2 到 8 之间
    - 帧数不够就按帧数来（不会为了一镜 3 帧去抽 8 个点）
    - 步长由"帧跨度 / 点数"算出来，至少 1

    P104 补一条兜底：按秒算点数，镜头一多总量就失控——20 镜每镜 8 个点就是 160 个点，
    每点要开一次图、算一次 dHash，比"抽点省下的重渲"还贵。所以加整段上限：
    总数超了就按同一比例把每镜的点数压下来，压到每镜 2 点为下限就停（下限不破）。
    """
    fps = int(edit.get("fps") or 30) or 30
    cap = int(PROBE_MAX if cap is None else cap)
    rows = []
    for i, sh in enumerate(edit.get("shots") or []):
        try:
            f0 = int(round(float(sh.get("t0") or 0.0) * fps))
            f1 = int(round(float(sh.get("t1") or 0.0) * fps))
        except Exception:
            continue
        span = max(1, f1 - f0)
        want = max(2, min(8, int(round(span / float(fps)))))
        want = min(want, span)
        rows.append({"shot": i + 1, "type": sh.get("type") or "",
                     "f0": f0, "f1": f1, "span": span, "want": want,
                     "capped": False})
    total_want = sum(r["want"] for r in rows)
    capped = False
    floor = int(PROBE_FLOOR)
    if cap > 0 and total_want > cap and rows:
        scale = float(cap) / float(total_want)
        for r in rows:
            nw = max(floor, int(round(r["want"] * scale)))
            nw = min(nw, r["want"], r["span"])
            if nw != r["want"]:
                capped = True
            r["want"] = nw
            r["capped"] = (nw < max(floor, min(8, int(round(r["span"] / float(fps))))))
    for r in rows:
        r["step"], r["count"] = _pick(r["f0"], r["f1"], r["want"])
    # 压完还要看"实际点数"而不是"想要几个点"：末尾补那一下会让实际比 want 多一个。
    # 还超就再压一轮，压到每镜 2 点为止；到了下限仍超，就只能照实说"已到下限"。
    if cap > 0 and rows:
        for _ in range(8):
            total = sum(r["count"] for r in rows)
            if total <= cap:
                break
            changed = False
            for r in rows:
                if r["want"] > floor and r["span"] > floor:
                    r["want"] -= 1
                    r["capped"] = True
                    changed = True
                    r["step"], r["count"] = _pick(r["f0"], r["f1"], r["want"])
            if not changed:
                break
    return rows, capped


def probe_plan(edit, cap=None):
    """对外接口：只返回每镜一行（P103 起的形状不变，多的 `capped` 键是 P104 加的）。"""
    rows, _ = _probe_rows(edit, cap)
    return rows


PROBE_PICKS_NAME = "probe_picks.json"


def probe_picks(edit, cap=None, step=None):
    """这一趟到底要比哪几帧（P112）。

    为什么要单独立一份清单：门里人看过的那一帧（`codev_plan.pick_index`，C3 接触表
    用的同一个函数）和出片后逐个比的点（`probe_sigs` 按 `_probe_rows` 现算）原本是
    两批帧号。于是会出现"我在门里盯着的第 90 帧，出片后没人比过"——看过的和查过的
    不是同一批，比不查更让人放心不下。

    这里把两批并成一批：每镜的比点（步长抽点 + 补末帧）**再加上门里那一帧**，
    去重排序后落盘。出片后比对直接读这份清单，不再自己重算。

    `step` 显式传时只按 step 抽（单测与排查用），**不掺门里那一帧**——那条路上的
    帧号要能一眼算出来。
    """
    rows = probe_plan(edit, cap)
    per, allp = [], []
    shots = edit.get("shots") or []
    fps = int(edit.get("fps") or 30) or 30
    for row in rows:
        f0, f1 = int(row["f0"]), int(row["f1"])
        st = int(step) if step is not None else int(row.get("step") or 1)
        st = max(1, st)
        idxs = list(range(f0, max(f0 + 1, f1), st))
        last = f1 - 1
        if last >= f0 and last not in idxs:
            idxs.append(last)
        if step is None:
            try:
                sp = int(codev_plan.pick_index(shots[int(row["shot"]) - 1], fps))
                if f0 <= sp < f1:
                    idxs.append(sp)
            except Exception:
                pass
        idxs = sorted({int(x) for x in idxs if f0 <= int(x) < max(f0 + 1, f1)})
        per.append({"shot": int(row["shot"]), "f0": f0, "f1": f1, "idx": idxs})
        allp.extend(idxs)
    picks = sorted(set(allp))
    return {"picks": picks, "rows": per, "n": len(picks)}


def write_probe_picks(edit, frames_dir, cap=None):
    """把比点清单落盘（P112）：`frames/probe_picks.json`。

    落盘而不是每次现算，是为了"同一份表必须查同一批帧"——出片后比对、详情页展示、
    下一轮探活，读的都是这一份。带上 `cap`（当时的上限）：上限改了要重算，不能拿
    旧清单假装还守着新上限。
    """
    frames_dir = Path(frames_dir)
    doc = {"v": 1, "at": time.strftime("%Y-%m-%d %H:%M:%S"),
           "cap": int(cap or 0)}
    doc.update(probe_picks(edit, cap))
    try:
        import publish
        publish.atomic_write_json(frames_dir / PROBE_PICKS_NAME, doc)
    except Exception:
        try:
            frames_dir.mkdir(parents=True, exist_ok=True)
            (frames_dir / PROBE_PICKS_NAME).write_text(
                json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        except Exception:
            return {}
    return doc


def _picks_doc(frames_dir):
    """读盘上那份比点清单；读不到或格式不对就 None（回落到现算）。"""
    p = Path(frames_dir) / PROBE_PICKS_NAME
    try:
        if not p.is_file():
            return None
        d = json.loads(p.read_text(encoding="utf-8") or "{}")
    except Exception:
        return None
    if not isinstance(d, dict) or not isinstance(d.get("picks"), list) or not d["picks"]:
        return None
    return d


def probe_cap(edit, cap=None):
    """整段点数上限的落账形状（P104）：上限多少、实际多少、压过没、到没到下限。

    `floor=True` 表示"每镜 2 点"这个下限已经压到，实际仍超过上限——镜头太多，
    再压就等于不查中间帧了。这种情况照实写出来，不假装守住了上限。
    """
    rows, capped = _probe_rows(edit, cap)
    mx = int(PROBE_MAX if cap is None else cap)
    total = int(sum(r["count"] for r in rows))
    floor = int(PROBE_FLOOR)
    return {"max": mx, "total": total,
            "want_total": int(sum(r["want"] for r in rows)),
            "shots": len(rows), "capped": bool(capped),
            "over": bool(mx > 0 and total > mx),
            "floor_to": floor,
            "floor": bool(mx > 0 and total > mx and rows
                          and all(r["want"] <= floor for r in rows))}


def probe_sigs(edit, frames_dir, ext="jpg", step=None, picks=None, cap=None):
    """每一镜按 plan 抽几个点记指纹（P102 起按镜长自适应，P103）。

    P101 只记每镜最后一帧，能拦住"起点前一帧被换"，拦不住"中间某帧被换"。
    P102 改成每 30 帧一个，P103 再改成按镜长取 2–8 个点——三条镜 15 秒也就十来个点，
    比整段重造便宜得多；代价是两点之间仍看不出来，所以账里要写明这是抽样。
    显式传 step 时按 step 来（单测与排查用）。

    P112：优先用盘上那份比点清单（`probe_picks.json`），不再自己重算。
    三条来源分得清，返回的每一项带 `src`：`arg`（调用方显式给）/ `picks`（读盘上清单）
    / `plan`（没有清单，按 plan 现算）。**三种都照实写，不把现算的说成读清单。**
    """
    frames_dir = Path(frames_dir)
    src = "plan"
    # 显式 step 是"我要一条能一眼算出来的帧号"，这时不去碰清单；没给 step 才用清单。
    idx_by_shot = None
    if isinstance(picks, list) and picks:
        src = "arg"
        idx_by_shot = [(None, int(i)) for i in picks]
    elif step is None:
        d = _picks_doc(frames_dir)
        if d:
            cap_now = int(PROBE_MAX if cap is None else cap)
            if cap_now and int(d.get("cap") or 0) not in (0, cap_now):
                src = "plan"          # 上限变了，旧清单不再代表这一趟
            else:
                src = "picks"
                pairs = []
                for r in (d.get("rows") or []):
                    try:
                        sh = int(r.get("shot") or 0)
                        for i in (r.get("idx") or []):
                            pairs.append((sh, int(i)))
                    except (TypeError, ValueError):
                        continue
                if not pairs:
                    pairs = [(None, int(i)) for i in d["picks"]]
                idx_by_shot = pairs
    if idx_by_shot is None:
        rows = probe_plan(edit)
        pairs = []
        for row in rows:
            f0, f1 = int(row["f0"]), int(row["f1"])
            st = int(step) if step is not None else int(row["step"])
            st = max(1, st)
            idxs = list(range(f0, max(f0 + 1, f1), st))
            last = f1 - 1
            if last >= f0 and last not in idxs:
                idxs.append(last)
            pairs.extend((int(row["shot"]), int(i)) for i in idxs)
        idx_by_shot = pairs
    out = []
    for sh, idx in idx_by_shot:
        r = frame_probe(frames_dir, idx, ext)
        if r and r.get("dhash"):
            item = {"idx": int(idx), **r}
            if sh is not None:
                item["shot"] = int(sh)
            item["src"] = src
            out.append(item)
    return out


def tail_sigs(edit, frames_dir, ext="jpg"):
    """每一镜最后一帧的 dHash（P101）。

    续渲的前提是"前缀帧还作数"。文件名在、内核没变，也不代表内容还是那一版：
    换过编码参数、手工替过文件、上一版画法留下的帧，文件名全都对得上。
    存一份指纹，下一次续渲前比一次，对不上就整段重造。
    P102 起带上结构度（grad），太素的帧标"判不了"，不假装查过。
    """
    frames_dir = Path(frames_dir)
    fps = int(edit.get("fps") or 30)
    out = []
    for i, sh in enumerate(edit.get("shots") or []):
        try:
            idx = int(round(float(sh.get("t1") or 0.0) * fps)) - 1
            r = frame_probe(frames_dir, idx, ext)
            if r and r.get("dhash"):
                out.append({"shot": i + 1, "idx": idx, **r})
        except Exception:
            continue
    return out


def write_ledgers(edit, frames_dir, static, ext, elapsed_ms, reuse, max_copy,
                  start=0, why="", sigs=None, scene=None, tails=None, probes=None):
    frames_dir = Path(frames_dir)
    got = frame_stats(frames_dir, ext)
    # P112：比点清单先落盘，紧接着的 probe_sigs 就是读它——顺序反了就等于又现算一遍。
    # 清单里必须带上**当时的点数上限**：上限被调过之后，旧清单不再代表这一趟，
    # 读的人（`probe_sigs`）靠这个数字判断要不要作废重算。记 0 等于放弃这道校验。
    _picks_written = write_probe_picks(edit, frames_dir,
                                       cap=probe_cap(edit).get("max") or PROBE_MAX)
    _hud_h = max(3, int(round(int(edit["h"]) * 0.0035)))
    _short = max(1, min(int(edit["w"]), int(edit["h"])))
    doc = {
        "v": 1,
        "frames": got,
        "expect": int(edit.get("frames") or 0),
        "size": [int(edit["w"]), int(edit["h"])],
        "fps": int(edit["fps"]),
        "total_sec": float(edit["total_sec"]),
        "ext": ext,
        # 进度条画在画布里（scenes/codev.js 的 drawHud），所以 T5 不许再补一条
        "hud_bar": True,
        "hud_bar_h": _hud_h,
        # P112：条高占短边的比例。4px 到底偏不偏细，得先有这个数才谈得上判断
        # （1080 短边下 4px = 0.37%）。判据由单测钉住下限，不靠感觉。
        "hud_bar_ratio": round(_hud_h / float(_short), 5),
        "style": edit.get("style"),
        "ar": edit.get("ar"),
        # P99：逐镜指纹。下一次渲之前拿它比一遍，就知道"哪几镜还作数"——
        # 比"这一轮改了哪一镜"可靠：上一轮改了却没渲的情况，记账看不出来，指纹看得出来。
        "shot_sigs": (list(sigs) if isinstance(sigs, list) else None),
        # P100：画帧内核的指纹。表没变、绘制代码变了，也必须整段重造。
        "scene_sig": (scene if scene else scene_sig()),
        # P101：每一镜最后一帧的 dHash。续渲前拿它比一次，拦住"文件名对、内容不对"的前缀帧。
        "tail_sigs": (list(tails) if isinstance(tails, list)
                      else tail_sigs(edit, frames_dir, ext)),
        # P102：镜内每 30 帧一个指纹（带结构度）。下一次续渲按几个点比，
        # 中间某帧被换也能抓到；结构度太低的点标"判不了"，不算通过。
        "probe_sigs": (list(probes) if isinstance(probes, list)
                       else probe_sigs(edit, frames_dir, ext)),
        # P103：每镜抽了几个点、步长多少。只给一串指纹，人看不出"这一镜到底查了几处"。
        # P104：再加一条整段上限的账（`probe_cap`）——镜头一多，"每秒一个点"会失控。
        "probe_plan": probe_plan(edit),
        "probe_cap": probe_cap(edit),
        # P112：这一趟比的到底是哪几帧。清单落盘（probe_picks.json），这里只记摘要——
        # 指纹本身在下面 probe_sigs 里逐点带 src，能看出是读清单还是现算。
        "probe_picks": ({"n": int(_picks_written.get("n") or 0),
                         "cap": int(_picks_written.get("cap") or 0),
                         "at": _picks_written.get("at") or "",
                         "file": PROBE_PICKS_NAME} if _picks_written else None),
        "codev": {
            "shots": len(edit.get("shots") or []),
            "title": edit.get("title") or "",
            "reuse": bool(reuse),
            "max_copy": int(max_copy),
            "render_start": int(start or 0),
            "render_why": why or "",
            "static": static or {},
            "render_ms": int(elapsed_ms),
        },
    }
    import publish
    publish.atomic_write_json(frames_dir / "frames.json", doc)
    if static:
        publish.atomic_write_json(frames_dir / "timing.json", {
            "stage": "C4",
            "frames": got,
            "rendered": static.get("rendered"),
            "copied": static.get("copied"),
            "sec_forces": static.get("sec_forces"),
            "launch_ms": static.get("launch_ms"),
            "loop_ms": static.get("loop_ms"),
            "draw_ms": static.get("draw_ms"),
            "shot_ms": static.get("shot_ms"),
            "thumb_ms": static.get("thumb_ms"),
        })
    return doc


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--edit", required=True, help="C1 产出的 edit.json")
    ap.add_argument("--out", required=True, help="帧目录（如 run/frames）")
    ap.add_argument("--ar", default="")
    ap.add_argument("--fps", type=int, default=0)
    ap.add_argument("--style", default="")
    ap.add_argument("--no-reuse", default="0", help="1=关静帧复用（每帧都真渲）")
    ap.add_argument("--max-copy", type=int, default=6, help="连续复制上限（帧）；0=不限")
    ap.add_argument("--shot", default="jpg", choices=("jpg", "png"))
    ap.add_argument("--probe-max", type=int, default=0,
                    help="整段抽点上限（P104）；0 = 用环境变量 CODEV_PROBE_MAX，再没有就 40")
    ap.add_argument("--probe-floor", type=int, default=0, choices=(0, 1, 2),
                    help="压到每镜还剩几个点就停（P105）；0 = 用环境变量 CODEV_PROBE_FLOOR，"
                         "再没有就是 2。给 1 表示「宁可稀疏也要守住上限」，账上会写清 floor_to=1")
    a = ap.parse_args(argv)
    if a.probe_max:
        set_probe_max(a.probe_max)
    elif os.environ.get("CODEV_PROBE_MAX"):
        set_probe_max(os.environ["CODEV_PROBE_MAX"])
    if a.probe_floor:
        set_probe_floor(a.probe_floor)
    elif os.environ.get("CODEV_PROBE_FLOOR"):
        set_probe_floor(os.environ["CODEV_PROBE_FLOOR"])

    edit = json.loads(Path(a.edit).read_text(encoding="utf-8"))
    if a.ar:
        edit["ar"] = a.ar
        edit["w"], edit["h"] = codev_plan.norm_size(a.ar)
    if a.fps:
        edit["fps"] = int(a.fps)
    if a.style:
        edit["style"] = codev_plan.style_of(a.style)
    out = Path(a.out)
    reuse = str(a.no_reuse).strip() not in ("1", "true", "on", "yes")
    t0 = time.time()
    ext, static, _ = render(edit, out, reuse=reuse, max_copy=a.max_copy, ext=a.shot)
    doc = write_ledgers(edit, out, static, ext, int((time.time() - t0) * 1000), reuse, a.max_copy)
    print(json.dumps({"frames": doc["frames"], "expect": doc["expect"], "ext": ext,
                      "size": doc["size"], "total": doc["total_sec"],
                      "rendered": (static or {}).get("rendered"),
                      "copied": (static or {}).get("copied"),
                      "ms": int((time.time() - t0) * 1000)}, ensure_ascii=False))
    if doc["frames"] != doc["expect"]:
        sys.stderr.write("[codev] 帧数对不上：盘上 %d，账上 %d\n" % (doc["frames"], doc["expect"]))
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
