"""handlers_lanes/summaries.py — 口播 / 成片 / 拆片的明细摘要组装（P191 从 handlers_lanes.py 拆出）。

来源：webapp/handlers_lanes.py 原 L3177–L3841，逐字搬运。唯一改动是把 server 侧的裸名
（jobs / jobs_lock / PROJECT_ROOT / load_config / _json_safe / publish / _jr / _detaicache）
写成 `_deps.xxx`——测试打桩只有 deps 一处落点，拆包不会出现「各持一份副本」。
`tests/_src.py` 的 src_norm() 会把 `_deps.` 前缀剥掉再比，所以按原字面写的静态断言照旧成立。

⚠ 禁止重跑 .tmp/p191_split3.py：一次性迁移脚本，读切前快照；重跑会覆盖此后新增的业务。
"""

from pathlib import Path
import json
import time
from .detail import _out_url, _read_json, _thumb_url


def _script_head_of(out_dir):
    """口播稿副本的头 46 字（列表卡片那一行）。抽成模块级函数：并行跑摘要时
    不需要 handler 实例，也就能和摘要一起丢进同一个线程池。"""
    if out_dir is None:
        return ""
    try:
        txt = (out_dir / "input.txt").read_text(encoding="utf-8")
    except Exception:
        return ""
    line = " ".join(txt.split())
    return line[:46]


def _codev_voice_rows(out_dir):
    """这一片每镜的"念法"三态表（P120），给页面就地改旁白文本用。

    为什么不直接用 voice.json 的 lines：被覆盖成空串的镜在 lines 里**根本不出现**
    （那一镜不念），页面就看不到它，人也没法把那一镜改回自动。所以这里以 edit.json
    的镜表为准逐镜列，state 只有三种：
      auto —— 没覆盖，念的是自动抽出来的话；
      set  —— 覆盖过，念的是人写的话（auto 里留一份原来的，能"改回自动"）；
      off  —— 覆盖成空串，这一镜不念。
    只有"自动抽出来也没有字"的镜不列（那种镜本就没得念）。
    """
    try:
        import codev_voice as _cv
    except Exception:
        return []
    try:
        ed = json.loads((Path(out_dir) / "edit.json").read_text(encoding="utf-8"))
    except Exception:
        return []
    over = _cv.read_text_overrides(Path(out_dir) / "audio")
    auto = {r["i"]: r["text"] for r in _cv.lines_for(ed, overrides={})}
    rows = []
    for i in range(len(ed.get("shots") or [])):
        k = str(i)
        a = auto.get(i) or ""
        if k in over:
            rows.append({"i": i, "auto": a, "text": over[k],
                         "state": "off" if not over[k] else "set"})
        elif a:
            rows.append({"i": i, "auto": a, "text": a, "state": "auto"})
    return rows


def _nosplit_words(out_dir):
    """读一片本地的补词黑名单，返回 (词表, 文件路径)。

    P118：本片「不收」与「从别的片抄过来」两处都要读同一份文件，抄错了口径就会
    出现"页面显示 3 个、盘上 5 个"那种对不上。读坏了当空表，不抛——名单丢了只是
    下次渲的时候又把词补回来，比整条接口 500 好。
    """
    p = Path(out_dir) / "nosplit_block.json"
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return [], p
    if isinstance(doc, dict) and isinstance(doc.get("words"), list):
        ws = doc["words"]
    elif isinstance(doc, list):
        ws = doc
    else:
        return [], p
    return [str(w) for w in ws if str(w or "").strip()], p


def _nosplit_src(out_dir):
    """P119：名单里每个词是哪来的——手点的 / 从哪一片抄的 / 不知道。

    以前名单只有一串词，抄过来以后"哪几个是我的、哪几个是别人的"就丢了。
    一次抄错、或者想撤掉别人那批，只能全删重来。来源单独存一张表，读不到就当空，
    旧文件（只有 words）不受影响：页面照常列词，只是标记为"来源不明"。
    """
    try:
        doc = json.loads((Path(out_dir) / "nosplit_block.json").read_text(encoding="utf-8"))
    except Exception:
        return {}
    src = doc.get("src") if isinstance(doc, dict) else None
    if not isinstance(src, dict):
        return {}
    return {str(k): str(v) for k, v in src.items() if str(k or "").strip()}


