#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P44：POST /api/run 提交期的分段计时。

为什么单独放一个模块：提交延迟是**用户能直接感知**的那段等待（点"开始生成"→ 卡片出现），
但它散落在 `_h_post_run` 三百多行里，混着校验、目录检查、配置合并、cut 体检、锁内查重、
落库、起线程。这里只做两件事——把散落的时间戳折成有名字的几段，以及（开关打开时）写一行日志。

刻意不做的：不在这里做任何业务判断，也不替调用方编数字。缺哪个时间戳就跳过哪一段，
宁可少一行，也不把差值摊给相邻段。
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG_PATH = ROOT / "logs" / "submit.log"
# P45：提交期明细随任务落盘（产出目录里一份小文件）。时间账读它就能显示
# 「体检 0.9s / 落库 1ms」，不必再开环境变量重现——诊断信息不该只活在日志里。
SUBMIT_FILE = ".submit.json"

# (起点键, 终点键, 中文名)。顺序即用户等待的顺序：
# 校验支路 → 语音探测 → 目录与占用 → 配置与清单 → 组装任务 → 前置检查 →
#   锁内查重与参数 → 落库 → 起线程 → 发响应
# P48：把原来的「校验支路」拆成两段。以前 t_lane 打在语音检查之后，registry 的
# 两行检查和 edge-tts 首次探测被焊在一起——冷的时候 1.5s、被抢 CPU 时到过 31s，
# 光看一段名字根本分不出是"校验慢"还是"探测在等"。
PAIRS = [
    ("t_req", "t_lane", "校验支路"),
    ("t_lane", "t_voice", "语音探测"),
    ("t_voice", "t_dir", "目录与占用"),
    ("t_dir", "t_cfg", "配置与清单"),
    ("t_cfg", "t_create", "组装任务"),
    ("t_create", "t_precheck", "前置检查"),
    ("t_precheck", "t_lock", "等任务锁"),
    ("t_lock", "t_presave", "锁内查重与参数"),
    ("t_presave", "t_saved", "落库"),
    ("t_saved", "t_thread", "起线程"),
    ("t_thread", "t_end", "发响应"),
]

# P47：同一个位置，三条支路干的事不一样，名字就不该一样。键是 PAIRS 里的通用名。
# 为什么必须区分：`t_create → t_precheck` 这一段在 cut 上是"探源片 + 解析剪辑单"
# （几百毫秒、会起 ffprobe 子进程），在 talk/reverse 上只是把已有参数排一下
# （几毫秒）。用同一个名字会让人以为口播每次提交也在做全量体检。
LANE_LABELS = {
    "cut": {"前置检查": "cut 体检"},
    "talk": {"前置检查": "口播预备"},
    "reverse": {"前置检查": "拆片预备"},
}


def label_for(label, lane=""):
    return (LANE_LABELS.get(str(lane or "").strip()) or {}).get(label, label)


def _rows(marks, end, lane):
    """(起点, 终点, 通用名, 本支路名) 四元组，breakdown / breakdown_cpu 共用。"""
    for a, b, label in PAIRS:
        tb = end if b == "t_end" else (marks or {}).get(b)
        ta = (marks or {}).get(a)
        yield a, b, label, tb, ta


def breakdown(marks, end=None, lane=""):
    """时间戳字典 → {中文名: 毫秒}。缺项跳过，不猜、不摊。"""
    out = {}
    for a, b, label, tb, ta in _rows(marks, end, lane):
        if ta is None or tb is None:
            continue
        out[label_for(label, lane)] = round((float(tb) - float(ta)) * 1000.0, 1)
    return out


def breakdown_cpu(cpu, end=None, lane=""):
    """同上，但输入是 `time.thread_time()` 读数 → {中文名: 本线程占用的 CPU 毫秒}。

    为什么要多记一份：同一段 680ms 的墙钟，可能是真在算（CPU≈墙钟），也可能是
    在等 I/O / 等 GIL / 等别的线程（CPU≪墙钟）。两者的修法完全不同——前者要减活，
    后者要减少等待或换异步；只看墙钟会把它们混成一句"这段就是慢"。
    """
    out = {}
    for a, b, label, tb, ta in _rows(cpu, end, lane):
        if ta is None or tb is None:
            continue
        out[label_for(label, lane)] = round((float(tb) - float(ta)) * 1000.0, 1)
    return out


def total_ms(marks, end=None):
    ts = [float(v) for v in (marks or {}).values() if v] + ([float(end)] if end else [])
    return round((max(ts) - min(ts)) * 1000.0, 1) if len(ts) >= 2 else None


def enabled():
    return (os.environ.get("SHUOHAO_SUBMIT_TIMING") == "1"
            or os.environ.get("LANES_TIMING") == "1")


# 时间账一行放不下十个完整段名时的短名（只影响展示，日志里仍是完整名）
SHORT = {
    "校验支路": "校验", "语音探测": "语音", "目录与占用": "目录", "配置与清单": "配置",
    "组装任务": "组装",
    "前置检查": "前置", "cut 体检": "体检", "口播预备": "预备", "拆片预备": "预备",
    "等任务锁": "等锁", "锁内查重与参数": "查重", "落库": "落库",
    "起线程": "起线程", "发响应": "响应",
}

# P47：判定阈值搬到后端。以前前端自己算 CPU 占比，口径一旦分叉，页面说的和
# 落盘证据说的就会是两件事；现在 record() 直接把 verdict 一起写进 .submit.json，
# 页面只负责显示（老任务没有这个字段时才退回前端本地判定）。
VERDICT_MIN_MS = 30.0     # 低于这个量级贴「在算/在等」纯属噪声
WAIT_SHARE = 0.4          # CPU 占比 < 40% → 在等
CALC_SHARE = 0.8          # > 80% → 在算；中间 → 半算半等


