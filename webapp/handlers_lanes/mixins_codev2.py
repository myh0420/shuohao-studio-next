"""handlers_lanes/mixins_codev2.py — 成片账本 / 重出提示 / 禁切名单 / 配音文本与模板（P191 从 handlers_lanes.py 拆出）。

来源：webapp/handlers_lanes.py 原 L7805–L8492，逐字搬运。唯一改动是把 server 侧的裸名
（jobs / jobs_lock / PROJECT_ROOT / load_config / _json_safe / publish / _jr / _detaicache）
写成 `_deps.xxx`——测试打桩只有 deps 一处落点，拆包不会出现「各持一份副本」。
`tests/_src.py` 的 src_norm() 会把 `_deps.` 前缀剥掉再比，所以按原字面写的静态断言照旧成立。

⚠ 禁止重跑 .tmp/p191_split3.py：一次性迁移脚本，读切前快照；重跑会覆盖此后新增的业务。
"""

from pathlib import Path
import json
import time
from . import deps as _deps
from .detail import _gate_ledger, _job_out_dir, _read_json
from .summaries import _nosplit_sources, _nosplit_src, _nosplit_words


class LanesCodevEditMixin:
    """成片账本 / 重出提示 / 禁切名单 / 配音文本与模板（P191）。

    方法体一字未改；`self` 的解析靠 __init__ 把六个 mixin 组合起来。
    """

    def _h_get_job_codev_ledger(self, ctx):
        """GET /api/job/<id>/codev/ledger.txt（P97）

        把门的账导成一份纯文本：一行摘要 + 逐条事件。截图能看不能贴，
        复制按钮适合一行；要写给别人的批次报告时，需要一份能存档的原文。
        """
        import html as _html
        from lanes import codev as _cv97
        jid = ctx.m.group(1)
        with _deps.jobs_lock:
            job = dict(_deps.jobs.get(jid) or {})
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        if (job.get("lane") or "") != "codev":
            self._send_json({"error": "任务「%s」不是代码视频" % jid}, 400)
            return
        out_dir = _job_out_dir(job)
        led = _gate_ledger(out_dir) if out_dir else None
        if not led:
            self._send_json({"error": "这条任务还没有门的账"}, 404)
            return
        lines = ["# 代码视频 · 确认门的账", "任务 %s" % jid,
                 "产出 %s" % (job.get("output_rel") or ""), "",
                 "一行：" + str(led.get("one_line") or ""), ""]
        lines.append("开门 %s · 关账 %s · 出口 %s" % (
            led.get("opened_at") or "—", led.get("closed_at") or "—",
            led.get("exit") or "还在等"))
        lines.append("改表 %s 处（第 %s 镜）· 续期 %s 次 · 续期被拒 %s 次"
                     % (led.get("patches") or 0,
                        "、".join(str(x) for x in (led.get("patch_shots") or [])) or "—",
                        led.get("renewals") or 0, led.get("renew_denied") or 0))
        lines.append("采样累计 %s 毫秒 · 这一轮等 %s 秒 · 一共 %s 秒%s"
                     % (led.get("sample_total_ms") or 0, led.get("waited") or 0,
                        led.get("waited_total") or 0,
                        ("（其中前几轮 %s 秒）" % led.get("waited_before")
                         if led.get("waited_before") else "")))
        # P100：拆成"改表 / 纯等待"。墙钟时间含着改表，不拆会让人以为一直在干等。
        # P101：改表也分两个数——接口落盘那几秒，和从第一下改到最后一下的跨度。
        if led.get("edit_ms"):
            try:
                _w = float(led.get("waited_total") or 0)
            except (TypeError, ValueError):
                _w = 0.0
            _e = float(led.get("edit_ms") or 0) / 1000.0
            _sp = float(led.get("edit_span_ms") or 0) / 1000.0
            if _sp > _e + 0.5:
                lines.append("其中：改表 %.1f 秒（接口）· 跨度 %.1f 秒（第一下到最后一下）"
                             " · 纯等待 %.1f 秒（一共 %.1f 秒是墙钟）"
                             % (_e, _sp, max(0.0, _w - _sp), _w))
            else:
                lines.append("其中：改表 %.1f 秒 · 纯等待 %.1f 秒（一共 %.1f 秒是墙钟）"
                             % (_e, max(0.0, _w - _e), _w))
        # P102：三段分开，省得"一共等了 258 秒"读起来像门很慢。
        # 分母是这一轮开门到关账的墙钟；前几轮的量在上面"含前几轮"那行，
        # 不再混进"其余"。
        _ws = led.get("wait_split") or {}
        if _ws and _ws.get("sample") is not None:
            _rest = _ws.get("other")
            _rw = led.get("round_wall")
            lines.append("三段：等采样 %.1f 秒 · 等我改 %.1f 秒 · 等确认 %.1f 秒%s%s"
                         % (_ws.get("sample") or 0, _ws.get("edit") or 0,
                            _ws.get("confirm") or 0,
                            (" · 其余 %.1f 秒（这一轮里没在改表也没在等确认）" % _rest)
                            if _rest not in (None, 0) else "",
                            ("（这一轮开门到关账 %.1f 秒）" % _rw) if _rw else ""))
        _gp = _cv97.gate_prev(out_dir) or {}
        if _gp:
            lines.append("第 %s 轮 · 重开门累计 %s 次 · 上一轮的账 %s"
                         % (_gp.get("round", 1), _cv97.reopen_count(out_dir),
                            _gp.get("prev") or "（没有收过旧账）"))
        # P103：字节数只做参考。第 28–30 轮同一套画面，成片字节在 2195292–2198780 之间抖，
        # 抖的是配乐封装，不是画面。不写这一句，后面一定有人拿字节数当"内容变没变"。
        lines.append("成片字节只做参考（同一画面重编一次也会差几 KB）；画面变没变看渲染指纹与抽点。")
        lines.append("")
        lines.append("事件：")
        for e in (led.get("events") or []):
            bits = [str(e.get("at") or ""), str(e.get("ev") or "")]
            for k, lab in (("shot", "镜"), ("fields", "字段"), ("ms", "毫秒"),
                           ("cmp", "并排"), ("cost_pct", "占比%"),
                           ("renewals", "续期"), ("waited", "等了秒"),
                           ("waited_total", "累计秒"), ("by", "谁"),
                           ("start_frames", "续渲从第几帧"),
                           ("saved_pct", "省%"), ("from_shot", "改的第几镜"),
                           ("why", "理由"), ("note", "说明"), ("digest", "改成了"),
                           # P102：迁移事件
                           ("n", "迁移几处"), ("notes", "迁的是")):
                v = e.get(k)
                if v in (None, "", []):
                    continue
                # 理由码翻成人话，账是给人读的。
                if k == "why":
                    v = {"none": "内容没变", "prefix": "前缀缺帧退回整段",
                         "scene": "画帧内核变了，整段重造",
                         "stale": "前缀某帧对不上退回整段",
                         "hash": "按逐镜指纹比对", "patch": "按记账兜底",
                         "full": "整段重造（没有可复用的前缀）",
                         "dur/text/v": "源表越界值迁移"}.get(str(v), v)
                if isinstance(v, (list, tuple)):
                    v = "、".join(str(x) for x in v)
                bits.append("%s %s" % (lab, v))
            lines.append("  " + " · ".join(bits))
            # P103：比过的点单独摆一行。塞进上面那行会挤成一片，
            # 而这几个点是"续渲凭什么算安全"的唯一凭据，必须能看清是第几帧、结构度多少。
            _ck = e.get("checked")
            if isinstance(_ck, (list, tuple)) and _ck:
                _bits2 = []
                for _c in _ck[:8]:
                    if not isinstance(_c, dict):
                        continue
                    _ok = _c.get("ok")
                    _mark = "对" if _ok is True else ("判不了" if _ok is None else "不一样")
                    _bits2.append("第%s帧 %s 结构度%s"
                                  % (_c.get("idx"), _mark, _c.get("grad")))
                if _bits2:
                    lines.append("    比点：" + " · ".join(_bits2))
        body = ("\n".join(lines) + "\n").encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Disposition",
                         'attachment; filename="%s-gate-ledger.txt"' % jid)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _h_get_job_codev_ledger_json(self, ctx):
        """GET /api/job/<id>/codev/ledger.json（P98）

        和人话那份同一个数据源，只是给机器读：这一轮的账 + 每一轮的摘要 + 续渲省帧。
        别的脚本要接这条流水线时，读这个，不用去解析"开 11:41:00 · 改 1 处"。
        """
        from lanes import codev as _cv98
        jid = ctx.m.group(1)
        with _deps.jobs_lock:
            job = dict(_deps.jobs.get(jid) or {})
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        if (job.get("lane") or "") != "codev":
            self._send_json({"error": "任务「%s」不是代码视频" % jid}, 400)
            return
        out_dir = _job_out_dir(job)
        led = _gate_ledger(out_dir) if out_dir else None
        if not led:
            self._send_json({"error": "这条任务还没有门的账"}, 404)
            return
        rounds = []
        try:
            rounds = _cv98.gate_rounds(out_dir)
        except Exception:
            rounds = []
        render = {}
        for e in (led.get("events") or []):
            if e.get("ev") == "render":
                _sf = e.get("start_frames")
                _tf = e.get("total_frames")
                render = {"start_frames": _sf,
                          "total_frames": _tf,
                          "saved_frames": (int(_sf) if _sf else 0),
                          "saved_pct": e.get("saved_pct"),
                          "from_shot": e.get("from_shot"),
                          # P99：为什么这么渲（按指纹比出来的 / 内容没变 / 前缀缺帧退回整段）
                          "why": e.get("why") or "",
                          "note": e.get("note") or "",
                          "ms": e.get("ms")}
        self._send_json({
            "job": {"id": jid, "status": job.get("status", ""),
                    "output": job.get("output_rel") or "",
                    "lane": job.get("lane") or ""},
            "round": (_cv98.gate_prev(out_dir) or {}).get("round", 1),
            "reopens_total": _cv98.reopen_count(out_dir),
            "waited": {"this_round": led.get("waited"),
                       "before": led.get("waited_before"),
                       "total": led.get("waited_total")},
            # P101：改表花的时间和"第一下到最后一下"的跨度分开给，人话那份也是这两笔。
            "edit": {"ms": led.get("edit_ms"), "span_ms": led.get("edit_span_ms")},
            "ledger": led,
            "rounds": rounds,
            "render": render,
        })

    def _h_get_job_codev_rerender(self, ctx):
        """GET /api/job/<id>/codev/rerender（P114）

        补算进度。页面按下「补算这一镜」之后要自己盯着它跑完——以前只能靠人点刷新，
        跑 40 秒就盯 40 秒，跑 5 分钟就只能祈祷。这里只读 `rerender.json`
        （`_h_post_job_codev_render` 写的那个文件，几百字节），不去拉整份详情：
        轮询一条 3 秒一次的口子，不该每次都把 465 帧的账重新拼一遍。

        没有这个文件时**不报 404**：`{status: "none"}` 是"这条没补算过"的正常回答，
        前端按 404 处理会把"没跑过"和"路径错了"混成同一个错误。
        """
        jid = ctx.m.group(1)
        with _deps.jobs_lock:
            job = dict(_deps.jobs.get(jid) or {})
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        if (job.get("lane") or "") != "codev":
            self._send_json({"error": "任务「%s」不是代码视频" % jid}, 400)
            return
        out_dir = _job_out_dir(job)
        if not out_dir:
            self._send_json({"status": "none", "job": {"id": jid}}, 200)
            return
        doc = _read_json(out_dir / "rerender.json", {}) or {}
        if not isinstance(doc, dict) or not doc:
            doc = {"status": "none"}
        doc["job"] = {"id": jid}
        self._send_json(doc, 200)

    def _h_get_job_codev_warn_history(self, ctx):
        """GET /api/job/<id>/codev/warn-history（P116）

        这一片自己跑过几次、每次留了几条问题与提醒。全局那条时间线（P115 的脚本）
        回答的是"整个盘上有没有脏账"；可站在这条片子面前，人想知道的是"我这片干净吗、
        上几次脏过没有"。

        只读账、不扫盘：账由收尾时自动追加（`warn_history.append`），这里按目录末段
        取属于这一片的几行；账里没有就退回现读这一片的出片账。都不报 404——
        "这条还没跑完、还没有账"是正常状态，不是路径错了。
        """
        jid = ctx.m.group(1)
        with _deps.jobs_lock:
            job = dict(_deps.jobs.get(jid) or {})
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        if (job.get("lane") or "") != "codev":
            self._send_json({"error": "任务「%s」不是代码视频" % jid}, 400)
            return
        out_dir = _job_out_dir(job)
        rel = ""
        if out_dir:
            try:
                rel = str(Path(out_dir).resolve().relative_to(Path(_deps.PROJECT_ROOT).resolve()))
            except Exception:
                rel = ""
        rows = []
        meta = {}
        if rel:
            try:
                import warn_history
                rows = warn_history.rows_for(None, rel, meta=meta)
            except Exception:
                rows = []
                meta = {}
        # P118：把"这几行是从全盘账里切的、还是账里没有它只好现读"交出去。
        # 页面原来写死"下面只列最近 8 次"——可更早的那些其实一直在账里躺着，
        # 只是页面没入口；反过来，有些片子的行是现读出来的，账里根本没有，
        # 那时候"更早的也在账里"就成了替人猜。两个来源必须分开说。
        self._send_json({"at": time.strftime("%Y-%m-%d %H:%M:%S"),
                         "dir": rel, "n": len(rows), "rows": rows,
                         "from": meta.get("from") or "none",
                         "ledger_n": int(meta.get("ledger_n") or 0),
                         "ledger_dirs_n": int(meta.get("dirs_n") or 0),
                         "ledger_at": meta.get("ledger_at") or "",
                         "job": {"id": jid}}, 200)

    def _h_post_job_codev_nosplit_block(self, ctx):
        """POST /api/job/<id>/codev/nosplit-block（P117）

        把某个"自动补进来的词"标成这一片不收（或撤回）。P116 让词表自己扫本片文字补词，
        猜得对不对没人能预先保证；补错了唯一的路是改源码删——那就是每一片都得人守着。
        这里给片本地一个黑名单，写在 `<产出目录>/nosplit_block.json`，下次渲染时
        `codev.py` 会把它塞进 edit，场景在补词那一步跳过。

        `drop=false` 是撤回：把词从名单里删掉，下次渲染就又会收进来。
        不带 `word` 就是"只看当前名单"，页面进详情时可以用它。
        """
        jid = ctx.m.group(1)
        with _deps.jobs_lock:
            job = dict(_deps.jobs.get(jid) or {})
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        if (job.get("lane") or "") != "codev":
            self._send_json({"error": "任务「%s」不是代码视频" % jid}, 400)
            return
        out_dir = _job_out_dir(job)
        if out_dir is None or not out_dir.is_dir():
            self._send_json({"error": "产出目录不存在", "job": {"id": jid}}, 400)
            return
        body = ctx.data if isinstance(getattr(ctx, "data", None), dict) else {}
        words, p = _nosplit_words(out_dir)
        src = _nosplit_src(out_dir)

        # P121：整份名单的写入时间 + 按来源聚合的表。每个回话都带上，
        # 页面才能把"来源"做成一张能多选的表，而不是一句话。
        at_file = ""
        try:
            at_file = str((json.loads(p.read_text(encoding="utf-8")) or {}).get("at") or "")
        except Exception:
            at_file = ""

        def _view(ws=None, ss=None):
            """当前名单的完整视图（词表 + 来源图 + 整份表的时间）。"""
            w2 = words if ws is None else ws
            s2 = src if ss is None else ss
            return {"words": w2, "n": len(w2), "src": s2,
                    "sources": _nosplit_sources(w2, s2, at_file), "at_file": at_file}

        # P118：从别的片抄名单。同一套素材常常连着切好几片，第一片点掉的那几个词
        # 到了第二片又会被自动补回来——人只好把同一颗 ✕ 一颗一颗再点一遍。
        # 这里给一个显式的"抄过来"，只并、不覆盖：本片已有的词一个不动。
        fj = str(body.get("from_job") or "").strip()
        if fj:
            if fj == jid:
                self._send_json({"error": "抄自己没意义（本片名单就在下面）"}, 400)
                return
            with _deps.jobs_lock:
                other = dict(_deps.jobs.get(fj) or {})
            if not other:
                self._send_json({"error": "任务「%s」不存在" % fj}, 400)
                return
            if (other.get("lane") or "") != "codev":
                self._send_json({"error": "任务「%s」不是代码视频" % fj}, 400)
                return
            od = _job_out_dir(other)
            if od is None or not od.is_dir():
                self._send_json({"error": "那一片的产出目录不存在", "job": {"id": fj}}, 400)
                return
            owords, _ = _nosplit_words(od)
            if not owords:
                self._send_json({"error": "那一片的名单是空的，没东西可抄",
                                 "job": {"id": fj}}, 400)
                return
            add = [w for w in owords if w not in words]
            # P119：先看一眼再落盘。抄名单是**写操作**，而"对方有哪些词、本片已经有几个、
            # 抄完会不会撞 60 上限"这三件事在点之前就能算出来。dry 就是只算不写：
            # 回一份预览，人看完再决定要不要真抄。不能拿"点了才知道"当交互。
            if body.get("dry"):
                self._send_json(dict(_view(), ok=True, dry=True,
                    from_job=fj,
                    preview={
                        "other_n": len(owords), "other_words": owords,
                        "add": add, "add_n": len(add),
                        "have": [w for w in owords if w in words],
                        "have_n": len(owords) - len(add),
                        "after_n": len(words) + len(add),
                        "over": (len(words) + len(add)) > 60,
                    },
                    note=("看完就抄：这次没写盘（本片 %d 个 + 对方 %d 个，抄完 %d 个%s）"
                             % (len(words), len(owords), len(words) + len(add),
                                "，会超 60 上限" if (len(words) + len(add)) > 60 else "")),
                    job={"id": jid}), 200)
                return
            if len(words) + len(add) > 60:
                self._send_json({"error": "抄过来会变成 %d 个（本片 %d + 对方 %d），超过 60 个"
                                          "——先删几个再抄"
                                          % (len(words) + len(add), len(words), len(add))}, 400)
                return
            if not add:
                self._send_json(dict(_view(), ok=True,
                                 merged=0, skipped=len(owords), from_job=fj,
                                 note="它那 %d 个词本片都已经不收了，没改动" % len(owords),
                                 job={"id": jid}), 200)
                return
            words = words + add
            # 抄进来的每个词都记上"抄自哪一片"：以后要撤，能一次认出别人那批。
            for w in add:
                src[w] = "copy:%s" % fj
            src = {w: v for w, v in src.items() if w in words}
            try:
                _deps.publish.atomic_write_json(p, {"words": words, "src": src,
                                              "at": time.strftime("%Y-%m-%d %H:%M:%S")})
            except Exception as e:
                self._send_json({"error": "写不进名单：%s" % e}, 500)
                return
            self._send_json(dict(_view(), ok=True,
                             merged=len(add), skipped=len(owords) - len(add), from_job=fj,
                             note="下次渲这一片时才生效（已经渲过的帧不会自己重画）",
                             job={"id": jid}), 200)
            return

        # P121：一次撤多个来源。P120 只能一来源一撤，而"抄了两个片、两批都抄错"
        # 是常事——点两次、每次都要重新数剩下几个。这里收一个来源列表，一次撤完。
        # 显式列出来的来源才动：没写进列表的（比如手点的）一个不碰，
        # 免得"顺手全清"这种事故。手点的要撤，就把 hand 明确写进列表。
        undo_src = body.get("undo_src")
        if isinstance(undo_src, list) and undo_src:
            tags = []
            for x in undo_src:
                t = str(x or "").strip()
                if not t:
                    continue
                tags.append(t if (t in ("hand", "unknown") or t.startswith("copy:")) else ("copy:%s" % t))
            if not tags:
                self._send_json({"error": "undo_src 里没有可认的来源"}, 400)
                return
            hit = [w for w in words if (src.get(w) or "unknown") in tags]
            if body.get("dry"):
                self._send_json(dict(_view(), ok=True, dry=True, from_src=tags,
                                     preview={"hit": hit, "hit_n": len(hit),
                                              "keep_n": len(words) - len(hit),
                                              "after_n": len(words) - len(hit)},
                                     note=("预览：撤 %d 个（来源 %s），撤完剩 %d 个（没写盘）"
                                           % (len(hit), " / ".join(tags), len(words) - len(hit))),
                                     job={"id": jid}), 200)
                return
            if not hit:
                self._send_json(dict(_view(), ok=True, removed=[], from_src=tags,
                                     note="这几批已经不在名单里了（没有来自它们的词）",
                                     job={"id": jid}), 200)
                return
            words = [w for w in words if w not in hit]
            for w in hit:
                src.pop(w, None)
            try:
                _deps.publish.atomic_write_json(p, {"words": words, "src": src,
                                              "at": time.strftime("%Y-%m-%d %H:%M:%S")})
            except Exception as e:
                self._send_json({"error": "写不进名单：%s" % e}, 500)
                return
            at_file = time.strftime("%Y-%m-%d %H:%M:%S")
            self._send_json(dict(_view(), ok=True, removed=hit, from_src=tags,
                                 note=("撤掉 %d 个（来源 %s），剩 %d 个；没列出来的来源一个没动"
                                       % (len(hit), " / ".join(t.replace("copy:", "抄自 ") for t in tags),
                                          len(words))),
                                 job={"id": jid}), 200)
            return

        # P120：按来源批量撤。抄错片的时候，一个个点是最没意义的工作——
        # 来源本来就记着，那就让"撤掉这一批"变成一个动作。手点的（src=hand）永远不动。
        undo_from = str(body.get("undo_from") or "").strip()
        if undo_from:
            tag = undo_from if undo_from.startswith("copy:") else ("copy:%s" % undo_from)
            hit = [w for w in words if src.get(w) == tag]
            if body.get("dry"):
                self._send_json(dict(_view(), ok=True, dry=True, from_src=tag,
                                 preview={"hit": hit, "hit_n": len(hit),
                                             "keep_n": len(words) - len(hit),
                                             "after_n": len(words) - len(hit)},
                                 job={"id": jid}), 200)
                return
            if not hit:
                self._send_json(dict(_view(), ok=True,
                                 removed=[], from_src=tag,
                                 note="这一批已经不在名单里了（没有来自它的词）",
                                 job={"id": jid}), 200)
                return
            words = [w for w in words if w not in hit]
            for w in hit:
                src.pop(w, None)
            try:
                _deps.publish.atomic_write_json(p, {"words": words, "src": src,
                                              "at": time.strftime("%Y-%m-%d %H:%M:%S")})
            except Exception as e:
                self._send_json({"error": "写不进名单：%s" % e}, 500)
                return
            self._send_json(dict(_view(), ok=True,
                             removed=hit, from_src=tag,
                             note="撤掉 %d 个（都来自 %s），手点的没动"
                                     % (len(hit), tag.replace("copy:", "")),
                             job={"id": jid}), 200)
            return

        word = str(body.get("word") or "").strip()
        if not word:
            self._send_json(dict(_view(), ok=True, job={"id": jid}), 200)
            return
        if len(word) > 8:
            self._send_json({"error": "只收 1–8 个字的词（更长的多半是整句话，不是词）"}, 400)
            return
        drop = body.get("drop")
        drop = True if drop is None else bool(drop)
        changed = False
        if drop:
            if word not in words:
                words.append(word)
                src[word] = "hand"          # P119：人手点掉的，和自动补的、抄来的分开记
                changed = True
        elif word in words:
            words = [w for w in words if w != word]
            src.pop(word, None)
            changed = True
        if len(words) > 60:      # 与自动补词的上限一个数：名单比补词还长就没意义
            self._send_json({"error": "名单最多 60 个词"}, 400)
            return
        src = {w: v for w, v in src.items() if w in words}
        if changed:
            try:
                _deps.publish.atomic_write_json(p, {"words": words, "src": src,
                                              "at": time.strftime("%Y-%m-%d %H:%M:%S")})
            except Exception as e:
                self._send_json({"error": "写不进名单：%s" % e}, 500)
                return
        self._send_json(dict(_view(), ok=True,
                         changed=changed, drop=drop,
                         note="下次渲这一片时才生效（已经渲过的帧不会自己重画）",
                         job={"id": jid}), 200)

    def _h_post_job_codev_voice_text(self, ctx):
        """POST /api/job/<id>/codev/voice-text（P120）

        改某一镜"念什么"。表能就地改是画面侧早就有的能力，音频侧一直没有：
        自动抽句只会机械拼接，遇到缩写、数字、符号就念得别扭，唯一的路是改源码。

        契约（三种意图必须能分开说）：
          * `text` 是字符串（含空串）→ 覆盖。空串的意思是"这一镜不念"；
          * `text` 是 null，或 `restore=true` → 删掉覆盖，回到自动抽句。
        把"不念"和"恢复自动"混成一个动作，人就再也说不清自己想要哪个。

        写在 `<产出目录>/audio/voice_text.json`。下次渲这一片时 C6 会读它。
        """
        jid = ctx.m.group(1)
        with _deps.jobs_lock:
            job = dict(_deps.jobs.get(jid) or {})
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        if (job.get("lane") or "") != "codev":
            self._send_json({"error": "任务「%s」不是代码视频" % jid}, 400)
            return
        out_dir = _job_out_dir(job)
        if out_dir is None or not out_dir.is_dir():
            self._send_json({"error": "产出目录不存在", "job": {"id": jid}}, 400)
            return
        body = ctx.data if isinstance(getattr(ctx, "data", None), dict) else {}
        p = out_dir / "audio" / "voice_text.json"
        texts = {}
        try:
            doc = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
            if isinstance(doc, dict) and isinstance(doc.get("texts"), dict):
                texts = {str(k): v for k, v in doc["texts"].items() if isinstance(v, str)}
        except Exception:
            texts = {}
        if not body:
            self._send_json({"ok": True, "texts": texts, "n": len(texts),
                             "job": {"id": jid}}, 200)
            return
        try:
            shot = int(body.get("shot"))
        except (TypeError, ValueError):
            self._send_json({"error": "shot 要是镜号（0 起）"}, 400)
            return
        # 镜号越界要拦：写进一个不存在的镜号，人以为改了，其实那条永远念不到
        n_shots = 0
        try:
            ed = json.loads((out_dir / "edit.json").read_text(encoding="utf-8"))
            n_shots = len(ed.get("shots") or [])
        except Exception:
            n_shots = 0
        if n_shots and not (0 <= shot < n_shots):
            self._send_json({"error": "镜号 %d 越界（这一片共 %d 镜，从 0 数）"
                                      % (shot, n_shots)}, 400)
            return
        restore = bool(body.get("restore")) or ("text" in body and body.get("text") is None)
        key = str(shot)
        if restore:
            texts.pop(key, None)
            act = "restore"
        else:
            txt = str(body.get("text") or "").strip()
            if len(txt) > 80:
                self._send_json({"error": "念的上限 80 字（现在是 %d 字）——再长就不像一句话了"
                                          % len(txt)}, 400)
                return
            texts[key] = txt
            act = "clear" if not txt else "set"
        try:
            _deps.publish.atomic_write_json(p, {"texts": texts,
                                          "at": time.strftime("%Y-%m-%d %H:%M:%S")})
        except Exception as e:
            self._send_json({"error": "写不进念法表：%s" % e}, 500)
            return
        note = {"set": "下次渲这一片时按这句念（已经渲过的帧不会自己重画）",
                "clear": "这一镜下次不念（覆盖表里记了空串，不是没写）",
                "restore": "这一镜回到自动抽句"}[act]
        self._send_json({"ok": True, "shot": shot, "act": act, "texts": texts,
                         "n": len(texts), "note": note, "job": {"id": jid}}, 200)

    def _h_post_job_codev_voice_tpl(self, ctx):
        """POST /api/job/<id>/codev/voice-tpl（P121）

        念法表的"存/套/列/删"四件事。为什么不塞进 voice-text 那条：
        那条的契约是"改一个镜"，是幂等的、每次只动一格；模板是"整表搬家"，
        误触一次就冲掉整片念法。两种破坏力不同的动作共用一个入口，
        迟早会在某次手抖里付出代价。

        body 四选一：
          {"list": true}                     → 列模板（同时带回这一片当前的表）
          {"save": "名字"}                    → 把这一片的表存成模板（同名覆盖）
          {"apply": "<id>", "mode": "fill"}  → 套到这一片（默认只填空）
          {"delete": "<id>"}                 → 删模板
        """
        jid = ctx.m.group(1)
        import voice_text_tpl as T
        with _deps.jobs_lock:
            job = dict(_deps.jobs.get(jid) or {})
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        if (job.get("lane") or "") != "codev":
            self._send_json({"error": "任务「%s」不是代码视频" % jid}, 400)
            return
        out_dir = _job_out_dir(job)
        if out_dir is None or not out_dir.is_dir():
            self._send_json({"error": "产出目录不存在", "job": {"id": jid}}, 400)
            return
        body = ctx.data if isinstance(getattr(ctx, "data", None), dict) else {}
        p = out_dir / "audio" / "voice_text.json"
        texts = {}
        try:
            doc = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
            if isinstance(doc, dict) and isinstance(doc.get("texts"), dict):
                texts = {str(k): v for k, v in doc["texts"].items() if isinstance(v, str)}
        except Exception:
            texts = {}

        act = ""
        try:
            if body.get("delete"):
                tid = str(body.get("delete")).strip()
                ok = T.delete(tid)
                self._send_json({"ok": ok, "act": "delete", "id": tid,
                                 "items": T.list_templates(),
                                 "note": ("模板「%s」删了" % tid) if ok else ("本来就没有「%s」" % tid),
                                 "job": {"id": jid}}, 200)
                return
            if body.get("save"):
                name = str(body.get("save")).strip()
                if not name:
                    self._send_json({"error": "给模板起个名字"}, 400)
                    return
                item = T.save(name, texts, from_job=jid,
                              note=str(body.get("note") or ""))
                self._send_json({"ok": True, "act": "save", "item": item,
                                 "items": T.list_templates(), "n": len(texts),
                                 "note": ("把这一片的 %d 条念法存成模板「%s」（里面 %d 条要念、%d 条不念）"
                                          % (len(texts), item["name"], item.get("on") or 0,
                                             item.get("off") or 0)),
                                 "job": {"id": jid}}, 200)
                return
            if body.get("apply"):
                tid = str(body.get("apply")).strip()
                tpl = T.load(tid)
                mode = "replace" if str(body.get("mode") or "").lower() == "replace" else "fill"
                # 模板可能来自镜数更多的片：超出这一片镜数的键永远念不到，套进去只会
                # 让人以为"套了 5 条"而实际只生效 3 条。这里先按镜数筛，并把筛掉的数报出来。
                n_shots = 0
                try:
                    ed = json.loads((out_dir / "edit.json").read_text(encoding="utf-8"))
                    n_shots = len(ed.get("shots") or [])
                except Exception:
                    n_shots = 0
                src = tpl.get("texts") or {}
                use = {}
                for k, v in src.items():
                    k = str(k)
                    if n_shots and not (k.isdigit() and int(k) < n_shots):
                        continue
                    use[k] = v
                skipped = len(src) - len(use)
                new, acct = T.merge_into(texts, use, mode=mode)
                acct["skipped"] = skipped
                acct["tpl_n"] = len(src)
                tail = ("；另有 %d 条超出这一片的镜数（%d 镜）没套" % (skipped, n_shots)) if skipped else ""
                if body.get("dry"):
                    self._send_json({"ok": True, "act": "apply-dry", "acct": acct,
                                     "id": tid, "name": tpl.get("name"),
                                     "note": ("预览：会补 %d 处、盖 %d 处、留着 %d 处（没写盘）%s"
                                              % (acct["filled"], acct["overwritten"],
                                                 acct["keep"], tail)),
                                     "job": {"id": jid}}, 200)
                    return
                _deps.publish.atomic_write_json(p, {"texts": new,
                                              "at": time.strftime("%Y-%m-%d %H:%M:%S")})
                texts = new
                self._send_json({"ok": True, "act": "apply", "acct": acct, "id": tid,
                                 "name": tpl.get("name"), "texts": texts, "n": len(texts),
                                 "note": ("套上模板「%s」：补了 %d 处、盖了 %d 处、留着 %d 处%s。"
                                          "下次渲这一片时才生效"
                                          % (tpl.get("name") or tid, acct["filled"],
                                             acct["overwritten"], acct["keep"], tail)),
                                 "job": {"id": jid}}, 200)
                return
            self._send_json({"ok": True, "act": "list", "items": T.list_templates(),
                             "texts": texts, "n": len(texts),
                             "dir": str(T.tpl_dir()), "job": {"id": jid}}, 200)
        except FileNotFoundError as e:
            self._send_json({"error": str(e)}, 404)
        except ValueError as e:
            self._send_json({"error": str(e)}, 400)
        except Exception as e:
            self._send_json({"error": "念法模板操作失败：%s" % e}, 500)

    # ── 口播明细（句级时间轴） ────────────────────────────
