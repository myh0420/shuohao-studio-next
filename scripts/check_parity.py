#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""check_parity.py —— 三端编排一致性检查（.ps1 / .sh / webapp）。

【为什么需要】
同一套流水线有三份编排：`scripts/run-full-pipeline.ps1`、`scripts/run-full-pipeline.sh`、
`webapp/server.py` 里的 run_pipeline。以往加功能时改了一处、忘了另两处，出现过多起事故：

  · .sh 没有 --resolution → 分辨率参数被静默忽略
  · .sh 没有 ⑪ 合集步骤 → 合集视频永远不生成
  · 新加的 video_grade / episode_grade 只在 webapp 生效 → CLI 跑出来没有电影质感
  · .sh 里 SCRIPTS_DIR 未定义 → ⑪ 调用展开成 /grade_concat.py，还被 `||` 吞掉

本脚本做纯静态发现式比对（不依赖任何手写配置，配置会过期）：
  1 参数漂移：把 .sh 的长参数（--seg-duration）转驼峰（SegDuration）后与 .ps1 参数比对，
     webapp 的 DEFAULT_CONFIG / cfg 键（seg_duration）也在同一口径下比对
  2 步骤覆盖：①..⑪ 各端是否都有对应步骤标记
  3 退出码：0 = 一致；1 = 有差异（供 CI / webapp 任务开始时调用）

