#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⑦ 走位句归属回归自测：sceneId 不能当全局键。

背景（真实事故）：sceneId 只是「本集第几个布景」，每集都从 S01 重新编号，
同一集里两场也可能都叫 S01。旧版 seed / 合并都用 `map[sceneId] = blocking`，
于是后一集的走位句覆盖前一集 —— E01 的走位句被 E02 覆盖，凭空出现 E02 才有的
角色（执法长老被玄衡叟顶替），下游 ⑦ 分镜与 ⑨ 提示词整条跟错。

本自测全部用合成数据，与具体小说/集数无关：
  [1] 两集共用 sceneId S01、cast 不同 → 各集拿自己的走位句，不串集；
  [2] 同集两场共用 sceneId S01 → 按 (集, 场次) 分别取；
  [3] 走位句含本场未出场角色 → 判定为错配，不采用并给出告警；
  [4] sceneId 与 staging 不一致（场景顺序漂移）→ 跳过该场并告警；
  [5] 源码守门：seed 映射键是 (集, 场次)，不是裸 sceneId。
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "webapp"), str(ROOT / "scripts")]

import board  # noqa: E402

passed = 0
failed = []


def check(cond, label, detail=""):
    global passed
    if cond:
        passed += 1
    else:
        failed.append(label + (" :: " + detail if detail else ""))


CAST = {
    "C01": {"id": "C01", "name": "甲"},
    "C02": {"id": "C02", "name": "乙"},
    "C03": {"id": "C03", "name": "丙"},
    "C04": {"id": "C04", "name": "丁"},
}


def sb_with(eps):
    """eps: {epno: [(sceneIndex, sceneId, [char ids]), ...]}"""
    out = {}
    for epno, scenes in eps.items():
        out[epno] = {
            "targetSeconds": 90,
            "scenes": [{"sceneIndex": i, "sceneId": sid, "characters": chars,
                        "lighting": "", "beats": []} for i, sid, chars in scenes],
        }
    return out


def board_with(seed):
    """seed: {epno: [(sceneIndex, sceneId, blocking), ...]}"""
    return {"episodes": [{"ep": epno,
                          "seedScenes": [{"sceneIndex": i, "sceneId": sid, "blocking": blk}
                                         for i, sid, blk in scenes]}
                         for epno, scenes in seed.items()]}


# ── [1] 两集共用 S01、cast 不同 ───────────────────────────
bd = board_with({
    1: [(1, "S01", "甲站着；乙坐着；丙在后。")],
    2: [(1, "S01", "甲站着；乙坐着；丁在后。")],
})
sb = sb_with({1: [(1, "S01", ["C01", "C02", "C03"])],
              2: [(1, "S01", ["C01", "C02", "C04"])]})
warns = board._merge_staging_blocking(sb, bd, CAST)
check(not warns, "不同集同 sceneId 不告警", str(warns))
check(sb[1]["scenes"][0].get("blocking") == "甲站着；乙坐着；丙在后。",
      "E01 用自己的走位句（不串到 E02）", sb[1]["scenes"][0].get("blocking"))
check(sb[2]["scenes"][0].get("blocking") == "甲站着；乙坐着；丁在后。",
      "E02 用自己的走位句", sb[2]["scenes"][0].get("blocking"))

# ── [2] 同集两场共用 S01 → 按场次分别取 ─────────────────
bd2 = board_with({1: [(1, "S01", "第1场走位。"), (2, "S01", "第2场走位。")]})
sb2 = sb_with({1: [(1, "S01", ["C01"]), (2, "S01", ["C01", "C02"])]})
board._merge_staging_blocking(sb2, bd2, CAST)
check(sb2[1]["scenes"][0].get("blocking") == "第1场走位。", "同集第1场取第1场")
check(sb2[1]["scenes"][1].get("blocking") == "第2场走位。", "同集第2场取第2场")

# ── [3] 走位句含本场未出场角色 → 不采用 + 告警 ────────────
bd3 = board_with({1: [(1, "S01", "甲站着；乙坐着；丁在后。")]})
sb3 = sb_with({1: [(1, "S01", ["C01", "C02", "C03"])]})
warns3 = board._merge_staging_blocking(sb3, bd3, CAST)
check(bool(warns3), "串入未出场角色时给出告警", str(warns3))
check("丁" in (warns3[0] if warns3 else ""), "告警里点名具体角色")
check(not sb3[1]["scenes"][0].get("blocking"),
      "错配的走位句不采用（下游回落按出场角色重建）",
      sb3[1]["scenes"][0].get("blocking"))

# ── [3b] 走位句只含本场 cast → 正常采用 ──────────────────
bd3b = board_with({1: [(1, "S01", "丙站在主殿；甲在中；乙在台阶。")]})
sb3b = sb_with({1: [(1, "S01", ["C01", "C02", "C03"])]})
w3b = board._merge_staging_blocking(sb3b, bd3b, CAST)
check(not w3b and sb3b[1]["scenes"][0].get("blocking"), "本场角色齐全时不误杀")

# ── [3c] 本场没登记角色（空场/群戏）→ 无从判断，不误杀 ──────
bd3c = board_with({1: [(1, "S01", "甲站着；乙坐着。")]})
sb3c = sb_with({1: [(1, "S01", [])]})
w3c = board._merge_staging_blocking(sb3c, bd3c, CAST)
check(not w3c and sb3c[1]["scenes"][0].get("blocking"),
      "本场无角色时不拦走位句", str(w3c))

# ── [4] sceneId 与 staging 不一致 → 跳过 + 告警 ───────────
bd4 = board_with({1: [(1, "S02", "别集的走位句。")]})
sb4 = sb_with({1: [(1, "S01", ["C01"])]})
warns4 = board._merge_staging_blocking(sb4, bd4, CAST)
check(bool(warns4) and "sceneId" in warns4[0], "sceneId 漂移时告警", str(warns4))
check(not sb4[1]["scenes"][0].get("blocking"), "sceneId 不一致的走位句不套用")

# ── [5] 源码守门 ─────────────────────────────────────────
_mjs = (ROOT / "skills" / "novel-storyboard" / "scripts" / "novel-storyboard.mjs").read_text(encoding="utf-8")
check("S:${epKey}:${sc.sceneIndex}" in _mjs, "seed 按 (集, 场次) 取走位句")
check("map.set(b.scene.sceneId" not in _mjs, "seed 不再用裸 sceneId 作键")

print("\n" + "=" * 60)
if failed:
    print("FAILED %d / %d" % (len(failed), passed + len(failed)))
    for f_ in failed:
        print("  - " + f_)
    sys.exit(1)
print("ALL PASS：%d 项" % passed)
