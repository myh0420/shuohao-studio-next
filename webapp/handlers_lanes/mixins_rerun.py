"""handlers_lanes/mixins_rerun.py — 复跑与支路复跑（P191 从 handlers_lanes.py 拆出）。

来源：webapp/handlers_lanes.py 原 L7602–L7804，逐字搬运。唯一改动是把 server 侧的裸名
（jobs / jobs_lock / PROJECT_ROOT / load_config / _json_safe / publish / _jr / _detaicache）
写成 `_deps.xxx`——测试打桩只有 deps 一处落点，拆包不会出现「各持一份副本」。
`tests/_src.py` 的 src_norm() 会把 `_deps.` 前缀剥掉再比，所以按原字面写的静态断言照旧成立。

⚠ 禁止重跑 .tmp/p191_split3.py：一次性迁移脚本，读切前快照；重跑会覆盖此后新增的业务。
"""

import threading
import time
from . import deps as _deps
from .detail import _job_out_dir, _json_put, _read_json
from .rerun import lane_rerun_material, rerun_try_log


class LanesRerunMixin:
    """复跑与支路复跑（P191）。

    方法体一字未改；`self` 的解析靠 __init__ 把六个 mixin 组合起来。
    """

    def _h_post_job_codev_rerun(self, ctx):
        """POST /api/job/<id>/codev/rerun（P133 的旧口；P134 起是一层薄壳）

        老前端、老脚本还在打这条路径。它现在只做一件事：收口到通用续跑口，
        并且只放 codev——别让这条 codev 的路由被当成"所有支路都能从这儿进"。
        """
        return self._h_post_job_lane_rerun(ctx, only="codev")

    def _h_post_job_lane_rerun(self, ctx, only=None):
        """POST /api/job/<id>/rerun（P134）：所有支路共用的一条续跑口。

        P133 的定位没变：`/api/job/<id>/restart` 由 lane_scope 判，支路一律 400
        「这是支路任务，不能从主线重启」。而支路任务的可重放材料本来就在
        `job.config`（codev 的剪辑表、reverse 的参考片、cut 的源片与剪辑单）或
        产出目录（talk 的 `input.txt`）里，所以这条口子只做一件事：照原配置、
        在同一产出目录，从第一条不满足产出判据的步骤往下跑。

        和 reopen 的区别要写清（两条路都通向 C1，容易混）：
        - **reopen** 是「出片之后改了表、要再出一版」，要求盘上 edit.json / edit_src.json
          都在（它要把改过的源表钉回记录）。
        - **rerun** 是「这条挂了，照原样再来一次」，盘上可能什么都没有——它只认
          job.config 与 input.txt，不认盘上的那张表。

        走的是主线同一个 `run_lane`（不是自己手搭上下文）：checks、run.json 收尾、
        boot trace 全都跟正常提交一致，续跑出来的片子才和重提一条长得一样。
        P133 只给 codev 开了这条路且手搭上下文，codev 续跑因此跳过了质检——
        这一批顺手对齐，四条支路一条路。

        不许在跑着的时候再点一次：同目录两路会写同一批中间文件（P96 那类串写）。
        """
        jid = ctx.m.group(1)
        _by_try = ""
        try:
            _bdt = ctx.data if isinstance(getattr(ctx, "data", None), dict) else {}
            _by_try = str(_bdt.get("by") or "api")[:40]
        except Exception:
            _by_try = "api"
        with _deps.jobs_lock:
            job = _deps.jobs.get(jid)
            if job is None:
                self._send_json({"error": "任务不存在"}, 404)
                return
            _lane_j = str(job.get("lane") or "drama")
            _od_try = _job_out_dir(job)
            if only and _lane_j != only:
                rerun_try_log(_od_try, False, "不是%s，续跑走通用的口子" % only,
                              400, _lane_j, jid, _by_try)
                self._send_json({"error": "任务「%s」不是%s，续跑走通用的 /api/job/<id>/rerun"
                                 % (jid, only)}, 400)
                return
            if _lane_j == "drama":
                rerun_try_log(_od_try, False, "主线任务，续跑走它的 /restart",
                              400, _lane_j, jid, _by_try)
                self._send_json({"error": "任务「%s」是主线任务，续跑走它的 /restart" % jid}, 400)
                return
            st = str(job.get("status") or "")
            if st in ("running", "queued"):
                rerun_try_log(_od_try, False, "还在跑（%s），等它收尾再续跑" % st,
                              409, _lane_j, jid, _by_try)
                self._send_json({"error": "这条还在跑（%s），等它收尾再续跑" % st}, 409)
                return
            job = dict(job)
        lane = str(job.get("lane") or "")
        cfg = dict(job.get("config") or {})
        out_dir = _job_out_dir(job)
        if out_dir is None:
            self._send_json({"error": "这条任务没有产出目录，不能就地续跑"}, 409)
            return
        _ok, mat, _why = lane_rerun_material(lane, cfg, out_dir)
        if not _ok:
            rerun_try_log(out_dir, False, _why, 409, lane, jid, _by_try)
            self._send_json({"error": _why, "lane": lane}, 409)
            return
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            self._send_json({"error": "产出目录建不了：%s" % str(e)[:80]}, 500)
            return

        from server import _save_job

        # 续跑要给 talk 把稿子递进去（resume 时它自己也会从 input.txt 读回，
        # 但显式传一次，免得将来 build_lane_context 那段"读回"被谁改掉）。
        _txt = ""
        if lane == "talk":
            try:
                _txt = (out_dir / "input.txt").read_text(encoding="utf-8")
            except Exception:
                _txt = ""
        _src_bytes = int(mat.get("bytes") or 0)

        # P133：次数要能跨重启数下去。`rerun_count` 只在内存 job 里，落库那张表没有这一列
        # （jobdb.upsert_job 的列是固定的），服务一重启就回到 None——真机撞到过：
        # 第二次续跑写出来的 rerun.json 还是 n=1。盘上这份账本来就在，拿它当底最稳。
        _rn = 0
        try:
            _old = _read_json(out_dir / "rerun.json", {}) or {}
            _rn = int(_old.get("n") or 0)
        except Exception:
            _rn = 0
        _n = max(int(job.get("rerun_count") or 0), _rn) + 1
        with _deps.jobs_lock:
            j = _deps.jobs.get(jid)
            if j is None:
                self._send_json({"error": "任务记录已删除"}, 409)
                return
            j["config"] = dict(j.get("config") or {})
            if lane == "codev" and str(cfg.get("codev_edit") or "").strip():
                # codev 的"表"就是它的入口材料，续跑前钉回 config（reopen 同一条教训）
                j["config"]["codev_edit"] = str(cfg.get("codev_edit") or "").strip()
            j["status"] = "running"
            j["steps"] = []
            j["errors"] = []
            j["warnings"] = []
            j["error"] = ""
            j["finished_at"] = None
            j["started_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            j["last_update"] = time.time()
            j["_cancel"] = False
            # 与 reopen 同一条教训：门状态只能由 C3b 写，这里写 waiting 会让页面
            # 以为门开好了（P97-1d 那次的真机现象），所以只写 sampling。
            # 门是 codev 独有的东西，别的支路没有这一格：给它们也写，详情页会长出
            # 一块"门在采样"的幽灵面板。
            if lane == "codev":
                j["_gate_state"] = "sampling"
            j["rerun_count"] = _n
            _cfg_run = dict(j.get("config") or {})
            _save_job(jid, j)
        try:
            _bd = ctx.data if isinstance(getattr(ctx, "data", None), dict) else {}
            _by = str(_bd.get("by") or "api")[:40]
        except Exception:
            _by = "api"
        try:
            _json_put(out_dir / "rerun.json",
                      {"v": 1, "n": _n, "by": _by,
                       "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                       "lane": lane,
                       "material": mat,
                       "src_bytes": _src_bytes,
                       "why": "按 job.config 从第一条不满足产出判据的步骤往下重跑"})
        except Exception:
            pass
        rerun_try_log(out_dir, True, "已起跑（第 %d 次）" % _n, 200, lane, jid, _by, n=_n)

        def _run():
            from server import run_lane

            def cb(steps):
                with _deps.jobs_lock:
                    if jid not in _deps.jobs:
                        return
                    _deps.jobs[jid]["steps"] = steps
                    _deps.jobs[jid]["last_update"] = time.time()
                    _save_job(jid, _deps.jobs[jid])

            try:
                _c = dict(_cfg_run)
                _c.pop("_step_mode", None)
                _t0 = time.time()
                # run_lane 而不是手搭 build_lane_context：checks、run.json 收尾、
                # boot trace 跟正常提交走同一条，续跑出来的片子和重提一条同形。
                res = run_lane(lane, _txt, str(out_dir), _c, None, cb, True, jid,
                               job_start=_t0) or {}
                with _deps.jobs_lock:
                    if jid not in _deps.jobs:
                        return
                    jj = _deps.jobs[jid]
                    jj["steps"] = res.get("steps") or []
                    jj["warnings"] = res.get("warnings") or []
                    if res.get("errors"):
                        jj["status"] = "error"
                        jj["errors"] = res.get("errors")
                        jj["error"] = str((res.get("errors") or [""])[-1])[:400]
                    else:
                        jj["status"] = "done"
                        jj["error"] = ""
                    jj["result"] = res
                    jj["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    jj["last_update"] = time.time()
                    _save_job(jid, jj)
            except SystemExit:
                with _deps.jobs_lock:
                    if jid not in _deps.jobs:
                        return
                    _deps.jobs[jid]["status"] = "error"
                    _deps.jobs[jid]["errors"] = ["续跑时被安全守卫中断（SystemExit）"]
                    _deps.jobs[jid]["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    _save_job(jid, _deps.jobs[jid])
            except Exception as e:
                with _deps.jobs_lock:
                    if jid not in _deps.jobs:
                        return
                    _deps.jobs[jid]["status"] = "error"
                    _deps.jobs[jid]["errors"] = [str(e)]
                    _deps.jobs[jid]["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    _save_job(jid, _deps.jobs[jid])

        threading.Thread(target=_run, name="lane-rerun-%s" % jid, daemon=True).start()
        self._send_json({"ok": True, "id": jid, "lane": lane, "rerun": True, "n": _n,
                         "src_bytes": _src_bytes, "material": mat,
                         "gate": ({"state": "sampling"} if lane == "codev" else None)})

