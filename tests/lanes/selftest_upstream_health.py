#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P71 自测：run 级「上游健康表」。

验的是"两个熔断器能不能并成一张表、这张表落盘会不会漏私密信息"，
不是重新验熔断判定（那在 selftest_circuit.py / selftest_llm_circuit.py）。
"""
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _src import src_of  # noqa: E402  P186：board 拆子包后源码走 src_of 拼接

import lanes.circuit as C
import upstream_health as UH

_ok = 0
_fail = []


def ck(name, cond, extra=""):
    global _ok
    if cond:
        _ok += 1
    else:
        _fail.append("%s %s" % (name, extra))


def fresh():
    C.reset_scopes()
    return C


# ── 1) BreakerSet.snapshot() 结构 ────────────────────────────────
def t_snapshot_shape():
    fresh()
    bs = C.BreakerSet(n=2, window=60.0, enabled=True)
    ck("空表 buckets=0", bs.snapshot()["buckets"] == 0)
    ck("空表 opened=0", bs.snapshot()["opened"] == 0)
    ck("空表 items 是 list", isinstance(bs.snapshot()["items"], list))
    ck("带 n", bs.snapshot()["n"] == 2)
    ck("带 window", abs(bs.snapshot()["window"] - 60.0) < 1e-9)
    ck("带 enabled", bs.snapshot()["enabled"] is True)


def t_snapshot_counts():
    fresh()
    bs = C.BreakerSet(n=2, window=60.0)
    bs.feed(False, "HTTP 403 unusual activity", host="api.a.com")
    s = bs.snapshot()
    ck("一桶", s["buckets"] == 1, str(s))
    it = s["items"][0]
    ck("host 归一", it["host"] == "api.a.com", it["host"])
    ck("count=1", it["count"] == 1)
    ck("未开闸", it["opened"] is False)
    ck("有 kind", bool(it["kind"]), it["kind"])
    bs.feed(False, "HTTP 403 unusual activity", host="api.a.com")
    s = bs.snapshot()
    ck("两次后开闸", s["items"][0]["opened"] is True, str(s))
    ck("opened=1", s["opened"] == 1)
    # 开闸后被拦下的次数
    bs.block()
    bs.block()
    s = bs.snapshot()
    ck("skipped 累计", s["skipped"] == 2, str(s["skipped"]))


def t_snapshot_sort():
    """开闸的排前面，同状态按次数降序 —— 详情页第一行就该是出事的那个。"""
    fresh()
    bs = C.BreakerSet(n=2, window=60.0)
    bs.feed(False, "HTTP 500 boom", host="api.idle.com")
    for _ in range(2):
        bs.feed(False, "HTTP 403 unusual", host="api.bad.com")
    items = bs.snapshot()["items"]
    ck("开闸在前", items[0]["opened"] is True and "bad" in items[0]["host"], str(items))


def t_snapshot_disabled():
    fresh()
    bs = C.BreakerSet(n=2, window=60.0, enabled=False)
    bs.feed(False, "HTTP 403 x", host="api.a.com")
    s = bs.snapshot()
    ck("关闭时不记桶", s["buckets"] == 0, str(s))
    ck("关闭时 enabled=False", s["enabled"] is False)


# ── 2) SingleBreakerView：出图侧单桶适配 ─────────────────────────
def t_single_view():
    fresh()
    cb = C.CircuitBreaker(n=2, window=60.0)
    v = C.SingleBreakerView(cb, enabled=True)
    s = v.snapshot()
    ck("出图空表 buckets=0", s["buckets"] == 0, str(s))
    ck("出图空表 opened=0", s["opened"] == 0)
    cb.feed(False, "urlopen error [WinError 10060] https://api.agnes.ai/v1/img")
    s = v.snapshot()
    ck("出图一桶", s["buckets"] == 1, str(s))
    ck("出图未开闸", s["opened"] == 0)
    ck("出图 host 取到", bool(s["items"][0]["host"]), str(s["items"]))
    cb.feed(False, "urlopen error [WinError 10060] https://api.agnes.ai/v1/img")
    s = v.snapshot()
    ck("出图开闸", s["opened"] == 1, str(s))
    ck("出图 opened 标记", s["items"][0]["opened"] is True)
    ck("enabled 透传", v.snapshot()["enabled"] is True)
    v2 = C.SingleBreakerView(C.CircuitBreaker(n=10 ** 9, window=60.0), enabled=False)
    ck("关闭态可见", v2.snapshot()["enabled"] is False)


# ── 3) 登记表与汇总 ─────────────────────────────────────────────
def t_registry():
    fresh()
    ck("初始为空", C.health_snapshot()["scopes"] == [])
    a = C.BreakerSet(n=2, window=60.0)
    b = C.BreakerSet(n=2, window=60.0)
    C.register_scope("③出图", a)
    C.register_scope("LLM 对话", b)
    h = C.health_snapshot()
    ck("两个域", len(h["scopes"]) == 2, str([s["scope"] for s in h["scopes"]]))
    ck("域名带出", {s["scope"] for s in h["scopes"]} == {"③出图", "LLM 对话"})
    ck("有 generated_at", bool(h.get("generated_at")))
    a.feed(False, "HTTP 403 x", host="api.img.com")
    b.feed(False, "HTTP 403 x", host="api.llm.com")
    b.block(k=3)
    h = C.health_snapshot()
    ck("总分桶=2", h["buckets_total"] == 2, str(h["buckets_total"]))
    ck("总拦下=3", h["skipped_total"] == 3, str(h["skipped_total"]))
    ck("开闸数=0（n=2 一次还不够）", h["opened_total"] == 0)
    b.feed(False, "HTTP 403 x", host="api.llm.com")
    h = C.health_snapshot()
    ck("开闸数=1", h["opened_total"] == 1, str(h["opened_total"]))
    C.register_scope("LLM 对话", None)
    ck("登记 None 不覆盖", len(C.health_snapshot()["scopes"]) == 2)
    C.reset_scopes()
    ck("reset 清空", C.health_snapshot()["scopes"] == [])


def t_bad_scope():
    """某个域快照炸了不能拖垮整张表。"""
    fresh()

    class Boom:
        def snapshot(self):
            raise RuntimeError("boom")
    C.register_scope("坏域", Boom())
    h = C.health_snapshot()
    ck("坏域仍占一席", len(h["scopes"]) == 1)
    ck("坏域 error 有值", bool(h["scopes"][0].get("error")), str(h["scopes"]))
    ck("汇总不炸", h["opened_total"] == 0)


# ── 4) 落盘 / 读回 / 脱敏 ────────────────────────────────────────
def t_sidecar():
    fresh()
    bs = C.BreakerSet(n=2, window=60.0)
    C.register_scope("LLM 对话", bs)
    bs.feed(False, "urlopen error [WinError 10060] https://api.llm.com/v1", host="127.0.0.1:8797")
    tmp = tempfile.mkdtemp(prefix="p71_")
    p = UH.write_upstream_health(tmp)
    ck("落盘成功", p is not None and Path(p).is_file(), str(p))
    txt = Path(p).read_text(encoding="utf-8")
    data = json.loads(txt)
    ck("文件名", Path(p).name == "upstream_health.json")
    ck("有 pid", isinstance(data.get("pid"), int))
    ck("有 scopes", len(data.get("scopes") or []) == 1)
    ck("读回一致", UH.read_upstream_health(tmp)["buckets_total"] == 1)
    ck("读回标 source=run", UH.read_upstream_health(tmp)["source"] == "run")
    # 脱敏：不许出现本机绝对路径、用户名、key
    bad = re.findall(r"E:\\\\|C:\\\\|mayuh|Users\\\\|AppData|workbuddy|sk-[A-Za-z0-9]{8,}", txt)
    ck("落盘无敏感串", bad == [], str(bad[:2]))
    ck("无 .tmp 残留", not (Path(tmp) / "upstream_health.json.tmp").exists())
    # 空目录读回 None
    tmp2 = tempfile.mkdtemp(prefix="p71b_")
    ck("无文件读回 None", UH.read_upstream_health(tmp2) is None)
    # 损坏文件不抛
    (Path(tmp2) / "upstream_health.json").write_text("{坏", encoding="utf-8")
    ck("坏文件读回 None", UH.read_upstream_health(tmp2) is None)
    # 写失败不抛
    ck("写失败返回 None", UH.write_upstream_health(os.path.join(tmp2, "x", "\0bad")) is None)


def t_one_line():
    ck("空表一行", "未发生" in UH.one_line({"scopes": [], "buckets_total": 0}))
    ck("None 一行", "不可用" in UH.one_line(None))
    bs = C.BreakerSet(n=1, window=60.0)
    C.reset_scopes()
    C.register_scope("LLM 对话", bs)
    bs.feed(False, "HTTP 403 x", host="api.llm.com")
    bs.feed(False, "HTTP 403 x", host="api.llm.com")
    line = UH.one_line(C.health_snapshot())
    ck("开闸进一行", "开闸" in line, line)
    C.reset_scopes()


# ── 5) 真实接线：llm 登记 + pipeline 登记 ────────────────────────
def t_llm_registered():
    fresh()
    import llm
    llm._llm_circuit_reset()
    names = [s["scope"] for s in C.health_snapshot()["scopes"]]
    ck("LLM 已登记", "LLM 对话" in names, str(names))
    ck("登记的是活对象", C.health_snapshot()["scopes"][0]["n"] >= 1)


def t_pipeline_importable():
    """pipeline_steps 里那三行登记不能是"import 期就炸"的写法。"""
    fresh()
    import pipeline_steps     # 能 import 就说明 SingleBreakerView 名字对了
    ck("pipeline_steps 可导入", True)
    src = (ROOT / "webapp" / "pipeline_steps.py").read_text(encoding="utf-8")
    ck("用了 SingleBreakerView", "SingleBreakerView(_breaker" in src)
    ck("没有裸 _make_circuit_view", "_make_circuit_view" not in src)


def t_board_wires():
    src = src_of("board.py")
    ck("board 引入 write_upstream_health", "from upstream_health import write_upstream_health" in src)
    ck("board 调用落盘", "write_upstream_health(output_path)" in src)
    js = (ROOT / "webapp" / "static" / "jobs.js").read_text(encoding="utf-8")
    ck("前端有渲染函数", "function upstreamHealthHtml(" in js)
    ck("详情弹窗调用了它", "${upstreamHealthHtml(job.upstream)}" in js)
    hj = (ROOT / "webapp" / "handlers_jobs.py").read_text(encoding="utf-8")
    ck("接口挂 upstream 字段", 'pub["upstream"]' in hj)


for fn in (t_snapshot_shape, t_snapshot_counts, t_snapshot_sort, t_snapshot_disabled,
           t_single_view, t_registry, t_bad_scope, t_sidecar, t_one_line,
           t_llm_registered, t_pipeline_importable, t_board_wires):
    try:
        fn()
    except Exception as e:
        import traceback
        _fail.append("%s 抛异常 %s" % (fn.__name__, e))
        traceback.print_exc()

print("P71 自测：%d 通过 / %d 失败" % (_ok, len(_fail)))
for f in _fail:
    print("  ✗", f)
sys.exit(1 if _fail else 0)
