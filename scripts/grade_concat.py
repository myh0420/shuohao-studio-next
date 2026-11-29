#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
grade_concat.py —— 电影质感（去 AI 图感）+ 分集合集 的共享实现。

本模块是「单一事实来源」：
  - webapp/server.py 的 ⑨单段重编码、⑪合集拼接 直接 import 本模块，不再各写一份；
  - run-full-pipeline.ps1 / .sh 通过命令行调用本模块，让 CLI 流水线也能用上质感与合集。

电影质感滤镜串（参考「用 ffmpeg 去掉 AI 图感」一文）：
  eq 轻对比提饱和(治"平") + vignette 柔暗角(治"平板边缘") + noise 逐帧颗粒(治"太干净")。
强度取文章实测甜区：contrast 1.08 / saturation 1.12 / noise 4，过头会变"网红滤镜"且码率爆炸。

命令行用法：
  # ⑪ 合集：把每集 segment 视频按 board 顺序拼接（+可选电影质感）
  python grade_concat.py concat --board <board.json> --frames <frames_dir> [--episode-grade true|false] [--only-ep N]

  # ⑨ 单段：对一段已生成视频叠加电影质感（原地或输出到新文件）
  python grade_concat.py grade-clip --src <a.mp4> --out <b.mp4> [--grade true|false]

仅依赖标准库（subprocess / json / os / pathlib），可被 server.py 安全 import。
"""
import os
import json
import shutil
import subprocess
import sys
from pathlib import Path

# 仓库根目录（本文件位于 <root>/scripts/），用于定位仓库内 tools/ffmpeg 等本地依赖。
REPO_ROOT = Path(__file__).resolve().parent.parent

# 统一的依赖解析（裸机 / 容器 / 离线分发自适应）。
# 本模块可能被 webapp 以 `from grade_concat import ...` 方式加载，此时 scripts/ 已在
# sys.path 里；也支持 `python grade_concat.py` 直接跑，故做一次兜底插入。
try:
    from runtime_deps import find_ffmpeg as _rd_find_ffmpeg
    from runtime_deps import find_ffprobe as _rd_find_ffprobe
except ImportError:  # pragma: no cover - 仅在路径异常时触发
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        from runtime_deps import find_ffmpeg as _rd_find_ffmpeg
        from runtime_deps import find_ffprobe as _rd_find_ffprobe
    except ImportError:
        _rd_find_ffmpeg = None
        _rd_find_ffprobe = None

# ─────────────────────────────────────────────────────
# 电影质感滤镜串（与 webapp 历史行为一致）
# ─────────────────────────────────────────────────────
_GRADE_FULL = "eq=contrast=1.08:saturation=1.12:gamma=1.0,vignette=angle=PI/7:mode=forward,noise=alls=4:allf=t"
_GRADE_NOISELESS = "eq=contrast=1.08:saturation=1.12:gamma=1.0,vignette=angle=PI/7:mode=forward"


def _find_ffmpeg():
    """定位 ffmpeg：交给 runtime_deps 统一解析，旧逻辑作为兜底。

    runtime_deps 的顺序：FFMPEG_BIN/FFMPEG_PATH → 项目 vendor/tools → npm ffmpeg-static
    → 系统 PATH（容器 apt 装的走这条）→ 历史安装落点。找不到再回落到本函数原有探测，
    保证老机器行为完全不变。
    """
    if _rd_find_ffmpeg is not None:
        p = _rd_find_ffmpeg()
        if p:
            return p
    env_bin = os.environ.get("FFMPEG_BIN")
    if env_bin and os.path.exists(env_bin):
        return env_bin
    for name in ("ffmpeg", "ffmpeg.exe"):
        p = shutil.which(name)
        if p:
            return p
    for cand in (str(REPO_ROOT / "tools" / "ffmpeg" / "ffmpeg.exe"),
                str(REPO_ROOT / "tools" / "ffmpeg" / "ffmpeg")):
        if os.path.exists(cand):
            return cand
    return None


def _find_ffprobe():
    """定位 ffprobe（可选依赖）。解析顺序同 ffmpeg。"""
    if _rd_find_ffprobe is not None:
        p = _rd_find_ffprobe()
        if p:
            return p
    for name in ("ffprobe", "ffprobe.exe"):
        p = shutil.which(name)
        if p:
            return p
    return None


def _ffmpeg_run(ffmpeg_bin, args, steps=None, name="ffmpeg"):
    """跑一次 ffmpeg；成功返回 True，失败/超时记 warn/error 并返回 False。"""
    if steps is None:
        steps = []
    try:
        r = subprocess.run([ffmpeg_bin] + args, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=600)
        if r.returncode == 0:
            return True
        tail = (r.stderr or "")[-300:]
        steps.append({"name": name, "status": "warn", "stderr": f"ffmpeg 非零退出:\n{tail}"})
        return False
    except subprocess.TimeoutExpired:
        steps.append({"name": name, "status": "timeout", "stderr": "ffmpeg 超过 600s 未结束"})
        return False
    except Exception as e:
        steps.append({"name": name, "status": "error", "stderr": str(e)[:300]})
        return False


def _write_episodes_html(frames_dir, manifest_eps):
    """生成带播放器的合集页 frames/episodes.html（相对路径引用 episodes/E0x.mp4）。"""
    items = []
    for m in manifest_eps:
        if not m.get("video"):
            items.append(f"<li><b>第{m['ep']:02d}集</b>：<span class='miss'>无片段视频</span></li>")
            continue
        miss = f"<span class='meta'>（跳过 {len(m['missing'])} 个缺失片段）</span>" if m.get("missing") else ""
        items.append(
            f"<li><b>第{m['ep']:02d}集</b>{miss}<br>"
            f"<video controls preload='metadata' src='{m['video']}'></video></li>")
    html = f"""<!doctype html><html lang='zh'><head><meta charset='utf-8'>
