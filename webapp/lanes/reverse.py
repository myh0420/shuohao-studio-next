#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""lane=reverse：拆片分析（只读支路）。

只进来一条参考片，只出去两份 JSON（+ 一张接触表），**不出成片、不调任何模型**。

  R1 探测切片  scripts/reverse_probe.py  → probe.json（切点/镜长/响度/静音/语速）
  R3 节奏画像  scripts/pace_baseline.py  → pace_baseline.json（talk 能直接用的旋钮）

输入怎么来：优先 cfg.reverse_src；没有就用 input.txt 的第一行（前端把路径填在同一个输入框里）。
字幕怎么来：cfg.reverse_ass 显式给；否则自动找参考片同名字幕（E01.mp4 → E01.ass / E01.srt），
            都找不到就跳过语速项（cps 记 null，不硬编一个假数）。
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

from pipeline import Step

SCRIPTS_DIR = Path(__file__).resolve().parent.parent.parent / "scripts"
_VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".flv", ".ts"}
_SUB_EXT = (".ass", ".ssa", ".srt")


def _json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


# ── 产物验真（P12）────────────────────────────────────────────────────────
# 拆片支路的两份产物都是"最后一次性 write_text 落盘"的 JSON，所以中断会留下
# 两种坏形状：① 写了一半（size>0 但 json.loads 炸）；② 内容自洽但**量的是
# 另一条片**（参考片在同一路径被重新导出，probe.json 比它旧）。
# 只看"文件在、非空"就 skip，会把这两种都当成成品接着用：R2 拿坏 probe 报错、
# 或者画像还是上一部片的镜长/语速，talk 拿去当模板出片。
# 判据因此分三档（与 talk 的 _probe_video 同款思路）：
#   文件不在 → 不存在；读不出/不自洽/对不上当前片 → 坏；全部通过 → 可用。
_PROBE_KEYS = ("media", "shots", "shot_stats", "cut_sources")
_ADVICE_KEYS = ("min_shot", "max_shot", "lufs_target")


def _json_doc(path):
    """读一份 JSON：返回 (dict|None, 原因)。空文件/坏 JSON 都算读不出来。"""
    p = Path(path)
    if not p.is_file():
        return None, "文件不存在"
    if p.stat().st_size <= 0:
        return None, "文件是空的"
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        return None, "读不出来（%s，多半是写到一半被中断）" % str(e)[:80]
    if not isinstance(doc, dict):
        return None, "顶层不是对象"
    return doc, ""


def _same_path(a, b):
    try:
        return Path(str(a)).resolve() == Path(str(b)).resolve()
    except Exception:
        return False


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None          # NaN 也当没有


_FFPROBE_EXE = None


def _ffprobe_exe():
    global _FFPROBE_EXE
    if _FFPROBE_EXE is None:
        # P168：走 media.base 的全局缓存。裸 which 一次 1.1–1.3 秒（PATH×PATHEXT 全遍历、
        # 7756 次 exists），而 ffprobe 的路径整个进程只需要一份答案。
        try:
            from media.base import which_cached as _which
        except Exception:            # noqa: BLE001  拿不到缓存就用原生，行为不变
            import shutil as _sh
            def _which(name):
                return _sh.which(name)
        _FFPROBE_EXE = _which("ffprobe") or ""
    return _FFPROBE_EXE or None


