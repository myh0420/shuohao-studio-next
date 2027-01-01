#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""run.json：给每个 run 留一张可复现的“身份证”。

只做三件事：
  1) 开跑时快照环境 / git / profile / 脱敏 config / 上游文件 hash；
  2) 收尾时把 usage 总量与分步 usage 写回同一份 run.json；
  3) 不参与流水线判断，不改变任何产物，不引第三方依赖。

它不是资产库，也不进 jobs.db；run 目录被复制/归档时，这张身份证跟着走。
"""
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
MANIFEST_NAME = "run.json"
ENV_CACHE_NAME = "manifest_env.json"


def _which_cached(name):
    """P168：可执行文件路径走 media.base 的进程级缓存（拿不到就退回原生 which）。

    `shutil.which` 在 Windows 上要把 PATH 每个目录 × 每个 PATHEXT 都 exists 一遍
    （本机 7756 次、单次 1.1–1.3 秒，项目还在机械盘上）；而 ffmpeg / node 的路径
    整个进程只需要一份答案，付第二次是纯浪费。
    """
    try:
        from media.base import which_cached as _w
        return _w(name)
    except Exception:                 # noqa: BLE001
        return shutil.which(name)
# 进程外的环境快照（git/版本/skills）缓存多久算新。这份东西只影响"复现底账"，
# 不是流水线门禁，所以宁可用 15 分钟前的快照，也不让任务在开跑前等 39 秒。
ENV_TTL = 900

# 同一进程里多跑几个 run 时不重复 walk skills / 起 git 子进程；
# 代码或 skill 改动后重启服务即可刷新。
_CACHE = {}


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _atomic_write_json(path, data):
    """按 P57 契约发布：临时文件 → 校验 → os.replace。

    老实现是自己拼 `.tmp` 再 replace（没有长度校验、没有读回自检、临时名会被
    `*.json` 清单误收）。这张身份证恰恰是"续跑与验收唯一的底账"，
    写坏一次就等于把这次 run 的历史抹了，所以必须走契约。
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        import publish
        publish.atomic_write_json(path, data, indent=2)
        return
    except Exception:
        pass          # scripts/ 不在 sys.path 时退回老写法，不让身份证阻断流水线
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(path))


def _sha256_file(path):
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()
    except Exception:
        return ""


def _file_fingerprint(path):
    p = Path(path)
    try:
        st = p.stat()
        return {"sha256": _sha256_file(p), "size": st.st_size,
                "mtime_ns": st.st_mtime_ns}
    except Exception:
        return None


def _redact(value, key=""):
    """按 key 名脱敏；不猜内容，避免把普通配置误伤。"""
    low = str(key).lower()
    if any(x in low for x in ("api_key", "apikey", "token", "secret", "password",
                              "authorization", "cookie", "credential")):
        return "***"
    if isinstance(value, dict):
        return {str(k): _redact(v, str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact(v, key) for v in value]
    if isinstance(value, str) and ("@" in value and "://" in value):
        # 代理 URL 里的 user:pass@host 也要脱敏
        try:
            from urllib.parse import urlsplit, urlunsplit
            u = urlsplit(value)
            if u.username or u.password:
                netloc = "%s:%s" % ("***", "***") if u.password else "***"
                return urlunsplit((u.scheme, netloc + ("@" + (u.hostname or "") if u.hostname else ""),
                                   u.path, u.query, u.fragment))
        except Exception:
            pass
    return value


def _cmd_first_line(args, timeout=5):
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                           cwd=str(PROJECT_ROOT))
        out = (r.stdout or r.stderr or "").strip().splitlines()
        return out[0][:300] if out else ""
    except Exception:
        return ""


def _versions():
    if "versions" in _CACHE:
        return _CACHE["versions"]
    v = {
        "python": sys.version.split()[0],
        "platform": platform.platform(),
    }
    try:
        import PIL
        v["pillow"] = getattr(PIL, "__version__", "")
    except Exception:
        v["pillow"] = ""
    # P169：这两处原来也是裸 `shutil.which`（各 0.9 秒级，机械盘上更慢）。
    # 走同一个缓存，`_versions()` 本来有 `_CACHE` 兜着只跑一次，但接进主线之后
    # 才能和 `_versions_quick()` 共用同一次 which 结果。
    ffmpeg = _which_cached("ffmpeg")
    v["ffmpeg"] = _cmd_first_line([ffmpeg, "-version"]) if ffmpeg else ""
    node = _which_cached("node")
    v["node"] = _cmd_first_line([node, "--version"]) if node else ""
    _CACHE["versions"] = v
    return v


