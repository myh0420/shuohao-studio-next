#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apps/canvas/server.py —— 分镜画布的只读数据服务（独立于 8765 主链路）

只做三件事：
  1. GET /api/runs          列出 output/run-* 里真实存在的 run（只读）
  2. GET /api/runs/<id>     返回该 run 的 board.json + cast.json + staging.json + 关键帧 URL
  3. 同源静态服务：画布自身文件 + /output/<run>/frames/*.webp|png（供节点贴缩略图）

刻意不做：写回 storyboard、删除 run、调用任何网关。所有操作都是只读，
因此画布服务即使被人误操作也改不了 8765 的流水线数据。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[2]          # 项目根
CANVAS_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = ROOT / "output"
RUN_RE = re.compile(r"^run-[A-Za-z0-9][A-Za-z0-9_-]*$")
FRAME_RE = re.compile(r"^(E\d{2}-\d{2})-c(\d+)(_thumb)?\.(png|webp|jpe?g)$", re.I)


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def list_runs():
    """列出真实 run，按 board.json 修改时间倒序。读不动的 run 跳过，不影响其它。"""
    out = []
    if not OUTPUT_DIR.is_dir():
        return out
    dirs = [p for p in OUTPUT_DIR.glob("run-*") if p.is_dir() and RUN_RE.fullmatch(p.name)]
    dirs.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    for d in dirs:
        bp = d / "storyboard" / "board.json"
        cp = d / "characters" / "cast.json"
        board = _read_json(bp) if bp.is_file() else None
        if not isinstance(board, dict):
            board = {}
        eps = board.get("episodes") or []
        seg_n = sum(len(e.get("segments") or []) for e in eps if isinstance(e, dict))
        frames_dir = d / "frames"
        thumb_n = len(list(frames_dir.glob("E*/*_thumb.webp"))) if frames_dir.is_dir() else 0
        out.append({
            "id": d.name,
            "label": str(board.get("source") or "") or d.name,
            "episodes": len(eps),
            "segments": seg_n,
            "frames": thumb_n,
            "hasBoard": bool(board),
            "hasCast": cp.is_file(),
            "hasStaging": (d / "staging" / "staging.json").is_file(),
            "mtime": bp.stat().st_mtime if bp.is_file() else d.stat().st_mtime,
        })
    return out


def build_run_payload(run_id: str):
    """返回画布可直接消费的 run 数据；非法 id / 不存在的 run 返回 None。"""
    if not RUN_RE.fullmatch(str(run_id)):
        return None
    d = OUTPUT_DIR / run_id
    if not d.is_dir():
        return None
    board = _read_json(d / "storyboard" / "board.json")
    cast = _read_json(d / "characters" / "cast.json")
    # 方位检视器用：staging 是唯一空间真相源；缺失时给 null，不伪造
    staging = _read_json(d / "staging" / "staging.json")
    if not isinstance(board, dict):
        board = {}
    if not isinstance(cast, dict):
        cast = {}
    if not isinstance(staging, dict):
        staging = None

    # 关键帧：每个 (segment, cut) 只留一张，_thumb.webp 优先（体积小、加载快）
    frames = []
    frames_dir = d / "frames"
    if frames_dir.is_dir():
        seen = {}
        for f in sorted(frames_dir.glob("E*/*")):
            m = FRAME_RE.match(f.name)
            if not m:
                continue
            seg, cut, thumb = m.group(1), int(m.group(2)), bool(m.group(3))
            key = (seg, cut)
            prev = seen.get(key)
            if prev is None or (thumb and not prev[0]):
                seen[key] = (thumb, "/" + f.relative_to(ROOT).as_posix())
        for (seg, cut), (thumb, url) in sorted(seen.items()):
            frames.append({"segment": seg, "cut": cut, "thumb": thumb, "url": url})

    return {
        "runId": run_id,
        "source": str(board.get("source") or "") or run_id,
        "board": board,
        "cast": cast,
        "staging": staging,
        "frames": frames,
    }


class CanvasHandler(SimpleHTTPRequestHandler):
    """静态文件走画布目录；/output/... 走项目 output/，其余路径一律 404。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(CANVAS_DIR), **kwargs)

    def do_GET(self):
        path = unquote(urlsplit(self.path).path)
        if path.startswith("/api/"):
            return self._api(path)
        return super().do_GET()

    # 只支持 GET/HEAD；不实现任何 POST/PUT/DELETE（写回不属于本服务）
    def do_POST(self):
        self._json({"error": "只读服务，不支持 POST"}, 405)

    def _api(self, path: str):
        if path == "/api/runs":
            return self._json(list_runs())
        m = re.fullmatch(r"/api/runs/([^/]+)", path)
        if m:
            payload = build_run_payload(m.group(1))
            if payload is None:
                return self._json({"error": "run 不存在或 id 非法"}, 404)
            return self._json(payload)
        return self._json({"error": "not found"}, 404)

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def translate_path(self, path: str) -> str:
        """把 URL 映射到磁盘，并挡住 ../ 越权读项目外文件。"""
        p = unquote(urlsplit(path).path)
        if p.startswith("/output/"):
            rel, base = p[len("/output/"):], OUTPUT_DIR
        else:
            rel, base = p.lstrip("/"), CANVAS_DIR
        if not rel or rel.endswith("/"):
            rel += "index.html"
        target = (base / rel).resolve()
        base_r = base.resolve()
        if target != base_r and base_r not in target.parents:
            return str(base_r / "__forbidden_path__")
        return str(target)

    def log_message(self, fmt, *args):
        sys.stderr.write("canvas %s - %s\n" % (self.address_string(), fmt % args))


def main():
    ap = argparse.ArgumentParser(description="分镜画布只读数据服务")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--host", default="127.0.0.1")
    a = ap.parse_args()
    srv = ThreadingHTTPServer((a.host, a.port), CanvasHandler)
    print("画布服务：http://%s:%d/  （数据来自 %s，只读）" % (a.host, a.port, OUTPUT_DIR))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
