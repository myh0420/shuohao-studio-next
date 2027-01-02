"""handlers_lanes/timeline.py — 时间轴 / 槽位账 / 成片分桶（P191 从 handlers_lanes.py 拆出）。

来源：webapp/handlers_lanes.py 原 L5173–L5839，逐字搬运。唯一改动是把 server 侧的裸名
（jobs / jobs_lock / PROJECT_ROOT / load_config / _json_safe / publish / _jr / _detaicache）
写成 `_deps.xxx`——测试打桩只有 deps 一处落点，拆包不会出现「各持一份副本」。
`tests/_src.py` 的 src_norm() 会把 `_deps.` 前缀剥掉再比，所以按原字面写的静态断言照旧成立。

⚠ 禁止重跑 .tmp/p191_split3.py：一次性迁移脚本，读切前快照；重跑会覆盖此后新增的业务。
"""

from pathlib import Path
import json
import time
from .summaries import T2_ABORT_NOTE
from .views import _bytes_text, _count_idx, _dir_index_cached, _fs_stat, _state_of


def _ts2sec(s):
    """'2026-12-22 10:37:03' → 秒（float）。读不出就给 None，绝不猜。"""
    try:
        return time.mktime(time.strptime(str(s or "").strip(), "%Y-%m-%d %H:%M:%S"))
    except Exception:
        return None


def _submit_record(job):
    """读任务的 `.submit.json`（提交那一刻的十段实测）。读不到就给空 dict。"""
    try:
        import submit_timing as _stm
        return _stm.read_record(job.get("output_dir") or "")
    except Exception:
        return {}


def _read_boot(job):
    try:
        from lanes import boot as _bootmod
        return _bootmod.read_boot(job.get("output_dir") or "")
    except Exception:
        return {}


def _boot_row(job, boot_sec, srec=None):
    """「启动到 C1」这一行：先给一句默认说明，再用 .boot.json / .submit.json 覆盖成细账。

    P47 起 talk/reverse 也走这里（它们的步骤表没有时间戳，只有提交期这一份证据）。
    """
    row = {"key": "boot", "label": "启动到 C1", "sec": max(0, int(boot_sec or 0)),
           "note": "建目录、落 input.txt、装载支路与步骤表；这一步之后才有第一条步骤时间戳"}
    try:
        from lanes import boot as _bootmod
        _bt = _read_boot(job)
        _srec = srec if isinstance(srec, dict) else _submit_record(job)
        note2 = _bootmod.breakdown(_bt, boot_sec, submit=_srec) if _bootmod else ""
        if not note2 and _srec.get("ms"):
            # 连 .boot.json 都没有（只有提交期证据）时，也要给出一句话，
            # 否则这一行就退回「建目录、落 input.txt」那种等于没说的话。
            try:
                import submit_timing as _stm2
                note2 = "提交期 %s → %s" % (_stm2._sec(_srec.get("total_ms") or 0),
                                            _stm2.brief(_srec))
            except Exception:
                note2 = ""
        if note2:
            row["note"] = note2
        if _bt.get("phases_ms"):
            row["parts"] = _bt.get("phases_ms") or {}
            row["pre_entry_ms"] = _bt.get("pre_entry_ms")
        if _srec.get("ms"):
            row["submit_ms"] = _srec.get("ms")
            row["submit_cpu_ms"] = _srec.get("cpu_ms") or {}
            row["submit_total_ms"] = _srec.get("total_ms")
            row["submit_segments"] = _srec.get("segments") or []
            row["submit_lane"] = _srec.get("lane") or (job.get("lane") or "")
    except Exception:
        pass
    return row


