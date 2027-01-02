# -*- coding: utf-8 -*-
"""⑨ 视频 P1 批次三开关守卫（2026-11-26）：尾帧续接 / 提交模式 / 最大在途窗口。

三开关默认全关（`video_tail_frame=False`、`video_submit_mode="auto"`、
`video_max_inflight=0`）→ 与改造前行为一字不差。此脚本锁住三件事：

  [1] 尾帧映射 `_build_tail_prev`：只串同集同场景的相邻段，跨场景/跨集不链
      （串了会穿帮），脏数据静默回落 {}。
  [2] 尾帧抽取 `_extract_tail_frame`：ffprobe 拿时长→seek 末尾抓帧；无 ffprobe
      回退 `-sseof`；无 ffmpeg / 文件不存在 / 空文件 → 静默 None 不阻断出片。
  [3] 在途窗口 `_inflight_drain`：未满立刻放行 / 满了睡到腾出 / 预算耗尽返回
      False 退化全提交 / 只数「视频」kind / 取消立刻冒泡 / 刷心跳。
  [4] 三开关的配置链路齐全：DEFAULT_CONFIG 默认值、白名单透传、前端控件与
      collectFormParams、提交模式三态分支形状（AST 锁）。

用法：python scripts/selftest_video_p1.py
"""
import ast
import json
import os
import re
import subprocess
import sys
import tempfile
import time as _real_time
from pathlib import Path

# 统一路径锚点：tests/_paths.py 按标志文件向根，测试挪到更深层级也不会断。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, SCRIPTS as HERE, WEBAPP  # noqa: E402
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # tests/（P187：让 _src 可 import）
from _src import src_of  # noqa: E402  P187：拆包后按碎片拼回原文件文本
import board                                  # noqa: E402
import board_video                        # noqa: E402
from job_runtime import _PipelineCancelled    # noqa: E402

passed = 0
failures = []


def check(cond, label, detail=""):
    global passed
    if cond:
        passed += 1
        print("  ✓ " + label)
    else:
        failures.append(label)
        print("  ✗ " + label + (("  ← " + detail) if detail else ""))


class FakeClock:
    def __init__(self, start=1000.0):
        self.t = start
        self.sleeps = []

    def time(self):
        return self.t

    def sleep(self, sec):
        self.sleeps.append(sec)
        self.t += sec

    def strftime(self, fmt):
        return _real_time.strftime(fmt)


class FakeCb:
    """替身 img_cb：records 由外部控制，list_records 只回灌进去的列表。"""

    def __init__(self, records):
        self.records = records
        self.calls = 0

    def list_records(self, run_dir):
        self.calls += 1
        return list(self.records)


def _swap_module(name, mod):
    """临时替换 sys.modules[name]，返回还原函数。"""
    old = sys.modules.get(name)
    sys.modules[name] = mod

    def restore():
        if old is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = old
    return restore


# ---------------------------------------------------------------- [1] 尾帧映射
print("\n[1] 尾帧映射 _build_tail_prev（同集同场景才串）")

BOARD = {"episodes": [
    {"ep": 1, "segments": [
        {"id": "E01-01", "sceneIndex": 1},
        {"id": "E01-02", "sceneIndex": 1},   # 同场景 → 链 E01-01
        {"id": "E01-03", "sceneIndex": 2},   # 换场景 → 不链
        {"id": "E01-04", "sceneIndex": 2},   # 链 E01-03
    ]},
    {"ep": 2, "segments": [
        {"id": "E02-01", "sceneIndex": 1},   # 跨集且场景号相同 → 绝不能链 E01-02
        {"id": "E02-02", "sceneIndex": 1},   # 链 E02-01
    ]},
]}
m = board_video._build_tail_prev(BOARD)
check(m.get("E01-02") == "E01-01", "同集同场景第二段链第一段", str(m))
check("E01-01" not in m, "场景首段不在映射（无前段）")
check(m.get("E01-03") is None, "换场景不续接（跨景会穿帮）")
check(m.get("E01-04") == "E01-03", "换场景后首段重新起链、第二段正常串")
check(m.get("E02-01") is None, "跨集即使 sceneIndex 相同也不续接")
check(m.get("E02-02") == "E02-01", "新集内正常成链")
check(len(m) == 3, "总链数=3（E01-02 / E01-04 / E02-02）", str(m))

