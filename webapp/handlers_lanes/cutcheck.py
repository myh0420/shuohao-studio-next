"""handlers_lanes/cutcheck.py — 拆片前置校验与对账（P191 从 handlers_lanes.py 拆出）。

来源：webapp/handlers_lanes.py 原 L4715–L5172，逐字搬运。唯一改动是把 server 侧的裸名
（jobs / jobs_lock / PROJECT_ROOT / load_config / _json_safe / publish / _jr / _detaicache）
写成 `_deps.xxx`——测试打桩只有 deps 一处落点，拆包不会出现「各持一份副本」。
`tests/_src.py` 的 src_norm() 会把 `_deps.` 前缀剥掉再比，所以按原字面写的静态断言照旧成立。

⚠ 禁止重跑 .tmp/p191_split3.py：一次性迁移脚本，读切前快照；重跑会覆盖此后新增的业务。
"""

from pathlib import Path
import json
import time
from .timeline import _human_bytes, _talk_disk
from .views import _cut_disk, _last_req, _predict, _reverse_disk


def _cut_est_fill(pred, nums):
    """把「这次这张单要切多少秒」换成耗时估计（P38）。

    旧实现只从盘上 plan.json 算秒数，于是新目录/新单时 est_sec 恒为 0，
    存进快照后对账那一行永远是空的——"没估计"和"估计不准"是两件事，
    对账要先有估计才能对。
    """
    try:
        secs = float((nums or {}).get("want_sec") or 0)
    except (TypeError, ValueError):
        secs = 0.0
    if not secs or not isinstance(pred, dict):
        return pred
    if int(pred.get("est_sec") or 0):
        return pred
    est = max(6, int(secs * 0.45 + 4))
    pred["est_sec"] = est
    pred["est_text"] = ("这条片子约 %.1fs（按这次这张单），实测逐段重编码 + 拼接约 %ds（1080×1920，i7-8750H）"
                        % (secs, est))
    return pred