def _cut_timeline(job, tally=None):
    """P39：这条任务的时间到底花在哪。

    为什么要有它：P38 只能给出一个"整条墙钟 40s / 切片 12s"，差的那 28s
    是一句"含启动、落库、自检"糊过去的。糊过去的代价是——真出了问题也看不见。
    这里把 steps 上已有的 started_at/finished_at 摊开成阶段账，剩下对不上的
    部分单列一行「未归类」，宁可摆出来也不替它编理由。

    精度诚实：步骤时间戳只到秒，所以每条至少 ±1s，总和与墙钟的差 <2s 时
    不单列残差（那是取整误差，不是开销）。
    """
    steps = [s for s in (job.get("steps") or []) if isinstance(s, dict)]
    t0 = _ts2sec(job.get("started_at"))
    t1 = _ts2sec(job.get("finished_at"))
    # P47：提交期那张表（.submit.json）是提交那一刻自己落的证据，不依赖步骤时间戳。
    # talk/reverse 的步骤表没有 started_at/finished_at，以前这里直接早退，
    # 于是「十段明细」只在 cut 页面上看得到——先把证据读出来，早晚退都用得上。
    _srec0 = _submit_record(job)
    if t0 is None or t1 is None or t1 < t0:
        if _srec0.get("ms"):
            _r = _boot_row(job, 0, _srec0)
            _r["share"] = 100          # 只有这一行，占比就是满的（页面按 share 画条）
            return {"ok": True, "rows": [_r], "wall": 0, "sum": 0,
                    "residual": 0, "submit_only": True,
                    "note": "这条任务还没有可用的步骤时刻；下面只有提交那一刻的实测（.submit.json）"}
        return {"ok": False, "rows": [], "wall": 0, "sum": 0, "residual": 0,
                "note": "这条任务还没有可用的开始/结束时刻（在跑、或时间戳缺失）"}
    wall = int(round(t1 - t0))

    spans = []          # [(key, label, start, end, note)]
    for s in steps:
        a, b = _ts2sec(s.get("started_at")), _ts2sec(s.get("finished_at"))
        if a is None or b is None or b < a:
            continue
        spans.append((str(s.get("name") or ""), a, b, str(s.get("status") or "")))
    if not spans:
        if _srec0.get("ms"):
            _r = _boot_row(job, 0, _srec0)
            _r["share"] = 100
            return {"ok": True, "rows": [_r], "wall": wall, "sum": 0,
                    "residual": wall, "submit_only": True,
                    "note": "步骤上没有时间戳（这支路不记步骤时刻）；提交期明细取自 .submit.json，"
                            "整条墙钟 %ds" % wall}
        return {"ok": False, "rows": [], "wall": wall, "sum": 0, "residual": wall,
                "note": "步骤上没有时间戳（旧任务），只有墙钟 %ds" % wall}

    first_start = min(x[1] for x in spans)
    last_end = max(x[2] for x in spans)

    rows = []
    boot = int(round(first_start - t0))
    # P44：有了 .boot.json 就把它摊开；即便整秒算出来是 0 也要展示——
    # 以前 `boot > 0` 才出行，导致 0.2–0.4s 的启动被整行吞掉（看起来像"没有启动"）。
    _bt = _read_boot(job)
    if boot > 0 or (_bt and _bt.get("phases_ms")):
        rows.append(_boot_row(job, boot, _srec0))


    # 按步骤名前缀归并：C2 的每段单独一行太多，合成一行并注明段数
    # P47：其它支路的步骤前缀不是 C1–C4（talk 是 T1–T6、reverse 是 R1–R3），
    # 以前一律套 cut 的桶，结果每一步都被丢掉、整条任务显示成「有 49s 对不上」——
    # 明明有账，却说没账，比不说更糟。所以桶按支路来：cut 用固定四桶，其余按步骤自己分组。
    lane = str(job.get("lane") or "cut")
    if lane not in ("cut", ""):
        rows.extend(_lane_step_rows(spans, lane))
        total = sum(r["sec"] for r in rows)
        residual = wall - total
        if residual > 1:
            rows.append({"key": "gap", "label": "未归类", "sec": residual,
                         "note": "步骤与步骤之间对不上的时间（秒级取整之外的启动/落库/等锁）"})
            total += residual
        for r in rows:
            r["share"] = int(round(100.0 * r["sec"] / wall)) if wall else 0
        return {"ok": True, "wall": wall, "sum": total, "residual": max(0, wall - total),
                "cut_sec": 0, "rows": rows, "lane": lane,
                "note": "步骤时间戳只到秒：每条 ±1s，总和与墙钟差 1–2s 属取整，不当开销看"}

    def bucket(name):
        for p, k in (("C1", "c1"), ("C2", "c2"), ("C3", "c3"), ("C4", "c4")):
            if name.startswith(p):
                return k
        return ""

    order = [("c1", "C1 校验剪辑单"), ("c2", "C2 切段"), ("c3", "C3 拼成片"), ("c4", "C4 素材包")]
    by = {}
    for name, a, b, stt in spans:
        k = bucket(name)
        if not k:
            continue
        child = (k == "c2" and "·" in name)
        by.setdefault(k, {"sec": 0.0, "kids": 0.0, "nkid": 0, "n": 0, "states": [], "iv": []})
        by[k]["states"].append(stt)
        if child:
            # 段步骤的时间是"真跑 ffmpeg"的那几段；组步骤会把整步（含写 plan.json）也算进去，
            # 两者相加会把同一段时间算两遍，所以有子步骤时只认子步骤。
            # P41 起段可能并发：重叠部分只算一次，所以按区间并集算，不按相加算。
            by[k]["kids"] += (b - a)
            by[k]["iv"].append((a, b))
            by[k]["nkid"] += 1
        else:
            by[k]["sec"] += (b - a)
    for k, d in by.items():
        if d["nkid"]:
            d["sec"] = _union_sec(d["iv"])
            d["n"] = d["nkid"]
            d["para"] = _max_overlap(d["iv"])
    for k, label in order:
        d = by.get(k)
        if not d:
            continue
        sec = int(round(d["sec"]))
        note = ""
        if k == "c2" and d["n"]:
            note = "%d 段逐段重编码（ffmpeg 退 0 之后再 probe 一次）" % d["n"]
            if d.get("para", 1) > 1:
                note = ("%d 段重编码，%d 路并发（并集 %.1fs，相加要 %.1fs）；"
                        "ffmpeg 退 0 之后再 probe 一次"
                        % (d["n"], d["para"], d["sec"], d["kids"]))
        elif k == "c1":
            note = "探源片 + 解析剪辑单 + 记源目录指纹"
        elif k == "c3":
            note = "concat 解复用播封 + 拼完 probe 总时长"
        elif k == "c4":
            note = "bundle/ 复制 + sha256 + 源目录零写入复核"
        bad = [x for x in d["states"] if x in ("fail", "error", "timeout")]
        if bad:
            note = ("失败在这条：" + (note or "")) if note else "失败在这条"
        if sec == 0 and not note:
            continue
        rows.append({"key": k, "label": label, "sec": sec, "note": note})

    tail = int(round(t1 - last_end))
    if tail > 0:
        rows.append({"key": "tail", "label": "收尾", "sec": tail,
                     "note": "最后一条步骤到任务结束：跑交付自检、写库、发通知"})

    total = sum(r["sec"] for r in rows)
    residual = wall - total
    if residual > 1:
        rows.append({"key": "gap", "label": "未归类", "sec": residual,
                     "note": "步骤与步骤之间对不上的时间（秒级取整之外的启动/落库/等锁）；"
                             "P38 之前只能把它糊进墙钟，这里单列出来"})
        total += residual

    # 切片那几段占多少：既给页面画条，也给"这条任务是不是被别的东西拖慢了"一个数
    cut_sec = sum(r["sec"] for r in rows if r["key"] in ("c2", "c3"))
    for r in rows:
        r["share"] = int(round(100.0 * r["sec"] / wall)) if wall else 0
    return {"ok": True, "wall": wall, "sum": total, "residual": max(0, wall - total),
            "cut_sec": cut_sec,
            "rows": rows,
            "note": "步骤时间戳只到秒：每条 ±1s，总和与墙钟差 1–2s 属取整，不当开销看"}


