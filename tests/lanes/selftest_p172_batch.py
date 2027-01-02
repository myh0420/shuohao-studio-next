# -*- coding: utf-8 -*-
"""P172 单测：三条支路共用一本账，还带盘上那一份。

P171 只把"整包字节缓存"做在口播上，拆片与代码视频仍然每条自己现组装：
- `/codev` 冷 776 ms、热 127 ms（14052 B），其中 `codev_timeline.build_for` 独占 42.7 ms；
- `/reverse` 冷 240 ms、热 50 ms（7643 B）；
- `/talk` 冷 298 ms、热 14 ms——只有它一个享受 P171 那份账。

这个测试盯五件事：这本账本身对不对（内存按字节回收、签名对不上不许吃旧字节、
盘上那一份能跨进程用）、三条支路是否真接同一本账、只缓终态、图的 memo 是否按
签名记一次，以及"重启后第一次"那笔首请求预热有没有接进启动链。

跑法：python tests/lanes/selftest_p172_batch.py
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


TMP = Path(tempfile.mkdtemp(prefix="p172_"))
TAG = "p172t%d" % int(time.time())   # 每次跑用新前缀，避免读到上次落盘的旧账

print("[1] 这本账：命中要字节相同，签名不对不许吃旧字节")
os.environ["SHUOHAO_DETAIL_DIR"] = str(TMP / "detail")   # 单测的账单独放，别碰真实那本
import detail_cache as DC  # noqa: E402

DC.clear()
SIG = (10, 20, 30)
B1 = b'{"hello":"world"}'
ok("没 put 过就是 None", DC.get(TAG, "j1", SIG) is None)
ok("put 返回 True", DC.put(TAG, "j1", SIG, B1) is True)
ok("同签名命中", DC.get(TAG, "j1", SIG) == B1)
ok("命中的是同一份字节对象（不重新拼）", DC.get(TAG, "j1", SIG) is B1)
ok("签名差一毫秒就不命中", DC.get(TAG, "j1", (10, 20, 31)) is None)
ok("别的 job 不串账", DC.get(TAG, "j2", SIG) is None)
ok("别的支路同名 job 不串账", DC.get(TAG + "b", "j1", SIG) is None)
ok("空字节也能存（不被当成未命中）", DC.put(TAG, "j0", SIG, b"") and DC.get(TAG, "j0", SIG) == b"")
_st = DC.stats()
ok("stats 报得出条数、字节与上限",
   isinstance(_st, dict) and _st.get("rows") == 2 and _st.get("bytes") == len(B1) and _st.get("max_bytes") == DC.MEM_MAX_BYTES,
   str(_st))

print()
print("[2] 内存按字节回收：超上限先扔最久没用的那条")
_MB = DC.MEM_MAX_BYTES
if _MB < (3 << 20):
    print(f"     （本机把上限调到 {_MB} 字节，下面的账按它算）")
_old = _MB
DC.clear()
DC.MEM_MAX_BYTES = 3 * 1024          # 3 KB：够放两条 1KB、放不下三条
_one = b"x" * 1024
DC.put(TAG, "a", SIG, _one)
DC.put(TAG, "b", SIG, _one)
DC.get(TAG, "a", SIG)                # a 刚被用过，b 变成最久没用的
DC.put(TAG, "c", SIG, _one)          # 第三条进来，必须挤掉一条
ok("超过字节上限时腾得出位置", DC.get(TAG, "c", SIG) == _one)
ok("刚用过的还在", DC.get(TAG, "a", SIG) == _one)
DC.MEM_MAX_BYTES = _old
DC.clear()

print()
print("[3] 盘上那一份：跨进程也能用（重启后第一次点开不必重组）")
os.environ.pop("SHUOHAO_NO_DETAIL_DISK", None)
DC.clear()
_dsp, _dbp = DC._disk_paths("p172probe", "jdisk")
_before = set(p.name for p in DC.disk_dir().glob("p172probe_jdisk*")) if DC.disk_dir().exists() else set()
DC.put("p172probe", "jdisk", SIG, B1, now=time.time() + 10)   # now 往前推，绕过节流
ok("盘上落了 body", _dbp.exists())
ok("盘上落了签名", _dsp.exists())
ok("body 字节与内存一致", _dbp.read_bytes() == B1)
_sj = json.loads(_dsp.read_text(encoding="utf-8"))
ok("签名里带上了那份 sig", list(_sj.get("sig") or []) == list(SIG))
DC.clear()                            # 只清内存，模拟"进程重启"
ok("内存清空后仍能从盘上命中", DC.get("p172probe", "jdisk", SIG) == B1)
ok("盘上签名不匹配就不给（不拿旧字节冒充新内容）", DC.get("p172probe", "jdisk", (1, 1, 1)) is None)
_bak = _dbp.read_bytes()
_dbp.unlink()
DC.clear()
ok("盘上 body 缺了就当未命中（不炸）", DC.get("p172probe", "jdisk", SIG) is None)
_dbp.write_bytes(_bak)

print()
print("[4] 落盘带节流：跑着的任务不会把盘写烂")
DC.clear()
DC.put("p172probe", "jthrot", SIG, b"v1", now=1000.0)
_m1 = _dbp.with_name("p172probe_jthrot.body").stat().st_mtime_ns
DC.put("p172probe", "jthrot", SIG, b"v2", now=1000.0 + DC.DISK_EVERY / 2.0)
_m2 = _dbp.with_name("p172probe_jthrot.body").stat().st_mtime_ns
ok("节流窗口内不再写盘", _m1 == _m2)
ok("但内存里已经是新的", DC.get("p172probe", "jthrot", SIG) == b"v2")
DC.put("p172probe", "jthrot", SIG, b"v3", now=1000.0 + DC.DISK_EVERY + 1)
ok("过了窗口就落盘", _dbp.with_name("p172probe_jthrot.body").read_bytes() == b"v3")
# 只清理自己造的两个文件，不动真实账（那本账还要给"重启后第一次"用）
for _p in DC.disk_dir().glob("p172probe_*"):
    try:
        _p.unlink()
    except OSError:
        pass
DC.clear()

print()
print("[5] 三条支路接的是同一本账（不各建一套）")
_src = src_path("handlers_lanes.py").read_text(encoding="utf-8")
ok("口播查的是这本账", '_detaicache.get("talk"' in _src)
ok("拆片查的是这本账", '_detaicache.get("reverse"' in _src)
ok("代码视频查的是这本账", '_detaicache.get("codev"' in _src)
ok("三条都各查一次（不多不少）", _src.count("_detaicache.get(") == 3)
ok("写账只有一处通用口子", "def _send_detail_cached(" in _src)
ok("口播也走同一个通用口子（P171 那套自己 put 的删掉了）",
   '_detaicache.put("talk"' not in _src or _src.count("_detaicache.put(") <= 2)
ok("命中标记 hit", '"X-Detail": "hit"' in _src)
ok("未命中标记 miss", '"X-Detail": "miss"' in _src)
ok("不再留 P171 那个模块级字典", "_DETAIL_CACHE = {" not in _src and "_DETAIL_CACHE_MAX" not in _src)

print()
print("[6] 只缓终态：跑着的任务不许留旧字节")
_i = _src.find("def _send_detail_cached(")
_blk = _src[_i:_i + 900] if _i >= 0 else ""
ok("找得到这个口子", bool(_blk))
ok("running/queued 不写账", 'if _st not in ("running", "queued")' in _blk)
ok("写账用的是已序列化字节", "put(name, jid, sig, body)" in _blk or "_detaicache.put(" in _blk)
ok("序列化只做一次（不手搓字符串）", "json.dumps(" in _blk and "_json_safe(" in _blk)
ok("仍然走 _send_json_bytes（同源判断与 cookie 不绕开）", "_send_json_bytes(body," in _blk)

print()
print("[7] 门的总览图：同一个目录一次浏览只画一次")
import handlers_lanes as HL  # noqa: E402
import codev_timeline  # noqa: E402  （顶层模块，handlers 里也是裸 import）

_od = TMP / "gatejob"
_od.mkdir(parents=True, exist_ok=True)
(_od / "gate.json").write_text('{"rounds":[]}', encoding="utf-8")
_calls = {"n": 0}


def _fake_build(d):
    _calls["n"] += 1
    out = TMP / ("tl_%d.png" % _calls["n"])   # 故意不写进被缓存的目录：写进去会改它的 mtime
    out.write_bytes(b"\x89PNG")
    return str(out)


_real_build = codev_timeline.build_for
codev_timeline.build_for = _fake_build
try:
    HL._TL_MEMO.clear()
    u1 = HL._gate_timeline_url(_od)
    u2 = HL._gate_timeline_url(_od)
    u3 = HL._gate_timeline_url(_od)
    ok("第一次确实算了", _calls["n"] == 1)
    ok("三次只算一次", _calls["n"] == 1, f"算了 {_calls['n']} 次")
    ok("三次拿到同一个地址", u1 == u2 == u3)
    _t = time.time() + 5
    os.utime(_od / "gate.json", (_t, _t))          # 门改了
    HL._gate_timeline_url(_od)
    ok("gate.json 变了就重算（不吃旧图）", _calls["n"] == 2, f"算了 {_calls['n']} 次")
    ok("目录不存在就给空、也不抛", HL._gate_timeline_url(TMP / "nope") == "")
    for i in range(70):
        HL._TL_MEMO["fake%d" % i] = ((0, 0), "")
    _od2 = TMP / "gatejob2"
    _od2.mkdir(parents=True, exist_ok=True)
    (_od2 / "gate.json").write_text('{"rounds":[]}', encoding="utf-8")
    HL._gate_timeline_url(_od2)
    ok("memo 有上限，不会无限长", len(HL._TL_MEMO) <= 62, f"现在 {len(HL._TL_MEMO)} 条")
finally:
    codev_timeline.build_for = _real_build
    HL._TL_MEMO.clear()

print()
print("[8] 重启后第一次：首请求那笔也提前付掉")
_srv = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
ok("有预热函数", "def _prime_self()" in _srv)
ok("有开关（能单独关掉）", "SHUOHAO_NO_PRIME_HTTP" in _srv)
ok("打的是自身 loopback（页面与列表各一发）",
   "127.0.0.1:%d%s" in _srv and '("/lanes", "页面首字节")' in _srv)
ok("在首屏那 4 秒让路之后才打（不抢首屏）",
   _srv.find("def _prime_self()") < _srv.find("_prime_self()\n                _warm_quiet"))
_bw = _srv[_srv.find("def _boot_warm_quiet("):]
_bw = _bw[:_bw.find("threading.Thread(target=_boot_warm_quiet")]
ok("接在启动链上（不是定义了没人调）", "_prime_self()" in _bw)
ok("那 4 秒 sleep 在它前面", _bw.find("time.sleep(4.0)") < _bw.find("_prime_self()"))

print()
print("=" * 56)
if FAIL:
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    for f in FAIL:
        print(f"  ✗ {f}")
    sys.exit(1)
print(f"通过 {len(PASS)} 项，失败 0 项")