def _nosplit_sources(words, src, at=""):
    """P121：把名单按来源聚成一张表。

    以前页面只写一句"已不收 3 个（手点 1 · 抄自 d76d46c5 2）"，能看不能动——
    想撤掉两批来源时，得一来源点一次，点完还要自己数剩几个。这里给出结构化的一行行
    （来源 / 类别 / 词数 / 词 / 整份表的时间），页面才能做成一张能多选的表。

    `at` 是**整份文件**的写入时间，不是每个来源的时间：文件只记一个时间戳，
    按来源造一个时间出来就是编数据。字段名叫 at_file 就是为了让人看得见这件事。
    """
    g = {}
    for w in (words or []):
        g.setdefault(src.get(w) or "unknown", []).append(w)
    out = []
    for s, ws in g.items():
        kind = "hand" if s == "hand" else ("copy" if s.startswith("copy:") else "unknown")
        out.append({"src": s, "kind": kind,
                    "from_job": s.replace("copy:", "") if kind == "copy" else "",
                    "n": len(ws), "words": ws, "at_file": at or ""})
    out.sort(key=lambda x: (0 if x["kind"] == "hand" else 1, -x["n"], x["src"]))
    return out


def _talk_summary(out_dir):
    """列表用的轻摘要：只读 talk_report.json + voice.json 的存在性，不扫目录。"""
    if out_dir is None or not out_dir.is_dir():
        return {}
    rep = _read_json(out_dir / "talk_report.json", {}) or {}
    voice = _read_json(out_dir / "voice.json", {}) or {}
    plan = _read_json(out_dir / "shot_plan.json", {}) or {}
    # P73：渲染账（frames/t4.json）里两个"撞上限"的数，列表行要用它自证画面质量。
    # 只读一个小 json，不扫目录 —— 列表本来就在读 talk_report，这一份的代价可以接受。
    t4 = (_read_json(out_dir / "frames" / "t4.json", {}) or {}).get("child") or {}
    # P86：插画那张账。T4 的 timing.json 里只有 html 通道会写 art 块，pil 通道写在
    # frames.json —— 两边都认，才能做到"列表行上看得见这一片到底有没有插画"。
    _art = t4.get("art") if isinstance(t4.get("art"), dict) else {}
    art_n = int(t4.get("art_n") or 0)
    art_scrim = _art.get("scrim")
    art_auto = _art.get("auto")
    # T4 只写"每镜压暗清单"、不写单值；列表行要的是"这一片大概压到多暗"，取中位数。
    # 漏这一步的表现很难看：行上写着"插画 2 镜"、后面压暗却是个破折号（P86 真机撞到）。
    if art_scrim is None:
        _ss = [s for s in (t4.get("art_scrims") or []) if isinstance(s, (int, float))]
        if _ss:
            art_scrim = sorted(_ss)[len(_ss) // 2]
    # P87：降级镜数（压到最暗仍不够 → 纯色底）。0 与"没查"要分开，
    # 所以这里保留 None 的可能：t4 与 frames.json 都没有这个字段时就是 None。
    art_fb = t4.get("art_fallback_n")
    # P110：张数上限（0 = 不限）。t4 与 frames.json 两边都认，和上面几个字段同一套写法。
    art_max = int(t4.get("art_max") or 0)
    # P126：frames.json 只读一次。这份账在"插画那几行"和"氛围层兜底"两处都要用，
    # 以前是各读一遍——226 条口播就是多开 226 个文件句柄、多解析一遍同样的字节，
    # 而列表首屏本来就卡在这里。
    _fm = None
    if not art_n or art_scrim is None or art_auto is None or art_fb is None or not art_max:
        _fm = _read_json(out_dir / "frames" / "frames.json", {}) or {}
        fm = _fm
        # P172：`frames.json` 不是只有口播那一种形状——代码视频与拆片的这份文件里
        # `frames` 是个**数字**（镜数），直接迭代就 500："'int' object is not iterable"。
        # 症状很难看：点开一条代码视频任务的明细，整块写着"读不到明细"。
        # 这里只认列表，别的形状一律当作"没有逐帧表"。
        _frs = fm.get("frames")
        art_n = art_n or int(fm.get("art_n") or 0) or sum(
            1 for e in (_frs if isinstance(_frs, list) else [])
            if isinstance(e, dict) and e.get("art"))
        _fa = fm.get("art") if isinstance(fm.get("art"), dict) else {}
        art_scrim = _fa.get("scrim") if art_scrim is None else art_scrim
        art_auto = _fa.get("auto") if art_auto is None else art_auto
        art_fb = _fa.get("fallback_n") if art_fb is None else art_fb
        art_max = art_max or int(fm.get("art_max") or _fa.get("max") or 0)
    # P111：「花了多少」。一张插画 = 一次出图，所以"配了几张图"就是这个片子的出图次数。
    # 光报"插画 6 镜"看不出是想要 6 张、还是想要 12 张被上限砍到 6——把想要的张数
    # 和砍掉的张数一起读出来，账才解释得清。plan 是 T1 落的，老 run 没有这两个键。
    art_want = 0
    art_cut = 0
    try:
        _vp = _read_json(out_dir / "visual_plan.json", {}) or {}
        art_want = int(_vp.get("n_want") or 0)
        art_cut = int(_vp.get("n_cut") or 0)
        if not art_max:
            art_max = int(_vp.get("max_n") or 0)
    except Exception:
        art_want = art_cut = 0
    info = rep.get("info") or {}
    # P88：氛围层的账。t4.child 与 frames.json 两边都可能写（html 走前者、pil 走后者），
    # 与插画那几行同一个"两处都认"的写法：只认一边，列表上就会出现"这一片明明开了
    # 氛围底、行上却什么都不说"。
    scene = t4.get("scene") if isinstance(t4.get("scene"), dict) else None
    if scene is None:
        # 复用上面那份 frames.json（没读过才读，P126）
        if _fm is None:
            _fm = _read_json(out_dir / "frames" / "frames.json", {}) or {}
        scene = _fm.get("scene")
    if not isinstance(scene, dict):
        scene = None
    final_mp4 = out_dir / "final" / "E01.mp4"
    poster = out_dir / "frames" / "s0001.png"
    _ret = {
        "ok": rep.get("ok"),
        "problems": rep.get("problems") or [],
        "sentences": info.get("sentences") or len(voice.get("sentences") or []),
        "shots": info.get("shots") or len(plan.get("shots") or []),
        "total_sec": info.get("total_sec") or voice.get("total_sec") or 0,
        "engine": info.get("engine") or voice.get("engine") or "",
        "voice": voice.get("voice") or "",
        "rate": voice.get("rate") or "",
        "ar": plan.get("ar") or "",
        "style_set": plan.get("style_set") or "",
        "missing_cues": ((info.get("sub_coverage") or {}).get("missing_cues") or []),
        "final_url": _out_url(final_mp4) if final_mp4.is_file() else "",
        "final_bytes": final_mp4.stat().st_size if final_mp4.is_file() else 0,
        "poster_url": _out_url(poster) if poster.is_file() else "",
        "thumb_url": _thumb_url(poster) if poster.is_file() else "",
        # P73：静帧复用的两个"上限账"。capped = 撞到 max_copy 上限的次数（撞了就说明
        # 有一批本该复用的帧被迫真渲）；sec_forces = 整秒边界强制真渲的次数。
        # 两个数都是 0 才是"复用按预期工作"，列表行只在非 0 时显示。
        "capped": int(t4.get("capped") or 0),
        "sec_forces": int(t4.get("sec_forces") or 0),
        "reuse_on": bool(t4.get("reuse_on")) if t4 else None,
        "hud_bar": t4.get("hud_bar"),
        # P86：几镜带插画、压暗多少、自适应开没开。列表行只在 art_n>0 时显示；
        # 老 run 没有这两个字段就是 0/None，前端自然不画。
        "art_n": art_n,
        "art_max": art_max,
        # P111：想要几张、被上限砍掉几张。列表行要能说"配 6 张（想画 8、上限压掉 2）"，
        # 否则"6 张"到底是刚好够还是被砍过，读的人分不出。
        "art_want": art_want,
        "art_cut": art_cut,
        "art_scrim": (None if art_scrim is None else round(float(art_scrim), 2)),
        "art_auto": art_auto,
        # P87：降级镜数（压到最暗仍不够 → 纯色底）。列表行只在 >0 时补一句，
        # 详情页则在插画那一行后面加注——"配了图但没用上"必须能一眼看出来。
        "art_fb": (int(art_fb) if isinstance(art_fb, (int, float)) else None),
        # P88：氛围底（程序化光斑/颗粒/扫描线）。None = 老 run 没这个账，前端不画；
        # {"on": false} = 这次明关掉了。两件事在详情页里说法不一样。
        "scene": ({"on": bool(scene.get("on")),
                   "strength": scene.get("strength"),
                   "seed": scene.get("seed")} if scene else None),
    }
    # P160：成片体检（黑帧 / 静音 / 音画差 / 单镜长度）也上口播的列表行
    _media_into(_ret, out_dir)
    return _ret


def _fill_pick_meta(items, edit):
    """给每个比点补「第几镜 / 第几秒」（P113）。

    比点是帧号。帧号本身没有意义：`232` 要除以 fps 才知道是第 7.73 秒，
    再对着镜头表才知道是第 2 镜。这两个数 edit 里都有，不该让看页面的人自己算。

    镜头边界按 t1 排：t < t1 归这一镜；都越界（末帧恰好等于 total）归最后一镜。
    补不出来（没 edit、没 shots）就原样返回——不塞猜测值。
    """
    if not items:
        return []
    shots = (edit or {}).get("shots") or []
    try:
        fps = float((edit or {}).get("fps") or 30) or 30.0
    except (TypeError, ValueError):
        fps = 30.0
    if not shots:
        return list(items)
    bounds = []
    for i, s in enumerate(shots):
        try:
            bounds.append(float(s.get("t1") or 0))
        except (TypeError, ValueError):
            bounds.append(0.0)
    out = []
    for c in items:
        d = dict(c)
        try:
            idx = int(d.get("idx"))
            t = idx / fps
            shot = len(shots)
            for i, b in enumerate(bounds):
                if t < b - 1e-9:
                    shot = i + 1
                    break
            d["t"] = round(t, 2)
            d["shot"] = shot
        except (TypeError, ValueError):
            pass
        out.append(d)
    return out


def _media_into(out, out_dir):
    """P160：成片体检的结论上列表行。

    体检原来只写在详情里，于是「黑帧 1.2 秒 / 静音 3.6 秒 / 有一镜只有 1.4 秒」的片子
    和一条干净的片子在列表上长得一模一样——想发现它，只能一条条点开。
    这里只读 `final_checks.json`（体检那趟落的账），不重新探片：列表接口不可能
    为每一行都去解一遍 MP4。没这份账（老目录、还没出片、从没体检过）就整块不挂，
    不拿「没验过」冒充「验过了没问题」——那正是这类账最容易说谎的地方。
    """
    try:
        path = Path(out_dir) / "final_checks.json"
    except TypeError:
        return
    _fc = _read_json(path, {}) or {}
    if _fc.get("ok") is None:
        return
    out["media_ok"] = bool(_fc.get("ok"))
    _p = [str(x) for x in (_fc.get("problems") or [])]
    _w = [str(x) for x in (_fc.get("warnings") or [])]
    out["media_bad"] = ("；".join(_p[:2]) if _p else "")
    out["media_note"] = ("；".join(_p[:2]) if _p else
                         ("；".join(_w[:2]) if _w else "黑帧、静音、音画差、单镜长度都在门限里"))
    out["media_at"] = str(_fc.get("at") or "")
    # P161：账里记着"按哪一档量的"，列表也带出去——同一部片换档重检结论会变，
    # 不带档名的话两条结论摆一起就像自相矛盾。
    if _fc.get("profile"):
        out["media_prof"] = str(_fc.get("profile") or "")
    if _fc.get("cfg_bad"):
        out["media_cfg_bad"] = list(_fc.get("cfg_bad") or [])
    _hm = ((_fc.get("media") or {}).get("hum") or {})
    if _hm.get("hum"):
        out["media_hum"] = "过零率 %.3f" % float(_hm.get("zcr") or 0.0)
    _sh = ((_fc.get("media") or {}).get("shots") or {})
    if _sh.get("too_short"):
        out["media_short"] = len(_sh.get("too_short") or [])
        out["media_short_min"] = float(_sh.get("min_sec") or 0)


def _codev_summary(out_dir):
    """列表用的代码视频摘要（P89）。只读两个小 JSON，不扫目录。

    `rendered/copied` 是 C4 的账：codev 每一镜都在动，复用率天然比口播低，
    把它摆在行上不是为了好看，是为了下一次调 `codev_max_copy` 时有数可依。
    """
    if out_dir is None or not out_dir.is_dir():
        return {}
    edit = _read_json(out_dir / "edit.json", {}) or {}
    fm = _read_json(out_dir / "frames" / "frames.json", {}) or {}
    cj = _read_json(out_dir / "contact.json", {}) or {}
    mj = _read_json(out_dir / "audio" / "music.json", {}) or {}
    st = ((fm.get("codev") or {}).get("static") or {})
    frames = fm.get("frames")
    copied = st.get("copied")
    # P91：试片是另一份产物（final/preview.mp4），行上得能分清
    # "这条 3 秒"是整段只有 3 秒，还是"25 秒里先渲了 3 秒"。
    pv = edit.get("preview_sec")
    has_prev = (out_dir / "final" / "preview.mp4").is_file()
    out = {
        "title": edit.get("title") or "",
        "shots": len(edit.get("shots") or []),
        "total_sec": edit.get("total_sec"),
        "fps": edit.get("fps"),
        "style": edit.get("style"),
        "ar": edit.get("ar"),
        "frames": frames,
        "rendered": st.get("rendered"),
        "copied": copied,
        "reuse_pct": (round(100.0 * (copied or 0) / max(1, frames or 1), 1)
                      if frames else None),
        "preview_sec": pv if pv else None,
        "preview_of": edit.get("preview_of"),
        "preview_mp4": ("preview.mp4" if has_prev else ""),
        # 列表缩略图：C4 会把第 0 帧拷成 poster.jpg。没有就留空，前端显示「无帧」。
        "poster_url": (_out_url(out_dir / "poster.jpg")
                       if (out_dir / "poster.jpg").is_file() else ""),
        "thumb_url": (_thumb_url(out_dir / "poster.jpg")
                      if (out_dir / "poster.jpg").is_file() else ""),
        # P90：行上要能看出"这条有没有配乐、接触表拼没拼成"。
        # 两个字符串都是给人看的短语，不是布尔——布尔在行上没法解释"为什么没有"。
        "music": ("%d 卡点" % (mj.get("hits") or 0)) if mj else "",
        "contact": ("%dx%d" % (cj.get("cols") or 0, cj.get("rows") or 0)) if cj else "",
        "contact_url": (_out_url(out_dir / "contact.jpg")
                        if (out_dir / "contact.jpg").is_file() else ""),
        "codev": True,
    }
    # P109：覆盖/继承两个数进列表行。详情算累计账时要扫 40 份归档账，列表不能那样算，
    # 所以详情那次顺手落了 `cover.json`（span / rendered_span / copied_span）；这里只读它。
    # 文件不在（还没出片、或老目录）就不挂——不拿"没算"伪装成"全覆盖"。
    _cv = _read_json(out_dir / "cover.json", None) or {}
    try:
        _span = int(_cv.get("span") or 0)
    except (TypeError, ValueError):
        _span = 0
    if _span > 0:
        out["cover"] = {"span": _span,
                        "rendered": int(_cv.get("rendered_span") or 0),
                        "copied": int(_cv.get("copied_span") or 0),
                        "rounds": int(_cv.get("rounds") or 0),
                        # P110：最后一趟真算的时刻，以及"最久没被重算"那一批的帧数。
                        "last_at": str(_cv.get("last_at") or ""),
                        "oldest_n": int(_cv.get("oldest_n") or 0),
                        "never": int(_cv.get("never") or 0)}
    # P113：进度条是不是真的在动。C6 出片后会把逐帧量条的结论写进 codev_report.json，
    # 这里只读那份结论——列表行不可能每条任务都去解一遍 MP4。
    # 没有这份文件（没出片、或老目录）就整块不挂：不拿"没验过"伪装成"验过了没问题"。
    _rj = _read_json(out_dir / "codev_report.json", {}) or {}
    _hud = ((_rj.get("metrics") or {}).get("hud") or {})
    if _hud.get("verdict"):
        out["hud"] = str(_hud.get("verdict"))
        out["hud_ok"] = (_hud.get("verdict") == "ok")
        _sd = _hud.get("step_px")
        _fp = _hud.get("frozen_pct")
        _fl = _hud.get("fill_pct")
        out["hud_note"] = ("台阶 %s px/帧 · 冻 %s%% · 填 %s%%"
                           % ("—" if _sd is None else ("%.2f" % _sd),
                              "—" if _fp is None else ("%.1f" % _fp),
                              "—" if _fl is None else ("%.1f" % _fl)))
        # P115：这把尺子是哪把，缩成一个圆点挂到行上。面积法实心、退回整数尺子空心。
        # 行上已经挤到「台阶 · 冻 · 填」，再塞一句"面积法"就没人看了；
        # 但"这次是细尺子还是粗尺子"直接决定那几个百分数可不可信，该留个记号。
        _pw = str(_hud.get("probe_widths") or "")
        if _pw:
            out["hud_ruler"] = _pw
            _sn = _hud.get("sub_note")
            if _sn:
                out["hud_ruler_note"] = str(_sn)
    # P125：音效也上列表行。行上「♪ 3 卡点」说的是配乐，音效一个数都没有——
    # 回看时"这版是数据套还是文字套"非得点进详情。只读 C6 落的那份账，不重算。
    _sx = _read_json(out_dir / "audio" / "sfx.json", {}) or {}
    _sx_n = len(_sx.get("events") or []) or int(_sx.get("n") or 0)
    if _sx_n:
        _kit_cn = {"pad": "中性", "data": "数据", "soft": "文字"}.get(str(_sx.get("kit") or ""), "")
        out["sfx"] = "%d 个%s" % (_sx_n, (" · %s套" % _kit_cn) if _kit_cn else "")
    # P113：响度也上列表行。行上已经有「♪ 3 卡点」（有没有配乐），
    # 但没有"响不响"——一条 −20 LUFS 的片子在列表上跟一条 −14 的长得一样。
    _loud = ((_rj.get("metrics") or {}).get("loud") or {})
    if _loud.get("lufs") is not None:
        _lv = str(_loud.get("verdict") or "")
        out["loud"] = "%s LUFS" % _loud.get("lufs")
        out["loud_ok"] = (_lv == "ok")
        out["loud_note"] = ("%s · 峰 %s dBTP"
                            % ({"ok": "区间内", "quiet": "偏轻", "loud": "偏响"}.get(_lv, _lv or "—"),
                               "—" if _loud.get("tp") is None else _loud.get("tp")))
    # P134：混音链自检没过 → 这条是"纯配乐出片"。P133 起 C6 会在进长编码前先空跑
    # 一遍混音滤镜图，不过就回落纯配乐（省的是一条"报错但看着像成品"的空音轨）。
    # 但那件事只写在 ctx.warnings 里——警告是按时间排的，跟哪条片不绑定；
    # 列表上看不出"这条掉旁白了"，于是"改完怎么没人说话"每次都要点进详情才知道。
    _inf = (_rj.get("info") or {})
    _mix = (_inf.get("mix") or {})
    if _mix.get("ok") is False:
        out["voiceless"] = str(_mix.get("msg") or "混音链自检没过")
        out["voiceless_kind"] = "mix"
    # P136：自检过了、旁白却没来（音色填错 / 引擎连不上 → 合成失败），也是纯配乐。
    # P134 只认 `ok=False`，于是这条路在列表上一点痕迹都没有：片子看着正常，
    # 只是没人说话——而"没人说话"正是这一类片子最该被一眼看见的事。
    # 两种原因分开记（`voiceless_kind`），页面上的措辞也不一样：一个是"链子不过"，
    # 一个是"旁白没合成出来"，人能据此知道该改音色还是该看混音。
    elif _mix.get("voice_lost"):
        out["voiceless"] = str(_mix.get("voice_lost"))
        out["voiceless_kind"] = "voice"
    # P127：表与片的时刻。行上原来只有「末次真算」——那是**帧**被算过的时刻，
    # 对不上"表有没有改过"。改完表没点开始渲，帧的账一点没变，人在列表上看不出来，
    # 于是以为自己看的就是新那一版。这里只比两个文件的 mtime，不扫录。
    try:
        _ed_p = out_dir / "edit.json"
        _ed_m = _ed_p.stat().st_mtime if _ed_p.is_file() else 0.0
    except OSError:
        _ed_m = 0.0
    _film_m, _film_n = 0.0, ""
    try:
        _fd = out_dir / "final"
        if _fd.is_dir():
            for _f in list(_fd.glob("*.mp4")) + list(_fd.glob("*/*.mp4")):
                try:
                    _m = _f.stat().st_mtime
                except OSError:
                    continue
                if _m > _film_m:
                    _film_m, _film_n = _m, _f.name
    except OSError:
        pass
    if _ed_m > 0:
        out["edit_at"] = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(_ed_m))
    if _film_m > 0:
        out["film_at"] = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(_film_m))
        out["film_name"] = _film_n
        # 两秒余量：同一批写入里先落表后落片是常态，不该被当成"改了没渲"
        out["edit_newer"] = bool(_ed_m > _film_m + 2.0)
    # P128：末次改动（改的是哪一镜、哪个字段、从什么改成什么）。
    # mtime 只能回答"改过没有"；而"改了什么"才是重渲前要确认的、事后要能回看的。
    try:
        _lg = json.loads((out_dir / "edit_log.json").read_text(encoding="utf-8"))
        _items = list(_lg.get("items") or [])
        if _items:
            _last = dict(_items[-1] or {})
            _fl = _last.get("fields") or {}
            _last["field_names"] = list(_fl.keys())[:6]
            _last["n"] = len(_items)
            out["edit_last"] = _last
    except Exception:
        pass
    # P133：这一版 vs 上一版的那个数也上列表行。
    # 原来只有点进详情才看得见「SSIM 0.9961」，而"改完这一镜要不要回退"往往是在
    # 列表上扫一遍就决定的。只读 C6 落的账，不现算；没数就不挂（不拿 1.0000 充）。
    _pv = ((_rj.get("metrics") or {}).get("prev") or {})
    if _pv.get("ssim") is not None:
        try:
            out["prev_ssim"] = round(float(_pv.get("ssim")), 4)
        except (TypeError, ValueError):
            pass
        if _pv.get("from_job"):
            out["prev_from"] = str(_pv.get("from_job"))
        _wt = _pv.get("worst") or {}
        if _wt.get("i"):
            out["prev_worst"] = int(_wt.get("i"))
            try:
                out["prev_worst_ssim"] = round(float(_wt.get("ssim")), 4)
            except (TypeError, ValueError):
                pass
        # P135：逐镜比用掉多少时间、几镜、有没有提前停手。行上不挂（已经挤），
        # 但摘要里带着——详情页那句"逐镜 3 镜共 1.2 秒"就是从这里读的。
        if _pv.get("by_shot_ms") is not None:
            out["prev_bs_ms"] = int(_pv.get("by_shot_ms") or 0)
            out["prev_bs_n"] = int(_pv.get("by_shot_n") or 0)
            out["prev_bs_all"] = int(_pv.get("by_shot_all") or 0)
            if _pv.get("by_shot_degraded"):
                out["prev_bs_why"] = str(_pv.get("by_shot_why") or "超预算提前停手")
    # P133：留档口径也上列表 —「这一版的对照片还在不在」取决于它是 off 还是 manual，
    # 行上不写的话，人翻 prev 目录看见空的会以为片子没出过。
    if _pv.get("keep_mode"):
        out["prev_keep"] = str(_pv.get("keep_mode"))
    # P134：口径说了"留 30 天"，但没人知道它占多少盘。一份 4K 整片 6 MB 级，
    # 两份就 12 MB——这个数必须在行上或详情里看得见，否则"要不要留"没法判断。
    _pd = _pv.get("dir") or {}
    try:
        if int(_pd.get("n") or 0) > 0:
            out["prev_bytes"] = int(_pd.get("bytes") or 0)
            out["prev_files"] = int(_pd.get("n") or 0)
            out["prev_cap"] = int(_pd.get("cap") or 0)
            # P135：钉住这一版的到期日一起上详情。没钉就整格不出现——
            # 页面上"没有这一格"比"钉到空字符串"好认。
            _pin = _pd.get("pin") or {}
            if _pin:
                out["prev_pin_until"] = str(_pin.get("until") or "")
                out["prev_pin_left"] = int(_pin.get("days_left") or 0)
                if _pin.get("expired"):
                    out["prev_pin_expired"] = True
    except (TypeError, ValueError):
        pass
    # P135：钉的状态现读 pin.json，不从出片那一刻的账里抄。
    # 账是"出片时"的快照，而钉是"此刻"的状态——人点了钉，页面刷新要立刻看见。
    try:
        from lanes import codev as _cvd
        _pin_now = _cvd.prev_pin_read(Path(out_dir) / "final")
        if _pin_now:
            out["prev_pin_until"] = str(_pin_now.get("until") or "")
            out["prev_pin_left"] = int(_pin_now.get("days_left") or 0)
            if _pin_now.get("expired"):
                out["prev_pin_expired"] = True
    except Exception:
        pass
    _media_into(out, out_dir)
    return {k: v for k, v in out.items() if v not in (None, "", [])}