def _precheck(lane, out_dir, params=None):
    """提交前体检（P22）：这个目录上次跑完了没有、现在提交会沿用还是会重算。

    为什么需要它：表单默认每次新建 `run-<ts>-<jid>` 目录，但一旦填了「输出目录」，
    就会往老目录里续跑。老目录可能是残的（少一张图板、只有图板没成片），
    提交前先看一眼，比出片后才发现便宜得多。

    verdict：empty（没有目录/空）· done（齐全）· warn（有需要注意的）· partial（残）
    """
    # out_dir 允许为空：轻剪辑在"还没填输出目录"时也要能验单（P37），
    # 那时没有目录可看，但源片和剪辑单已经在表单里了。
    out = Path(out_dir) if str(out_dir or "").strip() else None
    lane = str(lane or "").strip() or "talk"
    force_key = {"talk": "talk_force", "reverse": "reverse_force"}.get(lane, "")
    prev_req0 = {}
    if out is not None and out.is_dir():
        try:
            prev_req0, _pj = _last_req(out)
        except Exception:
            prev_req0 = {}
    if out is None or not out.is_dir():
        _f, _a = ([], [])
        _nums = None
        if lane == "cut":
            # 新目录也要验单：坏单提交上去照样要等 C1 才被拒（P37）
            # P38：这组数会随任务存快照、跑完拿它对账，所以只算一遍、一路传下去。
            _nums = _cut_numbers(out, params or {})
            _f, _a = _cut_edits_check(out, params or {}, [], [], nums=_nums)
        _bad = [x for x in _a if x.get("level") == "bad"]
        _pred = ({"rows": [], "changes": [], "reuse": 0, "redo": 0, "miss": 0,
                  "text": "还没填输出目录，这次会新建一个跑", "force": False, "force_key": ""}
                 if out is None else _predict(lane, out, params))
        if lane == "cut":
            _pred = _cut_est_fill(_pred, _nums)
        if _bad:
            # 目录不存在不代表没问题：单子坏了，现在提交一定白跑一趟
            return {"lane": lane, "dir": str(out or ""), "exists": False, "verdict": "partial",
                    "title": "这张单现在提交会被拒", "hint": "C1 会把下面几条原样退回来",
                    "facts": _f, "alerts": _a, "suggest_force": False, "force_key": force_key,
                    "predict": _pred, "plan": _nums}
        return {"lane": lane, "dir": str(out or ""), "exists": False, "verdict": "empty",
                "title": "这个目录还不存在" if out is not None else "还没填输出目录",
                "hint": "这次会新建目录、从零跑一遍",
                "facts": _f, "alerts": _a, "suggest_force": False, "force_key": force_key,
                "predict": _pred, "plan": _nums}

    if lane == "talk":
        from lanes.talk import _view_from_disk
        try:
            view = _view_from_disk(out)
        except Exception:
            view = {}
        disk = _talk_disk(out, view, {})
        complete = bool((view.get("final") or {}).get("mp4_bytes"))
    elif lane == "cut":
        # P37：轻剪辑也要能体检。这里做的正是"提交前能省下的那次白跑"：
        # 源片在不在、剪辑单能不能解析、段数/总长和片长对不对得上。
        disk = _cut_disk(out)
        complete = (out / "plan.json").is_file() and (out / "final" / "E01.mp4").is_file()
    else:
        from lanes.reverse import load_run_view
        try:
            view = load_run_view(out, "")
        except Exception:
            view = {}
        disk = _reverse_disk(out, view, {})
        probe_ok = (out / "probe.json").is_file()
        pace_ok = (out / "pace_baseline.json").is_file()
        complete = probe_ok and pace_ok

    facts = disk.get("items") or []
    alerts = disk.get("alerts") or []
    # 空目录 + 好单不该被判成"上次没跑完"：`any_file` 下面还要算上"这张单"那几行，
    # 而它们的状态是「—」（不是产物、也不是缺），会把空目录顶成 partial（P38 实测）。
    _disk_has = any(f.get("state") != "缺" for f in facts)
    # 轻剪辑：把"这次这张单子本身对不对"当场算出来（P37）。
    # 这是体检最值钱的一条——坏单提交上去要等 C1 才被拒，白等一次。
    if lane == "cut":
        # P38：数只算一遍，fact/快照/对账都用它
        _nums = _cut_numbers(out, params or {})
        facts, alerts = _cut_edits_check(out, params or {}, facts, alerts, nums=_nums)
    else:
        _nums = None
    # 语音引擎在不在（P27）：这条不看盘面，看解释器。缺包时提交会静音出片，
    # 所以放在体检里最显眼的位置（红字），而不是等 T6 的 warn。
    if lane == "talk":
        # 镜头配方（P32）：体检要把"这次用的是哪套镜头、代价是什么"先说清。
        # 幅度超安全线（>3%）不是错误，是代价——红字会让人以为不能选，所以用 warn。
        _rid = str((params or {}).get("talk_recipe")
                   or (prev_req0 or {}).get("talk_recipe") or "").strip()
        if _rid:
            try:
                from lanes import recipes as _rc
                _rec = _rc.resolve(_rid) or {}
                facts.insert(0, {"key": "talk_recipe", "label": "镜头配方",
                                 "brief": _rc.describe(_rid),
                                 "note": _rec.get("desc") or ""})
                for _w in _rec.get("warns") or []:
                    alerts.insert(0, {"level": "warn", "text": _w})
            except Exception as _re:
                alerts.insert(0, {"level": "bad",
                                  "text": "镜头配方不可用：%s" % _re})
        try:
            from lanes.talk import voice_status as _vs
            _eng = (params or {}).get("talk_engine") or (prev_req0 or {}).get("talk_engine") or "edge-tts"
            _voi = (params or {}).get("talk_voice") or (prev_req0 or {}).get("talk_voice") or ""
            _vok, _vmsg = _vs(_eng, _voi)
            if not _vok:
                alerts.insert(0, {"level": "bad", "text": "语音引擎不可用：%s" % _vmsg})
        except Exception:
            pass
    # 「再跑一次会怎样」：和详情页共用同一份预测，面板上直接给每行一个"会沿用/会重算/缺"
    prev_req, prev_jid = _last_req(out)
    if prev_req and isinstance(params, dict) and not params.get("_prev_req"):
        params = dict(params)
        params["_prev_req"] = prev_req
    pred = _predict(lane, out, params)
    if lane == "cut":
        pred = _cut_est_fill(pred, _nums)
    next_by_key = {r.get("key"): r.get("action") for r in (pred.get("rows") or [])}
    for f in facts:
        f["next"] = next_by_key.get(f.get("key"), "")
        r = next((x for x in (pred.get("rows") or []) if x.get("key") == f.get("key")), None)
        f["next_note"] = (r or {}).get("note", "")
    any_file = any(f.get("state") != "缺" for f in facts) if lane != "cut" else _disk_has
    bad = [a for a in alerts if a.get("level") == "bad"]
    warn = [a for a in alerts if a.get("level") == "warn"]

    if not any_file:
        verdict, title = "empty", "目录里还没有产物"
        hint = "这次会从零跑一遍"
    elif bad or not complete:
        verdict, title = "partial", "这个目录上次没跑完"
        hint = "缺的东西写在下面。想干净重做就勾「忽略已有产物（强制重算）」，否则会比上游新就沿用"
    elif warn:
        verdict, title = "warn", "产物齐全，但有几处值得先看一眼"
        hint = "不勾「忽略已有产物」时，比上游新的那几步会被沿用"
    else:
        verdict, title = "done", "上次跑完了，产物齐全"
        hint = "不勾「忽略已有产物」的话，这次很可能几秒就跑完（全部沿用）"

    # 最该说的一句：体检判了"残缺"，可判据却会让那几步沿用 —— 也就是说
    # 就这样交上去，缺的图板/片段**不会被补**。P21 里那张删掉的图板正是这种情况，
    # 光看"沿用 5 步"会以为一切正常。
    # 「上次跑完了」这句话并没说谎，但"这次会怎样"可能是好几步重算（P26）：
    # 抬头必须跟第三列一致，别一边写"几秒就跑完"一边列三步重算。
    if verdict == "done":
        _redo = [r for r in (pred.get("rows") or [])
                 if r.get("action") in ("重算", "缺") and r.get("key") != "t6"]
        if _redo:
            hint = ("上次跑完了，但这次有 %d 步要重算（%s）；不勾强制重算就只会重做这几步"
                    % (len(_redo), "、".join(str(r.get("label")) for r in _redo)))

    # 轻剪辑没有「忽略已有产物（强制重算）」这个复选框 —— 它每次提交就是从头重跑。
    # 上面那几句"勾强制重算"的话在这儿是假的（页面上根本没有可勾的东西），
    # 所以按 C1 会不会拒、会不会覆盖，单独说一遍（P37）。
    if lane == "cut":
        _gate = [a for a in alerts if a.get("gate")]
        if _gate:
            verdict, title = "partial", "这张单现在提交会被拒"
            hint = "C1 会把下面几条原样退回来"
        elif verdict == "partial":
            hint = "缺的东西写在下面。剪这一支路没有沿用：提交就从头全跑一遍"
        elif verdict in ("warn", "done"):
            hint = "这一页没有「沿用」这一步：想留下现有成片就先改输出目录，否则提交会全跑一遍并覆盖它"
        pred["caution"] = ""

    if verdict == "partial" and (pred.get("reuse") or 0) > 0:
        pred["caution"] = ("体检说这个目录残缺，但按判据这几步仍会沿用 —— 缺的产物不会被补回来；"
                           "要补齐请勾「忽略已有产物（强制重算）」")
    else:
        pred["caution"] = ""

    return {"lane": lane, "dir": str(out), "exists": True, "verdict": verdict,
            "title": title, "hint": hint, "facts": facts, "alerts": alerts,
            "suggest_force": verdict in ("partial", "warn"), "force_key": force_key,
            "predict": pred, "prev_jid": prev_jid, "plan": _nums}

