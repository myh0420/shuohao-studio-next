#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""media.base — 媒体原语层的公共底座。

三条支路（talk / persona / reverse）都在这层上面做时序剪辑、音画校准、字幕、
画幅适配。这一层只做三件事，别的都不做：

1. **统一的返回模型**（MediaResult）：ok / output / meta / warning / error / raw_cmd。
   raw_cmd 是必须项而不是调试残留——详情页要能把命令原样展开给用户看。
2. **统一的前置校验**：源文件在不在、out 目录能不能写、参数范围合不合理。
   校验不过就直接 fail，绝不让 ffmpeg 带着坏参数跑一遍再说"失败"。
3. **统一的后置校验**：产出必须能被 ffprobe 读出来，时长/音轨要对得上。

刻意不做的事（写在这里是为了防止后来的人好心加进去）：
* 不建线程池、不持信号量 —— 并发由调用方（talk 的 _chrome_sem/_clip_sem）管，
  这里自己起池会和渲染抢核、和 handlers_jobs 的 FIFO 打架。
* 不做格式转换网关 —— 只处理"已经生成好的素材"的时序与音画。
* 不往磁盘写日志 —— 结果回给调用方，由任务系统统一落盘。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_TIMEOUT = 300


# ── 可执行文件 ────────────────────────────────────────────────────────────
# P166：which 结果按（环境变量值, 名字）缓存在进程里，别每次调用都重新遍历 PATH。
#
# 为什么这一条是必须的，不是"顺手优化"：
# Windows 上 `shutil.which("ffprobe")` 会把 PATH 里每个目录 × PATHEXT 里每个扩展名
# 都 `os.access` 一遍（本机实测 7756 次 exists，一次 which 1.1 秒 —— 项目在机械盘，
# 单次 exists 1 毫秒）。2026-12-31 实测：一次 `/api/job/<id>/talk` 明细请求里
# `ffprobe_exe()` 被调 5 次、`ffmpeg_exe()` 被调 2 次，光这一项 6.5–8.9 秒；
# 而且几个渲染线程各查一遍，主线程在锁上白等 3.8 秒。整条请求 20–36 秒里，
# 大半是"反复问系统 ffprobe 在哪"。
#
# 缓存键带环境变量的当前值：运行中把 MEDIA_FFMPEG 换掉会重新解析，不用重启。
# 环境变量为空、PATH 里也找不到时会缓存空串 —— 这时候后装工具需要 `clear_exe_cache()`
# 或重启服务，这是有意的：宁可不动，也不要在每次调用时付 1 秒。
_EXE_CACHE: dict[tuple[str, str], str] = {}


def which_cached(name: str) -> str:
    """`shutil.which` 的进程级缓存版（给各支路的 `_exe()` 兜底用）。"""
    key = ("", name)
    got = _EXE_CACHE.get(key)
    if got is None:
        got = shutil.which(name) or ""
        _EXE_CACHE[key] = got
    return got


def clear_exe_cache() -> None:
    """把缓存的路径清掉（装完工具想立刻生效、单测要重解析时用）。"""
    _EXE_CACHE.clear()


def exe_state() -> dict:
    """诊断用：当前缓存里解析到了什么（`/api/media/tools` 之类可以照抄）。"""
    return {f"{k[0]}:{k[1]}" if k[0] else k[1]: v for k, v in _EXE_CACHE.items()}


def _resolve(env_key: str, name: str) -> str:
    env = (os.environ.get(env_key) or "").strip()
    key = (f"{env_key}={env}", name)
    if key in _EXE_CACHE:
        return _EXE_CACHE[key]
    got = env or which_cached(name)
    _EXE_CACHE[key] = got
    return got


def ffmpeg_exe() -> str:
    """ffmpeg 路径：MEDIA_FFMPEG 环境变量优先，其次 PATH（结果缓存，见上）。

    PATH 里本来就有 ffmpeg（项目其它脚本一直裸调 ffmpeg），
    所以默认不写死盘符。
    """
    return _resolve("MEDIA_FFMPEG", "ffmpeg")


def ffprobe_exe() -> str:
    return _resolve("MEDIA_FFPROBE", "ffprobe")


def require_tools() -> str:
    """缺工具时返回一句人话，齐全返回空串。"""
    if not ffmpeg_exe():
        return "找不到 ffmpeg（设 MEDIA_FFMPEG 或把 ffmpeg 放进 PATH）"
    if not ffprobe_exe():
        return "找不到 ffprobe（量不了时长和帧数；设 MEDIA_FFPROBE）"
    return ""


def new_task_id() -> str:
    return uuid.uuid4().hex[:8]


def cmd_text(cmd) -> str:
    return " ".join(('"%s"' % a if (" " in a or not a) else a) for a in cmd)


