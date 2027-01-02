"""handlers_jobs/facts.py — 现场事实（目录解析、探活、指纹、僵尸步骤修补）（P189 从 handlers_jobs.py 拆出）。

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
from .cache import (_HEALTH_CACHE, _HEALTH_MAX, _HEALTH_TTL, _FLAGS_CACHE,  # noqa: F401
                    _TITLE_CACHE, _cache_clear_all, _cache_get, _cache_put,
                    _flags_cached, _health_flags, _health_flags_cached, _list_ttl,
                    _title_cached)


def _resolve_doc_base(rel):
    rel = str(rel or "").strip().replace("\\", "/")
    if not rel:
        raise DocError("需要 output_rel", 400)
    if ".." in rel.split("/") or rel.startswith("/"):
        raise DocError("非法路径", 400)
    base = (Path(PROJECT_ROOT) / rel).resolve()
    if not _is_within(base, Path(PROJECT_ROOT)) or not base.is_dir():
        raise DocError("产出目录不存在或越权", 403)
    return rel, base
def _fix_zombie_steps(job, steps):
    """任务已终态时，把 steps 里残留的 running 行降级为 warn（防前端僵尸「正在执行」）。

    2026-12-19 报障 run-1797644660-711a6773：DB 里 status=done、finished_at 09:47:56，
    详情弹窗仍显示「正在执行」。根因是步骤写入方（⑦分镜切镜每轮重切）只 append 一条
    running 行、收尾只写另一条「第N轮」记录，running 原行永不回翻；而前端
    core.js 的 _jobProgressParts() 只要 steps 里存在 running 就显示「正在执行」，
    完全不看 job.status。
    这里只改「对外输出」，不动内存里正在跑的 job，避免与 worker 抢写步骤表。
    """
    if not steps or (job.get("status") or "") == "running":
        return steps
    out = []
    for s in steps:
        if isinstance(s, dict) and s.get("status") == "running":
            s = dict(s)
            s["status"] = "warn"
            s["interrupted"] = True
            _old = s.get("stderr") or ""
            s["stderr"] = (_old + "；" if _old else "") + \
                "任务已结束但该步骤未回传结果（按中断处理）"
        out.append(s)
    return out
def _abs_run_dir(rel):
    """rel → 绝对 run 目录；rel 为空/越界/不存在一律 None（索引绝不写到根目录去）。"""
    if not rel:
        return None
    try:
        p = (Path(PROJECT_ROOT) / rel).resolve()
        if not _is_within(p, PROJECT_ROOT) or not p.is_dir():
            return None
        return p
    except Exception:
        return None
def _facts_live(rel):
    """真算三样磁盘事实（L1 缓存之外的那一次），返回 (flags, title, health)。"""
    return (_flags_cached(rel), _title_cached(rel), _health_flags_cached(rel))
def _facts_for(rel, job, idx=None, fresh=False, fin=None, terminal=None,
               dirty=None):
    """列表行要的三样事实：先查汇总索引，不命中才真算，算完塞回索引。

    P77：L1（内存 TTL）解决轮询，L2（`.jobs/list_index.json` 一份汇总）解决**重启后
    的第一屏** —— L1 重启即空，而索引在磁盘上，第一屏不用再把 412 个 run 真算一遍。

    为什么是"一份汇总"而不是"每个 run 一份"：这台机器上一次小文件 open+read 就要
    2–4 ms，412 个文件读下来 1.5 秒以上，等于没优化（实测 383 命中仍要 1.9 秒）。

    只有终态目录才读/写索引；`fin` 是目录级指纹（`_rel_fingerprints` 汇总）。
    `dirty` 传进来一个 list，写入内存索引时把 1 塞进去，调用方据此决定要不要落盘。
    """
    st = str(job.get("status") or "") if job else ""
    fin = str(fin if fin is not None else (job.get("finished_at") or ""))
    if terminal is None:
        terminal = st in list_view.TERMINAL
    if idx is not None and not fresh and terminal:
        e = list_view.get(idx, rel, fin)
        if e is not None:
            return (e.get("flags") or {}, str(e.get("title") or ""),
                    e.get("health") or {}, "index")
    flags, title, health = _facts_live(rel)
    if idx is not None and terminal and _abs_run_dir(rel) is not None:
        if list_view.put(idx, rel, fin, flags, title, health) and dirty is not None:
            dirty.append(1)
    return flags, title, health, "live"
def _rel_fingerprints(jobs_map):
    """rel → (目录级 finished_at, 是否还有任务在这个目录里跑)。

    索引是"目录的事实"，不是"任务的事实"：一个 run 目录常被主任务 + 重跑 + 子步骤
    共用。所以指纹按目录汇总（取最新 finished_at），并且只要目录里还有任务在跑，
    这行就一律走真算 —— 那个目录正在被写，任何缓存都会说谎。
    """
    out = {}
    for j in jobs_map.values():
        if not j:
            continue
        rel = j.get("output_rel") or ""
        if not rel:
            continue
        fin = str(j.get("finished_at") or "")
        busy = str(j.get("status") or "") not in list_view.TERMINAL
        cur = out.get(rel)
        if cur is None:
            out[rel] = [fin, busy]
        else:
            if fin > cur[0]:
                cur[0] = fin
            if busy:
                cur[1] = True
    return {k: (v[0], v[1]) for k, v in out.items()}
