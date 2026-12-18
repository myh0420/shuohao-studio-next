#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""submission.py — 投稿包（一集一文件 + 封面 + 标题简介标签 + 平台规格核对）。

为什么需要它（2026-12-18）：
    ⑫ 之后手里只有 `final/E##_final.mp4` 和 SRT。真要投抖音/红果，还得自己：
    逐集重命名、找封面、想标题、写简介、贴标签、记住哪一集传过——纯手工，且
    每换一部剧重来一遍。更要命的是「规格对不对」没人核：本管线出的是 16:9 横屏，
    而漫剧平台要 9:16 竖屏，等上传被驳回才发现就白跑一遍。

本脚本只做「打包 + 核对」，不登录任何平台、不代替人工点发布：
    submission/
      video/E01.mp4 …        硬链接（同盘零占用，跨盘自动退化为复制）
      cover/E01_34.jpg       3:4 封面（1080×1440，取该集首镜首帧）
      cover/E01_916.jpg      9:16 封面（1080×1920，同上）
      episodes.csv           上传时照着填的表（带 BOM，Excel 双击不乱码）
      投稿清单.md            人看的清单：标题/简介/标签/时长/规格结论
      submission.json        机器读的同一份数据（webapp/报告引用）
      index.html             整包预览页（封面 + 播放 + 文案一键复制）

数据来源全部是已有产物，零模型调用：
    outline/outline.json     source（剧名）、params.genre、episodes[].synopsis/hook/suspense
    storyboard/board.json    每集镜头数与声明秒数（与成片时长对账）
    final/E##_final.mp4      正片（ffprobe 取真实时长/分辨率）
    frames/E##/E##-01-c1.png 封面素材

用法：
    python scripts/submission.py <run 目录> [--platform douyin|hongguo|bilibili]
                                 [--no-cover] [--no-link]
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

# 平台口径：只写「有明确公开要求」的项，其余不编。
# 9:16 竖屏 1080×1920 是漫剧/短剧投稿的通行规格；单集时长上限按 1–3 分钟档。
PLATFORMS = {
    "douyin": {"name": "抖音（漫剧）", "w": 1080, "h": 1920,
               "min_s": 45, "max_s": 300, "cover": "3:4 或 9:16"},
    "hongguo": {"name": "红果短剧", "w": 1080, "h": 1920,
                "min_s": 60, "max_s": 300, "cover": "3:4"},
    "bilibili": {"name": "B 站（竖屏漫剧）", "w": 1080, "h": 1920,
                 "min_s": 30, "max_s": 600, "cover": "16:9"},
}


def _ffmpeg():
    try:
        from grade_concat import _find_ffmpeg
        exe = _find_ffmpeg()
        if exe:
            return exe
    except Exception:
        pass
    return shutil.which("ffmpeg") or shutil.which("ffmpeg.exe") or ""


def _ffprobe():
    try:
        from grade_concat import _find_ffprobe
        exe = _find_ffprobe()
        if exe:
            return exe
    except Exception:
        pass
    ff = _ffmpeg()
    if ff:
        cand = Path(ff).with_name("ffprobe.exe" if os.name == "nt" else "ffprobe")
        if cand.is_file():
            return str(cand)
    return shutil.which("ffprobe") or shutil.which("ffprobe.EXE") or ""


def _read_json(p):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return None


