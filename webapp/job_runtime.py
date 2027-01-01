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
import re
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


def system_exit_message(e, label="任务"):
    """把 safe-delete 守卫抛出的 SystemExit 转成可展示的终态文案（纯函数，可直测）。

    SystemExit 不是 Exception 的子类，worker 里只写 `except Exception` 会漏掉它，
    线程静默消失、任务永远挂 running。三处 worker 统一用本函数生成错误文案，
    文案口径一致，也便于断言「确实写进了 errors」而不只是源码里有分支。
    """
    return "%s被安全守卫中断（SystemExit）: %s" % (label, str(e)[:200])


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


# ── 任务实时日志（旁路写入，绝不参与流水线判定）──────────────────────
# 每个任务的 run 目录写一份 run.log：步骤状态切换写一行标记，子进程 stdout/stderr
# 由 run_checked 的 drain 线程逐行追加。前端任务卡「📋 日志」走 /api/job/<jid>/log
# 按字节游标增量拉取，实现实时滚动。
# 所有写入 try/except 包裹：磁盘满 / 目录被锁都不允许拖垮流水线。
_RUNLOG_LOCK = threading.Lock()
_REDACT_RES = (
    re.compile(r"sk-[A-Za-z0-9_\-]{12,}"),
    re.compile(r"(?i)\b(api[_-]?key|access[_-]?token|refresh[_-]?token|bearer|secret|password)\b\s*[:=]\s*[^\s,;\"']+"),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b"),
)


def _redact_log(text):
    s = str(text)
    for _r in _REDACT_RES:
        s = _r.sub(lambda m: (m.group(1) + "=***") if m.lastindex else "***", s)
    return s


def _runlog_path(job_id):
    d = _job_gate_log_dir(job_id)
    return os.path.join(d, "run.log") if d else ""


def runlog_open(job_id):
    """打开任务日志文件（追加、行缓冲）。无 job_id / 注入未就绪时返回 None。"""
    p = _runlog_path(job_id)
    if not p:
        return None
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        return open(p, "a", encoding="utf-8", buffering=1)
    except Exception:
        return None


def _runlog_emit(fh, text):
    if not fh:
        return
    try:
        with _RUNLOG_LOCK:
            fh.write(_redact_log(text).rstrip("\r\n") + "\n")
            fh.flush()
    except Exception:
        pass


def runlog_line(job_id, text):
    """偶发单行（步骤状态标记）：开-写-关，调用频率低。"""
    fh = runlog_open(job_id)
    try:
        _runlog_emit(fh, text)
    finally:
        try:
            if fh:
                fh.close()
        except Exception:
            pass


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
# 而 job["_proc"] 只在 run_pipeline 内层 run() 里挂过。⑨视频 / ⑧关键帧 / ⑧报告等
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


def _set_current_run_dir(run_dir):
    """绑定当前 worker 线程的 run 目录（P0-3 usage 记账用）。

    与 job_id 同一个 thread-local：多任务并发时各线程各存各的账本路径，
    不写进程级 env（那会让后启动的任务覆盖前一个、把 token 记错 run）。
    """
    _TLS.run_dir = run_dir


def _current_run_dir():
    return getattr(_TLS, "run_dir", "") or ""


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


# ── 确认门（P92）────────────────────────────────────────────────────────
# 和取消标记同一形状：一个内存布尔 + 一份磁盘凭据。
# 为什么要有磁盘那份：任务在等确认时用户可能重启服务，"我点过了"这件事不能丢；
# 内存里的 `_gate_ok` 落在 jobs 表里也行，但 jobs 表是镜像对账写回的，
# 一份 40 字节的门票文件比"靠库回填"更直接。
def _gate_ticket_path(job_id):
    try:
        from pathlib import Path
        return Path(__file__).resolve().parent / ".jobs" / ("%s.gate" % job_id)
    except Exception:
        return None