check(board_video._build_tail_prev({}) == {}, "空 board → {}")
check(board_video._build_tail_prev(None) == {}, "非 dict → {} 不炸")
check(board_video._build_tail_prev({"episodes": [None, {"segments": [None, {"no_id": 1}]}]}) == {},
      "脏数据（None 集/段、缺 id）静默跳过")
_m_missing_scene = board_video._build_tail_prev({"episodes": [
    {"ep": 1, "segments": [{"id": "A"}, {"id": "B"}]}]})
check(_m_missing_scene.get("B") == "A", "sceneIndex 缺失时按同集同(None)处理，仍串")

# 一场景多段（>2）成链而非全指向首段
_m_chain = board_video._build_tail_prev({"episodes": [
    {"ep": 1, "segments": [{"id": f"E01-0{i}", "sceneIndex": 3} for i in (1, 2, 3, 4)]}]})
check([_m_chain.get(f"E01-0{i}") for i in (2, 3, 4)] == ["E01-01", "E01-02", "E01-03"],
      "长场景逐段成链（不是都指向首段）", str(_m_chain))

# -------------------------------------------------------------- [2] 尾帧抽取
print("\n[2] 尾帧抽取 _extract_tail_frame（稳健取末帧 / 失败静默）")

_ffmpeg = board_video.deps._find_ffmpeg()


def _make_video(path, seconds=2, color="red"):
    subprocess.run([_ffmpeg, "-y", "-f", "lavfi", "-i",
                    "color=c=%s:s=160x96:d=%s" % (color, seconds),
                    "-pix_fmt", "yuv420p", str(path)],
                   capture_output=True, text=True, timeout=120)