def run(cmd, cwd=None, timeout=DEFAULT_TIMEOUT) -> dict:
    """跑一条外部命令，永不抛异常。

    返回 {rc, out, err, sec, cmd}；rc = -1 表示超时，-2 表示起不来。
    """
    t0 = time.time()
    try:
        r = subprocess.run([str(c) for c in cmd], cwd=str(cwd) if cwd else None,
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout)
        return {"rc": r.returncode, "out": r.stdout or "", "err": r.stderr or "",
                "sec": round(time.time() - t0, 3), "cmd": cmd_text(cmd)}
    except subprocess.TimeoutExpired:
        return {"rc": -1, "out": "", "err": "命令超时（%ss）" % timeout,
                "sec": round(time.time() - t0, 3), "cmd": cmd_text(cmd)}
    except Exception as e:  # noqa: BLE001 — 起不来就是起不来，别上抛
        return {"rc": -2, "out": "", "err": "%s: %s" % (type(e).__name__, e),
                "sec": round(time.time() - t0, 3), "cmd": cmd_text(cmd)}


def tail(text: str, n: int = 600) -> str:
    """ffmpeg 的错经常在最后几行；太长的报错页面塞不下。"""
    t = (text or "").strip()
    return t if len(t) <= n else "…" + t[-n:]


# ── 返回模型 ──────────────────────────────────────────────────────────────
@dataclass
class MediaResult:
    ok: bool
    action: str = ""
    task_id: str = ""
    source: str = ""
    output: str | None = None
    meta: dict = field(default_factory=dict)
    warning: list = field(default_factory=list)
    error: str | None = None
    raw_cmd: str | None = None
    seconds: float = 0.0

    def to_dict(self) -> dict:
        return {
            "ok": bool(self.ok),
            "action": self.action,
            "task_id": self.task_id,
            "source": self.source,
            "output": self.output,
            "meta": self.meta,
            "warning": list(self.warning),
            "error": self.error,
            "raw_cmd": self.raw_cmd,
            "seconds": self.seconds,
        }

    def as_text(self) -> str:
        """一行摘要，给队列日志用。"""
        head = "%s %s" % (self.action, "ok" if self.ok else "FAIL")
        if self.error:
            return "%s：%s" % (head, self.error)
        bits = []
        if self.output:
            bits.append(Path(self.output).name)
        if self.meta.get("dur") is not None:
            bits.append("%.2fs" % float(self.meta["dur"]))
        if self.warning:
            bits.append("%d 条警告" % len(self.warning))
        return head + ("（%s）" % " · ".join(bits) if bits else "")

    @classmethod
    def good(cls, action, *, source="", output=None, meta=None, warning=None,
             raw_cmd=None, seconds=0.0, task_id=None) -> "MediaResult":
        return cls(ok=True, action=action, task_id=task_id or new_task_id(),
                   source=str(source or ""), output=str(output) if output else None,
                   meta=meta or {}, warning=list(warning or []),
                   error=None, raw_cmd=raw_cmd, seconds=seconds)

    @classmethod
    def fail(cls, action, *, error, source="", meta=None, warning=None,
             raw_cmd=None, seconds=0.0, task_id=None) -> "MediaResult":
        return cls(ok=False, action=action, task_id=task_id or new_task_id(),
                   source=str(source or ""), output=None, meta=meta or {},
                   warning=list(warning or []), error=error, raw_cmd=raw_cmd,
                   seconds=seconds)


# ── 前置校验 ──────────────────────────────────────────────────────────────
def src_error(path) -> str:
    """源文件能不能用：三句话分别对应三种最常见的错。"""
    p = Path(str(path or ""))
    if not str(path or "").strip():
        return "没给源文件路径"
    if not p.exists():
        return "源文件不存在：%s" % p
    if p.is_dir():
        return "源路径是文件夹，不是文件：%s" % p
    try:
        if p.stat().st_size <= 0:
            return "源文件是 0 字节（上一次写到一半被杀？）：%s" % p.name
    except OSError as e:
        return "源文件读不到：%s（%s）" % (p, e)
    return ""


def prepare_out(out) -> str:
    """把 out 的父目录建好；返回错误串（空 = 可以写）。"""
    if not str(out or "").strip():
        return "没给输出路径"
    p = Path(str(out))
    if p.exists() and p.is_dir():
        return "输出路径是个文件夹：%s" % p
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return "输出目录建不出来：%s（%s）" % (p.parent, e)
    return ""


def default_out(source, suffix: str = "_out", ext: str = ".mp4") -> str:
    """不指定 out 时：源文件同目录、名字加后缀。"""
    p = Path(str(source))
    return str(p.with_name(p.stem + suffix + ext))


def human_size(n) -> str:
    try:
        n = float(n)
    except (TypeError, ValueError):
        return "?"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%.0f%s" % (n, unit)) if unit == "B" else ("%.1f%s" % (n, unit))
        n /= 1024.0
    return "?"
