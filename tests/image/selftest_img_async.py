#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""selftest_img_async.py — 图片「同步优先 + 异步兜底」离线回归（无外网、无 8765）。

覆盖范围（A~J）：
  A. task_id / token / 路径穿越 —— 编解码与鉴权边界
  B. 回调落盘：合法 token → 写 png + 记录 done；重复回调幂等；1.6MB 大图返回时延
  C. 回调鉴权：错 token → 401 且不落盘；status=failed → 记录 failed
  D. provider_gen 组包：payload 带 task_id/sync_callback_url/mode；202 → AsyncSubmitted
  E. 真实子进程：mock 网关回 202 → 不落 png、只写 .img-async/submitted 记录；
     strict（网关不认字段 400）→ 自动摘字段退回同步
  F. 收口：记录陆续变终态 → _wait_async_images 全部收齐后返回；预算耗尽 → warn
  G. 真实 HTTP 往返（临时端口起 server.Handler）
  H. dest 直写 / 越权拒绝 / 环境变量启用
  I. poll_url 兜底拉取 + kinds 过滤 + 陈旧记录放弃
  J. ⑥ direct 整卡：202 原样上抛 + --settle 落盘后处理 + 收口分流（不重跑整卡）

用法：python scripts/selftest_img_async.py
"""
import base64
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# 统一路径锚点：tests/_paths.py 按标志文件向根，测试挪到更深层级也不会断。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, SCRIPTS as HERE, WEBAPP  # noqa: E402
WEBAPP = ROOT / "webapp"
SCRIPTS = ROOT / "scripts"
for p in (str(WEBAPP), str(SCRIPTS)):
    if p not in sys.path:
        sys.path.insert(0, p)

import img_cb                      # noqa: E402
from handlers_image_cb import ImageCallback_Mixin   # noqa: E402

PASS, FAIL = [], []


def ck(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✓ " if cond else "  ✗ ") + name + (("  " + str(extra)[:200]) if (extra and not cond) else ""))


class FakeHandler(ImageCallback_Mixin):
    """只实现回调用到的最小 self：headers + _send_json。"""

    def __init__(self):
        self.headers = {}
        self.sent = None

    def _send_json(self, data, status=200):
        self.sent = (data, status)
        return data, status


def run_cb(run_dir, task_id, token, payload, run_root):
    h = FakeHandler()
    h.headers = {"Authorization": "Bearer " + token}
    view = type("Req", (), {"data": payload, "body": json.dumps(payload).encode("utf-8"),
                            "path": img_cb.POLL_PATH_PREFIX + task_id})
    h._h_post_image_callback(view)
    return h


# ── A. task_id / token / 穿越 ─────────────────────────
def test_ids():
    print("[A] task_id 与签名")
    tid = img_cb.task_id_for("run-1795507923-17ec6f00", "S01")
    ck("task_id 含 @ 分隔", tid == "run-1795507923-17ec6f00@S01", tid)
    rid, aid = img_cb.split_task_id(tid)
    ck("run_id 正确回拆（run 自带 - 不影响）", rid == "run-1795507923-17ec6f00", rid)
    ck("asset_id 正确回拆", aid == "S01", aid)
    ck("无 @ 判非法", img_cb.split_task_id("no-sep") == (None, None))
    ck("路径穿越被拒", img_cb.split_task_id("../evil@S01")[0] is None)
    ck("run_dir 穿越被拒", img_cb.run_dir_for("../../etc") is None)
    k = "testkey"
    tok = img_cb.make_token(k, tid)
    ck("token 校验通过", img_cb.verify_token(k, tok, tid))
    ck("错 token 校验失败", not img_cb.verify_token(k, tok + "x", tid))
    ck("空 token 校验失败", not img_cb.verify_token(k, "", tid))
    ck("换 task 的 token 不通用", not img_cb.verify_token(k, tok, tid + "2"))


# ── B/C. 回调落盘 / 幂等 / 鉴权 / failed ──────────────
def test_callback(root):
    print("[B] 回调落盘与幂等")
    run_id, aid = "run-test-cb", "S01"
    run_dir = root / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    tid = img_cb.task_id_for(run_id, aid)
    img_cb.write_record(run_dir, {"task_id": tid, "run_id": run_id, "asset_id": aid,
                                  "status": "submitted", "submitted_at": time.time()})
    key = img_cb.get_key()
    token = img_cb.make_token(key, tid)
    png = b"\x89PNG\r\n\x1a\n" + b"x" * 400
    body = {"task_id": tid, "status": "succeeded", "object": "image.callback",
            "image_b64": base64.b64encode(png).decode()}
    h = run_cb(run_dir, tid, token, body, root)
    dest = run_dir / "scene-props" / ("%s.png" % aid)
    ck("回调返回 200", h.sent and h.sent[1] == 200, h.sent)
    ck("png 已落盘", dest.exists() and dest.stat().st_size == len(png))
    rec = img_cb.read_record(run_dir, tid) or {}
    ck("记录翻 done", rec.get("status") == "done", rec.get("status"))

    before = dest.stat().st_mtime_ns
    h2 = run_cb(run_dir, tid, token, body, root)
    ck("重复回调幂等 200", h2.sent and h2.sent[1] == 200)
    ck("重复回调不重写文件", dest.stat().st_mtime_ns == before
       and (h2.sent[0] or {}).get("idempotent") is True)

    print("[C] 鉴权与失败分支")
    tid2 = img_cb.task_id_for(run_id, "S02")
    img_cb.write_record(run_dir, {"task_id": tid2, "run_id": run_id, "asset_id": "S02",
                                  "status": "submitted", "submitted_at": time.time()})
    h3 = run_cb(run_dir, tid2, "bad-token", {"task_id": tid2, "status": "succeeded",
                                             "image_b64": base64.b64encode(png).decode()}, root)
    ck("错 token → 401", h3.sent and h3.sent[1] == 401, h3.sent)
    ck("错 token 不落盘", not (run_dir / "scene-props" / "S02.png").exists())

    token2 = img_cb.make_token(key, tid2)
    h4 = run_cb(run_dir, tid2, token2, {"task_id": tid2, "status": "failed",
                                        "error": "upstream timeout"}, root)
    ck("failed 回调返回 200", h4.sent and h4.sent[1] == 200)
    rec2 = img_cb.read_record(run_dir, tid2) or {}
    ck("记录翻 failed", rec2.get("status") == "failed", rec2.get("status"))
    ck("failed 不写 png", not (run_dir / "scene-props" / "S02.png").exists())

    h5 = FakeHandler()
    h5._h_get_image_task(type("Req", (), {"path": img_cb.POLL_PATH_PREFIX + tid}))
    ck("GET 轮询返回 done", (h5.sent or [{}])[0].get("task", {}).get("status") == "done", h5.sent)

    # 契约 §4.5「必须尽快返回 2xx」：真实回调体量（≈1.6MB png / 2.1MB b64）端到端耗时。
    # 我们故意用**同步落盘**而不是后台队列 —— 见下面注释说明取舍。
    tid3 = img_cb.task_id_for(run_id, "S03")
    img_cb.write_record(run_dir, {"task_id": tid3, "run_id": run_id, "asset_id": "S03",
                                  "status": "submitted", "submitted_at": time.time()})
    big = b"\x89PNG\r\n\x1a\n" + os.urandom(1_600_000)
    t0 = time.time()
    h6 = run_cb(run_dir, tid3, img_cb.make_token(key, tid3),
                {"task_id": tid3, "status": "succeeded", "inline": True,
                 "image_b64": base64.b64encode(big).decode()}, root)
    dt = time.time() - t0
    ck("1.6MB 回调在 3s 内返回 2xx（远小于网关 push_timeout 30s）",
       h6.sent and h6.sent[1] == 200 and dt < 3.0, "%.3fs" % dt)
    ck("大图完整落盘", (run_dir / "scene-props" / "S03.png").stat().st_size == len(big))


# ── D. provider_gen 组包与 202 识别 ───────────────────
def test_provider_units():
    print("[D] provider_gen 组包与 202 识别")
    import provider_gen as pg
    pg.state._ASYNC_CFG = {"callback_base": "http://127.0.0.1:8765/api/image-callback",
                     "key": "k1", "run_id": "run-x", "dir": "", "mode": "auto",
                     "max_sync_seconds": 240}
    pg.state._ASYNC_ASSET.update({"id": "S03", "kind": "场景"})
    f = pg._async_payload_fields()
    ck("payload 带 task_id", f.get("task_id") == "run-x@S03", f.get("task_id"))
    ck("payload 带回调地址", f.get("sync_callback_url", "").endswith("/api/image-callback"))
    ck("payload 带 mode=auto", f.get("mode") == "auto")
    ck("payload 带 max_sync_seconds", f.get("max_sync_seconds") == 240)
    ck("token 与 img_cb 一致",
       f.get("sync_callback_token") == img_cb.make_token("k1", "run-x@S03"))

    raised = False
    try:
        pg._async_check({"object": "image.task", "status": "queued", "id": "img_1",
                         "poll_url": "/v1/tasks/img_1", "eta_seconds": 120})
    except pg.AsyncSubmitted as e:
        raised = e.task_id == "run-x@S03" and e.poll_url == "/v1/tasks/img_1"
    ck("202 → AsyncSubmitted（不是失败）", raised)

    normal_ok = True
    try:
        pg._async_check({"data": [{"b64_json": "AAA"}]})
    except pg.AsyncSubmitted:
        normal_ok = False
    ck("正常 200 不误判为异步", normal_ok)

    pg.state._ASYNC_CFG = None
    ck("未启用时 payload 零改动", pg._async_payload_fields() == {})


# ── E. 真实子进程 + mock 网关 202 ─────────────────────
def _mock_gateway(mode):
    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n)
            if mode == "async":
                body = json.dumps({"id": "img_mock", "object": "image.task",
                                   "status": "queued", "poll_url": "/v1/tasks/img_mock",
                                   "eta_seconds": 300}).encode()
                self.send_response(202)
            elif mode == "strict":
                # 网关未升级：认识不了的字段一律 400（模拟真实严格网关）
                if b"sync_callback_url" in raw:
                    body = json.dumps({"error": {"message": "unexpected field: sync_callback_url",
                                                 "type": "invalid_request_error"}}).encode()
                    self.send_response(400)
                else:
                    body = json.dumps({"data": [{"b64_json": base64.b64encode(
                        b"\x89PNG\r\n\x1a\n" + b"z" * 300).decode()}]}).encode()
                    self.send_response(200)
            else:
                body = json.dumps({"data": [{"b64_json": base64.b64encode(
                    b"\x89PNG\r\n\x1a\n" + b"y" * 300).decode()}]}).encode()
                self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    return srv, srv.server_address[1]


def _art_file(tmp, ids):
    art = {"scenes": [{"id": i, "name": "场景" + i,
                       "image": {"prompt": "a test scene " + i, "negativePrompt": ""}}
                      for i in ids], "props": []}
    p = tmp / "art.json"
    p.write_text(json.dumps(art, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def test_subprocess(tmp, mode, expect_png):
    print("[E] 真实子进程 mode=%s" % mode)
    # 每轮独立子目录：sync 轮会写 S01.png，共用目录会让 async 轮的「不落 png」假失败
    tmp = tmp / ("run-" + mode)
    tmp.mkdir(parents=True, exist_ok=True)
    srv, port = _mock_gateway(mode)
    try:
        art = _art_file(tmp, ["S01"])
        outdir = tmp / "scene-props"
        adir = tmp / ".img-async"
        # P188：provider_gen 已拆包，单文件不存在了，改用 `python -m provider_gen`；
        # 包在 scripts/ 下，所以子进程要靠 PYTHONPATH 找到它。
        cmd = [sys.executable, "-m", "provider_gen", "image",
               "--art", str(art), "--outdir", str(outdir),
               "--api-base", "http://127.0.0.1:%d" % port,
               "--endpoint", "/v1/images/generations",
               "--model", "mock-img", "--api-key", "sk-mock",
               "--callback-base", "http://127.0.0.1:8765/api/image-callback",
               "--callback-key", "k-mock", "--run-id", "run-mock", "--async-dir", str(adir)]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=90,
                           cwd=str(ROOT), env={**os.environ, "SHUOHAO_IMG_ASYNC": "1",
                                               "PYTHONPATH": str(SCRIPTS),
                                               "PYTHONIOENCODING": "utf-8"})
        out = (r.stdout or "") + (r.stderr or "")
        if expect_png:
            ck("同步 200 正常落 png", (outdir / "S01.png").exists(), out[-400:])
            ck("同步路径不产异步记录", not list(adir.glob("*.json")) if adir.exists() else True)
        else:
            ck("202 不落 png", not (outdir / "S01.png").exists(), out[-400:])
            recs = list(adir.glob("*.json")) if adir.exists() else []
            ck("202 写了异步记录", len(recs) == 1, out[-400:])
            if recs:
                rec = json.loads(recs[0].read_text(encoding="utf-8"))
                ck("记录 task_id = run-mock@S01", rec.get("task_id") == "run-mock@S01", rec.get("task_id"))
                ck("记录 status=submitted", rec.get("status") == "submitted")
                ck("记录 asset_id=S01", rec.get("asset_id") == "S01")
        ck("子进程退出码 0（202 不算失败）", r.returncode == 0, "rc=%s %s" % (r.returncode, out[-300:]))
        if mode == "strict":
            ck("网关 400 时自动摘字段退回同步（落 png）", (outdir / "S01.png").exists(), out[-400:])
            ck("并打印降级告警", "改走纯同步" in out, out[-400:])
    finally:
        srv.shutdown()


# ── F. 收口等待 ───────────────────────────────────────
def test_wait(tmp):
    print("[F] ④b 异步收口")
    import pipeline_steps as ps
    run_dir = tmp / "run-wait"
    run_dir.mkdir(parents=True, exist_ok=True)
    for i, aid in enumerate(("S01", "S02", "S03")):
        img_cb.write_record(run_dir, {"task_id": img_cb.task_id_for("run-wait", aid),
                                      "run_id": "run-wait", "asset_id": aid,
                                      "status": "submitted", "submitted_at": time.time() + i})
    steps = []
    seen = {"n": 0}

    def notify():
        seen["n"] += 1

    def _finish_later():
        time.sleep(1.0)
        for aid in ("S01", "S02", "S03"):
            tid = img_cb.task_id_for("run-wait", aid)
            rec = img_cb.read_record(run_dir, tid) or {}
            rec.update({"status": "done", "finished_at": time.time()})
            img_cb.write_record(run_dir, rec)

    threading.Thread(target=_finish_later, daemon=True).start()
    done, left = ps._wait_async_images(run_dir, img_cb.async_dir(run_dir), 60, steps, notify, "")
    ck("3 张全部收齐", done == 3 and not left, (done, left))
    ck("等待步骤落 ok", steps and steps[-1]["status"] == "ok", steps[-1] if steps else None)
    ck("等待期有进度刷新", seen["n"] >= 2, seen["n"])

    # 预算耗尽分支：留一张永远 submitted
    run2 = tmp / "run-wait2"
    run2.mkdir(parents=True, exist_ok=True)
    tid = img_cb.task_id_for("run-wait2", "S09")
    img_cb.write_record(run2, {"task_id": tid, "run_id": "run-wait2", "asset_id": "S09",
                               "status": "submitted", "submitted_at": time.time()})
    steps2 = []
    done2, left2 = ps._wait_async_images(run2, img_cb.async_dir(run2), 2, steps2,
                                         lambda: None, "")
    ck("预算耗尽标 warn", steps2 and steps2[-1]["status"] == "warn", steps2[-1] if steps2 else None)
    ck("未落盘清单含 S09", left2 == ["S09"], left2)
    ck("warn 里给出处理建议", "单步重跑本步" in (steps2[-1].get("stderr") or ""))


def test_http_roundtrip(tmp):
    """真实 HTTP 往返：不启动 8765（避免单实例锁冲突），直接拿 server.Handler 起临时端口。"""
    print("[G] 真实 HTTP 路由往返")
    import server as srv_mod
    srv_mod._inject_handler_mixins()
    hs = ThreadingHTTPServer(("127.0.0.1", 0), srv_mod.Handler)
    th = threading.Thread(target=hs.serve_forever, daemon=True)
    th.start()
    base = "http://127.0.0.1:%d" % hs.server_address[1]
    try:
        run_id, aid = "run-http", "P02"
        run_dir = tmp / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        tid = img_cb.task_id_for(run_id, aid)
        img_cb.write_record(run_dir, {"task_id": tid, "run_id": run_id, "asset_id": aid,
                                      "status": "submitted", "submitted_at": time.time()})
        token = img_cb.make_token(img_cb.get_key(), tid)
        png = b"\x89PNG\r\n\x1a\n" + b"h" * 512
        body = json.dumps({"task_id": tid, "status": "succeeded", "object": "image.callback",
                           "images": [{"index": 0, "mime": "image/png",
                                       "b64": base64.b64encode(png).decode()}]}).encode()

        def _post(tok):
            req = urllib.request.Request(base + img_cb.CALLBACK_PATH, data=body, method="POST",
                                         headers={"Content-Type": "application/json",
                                                  "Authorization": "Bearer " + tok})
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    return r.status, json.loads(r.read().decode())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read().decode() or "{}")

        code, resp = _post("bad")
        ck("HTTP 错 token → 401", code == 401, (code, resp))
        ck("HTTP 错 token 未落盘", not (run_dir / "scene-props" / ("%s.png" % aid)).exists())
        code, resp = _post(token)
        ck("HTTP 正确 token → 200", code == 200, (code, resp))
        dest = run_dir / "scene-props" / ("%s.png" % aid)
        ck("HTTP 回调落盘（images[0].b64 分支）", dest.exists() and dest.stat().st_size == len(png))
        code, resp = _post(token)
        ck("HTTP 重复回调幂等", code == 200 and (resp or {}).get("idempotent") is True, (code, resp))

        with urllib.request.urlopen(base + img_cb.POLL_PATH_PREFIX + tid, timeout=10) as r:
            poll = json.loads(r.read().decode())
        ck("HTTP GET 轮询 done", (poll.get("task") or {}).get("status") == "done", poll)
    finally:
        hs.shutdown()


def test_dest_and_env(tmp):
    """⑥/⑧ 用的「目标路径 + 环境变量」通路：回调必须写到记录里的 dest，而不是 scene-props。"""
    print("[H] dest 直写 / 越权拒绝 / 环境变量启用")
    import provider_gen as pg
    run_id, aid = "run-dest", "C01-tenview-expr2"
    run_dir = tmp / run_id
    parts = run_dir / "cast" / "C01" / "default" / "parts-studio"
    parts.mkdir(parents=True, exist_ok=True)
    dest = parts / "expr2.png"
    tid = img_cb.task_id_for(run_id, aid)
    img_cb.write_record(run_dir, {"task_id": tid, "run_id": run_id, "asset_id": aid,
                                  "kind": "十视图", "dest": str(dest),
                                  "status": "submitted", "submitted_at": time.time()})
    token = img_cb.make_token(img_cb.get_key(), tid)
    png = b"\x89PNG\r\n\x1a\n" + b"d" * 400
    h = run_cb(run_dir, tid, token, {"task_id": tid, "status": "succeeded",
                                     "image_b64": base64.b64encode(png).decode()}, tmp)
    ck("dest 路径已写入", h.sent and h.sent[1] == 200 and dest.exists(), h.sent)
    ck("未误写到 scene-props", not (run_dir / "scene-props" / ("%s.png" % aid)).exists())

    # 越权：dest 指向 run 目录之外必须拒绝
    tid2 = img_cb.task_id_for(run_id, "evil")
    img_cb.write_record(run_dir, {"task_id": tid2, "run_id": run_id, "asset_id": "evil",
                                  "kind": "十视图", "dest": str(tmp / "escaped.png"),
                                  "status": "submitted", "submitted_at": time.time()})
    h2 = run_cb(run_dir, tid2, img_cb.make_token(img_cb.get_key(), tid2),
                {"task_id": tid2, "status": "succeeded",
                 "image_b64": base64.b64encode(png).decode()}, tmp)
    ck("dest 越出 run 目录 → 400", h2.sent and h2.sent[1] == 400, h2.sent)
    ck("越权未落盘", not (tmp / "escaped.png").exists())

    # 环境变量启用（⑥ 跨 node 只能靠 env）—— 参数全空也要能启用
    saved = {k: os.environ.get(k) for k in
             ("SHUOHAO_IMG_CB_URL", "SHUOHAO_IMG_CB_KEY", "SHUOHAO_IMG_RUN_ID",
              "SHUOHAO_IMG_ASYNC_DIR")}
    try:
        os.environ.update({"SHUOHAO_IMG_CB_URL": "http://127.0.0.1:8765/api/image-callback",
                           "SHUOHAO_IMG_CB_KEY": "envkey",
                           "SHUOHAO_IMG_RUN_ID": "run-env",
                           "SHUOHAO_IMG_ASYNC_DIR": str(tmp / "run-env" / ".img-async")})
        pg.configure_async()
        pg.async_asset("C02-anchor", "十视图", str(tmp / "run-env" / "a.png"))
        f = pg._async_payload_fields()
        ck("env 启用后 payload 带字段", f.get("task_id") == "run-env@C02-anchor", f.get("task_id"))
        ck("env 密钥被采用", f.get("sync_callback_token") == img_cb.make_token("envkey", "run-env@C02-anchor"))
        ck("async_task_id 与 payload 一致", pg.async_task_id() == f.get("task_id"))
    finally:
        pg.configure_async.__globals__["_ASYNC_CFG"] = None
        pg.state._ASYNC_CFG = None
        pg.async_asset("", "", "")
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_poll_fallback(tmp):
    """回调丢了用 GET /v1/tasks/<id> 兜底拉结果（契约 §2.5）。"""
    print("[I] poll_url 兜底拉取")
    srv, port = _mock_get_gateway()
    try:
        run_id, aid = "run-poll", "E01-01-c3"
        run_dir = tmp / run_id
        frame = run_dir / "frames" / "E01" / "f03.png"
        frame.parent.mkdir(parents=True, exist_ok=True)
        tid = img_cb.task_id_for(run_id, aid)
        png = b"\x89PNG\r\n\x1a\n" + b"p" * 500
        img_cb.write_record(run_dir, {
            "task_id": tid, "run_id": run_id, "asset_id": aid, "kind": "关键帧",
            "dest": str(frame), "status": "submitted", "submitted_at": time.time(),
            "gw_base": "http://127.0.0.1:%d" % port, "poll_url": "/v1/tasks/" + tid,
            "_b64": base64.b64encode(png).decode(),
        })
        rec = img_cb.read_record(run_dir, tid)
        rec["_b64"] = base64.b64encode(png).decode()   # mock 网关按 task 返回这份图
        new = img_cb.poll_gateway_once(rec, run_dir)
        ck("兜底拉取后记录 done", (new or {}).get("status") == "done", new)
        ck("兜底拉取已落盘到 dest", frame.exists() and frame.stat().st_size == len(png))

        # wait_pending 的 kinds/match 过滤：不匹配的 pending 不该拖住
        run2 = tmp / "run-filter"
        run2.mkdir(parents=True, exist_ok=True)
        img_cb.write_record(run2, {"task_id": img_cb.task_id_for("run-filter", "S09"),
                                   "asset_id": "S09", "kind": "场景", "status": "submitted",
                                   "submitted_at": time.time()})
        done, left = img_cb.wait_pending(run2, 3, kinds=("关键帧",))
        ck("kinds 不匹配 → 不等待直接返回", done == 0 and left == [], (done, left))

        # 过老记录（>max_age_h）直接判放弃，避免每次等待白等满预算
        _tid_old = img_cb.task_id_for("run-filter", "S09")
        _r = img_cb.read_record(run2, _tid_old) or {}
        _r["submitted_at"] = time.time() - 7200      # 假装 2 小时前提交
        img_cb.write_record(run2, _r)
        done2, left2 = img_cb.wait_pending(run2, 3, kinds=("场景",), max_age_h=1.0)
        rec2 = img_cb.read_record(run2, img_cb.task_id_for("run-filter", "S09")) or {}
        ck("陈旧记录被判放弃", rec2.get("status") == "failed", rec2.get("note"))
    finally:
        srv.shutdown()


def test_direct(tmp):
    print("[J] ⑥ direct 整卡：202 透传 + 落盘后收口")
    sd_path = str(ROOT / "skills" / "character-refs" / "scripts")
    if sd_path not in sys.path:
        sys.path.insert(0, sd_path)
    import studio_direct as sd

    # ① 202 必须原样上抛：不能被 generate_one 当成「响应无图」去换桶重试（会白烧请求）
    seen = []

    def _boom(*a, **k):
        raise sd.AsyncSubmitted("run-x@如意-img2img1", "/v1/tasks/1", 120, {}, "")

    orig_post, orig_asset = sd._post_raw, sd.async_asset
    sd._post_raw = _boom
    sd.async_asset = lambda aid, kind="", dest="": seen.append((aid, kind, dest))
    try:
        sd.generate_one("a test prompt with spaces", None,
                        {"ref_style": "top_image", "api_base": "http://127.0.0.1:1",
                         "endpoint": "/v1/images/generations", "model_id": "m",
                         "engine": "x"}, "img2img", attempts=3,
                        tmp_dir=str(tmp / "d1"), async_id_base="如意", async_dest="D:/x/ten-view.v1.png")
        ck("202 应抛 AsyncSubmitted", False, "没抛")
    except sd.AsyncSubmitted as e:
        ck("202 原样上抛（task_id 不被网关 id 顶替）", e.task_id == "run-x@如意-img2img1", e.task_id)
    ck("请求前登记本桶 asset_id（换桶才不会撞 409）",
       seen and seen[0][0] == "如意-img2img1", seen)
    ck("登记 kind=十视图 且 dest 直写终态文件",
       seen and seen[0][1] == "十视图" and seen[0][2].endswith("ten-view.v1.png"), seen)
    sd._post_raw, sd.async_asset = orig_post, orig_asset

    # ①b 换桶：前两桶请求失败 → 第三桶 202。三桶必须各有独立 asset_id，
    #     否则「同 task_id + 参数不同」被网关判 409，1900 宽度的救回机制全废。
    ids = []

    def _fail_twice_then_202(*a, **k):
        if len(ids) < 3:
            raise RuntimeError("mock 请求失败")
        raise sd.AsyncSubmitted("run-x@如意-img2img3", "/v1/tasks/3", 120, {}, "")

    sd._post_raw = _fail_twice_then_202
    sd.async_asset = lambda aid, kind="", dest="": ids.append(aid)
    try:
        sd.generate_one("a test prompt with spaces", None,
                        {"ref_style": "top_image", "api_base": "http://127.0.0.1:1",
                         "endpoint": "/v1/images/generations", "model_id": "m",
                         "engine": "x"}, "img2img", attempts=3,
                        tmp_dir=str(tmp / "d2"), async_id_base="如意",
                        async_dest="D:/x/ten-view.v1.png")
    except sd.AsyncSubmitted:
        pass
    ck("换桶 3 次登记 3 个独立 asset_id（不撞 409）",
       ids == ["如意-img2img1", "如意-img2img2", "如意-img2img3"], ids)
    sd._post_raw, sd.async_asset = orig_post, orig_asset

    # ② settle：回调落盘后的后处理（重采样 / 副本 / meta），绝不能重跑生成
    from PIL import Image
    case = tmp / "direct-settle"
    adir = case / "如意" / "default"
    adir.mkdir(parents=True, exist_ok=True)
    asset_p = case / "如意" / "asset.json"
    asset_p.write_text(json.dumps({"name": "如意", "outfits": {"default": {}}},
                                  ensure_ascii=False), encoding="utf-8")
    ck("无落盘文件时 settle 返回 1（回调尚未到，非错误）", sd.settle_direct(str(asset_p)) == 1)

    # 网关原始尺寸 1312×736 + 低频色块（真图的样子）→ 必须压成 1920×1080 并写副本。
    # 注意别用 os.urandom 造图：纯高频噪声被 LANCZOS 重采样 + 64×64 缩略后 stddev 掉到
    # 个位数，会被 _blank() 判成「近纯色空白」，自测就假失败了（真实整卡不会这样）。
    small = Image.new("RGB", (16, 9))
    for y in range(9):
        for x in range(16):
            small.putpixel((x, y), (x * 16, y * 28, (x * 7 + y * 11) % 256))
    small.resize((1312, 736), Image.NEAREST).save(adir / "ten-view.v1.png")
    rc = sd.settle_direct(str(asset_p))
    ck("settle 成功返回 0", rc == 0, rc)
    with Image.open(adir / "ten-view.v1.png") as im:
        ck("已重采样到 1920×1080（过 validate 尺寸门）", im.size == (1920, 1080), im.size)
    ck("写了 ten-view-studio.v1.png 副本", (adir / "ten-view-studio.v1.png").exists())
    meta = json.loads((adir / "ten-view-direct.json").read_text(encoding="utf-8"))
    ck("meta final_mode=async-landed", meta.get("final_mode") == "async-landed", meta.get("final_mode"))

    # 空白图（纯色）→ 判不可用返回 2，让上层报 warn 而不是当好图往下走
    adir2 = tmp / "direct-blank" / "如意" / "default"
    adir2.mkdir(parents=True, exist_ok=True)
    asset2 = tmp / "direct-blank" / "如意" / "asset.json"
    asset2.write_text(json.dumps({"name": "如意", "outfits": {"default": {}}},
                                 ensure_ascii=False), encoding="utf-8")
    Image.new("RGB", (1920, 1080), (128, 128, 128)).save(adir2 / "ten-view.v1.png")
    ck("空白整卡 settle 返回 2（不可用）", sd.settle_direct(str(asset2)) == 2)

    # ③ ⑥ 收口的分流：direct 必须调 --settle（只后处理），绝不能重跑 gen-direct（白烧整卡）
    import pipeline_steps as ps
    run_dir = tmp / "run-tv-direct"
    run_dir.mkdir(parents=True, exist_ok=True)
    aid = "如意-img2img1"
    tid = img_cb.task_id_for("run-tv-direct", aid)
    img_cb.write_record(run_dir, {"task_id": tid, "run_id": "run-tv-direct", "asset_id": aid,
                                  "kind": "十视图", "status": "submitted",
                                  "submitted_at": time.time()})

    def _land():
        time.sleep(1.0)
        rec = img_cb.read_record(run_dir, tid) or {}
        rec.update({"status": "done", "finished_at": time.time()})
        img_cb.write_record(run_dir, rec)

    threading.Thread(target=_land, daemon=True).start()
    calls = []
    steps2 = []
    done3, left3 = ps._tenview_async_settle(
        run_dir, "如意", ["node", "character-refs.mjs", "gen-direct", "asset.json"],
        lambda name, args, **kw: calls.append((name, list(args))) or "", steps2,
        lambda: None, "", direct=True, asset_path=str(asset_p))
    ck("direct 收口等到了回调", done3 == 1 and not left3, (done3, left3))
    argv = calls[0][1] if calls else []
    ck("direct 收口走 --settle（只后处理）", "--settle" in argv, calls)
    ck("direct 收口绝不重跑整卡", not any("gen-direct" in str(a) for a in argv), calls)


def test_direct_upstream(tmp):
    """L. 只有本机 P10 网关能带回调字段；直连上游必须纯同步。

    ⑥⑧ 的 provider 链 failover 到 agnes/openai/ark 直连时，上游不认
    task_id/sync_callback_url，也永远不会 POST 回调。误带字段 = 白写
    submitted + 收口空等满预算。
    """
    import provider_gen as pg
    pg.configure_async("http://127.0.0.1:8765/api/image-callback", "k",
                       "run-direct-upstream", str(tmp / ".img-async"))
    pg.async_asset("S99", "场景", str(tmp / "S99.png"))
    gw = "http://127.0.0.1:8798/v1/images/generations"
    ck("L 本机 P10 网关允许异步", pg.async_allowed_for_url(gw), gw)
    for u in ("https://apihub.agnes-ai.com/v1/images/generations",
              "https://api.openai.com/v1/images/generations",
              "https://ark.cn-beijing.volces.com/api/v3/images/generations"):
        ck("L 直连上游不带异步字段 [%s]" % urllib.parse.urlsplit(u).netloc,
           not pg.async_allowed_for_url(u), u)

    # 端到端看真实 _http 组包：mock urlopen 捕获 Request.data
    seen = []

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b'{"data":[{"b64_json":""}]}'

    def _fake_open(req, timeout=None):
        seen.append(json.loads(req.data.decode("utf-8")) if req.data else {})
        return _Resp()

    orig = urllib.request.urlopen
    urllib.request.urlopen = _fake_open
    try:
        pg.httpc._http("POST", gw, {"model": "m", "prompt": "p"}, {}, timeout=2, tries=1)
        pg.httpc._http("POST", "https://apihub.agnes-ai.com/v1/images/generations",
                 {"model": "m", "prompt": "p"}, {}, timeout=2, tries=1)
    finally:
        urllib.request.urlopen = orig
    ck("L _http 给网关请求带 task_id", "task_id" in (seen[0] if seen else {}), seen)
    ck("L _http 给直连上游一字不改",
       not any(k in (seen[1] if len(seen) > 1 else {})
               for k in ("task_id", "sync_callback_url", "sync_callback_token", "mode")),
       seen)


def test_thread_asset(tmp):
    """K. 并发登记隔离：⑥⑧ 线程池里每格必须写自己的 dest。

    真机踩到：⑧ 的 202 没落记录 → 回调被当成「未登记」，图写进 scene-props/
    而不是 frames/。修完记录后还要防第二个坑：进程级 _ASYNC_ASSET 被并发
    的另一格覆盖，A 的回调会写进 B 的文件。这里用屏障强制交错验证。
    """
    import time as _time
    import provider_gen as pg
    rdir = tmp / "run-thread"
    adir = rdir / ".img-async"
    on = pg.configure_async("http://127.0.0.1:8765/api/image-callback", "k",
                            "run-thread", str(adir))
    ck("K 并发用例启用异步", on, on)
    barrier = threading.Barrier(2)
    got = []

    def worker(aid):
        pg.async_asset(aid, "关键帧", str(rdir / "frames" / (aid + ".png")))
        barrier.wait()             # 两边都登记完再各自收 202 → 全局 dict 必串
        _time.sleep(0.05)
        err = pg.AsyncSubmitted("run-thread@" + aid, "/v1/tasks/x", 10)
        pg._async_record_submitted(err)
        got.append((aid, err.task_id))

    ts = [threading.Thread(target=worker, args=(a,)) for a in ("f1", "f2")]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    ck("K 两线程都完成", len(got) == 2, got)
    for aid, tid in got:
        rec = img_cb.read_record(rdir, tid) or {}
        ck("K %s 的 asset_id 不串" % aid, rec.get("asset_id") == aid, rec)
        ck("K %s 的 kind 不串" % aid, rec.get("kind") == "关键帧", rec)
        ck("K %s 的 dest 不串格" % aid,
           rec.get("dest", "").replace("\\", "/").endswith("/frames/%s.png" % aid), rec)


def _mock_get_gateway():
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            tid = self.path.rsplit("/", 1)[-1]
            run_dir = None
            for d in Path(img_cb.OUTPUT_DIR).glob("run-poll*"):
                run_dir = d
            rec = img_cb.read_record(run_dir, tid) if run_dir else None
            body = json.dumps({"task_id": tid, "status": "succeeded",
                               "object": "image.task",
                               "image_b64": (rec or {}).get("_b64")}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


def main():
    print("=" * 62)
    print("图片异步兜底离线回归（目标：不改同步路径、202 可收口）")
    print("=" * 62)
    os.environ["SHUOHAO_IMG_CB_KEY"] = "selftest-key"
    with tempfile.TemporaryDirectory(prefix="img-async-") as d:
        tmp = Path(d)
        img_cb.OUTPUT_DIR = tmp
        test_ids()
        test_callback(tmp)
        test_provider_units()
        test_subprocess(tmp, "sync", expect_png=True)
        test_subprocess(tmp, "async", expect_png=False)
        test_subprocess(tmp, "strict", expect_png=True)   # 网关不认字段 → 必须退回同步
        test_http_roundtrip(tmp)
        test_dest_and_env(tmp)
        test_poll_fallback(tmp)
        test_wait(tmp)
        test_direct(tmp)
        test_direct_upstream(tmp)
        test_thread_asset(tmp)
    print("-" * 62)
    print("通过 %d 项，失败 %d 项" % (len(PASS), len(FAIL)))
    if FAIL:
        for f in FAIL:
            print("  ✗ " + f)
        return 1
    print("ALL_PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
