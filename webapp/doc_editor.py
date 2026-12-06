#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""大纲/剧本编辑器后端（P3-4.2）。

边界（与项目初衷一致）：
  - script.json / outline.json 仍是唯一事实源，本模块只读写它们，不另建数据库；
  - 保存前默认跑该 skill 自带的确定性校验；没过不写，用户显式 force 才写；
  - 写前把旧稿原样复制到同目录 backups/，原子替换，失败不动原文件；
  - 保存后只打「下游过期」标记（save-impact.json + run-warnings.json），绝不自动重跑；
  - 不引框架、不加常驻进程；校验用现有 Node CLI 子进程，和流水线一致。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

from app_state import NODE, SKILLS_DIR
from artifact_checks import collect_staleness
from run_warnings import append_warning
from runlock import _safe_unlink, atomic_write_text

# kind -> 配置（相对 run 目录的路径、中文名、校验脚本、编辑告警名、下游提示）
DOC_SPECS = {
    "script": {
        "rel": "script/script.json",
        "label": "剧本",
        "cli": "novel-script/scripts/novel-script.mjs",
        "warning": "剧本已手动修改",
        "downstream": "分镜/关键帧/视频可能过期，需按需重跑 ⑦/⑧/⑨（未自动重跑）",
    },
    "outline": {
        "rel": "outline/outline.json",
        "label": "大纲",
        "cli": "novel-outline/scripts/novel-outline.mjs",
        "warning": "大纲已手动修改",
        "downstream": "角色/圣经卡/美术/剧本/分镜/生成/拼接可能过期，需按需重跑 ②~⑫（未自动重跑）",
    },
}


class DocError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class DocValidationError(DocError):
    def __init__(self, message, detail=""):
        super().__init__(message, 422)
        self.detail = detail


def spec(kind):
    s = DOC_SPECS.get(str(kind or ""))
    if not s:
        raise DocError("kind 只能是 script / outline", 400)
    return s


def doc_path(base, kind):
    s = spec(kind)
    return Path(base) / s["rel"]


def _shape_check(kind, obj):
    if not isinstance(obj, dict):
        raise DocValidationError("顶层必须是 JSON 对象")
    eps = obj.get("episodes")
    if not isinstance(eps, list):
        raise DocValidationError("缺少 episodes 数组")
    if kind == "script":
        for i, ep in enumerate(eps):
            if not isinstance(ep, dict):
                raise DocValidationError("episodes[%d] 不是对象" % i)
            if "ep" not in ep:
                raise DocValidationError("episodes[%d] 缺少 ep" % i)
            scenes = ep.get("scenes")
            if scenes is not None and not isinstance(scenes, list):
                raise DocValidationError("episodes[%d].scenes 必须是数组" % i)
    else:
        for key in ("characters", "scenes", "beats"):
            val = obj.get(key)
            if val is not None and not isinstance(val, list):
                raise DocValidationError("%s 必须是数组" % key)


def parse_content(kind, content):
    if not isinstance(content, str):
        raise DocError("content 必须是字符串", 400)
    if len(content.encode("utf-8")) > 8 * 1024 * 1024:
        raise DocError("内容超过 8MB", 413)
    try:
        obj = json.loads(content.lstrip("\ufeff"))
    except Exception as e:
        raise DocValidationError("JSON 解析失败：%s" % str(e)[:200])
    _shape_check(kind, obj)
    return obj