def _git_info():
    if "git" in _CACHE:
        return _CACHE["git"]
    try:
        head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True,
                              text=True, timeout=5, cwd=str(PROJECT_ROOT))
        branch = subprocess.run(["git", "branch", "--show-current"], capture_output=True,
                                text=True, timeout=5, cwd=str(PROJECT_ROOT))
        status = subprocess.run(["git", "status", "--porcelain"], capture_output=True,
                                text=True, timeout=10, cwd=str(PROJECT_ROOT))
        result = {
            "commit": (head.stdout or "").strip(),
            "branch": (branch.stdout or "").strip(),
            "dirty": bool((status.stdout or "").strip()),
            "changed_files": len((status.stdout or "").strip().splitlines()),
        }
        _CACHE["git"] = result
        return result
    except Exception:
        result = {"commit": "", "branch": "", "dirty": None, "changed_files": 0}
        _CACHE["git"] = result
        return result


def _profiles():
    """只留 profile 名、能力和 model id，绝不留 key/api_base 里的凭据。"""
    try:
        from creds import load_models
        models = load_models() or {}
        defaults = models.get("defaults") or {}
        out = {}
        for name, p in (models.get("profiles") or {}).items():
            p = p or {}
            out[str(name)] = {
                "label": p.get("label", ""),
                "enabled": p.get("enabled", True),
                "image_model": (p.get("image") or {}).get("model_id", ""),
                "video_model": (p.get("video") or {}).get("model_id", ""),
                "llm_model": (p.get("llm") or {}).get("model_id", ""),
                "tts_engine": (p.get("tts") or {}).get("engine", ""),
            }
        result = {"defaults": _redact(defaults), "profiles": out}
        return result
    except Exception:
        result = {"defaults": {}, "profiles": {}}
        return result


def _skill_hashes():
    if "skills" in _CACHE:
        return _CACHE["skills"]
    root = PROJECT_ROOT / "skills"
    if not root.is_dir():
        _CACHE["skills"] = {}
        return {}
    exts = {".md", ".py", ".mjs", ".js", ".json", ".sh", ".txt", ".yaml", ".yml"}
    out = {}
    for d in sorted(root.iterdir()):
        if not d.is_dir() or d.name.startswith("."):
            continue
        h = hashlib.sha256()
        files = 0
        for base, dirs, names in os.walk(d):
            dirs[:] = [x for x in dirs if x not in ("node_modules", "__pycache__", ".git")]
            for n in sorted(names):
                p = Path(base) / n
                if p.suffix.lower() not in exts:
                    continue
                try:
                    rel = p.relative_to(d).as_posix()
                    h.update(rel.encode("utf-8", "replace"))
                    h.update(b"\0")
                    h.update(p.read_bytes())
                    h.update(b"\0")
                    files += 1
                except Exception:
                    pass
        if files:
            out[d.name] = {"sha256": h.hexdigest(), "files": files}
    _CACHE["skills"] = out
    return out


def _artifacts(output_path):
    names = [
        "input.txt",
        "outline/outline.json",
        "script/script.json",
        "storyboard/board.json",
    ]
    out = {}
    for rel in names:
        fp = _file_fingerprint(Path(output_path) / rel)
        if fp:
            out[rel] = fp
    return out


# ── 环境快照：快/慢两条路 + 进程外缓存 ─────────────────────────────────
# P42 实测：开跑前这一步（写 run.json）在 13.5GB 的仓库上要 39.2s，
# 其中绝大部分是 `git status --porcelain` 扫整棵树 + 第一次起 ffmpeg -version。
# 它只是一张"身份证"，不该挡在任务前面，所以：
#   1) 有新鲜缓存 → 直接用（完整，不跑子进程）；
#   2) 没缓存 → 先写"快照的便宜部分"，重的东西丢后台补，补完回填同一份 run.json；
#   3) 缺口在 run.json 里以 env_pending 明示，不假装已经拍全了。
def _cache_path():
    d = PROJECT_ROOT / "webapp" / ".cache"
    try:
        d.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    return d / ENV_CACHE_NAME


