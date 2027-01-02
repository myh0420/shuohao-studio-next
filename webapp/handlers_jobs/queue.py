"""handlers_jobs/queue.py — 排队先来后到（FIFO 序号与让位判定）（P189 从 handlers_jobs.py 拆出）。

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


_QUEUE_SEQ_MAX = 1 << 30     # 没有序号的（老记录/重启残留）排在所有有序号的后面
_QUEUE_STALE_SEC = 120.0     # 排队任务每秒刷 last_update，2 分钟不刷即视为已死
def _queue_key(job):
    """排队排序键：(序号, 入队时间)。没有序号的用极大值兜底，再按时间。"""
    try:
        _seq = int((job or {}).get("queue_seq") or 0)
    except (TypeError, ValueError):
        _seq = 0
    return (_seq if _seq > 0 else _QUEUE_SEQ_MAX,
            str((job or {}).get("queued_at") or ""))
def _next_queue_seq(jobs_map):
    """下一个排队序号：比内存里所有已有序号都大（重启后仍接在老的后面）。"""
    _mx = 0
    for _j in (jobs_map or {}).values():
        try:
            _s = int((_j or {}).get("queue_seq") or 0)
        except (TypeError, ValueError):
            _s = 0
        if _s > _mx:
            _mx = _s
    return _mx + 1
def _queue_ahead(jobs_map, jid, lane):
    """同支路里排在本任务**前面**的排队任务数（不含自己）。

    心跳停掉（last_update 超过 _QUEUE_STALE_SEC 没刷）或 worker 线程已死的
    排队任务不算数：它们的 _wait_for_slot 已经不在跑了，永远等不到名额，
    真让它们占着队首会把整条支路堵死。
    """
    _me = (jobs_map or {}).get(jid) or {}
    _my = _queue_key(_me)
    _now = time.time()
    _n = 0
    for _jid, _j in (jobs_map or {}).items():
        if _jid == jid:
            continue
        if (_j.get("lane") or "drama") != lane:
            continue
        if _j.get("status") != "queued":
            continue          # 已取消/已转 running 的都不再占位
        _th = _j.get("_thread")
        if _th is not None and not _job_worker_alive(_j):
            continue
        _lu = _j.get("last_update")
        if isinstance(_lu, (int, float)) and (_now - _lu) > _QUEUE_STALE_SEC:
            continue          # 心跳停了 = 没人在等这个名额了
        if _queue_key(_j) < _my:
            _n += 1
    return _n
def _q1(qs, key, default=""):
    """parse_qs 的取值：单值取第一个，取不到用默认值。"""
    try:
        v = (qs or {}).get(key)
        if isinstance(v, list):
            return str(v[0]) if v else default
        return str(v) if v is not None else default
    except Exception:
        return default
