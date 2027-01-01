#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""P42 单测：boot 计时器 / 时间账摊开 / 预热状态 / run.json 环境快照缓存。

不碰真 git、不跑 ffmpeg：环境快照那部分把 `_cache_path` 换到临时目录，
重的那半（env_full）用假的替身，只验"冷→便宜、热→缓存、缺的标 env_pending、
后台补全后回填同一份 run.json"这套约定。

跑法：PYTHONPATH=<root>\scripts;<root>\webapp python tests\lanes\selftest_boot.py
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "webapp"))

from lanes import boot as B          # noqa: E402
import run_manifest as RM            # noqa: E402

_ok = 0
_bad = []


def ck(cond, label):
    global _ok
    if cond:
        _ok += 1
    else:
        _bad.append(label)
        print("  ✗ %s" % label)


# ── 1. BootTrace：同名累加、dump/read 往返 ───────────────────────────
tmp = Path(tempfile.mkdtemp(prefix="p42boot_"))
tr = B.BootTrace(job_start=time.time() - 2.0, entry=time.time())
tr._t -= 0.30                       # 伪造：上一段（dirs）花了 0.3s
tr.lap("dirs")
tr._t -= 0.05
tr.lap("dirs")                      # 同名再记一次，应该累加
tr._t -= 0.02
tr.lap("manifest")
d = tr.dump(tmp, lane="cut", job_id="p42t")
ck(round(d["phases_ms"]["dirs"]) == 350, "dirs 同名累加 = 350ms")
ck(round(d["phases_ms"]["manifest"]) == 20, "manifest = 20ms")
ck(abs(d["pre_entry_ms"] - 2000) < 50, "pre_entry_ms ≈ 2000")
ck(d["pre_marks_ms"] == {}, "无 marks 时 pre_marks_ms 为空")
back = B.read_boot(tmp)
ck(back.get("phases_ms", {}).get("manifest") == d["phases_ms"]["manifest"], "read_boot 往返一致")
ck(B.read_boot(tmp / "nope") == {}, "无目录 read_boot = {}")
ck(back.get("lane") == "cut" and back.get("job_id") == "p42t", "dump 带上的 extra 保留")

# ── 2. breakdown：把 pre_entry 摊成子项 ──────────────────────────────
line = B.breakdown(back, 3.0)
ck(("建目录 0.3s" in line) or ("建目录 0.4s" in line), "breakdown 含建目录（0.35s 舍入）")
ck("写 run 身份证 0.0s" not in line, "0.0s 的子项不展示")
ck("取任务前 2.0s" in line, "无 marks 时回落到取任务前 2.0s")

marks_boot = dict(back)
marks_boot["pre_marks_ms"] = {"thread_start": 400.0, "queue_wait": 1200.0, "cfg": 380.0}
line2 = B.breakdown(marks_boot, 3.0)
ck("起线程 0.4s" in line2, "marks: 起线程")
ck("排队等名额 1.2s" in line2, "marks: 排队等名额")
ck("参数快照 0.4s" in line2, "marks: 参数快照")
ck("取任务前" not in line2, "marks 齐全时不再输出笼统的取任务前")
short = dict(back)
short["pre_marks_ms"] = {"thread_start": 100.0, "queue_wait": 1200.0, "cfg": 0.0}
l3 = B.breakdown(short, 3.0)
ck("起线程" not in l3, "<0.1s 的子项不刷屏")
ck("其它 0.7s" in l3, "剩下没归属的算其它 0.7s")

ck(B.breakdown({}, 3.0) == "", "没 trace 文件时不出子项")
ck(B.breakdown({"phases_ms": {}}, 3.0) == "", "空 phases 时不出子项")
nopre = {"phases_ms": {"dirs": 2000.0}, "from_entry_ms": 2000.0}
ck("取任务前 1.0s" in B.breakdown(nopre, 3.0), "无 pre_entry 时用整秒差值倒推")
ck("取整" in B.breakdown({"phases_ms": {"dirs": 4000.0}, "from_entry_ms": 4000.0}, 3.0),
   "子项比整秒大时点明取整")

