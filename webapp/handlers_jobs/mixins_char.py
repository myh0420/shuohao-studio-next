"""handlers_jobs/mixins_char.py — 角色与资产族 handler（角色描述、关键帧、单项资产重出）（P189 从 Jobs_Mixin 拆出）。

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


class JobsCharMixin:
    def _h_get_char_description(self, ctx):
        """── 角色可编辑描述（GET）：供「重出时改描述」弹窗预填 ──"""
        from urllib.parse import unquote
        m = ctx.m
        # 角色名含中文，前端用 encodeURIComponent 编码进 URL path，必须解码后才能匹配 asset.json。
        jid, role = unquote(m.group(1)), unquote(m.group(2))
        with jobs_lock:
            job = _deps.jobs.get(jid)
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
    def _h_post_job_keyframes(self, ctx):
        m = ctx.m
        # ── 关键帧相册：扫描 frames 目录，返回缩略图/原图路径（供前端快速画廊）────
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
                    if jid in _deps.jobs:
                        job = _deps.jobs[jid]
                        job["status"] = ("error" if any(s.get("status") in ("error", "fail")
                                                        for s in steps) else "done")
                        job["steps"] = steps
                        job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                        job["last_update"] = time.time()
                        _deps._save_job(jid, job)

        with jobs_lock:
            _deps.jobs[jid] = job
            _deps._save_job(jid, job)
        threading.Thread(target=_run_regen, daemon=True).start()
        self._send_json({"ok": True, "id": jid, "msg": "已启动重出 %s %s" % (label, target_id)})
        return
