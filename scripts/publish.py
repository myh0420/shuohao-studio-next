# -*- coding: utf-8 -*-
"""P57：产物发布契约——写出去的每个文件，要么是旧的完整版，要么是新的完整版。

为什么值得单开一个模块
----------------------
这套管线里有三处"半成品冒充成品"的老账，都是同一个形状：

1. **写到一半被打断**。`path.write_text(json.dumps(...))` 是"先截断、再流式写"：
   进程在中间被杀，盘上留下的是**半截 JSON**或半截 mp4。P54 之前 T5 被停过，
   `final/` 里留下两条没有 moov 的片段，续跑时它们"比图板新"被直接沿用，
   concat 只打一行 `moov atom not found` 就跳过、**仍然 exit 0**，最后 19.3s 的
   成片只有 3.4s 有画面，而 T4/T5/T6 全报 ok。
2. **读端接到半截**。详情接口每 2 秒读一次 `frames/t4.json` 拼脚注，写端正好写到
   一半时读，`json.loads` 抛异常被 `except` 吞掉——页面上那一行脚注就凭空消失了
   （不是报错，是"少了一行"，最难发现）。
3. **删旧删早了**。`parts/*.mp4` 每轮开跑前先 `unlink()` 删光，然后才逐段重渲：
   中途崩一次，上一轮合格的分段已经没了，"续跑"其实是从零开始——只是没人会去查
   那 8 个文件是什么时候消失的。

契约本身很朴素，三步：

    临时文件（同目录、同盘） → 完整性校验 → os.replace 一步换名

`os.replace` 在 NTFS/POSIX 上都是原子的：读者要么看见旧文件，要么看见新文件，
不存在"半个"。删除同理——不是"按文件名删"，而是**先记身份、再比身份、才删**：

    sig = (st_dev, st_ino, st_size, st_mtime_ns)

名字可以复用（`03.mp4` 每轮都叫这个名字），身份不会。所以"删除失效条目"必须带
上当初记下的身份；身份对不上就说明这个路径已经被别人换过了，不能删。

这里全是纯函数 + 一个 shard 锁表：不读配置、不调 ffmpeg、不 import webapp。
"""

import json
import os
import threading
import time

# 256 个分片锁：按路径哈希分到一片，避免"两个任务同时写同名文件"互踩，
# 又不用为每个路径建一把锁（长跑的进程里路径会越积越多）。
_LOCK_SHARDS = 256
_LOCKS = [threading.RLock() for _ in range(_LOCK_SHARDS)]

TMP_SUFFIX = ".tmp-write"      # 临时文件后缀：不叫 .json / .mp4，避免被 glob 收进清单

# fsync 是"抗断电"，不是"抗被杀进程"：`os.replace` 本身已经保证读者看不到半截。
# 这台机器上 4KB 产物 fsync 一次约 20ms（不 fsync 约 4ms），一个口播跑下来 8 个
# 写点合计多 0.2s，占全程 0.3%，所以默认开着；慢盘/网络盘可以关掉。
SYNC_DEFAULT = (os.environ.get("LANES_PUBLISH_SYNC", "1") or "1").strip() not in ("0", "false", "no")


def lock_for(path):
    """按路径取一把分片锁（同一路径恒定同一把）。写同名文件的临界区套它。"""
    h = 0
    for ch in str(path):
        h = (h * 131 + ord(ch)) & 0xFFFFFFFF
    return _LOCKS[h % _LOCK_SHARDS]


def sig(path):
    """文件身份：(dev, ino, size, mtime_ns)。不存在返回 None。

    为什么不用 (size, mtime)：同一秒内被替换成同样大小的另一个文件，这两项都一样，
    分不出来；`st_ino` 在 NTFS 上是真的会变。
    """
    try:
        st = os.stat(str(path))
    except OSError:
        return None
    return (int(getattr(st, "st_dev", 0)), int(getattr(st, "st_ino", 0)),
            int(st.st_size), int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))))


def same(path, old_sig):
    """当前身份是否还等于记下的身份（False = 路径被别人换过 / 已经没了）。"""
    if not old_sig:
        return False
    return sig(path) == tuple(old_sig)


def _tmp_name(path):
    d, name = os.path.split(str(path))
    return os.path.join(d, ".%s.%d.%d%s" % (name, os.getpid(),
                                            threading.get_ident() % 9973, TMP_SUFFIX))