# ── 3. pre_marks 换算：缺项不编、时间戳乱序不倒挂 ────────────────────
base = time.time()
tr2 = B.BootTrace(job_start=base, entry=base + 0.5,
                  marks={"t_entry": base + 0.1, "t_slot": base + 0.3, "t_call": base + 0.45})
pm = tr2._pre_marks_ms()
ck(round(pm["thread_start"]) == 100, "thread_start = t_entry - job_start = 100ms")
ck(round(pm["queue_wait"]) == 200, "queue_wait = 200ms")
ck(round(pm["cfg"]) == 150, "cfg = 150ms")
ck(round(tr2.pre_entry_ms) == 500, "pre_entry = 500ms")
tr3 = B.BootTrace(job_start=None, entry=base, marks={"t_slot": base})
ck(tr3._pre_marks_ms() == {}, "没有 job_start/t_entry 时一分不算")
ck(tr3.pre_entry_ms is None, "没有 job_start 时 pre_entry 为 None")

# 三段式（P43）：建任务+落库 / 起线程 / 线程起步，加起来必须等于 pre_entry
tr4 = B.BootTrace(job_start=base, entry=base + 2.0,
                  marks={"t_create": base, "t_saved": base + 0.8,
                         "t_thread": base + 0.9, "t_entry": base + 2.0})
pm4 = tr4._pre_marks_ms()
ck(round(pm4["task_to_saved"]) == 800, "task_to_saved = 800ms")
ck(round(pm4["save_to_thread"]) == 100, "save_to_thread = 100ms")
ck(round(pm4["thread_to_entry"]) == 1100, "thread_to_entry = 1100ms")
ck("thread_start" not in pm4, "三段式下不再输出笼统的 thread_start")
ck(abs(sum(pm4.values()) - tr4.pre_entry_ms) < 1.0, "三段之和 = pre_entry")
l4 = B.breakdown(dict(back, pre_entry_ms=tr4.pre_entry_ms, pre_marks_ms=pm4), 3.0)
ck("建任务+落库 0.8s" in l4 and "线程起步 1.1s" in l4, "时间账摊出建任务/线程起步")
tr5 = B.BootTrace(job_start=base, entry=base + 1.0,
                  marks={"t_create": base, "t_thread": base + 0.2, "t_entry": base + 1.0})
ck("task_to_saved" not in tr5._pre_marks_ms(), "没给 t_saved 时不编落库耗时")

# 再细一层：参数查重 / 落库入列（P43 第二次细分）
tr6 = B.BootTrace(job_start=base, entry=base + 2.0,
                  marks={"t_create": base, "t_presave": base + 0.6, "t_saved": base + 0.8,
                         "t_thread": base + 0.9, "t_entry": base + 2.0})
pm6 = tr6._pre_marks_ms()
ck(round(pm6.get("task_to_presave", 0)) == 600, "task_to_presave = 600ms")
ck(round(pm6.get("presave_to_saved", 0)) == 200, "presave_to_saved = 200ms")
ck("task_to_saved" not in pm6, "给了 t_presave 就不再输出合并项，避免重复计数")
ck(abs(sum(pm6.values()) - tr6.pre_entry_ms) < 1.0, "细分后各项之和仍 = pre_entry")
l6 = B.breakdown(dict(back, pre_entry_ms=tr6.pre_entry_ms, pre_marks_ms=pm6), 3.0)
ck("参数与查重 0.6s" in l6 and "落库入列 0.2s" in l6, "时间账摊出参数查重/落库")

# ── 3b. P45：有提交期明细（.submit.json）时优先用它 ───────────────────
sub = {"total_ms": 1082.9, "ms": {"cut 体检": 916.9, "落库": 139.6, "锁内查重与参数": 15.9,
                                  "目录与占用": 6.2, "发响应": 3.5}}
l7 = B.breakdown(dict(back, pre_entry_ms=1091.9, pre_marks_ms=pm6), 3.0, submit=sub)
ck("提交期 1.1s" in l7, "有提交期明细时先写总时长")
ck("体检 917ms" in l7 and "落库 140ms" in l7, "摊出体检/落库两个真凶")
ck("参数与查重" not in l7, "有了细口径就不再同时显示三段粗口径（同一段不说两遍）")
ck("取任务前其它" not in l7, "两份证据只差 9ms（<0.3s）时不硬造一句「其它」")

