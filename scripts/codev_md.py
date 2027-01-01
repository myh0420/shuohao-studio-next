# -*- coding: utf-8 -*-
"""CODEV.md：一条片子的分层索引（P103）。

为什么要它：同一条片子的事实现在散在五处——`edit.json`（表）、`frames.json`（帧与指纹）、
`contact.json`（接触表）、`gate.json`（门账）、`codev_report.json`（成片）。
页面各处拼，agent 进来要读五个文件，人想抄一句「这片子几秒几镜」得翻三处。

所以按 rea-video 那份 `VIDEO.md` 的做法分四层：
1. 卡片：几行就说完，几百字以内，页面第一屏直接摆
2. 概览：画幅、帧率、总帧、成片、内核指纹
3. 时间线：每镜一行
4. 每镜：一节，写清这镜的文字、抽点、改动

每一层都自足：只看卡片能回答「这是什么片子」，只看某一镜那一节能回答「这镜对不对」。
"""

import json
import re
from pathlib import Path

# 一帧"算得出指纹"的结构度门槛（P106）。和 `webapp/lanes/codev.py` 里
# `CODEV_PROBE_GRAD_MIN` 是同一个数：那边用它判这一次比点算不算"判不了"，
# 这边用它判"历史那个判不了的点，现在还在不在"。两处必须是同一个门槛，
# 否则同一帧会出现"门说能比、索引说还是判不了"的矛盾说法。
# 单测里对着断言一次，防漂移。
GRAD_MIN = 0.8


def _rj(p, default=None):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return default if default is not None else {}


def _fmt_sec(v):
    try:
        return "%.2fs" % float(v)
    except (TypeError, ValueError):
        return "—"


def _fmt_mb(n):
    try:
        return "%.2f MB" % (float(n) / 1048576.0)
    except (TypeError, ValueError):
        return "—"


def _gate_events(out):
    """把这一轮和各份历史账（`gate.prev*.json`）的事件合成一条时间线（P104）。

    为什么不能只看 `gate.json`：门每重开一次就把旧账挪去 `gate.prev<n>.json`，
    于是"第 2 镜改过 3 次"在多轮任务里只剩最后一轮那一次——索引写"改过 0 次"，
    而人明明改过。第 39 轮真机上就是这样：整段重造之后第 2 镜显示"—"。
    不依赖文件顺序：每份账的事件自带 `at`，排序按时间走。

    P105：每条事件再挂一个 `_round`（这份账属于第几轮），历史"判不了"要按轮报。
    当前账读它自己的 `round`，归档账从文件名 `gate.prev<N>.json` 里取 N。
    """
    out = Path(out)
    evs = []

    def _tag(d, rnd):
        for e in (d.get("events") or []):
            if not isinstance(e, dict):
                continue
            ee = dict(e)
            ee["_round"] = int(rnd or 0)
            evs.append(ee)

    cur = out / "gate.json"
    if cur.is_file():
        d = _rj(cur)
        try:
            _r = int(d.get("round") or 0)
        except (TypeError, ValueError):
            _r = 0
        _tag(d, _r)
    for p in sorted(out.glob("gate.prev*.json")):
        d = _rj(p)
        m = re.search(r"gate\.prev(\d+)\.json$", p.name)
        try:
            _r = int(m.group(1)) if m else 0
        except (TypeError, ValueError):
            _r = 0
        _tag(d, _r)
    evs.sort(key=lambda e: str(e.get("at") or ""))
    return evs


def _patch_stats(events):
    """每镜被改过几次、最近一次什么时候（P104）。

    为什么要它：想知道"第 2 镜折腾了多久"，现在得把 `gate.json`（以及一摞历史账）
    翻出来数一遍 `ev=patch` 的事件，再和 `edit_src.json` 对时间。索引本来就是
    "一处说清这条片子"，这一项也该在这里。
    """
    n = {}
    last = {}
    for e in (events or []):
        if not isinstance(e, dict) or e.get("ev") != "patch":
            continue
        try:
            s = int(e.get("shot") or 0)
        except (TypeError, ValueError):
            continue
        if s <= 0:
            continue
        n[s] = n.get(s, 0) + 1
        at = str(e.get("at") or "")
        if at and (s not in last or at > last[s]):
            last[s] = at
    return n, last


def _as_fields(e):
    """一条 patch 事件改的字段名，统一成字符串列表。

    事件里的 `fields` 可能是列表，也可能是 `a,b` 这样的串（不同调用方写法不一），
    所以这里只做一件事：拆开、去空、去重、保序。
    """
    v = e.get("fields")
    if isinstance(v, (list, tuple)):
        raw = [str(x) for x in v]
    elif isinstance(v, str):
        raw = re.split(r"[,，;；\s]+", v)
    elif isinstance(v, dict):
        raw = [str(k) for k in v.keys()]
    else:
        raw = []
    out = []
    for x in raw:
        x = x.strip()
        if x and x not in out:
            out.append(x)
    return out


def _as_items_idx(e):
    """一条 patch 事件"动的是第几根柱"（P106），统一成 1 起的整数列表。

    为什么字段一级还不够：第 2 镜 items 改了 22 次，人仍然不知道是"一直在磨第 3 根柱"
    还是"三根轮流调"。只有落到第几根柱，才看得出那一镜到底在犹豫什么。
    事件里可能是列表、单个整数，也可能是 `3,4` 这样的串。
    """
    v = e.get("item_idx")
    raw = []
    if isinstance(v, (list, tuple)):
        raw = list(v)
    elif isinstance(v, (int, float)):
        raw = [v]
    elif isinstance(v, str):
        raw = re.split(r"[,，;；\s]+", v)
    out = []
    for x in raw:
        try:
            i = int(x)
        except (TypeError, ValueError):
            continue
        if i > 0 and i not in out:
            out.append(i)
    return out


def _as_item_delta(e):
    """一条 patch 事件里"第几根柱从多少改到多少"（P107），统一成 dict 列表。

    事件里的写法可能在变（list of dict / dict / 字符串），所以只做一件事：
    取出 `i / k / from / to`，柱号能转 int 就转，值原样留着（可能是数字也可能是"42%"）。
    值这一层不做单位换算——账是给人看的，不是给计算器看的。
    """
    v = e.get("item_delta")
    raw = []
    if isinstance(v, (list, tuple)):
        raw = list(v)
    elif isinstance(v, dict):
        raw = [v]
    out = []
    for x in raw:
        if not isinstance(x, dict):
            continue
        try:
            i = int(x.get("i") or x.get("idx") or 0)
        except (TypeError, ValueError):
            continue
        if i <= 0:
            continue
        out.append({"i": i, "k": str(x.get("k") or "")[:12],
                    "from": x.get("from"), "to": x.get("to")})
    return out


def _fmt_v(v):
    """账上写柱值：None → 「—」，数字去掉多余的 0，其余原样。"""
    if v is None or v == "":
        return "—"
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, (int, float)):
        s = ("%f" % float(v)).rstrip("0").rstrip(".")
        return s or "0"
    return str(v)[:12]


