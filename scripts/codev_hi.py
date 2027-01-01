"""按镜 4K（P126）：只把"字多"的那几镜按 4K 真渲，其余帧从低清放大。

为什么要有这一档：整片 4K 实测是同一条片子的 2.53 倍（25 秒多等 2 分 44 秒，P125 实测），
而 4K 真正值钱的地方只有一处——**字**。一镜里如果只有一根条和两个数字，4K 与 1080
的差别在手机上看不出来；标题镜、引用镜、多行说明镜才是"字小、需要像素"的那几镜。
所以这一档的取舍是：字多的镜真渲 4K，其余帧 LANCZOS 放大到 4K 尺寸。

成片仍然是统一的 4K 画幅（编码器不接受混尺寸序列），差别只在"哪些像素是真渲的"。
这一点必须写进账里，不能让人以为整片都是 4K 原生——看画面分不出来，只能靠账。

调用关系（C4 里）：
    low = dict(edit, w=w//2, h=h//2)          # 1080 那一遍，整段渲
    promote(edit, hi, frames_lo, frames)      # 挑几镜补渲 4K，其余放大，落成统一 4K
"""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

# 自动挑镜时看哪些字段：这几个键装的是"要看/要读"的字，其余字段（timing/type/转场）
# 不参与权重。kpi 的 label、bars 的 title、quote 的 text 都算字。
TEXT_FIELDS = ("title", "label", "text", "sub", "cap", "note", "kpi", "unit", "items")
HI_AUTO = "auto"
HI_MAX = 4          # 自动挑最多几镜：再多，省下来的时间就被"4K 渲染"吃回去了
# 自动挑镜时"真渲帧数占全片"的上限。0.30 不是拍脑袋：混渲多出来的那份代价是
# "低清整段先渲一遍"，命中越少越划算；P126 实测 4 镜/450 帧（83%）反而比整片 4K 慢 51%，
# 1 镜/120 帧（22%）才真的省。页面上的耗时估算用的是同一个系数，两处必须一致。
HI_AUTO_SHARE = 0.30
# C4 里的退路：点名镜覆盖到全片这个比例以上，混渲注定更慢，直接整片 4K。
HI_GIVEUP_SHARE = 0.80


