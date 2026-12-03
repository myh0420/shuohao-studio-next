#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""任务 JSON 镜像的异步落盘队列（P1-3）。

背景：``_save_job`` 几乎都在 ``jobs_lock`` 内被调用，原来整份 JSON 序列化 +
``os.replace`` 也发生在锁内，长任务每一步都阻塞所有 HTTP 读（列表/详情/概览）。
现在 ``_save_job`` 只把快照塞进本队列（O(1)，不触盘），磁盘 I/O 由一个后台线程
串行完成。SQLite 仍是同步写的权威源，因此不引入「读不到最新状态」的一致性风险；
JSON 只是双保险镜像。

同 jid 的多次提交只保留**最新**快照，drain 后按顺序写，落盘不会倒退。
"""
import threading


class PendingMirrors:
    """待写镜像集合：同 jid 后者覆盖前者，drain 取出整批并清空。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._pending = {}

    def put(self, jid, job):
        with self._lock:
            self._pending[jid] = dict(job)

    def drain(self):
        with self._lock:
            batch = self._pending
            self._pending = {}
        return batch

    def size(self):
        with self._lock:
            return len(self._pending)


class MirrorWriter:
    """单后台线程串行把快照交给 ``writer(jid, snapshot)`` 落盘。

    ``writer`` 内部可能触发 WorkBuddy 的 safe-delete 守卫并 ``raise SystemExit``
    （非 Exception 子类）——这里一律 ``BaseException`` 兜住，绝不让线程静默死。
    """

    def __init__(self, writer, wake_timeout=0.25):
        self._pending = PendingMirrors()
        self._writer = writer
        self._wake_timeout = wake_timeout
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="job-mirror", daemon=True)
        self._started = False

    def start(self):
        if not self._started:
            self._started = True
            self._thread.start()

    def submit(self, jid, job):
        """入队（不触盘）。返回 True 表示已被排队。"""
        self._pending.put(jid, job)
        self._wake.set()
        return True

    def flush(self):
        """把当前批次同步写完；供后台循环与 stop() 收尾使用。"""
        for jid, snap in self._pending.drain().items():
            try:
                self._writer(jid, snap)
            except BaseException:
                # SystemExit / 磁盘错误都不能终止镜像线程，也不能影响调用方。
                pass

    def _loop(self):
        while not self._stop.is_set():
            try:
                self._wake.wait(self._wake_timeout)
                self._wake.clear()
                self.flush()
            except BaseException:
                # 兜底：任何意外都不能让写镜像的线程消失（下次循环继续）。
                pass

    def stop(self):
        """停止线程并同步写完最后一批（进程退出前的收尾）。"""
        self._stop.set()
        self._wake.set()
        if self._started and self._thread.is_alive():
            self._thread.join(timeout=2)
        self.flush()