<title>分集合集视频</title><style>
body{{font-family:system-ui,'Microsoft YaHei',sans-serif;background:#f6f6f8;color:#222;margin:0;padding:24px}}
h1{{font-size:20px}} ul{{list-style:none;padding:0}} li{{background:#fff;border:1px solid #e3e3e8;border-radius:10px;padding:14px;margin-bottom:16px}}
video{{width:100%;max-width:880px;border-radius:8px;margin-top:8px;background:#000}}
.miss{{color:#b00}} .meta{{color:#888;font-size:12px}}
</style></head><body><h1>分集合集视频（每集一条完整 mp4）</h1>
<p class='meta'>由各 segment 视频按 board 顺序拼接，缺失片段自动跳过。可在浏览器打开本页直接预览。</p>
<ul>{''.join(items)}</ul></body></html>"""
    (Path(frames_dir) / "episodes.html").write_text(html, encoding="utf-8")


def _grade_single_clip(ffmpeg, src, out_path, steps=None, name="grade", grade=True):
    """单段：直接复制（不调色）或重编码加电影质感（带降级阶梯）。返回 True/False。"""
    if steps is None:
        steps = []
    src = Path(src)
    out_path = Path(out_path)
    if not grade:
        shutil.copy2(src, out_path)
        return True
    ladder = [
        ["-y", "-i", str(src), "-vf", _GRADE_FULL, "-c:v", "libx264",
         "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out_path)],
        ["-y", "-i", str(src), "-vf", _GRADE_NOISELESS, "-c:v", "libx264",
         "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out_path)],
        ["-y", "-i", str(src), "-c:v", "libx264", "-pix_fmt", "yuv420p",
         "-movflags", "+faststart", str(out_path)],
    ]
    for args in ladder:
        if _ffmpeg_run(ffmpeg, args, steps, name):
            return True
    return False


def _encode_episode_graded(ffmpeg, inputs, out_path, steps=None, name="concat", grade=True):
    """多段拼接 +（可选）电影质感，带降级阶梯保证出片：
    完整 _GRADE → 去 noise 层 → 纯拼接。返回 True/False。"""
    if steps is None:
        steps = []
    ins = []
    for p in inputs:
        ins += ["-i", str(p)]
    n = len(inputs)
    base = "".join(f"[{i}:v]" for i in range(n)) + f"concat=n={n}:v=1:a=0[v]"
    if grade:
        ladder = [
            (base + f";[v]{_GRADE_FULL}[vout]", "[vout]"),
            (base + f";[v]{_GRADE_NOISELESS}[vout]", "[vout]"),
            (base, "[v]"),
        ]
    else:
        ladder = [(base, "[v]")]
    for fc, mp in ladder:
        args = (["-y"] + ins + ["-filter_complex", fc, "-map", mp,
                 "-c:v", "libx264", "-pix_fmt", "yuv420p",
                 "-movflags", "+faststart", str(out_path)])
        if _ffmpeg_run(ffmpeg, args, steps, name):
            return True
    return False


def concatenate_episode_videos(board_file, frames_dir, cfg=None, steps=None, _notify=None,
                               only_eps=None, keep_other_manifest=False):
    """⑪ 合集视频：把每集下的全部 segment 视频（按 board 顺序）拼接成一条完整 mp4。
    输出 frames/episodes/E{ep:02d}.mp4，并附 episodes.html（带播放器）与 episodes.json 清单。
    cfg 可含 episode_grade（默认 True）。only_eps 非空时只重拼指定集（单集重跑用）。
    frames 下无视频时整体跳过（仍写出占位 episodes.html，保证报告区入口可点）。

    keep_other_manifest（默认 False，零副作用）：only_eps 重拼时，把旧 episodes.json 里
    不在 only_eps 的集清单保留下来再落盘。旧行为（False）会写成只含本次重拼集的清单，
    导致画布「重拼受影响集」把其他集的视频清单冲掉；受影响集重拼必须传 True。
    单集重跑链路不传 → 行为不变。

    拼接用 ffmpeg filter_complex（直接 -i 多输入，无需临时 list 文件），兼容性最好；
    单段时直接复制/重编码，不走拼接。"""
    if steps is None:
        steps = []
    frames_dir = Path(frames_dir)
    grade = bool((cfg or {}).get("episode_grade", True))

    if not frames_dir.exists() or not any(frames_dir.glob("*.mp4")):
        steps.append({"name": "⑪合集视频", "status": "skip", "stderr": "frames 下无片段视频，跳过"})
        _write_episodes_html(frames_dir, [])
        if callable(_notify):
            _notify()
        return

    ffmpeg = _find_ffmpeg()
    if not ffmpeg:
        steps.append({"name": "⑪合集视频", "status": "error",
                      "stderr": "未找到 ffmpeg：装系统 ffmpeg 并加入 PATH、把二进制放到 vendor/ffmpeg/、或设 FFMPEG_BIN 指向它（跑 python scripts/runtime_deps.py check 看详细诊断）"})
        if callable(_notify):
            _notify()
        return

    episodes_dir = frames_dir / "episodes"
    episodes_dir.mkdir(parents=True, exist_ok=True)

    try:
        board = json.loads(Path(board_file).read_text(encoding="utf-8"))
    except Exception as e:
        steps.append({"name": "⑪合集视频", "status": "error", "stderr": f"读 board 失败: {e}"})
        if callable(_notify):
            _notify()
        return

    eps = sorted(board.get("episodes") or [], key=lambda e: e.get("ep", 0))
    if only_eps:
        _only = set(only_eps)
        eps = [e for e in eps if e.get("ep") in _only]

    manifest_eps = []
    for ep in eps:
        epno = ep.get("ep")
        seg_ids = [s.get("id") for s in (ep.get("segments") or []) if s.get("id")]
        seg_paths = [Path(str(frames_dir / f"{sid}.mp4").replace(chr(92), "/")) for sid in seg_ids]
        existing = [p for p in seg_paths if p.exists()]
        missing = [sid for sid, p in zip(seg_ids, seg_paths) if not p.exists()]
        out_path = Path(str(episodes_dir / f"E{epno:02d}.mp4").replace(chr(92), "/"))
        if not existing:
            steps.append({"name": f"⑪合集-E{epno:02d}", "status": "skip", "stderr": "该集无片段视频"})
            if callable(_notify):
                _notify()
            manifest_eps.append({"ep": epno, "video": None, "segments": seg_ids, "missing": missing})
            continue
        try:
            ok = False
            if len(existing) == 1:
                ok = _grade_single_clip(ffmpeg, existing[0], out_path, steps, f"⑪ffmpeg-E{epno:02d}", grade)
                note = "（单段，已加电影质感）" if grade else "（单段，直接复制）"
            else:
                ok = _encode_episode_graded(ffmpeg, existing, out_path, steps, f"⑪ffmpeg-E{epno:02d}", grade)
                note = f"（{len(existing)} 段拼接" + ("，已加电影质感 _GRADE" if grade else "") + "）"
            if ok and out_path.exists():
                if missing:
                    note += f"，跳过缺失 {len(missing)} 段"
                steps.append({"name": f"⑪合集-E{epno:02d}", "status": "ok",
                              "stdout": f"→ episodes/E{epno:02d}.mp4{note}"})
                manifest_eps.append({"ep": epno, "video": f"episodes/E{epno:02d}.mp4",
                                     "segments": seg_ids, "n_segments": len(existing), "missing": missing,
                                     "graded": grade})
            else:
                steps.append({"name": f"⑪合集-E{epno:02d}", "status": "error",
                              "stderr": "输出文件未生成（ffmpeg 全部降级仍失败）"})
                manifest_eps.append({"ep": epno, "video": None, "segments": seg_ids, "missing": missing})
        except Exception as e:
            steps.append({"name": f"⑪合集-E{epno:02d}", "status": "error", "stderr": str(e)[:300]})
            if callable(_notify):
                _notify()
            manifest_eps.append({"ep": epno, "video": None, "segments": seg_ids, "missing": missing})

    # 受影响集重拼（only_eps + keep_other_manifest）：保留旧清单里其他集的条目，
    # 否则重拼 E03 会把 E01/E02… 的合集视频从 episodes.json / episodes.html 抹掉。
    if keep_other_manifest and only_eps:
        try:
            _keep = set(int(x) for x in only_eps)
            _mf = frames_dir / "episodes.json"
            if _mf.is_file():
                _old_eps = json.loads(_mf.read_text(encoding="utf-8")).get("episodes") or []
                _old_keep = [e for e in _old_eps
                             if isinstance(e, dict) and e.get("ep") not in _keep]
                _by_ep = {e.get("ep"): e for e in manifest_eps}
                for e in _old_keep:
                    _by_ep.setdefault(e.get("ep"), e)
                manifest_eps = [_by_ep[k] for k in sorted(_by_ep, key=lambda x: (x is None, x or 0))]
        except Exception as e:
            sys.stderr.write("grade_concat keep_other_manifest 失败（保持本次清单）: %s\n" % e)

    (frames_dir / "episodes.json").write_text(
        json.dumps({"episodes": manifest_eps}, ensure_ascii=False, indent=2), encoding="utf-8")
    _write_episodes_html(frames_dir, manifest_eps)
    if callable(_notify):
        _notify()


def _cli():
    import argparse
    parser = argparse.ArgumentParser(description="电影质感重编码 + 分集合集（共享模块）")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_concat = sub.add_parser("concat", help="⑪ 合集：按 board 把每集 segment 视频拼接成一条 mp4")
    p_concat.add_argument("--board", required=True, help="board.json 路径")
    p_concat.add_argument("--frames", required=True, help="frames 目录（含 E{ep}-{n}.mp4）")
    p_concat.add_argument("--episode-grade", default="true", choices=["true", "false"],
                          help="是否对成片叠加电影质感（默认 true）")
    p_concat.add_argument("--only-ep", type=int, default=None, help="只重拼指定集号（单集重跑）")

    p_grade = sub.add_parser("grade-clip", help="⑨ 单段：对一段视频叠加电影质感")
    p_grade.add_argument("--src", required=True, help="源视频")
    p_grade.add_argument("--out", required=True, help="输出视频")
    p_grade.add_argument("--grade", default="true", choices=["true", "false"],
                         help="是否叠加电影质感（默认 true）")

    args = parser.parse_args()

    if args.cmd == "concat":
        grade = args.episode_grade == "true"
        only = [args.only_ep] if args.only_ep is not None else None
        concatenate_episode_videos(
            args.board, args.frames,
            cfg={"episode_grade": grade}, steps=[], only_eps=only)
        print(f"[grade_concat] 合集完成（episode_grade={grade}），产物见 {Path(args.frames) / 'episodes'}")
    elif args.cmd == "grade-clip":
        grade = args.grade == "true"
        ff = _find_ffmpeg()
        if not ff:
            print("[grade_concat] 未找到 ffmpeg，无法重编码", file=sys.stderr)
            sys.exit(2)
        ok = _grade_single_clip(ff, args.src, args.out, steps=[], name="grade-clip", grade=grade)
        print(f"[grade_concat] grade-clip 完成（grade={grade}，ok={ok}）: {args.out}")
        sys.exit(0 if ok else 1)


if __name__ == "__main__":
    _cli()
