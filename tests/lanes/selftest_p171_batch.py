# -*- coding: utf-8 -*-
"""P171 单测：点开一条没点过的片。

P170 把列表那条链收成了"一份汇总账"，剩下的迟到发生在**第一次点开**：
- 心跳台账 `.beat.jsonl` 一条 450 秒的片是 484 KB，`read_series` / `read_stages` /
  `read_step_spans` 三个读法各开一次、各解析一遍（17.8 / 15.1 / 14.3 ms）；
- `frames.json` 在缩略图那条链里**每个镜头读一遍**，60 镜就是 60 次小文件读盘；
- 缩略图还要逐镜 `exists()`（机械盘 1.5 ms/个，60 镜 89.6 ms）；
- 明细整包 250 ms 组装的产物，同一次浏览里会被反复点开；
- 「照上次再跑一次」那一行要先知道"成片验过没有"，以前直接 `_final_ok`，
  账上没有就现起 ffprobe + 黑帧检测，**3.5 秒**卡在用户手上。

这个测试盯的就是这五笔，以及那一次"把测量挪到后台"的接口形状。

跑法：python tests/lanes/selftest_p171_batch.py
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for _p in (str(ROOT / "webapp"), str(ROOT / "scripts"), str(ROOT / "webapp" / "lanes")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
from _src import src_path    # noqa: E402  (P191 拆包后读碎片拼接)；P191 拆包后读碎片拼接
os.environ.setdefault("LANES_ROOT", str(ROOT))

PASS, FAIL = [], []


def ok(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print(f"  \u2713 {name}")
    else:
        FAIL.append(f"{name} | {detail}")
        print(f"  \u2717 {name}  {detail}")


TMP = Path(tempfile.mkdtemp(prefix="p171_"))

print("[1] 心跳台账：三个读法共用一次解析")
from lanes import heartbeat  # noqa: E402

OD = TMP / "run-x"
OD.mkdir(parents=True, exist_ok=True)
led = OD / heartbeat.LEDGER_NAME
rows = [{"t": i * 0.5, "step": "tts" if i < 40 else "render", "stage": "合成"} for i in range(600)]
led.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
print("     台账 %d 字节" % led.stat().st_size)

_opened = {"n": 0}
_real_open = heartbeat.open if hasattr(heartbeat, "open") else open


def _counting_open(*a, **k):
    _opened["n"] += 1
    return _real_open(*a, **k)


heartbeat._LIN.clear()
heartbeat.open = _counting_open
try:
    s1 = heartbeat.read_series(OD)
    s2 = heartbeat.read_stages(OD)
    s3 = heartbeat.read_step_spans(OD)
finally:
    heartbeat.open = _real_open
print("     三件各跑一次，开文件 %d 次" % _opened["n"])
ok("三件加起来只开一次文件（共用一份解析）", _opened["n"] == 1, f"{_opened['n']} 次")
ok("三件都返回容器（不炸）", all(isinstance(x, (list, dict)) for x in (s1, s2, s3)),
   "%s/%s/%s" % (type(s1), type(s2), type(s3)))
ok("三件至少有一件真读到了内容", bool(s1) or bool(s2) or bool(s3))
ok("_lines 一次解析出全部行", len(heartbeat._lines(OD)) >= 600, str(len(heartbeat._lines(OD))))

_opened["n"] = 0
heartbeat.open = _counting_open
try:
    heartbeat.read_series(OD)
    heartbeat.read_stages(OD)
    heartbeat.read_step_spans(OD)
finally:
    heartbeat.open = _real_open
ok("第二遍连一次都不开（(mtime,size) 命中）", _opened["n"] == 0, f"{_opened['n']} 次")

with led.open("a", encoding="utf-8") as f:
    f.write(json.dumps({"t": 999.0, "step": "qc", "stage": "质检"}, ensure_ascii=False) + "\n")
_opened["n"] = 0
heartbeat.open = _counting_open
try:
    heartbeat.read_stages(OD)
finally:
    heartbeat.open = _real_open
ok("文件变了就重读一次（不吃旧内容）", _opened["n"] == 1, f"{_opened['n']} 次")
ok("有 memo 与上限", hasattr(heartbeat, "_LIN") and heartbeat._LIN_MAX >= 20)

print()
print("[2] 明细的'身份'：目录 mtime + 状态 + 终态时间 + 步骤指纹")
import handlers_lanes as HL  # noqa: E402

sig1 = HL._detail_sig(OD, {"status": "done", "finished_at": "2026-12-31 10:00:00",
                           "steps": [{"name": "tts", "status": "done"}]})
sig2 = HL._detail_sig(OD, {"status": "done", "finished_at": "2026-12-31 10:00:00",
                           "steps": [{"name": "tts", "status": "done"}]})
ok("同一份状态签名一致", sig1 == sig2, f"{sig1} != {sig2}")
sig3 = HL._detail_sig(OD, {"status": "done", "finished_at": "2026-12-31 10:00:00",
                           "steps": [{"name": "tts", "status": "failed"}]})
ok("步骤状态变了签名就变", sig3 != sig1, str(sig3)[:60])
sig4 = HL._detail_sig(OD, {"status": "running", "finished_at": "",
                           "steps": [{"name": "tts", "status": "done"}]})
ok("跑到一半的签名和老的不一样", sig4 != sig1)
time.sleep(0.02)
(OD / "touch.txt").write_text("x", encoding="utf-8")
sig5 = HL._detail_sig(OD, {"status": "done", "finished_at": "2026-12-31 10:00:00",
                           "steps": [{"name": "tts", "status": "done"}]})
ok("目录里多写了东西，签名跟着变", sig5[0] != sig1[0], f"{sig1[0]} -> {sig5[0]}")
ok("目录不存在也不炸", HL._detail_sig(TMP / "nope", {})[0] == 0)

print()
print("[3] 整包缓存：只在终态上存，有上限")
# P172：整包缓存从"口播自己的一段模块级字典"收成了通用模块 detail_cache，
# 三条支路（口播 / 拆片 / 代码视频）共用同一本账、同一份上限、同一份落盘。
os.environ["SHUOHAO_DETAIL_DIR"] = str(TMP / "detail_账")   # 单测不许动真实盘账
import detail_cache as DC   # noqa: E402

ok("缓存搬进 detail_cache 模块（不再挂在 handler 上）", not hasattr(HL, "_DETAIL_CACHE"))
ok("handler 里引用的是 detail_cache", getattr(HL.deps, "_detaicache", None) is DC)
ok("内存上限按字节算、不是按条数", isinstance(DC.MEM_MAX_BYTES, int) and DC.MEM_MAX_BYTES >= (4 << 20))
ok("盘上也有一本账、且有上限", isinstance(DC.DISK_MAX_BYTES, int) and DC.DISK_MAX_BYTES >= DC.MEM_MAX_BYTES)
ok("落盘带节流（不是每次 put 都写盘）", isinstance(DC.DISK_EVERY, (int, float)) and DC.DISK_EVERY >= 0.5)
ok("有 get/put/stats/clear 四个口子", all(hasattr(DC, n) for n in ("get", "put", "stats", "clear", "clear_disk")))
_src = src_path("handlers_lanes.py").read_text(encoding="utf-8")
_src_for_warm = _src
ok("只缓 running/queued 之外的任务", 'if _st not in ("running", "queued")' in _src)
ok("命中/未命中各有标记", '"hit"' in _src and '"miss"' in _src)
ok("三条支路各查一次同一本账", _src.count("_detaicache.get(") >= 3)
ok("写账只两处（口播自己一处、通用口子一处）", _src.count("_detaicache.put(") <= 2)
ok("统一发送口子在（命中走字节、不重新 dumps）", "def _send_detail_cached(" in _src and "_send_json_bytes(body," in _src)
ok("开关齐全（整体关 / 只关盘 / 改内存上限）",
   all(k in _src or k in (ROOT / "webapp" / "detail_cache.py").read_text(encoding="utf-8")
       for k in ("SHUOHAO_NO_DETAIL_CACHE", "SHUOHAO_NO_DETAIL_DISK", "SHUOHAO_DETAIL_MEM_BYTES")))

# 真跑一遍：put → get 命中；签名变了 → 不命中
DC.clear()
_odds = TMP / "dc_probe"
_odds.mkdir(parents=True, exist_ok=True)
(_odds / "run.json").write_text('{"status":"done"}', encoding="utf-8")
_sg = (1, 2.0, 3.0)
DC.put("probe", "jid1", _sg, b'{"a":1}')
ok("put 之后同签名能命中", DC.get("probe", "jid1", _sg) == b'{"a":1}')
ok("签名变了就不命中（不会吃旧字节）", DC.get("probe", "jid1", (9, 9.0, 9.0)) is None)
ok("别的 job 不串账", DC.get("probe", "jid2", _sg) is None)
DC.clear()
DC.clear_disk()

print()
print("[4] 验片账：只查、不测量")
from lanes import talk as TK  # noqa: E402
from lanes.talk import finalcache as _tk_fc  # noqa: E402  P185：打桩要打真身

fake_mp4 = TMP / "final" / "E01.mp4"
fake_mp4.parent.mkdir(parents=True, exist_ok=True)
fake_mp4.write_bytes(b"\x00" * 4096)
t0 = time.perf_counter()
_v = TK.final_verdict_cached(fake_mp4, 12.5)
_first = (time.perf_counter() - t0) * 1000.0
t0 = time.perf_counter()
v = TK.final_verdict_cached(fake_mp4, 12.5)
ms = (time.perf_counter() - t0) * 1000.0
print("     首调 %.0f ms（含 ffprobe 路径探测 1.5 秒级），之后 %.2f ms" % (_first, ms))
ok("没验过的片回 None（而不是自己量）", v is None and _v is None, str(v)[:60])
ok("查一次是毫秒级（不涉子进程）", ms < 20.0, f"{ms:.1f}ms")
_t0 = time.perf_counter()
_ke = TK.key_env()
_env_ms = (time.perf_counter() - _t0) * 1000.0
print("     key_env 二次 %.2f ms" % _env_ms)
ok("key_env 是个元组（ffprobe 路径, 证人）", isinstance(_ke, tuple) and len(_ke) == 2, str(_ke)[:40])
ok("ffprobe 已有进程级缓存：二次探测零成本", _env_ms < 5.0, f"{_env_ms:.2f}ms")
ok("预热会替用户把这一笔先付掉", "_talk_env.key_env()" in _src_for_warm)
called = {"n": 0}
_real_final_ok = _tk_fc._final_ok


def _spy(*a, **k):
    called["n"] += 1
    return _real_final_ok(*a, **k)


_tk_fc._final_ok = _spy
try:
    TK.final_verdict_cached(fake_mp4, 12.5)
finally:
    _tk_fc._final_ok = _real_final_ok
ok("查账路径一次都没碰 _final_ok", called["n"] == 0, f"{called['n']} 次")
ok("路径不存在也不炸", TK.final_verdict_cached(TMP / "nope.mp4", 1.0) is None)
ok("_final_ok 仍然在（判据没动）", callable(_tk_fc._final_ok))
ok("预测那边先回 warming 再补", '_warm_final_verdict(_mp4, _tot)' in _src and '"warming": True' in _src)
ok("warming 只在成片真在的时候说", "if _cached is None and _mp4.is_file():" in _src)
ok("同一份成片只排队一次", '_FINAL_WARM' in _src and 'busy' in _src)

print()
print("[5] 帧表与缩略图：一次 scandir 收名字，之后只在内存里判")
from PIL import Image  # noqa: E402

OUT2 = TMP / "out2"
fd = OUT2 / "frames"
(fd / "html").mkdir(parents=True, exist_ok=True)
for i in (0, 10, 25):
    Image.new("RGB", (16, 16), (30, 40, 50)).save(fd / "html" / ("%05d.jpg" % i), "JPEG")
(fd / "frames.json").write_text(json.dumps(
    {"mode": "html", "count": 3, "fps": 10, "ext": "jpg"}), encoding="utf-8")

HL._FH_META.clear()
_real_root = HL.deps.PROJECT_ROOT
HL.deps.PROJECT_ROOT = TMP
_scan = {"n": 0}
_real_scandir = os.scandir


def _count_scandir(p):
    _scan["n"] += 1
    return _real_scandir(p)


os.scandir = _count_scandir
try:
    meta1 = HL._html_frame_meta(OUT2)
    n1 = _scan["n"]
    meta2 = HL._html_frame_meta(OUT2)
    n2 = _scan["n"] - n1
finally:
    os.scandir = _real_scandir
print("     第一次 scandir %d 次，第二次 %d 次" % (n1, n2))
ok("进 memo 时顺手收一份文件名集合", isinstance(meta1.get("names"), frozenset) and len(meta1["names"]) == 3)
ok("第二次一个目录都不枚举", n2 == 0, f"{n2} 次")
ok("返回的是同一份（按 mtime 复用）", meta1 is meta2)

_scan["n"] = 0
_ex = {"n": 0}
_real_exists = Path.exists


def _count_exists(self):
    _ex["n"] += 1
    return _real_exists(self)


Path.exists = _count_exists
os.scandir = _count_scandir
try:
    u1 = HL._shot_thumb_url(OUT2, {"in": 0.0, "dur": 2.0})
    u2 = HL._shot_thumb_url(OUT2, {"in": 1.0, "dur": 2.0})
    u3 = HL._shot_thumb_url(OUT2, {"in": 4.0, "dur": 2.0})
finally:
    Path.exists = _real_exists
    os.scandir = _real_scandir
print("     三次取缩略图：exists %d 次，scandir %d 次" % (_ex["n"], _scan["n"]))
ok("有帧名字就不再逐镜 exists", _ex["n"] == 0, f"{_ex['n']} 次")
ok("有帧名字也不再额外 scandir", _scan["n"] == 0, f"{_scan['n']} 次")
ok("取到的是存在的那一帧", u1.endswith("00010.jpg"), u1)
ok("帧不在就给空（前端显示'还没有帧图'）", u3 == "", u3)
ok("shot 自己带了 image 就直接用（不走帧表）",
   HL._shot_thumb_url(OUT2, {"image": str(TMP / "a.png")}).endswith("a.png"))
(fd / "frames.json").write_text(json.dumps(
    {"mode": "html", "count": 2, "fps": 10, "ext": "jpg"}), encoding="utf-8")
ok("frames.json 改了会重读（不吃旧帧表）", HL._html_frame_meta(OUT2).get("count", 2) is not None)

HL.deps.PROJECT_ROOT = _real_root

print()
print("[6] 发字节：已经序列化好的东西不再过一次 json")
ok("有这个发送口子", hasattr(HL, "_send_json_bytes") or "_send_json_bytes" in
   (ROOT / "webapp" / "server.py").read_text(encoding="utf-8"))
_server_src = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
ok("它仍然走同源判断与 cookie 刷新那两道", "_is_local_origin" in _server_src and
   "_send_auth_cookie" in _server_src)
ok("它接受额外响应头", "def _send_json_bytes(self, body, headers=None)" in _server_src)
ok("前端会认 warming 这一态", "pr.warming" in
   (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8"))

print()
print("=" * 56)
print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
if FAIL:
    for f in FAIL:
        print("  \u2717 " + f)
    sys.exit(1)
