"""handlers_lanes/mixins_codev.py — 成片编辑：详情 / 确认 / 预览 / 重检 / 渲染 / 补丁 / 续开（P191 从 handlers_lanes.py 拆出）。

来源：webapp/handlers_lanes.py 原 L6404–L7601，逐字搬运。唯一改动是把 server 侧的裸名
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
from .costbook import _baseline_last
from .detail import _RERENDER_BUSY, _RERENDER_LOCK, _detail_sig, _gate_ledger, _gate_on, _gate_timeline_url, _gate_wait, _item_tracks, _job_out_dir, _json_put, _out_url, _patch_impact, _read_json, _render_cum, _send_detail_cached
from .rerun import RERUN_TRY_KEEP, rerun_try_group, rerun_try_read
from .sumcache import _sum_drop
from .summaries import _codev_voice_rows, _fill_pick_meta
from .timebook import lane_visit_note, lane_visit_weights


class LanesCodevMixin:
    """成片编辑：详情 / 确认 / 预览 / 重检 / 渲染 / 补丁 / 续开（P191）。

    方法体一字未改；`self` 的解析靠 __init__ 把六个 mixin 组合起来。
    """

    def _h_get_job_codev(self, ctx):
        """GET /api/job/<id>/codev

        返回三样东西：剪辑表（这次到底要画什么）、帧账（渲了多少真帧、复制了几帧）、
        成片。**没有句子、没有音轨、没有图板**——这不是缺字段，是这条支路本来就不该有
        那些数；拿 talk 那套结构去套，只会让"空值"看起来像"坏了"。
        """
        # `m` 在本文件里是约定名（正则 match）。P90 的配乐块曾把 lambda 参数也叫 m，
        # AST 守卫当场判成"用了 m 却没绑 m = ctx.m"，详情页直接红（守卫宁可误报也不放过）。
        # 规矩：这个 handler 里 m 只留给正则，先绑一次再用。
        m = ctx.m
        jid = m.group(1)
        with _deps.jobs_lock:
            job = dict(_deps.jobs.get(jid) or {})
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        lane = job.get("lane") or "drama"
        if lane != "codev":
            self._send_json({"error": "任务「%s」不是代码视频（当前支路：%s）"
                                      % (jid, lane)}, 400)
            return
        out_dir = _job_out_dir(job)
        if out_dir is None or not out_dir.is_dir():
            self._send_json({"error": "产出目录不存在：%s" % out_dir, "lane": lane}, 404)
            return
        # P172：这条片组装一次 127 ms（热态），同一次浏览里会被反复点开。
        t0 = time.perf_counter()
        _sig = _detail_sig(out_dir, job)
        _t_sig = (time.perf_counter() - t0) * 1000.0
        _t1 = time.perf_counter()
        _hit = _deps._detaicache.get("codev", jid, _sig)
        _t_get = (time.perf_counter() - _t1) * 1000.0
        if _hit is not None:
            self._send_json_bytes(_hit, {
                "X-Detail": "hit",
                "X-Detail-Ms": "sig %.1f / get %.1f" % (_t_sig, _t_get),
                            })
            return

        def _rj(name, dflt=None):
            try:
                return json.loads((out_dir / name).read_text(encoding="utf-8"))
            except Exception:
                return dflt

        edit = _rj("edit.json", None) or {}
        fmeta = _rj("frames/frames.json", None) or {}
        report = _rj("codev_report.json", None) or {}
        static = ((fmeta.get("codev") or {}).get("static") or {}) if fmeta else {}
        # P91：成片名以报告为准（试片是 preview.mp4），报告还没写时按盘上有什么找。
        fin_name = str(((report.get("info") or {}).get("final") or "")).strip()
        cand = [fin_name] if fin_name else []
        cand += ["E01.mp4", "preview.mp4"]
        mp4 = out_dir / "final" / (fin_name or "E01.mp4")
        for c in cand:
            if c and (out_dir / "final" / c).is_file():
                mp4 = out_dir / "final" / c
                break
        shots = []
        for sh in (edit.get("shots") or []):
            one = {k: sh.get(k) for k in ("i", "type", "dur", "t0", "t1", "title",
                                          "kicker", "sub", "label", "num", "unit",
                                          "cap", "text", "by")}
            if sh.get("items"):
                one["items"] = sh["items"]
            if sh.get("points"):
                one["points"] = sh.get("raw") or sh["points"]
            shots.append(one)
        # P95：最近一次改表的"改之前/改之后"那张图。写在函数里而不是 lambda 里——
        # 三元嵌套套着三元，本批写歪过一次，不第二次。
        _cs_doc = _rj("contact.sample.json", None) or {}
        _plast = (_cs_doc.get("patches") or [None])[-1] or {}
        _cmp_name = str(_plast.get("cmp") or "")
        _cmp_url = (_out_url(out_dir / _cmp_name)
                    if _cmp_name and (out_dir / _cmp_name).is_file() else "")
        # P97：门是不是"开着却没人等"（服务重启把等门线程带走了）。
        # 这种门点确认也不会继续，页面必须直说，并给一条"重开门"的路。
        from lanes import codev as _cv97
        _g_open = False
        try:
            _g_open = _cv97.gate_open(out_dir)
        except Exception:
            _g_open = False
        _status = str(job.get("status") or "")
        _g_stale = bool(_g_open and _status not in ("running", "queued"))
        _can_reopen = bool(_status not in ("running", "queued")
                           and (out_dir / "edit.json").is_file()
                           and (out_dir / "edit_src.json").is_file())
        # P98：版本帧要问"哪一镜真有版本"，不能信"最后一次改表是哪一镜"。
        # P97 就是这么空掉的：重开门把改表记录清了，详情去问第 1 镜，文件明明在第 3 镜。
        _ver_shot, _versions = 0, []
        try:
            _ver_shot, _vers_raw = _cv97.versions_any(out_dir)
            for v in _vers_raw:
                v["url"] = _out_url(out_dir / "frames" / "sample_prev" / v["file"])
                _versions.append(v)
        except Exception:
            _ver_shot, _versions = 0, []
        # P98：这一轮的采样表留档，和上一轮的并排看节奏。
        _sample_round = 0
        _sample_prev_url = ""
        try:
            _samp = _rj("contact.sample.json", None) or {}
            _sample_round = int(_samp.get("round") or 0)
            # 上一轮不一定是"轮次减一"：第一份留档是从第 7 轮才开始有的，
            # 那种情况下按"轮次减一"去找必然落空，于是永远显示不出对比。
            # 改成扫一遍留档，取"比这一轮早的里面最新的那份"。
            _archs = []
            for _p in out_dir.glob("contact.sample.r*.jpg"):
                try:
                    _r = int(_p.stem.split(".r")[-1])
                except Exception:
                    continue
                if _r != _sample_round:
                    _archs.append((_r, _p))
            if _archs:
                _sample_prev_url = _out_url(sorted(_archs)[-1][1])
        except Exception:
            pass
        # P98：门的总览图（每轮开门/改表/出口）——看这一张就知道折腾了几轮。
        _timeline_url = _gate_timeline_url(out_dir)
        # P98：续渲的省账——这一轮 gate.json 里最后一条 render 事件带着 start_frames。
        _render_start = 0
        _render_shot = 0
        _render_start = 0
        _render_shot = 0
        _render_why = ""
        _render_note = ""
        _render_saved = None
        # P101：上一趟造了多少帧。光说"整段重造 450 帧"没有参照，加一句"上一趟只造了 300 帧"，
        # 才知道这一趟多花在哪。
        _render_prev_start = None
        _scene_sig = ""
        _scene_now = ""
        _gd0 = None
        try:
            _gd0 = _rj("gate.json", None)
            if isinstance(_gd0, dict):
                _renders = []
                for _e in (_gd0.get("events") or []):
                    if _e.get("ev") == "render":
                        _renders.append(_e)
                        _render_start = int(_e.get("start_frames") or 0)
                        _render_shot = int(_e.get("from_shot") or 0)
                        # P99：为什么这么渲（内容没变 / 前缀缺帧 / 按指纹比对）
                        _render_why = str(_e.get("why") or "")
                        _render_note = str(_e.get("note") or "")
                        _render_saved = _e.get("saved_pct")
                if len(_renders) >= 2:
                    _render_prev_start = int(_renders[-2].get("start_frames") or 0)
        except Exception:
            _render_start, _render_shot = 0, 0
        # P101：内核指纹常态化——没变的时候也摆出来，两次截图一对就知道代码动没动。
        try:
            _scene_sig = str((fmeta or {}).get("scene_sig") or "")
            import codev_render as _cr
            _scene_now = _cr.scene_sig()
        except Exception:
            _scene_sig, _scene_now = _scene_sig, ""
        # P101：源表被迁移过（越界柱值写回 0–1）这件事，跑的时候只印在 C1 那一步的说明里，
        # 跑完 job 快照只留最后一步，事后就查不到了。盘上的 migrations.json 端出来。
        _migs = []
        try:
            _md = _rj("migrations.json", None)
            if isinstance(_md, dict):
                _migs = [m for m in (_md.get("items") or []) if isinstance(m, dict)][-3:]
        except Exception:
            _migs = []
        # P103：这一趟前缀比过哪几个点、哪几帧判不了——结构化清单。
        # 只留一句"比过 4 个点"，人看不出是哪四个点，也没法点开核。
        _checked, _unclear, _checked_n, _unclear_n = [], [], 0, 0
        try:
            for _e in (_gd0.get("events") or [] if isinstance(_gd0, dict) else []):
                if _e.get("ev") == "render":
                    _checked = [c for c in (_e.get("checked") or []) if isinstance(c, dict)]
                    _unclear = [c for c in (_e.get("unclear") or []) if isinstance(c, dict)]
                    _checked_n = int(_e.get("checked_count") or len(_checked))
                    _unclear_n = int(_e.get("unclear_count") or len(_unclear))
        except Exception:
            _checked, _unclear, _checked_n, _unclear_n = [], [], 0, 0
        # P103：抽点计划（每镜抽几个、步长多少）与帧图地址——
        # 帧号要能点开看原图，不然"第 120 帧对不上"只是一句话。
        # P106：新任务第一次到门时 `frames.json` 还没写（C4 在门后才渲整段），
        # 抽点计划就整段空着；而"抽多少点、到没到每镜 1 点"恰恰是点头之前要看见的。
        # C3s 现在把同一份计划写进 `contact.sample.json`，这里按 frames.json → 采样表回落。
        _smp = {}
        try:
            _smp = _rj("contact.sample.json", {}) or {}
        except Exception:
            _smp = {}
        _probe_plan = []
        for _src in (fmeta or {}, _smp):
            try:
                _pp = [p for p in ((_src or {}).get("probe_plan") or [])
                       if isinstance(p, dict)]
            except Exception:
                _pp = []
            if _pp:
                _probe_plan = _pp
                break
        # P104：整段抽点上限的账（上限多少、实际多少、压到下限还超没超）。
        _probe_cap = {}
        for _src in (fmeta or {}, _smp):
            try:
                _pc = (_src or {}).get("probe_cap")
            except Exception:
                _pc = None
            if isinstance(_pc, dict) and _pc:
                _probe_cap = _pc
                break
        # P112：这一趟比的到底是哪几帧（清单摘要）。没有这份清单的老任务就是 None，
        # 页面照实说"这一趟没有清单，按计划现算"——不拿现在的计划冒充当时的点。
        _picks_sum = None
        try:
            _pkf = out_dir / "frames" / "probe_picks.json"
            if _pkf.is_file():
                _pk = json.loads(_pkf.read_text(encoding="utf-8") or "{}")
                if isinstance(_pk, dict) and _pk.get("picks"):
                    _picks_sum = {"n": int(_pk.get("n") or len(_pk["picks"])),
                                  "cap": int(_pk.get("cap") or 0),
                                  "at": str(_pk.get("at") or ""),
                                  "first": [int(x) for x in _pk["picks"][:5]],
                                  "src": "picks"}
        except Exception:
            _picks_sum = None
        if _picks_sum is None and (fmeta or {}).get("probe_picks"):
            _pd = fmeta["probe_picks"]
            _picks_sum = {"n": int(_pd.get("n") or 0), "cap": int(_pd.get("cap") or 0),
                          "at": str(_pd.get("at") or ""), "first": [], "src": "account"}
        _frames_url, _frame_ext = "", "jpg"
        try:
            _frame_ext = str((fmeta or {}).get("ext") or "jpg")
            _fr = out_dir / "frames"
            if _fr.is_dir():
                _frames_url = _out_url(_fr) + "/"
        except Exception:
            _frames_url, _frame_ext = "", "jpg"
        # P103：CODEV.md 分层索引——页面第一屏直接读卡片几行，不再各处拼。
        _md_card, _md_url = [], ""
        try:
            _mdf = _rj("codev_md.json", None)
            if isinstance(_mdf, dict):
                _md_card = [str(x) for x in (_mdf.get("card") or [])][:6]
            import codev_md as _cmd
            # P112：附表最多画几行，按这个任务的配置来。写死在代码里的话，人想一屏多看
            # 两行只能改代码重启；只在详情里调 setter（不落盘），每次打开都按当前配置重算。
            try:
                _jcfg = json.loads(job.get("config_json") or "{}") if isinstance(job, dict) else {}
            except Exception:
                _jcfg = {}
            _sr = _jcfg.get("codev_sheet_rows")
            _cmd.set_sheet_rows(_sr if _sr not in (None, "") else 6)
            _body, _card = _cmd.build(out_dir)
            if _card:
                _md_card = _card
            if (out_dir / "CODEV.md").is_file():
                _md_url = _out_url(out_dir / "CODEV.md")
        except Exception:
            _md_card, _md_url = _md_card, ""
        # P107：「当时 vs 现在」并排图清单。图是 codev_md.build 顺手落盘的，
        # 页面只读这张清单，不去猜 `cover_compare_00090.png` 这种名字。
        _cover_cmp = []
        try:
            _cc = _rj("cover_compare.json", None) or {}
            for _k, _v in sorted((_cc.get("frames") or {}).items(),
                                 key=lambda kv: int(kv[0])):
                if not isinstance(_v, dict) or not _v.get("file"):
                    continue
                _f = out_dir / str(_v["file"])
                if not _f.is_file():
                    continue
                _cover_cmp.append({"idx": int(_k), "url": _out_url(_f),
                                   "old": _v.get("old"), "now": _v.get("now"),
                                   # P109：左边那份是"第一次"还是"第 N 版"，页面要说清。
                                   "src": str(_v.get("src") or ""),
                                   "first": bool(_v.get("first"))})
        except Exception:
            _cover_cmp = []
        # P110：留档审计——历史判不了的点里，哪几帧有旧图、哪几帧只有结构度这个数。
        # 文件是 `codev_md.build()` 刚落的（上面那一步），这里只读，不重扫目录。
        _audit = {}
        try:
            _ad = _rj("archive_audit.json", None) or {}
            if isinstance(_ad, dict) and _ad.get("total"):
                _audit = {"total": int(_ad.get("total") or 0),
                          "has_old": int(_ad.get("has_old") or 0),
                          "no_old": int(_ad.get("no_old") or 0),
                          "first_n": int(_ad.get("first_n") or 0),
                          "vers": _ad.get("vers") or [],
                          "rows": [{"idx": int(r.get("idx")), "n": int(r.get("n") or 0),
                                    "vers": r.get("vers") or [],
                                    "has_old": bool(r.get("has_old"))}
                                   for r in (_ad.get("rows") or [])
                                   if isinstance(r, dict)]}
                import codev_md as _cm2
                _audit["text"] = _cm2._archive_text(_ad)
        except Exception:
            _audit = {}
        # P111：按镜的最后一次真算（"我改过的那一镜重算了没有"）。
        _cbs = {}
        try:
            _cb = _rj("cover_by_shot.json", None) or {}
            if isinstance(_cb, dict) and _cb.get("rows"):
                _cbs = {"rows": [{"shot": int(r.get("shot") or 0),
                                  "frames": int(r.get("frames") or 0),
                                  "covered": int(r.get("covered") or 0),
                                  "never": int(r.get("never") or 0),
                                  "last_at": str(r.get("last_at") or ""),
                                  "oldest_at": str(r.get("oldest_at") or ""),
                                  # P112：改过没重算。这一行必须显式搬出来——P110 踩过
                                  # "详情白名单式合并漏键"，新字段不写在这里，页面上永远是空的。
                                  "patched_at": str(r.get("patched_at") or ""),
                                  "patched_n": int(r.get("patched_n") or 0),
                                  "stale": bool(r.get("stale"))}
                                 for r in _cb["rows"] if isinstance(r, dict)],
                        "worst": _cb.get("worst") or {},
                        "covered_shots": int(_cb.get("covered_shots") or 0),
                        "stale": _cb.get("stale") or []}
                import codev_md as _cm3
                _cbs["text"] = _cm3._cover_by_shot_text(_cb)
        except Exception:
            _cbs = {}
        # P111：留档一览（旧版/现版拼一张附表）。图在盘上才给地址，不给就页面不摆。
        _sheet = {}
        try:
            _as = _rj("archive_sheet.json", None) or {}
            _asf = out_dir / str(_as.get("file") or "")
            if _as.get("file") and _asf.is_file():
                _sheet = {"url": _out_url(_asf), "w": _as.get("w"), "h": _as.get("h"),
                          "drawn": int(_as.get("drawn") or 0),
                          "total": int(_as.get("total") or 0),
                          # P113：上限与"是不是被截过"一起给。只给 drawn/total 时，
                          # "1/1" 和 "1/12（只画了 1 行）"长得一样。
                          "cap": int(_as.get("cap") or 0) or None,
                          "truncated": bool(_as.get("truncated")),
                          "rows": _as.get("rows") or []}
        except Exception:
            _sheet = {}
        # P128：最近几次改动（哪一镜、哪个字段、旧→新、什么时候）。详情页要能回溯——
        # 列表行只挂最后一条，点进来才能看"这几轮到底都改了哪儿"。
        _elog = []
        if (out_dir / "edit_log.json").is_file():
            try:
                from lanes import codev as _cv128
                _elog = _cv128.read_edit_log(out_dir, limit=20)
            except Exception:
                _elog = []
        # P135：钉住的状态要**现读** prev/pin.json，不能抄 codev_report.json 里
        # 出片那一刻的账——出片时还没钉，点完钉再开详情依旧写着「钉住这版 30 天」
        # （真机踩过：接口 200，页面文案不动）。这里把现读的 pin 塞回 metrics.prev，
        # 前端那一段本来就读 prevRec.pin，塞进去就跟着动了。
        _pin_now = None
        try:
            from lanes import codev as _cvpin
            _pin_now = _cvpin.prev_pin_read(out_dir / "final")
            _rm = report.get("metrics") if isinstance(report.get("metrics"), dict) else None
            if _rm is not None:
                _pvr = _rm.get("prev")
                if isinstance(_pvr, dict):
                    _pvr["pin"] = _pin_now
                    if isinstance(_pvr.get("dir"), dict):
                        _pvr["dir"]["pin"] = _pin_now
        except Exception:
            _pin_now = None
        _send_detail_cached(self, "codev", jid, out_dir, job, {
            "job": {
                "id": jid, "lane": lane,
                "status": job.get("status", ""),
                "output": job.get("output_rel") or str(out_dir),
                "started_at": job.get("started_at", ""),
                "finished_at": job.get("finished_at", ""),
                "error": job.get("error") or "",
                # 列表/详情同源：C1 的账与 C4 的账都从这里出去
                "shots": len(shots),
                "total_sec": edit.get("total_sec"),
                "fps": edit.get("fps"),
                "size": [edit.get("w"), edit.get("h")] if edit else None,
                "style": edit.get("style"),
                "ar": edit.get("ar"),
                # P91：试片两个数（这条多长 / 整段本来多长）+ 成片文件名
                "preview_sec": edit.get("preview_sec"),
                "preview_of": edit.get("preview_of"),
                "final_name": mp4.name,
            },
            # P89：详情页的「表」那一行要读 total_sec / ar / style / fps。
            # 只给 title+shots 的话页面只能拼出「6 镜 · —s」（P88 同一个坑：
            # 白名单式合并漏键 → 那一行永远拼不出来），所以这四个必须在包里。
            "edit": {"title": edit.get("title") or "", "shots": shots,
                     "total_sec": edit.get("total_sec"),
                     "ar": edit.get("ar"), "style": edit.get("style"),
                     "fps": edit.get("fps"),
                     "preview_sec": edit.get("preview_sec"),
                     "preview_of": edit.get("preview_of"),
                     "estimate": edit.get("estimate") or {}},
            # P135：续跑试过的每一次（成功起跑 / 400 / 409 / 材料不足）都在这里。
            # 原来只有起跑成功那一次落盘，被挡回去的尝试一个字都不留——
            # 人记得点过三次续跑，翻目录却什么都没有。
            "rerun_try": rerun_try_read(out_dir, limit=5),
            "rerun_try_n": len(rerun_try_read(out_dir, limit=RERUN_TRY_KEEP)),
            # P136：6 条几乎一样的"已起跑（第 n 次）"折成一行结论。
            # 逐条仍给（`rerun_try`），只是默认不再一股脑铺开。
            "rerun_try_sum": rerun_try_group(rerun_try_read(out_dir, limit=RERUN_TRY_KEEP)),
            # P128：最近几次改动（哪一镜、哪个字段、旧→新、什么时候）。列表行只挂最后一条，
            # 详情页给最近 20 条，用来回答"这几轮到底都改了哪儿"。
            "edit_log": _elog,
            # P129：有无账文件要分开说。P128 以前建的 run 没有 edit_log.json，
            # 页面不能把它显示成"改过但没记录"，那会让人以为改动丢了。
            "edit_log_has": bool((out_dir / "edit_log.json").is_file()),
            "frames": {
                "frames": fmeta.get("frames"),
                "expect": fmeta.get("expect"),
                "rendered": static.get("rendered"),
                "copied": static.get("copied"),
                "reuse_pct": (round(100.0 * (static.get("copied") or 0)
                                    / max(1, fmeta.get("frames") or 1), 1)
                              if fmeta else None),
                "sec_forces": static.get("sec_forces"),
                "hud_bar": fmeta.get("hud_bar"),
                "ext": fmeta.get("ext"),
                # P113：版面几何（条顶 / 内容可用底边 / 压条次数）。C4 渲完整段时
                # 由场景里的 window.__geom 报回来，落进 frames.json 的 codev.static.geom。
                # 没有这一块（老目录、老场景）就整块不挂——"没量"和"量了没问题"不能长一样。
                "geom": (static.get("geom") or None),
            },
            "report": {
                "at": report.get("at") or "",
                "ok": report.get("ok"),
                "problems": report.get("problems") or [],
                "warnings": report.get("warnings") or [],
                "info": report.get("info") or {},
                "metrics": report.get("metrics") or {},
            },
            "final": {
                "mp4_url": _out_url(mp4) if mp4.is_file() else "",
                "mp4_bytes": mp4.stat().st_size if mp4.is_file() else 0,
                "name": mp4.name,
            },
            "dirs": {"scene_html": _out_url(out_dir / "scene.html")
                     if (out_dir / "scene.html").is_file() else ""},
            # P90：接触表与配乐两块。没有就整块 null，让页面显示"没拼/没生成"，
            # 而不是显示一堆 0——0 会被当成"拼了但 0 格"。
            "contact": (lambda c: None if not c else {
                "jpg_url": _out_url(out_dir / "contact.jpg")
                if (out_dir / "contact.jpg").is_file() else "",
                "shots": c.get("shots"), "cols": c.get("cols"), "rows": c.get("rows"),
                # P120：按镜折要用格子尺寸和格内的账。整张图不重画，页面按这个把每格
                # 裁出来（tile 是格子的宽高，label 是格子下面那行标题的高度）。
                "tile": c.get("tile"), "label_h": c.get("label_h"),
                "cells": c.get("cells") or [],
                "min_dist": c.get("min_dist"), "dupes": c.get("dupes") or [],
                "missing": c.get("missing") or [], "at": c.get("at") or "",
            })(_rj("contact.json", None)),
            # P93：采样表（每镜 1 帧）。门停在它上面，所以它必须能单独显示——
            # 只给整段接触表的话，等门的人看到的是一张还不存在的图。
            "contact_sample": (lambda c: None if not c else {
                "jpg_url": _out_url(out_dir / "contact.sample.jpg")
                if (out_dir / "contact.sample.jpg").is_file() else "",
                "shots": c.get("shots"), "cols": c.get("cols"), "rows": c.get("rows"),
                "min_dist": c.get("min_dist"), "dupes": c.get("dupes") or [],
                "missing": c.get("missing") or [], "at": c.get("at") or "",
                "sample_ms": c.get("sample_ms"),
                # P94：这条任务在门上"采样一共花了多久"，以及改过哪几处。
                # 只给最后一次的 sample_ms 会让"改了三镜"看起来跟没改一样便宜。
                "sample_total_ms": c.get("sample_total_ms") or c.get("sample_ms"),
                "patches": c.get("patches") or [],
                "cost": c.get("cost") or None,
                # P95：最近一次改表的"改之前 / 改之后"。采样表里只有"改之后"，
                # 人要判断这一改是变好还是变坏，得先在脑子里记住上一版。
                "compare_url": _cmp_url,
                "last_patch": (_plast or None),
                "frames_got": (c.get("sample") or {}).get("got"),
                "frames_idx": (c.get("sample") or {}).get("idx") or [],
                "launch_ms": (c.get("sample") or {}).get("launch_ms"),
            })(_rj("contact.sample.json", None)),
            "audio": (lambda au: None if not au else {
                "wav_url": _out_url(out_dir / "audio" / "music.wav")
                if (out_dir / "audio" / "music.wav").is_file() else "",
                "hits": au.get("hits"), "sec": au.get("sec"),
                "rms_db": au.get("rms_db"), "peak_db": au.get("peak_db"),
                "root_hz": au.get("root_hz"), "seed": au.get("seed"),
                "gen_ms": au.get("gen_ms"), "bytes": au.get("bytes"),
                # P91：卡点强度三件（强度 / 卡点增益 / 侧链压了多少 dB）。
                # 少给这三个，页面那行就只剩"强度 —"，等于旋钮转了看不出转了多少。
                "intensity": au.get("intensity"), "hit_gain": au.get("hit_gain"),
                "duck_db": au.get("duck_db"),
                # P126：卡点落在第几秒。以前这个数只在导出说明与时间条上，
                # 详情页只写"8 次卡点"——想听那个点还得自己拖进度条猜。
                "hit_at": au.get("hit_at") or [],
                "meter": au.get("meter") or "rms",
            })(_rj("audio/music.json", None)),
            # P119：旁白（C7）。页面必须有这一行——只在 report 里写"人声 3 句"，
            # 详情页只看得到「配乐 3 次卡点」，谁也不会想到这片子已经有人在说话。
            # 字段名照 voice.json 映射一遍（那边音色叫 voice，页面叫 name）。
            "voice": (lambda vv: None if not vv else {
                "n": vv.get("n"), "sec": vv.get("sec"),
                "speech_sec": vv.get("speech_sec"),
                "over_n": vv.get("over_n") or 0, "trim_n": vv.get("trim_n") or 0,
                "engine": vv.get("engine"), "name": vv.get("voice"),
                "rate": vv.get("rate"), "gen_ms": vv.get("gen_ms"),
                "lines": vv.get("lines") or [], "why": vv.get("skipped") or "",
                # P120：语速挑档与句前留白（老账里没有这些键，缺就回退成"没做"）
                "fit": vv.get("fit"), "gap_ms": vv.get("gap_ms"),
                "rate_mix": vv.get("rate_mix") or {},
                "over_used": vv.get("over_n_used") or 0,
                "wav_url": _out_url(out_dir / "audio" / "voice.wav")
                if (out_dir / "audio" / "voice.wav").is_file() else "",
            })(_rj("audio/voice.json", None)),
            # P120：这一片的"念法"覆盖表。页面要能就地改某一镜念什么——
            # 只把 lines 里的 text 显示出来不够，人得有个能写的地方。
            "voice_text": (lambda d: {str(k): v for k, v in (d.get("texts") or {}).items()}
                           if isinstance(d, dict) and isinstance(d.get("texts"), dict) else {})(_rj("audio/voice_text.json", None)),
            # 逐镜三态（auto / set / off），被清成"不念"的镜也在里面
            "voice_text_rows": _codev_voice_rows(out_dir),
            # P92：确认门。三个布尔 + 两个数就够页面把话说清：
            # 要不要门（required）、现在是不是正在等（waiting）、点过没有（confirmed）。
            # 没确认时**前端必须看得见按钮**，否则这道门就是把人锁在门外。
            "gate": {
                "required": _gate_on(job),
                "state": _deps._jr._job_gate_state(jid),
                "confirmed": bool(_deps._jr._job_gate_ok(jid)),
                "waiting": _deps._jr._job_gate_state(jid) == "waiting",
                "wait_sec": _gate_wait(job),
                "contact_ready": (out_dir / "contact.jpg").is_file(),
                # P93：门看的是哪张表。采样表 = 每镜 1 帧（整段还没渲）；
                # 全表 = P92 那种"渲完了才停"的退路。
                "sheet": ("sample" if (out_dir / "contact.sample.jpg").is_file()
                          else ("full" if (out_dir / "contact.jpg").is_file() else "")),
                "sample_ready": (out_dir / "contact.sample.jpg").is_file(),
                "rendered_frames": len([x for x in (out_dir / "frames").glob("[0-9]*.*")
                                        if x.suffix.lower() in (".jpg", ".png")])
                if (out_dir / "frames").is_dir() else 0,
                # P94：改表这条路要页面上有入口，入口要知道"现在能不能改"和"改过几次"。
                "can_patch": (_deps._jr._job_gate_state(jid) == "waiting"),
                "rev": _deps._jr._job_gate_rev(jid),
                "rev_note": _deps._jr._job_gate_rev_note(jid),
                # P95：门因改表续期——"这一轮最多等多少"和"一共等了多少"要分开说。
                "renewals": ((_gate_ledger(out_dir) or {}).get("renewals") or 0),
                # P95：并排图得挂在门上。只在改表接口的返回值里给，人一刷新页面
                # 这张图就没了——"改完能再看一眼"变成"只在你点完那 20 秒里能看"。
                "compare_url": _cmp_url,
                # P96：并排图几格（2 或 3）。页面据此换标题，不然三格图还写着"改之前/改之后"。
                "compare_panels": ((_plast or {}).get("cmp_panels") or 0),
                # P96：每一镜"改了会连带动几镜"。越靠前越贵这件事，写在按钮旁边
                # 才有人按它做决定；藏在文档里等于没说。
                "patch_impact": _patch_impact(_rj("edit.json", None) or {}),
                "ledger": _gate_ledger(out_dir),
                # P97：门半路断了（服务重启）→ 页面要红着说"点确认也不会继续"，
                # 并把"重开门"摆出来；能重开的前提是盘上还有源表与 edit.json。
                "stale": _g_stale,
                "stale_note": ("门是半路断的：等门的线程随服务重启没了，"
                               "现在点确认也不会继续。点「重开门」会重新采样、重新等一次门。"
                               if _g_stale else ""),
                "can_reopen": _can_reopen,
                "reopen_count": _cv97.reopen_count(out_dir),
                # P97-1c：重开门会换一份新账，旧账收进 gate.prev<n>.json；
                # 页面要能说清"这是第几轮、上一轮在哪"。
                "round": (_cv97.gate_prev(out_dir) or {}).get("round", 1),
                "prev_gate": (_cv97.gate_prev(out_dir) or {}).get("prev", ""),
                # P97：这一镜留过的全部版本（不只是"上一版"），给"看全部 N 版"用。
                "versions_shot": _ver_shot,
                "versions": _versions,
                # P98：这一轮与上一轮的采样表（并排看节奏变化），以及门的总览图。
                "sample_round": _sample_round,
                "sample_prev_url": _sample_prev_url,
                "sample_url": (_out_url(out_dir / "contact.sample.jpg")
                               if (out_dir / "contact.sample.jpg").is_file() else ""),
                "timeline_url": _timeline_url,
                # P98：这一轮从哪一镜开始续渲、省了多少帧（没改表就是 0）。
                "render_start": _render_start,
                "render_from_shot": _render_shot,
                # P99：为什么这么渲，以及"一帧没渲"和"前缀缺帧退回整段"两种特例。
                # P100：还有第三种——画帧内核变了（表没改也得整段重造）。
                "render_why": _render_why,
                "render_note": _render_note,
                "render_saved_pct": _render_saved,
                # P101：上一趟的起渲帧（整段重造时用来说明"这趟比上趟多造多少帧"），
                # 以及内核指纹（常态显示，不只在变了的时候说）。
                "render_prev_start": _render_prev_start,
                # P106：整条片子的累计渲账（跨轮求和）。单轮那几句只说这一轮省了，
                # "一共烧了多少"只能从这里看。
                "render_cum": _render_cum(out_dir),
                "scene_sig": _scene_sig,
                "scene_sig_now": _scene_now,
                "scene_sig_same": (bool(_scene_sig) and _scene_sig == _scene_now),
                # P101：最近三条迁移（跑完也能查，不用翻 C1 那一步的日志）
                "migrations": _migs,
                # P103：前缀比过哪四个点、哪几帧判不了（结构化，可逐条摆）
                # P113：每一项再补「属哪一镜、第几秒」——页面上只有帧号时，
                # 要判"第 232 帧是不是我改的那镜"得自己拿 232 除 fps 再对镜头表。
                "render_checked": _fill_pick_meta(_checked, edit),
                "render_unclear": _fill_pick_meta(_unclear, edit),
                "render_checked_n": _checked_n,
                "render_unclear_n": _unclear_n,
                # P103：每镜抽了几个点、步长多少
                "probe_plan": _probe_plan,
                # P104：整段抽点上限（镜头一多就按比例压，压到每镜 2 点为下限）
                "probe_cap": _probe_cap,
                # P112：比点清单摘要（哪几帧、按谁的上限、什么时候落的）
                "probe_picks": _picks_sum,
                # P103：帧图目录（拼帧号点开看原图）与扩展名
                "frames_url": _frames_url,
                "frame_ext": _frame_ext,
                # P103：CODEV.md 分层索引——卡片几行 + 文件地址
                "md_card": _md_card,
                "md_url": _md_url,
                # P107：历史判不了的点，有旧快照的给「当时 vs 现在」并排图。
                # 只给清单（帧号 + 地址 + 两个结构度），缩略图怎么摆由页面决定；
                # 没旧图的那几帧不会出现在这里——页面照实写"没留图"，不拿新图冒充。
                "cover_compare": _cover_cmp,
                # P110：留档审计（历史判不了的点各留了几份旧图，一次数清）
                "archive_audit": _audit,
                # P111：按镜的最后一次真算
                "cover_by_shot": _cbs,
                # P111：留档一览（一张附表，旧版/现版并排）
                "archive_sheet": _sheet,
                # P108：探活那份账（`at` 落过盘，刷新/重启都还是同一句「上次探于…」）。
                "frames_alive": _deps._jr.job_frames_alive(jid),
                # P108：一根柱改过几次，连成一条轨迹给页面直接摆。
                "item_tracks": _item_tracks(out_dir),
                # P131：最近一次两版并排的画质（见 `_baseline_last` 的说明）
                "baseline": _baseline_last(),
            },
        })

    def _h_post_job_confirm(self, ctx):
        """POST /api/job/<id>/confirm（P92）

        确认门的"点头"。只做一件事：给这个任务发一张门票。
        门票同时落内存与磁盘（`webapp/.jobs/<jid>.gate`），因为等确认时用户
        完全可能重启一次服务——点过的头不该白点。
        """
        jid = ctx.m.group(1)
        with _deps.jobs_lock:
            job = dict(_deps.jobs.get(jid) or {})
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        if (job.get("lane") or "") != "codev":
            self._send_json({"error": "任务「%s」不是代码视频，没有确认门" % jid}, 400)
            return
        # P98：记下是谁点的头（页面 / 脚本 / 接口调用方自报的名字）。
        _by = "api"
        try:
            _d = ctx.data if isinstance(getattr(ctx, "data", None), dict) else {}
            _by = str(_d.get("via") or self.headers.get("X-Lanes-Via") or "api")[:24]
        except Exception:
            _by = "api"
        _deps._jr.set_gate_by(jid, _by)
        ok = _deps._jr.gate_mark(jid, why="detail-button")
        if not ok:
            self._send_json({"error": "门票没发出去（任务已不在运行表里）"}, 409)
            return
        self._send_json({"ok": True, "id": jid,
                         "gate": {"confirmed": True,
                                  "state": _deps._jr._job_gate_state(jid)}}) 

    def _h_post_job_open_note(self, ctx):
        """POST /api/job/<id>/open-note（P130）

        "点开了某一条"这个动作的记账口。前端只在用户**手动点开**详情时调它
        （轮询刷新不调），所以一条任务被盯着看十分钟也只记一次——这是它和
        "打开支路"（每次进列表都算）的分工，也是预热权重里 open 值 3 条的由来。

        只记事实，不改任务状态，也不碰产物。任务不在表里就老实回 404。
        """
        jid = ctx.m.group(1)
        with _deps.jobs_lock:
            job = dict(_deps.jobs.get(jid) or {})
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        lane = str(job.get("lane") or "").strip()
        if lane:
            lane_visit_note(lane, "open")
        self._send_json({"ok": True, "id": jid, "lane": lane,
                         "weights": lane_visit_weights()})

    def _h_post_job_media_check(self, ctx):
        """POST /api/job/<id>/media-check（P160）

        对**已经出片**的成片重跑一遍体检，写 `final_checks.json`：不改报告、
        不重跑管线、不动成片。为什么要有这条：体检结果原来只跟着报告走，而报告是
        「这一趟跑成什么样」的快照——只是想量一下「这条片子现在还行不行」，
        不该为了量一次重烧一条片。门限改过之后也需要一个立刻复检的口子。
        """
        jid = ctx.m.group(1)
        with _deps.jobs_lock:
            job = dict(_deps.jobs.get(jid) or {})
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        lane = str(job.get("lane") or "")
        if lane not in ("talk", "codev", "drama"):
            self._send_json({"error": "「%s」这一路没有成片体检（只有口播与代码视频有）" % lane}, 400)
            return
        # 产出目录：内存表里叫 output_dir（绝对路径），列表接口吐给页面的是 output_rel。
        # 只认 `output` 的话这里拿到空串 → Path("") 就是当前目录（它当然是个目录），
        # 于是一条真有成片的任务也报"final/ 下没有成片"——错得还挺理直气壮。
        out_dir = Path(str(job.get("output_dir") or ""))
        if not str(job.get("output_dir") or ""):
            out_dir = Path(str(job.get("output_rel") or job.get("output") or ""))
        if not out_dir.is_dir():
            self._send_json({"error": "产出目录不在：%s" % out_dir}, 404)
            return
        from lanes import mediacheck as _mc
        # 成片在哪儿：口播固定 final/E01.mp4；代码视频按报告的 info.final 找，
        # 报告读不出来就按 E01 / preview 两个名字试——试片也得能体检。
        cands = []
        rep = {}
        if lane == "codev":
            try:
                rep = json.loads((out_dir / "codev_report.json").read_text(encoding="utf-8"))
                nm = str((rep.get("info") or {}).get("final") or "").strip()
                if nm:
                    cands.append(out_dir / "final" / nm)
            except Exception:
                rep = {}
            cands += [out_dir / "final" / "E01.mp4", out_dir / "final" / "preview.mp4"]
        else:
            cands.append(out_dir / "final" / "E01.mp4")
        mp4 = next((p for p in cands if p.is_file()), None)
        if mp4 is None:
            self._send_json({"error": "final/ 下没有成片，先跑一条"}, 404)
            return
        want_voice = True
        if lane == "codev":
            # 有没有旁白看 voice.json，不猜：纯配乐片不拿「大半时间没声」说事
            try:
                want_voice = bool((json.loads(
                    (out_dir / "audio" / "voice.json").read_text(encoding="utf-8")) or {}).get("n"))
            except Exception:
                want_voice = False
        # P161：按片型取档。重检必须跟当初出片时同一档，否则同一部片
        # 「出片那趟没过、重检一次过了」，人只会更不信这份账。
        prof = "talk"
        if lane in ("codev", "drama"):
            try:
                _ed = json.loads((out_dir / "edit.json").read_text(encoding="utf-8")) or {}
            except Exception:
                _ed = {}
            prof = "short" if _ed.get("preview_sec") else "codev"
        md = _mc.probe(mp4, with_hum=True)
        try:
            _sf = (out_dir / "edit.json") if lane in ("codev", "drama") else (out_dir / "shot_plan.json")
            md["shots"] = _mc.probe_shots(
                (json.loads(_sf.read_text(encoding="utf-8")) or {}).get("shots"), profile=prof)
        except Exception:
            pass
        cfg = _mc.load_cfg(force=True, profile=prof)   # 人刚改过门限：这条接口按现在的配置量
        judged = _mc.judge(md, want_voice=want_voice, cfg=cfg, profile=prof)
        rec = _mc.write_record(out_dir, md, judged, cfg, profile=prof)
        self._send_json({"ok": True, "id": jid, "file": "final_checks.json",
                         "judge": judged, "media": md, "profile": prof,
                         "cfg": {k: v for k, v in cfg.items() if k not in ("bad", "file")},
                         "cfg_bad": cfg.get("bad") or [],
                         "at": (rec or {}).get("at") or ""})

    def _h_post_job_codev_prev_pin(self, ctx):
        """POST /api/job/<id>/codev/prev-pin（P135）

        body = `{"days": 30}` 钉住 / `{"off": true}` 解钉 / `{"days": 0}` 同解钉。

        为什么要一条专门的接口：prev 留档口径（off / 1h / manual）管的是"默认留多久"，
        而"这一版我要留着当参照"是点名的一件事——想留一版就把整条口径拉到 30 天，
        顺带把所有 prev 都留 30 天，盘上白占。钉住只保护点名的那几份。
        这条接口只动 `final/prev/pin.json`，不碰成片、不改任务状态。
        """
        jid = ctx.m.group(1)
        with _deps.jobs_lock:
            job = dict(_deps.jobs.get(jid) or {})
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        if (job.get("lane") or "") != "codev":
            self._send_json({"error": "任务「%s」不是代码视频，没有 prev 可钉" % jid}, 400)
            return
        out_dir = _job_out_dir(job)
        if out_dir is None or not out_dir.is_dir():
            self._send_json({"error": "产出目录不存在：%s" % out_dir}, 404)
            return
        d = ctx.data if isinstance(getattr(ctx, "data", None), dict) else {}
        off = bool(d.get("off"))
        days = d.get("days")
        # 不传 days 也不说 off：当作"钉 30 天"。前端两态按钮各自都带参数，
        # 这一条只是让手打 curl 的人不至于因为漏字段而报 400。
        final_dir = out_dir / "final"
        from lanes import codev as _cv
        r = _cv.prev_pin_write(final_dir, days=days, off=off)
        if not r.get("ok"):
            self._send_json({"error": r.get("why") or "钉没成"}, 400)
            return
        # P136：pin.json 落在 final/prev/ 里，改不到 out_dir 的签名 —— 不点名作废的话，
        # 点完钉列表行十分钟内还是"没钉"。
        _sum_drop(out_dir)
        self._send_json({"ok": True, "off": bool(r.get("off")),
                         "pin": r.get("pin"),
                         "dir": _cv.prev_dir_stat(final_dir)})

    def _h_post_job_codev_probe(self, ctx):
        """POST /api/job/<id>/codev/probe（P106）

        body = {"ok": true, "picks": [0, 232, 464], "hits": 3}

        探活是浏览器发起的一串 GET，服务端自己不知道结果；不落盘的话，
        页面一刷新就退回"什么都在"，列表和详情立刻说两种话（P105 就是这么来的）。
        所以让前端把结论回传，服务端落一份 `<jid>.alive`，列表接口读它。
        这条接口**只记事实**，不改任务状态、不碰产物。
        """
        jid = ctx.m.group(1)
        with _deps.jobs_lock:
            job = dict(_deps.jobs.get(jid) or {})
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        d = ctx.data if isinstance(getattr(ctx, "data", None), dict) else {}
        if "ok" not in d:
            self._send_json({"error": "需要 ok：这一批探活过不过"}, 400)
            return
        ok = bool(d.get("ok"))
        picks = d.get("picks") if isinstance(d.get("picks"), list) else []
        dead = d.get("dead") if isinstance(d.get("dead"), list) else []
        # P109：来源一起落账（auto 自动探 / ui 人手点 / api 脚本），页面才分得清"验没验过"。
        by = str(d.get("by") or d.get("via") or "api")[:24]
        # P110：逐点耗时一起收（前端量的是 Range 请求的往返墙钟毫秒）。
        ms = d.get("ms") if isinstance(d.get("ms"), list) else []
        doc = _deps._jr.frames_alive_mark(jid, ok, picks=picks, hits=d.get("hits"),
                                    dead=dead, by=by, ms=ms)
        self._send_json({"ok": True, "frames_dead": (not ok),
                         "at": doc.get("at"), "picks": doc.get("picks"),
                         "hits": doc.get("hits"), "dead": doc.get("dead"),
                         "by": doc.get("by"), "ms": doc.get("ms") or [],
                         # P111：这一趟的耗时摘要与最近几次的历史，页面直接摆，不再自己算。
                         "hist": doc.get("hist") or []})

    def _h_post_job_codev_recheck(self, ctx):
        """POST /api/job/<id>/codev/recheck（P111）

        「再对一次账」：把缺账轮现在的对账结论重算一遍。

        为什么要这么一条：对账是 `codev_md.build()` 在生成报告那一刻算的，
        归档账（`gate.prev<N>.json`）后来补齐了也还是旧结论——人只能重启服务
        或把详情关掉再开一次，才知道有没有补上。这条接口只做重算与比对：
        不写产物、不改任务、不碰门。
        """
        jid = ctx.m.group(1)
        with _deps.jobs_lock:
            job = dict(_deps.jobs.get(jid) or {})
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        if (job.get("lane") or "") != "codev":
            self._send_json({"error": "任务「%s」不是代码视频，没有门账可对" % jid}, 400)
            return
        out_dir = _job_out_dir(job)
        if out_dir is None or not out_dir.is_dir():
            self._send_json({"error": "产出目录不存在：%s" % out_dir}, 404)
            return
        import codev_md as _cm
        try:
            events = _cm._gate_events(out_dir)
            exits = _cm._gate_exits(out_dir)
            fmeta = _read_json(out_dir / "frames" / "frames.json", {}) or {}
            try:
                rounds = int((_read_json(out_dir / "gate.json", {}) or {}).get("round") or 0)
            except Exception:
                rounds = 0
            cum = _cm._cum_stats(events, int(fmeta.get("frames") or 0), rounds)
            gaps = _cm._gap_detail(events, cum.get("no_render") or [], exits=exits)
        except Exception as e:
            self._send_json({"error": "重算失败：%r" % (e,)}, 500)
            return
        rows = []
        for g in gaps:
            rows.append({"round": g.get("round"), "kind": g.get("kind"),
                         "exit": g.get("exit"),
                         "exit_verdict": g.get("exit_verdict"),
                         "exit_check": g.get("exit_check")})
        ok_n = sum(1 for r in rows if r.get("exit_verdict") == "ok")
        self._send_json({"ok": True, "id": jid,
                         "rounds": rows, "n": len(rows), "ok_n": ok_n,
                         "exits": {str(k): v for k, v in (exits or {}).items()},
                         "at": __import__("time").strftime("%Y-%m-%d %H:%M:%S")})

    def _h_post_job_codev_render(self, ctx):
        """POST /api/job/<id>/codev/render（P113）

        body = {"shot": 2}（可选，不传就是整段 start=0）

        「改过没重算」那一行就地补算：从这一镜的起始帧续渲到片尾，不重出任务、
        不回门里。和 C4 走的是**同一个函数**（`codev_render.render(start=)`），
        所以省帧的规则、前缀帧校验都还是那一套，没有第二条渲染路。

        为什么后台线程：一镜两三秒的片子也要渲几十帧（十几秒到几分钟），
        同步跑会把 HTTP 拖到超时，页面就成了"点下去没反应"。这里立刻返回
        `{started: true}`，进度靠页面轮询列表（状态在 `<jid>.rerender.json` 里）。
        同一条任务同时只许一趟：重复点返回 409，不排队也不并行。
        """
        jid = ctx.m.group(1)
        with _deps.jobs_lock:
            job = dict(_deps.jobs.get(jid) or {})
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        out_dir = _job_out_dir(job)
        if out_dir is None or not out_dir.is_dir():
            self._send_json({"error": "这条任务还没有产物目录"}, 400)
            return
        edit = _read_json(out_dir / "edit.json", {}) or {}
        shots = edit.get("shots") or []
        if not shots:
            self._send_json({"error": "剪辑表还没落盘（C1 没跑到）"}, 400)
            return
        d = ctx.data if isinstance(getattr(ctx, "data", None), dict) else {}
        try:
            shot_no = int(d.get("shot") or 0)
        except (TypeError, ValueError):
            shot_no = 0
        if shot_no and not (1 <= shot_no <= len(shots)):
            self._send_json({"error": "镜号超范围：1–%d" % len(shots)}, 400)
            return
        fps = int(edit.get("fps") or 30) or 30
        if shot_no:
            t0 = float(shots[shot_no - 1].get("t0") or 0.0)
            start = max(0, int(round(t0 * fps)))
        else:
            start = 0
        key = str(jid)
        with _RERENDER_LOCK:
            if key in _RERENDER_BUSY:
                self._send_json({"error": "这条已经在重算中，等它跑完再点",
                                 "started": False, "start": start}, 409)
                return
            _RERENDER_BUSY.add(key)
        _json_put(out_dir / "rerender.json",
                  {"at": __import__("time").strftime("%Y-%m-%d %H:%M:%S"),
                   "shot": shot_no or None, "start": start,
                   "status": "running", "msg": ""})

        def _work():
            msg, status = "", "done"
            try:
                import codev_render as _cr2
                frames = out_dir / "frames"
                ext, static, log = _cr2.render(
                    edit, frames, reuse=True, max_copy=6,
                    ext=str(edit.get("ext") or "jpg"), start=start)
                msg = "渲了 %s 帧 / 复制 %s" % (static.get("rendered"), static.get("copied"))
                # 重算完必须把帧账补回去：只渲了后半段，`frames.json` 若还是旧帧数，
                # 页面就会说"帧数不对"——那是账没更新，不是片子坏了。
                # P113：`static` 也要并回去。它带着这一趟的真渲/复制计数、耗时，
                # 以及版面几何（geom）——只更帧数的话，页面上的"条顶/安全区"永远是旧的。
                try:
                    doc = _read_json(frames / "frames.json", {}) or {}
                    doc["frames"] = _cr2.frame_stats(frames, ext)
                    doc.setdefault("v", 1)
                    _cvd = doc.get("codev") if isinstance(doc.get("codev"), dict) else {}
                    _st = _cvd.get("static") if isinstance(_cvd.get("static"), dict) else {}
                    _st.update(static or {})
                    _cvd["static"] = _st
                    _cvd["render_start"] = start
                    doc["codev"] = _cvd
                    _json_put(frames / "frames.json", doc)
                except Exception:
                    pass
            except Exception as e:
                status, msg = "failed", "%r" % (e,)
            finally:
                with _RERENDER_LOCK:
                    _RERENDER_BUSY.discard(key)
                _json_put(out_dir / "rerender.json",
                          {"at": __import__("time").strftime("%Y-%m-%d %H:%M:%S"),
                           "shot": shot_no or None, "start": start,
                           "status": status, "msg": msg})

        t = threading.Thread(target=_work, name="codev-rerender-%s" % jid, daemon=True)
        t.start()
        self._send_json({"ok": True, "started": True, "shot": shot_no or None,
                         "start": start,
                         "msg": ("从第 %d 帧（第 %d 镜开头）续渲到片尾" % (start, shot_no))
                                if shot_no else "整段从头重渲"})

    def _h_post_job_codev_patch(self, ctx):
        """POST /api/job/<id>/codev/patch（P94）

        body = {"shot": 3, "fields": {"title": "…", "dur": 5.6}}

        门停着的时候就地改一镜：改源表 → 重跑一遍校验 → 只重采"改动位及之后"的镜
        → 重拼采样表。**门没停着就拒**：这条接口的全部意义是"看着表改"，C4 已经在
        烧整段的时候改表，等于给一条正在渲的片子换剧本。
        """
        jid = ctx.m.group(1)
        with _deps.jobs_lock:
            job = dict(_deps.jobs.get(jid) or {})
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        if (job.get("lane") or "") != "codev":
            self._send_json({"error": "任务「%s」不是代码视频，没有可改的剪辑表" % jid}, 400)
            return
        out_dir = _job_out_dir(job)
        if out_dir is None or not out_dir.is_dir():
            self._send_json({"error": "产出目录不存在：%s" % out_dir}, 404)
            return
        state = _deps._jr._job_gate_state(jid)
        if state != "waiting":
            self._send_json({"error": "门现在没在等（state=%s），改表只能在门停着的时候做"
                                      % (state or "none"),
                             "gate": {"state": state}}, 409)
            return
        data = ctx.data if isinstance(getattr(ctx, "data", None), dict) else {}
        shot = data.get("shot")
        fields = data.get("fields")
        if not isinstance(fields, dict) or not fields:
            self._send_json({"error": "需要 fields：要改哪些字段，例如 {\"title\": \"新标题\"}"}, 400)
            return
        if len(fields) > 8:
            self._send_json({"error": "一次最多改 8 个字段（改多了不如重提一张表）"}, 400)
            return
        from lanes import codev as _cv
        # P98：改表也记账记人——是人在页面上改的，还是脚本推的。
        _via = str(data.get("via") or self.headers.get("X-Lanes-Via") or "api")[:24]
        _deps._jr.set_gate_by(jid, _via)
        res = _cv.apply_patch(out_dir, jid, shot, fields, by=_via,
                              cfg=(job.get("config") or {}))
        if not res.get("ok"):
            probs = res.get("problems") or ["改表失败"]
            # 422 = 表改完不成立（时长越界、字段不认识）；409 = 现场不在了（缺源表）
            code = 409 if any("缺 edit" in p for p in probs) else 422
            body = {"error": "；".join(probs[:4]), "problems": probs}
            body.update({k: v for k, v in res.items() if k not in ("edit", "problems")})
            self._send_json(body, code)
            return
        _cmp = res.get("compare") or {}
        _cmp_file = str(_cmp.get("file") or "")
        _cmp_url = (_out_url(out_dir / _cmp_file)
                    if _cmp_file and (out_dir / _cmp_file).is_file() else "")
        self._send_json({"ok": True, "id": jid, "shot": res.get("shot"),
                         "noop": bool(res.get("noop")),
                         "applied": res.get("applied") or {},
                         "resampled": res.get("resampled") or [],
                         "reused": res.get("reused"),
                         "ms": res.get("ms"),
                         "total_sec": res.get("total_sec"),
                         "frames": res.get("frames"),
                         # P95：改完当场给三样东西——前后并排一张图、跟相邻镜重了的提醒、
                         # 以及"这一改把采样堆到整段预估的几成"。
                         "compare_url": _cmp_url,
                         # P96：并排图现在是两格还是三格，页面照这个换标题，
                         # 不然三格图还写着"改之前 / 改之后"，读起来对不上。
                         "compare_panels": (_cmp.get("panels") or 0),
                         "dupes": res.get("dupes") or [],
                         "cost": res.get("cost") or None,
                         "hint": res.get("hint") or "",
                         # P96：这次改表连带动了几镜（改动位及之后都要重采）。
                         "impact": res.get("impact") or None,
                         "gate": {"state": _deps._jr._job_gate_state(jid),
                                  "rev": _deps._jr._job_gate_rev(jid)}})

    # ── 口播明细（句级时间轴） ────────────────────────────
    def _h_post_job_codev_reopen(self, ctx):
        """POST /api/job/<id>/codev/reopen（P97）

        出片之后发现某一镜还是不对：不必重提一张表、也不必新建任务。
        把这个任务"盘上改过的源表"钉回任务记录（C1 会用它重建 edit.json，
        改过的镜都在），收走旧门票，然后从 C1 重跑到 C6：
        采样 → 重新等门 → 整段逐帧 → 接触表 → 配乐 → 合成。

        为什么必须收门票：`_job_gate_ok()` 先看内存再看磁盘文件，上一轮的门票还在，
        新门一开就被它放行——那不是"重开门"，是"门根本没关过"。

        为什么必须把源表钉回记录：C1 优先用请求里的 `codev_edit`。任务记录里存的是
        **最初提交的那张表**，直接续跑会把这一路的改表全部抹掉。
        """
        jid = ctx.m.group(1)
        with _deps.jobs_lock:
            job = _deps.jobs.get(jid)
            if job is None:
                self._send_json({"error": "任务不存在"}, 404)
                return
            if (job.get("lane") or "") != "codev":
                self._send_json({"error": "任务「%s」不是代码视频，没有门可重开" % jid}, 400)
                return
            if str(job.get("status") or "") in ("running", "queued"):
                self._send_json({"error": "任务还在跑（%s），不能重开门" % job.get("status")}, 409)
                return
            job = dict(job)
        out_dir = _job_out_dir(job)
        if out_dir is None or not out_dir.is_dir():
            self._send_json({"error": "产出目录不存在：%s" % out_dir}, 404)
            return
        src_p = out_dir / "edit_src.json"
        if not (out_dir / "edit.json").is_file() or not src_p.is_file():
            self._send_json({"error": "缺 edit.json / edit_src.json，没有可重开的表"}, 409)
            return
        try:
            src_text = src_p.read_text(encoding="utf-8")
        except Exception as e:
            self._send_json({"error": "读不到源表（%s）" % str(e)[:80]}, 500)
            return

        from server import _save_job
        from lanes import codev as _cv

        _deps._jr.gate_reset(jid, why="reopen")
        _prev_gate = ""
        _reopens = 1
        try:
            _rot = _cv.gate_rotate(out_dir)          # 上一轮的门账收进 gate.prev<n>.json
            _prev_gate = _rot.get("prev") or ""
            _reopens = int(_rot.get("reopens_total") or 0) + 1
        except Exception:
            pass
        with _deps.jobs_lock:
            j = _deps.jobs.get(jid)
            if j is None:
                self._send_json({"error": "任务记录已删除"}, 409)
                return
            j["config"] = dict(j.get("config") or {})
            j["config"]["codev_edit"] = src_text        # C1 重建用"现在这张表"
            j["status"] = "running"
            j["steps"] = []
            j["errors"] = []
            j["warnings"] = []
            j["finished_at"] = None
            j["started_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            j["last_update"] = time.time()
            j["_cancel"] = False
            # P97-1d：这里不能写 "waiting"。真机撞出来的：重开门接口一返回就把内存门状态
            # 记成"门在等"，可这一轮还在采样，`gate.json` 连 open 都还没记。脚本/页面
            # 于是立刻以为"门开好了"，人去点确认点空、取证脚本立刻掐服务，账里干干净净
            # 一条 open 都没有——看上去像"门没坏"，其实是状态报早了。等门只由 C3b 写。
            j["_gate_state"] = "sampling"
            j["reopen_count"] = int(j.get("reopen_count") or 0) + 1
            cfg = dict(j.get("config") or {})
            _save_job(jid, j)
        try:
            _cv._gate_log(out_dir, "reopen", by="detail-button",
                          src_bytes=len(src_text.encode("utf-8")),
                          reopens_total=_reopens, prev=_prev_gate)
        except Exception:
            pass

        def _run():
            from pipeline import Runner
            from lanes.context import build_lane_context

            def cb(steps):
                with _deps.jobs_lock:
                    if jid not in _deps.jobs:
                        return
                    _deps.jobs[jid]["steps"] = steps
                    _deps.jobs[jid]["last_update"] = time.time()
                    _save_job(jid, _deps.jobs[jid])

            try:
                _c = dict(cfg)
                _c.pop("_step_mode", None)
                _ctx = build_lane_context("codev", "", out_dir, _c, cb, True, jid)
                res = Runner(_cv.CODEV_PIPELINE).run(_ctx) or {}
                with _deps.jobs_lock:
                    if jid not in _deps.jobs:
                        return
                    jj = _deps.jobs[jid]
                    jj["steps"] = res.get("steps") or []
                    jj["warnings"] = res.get("warnings") or []
                    if res.get("errors"):
                        jj["status"] = "error"
                        jj["errors"] = res.get("errors")
                    else:
                        jj["status"] = "done"
                    jj["result"] = res
                    jj["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    jj["last_update"] = time.time()
                    _save_job(jid, jj)
            except SystemExit:
                with _deps.jobs_lock:
                    if jid not in _deps.jobs:
                        return
                    _deps.jobs[jid]["status"] = "error"
                    _deps.jobs[jid]["errors"] = ["重开门时被安全守卫中断（SystemExit）"]
                    _deps.jobs[jid]["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    _save_job(jid, _deps.jobs[jid])
            except Exception as e:
                with _deps.jobs_lock:
                    if jid not in _deps.jobs:
                        return
                    _deps.jobs[jid]["status"] = "error"
                    _deps.jobs[jid]["errors"] = [str(e)]
                    _deps.jobs[jid]["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    _save_job(jid, _deps.jobs[jid])

        threading.Thread(target=_run, name="codev-reopen-%s" % jid, daemon=True).start()
        self._send_json({"ok": True, "id": jid, "reopen": True,
                         "src_bytes": len(src_text.encode("utf-8")),
                         "gate": {"state": "sampling", "reopen_count": _reopens,
                                  "round": (_cv.gate_prev(out_dir) or {}).get("round", 1)}})

