"""handlers_lanes/mixins_lanes.py — 支路列表 / 权重 / 成本 / 预热 / 前置校验（P191 从 handlers_lanes.py 拆出）。

来源：webapp/handlers_lanes.py 原 L5843–L6403，逐字搬运。唯一改动是把 server 侧的裸名
（jobs / jobs_lock / PROJECT_ROOT / load_config / _json_safe / publish / _jr / _detaicache）
写成 `_deps.xxx`——测试打桩只有 deps 一处落点，拆包不会出现「各持一份副本」。
`tests/_src.py` 的 src_norm() 会把 `_deps.` 前缀剥掉再比，所以按原字面写的静态断言照旧成立。

⚠ 禁止重跑 .tmp/p191_split3.py：一次性迁移脚本，读切前快照；重跑会覆盖此后新增的业务。
"""

from pathlib import Path
import hashlib
import json
import time
from . import deps as _deps
from .costbook import _cost_test_path, codev_cost_doc, cost_absorb_rows, cost_merge_hist, cost_where_trace
from .cutcheck import _precheck
from .detail import LANES_PAGE_PATH, _LANES_HTML_CACHE, _job_out_dir
from .roweigh import roweight_doc, roweight_record, voice_engine_probe, voice_probe_doc
from .sumcache import _sum_disk_stat, _sum_drop, _sum_many, _sum_stat, _sum_ttl_of
from .summaries import _codev_summary, _reverse_summary, _script_head_of, _talk_summary
from .timebook import lane_visit_note, list_time_verdict
from .warmup import warm_screen
from .weighthist import cost_drop_rows, lane_weight_hist, trim_time_hist


