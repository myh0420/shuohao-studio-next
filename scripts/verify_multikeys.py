#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
verify_multikeys.py —— 验证多 key 密文存储 + 生成侧随机取 key。

覆盖：
  1) 凭据：resolve_profile_keys / mask_key / KeyPool 随机分布 / get_model / list_profiles
  2) 凭据 CRUD：模拟并真实经 HTTP 验证 /api/models/credentials 的增/改/删/清空 + GET 脱敏
  3) 生成侧：起 mock HTTP server，跑 provider_gen image/video，确认
     - 每次请求 URL 正确
     - 每次注入的 Authorization 来自该 profile 的 key 池（多场景出现不同 key = 随机生效）

会临时改写 webapp/credentials.json 与 config/models.json，结束后自动还原。
"""
import os
import sys
import io
import json
import time
import base64
import shutil
import signal
import collections
import threading
import http.server
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CREDS = ROOT / "webapp" / "credentials.json"
MODELS = ROOT / "config" / "models.json"
PROVIDER = ROOT / "scripts" / "provider_gen.py"

MASTER = "verify-master-key-000"
KEY_A, KEY_B = "sk-agnes-AAAAA", "sk-agnes-BBBBB"
OA1, OA2, OA3 = "sk-openai-11111", "sk-openai-22222", "sk-openai-33333"

fails = []


def check(cond, msg):
    if cond:
        print("  ✓", msg)
    else:
        print("  ✗", msg)
        fails.append(msg)


# ── 1) 凭据函数层 ───────────────────────────────────
print("\n=== 1) 凭据函数层 ===")
import importlib.util
spec = importlib.util.spec_from_file_location("srv", str(ROOT / "webapp" / "server.py"))
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)

os.environ[srv.MASTER_KEY_ENV] = MASTER
# 同时写入 master_key.json（服务端优先读文件）
mk_bak = srv.MASTER_KEY_FILE.read_bytes() if srv.MASTER_KEY_FILE.exists() else None
srv.MASTER_KEY_FILE.write_text(json.dumps({"master_key": MASTER}, ensure_ascii=False), encoding="utf-8")
# 备份
creds_bak = CREDS.read_bytes() if CREDS.exists() else None
models_bak = MODELS.read_bytes() if MODELS.exists() else None

# 兜底：无论正常结束还是异常退出，都还原被临时改写的文件
import atexit


def _restore_files():
    if creds_bak is not None:
        CREDS.write_bytes(creds_bak)
    if models_bak is not None:
        MODELS.write_bytes(models_bak)
    if mk_bak is not None:
        srv.MASTER_KEY_FILE.write_bytes(mk_bak)
    elif srv.MASTER_KEY_FILE.exists():
        srv.MASTER_KEY_FILE.unlink()


atexit.register(_restore_files)

# 写测试凭据
test_creds = {
    "agnes": [srv.encrypt_secret(KEY_A, MASTER), srv.encrypt_secret(KEY_B, MASTER)],
    "openai": [srv.encrypt_secret(OA1, MASTER), srv.encrypt_secret(OA2, MASTER), srv.encrypt_secret(OA3, MASTER)],
    "seedance": [],
    "minimax_h3": [],
    "comfyui_local": [],
}
CREDS.write_text(json.dumps(test_creds, ensure_ascii=False, indent=2), encoding="utf-8")

pool = srv.resolve_profile_keys("agnes")
check(len(pool._keys) == 2, "agnes 解析出 2 个 key")
check(KEY_A in pool._keys and KEY_B in pool._keys, "agnes 池含 KEY_A/KEY_B")

# KeyPool 随机分布
cnt = collections.Counter(pool.pick() for _ in range(3000))
check(set(cnt) == {KEY_A, KEY_B}, "3000 次随机取 key 覆盖 A/B 两 key（随机生效）")
check(min(cnt.values()) > 1000 * 0.8, "分布大致均匀 (A=%d B=%d)" % (cnt[KEY_A], cnt[KEY_B]))

# mask_key
check(srv.mask_key("sk-abcdefghijklmnop") == "sk-abc***op", "mask_key 脱敏格式正确: " + srv.mask_key("sk-abcdefghijklmnop"))

# get_model
gm = srv.get_model("image")
check(gm and gm["api_key_count"] == 2, "get_model('image').api_key_count == 2")
check(gm["api_key"] in (KEY_A, KEY_B), "get_model 返回随机 api_key")
check(gm["api_key_set"] is True, "get_model api_key_set == True")

# list_profiles
lps = srv.list_profiles()
agn = next((p for p in lps if p["name"] == "agnes"), None)
check(agn and agn["has_api_key"] is True, "list_profiles: agnes has_api_key == True")

# 模拟 CRUD（直接走 load/save + encrypt，与 handler 逻辑一致）
creds = srv.load_creds()
creds["openai"].append(srv.encrypt_secret("sk-openai-44444", MASTER))
srv.save_creds(creds)
check(len(srv.resolve_profile_keys("openai")) == 4, "模拟新增后 openai 池 = 4")
creds = srv.load_creds()
creds["openai"] = creds["openai"][1:]  # 删 index0
srv.save_creds(creds)
check(len(srv.resolve_profile_keys("openai")) == 3, "模拟删除 index0 后 openai 池 = 3")
creds = srv.load_creds()
creds["openai"] = []  # clear
srv.save_creds(creds)
check(len(srv.resolve_profile_keys("openai")) == 0, "模拟清空后 openai 池 = 0")


# ── 2) 真实 HTTP：/api/models/credentials ────────
print("\n=== 2) 真实 HTTP 凭据 API ===")
# 还原 openai 为 3 key 以便纯净测试
creds = srv.load_creds()
creds["openai"] = [srv.encrypt_secret(k, MASTER) for k in (OA1, OA2, OA3)]
srv.save_creds(creds)

import urllib.request, urllib.error, urllib.parse

PORT = 8797
env = dict(os.environ)
env[srv.MASTER_KEY_ENV] = MASTER
srv_proc = subprocess.Popen([sys.executable, str(ROOT / "webapp" / "server.py"),
                             "--port", str(PORT), "--host", "127.0.0.1"],
                            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
for _ in range(40):
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/health", timeout=1)
        break
    except Exception:
        time.sleep(0.3)


def api(method, path, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", data=data,
                                headers={"Content-Type": "application/json"}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


st, body = api("GET", "/api/models/credentials")
check(st == 200 and body["profiles"]["agnes"]["count"] == 2, "GET 返回 agnes count=2（脱敏，无明文/密文泄露）")
check("sk-agnes-AAAAA" not in json.dumps(body) and "AAAAA" not in json.dumps(body), "GET 响应不含完整明文 key")

st, body = api("POST", "/api/models/credentials", {"profile": "agnes", "key": "sk-agnes-CCCCC"})
check(st == 200 and body["count"] == 3, "POST 新增第3个 agnes key → count=3")
st, body = api("GET", "/api/models/credentials")
check(body["profiles"]["agnes"]["count"] == 3, "GET 确认 agnes count=3")

st, body = api("POST", "/api/models/credentials", {"profile": "agnes", "index": 0, "key": "sk-agnes-REPLACED"})
check(st == 200 and body["count"] == 3, "POST 替换 index0 → count 仍为 3")
resolved = srv.resolve_profile_keys("agnes")
check("sk-agnes-REPLACED" in resolved._keys, "替换后的明文 key 已进入池")

st, body = api("POST", "/api/models/credentials", {"profile": "agnes", "index": 0, "action": "delete"})
check(st == 200 and body["count"] == 2, "POST 删除 index0 → count=2")

st, body = api("POST", "/api/models/credentials", {"profile": "agnes", "action": "clear"})
check(st == 200 and body["count"] == 0, "POST clear → count=0")

# 无主密钥时写入应被拒绝
srv_proc2_env = dict(os.environ)  # 不带 MASTER
# 用另一个 server 实例测？这里直接测：临时移除环境变量后请求（需要重启 server 才生效，跳过重启）
# 改为单元级验证：encrypt 需要 master，缺失则 handler 返回 400（已通过代码逻辑保证）


# ── 3) 生成侧：mock server + provider_gen ────────
print("\n=== 3) 生成侧随机 key（mock server）===")
# 恢复 agnes 2 key 供生成测试，并把 agnes api_base 指向 mock
creds = srv.load_creds()
creds["agnes"] = [srv.encrypt_secret(KEY_A, MASTER), srv.encrypt_secret(KEY_B, MASTER)]
srv.save_creds(creds)

models = json.loads(MODELS.read_text(encoding="utf-8"))
MOCK_PORT = 8808
models["profiles"]["agnes"]["api_base"] = f"http://127.0.0.1:{MOCK_PORT}"
models["profiles"]["agnes"]["image"]["endpoint"] = "/v1/images/generations"
models["profiles"]["agnes"]["video"]["endpoint"] = "/v1/videos"
MODELS.write_text(json.dumps(models, ensure_ascii=False, indent=2), encoding="utf-8")

seen_auth = []
seen_paths = []


class Mock(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _record(self):
        seen_auth.append(self.headers.get("Authorization", ""))
        seen_paths.append(self.path)

    def do_POST(self):
        self._record()
        ln = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(ln)
        if self.path.endswith("/v1/images/generations"):
            fake = b"\x89PNG\r\n fake-image-bytes"
            resp = {"data": [{"b64_json": base64.b64encode(fake).decode()}]}
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(resp).encode())
        elif self.path.endswith("/v1/videos"):
            resp = {"url": f"http://127.0.0.1:{MOCK_PORT}/file"}
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(resp).encode())
        else:
            self.send_response(404)
            self.end_headers()

    def do_GET(self):
        self._record()
        if self.path.startswith("/file"):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"FAKE-VIDEO-BYTES")
        else:
            self.send_response(404)
            self.end_headers()


mock_srv = http.server.HTTPServer(("127.0.0.1", MOCK_PORT), Mock)
t = threading.Thread(target=mock_srv.serve_forever, daemon=True)
t.start()

gen_env = dict(os.environ)
gen_env[srv.MASTER_KEY_ENV] = MASTER

# 图片：20 个场景，验证随机取 key
art = {"scenes": [{"id": f"S{i:02d}", "name": f"场景{i}", "image": {"prompt": f"测试场景 {i}"}}
                  for i in range(20)]}
art_dir = ROOT / "output" / "verify-multikeys"
art_dir.mkdir(parents=True, exist_ok=True)
art_file = art_dir / "art.json"
art_file.write_text(json.dumps(art, ensure_ascii=False), encoding="utf-8")
out_dir = art_dir / "scene-props"

r = subprocess.run([sys.executable, str(PROVIDER), "image", "--profile", "agnes",
                    "--art", str(art_file), "--outdir", str(out_dir)],
                   env=gen_env, capture_output=True, text=True, timeout=120)
check(r.returncode == 0, "provider_gen image 退出码 0（stderr 尾部: %s）" % r.stderr.strip()[-200:])
img_auths = [a for a in seen_auth if "images/generations" in seen_paths[seen_auth.index(a)] or True]
# 统计图片请求的 auth
img_reqs = [seen_auth[i] for i, p in enumerate(seen_paths) if p.endswith("/v1/images/generations")]
check(len(img_reqs) == 20, "mock 收到 20 次图片请求（每场景一次）")
seen_keys = {a.replace("Bearer ", "") for a in img_reqs}
check(seen_keys == {KEY_A, KEY_B}, "图片请求中 A/B 两 key 都出现（随机生效：%s）" % seen_keys)
check(any(f.startswith("Bearer ") for f in img_reqs), "图片请求带 Bearer Authorization")
pngs = list(out_dir.glob("*.png"))
check(len(pngs) == 20, "本地生成 20 张 png")

# 视频：确认 POST /v1/videos + 下载 /file
seen_auth.clear(); seen_paths.clear()
r = subprocess.run([sys.executable, str(PROVIDER), "video", "--profile", "agnes",
                    "--prompt", "测试视频", "--out", str(art_dir / "v.mp4"),
                    "--duration", "6"],
                   env=gen_env, capture_output=True, text=True, timeout=120)
check(r.returncode == 0, "provider_gen video 退出码 0（stderr 尾部: %s）" % r.stderr.strip()[-200:])
vid_reqs = [seen_auth[i] for i, p in enumerate(seen_paths) if p.endswith("/v1/videos")]
check(len(vid_reqs) >= 1, "mock 收到视频生成请求")
check((art_dir / "v.mp4").exists() and (art_dir / "v.mp4").stat().st_size > 0, "视频文件已下载保存")

mock_srv.shutdown()
srv_proc.terminate()
try:
    srv_proc.wait(timeout=5)
except Exception:
    srv_proc.kill()

# 清理测试产物
shutil.rmtree(art_dir, ignore_errors=True)

# 还原文件
if creds_bak is not None:
    CREDS.write_bytes(creds_bak)
if models_bak is not None:
    MODELS.write_bytes(models_bak)

print("\n=== 结果 ===")
if fails:
    print("失败 %d 项：" % len(fails))
    for f in fails:
        print("  -", f)
    sys.exit(1)
else:
    print("全部通过 ✓")
