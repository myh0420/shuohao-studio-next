"""handlers_jobs/mixins_delete.py — 删除族 handler（P189 从 Jobs_Mixin 拆出）。

方法体一字未改，只是搬了家；`self` 的解析靠门面把七个 mixin 组合起来。

⚠ 禁止重跑 scripts/_split_handler_mixin.py：那是一次性迁移脚本，读的是
webapp.bak-handler-split/ 的旧快照基线，重跑会把生成后新增的业务（视频补跑/
单段重出、SystemExit 兜底、产出目录越界防护等）整包覆盖。本文件是 P189 从
handlers_jobs.py 机械拆出的，此后由手工维护；要改直接编辑本文件。
"""
from server import (
    HERE,
    JOBDB,
    MASTER_KEY_ENV,
    NODE,
    PROJECT_ROOT,
    Path,
    SCRIPTS_DIR,
    SKILLS_DIR,
    _PipelineCancelled,
    _PIPELINE_CFG_KEYS,
    _normalize_lane_enum,
    _TLS,
    _char_desc_apply,
    _char_desc_describe,
    _clear_active_procs,
    system_exit_message,
    compute_writeback_impact,
    concatenate_episode_videos,
    _copy_scene_to_frames,
    _dir_job_owner,
    _do_restart,
    _find_char_asset,
    _inherit_run_params,
    _is_within,
    _job_output_flags,
    _job_tree_meta,
    novel_title_from_output,
    _job_worker_alive,
    _load_html_page,
    _log_pipeline_error,
    _make_thumb_dir,
    _new_job_id,
    _regen_char_view,
    _regen_character_tenview,
    _regen_keyframe,
    _regen_keyframes_for_scene,
    _render_run_reports,
    _resolve_parent,
    resolve_output_dir,
    _run_conflicts,
    _scan_thumb_items,
    acquire_run,
    effective_proxy,
    generate_videos_for_board,
    get_fallback_chain,
    get_master_key,
    jobs_lock,
    json,
    list_board_seg_ids,
    load_config,
    plan_missing_video_segs,
    load_models,
    os,
    parse_docx,
    parse_qc_results,
    plan_regen,
    profile_usable,
    re,
    release_run,
    resolve_profile_keys,
    seg_ids_to_eps,
    run_checked,
    run_lane,
    run_pipeline,
    subprocess,
    sys,
    threading,
    time,
    uuid,
)
import doc_editor
from doc_editor import DocError, DocValidationError
import list_view          # P77：run 目录里的列表视图索引（L2）
import lane_scope         # P80：支路口径的唯一入口（缺省口径表 + 取数账）
import hashlib            # P81：口径账里的客户端指纹（只存 UA 哈希前缀，不存原文）
import job_runtime        # P106：帧图探活结果落盘（列表行与详情同源）
import thumbs            # P174：封面按需缩图（同目录落盘复用）
import alive_index        # P170：探活账汇总（491 条里只有 16 条探过，别再逐个问）
import cover_index        # P170：覆盖账汇总（371 个目录里只有 19 个有 cover.json）
from . import deps as _deps       # 可打桩面：jobs / JOBS_DIR / _save_job / _delete_jobs_cascade / _cancel_job_runtime
from . import facts as _facts      # 可打桩面：_facts_live / _abs_run_dir
from .queue import _next_queue_seq, _q1, _queue_ahead, _queue_key  # noqa: F401
from .cache import (_HEALTH_CACHE, _HEALTH_MAX, _HEALTH_TTL, _FLAGS_CACHE,  # noqa: F401
                    _TITLE_CACHE, _cache_clear_all, _cache_get, _cache_put,
                    _flags_cached, _health_flags, _health_flags_cached, _list_ttl,
                    _title_cached)
from .facts import (_facts_for, _fix_zombie_steps,  # noqa: F401
                    _rel_fingerprints, _resolve_doc_base)
from .glossary import (_codev_head, _tmark, _ts_job,  # noqa: F401
                       _ua_tag, lane_match, lane_of)


class JobsDeleteMixin:
    def _h_delete_job(self, ctx):
        m = ctx.m
        jid = m.group(1)
        with jobs_lock:
            job = _deps.jobs.get(jid)
            if not job:
                self._send_json({"error": "任务不存在"}, 404)
                return
            # worker 仍活着就必须走取消分支，不能按「已结束」删掉内存记录：
            # 状态可能已被上一次停止写成 cancelled，但 ⑨ 视频循环仍在跑；
            # 一旦 pop，worker 的 _is_cancelled() 永远读不到取消标记。
            # 此时主记录还在，子任务当然也不连带删。
            if job.get("status") == "running" or _job_worker_alive(job):
                job["status"] = "cancelled"
                job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                # 一次性杀掉该 job 所有在册子进程树（⑨视频/关键帧/报告等），
                # 不再只 terminate 单个 _proc —— 那正是停止后视频继续生成的原因。
                _deps._cancel_job_runtime(jid, job, source="用户点「停止」")
                _deps._save_job(jid, job)
                self._send_json({"ok": True, "id": jid, "action": "cancelled",
                                 "deleted": 0, "cascade": 0, "cancelled": 1})
                return
            # 主任务连同整棵子任务树一起删除；运行中后代由 cascade 安全地改为停止。
            res = _deps._delete_jobs_cascade([jid])
            self._send_json({"ok": True, "id": jid, "action": "deleted",
                             "deleted": res["deleted"], "cascade": res["cascade"],
                             "cancelled": res["cancelled"], "promoted": res["promoted"]})
        return
    def _h_delete_jobs(self, ctx):
        body, data = ctx.body, ctx.data
        # 批量删除 / 清空：删除主任务时连带删除它的整棵分步/续跑子树。
        # 运行中任务保留「停止而非删除」的既有语义（原因见 _delete_jobs_cascade）。
        body = data if isinstance(data, dict) else {}
        ids = body.get("ids") or []
        clear_all = bool(body.get("clear_all", False))
        # P79：清空要认支路。用户在「剧情短剧」页点清空，不能把口播/拆片那一堆
        # 已完成记录一起带走 —— 那是另一个工作台的东西，删了没法从界面找回来。
        clear_lane = str(body.get("lane") or "").strip().lower() if clear_all else ""
        with jobs_lock:
            res = _deps._delete_jobs_cascade(ids, clear_all=clear_all,
                                       clear_lane=clear_lane)
        self._send_json({"ok": True, "deleted": res["deleted"],
                         "cascade": res["cascade"], "cancelled": res["cancelled"],
                         "skipped_running": res["skipped_running"],
                         "promoted": res["promoted"]})
        return
    def _h_delete_regen_episode(self, ctx):
        data = ctx.data
        # ── 单集重跑：用当前 staging.json 重切该集分镜 + 只重出该集视频（不碰 ①–⑤）──
        return self._handle_regen_episode(data)
    def _h_post_regen_episode(self, ctx):
        data = ctx.data
        return self._handle_regen_episode(data)
