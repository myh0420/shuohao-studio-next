#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T4 图板渲染（HTML/Canvas 通道）：把 shot_plan.json 渲成**会动的**图板序列。

和 `talk_render.py`（Pillow 静帧）的关系：
  * 同一份 shot_plan.json / voice.json / styles_talk.json，排版语言刻意对齐，
    所以两条通道产出的片子"骨架一样"，只是 html 通道会呼吸、会生长、会数数；
  * 输出不是一镜一张 PNG，而是**整条时间轴按 fps 切好的 JPEG 序列**
    （`<out>/html/%05d.jpg`），由 T5 直接当 image sequence 输入。

为什么整条渲而不是一镜一段再拼：
  * 镜间要有转场（0.28s 交叉溶解），一镜一段就只能在 ffmpeg 里拼 xfade，
    滤镜图会指数级复杂；
  * 时间是入参（`drawAt(t)`），同一 t 永远同一张图，所以整条渲一样可复现。
  代价是重渲一镜要整条重来——POC 实测 197ms/帧，一条 60s 片子约 6 分钟，可接受。

用法：
  python talk_render_html.py --plan run/shot_plan.json --voice run/voice.json \
      --out run/frames --style-file webapp/lanes/styles_talk.json \
      --style mystery-dossier --ar 9:16 --fps 30 --shot jpg
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time as _time
from functools import lru_cache
from pathlib import Path

# P51：本机默认走的就是这条通道（auto 探到 Chrome 就选 html），所以这笔账要一起量。
# 这两个 import 里带着 talk_render → PIL，是子进程每次都要重付的部分。
_T_IMP0 = _time.perf_counter()

import talk_core
import talk_render

_T_IMP1 = _time.perf_counter()
IMPORT_MS = round((_T_IMP1 - _T_IMP0) * 1000, 1)

SCRIPTS_DIR = Path(__file__).resolve().parent
DEFAULT_PW_JS = SCRIPTS_DIR / "scene_render_pw.js"
SCENES_DIR = SCRIPTS_DIR.parent / "scenes"

FONT_HEAD = '"Songti SC","STSong","SimSun","Noto Serif SC",serif'
FONT_SANS = '"Microsoft YaHei","PingFang SC","Hiragino Sans GB",sans-serif'


def _load_style(style_file, style_name):
    styles = dict(talk_render.BUILTIN_STYLES)
    if style_file and Path(style_file).is_file():
        try:
            extra = json.loads(Path(style_file).read_text(encoding="utf-8"))
            for k, v in (extra.get("styles") or {}).items():
                styles.setdefault(k, {}).update(v)
        except Exception as e:
            sys.stderr.write("[render-html] styles_talk.json 解析失败，用内置色板：%s\n" % e)
    return styles.get(style_name) or styles["mystery-dossier"]


_CN_DIGIT = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
             "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def _cn_to_int(s):
    """「四十七」→47，「一百零五」→105，「47」→47。认不出返回 None。

    只服务数据卡的百分比条：口播稿里「百分之四十七」是常态写法，
    不转成数就只能干瞪眼，那条量表也就画不出来。
    """
    s = str(s or "").strip()
    if not s:
        return None
    if s.isdigit():
        return int(s)
    total, num, ok = 0, 0, False
    for ch in s:
        if ch in _CN_DIGIT:
            num = _CN_DIGIT[ch]
            ok = True
        elif ch == "十":
            total += (num or 1) * 10
            num = 0
            ok = True
        elif ch == "百":
            total += (num or 1) * 100
            num = 0
            ok = True
        else:
            return None
    return total + num if ok else None


def _percent_of(text):
    """从整句里抽一个 0–100 的百分比。抽不到就是 None（不画量表，不硬凑）。"""
    import re as _re
    t = str(text or "")
    m = _re.search(r"百分之\s*([零〇一二三四五六七八九十百0-9\.]+)", t)
    if m:
        v = _cn_to_int(m.group(1).replace(".", "")) if "." not in m.group(1) else None
        if v is not None:
            return v
    m = _re.search(r"([0-9]+(?:\.[0-9]+)?)\s*[%％]", t)
    if m:
        try:
            return int(round(float(m.group(1))))
        except Exception:
            return None
    return None


