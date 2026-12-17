# -*- coding: utf-8 -*-
"""风格锁：题材 / 画风 / 画幅变了，旧资产就不再代表当前设定。

背景（2026-12-17）：定妆图（④b 十视图）、关键帧（⑧）、视频（⑨）都是按当时的
`genre + look + aspectRatio` 出的。改配置重跑时，这些文件还在原地，⑧ 的脚本按
「帧内容没变就 skip」直接复用 → 新集是都市画风，老集还是仙侠金光，成片像两套剧。

这里只做三件事，全部纯函数、可脱离流水线单测：
  ① 算风格指纹（12 位 sha1），落 `storyboard/style-lock.json`；
  ② 变了就写 `storyboard/style-stale.json` 记下「从什么变成什么、有多少旧资产」；
  ③ 给出「⑧ 要不要 --force」的判断（只有 style_lock_enforce 打开才强制重出）。

不在这里删任何资产：风格变了也可能只是试一版（用户改回去就白烧钱）。
"""
import hashlib
import json
import time
from pathlib import Path

LOCK_FILE = "style-lock.json"
STALE_FILE = "style-stale.json"


def _norm(v):
    return str(v or "").strip()


def signature(genre, look, aspect_ratio):
    """题材 + 画风 + 画幅 → 12 位指纹。只这三项（会直接改变画面长什么样）。"""
    raw = "|".join((_norm(genre), _norm(look), _norm(aspect_ratio)))
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def _read(storyboard_dir, name):
    try:
        data = json.loads((Path(storyboard_dir) / name).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _write(storyboard_dir, name, data):
    d = Path(storyboard_dir)
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def load(storyboard_dir):
    return _read(storyboard_dir, LOCK_FILE)


def check(storyboard_dir, sig, genre=None, look=None, aspect_ratio=None):
    """返回 {state: new|same|changed, prev: dict|None, now: dict}。

    new  = 还没有锁文件（首次跑 / 旧 run）：直接上锁，不报警。
    same = 指纹一致。
    changed = 指纹变了：调用方负责告警（本函数不写盘，写盘交给 record）。
    """
    now = {"sig": sig, "genre": _norm(genre), "look": _norm(look),
           "aspectRatio": _norm(aspect_ratio)}
    prev = load(storyboard_dir)
    if not prev or not prev.get("sig"):
        return {"state": "new", "prev": None, "now": now}
    if str(prev.get("sig")) == sig:
        return {"state": "same", "prev": prev, "now": now}
    return {"state": "changed", "prev": prev, "now": now}


def record(storyboard_dir, res):
    """按 check() 结果落锁；changed 时同时写 style-stale.json。返回 stale 记录或 None。"""
    now = dict(res["now"])
    now["locked_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    _write(storyboard_dir, LOCK_FILE, now)
    if res["state"] != "changed":
        return None
    stale = {
        "detected_at": now["locked_at"],
        "from": {k: (res["prev"] or {}).get(k) for k in ("genre", "look", "aspectRatio")},
        "to": {k: now.get(k) for k in ("genre", "look", "aspectRatio")},
        "handled_at": "",
    }
    _write(storyboard_dir, STALE_FILE, stale)
    return stale


def load_stale(storyboard_dir):
    return _read(storyboard_dir, STALE_FILE)


def mark_handled(storyboard_dir):
    """⑧ 强制重出成功后调用：同一轮不再重复 --force。"""
    stale = load_stale(storyboard_dir)
    if not stale or stale.get("handled_at"):
        return
    stale["handled_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    _write(storyboard_dir, STALE_FILE, stale)


def should_force(storyboard_dir, cfg):
    """⑧ 是否给 agnes_keyframes.py 加 --force。

    三个条件同时成立才强制：存在未处理的风格失效记录、配置 style_lock_enforce 打开、
    画风确实和锁不一致（handled 之后不重复烧钱）。
    """
    if str((cfg or {}).get("style_lock_enforce", "")).strip().lower() not in ("1", "true", "on", "yes"):
        return False
    stale = load_stale(storyboard_dir)
    return bool(stale) and not stale.get("handled_at")


def affected_assets(run_root):
    """粗略清点会被旧风格拖累的资产：关键帧 / 单段视频 / 定妆图。

    只数文件，不读图片内容；数值用于告警文案，不参与任何门禁。
    """
    root = Path(run_root)
    frames = root / "frames"
    keyframes = 0
    for mp in frames.glob("E*/manifest.json"):
        try:
            data = json.loads(mp.read_text(encoding="utf-8"))
            keyframes += len(data) if isinstance(data, dict) else 0
        except Exception:
            continue
    videos = len(list(frames.glob("*.mp4"))) + len(list(frames.glob("E*/*.mp4")))
    cast = len(list((root / "cast").glob("*/default/front-full*.png")))
    return {"keyframes": keyframes, "videos": videos, "cast": cast}


def describe(res, counts=None):
    """告警文案：从什么变成什么 + 旧资产数量 + 建议动作。"""
    prev = res.get("prev") or {}
    now = res.get("now") or {}
    fmt = lambda d: "%s/%s/%s" % (d.get("genre") or "-", d.get("look") or "-",
                                  d.get("aspectRatio") or "-")
    msg = "画风设定已变：%s → %s" % (fmt(prev), fmt(now))
    if counts:
        msg += "；旧资产仍在：关键帧 %d 张 / 视频 %d 段 / 定妆图 %d 张" % (
            counts.get("keyframes", 0), counts.get("videos", 0), counts.get("cast", 0))
    msg += "。建议重跑 ④b 定妆 / ⑧ 关键帧 / ⑨ 视频（开 style_lock_enforce 时 ⑧ 会自动强制重出）"
    return msg
