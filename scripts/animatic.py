#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""animatic.py — 分镜动态预览（Animatic）。

为什么需要它（2026-12-18）：
    ⑨ 真烧视频之前，唯一能看的东西是 board.html 里的静态首帧 + 提示词。
    节奏对不对、90 秒里哪一段拖了、钩子有没有落在前 3 秒，全靠脑补——
    等 111 段视频出完才发现第 2 段白给，钱已经花了。

    本脚本把「每个镜头的首帧关键帧 + 该镜秒数」按顺序拼成一条无声预览片：
    观众看到的就是粗剪的节奏，只是画面是定帧。改完分镜立刻能重跑，几十秒出片，
    零模型调用、零额度消耗。

输入（全部只读）：
    storyboard/board.json      episodes[].segments[].cuts[]（每 cut 的 seconds）
    frames/<seg>-c<N>.png      ⑧ 出的逐镜首帧（缺图时沿用上一张，并计数）

输出：
    animatic/E##_animatic.mp4  每集一条（1280×720 / 24fps / 无声或静音轨）
    animatic/animatic.json     每集镜数、声明秒数、缺图数（供报告/界面引用）
    animatic/index.html        单文件离线页（逐集播放 + 时长对账）

用法：
    python scripts/animatic.py <run 目录> [--episodes 1,2] [--size 1280x720]
                               [--fps 24] [--crf 20] [--audio] [--force]

设计约束：
  * 不改任何上游产物，只往 animatic/ 写；重复跑覆盖自己。
  * 缺图不报错：沿用上一张 + 计数，宁可出一版能看的，也不因一张图全军覆没。
  * 时长以分镜为准（cut.seconds），不是按图片数量估——否则节奏一错就白看。
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))


def _ffmpeg():
    try:
        from grade_concat import _find_ffmpeg
        exe = _find_ffmpeg()
        if exe:
            return exe
    except Exception:
        pass
    for cand in ("ffmpeg", "ffmpeg.exe"):
        p = shutil.which(cand)
        if p:
            return p
    return ""


def _read_json(p):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return None


def _cut_seconds(cut):
    try:
        v = float(cut.get("seconds") or 0)
    except (TypeError, ValueError):
        v = 0.0
    return v if v > 0 else 3.0     # 脏数据兜底：给 3 秒，别拼出 0 帧的段


def collect_episode(run_root, ep):
    """把一集展开成 [(图片路径 或 None, 秒数, 段 id, cut 序)]，按分镜顺序。

    首帧落盘位置有两种历史形态：`frames/<seg>-c<N>.png`（早期平铺）与
    `frames/E##/<seg>-c<N>.png`（按集分目录，当前 ⑧ 的写法），两种都要认。
    """
    shots = []
    root = Path(run_root).resolve()      # concat 清单里的路径必须是绝对路径，
    try:                                 # 否则 ffmpeg 会按清单所在的临时目录解析
        no = int(ep.get("ep"))
    except (TypeError, ValueError):
        no = 0
    ep_dir = root / "frames" / ("E%02d" % no) if no else None
    for seg in (ep.get("segments") or []):
        sid = str(seg.get("id") or "")
        for i, cut in enumerate(seg.get("cuts") or [], start=1):
            name = "%s-c%d.png" % (sid, i)
            cands = [root / "frames" / name]
            if ep_dir is not None:
                cands.append(ep_dir / name)
            img = next((c for c in cands if c.is_file()), None)
            shots.append({"img": img, "seconds": _cut_seconds(cut),
                          "seg": sid, "cut": i})
    return shots


def _concat_list(shots, tmpdir):
    """写 ffmpeg concat 清单：每张图带自己的 duration，最后一张重复一次收尾。

    concat 解复用器要求「最后一项也要有 file，且 duration 只对下一项生效」，
    所以末项必须再写一遍（不带 duration），否则末尾一镜会被吃掉。
    """
    lines = []
    total = 0.0
    for s in shots:
        img = s["img"]
        if not img:
            continue
        p = str(img).replace("\\", "/").replace("'", "'\\''")
        lines.append("file '%s'" % p)
        lines.append("duration %.3f" % s["seconds"])
        total += s["seconds"]
    if lines:
        last = str([s for s in shots if s["img"]][-1]["img"]).replace("\\", "/").replace("'", "'\\''")
        lines.append("file '%s'" % last)
    lst = Path(tmpdir) / "list.txt"
    lst.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return lst, total


