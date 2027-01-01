#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R2 节奏画像：把 R1 的 `probe.json` 压成 `pace_baseline.json`——一份能直接喂给 talk 的参数表。

R1 回答"这条片长什么样"，R2 回答"所以我们的片该用什么参数"：

| 基线字段 | 来自 R1 | 被 talk 的哪一步消费 |
|---|---|---|
| `avg_shot_sec` / `shot_len_p10` / `shot_len_p90` | 镜长分布 | T3 `plan_shots()` 的 `min_shot` / `max_shot` |
| `cut_rate_per_10s` | 开场切点密度 | T3 换板节奏（前 20s 加密） |
| `speech_rate_cps` | 字幕字数 / 覆盖时长 | T2 edge-tts `--rate` |
| `mean_db` / `peak_db` | 响度测量 | T5 混音目标（默认仍 −14 LUFS，只作参考） |
| `silence_ratio` | 静音占比 | 判"稿子是不是拖" |

`compare()` 是闭环质检：对自己的成片再跑一次 R1，和基线比四项，超阈值就报问题。

阈值（方案 v1 §6，R2 落地时按实测修正过两处）：
  * 语速偏离      > 15%         —— 相对基线，保留原值
  * 平均镜长偏离  > 30%         —— 相对基线，保留原值
  * 开场钩子      < 基线同窗切点数 —— 原方案写死"前 3 秒 ≥2 刀"，
                                     但参考片自己是图文口播时前 3 秒常常 0 刀，
                                     写死就会"自己比自己也报错"，改为与基线对齐
  * 静音占比      > 45% 或 比基线高 10 个百分点 —— 原方案写死 20%，
                                     实测正常 TTS 叙述天然 24–29%，写死会全片误报

用法：
  python scripts/pace_baseline.py <probe.json> [--out DIR] [--json]
  python scripts/pace_baseline.py <probe.json> --compare <成片_probe.json>
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

# 默认混音目标与口播一致
LUFS_TARGET = -14.0
# 节奏参数的兜底区间：参考片再极端，也别把口播拖成幻灯片或切碎
MIN_SHOT_RANGE = (3.0, 6.0)
MAX_SHOT_RANGE = (8.0, 14.0)
RATE_BASE_CPS = 4.07        # edge-tts +0% 实测 4.07 字/秒（P1 标定）
RATE_LIMIT = 25.0           # 语速偏移上限 ±25%

# 闭环质检阈值（相对基线；绝对值只留静音上限，与 check_talk 的判死线一致）
TH_CPS = 0.15
TH_SHOT = 0.30
TH_SILENCE_ABS = 0.45
TH_SILENCE_DELTA = 0.10


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def format_rate(pct):
    """+18.0 → '+18%'（edge-tts 只认整数字符串）。"""
    return "%+d%%" % int(round(pct))


