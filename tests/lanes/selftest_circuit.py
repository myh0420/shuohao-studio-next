"""P68 同因熔断单测：指纹抽取 + 闸门语义。

跑法（cwd=项目根，PYTHONPATH 含 webapp）：
    python tests/lanes/selftest_circuit.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
for _p in (os.path.join(ROOT, "webapp"), os.path.join(ROOT, "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from lanes.circuit import CircuitBreaker, fingerprint  # noqa: E402

PASS = []
FAIL = []


def ck(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    if not cond:
        print("  ✗ %s %s" % (name, detail))


# [1] 指纹：四种典型失败
ck("WinError+主机",
   fingerprint("<urlopen error [WinError 10060] 由于连接方在一段时间后没有正确答复")
   == "WinError 10060", fingerprint("<urlopen error [WinError 10060] 由于连接方在一段时间后没有正确答复"))
ck("HTTP 403+主机",
   fingerprint('{"error": "HTTP 403 unusual activity"} https://api.agnes.ai/v1/images')
   == "HTTP 403 · api.agnes.ai", fingerprint('{"error": "HTTP 403"} https://api.agnes.ai/v1/images'))
ck("ECONNREFUSED",
   fingerprint("[WinError 10061] ECONNREFUSED http://127.0.0.1:8188/prompt")
   == "WinError 10061 · 127.0.0.1", fingerprint("[WinError 10061] ECONNREFUSED http://127.0.0.1:8188/prompt"))
ck("queue full",
   fingerprint("image queue is full, retry later") == "queue full")

# [2] 抽不出原因 → 空指纹
ck("无原因为空", fingerprint("Traceback (most recent call last):\n  File x.py line 3") == "")
ck("空文本为空", fingerprint("") == "")

# [3] 连续同因：第 3 次打开，且只在打开的那一次返回 True
beats = []
now = [100.0]


def mk(n=3, window=900.0):
    return CircuitBreaker(n=n, window=window, now=lambda: now[0])


b = mk()
FAIL_TEXT = "<urlopen error [WinError 10060] 连接超时 https://api.agnes.ai/v1"
r1 = b.feed(False, FAIL_TEXT)
r2 = b.feed(False, FAIL_TEXT)
r3 = b.feed(False, FAIL_TEXT)
ck("三次才开", (r1, r2, r3) == (False, False, True), (r1, r2, r3))
ck("开闸后 opened", b.opened is True)
ck("reason 带指纹", "WinError 10060" in b.reason, b.reason)
ck("计数停在 3", b.count == 3, b.count)

# [4] 打开后继续喂不会重复"just opened"
ck("不重复报警", b.feed(False, FAIL_TEXT) is False)

# [5] ok 清零
b2 = mk()
b2.feed(False, FAIL_TEXT)
b2.feed(True)
b2.feed(False, FAIL_TEXT)
ck("ok 清零后不误开", b2.opened is False and b2.count == 1, (b2.opened, b2.count))

# [6] 不同因不累计
b3 = mk()
b3.feed(False, "[WinError 10060] https://api.agnes.ai")
b3.feed(False, "[WinError 10061] https://api.agnes.ai")
b3.feed(False, "[WinError 10060] https://api.agnes.ai")
ck("不同因不累计", b3.opened is False and b3.count == 1, (b3.opened, b3.count))

# [7] 换主机算不同因
b4 = mk()
b4.feed(False, "HTTP 500 https://a.example.com/x")
b4.feed(False, "HTTP 500 https://b.example.com/x")
b4.feed(False, "HTTP 500 https://a.example.com/x")
ck("换主机重置", b4.opened is False, b4.count)

# [8] 窗口过期重置
b5 = mk(window=60.0)
now[0] = 100.0
b5.feed(False, FAIL_TEXT)
b5.feed(False, FAIL_TEXT)
now[0] = 200.0        # 超过 60s 窗口
b5.feed(False, FAIL_TEXT)
ck("窗口过期重置", b5.opened is False and b5.count == 1, (b5.opened, b5.count))

# [9] 无原因不计
b6 = mk()
for _ in range(5):
    b6.feed(False, "Traceback: something odd")
ck("无原因不计", b6.opened is False and b6.count == 0, b6.count)

# [10] n=1 立刻开
b7 = mk(n=1)
ck("n=1 一次就开", b7.feed(False, "timeout calling https://x.test/a") is True)

# [11] block 累计与 summary
b.block(3)
ck("block 累计", b.skipped == 3, b.skipped)
ck("summary 含跳过数", "已跳过 3 次" in b.summary(), b.summary())
ck("未开闸 summary", "未熔断" in mk().summary(), mk().summary())

# [12] 真跑形态的复合文本（P64 台账里那种）也能认出
REAL = ("[SERVER pid=1] Traceback (most recent call last):\n"
        "  File \"skills/character-refs/scripts/studio_tenview.py\", line 512\n"
        "urllib.error.URLError: <urlopen error [WinError 10060] 由于连接方在一段时间后"
        "没有正确答复或连接的主机没有反应，连接尝试失败。>")
ck("真实 traceback 有指纹", fingerprint(REAL) == "WinError 10060", fingerprint(REAL))

print("\n%d 项通过 / %d 项失败" % (len(PASS), len(FAIL)))
sys.exit(1 if FAIL else 0)
