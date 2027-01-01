# -*- coding: utf-8 -*-
"""P174：封面按需缩图。

口播列表 226 行里 113 行有封面，合计 **7.86 MB**——中位数才 33 KB，但那三张
`_tests/p86|p87` 的运行封面各 1.3 MB，列表把它们当 100 像素的小格子贴。
浏览器不会替我们省这笔：`<img src="原图">` 拉的就是原图。

这里做一件很朴素的事：第一次要某个宽度档时缩一次、落盘，之后直接发那份小的。
- 档位只在 `SIZES` 里，不接受任意数字（避免有人用 `?w=99999` 把磁盘塞满）；
- 缩出来的文件名带档位（`s0001_t320.webp`），与原图放在同一个目录，随原图一起被清理；
- 原图比缩图新（重渲过）就重建，不会发旧图；
- 先写 `.tmp` 再 `os.replace`，两个请求同时要同一张也不会读到半截文件；
- `SHUOHAO_NO_THUMB=1` 时直接说"没有"，前端回落到原图。
"""
import os
import threading
from pathlib import Path

SIZES = (160, 320, 640, 960)
DEFAULT_W = 320
QUALITY = 82
# 编码方法。P174 实测同一张 1920×1080 → 320 宽：method=4 要 443 ms，
# method=2 只要 9 ms，出来的体积还更小（2474 B vs 2654 B）。所以用 2。
METHOD = 2

_LOCK = threading.Lock()
_STAT = {"made": 0, "reused": 0, "failed": 0, "bytes_out": 0}


def _on():
    return os.environ.get("SHUOHAO_NO_THUMB") != "1"


def target_of(src, w):
    """原图 + 档位 → 缩图路径（同目录，名字带档位）。"""
    src = Path(src)
    return src.with_name("%s_t%d.webp" % (src.stem, int(w)))


def _stale(src, dst):
    try:
        return not dst.is_file() or dst.stat().st_size == 0 or dst.stat().st_mtime < src.stat().st_mtime
    except OSError:
        return True


def _build(src, dst, w):
    from PIL import Image

    # P174：以前这里无条件 `.convert("RGB")`，实测多花 48 ms（原图本来就是 RGB）；
    # 现在只在真需要（调色板/带 alpha）时转一次。
    with Image.open(str(src)) as im:
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        im.thumbnail((int(w), int(w) * 8), Image.LANCZOS)
        tmp = dst.with_name(dst.name + ".tmp%d" % os.getpid())
        im.save(str(tmp), "WEBP", quality=QUALITY, method=METHOD)
    os.replace(str(tmp), str(dst))
    return True


def ensure(src, w=DEFAULT_W):
    """要一张缩图。能生成就返回路径；不行返回 None（调用方回落原图）。"""
    if not _on():
        return None
    try:
        w = int(w)
    except (TypeError, ValueError):
        w = DEFAULT_W
    if w not in SIZES:
        w = DEFAULT_W
    src = Path(src)
    if not src.is_file():
        _STAT["failed"] += 1
        return None
    dst = target_of(src, w)
    if not _stale(src, dst):
        _STAT["reused"] += 1
        return dst
    with _LOCK:
        if not _stale(src, dst):        # 抢锁期间别人已经做好了
            _STAT["reused"] += 1
            return dst
        try:
            if _build(src, dst, w):
                _STAT["made"] += 1
                _STAT["bytes_out"] += dst.stat().st_size
                return dst
        except Exception:  # noqa: BLE001
            pass
        _STAT["failed"] += 1
        return None


def stat():
    return dict(_STAT)


def clear():
    for k in _STAT:
        _STAT[k] = 0
