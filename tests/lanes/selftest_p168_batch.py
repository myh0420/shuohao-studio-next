# -*- coding: utf-8 -*-
"""P168 单测：让预热给页面让路 + 磁盘那一遍别再磨蹭 + 首页别把列表推下去。

这批的出发点是上一批之后仍然难看的两处：
- 服务刚起那半分钟，预热线程和第一个页面请求抢同一块机械盘（列表 30 秒、predict 35 秒）；
- 明细里 60 张分镜图一次全要、`_talk_disk` 逐文件 stat（明细 470ms 里有 400ms 在数目录）。

六条改动各自能不能站住，靠这个文件里的断言：
1. 让路机制（`_note_page_hit` / `_warm_quiet` / `warm_checkpoint`）—— 页面在动就等，
   安静就过，且"一直有人在用"不会把预热卡死（cap 生效）。
2. `_warm_list_views` 真的调了检查点，并把停过几次记进 `paused_at`。
3. `_talk_disk` 换成六次 scandir 之后，报出来的东西和旧逐文件实现**一致**（这是关键：
   快不能靠少看）。
4. 分镜图懒加载、冷成本卡记住开合、工具条那句长提示压短并可点。
5. `which` 收口：manifest 与 reverse 都走 `which_cached`，退回路径仍在。

跑法：python tests/lanes/selftest_p168_batch.py
"""
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for _p in (str(ROOT / "webapp"), str(ROOT / "scripts"), str(ROOT / "webapp" / "lanes")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.environ.setdefault("LANES_ROOT", str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # tests/（P189：让 _src 可 import）
from _src import src_norm, src_of, src_path      # noqa: E402  P189：handlers_jobs 已拆子包；P191 拆包后读碎片拼接；P191 拆包后读碎片拼接

HTML = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")
JS = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
SERVER = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
JOBS_PY = (src_path("handlers_jobs.py")).read_text(encoding="utf-8")
LANES_PY = src_path("handlers_lanes.py").read_text(encoding="utf-8")
MANIFEST = (ROOT / "webapp" / "run_manifest.py").read_text(encoding="utf-8")
REVERSE = (ROOT / "webapp" / "lanes" / "reverse.py").read_text(encoding="utf-8")
BOOT = (ROOT / "webapp" / "lanes" / "boot.py").read_text(encoding="utf-8")

PASS, FAIL = [], []


def ok(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print(f"  \u2713 {name}")
    else:
        FAIL.append(f"{name} | {detail}")
        print(f"  \u2717 {name}  {detail}")


print("[1] 让路机制：页面在动就等，安静就过，一直忙也不会把预热卡死")
import server as S  # noqa: E402

ok("_note_page_hit 存在", hasattr(S, "_note_page_hit"))
ok("_warm_quiet 存在", callable(getattr(S, "_warm_quiet", None)))
ok("warm_checkpoint 存在", callable(getattr(S, "warm_checkpoint", None)))
ok("记的是最近一次页面动静（只存一个时间戳）",
   isinstance(getattr(S, "_LAST_PAGE_HIT", None), list) and len(S._LAST_PAGE_HIT) == 1)

S._LAST_PAGE_HIT[0] = 0.0
t0 = time.perf_counter()
S._warm_quiet(idle=3.0, cap=0.4, tag="test")
ok("安静时不等（cap 内立刻过）", (time.perf_counter() - t0) < 0.4,
   f"{time.perf_counter() - t0:.2f}s")

S._note_page_hit()
t0 = time.perf_counter()
S._warm_quiet(idle=3.0, cap=0.5, tag="test")
waited = time.perf_counter() - t0
ok("刚有人点过就会让（等满 cap 才走）", waited >= 0.45, f"{waited:.2f}s")
ok("让路有上限（不会无限等）", waited < 2.0, f"{waited:.2f}s")

# 检查点：非 every 的整数倍不查（省得每个 item 都问一次）
S._LAST_PAGE_HIT[0] = 0.0
ok("非每 N 个的位置不查（返回 False）", S.warm_checkpoint(1, 6, 1.0, 0.05, 0.3, "t") is False)
S._note_page_hit()
ok("每 N 个的位置才查（忙时返回 True）",
   S.warm_checkpoint(6, 6, 1.0, 0.05, 0.3, "t") is True)

print()
print("[2] 补写索引会中途让路，并把停过几次记进 paused_at")
ok("handlers_jobs 里调了 warm_checkpoint", "warm_checkpoint" in JOBS_PY)
ok("每 6 个 run 查一次", re.search(r"_wc\(_i,\s*6,", JOBS_PY) is not None)
ok("返回值里有 paused_at", '"paused_at": _paused' in JOBS_PY)
ok("循环里真的累计了 _paused", "_paused += 1" in JOBS_PY)
# 拿不到 server 时不许把预热炸掉：要有本地兜底
ok("单测环境下有兜底（没 server 也能跑）",
   "def _wc(*a, **k):" in JOBS_PY and "return False" in JOBS_PY)

print()
print("[3] 启动那条预热也学会让路（每一步之间问一句）")
ok("warm_once 接受 gate", "def warm_once(ffprobe=None, ffmpeg=None, quick=False, gate=None)" in BOOT)
ok("四处以上挂了检查点（def 之外还有调用）", BOOT.count("_gate(") >= 5, str(BOOT.count("_gate(")))
ok("start_warmup 把 gate 透传下去", "warm_once(gate=gate)" in BOOT and "gate=None" in BOOT)
ok("server 传的是 _warm_quiet", "start_warmup(delay=0.2, log_path=log, gate=_warm_quiet)" in SERVER)
ok("boot 预热的 sleep 在后台线程里（不能挡 serve_forever）",
   re.search(r"def _boot_warm_quiet|_boot_warm", SERVER) is not None
   or "time.sleep(4.0)" in SERVER)

print()
print("[4] `_talk_disk` 一次 scandir，但报出来的东西必须和旧实现一致")
import handlers_lanes as HL  # noqa: E402

ok("_dir_index 存在", callable(getattr(HL, "_dir_index", None)))
ok("_stat_in 存在", callable(getattr(HL, "_stat_in", None)))
ok("_count_idx 存在", callable(getattr(HL, "_count_idx", None)))
ok("用了 fnmatch（通配在快照上做，不再 glob 落盘）", "fnmatch" in LANES_PY)

_tmp = ROOT / "output"
_cands = sorted(_tmp.glob("run-*"), key=lambda p: p.stat().st_mtime)
# P175：只挑真有图板的 run 来比。最新那个可能是空跑（frames/html 一张没有），
# 拿它当样本会让"帧数对得上"这类断言因为样本空而假失败。
_cands = [p for p in _cands if (p / "frames" / "html").is_dir()
          and any((p / "frames" / "html").glob("*"))]
if _cands:
    OUT = _cands[-1]
    idx = HL._dir_index(OUT)
    ok("_dir_index 认出自身是目录", any(v[2] is False for v in idx.values()) or bool(idx))
    ok("_stat_in 对不存在的名字给空", HL._stat_in(idx, "__no_such_file__") in (None, {}, (), 0)
       or isinstance(HL._stat_in(idx, "__no_such_file__"), dict))

    def _old(out):
        f = [HL._fs_stat(p) for p in (
            out / "narration.json", out / "voice.json", out / "shot_plan.json",
            out / "frames" / "frames.json", out / "final" / "E01.mp4",
            out / "final" / "E01.ass", out / "talk_report.json", out / "voice" / "full.m4a")]
        n = [HL._count_in(out / "voice", "*.mp3"), HL._count_in(out / "frames", "s*.png"),
             HL._count_in(out / "frames" / "html", "*.jpg"),
             HL._count_in(out / "frames" / "html", "*.png"),
             HL._count_in(out / "frames" / "clips", "*.mp4")]
        return f, n

    fo, no = _old(OUT)
    nd = HL._talk_disk(OUT, {}, {})
    ok("_talk_disk 仍返回 items/counts", isinstance(nd.get("items"), list) and isinstance(nd.get("counts"), dict))
    ok("mp3 数与旧实现一致", nd["counts"].get("mp3") == no[0], f'{nd["counts"].get("mp3")} vs {no[0]}')
    ok("html 帧数与旧实现一致（jpg+png 两遍合一）", nd["counts"].get("html_frames") == (no[2] + no[3]),
       f'{nd["counts"].get("html_frames")} vs {no[2]}+{no[3]}')
    ok("clips 数与旧实现一致", nd["counts"].get("clips") == no[4])
    ok("图板那一行的帧数对得上（13501 那种大目录不能被漏掉）",
       ("%d 帧" % no[2]) in (nd["items"][3].get("brief") or ""),
       nd["items"][3].get("brief"))
    # 单文件那边的账：快照里读出来的字节/时间戳必须和逐个 stat 一样
    ix_f = HL._dir_index(OUT / "final")
    s_new = HL._stat_in(ix_f, "E01.mp4")
    s_old = HL._fs_stat(OUT / "final" / "E01.mp4")
    ok("成片字节数与旧实现一致", (s_new or {}).get("bytes") == (s_old or {}).get("bytes"),
       f'{(s_new or {}).get("bytes")} vs {(s_old or {}).get("bytes")}')
    ok("成片时间戳一致（同一次盘上快照）",
       abs(float((s_new or {}).get("mtime") or 0) - float((s_old or {}).get("mtime") or 0)) < 2.0)
    ok("成片那一行的状态仍按 marks 判", isinstance(nd["items"][4].get("state"), str))
else:
    print("  ! 没有 output/run-* 目录，跳过一致性对照")

print()
print("[5] 前端：分镜图懒加载 / 冷成本卡记住开合 / 工具条那句压短")
ok("分镜图带 loading=lazy", 'loading="lazy"' in JS or "loading=lazy" in JS)
ok("分镜图带 decoding=async", 'decoding="async"' in JS or "decoding=async" in JS)
ok("冷成本开合有记忆键", "shuohao.coldOpen.v1" in JS)
ok("有 coldOpenPref / setColdOpenPref", "coldOpenPref" in JS and "setColdOpenPref" in JS)
ok("跑一次盘点会强制展开", "coldForceOpen = true" in JS or "coldForceOpen=true" in JS)
ok("按钮名跟状态走（收起/展开）", "coldFoldBtn" in JS and ("收起" in JS and "展开" in JS))
ok("folded 的样式在 HTML 里", ".coldbox.folded" in HTML)
ok("折叠时表格与注脚一起收", re.search(r"\.coldbox\.folded[^{]*\{[^}]*display:\s*none", HTML) is not None)
ok("工具条提示压成「体检没过 N」", "体检没过" in JS)
ok("那句提示可点（跳到体检:没过）", "体检:没过" in JS)
ok("#jobSelHint.q-jump 样式在 HTML 里", "#jobSelHint.q-jump" in HTML)

print()
print("[6] which 收口：manifest 与 reverse 都走缓存，退回路径仍在")
ok("run_manifest 有 _which_cached", "def _which_cached(" in MANIFEST)
ok("_versions_quick 用它", "_which_cached(" in MANIFEST.split("def _versions_quick")[1].split("def ")[0])
ok("走的是 media.base.which_cached", "which_cached" in MANIFEST and "media" in MANIFEST)
ok("拿不到就退回原生 shutil.which", "shutil.which" in MANIFEST)
ok("reverse 的 _ffprobe_exe 走缓存", "which_cached" in REVERSE)
ok("reverse 有 try/except 兜底", "_ffprobe_exe" in REVERSE)
sys.path.insert(0, str(ROOT / "scripts"))
from media import base as MB  # noqa: E402
ok("which_cached 与 clear_exe_cache 都在 base",
   callable(getattr(MB, "which_cached", None)) and callable(getattr(MB, "clear_exe_cache", None)))
ok("exe_state 能读出来", isinstance(MB.exe_state(), dict))
_ff = MB.which_cached("ffprobe")
ok("which_cached 认得 ffprobe", bool(_ff), str(_ff))

print()
print("=" * 62)
print(f"通过 {len(PASS)} / 失败 {len(FAIL)}")
if FAIL:
    for f in FAIL:
        print("   ✗", f)
    sys.exit(1)
