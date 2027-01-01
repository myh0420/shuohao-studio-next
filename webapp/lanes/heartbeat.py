#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""阶段心跳（P60）：把"这一步还在跑、跑到哪儿"变成页面上的硬信息。

为什么要有它
------------
P59 加了 T3.5 稿声对齐，一步就要 10–19 秒；T4 渲一条 37 秒片要 110 秒。这段时间里
页面上只有两个字符——`▶ T4 图板渲染`，然后什么也不动。人看到的"卡住"和真的卡住
一模一样：

* 62 秒的 T4 在第 40 秒死掉，页面和"正在渲第 300 帧"长得一样，只能干等到超时；
* 反过来，任务明明在推进，人以为卡死了，去点停止，白烧一次算力。

这一批把两种信息补上：**进度**（第几帧/共几帧，只对能数得清的东西）+ **心跳**
（最后一次有动静是几秒前，所有步骤都有）。

三条硬规矩
----------
1. **不编百分比**。查得到的 `total` 才算 `pct`；查不到就是 `null`，页面显示"已 12.4s
   · 这一阶段没有更细的进度"。一个假进度条比没有更坏：它会让人相信一件不存在的事。
2. **不写库**。心跳每秒都在变，落盘是浪费，也会让 `jobs.db` 每跑一条任务多写几十次。
   心跳只活在内存里的 step 字典上，页面轮询 `GET /api/job/<id>` 就能读到（和
   `job_runtime._publish_progress` 一个路子）。
3. **失败不影响出片**。探针抛异常、线程起不来、ctx 缺字段，一律静默降级成"没有心跳"，
   绝不把一条正在渲的片子弄挂。

页面侧读的是 `steps[].beat`：`{stage, done, total, unit, pct, elapsed, idle, at, stall}`。
`idle`/`stall` 由 `refresh()` 按"请求这一刻"重算——如果只在写入时算一次，一个真卡死的
步骤会永远显示"1.2 秒前有动静"。
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

# 最早多久推一次心跳。比前端轮询间隔（1.5s）略快，页面每次刷新都能看到新数；
# 再快没有意义（没有人眼需要 10Hz 的"第几帧"），只会白抢 CPU。
DEFAULT_INTERVAL = 1.0

# 探针多久跑一次。必须比推送间隔快：两者取同一个数时，"探针到点"和"推送节流"
# 会互相错拍——实测（P60 第一轮）推送只剩每 3.4 秒一次，看起来像心跳漏了。
PROBE_INTERVAL = 0.35

# 多久没动就判"心跳停了"。取 8 秒的依据：本机最长的单次不可分解动作是 whisper
# 识别（10–19 秒），而那一步走 stage-only（没有 total，不判卡）；能判卡的步骤里
# 最长的一帧约 200ms，8 秒等于连续 40 帧没有新产物——那基本就是死了。
STALL_SEC = 8.0

# 停滞判定不能只看一个死数：同一把尺子量"帧"和量"句"完全不是一回事。
# T4 一帧 40ms，8 秒不动 = 200 帧没落地，基本就是死了；T2 一句 edge-tts 实测
# 要 18 秒（网络慢时更久），8 秒不动是**正常**的，按死数判就是误报。
# 所以门槛在读的时候自适应：`max(STALL_SEC, 3 × 最近几次进度间隔的中位数)`。
# 第一次"进度停住"必然没人知道该等多久——那时只有下限 8 秒可用，这也是为什么
# done=0 的起步段干脆不判（见 _judge）。
STALL_FACTOR = 3.0
STALL_HISTORY = 6      # 只留最近 6 次进度间隔，够算中位、又不让心跳文档变胖

# 单步最多推多少次心跳，防病态（比如探针在一个空目录上死循环 1 小时）。
MAX_TICKS = 2000

# ── P61：台账与中止 ───────────────────────────────────────────────────────
# 心跳台账的落盘名。点开头是故意的：P57 的产物发布契约只认白名单里的产物名，
# 台账既不是产物、也不该被人当产物打开；同时点开头也不会干扰 `products` 的扫描。
LEDGER_NAME = ".beat.jsonl"

# 判到"卡住"之后还要再等多久才真动手杀。为什么要这层宽限：判卡本身是"超过 3 倍
# 节律没动"，在节律突然变慢（机器被别的任务抢了 CPU、磁盘被 Windows Defender 扫）
# 时会出现一两分钟的长帧，那不是死。宽限 30 秒等于"承认慢，但不承认死"。
ABORT_GRACE = 30.0

# 中止后写进产出目录的标记文件名。产物契约与 run_manifest 都按白名单读，
# 这个文件只是"给人看的一句话"：这一跑是半截的。
ABORT_MARK = ".aborted.json"

# ── P62：闸门三档 + 连环中止预算 ─────────────────────────────────────────
# P61 的闸门只有"开/关"两态，而"开"意味着杀进程。"会不会误杀"这件事没法靠参数
# 调到零，只能靠**分级**：多数时候人只想知道"它停了"，少数时候才要"替我杀掉"。
GATE_MODES = ("off", "warn", "kill")
GATE_WARN_WORDS = ("warn", "warn-only", "warn_only", "alert", "告警", "只告警")
GATE_KILL_WORDS = ("1", "true", "yes", "on", "kill", "abort", "杀", "中止")

# 连环中止预算：同一条任务里，`ABORT_WINDOW` 秒内被中止的步骤数到了 `ABORT_MAX_STEPS`
# 就认定"不是某一步死了，是这台机器/这块盘出事了"，后面的步骤不再起。
# 为什么要有它：单步闸门只看自己，磁盘一慢会连续判死五六个步骤，每个都"合规"，
# 合起来却把整条片子拆成半截——这个账只有跨步骤才算得出来。
ABORT_MAX_STEPS = 2
ABORT_WINDOW = 180.0

_BEAT_KEY = "beat"

# ── P93：台账写的串行锁 ─────────────────────────────────────────────────
# 为什么必须有：走路账的有两条腿——`mark_stage()` 每次在 Step 边界**新开**一个
# 文件句柄写一行，而 `StepShell`/`Beat` 那条腿拿着一个长命句柄每秒写一行。
# Windows 上 `open(path, "a")` 的"跳到末尾再写"不是原子的：两个句柄各自 seek
# 到**自己记着的**末尾，后写的那行会压掉前一行的一半。P93 真机取证时就撞上了——
# `.beat.jsonl` 里出现半行 `ticks": 2, "note": …`，按行 json 解析直接抛异常。
# 锁只在同进程内有效，而这里的写者全在同一个服务进程里，够了。
_LEDGER_LOCK = threading.Lock()


def gate_mode(cfg):
    """把 cfg 里的 `beat_abort` 解释成三档之一：`off` / `warn` / `kill`。

    兼容 P61 的写法：`1/true/yes/on` 一律当 `kill`（那时只有开关两态，写 1 就是
    "替我杀"）。认不出来的值一律降级成 `off`——**不确定的时候不动手**，
    这比"猜一个"安全得多。
    """
    raw = str((cfg or {}).get("beat_abort") or "").strip().lower()
    if not raw or raw in ("0", "false", "no", "off", "none", "-"):
        return "off"
    if raw in GATE_WARN_WORDS:
        return "warn"
    if raw in GATE_KILL_WORDS:
        return "kill"
    return "off"


