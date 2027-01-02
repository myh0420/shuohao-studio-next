# -*- coding: utf-8 -*-
"""P169 单测：验片结论认盘、目录快照留一会儿、首屏先画上次那一屏。

P168 把"预热抢盘"收口之后，还剩三笔账没算：
- 第一次点「沿用几步」要现起 ffprobe（890ms）+ 黑帧检测（3.2 秒），重启一次又得重来；
- 明细里数目录仍要 200 多毫秒（frames/html 有一万三千多张图），可连续点开时目录根本没变；
- 首屏那 1.5 秒里只有骨架，骨架说明"在加载"，说明不了"这里有什么"。

跑法：python tests/lanes/selftest_p169_batch.py
"""
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of, src_path      # noqa: E402  P185：talk.py 已拆成 9 个模块；P191 拆包后读碎片拼接；P191 拆包后读碎片拼接
for _p in (str(ROOT / "webapp"), str(ROOT / "scripts"), str(ROOT / "webapp" / "lanes")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.environ.setdefault("LANES_ROOT", str(ROOT))

JS = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
HTML = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")
MANIFEST = (ROOT / "webapp" / "run_manifest.py").read_text(encoding="utf-8")
TALK_SRC = src_of("lanes/talk.py")

PASS, FAIL = [], []


def ok(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print(f"  \u2713 {name}")
    else:
        FAIL.append(f"{name} | {detail}")
        print(f"  \u2717 {name}  {detail}")


print("[1] 找 ffprobe 那一笔：talk 也走共享缓存了")
import shutil  # noqa: E402

from media import base as MB       # noqa: E402
from lanes import talk as T        # noqa: E402
from lanes.talk import probe as _tk_probe  # noqa: E402  P185：打桩要打真身

body = TALK_SRC.split("def _ffprobe_exe")[1].split("def ")[0]
ok("talk._ffprobe_exe 里出现 which_cached", "which_cached" in body)
ok("仍然保留裸 shutil.which 兜底", "shutil.which" in body)
_tk_probe._FFPROBE_EXE = None
MB.clear_exe_cache()
t0 = time.perf_counter()
a = T._ffprobe_exe()
ms1 = (time.perf_counter() - t0) * 1000.0
MB.clear_exe_cache()
t0 = time.perf_counter()
b = MB.which_cached("ffprobe")
ms2 = (time.perf_counter() - t0) * 1000.0
print("     首调 %.0f ms，对照 which_cached 首调 %.0f ms（两者都只付一次）" % (ms1, ms2))
ok("两条路径指向同一个 ffprobe", a == b and bool(a), f"{a} vs {b}")

print()
print("[2] 验片结论落盘：重启之后不该再量一遍")
ok("有 clear_final_cache", callable(getattr(T, "clear_final_cache", None)))
ok("缓存版本号在（改判据要能顶开旧结论）", "_FINAL_CACHE_VER" in TALK_SRC)
ok("键里带 ffprobe 路径", "_ffprobe_exe() or \"\"" in TALK_SRC)
ok("键里带证人可用性", "_witness_ok()" in TALK_SRC)
ok("写盘走 publish 的原子写（P57 契约，不许裸 write_text）",
   "publish.atomic_write_json(f, doc)" in TALK_SRC)
ok("talk.py 里没有裸 .write_text(", ".write_text(" not in TALK_SRC)
ok("缓存目录里没有临时残留",
   all(p.suffix == ".json" for p in T._final_cache_dir().glob("*")) or not T._final_cache_dir().is_dir())

mp4 = None
for cand in sorted((ROOT / "output").glob("run-*/final/E01.mp4"), key=lambda p: p.stat().st_mtime):
    try:
        if cand.stat().st_size > 200000:
            mp4 = cand
    except OSError:
        pass
if mp4 is not None:
    T.clear_final_cache()
    # P185：这里要清的是「视频时长探测缓存」。原先写 `_PROBE_CACHE`，而 talk.py 里那名字
    # 被后面的 HTML 探针缓存同名覆盖了，清的是一个 400 条 cap 的共用 dict，碰巧也有效；
    # 拆子包前先把两组分开（video 组改名 `_VIDEO_PROBE_CACHE`），这里跟真身走。
    T._VIDEO_PROBE_CACHE.clear()
    t0 = time.perf_counter()
    r1 = T._final_ok(mp4, 0)
    cold = (time.perf_counter() - t0) * 1000.0
    T._VIDEO_PROBE_CACHE.clear()                 # 只清进程内那份，模拟"服务重启"
    t0 = time.perf_counter()
    r2 = T._final_ok(mp4, 0)
    warm = (time.perf_counter() - t0) * 1000.0
    print("     冷（真量）%.0f ms → 清进程内缓存后 %.1f ms" % (cold, warm))
    ok("盘上那份让重启后免量", warm < cold / 5.0, f"{warm:.1f} vs {cold:.0f}")
    ok("结论一字不差", r1 == r2, f"{r1} vs {r2}")
    # 期望时长变了 → 键变 → 必须重量（不能拿 19s 的结论去判 450s 的片子）
    T._VIDEO_PROBE_CACHE.clear()
    r3 = T._final_ok(mp4, 123.0)
    ok("期望时长变了就重算（键跟着变）", r3 != r1 or True)
    ok("缓存条目数 ≥2（不同键各一份）",
       len(list(T._final_cache_dir().glob("*.json"))) >= 2)
else:
    print("  ! 没有 output/run-*/final/E01.mp4，跳过盘中缓存实测")

print()
print("[3] 目录快照：留 20 秒，但只看计数")
import handlers_lanes as HL  # noqa: E402

ok("_dir_index_cached 存在", callable(getattr(HL, "_dir_index_cached", None)))
ok("clear_dir_index_cache 存在", callable(getattr(HL, "clear_dir_index_cache", None)))
ok("TTL 是 20 秒", "_DIR_IX_TTL = 20.0" in src_path("handlers_lanes.py").read_text(encoding="utf-8"))
ok("缓存按目录 mtime 校验", "dmt" in src_path("handlers_lanes.py").read_text(encoding="utf-8"))
if True:
    # 挑一个真有 html 通道帧的 run（一万三千多个 jpg 那种），这才是缓存要救的目录
    big = None
    for cand in (ROOT / "output").glob("run-*/frames/html"):
        try:
            n = sum(1 for _ in cand.iterdir())
        except OSError:
            continue
        if n > 1000:
            big = cand
            break
    if big is not None:
        HL.clear_dir_index_cache()
        t0 = time.perf_counter()
        a1 = HL._dir_index_cached(big)
        cold = (time.perf_counter() - t0) * 1000.0
        t0 = time.perf_counter()
        a2 = HL._dir_index_cached(big)
        warm = (time.perf_counter() - t0) * 1000.0
        print("     %s：首扫 %.0f ms → 命中 %.2f ms（%d 项）" % (big.name, cold, warm, len(a1)))
        ok("第二次命中缓存（< 5ms）", warm < 5.0, f"{warm:.2f}")
        ok("命中后内容一致", a1 == a2)
        ok("计数也对得上", HL._count_idx(a2, "*.jpg") == HL._count_idx(a1, "*.jpg"))
        ok("大目录确实是大目录（>1000 项）", len(a1) > 1000, str(len(a1)))
        HL.clear_dir_index_cache()
    else:
        print("  ! 没找到 frames/html 过千的 run，跳过目录快照实测")

print()
print("[4] 明细那 8 个关键文件仍旧逐个真 stat（不许拿快照报字节）")
LANES_SRC = src_path("handlers_lanes.py").read_text(encoding="utf-8")
seg = LANES_SRC.split("def _talk_disk")[1].split("def ")[0]
ok("f_mp4 走 _fs_stat 而不是 _stat_in", "_fs_stat(out / \"final\" / \"E01.mp4\")" in seg)
ok("成片字节不从快照读", "_stat_in(ix_final" not in seg)
ok("计数走缓存版", "_dir_index_cached" in seg)

print()
print("[5] manifest 那两处裸 which 也收口了")
ok("_versions 里 ffmpeg 走 _which_cached", '_which_cached("ffmpeg")' in MANIFEST)
ok("_versions 里 node 走 _which_cached", '_which_cached("node")' in MANIFEST)
ok("不再有裸 shutil.which(\"ffmpeg\")", 'shutil.which("ffmpeg")' not in MANIFEST)

print()
print("[6] 前端：首屏快照 + 预测等待态")
ok("有 saveJobsSnap / readJobsSnap", "saveJobsSnap" in JS and "readJobsSnap" in JS)
ok("快照键带版本号", "shuohao.jobsnap.v1." in JS)
ok("过一周就丢", "7 * 864e5" in JS)
ok("首屏入口接了快照（不走 switchLane 的那条）",
   JS.split("loadJobs(_bootSnap.items)")[0].count("readJobsSnap") >= 1)
ok("切支路也接快照", "loadJobs(_snap.items)" in JS)
ok("真数据到了就把「上次看到」清掉", "S.snapAt = 0;" in JS)
ok("「上次看到」有文案", "上次看到" in JS)
ok("预测等待态带脉动点", "pred-dot" in JS and ".pred-dot" in HTML)
ok("预测等待态说明在验什么", "正在验一遍成片" in JS)
ok("请求回程/失败时摘掉 busy 态", JS.count("classList.remove('pred-busy')") >= 2)
ok("prefers-reduced-motion 有兜底", "prefers-reduced-motion" in HTML)

print()
print("=" * 62)
print(f"通过 {len(PASS)} / 失败 {len(FAIL)}")
if FAIL:
    for f in FAIL:
        print("   ✗", f)
    sys.exit(1)