l8 = B.breakdown(dict(back, pre_entry_ms=2000.0, pre_marks_ms=pm6), 3.0, submit=sub)
ck("取任务前其它 0.9s" in l8, "提交期只覆盖了 1.1s 时，剩下的 0.9s 如实标出来")

l9 = B.breakdown(dict(back, pre_entry_ms=1091.9, pre_marks_ms=pm6), 3.0,
                 submit={"total_ms": None, "ms": {}})
ck("参数与查重 0.6s" in l9, "提交期明细为空时退回三段式（不是什么都不显示）")
l10 = B.breakdown(dict(back, pre_entry_ms=1091.9, pre_marks_ms=pm6), 3.0, submit={})
ck(l10 == l6, "没给 submit 时与 P44 的输出逐字一致（不改变旧口径）")


# ── 4. 预热状态：返回副本、quick 模式不碰 ffmpeg ─────────────────────
st = B.warm_state()
ck(set(st) >= {"state", "ms", "detail"}, "warm_state 有 state/ms/detail")
st["state"] = "tampered"
ck(B.warm_state()["state"] != "tampered", "warm_state 返回副本")
q = B.warm_once(quick=True)
ck(q["state"] in ("done", "fail"), "quick 预热有终态")
ck("probe_ms" not in (q.get("detail") or {}), "quick 不跑 ffprobe")
ck(q["ms"] >= 0, "quick 记了耗时")

# ── 5. run.json 环境快照：冷 / 半张 / 全张 三态 ──────────────────────
cache_dir = Path(tempfile.mkdtemp(prefix="p42cache_"))
RM._cache_path = lambda: (cache_dir / RM.ENV_CACHE_NAME)   # 换到临时目录，别动真缓存
fill_done = {"n": 0}


def fake_full():
    fill_done["n"] += 1
    # P147 补：这里原来立刻返回，于是「缓存只剩半张」那一步刚写下去，
    # 后台补全线程就已经把缓存补满、连带把 run.json 换成全张了（机器慢的时候
    # 才偶发，P147 第二轮就挂在 KeyError: 'env_pending'）。慢 0.4 秒，
    # 保证"第二条仍读半张"这件事一定发生在补全之前。
    time.sleep(0.4)
    return {"git": {"commit": "deadbeef", "branch": "main", "dirty": True, "changed_files": 3},
            "versions": {"python": "3.13", "platform": "test", "ffmpeg": "6.1", "node": "20"},
            "profiles": {"count": 1}, "skills": {"a.md": "sha"}}
RM.env_full = fake_full

out = Path(tempfile.mkdtemp(prefix="p42run_"))
cfg = {"seed": 7, "stage_plan": ["x"]}
t0 = time.time()
p1 = RM.write_initial_manifest(out, cfg, "j1", ["x"])
ms1 = (time.time() - t0) * 1000.0
m1 = json.loads(Path(p1).read_text(encoding="utf-8"))
ck(m1["env_source"] == "quick", "冷启动第一条走 quick")
ck(m1["env_pending"] == RM.ENV_PENDING, "冷启动标出全部缺口")
ck(m1["skills"] == {}, "冷启动 skills 先空着，不假装拍过")
ck(m1["config"].get("seed") == 7, "config 仍然照写")
ck(m1["job_id"] == "j1" and m1["stage_plan"] == ["x"], "job_id/stage_plan 不变")
print("  冷启动 write_initial_manifest = %.1fms" % ms1)

p2 = RM.write_initial_manifest(out, cfg, "j1", ["x"])
m2 = json.loads(Path(p2).read_text(encoding="utf-8"))
ck(m2 == m1 or m2.get("created_at") == m1["created_at"], "run.json 已存在时不重写（沿用同一份）")

