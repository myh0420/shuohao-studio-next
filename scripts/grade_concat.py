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
import tempfile
from collections import Counter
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


# 可取消的子进程执行器：只有 webapp 进程里才导入得到（webapp/ 在 sys.path）。
# 独立 CLI 时保持纯 subprocess 行为，不引入对 webapp 的硬依赖。
try:  # pragma: no cover - 依赖运行环境
    from job_runtime import _PipelineCancelled as _JobCancelled
    from job_runtime import run_checked as _run_checked
except Exception:  # 独立 CLI / 单元测试环境
    _run_checked = None

    class _JobCancelled(Exception):
        """占位：仅让 `except _JobCancelled` 在无 webapp 环境下成立。"""


def _cancel_runner():
    """惰性再解析一次可取消执行器。

    本模块的 import 可能早于 webapp 把 job_runtime 装进 sys.modules（例如某个
    scripts/ 下的入口先 import 了 grade_concat），此时上面的 import 会落到占位分支。
    真跑 ffmpeg 时再试一次，避免「同样是 webapp 起的任务，有的能停有的停不了」。
    """
    global _run_checked, _JobCancelled
    if _run_checked is None:
        try:
            from job_runtime import _PipelineCancelled as _jc, run_checked as _rc
        except Exception:
            return None
        _run_checked, _JobCancelled = _rc, _jc
    return _run_checked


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
    """跑一次 ffmpeg；成功返回 True，失败/超时记 warn/error 并返回 False。

    停止响应：webapp 里运行（scripts/ 被 webapp 导入，job_runtime 在 sys.path）时
    改走 job_runtime.run_checked，用户点「停止」能立刻杀掉正在拼集的 ffmpeg 并抛出
    取消异常。旧实现是 subprocess.run(timeout=600)：⑪ 一集要 40~50s，停止信号要
    等整集编完才在阶段边界生效，表现就是「点了停止，画布上还在继续出合集」。
    独立 CLI 跑（python scripts/grade_concat.py）时 job_runtime 不可导入，行为不变。
    """
    if steps is None:
        steps = []
    cmd = [ffmpeg_bin] + args
    try:
        _rc = _cancel_runner()
        if _rc is not None:
            r = _rc(None, cmd, timeout=600)
        else:
            r = subprocess.run(cmd, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=600)
        if r.returncode == 0:
            return True
        tail = (r.stderr or "")[-300:]
        steps.append({"name": name, "status": "warn", "stderr": f"ffmpeg 非零退出:\n{tail}"})
        return False
    except _JobCancelled:
        raise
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


def _same_path(a, b):
    """判断两个路径是否指向同一个文件（Windows 大小写/相对路径都要兼容）。"""
    try:
        return Path(a).resolve() == Path(b).resolve()
    except OSError:
        return os.path.abspath(str(a)) == os.path.abspath(str(b))


def _temp_output(out_path):
    """在目标文件同目录建唯一临时文件，保证 os.replace 是同卷原子替换。"""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    suffix = out_path.suffix or ".mp4"
    fd, tmp = tempfile.mkstemp(prefix=".%s.grading-" % out_path.stem,
                               suffix=suffix, dir=str(out_path.parent))
    os.close(fd)
    return Path(tmp)


def _trim_v(dur):
    """按分镜秒数裁掉模型多给出来的尾巴（video 侧）。dur<=0 时不动。"""
    if not dur or dur <= 0:
        return ""
    return "trim=duration=%.3f,setpts=PTS-STARTPTS," % float(dur)


def _trim_a(dur):
    if not dur or dur <= 0:
        return ""
    return "atrim=duration=%.3f,asetpts=PTS-STARTPTS," % float(dur)


