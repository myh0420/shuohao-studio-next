#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P187 从 board_video.py 拆出的异步结算：场景表、尾帧、在飞排空、待恢复、异步结算、关键帧等待

拆出原因：board_video.py 到 1909 行、41 个顶层符号，其中 generate_videos_for_board 一个函数
就占 994 行；② 视频段的预算/参考图/进度/清单/异步结算五件事全挤在同一个文件里，
每加一种兜底都要在 1900 行里找落点。按函数级依赖图切成 budget / probe / refs / progress /
catalog / asyncflow / generate 七块（组级 DAG 无环），本文件是 asyncflow 块。
函数体与原文件逐字一致，只是搬了位置。

依赖 （无）。对外统一由 board_video.py 门面 re-export，`import board_video` 一行不用改。

打桩纪律（P187）：本包所有对 time / job_runtime / grade_concat 的访问都走 `deps.xxx`
（`from . import deps as _deps`），不要在子模块里各自 import 这几个名字 ——
否则拆包后同一个名字会有好几份副本，测试打一处只改到一份，桩静默失效。
"""

import json
import re
import subprocess
import sys
from pathlib import Path

_WEBAPP_DIR = Path(__file__).resolve().parents[1]
if str(_WEBAPP_DIR) not in sys.path:
    sys.path.insert(0, str(_WEBAPP_DIR))

from app_state import PROJECT_ROOT, SCRIPTS_DIR, SKILLS_DIR
# P5 增强名字解析检查发现：_generate_storyboard_agnes 的嵌套修复闭包会用到
# _llm_chat / _loads_llm，generate_videos_for_board 用 time.strftime 记步骤时间；
# P4 搬运时漏了这三个 import（只在特定分支运行时才 NameError）。
from qc_loop import parse_qc_results, pick_first_frame

# grade_concat 在 scripts/ 下；server.py 启动时插过，独立 import 时这里补上。
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from job_runtime import _PipelineCancelled, _current_job_id  # noqa: F401
from grade_concat import _grade_single_clip  # noqa: F401
from . import deps as _deps  # noqa: F401  P187 打桩入口



def scene_map_from_board(board_obj, art_obj):
    """board 段 sceneIndex → 场景名（名字取自 art.json 的 id→name）。

    两代 board 结构都要认：
    - 旧：`episodes[].scenes[*]` 直接带 sceneIndex/sceneId；
    - 现行：`episodes[].segments[*]` 只有 sceneIndex，sceneId 藏在 cuts[].sceneId。
    漏掉后者，场景图永远进不了 ⑨ 的参考图（2026-12-16 实例：refs 只有关键帧+人物）。
    """
    id2name = {str(s.get("id")): str(s.get("name") or s.get("id"))
               for s in ((art_obj or {}).get("scenes") or []) if s.get("id")}
    out = {}
    for ep in (board_obj or {}).get("episodes") or []:
        for sc in ep.get("scenes") or []:
            if sc.get("sceneIndex") is not None and sc.get("sceneId") in id2name:
                out[sc["sceneIndex"]] = id2name[sc["sceneId"]]
        for sg in ep.get("segments") or []:
            idx = sg.get("sceneIndex")
            if idx is None or idx in out:
                continue
            scid = sg.get("sceneId")
            if scid not in id2name:
                for cut in (sg.get("cuts") if isinstance(sg.get("cuts"), list) else []):
                    cand = (cut or {}).get("sceneId")
                    if cand in id2name:
                        scid = cand
                        break
            if scid in id2name:
                out[idx] = id2name[scid]
    return out


def _build_tail_prev(board_obj):
    """P1-5：建「段 id → 同集同场景内的前一段 id」映射。

    只有同集（ep）且同 sceneIndex 的相邻段才续接：跨场景（换景）或跨集
    （时间/地点跳）串尾帧会穿帮，故不链。同一场景内按分镜顺序串成链：
    E01-02→E01-01、E01-03→E01-02 ……

    返回 {段id: 前一段id}；每场景首段不在映射里（没有前段）。
    数据异常（board 结构不合法）返回 {}，调用方静默回落。
    """
    if not isinstance(board_obj, dict):
        return {}
    prev_of = {}
    last_in_scene = {}
    for ep in board_obj.get("episodes") or []:
        if not isinstance(ep, dict):
            continue
        epn = ep.get("ep")
        for sg in ep.get("segments") or []:
            if not isinstance(sg, dict):
                continue
            sid = sg.get("id")
            if not sid:
                continue
            key = (epn, sg.get("sceneIndex"))   # 同集 + 同场景才续接
            prev_id = last_in_scene.get(key)
            if prev_id:
                prev_of[str(sid)] = str(prev_id)
            last_in_scene[key] = sid
    return prev_of


def _inflight_drain(run_dir, limit, job_id=None, _notify=None, budget_s=1800, poll_every=5):
    """B：异步提交节奏保护。已提交到 limit 段在途时，原地等到任一回调/轮询落盘
    （在途数 < limit）才放行下一段，避免上百段一次性全塞进网关队列打爆上游。

    只读 img_cb 的「视频」kind 记录在途数（status 非 done/failed），每 poll_every 秒
    刷一次心跳；任务取消立刻冒泡 _PipelineCancelled；预算耗尽仍未腾出名额则返回
    False，调用方照常继续提交（退化为现状「全提完再 settle」，不丢段、不死等）。
    默认 limit=0 时本函数根本不会被调用（零扰动）。返回 True=腾出名额 / False=预算耗尽。
    """
    import img_cb as _icb
    try:
        total = int(budget_s or 0)
    except (TypeError, ValueError):
        total = 1800
    t0 = _deps.time.time()
    while True:
        if job_id is not None:
            _deps._check_cancelled(job_id, "⑨视频·在途窗口")
        try:
            _deps._beat_job(job_id)
        except Exception:
            pass
        try:
            inflight = sum(1 for r in _icb.list_records(run_dir)
                           if str(r.get("kind") or "") == "视频"
                           and r.get("status") not in ("done", "failed"))
        except Exception:
            inflight = 0
        if inflight < limit:
            return True
        if _deps.time.time() - t0 >= total:
            return False
        try:
            _notify()
        except Exception:
            pass
        _deps.time.sleep(poll_every)


def _extract_tail_frame(frames_dir, seg_id, out_video):
    """P1-5：从已产出的段视频抽末帧 → frames/<seg>/tail-frame.png。

    稳健取法：ffprobe 拿时长 → 从（时长-0.1s）精确取 1 帧（≈末帧）；
    拿不到时长/无 ffprobe 时退回 ffmpeg `-sseof -0.1`。失败/无 ffmpeg/空文件
    静默回落返回 None，绝不阻断出片——尾帧只是下一段的「可选」首帧来源，
    抽不出就回落到场景图/关键帧首帧逻辑。
    """
    try:
        _p = Path(out_video)
        if not (_p.exists() and _p.stat().st_size > 0):
            return None
        _ffmpeg = _deps._find_ffmpeg()
        if not _ffmpeg:
            return None
        _dst = Path(frames_dir) / seg_id / "tail-frame.png"
        _dst.parent.mkdir(parents=True, exist_ok=True)
        # 定位 ffprobe（grade_concat 现成的解析器，比手搓路径可靠）
        _probe = _deps._find_ffprobe()
        _ss = None
        if _probe:
            try:
                _dur = subprocess.run(
                    [_probe, "-v", "error", "-show_entries", "format=duration",
                     "-of", "default=nw=1:nk=1", str(_p)],
                    capture_output=True, text=True, timeout=30)
                if _dur.returncode == 0 and _dur.stdout.strip():
                    _ss = max(0.0, float(_dur.stdout.strip()) - 0.1)
            except Exception:
                _ss = None
        if _ss is not None:
            # -ss 放 -i 之后=精确定位（解码到该时刻取 1 帧，短视频也快）
            _r = subprocess.run(
                [_ffmpeg, "-y", "-i", str(_p), "-ss", "%.3f" % _ss,
                 "-frames:v", "1", str(_dst)],
                capture_output=True, text=True, timeout=120)
        else:
            _r = subprocess.run(
                [_ffmpeg, "-y", "-sseof", "-0.1", "-i", str(_p),
                 "-frames:v", "1", str(_dst)],
                capture_output=True, text=True, timeout=120)
        if _r.returncode == 0 and _dst.exists() and _dst.stat().st_size > 0:
            return str(_dst)
    except Exception:
        pass
    return None


def _recover_pending_async(run_dir):
    """把上一次进程留下、已提交上游但还没落盘的视频任务找回来。

    提交成功那一刻 img_cb 就把 `<run>/.img-async/<task_id>.json` 原子写到了磁盘
    （task_id + poll_url + dest），所以进程崩了、任务被取消、机器重启，都还能凭它继续等。
    重提的代价是双份：队满时大概率再失败一次，等于同一段钱花两遍（2026-12-18 现象）。

    只挑 kind=视频、且 dest 还不存在的记录；空文件也算没完成。
    """
    try:
        import img_cb
    except Exception:
        return []
    try:
        recs = img_cb.list_records(Path(run_dir))
    except Exception:
        return []
    out, seen = [], set()
    for r in recs:
        if str(r.get("kind") or "") != "视频":
            continue
        seg = str(r.get("asset_id") or "").strip()
        dest = str(r.get("dest") or "").strip()
        if not seg or not dest or seg in seen:
            continue
        try:
            p = Path(dest)
            if p.exists() and p.stat().st_size > 0:
                continue
        except OSError:
            pass
        seen.add(seg)
        out.append((seg, dest))
    return out


def _settle_video_async(frames_dir, pending, cfg, steps, _notify, job_id=None, grade_one=None,
                       tail_frame_on=False):
    """⑨ 视频异步收口：等网关回调把已提交的段写进 frames/<seg>.mp4。

    pending: [(seg_id, out_path)]，返回 (done, left_seg_ids)。

    为什么先提交完再统一等：每段一个子进程、提交只要几秒，真正的耗时在网关出片。
    旧做法是逐段「请求 + 轮询」，一条连接要挂 5~10 分钟，撞上我方段预算/看门狗
    就被切断，网关却还在出 —— 成品永远送不回来（2026-11-26 现象）。
    现在提交完立刻释放连接，等回调或 `img_cb.wait_pending` 的 poll_url 兜底。
    """
    try:
        import img_cb
    except Exception:
        return 0, [s for s, _ in pending]
    if not pending:
        return 0, []
    run_dir = Path(frames_dir).parent
    try:
        budget = int(cfg.get("video_async_budget") or 1800)
    except (TypeError, ValueError):
        budget = 1800

    step = {"name": "⑨视频异步等待", "status": "running",
            "started_at": _deps.time.strftime("%Y-%m-%d %H:%M:%S"),
            "stdout": "已提交 %d 段，等网关回调落盘（预算 %ds）" % (len(pending), budget)}
    steps.append(step)
    try:
        _notify()
    except Exception:
        pass

    def _tick(done, total, left):
        step["stdout"] = "视频异步：已完成 %d/%d，仍等 %d 段（%s）" % (
            done, total, len(left), "、".join(sorted(left)[:12]))

    def _stop():
        # 只抛不返回 True：取消要立刻冒泡成 _PipelineCancelled，
        # 而不是让 wait_pending 当成「正常结束」继续往下走。
        if job_id:
            _deps._check_cancelled(job_id, "⑨视频异步等待")
        return False

    try:
        done, left = img_cb.wait_pending(run_dir, budget, on_tick=_tick,
                                         should_stop=_stop, kinds=("视频",))
    except _PipelineCancelled:
        step["status"] = "cancelled"
        step["finished_at"] = _deps.time.strftime("%Y-%m-%d %H:%M:%S")
        try:
            _notify()
        except Exception:
            pass
        raise
    except Exception as e:
        step["status"] = "warn"
        step["stderr"] = ("等待回调异常：%s" % str(e)[:200])
        step["finished_at"] = _deps.time.strftime("%Y-%m-%d %H:%M:%S")
        try:
            _notify()
        except Exception:
            pass
        return 0, [s for s, _ in pending]

    left_set = set(str(x) for x in (left or []))
    arrived = 0
    for seg_id, out in pending:
        _st = None
        for s in reversed(steps):
            if s.get("name") == "⑨视频-%s" % seg_id:
                _st = s
                break
        _p = Path(out)
        if _p.exists() and _p.stat().st_size > 0:
            arrived += 1
            if _st is not None:
                _st.pop("queued", None)
                _st["status"] = "ok"
                _st["stdout"] = ((_st.get("stdout") or "")
                                 + "\n（已由网关回调落盘：%s）" % _p.name)[:2000]
            if grade_one:
                grade_one(seg_id, out, "ok")
            # P1-5：异步段落盘后补抽尾帧（下一段可能拿它当首帧）
            if tail_frame_on:
                _extract_tail_frame(frames_dir, seg_id, out)
        else:
            if _st is not None:
                _st["status"] = "warn"
                _st["stderr"] = ("预算耗尽仍未回调落盘；网关可能仍在出片，"
                                 "稍后重跑本步（未落盘的段会重新提交）")[:2000]

    if left_set:
        step["status"] = "warn"
        step["stderr"] = ("预算耗尽，仍有 %d 段未落盘：%s\n"
                          "【怎么处理】网关任务仍在内存里时，重跑本步会再次提交；"
                          "也可先看 8799 的 /admin/async-tasks 确认状态"
                          % (len(left_set), "、".join(sorted(left_set)[:20])))
    else:
        step["status"] = "ok"
        step["stdout"] = "视频异步全部落盘（%d 段，经网关回调）" % arrived
    step["finished_at"] = _deps.time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        _notify()
    except Exception:
        pass
    return arrived, sorted(left_set)


def _wait_keyframe_async(frames_dir, ep, budget_s, steps, _notify, job_id=None):
    """⑧ 本集异步收口：等网关回调把 202 的帧写进 frames/E##/，返回 (完成数, 剩余 key)。

    与 ④b 共用 img_cb.wait_pending（含 poll_url 兜底）。board 不能 import
    pipeline_steps（反向依赖），所以这里只做薄封装：步骤记账 + 取消检查。
    """
    try:
        import img_cb
    except Exception:
        return 0, []
    run_dir = Path(frames_dir).parent
    pref = "E%02d-" % int(ep)
    match = lambda rec, p=pref: str(rec.get("asset_id") or "").startswith(p)

    step = {"name": "⑧关键帧异步等待-E%02d" % int(ep), "status": "running",
            "started_at": _deps.time.strftime("%Y-%m-%d %H:%M:%S"),
            "stdout": "等待网关回调落盘（预算 %ds）" % budget_s}
    steps.append(step)
    try:
        _notify()
    except Exception:
        pass

    def _tick(done, total, left):
        step["stdout"] = "关键帧异步：已完成 %d/%d，仍等 %d 帧（%s）" % (
            done, total, len(left), "、".join(sorted(left)[:10]))

    try:
        done, left = img_cb.wait_pending(run_dir, budget_s, on_tick=_tick,
                                         kinds=("关键帧",), match=match)
    except Exception as e:
        step["status"] = "warn"
        step["stderr"] = str(e)[:200]
        step["finished_at"] = _deps.time.strftime("%Y-%m-%d %H:%M:%S")
        try:
            _notify()
        except Exception:
            pass
        return 0, []

    if left:
        step["status"] = "warn"
        step["stderr"] = ("预算耗尽，仍有 %d 帧未回调落盘：%s\n"
                          "【怎么处理】可稍后单步重跑本集关键帧（已出的帧会跳过）"
                          % (len(left), "、".join(sorted(left))))
    else:
        step["status"] = "ok"
        step["stdout"] = "本集关键帧异步全部落盘（%d 帧）" % done
    step["finished_at"] = _deps.time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        _notify()
    except Exception:
        pass
    return done, left