out2 = out.parent / (out.name + "_b")
out2.mkdir(exist_ok=True)
# 手工把缓存退回到"只有便宜那半张"，否则后台补全可能已经把缓存拍全了（时快时慢）
RM._cache_path().write_text(json.dumps(
    {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "at_epoch": time.time(),
     "git": {"commit": "", "branch": ""}, "versions": {}, "skills": {},
     "env_pending": list(RM.ENV_PENDING)}, ensure_ascii=False), encoding="utf-8")
m2b = json.loads(Path(RM.write_initial_manifest(out2, cfg, "j2", [])).read_text(encoding="utf-8"))
ck(m2b["env_pending"] == RM.ENV_PENDING, "缓存里只是半张时，第二条仍标缺口")

deadline = time.time() + 20
while time.time() < deadline:
    got = json.loads((out2 / "run.json").read_text(encoding="utf-8"))
    if got.get("env_source") == "full":
        break
    time.sleep(0.1)
ck(got.get("env_source") == "full", "后台补全回填 env_source=full")
ck("env_pending" not in got, "补全后 env_pending 被摘掉")
ck(got["skills"] == {"a.md": "sha"} and got["git"]["dirty"] is True, "补齐 skills 与 git.status")
ck(got["usage"] is None and got["artifacts"] == m1["artifacts"], "回填不动 usage/artifacts")
ck(fill_done["n"] >= 1, "env_full 被调用过")

cache = json.loads(RM._cache_path().read_text(encoding="utf-8"))
ck("env_pending" not in cache, "补全后的缓存不再标缺口")
ck(cache["skills"] == {"a.md": "sha"}, "缓存里存了 skills")

out3 = out.parent / (out.name + "_c")
out3.mkdir(exist_ok=True)
m3 = json.loads(Path(RM.write_initial_manifest(out3, cfg, "j3", [])).read_text(encoding="utf-8"))
ck(m3["env_source"] == "cache", "缓存拍全后第三条直接吃缓存")
ck(m3["skills"] == {"a.md": "sha"} and "env_pending" not in m3, "吃缓存时 skills 齐全、无缺口")
ck(RM.prime_env_cache() == "cache-hit", "缓存新鲜时 prime 不重复拍")
cache["at_epoch"] = time.time() - RM.ENV_TTL - 5
RM._cache_path().write_text(json.dumps(cache), encoding="utf-8")
ck(RM._read_env_cache() is None, "过期缓存读不出来")
ck(RM.prime_env_cache() == "quick+background", "过期后 prime 先写半张再后台补")

bad = json.loads(Path(RM.write_initial_manifest(out3, cfg, "j4", [])).read_text(encoding="utf-8"))
ck(bad["job_id"] == "j3", "已有 run.json 不会被后来的 job 覆盖")

print("\n── P48：语音探测进预热 ──────────────────────────────")
# 口播提交前要 import voice_track + edge_tts（冷的时候 1.2–13s），这一步挪到服务启动，
# 之后每条 talk 提交就不用再替它买单。预热失败不许影响服务。
ms1, det1 = B.warm_voice()
ck(isinstance(ms1, (int, float)) and ms1 >= 0, "warm_voice 返回毫秒数")
ck("talk_ms" in det1 and "probe_ms" in det1, "分段记录：导入 talk / 语音探测各多少毫秒")
ck(det1.get("ok") is True, "本机 edge-tts 可用（不可用也只是记 err，不抛）")
ck("err" not in det1, "成功时不写 err")
ms2, det2 = B.warm_voice()
ck(ms2 <= ms1 and det2.get("ok") is True, "第二次更便宜（模块已导入、探测已缓存）")

st = B.warm_once(quick=True)
ck(st.get("state") == "done", "quick 预热不碰 ffmpeg 也能 done")
ck("voice_ms" in (st.get("detail") or {}), "预热明细里带 voice_ms")
ck(isinstance(((st.get("detail") or {}).get("voice") or {}).get("probe_ms"), (int, float)),
   "预热明细里带语音探测的分段")

# 语音模块不可用时，warm_voice 也必须返回而不是抛（服务启动不能被它带崩）
_real = B.warm_voice
def _boom():
    raise ImportError("模拟没有 edge_tts")
B.warm_voice = _boom
try:
    B.warm_once(quick=True)
    ok_swallow = True