def _read_env_cache(ttl=ENV_TTL):
    try:
        d = json.loads(_cache_path().read_text(encoding="utf-8"))
        if isinstance(d, dict) and (time.time() - float(d.get("at_epoch") or 0)) <= ttl:
            return d
    except Exception:
        pass
    return None


def _write_env_cache(env, pending=None):
    try:
        p = _cache_path()
        tmp = p.with_name(p.name + ".tmp")
        data = dict(env or {})
        data["at"] = _now()
        data["at_epoch"] = time.time()
        # 缓存自己也要说清楚「这半张是缺的」，否则下一个任务会把空的 skills
        # 当成"已经拍全了"写进 run.json。
        if pending:
            data["env_pending"] = list(pending)
        else:
            data.pop("env_pending", None)
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(str(tmp), str(p))
        return True
    except Exception:
        return False


def _git_head():
    """只问提交号与分支：`rev-parse` 是常数时间，`status` 不是。"""
    out = {"commit": "", "branch": "", "dirty": None, "changed_files": 0}
    try:
        head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True,
                              text=True, timeout=5, cwd=str(PROJECT_ROOT))
        branch = subprocess.run(["git", "branch", "--show-current"], capture_output=True,
                                text=True, timeout=5, cwd=str(PROJECT_ROOT))
        out["commit"] = (head.stdout or "").strip()
        out["branch"] = (branch.stdout or "").strip()
    except Exception:
        pass
    return out


def _versions_quick():
    """不执行任何 exe：只记解释器与可执行文件的**位置**，版本号留给后台补。"""
    return {
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        # P168：这两次 which 原来各走一遍 PATH×PATHEXT（本机单次 1.1–1.3 秒）。
        # env_quick 是"每份清单都要写一份"的路径，付两遍太亏；转用 media.base 的缓存。
        "ffmpeg": _which_cached("ffmpeg") or "",
        "node": _which_cached("node") or "",
    }


def env_quick():
    return {"git": _git_head(), "versions": _versions_quick(),
            "profiles": _profiles(), "skills": {}}


def env_full():
    return {"git": _git_info(), "versions": _versions(),
            "profiles": _profiles(), "skills": _skill_hashes()}


ENV_PENDING = ["git.status", "versions.ffmpeg", "versions.node", "skills"]


def prime_env_cache(blocking=False):
    """把环境快照刷进进程外缓存。blocking=False 时先写便宜部分、重的丢后台。"""
    if _read_env_cache() and not blocking:
        return "cache-hit"

    def _heavy():
        env = env_full()
        _write_env_cache(env)

    if blocking:
        _heavy()
        return "full"
    _write_env_cache(env_quick(), pending=ENV_PENDING)   # 先让别的任务别再各算一遍
    threading.Thread(target=_heavy, name="manifest-env", daemon=True).start()
    return "quick+background"


def write_initial_manifest(output_path, cfg=None, job_id=None, stage_plan=None):
    """开跑时写一次；已存在则完全不碰（续跑/重跑沿用第一次的身份证）。"""
    path = Path(output_path) / MANIFEST_NAME
    if path.exists():
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(old, dict):
                return path
        except Exception:
            pass  # 坏文件：下面重写，不让身份证阻断流水线
    env = _read_env_cache()
    pending = []
    if env is None:
        # 冷启动第一条任务：先拍便宜的那半张（常数时间），重的交给后台
        env = env_quick()
        pending = list(ENV_PENDING)
    else:
        pending = list(env.get("env_pending") or [])
    data = {
        "schema": 1,
        "created_at": _now(),
        "job_id": str(job_id or ""),
        "run_dir": str(Path(output_path).resolve()),
        "git": env.get("git") or {},
        "versions": env.get("versions") or {},
        "profiles": env.get("profiles") or _profiles(),
        "stage_plan": list(stage_plan or (cfg or {}).get("stage_plan") or []),
        "seed": (cfg or {}).get("seed"),
        "config": _redact(cfg or {}),
        "artifacts": _artifacts(output_path),
        "skills": env.get("skills") or {},
        "usage": None,
        "usage_by_step": {},
    }
    if pending:
        data["env_pending"] = pending
        data["env_source"] = "quick"
    else:
        data["env_source"] = "cache"
    try:
        _atomic_write_json(path, data)
    except Exception:
        return None
    if pending:
        _fill_env_async(path)
    return path