def _cut_numbers(out_dir, params):
    """把"这张单到底要切什么"算成一组数（P38）。

    为什么单开：同一组数要在三个地方说同一句话 —— 体检（P37）说给用户听、
    提交时随任务存快照、跑完拿它对账。三处各算一遍，早晚会算出三个答案，
    到那时"预计 20.77s / 实际 20.77s"这种话就是编的。
    只读：源片探针 + `cut.parse_edits`，不建目录、不写文件。
    """
    from lanes.cut import parse_edits, _probe as _cut_probe
    out = Path(out_dir) if str(out_dir or "").strip() else None
    params = params or {}
    nums = {"src": "", "src_name": "", "src_dur": 0.0, "src_audio": False,
            "w": 0, "h": 0, "fps": 0, "seg": 0, "want_sec": 0.0,
            "edits": "", "ranges": [], "err": ""}
    prev_plan = {}
    try:
        prev_plan = (json.loads((out / "plan.json").read_text(encoding="utf-8")) or {}) if out else {}
    except Exception:
        prev_plan = {}
    src_raw = (str(params.get("cut_src") or "").strip().strip('"')
               or str(prev_plan.get("src") or "").strip())
    edits = str(params.get("cut_edits") or "")
    if not edits.strip():
        # 表单没带，就退回目录里上次那份（用户是来续跑/重跑老目录的）
        edits = str(prev_plan.get("edits_raw") or "")
    nums["edits"] = edits
    if not src_raw:
        nums["err"] = "没有源片路径"
        return nums
    src = Path(src_raw).expanduser()
    if not src.is_absolute():
        src = Path(__file__).resolve().parents[2] / src
    nums["src"], nums["src_name"] = str(src), src.name
    if not src.is_file():
        nums["err"] = "源片不存在：%s" % src
        return nums
    try:
        info = _cut_probe(src)
    except Exception as e:
        nums["err"] = "源片读不出来：%s" % e
        return nums
    if not info.get("has_video"):
        nums["err"] = "源片没有视频轨，切不了：%s" % src.name
        return nums
    nums.update({"src_dur": float(info.get("dur") or 0),
                 "src_audio": bool(info.get("has_audio")),
                 "w": info.get("w") or 0, "h": info.get("h") or 0,
                 "fps": info.get("fps") or 0})
    if not edits.strip():
        nums["err"] = "没有剪辑单"
        return nums
    ranges, err = parse_edits(edits, nums["src_dur"])
    if err:
        nums["err"] = "剪辑单过不了 C1：%s" % err
        return nums
    nums["seg"] = len(ranges)
    nums["want_sec"] = round(sum(float(r["dur"]) for r in ranges), 3)
    nums["ranges"] = [{"start": r.get("start"), "end": r.get("end"),
                       "dur": r.get("dur")} for r in ranges]
    return nums


