"""handlers_jobs/cache.py — 列表视图的三层缓存（健康标记 / 画幅标记 / 标题）（P189 从 handlers_jobs.py 拆出）。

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


def _health_flags(rel):
    """P74：任务列表行的上游健康小标（开闸几处 / 拦下几次）。

    只读 run 目录里那个几百字节的 sidecar；没有文件、读坏了、或者全 0（常态）
    一律返回 {} —— 列表行不该为"全绿"占位置，也不该因为一个坏 json 报错。
    """
    try:
        if not rel:
            return {}
        p = Path(PROJECT_ROOT) / rel / "upstream_health.json"
        if not p.is_file():
            return {}
        d = json.loads(p.read_text(encoding="utf-8", errors="replace"))
        if not isinstance(d, dict):
            return {}
        o = int(d.get("opened_total") or 0)
        s = int(d.get("skipped_total") or 0)
        if not (o or s):
            return {}
        out = {"opened": o, "skipped": s,
               "buckets": int(d.get("buckets_total") or 0)}
        # P76：复查段（闸开时放出去验的那一段）的结局 —— 让列表行能区分
        # 「复查白跑一次」与「复查把闸救回来了」，不用进详情页。
        vp = d.get("video_probe")
        if isinstance(vp, dict) and vp.get("ok") is not None:
            out["probe_ok"] = bool(vp.get("ok"))
            out["probe_seg"] = str(vp.get("seg") or "")[:24]
        return out
    except Exception:
        return {}
def _list_ttl():
    """P76：列表三样磁盘事实的缓存时长（秒），默认 20，`SHUOHAO_LIST_TTL` 可覆盖。

    为什么从 3 秒放到 20 秒：这三样每算一遍是 2 秒出头（381 行），而它们只在 run
    收尾那一刻变一次。3 秒 TTL 意味着"每三次轮询就有一次真算"，20 秒则把那笔钱
    摊薄到十分之一；代价是新跑完的 run 最多晚 20 秒显示「报告」——界面本来就在轮询
    刷新，这个延迟看不出来。要立刻反映磁盘变化，请求带 `?fresh=1` 绕过缓存。
    设 0 或非法值回落 20；要关缓存就把 TTL 设成极小（如 0.01）而不是 0。
    """
    try:
        v = float(os.environ.get("SHUOHAO_LIST_TTL", "") or 0)
    except Exception:
        v = 0.0
    return v if v > 0 else 20.0
_HEALTH_CACHE = {}          # rel -> (ts, flags)。sidecar 一旦写完就不再变，重复 stat 是白花
_HEALTH_TTL = _list_ttl()   # 秒（P76：默认 20，可被 SHUOHAO_LIST_TTL 覆盖）
_HEALTH_MAX = 2000          # 防无限长：超过就整表清空（410 条任务时远不到）
_FLAGS_CACHE = {}           # rel -> (ts, 产出旗标)：报告/看板/预览在不在
_TITLE_CACHE = {}           # rel -> (ts, 小说名)：名字取自产出目录里的稿子，读完不会变
def _cache_clear_all():
    """`?fresh=1` 的旁路：三张表一起清，下一次请求就是全真算。返回清掉的条数。"""
    n = len(_HEALTH_CACHE) + len(_FLAGS_CACHE) + len(_TITLE_CACHE)
    _HEALTH_CACHE.clear()
    _FLAGS_CACHE.clear()
    _TITLE_CACHE.clear()
    return n
def _cache_get(cache, key, ttl, now):
    hit = cache.get(key)
    if hit and now - hit[0] < ttl:
        return True, hit[1]
    return False, None
def _cache_put(cache, key, val, now, cap=_HEALTH_MAX):
    if len(cache) >= cap:
        cache.clear()
    cache[key] = (now, val)
    return val
def _health_flags_cached(rel, now=None):
    """带短 TTL 的 `_health_flags`。

    列表是轮询接口，而 sidecar 是 run 结束后写死的：同一行 3 秒内被问十次，
    答案不会变。缓存把"每行一次 stat"摊成"每 3 秒每行一次"，同时保留"新 run
    3 秒内就能看到小标"的时效。命中缓存时连路径拼接都省掉。
    """
    if not rel:
        return {}
    now = time.time() if now is None else now
    ok, val = _cache_get(_HEALTH_CACHE, rel, _HEALTH_TTL, now)
    if ok:
        return val
    return _cache_put(_HEALTH_CACHE, rel, _health_flags(rel), now)
def _flags_cached(rel, now=None):
    """`_job_output_flags` 的短 TTL 版。这个才是列表接口的大头（实测 381 行 1.4s）。

    它是**磁盘事实**（报告/看板/预览文件在不在），3 秒内重复算纯属浪费；
    刚跑完的 run 最多晚 3 秒显示"报告"，对轮询界面无感。
    """
    if not rel:
        return _job_output_flags(rel)
    now = time.time() if now is None else now
    ok, val = _cache_get(_FLAGS_CACHE, rel, _HEALTH_TTL, now)
    if ok:
        return val
    return _cache_put(_FLAGS_CACHE, rel, _job_output_flags(rel), now)
def _title_cached(rel, now=None):
    """`novel_title_from_output` 的短 TTL 版（实测 381 行 1.9s，比旗标还贵）。

    名字来自产出目录里的稿子/大纲，run 结束就不再变；每次列表都重新读一遍纯属白花。
    """
    now = time.time() if now is None else now
    ok, val = _cache_get(_TITLE_CACHE, rel, _HEALTH_TTL, now)
    if ok:
        return val
    return _cache_put(_TITLE_CACHE, rel, novel_title_from_output(rel), now)