def _validate_cli(base, kind, content):
    """把待保存内容写到同目录临时文件，用 skill 自带 CLI 校验。

    返回 (ok, detail)。临时文件用 _safe_unlink 清理；清理失败不影响结果。
    """
    s = spec(kind)
    target = doc_path(base, kind)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".validate-", suffix=".json", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content.lstrip("\ufeff"))
        cmd = [NODE, str(SKILLS_DIR / s["cli"]), "validate", tmp]
        if kind == "script":
            outline = Path(base) / "outline" / "outline.json"
            art = Path(base) / "art" / "art.json"
            if outline.is_file():
                cmd += ["--outline", str(outline)]
            if art.is_file():
                cmd += ["--art", str(art)]
        env = os.environ.copy()
        env["SHUOHAO_SKILLS_DIR"] = str(SKILLS_DIR)
        r = subprocess.run(cmd, cwd=str(base), env=env, capture_output=True,
                           text=True, timeout=180)
        out = ((r.stdout or "") + "\n" + (r.stderr or "")).strip()
        return r.returncode == 0, out[-4000:]
    except subprocess.TimeoutExpired:
        return False, "校验超时（180s）"
    except FileNotFoundError:
        return False, "找不到 Node 或校验脚本：%s" % s["cli"]
    except Exception as e:
        return False, "校验失败：%s" % str(e)[:300]
    finally:
        _safe_unlink(tmp)


def read_doc(base, kind):
    s = spec(kind)
    p = doc_path(base, kind)
    if not p.is_file():
        raise DocError("%s 不存在" % s["rel"], 404)
    try:
        content = p.read_text(encoding="utf-8-sig")
    except Exception as e:
        raise DocError("读取失败：%s" % str(e)[:200], 500)
    backups = []
    bdir = p.parent / "backups"
    if bdir.is_dir():
        backups = [x.name for x in sorted(bdir.glob("*.json"), key=lambda x: x.stat().st_mtime,
                                          reverse=True)[:5]]
    return {
        "ok": True,
        "kind": kind,
        "label": s["label"],
        "path": s["rel"],
        "mtime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(p.stat().st_mtime)),
        "content": content,
        "backups": backups,
        "note": "保存只写回文件并打过期标记，不自动重跑。",
    }


def save_doc(base, kind, content, force=False):
    s = spec(kind)
    base = Path(base)
    target = doc_path(base, kind)
    if not target.is_file():
        raise DocError("%s 不存在，无法保存" % s["rel"], 404)
    obj = parse_content(kind, content)
    if not force:
        ok, detail = _validate_cli(base, kind, content)
        if not ok:
            raise DocValidationError("质量门未通过，未写入", detail)
    # 备份旧稿：必须在写之前完成；备份失败就不写，避免「改了却没有退路」。
    bdir = target.parent / "backups"
    bdir.mkdir(parents=True, exist_ok=True)
    bname = "%s-%s-%s.json" % (kind, time.strftime("%Y%m%d-%H%M%S"), uuid.uuid4().hex[:6])
    bpath = bdir / bname
    try:
        shutil.copy2(str(target), str(bpath))
    except Exception as e:
        raise DocError("备份旧稿失败，未写入：%s" % str(e)[:200], 500)
    text = json.dumps(obj, ensure_ascii=False, indent=2) + "\n"
    try:
        atomic_write_text(target, text)
    except Exception as e:
        raise DocError("写回失败，原文件未改动：%s" % str(e)[:200], 500)

    stale = collect_staleness(base)
    stale.insert(0, {"kind": kind, "detail": s["downstream"]})
    impact = {
        "kind": kind,
        "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "backup": str(bpath.relative_to(base)).replace("\\", "/"),
        "stale": stale,
        "note": "只打过期标记，未自动重跑。",
    }
    try:
        atomic_write_text(target.parent / "save-impact.json",
                          json.dumps(impact, ensure_ascii=False, indent=2) + "\n")
    except Exception:
        pass
    # 报告顶部立即看到：不靠下一次流水线 _notify。
    append_warning(base, s["warning"], "；".join(x.get("detail", "") for x in stale[:3])[:300])
    return {
        "ok": True,
        "kind": kind,
        "msg": "%s已保存；旧稿已备份，下游只打过期标记（未自动重跑）" % s["label"],
        "backup": impact["backup"],
        "stale": stale,
        "path": s["rel"],
    }