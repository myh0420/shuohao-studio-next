# -*- coding: utf-8 -*-
"""P70：LLM 侧的同因熔断（BreakerSet + _llm_chat_chain 接线）。

背景：P68 给「出图」装了同因熔断，但对话这侧更贵——故障转移链是
「模型数 × 重试数 × 单次超时」，而 ④剧本 / ⑦分镜是逐集各调一次、还并发。
账号被限（HTTP 403 unusual activity）或本地网关没起（WinError 10061）时，
一集 3 模型 × 3 次 × 180 秒，10 集就是几小时，且每集都从头撞一遍。

为什么不能照抄单个 CircuitBreaker：A 主机超时、B 主机 403 是**交替**出现的，
单桶熔断器一遇到"指纹变了"就清零，A、B 互相重置，谁都开不了闸。
所以这里按「类型 · 主机」分桶（BreakerSet），只关真正坏了的那台主机。

锁住三件事：
  [1] BreakerSet 的分桶 / 开闸 / 复位 / 窗口 / 开关语义
  [2] llm.py 的接线（链级短路、单模型放弃剩余重试、413 不算熔断原因、成功复位）
  [3] 真跑：用会回 403 的本地计数服务器，证明「第二次调用一个请求都没发出去」

跑法：python tests/lanes/selftest_llm_circuit.py
"""
import io
import re
import socket
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, WEBAPP  # noqa: E402

sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(WEBAPP))

from lanes.circuit import BreakerSet, fingerprint  # noqa: E402

FAILS = []
OKS = []


def check(name, cond, detail=""):
    if cond:
        OKS.append(name)
        print("  ✓ %s" % name)
    else:
        FAILS.append(name)
        print("  ✗ %s%s" % (name, ("  —— " + detail) if detail else ""))


class _Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def _fp_403(host="api.agnes.ai"):
    return "HTTP 403 · %s" % host


# ── 会数连接数的假上游：每个请求回 HTTP 403 + unusual activity ──────────────
class _Counting403:
    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        self.accepts = 0
        self._stop = False
        self._th = threading.Thread(target=self._loop, daemon=True)
        self._th.start()

    def _loop(self):
        while not self._stop:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            self.accepts += 1
            try:
                # 必须把整个请求读完再回包：只 recv 一次就 close，客户端会收到
                # RST（WinError 10054）而不是 403，测的就不是想测的那条路了。
                buf = b""
                while b"\r\n\r\n" not in buf:
                    chunk = c.recv(65536)
                    if not chunk:
                        break
                    buf += chunk
                head, _, rest = buf.partition(b"\r\n\r\n")
                clen = 0
                for ln in head.split(b"\r\n"):
                    if ln.lower().startswith(b"content-length:"):
                        try:
                            clen = int(ln.split(b":")[1].strip())
                        except Exception:
                            clen = 0
                while len(rest) < clen:
                    chunk = c.recv(65536)
                    if not chunk:
                        break
                    rest += chunk
                body = b'{"error":{"type":"unusual_activity","message":"unusual activity, temporarily restricted"}}'
                c.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Type: application/json\r\n"
                          b"Content-Length: " + str(len(body)).encode() + b"\r\n"
                          b"Connection: close\r\n\r\n" + body)
                try:
                    c.shutdown(socket.SHUT_WR)
                except OSError:
                    pass
                c.settimeout(1.0)
                try:
                    while c.recv(65536):
                        pass
                except OSError:
                    pass
            except Exception:
                pass
            finally:
                try:
                    c.close()
                except Exception:
                    pass

    @property
    def base(self):
        return "http://127.0.0.1:%d" % self.port

    def close(self):
        self._stop = True
        try:
            self.sock.close()
        except Exception:
            pass


class _Pool:
    """最小 key 池：_llm_chat_chain 只用 pick / note_fail / note_success。"""

    def pick(self):
        return "test-key"

    def note_fail(self, *a, **k):
        return None

    def note_success(self, *a, **k):
        return None


def _spec(name, base):
    return {"name": name, "label": name, "api_base": base,
            "endpoint": "/chat/completions", "model_id": name, "pool": _Pool()}


