# -*- coding: utf-8 -*-
"""任务镜像异步落盘回归自测（P1-3）。

_save_job 在 jobs_lock 内被调用，原来 JSON 序列化 + os.replace 也在锁内，
长任务每一步阻塞所有 HTTP 读。现在只入队快照，磁盘 I/O 由单后台线程串行做；
同 jid 只保留最新快照，落盘不倒退。本自测锁住队列语义与接线。

跑法：python tests/webapp/selftest_job_mirror.py
"""
import ast
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import WEBAPP  # noqa: E402
sys.path.insert(0, str(WEBAPP))

from job_mirror import MirrorWriter, PendingMirrors  # noqa: E402

FAILS = []
OKS = []


def check(name, cond, detail=""):
    if cond:
        OKS.append(name)
        print("  ✓ %s" % name)
    else:
        FAILS.append(name)
        print("  ✗ %s%s" % (name, ("  —— " + detail) if detail else ""))


def main():
    print("=" * 62)
    print("任务镜像异步落盘自测")
    print("=" * 62)

    print("\n[1] PendingMirrors：同 jid 只留最新")
    q = PendingMirrors()
    q.put("j1", {"status": "running", "n": 1})
    q.put("j1", {"status": "running", "n": 2})
    q.put("j2", {"status": "done", "n": 9})
    check("两个 jid", q.size() == 2, str(q.size()))
    batch = q.drain()
    check("j1 保留最新 n=2", batch["j1"]["n"] == 2)
    check("j2 独立保留", batch["j2"]["status"] == "done")
    check("drain 后为空", q.size() == 0)

    src = {"status": "running"}
    q.put("j3", src)
    src["status"] = "done"
    check("入队取快照（外部修改不影响）", q.drain()["j3"]["status"] == "running")

    print("\n[2] MirrorWriter 落盘语义")
    written = []
    w = MirrorWriter(lambda jid, snap: written.append((jid, snap["n"])))
    w.submit("j1", {"n": 1})
    w.submit("j1", {"n": 2})
    w.submit("j2", {"n": 3})
    check("submit 不立刻落盘", written == [], str(written))
    w.flush()
    check("flush 只写最新两条", written == [("j1", 2), ("j2", 3)], str(written))
    check("flush 后队列清空", w._pending.size() == 0)

    print("\n[3] SystemExit 不杀镜像线程")
    calls = []

    def bad_writer(jid, snap):
        calls.append(jid)
        raise SystemExit(1)

    w2 = MirrorWriter(bad_writer, wake_timeout=0.02)
    w2.start()
    try:
        w2.submit("j1", {"n": 1})
        deadline = time.time() + 2
        while not calls and time.time() < deadline:
            time.sleep(0.02)
        check("后台线程确实调用了 writer", len(calls) >= 1)
        w2.submit("j2", {"n": 2})
        time.sleep(0.1)
        check("SystemExit 后线程仍活着并继续消费", len(calls) >= 2, str(calls))
    finally:
        w2.stop()

    print("\n[4] stop() 收尾写最后一批")
    tail = []
    w3 = MirrorWriter(lambda jid, snap: tail.append(jid), wake_timeout=5)
    w3.start()
    w3.submit("last", {"n": 1})
    w3.stop()
    check("停止时 flush 未落盘快照", tail == ["last"], str(tail))

    print("\n[5] 接线：_save_job 不直接在锁内写镜像")
    tree = ast.parse((WEBAPP / "server.py").read_text(encoding="utf-8"))
    save = next((n for n in ast.walk(tree)
                 if isinstance(n, ast.FunctionDef) and n.name == "_save_job"), None)
    check("找到 _save_job", save is not None)
    if save:
        seg = ast.dump(save)
        check("_save_job 调用 _mirror_writer.submit", "_mirror_writer" in seg and "submit" in seg)
        check("_save_job 不再直接调 _mirror_job_json", "_mirror_job_json" not in seg)
    src = (WEBAPP / "server.py").read_text(encoding="utf-8")
    check("atexit 注册了收尾 flush", "atexit.register(_mirror_writer.stop)" in src)

    print("\n" + "=" * 62)
    if FAILS:
        print("✗ 失败 %d 项 / 共 %d 项" % (len(FAILS), len(FAILS) + len(OKS)))
        for f in FAILS:
            print("   - %s" % f)
        return 1
    print("✓ 全部通过（%d 项）" % len(OKS))
    return 0


if __name__ == "__main__":
    sys.exit(main())