def render_episode(run_root, out_dir, ep, size, fps, crf, audio, ffmpeg):
    no = int(ep.get("ep"))
    shots = collect_episode(run_root, ep)
    have = [s for s in shots if s["img"]]
    missing = len(shots) - len(have)
    if not have:
        return {"ep": no, "ok": False, "msg": "该集一张首帧都没有（⑧ 还没跑？）",
                "shots": len(shots), "missing": missing}
    declared = round(sum(s["seconds"] for s in shots), 3)
    out = Path(out_dir) / ("E%02d_animatic.mp4" % no)
    with tempfile.TemporaryDirectory(prefix="animatic_") as td:
        lst, total = _concat_list(shots, td)
        w, h = size
        vf = ("scale=%d:%d:force_original_aspect_ratio=decrease,"
              "pad=%d:%d:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,fps=%d,format=yuv420p"
              % (w, h, w, h, fps))
        cmd = [ffmpeg, "-v", "error", "-y", "-f", "concat", "-safe", "0",
               "-i", str(lst)]
        if audio:
            # 静音轨：部分播放器/剪辑软件对「纯视频」处理别扭，也给后续配音留对齐位
            cmd += ["-f", "lavfi", "-i",
                    "anullsrc=channel_layout=stereo:sample_rate=48000"]
        cmd += ["-vf", vf,
                "-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf),
                "-t", "%.3f" % total]
        if audio:
            cmd += ["-shortest", "-c:a", "aac", "-b:a", "96k"]
        cmd.append(str(out))
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
        if r.returncode != 0 or not out.is_file():
            return {"ep": no, "ok": False,
                    "msg": "ffmpeg 失败：%s" % (r.stderr or r.stdout or "")[:300],
                    "shots": len(shots), "missing": missing}
    return {"ep": no, "ok": True, "path": str(out), "shots": len(shots),
            "cuts": len(shots), "declared": declared, "missing": missing,
            "segments": len(ep.get("segments") or []),
            "size": out.stat().st_size}


def _index_html(run_root, results, size, fps):
    title = ""
    try:
        ol = _read_json(Path(run_root) / "outline" / "outline.json") or {}
        title = ol.get("source") or ""
    except Exception:
        title = ""
    title = title or Path(run_root).name
    cards = []
    for r in results:
        no = r.get("ep")
        if r.get("ok"):
            rel = Path(r["path"]).name          # index.html 与 mp4 同目录，用相对名
            cards.append(
                '<section class="card"><h2>E%02d</h2>'
                '<div class="meta">%d 镜 · 声明 %.1fs · %s%s</div>'
                '<video controls preload="metadata"><source src="%s" type="video/mp4"></video>'
                "</section>"
                % (no, r["shots"], r["declared"],
                   ("%.1f MB" % (r["size"] / 1048576.0)),
                   (" · 缺 %d 张首帧（沿用上一张）" % r["missing"]) if r.get("missing") else "",
                   rel))
        else:
            cards.append('<section class="card bad"><h2>E%02d</h2><div class="meta">%s</div></section>'
                         % (no, r.get("msg") or "失败"))
    tpl = """<!doctype html><html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITLE__ · 分镜动态预览</title>
<style>
:root{--bg:#0b0d11;--card:#141821;--line:#222a38;--fg:#e6ebf3;--dim:#8b97a8;--accent:#ff6a3d}
body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.6 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
header{padding:22px 26px 12px;border-bottom:1px solid var(--line)}
h1{margin:0 0 6px;font-size:20px}.dim{color:var(--dim);font-size:13px}
main{padding:18px 26px 40px;display:grid;gap:16px;grid-template-columns:repeat(auto-fill,minmax(380px,1fr))}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px}
.card h2{margin:0 0 4px;font-size:15px}.meta{color:var(--dim);font-size:12px;margin-bottom:8px}
video{width:100%;border-radius:8px;background:#000;display:block}
.bad .meta{color:#ff6b7a}
</style></head><body>
<header><h1>__TITLE__ · 分镜动态预览（Animatic）</h1>
<div class="dim">每个镜头 = 该镜首帧定帧 + 分镜秒数；__SPEC__。用于过节奏，不是成片。</div></header>
<main>__CARDS__</main></body></html>"""
    return (tpl.replace("__TITLE__", title)
               .replace("__SPEC__", "%d×%d / %dfps" % (size[0], size[1], fps))
               .replace("__CARDS__", "".join(cards)))


