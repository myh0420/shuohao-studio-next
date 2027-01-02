"""handlers_lanes/mixins_talk.py — 口播 / 预测 / 拆片 / 清单 / 提案 / 音色 / 基线 / 切点（P191 从 handlers_lanes.py 拆出）。

来源：webapp/handlers_lanes.py 原 L8493–L9351，逐字搬运。唯一改动是把 server 侧的裸名
（jobs / jobs_lock / PROJECT_ROOT / load_config / _json_safe / publish / _jr / _detaicache）
写成 `_deps.xxx`——测试打桩只有 deps 一处落点，拆包不会出现「各持一份副本」。
`tests/_src.py` 的 src_norm() 会把 `_deps.` 前缀剥掉再比，所以按原字面写的静态断言照旧成立。

⚠ 禁止重跑 .tmp/p191_split3.py：一次性迁移脚本，读切前快照；重跑会覆盖此后新增的业务。
"""

from pathlib import Path
import json
import threading
import time
from . import deps as _deps
from .cutcheck import _cut_reconcile
from .detail import _COLD, _COLD_LOCK, _cold_worker, _detail_sig, _job_out_dir, _out_url, _read_json, _send_detail_cached, _shot_thumb_url, _warm_final_verdict, cold_cost_state
from .summaries import _proposal_verify, _reuse_summary, _steps_brief, _talk_req, _talk_summary
from .timeline import _dedupe, _talk_disk, _timeline
from .views import _VOICE_FALLBACK, _reverse_disk, _with_predict
from .voices import _voices