def verdict_of(ms, cpu_ms):
    """(墙钟, CPU) → 判定文案。不清楚就不贴标签，宁可留「—」。"""
    ms = float(ms or 0)
    cpu = float(cpu_ms or 0)
    if ms < VERDICT_MIN_MS:
        return "—"
    share = cpu / ms if ms > 0 else 1.0
    pct = int(round(share * 100))
    if share < WAIT_SHARE:
        return "在等 · CPU %d%%" % pct
    if share < CALC_SHARE:
        return "半算半等 · CPU %d%%" % pct
    return "在算"


def segments(wall_marks, cpu_marks=None, end=None, end_cpu=None, lane=""):
    """十段明细 → [{key, label, short, ms, cpu_ms, share, verdict}]（页面直接画这个）。"""
    ms_by = breakdown(wall_marks or {}, end=end, lane=lane)
    cpu_by = breakdown_cpu(cpu_marks or {}, end=end_cpu, lane=lane) if cpu_marks else {}
    total = sum(float(v) for v in ms_by.values()) or 1.0
    out = []
    for label, v in ms_by.items():
        c = cpu_by.get(label)
        out.append({"key": label, "label": label, "short": SHORT.get(label, label),
                    "ms": v, "cpu_ms": c,
                    "share": round(float(v) / total * 100.0, 1),
                    "verdict": verdict_of(v, c) if c is not None else ""})
    return out


def record(output_dir, jid="", wall_marks=None, cpu_marks=None, end=None, end_cpu=None,
           lane="", warm=None):
    """把这次的十段明细写进产出目录的 `.submit.json`（原子替换），返回那份 dict。

    和 `mark()` 的分工：`mark()` 是给运维看的追加日志（要开关）；`record()` 是给
    时间账看的随任务证据（不需要开关，因为用户下次看这条任务时就该看得到）。
    两个都不做业务判断，失败一律吞掉——诊断不能反过来影响提交。

    P49：多收一份 `warm`（预热状态快照）。原因见 `lanes/boot.warm_snapshot()`：
    一条任务是冷是热属于**那一进程**的事实，光看当前进程会张冠李戴。
    """
    if not str(output_dir or "").strip():
        return {}
    try:
        ms = breakdown(wall_marks or {}, end=end, lane=lane)
        if not ms:
            # 一个段都算不出来（时间戳缺失/乱序）就别往产出目录扔个空壳，
            # 否则时间账会读到一份「有文件、没内容」的证据，比没有更误导。
            return {}
        rep = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "jid": str(jid or ""),
               "lane": str(lane or ""), "total_ms": total_ms(wall_marks or {}, end=end),
               "ms": ms}
        if isinstance(warm, dict) and warm.get("state"):
            rep["warm"] = dict(warm)
        if cpu_marks:
            rep["cpu_ms"] = breakdown_cpu(cpu_marks, end=end_cpu, lane=lane)
        # P47：把页面要画的十个段连同判定一起落盘，前端不用再自己算一遍
        rep["segments"] = segments(wall_marks or {}, cpu_marks, end=end, end_cpu=end_cpu,
                                   lane=lane)
        p = Path(output_dir) / SUBMIT_FILE
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, p)
        return rep
    except Exception:
        return {}


def read_record(output_dir):
    """读 `.submit.json`。没有/坏了都返回 {}（时间账不许因此报错）。"""
    try:
        p = Path(output_dir) / SUBMIT_FILE
        if not p.is_file():
            return {}
        d = json.loads(p.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) and isinstance(d.get("ms"), dict) else {}
    except Exception:
        return {}


def brief(rec, min_ms=100.0, max_parts=3):
    """把 `.submit.json` 折成时间账里的一行：只列 ≥min_ms 的段（最多 max_parts 条）。

    为什么设阈值：十段里大半是 0–5ms 的簿记，写进时间账只会把真正贵的那一条淹掉。
    为什么还要「其余」：省掉的段加起来如果不止噪声，就按差值补一句，不假装它们不存在。
    """
    ms = (rec or {}).get("ms") or {}
    if not ms:
        return ""
    items = sorted(((k, float(v)) for k, v in ms.items()), key=lambda x: -x[1])
    picked = [(k, v) for k, v in items if v >= float(min_ms)][:int(max_parts)]
    if not picked:
        # 整段提交都很便宜时（缓存全命中，十几毫秒），也要给出前几名，
        # 否则时间账里就只剩一句「提交期 27ms」，等于没说。
        picked = items[:int(max_parts)]
    shown = sum(v for _, v in picked)
    rest = sum(float(v) for _, v in items) - shown
    bits = ["%s %s" % (SHORT.get(k, k), _sec(v)) for k, v in picked]
    if rest >= float(min_ms):
        bits.append("其余 %s" % _sec(rest))
    return " / ".join(bits)


def _sec(ms):
    ms = float(ms)
    if ms < 1000:
        return "%dms" % int(round(ms))
    return "%.1fs" % (ms / 1000.0)


def mark(jid, ms, total=None, lane="", when=None, cpu_ms=None):
    """开关打开时把一行分段追加到 logs/submit.log。失败一律吞掉（诊断不能影响提交）。

    `ms` 是墙钟分段；`cpu_ms` 给了就一起写（本线程 CPU 分段），便于区分"在算"与"在等"。
    """
    if not enabled():
        return False
    try:
        rec = {"at": when or time.strftime("%Y-%m-%d %H:%M:%S"), "jid": str(jid or ""),
               "lane": str(lane or ""), "total_ms": total, "ms": dict(ms or {})}
        if cpu_ms is not None:
            rec["cpu_ms"] = dict(cpu_ms or {})
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return True
    except Exception:
        return False
