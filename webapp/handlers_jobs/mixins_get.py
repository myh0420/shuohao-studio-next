"""handlers_jobs/mixins_get.py — 读取族 handler（任务 / 分镜 / 道具 / 静态文件）（P189 从 Jobs_Mixin 拆出）。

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


class JobsGetMixin:
    def _h_get_job(self, ctx):
        m = ctx.m
        jid = m.group(1)
        with jobs_lock:
            job = _deps.jobs.get(jid)
            if not job:
                parent = None
                children = []
                sibling_count = 0
            else:
                pid = job.get("parent_id") or ""
                p = _deps.jobs.get(pid)
                parent = ({"id": pid, "status": p.get("status", ""),
                           "started_at": p.get("started_at", ""),
                           "run_kind": _job_tree_meta(p)["run_kind"]} if p else None)
                # 详情要能看到「整棵子树」，不是只看直接一层：分步/续跑任务可能又挂了新的
                # 分步/续跑。BFS 保证父在子前、按开始时间升序；seen 防脏数据成环，depth 供前端缩进。
                children = []
                seen = {jid}
                queue = [(jid, 0)]
                all_items = sorted(_deps.jobs.items(),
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
                sibling_count = sum(1 for cid, c in _deps.jobs.items()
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
            job = _deps.jobs.get(jid)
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
            job = _deps.jobs.get(jid)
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
            job = _deps.jobs.get(jid)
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
            job = _deps.jobs.get(jid)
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
            job = _deps.jobs.get(jid)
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
            job = _deps.jobs.get(jid)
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
            for j in _deps.jobs.values():
                pid = j.get("parent_id") or ""
                if pid:
                    child_count[pid] = child_count.get(pid, 0) + 1
            # 锁内只做引用拷贝（浅拷贝列表，元素还是同一个 dict）：锁外读
            # status/finished_at 时不会再被 worker 改到一半，也不需要拿锁。
            _jobs_by_id = {jid: dict(j) for jid, j in _deps.jobs.items()}
            result = []
            for jid, j in _deps.jobs.items():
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
        _idx = list_view.load(_deps.JOBS_DIR)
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
                    _keep_rels = {(j.get("output_rel") or "") for j in _deps.jobs.values()}
                    list_view.prune(_idx, _keep_rels)
                    # P170：两个新索引跟着同一份集合剪（任务/目录删了，账也要走）。
                    try:
                        cover_index.prune(_keep_rels)
                        alive_index.prune(set(_deps.jobs.keys()))
                    except Exception:
                        pass
                _write_ok = list_view.save(_deps.JOBS_DIR, _idx)
            except Exception:
                _write_ok = False
        _write_ms = (time.time() - _t_write) * 1000.0
        # P80：把这次取数的口径记进滚动账 `.jobs/list_scope.jsonl`。记的是
        # **全表**的支路分布（by_lane）与本次返回行数，这样"列表怎么突然少了"
        # 能立刻分出两种原因：scope 换了（账里的 scope 变了、by_lane 没变），
        # 还是数据变了（by_lane 跟着变）。
        lane_scope.journal(_deps.JOBS_DIR, "jobs.list", _lane_scope, len(result),
                           ms=(time.time() - _t_jobs) * 1000.0,
                           extra={"all": len(_jobs_by_id),
                                  "ua": _ua_tag(self),
                                  "by_lane": lane_scope.count_by_lane(_jobs_by_id)})
        _log_lines, _log_cap = lane_scope.journal_state(_deps.JOBS_DIR)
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
        lines, cap = lane_scope.journal_state(_deps.JOBS_DIR)
        self._send_json({
            "items": lane_scope.read_journal(_deps.JOBS_DIR, n),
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
