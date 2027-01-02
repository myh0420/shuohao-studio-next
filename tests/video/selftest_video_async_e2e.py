# -*- coding: utf-8 -*-
"""⑨ 视频异步「提交 → 202 → 回调落盘」端到端自测（2026-11-26）。

为什么要有这一支：单元测试（selftest_video_async.py）只校验各零件的判据，
真正会坏的是**跨进程接线** —— CLI 参数、退出码、记录文件、token、回调 URL、
目标 mp4 路径，任何一环错位都会表现为「网关出了片但送不回来」。

这里用本地 stub 网关完整复刻 8799 的异步行为（POST 202 + 终态 POST 回调），
跑**真实的 provider_gen CLI 子进程**，断言：
  1. CLI 收到 202 后立刻以退出码 3 结束（不是失败、不占连接等）
  2. 请求体带 task_id=<run>@<seg> / sync_callback_url / token / wait=1（**不带 mode**）
  3. 落了一条 kind=视频 的异步记录，dest 指向目标 mp4
  4. 网关回调（带 Bearer token）能按记录 dest 写盘，记录翻 done
不依赖上游 agnes、不依赖 8765 是否在跑（回调接收端在本进程内起）。

用法：python scripts/selftest_video_async_e2e.py
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# 统一路径锚点：tests/_paths.py 按标志文件向根，测试挪到更深层级也不会断。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, SCRIPTS as HERE, WEBAPP  # noqa: E402
WEBAPP = ROOT / "webapp"

passed = 0
failures = []


def check(cond, label, detail=""):
    global passed
    if cond:
        passed += 1
        print("  ✓ " + label)
    else:
        failures.append(label)
        print("  ✗ " + label + (("  ← " + detail) if detail else ""))


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


if str(WEBAPP) not in sys.path:
    sys.path.insert(0, str(WEBAPP))
os.environ.setdefault("SHUOHAO_IMG_CB_KEY", "selftest-e2e-key")
img_cb = load(WEBAPP / "img_cb.py", "_img_cb_e2e_test")

RUN_ID = "_selftest-video-e2e"
RUN_DIR = ROOT / "output" / RUN_ID
if RUN_DIR.exists():
    shutil.rmtree(RUN_DIR, ignore_errors=True)
(RUN_DIR / "frames").mkdir(parents=True)
ADIR = img_cb.async_dir(RUN_DIR)
ADIR.mkdir(parents=True, exist_ok=True)
KEY = img_cb.get_key()

SEEN = {}          # stub 网关收到的请求体
CALLBACK = {}      # 回调接收端的观察


class StubGateway(BaseHTTPRequestHandler):
    """复刻 8799 的异步提交：立即 202，稍后主动回调。"""

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        SEEN.update(body)
        # 复刻 P11 §4.2 的 202 形状：回显 task_id，并给 task_url（/v1/tasks/<我方 id>）
        tid = body.get("task_id") or ""
        out = json.dumps({"id": "vt_stub1", "object": "video", "status": "queued",
                          "model": body.get("model"),
                          "task_id": tid,
                          "poll_url": "/v1/videos/vt_stub1",
                          "task_url": ("/v1/tasks/%s" % tid) if tid else "",
                          "delivery": body.get("delivery") or "async"}).encode()
        self.send_response(202)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)
        threading.Thread(target=self._push, args=(body,), daemon=True).start()

    def _push(self, body):
        time.sleep(0.5)
        mp4 = RUN_DIR / "gateway-output.mp4"
        mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"v" * 6000)
        cb = {
            "object": "video.callback",
            "task_id": body.get("task_id"),
            "status": "succeeded",
            "model": body.get("model"),
            "video": {"mime": "video/mp4", "file": mp4.name,
                      "local_path": str(mp4), "bytes": mp4.stat().st_size},
            "gateway": {"group": "stub", "model": body.get("model")},
        }
        req = urllib.request.Request(
            body.get("sync_callback_url"), data=json.dumps(cb).encode(),
            headers={"Content-Type": "application/json",
                     "Authorization": "Bearer " + str(body.get("sync_callback_token"))},
            method="POST")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=15) as r:
                CALLBACK["code"] = r.status
                CALLBACK["body"] = r.read().decode("utf-8", "replace")
        except Exception as e:
            CALLBACK["error"] = str(e)[:300]


class CallbackSink(BaseHTTPRequestHandler):
    """与真实 handlers_image_cb 同规则：验 token → 按记录 dest 写盘 → 记录翻 done。"""

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        data = json.loads(self.rfile.read(n) or b"{}")
        tid = str(data.get("task_id") or "")
        hdr = self.headers.get("Authorization") or ""
        tok = hdr[7:].strip() if hdr.lower().startswith("bearer ") else ""
        if not img_cb.verify_token(img_cb.get_key(), tok, tid):
            self.send_response(401)
            self.end_headers()
            return
        rec = img_cb.read_record(RUN_DIR, tid) or {}
        dest = Path(str(rec.get("dest") or ""))
        src = (data.get("video") or {}).get("local_path")
        try:
            data_bytes = Path(src).read_bytes()
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data_bytes)
            rec.update({"status": "done", "bytes": len(data_bytes), "path": str(dest)})
            img_cb.write_record(RUN_DIR, rec)
        except Exception as e:
            self.send_response(500)
            self.end_headers()
            self.wfile.write(str(e).encode())
            return
        out = json.dumps({"ok": True, "task_id": tid, "status": "done"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


gw = ThreadingHTTPServer(("127.0.0.1", 0), StubGateway)
cb = ThreadingHTTPServer(("127.0.0.1", 0), CallbackSink)
for s in (gw, cb):
    threading.Thread(target=s.serve_forever, daemon=True).start()

GW_URL = "http://127.0.0.1:%d" % gw.server_address[1]
CB_URL = "http://127.0.0.1:%d/api/image-callback" % cb.server_address[1]
DEST = RUN_DIR / "frames" / "E99-01.mp4"

try:
    print("[1] 真实 CLI 子进程：202 → 立刻退出（退出码 3）")
    # P188：provider_gen 拆包后单文件不存在，改 `python -m provider_gen`（PYTHONPATH 指向 scripts/）
    argv = [sys.executable, "-m", "provider_gen", "video",
            "--profile", "media-gateway",
            "--api-base", GW_URL, "--endpoint", "/v1/videos",
            "--model", "stub-video", "--api-key", "k",
            "--prompt", "老者端坐高台", "--out", str(DEST),
            "--duration", "4", "--resolution", "720P", "--max-wait", "60",
            "--callback-base", CB_URL, "--callback-key", KEY,
            "--run-id", RUN_ID, "--async-dir", str(ADIR), "--async-mode", "async"]
    t0 = time.time()
    r = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=120,
                       env={**os.environ, "PYTHONPATH": str(HERE)})
    dt = time.time() - t0
    check(r.returncode == 3, "退出码 3（已提交，不是失败）", "rc=%s stderr=%s"
          % (r.returncode, (r.stderr or "")[-300:]))
    check(dt < 20, "提交后立刻返回（不再死等出片）", "%.1fs" % dt)

    print("\n[2] 请求体带齐异步契约字段")
    check(SEEN.get("task_id") == "%s@E99-01" % RUN_ID,
          "task_id = <run>@<seg>", str(SEEN.get("task_id")))
    check(SEEN.get("sync_callback_url") == CB_URL, "sync_callback_url 指向我方回调")
    check(bool(SEEN.get("sync_callback_token")), "带回调签名 token")
    check("mode" not in SEEN,
          "不发 mode（网关侧 mode 是上游视频模式，传它会丢首帧 image）", str(SEEN.get("mode")))
    check(SEEN.get("delivery") == "async", "P11 投递模式走 delivery=async", str(SEEN.get("delivery")))
    check(SEEN.get("wait") == 1, "wait=1（别让网关替我们排队等）", str(SEEN.get("wait")))
    check(SEEN.get("prompt") == "老者端坐高台", "提示词原样带上")

    print("\n[3] 异步记录：kind=视频 / dest=目标 mp4 / poll_url")
    tid = "%s@E99-01" % RUN_ID
    rec = img_cb.read_record(RUN_DIR, tid) or {}
    check(rec.get("status") == "submitted", "记录状态 submitted", str(rec.get("status")))
    check(rec.get("kind") == "视频", "kind=视频", str(rec.get("kind")))
    check(Path(str(rec.get("dest") or "")).resolve() == DEST.resolve(),
          "dest 指向 frames/E99-01.mp4", str(rec.get("dest")))
    check("/v1/videos/vt_stub1" in str(rec.get("poll_url") or ""),
          "poll_url 可用（回调丢了能补拉）", str(rec.get("poll_url")))
    check(str(rec.get("task_url") or "").endswith("/v1/tasks/%s" % tid),
          "task_url 已记账（P11：网关重启丢了 vt_xxx 时靠它兜底）", str(rec.get("task_url")))

    print("\n[4] 网关回调 → 按 dest 落盘 → 记录翻 done")
    ok = False
    for _ in range(40):
        if DEST.is_file() and DEST.stat().st_size > 0:
            ok = True
            break
        time.sleep(0.25)
    check(ok, "mp4 已由回调写入 %s" % DEST.name,
          "size=%s" % (DEST.stat().st_size if DEST.is_file() else 0))
    check(CALLBACK.get("code") == 200, "回调接收端回 2xx（网关不会重推）",
          str(CALLBACK.get("code") or CALLBACK.get("error")))
    rec2 = img_cb.read_record(RUN_DIR, tid) or {}
    check(rec2.get("status") == "done", "记录翻 done", str(rec2.get("status")))
    check(rec2.get("bytes") == (DEST.stat().st_size if DEST.is_file() else -1),
          "记录字节数与落盘一致", str(rec2.get("bytes")))

finally:
    for s in (gw, cb):
        try:
            s.shutdown()
        except Exception:
            pass
    shutil.rmtree(RUN_DIR, ignore_errors=True)

print("\n通过 %d 项，失败 %d 项" % (passed, len(failures)))
if failures:
    for f in failures:
        print("  ✗ " + f)
    sys.exit(1)