def _span_text(a, b):
    """两个时刻隔了多久，压成一句人话（P109）：`3 天 20 小时` / `18 分钟` / `42 秒`。

    为什么要：轨迹连成 `0.44→0.47→…→0.53` 之后，下一个问题一定是"这是一口气改的，
    还是隔了三天又回来改的"。只给值不给时间，读的人只能猜。
    """
    try:
        import datetime as _dt
        t0 = _dt.datetime.strptime(str(a)[:19], "%Y-%m-%d %H:%M:%S")
        t1 = _dt.datetime.strptime(str(b)[:19], "%Y-%m-%d %H:%M:%S")
    except Exception:
        return ""
    sec = int((t1 - t0).total_seconds())
    if sec < 0:
        return ""
    if sec < 60:
        return "%d 秒" % sec
    if sec < 3600:
        return "%d 分钟" % (sec // 60)
    if sec < 86400:
        h = sec // 3600
        m = (sec % 3600) // 60
        return ("%d 小时" % h) if m < 5 else ("%d 小时 %d 分" % (h, m))
    dd = sec // 86400
    hh = (sec % 86400) // 3600
    return ("%d 天" % dd) if hh < 1 else ("%d 天 %d 小时" % (dd, hh))


def _track_span(track):
    """这条轨迹从第一次改到最后一次隔了多久（P109）。少于两次改动就没有"跨度"可言。"""
    ats = [str(d.get("at") or "") for d in (track or []) if isinstance(d, dict)]
    ats = [a for a in ats if a]
    if len(ats) < 2:
        return ""
    return _span_text(ats[0], ats[-1])


def _track_text(track):
    """把一串「改前改后」接成一条轨迹：0.42→0.44→0.47（P108）。

    P107 只留最后一次的箭头，可账上明明每次的差量都在。接起来才看得出
    "这一根柱是一直往上抬，还是来回试"。
    中间断裂（下一次的 from 和上一次的 to 对不上）就用「；」另起一段——
    硬接出来的链看着连贯，其实是两段不相干的值，比不接更误导。
    """
    segs = []
    for d in (track or []):
        if not isinstance(d, dict):
            continue
        a, b = d.get("from"), d.get("to")
        if segs and a is not None and segs[-1][-1] is not None \
                and _fmt_v(a) == _fmt_v(segs[-1][-1]):
            segs[-1].append(b)
        else:
            segs.append([a, b])
    return "；".join("→".join(_fmt_v(x) for x in s) for s in segs if s)


def _gap_kind(g):
    """这一轮缺账属于哪种形态（P110）：给推断文本和"对出口"两处共用一份判据。

    P109 的推断是直接返回一句话，P110 要拿它和门的出口比对，
    再从那句话里靠子串反推形态就又脆又绕。所以先把形态算出来，两处各取所需。
    """
    g = g or {}
    if g.get("render"):
        return "render"          # 有渲染账，不推
    if g.get("confirm"):
        return "confirm_no_render"
    if g.get("patch"):
        return "patch_no_confirm"
    if g.get("open"):
        return "open_only"
    if not any(g.get(k) for k in ("open", "patch", "confirm", "renew", "other")):
        return "empty"
    return "other"


def _gap_guess(g):
    """这一轮为什么不渲（P109，**推断**）。

    页面已经答了"当时在干什么"，但"改也改了、也确认了，却没有渲染账"最扎眼。
    从已有的事件形态能给一个方向，写清是推断：不是替它开脱，是把可能性摆出来。
    """
    k = _gap_kind(g)
    if k == "confirm_no_render":
        return "确认了却没开始渲（服务重启、任务被掐，或那一轮在旧服务里做的）"
    if k == "patch_no_confirm":
        return "改完没确认，门等到超时，整段没渲"
    if k == "open_only":
        return "门开着，既没改也没确认，超时自退"
    if k == "empty":
        return "归档账里一条事件都没有（账没落盘，或被后来的账盖掉）"
    return ""


def _exit_check(kind, exit_code):
    """推断和门的出口对得上吗（P110）。

    为什么非要这一条：推断是猜的，页面上却和事实并排摆。门的每份归档账其实都写了
    它当时是**怎么退的**（`exit`：确认放行 / 超时自退 / 被取消）。两句话一对，
    猜歪的立刻现形——比让人自己记"那一轮到底是超时还是确认"可靠得多。

    返回 `{verdict, text}`：`ok` 对得上、`odds` 对不上（推断可能要改）、
    `none` 比不了（没推断，或者归档账没写出入口）。
    """
    k = str(kind or "")
    e = str(exit_code or "")
    if k in ("", "render", "other"):
        return {"verdict": "none", "text": ""}
    if not e:
        return {"verdict": "none", "text": "归档账没写出口，这一条对不上"}
    if k == "confirm_no_render":
        if e == "timeout":
            return {"verdict": "odds",
                    "text": "门是超时退的，不是确认之后退的——推断里的「重启/被掐」可能猜歪了"}
        if e == "confirm":
            return {"verdict": "ok",
                    "text": "门确实是被确认放行的，和推断一致（确认之后到开始渲之间没人记账）"}
    if k == "patch_no_confirm":
        if e == "timeout":
            return {"verdict": "ok", "text": "门确实是等超时退的，和推断一致"}
        if e == "confirm":
            return {"verdict": "odds", "text": "门是被确认放行的，说明确认过——推断错了"}
    if k == "open_only" and e == "timeout":
        return {"verdict": "ok", "text": "门确实是超时自退，和推断一致"}
    if k == "empty":
        return {"verdict": "none", "text": "这一轮没有事件可比，出口是 %s" % e}
    return {"verdict": "none", "text": "门出口是 %s，看不出和推断矛盾" % e}


def _gate_exits(out):
    """每一轮门的出口（P110）：`{轮号: "confirm"/"timeout"/…}`。

    `_gate_events` 只搬事件，出口在每份账的顶层。要"推断对出口"就得单独取一遍，
    当前账用它的 `round`，归档账用文件名里的轮号——和 `_gate_events` 同一套口径。
    """
    res = {}
    out = Path(out)
    cur = out / "gate.json"
    if cur.is_file():
        d = _rj(cur)
        try:
            _r = int(d.get("round") or 0)
        except (TypeError, ValueError):
            _r = 0
        if _r > 0 and d.get("exit"):
            res[_r] = str(d.get("exit"))
    for p in sorted(out.glob("gate.prev*.json")):
        d = _rj(p)
        m = re.search(r"gate\.prev(\d+)\.json$", p.name)
        try:
            _r = int(m.group(1)) if m else 0
        except (TypeError, ValueError):
            _r = 0
        if _r > 0 and d.get("exit"):
            res[_r] = str(d.get("exit"))
    return res


def _archive_audit(out_dir, hist):
    """历史判不了的点，盘上到底留了几份旧档（P110）。

    P109 只在并排图旁边写了一句"这一份是 v00 还是 vNN"，可"哪几帧压根没有旧档"
    仍然只能一帧一帧点开才知道。这一节把它一次数清：
    有几帧留了旧图、几帧只剩结构度这个数、旧图都是哪几版。
    """
    rows = []
    p = Path(out_dir) / "frames" / "sample_prev"
    for c in (hist or []):
        try:
            idx = int(c.get("idx"))
        except (TypeError, ValueError):
            continue
        olds = sorted(p.glob("*_p%05d_v*.jpg" % idx)) if p.is_dir() else []
        vers = []
        for o in olds:
            v = _cover_src(o).get("ver")
            if v is not None and v not in vers:
                vers.append(v)
        rows.append({"idx": idx, "n": len(olds), "vers": vers,
                     "has_old": bool(olds), "first": (0 in vers)})
    tot = len(rows)
    has = sum(1 for r in rows if r.get("has_old"))
    return {"rows": rows, "total": tot, "has_old": has, "no_old": tot - has,
            "first_n": sum(1 for r in rows if r.get("first")),
            "vers": sorted({v for r in rows for v in r.get("vers") or []})}


def _archive_text(a):
    """把留档审计写成一句人话（P110）。没有历史判不了的点就返回空。"""
    a = a or {}
    tot = int(a.get("total") or 0)
    if tot <= 0:
        return ""
    has = int(a.get("has_old") or 0)
    no = int(a.get("no_old") or 0)
    vers = a.get("vers") or []
    if has and no:
        vtxt = ("（版本 %s）" % "、".join("v%02d" % v for v in vers)) if vers else ""
        return ("历史 %d 个判不了的点里，%d 个留有旧快照%s、%d 个没有——"
                "没旧档的那几帧只有结构度这个数，改表重采时只给被重采的那一帧留图。"
                % (tot, has, vtxt, no))
    if has:
        vtxt = ("（版本 %s）" % "、".join("v%02d" % v for v in vers)) if vers else ""
        return "历史 %d 个判不了的点，每一个都留有旧快照%s，能逐帧对照。" % (tot, vtxt)
    return ("历史 %d 个判不了的点，一个旧快照都没留——只有结构度这个数，"
            "当时的画面对不出来（不拿现在的帧冒充当时）。" % tot)


def _frame_last(events, n=0):
    """逐帧「最后一次真算的时刻」（P111 从 `_cover_when` 里拆出来）。

    拆的理由很实在：整段那句「最后一趟覆盖 285 帧」看不出是哪几镜被重算，
    要按镜说就得有帧级的时刻表，而 `_cover_when` 算完就把它丢了。
    """
    try:
        n = int(n or 0)
    except (TypeError, ValueError):
        n = 0
    if n <= 0:
        return []
    last = [""] * n
    for e in (events or []):
        if not isinstance(e, dict) or e.get("ev") != "render":
            continue
        try:
            tf = int(e.get("total_frames") or 0)
        except (TypeError, ValueError):
            tf = 0
        if tf <= 0:
            tf = n
        try:
            st = int(e.get("start_frames") or 0)
        except (TypeError, ValueError):
            st = 0
        at = str(e.get("at") or "")
        if not at:
            continue
        lo = max(0, min(st, n))
        hi = max(0, min(tf, n))
        for i in range(lo, hi):
            last[i] = at
    return last


def _cover_when(events, frames_total=0):
    """每一帧最后一次被真算是什么时候（P110）。

    P109 的"按帧号去重"只答了"整段有多少帧真算过"。可四十几轮的任务里，
    有些帧可能只在第一轮算过，之后所有轮次都落在它后面——它当然还在"算过"里，
    但早就不作数了。这里按帧算最后一次真算的时刻，给出三件事：

      * `oldest` / `oldest_n`：最久没被重算的那一批帧，以及它们的最后时刻
      * `newest` / `newest_n`：最后一趟真算覆盖了多少帧
      * `never`：一次都没真算过的帧（只在续渲前缀里出现过）

    事件必须先按时间升序（`_gate_events` 已经排好），这样"后来的覆盖先前的"是自然的。
    """
    n = 0
    try:
        n = int(frames_total or 0)
    except (TypeError, ValueError):
        n = 0
    if n <= 0:
        return {}
    last = _frame_last(events, n)
    done = [x for x in last if x]
    if not done:
        return {}
    oldest = min(done)
    newest = max(done)
    return {"frames": n, "done": len(done),
            "never": sum(1 for x in last if not x),
            "oldest": oldest, "oldest_n": sum(1 for x in last if x == oldest),
            "newest": newest, "newest_n": sum(1 for x in last if x == newest)}


def _cover_by_shot(events, edit, fmeta):
    """每镜「最后一次真算」落在什么时候（P111）。

    整段那句「最后一趟真算覆盖 285 帧」没错，但改表往往只动一镜——
    人真正想知道的是"我改过的那一镜重算了吗"，而不是"整段有没有全覆盖"。
    所以按剪辑表的帧区间切帧级时刻表，逐镜给：这一镜多少帧、几帧没真算过、
    最后一次真算在几点。

    最旧的那一镜单独标出来（`worst`）：它才是"改完表之后可能还对不上"的那一镜。
    """
    rows = _shot_rows(edit, fmeta)
    n = int(fmeta.get("frames") or 0)
    last = _frame_last(events, n)
    if not rows or not last:
        return {}
    # P112：「改过没重算」。P111 只答"哪一镜最旧"，可"最旧"未必是问题——那一镜可能
    # 从头到尾没改过。真正该警觉的是**改过表、但最后一次真算早于最后一次改表**：
    # 这种镜上你看到的是旧画面，而账上写的却是新表。这里按镜取最后一次 patch 的时刻。
    patch_last, patch_n = {}, {}
    for e in (events or []):
        if not isinstance(e, dict) or e.get("ev") != "patch":
            continue
        try:
            s = int(e.get("shot") or 0)
        except (TypeError, ValueError):
            continue
        at = str(e.get("at") or "")
        if s <= 0 or not at:
            continue
        patch_n[s] = patch_n.get(s, 0) + 1
        if at > patch_last.get(s, ""):
            patch_last[s] = at
    out = []
    for r in rows:
        f0 = max(0, min(int(r.get("f0") or 0), n))
        f1 = max(f0, min(int(r.get("f1") or 0), n))
        seg = last[f0:f1]
        have = [x for x in seg if x]
        at = max(have) if have else ""
        old = min(have) if have else ""
        sh = int(r.get("shot") or 0)
        _pat = patch_last.get(sh, "")
        # 改过、且（从没算过 或 最后一次算早于最后一次改）→ 这一镜现在挂的是旧画面。
        stale = bool(_pat) and (not at or _pat > at)
        out.append({"shot": sh, "frames": len(seg),
                    "covered": len(have), "never": len(seg) - len(have),
                    "last_at": at, "oldest_at": old,
                    "patched_at": _pat, "patched_n": int(patch_n.get(sh, 0)),
                    "stale": stale})
    known = [x for x in out if x.get("last_at")]
    if not known:
        return {}
    worst = min(known, key=lambda x: x["last_at"])
    stale_rows = [x for x in out if x.get("stale")]
    return {"rows": out, "shots": len(out),
            "worst": {"shot": worst["shot"], "at": worst["last_at"]},
            "covered_shots": sum(1 for x in out if x.get("covered")),
            "stale": [{"shot": x["shot"], "patched_at": x["patched_at"],
                       "last_at": x["last_at"]} for x in stale_rows]}


def _cover_by_shot_text(b):
    """每镜最后一算那一行的人话（P111）。"""
    b = b or {}
    rows = b.get("rows") or []
    if not rows:
        return ""
    known = [x for x in rows if x.get("last_at")]
    if not known:
        return ""
    worst = min(known, key=lambda x: x["last_at"])
    newest = max(x["last_at"] for x in known)
    bits = ["第 %d 镜最旧（最后一次真算在 %s）"
            % (int(worst["shot"]), _fmt_at(worst["last_at"]))]
    if newest != worst["last_at"]:
        bits.append("最近的一镜算到 %s" % _fmt_at(newest))
    _never = sum(int(x.get("never") or 0) for x in rows)
    if _never:
        bits.append("整段还有 %d 帧一次没真算过" % _never)
    # P112：改过表却没重算的那几镜，必须单独点名——它比"最旧"严重：
    # 最旧只是旧，改过没重算等于"你以为改好了，画面还是旧的那一版"。
    stale = [x for x in rows if x.get("stale")]
    if stale:
        bits.append("第 %s 镜改过表但没重算（画面还是改之前的）"
                    % "、".join(str(int(x["shot"])) for x in stale))
    return "；".join(bits) + "。"


def _cover_when_text(w):
    """覆盖时刻那一行的人话（P110）。"""
    w = w or {}
    if not int(w.get("frames") or 0):
        return ""
    bits = []
    dn = int(w.get("done") or 0)
    nv = int(w.get("never") or 0)
    bits.append("%d 帧里 %d 帧被真算过" % (int(w["frames"]), dn))
    if nv:
        bits.append("%d 帧只在继承来的前缀里出现过（这一版没真算）" % nv)
    if w.get("oldest"):
        bits.append("最久没被重算的是 %d 帧，最后一次真算在 %s"
                    % (int(w.get("oldest_n") or 0), _fmt_at(w["oldest"])))
    if w.get("newest"):
        bits.append("最后一趟真算覆盖 %d 帧（%s）"
                    % (int(w.get("newest_n") or 0), _fmt_at(w["newest"])))
    return "；".join(bits) + "。"


def _gap_detail(events, no_render, exits=None):
    """缺账的轮当时在干什么（P108）。

    页面点名了「第 1、2、3、4、5、6、14、28 轮没有渲染账」，下一句一定是"那几轮呢"。
    归档账里每轮的事件都在，按轮数一遍改表/续期/确认，就能答出
    "第 3 轮：改表 2 次、续期 1 次、没确认"——而不是让人自己去翻 43 份 gate.prev。

    P110：再挂上那一轮门的 **出口**，并把推断和出口对一遍（`_exit_check`）。
    推断是猜的，出口是账上写的，两句话并排摆，猜歪的当场就能看出来。
    """
    exits = exits if isinstance(exits, dict) else {}
    agg = {}
    for e in (events or []):
        if not isinstance(e, dict):
            continue
        try:
            r = int(e.get("_round") or 0)
        except (TypeError, ValueError):
            r = 0
        if r <= 0:
            continue
        cur = agg.setdefault(r, {"round": r, "patch": 0, "renew": 0, "confirm": 0,
                                 "open": 0, "other": 0, "render": 0,
                                 "first": "", "last": ""})
        ev = str(e.get("ev") or "")
        if ev == "patch":
            cur["patch"] += 1
        elif ev in ("render", "rendered"):
            # P109：`_gap_guess` 要判"确认了却没开始渲"，就必须知道这一轮有没有 render 事件。
            # 原来只数 patch/renew/confirm/open/other，render 全被算进 other，
            # 于是"确认过 + 有 other"永远读不出"确认了没渲"。
            cur["render"] += 1
        elif ev in ("renew", "renewal"):
            cur["renew"] += 1
        elif ev == "confirm":
            cur["confirm"] += 1
        elif ev in ("open", "reopen", "wait"):
            cur["open"] += 1
        else:
            cur["other"] += 1
        at = str(e.get("at") or "")
        if at:
            if not cur["first"] or at < cur["first"]:
                cur["first"] = at
            if at > cur["last"]:
                cur["last"] = at
    out = []
    for r in (no_render or []):
        g = agg.get(r) or {"round": r, "patch": 0, "renew": 0, "confirm": 0,
                           "open": 0, "other": 0, "first": "", "last": ""}
        # P109：顺手带上"为什么不渲"的推断（标明是推断）。
        g["kind"] = _gap_kind(g)
        g["guess"] = _gap_guess(g)
        # P110：那一轮门是怎么退的，再和推断对一遍——对不上就照实说对不上。
        g["exit"] = str(exits.get(r) or "")
        _ck = _exit_check(g["kind"], g["exit"])
        g["exit_verdict"] = _ck["verdict"]
        g["exit_check"] = _ck["text"]
        out.append(g)
    return out


def _gap_text(g):
    """一轮缺账的"当时在干什么"写成一句人话（P108）。"""
    g = g or {}
    bits = []
    if g.get("patch"):
        bits.append("改表 %d 次" % g["patch"])
    if g.get("renew"):
        bits.append("续期 %d 次" % g["renew"])
    if g.get("confirm"):
        bits.append("确认过")
    if g.get("open"):
        bits.append("开过门")
    if not bits:
        if g.get("other"):
            return "只有 %d 条别的账（没改表、没确认、没出渲染）" % g["other"]
        return "这一轮在归档账里一条事件都没有（账可能没落盘）"
    tail = "，没确认" if not g.get("confirm") else ""
    return "、".join(bits) + tail


def _patch_detail(events):
    """每镜改过几次、改的是哪些字段、第一次和最近一次（P105）。

    P104 只数"几次"，第 2 镜显示 21 次，人还是会问"21 次都在改什么"——
    如果 18 次都是 items，那说明那一镜的柱值一直在试，不是文字写错。
    所以按字段再分一层，并给出首末时间：跨度多少、是不是一直在同一个字段上磨。

    P106 再落一层：items 里是第几根柱被改。字段一级只能回答"在调柱值"，
    值一级才能回答"一直在磨第 3 根"。
    """
    out = {}
    for e in (events or []):
        if not isinstance(e, dict) or e.get("ev") != "patch":
            continue
        try:
            s = int(e.get("shot") or 0)
        except (TypeError, ValueError):
            continue
        if s <= 0:
            continue
        cur = out.setdefault(s, {"n": 0, "fields": {}, "items": {},
                                 "deltas": {}, "tracks": {}, "first": "", "last": ""})
        cur["n"] += 1
        for f in _as_fields(e):
            cur["fields"][f] = cur["fields"].get(f, 0) + 1
        for i in _as_items_idx(e):
            cur["items"][i] = cur["items"].get(i, 0) + 1
        # P107：柱号 + 改前改后。按时间覆盖，留下"这一根最后一次是从多少改到多少"。
        # P108：同时按时间 append 到 tracks，把这一根柱的整条轨迹留下来。
        for d in _as_item_delta(e):
            cur["deltas"][d["i"]] = {"k": d["k"], "from": d["from"],
                                     "to": d["to"], "at": str(e.get("at") or "")}
            cur["tracks"].setdefault(d["i"], []).append(
                {"k": d["k"], "from": d["from"], "to": d["to"],
                 "at": str(e.get("at") or "")})
        at = str(e.get("at") or "")
        if at:
            if not cur["first"] or at < cur["first"]:
                cur["first"] = at
            if at > cur["last"]:
                cur["last"] = at
    return out


def _patch_line(det):
    """一镜那句"改表"，带上字段聚合、柱号聚合与首末时间（P105 / P106）。"""
    n = int((det or {}).get("n") or 0)
    if not n:
        return "- 改表：没改过"
    fields = (det or {}).get("fields") or {}
    fparts = ["%s %d 次" % (k, fields[k]) for k in
              sorted(fields.keys(), key=lambda k: (-fields[k], k))]
    line = "- 改表：%d 次" % n
    inner = list(fparts)
    # P106：柱号落到具体哪一根。只在真的记到柱号时写，老账没有这个键就不编。
    # P107：柱号后面跟"最后一次从多少改到多少"——一根柱反复试，试过什么值才是重点。
    items = (det or {}).get("items") or {}
    deltas = (det or {}).get("deltas") or {}
    tracks = (det or {}).get("tracks") or {}
    if items:
        iparts = []
        for i in sorted(items.keys(), key=lambda x: (-items[x], x)):
            one = "第 %d 根柱 %d 次" % (i, items[i])
            # P108：整条轨迹（0.42→0.44→0.47）。没有轨迹的老账退回 P107 的"最后一次"。
            tr = tracks.get(i) or []
            if tr:
                # P109：轨迹后面跟跨度——"一口气改五次"和"隔三天回来改五次"是两件事。
                _sp = _track_span(tr)
                one += "（%s%s）" % (_track_text(tr), ("，跨 %s" % _sp) if _sp else "")
            else:
                d = deltas.get(i) or {}
                if d and (d.get("from") is not None or d.get("to") is not None):
                    one += "（%s→%s）" % (_fmt_v(d.get("from")), _fmt_v(d.get("to")))
            iparts.append(one)
        if fparts:
            inner = [fparts[0] + "，" + "、".join(iparts)] + fparts[1:]
        else:
            inner = ["、".join(iparts)]
    if inner:
        line += "（%s）" % "、".join(inner)
    first, last = str((det or {}).get("first") or ""), str((det or {}).get("last") or "")
    if first and last and first != last:
        line += "，首次 %s，最近 %s" % (_fmt_at(first), _fmt_at(last))
    elif last:
        line += "，最近 %s" % _fmt_at(last)
    return line


def _cum_stats(events, frames_total=0, rounds_total=0):
    """整条片子的累计渲账（P106/P107）：真渲、续渲继承、一帧没渲的轮。

    为什么要它：卡片的"这一轮续渲自第 180 帧（省 38.7%）"只说这一轮省了，
    但"这条片子一共烧了多少"没人说。改了 43 轮的任务，人想知道的正是这个数——
    只看单轮，每一轮都显得很便宜，加起来才知道代价。

    逐条 render 事件按 `total_frames - start_frames` 记真渲、`start_frames` 记复用。
    早期轮次的事件没有 `total_frames` 时退回整段帧数；`why=none`（一帧没渲）的
    事件 start 等于整段，真渲自然是 0，不用特判。

    P107 再拆一层：光有"真渲 / 复用"两段，读的人会以为复用都是"省下来的"。
    其实还有第三种轮——**一帧都没渲**（只改表就放行、没进渲染）。所以：
      * `rendered` 真渲帧
      * `copied` 续渲继承的前缀帧
      * `no_render` 哪些轮没有渲染账（按 `_round` 扣掉有 render 的轮）
    三段加起来才对得上"门一共开过多少轮"。
    """
    rounds = 0
    rendered = 0
    copied = 0
    total = 0
    seen = set()
    segs = []
    starts = []
    for e in (events or []):
        if not isinstance(e, dict) or e.get("ev") != "render":
            continue
        try:
            tf = int(e.get("total_frames") or 0)
        except (TypeError, ValueError):
            tf = 0
        if tf <= 0:
            tf = int(frames_total or 0)
        if tf <= 0:
            continue
        try:
            st = int(e.get("start_frames") or 0)
        except (TypeError, ValueError):
            st = 0
        st = max(0, min(st, tf))
        rounds += 1
        total += tf
        copied += st
        rendered += (tf - st)
        segs.append((st, tf))
        # P108：整段继承（why=none，一帧没渲）不算"续渲继承"——那是"这一轮没渲"，
        # 混进去会让"曾被继承"这栏直接顶到整段帧数，读起来像整段一直在被继承。
        if str(e.get("why") or "") != "none":
            starts.append(st)
        try:
            _r = int(e.get("_round") or 0)
        except (TypeError, ValueError):
            _r = 0
        if _r > 0:
            seen.add(_r)
    # 缺账轮：门开过 N 轮，但只有 M 轮留下了 render 事件。差的那几轮没进渲染。
    no_render = []
    try:
        rt = int(rounds_total or 0)
    except (TypeError, ValueError):
        rt = 0
    if rt > 0:
        no_render = [i for i in range(1, rt + 1) if i not in seen]
    pct = (round(100.0 * rendered / float(total), 1) if total else None)
    # P108：按帧号去重。三轮各 465 帧相加是 1395 帧，可这条片子总共只有 465 帧——
    # 相加的数是"工作量"，不是"覆盖"。去重后的两个数才算"整段有多少帧真被算过"：
    #   * 真渲并集：各轮 [起渲, 整段) 区间合并后的长度
    #   * 继承并集：各轮 [0, 起渲) 的并集长度 = 最大起渲帧（都是从 0 开始的前缀）
    _merged = []
    for a, b in sorted(segs):
        if _merged and a <= _merged[-1][1]:
            _merged[-1][1] = max(_merged[-1][1], b)
        else:
            _merged.append([a, b])
    rendered_span = sum(b - a for a, b in _merged)
    copied_span = (max(starts) if starts else 0)
    return {"rounds": rounds, "rendered": rendered, "copied": copied,
            "frames": total, "pct": pct,
            "rendered_span": rendered_span, "copied_span": copied_span,
            "span": (int(frames_total or 0) or (max([b for _, b in segs]) if segs else 0)),
            "rounds_total": rt, "no_render": no_render,
            "no_render_n": len(no_render)}


def _cover_state(out_dir, hist, ext="jpg"):
    """历史判不了的点，现在被盖掉了没有（P106）。

    索引原来只写"第 90 帧曾经判不了，出现在第 32/34/37 轮"，读的人没法判断
    它现在还坏不坏。第 39 轮整段重造之后，那一帧其实已经干净了。
    所以直接读盘上那一帧的现状，按结构度给三种话：

      * `covered`：现在结构度过线，那一帧已经被重造盖掉
      * `alive`：现在还是同色（结构度仍低于门槛），问题还在
      * `gone`：盘上取不到这一帧（已被清理或移走），什么都不能断言
    """
    out = {}
    if not hist:
        return out
    frames = Path(out_dir) / "frames"
    try:
        import codev_render as _cr
    except Exception:
        return out
    for c in hist:
        try:
            idx = int(c.get("idx"))
        except (TypeError, ValueError):
            continue
        r = None
        try:
            r = _cr.frame_probe(frames, idx, ext)
        except Exception:
            r = None
        if not r or r.get("grad") is None:
            out[idx] = {"state": "gone", "grad": None}
            continue
        g = float(r.get("grad") or 0.0)
        out[idx] = {"state": ("covered" if g >= GRAD_MIN else "alive"),
                    "grad": g}
    return out


def _cover_text(c):
    """把 `_cover_state` 的一格写成一句人话（P106）。"""
    c = c or {}
    st = str(c.get("state") or "")
    g = c.get("grad")
    if st == "covered":
        return "现在这一帧结构度 %s，已经被后面的重造盖掉了" % g
    if st == "alive":
        return "现在这一帧结构度仍只有 %s，问题还在" % g
    if st == "gone":
        return "盘上已经没有这一帧，盖没盖掉说不清"
    return ""


def _cover_src(old_path):
    """左图那份旧档是哪一版（P109）：`v00` 是第一次渲出来的样子，`vNN` 是改表前那一刻。

    为什么非要说清：两种图都叫"当时的图"，可信度不一样。v00 能回答"这一帧原来长什么样"；
    v03 只能回答"第三次改表前长什么样"，中间已经被改过两回了。混着说就是夸大。
    """
    try:
        name = Path(old_path).name
    except Exception:
        return {"ver": None, "first": False, "text": ""}
    m = re.search(r"_v(\d+)\.", name)
    if not m:
        return {"ver": None, "first": False, "text": ""}
    try:
        ver = int(m.group(1))
    except (TypeError, ValueError):
        return {"ver": None, "first": False, "text": ""}
    if ver == 0:
        return {"ver": 0, "first": True, "text": "第一次渲出来的样子（v00）"}
    return {"ver": ver, "first": False,
            "text": "第 %d 次改表前那一刻（v%02d，不是第一次）" % (ver, ver)}


def _cover_src_of_frame(out_dir, idx):
    """这一帧盘上最早那份旧档是第几版（P109）。没有旧档就返回空描述。"""
    p = Path(out_dir) / "frames" / "sample_prev"
    if not p.is_dir():
        return {"ver": None, "first": False, "text": ""}
    try:
        olds = sorted(p.glob("*_p%05d_v*.jpg" % int(idx)))
    except Exception:
        return {"ver": None, "first": False, "text": ""}
    return _cover_src(olds[0]) if olds else {"ver": None, "first": False, "text": ""}


def _cover_compare(out_dir, idx, ext="jpg", cur_grad=None, old_grad=None):
    """「当时 vs 现在」并排图（P107）：把那一帧的旧快照和现在这一帧拼一张。

    为什么：覆盖判定现在只有一句"结构度 0.0 → 6.1，已经被重造盖掉"。
    数字能说明"变了"，说明不了"盖对了没有"。并排贴出来，人一眼就能判。

    旧图从哪来：改表重采时，被重采的那一帧原件会存进 `frames/sample_prev/`
    （文件名 `<镜>_p<帧号>_v<版本>.jpg`）。所以**只有被改表动过的那一帧才有旧图**。
    找不到旧图时返回空串，页面上写"当时的帧没留图"——不拿现在的图冒充当时。
    """
    out = Path(out_dir)
    frames = out / "frames"
    cur = frames / ("%05d.%s" % (int(idx), ext))
    if not cur.is_file():
        return ""
    olds = sorted((frames / "sample_prev").glob("*_p%05d_v*.jpg" % int(idx))) \
        if (frames / "sample_prev").is_dir() else []
    if not olds:
        return ""
    old = olds[0]
    try:
        from PIL import Image, ImageDraw, ImageFont
    except Exception:
        return ""
    try:
        a = Image.open(old).convert("RGB")
        b = Image.open(cur).convert("RGB")
    except Exception:
        return ""
    # 两格同高：按较窄的那一侧缩，别把竖屏帧拉歪。
    h = 360
    def _fit(im):
        w = max(1, int(round(im.width * h / float(max(1, im.height)))))
        return im.resize((w, h), Image.LANCZOS)
    a2, b2 = _fit(a), _fit(b)
    pad, top = 14, 108
    W = pad * 3 + a2.width + b2.width

    def _clip(s, font, maxw):
        """按像素宽裁——按字数裁会在中英混排时裁歪（真机第一版就被右边界切了半句）。"""
        s = str(s or "")
        try:
            if d.textlength(s, font=font) <= maxw:
                return s
            while s and d.textlength(s + "…", font=font) > maxw:
                s = s[:-1]
        except Exception:
            return s[:40]
        return (s + "…") if s else ""

    im = Image.new("RGB", (W, h + top + pad), (13, 17, 23))
    d = ImageDraw.Draw(im)
    try:
        f_t = ImageFont.truetype("C:/Windows/Fonts/msyhbd.ttc", 18)
        f_s = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 13)
    except Exception:
        f_t = f_s = None
    d.text((pad, 10), "第 %d 帧：当时 vs 现在" % int(idx), font=f_t, fill=(230, 237, 243))
    d.text((pad, 36), "左：旧快照 ／ 右：盘上现在这一帧",
           font=f_s, fill=(139, 148, 158))
    # 文件名单独一行并按像素宽裁：和上一句挤在一行必然贴到右边界（真机第一版就是这样）。
    d.text((pad, 54), _clip("旧快照 %s" % old.name, f_s, W - pad * 2),
           font=f_s, fill=(139, 148, 158))
    # P109：那一行不光要有文件名，还要说清它是"第一次"还是"第 N 版"。
    _src = _cover_src(old)
    if _src.get("text"):
        d.text((pad, 54 + 16), _clip("这一份是" + _src["text"], f_s, W - pad * 2),
               font=f_s, fill=(139, 148, 158))
    # 标签放在图片**上方**那一行：压在画面上会和图里的字糊在一起。
    d.text((pad, 90), "当时%s" % ("" if old_grad is None else " · 结构度 %s" % old_grad),
           font=f_s, fill=(201, 162, 39))
    d.text((pad * 2 + a2.width, 90),
           "现在%s" % ("" if cur_grad is None else " · 结构度 %s" % cur_grad),
           font=f_s, fill=(95, 211, 154))
    im.paste(a2, (pad, top))
    im.paste(b2, (pad * 2 + a2.width, top))
    dst = out / ("cover_compare_%05d.png" % int(idx))
    try:
        im.save(dst)
    except Exception:
        return ""
    return dst.name