def gate_cfg(cfg):
    """一次把闸门的三样参数解析好：档位、宽限、连环预算。"""
    c = cfg or {}
    mode = gate_mode(c)
    try:
        grace = float(c.get("beat_abort_grace"))
    except (TypeError, ValueError):
        grace = ABORT_GRACE
    try:
        max_steps = int(c.get("beat_abort_budget"))
    except (TypeError, ValueError):
        max_steps = ABORT_MAX_STEPS
    try:
        window = float(c.get("beat_abort_window"))
    except (TypeError, ValueError):
        window = ABORT_WINDOW
    return {"mode": mode, "grace": max(0.0, grace),
            "max_steps": max(1, max_steps), "window": max(1.0, window)}


class AbortBudget:
    """连环中止预算：窗口内被中止的步数够了就"封盘"，后面的步骤不再起。

    `hit()` 在中止发生时调用，返回 `True` 表示"这一枪是压死骆驼的那一枪"。
    只认 `kill` 档——`warn` 档什么都没杀，没有"连环"可言。
    """

    def __init__(self, max_steps=ABORT_MAX_STEPS, window=ABORT_WINDOW):
        self.max_steps = max(1, int(max_steps))
        self.window = max(1.0, float(window))
        self.hits = []
        self.blocked = False

    def _live(self, now):
        return [t for t in self.hits if now - t <= self.window]

    def hit(self, now=None):
        now = _now() if now is None else float(now)
        self.hits = self._live(now) + [now]
        if len(self.hits) >= self.max_steps:
            self.blocked = True
        return self.blocked

    def blocked_now(self, now=None):
        """封盘与否（按当前时间重算：窗口过期的历史不该一直挡着）。"""
        now = _now() if now is None else float(now)
        if self.blocked and len(self._live(now)) < self.max_steps:
            self.blocked = False
        return self.blocked

    def reason(self):
        return ("%d 步在 %.0fs 内接连中止，判定为环境问题（不是某一步死了）"
                % (len(self.hits), self.window))


def _now():
    return time.time()


def _ratio(done, total):
    """百分比：只有两端都成立才算，否则 None（**不编**）。"""
    try:
        d, t = int(done), int(total)
    except (TypeError, ValueError):
        return None
    if t <= 0 or d < 0:
        return None
    return min(100, int(d * 100 / t))


def count_files(dirpath, patterns, cap=None, since=None):
    """数目录里匹配的文件个数（探针用）。

    为什么拿文件数当进度：子进程在逐帧写盘，父进程看不见它内部循环，但看得见
    盘上的变化。这比"让子进程打印进度再解析"少改一处代码，也不受子进程缓冲影响
    ——`print(..., flush=True)` 忘了加就永远读不到，而文件落盘是既成事实。

    `since`（epoch 秒）是关键：**上一轮的产物还在目录里**。P60 第二轮实测，
    force 重渲时目录里已有 600 张旧帧，第一眼就数出 600/600 = 100%（一步没渲却
    显示满了），随后子进程边清边写，数字一路从 600 掉到 0 再爬起来——页面上的
    进度条会倒退。只数"这一刻之后落盘的文件"就没有这个问题，也因此天然单调。
    """
    import fnmatch
    import os
    from pathlib import Path
    d = Path(dirpath)
    if not d.is_dir():
        return 0
    pats = list(patterns or ("*",))
    n = 0
    try:
        with os.scandir(d) as it:
            for e in it:
                try:
                    if not e.is_file():
                        continue
                except OSError:
                    continue
                if not any(fnmatch.fnmatch(e.name, p) for p in pats):
                    continue
                if since is not None:
                    try:
                        if e.stat().st_mtime < float(since):
                            continue
                    except OSError:
                        continue
                n += 1
                if cap and n >= cap:
                    return cap
    except Exception:
        return n
    return n


class Ledger:
    """心跳台账：把"这一刻这一步在第几帧、还有多久没动"按行追加进 `.beat.jsonl`。

    为什么心跳已经有内存态了还要落一份：内存里的 `steps[].beat` 只保留**最后一帧**，
    任务一结束（或进程一崩）就什么都不剩。事后想回答"这条 82 秒的任务为什么慢"
    必须有时间轴，而不是一个终点。落盘成本很低（每秒一行、每行不到 200 字节），
    而且和 `run.log` 一样是"坏了也不影响出片"的旁路。

    写失败一律吞掉：磁盘满、目录被删、文件被占用都不该让一条正在渲的片子失败。
    """

    def __init__(self, path, step=""):
        self.path = Path(path)
        self.step = str(step or "")
        self.fh = None
        self.wrote = 0
        self.error = ""

    def _handle(self):
        if self.fh is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.fh = open(self.path, "a", encoding="utf-8")
        return self.fh

    def write(self, ev, **fields):
        try:
            doc = {"t": round(_now(), 3), "ev": str(ev), "step": self.step}
            for k, v in fields.items():
                if v is not None:
                    doc[k] = v
            line = json.dumps(doc, ensure_ascii=False) + "\n"
            # 整行一次写、整段持锁：见 _LEDGER_LOCK 的说明（P93 真机撞到过撕裂行）。
            with _LEDGER_LOCK:
                fh = self._handle()
                fh.write(line)
                fh.flush()      # 崩在半路也要留下已经发生的事实
            self.wrote += 1
            return True
        except Exception as e:
            self.error = str(e)[:120]
            return False

    def close(self):
        try:
            if self.fh is not None:
                self.fh.close()
        except Exception:
            pass
        self.fh = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def open_ledger(out_dir, step="", name=""):
    """开一份台账；拿不到目录就返回 None（调用方全程按 Optional 处理）。

    `name` 是 `step` 的别名：ctx.run 那边按"步骤名"传，这里两个都收，
    免得调用方记两套参数名（P61 第一版就因为只收 `step=` 而静默退化成"没有心跳"）。
    """
    try:
        if not out_dir:
            return None
        return Ledger(Path(out_dir) / LEDGER_NAME, step=(name or step))
    except Exception:
        return None


_LIN = {}     # str(path) -> ((mtime_ns, size), [行 dict, ...])
_LIN_MAX = 40  # 只记住最近被看的那些目录，进程长出几百条任务也不至于攒住


