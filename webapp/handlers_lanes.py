#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""handlers_lanes.py — 支路工作台（/lanes）的 HTTP mixin。

为什么单开一个 mixin 而不塞进 handlers_jobs：
  handlers_jobs 是 2026-11-22 由旧 if 链自动拆出来的 119KB 大文件，改动面越大回归越难控。
  支路工作台是**新增页面 + 新增只读接口**，独立成文件后 drama 的 16 步与既有详情弹窗
  一行都不用动，出问题只需要删掉 server.py 里那 4 条路由 + 注入那一行即可回滚。

提供的接口（全部只读，提交仍走既有 POST /api/run）：
  GET /lanes              支路工作台页面（static/lanes.html）
  GET /api/lanes          支路注册表（label/desc/enabled/default_cfg）
  GET /api/lanes/jobs     任务列表，?lane=talk 过滤；带口播摘要（时长/镜数/是否通过）
  GET /api/job/<id>/talk  口播明细：句级时间轴 + 分镜 + 帧图 + 成片 + 校验报告
  GET /api/job/<id>/reverse  拆片明细：probe.json + pace_baseline.json + 三联帧接触表
"""
from __future__ import annotations

import io
import fnmatch
import hashlib
import json
import os
import re
import shutil
import sys
import threading
import time
from contextlib import redirect_stdout
from pathlib import Path
from urllib.parse import quote

from server import (
    PROJECT_ROOT,
    _json_safe,
    jobs,
    jobs_lock,
    load_config,
)
# P117：写片本地的 nosplit_block.json 走同一个原子写（`.part` → replace），
# 不自己拼 open()——半截写在渲染器读到的那一刻就是"名单是空的"。
import publish  # noqa: E402
# P92：确认门的门票与状态都在运行时那本账里（和取消标记同一处），
# 不另立第三份状态，免得"页面说在等、运行时装不知道"。
import job_runtime as _jr
import detail_cache as _detaicache

LANES_PAGE_PATH = Path(__file__).resolve().parent / "static" / "lanes.html"

# 后台验片（P171）：详情页要"成片验过没有"，而验一次是 ffprobe + 黑帧检测（3.5 秒）。
# 账上没有结论时不在请求里等——排一个后台线程去量，量完照旧落盘（`.cache/final-ok`），
# 下一次刷新就命中。同一份成片只排一次队，别让用户连点两下就量两遍。
_FINAL_WARM = {"busy": set(), "lock": threading.Lock()}

# 明细整包缓存（P171）：一条 60 镜 83 句的口播明细，组装 + 序列化要 250 ms，
# 而同一份片子在一次浏览里会被反复点开（切支路、切回来、刷新、对着抄参数）。
# 只在**终态**任务上缓存：跑着的片子目录每一秒都在变，缓存会拿旧画面骗人。
def _send_detail_cached(handler, name, jid, out_dir, job, data, header=None):
    """把明细按同一套规则序列化、终态就留一份、再吐出去（P172）。

    为什么不各写一段：三条支路的明细是同一个形状，缓存、序列化、失效三件事
    都只该有一份实现。调用方只负责给出数据本身。
    """
    body = json.dumps(_json_safe(data), ensure_ascii=False, default=str).encode("utf-8")
    _st = str(job.get("status") or "")
    if _st not in ("running", "queued"):
        try:
            _detaicache.put(name, jid, _detail_sig(out_dir, job), body)
        except Exception:
            pass
    handler._send_json_bytes(body, {"X-Detail": "miss", **(header or {})})

_TL_MEMO = {}     # str(目录) -> ((目录 mtime, gate.json mtime), 图路径)


def _gate_timeline_url(out_dir):
    """门的总览图（每轮开门 / 改表 / 出口）——P172 按签名记一次。

    `codev_timeline.build_for` 一次 **42.7 ms**（读 gate 历史、按轮次算几何、再画图），
    而它只是明细里的一张图。同一个目录在一次浏览里会被问很多次（明细刷新、
    切支路再回来），每次都重算等于把 42.7 ms 摊在每一屏上。
    图是按目录缓存的，目录 mtime 或 gate.json 变了才算另一张。
    """
    d = Path(out_dir)
    try:
        st = int(d.stat().st_mtime_ns)
    except OSError:
        return ""
    try:
        gt = int((d / "gate.json").stat().st_mtime_ns)
    except OSError:
        gt = 0
    key = str(d)
    hit = _TL_MEMO.get(key)
    if hit and hit[0] == (st, gt):
        return hit[1]
    url = ""
    try:
        import codev_timeline
        _tl = codev_timeline.build_for(d)
        if _tl:
            url = _out_url(Path(_tl))
    except Exception:
        url = ""
    if len(_TL_MEMO) > 60:
        for _k in list(_TL_MEMO.keys())[:10]:
            _TL_MEMO.pop(_k, None)
    _TL_MEMO[key] = ((st, gt), url)
    return url


# 明细整包缓存（P171 起于口播，P172 收成通用）：真正的存储搬到了
# `webapp/detail_cache.py`——三条支路共用一套、按字节回收、还落一份盘，
# 这样"重启服务后第一次点开"也不用从头组装。这里只留签名怎么算。


def _detail_sig(out_dir, job):
    """这份明细的"身份"：目录 mtime + 状态 + 终态时间 + 步骤指纹。"""
    try:
        st = int(Path(out_dir).stat().st_mtime_ns)
    except OSError:
        st = 0
    fp = ",".join("%s:%s" % (s.get("name") or "", s.get("status") or "")
                  for s in (job.get("steps") or []) if isinstance(s, dict))
    return (st, str(job.get("status") or ""), str(job.get("finished_at") or ""), fp)


def _warm_final_verdict(mp4, total):
    """排一次后台验片。返回是否真的排上了（已在排就返回 False）。"""
    key = str(mp4)
    with _FINAL_WARM["lock"]:
        if key in _FINAL_WARM["busy"]:
            return False
        _FINAL_WARM["busy"].add(key)

    def _run():
        try:
            from lanes import talk as _talk
            _talk._final_ok(mp4, total)
        except Exception:                    # noqa: BLE001
            pass
        finally:
            with _FINAL_WARM["lock"]:
                _FINAL_WARM["busy"].discard(key)

    try:
        threading.Thread(target=_run, name="final-warm", daemon=True).start()
        return True
    except Exception:                        # noqa: BLE001
        with _FINAL_WARM["lock"]:
            _FINAL_WARM["busy"].discard(key)
        return False
_LANES_HTML_CACHE = {"mtime": 0.0, "text": ""}

# P50：冷成本盘点（scripts/cold_cost.py）的后台状态 + 缓存在 logs 里的最近一次结果。
# 为什么放后台线程：一轮 14 条探针要 30–60 秒，而这是 HTTP 接口——前台等着只会超时；
# 页面按下按钮后轮询这个状态就行。同一时间只允许跑一轮（再按就复用正在跑的那一轮）。
_COLD = {"state": "idle", "at": "", "ms": 0, "err": "", "result": None}
_COLD_LOCK = threading.Lock()

# P113：只重算某一镜的后台任务。同一条任务同时只许跑一趟——两趟续渲会往同一批
# 帧号写两遍，谁后写谁赢，而"谁后写"取决于线程调度，这是最难查的那种坏片。
_RERENDER_BUSY = set()
_RERENDER_LOCK = threading.Lock()


def _json_put(path, obj):
    """原子写一份小 JSON（P113）。

    写不进去不该让调用方失败——账是给人看的，片子才是产物。
    临时文件用 `.part` 再 replace：先删再换会留下"文件不存在"的空窗，
    读到那一刻的人会以为账被清了（这条踩过，见 P92 的 unlink/replace 记录）。
    """
    try:
        p = Path(path)
        tmp = p.with_suffix(p.suffix + ".part")
        tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)
    except Exception:
        pass


def _cold_cache_path():
    return Path(PROJECT_ROOT) / "logs" / "cold-cost.json"


def cold_cost_state(load_cache=True):
    """盘点状态（副本）。没跑过就顺手读一次缓存文件——页面一打开就能看到上次的结论。"""
    with _COLD_LOCK:
        st = dict(_COLD)
    if load_cache and st.get("result") is None:
        d = _read_json(_cold_cache_path(), default=None)
        if isinstance(d, dict) and d.get("items"):
            st["result"] = d
            st["at"] = st.get("at") or str(d.get("at") or "")
            if st.get("state") == "idle":
                st["state"] = "cached"
    return st


def _cold_worker():
    t0 = time.time()
    buf = io.StringIO()
    try:
        if str(Path(PROJECT_ROOT) / "scripts") not in sys.path:
            sys.path.insert(0, str(Path(PROJECT_ROOT) / "scripts"))
        import cold_cost as _CC
        dest = _cold_cache_path()
        dest.parent.mkdir(parents=True, exist_ok=True)
        with redirect_stdout(buf):
            _CC.main(["--json", str(dest)])
        d = _read_json(dest, default=None) or {}
        with _COLD_LOCK:
            _COLD.update({"state": "done" if d.get("items") else "fail",
                          "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                          "ms": round((time.time() - t0) * 1000.0, 1),
                          "err": "" if d.get("items") else "盘点没产出条目",
                          "result": d})
    except Exception as e:
        with _COLD_LOCK:
            _COLD.update({"state": "fail", "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                          "ms": round((time.time() - t0) * 1000.0, 1),
                          "err": str(e)[:300], "result": None,
                          "log": buf.getvalue()[-2000:]})


def _read_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default if default is not None else {}


def _gate_one_line(doc):
    """把门的账压成一行人话（P96）：能贴进报告、能贴进聊天，不用截图。

    "开 07:18:23 · 改 4 处（第 3 镜）· 续期 3 次 · 确认放行 · 这一轮 95.3s · 一共 161.5s"
    """
    if not isinstance(doc, dict) or not doc:
        return ""
    evs = doc.get("events") or []
    patches = [e for e in evs if e.get("ev") == "patch"]
    renews = [e for e in evs if e.get("ev") == "renew"]
    shots = []
    for e in patches:
        s = e.get("shot")
        if s is not None and s not in shots:
            shots.append(s)
    bits = []
    if doc.get("opened_at"):
        bits.append("开 %s" % str(doc["opened_at"])[11:])
    if patches:
        bits.append("改 %d 处（第 %s 镜）" % (len(patches),
                                            "、".join(str(x) for x in shots)))
    else:
        bits.append("没改表")
    bits.append("续期 %d 次" % len(renews) if renews else "没续期")
    exit_map = {"confirm": "确认放行", "timeout": "超时放行", "cancel": "取消"}
    ex = exit_map.get(str(doc.get("exit") or ""), "")
    if ex:
        bits.append(ex)
    last = evs[-1] if evs else {}
    _wt = doc.get("waited_total")
    if _wt is None:
        for e in reversed(evs):
            if e.get("waited_total") is not None:
                _wt = e["waited_total"]
                break
    if last.get("waited") is not None:
        bits.append("这一轮 %.1fs" % (float(last["waited"])))
    if _wt is not None:
        _carry = doc.get("waited_before")
        bits.append("一共 %.1fs" % float(_wt)
                    + ("（含前几轮 %.1fs）" % float(_carry or 0) if _carry else ""))
    elif doc.get("waited") is not None:
        bits.append("一共 %.1fs" % (float(doc["waited"])))
    # P99：这一趟从哪起渲 / 一帧没渲，压在人话里，一行就能看出省没省。
    rnd = next((e for e in reversed(evs) if e.get("ev") == "render"), None)
    if rnd:
        if rnd.get("why") == "none":
            bits.append("一帧没渲（内容没变）")
        elif rnd.get("why") == "prefix":
            bits.append("续渲被前缀打回整段")
        elif rnd.get("why") == "stale":
            bits.append("前缀某帧对不上，退回整段")
        elif rnd.get("why") == "scene":
            bits.append("画帧内核变了，整段重造")
        elif rnd.get("why") == "full":
            bits.append("整段重造" + ("（%s）" % rnd.get("note") if rnd.get("note") else ""))
        elif rnd.get("start_frames"):
            bits.append("续渲自第 %s 帧（省 %s%%）" % (rnd.get("start_frames"),
                                                    rnd.get("saved_pct")))
    # P100：改表时间单独报一句。它已经含在上面那个"一共"里了，但不点名就没人知道。
    _ems = _edit_span(patches)[0]
    _span = _edit_span(patches)[1]
    if _ems:
        bits.append("改表 %.1fs" % (_ems / 1000.0))
    # P101：接口耗时 vs 跨度。接口那几秒只是落盘；真正"我在改表"是从第一下到最后一下，
    # 中间那几十秒我盯着采样表看，也属于改表，不属于干等。
    if _span and _span > _ems + 500:
        bits.append("改表跨度 %.1fs" % (_span / 1000.0))
    return " · ".join(bits)


def _edit_span(patches):
    """改表花了多久：返回 `(接口耗时之和, 从第一下到最后一下的跨度)`，单位毫秒（P101）。

    两个数都得有。接口耗时只算"点下去到落盘"，跨度才算"我在改表"——中间我盯着并排图
    犹豫的那几十秒，现在被算进"纯等待"里，读起来像门很慢。
    """
    ms = 0
    times = []
    for e in patches:
        try:
            ms += int(e.get("ms") or 0)
        except (TypeError, ValueError):
            pass
        t = str(e.get("at") or "")
        if len(t) >= 19:
            try:
                times.append(time.mktime(time.strptime(t[:19], "%Y-%m-%d %H:%M:%S")))
            except Exception:
                pass
    span = 0
    if times:
        span = int(round((max(times) - min(times)) * 1000)) + ms
    else:
        # 时间戳读不出来时，沉默着给 0 会让"跨度"凭空消失；退回接口耗时，至少不为零。
        span = ms
    return ms, span


def _wait_split(evs, total_sec=None):
    """把"等门这段时间"拆成三段：等采样 / 等我改 / 等确认（P102）。

    只报一个"一共等了 258 秒"，看不清是机器慢还是我慢。三段一摆，
    哪一段在吃掉时间就是明摆着的：
    - 等采样：开门 → 第一次改表（没改表就是开门 → 确认）
    - 等我改：第一次改表 → 最后一次改表（就是 P101 那个跨度）
    - 等确认：最后一次改表（或开门）→ 确认
    - 其余：总数减掉三段。续期重算、超时、手工 reopen 都落在这里。
    """
    def _ts(e):
        t = str(e.get("at") or "")
        if len(t) < 19:
            return None
        try:
            return time.mktime(time.strptime(t[:19], "%Y-%m-%d %H:%M:%S"))
        except Exception:
            return None

    opens = [e for e in evs if e.get("ev") == "open" and _ts(e) is not None]
    patches = [e for e in evs if e.get("ev") == "patch" and _ts(e) is not None]
    ends = [e for e in evs if e.get("ev") in ("confirm", "timeout", "cancel")
            and _ts(e) is not None]
    if not opens or not ends:
        return None
    t_open = _ts(opens[-1])
    t_end = _ts(ends[-1])
    first = _ts(patches[0]) if patches else None
    last = _ts(patches[-1]) if patches else None
    sample = (first if first is not None else t_end) - t_open
    edit = (last - first) if (first is not None and last is not None) else 0.0
    confirm = t_end - (last if last is not None else t_open)
    sample, edit, confirm = (max(0.0, round(x, 1)) for x in (sample, edit, confirm))
    # P102：三段的量纲是"这一轮开门到关账的墙钟"。传进来的如果只是本轮墙钟，
    # 三段之和就等于它、其余接近 0；传历史累计就会把前几轮算成"其余"
    # （第 24 轮真机就摆出过"其余 311 秒"，其实那 311 秒是前 23 轮）。
    out = {"sample": sample, "edit": edit, "confirm": confirm}
    if total_sec is not None:
        try:
            out["other"] = round(max(0.0, float(total_sec) - sample - edit - confirm), 1)
        except (TypeError, ValueError):
            out["other"] = None
    return out


def _round_wall(doc):
    """这一轮开门到关账的墙钟秒数（P102）。没有开门/关账就返回 None。"""
    def _ts(t):
        t = str(t or "")
        if len(t) < 19:
            return None
        try:
            return time.mktime(time.strptime(t[:19], "%Y-%m-%d %H:%M:%S"))
        except Exception:
            return None

    a, b = _ts(doc.get("opened_at")), _ts(doc.get("closed_at"))
    if a is None or b is None or b < a:
        return None
    return round(b - a, 1)


_CUM_CACHE = {}


def _gate_rounds(out_dir):
    """门一共开过多少轮（P107）。取 `gate.json` 的 `round`，没有就用 `reopens_total`。

    缺账轮要点名"第几轮没渲染账"，得先有轮次总数——`1..N` 减去有 render 事件的那些。
    归档账的文件名只到 `gate.prev<N>.json`，但当前账的 `round` 是权威的累计值。
    """
    try:
        _gj = _read_json(Path(out_dir) / "gate.json", None) or {}
    except Exception:
        return 0
    if not isinstance(_gj, dict):
        return 0
    for k in ("round", "reopens_total"):
        try:
            v = int(_gj.get(k) or 0)
        except (TypeError, ValueError):
            v = 0
        if v > 0:
            return v
    return 0


def _render_cum(out_dir):
    """整条片子的累计渲账（P106）：所有轮次加起来真渲了多少帧、复用了多少帧。

    为什么要单独算：卡片那句"这一轮续渲自第 180 帧（省 38.7%）"只说这一轮，
    但一个改了四十多轮的任务，"一共烧了多少"才是代价。单轮看每一轮都便宜。

    这个接口是轮询的（页面每几秒取一次），而算它要扫当前账 + 几十份归档账，
    所以按"当前账 mtime + 归档份数"做一次轻缓存：账没变就不重算。
    """
    try:
        import codev_md
    except Exception:
        return {}
    out = Path(out_dir)
    try:
        _gp = out / "gate.json"
        sig = (_gp.stat().st_mtime if _gp.is_file() else 0.0,
               len(list(out.glob("gate.prev*.json"))))
    except Exception:
        sig = (0.0, 0)
    key = str(out)
    hit = _CUM_CACHE.get(key)
    if hit and hit[0] == sig:
        return hit[1]
    try:
        _evs = codev_md._gate_events(out)
        _ft = 0
        try:
            _fm = _read_json(out / "frames" / "frames.json", None) or {}
            _ft = int(_fm.get("frames") or 0)
        except Exception:
            _ft = 0
        cum = codev_md._cum_stats(_evs, _ft, _gate_rounds(out))
        # P110：覆盖到什么时候。按帧算最后一次真算的时刻——"算过"是累计的，
        # 不代表现在还作数；四十几轮的任务里有些帧只在第一轮算过。
        try:
            cum["cover_when"] = codev_md._cover_when(_evs, _ft)
        except Exception:
            cum["cover_when"] = {}
        # P108：点了名"哪几轮没有渲染账"，下一句一定问"那几轮在干什么"。
        # 归档账里每轮的事件都在，一次数完一起端出去，页面不用自己再翻 43 份账。
        # P110：再带上每轮门的出口，和推断对一遍（猜歪的当场能看出来）。
        try:
            cum["gap_detail"] = codev_md._gap_detail(
                _evs, cum.get("no_render") or [], codev_md._gate_exits(out))
            for _g in cum["gap_detail"]:
                _g["text"] = codev_md._gap_text(_g)
        except Exception:
            cum["gap_detail"] = []
        # P109：顺手落一份极小摘要 `cover.json`，给列表行读——
        # 列表不能为了六个字去扫 40 份归档账，这里算完就写好，一次成本两处用。
        try:
            _span = int(cum.get("span") or 0)
            _cw = cum.get("cover_when") or {}
            _cover_doc = {"span": _span,
                          "rendered_span": int(cum.get("rendered_span") or 0),
                          "copied_span": int(cum.get("copied_span") or 0),
                          "rounds": int(cum.get("rounds") or 0),
                          # P110：列表行除了"算过多少"，还要能说"最后一趟真算是什么时候"。
                          "last_at": str(_cw.get("newest") or ""),
                          "oldest_at": str(_cw.get("oldest") or ""),
                          "oldest_n": int(_cw.get("oldest_n") or 0),
                          "never": int(_cw.get("never") or 0)}
            (out / "cover.json").write_text(json.dumps(_cover_doc, ensure_ascii=False),
                                            encoding="utf-8")
            # P170：写这一份的同时登进 `.jobs/cover_index.json`。不登记的话，列表
            # 只能去 371 个目录里逐个问"你有没有 cover.json"——命中率 5%，却按 100% 付费。
            try:
                import cover_index
                cover_index.register(out, _cover_doc)
            except Exception:
                pass
        except Exception:
            pass
    except Exception:
        cum = {}
    _CUM_CACHE[key] = (sig, cum)
    return cum


def _item_tracks(out_dir):
    """一根柱改过好几次，把差量按时间连成轨迹（P108）：`{镜: [{i,k,text,n}]}`。

    页面「改表改的是什么值」那块是**逐次**记的：改四次就是四行 `0.44→0.47`、
    `0.47→0.49`……读起来像四个不相干的改动。轨迹把这四行接成 `0.44→0.47→0.49→0.51`，
    一眼看出"这一根柱是一直往上抬"。归档账也要算进来，所以走 `_gate_events`。
    """
    out = {}
    try:
        import codev_md
        pd = codev_md._patch_detail(codev_md._gate_events(Path(out_dir)))
    except Exception:
        return out
    for s, d in (pd or {}).items():
        rows = []
        for i, tr in ((d or {}).get("tracks") or {}).items():
            try:
                txt = codev_md._track_text(tr)
            except Exception:
                continue
            if not txt:
                continue
            # P109：轨迹后面跟跨度——"十分钟抬五次"和"三天回来抬五次"是两件事，
            # 只报五次看不出是哪一种。
            try:
                sp = codev_md._track_span(tr)
            except Exception:
                sp = ""
            rows.append({"i": i, "k": str(((tr[0] or {}).get("k")) or ""),
                         "text": txt, "n": len(tr), "span": sp})
        if rows:
            rows.sort(key=lambda r: r["i"])
            out[str(s)] = rows
    return out


def _gate_ledger(out_dir):
    """门的账（P94）：把 `gate.json` 压成页面要的几个数 + 最近几条事件。

    不把整份 events 原样丢给前端：一次改表就一条事件，改十次就是十条，
    页面那块地方只够说清"几点开的、改了几处、等了多久、怎么出去的"。
    """
    p = Path(out_dir) / "gate.json"
    doc = _read_json(p, None)
    if not isinstance(doc, dict) or not doc:
        return None
    evs = doc.get("events") or []
    patches = [e for e in evs if e.get("ev") == "patch"]
    renews = [e for e in evs if e.get("ev") == "renew"]
    denied = [e for e in evs if e.get("ev") == "renew_denied"]
    # P95：门会因改表续期，所以"等了多少"要分两个数说：这一轮（最近一次开门/续期
    # 之后）和从开门算起的总数。只留一个数，人看到的永远是"怎么才等 5 秒就超时了"。
    last_open = evs[-1] if evs else {}
    for e in evs:
        if e.get("ev") in ("open", "renew"):
            last_open = e
    return {
        "opened_at": doc.get("opened_at") or "",
        "closed_at": doc.get("closed_at") or "",
        "exit": doc.get("exit") or "",
        "waited": doc.get("waited"),
        "wait_sec": (evs[0].get("wait_sec") if evs else None),
        "patches": len(patches),
        # 同一个镜改三次，账上写"改 3 处（第 3 镜）"；把镜号去重，
        # 不然会读成"第 3、3、3 镜"——P95 真机的第一张截图就是这个样子。
        "patch_shots": list(dict.fromkeys(
            e.get("shot") for e in patches if e.get("shot") is not None)),
        "sample_total_ms": sum(int(e.get("ms") or 0) for e in patches),
        # P100：改表花的时间和"我在等"要分开。`waited_total` 是墙钟时间，
        # 里面含着改表那几十秒——不拆开的话，"门让我等了 308 秒"听起来像我一直干等，
        # 其实有 30 多秒是我在改表。
        # P101：`edit_span_ms` 是"从第一下改到最后一下"的跨度，比我盯着采样表犹豫的
        # 那段时间也算进来；`edit_ms` 只算接口落盘那几秒。
        "edit_ms": _edit_span(patches)[0],
        # P101：改表跨度（第一下到最后一下）。和"接口耗时"并排摆，别用一个数糊过去。
        "edit_span_ms": _edit_span(patches)[1],
        "renewals": len(renews),
        "renew_denied": len(denied),
        "since_at": last_open.get("at") or "",
        # P99：`waited` 是"这一轮从最后一次开门/续期算起"，
        # `waited_total` 是"这条片一共让我等了多久"（换账时把前几轮带过来）。
        "waited_before": doc.get("waited_before"),
        "waited_total": (doc.get("waited_total")
                         or (evs[-1].get("waited_total") if evs else None)),
        # P98：`by`（谁按的）、`start_frames/saved_pct/from_shot`（续渲省了多少帧）也要过这道闸。
        # 白名单式取字段最容易漏键——漏了以后页面和导出的账都少一截，还查不出为什么。
        # P99：`digest`（改成了什么）、`why`/`note`（为什么续渲或退回整段）同理。
        "events": [{k: e.get(k) for k in ("at", "ev", "shot", "fields", "waited",
                                          "ms", "renewals", "cmp", "cost_pct",
                                          "by", "start_frames", "saved_pct", "from_shot",
                                          "total_frames", "digest", "why", "note",
                                          # P102：迁移事件要的字段。同一件事两个出处，导出那份就少一条。
                                          # P103：`checked`/`unclear` 是前缀比点的结构化清单，
                                          # 好几条渲染事件只有最近一条非空，但白名单漏了就等于没记。
                                          "n", "notes", "checked", "unclear",
                                          "checked_count", "unclear_count", "stale_at",
                                          # P106：改的是第几根柱。漏了这个键，页面和导出的账
                                          # 都只剩"改了 items"，值一级永远说不出来。
                                          # P107：`item_delta` 是"那一根从多少改到多少"。
                                          "item_idx", "item_delta")}
                   for e in evs[-6:]],
        # P102：等待拆三段（等采样 / 等我改 / 等确认 / 其余）。
        # 分母必须是这一轮的墙钟，不能是历史累计——第 24 轮摆出过"其余 311 秒"，
        # 那 311 秒其实是前 23 轮加起来的，人点开一算三段就超了这一轮的等待。
        "wait_split": _wait_split(evs, _round_wall(doc)),
        "round_wall": _round_wall(doc),
        # 页面只摆最近 6 条（那块地方放不下十条）。但只给这 6 条，"一共记了几条"
        # 就没人说了——P95 我自己就被这 6 条骗过一次，把"截断显示"看成"事件丢了"。
        "event_count": len(evs),
        # P96：报告和复盘都要引用"几点开的门、改了几次、多久放行"。截图能看不能抄，
        # 所以后端直接给一行能贴进别处的人话，页面只负责复制。
        "one_line": _gate_one_line(doc),
    }


def _patch_impact(edit):
    """每一镜"改了会连带动几镜"（P96）。算不出来就返回空表，页面不显示那个数。"""
    try:
        import codev_plan
        return codev_plan.impact_table(edit or {})
    except Exception:
        return []


def _gate_cfg(job, key, dflt):
    """确认门两个键的取值顺序：任务自己的提交值 > 全局配置 > 默认。

    为什么不只读 job["config"]：这两键既能随提交传，也能在设置里钉成默认。
    只认提交值的话，"我在设置里开了门"在详情页就成了"没开门"，
    页面不显示按钮，人只能干等超时——P88/P89/P91 三次漏字段都是这个形状。
    """
    cfg = job.get("config") if isinstance(job.get("config"), dict) else {}
    if key in cfg:
        return cfg.get(key)
    try:
        g = load_config() or {}
        if key in g:
            return g.get(key)
    except Exception:
        pass
    return dflt


def _gate_on(job):
    v = _gate_cfg(job, "codev_gate", 0)
    if isinstance(v, bool):
        return v
    try:
        return float(v) != 0.0
    except (TypeError, ValueError):
        return str(v).strip().lower() in ("1", "true", "yes", "on")


def _gate_wait(job):
    v = _gate_cfg(job, "codev_gate_wait", 900)
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 900


_FH_META = {}        # str(frames 目录) -> (frames.json 的 mtime_ns, meta)


def _html_frame_meta(out_dir):
    """html 通道的帧表（P28）。pil 通道每个镜头有一张 frames/s0001.png；
    html 通道没有，只有 frames/html/00000.jpg 这样的一串。

    P171 两笔账都记在这里：
    1. `frames.json` 以前**每个镜头读一遍** —— 一条 60 镜的片就是 60 次小文件读盘。
       现在按它的 mtime 记一次。
    2. 缩略图要判"这一帧真的在吗"，以前是每个镜头一次 `exists()`（机械盘 1.5 ms，
       60 镜 90 ms）。现在进 memo 的时候顺手 `scandir` 一次把文件名收成集合，
       判断只在内存里做。
    """
    d = Path(out_dir) / "frames"
    fj = d / "frames.json"
    key = str(d)
    try:
        stamp = int(fj.stat().st_mtime_ns)
    except OSError:
        stamp = 0
    hit = _FH_META.get(key)
    if hit and hit[0] == stamp:
        return hit[1]
    meta = {}
    try:
        fm = json.loads(fj.read_text(encoding="utf-8"))
        if str(fm.get("mode") or "") == "html" and int(fm.get("count") or 0) > 0:
            hdir = d / "html"
            try:
                names = frozenset(e.name for e in os.scandir(hdir))
            except OSError:
                names = frozenset()
            meta = {"fps": float(fm.get("fps") or 30), "ext": str(fm.get("ext") or "jpg"),
                    "dir": hdir, "names": names}
    except Exception:
        meta = {}
    if len(_FH_META) > 60:
        for k in list(_FH_META.keys())[:10]:
            _FH_META.pop(k, None)
    _FH_META[key] = (stamp, meta)
    return meta


def _shot_thumb_url(out_dir, shot):
    """这个镜头在详情页里该显示哪张图（P28）。

    只认 shot_plan 里的 image 时，html 通道的详情写着"还没有帧图"——盘上明明有 231 张帧。
    没有 image 就按镜头入点回帧表里捡一张，捡不到才留空（前端才显示"还没有帧图"）。
    """
    if shot.get("image"):
        return _out_url(Path(shot["image"]))
    meta = _html_frame_meta(out_dir)
    if not meta:
        return ""
    # 取镜头开头 1 秒处，不取入点：入点正好是淡入的第一帧，截出来几乎全黑
    # （第一版就是这么取，缩略图看着像空板）。
    tin = float(shot.get("in") or 0)
    dur = float(shot.get("dur") or 0)
    t = tin + (min(1.0, dur / 2.0) if dur > 0 else 1.0)
    idx = int(round(t * meta["fps"]))
    name = "%05d.%s" % (idx, meta["ext"])
    cand = meta["dir"] / name
    names = meta.get("names")
    if names is not None:
        return _out_url(cand) if name in names else ""
    return _out_url(cand) if cand.exists() else ""


def _out_url(abs_path):
    """产出文件 → /api/output/<相对 PROJECT_ROOT 的路径>；不在项目内返回 ""。"""
    try:
        rel = os.path.relpath(str(abs_path), str(PROJECT_ROOT)).replace("\\", "/")
    except Exception:
        return ""
    if rel.startswith("../"):
        return ""
    return "/api/output/" + quote(rel, safe="/")


def _thumb_url(abs_path, w=320):
    """P174：同一张图的缩图地址。原图不在项目根内就给空串，前端回落原图。

    列表里 113 张封面合计 7.86 MB（最大 1.33 MB），可贴在行上的只有 100 像素；
    走这个地址拿到的是同目录的 `<名>_t<w>.webp`，由 thumbs.ensure 生成并复用。
    """
    u = _out_url(abs_path)
    if not u.startswith("/api/output/"):
        return ""
    return "/api/thumb/" + u[len("/api/output/"):] + "?w=%d" % int(w)


def _job_out_dir(job):
    out = job.get("output_dir") or ""
    if not out and job.get("output_rel"):
        out = str(PROJECT_ROOT / job["output_rel"])
    return Path(out) if out else None


# ── P134：支路自己的续跑口——每条支路"要什么材料才能照原样再跑" ──────────
# P133 只给 codev 开了一条 `/codev/rerun`，另三条支路点「↻ 续跑」仍会先撞 400
# 「这是支路任务，不能从主线重启」。这一批把材料判定抽出来：给它一条 lane、
# 一份 job.config 和一个产出目录，它就能答"这条能不能就地续跑、缺的到底是什么"。
# 抽成模块级是为了能被单测真调（不经过 HTTP），handler 只剩流程。
LANE_RERUN_LANES = ("codev", "talk", "reverse", "cut")


def _rerun_src_path(raw):
    """config 里的路径类材料 → 绝对路径。

    解析口径跟各支路自己跑时一致（reverse 相对 `scripts` 的父、cut 相对 `webapp`
    的父，两者都是项目根），所以这里统一按 PROJECT_ROOT 拼——同一份 config
    在两处解析出两个路径，是"续跑明明该跑却报源片不存在"的经典来源。
    """
    p = Path(str(raw or "").strip().strip('"')).expanduser()
    if str(p) and not p.is_absolute():
        p = Path(PROJECT_ROOT) / p
    return p


def lane_rerun_material(lane, cfg, out_dir):
    """这条任务照原样再跑一遍，材料够不够。返回 (ok, payload, why)。

    why 非空就是 409 那句话：要同时说清**缺什么**和**只能怎么补**，
    只说"不能续跑"等于让人去猜。payload 进 `rerun.json`，事后能答"当时凭什么跑"。

    老任务（P16 之前没有 req 快照）的路径可能只留在盘上：reverse 在 `probe.json.src`、
    cut 在 `plan.json` 的 `src` / `edits_raw`，所以 config 缺时退一层去盘上找。
    """
    lane = str(lane or "")
    cfg = dict(cfg or {})
    if lane not in LANE_RERUN_LANES:
        return False, {}, ("支路「%s」没有续跑口（现有：%s）"
                           % (lane or "未知", "、".join(LANE_RERUN_LANES)))
    out = Path(out_dir) if out_dir is not None else None

    if lane == "codev":
        src = str(cfg.get("codev_edit") or "").strip()
        if not src:
            return False, {}, ("这条任务没留下可重放的剪辑表（config 里没有 codev_edit），"
                               "只能回表单重提一张表")
        return True, {"what": "剪辑表", "from": "config:codev_edit",
                      "bytes": len(src.encode("utf-8"))}, ""

    if lane == "talk":
        txt = ""
        try:
            p = (out / "input.txt") if out is not None else None
            if p is not None and p.is_file():
                txt = p.read_text(encoding="utf-8")
        except Exception:
            txt = ""
        if not txt.strip():
            return False, {}, ("这条任务盘上没有口播稿（input.txt 空或不在），"
                               "只能回表单把稿子重填一次")
        return True, {"what": "口播稿", "from": "input.txt",
                      "bytes": len(txt.encode("utf-8"))}, ""

    if lane == "reverse":
        raw = str(cfg.get("reverse_src") or "").strip()
        if not raw and out is not None:
            try:
                raw = str((_read_json(out / "probe.json", {}) or {}).get("src") or "")
            except Exception:
                raw = ""
        if not raw:
            return False, {}, ("这条任务没记下参考片路径（config 里没有 reverse_src），"
                               "只能回表单重指一次")
        sp = _rerun_src_path(raw)
        if not sp.is_file():
            return False, {}, ("参考片不在了：%s（挪走或删了，就回表单重指一次）"
                               % str(sp)[-120:])
        try:
            _nb = sp.stat().st_size
        except Exception:
            _nb = 0
        return True, {"what": "参考片", "from": "config:reverse_src",
                      "path": str(sp), "bytes": _nb}, ""

    # cut：源片 + 剪辑单两样都得在，缺哪样说哪样（合成一句"材料不全"等于没说）
    raw = str(cfg.get("cut_src") or "").strip()
    edits = str(cfg.get("cut_edits") or "")
    if out is not None and (not raw or not edits.strip()):
        try:
            _plan = _read_json(out / "plan.json", {}) or {}
            if not raw:
                raw = str(_plan.get("src") or "").strip()
            if not edits.strip():
                edits = str(_plan.get("edits_raw") or "")
        except Exception:
            pass
    if not edits.strip():
        return False, {}, ("这条任务的剪辑单是空的（config 里没有 cut_edits），"
                           "只能回表单把单子重填一次")
    if not raw:
        return False, {}, ("这条任务没记下源片路径（config 里没有 cut_src），"
                           "只能回表单重指一次")
    sp = _rerun_src_path(raw)
    if not sp.is_file():
        return False, {}, ("源片不在了：%s（挪走或删了，就回表单重指一次）" % str(sp)[-120:])
    try:
        _nb = sp.stat().st_size
    except Exception:
        _nb = 0
    return True, {"what": "源片 + 剪辑单", "from": "config:cut_src+cut_edits",
                  "path": str(sp), "bytes": _nb}, ""


# ── P135：续跑尝试的回执 ────────────────────────────────────
# 原来只有"起跑成功"会在 rerun.json 里留一条；被 400/409 挡回去的那些尝试
# **一个字都不落盘**。人记得自己点过三次续跑、页面只说"材料不足"、翻目录又什么都没有，
# 于是只能靠回忆——"到底点过没有、报的什么"成了不可查的事。
# 这里给每次尝试都留一条：什么时候、放没放行、为什么、给了什么状态码。
# 环形留 20 条：这是排障账，不是审计账，多了只会把详情页撑长。
RERUN_TRY_KEEP = 20


def rerun_try_log(out_dir, ok, why="", http=0, lane="", jid="", by="", n=None):
    """往产出目录的 `rerun_try.json` 追加一条尝试回执。写不进去不算失败。"""
    if out_dir is None:
        return None
    try:
        p = Path(out_dir) / "rerun_try.json"
        hist = []
        try:
            old = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(old, list):
                hist = old
        except Exception:
            hist = []
        rec = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "ok": bool(ok),
               "http": int(http or 0), "why": str(why or "")[:200],
               "lane": str(lane or ""), "by": str(by or "")[:40]}
        if n is not None:
            rec["n"] = int(n)
        hist.append(rec)
        p.write_text(json.dumps(hist[-max(1, int(RERUN_TRY_KEEP)):],
                                ensure_ascii=False, indent=1), encoding="utf-8")
        return rec
    except Exception:
        return None


def rerun_try_read(out_dir, limit=5):
    """最近几条尝试（新的在后）。没有就返回空列表，不编。"""
    if out_dir is None:
        return []
    try:
        p = Path(out_dir) / "rerun_try.json"
        old = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(old, list):
            return []
        return [r for r in old if isinstance(r, dict)][-max(1, int(limit)):]
    except Exception:
        return []



def rerun_try_group(rows):
    """P136：把一串尝试回执折成"起了几次 / 被挡几次、都为什么"。

    为什么需要折：真机上一条失败任务被点了 6 次，详情里就是 6 行几乎一样的字
    （5 条「已起跑（第 n 次）」+ 1 条「还在跑」）。6 行里只有两条信息，
    其余四行是同一句话的第 n 次复述——列表越点越长，人反而不看了。
    折法：放行的按条数汇总（附最后一次的时刻与第几次），挡下的按原因归类。
    """
    oks, bads = [], []
    for r in (rows or []):
        if not isinstance(r, dict):
            continue
        (oks if r.get("ok") else bads).append(r)
    by_why = {}
    for r in bads:
        # 归类的键取原因开头一段：同一句话里"第 n 次"和"（running）"会变，
        # 按整句归会变成 6 个类，等于没归。
        w = str(r.get("why") or "").strip()
        key = w.split("（")[0].split("，")[0][:24] or ("HTTP %s" % (r.get("http") or "?"))
        cell = by_why.get(key) or {"why": key, "n": 0, "http": int(r.get("http") or 0),
                                   "last": "", "note": w[:120]}
        cell["n"] += 1
        cell["last"] = str(r.get("at") or cell["last"])
        if len(w) > len(cell["note"]):
            cell["note"] = w[:120]
        by_why[key] = cell
    last_ok = oks[-1] if oks else {}
    # P137：「起了几次」与「这次为什么能起」是两件事。原来结论句里塞着
    # 「第 5 次」——那是回执里的序号（同一句话重复写了几遍），不是"第几次尝试"
    # 的有效信息，混在结论里只会让人以为续跑被限了次数。这里把它剥出来单独给。
    def _why_ok(r):
        w = str((r or {}).get("why") or "").strip()
        cut = w.split("（")[0].split("，")[0][:24]
        return cut or ("HTTP %s" % ((r or {}).get("http") or "?"))
    return {
        "n": len(oks) + len(bads),
        "ok_n": len(oks),
        "bad_n": len(bads),
        "ok_last": {"at": str(last_ok.get("at") or ""),
                    "n": last_ok.get("n")},
        "ok_first_at": str((oks[0] or {}).get("at") or "") if oks else "",
        "ok_why": _why_ok(last_ok) if oks else "",
        "bad": sorted(by_why.values(), key=lambda c: -c["n"]),
    }


# ── P126：列表摘要的并行与短缓存 ────────────────────────────
# 症状：切到口播支路要等 1.4 秒（226 条），拆片 0.43 秒，而切片/剧情只有 30 毫秒。
# 差异全落在"每条任务都要读几个小 JSON"上——单条口播摘要实测 15.6ms，乘 226 条就是
# 三秒半；再叠上页面同时在拉两百多张缩略图（ThreadingHTTPServer 每请求一线程，
# GIL 互相抢），浏览器里实测涨到 2.2 秒。
# 两条都不改语义：摘要内容一个字段都不动，只是"别一条一条排队读、也别同一条连读两遍"。
_SUM_TTL = 8.0            # 秒：跑着/排队的片，摘要最多旧这么久
_SUM_TTL_DONE = 600.0     # 秒：跑完的片摘要不会再变（重跑会改目录 mtime → 签名失效）
_SUM_CACHE = {}           # (函数名, str(目录)) -> (签名, 时刻, 数据, ttl)
_SUM_LOCK = threading.Lock()
_SUM_POOL = None          # 懒建的线程池（IO 密集，核数不是瓶颈）
_SUM_WORKERS = 12
_SIG_TTL = 2.0            # 秒：同一次列表请求里同一个目录只 scandir 一次
_SIG_CACHE = {}           # str(目录) -> (签名, 时刻)

# ── P170：摘要账留在盘上 ────────────────────────────────────────────────
# 上面那份 `_SUM_CACHE` 只在进程里。服务一重启就是空的，于是"打开支路工作台"要
# 重新付一遍全量：口播 226 条实测 20.1 秒、代码视频 65 条 10.6 秒、拆片 100 条 7.5 秒。
# 而这些片的摘要九成跑完就不变了（签名 = 目录 mtime + 直接子项数）。
#
# 为什么不"每条一份文件"：P77 已经算过这笔账 —— 这台机器上一次小文件 open+read
# 要 2–4 ms，四百份就是 1.5 秒以上，"索引只是把 15 次 stat 换成 1 次读文件"，白干。
# 所以照 P77 的结论**合成一份**：`.cache/lane_sum/index.json`，一次读、全内存。
_SUM_DISK_VER = 1
_SUM_DISK_MAX = 2000       # 条目上限（全库四百多条 × 两三个函数，够）
_SUM_DISK_EVERY = 30.0     # 秒：写盘节流（请求线程里不要每批都落一次盘）
_SUM_DISK = {"doc": None, "dirty": 0, "at": 0.0, "saved": 0}

# P170：这一屏的摘要是"内存里有 / 盘上有 / 真读了一遍"各几条。
# 为什么要把这三档分开说：只报"摘要 452 毫秒"看不出该往哪修 ——
# 内存命中占多数说明缓存在工作，真算占多数说明签名一直在变（那片还在写）。
_SUM_STAT = {"mem": 0, "disk": 0, "live": 0}
_MISS = object()           # `_sum_disk_get` 的"盘上没有"哨兵（空字符串是有效值）


def _cacheable(v):
    return isinstance(v, (dict, str, int, float, bool))


def _clone(v):
    """缓存交出去的永远是复制品：调用方会拿它 update 列表项。"""
    return dict(v) if isinstance(v, dict) else v


def _sum_stat():
    return dict(_SUM_STAT)


def _sum_disk_path():
    return Path(__file__).resolve().parent / ".cache" / "lane_sum" / "index.json"


def _sum_disk_on():
    """盘上摘要账的开关（默认开）。关掉就退回"每次重启都全量重算"的老样子。"""
    return str(os.environ.get("SHUOHAO_NO_SUM_DISK", "") or "").strip().lower() \
        not in ("1", "true", "on", "yes")


def _sum_disk_load():
    """惰性读一次盘上那份账（mtime 复用，见 file_index）。"""
    doc = _SUM_DISK.get("doc")
    if doc is not None:
        return doc
    if not _sum_disk_on():
        doc = {"v": _SUM_DISK_VER, "entries": {}}
        _SUM_DISK["doc"] = doc
        return doc
    try:
        import file_index
        doc = file_index.load(_sum_disk_path(), _SUM_DISK_VER,
                              lambda: {"v": _SUM_DISK_VER, "entries": {}})
    except Exception:
        doc = {"v": _SUM_DISK_VER, "entries": {}}
    if not isinstance(doc.get("entries"), dict):
        doc["entries"] = {}
    _SUM_DISK["doc"] = doc
    return doc


def _sum_disk_get(name, out_dir, sig):
    """盘上有没有这一条、签名是否还是那个签名。命中返回数据副本，否则 `_MISS`。

    用哨兵而不是 None：稿头这类结果可能是空字符串，而"空字符串"是**有效答案**
    （这一片确实没有可读的稿头），不能跟"盘上没这条"混成一个值。
    """
    if not _sum_disk_on():
        return _MISS
    row = (_sum_disk_load().get("entries") or {}).get("%s|%s" % (name, str(out_dir)))
    if not isinstance(row, dict):
        return _MISS
    try:
        if [int(x) for x in (row.get("sig") or [])] != [int(x) for x in sig]:
            return _MISS
    except Exception:
        return _MISS
    data = row.get("data")
    if isinstance(data, dict) and "_raw" in data:
        return _clone(data.get("_raw"))
    if not isinstance(data, dict):
        return _MISS
    return _clone(data)


def _sum_disk_put(name, out_dir, sig, ttl, data):
    """把一条摘要记进内存那份盘账（不落盘，交给 `_sum_disk_flush`）。"""
    if not _sum_disk_on():
        return
    doc = _sum_disk_load()
    ent = doc.setdefault("entries", {})
    # 非 dict 的结果（稿头那种字符串）包一层 `{"_raw": …}` 再落盘：
    # 不包的话，`_sum_disk_get` 认不出它，"算过的稿头"下次照样真读一遍
    # （实测口播那边 226 条稿头每次列表都重读，正好是摘要段的一半）。
    if isinstance(data, dict):
        stored = _clone(data)
    else:
        stored = {"_raw": data}
    ent["%s|%s" % (name, str(out_dir))] = {"sig": [int(x) for x in sig],
                                          "ttl": float(ttl),
                                          "at": round(time.time(), 1),
                                          "data": stored}
    _SUM_DISK["dirty"] += 1
    if len(ent) > _SUM_DISK_MAX:
        rows = sorted(ent.items(), key=lambda kv: float((kv[1] or {}).get("at") or 0))
        for k, _ in rows[:len(ent) - _SUM_DISK_MAX]:
            ent.pop(k, None)


def _sum_disk_flush(force=False, pool=None):
    """落盘（节流）。返回是否真写了。

    节流 30 秒：一次全量列表会让 452 条摘要变成脏，每批都落一次盘（约 1MB）
    等于把省下来的读盘又还回去。所以攒着，30 秒写一次；`force=True` 用于单测。
    """
    if not _sum_disk_on():
        return False
    if not _SUM_DISK.get("dirty"):
        return False
    now = time.time()
    if not force and (now - float(_SUM_DISK.get("at") or 0)) < _SUM_DISK_EVERY:
        return False
    doc = _sum_disk_load()
    _SUM_DISK["at"] = now
    _SUM_DISK["dirty"] = 0
    # 快照：写盘期间别的线程还会往账里塞新条目，先拷一份再序列化，
    # 免得写到一半 dict 被改（写出去半条怪账）。
    snap = {"v": _SUM_DISK_VER, "entries": dict(doc.get("entries") or {})}

    def _write():
        try:
            import file_index
            if file_index.save(_sum_disk_path(), snap, _SUM_DISK_VER):
                _SUM_DISK["saved"] = int(_SUM_DISK.get("saved") or 0) + 1
                return True
        except Exception:
            pass
        # 写不成就把"脏"还回去，下一次还有机会
        _SUM_DISK["dirty"] = int(_SUM_DISK.get("dirty") or 0) + 1
        return False

    # 有低优先池就丢进去（1MB 的写不必让这次响应多等），否则就地写。
    if pool is not None and not force:
        try:
            pool.submit(_write)
            return True
        except Exception:
            pass
    return _write()


def _sum_disk_stat():
    ent = _sum_disk_load().get("entries") or {}
    return {"rows": len(ent), "dirty": int(_SUM_DISK.get("dirty") or 0),
            "saved": int(_SUM_DISK.get("saved") or 0),
            "file": str(_sum_disk_path()),
            "on": _sum_disk_on()}


def _sum_pool():
    global _SUM_POOL
    if _SUM_POOL is None:
        from concurrent.futures import ThreadPoolExecutor
        _SUM_POOL = ThreadPoolExecutor(max_workers=_SUM_WORKERS, thread_name_prefix="lanes-sum")
    return _SUM_POOL


def _dir_sig(d, ttl=None):
    """目录签名：只认目录自身的 `mtime_ns`。

    为什么只认这一样（P170 的第二个发现）：以前是 `(mtime_ns, 直接子项数)`，
    "子项数"那一半要多一次 `os.scandir` —— 452 个目录就是 452 次目录枚举，
    冷启动时要 **723 ms**（摘要那一段总共 864 ms，八成是它）。而子项数能挡的
    "删一个又建一个同名文件"这种情况，目录 mtime 一样会变（增删必改 mtime），
    所以它本来就是冗余的；真正它挡不住的那种（子目录里的文件被覆盖写）它也挡不住，
    那一类一直是由 `_sum_drop` 点名作废兜的（见 `_sum_drop` 的注释）。

    memo 记多久按这一行是什么片来定：跑完的片目录不会再变，记 10 分钟；
    跑着的照旧 2 秒（每个阶段都在改写）。
    """
    key = str(d)
    now = time.time()
    hold = _SIG_TTL if ttl is None else max(_SIG_TTL, float(ttl))
    with _SUM_LOCK:
        hit = _SIG_CACHE.get(key)
        if hit and (now - hit[1]) < (hit[2] if len(hit) > 2 else _SIG_TTL):
            return hit[0]
    try:
        sig = (int(d.stat().st_mtime_ns),)
    except OSError:
        sig = (0,)
    with _SUM_LOCK:
        _SIG_CACHE[key] = (sig, now, hold)
        if len(_SIG_CACHE) > 1200:
            for k in list(_SIG_CACHE.keys())[:200]:
                _SIG_CACHE.pop(k, None)
    return sig


def _sum_cached(name, fn, out_dir, ttl=_SUM_TTL):
    """带短缓存的摘要调用：同一目录在 TTL 内只真读一次盘。

    交出去的一律是复制品——调用方会拿它去 update 列表项，共用同一个 dict
    会让"这一条"的字段糊到"那一条"上。

    TTL 分两档：跑完的片摘要不会再变（除非重跑，而重跑会改目录 mtime → 签名失效），
    可以缓存十分钟；还在跑/排队的片每个阶段都在改写，只留 2 秒，别让列表显示旧账。

    P170：内存没命中时**再翻一次盘上那份账**（`.cache/lane_sum/index.json`）。
    这是"服务重启后第一次打开支路工作台要 20 秒"的直接解药 —— 账在盘上，
    重启不丢；签名没变就直接用，变了才真读。
    """
    if out_dir is None:
        return fn(out_dir)
    key = (name, str(out_dir))
    sig = _dir_sig(out_dir, ttl)
    now = time.time()
    with _SUM_LOCK:
        hit = _SUM_CACHE.get(key)
        if hit and hit[0] == sig and (now - hit[1]) < hit[3]:
            _SUM_STAT["mem"] += 1
            return _clone(hit[2])
    # 盘上那份：签名相等才认（跑着的片 ttl 每轮都变，签名也会变，自然不认）
    disk = _sum_disk_get(name, out_dir, sig)
    if disk is not _MISS:
        with _SUM_LOCK:
            _SUM_CACHE[key] = (sig, now, disk, ttl)
        _SUM_STAT["disk"] += 1
        return _clone(disk)
    data = fn(out_dir)
    _SUM_STAT["live"] += 1
    # P170：以前这里只收 dict，于是 `_script_head_of`（返回字符串）**从来不进缓存** ——
    # 口播/拆片每一行都挂着它，226 条就是每次列表都真读一遍 `input.txt`。
    # 一半的摘要在"算完就扔"。现在字符串/数字也照收（盘上存成 `{"_raw": …}`）。
    if _cacheable(data):
        with _SUM_LOCK:
            _SUM_CACHE[key] = (sig, now, _clone(data), ttl)
            # 缓存只留最近的一批：全库四百多条任务，1200 条够用，也不会无限涨
            if len(_SUM_CACHE) > 1200:
                for k in list(_SUM_CACHE.keys())[:200]:
                    _SUM_CACHE.pop(k, None)
        _sum_disk_put(name, out_dir, sig, ttl, data)
    return data


def _sum_many(todo, pool=None):
    """并行跑一批摘要。todo: [(key, fn, out_dir, ttl)] → {key: dict}。

    这些都是"打开一个小文件、解析 2KB JSON"的活，单条 16ms 里九成在等文件系统；
    12 路并发把 226 条从 3.6 秒压到半秒以内，语义一点不改。

    `pool` 可以换一个池：**预热必须用自己的池**。P127 实测到过这个坑——预热和
    在线请求共用一个 12 线程池时，服务刚起那一会儿预热把名额占满，首发列表的
    摘要全在排队，口播支路第一次打开实测 15.2 秒（预热跑完后再开是 544ms）。
    """
    todo = [r for r in todo if r[2] is not None]
    if not todo:
        return {}
    out = {}
    if len(todo) == 1:
        k, fn, d, _ttl = todo[0]
        out[k] = _sum_cached(fn.__name__, fn, d, _ttl)
        return out
    pool = pool or _sum_pool()
    futs = {}
    for k, fn, d, _ttl in todo:
        futs[pool.submit(_sum_cached, fn.__name__, fn, d, _ttl)] = k
    for fu, k in list(futs.items()):
        try:
            out[k] = fu.result(timeout=60)
        except Exception:
            out[k] = {}
    # P170：这一批算出来的摘要攒着，到点再落一次盘（节流 30 秒）。
    # 就地写而不是丢线程池：写成功才把"脏"清零（`_sum_disk_flush` 里回滚），
    # 派给后台线程会出现"账清了、文件没写、进程正好退出"那种假成功。
    try:
        if _SUM_DISK.get("dirty"):
            _sum_disk_flush()
    except Exception:
        pass
    return out


def _sum_drop(out_dir):
    """点名作废某个目录的摘要缓存（P136）。

    签名只认目录自身的 mtime 与直接子项数，所以"往 `final/prev/` 里写了个 pin.json"
    这种子目录里的改动不会让签名变——钉住之后十分钟内列表还按"没钉"显示，
    人会以为按钮没生效。写这类子目录里的状态文件之后，由写入方点名作废一次。
    """
    if out_dir is None:
        return 0
    s = str(out_dir)
    n = 0
    with _SUM_LOCK:
        for k in [k for k in _SUM_CACHE.keys() if k[1] == s]:
            _SUM_CACHE.pop(k, None)
            n += 1
        _SIG_CACHE.pop(s, None)
    return n


_WARM_POOL = None


def warm_sum_disk(jobs_map=None, gate=None, batch=20, cap_jobs=0):
    """P170：空闲时把"摘要账"先算一遍并落盘 —— 别让第一次打开去付全款。

    为什么要有这一步：摘要账落在盘上（`_sum_disk_*`）之后，第二次重启是免费的了，
    但**第一次**（盘上还是空的）仍旧要 20 秒。而"第一次"恰好就是装完、重启完、
    人正想打开看看的时候。所以趁页面安静，把 226 + 65 + 100 条的摘要先用低优先池
    过一遍，写完落盘；以后每一次打开都是抄账。

    `gate(i)` 每到一批问一句"现在要不要让路"（P168 那套），返回 True 就让一步。
    `cap_jobs` 只预热前 N 个任务（调试/限流用），0 = 全部。
    """
    t0 = time.time()
    if jobs_map is None:
        try:
            from server import jobs as _J
            from server import jobs_lock as _LK
            with _LK:
                jobs_map = {jid: dict(j) for jid, j in _J.items()}
        except Exception as e:                   # noqa: BLE001
            return {"error": str(e)[:160]}
    todo = []
    try:
        import lane_scope as _lsc
    except Exception:
        _lsc = None
    for jid, j in jobs_map.items():
        od = _job_out_dir(j)
        if not od:
            continue
        ttl = _sum_ttl_of(j)
        try:
            ln = _lsc.lane_of(j) if _lsc is not None else str(j.get("lane") or "")
        except Exception:
            ln = str(j.get("lane") or "")
        if ln == "talk":
            todo.append((("sum", jid), _talk_summary, od, ttl))
            todo.append((("head", jid), _script_head_of, od, ttl))
        elif ln == "codev":
            todo.append((("sum", jid), _codev_summary, od, ttl))
        elif ln == "reverse":
            todo.append((("sum", jid), _reverse_summary, od, ttl))
            todo.append((("head", jid), _script_head_of, od, ttl))
    if cap_jobs:
        todo = todo[:max(1, int(cap_jobs)) * 3]
    done = paused = 0
    for i in range(0, len(todo), batch):
        chunk = todo[i:i + batch]
        try:
            _sum_many(chunk, pool=_warm_pool())
        except Exception:
            pass
        done += len(chunk)
        if gate is not None:
            try:
                if gate(i // batch + 1):
                    paused += 1
            except Exception:
                pass
    try:
        flushed = _sum_disk_flush(force=True)
    except Exception:
        flushed = False
    return {"rows": len(todo), "done": done, "paused": paused,
            "flush": bool(flushed), "disk": _sum_disk_stat(),
            "total_ms": round((time.time() - t0) * 1000.0, 1)}


def _warm_pool():
    """预热专用的池（4 线程）：岗位少、优先级低，抢不到也不该挡住在线请求。"""
    global _WARM_POOL
    if _WARM_POOL is None:
        from concurrent.futures import ThreadPoolExecutor
        _WARM_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="lanes-warm")
    return _WARM_POOL


def _sum_ttl_of(job):
    """这一条摘要能缓存多久：跑完的片十分钟，跑着的两秒（P126）。"""
    st = str((job or {}).get("status") or "")
    return _SUM_TTL if st in ("running", "queued", "") else _SUM_TTL_DONE


def _warm_pick(ent, cap):
    """P127：预热挑哪些任务。抽成纯函数是为了能单测"限额真的生效、在跑的没被挤掉"。

    `ent` 是 `(cold, -mtime, jid, job, out_dir)` 的列表，已排序或未排序都行（这里再排一次）。
    第 1 位是**冷位**：0 在跑/排队，1 是已经跑完的。别写成 hot 位——初版就是
    `(0 if hot else 1)` 配 `if hot`，0 在 Python 里是假，"在跑的一律热"变成
    "跑完的一律热"，限额形同虚设（P127 单测当场抓出来的）。
    规则只有两条：冷位 0 的一律热；其余按"目录越新越优先"，到 cap 就停。
    返回 (picked, skipped)；picked 里的元素是 `(jid, job, out_dir, cold)`。
    """
    picked, skipped = [], 0
    for cold, negmt, jid, j, od in sorted(ent):
        if (not cold) or len(picked) < cap:
            picked.append((jid, j, od, cold))
        else:
            skipped += 1
    return picked, skipped


def _warm_pick_lanes(ent, cap, floor_each=20, weight=None):
    """P128：预热名额按支路分配（替代 P127 的"全局 120 条按时间取"）。

    为什么改：P127 的账把代价说得很清楚——全局限额之后，**成本从"每次启动"挪到了
    "每个支路第一次打开"**（reverse 首次 2304.6ms，因为它 100 条里有一批没进预热名单）。
    原因是全局按 mtime 排序取前 120 条，条数多的支路（口播 226 条）把名额占完了，
    reverse / cut 只分到零头。

    现在两条规则：
      1. 在跑/排队的一律热（它们的状态每几秒就变，正是最该热的）；
      2. 其余按支路分：每支路先保底 `floor_each` 条（按目录越新越优先），
         剩下的名额按各支路"要热的条数 × 权重"比例分（最大余数法，不用浮点比较）。
    P129 加的 `weight`：纯按条数分会让"某支路条数多但它三天没打开过"照样吃掉大半余量；
    传入 `{lane: 权重}` 后余量按"条数 × 权重"分（权重来自最近七天的访问次数，
    见 `lane_visit_weights`），保底那段不受影响——保底就是"谁冷门也不至于被饿死"。
    `ent` 的元素是 `(cold, -mtime, jid, job, out_dir, lane)`。
    返回 `(picked, skipped, stat)`；`picked` 元素是 `(jid, job, out_dir, cold, lane)`。
    """
    rows = sorted(ent)
    picked, rest = [], []
    for cold, negmt, jid, j, od, lane in rows:
        if not cold:
            picked.append((jid, j, od, cold, lane))
        else:
            rest.append((negmt, jid, j, od, lane))
    cap = max(0, int(cap))
    left = max(0, cap - len(picked))
    by = {}
    for negmt, jid, j, od, lane in rest:
        by.setdefault(lane, []).append((negmt, jid, j, od))
    for lane in by:
        by[lane].sort()
    floor_each = max(0, int(floor_each))
    quota = {lane: min(len(items), floor_each) for lane, items in by.items()}
    # 保底总和本身也可能超过 cap（比如名额只剩 5 条、保底写 20）：那就按"配额大的先砍"
    # 砍到不超过 left。单测当场抓过这一条：floor_each=30 / cap=20 时原来放出去 42 条，
    # 限额等于没生效——和 P127 那个"冷位写成热位"是同一类错（看代码像对的，数不对）。
    while sum(quota.values()) > left and any(v > 0 for v in quota.values()):
        lane = max(quota, key=lambda k: quota[k])
        quota[lane] -= 1
    used = sum(quota.values())
    extra = max(0, left - used)
    if extra > 0:
        def _w(lane):
            # 权重兜底 1.0：账里没这个支路（从没打开过）就按普通条数分。
            try:
                return max(1.0, float((weight or {}).get(lane) or 1.0))
            except (TypeError, ValueError):
                return 1.0
        mass = {lane: _w(lane) * len(items) for lane, items in by.items()}
        total_n = sum(mass.values())
        if total_n > 0:
            # 最大余数法：先给整数部分，再按余数从大到小补，最后差的按支路名字排序补，
            # 保证"分出去的名额正好等于 extra"——用浮点乘法会出现少分 1 条的情况。
            share = {}
            rema = []
            for lane, items in by.items():
                exact = extra * mass[lane] / float(total_n)
                base = int(exact)
                share[lane] = min(base, len(items) - quota[lane])
                rema.append((exact - base, lane))
            left2 = extra - sum(share.values())
            for _r, lane in sorted(rema, key=lambda x: (-x[0], x[1])):
                if left2 <= 0:
                    break
                room = len(by[lane]) - quota[lane] - share[lane]
                if room > 0:
                    share[lane] += 1
                    left2 -= 1
            for lane in share:
                quota[lane] += share[lane]
    skipped = 0
    per = {}
    for lane, items in by.items():
        take = quota.get(lane, 0)
        for i, (negmt, jid, j, od) in enumerate(items):
            if i < take:
                picked.append((jid, j, od, 1, lane))
            else:
                skipped += 1
        per[lane] = {"picked": min(take, len(items)), "all": len(items)}
        # P129：权重写进账，"为什么这个支路多分了 3 条"要能查。
        # 写的是**实际参与分配的那个权重**（下限 1.0）：单测抓过一处不一致——
        # 分配时把 -3 抬到 1.0，账里却照原样写 -3.0，同一份账上两个数对不上。
        if weight:
            try:
                per[lane]["w"] = round(max(1.0, float(weight.get(lane) or 1.0)), 2)
            except (TypeError, ValueError):
                pass
    stat = {"cap": cap, "cold": len(picked) - sum(per[l]["picked"] for l in per),
            "picked": sum(per[l]["picked"] for l in per), "skip": skipped,
            "floor_each": floor_each, "per_lane": per,
            "weighted": bool(weight)}
    return picked, skipped, stat


def list_time_verdict(doc, factor=3.0, floor_ms=300.0, need=3, per_floor=1.2):
    """P128：列表耗时有没有退化（读 `logs/list-time.json` 的历史）。

    为什么要有这条判据：P127 起每启动一次就量一遍六支路的冷/热耗时，账有了四期，
    但**没人看**——list-speed.png 是画给人看的，页面上什么都没有。而"某支路突然慢到
    三倍"是那种"不报就没人发现、发现时已经慢了一周"的事。

    口径：
      * 只看**冷**耗时（热耗时本来就是缓存的产物，受预热影响大）；
      * 历史不足 `need` 期就不判——一两期说不出"平常是多少"；
      * 中位数比均值稳：某一期赶上开机扫盘，均值会被它带偏；
      * 现在 > max(`floor_ms`, `factor` × 平常) 才算退化。`floor_ms` 是"绝对值太小就别报"
        （codev 平常 35ms，涨到 120ms 是三倍但对人没影响）。
    返回 `{at, rows:[{lane, now_ms, typical_ms, ratio, alarm}], alarms:[...]}`。
    """
    d = doc if isinstance(doc, dict) else {}
    hist = [h for h in (d.get("history") or [])
            if isinstance(h, dict) and isinstance(h.get("rows"), list)]
    now_rows = None
    if isinstance(d.get("rows"), list):
        now_rows = d.get("rows")
        at = d.get("at") or ""
    elif hist:
        now_rows = hist[-1].get("rows")
        at = hist[-1].get("at") or ""
    else:
        return {"at": "", "rows": [], "alarms": [], "need": int(need)}
    past = [h for h in hist if (h.get("at") or "") != (at or "")]
    # P132：这一期是"启动时量的"还是"定时量的"。两把尺子量出来的数不能当同一列读——
    # 启动那趟是冷启动刚过、缓存全空；定时那趟可能刚有人翻过列表、缓存还是热的。
    src = str(d.get("src") or "")
    if not src and hist:
        src = str((hist[-1] or {}).get("src") or "")
    if not past and hist:
        # 老账没有顶层 rows，只有 history：最后一期就是"现在"，前面几期才是"平常"
        past = hist[:-1]
    by_lane = {}
    for h in past:
        for r in (h.get("rows") or []):
            lane = str((r or {}).get("lane") or "")
            try:
                v = float((r or {}).get("cold_ms"))
            except (TypeError, ValueError):
                continue
            # P131：顺手把那条账的"条数"也带上。条数缺/为 0 的期次在下面只用毫秒，
            # 不当成"每条 0 毫秒"——老账没有这一列，那是**不知道**，不是"没有任务"。
            try:
                j = float((r or {}).get("jobs"))
            except (TypeError, ValueError):
                j = None
            if j is not None and j <= 0:
                j = None
            if lane and v > 0:
                by_lane.setdefault(lane, []).append((v, j))
    rows, alarms = [], []
    for r in (now_rows or []):
        lane = str((r or {}).get("lane") or "")
        if not lane:
            continue
        try:
            now = float((r or {}).get("cold_ms"))
        except (TypeError, ValueError):
            continue
        try:
            now_jobs = int((r or {}).get("jobs"))
        except (TypeError, ValueError):
            now_jobs = None
        if now_jobs is not None and now_jobs <= 0:
            now_jobs = None
        pairs = by_lane.get(lane) or []
        vals = sorted(p[0] for p in pairs)
        pers = sorted(p[0] / p[1] for p in pairs if p[1])
        item = {"lane": lane, "now_ms": round(now, 1), "typical_ms": None,
                "ratio": None, "alarm": False, "samples": len(vals),
                "now_jobs": now_jobs, "now_per": None, "typical_per": None,
                "unit": "ms", "per_samples": len(pers)}
        if len(vals) >= int(need):
            med = vals[len(vals) // 2] if len(vals) % 2 else (
                (vals[len(vals) // 2 - 1] + vals[len(vals) // 2]) / 2.0)
            item["typical_ms"] = round(med, 1)
            # P131：能按"每条多少毫秒"判就按每条判。
            # 440 条读 292 毫秒和 30 条读 292 毫秒是两回事：前者一切正常，
            # 后者是真的慢了。只在**当期和历史期都有条数**时才换尺子，
            # 换不动就老实退回绝对毫秒，并在 unit 上写明用的是哪把尺子。
            per_now = (now / now_jobs) if now_jobs else None
            if per_now is not None and len(pers) >= int(need):
                med_per = pers[len(pers) // 2] if len(pers) % 2 else (
                    (pers[len(pers) // 2 - 1] + pers[len(pers) // 2]) / 2.0)
                item["unit"] = "per_job"
                item["now_per"] = round(per_now, 3)
                item["typical_per"] = round(med_per, 3)
                item["ratio"] = round(per_now / med_per, 2) if med_per > 0 else None
                item["alarm"] = bool(per_now > max(float(per_floor), float(factor) * med_per))
            else:
                item["ratio"] = round(now / med, 2) if med > 0 else None
                item["alarm"] = bool(now > max(float(floor_ms), float(factor) * med))
            if item["alarm"]:
                alarms.append(item)
        rows.append(item)
    return {"at": at, "rows": rows, "alarms": alarms, "need": int(need),
            "factor": float(factor), "floor_ms": float(floor_ms),
            "per_floor": float(per_floor), "src": src}


# ── P129/P130：支路访问记账（预热名额的权重来源）────────────────────────────
# 预热按条数分是"按库存分"，真正该热的是**人正在打开的那个支路**。这里只记次数与末次
# 时刻，落盘节流（60 秒且攒够 1 次 / 或攒够 20 次）——这个函数走在列表请求主路径上，
# 每来一次就写一次盘会把"打开列表"自己变慢，那就成了为了快而慢。
#
# P130 两处改：
# ① 信号分两种。打开支路只是路过（列表页一进来就触发），点开某条详情才是真要干这件事，
#    所以后者按 3 条算。权重 = 1 + min(近七天"打开 + 3×点开", 6)，仍有 1–7 的天花板。
# ② 账从"累计次数"改成"逐日计数"。原来 n 是开天辟地累计的，开一年权重永远是 7，
#    "最近打开"四个字会慢慢变成"曾经打开"。现在按天记，权重只看最近 7 天，
#    30 天前的日账自动清掉（账本不该无限长）。
_VISIT_LOCK = threading.Lock()
_VISIT = {"doc": None, "dirty": 0, "t": 0.0}
_VISIT_KEEP_DAYS = 30        # 日账保留天数
_VISIT_WINDOW_DAYS = 7       # 权重只看最近这么多天
_VISIT_OPEN_WEIGHT = 3       # 点开某条 = 打开支路的 3 倍
_VISIT_MAX_BONUS = 6         # 权重上限 7


def _visit_path():
    return Path(__file__).resolve().parent.parent / "logs" / "lane-visit.json"


def _visit_today():
    return time.strftime("%Y-%m-%d")


def _visit_load():
    try:
        d = json.loads(_visit_path().read_text(encoding="utf-8"))
        return {k: v for k, v in (d.get("lanes") or {}).items() if isinstance(v, dict)}
    except Exception:
        return {}


def _visit_save(doc):
    try:
        p = _visit_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"v": 2, "lanes": doc}, ensure_ascii=False, indent=1),
                     encoding="utf-8")
    except Exception:
        pass


def _visit_trim(rec, keep_days=_VISIT_KEEP_DAYS, today=None):
    """把某支路的日账裁到最近 keep_days 天。返回同一个 dict（就地改）。"""
    days = rec.get("days")
    if not isinstance(days, dict) or not days:
        rec["days"] = {} if not isinstance(days, dict) else days
        return rec
    try:
        base = time.mktime(time.strptime(today or _visit_today(), "%Y-%m-%d"))
    except Exception:
        return rec
    cut = base - (max(1, int(keep_days)) - 1) * 86400.0
    for k in list(days.keys()):
        try:
            t = time.mktime(time.strptime(str(k), "%Y-%m-%d"))
        except Exception:
            days.pop(k, None)
            continue
        if t < cut:
            days.pop(k, None)
    return rec


def lane_visit_note(lane, kind="visit"):
    """记一次"某支路被打开"（kind=visit）或"点开了某一条"（kind=open）。

    空 lane（= 全部）不记：它不是某一条支路。
    日账形如 `{"2026-12-27": {"v": 3, "o": 1}}`；支路行上仍保留累计的 n / last，
    是给人看"这条支路一共被碰过多少次"的，权重不读它。
    """
    lane = str(lane or "").strip()
    if not lane or lane == "all":
        # 空 = 全部；"all" 是前端"全部页签"传下来的同一个意思。它不是一个支路，
        # 记进来只会让账多一行永不被预热选中的记录。
        return
    key = "o" if str(kind or "").strip().lower() == "open" else "v"
    with _VISIT_LOCK:
        doc = _VISIT["doc"]
        if doc is None:
            doc = _VISIT["doc"] = _visit_load()
        rec = doc.setdefault(lane, {})
        if not isinstance(rec.get("days"), dict):
            # 老格式（只有 n / last）：不搬那个累计数——把它塞进某一天，正是这一条要修的病。
            # 只保留"那天开过"这一个事实，从今天重新开始按天记。
            old_last = str(rec.get("last") or "")
            rec["days"] = {}
            if old_last:
                try:
                    _d = time.strftime("%Y-%m-%d", time.strptime(old_last, "%Y-%m-%d %H:%M:%S"))
                    rec["days"][_d] = {"v": 1, "o": 0}
                except Exception:
                    pass
        day = rec["days"].setdefault(_visit_today(), {"v": 0, "o": 0})
        try:
            day[key] = int(day.get(key) or 0) + 1
        except (TypeError, ValueError):
            day[key] = 1
        try:
            rec["n"] = int(rec.get("n") or 0) + 1
        except (TypeError, ValueError):
            rec["n"] = 1
        rec["last"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _visit_trim(rec)
        _VISIT["dirty"] += 1
        now = time.time()
        if _VISIT["dirty"] >= 20 or (now - (_VISIT["t"] or 0.0) >= 60.0):
            _visit_save(doc)
            _VISIT["dirty"] = 0
            _VISIT["t"] = now


def lane_visit_weights(days=None, doc=None):
    """最近 N 天（默认 7）的权重：`1 + min(打开 + 3×点开, 6)`，没碰过 = 1（不在表里）。

    上限 7：保底 20 条已经保证冷门支路不至于饿死，余量该偏向常用的，但不能偏到
    "别的支路一条都分不到"。只看窗口内的日账——超出窗口的天数不计，这正是
    "最近打开"与"曾经打开"的区别。
    """
    win = _VISIT_WINDOW_DAYS if days is None else int(days)
    if isinstance(doc, dict):
        d = doc
    else:
        # 盘上的账是节流落盘的（60 秒 / 20 次），内存里那份才是最新的。
        # 不先看内存，就会出"刚点开一条、接口报回来的权重还是旧的"这种事——
        # P130 单跑接口时就撞到了：连点两次，两次都是 4.0。
        d = _VISIT["doc"] if isinstance(_VISIT["doc"], dict) else _visit_load()
    if not isinstance(d, dict):
        return {}
    today = _visit_today()
    try:
        base = time.mktime(time.strptime(today, "%Y-%m-%d"))
    except Exception:
        return {}
    cut = base - (max(1, int(win)) - 1) * 86400.0
    out = {}
    for lane, rec in d.items():
        # 只认 dict 行。账文件的顶层还带 v / lanes 两个键，传错了（把整份 doc 当 lanes）
        # 也不该炸——单测就踩过这个，AttributeError。
        if not isinstance(rec, dict):
            continue
        days_rec = rec.get("days")
        v = o = 0
        if isinstance(days_rec, dict):
            for k, cell in days_rec.items():
                if not isinstance(cell, dict):
                    continue
                try:
                    t = time.mktime(time.strptime(str(k), "%Y-%m-%d"))
                except Exception:
                    continue
                if t < cut:
                    continue
                try:
                    v += int(cell.get("v") or 0)
                except (TypeError, ValueError):
                    pass
                try:
                    o += int(cell.get("o") or 0)
                except (TypeError, ValueError):
                    pass
        else:
            # 老格式只有 n / last：窗口内给 1.0 的底（不搬累计数，理由见 lane_visit_note）
            try:
                t = time.mktime(time.strptime(str(rec.get("last") or ""), "%Y-%m-%d %H:%M:%S"))
            except Exception:
                t = 0.0
            v = 1 if t >= cut else 0
        score = v + _VISIT_OPEN_WEIGHT * o
        if score <= 0:
            continue
        out[str(lane)] = 1.0 + min(float(_VISIT_MAX_BONUS), float(score))
    return out


def _baseline_last():
    """P131：最近一次两版并排的画质摘要（`logs/long-baseline.json`）。

    为什么不拿"这一条 run 的新片跟上一版比"：一条 run 目录里只留最后一次成片
    （`final/E01.mp4`），没有"上一版 mp4"这个位子——新片与旧片的 SSIM 缺旧片来源，
    算不出来就是算不出来，不能拿编码前后的帧图凑一个数糊上去。所以详情页挂的是
    `tests/lanes/long_baseline.py --compare` 那趟真并排（同一张表、两个参数、
    两版都留着 mp4）留下的摘要；没跑过就返回空，页面照实说"还没跑过"。
    """
    try:
        p = Path(__file__).resolve().parent.parent / "logs" / "long-baseline.json"
        d = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(d, dict):
            return {}
        rows = [r for r in (d.get("rows") or []) if isinstance(r, dict)]
        return {"ok": True, "when": d.get("when") or "",
                # doc 是跑脚本时写的绝对路，页面上不显示绝对路（也免得把本机目录带出去），
                # 只留个名字够人对上"是哪一次"。
                "src": Path(str(d.get("doc") or "")).name,
                "rows": rows}
    except Exception:
        return {}


def _median(sorted_vals):
    """有序数列的中位数（偶数个取中间两个的均值）。空数列给 None，不假装是 0。

    为什么不直接取平均：一条 3.0 秒的探针混进 15 秒级的整片里，平均值会被拉成
    12.x 秒这种"哪个都不是"的数；中位数只会说"这一档一般在 15 秒"。
    """
    try:
        vals = [float(v) for v in (sorted_vals or [])]
    except (TypeError, ValueError):
        return None
    if not vals:
        return None
    n = len(vals)
    mid = n // 2
    return vals[mid] if n % 2 else round((vals[mid - 1] + vals[mid]) / 2.0, 3)


# P139：中位数取哪一段。以前写死"近 5 条"，可桶里那条一年前的记录也算在里头——
# 换过机器、换过素材、换过编码参数之后，"这一档一般 25 秒"就可能是一年前的 25 秒。
_COST_WINS = {"n5": ("n", 5), "n10": ("n", 10), "d3": ("d", 3)}


def cost_window(win):
    """"n5" / "n10" / "d3" → (模式, 数量)。不认识的退回 n5，不抛。"""
    return _COST_WINS.get(str(win or "n5").strip().lower(), ("n", 5))


def codev_cost_doc(limit=10, path=None, win="n5", kind=""):
    """P132：服务端成本账（`logs/codev-cost.json`）的读法。

    表单里的「比上次提交」原来只认浏览器 localStorage——换浏览器、换机器就丢，
    换个人接手更是从零开始。这份账由 C6 出片成功后追加，按「清晰度档|降噪档」分桶，
    每桶只留最近 10 次（账本不该无限长，理由同访问账）。
    返回 `{"has":bool, "buckets":{key:[{at,job,sec,mb}]}, "at":..., "last":{key:{...}}}`；
    文件缺/坏一律返回空壳，页面照实说"服务端还没有这一档的记录"。

    P136：`path` 只为单测能把账指向临时文件——真账是唯一那份历史，
    验证「建议值怎么算」不该拿它来改。不传就是原来的固定路径。
    """
    try:
        p = Path(path) if path else (Path(__file__).resolve().parent.parent
                                     / "logs" / "codev-cost.json")
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        d = None
    if not isinstance(d, dict):
        return {"has": False, "buckets": {}, "at": "", "last": {}}
    b = d.get("buckets") if isinstance(d.get("buckets"), dict) else {}
    # P140：账里混着整片和试片。P133 起第三段键已经把两者分进不同的桶，但同一个桶里
    # 仍可能同时有 40 秒的整片和 1 秒的探针——"这一档一般 20 秒"到底是哪种片子的 20 秒，
    # 光看桶名分不出来。这里给一个口径开关：只算整片 / 只算试片 / 都算。
    # 老账没记 `kind` 的按 `cost_kind(sec)` 现算——那是同一把尺子（`_TRY_SEC`），不是猜。
    try:
        from lanes import codev as _ckd
        _kf = _ckd.cost_kind
    except Exception:                            # noqa: BLE001
        _kf = lambda _x: "full"                 # noqa: E731
    _kind = str(kind or "").strip().lower()
    if _kind not in ("full", "try"):
        _kind = ""
    _kcount = {}
    out = {}
    for k, arr in b.items():
        if not isinstance(arr, list):
            continue
        rows = [r for r in arr if isinstance(r, dict) and r.get("sec") is not None]
        nf = nt = 0
        for r in rows:
            kk = str(r.get("kind") or "").strip().lower() or _kf(r.get("sec"))
            if kk == "try":
                nt += 1
            else:
                nf += 1
        if rows:
            _kcount[str(k)] = {"full": nf, "try": nt}
        if _kind:
            rows = [r for r in rows
                    if (str(r.get("kind") or "").strip().lower() or _kf(r.get("sec"))) == _kind]
        if rows:
            out[str(k)] = rows[-max(1, int(limit)):]
    last = {}
    for k, rows in out.items():
        r = rows[-1]
        # P134：`last` 原来是"桶里最后一条"，噪声大——一条 3 秒探针就能把
        # 「比上次提交多 28 秒」这种结论带偏（P133 已经见过探针数污染账本）。
        # 改成**同桶最近 5 条的中位数**，并把样本数写出来：n 就是"这个数是几条算出来的"，
        # 一条时它仍是那一条（页面照旧会说"还不好比快慢"），三条时就敢给数了。
        # 最后一条的真值仍然给，放在 `newest` 里——"最近一次到底多少"和
        # "这一档一般多少"是两个问题，不能只留一个。
        # P139：取哪一段交给页面定（近 5 条 / 近 10 条 / 近 3 天）。桶里最多 10 条，
        # 所以"近 10 条"就是把桶用满；"近 3 天"会把三天前的记录剔出去——那才是
        # 真正想问的"我最近这一档一般多少"，而不是"历史上这一档一般多少"。
        _mode, _amt = cost_window(win)
        _fb = False
        if _mode == "d":
            _cut = time.time() - _amt * 86400.0
            _win = [x for x in rows
                    if (_epoch_of_at(x.get("at")) is not None
                        and float(_epoch_of_at(x.get("at"))) >= _cut)]
            if not _win:
                # 三天里一条都没有：照实报最近那一条，别拿一个月前的数糊人
                _win = rows[-1:]
                _fb = True
        else:
            _win = rows[-max(1, int(_amt)):]
        _secs = sorted(float(x.get("sec") or 0) for x in _win)
        _mbs = sorted(float(x.get("mb") or 0) for x in _win)
        last[k] = {"sec": _median(_secs), "mb": _median(_mbs),
                   "at": r.get("at") or "", "job": r.get("job") or "",
                   "n": len(_win), "rows": len(rows), "win": str(win or "n5"),
                   "win_mode": _mode, "win_n": int(_amt), "fallback": _fb,
                   "newest": {"sec": r.get("sec"), "mb": r.get("mb"),
                              "at": r.get("at") or "", "job": r.get("job") or ""}}
    # P136：逐镜比预算这一格原来只有占位符 "90"。占位符不是依据——它是上一次
    # 谁随手填的数。这一条用真跑出来的账算一个建议值：把各桶条目里记着
    # `bms`/`bn`（逐镜那一段用了多少毫秒、比了几镜）的挑出来，算「每镜多少毫秒」
    # 的中位数，再乘本桶典型镜数，就是"按你的片子，全镜比一遍大概要多少秒"。
    # 只要 1 条就给（页面写明"只 1 条真跑"）：第一次跑完就能有个数，
    # 比让人从 90 猜强；样本越攒越准，`n` 就是它的可信度。
    _ssim = {"n": 0, "ms_per_shot": None, "shots": None, "suggest": None}
    _per, _shots = [], []
    for _k, _rows in out.items():
        for _r in _rows:
            try:
                _bm = int(_r.get("bms") or 0)
                _bn = int(_r.get("bn") or 0)
            except (TypeError, ValueError):
                continue
            if _bm > 0 and _bn > 0:
                # 只认"全比了"的那种：`bn < ball` 说明中途停手（预算不够 / 超时降级），
                # 那是"用满了上限"的数，不是"一镜要多久"的数——拿它算建议值，
                # 下一次的建议会越算越小，因为建议值自己把它压下去了。
                _ball = int(_r.get("ball") or 0)
                if _ball and _bn < _ball:
                    continue
                _per.append(_bm / float(_bn))
                _shots.append(_ball or _bn)
    if _per:
        _ssim["n"] = len(_per)
        _ssim["ms_per_shot"] = round(_median(sorted(_per)), 1)
        _ssim["shots"] = _median(sorted(_shots)) if _shots else None
        _sug = (_ssim["ms_per_shot"] / 1000.0) * float(_ssim["shots"] or 1) * 1.6
        # 1.6 是余量：中位数只说"一般"，而预算是"不许超"的那条线。上界 600 秒是
        # 因为再大就等于没设（真跑 40 秒 8 镜的片子，全镜比也就几秒到十几秒）。
        _ssim["suggest"] = int(max(5.0, min(600.0, round(_sug / 5.0) * 5.0)))
    # P137：账里混着"秒数和体积对不上"的条目。中位数是拿这些条目算的——
    # 一条"25 秒的片子只记 0.002 兆"混进来，读出来的"这一档一般多少兆"就废了。
    # 这里只做体检（列出可疑项与理由），删不删由人在页面上勾。
    _bad = cost_bad_rows(out)
    # P138：P137 起"没工作号的账"改写另一本（`logs/codev-cost-test.json`）。
    # 分开之后立刻会冒出一个新问题：人试完一条片，发现真账里没有它——以为记账坏了。
    # 所以真账这边要把另一本也报出来（条数与逐条），页面上一行小字交代它去了哪儿，
    # 顺带给两个动作：全部剔掉 / 并入真账（都要二次确认）。
    _anon = cost_anon_doc(limit=40)
    # P141：另一本账里"同桶同种片子"有几条。切到「只算试片」发现空时，
    # 页面要靠它把"在哪儿、有几条"说出来——不然那句话到此为止。
    _anon_k = cost_anon_kind_counts()
    return {"has": bool(_kcount), "buckets": out, "at": d.get("at") or "", "last": last,
            "ssim": _ssim, "bad": _bad, "bad_n": len(_bad), "anon": _anon,
            # P139：把"这次用的是哪一段"一起回去，页面才不用自己猜
            "win": str(win or "n5"), "wins": sorted(_COST_WINS.keys()),
            # P140：这次只算了哪一种片子。`kind_n` 是过滤前的计数——人切到「只看试片」
            # 发现空的时候，得能看见"这一档其实有 10 条，全在整片那头"。
            "kind": _kind, "kinds": ["", "full", "try"], "kind_n": _kcount,
            # P141：同一档的另一种片子，在离线账里有几条（按桶按 kinds 分）
            "elsewhere": {"by_bucket": _anon_k,
                          "n": sum(v["full"] + v["try"] for v in _anon_k.values())}}


# P138：离线账（`logs/codev-cost-test.json`）在页面上的读法。
# 真账只认带工作号的记录；没有工作号的那些（离线跑 / 试片脚本 / 单测）现在写在这里。
# 它们照样能查——"我刚才那条试片跑了 3 秒 / 2 KB"这种事只有这里说得清。
def _cost_test_path(test_path=None):
    if test_path:
        return Path(test_path)
    return Path(__file__).resolve().parent.parent / "logs" / "codev-cost-test.json"


def cost_anon_doc(limit=40, test_path=None):
    """离线账的摘要：按桶数一遍 + 逐条（最新的在前，最多 limit 条）。不动盘。"""
    p = _cost_test_path(test_path)
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {"has": False, "n": 0, "buckets": {}, "rows": [], "file": p.name}
    if not isinstance(d, dict):
        return {"has": False, "n": 0, "buckets": {}, "rows": [], "file": p.name}
    b = d.get("buckets") if isinstance(d.get("buckets"), dict) else {}
    cnt, rows = {}, []
    for k, arr in b.items():
        if not isinstance(arr, list):
            continue
        cnt[str(k)] = len(arr)
        for r in arr:
            if not isinstance(r, dict):
                continue
            rows.append({"bucket": str(k), "at": str(r.get("at") or ""),
                         "sec": r.get("sec"), "mb": r.get("mb"),
                         "job": str(r.get("job") or "")})
    rows.sort(key=lambda x: x["at"], reverse=True)
    return {"has": bool(cnt), "n": sum(cnt.values()), "buckets": cnt,
            "rows": rows[:max(1, int(limit))], "at": d.get("at") or "", "file": p.name}


# P141：离线账按「桶 + 整片/试片」再数一遍。
# 用途只有一个：人切到「只算试片」发现真账里是空的，页面说"这一档不在这本账里"——
# 这句话到此为止，人接着要问的是"那它在哪"。那几条就在另一本账里（没工作号的那些），
# 这里提前数好，页面才能把"在哪、有几条"说出来，而不是让人自己去猜。
# 键是 `画幅|降噪|种类`（P133 起第三段），所以按前两段聚回来：
# 页面问的永远是"这一档（画幅+降噪）里整片几条、试片几条"，不是某一段键。
def cost_anon_kind_counts(test_path=None):
    """`{"画幅|降噪": {"full": n, "try": n}}`。读不动盘就返回空字典，不抛。"""
    p = _cost_test_path(test_path)
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}
    b = d.get("buckets") if isinstance(d, dict) and isinstance(d.get("buckets"), dict) else {}
    try:
        from lanes import codev as _ckd
        _kf = _ckd.cost_kind
    except Exception:                            # noqa: BLE001
        _kf = lambda _x: "full"                 # noqa: E731
    out = {}
    for k, arr in b.items():
        if not isinstance(arr, list):
            continue
        parts = str(k).split("|")
        kb = parts[2].strip().lower() if len(parts) >= 3 else ""
        base = ("|".join(parts[:2]) if len(parts) >= 3 else str(k))
        if kb in ("full", "try"):
            pass
        else:
            kb = ""
        for r in arr:
            if not isinstance(r, dict) or r.get("sec") is None:
                continue
            # 键上有种类就以键为准（P133 起的账就是这么分的）；老账没有第三段才按秒数现算
            kk = kb or str(r.get("kind") or "").strip().lower() or _kf(r.get("sec"))
            cell = out.setdefault(base, {"full": 0, "try": 0})
            if kk == "try":
                cell["try"] += 1
            else:
                cell["full"] += 1
    return {k: v for k, v in out.items() if v["full"] or v["try"]}


# P139：离线账里那一条，究竟是"哪一趟跑出来的"。
# 离线账只记了桶、时刻、秒、兆，没记工作号——于是"这条 25 秒的账是哪条片子"根本无从查起。
# 但产出目录的名字本身就带起跑时刻：`run-<epoch>-<工作号前 8 位>`。扫一层名字就能对上，
# 连 stat 都不用；对上之后再瞄一眼 final 里成片多大，人就能认出是自己的哪一条。
_RUN_DIR_RE = re.compile(r"^run-(\d{10,})-([0-9a-f]{6,})$")
_AT_FMT = "%Y-%m-%d %H:%M:%S"


def _epoch_of_at(at):
    """账里的时刻字符串 → epoch 秒。认"空格"和"T"两种写法，认不出给 None。"""
    s = str(at or "").strip().replace("T", " ")
    for fmt, n in ((_AT_FMT, 19), ("%Y-%m-%d %H:%M", 16)):
        try:
            return time.mktime(time.strptime(s[:n], fmt))
        except Exception:
            continue
    return None


def _run_dirs(root=None, cap=6000):
    """`output/` 一层里所有 run 目录（只解析名字，不 stat、不进子目录）。

    `cap` 是保护：这个目录常年几百个，真涨到几万个时宁可只对前面那批，
    也不能让"查一条账"变成扫全盘。
    """
    base = Path(root) if root else (Path(__file__).resolve().parent.parent / "output")
    out = []
    try:
        it = os.scandir(base)
    except OSError:
        return []
    try:
        for i, e in enumerate(it):
            if i >= int(cap):
                break
            try:
                if not e.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            m = _RUN_DIR_RE.match(e.name)
            if m:
                out.append({"name": e.name, "epoch": int(m.group(1)),
                            "job": m.group(2), "path": e.path})
    except OSError:
        return out
    finally:
        try:
            it.close()
        except Exception:
            pass
    return out


def _mb_txt(v):
    if v is None:
        return "没找到成片"
    try:
        f = float(v)
    except (TypeError, ValueError):
        return "没找到成片"
    if f <= 0:
        return "没找到成片"
    return ("%.2f MB" % f) if f < 1 else ("%.1f MB" % f)


def _dir_film_mb(p):
    """这个目录里成片多大（只看 `final/` 一层，取最大的那个 mp4）。拿不到给 None。"""
    try:
        with os.scandir(Path(p) / "final") as it:
            best = 0
            for e in it:
                if not e.name.lower().endswith(".mp4"):
                    continue
                try:
                    best = max(best, e.stat().st_size)
                except OSError:
                    continue
            return round(best / 1048576.0, 3) if best else None
    except OSError:
        return None


def cost_where_trace(bucket="", at="", job="", root=None, window=300, wide=21600):
    # P142：这一趟扫了多少目录、用了多少毫秒。宽窗从 6 小时换到 7 天，代价翻几十倍，
    # 页面上要让人在换之前就看见代价，而不是换完等半秒。
    _t_ms0 = time.time()
    """P139：把一条离线账对回盘上的产出目录，回一句话说清"它是哪一趟跑出来的"。

    `hit` 三种：
      `job`  —— 账里其实记着工作号（少数老账有），直接指到那一条；
      `near` —— 按时刻对上了：那个时刻前后 `window` 秒里起过的跑；
      `none` —— 前后都没有起过跑，多半是单测 / 试片脚本写的（它们不落 run 目录）。
    只读名字与 `final/` 一层的文件名，不动任何账，也不写盘。

    P140：`none` 的时候人是没得到答案的——"5 分钟里没有"只说了近处没有。所以
    再用一个更宽的窗口（`wide`，默认 6 小时）找**最近的一趟**，放在 `widen` 里：
    "最近的一趟是 3 小时前起的"至少能让人把范围缩小到自己那几次试跑上。
    `widen` 只补一句，不改 `verdict`——原来那句话是"这件事怎么查都查不到"的证据。
    """
    t = _epoch_of_at(at)
    runs = _run_dirs(root)
    jid = str(job or "").strip().lower()
    cands = []
    if jid:
        for r in runs:
            if r["job"] == jid or r["name"].endswith("-" + jid):
                cands.append(dict(r, gap=0))
    if not cands and t is not None:
        for r in runs:
            gap = r["epoch"] - t
            if abs(gap) <= int(window):
                cands.append(dict(r, gap=gap))
    cands.sort(key=lambda x: (abs(x.get("gap") or 0), x["name"]))
    for c in cands[:3]:
        c["mb"] = _dir_film_mb(c["path"])
        c.pop("path", None)
    n = len(cands)
    widen = None
    if jid and n:
        c = cands[0]
        hit = "job"
        verdict = ("账里记着工作号 %s：就是 %s，成片 %s"
                   % (jid[:8], c["name"], _mb_txt(c.get("mb"))))
    elif n:
        c = cands[0]
        gap = int(c.get("gap") or 0)
        if abs(gap) <= 5:
            when = "同一秒起的"
        elif gap > 0:
            when = "晚 %d 秒起的" % gap
        else:
            when = "早 %d 秒起的" % (-gap)
        hit = "near"
        verdict = ("这个时刻前后 %d 分钟里起过一次跑：%s（%s），成片 %s"
                   % (max(1, int(window) // 60), c["name"], when, _mb_txt(c.get("mb"))))
        if n > 1:
            verdict += "；同一段里还有 %d 条，最接近的是它" % (n - 1)
    else:
        hit = "none"
        why = ("离线账里没有工作号，这个时刻前后 %d 分钟里也没有起过跑——"
               "多半是单测 / 试片脚本写的账：它们不走提交口，所以不落 run 目录"
               % max(1, int(window) // 60))
        if t is None:
            why = "这条账的时刻读不出来（%s），没法按时刻对目录" % (at or "空")
        verdict = why
        # P140：近处没有，不等于远处也没有。用宽窗找最近的一趟——人问"这是哪一趟"
        # 时，答案"最近的一趟是 4 小时前起的，那条账不是它"比"查不到"有用得多。
        # 只放在 `widen` 里补一句，不改 `verdict`：那句话是"怎么查都查不到"的证据。
        if t is not None and int(wide or 0) > 0:
            _nb = None
            for r in runs:
                gap = r["epoch"] - t
                if abs(gap) > int(wide):
                    continue
                if _nb is None or abs(gap) < abs(_nb.get("gap") or 0):
                    _nb = dict(r, gap=gap)
            if _nb:
                _nb["mb"] = _dir_film_mb(_nb["path"])
                _nb.pop("path", None)
                widen = _nb
    return {"hit": hit, "verdict": verdict, "bucket": str(bucket or ""),
            "at": str(at or ""), "job": jid, "at_ms": (None if t is None else int(t * 1000)),
            "n": n, "cands": cands[:3], "window": int(window), "scanned": len(runs),
            "widen": widen, "wide": int(wide or 0),
            "ms": round((time.time() - _t_ms0) * 1000.0, 1)}


# P137：成本账的体检线。一秒该有多少兆——1080 档实测约 0.13、4K 关降噪约 0.39。
# 取 0.01 做下限：低于它就不是"片子小"，而是"这条记录根本没记成"（实测过
# 25 秒的片记 0.002 兆，是某个中间片段的字节被当成了成片体积）。
COST_MB_PER_SEC_MIN = 0.01


def cost_bad_rows(buckets, min_rate=COST_MB_PER_SEC_MIN):
    """把账里"秒数与体积对不上"的条目挑出来（P137）。不动盘，只列。

    为什么要有这一步：这一档每次出片都追加一条，而中位数是拿整个桶算的。
    混进一条"25 秒 / 0.002 兆"，"这一档一般多少兆"就直接废掉；更糟的是它看起来
    像个合法读数（就是数字小），没人会怀疑。所以体检只说两件事：哪一条、为什么可疑。
    删不删交给人——账是唯一的历史，工具不该自己决定扔哪一条。
    """
    out = []
    for k, rows in (buckets or {}).items():
        if not isinstance(rows, list):
            continue
        for i, r in enumerate(rows):
            if not isinstance(r, dict):
                continue
            try:
                sec = float(r.get("sec") or 0)
                mb = float(r.get("mb") or 0)
            except (TypeError, ValueError):
                continue
            if sec <= 0:
                continue
            # P137：最先判"有没有工作号"。真账里 18 条坏样本一个工作号都没有——
            # 它们是离线跑 / 试片脚本 / 单测留下的账，成片只有个空壳。
            # 先看这一条，页面上的理由才说得准（"体积对不上"只是结果，不是原因）。
            if not str(r.get("job") or "").strip():
                why = "没记工作号（离线 / 试片 / 测试跑混进来的账）"
            elif mb <= 0:
                why = "没记体积（这条当不了中位数样本）"
            elif (mb / sec) < float(min_rate):
                why = "体积与秒数对不上：%.4f 兆/秒" % (mb / sec)
            else:
                continue
            out.append({"bucket": k, "i": i, "at": str(r.get("at") or ""),
                        "job": str(r.get("job") or ""), "sec": round(sec, 3),
                        "mb": round(mb, 4), "why": why})
    out.sort(key=lambda x: (x["bucket"], x["at"]))
    return out


def _bucket_medians(buckets):
    """每个桶的中位数（秒 / 兆）与条数。P139：并账前后各算一次，留进审计。

    为什么非要前后各算一次：并进来的是"当初没记工作号"的账，里面既可能有
    一条像样的正片，也可能是一条 2 KB 的空壳。并完"这一档一般多少"会怎么变，
    现在只有"挤掉几条"这一句——那句话答的是历史长度，不是读数。
    """
    out = {}
    for k, rows in (buckets or {}).items():
        vals = [r for r in (rows or []) if isinstance(r, dict) and r.get("sec") is not None]
        if not vals:
            continue
        out[str(k)] = {"n": len(vals),
                       "sec": _median(sorted(float(x.get("sec") or 0) for x in vals)),
                       "mb": _median(sorted(float(x.get("mb") or 0) for x in vals))}
    return out


def cost_absorb_rows(picks=None, confirm=False, test_path=None, real_path=None):
    """P138：把离线账里的条目并入真账。`confirm=False` 只回"要搬哪几条"。

    为什么需要这一步：P137 把"没工作号的账"分到另一本之后，那些账里也可能有
    值得留的真数据——比如早先命令行跑的一条 15 秒正片，只是当时没带工作号。
    一刀切"全部剔掉"是把有用的东西也扔了；所以给两条路：剔掉，或者并进来。
    并入要人点两次，理由和剔账一样：这是覆盖写，一次动账。

    去重键是（桶, 时刻, 工作号, 秒, 兆）。同一趟跑写两遍没有意义，
    而两份账本来就可能有"同一趟记了两处"的历史。并入后目标桶照旧只留最近 10 条，
    被挤掉的条数会写进回执——不吭声地把旧账顶掉，等于偷偷改历史。
    """
    from lanes import codev as _cvd
    keep = int(getattr(_cvd, "_COST_KEEP", 10) or 10)
    rp = _cost_path() if not real_path else Path(real_path)
    tp = _cost_test_path(test_path)
    try:
        rdoc = json.loads(rp.read_text(encoding="utf-8"))
    except Exception:
        rdoc = {}
    try:
        tdoc = json.loads(tp.read_text(encoding="utf-8"))
    except Exception:
        return {"ok": False, "why": "离线账读不出来（还没跑过离线 / 试片？）"}
    if not isinstance(tdoc, dict) or not isinstance(rdoc, dict):
        return {"ok": False, "why": "账不是一份对象"}
    tb = tdoc.get("buckets") if isinstance(tdoc.get("buckets"), dict) else {}
    rb = rdoc.get("buckets") if isinstance(rdoc.get("buckets"), dict) else {}
    want = None
    if picks:
        want = set()
        for x in (picks or []):
            if isinstance(x, dict):
                want.add((str(x.get("bucket") or ""), str(x.get("at") or ""),
                          str(x.get("job") or "")))
    move, miss, left = [], [], {}
    for k, rows in tb.items():
        if not isinstance(rows, list):
            left[k] = rows
            continue
        keep_rows = []
        for r in rows:
            key = (str(k), str((r or {}).get("at") or ""), str((r or {}).get("job") or ""))
            if want is not None and key not in want:
                keep_rows.append(r)
                continue
            move.append({"bucket": str(k), "at": key[1], "job": key[2],
                         "sec": (r or {}).get("sec"), "mb": (r or {}).get("mb")})
        left[k] = keep_rows
    if want is not None:
        got = set((m["bucket"], m["at"], m["job"]) for m in move)
        for w in want - got:
            miss.append({"bucket": w[0], "at": w[1], "job": w[2]})
    if not move:
        return {"ok": False, "why": "离线账里没有可并的条目", "miss": miss}
    # 去重 + 合并
    new_real, skip, squeezed = dict(rb), 0, 0
    for m in move:
        arr = new_real.get(m["bucket"]) if isinstance(new_real.get(m["bucket"]), list) else []
        dup = any(isinstance(x, dict)
                  and str(x.get("at") or "") == m["at"]
                  and str(x.get("job") or "") == m["job"] and not str(x.get("job") or "").strip()
                  and float(x.get("sec") or 0) == float(m["sec"] or 0)
                  and float(x.get("mb") or 0) == float(m["mb"] or 0)
                  for x in arr)
        if dup:
            skip += 1
            continue
        rec = {"at": m["at"], "job": m["job"], "sec": m["sec"], "mb": m["mb"]}
        if m.get("sec") is not None:
            try:
                rec["kind"] = _cvd.cost_kind(m.get("sec"))
            except Exception:
                rec["kind"] = ""
        before = len(arr)
        arr = (arr + [rec])[-keep:]
        squeezed += max(0, before + 1 - len(arr))
        new_real[m["bucket"]] = arr
    out = {"ok": True, "dry_run": not bool(confirm), "move_n": len(move) - skip,
           "skip_n": skip, "squeezed_n": squeezed, "will": move[:40], "miss": miss,
           "at": time.strftime("%Y-%m-%d %H:%M:%S"), "backup": "", "backup_test": "",
           "audit": "", "buckets_after": {k: (len(v) if isinstance(v, list) else 0)
                                          for k, v in new_real.items()},
           # P139：并之前 / 并之后各算一次中位数。带 `n` 是因为"3 条算的中位数"
           # 和"10 条算的中位数"不是一个东西——并完条数变了，读数变了也正常。
           "median_before": _bucket_medians(rb), "median_after": _bucket_medians(new_real)}
    if not confirm:
        return out
    try:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        if rp.is_file():
            bak = rp.parent / ("codev-cost.bak-%s.json" % stamp)
            shutil.copy2(str(rp), str(bak))
            out["backup"] = bak.name
        if tp.is_file():
            bakt = tp.parent / ("codev-cost-test.bak-%s.json" % stamp)
            shutil.copy2(str(tp), str(bakt))
            out["backup_test"] = bakt.name
        tmp = rp.with_name(rp.name + ".part")
        tmp.write_text(json.dumps({"v": 1, "buckets": new_real,
                                   "at": time.strftime("%Y-%m-%d %H:%M:%S")},
                                  ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(str(tmp), str(rp))
        tmp2 = tp.with_name(tp.name + ".part")
        tmp2.write_text(json.dumps({"v": 1, "buckets": left,
                                    "at": time.strftime("%Y-%m-%d %H:%M:%S")},
                                   ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(str(tmp2), str(tp))
    except Exception as e:                       # noqa: BLE001
        return {"ok": False, "why": "写账失败：%s" % str(e)[:120]}
    try:
        ap = rp.parent / "codev-cost-merge.json"
        hist = []
        try:
            hist = json.loads(ap.read_text(encoding="utf-8")) or []
        except Exception:
            hist = []
        if not isinstance(hist, list):
            hist = []
        hist.append({"at": out["at"], "dry": False, "absorb": move[:40],
                     "backup": out["backup"], "backup_test": out["backup_test"],
                     # P140：挤掉几条、跳过几条也记下来。P139 只记了中位数前后，
                     # 翻历史时"这次并进来 8 条、挤掉 8 条旧的"这个数还得能从别处推，
                     # 而它是"这条历史到底动了多少"的唯一直接答案。
                     "move_n": out.get("move_n"), "squeezed_n": out.get("squeezed_n"),
                     "skip_n": out.get("skip_n"),
                     # P139：审计里也要有读数变化，否则翻账时只能看到"挤掉几条"
                     "median_before": out.get("median_before") or {},
                     "median_after": out.get("median_after") or {}})
        ap.write_text(json.dumps(hist[-40:], ensure_ascii=False, indent=1), encoding="utf-8")
        out["audit"] = ap.name
    except Exception:
        pass
    return out


# P140：账动过的历史。`logs/codev-cost-merge.json` 从 P135 起就在写，但页面上
# 一直没有出口——它的用途只有"翻账时核对"，而翻账恰恰是没有出口就做不到的事。
# 三种条目混在一份文件里（真的并过离线账 / 剔过坏条目 / 把旧键重新分桶），
# 这里统一成一行一条：什么时候、动的哪一种、动了几条、这一档一般从多少变成多少。
_MERGE_KIND_TXT = {"absorb": "并入离线账", "drop": "剔掉坏条目", "rebucket": "旧键重新分桶"}
_MERGE_AUDIT_NAME = "codev-cost-merge.json"


def cost_merge_hist(limit=20, path=None):
    """P140：账动过的历史（最新在上）。只读，不动盘。

    为什么值得单独做一个出口：账会变（并、剔、分桶），而"为什么这一档的数变了"
    是事后才问的问题。审计文件里记着每一笔，但那是 JSON，翻起来要开编辑器；
    这里只挑四个数出来：动了几条、挤掉几条、并前中位数、并后中位数。
    老条目没记挤掉几条（P139 之前没写这个字段）就留 None——页面不显示，不编造。
    """
    p = Path(path) if path else (
        Path(__file__).resolve().parent.parent / "logs" / _MERGE_AUDIT_NAME)
    try:
        hist = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        hist = None
    if not isinstance(hist, list):
        return {"has": False, "n": 0, "rows": [], "file": p.name}
    rows = []
    for e in hist:
        if not isinstance(e, dict):
            continue
        if isinstance(e.get("absorb"), list):
            kind, n = "absorb", len(e["absorb"])
        elif isinstance(e.get("dropped"), list):
            kind, n = "drop", len(e["dropped"])
        elif isinstance(e.get("plan"), list):
            kind = "rebucket"
            n = sum(int(x.get("n") or 0) for x in e["plan"] if isinstance(x, dict))
        else:
            continue
        rows.append({"at": str(e.get("at") or ""), "kind": kind,
                     "kind_txt": _MERGE_KIND_TXT.get(kind, kind), "n": n,
                     "squeezed_n": e.get("squeezed_n"),
                     "backup": str(e.get("backup") or ""),
                     "median_before": e.get("median_before") or {},
                     "median_after": e.get("median_after") or {}})
    rows.reverse()
    return {"has": bool(rows), "n": len(rows), "rows": rows[:max(1, int(limit))],
            "file": p.name}


# P142：列表行高也入账。骨架是"真数据回来之前先铺几行"，所以它的高度只能来自
# "这一路真行有多高"；而真行高会跟着内容变（带旁白标的行比纯标题行高一半），
# 写死 89 就永远只对得上四分之一。让页面每次画完量一次、记一笔，骨架按账取众数。
ROWEIGHT_KEEP = 6


def _roweight_path():
    return Path(__file__).resolve().parent.parent / "logs" / "roweight.json"


def roweight_doc(lane="", path=None):
    """某一路的骨架该多高：最近几次采样的众数与次众数。

    `mode` 是第一档、`second` 是第二档（与 mode 差 ≥8px 的才认，免得 89/91 这种
    量测抖动被当成两档）；`rows` 是最近一次采样的行数，页面按它决定交替几次。
    """
    p = Path(path) if path else _roweight_path()
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        d = None
    lanes = (d or {}).get("lanes") if isinstance(d, dict) else None
    if not isinstance(lanes, dict) or not lanes:
        return {"has": False, "lane": str(lane or ""), "lanes": [], "mode": 0,
                "second": 0, "rows": 0, "at": "", "first_at": "", "all_n": 0,
                "hist": {},
                "samples": 0, "heights": [], "brief": []}
    out = {"has": True, "lanes": sorted(lanes.keys())}
    b = lanes.get(str(lane or ""))
    if not isinstance(b, dict):
        out.update({"lane": str(lane or ""), "mode": 0, "second": 0, "rows": 0,
                    "at": "", "first_at": "", "all_n": 0, "hist": {}, "samples": 0,
                    "heights": [], "brief": []})
        return out
    samples = [s for s in (b.get("samples") or []) if isinstance(s, dict)]
    # 众数/次众数只看**最近一次**采样：这一路"现在多高"要跟得上最近一次画出来的样子。
    # 把 6 次采样合并算众数的话，账会越攒越旧——今天行变高了，骨架还是按上周的高度铺。
    # `hist` 仍给全部采样的合并直方图（那是"这一路一共有几种高度"，只作参考）。
    hist = {}
    for s in samples:
        for h in (s.get("heights") or []):
            try:
                hv = int(round(float(h)))
            except Exception:                    # noqa: BLE001
                continue
            if hv <= 0:
                continue
            hist[str(hv)] = hist.get(str(hv), 0) + 1
    last = samples[-1] if samples else {}
    now = {}
    hs_last = []
    for h in (last.get("heights") or []):
        try:
            hv = int(round(float(h)))
        except Exception:                        # noqa: BLE001
            continue
        if hv > 0:
            now[str(hv)] = now.get(str(hv), 0) + 1
            hs_last.append(hv)
    rows = sum(now.values())
    order = sorted(now.items(), key=lambda kv: (-kv[1], int(kv[0])))
    mode = int(order[0][0]) if order else 0
    second = 0
    for k, _n in order[1:]:
        if abs(int(k) - mode) >= 8:
            second = int(k)
            break
    out.update({"lane": str(lane or ""), "mode": mode, "second": second,
                "rows": rows, "at": str(b.get("at") or ""),
                # P145：摊开那一层只列最近 6 次，但这一路一共量过几次、最早那次是什么时候
                # 必须一起给——否则人看着六行会以为"这一路只量过六回"。
                # `samples` 是账里还留着几条明细，`n_all` 是累计量过几次（只增不减）；
                # 老账没有 n_all 这个字段，就退成"明细条数"，不编一个更大的数。
                "first_at": (str(b.get("first_at") or "")
                             or (str((samples[0] or {}).get("at") or "") if samples else "")),
                "all_n": int(b.get("n_all") or 0) or len(samples),
                "hist": hist,
                "samples": len(samples), "heights": hs_last,
                "brief": _roweight_brief(samples)})
    return out


def _roweight_brief(samples, keep=6):
    """P144：骨架那句点开要看的"这一路是怎么量出来的"。

    只给最近 keep 次的摘要（时刻 + 行数 + 这次的两档是谁），不给原始行高——
    原始行高一次就是二三十个数，六次铺下来人能读的只有前三行。
    两档按同一条口径算（众数 / 差 ≥8px 的次众数），与 `mode` / `second` 同源。
    """
    rows = []
    for s in list(samples or [])[-max(1, int(keep)):]:
        if not isinstance(s, dict):
            continue
        cnt = {}
        for h in (s.get("heights") or []):
            try:
                hv = int(round(float(h)))
            except Exception:                    # noqa: BLE001
                continue
            if hv > 0:
                cnt[str(hv)] = cnt.get(str(hv), 0) + 1
        order = sorted(cnt.items(), key=lambda kv: (-kv[1], int(kv[0])))
        top = int(order[0][0]) if order else 0
        second = 0
        for k, _n in order[1:]:
            if abs(int(k) - top) >= 8:
                second = int(k)
                break
        n1 = cnt.get(str(top), 0) if top else 0
        n2 = cnt.get(str(second), 0) if second else 0
        rows.append({"at": str(s.get("at") or ""), "rows": sum(cnt.values()),
                     "mode": top, "second": second, "n_mode": n1, "n_second": n2,
                     "heights": len(s.get("heights") or [])})
    return rows


def roweight_record(lane, heights, path=None, keep=ROWEIGHT_KEEP):
    """记一次采样。页面画完列表顺手上报，只留最近 keep 次。写不进去也不抛。"""
    ln = str(lane or "").strip().lower()
    hs = []
    for h in (heights or []):
        try:
            hv = int(round(float(h)))
        except Exception:                        # noqa: BLE001
            continue
        if hv > 0:
            hs.append(hv)
    if not ln or not hs:
        return {"ok": False, "why": "没有支路或没有行高"}
    p = Path(path) if path else _roweight_path()
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        d = {"v": 1, "lanes": {}}
    if not isinstance(d, dict):
        d = {"v": 1, "lanes": {}}
    lanes = d.get("lanes")
    if not isinstance(lanes, dict):
        lanes = d["lanes"] = {}
    slot = lanes.get(ln)
    if not isinstance(slot, dict):
        slot = lanes[ln] = {"samples": []}
    samples = [s for s in (slot.get("samples") or []) if isinstance(s, dict)]
    # P145：`samples` 只留最近 keep 次，所以"这一路一共量过几次"这个数在账里
    # 是会被裁没的——摊开层列六行，人会以为总共就量过六回。这里单记一个只增
    # 不减的累计数 `n_all` 与"第一次量"的时刻 `first_at`：裁的是明细，不是次数。
    _now = time.strftime("%Y-%m-%d %H:%M:%S")
    slot["n_all"] = int(slot.get("n_all") or 0) + 1
    if not slot.get("first_at"):
        slot["first_at"] = _now
    samples.append({"at": _now, "heights": hs[:200]})
    slot["samples"] = samples[-max(1, int(keep)):]
    slot["at"] = _now
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:                            # noqa: BLE001
        return {"ok": False, "why": "账写不进去"}
    doc = roweight_doc(lane=ln, path=path)
    # P143：回执带上采样时刻。页面把它写在骨架上方（"这一列按 12-29 10:12 那次实测"），
    # 不然人不知道按的是刚才那一屏，还是上周的旧账。
    return {"ok": True, "lane": ln, "mode": doc.get("mode"),
            "second": doc.get("second"), "rows": doc.get("rows"),
            "samples": doc.get("samples"), "at": doc.get("at") or "",
            "heights": doc.get("heights") or []}


def _probe_log_path():
    return Path(__file__).resolve().parent.parent / "logs" / "voice-probe.json"

def _probe_note(rec, path=None, keep=50):
    """P139：把一次探活结果记进账（最多留最近 50 条）。写不进去也不吭声。

    为什么值得记：这台机器对语音引擎是"时通时不通"——同一个按钮，早上失败、
    下午成功，只在回执里说一句"再点一次"，攒不出任何规律。记下来才能回答
    "是不是每次隔一会儿就好"、"是不是某个时段全断"。
    只记时刻、通不通、断在哪一段、多久、一行为什么——不记音色、不记片子。
    """
    p = Path(path) if path else _probe_log_path()
    rec = rec if isinstance(rec, dict) else {}
    row = {"at": time.strftime(_AT_FMT), "ok": bool(rec.get("ok")),
           "stage": str(rec.get("stage") or ""), "ms": rec.get("ms"),
           "why": str(rec.get("why") or "")[:80]}
    try:
        hist = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(hist, list):
            hist = []
    except Exception:
        hist = []
    hist.append(row)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(hist[-max(1, int(keep)):], ensure_ascii=False, indent=1),
                     encoding="utf-8")
    except Exception:
        return {}
    return row


def _probe_verdict(rows):
    """P140：这台机器对语音引擎"到底怎么个不通法"——一句话结论 + 下一步。

    为什么不能只报次数：P139 那句"最近 3 次探活里 3 次不通（tls 段 3 次）"已经
    把段位说出来了，但段位是黑话。`tls` 段不通和 `tcp` 段不通是两件完全不同的事：
    前者是"机器在、中间那一层把加密握手掐了"，改音色、改参数都没用；后者是
    "本机根本没连上"，先看网络或代理。人看到"3 次不通"只会以为是音色填错了。
    """
    if not rows:
        return {"verdict": "", "advice": "", "tone": "none", "streak": 0,
                "streak_stage": "", "last_ok_at": ""}
    last = rows[-1]
    last_ok_at = ""
    for r in reversed(rows):
        if r.get("ok"):
            last_ok_at = str(r.get("at") or "")
            break
    if last.get("ok"):
        return {"verdict": "刚探过是通的（%s 段 %s 毫秒）"
                           % (str(last.get("stage") or "tls"), int(last.get("ms") or 0)),
                "advice": "现在能合成。同一趟再失败就先看音色，别先怀疑网络",
                "tone": "ok", "streak": 0, "streak_stage": "", "last_ok_at": last_ok_at}
    streak, stg = 0, set()
    for r in reversed(rows):
        if r.get("ok"):
            break
        streak += 1
        stg.add(str(r.get("stage") or "?"))
    stg_txt = " / ".join(sorted(stg))
    if stg == {"tls"}:
        v = ("连得上那台机器，加密这一步被掐了（最近 %d 次都断在 tls 段）" % streak)
        a = ("这不是音色填错：等一会儿再探一次；不通的那段时间提交会直接失败，"
             "别反复点——每点一次都要先把段缓存搬走再搬回来")
        tone = "bad" if streak >= 2 else "warn"
    elif stg <= {"tcp"}:
        v = "本机连不上那台机器（最近 %d 次都断在 tcp 段）" % streak
        a = ("先看本机网络或代理——TCP 都没连上，改音色、改参数都没用。"
             "局域网能上网但这条路不通时，多半是代理没覆盖那个域名")
        tone = "bad"
    else:
        v = "时通时不通：最近 %d 次断了，断在 %s 段" % (streak, stg_txt)
        a = ("隔一会儿再试一次；连着两次不通就先别提交，等它自己恢复比反复试快")
        tone = "warn"
    return {"verdict": v, "advice": a, "tone": tone, "streak": streak,
            "streak_stage": stg_txt, "last_ok_at": last_ok_at}


def voice_probe_doc(limit=50, path=None):
    """探活账的读法：总次数、通几次、断在哪一段最多、最近一次。

    `ok_n / bad_n` 是"这台机器有多不稳"，`last` 是"刚才那次怎么样"。
    一句话能说清的话就别让人去翻 JSON。

    P140：再加 `verdict / advice / tone`（`_probe_verdict`）——次数只说了"多不稳"，
    没说"这是哪种不通、我该做什么"。这两个字段就是那句话。
    """
    p = Path(path) if path else _probe_log_path()
    try:
        hist = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        hist = None
    if not isinstance(hist, list) or not hist:
        return {"has": False, "n": 0, "ok_n": 0, "bad_n": 0, "last": None,
                "stages": {}, "recent": [], "file": p.name,
                "verdict": "", "advice": "", "tone": "none", "streak": 0,
                "streak_stage": "", "last_ok_at": ""}
    rows = [r for r in hist if isinstance(r, dict)]
    ok_n = sum(1 for r in rows if r.get("ok"))
    stages = {}
    for r in rows:
        if r.get("ok"):
            continue
        st = str(r.get("stage") or "?")
        stages[st] = stages.get(st, 0) + 1
    v = _probe_verdict(rows)
    out = {"has": True, "n": len(rows), "ok_n": ok_n, "bad_n": len(rows) - ok_n,
           "last": rows[-1], "stages": stages,
           "recent": rows[-max(1, int(limit)):], "file": p.name}
    out.update(v)
    return out


# P138：语音引擎那台机器的门牌。合成之前先敲一下——不是"多此一举"：
# 真机上这个域名连不上的时候，重混会先把段缓存搬走、再失败、再搬回来，
# 中间二十秒里页面只写一句"正在重合成"，人以为卡住了。先敲三秒，不通就当场说清。
VOICE_ENGINE_HOST = "speech.platform.bing.com"
VOICE_ENGINE_PORT = 443


def voice_engine_probe(timeout=3.0, host=None, port=None, note=None):
    """探一下语音引擎的门。返 `{"ok","stage","ms","why","host","port"}`，从不抛。

    为什么探到 TLS 为止、而不是连上 443 就算通：本机的故障正是"TCP 很痛快地连上了、
    TLS 被中间那一层掐掉"（真机回执：`Cannot connect to host … ssl:<SSLContext> [指定的
    网络名不再可用。]`）。只测 TCP 会得出"引擎好好的"，然后照旧搬走段缓存、跑二十秒、
    失败、再搬回来——那正是要避免的那二十秒。
    """
    import socket
    import ssl
    h = str(host or VOICE_ENGINE_HOST)
    pt = int(port or VOICE_ENGINE_PORT)
    # P139：探一次就记一笔（`logs/voice-probe.json`，最近 50 条）。
    # 默认只对"真目标"记账——单测会拿本机端口来探，那些不该进真账（P137 的教训）。
    _note = (host is None) if note is None else bool(note)

    def _ret(rec):
        if _note:
            try:
                _probe_note(rec)
            except Exception:
                pass
        return rec

    t0 = time.time()
    raw = None
    try:
        raw = socket.create_connection((h, pt), timeout=float(timeout))
    except Exception as e:                       # noqa: BLE001
        return _ret({"ok": False, "stage": "tcp", "ms": int((time.time() - t0) * 1000),
                     "why": str(e)[:120], "host": h, "port": pt})
    try:
        ctx = ssl.create_default_context()
        s = ctx.wrap_socket(raw, server_hostname=h)
        try:
            s.close()
        except Exception:
            pass
    except Exception as e:                       # noqa: BLE001
        try:
            raw.close()
        except Exception:
            pass
        return _ret({"ok": False, "stage": "tls", "ms": int((time.time() - t0) * 1000),
                     "why": str(e)[:120], "host": h, "port": pt})
    return _ret({"ok": True, "stage": "tls", "ms": int((time.time() - t0) * 1000),
                 "why": "", "host": h, "port": pt})


def _cost_path():
    return Path(__file__).resolve().parent.parent / "logs" / "codev-cost.json"


def cost_drop_rows(picks, path=None, confirm=False):
    """把体检列出来的几条从账里剔掉（P137）。`confirm=False` 只回"要剔哪几条"。

    备份与审计走的是和"合并/撤销"同一套命名（`codev-cost.bak-<时间>.json`），
    所以剔错了还能在页面上用「撤销（5s）」那条路恢复——不必再教一遍怎么拷备份。
    """
    from lanes import codev as _cvd
    p = Path(path) if path else (Path(__file__).resolve().parent.parent
                                 / "logs" / "codev-cost.json")
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {"ok": False, "why": "账读不出来"}
    if not isinstance(doc, dict):
        return {"ok": False, "why": "账不是一份对象"}
    buckets = doc.get("buckets") if isinstance(doc.get("buckets"), dict) else {}
    want = []
    for x in (picks or []):
        if not isinstance(x, dict):
            continue
        want.append((str(x.get("bucket") or ""), str(x.get("at") or ""),
                     str(x.get("job") or "")))
    if not want:
        return {"ok": False, "why": "没给要剔哪几条"}
    hit, miss, new = [], [], {}
    for k, rows in buckets.items():
        if not isinstance(rows, list):
            new[k] = rows
            continue
        keep = []
        for r in rows:
            key = (str(k), str((r or {}).get("at") or ""), str((r or {}).get("job") or ""))
            if key in want:
                hit.append({"bucket": k, "at": key[1], "job": key[2]})
            else:
                keep.append(r)
        new[k] = keep
    for w in want:
        if not any(h["bucket"] == w[0] and h["at"] == w[1] and h["job"] == w[2] for h in hit):
            miss.append({"bucket": w[0], "at": w[1], "job": w[2]})
    out = {"ok": True, "dry_run": not bool(confirm), "drop_n": len(hit),
           "will": hit, "miss": miss, "backup": "", "audit": "",
           "at": time.strftime("%Y-%m-%d %H:%M:%S"), "buckets_after": {}}
    if not hit:
        out["ok"] = False
        out["why"] = "这几条在账里找不到（可能已经剔过了）"
        return out
    out["buckets_after"] = {k: (len(v) if isinstance(v, list) else 0) for k, v in new.items()}
    if not confirm:
        return out
    try:
        bak = p.parent / ("codev-cost.bak-%s.json" % time.strftime("%Y%m%d-%H%M%S"))
        if p.is_file():
            shutil.copy2(str(p), str(bak))
            out["backup"] = bak.name
        payload = {"v": 1, "buckets": new, "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                   "dropped": hit}
        tmp = p.with_name(p.name + ".part")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(str(tmp), str(p))
    except Exception as e:                       # noqa: BLE001
        return {"ok": False, "why": "写账失败：%s" % str(e)[:120]}
    try:
        ap = p.parent / "codev-cost-merge.json"
        hist = []
        try:
            hist = json.loads(ap.read_text(encoding="utf-8")) or []
        except Exception:
            hist = []
        if not isinstance(hist, list):
            hist = []
        hist.append({"at": out["at"], "dry": False, "backup": out["backup"],
                     "dropped": hit})
        ap.write_text(json.dumps(hist[-40:], ensure_ascii=False, indent=1), encoding="utf-8")
        out["audit"] = ap.name
    except Exception:
        pass
    return out


def lane_weight_hist(days=7, doc=None):
    """P131：近 N 天**每天**各支路的权重曲线，给页面画一条小折线。
    某天的权重 = 1 + min(那天往前数 N 天窗口内的「打开 + 3×点开」, 6)。
    为什么按"截至那天"算、而不是把今天的总账摊给每一天：这条曲线要回答的是
    "这条支路这几天是不是一直在被用"。用今天的账反推，七个点会全部相等——
    那就等于又画了一遍现在那个数字，白画。
    """
    win = max(1, int(days or 7))
    if isinstance(doc, dict):
        d = doc
    else:
        d = _VISIT["doc"] if isinstance(_VISIT["doc"], dict) else _visit_load()
    today = _visit_today()
    try:
        base = time.mktime(time.strptime(today, "%Y-%m-%d"))
    except Exception:
        return {"dates": [], "lanes": {}, "window": win}
    dates = [time.strftime("%Y-%m-%d", time.localtime(base - (win - 1 - i) * 86400.0))
             for i in range(win)]
    out = {}
    first_today = {}
    for lane, rec in (d or {}).items():
        if not isinstance(rec, dict):
            continue
        cells = rec.get("days") if isinstance(rec.get("days"), dict) else {}
        series = []
        for dt in dates:
            try:
                t_end = time.mktime(time.strptime(dt, "%Y-%m-%d"))
            except Exception:
                t_end = base
            t_start = t_end - (win - 1) * 86400.0
            score = 0
            for k, cell in cells.items():
                if not isinstance(cell, dict):
                    continue
                try:
                    t = time.mktime(time.strptime(str(k), "%Y-%m-%d"))
                except Exception:
                    continue
                if t < t_start or t > t_end:
                    continue
                try:
                    score += int(cell.get("v") or 0) + _VISIT_OPEN_WEIGHT * int(cell.get("o") or 0)
                except (TypeError, ValueError):
                    pass
            series.append(round(1.0 + min(float(_VISIT_MAX_BONUS), float(score)), 2))
        # P132：今天是不是"第一次被碰"。判据两样都要：今天这一格**真有记录**，
        # 且末点比前一点高。只看"末点 > 前点"会把"昨天碰了一下、今天没碰"的线也标上
        # （窗口一滑，前天那笔掉出去，末点反而更高），那就说反了。
        _cell_today = cells.get(today) if isinstance(cells.get(today), dict) else {}
        try:
            _n_today = (int(_cell_today.get("v") or 0)
                        + _VISIT_OPEN_WEIGHT * int(_cell_today.get("o") or 0))
        except (TypeError, ValueError):
            _n_today = 0
        if _n_today > 0 and len(series) >= 2 and series[-1] > series[-2]:
            first_today[str(lane)] = True
        out[str(lane)] = series
    return {"dates": dates, "lanes": out, "window": win,
            "today": today, "today_first": first_today}


def merge_time_hist(old, rows, at, keep=20, src=""):
    """P127：把这一次量的列表耗时并进历史，只留最近 keep 期。
    `old` 是上一次落盘的整份账（可能是 None 或损坏的 dict）；`rows` 是这一期的行。
    只保留 `at` 与 `rows` 两样，别的（历史自己的历史）不再嵌套，免得越滚越大。
    P132：`src` 是"这一期是怎么来的"（boot = 启动量的 / timer = 定时量的）。
    老账没有这一列就照旧不写，免得把"不知道"写成"启动量的"。
    """
    hist = []
    if isinstance(old, dict):
        h = old.get("history")
        if isinstance(h, list):
            hist = [x for x in h if isinstance(x, dict) and x.get("at")]
        elif old.get("at") and isinstance(old.get("rows"), list):
            hist = [{"at": old.get("at"), "rows": old.get("rows")}]
    item = {"at": at, "rows": rows}
    if src:
        item["src"] = str(src)
    hist.append(item)
    return hist[-max(1, int(keep)):]


def trim_time_hist(doc, keep=7):
    """P129：把耗时账里的历史压成"近 keep 期 × {期次, 支路冷耗时}"，给页面画小表。

    为什么不直接把 history 原样下发：账里一期 6 行，还带 bytes / delay 之类页面
    根本不用的字段；20 期原样下发就是"为了画一张 7 行的小表，传 20 期的账"。
    这里一次压到位，顺手把坏行剔掉（老账早期版本可能没有 cold_ms）。
    """
    keep = max(1, int(keep))
    out = []
    for h in [x for x in ((doc or {}).get("history") or []) if isinstance(x, dict)][-keep:]:
        rows, n_all = [], None
        for r in (h.get("rows") or []):
            try:
                rows.append({"lane": str(r.get("lane") or ""),
                             "cold_ms": round(float(r.get("cold_ms")), 1)})
            except (TypeError, ValueError, AttributeError):
                continue
            # P130：那一期"全部"那条的任务数 = 当期任务总数。老账没有这一列，
            # 就留 None（页面画"–"），不拿 rows 的条数冒充——两者不是一个意思。
            if str(r.get("lane") or "") == "全部":
                try:
                    n_all = int(r.get("jobs"))
                except (TypeError, ValueError):
                    n_all = None
        if rows:
            item = {"at": h.get("at") or "", "rows": rows, "jobs": n_all}
            # P132：这一期是怎么来的也要跟着下去，否则页面那列"怎么来的"永远是 —。
            # 老账没有 src 就不写这个键（页面画 —，不替它猜成"启动量的"）。
            if h.get("src"):
                item["src"] = str(h.get("src"))
            out.append(item)
    return out


def warm_summaries():
    """把三条重支路的列表摘要先读进缓存（服务起来后、没人点页面时跑，P126）。

    为什么要预热：切到口播支路第一次要等 0.7 秒，全是"226 条 × 几个小 JSON"的
    冷读。这段时间服务闲着，挪到这里既不影响谁，又能让第一屏直接吃热缓存。
    跑完就退，不留线程；失败也只是列表回到"冷一次"而已。

    P127：不再"全都热"。任务库涨到几千条以后，把每条都预热等于启动就扫一遍全盘，
    预热自己成了新的慢点。现在只热"最近改过的那些"——人打开页面看的就是它们；
    更老的那些第一次被访问时再算（冷一次几百毫秒，没人会察觉）。
    正在跑/排队的**一律热**：它们的状态每几秒就变，正是最该热的。
    """
    import lane_scope
    # P171：先替用户把那 1.5 秒付掉。验片账的键要问"ffprobe 在哪、证人能不能跑"
    # （实测 1500 ms，`which` 在 Windows 上把 PATH 每个目录 × 每个 PATHEXT 都 exists 一遍），
    # 这一段在一个进程里只值一次钱，以前是"谁第一个点开口播明细谁掏"，且付在点击路径上。
    try:
        from lanes import talk as _talk_env
        _talk_env.key_env()
    except Exception:
        pass
    with jobs_lock:
        rows = [(jid, dict(j)) for jid, j in jobs.items()]
    try:
        # P170：名额从 120 放到 480。P127 当时的理由是"库涨到几千条时全量预热等于
        # 扫一遍全盘"，而盘账（`.cache/lane_sum`）把这件事变成了**一次性投资**：
        # 账上已经有的直接抄（几乎不花时间），只有签变了的那几条才真读。
        # 所以现在"预热全量"比"只热 120 条、剩下每次打开都冷一遍"更省。
        cap = int(os.environ.get("SHUOHAO_WARM_MAX") or 600)
    except (TypeError, ValueError):
        cap = 600
    ent = []
    for jid, j in rows:
        od = _job_out_dir(j)
        if od is None:
            continue
        st = str(j.get("status") or "")
        hot = st in ("running", "queued", "")
        try:
            mt = od.stat().st_mtime
        except OSError:
            mt = 0.0
        ent.append((0 if hot else 1, -mt, jid, j, od, lane_scope.lane_of(j)))
    ent.sort()
    # P128：按支路分名额（每支路保底最近 20 条，余量按条数比例）。
    # 全局一刀切 120 条的代价是"成本从启动挪到每支路第一次打开"（reverse 首次 2.3 秒）。
    try:
        _floor = int(os.environ.get("SHUOHAO_WARM_FLOOR") or 20)
    except (TypeError, ValueError):
        _floor = 20
    # P129：名额按"条数 × 最近七天的访问权重"分（权重来自 logs/lane-visit.json，
    # 谁在被打开谁多分一点）。保底那一段不受权重影响，冷门支路照样有底。
    try:
        _wts = lane_visit_weights()
    except Exception:
        _wts = {}
    picked, skipped, _stat = _warm_pick_lanes(ent, cap, floor_each=_floor, weight=_wts)
    todo = []
    n = 0
    for jid, j, od, _cold, lane in picked:
        ttl = _sum_ttl_of(j)
        if lane == "talk":
            todo.append((("w", n), _talk_summary, od, ttl))
            n += 1
            todo.append((("wh", n), _script_head_of, od, ttl))
            n += 1
        elif lane in ("reverse", "codev"):
            fn = _reverse_summary if lane == "reverse" else _codev_summary
            todo.append((("w", n), fn, od, ttl))
            n += 1
    t0 = time.time()
    got = _sum_many(todo, pool=_warm_pool())
    # P170：预热算完的摘要直接落盘 —— 不然这一趟暖的只是本进程那份内存，
    # 下次重启又从头再算一遍（这正是"装完第一次打开要 20 秒"的来源）。
    try:
        _sum_disk_flush(force=True)
    except Exception:
        pass
    return {"n": len(todo), "got": len(got), "ms": round((time.time() - t0) * 1000.0, 1),
            "all": len(ent), "jobs": len(picked), "skip": skipped, "cap": cap,
            "floor": _floor, "per_lane": _stat.get("per_lane") or {},
            "weighted": bool(_stat.get("weighted")), "weights": _wts,
            "disk": _sum_disk_stat(),
            "hot_pool": True}


def warm_screen(lane="", ids=None, pool=None):
    """P139：只补"这一屏缺的那几条"的摘要，不是整批预热。

    以前预热是启动时按名额扫一遍（最多 120 条），人打开时还会剩几条没热到：
    切过去看到的就是几行"没有摘要"的空卡，滚到哪儿都一样。这里反过来——
    列表已经画出来之后，把这一屏里"摘要还是空"的那几条补上，回来只更新这几行。
    条数上限由调用方给（页面给 12 条）：这一屏缺二十条时，先补看得见的那几条。
    """
    import lane_scope
    want = [str(x) for x in (ids or []) if str(x or "").strip()]
    if not want:
        return {"ok": True, "n": 0, "ids": [], "warm": {}, "ok_n": 0, "fail": [],
                "fail_n": 0, "ms": 0.0}
    with jobs_lock:
        rows = [(jid, dict(jobs[jid])) for jid in want if jid in jobs]
    todo = []
    # P140：每个 jid 派了几段、属于哪个支路，也记一份——回来的时候要靠它判"到底补上没补上"。
    plan, lane_of = {}, {}
    # P142：产出目录也记一份。回来时"没补上"要能说出是哪一种没补上——
    # 取不到目录、目录不在盘上、目录在但没摘要文件，三种人要做的事完全不同。
    od_of = {}
    for jid, j in rows:
        ln = lane_scope.lane_of(j) or str(lane or "")
        # P142：`lane_scope.lane_of` 认不出支路时会给 'drama'，而这里只处理
        # 口播 / 代码视频 / 反推三路。老任务（没有 lane 字段）会因此被静默跳过，
        # 既不进"补上了"也不进"没补上"——失败率看起来永远是 0。认不出就用调用方给的支路。
        if ln not in ("talk", "codev", "reverse"):
            ln = str(lane or "")
        lane_of[jid] = ln
        od = _job_out_dir(j)
        od_of[jid] = od
        if od is None:
            # 取不到产出目录：这一段连派都派不出去，回来一定要说成"没补上"，
            # 不能悄悄从"要补几条"里消失（那会让失败率看起来永远是 0）。
            plan[jid] = 0
            continue
        ttl = _sum_ttl_of(j)
        if ln == "talk":
            todo.append((("s1", jid), _talk_summary, od, ttl))
            todo.append((("s2", jid), _script_head_of, od, ttl))
            plan[jid] = 2
        elif ln == "codev":
            todo.append((("s1", jid), _codev_summary, od, ttl))
            plan[jid] = 1
        elif ln == "reverse":
            todo.append((("s1", jid), _reverse_summary, od, ttl))
            todo.append((("s2", jid), _script_head_of, od, ttl))
            plan[jid] = 2
    t0 = time.time()
    got = _sum_many(todo, pool=pool or _sum_pool())
    warm = {}
    for k, v in (got or {}).items():
        try:
            tag, jid = k[0], k[1]
        except Exception:
            continue
        slot = warm.setdefault(jid, {})
        if tag == "s1" and isinstance(v, dict):
            slot.update(v)
        elif tag == "s2":
            slot["script_head"] = v or ""
    # P140：页面只知道"要补的几条里有几条补回来了"，不知道另外那几条为什么没回来。
    # 现在把"没补上"的也点出来（id + 派了几段）。一律报"没补上"，人只会当成偶发。
    ok_ids, fail = [], []
    for jid, segs in plan.items():
        slot = warm.get(jid) or {}
        hit = bool(slot)
        if lane_of.get(jid) in ("talk", "reverse"):
            # 口播 / 反推真正要的是那一行开场白；只有场记那半段回来也不算补上
            hit = bool(str(slot.get("script_head") or "").strip()) or bool(
                [k for k in slot if k != "script_head"])
        elif lane_of.get(jid) == "codev":
            # P142：只判"回来一个 dict"是不够的——空目录也会拼出一个全是空串和 0 的
            # 摘要（title 空、shots 0、frames 无），`bool(dict)` 为真，于是这条被
            # 当成"补上了"，而它明明什么都读不到。要有实字段才算补上。
            hit = any(slot.get(k) not in (None, "", 0) for k in
                      ("frames", "shots", "total_sec", "style", "ar", "music", "contact", "title"))
        if hit:
            ok_ids.append(jid)
        else:
            # P142：没补上要说清是哪一种。三种原因人要做的事完全不同：
            # 没有目录 → 看这条任务为什么没落盘；目录不在 → 盘上被清过；
            # 目录在但没摘要 → 这一趟真没写出摘要（试片 / 早期目录 / 还在写）。
            _od = od_of.get(jid)
            if not segs:
                _why = "这条任务没有产出目录"
            elif _od is None or not Path(_od).is_dir():
                _why = "产出目录在盘上不在了"
            else:
                _why = "目录里没有可读的摘要文件"
            fail.append({"id": jid, "segs": segs, "why": _why})
    return {"ok": True, "n": len(todo), "ids": ok_ids,
            "warm": {k: v for k, v in warm.items() if k in ok_ids},
            "ok_n": len(ok_ids), "fail": fail, "fail_n": len(fail),
            "ms": round((time.time() - t0) * 1000.0, 1)}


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


def _fs_stat(p):
    """一个文件在盘上的样子（不存在也要返回一行，前端才能显示"缺"而不是空白）。"""
    try:
        st = Path(p).stat()
        return {"name": Path(p).name, "bytes": int(st.st_size),
                "at": time.strftime("%m-%d %H:%M", time.localtime(st.st_mtime)), "ok": True}
    except Exception:
        return {"name": Path(p).name, "bytes": 0, "at": "", "ok": False}


def _count_in(d, pat):
    try:
        return sum(1 for _ in Path(d).glob(pat))
    except Exception:
        return 0


# ── P168：一次 scandir 顶掉一串 stat ─────────────────────────────────────
# `_talk_disk` 原来对 8 个文件各调一次 Path.stat()、再对 4 个目录各 glob 一遍。
# 光 frames 下 60 张 s*.png 就是 60 次独立系统调用；机械盘上一次约 1ms，
# 这块 320–360ms 里大半是它（P166 量过）。scandir 是"枚举目录"那一趟，
# 条目自带名字与属性（Windows 上就是 FindFirstFile 返回的那份数据），一次拿全。
def _dir_index(d):
    """目录快照：{文件名: (bytes, mtime, 是不是文件)}。目录不存在就给空表，不抛。"""
    out = {}
    try:
        with os.scandir(str(d)) as it:
            for e in it:
                try:
                    st = e.stat()
                    out[e.name] = (int(st.st_size), float(st.st_mtime), bool(e.is_file()))
                except OSError:
                    out[e.name] = (0, 0.0, False)
    except OSError:
        return out
    return out


def _stat_in(idx, name):
    """从 `_dir_index` 的快照里读一行，形状与 `_fs_stat` 一致（不存在也要有一行）。"""
    v = idx.get(name)
    if not v:
        return {"name": name, "bytes": 0, "at": "", "ok": False}
    return {"name": name, "bytes": int(v[0]),
            "at": time.strftime("%m-%d %H:%M", time.localtime(v[1])),
            "ok": bool(v[2])}


def _count_idx(idx, pat):
    """从快照里按通配数个数（只数普通文件，目录不算）。"""
    return sum(1 for k, v in idx.items() if v[2] and fnmatch.fnmatch(k, pat))


# ── P169：大目录的快照留一小会儿 ──────────────────────────────────────────
# 一条口播的 frames/html 有 13501 个 jpg，`os.scandir` 走一趟 230ms（机械盘）。
# 而 "点开明细 → 点预测 → 再点回明细" 是连着发生的，中间目录根本没有变化。
#
# 缓存只管**计数**这一件事，不管单个文件。原因：目录 mtime 只在"增删条目"时变，
# 改文件内容不变 —— 拿快照里的 st_size 去报"成片 61.0MB"就有可能报旧值。
# 所以 `_talk_disk` 里那 8 个关键文件仍旧逐个真 stat（8 次 5ms，可接受），
# 只有"这个目录里有几个 mp3 / 几张图"这种只看集合的计数走快照。
_DIR_IX_CACHE: dict = {}
_DIR_IX_LOCK = threading.Lock()
_DIR_IX_TTL = 20.0


def _dir_index_cached(d):
    """`_dir_index` 的短缓存版：目录 mtime 没变、且 20 秒内问过，就直接用那份。"""
    p = str(d)
    try:
        dmt = float(os.stat(p).st_mtime)
    except OSError:
        dmt = None
    now = time.time()
    if dmt is not None:
        with _DIR_IX_LOCK:
            hit = _DIR_IX_CACHE.get(p)
        if hit and hit[0] == dmt and (now - hit[1]) < _DIR_IX_TTL:
            return dict(hit[2])
    idx = _dir_index(p)
    if dmt is not None:
        with _DIR_IX_LOCK:
            if len(_DIR_IX_CACHE) > 64:
                _DIR_IX_CACHE.clear()
            _DIR_IX_CACHE[p] = (dmt, now, idx)
    return dict(idx)


def clear_dir_index_cache():
    """给单测用：清空目录快照缓存。"""
    with _DIR_IX_LOCK:
        _DIR_IX_CACHE.clear()


def _bytes_text(n):
    n = float(n or 0)
    if n >= 1024 * 1024:
        return "%.1fMB" % (n / 1048576.0)
    if n >= 1024:
        return "%.0fKB" % (n / 1024.0)
    return "%dB" % int(n)


def _state_of(marks, key, exists):
    """这一行该显示什么（P21 定口径，P22 抽出来给两个支路共用）。

    「缺」优先于「沿用」：快照说沿用了、盘上文件却没了，那是记录与事实不一致，
    不能因为记录写着 skip 就把这一行说成"还好"。这种情况另行告警。
    """
    if not exists:
        return "缺"
    m = str((marks or {}).get(key) or "").strip().lower()
    if m == "skip":
        return "沿用"
    if m in ("ok", "warn"):
        return "重算"
    # P28：全静音那次 T2 是 fail，第一版这行渲染成「—」——产物在、步骤却失败了，
    # 一个破折号读起来像"没记"，把"这一步没做成"吞掉了。
    if m in ("fail", "failed", "error"):
        return "失败"
    return "—"


def _rev_marks(marks):
    """P25 把接触表拆成 r2 之后，老快照里的 r2 是「节奏画像」。

    不搬家的话，打开一条 P24 之前的拆片任务，页面会把「画像沿用」写成「接触表沿用」——
    记录没错，是标签错位。判据：有 r3 就是新口径，没有就是老口径。
    """
    m = dict(marks or {})
    if m and "r3" not in m and "r2" in m:
        m["r3"] = m.pop("r2")
    return m


def _reverse_disk(out_dir, view, marks):
    """拆片侧「目录里有什么 · 这次用了什么」（P22）。

    拆片只有两个产物，但接触表不在 R1/R2 判据里：删掉它自检只报 △、详情照样
    说"可用"。这一块把"文件在不在、两份数是不是同一条片"摆到明面上。
    """
    out = Path(out_dir)
    marks = _rev_marks(marks)
    probe = view.get("probe") or {}
    base = view.get("pace") or {}
    media = probe.get("media") or {}
    stats = probe.get("shot_stats") or {}
    adv = base.get("advice") or {}
    f_probe = _fs_stat(out / "probe.json")
    f_sheet = _fs_stat(out / "probe" / "contact_sheet.jpg")
    f_pace = _fs_stat(out / "pace_baseline.json")

    items = []
    if f_probe["ok"]:
        brief1 = "probe.json · %d 镜 / %.2fs" % (int(stats.get("count") or 0),
                                                float(media.get("total_sec") or 0))
    else:
        brief1 = "缺 probe.json（R1 没落下产物）"
    items.append({"key": "r1", "label": "探测切片", "brief": brief1,
                  "state": _state_of(marks, "r1", f_probe["ok"])})

    if f_sheet["ok"]:
        brief_s = "probe/contact_sheet.jpg · %d 镜总览 / %s" % (
            int(stats.get("count") or 0), _bytes_text(f_sheet["bytes"]))
    else:
        brief_s = "缺 probe/contact_sheet.jpg（R2 没画；点「↻ 重算这一步」只补这一张）"
    items.append({"key": "r2", "label": "接触表", "brief": brief_s,
                  "state": _state_of(marks, "r2", f_sheet["ok"])})

    if f_pace["ok"]:
        brief2 = "pace_baseline.json · %d 镜" % int(base.get("shots") or 0)
        if adv.get("min_shot") is not None or adv.get("max_shot") is not None:
            brief2 += " min %.2fs / max %.2fs" % (float(adv.get("min_shot") or 0),
                                                 float(adv.get("max_shot") or 0))
        if adv.get("rate_pct") not in (None, ""):
            brief2 += " / %+.0f%%" % float(adv.get("rate_pct"))
    else:
        brief2 = "缺 pace_baseline.json（R3 没落下产物）"
    items.append({"key": "r3", "label": "节奏画像", "brief": brief2,
                  "state": _state_of(marks, "r3", f_pace["ok"])})

    alerts = []
    if f_probe["ok"] and not f_sheet["ok"]:
        alerts.append({"level": "warn",
                       "text": "接触表不见了：probe/contact_sheet.jpg —— P25 起它自己就是一步，"
                               "点「↻ 重算这一步 · 接触表」只补这一张，不用重探参考片"})
    if f_pace["ok"] and not f_probe["ok"]:
        alerts.append({"level": "bad",
                       "text": "有节奏画像却没有 probe.json —— 镜数/切点无从复核，这份画像是孤证"})
    if f_probe["ok"] and not f_pace["ok"]:
        alerts.append({"level": "warn",
                       "text": "有抽样分析却没有 pace_baseline.json —— 口播侧取不到这份基线"})
    n_probe = int(stats.get("count") or 0)
    n_pace = int(base.get("shots") or 0)
    if n_probe and n_pace and n_probe != n_pace:
        alerts.append({"level": "bad",
                       "text": "节奏画像 %d 镜 ≠ 抽样分析 %d 镜 —— 两份不是同一条片算出来的" % (n_pace, n_probe)})
    src_p = str(probe.get("src") or "")
    src_b = str(base.get("src") or "")
    if src_p and src_b and Path(src_p).name != Path(src_b).name:
        alerts.append({"level": "bad",
                       "text": "节奏画像的参考片 ≠ 抽样分析的参考片（%s / %s）"
                               % (Path(src_b).name, Path(src_p).name)})
    if src_p and not Path(src_p).is_file():
        alerts.append({"level": "warn",
                       "text": "参考片已不在原处：%s —— 不强制的话会沿用旧画像，再跑会直接失败" % src_p})

    return {"items": items, "alerts": alerts,
            "counts": {"shots": n_probe, "pace_shots": n_pace,
                       "sheet": bool(f_sheet["ok"])}}


# ── 「再跑一次会怎样」预测（P23）────────────────────────────────────────
# 目录并排只回答"盘上有什么"，可用户真正要判断的是"我改了这个再交一次，哪几步会重算"。
# 预测必须用**跑的时候那套判据本身**（lanes.talk._fresh / lanes.reverse.probe_ok …），
# 不能另写一份近似逻辑：两份逻辑一旦分叉，预测就会开始撒谎，比不预测更糟。
def _truthy(v):
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "on")


# 参数变了、判据却不看参数 —— 这是 P19「2 秒跑完、数一个没变」的根因。
# 预测里必须点名，否则用户改了参数还以为这次会按新参数重跑。
_PRED_LABELS = {
    "talk_voice": "音色", "talk_rate": "语速", "talk_style": "美术风格",
    "talk_motion": "镜头动效", "talk_render": "渲染通道", "talk_engine": "语音引擎",
    "talk_baseline": "参考基线",
    "talk_recipe": "镜头配方", "talk_zoom": "动效幅度", "talk_dir": "推拉方向",
    "reverse_scene": "切镜灵敏度", "reverse_sheet": "接触表镜数",
    "reverse_sheet_on": "接触表开关", "reverse_compare": "闭环比对",
}


# 这些值是"没指定/交给机器定"，不是用户改了参数，别在变更里点名
_AUTO_VALS = {"": True, "auto": True, "默认": True}


def _param_changes(prev_req, params, keys):
    """这次要用的参数 vs 上次跑记下的参数：只报**变了**的那几个（含旧→新）。"""
    prev_req = prev_req or {}
    params = params or {}
    out = []
    for k in keys:
        if k not in params:
            continue
        if str(params.get(k) or "").strip().lower() in _AUTO_VALS:
            continue
        if str(prev_req.get(k) or "").strip().lower() in _AUTO_VALS:
            # auto 是"没指定"，auto→html 不等于"改了通道"：判据本来就按实际 mode 比
            continue
        a = prev_req.get(k)
        b = params.get(k)
        if a is None and b in (None, ""):
            continue
        if str(a if a is not None else "").strip() == str(b if b is not None else "").strip():
            continue
        out.append({"key": k, "label": _PRED_LABELS.get(k, k),
                    "from": "" if a is None else str(a), "to": "" if b is None else str(b)})
    return out


def _pred_row(key, label, action, note):
    return {"key": key, "label": label, "action": action, "note": note}


def _cascade(rows, lane):
    """上游一步要重算/缺，下游就不可能沿用。

    真跑起来上游会覆写产物、mtime 变新，下游的"比上游新"判据必然失效。
    预测如果只按当前盘面各自算一遍，就会给出"R1 重算、R2 沿用"这种不存在的组合。

    但"下游"必须按判据的真实依赖算（_PRED_EDGES），不能按步骤顺序一把推下去：
    拆片的 R2 只写接触表、不碰 probe.json，它重画不会让 R3 的
    "pace 比 probe 新"失效。按顺序推会凭空说出一个不会发生的重算。
    """
    edges = _PRED_EDGES.get(str(lane or ""), {})
    dirty = [r["key"] for r in rows if r["action"] in ("重算", "缺")]
    changed = True
    while changed:
        changed = False
        for r in rows:
            if r["key"] in dirty:
                continue
            if any(r["key"] in edges.get(k, ()) for k in dirty):
                r["action"] = "重算"
                r["note"] = "上游有步骤要重算，产物会变新 —— 这一步跟着重做"
                dirty.append(r["key"])
                changed = True
    return rows


# 谁坏了谁会跟着坏：这张表必须和真跑时的判据一致，不能按"步骤顺序"想当然。
# 拆片侧的 r2（接触表）写完不碰 probe.json，所以它重画不会把 r3（画像）拖下来；
# 反过来 r1 重探会同时把 r2 和 r3 打翻（两张判据都拿 probe.json 的 mtime 比）。
_PRED_EDGES = {
    "talk": {"t1": ("t2", "t3", "t4", "t5"), "t2": ("t3", "t4", "t5"),
             "t3": ("t4", "t5"), "t4": ("t5",)},
    "reverse": {"r1": ("r2", "r3")},
}


def _down_map(rows, lane):
    """点「↻ 重算这一步」会把谁一起拖下来（P25）。

    只列"现在会沿用、点了就会重算"的那些下游：已经要重算的不必再提，
    质检（t6）每次都跑也不必提。前端拿它在按钮旁边直接写「连带 成片」，
    省掉"点完才发现还顺带重烧了成片"的意外。
    """
    edges = _PRED_EDGES.get(str(lane or ""), {})
    out = {}
    for r in rows:
        tails = edges.get(r["key"], ())
        out[r["key"]] = [x["label"] for x in rows
                         if x["key"] in tails and x["action"] == "沿用"]
    return out


def _pred_summary(rows, durs=None):
    reuse = [r for r in rows if r["action"] == "沿用"]
    redo = [r for r in rows if r["action"] == "重算"]
    miss = [r for r in rows if r["action"] == "缺"]
    if not rows:
        text = ""
    elif len(reuse) == len(rows):
        text = "预计 %d 步全部沿用（几秒就能跑完，数都是上次的）" % len(rows)
    elif not reuse:
        text = "预计 %d 步全部重算" % len(rows)
    else:
        text = "预计沿用 %d 步（%s），重算 %d 步（%s）" % (
            len(reuse), "、".join(r["label"] for r in reuse),
            len(redo), "、".join(r["label"] for r in redo) or "—")
    est_text = _est_text(rows, durs)
    return {"reuse": len(reuse), "redo": len(redo), "miss": len(miss), "text": text,
            "est_text": est_text,
            "est_sec": round(sum(float(r.get("est") or 0) for r in rows), 1)}


def _predict_talk(out_dir, params):
    """口播：照 T1..T6 各自的 skip 判据算一遍，什么都不写盘。"""
    from lanes.talk import _fresh, _final_ok
    out = Path(out_dir)
    params = params or {}
    force = _truthy(params.get("talk_force") or params.get("force"))
    fstep = str(params.get("talk_force_step") or "").strip().lower()
    rows = []

    def step(key, label, target, deps, reuse_why, miss_why):
        t = out / target
        if not t.is_file() or t.stat().st_size <= 0:
            rows.append(_pred_row(key, label, "缺", miss_why))
            return
        if force:
            rows.append(_pred_row(key, label, "重算", "勾了「忽略已有产物（强制重算）」"))
            return
        if fstep == key:
            # P24：人明确点了「重算这一步」，判据不再省它
            rows.append(_pred_row(key, label, "重算", "你点了「重算这一步」（只这一步失效，下游跟着重做）"))
            return
        d = [out / x for x in deps]
        if _fresh(t, d):
            rows.append(_pred_row(key, label, "沿用", reuse_why))
        else:
            rows.append(_pred_row(key, label, "重算", "上游 %s 比它新（或上游缺），判据要求重做"
                                  % "、".join(deps)))

    step("t1", "口播稿", "narration.json", ["input.txt"],
         "narration.json 比 input.txt 新", "没有 narration.json（T1 没跑）")
    step("t2", "语音轨", "voice.json", ["narration.json"],
         "voice.json 比 narration.json 新", "没有 voice.json（T2 没合成）")
    step("t3", "图形编排", "shot_plan.json", ["voice.json"],
         "shot_plan.json 比 voice.json 新", "没有 shot_plan.json（T3 没排）")
    step("t4", "图板", "frames/frames.json", ["shot_plan.json"],
         "frames.json 比 shot_plan.json 新", "没有 frames/frames.json（T4 没渲）")
    step("t5", "成片", "final/E01.mp4", ["frames/frames.json", "voice.json"],
         "final/E01.mp4 比 frames/voice 新", "没有 final/E01.mp4（T5 没合成）")

    # T4 还有一条：渲染通道和上次不一样就必须重渲（P6 的通道切换）
    want = str(params.get("talk_render") or "").strip().lower()
    r4 = next((r for r in rows if r["key"] == "t4"), None)
    try:
        prev_mode = str((json.loads((out / "frames" / "frames.json").read_text(encoding="utf-8"))
                         or {}).get("mode") or "pil").lower()
    except Exception:
        prev_mode = ""
    if r4 and want in ("pil", "html") and r4["action"] == "沿用" and prev_mode and prev_mode != want:
        r4["action"] = "重算"
        r4["note"] = "上次是 %s 通道，这次要 %s —— 通道变了必须重渲" % (prev_mode, want)
    elif r4 and want == "auto" and prev_mode:
        # auto 由本机能力决定（有 Chrome 走 html）。预测只能说到这儿，别把"会沿用"说死
        r4["note"] += "；通道 auto 到跑的时候才解析（上次是 %s，若解析成 html 会重渲）" % prev_mode

    # T5 还有一条：成片得真的能读、时长对得上（半截 mp4 会被判成"能用"的老坑）
    r5 = next((r for r in rows if r["key"] == "t5"), None)
    if r5 and r5["action"] == "沿用":
        try:
            tot = float((json.loads((out / "voice.json").read_text(encoding="utf-8")) or {})
                        .get("total_sec") or 0)
        except Exception:
            tot = 0.0
        ok, note = _final_ok(out / "final" / "E01.mp4", tot)
        if ok is False:
            r5["action"] = "重算"
            r5["note"] = "已有成片不完整（%s），会按半成品重烧" % note

    _cascade(rows, "talk")
    rows.append(_pred_row("t6", "质检", "重算", "质检每次都重跑，不复用上次的结论"))

    changes = _param_changes(params.get("_prev_req"), params,
                             ["talk_voice", "talk_rate", "talk_style", "talk_motion",
                              "talk_render", "talk_engine", "talk_baseline",
                              "talk_recipe", "talk_zoom", "talk_dir"])
    # 配方/幅度/方向变了 → 动效片段与成片都得重编（P32）。不能只看"键变了没"：
    # 上次没记配方时等价于默认 3%/semantic，得比展开后的实际值，否则预检说
    # "参数没变"、T5 却整段重编——预测和事实对不上，页面就在撒谎。
    _pr = params.get("_prev_req") or {}
    try:
        _now = {"motion": str(params.get("talk_motion") or "kenburns").lower(),
                "zoom": round(float(params.get("talk_zoom") or 1.03), 4),
                "dir": str(params.get("talk_dir") or "semantic")}
        _then = {"motion": str(_pr.get("talk_motion") or "kenburns").lower(),
                 "zoom": round(float(_pr.get("talk_zoom") or 1.03), 4),
                 "dir": str(_pr.get("talk_dir") or "semantic")}
    except (TypeError, ValueError):
        _now, _then = {}, {}
    if _now and _now != _then and r5 is not None:
        if r5["action"] == "沿用":
            r5["action"] = "重算"
        r5["note"] = ("镜头动效 %.0f%%/%s → %.0f%%/%s：动效片段与成片都要重编"
                      % ((_then["zoom"] - 1) * 100, _then["dir"],
                         (_now["zoom"] - 1) * 100, _now["dir"]))
        r4n = next((r for r in rows if r["key"] == "t4"), None)
        if r4n is not None and r4n["action"] == "沿用":
            r4n["note"] += "；图板本身不受配方影响"
        if params.get("talk_recipe") and not any(c.get("key") == "talk_recipe" for c in changes):
            changes.insert(0, {"key": "talk_recipe", "label": "镜头配方",
                               "from": str(_pr.get("talk_recipe") or ""),
                               "to": str(params.get("talk_recipe") or "")})

    pred = _pred_summary(rows, (params or {}).get("_durs"))
    pred.update({"rows": rows, "changes": changes, "down": _down_map(rows, "talk"),
                 "force": force, "force_key": "talk_force",
                 "force_step": fstep, "step_key": "talk_force_step"})
    return pred


def _predict_reverse(out_dir, params):
    """拆片：R1/R2 两条判据原样复用；外加"参数变了但判据不看参数"的点名。"""
    from lanes.reverse import probe_ok, pace_ok, sheet_ok, _json_doc, SCRIPTS_DIR
    out = Path(out_dir)
    params = params or {}
    force = _truthy(params.get("reverse_force") or params.get("force"))
    fstep = str(params.get("reverse_force_step") or "").strip().lower()
    rows = []

    pf, pacef = out / "probe.json", out / "pace_baseline.json"
    src = str(params.get("reverse_src") or "").strip()
    gone = ""
    if src:
        # 和真正跑的时候同一个解析口径（反向 resolve_src）：相对路径按项目根解析
        sp = Path(src).expanduser()
        if not sp.is_absolute():
            sp = SCRIPTS_DIR.parent / sp
        if not sp.is_file():
            gone = str(sp)
        else:
            src = str(sp.resolve())
    else:
        try:
            src = str((json.loads(pf.read_text(encoding="utf-8")) or {}).get("src") or "")
        except Exception:
            src = ""

    if gone:
        rows.append(_pred_row("r1", "探测切片", "重算",
                              "参考片不存在：%s —— 提交上去 R1 会直接失败" % gone))
    elif not pf.is_file():
        rows.append(_pred_row("r1", "探测切片", "缺", "没有 probe.json（R1 没跑）"))
    elif force:
        rows.append(_pred_row("r1", "探测切片", "重算", "勾了「忽略已有产物（强制重算）」"))
    elif fstep == "r1":
        rows.append(_pred_row("r1", "探测切片", "重算",
                              "你点了「重算这一步」（重探参考片，接触表与画像跟着重做）"))
    else:
        try:
            want_scene = float(params.get("reverse_scene") or 0.30)
        except Exception:
            want_scene = 0.30
        ok, info = probe_ok(pf, src if src else None, want_scene=want_scene)
        rows.append(_pred_row("r1", "探测切片", "沿用" if ok else "重算",
                              ("probe.json 可用（%s）" % info) if ok
                              else "probe.json 不能沿用：%s" % info))

    pd, _pwhy = _json_doc(pf)      # 接触表与画像都拿它复核，先读一次
    # R2 接触表（P25 从 R1 里拆出来）：只认这张图本身
    sf = out / "probe" / "contact_sheet.jpg"
    sheet_on = params.get("reverse_sheet_on")
    if sheet_on is not None and not _truthy(sheet_on):
        rows.append(_pred_row("r2", "接触表", "缺",
                              "接触表开关关着，这次不画（详情那栏会空着）"))
    elif force:
        rows.append(_pred_row("r2", "接触表", "重算", "勾了「忽略已有产物（强制重算）」"))
    elif fstep == "r2":
        rows.append(_pred_row("r2", "接触表", "重算",
                              "你点了「重算这一步」（只补这一张图，probe 与画像不动）"))
    elif not sf.is_file():
        rows.append(_pred_row("r2", "接触表", "缺", "没有 probe/contact_sheet.jpg（R2 没画）"))
    else:
        sok, sinfo = sheet_ok(out, pd)
        try:
            newer = sf.stat().st_mtime >= pf.stat().st_mtime
        except OSError:
            newer = False
        if sok and newer:
            rows.append(_pred_row("r2", "接触表", "沿用",
                                  "接触表可用（%s）且比 probe.json 新" % sinfo))
        else:
            rows.append(_pred_row("r2", "接触表", "重算",
                                  "接触表不能沿用：%s" % (sinfo if not sok else "比 probe.json 旧")))

    if not pacef.is_file():
        rows.append(_pred_row("r3", "节奏画像", "缺", "没有 pace_baseline.json（R3 没跑）"))
    elif force:
        rows.append(_pred_row("r3", "节奏画像", "重算", "勾了「忽略已有产物（强制重算）」"))
    elif fstep == "r3":
        rows.append(_pred_row("r3", "节奏画像", "重算",
                              "你点了「重算这一步」（只重算画像；probe 与接触表不动）"))
    elif pd is None:
        rows.append(_pred_row("r3", "节奏画像", "重算", "缺可用的 probe.json，画像没法判"))
    else:
        ok, info = pace_ok(pacef, pd)
        try:
            newer = pacef.stat().st_mtime >= pf.stat().st_mtime
        except OSError:
            newer = False
        if ok and newer:
            rows.append(_pred_row("r3", "节奏画像", "沿用",
                                  "pace_baseline.json 可用（%s）且比 probe.json 新" % info))
        else:
            rows.append(_pred_row("r3", "节奏画像", "重算",
                                  "画像不能沿用：%s" % (info if not ok else "比 probe.json 旧")))

    _cascade(rows, "reverse")

    # 接触表镜数/开关/闭环仍不在判据里：改了照样沿用，必须明说。
    # 切镜灵敏度 P26 起已进判据（probe_ok 比 params.scene_tau），不再列在这里——
    # 否则上面那行会写"判据不看参数、仍会沿用"，与下面 R1 判成重算自相矛盾。
    changes = _param_changes(params.get("_prev_req"), params,
                             ["reverse_sheet", "reverse_sheet_on", "reverse_compare"])
    pred = _pred_summary(rows, (params or {}).get("_durs"))
    pred.update({"rows": rows, "changes": changes, "down": _down_map(rows, "reverse"),
                 "force": force, "force_key": "reverse_force",
                 "force_step": fstep, "step_key": "reverse_force_step"})
    return pred


def _last_req(out_dir):
    """这个目录最近一次跑记下的参数（拿去和"这次填的表"对照，才说得清哪几个参数变了）。"""
    d = Path(out_dir) / ".snapshots"
    try:
        files = sorted(d.glob("*.json"), key=lambda x: x.stat().st_mtime)
    except Exception:
        return {}, ""
    for f in reversed(files):
        try:
            doc = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        req = doc.get("req") or {}
        if isinstance(req, dict) and req:
            return req, str(doc.get("jid") or f.stem)
    return {}, ""


def _last_durs(out_dir):
    """这个目录最近一次跑，每步各花了多少秒（P26）。

    来源只能是快照里的 durs（P26 起写）——盘上的 mtimes 只能看出先后，
    看不出"这一步本身跑了多久"。没有就返回 {}，预测照旧不标耗时。
    """
    d = Path(out_dir) / ".snapshots"
    try:
        files = sorted(d.glob("*.json"), key=lambda x: x.stat().st_mtime)
    except Exception:
        return {}
    for f in reversed(files):
        try:
            doc = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        durs = doc.get("durs")
        if isinstance(durs, dict) and durs:
            return {str(k): float(v) for k, v in durs.items()
                    if isinstance(v, (int, float)) and v >= 0}
    return {}


def _est_text(rows, durs):
    """按上次每步耗时，估算"这次要重算的那几步"一共大概几秒。

    只用有记录的步骤：第一次跑（没有快照）就老实说"没底"，不编数字。
    """
    durs = durs or {}
    parts, total, unknown = [], 0.0, 0
    for r in rows:
        if r.get("action") == "沿用":
            continue
        sec = durs.get(str(r.get("key") or ""))
        r["est"] = round(float(sec), 1) if sec is not None else None
        if sec is None:
            unknown += 1
            continue
        total += float(sec)
        parts.append("%s ~%ds" % (r.get("label") or r.get("key"), max(1, round(float(sec)))))
    if not parts:
        return ""
    head = "预计耗时约 %ds（%s）" % (max(1, round(total)), "、".join(parts))
    if unknown:
        head += "；另有 %d 步没跑过，计不进" % unknown
    return head


def _with_predict(disk, lane, out_dir, req):
    """目录块 + 「再按上次这套参数跑一次会怎样」（详情页用：参数来自这条任务的 req）。"""
    try:
        if isinstance(req, dict) and req:
            req = dict(req)
            req["_prev_req"] = req
        disk["predict"] = _predict(lane, out_dir, req or {})
    except Exception as e:
        disk["predict"] = {"rows": [], "changes": [], "text": "预测失败：%s" % e}
    return disk


def _predict(lane, out_dir, params=None):
    """给体检/详情用：这个目录 + 这套参数，现在再交一次会怎么跑。"""
    out = Path(out_dir)
    if not out.is_dir():
        return {"rows": [], "changes": [], "reuse": 0, "redo": 0, "miss": 0,
                "text": "目录还不存在，这次会从零跑一遍", "force": False, "force_key": ""}
    if isinstance(params, dict) and "_durs" not in params:
        params = dict(params)
        params["_durs"] = _last_durs(out)
    _lane = str(lane or "talk").strip()
    if _lane == "reverse":
        return _predict_reverse(out, params)
    if _lane == "cut":
        return _predict_cut(out, params)
    return _predict_talk(out, params)


def _predict_cut(out_dir, params):
    """轻剪辑：如实说"没有沿用"，别拿"会沿用几步"骗人。

    C1–C4 里 C2 每次都先 `parts/*.mp4` 全删再重切（P34 的实现），
    C1 每次重写 plan.json——这条支路压根没有 skip 判据。
    所以这里的预测只有一句：**提交就从头切一遍**，代价写在 est_text 里。
    """
    out = Path(out_dir)
    params = params or {}
    rows = [
        _pred_row("c1", "校验剪辑单", "重算", "C1 每次都重写 plan.json（会把上次那张单覆盖掉）"),
        _pred_row("c2", "切段", "重算", "C2 每次先删空 parts/ 再逐段重切"),
        _pred_row("c3", "拼成片", "重算", "C3 依赖 C2 的片段，必然重做"),
        _pred_row("c4", "素材包", "重算", "C4 逐段算 sha256，必然重做"),
    ]
    has_final = (out / "final" / "E01.mp4").is_file()
    secs = 0.0
    try:
        pj = json.loads((out / "plan.json").read_text(encoding="utf-8")) or {}
        secs = float(sum(float(r.get("dur") or 0) for r in (pj.get("ranges") or [])) or 0)
    except Exception:
        secs = 0.0
    est_sec = max(6, int(secs * 0.45 + 4)) if secs else 0
    est = ("这条片子约 %.1fs，实测逐段重编码 + 拼接约 %ds（1080×1920，i7-8750H）"
           % (secs, est_sec)) if secs else ""
    text = "剪这一支路没有沿用判据：提交就从校验重跑到素材包"
    if has_final:
        text += "；这个目录里已有的成片与片段会被覆盖"
    return {"rows": rows, "changes": [], "reuse": 0, "redo": len(rows), "miss": 0,
            "text": text, "est_text": est, "est_sec": est_sec,
            "force": False, "force_key": "",
            "caution": ""}


def _cut_disk(out_dir):
    """「目录里有什么」：剪辑单 / 片段 / 成片 / 素材包 四行，外加两条真告警。

    只读盘。告警只写"能判死"的：段数和 parts 数对不上、有成片没剪辑单这种。
    """
    out = Path(out_dir)
    pj = None
    try:
        pj = json.loads((out / "plan.json").read_text(encoding="utf-8")) or {}
    except Exception:
        pj = None
    parts = sorted((out / "parts").glob("*.mp4")) if (out / "parts").is_dir() else []
    final = out / "final" / "E01.mp4"
    bundle = out / "bundle" / "edit.json"
    ranges = (pj or {}).get("ranges") or []
    items, alerts = [], []

    def fs(p):
        try:
            return p.stat().st_size if p.is_file() else 0
        except OSError:
            return 0

    items.append({"key": "c1", "label": "剪辑单",
                  "brief": ("%d 段 · 共 %.2fs" % (len(ranges),
                                                  sum(float(r.get("dur") or 0) for r in ranges)))
                  if ranges else ("plan.json 在（内容读不出）" if (out / "plan.json").is_file() else "—"),
                  "state": "重算" if ranges else "缺"})
    items.append({"key": "c2", "label": "切段",
                  "brief": ("%d 段片段 · %.1f MB" % (len(parts),
                                                     sum(fs(p) for p in parts) / 1048576.0))
                  if parts else "—",
                  "state": "重算" if parts else "缺"})
    items.append({"key": "c3", "label": "成片",
                  "brief": ("final/E01.mp4 · %.2f MB" % (fs(final) / 1048576.0)) if fs(final) else "—",
                  "state": "重算" if fs(final) else "缺"})
    items.append({"key": "c4", "label": "素材包",
                  "brief": "bundle/edit.json 在" if fs(bundle) else "—",
                  "state": "重算" if fs(bundle) else "缺"})

    if ranges and len(parts) and len(parts) != len(ranges):
        alerts.append({"level": "bad",
                       "text": "剪辑单写着 %d 段，parts/ 里只有 %d 个片段 —— 上次切到一半断了"
                               % (len(ranges), len(parts))})
    if not ranges and (parts or fs(final)):
        alerts.append({"level": "bad",
                       "text": "有片段/成片但没有 plan.json —— 这目录不是这条支路剪的，或者被删过"})
    if ranges and fs(final):
        # 单子对不上时最有用的信息：这次提交会把上次的成片覆盖掉
        alerts.append({"level": "warn",
                       "text": "这个目录已经有成片（final/E01.mp4）；提交会覆盖它和 parts/"})
    return {"items": items, "alerts": alerts}


# ── 音色表（P28）──────────────────────────────────────────────────────
# 以前 UI 只有 4 个硬编码音色（云希/云健/晓晓/晓伊），而 edge-tts 实际有几十个
# 中文音色。这里向 edge-tts 要一份真的，缓存 7 天；拉不到就退回内置 4 个并说明原因
# —— 宁可说"只有兜底 4 个"，也不假装列表是完整的。
_VOICE_TTL = 7 * 86400
_VOICE_CN = {
    "zh-CN-YunxiNeural": "云希", "zh-CN-YunjianNeural": "云健",
    "zh-CN-XiaoxiaoNeural": "晓晓", "zh-CN-XiaoyiNeural": "晓伊",
    "zh-CN-YunyangNeural": "云扬", "zh-CN-YunfengNeural": "云枫",
    "zh-CN-YunhaoNeural": "云皓", "zh-CN-YunjieNeural": "云杰",
    "zh-CN-YunxiaNeural": "云夏", "zh-CN-YunyeNeural": "云野",
    "zh-CN-XiaochenNeural": "晓辰", "zh-CN-XiaohanNeural": "晓涵",
    "zh-CN-XiaomengNeural": "晓梦", "zh-CN-XiaomoNeural": "晓墨",
    "zh-CN-XiaoqiuNeural": "晓秋", "zh-CN-XiaoruiNeural": "晓睿",
    "zh-CN-XiaoshuangNeural": "晓双", "zh-CN-XiaoyanNeural": "晓颜",
    "zh-CN-XiaoyouNeural": "晓悠", "zh-CN-XiaozhenNeural": "晓甄",
}
_VOICE_FALLBACK = [
    {"id": "zh-CN-YunxiNeural", "label": "云希 · 男声（沉稳叙述）", "gender": "Male",
     "locale": "zh-CN", "recommended": True},
    {"id": "zh-CN-YunjianNeural", "label": "云健 · 男声（低哑悬疑）", "gender": "Male",
     "locale": "zh-CN", "recommended": True},
    {"id": "zh-CN-XiaoxiaoNeural", "label": "晓晓 · 女声（清亮）", "gender": "Female",
     "locale": "zh-CN", "recommended": True},
    {"id": "zh-CN-XiaoyiNeural", "label": "晓伊 · 女声（年轻）", "gender": "Female",
     "locale": "zh-CN", "recommended": True},
]


def _voices_cache_file():
    return Path(__file__).resolve().parent.parent / ".cache" / "voices.json"


# 下拉很窄，label 不能塞 voice id（会被截成"云希 · 男声（zh-…"）。原来这 4 个
# 带使用场景的说明最好用，保留；其余用"中文名/英文名 · 性别"。
_VOICE_DESC = {
    "zh-CN-YunxiNeural": "云希 · 男声（沉稳叙述）",
    "zh-CN-YunjianNeural": "云健 · 男声（低哑悬疑）",
    "zh-CN-XiaoxiaoNeural": "晓晓 · 女声（清亮）",
    "zh-CN-XiaoyiNeural": "晓伊 · 女声（年轻）",
    # P120：方言音色也常被选（东北官话讲悬疑、陕西话讲市井），下拉里得能认出中文名，
    # 否则一堆「XiaobeiNeural」看不出男女、听不出腔调。
    "zh-CN-liaoning-XiaobeiNeural": "小北 · 女声（东北官话）",
    "zh-CN-shaanxi-XiaoniNeural": "晓妮 · 女声（陕西话）",
    "zh-CN-henan-YundengNeural": "云登 · 男声（河南话）",
    "zh-CN-shandong-YunxiangNeural": "云翔 · 男声（山东话）",
    "zh-CN-sichuan-YunxiNeural": "云希 · 男声（四川话）",
    "zh-HK-HiuMaanNeural": "曉曼 · 女声（粤语）",
    "zh-HK-WanLungNeural": "雲龍 · 男声（粤语）",
    "zh-TW-HsiaoChenNeural": "曉臻 · 女声（台湾）",
    "zh-TW-YunJheNeural": "雲哲 · 男声（台湾）",
}


def _voice_label(item):
    vid = str(item.get("id") or "")
    if vid in _VOICE_DESC:
        return _VOICE_DESC[vid]
    gender = str(item.get("gender") or "")
    cn = _VOICE_CN.get(vid)
    name = cn or str(item.get("friendly") or vid)
    g = "男声" if gender == "Male" else "女声" if gender == "Female" else ""
    return ("%s · %s" % (name, g)) if (g and name) else name or vid


def _voices_live():
    """向 edge-tts 要一份中文音色表。返回 (items|None, 原因)。"""
    try:
        import asyncio
        import voice_track
        mod = voice_track._ensure_edge_tts()
        raw = asyncio.run(mod.list_voices())
    except Exception as e:
        return None, "%s: %s" % (type(e).__name__, str(e)[:140])
    items = []
    for v in raw or []:
        loc = str(v.get("Locale") or "")
        if not loc.lower().startswith("zh"):
            continue
        vid = str(v.get("ShortName") or "").strip()
        if not vid:
            continue
        it = {"id": vid, "locale": loc, "gender": str(v.get("Gender") or ""),
              "friendly": str(v.get("FriendlyName") or "").split(" Online")[0].replace("Microsoft ", ""),
              "recommended": vid in _VOICE_CN}
        it["label"] = _voice_label(it)
        items.append(it)
    items.sort(key=lambda x: (not x["recommended"], x["id"]))
    if not items:
        return None, "edge-tts 返回了列表，但里面没有中文音色"
    return items, ""


def _voices(refresh=False):
    """音色表：live → 缓存 → 内置兜底。返回一份带出处的 dict。"""
    cf = _voices_cache_file()
    doc = None
    try:
        if cf.is_file():
            doc = json.loads(cf.read_text(encoding="utf-8"))
    except Exception:
        doc = None
    now = time.time()
    if doc and not refresh and doc.get("items") and (now - float(doc.get("ts") or 0)) < _VOICE_TTL:
        n = len(doc["items"])
        return {"items": doc["items"], "source": "cache", "count": n,
                "fetched_at": doc.get("fetched_at") or "",
                "text": "音色表：%d 个中文音色（缓存于 %s）" % (n, doc.get("fetched_at") or "?")}

    items, why = _voices_live()
    if items:
        stamp = time.strftime("%Y-%m-%d %H:%M")
        try:
            cf.parent.mkdir(parents=True, exist_ok=True)
            cf.write_text(json.dumps({"ts": now, "fetched_at": stamp, "items": items},
                                     ensure_ascii=False, indent=1), encoding="utf-8")
        except Exception:
            pass                      # 缓存写不进去不影响这次返回
        return {"items": items, "source": "live", "count": len(items),
                "fetched_at": stamp,
                "text": "音色表：%d 个中文音色（刚从 edge-tts 拉取）" % len(items)}

    if doc and doc.get("items"):
        n = len(doc["items"])
        return {"items": doc["items"], "source": "cache-stale", "count": n,
                "fetched_at": doc.get("fetched_at") or "",
                "text": "音色表：%d 个（%s 的缓存，这次没拉到在线列表：%s）"
                        % (n, doc.get("fetched_at") or "?", why)}
    return {"items": _VOICE_FALLBACK, "source": "fallback",
            "count": len(_VOICE_FALLBACK), "fetched_at": "",
            "text": "音色表：只有内置 %d 个（拉不到 edge-tts：%s）"
                    % (len(_VOICE_FALLBACK), why)}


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
        src = Path(__file__).resolve().parents[1] / src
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

class Lanes_Mixin:
    # ── 页面 ──────────────────────────────────────────────
    def _h_get_lanes_page(self, ctx):
        with jobs_lock:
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
            caps = dict((load_config() or {}).get("max_concurrent_lanes") or {})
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
        with jobs_lock:
            job = jobs.get(jid)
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
        p = Path(__file__).resolve().parent.parent / "logs" / "list-time.json"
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
        with jobs_lock:
            rows = [(jid, dict(j)) for jid, j in jobs.items()]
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
        with jobs_lock:
            job = dict(jobs.get(jid) or {})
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
        _hit = _detaicache.get("codev", jid, _sig)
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
                "state": _jr._job_gate_state(jid),
                "confirmed": bool(_jr._job_gate_ok(jid)),
                "waiting": _jr._job_gate_state(jid) == "waiting",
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
                "can_patch": (_jr._job_gate_state(jid) == "waiting"),
                "rev": _jr._job_gate_rev(jid),
                "rev_note": _jr._job_gate_rev_note(jid),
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
                "frames_alive": _jr.job_frames_alive(jid),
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
        with jobs_lock:
            job = dict(jobs.get(jid) or {})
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
        _jr.set_gate_by(jid, _by)
        ok = _jr.gate_mark(jid, why="detail-button")
        if not ok:
            self._send_json({"error": "门票没发出去（任务已不在运行表里）"}, 409)
            return
        self._send_json({"ok": True, "id": jid,
                         "gate": {"confirmed": True,
                                  "state": _jr._job_gate_state(jid)}}) 

    def _h_post_job_open_note(self, ctx):
        """POST /api/job/<id>/open-note（P130）

        "点开了某一条"这个动作的记账口。前端只在用户**手动点开**详情时调它
        （轮询刷新不调），所以一条任务被盯着看十分钟也只记一次——这是它和
        "打开支路"（每次进列表都算）的分工，也是预热权重里 open 值 3 条的由来。

        只记事实，不改任务状态，也不碰产物。任务不在表里就老实回 404。
        """
        jid = ctx.m.group(1)
        with jobs_lock:
            job = dict(jobs.get(jid) or {})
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
        with jobs_lock:
            job = dict(jobs.get(jid) or {})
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
        with jobs_lock:
            job = dict(jobs.get(jid) or {})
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
        with jobs_lock:
            job = dict(jobs.get(jid) or {})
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
        doc = _jr.frames_alive_mark(jid, ok, picks=picks, hits=d.get("hits"),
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
        with jobs_lock:
            job = dict(jobs.get(jid) or {})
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
        with jobs_lock:
            job = dict(jobs.get(jid) or {})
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
        with jobs_lock:
            job = dict(jobs.get(jid) or {})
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
        state = _jr._job_gate_state(jid)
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
        _jr.set_gate_by(jid, _via)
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
                         "gate": {"state": _jr._job_gate_state(jid),
                                  "rev": _jr._job_gate_rev(jid)}})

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
        with jobs_lock:
            job = jobs.get(jid)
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

        _jr.gate_reset(jid, why="reopen")
        _prev_gate = ""
        _reopens = 1
        try:
            _rot = _cv.gate_rotate(out_dir)          # 上一轮的门账收进 gate.prev<n>.json
            _prev_gate = _rot.get("prev") or ""
            _reopens = int(_rot.get("reopens_total") or 0) + 1
        except Exception:
            pass
        with jobs_lock:
            j = jobs.get(jid)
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
                with jobs_lock:
                    if jid not in jobs:
                        return
                    jobs[jid]["steps"] = steps
                    jobs[jid]["last_update"] = time.time()
                    _save_job(jid, jobs[jid])

            try:
                _c = dict(cfg)
                _c.pop("_step_mode", None)
                _ctx = build_lane_context("codev", "", out_dir, _c, cb, True, jid)
                res = Runner(_cv.CODEV_PIPELINE).run(_ctx) or {}
                with jobs_lock:
                    if jid not in jobs:
                        return
                    jj = jobs[jid]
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
                with jobs_lock:
                    if jid not in jobs:
                        return
                    jobs[jid]["status"] = "error"
                    jobs[jid]["errors"] = ["重开门时被安全守卫中断（SystemExit）"]
                    jobs[jid]["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    _save_job(jid, jobs[jid])
            except Exception as e:
                with jobs_lock:
                    if jid not in jobs:
                        return
                    jobs[jid]["status"] = "error"
                    jobs[jid]["errors"] = [str(e)]
                    jobs[jid]["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    _save_job(jid, jobs[jid])

        threading.Thread(target=_run, name="codev-reopen-%s" % jid, daemon=True).start()
        self._send_json({"ok": True, "id": jid, "reopen": True,
                         "src_bytes": len(src_text.encode("utf-8")),
                         "gate": {"state": "sampling", "reopen_count": _reopens,
                                  "round": (_cv.gate_prev(out_dir) or {}).get("round", 1)}})

    def _h_post_job_codev_rerun(self, ctx):
        """POST /api/job/<id>/codev/rerun（P133 的旧口；P134 起是一层薄壳）

        老前端、老脚本还在打这条路径。它现在只做一件事：收口到通用续跑口，
        并且只放 codev——别让这条 codev 的路由被当成"所有支路都能从这儿进"。
        """
        return self._h_post_job_lane_rerun(ctx, only="codev")

    def _h_post_job_lane_rerun(self, ctx, only=None):
        """POST /api/job/<id>/rerun（P134）：所有支路共用的一条续跑口。

        P133 的定位没变：`/api/job/<id>/restart` 由 lane_scope 判，支路一律 400
        「这是支路任务，不能从主线重启」。而支路任务的可重放材料本来就在
        `job.config`（codev 的剪辑表、reverse 的参考片、cut 的源片与剪辑单）或
        产出目录（talk 的 `input.txt`）里，所以这条口子只做一件事：照原配置、
        在同一产出目录，从第一条不满足产出判据的步骤往下跑。

        和 reopen 的区别要写清（两条路都通向 C1，容易混）：
        - **reopen** 是「出片之后改了表、要再出一版」，要求盘上 edit.json / edit_src.json
          都在（它要把改过的源表钉回记录）。
        - **rerun** 是「这条挂了，照原样再来一次」，盘上可能什么都没有——它只认
          job.config 与 input.txt，不认盘上的那张表。

        走的是主线同一个 `run_lane`（不是自己手搭上下文）：checks、run.json 收尾、
        boot trace 全都跟正常提交一致，续跑出来的片子才和重提一条长得一样。
        P133 只给 codev 开了这条路且手搭上下文，codev 续跑因此跳过了质检——
        这一批顺手对齐，四条支路一条路。

        不许在跑着的时候再点一次：同目录两路会写同一批中间文件（P96 那类串写）。
        """
        jid = ctx.m.group(1)
        _by_try = ""
        try:
            _bdt = ctx.data if isinstance(getattr(ctx, "data", None), dict) else {}
            _by_try = str(_bdt.get("by") or "api")[:40]
        except Exception:
            _by_try = "api"
        with jobs_lock:
            job = jobs.get(jid)
            if job is None:
                self._send_json({"error": "任务不存在"}, 404)
                return
            _lane_j = str(job.get("lane") or "drama")
            _od_try = _job_out_dir(job)
            if only and _lane_j != only:
                rerun_try_log(_od_try, False, "不是%s，续跑走通用的口子" % only,
                              400, _lane_j, jid, _by_try)
                self._send_json({"error": "任务「%s」不是%s，续跑走通用的 /api/job/<id>/rerun"
                                 % (jid, only)}, 400)
                return
            if _lane_j == "drama":
                rerun_try_log(_od_try, False, "主线任务，续跑走它的 /restart",
                              400, _lane_j, jid, _by_try)
                self._send_json({"error": "任务「%s」是主线任务，续跑走它的 /restart" % jid}, 400)
                return
            st = str(job.get("status") or "")
            if st in ("running", "queued"):
                rerun_try_log(_od_try, False, "还在跑（%s），等它收尾再续跑" % st,
                              409, _lane_j, jid, _by_try)
                self._send_json({"error": "这条还在跑（%s），等它收尾再续跑" % st}, 409)
                return
            job = dict(job)
        lane = str(job.get("lane") or "")
        cfg = dict(job.get("config") or {})
        out_dir = _job_out_dir(job)
        if out_dir is None:
            self._send_json({"error": "这条任务没有产出目录，不能就地续跑"}, 409)
            return
        _ok, mat, _why = lane_rerun_material(lane, cfg, out_dir)
        if not _ok:
            rerun_try_log(out_dir, False, _why, 409, lane, jid, _by_try)
            self._send_json({"error": _why, "lane": lane}, 409)
            return
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            self._send_json({"error": "产出目录建不了：%s" % str(e)[:80]}, 500)
            return

        from server import _save_job

        # 续跑要给 talk 把稿子递进去（resume 时它自己也会从 input.txt 读回，
        # 但显式传一次，免得将来 build_lane_context 那段"读回"被谁改掉）。
        _txt = ""
        if lane == "talk":
            try:
                _txt = (out_dir / "input.txt").read_text(encoding="utf-8")
            except Exception:
                _txt = ""
        _src_bytes = int(mat.get("bytes") or 0)

        # P133：次数要能跨重启数下去。`rerun_count` 只在内存 job 里，落库那张表没有这一列
        # （jobdb.upsert_job 的列是固定的），服务一重启就回到 None——真机撞到过：
        # 第二次续跑写出来的 rerun.json 还是 n=1。盘上这份账本来就在，拿它当底最稳。
        _rn = 0
        try:
            _old = _read_json(out_dir / "rerun.json", {}) or {}
            _rn = int(_old.get("n") or 0)
        except Exception:
            _rn = 0
        _n = max(int(job.get("rerun_count") or 0), _rn) + 1
        with jobs_lock:
            j = jobs.get(jid)
            if j is None:
                self._send_json({"error": "任务记录已删除"}, 409)
                return
            j["config"] = dict(j.get("config") or {})
            if lane == "codev" and str(cfg.get("codev_edit") or "").strip():
                # codev 的"表"就是它的入口材料，续跑前钉回 config（reopen 同一条教训）
                j["config"]["codev_edit"] = str(cfg.get("codev_edit") or "").strip()
            j["status"] = "running"
            j["steps"] = []
            j["errors"] = []
            j["warnings"] = []
            j["error"] = ""
            j["finished_at"] = None
            j["started_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            j["last_update"] = time.time()
            j["_cancel"] = False
            # 与 reopen 同一条教训：门状态只能由 C3b 写，这里写 waiting 会让页面
            # 以为门开好了（P97-1d 那次的真机现象），所以只写 sampling。
            # 门是 codev 独有的东西，别的支路没有这一格：给它们也写，详情页会长出
            # 一块"门在采样"的幽灵面板。
            if lane == "codev":
                j["_gate_state"] = "sampling"
            j["rerun_count"] = _n
            _cfg_run = dict(j.get("config") or {})
            _save_job(jid, j)
        try:
            _bd = ctx.data if isinstance(getattr(ctx, "data", None), dict) else {}
            _by = str(_bd.get("by") or "api")[:40]
        except Exception:
            _by = "api"
        try:
            _json_put(out_dir / "rerun.json",
                      {"v": 1, "n": _n, "by": _by,
                       "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                       "lane": lane,
                       "material": mat,
                       "src_bytes": _src_bytes,
                       "why": "按 job.config 从第一条不满足产出判据的步骤往下重跑"})
        except Exception:
            pass
        rerun_try_log(out_dir, True, "已起跑（第 %d 次）" % _n, 200, lane, jid, _by, n=_n)

        def _run():
            from server import run_lane

            def cb(steps):
                with jobs_lock:
                    if jid not in jobs:
                        return
                    jobs[jid]["steps"] = steps
                    jobs[jid]["last_update"] = time.time()
                    _save_job(jid, jobs[jid])

            try:
                _c = dict(_cfg_run)
                _c.pop("_step_mode", None)
                _t0 = time.time()
                # run_lane 而不是手搭 build_lane_context：checks、run.json 收尾、
                # boot trace 跟正常提交走同一条，续跑出来的片子和重提一条同形。
                res = run_lane(lane, _txt, str(out_dir), _c, None, cb, True, jid,
                               job_start=_t0) or {}
                with jobs_lock:
                    if jid not in jobs:
                        return
                    jj = jobs[jid]
                    jj["steps"] = res.get("steps") or []
                    jj["warnings"] = res.get("warnings") or []
                    if res.get("errors"):
                        jj["status"] = "error"
                        jj["errors"] = res.get("errors")
                        jj["error"] = str((res.get("errors") or [""])[-1])[:400]
                    else:
                        jj["status"] = "done"
                        jj["error"] = ""
                    jj["result"] = res
                    jj["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    jj["last_update"] = time.time()
                    _save_job(jid, jj)
            except SystemExit:
                with jobs_lock:
                    if jid not in jobs:
                        return
                    jobs[jid]["status"] = "error"
                    jobs[jid]["errors"] = ["续跑时被安全守卫中断（SystemExit）"]
                    jobs[jid]["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    _save_job(jid, jobs[jid])
            except Exception as e:
                with jobs_lock:
                    if jid not in jobs:
                        return
                    jobs[jid]["status"] = "error"
                    jobs[jid]["errors"] = [str(e)]
                    jobs[jid]["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    _save_job(jid, jobs[jid])

        threading.Thread(target=_run, name="lane-rerun-%s" % jid, daemon=True).start()
        self._send_json({"ok": True, "id": jid, "lane": lane, "rerun": True, "n": _n,
                         "src_bytes": _src_bytes, "material": mat,
                         "gate": ({"state": "sampling"} if lane == "codev" else None)})

    def _h_get_job_codev_ledger(self, ctx):
        """GET /api/job/<id>/codev/ledger.txt（P97）

        把门的账导成一份纯文本：一行摘要 + 逐条事件。截图能看不能贴，
        复制按钮适合一行；要写给别人的批次报告时，需要一份能存档的原文。
        """
        import html as _html
        from lanes import codev as _cv97
        jid = ctx.m.group(1)
        with jobs_lock:
            job = dict(jobs.get(jid) or {})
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
        with jobs_lock:
            job = dict(jobs.get(jid) or {})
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
        with jobs_lock:
            job = dict(jobs.get(jid) or {})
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
        with jobs_lock:
            job = dict(jobs.get(jid) or {})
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
                rel = str(Path(out_dir).resolve().relative_to(Path(PROJECT_ROOT).resolve()))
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
        with jobs_lock:
            job = dict(jobs.get(jid) or {})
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
            with jobs_lock:
                other = dict(jobs.get(fj) or {})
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
                publish.atomic_write_json(p, {"words": words, "src": src,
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
                publish.atomic_write_json(p, {"words": words, "src": src,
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
                publish.atomic_write_json(p, {"words": words, "src": src,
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
                publish.atomic_write_json(p, {"words": words, "src": src,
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
        with jobs_lock:
            job = dict(jobs.get(jid) or {})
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
            publish.atomic_write_json(p, {"texts": texts,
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
        with jobs_lock:
            job = dict(jobs.get(jid) or {})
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
                publish.atomic_write_json(p, {"texts": new,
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
    def _talk_resp_sig(self, out_dir, job):
        """这份明细的"身份"：目录 mtime + 终态时间 + 步骤指纹。"""
        return _detail_sig(out_dir, job)

    def _h_get_job_talk(self, ctx):
        jid = ctx.m.group(1)
        with jobs_lock:
            job = dict(jobs.get(jid) or {})
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        lane = job.get("lane") or "drama"
        out_dir = _job_out_dir(job)
        if out_dir is None or not out_dir.is_dir():
            self._send_json({"error": "产出目录不存在：%s" % out_dir, "lane": lane}, 404)
            return
        _sig = _detail_sig(out_dir, job)
        _hit = _detaicache.get("talk", jid, _sig)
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
        body = json.dumps(_json_safe(payload), ensure_ascii=False, default=str).encode("utf-8")
        _st = str(job.get("status") or "")
        if _st not in ("running", "queued"):
            _detaicache.put("talk", jid, _sig, body)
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
        with jobs_lock:
            job = dict(jobs.get(jid) or {})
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
        with jobs_lock:
            job = dict(jobs.get(jid) or {})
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
        _hit = _detaicache.get("reverse", jid, _sig)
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
        with jobs_lock:
            job = dict(jobs.get(jid) or {})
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
        with jobs_lock:
            job = dict(jobs.get(jid) or {})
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
                with jobs_lock:
                    job = dict(jobs.get(jid) or {})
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
                    p = PROJECT_ROOT / p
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
    def _h_post_lanes_codev_draft(self, ctx):
        """POST /api/lanes/codev/draft（P123）

        一句大白话 → 一份**能过 C1 的剪辑表草稿**。

        边界（写在这里，因为这是最容易走歪的一处）：
          * 只回文本。不建任务、不落库、不写盘、不跑管线；
          * 人拿到草稿要自己贴进"剪辑表"再提交，那一步才过确认门；
          * 模型不在（没配 profile / 没 key）就回 503 并说清"手写表那条路不受影响"，
            绝不让"起草不了"看起来像"这支路坏了"。
        """
        body = ctx.data if isinstance(getattr(ctx, "data", None), dict) else {}
        topic = str(body.get("topic") or body.get("text") or "").strip()
        if not topic:
            self._send_json({"error": "先写一句要讲什么（topic）"}, 400)
            return
        import codev_draft as CD
        import llm as _llm
        spec = None
        why = ""
        try:
            spec = _llm._llm_spec()
        except Exception as e:                      # noqa: BLE001
            why = str(e)[:140]
        if not spec:
            self._send_json({"error": "没有可用的对话模型%s。起草要联网；"
                                      "手写剪辑表那条路一步没变，照旧能交片。"
                                      % (("（%s）" % why) if why else "")}, 503)
            return
        cfg = load_config() or {}

        def _chat(prompt):
            # 8000：一张 8 镜的表连同字段名大约 1.5k token，但模型常先写一段分析再给
            # JSON。给到 8k 是让"话多"不直接变成"截断"；真话多到 8k 还断，就靠
            # draft() 的第二趟（那趟只许输出 JSON）。
            return _llm._llm_chat(prompt, cfg, spec,
                                  max_tokens=int(body.get("max_tokens") or 8000),
                                  temperature=0.55, tries=2)

        # 改稿模式（P124）：`prev` 是上一版草稿（dict 或 JSON 文本），`tweak` 是
        # "这次只改哪一句"。两样缺一就按"从主题重新起草"走，绝不半开着拼。
        prev = body.get("prev")
        if isinstance(prev, str) and prev.strip():
            try:
                prev = json.loads(prev)
            except Exception:
                prev = None
        if not isinstance(prev, dict) or not prev.get("shots"):
            prev = None
        tweak = str(body.get("tweak") or "").strip()
        # P126：「只改这镜」。镜号由人点，不由模型猜——清单进 draft 的 pin，
        # 未被点名的镜整镜按上一版还原。这里只做清洗（1 起、去重、最多 3 个），
        # 越界的直接丢，绝不让一个不存在的镜号把整张表按回去。
        _pin = []
        for x in (body.get("touched") if isinstance(body.get("touched"), list) else []):
            try:
                v = int(str(x).strip())
            except (TypeError, ValueError):
                continue
            if v >= 1 and v not in _pin:
                _pin.append(v)
        _pin = sorted(_pin)[:3]
        t0 = time.time()
        try:
            res = CD.draft(topic, _chat,
                           brief=str(body.get("brief") or ""),
                           seconds=body.get("seconds") or CD.SEC_DEF,
                           shots=body.get("shots") or CD.SHOTS_DEF,
                           style=body.get("style"),
                           ar=str(body.get("ar") or "9:16"),
                           fps=body.get("fps") or None,
                           tries=int(body.get("tries") or 2),
                           prev=prev, tweak=tweak, pin=(_pin or None))
        except Exception as e:                      # noqa: BLE001
            self._send_json({"error": "起草失败：%s" % str(e)[:200]}, 502)
            return
        res["ms"] = int((time.time() - t0) * 1000)
        res["topic"] = topic
        res["model"] = spec.get("name") or spec.get("model_id") or "llm"
        if not res.get("ok"):
            res["note"] = ("这份草稿没过校验器，问题在 problems 里。按提示改一改要点再起草一次，"
                           "或者干脆手写表——两条路都能交片。")
            self._send_json(res, 200)
            return
        # 直接把可粘的表也带上：页面一个按钮就能填进"剪辑表"，不用人自己拼 JSON
        res["src"] = json.dumps(res["doc"], ensure_ascii=False, indent=1)
        res["note"] = (("按你那一句改完了：没被点名的镜头应当没动，逐镜对一遍再填表。"
                        if res.get("tweak") else
                        "草稿只在这次回话里，没建任务、没落盘。点「填进剪辑表」再提交，"
                        "那一步才会过门；改字照旧、逐镜照旧可查。"))
        self._send_json(res, 200)

    def _voice_chain(self, ctx, body, chain, raw_voice, rate):
        """连念 1–3 镜（P125）：逐镜念真句，句间留 80 毫秒，接成一条放。

        边界与单镜试听一致：音色要 edge-tts 认；每一镜要有字。多了一条判断——
        **念超镜长**要直接点名，因为连念的意义就是听出"哪一镜顶了"。
        """
        import codev_voice as _cv
        import voice_track as VT
        ed = body.get("edit")
        if isinstance(ed, str):
            try:
                ed = json.loads(ed)
            except Exception:
                ed = None
        if not isinstance(ed, dict):
            self._send_json({"error": "连念要带上剪辑表（edit），不然不知道念哪几句"}, 400)
            return
        wanted = []
        for x in chain:
            try:
                v = int(str(x).strip())
            except (TypeError, ValueError):
                continue
            if v >= 1 and v not in wanted:
                wanted.append(v)
        if not wanted:
            self._send_json({"error": "镜号得是从 1 起的整数，比如 [1,2,3]"}, 400)
            return
        if len(wanted) > 3:
            self._send_json({"error": "一次最多连念 3 镜（给了 %d 个）" % len(wanted)}, 400)
            return
        got = {int(r.get("i", -1)): r for r in _cv.lines_for(ed)}
        rows = []
        for n in wanted:
            r = got.get(n - 1)
            if not r:
                self._send_json({"error": "第 %d 镜没有要念的字（可能是空镜，或这一镜只放图）"
                                          % n}, 400)
                return
            segs = [str(x) for x in (r.get("segs") or []) if str(x).strip()]
            txt = ("，".join(segs) or str(r.get("text") or "")).strip()
            if not txt:
                self._send_json({"error": "第 %d 镜抽出来是空句" % n}, 400)
                return
            rows.append({"shot": n, "text": txt[:160],
                         "dur": round(float(r.get("dur") or 0), 2)})
        ok, vid = VT.voice_ok(raw_voice)
        if not ok:
            self._send_json({"error": "这个音色 edge-tts 不认：%s。%s"
                                      % (raw_voice or "（空）", VT.voice_why(raw_voice))}, 400)
            return
        d = Path(PROJECT_ROOT) / "output" / "_voice_try"
        d.mkdir(parents=True, exist_ok=True)
        t0 = time.time()
        parts = []
        segs_info = []
        fresh = 0
        for r in rows:
            key = hashlib.sha1(("%s|%s|%s" % (vid, rate, r["text"])).encode("utf-8")).hexdigest()[:10]
            one = d / ("%s_%s.mp3" % (vid.split("-")[-1].replace("Neural", "").lower(), key))
            if not (one.is_file() and one.stat().st_size > 8000):
                try:
                    _cv._synth(r["text"], one, vid, rate)
                except Exception as e:              # noqa: BLE001
                    self._send_json({"error": "第 %d 镜合成失败（edge-tts 要联网）：%s"
                                              % (r["shot"], str(e)[:160])}, 502)
                    return
                fresh += 1
            if not one.is_file() or one.stat().st_size <= 8000:
                self._send_json({"error": "第 %d 镜合成出来是空文件" % r["shot"]}, 502)
                return
            parts.append(one)
        ckey = hashlib.sha1(("|".join(str(p.name) for p in parts) + "|%d" % _cv.GAP_MS_DEFAULT)
                            .encode("utf-8")).hexdigest()[:10]
        dst = d / ("chain_%s.wav" % ckey)
        jr = _cv.join_clips(parts, dst, gap_ms=_cv.GAP_MS_DEFAULT)
        if not jr.get("ok"):
            self._send_json({"error": "接成一条时出错：%s" % (jr.get("err") or "")[:200]}, 502)
            return
        for r, sec in zip(rows, jr.get("segments") or []):
            _sec = float(sec or 0.0)
            _dur = float(r["dur"] or 0.0)
            over = round(max(0.0, _sec - _dur), 2)
            _txt = r["text"]
            n_ch = len(_txt)
            # P126：超了就给"砍几个字就装得下"的候选。
            # 字均时长用**这次真念出来的**那条算（秒/字取倒数），不用任何估算常数——
            # 同一句话换一把嗓子、换一档语速，字均时长能差两三成。
            # 留 3% 余量：句子变短后停顿占比会上升，按原来的字均时长刚好装满仍可能顶。
            _cps = (n_ch / _sec) if (_sec > 0 and n_ch) else 0.0
            _fit = n_ch
            if _cps > 0 and over > 0.05:
                _fit = int(_dur * _cps * 0.97)
                _fit = max(1, min(n_ch, _fit))
            _cut = n_ch - _fit
            segs_info.append({"shot": r["shot"], "sec": round(_sec, 2),
                              "dur": _dur, "over": over,
                              "text": _txt[:24], "chars": n_ch,
                              "cut_chars": _cut,
                              "trim": (_txt[:_fit] if _cut > 0 else "")})
        over_all = [x for x in segs_info if x["over"] > 0.05]
        # 回话里直接把"砍几个字"说出来：只有一句"超了 1.3 秒"，人还得自己猜要删多少。
        cut_bits = ["第 %d 镜砍 %d 个字就装得下（%d→%d 字）"
                    % (x["shot"], x["cut_chars"], x["chars"], x["chars"] - x["cut_chars"])
                    for x in over_all if x["cut_chars"] > 0]
        # 回话拼成一句人话（P126 拆成几行算，免得嵌三层括号把括号写歪）
        _cn = ("连念 %d 镜，中间各留 %d 毫秒（和成片一个值）。"
               % (len(segs_info), _cv.GAP_MS_DEFAULT))
        if over_all:
            _cn += ("其中第 %s 镜念超了镜长——真渲时会加语速，加到底还超就按镜长截。"
                    % "、".join(str(x["shot"]) for x in over_all))
            if cut_bits:
                _cn += "砍字建议：" + "；".join(cut_bits)
        else:
            _cn += "这几镜都装得下。"
        self._send_json({
            "ok": True, "voice": vid, "rate": rate,
            "url": "/api/output/output/_voice_try/%s" % dst.name,
            "sec": jr.get("sec"), "bytes": jr.get("bytes"),
            "gap_ms": _cv.GAP_MS_DEFAULT,
            "segments": segs_info,
            "shot": 0, "text": "；".join(r["text"] for r in rows)[:200],
            "fresh": fresh,
            "cached": fresh == 0,
            "ms": int((time.time() - t0) * 1000),
            "note": _cn,
        }, 200)

    def _h_post_lanes_codev_voice_try(self, ctx):
        """POST /api/lanes/codev/voice-try（P123）

        听一耳朵再选音色：合成一句 3 秒左右的样音，落在
        `output/_voice_try/<音色+语速>.wav`，回一个能直接塞进 <audio> 的地址。

        为什么单独一个目录：它不属于任何任务（人是在**建任务之前**试听的），
        写进某个 run 目录就成了"无主产物"，清理与统计都会被它污染。
        文件名按"音色+语速"的短哈希命名，同一组合再试听就复用，不越攒越多。
        """
        body = ctx.data if isinstance(getattr(ctx, "data", None), dict) else {}
        raw_voice = str(body.get("voice") or "").strip()
        text = str(body.get("text") or "").strip() or "这是一段试音，用来听这个音色合不合适。"
        rate = str(body.get("rate") or "").strip() or "+0%"
        # 按镜念真句（P124）：给了镜号就从这张表里取那一镜真要念的字。试听要回答的
        # 是"这一镜念出来多长、会不会顶到镜长"，那句固定的试音回答不了这件事。
        # 镜号是 1 基（页面上一列从 1 数），内部 rows 的 i 是 0 基。
        try:
            shot_n = int(body.get("shot") or 0)
        except (TypeError, ValueError):
            shot_n = 0
        # 连念（P125）：`shots` 给 1–3 个镜号时，按顺序念这几镜、句间留 80 毫秒（与真渲
        # 同一个值），接成一条放给人听。单句只能验一句多长，连念才听得出节奏。
        chain = body.get("shots")
        if isinstance(chain, list) and chain:
            self._voice_chain(ctx, body, chain, raw_voice, rate)
            return
        shot_row = None
        if shot_n > 0:
            ed = body.get("edit")
            if isinstance(ed, str):
                try:
                    ed = json.loads(ed)
                except Exception:
                    ed = None
            if not isinstance(ed, dict):
                self._send_json({"error": "要念某一镜得把剪辑表一起带上（edit）"}, 400)
                return
            import codev_voice as _cvl
            got = {int(r.get("i", -1)): r for r in _cvl.lines_for(ed)}
            shot_row = got.get(shot_n - 1)
            if not shot_row:
                self._send_json({"error": "第 %d 镜没有要念的字（可能是空镜，或这一镜只放图）"
                                          % shot_n}, 400)
                return
            segs = [str(x) for x in (shot_row.get("segs") or []) if str(x).strip()]
            text = ("，".join(segs) or str(shot_row.get("text") or "")).strip()
            if not text:
                self._send_json({"error": "第 %d 镜抽出来是空句" % shot_n}, 400)
                return
            if len(text) > 160:
                text = text[:160]
        elif len(text) > 60:
            text = text[:60]
        import voice_track as VT
        ok, vid = VT.voice_ok(raw_voice)
        if not ok:
            self._send_json({"error": "这个音色 edge-tts 不认：%s。%s"
                                      % (raw_voice or "（空）", VT.voice_why(raw_voice))}, 400)
            return
        d = Path(PROJECT_ROOT) / "output" / "_voice_try"
        d.mkdir(parents=True, exist_ok=True)
        key = hashlib.sha1(("%s|%s|%s" % (vid, rate, text)).encode("utf-8")).hexdigest()[:10]
        # 存 mp3 而不是 wav：edge-tts 吐出来的本来就是 mp3，硬改名成 .wav 会让
        # 读它的代码（wave 模块）当场判"这个文件不是 wav"。浏览器播 mp3 一样顺。
        dst = d / ("%s_%s.mp3" % (vid.split("-")[-1].replace("Neural", "").lower(), key))
        cached = dst.is_file() and dst.stat().st_size > 8000
        t0 = time.time()
        if not cached:
            try:
                import codev_voice as _cv
                _cv._synth(text, dst, vid, rate)
            except Exception as e:                  # noqa: BLE001
                self._send_json({"error": "合成失败（edge-tts 要联网）：%s" % str(e)[:180]}, 502)
                return
        if not dst.is_file() or dst.stat().st_size <= 8000:
            self._send_json({"error": "合成出来是空文件，换一句短点的试"}, 502)
            return
        dur = 0.0
        try:
            import codev_voice as _cv
            dur = _cv._dur(dst)
        except Exception:
            dur = 0.0
        self._send_json({"ok": True, "voice": vid, "rate": rate,
                         "url": "/api/output/output/_voice_try/%s" % dst.name,
                         "sec": round(dur, 2), "bytes": dst.stat().st_size,
                         "cached": bool(cached),
                         "shot": (shot_n if shot_row else 0),
                         "text": text,
                         "ms": int((time.time() - t0) * 1000),
                         "note": (("第 %d 镜的真句：%s。这一镜只有 %.1f 秒——念超了真渲时"
                                   "会自动加语速，加到底还超就按镜长截。"
                                   % (shot_n, text[:22], float(shot_row.get("dur") or 0)))
                                  if shot_row else
                                  ("听这一句再定。真渲片时按镜长还会自动挑语速，"
                                   "试听只是听音色，不代表最终快慢。"))}, 200)

    def _h_post_job_codev_export(self, ctx):
        """POST /api/job/<id>/codev/export（P123）

        导"分轨 + 清单"，不导剪映工程。

        为什么不敢直接写 `draft_content.json`：那个格式没有公开规范，凭记忆拼出来
        的工程在剪映里多半打不开——而"看起来导出成功、剪映里是空的"比"没这个按钮"
        更坏。所以这里给的是**剪映能照着摆的东西**：三条音轨的成品 wav + 一张
        按秒对齐的清单（镜号/起止/念的字/画面标题）+ 一段怎么摆的说明。
        真要一键工程，得先拿一份剪映自己导出的工程反解出 schema，那是另一批的事。

        产物落在 `<产出目录>/export/`，自包含（只读源文件，不改任何产物）。
        """
        import csv
        jid = ctx.m.group(1)
        with jobs_lock:
            job = dict(jobs.get(jid) or {})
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
        try:
            edit = json.loads((out_dir / "edit.json").read_text(encoding="utf-8"))
        except Exception as e:
            self._send_json({"error": "缺 edit.json（C1 还没跑成）：%s" % str(e)[:120]}, 400)
            return
        shots = edit.get("shots") or []
        if not shots:
            self._send_json({"error": "表里没有镜头"}, 400)
            return
        # 念法：优先 voice.json 的实际行（那是真念出来的），没有就回落 voice_text 覆盖表
        vlines = []
        try:
            vj = json.loads((out_dir / "audio" / "voice.json").read_text(encoding="utf-8"))
            vlines = vj.get("lines") or []
        except Exception:
            vlines = []
        said = {}
        for r in vlines:
            try:
                k = int(r.get("i"))
            except (TypeError, ValueError):
                continue
            said[k] = str(r.get("text") or "")
        ex = out_dir / "export"
        ex.mkdir(parents=True, exist_ok=True)
        rows = []
        for n, sh in enumerate(shots, 1):
            typ = sh.get("type") or ""
            head = str(sh.get("title") or sh.get("label") or sh.get("text") or "")
            rows.append({"shot": n, "type": typ,
                         "t0": round(float(sh.get("t0") or 0), 3),
                         "t1": round(float(sh.get("t1") or 0), 3),
                         "dur": round(float(sh.get("dur") or 0), 3),
                         "voice": said.get(n - 1, ""),
                         "head": head})
        # CSV（UTF-8-BOM：Excel 双击直接认出中文，不然是一片乱码）
        csv_p = ex / "timeline.csv"
        with csv_p.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["shot", "type", "t0", "t1", "dur", "voice", "head"])
            w.writeheader()
            for r in rows:
                w.writerow(r)
        publish.atomic_write_json(ex / "timeline.json", {
            "job": jid, "title": edit.get("title") or "",
            "total_sec": edit.get("total_sec"), "fps": edit.get("fps"),
            "size": [edit.get("w"), edit.get("h")],
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "tracks": {}, "shots": rows})
        # 三条音轨各自有没有、在哪：路径写相对产出目录的，挪目录也还认得
        tracks = {}
        for name, rel in (("配乐", "audio/music.wav"), ("音效（已叠进配乐）", "audio/sfx.wav"),
                          ("混好的底乐", "audio/bed.wav"), ("旁白", "audio/voice.wav"),
                          ("成片", "final/E01.mp4")):
            p = out_dir / rel
            if p.is_file():
                tracks[name] = {"rel": rel, "bytes": p.stat().st_size}
        tj = json.loads((ex / "timeline.json").read_text(encoding="utf-8"))
        tj["tracks"] = tracks
        publish.atomic_write_json(ex / "timeline.json", tj)
        guide = ["# 把这条片子的声音搬进剪映",
                 "",
                 "这条片子是程序逐帧画的，画面不在剪映里改（要改回去改剪辑表再渲）。",
                 "这里导的是**声音与时间点**，用来在剪映里换配音、换配乐、加片头片尾。",
                 "",
                 "## 先建一个 %d×%d 的序列" % (int(edit.get("w") or 1080), int(edit.get("h") or 1920)),
                 "",
                 "时长 %.2f 秒、%s fps，帧率不同会在导入时被重新采样。" % (
                     float(edit.get("total_sec") or 0), edit.get("fps") or 30),
                 "",
                 "## 三条轨怎么摆",
                 ""]
        guide.append("- **画面轨**：拖 `final/E01.mp4`（静音也行，先把画面长度定住）。")
        if "旁白" in tracks:
            guide.append("- **人声轨**：拖 `audio/voice.wav`，起点对齐 0 秒。它已经按镜起点排好，"
                         "不要再手动挪——挪了就和人嘴对不上了。")
        if "混好的底乐" in tracks:
            guide.append("- **配乐轨**：拖 `audio/bed.wav`（已含音效）。如果只想换音乐，"
                         "就拖 `audio/music.wav` 再自己加音效。")
        elif "配乐" in tracks:
            guide.append("- **配乐轨**：拖 `audio/music.wav`，起点对齐 0 秒。")
        guide += ["", "## 每一镜的时间点（按秒，和上面的轨一一对齐）", "",
                  "| 镜 | 类型 | 起 | 止 | 时长 | 画面标题 | 念的字 |",
                  "|---|---|---|---|---|---|---|"]
        for r in rows:
            guide.append("| %d | %s | %.2f | %.2f | %.2f | %s | %s |"
                         % (r["shot"], r["type"], r["t0"], r["t1"], r["dur"],
                            (r["head"] or "").replace("|", "/")[:24],
                            (r["voice"] or "（这镜不念）").replace("|", "/")[:40]))
        # 卡点时刻（P125）：配乐每次重拍落在第几秒。剪映里对卡点就靠这串数；
        # 老片子的 music.json 没有 hit_at，这段自动不出现（不写一张空表）。
        try:
            _mj = json.loads((out_dir / "audio" / "music.json").read_text(encoding="utf-8"))
        except Exception:                           # noqa: BLE001
            _mj = {}
        _hit = [float(x) for x in (_mj.get("hit_at") or [])
                if isinstance(x, (int, float))]
        if _hit:
            guide += ["", "## 配乐卡点落在第几秒", "",
                      "、".join("%.2f" % x for x in _hit)
                      + " 秒（每镜起点一次；时间条图里「卡点」那一行的竖线就是这些位置）"]
        guide += ["", "## 一次导不进来的话", "",
                  "剪映对 wav 采样率挑剔，本项目出的都是 44.1k 立体声 16bit，正常能读。",
                  "若提示不支持，先在剪映里新建空白工程再拖，别在「开始创作」首页直接拖。"]
        (ex / "导入说明.md").write_text("\n".join(guide) + "\n", encoding="utf-8")
        # 时间条图（P124）：清单是给"照着摆"的人逐行看的，图是给"哪一秒有几件事"
        # 一眼看的——换配乐时找卡点空档最用得上。画不出来只是少一张图，不让导出失败。
        png_why = ""
        try:
            import codev_export_art as _EA
            _EA.timeline_png(ex / "timeline.png", edit, rows, out_dir / "audio")
        except Exception as e:                      # noqa: BLE001
            png_why = "；时间条图没画出来（%s）" % str(e)[:60]
        files = sorted(p.name for p in ex.iterdir() if p.is_file())
        self._send_json({"ok": True, "job": {"id": jid},
                         "dir": str(ex), "rel": "export",
                         "files": files, "shots": len(rows),
                         "tracks": tracks,
                         "note": ("导出的是分轨 + 时间点清单，不是剪映工程文件。"
                                  "剪映的工程格式没有公开规范，凭记忆拼出来的工程多半打不开——"
                                  "所以这里只给照着摆就能用的东西。"
                                  + ("。timeline.png 是按秒画的时间条，四行分别是"
                                     "镜带 / 旁白 / 音效 / 卡点"
                                     if "timeline.png" in files else png_why))}, 200)

    def _h_post_job_codev_zoom(self, ctx):
        """POST /api/job/<id>/codev/zoom（P124）

        从成片里抽一帧、按归一化框裁一块**原像素**给人看。

        为什么不做"放大"：这一条要回答的是"4K 与 1080 到底差在哪"——插值放大出来的
        图和原片一样糊，看着还挺大，等于把问题盖住。所以这里只裁不缩放，回话里写明
        "这块在成片里占多少像素、来自多大的画幅"，清晰度自己一眼就能判。
        """
        jid = ctx.m.group(1)
        with jobs_lock:
            job = dict(jobs.get(jid) or {})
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
        mp4 = None
        for rel in ("final/E01.mp4", "final/preview.mp4"):
            p = out_dir / rel
            if p.is_file() and p.stat().st_size > 10000:
                mp4 = p
                break
        if mp4 is None:
            self._send_json({"error": "还没有成片可裁（先渲一条，试片也行）"}, 400)
            return
        try:
            edit = json.loads((out_dir / "edit.json").read_text(encoding="utf-8"))
        except Exception:
            edit = {}
        total = 0.0
        try:
            total = float(edit.get("total_sec") or 0)
        except (TypeError, ValueError):
            total = 0.0
        body = ctx.data if isinstance(getattr(ctx, "data", None), dict) else {}
        try:
            t = float(body.get("t")) if body.get("t") not in (None, "") else -1.0
        except (TypeError, ValueError):
            t = -1.0
        if t < 0:
            # 默认挑"片子过半一点"：那个位置多半正是一镜的中段，不会撞在转场上
            t = round(max(0.0, total * 0.55), 3) if total > 0 else 0.5
        if total > 0:
            t = max(0.0, min(total - 0.04, t))
        box = body.get("box")
        if not (isinstance(box, (list, tuple)) and len(box) == 4):
            box = [0.30, 0.36, 0.40, 0.26]
        try:
            box = [min(1.0, max(0.0, float(x))) for x in box]
        except (TypeError, ValueError):
            box = [0.30, 0.36, 0.40, 0.26]
        if box[2] < 0.05 or box[3] < 0.05 or box[0] + box[2] > 1.0 or box[1] + box[3] > 1.0:
            self._send_json({"error": "框不对：要 [x, y, 宽, 高] 四个 0–1 的数，宽高至少 0.05，别越界"}, 400)
            return
        import subprocess
        tmp_dir = out_dir / "_zoom"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        shot_png = tmp_dir / ("frame_%.2f.png" % t)
        try:
            r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "%.3f" % t,
                                "-i", str(mp4), "-frames:v", "1", str(shot_png)],
                               capture_output=True, text=True, timeout=180)
        except Exception as e:                      # noqa: BLE001
            self._send_json({"error": "抽帧失败：%s" % str(e)[:160]}, 502)
            return
        if not shot_png.is_file() or shot_png.stat().st_size <= 1000:
            self._send_json({"error": "抽帧失败：%s" % ((r.stderr or "")[:160] or "这段没有画面")}, 502)
            return
        try:
            from PIL import Image
            im = Image.open(shot_png)
            W, H = im.size
            x0 = int(round(box[0] * W))
            y0 = int(round(box[1] * H))
            w = max(8, int(round(box[2] * W)))
            h = max(8, int(round(box[3] * H)))
            x0 = min(x0, W - w)
            y0 = min(y0, H - h)
            crop = im.crop((x0, y0, x0 + w, y0 + h))
            dst_dir = out_dir / "zoom"
            dst_dir.mkdir(parents=True, exist_ok=True)
            tag = hashlib.sha1(("%.3f|%s" % (t, box)).encode("utf-8")).hexdigest()[:8]
            dst = dst_dir / ("%s_t%.2f_%s.png" % (jid if len(jid) <= 40 else jid[:40], t, tag))
            crop.save(dst)
        except Exception as e:                      # noqa: BLE001
            self._send_json({"error": "裁切失败：%s" % str(e)[:160]}, 502)
            return
        try:
            rel = dst.relative_to(PROJECT_ROOT).as_posix()
        except Exception:
            self._send_json({"error": "这块图不在输出目录里，没法给地址"}, 500)
            return
        # 整帧地址（P125）：页面上要看"框在画面的哪儿"就得有整帧，光给裁块图
        # 没法判断位置对不对——想挪框只能靠猜四个小数。
        try:
            frel = shot_png.relative_to(PROJECT_ROOT).as_posix()
        except Exception:                           # noqa: BLE001
            frel = ""
        self._send_json({"ok": True, "job": {"id": jid},
                         "t": round(t, 3), "box": [round(x, 3) for x in box],
                         "from": [W, H], "size": [w, h],
                         "url": "/api/output/%s" % rel,
                         "frame_url": ("/api/output/%s" % frel) if frel else "",
                         "mp4": mp4.name,
                         "note": ("这块 %d×%d 是从 %d×%d 成片里原样裁的，没有插值放大。"
                                  "同一块在 4K 片里应当有 4 倍像素——看着更细就对了。"
                                  % (w, h, W, H))}, 200)

    def _h_get_job_codev_sfx_sample(self, ctx):
        """GET /api/job/<id>/codev/sfx-sample（P126）

        列表行那个小喇叭：从这一片**已经落盘**的 `audio/sfx.wav` 里切 3 秒给人听。

        为什么不重算：列表行要的是"这套音效听起来是什么手感"，落盘的 wav 已经是
        这一次真实混出来的东西；重算一遍既慢又可能因为随机种子不同变成另一个声音，
        听完和片子对不上。所以这里只读、只切、只缓存。

        挑哪 3 秒：从 `events` 里第一个事件往前留 0.15 秒起算——动作音之间大多有
        静音垫着，从 0 秒起切经常切到一片空白，听的人会以为没声音。
        """
        jid = ctx.m.group(1)
        with jobs_lock:
            job = dict(jobs.get(jid) or {})
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        out_dir = _job_out_dir(job)
        if out_dir is None or not out_dir.is_dir():
            self._send_json({"error": "产出目录不存在", "job": {"id": jid}}, 400)
            return
        try:
            p = out_dir / "audio" / "sfx.json"
            sj = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None
        except Exception:                            # noqa: BLE001
            sj = None
        if not sj:
            self._send_json({"error": "这片还没生成过音效（C4 没跑到），没东西可试听"}, 400)
            return
        # P127：先认 `audio/sfx.wav`（音效层，只有动作音），再看账里写的那个名字。
        # P126 只按 `sfx.json["wav"]` 找，而那份账里写的是 `bed.wav`——于是"听这套套子的
        # 手感"实际听的是"底乐 + 音效"的合轨，动作音被底乐盖掉一层，判不出手感。
        wav, wav_kind = None, ""
        for name in ("sfx.wav", (sj.get("wav") or "").strip(), "bed.wav"):
            if not name:
                continue
            cand = out_dir / "audio" / name
            if cand.is_file() and cand.stat().st_size > 2000:
                wav = cand
                wav_kind = "音效层" if wav.name == "sfx.wav" else "底乐合轨"
                break
        if wav is None:
            self._send_json({"error": "音效账在，但 wav 文件不在了（清理过输出？）"}, 400)
            return
        evs = [e for e in (sj.get("events") or []) if isinstance(e, dict)]
        try:
            total = float(sj.get("sec") or 0)
        except (TypeError, ValueError):
            total = 0.0
        # P127：`?full=1` 听整条。既然整条 wav 就在盘上，再切一次纯属多余——
        # 直接把原文件地址给出去，秒数报真实的片长，事件数报全量。
        want_full = str(((ctx.qs or {}).get("full") or [""])[0]).strip().lower() in ("1", "true", "yes")
        if want_full:
            try:
                rel = wav.relative_to(PROJECT_ROOT).as_posix()
            except Exception:                        # noqa: BLE001
                self._send_json({"error": "音效文件不在输出目录里，没法给地址"}, 500)
                return
            if total <= 0:
                total = round(wav.stat().st_size / 32000.0, 1)   # 单声道 16 bit 约 32 kB/s
            self._send_json({"ok": True, "mode": "full", "job": {"id": jid},
                             "url": "/api/output/%s" % rel,
                             "at": 0.0, "sec": round(total, 2),
                             "kit": sj.get("kit") or "", "kit_why": sj.get("kit_why") or "",
                             "n": sj.get("n"), "n_in": len(evs), "made": False,
                             "wav_kind": wav_kind,
                             "note": ("这一片的%s，%s 秒、%d 个动作音，原样播，不重算。"
                                      % (wav_kind, ("%.1f" % total), len(evs)))}, 200)
            return
        at = 0.0
        if evs:
            try:
                at = max(0.0, float(evs[0].get("t") or 0) - 0.15)
            except (TypeError, ValueError):
                at = 0.0
        dur = 3.0
        if total > 0:
            if at > total - 0.6:
                at = max(0.0, total - dur)
            dur = min(dur, max(0.6, total - at))
        dst_dir = Path(PROJECT_ROOT) / "output" / "_sfx_try"
        try:
            dst_dir.mkdir(parents=True, exist_ok=True)
        except Exception as e:                       # noqa: BLE001
            self._send_json({"error": "建临时目录失败：%s" % str(e)[:120]}, 500)
            return
        key = hashlib.sha1(("%s|%.2f|%d" % (jid, at, wav.stat().st_size)).encode("utf-8")).hexdigest()[:8]
        dst = dst_dir / ("%s_t%.2f_%s.wav" % (jid[:24], at, key))
        made = False
        if not dst.is_file() or dst.stat().st_size <= 1000 or dst.stat().st_mtime < wav.stat().st_mtime:
            import subprocess
            try:
                r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "%.3f" % at,
                                    "-t", "%.3f" % dur, "-i", str(wav),
                                    "-acodec", "pcm_s16le", "-ac", "1", str(dst)],
                                   capture_output=True, text=True, timeout=60)
            except Exception as e:                   # noqa: BLE001
                self._send_json({"error": "切试听失败：%s" % str(e)[:160]}, 502)
                return
            if not dst.is_file() or dst.stat().st_size <= 1000:
                self._send_json({"error": "切试听失败：%s" % ((r.stderr or "")[:160] or "这段没声音")}, 502)
                return
            made = True
        try:
            rel = dst.relative_to(PROJECT_ROOT).as_posix()
        except Exception:                            # noqa: BLE001
            self._send_json({"error": "试听文件不在输出目录里，没法给地址"}, 500)
            return
        n_in = sum(1 for e in evs if at <= float(e.get("t") or 0) <= at + dur)
        self._send_json({"ok": True, "job": {"id": jid},
                         "url": "/api/output/%s" % rel,
                         "at": round(at, 2), "sec": round(dur, 2),
                         "kit": sj.get("kit") or "", "kit_why": sj.get("kit_why") or "",
                         "n": sj.get("n"), "n_in": n_in, "made": made,
                         "wav_kind": wav_kind,
                         "note": ("从第 %.1f 秒切了 %.1f 秒（%s），这段里有 %d 个动作音。"
                                  "是这一次混出来的原样，没有重算。"
                                  % (at, dur, wav_kind, n_in))}, 200)
