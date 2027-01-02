#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P74 批单测：把 P73 文末四条建议各自落成断言。

① 流水账追加"读回校验"（丢行会让闸门误判成"没撞过"，比重复更糟）
② 跨 run 开闸记忆（remember / recall / gate_decision 的记忆分支）
③ T6 冻帧判据换成"能分辨的最小变化"（量化台阶），真冻住的片子仍然判死
④ 健康小标进任务列表行（后端只读 sidecar，前端只在非 0 时上卡）

跑法：
    python tests/lanes/selftest_p74_batch.py
"""
import json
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
need("output/_tests/p73", "output/_tests/p47/talkp52e", why='p74 读 p73 账与 talk 试片')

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

# ── ① 读回校验 ────────────────────────────────────────────────────────────
ck("① note 有 verify 参数", "verify=True" in src("scripts/circuit_journal.py"))
ck("① 有尾部回读函数", "_tail_line" in src("scripts/circuit_journal.py"))
ck("① 回读扫整窗、不只看最后一行", "def _tail_has(" in src("scripts/circuit_journal.py")
   and "_tail_has(p, rec)" in src("scripts/circuit_journal.py"))
ck("① 有「是不是我写的」判定", "_line_is_mine" in src("scripts/circuit_journal.py"))
ck("① 回读失败会重写一次", "for _attempt in range(2):" in src("scripts/circuit_journal.py"))

with tempfile.TemporaryDirectory() as td:
    p = Path(td) / ".circuit.jsonl"
    okw = cj.note("⑨视频", "HTTP 503 · h:1", opened=True, path=p)
    ck("① 正常写入返回 True", okw is True)
    recs = cj.read(p)
    ck("① 写进去就是一行", len(recs) == 1, str(len(recs)))
    # 手工塞一行被截断的坏行，再写一条：坏行不该影响新记录可读
    with p.open("a", encoding="utf-8") as f:
        f.write('{"ts": "2026-01-01 00:00:00", "pid": 1, "sco')
    cj.note("⑨视频", "HTTP 503 · h:2", count=2, path=p)
    good = [r for r in cj.read(p) if r.get("fp")]
    ck("① 坏行被跳过、好行仍在", len(good) == 2, "good=%d" % len(good))
    ck("① 坏行之后写的能被读到", any(r.get("fp") == "HTTP 503 · h:2" for r in good))

    # 并发 6 个进程各写 3 条：校验的目的就是"一条都不许丢"
    import subprocess
    child = (
        "import sys;sys.path.insert(0,r'%s');sys.path.insert(0,r'%s');"
        "import circuit_journal as c;"
        "[c.note('⑨视频','HTTP 503 · cc',count=1,path=r'%s') for _ in range(3)]"
        % (ROOT / "scripts", ROOT / "webapp", p))
    procs = [subprocess.Popen([sys.executable, "-c", child]) for _ in range(6)]
    for pr in procs:
        pr.wait(timeout=120)
    n_cc = sum(1 for r in cj.read(p) if r.get("fp") == "HTTP 503 · cc")
    ck("① 6 进程 × 3 条都在（允许重复、不许丢）", n_cc >= 18, "实际 %d 条" % n_cc)
    ck("① 但也不许多写（回读要扫整窗）", n_cc <= 19, "实际 %d 条" % n_cc)

# ── ② 跨 run 记忆 ────────────────────────────────────────────────────────
ck("② 有 remember/recall", "def remember(" in src("scripts/circuit_journal.py")
   and "def recall(" in src("scripts/circuit_journal.py"))
ck("② 默认 TTL 6 小时", abs(cj.MEMORY_TTL - 21600.0) < 1e-6, str(cj.MEMORY_TTL))

with tempfile.TemporaryDirectory() as td:
    mem = Path(td) / "upstream_state.json"
    jr = Path(td) / ".circuit.jsonl"
    ck("② 记之前读不到", cj.recall("⑨视频", path=mem) is None)
    ck("② remember 落盘成功", cj.remember("⑨视频", "HTTP 503 · api", host="api", path=mem) is True)
    m = cj.recall("⑨视频", path=mem)
    ck("② 读得到指纹", (m or {}).get("fp") == "HTTP 503 · api", str(m))
    ck("② 带主机", (m or {}).get("host") == "api", str(m))
    ck("② 年龄是小数秒", isinstance((m or {}).get("age"), float), str(m))
    ck("② 别的域读不到", cj.recall("③出图", path=mem) is None)
    ck("② 过期就不算", cj.recall("⑨视频", path=mem, ttl=0.001,
                                now=time.time() + 10) is None)
    ck("② 记忆文件是原子写（先 tmp 再 replace）",
       "os.replace(tmp, p)" in src("scripts/circuit_journal.py"))

    # 闸门：本 run 没账、记忆里有 → 跳过，并说明是"上一次 run"
    d = cj.gate_decision("⑨视频", path=jr, window=900, memory=mem, memory_ttl=6 * 3600)
    ck("② 只有记忆也能跳过", d.get("skip") is True, str(d))
    ck("② 来源标成 memory", d.get("source") == "memory", str(d))
    ck("② 理由里说清是上一次 run", "上一次 run" in (d.get("reason") or ""), d.get("reason"))
    # 关掉记忆就退回"只看本 run"
    d2 = cj.gate_decision("⑨视频", path=jr, window=900, memory=mem, memory_ttl=0)
    ck("② memory_ttl=0 时不看记忆", d2.get("skip") is False, str(d2))
    # 本 run 有账时来源应该是 run，不是 memory
    cj.note("⑨视频", "HTTP 503 · fresh", opened=True, path=jr)
    d3 = cj.gate_decision("⑨视频", path=jr, window=900, memory=mem, memory_ttl=6 * 3600)
    ck("② 本 run 有账时来源是 run", d3.get("source") == "run", str(d3))

bv = src("webapp/board_video.py")
ck("② board_video 传 memory_ttl", "memory_ttl=_gate_mem_ttl" in bv)
ck("② 跳过时写进记忆", "remember as _remember" in bv)
ck("② 配置键 video_circuit_memory_hours", "video_circuit_memory_hours" in bv)
ck("② server 有该键与默认值", '"video_circuit_memory_hours": 6' in src("webapp/server.py"))
ck("② 告警里写明怎么关", "video_circuit_memory_hours 调，设 0 关记忆" in bv)

# ── ③ 冻帧换量纲 ─────────────────────────────────────────────────────────
ck("③ 有量化台阶函数", "def _quant_px(" in src("scripts/check_talk.py"))
ck("③ 返回 quant_px/frozen_thr_px", "quant_px" in src("scripts/check_talk.py")
   and "frozen_thr_px" in src("scripts/check_talk.py"))
ck("③ 判冻按「一窗净位移」而不是逐帧差分",
   "def _freeze_units(" in src("scripts/check_talk.py")
   and "abs(ser[i + window] - ser[i]) < need" in src("scripts/check_talk.py"))
# 量化台阶 5px、每步 3px → 每 2 个采样点才换一档，窗口给 3 个点
w3, f3, n3 = ct._freeze_units([3 * i for i in range(30)], step=3.0, quant=5.0)
ck("③ 正常推进的片子窗口=3、冻 0", (w3, f3) == (3, 0), "%r" % ((w3, f3, n3),))
# 来回抖一个档位（100↔101）：逐帧差分看不出冻，净位移也判得出来
wob = [100, 101] * 20
w4, f4, n4 = ct._freeze_units(wob, step=3.0, quant=5.0)
ck("③ 原地抖动判成冻", f4 == n4 and n4 > 0, "%r" % ((f4, n4),))
# 后 10 个采样点停住：前半段不算冻，后半段算
stall = [3 * i for i in range(20)] + [57] * 10
w5, f5, n5 = ct._freeze_units(stall, step=3.0, quant=5.0)
ck("③ 后段长停被抓到、前段不误伤", 5 <= f5 <= 12, "frozen=%d/%d" % (f5, n5))
ck("③ 完全没有量化台阶时窗口退到 2", ct._freeze_units([0], step=3.0, quant=1.0)[0] == 2)
ck("③ 不同取值少于 3 个时退化成 1px", ct._quant_px([100, 100, 100]) == 1.0)
ck("③ 台阶按相邻不同值的中位间隔", ct._quant_px([0, 6, 12, 18]) == 6.0,
   str(ct._quant_px([0, 6, 12, 18])))
ck("③ 宽度参差时取中位而不是最大", ct._quant_px([0, 3, 9, 15, 21]) == 6.0,
   str(ct._quant_px([0, 3, 9, 15, 21])))
ck("③ 台阶有上限 64", ct._quant_px([0, 500, 1000]) <= 64.0, str(ct._quant_px([0, 500, 1000])))
# 判定仍以 10% 为线：把序列摊成"每步 6px 一跳"，判冻阈值 3px，不算冻
ck("③ 6px 一跳的序列不算冻帧", ct._quant_px([0, 6, 12, 18, 24]) == 6.0)

# 真片：p73 那两条二次编码后的竖屏片（同一份，4px / 7px）
P73 = ROOT / "output" / "_tests" / "p73"
if P73.is_dir():
    for tag, w in (("bar_1080x1920_4_re", 720), ("bar_1080x1920_7_re", 720)):
        f = P73 / ("%s.mp4" % tag)
        if not f.is_file():
            continue
        m = ct.probe_hud_motion(str(f), total=8.0, w=w)
        ck("③ %s 有量化台阶" % tag, float(m.get("quant_px") or 0) >= 2.0,
           "quant=%r" % m.get("quant_px"))
        ck("③ %s 阈值抬到台阶量级" % tag,
           float(m.get("frozen_thr_px") or 0) > 0.5 * float(m.get("step_px") or 0),
           "thr=%r step=%r" % (m.get("frozen_thr_px"), m.get("step_px")))
        ck("③ %s 不再误判成冻帧" % tag, m.get("verdict") != "frozen",
           "verdict=%r frozen=%r" % (m.get("verdict"), m.get("frozen_pct")))
    # 真冻住的夹具必须还判死（P52 那条）
    F52 = ROOT / "output" / "_tests" / "p47" / "talkp52e" / "final" / "E01.mp4"
    if F52.is_file():
        m = ct.probe_hud_motion(str(F52), total=8.436, w=1920)
        ck("③ P52 真冻帧仍判死", m.get("verdict") == "frozen"
           or m.get("verdict") == "jump", "verdict=%r" % m.get("verdict"))
        probs, _ = ct.judge_hud(m)
        ck("③ P52 的问题清单非空", bool(probs), str(probs)[:120])
else:
    ck("③ p73 取样目录缺失", False)

# ── ④ 列表行健康小标 ─────────────────────────────────────────────────────
hj = src_norm("handlers_jobs.py")
ck("④ 有 _health_flags", "def _health_flags(" in hj)
ck("④ 只读 sidecar 不扫目录", 'upstream_health.json' in hj and "rglob" not in hj)
ck("④ 全 0 时返回空（常态不占位）", "if not (o or s):" in hj)
ck("④ 列表项挂 health", 'item["health"] = _hf' in hj)

core = src("webapp/static/core.js")
ck("④ 有 _jobHealthBadge", "function _jobHealthBadge(" in core)
ck("④ 只在非 0 时上卡", "if (!opened && !skipped) return '';" in core)
ck("④ 行里用上它", "_jobHealthBadge(j.health)" in core)
ck("④ 文案带开闸/拦下", "开闸 " in core and "拦下 " in core)

try:
    import handlers_jobs as HJ  # noqa: E402
    demo = "output/_tests/p73"
    hf = HJ._health_flags(demo)
    ck("④ 真 sidecar 读出开闸 1 处", hf.get("opened") == 1, str(hf))
    ck("④ 没有 sidecar 的目录返回空", HJ._health_flags("output/_tests/p47/talkp54c") == {})
    ck("④ 空路径不炸", HJ._health_flags("") == {})
except Exception as e:  # noqa: BLE001
    ck("④ handlers_jobs 可导入", False, str(e))

print("P74 批单测：%d 项通过，%d 项失败" % (_ok, len(_bad)))
for b in _bad:
    print("  ✗ " + b)
sys.exit(1 if _bad else 0)