class LanesPagesMixin:
    """支路列表 / 权重 / 成本 / 预热 / 前置校验（P191）。

    方法体一字未改；`self` 的解析靠 __init__ 把六个 mixin 组合起来。
    """

    def _h_get_lanes_page(self, ctx):
        with _deps.jobs_lock:
            try:
                mtime = LANES_PAGE_PATH.stat().st_mtime
                if mtime != _LANES_HTML_CACHE["mtime"]:
                    _LANES_HTML_CACHE["text"] = LANES_PAGE_PATH.read_text(encoding="utf-8")
                    _LANES_HTML_CACHE["mtime"] = mtime
            except Exception:
                if not _LANES_HTML_CACHE["text"]:
                    _LANES_HTML_CACHE["text"] = "<h1>支路工作台缺失：webapp/static/lanes.html</h1>"
        self._send_html(_LANES_HTML_CACHE["text"])
        return

    # ── 支路注册表 ────────────────────────────────────────
    def _h_get_lanes(self, ctx):
        import lanes.registry as reg
        items = []
        for name, spec in reg.LANES.items():
            items.append({
                "id": name,
                "label": spec.get("label") or name,
                "desc": spec.get("desc") or "",
                "enabled": bool(spec.get("enabled")),
                "default_cfg": dict(spec.get("default_cfg") or {}),
            })
        # 顺带把每个支路的并发上限发下去：前端的排队 ETA 要按「几个名额」折算，
        # 写死 2 会在改过 config.json 之后算错（页面说"约 30s"，实际 60s）。
        try:
            caps = dict((_deps.load_config() or {}).get("max_concurrent_lanes") or {})
        except Exception:
            caps = {}
        # P42：把「预热跑完了没有」也发下去。前端不一定要显示，但排查首启慢时
        # 「预热是否还在跑」是最先要看的一格。
        try:
            from lanes import boot as _bmod
            warm = _bmod.warm_state()
        except Exception:
            warm = {}
        self._send_json({"items": items, "caps": caps, "warmup": warm})
        return

    # ── 启动预热状态（单格，供页面轮询）────────────────────
    def _h_get_lanes_warmup(self, ctx):
        """GET /api/lanes/warmup —— P193：只回「启动预热跑到哪了」，给页面轮询用。

        起因是一条真机上一直挂着的缺陷：首屏那次 /api/lanes 如果在预热还没跑完时
        到达（开着页面等冷启最常见），前端拿到的 state 就是 running，而预热跑完
        **不会自己通知页面** —— 于是「正在预热…」那一格会一直挂到用户手动刷新，
        哪怕后台早在十几秒前就 done 了。

        这条接口刻意做得极轻：不读盘、不扫目录、不算冷成本，只把 boot 模块里那份
        内存状态抄一份出去。前端在 running 时每 1.5 秒问一次，拿到 done/fail 立刻停。
        """
        try:
            from lanes import boot as _bmod
            st = _bmod.warm_state()
        except Exception as e:
            st = {"state": "idle", "err": "warm_state 读取失败：%s" % str(e)[:120]}
        self._send_json(st)
        return

    # ── 任务列表 ──────────────────────────────────────────
    def _h_get_lanes_weight_hist(self, ctx):
        """GET /api/lanes/weight-hist?days=7 —— P131：预热权重的逐日曲线。

        只读访问账（内存里那份优先），不现算别的东西：这条曲线要回答
        "这条支路这几天一直在被用，还是只有今天被点开过一次"。
        """
        try:
            days = int((ctx.qs.get("days") or ["7"])[0])
        except (TypeError, ValueError):
            days = 7
        days = max(2, min(30, days))
        out = lane_weight_hist(days)
        out["has"] = bool(out.get("lanes"))
        self._send_json(out)

    def _h_get_lanes_codev_cost(self, ctx):
        """GET /api/lanes/codev-cost —— P132：服务端那份「这一档多少秒 / 多少 MB」。

        页面填表只要"同一档最近一次"这一条，所以顺手在回包顶上给 `last`，
        不让前端自己去翻桶（翻桶的代码一旦和桶键算法漂移，就会"填了表却比不出来"）。

        P139：`?win=n5|n10|d3` 指定中位数取哪一段（近 5 条 / 近 10 条 / 近 3 天）。
        """
        _w = ""
        try:
            _w = (ctx.qs.get("win", [""])[0] or "").strip()
        except Exception:
            _w = ""
        # P140：`kind=full|try` 只看整片 / 只看试片；不传就是都算（老行为）
        try:
            _kd = (ctx.qs.get("kind", [""])[0] or "").strip()
        except Exception:
            _kd = ""
        self._send_json(codev_cost_doc(win=_w or "n5", kind=_kd))

    def _h_get_lanes_codev_cost_where(self, ctx):
        """GET /api/lanes/codev-cost/where?bucket=&at=&job=（P139）

        离线账里的一条，究竟是哪一趟跑出来的。只读目录名与 final/ 的文件名，不写盘。
        P140：`wide` 可选（秒，默认 6 小时）——近处对不上时，用这个宽窗找最近的一趟。
        """
        def _q(k):
            try:
                return str((ctx.qs.get(k, [""])[0] or ""))
            except Exception:
                return ""
        _w = _q("wide")
        try:
            _wv = int(float(_w)) if _w else 21600
        except (TypeError, ValueError):
            _wv = 21600
        r = cost_where_trace(bucket=_q("bucket"), at=_q("at"), job=_q("job"), wide=_wv)
        self._send_json(r)

    def _h_get_lanes_codev_cost_history(self, ctx):
        """GET /api/lanes/codev-cost/history?limit=（P140）

        账动过的历史：什么时候、动的哪一种、动了几条、这一档一般从多少变成多少。
        只读审计文件，不动盘。
        """
        try:
            _lim = int(float(ctx.qs.get("limit", ["20"])[0] or 20))
        except Exception:                        # noqa: BLE001
            _lim = 20
        self._send_json(cost_merge_hist(limit=max(1, min(40, _lim))))

    def _h_post_lanes_codev_cost_merge(self, ctx):
        """POST /api/lanes/codev-cost/merge（P135）

        body = `{}` / `{"confirm": false}` → 只预览；`{"confirm": true}` → 真并。
        把两段旧键（`1080|na`）按 sec 拆进三段新键（`|full` / `|try`）。
        默认 dry-run 是硬规矩：账是唯一的历史，没有预览就没有确认。
        """
        d = ctx.data if isinstance(getattr(ctx, "data", None), dict) else {}
        try:
            from lanes import codev as _cvm
            r = _cvm.cost_merge_apply(confirm=bool(d.get("confirm")))
        except Exception as e:
            self._send_json({"error": "合并没成：%s" % str(e)[:160]}, 500)
            return
        if not r.get("ok"):
            self._send_json({"error": r.get("why") or "合并没成"}, 400)
            return
        self._send_json(r)

    def _h_post_lanes_codev_cost_merge_undo(self, ctx):
        """POST /api/lanes/codev-cost/merge-undo（P136）

        body = `{"backup": "codev-cost.bak-20261228-171500.json"}`。
        只认 logs 下那一种备份名；恢复前把当前账再存一份 `.undo-`。
        这个口存在的理由：合并按钮点下去之后账就变了，5 秒内后悔还能回来。
        """
        d = ctx.data if isinstance(getattr(ctx, "data", None), dict) else {}
        bak = str(d.get("backup") or "")
        if not bak:
            self._send_json({"error": "要撤销哪一份？body 里给 backup 文件名"}, 400)
            return
        try:
            from lanes import codev as _cvm
            # P137：`dry=true` 只报"从哪份恢复、会覆盖几条"，让人先看见再点第二下。
            r = _cvm.cost_merge_undo(bak, dry=bool(d.get("dry")))
        except Exception as e:
            self._send_json({"error": "撤销没成：%s" % str(e)[:160]}, 500)
            return
        if not r.get("ok"):
            self._send_json({"error": r.get("why") or "撤销没成"}, 400)
            return
        self._send_json(r)

    def _h_post_lanes_codev_cost_drop(self, ctx):
        """POST /api/lanes/codev-cost/drop（P137）——把体检挑出的坏条目从账里剔掉。

        body = `{"picks": [{"bucket": "...", "at": "...", "job": "..."}], "confirm": false}`。
        不确认只回"将剔哪几条、剔完各桶剩几条"；确认才动盘，动盘前先备份。

        P138：`src` 指明剔哪一本——`"real"`（缺省）是真账，`"test"` 是离线账。
        离线账那一行也给了"全部剔掉"，用的是同一条口子，只是换了文件。
        """
        d = ctx.data if isinstance(getattr(ctx, "data", None), dict) else {}
        src = str(d.get("src") or "real").strip()
        path = _cost_test_path() if src == "test" else None
        try:
            r = cost_drop_rows(d.get("picks") or [], confirm=bool(d.get("confirm")),
                               path=path)
        except Exception as e:                   # noqa: BLE001
            self._send_json({"error": "剔账没成：%s" % str(e)[:160]}, 500)
            return
        if not r.get("ok"):
            self._send_json({"error": r.get("why") or "剔账没成"}, 400)
            return
        r["src"] = src
        self._send_json(r)

    def _h_post_lanes_codev_cost_absorb(self, ctx):
        """POST /api/lanes/codev-cost/absorb（P138）——把离线账里的条目并进真账。

        body = `{"picks": [...], "confirm": false}`；`picks` 省略 = 全部。
        和剔账一样两击：第一击只报"要搬几条、目标桶剩几条、会挤掉几条旧的"。
        """
        d = ctx.data if isinstance(getattr(ctx, "data", None), dict) else {}
        try:
            r = cost_absorb_rows(d.get("picks") or [], confirm=bool(d.get("confirm")))
        except Exception as e:                   # noqa: BLE001
            self._send_json({"error": "并账没成：%s" % str(e)[:160]}, 500)
            return
        if not r.get("ok"):
            self._send_json({"error": r.get("why") or "并账没成"}, 400)
            return
        self._send_json(r)

    def _h_post_job_codev_remix_voice(self, ctx):
        """POST /api/job/<id>/codev/remix-voice（P137）——只重做旁白那一轨。

        body = `{"voice": "zh-CN-YunxiNeural", "rate": "+0%"}`（都可省，省了用默认）。
        画面一个像素都不重渲：新混音换上去，视频流 `-c:v copy` 原样搬。
        """
        d = ctx.data if isinstance(getattr(ctx, "data", None), dict) else {}
        jid = ctx.m.group(1)
        with _deps.jobs_lock:
            job = _deps.jobs.get(jid)
            if job is None:
                self._send_json({"error": "任务不存在"}, 404)
                return
            if str(job.get("status") or "") == "running":
                self._send_json({"error": "这条还在跑，等它停了再说"}, 409)
                return
            out_dir = str(_job_out_dir(job) or "")
        if not out_dir:
            self._send_json({"error": "这条任务没有产出目录"}, 400)
            return
        p = Path(out_dir)
        if not p.is_dir():
            self._send_json({"error": "产出目录不在了：%s" % p.name}, 400)
            return
        # P138：先敲一下门。不通就当场说清，而不是搬走缓存、跑二十秒、再搬回来。
        _pr = voice_engine_probe()
        if not _pr.get("ok"):
            _st = str(_pr.get("stage") or "")
            _hint = ('端口能连上、加密握手没成（多半是本机网络代理或防火墙把它掐了）：'
                     if _st == 'tls' else '连不上那台机器的 443：')
            # P139：探活已经记账了，顺手把"这台机器有多不稳"说一句。光说"再点一次"
            # 等于让人盲试；说出"最近 9 次里 8 次不通"才知道该等网、而不是等工具。
            _tail = ''
            _hist = {}
            try:
                _hist = voice_probe_doc(limit=10)
                if _hist.get("has") and int(_hist.get("n") or 0) >= 2:
                    _stg = '，'.join('%s 段 %d 次' % (k, v)
                                    for k, v in sorted((_hist.get('stages') or {}).items()))
                    _tail = ('这台机器最近 %d 次探活里 %d 次不通%s。'
                             % (int(_hist['n']), int(_hist['bad_n']),
                                ('（' + _stg + '）') if _stg else ''))
            except Exception:
                _tail = ''
            self._send_json({"error": "这台机器现在连不上语音引擎。%s%s %s旁白这一轨先空着，"
                                      "画面一个字节都没动；等网通了再点一次就行。"
                                      % (_hint, _pr.get("why") or "", _tail),
                             "kind": "engine_offline", "probe": _pr,
                             # P141：回执里也带上"哪种不通、该做什么"。页面上已经有一句
                             # 结论了，可通过提交口失败的那一次（这一支的入口）只有引擎
                             # 原话；事后翻记录，两种不通长得一模一样。
                             "verdict": (_hist.get("verdict") if isinstance(_hist, dict) else "") or "",
                             "advice": (_hist.get("advice") if isinstance(_hist, dict) else "") or "",
                             "probe_hist": (_hist if isinstance(_hist, dict) else {})}, 503)
            return
        try:
            from lanes import codev as _cvm
            r = _cvm.remix_voice_only(p, voice=(str(d.get("voice") or "").strip() or None),
                                      rate=(str(d.get("rate") or "").strip() or None))
        except Exception as e:                   # noqa: BLE001
            self._send_json({"error": "重混没成：%s" % str(e)[:160]}, 500)
            return
        if not r.get("ok"):
            self._send_json({"error": r.get("why") or "重混没成"}, 400)
            return
        # 探测本身也有信息量：通是通了，可用了 2.9 秒才通，下一次大概还是会失败。
        try:
            r["probe"] = _pr
        except Exception:
            pass
        # 摘要缓存是按目录 mtime + 直接子项数判的：audio/ 里多了 voice_remix.json、
        # final/ 换了 mp4，而 final 的 mtime 不一定变（同大小覆盖时）。钉住那批
        # 踩过同一个坑，这里照 P136 的办法把这条目录的摘要丢掉。
        try:
            _sum_drop(p)
        except Exception:
            pass
        self._send_json(r)

    def _h_get_lanes_list_time(self, ctx):
        """GET /api/lanes/list-time —— P128：列表耗时账 + 退化告警。

        只读 `logs/list-time.json`（服务启动后自己量的那本账），不现量任何东西：
        现量本身要几秒，还会跟人正在看的列表抢线程——那就成了"为了查快不快而变慢"。
        """
        p = Path(__file__).resolve().parents[2] / "logs" / "list-time.json"
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            doc = {}
        v = list_time_verdict(doc)
        v["has"] = bool(doc)
        v["file"] = "logs/list-time.json"
        # P129：页面上那张"近七期"小表要每期各支路的冷耗时；不带的话前端要再打七次
        # 别的接口，或者干脆画不出来。只挑两列（期次 + 支路冷耗时），不带 bytes / delay。
        v["history"] = trim_time_hist(doc)
        self._send_json(v)

    def _h_get_lanes_roweight(self, ctx):
        """GET /api/lanes/roweight?lane=（P142）——骨架该多高，按这一路的实测账取。

        也回 `lanes`（账里都有哪几路），页面点开设置可以顺带看到"另外那几路多高"。
        """
        try:
            _ln = str(ctx.qs.get("lane", [""])[0] or "")
        except Exception:                        # noqa: BLE001
            _ln = ""
        self._send_json(roweight_doc(lane=_ln))

    def _h_post_lanes_roweight(self, ctx):
        """POST /api/lanes/roweight（P142）——页面画完列表，把这一屏的真行高报上来。

        body = `{"lane": "codev", "heights": [89, 147, ...]}`。只留最近 6 次采样；
        写字失败也不回 500——这是记账，账写不上不该打断人看列表。
        """
        d = ctx.data if isinstance(getattr(ctx, "data", None), dict) else {}
        hs = d.get("heights") if isinstance(d.get("heights"), list) else []
        hs = hs[:200]
        try:
            r = roweight_record(lane=str(d.get("lane") or ""), heights=hs)
        except Exception as e:                   # noqa: BLE001
            self._send_json({"ok": False, "why": "记账出错：%s" % str(e)[:120]})
            return
        self._send_json(r)

    def _h_post_lanes_voice_probe(self, ctx):
        """POST /api/lanes/voice-probe（P143）——现在就去探一次，探完把账读回来。

        与 GET 的分工：GET 只读账（不现探，现探要三秒）；这条是"人主动点了一次
        再探一次"，值得花那三秒。探的结果照常落账（`voice_engine_probe` 自己记），
        回执里额外给 `probe` 这一把的原始读数，页面据此决定"通了就把那行删掉"。
        """
        try:
            rec = voice_engine_probe()
        except Exception as e:                   # noqa: BLE001
            rec = {"ok": False, "stage": "?", "ms": 0, "why": str(e)[:200]}
        doc = voice_probe_doc(limit=50)
        if isinstance(doc, dict):
            doc["probe"] = rec
        self._send_json(doc or {"has": False, "probe": rec})

    def _h_post_lanes_warm_screen(self, ctx):
        """POST /api/lanes/warm-screen（P139）——只补"这一屏缺的那几条"摘要。

        body = `{"lane": "codev", "ids": ["..."]}`。页面画完列表后把缺摘要的
        那几条丢过来（最多 12 条），回来只更新这几行。
        路径刻意不在 /api/jobs 命名空间下：它补的是摘要字段，不是列表口径的一部分
        （P81 立的规矩——jobs 前缀的路由都要能说清支路口径，这条不掺进去）。
        """
        d = ctx.data if isinstance(getattr(ctx, "data", None), dict) else {}
        ids = d.get("ids") if isinstance(d.get("ids"), list) else []
        ids = [str(x) for x in ids[:24]]
        try:
            r = warm_screen(lane=str(d.get("lane") or ""), ids=ids)
        except Exception as e:                   # noqa: BLE001
            self._send_json({"error": "补摘要没成：%s" % str(e)[:160]}, 500)
            return
        self._send_json(r)

    def _h_get_lanes_voice_probe(self, ctx):
        """GET /api/lanes/voice-probe（P139）——这台机器通不通语音引擎的历史。

        只读 `logs/voice-probe.json`（最近 50 条），不现探：现探要三秒，
        而且"为了查通不通而先去连一次"正是要避免的那种等待。
        """
        self._send_json(voice_probe_doc(limit=50))

    def _h_get_lanes_jobs(self, ctx):
        # P138：这一屏到底慢在哪一段。从前进页面就"等一会儿"，等多久、等在哪没人说得清；
        # 现在把四段各记一个毫秒数，跟着响应一起回去（页面顶上那行小字就是它）。
        # 用 perf_counter（单调钟）：系统时间被校准过也不会出现负数。
        _t0 = time.perf_counter()
        # P80：支路工作台的缺省口径是 lanes（= 除剧情短剧以外的所有支路）。
        # 以前缺省是""，也就是全表：只要有一个调用点忘了带 lane，剧情短剧的任务就会
        # 混进支路列表（P79 修的是反方向，这一条是回程漏）。前端目前每次都显式带 lane，
        # 所以这里改缺省对现有页面零影响，只是把"忘了带"的后果从"混入"改成"不混入"。
        # P129：记一笔"这个支路在被打开"——预热名额的权重从这里来。
        # 只记支路名与时刻，代价是几次 dict 操作；落盘在函数内部节流。
        try:
            lane_visit_note(ctx.qs.get("lane", [""])[0])
        except Exception:
            pass
        import lane_scope
        want = lane_scope.scope_for("lanes.jobs", (ctx.qs.get("lane", [""])[0]))
        with _deps.jobs_lock:
            rows = [(jid, dict(j)) for jid, j in _deps.jobs.items()]
        _t_rows = time.perf_counter()
        items = []
        # P126：两段式。第一段只做"便宜"的判定与基础字段（不碰盘），第二段把
        # "每条都要读几个小 JSON"的摘要攒成一批丢进 8 路线程池。
        # 以前是顺着 for 一条一条读：226 条口播 = 3.6 秒纯串行文件 IO。
        base = []
        for jid, j in rows:
            lane = lane_scope.lane_of(j)
            if not lane_scope.match(j, want):
                continue
            item = {
                "id": jid,
                "lane": lane,
                "status": j.get("status", ""),
                "output": j.get("output_rel") or j.get("output_dir") or "",
                "started_at": j.get("started_at", ""),
                "finished_at": j.get("finished_at", ""),
                "error": (j.get("error") or "")[:400],
            }
            # 批次面板要写清"这一条为什么挂"：job["errors"] 是列表，最后一条才是真正
            # 把任务打挂的原因（前面多是中间告警）。只给前 3 条，别把列表响应撑大。
            if j.get("errors"):
                item["errors"] = [str(x)[:200] for x in (j.get("errors") or [])[:3]]
                # P130：存量任务在盘上没有 `error` 这个别名（它只在落库时镜像），
                # 光改写入端的话，跑过的老任务还得等下一次写库才好看。读的时候补一次，
                # 让列表行今天就能说出"为什么挂"，而不是等它们再跑一遍。
                if not item.get("error"):
                    item["error"] = str(item["errors"][-1])[:400]
            base.append((len(base), lane, j, item))
        _t_base = time.perf_counter()
        todo = []
        for idx, lane, j, item in base:
            _od = _job_out_dir(j)
            # 跑完的片摘要缓存十分钟，跑着的只留 2 秒——别让"这一片跑到第几步"停在旧账上
            _ttl = _sum_ttl_of(j)
            if lane == "talk":
                todo.append((("sum", idx), _talk_summary, _od, _ttl))
                todo.append((("head", idx), _script_head_of, _od, _ttl))
            elif lane == "codev":
                # P89：代码视频的行要能看出"几镜 / 多长 / 什么风格 / 渲了多少真帧"。
                # 摘要只读 edit.json 与 frames.json 两个小文件（不是扫目录），
                # 拿不到就留空——列表宁可少一行字，也不许为它去开目录遍历。
                todo.append((("sum", idx), _codev_summary, _od, _ttl))
            elif lane == "reverse":
                todo.append((("sum", idx), _reverse_summary, _od, _ttl))
                todo.append((("head", idx), _script_head_of, _od, _ttl))
        _ss0 = _sum_stat()
        got = _sum_many(todo)
        _ss1 = _sum_stat()
        _t_sum = time.perf_counter()
        for idx, lane, j, item in base:
            if lane == "talk":
                item.update(got.get(("sum", idx)) or {})
                item["script_head"] = got.get(("head", idx)) or ""
                # 排队/刚起跑时还没落 input.txt，script_head 是空的 → 卡片只能显示
                # 「（无口播稿副本）」。这里退回提交时记下的稿头，卡片才有内容。
                if not item.get("script_head"):
                    item["script_head"] = str(j.get("script_head") or "")
            elif lane == "codev":
                item.update(got.get(("sum", idx)) or {})
                # P92：确认门的状态只在内存里（盘上没有"我在等"这种事实），
                # 所以它必须从 job 上直接抄一笔，列表行才能显示「待确认」。
                item["gate_state"] = str(j.get("_gate_state") or "")
                item["script_head"] = str(j.get("script_head") or "") or str(item.get("title") or "")
            elif lane == "reverse":
                item.update(got.get(("sum", idx)) or {})
                item["script_head"] = got.get(("head", idx)) or ""
                # 排队/在跑的任务还没落 probe.json，摘要里的 src 是空的 → 卡片只能显示
                # 「（无参考片）」，跑的到底哪条片看不出来。这里补用提交时填的路径，
                # 探针一跑完 _reverse_summary 就会用 probe.json 里的绝对路径覆盖它。
                if not item.get("src"):
                    want_src = str((j.get("config") or {}).get("reverse_src") or "")
                    if want_src:
                        item["src"] = want_src
                        item["src_name"] = want_src.replace("\\", "/").rsplit("/", 1)[-1]
            # 排队信息与支路无关：前端要靠 queue_pos / queue_ahead 算"排第几、还等多久"
            if j.get("queue_note"):
                item["queue_note"] = j["queue_note"]
            if j.get("queue_pos"):
                item["queue_pos"] = j["queue_pos"]
            if j.get("queue_ahead") is not None:
                item["queue_ahead"] = j["queue_ahead"]
            items.append(item)
        items.sort(key=lambda x: x.get("started_at") or "", reverse=True)
        _t_pack = time.perf_counter()
        # 四段的毫秒数。取任务（内存拷贝）/ 判定（逐条算 lane 与基础字段）/ 摘要（线程池读盘）
        # / 拼装（组条目、排序）。哪一段占了九成，就是哪一段该优化——不再靠猜。
        _timing = {
            "total_ms": int((_t_pack - _t0) * 1000),
            "rows_ms": int((_t_rows - _t0) * 1000),
            "base_ms": int((_t_base - _t_rows) * 1000),
            "sum_ms": int((_t_sum - _t_base) * 1000),
            "pack_ms": int((_t_pack - _t_sum) * 1000),
            "n": len(items), "all": len(rows),
            # P170：摘要那一段拆成三档（内存 / 盘上 / 真读）。只报一个总毫秒数
            # 看不出该往哪修；这三档一起看，就知道缓存到底有没有在干活。
            "sum_mem": _ss1["mem"] - _ss0["mem"],
            "sum_disk": _ss1["disk"] - _ss0["disk"],
            "sum_live": _ss1["live"] - _ss0["live"],
            "sum_asked": len(todo),
            "sum_disk_rows": _sum_disk_stat()["rows"],
        }
        # P80：支路侧同样记账（ep=lanes.jobs）。主站与支路工作台写同一个文件，
        # 排查"从支路切回主线，列表条数变了"时能一眼看出是哪个入口取的。
        try:
            import lane_scope
            from server import JOBS_DIR as _jd
            try:
                _ua = str((getattr(self, "headers", None) or {}).get("User-Agent", "") or "")
            except Exception:
                _ua = ""
            lane_scope.journal(_jd, "lanes.jobs", want, len(items),
                               extra={"all": len(rows),
                                      "ua": (hashlib.sha1(_ua.encode("utf-8", "replace")).hexdigest()[:6]
                                             if _ua else "")})
        except Exception:
            pass
        try:
            import lane_scope
            from server import JOBS_DIR as _jd2
            _ll, _lc = lane_scope.journal_state(_jd2)
            _hdr = {"X-Jobs-Lane": want, "X-Jobs-Scope-Log": "%d/%d" % (_ll, _lc)}
        except Exception:
            _hdr = {"X-Jobs-Lane": want}
        self._send_json({"items": items, "lane": want, "timing": _timing}, headers=_hdr)
        return

    def _talk_script_head(self, out_dir):
        # 注意：不能写成 @staticmethod —— server._inject_handler_mixins 是
        # `getattr(mixin_cls, name)` 拿函数再 setattr 到 Handler，staticmethod 会被摊平成
        # 普通函数，注入后重新变成「绑定 self 的实例方法」，调用时报
        # "takes 1 positional argument but 2 were given"。这里保持普通方法签名。
        # P126：实现搬到模块级 _script_head_of，好让列表能把"读稿头"和摘要一起
        # 丢进线程池；这个方法留着是因为详情页与老调用点还在用它。
        return _script_head_of(out_dir)

    # ── 提交前体检（P22）────────────────────────────────────
    def _h_get_lanes_precheck(self, ctx):
        """GET /api/lanes/precheck?lane=talk&output_dir=...

        只读盘、不建目录、不写任何东西：体检失败也不能挡住提交，所以前端把它
        当"锦上添花"用（拿不到就照常提交）。
        """
        from server import resolve_output_dir
        lane = (ctx.qs.get("lane", [""])[0] or "").strip() or "talk"
        if lane not in ("talk", "reverse", "cut"):
            self._send_json({"error": "不认识的支路：%s" % lane}, 400)
            return
        raw = (ctx.qs.get("output_dir", [""])[0] or "").strip()
        if not raw:
            if lane == "cut":
                # 轻剪辑：还没填输出目录也要能验单（源片和单子都在参数里）
                params0 = {}
                rawp0 = (ctx.qs.get("params", [""])[0] or "").strip()
                if rawp0:
                    try:
                        params0 = json.loads(rawp0) or {}
                    except Exception:
                        params0 = {}
                self._send_json(_precheck("cut", "", params0))
                return
            self._send_json({"error": "需要 output_dir"}, 400)
            return
        p, err = resolve_output_dir(raw)
        if err:
            self._send_json({"error": err}, 400)
            return
        # 预测要用的参数（音色/语速/灵敏度…）由前端按当前表单打成一段 JSON 传上来。
        # 不传也能体检，只是"哪几步会重算"会退回纯 mtime 判据（也是真判据，只是没参数对照）。
        params = {}
        rawp = (ctx.qs.get("params", [""])[0] or "").strip()
        if rawp:
            try:
                params = json.loads(rawp) or {}
                if not isinstance(params, dict):
                    raise ValueError("params 必须是 JSON 对象")
            except Exception as e:
                self._send_json({"error": "params 不是合法 JSON：%s" % e}, 400)
                return
        self._send_json(_precheck(lane, p, params))
        return

    # ── 代码视频明细（P89）─────────────────────────────