def _warm_snapshot_of(job, srec=None):
    """P49：这条任务提交那一刻的预热快照（随 `.submit.json` 落盘）。老任务没有 → {}。"""
    try:
        _w = (srec if isinstance(srec, dict) else (_submit_record(job) or {})).get("warm")
        return dict(_w) if isinstance(_w, dict) and _w.get("state") else {}
    except Exception:
        return {}


def _warm_info(job, tl=None):
    """P49：把「这段为什么是 1ms / 为什么还是 941ms」写进时间账。

    为什么要落到页面上：P48 之后 talk 的语音探测从 941ms 变成 1ms，但页面上只看到
    一个"1ms"，看的人没法判断是自己运气好、还是缓存命中了、还是这功能没在跑。
    答案本来就有（`.submit.json` 里的 warm 快照 + 启动预热日志），不摆在证据旁边
    就等于没有。

    只对 talk 说话：cut / reverse 的 `t_voice` 钉在 `t_lane` 上，语音探测如实是 0ms，
    在那两张页面上贴一句"已预热"纯属噪声。
    """
    lane = str((job or {}).get("lane") or "")
    if lane != "talk":
        return {}
    # 这条任务提交那一刻的语音探测实测。直接读 .submit.json 的 segments，不从 timeline
    # 的行里翻——talk 的「启动到 C1」那行只在这条任务有步骤时刻时才出现，从行里拿会
    # 让脚注在没有 boot 行时静默消失（正是那种"看起来正常、其实没证据"的毛病）。
    srec = _submit_record(job) or {}
    vms = None
    for s in srec.get("segments") or []:
        if str(s.get("key") or s.get("label") or "") == "语音探测":
            vms = s.get("ms")
            break
    if vms is None and isinstance(srec.get("ms"), dict):
        vms = srec["ms"].get("语音探测")       # 更老的记录只有 ms 字典
    if vms is None:
        return {}
    vms = float(vms)
    snap = _warm_snapshot_of(job, srec)
    src = "job"
    if not snap:
        # 老任务（P48 之前落的 .submit.json）没有这份快照：退回当前进程的状态，
        # 但必须说清这是推断——服务重启过的话，它跟这条任务没关系。
        try:
            from lanes import boot as _bootmod
            snap = _bootmod.warm_snapshot()
        except Exception:
            snap = {}
        src = "live"
    if not snap:
        return {}
    try:
        import submit_timing as _stm
        f = _stm._sec
    except Exception:
        f = lambda v: "%dms" % int(round(float(v or 0)))

    state = str(snap.get("state") or "")
    wms = snap.get("voice_ms")
    at = str(snap.get("at") or "")
    if state == "done" and wms is not None:
        if vms < 30:
            note = "语音探测 %s：这次没现付——服务启动时已预热过一次同类探测（%s，%s）" % (
                f(vms), f(wms), at)
        else:
            note = ("语音探测 %s：这次仍然现付；本进程启动时预热过 %s（%s），"
                    "两次对不上，可能是换了解释器或跑到子进程里去了" % (f(vms), f(wms), at))
    elif state == "done":
        note = ("语音探测 %s：本进程启动时预热过（%s），但那次没包含语音这一段"
                "（P47 及以前的预热），所以这次仍是冷的" % (f(vms), f(snap.get("ms") or 0)))
    elif state in ("running", "idle", ""):
        note = "语音探测 %s：这个进程没预热语音（还没跑或预热未开），所以是冷探测" % f(vms)
    elif state == "fail":
        note = "语音探测 %s：预热失败了（%s），所以这次仍是冷探测" % (
            f(vms), str(snap.get("err") or "")[:60] or "原因未记")
    else:
        note = "语音探测 %s" % f(vms)
    if src == "live":
        note += "（这条任务没有预热快照，按当前进程的状态推断）"
    return {"state": state, "voice_ms": vms, "warm_ms": wms, "at": at,
            "src": src, "note": note}