def probe(path):
    """返回 {duration, width, height, vcodec, acodec}，取不到就给 None 值。"""
    out = {"duration": None, "width": None, "height": None,
           "vcodec": "", "acodec": "", "fps": None}
    exe = _ffprobe()
    if not exe or not Path(path).is_file():
        return out
    try:
        r = subprocess.run([exe, "-v", "error", "-print_format", "json",
                            "-show_format", "-show_streams", str(path)],
                           capture_output=True, text=True, timeout=120)
        d = json.loads(r.stdout or "{}")
    except Exception:
        return out
    try:
        out["duration"] = round(float(d.get("format", {}).get("duration") or 0), 3) or None
    except Exception:
        pass
    for s in d.get("streams") or []:
        if s.get("codec_type") == "video" and out["width"] is None:
            out["width"] = int(s.get("width") or 0)
            out["height"] = int(s.get("height") or 0)
            out["vcodec"] = s.get("codec_name") or ""
            try:
                num, den = (s.get("avg_frame_rate") or "0/1").split("/")
                out["fps"] = round(float(num) / float(den), 3) if float(den) else None
            except Exception:
                pass
        elif s.get("codec_type") == "audio" and not out["acodec"]:
            out["acodec"] = s.get("codec_name") or ""
    return out


def _clip(s, n=120):
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[:n - 1] + "…"


def _tags(outline):
    """标签：只从大纲已有的题材/角色里取，不臆造题材词。"""
    genre = " ".join(str((outline or {}).get("params", {}).get("genre") or "").split())
    words = []
    for kw in ("玄幻", "修仙", "都市", "悬疑", "逆袭", "复仇", "甜宠", "古风",
               "脑洞", "爽文", "反转", "仙侠", "战神", "赘婿", "年代", "灵异"):
        if kw in genre and kw not in words:
            words.append(kw)
    tags = ["漫剧", "短剧"] + words
    return tags[:6]


def _episode_copy(ep, outline_ep, title, ep_no):
    """一集的标题/简介：优先用大纲的 hook + synopsis（最像人写的两句），缺则退化成剧名+集号。"""
    hook = _clip((outline_ep or {}).get("hook"), 26)
    syn = _clip((outline_ep or {}).get("synopsis"), 150)
    susp = _clip((outline_ep or {}).get("suspense"), 40)
    if hook:
        t = "《%s》第%d集｜%s" % (title, ep_no, hook)
    else:
        t = "《%s》第%d集" % (title, ep_no)
    desc = syn or ("《%s》第%d集。" % (title, ep_no))
    if susp:
        desc = desc + " " + susp
    return _clip(t, 60), _clip(desc, 200)


def _make_cover(src, dst, w, h, ffmpeg):
    """中心裁切出目标比例再缩放：关键帧本来就是居中式构图，不做智能构图猜测。"""
    if not src or not Path(src).is_file() or not ffmpeg:
        return False
    vf = ("scale=%d:%d:force_original_aspect_ratio=increase,"
          "crop=%d:%d,setsar=1" % (w, h, w, h))
    r = subprocess.run([ffmpeg, "-v", "error", "-y", "-i", str(src),
                        "-vf", vf, "-frames:v", "1", "-q:v", "3", str(dst)],
                       capture_output=True, text=True, timeout=120)
    return r.returncode == 0 and Path(dst).is_file()


def _place(src, dst, allow_link=True):
    """优先硬链接：同盘零占用、上传时就是普通文件；跨盘或权限不允许时复制。"""
    if dst.exists():
        try:
            dst.unlink()
        except Exception:
            pass
    if allow_link:
        try:
            os.link(str(src), str(dst))
            return "link"
        except Exception:
            pass
    shutil.copy2(str(src), str(dst))
    return "copy"


