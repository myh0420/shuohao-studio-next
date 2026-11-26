#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""流水线顺序自测：③圣经卡前移到 ②角色 与 ④美术 之间。

锁住四件事，防未来改动把顺序悄悄改回去：
  [1] 后端 PIPELINE 顺序：② → ③ → ④ → ⑤ → ⑥ → ⑦ → ⑧ → ⑩ → ⑨ → ⑪ → ⑫
  [2] 前端 STEP_NODES 顺序与后端一致（步进模式不能与自动模式错开）
  [3] ③ 函数体对 art/script/staging 零引用（前移的前提：无隐藏依赖）
  [4] 门控归属不变：③ 仍 gate=assets_chars，消费 ten-view 的 ⑧/⑩ 仍在 ⑥ 之后

纯文本/AST 检查，不 import pipeline_steps（避免加载重依赖），离线可跑。
用法：python scripts/selftest_pipeline_order.py
"""
import ast
import re
from pathlib import Path

import sys
# 统一路径锚点：tests/_paths.py 按标志文件向根，测试挪到更深层级也不会断。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, SCRIPTS as HERE, WEBAPP  # noqa: E402
PIPELINE_PY = ROOT / "webapp" / "pipeline_steps.py"
WIZARD_JS = ROOT / "webapp" / "static" / "wizard.js"

passed = 0
failed = []


def check(cond, label, detail=""):
    global passed
    if cond:
        passed += 1
    else:
        failed.append(label + (" :: " + detail if detail else ""))


def parse_pipeline(src):
    """从 AST 里抠出 PIPELINE = [...] 的 (label, gate) 有序列表。"""
    tree = ast.parse(src)
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
        if "PIPELINE" not in targets or not isinstance(node.value, ast.List):
            continue
        out = []
        for elt in node.value.elts:
            if not isinstance(elt, ast.Call):
                out.append(("?", None))
                continue
            label = None
            if elt.args and isinstance(elt.args[0], ast.Constant):
                label = str(elt.args[0].value)
            gate = None
            for kw in elt.keywords:
                if kw.arg == "gate" and isinstance(kw.value, ast.Constant):
                    gate = str(kw.value.value)
            out.append((label, gate))
        return out
    return None


def parse_step_nodes(src):
    """从 wizard.js 的 STEP_NODES 抠出 key 顺序。"""
    m = re.search(r"const\s+STEP_NODES\s*=\s*\[(.*?)\n\];", src, re.S)
    if not m:
        return []
    return re.findall(r"\{\s*key:\s*'([^']+)'", m.group(1))


src = PIPELINE_PY.read_text(encoding="utf-8")
wiz = WIZARD_JS.read_text(encoding="utf-8")

# [1] 后端顺序
pairs = parse_pipeline(src)
check(pairs is not None, "[1] PIPELINE 列表可解析")
if pairs:
    labels = [p[0] for p in pairs]
    gates = {p[0]: p[1] for p in pairs}
    idx = {lab: i for i, lab in enumerate(labels)}

    def order(*want):
        return all(lab in idx for lab in want) and [idx[l] for l in want] == sorted(idx[l] for l in want)

    check(order("②角色", "③圣经卡", "④美术"), "[1] ②角色 → ③圣经卡 → ④美术", str(labels))
    check(order("④美术", "⑤剧本", "⑥站位", "⑦分镜", "⑧关键帧"),
          "[1] ④→⑤→⑥→⑦→⑧ 顺序未变", str(labels))
    check(idx.get("⑩漂移检测", -1) < idx.get("⑨视频", 10 ** 6),
          "[1] ⑩漂移检测仍在 ⑨视频 之前", str(labels))

# [2] 前端步进顺序
keys = parse_step_nodes(wiz)
check(keys, "[2] STEP_NODES 可解析")
if keys:
    try:
        check(keys.index("characters") < keys.index("assets_chars") < keys.index("art"),
              "[2] 前端 ②角色 → ③圣经卡 → ④美术", str(keys))
    except ValueError as e:
        check(False, "[2] 前端节点键齐全", str(e))
    check(keys.index("assets_chars") < keys.index("script"), "[2] ③ 在 ⑤剧本 之前", str(keys))

# [3] ③ 函数体零隐藏依赖
tree = ast.parse(src)
fn = None
for node in tree.body:
    if isinstance(node, ast.FunctionDef) and node.name == "_S9_cast":
        fn = node
        break
check(fn is not None, "[3] _S9_cast 函数存在")
if fn:
    seg = ast.get_source_segment(src, fn) or ""
    for dep in ("art_file", "script_file", "staging_file"):
        check(dep not in seg, "[3] ⑥ 不引用 %s" % dep)

# [4] 门控归属不变 + 消费方仍在后面
if pairs:
    check(gates.get("③圣经卡") == "assets_chars", "[4] ③ gate 仍为 assets_chars", str(gates.get("③圣经卡")))
    check(gates.get("②角色") == "characters" and gates.get("④美术") == "art"
          and gates.get("⑤剧本") == "script", "[4] ②④⑤ 门控归属不变", str(gates))
    check(idx.get("③圣经卡", -1) < idx.get("⑧关键帧", 10 ** 6)
          and idx.get("③圣经卡", -1) < idx.get("⑩漂移检测", 10 ** 6),
          "[4] 消费 ten-view 的 ⑧/⑩ 仍在 ③ 之后", str(labels))

# 构建号两处一致
core = (ROOT / "webapp" / "static" / "core.js").read_text(encoding="utf-8")
build_json = (ROOT / "webapp" / "static" / "app-build.json").read_text(encoding="utf-8")
m1 = re.search(r"const\s+APP_BUILD\s*=\s*'([^']+)'", core)
m2 = re.search(r'"build"\s*:\s*"([^"]+)"', build_json)
check(bool(m1 and m2) and m1.group(1) == m2.group(1),
      "[5] 构建号两处一致", "%s vs %s" % (m1.group(1) if m1 else None, m2.group(1) if m2 else None))

if failed:
    print("\n失败 %d 项：" % len(failed))
    for f in failed:
        print("  ✗", f)
    raise SystemExit(1)
print("\n✓ %d 项流水线顺序自测全部通过" % passed)