def _cut_edits_check(out_dir, params, facts, alerts, nums=None):
    """体检里最该先说的一条：这张剪辑单现在提交，C1 能不能过（P37）。

    数由 `_cut_numbers` 统一算（P38 起它在提交、详情页对账时也用同一份），
    这里只负责把结论插在最前面，别让人往下翻才看到"单子坏了"。
    """
    out = Path(out_dir) if str(out_dir or "").strip() else None
    nums = nums if nums is not None else _cut_numbers(out, params)
    prev_plan = {}
    try:
        prev_plan = (json.loads((out / "plan.json").read_text(encoding="utf-8")) or {}) if out else {}
    except Exception:
        prev_plan = {}
    err = str(nums.get("err") or "")
    if err:
        _txt = {"没有源片路径": "没有源片路径：这次提交 C1 会直接拒（表单和目录里都没有）",
                "没有剪辑单": "没有剪辑单：C1 会拒（表单和 plan.json 都没有）"}.get(err, err)
        alerts.insert(0, {"level": "bad", "gate": True, "text": _txt})
        return facts, alerts
    facts.insert(0, {"key": "cut_src", "label": "源片",
                     "brief": "%s · %.2fs · %sx%s · %s fps%s" % (
                         nums["src_name"], nums["src_dur"], nums["w"], nums["h"],
                         ("%.2f" % nums["fps"]).rstrip("0").rstrip(".") if nums["fps"] else "?",
                         " · 有音轨" if nums["src_audio"] else " · 无音轨"),
                     "state": "—"})
    facts.insert(1, {"key": "cut_plan", "label": "这张单",
                     "brief": "%d 段 · 要 %.2fs（片长 %.2fs 的 %.0f%%）"
                              % (nums["seg"], nums["want_sec"], nums["src_dur"],
                                 100.0 * nums["want_sec"] / max(0.01, nums["src_dur"])),
                     "state": "—"})
    _prev_src = str(prev_plan.get("src") or "").strip()
    _prev_edits = str(prev_plan.get("edits_raw") or "").strip()
    if _prev_src and _prev_src != str(nums["src"]):
        alerts.insert(0, {"level": "warn",
                          "text": "这次换了一条源片（上次是 %s）：提交会覆盖 plan.json 与 parts/"
                                  % Path(_prev_src).name})
    elif _prev_edits and _prev_edits != str(nums.get("edits") or "").strip():
        alerts.insert(0, {"level": "warn",
                          "text": "剪辑单和 plan.json 里上次那张不同：C1 会重写它，上次切出来的片段会被删掉重切"})
    return facts, alerts