def _proposal_verify(out_dir):
    """提案 vs 真跑（P31）。算不出来不能让详情页整页 500——提案只是"多一行"。"""
    try:
        from lanes import proposal as pz
        return pz.verify(out_dir)
    except Exception as e:
        return {"has": False, "text": "提案对比失败：%s" % e}


def _reverse_summary(out_dir):
    """列表用的拆片摘要：参考片名 / 镜数 / 均镜长 / 静音 / 语速 / 建议参数。"""
    if out_dir is None or not out_dir.is_dir():
        return {}
    base = _read_json(out_dir / "pace_baseline.json", {}) or {}
    probe = _read_json(out_dir / "probe.json", {}) or {}
    adv = base.get("advice") or {}
    media = probe.get("media") or {}
    sheet = out_dir / "probe" / "contact_sheet.jpg"
    src = str(base.get("src") or probe.get("src") or "")
    return {
        "src": src,
        "src_name": src.replace("\\", "/").rsplit("/", 1)[-1],
        "total_sec": base.get("total_sec") or media.get("total_sec") or 0,
        "shots": base.get("shots") or 0,
        "avg_shot_sec": base.get("avg_shot_sec") or 0,
        "shot_len_p10": base.get("shot_len_p10") or 0,
        "shot_len_p90": base.get("shot_len_p90") or 0,
        "silence_ratio": base.get("silence_ratio"),
        "speech_rate_cps": base.get("speech_rate_cps"),
        "min_shot": adv.get("min_shot"),
        "max_shot": adv.get("max_shot"),
        "talk_rate": adv.get("talk_rate") or "",
        "lufs_target": adv.get("lufs_target"),
        "hook_cuts_3s": adv.get("hook_cuts_3s"),
        "poster_url": _out_url(sheet) if sheet.is_file() else "",
        "thumb_url": _thumb_url(sheet) if sheet.is_file() else "",
        "ok": True if (out_dir / "probe.json").is_file()
        and (out_dir / "pace_baseline.json").is_file() else None,
    }