SHEET_ROWS = 6


def set_sheet_rows(n):
    """附表最多画几行（P112）。原来 6 是写死的常量，人想一屏多看两行只能改代码重启。

    和 `codev_render.set_probe_max` 同一个做法：模块级常量 + 一个 setter，
    由配置读进来的那一处调一次；不给就用 6。上限夹在 2–20（1 行等于没表，20 行以上
    图会高到要滚三屏，反而看不出"左旧右新"）。
    """
    global SHEET_ROWS
    try:
        v = int(n)
    except (TypeError, ValueError):
        return SHEET_ROWS
    SHEET_ROWS = max(2, min(20, v))
    return SHEET_ROWS


def _archive_sheet(out_dir, ada, ext="jpg", max_rows=None):
    """历史判不了的点，每个摆成一格「旧版 / 现版」（P111）。

    P110 只数了"几个有档、几个没档"，可人真正想看的是"当时那一帧长什么样"。
    一个个点开并排图太慢，这里一次拼成一张附表：一帧一行，左旧右新，
    没旧档的那一行画灰格并写明"没留档"——不留空、也不拿现在的图冒充。

    返回 `{file, rows:[{idx,has_old,ver}], w, h}`；一帧都拼不出来就返回空。
    """
    rows = [r for r in ((ada or {}).get("rows") or []) if isinstance(r, dict)]
    if not rows:
        return {}
    out = Path(out_dir)
    frames = out / "frames"
    try:
        from PIL import Image, ImageDraw, ImageFont
    except Exception:
        return {}
    cell_h = 104
    # 附表比并排图长得多，一屏 6 行足够；多的照实数出来但不画。
    # P112：这个 6 改成可配置（`set_sheet_rows`），想一屏看 10 行不用改代码。config 里
    # `codev_sheet_rows` 读进来的那处调一次 setter；显式传 max_rows 时以参数为准。
    try:
        _rows_cap = int(max_rows) if max_rows is not None else int(SHEET_ROWS)
    except (TypeError, ValueError):
        _rows_cap = int(SHEET_ROWS)
    max_rows = max(1, _rows_cap)
    keep = rows[:max_rows]
    pad = 12
    lab_w = 150
    cell_w = 186

    def _fit(p):
        try:
            im = Image.open(p).convert("RGB")
        except Exception:
            return None
        w = max(1, int(round(im.width * cell_h / float(max(1, im.height)))))
        return im.resize((w, cell_h), Image.LANCZOS)

    tiles = []
    for r in keep:
        idx = int(r.get("idx") or 0)
        olds = sorted((frames / "sample_prev").glob("*_p%05d_v*.jpg" % idx)) \
            if (frames / "sample_prev").is_dir() else []
        old = _fit(olds[0]) if olds else None
        cur = _fit(frames / ("%05d.%s" % (idx, ext)))
        tiles.append({"idx": idx, "old": old, "cur": cur,
                      "ver": (_cover_src(olds[0]).get("ver") if olds else None)})
    if not any(t["cur"] or t["old"] for t in tiles):
        return {}

    top = 62
    W = pad * 2 + lab_w + cell_w * 2 + pad
    H = top + pad + len(tiles) * (cell_h + pad)
    im = Image.new("RGB", (W, H), (13, 17, 23))
    d = ImageDraw.Draw(im)
    try:
        f_t = ImageFont.truetype("C:/Windows/Fonts/msyhbd.ttc", 17)
        f_s = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 12)
    except Exception:
        f_t = f_s = None

    d.text((pad, 10), "历史判不了的点：每一格都在这里", font=f_t, fill=(230, 237, 243))
    d.text((pad, 34), "左＝当时的旧快照 · 右＝盘上现在这一帧；灰格表示当时没留图（不拿现在的冒充当时）",
           font=f_s, fill=(139, 148, 158))
    d.text((pad + lab_w, top - 14), "当时", font=f_s, fill=(201, 162, 39))
    d.text((pad + lab_w + cell_w, top - 14), "现在", font=f_s, fill=(95, 211, 154))

    y = top
    for t in tiles:
        d.text((pad, y + 4), "第 %d 帧" % t["idx"], font=f_t, fill=(230, 237, 243))
        if t["ver"] is not None:
            vtxt = "v%02d" % int(t["ver"])
            d.text((pad, y + 30), ("第一次（%s）" % vtxt) if int(t["ver"]) == 0 else ("改表前（%s）" % vtxt),
                   font=f_s, fill=(139, 148, 158))
        for k, one in (("old", t["old"]), ("cur", t["cur"])):
            x = pad + lab_w + (0 if k == "old" else cell_w)
            box = [x, y, x + cell_w - 8, y + cell_h]
            if one is None:
                d.rectangle(box, fill=(22, 27, 34), outline=(48, 54, 61))
                d.text((x + 12, y + cell_h // 2 - 8), "没留档" if k == "old" else "盘上没这帧",
                       font=f_s, fill=(139, 148, 158))
            else:
                im.paste(one, (x, y + max(0, (cell_h - one.height) // 2)))
                d.rectangle([x, y, x + one.width - 1, y + one.height - 1], outline=(48, 54, 61))
        y += cell_h + pad

    dst = out / "archive_sheet.png"
    try:
        im.save(dst)
    except Exception:
        return {}
    res = {"file": dst.name, "w": W, "h": H, "rows": [],
           "drawn": len(tiles), "total": len(rows),
           # P113：上限也得落盘。只写"画了 1 格 / 共 1 帧"时，人分不清
           # "一共就 1 帧"和"有 12 帧但上限只让画 6 行"——后者才是需要调配置的那种。
           "cap": int(max_rows), "truncated": len(rows) > len(tiles)}
    for t in tiles:
        res["rows"].append({"idx": t["idx"], "has_old": t["old"] is not None,
                            "ver": t["ver"]})
    return res


def _fmt_at(at):
    """把 `2026-12-25 17:53:01` 压成 `12-25 17:53`——索引里不需要秒，也别占满一行。"""
    s = str(at or "").strip()
    if len(s) >= 16 and s[4] == "-" and s[7] == "-":
        return s[5:16]
    return s or "—"


def _unclear_lines(gate):
    """最近一趟"判不了"的点（P104）。只看最后一条 render 事件——前面几轮的点已经过期。"""
    rnd = next((e for e in reversed(gate.get("events") or [])
                if isinstance(e, dict) and e.get("ev") == "render"), None) or {}
    out = []
    for c in (rnd.get("unclear") or []):
        if not isinstance(c, dict):
            continue
        try:
            idx = int(c.get("idx"))
        except (TypeError, ValueError):
            continue
        out.append({"idx": idx, "grad": c.get("grad"), "why": str(c.get("why") or "")})
    return out, rnd


def _unclear_history(events, skip_last=True):
    """历史上判不了过的点（P105）。

    为什么要有这一段：索引只写"这一趟没有判不了的点"，读的人会理解成"这条片子从来
    没出现过判不了"。实际上第 37 轮就出现过，第 39 轮整段重造才把它盖掉。
    所以按帧号汇总历史，带上它出现在哪几轮、最后一次是什么时候。
    `skip_last=True` 时跳过最后一条 render——那一条就是"这一趟"，另外单独写。
    """
    renders = [e for e in (events or [])
               if isinstance(e, dict) and e.get("ev") == "render"]
    if skip_last and renders:
        renders = renders[:-1]
    agg = {}
    for e in renders:
        try:
            rnd = int(e.get("_round") or 0)
        except (TypeError, ValueError):
            rnd = 0
        at = str(e.get("at") or "")
        for c in (e.get("unclear") or []):
            if not isinstance(c, dict):
                continue
            try:
                idx = int(c.get("idx"))
            except (TypeError, ValueError):
                continue
            cur = agg.setdefault(idx, {"idx": idx, "grad": c.get("grad"),
                                       "why": str(c.get("why") or ""),
                                       "rounds": [], "last": ""})
            if rnd and rnd not in cur["rounds"]:
                cur["rounds"].append(rnd)
            if at and at > cur["last"]:
                cur["last"] = at
                cur["grad"] = c.get("grad")
                cur["why"] = str(c.get("why") or "")
    return [agg[k] for k in sorted(agg.keys())]


def _shot_rows(edit, fmeta):
    """每镜一行：镜号、类型、时长、帧区间、抽了几个点。"""
    fps = int(edit.get("fps") or 30) or 30
    plan = {(r or {}).get("shot"): r for r in (fmeta.get("probe_plan") or [])
            if isinstance(r, dict)}
    rows = []
    for i, sh in enumerate(edit.get("shots") or []):
        f0 = int(round(float(sh.get("t0") or 0) * fps))
        f1 = int(round(float(sh.get("t1") or 0) * fps))
        p = plan.get(i + 1) or {}
        rows.append({
            "shot": i + 1, "type": sh.get("type") or "",
            "dur": float(sh.get("dur") or 0), "f0": f0, "f1": f1,
            "frames": max(0, f1 - f0),
            "probes": int(p.get("count") or 0), "step": int(p.get("step") or 0),
        })
    return rows


def _shot_lines(sh, idx, patches=0, last_patch="", pdet=None):
    """一镜一节里的几行：只写这一镜自己的东西。"""
    out = []
    typ = sh.get("type") or ""
    if sh.get("title"):
        out.append("- 标题：%s" % sh["title"])
    if sh.get("kicker"):
        out.append("- 眉题：%s" % sh["kicker"])
    if sh.get("sub"):
        out.append("- 副题：%s" % sh["sub"])
    if sh.get("text"):
        out.append("- 正文：%s" % sh["text"])
    if sh.get("by"):
        out.append("- 出处：%s" % sh["by"])
    if typ == "kpi" and sh.get("num") is not None:
        out.append("- 数字：%s %s（%s）" % (sh.get("num"), sh.get("unit") or "",
                                          sh.get("label") or ""))
    items = sh.get("items") or []
    if items:
        bits = ["%s %.0f%%" % (it.get("k"), 100.0 * float(it.get("v") or 0))
                for it in items if isinstance(it, dict)]
        out.append("- 柱子：" + " / ".join(bits))
    if sh.get("trans"):
        out.append("- 转场：%s" % sh["trans"])
    out.append("- 帧区间：第 %d–%d 帧（%d 帧）" % (idx["f0"], max(idx["f0"], idx["f1"] - 1),
                                              idx["frames"]))
    if idx.get("probes"):
        out.append("- 抽点：%d 个（步长 %d 帧）" % (idx["probes"], idx["step"]))
    # P104：这一镜被改过几次，写在这一镜自己的那一节里，不用回门账里数。
    # P105：再带上"改的是哪些字段、从什么时候改到什么时候"。
    if pdet is not None:
        out.append(_patch_line(pdet))
    elif patches:
        out.append("- 改表：%d 次%s" % (patches, ("，最近一次 %s" % last_patch) if last_patch else ""))
    else:
        out.append("- 改表：没改过")
    return out


def build(out_dir, edit=None):
    """生成 `(md 全文, card 行列表)`。

    card 是给页面第一屏用的几行纯文本，不带 markdown 记号——页面自己排版。
    """
    out = Path(out_dir)
    edit = edit if isinstance(edit, dict) else _rj(out / "edit.json")
    fmeta = _rj(out / "frames" / "frames.json")
    gate = _rj(out / "gate.json")
    rep = _rj(out / "codev_report.json")
    cj = _rj(out / "contact.json")

    shots = edit.get("shots") or []
    total = float(edit.get("total_sec") or 0)
    fps = int(edit.get("fps") or 30) or 30
    rows = _shot_rows(edit, fmeta)
    info = (rep.get("info") or {})
    metrics = (rep.get("metrics") or {})
    final_name = metrics.get("final") or info.get("final") or "（还没出片）"
    mp4_bytes = metrics.get("mp4_bytes")
    mp4_sec = metrics.get("mp4_sec")
    scene_sig = str(fmeta.get("scene_sig") or "")
    rendered = ((fmeta.get("codev") or {}).get("static") or {}).get("rendered")
    copied = ((fmeta.get("codev") or {}).get("static") or {}).get("copied")
    rounds = int(gate.get("round") or (gate.get("reopens_total") or 0) or 0)
    rnd = next((e for e in reversed(gate.get("events") or [])
                if isinstance(e, dict) and e.get("ev") == "render"), None) or {}
    # P104：每镜改过几次（跨轮合并）+ 最近一趟判不了的点（只看这一轮）
    _events = _gate_events(out)
    pn, plast = _patch_stats(_events)
    pdet = _patch_detail(_events)
    unclear, rnd = _unclear_lines(gate)
    # P105：历史上判不了过的点（不含这一趟），按帧号汇总
    unclear_hist = _unclear_history(_events)
    # P106：整条片子的累计渲账，以及历史那些判不了的点现在被盖掉了没有
    # P107：累计账要带门轮总数，才说得清"哪几轮一帧没渲"
    cum = _cum_stats(_events, int(fmeta.get("frames") or 0), rounds)
    cover = _cover_state(out, unclear_hist, str(fmeta.get("ext") or "jpg"))
    # P110：覆盖到什么时候（每帧最后一次真算的时刻）与留档审计（哪几帧有旧图）。
    _cw = _cover_when(_events, int(fmeta.get("frames") or 0))
    _ada = _archive_audit(out, unclear_hist)
    # P111：按镜说"最后一次真算"，以及把留档摆成一张附表（不用一个个点开）。
    _cbs = _cover_by_shot(_events, edit, fmeta)
    _sheet = _archive_sheet(out, _ada, str(fmeta.get("ext") or "jpg"))

    # ── 卡片：四行之内说完 ───────────────────────────────────────────
    card = []
    card.append("%s · %s · %d 镜 %d 帧 %dfps"
                % (edit.get("title") or "（无标题）", edit.get("ar") or "—",
                   len(shots), int(fmeta.get("frames") or 0), fps))
    card.append("成片 %s（%s / %s）" % (final_name, _fmt_mb(mp4_bytes),
                                     _fmt_sec(mp4_sec if mp4_sec is not None else total)))
    if rnd:
        why = str(rnd.get("why") or "")
        if why == "none":
            card.append("这一轮：一帧没渲（内容没变）")
        elif int(rnd.get("start_frames") or 0) > 0:
            card.append("这一轮：续渲自第 %s 帧（省 %s%%）"
                        % (rnd.get("start_frames"), rnd.get("saved_pct")))
        else:
            card.append("这一轮：整段重造（%s）" % (rnd.get("note") or why or "没有可复用的前缀"))
    else:
        card.append("这一轮：还没有渲染账")
    if rounds:
        # P104：判不了的点数挂在最后一行，卡片不多条数——一眼能看到的还是四行。
        # P105：这一趟 0 个但历史有过，就写"0 个（历史 N）"，别让"0"被读成"从来没有"。
        if unclear:
            _utail = " · 判不了 %d 个" % len(unclear)
        elif unclear_hist:
            _utail = " · 判不了 0 个（历史 %d）" % len(unclear_hist)
        else:
            _utail = ""
        card.append("门开过 %d 轮 · 画帧内核 %s%s"
                    % (rounds, (scene_sig[:6] or "—"), _utail))

    md = []
    md.append("# CODEV · %s" % (edit.get("title") or "未命名"))
    md.append("")
    md.append("## 卡片")
    md.append("")
    for line in card:
        md.append("- " + line)
    md.append("")

    md.append("## 概览")
    md.append("")
    md.append("| 项 | 值 |")
    md.append("|---|---|")
    md.append("| 画幅 / 帧率 | %s · %dfps |" % (edit.get("ar") or "—", fps))
    md.append("| 时长 / 帧数 | %s · %d 帧（账上 %d） |"
              % (_fmt_sec(total), int(fmeta.get("frames") or 0),
                 int(fmeta.get("expect") or 0)))
    md.append("| 成片 | %s · %s · %s |" % (final_name, _fmt_mb(mp4_bytes), _fmt_sec(mp4_sec)))
    md.append("| 真渲 / 复制 | %s / %s |" % (rendered if rendered is not None else "—",
                                          copied if copied is not None else "—"))
    # P106：这一轮省了多少（卡片的第三行）和"这条片子一共烧了多少"是两件事。
    # 改了四十多轮的任务，每一轮单看都便宜，加起来才是代价。
    if cum.get("rounds"):
        _cpct = ("，真渲占 %s%%" % cum["pct"]) if cum.get("pct") is not None else ""
        md.append("| 累计渲 | %d 轮里真渲 %d 帧 / 复用 %d 帧%s |"
                  % (cum["rounds"], cum["rendered"], cum["copied"], _cpct))
        # P107：三段拆开——真渲 / 续渲继承 / 一帧没渲的轮。
        # 只写两段，读的人会把"复用"全当成"省下来的"，其实还有整轮没进渲染的。
        if cum.get("no_render_n"):
            md.append("| 累计渲（三段） | 真渲 %d 帧 · 续渲继承 %d 帧 · %d 轮一帧没渲（第 %s 轮） |"
                      % (cum["rendered"], cum["copied"], cum["no_render_n"],
                         "、".join(str(x) for x in cum["no_render"][:12])
                         + ("…" if cum["no_render_n"] > 12 else "")))
        elif cum.get("rounds_total"):
            md.append("| 累计渲（三段） | 真渲 %d 帧 · 续渲继承 %d 帧 · 没有一帧没渲的轮 |"
                      % (cum["rendered"], cum["copied"]))
        # P108：相加得到的两个数是"工作量"，不是"这条片子被覆盖了多少"。
        # 三轮各 465 帧相加 1395 帧，可整段只有 465 帧——不写清会被当成覆盖了三遍。
        if cum.get("span"):
            md.append("| 按帧号去重 | 整段 %d 帧 · 真算过 %d 帧 · 曾被续渲继承 %d 帧 |"
                      % (cum["span"], cum.get("rendered_span") or 0,
                         cum.get("copied_span") or 0))
        # P110："算过"是累计的，不是"现在还作数"。四十几轮的任务里，有些帧可能只在
        # 第一轮算过，之后就再没被真算过——这里按帧给最后一次真算的时刻。
        if _cw.get("frames"):
            md.append("| 覆盖到什么时候 | %s |" % _cover_when_text(_cw))
        # P111：整段那句看不出"我改过的那一镜重算了没有"，按镜再给一行。
        if _cbs.get("rows"):
            md.append("| 每镜最后一算 | %s |" % _cover_by_shot_text(_cbs))
    md.append("| 画帧内核 | `%s` |" % (scene_sig or "—"))
    md.append("| 门 | %d 轮 · 最近一次出口 %s |" % (rounds, gate.get("exit") or "—"))
    # P104：抽点上限——镜头多了会按比例压，压到下限还超就照实写。
    _cap = fmeta.get("probe_cap") or {}
    if isinstance(_cap, dict) and _cap.get("max"):
        _capw = ("上限 %d · 实际 %d" % (_cap.get("max"), _cap.get("total") or 0))
        _fl = int(_cap.get("floor_to") or 2)
        if _cap.get("floor"):
            _capw += "（镜头太多，已压到每镜 %d 点的下限，仍超）" % _fl
        elif _cap.get("capped"):
            _capw += "（按上限压过%s）" % ("，已降到每镜 1 点" if _fl == 1 else "")
        md.append("| 抽点上限 | %s |" % _capw)
    if cj:
        md.append("| 接触表 | %s 镜拼 %s×%s · 最小差 %s |"
                  % (cj.get("shots"), cj.get("cols"), cj.get("rows"), cj.get("min_dist")))
    md.append("")

    # P108：缺账的那几轮当时在干什么。点了名，下一句一定问"那几轮呢"。
    # P110：每轮再挂一句"门当时是怎么退的"，和推断对一遍。
    _gaps = _gap_detail(_events, (cum or {}).get("no_render") or [], _gate_exits(out))
    if _gaps:
        md.append("### 缺账的那几轮当时在干什么")
        md.append("")
        for g in _gaps[:24]:
            _at = _fmt_at(g.get("last")) if g.get("last") else "—"
            _gs = ("　推断：%s" % g["guess"]) if g.get("guess") else ""
            md.append("- 第 %d 轮：%s（最近一条 %s）%s" % (g["round"], _gap_text(g), _at, _gs))
            if g.get("exit_check"):
                md.append("  对账：%s。" % g["exit_check"])
        if len(_gaps) > 24:
            md.append("- 另 %d 轮从略" % (len(_gaps) - 24))
        md.append("")

    md.append("## 时间线")
    md.append("")
    md.append("| 镜 | 类型 | 时长 | 帧区间 | 抽点 | 改表 |")
    md.append("|---|---|---|---|---|---|")
    for r in rows:
        _cn = pn.get(r["shot"], 0)
        md.append("| %d | %s | %s | %d–%d | %d（步长 %d） | %s |"
                  % (r["shot"], r["type"], _fmt_sec(r["dur"]), r["f0"],
                     max(r["f0"], r["f1"] - 1), r["probes"], r["step"],
                     ("%d 次" % _cn) if _cn else "—"))
    md.append("")

    md.append("## 每镜")
    md.append("")
    for i, sh in enumerate(shots):
        r = rows[i] if i < len(rows) else {"shot": i + 1, "f0": 0, "f1": 0, "frames": 0}
        md.append("### 第 %d 镜 · %s" % (i + 1, sh.get("type") or ""))
        md.append("")
        for line in _shot_lines(sh, r, pn.get(i + 1, 0), plast.get(i + 1, ""),
                                pdet.get(i + 1) if pdet.get(i + 1) else {"n": 0}):
            md.append(line)
        md.append("")

    # P104：判不了的点单列一节。以前只在页面上摆，导出给别人看的时候就没这份证据了。
    # P105：拆成"这一趟"和"历史上判不了过的"，否则"这一趟没有"会被读成"从来没有"。
    md.append("## 判不了")
    md.append("")
    md.append("### 这一趟")
    md.append("")
    if unclear:
        md.append("这一趟（%s 那次渲染）有 %d 个点判不了——那几帧基本同色，"
                  "指纹算两次都可能不同，所以不按「对」算，也不按「错」算："
                  % (rnd.get("at") or "最近", len(unclear)))
        md.append("")
        for c in unclear:
            _g = "—" if c.get("grad") is None else c["grad"]
            md.append("- 第 %d 帧（结构度 %s）：%s" % (c["idx"], _g, c.get("why") or "同色区域太多"))
        md.append("")
        md.append("这几帧中间到底换没换，得人眼看一遍第 %s 帧。"
                  % "、".join(str(c["idx"]) for c in unclear[:6]))
    else:
        md.append("这一趟没有判不了的点：比过的每一帧结构度都过线，指纹可信。")
    md.append("")
    md.append("### 历史上判不了过的")
    md.append("")
    _cmap = {}
    if unclear_hist:
        _cov_n = sum(1 for c in unclear_hist
                     if (cover.get(c["idx"]) or {}).get("state") == "covered")
        _alive_n = sum(1 for c in unclear_hist
                       if (cover.get(c["idx"]) or {}).get("state") == "alive")
        _gone_n = len(unclear_hist) - _cov_n - _alive_n
        _covw = ""
        if _cov_n or _alive_n or _gone_n:
            _bits = []
            if _cov_n:
                _bits.append("%d 个已被后面的重造盖掉" % _cov_n)
            if _alive_n:
                _bits.append("%d 个现在还是同色" % _alive_n)
            if _gone_n:
                _bits.append("%d 个盘上已经没有这一帧" % _gone_n)
            _covw = "；按现在的帧看：" + "、".join(_bits)
        md.append("往前翻还有 %d 个点曾经判不了（已经不在这一趟里，但别当成没发生过）%s："
                  % (len(unclear_hist), _covw))
        # P110：留档审计——哪几帧有旧图、哪几帧只有结构度这个数，一次数清。
        _atx = _archive_text(_ada)
        if _atx:
            md.append("")
            md.append(_atx)
        # P111：把这些旧档一次摆成附表，不用一个个点开并排图。
        # P112：**引用图片前先确认盘上真有这张图**。`_archive_sheet` 存图失败时返回空字典，
        # 但那只是"没 dict"；真正的坑是它返回了 dict、`file` 也写了，`im.save` 却抛了异常
        # 被吞掉——报告里就留下一个裂图链接，看的人以为图在、只是加载慢。
        if _sheet.get("file"):
            _sheet_path = out / str(_sheet["file"])
            if not _sheet_path.is_file():
                md.append("")
                md.append("附表没画出来（存图失败，`%s` 不在产出目录里）——这一段只有上面的表，没有图。"
                          % _sheet["file"])
            else:
                md.append("")
                md.append("![历史判不了的点一览](%s)" % _sheet["file"])
                if int(_sheet.get("drawn") or 0) < int(_sheet.get("total") or 0):
                    md.append("附表只画了前 %d 个点（共 %d 个），剩下的按帧号看上面逐条。"
                              % (int(_sheet["drawn"]), int(_sheet["total"])))
        md.append("")
        for c in unclear_hist:
            _g = "—" if c.get("grad") is None else c["grad"]
            _rs = ("第 %s 轮" % "、".join(str(x) for x in c["rounds"])) if c.get("rounds") \
                else "某一轮"
            # P106：这个点现在还坏不坏。只写"曾经判不了"，读的人没法判断该不该担心。
            _cv = _cover_text(cover.get(c["idx"]))
            _cg = (cover.get(c["idx"]) or {}).get("grad")
            # P107：「当时 vs 现在」并排图。只有改表动过、留下旧快照的那一帧才有左图。
            _cmp = _cover_compare(out, c["idx"], str(fmeta.get("ext") or "jpg"),
                                  cur_grad=_cg, old_grad=c.get("grad"))
            if _cmp:
                _srcf = _cover_src_of_frame(out, c["idx"])
                _cmap[str(c["idx"])] = {"file": _cmp, "old": c.get("grad"), "now": _cg,
                                        "src": _srcf.get("text") or "",
                                        "ver": _srcf.get("ver"),
                                        "first": bool(_srcf.get("first"))}
            md.append("- 第 %d 帧（结构度 %s）：%s 出现在%s，最近一次 %s%s"
                      % (c["idx"], _g, (c.get("why") or "同色区域太多") + "。",
                         _rs, _fmt_at(c.get("last")),
                         ("；" + _cv) if _cv else ""))
            if _cmp:
                # P109：并排图左边那份，说清是"第一次"还是"第 N 版"——两种都叫"当时"，可信度不一样。
                _srcf = _cover_src_of_frame(out, c["idx"])
                md.append("  左图这一份是：%s" % (_srcf.get("text") or "旧档（版本不明）"))
                md.append("  ![第 %d 帧 当时 vs 现在](%s)" % (c["idx"], _cmp))
            else:
                md.append("  （这一帧当时的图没留档——改表重采时只给被重采的那一帧留旧快照，"
                          "所以这里只有结构度这个数，不拿现在的图冒充当时）")
    else:
        md.append("往前翻也没有：这条片子还没有哪一帧被判不了过。")
    md.append("")

    # P107：并排图清单落盘，页面读这一份摆缩略图（不自己去猜文件名）。
    try:
        (out / "cover_compare.json").write_text(
            json.dumps({"frames": _cmap}, ensure_ascii=False, indent=2),
            encoding="utf-8")
    except Exception:
        pass

    # P110：留档审计与覆盖时刻各落一份小文件，页面直接读（它不该为此再扫一遍目录）。
    try:
        (out / "archive_audit.json").write_text(
            json.dumps(_ada, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass
    try:
        (out / "cover_when.json").write_text(
            json.dumps(_cw, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass
    # P111：按镜的最后一次真算，与留档附表清单。
    try:
        (out / "cover_by_shot.json").write_text(
            json.dumps(_cbs, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass
    try:
        (out / "archive_sheet.json").write_text(
            json.dumps(_sheet, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass

    md.append("---")
    md.append("")
    md.append("这份索引由代码生成，不手改。上层文档与页面都读这一份，避免同一件事两个说法。")
    md.append("")
    body = "\n".join(md)
    return body, card