def _lines(out_dir, max_bytes=1 << 20):
    """把台账读成行列表，**同一份文件一次只解析一遍**（P171）。

    为什么：详情页一次请求要读三样东西——每步的缩略曲线（`read_series`）、
    大步耗时（`read_stages`）、每步跨度（`read_step_spans`）。三件各开一次
    `.beat.jsonl`，而这一份在一条 450 秒的片里是 **484 KB**：三件各 15–18 ms，
    合计 47 ms 里有 30 ms 是"把同一份文件读第二遍、第三遍"。

    现在三件共用这一份解析结果；文件变了（`(mtime_ns, size)` 不同）才重读。
    """
    p = Path(out_dir) / LEDGER_NAME
    key = str(p)
    try:
        st = p.stat()
    except OSError:
        return []
    stamp = (int(st.st_mtime_ns), int(st.st_size))
    hit = _LIN.get(key)
    if hit and hit[0] == stamp:
        return hit[1]
    rows = []
    try:
        size = int(st.st_size)
        fh = open(p, "rb")
        try:
            if size > max_bytes:
                fh.seek(size - max_bytes)
                fh.readline()       # 丢掉被截断的半行
            for raw in fh:
                try:
                    rows.append(json.loads(raw.decode("utf-8", "replace")))
                except Exception:
                    continue
        finally:
            fh.close()
    except Exception:
        return []
    if len(_LIN) > _LIN_MAX:
        for k in list(_LIN.keys())[:10]:
            _LIN.pop(k, None)
    _LIN[key] = (stamp, rows)
    return rows


def read_series(out_dir, max_points=24, max_bytes=1 << 19):
    """把台账读成"每步一条缩略曲线"，给详情页画 sparkline。

    返回 `{step_name: [[elapsed, pct_or_-1], ...]}`，**按步各自的 t0 归一**——不同步骤
    起点不同，直接画绝对时间会把它们挤在右端。`pct` 为 -1 表示这一步没有分母
    （stage-only），前端据此只画"有没有动静"，不画假的百分比。

    P171：行由 `_lines()` 提供（同一份台账三个读法共用一次解析）。
    """
    out = {}
    for d in _lines(out_dir, max_bytes=max(max_bytes, 1 << 20)):
        if d.get("ev") != "beat":
            continue
        nm = d.get("step") or ""
        if not nm:
            continue
        t = float(d.get("t") or 0)
        t0 = float(d.get("t0") or t)
        pct = d.get("pct")
        out.setdefault(nm, []).append([round(max(0.0, t - t0), 2),
                                       (-1 if pct is None else int(pct))])
    # 等距抽稀：保留首尾，中间按步长取，最多 max_points 个点
    for nm, pts in list(out.items()):
        n = len(pts)
        if n > max_points > 2:
            step = (n - 1) / float(max_points - 1)
            keep = [pts[min(n - 1, int(round(i * step)))] for i in range(max_points)]
            out[nm] = keep
        else:
            out[nm] = pts
    return out


def mark_stage(out_dir, stage, ev="step_in", **kw):
    """由**主线程**在 Step 边界写一行台账（P64）。

    为什么心跳不能只有线程那一条腿：主链的步骤是进程内重计算，写心跳的线程会被
    同进程的计算饿住——P63 三次真跑里，长 LLM 步骤一开始，心跳就整段空白
    （138s / 174s），直到那一步快收尾才抢回节拍。线程要抢调度，而主线程**不需要**
    抢：它就在干活，进 Step 和出 Step 这两行由它自己写，一定落得下来。

    所以每大步至少有两行：`step_in`（开工）与 `step_out`（收工，带真实 span）。
    哪怕中间一行心跳都没有，也能回答"这一步花了多久"。
    """
    led = open_ledger(out_dir, name=str(stage or ""))
    if led is None:
        return False
    try:
        return led.write(ev, **kw)
    finally:
        led.close()


def read_stages(out_dir, max_bytes=1 << 20):
    """把 `step_in` / `step_out` 读成"每大步一次"的耗时表：`{stage: {...}}`。

    同名大步被重跑过就取**最后一次**：跑第二遍时上一次的耗时已经没有意义了。
    """
    out = {}
    for d in _lines(out_dir, max_bytes=max_bytes):
        ev = d.get("ev")
        if ev not in ("step_in", "step_out"):
            continue
        nm = str(d.get("step") or "")
        if not nm:
            continue
        slot = out.setdefault(nm, {"stage": nm, "start": None,
                                   "end": None, "span": None, "verdict": ""})
        if ev == "step_in":
            slot.update(start=float(d.get("t") or 0), end=None, span=None,
                        verdict="")
        else:
            slot["end"] = float(d.get("t") or 0)
            if d.get("span") is not None:
                # 主线程在 Step 边界自己量了一次，就用它：它不受读盘时间影响。
                slot["span"] = round(float(d.get("span")), 1)
            elif slot.get("start"):
                slot["span"] = round(slot["end"] - slot["start"], 1)
            slot["verdict"] = str(d.get("verdict") or "")
    for slot in out.values():
        if slot.get("start"):
            slot["start"] = round(slot["start"], 3)
        if slot.get("end"):
            slot["end"] = round(slot["end"], 3)
    return out


def read_step_spans(out_dir, max_bytes=1 << 20):
    """把台账读成"每个子步骤一共花了多久"：`{step: {span, beats, hole}}`（P65）。

    为什么单独一份：`read_series` 只抽 24 个点给 sparkline，画得出来但读不出"多久"。
    步骤列表上那条 warn 行如果不带时长，用户只知道"它出过问题"，不知道"它耗了
    265 秒，其中 174 秒没有节拍"——这两件事在处理上完全不同。

    span 取「第一条 beat」到「finish（没有就最后一条）」。hole 取该步 hole 事件
    的 gap 之和：一段空白可能是 1 个数秒、也可能十几秒，加起来才是真实代价。
    """
    out = {}
    for d in _lines(out_dir, max_bytes=max_bytes):
        nm = str(d.get("step") or "")
        if not nm:
            continue
        slot = out.setdefault(nm, {"span": None, "beats": 0, "hole": 0.0,
                                   "_t0": None, "_t1": None})
        ev = d.get("ev")
        t = float(d.get("t") or 0)
        if ev == "beat":
            slot["beats"] += 1
            if slot["_t0"] is None:
                slot["_t0"] = t
            slot["_t1"] = t
        elif ev in ("finish", "note") and slot["_t0"] is not None:
            slot["_t1"] = max(slot["_t1"] or t, t)
        elif ev == "hole":
            slot["hole"] = round(slot["hole"] + float(d.get("gap") or 0), 1)
    for slot in out.values():
        if slot["_t0"] is not None and slot["_t1"] is not None:
            slot["span"] = round(max(0.0, slot["_t1"] - slot["_t0"]), 1)
        slot.pop("_t0", None)
        slot.pop("_t1", None)
    return out


def mark_aborted(out_dir, step, reason, extra=None):
    """在产出目录留一句"这一跑是半截的"（`.aborted.json`，累积多条）。

    为什么不用 run.json 的字段：run.json 是产物契约的一部分（P57 会校验它的
    products），往里塞运行时状态会把"产物"和"过程"混在一起。这里是旁路文件，
    人和后续批次都能读，但发布契约不认识它。
    """
    try:
        p = Path(out_dir) / ABORT_MARK
        doc = {"steps": []}
        if p.is_file():
            try:
                doc = json.loads(p.read_text(encoding="utf-8")) or {"steps": []}
            except Exception:
                doc = {"steps": []}
        item = {"step": str(step), "reason": str(reason),
                "at": time.strftime("%Y-%m-%d %H:%M:%S")}
        if extra:
            item.update({k: v for k, v in extra.items() if v is not None})
        doc.setdefault("steps", []).append(item)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        return p
    except Exception:
        return None


