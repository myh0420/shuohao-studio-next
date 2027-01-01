#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""lane=talk：图形口播支路的 6 个 Step。

设计原则（docs/三条支路方案_v1.md §4）：
  * 音频是主轴：T3 只按 voice.json 的句子边界排画面，从不发明时长；
  * 每步都"可跳过"：产物比上游新就 skip，续跑不会重烧；
  * 每步都"可取消"：子进程一律走 ctx.run（Popen 挂句柄，取消即杀进程树）；
  * 零 AI 视频调用：整条支路只有 TTS（可降级）+ Pillow + ffmpeg。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import talk_core
import check_talk
import publish                       # P57：产物发布契约（临时文件 → 校验 → 原子换名）
from pipeline import Step
from job_runtime import _PipelineCancelled

from lanes import snapshot as _snap
from lanes import media_bridge as _mb   # P36：P30 原语层接线（失败自动退回旧实现）
from lanes import heartbeat as _hb      # P60：阶段心跳（"第几帧/多久没动"，失败静默）

SCRIPTS_DIR = Path(__file__).resolve().parent.parent.parent / "scripts"


def voice_status(engine=None, voice=None):
    """edge-tts 到底能不能出声（提交前检查用，P27）。返回 (ok, 说明)。

    为什么不自己 try-import：`scripts/voice_track.py::_ensure_edge_tts` 里有一段
    "补用户级 site-packages 再试一次"的兼容逻辑（`PYTHONNOUSERSITE=1` 的控制台里
    会漏掉用户级包）。判据必须和真跑同源，否则会出现"检查说没事、跑起来静音"。
    """
    eng = str(engine or "").strip().lower()
    if eng in ("edge", "edge_tts"):
        eng = "edge-tts"          # 白名单里的别名也会走到这里
    if eng != "edge-tts":
        return True, "engine=%s（不需要 edge-tts）" % (eng or "auto")
    try:
        import voice_track
    except Exception as e:                       # scripts 不在 sys.path 时不该拦提交
        return True, "voice_track 不可导入（%s），跳过检查" % e
    try:
        mod = voice_track._ensure_edge_tts()
    except Exception as e:
        return False, ("edge-tts 不可用（%s）—— 装上它（python -m pip install edge-tts），"
                       "或把语音引擎切到 stub（会没有声音）" % e)
    # 包在，但音色名不认，照样是“每句 Invalid voice → 静音出片”（P27 实测那个坑）
    if voice is not None and str(voice).strip():
        vok, vid = voice_track.voice_ok(voice)
        if not vok:
            # P120：说清"你填的是什么、该长什么样"，别只说"不是 voice id"。
            # 现场那条 `zh-CN-liaoning-XiaobeiNeural` 其实是**下拉里给的真 id**，
            # 错的是判据不是人——所以文案要先举地域段这种写法。
            why = ""
            try:
                why = voice_track.voice_why(voice)
            except Exception:
                why = ""
            return False, (why or ("音色 %r 不是 edge-tts 的 voice id（形如 "
                                   "zh-CN-YunjianNeural，或带地域的 "
                                   "zh-CN-liaoning-XiaobeiNeural）；用下拉里的音色，或直接填 id"
                                   % str(voice)))
    ver = getattr(mod, "__version__", "") or ""
    return True, "edge_tts %s" % (ver or "已安装")

# Chrome 实例池：进程内信号量（任务都跑在同一个 webapp 进程的线程里）。
# html 通道每条任务起一个 headless Chrome 逐帧截图，开多了只会互相抢 CPU；
# 池大小取 chrome_pool（默认 2），改池大小时按值重建——不同大小的信号量不能混用。
_CHROME_SEM = None
_CHROME_SEM_N = None
_CHROME_SEM_LOCK = threading.Lock()


def _chrome_sem(pool):
    global _CHROME_SEM, _CHROME_SEM_N
    try:
        n = int(pool or 0)
    except (TypeError, ValueError):
        n = 0
    if n <= 0:
        return None            # 0 = 不限
    with _CHROME_SEM_LOCK:
        if _CHROME_SEM is None or _CHROME_SEM_N != n:
            _CHROME_SEM = threading.Semaphore(n)
            _CHROME_SEM_N = n
        return _CHROME_SEM


# 片段编码名额：T5 的 13 个镜头片段彼此独立，顺序编时 6 核只用到 1 个多线程 x264。
# 实测 13 镜（ultrafast/c18+still）顺序 25.4s → 2 路 16.7s → 3 路 15.4s → 4 路 16.1s，
# 3 路是甜点。和 Chrome 池同一个思路：**进程内共享**一个信号量，两条口播并行时
# 共用这 3 个名额，而不是各自开 3 路把机器塞满（会跟支路并发抢核，反而变慢）。
_CLIP_SEM = None
_CLIP_SEM_N = None
_CLIP_SEM_LOCK = threading.Lock()


def _clip_sem(pool):
    global _CLIP_SEM, _CLIP_SEM_N
    try:
        n = int(pool or 0)
    except (TypeError, ValueError):
        n = 0
    if n <= 0:
        return None            # 0 = 不限
    with _CLIP_SEM_LOCK:
        if _CLIP_SEM is None or _CLIP_SEM_N != n:
            _CLIP_SEM = threading.Semaphore(n)
            _CLIP_SEM_N = n
        return _CLIP_SEM


# ── 小工具 ────────────────────────────────────────────────────────────────
def _cfg(ctx, key, default=None):
    # getattr：单测里的假 ctx 只实现"这一支真正用到的那几样"，没有 cfg 很正常
    v = (getattr(ctx, "cfg", None) or {}).get(key)
    return default if v in (None, "") else v


def _json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _hud_bar_h(ctx, height=None):
    """P55：进度条高度（px）。0/自动 = 按帧高 0.0035 算（1080→4、1920→7）。

    为什么不再一刀切 4px：4px 在 1080 高里占 0.37%，在 1920 高里只占 0.21%——手机上
    平台二次编码最容易抹掉的就是这种一像素级细线。比例取 0.0035，横屏 1080 正好还是
    4px（老片口径不变），竖屏 1920 变成 7px。想回到"一律 4px"就设 `talk_bar_h=4`。
    """
    try:
        bh = int(_cfg(ctx, "talk_bar_h", 0) or 0)
    except (TypeError, ValueError):
        bh = 0
    if bh > 0:
        return bh
    h = height
    if h is None:
        h = 1920 if str(_cfg(ctx, "aspect_ratio", "16:9")) == "9:16" else 1080
    try:
        import hud_overlay as _hud
        return int(_hud.bar_height(int(h)))
    except Exception:
        return 4


def _hud_cfg(ctx):
    """P54：底部进度条归谁画 + 连续复制上限，这两个开关必须一起判。

    * `talk_hud_bar`：1 = 画布画（老行为）/ 0 = 交给 T5 的 ffmpeg 画（默认）。
    * `talk_max_copy`：连续复制上限（帧）。-1 = 不限（默认），0 = 按 0.2s×fps 自动，
      给正数就是写死的帧数。

    互锁：只要进度条还在画布里，就**不能**放开不限长——那条 4px 线每帧都在动，而
    32×18 的灰度指纹看不见它，P52 实测因此把进度条冻住过 121 帧（4.0s，末端一次性跳）。
    所以画布画条时把 -1 强行压回 0.2s 上限，并留一句 warning，别让配置组合悄悄毁画面。

    P55：多返回一个条高（`talk_bar_h`，0 = 按帧高自动）。画布和 T5 必须用同一个数，
    否则"画布画的条"与"合成叠的条"一厚一薄，T6 量出来的跳变会当成画面噪声。

    返回 (hud_bar: bool, max_copy: int, bar_h: int, note: str)。
    """
    hb = str(_cfg(ctx, "talk_hud_bar", 0)) not in ("0", "False", "false", "")
    raw = _cfg(ctx, "talk_max_copy", -1)
    try:
        mc = int(raw)
    except (TypeError, ValueError):
        mc = -1
    note = ""
    if hb and mc < 0:
        mc = 0
        note = "画布里画进度条时不能放开不限长复用（会冻住），已按 0.2s 上限处理"
    return hb, mc, _hud_bar_h(ctx), note


def _beat_note_files(dir_path, patterns, total=None, stage="", since=None):
    """给 `ctx.run(beat=...)` 用的探针：数目录里落了多少个文件当进度（P60）。

    为什么不解析子进程 stdout：node 那侧逐帧打印的是 `  帧 12/464`（无方括号，
    现有 `[12/464]` 正则抓不到），改子进程格式又要连带改它的单测；而"帧文件写在盘上"
    是既成事实，父进程从另一条线程数得清清楚楚，也不受 stdout 缓冲影响。

    `since` 必须传（一般是"提交这一刻"）：目录里可能还躺着上一轮的帧，不排除掉就会
    先显示 100%（实际一帧没渲）、再随着子进程清旧帧一路倒退。
    """
    def _probe():
        return {"done": _hb.count_files(dir_path, patterns, since=since),
                "total": total, "stage": stage or None}
    return _probe