def atomic_write_bytes(path, data, verify_min=1, sync=None, replace_retries=30):
    """原子写字节：同目录临时文件 → 长度校验 → os.replace。

    verify_min：小于这个字节数就当"没写成功"，不换名（0 字节成片是最常见的假成功）。
    replace_retries：Windows 上若有读者正开着这个文件，`os.replace` 会被拒
      （WinError 5，sharing violation）。那不是"写坏了"，只是"晚一点再换"，
      所以退让重试（总计约 1 秒）；仍不行才抛，抛之前把临时文件清掉、原文一个字节不动。
    返回写出去的字节数。
    """
    p = str(path)
    sync = SYNC_DEFAULT if sync is None else bool(sync)
    data = bytes(data or b"")
    if verify_min and len(data) < int(verify_min):
        raise ValueError("内容只有 %d 字节，少于下限 %d，拒绝发布" % (len(data), verify_min))
    d = os.path.dirname(p) or "."
    os.makedirs(d, exist_ok=True)
    tmp = _tmp_name(p)
    with lock_for(p):
        try:
            with open(tmp, "wb") as f:
                f.write(data)
                if sync:
                    f.flush()
                    os.fsync(f.fileno())     # 先落盘再换名，断电也不会留下空文件
            if os.path.getsize(tmp) != len(data):
                raise IOError("临时文件长度不符（%d ≠ %d）" % (os.path.getsize(tmp), len(data)))
            for attempt in range(max(1, int(replace_retries))):
                try:
                    os.replace(tmp, p)
                    return len(data)
                except PermissionError:
                    if attempt == replace_retries - 1:
                        raise
                    time.sleep(min(0.04, 0.004 * (attempt + 1)))   # 读者很快就松手，退让即可
            return len(data)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


def atomic_write_text(path, text, encoding="utf-8", verify_min=1):
    return atomic_write_bytes(path, str(text).encode(encoding), verify_min=verify_min)


def atomic_write_json(path, obj, indent=1, ensure_ascii=False):
    """原子写 JSON。序列化在内存里做完，盘上永远不会出现半截 JSON。"""
    text = json.dumps(obj, ensure_ascii=ensure_ascii, indent=indent)
    n = atomic_write_text(path, text)
    # 自检：读回来必须能解析（防止编码/截断类问题被"写成功"掩盖）
    back = read_json(path)
    if back is None:
        raise ValueError("写完读不回来：%s" % path)
    return n


def read_json(path, default=None, retries=3, wait=0.01):
    """读 JSON，坏文件当不存在（读端不该因为半截文件抛异常）。

    为什么要 retries，两种 Windows 实况：
    1. `os.replace` 的瞬间目标文件短暂不可打开（sharing violation → PermissionError）；
    2. 已经被打开的读者，在换名那一刻**读到 0 字节**（不是报错，是空）。
    老代码 `except: pass` 一吞，那一行脚注就"凭空消失"——不报错、只是少了点东西，
    最难发现。这里对"被占"和"空/坏内容"都退让重试；真坏的文件最终还是返回默认值。
    """
    tries = max(1, int(retries))
    for i in range(tries):
        txt = None
        try:
            with open(str(path), "r", encoding="utf-8") as f:
                txt = f.read()
        except OSError as e:
            if getattr(e, "errno", None) in (13, 32, 36) and i < tries - 1:
                time.sleep(wait * (i + 1))
                continue
            return default
        except Exception:
            return default
        if txt.strip():
            try:
                return json.loads(txt)
            except Exception:
                if i < tries - 1:
                    time.sleep(wait * (i + 1))
                    continue
                return default
        if i < tries - 1:                 # 空文件：可能正被换名，等一下再看
            time.sleep(wait * (i + 1))
    return default


def unlink_if_same(path, old_sig):
    """只在身份没变时删除。返回 True=删了 / False=没删（文件已换人或不存在）。

    "按名字删"是危险的：`03.mp4` 这个名字每轮都用，但此刻盘上那个 03.mp4 可能
    已经是另一轮刚发布好的合格分段。身份对不上就说明不能删。
    """
    if not same(path, old_sig):
        return False
    try:
        os.unlink(str(path))
        return True
    except OSError:
        return False


def prune_stale(directory, pattern, keep_names=(), record=None):
    """删掉目录里"匹配 pattern 但不在 keep_names 里"的旧条目。

    与"先删光再重做"的区别：这一版只删**这一轮用不到**的，用得到的一个都不动，
    所以中途崩了上一轮的合格产物还在，续跑真的是续跑。
    record: 可选 dict（名字 → 身份）；给了就顺带把"这轮保留的"记进身份表。
    返回被删掉的名字列表。
    """
    import glob
    keep = set(keep_names or ())
    gone = []
    for fp in glob.glob(os.path.join(str(directory), pattern)):
        name = os.path.basename(fp)
        if name in keep:
            if record is not None:
                record[name] = sig(fp)
            continue
        try:
            os.unlink(fp)
            gone.append(name)
        except OSError:
            pass
    return gone


def publish_staged(staged, final, verify_min=1):
    """把已经写好的临时文件换名成正式产物（视频这类不是"一段字节"的产物用）。

    staged 必须是同目录、同盘的文件（跨盘 os.replace 会退化成复制+删除，不再原子）。
    """
    sp, fp = str(staged), str(final)
    if os.path.dirname(os.path.abspath(sp)) != os.path.dirname(os.path.abspath(fp)):
        raise ValueError("临时文件必须与产物同目录（跨盘 replace 不原子）")
    try:
        n = os.path.getsize(sp)
    except OSError:
        raise IOError("临时文件不存在：%s" % sp)
    if n < int(verify_min):
        raise ValueError("临时文件只有 %d 字节，少于下限 %d" % (n, int(verify_min)))
    with lock_for(fp):
        os.replace(sp, fp)
    return n


def staged_name(path):
    """给产物起一个"同目录 + 不会被 glob 当产物"的临时名（.part 结尾）。"""
    p = str(path)
    return p + ".part"