def kill_proc(proc):
    """杀掉一步的子进程树（含网关请求的孤儿），走 job_runtime 里同一套实现。

    不自己起 taskkill：Windows 上 `terminate()` 只杀直接子进程，python 再往下挂的
    ffmpeg/chrome 会变孤儿继续烧 CPU——那条路 P5 已经踩过了。
    """
    if proc is None:
        return False
    try:
        import job_runtime as _jr
        _jr._kill_proc_tree(proc)
        return True
    except Exception:
        try:
            proc.kill()
            return True
        except Exception:
            return False


def _beat_doc(stage, done, total, unit, note, t0, at, prem, ticks, finished,
              gaps=()):
    return {
        "stage": str(stage or ""),
        "done": int(done or 0),
        "total": (int(total) if total not in (None, "") else None),
        "unit": str(unit or ""),
        "pct": _ratio(done, total),
        "note": str(note or ""),
        "t0": round(float(t0), 3),
        "at": round(float(at), 3),
        # prem = 进度上一次**真的变了**的时刻（done 涨了、或换了阶段）。
        # 和 at 分开是 P60 第一轮取证逼出来的：心跳每 1 秒照推，但帧数没涨时
        # at 一直被刷新，idle 永远很小 —— "还在推心跳"被误当成"还在干活"。
        "prem": round(float(prem), 3),
        # 最近几次"进度间隔"（秒）。读侧靠它算自适应判卡门槛：帧是 1 秒一格，
        # 句是 18 秒一格，同一个 8 秒门槛对前者合适、对后者纯属冤枉。
        "gaps": [round(float(g), 2) for g in (gaps or ())][-STALL_HISTORY:],
        "elapsed": round(max(0.0, at - t0), 1),
        # idle / pidle 在写入这一刻恒为 0：它们是"距今多久"，只有读的时候才算得准，
        # 由 refresh() 按请求时间重算。写在这里是为了前端拿到的结构永远齐全。
        "idle": 0.0,
        "pidle": 0.0,
        "ticks": int(ticks),
        "finished": bool(finished),
        "stall": None,
    }


def _mirror(ctx, step):
    """把心跳原地塞进 job 内存里的同一步骤（不写库、不深拷贝）。

    为什么要绕这一下：`ctx.notify()` 会把 steps **深拷贝**一份交给 job，于是
    ctx 里那个 step 对象和页面读到的那份不是同一个。心跳若只改 ctx 里的对象，
    页面上要等到下一个步骤开始/结束（下一次 notify）才看得到——那就完全失去了
    "每秒都在动"的意义。
    """
    jid = getattr(ctx, "job_id", None)
    if not jid:
        return False
    try:
        import job_runtime as _jr
        cache = getattr(_jr.jobs, "_cache", _jr.jobs)
        j = cache.get(jid)
        if not j:
            return False
        name = step.get("name")
        for s in reversed(j.get("steps") or []):
            if s.get("name") == name and s.get("status") == "running":
                s[_BEAT_KEY] = dict(step.get(_BEAT_KEY) or {})
                j["last_update"] = _now()
                return True
    except Exception:
        pass
    return False


class Shim:
    """给"不在 build_lane_context 里"的调用方一个最小 ctx 替身。

    `_mirror()` 只认 `job_id` 一个字段，所以 `ctx.run()` 内部（那里拿不到完整 ctx）
    也能挂心跳——不必为了心跳把整条 ctx 传进子进程执行器。
    """

    def __init__(self, job_id=""):
        self.job_id = str(job_id or "")