def _begin(ctx, name):
    st = {"name": name, "status": "running",
          "started_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    ctx.steps.append(st)
    ctx.notify()
    return st


# P61：直接 attach 的步骤（T3.5/T6，不走 ctx.run）要有人收尾。
# 不记句柄的后果是实测出来的：保活线程在步骤结束后还在每秒写台账，T3.5 明明 10 秒
# 就跑完，台账里却有 49 行、跨度 52 秒——比"没有台账"更坏，因为它看起来像真的。
_BEATS = {}


def _attach(ctx, st, **kw):
    """attach 的心跳必须能被 `_beat_done` 找到并收尾，所以句柄记在这里。"""
    b = _hb.attach(ctx, st, **kw)
    if b is not None:
        _BEATS[id(st)] = b
    return b


def _beat_done(st):
    """这一步结束了：心跳按"已完成"收尾（不再算停滞）。重复调用无害。

    `end` 必须钉住时间：读接口每次都用"现在"重算 elapsed，不钉的话一条 5 分钟前
    完成的步骤会显示"已 620.4s"（P60 第二轮在 T3.5 上实测到 182s→还在涨）。
    """

    b = st.get("beat") if isinstance(st, dict) else None
    if isinstance(b, dict):
        b["finished"] = True
        b["stall"] = False
        # 用"现在"，不是 b["at"]：stage-only 的步骤（T3.5/T6）中途没有探针，
        # at 还停在起步那一刻，拿它当结束时间会算出"已 0s"（真实 12 秒）。
        b["end"] = time.time()
    beat = _BEATS.pop(id(st), None)
    if beat is not None:
        try:
            beat.finish()      # 停保活线程 + 台账写 finish + 关台账
        except Exception:
            pass


def _end(ctx, st, status="ok", stdout="", stderr=""):
    _beat_done(st)
    st["status"] = status
    st["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    if stdout:
        st["stdout"] = str(stdout)[:2000]
    if stderr:
        st["stderr"] = str(stderr)[:2000]
        if status in ("warn", "fail"):
            ctx.warnings.append("%s: %s" % (st["name"], str(stderr)[:160]))
    _snap_flush(ctx)          # 每步跑完记一笔"这次跑出来的数"（失败不影响出片）
    ctx.notify()


_STEP_KEYS = ("t1", "t2", "t3", "t35", "t4", "t5", "t6")


def _force_step(ctx):
    """「只重跑这一步」（talk_force_step）——P24。

    为什么在 P19 的"整条重算"之外还要这一档：预测说出"这 5 步会沿用"之后，
    人真正想做的往往只有一件——"图板那张缺了，我要它重渲，别的别动"。
    整条 force 会把口播稿、语音轨一起重做（多花十几秒，还换了一版语音），太贵。

    这一档只让**这一步**的 skip 判据失效；下游照常按"产物比上游新就沿用"自动跟着重算
    （上游产物必然变新），所以不需要再单独点名下游。
    """
    v = (getattr(ctx, "cfg", None) or {}).get("talk_force_step")
    k = str(v or "").strip().lower()
    return k if k in _STEP_KEYS else ""


def _force(ctx, key=None):
    """「忽略已有产物重算」（talk_force）——P19；P24 起可按步骤（key='t4'）单独放行。

    talk 的每一步（T1 稿 / T2 语音 / T3 编排 / T4 图板 / T5 成片与逐镜片段）
    都靠"产物比上游新就沿用"来省时间。同一个目录只改语速、音色、动效再交一次，
    于是整条链全 skip、2 秒"完成"、数一个没变——分不清是"参数没影响"还是"根本没重算"。
    勾了 force 就让这些判据一律失效，照常跑一遍、覆盖写，不需要人先去删文件。
    兼容 True / "1" / "true" / "yes" 几种写法（前端传布尔，配置文件可能传字符串）。
    """
    v = (getattr(ctx, "cfg", None) or {}).get("talk_force")
    if isinstance(v, bool):
        on = v
    else:
        on = str(v).strip().lower() in ("1", "true", "yes", "on")
    if on:
        return True
    return bool(key) and _force_step(ctx) == key


def _skip(ctx, name, why):
    ctx.steps.append({"name": name, "status": "skip", "stderr": why,
                      "finished_at": time.strftime("%Y-%m-%d %H:%M:%S")})
    _snap_flush(ctx)          # 跳过也是一次"结论"，写进快照才看得出哪步沿用了
    ctx.notify()


def _t2_dead(ctx):
    """T2 是不是"一句都没出声"（P29）。

    P28 之前这只是一条 warn，流程继续把 186 帧渲完、把 6 秒静音片烧出来，
    90 秒里有 80 秒花在一条已知没声音的成片上。这里给后面每一步一个统一闸门：
    看了 T2 的结论再说要不要动手。
    """
    for st in reversed(list(getattr(ctx, "steps", None) or [])):
        if str(st.get("name") or "").startswith("T2"):
            return st.get("status") == "fail"
    return False


def _fresh(target, deps=(), json_ok=False):
    """target 比所有 deps 都新、且**内容能读**才算"已完成"。deps 缺失时返回 False。

    P57：以前只看 mtime + 非空。写端是 `write_text`（先截断再流式写），进程被打断时
    盘上留下的半截文件"又新又非空"，续跑就把它当成品——P54 之前 T5 被停过一次，
    `final/` 里两条没有 moov 的片段正是这么混进来的。所以：
      * 目标是 JSON 时（json_ok=True）必须能解析，半截 JSON 一律不算完成；
      * 目标是非 JSON 时仍然只判存在+非空，长度/时长的判定交给各自的 `_clip_ok` / `_probe`。
    """
    t = Path(target)
    if not t.exists() or t.stat().st_size <= 0:
        return False
    if json_ok and publish.read_json(t) is None:
        return False
    tm = t.stat().st_mtime
    for d in deps:
        p = Path(d)
        if not p.exists():
            return False
        if p.stat().st_mtime > tm:
            return False
    return True


# ── 「文件在」≠「文件能用」────────────────────────────────────────────────
# 续跑的跳过判断如果只看 mtime + 非空，就会把上次中断留下的半截视频当成品。
# 2026-12-21 实测：T5 跑到一半被停，留下 002.mp4 / 003.mp4 两条没有 moov 的
# 半截片段；续跑时它们"比图板新"，被直接沿用，concat 时 ffmpeg 只打一行
# "moov atom not found" 就跳过这两镜、**仍然 exit 0** —— 结果是 19.3s 的成片
# 里只有 3.4s 有画面（视频包只到 3.43s），而 T5 / T6 / 交付自检全报 ok。
# 所以这里统一用 ffprobe 数视频包：读不出来 = 截断，帧数不够 = 半截。
_FFPROBE_EXE = None


def _ffprobe_exe():
    """P169：走共享的 which 缓存。

    P166 量过：`shutil.which` 在 Windows 上要把 PATH 每个目录 × 每个 PATHEXT 都 exists
    一遍，项目又在机械盘，**首调 915 毫秒**。P166 只把这条缓存铺到了 media/base 与
    reverse.py，talk 这里漏了——于是进程起来后第一次点「预测」，光找 ffprobe 就 0.9 秒。
    """
    global _FFPROBE_EXE
    if _FFPROBE_EXE is None:
        try:
            from media.base import which_cached as _which_cached
            _FFPROBE_EXE = _which_cached("ffprobe") or ""
        except Exception:                    # noqa: BLE001  拿不到就退回原生
            _FFPROBE_EXE = shutil.which("ffprobe") or ""
    return _FFPROBE_EXE or None


# P166：验片结果按 (路径, 字节数, mtime_ns) 记在进程里。
#
# 为什么：一次 ffprobe 要 1.6 秒（`-count_packets` 得把 19 秒 1080p 的包索引走一遍，
# 项目还在机械盘）。而"这条成片能不能沿用"这件事，详情页要问一次、预测要问一次、
# 提交前体检又要问一次，点开一条记录就要起 3 个 ffprobe 子进程 ≈ 4.9 秒。
# 键里带 size+mtime：文件一改键就变，不存在"拿旧结论判新文件"。
# 量不出来（None）也照缓存 —— 缺 ffprobe 这件事不会在一分钟内变。
_PROBE_CACHE: dict = {}
_PROBE_LOCK = threading.Lock()
_PROBE_CACHE_CAP = 400


def _probe_video_cached(key, fn):
    """注意：`_probe_video` 是热路径，缓存放在它外面，判据一个字节都不改。"""
    if key is not None:
        hit = _PROBE_CACHE.get(key)
        if hit is not None:
            return dict(hit[1]) if isinstance(hit[1], dict) else hit[1]
    res = fn()
    if key is not None:
        with _PROBE_LOCK:
            if len(_PROBE_CACHE) >= _PROBE_CACHE_CAP:
                _PROBE_CACHE.clear()
            _PROBE_CACHE[key] = (time.time(), res)
    return res


# ── P169：验片结论落盘 ────────────────────────────────────────────────────
# 进程内那份（`_PROBE_CACHE`）只管"这次运行"。可"重启之后再打开同一条记录"是
# 最常见的情形：服务一起来第一次点「沿用几步」，还是要现场起 ffprobe（890ms）
# 加黑帧检测（3.2 秒，19 秒 1080p 在机械盘上解码一遍）。
#
# 结论本身是"这份文件 + 这个期望时长"的属性，只要文件没动，重启也不该重算。
# 键里必须带 ffprobe 路径与证人是否可用（P166 的教训：缺工具时量出来的 None 不能
# 拿去判"文件在就算"）。
_FINAL_CACHE_DIR = None
_FINAL_CACHE_VER = 1
_FINAL_CACHE_CAP = 2000


def _final_cache_dir():
    """放项目内的 .cache 下，不写进 out 产物目录（那目录会被质检和用户翻）。

    P169：路径直接由本文件位置推（webapp/lanes/talk.py → 上两级是项目根），
    不再 import media.base 去借它的位置 —— 那会让 media 的接线点变成两处。
    """
    global _FINAL_CACHE_DIR
    if _FINAL_CACHE_DIR is None:
        root = Path(__file__).resolve().parents[2]
        _FINAL_CACHE_DIR = root / "webapp" / ".cache" / "final-ok"
    return _FINAL_CACHE_DIR


def _witness_ok():
    """证人（mediacheck）现在能不能跑 —— 它能不能跑会改变结论，必须进键。

    P169：这里**只复用模块级那个 `_mb`**（talk.py 是 media_bridge 的唯一接线点，
    单测按这句断言守着）；再 import 一次就成两处了。
    """
    try:
        ok, _ = _mb.available()
        return "1" if ok else "0"
    except Exception:                    # noqa: BLE001
        return "?"


# 验片账的"环境那半"（P171）：ffprobe 路径 + 证人可用性。这一段首调实测
# **1500 ms**（`which` 在 Windows 上要把 PATH 每个目录 × 每个 PATHEXT 都 exists 一遍，
# 项目又在机械盘）。`_ffprobe_exe()` 自己已经有进程级缓存，所以算键本身不贵——
# 贵的是"进程起来后谁第一个来问"。这里只提供一次**提前付**的入口，由启动预热调用；
# 键本身仍照直算，不做额外 memo（否则工具装/卸在进程内会看不见，判据就带了旧环境）。
def key_env():
    """把首调那 1500 ms 付掉，返回 (ffprobe 路径, 证人可用性)。预热用。"""
    return (_ffprobe_exe() or "", _witness_ok())


def _final_cache_key(path, total):
    try:
        st = Path(path).stat()
        return "%s|%d|%d|%.3f|%s|%s" % (Path(path).as_posix(), st.st_size, st.st_mtime_ns,
                                        round(float(total or 0), 3),
                                        _ffprobe_exe() or "", _witness_ok())
    except OSError:
        return None


def _final_cache_read(key):
    if not key:
        return None
    try:
        import hashlib
        f = _final_cache_dir() / (hashlib.sha1(key.encode("utf-8")).hexdigest()[:20] + ".json")
        if not f.is_file():
            return None
        doc = json.loads(f.read_text(encoding="utf-8"))
        if int(doc.get("ver") or 0) != _FINAL_CACHE_VER or doc.get("key") != key:
            return None                       # 版本或身份不符，当作没缓存
        ok = doc.get("ok")
        if ok is True or ok is False or ok is None:
            return (ok, str(doc.get("note") or ""))
        return None
    except Exception:                        # noqa: BLE001  缓存坏掉只当没缓存
        return None


def _final_cache_write(key, res):
    if not key:
        return
    try:
        import hashlib
        d = _final_cache_dir()
        d.mkdir(parents=True, exist_ok=True)
        h = hashlib.sha1(key.encode("utf-8")).hexdigest()[:20]
        f = d / (h + ".json")
        doc = {"ver": _FINAL_CACHE_VER, "key": key, "ok": res[0], "note": res[1],
               "at": time.strftime("%Y-%m-%d %H:%M:%S")}
        # P57 的契约：产物一律走 publish 的原子写，不许裸 write_text
        publish.atomic_write_json(f, doc)
        # 上限：文件太多就按 mtime 从旧到新清（机械盘上目录项多也会慢）
        try:
            fs = sorted(d.glob("*.json"), key=lambda p: p.stat().st_mtime)
            for old in fs[:max(0, len(fs) - _FINAL_CACHE_CAP)]:
                old.unlink()
        except Exception:                    # noqa: BLE001
            pass
    except Exception:                        # noqa: BLE001
        pass


def clear_final_cache():
    """给单测用：清空验片结论的盘上缓存。"""
    try:
        for f in _final_cache_dir().glob("*.json"):
            f.unlink()
    except Exception:                        # noqa: BLE001
        pass


def _stat_key(path):
    """验片缓存的键：文件身份 + **量片工具还在不在**。

    带 `_ffprobe_exe()` 不是多余：缓存里存的是"有 ffprobe 时量出来的结论"，
    装工具/丢工具之后这个结论就不成立了（缺 ffprobe 必须回 None，让调用方退回
    "文件在就算"，而不是拿旧的包数去判）。单测 `selftest_talk_resume.py` 里那两条
    "伪装成没装 ffprobe"的用例，靠的就是这一位把缓存顶开。
    """
    try:
        st = Path(path).stat()
        return (str(path), st.st_size, st.st_mtime_ns, _ffprobe_exe() or "")
    except OSError:
        return None


def _probe_video(path):
    """量一条视频（结果带缓存，判据与三态语义不变），返回 {"packets", "dur", "sec"}。"""
    return _probe_video_cached(_stat_key(path), lambda: _probe_video_uncached(path))


def _probe_video_uncached(path):
    """量一条视频，返回 {"packets", "dur", "sec"}。

    三种"量不出来"必须分开，否则会把坏文件当好的：
      * 没装 ffprobe          → 返回 None（调用方退回"文件在就算"）
      * 文件读不出来（无 moov / 无视频流）→ 返回 {"broken": True}（调用方判坏）
      * 正常                  → 返回真实包数
    第一版把"读不出来"也当成 None，结果续跑照样沿用了那两条截断片段，
    成片依旧只有 3.4s 画面（2026-12-21 实测，等于没修）。
    """
    exe = _ffprobe_exe()
    p = str(path)
    if not exe:
        return None
    # P36：先走原语层（scripts/media/probe），三态语义与下面这段逐条对齐；
    # 原语不可用/没装 ffprobe 时返回 None，原样落到旧实现，不改变任何判据。
    _via = _mb.probe_clip(p)
    if _via is not None:
        return _via
    if not Path(p).is_file():
        return {"packets": 0, "dur": 0.0, "sec": 0.0, "broken": True}
    try:
        r = subprocess.run(
            [exe, "-v", "error", "-select_streams", "v:0", "-count_packets",
             "-show_entries", "stream=nb_read_packets",
             "-show_entries", "format=duration", "-of", "json", p],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=60)
    except Exception:
        return {"packets": 0, "dur": 0.0, "sec": 0.0, "broken": True}
    if r.returncode != 0:
        return {"packets": 0, "dur": 0.0, "sec": 0.0, "broken": True}
    try:
        d = json.loads(r.stdout or "{}")
        st = (d.get("streams") or [None])[0]
        if not st:
            return {"packets": 0, "dur": 0.0, "sec": 0.0, "broken": True}
        n = int(st.get("nb_read_packets") or 0)
        dur = float((d.get("format") or {}).get("duration") or 0)
    except Exception:
        return {"packets": 0, "dur": 0.0, "sec": 0.0, "broken": True}
    if n <= 0:
        return {"packets": 0, "dur": 0.0, "sec": 0.0, "broken": True}
    return {"packets": n, "dur": dur, "sec": n / 30.0}


def _clip_ok(path, want_dur):
    """中间片段能不能用：能读出视频流、且帧数够（留 10% 余量）。

    量不出来（没装 ffprobe）时退回"文件在就算"：宁可放过一条可疑片段，
    也不要在缺 ffprobe 的机器上把每次续跑都变成全量重编。
    """
    p = Path(path)
    if not p.is_file() or p.stat().st_size <= 0:
        return False
    info = _probe_video(p)
    if info is None:
        return True
    if info.get("broken"):
        return False
    return info["packets"] >= max(2, int(round(float(want_dur or 0) * 30 * 0.9)))


def final_verdict_cached(path, total):
    """只查账、不测量（P171）。

    明细页那一行「照上次再跑一次会怎样」要先知道"成片验过没有"。以前是直接调
    `_final_ok` —— 账上没有就现起 ffprobe + 黑帧检测，**3.5 秒**卡在用户点开
    一条没点过的片的时候。现在调用方先问这一句：
    - 有结论 → 拿结论算预测（毫秒级）；
    - 没结论（None）→ 先回"正在后台验"，把测量挪到后台，结果照旧落盘。
    语义与 `_final_ok` 完全一致，只是不触发测量。
    """
    return _final_cache_read(_final_cache_key(path, total))


def _final_ok(path, total):
    """成片能不能交付：返回 (ok, 说明)。ok 为 None 表示量不了（无 ffprobe）。

    P166：整个结论按 (路径, 字节数, mtime_ns, 期望时长) 缓存 —— 一次调用里含
    `_probe_video` 与 `_mb.cross_check` 两个子进程（各 1.6 秒级），而同一份成片
    在一次浏览里会被问两遍（详情 + 预测）。判据本身没动，只是同一状态不重复量。
    P169：除了进程内那份，结论还落一份到盘上（`webapp/.cache/final-ok`）。
    理由很实：重启服务之后第一次点「沿用几步」仍要现起 ffprobe（890ms）+ 黑帧
    检测（3.2 秒），而这时候文件根本没变过。键含 ffprobe 路径与证人可用性，
    工具来回装也不会拿旧结论判新情况。
    """
    key = _stat_key(path)
    if key is not None:
        key = key + (round(float(total or 0), 3),)
    _dkey = _final_cache_key(path, total)
    _hit = _final_cache_read(_dkey)
    if _hit is not None:
        return _hit
    res = _probe_video_cached(key, lambda: _final_ok_uncached(path, total))
    _final_cache_write(_dkey, res)
    return res


def _final_ok_uncached(path, total):
    p = Path(path)
    if not p.is_file() or p.stat().st_size <= 0:
        return False, "没有成片文件"
    info = _probe_video(p)
    if info is None:
        return None, "读不出时长（ffprobe 不可用）"
    if info.get("broken"):
        return False, "文件读不出来（没有 moov，多半是写到一半被中断）"
    want = float(total or 0)
    if want > 0 and info["sec"] < want - 0.5:
        return False, ("画面只到 %.1fs（应为 %.1fs），中间片段被截断或 concat 丢片"
                       % (info["sec"], want))
    # P36：第二名证人。不动上面这套判据，只在原语层给出**硬失败**时改判
    # （黑帧过半 / 没视频流 / 时长差 >1s）。证人缺席（None）就当没说过话。
    _verdict, _why = _mb.cross_check(p, want_dur=want or None)
    if _verdict == "bad":
        return False, "第二名证人不同意：%s" % _why
    if _verdict == "warn" and _why:
        return True, "%.1fs / %d 帧（证人：%s）" % (info["sec"], info["packets"], _why[:120])
    return True, "%.1fs / %d 帧" % (info["sec"], info["packets"])


# ── T1 口播稿 ─────────────────────────────────────────────────────────────
def _t1_narration(ctx):
    name = "T1 口播稿"
    out = ctx.output_path / "narration.json"
    if ctx.resume and not _force(ctx, "t1") and _fresh(out, [ctx.output_path / "input.txt"],
                                                       json_ok=True):
        _skip(ctx, name, "narration.json 比 input.txt 新，沿用不重写")
        return

    st = _begin(ctx, name)
    text = ctx.text or ""
    if not text.strip() and (ctx.output_path / "input.txt").exists():
        text = (ctx.output_path / "input.txt").read_text(encoding="utf-8")
    sents = talk_core.split_sentences(text)
    if not sents:
        _end(ctx, st, "fail", stderr="口播稿为空：input.txt 没有可用句子")
        ctx.errors.append("T1 口播稿: 口播稿为空")
        return

    # 提案（P31）：这次确认过的预估落成 proposal.json，详情页才有东西可对。
    # 写失败/稿不一致都只记 warning，绝不因此不跑——提案是台账，不是闸门。
    try:
        from lanes import proposal as _pz
        _pz.record(ctx)
    except Exception as _pe:
        ctx.warnings.append("T1 口播稿: 提案没落盘（%s），任务照跑" % _pe)

    rows = []
    for i, s in enumerate(sents, start=1):
        rows.append({"i": i, "text": s,
                     "chars": talk_core._plain_len(s),
                     "type": talk_core.classify_prop(s, i - 1)})
    doc = {"version": talk_core.VERSION,
           "title": _guess_title(rows),
           "sentences": rows,
           "chars": sum(r["chars"] for r in rows)}
    # P57：原子写（这是 T1 的产物，续跑按它判"已完成"；半截 JSON 会让后续全部读空）
    publish.atomic_write_json(out, doc)
    _end(ctx, st, "ok", stdout="%d 句 / %d 字" % (len(rows), doc["chars"]))


def _guess_title(rows):
    if not rows:
        return ""
    t = rows[0]["text"]
    return t[:24] + ("…" if len(t) > 24 else "")


# ── T2 语音轨 ─────────────────────────────────────────────────────────────
def baseline_file(ctx):
    """节奏画像从哪来：模板（tpl:<id>）> cfg.talk_baseline 路径 > 本 run 目录。

    返回 Path 或 None。路径写成相对路径时按项目根解析（和 reverse 的 reverse_src 一致）。
    """
    raw = str(_cfg(ctx, "talk_baseline", "") or "").strip().strip('"')
    if raw:
        try:
            from lanes import baselines as _bl
            tpl = _bl.resolve(raw)
        except Exception:
            tpl = None
        if tpl:
            return tpl
        p = Path(raw).expanduser()
        if not p.is_absolute():
            p = SCRIPTS_DIR.parent / p
        if p.is_file():
            return p
        # 指到拆片任务的产出目录时，自动补文件名
        if p.is_dir() and (p / "pace_baseline.json").is_file():
            return p / "pace_baseline.json"
    p = ctx.output_path / "pace_baseline.json"
    return p if p.is_file() else None


def _voice_reusable(out, engine):
    """上次的 voice.json 还值不值得沿用（P28）。

    两个"看着新、其实是废的"状态要挡住，否则续跑会把静音片当成品继续往下做：
      * 上次整条轨一句都没出声（全部等长静音）—— 成片没声音；
      * 这次要 edge-tts，上次却是 stub 降级出来的估算轨。
    用户自己就选了 stub 的情况不算（那是他要的"先看节奏"）。
    """
    try:
        v = _json(out)
    except Exception:
        return True                    # 读不出来就当能沿用，交给 _fresh/mtime 判
    if str(engine) != "edge-tts":
        return True
    sents = v.get("sentences") or []
    n = len(sents)
    silent = int(v.get("silent_count") or 0)
    if n and silent >= n:
        return False
    if str(v.get("engine") or "") != "edge-tts":
        return False
    return True


def _t2_voice(ctx):
    name = "T2 语音轨"
    out = ctx.output_path / "voice.json"
    engine = str(_cfg(ctx, "talk_engine", "stub"))
    if ctx.resume and not _force(ctx, "t2") and _fresh(out, [ctx.output_path / "narration.json"]):
        if _voice_reusable(out, engine):
            _skip(ctx, name, "voice.json 比 narration.json 新，沿用不重合成")
            return
        # 不沿用要说出来：否则用户只会看到"这次怎么又跑了 T2"
        ctx.warnings.append("T2 语音轨: 上次那份 voice.json 是静音轨（engine=stub 或整条全静音），"
                            "这次不沿用，重合成")
    rate = str(_cfg(ctx, "talk_rate", "+18%") or "+18%")
    base_f = baseline_file(ctx)
    params = talk_core.pace_from_baseline(_json(base_f), default_cps=5.6) if base_f else {}
    # 语速：表单选「跟随基线」时用 reverse 量到的 rate；基线没有字幕就退回 +18%
    if rate.lower() in ("auto", "baseline", "follow"):
        rate = params.get("rate") or "+18%"
        ctx.notify()
    args = [sys.executable, str(SCRIPTS_DIR / "voice_track.py"),
            "--narration", str(ctx.output_path / "narration.json"),
            "--out", str(out),
            "--audio-dir", str(ctx.output_path / "voice"),
            "--engine", engine,
            "--voice", str(_cfg(ctx, "talk_voice", "zh-CN-YunxiNeural")),
            "--rate", rate,
            "--cps", str(_cfg(ctx, "talk_cps", 5.6)),
            "--gap", str(_cfg(ctx, "talk_gap", 0.18))]
    # P60：这一步按句合成，盘上每落一个 s0001.mp3 就是一句。句数从稿子里数，
    # 数不到就不给分母（宁可不报百分比，也不拿"猜的 186"当分母）。
    try:
        _n_sent = len((_json(ctx.output_path / "narration.json") or {}).get("sentences") or [])
    except Exception:
        _n_sent = 0
    r = ctx.run(name, args, timeout=1800, beat={
        "stage": "逐句合成", "unit": "句", "total": (_n_sent or None),
        "probe": _beat_note_files(ctx.output_path / "voice", ["s*.mp3"],
                                  _n_sent or None, "逐句合成",
                                  since=time.time()),
    })
    if r is None:
        return
    # 实测 cps 入库（P31）：下次提案就有"真跑量到的"字/秒可用，不必再拍 5.6。
    # 只记真 TTS（stub 的时长是算出来的，记进去等于自己给自己背书）。
    try:
        from lanes import proposal as _pz
        _pz.record_cps(ctx.output_path, engine)
    except Exception:
        pass
    # 把引擎降级这件事显式告诉用户，别让"没声音"变成黑盒
    try:
        v = _json(out)
        if engine == "edge-tts" and v.get("engine") != "edge-tts":
            ctx.warnings.append("T2 语音轨: edge-tts 不可用，已降级为 %s（无真人声，仅时间轴）"
                                % v.get("engine"))
        # 语速用没用到基线，写在步骤行上（否则"改了基线没变化"无从判断）
        src = "基线" if (params and rate == params.get("rate")) else "表单"
        ctx.steps[-1]["stdout"] = "%s · %s" % (rate, src)
        # 有句子没合成出来（已用等长静音占位）：这一步不能报 ok。
        # 旧行为是静音也照报 ok，成片里某句没声音却看不出来（run-1797771630）。
        silent = int(v.get("silent_count") or 0)
        total = len(v.get("sentences") or [])
        if silent > 0:
            ids = [r.get("i") for r in (v.get("sentences") or []) if r.get("silent")]
            all_silent = bool(total) and silent >= total
            if engine == "edge-tts" and all_silent:
                # 整条轨一句都没出声：这不是"提醒"，是这条片子废了（P28）。
                # 以前只报 warn，任务照样 done，成片没声音却算成功交付。
                ctx.steps[-1]["status"] = "fail"
                ctx.steps[-1]["stderr"] = ("%d 句一句都没出声（第 %s 句），整条音轨是等长静音占位；"
                                           "成片不会有声音 —— 换音色或修好 edge-tts 后重跑"
                                           % (silent, ",".join(str(x) for x in ids[:8])))
                ctx.errors.append("T2 语音轨: %s（engine=%s，实际=%s）"
                                  % (ctx.steps[-1]["stderr"], engine, v.get("engine")))
            else:
                ctx.steps[-1]["status"] = "warn"
                ctx.steps[-1]["stderr"] = ("%d 句未合成出声（第 %s 句），已补等长静音占位；"
                                           "字幕仍在，建议重跑或换音色"
                                           % (silent, ",".join(str(x) for x in ids[:8])))
            ctx.warnings.append("T2 语音轨: %s" % ctx.steps[-1]["stderr"])
        ctx.notify()
    except Exception:
        pass


# ── T3 图形编排 ───────────────────────────────────────────────────────────
def _t3_plan(ctx):
    name = "T3 图形编排"
    if _t2_dead(ctx):
        _skip(ctx, name, "T2 一句都没出声，这一步没跑（省算力，别烧一条静音片）")
        return
    out = ctx.output_path / "shot_plan.json"
    voice_f = ctx.output_path / "voice.json"
    if ctx.resume and not _force(ctx, "t3") and _fresh(out, [voice_f], json_ok=True):
        _skip(ctx, name, "shot_plan.json 比 voice.json 新，沿用不重排")
        return

    st = _begin(ctx, name)
    if not voice_f.exists():
        _end(ctx, st, "fail", stderr="voice.json 缺失，无法编排（T2 未完成）")
        ctx.errors.append("T3 图形编排: 缺 voice.json")
        return
    voice = _json(voice_f)

    # 节奏画像（有就用，没有走默认）：cfg.talk_baseline 优先，其次本 run 目录
    params = {"cps": 5.6, "min_shot": float(_cfg(ctx, "talk_min_shot", 4.5)),
              "max_shot": float(_cfg(ctx, "talk_max_shot", 12.0))}
    base_f = baseline_file(ctx)
    pace_src = "默认"
    if base_f:
        try:
            params.update(talk_core.pace_from_baseline(
                _json(base_f), default_cps=voice.get("cps") or 5.6,
                default_min=params["min_shot"], default_max=params["max_shot"]))
            pace_src = "基线(%s)" % params.get("pace_source", "?")
        except Exception as e:
            ctx.warnings.append("T3 图形编排: pace_baseline 读取失败（%s），用默认节奏" % e)

    plan = talk_core.plan_shots(
        voice,
        style=str(_cfg(ctx, "talk_style", "mystery-dossier")),
        ar=str(_cfg(ctx, "aspect_ratio", "16:9")),
        min_shot=params["min_shot"], max_shot=params["max_shot"])
    problems = talk_core.validate_plan(plan, voice)
    # P57：原子写（T3 产物 + T4/T5 的输入，半截 JSON 会让下游全部读空）
    publish.atomic_write_json(out, plan)

    msg = "%d 句 → %d 镜（%.1fs）%s%.1f–%.1fs"
    msg = msg % (len(voice.get("sentences") or []), len(plan["shots"]),
                 plan.get("total_sec") or 0, ("· " + pace_src + " ") if base_f else "· 默认 ",
                 params["min_shot"], params["max_shot"])
    if problems:
        _end(ctx, st, "warn", stdout=msg, stderr="；".join(problems))
    else:
        _end(ctx, st, "ok", stdout=msg)


# ── T3.5 稿声对齐 ─────────────────────────────────────────────────────────
def _t35_align(ctx):
    """P59：把"稿子里的第几个字"钉到"成片第几秒"（`align.json`）。

    为什么单独一步而不是塞进 T3：它要真跑一遍 ASR（本机 small 模型，10 秒音频约
    12–16 秒墙钟），是整个口播链里第二贵的一步；单独成步，页面能看见它在花时间，
    也能单独 force 重跑（`talk_force_step=t35`），不必连累编排和渲图。

    失败一律不阻断：引擎没装、模型下不下来、识别覆盖率太低，都只写一条 warn 和一句
    warning，T5 会自动回落到"句级字幕 + 按字数断行"的老路子。
    """
    name = "T3.5 稿声对齐"
    if _t2_dead(ctx):
        _skip(ctx, name, "T2 一句都没出声，没有可对齐的声音")
        return
    if str(_cfg(ctx, "talk_align", 1)).strip().lower() in ("0", "false", "off", "no"):
        _skip(ctx, name, "talk_align=0，这一步不跑（字幕按句级 + 字数断行）")
        return
    out = ctx.output_path / "align.json"
    narr_f = ctx.output_path / "narration.json"
    voice_f = ctx.output_path / "voice.json"
    if ctx.resume and not _force(ctx, "t35") and _fresh(out, [narr_f, voice_f], json_ok=True):
        _skip(ctx, name, "align.json 比稿子和语音轨都新，沿用不重算")
        return

    st = _begin(ctx, name)
    # P60：整条 ASR 是一次不可分解的调用（10–19s，首次还要载模型），盘上没有任何
    # 中间产物可以数，所以只报"在识别 + 已等多久"，不编百分比。
    # P61：keepalive —— 这 16 秒里没有任何探针，不保活台账就只有"开始/结束"两行，
    # 事后复盘时"慢在载模型还是慢在识别"的问题依然没法回答。
    _attach(ctx, st, stage="载入模型 / 整条识别",
               note="一次 ASR 调用，没有更细的进度", keepalive=True)
    if not (narr_f.exists() and voice_f.exists()):
        _end(ctx, st, "warn", stderr="缺 narration.json / voice.json，对齐做不了")
        return
    audio = None
    try:
        v = _json(voice_f)
        audio = v.get("full") or ""
    except Exception:
        audio = ""
    if not audio or not Path(audio).is_file():
        _end(ctx, st, "warn", stderr="没有整条音轨（voice/full.m4a），对不了")
        return

    _ar = str(_cfg(ctx, "aspect_ratio", "16:9"))
    max_chars = 12 if _ar == "9:16" else 20
    model = str(_cfg(ctx, "talk_align_model", "small") or "small")
    t0 = time.perf_counter()
    try:
        import align_script as _al
        doc = _al.run_align(narr_f, voice_f, audio, model_name=model,
                            max_chars=max_chars, min_gap=float(_cfg(ctx, "talk_align_gap", 0.15)))
    except Exception as e:                 # run_align 号称不抛，真抛了也不能带崩任务
        _end(ctx, st, "warn", stderr="对齐异常：%s" % str(e)[:160])
        return
    sec = round(time.perf_counter() - t0, 1)
    publish.atomic_write_json(out, doc)    # P57：产物进台账，半截 JSON 会让 T5 读空

    s = doc.get("summary") or {}
    if doc.get("ok"):
        _end(ctx, st, "ok",
             stdout="%s · 覆盖 %.1f%%（%d/%d 字，同音 %s）· 气口 %s · 断行 %s 条 · %.1fs" % (
                 model, (s.get("cover") or 0) * 100, s.get("matched") or 0, s.get("chars") or 0,
                 s.get("homo"), s.get("stops"), s.get("lines"), sec))
    else:
        _end(ctx, st, "warn", stderr=str(doc.get("why") or "对齐没成")[:200],
             stdout="%s · %.1fs" % (model, sec))


# ── T4 图板渲染 ───────────────────────────────────────────────────────────
# P51：探针缓存。`_html_probe_ok()` 是**真的起一次 Chrome**（node + playwright +
# 一个浏览器），实测 5.7–16.9s，而它问的问题每台机器一天都不变一次："这台机器能不能
# 走 html 通道"。P50 之前它是每条 talk 任务都问一遍——比预热里省下来的那 700ms
# 贵一个数量级，却一直没人记账。这里按"同一台机器同一份脚本"缓存答案。
_PROBE_CACHE = {}          # key -> {"ok":bool,"why":str,"at":float}
_PROBE_LOCK = threading.Lock()
_PROBE_STAT = {"ms": None, "cached": False, "at": 0.0}     # 最近一次探针的账，给 T4 用
PROBE_TTL_OK = 600.0       # 通了：10 分钟内不再探（机器不会自己把 Chrome 卸了）
PROBE_TTL_BAD = 120.0      # 没通：2 分钟后重探（可能刚装好 node_modules / Chrome）


def _probe_key(js, node, chrome):
    """缓存键必须含"会让答案变的东西"：脚本本身（mtime）、node、Chrome、NODE_PATH。

    少了 NODE_PATH 就会出现"用户在别的项目里装了 playwright、重启服务后探针仍说没有"
    ——缓存命中了一个已经过时的结论，比不缓存更坏。
    """
    try:
        jm = round(js.stat().st_mtime, 3)
    except Exception:
        jm = 0
    return (str(js), jm, node or "", str(chrome or ""), os.environ.get("NODE_PATH", ""))


def _html_probe_ok(ttl=None):
    """html 通道的本机前置：node + 场景脚本 + playwright 能驱动 Chrome。

    为什么要真的起一次 Chrome 而不是"看文件在不在"：playwright 模块可能装在
    别的项目里（本机是 VoiceStudio 的 node_modules），换机器就是没有；
    Chrome 也可能只装了 Edge。探针失败就把 T4 回落 Pillow，别让整条任务在
    T4 渲到一半才失败（那一失败 T5 也没了，用户只看到"出片失败"）。

    P51：结论进进程内缓存（通 10 分钟 / 不通 2 分钟）。`ttl<=0` 关掉缓存——
    改完环境想立刻验一次，或者单测要"每次都真探"，都用这个口子。
    """
    js = SCRIPTS_DIR / "scene_render_pw.js"
    if not js.is_file():
        return False, "缺 scripts/scene_render_pw.js"
    node = shutil.which("node")
    if not node:
        return False, "找不到 node"
    try:
        import scene_render as _sr  # noqa: F401  只为复用 find_chrome
        ch = _sr.find_chrome()
    except Exception:
        ch = None
    key = _probe_key(js, node, ch)
    ttl_ok = PROBE_TTL_OK if ttl is None else float(ttl)
    if ttl is None:
        ttl_bad = PROBE_TTL_BAD
    elif ttl_ok <= 0:
        ttl_bad = 0.0                     # 关缓存：失败也不记
    else:
        ttl_bad = min(ttl_ok, PROBE_TTL_BAD)   # 失败结论永远比通的结论过期得快
    now = time.time()
    if ttl_ok > 0:
        with _PROBE_LOCK:
            hit = _PROBE_CACHE.get(key)
        if hit:
            ttl_use = ttl_ok if hit["ok"] else ttl_bad
            if ttl_use > 0 and (now - hit["at"]) < ttl_use:
                _PROBE_STAT.update({"ms": 0.0, "cached": True, "at": now})
                return hit["ok"], hit["why"]

    args = [node, str(js), "--probe"]
    if ch:
        args += ["--chrome", str(ch)]
    t0 = time.perf_counter()
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=120)
    except Exception as e:
        ok, why = False, "探针异常：%s" % (str(e)[:100])
    else:
        if r.returncode == 0:
            ok, why = True, ""
        else:
            tail = ((r.stdout or "") + (r.stderr or "")).strip().splitlines()
            ok, why = False, (tail[-1] if tail else "rc=%s" % r.returncode)[:140]
    ms = round((time.perf_counter() - t0) * 1000, 1)
    _PROBE_STAT.update({"ms": ms, "cached": False, "at": now})
    if ttl_ok > 0:
        with _PROBE_LOCK:
            _PROBE_CACHE[key] = {"ok": ok, "why": why, "at": now}
            # 机换不了，但脚本/env 会换：只留最近 8 条，别让字典无限长
            if len(_PROBE_CACHE) > 8:
                for k in sorted(_PROBE_CACHE, key=lambda k: _PROBE_CACHE[k]["at"])[:-8]:
                    _PROBE_CACHE.pop(k, None)
    return ok, why


def _write_t4(frames_dir, rec):
    """P51：T4 这一段自己的账落成 `frames/t4.json`（探针 / 子进程自付 / 墙钟）。

    为什么单独一个文件而不是塞进 frames.json：frames.json 是"渲了什么"的清单，
    它是给 T5 消费的产物；这份是"花了什么"的账，给页面和复盘看。混在一起，
    下游一改清单格式就会顺手把账弄丢。
    """
    try:
        d = Path(frames_dir)
        d.mkdir(parents=True, exist_ok=True)
        rec = dict(rec or {})
        rec.setdefault("at", time.strftime("%Y-%m-%d %H:%M:%S"))
        # P57：原子写。详情页每 2 秒读一次这个文件拼 T4 脚注，写到一半被读到就是
        # "那一行脚注凭空消失"（异常被 except 吞掉），比报错更难查。
        publish.atomic_write_json(d / "t4.json", rec)
        return rec
    except Exception:
        return {}


def _finish_t4(frames_dir, mode, probe_ms, probe_cached, wall_ms):
    """渲染跑完：把探针、子进程的 timing.json、墙钟并成一份账。"""
    child = {}
    try:
        child = json.loads((Path(frames_dir) / "timing.json").read_text(encoding="utf-8"))
    except Exception:
        child = {}
    keys = ("channel", "import_ms", "work_ms", "proc_ms", "frames",
            "per_frame_ms", "loop_ms", "launch_ms", "rendered", "copied", "reuse_on",
            "draw_ms", "thumb_ms", "shot_ms",
            # P53：单价 + 通道（指纹 32×18 页内直比 / 截图走 CDP optimizeForSpeed）
            "thumb_per_ms", "shot_per_ms", "shot_cdp", "shot_quality", "thumb_px",
            # P53：连复制上限与撞上限次数（HUD 是每帧变的，复用必须限长）
            "max_copy", "capped",
            # P54：整秒边界强制真渲的次数 + 底部进度条由谁画（False = 交给 T5 的 ffmpeg）
            "sec_forces", "hud_bar", "hud_bar_h",
            # P84：背景层几镜带插画、等图等了多久（None = 这次没插画）
            # P86：再加每镜压暗清单与自适应开关（两条通道同名字段）
            "art_n", "art", "art_scrims", "art_auto", "art_fallback_n",
            # P88：氛围层账（on / strength / seed / quant / recipe）
            "scene")
    return _write_t4(frames_dir, {
        "mode": mode,
        "probe_ms": None if probe_ms is None else round(float(probe_ms), 1),
        "probe_cached": bool(probe_cached),
        "wall_ms": round(float(wall_ms), 1),
        "child": {k: child.get(k) for k in keys} if child else {},
    })


def _art_args(ctx):
    """背景层与压暗的命令行参数：两条通道**同一份**（P86 收口）。

    以前两条通道各写一行 `--art-scrim _cfg(..., 0.55)`，后果比"重复"严重：
    `--art-scrim` 是"人显式指定的值"，给了它脚本就不再自动抬档 —— 于是 P85 做的
    自适应压暗在真跑里**一次都没生效过**（真机复看：T4 账上永远是 0.55）。
    现在的规矩：
    * 只有用户/配置真的写了 `talk_art_scrim` 才传 `--art-scrim`（传了 = 钉死，听人的）；
    * 没写就什么都不传，让脚本从 0.55 起按阶梯自己抬；
    * `talk_art_auto=0` 显式关掉自适应（等价于钉在默认档）。
    """
    args = []
    scrim = _cfg(ctx, "talk_art_scrim", None)
    if scrim not in (None, ""):
        args += ["--art-scrim", str(scrim)]
    if str(_cfg(ctx, "talk_art_auto", 1)) in ("0", "False", "false", "no", "off"):
        args += ["--no-auto-scrim", "1"]
    # P87：抬到最暗仍不够就读不清字 → 这一镜退回纯色底（默认开）。
    # 关掉的意思是"画面优先，糊也认"，用来做对照或复查老片。
    if str(_cfg(ctx, "talk_art_fallback", 1)) in ("0", "False", "false", "no", "off"):
        args += ["--no-art-fallback", "1"]
    return args


def _scene_args(ctx):
    """程序化氛围层的命令行参数（P88）：两条通道**同一份**，理由同 _art_args。

    以前"两条通道各写一份参数"已经栽过一次（`--art-scrim` 被默认值钉死，自适应
    一次没生效）。这一层更怕这个：一条通道有光斑、另一条没有，就会出现
    "同一版计划、两条通道两种底色"的片子，而账上都写 scene=true。
    """
    args = []
    if str(_cfg(ctx, "talk_scene", 1)) in ("0", "False", "false", "no", "off"):
        args += ["--no-scene", "1"]
    st = _cfg(ctx, "talk_scene_strength", None)
    if st not in (None, ""):
        args += ["--scene-strength", str(st)]
    sd = _cfg(ctx, "talk_scene_seed", None)
    if sd not in (None, ""):
        args += ["--scene-seed", str(int(float(sd)))]
    q = _cfg(ctx, "talk_scene_quant", None)
    if q not in (None, ""):
        args += ["--scene-quant", str(q)]
    return args


def _t4_boards(ctx):
    """两条渲染通道，同一份 shot_plan：

    * `auto`：先用 `scene_render_pw.js --probe` 探一次（node + playwright + Chrome
      都能起），通了走 html、不通回落 pil 并记一条 warn（默认值）；
    * `pil`：Pillow 一镜一张静帧——快、稳、依赖少；12 类板都有专属版式，T5 再给每镜
      做 3% 的缓慢推/拉（`talk_motion=kenburns`，默认），没有板内生长/数数动画；
    * `html`：HTML/Canvas 场景，整条时间轴按 fps 逐帧截图，板会呼吸/生长/数数，
      还能做镜间淡入。实测 1080×1920 约 197ms/帧、1920×1080 约 99ms/帧，
      一条 37s 片子约 110s，可量产（见 docs/Chromium场景渲染POC.md）。
    """
    name = "T4 图板渲染"
    plan_f = ctx.output_path / "shot_plan.json"
    if _t2_dead(ctx):
        _skip(ctx, name, "T2 一句都没出声，这一步没跑（省算力，别烧一条静音片）")
        return
    frames_dir = ctx.output_path / "frames"
    mode = str(_cfg(ctx, "talk_render", "auto") or "auto").lower()
    probe_ms, probe_cached = None, False
    # auto：本机能跑 Chrome 就用 html（板会动），跑不了就静默回落 pil。
    # 这样"默认配置"在任何机器上都出得来片，而不是默认 html 却在没 Chrome
    # 的机器上直接失败、或默认 pil 让所有人只看到退化版式。
    if mode == "auto":
        ok, why = _html_probe_ok(float(_cfg(ctx, "talk_probe_ttl", PROBE_TTL_OK)))
        probe_ms, probe_cached = _PROBE_STAT.get("ms"), bool(_PROBE_STAT.get("cached"))
        mode = "html" if ok else "pil"
        if not ok:
            ctx.warnings.append("T4 图板渲染: html 通道不可用（%s），已回落 Pillow 图板；"
                                "版式齐全、T5 会给每镜做缓慢推/拉，但没有板内生长/数数动画" % why)
        ctx.notify()
    if ctx.resume and not _force(ctx, "t4") and _fresh(frames_dir / "frames.json", [plan_f],
                                                       json_ok=True):
        try:
            prev = (_json(frames_dir / "frames.json") or {}).get("mode") or "pil"
        except Exception:
            prev = "pil"
        if prev == mode:
            _write_t4(frames_dir, {"mode": prev, "skipped": True})
            _skip(ctx, name, "frames.json 比 shot_plan.json 新，沿用不重渲")
            return

    if mode == "html":
        # P54：进度条归属 + 连复制上限一起判（画布里画条时不许放开不限长）
        _hb, _mc, _bh, _hud_wn = _hud_cfg(ctx)
        if _hud_wn:
            ctx.warnings.append("T4 图板渲染: " + _hud_wn)
        args = [sys.executable, str(SCRIPTS_DIR / "talk_render_html.py"),
                "--plan", str(plan_f),
                "--voice", str(ctx.output_path / "voice.json"),
                "--out", str(frames_dir),
                "--style-file", str(Path(__file__).parent / "styles_talk.json"),
                "--style", str(_cfg(ctx, "talk_style", "mystery-dossier")),
                "--ar", str(_cfg(ctx, "aspect_ratio", "16:9")),
                "--fps", "30",
                "--shot", str(_cfg(ctx, "talk_shot", "jpg") or "jpg"),
                # P52：静帧复用（默认开）。关掉就是逐帧全渲——对照实验用 talk_static_reuse=0
                "--reuse-static", "0" if not _cfg(ctx, "talk_static_reuse", 1) else "1",
                "--static-diff", str(_cfg(ctx, "talk_static_diff", 0.02)),
                # P53：截图走 CDP optimizeForSpeed（--shot-cdp 0 可回退），质量只动编码不动像素
                "--shot-quality", str(_cfg(ctx, "talk_shot_quality", 94)),
                "--shot-cdp", "0" if str(_cfg(ctx, "talk_shot_cdp", 0)) in ("0", "False", "false", "") else "1",
                # P53：连续复制上限（帧）。0 = 按 0.2s×fps 自动算；-1 = 不限（复现 P52 老行为）
                # P54：默认 -1（不限）。理由：进度条已搬出画布，画布里只剩按秒跳的时间码，
                # 而整秒边界由 --hud-second 硬拦，再限长就是白烧截图（P53 的 cap6 = 每 6 帧
                # 必真渲一次，loop 14.0s；放开后 same 配置 loop 10.2s，且进度条一帧都不冻）。
                "--max-copy", str(_mc),
                # P54：底部进度条由 ffmpeg 画（0，默认）/ 画布画（1）。搬出去之后画布里只剩
                # "按秒跳"的时间码，整秒边界由 --hud-second 硬拦，内容层就能放开不限长复用。
                "--hud-bar", "1" if _hb else "0",
                # P55：条高（px）。这里给的是**算好的数**（`talk_bar_h` 钉死就用它，否则按
                # 帧高 0.0035 推）。T5 叠层读 frames.json 的 hud_bar_h 用同一个数，
                # 两条通道不会一厚一薄。
                "--hud-bar-h", str(_bh)]
        # P84：背景层。默认"有就贴"——`<run>/art/<镜号>.png` 或 `.art-cache` 里有图就贴，
        # 没有就是纯色底，所以老任务一个参数不传也还是原样。talk_art=0 可整体关掉。
        # P86：压暗参数改由 _art_args 统一给（两条通道同一份），没配就交给脚本自适应。
        args += _art_args(ctx)
        # P88：氛围层参数也走一个出口（两条通道同一份）
        args += _scene_args(ctx)
        _art_on = str(_cfg(ctx, "talk_art", 1)) not in ("0", "False", "false", "no", "off", "")
        if not _art_on:
            args += ["--no-art", "1"]
        _art_dir = str(_cfg(ctx, "talk_art_dir", "") or "")
        if _art_dir:
            args += ["--art-dir", _art_dir]
        # Chrome 实例池：html 通道一条任务独占一个 headless Chrome（逐帧截图），
        # 多个任务同时开就会各自拖着一整个浏览器抢 CPU/内存。这里用进程内信号量
        # 把并发的 Chrome 数钉在 chrome_pool（默认 2），排不上的任务在 T4 门口等，
        # 而不是把 4 个 Chrome 一起开出来互相拖慢。
        _sem = _chrome_sem(_cfg(ctx, "chrome_pool", 2))
        _t_wait = time.time()
        if _sem is not None:
            print("   [T4] 等待 Chrome 名额（池上限 %s）" % _cfg(ctx, "chrome_pool", 2), flush=True)
            _sem.acquire()
            _waited = time.time() - _t_wait
            if _waited > 1.0:
                print("   [T4] 拿到 Chrome 名额，排队 %.1fs" % _waited, flush=True)
        try:
            # 整条渲：一镜要重来就是整条重来，所以给足超时（1113 帧约 110s，留 4 倍余量）
            _t_render = time.perf_counter()
            # P60：逐帧截图是最该有心跳的一步（一条 37s 片要 100 多秒）。总帧数按
            # 音轨总时长 × 30 算，数不到就是 None；探针数 frames/html 里落了多少帧文件。
            try:
                _tot = float((_json(ctx.output_path / "voice.json") or {}).get("total_sec") or 0)
            except Exception:
                _tot = 0.0
            _n_fr = int(round(_tot * 30)) if _tot > 0 else None
            _ext_pat = "*." + (str(_cfg(ctx, "talk_shot", "jpg") or "jpg").lower())
            ctx.run(name, args, timeout=3600, beat={
                "stage": "逐帧截图", "unit": "帧", "total": _n_fr,
                "probe": _beat_note_files(frames_dir / "html", [_ext_pat],
                                          _n_fr, "逐帧截图", since=time.time()),
            })
            _wall = (time.perf_counter() - _t_render) * 1000
        finally:
            if _sem is not None:
                _sem.release()
        _finish_t4(frames_dir, mode, probe_ms, probe_cached, _wall)
        return

    args = [sys.executable, str(SCRIPTS_DIR / "talk_render.py"),
            "--plan", str(plan_f),
            "--voice", str(ctx.output_path / "voice.json"),
            "--out", str(frames_dir),
            "--style-file", str(Path(__file__).parent / "styles_talk.json"),
            "--style", str(_cfg(ctx, "talk_style", "mystery-dossier")),
            "--ar", str(_cfg(ctx, "aspect_ratio", "16:9"))]
    # P84：与 html 通道同一套背景层配置（同一份 _art_args，免得切通道画面就变）
    args += _art_args(ctx)
    # P88：氛围层同一份参数（切通道不许换底色）
    args += _scene_args(ctx)
    if str(_cfg(ctx, "talk_art", 1)) in ("0", "False", "false", "no", "off", ""):
        args += ["--no-art", "1"]
    _art_dir2 = str(_cfg(ctx, "talk_art_dir", "") or "")
    if _art_dir2:
        args += ["--art-dir", _art_dir2]
    # P86 捞到的一条旧账：pil 通道从来没跟 T5 说过"进度条我没画"。
    # T5 的判据是 frames.json 的 hud_bar === false 才补画；pil 的 frames.json 里
    # 压根没有这个键 → 永远补不上，成片底部一条 4px 的条都没有，而 T6 从 P73 起
    # 就一直报"底部没有进度条"，只是没人当成 bug 看（以为是自己没开）。
    # pil 是静帧通道，画不出每帧变化的条，所以这里如实报 false：交给 T5 画。
    # pil 分支也要条高（T5 叠层要和 T4 用同一个数），但 pil 是静帧、条只能由合成画，
    # 所以这里只取条高，不走 _hud_cfg 里那些 html 专用的项（P86 修 _bh 未定义）。
    _bh = _hud_bar_h(ctx)
    _hud_want = str(_cfg(ctx, "talk_hud_bar", 0)) not in ("0", "False", "false", "")
    if _hud_want:
        ctx.warnings.append("T4 图板渲染: pil 通道用静帧，进度条交给合成层画（talk_hud_bar 只对 html 生效）")
    args += ["--hud-bar", "0", "--hud-bar-h", str(_bh)]
    _t_render = time.perf_counter()
    ctx.run(name, args, timeout=900)
    _finish_t4(frames_dir, mode, probe_ms, probe_cached, (time.perf_counter() - _t_render) * 1000)


# ── T5 合成 ───────────────────────────────────────────────────────────────
_PIL_ZOOM = 1.03     # 推/拉幅度：3% 线性。再大就会啃掉 _FIT_W 留的那 2% 版心
_PIL_SUPER = 2       # 超采样倍数：先放大再 zoompan，"缩下来"才不会把 1px 网格插成条带
# 中间片段是"半成品"：后面还要被 T5 合成用 crf20 再压一遍，所以在这一代追画质
# 没有意义，该省的是时间。实测同一张细网格图板（5.15s / 1080×1920 / 2× 超采样）：
#   veryfast/c16 2.81s 1.00MB  ·  ultrafast/c18+still 2.25s 5.83MB  ·  PSNR 50.2dB
# 13 镜省下 7s 上下；代价是中间片段体积 ×6（跑完就跟产出目录一起删，不进成片）。
_PIL_CRF = 18
_PIL_PRESET = "ultrafast"
_PIL_TUNE = ["-tune", "stillimage"]   # 单张静帧铺时长：stillimage 的码率分配更合适

# 按板型定推拉方向：这几类板有明确语义，别交给"奇偶交替"随手决定。
#   in  = 推近（往前走 / 把数字逼近观众）        out = 拉远（揭示环境、把人放到画面里）
# 表里没有的板（hook / chapter / claim / quote / compare）继续奇偶交替——那几类
# 都是"一整块注意力"，推或拉都成立，交替反而让整片有呼吸。
_MOTION_DIR = {
    "timeline-rail": "in",   # 时间在往前走
    "flow-steps": "in",      # 步骤在推进
    "route-map": "in",       # 动线在逼近终点
    "data-card": "in",       # 巨号数字推近压场
    "stat-grid": "in",
    "place-map": "out",      # 先给地点、再拉开交代位置关系
    "person-card": "out",    # 从脸退到全身，观众才看清"这是谁"
}


def _motion_dir(board, idx, mode="semantic"):
    """这一镜是推近还是拉远。

    mode 由镜头配方（P32）给：semantic=按板型表 + 其余奇偶交替（原行为）；
    all-in=每镜都推近（短视频钩子，镜头一直往里走）；alternate=纯奇偶交替
    （不看板型，适合"只想让画面有点呼吸"的纪录片感）。
    """
    mode = str(mode or "semantic")
    if mode == "all-in":
        return "in"
    if mode == "alternate":
        return "in" if idx % 2 == 0 else "out"
    return _MOTION_DIR.get(str(board or ""), "in" if idx % 2 == 0 else "out")


def _zoom_of(ctx):
    """推拉幅度：配方或手填的 talk_zoom，缺省仍是 3%。越界一律夹回安全区间。"""
    try:
        z = float(_cfg(ctx, "talk_zoom", _PIL_ZOOM))
    except (TypeError, ValueError):
        z = _PIL_ZOOM
    return max(1.0, min(1.08, z))


def _dir_mode_of(ctx):
    d = str(_cfg(ctx, "talk_dir", "semantic") or "semantic")
    return d if d in ("semantic", "all-in", "alternate") else "semantic"


def _motion_sig(ctx, frames, size):
    """动效片段的"配方指纹"。配方变了就必须重编，不能拿旧片段凑（只比 mtime 会漏）。"""
    import hashlib
    _dm = _dir_mode_of(ctx)
    body = {
        "v": 5,                      # v5：幅度/方向可配（P32 镜头配方），旧片段必须重编
        "zoom": _zoom_of(ctx),
        "dirmode": _dm,
        "super": _PIL_SUPER,
        "size": list(size),
        "crf": _PIL_CRF,
        "preset": _PIL_PRESET,
        "tune": list(_PIL_TUNE),
        "dir": [_motion_dir(f.get("board"), i, _dm) for i, f in enumerate(frames)],
        "durs": [round(float(f["dur"]), 3) for f in frames],
        "files": [Path(f["file"]).name for f in frames],
    }
    return hashlib.md5(json.dumps(body, sort_keys=True).encode()).hexdigest()[:16]


def _pil_motion(ctx, frames, size):
    """pil 静帧 → 每镜一条"缓慢推近 / 拉远"的小片（Ken Burns）。

    一镜一张 PNG 铺时长是 pil 通道最大的短板：画面完全不动，就是 PPT 式卡点。
    这里不逐帧重渲图板（那要 30× 的 Pillow 调用），只在 ffmpeg 里对已渲好的静帧
    做 3% 的线性推/拉——视觉上"镜头在动"，成本是每镜 2s 上下的短编码。
    方向由 `_motion_dir()` 定：时间轴/流程/动线/数字类一律推近（"在往前走"），
    地点/人物类一律拉远（"把环境交待出来"），其余板按镜序奇偶交替，整片不朝一个
    方向一直漂。幅度与方向策略可被镜头配方（P32，`talk_zoom` / `talk_dir`）覆盖：
    3 分钟片按 1.02 更稳、15 秒钩子按 1.06 更抓人——但幅度超过 3% 会啃版心，
    配方层已经带了告警。

    **先 2 倍超采样再 zoompan**：图板本身只有 1080 宽，直接放大 3% 会把 1px 的网格线
    插成 1–2px 不等宽，暗底上看着像横条带；先把画布 lanczos 放大到 2160×3840 再裁切
    缩放，网格线与字缘都是"缩下来"的，实测干净（每镜 1.5s→2.3s，整片多约 10s）。

    返回片段的绝对路径列表（按镜序）；任何一步失败返回 []，由调用方回落到静帧 concat。

    逐镜一条 ffmpeg（不是"13 输入 + 13 输出"的大命令）：实测后者 45s 片要 103s，
    因为 13 路 zoompan 同时在跑，PNG 解码与缩放争内存带宽；逐镜约 2.3s/镜。
    代价是任务面板里多几行 T5 动效步骤，换来的是更快、更可取消、单镜失败不连坐。
    """
    w, h = size
    clips_dir = ctx.output_path / "frames" / "clips"
    clips_dir.mkdir(parents=True, exist_ok=True)
    outs = [clips_dir / ("%03d.mp4" % (i + 1)) for i in range(len(frames))]
    total = len(outs)

    # 配方指纹对不上就把旧片段全删：宁可重编，也不要"改了参数但成片没变"
    sig = _motion_sig(ctx, frames, size)
    stamp = clips_dir / ".build"
    old_sig = stamp.read_text(encoding="utf-8").strip() if stamp.exists() else ""
    if old_sig != sig:
        for p in clips_dir.glob("*.mp4"):
            p.unlink()
        # P57：原子写。这个指纹是"片段属于哪套配方"的唯一凭据，半截写下去等于指纹乱码，
        # 下一轮就会把所有片段当过期全删重编（白烧一遍）。
        publish.atomic_write_text(stamp, sig)
    # 指纹是 md5，人看不懂；旁边留一份"这套镜头长什么样"，T5 的沿用判断
    # 才能说清"上次 3% / 这次 5%"，而不是只报一句"指纹不一致"。
    try:
        publish.atomic_write_json(clips_dir / ".build.json", {
            "zoom": round(_zoom_of(ctx), 4), "dir": _dir_mode_of(ctx),
            "at": time.strftime("%Y-%m-%d %H:%M:%S")}, indent=None)
    except Exception:
        pass

    # 13 镜片段并发编码：每镜是一条独立 ffmpeg，顺序跑只用到一个 x264。
    # 名额走进程内共享信号量（`clip_workers`，默认 3），两条口播并行时共用，
    # 不会各自开满；0 表示不限。
    try:
        _workers = max(0, int(_cfg(ctx, "clip_workers", 3) or 0))
    except (TypeError, ValueError):
        _workers = 3
    _sem = _clip_sem(_workers)

    _zoom = _zoom_of(ctx)
    _dm = _dir_mode_of(ctx)

    def _build_args(i, f, out):
        src = Path(f["file"])
        dur = float(f["dur"])
        n = max(2, int(round(dur * 30)))
        if _motion_dir(f.get("board"), i, _dm) == "in":
            z = "1+%.4f*on/%d" % (_zoom - 1.0, n)
        else:
            z = "%.4f-%.4f*on/%d" % (_zoom, _zoom - 1.0, n)
        vf = ("scale=%d:%d:flags=lanczos,"
              "zoompan=z='%s':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
              ":d=1:s=%dx%d:fps=30,format=yuv420p"
              % (w * _PIL_SUPER, h * _PIL_SUPER, z, w, h))
        args = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-loop", "1", "-framerate", "30", "-t", "%.3f" % dur,
                "-i", str(src.resolve()), "-vf", vf,
                "-an", "-c:v", "libx264", "-preset", _PIL_PRESET, "-crf", str(_PIL_CRF)]
        args += list(_PIL_TUNE) + ["-pix_fmt", "yuv420p", "-r", "30", str(out)]
        return args

    def _one(i, f, out):
        """编一镜。返回 (镜号, ok / "skip" / "cancel")。"""
        # 复用条件必须验内容：只看 mtime 会把上次停掉时写了一半的片段当成品（见 _clip_ok）
        if not _force(ctx, "t5") and _fresh(out, [Path(f["file"])]) and _clip_ok(out, f["dur"]):
            return i, "skip"
        if _sem is not None:
            _sem.acquire()
        try:
            if getattr(ctx, "is_cancelled", lambda: False)():
                return i, "cancel"
            ctx.run("T5 动效 %02d/%02d" % (i + 1, total),
                    _build_args(i, f, out), timeout=180)
        except _PipelineCancelled:
            return i, "cancel"
        finally:
            if _sem is not None:
                _sem.release()
        return i, ("ok" if _fresh(out, []) else "bad")

    todo = [(i, f, outs[i]) for i, f in enumerate(frames)]
    _mark = len(getattr(ctx, "steps", []) or [])
    if _workers > 1 and len(todo) > 1:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(_workers, len(todo))) as ex:
            results = list(ex.map(lambda p: _one(*p), todo))
    else:
        results = [_one(*p) for p in todo]

    # 并发时线程起跑有几十毫秒抖动，步骤会以 01/03/02 的顺序落进面板。
    # 名字里带零填充序号，按名字排回来即可（只重排本次新增的那一段，不碰前面的步骤）。
    _steps = getattr(ctx, "steps", None)
    if isinstance(_steps, list) and _workers > 1 and len(_steps) > _mark:
        _seg = _steps[_mark:]
        _steps[_mark:] = sorted(_seg, key=lambda s: str(s.get("name") or ""))
        if hasattr(ctx, "notify"):
            ctx.notify()

    if any(r[1] == "cancel" for r in results):
        raise _PipelineCancelled("T5 动效编码时任务被取消")
    bad = [r[0] + 1 for r in results if r[1] == "bad"]
    if bad:
        ctx.warnings.append("T5 合成: 第 %s 镜动效编码失败，本次回落静帧 concat"
                            % "、".join(str(b) for b in bad))
        return []
    return outs