def _grade_single_clip(ffmpeg, src, out_path, steps=None, name="grade", grade=True,
                       duration=None):
    """单段：直接复制（不调色）或重编码加电影质感（带降级阶梯）。返回 True/False。

    关键约束：ffmpeg 不支持输入和输出是同一个文件。所有写入都先落到同目录
    临时文件，成功后再 os.replace 原子替换目标；失败时原文件保持不变。

    两个 2026-12-18 修的点：
      ① 重编码丢了音轨（args 里只有 -c:v，没有 -map 0:a）——单段成集时就变哑片；
      ② 给 duration 时按分镜秒数裁尾，模型回片总比下单长 0.1~0.5s，11 段能攒出 4s。
    """
    if steps is None:
        steps = []
    src = Path(src)
    out_path = Path(out_path)
    if not src.is_file():
        steps.append({"name": name, "status": "error", "stderr": "源视频不存在: %s" % src})
        return False
    out_path.parent.mkdir(parents=True, exist_ok=True)
    same = _same_path(src, out_path)
    cut = (["-t", "%.3f" % float(duration)]) if duration and duration > 0 else []

    if not grade and not cut:
        if same:
            return True
        tmp = _temp_output(out_path)
        try:
            shutil.copy2(src, tmp)
            os.replace(tmp, out_path)
            return True
        except Exception as e:
            steps.append({"name": name, "status": "error", "stderr": str(e)[:300]})
            return False
        finally:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass

    tmp = _temp_output(out_path)
    _tail = ["-map", "0:v:0", "-map", "0:a?", "-c:a", "aac", "-b:a", "192k"] + cut
    ladder = [
        ["-y", "-i", str(src), "-vf", _GRADE_FULL, "-c:v", "libx264",
         "-pix_fmt", "yuv420p", "-movflags", "+faststart"] + _tail + [str(tmp)],
        ["-y", "-i", str(src), "-vf", _GRADE_NOISELESS, "-c:v", "libx264",
         "-pix_fmt", "yuv420p", "-movflags", "+faststart"] + _tail + [str(tmp)],
        ["-y", "-i", str(src), "-c:v", "libx264", "-pix_fmt", "yuv420p",
         "-movflags", "+faststart"] + _tail + [str(tmp)],
    ]
    try:
        for args in ladder:
            if _ffmpeg_run(ffmpeg, args, steps, name):
                if not tmp.exists() or tmp.stat().st_size <= 0:
                    steps.append({"name": name, "status": "error",
                                  "stderr": "ffmpeg 返回成功但临时文件为空: %s" % tmp})
                    return False
                os.replace(tmp, out_path)
                return True
        return False
    except _JobCancelled:
        raise
    except Exception as e:
        steps.append({"name": name, "status": "error", "stderr": str(e)[:300]})
        return False
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def _even(n):
    """libx264 + yuv420p 要求宽高为偶数。"""
    n = int(n)
    if n < 2:
        return 2
    return n if n % 2 == 0 else n - 1


def _valid_fps(token):
    """校验 ffprobe 的 r_frame_rate/avg_frame_rate，返回可用于 fps= 的串。"""
    token = str(token or "").strip()
    try:
        if "/" in token:
            num, den = token.split("/", 1)
            if int(num) > 0 and int(den) > 0:
                return token
        elif float(token) > 0:
            return token
    except (TypeError, ValueError, ZeroDivisionError):
        pass
    return "24"


def _probe_video_params(ffprobe, path):
    """读取单路视频的 width/height/fps；读不到返回 None。"""
    if not ffprobe:
        return None
    try:
        r = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height,r_frame_rate,avg_frame_rate",
             "-of", "json", str(path)],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=20)
        if r.returncode != 0:
            return None
        streams = (json.loads(r.stdout or "{}").get("streams") or [])
        if not streams:
            return None
        st = streams[0]
        w, h = int(st.get("width") or 0), int(st.get("height") or 0)
        if w <= 0 or h <= 0:
            return None
        fps = _valid_fps(st.get("r_frame_rate") or st.get("avg_frame_rate"))
        return _even(w), _even(h), fps
    except Exception:
        return None


def _probe_has_audio(ffprobe, path):
    """该文件是否含音频流。⑪ 拼接要靠它决定能不能把音轨一起拼。"""
    if not ffprobe:
        return False
    try:
        r = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "a:0",
             "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=20)
        return r.returncode == 0 and "audio" in (r.stdout or "")
    except Exception:
        return False