class Beat:
    """一步的心跳。用法：

        b = attach(ctx, st, unit="帧", total=1113, stage="渲帧")
        b.tick()                 # 渲完一帧
        b.stage("叠字幕")        # 换阶段（进度归零，total 清空）
        b.finish()

    所有方法都返回 bool（这次有没有真的推送），调用方可以完全不看返回值——
    心跳失败不影响流程。
    """

    def __init__(self, ctx, step, unit="", total=None, stage="", note="",
                 interval=DEFAULT_INTERVAL, ledger=None, name=""):
        self.ctx = ctx
        self.step = step if isinstance(step, dict) else {}
        self.unit = str(unit or "")
        self.total = total
        self.stage_name = str(stage or "")
        self.note = str(note or "")
        self.interval = max(0.0, float(DEFAULT_INTERVAL if interval is None
                                       else interval))
        self.t0 = _now()
        self.prem = self.t0        # 进度最后一次真的变了（见 _beat_doc 里 prem 的说明）
        self.gaps = []             # 最近几次进度间隔（判卡门槛靠它自适应）
        self.t_push = 0.0
        self.ticks = 0
        self.done = 0
        self.finished = False
        self.aborted = False       # P61：被判卡中止过（Guard 置位）
        self.ledger = ledger       # P61：台账（可为 None）
        self._owns_ledger = False  # 台账是不是自己开的（是就由自己关）
        self._keep = None          # P61：保活线程（没有探针的步骤每秒报一次活）
        if isinstance(self.ledger, Ledger) and not self.ledger.step:
            self.ledger.step = str(name or (self.step or {}).get("name") or "")
        self.push(True)

    # ── 写 ────────────────────────────────────────────────────────────────
    def push(self, force=False):
        if self.finished and not force:
            return False
        now = _now()
        if not force and now - self.t_push < self.interval:
            return False
        if self.ticks >= MAX_TICKS:
            return False
        self.t_push = now
        self.ticks += 1
        doc = _beat_doc(self.stage_name, self.done, self.total,
                        self.unit, self.note, self.t0, now,
                        self.prem, self.ticks, self.finished, self.gaps)
        if self.aborted:
            doc["aborted"] = True
        self.step[_BEAT_KEY] = doc
        _mirror(self.ctx, self.step)
        # 台账每推一次记一行。这里是**唯一**能证明"心跳在推、进度没动"的地方：
        # 页面只保留最后一帧，事后谁也说不清中间那 40 秒到底发生了什么。
        if isinstance(self.ledger, Ledger):
            self.ledger.write("beat", stage=doc["stage"], done=doc["done"],
                              total=doc["total"], pct=doc["pct"],
                              elapsed=doc["elapsed"],
                              # t0 必须跟着走：读侧拿它把不同步骤归到各自起点，
                              # 少了它每条曲线的 x 全变成 0（P61 第一版真跑就这样，
                              # 首点末点都是 [0.0, …]，页面上等于没有时间轴）。
                              t0=doc["t0"], ticks=doc["ticks"],
                              note=(doc["note"] or None))
        return True

    def _mark(self, now=None):
        """进度真的变了：把上一次的间隔记进历史，再把 prem 挪到此刻。"""
        now = _now() if now is None else now
        if self.prem and now > self.prem:
            self.gaps = (self.gaps + [round(now - self.prem, 2)])[-STALL_HISTORY:]
        self.prem = now

    def set(self, stage=None, done=None, total=None, unit=None, note=None,
            force=False):
        moved = False
        if stage is not None and str(stage) != self.stage_name:
            self.stage_name = str(stage)
            moved = True
        if done is not None:
            try:
                d = max(0, int(done))
                if d != self.done:
                    moved = True
                self.done = d
            except (TypeError, ValueError):
                pass
        if total is not None:
            self.total = total
        if unit is not None:
            self.unit = str(unit)
        if note is not None:
            self.note = str(note)
        if moved:
            self._mark()
        return self.push(force)

    def tick(self, n=1, note=None):
        try:
            self.done = max(0, self.done + int(n))
        except (TypeError, ValueError):
            self.done += 1
        if note is not None:
            self.note = str(note)
        self._mark()
        return self.push(False)

    def stage(self, name, note=None, total=None, unit=None):
        """换阶段：done 归零、total 换成新阶段的总量（不传就清空——不留旧分母）。"""
        self.stage_name = str(name or "")
        self.done = 0
        self.total = total
        if unit is not None:
            self.unit = str(unit)
        self.note = str(note or "")
        # 新阶段是新的节律：旧间隔不能拿来判它的卡，而且跨阶段的间隔本身没有意义。
        self.gaps = []
        self.prem = _now()          # 换阶段算一次"进度变化"，新阶段的空档期重新起算
        if isinstance(self.ledger, Ledger):
            self.ledger.write("stage", stage=self.stage_name,
                              total=self.total, note=(self.note or None))
        return self.push(True)

    def beat(self, note=None):
        """只报"还活着"，不动进度（stage-only 的步骤用它）。"""
        if note is not None:
            self.note = str(note)
        return self.push(False)

    def _close_owned(self):
        """收尾时关掉自己开的台账/保活线程（外部传进来的由外部关，别关两次）。"""
        keep = getattr(self, "_keep", None)
        if keep is not None:
            try:
                keep.stop()
            except Exception:
                pass
            self._keep = None
        if self._owns_ledger and isinstance(self.ledger, Ledger):
            try:
                self.ledger.close()
            except Exception:
                pass

    def finish(self, note=None):
        if note is not None:
            self.note = str(note)
        self.finished = True
        ok = self.push(True)
        try:
            b = self.step[_BEAT_KEY]
            b["finished"] = True
            b["stall"] = False
            # 冻结"已进行时长"：收尾之后 refresh 还在按"现在"重算，不钉住的话
            # 一条 10 分钟前完成的步骤会显示"已 640.2s"（P60 第二轮实测踩到）。
            b["end"] = b.get("at")
        except Exception:
            pass
        if isinstance(self.ledger, Ledger):
            try:
                self.ledger.write("finish",
                                  elapsed=(self.step.get(_BEAT_KEY) or {}).get("elapsed"),
                                  ticks=self.ticks)
            except Exception:
                pass
        self._close_owned()
        return ok

    def stall(self, reason, pidle=None, stall_after=None):
        """判卡**告警**：只记"这一步停住了"，不动 finished、不杀进程（P62 warn 档）。

        为什么要单独一个方法而不是复用 abort：abort 会把步骤钉成"已中止"，
        页面就把它画成红条；可 warn 档下进程还活着、还在跑，甚至可能自己恢复。
        两者在页面上必须长得不一样，否则"告警"会被当成"已经死了"。
        """
        now = _now()
        try:
            b = self.step[_BEAT_KEY]
            b["stall_warned"] = True
            b["stall_reason"] = str(reason or "")
            b["stall_pidle"] = round(float(pidle), 1) if pidle is not None else None
            b["stall_after"] = stall_after
            b["stall_at"] = now
        except Exception:
            pass
        if isinstance(self.ledger, Ledger):
            self.ledger.write("warn", reason=str(reason or ""),
                              pidle=(round(float(pidle), 1) if pidle is not None else None),
                              stall_after=stall_after, ticks=self.ticks)
        return True

    def abort(self, reason, pidle=None, stall_after=None):
        """判卡中止：把"为什么被杀"钉在这一步上，页面/台账/标记文件三处都留痕。

        顺序是**先记后杀**（调用方 Guard 负责杀）：进程被杀之后不一定还有机会写
        进度，所以原因必须落在动手之前。
        """
        self.aborted = True
        self.finished = True
        now = _now()
        try:
            self.push(True)
            b = self.step[_BEAT_KEY]
            b["finished"] = True
            b["stall"] = True
            b["aborted"] = True
            b["abort_reason"] = str(reason or "")
            b["abort_pidle"] = round(float(pidle), 1) if pidle is not None else None
            b["abort_after"] = stall_after
            b["end"] = now
        except Exception:
            pass
        if isinstance(self.ledger, Ledger):
            self.ledger.write("abort", reason=str(reason or ""),
                              pidle=(round(float(pidle), 1) if pidle is not None else None),
                              stall_after=stall_after, ticks=self.ticks)
        self._close_owned()
        return True


class Watch:
    """后台探针：每 `interval` 秒跑一次 `probe()`，把结果写进 beat。

    `probe()` 返回 dict（`done` / `total` / `stage` / `note`）或 None（这一轮没数到，
    不动）。返回值只用于"进度有没有前进"，不进页面。

    为什么用线程而不是在主线程里查：T4/T5 的主线程正阻塞在 `ctx.run()` 里等子进程，
    那里没有可以插探针的地方；而子进程在逐帧写盘这件事，从线程里看得一清二楚。
    """

    def __init__(self, beat, probe, interval=PROBE_INTERVAL, max_errors=5):
        self.beat = beat
        self.probe = probe
        self.interval = max(0.01, float(PROBE_INTERVAL if interval is None
                                        else interval))
        self.max_errors = int(max_errors or 5)
        self._stop = threading.Event()
        self._th = None
        self.errors = 0
        self.last_error = ""

    def _loop(self):
        while not self._stop.wait(self.interval):
            # 步骤已经收尾就退出：保活线程（probe=None）没有别的退出路径，
            # 不然一条 20 分钟的片子会留下一个每秒空转的线程，直到进程结束。
            if getattr(self.beat, "finished", False):
                return
            try:
                got = self.probe() if callable(self.probe) else None
                if isinstance(got, dict):
                    self.beat.set(stage=got.get("stage"), done=got.get("done"),
                                  total=got.get("total"), note=got.get("note"))
                elif isinstance(got, (tuple, list)) and len(got) >= 2:
                    self.beat.set(done=got[0], total=got[1],
                                  note=(got[2] if len(got) > 2 else None))
                else:
                    self.beat.beat()
                self.errors = 0
            except Exception as e:
                # 探针写错（目录删了、权限没了）不该让整条片子失败，也不该把线程打死：
                # 记下最后一次错误、连续错够多才退出，页面上仍然显示"最后有动静的时刻"。
                self.errors += 1
                self.last_error = str(e)[:160]
                if self.errors >= self.max_errors:
                    try:
                        self.beat.beat("心跳探针连续失败：%s" % self.last_error)
                    except Exception:
                        pass
                    return

    def start(self):
        if self._th is not None:
            return self
        self._th = threading.Thread(target=self._loop, name="p60-beat", daemon=True)
        self._th.start()
        return self

    def stop(self, final_probe=True):
        """停表。`final_probe=True` 时先补探一次再收尾。

        为什么要补这一次：探针 0.35 秒一扫，而子进程写完最后一帧到退出只隔几十毫秒，
        经常"最后一个文件永远没被数到"——真跑里 T4 就停在 599/600。补探一次不用
        再猜，页面收尾显示的是 600/600。
        """
        self._stop.set()
        th = self._th
        if th is not None and th.is_alive():
            th.join(timeout=max(1.0, self.interval * 2))
        self._th = None
        if final_probe and callable(self.probe):
            try:
                got = self.probe()
                if isinstance(got, dict):
                    self.beat.set(stage=got.get("stage"), done=got.get("done"),
                                  total=got.get("total"), note=got.get("note"))
                elif isinstance(got, (tuple, list)) and len(got) >= 2:
                    self.beat.set(done=got[0], total=got[1])
            except Exception:
                pass
        return self

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()
        return False


