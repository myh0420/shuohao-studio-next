#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""图片异步生成的回调契约（零上层依赖，可被 server / pipeline_steps / 子进程共用）。

存在理由（2026-11-24）：③b 场景/道具出图曾整批卡死——网关一张图 8~9 分钟，
我方单请求 300s 先断、总预算 1350s 又被看门狗 kill，结果「网关出了很多张、
我方只落一张」。改成 **同步优先 + 异步兜底**：

  * 能在我方同步窗口内出完 → 网关照旧 200 直接返图（路径完全不变）
  * 出不完 → 网关 202 + task_id，我方先收下，出完由网关 POST 回调落盘

本模块只负责三件跨进程必须一致的事：
  1. **共享密钥**：`get_key()` 懒创建 `webapp/.jobs/img-callback.key`（0600），
     8765 主服务与 `provider_gen.py` 子进程读同一份 → 签名能对上。
  2. **task_id 编解码**：`<run_id>@<asset_id>`。run_id 里本来就有 `-`，
     所以用 `@` 作分隔符并按 `rsplit` 解，避免「从左边数第几个 `-`」这种脆解析。
  3. **异步记录目录**：`<run>/.img-async/<task_id>.json`。
     provider_gen 提交后写 `submitted`；8765 回调收到图后改成 `done/failed`；
     pipeline_steps 轮询这一目录判断「本步是否全部收齐」。

