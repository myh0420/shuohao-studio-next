"""handlers_jobs/mixins_render.py — 成片族 handler（渲染板、动态分镜、提交）（P189 从 Jobs_Mixin 拆出）。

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


class JobsRenderMixin:
    def _h_post_render_board(self, ctx):
        """── 按需重渲分镜看板 board.html ─────────────────────────────────────
        POST /api/job/<id>/render-board

        老 run（看板功能上线前跑的）只有 board.json、没有 board.html，界面入口点开
        只能是 404。这里就地补渲一份，不用让用户自己开终端敲 node 命令。
        """
        m = ctx.m
        jid = m.group(1)
        with jobs_lock:
            job = _deps.jobs.get(jid)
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
            job = _deps.jobs.get(jid)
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
            job = _deps.jobs.get(jid)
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
