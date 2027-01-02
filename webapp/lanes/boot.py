#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P42：把「启动到 C1」那几秒拆开，并在服务起来时预热一次。

为什么要有它：P39 的时间账把「任务开始 → 第一条步骤开始」整块叫 boot，
实测 1–7s（首启偶发 80s）。一整块的数字等于没数字——它既可能是建目录慢，
也可能是导入支路慢，还可能是调度排队。这里把这段按真实阶段记成毫秒，落到
产出目录的 `.boot.json`，时间账直接读它，把那一块摊成子项。

精度诚实：步骤时间戳只到秒（boot 是 ±1s 的量级），而这里的子项是毫秒；
所以只在"有 trace 文件"时展示子项，且明确标出「取任务前」这一项——
它才是 DDL 写库 + 线程启动 + 等锁的那一段，剩下的都在我们代码里。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

BOOT_FILE = ".boot.json"

# 阶段名 → 中文（顺序即展示顺序）
_PHASES = [
    ("import", "导入支路"),
    ("dirs", "建目录"),
    ("input", "落 input.txt"),
    ("manifest", "写 run 身份证"),
    ("checks", "装载检查项"),
    ("steps", "装载步骤表"),
    ("marker", "写 .lane"),
]

# 「取任务前」还能再摊：建任务+落库 / 起线程 / 线程真正开跑 / 排队等名额 / 参数快照
# （顺序即时间顺序；t_thread 缺失时退回 P42 的两段式）
_PRE_PHASES = [
    ("task_to_presave", "参数与查重"),
    ("presave_to_saved", "落库入列"),
    ("task_to_saved", "建任务+落库"),
    ("save_to_thread", "起线程"),
    ("thread_to_entry", "线程起步"),
    ("thread_start", "起线程"),
    ("queue_wait", "排队等名额"),
    ("cfg", "参数快照"),
]


def _sec_text(ms):
    ms = float(ms or 0)
    return "%dms" % int(round(ms)) if ms < 1000 else "%.1fs" % (ms / 1000.0)


def _submit_brief(rec):
    """提交期十段 → 「体检 0.9s / 落库 1ms」。失败就当没有（不许因此不显示其它子项）。"""
    try:
        import submit_timing as _stm
        return _stm.brief(rec, min_ms=100, max_parts=3)
    except Exception:
        return ""


class BootTrace:
    """阶段计时器。lap() 记一段的毫秒数，同名的段会累加（重入不丢）。

    t0 是进入本函数（run_lane）的时刻，**不是**任务开始时刻：任务开始到进入这里
    的那一段（写库、起线程、等锁）由 pre_entry_ms 单独记，免得混进"导入支路"里。
    marks 是调度侧打的时间戳（handlers_jobs.run_job 里），用来把 pre_entry 再摊开。
    """

    def __init__(self, job_start=None, entry=None, marks=None):
        self.t0 = float(entry if entry is not None else time.time())
        self.pre_entry_ms = (round((self.t0 - float(job_start)) * 1000.0, 1)
                             if job_start else None)
        self.job_start = float(job_start) if job_start else None
        self.marks = dict(marks or {})
        self.parts = {}
        self._t = self.t0

    def _pre_marks_ms(self):
        """把调度时间戳折成「进入 run_lane 之前」的几段毫秒。缺的不编。"""
        m = self.marks
        out = {}
        t_create = m.get("t_create") or self.job_start
        t_saved = m.get("t_saved")
        t_thread = m.get("t_thread")
        t_entry, t_slot, t_call = m.get("t_entry"), m.get("t_slot"), m.get("t_call")
        if t_thread and t_create:
            # 三段式：任务创建 → 落库入列 → 线程起来 → 线程第一行
            t_pre = m.get("t_presave")
            if t_pre and t_saved:
                out["task_to_presave"] = round((float(t_pre) - t_create) * 1000.0, 1)
                out["presave_to_saved"] = round((float(t_saved) - float(t_pre)) * 1000.0, 1)
            elif t_saved:
                out["task_to_saved"] = round((float(t_saved) - t_create) * 1000.0, 1)
            if t_saved and t_thread:
                out["save_to_thread"] = round((float(t_thread) - float(t_saved)) * 1000.0, 1)
            if t_entry:
                out["thread_to_entry"] = round((float(t_entry) - float(t_thread)) * 1000.0, 1)
        elif self.job_start and t_entry:
            out["thread_start"] = round((float(t_entry) - self.job_start) * 1000.0, 1)
        if t_entry and t_slot:
            out["queue_wait"] = round((float(t_slot) - float(t_entry)) * 1000.0, 1)
        if t_slot and t_call:
            out["cfg"] = round((float(t_call) - float(t_slot)) * 1000.0, 1)
        return out

    def lap(self, key):
        now = time.time()
        self.parts[key] = round(self.parts.get(key, 0.0) + (now - self._t) * 1000.0, 1)
        self._t = now
        return self.parts[key]

    def since_start_ms(self):
        return round((time.time() - self.t0) * 1000.0, 1)

    def dump(self, path, **extra):
        data = {"at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "phases_ms": dict(self.parts),
                "from_entry_ms": self.since_start_ms(),
                "pre_entry_ms": self.pre_entry_ms,
                "pre_marks_ms": self._pre_marks_ms()}
        data.update(extra)
        try:
            p = Path(path) / BOOT_FILE
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        except Exception:
            return {}
        return data