def _loudnorm_af(ctx, src, target=-14.0, tp=-1.5, lra=11.0):
    """两遍 loudnorm：先量 measured_*，再线性补偿，才能真正落到 -14.0±0.2。

    单遍（动态式）实测只到 -15.1 LUFS，且会让底噪随段起伏。
    量测失败（ffmpeg 缺 loudnorm、解析不到 JSON）就退回单遍，不让 T5 挂。
    """
    try:
        import subprocess as _sp
        # P36：量测腿先走原语层（media.audio.measure，含 -inf / 无音轨的人话失败），
        # af 模板仍由这里拼——那是 T5 的口径，不经原语改写。
        m = _mb.loudnorm_measured(src, target=target, tp=tp, lra=lra)
        if m is not None:
            af = ("loudnorm=I=%s:TP=%s:LRA=%s:measured_I=%s:measured_TP=%s"
                  ":measured_LRA=%s:measured_thresh=%s:offset=%s:linear=true:print_format=summary"
                  % (target, tp, lra, m["input_i"], m["input_tp"], m["input_lra"],
                     m["input_thresh"], m.get("target_offset", "0.0")))
            return af
        r = _sp.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(src),
                     "-af", "loudnorm=I=%s:TP=%s:LRA=%s:print_format=json" % (target, tp, lra),
                     "-f", "null", "-"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                    timeout=180)
        blob = r.stderr or ""
        i, j = blob.find("{"), blob.rfind("}")
        m = json.loads(blob[i:j + 1])
        af = ("loudnorm=I=%s:TP=%s:LRA=%s:measured_I=%s:measured_TP=%s"
              ":measured_LRA=%s:measured_thresh=%s:offset=%s:linear=true:print_format=summary"
              % (target, tp, lra, m["input_i"], m["input_tp"], m["input_lra"],
                 m["input_thresh"], m.get("target_offset", "0.0")))
        return af
    except Exception as e:
        ctx.warnings.append("T5 合成: loudnorm 两遍量测失败（%s），退回单遍" % e)
        return "loudnorm=I=%s:TP=%s:LRA=%s" % (target, tp, lra)