def _compare_split(text):
    """「不是 A，而是 B」→ (A, B)。抽不出来就给（"", ""），绝不硬编造。"""
    return talk_core.compare_split(text)


# 三类新板的元素拆解已收进 talk_core（Pillow 通道也要用同一份口径）。
# 这里保留旧名做别名，外部（测试、build_data）继续按 `_flow_steps` 调用。
_NUM_TOKEN = talk_core.NUM_TOKEN_PATTERN
_flow_steps = talk_core.flow_steps
_route_places = talk_core.route_places
_stat_items = talk_core.num_tokens


_ART_CACHE = {}


def _art_uri(art_path, size, style, scrim=None, auto=True, fallback=True):
    """插画 → 已合成好的背景层 data URI（失败返回 ""，那一镜照旧走纯色底）。

    为什么内联而不是给 `file://` 相对路径：产物必须自包含（P84 之前整页 JS 也是内联的），
    而且 `page.goto(file://)` 下带盘符的路径在 Windows 上还要处理斜杠与中文，
    内联一次就全绕开了。代价是页面变大（一张 1920×1080 JPEG 约 150–250KB base64），
    换来的是"图必然在，不存在加载竞态"。

    P86：压暗在这里就**自适应定档**（`talk_art.resolve_scrim`），和 Pillow 通道同一份阶梯。
    量的是"还没画字的底"（`band_contrast`）——这条通道的背景是在渲之前合成的，
    此刻画面上一个字都没有，拿找字的 `text_contrast` 只会得到 None。
    返回 `(uri, {"scrim":…, "ratio":…})`；没图时是 `("", {})`。
    """
    if not art_path:
        return "", {}
    key = (str(art_path), int(size[0]), int(size[1]), str(style.get("bg") or ""),
           None if scrim is None else round(float(scrim), 3), bool(auto), bool(fallback))
    if key in _ART_CACHE:
        return _ART_CACHE[key]
    uri, meta = "", {}
    try:
        import base64
        import io
        import talk_art
        got = talk_art.resolve_scrim(art_path, size,
                                     style_bg=style.get("bg") or "#0d1117",
                                     scrim=scrim, auto=bool(auto))
        img = got.get("base")
        meta = {"scrim": got.get("scrim"), "ratio": got.get("ratio"),
                "tries": got.get("tries")}
        # P87：压到最暗仍不过 AA → 不给背景（纯色底）。两条通道一个规矩：
        # 素材不够就认，别出一帧糊字再补一行警告。
        if got.get("fallback") and fallback:
            uri, meta = "", {"ratio": got.get("ratio"), "fallback": True,
                             "scrim": got.get("scrim"),
                             "need": got.get("need"), "tries": got.get("tries")}
        elif img is not None:
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=88, optimize=True)
            uri = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
        else:
            meta = {}
    except Exception as e:
        sys.stderr.write("[render-html] 插画合成失败，这一镜走纯色底：%s\n" % e)
        uri, meta = "", {}
    _ART_CACHE[key] = (uri, meta)
    return uri, meta


