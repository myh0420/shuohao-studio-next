#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""任务运行时与取消层（P4 从 server.py 抽出，定义与原处逐字一致）。

包含：_PipelineCancelled 异常、活跃子进程表、线程本地上下文、
_job_cancelled / run_checked / _clear_active_procs / _job_gate_log_dir 等。

依赖方向：app_state → 本模块 → creative / board / server。
本模块**不 import server**，因此不会触发 server.lock / JobDB 初始化副作用。

jobs / jobs_lock 由 server.py 在 JobStore 构造完成后调用 bind_jobs() 注入
（Explicit Dependency Injection）。注入的是同一个对象引用，不会与 server 里的
jobs 分裂成两份状态。这里的默认值让模块可独立 import 单测：未注入时
取消检查一律视为「未取消」，_job_gate_log_dir 返回空串。
"""
import os
import subprocess
import threading
import time

from app_state import PROJECT_ROOT

# 由 server.py 的 Composition Root 注入，见 bind_jobs()。
jobs = {}
jobs_lock = threading.Lock()


def bind_jobs(store, lock):
    """注册任务表与它的锁。必须在任何流水线启动前调用一次。"""
    global jobs, jobs_lock
    jobs = store
    jobs_lock = lock


def _clear_active_procs(job_id):
    """任务收尾：清掉已退出子进程的句柄，避免重启后新旧两路进程混在同一集合。"""
    if not job_id:
        return
    with _ACTIVE_PROCS_LOCK:
        s = _ACTIVE_PROCS.get(job_id)
        if s:
            for p in list(s):
                try:
                    if p.poll() is not None:
                        s.discard(p)
                except Exception:
                    s.discard(p)
            if not s:
                _ACTIVE_PROCS.pop(job_id, None)


def _job_gate_log_dir(job_id):
    """从任务记录取它的产出目录，供子脚本把 .gates.jsonl 写到各自 run 里。

    只读 _cache 的单次 get（CPython dict 原子操作，不需要 jobs_lock）：
    run_checked 可能在已经持有 jobs_lock 的调用栈里被间接触发，这里再取锁会自锁。
    """
    if not job_id:
        return ""
    try:
        j = jobs._cache.get(job_id)
    except Exception:
        return ""
    if not j:
        return ""
    d = j.get("output_dir") or ""
    if not d and j.get("output_rel"):
        d = str(PROJECT_ROOT / j["output_rel"])
    return d


def _beat_job(job_id):
    """长子进程运行期间刷 last_update 心跳，避免看门狗把「合法的长时间子进程」
    误判成卡死（last_update 原本只在步骤完成时刷新，⑩ 漂移检测这类步骤按规模
    动态算的超时预算可达 1~2 小时，跑满 45min 就会被固定阈值误杀）。

    无锁直读 jobs._cache 引用、原地写单个 float 键——与 _job_gate_log_dir 同模式：
    run_checked 可能处在已持有 jobs_lock 的调用栈里，再取锁会自锁；CPython GIL
    下 dict 单键读/写是原子的，看门狗无锁读同一键不会撕裂。子进程自带 timeout，
    真卡死仍由 run_checked 的 deadline 抛 TimeoutExpired 兜底，不会因此被永久放过。
    未注入 jobs（CLI / 单测）或 job_id 为空 / 任务已移除时一律无害跳过。
    """
    if not job_id:
        return
    try:
        cache = getattr(jobs, "_cache", jobs)
        j = cache.get(job_id)
        if j is not None:
            j["last_update"] = time.time()
    except Exception:
        pass


class _PipelineCancelled(Exception):
    """用户点击「⏹ 停止」：LLM 填充等长耗时的**进程内**循环（非子进程，_proc terminate 杀不到）
    收到取消信号后抛出，立即中断流水线。run_job 的兜底 except 会把它落成 cancelled 而非 error。"""


# ── 通用子进程取消层（2026-11-05）──────────────────────────────────────
# 旧行为：DELETE /api/job 只置 job["_cancel"]=True 并 terminate job["_proc"]，
# 而 job["_proc"] 只在 run_pipeline 内层 run() 里挂过。⑨视频 / ⑨关键帧 / ⑧报告等
# 模块级函数各自用 subprocess.run 起子进程，既不登记句柄、循环里也不查取消标记，
# 于是「任务已取消」后视频仍一段接一段生成（每段还卡满 300s 超时），能继续烧几小时。
# 现在所有耗时子进程统一走 run_checked：①启动前查取消 ②句柄登记到全局表
# ③运行期间每 0.3s 查取消，命中即杀整个进程树并抛 _PipelineCancelled
# ④用户点停止/看门狗判卡死时，_cancel_job_runtime 一次性杀掉该 job 所有在册进程。
_ACTIVE_PROCS = {}            # job_id -> set(Popen)
_ACTIVE_PROCS_LOCK = threading.Lock()
_TLS = threading.local()      # worker 线程上下文：让没显式传 job_id 的老函数也能被取消


def _set_current_job(job_id):
    _TLS.job_id = job_id


def _current_job_id():
    return getattr(_TLS, "job_id", None)


def _job_cancelled(job_id):
    """读内存里的取消标记。job_id 为空/未知时一律视为未取消，兼容 CLI 与单集重跑。"""
    if not job_id:
        return False
    try:
        with jobs_lock:
            j = jobs.get(job_id)
            return bool(j and j.get("_cancel"))
    except Exception:
        return False


def _kill_proc_tree(proc):
    """强杀进程及其子孙。proc.kill() 只杀主进程，provider_gen 派生的 ffmpeg /
    网关请求子进程会变孤儿继续烧钱；Windows 用 taskkill /T /F 才干净。"""
    if proc is None:
        return
    try:
        if proc.poll() is not None:
            return
    except Exception:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/pid", str(proc.pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=8)
        else:
            proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _register_proc(job_id, proc):
    if job_id:
        with _ACTIVE_PROCS_LOCK:
            _ACTIVE_PROCS.setdefault(job_id, set()).add(proc)
    # 兼容看门狗/旧代码读 job["_proc"]
    try:
        with jobs_lock:
            j = jobs.get(job_id) if job_id else None
            if j is not None:
                j["_proc"] = proc
    except Exception:
        pass


def _unregister_proc(job_id, proc):
    if job_id:
        with _ACTIVE_PROCS_LOCK:
            s = _ACTIVE_PROCS.get(job_id)
            if s:
                s.discard(proc)
                if not s:
                    _ACTIVE_PROCS.pop(job_id, None)
    try:
        with jobs_lock:
            j = jobs.get(job_id) if job_id else None
            if j is not None and j.get("_proc") is proc:
                j["_proc"] = None
    except Exception:
        pass


def _cancel_job_runtime(job_id, job=None):
    """停止任务：置取消标记 + 立即杀掉该 job 所有在册子进程树。

    杀进程放到后台线程，避免调用方持有 jobs_lock 时 taskkill 卡住整个 API；
    run_checked 自身的 0.3s 轮询是竞态兜底（停止瞬间刚登记的新进程也会自行退出）。
    """
    if job is not None:
        job["_cancel"] = True
    with _ACTIVE_PROCS_LOCK:
        procs = list(_ACTIVE_PROCS.get(job_id) or ()) if job_id else []

    def _kill_all():
        for p in procs:
            _kill_proc_tree(p)

    if procs:
        threading.Thread(target=_kill_all, daemon=True).start()


def _check_cancelled(job_id, where=""):
    """不走子进程的密集循环也要有取消检查点。"""
    if _job_cancelled(job_id):
        raise _PipelineCancelled(f"任务已取消（{where or '流水线中断'}）")


def _job_worker_alive(job):
    """worker 线程是否仍活着。状态可能已被上一轮「停止」写成 cancelled，
    但线程仍在跑 ⑨ 视频 —— 此时若按「已结束任务」直接删掉内存记录，
    worker 的 _is_cancelled() 就读不到标记，会一路跑完全部分镜。"""
    th = job.get("_thread") if isinstance(job, dict) else None
    return bool(th is not None and getattr(th, "is_alive", lambda: False)())


def run_checked(job_id, args, timeout=300, env=None, cwd=None):
    """可被用户停止的子进程执行器，返回 subprocess.CompletedProcess。

    取消 → 抛 _PipelineCancelled；超时 → 抛 subprocess.TimeoutExpired（与旧
    subprocess.run 一致）。用后台线程读管道，避免输出写满管道时阻塞、
    同时主循环仍能响应取消。
    """
    job_id = job_id or _current_job_id()
    if _job_cancelled(job_id):
        raise _PipelineCancelled("任务已取消")
    # 质检门日志按任务隔离：子脚本默认写 cwd/.gates.jsonl，而 cwd 大多是固定的
    # PROJECT_ROOT，多任务并发会把所有门的失败交错追加进同一个文件。
    # 不修改调用方传入的 env（多个步骤共用同一个 dict），只在副本上补。
    _gd = _job_gate_log_dir(job_id)
    if env is None:
        env = os.environ.copy()
    else:
        env = dict(env)
    if _gd:
        env.setdefault("SHUOHAO_GATE_LOG_DIR", _gd)
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0
    proc = subprocess.Popen(
        args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace",
        cwd=cwd, env=env, creationflags=flags,
    )
    _register_proc(job_id, proc)
    out_buf, err_buf = [], []

    def _drain(stream, buf):
        try:
            buf.append(stream.read())
        except Exception:
            pass
        finally:
            try:
                stream.close()
            except Exception:
                pass

    threads = [threading.Thread(target=_drain, args=(proc.stdout, out_buf), daemon=True),
               threading.Thread(target=_drain, args=(proc.stderr, err_buf), daemon=True)]
    for t in threads:
        t.start()
    cancelled = False
    timed_out = False
    deadline = time.monotonic() + (timeout or 300)
    # 长步骤心跳：每隔 BEAT_INTERVAL 刷一次 job["last_update"]，让看门狗知道
    # 「子进程活着、正在受控轮询」，不再拿固定 45min 无进度阈值误杀合法长任务
    # （如 ⑩ 漂移检测按规模算的预算可达 2 小时）。节流避免高频写；真卡死仍由
    # deadline 到点抛 TimeoutExpired，看门狗的存活线程检查也照常生效。
    BEAT_INTERVAL = 15.0
    last_beat = 0.0
    try:
        while proc.poll() is None:
            if _job_cancelled(job_id):
                cancelled = True
                _kill_proc_tree(proc)
                break
            if time.monotonic() >= deadline:
                timed_out = True
                _kill_proc_tree(proc)
                break
            _now = time.monotonic()
            if _now - last_beat >= BEAT_INTERVAL:
                _beat_job(job_id)
                last_beat = _now
            time.sleep(0.3)
        try:
            proc.wait(timeout=10)
        except Exception:
            pass
        for t in threads:
            t.join(timeout=2)
    finally:
        _unregister_proc(job_id, proc)
    stdout = "".join(out_buf)
    stderr = "".join(err_buf)
    if cancelled:
        raise _PipelineCancelled("任务已取消")
    if timed_out:
        raise subprocess.TimeoutExpired(args, timeout, output=stdout, stderr=stderr)
    rc = proc.returncode
    if rc is None:      # 极端情况：wait 没拿到退出码，绝不能当成成功
        rc = -1
    return subprocess.CompletedProcess(args, rc, stdout, stderr)
