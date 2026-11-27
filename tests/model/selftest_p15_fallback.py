#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P15 智能兜底自测：P14 优先、仅死局/截断重投一次、零副作用、接线锁。

覆盖：
  [1] _p15_should_retry：413 死局 / finish_reason=length 触发；
      正常 stop、401/429/500、坏 body、非死局 413 一律不触发
  [2] _p15_finish_reason：合法 / 数组空 / 非 JSON / None 全不炸
  [3] _p15_retry_headers：开启标记恒在；可选头按 cfg 透传；非 dict 兜底
  [4] _p15_retry_once：成功返回正文、任何异常/失败返回 None（用 monkeypatch，无真实网络）
  [5] 接线锁（AST + 源码）：正常请求不带 P15 头；两处触发点都在 _long_on 之后；
      重投只做一次、失败沿用原结果；开关语义=允许兜底而非放宽所有请求
  [6] config.json 默认关闭态 + USAGE 说明存在

用法：python tests/model/selftest_p15_fallback.py
"""
import ast
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, WEBAPP  # noqa: E402
sys.path.insert(0, str(WEBAPP))

import llm as L  # noqa: E402

passed = 0
failed = []


def check(cond, msg, detail=""):
    global passed
    if cond:
        passed += 1
    else:
        failed.append("%s %s" % (msg, detail))


DEADLOCK_BODY = json.dumps({"error": {
    "code": "output_budget_deadlock", "type": "output_budget",
    "message": "no available model can fit max_tokens=16192"}})
OTHER_413 = json.dumps({"error": {"code": "rate_limit", "message": "busy"}})

# ── [1] 触发判定 ────────────────────────────────────
check(L._p15_should_retry(413, DEADLOCK_BODY, "") is True, "413 死局触发")
check(L._p15_should_retry(413, DEADLOCK_BODY, "stop") is True, "413 死局+stop 仍触发")
check(L._p15_should_retry(413, OTHER_413, "") is False, "413 非死局不触发")
check(L._p15_should_retry(413, "not json", "") is False, "413 坏 body 不触发")
check(L._p15_should_retry(413, None, "") is False, "413 None body 不触发")
check(L._p15_should_retry(200, "{}", "length") is True, "length 截断触发")
check(L._p15_should_retry(200, "{}", "LENGTH") is True, "length 大小写不敏感")
check(L._p15_should_retry(200, "{}", " length ") is True, "length 去空白")
check(L._p15_should_retry(200, "{}", "stop") is False, "正常 stop 不触发")
check(L._p15_should_retry(200, "{}", "") is False, "空 finish_reason 不触发")
for code in (400, 401, 403, 429, 500, 502, 503, 504):
    check(L._p15_should_retry(code, DEADLOCK_BODY, "length") is False,
          "HTTP %s 即使带 length 也不触发" % code)

# ── [2] finish_reason 抽取 ──────────────────────────
ok_body = json.dumps({"choices": [{"message": {"content": "x"}, "finish_reason": "length"}]})
check(L._p15_finish_reason(ok_body) == "length", "抽取 length")
stop_body = json.dumps({"choices": [{"finish_reason": "stop"}]})
check(L._p15_finish_reason(stop_body) == "stop", "抽取 stop")
check(L._p15_finish_reason("{}") == "", "缺 choices 返回空")
check(L._p15_finish_reason("not json") == "", "非 JSON 返回空")
check(L._p15_finish_reason(None) == "", "None 返回空")
check(L._p15_finish_reason(json.dumps({"choices": []})) == "", "空 choices 返回空")

# ── [3] 契约头 ──────────────────────────────────────
h = L._p15_retry_headers({})
check(h.get("X-EG-Long-Output") == "1", "开启标记恒在")
check("X-EG-Long-Max-Rounds" not in h, "未配轮数不带头")
check("X-EG-Long-Max-Seconds" not in h, "未配时限不带头")
h2 = L._p15_retry_headers({"llm_long_max_rounds": 8, "llm_long_max_seconds": 600})
check(h2["X-EG-Long-Max-Rounds"] == "8", "轮数透传且转字符串")
check(h2["X-EG-Long-Max-Seconds"] == "600", "时限透传且转字符串")
h3 = L._p15_retry_headers(None)
check(h3["X-EG-Long-Output"] == "1", "cfg=None 仍带开启标记")

# ── [4] 重投函数：monkeypatch urlopen，不碰真实网络 ──
_fake_ok = json.dumps({"choices": [{"message": {"content": "完整正文"},
                                   "finish_reason": "stop"}]}).encode("utf-8")
_orig_open = L.urllib.request.urlopen if hasattr(L, "urllib") else None

# llm.py 在函数内部 import urllib.request，这里从 sys.modules 取同一对象
import urllib.request as _uReq
class _Resp:
    def __init__(self, b):
        self._b = b
        self.headers = {}
    def __enter__(self):
        return self
    def __exit__(self, *a):
        return False
    def read(self):
        return self._b

_saved = _uReq.urlopen
try:
    _uReq.urlopen = lambda req, timeout=None: _Resp(_fake_ok)
    sp = {"api_base": "http://127.0.0.1:8797", "endpoint": "/v1/chat/completions"}
    got = L._p15_retry_once("http://127.0.0.1:8797/v1/chat/completions", b"{}", {},
                            {"Authorization": "Bearer x"}, 600, sp)
    check(got == "完整正文", "重投成功返回正文", repr(got))
finally:
    _uReq.urlopen = _saved

def _boom(req, timeout=None):
    raise RuntimeError("network down")
try:
    _uReq.urlopen = _boom
    got2 = L._p15_retry_once("http://x", b"{}", {}, {}, 600, {})
    check(got2 is None, "重投异常返回 None（沿用原结果）", repr(got2))
finally:
    _uReq.urlopen = _saved

# ── [5] 接线锁：AST + 源码 ──────────────────────────
src = (WEBAPP / "llm.py").read_text(encoding="utf-8")
tree = ast.parse(src)
fn = next((n for n in tree.body if isinstance(n, ast.FunctionDef)
           and n.name == "_llm_chat"), None)
check(fn is not None, "_llm_chat 存在")
seg = ast.get_source_segment(src, fn) or ""
check(seg.count("_p15_retry_once(") == 2,
      "_llm_chat 内恰两处触发点", str(seg.count("_p15_retry_once(")))
# 正常请求构造的头里不应含 P15 标记：_hdrs 初始化那两行之后、req 构造之前不得出现 X-EG-Long-Output
_init = seg.find('_hdrs = {"Authorization"')
_req = seg.find("req = urllib.request.Request(", _init)
_normal_hdrs = seg[_init:_req] if _init >= 0 and _req > _init else ""
check("X-EG-Long-Output" not in _normal_hdrs, "正常请求头不带 P15 标记")
# 两处触发都在 _long_on 的 if 保护下
check(seg.count("if _long_on and _p15_should_retry(") == 2,
      "两处触发均受 _long_on + 判定双重保护",
      str(seg.count("if _long_on and _p15_should_retry(")))
# 开关语义=允许兜底，不再存在「开关一开就放宽正常 timeout」的旧写法
check("\n    timeout = max(timeout, int(_t.get(\"llm_long_timeout\")" not in seg,
      "旧的全量放宽 timeout 写法已移除")
check("_long_timeout = max(timeout, int(_t.get(\"llm_long_timeout\")" in seg,
      "长超时只赋给兜底专用变量")
# 重投失败沿用原结果：两处触发后都调用 _extract_llm_content(body) 或落到 last_err
check("_fb is not None:" in seg, "重投成功才提前返回")

# ── [6] config.json 默认关闭 + USAGE 说明 ───────────
cfgp = WEBAPP / "config.json"
cfg = json.loads(cfgp.read_text(encoding="utf-8"))
check(cfg.get("llm_long_output") in (None, False),
      "config.json 默认不开 P15", repr(cfg.get("llm_long_output")))
usage = (ROOT / "USAGE.md").read_text(encoding="utf-8")
for kw in ("llm_long_output", "P14", "P15", "兜底"):
    check(kw in usage, "USAGE 说明含 %s" % kw)

print("\nP15 智能兜底自测：%d 通过 / %d 失败" % (passed, len(failed)))
for f in failed:
    print("  ✗ " + f)
sys.exit(1 if failed else 0)