def _cut_reconcile(job, snap, plan, ranges, tally, fin, out_dir):
    """P38：把"提交前体检说过的话"和"真跑出来的东西"摆在一起对账。

    为什么值得单开一块：体检从 P37 起会预告"这张单现在提交会被拒""3 段 20.77s"
    "这里已有的成片会被覆盖"，可没有一处回头核对过这些预告兑现了没有。
    预告说错不是小事 —— 用户正是照它决定点不点提交的。

    每行三格：体检说的 / 实际做的 / 凭什么这么判。state 四档：
      ok   对上了（可以放心）
      bad  话没兑现（体检或实现有一边错了，必须看一眼）
      warn 有差但可解释（比如机器慢）
      info 只供参考，不判对错
    """
    if snap is None:
        return {"ok": False, "rows": [],
                "note": "这条任务是 P38 之前跑的，提交时没留体检快照（只对之后新提交的任务生效）"}
    if snap.get("error"):
        return {"ok": False, "rows": [],
                "note": "提交时体检没跑通，没有可对账的东西：%s" % snap["error"]}

    rows = []

    def add(key, label, want, got, state, note=""):
        rows.append({"key": key, "label": label, "want": want, "got": got,
                     "state": state, "note": note})

    sp = snap.get("plan") or {}
    seg_want = int(sp.get("seg") or 0)
    seg_got = len(ranges or [])
    if seg_want or seg_got:
        add("seg", "段数",
            ("%d 段" % seg_want) if seg_want else "—（体检时单子没通过）",
            "%d 段片段" % seg_got if seg_got else "一段都没有",
            "ok" if seg_want and seg_want == seg_got else ("bad" if seg_want else "warn"),
            "单子说几段，parts/ 里就该有几段" if seg_want == seg_got
            else "提交的那张单和真跑的不是同一张（中间改过 plan.json / 表单？）")

    want_sec = float(sp.get("want_sec") or 0)
    got_want = float(tally.get("want_sec") or 0)
    if want_sec or got_want:
        d = abs(got_want - want_sec)
        add("want", "要多少秒", "%.2fs" % want_sec, "%.2fs" % got_want,
            "ok" if d <= 0.05 else ("warn" if d <= 0.5 else "bad"),
            "体检时按这张单算的总长，与 plan.json 重算的一致" if d <= 0.05
            else "差 %.2fs：提交后单子被改过，或者两处算法已经不一致" % d)

    fin_sec = float(tally.get("final_sec") or 0)
    # 「记录说的」不等于「盘上有的」：plan.json 记着 20.79s，可 final/E01.mp4
    # 被删了/被挪走了，只拿记录比记录还会判"全兑现"——那是这张表最不该犯的错。
    try:
        fin_on_disk = (Path(out_dir) / "final" / "E01.mp4").is_file()
    except Exception:
        fin_on_disk = False
    if want_sec and fin_sec:
        d = fin_sec - want_sec
        add("final", "成片时长", "%.2fs" % want_sec, "%.2fs" % fin_sec,
            ("ok" if abs(d) <= 0.35 else ("warn" if abs(d) <= 1.0 else "bad")) if fin_on_disk
            else "bad",
            "差 %+.2fs（容差 0.35s：拼接会有帧对齐误差）" % d if fin_on_disk
            else "这个时长是 plan.json 里记的，但 final/E01.mp4 已经不在盘上了")

    if sp.get("src_audio") is not None and fin_sec and fin_on_disk:
        want_a, got_a = bool(sp.get("src_audio")), bool(fin.get("has_audio"))
        add("audio", "音轨", "该有（源片有音轨）" if want_a else "该没有",
            "有" if got_a else "没有",
            "ok" if want_a == got_a else "bad",
            "源片有音轨就必须原样带过来，静音出片是最难发现的一种失败"
            if want_a != got_a else "")

    # 耗时拆成两行：估计覆盖的是"逐段重编码 + 拼接"，而任务墙钟还含启动、落库、
    # 自检等开销。混在一起比，会把"管线慢"说成"切片慢"（P38 实测：切片 20s、
    # 墙钟 108s，差的那 88s 全在切片之外）。
    est = int((snap.get("predict") or {}).get("est_sec") or 0)
    wall = 0
    try:
        t0 = time.mktime(time.strptime(str(job.get("started_at") or ""), "%Y-%m-%d %H:%M:%S"))
        t1 = time.mktime(time.strptime(str(job.get("finished_at") or ""), "%Y-%m-%d %H:%M:%S"))
        wall = int(max(0, t1 - t0))
    except Exception:
        wall = 0
    if est:
        work = 0
        try:
            parts = sorted((Path(out_dir) / "parts").glob("*.mp4"),
                           key=lambda x: x.stat().st_mtime)
            fpath0 = Path(out_dir) / "final" / "E01.mp4"
            if parts and fpath0.is_file():
                work = int(max(0, fpath0.stat().st_mtime - parts[0].stat().st_mtime))
        except Exception:
            work = 0
        if work:
            add("work", "切段+拼接耗时", "约 %ds" % est, "%ds" % work,
                "ok" if work <= max(est * 1.6, est + 8)
                else ("warn" if work <= max(est * 2.5, est + 20) else "bad"),
                "从切出第 1 段到成片落盘；这才是估计真正覆盖的那一段"
                if work <= max(est * 1.6, est + 8) else
                "比估计慢：磁盘/CPU 被别的任务占着，或分辨率/码率比样片高")
        if wall:
            add("wall", "整条任务（墙钟）", "不含在估计里", "%ds" % wall,
                "info",
                "含启动、落库、交付自检；它慢不等于切片慢 —— 看上一行，"
                "逐段明细见下面「时间去哪了」")

    prev = snap.get("prev_final")
    if prev:
        fpath = Path(out_dir) / "final" / "E01.mp4"
        now = None
        if fpath.is_file():
            st = fpath.stat()
            now = {"bytes": st.st_size, "mtime": round(st.st_mtime, 3)}
        same = bool(now and now.get("mtime") == prev.get("mtime")
                    and now.get("bytes") == prev.get("bytes"))
        add("overwrite", "覆盖旧成片",
            "会覆盖（提交前有 %s）" % _human_bytes(prev.get("bytes")),
            ("换成新文件（%s）" % _human_bytes((now or {}).get("bytes"))) if now and not same
            else ("还是原来那个文件" if same else "成片不在了"),
            "ok" if now and not same else "bad",
            "体检说会覆盖，实际确实重写了" if now and not same
            else ("体检说会覆盖，但成片一个字节都没变 —— C3 可能没跑到" if same
                  else "体检说会覆盖，跑完却没有成片"))

    # 体检的判决本身也要兑现：说"会被拒"的，C1 就该拒；说"会跑通"的，就该跑通。
    # 两边对不上，多半是判据漂了 —— 这比时长差 0.1s 严重得多。
    gates = [a for a in (snap.get("alerts") or []) if a.get("gate")]
    # 成功状态在任务表里是 done（不是 ok）—— P38 实测把这个行判成 bad，
    # 因为只认了 "ok"。两个都要认，否则每条成功的片子都自带一条假红（P38）。
    ok_run = str(job.get("status") or "") in ("ok", "done") and bool(fin_sec)
    if snap.get("verdict") == "partial" and gates:
        add("verdict", "体检判决", "会被 C1 拒（%s）" % (gates[0].get("text") or "")[:28],
            "任务跑通了" if ok_run else "任务没跑通",
            "warn" if ok_run else "ok",
            "你点的是「仍然提交」：真被拒了说明体检说得对" if not ok_run
            else "体检说会被拒，实际却跑通了 —— 判据和 C1 不一致，得查")
    else:
        add("verdict", "体检判决", str(snap.get("title") or ""),
            ("任务跑通了" if ok_run else "任务没跑通（%s）"
             % (str(job.get("error") or "") or "见下面的问题")),
            "ok" if ok_run else "bad",
            "体检没说会失败，也确实跑通了" if ok_run else "体检没说会失败，结果没跑通")

    bad = [r for r in rows if r["state"] == "bad"]
    warn = [r for r in rows if r["state"] == "warn"]
    if bad:
        summary = "有 %d 条没兑现" % len(bad)
    elif warn:
        summary = "%d 条有差（可解释）" % len(warn)
    else:
        summary = "体检说的都兑现了"
    return {"ok": True, "when": snap.get("at") or "", "verdict": snap.get("verdict"),
            "title": snap.get("title") or "", "hint": snap.get("hint") or "",
            "rows": rows, "bad": len(bad), "warn": len(warn), "summary": summary,
            "note": ""}


