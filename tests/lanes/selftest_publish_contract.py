# -*- coding: utf-8 -*-
#!/usr/bin/env python3
"""P57 单测：产物发布契约——要么旧的完整版，要么新的完整版，没有第三种。

为什么这批要单测：

1. **半截文件才是最贵的 bug**。它不报错：续跑把半截当成品（P54 之前 19.3s 的成片
   只有 3.4s 有画面，T4/T5/T6 全绿）、详情页读到半截 JSON 就"少一行脚注"
   （异常被 except 吞掉）、`parts/` 被删光后崩一次就等于从零开始。三处都是同一个形状。
2. **原子性没法靠"看起来对"来验**。必须真把进程杀掉，看盘上剩下什么；`os.replace`
   之前出错的路径也必须验——那种情况目标文件应该**一个字节都没动**。
3. **按名字删是危险的**。`03.mp4` 这个名字每轮都用，删之前必须比身份
   （dev/ino/size/mtime_ns），否则可能删掉别人刚发布好的合格分段。

逐条钉住：
  - atomic_write_*：内容、覆盖、拒绝过短、异常时原文不变且不留临时文件
  - sig/same/unlink_if_same：身份语义（换名后必须变）
  - prune_stale：只删"这一轮用不到"的，非匹配文件与临时文件不乱动
  - publish_staged：同目录、太小的拒绝、换名后 staged 消失
  - read_json：半截文件当不存在（不抛）
  - 崩溃注入：旧法被杀 → 目标截断；新法被杀 → 目标永远可读、等于旧值
  - 接线：talk.py / cut.py 的写点与续跑判据

直接跑：python tests/lanes/selftest_publish_contract.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of  # noqa: E402  P185：talk.py 已拆成 9 个模块
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "webapp" / "lanes"))

import publish as PUB            # noqa: E402

FAILS = []
CHECKS = [0]


def check(name, cond, detail=""):
    CHECKS[0] += 1
    if cond:
        print("  ok   %s" % name)
    else:
        print("  FAIL %s  %s" % (name, detail))
        FAILS.append(name)


def _src(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


TMP = Path(tempfile.mkdtemp(prefix="p57-"))


def leftovers(d=None):
    d = Path(d or TMP)
    return [p.name for p in d.iterdir() if PUB.TMP_SUFFIX in p.name]


# ── ① 原子写 ───────────────────────────────────────────────────────────
print("[1] atomic_write_*：内容对、覆盖对、失败不毁原文")
f = TMP / "a.json"
n = PUB.atomic_write_json(f, {"k": "值" * 100})
check("写出字节数 > 0", n > 0, n)
check("读回内容一致", PUB.read_json(f) == {"k": "值" * 100})
check("没有残留临时文件", leftovers() == [], leftovers())
check("临时文件后缀不是 .json（不会被 glob 当产物）", PUB.TMP_SUFFIX.endswith("write"))

f2 = TMP / "b.txt"
PUB.atomic_write_text(f2, "短")
PUB.atomic_write_text(f2, "这次内容更长一些，覆盖掉前面那段")
check("覆盖后读到的是新内容", f2.read_text(encoding="utf-8") == "这次内容更长一些，覆盖掉前面那段")
check("覆盖后没有把旧尾巴留在盘上", f2.stat().st_size == len("这次内容更长一些，覆盖掉前面那段".encode()))

try:
    PUB.atomic_write_text(TMP / "c.txt", "")
    check("0 字节被拒", False)
except ValueError as e:
    check("0 字节被拒（最常见的假成功）", "少于下限" in str(e), str(e))
check("被拒后没有留下文件", not (TMP / "c.txt").exists())
check("被拒后没有残留临时文件", leftovers() == [])

# 目标是个目录 → os.replace 失败：原文必须原样，临时文件必须清掉
keep = TMP / "keep.json"
PUB.atomic_write_json(keep, {"ok": 1})
before = PUB.sig(keep)
blocked = TMP / "blocked"
blocked.mkdir()
try:
    PUB.atomic_write_text(str(blocked), "x" * 100)
    check("写目录应失败", False)
except Exception:
    check("写目录失败且抛出（不静默）", True)
check("别人的文件没被动过", PUB.same(keep, before))
check("失败后不留临时文件", leftovers() == [], leftovers())

# 不可序列化 → 序列化在内存里就炸，盘上一个字节都不会动
bad = TMP / "bad.json"
PUB.atomic_write_json(bad, {"v": 1})
bsig = PUB.sig(bad)
try:
    PUB.atomic_write_json(bad, {"v": object()})
    check("不可序列化应抛", False)
except TypeError:
    check("不可序列化在写盘前就抛", True)
check("序列化失败时原文不变", PUB.same(bad, bsig) and PUB.read_json(bad) == {"v": 1})

# ── ② 身份 ─────────────────────────────────────────────────────────────
print("[2] sig / same / unlink_if_same：名字可复用，身份不会")
g = TMP / "03.mp4"
g.write_bytes(b"A" * 2048)
s1 = PUB.sig(g)
check("sig 四项齐全", len(s1) == 4 and s1[2] == 2048, s1)
check("同一文件身份稳定", PUB.same(g, s1))
time.sleep(0.01)
g.write_bytes(b"B" * 2048)     # 同尺寸、同路径、换内容 → 身份必须变
check("同尺寸换内容后身份变了（只看 size/mtime 会骗人）", not PUB.same(g, s1))
s2 = PUB.sig(g)
check("身份变了之后 unlink_if_same 拒绝删除", PUB.unlink_if_same(g, s1) is False and g.exists())
check("身份对上才真删", PUB.unlink_if_same(g, s2) is True and not g.exists())
check("文件已没了也不抛", PUB.unlink_if_same(g, s2) is False)

# ── ③ prune_stale ──────────────────────────────────────────────────────
print("[3] prune_stale：只删这一轮用不到的")
d = TMP / "parts"
d.mkdir()
for i in range(1, 9):
    (d / ("%02d.mp4" % i)).write_bytes(b"x" * 1024)
(d / "03.mp4.part").write_bytes(b"half")
(d / "notes.txt").write_text("别删我", encoding="utf-8")
gone = PUB.prune_stale(d, "[0-9][0-9].mp4", keep_names=["%02d.mp4" % i for i in range(1, 6)])
check("删掉 06/07/08 三个", sorted(gone) == ["06.mp4", "07.mp4", "08.mp4"], gone)
check("01–05 一个没动", all((d / ("%02d.mp4" % i)).exists() for i in range(1, 6)))
check("非匹配文件没动", (d / "notes.txt").exists())
check("半成品 .part 也能被单独清", PUB.prune_stale(d, "*.mp4.part") == ["03.mp4.part"])

rec = {}
PUB.prune_stale(d, "[0-9][0-9].mp4", keep_names=["01.mp4"], record=rec)
check("record 里记下保留项的身份", "01.mp4" in rec and PUB.same(d / "01.mp4", rec["01.mp4"]))

# ── ④ publish_staged ───────────────────────────────────────────────────
print("[4] publish_staged：换名前后都在同目录")
final = TMP / "01.mp4"
staged = Path(PUB.staged_name(final))
check("临时名是 .part 结尾（不进 *.mp4 清单）", staged.name.endswith(".mp4.part"))
PUB.atomic_write_bytes(staged, b"V" * 4096)
nn = PUB.publish_staged(staged, final, verify_min=1024)
check("换名成功且字节数正确", nn == 4096 and final.stat().st_size == 4096)
check("换名后 staged 消失", not staged.exists())

PUB.atomic_write_bytes(staged, b"tiny")
old = PUB.sig(final)
try:
    PUB.publish_staged(staged, final, verify_min=1024)
    check("太小的 staged 应拒绝", False)
except ValueError as e:
    check("太小的 staged 被拒绝（0 字节成片就是假成功）", "少于下限" in str(e))
check("拒绝时目标文件没被换掉", PUB.same(final, old))
check("拒绝时 staged 还在（留给排查）", staged.exists())

other = TMP / "elsewhere"
other.mkdir()
try:
    PUB.publish_staged(staged, other / "x.mp4")
    check("跨目录应拒绝", False)
except ValueError as e:
    check("跨目录被拒（跨盘 replace 不原子）", "同目录" in str(e))

# ── ⑤ read_json 容错 ───────────────────────────────────────────────────
print("[5] read_json：半截文件当不存在")
half = TMP / "half.json"
half.write_text('{"a": 1, "b": [1, 2', encoding="utf-8")
check("半截 JSON → None（读端不抛）", PUB.read_json(half) is None)
check("可给默认值", PUB.read_json(TMP / "nope.json", default={"d": 1}) == {"d": 1})
check("空文件 → None", (half.write_text("", encoding="utf-8"), PUB.read_json(half))[1] is None)

# ── ⑥ 真杀进程：旧法留半截，新法一个字节都不动 ─────────────────────────
print("[6] 崩溃注入：把写进程真杀掉，看盘上剩下什么")
TARGET = TMP / "crash.json"


def _run_child(mode, payload_rounds=1):
    code = r'''
import json, os, sys, time
sys.path.insert(0, %r)
import publish as PUB
target, mode = sys.argv[1], sys.argv[2]
payload = {"rows": ["x" * 200 for _ in range(4000)]}
if mode == "plain":
    # 老写法：先截断再流式写，中途被杀就是半截
    with open(target, "w", encoding="utf-8") as f:
        f.write('{"rows": ["')
        f.flush()
        os.fsync(f.fileno())
        time.sleep(30)
        f.write("x" * 100)
else:
    # 新写法：在"临时文件已落盘、还没换名"这一刻挂住，正好是最危险的那个窗口
    _real = os.fsync
    def slow(fd):
        _real(fd)
        time.sleep(30)
    os.fsync = slow
    PUB.atomic_write_json(target, payload)
    time.sleep(30)
''' % str(ROOT / "scripts")
    return subprocess.Popen([sys.executable, "-c", code, str(TARGET), mode],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)


PUB.atomic_write_json(TARGET, {"rows": ["old"]})
good = PUB.sig(TARGET)

p = _run_child("plain")
time.sleep(1.2)
p.kill()
p.wait(timeout=10)
plain_ok = PUB.read_json(TARGET) is not None
plain_size = TARGET.stat().st_size if TARGET.exists() else 0
check("旧法被杀 → 目标变成半截（读不回来）", plain_ok is False, (plain_ok, plain_size))
check("旧法半截文件仍然占着位置（所以续跑会把它当成品）", plain_size > 0)

PUB.atomic_write_json(TARGET, {"rows": ["old"]})
good = PUB.sig(TARGET)
p = _run_child("atomic")
time.sleep(1.2)
p.kill()
p.wait(timeout=10)
atomic_ok = PUB.read_json(TARGET) == {"rows": ["old"]}
check("新法被杀 → 目标仍是旧的完整版", atomic_ok, PUB.read_json(TARGET))
check("新法被杀 → 身份都没变（读端不会看到新了一半）", PUB.same(TARGET, good))
check("新法被杀 → 只留下一个可清掉的临时文件",
      len(leftovers(TMP)) <= 1, leftovers(TMP))
PUB.prune_stale(TMP, "*.tmp-write")

# ── ⑦ Windows 的"被占"：读者开着文件时，换名要等、读要退让 ─────────────
print("[7] Windows 共享占用：换名退让重试、读端退让重试")
import threading    # noqa: E402

lockf = TMP / "locked.json"
PUB.atomic_write_json(lockf, {"v": "old"})
holder = []


def hold(ms):
    fh = open(str(lockf), "r", encoding="utf-8")
    holder.append(fh)
    time.sleep(ms / 1000.0)
    fh.close()


th = threading.Thread(target=hold, args=(40,))
th.start()
time.sleep(0.012)
ok = True
try:
    PUB.atomic_write_bytes(lockf, b'{"v": "new"}', replace_retries=40)
except PermissionError:
    ok = False
th.join()
check("有读者开着文件时，换名退让后仍成功（不是写不进去）", ok)
check("退让成功后内容是新的", PUB.read_json(lockf) == {"v": "new"})

PUB.atomic_write_json(lockf, {"v": "old2"})
th = threading.Thread(target=hold, args=(30,))
th.start()
time.sleep(0.008)
got = PUB.read_json(lockf, retries=40, wait=0.006)
th.join()
check("读端被占时退让重试，最终读到完整内容（不再脚注凭空消失）",
      got == {"v": "old2"}, got)
check("读端 retries=0 时立刻认输（退让是显式开关，不是偷偷等）",
      PUB.read_json(lockf, retries=0) == {"v": "old2"})

# ── ⑧ 接线 ─────────────────────────────────────────────────────────────
print("[8] 接线：talk.py / cut.py 的写点与续跑判据")
tk = src_of("lanes/talk.py")
ct = _src("webapp/lanes/cut.py")
check("talk.py 里已经没有 `write_text(json.dumps`", "write_text(json.dumps" not in tk)
check("talk.py 里已经没有裸 .write_text(", ".write_text(" not in tk)
check("t4.json 原子写", 'publish.atomic_write_json(d / "t4.json", rec)' in tk)
check("talk_report.json 原子写", 'publish.atomic_write_json(ctx.output_path / "talk_report.json", report)' in tk)
check("T1 产物原子写", "publish.atomic_write_json(out, doc)" in tk)
check("T3 产物原子写", "publish.atomic_write_json(out, plan)" in tk)
check("片段配方指纹原子写", "publish.atomic_write_text(stamp, sig)" in tk)
check("concat 清单原子写", tk.count('publish.atomic_write_text(list_f,') == 2)
check("ass 原子写", 'publish.atomic_write_text(final_dir / "E01.ass", ass_text)' in tk)
check("_fresh 有 json_ok 参数", "def _fresh(target, deps=(), json_ok=False):" in tk)
check("T1/T3/T4 续跑都按 JSON 可读判定", tk.count("json_ok=True") >= 3, tk.count("json_ok=True"))
check("cut.py import 了 publish", "import publish" in ct)
check("cut.py 分段先写 .part 再换名", "publish.staged_name(final)" in ct and "publish.publish_staged(out, final" in ct)
check("cut.py 不再开跑前删光分段", 'for old in parts.glob("*.mp4")' not in ct)
check("cut.py 只删本轮用不到的编号段", 'publish.prune_stale(parts, "[0-9][0-9].mp4", keep_names=_keep)' in ct)
check("cut.py 清上一轮遗留的 .part", 'publish.prune_stale(parts, "*.mp4.part")' in ct)
check("切段 ffmpeg 显式给容器（扩展名已不是 .mp4）", '"-f", "mp4", str(out)' in ct)

# ── ⑧ 真调函数 ─────────────────────────────────────────────────────────
print("[9] 真调 talk 的两个函数")
import talk as TK               # noqa: E402

fd = TMP / "frames"
rec = TK._write_t4(fd, {"mode": "html", "child": {"frames": 12}})
check("_write_t4 落到真实文件且可解析", PUB.read_json(fd / "t4.json") is not None)
check("_write_t4 返回值里带 at", bool(rec.get("at")))
check("_write_t4 没留下临时文件", [p.name for p in fd.iterdir() if PUB.TMP_SUFFIX in p.name] == [])

jf = TMP / "frames.json"
jf.write_text('{"count": 3, "dur": 1.0', encoding="utf-8")     # 半截
check("_fresh 拒绝半截 frames.json（json_ok=True）",
      TK._fresh(jf, [], json_ok=True) is False)
jf.write_text('{"count": 3, "dur": 1.0}', encoding="utf-8")
check("_fresh 接受完整 frames.json", TK._fresh(jf, [], json_ok=True) is True)
check("_fresh 不带 json_ok 时行为不变（老调用点不回归）", TK._fresh(jf, []) is True)

print()
print("=" * 60)
if FAILS:
    print("失败 %d / %d 项：" % (len(FAILS), CHECKS[0]))
    for x in FAILS:
        print("  - " + x)
    sys.exit(1)
print("全部通过：%d 项" % CHECKS[0])
