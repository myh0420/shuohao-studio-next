# -*- coding: utf-8 -*-
"""P166 单测：口播明细不再被"验片预测"拖住。

这一批修的是四笔账，每笔都要能被断言住：

1. **工具路径不该每次都问一遍系统**：`shutil.which` 在 Windows 上遍历 PATH×PATHEXT
   （本机 7756 次 exists、单次 1.1 秒，项目在机械盘）。`media.base` 现在按
   （环境变量值, 名字）缓存，第二次必须一毫秒级返回。
2. **同一份成片不该反复验**：`_probe_video` / `_final_ok` 按 (路径, size, mtime_ns) 缓存，
   文件一变键就变 —— 判据一个字没改，只是同一状态不重复起 ffprobe。
3. **明细不该替一行提示等 4.9 秒**：talk 详情不再算 predict，改由
   `GET /api/job/<id>/predict` 单独取；前端先画明细，再补那一行。
4. **摘要别扫五遍**：`_talk_summary(out_dir)` 原来写在字典推导里，五个键各调一次。

跑法：python tests/lanes/selftest_p166_batch.py
"""
import ast
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of, src_path      # noqa: E402  P185：talk.py 已拆成 9 个模块；P191 拆包后读碎片拼接；P191 拆包后读碎片拼接
for p in (str(ROOT / "scripts"), str(ROOT / "webapp"), str(ROOT / "webapp" / "lanes")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.environ.setdefault("LANES_ROOT", str(ROOT))

PASS, FAIL = [], []


def ok(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print(f"  \u2713 {name}")
    else:
        FAIL.append(f"{name} | {detail}")
        print(f"  \u2717 {name}  {detail}")


MAIN_JS = (ROOT / "webapp" / "electron" / "main.js").read_text(encoding="utf-8")
LANES_JS = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
HANDLERS = src_path("handlers_lanes.py").read_text(encoding="utf-8")
SERVER = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
TALK = src_of("lanes/talk.py")
BASE = (ROOT / "scripts" / "media" / "base.py").read_text(encoding="utf-8")

print("[1] 工具路径缓存")
import media.base as MB
import shutil as _sh

_calls = {"n": 0}
_orig_which = _sh.which


def _counting_which(name, *a, **k):
    _calls["n"] += 1
    return _orig_which(name, *a, **k)


_sh.which = _counting_which
MB.clear_exe_cache()
try:
    t0 = time.perf_counter()
    a = MB.ffprobe_exe()
    t_cold = (time.perf_counter() - t0) * 1000
    n_after_cold = _calls["n"]
    t0 = time.perf_counter()
    b = MB.ffprobe_exe()
    t_warm = (time.perf_counter() - t0) * 1000
    n_after_warm = _calls["n"]
    ok("第一次真查 PATH", n_after_cold >= 1 and bool(a), f"{n_after_cold} calls, {t_cold:.0f}ms")
    ok("第二次不再查 PATH", n_after_warm == n_after_cold, f"多查了 {n_after_warm - n_after_cold} 次")
    ok("缓存命中在一毫秒内", t_warm < 1.0, f"{t_warm:.3f}ms")
    ok("两次结果一致", a == b)
    MB.clear_exe_cache()
    MB.ffprobe_exe()
    ok("clear 之后会重新解析", _calls["n"] > n_after_warm)
finally:
    _sh.which = _orig_which
    MB.clear_exe_cache()

os.environ["MEDIA_FFPROBE"] = "C:/fake/ffprobe.exe"
try:
    ok("环境变量优先", MB.ffprobe_exe() == "C:/fake/ffprobe.exe")
finally:
    os.environ.pop("MEDIA_FFPROBE", None)
    MB.clear_exe_cache()

print("[2] 验片结果缓存")
import lanes.talk as TK
from lanes.talk import finalcache as _tk_fc  # noqa: E402  P185：打桩要打真身
from lanes.talk import probe as _tk_probe  # noqa: E402  P185：打桩要打真身

seen = {"probe": 0, "final": 0}
_orig_probe = _tk_probe._probe_video_uncached
_orig_final = _tk_fc._final_ok_uncached


def _c_probe(p):
    seen["probe"] += 1
    return _orig_probe(p)


def _c_final(p, t):
    seen["final"] += 1
    return _orig_final(p, t)


_tk_probe._probe_video_uncached = _c_probe
_tk_fc._final_ok_uncached = _c_final
TK._VIDEO_PROBE_CACHE.clear()

sample = None
for cand in (ROOT / "output").glob("run-*/final/E01.mp4"):
    sample = cand
    break

if sample is None:
    print("  （没有 output/run-*/final/E01.mp4，跳过真文件断言）")
else:
    # P171：本批把"验过就落盘"铺开了，样本片很可能已经有盘上账。先把这几份账清掉，
    # 否则 `_final_ok` 直接吃缓存，这里就测不到"同一个状态只真跑一次"。
    try:
        import hashlib as _hl
        _cdir = TK._final_cache_dir()
        for _tot in (0, 19.3, 19.3001):
            _k = TK._final_cache_key(sample, _tot)
            if _k:
                _cdir.joinpath(_hl.sha1(_k.encode("utf-8")).hexdigest()[:20] + ".json"
                               ).unlink(missing_ok=True)
    except Exception as _e:                       # noqa: BLE001
        print("  （清盘上账失败，真文件断言可能失真：%s）" % type(_e).__name__)
    TK._probe_video(sample)
    TK._probe_video(sample)
    ok("同一文件 probe 只真跑一次", seen["probe"] == 1, str(seen))
    TK._final_ok(sample, 0)
    TK._final_ok(sample, 0)
    ok("同一文件 _final_ok 只真跑一次", seen["final"] == 1, str(seen))
    TK._final_ok(sample, 19.3)
    ok("期望时长变了要重算（键里有时长）", seen["final"] == 2, str(seen))
    st = sample.stat()
    n = seen["probe"]
    os.utime(sample, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    TK._probe_video(sample)
    ok("文件 mtime 变了要重量", seen["probe"] == n + 1, str(seen))
    os.utime(sample, ns=(st.st_atime_ns, st.st_mtime_ns))
    TK._VIDEO_PROBE_CACHE.clear()

_tk_probe._probe_video_uncached = _orig_probe
_tk_fc._final_ok_uncached = _orig_final

print("[3] 明细不再替预测等验片")
m = re.search(r'"disk":\s*(_with_predict\(\s*)?_talk_disk', HANDLERS)
ok("talk 明细的 disk 不再包 _with_predict", m is not None and not m.group(1),
   (m.group(0) if m else "没找到"))
ok("有单独的处理函数", "def _h_get_job_predict(self, ctx):" in HANDLERS)
ok("路由已挂上", "'^/api/job/([^/]+)/predict$'" in SERVER
   and "_h_get_job_predict" in SERVER)
pi = HANDLERS.index("def _h_get_job_predict")
body = HANDLERS[pi:pi + 3600]   # P171：函数里多了 warming 分支，窗口跟着放大
ok("只返回 predict 一坨（不夹明细）", '"predict": pred' in body)
ok("带耗时自报", '"ms": round(' in body)
ok("按支路取参数", 'if lane == "talk":' in body and 'if lane == "reverse":' in body)

print("[4] 摘要只扫一遍")
ok("摘要提到循环外", "_sum1 = _talk_summary(out_dir) or {}" in HANDLERS)
ok("推导里用 _sum1", "**{k: _sum1.get(k)" in HANDLERS)
_bad = [ln for ln in HANDLERS.splitlines()
        if "_talk_summary(out_dir) or {}).get(k)" in ln
        and not ln.strip().startswith("#")]
ok("不再在推导里调摘要（注释不算）", not _bad, str(_bad[:2]))

print("[5] 前端：先画明细，再补那一行")
ok("有 fillPredictLater", "function fillPredictLater(jid, laneOf, d)" in LANES_JS)
ok("明细画完后调用", "if (laneOf !== 'codev') fillPredictLater(jid, laneOf, d);" in LANES_JS)
ok("占位节点存在", '<div id="predLine"' in LANES_JS)
ok("请求 /predict", "'/predict'" in LANES_JS)
ok("切走了就不写", "if (S.sel !== jid || document.getElementById('predLine') !== el) return;" in LANES_JS)
ok("填好后打标记", "el.dataset.ready = '1';" in LANES_JS)
ok("跑着的任务不取，改成一句话", "这次还在跑：跑完再看" in LANES_JS)
ok("失败别一直转", "这一项没算出来（不影响上面的明细）" in LANES_JS)
ok("语法没坏：函数体大括号配平",
   LANES_JS.count("{") > 0 and abs(LANES_JS.count("{") - LANES_JS.count("}")) <= 2,
   f"{{={LANES_JS.count('{')} }}={LANES_JS.count('}')}")

print("[6] python 语法")
for name, src in (("handlers_lanes.py", HANDLERS), ("server.py", SERVER),
                  ("talk.py", TALK), ("media/base.py", BASE)):
    try:
        ast.parse(src)
        ok("能解析 " + name, True)
    except SyntaxError as e:
        ok("能解析 " + name, False, str(e))

print("[7] 真接口（服务在 8799 才跑）")
try:
    import json as _json
    import urllib.request

    def _get(path, timeout=120):
        t0 = time.perf_counter()
        with urllib.request.urlopen("http://127.0.0.1:8799" + path, timeout=timeout) as r:
            body = r.read()
        return (time.perf_counter() - t0) * 1000, _json.loads(body or b"{}")

    import sqlite3
    db = ROOT / "webapp" / ".jobs" / "jobs.db"
    con = sqlite3.connect(str(db))
    row = con.execute("select id from jobs where lane='talk' order by rowid desc limit 1").fetchone()
    con.close()
    if not row:
        print("  （库里没有 talk 任务，跳过）")
    else:
        jid = row[0]
        ms_talk, d_talk = _get(f"/api/job/{jid}/talk")
        ok("明细不再带 predict", "predict" not in (d_talk.get("disk") or {}),
           str(sorted((d_talk.get("disk") or {}).keys())))
        ok("明细 5 秒内返回", ms_talk < 5000, f"{ms_talk:.0f}ms")
        ms_p1, d_p1 = _get(f"/api/job/{jid}/predict")
        ms_p2, d_p2 = _get(f"/api/job/{jid}/predict")
        ok("predict 有 text", bool((d_p1.get("predict") or {}).get("text")),
           str(d_p1)[:120])
        # 冷态（服务刚起、验片缓存空）实测 2.3–3.9 秒，第二次 55–133 毫秒。
        # 这里跑的时候服务多半已经热了，所以只断言"热态必须是百毫秒级"，
        # 不去比倍数 —— 两次都命中缓存时比倍数是假断言。
        ok("predict 热态是百毫秒级（验片缓存生效）", ms_p2 < 600,
           f"{ms_p1:.0f}ms -> {ms_p2:.0f}ms")
except Exception as e:
    print(f"  （服务没起或接口不可达，跳过真接口项：{type(e).__name__} {e}）")

print()
print(f"P166 单测：{len(PASS)} 过 / {len(FAIL)} 败")
if FAIL:
    for f in FAIL:
        print("  败：", f)
    sys.exit(1)