def _choose_concat_target(ffprobe, inputs, steps=None, name="concat"):
    """选合集归一化目标：出现次数最多的分辨率；并列时选像素面积更大的。

    fps 同样取出现次数最多的。这样不绑定具体集号、不绑定横屏 1280x720，
    竖屏项目、4K 素材或混合来源都按素材自身的主流规格收敛。
    """
    params = []
    for p in inputs:
        one = _probe_video_params(ffprobe, p)
        if one:
            params.append(one)
    if not params:
        if steps is not None:
            steps.append({"name": name, "status": "warn",
                          "stderr": "ffprobe 不可用，合集按 1280x720@24 归一化"})
        return 1280, 720, "24"
    dims = Counter((w, h) for w, h, _ in params)
    (tw, th), _ = max(dims.items(), key=lambda kv: (kv[1], kv[0][0] * kv[0][1]))
    fps_counts = Counter(f for _, _, f in params)
    tfps, _ = max(fps_counts.items(), key=lambda kv: kv[1])
    return _even(tw), _even(th), tfps


def _normalize_filter(width, height, fps):
    """把任意输入统一到同一尺寸/像素格式/SAR/帧率，再交给 concat。"""
    return (
        "scale=%d:%d:force_original_aspect_ratio=decrease,"
        "pad=%d:%d:(ow-iw)/2:(oh-ih)/2:color=black,"
        "setsar=1,fps=%s,format=yuv420p"
        % (width, height, width, height, fps)
    )