class LanesTalkMixin:
    """口播 / 预测 / 拆片 / 清单 / 提案 / 音色 / 基线 / 切点（P191）。

    方法体一字未改；`self` 的解析靠 __init__ 把六个 mixin 组合起来。
    """

    def _talk_resp_sig(self, out_dir, job):
        """这份明细的"身份"：目录 mtime + 终态时间 + 步骤指纹。"""
        return _detail_sig(out_dir, job)

    def _h_get_job_talk(self, ctx):
        jid = ctx.m.group(1)
        with _deps.jobs_lock:
            job = dict(_deps.jobs.get(jid) or {})
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        lane = job.get("lane") or "drama"
        out_dir = _job_out_dir(job)
        if out_dir is None or not out_dir.is_dir():
            self._send_json({"error": "产出目录不存在：%s" % out_dir, "lane": lane}, 404)
            return
        _sig = _detail_sig(out_dir, job)
        _hit = _deps._detaicache.get("talk", jid, _sig)
        if _hit is not None:
            self._send_json_bytes(_hit, {"X-Talk-Detail": "hit"})
            return

        # 数据源：这条 job 自己的运行快照 > 目录里的当前文件（P14，与拆片支路同一套）。
        # 续跑/复用是同一个目录接着写，直接读盘会让老任务显示"后来那次"的句子与时长。
        from lanes.talk import load_talk_view, step_marks
        view = load_talk_view(out_dir, jid)
        # 取消/超时这类"半步"是运行时补的，快照里没有：用 job 当前 steps 覆盖一遍
        marks = dict(view.get("marks") or {})
        marks.update(step_marks(job.get("steps") or []))
        voice = view.get("voice") or {}
        plan = view.get("plan") or {}
        report = view.get("report") or {}
        checks = view.get("checks") or {}
        fin = view.get("final") or {}
        sentences = view.get("sentences") or []

        shots = []
        for sh in (view.get("shots") or []):
            row = dict(sh)
            row["image_url"] = _shot_thumb_url(out_dir, row)
            row.pop("image", None)
            shots.append(row)

        final_mp4 = out_dir / "final" / "E01.mp4"
        ass = out_dir / "final" / "E01.ass"
        # P166：摘要先算一次。原来这段写成 {k: (_talk_summary(out_dir) or {}).get(k) for k ...}，
        # 五个键各调一次摘要函数 = 同一个目录被扫五遍（机械盘 5×10ms，且不是唯一开销）。
        _sum1 = _talk_summary(out_dir) or {}
        payload = {
            "job": {
                "id": jid,
                "lane": lane,
                "status": job.get("status", ""),
                "output": job.get("output_rel") or str(out_dir),
                "started_at": job.get("started_at", ""),
                "finished_at": job.get("finished_at", ""),
                "error": job.get("error") or "",
                # P86：详情页的「插图」一行要的正是列表摘要里的这两个数
                # P87：再加降级镜数，详情里要能写"其中 N 镜素材不够已退回纯色"
                # P88：氛围底同罪——列表行已经从摘要里读到了 scene，详情这里漏了这一个键，
                # 于是详情页那行 HTML 永远拼不出来（前端判的是 job.scene 存不存在）。
                **{k: _sum1.get(k)
                   for k in ("art_n", "art_scrim", "art_auto", "art_fb", "scene")},
            },
            "snapshot": bool(view.get("snapshot")),
            "runs": view.get("runs") or [],
            "diff": view.get("diff") or {},
            "req": _talk_req(out_dir, view),
            "marks": marks,
            "notes": view.get("notes") or {},
            # 「这次有几步其实是沿用上次的」（P20）：详情页要能一眼看出来
            "reuse": _reuse_summary(marks, view.get("notes") or {}, "talk"),
            # 「目录里有什么」和「这次用了什么」并排（P21）：沿用的到底是哪份文件、还在不在
            # P166：这里不再顺手算「再按上次这套参数跑一次会怎样」。那项要验片（起 ffprobe
            # 子进程，本机 1.6 秒/次、一次明细里会跑 3 次 ≈ 4.9 秒），而页面上它只是
            # diskBlock 里的一行字。改成前端先把明细画出来，再单独取 /api/job/<id>/predict。
            "disk": _talk_disk(out_dir, view, marks),
            "narration": view.get("narration") or {},
            "voice": voice,
            "plan": plan,
            "sentences": sentences,
            "shots": shots,
            "report": {
                "at": report.get("at") or "",
                "ok": report.get("ok"),
                "problems": report.get("problems") or [],
                "warnings": report.get("warnings") or [],
                "info": report.get("info") or {},
                "metrics": report.get("metrics") or {},
            },
            "checks": checks,
            # P47：口播页也要有「时间去哪了」。以前这段只挂在 cut 详情里，
            # 于是同样的十段提交证据在 talk 页面上根本看不到。
            "timeline": _timeline(job),
            # 分镜提案 vs 真跑（P31）：提案估 7.8s、实际 7.75s，差多少就写多少；
            # 没记提案的任务显示"没记"，不拿今天的口径替它算一个。
            "proposal": _proposal_verify(out_dir),
            "final": {
                "mp4_url": _out_url(final_mp4) if final_mp4.is_file() else "",
                # 大小优先用快照里记的（这一次的片子）；盘上那份可能已被后续运行覆盖
                "mp4_bytes": (fin.get("mp4_bytes") if view.get("snapshot") else 0)
                or (final_mp4.stat().st_size if final_mp4.is_file() else 0),
                "mp4_disk_bytes": final_mp4.stat().st_size if final_mp4.is_file() else 0,
                "mp4_stale": bool(view.get("snapshot") and fin.get("mp4_bytes")
                                  and final_mp4.is_file()
                                  and fin.get("mp4_bytes") != final_mp4.stat().st_size),
                "ass_url": _out_url(ass) if ass.is_file() else "",
                "duration": fin.get("duration") or voice.get("total_sec") or 0,
            },
        }
        body = json.dumps(_deps._json_safe(payload), ensure_ascii=False, default=str).encode("utf-8")
        _st = str(job.get("status") or "")
        if _st not in ("running", "queued"):
            _deps._detaicache.put("talk", jid, _sig, body)
        self._send_json_bytes(body, {"X-Talk-Detail": "miss"})
        return
    # ── 「再跑一次会怎样」（P166：从明细里拆出来，单独取） ─────────
    def _h_get_job_predict(self, ctx):
        """只算「照上次这套参数再跑一次会怎么跑」，不碰明细主体。

        为什么单独一个接口：这项判断要真验片（`_final_ok` → ffprobe + 证人，
        本机 1.6 秒/次），一次明细里会跑三次、合计约 4.9 秒。它是详情页 diskBlock
        里的一行提示，不该挡住句级时间轴、分镜、成片这些主体内容。
        明细先出来，这一行随后补上；失败就空着，不显示"正在算"转圈。
        """
        jid = ctx.m.group(1)
        with _deps.jobs_lock:
            job = dict(_deps.jobs.get(jid) or {})
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        lane = job.get("lane") or "talk"
        out_dir = _job_out_dir(job)
        if out_dir is None or not out_dir.is_dir():
            self._send_json({"error": "产出目录不存在：%s" % out_dir, "lane": lane}, 404)
            return
        t0 = time.perf_counter()
        req = {}
        _view = None
        try:
            if lane == "talk":
                from lanes.talk import load_talk_view
                _view = load_talk_view(out_dir, jid)
                req = _talk_req(out_dir, _view) or {}
            elif lane == "reverse":
                from lanes.reverse import load_run_view
                req = (load_run_view(out_dir, jid).get("req") or {})
        except Exception:
            req = {}
        # P171：口播这一行要"成片验过没有"。账上没有就别当场起 ffprobe
        # （实测这条片第一次 3.5 秒、之后 56 ms），先回"后台在验"，把测量挪走。
        if lane == "talk":
            _mp4 = out_dir / "final" / "E01.mp4"
            _tot = 0.0
            try:
                _fin = (_view or {}).get("final") or {}
                _voice = (_view or {}).get("voice") or {}
                _tot = float(_fin.get("duration") or _voice.get("total_sec") or 0)
            except Exception:
                _tot = 0.0
            _cached = None
            try:
                from lanes import talk as _talk
                _cached = _talk.final_verdict_cached(_mp4, _tot)
            except Exception:
                _cached = "unknown"
            if _cached is None and _mp4.is_file():
                _warm_final_verdict(_mp4, _tot)
                self._send_json({
                    "predict": {"rows": [], "changes": [], "warming": True,
                                "text": "这版成片还没验过，正在后台验一遍（几秒后刷新就有了）"},
                    "lane": lane, "jid": jid,
                    "ms": round((time.perf_counter() - t0) * 1000, 1)})
                return
        try:
            pred = _with_predict({}, lane, out_dir, req).get("predict") or {}
        except Exception as e:
            pred = {"rows": [], "changes": [], "text": "预测失败：%s" % e}
        self._send_json({"predict": pred, "lane": lane, "jid": jid,
                         "ms": round((time.perf_counter() - t0) * 1000, 1)})
        return

    # ── 拆片明细（probe + 基线 + 接触表） ─────────────────
    def _h_get_job_reverse(self, ctx):
        jid = ctx.m.group(1)
        with _deps.jobs_lock:
            job = dict(_deps.jobs.get(jid) or {})
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        lane = job.get("lane") or "drama"
        out_dir = _job_out_dir(job)
        if out_dir is None or not out_dir.is_dir():
            self._send_json({"error": "产出目录不存在：%s" % out_dir, "lane": lane}, 404)
            return

        # P172：拆片明细热态 50 ms，同一条片在一次浏览里会被反复点开。
        _sig = _detail_sig(out_dir, job)
        _hit = _deps._detaicache.get("reverse", jid, _sig)
        if _hit is not None:
            self._send_json_bytes(_hit, {"X-Detail": "hit"})
            return

        # 数据源：这条 job 自己的运行快照 > 目录里的当前文件（P13）。
        # 续跑是同一个目录接着写，直接读盘会让老任务显示"后来那次"的数。
        from lanes.reverse import load_run_view
        view = load_run_view(out_dir, jid)
        probe = view.get("probe") or {}
        base = view.get("pace") or {}
        media = probe.get("media") or {}
        stats = probe.get("shot_stats") or {}
        adv = base.get("advice") or {}
        sheet = out_dir / "probe" / "contact_sheet.jpg"
        src = str(base.get("src") or probe.get("src") or "")

        # 切点表只给前 40 个：足够看开场节奏，也不至于把一小时的片塞进响应体
        cuts = []
        for c in (probe.get("cuts") or [])[:40]:
            if isinstance(c, dict):
                cuts.append({"t": float(c.get("t") or 0),
                             "src": c.get("src") or "",
                             "diff": c.get("diff")})
            else:
                cuts.append({"t": float(c or 0), "src": "", "diff": None})

        _send_detail_cached(self, "reverse", jid, out_dir, job, {
            "job": {
                "id": jid,
                "lane": lane,
                "status": job.get("status", ""),
                "output": job.get("output_rel") or str(out_dir),
                "started_at": job.get("started_at", ""),
                "finished_at": job.get("finished_at", ""),
                "error": job.get("error") or "",
                "steps": _steps_brief(job),
            },
            "snapshot": bool(view.get("snapshot")),
            "runs": view.get("runs") or [],
            "diff": view.get("diff") or {},
            "req": view.get("req") or {},
            "marks": view.get("marks") or {},
            "notes": view.get("notes") or {},
            "reuse": _reuse_summary(view.get("marks") or {}, view.get("notes") or {},
                                    "reverse"),
            # 「目录里有什么」和「这次用了什么」也搬一份到拆片侧（P22）
            "disk": _with_predict(_reverse_disk(out_dir, view, view.get("marks") or {}),
                                  "reverse", out_dir, view.get("req") or {}),
            # P47：拆片页也带时间账（段名是「拆片预备」，与 cut 的「体检」区分）
            "timeline": _timeline(job),
            "src": {
                "path": src,
                "name": src.replace("\\", "/").rsplit("/", 1)[-1],
                "total_sec": media.get("total_sec") or 0,
                "w": media.get("w") or 0,
                "h": media.get("h") or 0,
                "fps": media.get("fps") or 0,
                "has_audio": bool(media.get("has_audio")),
                "subtitle": probe.get("subtitle") or {},
            },
            "probe": {
                "shot_stats": stats,
                "cut_sources": probe.get("cut_sources") or {},
                "cut_rate_per_10s": probe.get("cut_rate_per_10s") or [],
                "silence": probe.get("silence") or {},
                "loudness": probe.get("loudness") or {},
                "speech": probe.get("speech") or {},
                "cuts": cuts,
                "probed_at": probe.get("probed_at") or "",
            },
            "baseline": {
                "shots": base.get("shots") or 0,
                "avg_shot_sec": base.get("avg_shot_sec") or 0,
                "shot_len_p10": base.get("shot_len_p10") or 0,
                "shot_len_p90": base.get("shot_len_p90") or 0,
                "silence_ratio": base.get("silence_ratio"),
                "mean_db": base.get("mean_db"),
                "peak_db": base.get("peak_db"),
                "speech_rate_cps": base.get("speech_rate_cps"),
                "cut_rate_per_10s": base.get("cut_rate_per_10s") or [],
                "advice": adv,
                "built_at": base.get("built_at") or "",
                "compare": base.get("compare") or None,
            },
            "files": {
                "sheet_url": _out_url(sheet) if sheet.is_file() else "",
                "probe_url": _out_url(out_dir / "probe.json"),
                "baseline_url": _out_url(out_dir / "pace_baseline.json"),
            },
        })
        return

    # ── 轻剪辑明细（P34）──────────────────────────────────────
    def _h_get_job_manifest(self, ctx):
        """GET /api/job/<id>/manifest[?verify=1]

        P58 产物台账。验收时真正要问的不是"这个目录里有什么"，而是：
          1. 这些文件哪些是**本次**产的、哪些是上一轮**沿用**的（role）；
          2. 这份产物是哪版代码产的（code.digest，工作区脏的时候 git commit 说不清）；
          3. 清单本身动过没、盘上少了/多了谁（verify=1 才真去核对，默认只读文件，
             不去 hash 可能几百 MB 的东西）。
        """
        from pathlib import Path as _Path

        jid = ctx.m.group(1)
        with _deps.jobs_lock:
            job = dict(_deps.jobs.get(jid) or {})
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        out_dir = _job_out_dir(job)
        if out_dir is None or not out_dir.is_dir():
            self._send_json({"error": "产出目录不存在：%s" % out_dir}, 404)
            return
        try:
            import run_manifest as rm
        except Exception as e:
            self._send_json({"error": "读不到 run_manifest：%s" % e}, 500)
            return
        doc = rm.read_manifest(out_dir)
        if not isinstance(doc, dict):
            self._send_json({"ok": False, "lane": job.get("lane") or "",
                             "why": "这条任务还没有 run.json（P58 之前跑的老任务都没有）",
                             "manifest": None}, 200)
            return
        want_verify = str((ctx.qs.get("verify", ["0"])[0] or "0")).strip() in ("1", "true", "yes")
        ver = rm.verify_manifest(out_dir) if want_verify else None
        self._send_json({
            "ok": True,
            "lane": doc.get("lane") or (doc.get("run") or {}).get("lane") or "",
            "schema": doc.get("schema"),
            "run": doc.get("run") or {},
            "code": {"digest": (doc.get("code") or {}).get("digest"),
                     "count": (doc.get("code") or {}).get("count")},
            "products_summary": doc.get("products_summary") or {},
            "products": doc.get("products") or [],
            "self_check": doc.get("self_check") or {},
            "litter": doc.get("litter") or [],
            "verify": ver,
        })

    def _h_get_job_cut(self, ctx):
        """GET /api/job/<id>/cut
        cut 是唯一会写盘的 lane，详情页要回答三个问题：
          1. 剪辑单要的时长，和真正切出来的、拼起来的，差多少（三本账并列）；
          2. 每段是"要多少 / 实得多少"，不许只显示计划的数；
          3. 源目录动没动（零写入是真算出来的，不是嘴上保证）。
        """
        import json as _json
        from pathlib import Path as _Path

        jid = ctx.m.group(1)
        with _deps.jobs_lock:
            job = dict(_deps.jobs.get(jid) or {})
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        lane = job.get("lane") or "drama"
        out_dir = _job_out_dir(job)
        if out_dir is None or not out_dir.is_dir():
            self._send_json({"error": "产出目录不存在：%s" % out_dir, "lane": lane}, 404)
            return

        plan = {}
        try:
            plan = _json.loads((out_dir / "plan.json").read_text(encoding="utf-8"))
        except Exception:
            plan = {}

        src_media = plan.get("src_media") or {}
        ranges = plan.get("ranges") or []
        rows = []
        want_sum = actual_sum = 0.0
        for r in ranges:
            f = out_dir / "parts" / str(r.get("file") or "")
            want_sum += float(r.get("dur") or 0)
            actual_sum += float(r.get("actual_dur") or 0)
            rows.append({
                "i": r.get("i"),
                "label": r.get("label") or "",
                "start": r.get("start"),
                "end": r.get("end"),
                "want_dur": r.get("dur"),
                "actual_dur": r.get("actual_dur"),
                "diff": (round(float(r["actual_dur"]) - float(r["dur"]), 3)
                         if r.get("actual_dur") is not None else None),
                "bytes": r.get("bytes") or 0,
                "file": str(r.get("file") or ""),
                "url": _out_url(f) if f.is_file() else "",
                "missing": not f.is_file(),
            })

        fin = plan.get("final") or {}
        fpath = out_dir / "final" / "E01.mp4"
        tally = {
            "want_sec": round(want_sum, 3),        # 剪辑单要的
            "actual_sec": round(actual_sum, 3),    # 真切出来的（逐段 probe 之和）
            "final_sec": fin.get("dur") or 0,      # 拼起来的（成片 probe）
            "final_vs_actual": (round(float(fin.get("dur") or 0) - actual_sum, 3)
                                if fin.get("dur") else None),
            "parts": len(ranges),
            "parts_missing": sum(1 for x in rows if x["missing"]),
        }

        # 自检行直接从 steps 里捞：页面和进度条读的是同一份，不另算一套
        selfcheck = [s for s in (job.get("steps") or [])
                     if str(s.get("name") or "").startswith("交付自检")]
        problems, warns = [], []
        for s in selfcheck:
            if s.get("status") == "fail":
                problems.append(s.get("stderr") or "交付自检未通过")
            elif s.get("status") == "warn":
                warns.append(s.get("stderr") or "")
        if plan.get("src_zero_write") is False:
            problems.append("源目录被改动了：%s（这条支路只许写自己的 output_dir）"
                            % (plan.get("src_zero_write_note") or "条目/内容变了"))
        elif plan.get("src_zero_write") is None and plan.get("src_fp"):
            # P40：验不成不能说成验过了 —— 零写入是这条支路的硬承诺
            warns.append("源目录零写入没验成：%s"
                         % (plan.get("src_zero_write_note") or "缺少指纹"))
        if ranges and tally["parts_missing"]:
            problems.append("%d 个片段文件不在盘上" % tally["parts_missing"])
        if fin.get("dur") and tally["final_vs_actual"] is not None \
                and abs(tally["final_vs_actual"]) > 0.35:
            problems.append("成片比片段之和差 %+.2fs" % tally["final_vs_actual"])
        # plan.json 只是记录，文件才是事实（P38）：成片被删/被挪走时，
        # 三本账会照样显示"成片 23.79s"，看着像一切都好。
        if fin.get("dur") and not fpath.is_file():
            problems.append("plan.json 记着成片 %.2fs，但 final/E01.mp4 不在盘上"
                            % float(fin.get("dur") or 0))

        bundle = out_dir / "bundle"
        _jcfg = job.get("config") or {}
        # 剪辑单被拒时 plan.json 根本没落，但页面还得显示"用户交的是什么"。
        # 这时退到提交记录（job.config）——写清来源，别装成是从产物里读的。
        _src_path = plan.get("src") or str(_jcfg.get("cut_src") or "")
        _edits = plan.get("edits_raw") or str(_jcfg.get("cut_edits") or "")
        self._send_json({
            "job": {
                "id": jid, "lane": lane,
                "status": job.get("status", ""),
                "output": job.get("output_rel") or str(out_dir),
                "started_at": job.get("started_at", ""),
                "finished_at": job.get("finished_at", ""),
                "error": job.get("error") or "",
                # 失败原因在 job["errors"]（列表）里，不在 job["error"]——只读前者会
                # 得到一个空字符串，页面就只能看到"失败"两个字（P34 首跑实测）。
                "errors": job.get("errors") or [],
                "steps": _steps_brief(job),
            },
            "src": {
                "path": _src_path,
                "name": _src_path.replace("\\", "/").rsplit("/", 1)[-1] if _src_path else "",
                "from_submit_only": bool(not plan.get("src") and _src_path),
                "dur": src_media.get("dur") or 0,
                "w": src_media.get("w") or 0,
                "h": src_media.get("h") or 0,
                "fps": src_media.get("fps") or 0,
                "has_audio": bool(src_media.get("has_audio")),
                "zero_write": plan.get("src_zero_write"),
                "zero_note": plan.get("src_zero_write_note") or "",
                "fp_cost": plan.get("src_fp_cost") or {},
                "fp_before": (plan.get("src_fp") or {}).get("digest") or "",
                "fp_after": (plan.get("src_fp_after") or {}).get("digest") or "",
            },
            "edits_raw": _edits,
            "ranges": rows,
            "tally": tally,
            # P38：体检（提交那一刻）说的话 vs 真跑出来的东西。
            # 优先读任务内存里的快照；重启后内存里没有（jobdb 不存这一列），
            # 再读产出目录的 precheck.json —— 两处都取不到就明说"没有记录"。
            "reconcile": _cut_reconcile(job, job.get("precheck") or _read_json(
                out_dir / "precheck.json", None) or None, plan, ranges, tally, fin, out_dir),
            # P39：这条任务的时间去哪了（阶段账 + 未归类残差）
            "timeline": _timeline(job, tally),
            "final": {
                "url": _out_url(fpath) if fpath.is_file() else "",
                "dur": fin.get("dur") or 0,
                "bytes": fin.get("bytes") or 0,
                "has_audio": bool(fin.get("has_audio")),
                "w": fin.get("w") or 0, "h": fin.get("h") or 0,
                "fps": fin.get("fps") or 0,
            },
            "files": {
                "plan_url": _out_url(out_dir / "plan.json") if (out_dir / "plan.json").is_file() else "",
                "edit_url": _out_url(bundle / "edit.json") if (bundle / "edit.json").is_file() else "",
                "cutlist_url": _out_url(bundle / "cutlist.txt") if (bundle / "cutlist.txt").is_file() else "",
                "concat_url": _out_url(out_dir / "concat.txt") if (out_dir / "concat.txt").is_file() else "",
            },
            "problems": _dedupe(problems),
            "warns": _dedupe([w for w in warns if w]),
        })
        return

    # ── 分镜提案（P31）────────────────────────────────────────
    def _h_post_lane_proposal(self, ctx):
        """POST /api/lanes/proposal

        body = {lane?, text, params?, output_dir?}
        只读估算：说清"这段稿会切成几句、每句多长、总共多久、几块图板"，不调 TTS、
        不建目录、不写盘。前端拿它当"提交前的那张表"，逐行可改稿；点「确认并开始」
        时把这份提案连稿一起发给 /api/run，由 T1 落成 output_dir/proposal.json。
        """
        from lanes import proposal as pz
        data = ctx.data if isinstance(getattr(ctx, "data", None), dict) else {}
        if not data:
            self._send_json({"error": "body 必须是 JSON 对象"}, 400)
            return
        lane = str(data.get("lane") or "talk").strip() or "talk"
        if lane != "talk":
            self._send_json({"error": "分镜提案只对口播支路（lane=talk）"}, 400)
            return
        text = str(data.get("text") or "")
        if not text.strip():
            self._send_json({"error": "口播稿为空"}, 400)
            return
        params = data.get("params") if isinstance(data.get("params"), dict) else {}
        out_dir = ""
        raw = str(data.get("output_dir") or "").strip().strip('"')
        if raw:
            from server import resolve_output_dir
            p, err = resolve_output_dir(raw)
            if err:
                self._send_json({"error": err}, 400)
                return
            out_dir = str(p)
        try:
            doc = pz.build(text, params, out_dir or None)
        except Exception as e:
            self._send_json({"error": "提案算不出来：%s" % e}, 500)
            return
        self._send_json(doc)
        return

    # ── 基线模板库（拆片产出 → 可选模板，供口播复用）──────────────────────
    def _h_get_lane_recipes(self, ctx):
        """GET /api/lanes/recipes —— 镜头配方（P32）。

        返回 text 直接用在下拉下面：让人在点之前就知道"5% 会裁掉贴边文字"，
        点完之后又有 precheck 的 warn 兜一层。文件坏了不 500 到白屏：
        返回 error + 空列表，页面显示红字、动效退回手选。
        """
        from lanes import recipes as rc
        try:
            d = rc.load()
            items = rc.list_recipes()
            safe = float(d.get("safe_zoom_max") or rc.SAFE_ZOOM_MAX)
            warn_n = sum(1 for x in items if x.get("warns"))
            self._send_json({
                "items": items, "count": len(items),
                "safe_zoom_max": safe, "file": d.get("file"),
                "text": "%d 套配方（安全幅度上限 %.0f%%%s）" % (
                    len(items), (safe - 1) * 100,
                    "；%d 套超出安全线，页面上会标代价" % warn_n if warn_n else ""),
            })
        except Exception as e:
            self._send_json({"error": "读镜头配方失败：%s" % e, "items": [],
                             "text": "配方表读取失败，动效退回手选"}, 500)

    def _h_get_lane_voices(self, ctx):
        """GET /api/lanes/voices[?refresh=1] —— 中文音色表（带出处）。

        只读、可缓存；`refresh=1` 强制重拉。拉不到就退内置 4 个，并在 text 里
        说清为什么 —— 前端把 text 直接显示在音色下拉下面。
        """
        refresh = ((ctx.qs.get("refresh", ["0"])[0] or "").strip().lower()
                   in ("1", "true", "yes", "on"))
        try:
            d = _voices(refresh=refresh)
        except Exception as e:
            d = {"items": _VOICE_FALLBACK, "source": "fallback",
                 "count": len(_VOICE_FALLBACK), "fetched_at": "",
                 "text": "音色表读取失败：%s（先用内置 4 个）" % e}
        self._send_json(d)

    def _h_get_lanes_coldcost(self, ctx):
        """P50：冷成本盘点的状态 / 触发。

        GET /api/lanes/coldcost         读状态（没跑过就读 logs 里最近一次的结果）
        GET /api/lanes/coldcost?run=1   起一轮（后台线程），立刻返回 running

        为什么是 GET 而不是 POST：这个动作不改任何业务数据，只重新量一遍本机成本，
        产物是 logs 里的一份 JSON。用 GET 是为了能在地址栏里点一下就跑。
        """
        run = str((ctx.qs.get("run", [""])[0] or "")).strip().lower() in ("1", "true", "yes", "on")
        started = False
        if run:
            with _COLD_LOCK:
                if _COLD.get("state") != "running":
                    _COLD.update({"state": "running", "at": "", "ms": 0, "err": "",
                                  "result": _COLD.get("result")})
                    started = True
            if started:
                threading.Thread(target=_cold_worker, name="lanes-coldcost",
                                 daemon=True).start()
        st = cold_cost_state()
        d = st.get("result") or {}
        self._send_json({
            "state": st.get("state") or "idle",
            "started": started,
            "at": d.get("at") or st.get("at") or "",
            "ms": st.get("ms"),
            "err": st.get("err") or "",
            "warm_quick_ms": d.get("warm_quick_ms"),
            "missing_after_warm": d.get("missing_after_warm"),
            "items": d.get("items") or [],
            "cache": "logs/cold-cost.json",
            "noise_ms": d.get("noise_ms"), "worth_ms": d.get("worth_ms"),
        })

    def _h_get_lane_baselines(self, ctx):
        from lanes import baselines as bl
        try:
            items = bl.list_templates()
            bad = [x for x in items if x.get("problems")]
            self._send_json({"items": items, "dir": str(bl.tpl_dir()),
                             "bad": len(bad)})
        except Exception as e:
            self._send_json({"error": "读模板库失败：%s" % e, "items": []}, 500)

    def _h_post_lane_baseline_save(self, ctx):
        """存为模板：body = {run_id?, path?, baseline?, name?}。"""
        from lanes import baselines as bl
        data = ctx.data if isinstance(getattr(ctx, "data", None), dict) else {}
        if not data:
            self._send_json({"error": "body 必须是 JSON 对象"}, 400)
            return

        name = str(data.get("name") or "").strip()
        base = data.get("baseline") if isinstance(data.get("baseline"), dict) else None
        from_run = ""
        src_file = None

        if base is None:
            # 1) 从任务取：run_id 或产出目录
            jid = str(data.get("run_id") or "").strip()
            raw_path = str(data.get("path") or "").strip()
            if jid:
                with _deps.jobs_lock:
                    job = dict(_deps.jobs.get(jid) or {})
                if not job:
                    self._send_json({"error": "任务不存在：%s" % jid}, 404)
                    return
                out_dir = _job_out_dir(job)
                if out_dir is None:
                    self._send_json({"error": "任务没有产出目录"}, 400)
                    return
                src_file = out_dir / "pace_baseline.json"
                from_run = jid
            elif raw_path:
                p = Path(raw_path).expanduser()
                if not p.is_absolute():
                    p = _deps.PROJECT_ROOT / p
                src_file = p / "pace_baseline.json" if p.is_dir() else p
            if src_file is None or not Path(src_file).is_file():
                self._send_json({"error": "找不到 pace_baseline.json：%s" % src_file}, 404)
                return
            base = _read_json(src_file, {}) or {}
            if not name:
                name = "%s %s" % (Path(str(base.get("src") or "")).stem or "基线",
                                  time.strftime("%m-%d %H:%M"))

        # 画幅：body 显式给了就用；否则读同目录 probe.json 的真实像素（9:16 / 16:9）。
        # 记进模板是为了口播选模板时能顺手把画幅切对，避免 16:9 基线配 9:16 画幅。
        ar = str(data.get("aspect_ratio") or "").strip()
        if not ar and src_file is not None:
            probe = _read_json(Path(src_file).parent / "probe.json", {}) or {}
            media = probe.get("media") or {}
            try:
                # probe.json 的字段是 w/h（不是 width/height），两种都认
                w = int(media.get("w") or media.get("width") or 0)
                h = int(media.get("h") or media.get("height") or 0)
            except Exception:
                w = h = 0
            if w and h:
                ar = "9:16" if h > w else "16:9"

        try:
            item = bl.save_template(base, name=name, from_run=from_run,
                                    tpl_id=str(data.get("id") or "") or None,
                                    aspect_ratio=ar)
        except Exception as e:
            self._send_json({"error": "存模板失败：%s" % e}, 400)
            return
        self._send_json({"ok": True, "item": item, "ref": "tpl:" + item["id"]})

    def _h_post_lane_baseline_delete(self, ctx):
        from lanes import baselines as bl
        data = ctx.data if isinstance(getattr(ctx, "data", None), dict) else {}
        tid = str((data or {}).get("id") or "").strip().replace("tpl:", "")
        if not tid:
            self._send_json({"error": "缺 id"}, 400)
            return
        ok = bl.delete_template(tid)
        self._send_json({"ok": ok, "id": tid})

    # ── 拆片只读增强（P33）：转录 / 句级时间轴 / 静音段 / 建议切点 / 命令预览 ──
    def _h_get_reverse_read(self, ctx):
        """GET /api/lanes/reverse/read[?refresh=1] —— 只报引擎在不在，不转写。

        页面一进拆片卡就先问一次，好在按钮旁边直接写「引擎已就绪」或
        「没装引擎，只能出时间轴」——让人点之前就知道会得到什么。
        """
        from lanes import reverse_read as rrd
        refresh = ((ctx.qs.get("refresh", ["0"])[0] or "").strip().lower()
                   in ("1", "true", "yes", "on"))
        try:
            st = rrd.engine_status(refresh=refresh)
        except Exception as e:
            st = {"ok": False, "backend": "none", "note": "查引擎失败：%s" % str(e)[:160]}
        if st.get("ok"):
            cached = st.get("cached_models") or []
            has_model = any(str(x).startswith("models--") for x in cached)
            text = "引擎已就绪（%s %s）" % (st.get("backend"), st.get("version") or "")
            text += "，small 模型已缓存" if has_model else "，模型还没下（第一次会下约 250MB）"
        else:
            text = "没有转录引擎（%s）：只能出静音段和切点，句子留空" % (st.get("note") or "未安装")
        self._send_json({"ok": bool(st.get("ok")), "engine": st, "text": text})

    def _h_post_reverse_read(self, ctx):
        """POST /api/lanes/reverse/read

        body = {src, out_dir?, model?, truth?, use_probe?}
        只读分析：转录 + 句级时间轴 + 静音段 + 建议切点，产物只写 out_dir。
        源目录零写入是在 reverse_read.analyze 里用 sha256 指纹前后比对证明的，
        这里不做任何「顺手」的清理或缓存落盘。
        """
        from lanes import reverse_read as rrd
        data = ctx.data if isinstance(getattr(ctx, "data", None), dict) else {}
        if not data:
            self._send_json({"error": "body 必须是 JSON 对象"}, 400)
            return
        src = str(data.get("src") or "").strip().strip('"')
        if not src:
            self._send_json({"error": "需要参考片路径 src"}, 400)
            return
        out_dir = ""
        raw = str(data.get("out_dir") or "").strip().strip('"')
        if raw:
            from server import resolve_output_dir
            p, err = resolve_output_dir(raw)
            if err:
                self._send_json({"error": err}, 400)
                return
            out_dir = str(p)
        model = str(data.get("model") or "small").strip() or "small"
        truth = str(data.get("truth") or "").strip().strip('"')
        try:
            doc = rrd.analyze(src, out_dir=out_dir or None, model=model, truth=truth,
                              use_probe=bool(data.get("use_probe", True)))
        except Exception as e:
            self._send_json({"error": "分析失败：%s" % e}, 500)
            return
        if not doc.get("ok") and doc.get("note"):
            # 源目录被写了这种失败必须 4xx/5xx，不能让页面当成功渲染
            self._send_json(dict(doc, error=doc.get("note")), 500)
            return
        self._send_json(doc)

    def _h_post_cut_plan(self, ctx):
        """POST /api/lanes/cut/plan（P35）

        body = {src, out_dir?, model?, min_shot?, max_cuts?, doc?}
        做两件事：读一遍源片（复用 P33 的只读分析）→ 把建议切点排成一份剪辑单。
        **只出字**：不建任务、不切一片、不提交；填不填、改不改、剪不剪都是人点。
        产物（read.json）只落 out_dir，源目录零写入由 analyze 自己证明并写进返回体。
        """
        from lanes import cutlist as cl
        from lanes import reverse_read as rrd
        data = ctx.data if isinstance(getattr(ctx, "data", None), dict) else {}
        if not data:
            self._send_json({"error": "body 必须是 JSON 对象"}, 400)
            return
        src = str(data.get("src") or "").strip().strip('"')
        doc = data.get("doc") if isinstance(data.get("doc"), dict) else None
        if not src and doc is None:
            self._send_json({"error": "需要源片路径 src（或者直接给一份 read 结果 doc）"}, 400)
            return
        if doc is None:
            out_dir = ""
            raw = str(data.get("out_dir") or "").strip().strip('"')
            if raw:
                from server import resolve_output_dir
                p, err = resolve_output_dir(raw)
                if err:
                    self._send_json({"error": err}, 400)
                    return
                out_dir = str(p)
            model = str(data.get("model") or "small").strip() or "small"
            try:
                doc = rrd.analyze(src, out_dir=out_dir or None, model=model,
                                  use_probe=bool(data.get("use_probe", True)))
            except Exception as e:
                self._send_json({"error": "读源片失败：%s" % e}, 500)
                return
            if not doc.get("ok"):
                self._send_json(dict(doc, error=doc.get("note") or "读源片失败"), 500)
                return
        try:
            min_shot = float(data.get("min_shot") or cl.MIN_SHOT_DEFAULT)
        except (TypeError, ValueError):
            min_shot = cl.MIN_SHOT_DEFAULT
        try:
            max_cuts = int(data.get("max_cuts") or cl.MAX_CUTS_DEFAULT)
        except (TypeError, ValueError):
            max_cuts = cl.MAX_CUTS_DEFAULT
        res = cl.build(doc, min_shot=min_shot, max_cuts=max_cuts)
        st = (doc.get("stats") or {})
        self._send_json({
            "ok": bool(res.get("ok")),
            "why": res.get("why") or "",
            "cutlist": res,
            "summary": cl.summarize(res),
            "read": {
                "src": doc.get("src"), "out_dir": doc.get("out_dir"),
                "dur": st.get("dur"), "sentences": st.get("sentences"),
                "chars": st.get("chars"), "transcribed": st.get("transcribed"),
                "suggested_cuts": st.get("suggested_cuts"),
                "engine": doc.get("engine"),
                "zero_write": doc.get("zero_write"),
                "warns": doc.get("warns") or [],
                "at": doc.get("at"),
            },
            # 明确写死：这一步没有提交任何任务，也没有写进 cut 的产出目录
            "submitted": False,
            "wrote_video": False,
        })

    def _h_post_reverse_preview(self, ctx):
        """POST /api/lanes/reverse/preview

        body = {ask, doc?|out_dir?, src?}
        把一句人话翻成 ffmpeg 命令**预览**：一条都不执行、一个文件都不写。
        """
        from lanes import reverse_read as rrd
        data = ctx.data if isinstance(getattr(ctx, "data", None), dict) else {}
        ask = str(data.get("ask") or "").strip()
        if not ask:
            self._send_json({"error": "需要 ask（你想怎么剪）"}, 400)
            return
        doc = data.get("doc") if isinstance(data.get("doc"), dict) else None
        if doc is None:
            raw = str(data.get("out_dir") or "").strip().strip('"')
            if raw:
                from server import resolve_output_dir
                p, err = resolve_output_dir(raw, must_exist=True)
                if err:
                    self._send_json({"error": err}, 400)
                    return
                doc = _read_json(Path(p) / "read.json", None)
                if doc is None:
                    self._send_json({"error": "这个目录里没有 read.json，先点一次「读一遍」"}, 404)
                    return
        if doc is None:
            self._send_json({"error": "没有分析结果可依据：先点「读一遍」，或带上 out_dir"}, 400)
            return
        if data.get("src") and not doc.get("src"):
            doc["src"] = str(data.get("src"))
        self._send_json(rrd.preview(ask, doc))
    # ── P123：起草 / 试听 / 导分轨 ────────────────────────────────────────