def build_baseline(probe, src=None):
    """probe.json → pace_baseline.json（含 advice 段）。"""
    media = probe.get("media") or {}
    st = probe.get("shot_stats") or {}
    sil = probe.get("silence") or {}
    loud = probe.get("loudness") or {}
    sp = probe.get("speech") or {}

    avg = float(st.get("avg") or 0.0)
    p10 = float(st.get("p10") or 0.0)
    p90 = float(st.get("p90") or 0.0)

    mean_db = loud.get("lufs")
    try:
        mean_db = float(mean_db)
        if not math.isfinite(mean_db):
            mean_db = None
    except (TypeError, ValueError):
        mean_db = None
    peak_db = loud.get("tp")
    try:
        peak_db = float(peak_db)
        if not math.isfinite(peak_db):
            peak_db = None
    except (TypeError, ValueError):
        peak_db = None

    cps = sp.get("cps")
    cps = float(cps) if cps else None

    base = {
        "version": 1,
        "src": str(src or probe.get("src") or ""),
        "built_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "total_sec": float(media.get("total_sec") or 0.0),
        "shots": int(st.get("count") or 0),
        "avg_shot_sec": round(avg, 3),
        "shot_len_p10": round(p10, 3),
        "shot_len_p90": round(p90, 3),
        "shot_len_min": round(float(st.get("min") or 0.0), 3),
        "shot_len_max": round(float(st.get("max") or 0.0), 3),
        "cut_rate_per_10s": list(probe.get("cut_rate_per_10s") or []),
        "silence_ratio": round(float(sil.get("ratio") or 0.0), 4)
        if sil.get("ratio") is not None else None,
        "silence_max_run": sil.get("max_run"),
        "mean_db": round(mean_db, 2) if mean_db is not None else None,
        "peak_db": round(peak_db, 2) if peak_db is not None else None,
        "speech_rate_cps": round(cps, 2) if cps else None,
        "subtitle_cues": (probe.get("subtitle") or {}).get("cues") or 0,
    }

    # ── advice：把画像翻译成 talk 能直接用的旋钮 ──
    mn = _clamp(p10 or 4.5, *MIN_SHOT_RANGE) if p10 else 4.5
    mx = _clamp(p90 or 9.0, *MAX_SHOT_RANGE) if p90 else 12.0
    if mx - mn < 2.0:
        mx = min(MAX_SHOT_RANGE[1], mn + 2.0)
    # 开场钩子：前 20 秒切点密度（参考片前两个 bin）
    head = base["cut_rate_per_10s"][:2]
    hook_cuts = sum(head) if head else 0
    # 前 3 秒切点数单独记一份：闭环"开场有没有钩子"要跟基线对齐，不能写死 2
    hook3 = 0
    for c in probe.get("cuts") or []:
        try:
            t = float(c.get("t")) if isinstance(c, dict) else float(c)
        except (TypeError, ValueError):
            continue
        if t < 3.0:
            hook3 += 1

    rate_pct = 0.0
    rate_src = "default"
    if cps:
        rate_pct = _clamp((cps / RATE_BASE_CPS - 1.0) * 100.0, -RATE_LIMIT, RATE_LIMIT)
        rate_src = "baseline"

    lufs = _clamp(mean_db, -20.0, -11.0) if mean_db is not None else LUFS_TARGET

    base["advice"] = {
        "min_shot": round(mn, 2),
        "max_shot": round(mx, 2),
        "hook_cuts_20s": hook_cuts,
        "hook_cuts_3s": hook3,
        "talk_rate": format_rate(rate_pct),
        "talk_rate_pct": round(rate_pct, 1),
        "talk_rate_source": rate_src,
        "talk_cps_hint": round(cps, 2) if cps else None,
        "lufs_target": round(lufs, 1),
        "note": "语速/镜长直接可用；响度只作参考，T5 默认仍落 −14 LUFS",
    }
    return base


def compare(probe, baseline):
    """成片 probe vs 基线 → (problems, facts)。四项硬阈值，见模块头。"""
    problems, facts = [], {}
    st = probe.get("shot_stats") or {}
    sil = probe.get("silence") or {}
    sp = probe.get("speech") or {}
    b_avg = float(baseline.get("avg_shot_sec") or 0.0)
    b_cps = baseline.get("speech_rate_cps")

    avg = float(st.get("avg") or 0.0)
    if b_avg > 0 and avg > 0:
        dev = (avg - b_avg) / b_avg
        facts["shot_dev_pct"] = round(dev * 100, 1)
        if abs(dev) > TH_SHOT:
            problems.append("平均镜长 %.2fs 偏离基线 %.2fs 达 %+.0f%%（阈值 ±%.0f%%）"
                            % (avg, b_avg, dev * 100, TH_SHOT * 100))

    cps = sp.get("cps")
    if cps and b_cps:
        dev = (cps - b_cps) / b_cps
        facts["cps_dev_pct"] = round(dev * 100, 1)
        if abs(dev) > TH_CPS:
            problems.append("语速 %.2f 字/秒 偏离基线 %.2f 达 %+.0f%%（阈值 ±%.0f%%）"
                            % (cps, b_cps, dev * 100, TH_CPS * 100))

    cuts = probe.get("cuts") or []
    # cuts 可能是 [3.2,…]，也可能是 [{'t':3.2,'src':'diff'},…]（R1 双信号合并后的写法）
    times = []
    for c in cuts:
        try:
            times.append(float(c.get("t")) if isinstance(c, dict) else float(c))
        except (TypeError, ValueError):
            continue
    hook = sum(1 for t in times if t < 3.0)
    base_hook3 = int((baseline.get("advice") or {}).get("hook_cuts_3s") or 0)
    facts["hook_cuts_3s"] = hook
    facts["baseline_hook_cuts_3s"] = base_hook3
    # 要求"不比参考片更闷"：基线前 3 秒有 N 刀，成片至少也得 N 刀
    if base_hook3 and hook < base_hook3:
        problems.append("前 3 秒只有 %d 个切点（基线 %d 个，开场比参考片更闷）"
                        % (hook, base_hook3))

    ratio = sil.get("ratio")
    if ratio is not None:
        ratio = float(ratio)
        b_ratio = baseline.get("silence_ratio")
        facts["silence_ratio"] = round(ratio, 4)
        if ratio > TH_SILENCE_ABS:
            problems.append("静音占比 %.0f%% 超过上限 %.0f%%（几乎没人声）"
                            % (ratio * 100, TH_SILENCE_ABS * 100))
        elif b_ratio is not None and ratio > float(b_ratio) + TH_SILENCE_DELTA:
            problems.append("静音占比 %.0f%% 比基线 %.0f%% 高 %.0f 个百分点（稿子偏拖）"
                            % (ratio * 100, float(b_ratio) * 100,
                               (ratio - float(b_ratio)) * 100))
    return problems, facts


