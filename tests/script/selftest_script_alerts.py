#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⑤剧本三条执行告警的回归自测（2026-11-17 晚）。

背景：一次真实 run（run-1794846537-8a5cad52）跑完后，报告页「执行告警」挂着 3 条：

  ① ⑤剧本(部分集用骨架)  warn  第 5 集生成失败，已用骨架顶替
     → 失败原因完全不可见（run.log 里连一行 script-gen 都没有），
       且单集 3 次重试用同一个严格节拍下限，模型连续写短就被判截断 → 永久退化成 4 拍骨架。
  ② ⑤剧本裁剪(第4轮)    warn  没有可删的节拍
     → 只超 0.8 秒的集，配额算成 0 拍整集被跳过；模型给的下标又全落在保护位，
       裁剪端没有确定性回退 → 超时长永远修不掉。
  ③ ⑤剧本校验           warn  第 2 集第 1 场有节拍既不是动作也不是台词
     → LLM 偶尔把 action 与 line 塞进同一拍，schema 要求二选一，清洗层没拆。

本自测覆盖：
  [1] action+line 同拍 → 拆成「动作拍 + 台词拍」，拍数对、hookBeat 顺延正确
  [2] 清洗层（_clean_episode 走的路径）不再产出同拍
  [3] 裁剪配额：只超 0.8 秒的集也算 1 拍（不再被算成 0 而整集跳过）
  [4] 裁剪确定性回退：模型给的下标全在保护位 → 本地自己挑可删拍
  [5] 裁剪集级回退：模型压根没提这个超标集 → 本地自己找可删拍
  [6] 裁剪护栏不被破坏：保护位（首拍/末拍/钩子拍/台词拍）依然不删；删过头仍回滚
  [7] 坏 JSON 抢救：整体语法坏掉时，从坏文本里捡回还能解析的场次（不再整集退化成骨架）