def _motion_stale(ctx, frames, size):
    """成片里那套动效，和这次要用的配方是不是同一套？

    只看 mtime 会漏掉"只改了配方"：frames.json 没变、voice.json 没变，成片也还是
    新的，于是 T5 直接沿用——用户把幅度从 3% 改到 5%，成片一帧没变，任务却显示
    「完成」。这个函数就是那条"改了必须重编"的判据，返回一句人话（不一致）或 ""。
    """
    clips_dir = ctx.output_path / "frames" / "clips"
    stamp = clips_dir / ".build"
    old = stamp.read_text(encoding="utf-8").strip() if stamp.exists() else ""
    motion = str(_cfg(ctx, "talk_motion", "kenburns") or "kenburns").lower()
    has_clips = any(clips_dir.glob("*.mp4")) if clips_dir.is_dir() else False
    if motion != "kenburns":
        return "成片里是上次的推/拉片段，这次选了静止：重拼" if has_clips else ""
    if not old:
        return "有图板但没有动效指纹（旧版本产物）：重编" if frames else ""
    if old == _motion_sig(ctx, frames, size):
        return ""
    info = {}
    try:
        p = clips_dir / ".build.json"
        if p.exists():
            info = json.loads(p.read_text(encoding="utf-8")) or {}
    except Exception:
        info = {}
    return ("镜头动效与成片里那套不一致（上次 %s%% · %s → 这次 %.0f%% · %s）：重编"
            % (round((float(info.get("zoom") or 1.03) - 1) * 100),
               info.get("dir") or "?",
               (_zoom_of(ctx) - 1) * 100, _dir_mode_of(ctx)))


