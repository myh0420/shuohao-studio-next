#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⑤剧本时长闭环护栏回归自测。

背景（2026-11-17）：一次真实 run 里，⑤剧本阶段的时长闭环把第 1 集从
「超上限 73.8 秒」修成了「欠 2.7 秒」——反而过不了时长门，且无人能救
（fix-gates 只删不补，欠时长按红线不修）。根因三个：

  ① 裁剪配额无下限约束：配额 = round(over/2.5*1.5)+1 = 45 拍 = 112.5 秒，
     模型照单删满 → 211.8s 砍到 99.3s，跌破下限 102s。
  ② 补拍无上限约束：欠 29.5 秒（该补约 12 拍），模型补了 75 拍
     → 72.5s 涨到 258.6s，从「欠」变成「超 120.6 秒」。
  ③ 闭环一轮只修一侧（if under / elif over），mixed 场景预算不够。

本自测覆盖：
  [1] Python 端估时复刻与 JS 门口径一致（用真实 script.json 交叉验证）
  [2] 裁剪配额受下限约束（prompt 里的「最多删 N 拍」）
  [3] 裁剪合并后跌破下限 → 该集删除整集回滚
  [4] 补拍上限随区间收敛（prompt 里的「最多补 N 拍」）
  [5] 补拍合并后超上限 → 该集补拍整集回滚
  [6] 护栏不误伤：删得不多 / 补得不多时保留改动