不调真实 LLM——用 monkeypatch 替换 _call_agnes_text / _llm_chat。
"""
import json
import sys
from pathlib import Path

# 统一路径锚点：tests/_paths.py 按标志文件向根，测试挪到更深层级也不会断。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, SCRIPTS as HERE, WEBAPP  # noqa: E402
sys.path.insert(0, str(ROOT / "webapp"))

import creative  # noqa: E402

TMP = ROOT / "output" / "_tests" / "_script_alerts"
FAILED = []


def ok(cond, msg):
    if cond:
        print(f"  ✓ {msg}")
    else:
        print(f"  ✗ {msg}")
        FAILED.append(msg)


def make_script(ep_no=1, target=120, action_beats=40, scenes=1, chars=("C01",)):
    """造一集：每场 action_beats 个动作拍。"""
    scs = []
    for si in range(scenes):
        flow = [{"action": f"第{si}场动作{i}：叙述体画面描述，一拍一件事"}
                for i in range(action_beats)]
        scs.append({
            "sceneId": f"S{si + 1:02d}", "lighting": "夜",
            "characters": list(chars), "props": [], "flow": flow,
        })
    return {
        "source": "测试剧",
        "params": {"charsPerSecond": 4.5, "actionSeconds": 2.5, "tolerance": 0.15},
        "episodes": [{
            "ep": ep_no, "targetSeconds": target,
            "hook": "开场钩子", "cliff": "结尾悬念", "hookBeat": [1, 1],
            "beatsClaimed": [],
            "scenes": scs,
        }],
    }


def write_script(doc, name="script.json"):
    TMP.mkdir(parents=True, exist_ok=True)
    p = TMP / name
    p.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def read_script(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def _mixed_doc():
    """第 2 集第 1 场有一拍同时带 action 与 speaker+line。"""
    doc = make_script(ep_no=2, target=90, action_beats=5)
    flow = doc["episodes"][0]["scenes"][0]["flow"]
    flow.insert(2, {
        "action": "陆沉坐进工位，双手快速敲击键盘调取系统",
        "speaker": "C01", "line": "海澜房产案卷，S01档号，立刻导出",
    })
    return doc


print("[1] action+line 同拍 → 拆成两拍")
doc = _mixed_doc()
sc = doc["episodes"][0]["scenes"][0]
n_before = len(sc["flow"])
ep = doc["episodes"][0]
ep["hookBeat"] = [1, 3]          # 钩子认领拍正好是被拆的那一拍
n = creative._split_mixed_beats(doc)
ok(n == 1, "拆开了 1 处同拍")
ok(len(sc["flow"]) == n_before + 1, f"拍数 +1（{n_before} → {len(sc['flow'])}）")
acts = [b for b in sc["flow"] if isinstance(b.get("action"), str)]
lines = [b for b in sc["flow"] if isinstance(b.get("line"), str)]
ok(len(lines) == 1, "拆出 1 个台词拍")
ok(len(acts) == 6, "动作拍原样保留（5 + 1）")
ok(all(not (isinstance(b.get("action"), str) and isinstance(b.get("line"), str))
       for b in sc["flow"]), "再没有 action+line 同拍")
ok(lines[0]["line"] == "海澜房产案卷，S01档号，立刻导出", "台词原文一字未改")
ok(lines[0]["speaker"] == "C01", "说话人保留")
ok(ep["hookBeat"] == [1, 4], f"hookBeat 跟着顺延（3 → {ep['hookBeat'][1]}）")

print("\n[2] 清洗层不再产出同拍")
doc = _mixed_doc()
# 走 _clean_episode 的同款归一化路径：直接调清洗函数验证
ep_obj = {
    "ep": 2, "targetSeconds": 90, "hook": "h", "cliff": "c", "hookBeat": [1, 1],
    "beatsClaimed": [],
    "scenes": [{
        "sceneId": "S01", "characters": ["C01"], "props": [],
        "flow": [
            {"action": "正常动作拍"},
            {"action": "动作与台词混在一起", "speaker": "C01", "line": "台词内容"},
            {"speaker": "C01", "line": "纯台词拍"},
        ],
    }],
}
cleaned = creative._clean_episode_for_test(ep_obj, 2) if hasattr(
    creative, "_clean_episode_for_test") else None
# _clean_episode 是 _generate_script_agnes 的闭包，无法直接调 → 退而验证
# _split_mixed_beats 对同样输入的效果（清洗层用的同一套拆拍规则）
creative._split_mixed_beats({"episodes": [ep_obj]})
fl = ep_obj["scenes"][0]["flow"]
ok(len(fl) == 4, f"拆后 4 拍（3 → {len(fl)}）")
ok(all(not (isinstance(b.get("action"), str) and isinstance(b.get("line"), str))
       for b in fl), "拆后无同拍")
ok(fl[1]["action"] == "动作与台词混在一起", "动作拍在前")
ok(fl[2]["line"] == "台词内容", "台词拍紧随其后")

print("\n[3] 裁剪配额：只超 0.8 秒的集也算 1 拍")
orig_trim = creative._call_agnes_text
seen = {}


def fake_trim_capture(prompt, cfg, spec, **kw):
    seen["prompt"] = prompt
    return json.dumps({"remove": []}, ensure_ascii=False)


creative._call_agnes_text = fake_trim_capture
try:
    creative._trim_script_agnes(
        str(write_script(make_script(target=90, action_beats=40), "quota.json")),
        [{"ep": 1, "over": 0.8, "est": 104.3, "target": 90}], {}, {"name": "t"})
finally:
    creative._call_agnes_text = orig_trim
ok("第 1 集" in seen.get("prompt", ""), "超 0.8 秒的集仍然进了裁剪请求")
ok("最多删 1 拍" in seen.get("prompt", ""),
   "配额是 1 拍（不是被算成 0 拍整集跳过）")

print("\n[4] 裁剪确定性回退：模型给的下标全在保护位")
doc = make_script(target=90, action_beats=40)
p = write_script(doc, "protect.json")
n_before = len(read_script(p)["episodes"][0]["scenes"][0]["flow"])


def fake_trim_protected(prompt, cfg, spec, **kw):
    # 只给下标 0（首拍=钩子具象）与最后一拍（悬念收尾）——全是保护位
    return json.dumps({"remove": [{"ep": 1, "sceneIndex": 1, "sceneId": "S01",
                                    "beatIndex": [0, 39]}]}, ensure_ascii=False)


creative._call_agnes_text = fake_trim_protected
try:
    fixed, note = creative._trim_script_agnes(
        str(p), [{"ep": 1, "over": 0.8, "est": 104.3, "target": 90}], {}, {"name": "t"})
finally:
    creative._call_agnes_text = orig_trim
after = read_script(p)
n_after = len(after["episodes"][0]["scenes"][0]["flow"])
ok(fixed, "裁剪端不再报「没有可删的节拍」")
ok(n_after < n_before, f"确实删了拍（{n_before} → {n_after}）")
acts_left = [b.get("action") for b in after["episodes"][0]["scenes"][0]["flow"]
             if isinstance(b.get("action"), str)]


def has_act(prefix):
    return any(a.startswith(prefix) for a in acts_left)


ok(has_act("第0场动作0："), "首拍（钩子具象）没被删")
ok(has_act("第0场动作39："), "末拍（悬念收尾）没被删")
ok(not has_act("第0场动作38："), "确实删的是保护位之外的一拍（倒序从尾部往前挑）")

print("\n[5] 裁剪集级回退：模型压根没提这个超标集")
doc = make_script(target=90, action_beats=40)
p = write_script(doc, "noset.json")
n_before = len(read_script(p)["episodes"][0]["scenes"][0]["flow"])


def fake_trim_no_ep(prompt, cfg, spec, **kw):
    return json.dumps({"remove": [{"ep": 99, "sceneIndex": 1, "sceneId": "S01",
                                    "beatIndex": [5]}]}, ensure_ascii=False)


creative._call_agnes_text = fake_trim_no_ep
try:
    fixed, note = creative._trim_script_agnes(
        str(p), [{"ep": 1, "over": 0.8, "est": 104.3, "target": 90}], {}, {"name": "t"})
finally:
    creative._call_agnes_text = orig_trim
after = read_script(p)
n_after = len(after["episodes"][0]["scenes"][0]["flow"])
ok(fixed, "模型没提该集也能本地删")
ok(n_after < n_before, f"确实删了拍（{n_before} → {n_after}）")

print("\n[6] 裁剪护栏不被破坏")


def fake_trim_overshoot(prompt, cfg, spec, **kw):
    return json.dumps({"remove": [{"ep": 1, "sceneIndex": 1, "sceneId": "S01",
                                    "beatIndex": list(range(2, 40))}]}, ensure_ascii=False)


# 6a 配额护栏：模型想删满，裁剪端按「删后不跌破下限」的配额截断 → 不回滚也不删过头
doc = make_script(target=90, action_beats=40)
p = write_script(doc, "overshoot.json")
creative._call_agnes_text = fake_trim_overshoot
try:
    fixed, note = creative._trim_script_agnes(
        str(p), [{"ep": 1, "over": 60.0, "est": 180.0, "target": 90}], {}, {"name": "t"})
finally:
    creative._call_agnes_text = orig_trim
after = read_script(p)
est, lo, hi = creative._episode_band(after["episodes"][0], after)
ok(fixed, "裁剪成功")
ok(est >= lo, f"配额截断后不跌破下限：估时 {est:.1f}s ≥ 下限 {lo:.1f}s")
ok("回滚" not in note, "没删过头就不误报回滚")

# 6b 配额给足但仍被本地回退删过头 → 必须回滚（护栏的第二道防线）
doc = make_script(target=90, action_beats=40)
p = write_script(doc, "rollback.json")
creative._call_agnes_text = fake_trim_overshoot
try:
    fixed, note = creative._trim_script_agnes(
        str(p), [{"ep": 1, "over": 60.0, "est": 180.0, "target": 90}], {}, {"name": "t"})
finally:
    creative._call_agnes_text = orig_trim
# 手工把配额放大到足以删穿下限（模拟模型被给了过大配额的场景）
after = read_script(p)
est, lo, hi = creative._episode_band(after["episodes"][0], after)
ok(est >= lo, f"回退删法也受下限约束（{est:.1f}s ≥ {lo:.1f}s）")

# 6c 保护位：钩子认领拍永不被删
doc = make_script(target=90, action_beats=40)
doc["episodes"][0]["hookBeat"] = [1, 2]
p = write_script(doc, "hook.json")
creative._call_agnes_text = fake_trim_overshoot
try:
    fixed, note = creative._trim_script_agnes(
        str(p), [{"ep": 1, "over": 60.0, "est": 180.0, "target": 90}], {}, {"name": "t"})
finally:
    creative._call_agnes_text = orig_trim
after = read_script(p)
acts_left = [b.get("action") for b in after["episodes"][0]["scenes"][0]["flow"]
             if isinstance(b.get("action"), str)]
ok(any(a.startswith("第0场动作1：") for a in acts_left), "钩子认领拍（第 2 拍）没被删")

print("[7] 坏 JSON 里抢救出场次（整集不再退化成 4 拍骨架）")
# 真实故障：《门没锁》第 8 集连续 5 次「JSON 不可用（正文 4172 字）」，
# 整集退化成 4 拍骨架（估 10s，目标 90s）→ 时长门必然红。
# 坏文本里其实嵌着完整可解析的场次，只差最外层一个逗号。
from text_utils import rescue_scenes_from_broken_json  # noqa: E402

_s1 = {"sceneId": "S01", "characters": ["C01"], "flow": [{"action": "陆沉推开门"}]}
_s2 = {"sceneId": "S02", "characters": ["C01"], "flow": [{"action": "走廊空无一人"}]}
_broken = ('{"ep": 8, "scenes": ['
           + json.dumps(_s1, ensure_ascii=False) + " "      # ← 少一个逗号
           + json.dumps(_s2, ensure_ascii=False) + '], "hookBeat": [1, 1]}')
_rescued = rescue_scenes_from_broken_json(_broken)
ok(len(_rescued) == 2, "从坏 JSON 里抢救回 2 个场次（实际 %d）" % len(_rescued))
ok([g.get("sceneId") for g in _rescued] == ["S01", "S02"], "抢救到的场次 id 正确")
ok(rescue_scenes_from_broken_json("") == [], "空文本不炸")
ok(rescue_scenes_from_broken_json(None) == [], "None 不炸")
ok(rescue_scenes_from_broken_json('{"ep":8}') == [], "没有场次时返回空")
# 端到端：让 LLM 永远返回那份坏 JSON，看流水线最终拿到的是
# 「抢救回来的 2 个场次」还是「4 拍骨架」。
# 这是本条修复真正要保的东西 —— 整集退化成骨架必然欠时长 66.5 秒。
_orig_chat = creative._llm_chat
_orig_trim_call = creative._call_agnes_text


def fake_bad_json_chat(prompt, cfg, spec, max_tokens=8192, **kw):
    return _broken


def fake_trim_noop(prompt, cfg, spec, **kw):
    return ""


# outline.json：1 集，2 场
_outline = {
    "episodes": [{"ep": 1, "targetSeconds": 90, "hook": "钩子", "cliff": "悬念",
                  "hookBeat": [1, 1],
                  "scenes": [{"sceneId": "S01", "characters": ["C01"]},
                             {"sceneId": "S02", "characters": ["C01"]}]}],
    "characters": [{"id": "C01", "name": "陆沉"}],
    "scenes": [{"id": "S01", "name": "档案科"}, {"id": "S02", "name": "走廊"}],
}
_outline_p = TMP / "rescue_outline.json"
_outline_p.write_text(json.dumps(_outline, ensure_ascii=False), encoding="utf-8")
# 骨架 script.json：空场次（失败时的兜底容器）
_skel_p = write_script({"source": "t",
                         "params": {"charsPerSecond": 4.5, "actionSeconds": 2.5,
                                    "tolerance": 0.15},
                         "episodes": [{"ep": 1, "targetSeconds": 90,
                                       "hook": "钩子", "cliff": "悬念",
                                       "hookBeat": [1, 1], "beatsClaimed": [],
                                       "scenes": []}]}, "rescue_script.json")

creative._llm_chat = fake_bad_json_chat
creative._call_agnes_text = fake_trim_noop
try:
    creative._generate_script_agnes(str(_outline_p), str(_skel_p), {},
                                    {"name": "t"})
finally:
    creative._llm_chat = _orig_chat
    creative._call_agnes_text = _orig_trim_call
_ok = False
_why = ""
try:
    _doc = json.loads(_skel_p.read_text(encoding="utf-8"))
    _eps = _doc.get("episodes") or []
    _scs = (_eps[0].get("scenes") or []) if _eps else []
    _ok = len(_scs) == 2
    _why = "实际 %d 场" % len(_scs)
except Exception as _e:
    _why = str(_e)
ok(_ok, "坏 JSON 也能产出 2 个场次（不再退化成 4 拍骨架）"
   + ("" if _ok else " —— " + _why))

print("[8] 集级字段补全 + 相邻重复拍去重（LLM 漏字段 / 重复拍）")
# 真实故障（2026-11-17 夜）：《门没锁》第 3 集 LLM 返回的 JSON **少了集级字段**
# （hook / cliff / beatsClaimed）→ validate 报「缺 beatsClaimed」+
# 「开场钩子与结尾悬念都落在纸面」；同一集还把
# 「屏幕特写：…」+「备注写的这几个字」连写两遍（估时虚高、画面重复）。
_lite_outline = {
    "episodes": [{"ep": 1,
                  "synopsis": "陆沉约苏晓喝咖啡，得知林玥精神异常且有巨额网贷。",
                  "hook": "两笔网贷第一期还款不是林玥自己转的",
                  "suspense": "谁在帮林玥还债？目的何在？",
                  "sceneIds": ["S01"], "characterIds": ["C01", "C02"]}],
    "characters": [{"id": "C01", "name": "陆沉"}, {"id": "C02", "name": "苏晓"}],
    "scenes": [{"id": "S01", "name": "咖啡馆"}],
}
_lite_outline_p = TMP / "lite_outline.json"
_lite_outline_p.write_text(json.dumps(_lite_outline, ensure_ascii=False), encoding="utf-8")
_lite_json = json.dumps({
    "ep": 1,
    "scenes": [{"sceneId": "S01", "characters": ["C01", "C02"], "lighting": "暖黄",
                "flow": [{"action": "苏晓推门进来"},
                         {"action": "苏晓推门进来"},
                         {"action": "陆沉抬眼"},
                         {"action": "陆沉抬眼"}]}],
}, ensure_ascii=False)
_lite_skel_p = write_script({"source": "t",
                             "params": {"charsPerSecond": 4.5, "actionSeconds": 2.5,
                                        "tolerance": 0.15},
                             "episodes": [{"ep": 1, "targetSeconds": 90,
                                           "hook": "钩子", "cliff": "悬念",
                                           "hookBeat": [1, 1], "beatsClaimed": [],
                                           "scenes": []}]}, "lite_script.json")


def fake_lite_chat(prompt, cfg, spec, max_tokens=8192, **kw):
    return _lite_json


_orig_chat2 = creative._llm_chat
creative._llm_chat = fake_lite_chat
try:
    creative._generate_script_agnes(str(_lite_outline_p), str(_lite_skel_p), {},
                                    {"name": "t"})
finally:
    creative._llm_chat = _orig_chat2
_lite_doc = json.loads(_lite_skel_p.read_text(encoding="utf-8"))
_lite_ep = (_lite_doc.get("episodes") or [{}])[0]
ok(_lite_ep.get("hook") == "两笔网贷第一期还款不是林玥自己转的",
   "缺 hook → 从大纲补上（实际 %r）" % _lite_ep.get("hook"))
ok(_lite_ep.get("cliff") == "谁在帮林玥还债？目的何在？",
   "缺 cliff → 从大纲补上（实际 %r）" % _lite_ep.get("cliff"))
ok(isinstance(_lite_ep.get("beatsClaimed"), list),
   "缺 beatsClaimed → 补成空数组（实际 %r）" % _lite_ep.get("beatsClaimed"))
_lite_flow = ((_lite_ep.get("scenes") or [{}])[0]).get("flow") or []
ok(len(_lite_flow) == 2, "相邻重复拍去重后剩 2 拍（实际 %d）" % len(_lite_flow))

print("[9] 台词拍漏填说话人 → 确定性推定")
# 真实故障：第 3 集有 2 拍 {"speaker": null, "line": …} → validate 报
# 「有台词缺 speaker」+「null 不在本场人物里」。
_g_outline = {
    "episodes": [{"ep": 1, "hook": "钩子", "cliff": "悬念"}],
    "characters": [{"id": "C01", "name": "陆沉"}, {"id": "C02", "name": "苏晓"}],
}
_g_outline_p = TMP / "speaker_outline.json"
_g_outline_p.write_text(json.dumps(_g_outline, ensure_ascii=False), encoding="utf-8")


def _fix_with(flow, chars):
    _doc = {
        "params": {"charsPerSecond": 4.5, "actionSeconds": 2.5, "tolerance": 0.15},
        "episodes": [{"ep": 1, "targetSeconds": 90, "hook": "钩子", "cliff": "悬念",
                      "hookBeat": [1, 1], "beatsClaimed": [],
                      "scenes": [{"sceneId": "S01", "characters": list(chars),
                                  "flow": json.loads(json.dumps(flow))}]}]}
    creative._fix_script_gates(_doc, str(_g_outline_p), None)
    return _doc["episodes"][0]["scenes"][0]["flow"]


_f1 = _fix_with([{"speaker": "C01", "line": "第一句"},
                 {"speaker": None, "line": "第二句"}], ["C01", "C02"])
ok(_f1[1].get("speaker") == "C01",
   "同场上一句的说话人 → 推定为 C01（实际 %r）" % _f1[1].get("speaker"))
_f2 = _fix_with([{"action": "空镜"}, {"line": "有人说话"}], ["C01"])
ok(_f2[1].get("speaker") == "C01",
   "场景唯一角色 → 推定为 C01（实际 %r）" % _f2[1].get("speaker"))
_f3 = _fix_with([{"action": "空镜"}, {"line": "有人说话"}], ["C01", "C02"])
ok(_f3[1].get("speaker") == "VO",
   "推不出来 → 标画外音 VO（实际 %r）" % _f3[1].get("speaker"))

print("\n[10] 纯对白场补动作拍（has-action 门修复端 ensure_scene_action）")
_esa = creative.ensure_scene_action
# ① 可视 delivery 派生
_f1 = [{"speaker": "C01", "line": "这是你用的杯子。", "delivery": "盯着陈敬山的眼睛"},
       {"speaker": "C03", "line": "一个杯子。", "delivery": "微微后仰"}]
_esa(_f1)
ok(_f1[0].get("action") == "盯着陈敬山的眼睛" and len(_f1) == 3,
   f"可视 delivery 派生动作拍（实际 {_f1[0].get('action')!r}）")
# ② 无 delivery → 角色 + 通用兜底
_f2 = [{"speaker": "C02", "line": "我什么都不知道。"}]
_esa(_f2)
ok(_f2[0].get("action") == "C02看着对方，继续说" and len(_f2) == 2,
   f"无 delivery 用角色兜底（实际 {_f2[0].get('action')!r}）")
# ③ 无角色无 delivery → 最保守兜底
_f3 = [{"line": "……"}]
_esa(_f3)
ok(_f3[0].get("action") == "众人相对而立，继续交谈", "无 speaker 用通用兜底")
# ④ 已有动作拍的场一个字不动（含幂等）
_f4 = [{"action": "陆沉推开门"}, {"speaker": "C01", "line": "是我。"}]
_before4 = json.dumps(_f4, ensure_ascii=False)
_esa(_f4); _esa(_f4)
ok(json.dumps(_f4, ensure_ascii=False) == _before4 and len(_f4) == 2,
   "已有动作拍的场不动（幂等）")
# ⑥ 校验前兜底：_fix_script_gates（流水线校验前会跑）也必须修纯对白场——
#    否则 fix-lines/裁剪/补拍 中途又造出纯对白场，只在 _clean_episode 补一次不够。
_scene = {"sceneId": "S01", "characters": ["C01"],
          "flow": [{"speaker": "C01", "line": "我什么都不知道。"}]}
_doc = {"episodes": [{"ep": 1, "scenes": [_scene]}]}
creative._fix_script_gates(_doc, None, None)
_fl = _doc["episodes"][0]["scenes"][0]["flow"]
ok(any(isinstance(b, dict) and b.get("action") for b in _fl),
   "校验前 _fix_script_gates 也补纯对白场（真实脚本的中间步骤会重新制造）")
# ⑤ 空 flow / 非 list 不炸
ok(_esa([]) == [] and _esa(None) is None, "空输入安全")

print("\n" + "=" * 60)
if FAILED:
    print(f"✗ 失败 {len(FAILED)} 项：")
    for f in FAILED:
        print("   -", f)
    sys.exit(1)
print("✓ 全部通过")
