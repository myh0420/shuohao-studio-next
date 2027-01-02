#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P72 自测：子进程的闸，父进程看得见。

三件事分开验：
  1) 流水账本身（路径解析 / 追加 / 读回 / 上限 / 合并语义）；
  2) **真跨进程**：起 3 个子进程各写几条，父进程合并后 pid 数与计数都对；
  3) 发请求层（provider_gen._http）：同一台主机撞够 N 次就停手、不再空睡退避，
     并且开闸这件事真的落进了流水账。
"""
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # tests/（P187：让 _src 可 import）
from _src import src_of  # noqa: E402  P187：拆包后按碎片拼回原文件文本

import circuit_journal as J
import upstream_health as UH

_ok = 0
_fail = []


def ck(name, cond, extra=""):
    global _ok
    if cond:
        _ok += 1
    else:
        _fail.append("%s %s" % (name, extra))


# ── 1) 流水账 ────────────────────────────────────────────────
def t_path():
    os.environ.pop(J.ENV_PATH, None)
    os.environ.pop(J._USAGE_ENV, None)
    ck("无 env → None", J.path_for() is None)
    os.environ[J._USAGE_ENV] = os.path.join(tempfile.gettempdir(), "x", ".usage.jsonl")
    ck("从 usage 同目录推", str(J.path_for()).endswith(".circuit.jsonl"), str(J.path_for()))
    os.environ[J.ENV_PATH] = os.path.join(tempfile.gettempdir(), "y", ".circuit.jsonl")
    ck("显式 env 优先", "y" in str(J.path_for()))
    ck("参数优先", "z" in str(J.path_for(os.path.join(tempfile.gettempdir(), "z", "j.jsonl"))))
    os.environ.pop(J.ENV_PATH, None)
    os.environ.pop(J._USAGE_ENV, None)


def t_note_read():
    d = Path(tempfile.mkdtemp(prefix="p72a_"))
    p = d / ".circuit.jsonl"
    ck("写成功", J.note("⑨视频", fp="HTTP 503 · api.x", host="api.x",
                        count=1, skipped=0, opened=False, note="第 1 次", path=p))
    J.note("⑨视频", fp="HTTP 503 · api.x", host="api.x", count=2, skipped=1,
           opened=True, note="开闸", path=p)
    recs = J.read(p)
    ck("两行", len(recs) == 2, str(len(recs)))
    ck("有 pid", isinstance(recs[0].get("pid"), int))
    ck("有 ts", bool(recs[0].get("ts")))
    ck("字段齐", set(recs[1]) >= {"ts", "pid", "scope", "fp", "host", "count", "skipped", "opened"})
    txt = p.read_text(encoding="utf-8")
    ck("无敏感串", re.findall(r"E:\\\\|C:\\\\|mayuh|Users\\\\|AppData|workbuddy", txt) == [])
    # 坏行跳过
    with p.open("a", encoding="utf-8") as f:
        f.write("{这不是 json\n\n")
    ck("坏行不炸", len(J.read(p)) == 2)
    # 无路径 → False，不抛
    ck("无路径 no-op", J.note("x", fp="y", path=None) is False or J.path_for() is not None)
    # 写不进去（父路径是文件）→ False
    bad = d / "notadir"
    bad.write_text("x", encoding="utf-8")
    ck("写失败返回 False", J.note("x", fp="y", path=bad / "sub" / "j.jsonl") is False)
    # 上限
    old = J.MAX_LINES
    J.MAX_LINES = 3
    d2 = Path(tempfile.mkdtemp(prefix="p72b_"))
    p2 = d2 / ".circuit.jsonl"
    for i in range(6):
        J.note("⑨视频", fp="HTTP 503 · api.x", path=p2)
    J.MAX_LINES = old
    ck("上限生效", len(J.read(p2)) == 3, str(len(J.read(p2))))


def t_merge():
    d = Path(tempfile.mkdtemp(prefix="p72c_"))
    p = d / ".circuit.jsonl"
    J.note("⑨视频", fp="HTTP 503 · api.v", host="api.v", count=1, path=p)
    J.note("⑨视频", fp="HTTP 503 · api.v", host="api.v", count=1, path=p)
    J.note("⑨视频", fp="HTTP 503 · api.v", host="api.v", count=2, skipped=5,
           opened=True, path=p)
    J.note("④b出图", fp="WinError 10060 · api.i", host="api.i", count=1, opened=True, path=p)
    snap = {"scopes": [{"scope": "③出图", "enabled": True, "n": 3, "window": 900.0,
                        "buckets": 1, "opened": 1, "skipped": 18,
                        "items": [{"fp": "WinError 10060 · api.i", "host": "api.i",
                                   "count": 3, "skipped": 18, "opened": True}]}],
            "opened_total": 1, "skipped_total": 18, "buckets_total": 1}
    out = J.merge_into(snap, p)
    names = [s["scope"] for s in out["scopes"]]
    ck("原域保留", "③出图" in names, str(names))
    ck("新域补上", "⑨视频" in names and "④b出图" in names, str(names))
    vid = [s for s in out["scopes"] if s["scope"] == "⑨视频"][0]
    ck("子进程行标 from", vid["items"][0].get("from") == "child")
    ck("次数累加", vid["items"][0]["count"] == 4, str(vid["items"][0]))
    ck("拦下累加", vid["items"][0]["skipped"] == 5)
    ck("开闸 or", vid["items"][0]["opened"] is True)
    ck("pids 计数", vid["items"][0]["pids"] >= 1)
    ck("域内 buckets", vid["buckets"] == 1)
    ck("图域补上", any(s["scope"] == "④b出图" for s in out["scopes"]))
    ck("chid_records", out["child_records"] == 4, str(out.get("child_records")))
    ck("总数重算 opened", out["opened_total"] == 3, str(out["opened_total"]))
    ck("总数重算 skipped", out["skipped_total"] == 23, str(out["skipped_total"]))
    ck("总数重算 buckets", out["buckets_total"] == 3, str(out["buckets_total"]))
    ck("一行摘要提到子进程", "子进程" in UH.one_line(out), UH.one_line(out))
    # 没有流水账时不改快照
    snap2 = {"scopes": [], "opened_total": 0, "skipped_total": 0, "buckets_total": 0}
    out2 = J.merge_into(snap2, d / "nope.jsonl")
    ck("空账不动", out2["scopes"] == [] and out2["child_records"] == 0)


def t_real_processes():
    """真跨进程：三个独立进程各写两条，父进程合并后 pid=3。"""
    d = Path(tempfile.mkdtemp(prefix="p72d_"))
    p = d / ".circuit.jsonl"
    code = (
        "import sys,os,time;sys.path.insert(0, r'%s');"
        "import circuit_journal as J;"
        "p=r'%s';"
        "[J.note('⑨视频', fp='HTTP 503 · api.v', host='api.v', count=1, path=p) for _ in range(2)]"
        % (str(ROOT / "scripts"), str(p))
    )
    procs = [subprocess.Popen([sys.executable, "-c", code],
                              env={**os.environ, "PYTHONNOUSERSITE": "1"})
             for _ in range(3)]
    ck("三个子进程都退出 0", [q.wait(timeout=60) for q in procs] == [0, 0, 0])
    snap = J.merge_into({"scopes": []}, p)
    vid = snap["scopes"][0]
    ck("跨进程 6 条", vid["items"][0]["count"] == 6, str(vid["items"][0]))
    ck("跨进程 3 个 pid", vid["items"][0]["pids"] == 3, str(vid["items"][0]))


# ── 2) 发请求层 ──────────────────────────────────────────────
class _H(BaseHTTPRequestHandler):
    hits = 0
    code = 503

    def do_POST(self):
        type(self).hits += 1
        body = json.dumps({"error": {"type": "upstream_overloaded", "retry_after_sec": 1}}).encode()
        self.send_response(self.code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def _serve():
    srv = HTTPServer(("127.0.0.1", 0), _H)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    return srv, srv.server_address[1]


def t_http_breaker():
    import provider_gen as PG
    d = Path(tempfile.mkdtemp(prefix="p72e_"))
    journal = d / ".circuit.jsonl"
    url_ok = "http://127.0.0.1:%d/videos"

    def run(env_extra, tries=4, jp=None):
        PG._CHILD_BREAKERS.clear()
        _H.hits = 0
        old = {k: os.environ.get(k) for k in
               ("SHUOHAO_CIRCUIT_JOURNAL", "SHUOHAO_CHILD_CIRCUIT", "SHUOHAO_CHILD_CIRCUIT_N")}
        os.environ["SHUOHAO_CIRCUIT_JOURNAL"] = str(jp or journal)
        os.environ.update(env_extra)
        t0 = time.time()
        err = ""
        try:
            PG.httpc._http("POST", url_ok % _port, {"model": "x"}, {"Authorization": "Bearer k"})
        except Exception as e:
            err = str(e)
        dt = time.time() - t0
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        return _H.hits, dt, err

    srv, _port = _serve()
    try:
        hits_off, dt_off, err_off = run({"SHUOHAO_CHILD_CIRCUIT": "off"})
        ck("关闸时重试 4 次", hits_off == 4, str(hits_off))
        ck("关闸时报『重试耗尽』", "重试耗尽" in err_off, err_off[:80])
        j_on = d / "on.jsonl"
        hits_on, dt_on, err_on = run({"SHUOHAO_CHILD_CIRCUIT": "on", "SHUOHAO_CHILD_CIRCUIT_N": "3"}, jp=j_on)
        ck("开闸后第 3 次就停", hits_on == 3, str(hits_on))
        ck("开闸报同因熔断", "同因熔断" in err_on, err_on[:80])
        ck("省掉退避", dt_on < dt_off, "on=%.1fs off=%.1fs" % (dt_on, dt_off))
        recs = [r for r in J.read(j_on) if r.get("scope") == "⑨视频"]
        ck("落账 3 条", len(recs) == 3, str(len(recs)))
        ck("最后一条是开闸", recs and recs[-1]["opened"] is True, str(recs[-1:]))
        ck("账里带指纹", recs and recs[0]["fp"].startswith("HTTP 503"), str(recs[:1]))
        ck("账里带主机端口", recs and (":%d" % _port) in recs[0]["host"], str(recs[:1]))
        ck("账里 not 带 key", "Bearer" not in j_on.read_text(encoding="utf-8"))
        # 段内第二次调用：闸已开 → 一次请求都不发
        _H.hits = 0
        os.environ["SHUOHAO_CIRCUIT_JOURNAL"] = str(j_on)
        try:
            PG.httpc._http("POST", url_ok % _port, {"model": "x"}, {})
            err2 = ""
        except Exception as e:
            err2 = str(e)
        os.environ.pop("SHUOHAO_CIRCUIT_JOURNAL", None)
        ck("已开闸零请求", _H.hits == 0, str(_H.hits))
        ck("已开闸直接失败", "同因熔断" in err2, err2[:80])
    finally:
        srv.shutdown()


def t_http_network():
    """连不上（端口没开）：n=1 时第一次就停手，不该睡满 8 秒。"""
    import provider_gen as PG
    PG._CHILD_BREAKERS.clear()
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()     # 端口空出来 → 连接必被拒
    d = Path(tempfile.mkdtemp(prefix="p72f_"))
    os.environ["SHUOHAO_CIRCUIT_JOURNAL"] = str(d / ".circuit.jsonl")
    os.environ["SHUOHAO_CHILD_CIRCUIT_N"] = "1"
    # P93：别再拿墙钟当判据。Windows 上连一个关掉的端口本身就可能耗掉
    # 1～3 秒（SYN 重试），墙钟阈值会随机器负载假红一次。这里把退避申请
    # 记下来：熔断的意义是"一次都不申请 sleep"，申请了就是 bug。
    real_sleep = PG.state.time.sleep
    asked = []

    def _spy_sleep(sec):
        asked.append(float(sec))
        real_sleep(min(0.02, float(sec)))

    PG.state.time.sleep = _spy_sleep
    t0 = time.time()
    try:
        PG.httpc._http("POST", "http://127.0.0.1:%d/videos" % port, {"a": 1}, {}, tries=4)
        err = ""
    except Exception as e:
        err = str(e)
    finally:
        PG.state.time.sleep = real_sleep
    dt = time.time() - t0
    os.environ.pop("SHUOHAO_CIRCUIT_JOURNAL", None)
    os.environ.pop("SHUOHAO_CHILD_CIRCUIT_N", None)
    ck("网络错也熔断", "同因熔断" in err, err[:80])
    ck("一次退避都没申请", not asked, "申请了 %s 秒" % (asked,))
    ck("墙钟也没拖到 8s", dt < 6.0, "%.2fs" % dt)
    ck("网络错落账", len(J.read(d / ".circuit.jsonl")) >= 1)


def t_wires():
    src = (ROOT / "webapp" / "pipeline.py").read_text(encoding="utf-8")
    ck("父进程注入流水账路径", "SHUOHAO_CIRCUIT_JOURNAL" in src)
    uh = (ROOT / "webapp" / "upstream_health.py").read_text(encoding="utf-8")
    ck("落盘前合并", "merge_into" in uh)
    pg = src_of("scripts/provider_gen.py")
    ck("_http 里有闸", "_cbs.feed(False" in pg)
    ck("成功复位", "_cbs.feed(True" in pg)


def t_gate():
    """P73：派发前闸门。判据写死三条，谁都不能悄悄放宽。"""
    d = Path(tempfile.mkdtemp(prefix="p73a_"))
    p = d / ".circuit.jsonl"
    now = time.time()
    ck("没账 → 不跳", J.gate_decision("⑨视频", path=p, window=900)["skip"] is False)
    ck("没账 → 无理由", J.gate_decision("⑨视频", path=p, window=900)["reason"] == "")
    # 5 分钟前开闸 → 跳
    J.note("⑨视频", fp="HTTP 503 · api.v", host="api.v", count=3, opened=True,
           path=p, ts=time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - 300)))
    st = J.opened_recent("⑨视频", path=p, window=900, now=now)
    ck("5分钟内算开闸", st["open"] is True, str(st))
    ck("年龄约 300s", 295 < (st["age"] or 0) < 310, str(st["age"]))
    ck("指纹带出", st["fp"].startswith("HTTP 503"), str(st["fp"]))
    ck("进程数 1", st["pids"] == 1, str(st))
    gd = J.gate_decision("⑨视频", path=p, window=900, now=now)
    ck("开闸 → 跳过", gd["skip"] is True, str(gd))
    ck("理由带指纹", "HTTP 503" in gd["reason"], gd["reason"])
    ck("理由带窗口", "900" in gd["reason"], gd["reason"])
    # 关掉规则 → 永不跳
    ck("关了规则不跳", J.gate_decision("⑨视频", path=p, window=900, now=now,
                                       enabled=False)["skip"] is False)
    # 20 分钟前开闸 → 窗口过期，不跳
    p2 = d / "old.jsonl"
    J.note("⑨视频", fp="HTTP 503 · api.v", host="api.v", opened=True, path=p2,
           ts=time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - 1200)))
    ck("过期不算", J.opened_recent("⑨视频", path=p2, window=900, now=now)["open"] is False)
    # 只有计数、没开闸 → 不跳
    p3 = d / "cnt.jsonl"
    J.note("⑨视频", fp="HTTP 503 · api.v", count=2, path=p3,
           ts=time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - 10)))
    ck("没开闸不跳", J.gate_decision("⑨视频", path=p3, window=900, now=now)["skip"] is False)
    # 别的域开闸 → 不跳这一域
    p4 = d / "other.jsonl"
    J.note("④b出图", fp="WinError 10060 · api.i", opened=True, path=p4,
           ts=time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - 10)))
    ck("跨域不误伤", J.gate_decision("⑨视频", path=p4, window=900, now=now)["skip"] is False)
    # 坏时间戳 → 当过期处理，不跳（宁可多试一次，不可误杀）
    p5 = d / "badts.jsonl"
    J.note("⑨视频", fp="HTTP 503 · api.v", opened=True, path=p5, ts="不是时间")
    ck("坏时间戳不跳", J.gate_decision("⑨视频", path=p5, window=900, now=now)["skip"] is False)


def t_gate_wires():
    bv = src_of("board_video.py")
    ck("⑨ 用了闸门", "gate_decision" in bv)
    ck("跳过段单独记账", "_gate_skipped" in bv)
    ck("收尾汇总 warn", "⑨视频·上游开闸跳过" in bv)
    sv = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
    ck("配置键进白名单", '"video_circuit_skip"' in sv)
    ck("窗口键进白名单", '"video_circuit_skip_window"' in sv)
    ck("有默认值", '"video_circuit_skip": "on"' in sv)


for fn in (t_path, t_note_read, t_merge, t_real_processes, t_gate, t_gate_wires,
           t_http_breaker, t_http_network, t_wires):
    try:
        fn()
    except Exception as e:
        import traceback
        _fail.append("%s 抛异常 %s" % (fn.__name__, e))
        traceback.print_exc()

print("P72 自测：%d 通过 / %d 失败" % (_ok, len(_fail)))
for f in _fail:
    print("  ✗", f)
sys.exit(1 if _fail else 0)
