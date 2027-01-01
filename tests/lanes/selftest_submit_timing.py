#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""提交期分段计时的折算、开关、落盘与判定（P44 / P45 / P47）。

锁住：
  [1] 段序与命名（用户等待的顺序）；
  [2] 缺时间戳时跳过该段，不猜、不摊；
  [3] 总时长 = 最晚 − 最早；只有一个时间戳时给 None；
  [4] 日志开关默认关，打开才写，且写的是一行一条 JSON；
  [5] P45：明细随任务落盘（`.submit.json`）+ 折成时间账一行；
  [6] P47：同一个位置按支路改名（cut 体检 / 口播预备 / 拆片预备），
          且「在算 / 在等」的判定由后端给出、随证据一起落盘。

跑法：PYTHONPATH=<root>\\webapp python tests\\lanes\\selftest_submit_timing.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "webapp"))

import submit_timing as ST  # noqa: E402

_ok = 0
_bad = []


def ck(cond, label):
    global _ok
    if cond:
        _ok += 1
    else:
        _bad.append(label)
        print("  ✗ %s" % label)


LABELS = [p[2] for p in ST.PAIRS]
ck(LABELS[0] == "校验支路" and LABELS[-1] == "发响应", "段序：首尾命名对")
ck("前置检查" in LABELS and "落库" in LABELS and "起线程" in LABELS, "段序：关键段都在")
ck("cut 体检" not in LABELS, "通用段表里不再写死某条支路的名字")
ck(len(set(LABELS)) == len(LABELS), "段名不重复（不然日志里会互相覆盖）")
ck(len(LABELS) == 11, "十一段（P48 把校验支路拆成「校验支路 + 语音探测」）")
ck("语音探测" in LABELS and LABELS.index("语音探测") == LABELS.index("校验支路") + 1,
   "语音探测紧跟在校验支路之后（用户等待的顺序）")

base = 1000.0
full = {"t_req": base, "t_lane": base + 0.010, "t_voice": base + 0.012, "t_dir": base + 0.030,
        "t_cfg": base + 0.060, "t_create": base + 0.070, "t_precheck": base + 0.400,
        "t_lock": base + 0.401, "t_presave": base + 0.450, "t_saved": base + 0.520,
        "t_thread": base + 0.521}
end = base + 0.600
ms = ST.breakdown(full, end=end)
ck(list(ms.keys()) == LABELS, "全部时间戳齐全时按顺序输出全部段")
ck(ms["校验支路"] == 10.0, "校验支路 = 10ms")
ck(ms["前置检查"] == 330.0, "不传支路时用通用名「前置检查」")
ck(ms["锁内查重与参数"] == 49.0, "锁内查重与参数 = 49ms")
ck(ms["落库"] == 70.0, "落库 = 70ms")
ck(ms["起线程"] == 1.0, "起线程 = 1ms")
ck(ms["发响应"] == 79.0, "发响应 = 79ms")
ck(abs(sum(ms.values()) - 600.0) < 0.01, "各段之和 = 总时长（不重不漏）")
ck(ST.total_ms(full, end=end) == 600.0, "total_ms = 最晚 − 最早")

part = {"t_req": base, "t_lane": base + 0.010, "t_cfg": base + 0.030, "t_thread": base + 0.040}
pm = ST.breakdown(part, end=base + 0.050)
ck(list(pm.keys()) == ["校验支路", "发响应"], "缺中间时间戳时只输出能算的段")
ck("目录与占用" not in pm and "落库" not in pm, "缺的段不编")
ck(ST.total_ms({"t_req": base}) is None, "只有一个时间戳时总时长为 None")
ck(ST.breakdown({}) == {}, "空字典 → 空结果")
ck(ST.breakdown(None, end=end) == {}, "None 也不炸")

# ── P47：同一位置按支路改名 ────────────────────────────────────────
ck(ST.label_for("前置检查", "cut") == "cut 体检", "cut 上这一段叫「cut 体检」")
ck(ST.label_for("前置检查", "talk") == "口播预备", "talk 上叫「口播预备」")
ck(ST.label_for("前置检查", "reverse") == "拆片预备", "reverse 上叫「拆片预备」")
ck(ST.label_for("前置检查", "") == "前置检查", "不传支路时回落到通用名")
ck(ST.label_for("前置检查", "persona") == "前置检查", "没登记的支路不胡乱改名")
ck(ST.label_for("落库", "talk") == "落库", "只改各支路确实不同的那一段")
cut_ms = ST.breakdown(full, end=end, lane="cut")
talk_ms = ST.breakdown(full, end=end, lane="talk")
rev_ms = ST.breakdown(full, end=end, lane="reverse")
ck("cut 体检" in cut_ms and "前置检查" not in cut_ms, "cut 分段里没有通用名残留")
ck("口播预备" in talk_ms and "拆片预备" not in talk_ms, "talk 只出现自己的名字")
ck("拆片预备" in rev_ms and "口播预备" not in rev_ms, "reverse 只出现自己的名字")
ck(list(cut_ms.values()) == list(talk_ms.values()),
   "改名只动标签，不动毫秒（三条支路的账要能横比）")