def _spec_check(spec, plat):
    """把成片实际规格与平台口径比一遍，返回 (ok, 硬问题, 提示)。

    2026-12-18 改口径：**画幅**才是硬约束，绝对分辨率只是建议值。
    旧逻辑拿 (w,h) 与平台逐像素比，于是「9:16 的 720×1280」也被算成不符——
    其实抖音/红果都收 720p 竖屏，只是画质低一档。现在：
      · 比例不对（横屏投竖屏平台）→ 硬问题，必须重出
      · 比例对但低于平台尺寸 → 提示（可用 --upscale 上采样到 1080×1920）
      · 比例对但高于平台尺寸 → 提示（平台会自己压）
    时长与音轨仍是硬问题。只报能确定的事实。
    """
    issues, notes = [], []
    w, h = spec.get("width"), spec.get("height")
    if not w or not h:
        issues.append("读不到分辨率（ffprobe 失败），规格无法核对")
        return False, issues, notes
    pw, ph = plat["w"], plat["h"]
    ar, want = w / float(h), pw / float(ph)
    same_aspect = abs(ar - want) <= want * 0.02
    if not same_aspect:
        issues.append("画幅 %d×%d（比例 %.3f）不是平台的 %d×%d（%.3f）"
                      % (w, h, ar, pw, ph, want))
    elif (w, h) != (pw, ph):
        if w < pw or h < ph:
            notes.append("分辨率 %d×%d 低于平台 %d×%d：画幅正确可直接上传，"
                         "要严格达标就加 --upscale 上采样（画质不会变好）"
                         % (w, h, pw, ph))
        else:
            notes.append("分辨率 %d×%d 高于平台 %d×%d：平台会自动压缩，不必处理"
                         % (w, h, pw, ph))
    d = spec.get("duration") or 0
    if d and not (plat["min_s"] <= d <= plat["max_s"]):
        issues.append("单集 %.1fs 不在平台建议区间 %d–%ds"
                      % (d, plat["min_s"], plat["max_s"]))
    if not spec.get("acodec"):
        issues.append("没有音轨（平台一般要求有声音）")
    return (not issues), issues, notes


def _scale_copy(src, dst, w, h, ff):
    """把成片重编码到平台尺寸（lanczos 上采样 / 下采样）；音轨直接复制。

    只改容器尺寸，不插帧不调色，所以画质不会变好——目的是「容器规格达标」。
    注意：dst 可能是 src 的硬链接路径，绝不能原地写（会截断正片），
    所以先写 _up 临时名，再 os.replace 覆盖目录项（硬链接断开、原文件完好）。
    """
    if not ff:
        return False
    tmp = Path(str(dst) + ".up.tmp.mp4")
    cmd = [ff, "-y", "-i", str(src),
           "-vf", "scale=%d:%d:flags=lanczos" % (w, h),
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
           "-pix_fmt", "yuv420p", "-c:a", "copy", "-movflags", "+faststart",
           str(tmp)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
        if r.returncode != 0 or not tmp.is_file() or tmp.stat().st_size == 0:
            tmp.unlink(missing_ok=True) if hasattr(Path, "unlink") else None
            return False
        os.replace(str(tmp), str(dst))
        return True
    except Exception:
        try:
            Path(str(dst) + ".up.tmp.mp4").unlink()
        except Exception:
            pass
        return False


def _csv(rows, path):
    import csv
    cols = ["集号", "文件名", "时长(秒)", "大小(MB)", "封面(3:4)", "封面(9:16)",
            "标题", "简介", "标签"]
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in cols})


def _md(data, rows, path):
    L = ["# 《%s》投稿清单" % data["title"], "",
         "- 目标平台：**%s**（%d×%d，单集 %d–%ds）"
         % (data["platform_name"], data["platform_spec"]["w"], data["platform_spec"]["h"],
            data["platform_spec"]["min_s"], data["platform_spec"]["max_s"]),
         "- 生成时间：%s" % data["generated_at"],
         "- 集数：%d 集，合计 %.1f 秒（%.1f 分钟）"
         % (len(rows), data["total_seconds"], data["total_seconds"] / 60.0),
         "- 标签（全剧通用）：%s" % " / ".join(data["tags"]), ""]
    if data["issues"]:
        L += ["## ⚠ 上传前必须处理", ""]
        L += ["- %s" % s for s in data["issues"]]
        L += [""]
    else:
        L += ["## 规格核对", "", "- 全部 %d 集与平台口径一致，可直接上传。" % len(rows), ""]
    if data.get("notes"):
        L += ["## 提示（不阻断上传）", ""]
        L += ["- %s" % s for s in data["notes"]]
        L += [""]
    L += ["## 逐集", "", "| 集 | 文件 | 时长 | 大小 | 标题 |", "|---|---|---|---|---|"]
    for r in rows:
        L.append("| %s | %s | %.1fs | %.1fMB | %s |"
                 % (r["集号"], r["文件名"], float(r["时长(秒)"] or 0),
                    float(r["大小(MB)"] or 0), r["标题"]))
    L += ["", "## 简介（逐集）", ""]
    for r in rows:
        L += ["**%s**　%s" % (r["集号"], r["标题"]), "", r["简介"], ""]
    L += ["---", "",
          "清单只负责「把该填的填好、该核的核完」；上传与发布仍在平台后台人工完成。"]
    Path(path).write_text("\n".join(L), encoding="utf-8")


