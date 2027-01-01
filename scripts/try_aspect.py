# -*- coding: utf-8 -*-
"""P116：把"换幅面试片"从临时脚本转成常驻工具。

为什么要它：P115 用一份临时脚本量了 4:3 与 2.35:1 的条高，量完脚本就留在临时目录里。
下一次想知道 21:9 该按画面高还是按短边算，只能把那份脚本再抄一遍、改三个数——
抄的过程里最容易把 base 换成别的东西，两次结果就没法对着看了。

这里只做一件事：给一幅面、一个条高口径，渲一小段、量出条与画面，落一份账。
不碰任务库、不写 output 之外的产物。

用法：
    python scripts/try_aspect.py --w 2560 --h 1080 --mode h    --tag a21_h
    python scripts/try_aspect.py --w 2560 --h 1080 --mode side --tag a21_side
    python scripts/try_aspect.py --w 1080 --h 1920 --sec 2 --shots 1
    python scripts/try_aspect.py --w 2560 --h 1080 --mode h --tag a21_h --compare output/_tests/p116/a21_side/a21_side.json
    python scripts/try_aspect.py --compare-only --compare a.json --compare b.json

对比（--compare）：把几份账摆成一张表，只列"换幅面会变的那几个数"（条高、填充、
冻帧、尺子、压条、问题数），并对基准写差值。口径不同会直接标出来——
"口径不同"的两次对比没有意义，先看清这一列再读数。

口径说明：
    --mode h     条高按画面高（H*0.0052）
    --mode side  条高按短边（min(W,H)*0.00926）
两条公式写在 scenes/codev.js 的 HUD_H 里，这里不重算，只把两边的数摆出来对账。
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "webapp"))

DEFAULT_BASE = ROOT / "output" / "_tests" / "p96" / "gate3_9x16" / "edit.json"
FF = str(ROOT.parent / "OpenMontage" / "tools" / "ffmpeg" / "ffmpeg.exe")

KEEP = ("verdict", "probe_widths", "samples", "bar_off", "bar_h", "bar_left",
        "bar_full_px", "fill_pct", "rate_ratio", "frozen_pct", "max_jump_steps",
        "quant_px", "freeze_window", "sub_note")

# P119：并排选帧的候选。太靠前的帧常是入场空画面（变化量小），90 以后基本停在同一屏，
# 所以候选中段多放几个；上限 120 保证 3 秒片（90 帧）也覆盖到。
BEST_CANDS = (12, 24, 36, 45, 54, 66, 78, 90, 108)


def _expect_h(h, w, mode):
    """scenes/codev.js 里那几条公式的 Python 对照版，只用来并排给人看。"""
    if mode == "auto":
        # P117：场景里那把尺子的对照（同一把 2.2）
        mode = "side" if (float(w) / max(1.0, float(h))) >= 2.2 else "h"
    if mode == "side":
        return max(4, int(round(min(w, h) * 0.00926)))
    return max(4, int(round(h * 0.0052)))


def _pad(s, w):
    """按显示宽度补空格：中文算 2 列。不这么算，表格对齐永远是歪的。"""
    s = str(s)
    n = sum(2 if ord(ch) > 127 else 1 for ch in s)
    return s + " " * max(0, w - n)


def gap_to_content(geom):
    """P119：条顶到"内容底"还剩多少行。

    这个数以前没有，于是"条压不压内容"只能靠肉眼。压条次数（overlap_n）只说
    "压上了没有"，不说"还差多少"。余量为负 = 已经压进去多少行；为正 = 还有多少
    空当可以利用。换幅面时它变得比条高还快（条的 y 跟安全区走，内容底跟排版走）。
    """
    g = geom or {}
    try:
        y = float(g.get("hud_y"))
        b = float(g.get("content_bottom"))
    except (TypeError, ValueError):
        return None
    return int(round(y - b))


def measure_lufs(path):
    """用 ffmpeg 的 ebur128 量整条响度。返回 (integrated LUFS, true peak dB) 或 (None, None)。

    为什么不用 astats：astats 给的是 RMS/峰值，而"响度"在发布口径里是 LUFS（K 加权）。
    两者差 1–3 LU 是常态，拿 RMS 冒充 LUFS 会让"这条偏轻"的判断时对时错。
    """
    p = Path(str(path or ""))
    if not p.is_file():
        return None, None
    try:
        r = subprocess.run([FF, "-hide_banner", "-nostats", "-i", str(p),
                            "-af", "ebur128=peak=true:framelog=quiet", "-f", "null", "-"],
                           capture_output=True, text=True, timeout=600)
        err = r.stderr or ""
    except Exception:
        return None, None
    lufs = peak = None
    for line in err.splitlines():
        s = line.strip()
        if s.startswith("I:") and "LUFS" in s:
            try:
                lufs = round(float(s.split("I:")[1].split("LUFS")[0].strip()), 2)
            except Exception:
                pass
        elif s.startswith("Peak:") and "dBFS" in s:
            try:
                peak = round(float(s.split("Peak:")[1].split("dBFS")[0].strip()), 2)
            except Exception:
                pass
    return lufs, peak


def audio_cells(audio_path=None, audio_dir=None):
    """把声音那三项量出来：人声时长 / 整体响度 / 底乐过零率。

    为什么这三项：换幅面本身不动声音，但"改了口播参数顺带跑一次试片"是常事。
    对比表里只有画面数时，声音那边变了多少全靠耳朵——而耳朵记不住上一版。
    数据来源分工：人声时长读 voice.json（管线自己记的），响度必须实测（json 里
    没有统一口径），过零率读 music.json（底子的指纹，量出来才知道换没换档）。
    """
    out = {"voice_sec": None, "lufs": None, "peak_db": None, "zc": None, "bed": None}
    d = Path(str(audio_dir)) if audio_dir else None
    if d and d.is_dir():
        vj = d / "voice.json"
        if vj.is_file():
            try:
                v = json.loads(vj.read_text(encoding="utf-8"))
                out["voice_sec"] = v.get("speech_sec")
            except Exception:
                pass
        mj = d / "music.json"
        if mj.is_file():
            try:
                m = json.loads(mj.read_text(encoding="utf-8"))
                out["zc"] = m.get("zc")
                out["bed"] = m.get("bed")
            except Exception:
                pass
    lufs, pk = measure_lufs(audio_path) if audio_path else (None, None)
    out["lufs"], out["peak_db"] = lufs, pk
    if all(v is None for v in (out["voice_sec"], out["lufs"], out["zc"])):
        return None
    return out


def _cmp_cells(doc):
    """从一份账里挑出"换个幅面会变的那几个数"，别的都不进对比表。"""
    g = doc.get("geom") or {}
    hud = doc.get("hud") or {}
    return {
        "tag": doc.get("tag") or "?",
        "size": "%sx%s" % (doc.get("w"), doc.get("h")),
        "ratio": ("%.2f" % (float(doc.get("w") or 0) / max(1.0, float(doc.get("h") or 1)))),
        # 口径：给的是 auto 时，真正用的是场景解析出来的那个（否则表里两行都写 auto，
        # 底下却写"口径相同"，读的人会以为它们用了同一把公式）
        "mode_in": doc.get("mode") or "?",
        "mode": doc.get("mode_resolved") or doc.get("mode") or "?",
        "hud_h": g.get("hud_h"),
        "expect": doc.get("hud_h_expect"),
        "fill": hud.get("fill_pct"),
        "frozen": hud.get("frozen_pct"),
        "ruler": hud.get("probe_widths"),
        "jump": hud.get("max_jump_steps"),
        "overlap": g.get("overlap_n"),
        "gap": (doc.get("gap_to_content") if doc.get("gap_to_content") is not None
                else gap_to_content(g)),
        "pad_top": g.get("pad_top"),
        "problems": len(doc.get("problems") or []),
        "warnings": len(doc.get("warnings") or []),
        # P121：声音三项。没有声音数据时留 None——表里显示 "—"，
        # 对比里这两条都算"一样"（都没量），不会假装"声音没变"。
        "voice_sec": _audio_of(doc, "voice_sec"),
        "lufs": _audio_of(doc, "lufs"),
        "zc": _audio_of(doc, "zc"),
    }


def _audio_of(doc, key):
    a = (doc.get("audio") or {}) if isinstance(doc, dict) else {}
    return a.get(key) if isinstance(a, dict) else None


CMP_COLS = (
    ("幅面", "size", 12), ("比", "ratio", 6), ("给的", "mode_in", 6),
    ("口径", "mode", 6),
    ("条高", "hud_h", 6), ("公式", "expect", 6), ("余量", "gap", 6),
    ("填充%", "fill", 7),
    ("冻%", "frozen", 6), ("尺子", "ruler", 10), ("跳", "jump", 6),
    ("压条", "overlap", 5), ("问题", "problems", 5), ("提醒", "warnings", 5),
    # P121：声音三项并进同一张表。换幅面不常动声音，但"顺手改了旁白再跑一次试片"
    # 是常事；不列出来，人只能靠耳朵记上一版。
    ("人声s", "voice_sec", 7), ("响度", "lufs", 6), ("底子zc", "zc", 8),
)

# 「上一次 vs 这一次」只比这几项（P120）。别的键（时间戳、路径、mp4 字节）每跑一次
# 都会变，拿它们判"有变化"等于天天报有变化，判据就废了。
AGAINST_KEYS = (
    ("hud_h", "条高"), ("expect", "公式值"), ("gap", "余量"), ("fill", "填充%"),
    ("frozen", "冻%"), ("ruler", "尺子"), ("jump", "跳步"), ("overlap", "压条"),
    ("problems", "问题数"), ("warnings", "提醒数"), ("mode", "口径"),
    ("voice_sec", "人声时长"), ("lufs", "响度"), ("zc", "底子过零率"),
)


def _as_cells(doc):
    """把一份账化成对比用的那一行。已经是行（sweep.json 的 items 里那种）就原样用。

    为什么要这一层：`--against` 可以直接给一份 sweep 总账，里面同幅面的那一条本来就是
    _cmp_cells 的产物；再化一次会把"size/tag"这些自己算出来的字段弄丢。
    """
    if isinstance(doc, dict) and "size" in doc and "tag" in doc and "shots" not in doc:
        return dict(doc)
    return _cmp_cells(doc)


def _pick_from_sweep(doc, w, h):
    """sweep 总账里按同一幅面挑一条；不是总账或没这一幅面就回 None。"""
    items = doc.get("items") if isinstance(doc, dict) else None
    if not isinstance(items, list):
        return None
    want = "%sx%s" % (w, h)
    for it in items:
        if isinstance(it, dict) and str(it.get("size")) == want:
            return it
    return None


def diff_verdict(base, cur):
    """两趟之间到底变了没有，用一句话说清。

    为什么值得单独写一句：跑试片最常见的困惑不是"变了多少"，而是"我改的东西到底
    进去了没有"。十几项全一样时，比出一张全是 0 的表反而看不出结论——所以没变就
    直说"一致，可能没生效"，让人去查改动有没有落进这张表。
    """
    a, b = _as_cells(base), _as_cells(cur)
    same, diff = [], []
    for k, name in AGAINST_KEYS:
        va, vb = a.get(k), b.get(k)
        if va == vb:
            same.append(name)
        else:
            diff.append("%s %s → %s" % (name, va, vb))
    if not diff:
        return ("和上一次完全一致（%d 项一项没动）——要么这次改的东西没进到这张表，"
                "要么它本来就不影响条高与填充" % len(same))
    return "和上一次比变了 %d 项：%s（另有 %d 项没动）" % (
        len(diff), " · ".join(diff), len(same))


def find_prev(out_dir, tag):
    """在同目录里找"上一次"的账：排除本次将写的那个名字，取修改时间最新的一份。

    为什么要排除本次：账是跑完才写，同一路径上一次的账此刻还在原地——不排除就能拿
    到自己这一份（上一轮遗留下来的同名文件），比出来永远是"完全一致"。
    """
    out = Path(out_dir)
    if not out.is_dir():
        return None
    me = "%s.json" % tag
    cand = [p for p in out.glob("*.json") if p.is_file() and p.name != me]
    if not cand:
        return None
    cand.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return cand[0]



def cmp_table(docs):
    """把几份账摆成一张表。第一个是基准，后面每个都写"差多少"。"""
    rows = [_as_cells(d) for d in docs]

    def _w(s):
        return sum(2 if ord(ch) > 127 else 1 for ch in str(s))

    # 第一列按最长那个 tag 定宽：写死一个数，标签一长就把下一列压花了
    w0 = max([11] + [_w(r["tag"]) + 2 for r in rows])
    head = _pad("项", w0) + "".join(_pad(t, w) for t, _k, w in CMP_COLS)
    out = [head, "-" * len(head)]
    for r in rows:
        out.append(_pad(r["tag"], w0) + "".join(_pad(r.get(k, "—"), w) for _t, k, w in CMP_COLS))
    # 只对"换幅面最该看"的三项写差：条高、填充率、冻帧。别的差值没人看。
    if len(rows) > 1:
        base = rows[0]
        out.append("")
        out.append("与基准（%s）比：" % base["tag"])
        for r in rows[1:]:
            bits = []
            for k, name in (("hud_h", "条高"), ("fill", "填充"), ("frozen", "冻"),
                            ("overlap", "压条")):
                a, b = base.get(k), r.get(k)
                try:
                    d = float(b) - float(a)
                    bits.append("%s %+.2f" % (name, d))
                except (TypeError, ValueError):
                    bits.append("%s —" % name)
            same = "口径相同" if base.get("mode") == r.get("mode") else "口径不同"
            out.append("  %s vs %s：%s · %s" % (r["tag"], base["tag"], " · ".join(bits), same))
    return "\n".join(out)


def _mp4_of(doc):
    """一份账的成片在哪。老账只有文件名，就按名字在 output 下找一次，唯一才认。"""
    out = Path(str(doc.get("out") or ""))
    name = str(doc.get("mp4") or "")
    if not name:
        return None
    if str(out):
        p = out / name
        if p.is_file():
            return p
    cands = [q for q in (ROOT / "output").glob("**/" + Path(name).name) if q.is_file()]
    return cands[0] if len(cands) == 1 else None


def _gray96(mp4, idx, fps):
    """取第 idx 帧 → 96x54 灰度原始像素。并排选帧只比"画面结构差多少"，不比像素。

    不用 PIL 解码：这里要做的是"同一时刻、不同幅面"的粗比对，缩放与灰度都在
    ffmpeg 里做掉，省一次落盘。
    """
    try:
        r = subprocess.run([FF, "-y", "-hide_banner", "-loglevel", "error",
                            "-i", str(mp4), "-ss", "%.4f" % (max(0, int(idx)) / fps),
                            "-frames:v", "1", "-vf", "scale=96:54,format=gray",
                            "-f", "rawvideo", "-"], capture_output=True, timeout=60)
    except Exception:
        return None
    return r.stdout if len(r.stdout) == 96 * 54 else None


def best_frame(docs, cands=BEST_CANDS):
    """P119：并排图默认取哪一帧，不再写死 45。

    取"几份账之间差得最多"的那一帧：换幅面以后，条高、标题行数、留白都变了，
    但入场第一帧（第 0 帧）常常还是同一张空画面，取到它等于什么都没比。
    做法是把每个候选帧在每份账里都抠成 96x54 灰度，两两算平均绝对差，
    差得最多者入选。任何一帧取不齐就退回旧的固定帧，账上写明是退回来的。
    """
    fps_by = [float(d.get("fps") or 30) for d in docs]
    mp4s = [_mp4_of(d) for d in docs]
    if not mp4s or any(m is None for m in mp4s):
        return 45, "取不到成片，退回固定第 45 帧"
    best, best_d = None, -1.0
    detail = []
    for idx in cands:
        gs = []
        for m, fps in zip(mp4s, fps_by):
            g = _gray96(m, idx, fps)
            if g is None:
                gs = []
                break
            gs.append(g)
        if len(gs) < 2:
            continue
        tot, n = 0, 0
        for i in range(len(gs)):
            for j in range(i + 1, len(gs)):
                d = sum(abs(a - b) for a, b in zip(gs[i], gs[j])) / float(len(gs[0]))
                tot += d
                n += 1
        avg = tot / max(1, n)
        detail.append((idx, round(avg, 2)))
        if avg > best_d:
            best, best_d = idx, avg
    if best is None:
        return 45, "候选帧都取不齐，退回固定第 45 帧"
    return best, "候选帧两两灰度差：%s → 取 %d（差 %.2f）" % (
        " / ".join("%d:%.2f" % (i, v) for i, v in detail), best, best_d)


def _grab_frame(doc, idx, dst_img):
    """从一份账的成片里抠出第 idx 帧，落到 dst_img。取不到就说取不到。

    P118：对比表只有数，没有画面。两个人对着 "条高 6 vs 8" 争不出哪种好看——
    得把两张画面摆在一起看。这里只做"取一帧"这一件事，成片不在就返回 False，
    由调用方在图上照实写"没有成片"，不拿别的帧冒充。
    """
    mp4 = _mp4_of(doc)
    if mp4 is None:
        return False
    fps = float(doc.get("fps") or 30)
    # -ss 放在 -i 后面才是精确定位：放前面是快速定位，关键帧一拍就偏好几帧，
    # 两张图取的其实是不同时刻，"同一帧并排"这句话就不成立了。
    subprocess.run([FF, "-y", "-hide_banner", "-loglevel", "error",
                    "-i", str(mp4), "-ss", "%.4f" % (max(0, int(idx)) / fps),
                    "-frames:v", "1", "-q:v", "2", str(dst_img)],
                   capture_output=True)
    return dst_img.is_file()


def pair_frames(docs, dst, idx=45, width=1240, title=None):
    """P118：把几份试片账的同一帧摆成一张竖排对比图。

    上面一栏是整幅（等比内缩，完整可见），下面一栏是同一帧的底部剖面
    （按原画幅裁底部安全区再放大）——条厚差 2px 在整幅里几乎看不出来，
    放大到底部才看得清"这条到底有多厚、离底边多远"。
    """
    import re
    from PIL import Image, ImageDraw, ImageFont

    BG, FG, DIM = (13, 17, 23), (230, 237, 243), (139, 148, 158)
    GOLD, OK, BAD, LINE, CARD = (201, 162, 39), (95, 211, 154), (226, 104, 106), (48, 54, 61), (20, 25, 33)
    F = lambda s: ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", s)      # noqa: E731
    FB = lambda s: ImageFont.truetype("C:/Windows/Fonts/msyhbd.ttc", s)   # noqa: E731

    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    for d in docs:
        tag = re.sub(r"[^0-9A-Za-z_-]", "_", str(d.get("tag") or "x"))
        tmp = dst.parent / ("_pair_frame_%s.jpg" % tag)
        if _grab_frame(d, idx, tmp):
            rows.append((d, Image.open(tmp).convert("RGB"), tag))
        else:
            rows.append((d, None, tag))

    pad, lab_w, gap, box_h = 24, 250, 16, 292
    box_w = width - 2 * pad - lab_w - gap
    pieces = []
    for d, im, tag in rows:
        g = d.get("geom") or {}
        hd = d.get("hud") or {}
        if im is None:
            pieces.append((d, None, None, 96, g, hd))
            continue
        w0, h0 = im.size
        sc = min(box_w / float(w0), box_h / float(h0))
        tw, th = max(1, int(w0 * sc)), max(1, int(h0 * sc))
        thumb = im.resize((tw, th), Image.LANCZOS)
        # 剖面按"原尺寸"裁：取中间竖条 + 条上下各 24 行，1:1 摆出来。
        # 为什么不放大也不缩到同宽：三个幅面缩到同一个宽度，缩放率就各不相同，
        # 6px 的条可能比 10px 的画得还粗，看着像"条厚反了"。1:1 才是可比的。
        # 为什么锚在 hud_y 而不是"画底 56 行"：竖屏的条不在最底——底部安全区 216，
        # 条贴的是安全区顶（距画底还有 194 行），按画底截根本截不到条，剖面会全黑。
        try:
            hy = int(g.get("hud_y") or 0)
            hh = int(g.get("hud_h") or 0)
        except (TypeError, ValueError):
            hy, hh = 0, 0
        if hy:
            y0 = max(0, hy - 24)
            y1 = min(h0, hy + hh + 24)
        else:
            y0, y1 = max(0, h0 - 56), h0
        cw = min(w0, box_w)
        x0 = max(0, (w0 - cw) // 2)
        strip = im.crop((x0, y0, x0 + cw, y1))
        rh = 18 + max(th, 112) + 10 + strip.size[1] + 14
        pieces.append((d, thumb, strip, rh, g, hd))

    head_h, foot_h = 56, 44
    total_h = pad + head_h + sum(p[3] + gap for p in pieces) + foot_h
    canvas = Image.new("RGB", (width, total_h), BG)
    dr = ImageDraw.Draw(canvas)
    dr.text((pad, 18), title or ("同一帧并排 · 第 %d 帧" % idx), font=FB(21), fill=FG)
    dr.text((width - pad - 300, 24), "口径与条高写在每行左边", font=F(12), fill=DIM)

    y = pad + head_h
    for d, thumb, strip, rh, g, hd in pieces:
        dr.rounded_rectangle((pad, y, width - pad, y + rh), 8, fill=CARD, outline=LINE)
        lx, ly = pad + 14, y + 10
        dr.text((lx, ly), str(d.get("tag") or "—"), font=FB(15), fill=GOLD)
        ly += 24
        w_, h_ = int(d.get("w") or 0), int(d.get("h") or 0)
        dr.text((lx, ly), "%dx%d · %.2f:1" % (w_, h_, (w_ / h_) if h_ else 0),
                font=F(12), fill=FG)
        ly += 20
        resolved = str(d.get("mode_resolved") or d.get("mode") or "—")
        dr.text((lx, ly), "口径 %s 判成 %s" % (str(d.get("mode") or "—"), resolved),
                font=F(12), fill=DIM)
        ly += 20
        try:
            bar = float(g.get("hud_h") or 0)
        except (TypeError, ValueError):
            bar = 0.0
        try:
            fill = float(hd.get("fill_pct") or 0)
        except (TypeError, ValueError):
            fill = 0.0
        dr.text((lx, ly), "条高 %.0fpx · 填充 %.1f%%" % (bar, fill), font=F(12), fill=OK)
        ly += 20
        # 条底到画底还有多少行：竖屏与横屏差得远（194 对 47），不写出来
        # 会让人以为"条都贴底"。
        try:
            gap_px = max(0, int(d.get("h") or 0) - int(g.get("hud_y") or 0) - int(g.get("hud_h") or 0))
        except (TypeError, ValueError):
            gap_px = 0
        dr.text((lx, ly), "条底距画底 %dpx · 压条 %s 次" % (gap_px, str(g.get("overlap_n", "—"))),
                font=F(12), fill=DIM)
        ly += 20
        dr.text((lx, ly), "尺子 %s" % str(hd.get("probe_widths") or "—"), font=F(12), fill=DIM)

        px = pad + lab_w + gap
        if thumb is None:
            dr.text((px + 12, y + rh // 2 - 10), "没有成片可看（账里没留下 mp4 或它已被清掉）",
                    font=F(13), fill=BAD)
        else:
            py = y + 14
            canvas.paste(thumb, (px + (box_w - thumb.size[0]) // 2, py))
            sy = py + max(thumb.size[1], 112) + 10
            canvas.paste(strip, (px, sy))
            dr.rectangle((px, sy, px + strip.size[0] - 1, sy + strip.size[1] - 1), outline=LINE)
            dr.text((px + 6, sy - 14), "条上下各 24 行 · 原尺寸裁中间 %d 宽（条厚就是左边那个 px 数）"
                    % strip.size[0], font=F(11), fill=DIM)
        y += rh + gap

    dr.line((pad, total_h - foot_h + 6, width - pad, total_h - foot_h + 6), fill=LINE)
    dr.text((pad, total_h - foot_h + 14),
            "两条对照：整幅看构图与安全区，剖面看条厚；口径不同（auto 判成 side / h）的两次不能直接读差值。",
            font=F(12), fill=DIM)
    canvas.save(dst)
    return dst


def run(w, h, sec, shots, mode, tag, out_dir, base, style, keep_frames, audio=None, audio_dir=None):
    import codev_render
    import check_talk

    base = Path(base)
    edit = json.loads(base.read_text(encoding="utf-8"))
    edit["w"], edit["h"] = int(w), int(h)
    edit["total_sec"] = float(sec)
    # 帧数与时长要自己对齐：只改 total_sec 不改 frames，渲染器会按老帧数出一段
    # 长短短片，ffmpeg 再 -t 截断，量出来的填充率就不是这一段该有的样子。
    edit["frames"] = int(round(float(sec) * float(edit.get("fps") or 30)))
    edit["style"] = style
    # 口径写进 edit：渲染器读它决定条高，跟真跑走同一条路（不是在这里预算一个数塞进去）
    # P117：auto 也照原样写进去——场景自己有 2.2 那把尺子，试片正好验它；
    # 真正跑任务时 C1 的 build() 会先落成实际的 side / h，这里不替它做。
    edit["hud_h_mode"] = {"side": "side", "h": "h"}.get(mode, "auto")
    if shots and len(edit.get("shots") or []) > int(shots):
        edit["shots"] = edit["shots"][:int(shots)]

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    print("\n=== %s · %dx%d · %.1fs · %d 帧 · %d 镜 · 条高口径 %s ===" % (
        tag, edit["w"], edit["h"], edit["total_sec"], edit["frames"],
        len(edit.get("shots") or []), edit["hud_h_mode"]))

    ext, static, log = codev_render.render(edit, out / "frames", reuse=True,
                                           max_copy=6, ext="jpg", timeout=1800)
    print("渲了 %s 帧 / 复制 %s" % (static.get("rendered"), static.get("copied")))
    geom = static.get("geom") or {}
    print("GEOM =", json.dumps(geom, ensure_ascii=False))

    mp4 = out / ("%s.mp4" % tag)
    subprocess.run([FF, "-y", "-hide_banner", "-loglevel", "error",
                    "-framerate", str(edit.get("fps") or 30),
                    "-i", str(out / "frames" / "%05d.jpg"),
                    "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
                    "-map", "0:v:0", "-map", "1:a:0", "-t", str(edit["total_sec"]),
                    "-vf", "fps=%d,format=yuv420p" % int(edit.get("fps") or 30),
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                    "-c:a", "aac", "-b:a", "160k", str(mp4)], check=True)

    fb = check_talk.find_bar(mp4, edit["w"], edit["h"], edit["total_sec"], zone=0.30)
    m = check_talk.probe_hud_motion(mp4, total=edit["total_sec"],
                                    w=edit["w"], h=edit["h"], bar_zone=0.30)
    p, ww = check_talk.judge_hud(m)
    keep = {k: m.get(k) for k in KEEP}
    print("find_bar =", json.dumps(fb, ensure_ascii=False))
    print("逐帧 =", json.dumps(keep, ensure_ascii=False))
    print("problems =", json.dumps(p, ensure_ascii=False))
    print("warnings =", json.dumps(ww, ensure_ascii=False))

    exp = _expect_h(edit["h"], edit["w"], edit["hud_h_mode"])
    gap = gap_to_content(geom)
    doc = {"tag": tag, "w": edit["w"], "h": edit["h"], "sec": edit["total_sec"],
           "frames": edit["frames"], "mode": edit["hud_h_mode"],
           # 口径要是 auto，这里记下场景自己解析成什么（真跑时 C1 会先落成这个值）
           "mode_resolved": geom.get("hud_h_mode"),
           "style": style, "geom": geom, "hud_h_expect": exp,
           # P119：条顶到内容底的余量（负 = 压进去多少行）
           "gap_to_content": gap,
           "find_bar": fb, "hud": keep, "problems": p, "warnings": ww,
           "rendered": static.get("rendered"), "mp4": str(mp4.name),
           # P118：把成片所在目录也记下来。原来只存文件名，--pair 要取帧就得
           # 靠猜"它在哪"；记一条目录字段比每次按 tag 拼路径可靠。
           "out": str(out), "fps": float(edit.get("fps") or 30),
           "base": str(base),
           # P121：声音三项（量不到就是 None；--audio 没给时不量响度）
           "audio": audio_cells(audio, audio_dir)}
    print("\n—— 这一条 ——")
    print("条高 %s / 公式 %s · 条顶 y=%s · 内容底 y=%s · 余量 %s · 压条 %s 次 · 尺子 %s · 填 %s%%"
          % (geom.get("hud_h"), exp, geom.get("hud_y"), geom.get("content_bottom"),
             ("—" if gap is None else ("%+d" % gap)),
             geom.get("overlap_n"), keep.get("probe_widths"), keep.get("fill_pct")))
    if not keep_frames:
        print("（帧留在 %s；口径加 --drop-frames 才会清）" % (out / "frames"))
    return doc


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--w", type=int, default=1080)
    ap.add_argument("--h", type=int, default=1920)
    ap.add_argument("--sec", type=float, default=3.0)
    ap.add_argument("--shots", type=int, default=2)
    ap.add_argument("--mode", default="h", choices=["auto", "h", "side"])
    ap.add_argument("--style", default=None)
    ap.add_argument("--tag", default=None)
    ap.add_argument("--out", default=None)
    ap.add_argument("--base", default=str(DEFAULT_BASE))
    # P121：声音三项。不给就不量——试片默认只关心条与画面，多跑一次 ffmpeg 没必要。
    ap.add_argument("--audio", default=None, metavar="mp4|wav",
                    help="拿这条音轨量响度（ebur128）与人声时长；给成片或混音都行")
    ap.add_argument("--audio-dir", default=None, metavar="目录",
                    help="voice.json / music.json 在哪个目录（默认取 --audio 的同级目录）")
    ap.add_argument("--keep-frames", action="store_true")
    ap.add_argument("--drop-frames", action="store_true",
                    help="渲完删帧，只留 mp4 与账（复现要重渲，别在取证目录上开）")
    ap.add_argument("--compare", action="append", default=None, metavar="账.json",
                    help="和这些账并排比（可给多次）；本次结果算一份，写在后面")
    ap.add_argument("--against", nargs="?", const="last", default=None, metavar="last|账.json",
                    help="P120：和**上一次**比（不用手写路径）。给 last 或不给值 = 自动找"
                         "同目录里除本次之外最新那份账；也可直接给一份账")
    ap.add_argument("--compare-only", action="store_true",
                    help="不渲，只比 --compare 给的几份账（要 2 份以上）")
    ap.add_argument("--pair", action="store_true",
                    help="另外画一张『同一帧并排』的对比图（要各账的 mp4 还在）")
    ap.add_argument("--pair-frame", default="45",
                    help="并排图取第几帧（默认 45；给 best 则自动取跨账差最多的一帧）")
    ap.add_argument("--pair-out", default=None, help="并排图落到哪（默认落在最后一份账旁边）")
    ap.add_argument("--sweep", default=None, metavar="WxH,WxH,...",
                    help="P119：一次跑完一串幅面（如 1080x1920,1920x1080,1920x816），"
                         "各落一份账，再出一张并排表 + 一张并排图 + 一份总账")
    a = ap.parse_args(argv)

    def _resolve_pair_idx(docs):
        """--pair-frame 支持 best：交给 best_frame 挑，挑完把理由打出来。"""
        if str(a.pair_frame).strip().lower() == "best":
            idx, why = best_frame(docs)
            print("选帧：%s" % why)
            return idx
        try:
            return int(a.pair_frame)
        except (TypeError, ValueError):
            return 45

    if a.sweep:
        sizes = []
        for one in str(a.sweep).split(","):
            one = one.strip().lower()
            if not one:
                continue
            if "x" not in one:
                print("幅面写法不对：%s（要 1080x1920 这样）" % one)
                return 2
            w, h = one.split("x", 1)
            try:
                sizes.append((int(w), int(h)))
            except ValueError:
                print("幅面写法不对：%s" % one)
                return 2
        if len(sizes) < 2:
            print("--sweep 至少给两个幅面（一个幅面不用扫，直接 --w/--h）")
            return 2
        base = Path(a.base)
        if not base.is_file():
            print("底稿不在：%s" % base)
            return 2
        style = a.style or (json.loads(base.read_text(encoding="utf-8")).get("style") or "tech")
        root_out = Path(a.out) if a.out else (ROOT / "output" / "_tests" / "p119"
                                              / ("sweep_" + (a.tag or "auto")))
        docs = []
        for (w, h) in sizes:
            tag = "%dx%d_%s" % (w, h, a.mode)
            out = root_out / ("%dx%d" % (w, h))
            doc = run(w, h, a.sec, a.shots, a.mode, tag, out, base, style, a.keep_frames,
                            audio=a.audio, audio_dir=a.audio_dir)
            (out / ("%s.json" % tag)).write_text(
                json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
            docs.append(doc)
        text = cmp_table(docs)
        print("\n========== 一把扫 %d 个幅面 ==========" % len(docs))
        print(text)
        (root_out / "sweep-compare.txt").write_text(text + "\n", encoding="utf-8")
        idx = _resolve_pair_idx(docs)
        png = Path(a.pair_out) if a.pair_out else (root_out / "sweep-pair.png")
        pair_frames(docs, png, idx=idx)
        summary = {"at": __import__("time").strftime("%Y-%m-%d %H:%M:%S"),
                   "mode": a.mode, "sec": a.sec, "shots": a.shots, "style": style,
                   "base": str(base), "pair_frame": idx, "pair_png": str(png),
                   "table": text,
                   "items": [_cmp_cells(d) for d in docs],
                   "accounts": [str((root_out / ("%dx%d" % (d["w"], d["h"]))
                                     / ("%s.json" % d["tag"]))) for d in docs]}
        (root_out / "sweep.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1),
                                             encoding="utf-8")
        print("总账：%s" % (root_out / "sweep.json"))
        print("对比表：%s" % (root_out / "sweep-compare.txt"))
        print("并排图：%s" % png)
        return 0

    if a.compare_only:
        paths = [Path(p) for p in (a.compare or [])]
        if len(paths) < 2:
            print("--compare-only 要至少两份账：--compare a.json --compare b.json")
            return 2
        docs = []
        for p in paths:
            if not p.is_file():
                print("账不在：%s" % p)
                return 2
            docs.append(json.loads(p.read_text(encoding="utf-8")))
        text = cmp_table(docs)
        print(text)
        dst = paths[-1].parent / (paths[-1].stem + "-compare.txt")
        dst.write_text(text + "\n", encoding="utf-8")
        print("对比账：%s" % dst)
        if a.pair:
            png = Path(a.pair_out) if a.pair_out else (paths[-1].parent / "pair-frames.png")
            pair_frames(docs, png, idx=_resolve_pair_idx(docs))
            print("并排图：%s" % png)
        return 0

    tag = a.tag or ("%dx%d_%s" % (a.w, a.h, a.mode))
    out = Path(a.out) if a.out else (ROOT / "output" / "_tests" / "p117" / tag)
    base = Path(a.base)
    if not base.is_file():
        print("底稿不在：%s" % base)
        print("（换 --base 指一份带 shots 的 edit.json；默认那份是 P96 的 9:16 真跑账）")
        return 2
    style = a.style or (json.loads(base.read_text(encoding="utf-8")).get("style") or "tech")

    # 上一份账必须在 run 之前读进来：run 之后本次账会落在同一路径，届时"上一次"就没了。
    prev, prev_doc = None, None
    if a.against:
        if str(a.against).strip().lower() in ("last", "auto"):
            prev = find_prev(out, tag)
            if prev is None:
                print("（没找到上一次的账：%s 里除本次之外没有别的 json）" % out)
        else:
            cand = Path(a.against)
            prev = cand if cand.is_file() else None
            if prev is None:
                print("（--against 给的账不在：%s）" % cand)
        if prev is not None:
            try:
                prev_doc = json.loads(prev.read_text(encoding="utf-8"))
            except Exception as e:
                print("（上一次的账读不出来，跳过对比：%s）" % e)
                prev_doc = None
            else:
                print("上一次：%s（%s）" % (prev.name, prev_doc.get("at") or "没有时间戳"))
                # 给的是 sweep 总账：按同幅面挑那一条，否则拿总账去比是跨幅面比，没意义
                hit = _pick_from_sweep(prev_doc, a.w, a.h)
                if hit is not None:
                    prev_doc = hit
                    print("（这份总账里有 %dx%d，取那一条比）" % (a.w, a.h))
                elif isinstance(prev_doc.get("items"), list):
                    print("（这份总账里没有 %dx%d 这一条，跳过对比）" % (a.w, a.h))
                    prev_doc = None

    doc = run(a.w, a.h, a.sec, a.shots, a.mode, tag, out, base, style, a.keep_frames,
              audio=a.audio, audio_dir=a.audio_dir)
    dst = out / ("%s.json" % tag)
    dst.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    print("账：%s" % dst)
    if prev_doc is not None:
        line = diff_verdict(prev_doc, doc)
        print("\n—— 和上一次比（%s）——" % prev.name)
        print(line)
        text2 = cmp_table([prev_doc, doc])
        print(text2)
        dst2 = out / ("%s-vs-last.txt" % tag)
        dst2.write_text("%s\n（上一次：%s）\n\n%s\n" % (line, prev, text2), encoding="utf-8")
        print("对比账：%s" % dst2)
    if a.compare:
        docs = []
        for p in [Path(x) for x in a.compare]:
            if p.is_file():
                docs.append(json.loads(p.read_text(encoding="utf-8")))
            else:
                print("（跳过不在的账：%s）" % p)
        docs.append(doc)
        text = cmp_table(docs)
        print("\n—— 并排 ——")
        print(text)
        cdst = out / ("%s-compare.txt" % tag)
        cdst.write_text(text + "\n", encoding="utf-8")
        print("对比账：%s" % cdst)
        if a.pair:
            png = Path(a.pair_out) if a.pair_out else (out / ("%s-pair.png" % tag))
            pair_frames(docs, png, idx=_resolve_pair_idx(docs))
            print("并排图：%s" % png)
    if a.drop_frames:
        n = 0
        for f in (out / "frames").glob("*.jpg"):
            try:
                f.unlink()
                n += 1
            except Exception:
                pass
        print("删了 %d 帧" % n)
    return 0


if __name__ == "__main__":
    sys.exit(main())