def build_data(plan, voice, style, size, fps, hud_bar=True, hud_bar_h=0,
               art=None, art_scrim=None, auto_scrim=True, art_fallback=True,
               scene=None, art_max=0):
    """把 shot_plan 摊成前端直接吃的 JSON（不在 JS 里做任何编排决策）。

    P84：`art` 是 `{镜号: 插画路径}`。图**先在 Python 里合成成背景层**（缩放铺满、
    压暗、去饱和、自下而上渐变，与 Pillow 通道同一份 `talk_art.compose_base`），
    再以 data URI 内联进页面。这样两条通道的背景逐像素同源，前端只负责"画上去"，
    JS 里不重复实现一套压暗参数——两边各写一份，迟早会一深一浅。
    """
    W, H = size
    sents = {s["i"]: s.get("text", "") for s in (voice.get("sentences") or [])}
    shots = []
    for k, sh in enumerate(plan.get("shots") or []):
        ids = range(int(sh["from_sentence"]), int(sh["to_sentence"]) + 1)
        full = "".join(sents.get(i, "") for i in ids)
        board = sh.get("board") or "claim-board"
        text = full if board == "chapter-card" else talk_core.headline(full, board)
        num, cap, pct, ca, cb = "", "", None, "", ""
        steps, places, stats = [], [], []
        if board == "data-card":
            num = talk_render._big_number(full)
            cap = talk_core.caption_no_number(full) or ("" if num else text)
            pct = _percent_of(full)
            if pct is not None and not (0 <= pct <= 100):
                pct = None
        elif board == "flow-steps":
            steps = _flow_steps(full)
        elif board == "route-map":
            places = _route_places(full)
        elif board == "stat-grid":
            stats = _stat_items(full) or ([num] if num else [])
            cap = talk_core.caption_no_number(full)
        elif board == "compare-panel":
            ca, cb = _compare_split(full)
        if board in ("flow-steps", "route-map", "stat-grid"):
            # 这三类板的标题是"整句概括"，不能走 headline（headline 取最短分句，
            # 对"先倒带，再定位，然后放大波形"会只取"然后放大波形"，标题就废了）
            text = full.strip().rstrip("。！？!?… ")
            if len(text) > 26:
                text = text[:25] + "…"
        sid = sh.get("id") or ("s%04d" % (k + 1))
        a_uri, a_meta = _art_uri((art or {}).get(sid), size, style, art_scrim, auto_scrim,
                                 fallback=art_fallback)
        shots.append({
            "id": sid,
            "board": board,
            "prop": sh.get("prop") or "",
            "label": talk_core.PROP_LABEL.get(sh.get("prop") or "", ""),
            "text": text,
            "full": full,
            "num": num,
            "cap": cap,
            "pct": pct,
            "ca": ca,
            "cb": cb,
            "steps": steps,
            "places": places,
            "stats": stats,
            "t0": float(sh.get("in") or 0.0),
            "t1": float(sh.get("out") or 0.0),
            "dur": max(0.05, float(sh.get("dur") or 0.05)),
            "idx": k + 1,
            # P84：这一镜有没有插画背景（data URI）。空串 = 还是纯色底 + 网格。
            "art": a_uri,
            # P86：这一镜实际用的压暗值与量到的对比度（adaptive 之后每镜可能不同）
            "art_scrim": a_meta.get("scrim"),
            "art_ratio": a_meta.get("ratio"),
            # P87：压到最暗仍不够 → 这一镜没给背景，账上要写清是"降级"而不是"没配图"
            "art_fallback": bool(a_meta.get("fallback")),
        })
    total = float(plan.get("total_sec") or (shots[-1]["t1"] if shots else 0.0))
    _scrims = sorted([s["art_scrim"] for s in shots if s.get("art") and s.get("art_scrim") is not None])
    _scrim_rep = _scrims[len(_scrims) // 2] if _scrims else (None if art_scrim is None
                                                             else round(float(art_scrim), 3))
    return {
        "w": W, "h": H, "fps": fps, "total": round(total, 3),
        "style": style, "title": (voice.get("title") or ""),
        # 竖屏不是横屏裁一刀：字要更大（W 只有 1080，按 W 比例给字号会显得又小又空），
        # 主体也要往下挪（0.36H 才接近视觉中心，0.32H 在一个 1920 高的画面里偏高）。
        "portrait": H > W,
        # P54：底部进度条由谁画。True=画布画（老行为），False=交给 T5 的 ffmpeg drawbox
        "hud_bar": bool(hud_bar),
        # P55：条高（px）。0 = 让画布按帧高自己算（0.0035×H，最少 4px），和
        # hud_overlay.bar_height() 同一套公式；给正数就是钉死（横屏老片复查用）。
        "hud_bar_h": int(hud_bar_h or 0),
        # P84：几镜带插画 / 压暗值。交付时"有没有插画"不该只能靠翻帧目录数。
        "art_n": sum(1 for s in shots if s.get("art")),
        # P110：张数上限（0 = 不限），和 Pillow 通道同名字段
        "art_max": int(art_max or 0),
        # P86：自适应之后每镜可能压得不一样，顶层记**中位数**（和 Pillow 通道同口径），
        # 明细在每镜的 art_scrim，整份清单在 art_scrims。
        "art_scrim": _scrim_rep,
        "art_scrims": [s["art_scrim"] for s in shots if s.get("art")],
        "art_auto": bool(auto_scrim),
        # P87：降级镜数（压到最暗仍不够，已退回纯色底）。0 与"没这个字段"必须能分开——
        # 前者是"查过，没有"，后者是"没查"，报告里对这两件事的结论不一样。
        "art_fallback_n": sum(1 for s in shots if s.get("art_fallback")),
        # P88：程序化氛围层参数（core.js 的 SC 直接吃这一份）。与 Pillow 通道同一个
        # talk_scene.payload 出口 —— 两条通道的配方、种子、跳格必须来自同一处，
        # 各写一份迟早一条有光斑、另一条没有。
        "scene": scene or {"on": False},
        "shots": shots, "n": len(shots),
    }