def _html(data, rows, path):
    cards = []
    for r in rows:
        cov = r.get("封面(3:4)") or ""
        cards.append(
            '<section class="card">'
            '<div class="cov">%s</div>'
            '<div class="body"><h2>%s</h2>'
            '<div class="meta">%s · %.1fs · %.1fMB</div>'
            '<video controls preload="metadata"><source src="%s" type="video/mp4"></video>'
            '<p class="desc">%s</p>'
            '<div class="tags">%s</div>'
            '<div class="btns"><button data-copy="%s">复制标题</button>'
            '<button data-copy="%s">复制简介</button></div>'
            "</div></section>"
            % (('<img src="%s" alt="">' % cov) if cov else "",
               r["标题"],
               r["集号"] + " · " + r["文件名"], float(r["时长(秒)"] or 0),
               float(r["大小(MB)"] or 0), "video/" + r["文件名"],
               r["简介"], "".join('<span class="tag">%s</span>' % t for t in data["tags"]),
               (r["标题"] or "").replace('"', "&quot;"),
               (r["简介"] or "").replace('"', "&quot;")))
    warn = ""
    if data["issues"]:
        warn = ('<div class="warn"><b>⚠ 上传前必须处理</b><ul>%s</ul></div>'
                % "".join("<li>%s</li>" % s for s in data["issues"]))
    notes = data.get("notes") or []
    if notes:
        warn += ('<div class="warn" style="border-color:#2a4054;background:#0f1a24;color:#8fc6f0">'
                 '<b>提示（不阻断上传）</b><ul>%s</ul></div>'
                 % "".join("<li>%s</li>" % s for s in notes))
    tpl = """<!doctype html><html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITLE__ · 投稿包</title>
<style>
:root{--bg:#0b0d11;--card:#141821;--line:#222a38;--fg:#e6ebf3;--dim:#8b97a8;--accent:#ff6a3d;--warn:#ffb454}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.6 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
header{padding:24px 28px 14px;border-bottom:1px solid var(--line)}
h1{margin:0 0 6px;font-size:21px}.dim{color:var(--dim);font-size:13px}
main{padding:18px 28px 40px;display:grid;gap:16px;grid-template-columns:repeat(auto-fill,minmax(420px,1fr))}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;overflow:hidden;display:flex;flex-direction:column}
.cov img{width:100%;display:block;aspect-ratio:3/4;object-fit:cover}
.body{padding:12px 14px}
h2{margin:0 0 4px;font-size:15px;line-height:1.45}
.meta{color:var(--dim);font-size:12px;margin-bottom:8px}
video{width:100%;border-radius:8px;background:#000;display:block}
.desc{color:#c6cfdb;font-size:13px;margin:8px 0}
.tag{display:inline-block;border:1px solid var(--line);border-radius:99px;padding:1px 9px;margin:0 6px 6px 0;font-size:12px;color:var(--dim)}
.btns{display:flex;gap:8px}
.btns button{background:#1d2433;color:var(--fg);border:1px solid var(--line);border-radius:8px;padding:5px 10px;font-size:12px;cursor:pointer}
.btns button:hover{border-color:var(--accent)}
.warn{margin:0 28px 4px;border:1px solid #5a3a17;background:#22180c;color:var(--warn);border-radius:10px;padding:10px 14px;font-size:13px}
.warn ul{margin:6px 0 0;padding-left:18px}
</style></head><body>
<header><h1>《__TITLE__》投稿包</h1>
<div class="dim">__LINE__</div></header>
__WARN__
<main>__CARDS__</main>
<script>
document.querySelectorAll('[data-copy]').forEach(function(b){
  b.onclick=function(){navigator.clipboard.writeText(b.dataset.copy).then(function(){
    var t=b.textContent;b.textContent='已复制';setTimeout(function(){b.textContent=t;},900);});};
});
</script></body></html>"""
    html = (tpl.replace("__TITLE__", data["title"])
               .replace("__LINE__", "目标平台 %s · %d 集 · 合计 %.1f 分钟 · %s"
                        % (data["platform_name"], len(rows),
                           data["total_seconds"] / 60.0,
                           "规格全部通过" if not data["issues"] else "%d 项待处理" % len(data["issues"])))
               .replace("__WARN__", warn)
               .replace("__CARDS__", "".join(cards)))
    Path(path).write_text(html, encoding="utf-8")


