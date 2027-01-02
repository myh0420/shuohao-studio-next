# -*- coding: utf-8 -*-
#!/usr/bin/env python3
"""P58 单测：run.json 从"身份证"变成"整批产物的台账"。

这张台账要回答验收时真正会问的三个问题，所以逐条钉住：
  1) 哪些文件是**本次**产的、哪些是上一轮**沿用**的（role，判据是 mtime 与开跑时刻）；
  2) 这份产物是哪版代码产的（code.digest：决定行为的文件逐个 sha256）；
  3) 清单被动过没、盘上少了/多了/改了谁（self_check.digest + verify_manifest）。

同时必须守住 P57 的契约：台账本身也走临时文件 → 校验 → 换名，不留残渣；
并且不能因为"多了一个台账文件"就把自己判成"盘上多了个东西"。

直接跑：python tests/lanes/selftest_manifest_products.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "webapp"))

from _src import src_path      # noqa: E402  (P191 拆包后读碎片拼接)；P191 拆包后读碎片拼接；P191 拆包后读碎片拼接
import run_manifest as M            # noqa: E402

FAILS = []
CHECKS = [0]


def check(name, cond, detail=""):
    CHECKS[0] += 1
    if cond:
        print("  ok   %s" % name)
    else:
        print("  FAIL %s  %s" % (name, detail))
        FAILS.append(name)


def newdir():
    return Path(tempfile.mkdtemp(prefix="p58-"))


def touch(p, data=b"x", ago=None):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data if isinstance(data, bytes) else str(data).encode("utf-8"))
    if ago:
        t = time.time() - ago
        os.utime(p, (t, t))
    return p


def load(d):
    return json.loads((Path(d) / M.MANIFEST_NAME).read_text(encoding="utf-8"))


# ── ① 台账结构 ─────────────────────────────────────────────────────────
print("[1] 台账结构：schema / run / code / products / self_check")
d = newdir()
now = time.time()
touch(d / "final" / "E01.mp4", b"V" * 4096, ago=0)
touch(d / "frames" / "t4.json", '{"a":1}', ago=0)
touch(d / "frames" / "E01.png", b"P" * 512, ago=3600)          # 上一轮沿用
M.write_initial_manifest(d, cfg={"agnes_api_key": "sk-nope", "k": 1}, job_id="jid-a")
p = M.finish_run(d, lane="talk", started_epoch=now, job_id="jid-a",
                 resumed=True, duration_sec=12.5)
check("finish_run 返回路径", p is not None and Path(p).is_file())
doc = load(d)
check("schema 升到 2", doc.get("schema") == 2, doc.get("schema"))
check("lane 落盘", doc.get("lane") == "talk")
run = doc.get("run") or {}
check("run 记了起止", bool(run.get("started_at")) and bool(run.get("finished_at")))
check("run 记了时长", abs(float(run.get("duration_sec") or 0) - 12.5) < 0.01, run.get("duration_sec"))
check("run 记了是否续跑", run.get("resumed") is True)
check("run 记了 job_id", run.get("job_id") == "jid-a")
code = doc.get("code") or {}
check("code 有总指纹", len(str(code.get("digest"))) == 32, code.get("digest"))
check("code 收到若干决定行为的文件", int(code.get("count") or 0) >= 5, code.get("count"))
sample = next(iter((code.get("files") or {}).values()))
check("每个代码文件都带 sha256/size/mtime_ns",
      set(sample) >= {"sha256", "size", "mtime_ns"}, sample)
check("台账本身不在产物里（否则必然自判'被改过'）",
      all(i["path"] != M.MANIFEST_NAME for i in doc.get("products") or []))
check("配置仍然脱敏", (doc.get("config") or {}).get("agnes_api_key") == "***")
check("P57 契约：没留下临时文件",
      not [q.name for q in d.rglob("*") if ".tmp-write" in q.name or q.name.endswith(".tmp")])

# ── ② role 判定 ────────────────────────────────────────────────────────
print("[2] role：本次产的 vs 上一轮沿用的")
roles = {i["path"]: i["role"] for i in doc["products"]}
check("刚写的成片 = produced", roles.get("final/E01.mp4") == "produced", roles)
check("1 小时前的帧 = reused", roles.get("frames/E01.png") == "reused", roles)
summ = doc.get("products_summary") or {}
check("汇总对得上（3 个产物）", summ.get("n") == 3, summ)
check("汇总里 produced/reused 分别 2/1",
      (summ.get("produced"), summ.get("reused")) == (2, 1), summ)
check("按类型分了桶", (summ.get("by_kind") or {}).get("video") == 1, summ.get("by_kind"))

d2 = newdir()
t0 = time.time()
touch(d2 / "a.json", "{}", ago=1.0)      # 开跑前 1 秒（容差 2 秒内）→ produced
touch(d2 / "b.json", "{}", ago=5.0)      # 开跑前 5 秒 → reused
M.finish_run(d2, lane="cut", started_epoch=t0)
r2 = {i["path"]: i["role"] for i in load(d2)["products"]}
check("容差内算本次产的", r2.get("a.json") == "produced", r2)
check("容差外算沿用", r2.get("b.json") == "reused", r2)

# ── ③ 该排除的 ─────────────────────────────────────────────────────────
print("[3] 排除：隐藏文件 / 缓存目录 / 临时文件 / .part")
d3 = newdir()
touch(d3 / "final" / "E01.mp4", b"V" * 2048)
touch(d3 / ".lane", "talk")
touch(d3 / "frames" / ".hidden.json", "{}")
touch(d3 / "frames" / ".t4.json.99.1.tmp-write", "{")
touch(d3 / ".cache" / "big.bin", b"z" * 10)
touch(d3 / "__pycache__" / "x.pyc", b"z")
touch(d3 / "parts" / "01.mp4.part", b"half")
M.finish_run(d3, lane="talk", started_epoch=time.time() - 60)
doc3 = load(d3)
paths = {i["path"] for i in doc3["products"]}
check("隐藏文件不入账", ".lane" not in paths and "frames/.hidden.json" not in paths)
check("临时文件不入账", not any(".tmp-write" in x for x in paths))
check("缓存/字节码目录不入账",
      not any(x.startswith((".cache", "__pycache__")) for x in paths), paths)
check(".part 从产物里挪走", "parts/01.mp4.part" not in paths, paths)
check(".part 记进 litter", doc3.get("litter") == ["parts/01.mp4.part"], doc3.get("litter"))
check("有残留时 self_check 不 ok", (doc3.get("self_check") or {}).get("ok") is False)
check("self_check 说清了有几个没收干净",
      "1 个" in str((doc3.get("self_check") or {}).get("note")), doc3.get("self_check"))

# ── ④ 哈希策略 ─────────────────────────────────────────────────────────
print("[4] 哈希：小的真算，大的明说没算")
d4 = newdir()
small = touch(d4 / "small.json", '{"k":1}')
big = d4 / "big.mp4"
with open(big, "wb") as f:            # 稀疏大文件，不真占 5MB
    f.seek(5 * 1024 * 1024 - 1)
    f.write(b"\0")
M.finish_run(d4, lane="talk", started_epoch=time.time() - 60)
items = {i["path"]: i for i in load(d4)["products"]}
check("小文件记了 sha256", len(str(items["small.json"].get("sha256"))) == 64)
check("小文件 sha256 是真值", items["small.json"]["sha256"] == M._sha256_file(small))
check("大文件 sha256 为空", items["big.mp4"].get("sha256") is None)
check("大文件明写为什么没算", "size>" in str(items["big.mp4"].get("hash_skipped")),
      items["big.mp4"].get("hash_skipped"))

old_max = M.PRODUCT_MAX
M.PRODUCT_MAX = 3
d5 = newdir()
for i in range(8):
    touch(d5 / ("f%02d.json" % i), "{}")
M.finish_run(d5, lane="talk", started_epoch=time.time() - 60)
doc5 = load(d5)
M.PRODUCT_MAX = old_max
check("超上限时截断", len(doc5["products"]) == 3, len(doc5["products"]))
check("截断要明示", doc5["products_summary"].get("truncated") is True)

# ── ⑤ 自校验指纹 ───────────────────────────────────────────────────────
print("[5] self_check：清单被改一行就对不上")
d6 = newdir()
touch(d6 / "final" / "E01.mp4", b"V" * 1024)
M.finish_run(d6, lane="talk", started_epoch=time.time() - 60)
doc6 = load(d6)
digest = doc6["self_check"]["digest"]
lane, run6, code6 = doc6["lane"], doc6["run"], doc6["code"]["digest"]
check("同样的内容重算，指纹一致",
      M._products_digest(lane, run6, code6, doc6["products"]) == digest)
tampered = [dict(i) for i in doc6["products"]]
tampered[0]["role"] = "reused" if tampered[0]["role"] == "produced" else "produced"
check("改 role → 指纹变", M._products_digest(lane, run6, code6, tampered) != digest)
tampered2 = [dict(i) for i in doc6["products"]]
tampered2[0]["bytes"] += 1
check("改 bytes → 指纹变", M._products_digest(lane, run6, code6, tampered2) != digest)
run7 = dict(run6)
run7["started_at"] = "2000-01-01 00:00:00"
check("改开跑时刻 → 指纹变", M._products_digest(lane, run7, code6, doc6["products"]) != digest)

doc6["products"][0]["bytes"] += 7
(d6 / M.MANIFEST_NAME).write_text(json.dumps(doc6, ensure_ascii=False), encoding="utf-8")
v = M.verify_manifest(d6)
check("清单被改过 → verify 认出指纹不符", v["digest_match"] is False, v.get("digest_now"))
check("清单被改过 → ok=False", v["ok"] is False)

# ── ⑥ verify 四态 ──────────────────────────────────────────────────────
print("[6] verify：少 / 多 / 改内容 / 干净")
d7 = newdir()
touch(d7 / "final" / "E01.mp4", b"V" * 4096)
touch(d7 / "frames" / "t4.json", '{"a":1}')
M.finish_run(d7, lane="talk", started_epoch=time.time() - 60)
v0 = M.verify_manifest(d7)
check("干净目录 → ok", v0["ok"] is True, {k: v0[k] for k in ("n_missing", "n_changed", "n_extra")})
check("干净目录报了条数", v0["n"] == 2, v0["n"])

(d7 / "frames" / "t4.json").write_text('{"a":2}', encoding="utf-8")
v1 = M.verify_manifest(d7)
check("内容变了 → n_changed=1", v1["n_changed"] == 1, v1["n_changed"])
check("内容变了 → 指名是谁", (v1["changed"] or [{}])[0].get("path") == "frames/t4.json", v1["changed"])

touch(d7 / "extra.txt", "x")
v2 = M.verify_manifest(d7)
check("多出文件 → n_extra=1 且指名", v2["n_extra"] == 1 and v2["extra"][0] == "extra.txt", v2["extra"])
check("台账自己不算'多出来的文件'", M.MANIFEST_NAME not in v2["extra"], v2["extra"])

os.unlink(d7 / "final" / "E01.mp4")
v3 = M.verify_manifest(d7)
check("少文件 → n_missing=1", v3["n_missing"] == 1, v3["n_missing"])
check("三种问题同时存在时 ok 仍为 False", v3["ok"] is False)

nodir = newdir()
check("没有 run.json 时 verify 不抛、只说没有",
      M.verify_manifest(nodir)["ok"] is False and "run.json" in M.verify_manifest(nodir)["why"])

# ── ⑦ 幂等与"第二轮"语义 ───────────────────────────────────────────────
print("[7] 幂等：再跑一次，上一轮的产物变成 reused")
d8 = newdir()
touch(d8 / "final" / "E01.mp4", b"V" * 1024)
t_first = time.time()
M.finish_run(d8, lane="talk", started_epoch=t_first, duration_sec=5.0)
first = {i["path"]: i["role"] for i in load(d8)["products"]}
check("第一轮：成片是本次产的", first.get("final/E01.mp4") == "produced", first)
time.sleep(0.05)
M.finish_run(d8, lane="talk", started_epoch=time.time() + 10, duration_sec=0.2,
             resumed=True)
second = load(d8)
r8 = {i["path"]: i["role"] for i in second["products"]}
check("第二轮：同一份成片变成沿用", r8.get("final/E01.mp4") == "reused", r8)
check("第二轮：台账被覆盖而不是新增一份",
      sorted(q.name for q in d8.glob("run*.json")) == ["run.json"],
      [q.name for q in d8.glob("run*.json")])
check("第二轮：resumed 记成 True", (second.get("run") or {}).get("resumed") is True)
check("重复调用不会把产物条数越写越多", len(second["products"]) == 1, len(second["products"]))

# ── ⑧ 代码指纹：改了就来 -------------------------------------------------
print("[8] code.digest：决定行为的文件改一个字节就变")
sandbox = newdir()
touch(sandbox / "a.py", "print(1)")
touch(sandbox / "b.js", "1")
old_root, old_files = M.PROJECT_ROOT, M.CODE_FILES
M.PROJECT_ROOT = sandbox
M.CODE_FILES = ("a.py", "b.js", "missing.py")
c1 = M.code_fingerprints()
check("只收存在的文件", c1["count"] == 2, c1)
check("指纹 32 位", len(c1["digest"]) == 32)
M.code_fingerprints.__wrapped__ if False else None
touch(sandbox / "a.py", "print(2)")
c2 = M.code_fingerprints()
check("改一个字节 → 指纹变", c2["digest"] != c1["digest"])
M.PROJECT_ROOT, M.CODE_FILES = old_root, old_files
c3 = M.code_fingerprints()
check("恢复真实工程 → 指纹回到 32 位", len(c3["digest"]) == 32 and c3["count"] >= 5, c3["count"])

# ── ⑨ 兼容与接线 ───────────────────────────────────────────────────────
print("[9] 兼容老 schema / 接线")
d9 = newdir()
(d9 / M.MANIFEST_NAME).write_text(json.dumps({"schema": 1, "job_id": "old",
                                              "artifacts": {}}, ensure_ascii=False),
                                  encoding="utf-8")
olddoc = M.read_manifest(d9)
check("schema 1 仍能读出来", isinstance(olddoc, dict) and olddoc.get("schema") == 1)
vold = M.verify_manifest(d9)
check("schema 1 没有 products → 不炸，只是不 ok", vold["ok"] is False and vold["n"] == 0, vold.get("n"))
M.finish_run(d9, lane="talk", started_epoch=time.time())
up = load(d9)
check("老台账被升级到 schema 2", up.get("schema") == 2)
check("升级时保留老的 job_id", (up.get("run") or {}).get("job_id") == "old", up.get("run"))

srv = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
hnd = src_path("handlers_lanes.py").read_text(encoding="utf-8")
check("run_lane 收尾一定写台账（含异常路径）",
      "from run_manifest import finish_run" in srv and "finally:" in srv)
check("路由注册了 /api/job/<id>/manifest",
      "'^/api/job/([^/]+)/manifest$', '_h_get_job_manifest'" in srv)
check("处理器存在且支持 verify=1",
      "def _h_get_job_manifest" in hnd and "verify" in hnd)
check("台账用 P57 契约发布（走 publish）", "import publish" in (ROOT / "webapp" / "run_manifest.py").read_text(encoding="utf-8"))

print()
print("=" * 60)
if FAILS:
    print("失败 %d / %d 项：" % (len(FAILS), CHECKS[0]))
    for x in FAILS:
        print("  - " + x)
    sys.exit(1)
print("全部通过：%d 项" % CHECKS[0])