def _fmt_ms(v):
    v = float(v or 0)
    return ("%.0fms" % v) if v < 1000 else ("%.1fs" % (v / 1000.0))


def _t4_note(job):
    """P51：T4 那一行的脚注——探针花了多少、子进程自己又付了多少。

    为什么值得单独一行字：T4 的 20 多秒里，有多少是"起个工具问一句能不能用"、
    多少是"子进程现付 import"、多少才是真渲染，以前一样都看不见。而且这条支路
    跑在**子进程**里，服务端启动预热付掉的那 700ms 在这儿一分钱都用不上——不写
    出来，下一个人还会以为预热把 T4 的账也一并付了。
    """
    try:
        p = Path(str(job.get("output_dir") or "")) / "frames" / "t4.json"
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return ""
    if not isinstance(d, dict) or not d:
        return ""
    if d.get("skipped"):
        return "沿用上次渲染（frames.json 比 shot_plan 新，没重渲）"
    parts = ["通道 %s" % (d.get("mode") or "?")]
    pm = d.get("probe_ms")
    if pm is None:
        parts.append("没探（通道是配置写死的）")
    elif d.get("probe_cached"):
        parts.append("探针 缓存命中（这一轮没再起 Chrome）")
    else:
        parts.append("探针 %s（起了一次 Chrome）" % _fmt_ms(pm))
    ch = d.get("child") or {}
    wall = d.get("wall_ms")
    if ch.get("import_ms") is not None:
        # 子进程的账分三段：自付导入 / 起浏览器 / 渲帧循环。以前三段糊成一句"子进程 Xs"，
        # 于是 253 帧的账看起来像 130ms 一帧，其实是把起 Chrome 的 7–8s 摊进去了。
        seg = "子进程 %s = 自付导入 %s" % (_fmt_ms(wall), _fmt_ms(ch.get("import_ms")))
        if ch.get("launch_ms") is not None:
            seg += " + 起浏览器 %s" % _fmt_ms(ch.get("launch_ms"))
        if ch.get("loop_ms") is not None:
            seg += " + 渲帧 %s" % _fmt_ms(ch.get("loop_ms"))
        elif ch.get("work_ms") is not None:
            seg += " + 干活 %s" % _fmt_ms(ch.get("work_ms"))
        parts.append(seg)
    elif wall:
        parts.append("整段 %s（子进程没交账）" % _fmt_ms(wall))
    # P52：每帧多少钱 + 静帧复用命中了多少（这两笔决定下一批还能怎么省）
    if ch.get("per_frame_ms") is not None:
        per = "每帧 %s" % _fmt_ms(ch.get("per_frame_ms"))
        if ch.get("reuse_on") is False:
            per += "（静帧复用关掉了）"
        elif ch.get("copied") is not None and ch.get("frames"):
            per += "（复制 %d/%d 帧）" % (int(ch.get("copied") or 0),
                                        int(ch.get("frames") or 0))
        parts.append(per)
    # P53：两笔单价。总数会被"渲了几帧"稀释（同样的 4s，52 次和 253 次差别很大），
    # 所以页面上直接写"一次截图多少毫秒、一帧指纹多少毫秒"。
    if ch.get("shot_per_ms") is not None and ch.get("rendered"):
        s1 = "截图 %s/次" % _fmt_ms(ch.get("shot_per_ms"))
        if ch.get("shot_cdp") is True:
            # 只有真走了 CDP 那条路才点名；默认走 playwright（实测两条差 0.3%，不值当）
            s1 += "（CDP optimizeForSpeed）"
        parts.append(s1)
    if ch.get("thumb_per_ms") is not None and ch.get("reuse_on"):
        s2 = "指纹 %s/帧" % _fmt_ms(ch.get("thumb_per_ms"))
        if ch.get("thumb_px"):
            s2 += "（%d 像素页内比）" % int(ch.get("thumb_px"))
        parts.append(s2)
    # P53：连复制上限。HUD（时间码 + 底部进度条）每帧都在变，指纹看不见它，
    # 所以复用必须限长——否则进度条会冻住一段再一次性跳过去。
    if ch.get("max_copy") is not None and ch.get("reuse_on"):
        mc = int(ch.get("max_copy") or 0)
        if mc > 0:
            parts.append("连复制上限 %d 帧（撞上限 %d 次）"
                         % (mc, int(ch.get("capped") or 0)))
        else:
            parts.append("连复制不限长")
    # P54：HUD 拆成两半的账——底部进度条搬给合成阶段画（画布里不画），画布里只剩按秒跳
    # 的时间码，所以整秒边界必须真渲一帧。这两句连在一起才说得清"为什么可以放开不限长"。
    if ch.get("hud_bar") is False:
        s3 = "底部进度条交给合成画"
        if ch.get("sec_forces") is not None:
            s3 += "（画布里只剩按秒跳的时间码，整秒边界强制真渲 %d 帧）" % int(ch.get("sec_forces") or 0)
        parts.append(s3)
    return " · ".join(parts)


