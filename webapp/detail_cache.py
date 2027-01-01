# -*- coding: utf-8 -*-
"""明细整包缓存：同一条片只组装一次（P171 起于口播，P172 收成通用）。

三条支路（口播 / 拆片 / 代码视频）的明细都是同一个形状：读一堆小文件、拼一坨 JSON、
序列化、吐出去。同一条片在一次浏览里会被反复点开——切支路、切回来、刷新、对着抄参数——
而内容根本没变。P171 只在口播那条上做了这件事，另外两条仍然每次重做：
代码视频 127 ms（热态）、拆片 50 ms（热态），而实测组装里最大的一笔是门的总览图
（`codev_timeline.build_for` 42.7 ms）。

这里只做一件事：把**已经序列化好的字节**按签名留住，签名不符就重做。

三条规矩：
1. **签名决定一切**：签名 = 目录 mtime + 状态 + 终态时间 + 步骤指纹。文件变了、
   状态变了、步骤变了，都算另一份东西。
2. **只缓终态**：跑着的片子目录每一秒都在变，缓存会拿旧画面骗人。调用方负责判断。
3. **回收按字节、按最近使用**：一条 60 镜的口播明细 45 KB、一条拆片明细 7 KB，
   按条数收会一边撑爆一边浪费。命中即搬家到队尾，超限从队头删。

盘上那份（`.cache/detail/`）不是为了省内存，是为了"重启服务后第一次点开"：
那时内存是空的，而片子一个字都没变。
"""
import json
import os
import threading
from collections import OrderedDict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

_MEM = OrderedDict()          # (name, jid) -> (sig, body)
_MEM_BYTES = {"n": 0}
MEM_MAX_BYTES = int(os.environ.get("SHUOHAO_DETAIL_MEM_BYTES") or (6 << 20))

_LOCK = threading.RLock()
_DISK_STAT = {"loaded": False, "bytes": 0}
_LAST_WRITE = {}              # (name, jid) -> 上次落盘时间
DISK_EVERY = 1.5              # 同一份明细每秒最多落一次盘（跑着的任务不会把盘写烂）
DISK_MAX_BYTES = int(os.environ.get("SHUOHAO_DETAIL_DISK_BYTES") or (12 << 20))


def _off():
    return bool(os.environ.get("SHUOHAO_NO_DETAIL_CACHE"))


def disk_dir():
    """盘上那本账放哪。

    P172：默认还是项目里的 `webapp/.cache/detail`，但允许用 `SHUOHAO_DETAIL_DIR`
    指到别处——单测必须指到临时目录，否则它 `clear_disk()` 一下就把真实账
    （也就是"重启后第一次点开能命中"的那份）清掉了。
    """
    _env = (os.environ.get("SHUOHAO_DETAIL_DIR") or "").strip()
    if _env:
        return Path(_env)
    return ROOT / "webapp" / ".cache" / "detail"


def _key(name, jid):
    return "%s_%s" % (name, str(jid).replace("/", "_").replace("\\", "_"))


def _disk_paths(name, jid):
    d = disk_dir()
    k = _key(name, jid)
    return d / (k + ".sig.json"), d / (k + ".body")


def get(name, jid, sig):
    """命中就返回已序列化的字节，否则 None。"""
    if _off():
        return None
    key = (name, str(jid))
    with _LOCK:
        hit = _MEM.get(key)
        if hit is not None and hit[0] == sig:
            _MEM.move_to_end(key)
            return hit[1]
    if os.environ.get("SHUOHAO_NO_DETAIL_DISK"):
        return None
    # 盘上那份：只读一个小 sig 文件做比较，命中了才读 body
    try:
        sp, bp = _disk_paths(name, jid)
        if not sp.is_file() or not bp.is_file():
            return None
        doc = json.loads(sp.read_text(encoding="utf-8"))
        if doc.get("sig") != list(sig):
            return None
        body = bp.read_bytes()
        with _LOCK:
            _remember(key, sig, body)
        return body
    except Exception:                     # noqa: BLE001  盘上那份坏了就当没有
        return None


def _remember(key, sig, body):
    old = _MEM.get(key)
    if old is not None:
        _MEM_BYTES["n"] -= len(old[1])
        del _MEM[key]
    _MEM[key] = (sig, body)
    _MEM_BYTES["n"] += len(body)
    while _MEM_BYTES["n"] > MEM_MAX_BYTES and len(_MEM) > 1:
        _k, (_s, _b) = _MEM.popitem(last=False)
        _MEM_BYTES["n"] -= len(_b)


def put(name, jid, sig, body, now=None):
    """留一份。body 必须是已经序列化好的字节（与 _send_json 同一套规则）。"""
    if _off():
        return False
    key = (name, str(jid))
    with _LOCK:
        _remember(key, sig, body)
    if not os.environ.get("SHUOHAO_NO_DETAIL_DISK"):
        try:
            import time as _t
            now = _t.time() if now is None else now
            if now - float(_LAST_WRITE.get(key) or 0.0) >= DISK_EVERY:
                _LAST_WRITE[key] = now
                _write_disk(name, jid, sig, body)
        except Exception:                 # noqa: BLE001  写盘失败不影响这次响应
            pass
    return True


def _write_disk(name, jid, sig, body):
    d = disk_dir()
    d.mkdir(parents=True, exist_ok=True)
    sp, bp = _disk_paths(name, jid)
    tmp = bp.with_suffix(".body.tmp")
    tmp.write_bytes(body)
    os.replace(str(tmp), str(bp))
    tmp2 = sp.with_suffix(".sig.json.tmp")
    tmp2.write_text(json.dumps({"sig": list(sig), "bytes": len(body)},
                               ensure_ascii=False), encoding="utf-8")
    os.replace(str(tmp2), str(sp))
    _trim_disk()


def _trim_disk():
    """盘上总量超限就按最旧删（连 .sig 一起删，别留孤儿）。"""
    if _DISK_STAT["loaded"]:
        return
    _DISK_STAT["loaded"] = True
    try:
        d = disk_dir()
        if not d.is_dir():
            return
        files = [p for p in d.iterdir() if p.suffix == ".body"]
        total = sum(p.stat().st_size for p in files)
        if total <= DISK_MAX_BYTES:
            _DISK_STAT["bytes"] = total
            return
        for p in sorted(files, key=lambda x: x.stat().st_mtime_ns):
            if total <= DISK_MAX_BYTES:
                break
            total -= p.stat().st_size
            p.unlink(missing_ok=True)
            p.with_suffix(".sig.json").unlink(missing_ok=True)
        _DISK_STAT["bytes"] = total
    except Exception:                     # noqa: BLE001
        pass


def stats():
    with _LOCK:
        rows = len(_MEM)
        b = _MEM_BYTES["n"]
    return {"rows": rows, "bytes": b, "max_bytes": MEM_MAX_BYTES}


def clear():
    with _LOCK:
        _MEM.clear()
        _MEM_BYTES["n"] = 0
    _LAST_WRITE.clear()


def clear_disk():
    try:
        d = disk_dir()
        if not d.is_dir():
            return 0
        n = 0
        for p in d.iterdir():
            p.unlink(missing_ok=True)
            n += 1
        return n
    except Exception:                     # noqa: BLE001
        return 0
