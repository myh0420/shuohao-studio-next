# -*- coding: utf-8 -*-
"""任务级隔离原语：原子写 + 跨进程独占锁 + 服务单实例锁。

背景：webapp 是 ThreadingHTTPServer + 每任务一个 worker 线程，多个任务会同时跑。
内存里的 jobs 表由 jobs_lock 保护，但磁盘上的 run 目录 / 全局配置文件此前没有任何锁，
于是「两个任务拿到同一个 output_dir」时会出现整目录互相覆盖。本模块提供最小原语：

  atomic_write_text / atomic_write_json
      同目录临时文件 + os.replace，杜绝「别的线程读到写了一半的 JSON」。
  ExclusiveLock
      文件句柄级独占锁（Windows msvcrt / POSIX fcntl）。锁随进程/句柄关闭自动释放，
      不会出现「进程被强杀留下陈旧锁文件导致以后永远起不来」的问题。
  try_singleton_lock
      服务单实例锁。第二个 server.py 必须在 _load_jobs() 之前被挡住，否则它会在
      bind 端口之前把主服务所有 running 任务标成 error 并写脏同一个 jobs.db。

纯 stdlib，零依赖。
"""
import os
import json
import tempfile
import threading
from pathlib import Path


def _safe_unlink(path):
    """删除文件，且绝不让删除失败把调用方线程带走。

    WorkBuddy 环境会通过 PYTHONPATH 注入 sitecustomize.py，把 os.unlink/os.remove
    劫持成 safe-delete（移入回收站）；同一 session 下删除计数累积到阈值后守卫
    会用 raise SystemExit(1) 表达「需要确认」。SystemExit 不是 Exception 子类，
    漏过去就是「某个线程静默消失」——曾导致释放 run 锁时整个 job 线程被带走、
    任务永远挂在 running。删不掉就留着（锁文件残留无害，见 release()）。

    P188：实现已与 `app_state.safe_unlink` 合并（两边 catch 的一直是同一组异常，
    各写一份只会各自漏改）。方向只能是 runlock → app_state：`app_state` 只 import
    标准库，反过来会把脚本目录/日志目录的初始化带进单实例锁的启动路径。
    这里用函数内延迟 import，避免 `server.py` 启动早期的 import 顺序敏感。
    """
    from app_state import safe_unlink
    return safe_unlink(path)


# 同一路径的原子替换串行化（rename 本身是原子的，这里防的是两个写者抢同一临时名）
_atomic_lock = threading.RLock()


def atomic_write_text(path, text, encoding="utf-8"):
    """把文本原子写入 path：同目录临时文件 -> flush/fsync -> os.replace。"""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    data = text.encode(encoding) if isinstance(text, str) else bytes(text)
    fd, tmp = tempfile.mkstemp(prefix="." + p.name + ".", suffix=".tmp", dir=str(p.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        with _atomic_lock:
            os.replace(tmp, str(p))
        tmp = ""
    finally:
        if tmp:
            _safe_unlink(tmp)
    return p


def atomic_write_json(path, obj, indent=2, ensure_ascii=False):
    return atomic_write_text(
        path, json.dumps(obj, ensure_ascii=ensure_ascii, indent=indent) + "\n")


class ExclusiveLock:
    """跨进程非阻塞独占锁。锁对象是「打开的文件句柄 + 1 字节区域」，不是文件是否存在的标记。

    用法：
        lk = ExclusiveLock(path)
        if lk.acquire():      # 非阻塞；失败说明别的进程/线程持有着
            ...
            lk.release()
    同一进程内再次 acquire 不同实例也会失败（Windows msvcrt / POSIX flock 均是句柄级）。
    """

    def __init__(self, path):
        self.path = str(Path(path))
        self._fh = None
        self._locked = False

    def acquire(self):
        if self._locked:
            return True
        p = Path(self.path)
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            return False
        try:
            if os.name == "nt":
                import msvcrt
                # a+b 保证文件存在；补 1 字节使 locking 的字节区间真实可锁。
                fh = open(self.path, "a+b")
                try:
                    if fh.tell() == 0:
                        fh.write(b"\0")
                        fh.flush()
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                except Exception:
                    fh.close()
                    return False
            else:
                import fcntl
                fh = open(self.path, "a+b")
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except Exception:
                    fh.close()
                    return False
            self._fh = fh
            self._locked = True
            return True
        except Exception:
            return False

    def release(self, unlink=True):
        if not self._locked:
            return
        fh, self._fh, self._locked = self._fh, None, False
        try:
            if os.name == "nt":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        try:
            fh.close()
        except Exception:
            pass
        # 锁文件残留无害（判定靠句柄锁，不靠文件存在），删不掉就留着。
        if unlink:
            _safe_unlink(self.path)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.release()
        return False


def try_singleton_lock(path):
    """尝试取得服务单实例锁；返回 ExclusiveLock（成功）或 None（已有实例在跑）。

    调用方必须把返回值保存在生命周期覆盖整个服务的变量里；一旦被 GC/关闭，
    锁就释放了。不要再用第二个句柄去写这个锁文件（会与已锁字节区间冲突）。
    """
    lk = ExclusiveLock(path)
    return lk if lk.acquire() else None
