#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""画布只读服务 HTTP 自测：真实 run 列表 / run 数据 / 关键帧静态图 / 越权防护 / 只读性。

用法：python tests/canvas/selftest_api.py
不依赖第三方库；在随机端口起真实服务，用 urllib 打真实 HTTP（绕开系统代理）。
"""
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

# 统一路径锚点：tests/_paths.py 按标志文件向根，测试挪到更深层级也不会断。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT  # noqa: E402

sys.path.insert(0, str(ROOT / "apps" / "canvas"))   # 画布服务本体在 apps/canvas
import server  # noqa: E402

server.CanvasHandler.log_message = lambda *a, **k: None  # 静音访问日志

PASS = 0
FAIL = []


def check(cond, msg, detail=""):
    global PASS
    if cond:
        PASS += 1
    else:
        FAIL.append("%s %s" % (msg, detail))


srv = ThreadingHTTPServer(("127.0.0.1", 0), server.CanvasHandler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = "http://127.0.0.1:%d" % srv.server_port
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def get(path):
    try:
        with OPENER.open(BASE + path, timeout=15) as r:
            return r.status, r.read(), r.headers
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers


def post(path):
    req = urllib.request.Request(BASE + path, data=b"{}", method="POST")
    try:
        with OPENER.open(req, timeout=10) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


try:
    # [1] run 列表
    code, raw, _ = get("/api/runs")
    check(code == 200, "GET /api/runs → 200", str(code))
    runs = __import__("json").loads(raw.decode("utf-8")) if code == 200 else []
    check(isinstance(runs, list) and len(runs) > 0, "列出至少一个真实 run", str(len(runs)))
    # 只挑「完整」的 run：列表按 mtime 排，最新那个可能是刚失败的任务
    # （大纲没出 → 0 segments / 0 frames）。盲取 runs[0] 会让本测试被任何失败 run
    # 卡红，与被测的画布服务无关。挑第一个有 segments+frames 的做 run 级断言。
    complete = [r for r in runs
                if (r.get("segments") or 0) > 0 and (r.get("frames") or 0) > 0]
    if complete:
        r0 = complete[0]
        check(all(k in r0 for k in ("id", "segments", "frames", "mtime")), "run 摘要字段齐全")
        check(r0.get("id", "").startswith("run-"), "run id 形如 run-*", r0.get("id", ""))
    else:
        FAIL.append("无完整真实 run（segments+frames>0），后续 run 级断言无法执行")
        r0 = {}

    # [2] 单个 run 数据
    rid = r0.get("id", "")
    code, raw, _ = get("/api/runs/" + rid)
    check(code == 200, "GET /api/runs/<id> → 200", str(code))
    data = __import__("json").loads(raw.decode("utf-8")) if code == 200 else {}
    check(data.get("runId") == rid, "payload runId 回显", str(data.get("runId")))
    check(bool(((data.get("board") or {}).get("episodes") or [])), "payload 带真实 board.episodes")
    check(bool(((data.get("cast") or {}).get("characters") or [])), "payload 带真实 cast.characters")
    frames = data.get("frames") or []
    check(len(frames) > 0, "payload 带关键帧列表", str(len(frames)))
    if frames:
        u = frames[0].get("url", "")
        check(u.startswith("/output/run-") and u.endswith((".webp", ".png")),
              "关键帧 URL 指向同源 /output/run-*", u)
        check(str(frames[0].get("segment", "")).startswith("E"), "帧带 segment 归属",
              str(frames[0].get("segment")))

    # [3] 关键帧静态图真能取到（同源，不需要 token）
    if frames:
        code, body, hdr = get(frames[0]["url"])
        check(code == 200, "静态关键帧 → 200", str(code))
        check(len(body) > 1000, "关键帧字节数合理", str(len(body)))
        check(str(hdr.get("Content-Type", "")).startswith("image/"), "关键帧 Content-Type 是图片",
              str(hdr.get("Content-Type")))

    # [4] 页面与模块同源可加载
    code, html, _ = get("/")
    check(code == 200 and b"run-select" in html, "首页含 run 选择器", str(code))
    code, js, _ = get("/src/main.js")
    check(code == 200 and b"/api/runs" in js, "main.js 同源可取且调 API", str(code))
    code, js2, _ = get("/src/canvas-core.js")
    check(code == 200 and b"buildGraphFromStoryboard" in js2, "canvas-core.js 同源可取", str(code))

    # [5] 越权与只读
    check(get("/api/runs/not-a-run")[0] == 404, "不存在/非法 run → 404")
    check(get("/api/runs/%2E%2E%2Fsecret")[0] == 404, "run id 穿越 → 404")
    check(get("/output/..%2F..%2FREADME.md")[0] == 404, "静态路径穿越 → 404")
    check(post("/api/runs") == 405, "POST 被拒（只读服务）", str(post("/api/runs")))

    # [6] 结构锁：服务源码里不能出现写文件/删文件
    src = Path(server.__file__).read_text(encoding="utf-8")
    check("unlink" not in src and "shutil" not in src and "'w'" not in src and '"w"' not in src,
          "server.py 无写/删文件调用（只读契约）")

finally:
    try:
        srv.shutdown()
    except Exception:
        pass
    srv.server_close()

if FAIL:
    print("\n失败 %d 项：" % len(FAIL))
    for f in FAIL:
        print("  ✗", f)
    raise SystemExit(1)
print("\n✓ %d 项画布 API 自测全部通过" % PASS)