设计约束：**token 由调用方生成、网关只回传**。网关不知道我方 run 目录结构，
让它自己构造 task_id 会导致回调落不到正确位置。
"""
import hashlib
import hmac
import json
import os
import secrets
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).parent.resolve()
PROJECT_ROOT = HERE.parent
JOBS_DIR = HERE / ".jobs"
KEY_FILE = JOBS_DIR / "img-callback.key"
KEY_ENV = "SHUOHAO_IMG_CB_KEY"
OUTPUT_DIR = PROJECT_ROOT / "output"

# task_id 分隔符：run_id（run-1795507923-17ec6f00）与 asset_id（S01/P01）都不含 @
SEP = "@"
ASYNC_DIRNAME = ".img-async"
CALLBACK_PATH = "/api/image-callback"
POLL_PATH_PREFIX = "/api/image-task/"


# ── 共享密钥 ──────────────────────────────────────────
def get_key():
    """取回调签名密钥；文件不存在则创建 32 字节随机 hex（0600）。

    读文件失败（权限/损坏）时返回进程内随机串——此时签名对不上会让回调 401，
    但绝不会退化成「无鉴权放行」，也不会把主流程拖崩。
    """
    env = (os.environ.get(KEY_ENV) or "").strip()
    if env:
        return env
    try:
        if KEY_FILE.exists():
            k = KEY_FILE.read_text(encoding="utf-8").strip()
            if k:
                return k
        JOBS_DIR.mkdir(parents=True, exist_ok=True)
        k = secrets.token_hex(32)
        # 先写临时文件再 os.replace：并发首次创建时不会读到半截内容
        fd, tmp = tempfile.mkstemp(prefix=".img-cb-key-", dir=str(JOBS_DIR))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(k)
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, KEY_FILE)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return k
    except Exception:
        return secrets.token_hex(32)


def make_token(key, task_id):
    """回调鉴权 token = HMAC-SHA256(key, task_id) 的 hex。"""
    return hmac.new(str(key).encode("utf-8"), str(task_id).encode("utf-8"),
                    hashlib.sha256).hexdigest()


def verify_token(key, token, task_id):
    """常数时间比较，防时序侧信道；空 token 直接判失败。"""
    got = str(token or "").strip()
    if not got:
        return False
    return hmac.compare_digest(got, make_token(key, task_id))


# ── task_id ──────────────────────────────────────────
def task_id_for(run_id, asset_id):
    return "%s%s%s" % (run_id, SEP, asset_id)


def split_task_id(task_id):
    """拆回 (run_id, asset_id)；格式不对返回 (None, None)。

    run_id 里含 `-`，所以从右往左切（asset_id 不含 `@`）。
    同时拒绝路径穿越字符，回调写盘前必须过这一关。
    """
    s = str(task_id or "").strip()
    if SEP not in s:
        return None, None
    run_id, asset_id = s.rsplit(SEP, 1)
    run_id, asset_id = run_id.strip(), asset_id.strip()
    if not run_id or not asset_id:
        return None, None
    for part in (run_id, asset_id):
        if part in (".", "..") or "/" in part or "\\" in part or ":" in part:
            return None, None
    return run_id, asset_id


def run_dir_for(run_id):
    """run_id → output/<run_id>，并确保逃不出 output/。"""
    rid = str(run_id or "").strip()
    if not rid or rid in (".", "..") or "/" in rid or "\\" in rid:
        return None
    d = (OUTPUT_DIR / rid).resolve()
    try:
        d.relative_to(OUTPUT_DIR.resolve())
    except Exception:
        return None
    return d


# ── 异步记录 ──────────────────────────────────────────
def async_dir(run_dir):
    return Path(run_dir) / ASYNC_DIRNAME


def record_path(run_dir, task_id):
    safe = str(task_id).replace("/", "_").replace("\\", "_")
    return async_dir(run_dir) / ("%s.json" % safe)


def write_record(run_dir, rec):
    """原子写一条异步记录（目录不存在则建）。"""
    d = async_dir(run_dir)
    d.mkdir(parents=True, exist_ok=True)
    p = record_path(run_dir, rec.get("task_id", ""))
    fd, tmp = tempfile.mkstemp(prefix=".img-async-", dir=str(d))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(rec, f, ensure_ascii=False, indent=2)
        os.replace(tmp, p)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return p


def read_record(run_dir, task_id):
    p = record_path(run_dir, task_id)
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def list_records(run_dir):
    """列出本 run 的全部异步记录（跳过临时文件），按提交顺序返回。"""
    d = async_dir(run_dir)
    if not d.exists():
        return []
    out = []
    for p in sorted(d.glob("*.json")):
        if p.name.startswith("."):
            continue
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if isinstance(rec, dict) and rec.get("task_id"):
            rec["_path"] = str(p)
            out.append(rec)
    out.sort(key=lambda r: (r.get("submitted_at") or 0, str(r.get("task_id"))))
    return out


# ── 调用方共用：CLI 参数 + 收口等待 ────────────────────
def cli_args_for(run_dir, *, enabled=True):
    """拼出三个出图脚本通用的异步 CLI 参数（③b provider_gen / ⑥ studio_tenview / ⑧ keyframes）。

    返回 (args, async_dir)。未启用或取不到 key 时返回 ([], None) —— 调用方拿到的就是
    「纯同步、payload 一字不改」的旧行为。SHUOHAO_IMG_ASYNC=0 可整机关闭。
    """
    if not enabled:
        return [], None
    try:
        if (os.environ.get("SHUOHAO_IMG_ASYNC") or "").strip() in ("0", "false", "False", "no"):
            return [], None
        k = get_key()
        rid = Path(run_dir).name
        if not (k and rid):
            return [], None
        port = (os.environ.get("SHUOHAO_WEBAPP_PORT") or "8765").strip() or "8765"
        host = (os.environ.get("SHUOHAO_WEBAPP_HOST") or "127.0.0.1").strip() or "127.0.0.1"
        adir = async_dir(run_dir)
        return ([
            "--callback-base", "http://%s:%s%s" % (host, port, CALLBACK_PATH),
            "--callback-key", k,
            "--run-id", rid,
            "--async-dir", str(adir),
        ], adir)
    except Exception:
        return [], None


def env_for(run_dir):
    """把异步配置写进子进程环境变量（⑥ 走 node 中转，只能靠 env 继承）。

    返回 {} 表示未启用/取不到 key —— 调用方 `env.update(...)` 即可，零副作用。
    子进程侧由 `provider_gen.configure_async()` 读这四个变量。
    """
    try:
        if (os.environ.get("SHUOHAO_IMG_ASYNC") or "").strip() in ("0", "false", "False", "no"):
            return {}
        k = get_key()
        rid = Path(run_dir).name
        if not (k and rid):
            return {}
        port = (os.environ.get("SHUOHAO_WEBAPP_PORT") or "8765").strip() or "8765"
        host = (os.environ.get("SHUOHAO_WEBAPP_HOST") or "127.0.0.1").strip() or "127.0.0.1"
        return {
            KEY_ENV: k,
            "SHUOHAO_IMG_CB_URL": "http://%s:%s%s" % (host, port, CALLBACK_PATH),
            "SHUOHAO_IMG_RUN_ID": rid,
            "SHUOHAO_IMG_ASYNC_DIR": str(async_dir(run_dir)),
        }
    except Exception:
        return {}


def _download_media(url, timeout=30):
    """按 URL 取媒体字节（网关 `/files/<name>` 或上游临时地址）。失败返回 None。"""
    try:
        import urllib.request
        req = urllib.request.Request(str(url), headers={"Accept": "*/*"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = r.read()
        return data or None
    except Exception:
        return None


def _decode_cb_image(payload):
    """从网关结果里取媒体字节（回调 body / GET 任务 / /v1/tasks 三种来源共用）。

    图片：`image_b64` / `images[].b64` / `saved[].local_path`。
    视频（P11 §5.1）：`{"video": {b64|local_path|file|local_url|url}}`，
    与 `GET /v1/videos/<id>` 的顶层 `local_path` / `local_url` 一并认。
    `/v1/tasks/<task_id>` 把终态包在 `result` 里，先拆一层。
    """
    import base64 as _b64
    if not isinstance(payload, dict):
        return None
    # P11 §6：/v1/tasks/<task_id> 的形状是 {task_id, push:{...}, result:{...}}
    if isinstance(payload.get("result"), dict):
        payload = payload["result"]
    b = payload.get("image_b64")
    if not b:
        imgs = payload.get("images")
        if isinstance(imgs, list) and imgs and isinstance(imgs[0], dict):
            b = imgs[0].get("b64")
    if b:
        raw = str(b).strip()
        if raw.startswith("data:") and "," in raw:
            raw = raw.split(",", 1)[1]
        try:
            return _b64.b64decode(raw)
        except Exception:
            return None
    # 视频：回调里的 video 段优先，其次顶层（/v1/videos/<id> 的任务对象）
    vid = payload.get("video") if isinstance(payload.get("video"), dict) else {}
    vb = vid.get("b64")
    if vb:
        try:
            return _b64.b64decode(str(vb).strip())
        except Exception:
            pass
    paths = [vid.get("local_path"), vid.get("file"), payload.get("local_path")]
    for lst, key in ((payload.get("saved") or [], "local_path"),
                     (payload.get("images") or [], "local_path")):
        for it in lst:
            if isinstance(it, dict) and it.get(key):
                paths.append(it[key])
    for c in paths:
        try:
            p = Path(str(c))
            if p.is_file() and p.stat().st_size > 0:
                return p.read_bytes()
        except Exception:
            continue
    # 同机不同盘 / 网关清理了 local_path 时的正路：P11 回调给 local_url
    # （http://127.0.0.1:8799/files/<name>）。`url` 是上游临时地址、会过期，放最后。
    urls = [vid.get("local_url"), payload.get("local_url"), vid.get("url")]
    for u in urls:
        if u and str(u).startswith("http"):
            data = _download_media(u, timeout=float(os.environ.get("SHUOHAO_IMG_POLL_TIMEOUT") or 20))
            if data:
                return data
    return None


def _write_atomic(dest, data):
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".img-", dir=str(dest.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, dest)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _fetch_json(url, timeout=None):
    try:
        import urllib.request
        timeout = float(timeout or os.environ.get("SHUOHAO_IMG_POLL_TIMEOUT") or 20)
        req = urllib.request.Request(url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except Exception:
        return None


def _poll_candidates(rec):
    """兜底查询的候选 URL（按优先级）。

    1. `poll_url` —— 原生任务视图 `GET /v1/videos/<网关内部 id>`，顶层就有
       `status` / `local_path` 等字段，形态最稳。
    2. `task_url` —— P11 的 `GET /v1/tasks/<我方 task_id>`，按**我方 id** 索引，
       还带 `push.state`。价值在于：网关重启会把内存里的 `vt_xxx` 弄丢（原生视图
       直接 404），但回调记录落盘 24h，这个视图仍能取到终态（P11 §6 / §7「404 用
       /v1/tasks/{task_id} 兜底，别直接判失败」）。
    """
    base = str(rec.get("gw_base") or "").strip()
    out = []
    for key in ("poll_url", "task_url"):
        v = str(rec.get(key) or "").strip()
        if not v:
            continue
        u = v if v.startswith("http") else (base.rstrip("/") + v)
        if u.startswith("http") and u not in out:
            out.append(u)
    return out


def poll_gateway_once(rec, run_dir):
    """拿记录里的 poll_url / task_url 向网关拉一次结果（回调丢失/我方重启时的兜底）。

    两个视图都在 TTL 24h 内有效；拉到终态就地落盘并翻 done/failed。
    返回新记录（或 None 表示没变化）。
    """
    payload = None
    for url in _poll_candidates(rec):
        got = _fetch_json(url)
        if not isinstance(got, dict):
            continue
        # P11 §6：/v1/tasks/<task_id> 把终态包在 result 里
        if isinstance(got.get("result"), dict):
            got = got["result"]
        if str(got.get("status") or "").strip():
            payload = got
            break
    if not isinstance(payload, dict):
        return None
    st = str(payload.get("status") or "").lower()
    rec = dict(rec)
    if st in ("succeeded", "success", "done", "completed"):
        data = _decode_cb_image(payload)
        if data:
            dest = str(rec.get("dest") or "").strip()
            if not dest:
                dest = str(Path(run_dir) / "scene-props" / ("%s.png" % rec.get("asset_id")))
            try:
                _write_atomic(Path(dest), data)
            except Exception as e:
                rec.update({"status": "failed", "finished_at": time.time(),
                            "error": ("兜底拉取落盘失败：%s" % e)[:400]})
                write_record(run_dir, rec)
                return rec
            rec.update({"status": "done", "finished_at": time.time(),
                        "bytes": len(data), "path": dest, "note": "poll-fallback"})
            write_record(run_dir, rec)
            return rec
        return None
    if st in ("failed", "error", "cancelled"):
        rec.update({"status": "failed", "finished_at": time.time(),
                    "error": str(payload.get("error") or "网关任务失败")[:400],
                    "note": "poll-fallback"})
        write_record(run_dir, rec)
        return rec
    return None


def wait_pending(run_dir, budget_s, on_tick=None, should_stop=None,
                 poll_every=5, gw_poll_after=20, kinds=None, max_age_h=6.0, match=None):
    """阻塞到「本 run 指定类别的异步记录都是终态」或预算耗尽。

    kinds：只等这些 kind 的记录（③b 传「场景/道具」，⑧ 传「关键帧」，⑥ 传「十视图」）。
           不传 = 全等（兼容旧调用）。
    max_age_h：超过这个小时的 submitted 记录视为已放弃（网关重启会丢内存任务），
           直接标 failed，避免一条古老残留让每次等待都白等满预算。

    每 `poll_every` 秒扫一次记录；超过 `gw_poll_after` 秒还没回调的，用 poll_url
    向网关补拉（契约 §2.5 兜底）。`on_tick(done, total, left)` 供调用方刷进度；
    `should_stop()` 返回 True 时立刻返回（任务被取消）。

    返回 (done, left_asset_list)。
    """
    recs = list_records(run_dir)
    if not recs:
        return 0, []
    _kinds = set(kinds or [])
    now0 = time.time()
    pending = {}
    for r in recs:
        if r.get("status") in ("done", "failed"):
            continue
        if _kinds and str(r.get("kind") or "") not in _kinds:
            continue
        if match and not match(r):
            continue
        age_h = (now0 - float(r.get("submitted_at") or now0)) / 3600.0
        if max_age_h and age_h > max_age_h:
            r = dict(r)
            r.update({"status": "failed", "finished_at": now0,
                      "error": "超过 %.1fh 未回调，已放弃（网关重启会丢内存任务，可重跑本步）" % age_h,
                      "note": "abandoned"})
            try:
                write_record(run_dir, r)
            except Exception:
                pass
            continue
        pending[r["task_id"]] = r
    total = len(pending)
    if not pending:
        return 0, []
    done = 0
    t0 = time.time()
    deadline = t0 + max(0, int(budget_s or 0))
    while pending:
        if should_stop and should_stop():
            break
        now = time.time()
        for tid in list(pending.keys()):
            rec = read_record(run_dir, tid) or pending[tid]
            st = rec.get("status")
            dest = str(rec.get("dest") or "").strip()
            if st in ("done", "failed"):
                pending.pop(tid, None)
                if st == "done":
                    done += 1
                continue
            if dest and Path(dest).exists():
                pending.pop(tid, None)
                done += 1
                continue
            # 长时间没回调 → 向网关补拉一次
            if now - t0 >= gw_poll_after and (int(now - t0) % max(gw_poll_after, 1) < poll_every):
                nr = poll_gateway_once(rec, run_dir)
                if nr and nr.get("status") in ("done", "failed"):
                    pending.pop(tid, None)
                    if nr.get("status") == "done":
                        done += 1
        if on_tick:
            try:
                on_tick(done, total, [str(pending[t].get("asset_id") or t) for t in pending])
            except Exception:
                pass
        if not pending or time.time() >= deadline:
            break
        time.sleep(max(1, int(poll_every)))
    return done, [str(pending[t].get("asset_id") or t) for t in pending]
