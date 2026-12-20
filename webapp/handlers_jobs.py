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
    run_pipeline,
    subprocess,
    sys,
    threading,
    time,
    uuid,
)

import doc_editor
from doc_editor import DocError, DocValidationError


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
        with jobs_lock:
            res = _delete_jobs_cascade(ids, clear_all=clear_all)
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
        qs = ctx.qs
        with_steps = (qs.get("with_steps", ["0"])[0] or "0") not in ("0", "", "false")
        with jobs_lock:
            child_count = {}
            for j in jobs.values():
                pid = j.get("parent_id") or ""
                if pid:
                    child_count[pid] = child_count.get(pid, 0) + 1
            result = []
            for jid, j in jobs.items():
                rel = j.get("output_rel", "")
                item = {
                    "id": jid,
                    "status": j["status"],
                    "output": rel,
                    "started_at": j.get("started_at", ""),
                    "finished_at": j.get("finished_at", ""),
                    "child_count": child_count.get(jid, 0),
                }
                item.update(_job_tree_meta(j))
                if with_steps:
                    item["steps"] = [{"name": s.get("name", ""), "status": s.get("status", "")}
                                     for s in _fix_zombie_steps(j, j.get("steps") or [])]
                result.append(item)
        # 磁盘 stat 移到锁外：任务多/磁盘慢时，_job_output_flags 会占住全局锁，
        # 阻塞所有 worker 的进度落库，还会拖慢 Electron 的健康检查。
        for item in result:
            item.update(_job_output_flags(item.get("output", "")))
            # 小说名供任务列表区分任务（outline.json 的 source；带缓存，不重复读盘）
            item["novel_title"] = novel_title_from_output(item.get("output", ""))
        result.sort(key=lambda x: x["started_at"], reverse=True)
        self._send_json(result)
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
        mime = "text/html" if rel.endswith(".html") else "application/json" if rel.endswith(".json") else "video/mp4" if rel.endswith(".mp4") else "application/octet-stream"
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
        with jobs_lock:
            for _j in jobs.values():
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
                cfg[k] = data[k]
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
        # 「按新参数重生成大纲」只对 project 节点有意义；运行期私有键用 cfg 副本注入，
        # 不落 job.config（避免被 /api/job 序列化、或写进产物目录的配置快照）。
        regen_outline = bool(data.get("regen_outline")) and bool(stage_plan) and "project" in stage_plan

        # 必须有小说文本或大纲文件（阶段运行除外：产物已在目录里）
        if not novel_text.strip() and not outline_data and not stage_plan:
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
                cfg[k] = data[k]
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
        }
        conflict_msg = ""
        conflict_status = 409
        with jobs_lock:
            # ★ 目录独占：不同 jid 一律拒绝，包括「显式传入一个正在跑的
            #   output_dir」「六步向导在主任务没结束时又发起单步重跑」。
            #   占用检查与登记必须在同一把锁内完成，避免检查完被别人抢先。
            _conf = _run_conflicts(output_dir, jid)
            if _conf:
                conflict_msg = ("产出目录正被任务 %s 占用，请等它结束或改用新目录"
                                % _conf)
            else:
                # 全局并发闸门：默认 1，避免两个 run 同时抢网关/CPU；0=关闭。
                try:
                    _max_jobs = int(cfg.get("max_concurrent_jobs") or 0)
                except (TypeError, ValueError):
                    _max_jobs = 0
                if _max_jobs > 0:
                    _running = sum(
                        1 for _j in jobs.values()
                        if _j.get("status") == "running"
                        and (_j.get("_thread") is None or _job_worker_alive(_j)))
                    if _running >= _max_jobs:
                        conflict_msg = ("当前已有 %d 个任务在跑（上限 %d），请等它结束再开新任务；"
                                        "可在配置页把 max_concurrent_jobs 设为 0 关闭闸门"
                                        % (_running, _max_jobs))
                        conflict_status = 429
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
                        _inherit_run_params(cfg, data, parent_id, _glob_cfg,
                                            fallback_cfg=_run_seed)
                        jobs[jid] = job
                        _save_job(jid, job)
        if conflict_msg:
            self._send_json({"error": conflict_msg, "conflict": True}, conflict_status)
            return

        # 异步执行
        def run_job():
            # 运行期参数用副本：_step_mode 只给 Runner 看，不进 job.config / 产物目录。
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
                result = run_pipeline(novel_text, output_dir, _run_cfg, outline_data, progress_callback=cb, resume=resume, job_id=jid)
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
        _th.start()
        # 注意：这里绝不能再来一次 Thread(...).start()——之前多了一行，
        # 每个任务会被跑两遍（双倍 LLM 调用、两路同时写同一 output 目录、进度互相覆盖）。
        self._send_json({"id": jid, "status": "running"})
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
