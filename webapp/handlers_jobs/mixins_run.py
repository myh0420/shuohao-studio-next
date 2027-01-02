"""handlers_jobs/mixins_run.py — 跑片族 handler（续跑 / 重跑 / 确认方案 / 回收 / 准备 / 开跑）（P189 从 Jobs_Mixin 拆出）。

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


class JobsRunMixin:
    def _h_post_job_fallback(self, ctx):
        data, m = ctx.data, ctx.m
        # ── 兜底守护开关 ──────────────────────────────────────────────────────────
        # 仅当本任务开启后才会在 error/cancelled 时由看门狗自动重启续跑（不会自动启动全局守护）。
        jid = m.group(1)
        enabled = bool((data or {}).get("enabled", True))
        with jobs_lock:
            job = _deps.jobs.get(jid)
            if not job:
                self._send_json({"error": "任务不存在"}, 404)
                return
            job["fallback_enabled"] = enabled
            _deps._save_job(jid, job)
        self._send_json({"id": jid, "fallback_enabled": enabled})
        return
    def _h_post_job_restart(self, ctx):
        m = ctx.m
        # ── 重启续跑 ──────────────────────────────────────────────────────────────
        # 对 error/cancelled 的任务，复用其 output_dir 与 config 重新跑；已完成阶段
        # （⑥tenview/⑦分镜/⑥站位/①大纲 等）按 resume 跳过，从断点继续。
        # 外部 API（如 Agnes 图队列 503 过载）导致中断后，可一键重启接着干。
        jid = m.group(1)
        with jobs_lock:
            _j = _deps.jobs.get(jid)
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
            job = _deps.jobs.get(jid)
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
                _j = _deps.jobs.get(jid)
                _changed = False
                for _s in (_j.get("steps") or []) if _j else []:
                    if _s.get("name") == "⑨投产确认" and _s.get("plan_gate"):
                        _s["status"] = "warn"
                        _s["plan_gate"]["acked_at"] = _ts
                        _s["stderr"] = ("%s（已于 %s 按 %d 段重新确认）"
                                        % ((_s.get("stderr") or "").split("（已于")[0], _ts, actual))
                        _changed = True
                if _changed:
                    _deps._save_job(jid, _j)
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
            for _j in _deps.jobs.values():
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
                        1 for _j in _deps.jobs.values()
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
                            job["queue_seq"] = _next_queue_seq(_deps.jobs)
                        _tm["t_presave"] = time.time()   # P43：参数/冲突检查走完，准备落库
                        _tc["t_presave"] = time.thread_time()
                        _deps.jobs[jid] = job
                        _deps._save_job(jid, job)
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
                    if jid not in _deps.jobs:
                        return False
                    if job.get("_cancel"):
                        return False
                    _alive = sum(
                        1 for _j in _deps.jobs.values()
                        if _j is not job and _j.get("status") == "running"
                        and (_j.get("lane") or "drama") == lane
                        and (_j.get("_thread") is None or _job_worker_alive(_j)))
                    _ahead = _queue_ahead(_deps.jobs, jid, lane)
                if _alive < _cap and _ahead == 0:
                    return True
                with jobs_lock:
                    if jid in _deps.jobs:
                        job["last_update"] = time.time()
                        job["queue_ahead"] = _ahead
                        job["queue_pos"] = _ahead + max(0, _alive - _cap) + 1
                        _deps._save_job(jid, job)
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
                        if jid in _deps.jobs and job.get("status") == "queued":
                            job["status"] = "cancelled"
                            job["errors"] = ["排队时被取消"]
                            job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                            _deps._save_job(jid, job)
                    _clear_active_procs(jid)
                    release_run(output_dir, jid)
                    return
                with jobs_lock:
                    _gone = jid not in _deps.jobs
                    _cancelled = bool(job.get("_cancel"))
                    if not _gone and not _cancelled:
                        job["status"] = "running"
                        job.pop("queue_note", None)
                        job.pop("queue_pos", None)
                        job["last_update"] = time.time()
                        _deps._save_job(jid, job)
                if _gone or _cancelled:
                    with jobs_lock:
                        if not _gone and job.get("status") == "queued":
                            job["status"] = "cancelled"
                            job["errors"] = ["排队时被取消"]
                            job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                            _deps._save_job(jid, job)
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
                    if jid not in _deps.jobs:
                        return
                    job["steps"] = steps
                    job["last_update"] = time.time()
                    _deps._save_job(jid, job)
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
                    if jid not in _deps.jobs:
                        return
                    if job.get("_stalled"):
                        # 已被看门狗判定为卡死并强制终止：保持 error，不要被 worker 收尾覆盖成 done/cancelled
                        job["status"] = "error"
                        if not job.get("errors"):
                            job["errors"] = ["任务被看门狗判定为卡死并已强制终止"]
                        job["finished_at"] = job.get("finished_at") or time.strftime("%Y-%m-%d %H:%M:%S")
                        job["last_update"] = time.time()
                        _deps._save_job(jid, job)
                        return
                    if job.get("_cancel"):
                        job["status"] = "cancelled"
                        job["errors"] = ["用户已取消"]
                        job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                        _deps._save_job(jid, job)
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
                    _deps._save_job(jid, job)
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
                    if jid in _deps.jobs:
                        job["status"] = "error"
                        job["errors"] = [_sys_msg]
                        job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                        job["last_update"] = time.time()
                        try:
                            _deps._save_job(jid, job)
                        except Exception:
                            pass
            except Exception as e:
                import traceback as _tb
                _tb_text = "".join(_tb.format_exception(type(e), e, e.__traceback__))
                # 堆栈写进本任务自己的目录，全局日志只留一行索引：
                # 多任务同时异常时不再把所有堆栈交错混进同一个文件。
                _log_pipeline_error(jid, output_dir, _tb_text)
                with jobs_lock:
                    if jid not in _deps.jobs:                        return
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
                    _deps._save_job(jid, job)
            finally:
                _clear_active_procs(jid)
                release_run(output_dir, jid)

        _deleted = False
        with jobs_lock:
            if jid in _deps.jobs:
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