def _steps_brief(job, limit=12, chars=400):
    """详情页用的步骤摘要：只给名字/状态/起止/一行输出，别把整段日志塞进响应体。"""
    out = []
    for s in (job.get("steps") or [])[-limit:]:
        out.append({
            "name": s.get("name") or "",
            "status": s.get("status") or "",
            "started_at": s.get("started_at") or "",
            "finished_at": s.get("finished_at") or "",
            "stdout": str(s.get("stdout") or "")[:chars],
            "stderr": str(s.get("stderr") or "")[:chars],
        })
    return out


_STEP_LABELS = {
    "talk": [("t1", "口播稿"), ("t2", "语音轨"), ("t3", "图形编排"),
             ("t4", "图板"), ("t5", "成片"), ("t6", "质检")],
    "reverse": [("r1", "探测切片"), ("r2", "接触表"), ("r3", "节奏画像")],
}


T2_ABORT_NOTE = "T2 一句都没出声"


def _reuse_summary(marks, notes, lane):
    """这次跑"哪几步没算、直接沿用了上次的产物"（P20）。

    为什么要单给一份：P18/P19 之后任务能不能重算已经可控，但详情页里
    "沿用"这件事散在六行步骤状态里，人得逐行读 `skip` 才知道自己看到的数是不是新的。
    这里一次性摊成一句话，顺带给出"要重算点哪个按钮"的指路。

    返回 {"count", "skipped": [key], "labels": [...], "text", "total"}；
    total 是这个支路一共几步（口播 6、拆片 2），用来判断"全都沿用了"。
    """
    marks = marks or {}
    notes = notes or {}
    spec = _STEP_LABELS.get(str(lane or ""), [])
    if str(lane or "") == "reverse" and marks and "r3" not in marks and "r2" in marks:
        # P24 之前拆片只有两步，老的 r2 是「节奏画像」。按新标签念会指错步骤。
        spec = [("r1", "抽样分析"), ("r2", "节奏画像")]
    skipped, labels, items, aborted = [], [], [], []
    for key, label in spec:
        st = str(marks.get(key) or "").strip().lower()
        if st != "skip":
            continue
        note = str(notes.get(key) or "").strip()
        # P29：T2 没出声时 T3–T6 也是 skip，但那是"根本没跑"，不是"沿用上次的"。
        # 第一版把这两件事混成一句「本次沿用 4/6 步」，等于把中止说成省了算力。
        if T2_ABORT_NOTE in note:
            aborted.append({"key": key, "label": label, "note": note[:140]})
            continue
        skipped.append(key)
        labels.append(label)
        items.append({"key": key, "label": label, "note": note[:140]})
    total = len(spec)
    done = max(0, total - len(items) - len(aborted))
    if aborted:
        text = "本次 %d 步重算、%d 步因 T2 没出声中止（那不是沿用）" % (done, len(aborted))
    elif not items:
        text = ("本次 %d 步全部重算" % total) if total else ""
    else:
        text = "本次沿用 %d 步：%s" % (len(items), "、".join(labels))
    return {"count": len(items), "total": total, "skipped": skipped,
            "labels": labels, "items": items, "aborted": aborted,
            "aborted_count": len(aborted), "text": text}


def _talk_req(out_dir, view):
    """"这条是拿什么参数跑的"：快照优先，稿子退回 input.txt。

    老任务（P16 之前）没有 req，也能靠 plan/voice 把画幅、音色这些填回去；
    真正填不回去的只有模板和渲染通道，所以这两个字段缺就留空，不猜。
    """
    req = dict(view.get("req") or {})
    txt = req.get("text") or ""
    if not txt:
        try:
            txt = (out_dir / "input.txt").read_text(encoding="utf-8")
        except Exception:
            txt = ""
    req["text_source"] = "snapshot" if (req.get("text") or "") else ("input.txt" if txt else "")
    req["text"] = txt[:200000]
    req["text_bytes"] = len(txt.encode("utf-8")) if txt else 0
    req["text_truncated"] = bool(txt and len(txt) > 200000)
    return req


