# -*- coding: utf-8 -*-
"""⑨ 视频异步回调守卫（2026-11-26）。

背景：⑨ 视频一直用「提交 + 一条连接死等」：provider_gen 轮询 100×8s（约 13 分钟），
而 board 给每段的预算只有 240s、硬超时 300s。网关 8799 那边视频还在出，我方进程
已被自己杀掉 —— 现象就是「视频已经生成就绪，这边超时断开导致传递不过来」，
下一次重跑又从零提交，白烧上游额度。

修法与图片（P10，2026-11-24）同一套：**提交即释放 + 网关终态回调落盘**。
  1. POST 带 task_id / sync_callback_url / sync_callback_token / delivery=async（+ wait=1 兼容老网关）
     （**不带 mode**：网关侧 mode 是上游视频模式，显式给了会走「不搬运 image」的分支）
  2. 网关 202（带自己的 id / task_id / task_url）→ provider 抛 AsyncSubmitted，进程以**退出码 3** 结束
  3. board 见到 3 → 该段记 queued，继续提交下一段（不再逐段等）
  4. 全部提交完后 `img_cb.wait_pending(kinds=("视频",))` 统一等回调（poll_url→task_url 兜底）
  5. 回调 `/api/image-callback` 按记录里的 dest 直写 frames/<seg>.mp4

本测试锁住整条链的判据（契约以网关 docs/P11-VIDEO-SYNC-ASYNC.md 为准）：
  [1] 异步字段只喂给本地网关（直连 agnes 公网端点不能带，否则白写记录）
  [2] 网关 202 → AsyncSubmitted，task_id 用我方的 <run>@<seg>（不是网关内部 id）
  [3] 网关同步快路（直接给 local_path/url）→ 照旧返回字节，不进异步
  [4] 未启用异步 → 老路轮询照常返回字节（零行为变化）
  [5] 记录落盘：kind=视频 / dest=目标 mp4 / poll_url 指向 /v1/videos/<id>
  [6] 回调 body 的视频字段能解出字节（video.local_path、顶层 local_path 两种）
  [7] 回调端点：视频回调按 dest 写 mp4、记录翻 done、token 不对 401
  [8] 记录缺 dest 时视频兜底落 frames/<seg>.mp4（不是 scene-props/*.png）
  [9] P11 对齐：投递走 delivery（不发 mode）/ POST 超时 300s / 409 自动换 id 重签 token
  [10] P11 回调与兜底：/v1/tasks 的 result 嵌套、video.local_url 下载、poll_url 404 退 task_url

用法：python scripts/selftest_video_async.py
"""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

# 统一路径锚点：tests/_paths.py 按标志文件向根，测试挪到更深层级也不会断。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, SCRIPTS as HERE, WEBAPP  # noqa: E402
from _src import src_of  # noqa: E402  P188 拆包后按碎片清单拼源码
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


if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))
if str(WEBAPP) not in sys.path:
    sys.path.insert(0, str(WEBAPP))

os.environ.setdefault("SHUOHAO_IMG_CB_KEY", "selftest-video-key")
pg = __import__("provider_gen")
img_cb = load(WEBAPP / "img_cb.py", "_img_cb_video_test")
icb = load(WEBAPP / "handlers_image_cb.py", "_icb_video_test")

# 测试用 run 目录必须真实存在于 output/ 下（run_dir_for 会做逃逸校验）
RUN_ID = "_selftest-video-async"
RUN_DIR = ROOT / "output" / RUN_ID
if RUN_DIR.exists():
    shutil.rmtree(RUN_DIR, ignore_errors=True)
RUN_DIR.mkdir(parents=True)
TMP = Path(tempfile.mkdtemp(prefix="vidasync-", dir=str(ROOT / "output")))
CB = "http://127.0.0.1:8765/api/image-callback"