def _collapse(issues):
    """10 集同一个毛病时不要刷 10 行——按消息聚合，超过 2 集折成「E01–E10」。"""
    from collections import OrderedDict
    groups = OrderedDict()
    for it in issues:
        ep, _, msg = it.partition("：")
        groups.setdefault(msg, []).append(ep)
    out = []
    for msg, eps in groups.items():
        if len(eps) <= 2:
            out += ["%s：%s" % (e, msg) for e in eps]
        else:
            out.append("%s–%s（%d 集）：%s" % (eps[0], eps[-1], len(eps), msg))
    return out


def build(run_root, platform="douyin", cover=True, link=True, upscale=False, log=print):
    run_root = Path(run_root).resolve()
    plat = PLATFORMS.get(platform) or PLATFORMS["douyin"]
    plat_key = platform if platform in PLATFORMS else "douyin"
    outline = _read_json(run_root / "outline" / "outline.json") or {}
    board = _read_json(run_root / "storyboard" / "board.json") or {}
    title = (outline.get("source") or "").strip() or run_root.name
    ol_eps = {int(e.get("ep") or 0): e for e in (outline.get("episodes") or [])
              if isinstance(e, dict)}
    bd_eps = {int(e.get("ep") or 0): e for e in (board.get("episodes") or [])
              if isinstance(e, dict)}

    finals = []
    for p in sorted((run_root / "final").glob("E*_final.mp4")):
        try:
            no = int(p.stem.split("_")[0][1:])
        except Exception:
            continue
        finals.append((no, p))
    if not finals:
        return {"ok": False, "msg": "final/ 里没有成片（⑫ 还没跑过）", "rows": []}

    out_dir = run_root / "submission"
    (out_dir / "video").mkdir(parents=True, exist_ok=True)
    ff = _ffmpeg()
    if cover:
        (out_dir / "cover").mkdir(parents=True, exist_ok=True)
    rows, all_issues, all_notes, total = [], [], [], 0.0
    for no, src in finals:
        spec = probe(src)
        ok, issues, notes = _spec_check(spec, plat)
        name = "E%02d.mp4" % no
        how = _place(src, out_dir / "video" / name, allow_link=link)
        # --upscale：画幅对但尺寸不到平台口径时，重编码到平台尺寸（容器达标）
        if upscale and (spec.get("width"), spec.get("height")) != (plat["w"], plat["h"]):
            if _scale_copy(src, out_dir / "video" / name, plat["w"], plat["h"], ff):
                how = "上采样 %d×%d" % (plat["w"], plat["h"])
                spec = probe(out_dir / "video" / name)
                ok, issues, notes = _spec_check(spec, plat)
            else:
                all_issues.append("E%02d：上采样失败（ffmpeg 没跑通，保留原片）" % no)
        for s in issues:
            all_issues.append("E%02d：%s" % (no, s))
        for s in notes:
            all_notes.append("E%02d：%s" % (no, s))
        cov34 = cov916 = ""
        if cover:
            kf = run_root / "frames" / ("E%02d" % no) / ("E%02d-01-c1.png" % no)
            if not kf.is_file():
                cands = sorted((run_root / "frames" / ("E%02d" % no)).glob("*-c1.png"))
                kf = cands[0] if cands else None
            if kf and kf.is_file():
                n34 = "E%02d_34.jpg" % no
                n916 = "E%02d_916.jpg" % no
                if _make_cover(kf, out_dir / "cover" / n34, 1080, 1440, ff):
                    cov34 = "cover/" + n34
                if _make_cover(kf, out_dir / "cover" / n916, 1080, 1920, ff):
                    cov916 = "cover/" + n916
        t, d = _episode_copy(bd_eps.get(no) or {}, ol_eps.get(no), title, no)
        # 大小按**投稿目录里那份**算：上采样后与 final/ 原片不是同一个文件
        _delivered = out_dir / "video" / name
        try:
            _mb = (_delivered.stat().st_size if _delivered.is_file()
                   else src.stat().st_size) / 1048576.0
        except Exception:
            _mb = src.stat().st_size / 1048576.0
        rows.append({"集号": "E%02d" % no, "文件名": name,
                     "时长(秒)": "%.3f" % (spec.get("duration") or 0),
                     "大小(MB)": "%.1f" % _mb,
                     "封面(3:4)": cov34, "封面(9:16)": cov916,
                     "标题": t, "简介": d, "标签": " ".join(_tags(outline)),
                     "_how": how, "_scale": "%sx%s" % (spec.get("width"), spec.get("height"))})
        total += float(spec.get("duration") or 0)
        log("[submission] %s %s %s %.1fs（%s）" % (name, "✓" if ok else "⚠", rows[-1]["_scale"],
                                                  float(spec.get("duration") or 0), how))

    issues_disp = _collapse(all_issues)
    notes_disp = _collapse(all_notes)
    data = {"title": title, "platform": plat_key, "platform_name": plat["name"],
            "platform_spec": plat,
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "tags": _tags(outline), "total_seconds": round(total, 3),
            "episodes": rows, "issues": issues_disp, "notes": notes_disp,
            "spec_ok": not all_issues}
    (out_dir / "submission.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    _csv(rows, out_dir / "episodes.csv")
    _md(data, rows, out_dir / "投稿清单.md")
    _html(data, rows, out_dir / "index.html")
    log("[submission] %d 集 · %.1fs · %s → %s"
        % (len(rows), total,
           ("规格通过" if not all_issues else "%d 类问题待处理（%d 集受影响）"
            % (len(issues_disp), len(all_issues))), out_dir))
    if notes_disp:
        log("[submission] 提示（不阻断上传）：%s" % "；".join(notes_disp))
    return {"ok": True, "msg": "投稿包已生成（%d 集）" % len(rows),
            "out_dir": str(out_dir), "rows": rows, "issues": issues_disp,
            "notes": notes_disp, "spec_ok": not all_issues}


def main(argv=None):
    ap = argparse.ArgumentParser(description="生成投稿包（打包 + 文案 + 规格核对）")
    ap.add_argument("run_root")
    ap.add_argument("--platform", default="douyin", choices=sorted(PLATFORMS.keys()))
    ap.add_argument("--no-cover", action="store_true", help="不生成封面")
    ap.add_argument("--no-link", action="store_true", help="不硬链接，直接复制正片")
    ap.add_argument("--upscale", action="store_true",
                    help="画幅对但尺寸不到平台口径时，重编码上采样到平台尺寸（容器达标，画质不变好）")
    a = ap.parse_args(argv)
    res = build(a.run_root, a.platform, cover=not a.no_cover, link=not a.no_link,
                upscale=a.upscale, log=lambda s: print(s, flush=True))
    if not res.get("ok"):
        print("[submission] 失败：%s" % res.get("msg"))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
