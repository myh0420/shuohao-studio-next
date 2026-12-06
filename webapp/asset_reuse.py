# -*- coding: utf-8 -*-
"""跨 run 资产复用（P3-4.1）：copy-on-write，不共享可变库。

设计边界（与审计 4.1 一致）：
  * 只从 ``output/`` 下的已完成 run 复制，绝不读任意系统路径；
  * 复制 ``characters/cast.json``、``cast/``、``art/``、``scene-props/``；
  * 附带复制 ``frames/scenes/``（④c 的派生只读视图，避免 ④ 跳过后报告缺场景图）；
  * 目标 run 拥有独立文件（``copy2``，不是硬链接/软链接）；
  * 已存在的目标文件不覆盖，保证断点/手工修改不被静默冲掉；
  * 写 ``cast.lock.json`` / ``art.lock.json``，让 ②/④ 在普通全量/续跑时跳过，
    只允许显式 stage_plan 重跑对应阶段（或用户删锁）才重新生成；
  * 写 ``reuse.json`` 作为导入回执；已有回执时重复调用直接跳过。

除 ``frames/scenes/`` 这个派生只读视图外，不复制 ``frames/`` 其它内容（成片/关键帧）、
``script/``、``storyboard/``：这些属于上一 run 的“下游产物”，新 run 应按自己的
outline/script 重新生成；只复用可复用的角色/场景/道具资产。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
OUTPUT_ROOT = PROJECT_ROOT / "output"

REUSE_SCHEMA = "shuohao.asset-reuse/v1"
CAST_LOCK_SCHEMA = "shuohao.cast.lock/v1"
ART_LOCK_SCHEMA = "shuohao.art.lock/v1"

# 只复制这些“资产”；characters/cast.json 是 cast/ 的元数据入口，单独复制。
ASSET_DIRS = ("cast", "art", "scene-props")
# ④c 会把 scene-props 再归位到 frames/scenes 供报告/关键帧引用；它是派生只读视图，
# 不是新的可变资产库，随来源一起复制可避免“④ 跳过 → report.html 场景图全空”。
DERIVED_DIRS = ("frames/scenes",)
CAST_JSON_REL = Path("characters") / "cast.json"
CAST_LOCK = "cast.lock.json"
ART_LOCK = "art.lock.json"
REUSE_MARKER = "reuse.json"

# 这些是源 run 可复用的最低证据；至少要有一个，避免把空目录/随便一个目录当来源。
_SOURCE_EVIDENCE = (
    CAST_JSON_REL,
    Path("cast"),
    Path("art") / "art.json",
    Path("scene-props"),
)


class AssetReuseError(RuntimeError):
    """来源不合法/复制失败；由调用方转成 400 或任务错误。"""


def _resolve(raw):
    p = Path(str(raw or "")).expanduser()
    if not p.is_absolute():
        p = PROJECT_ROOT / p
    try:
        return p.resolve()
    except OSError as e:
        raise AssetReuseError("复用来源无法解析: %s" % e)


def validate_reuse_source(raw, target=None):
    """校验并返回源 run 的绝对路径；不合法直接抛 AssetReuseError。"""
    if not str(raw or "").strip():
        raise AssetReuseError("reuse_from 为空")
    src = _resolve(raw)
    try:
        src.relative_to(OUTPUT_ROOT.resolve())
    except ValueError:
        raise AssetReuseError("复用来源必须在项目的 output/ 目录下: %s" % src)
    if not src.is_dir():
        raise AssetReuseError("复用来源目录不存在: %s" % src)
    if target is not None:
        try:
            if src == Path(target).resolve():
                raise AssetReuseError("复用来源不能是当前新 run 自己")
        except OSError:
            pass
    if not any((src / rel).exists() for rel in _SOURCE_EVIDENCE):
        raise AssetReuseError(
            "复用来源没有可复用资产（需要 characters/cast.json、cast/、art/art.json "
            "或 scene-props/ 至少一项）: %s" % src)
    return src


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _rel(path):
    try:
        return str(Path(path).resolve().relative_to(PROJECT_ROOT))
    except ValueError:
        return str(Path(path).resolve())


def _write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _copy_file(src, dst, counts):
    src, dst = Path(src), Path(dst)
    if dst.exists():
        counts["skipped"] += 1
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    counts["files"] += 1
    try:
        counts["bytes"] += dst.stat().st_size
    except OSError:
        pass
    return True


def _copy_tree(src, dst, counts):
    src, dst = Path(src), Path(dst)
    if not src.is_dir():
        return
    # followlinks=False + 跳过 symlink：不允许通过软链接把 output 外的文件带进来。
    for root, dirs, files in os.walk(src, followlinks=False):
        root_path = Path(root)
        dirs[:] = [d for d in dirs if not (root_path / d).is_symlink()]
        for name in files:
            s = root_path / name
            if s.is_symlink() or not s.is_file():
                continue
            _copy_file(s, dst / s.relative_to(src), counts)


def _lock_payload(schema, src, digest, policy):
    return {
        "schema": schema,
        "source_run": _rel(src),
        "imported_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "sha256": digest,
        "policy": policy,
        "how_to_unlock": "删除本文件，或在 stage_plan 里显式点名对应阶段后重跑",
    }


def import_assets(target_run, cfg=None):
    """把 cfg['reuse_from'] 的资产复制到 target_run。

    返回 None（未请求复用）或导入回执 dict；已有 reuse.json 时返回
    ``{"already": True, ...}``，不重复复制。
    """
    cfg = cfg or {}
    raw = str(cfg.get("reuse_from") or "").strip()
    if not raw:
        return None
    target = Path(target_run).resolve()
    target.mkdir(parents=True, exist_ok=True)

    # 先看回执：来源 run 可能已被 gc/手工删除，但本 run 的副本仍然有效；
    # 续跑重启不能因为“来源没了”而失败。
    marker = target / REUSE_MARKER
    if marker.exists():
        try:
            old = json.loads(marker.read_text(encoding="utf-8"))
        except Exception:
            old = {}
        old.setdefault("already", True)
        return old

    src = validate_reuse_source(raw, target)

    counts = {"files": 0, "skipped": 0, "bytes": 0}
    copied_dirs = []
    for name in ASSET_DIRS:
        s = src / name
        if s.is_dir():
            _copy_tree(s, target / name, counts)
            copied_dirs.append(name)
    for name in DERIVED_DIRS:
        s = src / name
        if s.is_dir():
            _copy_tree(s, target / name, counts)
            copied_dirs.append(name)

    cast_json = src / CAST_JSON_REL
    if cast_json.is_file() and not cast_json.is_symlink():
        _copy_file(cast_json, target / CAST_JSON_REL, counts)

    # 锁只在目标真的拿到对应元数据时写；否则 ②/④ 应正常生成，不能被假锁拦住。
    locks = []
    target_cast = target / CAST_JSON_REL
    if target_cast.is_file():
        _write_json(target / CAST_LOCK, _lock_payload(
            CAST_LOCK_SCHEMA, src, _sha256(target_cast),
            "②角色普通全量/续跑跳过 seed；显式 stage_plan 点名 characters 时重跑"))
        locks.append(CAST_LOCK)
    target_art = target / "art" / "art.json"
    if target_art.is_file():
        _write_json(target / ART_LOCK, _lock_payload(
            ART_LOCK_SCHEMA, src, _sha256(target_art),
            "④美术普通全量/续跑跳过 seed；显式 stage_plan 点名 art 时重跑"))
        locks.append(ART_LOCK)

    report = {
        "schema": REUSE_SCHEMA,
        "source_run": _rel(src),
        "imported_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "dirs": copied_dirs,
        "locks": locks,
        "files": counts["files"],
        "skipped_existing": counts["skipped"],
        "bytes": counts["bytes"],
        "copy_on_write": True,
    }
    _write_json(marker, report)
    return report