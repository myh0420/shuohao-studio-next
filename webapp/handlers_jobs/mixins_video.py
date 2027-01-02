"""handlers_jobs/mixins_video.py — 视频族 handler（分段重出、缺段补跑、失败镜重试、封面缩图）（P189 从 Jobs_Mixin 拆出）。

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


class JobsVideoMixin:
    def _h_post_make_thumbs(self, ctx):
        m = ctx.m
        # ── 为旧任务补生成关键帧缩略图（*_thumb.webp）──────────────────────────────
        jid = m.group(1)
        with jobs_lock:
            job = _deps.jobs.get(jid)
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
                    if parent_jid and _deps.jobs.get(parent_jid):
                        parent_id, run_kind = parent_jid, "stage"
                    job["parent_id"] = parent_id
                    job["run_kind"] = run_kind if parent_id else "main"
                    _deps.jobs[jid] = job
                    _deps._save_job(jid, job)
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
                    if jid not in _deps.jobs:
                        return
                    job["steps"] = steps
                    job["last_update"] = time.time()
                    _deps._save_job(jid, job)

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
                    if jid not in _deps.jobs:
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
                    _deps._save_job(jid, job)
            except SystemExit as e:
                # SystemExit 不属于 Exception（safe-delete 守卫靠它表达「需要确认」）。
                # 漏掉时视频补跑线程静默消失、任务永远 running；必须显式落终态。
                _sys_msg = system_exit_message(e, "视频补跑")
                with jobs_lock:
                    if jid not in _deps.jobs:
                        return
                    job["status"] = "error"
                    job["errors"] = [_sys_msg]
                    job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    job["last_update"] = time.time()
                    _deps._save_job(jid, job)
            except Exception as e:
                import traceback as _tb
                _t = "".join(_tb.format_exception(type(e), e, e.__traceback__))
                with jobs_lock:
                    if jid not in _deps.jobs:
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
                    _deps._save_job(jid, job)
            finally:
                _clear_active_procs(jid)
                release_run(out_dir, jid)

        _deleted = False
        with jobs_lock:
            if jid in _deps.jobs:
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
            job = _deps.jobs.get(jid)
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
            job = _deps.jobs.get(jid)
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
            job = _deps.jobs.get(jid)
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
                            "--jobdb", str(_deps.JOBS_DIR / "jobs.db"), "--job-id", jid]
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
