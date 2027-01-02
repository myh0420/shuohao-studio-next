"""handlers_lanes/detail.py — 明细缓存 / 后台验片 / 冷启动成本 / 质检门账 / 路径与缩略图（P191 从 handlers_lanes.py 拆出）。

来源：webapp/handlers_lanes.py 原 L48–L768，逐字搬运。唯一改动是把 server 侧的裸名
（jobs / jobs_lock / PROJECT_ROOT / load_config / _json_safe / publish / _jr / _detaicache）
写成 `_deps.xxx`——测试打桩只有 deps 一处落点，拆包不会出现「各持一份副本」。
`tests/_src.py` 的 src_norm() 会把 `_deps.` 前缀剥掉再比，所以按原字面写的静态断言照旧成立。

⚠ 禁止重跑 .tmp/p191_split3.py：一次性迁移脚本，读切前快照；重跑会覆盖此后新增的业务。
"""

from contextlib import redirect_stdout
from pathlib import Path
from urllib.parse import quote
import io
import json
import os
import re
import sys
import threading
import time
from . import deps as _deps


LANES_PAGE_PATH = Path(__file__).resolve().parents[1] / "static" / "lanes.html"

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
    body = json.dumps(_deps._json_safe(data), ensure_ascii=False, default=str).encode("utf-8")
    _st = str(job.get("status") or "")
    if _st not in ("running", "queued"):
        try:
            _deps._detaicache.put(name, jid, _detail_sig(out_dir, job), body)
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
_LANES_HTML_CACHE = {"mtime": 0.0, "text": "", "raw": "", "stamp_key": None, "stamp_at": 0.0}

# ── P194：静态资源的版本戳由服务端算 ──────────────────────────────────
# 起因：响应头是 `cache-control: private, max-age=60, must-revalidate`，改完一片 JS
# 立刻刷新，浏览器 60 秒内直接吃缓存 —— 看到的一直是旧行为，白排查一轮（P193 踩了两次）。
# `skin.js?v=163` 那种手工版本号证明"靠人记"不行：它已经停在 163 很久了。
# 所以把这件事挪到服务端：读 lanes.html 时，把每个 `/static/xxx.js|css` 的 `?v=`
# 一律改写成该文件的 mtime。文件一改 → URL 变 → 浏览器的 60 秒缓存放行。
_STATIC_DIR = Path(__file__).resolve().parents[1] / "static"
_STAMP_RE = re.compile(r'\b(src|href)="(/static/[^"?#]+)(?:\?[^"]*)?"')
_STAMP_TTL = 1.0                         # 版本戳的重算间隔（秒）：改完片最多 1 秒生效
_MISSING_PAGE = "<h1>支路工作台缺失：webapp/static/lanes.html</h1>"


def _file_v(path):
    """一个文件的版本号 = 它的 mtime（十六进制）。取不到就给 0，不让页面因此 500。"""
    try:
        return format(int(path.stat().st_mtime), "x")
    except Exception:                       # noqa: BLE001
        return "0"


def _stamp_key_of(html, base):
    """先把"引用了哪些文件、各自什么 mtime"做成键。

    这一步不构造字符串，只 finditer + stat：页面每请求一次都要过，得便宜
    （实测 15 个引用 ≈ 1–2ms；拼字符串那一步只在键变了才做）。
    """
    out = []
    for m in _STAMP_RE.finditer(html):
        url = m.group(2)
        out.append((url, _file_v(base / url[len("/static/"):])))
    return tuple(out)


def _apply_stamp(html, key, base):
    """按算好的键把 `?v=` 一个个换上去。"""
    del base                                 # 键里已经是"文件 → 版本"，这里不再 stat
    vmap = dict(key)

    def _one(m):
        attr, url = m.group(1), m.group(2)
        return '%s="%s?v=%s"' % (attr, url, vmap.get(url, "0"))

    return _STAMP_RE.sub(_one, html)