def _fill_env_async(path):
    """后台补全 git status / 版本号 / skills hash，补完回填同一份 run.json。"""

    def _run():
        try:
            env = env_full()
            _write_env_cache(env)
            fresh = json.loads(Path(path).read_text(encoding="utf-8"))
            if not isinstance(fresh, dict):
                return
            # 只补自己缺的：这段时间里 update_artifacts/update_usage 可能已经写过。
            # "缺"以 env_pending 为准——便宜那半张里 git 是有键的（只有 commit/branch），
            # 不能因为它非空就当已经拍全。
            need = set(p.split(".")[0] for p in (fresh.get("env_pending") or []))
            for k in ("git", "versions", "profiles", "skills"):
                if k in need or not fresh.get(k):
                    fresh[k] = env.get(k) or {}
            fresh.pop("env_pending", None)
            fresh["env_source"] = "full"
            fresh["env_filled_at"] = _now()
            fresh["updated_at"] = _now()
            _atomic_write_json(Path(path), fresh)
        except Exception:
            pass  # 补不齐也不影响出片，run.json 里的 env_pending 已经如实说明

    threading.Thread(target=_run, name="manifest-fill", daemon=True).start()


def update_artifacts(output_path):
    """收尾刷新 input/outline/script/board 的 hash（新 run 开跑时这些文件还没生成）。"""
    path = Path(output_path) / MANIFEST_NAME
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        data["artifacts"] = _artifacts(output_path)
        data["updated_at"] = _now()
        _atomic_write_json(path, data)
        return path
    except Exception:
        return None


def update_usage(output_path, usage=None, usage_by_step=None):
    """收尾/分步更新 usage；run.json 不存在时静默返回。"""
    path = Path(output_path) / MANIFEST_NAME
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        if usage is not None:
            data["usage"] = usage
        if usage_by_step is not None:
            data["usage_by_step"] = usage_by_step
        data["updated_at"] = _now()
        _atomic_write_json(path, data)
        return path
    except Exception:
        return None


def read_manifest(output_path):
    try:
        return json.loads((Path(output_path) / MANIFEST_NAME).read_text(encoding="utf-8"))
    except Exception:
        return None


# ── P58：从"身份证"升级成"整批产物的台账" ───────────────────────────────
# 老 run.json 只回答"这一跑在哪台机器、什么配置、哪个 commit 上跑的"，
# 不回答验收时真正要问的那三个问题：
#   1) 这个目录里这些文件，哪些是**本次**产的、哪些是上一轮**沿用**的？
#   2) 这份产物是哪版代码产的？（git commit 在工作区脏的时候说明不了任何事）
#   3) 这份清单本身有没有被人动过？（改了字节却还举着"我合格"的牌子）
# 所以补三块：run（起止/是否续跑）、code（决定行为的文件逐个 sha256 + 一个总指纹）、
# products（逐文件 role=produced|reused + 大小 + 能哈希的就哈希）与它的自校验。

SCHEMA = 2

# "决定行为"的文件：改这里任何一个字节，同一条稿子产出的片子就可能不一样。
# 只收真正参与判定的，不把整个 webapp 收进来——那会让每次无关改动都"指纹变了"。
CODE_FILES = (
    "scripts/publish.py",
    "scripts/check_talk.py",
    "scripts/hud_overlay.py",
    "scripts/talk_render_html.py",
    "scripts/talk_frame_stats.py",
    "scripts/align_script.py",
    "scripts/talk_thumbs.py",
    "scenes/core.js",
    "webapp/lanes/context.py",
    "webapp/lanes/talk.py",
    "webapp/lanes/cut.py",
    "webapp/lanes/checks.py",
    "webapp/lanes/heartbeat.py",
    "webapp/run_manifest.py",
)

# 产物哈希上限：超过就只记大小与 mtime，并明说"没哈希"，不假装算过。
HASH_MAX_BYTES = 4 * 1024 * 1024
# 产物条目上限：目录被塞爆时宁可截断 + 明示，也不让收尾卡住。
PRODUCT_MAX = 3000
# "本次产的"判定容差：文件系统时间粒度 + 提交到真正开跑之间的几秒。
PRODUCED_SLACK_SEC = 2.0