def _t4_data(job):
    """P56：T4 那两个"画面病"的数，机器可读地挂在时间轴 t4 行上。

    为什么不塞进任务列表行：列表是 2 秒一刷的，为了两行字去每条 job 各读一个 t4.json
    就是 N 次磁盘 IO；而且"撞上限 6 次"离开"上限 6 帧/复用开着"这层上下文，在列表里
    只会被读成一条告警。所以这两个数留在详情（脚注 + 这里的结构化字段），列表保持干净。
    """
    try:
        p = Path(str(job.get("output_dir") or "")) / "frames" / "t4.json"
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}
    ch = (d or {}).get("child") or {}
    if not ch:
        return {}
    out = {}
    for k in ("max_copy", "capped", "sec_forces", "copied", "frames", "rendered"):
        if ch.get(k) is not None:
            out[k] = ch.get(k)
    if ch.get("hud_bar") is not None:
        out["hud_bar"] = ch.get("hud_bar")
    return out


def _timeline(job, tally=None):
    """详情接口统一入口：时间账 + 预热脚注 + T4 的探针/子进程账。"""
    tl = _cut_timeline(job, tally)
    try:
        wi = _warm_info(job, tl)
        if wi:
            tl["warm"] = wi
    except Exception:
        pass
    try:
        n = _t4_note(job)
        extra = _t4_data(job)
        if n or extra:
            for r in tl.get("rows") or []:
                if r.get("key") == "t4":
                    if n:
                        r["note"] = (r.get("note") + "；" + n) if r.get("note") else n
                    if extra:
                        r["data"] = extra
    except Exception:
        pass
    return tl


