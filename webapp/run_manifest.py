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
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
MANIFEST_NAME = "run.json"

# 同一进程里多跑几个 run 时不重复 walk skills / 起 git 子进程；
# 代码或 skill 改动后重启服务即可刷新。
_CACHE = {}


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _atomic_write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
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
    ffmpeg = shutil.which("ffmpeg")
    v["ffmpeg"] = _cmd_first_line([ffmpeg, "-version"]) if ffmpeg else ""
    node = shutil.which("node")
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
    data = {
        "schema": 1,
        "created_at": _now(),
        "job_id": str(job_id or ""),
        "run_dir": str(Path(output_path).resolve()),
        "git": _git_info(),
        "versions": _versions(),
        "profiles": _profiles(),
        "stage_plan": list(stage_plan or (cfg or {}).get("stage_plan") or []),
        "seed": (cfg or {}).get("seed"),
        "config": _redact(cfg or {}),
        "artifacts": _artifacts(output_path),
        "skills": _skill_hashes(),
        "usage": None,
        "usage_by_step": {},
    }
    try:
        _atomic_write_json(path, data)
        return path
    except Exception:
        return None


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