def gate_mark(job_id, why=""):
    """给任务开一张确认门票（内存 + 磁盘都写）。返回 True/False。"""
    if not job_id:
        return False
    try:
        with jobs_lock:
            j = jobs.get(job_id)
            if j is None:
                return False
            j["_gate_ok"] = True
            j["_gate_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            j["_gate_state"] = "confirmed"
    except Exception:
        return False
    p = _gate_ticket_path(job_id)
    try:
        if p is not None:
            p.write_text("%s\t%s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), why or ""),
                         encoding="utf-8")
    except Exception:
        pass
    return True


def _job_gate_ok(job_id):
    """这个任务确认过没有：先看内存，再补看磁盘门票（重启后仍认账）。"""
    if not job_id:
        return False
    try:
        with jobs_lock:
            j = jobs.get(job_id)
            if j is not None and j.get("_gate_ok"):
                return True
    except Exception:
        pass
    p = _gate_ticket_path(job_id)
    try:
        return bool(p is not None and p.is_file())
    except Exception:
        return False


def _alive_path(job_id):
    """帧图探活结果落在哪（P106）：和门票同一层，一份小 JSON，重启后仍认。"""
    try:
        from pathlib import Path
        return Path(__file__).resolve().parent / ".jobs" / ("%s.alive" % job_id)
    except Exception:
        return None


def frames_alive_mark(job_id, ok, picks=None, hits=None, dead=None, by="", ms=None):
    """记一次帧图探活结果（P106）。返回写进去的那份账。

    为什么要落盘：P105 的结果只放在页面内存里，刷新一下就回到"什么都在"，
    而详情页那句话是"看详情才知道打不开"——列表和详情很容易说两种话。
    落一份 `{"ok":…,"at":…,"picks":[…],"hits":…,"dead":[…]}`，列表接口读它，
    刷新、换浏览器、重启服务之后都还是同一句话。

    `dead`（P106 第 44 轮真机补的）：逐个探点里打不开的那几个帧号。
    只记"通/不通"是不够的——探 4 个点、2 个死了、2 个活着，按"过半算通"就成了
    "4 个链接全好"，其中两个其实是死链。这不是"少提示"，是把坏链当成了证据。

    `ms`（P110）：每个点各花了多少毫秒。只记通不通，慢盘和坏链看起来一样——
    帧都在、只是每个点要等 800 毫秒，页面会写"都开得开"，可点开一张图要转半天。
    """
    def _ints(v):
        out = []
        for x in (v or []):
            try:
                out.append(int(x))
            except (TypeError, ValueError):
                continue
        return out

    doc = {"ok": bool(ok), "at": time.strftime("%Y-%m-%d %H:%M:%S"),
           "picks": _ints(picks),
           "hits": (int(hits) if hits is not None else None),
           "dead": _ints(dead),
           # P109：谁探的（`auto` 打开详情时自动探 / `ui` 人手点「再探一次」/ `api` 脚本）。
           # 不记来源的话，页面只能写"上次探于…"——看不出这一趟是人真的验了，还是进来就自动跑了一遍。
           "by": str(by or "")}
    # P110：逐点耗时。只收正数，乱七八糟的值一律丢掉（不编一个数给页面）。
    _ms = []
    for one in (ms or []):
        if not isinstance(one, dict):
            continue
        try:
            _i = int(one.get("idx"))
            _v = float(one.get("ms"))
        except (TypeError, ValueError):
            continue
        if _v < 0:
            continue
        _ms.append({"idx": _i, "ms": round(_v, 1)})
    if _ms:
        doc["ms"] = _ms
    p = _alive_path(job_id)
    # P111：探活耗时留个历史。只记"当次最慢 198 毫秒"说明不了盘是不是最近才变慢——
    # 同一批点连着量三次，从 12 → 90 → 380 是盘在恶化，从 400 → 9 是首点建连。
    # 所以每次追加一条摘要，最多留 12 条（再多也没人看，还会把账撑大）。
    try:
        prev = _alive_doc(job_id) or {}
        _hist = [x for x in (prev.get("hist") or []) if isinstance(x, dict)]
    except Exception:
        _hist = []
    _tot = None
    _worst = None
    if _ms:
        _tot = round(sum(float(x["ms"]) for x in _ms), 1)
        _worst = max(_ms, key=lambda x: float(x["ms"]))
    _hist.append({"at": doc["at"], "by": doc["by"], "ok": doc["ok"],
                  "n": len(doc["picks"]), "hits": doc["hits"],
                  "total_ms": _tot,
                  "worst_ms": (round(float(_worst["ms"]), 1) if _worst else None),
                  "worst_idx": (int(_worst["idx"]) if _worst else None)})
    doc["hist"] = _hist[-12:]
    if p is not None:
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            import publish
            publish.atomic_write_json(p, doc)
        except Exception:
            try:
                p.write_text(__import__("json").dumps(doc, ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass
    # P170：写完这份账顺手登进 `.jobs/alive_index.json`。列表为一行要问"探过没有"，
    # 而 491 条里只有 16 条真有这份文件 —— 让列表去 491 个名字里逐个找，就是
    # 每次列表白付 5 秒。登记一次，以后列表只翻一本册子。
    try:
        import alive_index
        alive_index.register(job_id, doc)
    except Exception:
        pass
    return doc


def _alive_doc(job_id):
    p = _alive_path(job_id)
    if p is None:
        return None
    try:
        if not p.is_file():
            return None
        import json
        d = json.loads(p.read_text(encoding="utf-8") or "{}")
        if not isinstance(d, dict) or "ok" not in d:
            return None
        return d
    except Exception:
        return None


def job_frames_dead(job_id):
    """这个任务的帧图探活过没有、通不通（P106）。

    返回 True（有帧打不开）/ False（全通）/ None（没探过——没探过就别挂标记，
    挂上去等于替一条没查过的片子下结论）。
    部分死也算 True：列表行宁可说得严重一点，也不能把死链说成好的。
    """
    d = _alive_doc(job_id)
    if d is None:
        return None
    if d.get("dead"):
        return True
    return (not bool(d.get("ok")))


def job_frames_alive(job_id):
    """探活那份账的摘要（P108）：`{"at","ok","dead","picks","hits"}`，没探过就是 None。

    为什么要单独给一份：`job_frames_dead` 只回答"通不通"，`job_frames_dead_n` 只回答
    "死几个"。页面上那句「上次探于 …」要的是 `at`——不把它端出去，页面只能记本屏
    内存里的时刻，刷新就没了，看着像"刚验过"。
    """
    d = _alive_doc(job_id)
    if d is None:
        return None
    return {"at": str(d.get("at") or ""), "ok": bool(d.get("ok")),
            "dead": d.get("dead") or [], "picks": d.get("picks") or [],
            "hits": d.get("hits"), "by": str(d.get("by") or ""),
            # P110：逐点耗时（老账没有这一项，就是空表——不编数）
            "ms": d.get("ms") or [],
            # P111：最近几次的耗时摘要（最多 12 条），页面拿来判"盘是不是最近才变慢"
            "hist": [x for x in (d.get("hist") or []) if isinstance(x, dict)][-12:]}


def job_frames_dead_n(job_id):
    """这次探过的点里，有几个点打不开（P106）。没探过返回 None。"""
    d = _alive_doc(job_id)
    if d is None:
        return None
    dead = d.get("dead") or []
    if dead:
        return len(dead)
    # 老账（P106 之前）只有 ok，没有 dead：不通就当整批不通，说成"全部"
    if not d.get("ok"):
        try:
            return len(d.get("picks") or []) or None
        except Exception:
            return None
    return 0


def gate_reset(job_id, why=""):
    """把门票收回、门状态清零——"重开门"之前必须先做这一步。

    为什么不能只把状态写成 waiting：老门票还在盘上（`<jid>.gate`），
    `_job_gate_ok()` 先看内存、再看磁盘文件，于是新门一开就被上一轮的门票放行，
    人根本没机会看新表。这不是"多等一会儿"，是门形同虚设。
    """
    if not job_id:
        return False
    try:
        with jobs_lock:
            j = jobs.get(job_id)
            if j is None:
                return False
            j["_gate_ok"] = False
            j["_gate_state"] = ""
            j["_gate_at"] = ""
            j["_gate_rev"] = 0
            j["_gate_rev_note"] = ""
    except Exception:
        return False
    p = _gate_ticket_path(job_id)
    try:
        if p is not None and p.is_file():
            # 不裸删（运行期 unlink 被安全守卫禁），改成归档一份：下次开门读不到它。
            p.replace(p.parent / (p.name + ".prev"))
    except Exception:
        pass
    return True


def _job_gate_state(job_id):
    if not job_id:
        return ""
    try:
        with jobs_lock:
            j = jobs.get(job_id)
            if j is not None:
                return str(j.get("_gate_state") or "")
    except Exception:
        pass
    return ""


def _set_gate_state(job_id, state):
    if not job_id:
        return
    try:
        with jobs_lock:
            j = jobs.get(job_id)
            if j is not None:
                j["_gate_state"] = state
    except Exception:
        pass


def set_gate_by(job_id, by):
    """记下"这一次点头/改表是谁按的"（P98）。页面按就叫 ui，脚本按就写脚本名。"""
    if not job_id:
        return
    try:
        with jobs_lock:
            j = jobs.get(job_id)
            if j is not None:
                j["_gate_by"] = str(by or "")[:24]
    except Exception:
        pass


def _job_gate_by(job_id):
    if not job_id:
        return ""
    try:
        with jobs_lock:
            j = jobs.get(job_id)
            if j is not None:
                return str(j.get("_gate_by") or "")
    except Exception:
        pass
    return ""


def _bump_gate_rev(job_id, note=""):
    """表在门上被改了一次（P94）。

    停在门上的那条线程只认这一个数：它变了说明"人动过表、我该刷新那句话，
    但还没点头"。用计数器而不是布尔，是因为改几次都要能说清（"改过 2 处"）。
    """
    if not job_id:
        return 0
    try:
        with jobs_lock:
            j = jobs.get(job_id)
            if j is None:
                return 0
            j["_gate_rev"] = int(j.get("_gate_rev") or 0) + 1
            j["_gate_rev_note"] = str(note or "")
            return j["_gate_rev"]
    except Exception:
        return 0


def _job_gate_rev(job_id):
    if not job_id:
        return 0
    try:
        with jobs_lock:
            j = jobs.get(job_id)
            if j is not None:
                return int(j.get("_gate_rev") or 0)
    except Exception:
        pass
    return 0


def _job_gate_rev_note(job_id):
    if not job_id:
        return ""
    try:
        with jobs_lock:
            j = jobs.get(job_id)
            if j is not None:
                return str(j.get("_gate_rev_note") or "")
    except Exception:
        pass
    return ""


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


def _cancel_job_runtime(job_id, job=None, source=""):
    """停止任务：置取消标记 + 立即杀掉该 job 所有在册子进程树。

    杀进程放到后台线程，避免调用方持有 jobs_lock 时 taskkill 卡住整个 API；
    run_checked 自身的 0.3s 轮询是竞态兜底（停止瞬间刚登记的新进程也会自行退出）。

    source：谁发起的停止（用户点停止 / 删除级联 / 看门狗 / 重启冲突）。
    以前五种来源都只留一个 `cancelled` 状态，日志里全长得像「用户已取消」，
    出现「我没点停止任务却 cancelled」时无从判断，只能靠时间点猜。现在统一
    记进 job["cancel_source"] 并由流水线的取消汇总步骤回显。
    """
    if job is not None:
        job["_cancel"] = True
        if source:
            job["cancel_source"] = str(source)[:120]
    with _ACTIVE_PROCS_LOCK:
        procs = list(_ACTIVE_PROCS.get(job_id) or ()) if job_id else []

    def _kill_all():
        for p in procs:
            _kill_proc_tree(p)

    if procs:
        threading.Thread(target=_kill_all, daemon=True).start()


def _job_cancel_source(job_id):
    """读取消来源（供流水线的「任务已取消」汇总步骤回显）；读不到返回空串。"""
    try:
        cache = getattr(jobs, "_cache", jobs)
        j = cache.get(job_id) or {}
        return str(j.get("cancel_source") or "")
    except Exception:
        return ""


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


# ── 长步骤结构化进度（当前用于 ⑩ 漂移检测）───────────────────────────────
# QC 脚本 character-qc.mjs 每比对完一组打印 " [45/360] 帧 × 角色 … ok"，
# run_checked 逐行读到后交给 _publish_progress 写成 job["progress"]，前端轮询
# /api/job 即可显示进度条 + 百分比 + 预计剩余时间，不用再干等几十分钟。
_QC_PROGRESS_RE = re.compile(r"\[(\d+)\s*/\s*(\d+)\]")


def _fmt_eta(seconds):
    """把秒数格式化成简短中文时长：'约 18 分 30 秒' / '不到 1 分钟'。"""
    seconds = int(max(0, seconds))
    if seconds < 60:
        return "不到 1 分钟" if seconds > 5 else "即将完成"
    if seconds < 3600:
        m, s = divmod(seconds, 60)
        return f"约 {m} 分" + (f" {s} 秒" if s >= 10 else "")
    h, rem = divmod(seconds, 3600)
    m = rem // 60
    return f"约 {h} 小时" + (f" {m} 分" if m else "")


def _publish_progress(job_id, label, done, total, started_at):
    """把一组进度写进 job["progress"]（顶层非下划线 → 随 GET /api/job 返回前端）。

    **只能由 run_checked 主线程调用**：drain 子线程里只做 readline + 正则匹配、
    把 (done,total) 暂存到局部容器，避免子线程直接写 job 字典与 cb() 写盘竞态。
    无锁直读 jobs._cache 引用、原地覆盖单个 progress 键（与 _beat_job 同模式）：
    run_checked 可能处在已持 jobs_lock 的调用栈里，再取锁会自锁。
    ETA 用墙钟：elapsed/(done) × (total-done)，首组样本少时自动收敛。
    """
    if not job_id:
        return
    try:
        cache = getattr(jobs, "_cache", jobs)
        j = cache.get(job_id)
        if j is None:
            return
        done = max(0, int(done))
        total = max(0, int(total))
        pct = int(done * 100 / total) if total > 0 else 0
        elapsed = max(0.001, time.monotonic() - started_at)
        rate = done / elapsed if done > 0 else 0.0          # 组/秒
        eta = _fmt_eta((total - done) / rate) if rate > 0 and total > done else "即将完成"
        j["progress"] = {
            "label": label or "",
            "done": done,
            "total": total,
            "percent": min(100, pct),
            "eta": eta,
            "elapsed": int(elapsed),
        }
    except Exception:
        pass


def run_checked(job_id, args, timeout=300, env=None, cwd=None, progress_label=None,
                progress_idle_timeout=None, on_proc=None):
    """可被用户停止的子进程执行器，返回 subprocess.CompletedProcess。

    取消 → 抛 _PipelineCancelled；超时 → 抛 subprocess.TimeoutExpired（与旧
    subprocess.run 一致）。用后台线程读管道，避免输出写满管道时阻塞、
    同时主循环仍能响应取消。

    progress_label 非空时（当前仅 ⑩ 漂移检测）：stdout 改逐行读、匹配子进程打印的
    "[done/total]" 进度行，把最新进度回填到 job["progress"] 供前端显示进度条。
    不传时行为与旧版逐字一致（stream.read() 一次性读），其余几十个步骤零扰动。

    progress_idle_timeout：仅配合 progress_label 使用。每出现一次「进度前进」就把
    截止时间重置为该秒数——慢但一直在出结果的步骤（如 ⑩ 的逐组视觉比对）不会被
    固定预算误杀；只有连续这么久没有任何新结果才判超时。不传则保持旧的固定预算。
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
    # 本步骤的实时日志句柄：整步共用一个 open，drain 线程逐行 append。
    # 关句柄统一放在 finally（含取消/超时），绝不泄漏；无 job 时为 None、零扰动。
    _log_fh = runlog_open(job_id)
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0
    proc = subprocess.Popen(
        args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace",
        cwd=cwd, env=env, creationflags=flags,
    )
    _register_proc(job_id, proc)
    # P61：把进程句柄交给调用方（判卡闸门要能只杀**这一步**的子进程树）。
    # 为什么不复用 job["_proc"]：talk 里 13 镜片段是并发编码，一个 job 同时挂着
    # 十几个 Popen，按 job 杀会把还在正常渲的兄弟镜一起杀掉。
    if callable(on_proc):
        try:
            on_proc(proc)
        except Exception:
            pass
    out_buf, err_buf = [], []
    # 进度态：drain 子线程只写这个局部字典的 (done,total) 两个键，主线程轮询时
    # 读到再调 _publish_progress 回填 job。绝不在子线程碰 job 字典——cb() 在主线程
    # 持 jobs_lock 写 steps 并 _save_job，子线程并发改 job 会 dictionary changed size。
    # 不启用进度时 progress_state 恒为空，_drain 走原 stream.read() 分支。
    progress_state = {}
    _progress_on = bool(progress_label)

    def _drain(stream, buf, for_progress=False, tag=""):
        # 一律逐行读：既供实时日志逐行 append，也让进度行一 flush 就能解析。
        # "".join(buf) 与旧 stream.read() 逐字等价，stdout/stderr 返回内容零扰动。
        try:
            for line in iter(stream.readline, ""):
                buf.append(line)
                if _log_fh:
                    _runlog_emit(_log_fh, tag + line.rstrip("\r\n"))
                if for_progress:
                    m = _QC_PROGRESS_RE.search(line)
                    if m:
                        # 单键赋值，GIL 下原子；主线程只读、覆盖式写，无需加锁。
                        progress_state["done"] = m.group(1)
                        progress_state["total"] = m.group(2)
        except Exception:
            pass
        finally:
            try:
                stream.close()
            except Exception:
                pass

    threads = [threading.Thread(target=_drain, args=(proc.stdout, out_buf, _progress_on, ""), daemon=True),
               threading.Thread(target=_drain, args=(proc.stderr, err_buf, False, "[stderr] "), daemon=True)]
    for t in threads:
        t.start()
    _progress_t0 = time.monotonic()   # ETA 墙钟起点，仅进度步骤使用
    last_progress_key = None          # 上次回填的 (done,total)，避免重复写
    cancelled = False
    timed_out = False
    deadline = time.monotonic() + (timeout or 300)
    # 进度续期：预算不是「整步最多 N 秒」，而是「N 秒内没新结果才杀」。
    # 只有显式传了 progress_idle_timeout 且启用进度解析的步骤才生效。
    _idle = max(1, int(progress_idle_timeout)) if progress_idle_timeout else 0
    _timed_out_after = timeout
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
                _timed_out_after = max(1, int(time.monotonic() - _progress_t0))
                _kill_proc_tree(proc)
                break
            _now = time.monotonic()
            if _now - last_beat >= BEAT_INTERVAL:
                _beat_job(job_id)
                last_beat = _now
            # 主线程回填进度：drain 子线程只更新局部 progress_state，这里读它并写
            # job["progress"]。有变化才写，节流到进度真前进时，避免每 0.3s 覆盖。
            if _progress_on and progress_state:
                _key = (progress_state.get("done"), progress_state.get("total"))
                if _key != last_progress_key:
                    last_progress_key = _key
                    _publish_progress(job_id, progress_label,
                                      progress_state.get("done", 0),
                                      progress_state.get("total", 0),
                                      _progress_t0)
                    if _idle:
                        deadline = time.monotonic() + _idle
            time.sleep(0.3)
        try:
            proc.wait(timeout=10)
        except Exception:
            pass
        for t in threads:
            t.join(timeout=2)
        # drain 读完管道后补一次最终回填：进程快速结束（最后几行进度还没被主循环
        # 轮询到）时，也能把最终 done/total 显示出来，不会停在中间百分比。
        if _progress_on and progress_state:
            _publish_progress(job_id, progress_label,
                              progress_state.get("done", 0),
                              progress_state.get("total", 0),
                              _progress_t0)
    finally:
        _unregister_proc(job_id, proc)
        # 关日志句柄（取消/超时/异常都走这里），避免每步泄漏一个 fd。
        if _log_fh:
            try:
                _log_fh.close()
            except Exception:
                pass
    stdout = "".join(out_buf)
    stderr = "".join(err_buf)
    if cancelled:
        raise _PipelineCancelled("任务已取消")
    if timed_out:
        raise subprocess.TimeoutExpired(args, _timed_out_after, output=stdout, stderr=stderr)
    rc = proc.returncode
    if rc is None:      # 极端情况：wait 没拿到退出码，绝不能当成成功
        rc = -1
    return subprocess.CompletedProcess(args, rc, stdout, stderr)

def safe_name(s):
    """与 character-refs skill 的 safeName 完全等价（角色目录名归一化）。

    character-refs.mjs 的 `new` 命令用 safeName(name) 建角色目录（把空格/斜杠/
    冒号/问号/引号/尖括号/竖线/中点「·」等替换成半角减号「-」），后续读取
    asset.json 时若仍用原始角色名（含 ·）拼路径，目录名(减号)与逻辑名(点)
    错位 → ENOENT 批量失败。所有「cast_dir / 角色名 / ...」的磁盘路径都先过
    本函数，消除错位。
    """
    s = str(s).strip()
    s = re.sub(r'[\s/\\:*?"<>|·]+', '-', s)
    s = re.sub(r'^-+|-+$', '', s)
    return s or 'character'