def fmt_baseline(b):
    ad = b.get("advice") or {}
    L = ["节奏画像：%s" % Path(b.get("src", "")).name]
    L.append("  片长 %.2fs · %d 镜 · 均 %.2fs（p10 %.2f / p90 %.2f）"
             % (b.get("total_sec", 0), b.get("shots", 0), b.get("avg_shot_sec", 0),
                b.get("shot_len_p10", 0), b.get("shot_len_p90", 0)))
    L.append("  开场切点  %s" % " / ".join(str(x) for x in b.get("cut_rate_per_10s") or []))
    L.append("  静音占比  %s" % ("%.1f%%" % (b["silence_ratio"] * 100)
                                 if b.get("silence_ratio") is not None else "—"))
    L.append("  响度      %s / %s" % (
        "%.1f LUFS" % b["mean_db"] if b.get("mean_db") is not None else "不可测",
        "%.1f dBTP" % b["peak_db"] if b.get("peak_db") is not None else "—"))
    L.append("  语速      %s" % ("%.2f 字/秒" % b["speech_rate_cps"]
                                 if b.get("speech_rate_cps") else "—（无字幕）"))
    L.append("  建议参数  min_shot %.1fs · max_shot %.1fs · rate %s%s · LUFS %.1f"
             % (ad.get("min_shot", 0), ad.get("max_shot", 0), ad.get("talk_rate", "+0%"),
                "" if ad.get("talk_rate_source") == "baseline" else "（默认，无字幕）",
                ad.get("lufs_target", LUFS_TARGET)))
    return "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description="R2 节奏画像（probe.json → pace_baseline.json）")
    ap.add_argument("probe", help="R1 产出的 probe.json")
    ap.add_argument("--out", default="", help="产出目录（默认与 probe.json 同目录）")
    ap.add_argument("--compare", default="", help="再传一条成片 probe.json 做闭环比对")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    pp = Path(a.probe).resolve()
    if not pp.exists():
        print("找不到 probe.json：%s" % pp, file=sys.stderr)
        return 1
    probe = json.loads(pp.read_text(encoding="utf-8"))
    base = build_baseline(probe)
    out = Path(a.out).resolve() if a.out else pp.parent
    (out / "pace_baseline.json").write_text(
        json.dumps(base, ensure_ascii=False, indent=1), encoding="utf-8")

    problems = []
    if a.compare:
        cp = Path(a.compare).resolve()
        if not cp.exists():
            print("找不到对照 probe.json：%s" % cp, file=sys.stderr)
            return 1
        other = json.loads(cp.read_text(encoding="utf-8"))
        problems, facts = compare(other, base)
        base["compare"] = {"against": str(cp), "facts": facts,
                           "problems": problems, "at": time.strftime("%Y-%m-%d %H:%M:%S")}
        (out / "pace_baseline.json").write_text(
            json.dumps(base, ensure_ascii=False, indent=1), encoding="utf-8")

    if a.json:
        print(json.dumps(base, ensure_ascii=False, indent=1))
    else:
        print(fmt_baseline(base))
        if a.compare:
            if problems:
                print("闭环比对：✗ %d 项超阈值" % len(problems))
                for x in problems:
                    print("  ✗ %s" % x)
            else:
                print("闭环比对：✓ 四项都在阈值内")
        print("已写: %s" % str(out / "pace_baseline.json"))
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
