"""handlers_jobs.py — Handler 拆分 mixin（生成于 2026-11-22，此后持续手工演进）。

⚠ 禁止重跑 scripts/_split_handler_mixin.py：那是一次性迁移脚本，读的是
webapp.bak-handler-split/ 的旧快照基线，重跑会把生成后新增的业务（视频补跑/
单段重出、SystemExit 兜底、产出目录越界防护等）整包覆盖。要改直接编辑本文件；
在 server.py 新增顶层函数时，记得同步加入下面的 from server import 列表。

依赖: from server import (零副作用, P6 已处理)。
"""
from server import (
    HERE,
    JOBDB,
    JOBS_DIR,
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
    _cancel_job_runtime,
    _char_desc_apply,
    _char_desc_describe,
    _clear_active_procs,
    system_exit_message,
    compute_writeback_impact,
    concatenate_episode_videos,
    _copy_scene_to_frames,
    _delete_jobs_cascade,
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
    _save_job,
    _scan_thumb_items,
    acquire_run,
    effective_proxy,
    generate_videos_for_board,
    get_fallback_chain,
    get_master_key,
    jobs,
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


# ── 排队先来后到（P7.1）──────────────────────────────────────────────────
# P7 的排队是"谁先醒谁拿名额"：三条任务每秒醒一次抢同一把锁，后提交的
# 先拿到名额也完全可能（实测就出现过）。批量出片时用户按顺序提交，出来的
# 顺序却乱掉，很难理解。这里给每个排队任务一个提交时定下的序号，只有
# "同支路里排在自己前面的人都已经让出名额"才准进 —— 即 FIFO。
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


def _warm_list_views(jobs_map, jobs_dir=None):
    """启动后台预热：把汇总索引里缺的/过期的终态目录补上，然后一次性落盘。

    在镜像对账之后跑（那时候 jobs 才是最终态）。按目录归并：同一 run 目录只算一次，
    目录里还有任务在跑就整体跳过。返回统计；调用方负责打日志。
    """
    t0 = time.time()
    built = skipped = bad = 0
    _jd = jobs_dir or JOBS_DIR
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
            if _abs_run_dir(rel) is None:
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


class Jobs_Mixin:
    """Jobs_Mixin handler 方法集(多继承到 server.Handler)"""

    def _h_delete_job(self, ctx):
        m = ctx.m
        jid = m.group(1)
        with jobs_lock:
            job = jobs.get(jid)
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
                _cancel_job_runtime(jid, job, source="用户点「停止」")
                _save_job(jid, job)
                self._send_json({"ok": True, "id": jid, "action": "cancelled",
                                 "deleted": 0, "cascade": 0, "cancelled": 1})
                return
            # 主任务连同整棵子任务树一起删除；运行中后代由 cascade 安全地改为停止。
            res = _delete_jobs_cascade([jid])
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
            res = _delete_jobs_cascade(ids, clear_all=clear_all,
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

    def _h_get_char_description(self, ctx):
        """── 角色可编辑描述（GET）：供「重出时改描述」弹窗预填 ──"""
        from urllib.parse import unquote
        m = ctx.m
        # 角色名含中文，前端用 encodeURIComponent 编码进 URL path，必须解码后才能匹配 asset.json。
        jid, role = unquote(m.group(1)), unquote(m.group(2))
        with jobs_lock:
            job = jobs.get(jid)
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        out_dir = job.get("output_dir") or (
            str(PROJECT_ROOT / job["output_rel"]) if job.get("output_rel") else "")
        asset_path = _find_char_asset(Path(out_dir), role)
        if not asset_path:
            self._send_json({"error": "找不到角色「%s」的 asset.json" % role}, 404)
            return
        try:
            from char_desc import load_asset
            asset = load_asset(str(asset_path))
            text = _char_desc_describe(asset)
        except Exception as e:
            self._send_json({"error": "读取角色描述失败: %s" % e}, 500)
            return
        self._send_json({"role": role, "description": text,
                         "hint": "修改【】后的英文描述（出图只认英文）；改完点重出即生效。"})
        return

    def _h_get_job(self, ctx):
        m = ctx.m
        jid = m.group(1)
        with jobs_lock:
            job = jobs.get(jid)
            if not job:
                parent = None
                children = []
                sibling_count = 0
            else:
                pid = job.get("parent_id") or ""
                p = jobs.get(pid)
                parent = ({"id": pid, "status": p.get("status", ""),
                           "started_at": p.get("started_at", ""),
                           "run_kind": _job_tree_meta(p)["run_kind"]} if p else None)
                # 详情要能看到「整棵子树」，不是只看直接一层：分步/续跑任务可能又挂了新的
                # 分步/续跑。BFS 保证父在子前、按开始时间升序；seen 防脏数据成环，depth 供前端缩进。
                children = []
                seen = {jid}
                queue = [(jid, 0)]
                all_items = sorted(jobs.items(),
                                   key=lambda it: str(it[1].get("started_at") or ""))
                while queue:
                    cur_pid, depth = queue.pop(0)
                    if depth >= 8:      # 防御性上限，异常深链不拖慢接口
                        continue
                    for cid, c in all_items:
                        if c.get("parent_id") != cur_pid or cid in seen:
                            continue
                        seen.add(cid)
                        meta = _job_tree_meta(c)
                        children.append({
                            "id": cid, "status": c.get("status", ""),
                            "started_at": c.get("started_at", ""),
                            "run_kind": meta["run_kind"],
                            "stage_plan": meta["stage_plan"],
                            "parent_id": cur_pid, "depth": depth + 1,
                        })
                        queue.append((cid, depth + 1))
                sibling_count = sum(1 for cid, c in jobs.items()
                                    if cid != jid and (c.get("parent_id") or "") == pid)
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        # 剔除运行时内部字段：_thread 是 Thread 对象（看门狗判断线程存活用），
        # _cancel 是停止标记，均不落盘也不能序列化给前端，否则 GET /api/job 直接 500。
        pub = {k: v for k, v in job.items() if not k.startswith("_")}
        # 终态任务不许残留 running 步骤，否则前端会把它渲染成「正在执行」（见 _fix_zombie_steps）。
        pub["steps"] = _fix_zombie_steps(job, pub.get("steps") or [])
        # P60：心跳里的 idle/stall 是"距今多久"，只能在读的这一刻算（写入时恒为 0）。
        # 不做这一步，一个真卡死 3 分钟的步骤会永远显示"1 秒前有动静"。
        try:
            from lanes import heartbeat as _hbk
            _hbk.refresh(pub["steps"])
            # P61：把这一跑的台账读成"每步一条缩略曲线"，附在 steps 上。
            # 只读一次（≤512KB），每步最多 24 个点——详情页画 sparkline 用。
            _out_dir = job.get("output_dir") or (
                str(PROJECT_ROOT / job["output_rel"]) if job.get("output_rel") else "")
            _series = _hbk.read_series(_out_dir) if _out_dir else {}
            # P65：每个子步骤"一共多久 / 几拍 / 空洞几秒"。步骤行上带时长之后，
            # 一条 warn 才说得清是"出过小问题"还是"白等了 265 秒"。
            _spans = _hbk.read_step_spans(_out_dir) if _out_dir else {}
            for _s in pub["steps"]:
                if isinstance(_s, dict):
                    _s["beat_series"] = _series.get(_s.get("name") or "") or None
                    _d = _spans.get(_s.get("name") or "") or {}
                    if _d.get("span") is not None:
                        _s["beat_span"] = _d["span"]
                        _s["beat_beats"] = _d.get("beats") or 0
                        if _d.get("hole"):
                            _s["beat_hole"] = max(float(_s.get("beat_hole") or 0),
                                                  float(_d["hole"]))
            # P64：每"大步"（PIPELINE 里的 Step）的真实耗时，由主线程在 Step 边界写。
            # 它与步骤级曲线互补：曲线回答"这一步还在动吗"，这里回答"这一步一共多久"。
            _stages = _hbk.read_stages(_out_dir) if _out_dir else {}
            pub["stage_spans"] = sorted(
                [v for v in _stages.values() if v.get("span") is not None],
                key=lambda d: -float(d.get("span") or 0))
        except Exception:
            pass
        # 前端详情弹窗/向导统一读 job.output，而磁盘只存 output_rel；
        # 以前没补这个别名，详情里的「产出目录」显示 —、报告/合集按钮整块不渲染。
        pub["output"] = pub.get("output") or pub.get("output_rel") or ""
        pub.update(_job_output_flags(pub["output"]))
        pub.update(_job_tree_meta(job))
        # 「制作参数」真值：产物 > run 快照 > 任务记录 > 默认值（见 run_params）。
        # 前端据此显示来源标签，不再拿 job.config 里的全局默认值冒充用户设置。
        try:
            import run_params as _run_params
            _out_dir = job.get("output_dir") or (
                str(PROJECT_ROOT / job["output_rel"]) if job.get("output_rel") else "")
            pub["params"] = _run_params.effective(_out_dir, job.get("config"))
        except Exception as _e:
            pub["params"] = {"fields": [], "warnings": ["参数解析失败: %s" % _e],
                             "has_artifacts": False}
        pub["parent"] = parent
        pub["children"] = children
        pub["sibling_count"] = sibling_count
        # P71 上游健康表：先读本 run 目录的 sidecar（那是"这一跑当时"的账），
        # 没有就回落到当前进程的实时快照（在跑的任务本来就没落盘）。
        try:
            import upstream_health as _uh
            _out_dir2 = job.get("output_dir") or (
                str(PROJECT_ROOT / job["output_rel"]) if job.get("output_rel") else "")
            _health = _uh.read_upstream_health(_out_dir2) if _out_dir2 else None
            if not _health:
                _health = _uh.collect_health()
                _health["source"] = "live"
            _health["line"] = _uh.one_line(_health)
            pub["upstream"] = _health
        except Exception:
            pub["upstream"] = None
        # P132 补：codev 这条片子自己的出片数（体积 / 成本桶 / 与上一次的 SSIM）。
        # 页面原来读 job.metrics，可 /api/job/<id> 从来没透出过这个字段——单测只验了
        # 模板里写了那一行，真机上永远退到全局基线，等于白做。这里把
        # output/codev_report.json 里的 metrics 摘要挂上来，那一行才有真数。
        try:
            _cd = job.get("output_dir") or (
                str(PROJECT_ROOT / job["output_rel"]) if job.get("output_rel") else "")
            _cm = None
            _rp = Path(_cd) / "codev_report.json" if _cd else None
            if _rp is not None and _rp.is_file():
                _doc = json.loads(_rp.read_text(encoding="utf-8"))
                _m = _doc.get("metrics") if isinstance(_doc, dict) else None
                if isinstance(_m, dict):
                    _cm = _m
            pub["codev_metrics"] = _cm
        except Exception:
            pub["codev_metrics"] = None
        self._send_json(pub)
        return

    def _h_get_job_characters(self, ctx):
        """── 角色十视图画廊（GET）：cast/<角色>/default/ten-view*.png ──"""
        m = ctx.m
        jid = m.group(1)
        with jobs_lock:
            job = jobs.get(jid)
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        out_dir = job.get("output_dir") or (
            str(PROJECT_ROOT / job["output_rel"]) if job.get("output_rel") else "")
        from urllib.parse import quote
        items = []
        cast_root = Path(out_dir) / "cast"
        if cast_root.is_dir():
            for role_dir in sorted(cast_root.iterdir()):
                if not role_dir.is_dir():
                    continue
                default_dir = role_dir / "default"
                if not default_dir.is_dir():
                    continue
                tv = None
                for cand in sorted(default_dir.glob("ten-view.v*.png")):
                    tv = cand
                if not tv:
                    continue
                rel_full = os.path.relpath(tv, PROJECT_ROOT).replace("\\", "/")
                thumb = tv.with_name(tv.stem + "_thumb.webp")
                if not thumb.exists():
                    _make_thumb_dir(str(out_dir), os.path.join("cast", role_dir.name, "default"), 0)
                items.append({
                    "kind": "character",
                    "name": role_dir.name,
                    "regenId": role_dir.name,
                    "thumb": ("/api/output/" + quote(os.path.relpath(thumb, PROJECT_ROOT).replace("\\", "/"))
                              if thumb.exists() else "/api/output/" + quote(rel_full)),
                    "full": "/api/output/" + quote(rel_full),
                    "hasTenView": True,
                })
        self._send_json({"items": items, "has_characters": bool(items)})
        return

    def _h_get_job_keyframes(self, ctx):
        m = ctx.m
        # ── 关键帧相册（GET）：扫描 frames 目录返回缩略图/原图路径（供前端快速画廊）──
        jid = m.group(1)
        with jobs_lock:
            job = jobs.get(jid)
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        out_dir = job.get("output_dir") or (
            str(PROJECT_ROOT / job["output_rel"]) if job.get("output_rel") else "")
        frames = os.path.join(out_dir, "frames")
        items = []
        if os.path.isdir(frames):
            from urllib.parse import quote
            for ep_dir in sorted(os.listdir(frames)):
                ed = os.path.join(frames, ep_dir)
                if not os.path.isdir(ed):
                    continue
                for fn in sorted(os.listdir(ed)):
                    if fn.endswith("_thumb.webp"):
                        base = fn[:-len("_thumb.webp")]
                        full = os.path.join(ed, base + ".png")
                        if not os.path.exists(full):
                            continue
                        rel_thumb = os.path.relpath(os.path.join(ed, fn), PROJECT_ROOT).replace("\\", "/")
                        rel_full = os.path.relpath(full, PROJECT_ROOT).replace("\\", "/")
                        items.append({
                            "ep": ep_dir, "name": base,
                            # 镜头 id：E01-02-c3 → E01-02:3（单项重出用）
                            "regenId": ("%s:%s" % (base.rsplit("-c", 1)[0], base.rsplit("-c", 1)[1])
                                        if "-c" in base else ""),
                            "thumb": "/api/output/" + quote(rel_thumb),
                            "full": "/api/output/" + quote(rel_full),
                        })
        self._send_json({"items": items, "has_frames": os.path.isdir(frames)})
        return

    def _h_get_job_videos(self, ctx):
        """视频画廊（GET）：列出 board 全部段 + 是否已出片（frames/<seg>.mp4）。
        前端据此画「🎞 视频画廊」，每段带「↻ 重出」按钮；也供「只补缺失」预判。
        """
        jid = ctx.m.group(1)
        with jobs_lock:
            job = jobs.get(jid)
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        out_dir = job.get("output_dir") or (
            str(PROJECT_ROOT / job["output_rel"]) if job.get("output_rel") else "")
        board_file = os.path.join(out_dir, "storyboard", "board.json")
        frames_dir = os.path.join(out_dir, "frames")
        seg_ids = list_board_seg_ids(board_file)
        try:
            out_rel = str(Path(out_dir).relative_to(PROJECT_ROOT)).replace("\\", "/")
        except ValueError:
            out_rel = out_dir.replace("\\", "/")
        from urllib.parse import quote
        items = []
        for sid in seg_ids:
            mp4 = os.path.join(frames_dir, sid + ".mp4")
            try:
                size = os.path.getsize(mp4) if os.path.isfile(mp4) else 0
            except OSError:
                size = 0
            items.append({
                "id": sid, "ep": sid.split("-")[0],
                "done": size > 0, "size": size,
                "href": "/api/output/" + "/".join(quote(x) for x in out_rel.split("/"))
                        + "/frames/" + quote(sid + ".mp4"),
            })
        done_n = sum(1 for it in items if it["done"])
        self._send_json({"items": items, "total": len(items),
                         "done": done_n, "missing": len(items) - done_n,
                         "has_board": os.path.isfile(board_file)})
        return

    def _h_get_job_log(self, ctx):
        """任务实时日志（增量读取）。

        ?offset=<字节游标>&max=<本次最多返回字节>
        返回 {text, offset, next_offset, size, eof, exists, status}。
        按「完整行」切分：从 offset 读到末尾（或 max 上限），只返回到最后一个
        \n，next_offset 落在行尾，避免多字节 UTF-8 被游标拦腰截断。
        """
        m, qs = ctx.m, ctx.qs
        jid = m.group(1)
        with jobs_lock:
            job = jobs.get(jid)
            status = job.get("status", "") if job else ""
            out_dir = (job.get("output_dir") or "") if job else ""
            if job and not out_dir and job.get("output_rel"):
                out_dir = str(PROJECT_ROOT / job["output_rel"])
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        try:
            offset = max(0, int((qs.get("offset") or ["0"])[0]))
        except Exception:
            offset = 0
        try:
            max_bytes = int((qs.get("max") or ["131072"])[0])
        except Exception:
            max_bytes = 131072
        max_bytes = max(4096, min(524288, max_bytes))

        log_path = os.path.join(out_dir, "run.log") if out_dir else ""
        base = {"offset": offset, "next_offset": offset, "size": 0,
                "eof": True, "exists": False, "status": status, "text": ""}
        if not log_path or not os.path.isfile(log_path):
            self._send_json(base)
            return
        try:
            size = os.path.getsize(log_path)
            base["size"] = size
            base["exists"] = True
            # 任务重启会清空重写日志，游标超过文件长度时从头来
            if offset >= size:
                base["next_offset"] = size
                base["eof"] = True
                self._send_json(base)
                return
            with open(log_path, "rb") as f:
                f.seek(offset)
                chunk = f.read(max_bytes)
            # 只截到最后一个完整换行：多字节字符不会被游标切开
            nl = chunk.rfind(b"\n")
            if nl < 0 and len(chunk) >= max_bytes:
                # 单行超过本次上限（如整段 JSON 一次打印）：整段尾读再找换行，
                # 否则游标会永远卡住。仅这种罕见情形读全量。
                with open(log_path, "rb") as f:
                    f.seek(offset)
                    chunk = f.read()
                nl = chunk.rfind(b"\n")
            if nl < 0:
                # 这一批还没有完整的行（超长行刚写到一半），等下次再取
                base["next_offset"] = offset
                base["eof"] = (offset + len(chunk)) >= size
                self._send_json(base)
                return
            text = chunk[:nl + 1].decode("utf-8", errors="replace")
            consumed = nl + 1
            base["text"] = text
            base["next_offset"] = offset + consumed
            base["eof"] = (offset + len(chunk)) >= size
        except Exception as e:
            base["error"] = str(e)[:200]
        self._send_json(base)
        return

    def _h_get_job_props(self, ctx):
        m = ctx.m
        # ── 道具相册（GET）：scene-props 下缩略图 ──
        jid = m.group(1)
        with jobs_lock:
            job = jobs.get(jid)
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        out_dir = job.get("output_dir") or (
            str(PROJECT_ROOT / job["output_rel"]) if job.get("output_rel") else "")
        items = _scan_thumb_items(out_dir, "scene-props", "prop")
        self._send_json({"items": items, "has_props": os.path.isdir(os.path.join(out_dir, "scene-props"))})
        return

    def _h_get_job_scenes(self, ctx):
        m = ctx.m
        # ── 场景相册（GET）：frames/scenes 下缩略图 ──
        jid = m.group(1)
        with jobs_lock:
            job = jobs.get(jid)
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        out_dir = job.get("output_dir") or (
            str(PROJECT_ROOT / job["output_rel"]) if job.get("output_rel") else "")
        items = _scan_thumb_items(out_dir, "frames/scenes", "scene")
        self._send_json({"items": items, "has_scenes": os.path.isdir(os.path.join(out_dir, "frames/scenes"))})
        return

    def _h_get_jobs(self, ctx):
        _t_jobs = time.time()
        qs = ctx.qs
        # P79：主站（剧情短剧）只看 drama —— 任务队列是公用的，但流水线完全不同。
        # 以前这里不分，414 行里 373 行是口播/拆片/轻剪，主线任务被挤到看不见，
        # 列表上的「报告/看板/⑩」按钮对支路任务全是灰的，看起来像"坏了"。
        # P80：口径不再在这里现写，统一问 lane_scope，并且必须报出入口名（jobs.list）。
        # 缺省仍是 all：/api/jobs 是公用接口，桌面壳与脚本不该被改口径。
        _lane_scope = lane_scope.scope_for("jobs.list", (qs.get("lane", [""])[0]))
        _lane_all = _lane_scope == lane_scope.SCOPE_ALL
        with_steps = (qs.get("with_steps", ["0"])[0] or "0") not in ("0", "", "false")
        # durs=1：给每条任务的步骤补上台账时长（beat_span/beat_beats/beat_hole）。
        # 六步向导的 12 个节点要靠它显示"这一步多久"，否则只有绿点、看不出谁最贵。
        durs = (qs.get("durs", ["0"])[0] or "0") not in ("0", "", "false")

        def _cover_of(rel):
            """列表行那六个字「覆盖 465 · 继承 180」（P109）。

            详情页的累计账要扫当前账 + 几十份归档账，列表不能那么干；所以由详情那次
            计算顺手落一份 `cover.json`（span / rendered_span / copied_span / rounds），
            列表只读这一个小文件。文件不在（还没出片 / 老目录）就返回 None，不挂标记——
            不拿"没算"伪装成"全覆盖"。

            P170：改读 `.jobs/cover_index.json` 那一份汇总。以前这里是 `每条 is_file 一次`，
            而 371 个目录里只有 19 个真有这份文件（命中率 5%）—— 冷目录项下 371 次 stat
            实测 13.7 秒，就为了 19 行的六个字。这正是那两次"偶发 11 秒 / 28 秒"的来源。
            """
            try:
                return cover_index.get(rel)
            except Exception:
                return None

        # P76：fresh=1 绕过列表三样缓存的 TTL。刚跑完任务、刚删了产出目录这类
        # "我要立刻看到磁盘真况"的时刻用它；不传就走缓存（轮询的常态）。
        # P77：fresh=1 现在同时无视 L2 索引（并顺手把索引重写一遍），否则
        # "删了产出目录但索引还说有报告"这种脏读就永远修不掉。
        _fresh_idx = bool((qs.get("fresh", ["0"])[0] or "0") not in ("0", "", "false"))
        if _fresh_idx:
            _cache_clear_all()
        # P170：本轮问了几次探活账、命中几次（诊断要能说"问 226 次、命中 16"）。
        _n_alive = _n_alive_hit = 0
        _n_cover = _n_cover_hit = 0
        # P170：两份装饰账**各读一次**，循环里只查内存里的那份。
        # 逐行现读的代价实测过：491 行 alive 1546 ms、cover 868 ms —— 全花在
        # 每行 stat 一次"这个索引文件变了没"，而它一次请求之内根本不会变。
        # 拿不到就当空账（这行的标记先不挂），绝不让读索引失败拖垮整个列表。
        try:
            _alive_idx = alive_index._ensure()
        except Exception:
            _alive_idx = {"v": 1, "entries": {}}
        try:
            _cover_idx = cover_index.load()
        except Exception:
            _cover_idx = {"v": 1, "entries": {}}
        # P170：锁内构建这一段（进锁到出锁）单独立一个读数 —— 否则"总 1.3 秒、
        # 逐行取事实 1 毫秒"，多出来的那一秒只能靠猜是在哪一段。
        _t_build = time.time()
        with jobs_lock:
            child_count = {}
            for j in jobs.values():
                pid = j.get("parent_id") or ""
                if pid:
                    child_count[pid] = child_count.get(pid, 0) + 1
            # 锁内只做引用拷贝（浅拷贝列表，元素还是同一个 dict）：锁外读
            # status/finished_at 时不会再被 worker 改到一半，也不需要拿锁。
            _jobs_by_id = {jid: dict(j) for jid, j in jobs.items()}
            result = []
            for jid, j in jobs.items():
                rel = j.get("output_rel", "")
                # 支路口径：`(lane or 'drama')` —— null 是历史行（支路字段是后加的），
                # 它们本来就是剧情短剧，不能因为字段空就当"其它支路"藏起来。
                if not _lane_all and not lane_scope.match(j, _lane_scope):
                    continue
                # P170：一条任务只问一次探活账（以前问两次，第二次读的是同一个文件）。
                _fd, _fdn, _ = alive_index.ok(jid, idx=_alive_idx)
                _n_alive += 1
                if _fd is not None:
                    _n_alive_hit += 1
                item = {
                    "id": jid,
                    "status": j["status"],
                    "output": rel,
                    "started_at": j.get("started_at", ""),
                    "finished_at": j.get("finished_at", ""),
                    "child_count": child_count.get(jid, 0),
                    "lane": lane_scope.lane_of(j),
                    # P106：帧图探活过了没有（None = 没探过，不挂标记）。
                    # 落盘在 `.jobs/<jid>.alive`，所以刷新页面、重启服务都还是同一句话。
                    # P170：以前这两行各开一次**同一个** `.alive`，491 条就是 862 次
                    # "问一下在不在"（实测冷 5.0 秒，命中率 3%）。现在一次查表出两个字段。
                    "frames_dead": _fd,
                    # 有几个点打不开：部分死的时候列表行要说"2 个"，不能只说"打不开"。
                    "frames_dead_n": _fdn,
                    # P109：覆盖/继承两个数进列表行——不点开详情也看得出"这条片子整段被真算过多少"。
                    # P170：这一项挪到锁外（见下），拿全局锁读盘会卡住所有 worker 落库。
                    "cover": None,
                }
                item.update(_job_tree_meta(j))
                if with_steps:
                    _st = [{"name": s.get("name", ""), "status": s.get("status", "")}
                           for s in _fix_zombie_steps(j, j.get("steps") or [])]
                    item["steps"] = _st
                    # P65：向导要"每个节点多久"，而读台账必须在锁外做（400KB 的一跑
                    # 台账读一次几毫秒，但拿全局锁读就会卡住所有 worker 的进度落库）。
                    if durs:
                        item["_out_dir"] = j.get("output_dir") or ""
                result.append(item)
        # 磁盘 stat 移到锁外：任务多/磁盘慢时，_job_output_flags 会占住全局锁，
        # 阻塞所有 worker 的进度落库，还会拖慢 Electron 的健康检查。
        # P170：锁内构建这一段（进锁到出锁）单独立一个读数，否则"总 1.3 秒、
        # 逐行取事实 1 毫秒"，多出来的一秒只能靠猜是在哪儿。
        _build_ms = (time.time() - _t_build) * 1000.0
        _rel_fp = _rel_fingerprints(_jobs_by_id)
        # P77：整份索引只读一次。命中就省掉这一行的所有 stat 与读稿子；
        # 没命中的行照旧真算，算完塞回内存，请求末尾统一写回一次。
        # P79：fresh=1 不再"从空索引开始重建"。原来那样做，配合支路过滤就会出现
        # 「只 fresh 了剧情短剧 → 索引里被重建成只剩这 39 行」的坑：其它支路 300 多个
        # 目录的条目被整批丢掉，下一次切「全部支路」全部真算（并且看起来像索引坏了）。
        # 现在的做法是：照常载入旧索引，只是本次返回的每一行都强制真算（fresh=True
        # 往下传给 _facts_for），再把算出来的值盖回去；末尾按**全部任务**的 rel 剪枝，
        # 真正被删掉的目录依然会被清掉，语义不缩水。
        _idx = list_view.load(JOBS_DIR)
        _t_compute = time.time()
        _dirty = []
        for item in result:
            _rel = item.get("output", "")
            # P75：这三样（产出旗标 / 小说名 / 健康小标）都是"run 结束后就不变"的磁盘事实，
            # 而列表是轮询接口 —— 每个都走 3 秒 TTL，命中时省掉 stat 和读稿子。
            # P77：L1 之外再加 L2（`.jobs/list_index.json`）。L1 在进程重启后是空的，
            # 而那正是"打开界面第一屏"要付 2 秒的时刻；L2 在磁盘上，重启后仍在。
            _job = _jobs_by_id.get(item["id"]) or {}
            _fin, _busy = _rel_fp.get(_rel, ("", False))
            _fl, _ti, _hf, _src = _facts_for(
                _rel, _job, idx=_idx, fresh=(_fresh_idx or _busy), fin=_fin,
                terminal=(not _busy), dirty=_dirty)
            item.update(_fl)
            item["novel_title"] = _ti
            item["_view_src"] = _src
            # P74：列表行的上游健康小标。只 stat + 读一个几百字节的 sidecar，
            # 没有就什么都不加 —— 详情页那张大表不搬到列表上（那是 400 行 × 一个文件）。
            if _hf:
                item["health"] = _hf
            # P170：「覆盖 465 · 继承 180」挪到锁外，并且改读一份汇总索引 ——
            # 以前每条 is_file 一次，371 个目录里只有 19 个有这份文件（命中率 5%），
            # 冷目录项下白付 13.7 秒。索引里没有就是"还没算过"，不下结论。
            _n_cover += 1
            try:
                _cv = cover_index.get(_rel, idx=_cover_idx)
            except Exception:
                _cv = None
            if _cv:
                _n_cover_hit += 1
            item["cover"] = _cv
            _od = item.pop("_out_dir", "")
            if durs and _od and item.get("steps"):
                try:
                    from lanes import heartbeat as _hbk2
                    _sp = _hbk2.read_step_spans(_od)
                    for _s in item["steps"]:
                        _d = _sp.get(_s.get("name") or "") or {}
                        if _d.get("span") is not None:
                            _s["beat_span"] = _d["span"]
                            _s["beat_beats"] = _d.get("beats") or 0
                            if _d.get("hole"):
                                _s["beat_hole"] = _d["hole"]
                except Exception:
                    pass
        result.sort(key=lambda x: x["started_at"], reverse=True)
        # P78：`?fresh=1` 那 3.8 秒是两笔钱 —— "全量真算" 与 "写回 138KB 索引"。
        # 以前只有一个 X-Jobs-Ms，想优化它只能靠猜是哪一半。现在分开报：
        # X-List-Compute-Ms 是逐行取事实的时间，X-List-Write-Ms 是 prune+save 的时间。
        _compute_ms = (time.time() - _t_compute) * 1000.0
        _t_write = time.time()
        _write_ok = None
        # 索引有变化就写回一次（原子替换）。失败不影响本次响应。
        if _dirty or _fresh_idx:
            try:
                if _fresh_idx and _idx is not None:
                    # P79：剪枝必须用**全部任务**的目录集合。按过滤后的 result 剪，
                    # 一切到「只看剧情短剧」，其它支路的索引条目就被整批清掉，
                    # 下次切回全部要重算 300 多个目录（而且看起来像索引坏了）。
                    _keep_rels = {(j.get("output_rel") or "") for j in jobs.values()}
                    list_view.prune(_idx, _keep_rels)
                    # P170：两个新索引跟着同一份集合剪（任务/目录删了，账也要走）。
                    try:
                        cover_index.prune(_keep_rels)
                        alive_index.prune(set(jobs.keys()))
                    except Exception:
                        pass
                _write_ok = list_view.save(JOBS_DIR, _idx)
            except Exception:
                _write_ok = False
        _write_ms = (time.time() - _t_write) * 1000.0
        # P80：把这次取数的口径记进滚动账 `.jobs/list_scope.jsonl`。记的是
        # **全表**的支路分布（by_lane）与本次返回行数，这样"列表怎么突然少了"
        # 能立刻分出两种原因：scope 换了（账里的 scope 变了、by_lane 没变），
        # 还是数据变了（by_lane 跟着变）。
        lane_scope.journal(JOBS_DIR, "jobs.list", _lane_scope, len(result),
                           ms=(time.time() - _t_jobs) * 1000.0,
                           extra={"all": len(_jobs_by_id),
                                  "ua": _ua_tag(self),
                                  "by_lane": lane_scope.count_by_lane(_jobs_by_id)})
        _log_lines, _log_cap = lane_scope.journal_state(JOBS_DIR)
        self._send_json(result, headers={
            "X-Jobs-Ms": "%.0f" % ((time.time() - _t_jobs) * 1000.0),
            "X-List-Idx": "%d/%d" % (len(_dirty), len(result)),
            "X-List-Build-Ms": "%.0f" % _build_ms,
            "X-List-Compute-Ms": "%.0f" % _compute_ms,
            "X-List-Write-Ms": "%.0f" % _write_ms,
            "X-List-Write-OK": ("1" if _write_ok else "0") if _write_ok is not None else "-",
            # P170：装饰字段的命中率 —— "问 N 次、真有几条"。命中率个位数时，
            # 这一行就是"为什么以前每次列表都要一秒多"的直接答案。
            "X-List-Decor": "alive %d/%d, cover %d/%d" % (
                _n_alive_hit, _n_alive, _n_cover_hit, _n_cover),
            "X-Jobs-Lane": _lane_scope,
            "X-Jobs-Scope-Log": "%d/%d" % (_log_lines, _log_cap)})
        return

    def _h_get_jobs_scope_log(self, ctx):
        """GET /api/jobs/scope-log?n=20 —— 最近若干次取数的口径账（P80）。

        为什么要有这个读口：账写在 `.jobs/list_scope.jsonl` 里，界面上只显示
        「最近一次 + 账行数」；要看"是不是有人把 scope 改回全量了"，得能看到
        连续几行。只读，不触发任何计算。
        """
        try:
            n = int((ctx.qs.get("n", ["20"])[0] or "20"))
        except Exception:
            n = 20
        n = max(1, min(n, 200))
        lines, cap = lane_scope.journal_state(JOBS_DIR)
        self._send_json({
            "items": lane_scope.read_journal(JOBS_DIR, n),
            "lines": lines,
            "cap": cap,
            "name": lane_scope.JOURNAL_NAME,
            "endpoints": dict(lane_scope.ENDPOINTS),
        })
        return

    def _h_get_jobs_archived(self, ctx):
        pass  # no ctx fields used
        rows = JOBDB.list_jobs()
        self._send_json([
            {"id": r.get("id"), "status": r.get("status"),
             "output_rel": r.get("output_rel") or "",
             "started_at": r.get("started_at") or "",
             "archived": int(r.get("archived") or 0)}
            for r in rows if int(r.get("archived") or 0) == 1
        ])
        return

    def _h_get_output(self, ctx):
        m = ctx.m
        from urllib.parse import unquote
        rel = unquote(m.group(1))
        # 安全：只允许 ../../ 之外的路径
        if ".." in rel or rel.startswith("/"):
            self._send_json({"error": "非法路径"}, 400)
            return
        full = (Path(PROJECT_ROOT) / rel).resolve()
        # 目录归属判断必须用「路径语义」而非字符串前缀：
        # PROJECT_ROOT=.../shuohao-studio-next 时，字符串 startswith 会把
        # 同级的 .../shuohao-studio-next-evil/x 误判为「在根目录内」。
        if not full.is_file() or not _is_within(full, PROJECT_ROOT):
            self._send_json({"error": "越权访问"}, 403)
            return
        # P123：试听音色要把 wav 直接喂给 <audio>。走 octet-stream 时 Chrome 能靠嗅探播，
        # 但 Firefox / 移动端会直接拒——一条 MIME 判断换掉"试听按钮点了没反应"。
        mime = ("text/html" if rel.endswith(".html")
                else "application/json" if rel.endswith(".json")
                else "video/mp4" if rel.endswith(".mp4")
                else "image/png" if rel.endswith(".png")
                else "image/jpeg" if rel.endswith(".jpg")
                else "audio/wav" if rel.endswith(".wav")
                else "audio/mpeg" if rel.endswith(".mp3")
                else "application/octet-stream")
        self._send_file(full, mime)
        return

    def _h_get_root(self, ctx):
        pass  # no ctx fields used
        self._send_html(_load_html_page())
        return

    def _h_get_static(self, ctx):
        path = ctx.path
        # 静态资源（i18n.js 等）：只放行 static/ 下的单个文件名，禁止子路径与穿越
        fname = path[len("/static/"):]
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", fname or ""):
            self._send_json({"error": "非法文件名"}, 400)
            return
        static_root = (HERE / "static").resolve()
        full = (static_root / fname).resolve()
        if not full.is_file() or static_root not in full.parents:
            self._send_json({"error": "文件不存在"}, 404)
            return
        mime = ("application/javascript; charset=utf-8" if full.suffix == ".js"
                else "text/css; charset=utf-8" if full.suffix == ".css"
                else "image/png" if full.suffix == ".png"
                else "image/svg+xml" if full.suffix == ".svg"
                else "application/octet-stream")
        self._send_file(full, mime)
        return

    def _h_get_thumb(self, ctx):
        # P174：封面缩图。路径 = /api/thumb/<相对项目根的路径>?w=320
        # 列表里 113 张封面合计 7.86 MB（最大一张 1.33 MB），贴的是 100 像素的格子。
        # 这里按档位缩一次落盘，之后直接发那份小的；缩不出来就 404，前端回落原图。
        from urllib.parse import unquote
        rel = unquote(ctx.path[len("/api/thumb/"):])
        if not rel or rel.startswith("/") or ".." in rel:
            self._send_json({"error": "非法路径"}, 400)
            return
        if Path(rel).suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp", ".bmp"):
            self._send_json({"error": "只缩图片"}, 400)
            return
        full = (Path(PROJECT_ROOT) / rel).resolve()
        if not full.is_file() or not _is_within(full, PROJECT_ROOT):
            self._send_json({"error": "越权访问"}, 403)
            return
        try:
            w = int((ctx.qs.get("w") or ["320"])[0])
        except (TypeError, ValueError):
            w = 320
        tp = thumbs.ensure(full, w)
        if tp is None:
            self._send_json({"error": "缩图不可用"}, 404)
            return
        self._send_file(tp, "image/webp", cache="private, max-age=86400, immutable")
        return

    def _h_get_tasks(self, ctx):
        qs = ctx.qs
        jid = (qs.get("job") or [None])[0]
        failed_only = (qs.get("failed") or ["0"])[0] in ("1", "true", "yes")
        with jobs_lock:
            out = {}
            if jid:
                out["tasks"] = (JOBDB.get_failed_tasks(jid) if failed_only
                                else JOBDB.get_tasks(jid))
                out["stats"] = JOBDB.task_stats(jid)
            else:
                out["stats_by_job"] = {
                    j["id"]: JOBDB.task_stats(j["id"]) for j in JOBDB.list_jobs()}
        self._send_json(out)
        return

    def _h_post_job_fallback(self, ctx):
        data, m = ctx.data, ctx.m
        # ── 兜底守护开关 ──────────────────────────────────────────────────────────
        # 仅当本任务开启后才会在 error/cancelled 时由看门狗自动重启续跑（不会自动启动全局守护）。
        jid = m.group(1)
        enabled = bool((data or {}).get("enabled", True))
        with jobs_lock:
            job = jobs.get(jid)
            if not job:
                self._send_json({"error": "任务不存在"}, 404)
                return
            job["fallback_enabled"] = enabled
            _save_job(jid, job)
        self._send_json({"id": jid, "fallback_enabled": enabled})
        return

    def _h_post_job_keyframes(self, ctx):
        m = ctx.m
        # ── 关键帧相册：扫描 frames 目录，返回缩略图/原图路径（供前端快速画廊）────
        jid = m.group(1)
        with jobs_lock:
            job = jobs.get(jid)
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        out_dir = job.get("output_dir") or (
            str(PROJECT_ROOT / job["output_rel"]) if job.get("output_rel") else "")
        frames = os.path.join(out_dir, "frames")
        items = []
        if os.path.isdir(frames):
            from urllib.parse import quote
            for ep_dir in sorted(os.listdir(frames)):
                ed = os.path.join(frames, ep_dir)
                if not os.path.isdir(ed):
                    continue
                for fn in sorted(os.listdir(ed)):
                    if fn.endswith("_thumb.webp"):
                        base = fn[:-len("_thumb.webp")]
                        full = os.path.join(ed, base + ".png")
                        if not os.path.exists(full):
                            continue
                        rel_thumb = os.path.relpath(os.path.join(ed, fn), PROJECT_ROOT).replace("\\", "/")
                        rel_full = os.path.relpath(full, PROJECT_ROOT).replace("\\", "/")
                        items.append({
                            "ep": ep_dir, "name": base,
                            # 镜头 id：E01-02-c3 → E01-02:3（单项重出用）
                            "regenId": ("%s:%s" % (base.rsplit("-c", 1)[0], base.rsplit("-c", 1)[1])
                                        if "-c" in base else ""),
                            "thumb": "/api/output/" + quote(rel_thumb),
                            "full": "/api/output/" + quote(rel_full),
                        })
        self._send_json({"items": items, "has_frames": os.path.isdir(frames)})
        return

    def _h_post_job_restart(self, ctx):
        m = ctx.m
        # ── 重启续跑 ──────────────────────────────────────────────────────────────
        # 对 error/cancelled 的任务，复用其 output_dir 与 config 重新跑；已完成阶段
        # （⑥tenview/⑦分镜/⑥站位/①大纲 等）按 resume 跳过，从断点继续。
        # 外部 API（如 Agnes 图队列 503 过载）导致中断后，可一键重启接着干。
        jid = m.group(1)
        with jobs_lock:
            _j = jobs.get(jid)
            plan = list(_j.get("stage_plan") or []) if _j else []
            kind = (_j.get("run_kind") or "") if _j else ""
        ok, msg = _do_restart(jid)
        if not ok:
            self._send_json({"error": msg}, 400)
            return
        # 把本次重启的实际范围回给前端：分步子任务只重跑点名阶段，主任务/续跑是全量从断点续跑。
        # 极老的分步任务 stage_plan 曾因脱敏白名单丢成 []，无法还原成「只跑某阶段」，
        # 这时不猜、明确标记 plan_missing，让前端提示改用六步向导 ▶ 而不是误导成"分步重启"。
        scope = "stage" if (plan and kind == "stage") else "full"
        plan_missing = bool(kind == "stage" and not plan)
        self._send_json({"id": jid, "status": "running", "restart": True,
                         "scope": scope, "stage_plan": plan,
                         "plan_missing": plan_missing})
        return

    def _h_post_confirm_plan(self, ctx):
        """── ⑨ 段数重新确认：漂移闸门的人工出口 ──────────────────────────
        POST /api/job/<id>/confirm-plan

        投产清单确认的是提交那一刻的段数（如 75 段），⑦ 重切可能切到 92 段；⑨ 的
        漂移闸门会整步停住、一段都不提交——这是对的，但此前没有任何入口把新段数再
        确认一遍，用户只能改集数重切，等于把 ⑦ 的成果白扔。这里只改确认文件里的
        segments（hash 对应的是参数组合，段数变化不影响它），旧值进 reconfirmed
        历史，事后能查到「这次多花的钱是谁批的」。
        """
        jid = ctx.m.group(1)
        with jobs_lock:
            job = jobs.get(jid)
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        out_dir = job.get("output_dir") or (
            str(PROJECT_ROOT / job["output_rel"]) if job.get("output_rel") else "")
        if not out_dir:
            self._send_json({"error": "该任务没有产出目录"}, 400)
            return
        run_dir = Path(out_dir)
        conf_path = run_dir / ".plan-confirm.json"
        if not conf_path.is_file():
            self._send_json({"error": "该任务没有投产确认记录（清单确认只对新流程生效），不需要此操作"}, 400)
            return
        board_path = run_dir / "storyboard" / "board.json"
        if not board_path.is_file():
            self._send_json({"error": "还没有分镜（board.json），无法确认段数"}, 400)
            return
        try:
            board = json.loads(board_path.read_text(encoding="utf-8"))
            actual = sum(len(e.get("segments") or []) for e in board.get("episodes") or [])
        except Exception as e:
            self._send_json({"error": "读取分镜失败: %s" % e}, 500)
            return
        if actual <= 0:
            self._send_json({"error": "分镜里没有分段，无法确认"}, 400)
            return
        try:
            conf = json.loads(conf_path.read_text(encoding="utf-8")) or {}
            prev = int(conf.get("segments") or 0)
            if prev >= actual:
                # 已确认的额度本来就够，闸门不会拦；不改动，避免把「确认值」越写越小。
                self._send_json({"ok": True, "segments": prev, "actual": actual, "previous": prev,
                                 "msg": "已确认 %d 段，覆盖当前 %d 段，无需变更" % (prev, actual)})
                return
            hist = list(conf.get("reconfirmed") or [])[-9:]
            hist.append({"from": prev, "to": actual, "at": time.strftime("%Y-%m-%d %H:%M:%S")})
            conf["reconfirmed"] = hist
            conf["segments"] = actual
            conf["at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            tmp = conf_path.parent / (conf_path.name + ".tmp")
            tmp.write_text(json.dumps(conf, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, conf_path)
        except Exception as e:
            self._send_json({"error": "写入确认记录失败: %s" % e}, 500)
            return
        print("   ⓘ 任务 %s ⑨ 段数由 %d 重新确认为 %d" % (jid, prev, actual))
        # 步骤里那条闸门记录同步标成「已确认」：否则提示条会一直挂在详情页上，
        # 用户会以为确认没生效（真实场景里 ⑨ 重跑后旧 error 步骤仍在列表里）。
        try:
            _ts = time.strftime("%Y-%m-%d %H:%M:%S")
            with jobs_lock:
                _j = jobs.get(jid)
                _changed = False
                for _s in (_j.get("steps") or []) if _j else []:
                    if _s.get("name") == "⑨投产确认" and _s.get("plan_gate"):
                        _s["status"] = "warn"
                        _s["plan_gate"]["acked_at"] = _ts
                        _s["stderr"] = ("%s（已于 %s 按 %d 段重新确认）"
                                        % ((_s.get("stderr") or "").split("（已于")[0], _ts, actual))
                        _changed = True
                if _changed:
                    _save_job(jid, _j)
        except Exception:
            pass
        self._send_json({"ok": True, "segments": actual, "actual": actual, "previous": prev,
                         "msg": "已确认 %d 段（原 %d 段），可以重跑 ⑨ 了" % (actual, prev)})
        return




    def _h_post_runs_gc(self, ctx):
        """── 清理旧 run：先 dry_run 预览，确认后才删 ────────────────────
        POST /api/runs/gc {dry_run:true, keep:5, older_than_days:30, include_referenced:false}

        为什么放进界面：output 已经 10.4 GB / 32 个 run，而 scripts/runs_gc.py 只能在
        终端敲，多数时候没人愿意为清磁盘再开一个窗口。两条硬保护不改：① 有 running
        任务的目录一律跳过（哪怕勾了 include_referenced，删掉正在写的 run 等于毁任务）；
        ② 每个目录删除前过 is_safe_run_dir，只认 output/ 下 run-* 这一层。
        被 jobs.db 引用的 run 默认不删，勾了才会进来（删除后任务卡里的链接会失效）。
        """
        data = ctx.data or {}
        dry = data.get("dry_run") is not False
        try:
            keep = int(data.get("keep", 5))
            days = float(data.get("older_than_days", 30))
        except Exception:
            self._send_json({"error": "keep / older_than_days 必须是数字"}, 400)
            return
        if keep < 0 or days < 0:
            self._send_json({"error": "keep / older_than_days 不能为负"}, 400)
            return
        try:
            import importlib.util as _iu
            _spec = _iu.spec_from_file_location("_runs_gc", str(SCRIPTS_DIR / "runs_gc.py"))
            _gc = _iu.module_from_spec(_spec)
            _spec.loader.exec_module(_gc)
        except Exception as e:
            self._send_json({"error": "清理工具加载失败: %s" % e}, 500)
            return
        try:
            cand = _gc.select_candidates(
                _gc.scan("runs"), keep=keep, older_than_days=days,
                include_referenced=bool(data.get("include_referenced")))
        except Exception as e:
            self._send_json({"error": "扫描 output 失败: %s" % e}, 500)
            return
        live = set()
        _lane_by_name = {}
        with jobs_lock:
            for _j in jobs.values():
                _rel = str(_j.get("output_rel") or "").replace("\\", "/").rstrip("/")
                if _rel:
                    # P80：支路名归一交给 lane_scope（入口 runs.gc 只做标注，不清筛）。
                    _lane_by_name.setdefault(_rel.rsplit("/", 1)[-1],
                                             lane_scope.lane_of(_j))
                if _j.get("status") == "running" and _j.get("output_dir"):
                    try:
                        live.add(str(Path(_j["output_dir"]).resolve()).lower())
                    except Exception:
                        pass
        rows, blocked = [], []
        for x in cand:
            try:
                key = str(Path(x["path"]).resolve()).lower()
            except Exception:
                key = ""
            if key in live:
                blocked.append(x["name"])
                continue
            rows.append({"name": x["name"], "size": int(x["size"]),
                         "size_h": _gc.human_size(x["size"]),
                         "age_days": round(float(x["age_days"]), 1),
                         # P79：清理列表原本只有名字和体积，看不出这条是哪个支路的
                         # 产出。清盘是全局动作（不按支路过滤，磁盘就一块），
                         # 但得让用户看清自己在删谁的东西。
                         "lane": _lane_by_name.get(x["name"], ""),
                         "refs": len(x.get("refs") or [])})
        total = sum(r["size"] for r in rows)
        if dry:
            self._send_json({"ok": True, "dry_run": True, "items": rows, "count": len(rows),
                             "total": total, "total_h": _gc.human_size(total),
                             "blocked": blocked, "keep": keep, "older_than_days": days})
            return
        import shutil as _sh
        # only：白名单（可选）。传了就只删点名的这些，用于「只清这一个」和自动化测试，
        # 避免一次误点把整批老 run 带走。
        _only = data.get("only")
        _only = set(str(x) for x in _only) if isinstance(_only, (list, tuple)) else None
        deleted, failed = [], []
        for r in rows:
            if _only is not None and r["name"] not in _only:
                continue
            p = Path(_gc.OUTPUT_ROOT) / r["name"]
            if not _gc.is_safe_run_dir(p):
                failed.append({"name": r["name"], "error": "路径安全检查未通过"})
                continue
            try:
                _sh.rmtree(str(p))
                deleted.append(r)
            except Exception as e:
                failed.append({"name": r["name"], "error": str(e)[:160]})
        freed = sum(r["size"] for r in deleted)
        print("   ⓘ 清理旧 run：删除 %d 个，释放 %s，跳过在跑 %d 个"
              % (len(deleted), _gc.human_size(freed), len(blocked)))
        self._send_json({"ok": True, "dry_run": False, "deleted": deleted, "failed": failed,
                         "count": len(deleted), "freed": freed,
                         "freed_h": _gc.human_size(freed), "blocked": blocked})
        return

    def _h_post_render_board(self, ctx):
        """── 按需重渲分镜看板 board.html ─────────────────────────────────────
        POST /api/job/<id>/render-board

        老 run（看板功能上线前跑的）只有 board.json、没有 board.html，界面入口点开
        只能是 404。这里就地补渲一份，不用让用户自己开终端敲 node 命令。
        """
        m = ctx.m
        jid = m.group(1)
        with jobs_lock:
            job = jobs.get(jid)
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        out_dir = job.get("output_dir") or (
            str(PROJECT_ROOT / job["output_rel"]) if job.get("output_rel") else "")
        if not out_dir:
            self._send_json({"error": "该任务没有产出目录"}, 400)
            return
        try:
            import board as _board
            cfg = job.get("config") or {}
            res = _board.render_board_html(out_dir, title=cfg.get("title"), job_id=jid)
        except Exception as e:
            self._send_json({"error": "看板渲染异常: %s" % e}, 500)
            return
        if not res.get("ok"):
            self._send_json({"error": res.get("msg") or "看板渲染失败"}, 500)
            return
        rel = ""
        try:
            rel = str(Path(res["path"]).relative_to(PROJECT_ROOT)).replace("\\", "/")
        except Exception:
            rel = str(res["path"]).replace("\\", "/")
        self._send_json({"ok": True, "path": rel, "msg": res.get("msg")})
        return

    def _h_post_animatic(self, ctx):
        """── 生成/重跑分镜动态预览（Animatic）────────────────────────────────
        POST /api/job/<id>/animatic   body: {"episodes": [1,2]}（可空=全部）

        为什么放在界面里：⑨ 一开烧就是 111 段、几十上百块额度，可「这 90 秒节奏
        对不对」此前只能看静态首帧脑补。Animatic 用 ⑧ 已出的逐镜首帧按分镜秒数
        拼成无声预览片（10 集约 80 秒、零模型调用），改完分镜立刻能重看。
        走 run_checked 而不是 subprocess.run：慢但不烧钱的步骤也要能被「停止」掐掉，
        且输出会进 run.log，用户不用猜它是不是卡死了。
        """
        m = ctx.m
        jid = m.group(1)
        with jobs_lock:
            job = jobs.get(jid)
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        out_dir = job.get("output_dir") or (
            str(PROJECT_ROOT / job["output_rel"]) if job.get("output_rel") else "")
        if not out_dir:
            self._send_json({"error": "该任务没有产出目录"}, 400)
            return
        if not (Path(out_dir) / "storyboard" / "board.json").is_file():
            self._send_json({"error": "还没有分镜（storyboard/board.json 不存在），先跑 ⑦ 分镜"}, 400)
            return
        try:
            body = ctx.data or {}
        except Exception:
            body = {}
        eps = body.get("episodes") or []
        if isinstance(eps, str):
            eps = [x for x in eps.replace("，", ",").split(",") if x.strip()]
        args = [sys.executable, str(PROJECT_ROOT / "scripts" / "animatic.py"),
                str(out_dir), "--audio"]
        eps = [str(int(e)) for e in eps if str(e).strip().isdigit()]
        if eps:
            args += ["--episodes", ",".join(eps)]
        try:
            r = run_checked(jid, args, timeout=1800, cwd=str(PROJECT_ROOT))
        except Exception as e:
            self._send_json({"error": "动态预览生成失败: %s" % e}, 500)
            return
        idx = Path(out_dir) / "animatic" / "index.html"
        if r.returncode != 0 or not idx.is_file():
            tail = ((r.stderr or r.stdout or "")[-400:]).strip()
            self._send_json({"error": "动态预览生成失败：%s" % (tail or "未知原因")}, 500)
            return
        rel = ""
        try:
            rel = str(idx.relative_to(PROJECT_ROOT)).replace("\\", "/")
        except Exception:
            rel = str(idx).replace("\\", "/")
        self._send_json({"ok": True, "path": rel,
                         "msg": "动态预览已生成（%s）" % ("E" + "/E".join(eps) if eps else "全部集")})
        return

    def _h_post_submission(self, ctx):
        """── 生成/重生成投稿包 ───────────────────────────────────────────────
        POST /api/job/<id>/submission   body: {"platform": "douyin|hongguo|bilibili"}

        只做打包 + 文案 + 规格核对，不登录任何平台、不代替人工点发布：
        成片硬链接进 submission/video/（同盘零占用），封面从该集首帧裁 3:4/9:16，
        标题/简介取大纲里现成的 hook/synopsis，最后拿平台口径把「横屏 vs 竖屏」
        这类硬伤直接摆出来——而不是等上传被驳回。
        """
        m = ctx.m
        jid = m.group(1)
        with jobs_lock:
            job = jobs.get(jid)
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        out_dir = job.get("output_dir") or (
            str(PROJECT_ROOT / job["output_rel"]) if job.get("output_rel") else "")
        if not out_dir:
            self._send_json({"error": "该任务没有产出目录"}, 400)
            return
        finals = sorted((Path(out_dir) / "final").glob("E*_final.mp4"))
        if not finals:
            self._send_json({"error": "final/ 里没有成片，先跑 ⑫ 成片再打投稿包"}, 400)
            return
        body = ctx.data or {}
        plat = str(body.get("platform") or "").strip().lower()
        if plat not in ("douyin", "hongguo", "bilibili"):
            plat = "douyin"
        # 上采样：画幅对但分辨率不到平台口径时，重编码到平台尺寸（如 720×1280→1080×1920）。
        # 默认关——它要重新编码、耗时几十秒，且画质不会变好，得用户明确要才做。
        upscale = bool(body.get("upscale"))
        try:
            import submission as _sub
            res = _sub.build(out_dir, plat, upscale=upscale, log=lambda _s: None)
        except Exception as e:
            self._send_json({"error": "投稿包生成异常: %s" % e}, 500)
            return
        if not res.get("ok"):
            self._send_json({"error": res.get("msg") or "投稿包生成失败"}, 500)
            return
        idx = Path(out_dir) / "submission" / "index.html"
        rel = ""
        try:
            rel = str(idx.relative_to(PROJECT_ROOT)).replace("\\", "/")
        except Exception:
            rel = str(idx).replace("\\", "/")
        msg = "投稿包已生成（%d 集）" % len(res["rows"])
        if res.get("issues"):
            msg += "；" + res["issues"][0][:80]
        elif res.get("notes"):
            msg += "；提示：" + res["notes"][0][:80]
        self._send_json({"ok": True, "path": rel, "msg": msg,
                         "issues": res.get("issues") or [],
                         "notes": res.get("notes") or []})
        return

    def _h_post_make_thumbs(self, ctx):
        m = ctx.m
        # ── 为旧任务补生成关键帧缩略图（*_thumb.webp）──────────────────────────────
        jid = m.group(1)
        with jobs_lock:
            job = jobs.get(jid)
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        out_dir = job.get("output_dir") or (
            str(PROJECT_ROOT / job["output_rel"]) if job.get("output_rel") else "")
        made = 0
        # 关键帧（frames/E01/...）
        frames = os.path.join(out_dir, "frames")
        if os.path.isdir(frames):
            for ep_dir in sorted(os.listdir(frames)):
                ed = os.path.join(frames, ep_dir)
                if os.path.isdir(ed):
                    made = _make_thumb_dir(out_dir, os.path.join("frames", ep_dir), made)
        # 场景图（frames/scenes/...）
        made = _make_thumb_dir(out_dir, "frames/scenes", made)
        # 道具图（scene-props/...）
        made = _make_thumb_dir(out_dir, "scene-props", made)
        self._send_json({"ok": True, "made": made, "msg": "已生成 %d 张缩略图（关键帧+场景+道具）" % made})
        return

    def _h_post_regen_asset(self, ctx):
        """── 单项资产重出（报告页/步骤列表的「重出」小按钮）────────────────────
        POST /api/regen-asset
          { output_dir, kind: scene|prop|character|keyframe, id, prompt?, cascade? }

        kind=scene/prop   → provider_gen.py image --only <id>（改提示词则先写回 art.json）
        kind=character    → 十视图重出：composite 走 gen-studio --only <分区>（可单区补跑），
                            direct 走 gen-direct --force（整卡重出，direct 无分区概念）
        kind=keyframe     → agnes_keyframes.py --cut <seg>:<idx> --force（单镜重出）

        cascade=true（默认）：场景图重出后，引用该场景的关键帧一并重出（否则新旧混搭）。
        """
        data = ctx.data or {}
        output_dir = data.get("output_dir") or ""
        kind = str(data.get("kind") or "").strip().lower()
        target_id = str(data.get("id") or "").strip()
        new_prompt = data.get("prompt")
        new_description = data.get("description")  # 角色改描述（可编辑文本），仅 character/charview
        cascade = data.get("cascade")
        cascade = True if cascade is None else bool(cascade)

        if not output_dir:
            self._send_json({"error": "需要 output_dir"}, 400)
            return
        if kind not in ("scene", "prop", "character", "charview", "keyframe"):
            self._send_json({"error": "kind 只能是 scene/prop/character/charview/keyframe"}, 400)
            return
        if not target_id:
            self._send_json({"error": "需要 id（场景/道具 id、角色名、或 镜头 id）"}, 400)
            return

        # 相对路径按 PROJECT_ROOT 拼（8765 进程 CWD 是 webapp/，裸 resolve 会多拼一层）；
        # 绝对路径也必须落在项目内，避免借前端参数越界写文件。
        out_dir, _dir_err = resolve_output_dir(output_dir, must_exist=True)
        if _dir_err:
            self._send_json({"error": _dir_err}, 400)
            return

        art_file = out_dir / "art" / "art.json"
        cast_dir = out_dir / "cast"
        board_file = out_dir / "storyboard" / "board.json"
        scenes_dir = out_dir / "frames" / "scenes"
        props_dir = out_dir / "scene-props"

        cfg = load_config()
        models_cfg = load_models()
        _defaults = models_cfg.get("defaults", {}) or {}
        img_profile = _defaults.get("image_profile", "agnes")
        img_fb = ",".join([p for p in get_fallback_chain("image", models_cfg)
                           if p and p != img_profile and profile_usable(p, "image", models_cfg)])

        # 提示词改写（仅 scene/prop）：写回 art.json 的 image.prompt
        if new_prompt is not None and kind in ("scene", "prop"):
            if not art_file.exists():
                self._send_json({"error": "缺少 art.json，无法改提示词"}, 400)
                return
            try:
                art = json.loads(art_file.read_text(encoding="utf-8"))
            except Exception as e:
                self._send_json({"error": "读 art.json 失败: %s" % e}, 400)
                return
            bucket = art.get("scenes" if kind == "scene" else "props") or []
            hit = next((x for x in bucket if str(x.get("id") or "") == target_id), None)
            if not hit:
                self._send_json({"error": "art.json 里没有 %s" % target_id}, 400)
                return
            hit.setdefault("image", {})["prompt"] = str(new_prompt).strip()
            try:
                art_file.write_text(json.dumps(art, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception as e:
                self._send_json({"error": "写回 art.json 失败: %s" % e}, 400)
                return

        # 角色十视图：定位 asset.json（角色目录名可能与角色名不同，用 cast.json 对齐）
        asset_path = None
        char_dir = None
        char_view = str(data.get("view") or "").strip()
        if kind in ("character", "charview"):
            asset_path = _find_char_asset(out_dir, target_id)
            if asset_path:
                char_dir = asset_path.parent
            if not asset_path:
                self._send_json({"error": "找不到角色「%s」的 asset.json" % target_id}, 400)
                return
            if kind == "charview" and char_view not in (
                    "face-front", "front-full", "side-full", "back-full", "face-45"):
                self._send_json({"error": "view 只能是 face-front/front-full/side-full/back-full/face-45"}, 400)
                return
            # 改描述：把可编辑文本写回 asset.json（resolvedDescription + layers/outfits 两处同步），
            # 必须在登记后台任务之前写，worker 重出时才读到新描述。
            if new_description is not None:
                try:
                    from char_desc import load_asset, save_asset
                    _asset = load_asset(str(asset_path))
                    _changed = _char_desc_apply(_asset, str(new_description))
                    if not _changed:
                        self._send_json({"error": "描述文本没有可识别的修改（格式应为【身份】... 每行一段）"}, 400)
                        return
                    save_asset(str(asset_path), _asset)
                except Exception as e:
                    self._send_json({"error": "写回角色描述失败: %s" % e}, 400)
                    return

        if kind == "keyframe":
            if not board_file.exists():
                self._send_json({"error": "缺少 board.json，无法重出关键帧"}, 400)
                return

        # 登记后台任务（挂在发起它的任务下，便于在列表里看进度）
        jid = _new_job_id()
        try:
            output_rel = str(out_dir.relative_to(PROJECT_ROOT))
        except ValueError:
            output_rel = str(out_dir)
        job = {
            "id": jid, "status": "running", "config": dict(cfg),
            "output_dir": str(out_dir), "output_rel": output_rel,
            "steps": [], "errors": [], "warnings": [],
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S"), "finished_at": None,
            "result": None, "last_update": time.time(), "_cancel": False,
            "stage_plan": ["单项重出"],
            "title": "重出 %s %s" % ({"scene": "场景", "prop": "道具",
                                     "character": "十视图", "charview": "定妆视图",
                                     "keyframe": "关键帧"}.get(kind, kind), target_id),
        }
        _conf = _run_conflicts(str(out_dir), jid)
        if _conf:
            self._send_json({"error": "产出目录正被任务 %s 占用，请稍后再试" % _conf, "conflict": True}, 409)
            return
        _ok, _msg = acquire_run(str(out_dir), jid, "单项重出")
        if not _ok:
            self._send_json({"error": _msg, "conflict": True}, 409)
            return

        env = os.environ.copy()
        _mk = get_master_key()
        if _mk:
            env[MASTER_KEY_ENV] = _mk
        _pr = effective_proxy(cfg)
        if _pr:
            env["HTTPS_PROXY"] = _pr
            env["HTTP_PROXY"] = _pr
        env["SHUOHAO_KEYPOOL_STATE"] = str(out_dir / ".keypool-state.json")
        try:
            _pool = resolve_profile_keys("agnes")
            if _pool:
                env["AGNES_API_KEY"] = _pool.pick()
        except Exception:
            pass

        steps = []
        label = {"scene": "场景", "prop": "道具", "character": "十视图",
                 "charview": "定妆视图", "keyframe": "关键帧"}[kind]

        def _run_regen():
            _TLS.job_id = jid
            try:
                if kind in ("scene", "prop"):
                    args = [sys.executable, str(SCRIPTS_DIR / "provider_gen.py"), "image",
                            "--profile", img_profile, "--art", str(art_file),
                            "--outdir", str(props_dir), "--only", target_id]
                    if img_fb:
                        args += ["--fallback-profiles", img_fb]
                    run_checked(jid, args, timeout=600, cwd=str(PROJECT_ROOT), env=env)
                    # 场景图双写归位到 frames/scenes/（与 ④b 同规则：slug 清洗后的文件名）
                    if kind == "scene":
                        _copy_scene_to_frames(art_file, props_dir, scenes_dir, target_id)
                    steps.append({"name": "重出%s %s" % (label, target_id), "status": "ok",
                                  "stdout": "已重出 %s %s" % (label, target_id)})
                    if cascade and kind == "scene":
                        _regen_keyframes_for_scene(jid, out_dir, board_file, cast_dir,
                                                   scenes_dir, target_id, env, steps)
                elif kind == "character":
                    _regen_character_tenview(jid, asset_path, char_dir, cfg, env, steps,
                                             target_id, cast_dir)
                elif kind == "charview":
                    _regen_char_view(jid, asset_path, char_view, env, steps, target_id)
                elif kind == "keyframe":
                    _regen_keyframe(jid, out_dir, board_file, cast_dir, scenes_dir,
                                    target_id, env, steps, cfg)
            except SystemExit as e:
                # SystemExit 不是 Exception：safe-delete 守卫触发时 worker 会静默退出，
                # 这条任务永远挂 running。写一条 error 步骤让 finally 把它判成失败。
                steps.append({"name": "重出%s %s" % (label, target_id), "status": "error",
                              "stderr": system_exit_message(e, "单项重出")})
            except Exception as e:
                steps.append({"name": "重出%s %s" % (label, target_id), "status": "error",
                              "stderr": str(e)[:400]})
            finally:
                _clear_active_procs(jid)
                release_run(str(out_dir), jid)
                with jobs_lock:
                    if jid in jobs:
                        job = jobs[jid]
                        job["status"] = ("error" if any(s.get("status") in ("error", "fail")
                                                        for s in steps) else "done")
                        job["steps"] = steps
                        job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                        job["last_update"] = time.time()
                        _save_job(jid, job)

        with jobs_lock:
            jobs[jid] = job
            _save_job(jid, job)
        threading.Thread(target=_run_regen, daemon=True).start()
        self._send_json({"ok": True, "id": jid, "msg": "已启动重出 %s %s" % (label, target_id)})
        return

    def _h_post_regen_episode(self, ctx):
        data = ctx.data
        return self._handle_regen_episode(data)

    def _spawn_video_seg_job(self, output_dir, segs, title, parent_jid=""):
        """登记后台任务：只重出 segs 指定段的视频 → 只重拼受影响集 → ⑧报告补渲染。

        「只补缺失」与「单段重出」共用本方法，区别只在传入的 segs 列表。
        成功返回 (True, jid, affected_eps)；失败返回 (False, error_msg, http_status)。
        """
        out_path, _dir_err = resolve_output_dir(output_dir)
        if _dir_err:
            return False, _dir_err, 400
        out_dir = str(out_path)
        board_file = out_path / "storyboard" / "board.json"
        script_file = out_path / "script" / "script.json"
        cast_dir = out_path / "cast"
        if not board_file.is_file():
            return False, "未找到 board.json，无法重出视频", 400
        cfg = load_config()
        models_cfg = load_models()
        _defaults = models_cfg.get("defaults", {}) or {}
        vid_profile = _defaults.get("video_profile", "agnes")
        vid_chain = get_fallback_chain("video", models_cfg)
        vid_fb = ",".join([p for p in vid_chain
                           if p and p != vid_profile and profile_usable(p, "video", models_cfg)])
        try:
            output_rel = str(out_path.relative_to(PROJECT_ROOT))
        except ValueError:
            output_rel = out_dir
        segs = list(dict.fromkeys(str(x) for x in segs if x))  # 去重保序
        affected = seg_ids_to_eps(segs)
        jid = _new_job_id()
        job = {
            "id": jid, "status": "running", "config": dict(cfg),
            "output_dir": out_dir, "output_rel": output_rel,
            "steps": [], "errors": [], "warnings": [],
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S"), "finished_at": None,
            "result": None, "last_update": time.time(), "_cancel": False,
            "stage_plan": ["⑨视频生成", "⑪合集视频", "⑧报告·补渲染"],
            "title": title,
        }
        conflict_msg = ""
        with jobs_lock:
            _conf = _run_conflicts(out_dir, jid)
            if _conf:
                conflict_msg = "产出目录正被任务 %s 占用，请等它结束" % _conf
            else:
                _ok, _msg = acquire_run(out_dir, jid, title)
                if not _ok:
                    conflict_msg = _msg
                else:
                    parent_id, run_kind = _resolve_parent(output_rel, job["stage_plan"])
                    if parent_jid and jobs.get(parent_jid):
                        parent_id, run_kind = parent_jid, "stage"
                    job["parent_id"] = parent_id
                    job["run_kind"] = run_kind if parent_id else "main"
                    jobs[jid] = job
                    _save_job(jid, job)
        if conflict_msg:
            return False, conflict_msg, 409

        env = os.environ.copy()
        _mk = get_master_key()
        if _mk:
            env[MASTER_KEY_ENV] = _mk
        _pr = effective_proxy(cfg)
        if _pr:
            env["HTTPS_PROXY"] = _pr
            env["HTTP_PROXY"] = _pr
        env["SHUOHAO_KEYPOOL_STATE"] = str(out_path / ".keypool-state.json")

        def _worker():
            _TLS.job_id = jid
            steps = job["steps"]

            def _notify():
                with jobs_lock:
                    if jid not in jobs:
                        return
                    job["steps"] = steps
                    job["last_update"] = time.time()
                    _save_job(jid, job)

            try:
                steps.append({"name": "⑨视频补跑", "status": "ok",
                              "stdout": "本次只重出 %d 段：%s" % (len(segs), "、".join(segs[:30]))})
                _notify()
                generate_videos_for_board(str(board_file), out_path / "frames", str(script_file),
                                          cast_dir, cfg, vid_profile, env, steps, _notify,
                                          vid_fb=vid_fb, only_segs=segs, job_id=jid)
                # 只重拼受影响的集，且保留其它集清单（keep_other_manifest=True）
                if affected:
                    concatenate_episode_videos(str(board_file), out_path / "frames", cfg, steps, _notify,
                                               only_eps=affected, keep_other_manifest=True)
                frames_root = out_path / "frames"
                if frames_root.exists() and any(frames_root.glob("*/*.png")):
                    _render_run_reports(out_path, steps, tag="⑧报告·补渲染", env=env)
                with jobs_lock:
                    if jid not in jobs:
                        return
                    if job.get("_stalled"):
                        job["status"] = "error"
                        if not job.get("errors"):
                            job["errors"] = ["任务被看门狗判定为卡死并已强制终止"]
                    elif job.get("_cancel"):
                        job["status"] = "cancelled"
                        job["errors"] = ["用户已取消"]
                    else:
                        job["status"] = "done"
                    job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    job["last_update"] = time.time()
                    _save_job(jid, job)
            except SystemExit as e:
                # SystemExit 不属于 Exception（safe-delete 守卫靠它表达「需要确认」）。
                # 漏掉时视频补跑线程静默消失、任务永远 running；必须显式落终态。
                _sys_msg = system_exit_message(e, "视频补跑")
                with jobs_lock:
                    if jid not in jobs:
                        return
                    job["status"] = "error"
                    job["errors"] = [_sys_msg]
                    job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    job["last_update"] = time.time()
                    _save_job(jid, job)
            except Exception as e:
                import traceback as _tb
                _t = "".join(_tb.format_exception(type(e), e, e.__traceback__))
                with jobs_lock:
                    if jid not in jobs:
                        return
                    if job.get("_stalled"):
                        job["status"] = "error"
                    elif job.get("_cancel"):
                        job["status"] = "cancelled"
                        job["errors"] = ["用户已取消"]
                    else:
                        job["status"] = "error"
                        job["errors"] = [str(e)]
                        job["traceback"] = _t[-4000:]
                    job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    _save_job(jid, job)
            finally:
                _clear_active_procs(jid)
                release_run(out_dir, jid)

        _deleted = False
        with jobs_lock:
            if jid in jobs:
                _th = threading.Thread(target=_worker, daemon=True)
                job["_thread"] = _th
            else:
                _deleted = True
        if _deleted:
            release_run(out_dir, jid)
            return False, "任务记录已被删除", 409
        _th.start()
        return True, jid, affected

    def _h_post_regen_missing_videos(self, ctx):
        """POST /api/job/<jid>/regen-missing-videos：只补还没生成成功的段。
        已存在且非空的 mp4 一律跳过；返回 submitted/skipped/affectedEps。"""
        jid = ctx.m.group(1)
        with jobs_lock:
            job = jobs.get(jid)
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        out_dir = job.get("output_dir") or (
            str(PROJECT_ROOT / job["output_rel"]) if job.get("output_rel") else "")
        if not out_dir:
            self._send_json({"error": "任务没有产出目录"}, 400)
            return
        board_file = os.path.join(out_dir, "storyboard", "board.json")
        if not os.path.isfile(board_file):
            self._send_json({"error": "未找到 board.json，无法判断哪些段缺视频"}, 400)
            return
        missing, existing = plan_missing_video_segs(board_file, os.path.join(out_dir, "frames"))
        if not missing:
            self._send_json({"ok": True, "submitted": 0, "skipped": len(existing),
                             "msg": "全部 %d 段视频都已生成，无需补跑" % len(existing)})
            return
        ok, info, affected = self._spawn_video_seg_job(
            out_dir, missing, "只补缺失视频（%d 段）" % len(missing), jid)
        if not ok:
            self._send_json({"error": info, "conflict": True}, affected if isinstance(affected, int) else 409)
            return
        self._send_json({
            "ok": True, "id": info, "submitted": len(missing), "skipped": len(existing),
            "segs": missing[:30], "affectedEps": affected,
            "msg": "已提交后台补跑 %d 段（跳过已生成的 %d 段），进度见任务列表" % (
                len(missing), len(existing)),
        })
        return

    def _h_post_regen_video_seg(self, ctx):
        """POST /api/job/<jid>/regen-video-seg {seg: 'E01-03'}：只重出单段视频。
        段 id 必须在 board 内；重出后只重拼该段所属集。"""
        jid = ctx.m.group(1)
        seg = str((ctx.data or {}).get("seg") or "").strip()
        with jobs_lock:
            job = jobs.get(jid)
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        if not seg:
            self._send_json({"error": "需要 seg（段 id，如 E01-03）"}, 400)
            return
        out_dir = job.get("output_dir") or (
            str(PROJECT_ROOT / job["output_rel"]) if job.get("output_rel") else "")
        board_file = os.path.join(out_dir, "storyboard", "board.json")
        if not os.path.isfile(board_file):
            self._send_json({"error": "未找到 board.json"}, 400)
            return
        valid = list_board_seg_ids(board_file)
        if seg not in valid:
            self._send_json({"error": "段 %s 不在 board 内（共 %d 段）" % (seg, len(valid))}, 400)
            return
        ok, info, affected = self._spawn_video_seg_job(
            out_dir, [seg], "重出视频 %s" % seg, jid)
        if not ok:
            self._send_json({"error": info, "conflict": True}, 409)
            return
        self._send_json({"ok": True, "id": info, "seg": seg, "affectedEps": affected,
                         "msg": "已提交后台重出 %s，进度见任务列表" % seg})
        return

    def _h_post_retry_failed_shots(self, ctx):
        m = ctx.m
        # ── 重试失败的关键帧镜头（按 tasks 表 status='failed' + action='keyframe_gen'）────
        # 只重跑失败的镜头，不重跑整个任务；按集分组后每集一次 agnes_keyframes.py（--cut 多值）。
        # 后台线程执行，HTTP 立即返回。
        jid = m.group(1)
        with jobs_lock:
            job = jobs.get(jid)
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        out_dir = job.get("output_dir") or (
            str(PROJECT_ROOT / job["output_rel"]) if job.get("output_rel") else "")
        board = os.path.join(out_dir, "storyboard", "board.json")
        cast = os.path.join(out_dir, "cast")
        scenes = os.path.join(out_dir, "scene-props")

        # ── 来源 A：生成阶段失败（tasks.status='failed'）──────────────
        # shot_key 形如 E01-01-c1 → 按集分组，cut 参数 = E01-01:1
        failed = JOBDB.get_failed_tasks(jid, action="keyframe_gen") if JOBDB.ok else []
        by_ep = {}
        n_gen = 0
        for t in failed:
            sk = t.get("shot_key") or ""
            seg_part, _, idx_part = sk.rpartition("-c")
            if not seg_part or not idx_part.isdigit():
                continue
            try:
                ep = int(seg_part.split("-")[0].lstrip("E"))
            except Exception:
                continue
            spec = "%s:%s" % (seg_part, idx_part)
            bucket = by_ep.setdefault(ep, [])
            if spec not in bucket:
                bucket.append(spec)
                n_gen += 1

        # ── 来源 B：QC 质检未通过（qc-results.json level=fail）────────
        # 旧逻辑只查 tasks.failed，而详情里「N 帧未通过」是 ⑩ 漂移检测的
        # 结论：那些帧图片已成功生成、tasks 里是 success，于是按钮秒回
        # retried=0、不启动任何子进程 → 网关零调用、观感「点了没反应」。
        # 这里复用 ⑩ 自动重出同一套 parse_qc_results + plan_regen 补清单。
        n_qc = 0
        qc_file = os.path.join(out_dir, "qc-results.json")
        if os.path.exists(qc_file):
            try:
                _by_frame, _qc_fails, _qc_warns = parse_qc_results(qc_file)
                _qc_plan = plan_regen(_qc_fails, os.path.join(out_dir, "frames"))
                for ep, specs in _qc_plan.items():
                    bucket = by_ep.setdefault(ep, [])
                    for spec in specs:
                        if spec not in bucket:
                            bucket.append(spec)
                            n_qc += 1
            except Exception as e:
                sys.stderr.write("retry-failed-shots qc-plan error: %s\n" % e)

        if not by_ep:
            self._send_json({
                "ok": True, "retried": 0, "gen_failed": 0, "qc_failed": 0,
                "msg": "没有可重跑的镜头（生成失败 0 个、QC 未通过 0 个）",
                "hint": "「生成失败」= 出图报错的镜头；「QC 未通过」= 漂移检测判 fail 的帧，两者分开记账。",
            })
            return
        if not os.path.exists(board):
            self._send_json({"error": "找不到 board.json，无法重试"}, 400)
            return
        n_total = sum(len(v) for v in by_ep.values())
        # 失败镜头重跑同样要占用产出目录：主任务还在跑时允许（同一 jid 重入），
        # 别的任务占用时拒绝，避免两路写同一批 frames。
        _conf = _run_conflicts(out_dir, jid)
        if _conf:
            self._send_json({"error": "产出目录正被任务 %s 占用，请稍后重跑失败镜头" % _conf,
                             "conflict": True}, 409)
            return
        _ok, _msg = acquire_run(out_dir, jid, "失败镜头重跑")
        if not _ok:
            self._send_json({"error": _msg, "conflict": True}, 409)
            return
        env = os.environ.copy()
        # 以前这里只 copy 了裸环境，没有主密钥/代理/官方 key，子进程解密
        # credentials.json 会失败，表现为「重试点了没反应」。与主流水线对齐。
        _mk = get_master_key()
        if _mk:
            env[MASTER_KEY_ENV] = _mk
        _pr = effective_proxy(job.get("config") or {})
        if _pr:
            env["HTTPS_PROXY"] = _pr
            env["HTTP_PROXY"] = _pr
        # P1 失败感知 key 账本：失败镜头重跑也拉 agnes_keyframes（复用 provider_gen 池），
        # 与主流水线同口径落本任务目录，延续既有冷却记忆。
        env["SHUOHAO_KEYPOOL_STATE"] = str(Path(out_dir) / ".keypool-state.json")
        try:
            _pool = resolve_profile_keys("agnes")
            if _pool:
                env["AGNES_API_KEY"] = _pool.pick()
        except Exception:
            pass

        def _run_retry():
            _TLS.job_id = jid
            try:
                for ep, cuts in sorted(by_ep.items()):
                    outdir = os.path.join(out_dir, "frames", "E%02d" % ep)
                    args = [sys.executable,
                            str(SKILLS_DIR / "character-refs" / "scripts" / "agnes_keyframes.py"),
                            "--storyboard", board, "--refs", cast, "--scenes", scenes,
                            "--outdir", outdir, "--ep", str(ep), "--force",
                            "--cut"] + cuts + [
                            "--jobdb", str(JOBS_DIR / "jobs.db"), "--job-id", jid]
                    try:
                        run_checked(jid, args, timeout=1800,
                                    cwd=str(PROJECT_ROOT), env=env)
                    except Exception as e:
                        sys.stderr.write("retry-failed-shots ep%d error: %s\n" % (ep, e))
            finally:
                _clear_active_procs(jid)
                release_run(out_dir, jid)

        threading.Thread(target=_run_retry, daemon=True).start()
        _parts = []
        if n_gen:
            _parts.append("生成失败 %d 个" % n_gen)
        if n_qc:
            _parts.append("QC 未通过 %d 个" % n_qc)
        self._send_json({
            "ok": True, "retried": n_total,
            "gen_failed": n_gen, "qc_failed": n_qc,
            "msg": "已启动重跑 %d 个镜头（%s）" % (n_total, "、".join(_parts) or "来源未分类"),
        })
        return

    def _h_post_prepare(self, ctx):
        """⑨ 投产清单（只读）：段数 / 画幅 / 模型 / 提交方式 / 最坏等待 + plan_hash。

        借 drama-skills 的纪律：先把「要花多少钱、提多少段」摊开给人看，确认后才提交。
        不建任务、不写盘、不调模型；入站参数与 /api/run 同口径（同一份白名单合并），
        所以前端「先 prepare 再 run」两次算出来的 hash 天然一致。
        """
        data = ctx.data or {}
        cfg = load_config()
        for k in _PIPELINE_CFG_KEYS:
            if k in data:
                _v = _normalize_lane_enum(k, data[k])
                if _v is not None:
                    cfg[k] = _v
        # 续跑/阶段运行才按目录里的 board.json 报实测段数。其它情况一律估算：
        # /api/run 遇到「目录属于别的任务且不是有意复用」会给目录加 -<jid> 后缀另起，
        # 这时沿用旧目录的 111 段去报清单，用户确认的就是一个不会发生的数字。
        run_dir = str(data.get("output_dir") or "").strip() or None
        if run_dir:
            try:
                _resolved, _err = resolve_output_dir(run_dir)
                run_dir = None if _err else str(_resolved)
            except Exception:
                run_dir = None
            if run_dir:
                _intended = (bool(data.get("reuse")) or bool(data.get("resume"))
                             or bool(data.get("stage_plan")))
                _owner = _dir_job_owner(run_dir)
                if _owner and not _intended:
                    run_dir = None
        try:
            import prepare_plan as _pp
            plan = _pp.build_plan(data, cfg, load_models(), run_dir=run_dir)
        except Exception as e:
            self._send_json({"error": "投产清单生成失败：%s" % str(e)[:200]}, 500)
            return
        self._send_json(plan)
        return

    def _h_post_run(self, ctx):
        data = ctx.data
        # P44：提交期分段计时，只打时间戳（毫秒真值），收尾时折成有名字的几段写日志。
        _sm = {"t_req": time.time()}
        _sc = {"t_req": time.thread_time()}
        novel_text = data.get("novel_text", "")
        outline_data = data.get("outline_data")
        # 六步向导：stage_plan 指定「只跑这些阶段」（到既有 output_dir 续跑），
        # 此时不需要再传小说/大纲——目录里已有 outline.json，①大纲走「沿用」分支。
        stage_plan = data.get("stage_plan")
        stage_plan = [str(s) for s in stage_plan] if isinstance(stage_plan, list) and stage_plan else None
        # 运行模式：auto（一键成片）/ step（步进手动）。后端逻辑不依赖它——
        # 步进由前端逐段 stage_plan 驱动，这里仅作任务元数据记录，供前端区分两种交互。
        mode = data.get("mode") or "auto"
        if mode not in ("auto", "step"):
            mode = "auto"
        # ── 支路（lane）：缺省 drama，旧入口/旧前端不带这个键时行为 100% 不变 ──
        try:
            from lanes import registry as _lane_reg
        except Exception as _le:
            self._send_json({"error": "支路注册表加载失败：%s" % _le}, 500)
            return
        lane = lane_scope.lane_of({"lane": data.get("lane")})
        if not _lane_reg.exists(lane):
            self._send_json({"error": "未知支路：%s（可选：%s）"
                             % (lane, "、".join(_lane_reg.names()))}, 400)
            return
        if not _lane_reg.enabled(lane):
            self._send_json({"error": "支路「%s」尚未启用" % _lane_reg.label(lane)}, 400)
            return
        # 提交前检查（P27）：口播默认引擎是 edge-tts，缺包时 voice_track 会**静音降级**
        # 却照样出片（字幕在、没声音，T6 只记 warn）。这种"看起来成功"的失败必须在
        # 提交这一刻挡住，并说清怎么修。
        #
        # P48：「支路校验」和「语音探测」分开计时。以前 t_lane 打在语音检查之后，
        # 于是 registry 那两行检查和 edge-tts 的首次探测（冷的时候 1.5s，被别的任务
        # 抢 CPU 时到过 31s）被焊成一段「校验支路」，看表的人只能靠猜。
        _sm["t_lane"] = time.time()
        _sc["t_lane"] = time.thread_time()
        # 非 talk 支路没有语音探测这一步：把 t_voice 钉在 t_lane 上，
        # 这样「语音探测」这一行如实显示 0ms，后面的「目录与占用」也还有起点可用。
        _sm["t_voice"] = _sm["t_lane"]
        _sc["t_voice"] = _sc["t_lane"]
        if lane == "talk":
            _sm["t_talk"] = time.time()
            _sc["t_talk"] = time.thread_time()
            try:
                from lanes.talk import voice_status as _voice_status
            except Exception:
                _voice_status = None
            if _voice_status is not None:
                _eng = data.get("talk_engine") or ""
                if not str(_eng).strip():
                    try:
                        _eng = (load_config() or {}).get("talk_engine") or "edge-tts"
                    except Exception:
                        _eng = "edge-tts"
                _voi = data.get("talk_voice") or ""
                if not str(_voi).strip():
                    try:
                        _voi = (load_config() or {}).get("talk_voice") or ""
                    except Exception:
                        _voi = ""
                _vok, _vmsg = _voice_status(_eng, _voi)
                _sm["t_voice"] = time.time()
                _sc["t_voice"] = time.thread_time()
                if not _vok:
                    self._send_json({"error": "语音引擎不可用：%s" % _vmsg,
                                     "engine": str(_eng)}, 400)
                    return
        elif lane == "codev":
            # P120：代码视频的旁白音色同一个坑。以前这里不校验，填错了照样提交，
            # 跑到 C6 每句 Invalid voice → 整条轨降级成只有配乐，而人只看到
            # 「有声音」（配乐）。既然形状能离线判断，就在提交时拦下来。
            _cv_on = data.get("codev_voice")
            _cv_on = True if _cv_on is None else str(_cv_on).strip().lower() not in (
                "0", "false", "no", "off", "")
            _cv_name = str(data.get("codev_voice_name") or "").strip()
            if not _cv_name:
                try:
                    _cv_name = str((load_config() or {}).get("codev_voice_name") or "").strip()
                except Exception:
                    _cv_name = ""
            if _cv_on and _cv_name:
                try:
                    import voice_track as _vt
                    _vok, _vid = _vt.voice_ok(_cv_name)
                    _why = "" if _vok else _vt.voice_why(_cv_name)
                except Exception as _e:
                    _vok, _vid, _why = True, _cv_name, ""   # 导不进就不拦提交
                if not _vok:
                    self._send_json({"error": "旁白音色不可用：%s" % (_why or (
                        "音色 %r 不是 edge-tts 的 voice id（形如 zh-CN-YunxiNeural，"
                        "或带地域的 zh-CN-liaoning-XiaobeiNeural）" % _cv_name)),
                        "voice": _cv_name}, 400)
                    return
        if lane != "drama" and stage_plan:
            self._send_json({"error": "支路「%s」不支持六步向导/阶段运行"
                             % _lane_reg.label(lane)}, 400)
            return
        # 「按新参数重生成大纲」只对 project 节点有意义；运行期私有键用 cfg 副本注入，
        # 不落 job.config（避免被 /api/job 序列化、或写进产物目录的配置快照）。
        regen_outline = bool(data.get("regen_outline")) and bool(stage_plan) and "project" in stage_plan

        # 必须有小说文本或大纲文件（阶段运行除外：产物已在目录里）
        # P89：codev 不吃小说——它的入参就是剪辑表本身（`codev_edit`），
        # 所以这条门禁对它要放行，否则"表填好了、提交被拒：请提供小说文本"。
        _codev_in = str(data.get("codev_edit") or "").strip()
        if (not novel_text.strip() and not outline_data and not stage_plan
                and not (lane == "codev" and _codev_in)):
            self._send_json({"error": "请提供小说文本或上传 outline.json"}, 400)
            return

        jid = _new_job_id()          # 先取唯一 id，目录名也带上它
        output_dir = data.get("output_dir", "")
        if not output_dir:
            # ★ 秒级时间戳会碰撞：同一秒提交两个任务时，两条 job 指向同一个
            #   run-<ts> 目录，outline/board/frames/report 会被两路流水线写串。
            #   加上 jid 后缀后目录天然唯一；显式传入的目录则靠下面的占用锁把关。
            output_dir = str(PROJECT_ROOT / "output" /
                             ("run-%d-%s" % (int(time.time()), jid)))
        else:
            # ★ 越界防护：前端传来的绝对路径只允许落在项目内（相对路径按 PROJECT_ROOT 拼）。
            #   放在加 jid 后缀之前校验，后缀逻辑仍然只作用于合法的项目内目录。
            _resolved, _dir_err = resolve_output_dir(output_dir)
            if _dir_err:
                self._send_json({"error": _dir_err}, 400)
                return
            output_dir = str(_resolved)
            # ★ 加固：用户手填了「某已完成任务」的目录（里面有别的 jid 的 .jobid），
            #   且不是续跑/阶段运行（resume 或 stage_plan 都是有意的复用）→ 自动
            #   加 -<jid> 后缀另起目录，杜绝误覆盖旧任务成果，保证各任务各用各的。
            _owner = _dir_job_owner(output_dir)
            _reuse_intended = bool(data.get("reuse")) or bool(data.get("resume")) or bool(stage_plan)
            if _owner and _owner != jid and not _reuse_intended:
                output_dir = "%s-%s" % (output_dir.rstrip("/\\"), jid)
        try:
            output_dir = str(Path(output_dir).resolve())
        except Exception:
            pass
        # 存相对路径（供前端拼接 URL），绝对路径供内部使用
        try:
            output_rel = str(Path(output_dir).relative_to(PROJECT_ROOT))
        except ValueError:
            output_rel = output_dir
        _sm["t_dir"] = time.time()
        _sc["t_dir"] = time.thread_time()

        cfg = load_config()
        # 合并请求参数前先留一份全局默认：后面用来判断「前端带来的值是不是
        # 表单被页面刷新重置后的默认值」（见 _inherit_run_params）。
        _glob_cfg = dict(cfg)
        # 入站白名单与持久化白名单必须是同一份。这里原本手抄了一份键列表，
        # 后来加的 aspect_ratio 只进了 _PIPELINE_CFG_KEYS 没进这份手抄表，
        # 结果表单选了 9:16、cfg 里仍是 16:9（_sanitize_cfg 有键、入站没合并），
        # 表现就是「选了竖屏没用」。统一取 server 的那份，以后加键只改一处。
        for k in _PIPELINE_CFG_KEYS:
            if k in data:
                _v = _normalize_lane_enum(k, data[k])
                if _v is not None:
                    cfg[k] = _v
        # 支路默认参数：只补缺省，不覆盖表单显式值
        for _k, _v in _lane_reg.default_cfg(lane).items():
            cfg.setdefault(_k, _v)
        # 镜头配方（P32）：talk_recipe 在这里展开成 talk_motion / talk_zoom / talk_dir，
        # 三个显式值落进 job.config——详情页/续跑/动效指纹都读得到"实际用的什么镜头"。
        # 未知 id 一律 400：静默回落成默认 3% 推拉，用户会以为"选了没生效"，
        # 这正是 aspect_ratio 当年那个坑的同一类。
        _recipe_warns = []
        if lane == "talk":
            try:
                from lanes import recipes as _recipes
                cfg, _rc_note, _recipe_warns = _recipes.expand(cfg)
                if _rc_note:
                    cfg["_recipe_note"] = _rc_note     # 运行时私有键，落库前会被白名单剥掉
            except Exception as _rce:
                self._send_json({"error": str(_rce)}, 400)
                return
        # ── ⑨ 投产闸门：参数一变，旧确认作废（借 drama-skills + printfilm 的报价校验）──
        # 带了 plan_hash 就现场重算比对：改过集数/时长/画幅/模型/段数中任一项 → 409，
        # 前端拿到新 plan 重开清单。配置 require_plan_confirm=true 时不许裸提交。
        # 默认关闭，脚本/Electron 旧入口行为不变；前端新流程总会带 hash。
        _plan_hash = str(data.get("plan_hash") or "").strip()
        if _plan_hash or bool(cfg.get("require_plan_confirm")):
            try:
                import prepare_plan as _pp
                _fresh = _pp.build_plan(data, cfg, load_models(), run_dir=output_dir)
                _pok, _pmsg = _pp.check_confirmed(_plan_hash, _fresh)
            except Exception as _pe:
                # 清单算不出来不该挡住已有流程（宁可放过，也不能让所有任务提交失败）
                _pok, _pmsg, _fresh = True, "", None
                print("   ⚠ 投产清单校验异常，已放行：%s" % str(_pe)[:160])
            if not _pok:
                self._send_json({"error": _pmsg, "need_confirm": True,
                                 "plan": _fresh}, 409)
                return
        # 确认结果落盘：⑨ 开工前拿它比对实际段数，超过确认值就整步停（不再多烧）。
        if _plan_hash and _fresh:
            try:
                os.makedirs(output_dir, exist_ok=True)
                with open(os.path.join(output_dir, ".plan-confirm.json"), "w",
                          encoding="utf-8") as _f:
                    json.dump({"hash": _plan_hash,
                               "segments": int(_fresh.get("segments_total") or 0),
                               "episodes": int(_fresh.get("episodes") or 0),
                               "aspect": _fresh.get("aspect"),
                               "at": time.strftime("%Y-%m-%d %H:%M:%S")},
                              _f, ensure_ascii=False)
            except Exception:
                pass
        # P3-4.1：来源在起任务前就校验，避免“任务已创建、跑到 build_context 才炸”。
        if (str(cfg.get("reuse_from") or "").strip()
                and not (Path(output_dir) / "reuse.json").is_file()):
            try:
                from asset_reuse import validate_reuse_source
                validate_reuse_source(cfg["reuse_from"], output_dir)
            except Exception as _e:
                self._send_json({"error": "复用来源不可用: %s" % _e}, 400)
                return
        if stage_plan:
            cfg["stage_plan"] = stage_plan
            # 阶段运行必须续跑模式：沿用 outline/cast/board 等既有产物，只重跑目标阶段
            resume = True
        else:
            cfg.pop("stage_plan", None)  # config.json 里就算有也别影响全量跑
            resume = bool(data.get("resume"))
        # 步进模式的「尾部跳过抑制」标志在 run_job() 里用 cfg 副本注入，
        # 不写进 job.config（否则会被 /api/job 序列化、也可能落进 run 目录的 config.json）。
        # P43：任务创建/落库/起线程各打一个 epoch。started_at 只到秒，
        # 拿它当起点会把「取任务前」量到 1s 误差，这里改用毫秒真值。
        _sm["t_cfg"] = time.time()
        _sc["t_cfg"] = time.thread_time()
        _tm = {"t_create": time.time()}
        _tc = {"t_create": time.thread_time()}
        job = {
            "id": jid,
            "status": "running",
            "config": cfg,
            "output_dir": output_dir,
            "output_rel": output_rel,
            "steps": [],
            "errors": [],      # 致命错误：只有这类才判任务失败
            "warnings": [],    # 非致命告警：任务算成功，但要让人看见
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "finished_at": None,
            "result": None,
            "last_update": time.time(),   # 看门狗用：最后一次进度更新时间
            "_cancel": False,  # 运行时标记，前端可触发停止
            "fallback_enabled": False,    # 兜底守护：默认关闭，需用户在任务上手动开启
            "fallback_restarts": 0,      # 兜底自动续跑次数（防死循环）
            "stage_plan": list(stage_plan or []),
            "mode": mode,
            "lane": lane,
            # 排队时还没跑到"写 input.txt"那一步，卡片就没标题可看。提交时先记一行稿头，
            # 列表接口在 input.txt 缺失时用它兜底（跑起来后以 input.txt 为准）。
            "script_head": (" ".join((novel_text or "").split())[:46] if lane == "talk"
                            else (_codev_head(cfg) if lane == "codev" else "")),
        }
        # 配方的代价（比如 5% 幅度会裁掉贴边文字）必须在任务卡上就看得见，
        # 不能等出片后才发现字被切了。这里只记一条，不阻断。
        # 另存一份 `_pre_warnings`：任务收尾时 `job["warnings"]` 会被 result 整体覆盖，
        # 只写进 warnings 的话跑完就没了（实测 run B 只剩 2 条告警）。
        _pre_w = ["镜头配方: %s" % _w for _w in _recipe_warns]
        job["_pre_warnings"] = list(_pre_w)
        job["warnings"].extend(_pre_w)
        # P38：轻剪辑是唯一"先体检、可能被硬拦、还能选择仍然提交"的支路。
        # 体检那一刻说的话必须留下原件 —— 跑完才有东西可对账，否则详情页只能复述
        # 产物，永远无法回答"它当时说要覆盖成片，到底覆盖了没有"。
        # 快照只存判断与数字，不存文件内容；取不到就记 error，绝不因此挡住提交。
        if lane == "cut":
            try:
                from handlers_lanes import _precheck as _precheck_cut
                _pk = _precheck_cut("cut", output_dir, {
                    "cut_src": cfg.get("cut_src") or "",
                    "cut_edits": cfg.get("cut_edits") or "",
                })
                _plan = _pk.get("plan") or {}
                _fpath = Path(output_dir) / "final" / "E01.mp4"
                _prev_final = None
                if _fpath.is_file():
                    _st = _fpath.stat()
                    _prev_final = {"bytes": _st.st_size,
                                   "mtime": round(_st.st_mtime, 3)}
                job["precheck"] = {
                    "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "verdict": _pk.get("verdict"),
                    "title": _pk.get("title"),
                    "hint": _pk.get("hint"),
                    "alerts": [{"level": a.get("level"), "text": a.get("text"),
                                "gate": bool(a.get("gate"))}
                               for a in (_pk.get("alerts") or [])],
                    "facts": [{"label": f.get("label"), "brief": f.get("brief")}
                              for f in (_pk.get("facts") or [])],
                    "predict": {"text": (_pk.get("predict") or {}).get("text"),
                                "est_text": (_pk.get("predict") or {}).get("est_text"),
                                "est_sec": (_pk.get("predict") or {}).get("est_sec")},
                    "plan": {k: _plan.get(k) for k in
                             ("src", "src_name", "src_dur", "src_audio",
                              "seg", "want_sec", "edits", "err")},
                    "prev_final": _prev_final,
                }
            except Exception as _pce:
                job["precheck"] = {"error": str(_pce)[:200],
                                   "at": time.strftime("%Y-%m-%d %H:%M:%S")}
            # 任务表只存固定那几列（jobdb 里没有 precheck 列），重启后内存里就没有了。
            # 所以同时落一份到产出目录：详情页优先读内存，读不到读这个文件（P38）。
            try:
                os.makedirs(output_dir, exist_ok=True)
                with open(os.path.join(output_dir, "precheck.json"), "w",
                          encoding="utf-8") as _pf:
                    json.dump(job["precheck"], _pf, ensure_ascii=False, indent=1)
            except Exception as _pfe:
                print("   ⚠ 体检快照落盘失败（不影响提交）：%s" % str(_pfe)[:120])
        conflict_msg = ""
        conflict_status = 409
        _sm["t_precheck"] = time.time()
        _sc["t_precheck"] = time.thread_time()
        queue_me = False       # 支路名额已满：收下任务，但状态先挂 queued
        queue_note = ""
        _cap = 0               # 生效的并发上限（0 = 不设限），run_job 里排队时要用
        _sm["t_lock"] = time.time()
        _sc["t_lock"] = time.thread_time()
        with jobs_lock:
            # ★ 目录独占：不同 jid 一律拒绝，包括「显式传入一个正在跑的
            #   output_dir」「六步向导在主任务没结束时又发起单步重跑」。
            #   占用检查与登记必须在同一把锁内完成，避免检查完被别人抢先。
            _conf = _run_conflicts(output_dir, jid)
            if _conf:
                conflict_msg = ("产出目录正被任务 %s 占用，请等它结束或改用新目录"
                                % _conf)
            else:
                # 并发闸门。drama 仍按全局上限直接 429（旧行为，一条片就吃满网关/CPU）；
                # 支路（talk / reverse）是"批量出片"场景，被 429 顶回去等于没有批量，
                # 所以改成**排队**：先收下、状态 queued、等有名额了自己起来。
                try:
                    _max_jobs = int(cfg.get("max_concurrent_jobs") or 0)
                except (TypeError, ValueError):
                    _max_jobs = 0
                _lane_caps = cfg.get("max_concurrent_lanes") or {}
                if isinstance(_lane_caps, dict) and lane in _lane_caps:
                    try:
                        _cap = int(_lane_caps.get(lane) or 0)
                    except (TypeError, ValueError):
                        _cap = _max_jobs
                if _cap > 0:
                    # 按"同支路在跑"计数：drama 1 条占满不该挡住 talk 的第 2 条。
                    _running = sum(
                        1 for _j in jobs.values()
                        if _j.get("status") == "running"
                        and (_j.get("lane") or "drama") == lane
                        and (_j.get("_thread") is None or _job_worker_alive(_j)))
                    if _running >= _cap:
                        if lane == "drama":
                            conflict_msg = (
                                "当前已有 %d 个任务在跑（上限 %d），请等它结束再开新任务；"
                                "可在配置页把 max_concurrent_jobs 设为 0 关闭闸门"
                                % (_running, _cap))
                            conflict_status = 429
                        else:
                            queue_me = True
                            queue_note = ("%s 已有 %d 个任务在跑（上限 %d），本任务排队等待"
                                          % (lane, _running, _cap))
                if not conflict_msg:
                    _ok, _msg = acquire_run(output_dir, jid,
                                            "全链路" if not stage_plan else "六步向导单步")
                    if not _ok:
                        conflict_msg = _msg
                    else:
                        # 沿用已有产出目录 = 分步任务/续跑任务，挂到该目录的主任务下；
                        # 全新目录才是主任务。必须在锁内判定，避免两次启动互相抢主。
                        parent_id, run_kind = _resolve_parent(output_rel, stage_plan)
                        job["parent_id"] = parent_id
                        job["run_kind"] = run_kind if parent_id else "main"
                        # 同一 run 的各阶段必须用同一套参数（尤其单集时长）：表单被页面
                        # 刷新重置后静默回落成全局默认值，会把 90 秒的任务改成 120 秒。
                        # 在这里以主任务实际用的参数为基线纠正（job["config"] 是 cfg 的
                        # 同一份引用，随后 _save_job 会把纠正后的值落盘）。
                        _run_seed = {}
                        try:
                            # 父任务在内存里也可能缺这几个键（老记录）；产出目录的
                            # run.json 才是这个 run 创建时落盘的真值，作为最终兜底。
                            import run_params as _rp
                            _run_seed = (_rp.snapshot(output_dir) or {}).get("cfg") or {}
                        except Exception:
                            _run_seed = {}
                        # 只有 drama 才继承父任务的「集数/单集时长/画幅」——口播支路
                        # 吃这套参数会把 120 秒单集时长当成硬约束（2026-11 踩过的坑）。
                        if lane == "drama":
                            _inherit_run_params(cfg, data, parent_id, _glob_cfg,
                                                fallback_cfg=_run_seed)
                        if queue_me:
                            job["status"] = "queued"
                            job["queue_note"] = queue_note
                            job["queued_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                            # 提交顺序即出片顺序：序号在锁内、入 jobs 之前定下
                            job["queue_seq"] = _next_queue_seq(jobs)
                        _tm["t_presave"] = time.time()   # P43：参数/冲突检查走完，准备落库
                        _tc["t_presave"] = time.thread_time()
                        jobs[jid] = job
                        _save_job(jid, job)
                        _tm["t_saved"] = time.time()   # P43：落库入列的毫秒真值
                        _tc["t_saved"] = time.thread_time()
        if conflict_msg:
            self._send_json({"error": conflict_msg, "conflict": True}, conflict_status)
            return

        # 异步执行
        def _wait_for_slot():
            """排队等名额：同支路在跑数 < 上限，且排在前面的人都已让开，才放行。

            排队期间状态一直是 queued（不是 running）：看门狗只巡检 running，
            不会把"排队中"误判成卡死；这里仍定期刷 last_update 并检查取消，
            用户点停止能立刻退出，不会等到自己排到才响应。

            FIFO 靠 queue_seq：名额空出来时，只有**队首**能进（_ahead == 0），
            否则继续等。取消/超时失败的任务状态已不是 queued，会自动让位，
            不会把后面的人堵死。
            """
            while True:
                with jobs_lock:
                    if jid not in jobs:
                        return False
                    if job.get("_cancel"):
                        return False
                    _alive = sum(
                        1 for _j in jobs.values()
                        if _j is not job and _j.get("status") == "running"
                        and (_j.get("lane") or "drama") == lane
                        and (_j.get("_thread") is None or _job_worker_alive(_j)))
                    _ahead = _queue_ahead(jobs, jid, lane)
                if _alive < _cap and _ahead == 0:
                    return True
                with jobs_lock:
                    if jid in jobs:
                        job["last_update"] = time.time()
                        job["queue_ahead"] = _ahead
                        job["queue_pos"] = _ahead + max(0, _alive - _cap) + 1
                        _save_job(jid, job)
                time.sleep(1.0)

        def run_job():
            _tmark("run_job 进入", jid)
            # P42：把「任务开始 → 进入 run_lane」摊开。三个时间戳只在本函数里传，
            # 不进 job 记录，也不落盘（避免给 jobs.db 加字段）。
            _pre_marks = {"t_entry": time.time(), "t_create": _tm.get("t_create"),
                          "t_presave": _tm.get("t_presave"),
                          "t_saved": _tm.get("t_saved"), "t_thread": _tm.get("t_thread")}
            if queue_me:
                if not _wait_for_slot():
                    with jobs_lock:
                        if jid in jobs and job.get("status") == "queued":
                            job["status"] = "cancelled"
                            job["errors"] = ["排队时被取消"]
                            job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                            _save_job(jid, job)
                    _clear_active_procs(jid)
                    release_run(output_dir, jid)
                    return
                with jobs_lock:
                    _gone = jid not in jobs
                    _cancelled = bool(job.get("_cancel"))
                    if not _gone and not _cancelled:
                        job["status"] = "running"
                        job.pop("queue_note", None)
                        job.pop("queue_pos", None)
                        job["last_update"] = time.time()
                        _save_job(jid, job)
                if _gone or _cancelled:
                    with jobs_lock:
                        if not _gone and job.get("status") == "queued":
                            job["status"] = "cancelled"
                            job["errors"] = ["排队时被取消"]
                            job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                            _save_job(jid, job)
                    _clear_active_procs(jid)
                    release_run(output_dir, jid)
                    return
            # 运行期参数用副本：_step_mode 只给 Runner 看，不进 job.config / 产物目录。
            _pre_marks["t_slot"] = time.time()
            _run_cfg = dict(cfg)
            if mode == "step":
                _run_cfg["_step_mode"] = True
            if regen_outline:
                _run_cfg["_regen_outline"] = True

            def cb(steps):
                with jobs_lock:
                    if jid not in jobs:
                        return
                    job["steps"] = steps
                    job["last_update"] = time.time()
                    _save_job(jid, job)
            try:
                _tmark("run_lane 调用", jid)
                # P47：锚点从「组装任务」提前到「请求进门」。
                # 以前 job_start=t_create，于是 pre_entry 只量到 t_create 之后那几十毫秒；
                # talk 的校验支路（语音引擎首次探测）动辄几秒到几十秒，全都落在锚点之前，
                # 结果同一行里写着「提交期 66ms → 校验 31.4s」，自相矛盾。
                # 改用 t_req 后，pre_entry 正好是「从收请求到进入 run_lane」，
                # 与提交期十段同一段区间，两份证据能对上账。
                _boot_start = _sm.get("t_req") or _tm.get("t_create") or _ts_job(job.get("started_at"))
                _pre_marks["t_call"] = time.time()
                result = run_lane(lane, novel_text, output_dir, _run_cfg, outline_data, progress_callback=cb, resume=resume, job_id=jid, job_start=_boot_start, boot_marks=_pre_marks)
                _tmark("run_lane 返回", jid)
                with jobs_lock:
                    if jid not in jobs:
                        return
                    if job.get("_stalled"):
                        # 已被看门狗判定为卡死并强制终止：保持 error，不要被 worker 收尾覆盖成 done/cancelled
                        job["status"] = "error"
                        if not job.get("errors"):
                            job["errors"] = ["任务被看门狗判定为卡死并已强制终止"]
                        job["finished_at"] = job.get("finished_at") or time.strftime("%Y-%m-%d %H:%M:%S")
                        job["last_update"] = time.time()
                        _save_job(jid, job)
                        return
                    if job.get("_cancel"):
                        job["status"] = "cancelled"
                        job["errors"] = ["用户已取消"]
                        job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                        _save_job(jid, job)
                        return
                    job["steps"] = result.get("steps", [])
                    job["warnings"] = result.get("warnings", [])
                    # 提交期就确定的告警（配方的代价等）在收尾时并回来：
                    # result 里没有它们，直接覆盖会让"5% 会裁边"这条跑完就消失。
                    for _pw in (job.pop("_pre_warnings", None) or []):
                        if _pw not in job["warnings"]:
                            job["warnings"].insert(0, _pw)
                    # 只有 errors（致命）非空才算失败；warnings 只做提醒。
                    # 以前任何一处非致命失败（单个角色卡出图失败、某集视频段超时）都会
                    # 把整个任务判失败，用户看到「失败」但 90% 产物其实是好的。
                    if result.get("errors"):
                        job["status"] = "error"
                        job["errors"] = result["errors"]
                    else:
                        job["status"] = "done"
                    job["result"] = result
                    job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    job["last_update"] = time.time()
                    _save_job(jid, job)
            except SystemExit as e:
                # SystemExit 不属于 Exception。WorkBuddy 的 safe-delete 守卫用它表达
                # 「删除需要确认」，一旦在流水线里触发就会跳过下面的 except Exception，
                # 整个 job 线程静默退出 → 任务永远挂在 running、没有任何 traceback。
                # 这里显式接住，落成 error，让用户看得见「哪一步出的问题」。
                _sys_msg = "流水线被安全守卫中断（SystemExit）: %s" % str(e)[:200]
                try:
                    _log_pipeline_error(jid, output_dir, _sys_msg)
                except Exception:
                    pass
                with jobs_lock:
                    if jid in jobs:
                        job["status"] = "error"
                        job["errors"] = [_sys_msg]
                        job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                        job["last_update"] = time.time()
                        try:
                            _save_job(jid, job)
                        except Exception:
                            pass
            except Exception as e:
                import traceback as _tb
                _tb_text = "".join(_tb.format_exception(type(e), e, e.__traceback__))
                # 堆栈写进本任务自己的目录，全局日志只留一行索引：
                # 多任务同时异常时不再把所有堆栈交错混进同一个文件。
                _log_pipeline_error(jid, output_dir, _tb_text)
                with jobs_lock:
                    if jid not in jobs:                        return
                    if job.get("_stalled"):
                        # 看门狗已判「长时间无进度=卡死」并强制终止：保持 error + 它写入的
                        # 「已 N 分钟没有任何进度更新」真实原因。看门狗杀子进程会置 _cancel，
                        # 若落到下面 _cancel 分支就会覆盖成 cancelled/「用户已取消」，
                        # 误导用户以为是自己点了停止（f21296b7 的 ⑩ 漂移检测正是此坑）。
                        # 正常收尾分支 2774 早有同样保护，这里 except 路径此前漏了。
                        job["status"] = "error"
                        if not job.get("errors"):
                            job["errors"] = ["任务被看门狗判定为卡死并已强制终止"]
                    elif job.get("_cancel") or isinstance(e, _PipelineCancelled):
                        # 用户停止（_cancel 标记 / 填充循环抛出的取消异常）→ 落 cancelled，
                        # 不能进下面的 error 分支把状态又翻成失败。
                        job["status"] = "cancelled"
                        job["errors"] = ["用户已取消"]
                    else:
                        job["status"] = "error"
                        job["errors"] = [str(e)]
                        job["traceback"] = _tb_text[-4000:]
                    job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    _save_job(jid, job)
            finally:
                _clear_active_procs(jid)
                release_run(output_dir, jid)

        _deleted = False
        with jobs_lock:
            if jid in jobs:
                _th = threading.Thread(target=run_job, daemon=True)
                job["_thread"] = _th   # 看门狗据此判断线程是否还活着（不落盘）
            else:
                _deleted = True
        if _deleted:
            release_run(output_dir, jid)
            self._send_json({"error": "任务记录已被删除"}, 409)
            return
        # P43：先打点再 start——worker 线程可能立刻跑起来读 _tm，
        # 放在 start 之后就成了竞态（读到 None，退回两段式）。
        _tm["t_thread"] = time.time()
        _sc["t_thread"] = time.thread_time()
        _th.start()
        # 注意：这里绝不能再来一次 Thread(...).start()——之前多了一行，
        # 每个任务会被跑两遍（双倍 LLM 调用、两路同时写同一 output 目录、进度互相覆盖）。
        try:
            import submit_timing as _stm
            _sm.update(_tm)
            _sc.update(_tc)
            _end = time.time()
            _end_cpu = time.thread_time()
            _ms = _stm.breakdown(_sm, end=_end, lane=lane)
            # P45：明细随任务落盘（产出目录 .submit.json），不看开关——用户点开
            # 这条任务的时间账时，本来就该看得到「体检 0.9s / 落库 1ms」。
            # P49：连预热状态一起落（这条任务是冷跑的，还是启动时已预热过）。
            _wsnap = {}
            try:
                from lanes import boot as _bootmod
                _wsnap = _bootmod.warm_snapshot()
            except Exception:
                _wsnap = {}
            _stm.record(output_dir, jid, _sm, _sc, end=_end, end_cpu=_end_cpu, lane=lane,
                        warm=_wsnap)
            _stm.mark(jid, _ms,
                      total=_stm.total_ms(_sm, end=_end), lane=lane,
                      cpu_ms=_stm.breakdown_cpu(_sc, end=_end_cpu, lane=lane))
        except Exception:
            pass
        self._send_json({"id": jid, "status": "queued" if queue_me else "running",
                         **({"queue_note": queue_note} if queue_me else {})})
        return

    def _h_get_doc(self, ctx):
        """读取 run 内的大纲/剧本原文，给编辑器弹窗用。

        GET /api/doc?output_rel=output/run-xxx&kind=script|outline
        只读；不做任何自动改写。
        """
        kind = _q1(ctx.qs, "kind", "script")
        try:
            _rel, base = _resolve_doc_base(_q1(ctx.qs, "output_rel"))
            result = doc_editor.read_doc(base, kind)
            result["output_rel"] = _rel
        except DocError as e:
            self._send_json({"error": str(e)}, e.status)
            return
        except Exception as e:
            self._send_json({"error": "读取失败: %s" % str(e)[:200]}, 500)
            return
        self._send_json(result)

    def _h_post_doc_save(self, ctx):
        """保存大纲/剧本：备份旧稿 → 可选过质量门 → 原子写回 → 只打过期标记。

        POST /api/doc/save
          { output_rel: "output/run-xxx", kind: "script"|"outline",
            content: "<完整 JSON 文本>", force: false }
        不自动重跑任何步骤；force=true 仅在用户明确接受「质量门未过」时使用。
        """
        data = ctx.data or {}
        kind = str(data.get("kind") or "script")
        content = data.get("content")
        force = bool(data.get("force"))
        try:
            rel, base = _resolve_doc_base(data.get("output_rel"))
            if not isinstance(content, str):
                raise DocError("content 必须是字符串", 400)
            with jobs_lock:
                busy = any(j.get("output_rel") == rel and j.get("status") == "running"
                           for j in jobs.values())
            if busy:
                raise DocError("该 run 正在生成中，请等任务结束后再保存", 409)
            result = doc_editor.save_doc(base, kind, content, force=force)
            result["output_rel"] = rel
        except DocValidationError as e:
            self._send_json({"error": str(e), "validation": e.detail,
                             "need_force": True}, e.status)
            return
        except DocError as e:
            self._send_json({"error": str(e)}, e.status)
            return
        except SystemExit:
            self._send_json({"error": "写回被系统守卫拦截，原文件未改动"}, 500)
            return
        except Exception as e:
            self._send_json({"error": "保存失败: %s" % str(e)[:240]}, 500)
            return
        self._send_json(result)

    def _h_post_staging_save(self, ctx):
        """站位报告里的「保存到任务」：把页面拖拽后的 staging.json 写回 run 目录。

        POST /api/staging/save
          { output_rel: "output/run-xxx", staging: {...} }
        output_rel 是报告页从自身 /api/output/ URL 反推出的 run 目录相对路径。
        写回后立刻重渲染 staging-report.html，让报告内嵌的 ORIGINAL 基准与文件一致
        ——否则新标签打开还是旧报告、localStorage 的脏标记 KEY 也对不上。
        原子替换（os.replace）规避 WorkBuddy safe-delete 守卫；失败不动原文件。
        """
        data = ctx.data or {}
        rel = str(data.get("output_rel") or "").strip().replace("\\", "/")
        staging = data.get("staging")
        if not rel:
            self._send_json({"error": "需要 output_rel"}, 400)
            return
        if ".." in rel.split("/") or rel.startswith("/"):
            self._send_json({"error": "非法路径"}, 400)
            return
        if not isinstance(staging, dict) or not isinstance(staging.get("scenes"), list):
            self._send_json({"error": "staging 数据不合法（缺少 scenes 数组）"}, 400)
            return
        base = (Path(PROJECT_ROOT) / rel).resolve()
        if not _is_within(base, Path(PROJECT_ROOT)) or not base.is_dir():
            self._send_json({"error": "产出目录不存在或越权"}, 403)
            return
        staging_file = base / "staging" / "staging.json"
        report_file = base / "staging" / "staging-report.html"
        if not staging_file.is_file():
            self._send_json({"error": "staging.json 不存在，无法保存"}, 400)
            return
        # 原子写：临时文件 + os.replace。绝不先删（safe-delete 守卫会 raise SystemExit）。
        tmp = staging_file.with_name("staging.save-%s.tmp" % uuid.uuid4().hex[:8])
        try:
            tmp.write_text(json.dumps(staging, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(str(tmp), str(staging_file))
        except SystemExit:
            self._send_json({"error": "写回被系统守卫拦截，原文件未改动"}, 500)
            return
        except Exception as e:
            self._send_json({"error": "写回失败: %s" % str(e)[:200]}, 500)
            return
        # 重渲染报告：让内嵌原始数据和「已保存」基准刷新。失败不影响已写回的 json，
        # 只提示用户重开报告可能仍是旧基准（下次跑⑧报告步骤会重渲染）。
        rd = "已保存到 staging.json"
        try:
            env = os.environ.copy()
            env["SHUOHAO_SKILLS_DIR"] = str(SKILLS_DIR)
            r = subprocess.run(
                [NODE, str(SKILLS_DIR / "novel-staging" / "scripts" / "novel-staging.mjs"),
                 "render", str(staging_file), "--html"],
                cwd=str(base), env=env, capture_output=True, text=True, timeout=120)
            if r.returncode == 0 and r.stdout.strip():
                rtmp = report_file.with_name("staging-report-%s.tmp" % uuid.uuid4().hex[:8])
                rtmp.write_text(r.stdout, encoding="utf-8")
                os.replace(str(rtmp), str(report_file))
                rd += "，报告已刷新"
            else:
                rd += "（报告刷新失败，重开页面可能仍是旧内容）"
        except Exception:
            rd += "（报告刷新失败，重开页面可能仍是旧内容）"
        self._send_json({"ok": True, "msg": rd})
        return

    def _h_post_storyboard_save(self, ctx):
        """分镜画布「写回 storyboard」：把连边改序后的完整 board.json 写回 run 目录。

        POST /api/storyboard/save
          { output_rel: "output/run-xxx", board: {source, episodes:[...]}, order: [ids] }
        - 只改镜头先后顺序与 segment 完整内容（cuts/dlg/cameraPosition 等原样写回），
          不重算关键帧、不改视频；镜头内容若前端已编辑，一并落盘。
        - 原子替换（os.replace）规避 WorkBuddy safe-delete 守卫；失败不动原文件。
        - 写回后重渲染第⑧步报告（分镜/方位/汇总），让报告与 board.json 一致。
        - 有 job 正在跑该 run 时拒绝写回，避免与流水线 worker 抢写。
        """
        data = ctx.data or {}
        rel = str(data.get("output_rel") or "").strip().replace("\\", "/")
        board = data.get("board")
        order = data.get("order")
        if not rel:
            self._send_json({"error": "需要 output_rel"}, 400)
            return
        if ".." in rel.split("/") or rel.startswith("/"):
            self._send_json({"error": "非法路径"}, 400)
            return
        if not isinstance(board, dict) or not isinstance(board.get("episodes"), list):
            self._send_json({"error": "board 数据不合法（缺少 episodes 数组）"}, 400)
            return
        if order is not None and not isinstance(order, list):
            self._send_json({"error": "order 必须是数组"}, 400)
            return
        base = (Path(PROJECT_ROOT) / rel).resolve()
        if not _is_within(base, Path(PROJECT_ROOT)) or not base.is_dir():
            self._send_json({"error": "产出目录不存在或越权"}, 403)
            return
        board_file = base / "storyboard" / "board.json"
        if not board_file.is_file():
            self._send_json({"error": "board.json 不存在，无法保存"}, 400)
            return
        # 段数与 id 完整性护栏：写回不能丢镜头（前端 applyOrderToBoard 已有同样护栏）。
        try:
            old = json.loads(board_file.read_text(encoding="utf-8"))
        except Exception as e:
            self._send_json({"error": "读取原 board.json 失败: %s" % str(e)[:120]}, 500)
            return
        old_ids = [s.get("id") for e in (old.get("episodes") or []) for s in (e.get("segments") or [])]
        new_ids = [s.get("id") for e in board["episodes"] for s in (e.get("segments") or []) if isinstance(s, dict)]
        if len(old_ids) != len(new_ids) or set(old_ids) != set(new_ids):
            self._send_json({"error": "段数或镜头 id 不一致，拒绝写回（防止丢镜头）"}, 400)
            return
        # 正在跑该 run 的任务拒绝写回，避免 worker 与本端点抢写 board.json。
        with jobs_lock:
            busy = any(j.get("output_rel") == rel and j.get("status") == "running"
                       for j in jobs.values())
        if busy:
            self._send_json({"error": "该 run 正在生成中，请等任务结束后再写回"}, 409)
            return
        # 原子写：临时文件 + os.replace，绝不先删（safe-delete 守卫会 raise SystemExit）。
        tmp = board_file.with_name("board.save-%s.tmp" % uuid.uuid4().hex[:8])
        try:
            tmp.write_text(json.dumps(board, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(str(tmp), str(board_file))
        except SystemExit:
            self._send_json({"error": "写回被系统守卫拦截，原文件未改动"}, 500)
            return
        except Exception as e:
            self._send_json({"error": "写回失败: %s" % str(e)[:200]}, 500)
            return
        # 受影响资产清单：diff 写回前后 board，告诉用户哪些集要重拼合集、哪些段
        # 因镜头内容变化要重出关键帧+视频。纯换序只触发重拼（资产按 seg id 命名，
        # 不受顺序影响）。清单先落盘，报告渲染器再读它出顶部面板。
        impact = None
        try:
            impact = compute_writeback_impact(old, board, base / "frames")
            (base / "storyboard" / "writeback-impact.json").write_text(
                json.dumps(impact, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        except Exception as e:
            sys.stderr.write("storyboard impact 分析失败（不影响写回）: %s\n" % str(e)[:200])
        # 重渲染第⑧步报告：分镜报告、方位报告、汇总总报告都跟着新顺序刷新。
        rd = "已保存到 board.json"
        try:
            env = os.environ.copy()
            _render_run_reports(base, steps=None, tag="⑧报告·画布写回后", env=env)
            rd += "，报告已刷新"
        except Exception as e:
            rd += "（报告刷新失败，下次跑⑧报告会重渲染: %s）" % str(e)[:80]
        # 响应回带摘要，画布按钮旁直接显示「N 集需重拼 / M 段需重出」。
        resp = {"ok": True, "msg": rd, "order": order}
        if impact:
            resp["impact"] = {
                "summary": impact.get("summary"),
                "actions": impact.get("actions"),
                "file": "storyboard/writeback-impact.json",
            }
        self._send_json(resp)
        return

    def _h_post_reconcat(self, ctx):
        """按画布写回的影响清单，只重拼指定集的合集视频（不重出关键帧/单段视频）。

        POST /api/reconcat
          { output_rel: "output/run-xxx", episodes: [1, 3] }
        - 只调 ⑪ concatenate_episode_videos(only_eps=..., keep_other_manifest=True)，
          其他集的 episodes.json 清单与视频不动。
        - 同步执行（ffmpeg 重拼一条集通常几秒到几十秒），返回每集状态。
        - 有 job 正在跑该 run 时拒绝（409），避免与流水线 worker 抢写 episodes.json。
        - 重拼成功后清掉清单里对应的 reconcat action（regen action 保留，等视频重出）。
        """
        data = ctx.data or {}
        rel = str(data.get("output_rel") or "").strip().replace("\\", "/")
        episodes = data.get("episodes")
        if not rel:
            self._send_json({"error": "需要 output_rel"}, 400)
            return
        if ".." in rel.split("/") or rel.startswith("/"):
            self._send_json({"error": "非法路径"}, 400)
            return
        if not isinstance(episodes, list) or not episodes:
            self._send_json({"error": "需要 episodes 数组（要重拼的集号）"}, 400)
            return
        eps = []
        for x in episodes:
            try:
                iv = int(x)
            except (TypeError, ValueError):
                self._send_json({"error": "集号必须是整数: %s" % x}, 400)
                return
            if iv not in eps:
                eps.append(iv)
        base = (Path(PROJECT_ROOT) / rel).resolve()
        if not _is_within(base, Path(PROJECT_ROOT)) or not base.is_dir():
            self._send_json({"error": "产出目录不存在或越权"}, 403)
            return
        board_file = base / "storyboard" / "board.json"
        if not board_file.is_file():
            self._send_json({"error": "board.json 不存在，无法重拼"}, 400)
            return
        with jobs_lock:
            busy = any(j.get("output_rel") == rel and j.get("status") == "running"
                       for j in jobs.values())
        if busy:
            self._send_json({"error": "该 run 正在生成中，请等任务结束后再重拼"}, 409)
            return
        cfg = load_config()
        steps = []
        try:
            concatenate_episode_videos(str(board_file), base / "frames", cfg,
                                       steps=steps, only_eps=eps, keep_other_manifest=True)
        except Exception as e:
            self._send_json({"error": "重拼失败: %s" % str(e)[:200]}, 500)
            return
        ep_steps = [{"name": s.get("name"), "status": s.get("status"),
                     "stdout": (s.get("stdout") or "")[:200],
                     "stderr": (s.get("stderr") or "")[:200]}
                    for s in steps if "合集" in str(s.get("name") or "")]
        # 清掉已处理的 reconcat action，regen action 留着（视频还没重出）。
        impact_file = base / "storyboard" / "writeback-impact.json"
        impact_left = None
        try:
            if impact_file.is_file():
                doc = json.loads(impact_file.read_text(encoding="utf-8"))
                doc["actions"] = [a for a in (doc.get("actions") or [])
                                  if not (a.get("kind") == "reconcat" and a.get("ep") in eps)]
                doc["summary"]["reconcat_eps"] = [e for e in (doc.get("summary", {}).get("reconcat_eps") or [])
                                                   if e not in eps]
                doc["summary"]["unchanged"] = not doc["actions"]
                impact_file.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                impact_left = doc.get("summary")
        except Exception as e:
            sys.stderr.write("reconcat 清理 impact 失败（不影响重拼结果）: %s\n" % str(e)[:160])
        # 重渲染报告：让总报告的「待重拼」面板反映最新状态。
        try:
            _render_run_reports(base, steps=None, tag="⑧报告·重拼后", env=os.environ.copy())
        except Exception as e:
            sys.stderr.write("reconcat 重渲染报告失败: %s\n" % str(e)[:160])
        self._send_json({"ok": True, "episodes": eps, "steps": ep_steps,
                         "impact": impact_left, "msg": "已重拼指定集合集"})
        return

    def _h_post_upload_docx(self, ctx):
        body, content_type, data = ctx.body, ctx.content_type, ctx.data
        boundary = None
        if "boundary=" in content_type:
            boundary = content_type.split("boundary=", 1)[1].strip('"')
        if not boundary:
            self._send_json({"error": "缺少 boundary"}, 400)
            return
        # 解析 multipart
        parts = body.split(b"--" + boundary.encode())
        file_data = None
        filename = "upload.docx"
        for part in parts:
            if b"\r\n\r\n" in part:
                headers, data = part.split(b"\r\n\r\n", 1)
                # 提取文件名
                for h in headers.decode("latin-1").split("\n"):
                    if "filename=" in h:
                        filename = h.split("filename=", 1)[1].strip().strip('"\'')
                # 去除尾部边界标记
                if data.endswith(b"\r\n"):
                    data = data[:-2]
                if len(data) > 100:
                    file_data = data
                    break
        if not file_data:
            self._send_json({"error": "未找到文件数据"}, 400)
            return
        if not filename.lower().endswith(".docx"):
            self._send_json({"error": "仅支持 .docx 文件"}, 400)
            return
        result = parse_docx(file_data)
        if result["ok"]:
            self._send_json({"ok": True, "content": result["content"], "filename": filename})
        else:
            self._send_json(result, 500)
        return