ck(list(cut_ms.keys()) == [ST.label_for(k, "cut") for k in LABELS], "改名后段序不变")
ck(cut_ms["cut 体检"] == 330.0, "改名的段仍是同一笔时长")

os.environ.pop("SHUOHAO_SUBMIT_TIMING", None)
os.environ.pop("LANES_TIMING", None)
ck(ST.enabled() is False, "默认关闭")
ck(ST.mark("j", {"校验支路": 1.0}) is False, "关闭时不写日志")

tmp = Path(tempfile.mkdtemp(prefix="p47_submit_"))
ST.LOG_PATH = tmp / "submit.log"
os.environ["SHUOHAO_SUBMIT_TIMING"] = "1"
ck(ST.enabled() is True, "打开开关后 enabled")
ck(ST.mark("j-1", cut_ms, total=600.0, lane="cut") is True, "打开后写入成功")
os.environ.pop("SHUOHAO_SUBMIT_TIMING", None)
os.environ["LANES_TIMING"] = "1"
ck(ST.mark("j-2", {"落库": 12.0}, total=13.0, lane="talk") is True, "LANES_TIMING 也能打开")
os.environ.pop("LANES_TIMING", None)

lines = [x for x in ST.LOG_PATH.read_text(encoding="utf-8").splitlines() if x.strip()]
ck(len(lines) == 2, "两行两条记录")
rec1 = json.loads(lines[0])
ck(rec1["jid"] == "j-1" and rec1["lane"] == "cut", "第一行 jid/lane 正确")
ck(rec1["total_ms"] == 600.0, "第一行总时长写入")
ck(rec1["ms"]["cut 体检"] == 330.0, "第一行分段完整（支路名）")
rec2 = json.loads(lines[1])
ck(rec2["ms"] == {"落库": 12.0}, "第二行只带一个段")
ck("cpu_ms" not in rec2, "没给 CPU 分段时不写 cpu_ms 键（不编 0）")
ck(isinstance(rec1["at"], str) and len(rec1["at"]) >= 8, "带人类可读时间戳")

# ── 墙钟 vs 本线程 CPU：区分「在算」与「在等」 ─────────────────────
cpu = {"t_req": 5.0, "t_lane": 5.002, "t_voice": 5.0024, "t_dir": 5.004,
       "t_cfg": 5.006, "t_create": 5.007, "t_precheck": 5.010,
       "t_lock": 5.011, "t_presave": 5.013, "t_saved": 5.020,
       "t_thread": 5.0205}
cms = ST.breakdown_cpu(cpu, end=5.021)
ck(list(cms.keys()) == LABELS, "CPU 分段与墙钟分段同一套段名、同一顺序")
ck(cms["前置检查"] == 3.0, "前置检查 CPU 3ms（而墙钟 330ms → 在等 ffprobe）")
ck(cms["落库"] == 7.0, "落库 CPU 7ms")
ck(ST.breakdown_cpu({}) == {}, "CPU 空字典 → 空结果")
ck(ST.breakdown_cpu(None, end=5.0) == {}, "CPU None 也不炸")
ck(ST.breakdown_cpu({"t_req": 5.0}) == {}, "只有一个 CPU 戳时不出段")
_pm2 = ST.breakdown_cpu({"t_req": 5.0, "t_lane": 5.001, "t_thread": 5.002}, end=5.003)
ck(list(_pm2.keys()) == ["校验支路", "发响应"], "CPU 缺项也只输出能算的段")
ck(ST.breakdown_cpu(cpu, end=5.021, lane="talk")["口播预备"] == 3.0,
   "CPU 分段同样按支路改名（墙钟与 CPU 不许张冠李戴）")

os.environ["SHUOHAO_SUBMIT_TIMING"] = "1"
ck(ST.mark("j-3", {"落库": 7.0}, total=8.0, cpu_ms=cms) is True, "带 CPU 分段的记录能写")
os.environ.pop("SHUOHAO_SUBMIT_TIMING", None)
rec3 = json.loads([x for x in ST.LOG_PATH.read_text(encoding="utf-8").splitlines() if x.strip()][-1])
ck(rec3.get("cpu_ms", {}).get("前置检查") == 3.0, "cpu_ms 原样落盘")
ck(rec3["ms"] == {"落库": 7.0}, "同一行的墙钟分段不受影响")