def _t5_assemble(ctx):
    name = "T5 合成"
    if _t2_dead(ctx):
        _skip(ctx, name, "T2 一句都没出声，这一步没跑（省算力，别烧一条静音片）")
        return
    final_dir = ctx.output_path / "final"
    out_mp4 = final_dir / "E01.mp4"
    frames_f = ctx.output_path / "frames" / "frames.json"
    voice_f = ctx.output_path / "voice.json"
    # 跳过判断要连"成片能不能用"一起验：只看 mtime 会把上次停在 T5 的半截 mp4
    # 当成品（画面只到几秒、后面全黑，而任务显示完成）。总时长先从 voice.json 取，
    # 取不到就当量不了（_final_ok 返回 None），退回旧行为。
    _tot0 = 0.0
    if voice_f.exists():
        try:
            _tot0 = float((_json(voice_f) or {}).get("total_sec") or 0)
        except Exception:
            _tot0 = 0.0
    if ctx.resume and not _force(ctx, "t5") and _fresh(out_mp4, [frames_f, voice_f]):
        _ok, _note = _final_ok(out_mp4, _tot0)
        # 配方变了（幅度/方向/动不动）也要重编：成片"比上游新"不代表它用的是这套镜头。
        _stale = ""
        try:
            _meta0 = _json(frames_f)
            if (_meta0 or {}).get("mode") != "html":
                _fr0 = [f for f in (_meta0.get("frames") or []) if Path(f["file"]).exists()]
                _ar0 = str(_cfg(ctx, "aspect_ratio", "16:9"))
                _sz0 = (1080, 1920) if _ar0 == "9:16" else (1920, 1080)
                _stale = _motion_stale(ctx, _fr0, _sz0)
        except Exception:
            _stale = ""
        if _ok is not False and not _stale:
            _skip(ctx, name, "final/E01.mp4 比 frames/voice 新，沿用不重烧")
            return
        if _ok is False:
            ctx.warnings.append("T5 合成: 已有成片不完整（%s），按半成品重烧" % _note)
        elif _stale:
            ctx.warnings.append("T5 合成: %s（旧片段会按指纹作废）" % _stale)
        ctx.notify()

    if not frames_f.exists():
        ctx.steps.append({"name": name, "status": "fail",
                          "finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                          "stderr": "frames.json 缺失（T4 未完成）"})
        ctx.notify()
        ctx.errors.append("T5 合成: 缺 frames.json")
        return
    meta = _json(frames_f)
    is_html = (meta.get("mode") == "html")
    if is_html:
        # html 通道产的是整条时间轴的 JPEG 序列（frames/html/%05d.jpg），
        # 不是"一镜一张 + duration 清单"，所以不走 concat demuxer。
        _ext = meta.get("ext") or "jpg"
        _cnt = int(meta.get("count") or 0)
        seq_dir = ctx.output_path / "frames" / "html"
        if _cnt <= 0 or not (seq_dir / ("00000." + _ext)).exists():
            ctx.steps.append({"name": name, "status": "fail",
                              "finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                              "stderr": "帧序列缺失或不完整（T4 html 通道未跑完）"})
            ctx.notify()
            ctx.errors.append("T5 合成: 帧序列缺失")
            return
        frames = []
    else:
        frames = [f for f in (meta.get("frames") or []) if Path(f["file"]).exists()]
        if not frames:
            ctx.steps.append({"name": name, "status": "fail",
                              "finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                              "stderr": "没有任何图板文件"})
            ctx.notify()
            ctx.errors.append("T5 合成: 无图板")
            return
    voice = _json(voice_f) if voice_f.exists() else {}
    total = float(voice.get("total_sec") or meta.get("dur")
                  or sum(float(f["dur"]) for f in frames))

    # concat 清单：每帧带 duration，末帧重复一次（concat 解复用的既有约定）
    list_f = ctx.output_path / "frames" / "concat.txt"
    _ar = str(_cfg(ctx, "aspect_ratio", "16:9"))
    _w, _h = (1080, 1920) if _ar == "9:16" else (1920, 1080)
    # pil 的镜头内动效：静帧 → 缓慢推/拉小片，再按顺序拼。html 自己逐帧渲染，不掺和。
    motion = str(_cfg(ctx, "talk_motion", "kenburns") or "kenburns").lower()
    clips = []
    if not is_html and motion == "kenburns":
        clips = _pil_motion(ctx, frames, (_w, _h))
    if clips:
        lines = []
        for p in clips:
            lines.append("file '%s'" % str(p.resolve()).replace("\\", "/"))
        publish.atomic_write_text(list_f, "\n".join(lines) + "\n")   # P57：concat 清单不许半截
    elif not is_html:
        lines = []
        for f in frames:
            p = str(Path(f["file"]).resolve()).replace("\\", "/")
            lines.append("file '%s'" % p)
            lines.append("duration %.3f" % float(f["dur"]))
        lines.append("file '%s'" % str(Path(frames[-1]["file"]).resolve()).replace("\\", "/"))
        publish.atomic_write_text(list_f, "\n".join(lines) + "\n")   # P57：concat 清单不许半截

    # 有真音轨就用真音轨（T2 拼好的整条 voice/full.m4a）；没有才造静音占位
    _full = voice.get("full")
    if _full and Path(_full).exists():
        audio_in = ["-i", str(_full)]
        audio_note = "真音轨 %s" % Path(_full).name
        # 与 drama 的 ⑫ 口径一致：-14 LUFS / TP -1.5（YouTube 标准）。
        # 单遍 loudnorm 是动态式，实测只能落到 -15.1；改两遍：先量 measured_*，再线性补偿。
        audio_af = ["-af", _loudnorm_af(ctx, Path(_full))]
    else:
        audio_in = ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo"]
        audio_af = []
        audio_note = "静音占位（未生成音轨）"
        if voice.get("engine") == "edge-tts":
            ctx.warnings.append("T5 合成: 有真语音但缺整条音轨，本次成片为静音")

    # ── 字幕：优先用 T3.5 的对齐断行，没有就回落到"句级 + 按字数断" ──────────
    final_dir.mkdir(parents=True, exist_ok=True)
    ass_rel, sub_note = None, "无字幕"
    _sents = voice.get("sentences") or []
    if _sents:
        try:
            import finalize as _fin
            _ar = str(_cfg(ctx, "aspect_ratio", "16:9"))
            # PlayRes 直接给成片分辨率，字号/边距按像素给：libass 的 PlayRes→帧缩放
            # 实测不是干净的等比（720×1280 画布投到 1080×1920 时字号偏小、贴底过近），
            # 干脆让 PlayRes == 帧尺寸，比例因子恒为 1，横竖屏各自调一套数字。
            if _ar == "9:16":
                _fs, _mv, _mc = 54, 200, 12     # 竖屏：字号 54px、离底 200px、每行 12 字
            else:
                _fs, _mv, _mc = 44, 58, 20      # 横屏：字号 44px、离底 58px、每行 20 字
            cues, sub_src = None, "句级"
            # P59：对齐表能用就用它的断行——每一行都断在真人换气的地方，
            # 而不是"第 20 个字"。用不用由 align_script 自己判（覆盖率不够会给空表）。
            if str(_cfg(ctx, "talk_sub_align", 1)).strip().lower() not in ("0", "false", "off", "no"):
                try:
                    import align_script as _al
                    _adoc = _json(ctx.output_path / "align.json") if (
                        ctx.output_path / "align.json").is_file() else None
                    _acues = _al.lines_as_cues(_adoc) if _adoc else []
                    if _acues:
                        cues, sub_src = _acues, "对齐"
                except Exception as e:
                    ctx.warnings.append("T5 合成: 对齐断行不可用（%s），回落句级字幕" % str(e)[:120])
            if not cues:
                cues = [{"text": s.get("text", ""),
                         "start": float(s.get("start") or 0.0),
                         "end": float(s.get("end") or 0.0)} for s in _sents]
            ass_text = _fin.build_ass(cues, total, _w, _h,
                                      fontsize=_fs, margin_v=_mv, max_chars=_mc)
            if ass_text:
                publish.atomic_write_text(final_dir / "E01.ass", ass_text)     # P57：ass 原子落盘
                ass_rel = "final/E01.ass"      # 相对路径：避开 Windows 盘符在 filter 里的转义坑
                sub_note = "字幕 %d 条（%s）" % (len(cues), sub_src)
        except Exception as e:
            ctx.warnings.append("T5 合成: 字幕生成失败（%s），本次不带字幕" % e)

    final_dir.mkdir(parents=True, exist_ok=True)
    # 顺序要紧：先把画面铺成恒定 30fps，再交给 libass 叠字幕。
    # 若 ass 在 fps 之前，concat+静帧的每一镜只有一个 PTS（镜首），完全落在该镜内部的
    # 字幕时间窗永远等不到一次 ass 求值，于是"整句字幕不出现"（P2 实测踩坑）。
    # html 通道本身已经是 30fps 序列，fps 滤镜退化成直通，保留是为了两条通道共用一套口径。
    _vf = "fps=30," + ("ass=%s," % ass_rel if ass_rel else "") + "format=yuv420p"
    # P54：底部进度条如果没画在画布里，就在这一步补上。
    # 判断依据是 T4 落的 frames.json（hud_bar=false 才补），不是配置——配置可以中途改，
    # 帧序列已经是既成事实，按帧走才不会给"画布里本来就有的片子"再叠一条。
    _hud_note, _fc = "", None
    if meta.get("hud_bar") is False:
        try:
            import hud_overlay as _hud
            # 顺序固定：fps → 字幕 → 底线 drawbox → 滑入式进度条 → format，全部在
            # 一个 filter_complex 里走完（进度条要 overlay 两个输入，-vf 挂不下）。
            _base = "fps=30," + ("ass=%s," % ass_rel if ass_rel else "")
            # 帧宽以 frames.json 为准（配置里的 aspect 可能和实际渲出来的帧不一致）
            _sz = meta.get("size") or [_w, _h]
            # P55：条高以 frames.json 为准（画布画也用同一个数），老片没这个键就按帧高推
            _bh = int(meta.get("hud_bar_h") or 0) or _hud.bar_height(int(_sz[1]))
            _fc = _hud.bar_graph(int(_sz[0]), int(_sz[1]), total,
                                 _hud.style_of(meta.get("style")),
                                 base=_base.rstrip(","), bar_h=_bh)
            _hud_note = "进度条由合成画"
        except Exception as e:
            # 叠不上就退化成"画布里也没画、成片也没有"：片子还能看，只是少一条进度线，
            # 所以只记 warning，不让 T5 失败。
            ctx.warnings.append("T5 合成: 进度条叠不上（%s），本片底部没有进度线" % e)
    if is_html:
        # 相对路径 + cwd：和 ass= 同一个理由（盘符在 filter/输入里都要转义）
        _src = "frames/html/%05d." + _ext
        _v_in = ["-framerate", "30", "-i", _src]
    else:
        _v_in = ["-f", "concat", "-safe", "0", "-i", str(list_f)]
    _out_args = []
    if _fc:
        # 有叠层就走 filter_complex：视频取 [vout]，音频仍走 1 号输入（-af 照旧生效）
        _out_args = ["-filter_complex", _fc, "-map", "[vout]", "-map", "1:a"]
    else:
        _out_args = ["-vf", _vf]
    args = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"] + _v_in + audio_in + audio_af + [
            "-t", "%.3f" % total] + _out_args + [
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-c:a", "aac", "-b:a", "160k", "-ar", "44100",
            "-movflags", "+faststart", str(out_mp4)]
    # cwd 切到产出目录：ass= 才能用相对路径（含盘符的绝对路径要在 filter 里双重转义）
    _n0 = len(ctx.steps)
    # P60：这一步只有一个 ffmpeg 进程，没有可以数的东西 —— 只报"编码中 + 已跑多久"，
    # 不编百分比（编了也没有人能从页面上分辨真假）。
    ctx.run(name, args, timeout=1800, cwd=str(ctx.output_path), beat={
        "stage": "编码 %dx%d %s" % (_w, _h, "· 帧序列合成" if is_html else "· 图板拼接"),
        "note": "%s / %s" % (audio_note, sub_note),
    })
    _st5 = ctx.steps[_n0] if len(ctx.steps) > _n0 else None

    # ── 组装完必须验画面，不信 exit code ──────────────────────────────────
    # ffmpeg 遇到打不开的 concat 输入只打一行 "moov atom not found" 就跳过该片、
    # 仍然 exit 0（2026-12-21 实测）。所以这里按"画面到没到 total"来判，
    # 不让 T5 报 ok、也不让半成品留在 final/E01.mp4 冒充成片。
    _ok, _note = _final_ok(out_mp4, total)
    if _ok is False:
        try:
            if out_mp4.exists():
                out_mp4.unlink()      # 半成品删掉：留在 final/ 会被当成成品拿走
        except Exception:
            pass
        if _st5 is not None and _st5.get("status") in ("ok", "warn"):
            # ffmpeg 自己报了成功（exit 0），是画面不够长才暴露的：把这一步改判失败
            _st5["status"] = "fail"
            _st5["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            _st5["stderr"] = "成片不完整：%s（已删除半成品）" % _note
            ctx.errors.append("T5 合成: 成片不完整（%s）" % _note)
        elif _st5 is not None:
            # 本来就是失败/超时：保留原来的报错，只补一句画面结论
            _st5["stderr"] = ((_st5.get("stderr") or "")
                              + "；成片不完整（%s）" % _note)[:2000]
        ctx.notify()
        return

    if out_mp4.exists() and _st5 is not None and _st5.get("status") == "ok":
        _st5["stdout"] = "final/E01.mp4 (%.1f MB, %.1fs / %s, %s, %s%s)" % (
            out_mp4.stat().st_size / 1048576.0, total, _note, audio_note, sub_note,
            ("，" + _hud_note) if _hud_note else "")
        ctx.notify()


# ── 字幕是否真的烧进画面（看像素，不信 ASS 文件）──────────────────────────
def _sub_coverage(mp4, cues, band=(0.80, 1.00), step_fps=4.0, ymax_thr=160):
    """兼容旧调用：实现在 scripts/check_talk.py，P4 之后质检逻辑全部收口到那里。

    P2 踩过的坑：`ass` 排在 `fps` 之前时，整句字幕一次都不渲染，而 T5 仍报"字幕 N 条"，
    ASS 文件也好好躺着。所以自检必须看像素，不能看文件在不在。
    返回 (bad_idx_list, 采样帧数)。
    """
    r = check_talk.probe_sub_coverage(mp4, cues, band=band, step_fps=step_fps,
                                      ymax_thr=ymax_thr)
    return r.get("missing") or [], r.get("samples") or 0


# ── T6 自检 ───────────────────────────────────────────────────────────────
def _t6_check(ctx):
    """T6 = 跑一遍 check_talk：字幕覆盖率 / 音画偏差 / 静音占比 三项硬指标 + 辅助项。

    质检逻辑不写在这里：`scripts/check_talk.py` 既能被 T6 调，也能单独对任意 run 目录复检
    （`python scripts/check_talk.py <run_dir>`），避免"只有跑整条管线才能验"的死角。
    """
    name = "T6 自检"
    # 闸门必须在 _begin 之前：先 _begin 再 _skip 会留下一条"running"，
    # pipeline 收尾时把它补成 warn「任务已结束但该步骤未回传结果」，同一步出现两行。
    if _t2_dead(ctx):
        _skip(ctx, name, "T2 一句都没出声，这一步没跑（省算力，别烧一条静音片）")
        return
    st = _begin(ctx, name)
    # P60：自检要真解码采样（一条 12s 片约 6–10s），只报"在检 + 已等多久"。
    # P61：keepalive 同上——没有探针的步骤也要每秒在台账里留一行。
    _attach(ctx, st, stage="解码采样：字幕 / 音画 / 静音",
               note="一次复检调用，没有更细的进度", keepalive=True)
    try:
        rep = check_talk.run_checks(ctx.output_path, pixel=True, quiet=True)
        metrics = rep.get("metrics") or {}
        info = {
            "sentences": (metrics.get("pace") or {}).get("sentences")
            or len((_json(ctx.output_path / "voice.json") or {}).get("sentences") or []),
            "shots": (metrics.get("shots") or {}).get("count") or 0,
            "total_sec": (metrics.get("av") or {}).get("voice_sec") or 0,
            "engine": (metrics.get("pace") or {}).get("engine"),
            "mp4_bytes": (ctx.output_path / "final" / "E01.mp4").stat().st_size
            if (ctx.output_path / "final" / "E01.mp4").exists() else 0,
            "subtitles": (ctx.output_path / "final" / "E01.ass").exists(),
            # 三项核心指标原样落盘，前端直接读，不必再跑一遍 ffmpeg
            "coverage_pct": (metrics.get("coverage") or {}).get("pct"),
            "av_drift_sec": (metrics.get("av") or {}).get("drift_sec"),
            "silence_pct": round((metrics.get("silence") or {}).get("ratio") * 100, 1)
            if (metrics.get("silence") or {}).get("ratio") is not None else None,
            "silence_max_run": (metrics.get("silence") or {}).get("max_run"),
            "lufs": (metrics.get("loudness") or {}).get("lufs"),
            "tp": (metrics.get("loudness") or {}).get("tp"),
            "cps": (metrics.get("pace") or {}).get("cps"),
            # P55：底部进度条「真的在动」——画面类硬指标，和上面三项并列落盘
            "hud_verdict": (metrics.get("hud") or {}).get("verdict"),
            "hud_max_jump_px": (metrics.get("hud") or {}).get("max_jump_px"),
            "hud_jump_steps": (metrics.get("hud") or {}).get("max_jump_steps"),
            "hud_frozen_pct": (metrics.get("hud") or {}).get("frozen_pct"),
            "hud_bar_px": (metrics.get("hud") or {}).get("width_last"),
            # P87：条"长度"两个数（末帧填充率 / 推进速率）。列表行不显示，
            # 详情页和复查要用——它们回答的是"条画到哪了"，不是"条卡不卡"。
            "hud_fill_pct": (metrics.get("hud") or {}).get("fill_pct"),
            "hud_rate_ratio": (metrics.get("hud") or {}).get("rate_ratio"),
            # P87：插画降级镜数（压到最暗仍不够，已退回纯色底）
            "art_fallback_n": (metrics.get("art") or {}).get("fallback_n"),
            # 兼容 P2 的旧键：老报告/老前端还在读它
            "sub_coverage": {
                "samples": (metrics.get("coverage") or {}).get("samples"),
                "missing_cues": (metrics.get("coverage") or {}).get("missing") or [],
            },
        }
        problems = list(rep.get("problems") or [])
        for w in rep.get("warnings") or []:
            ctx.warnings.append("T6 质检: " + w)
    except Exception as e:
        problems.append("自检异常：%s" % e)
        metrics = {}

    # P159：成片体检（黑帧 / 静音段 / 音画时长差 / 低频长音）。T6 原来量的是三率
    # 一响度，所以「画面黑了半秒」「末尾 4 秒没人声」这两件事从来没人报——
    # 它们不影响覆盖率，也不影响响度，但人一放就看见了。
    # 与 codev 共用 lanes/mediacheck.py：同一套阈值，两条支路的结论才能横着比。
    try:
        _mp4 = ctx.output_path / "final" / "E01.mp4"
        if _mp4.is_file():
            import mediacheck as _mc
            _md = _mc.probe(_mp4, with_hum=True)
            # P160：单镜过短也算体检项——镜短到 1.5 秒，字幕一闪就没，人读不完。
            # 取的是 shot_plan 里那一版（这一趟真正渲的那份），不是稿子里的句子。
            try:
                _plan = _json(ctx.output_path / "shot_plan.json") or {}
                _md["shots"] = _mc.probe_shots(_plan.get("shots"), profile="talk")
            except Exception:
                pass
            _mcfg = _mc.load_cfg(profile="talk")
            _mv = _mc.judge(_md, want_voice=True, cfg=_mcfg, profile="talk")
            info["media"] = _md
            # 体检单开一份账（final_checks.json）：它认的是"这条成片此刻什么状态"，
            # 可以被单独重检刷新，而 talk_report 记的是"这一趟跑成什么样"。
            _mc.write_record(ctx.output_path, _md, _mv, _mcfg, profile="talk")
            for _x in _mv["problems"]:
                if _x not in problems:
                    problems.append(_x)
            for _x in _mv["warnings"]:
                ctx.warnings.append("T6 体检: " + _x)
    except Exception as e:          # noqa: BLE001 - 体检是收尾项，不该改写 T6 的结论
        ctx.warnings.append("T6 体检没跑成：%s" % str(e)[:120])

    report = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "info": info,
              "metrics": metrics, "problems": problems, "ok": not problems}
    try:
        # P57：原子写（详情页/复检脚本都会读它，半截 JSON 会让"质检结论"凭空消失）
        publish.atomic_write_json(ctx.output_path / "talk_report.json", report)
    except Exception:
        pass

    if problems:
        _end(ctx, st, "warn", stdout=json.dumps(info, ensure_ascii=False),
             stderr="；".join(problems))
    else:
        _end(ctx, st, "ok", stdout=json.dumps(info, ensure_ascii=False))


# ── 运行快照（P14）────────────────────────────────────────────────────────
# 详情页原来直接读 voice.json / shot_plan.json / talk_report.json —— 那是"目录当前状态"。
# 续跑/复用是同一个目录接着写，于是打开上一条任务会看到后来那次的句子和时长。
# 每步跑完把"这一次的数"写进 <out>/.snapshots/<jid>.json，详情优先读它。
_STEP_KEY = {"T1": "t1", "T2": "t2", "T3": "t3", "T3.5": "t35",
             "T4": "t4", "T5": "t5", "T6": "t6"}
_SNAP_ROWS = 300
# 快照里最多记多少字原始稿：够重跑（一集口播通常几百字），又不会把快照写成几 MB
_REQ_TEXT_MAX = 200000          # 句子/分镜各留多少行：够看全一条 40s 片，也不至于把快照撑到 MB


def _shot_image(out, sid):
    """帧图优先（烧了字幕），没有就用图板原图。"""
    for sub in ("frames", "boards"):
        p = Path(out) / sub / (str(sid) + ".png")
        if p.is_file():
            return p
    return None


def _view_from_disk(out):
    """目录现状 → 详情页要的结构（和快照里存的结构一致，前端只需要认一套）。"""
    out = Path(out)
    voice = _snap.json_or_empty(out / "voice.json")
    plan = _snap.json_or_empty(out / "shot_plan.json")
    rep = _snap.json_or_empty(out / "talk_report.json")
    metrics = rep.get("metrics") or {}
    info = rep.get("info") or {}

    shots = []
    for sh in (plan.get("shots") or []):
        sid = str(sh.get("id") or "")
        img = _shot_image(out, sid)
        shots.append({
            "id": sid,
            "prop": sh.get("prop") or "",
            "board": sh.get("board") or "",
            "in": float(sh.get("in") or 0),
            "out": float(sh.get("out") or 0),
            "dur": float(sh.get("dur") or 0),
            "from_sentence": sh.get("from_sentence") or 0,
            "to_sentence": sh.get("to_sentence") or 0,
            "effects": sh.get("effects") or [],
            "image_rel": str(img.relative_to(out)).replace("\\", "/") if img else "",
        })

    def shots_of(idx):
        return [x["id"] for x in shots
                if int(x["from_sentence"] or 0) <= idx <= int(x["to_sentence"] or 0)]

    sentences = []
    for n in (voice.get("sentences") or []):
        i = int(n.get("i") or 0)
        sentences.append({
            "i": i,
            "text": n.get("text") or "",
            "start": float(n.get("start") or 0),
            "end": float(n.get("end") or 0),
            "dur": float(n.get("dur") or 0),
            "chars": n.get("chars") or len(n.get("text") or ""),
            "silent": bool(n.get("silent")),
            "shots": shots_of(i),
        })

    mp4 = out / "final" / "E01.mp4"
    # P159：背景层账。T4 早就会把 `art/<镜号>.png` 贴到版式下面（P84），压暗与对比度
    # 也是自适应（P86），但「这一版几镜带图」只落在 frames/t4.json 里，页面从来没提过。
    # 后果是没放素材的片子看着"本来就该这么素"，人也就不知道把图放进去画面就有场景。
    _t4 = _snap.json_or_empty(out / "frames" / "t4.json") or {}
    _t4c = _t4.get("child") or {}
    _art = {"n": _t4c.get("art_n"), "shots": len(shots or []),
            "fallback": _t4c.get("art_fallback_n"),
            "mode": _t4.get("mode") or ""}
    checks = {
        "ok": rep.get("ok"),
        "problems": rep.get("problems") or [],
        "warnings": rep.get("warnings") or [],
        "coverage_pct": (metrics.get("coverage") or {}).get("pct"),
        "missing_cues": (metrics.get("coverage") or {}).get("missing") or [],
        "av_drift_sec": (metrics.get("av") or {}).get("drift_sec"),
        "av_tolerance": (metrics.get("av") or {}).get("tolerance"),
        "silence_pct": round((metrics.get("silence") or {}).get("ratio") * 100, 1)
        if (metrics.get("silence") or {}).get("ratio") is not None else None,
        "silence_max_run": (metrics.get("silence") or {}).get("max_run"),
        "lufs": (metrics.get("loudness") or {}).get("lufs"),
        "tp": (metrics.get("loudness") or {}).get("tp"),
        "cps": (metrics.get("pace") or {}).get("cps"),
        # P159 成片体检：这几格由 lanes/mediacheck.py 落在 info.media 里。
        # 前端只读这些平面字段，不必自己再钻 media 的嵌套；spans 留给详情展开。
        "media": (info.get("media") or None),
        "black_longest": ((info.get("media") or {}).get("black") or {}).get("longest"),
        "black_total": ((info.get("media") or {}).get("black") or {}).get("total"),
        "hum": ((info.get("media") or {}).get("hum") or {}).get("hum"),
        "zcr": ((info.get("media") or {}).get("hum") or {}).get("zcr"),
        "av_track_diff": (info.get("media") or {}).get("av_diff"),
        # P159 背景层：几镜贴了插画底（0/n = 这一版是纯色底，不是画风问题，是没放素材）
        "art": _art,
        "shots": metrics.get("shots"),
        "at": rep.get("at") or "",
    }
    return {
        "voice": {
            "engine": voice.get("engine") or "",
            "voice": voice.get("voice") or "",
            "rate": voice.get("rate") or "",
            "gap": voice.get("gap") or 0,
            "total_sec": voice.get("total_sec") or 0,
            "concat_drift": voice.get("concat_drift") or 0,
            "cps": voice.get("cps"),
            "silent_count": voice.get("silent_count") or 0,
        },
        "plan": {
            "ar": plan.get("ar") or "",
            "style_set": plan.get("style_set") or "",
            "min_shot": plan.get("min_shot") or 0,
            "max_shot": plan.get("max_shot") or 0,
            "total_sec": plan.get("total_sec") or 0,
        },
        "narration": {
            "chars": _snap.json_or_empty(out / "narration.json").get("chars") or 0,
            "count": len(_snap.json_or_empty(out / "narration.json").get("sentences") or []),
        },
        "sentences": sentences,
        "shots": shots,
        "checks": checks,
        "report": {
            "at": rep.get("at") or "",
            "ok": rep.get("ok"),
            "problems": rep.get("problems") or [],
            "warnings": rep.get("warnings") or [],
            "info": info,
        },
        "final": {
            "mp4_bytes": mp4.stat().st_size if mp4.is_file() else 0,
            "ass": (out / "final" / "E01.ass").is_file(),
            "duration": info.get("total_sec") or voice.get("total_sec") or 0,
        },
    }


def _step_durs(steps):
    """这次运行每步花了多久（秒）→ {"t1": 8.0, ...}；跳过的不记（P26）。"""
    out = {}
    for st in (steps or []):
        if not isinstance(st, dict):
            continue
        key = _STEP_KEY.get(str(st.get("name") or "").split(" ")[0])
        if not key or st.get("status") in ("skip", "cancelled"):
            continue
        a, b = st.get("started_at"), st.get("finished_at")
        if not (a and b):
            continue
        try:
            d = (time.mktime(time.strptime(str(b), "%Y-%m-%d %H:%M:%S"))
                 - time.mktime(time.strptime(str(a), "%Y-%m-%d %H:%M:%S")))
        except Exception:
            continue
        out[key] = max(0.0, round(float(d), 1))
    return out


def _snap_flush(ctx):
    """把这一次跑出来的数并进快照。任何异常都吞掉——它坏了不能影响出片。"""
    try:
        out = Path(ctx.output_path)
        v = _view_from_disk(out)
        marks, notes = {}, {}
        for st in (getattr(ctx, "steps", None) or []):
            key = _STEP_KEY.get(str(st.get("name") or "").split(" ")[0])
            if not key:
                continue
            marks[key] = st.get("status") or ""
            brief = (st.get("stderr") or st.get("stdout") or "").strip()
            if brief:
                notes[key] = brief.replace("\n", " ")[:160]
        head = ""
        for sn in v["sentences"][:1]:
            head = (sn.get("text") or "")[:28]
        steps = getattr(ctx, "steps", None) or [{}]
        # 「这条是拿什么参数跑的」——重跑/对照要靠它，所以连原始文本一起记
        req = {}
        for k in ("aspect_ratio", "talk_render", "talk_baseline", "talk_engine",
                  "talk_voice", "talk_rate", "talk_gap", "talk_min_shot",
                  "talk_max_shot", "talk_motion", "talk_style", "talk_shot",
                  # 镜头配方（P32）：详情页/续跑要能回答"这条到底用了哪套镜头"
                  "talk_recipe", "talk_zoom", "talk_dir"):
            val = _cfg(ctx, k, "")
            req[k] = "" if val is None else str(val)
        req["talk_force"] = bool(_force(ctx))     # 这一条是不是"忽略产物重算"（P19）
        req["talk_force_step"] = _force_step(ctx)  # P24：只点了某一步重跑时记下来
        txt = getattr(ctx, "text", "") or ""
        if txt:
            req["text"] = txt[:_REQ_TEXT_MAX]
        part = {
            "req": req,
            "narration": v["narration"],
            "voice": v["voice"],
            "plan": v["plan"],
            "sentences": v["sentences"][:_SNAP_ROWS],
            "shots": v["shots"][:_SNAP_ROWS],
            "checks": v["checks"],
            "report": v["report"],
            "final": v["final"],
            "marks": marks,
            "notes": notes,
            "durs": _step_durs(steps),
            "run": {"shots": len(v["shots"]), "total_sec": v["final"]["duration"] or 0,
                    "note": head},
        }
        _snap.merge(out, getattr(ctx, "job_id", ""), part, lane="talk",
                    started_at=(steps[0] or {}).get("started_at") or "",
                    resume=bool(getattr(ctx, "resume", False)))
    except Exception:
        pass


def step_marks(steps):
    """job.steps → {"t1": "ok", "t2": "cancelled"}。

    快照里只记到"跑完/跳过"的那几步；取消/超时是运行时在外面补的半步，
    要拿 job 当前的 steps 覆盖一遍，详情才不会把"取消"说成"没记录"。
    """
    marks = {}
    for st in (steps or []):
        key = _STEP_KEY.get(str(st.get("name") or "").split(" ")[0])
        if key:
            marks[key] = st.get("status") or ""
    return marks


def load_talk_view(out_dir, jid, limit=8):
    """详情页数据源：本条 job 的快照 > 目录现状。

    返回 {"voice","plan","narration","sentences","shots","checks","report","final",
          "snapshot","runs","marks","notes"}；`shots[].image` 是绝对路径（没有图就是空串）。
    """
    out = Path(out_dir)
    snapdoc = _snap.read_snap(out, jid)
    used = bool(snapdoc.get("_snapshot"))
    if used:
        view = {
            "voice": snapdoc.get("voice") or {},
            "plan": snapdoc.get("plan") or {},
            "narration": snapdoc.get("narration") or {},
            "sentences": snapdoc.get("sentences") or [],
            "shots": snapdoc.get("shots") or [],
            "checks": snapdoc.get("checks") or {},
            "report": snapdoc.get("report") or {},
            "final": snapdoc.get("final") or {},
            "req": snapdoc.get("req") or {},
        }
    else:
        view = _view_from_disk(out)

    shots = []
    for sh in view["shots"]:
        img = ""
        rel = sh.get("image_rel") or ""
        if rel:
            p = out / rel
            if p.is_file():
                img = str(p)
        elif sh.get("id"):
            p2 = _shot_image(out, sh["id"])
            img = str(p2) if p2 else ""
        row = {k: sh.get(k) for k in ("id", "prop", "board", "in", "out", "dur",
                                      "from_sentence", "to_sentence", "effects")}
        row["image"] = img
        shots.append(row)
    view["shots"] = shots
    view["snapshot"] = used
    view.setdefault("req", {})
    view["marks"] = snapdoc.get("marks") or {}
    view["notes"] = snapdoc.get("notes") or {}
    view["runs"] = _snap.runs(out, current=jid, limit=limit)
    # 和"这个目录上一次跑"比一比：改稿到底有没有用，一屏看得出来
    try:
        prev = _snap.prev_run(out, current=jid, limit=limit)
        if prev:
            cur = {
                "sentences": len(view.get("sentences") or []),
                "shots": len(view.get("shots") or []),
                "total_sec": float((view.get("voice") or {}).get("total_sec") or 0)
                or float((view.get("plan") or {}).get("total_sec") or 0),
                "mp4_bytes": int((view.get("final") or {}).get("bytes")
                                 or (view.get("final") or {}).get("mp4_bytes") or 0),
            }
            view["diff"] = _snap.diff(_snap.read_snap(out, prev["id"]), cur)
            view["diff"]["prev_jid"] = prev["id"]
        else:
            view["diff"] = {}
    except Exception:
        view["diff"] = {}
    return view


TALK_PIPELINE = [
    # 支路不使用 gate：stage_plan 对它无意义，Step.should_run 恒真
    Step("T1 口播稿", _t1_narration),
    Step("T2 语音轨", _t2_voice),
    Step("T3 图形编排", _t3_plan),
    Step("T3.5 稿声对齐", _t35_align),
    Step("T4 图板渲染", _t4_boards),
    Step("T5 合成", _t5_assemble),
    Step("T6 自检", _t6_check),
]


# ── 交付自检（替代 drama 的 artifact_checks，避免"缺 board"误报）────────────
def checks_talk(steps, output_path, include_delivery=False):
    out = Path(output_path)
    # 取消/失败的任务不该再被"交付不完整"追着骂：那不是缺陷，是用户按了停止
    if any(s.get("status") in ("cancelled", "timeout") for s in (steps or [])):
        steps.append({"name": "交付自检(口播)", "status": "skip",
                      "stderr": "任务已取消，不判交付完整度"})
        return
    # P29：全静音主动停在 T2，后面本来就没烧——这时再报"缺成片/缺 frames"是复读失败原因
    if any(str(s.get("name") or "").startswith("T2") and s.get("status") == "fail"
           for s in (steps or [])):
        steps.append({"name": "交付自检(口播)", "status": "skip",
                      "stderr": "T2 一句都没出声，后面没烧，不判交付完整度（原因见 T2）"})
        return
    problems = []
    mp4 = out / "final" / "E01.mp4"
    if not mp4.exists():
        problems.append("缺 final/E01.mp4")
    for f in ("narration.json", "voice.json", "shot_plan.json"):
        if not (out / f).exists():
            problems.append("缺 %s" % f)
    # P59：对齐是增强项，缺了不算缺产物；但"对齐跑过且失败"必须说出来——
    # 否则字幕会静悄悄回落到按字数断行，用户只看到"这版字幕又变难看了"。
    try:
        _adoc = _json(out / "align.json") if (out / "align.json").exists() else None
        if isinstance(_adoc, dict) and _adoc.get("ok") is False:
            problems.append("稿声对齐没成：%s" % str(_adoc.get("why") or "")[:80])
    except Exception:
        pass
    # 产物齐了不等于片子能用：T6 的硬指标不通过时，交付结论必须跟着降级，
    # 否则"字幕没烧进画面/成片没声音"会被一行"产物齐全"盖过去。
    rep = {}
    try:
        rep = _json(out / "talk_report.json")
    except Exception:
        rep = {}
    if rep.get("ok") is False:
        bad = rep.get("problems") or []
        problems.append("质检未通过：" + ("；".join(str(x) for x in bad[:3]) or "见 talk_report.json"))
    if problems:
        steps.append({"name": "交付自检(口播)", "status": "warn",
                      "stderr": "；".join(problems)})
    else:
        steps.append({"name": "交付自检(口播)", "status": "ok",
                      "stdout": "口播产物齐全"})