_KIND_BY_SUFFIX = {
    ".mp4": "video", ".mov": "video", ".mkv": "video",
    ".wav": "audio", ".mp3": "audio", ".m4a": "audio",
    ".png": "image", ".jpg": "image", ".jpeg": "image", ".webp": "image",
    ".ass": "subtitle", ".srt": "subtitle", ".vtt": "subtitle",
    ".json": "json", ".jsonl": "data", ".txt": "text", ".md": "text",
    ".db": "db",
}

# 这些目录里的东西不算产物（缓存、字节码、以及 P57 的临时文件）。
_SKIP_DIRS = {".cache", "__pycache__", ".git", "node_modules", ".pytest_cache"}
_SKIP_SUFFIX = (".tmp-write", ".tmp")


def _kind_of(path):
    return _KIND_BY_SUFFIX.get(Path(path).suffix.lower(), "other")


def code_fingerprints():
    """决定行为的文件逐个 sha256；任何一个改动都会让总指纹变。"""
    files, h = {}, hashlib.sha256()
    for rel in CODE_FILES:
        p = PROJECT_ROOT / rel
        fp = _file_fingerprint(p)
        if not fp:
            continue
        files[rel] = fp
        h.update(rel.encode("utf-8", "replace"))
        h.update(b"\0")
        h.update((fp.get("sha256") or "").encode())
        h.update(b"\0")
    return {"digest": h.hexdigest()[:32] if files else "", "count": len(files),
            "files": files}