with tempfile.TemporaryDirectory() as td:
    tdp = Path(td)
    frames = tdp / "frames"
    frames.mkdir()

    if _ffmpeg:
        vid = tdp / "E01-01.mp4"
        _make_video(vid)
        out = board_video._extract_tail_frame(frames, "E01-01", vid)
        check(bool(out) and Path(out).exists(), "真实视频抽出末帧", str(out))
        check(Path(out).name == "tail-frame.png", "落点固定 <seg>/tail-frame.png")
        check(Path(out).stat().st_size > 0, "末帧文件非空")
        check(Path(out).parent.name == "E01-01", "落在段目录下而非 frames 根")

        # 末帧应该是纯红（取到的是画面而不是黑帧）——用 ffmpeg 读回平均色近似判断
        _probe = board_video.deps._find_ffprobe()
        if _probe:
            r = subprocess.run([_ffmpeg, "-v", "error", "-i", out, "-vf",
                                "scale=1:1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                               capture_output=True, timeout=60)
            if r.returncode == 0 and len(r.stdout) >= 3:
                rr, gg, bb = r.stdout[0], r.stdout[1], r.stdout[2]
                check(rr > 120 and gg < 100, "抽到的是真画面（红色非黑帧）",
                      "rgb=(%d,%d,%d)" % (rr, gg, bb))

        # 无 ffprobe：必须回退 -sseof 仍能抽到
        _old_probe = board_video.deps._find_ffprobe
        board_video.deps._find_ffprobe = lambda: None
        try:
            frames2 = tdp / "frames2"
            frames2.mkdir()
            out2 = board_video._extract_tail_frame(frames2, "E01-02", vid)
            check(bool(out2) and Path(out2).exists() and Path(out2).stat().st_size > 0,
                  "无 ffprobe 时回退 -sseof 仍抽到末帧", str(out2))
        finally:
            board_video.deps._find_ffprobe = _old_probe

        # 无 ffmpeg：静默 None
        _old_ff = board_video.deps._find_ffmpeg
        board_video.deps._find_ffmpeg = lambda: None
        try:
            check(board_video._extract_tail_frame(frames, "E01-03", vid) is None,
                  "无 ffmpeg → None（不阻断出片）")
        finally:
            board_video.deps._find_ffmpeg = _old_ff

    # 文件不存在 / 空文件
    check(board_video._extract_tail_frame(frames, "NOPE", tdp / "nope.mp4") is None,
          "视频文件不存在 → None")
    empty = tdp / "empty.mp4"
    empty.write_bytes(b"")
    check(board_video._extract_tail_frame(frames, "EMPTY", empty) is None,
          "空文件（0 字节）→ None 不调 ffmpeg")
    # 段子目录必须自动创建
    check((frames / "NOPE").exists() is False, "未产出时不留空目录（早期 return）")

# -------------------------------------------------------------- [3] 在途窗口
print("\n[3] 在途窗口 _inflight_drain（放行 / 阻塞 / 预算 / 取消）")


def _rec(kind, status):
    return {"kind": kind, "status": status}


def _run_drain(records, limit, budget_s=1800, poll_every=1, job_id=None,
               on_poll=None):
    """跑一次 _inflight_drain，返回 (ret, clock, 心跳次数)。"""
    clk = FakeClock()
    fake = FakeCb(records)
    restore = _swap_module("img_cb", fake)
    old_time = board_video.deps.time
    old_check = board_video.deps._check_cancelled
    old_beat = board_video.deps._beat_job
    beats = {"n": 0}

    def _beat(j):
        beats["n"] += 1

    def _chk(j, name):
        if on_poll:
            on_poll(fake)
        return None

    board_video.deps.time = clk
    board_video.deps._beat_job = _beat
    board_video.deps._check_cancelled = _chk
    try:
        ret = board_video._inflight_drain(Path("."), limit, job_id,
                                    lambda: None, budget_s=budget_s,
                                    poll_every=poll_every)
    finally:
        board_video.deps.time = old_time
        board_video.deps._check_cancelled = old_check
        board_video.deps._beat_job = old_beat
        restore()
    return ret, clk, beats["n"]


r, clk, _ = _run_drain([_rec("视频", "done")] * 3, limit=3)
check(r is True, "在途 0 < 上限 3 → 立刻放行")
check(len(clk.sleeps) == 0, "未满时一次都不睡")

r, clk, beats_n = _run_drain([_rec("视频", "processing")] * 2, limit=3)
check(r is True, "在途 2 < 上限 3 → 放行（不足上限不阻塞）")
check(len(clk.sleeps) == 0, "在途未达上限不睡")

# 满了但第 2 次轮询腾出名额
state = {"n": 0}


def _release(fake):
    state["n"] += 1
    if state["n"] >= 2:
        fake.records = [_rec("视频", "done")]


r, clk, beats_n = _run_drain([_rec("视频", "processing")] * 3, limit=3,
                             poll_every=1, job_id="j1", on_poll=_release)
check(r is True, "在途满 → 等到回落再放行")
check(len(clk.sleeps) >= 1, "满额时确实睡过（不是忙等）", str(clk.sleeps))
check(beats_n >= 1, "等待期间刷心跳（看门狗 45min 会杀静默任务）")

# 预算耗尽
r, clk, _ = _run_drain([_rec("视频", "processing")] * 5, limit=2,
                       budget_s=10, poll_every=3)
check(r is False, "预算耗尽 → 返回 False（调用方退化全量提交，不丢段）")
check(sum(clk.sleeps) >= 10, "预算耗尽前睡满预算时长", str(clk.sleeps))

# failed 也算腾出名额（不进在途）
r, clk, _ = _run_drain([_rec("视频", "failed")] * 5, limit=2)
check(r is True, "failed 段不计在途（失败即释放名额）")

# 只数视频 kind
r, clk, _ = _run_drain([_rec("图片", "processing")] * 9 + [_rec("视频", "processing")],
                       limit=2)
check(r is True, "只数 kind=视频，图片在途不算（图片 kind 名不同）")

# 图片全满不算
r, clk, _ = _run_drain([_rec("图片", "processing")] * 9, limit=2)
check(r is True, "全是在途图片 → 视频在途为 0 → 放行")

# 取消立刻冒泡
def _cancel_check(j, name):
    raise _PipelineCancelled("stop")


def _run_cancel():
    clk = FakeClock()
    fake = FakeCb([_rec("视频", "processing")] * 5)
    restore = _swap_module("img_cb", fake)
    old_time, old_check, old_beat = board_video.deps.time, board_video.deps._check_cancelled, board_video.deps._beat_job
    board_video.deps.time = clk
    board_video.deps._check_cancelled = _cancel_check
    board_video.deps._beat_job = lambda j: None
    try:
        board_video._inflight_drain(Path("."), 2, "j1", lambda: None, budget_s=999,
                             poll_every=1)
        return False
    except _PipelineCancelled:
        return True
    finally:
        board_video.deps.time, board_video.deps._check_cancelled, board_video.deps._beat_job = old_time, old_check, old_beat
        restore()


check(_run_cancel() is True, "任务取消 → 立刻冒泡 _PipelineCancelled（不死等）")

# job_id=None 时不得查取消（否则会拿到别的任务的 id）
_called = {"n": 0}


def _spy_check(j, name):
    _called["n"] += 1


def _run_no_job():
    fake = FakeCb([_rec("视频", "done")])
    restore = _swap_module("img_cb", fake)
    old_check, old_beat, old_time = board_video.deps._check_cancelled, board_video.deps._beat_job, board_video.deps.time
    board_video.deps._check_cancelled = _spy_check
    board_video.deps._beat_job = lambda j: None
    board_video.deps.time = FakeClock()
    try:
        board_video._inflight_drain(Path("."), 3, None, lambda: None)
    finally:
        board_video.deps._check_cancelled, board_video.deps._beat_job, board_video.deps.time = old_check, old_beat, old_time
        restore()


_run_no_job()
check(_called["n"] == 0, "job_id=None 不查取消（避免误用他任务标记）")

# img_cb 抛异常：退化为 0 在途 → 放行（不因读不到记录卡死）
class BoomCb:
    def list_records(self, run_dir):
        raise RuntimeError("db locked")


def _run_boom():
    restore = _swap_module("img_cb", BoomCb())
    old_time, old_beat = board_video.deps.time, board_video.deps._beat_job
    board_video.deps.time = FakeClock()
    board_video.deps._beat_job = lambda j: None
    try:
        return board_video._inflight_drain(Path("."), 2, None, lambda: None, budget_s=5)
    finally:
        board_video.deps.time, board_video.deps._beat_job = old_time, old_beat
        restore()


check(_run_boom() is True, "读记录异常 → 当 0 在途放行（不卡死任务）")

# ------------------------------------------------------------ [4] 配置链路
print("\n[4] 三开关配置链路（默认值 / 白名单 / 前端 / 分支形状）")

srv = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
check(re.search(r'"video_tail_frame"\s*:\s*False', srv) is not None,
      "DEFAULT_CONFIG video_tail_frame 默认 False")
check(re.search(r'"video_submit_mode"\s*:\s*"auto"', srv) is not None,
      "DEFAULT_CONFIG video_submit_mode 默认 auto")
check(re.search(r'"video_max_inflight"\s*:\s*0', srv) is not None,
      "DEFAULT_CONFIG video_max_inflight 默认 0")

# _PIPELINE_CFG_KEYS 白名单必须含三键（否则 cfg 到不了 ⑨）
_m = re.search(r"_PIPELINE_CFG_KEYS\s*=\s*[\[\{](.*?)[\]\}]", srv, re.S)
_keys_blob = _m.group(1) if _m else ""
for k in ("video_tail_frame", "video_submit_mode", "video_max_inflight"):
    check('"%s"' % k in _keys_blob, "_PIPELINE_CFG_KEYS 含 %s" % k)

# P187：这条原来断言 `video_tail_frame` 等三键的字面出现在 handlers_jobs.py 里，
# 但那份「请求合并白名单」早已收敛成 `_PIPELINE_CFG_KEYS`（server.py 定义、handlers_jobs
# import 后循环用，见 handlers_jobs L21/L2346/L2532 的注释：手抄表漏过 aspect_ratio）。
# 所以现在验的是**同一份白名单**：三键在 _PIPELINE_CFG_KEYS 里（上面已验），
# 且 handlers_jobs 的入站与持久化两处都用它循环 —— 只验字面在哪个文件里，验不出手抄表复发。
hj = src_of("handlers_jobs.py")
check(hj.count("for k in _PIPELINE_CFG_KEYS") >= 2,
      "handlers_jobs 入站与持久化都用 _PIPELINE_CFG_KEYS（不是手抄白名单）")

core = (ROOT / "webapp" / "static" / "core.js").read_text(encoding="utf-8")
for k in ("video_tail_frame", "video_submit_mode", "video_max_inflight"):
    # 对象字面量里既可能写成 'k': 也可能写成裸标识符 k:，两种都认
    pat = r"""(?:['"]""" + k + r"""['"]|(?<![\w])""" + k + r"""(?![\w]))\s*:"""
    check(re.search(pat, core) is not None,
          "core.js collectFormParams 提交 %s" % k)
check("videoTailFrame" in core, "core.js SWITCH_IDS 含 videoTailFrame")

html = (ROOT / "webapp" / "static" / "index.html").read_text(encoding="utf-8")
for k in ("videoTailFrame", "videoSubmitMode", "videoMaxInflight"):
    check(k in html, "index.html 有控件 %s" % k)

# 构建号两处一致（禁止漂移）
app_build = json.loads((ROOT / "webapp" / "static" / "app-build.json").read_text(encoding="utf-8"))
_mb = re.search(r"APP_BUILD\s*=\s*['\"]([^'\"]+)['\"]", core)
check(_mb is not None and _mb.group(1) == app_build.get("build"),
      "构建号两处一致", "%s vs %s" % (_mb.group(1) if _mb else "?", app_build.get("build")))

# 提交模式三态分支形状（AST 锁：防止有人删了 sync/无回调 warn 分支）
src_b = src_of("board_video.py")
check('if _submit_mode == "sync":' in src_b, "board 有 sync 强制同步分支")
check('_submit_mode not in ("auto", "sync", "async")' in src_b, "非法模式回落 auto")
check('video_submit_mode=async 但当前无网关回调' in src_b, "无回调时 async 会告警回落")
check('"--async-mode", "async"' in src_b, "异步分支附加 --async-mode async")
check('"⑨视频提交模式"' in src_b, "提交模式记步骤（报告可见）")
check('"⑨尾帧续接"' in src_b, "尾帧续接记步骤（报告可见）")
check("_inflight_drain(frames_dir.parent, _inflight_limit," in src_b,
      "rc=3 分支接入在途窗口")
check("_build_tail_prev(" in src_b, "主流程调用 _build_tail_prev（不再是内联块）")
check("if tail_frame_on:\n                _extract_tail_frame(frames_dir, seg_id, out)" in src_b,
      "异步落盘后补抽尾帧（否则异步模式永远没有尾帧）")

# 定义顺序锁：`_tail_frame_on` 必须先赋值再用于「建映射」。
# 2026-11-26 实锤过这类坑——映射块写在赋值之前，pyflakes 报 undefined name，
# 而 ⑨ 每跑必 NameError（被外层 except 吞成「⑨视频生成 error」，视频全军覆没）。
_idx_def = src_b.find('_tail_frame_on = bool(cfg.get("video_tail_frame"))')
_idx_use = src_b.find("if _tail_frame_on:")
check(0 <= _idx_def < _idx_use,
      "_tail_frame_on 先赋值后使用（防止 ⑨ 每次 NameError）",
      "def@%d use@%d" % (_idx_def, _idx_use))

# provider_gen 不接受未定义参数
_pg = (ROOT / "scripts" / "provider_gen.py").read_text(encoding="utf-8")
check('"--ref-image"' in _pg, "provider_gen 支持 --ref-image（尾帧走此参数）")

print("\n" + "=" * 60)
if failures:
    print("FAILED %d / %d" % (len(failures), passed + len(failures)))
    for f in failures:
        print("  - " + f)
    sys.exit(1)
print("ALL PASS：%d 项" % passed)