_SHELL = r"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>talk scene</title>
<style>
  html,body{margin:0;padding:0;background:#000;overflow:hidden}
  canvas{display:block}
</style></head>
<body><canvas id="c"></canvas>
<script>
__SCENE_JS__
</script></body></html>
"""


def scene_manifest():
    """scenes/manifest.json：图板的唯一登记处（顺序即加载顺序）。"""
    return json.loads((SCENES_DIR / "manifest.json").read_text(encoding="utf-8"))


def scene_files():
    """要内联进页面的 JS 文件：第三方库 + 内核 + 登记过的图板 + 收官 boot。

    顺序有讲究：vendor（three）必须排在内核之前——图板里 `typeof THREE` 是运行时判断，
    但 WebGL 是否可用的探针在文件加载时就要跑，晚一步就会先判"不可用"。
    boot 必须最后：图板是"注册式"加载的，首帧要等注册完才画得出。
    """
    m = scene_manifest()
    files = [SCENES_DIR / (v["file"]) for v in (m.get("vendor") or [])]
    files.append(SCENES_DIR / (m.get("core") or "core.js"))
    for b in m.get("boards") or []:
        files.append(SCENES_DIR / b["file"])
    files.append(SCENES_DIR / (m.get("boot") or "boot.js"))
    return files


@lru_cache(maxsize=8)
def _scene_js(_stamp):
    """内核 + 各图板拼成一段 JS。_stamp 是全部文件 mtime 的指纹，改文件自动失效。

    内联而不是外链：产物必须自包含（file:// 下没有相对路径问题，也不会有
    盘符在 filter/输入里的转义坑），单测里"无外链资源"那条守的就是这件事。
    """
    out = []
    for f in scene_files():
        out.append("// == %s ==" % f.relative_to(SCENES_DIR).as_posix())
        out.append(f.read_text(encoding="utf-8").rstrip())
    return "\n".join(out)


def _stamp():
    return tuple((f.as_posix(), f.stat().st_mtime_ns) for f in scene_files())


def build_html(path: Path, data: dict) -> Path:
    html = (_SHELL
            .replace("__SCENE_JS__", _scene_js(_stamp()))
            .replace("__DATA__", json.dumps(data, ensure_ascii=False))
            .replace("__FONT_HEAD__", FONT_HEAD)
            .replace("__FONT_SANS__", FONT_SANS))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html, encoding="utf-8")
    return path


def render(data, out_html: Path, out_frames: Path, shot: str = "jpg", pw_js=None,
           reuse_static: bool = True, static_diff: float = 0.02,
           shot_quality: int = 94, shot_cdp: bool = False, max_copy: int = 0,
           hud_bar: bool = True, hud_second: bool = True,
           art_wait_ms: int = 20000, no_art: bool = False):
    build_html(out_html, data)
    js = Path(pw_js or DEFAULT_PW_JS)
    if not js.is_file():
        raise RuntimeError("缺 %s（playwright 快通道）" % js)
    fps = int(data["fps"])
    dur = float(data["total"])
    args = ["node", str(js), "--html", str(out_html), "--out", str(out_frames),
            "--fps", str(fps), "--dur", "%.3f" % dur,
            "--size", "%dx%d" % (data["w"], data["h"]), "--shot", shot,
            "--quality", str(int(shot_quality))]
    # P53：截图改走 CDP 的 optimizeForSpeed（默认开）。关掉就退回 playwright 的
    # page.screenshot()——同一条命令，但不给这个标志，编码走慢路径。
    if not shot_cdp:
        args += ["--shot-cdp", "0"]
    # P54：画布里只留"按秒跳"的时间码。时间码一秒才变一次，指纹看不见那点角标，
    # 所以显式告诉渲染器"整秒变了就必须真渲一帧"——这一条比任何像素阈值都可靠。
    if hud_second:
        args += ["--hud-second", "1"]
    # P52：静帧复用。实测 253 帧里 244 帧与上一帧完全相同——逐帧截图+编码等于白烧。
    if reuse_static:
        # P53：连续复制上限。常驻 HUD 是每帧都在变的（时间码 + 底部进度条），指纹看不
        # 见它；不限长的话进度条会被冻住（实测最长连复制 121 帧 = 4.0s）。默认 0.2s。
        if max_copy == 0:
            max_copy = max(1, int(round(fps * 0.2)))
        # max_copy < 0：显式"不限"（复现 P52 的老行为时用），原样透传给 JS
        args += ["--reuse-static", "1", "--static-diff", "%.2f" % float(static_diff),
                 "--max-copy", str(int(max_copy))]
    else:
        max_copy = 0
    if art_wait_ms:
        args += ["--art-wait-ms", str(int(art_wait_ms))]
    if no_art:
        args += ["--no-art", "1"]
    r = subprocess.run(args, capture_output=True, text=True)
    reuse = {}
    art_ready = {}
    for line in (r.stdout or "").splitlines():
        if line.startswith("ART_READY "):
            try:
                art_ready = json.loads(line.split(" ", 1)[1])
            except Exception:
                art_ready = {}
            continue
        if line.startswith("STATIC_REUSE "):
            try:
                reuse = json.loads(line.split(" ", 1)[1])
            except Exception:
                reuse = {}
            continue                       # 这行是给机器读的，别打到控制台
        print(line, flush=True)
    if r.returncode != 0:
        raise RuntimeError("playwright 渲染失败：" + ((r.stderr or r.stdout or "")[-500:]))
    ext = "png" if shot == "png" else "jpg"
    return {
        "mode": "html", "fps": fps, "ar": None, "size": [data["w"], data["h"]],
        "ext": ext, "dir": str(out_frames).replace("\\", "/"),
        # P54：底部进度条到底画在画布里、还是留给 T5 的 ffmpeg 画
        "hud_bar": bool(hud_bar),
        # P55：条高，T5 按这个数叠（0 = 按帧高自动，两边同一套公式）
        "hud_bar_h": int(data.get("hud_bar_h") or 0),
        "count": max(1, round(dur * fps)), "dur": dur,
        "reuse": reuse,
        # P84：几镜带插画（T4 的账与本文件同名字段，便于直接读）
        "art_n": int(data.get("art_n") or 0),
        # P84：插画就绪的门。ok/fail/timeout 三态都要落进账里 ——
        # "等了但没等到"和"根本没插画"必须能分开，否则背景缺失会被当成没配。
        "art": dict(art_ready or {}, n=int(data.get("art_n") or 0),
                    scrim=data.get("art_scrim"),
                    # P86：每镜的压暗档与整份清单（自适应后不再是一个数）
                    scrims=[s.get("art_scrim") for s in data["shots"] if s.get("art")],
                    auto=bool(data.get("art_auto", True))),
        "frames": [{"id": s["id"], "board": s["board"], "in": s["t0"], "out": s["t1"],
                    "dur": s["dur"], "art": bool(s.get("art")),
                    # P86：复查"这一镜为什么这么暗"要有据可查（与 pil 通道同名字段）
                    "scrim": s.get("art_scrim"), "ratio": s.get("art_ratio")}
                   for s in data["shots"]],
        # P88：氛围层账。与 pil 通道同名字段——T4 只认这一个键，两条通道都要报。
        "scene": data.get("scene"),
    }


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", required=True)
    ap.add_argument("--voice", default="")
    ap.add_argument("--out", required=True, help="run 的 frames 目录；帧写进 <out>/html/")
    ap.add_argument("--html", default="", help="场景 HTML 落点（默认 <out>/scene.html）")
    ap.add_argument("--style-file", default="")
    ap.add_argument("--style", default="mystery-dossier")
    ap.add_argument("--ar", default="16:9")
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--shot", choices=("jpg", "png"), default="jpg")
    ap.add_argument("--reuse-static", default="1",
                    help="静帧复用：1 开（默认）/ 0 关，关掉就是逐帧全部真渲")
    ap.add_argument("--static-diff", type=float, default=0.02,
                    help="判定「跟上一帧一样」的灰度平均绝对差阈值（0–255）")
    ap.add_argument("--shot-quality", type=int, default=94,
                    help="JPEG 质量（只影响编码耗时与体积，不影响像素内容）")
    ap.add_argument("--shot-cdp", default="0",
                    help="截图走 CDP optimizeForSpeed：1 开 / 0 关（默认；实测只差 0.3%）")
    ap.add_argument("--max-copy", type=int, default=0,
                    help="连续复制上限（帧）。0 = 按 0.2s×fps 自动算；给 -1 就是不限")
    ap.add_argument("--hud-bar", default="1",
                    help="底部进度条由谁画：1 = 画布（老行为）/ 0 = 交给 T5 的 ffmpeg drawbox")
    ap.add_argument("--hud-bar-h", type=int, default=0,
                    help="进度条高度（px）。0 = 按帧高自动（0.0035×H，最少 4px）")
    # P84：背景层。默认"有就贴、没有就照旧"，所以老 run 一个参数不传也是原样。
    ap.add_argument("--art-dir", default="",
                    help="插画目录（<镜号>.png）。默认还会自动找 <run>/art 与 <run>/.art-cache")
    ap.add_argument("--art-scrim", type=float, default=None,
                    help="底部压暗强度 0–1；不给就按阶梯自适应（0.55 起，不够就抬）")
    # P86：与 Pillow 通道同一个开关名，免得"同一条片子两条通道行为不一样"。
    ap.add_argument("--no-auto-scrim", default="0",
                    help="1 = 不自动抬压暗（固定用 --art-scrim 或默认 0.55）")
    ap.add_argument("--no-art", default="0",
                    help="1 = 这次不贴插画（对照实验 / 复查老片用）")
    ap.add_argument("--art-wait-ms", type=int, default=20000,
                    help="等插画解码的上限（毫秒）；超时就按画好的走，并记一条 timeout")
    # P87：压到最暗仍不过 AA → 这一镜不给背景（默认开，与 Pillow 通道同名同义）
    ap.add_argument("--no-art-fallback", default="0",
                    help="1 = 即使不够也照贴（只要画面，不管字读不读得清）")
    # P88：程序化氛围层。开关/强度/种子/跳格两个通道同名同义（同一份 payload）。
    ap.add_argument("--no-scene", default="0", help="1 = 关掉氛围层（退回死平底色）")
    ap.add_argument("--scene-strength", type=float, default=None, help="0~1，默认 0.6")
    ap.add_argument("--scene-seed", type=int, default=None, help="随机种子（同种子同画面）")
    ap.add_argument("--scene-quant", type=float, default=None, help="画面跳格秒数，默认 0.5")
    a = ap.parse_args(argv)

    plan = json.loads(Path(a.plan).read_text(encoding="utf-8"))
    voice = {}
    if a.voice and Path(a.voice).exists():
        voice = json.loads(Path(a.voice).read_text(encoding="utf-8"))
    style = _load_style(a.style_file, plan.get("style_set") or a.style)
    ar = plan.get("ar") or a.ar
    size = talk_render.SIZE.get(ar, talk_render.SIZE["16:9"])

    _hud_bar = str(a.hud_bar) not in ("0", "false", "no", "off", "")
    out = Path(a.out)
    art = {}
    if str(a.no_art) not in ("1", "true", "yes", "on"):
        art_dir = a.art_dir
        # 防"自食"：插画目录和产出目录同一个，就等于把上一版的帧当插画贴回去
        # （P83 在 Pillow 通道实测踩过：八镜全变成"上一版自己"，日志还是成功）。
        if art_dir:
            try:
                if Path(art_dir).resolve() == out.resolve():
                    sys.stderr.write("[render-html] 插画目录与产出目录相同，已忽略（会自食旧帧）\n")
                    art_dir = ""
            except Exception:
                pass
        try:
            import talk_art
            ids = [s.get("id") for s in (plan.get("shots") or [])]
            art = talk_art.art_map(Path(a.plan).parent, art_dir=(art_dir or None),
                                   style=plan.get("style_set") or a.style, ids=ids)
        except Exception as e:
            sys.stderr.write("[render-html] 插画目录读不了，本批全走纯色底：%s\n" % e)
            art = {}
    # P85：压暗值必须记"实际用的那个"。以前不给 --art-scrim 时账上写 null，
    # 而合成其实用了 DEFAULT_SCRIM —— 复查时看到 null 只能靠猜。
    # P86：自适应之后每镜可能不同，顶层那个数由 build_data 取中位数（明细在每镜）。
    _auto = str(a.no_auto_scrim) not in ("1", "true", "yes", "on")
    _fb = str(a.no_art_fallback) not in ("1", "true", "yes", "on")
    # P88：氛围层参数从 talk_scene 一个出口出（和 Pillow 通道同一份配方）
    scene = None
    try:
        import talk_scene as _ts
        scene = _ts.payload(style,
                            on=str(a.no_scene) not in ("1", "true", "yes", "on"),
                            strength=(_ts.DEFAULT_STRENGTH if a.scene_strength is None
                                      else a.scene_strength),
                            seed=(_ts.DEFAULT_SEED if a.scene_seed is None else a.scene_seed),
                            quant=(_ts.DEFAULT_QUANT if a.scene_quant is None else a.scene_quant))
    except Exception as e:
        sys.stderr.write("[render-html] 氛围层参数读不出来，本批退回死平底色：%s\n" % e)
        scene = None
    # P110：张数上限记进账（`art_map` 已按它截过图）。没这一项，账上"插画 6 镜"
    # 分不清"正好 6 镜有图"还是"上限 6 张、被压掉几张"。
    _art_max = 0
    try:
        _vp = Path(a.plan).parent / "visual_plan.json"
        if _vp.is_file():
            _art_max = int((json.loads(_vp.read_text(encoding="utf-8")) or {}).get("max_n") or 0)
    except Exception:
        _art_max = 0
    data = build_data(plan, voice, style, size, a.fps, hud_bar=_hud_bar,
                      hud_bar_h=a.hud_bar_h, art=art, art_scrim=a.art_scrim,
                      auto_scrim=_auto, art_fallback=_fb, scene=scene,
                      art_max=_art_max)
    if not data["shots"]:
        sys.stderr.write("[render-html] shot_plan 里没有镜头，拒绝渲染\n")
        return 2
    if data["art_n"]:
        print("[render-html] 插画 %d/%d 镜" % (data["art_n"], len(data["shots"])), flush=True)
    if data.get("art_fallback_n"):
        print("[render-html] 其中 %d 镜压到最暗仍不够，已退回纯色底"
              % data["art_fallback_n"], flush=True)
    meta = render(data, Path(a.html) if a.html else (out / "scene.html"),
                  out / "html", shot=a.shot,
                  reuse_static=str(a.reuse_static) not in ("0", "false", "no", "off", ""),
                  static_diff=a.static_diff,
                  shot_quality=a.shot_quality,
                  shot_cdp=str(a.shot_cdp) not in ("0", "false", "no", "off", ""),
                  max_copy=(0 if a.max_copy == 0 else a.max_copy),
                  hud_bar=_hud_bar,
                  art_wait_ms=a.art_wait_ms,
                  no_art=str(a.no_art) in ("1", "true", "yes", "on"))
    meta["ar"] = ar
    (out / "frames.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1),
                                     encoding="utf-8")
    # P51：子进程自己的账（导入 / 干活 / 整段），父进程读它拼进 T4 那行。
    # P52：再补上"每帧多少钱"和静帧复用的命中数——这两个数决定下一批还能怎么省。
    try:
        now = _time.perf_counter()
        frames = int(meta.get("count") or 0)
        work_ms = round((now - _T_IMP1) * 1000, 1)
        reuse = meta.get("reuse") or {}
        loop_ms = reuse.get("loop_ms")
        (out / "timing.json").write_text(json.dumps(
            {"channel": "html", "frames": frames, "import_ms": IMPORT_MS,
             "work_ms": work_ms,
             # 每帧毫秒只算"渲帧的循环"，不把起浏览器那 7–8s 摊进每一帧里
             "per_frame_ms": (round(float(loop_ms) / frames, 1)
                              if loop_ms and frames else None),
             "loop_ms": loop_ms, "launch_ms": reuse.get("launch_ms"),
             "rendered": reuse.get("rendered"), "copied": reuse.get("copied"),
             "reuse_on": bool(reuse.get("reuse")),
             "draw_ms": reuse.get("draw_ms"), "thumb_ms": reuse.get("thumb_ms"),
             "shot_ms": reuse.get("shot_ms"),
             # P53：单次/单帧的单价 —— 总耗时会被"渲了几帧"稀释，单价才能横向比
             "thumb_per_ms": (round(float(reuse.get("thumb_ms") or 0) / frames, 2)
                              if frames and reuse.get("thumb_ms") is not None else None),
             "shot_per_ms": (round(float(reuse.get("shot_ms") or 0)
                                   / max(1, int(reuse.get("rendered") or 0)), 1)
                             if reuse.get("shot_ms") is not None else None),
             "shot_cdp": bool(reuse.get("shot_cdp")), "thumb_px": reuse.get("thumb_px"),
             "shot_quality": reuse.get("shot_quality"),
             "max_copy": reuse.get("max_copy"), "capped": reuse.get("capped"),
             # P54：整秒边界强制真渲了多少次、进度条最后由谁画
             "sec_forces": reuse.get("sec_forces"), "hud_bar": _hud_bar,
             "hud_bar_h": int(data.get("hud_bar_h") or 0),
             # P84：背景层（几镜带插画 / 等图等了多久 / 有没有等超时）
             "art_n": int(data.get("art_n") or 0),
             # P110：张数上限（0 = 不限）
             "art_max": int(data.get("art_max") or 0),
             # P86：自适应之后每镜可能不同 → 顶层中位数 + 整份清单 + 开关状态
             "art_scrims": data.get("art_scrims"),
             "art_auto": data.get("art_auto"),
             # P87：降级镜数（压到最暗仍不够 → 纯色底），与 Pillow 通道同名
             "art_fallback_n": int(data.get("art_fallback_n") or 0),
             # P88：氛围层账（on / strength / seed / quant / recipe），与 Pillow 通道同名
             "scene": data.get("scene"),
             "art": {k: v for k, v in (meta.get("art") or {}).items()
                     if k in ("ok", "fail", "timeout", "wait_ms", "scrim", "auto")},
             "proc_ms": round((now - _T_IMP0) * 1000, 1),
             "at": _time.strftime("%Y-%m-%d %H:%M:%S")},
            ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        pass
    print(json.dumps({"frames": meta["count"], "ar": ar, "mode": "html",
                      "art": int(data.get("art_n") or 0)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())