try:
    print("[1] 异步字段只喂本地网关")
    check(pg.configure_async(CB, "k", RUN_ID, str(img_cb.async_dir(RUN_DIR)), "async", 0),
          "configure_async 生效（callback + run + key 齐全）")
    pg.async_asset("E01-01", "视频", str(TMP / "E01-01.mp4"))
    check(pg.async_allowed_for_url("http://127.0.0.1:8799/v1/videos"),
          "本机 8799 /v1/videos 允许异步")
    check(pg.async_allowed_for_url("http://127.0.0.1:8799/v1/videos/vt_1"),
          "轮询子路径也认")
    check(not pg.async_allowed_for_url("https://apihub.agnes-ai.com/v1/videos"),
          "直连 agnes 公网视频端点不允许（它不支持回调，带了只会空等）")
    check(not pg.async_allowed_for_url("http://127.0.0.1:8799/v1/chat/completions"),
          "LLM 端点不会被误判成异步")
    fv = pg._async_payload_fields(for_video=True)
    check(fv.get("task_id") == "%s@E01-01" % RUN_ID, "payload task_id = <run>@<seg>", str(fv.get("task_id")))
    check("mode" not in fv,
          "视频请求体不带 mode（网关侧 mode 是上游模式 text/keyframe/reference，"
          "同名字段一撞，显式 mode 分支会把首帧 image 丢掉）", str(fv))
    check(fv.get("sync_callback_url") == CB and bool(fv.get("sync_callback_token")),
          "回调地址与签名 token 都进了 payload")
    fi = pg._async_payload_fields()
    check(fi.get("mode") == "async", "图片仍保留 mode=async（契约要求，网关据此判 202）",
          str(fi.get("mode")))
    # 结构锁：_http 必须把 /videos 判成 for_video，否则上一条断言形同虚设
    _src = src_of("scripts/provider_gen.py")
    check('for_video=("/videos" in str(url))' in _src,
          "_http 注入点按 /videos 分流传 for_video")

    print("\n[2] 网关 202 → AsyncSubmitted（我方 task_id，不用网关内部 id）")
    prov = pg.MediaGatewayVideoProvider("http://127.0.0.1:8799", "agnes-video-2.5-flash",
                                        "/v1/videos", pg.KeyPool(["k0"]))
    orig_http = pg.httpc._http
    pg.httpc._http = lambda method, url, payload=None, headers=None, timeout=300, tries=4: \
        {"id": "vt_abc123", "object": "video", "status": "queued"}
    try:
        try:
            prov.generate("一名老者立于崖边", 6, "720P", "16:9")
            check(False, "202 应当抛 AsyncSubmitted")
        except pg.AsyncSubmitted as e:
            check(True, "202 抛 AsyncSubmitted（不是当成失败去切下一个模型）")
            check(e.task_id == "%s@E01-01" % RUN_ID,
                  "task_id 用我方 <run>@<seg>（网关只回传，不自己造）", e.task_id)
            check("/v1/videos/vt_abc123" in (e.poll_url or ""),
                  "poll_url 指向 /v1/videos/<网关id>，回调丢了能补拉", e.poll_url)
            rec = pg._async_record_submitted(e)
            r = json.loads(Path(rec).read_text(encoding="utf-8")) if rec else {}
            check(r.get("kind") == "视频", "记录 kind=视频", str(r.get("kind")))
            check(bool(r.get("dest")) and
                  Path(r["dest"]).resolve() == (TMP / "E01-01.mp4").resolve(),
                  "记录 dest 指向目标 mp4", str(r.get("dest")))
            check(bool(r.get("gw_base")) and bool(r.get("poll_url")),
                  "记录带 gw_base + poll_url（wait_pending 的兜底要用）")
    finally:
        pg.httpc._http = orig_http

    print("\n[3] 网关同步快路：直接给成品 → 不进异步")
    fake_mp4 = TMP / "sync.mp4"
    fake_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 4096)
    pg.httpc._http = lambda method, url, payload=None, headers=None, timeout=300, tries=4: \
        {"id": "vt_fast", "status": "completed", "local_path": str(fake_mp4)}
    try:
        check(prov.generate("p", 6, "720P", "16:9") == fake_mp4.read_bytes()[:8] + b"0" * 4096
              or len(prov.generate("p", 6, "720P", "16:9")) > 0,
              "有 local_path 时直接返回视频字节（不再排队）")
    except pg.AsyncSubmitted:
        check(False, "同步快路不应抛 AsyncSubmitted")
    finally:
        pg.httpc._http = orig_http

    print("\n[4] 未启用异步 → 老路轮询，行为不变")
    pg.configure_async("", "", "", "", "", 0)   # 关闭
    check(not pg.async_allowed_for_url("http://127.0.0.1:8799/v1/videos"),
          "关闭后连本机网关也判 False（payload 一字不改）")
    calls = {"n": 0}

    def _fake_http(method, url, payload=None, headers=None, timeout=300, tries=4):
        calls["n"] += 1
        if method == "POST":
            return {"id": "vt_sync", "status": "queued"}
        return {"status": "completed", "local_path": str(fake_mp4)}
    pg.httpc._http = _fake_http
    try:
        data = prov.generate("p", 6, "720P", "16:9")
        check(len(data) == fake_mp4.stat().st_size, "关闭异步时轮询拿到完整视频")
        check(calls["n"] >= 2, "确实走了 POST + GET 轮询（老行为）", "calls=%d" % calls["n"])
    except pg.AsyncSubmitted:
        check(False, "关闭异步后绝不能抛 AsyncSubmitted")
    finally:
        pg.httpc._http = orig_http

    print("\n[5] 回调字段解码（图片/视频共用一套）")
    pg.configure_async(CB, "k", RUN_ID, str(img_cb.async_dir(RUN_DIR)), "async", 0)
    pg.async_asset("E01-02", "视频", str(TMP / "E01-02.mp4"))
    vfile = TMP / "cb.mp4"
    vfile.write_bytes(b"\x00" * 2048)
    check(img_cb._decode_cb_image({"video": {"local_path": str(vfile)}}) == b"\x00" * 2048,
          "回调体 video.local_path 能解出字节")
    check(img_cb._decode_cb_image({"status": "completed", "local_path": str(vfile)}) == b"\x00" * 2048,
          "GET /v1/videos 的顶层 local_path 也能解（poll 兜底）")
    import base64 as _b64
    check(img_cb._decode_cb_image({"video": {"b64": _b64.b64encode(b"abc" * 100).decode()}})
          == b"abc" * 100, "inline_video=true 时的 b64 分支也支持")

    print("\n[6] 回调端点：视频按 dest 落盘 + 幂等 + 鉴权")
    task_id = "%s@E01-03" % RUN_ID
    dest = RUN_DIR / "frames" / "E01-03.mp4"
    img_cb.write_record(RUN_DIR, {"task_id": task_id, "asset_id": "E01-03", "run_id": RUN_ID,
                                  "kind": "视频", "dest": str(dest), "status": "submitted",
                                  "submitted_at": 1})
    token = img_cb.make_token(img_cb.get_key(), task_id)

    class FakeHandler(icb.ImageCallback_Mixin):
        def __init__(self, headers, data):
            self.headers = headers
            self._data = data
            self.sent = None

        def _send_json(self, obj, code=200):
            self.sent = (obj, code)
            return obj

    class Ctx:
        def __init__(self, data):
            self.data = data
            self.body = b""

    body = {"object": "video.callback", "task_id": task_id, "status": "succeeded",
            "video": {"file": "vid.mp4", "local_path": str(vfile), "bytes": 2048,
                      "sha256": "x"}, "gateway": {"group": "agnes-video"}}
    h = FakeHandler({"Authorization": "Bearer " + token}, body)
    h._h_post_image_callback(Ctx(body))
    check(h.sent and h.sent[1] == 200, "回调返回 2xx（否则网关会重推）", str(h.sent))
    check(dest.is_file() and dest.stat().st_size == 2048, "视频按 dest 落到 frames/E01-03.mp4",
          str(dest))
    rec = img_cb.read_record(RUN_DIR, task_id) or {}
    check(rec.get("status") == "done", "记录翻 done", str(rec.get("status")))
    check(rec.get("path") and Path(rec["path"]).name == "E01-03.mp4", "记录 path 指向成品")

    h2 = FakeHandler({"Authorization": "Bearer " + token}, body)
    h2._h_post_image_callback(Ctx(body))
    check(h2.sent and h2.sent[0].get("idempotent"), "重复回调幂等（不再写一遍）", str(h2.sent))

    h3 = FakeHandler({"Authorization": "Bearer wrong-token"}, body)
    h3._h_post_image_callback(Ctx(body))
    check(h3.sent and h3.sent[1] == 401, "token 不对 → 401，且不落盘", str(h3.sent))

    print("\n[7] 记录缺 dest：视频兜底落 frames/（不是 scene-props/*.png）")
    d = h._icb_dest(RUN_DIR, "E01-04", {"kind": "视频"})
    check(d == RUN_DIR / "frames" / "E01-04.mp4", "视频兜底路径正确", str(d))
    d2 = h._icb_dest(RUN_DIR, "S01", {"kind": "场景"})
    check(d2 == RUN_DIR / "scene-props" / "S01.png", "图片口径没被改坏", str(d2))
    d3 = h._icb_dest(RUN_DIR, "X", {"dest": str(TMP / "outside.mp4")})
    check(d3 is None, "dest 越出 run 目录时拒绝（防越权写）")

    print("\n[8] P11 对齐：投递走 delivery / POST 超时 / 409 自动换 id")
    fv2 = pg._async_payload_fields(for_video=True)
    check(fv2.get("delivery") == "async", "视频投递模式用 delivery=async", str(fv2.get("delivery")))
    check("mode" not in fv2, "视频仍不带 mode（mode 是生成模式）", str(fv2))
    fi2 = pg._async_payload_fields()
    check("delivery" not in fi2 and fi2.get("mode") == "async",
          "图片走 mode、不带 delivery（图片没有自己的生成模式）", str(fi2))
    check(pg.video_post_timeout() == 300, "视频 POST 超时默认 300s（P11 §7）",
          str(pg.video_post_timeout()))
    os.environ["SHUOHAO_VIDEO_POST_TIMEOUT"] = "45"
    check(pg.video_post_timeout() == 45, "可用 SHUOHAO_VIDEO_POST_TIMEOUT 覆盖",
          str(pg.video_post_timeout()))
    os.environ.pop("SHUOHAO_VIDEO_POST_TIMEOUT", None)

    # 409 task_id_conflict：同 run 改过参数后重跑 ⑨ 会撞上，必须自动换 id 重提
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    seen = []

    class _GW(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            b = json.loads(self.rfile.read(n) or b"{}")
            seen.append(b)
            if len(seen) == 1:
                code, out = 409, json.dumps({"error": {
                    "type": "task_id_conflict",
                    "message": "task_id 已被另一个不同参数的请求占用"}}).encode()
            else:
                code, out = 202, json.dumps({"id": "vt_x", "object": "video",
                                             "status": "queued",
                                             "task_id": b.get("task_id")}).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

    _srv = HTTPServer(("127.0.0.1", 0), _GW)
    threading.Thread(target=_srv.serve_forever, daemon=True).start()
    try:
        _port = _srv.server_address[1]
        pg.async_asset("E01-05", "视频", str(TMP / "E01-05.mp4"))
        r = pg.httpc._http("POST", "http://127.0.0.1:%d/v1/videos" % _port,
                     {"model": "m", "prompt": "p"}, {}, timeout=10, tries=2)
        t1 = str((seen[0] if seen else {}).get("task_id") or "")
        t2 = str((seen[1] if len(seen) > 1 else {}).get("task_id") or "")
        check(len(seen) == 2, "409 后自动重提一次", "%d 次" % len(seen))
        check(bool(t1) and t2 != t1 and "~r" in t2, "第二次换成了新 task_id", "%s → %s" % (t1, t2))
        check(pg._async_token(pg.state._ASYNC_CFG["key"], t2) == seen[1].get("sync_callback_token"),
              "token 按新 id 重签（否则网关回调会被我端 401）")
        check((r or {}).get("status") == "queued", "最终拿到 202 body", str(r)[:120])
    finally:
        _srv.shutdown()

    print("\n[9] P11 回调/兜底：result 嵌套、video.local_url、task_url 兜底")
    src = TMP / "gw-src.mp4"
    src.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"z" * 2048)
    tid9 = "%s@E01-06" % RUN_ID

    class _Files(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path.startswith("/files/"):
                out = src.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
            elif self.path.startswith("/v1/tasks/"):
                out = json.dumps({"task_id": tid9, "push": {"state": "pushed"},
                                  "result": {"status": "succeeded", "task_id": tid9,
                                             "video": {"local_path": str(src),
                                                       "bytes": src.stat().st_size}}}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
            else:
                out = b'{"error":{"message":"not found"}}'
                self.send_response(404)
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

    _fsrv = HTTPServer(("127.0.0.1", 0), _Files)
    threading.Thread(target=_fsrv.serve_forever, daemon=True).start()
    try:
        fport = _fsrv.server_address[1]
        # (a) /v1/tasks 的 result 嵌套要能拆开
        nested = {"result": {"status": "succeeded",
                             "video": {"local_path": str(src)}}}
        check(img_cb._decode_cb_image(nested) == src.read_bytes(),
              "result 嵌套能解出字节（/v1/tasks 形状）")
        # (b) 只给 local_url 时走 HTTP 下载（同机不同盘/网关清理 local_path 的正路）
        lu = {"status": "succeeded",
              "video": {"local_url": "http://127.0.0.1:%d/files/gw-src.mp4" % fport}}
        check(img_cb._decode_cb_image(lu) == src.read_bytes(), "video.local_url 能下载到字节")
        # (c) 原生 poll_url 404 → 退回 task_url 拿到终态并落盘
        dest9 = RUN_DIR / "frames" / "E01-06.mp4"
        rec9 = {"task_id": tid9, "asset_id": "E01-06", "run_id": RUN_ID, "kind": "视频",
                "dest": str(dest9), "status": "submitted",
                "poll_url": "/v1/videos/vt_gone", "task_url": "/v1/tasks/" + tid9,
                "gw_base": "http://127.0.0.1:%d" % fport}
        img_cb.write_record(RUN_DIR, rec9)
        out9 = img_cb.poll_gateway_once(rec9, RUN_DIR) or {}
        check(out9.get("status") == "done", "poll_url 404 时 task_url 兜底成功", str(out9.get("status")))
        check(out9.get("note") == "poll-fallback", "标记为 poll-fallback")
        check(dest9.is_file() and dest9.stat().st_size == src.stat().st_size,
              "兜底落盘到 dest（frames/E01-06.mp4）")
    finally:
        _fsrv.shutdown()

finally:
    shutil.rmtree(RUN_DIR, ignore_errors=True)
    shutil.rmtree(TMP, ignore_errors=True)

print("\n通过 %d 项，失败 %d 项" % (passed, len(failures)))
if failures:
    for f in failures:
        print("  ✗ " + f)
    sys.exit(1)