def stamp_static_urls(html, static_dir=None):
    """把 HTML 里 `/static/*.js|css` 的 `?v=` 换成文件 mtime。

    返回 (新文本, key)：key 就是缓存键 —— 只要这串不变，拼好的 HTML 不必重做。
    用正则在"读页面"这一层做，而不是让每个 `<script>` 手写版本号：片数会变（12 片就是
    一次变），手写的号迟早对不上（`skin.js?v=163` 就是活证据）。
    """
    base = Path(static_dir) if static_dir else _STATIC_DIR
    key = _stamp_key_of(html, base)
    return _apply_stamp(html, key, base), key


def lanes_page_text():
    """lanes.html 的正文 + 版本戳。两级缓存：原文按 HTML mtime，戳按被引用文件的 mtime 串。

    调用方（`_h_get_lanes_page`）本来就在持 `jobs_lock`，这里不再加锁。
    """
    try:
        hmt = LANES_PAGE_PATH.stat().st_mtime
    except Exception:                       # noqa: BLE001
        return _LANES_HTML_CACHE["text"] or _MISSING_PAGE
    if hmt != _LANES_HTML_CACHE["mtime"] or not _LANES_HTML_CACHE["raw"]:
        try:
            _LANES_HTML_CACHE["raw"] = LANES_PAGE_PATH.read_text(encoding="utf-8")
            _LANES_HTML_CACHE["mtime"] = hmt
            _LANES_HTML_CACHE["stamp_key"] = None   # 原文变了，戳必须重算
        except Exception:                   # noqa: BLE001
            if not _LANES_HTML_CACHE["text"]:
                _LANES_HTML_CACHE["text"] = _MISSING_PAGE
            return _LANES_HTML_CACHE["text"]
    # 戳本身有 1 秒 TTL：Windows 上一次 stat 约 0.5ms，15 个引用就是 7–8ms，
    # 每来一个页面请求都量一遍不值得。HTML 原文仍按 mtime 实时判（那一次 stat 便宜）。
    now = time.time()
    if (_LANES_HTML_CACHE["stamp_key"] is not None
            and now - _LANES_HTML_CACHE["stamp_at"] < _STAMP_TTL):
        return _LANES_HTML_CACHE["text"]
    key = _stamp_key_of(_LANES_HTML_CACHE["raw"], _STATIC_DIR)
    if key != _LANES_HTML_CACHE["stamp_key"]:
        _LANES_HTML_CACHE["stamp_key"] = key
        _LANES_HTML_CACHE["text"] = _apply_stamp(_LANES_HTML_CACHE["raw"], key, _STATIC_DIR)
    _LANES_HTML_CACHE["stamp_at"] = now
    return _LANES_HTML_CACHE["text"]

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
    return Path(_deps.PROJECT_ROOT) / "logs" / "cold-cost.json"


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
        if str(Path(_deps.PROJECT_ROOT) / "scripts") not in sys.path:
            sys.path.insert(0, str(Path(_deps.PROJECT_ROOT) / "scripts"))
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
        g = _deps.load_config() or {}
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
        rel = os.path.relpath(str(abs_path), str(_deps.PROJECT_ROOT)).replace("\\", "/")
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
        out = str(_deps.PROJECT_ROOT / job["output_rel"])
    return Path(out) if out else None


# ── P134：支路自己的续跑口——每条支路"要什么材料才能照原样再跑" ──────────
# P133 只给 codev 开了一条 `/codev/rerun`，另三条支路点「↻ 续跑」仍会先撞 400
# 「这是支路任务，不能从主线重启」。这一批把材料判定抽出来：给它一条 lane、
# 一份 job.config 和一个产出目录，它就能答"这条能不能就地续跑、缺的到底是什么"。
# 抽成模块级是为了能被单测真调（不经过 HTTP），handler 只剩流程。
LANE_RERUN_LANES = ("codev", "talk", "reverse", "cut")