def _iter_products(output_path, started_epoch):
    """遍历产出目录，逐个文件写 role。顺序稳定（字典序），便于两份清单直接 diff。"""
    root = Path(output_path)
    items, skipped, truncated = [], 0, False
    for base, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS and not d.startswith("."))
        for n in sorted(names):
            if n.startswith(".") or n.endswith(_SKIP_SUFFIX):
                skipped += 1
                continue
            if n == MANIFEST_NAME:
                continue      # 台账自己不算产物：它写完就变，列进去必然"被改过"
            p = Path(base) / n
            try:
                st = p.stat()
            except OSError:
                continue
            if len(items) >= PRODUCT_MAX:
                truncated = True
                break
            rel = p.relative_to(root).as_posix()
            role = "produced" if st.st_mtime >= started_epoch - PRODUCED_SLACK_SEC else "reused"
            item = {"path": rel, "kind": _kind_of(n), "bytes": int(st.st_size),
                    "mtime_ns": int(st.st_mtime_ns), "role": role}
            if st.st_size <= HASH_MAX_BYTES:
                item["sha256"] = _sha256_file(p)
            else:
                item["sha256"] = None
                item["hash_skipped"] = "size>%dMB" % (HASH_MAX_BYTES // 1048576)
            items.append(item)
        if truncated:
            break
    return items, skipped, truncated


def _products_digest(lane, run_doc, code_digest, products):
    """自校验指纹：清单里任何一行被改（路径/角色/大小/哈希）都对不上。"""
    h = hashlib.sha256()
    h.update(str(lane).encode())
    h.update(json.dumps([run_doc.get("started_at"), run_doc.get("resumed")],
                        ensure_ascii=False).encode())
    h.update(str(code_digest).encode())
    for it in products:
        h.update(("%s|%s|%s|%s\n" % (it.get("path"), it.get("role"),
                                     it.get("bytes"), it.get("sha256"))).encode("utf-8", "replace"))
    return h.hexdigest()[:32]


def _summary(products, skipped, truncated):
    by_kind, produced, reused, nbytes = {}, 0, 0, 0
    for it in products:
        by_kind[it["kind"]] = by_kind.get(it["kind"], 0) + 1
        nbytes += int(it.get("bytes") or 0)
        if it["role"] == "produced":
            produced += 1
        else:
            reused += 1
    return {"n": len(products), "bytes": nbytes, "produced": produced, "reused": reused,
            "by_kind": by_kind, "skipped_hidden": skipped, "truncated": truncated}


def finish_run(output_path, lane="", started_epoch=None, job_id=None,
               resumed=None, duration_sec=None, extra=None):
    """收尾时把"这一跑产了什么"写进同一份 run.json。失败零副作用。

    幂等：重复调用只是重算一遍台账（第二次跑同一目录时，上一轮的产物会从
    produced 变成 reused——这正是我们想要的语义）。
    """
    path = Path(output_path) / MANIFEST_NAME
    try:
        data = read_manifest(output_path) or {}
        if not isinstance(data, dict):
            data = {}
    except Exception:
        data = {}
    started = float(started_epoch or 0) or float(data.get("started_epoch") or 0) or time.time()
    code = code_fingerprints()
    products, skipped, truncated = _iter_products(output_path, started)
    run_doc = {
        "started_at": data.get("started_at") or time.strftime("%Y-%m-%d %H:%M:%S",
                                                              time.localtime(started)),
        "started_epoch": round(started, 3),
        "finished_at": _now(),
        "duration_sec": round(float(duration_sec), 3) if duration_sec else None,
        "resumed": bool(data.get("resumed") if resumed is None else resumed),
        "job_id": str(job_id or data.get("job_id") or ""),
        "lane": str(lane or data.get("lane") or ""),
    }
    # 残留：P57 的临时文件与切段半成品。清单里明写"有几件没收干净"，
    # 比让人去 rglob 猜要诚实。
    litter = sorted(it["path"] for it in products if it["path"].endswith((".part",)))
    products = [it for it in products if not it["path"].endswith(".part")]
    digest = _products_digest(run_doc.get("lane"), run_doc, code.get("digest"), products)
    data.update({
        "schema": SCHEMA,
        "lane": run_doc["lane"],
        "run": run_doc,
        "code": code,
        "products": products,
        "products_summary": _summary(products, skipped, truncated),
        "litter": litter,
        "self_check": {"digest": digest, "ok": not litter,
                       "note": ("清单可复算：改任何一个产物的路径/角色/大小/哈希都对不上"
                                if not litter else
                                "产物目录里有 %d 个没收干净的 .part" % len(litter))},
        "updated_at": _now(),
    })
    if isinstance(extra, dict) and extra:
        data["extra"] = extra
    try:
        _atomic_write_json(path, data)
        return path
    except Exception:
        return None


def verify_manifest(output_path):
    """拿盘上的实际文件核对清单：谁少了、谁多了、谁被改过、指纹对不对。"""
    data = read_manifest(output_path)
    if not isinstance(data, dict):
        return {"ok": False, "why": "没有 run.json（或它不是合法 JSON）"}
    products = data.get("products") or []
    root = Path(output_path)
    listed = {it.get("path"): it for it in products if it.get("path")}
    missing, changed = [], []
    for rel, it in listed.items():
        p = root / rel
        try:
            st = p.stat()
        except OSError:
            missing.append(rel)
            continue
        if int(st.st_size) != int(it.get("bytes") or -1):
            changed.append({"path": rel, "why": "size", "now": st.st_size, "was": it.get("bytes")})
            continue
        want = it.get("sha256")
        if want and _sha256_file(p) != want:
            changed.append({"path": rel, "why": "sha256", "now": "", "was": want})
    on_disk = set()
    for base, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS and not d.startswith(".")]
        for n in names:
            if n.startswith(".") or n.endswith(_SKIP_SUFFIX) or n == MANIFEST_NAME:
                continue
            on_disk.add((Path(base) / n).relative_to(root).as_posix())
    extra = sorted(on_disk - set(listed))
    run_doc = data.get("run") or {}
    digest = _products_digest(run_doc.get("lane"), run_doc,
                              (data.get("code") or {}).get("digest"), products)
    digest_ok = digest == (data.get("self_check") or {}).get("digest")
    ok = digest_ok and not missing and not changed and not extra
    return {"ok": ok, "digest_match": digest_ok, "digest_now": digest,
            "digest_listed": (data.get("self_check") or {}).get("digest"),
            "n": len(products), "summary": data.get("products_summary") or {},
            "lane": data.get("lane") or run_doc.get("lane") or "",
            "code_digest": (data.get("code") or {}).get("digest"),
            "missing": missing[:50], "changed": changed[:50], "extra": extra[:50],
            "n_missing": len(missing), "n_changed": len(changed), "n_extra": len(extra),
            "litter": data.get("litter") or []}