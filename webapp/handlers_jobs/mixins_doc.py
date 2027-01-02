"""handlers_jobs/mixins_doc.py — 文档族 handler（读文档、存文档、暂存台、分镜表、重拼、上传 docx）（P189 从 Jobs_Mixin 拆出）。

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


class JobsDocMixin:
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
                           for j in _deps.jobs.values())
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
                       for j in _deps.jobs.values())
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
                       for j in _deps.jobs.values())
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