class Guard(threading.Thread):
    """判卡闸门：这一步真的死了就杀掉它，别让人干等一个 40 分钟的超时。

    P60 只做到"报"，人看见红色还得自己点停止；而且 P60 的判卡只认**有分母**的
    步骤，stage-only 的步骤（T3.5/T5/T6）永远不判——那是有意的，见 `_judge`。

    三层保护，任何一条不满足就不动手：
      1. 判据本身要成立（`_judge`：有分母、已起步、没数完、进度停够久）；
      2. 还要再过一层**宽限**（`ABORT_GRACE`，默认 30 秒）——判卡是"超过 3 倍节律
         没动"，机器被抢 CPU 时会出现长帧，那不是死；
      3. 默认**不开**（cfg 里没有 `beat_abort` 就不建这个线程）。自动杀进程是会
         丢产物的动作，必须先被人显式要求，才轮到它生效。

    杀掉之后不一定还有机会写状态（进程已经没了），所以"为什么"在杀之前就落好：
    `Beat.abort()` 会写内存 step、台账、以及 `aborted` 标记位。
    """

    def __init__(self, beat, kill=None, grace=ABORT_GRACE, interval=0.5, mode="kill"):
        super().__init__(name="p62-guard", daemon=True)
        self.beat = beat
        self.kill = kill
        self.grace = max(0.0, float(ABORT_GRACE if grace is None else grace))
        self.interval = max(0.1, float(interval or 0.5))
        # P62：warn 档只落"告警"，绝不碰 kill；kill 档照旧先记后杀。
        self.mode = "warn" if str(mode or "").lower() == "warn" else "kill"
        self.aborted = False
        self.warned = 0
        self.reason = ""
        self.at = 0.0
        self.killed = 0        # kill 回调被调用了几次（0/1）
        # 名字不能叫 `_stop`：threading.Thread 自己有一个 `_stop()` 方法（join 收尾
        # 时会调），覆盖掉它会让线程静默地跑不起来——P61 第一版就是这么"闸门从不生效"
        # 的，而且不报错，只看得到"这一步没被杀"。
        self._stop_ev = threading.Event()

    def run(self):
        # Thread 子类必须自己接上循环：不写这个，start() 会立刻结束（默认 run() 什么都不做）。
        self._loop()

    def _loop(self):
        while not self._stop_ev.wait(self.interval):
            beat = self.beat
            if beat is None or getattr(beat, "finished", False):
                return
            b = (getattr(beat, "step", None) or {}).get(_BEAT_KEY) or {}
            if not isinstance(b, dict) or b.get("finished"):
                return
            try:
                pidle = _now() - float(b.get("prem") or 0)
            except (TypeError, ValueError):
                continue
            if not _judge(b, pidle):
                continue
            after = _stall_after(b.get("gaps"))
            if pidle <= after + self.grace:
                continue
            if self.mode == "warn":
                # 告警档：记一次就够，别每 0.5 秒往台账里刷同一句话。
                # 记完继续盯着——卡住又自己活过来的步骤，页面应该留下"曾停过 30s"。
                if not self.warned:
                    self.warned = 1
                    self.at = _now()
                    self.reason = ("进度停了 %.1fs（门槛 %ss + 宽限 %ss）"
                                   % (pidle, after, ("%g" % self.grace)))
                    try:
                        self.beat.stall(self.reason, pidle=pidle, stall_after=after)
                    except Exception:
                        pass
                continue
            self.aborted = True
            self.at = _now()
            self.reason = ("进度停了 %.1fs（门槛 %ss + 宽限 %ss）"
                           % (pidle, after, ("%g" % self.grace)))
            try:
                beat.abort(self.reason, pidle=pidle, stall_after=after)
            except Exception:
                pass
            if callable(self.kill):
                try:
                    self.kill()
                    self.killed += 1
                except Exception:
                    pass
            return

    def stop(self):
        self._stop_ev.set()
        if self.is_alive():
            try:
                self.join(timeout=max(1.0, self.interval * 3))
            except Exception:
                pass
        return self

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc):
        self.stop()
        return False


def guard(beat, kill=None, grace=None, interval=None, mode="kill"):
    """给 beat 挂判卡闸门并启动；beat 为 None 时返回一个哑对象。"""
    if beat is None:
        return _NullGuard()
    try:
        g = Guard(beat, kill=kill, grace=grace, interval=interval, mode=mode)
        g.start()
        return g
    except Exception:
        return _NullGuard()