def _encode_episode_graded(ffmpeg, inputs, out_path, steps=None, name="concat", grade=True,
                           target=None, durations=None):
    """多段拼接 +（可选）电影质感，带降级阶梯保证出片：
    完整 _GRADE → 去 noise 层 → 纯拼接。返回 True/False。

    不同来源的视频宽高/SAR/帧率可能不同，而 concat 要求这些参数一致；
    因此先按目标规格逐路归一化，再做 concat。target=(w,h,fps) 由调用方
    按整个 board 统一传入，保证同一部剧各集分辨率一致；不传则按本组输入
    的主流规格自动选择。

    音轨：所有输入都有音频时一起拼（重采样到 48k 立体声），保住 ⑨ 分段里
    模型直出的台词/环境音；有任一段缺音轨则回落无声并记一条 warn。
    """
    if steps is None:
        steps = []
    inputs = [Path(p) for p in inputs]
    if not inputs:
        return False
    if target:
        width, height, fps = target
        width, height, fps = _even(width), _even(height), _valid_fps(fps)
    else:
        ffprobe = _find_ffprobe()
        width, height, fps = _choose_concat_target(ffprobe, inputs, steps, name)
    norm = _normalize_filter(width, height, fps)
    ins = []
    for p in inputs:
        ins += ["-i", str(p)]
    n = len(inputs)
    # 分镜秒数是权威时间轴：模型回片总比下单长（10s 请求回 10.14s，4s 回 4.46s），
    # 11 段能攒出 3~5 秒，成片就比目标集时长。这里每段先裁到分镜秒数再拼。
    _durs = list(durations or [])
    parts = []
    for i in range(n):
        _d = _durs[i] if i < len(_durs) else None
        parts.append("[%d:v]%s%s[v%d]" % (i, _trim_v(_d), norm, i))
    vlabels = "".join("[v%d]" % i for i in range(n))
    # 音轨：⑨ 分段是模型直出的成品，agnes 自带 AAC（含台词与人声），旧的 a=0
    # 会让合集整条静音、对白凭空消失。这里在「所有段都有音轨」时把音频一起拼：
    # 各段先重采样/统一声道再 concat（采样率或声道数不一致时 concat 会直接失败）。
    # 有任一段缺音轨时不做半截拼接（会导致后续段时间轴错位），改为无声并明确告警。
    ffprobe = _find_ffprobe()
    audio_flags = [_probe_has_audio(ffprobe, p) for p in inputs]
    audio_ok = bool(n) and all(audio_flags)
    if audio_ok:
        aparts = ["[%d:a]%saresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                  "asetpts=N/SR/TB[a%d]" % (i, _trim_a(_durs[i] if i < len(_durs) else None), i)
                  for i in range(n)]
        order = "".join("[v%d][a%d]" % (i, i) for i in range(n))
        base = ";".join(parts + aparts) + ";" + order + "concat=n=%d:v=1:a=1[v][ac]" % n
    else:
        base = ";".join(parts) + ";" + vlabels + "concat=n=%d:v=1:a=0[v]" % n
        if any(audio_flags):
            steps.append({"name": name, "status": "warn",
                          "stderr": ("%d/%d 段有音轨，其余缺失 → 合集按无声拼接，"
                                     "避免音画时间轴错位" % (sum(audio_flags), n))})
    if grade:
        ladder = [
            (base + f";[v]{_GRADE_FULL}[vout]", "[vout]"),
            (base + f";[v]{_GRADE_NOISELESS}[vout]", "[vout]"),
            (base, "[v]" if not audio_ok else "[v]"),
        ]
    else:
        ladder = [(base, "[v]")]
    tmp = _temp_output(out_path)
    try:
        for fc, mp in ladder:
            args = (["-y"] + ins + ["-filter_complex", fc, "-map", mp])
            if audio_ok:
                args += ["-map", "[ac]", "-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
            args += ["-c:v", "libx264", "-pix_fmt", "yuv420p",
                     "-movflags", "+faststart", str(tmp)]
            if _ffmpeg_run(ffmpeg, args, steps, name):
                if not tmp.exists() or tmp.stat().st_size <= 0:
                    steps.append({"name": name, "status": "error",
                                  "stderr": "ffmpeg 返回成功但临时文件为空: %s" % tmp})
                    return False
                os.replace(tmp, out_path)
                return True
        return False
    except _JobCancelled:
        raise
    except Exception as e:
        steps.append({"name": name, "status": "error", "stderr": str(e)[:300]})
        return False
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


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

    all_eps = sorted(board.get("episodes") or [], key=lambda e: e.get("ep", 0))

    # 合集目标规格按整个 board 统一算一次，而不是每集各算各的：
    # 否则 E02 多数是 1260x720、E03 多数是 1280x720 时，同一部剧会产出两种分辨率。
    target = None
    if any(len([s for s in (ep.get("segments") or []) if s.get("id")]) > 1
           for ep in all_eps):
        all_inputs = []
        for ep in all_eps:
            for s in ep.get("segments") or []:
                sid = s.get("id")
                if not sid:
                    continue
                p = Path(str(frames_dir / f"{sid}.mp4").replace(chr(92), "/"))
                if p.exists():
                    all_inputs.append(p)
        if len(all_inputs) >= 2:
            target = _choose_concat_target(_find_ffprobe(), all_inputs, steps, "⑪合集归一化")

    eps = all_eps
    if only_eps:
        _only = set(only_eps)
        eps = [e for e in eps if e.get("ep") in _only]

    manifest_eps = []
    for ep in eps:
        epno = ep.get("ep")
        seg_ids = [s.get("id") for s in (ep.get("segments") or []) if s.get("id")]
        # 分镜秒数：每段=其 cut 秒数之和（board 是权威时间轴）
        _dur_by_id = {}
        for s in (ep.get("segments") or []):
            _sid = s.get("id")
            if not _sid:
                continue
            try:
                _d = sum(float((c or {}).get("seconds") or 0) for c in (s.get("cuts") or []))
            except (TypeError, ValueError):
                _d = 0.0
            _dur_by_id[_sid] = round(_d, 3) if _d > 0 else None
        seg_paths = [Path(str(frames_dir / f"{sid}.mp4").replace(chr(92), "/")) for sid in seg_ids]
        existing = [p for p in seg_paths if p.exists()]
        existing_durs = [_dur_by_id.get(sid) for sid, p in zip(seg_ids, seg_paths) if p.exists()]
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
                ok = _grade_single_clip(ffmpeg, existing[0], out_path, steps, f"⑪ffmpeg-E{epno:02d}", grade,
                                        duration=existing_durs[0])
                note = "（单段，已加电影质感）" if grade else "（单段，直接复制）"
            else:
                ok = _encode_episode_graded(ffmpeg, existing, out_path, steps,
                                            f"⑪ffmpeg-E{epno:02d}", grade, target=target,
                                            durations=existing_durs)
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
        except _JobCancelled:
            # 用户停止：立刻向上抛，由流水线落 cancelled；不要把这一集记成失败后继续拼下一集。
            raise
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
