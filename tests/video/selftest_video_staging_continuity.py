#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""站位连贯回归自测（2026-11-25）

覆盖：
  A. roll-call：blocking 派生站位；无 blocking 回落 POS_CYCLE；frame 首人优先；
     同段跨镜同一角色站位一致；修复端幂等且不覆盖人工点名。
  B. 三套视频 prompt（agnes / seedance / h3）第 2 镜起带连贯约束，
     H3 同时首次带上 blocking。
  C. ⑧关键帧提示词的连贯行独立于【出场点名】段。
  D. 四处同名常量逐字一致，避免协议漂移。

纯函数 + 本地源码，不发起网络、不改任何产物。
"""
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

# 统一路径锚点：tests/_paths.py 按标志文件向根，测试挪到更深层级也不会断。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, SCRIPTS as HERE, WEBAPP  # noqa: E402
from _src import src_of  # noqa: E402  P186：board 拆子包后源码走 src_of 拼接
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "skills" / "character-refs" / "scripts"))

import board  # noqa: E402

PASS = 0
FAIL = 0


def check(cond, label):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print("FAIL:", label)


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def node_eval(code):
    r = subprocess.run(["node", "--input-type=module", "-e", code],
                       cwd=str(ROOT), capture_output=True, text=True,
                       encoding="utf-8", timeout=60)
    if r.returncode != 0:
        raise RuntimeError("node failed: %s" % r.stderr[-2000:])
    return json.loads(r.stdout.strip().splitlines()[-1])


ROLL = (ROOT / "skills" / "novel-storyboard" / "scripts" / "roll-call.mjs").as_uri()
SB = (ROOT / "skills" / "novel-storyboard" / "scripts" / "novel-storyboard.mjs").as_uri()

agn = load_module("convert_to_agnes_ut", ROOT / "scripts" / "convert-to-agnes.py")
kf = load_module("agnes_keyframes_ut",
                 ROOT / "skills" / "character-refs" / "scripts" / "agnes_keyframes.py")

# ── A. roll-call blocking 派生 ─────────────────────────────
js = """
const m = await import('%s');
const names = { C01: '甲', C02: '乙' };
const cut = { characters: ['C01', 'C02'], frame: '' };
const block = '甲居左、乙居右，相向而立。';
const cut2 = { characters: ['C02', 'C01'], frame: '' };
console.log(JSON.stringify({
  derived: m.makeRollCall(cut, names, block),
  plain: m.makeRollCall(cut, names),
  frame: m.makeRollCall({ ...cut, frame: '右侧近景' }, names, block),
  world: Object.fromEntries(m.blockingLayout({ characters: ['C01'] }, '甲面朝东。', names)),
  cross1: Object.fromEntries(m.blockingLayout(cut, block, names)),
  cross2: Object.fromEntries(m.blockingLayout(cut2, block, names)),
  cuts: [
    m.makeRollCall(cut, names, block),
    m.makeRollCall(cut2, names, block),
  ],
}));
""" % ROLL
a = node_eval(js)
check("甲（左，正面）" in a["derived"], "blocking 派生：甲居左")
check("乙（右，正面）" in a["derived"], "blocking 派生：乙居右")
check("人数：2 人" in a["derived"], "派生点名段人数契约保留")
check("甲（左，正面）、乙（中，正面）" in a["plain"], "无 blocking 回落 POS_CYCLE（零扰动）")
check(a["frame"].startswith("甲（右，正面）"), "frame 显式方位仍对首人优先")
check(a["world"] == {}, "世界方位（面朝东）不臆造成画面朝向，走 POS_CYCLE 兜底")
check(a["cross1"]["C01"] == a["cross2"]["C01"], "同段跨镜：甲站位不随 characters 顺序漂移")
check(a["cross1"]["C02"] == a["cross2"]["C02"], "同段跨镜：乙站位不随 characters 顺序漂移")

js_fix = """
const m = await import('%s');
const names = { C01: '甲', C02: '乙' };
const board = { episodes: [{ ep: 1, segments: [{ id: 'E01-01',
  blocking: '甲居左、乙居右，相向而立。',
  cuts: [{ characters: ['C01', 'C02'], frame: '' }] }] }] };
const r1 = m.fixRollCall(structuredClone(board), { cast: { characters: [
  { id: 'C01', name: '甲' }, { id: 'C02', name: '乙' } ] } });
const rc1 = r1.doc.episodes[0].segments[0].cuts[0].rollCall;
const r2 = m.fixRollCall(structuredClone(r1.doc), { cast: { characters: [
  { id: 'C01', name: '甲' }, { id: 'C02', name: '乙' } ] } });
const hand = structuredClone(r1.doc);
hand.episodes[0].segments[0].cuts[0].rollCall = '甲（右，侧身）、乙（左，正面）。人数：2 人。';
const r3 = m.fixRollCall(hand, { cast: { characters: [
  { id: 'C01', name: '甲' }, { id: 'C02', name: '乙' } ] } });