# ── P45：明细随任务落盘 + 折成时间账的一行 ──────────────────────────
ck(ST.SUBMIT_FILE == ".submit.json", "落盘文件名固定为 .submit.json")
ck(set(LABELS) <= set(ST.SHORT), "每个通用段都有短名（时间账一行放得下）")
for _ln, _lab in [("cut", "cut 体检"), ("talk", "口播预备"), ("reverse", "拆片预备")]:
    ck(_lab in ST.SHORT, "%s 的支路名也有短名" % _ln)
_short_by_lane = {ln: [ST.SHORT[ST.label_for(k, ln)] for k in LABELS] for ln in ("cut", "talk", "reverse", "")}
ck(all(len(set(v)) == len(v) for v in _short_by_lane.values()),
   "同一支路内短名不重复（一行里不会出现两个同名段）")

run_dir = tmp / "run-demo"
rep = ST.record(run_dir, "j-9", full, cpu, end=end, end_cpu=5.021, lane="cut")
ck(rep.get("jid") == "j-9" and rep.get("lane") == "cut", "record 返回带 jid/lane")
ck((run_dir / ST.SUBMIT_FILE).is_file(), "record 在产出目录写了 .submit.json")
saved = json.loads((run_dir / ST.SUBMIT_FILE).read_text(encoding="utf-8"))
ck(saved["ms"] == cut_ms, "落盘的墙钟分段按支路命名，与 breakdown 完全一致")
ck(saved["total_ms"] == 600.0, "落盘总时长与墙钟一致")
ck(saved["cpu_ms"]["cut 体检"] == 3.0, "落盘带 CPU 分段（同样按支路命名）")
ck(not list(run_dir.glob("*.tmp")), "原子写：不留 .tmp 残片")
ck(ST.record("", "j", full, end=end) == {}, "没有产出目录时不写、不炸")
ck(ST.record(tmp / "nodir" / "x", "j", {"t_req": 1.0}) == {}, "只有一个戳时不编段也不写坏文件")

rd = ST.read_record(run_dir)
ck(rd.get("jid") == "j-9", "read_record 读回同一条")
ck(ST.read_record(tmp / "missing") == {}, "读不到时返回空 dict")
(run_dir / "bad.json").write_text("{oops", encoding="utf-8")
ck(ST.read_record(run_dir) != {}, "坏文件不影响已写好的 .submit.json")

ck(ST.brief({"ms": ms}) == "前置 330ms / 其余 270ms", "brief 只列 ≥100ms 的段，剩下的按差值折成「其余」")
ck(ST.brief({"ms": cut_ms}) == "体检 330ms / 其余 270ms", "brief 对支路名也用对应短名")
ck(ST.brief({"ms": {"落库": 1.3, "cut 体检": 8.8}}) == "体检 9ms / 落库 1ms",
   "全部低于阈值时也给出前几名（不是空话）")
ck("其余" in ST.brief({"ms": {"cut 体检": 900.0, "落库": 400.0, "发响应": 400.0, "校验支路": 400.0}}),
   "超出 max_parts 的部分折成「其余」")
ck(ST.brief({}) == "" and ST.brief(None) == "", "没有分段时 brief 为空串")

# ── P47：判定搬到后端，随证据一起落盘 ──────────────────────────────
ck(ST.VERDICT_MIN_MS == 30.0, "判定阈值 30ms 是后端口径（前端不再自定）")
ck(ST.verdict_of(1.2, 1.2) == "—", "太小不贴标签")
ck(ST.verdict_of(29.9, 29.9) == "—", "刚好不到阈值仍是「—」")
ck(ST.verdict_of(330.0, 3.0) == "在等 · CPU 1%", "CPU 远低于墙钟 → 在等")
ck(ST.verdict_of(100.0, 39.0) == "在等 · CPU 39%", "不到 40% 算在等")
ck(ST.verdict_of(100.0, 40.0) == "半算半等 · CPU 40%", "正好 40% 归到半算半等（边界只归一侧）")
ck(ST.verdict_of(100.0, 60.0) == "半算半等 · CPU 60%", "中间段 → 半算半等")
ck(ST.verdict_of(100.0, 80.0) == "在算", "80% 边界算在算")
ck(ST.verdict_of(100.0, 120.0) == "在算", "CPU 超过墙钟（多线程/GIL 抖动）也不出负数")
ck(ST.verdict_of(500.0, None) == "在等 · CPU 0%", "没有 CPU 戳时按 0 处理，不炸")