def main():
    print("[1] BreakerSet：按主机分桶，只关坏的那台")
    bs = BreakerSet(n=3, window=900.0)
    bs.feed(False, "HTTP 403 Forbidden https://api.agnes.ai/v1/chat")
    bs.feed(False, "HTTP 500 boom https://api.agnes.ai/v1/chat")
    bs.feed(False, "HTTP 403 Forbidden https://api.agnes.ai/v1/chat")
    b403 = bs._buckets.get(_fp_403())
    b500 = bs._buckets.get("HTTP 500 · api.agnes.ai")
    check("同主机不同状态码是两个桶", b403 is not None and b500 is not None)
    check("403 桶记 2 次（被 500 打断过一次也不清零）", b403 is not None and b403.count == 2,
          "实际 %r" % (b403.count if b403 else None))
    check("500 桶记 1 次", b500 is not None and b500.count == 1)
    check("两个桶都还没开闸", not bs.is_open(_fp_403()))

    just1 = bs.feed(False, "HTTP 403 Forbidden https://api.agnes.ai/v1/chat")
    check("第 3 次同因 → 返回「就是这次开闸」的指纹", just1 == _fp_403(), "实际 %r" % (just1,))
    check("只报一次：第 4 次不再返回指纹",
          bs.feed(False, "HTTP 403 Forbidden https://api.agnes.ai/v1/chat") == "")
    check("is_open(文本) 能认出这个指纹",
          bs.is_open("something HTTP 403 from https://api.agnes.ai/x"))
    check("is_host_open('api.agnes.ai') 为真", bs.is_host_open("api.agnes.ai"))
    check("另一台主机不受影响（这是分桶的全部意义）",
          not bs.is_host_open("127.0.0.1") and not bs.is_open("HTTP 403 · 127.0.0.1"))
    check("桶里 500 也没被连带开闸", not bs.is_open("HTTP 500 · api.agnes.ai"))

    print("[2] BreakerSet：复位 / 关闭 / 窗口 / 认不出原因")
    bs.feed(True, host="api.agnes.ai")
    check("成功即复位该主机", not bs.is_open(_fp_403()))
    check("成功不对别的主机动手", bs.is_host_open("127.0.0.1") is False)
    bs.feed(False, "HTTP 403 x https://127.0.0.1:9/y")
    bs.feed(False, "HTTP 403 x https://127.0.0.1:9/y")
    bs.feed(False, "HTTP 403 x https://127.0.0.1:9/y")
    check("另一台主机现在开着", bs.is_host_open("127.0.0.1"))
    bs.block(_fp_403("127.0.0.1"), 5)
    check("block 累计到总数", bs.skipped == 5, "实际 %r" % bs.skipped)
    check("summary 里带指纹与次数", "127.0.0.1" in bs.summary() and "跳过 5 次" in bs.summary(),
          "实际 %r" % bs.summary())

    clk = _Clock()
    bs2 = BreakerSet(n=2, window=60.0, now=clk)
    bs2.feed(False, "timeout https://a.example/x")
    bs2.feed(False, "timeout https://a.example/x")
    check("窗口未到时仍关着", bs2.is_open("timeout · a.example"))
    clk.t += 61
    check("超窗口自动复位（放一次探针）", not bs2.is_open("timeout · a.example"))
    bs2.feed(False, "timeout https://a.example/x")
    check("探针又失败后重新从头数（1/2，不再立刻开）", not bs2.is_open("timeout · a.example"))

    bs3 = BreakerSet(n=1, window=0)
    bs3.feed(False, "boom 说不清是什么错")
    check("认不出原因不计数", bs3._buckets == {} and not bs3.is_host_open(""))
    bs3.feed(False, "HTTP 429 https://b.example/x")
    check("n=1 一次就开", bs3.is_open("HTTP 429 · b.example"))

    print("[2b] 端口是主机的一部分（本机多网关）")
    bs5 = BreakerSet(n=1, window=0)
    bs5.feed(False, "HTTP 403 boom", host="127.0.0.1:8797")
    check("8797 开闸", bs5.is_host_open("127.0.0.1:8797"))
    check("8798 不受牵连", not bs5.is_host_open("127.0.0.1:8798"))
    check("不带端口的主机名不会被当成同一台", not bs5.is_host_open("127.0.0.1"))
    check("桶 key 带端口", list(bs5._buckets) == ["HTTP 403 · 127.0.0.1:8797"],
          "实际 %r" % list(bs5._buckets))

    bs4 = BreakerSet(n=1, window=0, enabled=False)
    bs4.feed(False, "HTTP 403 https://c.example/x")
    check("enabled=False 永不熔断", not bs4.is_host_open("c.example"))
    bs4.configure(enabled=True)
    bs4.feed(False, "HTTP 403 https://c.example/x")
    check("打开后立刻生效", bs4.is_host_open("c.example"))
    bs4.configure(enabled=False)
    check("再关掉会清空既有桶（不留上一轮的闸）", bs4._buckets == {})
    bs4.reset()
    check("reset 清空并归零 skipped", bs4.skipped == 0 and bs4.tripped == [])

    print("[3] llm.py 接线（静态）")
    src = io.open(WEBAPP / "llm.py", encoding="utf-8").read()
    check("懒建 BreakerSet（导入失败降级为无熔断）", "from lanes.circuit import BreakerSet" in src)
    check("抽出了 _llm_chat_chain（可用假链真测）", "def _llm_chat_chain(" in src)
    check("开链前按主机摘掉已熔断的模型", "is_host_open(_spec_host(sp))" in src)
    check("全链熔断时立刻抛错且文案点明「不再发起请求」", "全部熔断中" in src and "不再发起任何请求" in src)
    check("单模型重试也认熔断（放弃剩余次数）", "放弃剩余 %d 次重试" in src)
    check("413 不算熔断原因", '"HTTP 413" not in last_err' in src)
    check("喂指纹时拼上 api_base（HTTPError/URLError 的原文都不带主机）",
          'sp.get("api_base") or ""' in src)
    check("分桶主机显式传入（不靠指纹从 URL 里抽）", "host=_spec_host(sp)" in src)
    check("_spec_host 保留端口（本机 8797/8798 是两台网关）",
          "u.port" in src and '"%s:%d"' in src)
    check("成功会复位该主机", "feed(True, host=_spec_host(sp))" in src)
    srv = io.open(WEBAPP / "server.py", encoding="utf-8").read()
    check("三个配置键进了 _PIPELINE_CFG_KEYS 白名单",
          all(k in srv for k in ('"llm_circuit"', '"llm_circuit_n"', '"llm_circuit_window"')))
    check("默认 on / 3 / 900 写进了配置默认值",
          '"llm_circuit": "on"' in srv and '"llm_circuit_n": 3' in srv
          and '"llm_circuit_window": 900' in srv)

    print("[4] 真跑：第二个调用一个请求都不发")
    import llm as _llm
    _llm._llm_circuit_reset()
    up = _Counting403()
    try:
        chain = [_spec("m%d" % i, up.base) for i in range(3)]
        t0 = time.time()
        try:
            _llm._llm_chat_chain("hi", {}, chain, 64, 0.1, 1, 3, 60,
                                 time.time() + 60)
            first_raised = ""
        except RuntimeError as e:
            first_raised = str(e)
        dt1 = (time.time() - t0) * 1000
        check("第 1 次调用：3 个模型各发 1 个请求（真连接计数）", up.accepts == 3,
              "实际 accepts=%r" % up.accepts)
        check("第 1 次调用按预期失败（不是静默成功）", "LLM 调用失败" in first_raised,
              "实际 %r" % first_raised[:120])
        check("第 3 个请求把闸门撞开（同因 3 次）",
              _llm._llm_breakers().is_host_open("127.0.0.1:%d" % up.port))

        before = up.accepts
        t0 = time.time()
        try:
            _llm._llm_chat_chain("hi", {}, chain, 64, 0.1, 1, 3, 60,
                                 time.time() + 60)
            second_raised = ""
        except RuntimeError as e:
            second_raised = str(e)
        dt2 = (time.time() - t0) * 1000
        check("第 2 次调用：上游**零**连接（真计数，不是估的）", up.accepts == before,
              "实际 %r → %r" % (before, up.accepts))
        check("第 2 次调用毫秒级返回", dt2 < 200, "实际 %.1fms" % dt2)
        check("文案说明「全部熔断中，不再发起任何请求」", "全部熔断中" in second_raised,
              "实际 %r" % second_raised[:120])
        check("第 1 次比第 2 次慢至少 5 倍（省的是真请求）", dt1 > dt2 * 5,
              "dt1=%.1fms dt2=%.1fms" % (dt1, dt2))

        # 关掉熔断 → 又敢发了（证明开关真的接在这条路上）
        _llm._llm_circuit_reset()
        _llm._llm_breakers().configure(enabled=False)
        before = up.accepts
        try:
            _llm._llm_chat_chain("hi", {}, chain, 64, 0.1, 1, 3, 60, time.time() + 60)
        except RuntimeError:
            pass
        check("llm_circuit=off 时照常发满 3 个请求", up.accepts - before == 3,
              "实际 %r" % (up.accepts - before))

        # 一台熔断，另一台还要能试（分桶隔离的端到端版）
        up2 = _Counting403()
        try:
            _llm._llm_circuit_reset()
            _llm._llm_breakers().configure(enabled=True, n=1, window=900)
            mixed = [_spec("a", up.base), _spec("b", up2.base)]
            before2 = up2.accepts
            try:
                _llm._llm_chat_chain("hi", {}, mixed, 64, 0.1, 1, 3, 60, time.time() + 60)
            except RuntimeError:
                pass
            check("n=1 时第一个主机就开闸，但第二个主机仍被试到",
                  up2.accepts - before2 == 1, "实际 %r" % (up2.accepts - before2))
        finally:
            up2.close()
    finally:
        up.close()
        _llm._llm_circuit_reset()
        _llm._llm_breakers().configure(enabled=True, n=3, window=900)

    print()
    if FAILS:
        print("失败 %d 项 / 通过 %d 项" % (len(FAILS), len(OKS)))
        for f in FAILS:
            print("   ✗ %s" % f)
        return 1
    print("全部通过：%d 项" % len(OKS))
    return 0


if __name__ == "__main__":
    sys.exit(main())
