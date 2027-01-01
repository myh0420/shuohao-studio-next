#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""上游健康表（run 级）：这次跑有哪些上游被关过闸、省掉了多少次调用。

背景（P68 装出图熔断、P70 装对话熔断之后）：两个熔断器各自记账，各自只在自己的
模块里可见。真出事时想知道"这次 run 到底是谁不行"，只能在两处日志之间拼时间线。

做法与 run_warnings 一模一样，理由也一样：
  1) collect_health() 读 process 级登记表（lanes.circuit.health_snapshot）；
  2) write_upstream_health() 落成 <run>/upstream_health.json；
  3) 报告重渲染时顺手刷新，任务详情页打开时直接读这份 sidecar。

零依赖模块：board.py（渲染报告）、handlers_jobs.py（详情接口）都要用，
而它们都不该为了一个函数互相 import。lanes.circuit 用函数内 import——
服务启动早期不该被 lanes 包拖慢。
"""
import json
import os
import time
from pathlib import Path

SIDECAR_NAME = "upstream_health.json"
# 子进程故障流水账（与 scripts/circuit_journal.py 的 FILE_NAME 保持一致）
JOURNAL_NAME = ".circuit.jsonl"
# P76：复查段（闸开时放出去验的那一段）的结局，由 board_video 写
PROBE_NAME = "video_probe.json"


def read_video_probe(output_path):
    """读复查段结局；没跑过复查/读坏都返回 None。"""
    try:
        p = Path(output_path) / PROBE_NAME
        if not p.is_file():
            return None
        d = json.loads(p.read_text(encoding="utf-8", errors="replace"))
        return d if isinstance(d, dict) and d.get("ok") is not None else None
    except Exception:
        return None


def collect_health():
    """当前进程的上游健康快照（结构见 lanes.circuit.health_snapshot）。"""
    try:
        from lanes.circuit import health_snapshot
        return health_snapshot()
    except Exception as e:
        # 快照失败不能影响报告渲染：给一份"空表 + 原因"，前端照常显示
        return {"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "scopes": [], "opened_total": 0, "skipped_total": 0,
                "buckets_total": 0, "error": str(e)[:160]}


def write_upstream_health(output_path, extra=None):
    """把健康表写进 run 目录，返回落盘路径（失败返回 None，绝不抛）。

    P72：落盘前先把子进程的流水账（<run>/.circuit.jsonl）并进来 —— 否则 ⑨ 视频
    「一段一个进程」里撞的那些同因失败，在表里一个都不会出现。
    """
    try:
        p = Path(output_path)
        p.mkdir(parents=True, exist_ok=True)
        data = collect_health()
        # 子进程流水账：分支在本机 scripts 目录，导入失败就跳过（记账不是主流程）
        try:
            from circuit_journal import merge_into as _merge
            data = _merge(data, p / JOURNAL_NAME)
        except Exception:
            pass
        if isinstance(extra, dict):
            data.update(extra)
        # P76：复查段的结局并进表里。没有复查就不要塞一个 ok=None 的空字段，
        # 否则"没开过闸"和"复查过了"在报告里看起来一样。
        _probe = read_video_probe(p)
        if _probe:
            data["video_probe"] = _probe
        data["pid"] = os.getpid()
        dst = p / SIDECAR_NAME
        tmp = p / (SIDECAR_NAME + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, dst)
        return dst
    except Exception:
        return None


def read_upstream_health(output_path):
    """读 run 目录里的健康表；没有/损坏返回 None（调用方自行决定是否回落实时快照）。"""
    try:
        p = Path(output_path) / SIDECAR_NAME
        if not p.is_file():
            return None
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("source", "run")
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def one_line(data):
    """一行摘要（日志/报告标题用）。"""
    if not isinstance(data, dict):
        return "上游健康表不可用"
    child = int(data.get("child_records") or 0)
    tail = ("；子进程上报 %d 条" % child) if child else ""
    # P76：复查段的结局比"开闸几处"更接近人想知道的事：这次到底救回来没有
    _vp = data.get("video_probe")
    if isinstance(_vp, dict) and _vp.get("ok") is not None:
        tail += ("；复查段 %s 已过" % (_vp.get("seg") or "")) if _vp.get("ok") \
            else ("；复查段 %s 仍失败" % (_vp.get("seg") or ""))
    if data.get("buckets_total", 0) == 0:
        return "未发生同因熔断（%d 个上游域在监%s）" % (len(data.get("scopes") or []), tail)
    if not data.get("opened_total"):
        return "有计数但未开闸（%d 个指纹在计%s）" % (data.get("buckets_total", 0), tail)
    names = []
    for s in data.get("scopes") or []:
        for it in s.get("items") or []:
            if it.get("opened"):
                names.append((it.get("fp") or "?")
                             + ("（子进程）" if it.get("from") == "child" else ""))
    return "开闸 %d 处：%s（累计拦下 %d 次%s）" % (
        data.get("opened_total", 0), "、".join(names[:4]) or "?",
        data.get("skipped_total", 0), tail)
