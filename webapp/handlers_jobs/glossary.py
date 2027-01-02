"""handlers_jobs/glossary.py — 口径与人话（支路归属、UA 短名、时间戳、封面缩图预热、codev 头）（P189 从 handlers_jobs.py 拆出）。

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
from . import deps as _deps
from . import facts as _facts
from .cache import (_HEALTH_CACHE, _HEALTH_MAX, _HEALTH_TTL, _FLAGS_CACHE,  # noqa: F401
                    _TITLE_CACHE, _cache_clear_all, _cache_get, _cache_put,
                    _flags_cached, _health_flags, _health_flags_cached, _list_ttl,
                    _title_cached)
from .facts import (_facts_for, _fix_zombie_steps,  # noqa: F401
                    _rel_fingerprints, _resolve_doc_base)


def _tmark(tag, jid=""):
    """LANES_TIMING=1 时把时间点追加进 logs/lane_timing.log（诊断用，不影响业务）。"""
    if os.environ.get("LANES_TIMING") != "1":
        return
    try:
        with open(Path(__file__).resolve().parent.parent / "logs" / "lane_timing.log", "a",
                  encoding="utf-8") as f:
            f.write("%s\t%s\t%s\n" % (time.strftime("%H:%M:%S"), tag, jid))
    except Exception:
        pass
def lane_of(job):
    """任务属于哪个支路。

    P80 起真正的实现在 lane_scope.py（一张表四个工作台共用，口径必须只有一份）。
    这里保留同名函数，是因为 jobs.db 回放脚本、P79 单测、若干历史调用点都按这个名字
    取；它们等价于 `lane_scope.lane_of`，不要再在本文件里加分支。
    """
    return lane_scope.lane_of(job)
def lane_match(job, scope):
    """这一行是否落在给定范围内（转给 lane_scope.match）。"""
    return lane_scope.match(job, scope)
def _ua_tag(handler):
    """客户端指纹：UA 的 sha1 前 6 位。只留指纹，不留原文。

    口径账要能回答"谁在每 2 秒拉一次 415 行"：浏览器轮询、桌面壳探测、
    脚本回放是三拨人。存原文等于在日志里落了设备指纹，没必要；6 位足够
    区分"同一拨 / 不同拨"，撞了也不影响判断。
    """
    try:
        ua = str((getattr(handler, "headers", None) or {}).get("User-Agent", "") or "")
    except Exception:
        ua = ""
    if not ua:
        return ""
    return hashlib.sha1(ua.encode("utf-8", "replace")).hexdigest()[:6]
def _warm_list_views(jobs_map, jobs_dir=None):
    """启动后台预热：把汇总索引里缺的/过期的终态目录补上，然后一次性落盘。

    在镜像对账之后跑（那时候 jobs 才是最终态）。按目录归并：同一 run 目录只算一次，
    目录里还有任务在跑就整体跳过。返回统计；调用方负责打日志。
    """
    t0 = time.time()
    built = skipped = bad = 0
    _jd = jobs_dir or _deps.JOBS_DIR
    idx = list_view.load(_jd)
    dirty = []
    fps = _rel_fingerprints(jobs_map)
    # P168：补写索引会连续读上千个小文件，机械盘上整段都在跟页面请求抢 IO。
    # 每 6 个 run 让一次路（页面安静 1 秒才接着写），别让"替第一次付账"变成"第一次更慢"。
    try:
        from server import warm_checkpoint as _wc
    except Exception:                # noqa: BLE001  单测里可能没有 server
        def _wc(*a, **k):
            return False
    _paused = 0
    for _i, (rel, (fin, busy)) in enumerate(fps.items()):
        try:
            if _wc(_i, 6, 1.0, 0.15, 8.0, "list-view"):
                _paused += 1
            if busy:
                skipped += 1
                continue
            if list_view.get(idx, rel, fin) is not None:
                skipped += 1
                continue
            if _facts._abs_run_dir(rel) is None:
                bad += 1
                continue
            _facts_for(rel, {}, idx=idx, fin=fin, terminal=True, dirty=dirty)
            built += 1
        except Exception:
            bad += 1
    dropped = list_view.prune(idx, set(fps.keys()))
    if dirty or dropped:
        list_view.save(_jd, idx)
    # P170：顺手把两个"装饰字段"的汇总索引备好，以后列表不用问目录。
    # - 探活账：`.alive` 全在 `.jobs` 这一层，一次 scandir 就列完，几毫秒。
    # - 覆盖账：`cover.json` 散在 371 个 run 目录里，只能一个个目录看名字；
    #   这是本函数里唯一"按目录数走"的一段，每 12 个让一次路，别跟页面抢盘。
    _deco = {}
    try:
        _deco["alive_idx"] = alive_index.build_from_dir(_jd)
    except Exception:
        _deco["alive_idx"] = -1
    try:
        _f, _s, _cut = cover_index.backfill(
            _jd, gate=lambda i: _wc(i, 12, 1.0, 0.1, 6.0, "cover-ix"))
        _deco["cover_idx"] = _f
        _deco["cover_skip"] = _s
        _deco["cover_cut"] = bool(_cut)
    except Exception:
        _deco["cover_idx"] = -1
    return {"built": built, "skipped": skipped, "bad": bad,
            "pruned": dropped, "rels": len(fps), "jobs": len(jobs_map),
            "paused_at": _paused,
            "total_ms": round((time.time() - t0) * 1000.0, 1),
            "deco": _deco}
def _ts_job(s):
    """任务开始时刻（字符串）→ epoch 秒；读不出给 None（不要猜 0，会算出负数）。"""
    try:
        return time.mktime(time.strptime(str(s or "").strip(), "%Y-%m-%d %H:%M:%S"))
    except Exception:
        return None
def _codev_head(cfg):
    """代码视频任务卡的标题（P89）。

    codev 没有稿子，`input.txt` 也不会由 C1 写——列表行若无标题就只剩一个 id。
    这里从剪辑表里取标题（取不到就退回"N 镜 · 时长"），**只读一遍 JSON，不校验**：
    标题是给人看的，表对不对由 C1 判，别让这里先动嘴。
    """
    import json as _json
    raw = str((cfg or {}).get("codev_edit") or "")
    if not raw.strip():
        return ""
    try:
        doc = _json.loads(raw)
    except Exception:
        return "代码视频（剪辑表待校验）"
    if not isinstance(doc, dict):
        return "代码视频（剪辑表待校验）"
    title = " ".join(str(doc.get("title") or "").split())
    shots = doc.get("shots") if isinstance(doc.get("shots"), list) else []
    dur = 0.0
    for s in shots:
        try:
            dur += float((s or {}).get("dur") or 0)
        except Exception:
            pass
    tail = "%d 镜 · %.1fs" % (len(shots), dur) if shots else ""
    head = ("代码视频 · " + title) if title else "代码视频"
    return ("%s（%s）" % (head, tail))[:46] if tail else head[:46]