console.log(JSON.stringify({
  rc1, second: r2.changes.length,
  hand: r3.doc.episodes[0].segments[0].cuts[0].rollCall,
}));
""" % ROLL
f = node_eval(js_fix)
check("甲（左，正面）" in f["rc1"], "fixRollCall 写入 blocking 派生站位")
check(f["second"] == 0, "fixRollCall 幂等：第二次零变更")
check(f["hand"].startswith("甲（右，侧身）"), "合格人工点名不被覆盖")

# ── B. 三套视频 prompt ────────────────────────────────────
seg = {
    "id": "E01-01",
    "blocking": "甲居左、乙居右，相向而立。",
    "soundscape": "风声",
    "music": "无",
    "cuts": [
        {"shot": "甲抬手", "camera": "Static Shot", "size": "medium"},
        {"shot": "乙回身", "camera": "Push In", "size": "close"},
    ],
}
md = agn.build_seedance_markdown(seg)
check(md.count("【镜头连续性】") == 1, "Agnes 源 markdown 只在第 2 镜加连贯段")
parsed = agn.parse_seedance(md)
check(bool(parsed["shots"][0].get("continuity")) is False, "Agnes 第 1 镜无连贯约束")
check(agn.CUT_CONTINUITY_LINE in parsed["shots"][1]["continuity"], "Agnes 第 2 镜解析出连贯约束")
ap = agn.to_agnes_prompt(parsed)
check(agn.CUT_CONTINUITY_LINE in ap, "Agnes 视频 prompt 真带连贯约束")
check("甲居左、乙居右" in ap, "Agnes 视频 prompt 的 blocking 未丢")

js_sb = """
const m = await import('%s');
const seg = { id: 'E01-01', blocking: '甲居左、乙居右。', cuts: [
  { shot: '甲抬手' }, { shot: '乙回身' } ] };
const one = { ...seg, cuts: [seg.cuts[0]] };
console.log(JSON.stringify({
  two: m.seedancePrompt(seg, {}).prompt,
  one: m.seedancePrompt(one, {}).prompt,
}));
""" % SB
sb = node_eval(js_sb)
check(sb["two"].count("【镜头连续性】") == 1, "Seedance md 第 2 镜加连贯段")
check("【镜头连续性】" not in sb["one"], "Seedance 单镜不加连贯段")

h3 = board._build_h3_zh(seg, [])
check("甲居左、乙居右" in h3, "H3 首次带上 blocking")
check(h3.count("【镜头连续性】") == 1, "H3 第 2 镜加连贯段")
check("【镜头连续性】" not in board._build_h3_zh(
    {"cuts": [seg["cuts"][0]], "blocking": seg["blocking"]}, []), "H3 单镜不加连贯段")
src = src_of("board.py")
check("'blocking': blocking" in src, "board 调用点把 blocking 传给 H3 拼装")

# ── C. ⑧关键帧提示词 ─────────────────────────────────────
chars = [{"name": "甲"}, {"name": "乙"}]
cut_without = dict(seg["cuts"][1], rollCall="甲（左，正面）、乙（右，正面）。人数：2 人。")
p0 = kf.build_prompt(cut_without, seg, "演武台", "日光", chars, [], True)
p1 = kf.build_prompt(cut_without, seg, "演武台", "日光", chars, [], True,
                     continuity=kf.CUT_CONTINUITY_LINE)
check("【镜头连续性】" not in p0, "关键帧默认无连贯行")
check(kf.CUT_CONTINUITY_LINE in p1, "关键帧第 2 镜起有连贯行")
_roll = "【出场点名（只定义谁在画面哪个位置、朝向与人数；换机位只改这一段）】"
check(p0.split(_roll)[1].split("\n")[0]
      == p1.split(_roll)[1].split("\n")[0],
      "连贯行独立于【出场点名】段，点名段逐字不变")

# ── D. 常量一致 ───────────────────────────────────────────
sb_src = (ROOT / "skills" / "novel-storyboard" / "scripts" / "novel-storyboard.mjs").read_text(
    encoding="utf-8")
m = re.search(r"export const CUT_CONTINUITY_LINE = '([^']*)';", sb_src)
check(bool(m), "JS 侧存在 CUT_CONTINUITY_LINE 常量")
check(m.group(1) == board.CUT_CONTINUITY_LINE if m else False, "H3/board 与 Seedance 连贯文案一致")
check(agn.CUT_CONTINUITY_LINE == board.CUT_CONTINUITY_LINE, "Agnes 与 H3 连贯文案一致")
check(kf.CUT_CONTINUITY_LINE == board.CUT_CONTINUITY_LINE, "关键帧与视频 prompt 连贯文案一致")

print("通过 %d 项，失败 %d 项" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