class _NullGuard:
    aborted = False
    warned = 0
    reason = ""
    killed = 0

    def stop(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def attach(ctx, step, **kw):
    """建一个 Beat；任何异常都返回 None（调用方用 `if b:` 保护，或直接不看）。

    P61 起自带台账：调用方没传 `ledger`、但 ctx 上有 `output_path` 时，这里自己开一份
    （并在 finish/abort 时关掉）。理由：T3.5/T6 这类"直接在 talk 里 attach"的步骤
    不走 `ctx.run`，没有这条兜底它们的 10–19 秒就完全不在台账里——而恰恰是这两步最
    需要事后回答"到底慢在载模型还是慢在解码采样"。
    """
    keepalive = bool(kw.pop("keepalive", False))
    try:
        if kw.get("ledger") is None:
            out = getattr(ctx, "output_path", None) or getattr(ctx, "output_dir", None)
            if out:
                led = open_ledger(out, kw.get("name") or (step or {}).get("name") or "")
                if led is not None:
                    kw["ledger"] = led
                    b = Beat(ctx, step, **kw)
                    b._owns_ledger = True
                    if keepalive:
                        b._keep = watch(b, None)
                    return b
        b = Beat(ctx, step, **kw)
        if keepalive:
            b._keep = watch(b, None)
        return b
    except Exception:
        return None


class StepShell(threading.Thread):
    """给"进程内同步长步骤"挂心跳（P63，短视频主链用）。

    为什么支路那套不能直接搬：支路的每个长步骤都是一个子进程（ffmpeg / whisper /
    Chrome），所以有探针可数、有进程可杀。短视频主链的长步骤大多是**进程内的
    网络等待**——一次 LLM 填几十个角色卡、一次图像接口连出十张图、一次视频接口
    等一分钟一段。没有子进程、没有可数文件，只有"它到底还在不在"这一个问题。

    所以这里只管三件事：找个位置（这一步 append 出来的 step 字典）、每秒写一行
    心跳、收尾时写 finish。判卡不在这里——没有分母的步骤本来就不该被判卡。

    用法（Runner 里，一步一层）：
        sh = step_shell(ctx, since=len(ctx.steps), name=step.label)
        sh.start(); try: result = step.run(ctx) finally: sh.stop()
    """

    def __init__(self, steps, out_dir=None, name="", since=0, job_id="",
                 interval=1.0, probe=None, enabled=True):
        super().__init__(name="p63-step-shell", daemon=True)
        self.steps = steps if isinstance(steps, list) else []
        self.out_dir = out_dir
        self.name = str(name or "")
        self.since = int(since or 0)
        self.job_id = str(job_id or "")
        self.interval = max(0.2, float(interval or 1.0))
        # 巡检节奏比心跳快一档：主链上不少步骤只有 1–3 秒（一次校验、一次落盘），
        # 若按 1 秒才看一次 steps 列表，它们连"开工"那一行都留不下。
        # 快速档只负责**发现**步骤；写台账仍然受 Beat 自己的 interval 节流（约每秒一行）。
        self.tick = min(0.25, self.interval)
        self.probe = probe
        self.enabled = bool(enabled)
        self.beat = None
        self.ledger = None
        self.attached = False      # 此刻是否挂着（收尾后必然 False）
        self.ever = False          # 全程有没有挂上过（收尾后仍为 True）
        self.stamps = []          # 每次真的落盘的时刻（用来算"心跳空洞"）
        self.max_hole = 0.0
        self._stop_ev = threading.Event()

    # ── 内部 ─────────────────────────────────────────────────────────────
    def _pick(self):
        """这一步 append 出来的、还 running 的 step（没有就 None，下一秒再看）。"""
        for s in reversed(self.steps[self.since:]):
            if isinstance(s, dict) and s.get("status") == "running":
                return s
        return None

    def _attach(self, st):
        led = None
        if self.out_dir:
            led = open_ledger(self.out_dir, name=(st.get("name") or self.name))
        b = Beat(Shim(self.job_id), st, unit="", total=None,
                 stage=self.name or (st.get("name") or ""), interval=self.interval,
                 ledger=led, name=(st.get("name") or self.name))
        self.beat, self.ledger = b, led
        self.attached = True
        self.ever = True
        return b

    def _detach(self, verdict=""):
        """收掉当前挂着的这一步：写 finish、关台账，把位置腾给下一步。

        P63 的壳只会挂**第一次**看到的那一步，于是 9 个步骤里只有 1 个有台账。
        真跑里最典型的是「①大纲」：它内部先后 append 了「①切分章节」「①大纲(AGNES
        生成)」「①大纲校验」……壳却从头到尾只盯着第一个。换挂之后，一行 finish
        落在哪一步、下一行 t0 落在哪一步，都是真的。
        """
        if self.beat is not None:
            try:
                self.beat.finish()
            except Exception:
                pass
        if isinstance(self.ledger, Ledger):
            try:
                if verdict:
                    self.ledger.write("note", verdict=verdict)
                self.ledger.close()
            except Exception:
                pass
        self.beat, self.ledger = None, None
        self.attached = False

    def _loop(self):
        while not self._stop_ev.wait(self.tick):
            try:
                st = self._pick()
                if st is None:
                    continue
                # 换挂：这一步已经不是"还在跑"的那一步了，就把壳挪过去。
                # 不换挂的话，壳会一直盯着自己最初的宿主，把后面所有步骤都记到它名下。
                if self.beat is not None and self.beat.step is not st:
                    self._detach()
                if self.beat is None:
                    # 构造 Beat 时就会推第一行（那是 t0，读侧靠它归零）——
                    # 所以哪怕这一步只有 0.8 秒，台账里也至少留下"它开过工"。
                    self._attach(st)
                    self.stamps.append((time.time(), st.get("name") or self.name))
                # 这里每 0.25 秒调一次，但 Beat 自己按 interval（约 1 秒）节流，
                # 真正落盘仍是每秒一行。
                if callable(self.probe):
                    try:
                        got = self.probe()
                        if isinstance(got, dict):
                            self.beat.set(stage=got.get("stage"), done=got.get("done"),
                                          total=got.get("total"), note=got.get("note"))
                        elif isinstance(got, (tuple, list)) and len(got) >= 2:
                            self.beat.set(done=got[0], total=got[1])
                    except Exception:
                        pass
                self.beat.beat()
                if self.beat.ticks and self.beat.ticks > len(self.stamps):
                    self.stamps.append((time.time(), (self.beat.step or {}).get("name") or self.name))
            except Exception:
                pass

    # ── 外部 ─────────────────────────────────────────────────────────────
    def run(self):
        if not self.enabled:
            return
        self._loop()

    def stop(self, verdict=""):
        self._stop_ev.set()
        if self.is_alive():
            try:
                self.join(timeout=max(1.0, self.interval * 2))
            except Exception:
                pass
        hold_step = self.beat.step if self.beat is not None else None
        hold_name = ((hold_step or {}).get("name") or self.name or "")
        # 心跳空洞：主链的步骤是进程内重计算，同进程里一时抢不到 GIL 时，节拍会
        # 整段消失（P63 三次真跑分别是 138.2s / 174.0s，直到收尾才抢回节拍）。
        # 这种"空"看起来和"卡住"一模一样，必须由写侧自己交代：不交代的话，读侧
        # 只能把它当成"这一段没进度"，而实际上进程可能一直在满负荷算。
        #
        # P65：空洞要记到**真正空的那一步**头上。壳会换挂（一个 Step 里连着好几个
        # 子步骤），若只把全程最大间隔挂到最后那个宿主，页面上就会出现「③ten-view-殷无极
        # 空洞 5m16s」——那段时间其实是别的步骤在空，纯属张冠李戴。
        holes = {}
        try:
            per = {}
            for item in self.stamps:
                if isinstance(item, (tuple, list)) and len(item) >= 2:
                    t, nm = float(item[0]), str(item[1] or hold_name)
                else:                      # 兼容旧格式（纯时间戳）
                    t, nm = float(item), hold_name
                per.setdefault(nm, []).append(t)
            for nm, ts in per.items():
                if len(ts) < 2:
                    continue
                gap = round(max(ts[i + 1] - ts[i] for i in range(len(ts) - 1)), 1)
                if gap > max(5.0, 5 * self.interval):
                    holes[nm] = gap
        except Exception:
            holes = {}
        self._detach(verdict=verdict)
        for nm, gap in holes.items():
            self.max_hole = max(self.max_hole, gap)
            led = open_ledger(self.out_dir, name=nm) if self.out_dir else None
            if isinstance(led, Ledger):
                try:
                    led.write("hole", gap=gap)
                finally:
                    led.close()
            for cand in reversed(self.steps[self.since:]):
                if isinstance(cand, dict) and (cand.get("name") or "") == nm:
                    try:
                        cand["beat_hole"] = max(float(cand.get("beat_hole") or 0), gap)
                    except Exception:
                        pass
                    break
        return self

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc):
        self.stop()
        return False


