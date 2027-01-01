#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""支路上下文：给 Runner 凑齐它真正会碰的那几个属性。

Runner（webapp/pipeline.py:164）只用这些：
    cfg / steps / errors / warnings / output_path / notify / is_cancelled /
    stage_skip / stage_on / job_id / usage_by_step
所以 talk 没必要复用 drama 那 1000 行 build_context（大纲、章节切分、六视图、
资产复用全在里面）。这里只做"一条支路跑得起来"的最小集合，语义逐条对齐：

  * run()       —— 与原实现同款：取消即跳、Popen 挂句柄、超时杀进程树、strict 语义；
  * notify()    —— 补时间戳 + 深拷贝 + 进度回调 + 告警 sidecar；
  * is_cancelled() —— 走 job_runtime 模块属性（不能 from-import，P5 踩过）；
  * stage_skip() —— 支路不设 gate，仅保留接口。
"""
from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import job_runtime as _jr
from job_runtime import _PipelineCancelled, _set_current_job, _set_current_run_dir, run_checked
from run_warnings import write_run_warnings

_WEBAPP_DIR = Path(__file__).resolve().parent.parent
_SCRIPTS_DIR = _WEBAPP_DIR.parent / "scripts"
for _p in (str(_WEBAPP_DIR), str(_SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

IMPORT_ERRORS_KEY = "_import_errors"

_STEP_ICON = {"running": "▶", "ok": "✓", "fail": "✗", "error": "✗",
              "warn": "△", "skip": "-", "cancelled": "⏹", "timeout": "⏱"}


class LaneContext:
    """支路上下文。属性名必须与 PipelineContext 一致，Step 才不用分叉。"""

    def __init__(self, **attrs):
        self.__dict__.update(attrs)


def _write_json(path, data):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def build_lane_context(lane, text, output_dir, cfg, progress_callback=None,
                       resume=False, job_id=None, trace=None):
    """构造一条支路的上下文。

    lane       : "talk" / "reverse" / "persona"
    text       : 入口文本（talk 是口播稿；reverse 留空）
    output_dir : 产出目录（与 drama 同一套 run-<ts>-<jid> 约定，runs_gc 才能认）
    trace      : 可选 BootTrace（P42）。给了就在每个准备阶段后 lap 一下，
                 时间账才能把「启动到 C1」摊成建目录/落文本/写身份证三块。
    """

    def _lap(key):
        if trace is not None:
            try:
                trace.lap(key)
            except Exception:
                pass

    cfg = dict(cfg or {})
    _set_current_job(job_id)
    output_path = Path(output_dir).resolve()
    _set_current_run_dir(str(output_path))
    output_path.mkdir(parents=True, exist_ok=True)

    try:
        from lanes import registry
        dirs = registry.get(lane).get("dirs") or ()
    except Exception:
        dirs = ()
    for sub in dirs:
        (output_path / sub).mkdir(parents=True, exist_ok=True)
    _lap("dirs")

    # 入口文本落 input.txt：内容没变就不动文件——否则每次续跑都把 mtime 刷新，
    # 下游"产物比上游新就 skip"的判定会全部失效（P0 冒烟实测踩到）。
    inlet = output_path / "input.txt"
    old = None
    if inlet.exists():
        try:
            old = inlet.read_text(encoding="utf-8")
        except Exception:
            old = None
    if text and text != old:
        inlet.write_text(text, encoding="utf-8")
    elif not text and resume and old is not None:
        text = old          # 续跑只传 output_dir 时，从 input.txt 读回
    elif not text and not inlet.exists():
        inlet.write_text("", encoding="utf-8")
    _lap("input")

    # run 身份证：report 页与 runs_gc 都认它；失败零副作用
    try:
        from run_manifest import write_initial_manifest
        write_initial_manifest(output_path, cfg=cfg, job_id=job_id,
                               stage_plan=cfg.get("stage_plan"))
    except Exception:
        pass
    _lap("manifest")

    env = os.environ.copy()
    # Windows 上 python3 是 Microsoft Store 占位存根（exit 9009），子脚本一律拿真解释器
    env.setdefault("PYTHON", sys.executable)
    env["SHUOHAO_GATE_LOG_DIR"] = str(output_path)
    env["SHUOHAO_USAGE_STATE"] = str(output_path / ".usage.jsonl")

    steps, errors, warnings = [], [], []
    _log_seen = {}
    # P62：跨步骤的中止账本（同一条任务里共用一份）。只在 kill 档建。
    _gate = {"budget": None}

    if job_id:
        _jr.runlog_line(job_id, "==== 支路 %s 运行开始 %s ===="
                        % (lane, time.strftime("%Y-%m-%d %H:%M:%S")))

    def _step_log(nm, st):
        if not job_id or not nm or _log_seen.get(nm) == st:
            return
        _log_seen[nm] = st
        _jr.runlog_line(job_id, "%s %s [%s]" % (_STEP_ICON.get(st, "·"), nm, st))

    def _notify():
        if progress_callback:
            for _s in steps:
                if "ts" not in _s and "started_at" not in _s and "finished_at" not in _s:
                    _s["ts"] = time.strftime("%Y-%m-%d %H:%M:%S")
            progress_callback(copy.deepcopy(steps))
        try:
            write_run_warnings(output_path, steps, extra=warnings)
        except Exception:
            pass

    def _is_cancelled():
        try:
            with _jr.jobs_lock:
                j = _jr.jobs.get(job_id)
                return bool(j and j.get("_cancel"))
        except Exception:
            return False

    def run(name, args, out_file=None, strict=True, timeout=300, cwd=None,
            progress_label=None, progress_idle_timeout=None, beat=None):
        """执行一步子进程。语义与 drama 的 ctx.run 一致（见 pipeline.py:483）。

        ⚠ 并发安全：所有状态写在自己这条 step 字典上（`st`），不是 `steps[-1]`。
        支路里有多线程同时调 run 的地方（talk 的 13 镜片段并发编码），
        用 `steps[-1]` 会把 A 的结果写到 B 的步骤上 —— 表现为步骤表"串味"：
        某镜显示别人的耗时、别人的 stderr，失败还被记到成功的那一步。

        `beat`（P60，可选）：`{"unit","total","stage","note","probe","interval"}`。
        给了就给这一步挂阶段心跳，页面能看到"第 96/464 帧、已 40.2s"。
        `probe` 是零参函数，返回 `(done, total)` 或 `{"done","total"}`；它在后台
        线程里跑，读的是**盘上的变化**（子进程逐帧写文件），不依赖子进程打印进度。
        不给 `probe` 就只是"已跑多久"（stage-only），绝不编百分比。
        """
        st = {"name": name, "status": "running",
              "started_at": time.strftime("%Y-%m-%d %H:%M:%S")}
        # P62：连环中止预算封盘之后，后面的步骤不再起——不是"失败"，是"这次不跑了"。
        # 判据只看 kill 档留下的中止记录，warn 档从不封盘。
        if _gate["budget"] is not None and _gate["budget"].blocked_now():
            st.update({"status": "skipped",
                       "finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                       "stderr": "前序步骤连环中止，本次不再起：%s"
                                 % _gate["budget"].reason()})
            steps.append(st)
            errors.append("%s: %s" % (name, st["stderr"]))
            _step_log(name, "skip")
            _notify()
            return None
        if _is_cancelled():
            st.update({"status": "cancelled",
                       "finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                       "stderr": "任务已取消，跳过该步骤"})
            steps.append(st)
            _notify()
            return None
        steps.append(st)
        _step_log(name, "running")
        _notify()
        _hb, _watch, _guard, _led = None, None, None, None
        _procs = {}          # 本步的子进程句柄（判卡闸门只杀这一个）
        # P62：三档。off（默认，P60 行为：只报不杀）/ warn（只落告警，绝不杀）/
        # kill（先记后杀）。P61 的 `1/true/yes/on` 仍按 kill 解释，旧 cfg 不用改。
        # 为什么默认仍是 off：杀进程会丢产物，talk 里 13 镜并发编码一旦误杀就是整片白跑。
        try:
            from lanes import heartbeat as _hbk
        except Exception:
            _hbk = None
        _gate_mode = _hbk.gate_mode(cfg) if _hbk is not None else "off"
        _abort_on = _gate_mode == "kill"
        _gate_cfg = _hbk.gate_cfg(cfg) if _hbk is not None else {}
        if _gate["budget"] is None and _gate_mode == "kill":
            _gate["budget"] = _hbk.AbortBudget(_gate_cfg.get("max_steps"),
                                               _gate_cfg.get("window"))
        _abort_grace = _gate_cfg.get("grace")
        if beat:
            # 心跳是附加物：起不来就当没有，绝不因为它让这一步失败
            try:
                _led = _hbk.open_ledger(output_path, name=name)
                _hb = _hbk.attach(_hbk.Shim(job_id), st,
                                  unit=beat.get("unit", ""),
                                  total=beat.get("total"),
                                  stage=beat.get("stage", ""),
                                  note=beat.get("note", ""),
                                  interval=beat.get("interval"),
                                  ledger=_led, name=name,
                                  # 没有探针的步骤（T5 一条 ffmpeg）也要每秒留一行：
                                  # 否则一条 3 分钟的编码在台账里只有首尾两行。
                                  keepalive=not beat.get("probe"))
                if beat.get("probe"):
                    _watch = _hbk.watch(_hb, beat["probe"],
                                        interval=beat.get("probe_interval"))
                if _gate_mode in ("warn", "kill"):
                    _guard = _hbk.guard(
                        _hb,
                        kill=(lambda: _hbk.kill_proc(_procs.get("p")))
                        if _abort_on else None,
                        grace=_abort_grace, mode=_gate_mode)
            except Exception:
                _hb, _watch, _guard = None, None, None
        try:
            r = run_checked(job_id, args, timeout=timeout,
                            cwd=cwd or str(_WEBAPP_DIR.parent), env=env,
                            progress_label=progress_label,
                            progress_idle_timeout=progress_idle_timeout,
                            on_proc=(lambda p: _procs.setdefault("p", p)) if _abort_on else None)
            stdout, stderr = r.stdout, r.stderr
            ok = r.returncode == 0
            if _guard is not None and getattr(_guard, "aborted", False):
                # 被判卡闸门杀掉：这不是"这一步失败了"，是"这一步被认定死了"。
                # 单独一个状态，页面和报告都能区分，`partial` 让下游知道产物是半截的。
                reason = getattr(_guard, "reason", "") or "心跳判卡"
                st.update({"status": "aborted",
                           "finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                           "partial": True,
                           "abort_reason": reason,
                           "stdout": (stdout or "")[:2000],
                           "stderr": (reason + "\n" + (stderr or ""))[:2000]})
                _notify()
                try:
                    from lanes import heartbeat as _hbk
                    _hbk.mark_aborted(output_path, name, reason,
                                      extra={"rc": r.returncode})
                except Exception:
                    pass
                if strict:
                    errors.append("%s: %s" % (name, reason))
                # P62：把这一枪记进跨步骤账本。够了就封盘，后面的步骤不再起——
                # 一条片子里连着死两步，问题多半在盘/在机器，不在这两步本身。
                try:
                    if _gate["budget"] is not None and _gate["budget"].hit():
                        st["chain_stopped"] = True
                        errors.append("连环中止：%s" % _gate["budget"].reason())
                        _notify()
                except Exception:
                    pass
                return None
            st["status"] = "ok" if ok else ("warn" if not strict else "fail")
            st["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            st["stdout"] = (stdout or "")[:2000]
            st["stderr"] = (stderr or "")[:2000]
            _notify()
            if not ok and strict:
                errors.append("%s: %s" % (name, (stderr or stdout or "")[:500]))
                return None
            if out_file and stdout:
                Path(out_file).parent.mkdir(parents=True, exist_ok=True)
                Path(out_file).write_text(stdout, encoding="utf-8")
            return stdout
        except subprocess.TimeoutExpired as e:
            _used = max(1, int(getattr(e, "timeout", 0) or timeout))
            st.update({"status": "timeout",
                       "finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                       "stderr": "超过 %ss 未结束，已中止" % _used})
            _notify()
            if strict:
                errors.append("%s: 超时（%ss）" % (name, _used))
            return None
        except _PipelineCancelled:
            st.update({"status": "cancelled",
                       "finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                       "stderr": "任务已取消"})
            _notify()
            raise
        except Exception as e:
            st.update({"status": "error",
                       "finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                       "stderr": str(e)[:400]})
            _notify()
            if strict:
                errors.append("%s: %s" % (name, str(e)[:500]))
            return None
        finally:
            # 收尾顺序要紧：先停闸门（它还会杀进程）、再停探针（它还在往 st["beat"]
            # 写）、最后给心跳收尾，否则最后一条 beat 会被探针覆盖成"还没结束"。
            if _guard is not None:
                try:
                    _guard.stop()
                except Exception:
                    pass
            if _watch is not None:
                try:
                    _watch.stop()
                except Exception:
                    pass
            if _hb is not None:
                try:
                    # 中止过的步骤已经由 Beat.abort() 打好 finished/原因，再 finish()
                    # 会把 stall 抹成 False、把"已中止"变成"已完成"。
                    if not getattr(_hb, "aborted", False):
                        _hb.finish()
                except Exception:
                    pass
            if _led is not None:
                try:
                    _led.close()
                except Exception:
                    pass

    def _stage_on(_key):
        # 支路不设 gate：任何阶段都"可跑"，步进模式对它无意义
        return True

    def _stage_requested(_key):
        return False

    def _stage_skip(label_, key):
        steps.append({"name": "%s(阶段跳过)" % label_, "status": "skip",
                      "stderr": "支路 %s 不使用阶段门控（%s）" % (lane, key)})
        _notify()

    ctx = LaneContext()
    ctx.lane = lane
    ctx.cfg = cfg
    ctx.steps = steps
    ctx.errors = errors
    ctx.warnings = warnings
    ctx.output_path = output_path
    ctx.output_dir = str(output_path)
    ctx.job_id = job_id
    ctx.resume = bool(resume)
    ctx.novel_text = text or ""
    ctx.text = text or ""
    ctx.env = env
    ctx.progress_callback = progress_callback
    ctx.notify = _notify
    ctx.is_cancelled = _is_cancelled
    ctx.run = run
    ctx.stage_on = _stage_on
    ctx.stage_requested = _stage_requested
    ctx.stage_skip = _stage_skip
    ctx.usage_by_step = {}
    return ctx