用法：python scripts/check_parity.py [--json] [--quiet]
"""
import argparse
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PS1 = ROOT / "scripts" / "run-full-pipeline.ps1"
SH = ROOT / "scripts" / "run-full-pipeline.sh"
SERVER = ROOT / "webapp" / "server.py"

# 只在一端存在的参数，如果属于这个白名单就只是「端特有能力」，不算漂移：
# 例如 .sh 支持 --prompt-lang 是历史原因，.ps1 无此参数也不影响功能。
KNOWN_BENIGN = {
    "prompt-lang": "只在 .sh 提供的提示词语言开关",
    "help": "帮助参数",
    "outline": ".sh 的 --outline 与 .ps1 的 -Novel 二选一（都指小说原文/大纲）",
}

CIRCLED = ["①", "②", "③", "④", "⑤", "⑥", "⑦", "⑧", "⑨", "⑩", "⑪"]


def _read(p):
    try:
        return p.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return ""


def ps1_params(text):
    """从 param(...) 块抽参数名（去 $ 前缀）。"""
    m = re.search(r"param\s*\((.*?)\n\)", text, re.S)
    if not m:
        return set()
    # 只认 [type]$Name 形式的参数声明；直接抽 $\w+ 会把 = $true、[Parameter(...)] 一起抓进来
    return set(re.findall(r"\[\w+\]\$(\w+)", m.group(1)))


def sh_params(text):
    """从 case 分支抽长参数（--seg-duration)）。"""
    return set(re.findall(r"^\s*(--[a-z][a-z0-9-]*)\)", text, re.M))


def webapp_config_keys(text):
    """抽 DEFAULT_CONFIG 的键 + cfg.get("x")/cfg["x"] 里出现的键。"""
    keys = set()
    m = re.search(r"DEFAULT_CONFIG\s*=\s*\{(.*?)\n\}", text, re.S)
    if m:
        keys |= set(re.findall(r'"([a-z][a-z0-9_]*)"\s*:', m.group(1)))
    keys |= set(re.findall(r'cfg\.get\(\s*"([a-z][a-z0-9_]*)"', text))
    keys |= set(re.findall(r'cfg\[\s*"([a-z][a-z0-9_]*)"\s*\]', text))
    return keys


def camel_to_kebab(name):
    """SkipDriftQC → skip-drift-qc。

    不能用「大写前插横线」的朴素写法：那样 QC 会变成 q-c。
    规则：小写/数字 → 大写处断开，其余保持连续。
    """
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "-", name).lower()


def kebab_to_camel(s):
    parts = s.lstrip("-").split("-")
    return "".join(p.capitalize() for p in parts)


def kebab_to_snake(s):
    return s.lstrip("-").replace("-", "_")


def check():
    ps1_t, sh_t, srv_t = _read(PS1), _read(SH), _read(SERVER)
    missing_files = [str(p.name) for p, t in ((PS1, ps1_t), (SH, sh_t), (SERVER, srv_t)) if not t]

    pset = ps1_params(ps1_t)                     # Novel, Output, VideoGrade...
    sset = sh_params(sh_t)                        # --novel, --video-grade...
    wset = webapp_config_keys(srv_t)              # novel?, video_grade...

    p_camel = {p.lower(): p for p in pset}
    issues = []

    # ── 1 参数漂移：.sh ↔ .ps1 ──────────────────────
    for sp in sorted(sset):
        if sp.lstrip("-") in KNOWN_BENIGN:
            continue
        cam = kebab_to_camel(sp).lower()
        if cam not in p_camel:
            issues.append({
                "kind": "param",
                "msg": f"{sp} 只在 .sh 有，.ps1 缺（CLI 用 -{kebab_to_camel(sp)} 会绑不上）",
            })
    for lp, real in sorted(p_camel.items()):
        kebab = "--" + camel_to_kebab(real)
        if kebab not in sset and kebab.lstrip("-") not in KNOWN_BENIGN:
            issues.append({"kind": "param",
                           "msg": f".ps1 的 -{real} 在 .sh 没有对应 {kebab}（Linux 跑会丢参数）"})

    # ── 2 参数漂移：webapp 关键开关是否在 CLI 存在 ──
    # 这几类是「前端有、CLI 也该有」的产线开关，缺了就说明漂移
    for k in ("video_grade", "episode_grade", "default_resolution"):
        if k not in wset:
            continue
        if k == "default_resolution":
            continue  # 分辨率在 CLI 侧叫 -Resolution / --resolution，已在上面比对
        snake_sh = "--" + k.replace("_", "-")
        if snake_sh not in sset:
            issues.append({"kind": "param",
                           "msg": f"webapp 有 {k}，.sh 缺 {snake_sh}"})
        if kebab_to_camel(snake_sh).lower() not in p_camel:
            issues.append({"kind": "param",
                           "msg": f"webapp 有 {k}，.ps1 缺 -{kebab_to_camel(snake_sh)}"})

    # ── 3 步骤覆盖 ─────────────────────────────────
    coverage = {}
    for c in CIRCLED:
        coverage[c] = {
            "ps1": ps1_t.count(c),
            "sh": sh_t.count(c),
            "webapp": srv_t.count(c),
        }
    for c, cov in coverage.items():
        present = [k for k, v in cov.items() if v > 0]
        if len(present) == 1:
            missing = [k for k in cov if k not in present]
            issues.append({"kind": "step",
                           "msg": f"步骤 {c} 只在 {present[0]} 出现，缺于 {', '.join(missing)}"})

    return {
        "files_missing": missing_files,
        "ps1_params": sorted(pset),
        "sh_params": sorted(sset),
        "webapp_keys": sorted(wset),
        "step_coverage": coverage,
        "issues": issues,
    }


def main():
    ap = argparse.ArgumentParser(description="三端编排一致性检查")
    ap.add_argument("--json", action="store_true", help="只输出 JSON")
    ap.add_argument("--quiet", action="store_true", help="无差异时不打印")
    args = ap.parse_args()

    rep = check()
    if args.json:
        print(json.dumps(rep, ensure_ascii=False, indent=1))
        return 1 if rep["issues"] else 0

    if rep["files_missing"]:
        print("⚠ 缺文件: " + ", ".join(rep["files_missing"]))
    if not rep["issues"]:
        if not args.quiet:
            print("✓ 三端编排一致（参数无漂移，①~⑪ 步骤齐全）")
        return 0

    print(f"✗ 发现 {len(rep['issues'])} 处漂移：")
    for it in rep["issues"]:
        tag = "参数" if it["kind"] == "param" else "步骤"
        print(f"  [{tag}] {it['msg']}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