def _src_media(path):
    """量当前参考片的形状：{"w","h","fps","total_sec"}；没装 ffprobe / 读不出返回 None。"""
    exe = _ffprobe_exe()
    if not exe:
        return None
    try:
        r = subprocess.run(
            [exe, "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height,r_frame_rate",
             "-show_entries", "format=duration", "-of", "json", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=60)
        d = json.loads(r.stdout or "{}")
        st = (d.get("streams") or [{}])[0] or {}
        num, _, den = str(st.get("r_frame_rate") or "0/1").partition("/")
        fps = (float(num) / float(den)) if float(den or 0) else 0.0
        return {"w": int(st.get("width") or 0), "h": int(st.get("height") or 0),
                "fps": fps,
                "total_sec": float((d.get("format") or {}).get("duration") or 0)}
    except Exception:
        return None


def probe_ok(path, src=None, want_scene=None):
    """probe.json 能不能沿用：返回 (ok, 说明/原因)。src 给了就核对"量的是这条片"。

    want_scene 给了就核对"这份切点是不是按这次要的灵敏度算的"（P26）：
    以前灵敏度改了照样沿用旧 probe，面板还说"会沿用"——切点其实已经过时。
    """
    doc, why = _json_doc(path)
    if doc is None:
        return False, "probe.json %s" % why
    miss = [k for k in _PROBE_KEYS if not isinstance(doc.get(k), (dict, list))]
    if miss:
        return False, "probe.json 缺 %s" % "/".join(miss)
    shots = doc.get("shots") or []
    st = doc.get("shot_stats") or {}
    n = st.get("count")
    if not isinstance(n, int) or n < 1 or len(shots) != n:
        return False, "probe.json 镜数对不上（shot_stats.count=%s / shots=%d）" % (n, len(shots))
    total = _num((doc.get("media") or {}).get("total_sec"))
    if total is None or total <= 0:
        return False, "probe.json 没量出参考片时长"
    if src is not None:
        if not _same_path(doc.get("src"), src):
            return False, "probe.json 量的是另一条片（%s）" % Path(str(doc.get("src") or "?")).name
        media = doc.get("media") or {}
        try:
            cur_bytes = Path(src).stat().st_size
        except OSError:
            cur_bytes = None
        rec_bytes = doc.get("src_bytes")
        if isinstance(rec_bytes, int) and cur_bytes is not None and rec_bytes != cur_bytes:
            return False, ("参考片 %.2fMB 与 probe 记录的 %.2fMB 不一致（同路径换过内容）"
                           % (cur_bytes / 1048576.0, rec_bytes / 1048576.0))
        if not isinstance(rec_bytes, int):
            # 老 probe.json 没记字节数：先比 mtime，再用 ffprobe 量一遍形状。
            # 只靠 mtime 会漏——copy / 另存都会保留源文件时间（本轮实测踩到）。
            try:
                if Path(path).stat().st_mtime < Path(src).stat().st_mtime:
                    return False, "参考片比 probe.json 新（同路径换过内容）"
            except OSError:
                pass
            m = _src_media(src)
            if m is not None:
                t = _num(m.get("total_sec"))
                if t and abs(t - total) > 0.3:
                    return False, ("参考片时长 %.1fs 与 probe 量的 %.1fs 不一致（同路径换过内容）"
                                   % (t, total))
                if m.get("w") and media.get("w") and int(m["w"]) != int(media["w"]):
                    return False, "参考片分辨率与 probe 量的不一致（同路径换过内容）"
                f1, f2 = _num(m.get("fps")), _num(media.get("fps"))
                if f1 and f2 and abs(f1 - f2) > 0.5:
                    return False, "参考片帧率与 probe 量的不一致（同路径换过内容）"
    if want_scene is not None:
        got = _num((doc.get("params") or {}).get("scene_tau"))
        if got is None:
            return False, "probe.json 没记切镜灵敏度，确认不了这份切点是不是这次要的口径"
        if abs(float(got) - float(want_scene)) > 1e-6:
            return False, ("这份切点按 scene %.2f 算的，这次要 %.2f —— 切点会变"
                           % (float(got), float(want_scene)))
    return True, "%d 镜 / %.1fs" % (n, total)


def _meta_reusable(doc, src, want_scene):
    """旧 probe 的"元信息那半"还能不能搬：同一条片、有元信息、且只是灵敏度变了。

    这类情况不需要重跑 ffprobe / 静音 / 响度 / 字幕语速，只重切点就够（P26）。
    """
    try:
        if not (doc.get("media") or {}):
            return False
        if not _same_path(doc.get("src"), src):
            return False
        cur = Path(src).stat().st_size
        rec = doc.get("src_bytes")
        if not isinstance(rec, int) or rec != cur:
            return False
        got = _num((doc.get("params") or {}).get("scene_tau"))
        if got is None:
            return False
        return abs(float(got) - float(want_scene)) > 1e-6
    except Exception:
        return False


def _step_durs(steps):
    """这次运行每步花了多久（秒）→ {"r1": 8.0, ...}。跳过的不记。

    时间戳只有秒级精度，够用来在面板上标"大概几秒"，不够做性能分析。
    """
    out = {}
    for st in (steps or []):
        if not isinstance(st, dict):
            continue
        head = str(st.get("name") or "").split(" ")[0].lower()
        if head not in ("r1", "r2", "r3"):
            continue
        if st.get("status") in ("skip", "cancelled"):
            continue
        a, b = st.get("started_at"), st.get("finished_at")
        if not (a and b):
            continue
        try:
            d = (time.mktime(time.strptime(str(b), "%Y-%m-%d %H:%M:%S"))
                 - time.mktime(time.strptime(str(a), "%Y-%m-%d %H:%M:%S")))
        except Exception:
            continue
        out[head] = max(0.0, round(float(d), 1))
    return out


def pace_ok(path, probe_doc=None):
    """pace_baseline.json 能不能沿用：数值齐全，且与 probe.json 是同一份画像。"""
    doc, why = _json_doc(path)
    if doc is None:
        return False, "pace_baseline.json %s" % why
    ad = doc.get("advice")
    if not isinstance(ad, dict):
        return False, "pace_baseline.json 缺 advice"
    miss = [k for k in _ADVICE_KEYS if ad.get(k) is None]
    if miss:
        return False, "advice 缺 %s" % "/".join(miss)
    mn, mx = _num(ad.get("min_shot")), _num(ad.get("max_shot"))
    if mn is None or mx is None:
        return False, "advice 镜长不是数字"
    if not (0 < mn <= mx):
        return False, "advice 镜长不合理（min %.2f / max %.2f）" % (mn, mx)
    if isinstance(probe_doc, dict):
        st = probe_doc.get("shot_stats") or {}
        n = st.get("count")
        got = doc.get("shots")
        if isinstance(n, int) and isinstance(got, int) and got != n:
            return False, "画像镜数 %d 与 probe %d 对不上" % (got, n)
        t1 = _num((probe_doc.get("media") or {}).get("total_sec"))
        t2 = _num(doc.get("total_sec"))
        if t1 and t2 and abs(t1 - t2) > 1.0:
            return False, "画像时长 %.1fs 与 probe %.1fs 对不上" % (t2, t1)
    return True, "min %.2fs / max %.2fs / %s" % (mn, mx, ad.get("talk_rate") or "+0%")


# 快照一律走 lanes/snapshot.py（P20 收口）：路径、读、合并、历史都只有一份实现
from lanes import snapshot as _snap          # noqa: E402

_SNAP_DIR = _snap.SNAP_DIR


def _snap_path(ctx):
    return _snap.snap_path(ctx.output_path, getattr(ctx, "job_id", ""))


def _probe_part(doc, note="", mark="ok"):
    """probe.json → 详情页要展示的那几项（快照只存这些，不存整份报告）。"""
    doc = doc or {}
    return {
        "media": doc.get("media") or {},
        "shot_stats": doc.get("shot_stats") or {},
        "cut_sources": doc.get("cut_sources") or {},
        "cut_rate_per_10s": doc.get("cut_rate_per_10s") or [],
        "silence": doc.get("silence") or {},
        "loudness": doc.get("loudness") or {},
        "speech": doc.get("speech") or {},
        "subtitle": doc.get("subtitle") or {},
        "cuts": (doc.get("cuts") or [])[:40],
        # 只留前 40 个是给详情页列表用的，但"一共几个切点"必须单独记：
        # 否则 180s 片 51 个切点在对比里会被说成 40 个（少报）
        "cut_count": len(doc.get("cuts") or []),
        "probed_at": doc.get("probed_at") or "",
        "src": doc.get("src") or "",
        "src_bytes": doc.get("src_bytes"),
        "marks": {"r1": mark},
        "notes": {"r1": note},
    }


def _pace_part(doc, note="", mark="ok"):
    doc = doc or {}
    return {
        "pace": {
            "built_at": doc.get("built_at") or "",
            "src": doc.get("src") or "",
            "total_sec": doc.get("total_sec") or 0,
            "shots": doc.get("shots") or 0,
            "avg_shot_sec": doc.get("avg_shot_sec") or 0,
            "shot_len_p10": doc.get("shot_len_p10") or 0,
            "shot_len_p90": doc.get("shot_len_p90") or 0,
            "advice": doc.get("advice") or {},
        },
        "marks": {"r3": mark},
        "notes": {"r3": note},
    }


def _snap_merge(ctx, part):
    """把本次运行量到的数写进 <产出目录>/.snapshots/<jid>.json。

    为什么要快照：详情页原来直接读目录里的 probe.json / pace_baseline.json，
    而续跑是"同一个目录接着写"——于是打开一条老任务的详情，看到的是**后来那次**
    的数（P12 §8.2 的困惑）。按 job 存快照，详情才显示"这一次跑的"。
    失败不影响主流程（快照只是给人看的）。
    """
    body = dict(part or {})
    # 「这条是拿什么参数拆的」：重拆/对照都靠它（P17）
    try:
        req = {}
        for k in ("reverse_src", "reverse_ass", "reverse_scene", "reverse_sheet",
                  "reverse_compare", "sheet_pool"):
            val = _cfg(ctx, k, "")
            req[k] = "" if val is None else str(val)
        req["reverse_sheet_on"] = bool(_cfg(ctx, "reverse_sheet_on", True))
        req["reverse_force"] = bool(_cfg(ctx, "reverse_force", False))
        req["reverse_force_step"] = _force_step(ctx)   # P24：只点了某一步重跑时记下来
        body["req"] = req
    except Exception:
        pass
    steps = getattr(ctx, "steps", None) or [{}]
    try:
        body["durs"] = _step_durs(steps)
    except Exception:
        pass
    first = steps[0] if isinstance(steps[0], dict) else {}
    _snap.merge(ctx.output_path, getattr(ctx, "job_id", ""), body, lane="reverse",
                started_at=first.get("started_at") or "",
                resume=bool(getattr(ctx, "resume", False)))


def load_run_view(out_dir, jid, limit=8):
    """详情页的数据源：优先这条 job 自己的快照，没有才退回目录里的当前文件。

    返回 {"probe", "pace", "snapshot": bool, "runs": [...], "marks", "notes"}。
    """
    out = Path(out_dir)
    snap = _snap.read_snap(out, jid)
    used = bool(snap.get("shot_stats") or snap.get("pace"))
    if used:
        probe, pace = snap, (snap.get("pace") or {})
    else:
        probe = _json_or_empty(out / "probe.json")
        pace = _json_or_empty(out / "pace_baseline.json")
    view = {"probe": probe or {}, "pace": pace or {}, "snapshot": used,
            "runs": _snap.runs(out, current=jid, limit=limit, pick=_rev_run_fields),
            "marks": snap.get("marks") or {},
            "notes": snap.get("notes") or {}, "req": snap.get("req") or {}}
    # 和"这个目录上一次跑"比一比（P17）：镜头数 / 时长 / 切点 / 平均镜长
    try:
        from lanes import snapshot as _sn
        prev = _sn.prev_run(out, current=jid, limit=limit)
        if prev:
            cur_nums = brief_reverse(probe or {}, pace or {})
            view["diff"] = {"items": _sn.diff_nums(brief_reverse_snap(
                _json_or_empty(out / _SNAP_DIR / ("%s.json" % prev["id"]))), cur_nums, REVERSE_SPEC),
                "prev": {"jid": prev["id"], "at": prev.get("at") or ""}}
            view["diff"]["same"] = bool(view["diff"]["items"]) and all(
                it["dir"] == "flat" for it in view["diff"]["items"])
            view["diff"]["prev_jid"] = prev["id"]
        else:
            view["diff"] = {}
    except Exception:
        view["diff"] = {}
    return view


# 拆片要比的四个数：镜头 / 时长 / 切点 / 平均镜长
REVERSE_SPEC = [
    ("shots", "镜头", 0, "个", 1.0),
    ("total_sec", "时长", 2, "s", 1.0),
    ("cuts", "切点", 0, "个", 1.0),
    ("avg_shot_sec", "平均镜长", 2, "s", 1.0),
]


def brief_reverse(probe, pace):
    """这一次跑的四个数（probe/pace 都是详情页那两份结构）。"""
    probe, pace = probe or {}, pace or {}
    return {
        "shots": (probe.get("shot_stats") or {}).get("count") or pace.get("shots") or 0,
        "total_sec": (probe.get("media") or {}).get("total_sec") or pace.get("total_sec") or 0,
        "cuts": probe.get("cut_count") or len(probe.get("cuts") or []),
        "avg_shot_sec": pace.get("avg_shot_sec") or 0,
    }


def brief_reverse_snap(doc):
    """一份拆片快照 → 同样的四个数（字段名和 probe/pace 不一样，这里做翻译）。"""
    doc = doc or {}
    return {
        "shots": (doc.get("shot_stats") or {}).get("count") or (doc.get("pace") or {}).get("shots") or 0,
        "total_sec": (doc.get("media") or {}).get("total_sec")
        or (doc.get("pace") or {}).get("total_sec") or 0,
        "cuts": doc.get("cut_count") or len(doc.get("cuts") or []),
        "avg_shot_sec": (doc.get("pace") or {}).get("avg_shot_sec") or 0,
    }


def _rev_run_fields(doc, at):
    """拆片历史行要比口播多几个数（镜数在 shot_stats、时长在 media、镜长上下限在 advice）。"""
    st = doc.get("shot_stats") or {}
    pace = doc.get("pace") or {}
    ad = pace.get("advice") or {}
    return {
        "shots": st.get("count") or pace.get("shots") or 0,
        "total_sec": (doc.get("media") or {}).get("total_sec") or 0,
        "min_shot": ad.get("min_shot"),
        "max_shot": ad.get("max_shot"),
    }


def _json_or_empty(path):
    return _snap.json_or_empty(path)


def _cfg(ctx, key, default=None):
    v = (ctx.cfg or {}).get(key)
    return default if v in (None, "") else v


def _sheet_workers(ctx):
    """触表抽帧并发度 = 总池 / 这条支路的上限。

    每条 reverse 任务是**独立子进程**（`ctx.run` 起 `reverse_probe.py`），
    所以进程内信号量管不到跨任务；改成在这里把池子按上限切好发下去：
    池 4、上限 2 → 每条 2 路，两条并行合计 4 个 ffmpeg，不会互相抢到 8 个。
    （单条独占时 2 路只比 4 路慢 ~0.6s，见 docs/P7.1 §10.5）
    """
    try:
        pool = int(_cfg(ctx, "sheet_pool", 4) or 4)     # 0 / 空 → 默认 4
    except Exception:
        pool = 4
    cap = 2
    mc = _cfg(ctx, "max_concurrent_lanes", None)
    if isinstance(mc, dict):
        try:
            cap = int(mc.get("reverse", 2) or 2)
        except Exception:
            cap = 2
    return max(1, pool // max(1, cap))


def _begin(ctx, name):
    st = {"name": name, "status": "running",
          "started_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    ctx.steps.append(st)
    ctx.notify()
    return st


def _end(ctx, st, status="ok", stdout="", stderr=""):
    st["status"] = status
    st["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    if stdout:
        st["stdout"] = str(stdout)[:2000]
    if stderr:
        st["stderr"] = str(stderr)[:2000]
        if status in ("warn", "fail"):
            ctx.warnings.append("%s: %s" % (st["name"], str(stderr)[:160]))
    ctx.notify()


def resolve_src(ctx):
    """确定参考片路径：cfg 优先，其次 input.txt 第一行。返回 (Path|None, 说明)。"""
    raw = _cfg(ctx, "reverse_src", "") or ""
    if not raw:
        inlet = ctx.output_path / "input.txt"
        if inlet.exists():
            for line in inlet.read_text(encoding="utf-8", errors="replace").splitlines():
                s = line.strip().strip('"').strip("'")
                if s:
                    raw = s
                    break
    if not raw:
        return None, "没有参考片路径（config.reverse_src 与 input.txt 都为空）"
    p = Path(raw).expanduser()
    if not p.is_absolute():
        # 相对路径按项目根解析：用户在 UI 里习惯填 output/xxx.mp4
        p = (SCRIPTS_DIR.parent / p)
    if not p.exists():
        return None, "参考片不存在：%s" % p
    if p.is_dir():
        return None, "给的是目录不是文件：%s" % p
    if p.suffix.lower() not in _VIDEO_EXT:
        return None, "不是视频文件（支持 %s）：%s" % ("/".join(sorted(_VIDEO_EXT)), p.name)
    return p.resolve(), ""


def resolve_ass(ctx, src):
    """同名字幕轨：cfg 显式给 > 同目录同名 .ass/.srt > 无。"""
    raw = _cfg(ctx, "reverse_ass", "") or ""
    if raw:
        p = Path(raw).expanduser()
        if not p.is_absolute():
            p = SCRIPTS_DIR.parent / p
        return p.resolve() if p.exists() else None
    for ext in _SUB_EXT:
        cand = src.with_suffix(ext)
        if cand.exists() and cand.stat().st_size > 0:
            return cand
    return None


def _force_step(ctx):
    """「只重跑这一步」（reverse_force_step = r1 探测 / r2 接触表 / r3 画像）——P24/P25。"""
    v = _cfg(ctx, "reverse_force_step", "")
    k = str(v or "").strip().lower()
    return k if k in ("r1", "r2", "r3") else ""


# ── R1 探测切片 ───────────────────────────────────────────────────────────
def _r1_probe(ctx):
    name = "R1 探测切片"
    out = ctx.output_path / "probe.json"
    # 复用判据要拿参考片做对照，所以先解析路径（只判路径，不跑 ffmpeg）
    src, why = resolve_src(ctx)
    if src is None:
        st = _begin(ctx, name)
        _end(ctx, st, "fail", stderr=why)
        ctx.errors.append("R1 探测切片: %s" % why)
        return

    try:
        want_scene = float(_cfg(ctx, "reverse_scene", 0.30) or 0.30)
    except Exception:
        want_scene = 0.30
    redo = ""
    cut_only = ""
    if ctx.resume and not _cfg(ctx, "reverse_force", False) and _force_step(ctx) != "r1":
        ok, info = probe_ok(out, src, want_scene=want_scene)
        if ok:
            ctx.steps.append({"name": name, "status": "skip",
                              "finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                              "stderr": "probe.json 可用（%s），续跑不重算（要重算就删掉它）" % info})
            doc, _ = _json_doc(out)
            _snap_merge(ctx, _probe_part(doc, note="沿用上次 probe.json（%s）" % info,
                                         mark="skip"))
            ctx.notify()
            return
        # 有旧文件但不可用：把原因留在步骤行上，别让用户以为"续跑什么都没干"
        redo = "（未沿用上次产物：%s）" % info if out.exists() else ""
        # 只是灵敏度变了 → 元信息不用重量，只重切（P26）
        old_doc, _ = _json_doc(out)
        if old_doc is not None and _meta_reusable(old_doc, src, want_scene):
            cut_only = "（只重切点：元信息沿用上次 probe）"

    ass = resolve_ass(ctx, src)
    # P25：接触表拆成独立一步（R2），探测这一步只出 probe.json。
    # 以前一起画，于是"删了接触表"谁都不会发现——判据只看 probe.json。
    args = [sys.executable, str(SCRIPTS_DIR / "reverse_probe.py"), str(src),
            "--out", str(ctx.output_path),
            "--scene", str(_cfg(ctx, "reverse_scene", 0.30)),
            "--no-sheet"]
    if ass:
        args += ["--ass", str(ass)]
    if cut_only:
        args += ["--reuse-meta", str(out)]

    r = ctx.run(name, args, timeout=3600)
    if r is None:
        return
    # 退 0 不等于产物合格（talk 侧同类坑：ffmpeg 跳过坏输入仍退 0）。
    # 这里再验一次内容：读不出 / 镜数对不上 / 量的不是这条片，都改判 fail。
    good, info = probe_ok(out, src, want_scene=want_scene)
    if not good:
        ctx.steps[-1]["status"] = "fail"
        ctx.steps[-1]["stderr"] = ("子进程退 0 但产物不合格：%s" % info)[:2000]
        ctx.errors.append("R1 探测切片: 产物不合格（%s）" % info)
        ctx.notify()
        return
    # 把量到的东西写回步骤行：前端那一行能直接看出"这参考片什么调性"
    try:
        pr = _json(out)
        _snap_merge(ctx, _probe_part(pr, note=redo, mark="ok"))
        st = pr.get("shot_stats") or {}
        cs = pr.get("cut_sources") or {}
        ctx.steps[-1]["stdout"] = redo + cut_only + (
            "%d镜 均%.2fs(p10 %.2f/p90 %.2f) 切点scene %d+帧差 %d 静音%.0f%% 语速%s"
            % (st.get("count") or 0, st.get("avg") or 0, st.get("p10") or 0,
               st.get("p90") or 0, cs.get("scene") or 0, cs.get("diff") or 0,
               ((pr.get("silence") or {}).get("ratio") or 0) * 100,
               ("%.2f字/秒" % (pr.get("speech") or {}).get("cps"))
               if (pr.get("speech") or {}).get("cps") else "—（无字幕）"))
        ctx.notify()
        if (st.get("count") or 0) <= 1:
            ctx.warnings.append(
                "R1 探测切片: 全片只识别到 1 镜——若参考片是长镜实拍可忽略；"
                "若是图板/文字板快剪，检查 --scene 阈值与帧差门限")
        if not (pr.get("speech") or {}).get("cps"):
            ctx.warnings.append("R1 探测切片: 没有同名字幕轨，语速画像留空（cps=null）")
    except Exception as e:
        ctx.warnings.append("R1 探测切片: 报告解析失败（%s）" % e)


# ── R2 接触表 ─────────────────────────────────────────────────────────────
def _sheet_file(out):
    return Path(out) / "probe" / "contact_sheet.jpg"


def sheet_ok(out, probe_doc=None):
    """接触表能不能用：文件在、够大、而且镜表里有镜可以复核。

    原来只判 probe.json 里那个 "sheet" 字段非空——字段在、图没了也照样算有。
    现在直接看文件本身。
    """
    sp = _sheet_file(out)
    try:
        st = sp.stat()
    except OSError:
        return False, "接触表不见了：probe/contact_sheet.jpg（R2 没画）"
    if st.st_size <= 2048:
        return False, "接触表只有 %dB，像是写了一半" % st.st_size
    shots = int(((probe_doc or {}).get("shot_stats") or {}).get("count") or 0)
    if not shots:
        return False, "镜表里没有镜，接触表无从复核"
    return True, "%d 镜 / %.0fKB / %s" % (
        shots, st.st_size / 1024.0,
        time.strftime("%m-%d %H:%M", time.localtime(st.st_mtime)))


def _sheet_rec(out, probe_doc=None):
    sp = _sheet_file(out)
    try:
        st = sp.stat()
    except OSError:
        return {}
    return {"file": str(sp), "bytes": int(st.st_size),
            "at": time.strftime("%m-%d %H:%M", time.localtime(st.st_mtime)),
            "shots": int(((probe_doc or {}).get("shot_stats") or {}).get("count") or 0)}


def _sheet_part(rec, note="", mark="ok"):
    rec = rec or {}
    return {"sheet": {"file": rec.get("file") or "", "bytes": rec.get("bytes") or 0,
                      "at": rec.get("at") or "", "shots": rec.get("shots") or 0},
            "marks": {"r2": mark}, "notes": {"r2": note}}


def _r2_sheet(ctx):
    name = "R2 接触表"
    out = ctx.output_path
    probe = out / "probe.json"
    pd, pwhy = _json_doc(probe)
    if pd is None:
        st = _begin(ctx, name)
        _end(ctx, st, "fail", stderr="缺可用的 probe.json（%s）" % pwhy)
        ctx.errors.append("R2 接触表: 缺可用的 probe.json（%s）" % pwhy)
        return
    if not _cfg(ctx, "reverse_sheet_on", True):
        st = _begin(ctx, name)
        _end(ctx, st, "skip", stderr="接触表开关关着（reverse_sheet_on=false），这一步不做")
        _snap_merge(ctx, _sheet_part({}, note="接触表开关关着，没画", mark="skip"))
        ctx.notify()
        return

    redo = ""
    if ctx.resume and not _cfg(ctx, "reverse_force", False) and _force_step(ctx) != "r2":
        ok, info = sheet_ok(out, pd)
        try:
            newer = _sheet_file(out).stat().st_mtime >= probe.stat().st_mtime
        except OSError:
            newer = False
        if ok and newer:
            st = {"name": name, "status": "skip",
                  "finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                  "stderr": "接触表可用（%s）且比 probe.json 新，沿用不重画" % info}
            ctx.steps.append(st)
            _snap_merge(ctx, _sheet_part(_sheet_rec(out, pd),
                                         note="沿用上次接触表（%s）" % info, mark="skip"))
            ctx.notify()
            return
        redo = "（未沿用上次产物：%s）" % (info if not ok else "比 probe.json 旧")

    src, _why = resolve_src(ctx)
    args = [sys.executable, str(SCRIPTS_DIR / "reverse_sheet.py"), str(probe),
            "--out", str(out), "--max", str(_cfg(ctx, "reverse_sheet", 8)),
            "--workers", str(_sheet_workers(ctx))]
    if src is not None:
        args += ["--src", str(src)]
    r = ctx.run(name, args, timeout=1800)
    if r is None:
        return
    ok, info = sheet_ok(out, pd)
    if not ok:
        ctx.steps[-1]["status"] = "fail"
        ctx.steps[-1]["stderr"] = ("子进程退 0 但产物不合格：%s" % info)[:2000]
        ctx.errors.append("R2 接触表: 产物不合格（%s）" % info)
        ctx.notify()
        return
    try:
        ctx.steps[-1]["stdout"] = redo + info
        _snap_merge(ctx, _sheet_part(_sheet_rec(out, pd), note=redo, mark="ok"))
        ctx.notify()
    except Exception as e:
        ctx.warnings.append("R2 接触表: 记录失败（%s）" % e)


# ── R3 节奏画像 ───────────────────────────────────────────────────────────
def _r3_baseline(ctx):
    name = "R3 节奏画像"
    probe = ctx.output_path / "probe.json"
    out = ctx.output_path / "pace_baseline.json"
    pd, pwhy = _json_doc(probe)
    if pd is None:
        st = _begin(ctx, name)
        _end(ctx, st, "fail", stderr="缺可用的 probe.json（%s）" % pwhy)
        ctx.errors.append("R3 节奏画像: 缺可用的 probe.json（%s）" % pwhy)
        return

    redo = ""
    if (ctx.resume and out.exists() and not _cfg(ctx, "reverse_force", False)
            and _force_step(ctx) != "r3"):
        ok, info = pace_ok(out, pd)
        try:
            newer = out.stat().st_mtime >= probe.stat().st_mtime
        except OSError:
            newer = False
        if ok and newer:
            ctx.steps.append({"name": name, "status": "skip",
                              "finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                              "stderr": "pace_baseline.json 可用（%s）且比 probe.json 新，沿用不重算" % info})
            _snap_merge(ctx, _pace_part(_json_or_empty(out),
                                        note="沿用上次 pace_baseline.json（%s）" % info,
                                        mark="skip"))
            ctx.notify()
            return
        redo = "（未沿用上次产物：%s）" % (info if not ok else "比 probe.json 旧")

    args = [sys.executable, str(SCRIPTS_DIR / "pace_baseline.py"), str(probe),
            "--out", str(ctx.output_path)]
    compare = _cfg(ctx, "reverse_compare", "") or ""
    if compare:
        cp = Path(compare)
        if not cp.is_absolute():
            cp = SCRIPTS_DIR.parent / cp
        if cp.exists():
            args += ["--compare", str(cp)]
        else:
            ctx.warnings.append("R3 节奏画像: 指定的 --compare 不存在，跳过闭环比对（%s）" % cp)
    r = ctx.run(name, args, timeout=600)
    if r is None:
        return
    good, info = pace_ok(out, pd)
    if not good:
        ctx.steps[-1]["status"] = "fail"
        ctx.steps[-1]["stderr"] = ("子进程退 0 但产物不合格：%s" % info)[:2000]
        ctx.errors.append("R3 节奏画像: 产物不合格（%s）" % info)
        ctx.notify()
        return
    try:
        b = _json(out)
        _snap_merge(ctx, _pace_part(b, note=redo, mark="ok"))
        ad = b.get("advice") or {}
        ctx.steps[-1]["stdout"] = redo + (
            "min_shot %.2fs / max_shot %.2fs / rate %s / LUFS %.1f"
            % (ad.get("min_shot") or 0, ad.get("max_shot") or 0,
               ad.get("talk_rate") or "+0%", ad.get("lufs_target") or -14))
        ctx.notify()
    except Exception as e:
        ctx.warnings.append("R3 节奏画像: 报告解析失败（%s）" % e)


def checks_reverse(steps, output_path, include_delivery=False):
    """reverse 的交付自检：两份 JSON 都要**读得出来且自洽**，不认成片。

    原来只判"文件在、size>0"，于是写了一半的 probe.json 也能让这一行报
    「画像齐全」——比不报更糟（用户以为可以拿去当模板了）。
    """
    out = Path(output_path)
    if any(s.get("status") in ("cancelled", "timeout") for s in (steps or [])):
        steps.append({"name": "交付自检(拆片)", "status": "skip",
                      "stderr": "任务已取消，不判产物完整度"})
        return
    problems, facts = [], []
    ok1, info1 = probe_ok(out / "probe.json")
    if not ok1:
        problems.append(info1)
    else:
        facts.append("probe %s" % info1)
        try:
            pd = _json(out / "probe.json")
        except Exception:
            pd = None
        sok, sinfo = sheet_ok(out, pd)
        if not sok:
            problems.append(sinfo)
        else:
            facts.append("接触表 %s" % sinfo)
        ok2, info2 = pace_ok(out / "pace_baseline.json", pd)
        if not ok2:
            problems.append(info2)
        else:
            facts.append("画像 %s" % info2)
    if problems:
        steps.append({"name": "交付自检(拆片)", "status": "warn",
                      "stderr": "；".join(problems)})
    else:
        steps.append({"name": "交付自检(拆片)", "status": "ok",
                      "stdout": "画像齐全且可用：" + " · ".join(facts)})


REVERSE_PIPELINE = [
    Step("R1 探测切片", _r1_probe),
    Step("R2 接触表", _r2_sheet),
    Step("R3 节奏画像", _r3_baseline),
]