def _f(v, d=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def _n(v, d=0):
    try:
        return int(v)
    except (TypeError, ValueError):
        return d


def _text_of(shot):
    """这一镜里所有"字"的字符串拼起来（含 items 列表）。"""
    out = []
    for k in TEXT_FIELDS:
        v = (shot or {}).get(k)
        if v in (None, ""):
            continue
        if isinstance(v, (list, tuple)):
            for it in v:
                if isinstance(it, dict):
                    out.append(" ".join(str(x) for x in it.values() if isinstance(x, str)))
                else:
                    out.append(str(it))
        elif isinstance(v, dict):
            out.append(" ".join(str(x) for x in v.values() if isinstance(x, str)))
        else:
            out.append(str(v))
    return "".join(out)


def text_weight(shot):
    """字多的镜权重高。按字符数算，中文一个字就是一个"要看清的像素块"。"""
    return len(_text_of(shot))


def shot_span(edit, no):
    """第 no 镜（1 起）在整条时间轴上占的帧区间 [f0, f0+n)。

    用 shot 自己的 t0 与 dur：t0 是 C1 写表时算的绝对起点。t0 不在（老表）就按
    前面各镜时长累加推——不能因为一个字段缺就整段不认。
    """
    shots = edit.get("shots") or []
    if not (1 <= int(no or 0) <= len(shots)):
        return 0, 0
    fps = _n(edit.get("fps"), 30) or 30
    s = shots[int(no) - 1] or {}
    t0 = s.get("t0")
    if t0 in (None, ""):
        t0 = 0.0
        for prev in shots[: int(no) - 1]:
            t0 += _f((prev or {}).get("dur"), 0.0)
    dur = _f(s.get("dur"), 0.0)
    f0 = max(0, int(round(_f(t0) * fps)))
    n = max(1, int(round(dur * fps)))
    return f0, n


def pick_auto(edit, max_n=HI_MAX, share=HI_AUTO_SHARE):
    """自动挑：字多的镜优先，但**真渲的帧数不超过全片三成**。

    为什么要有帧预算：混渲的代价是"低清整段先渲一遍"，命中越多这份代价越白花。
    P126 第一轮 auto 按"字最多的前 4 镜"挑，在 18 秒 5 镜表上挑了 4 镜（450/540 帧），
    实测 300.0 秒，比整片 4K 的 198.7 秒还慢一半 —— 等于白算。加上帧预算后，
    同样这张表只挑 1 镜（120 帧 / 22%），才谈得上"省"。

    排序用"字密度"（字 ÷ 时长）：同样 20 个字，塞在 2 秒里比摊在 6 秒里更值得上 4K
    ——要看清的是那几秒里的字。字一样密就取帧少的（同样划算、更省时间）。
    """
    shots = edit.get("shots") or []
    fps = _n(edit.get("fps"), 30) or 30
    total = _f(edit.get("total_sec"), 0.0)
    frames_n = _n(edit.get("frames"), 0) or int(round(total * fps)) or 1
    budget = max(1, int(round(frames_n * float(share or 0.30))))
    rows = []
    for i, s in enumerate(shots):
        w = text_weight(s) + len(str((s or {}).get("rows") or "")) // 2
        if w <= 0:
            continue
        _f0, n = shot_span(edit, i + 1)
        dens = w / float(max(1, n))
        rows.append((dens, n, i + 1))
    if not rows:
        return []
    rows.sort(key=lambda r: (-r[0], r[1], r[2]))
    picked, used = [], 0
    cap = max(1, int(max_n))
    for _dens, n, no in rows:
        if len(picked) >= cap:
            break
        if picked and used + n > budget:
            continue
        picked.append(no)
        used += n
        if used >= budget:
            break
    return sorted(picked)


def clean_shots(edit, spec, max_n=HI_MAX):
    """把配置里的"哪几镜要 4K"收拾成镜号列表（1 起、去重、升序、不越界）。

    spec 认这几种写法：
        ""/"0"/"off"   → []（这一档不开）
        "auto"/"text"  → 自动挑字最多的几镜
        "2,5,7"        → 就这几镜
        "2-4"          → 区间
    认不出的写法按"自动"处理，并在账里写清楚——静默当成"没配"会让人以为设置没生效。
    """
    s = str(spec or "").strip().lower()
    shots = edit.get("shots") or []
    n = len(shots)
    if not s or s in ("0", "off", "no", "false", "none"):
        return []
    if not n:
        return []
    if s in (HI_AUTO, "text", "1"):
        return [x for x in pick_auto(edit, max_n) if 1 <= x <= n]
    out = []
    for part in s.replace("，", ",").split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part[1:]:
            a, _, b = part.partition("-")
            try:
                lo, hi = int(a), int(b)
            except ValueError:
                continue
            if lo > hi:
                lo, hi = hi, lo
            out += list(range(max(1, lo), min(n, hi) + 1))
        else:
            try:
                v = int(part)
            except ValueError:
                continue
            if 1 <= v <= n:
                out.append(v)
    out = sorted(set(out))
    if not out:
        return [x for x in pick_auto(edit, max_n) if 1 <= x <= n]
    return out[: max(1, int(max_n))]


def _upscale(src, dst, w, h, quality=92):
    """一帧放大。LANCZOS 是"锐但不假"的那一档：BICUBIC 更软，NEAREST 会有锯齿块。"""
    from PIL import Image
    im = Image.open(src)
    if im.size != (w, h):
        im = im.resize((w, h), Image.LANCZOS)
    if im.mode not in ("RGB", "L"):
        im = im.convert("RGB")
    if str(dst).lower().endswith((".jpg", ".jpeg")):
        im.save(dst, quality=quality, subsampling=0)
    else:
        im.save(dst)
    return im.size


def upsample_frames(src_dir, dst_dir, w, h, ext="jpg", n=None, skip_idx=None, quality=92,
                    workers=4, log=None):
    """把低清帧整段放大到目标尺寸。skip_idx 里的帧号不放大（那几帧会被 4K 真渲覆盖）。

    并行是有意义的：2160×3840 一帧 LANCZOS 约 60–90ms，750 帧串行就是 50–70 秒。
    4 路并行后实测压到十几秒，而这一步是纯 CPU、不抢渲染器的浏览器。
    """
    src_dir, dst_dir = Path(src_dir), Path(dst_dir)
    dst_dir.mkdir(parents=True, exist_ok=True)
    skip = set(int(x) for x in (skip_idx or ()))
    if n is None:
        n = len([p for p in src_dir.glob("*." + ext)])
    todo = [i for i in range(int(n)) if i not in skip]
    done = {"n": 0, "bytes": 0, "ms": 0}
    t0 = time.time()
    if not todo:
        return done
    if int(workers) <= 1:
        for i in todo:
            s = src_dir / ("%05d.%s" % (i, ext))
            if not s.is_file():
                continue
            _upscale(s, dst_dir / ("%05d.%s" % (i, ext)), w, h, quality)
            done["n"] += 1
    else:
        from concurrent.futures import ThreadPoolExecutor
        def _one(i):
            s = src_dir / ("%05d.%s" % (i, ext))
            if not s.is_file():
                return 0
            d = dst_dir / ("%05d.%s" % (i, ext))
            _upscale(s, d, w, h, quality)
            return d.stat().st_size if d.is_file() else 0
        with ThreadPoolExecutor(max_workers=int(workers)) as ex:
            for sz in ex.map(_one, todo):
                if sz:
                    done["n"] += 1
                    done["bytes"] += sz
    done["ms"] = int((time.time() - t0) * 1000)
    if log:
        log("  放大 %d 帧 → %dx%d：%.1fs" % (done["n"], w, h, done["ms"] / 1000.0))
    return done


def render_hi(edit, no, dst_dir, ext="jpg", reuse=True, max_copy=6, quality=92, log=None):
    """把第 no 镜单独按 edit 的尺寸（4K）渲一遍。

    做法：把表裁成"只有这一镜"的局部时间轴（total_sec = 这一镜的时长，shots = [这一镜]），
    再从整条时间轴上"这一段原来的起点"往下画（t_offset）——这样画面里的时间码、
    进度条、转场相位都还是整条的那一套，不会在这一镜里突然从 00:00 重数。
    """
    import codev_render
    shots = edit.get("shots") or []
    if not (1 <= int(no) <= len(shots)):
        return {"shot": no, "ok": False, "why": "没有这一镜"}
    fps = _n(edit.get("fps"), 30) or 30
    f0, want = shot_span(edit, no)
    dur = _f((shots[int(no) - 1] or {}).get("dur"), 0.0)
    if dur <= 0:
        return {"shot": no, "ok": False, "why": "这一镜没有时长"}
    local = dict(edit)
    local["shots"] = [shots[int(no) - 1]]
    local["total_sec"] = dur
    local["frames"] = want
    local["w"], local["h"] = int(edit["w"]), int(edit["h"])
    dst_dir = Path(dst_dir)
    dst_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    try:
        ext2, static, _log = codev_render.render(local, dst_dir, reuse=reuse,
                                                 max_copy=max_copy, ext=ext,
                                                 t_offset=(f0 / float(fps)))
    except Exception as e:                        # noqa: BLE001
        return {"shot": no, "ok": False, "why": str(e)[:160]}
    got = len([p for p in dst_dir.glob("*." + ext)])
    if log:
        log("  第 %d 镜 4K：%d 帧 / %.1fs" % (no, got, time.time() - t0))
    return {"shot": no, "ok": True, "f0": f0, "n": got, "want": want,
            "size": [int(edit["w"]), int(edit["h"])],
            "ms": int((time.time() - t0) * 1000),
            "rendered": (static or {}).get("rendered"),
            "copied": (static or {}).get("copied")}


# P128：合并一趟渲染时，允许"为了少起一次会话"多渲多少比例的帧。
# 为什么是 0.15：P127 实测同一张 40 秒 8 镜表，按镜 4K（两趟会话）比整片 4K 慢 8.3%，
# 慢的部分主要不是帧数，是"每趟都要重新起一个 node + Chrome、重新 layout 字体"。
# 把相邻镜并成一趟能吃掉这份固定开销；但并得太宽就等于整片真渲，白花。
# 0.15 的意思是"多渲的帧不超过这一趟跨度的 15%"——再多就不如分趟。
RUN_WASTE = 0.15


def plan_runs(edit, hi, waste=RUN_WASTE):
    """把要点 4K 的镜排成"几趟渲染"（P128）。

    一节一趟、每趟一次 `codev_render.render` = 一个 node 进程 = 一次 Chrome 启动。
    P127 的账把代价说清楚了：**真正吃时间的不是帧，是会话**——同一张 40 秒 8 镜表，
    两趟会话的按镜 4K（452.8 秒）比一趟会话的整片 4K（418.0 秒）还慢 8.3%。

    所以规则是"相邻或近邻的镜并成一趟，中间的镜跟着渲（浪费），只要浪费不超过
    这一趟跨度的 `waste`"。分开渲的镜之间隔得越远，并起来越不划算——那不是省，
    是把整段都渲成 4K。

    返回 `[{"shots":[镜号...], "f0":起始帧, "n":跨度帧数, "real":真点名的帧数,
    "waste":浪费比例}]`，镜号升序；单镜一趟时 `n == real`、`waste == 0`。
    """
    nos = sorted({int(x) for x in (hi or [])})
    if not nos:
        return []
    spans = {no: shot_span(edit, no) for no in nos}
    fps = _n(edit.get("fps"), 30) or 30
    runs, cur = [], None
    for no in nos:
        f0, n = spans[no]
        if n <= 0:
            continue
        if cur is None:
            cur = {"shots": [no], "f0": f0, "end": f0 + n, "real": n}
            continue
        new_end = max(int(cur["end"]), f0 + n)
        span = new_end - int(cur["f0"])
        real = int(cur["real"]) + n
        if (span - real) / float(max(1, span)) <= float(waste):
            cur["shots"].append(no)
            cur["end"] = new_end
            cur["real"] = real
        else:
            runs.append(cur)
            cur = {"shots": [no], "f0": f0, "end": f0 + n, "real": n}
    if cur is not None:
        runs.append(cur)
    out = []
    for r in runs:
        span = int(r["end"]) - int(r["f0"])
        out.append({"shots": r["shots"], "f0": int(r["f0"]), "n": span,
                    "real": int(r["real"]),
                    "waste": round((span - int(r["real"])) / float(max(1, span)), 3),
                    "sec": round(span / float(fps), 3)})
    return out


def render_run(edit, nos, dst_dir, ext="jpg", reuse=True, max_copy=6, quality=92, log=None):
    """把一串（连续的）镜按一整段渲一遍（P128）——一趟会话渲多镜。

    和 `render_hi` 的区别只在裁表的方式：这里裁的是 `[最小镜, 最大镜]` 的**连续切片**，
    所以中间的镜也会被画出来（这正是"多渲的浪费"）；因为它拿的是原表的连续片段，
    跨镜转场（dissolve/wipe）在这里是真的转场，不是靠 t_offset 模拟的相位。
    """
    import codev_render
    shots = edit.get("shots") or []
    nos = sorted({int(x) for x in (nos or [])})
    if not nos or not (1 <= nos[0] <= len(shots)) or not (1 <= nos[-1] <= len(shots)):
        return {"ok": False, "why": "镜号越界", "shots": nos}
    fps = _n(edit.get("fps"), 30) or 30
    a, b = nos[0], nos[-1]
    f0, _n0 = shot_span(edit, a)
    _fb, nb = shot_span(edit, b)
    span = (_fb + nb) - f0        # 这一趟的跨度：第一镜起点到最后一镜终点
    dur = span / float(fps)
    if dur <= 0:
        return {"ok": False, "why": "这一段没有时长", "shots": nos}
    local = dict(edit)
    local["shots"] = [shots[i - 1] for i in range(a, b + 1)]
    local["total_sec"] = dur
    local["frames"] = span
    local["w"], local["h"] = int(edit["w"]), int(edit["h"])
    dst_dir = Path(dst_dir)
    dst_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    try:
        ext2, static, _log = codev_render.render(local, dst_dir, reuse=reuse,
                                                 max_copy=max_copy, ext=ext,
                                                 t_offset=(f0 / float(fps)))
    except Exception as e:                        # noqa: BLE001
        return {"ok": False, "why": str(e)[:160], "shots": nos}
    got = 0
    for k in range(span):
        if (dst_dir / ("%05d.%s" % (k, ext))).is_file():
            got += 1
    if log:
        log("  4K 一趟 %s：%d 帧 / %.1fs" % ("、".join("第%d镜" % x for x in nos), got,
                                            time.time() - t0))
    return {"ok": True, "shots": nos, "f0": f0, "n": got, "span": span,
            "dur": round(dur, 3), "size": [int(edit["w"]), int(edit["h"])],
            "ms": int((time.time() - t0) * 1000),
            "rendered": (static or {}).get("rendered"),
            "copied": (static or {}).get("copied")}


def promote(edit, hi, lo_dir, dst_dir, ext="jpg", reuse=True, max_copy=6, quality=92,
            workers=4, log=None):
    """把低清整片 + 几镜 4K 合成一条统一 4K 的帧序列。

    返回账（要能回答三个问题：哪几镜是真 4K、其余放大了多少帧、一共花了多久）：
        {ok, w, h, frames, hi:[{shot,...}], hi_frames, up_frames, ms, why}
    """
    lo_dir, dst_dir = Path(lo_dir), Path(dst_dir)
    W, H = int(edit["w"]), int(edit["h"])
    fps = _n(edit.get("fps"), 30) or 30
    total = _f(edit.get("total_sec"), 0.0)
    frames_n = _n(edit.get("frames"), 0) or int(round(total * fps))
    hi = [int(x) for x in (hi or [])]
    t0 = time.time()
    dst_dir.mkdir(parents=True, exist_ok=True)
    # 1) 真 4K 的镜：按"趟"渲（P128）。能合就合——一次会话渲相邻几镜，
    # 中间那几镜跟着渲是浪费，但只要浪费不超过这一趟跨度的 15%，就比再起一次会话划算。
    runs = plan_runs(edit, hi)
    logs, hi_idx, hi_frames = [], set(), 0
    for ri, run in enumerate(runs):
        d = dst_dir.parent / "_hi" / ("r%02d" % (ri + 1))
        if d.is_dir():
            shutil.rmtree(d, ignore_errors=True)
        one = render_run(edit, run.get("shots"), d, ext=ext, reuse=reuse, max_copy=max_copy,
                         quality=quality, log=log)
        one["waste"] = run.get("waste")
        one["shots"] = run.get("shots")
        logs.append(one)
        if not one.get("ok"):
            continue
        f0 = int(one.get("f0") or 0)
        for k in range(int(one.get("span") or 0)):
            s = d / ("%05d.%s" % (k, ext))
            if not s.is_file():
                continue
            # 只拷"点名的那几镜"的帧；中间镜渲出来是为了省会话，不进成片。
            idx = f0 + k
            hit = False
            for no in (run.get("shots") or []):
                a, nn = shot_span(edit, no)
                if a <= idx < a + nn:
                    hit = True
                    break
            if not hit:
                continue
            shutil.copyfile(s, dst_dir / ("%05d.%s" % (idx, ext)))
            hi_idx.add(idx)
            hi_frames += 1
    # 会话数：趟数就是 node/Chrome 起了几次。P127 的亏就亏在这个数上（两趟 = 多花 8.3%）。
    sess = len(runs)
    waste_frames = int(sum(int(r.get("n") or 0) - int(r.get("real") or 0) for r in runs))
    # 2) 其余帧：低清放大
    up = upsample_frames(lo_dir, dst_dir, W, H, ext=ext, n=frames_n,
                         skip_idx=hi_idx, quality=quality, workers=workers, log=log)
    # 3) 少帧兜底：低清里有、4K 没覆盖的洞，用低清放大补上（宁可有，不可缺）
    miss = []
    for i in range(frames_n):
        if (dst_dir / ("%05d.%s" % (i, ext))).is_file():
            continue
        s = lo_dir / ("%05d.%s" % (i, ext))
        if s.is_file():
            _upscale(s, dst_dir / ("%05d.%s" % (i, ext)), W, H, quality)
            up["n"] += 1
        else:
            miss.append(i)
    doc = {"ok": bool(hi_frames), "w": W, "h": H, "frames": frames_n,
           "hi": logs, "hi_frames": hi_frames, "up_frames": up.get("n"),
           "up_ms": up.get("ms"), "miss": miss[:12], "miss_n": len(miss),
           "ms": int((time.time() - t0) * 1000),
           # P128：会话数与浪费帧。这两个数就是"为什么按镜 4K 不比整片 4K 快"的答案——
           # 帧数差、体积差都能解释，会话数不行，它只会随着"趟"变多。
           "runs": [{"shots": r.get("shots"), "n": r.get("n"), "real": r.get("real"),
                     "waste": r.get("waste")} for r in runs],
           "sessions": sess, "waste_frames": waste_frames,
           "why": ("字多的 %d 镜按 %dx%d 真渲（%d 趟会话，多渲 %d 帧），其余 %d 帧从低清放大到同一画幅"
                   % (len(hi), W, H, sess, waste_frames, up.get("n") or 0))}
    return doc


def write_note(out_dir, doc):
    """账落盘（C4 之后谁翻这个目录都能看到"哪几镜是真 4K"）。"""
    p = Path(out_dir) / "frames" / "hi.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def read_note(out_dir):
    try:
        return json.loads((Path(out_dir) / "frames" / "hi.json").read_text(encoding="utf-8"))
    except Exception:                             # noqa: BLE001
        return {}