def step_shell(ctx, since=0, name="", probe=None, interval=1.0):
    """给一个同步长步骤挂心跳；ctx 不合格或 cfg 明确关掉时返回哑对象。

    cfg 开关是 `beat_steps`（默认**开**）：它只写台账、不判卡、不杀进程，
    代价约每秒一行，所以默认开是划算的——主链最缺的正是"这十分钟在干什么"。
    """
    try:
        cfg = getattr(ctx, "cfg", None) or {}
        raw = str(cfg.get("beat_steps", "1")).strip().lower()
        if raw in ("0", "false", "no", "off", "none"):
            return _NullShell()
        steps = getattr(ctx, "steps", None)
        if not isinstance(steps, list):
            return _NullShell()
        return StepShell(steps, out_dir=getattr(ctx, "output_path", None),
                         name=name, since=since,
                         job_id=getattr(ctx, "job_id", "") or "",
                         interval=interval, probe=probe)
    except Exception:
        return _NullShell()


class _NullShell:
    beat = None
    ledger = None
    attached = False
    ever = False

    def start(self):
        return self

    def stop(self, verdict=""):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def watch(beat, probe, **kw):
    """给 beat 挂一个探针线程；beat 为 None 时返回一个哑对象，调用方不用判空。"""
    if beat is None:
        return _NullWatch()
    try:
        return Watch(beat, probe, **kw).start()
    except Exception:
        return _NullWatch()


class _NullWatch:
    errors = 0
    last_error = ""

    def stop(self, final_probe=True):
        return None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _stall_after(gaps):
    """判卡门槛：`max(STALL_SEC, STALL_FACTOR × 进度间隔中位数)`。

    为什么自适应而不写死：T4 一帧 40ms，8 秒不动 = 200 帧没落地；T2 一句
    edge-tts 实测 18 秒（真跑里最后一次合成还更久），8 秒不动是**正常**的。
    同一把死尺子在 T2 上必然误报（P60 第二轮真跑里就报了 2 次，后来核对是
    第 5 句在合成，不是卡死）。门槛跟着这一步自己的节律走，才算两边的账都认。
    """
    gs = [float(g) for g in (gaps or ()) if isinstance(g, (int, float)) or
          (isinstance(g, str) and g.replace(".", "", 1).isdigit())]
    gs = sorted(gs)
    if not gs:
        return STALL_SEC
    mid = gs[len(gs) // 2]
    return max(STALL_SEC, round(STALL_FACTOR * mid, 1))


def _judge(b, pidle):
    """卡不卡：只有"知道总数、已经动过、还没数完、进度停了够久"才算卡。

    * `total` 为空 → None（stage-only 步骤：一个 ASR 调用本来就没有可数的进度，
      判"卡死"只会冤枉它）；
    * 已经数完（done >= total）→ False（收尾中，页面照常显示"已 N/N"）；
    * **done 还是 0** → None。这一步可能是 Chrome 冷启动、模型加载，实测第一帧前
      有 13–30 秒的空档。「还没开始」不等于「卡住了」，但 pidle 照常往上走、
      页面照常显示，人自己会看出慢。
    * 其余情况：进度停了超过**这一步自己的门槛**才算卡（见 `_stall_after`）。
    """
    if b.get("finished"):
        return False
    if b.get("total") in (None, ""):
        return None
    try:
        done, total = int(b.get("done") or 0), int(b.get("total") or 0)
    except (TypeError, ValueError):
        return None
    if done >= total:
        return False
    if done <= 0:
        return None
    return bool(pidle > _stall_after(b.get("gaps")))


def refresh(steps, now=None):
    """按"现在"重算 idle / pidle / stall / elapsed（给 API 用，原地改）。

    必须在读接口里做：心跳写入时算的 idle 永远是 0，页面要的是"距上一次动静
    过了多久"。卡死判断也只有在这里才算得对——写入端已经不再写入了。

    两把尺子分开量：
      * `idle`  = 距最后一次**心跳**（`at`）——"这个进程还活着吗"；
      * `pidle` = 距最后一次**进度真的变了**（`prem`）——"它还在往前走吗"。
    卡死只看 `pidle`：心跳每 1 秒照推、帧数一动不动时，用 idle 永远看不出来。
    """
    t = _now() if now is None else float(now)
    for st in steps or []:
        if not isinstance(st, dict):
            continue
        b = st.get(_BEAT_KEY)
        if not isinstance(b, dict):
            continue
        try:
            at = float(b.get("at") or 0)
            t0 = float(b.get("t0") or at)
            prem = float(b.get("prem") or at)
        except (TypeError, ValueError):
            continue
        if at <= 0:
            continue
        if b.get("finished") and b.get("end"):
            # 完成的步骤：时长钉在结束那一刻，不再跟着"现在"往上爬。
            try:
                end = float(b.get("end"))
            except (TypeError, ValueError):
                end = at
            b["elapsed"] = round(max(0.0, end - t0), 1)
        else:
            b["elapsed"] = round(max(0.0, t - t0), 1)
        b["idle"] = round(max(0.0, t - at), 1)
        b["pidle"] = round(max(0.0, t - prem), 1)
        b["pct"] = _ratio(b.get("done"), b.get("total"))
        b["stall_after"] = _stall_after(b.get("gaps"))
        b["stall"] = _judge(b, b["pidle"])
        if b.get("aborted"):
            # 被闸门杀掉的步骤：`finished` 为真，`_judge` 会返回 False，但页面要
            # 一直标红并说清原因——它不是"正常完成"。
            b["stall"] = True
    return steps


def summary(step, now=None):
    """单步心跳 → 一句人话（页脚/日志/文档里都能直接用）。"""
    b = (step or {}).get(_BEAT_KEY) if isinstance(step, dict) else None
    if not isinstance(b, dict):
        return ""
    b = dict(b)
    if b.get("at"):
        t = _now() if now is None else float(now)
        at = float(b.get("at") or 0)
        prem = float(b.get("prem") or at)
        end = float(b.get("end") or at) if b.get("finished") else t
        b["elapsed"] = round(max(0.0, end - float(b.get("t0") or 0)), 1)
        b["idle"] = round(max(0.0, t - at), 1)
        b["pidle"] = round(max(0.0, t - prem), 1)
        b["stall_after"] = _stall_after(b.get("gaps"))
        b["stall"] = _judge(b, b["pidle"])
    bits = []
    if b.get("stage"):
        bits.append(str(b["stage"]))
    if b.get("pct") is not None:
        bits.append("%s/%s %s（%d%%）" % (b.get("done"), b.get("total"),
                                          b.get("unit") or "", b["pct"]))
    elif b.get("done"):
        bits.append("%s %s" % (b.get("done"), b.get("unit") or ""))
    bits.append("已 %.1fs" % (b.get("elapsed") or 0))
    if b.get("aborted"):
        bits.append("已中止：%s" % (b.get("abort_reason") or "判卡"))
    elif b.get("stall"):
        bits.append("进度停了 %.1fs（门槛 %ss）" % (b.get("pidle") or 0,
                                              b.get("stall_after")))
    elif b.get("total") not in (None, ""):
        bits.append("%.1fs 前推进过" % (b.get("pidle") or 0))
    else:
        bits.append("%.1fs 前有动静" % (b.get("idle") or 0))
    return " · ".join(x for x in bits if x)