def _lane_step_rows(spans, lane):
    """talk / reverse 的步骤账：按步骤名前缀（T1/R1…）分组，一步一行。
    为什么现算而不写死一张表：这两条支路的步骤表还会长（P36 才把原语接进 talk），
    写死映射的结果就是新加的步骤默默掉进「未归类」——那正是这里要修的病。
    """
    by = {}
    order = []
    for name, a, b, stt in spans:
        key = (name.split()[0] if name.split() else name) or "step"
        order.append(key)
        d = by.setdefault(key, {"label": name, "iv": [], "states": [], "n": 0})
        d["iv"].append((a, b))
        d["states"].append(stt)
        d["n"] += 1
        if len(name) > len(d["label"]):
            d["label"] = name
    rows = []
    for key in order:
        if key not in by:
            continue
        d = by.pop(key)
        sec = int(round(_union_sec(d["iv"])))     # 同一段并发跑时不重复计
        note = ""
        bad = [x for x in d["states"] if x in ("fail", "error", "timeout")]
        if bad:
            note = "失败在这条"
        rows.append({"key": key.lower(), "label": d["label"], "sec": sec, "note": note,
                     "lane": lane})
    return rows


def _union_sec(intervals):
    """几段区间真正占了多少秒（并集，重叠只算一次）。

    P41 起 C2 的段是并发跑的：4 段各 1.3s、总共只花了 1.6s，
    这时把它们直接相加会得到 5.2s —— 比墙钟还长，时间账立刻对不上。
    """
    iv = sorted((float(a), float(b)) for a, b in intervals or [] if b >= a)
    total, cur_a, cur_b = 0.0, None, None
    for a, b in iv:
        if cur_a is None:
            cur_a, cur_b = a, b
        elif a <= cur_b:
            cur_b = max(cur_b, b)
        else:
            total += cur_b - cur_a
            cur_a, cur_b = a, b
    if cur_a is not None:
        total += cur_b - cur_a
    return total


def _max_overlap(intervals):
    """同一时刻最多有几段在跑（判"到底几路并发"）。"""
    ev = []
    for a, b in intervals or []:
        ev.append((float(a), 1))
        ev.append((float(b), -1))
    ev.sort(key=lambda x: (x[0], x[1]))     # 同一时刻先收尾再起头：首尾相接不算重叠
    cur = best = 0
    for _t, d in ev:
        cur += d
        best = max(best, cur)
    return best


def _dedupe(items):
    """去重保序：同一条警告可能既是步骤 warn 又是自检 warn，页面上不该出现两遍。"""
    out, seen = [], set()
    for x in items or []:
        s = str(x).strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def _human_bytes(n):
    try:
        n = float(n or 0)
    except (TypeError, ValueError):
        return "?"
    if n >= 1048576:
        return "%.2f MB" % (n / 1048576)
    if n >= 1024:
        return "%.0f KB" % (n / 1024)
    return "%d B" % int(n)