except Exception:
    ok_swallow = False
finally:
    B.warm_voice = _real
ck(ok_swallow, "预热里语音探测炸了也不许把服务启动带崩")

print("\n── P49：预热快照（跟着任务走的那份证据） ─────────────")
# 为什么要落盘：一条任务是冷是热属于那一进程的事实。服务重启后当前进程预热过了，
# 再去解释十分钟前冷跑的那条提交，就会说出「已预热，只花 1ms」——而它明明是 941ms。
B.warm_once(quick=True)
snap = B.warm_snapshot()
ck(snap.get("state") in ("done", "fail"), "快照带 state（本机这次是 done）")
ck(isinstance(snap.get("ms"), (int, float)) and snap["ms"] >= 0,
   "快照带预热总毫秒（同一进程第二次预热可以是 0，不编一个正数）")
ck(isinstance(snap.get("voice_ms"), (int, float)) and snap["voice_ms"] >= 0,
   "快照带语音那一段的毫秒（同上，可以为 0）")
ck(isinstance(snap.get("voice"), dict)
   and isinstance(snap["voice"].get("probe_ms"), (int, float)),
   "快照带 voice 分段（导入 talk / 探测各多少）")
ck("detail" not in snap and "err" not in snap,
   "快照不带整块 detail（也不把空 err 写进去），够页面用即可")

# 失败时要把原因带上：否则页面上只能看到「预热失败」，问不了「为什么」
_old = dict(B._WARM)
B._WARM.update({"state": "fail", "ms": 31.0, "at": "2026-12-22 19:00:00",
                "err": "edge_tts 装不上", "detail": {"voice_ms": 12.0,
                "voice": {"talk_ms": 9.0, "probe_ms": 3.0, "ok": False, "msg": "缺包"}}})
_sf = B.warm_snapshot()
ck(_sf.get("state") == "fail" and _sf.get("err") == "edge_tts 装不上",
   "失败快照带 err（页面上能说清为什么）")
ck(_sf.get("voice_ms") == 12.0 and _sf["voice"]["ok"] is False,
   "失败时也保留已经量到的分段（不整块丢掉）")
B._WARM.clear()
B._WARM.update(_old)
ck(B.warm_snapshot().get("state") == snap.get("state"), "快照取的是副本，改它不会改到进程状态")
_s2 = B.warm_snapshot()
_s2["state"] = "改不回去"
ck(B.warm_state().get("state") != "改不回去", "改快照不影响 warm_state 本体")

print("\n── P50：图板大件（numpy / PIL）也进预热 ──────────────")
# 依据：P49 盘点出 numpy 389ms + PIL 118ms，预热跑完仍没导入，于是每个口播任务
# 第一次走到 T4 图板渲染都要现付一次。quick 的定义是"不跑外部进程"，导入不算破例。
_rms, _rdet = B.warm_render()
ck(isinstance(_rms, (int, float)) and _rms >= 0, "warm_render 返回毫秒数")
ck(_rdet.get("ok") is True, "本机 numpy / PIL 都可用")
ck("numpy_ms" in _rdet and "pil_ms" in _rdet, "分开记 numpy / PIL 各多少毫秒")
ck(isinstance((_rdet.get("versions") or {}).get("PIL"), str), "记下版本号（排查环境差异用）")
_st5 = B.warm_once(quick=True)
ck("render_ms" in (_st5.get("detail") or {}), "quick 预热明细里带 render_ms")
ck(isinstance(((_st5.get("detail") or {}).get("render") or {}).get("pil_ms"), (int, float)),
   "quick 预热明细里带 PIL 分段")
ck("numpy" in __import__("sys").modules and "PIL.Image" in __import__("sys").modules,
   "预热跑完 numpy / PIL 已经在进程里（口播首段不用再付）")
ck(B.warm_snapshot().get("render_ms") is not None, "快照里也带 render_ms（页面能显示图板那笔）")

print("\n%d 项通过 / %d 项失败" % (_ok, len(_bad)))
if _bad:
    for b in _bad:
        print("  - %s" % b)
    sys.exit(1)
