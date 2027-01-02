#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P75 批单测：把 P74 文末四条建议各自落成断言。

① 闸开之后放一段真跑（复查段）+ 成功记录能把闸解开（闸不能是单向阀）
② 跨 run 记忆的"成功"位与 forget（已恢复就别拦、别等 TTL）
③ 判冻窗口与上限做成参数（灵敏度 / 误杀率分开验）
④ 列表行健康小标走短 TTL 缓存（轮询接口不该每次重新 stat）

跑法：
    python tests/lanes/selftest_p75_batch.py
"""
import json
import socket
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "scripts", ROOT / "webapp"):
    sys.path.insert(0, str(p))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # tests/（P187：让 _src 可 import）
from _src import src_norm, src_of, src_path  # noqa: E402  P187：拆包后按碎片拼回原文件文本

from _fixtures import need  # noqa: E402  P192：缺历史产物夹具就 SKIP，不当失败
need("output/_tests/p73", "output/_tests/p47/talkp52e", why='p75 读 p73 账与 talk 试片')

_ok = 0
_bad = []


def ck(name, cond, extra=""):
    global _ok
    if cond:
        _ok += 1
    else:
        _bad.append("%s %s" % (name, extra))


def src(rel):
    return src_of(rel)  # P187：统一走 _src.src_of


import circuit_journal as cj  # noqa: E402
import check_talk as ct       # noqa: E402

# ── ① 成功记录能解闸（流水账层面） ──────────────────────────────────────
ck("① 有成功记账函数", "def note_ok(" in src("scripts/circuit_journal.py"))
with tempfile.TemporaryDirectory() as td:
    j = Path(td) / ".circuit.jsonl"
    cj.note("⑨视频", "HTTP 503 · h:1", host="h:1", opened=True, path=j)
    st = cj.opened_recent("⑨视频", path=j, window=900)
    ck("① 开闸记录读得出来", st.get("open") is True, str(st))
    ck("① 开闸记录带主机名（复查要用）", st.get("host") == "h:1", str(st))
    ck("① 成功记账写进去了", cj.note_ok("⑨视频", fp="HTTP 503 · h:1", host="h:1", path=j) is True)
    st2 = cj.opened_recent("⑨视频", path=j, window=900)
    ck("① 成功之后闸就开了", st2.get("open") is False, str(st2))
    ck("① 解闸线索可追溯", st2.get("closed_by") == "ok", str(st2))
    g = cj.gate_decision("⑨视频", path=j, window=900, memory=Path(td) / "m.json",
                         memory_ttl=3600)
    ck("① 闸门不再跳过", g.get("skip") is False, str(g))
    # 再撞一次又该关上（成功只解掉它之前的那一次）
    cj.note("⑨视频", "HTTP 503 · h:1", host="h:1", opened=True, path=j)
    g2 = cj.gate_decision("⑨视频", path=j, window=900, memory=Path(td) / "m.json",
                          memory_ttl=3600)
    ck("① 再撞一次闸重新关上", g2.get("skip") is True, str(g2))
    # 成功记录不占故障表的行，只单独计数
    snap = cj.merge_into({"scopes": []}, path=j)
    ck("① 成功记录不进故障表", snap.get("buckets_total") == 1, str(snap.get("buckets_total")))
    ck("① 成功条数单独计", snap.get("child_oks") == 1, str(snap.get("child_oks")))

bv = src("webapp/board_video.py")
ck("① 有复查段开关", "video_circuit_probe" in bv)
ck("① 第一次被拦放一段真跑", "_gate_probe_used = True" in bv)
ck("① 复查成功的步骤写得出来", "⑨视频·开闸解除" in bv)
ck("① 出片成功就写成功记录", "note_ok as _note_ok" in bv)
ck("① 收尾告警写明复查结果", "已放 %s 先去验一次" in bv)
ck("① server 有默认值", '"video_circuit_probe": "on"' in src("webapp/server.py"))

# ── ② 记忆的成功位与 forget ────────────────────────────────────────────
with tempfile.TemporaryDirectory() as td:
    m = Path(td) / "upstream_state.json"
    jr = Path(td) / "run.jsonl"
    cj.remember("⑨视频", "HTTP 503 · h:9", host="h:9", path=m)
    r1 = cj.recall("⑨视频", path=m)
    ck("② 失败记录 hits=1", (r1 or {}).get("hits") == 1, str(r1))
    ck("② 失败记录 ok=False", (r1 or {}).get("ok") is False, str(r1))
    g1 = cj.gate_decision("⑨视频", path=jr, window=900, memory=m, memory_ttl=3600)
    ck("② 失败记忆会拦", (g1.get("skip") is True and g1.get("source") == "memory"), str(g1))
    ck("② 拦的理由带主机", g1.get("host") == "h:9", str(g1))
    cj.remember("⑨视频", "HTTP 503 · h:9", host="h:9", path=m, ok=True)
    r2 = cj.recall("⑨视频", path=m)
    ck("② 成功覆盖后 ok=True", (r2 or {}).get("ok") is True, str(r2))
    ck("② 成功不加 hits（成功不是一次「撞」）", (r2 or {}).get("hits") == 1, str(r2))
    g2 = cj.gate_decision("⑨视频", path=jr, window=900, memory=m, memory_ttl=3600)
    ck("② 成功之后不再拦", g2.get("skip") is False, str(g2))
    ck("② 放行理由说清是成功", g2.get("source") == "memory-ok", str(g2))
    ck("② forget 抹得掉", cj.forget("⑨视频", path=m) == 1)
    ck("② 抹掉后读不到", cj.recall("⑨视频", path=m) is None)
    ck("② 抹空了的域不留在文件里",
       json.loads(m.read_text(encoding="utf-8")) == {}, m.read_text(encoding="utf-8"))
    ck("② 别的域不受影响", (cj.remember("③出图", "HTTP 403 · h", path=m)
                        and cj.forget("⑨视频", path=m) is not None))

# 探活：真开一个监听口，建成/关掉各测一次
with tempfile.TemporaryDirectory():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    up = cj.probe_host("127.0.0.1:%d" % port, timeout=1.0)
    ck("② 端口在听就探得通", up.get("reachable") is True, str(up))
    ck("② 探活记下端口", up.get("port") == port, str(up))
    ck("② 探活给出毫秒", isinstance(up.get("ms"), float), str(up))
    srv.close()
    down = cj.probe_host("127.0.0.1:%d" % port, timeout=0.5)
    ck("② 端口关了探不通", down.get("reachable") is False, str(down))
    ck("② 探不通要说原因", bool(down.get("why")), str(down))
    ck("② 没主机名直接放过", cj.probe_host("") .get("reachable") is False)

# ── ③ 判冻窗口 / 上限做成参数 ──────────────────────────────────────────
ck("③ probe 收 freeze_window", "freeze_window=None, frozen_max=None" in src("scripts/check_talk.py"))
ck("③ CLI 有两个新开关", "--hud-freeze-window" in src("scripts/check_talk.py")
   and "--hud-freeze-max" in src("scripts/check_talk.py"))
ser = [3 * i for i in range(30)]
ck("③ 显式窗口优先", ct._freeze_units(ser, 3.0, 5.0, window=5)[0] == 5)
ck("③ 显式窗口最小 2", ct._freeze_units(ser, 3.0, 5.0, window=1)[0] == 2)
ck("③ 不给窗口才按台阶推", ct._freeze_units(ser, 3.0, 5.0)[0] == 3)
# 同一段"每 2 个点停一次"的序列：窗口 2 判得出来，窗口 6 判不出来
step2 = []
v = 0
for i in range(40):
    if i % 3 == 0:
        v += 6
    step2.append(v)
w_small, f_small, n_small = ct._freeze_units(step2, 3.0, 5.0, window=2)
w_big, f_big, n_big = ct._freeze_units(step2, 3.0, 5.0, window=6)
ck("③ 小窗口更灵敏", f_small > f_big, "%s vs %s" % (f_small, f_big))

P73 = ROOT / "output" / "_tests" / "p73"
CLIP = P73 / "bar_1080x1920_4_re.mp4"
if CLIP.is_file():
    m2 = ct.probe_hud_motion(str(CLIP), total=8.0, w=720, freeze_window=2)
    ck("③ 窗口写进结果", m2.get("freeze_window") == 2, str(m2.get("freeze_window")))
    ck("③ 阈值随窗口缩放", abs((m2.get("frozen_thr_px") or 0) - m2["step_px"]) < 0.02,
       str(m2.get("frozen_thr_px")))
    m25 = ct.probe_hud_motion(str(CLIP), total=8.0, w=720, frozen_max=0.25)
    ck("③ 上限写进结果", abs((m25.get("frozen_max_pct") or 0) - 25.0) < 0.05,
       str(m25.get("frozen_max_pct")))
    # 上限抬到 100% 时，同一段"冻住"的片子不再被判死
    F52 = ROOT / "output" / "_tests" / "p47" / "talkp52e" / "final" / "E01.mp4"
    if F52.is_file():
        strict = ct.probe_hud_motion(str(F52), total=8.436, w=1920)
        loose = ct.probe_hud_motion(str(F52), total=8.436, w=1920, frozen_max=1.0)
        ck("③ 上限能改判定（默认判死）", strict.get("frozen_pct", 0) > 10, str(strict.get("frozen_pct")))
        ck("③ 上限放到 100% 后同样数据不判死", loose.get("frozen_max_pct") == 100.0
           and abs(loose.get("frozen_pct") - strict.get("frozen_pct")) < 0.05,
           "%s vs %s" % (loose.get("frozen_pct"), strict.get("frozen_pct")))
    # judge_hud 的上限必须跟着参数走，否则报告上写着 10% 却按别的数判
    fake = {"verdict": "frozen", "frozen_pct": 30.0, "frozen": 9, "series": 31,
            "frozen_cmp": 30, "max_jump_steps": 0.5, "step_px": 3.0, "fps": 30,
            "samples": 32, "stride": 1, "freeze_window": 3, "frozen_thr_px": 4.5,
            "quant_px": 5.0}
    p_strict, _ = ct.judge_hud(fake)
    p_loose, _ = ct.judge_hud(fake, frozen_max=0.5)
    ck("③ 默认上限 10% 时 30% 报问题", len(p_strict) == 1, str(p_strict)[:80])
    ck("③ 上限 50% 时同样数据不报", len(p_loose) == 0, str(p_loose)[:80])
    ck("③ 报的文案里上限跟着参数", "上限 50%" in (ct.judge_hud(dict(fake, frozen_pct=60.0),
                                                       frozen_max=0.5)[0] or [""])[0])
else:
    ck("③ 取样目录缺失", False)

# ── ④ 列表健康小标缓存 ────────────────────────────────────────────────
try:
    import handlers_jobs as HJ  # noqa: E402
    HJ._HEALTH_CACHE.clear()
    demo = "output/_tests/p73"
    t0 = 1000.0
    a = HJ._health_flags_cached(demo, now=t0)
    b = HJ._health_flags_cached(demo, now=t0 + 1.0)
    ck("④ 3 秒内命中缓存（同一对象）", a is b, "%r %r" % (a, b))
    ck("④ 缓存里读到真开闸数", a.get("opened") == 1, str(a))
    n_before = len(HJ._HEALTH_CACHE)
    JJ = HJ._health_flags_cached("output/_tests/p47/talkp54c", now=t0 + 1.0)
    ck("④ 没有 sidecar 的行返回空", JJ == {})
    ck("④ 空结果也缓存住（不然每次都 stat）", len(HJ._HEALTH_CACHE) > n_before)
    ck("④ 过期后会重新读", HJ._health_flags_cached(demo, now=t0 + HJ._HEALTH_TTL + 0.1) is not a)
    ck("④ 空 rel 不缓存也不炸", HJ._health_flags_cached("") == {})
    HJ._HEALTH_CACHE.clear()
    ck("④ 缓存有上限常量", HJ._HEALTH_MAX >= 500, str(HJ._HEALTH_MAX))
    src_h = src_norm("handlers_jobs.py")
    # 列表循环用 `_rel` 提出一次，三样都走缓存版。
    # P77：三样被收敛进 `_facts_for()`（L2 索引 + L1 缓存的唯一入口），所以锁两件事——
    # ① 真算那一层（`_facts_live`）必须是三个缓存版，不许直调慢函数；
    # ② 列表循环必须经过 `_facts_for`，不许自己算。
    ck("④ 列表行用缓存版（健康小标）", "_health_flags_cached(rel)" in src_h)
    ck("④ 列表行用缓存版（产出旗标）", "_flags_cached(rel)" in src_h)
    ck("④ 列表行用缓存版（小说名）", "_title_cached(rel)" in src_h)
    ck("④ 列表行经 _facts_for 取事实", "_facts_for(" in src_h and "item.update(_fl)" in src_h)
    ck("④ 循环里不再直调三样慢函数",
       "_job_output_flags(item.get" not in src_h
       and "novel_title_from_output(item.get" not in src_h)
except Exception as e:  # noqa: BLE001
    ck("④ handlers_jobs 可导入", False, str(e))

print("P75 批单测：%d 项通过，%d 项失败" % (_ok, len(_bad)))
for b in _bad:
    print("  ✗ " + b)
sys.exit(1 if _bad else 0)