不调真实 LLM——用 monkeypatch 替换 _call_agnes_text / _llm_chat。
"""
import io
import json
import os
import subprocess
import sys
from pathlib import Path

# 统一路径锚点：tests/_paths.py 按标志文件向根，测试挪到更深层级也不会断。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, SCRIPTS as HERE, WEBAPP  # noqa: E402
sys.path.insert(0, str(ROOT / "webapp"))

import creative  # noqa: E402

TMP = ROOT / "output" / "_tests" / "_dur_guard"
FAILED = []


def ok(cond, msg):
    if cond:
        print(f"  ✓ {msg}")
    else:
        print(f"  ✗ {msg}")
        FAILED.append(msg)


def _r1(n):
    return creative._r1(n)


def make_script(ep_no=1, target=120, action_beats=40, line_chunks=()):
    """造一集：action_beats 个动作拍 + 若干台词块（每个元素是台词文本）。"""
    flow = []
    for t in line_chunks:
        flow.append({"speaker": "C01", "line": t})
    for i in range(action_beats):
        flow.append({"action": f"动作{i}：叙述体画面描述，一拍一件事"})
    return {
        "source": "测试剧",
        "params": {"charsPerSecond": 4.5, "actionSeconds": 2.5, "tolerance": 0.15},
        "episodes": [{
            "ep": ep_no, "targetSeconds": target,
            "hook": "开场钩子", "cliff": "结尾悬念", "hookBeat": [1, 1],
            "beatsClaimed": [],
            "scenes": [{
                "sceneId": "S01", "lighting": "夜", "characters": ["C01"], "props": [],
                "flow": flow,
            }],
        }],
    }


def write_script(doc):
    TMP.mkdir(parents=True, exist_ok=True)
    p = TMP / "script.json"
    p.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def read_script(p):
    return json.loads(p.read_text(encoding="utf-8"))


# ─────────────────────────────────────────────────────────────────
print("\n[1] Python 端估时复刻与 JS 门口径一致")
# 构造一集：40 动作拍(100s) + 台词 50 字(11.1s) → 111.1s
doc = make_script(action_beats=40, line_chunks=("短句。",))
py = creative._episode_est(doc["episodes"][0], 4.5, 2.5)
js_src = """
import { readFileSync } from 'node:fs';
import { computeStats } from 'file:///%s/skills/novel-script/scripts/novel-script.mjs';
const doc = JSON.parse(readFileSync(process.argv[1], 'utf8'));
console.log(computeStats(doc).episodes[0].est);
""" % ROOT.as_posix()


def js_est_of(d):
    """用真正的 novel-script 口径算 est（doc 太大，走文件不走 argv）。"""
    TMP.mkdir(parents=True, exist_ok=True)
    jf = TMP / "_js_input.json"
    jf.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    r = subprocess.run(["node", "--input-type=module", "-e", js_src, str(jf)],
                       capture_output=True, text=True, encoding="utf-8")
    return float((r.stdout or "0").strip() or 0), (r.stderr or "")


js_est, js_err = js_est_of(doc)
ok(abs(py - js_est) < 0.05, f"复刻估时与 JS 一致（py={py} js={js_est}）")

# 真实产物交叉验证（若存在）
real = ROOT / "output" / "run-1794846537-8a5cad52" / "script" / "script.json"
if real.exists():
    rd = read_script(real)
    TMP.mkdir(parents=True, exist_ok=True)
    jf = TMP / "_js_real.json"
    jf.write_text(json.dumps(rd, ensure_ascii=False), encoding="utf-8")
    js2 = subprocess.run(["node", "--input-type=module", "-e", js_src.replace(
        "computeStats(doc).episodes[0].est",
        "computeStats(doc).episodes.map(e=>e.est).join('\\n')"), str(jf)],
        capture_output=True, text=True, encoding="utf-8")
    lines = [float(x) for x in (js2.stdout or "").strip().splitlines() if x.strip()]
    mismatch = []
    for ep in rd["episodes"]:
        p_ = creative._episode_est(ep, 4.5, 2.5)
        j = lines[ep["ep"] - 1] if ep["ep"] - 1 < len(lines) else None
        if j is None or abs(p_ - j) > 0.05:
            mismatch.append((ep["ep"], p_, j))
    ok(not mismatch, f"真实 script.json 全部集估时一致（不一致: {mismatch}）")
else:
    print("  · 跳过真实产物交叉验证（script.json 不存在）")

# ─────────────────────────────────────────────────────────────────
print("\n[2] 裁剪配额受下限约束")
# est=211.8、超 73.8 的形状：45 动作拍(112.5s) + 447 字台词(99.3s) ≈ 211.8s
doc = make_script(action_beats=45, line_chunks=("字" * 447,))
est = creative._episode_est(doc["episodes"][0], 4.5, 2.5)
lo = 120 * 0.85
over = est - 120 * 1.15
p = write_script(doc)

captured = {}


def fake_trim(prompt, cfg, spec, **kw):
    captured["prompt"] = prompt
    # 模型"照单全收"：把该集所有可删的动作拍全删掉
    doc2 = json.loads(p.read_text(encoding="utf-8"))
    sc = doc2["episodes"][0]["scenes"][0]
    n = len(sc["flow"])
    idxs = [i for i, b in enumerate(sc["flow"])
            if isinstance(b.get("action"), str) and not isinstance(b.get("line"), str)
            and i != 0 and i != n - 1]
    return json.dumps({"remove": [{"ep": 1, "sceneIndex": 1, "sceneId": "S01", "beatIndex": idxs}]},
                      ensure_ascii=False)


orig_trim = creative._call_agnes_text
creative._call_agnes_text = fake_trim
try:
    fixed, note = creative._trim_script_agnes(
        str(p), [{"ep": 1, "over": round(over, 1), "est": est, "target": 120}], {}, {"name": "t"})
finally:
    creative._call_agnes_text = orig_trim

m = __import__("re").search(r"最多删 (\d+) 拍", captured.get("prompt", ""))
quota = int(m.group(1)) if m else -1
max_by_lo = int((est - lo) / 2.5)
ok(quota > 0, f"prompt 里给出了每集删拍配额（{quota} 拍）")
ok(quota <= max_by_lo, f"配额不超下限护栏上限（{quota} ≤ {max_by_lo}）")
ok(quota < int(round(over / 2.5 * 1.5)) + 1, "配额比旧版「多要 1.5 倍」更保守")

# ─────────────────────────────────────────────────────────────────
print("\n[3] 裁剪护栏一：配额封顶后，模型删满也不跌破下限")
# 真实案例形状：est≈211.8s、超 73.8s。旧版配额 45 拍 → 删满即 99.3s（跌破 102s）。
doc = make_script(action_beats=45, line_chunks=("字" * 447,))
est = creative._episode_est(doc["episodes"][0], 4.5, 2.5)
lo = 120 * 0.85
over = est - 120 * 1.15
p = write_script(doc)
n_before = len(doc["episodes"][0]["scenes"][0]["flow"])

captured = {}


def fake_trim(prompt, cfg, spec, **kw):
    captured["prompt"] = prompt
    # 模型"照单全收"：把该集所有可删的动作拍全删掉
    doc2 = json.loads(p.read_text(encoding="utf-8"))
    sc = doc2["episodes"][0]["scenes"][0]
    n = len(sc["flow"])
    idxs = [i for i, b in enumerate(sc["flow"])
            if isinstance(b.get("action"), str) and not isinstance(b.get("line"), str)
            and i != 0 and i != n - 1]
    return json.dumps({"remove": [{"ep": 1, "sceneIndex": 1, "sceneId": "S01", "beatIndex": idxs}]},
                      ensure_ascii=False)


orig_trim = creative._call_agnes_text
creative._call_agnes_text = fake_trim
try:
    fixed, note = creative._trim_script_agnes(
        str(p), [{"ep": 1, "over": round(over, 1), "est": est, "target": 120}], {}, {"name": "t"})
finally:
    creative._call_agnes_text = orig_trim

after = read_script(p)
est_after = creative._episode_est(after["episodes"][0], 4.5, 2.5)
ok(fixed, "裁剪执行成功")
ok(est_after >= lo, f"删满配额后估时 {est_after}s 仍在区间内（≥ 下限 {lo}s）")
ok(est_after <= 120 * 1.15, f"删满配额后估时 {est_after}s 不超上限")
n_del = n_before - len(after["episodes"][0]["scenes"][0]["flow"])
ok(n_del <= int((est - lo) / 2.5),
   f"实际删除 {n_del} 拍 ≤ 下限护栏允许的 {int((est - lo) / 2.5)} 拍")

print("\n[3b] 裁剪防线二：合并后跌破下限 → 该集删除整集回滚")
# 构造极窄区间（tolerance=0.001）逼出「删 1 拍就跌破下限」的场景：
# est=120.5 > hi=120.12，max_by_lo = floor((120.5-119.88)/2.5) = 0 → 配额为 0，本轮不删。
doc = make_script(action_beats=48)          # 48 × 2.5 = 120.0
doc["params"]["tolerance"] = 0.001
doc["episodes"][0]["scenes"][0]["flow"].append({"speaker": "C01", "line": "补。"})  # +0.4s
est_n = creative._episode_est(doc["episodes"][0], 4.5, 2.5)
lo_n = 120 * (1 - 0.001)
p = write_script(doc)
n_before = len(doc["episodes"][0]["scenes"][0]["flow"])

creative._call_agnes_text = fake_trim
try:
    fixed, note = creative._trim_script_agnes(
        str(p), [{"ep": 1, "over": round(est_n - 120 * 1.001, 1), "est": est_n, "target": 120}], {}, {"name": "t"})
finally:
    creative._call_agnes_text = orig_trim
after = read_script(p)
est_back = creative._episode_est(after["episodes"][0], 4.5, 2.5)
ok(len(after["episodes"][0]["scenes"][0]["flow"]) == n_before,
   "删 1 拍必跌破下限的集被完整保留（配额为 0，本轮不删）")
ok(abs(est_back - est_n) < 0.05, f"估时保持原样 {est_back}s")

# ─────────────────────────────────────────────────────────────────
print("\n[4] 补拍上限随区间收敛")
# est=72.5s（29 动作拍），欠 29.5s（该补约 14 拍），上限 26 拍
doc = make_script(action_beats=29)
est = creative._episode_est(doc["episodes"][0], 4.5, 2.5)
short = lo - est
p = write_script(doc)
captured2 = {}


def fake_extend(prompt, cfg, spec, **kw):
    captured2["prompt"] = prompt
    # 拍内容必须各不相同：完全相同的拍会被 merge_new_beats 判成「复述」丢掉
    return json.dumps({"add": [{"ep": 1, "sceneIndex": 1, "sceneId": "S01",
                                "flow": [{"action": f"补拍的动作节拍{i}"} for i in range(3)]}]},
                      ensure_ascii=False)


orig_ext = creative._llm_chat
creative._llm_chat = fake_extend
try:
    fixed, note = creative._extend_script_agnes(
        str(p), [{"ep": 1, "short": round(short, 1), "est": est, "target": 120}], {}, {"name": "t"})
finally:
    creative._llm_chat = orig_ext

m2 = __import__("re").search(r"第 1 集最多补 (\d+) 拍", captured2.get("prompt", ""))
cap = int(m2.group(1)) if m2 else -1
ok(cap > 0, f"prompt 里给出了每集补拍上限（{cap} 拍）")
ok(cap <= int((120 * 1.15 - est) / 2.5), "上限不超过「补到区间上限」所需的拍数")
ok("上限" in captured2.get("prompt", ""), "提示词里明确写了硬上限")

# ─────────────────────────────────────────────────────────────────
print("\n[5] 补拍硬上限：模型给的拍数被截到 cap（提示词上限必须是硬的）")
doc = make_script(action_beats=29)
p = write_script(doc)
n_before = len(doc["episodes"][0]["scenes"][0]["flow"])
cap_expected = 14  # short=29.5 → round(29.5/2.5)+2=14；上限带 floor((138-72.5)/2.5)=26 → 取 14


def fake_extend_over(prompt, cfg, spec, **kw):
    # 模型失控：欠 29.5 秒却补 75 拍 → est 从 72.5 涨到 260s
    # 75 拍各不相同（完全相同的会被 merge_new_beats 当复述丢掉，测不到截断逻辑）
    return json.dumps({"add": [{"ep": 1, "sceneIndex": 1, "sceneId": "S01",
                                "flow": [{"action": f"失控补拍的动作节拍{i}"} for i in range(75)]}]},
                      ensure_ascii=False)


creative._llm_chat = fake_extend_over
try:
    fixed, note = creative._extend_script_agnes(
        str(p), [{"ep": 1, "short": round(lo - creative._episode_est(doc["episodes"][0], 4.5, 2.5), 1),
                  "est": creative._episode_est(doc["episodes"][0], 4.5, 2.5), "target": 120}], {}, {"name": "t"})
finally:
    creative._llm_chat = orig_ext
after = read_script(p)
est_after = creative._episode_est(after["episodes"][0], 4.5, 2.5)
n_added = len(after["episodes"][0]["scenes"][0]["flow"]) - n_before
ok(n_added == cap_expected, f"模型给的 75 拍被截到硬上限 {cap_expected} 拍（实际 {n_added}）")
ok(est_after <= 120 * 1.15, f"截断后估时 {est_after}s 不超上限 138s")

print("\n[5b] 补拍防线二：截断后仍超上限 → 该集补拍整集回滚")
# 上限是按「拍数」算的，但台词拍的时长不固定（35 字 = 7.8 秒）。
# 构造：cap=14 拍全是长台词 → 14×35/4.5 = 108.9s → est 远超上限 → 必须回滚。
doc = make_script(action_beats=29)
p = write_script(doc)
n_before = len(doc["episodes"][0]["scenes"][0]["flow"])


def fake_extend_lines(prompt, cfg, spec, **kw):
    # 14 拍长台词，但每句内容不同（相同的会被判成复述丢弃，测不到回滚）
    return json.dumps({"add": [{"ep": 1, "sceneIndex": 1, "sceneId": "S01",
                                "flow": [{"speaker": "C01", "line": f"第{i:02d}句" + "字" * 31}
                                         for i in range(14)]}]},
                      ensure_ascii=False)


creative._llm_chat = fake_extend_lines
try:
    fixed, note = creative._extend_script_agnes(
        str(p), [{"ep": 1, "short": 29.5, "est": 72.5, "target": 120}], {}, {"name": "t"})
finally:
    creative._llm_chat = orig_ext
after = read_script(p)
est_back = creative._episode_est(after["episodes"][0], 4.5, 2.5)
ok(est_back <= 120 * 1.15, f"超上限的补拍被回滚，估时 {est_back}s 不超上限 138s")
ok(len(after["episodes"][0]["scenes"][0]["flow"]) == n_before, "回滚后 flow 长度与补拍前一致")
ok("回滚" in note, f"返回值如实报告了回滚：{note[:90]}")

# ─────────────────────────────────────────────────────────────────
print("\n[6] 护栏不误伤：改动幅度在区间内时保留")
doc = make_script(action_beats=29)
p = write_script(doc)
n_before = len(doc["episodes"][0]["scenes"][0]["flow"])
creative._llm_chat = fake_extend  # 只补 3 拍
try:
    fixed, note = creative._extend_script_agnes(
        str(p), [{"ep": 1, "short": 7.5, "est": 72.5, "target": 120}], {}, {"name": "t"})
finally:
    creative._llm_chat = orig_ext
after = read_script(p)
ok(len(after["episodes"][0]["scenes"][0]["flow"]) == n_before + 3, "正常幅度的补拍被保留")
ok("回滚" not in note, "正常补拍不误报回滚")

# 裁剪侧：删得不多时保留
doc = make_script(action_beats=60)  # est=150s，超 12s
p = write_script(doc)
n_before = len(doc["episodes"][0]["scenes"][0]["flow"])


def fake_trim_small(prompt, cfg, spec, **kw):
    return json.dumps({"remove": [{"ep": 1, "sceneIndex": 1, "sceneId": "S01", "beatIndex": [5, 6, 7]}]},
                      ensure_ascii=False)


creative._call_agnes_text = fake_trim_small
try:
    fixed, note = creative._trim_script_agnes(
        str(p), [{"ep": 1, "over": 12.0, "est": 150.0, "target": 120}], {}, {"name": "t"})
finally:
    creative._call_agnes_text = orig_trim
after = read_script(p)
ok(len(after["episodes"][0]["scenes"][0]["flow"]) == n_before - 3, "正常幅度的裁剪被保留")
ok("回滚" not in note, "正常裁剪不误报回滚")

# ─────────────────────────────────────────────────────────────────
print(f"\n{'=' * 60}")
if FAILED:
    print(f"✗ 失败 {len(FAILED)} 项：")
    for f in FAILED:
        print("   -", f)
    sys.exit(1)
print("✓ 全部通过")