def build(run_root, episodes=None, size=None, fps=24, crf=20,
          audio=False, force=False, log=print):
    run_root = Path(run_root)
    board = _read_json(run_root / "storyboard" / "board.json")
    if not board:
        return {"ok": False, "msg": "storyboard/board.json 不存在（⑦ 还没跑过）", "episodes": []}
    if size is None:
        # 尺寸跟分镜走：竖屏 run 别再按 16:9 出预览片，否则看到的构图和成片不是一回事
        try:
            import aspect_util as _AU
            size = _AU.dims(_AU.from_board(board), "720P")
        except Exception:
            size = (1280, 720)
    ffmpeg = _ffmpeg()
    if not ffmpeg:
        return {"ok": False, "msg": "找不到 ffmpeg", "episodes": []}
    out_dir = run_root / "animatic"
    out_dir.mkdir(parents=True, exist_ok=True)
    want = set()
    for x in (episodes or []):
        try:
            want.add(int(x))
        except (TypeError, ValueError):
            continue
    eps = []
    for ep in (board.get("episodes") or []):
        try:
            no = int(ep.get("ep"))
        except (TypeError, ValueError):
            continue
        if want and no not in want:
            continue
        eps.append((no, ep))
    eps.sort(key=lambda it: it[0])
    results = []
    for no, ep in eps:
        t0 = time.time()
        r = render_episode(run_root, out_dir, ep, size, fps, crf, audio, ffmpeg)
        r["seconds"] = round(time.time() - t0, 1)
        results.append(r)
        if r.get("ok"):
            log("[animatic] E%02d %d 镜 %.1fs -> %s（%.1fs）"
                % (no, r["shots"], r["declared"], Path(r["path"]).name, r["seconds"]))
        else:
            log("[animatic] E%02d 失败：%s" % (no, r.get("msg")))
    ok = [r for r in results if r.get("ok")]
    payload = {"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
               "size": "%dx%d" % size, "fps": fps, "audio": bool(audio),
               "ok_count": len(ok), "total": len(results), "episodes": results}
    (out_dir / "animatic.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    if ok:
        (out_dir / "index.html").write_text(
            _index_html(run_root, results, size, fps), encoding="utf-8")
    return {"ok": bool(ok), "msg": "已生成 %d/%d 集" % (len(ok), len(results)),
            "out_dir": str(out_dir), "episodes": results}


def main(argv=None):
    ap = argparse.ArgumentParser(description="分镜动态预览（Animatic）")
    ap.add_argument("run_root", help="run 目录（含 storyboard/board.json）")
    ap.add_argument("--episodes", default="", help="只做这几集，如 1,2,3（默认全部）")
    ap.add_argument("--size", default="", help="输出尺寸 WxH；不传时按 board.json 的画幅取（16:9→1280x720，9:16→720x1280）")
    ap.add_argument("--fps", type=int, default=24)
    ap.add_argument("--crf", type=int, default=20)
    ap.add_argument("--audio", action="store_true", help="加一条静音轨（方便剪辑软件对齐）")
    ap.add_argument("--force", action="store_true", help="已有 mp4 也重渲（默认重渲，保留参数占位）")
    a = ap.parse_args(argv)
    size = None
    if (a.size or "").strip():
        try:
            w, h = [int(x) for x in a.size.lower().split("x", 1)]
            size = (w, h)
        except Exception:
            size = None
    eps = [x for x in (a.episodes or "").replace("，", ",").split(",") if x.strip()]
    res = build(Path(a.run_root), episodes=eps, size=size, fps=a.fps,
                crf=a.crf, audio=a.audio, force=a.force,
                log=lambda s: print(s, flush=True))
    if not res.get("ok"):
        print("[animatic] 失败：%s" % res.get("msg"))
        return 1
    print("[animatic] %s -> %s" % (res["msg"], res["out_dir"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