def _talk_disk(out_dir, view, marks):
    """「目录里有什么」和「这次用了什么」并排（P21）。

    为什么还要这一块：`_reuse_summary` 只说"这次沿用了 5 步"，但沿用的是哪份文件、
    那份文件现在还在不在，得看一眼目录才敢信。两者并排之后，产物残缺会当场露出来
    （比如 frames 只剩 1 张、编排却说 2 镜；或者有图板没成片），不用等到质检报错。

    返回 {"items":[{"key","label","brief","state"}], "alerts":[{"level","text"}], "counts":{...}}
    state 三档：沿用 / 重算 / 缺 / —（这一步没记录状态）。
    """
    out = Path(out_dir)
    marks = marks or {}
    fin = view.get("final") or {}
    voice = view.get("voice") or {}
    plan = view.get("plan") or {}
    shots_n = len(view.get("shots") or [])
    sent_n = len(view.get("sentences") or [])
    nar_n = int((view.get("narration") or {}).get("count") or 0)

    # P168：六个目录各扫一次（out / frames / voice / final / frames\html / frames\clips），
    # 之后 8 个文件的 stat 与 4 个计数全从这份快照里读，不再逐个走盘。
    # P169：大目录的快照留 20 秒（只看计数，见 `_dir_index_cached` 的注释）；
    # 那 8 个关键文件仍旧逐个真 stat —— 文件被覆盖写时目录 mtime 不会变，
    # 拿旧快照报"成片 61.0MB"就是在撒谎。
    f_nar = _fs_stat(out / "narration.json")
    f_voice = _fs_stat(out / "voice.json")
    f_plan = _fs_stat(out / "shot_plan.json")
    f_frames = _fs_stat(out / "frames" / "frames.json")
    f_mp4 = _fs_stat(out / "final" / "E01.mp4")
    f_ass = _fs_stat(out / "final" / "E01.ass")
    f_rep = _fs_stat(out / "talk_report.json")
    m4a = _fs_stat(out / "voice" / "full.m4a")
    n_mp3 = _count_idx(_dir_index_cached(out / "voice"), "*.mp3")
    n_png = _count_idx(_dir_index_cached(out / "frames"), "s*.png")
    ix_html = _dir_index_cached(out / "frames" / "html")
    n_html = _count_idx(ix_html, "*.jpg") + _count_idx(ix_html, "*.png")
    n_clip = _count_idx(_dir_index_cached(out / "frames" / "clips"), "*.mp4")

    def state(key, exists):
        return _state_of(marks, key, exists)

    def miss(f):
        return "缺 %s" % f["name"] if not f["ok"] else ""

    items = []

    brief1 = ("%s · %s · %d 句" % (f_nar["name"], _bytes_text(f_nar["bytes"]), nar_n)) if f_nar["ok"] else miss(f_nar)
    items.append({"key": "t1", "label": "口播稿", "brief": brief1,
                  "state": state("t1", f_nar["ok"])})

    if f_voice["ok"]:
        bits = [f_voice["name"]]
        if n_mp3:
            bits.append("%d 段 mp3" % n_mp3)
        if m4a["ok"]:
            bits.append("%s %s" % (m4a["name"], _bytes_text(m4a["bytes"])))
        if voice.get("total_sec"):
            bits.append("%.1fs" % float(voice["total_sec"]))
        brief2 = " + ".join(bits[:2]) + (" · " + " · ".join(bits[2:]) if len(bits) > 2 else "")
    else:
        brief2 = miss(f_voice)
    items.append({"key": "t2", "label": "语音轨", "brief": brief2,
                  "state": state("t2", f_voice["ok"])})

    if f_plan["ok"]:
        brief3 = "%s · %d 镜" % (f_plan["name"], shots_n)
        if plan.get("min_shot") or plan.get("max_shot"):
            brief3 += " %.1f–%.1fs" % (float(plan.get("min_shot") or 0),
                                       float(plan.get("max_shot") or 0))
        if plan.get("ar"):
            brief3 += " · %s" % plan["ar"]
    else:
        brief3 = miss(f_plan)
    items.append({"key": "t3", "label": "图形编排", "brief": brief3,
                  "state": state("t3", f_plan["ok"])})

    if f_frames["ok"] or n_png or n_html:
        if n_html:
            brief4 = "frames.json + %d 帧（html 通道）" % n_html
        else:
            brief4 = "frames.json + %d 张图板" % n_png
        if n_clip:
            brief4 += " + %d 个片段" % n_clip
    else:
        brief4 = "缺 frames/frames.json（T4 没落下产物）"
    items.append({"key": "t4", "label": "图板", "brief": brief4,
                  "state": state("t4", f_frames["ok"])})

    if f_mp4["ok"]:
        # 大小优先用快照里记的（这一次的片子）；盘上那份可能已被后续运行覆盖，
        # 覆盖这件事单独在 alerts 里点名，不能在这里悄悄换成盘上那个数。
        brief5 = "%s · %s" % ("final/E01.mp4",
                              _bytes_text(fin.get("mp4_bytes") or f_mp4["bytes"]))
        if fin.get("duration"):
            brief5 += " · %.1fs" % float(fin["duration"])
        brief5 += " + E01.ass" if f_ass["ok"] else "（无字幕文件）"
    else:
        brief5 = "缺 final/E01.mp4（T5 没合成完）"
    items.append({"key": "t5", "label": "成片", "brief": brief5,
                  "state": state("t5", f_mp4["ok"])})

    ok_rep = view.get("checks", {}) or {}
    brief6 = "%s · %s" % (f_rep["name"], "通过" if ok_rep.get("ok") is True
                          else "未通过" if ok_rep.get("ok") is False else "无结论") if f_rep["ok"]         else "缺 talk_report.json（这样就没有质检结论）"
    items.append({"key": "t6", "label": "质检", "brief": brief6,
                  "state": state("t6", f_rep["ok"])})

    alerts = []
    if nar_n and sent_n and nar_n != sent_n:
        alerts.append({"level": "warn",
                       "text": "语音轨 %d 句 ≠ 口播稿 %d 句 —— 语音那份不是按现在这份稿子合成的" % (sent_n, nar_n)})
    if n_mp3 and sent_n and n_mp3 < sent_n:
        alerts.append({"level": "warn",
                       "text": "voice/ 只有 %d 段 mp3，语音轨有 %d 句（缺 %d 段）" % (n_mp3, sent_n, sent_n - n_mp3)})
    if n_png and shots_n and n_png != shots_n:
        alerts.append({"level": "bad",
                       "text": "图板 %d 张 ≠ 编排 %d 镜 —— 有图板没渲出来，成片会漏镜或拼旧图" % (n_png, shots_n)})
    if n_clip and n_png and n_clip != n_png:
        alerts.append({"level": "warn",
                       "text": "帧片段 %d 个 ≠ 图板 %d 张 —— 动效没给每镜都做" % (n_clip, n_png)})
    # 盘上这份 vs 这次记的：view.final 里没有 mp4_stale（那是接口响应层才拼的），
    # 所以在这一层自己算一次，否则这条最该报的告警永远不出现。
    _rec = int(fin.get("mp4_bytes") or 0)
    if f_mp4["ok"] and _rec and _rec != f_mp4["bytes"]:
        alerts.append({"level": "warn",
                       "text": "盘上成片 %s ≠ 这次记的 %s —— 已被后来的运行覆盖（播放器放的是盘上那份）"
                               % (_bytes_text(f_mp4["bytes"]), _bytes_text(_rec))})
    if (n_png or n_html) and not f_mp4["ok"]:
        alerts.append({"level": "bad", "text": "有图板但没有 final/E01.mp4 —— T5 没合成"})
    # 记录与盘上不一致：说沿用，但产物已经不在了（目录被清、被别的任务挪走都算）
    _notes = (view or {}).get("notes") or {}
    for it in items:
        if str(marks.get(it["key"]) or "").strip().lower() == "skip" and it["state"] == "缺":
            # P29：T2 没出声时，T3–T6 的 skip 是"中止没跑"，盘上当然没有产物。
            # 那不是"记录和事实对不上"，是同一件事说了两遍（上面已经有一条中止说明）。
            if T2_ABORT_NOTE in str(_notes.get(it["key"]) or ""):
                continue
            alerts.append({"level": "bad",
                           "text": "「%s」记的是沿用，盘上却没有对应产物 —— 记录和事实对不上，"
                                   "这条任务的这几步得重算" % it["label"]})
    if not f_nar["ok"] and (f_voice["ok"] or f_plan["ok"]):
        alerts.append({"level": "warn", "text": "没有 narration.json，但有下游产物 —— 稿子不是这条任务写的"})

    return {"items": items, "alerts": alerts,
            "counts": {"sentences": sent_n, "narration": nar_n, "boards": n_png,
                       "html_frames": n_html, "clips": n_clip, "mp3": n_mp3,
                       "shots": shots_n}}