def read_boot(output_dir):
    """读产出目录里的 .boot.json。没有/坏了都返回 {}（时间账不许因此报错）。"""
    try:
        p = Path(output_dir) / BOOT_FILE
        if not p.is_file():
            return {}
        d = json.loads(p.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def breakdown(boot, total_sec, submit=None):
    """把 .boot.json 摊成一句话，给时间账的 note 用。

    total_sec 是时间账算出来的 boot（整秒，±1s）。子项之和与它对不上时不硬凑，
    直接把「取任务前」按差值倒推出来并标注，绝不编一个好看的数字。

    P45：`submit` 是产出目录里 `.submit.json` 的内容（提交期十段）。给了就用它
    替掉 P43 那三段粗口径——同一段时间，细的那份永远更能说明问题；两份都缺
    时间戳时照旧退回粗略的一句，不编。
    """
    if not boot or not boot.get("phases_ms"):
        return ""
    ph = boot["phases_ms"]
    bits = []
    for key, label in _PHASES:
        # 100ms 以下算噪声：写成"0.0s"只会让人以为这一步白占了位置
        if key in ph and ph[key] >= 100:
            bits.append("%s %.1fs" % (label, ph[key] / 1000.0))
    # 入口之后到 context 交给 Runner 的部分都记在 from_entry_ms / phases 里，
    # 剩下的差额只可能发生在进入 run_lane 之前（写库、起线程、等锁）。
    inside = float(boot.get("from_entry_ms") or 0) / 1000.0
    pre = boot.get("pre_entry_ms")
    marks = boot.get("pre_marks_ms") or {}
    if pre is not None:
        # P45：提交期明细优先。同一段时间（进入 run_lane 之前）被切得更细，
        # 就不要再拿三段粗口径盖住它。
        _seg = _submit_brief(submit) if (submit and submit.get("ms")) else ""
        if _seg:
            bits.insert(0, "提交期 %s → %s" % (_sec_text(pre), _seg))
            _sub_total = submit.get("total_ms")
            if _sub_total is not None:
                _gap = float(pre) / 1000.0 - float(_sub_total) / 1000.0
                if _gap >= 0.3:
                    # 两份证据对不上就如实说：还有一段没被提交期计时覆盖
                    bits.append("取任务前其它 %.1fs" % _gap)
        elif marks:
            shown = 0.0
            for key, label in _PRE_PHASES:
                if marks.get(key) is None:
                    continue
                v = float(marks[key]) / 1000.0
                shown += v
                if v >= 0.2:
                    bits.append("%s %.1fs" % (label, v))
            rest = float(pre) / 1000.0 - shown
            if rest >= 0.3:
                bits.append("其它 %.1fs" % rest)
            if not any(k in marks for k, _ in _PRE_PHASES):
                bits.insert(0, "取任务前 %.1fs（写库/起线程/等锁）" % (float(pre) / 1000.0))
        else:
            bits.insert(0, "取任务前 %.1fs（写库/起线程/等锁）" % (float(pre) / 1000.0))
        if not bits and float(pre) >= 100.0:
            # P46：各子项都不到 100ms 的展示阈值时，也别把这一行留空——
            # 有 pre_entry 就说明「进入 run_lane 之前」确实花了这点时间。
            bits.insert(0, "取任务前 %s（写库/起线程/等锁）" % _sec_text(pre))
    else:
        gap = float(total_sec or 0) - inside
        if gap >= 1.0:
            bits.insert(0, "取任务前 %.1fs（写库/起线程/等锁）" % gap)
        elif gap < -0.5:
            # 子项比整秒还长：只有一种原因——步骤时间戳落在秒边界上，整秒取整吃亏。
            bits.append("（整秒取整把这一步算小了）")
    if not bits:
        return ""
    return " / ".join(bits)


# ── 预热 ──────────────────────────────────────────────────────────────
# 目的只有一个：把"新进程第一次导入模块 / 第一次跑 ffprobe/ffmpeg"的
# 冷成本挪到服务启动时（那时反正没人用），别让第一条任务替它买单。
_WARM = {"state": "idle", "ms": 0, "at": "", "err": "", "detail": {},
         "step": "", "wait": "", "step_at": 0.0}
_WARM_LOCK = threading.Lock()

# P194：预热的四步（加上线程开始前那步 env，共五步）。页面在 `running` 时就有话可说，
# 而不是只能显示一句「正在预热…」干等 3–14 秒 —— 那 14 秒里人分不清"在干活"和"卡死了"。
_WARM_STEPS = ("env", "import", "voice", "render", "probe", "encode")


def warm_state():
    with _WARM_LOCK:
        return dict(_WARM)


def _warm_step(name):
    """记下"现在到哪一步"，并清掉上一次的等待标记。"""
    with _WARM_LOCK:
        _WARM["step"] = name
        _WARM["wait"] = ""
        _WARM["step_at"] = time.time()


def _warm_wait(tag):
    """P168 那道门让路时标一下（`wait` 非空 = 正在等页面安静），页面据此换一句人话。"""
    with _WARM_LOCK:
        _WARM["wait"] = tag
        _WARM["step_at"] = time.time()


def warm_snapshot():
    """P49：预热状态的精简版，跟着任务落进 `.submit.json`。

    为什么要落盘而不是"打开页面时问当前进程"：任务的冷热是**那一进程**的事实。
    服务重启后当前进程可能已经预热过，再去解释一条十分钟前冷跑的提交，就会说出
    「已预热，只花 1ms」——而那条任务明明是 941ms。证据得跟着任务走。
    """
    st = warm_state()
    det = st.get("detail") or {}
    v = det.get("voice") or {}
    out = {"state": st.get("state") or "", "at": st.get("at") or "",
           "ms": st.get("ms") or 0}
    if "voice_ms" in det:
        out["voice_ms"] = det.get("voice_ms")
        out["voice"] = {"talk_ms": v.get("talk_ms"), "probe_ms": v.get("probe_ms"),
                        "ok": v.get("ok"), "msg": v.get("msg") or ""}
    if "render_ms" in det:
        out["render_ms"] = det.get("render_ms")
    if st.get("err"):
        out["err"] = str(st.get("err"))[:200]
    return out



def warm_voice():
    """P48：把口播支路的「语音探测」冷成本搬到服务启动时。

    为什么值得单列：talk 的提交前检查会 `import voice_track` 再跑
    `_ensure_edge_tts()`（它内部还会"补用户级 site-packages 再试一次"）。
    实测首次 ≈1.5s（import 808ms + 探测 1988ms 里的重叠部分），被别的任务抢 CPU
    时墙钟到过 31s；而同一条支路第二次提交只要 1.6ms——这笔钱每条支路只该付一次，
    付在服务启动（没人用）比付在用户点「生成」的那一刻合理得多。

    这里连 `lanes.talk` 一起导入：handlers 里 `from lanes.talk import voice_status`
    本身也要拉 talk_core / check_talk / pipeline，只预热 voice_track 是白付一半。
    """
    t0 = time.time()
    detail = {}
    try:
        t1 = time.time()
        from lanes import talk as _talk      # noqa: F401  顺带把 talk 的依赖拉进来
        detail["talk_ms"] = round((time.time() - t1) * 1000.0, 1)
        t2 = time.time()
        st = _talk.voice_status("edge-tts", "") if hasattr(_talk, "voice_status") else (True, "")
        detail["probe_ms"] = round((time.time() - t2) * 1000.0, 1)
        detail["ok"] = bool(st[0]) if isinstance(st, tuple) else True
        detail["msg"] = str(st[1])[:80] if isinstance(st, tuple) else ""
    except Exception as e:
        detail["err"] = str(e)[:200]
    return round((time.time() - t0) * 1000.0, 1), detail


def warm_render():
    """P50：口播图板渲染要用的两件大件（numpy / PIL）也在启动时导入。

    依据是 P49 的冷成本盘点：`import numpy` 389ms + `import PIL` 118ms，而预热（quick）
    跑完这两个模块仍没导入 —— 于是**每个口播任务**第一次走到 T4 图板渲染都要现付一次
    ~0.5s。导入它们不算"碰 ffmpeg"，所以 quick 模式也照付：quick 的定义是"不跑外部
    进程"，不是"只导入语音"。

    同样只记不抛：装不上 PIL/numpy 是环境问题，不该把服务启动带崩（图板渲染那里
    本来就有自己的降级与报错）。
    """
    t0 = time.time()
    detail = {}
    try:
        t1 = time.time()
        import numpy  # noqa: F401
        detail["numpy_ms"] = round((time.time() - t1) * 1000.0, 1)
        t2 = time.time()
        from PIL import Image, ImageDraw, ImageFont  # noqa: F401
        detail["pil_ms"] = round((time.time() - t2) * 1000.0, 1)
        detail["ok"] = True
        detail["versions"] = {"numpy": getattr(numpy, "__version__", ""),
                              "PIL": getattr(Image, "__version__", "")}
    except Exception as e:
        detail["err"] = str(e)[:200]
    return round((time.time() - t0) * 1000.0, 1), detail


def warm_once(ffprobe=None, ffmpeg=None, quick=False, gate=None):
    """跑一遍冷启动路径：导入支路模块 → 语音探测 → 图板大件 → 探一次源片 → 编一段 0.2s 的空片。

    quick=True 只做导入与探测，不碰 ffmpeg（单测用）。
    gate=P168：每一步之间问一句"页面现在安静吗"，不安静就先等
    （不传就是老行为，单测与旧调用不受影响）。
    """
    def _gate(tag):
        if gate is None:
            return
        _warm_wait(tag)
        try:
            gate(idle=2.0, cap=20.0, tag=tag)
        except Exception:
            pass
        finally:
            _warm_wait("")

    t0 = time.time()
    detail = {}
    err = ""
    try:
        _warm_step("import")
        from lanes import registry                      # noqa: F401
        _ = registry.checks_for("cut")
        from lanes import cut as CUT
        detail["import_ms"] = round((time.time() - t0) * 1000.0, 1)
        # P48：口播的语音探测也在这里付掉（失败不影响服务，记在 detail 里）
        _warm_step("voice")
        _gate("warm-voice")
        vms, vdet = warm_voice()
        detail["voice_ms"] = vms
        detail["voice"] = vdet
        # P50：图板渲染要用的 numpy / PIL（P49 盘点出来的第二笔）
        _warm_step("render")
        _gate("warm-render")
        rms, rdet = warm_render()
        detail["render_ms"] = rms
        detail["render"] = rdet
        if not quick:
            _warm_step("probe")
            _gate("warm-probe")
            exe = ffmpeg or CUT._exe("ffmpeg")
            prb = ffprobe or CUT._exe("ffprobe")
            _warm_step("encode")
            _gate("warm-encode")
            t1 = time.time()
            subprocess.run([prb, "-version"], capture_output=True, timeout=120)
            detail["probe_ms"] = round((time.time() - t1) * 1000.0, 1)
            t2 = time.time()
            tmp = Path(os.environ.get("TEMP") or ".") / ("_lanes_warm_%d.mp4" % os.getpid())
            r = subprocess.run([exe, "-y", "-v", "error", "-f", "lavfi",
                                "-i", "color=c=black:s=64x64:r=30:d=0.2",
                                "-c:v", "libx264", "-preset", "veryfast",
                                "-pix_fmt", "yuv420p", str(tmp)],
                               capture_output=True, timeout=180)
            detail["encode_ms"] = round((time.time() - t2) * 1000.0, 1)
            if r.returncode != 0:
                err = "预热编码退回 %d" % r.returncode
            try:
                tmp.unlink()
            except Exception:
                pass
    except Exception as e:
        err = str(e)[:300]
    ms = round((time.time() - t0) * 1000.0, 1)
    with _WARM_LOCK:
        _WARM.update({"state": "done" if not err else "fail", "ms": ms,
                      "at": time.strftime("%Y-%m-%d %H:%M:%S"), "err": err,
                      "detail": detail, "step": "", "wait": "",
                      "step_at": time.time()})
    return warm_state()


def start_warmup(delay=0.0, log_path=None, gate=None):
    """起一个后台线程预热。失败只记日志，绝不影响服务可用性。

    gate=P168：把"页面有没有人在用"问进去，每步之间让一次路。
    """

    def _run():
        try:
            if delay:
                time.sleep(delay)
            # P194：故障注入。预热失败这条路（页面那格显示「✗ 预热失败 …」）原来只在单测里
            # 断言过文本，真机上一次都没看过 —— 要制造一次真失败得磁盘满或权限不对，不可控。
            # 所以给一个只在验证时用的开关：设 LANES_WARM_FAULT=1 时线程第一步就抛，
            # 用来把 fail 分支和文案在真机上验一遍。不设 = 零影响（默认走的还是原路）。
            if str(os.environ.get("LANES_WARM_FAULT") or "") in ("1", "true", "yes"):
                raise RuntimeError("故障注入：LANES_WARM_FAULT 已开（只为验证页面 fail 分支）")
            # 先刷 run.json 的环境快照（git/版本/skills）：这一步只写便宜的那半张，
            # 之后第一条任务不必在开跑前现算，重的那半在后台慢慢补。
            env_note = ""
            try:
                import run_manifest as _rm
                env_note = str(_rm.prime_env_cache())
            except Exception as e:
                env_note = "skip:%s" % str(e)[:80]
            st = warm_once(gate=gate)
            if log_path:
                try:
                    with open(log_path, "a", encoding="utf-8") as f:
                        f.write("%s\t预热 %s\t%.0fms\t%s\tenv=%s\n"
                                % (time.strftime("%Y-%m-%d %H:%M:%S"), st["state"],
                                   st["ms"], json.dumps(st["detail"], ensure_ascii=False),
                                   env_note))
                except Exception:
                    pass
            print("   ⓘ 预热完成：%s %.0fms（env %s）" % (st["state"], st["ms"], env_note))
        except Exception as e:
            # P193：原来这里是 `pass` —— 横幅抛异常（磁盘满、权限、编码）时状态会**永远停在
            # running**，页面那头就是"一直显示正在预热"，而 logs 里连一行都没有。
            # 异常必须落地成 fail，让按钮那格说得出话。
            with _WARM_LOCK:
                _WARM.update({"state": "fail", "ms": 0,
                              "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                              "err": "预热线程异常：%s" % str(e)[:200]})
            print("   ⚠ 预热线程异常：%s" % str(e)[:200])

    # P193：先把状态置 running 再起线程。反过来的话，一个跑得极快的预热
    # （缓存全命中时 3.9 秒）可能已经写完 done，主线程再把 state 覆盖回 running，
    # 于是永远停在"正在预热"。delay=0 时这个窗口真实存在。
    with _WARM_LOCK:
        _WARM["state"] = "running"
        _WARM["step"] = "env"
        _WARM["wait"] = ""
        _WARM["step_at"] = time.time()
    t = threading.Thread(target=_run, name="lanes-warmup", daemon=True)
    t.start()
    return t