segs = ST.segments(full, cpu, end=end, end_cpu=5.021, lane="cut")
ck(len(segs) == 11 and [s["key"] for s in segs] == list(cut_ms.keys()), "segments 十一段、顺序与分段一致")
ck(abs(sum(float(s["share"]) for s in segs) - 100.0) < 0.6, "占比之和 ≈ 100%")
ck(all({"key", "label", "short", "ms", "cpu_ms", "share", "verdict"} <= set(s) for s in segs),
   "每段字段齐全（页面够画条 + 画表）")
_s_seg = [s for s in segs if s["key"] == "cut 体检"][0]
ck(_s_seg["ms"] == 330.0 and _s_seg["cpu_ms"] == 3.0, "体检段墙钟/CPU 各自对位")
ck(_s_seg["short"] == "体检" and _s_seg["share"] == 55.0, "体检段短名与占比正确（330/600）")
ck(_s_seg["verdict"].startswith("在等"), "体检段判定 = 在等")
ck([s for s in segs if s["key"] == "起线程"][0]["verdict"] == "—", "1ms 的段判定是「—」")
ck("口播预备" in [s["key"] for s in ST.segments(full, cpu, end=end, end_cpu=5.021, lane="talk")],
   "segments 也按支路改名")
ck(ST.segments({}) == [], "没有时间戳 → 空数组")
ck(all(s["verdict"] == "" for s in ST.segments(full, None, end=end, lane="cut")),
   "没有 CPU 证据时不给判定（宁可空着也不猜）")

ck(isinstance(saved.get("segments"), list) and len(saved["segments"]) == 11,
   "落盘文件带十一个段（页面不用再自己算）")
ck(saved["segments"] == segs, "落盘 segments 与 segments() 完全一致（前端拿到的就是这份结论）")
# 第 5 段是「前置检查」（下标 0 起：校验/语音/目录/配置/组装/前置）
ck(saved["segments"][5]["key"] == "cut 体检" and saved["segments"][5]["verdict"].startswith("在等"),
   "落盘里的判定可读（不是布尔），且落在体检那一段")

# P48：拆出来的「语音探测」要能各自成立，且没打这个戳的支路不会编一个 0 出来冒充证据
ck(ms["语音探测"] == 2.0, "语音探测 = 2ms（与校验支路分开计）")
ck(ms["校验支路"] == 10.0, "校验支路仍只算 registry 那两行检查")
_no_voice = dict(full)
_no_voice.pop("t_voice")
ck("语音探测" not in ST.breakdown(_no_voice, end=end), "没有 t_voice 时不编语音探测")
ck("目录与占用" not in ST.breakdown(_no_voice, end=end),
   "t_voice 也缺时「目录与占用」没有起点，就不出这一段（不猜）")
_seg_v = [s for s in segs if s["key"] == "语音探测"][0]
ck(_seg_v["short"] == "语音", "语音探测的短名是「语音」")

print("\n── P49：预热快照随任务落盘 ──────────────────────────")
# 一条任务是冷跑的、还是启动时已预热过，属于**那一进程**的事实。只问当前进程会张冠李戴
# （服务重启后当前进程预热过了，再去解释十分钟前冷跑的那条，就会说出「只花 1ms」）。
_wd = tmp / "run-warm"
_w = {"state": "done", "at": "2026-12-22 19:02:20", "ms": 2229.0, "voice_ms": 1512.6,
      "voice": {"talk_ms": 28.1, "probe_ms": 1484.5, "ok": True, "msg": "edge_tts 7.4.2"}}
_rep_w = ST.record(_wd, "j-w", full, cpu, end=end, end_cpu=5.021, lane="talk", warm=_w)
_saved_w = json.loads((_wd / ST.SUBMIT_FILE).read_text(encoding="utf-8"))
ck(_saved_w.get("warm") == _w, "带 warm 时原样落盘（state / at / voice_ms / voice 都在）")
ck(_rep_w.get("warm") == _w, "record 返回值里也带 warm（调用方不用再读文件）")
_rep_n = ST.record(_wd, "j-w2", full, cpu, end=end, end_cpu=5.021, lane="talk")
ck("warm" not in json.loads((_wd / ST.SUBMIT_FILE).read_text(encoding="utf-8")),
   "不给 warm 时不写这个键（不伪造一份「没预热」）")
ST.record(_wd, "j-w3", full, cpu, end=end, end_cpu=5.021, lane="talk", warm={"voice_ms": 1.0})
ck("warm" not in json.loads((_wd / ST.SUBMIT_FILE).read_text(encoding="utf-8")),
   "warm 里没有 state 就整条丢掉（宁可没有，也不写半份）")
ck(ST.read_record(_wd).get("segments") and len(ST.read_record(_wd)["segments"]) == 11,
   "带 warm 落盘不影响十一段明细")

print("\n%d 项通过 / %d 项失败" % (_ok, len(_bad)))
if _bad:
    sys.exit(1)
