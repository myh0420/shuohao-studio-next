#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""selftest_aigc.py — AIGC 隐式标识（P0-4）离线自测。

覆盖：
  1. 国标附录 E label 结构 / 首次写入传播者=生产者、传播编号=内容编号
  2. 内容编号稳定（同路径同编号、异集异编号）
  3. ffmpeg -metadata 参数形态
  4. 真实出片 + ffprobe 读回：默认写入、comment 与 AIGC 一致
  5. --no-aigc-label 零副作用（成片无标识）
  6. 带标识命令失败时降级重试（成片优先）
  7. AST 结构锁：finalize_episode 接入点 + pipeline_steps cfg 开关

不联网、不写 C 盘；临时产物落仓库 .tmp。
"""
import ast
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

# 统一路径锚点：tests/_paths.py 按标志文件向根，测试挪到更深层级也不会断。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, SCRIPTS as HERE, WEBAPP  # noqa: E402
sys.path.insert(0, str(HERE))
import finalize as F  # noqa: E402

passed = 0
failed = []


def check(cond, name):
    global passed
    if cond:
        passed += 1
    else:
        failed.append(name)


def _ffprobe_tags(fp):
    p = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format_tags", "-of", "json", str(fp)],
        capture_output=True, text=True)
    if p.returncode != 0:
        return {}
    return json.loads(p.stdout).get("format", {}).get("tags", {})


# [1] label 结构
lab = F.aigc_label("shuohao-studio", "id-123")
a = lab["AIGC"]
check(a["Label"] == "1", "Label=1 属于生成合成内容")
check(a["ContentProducer"] == "shuohao-studio", "服务提供者名称")
check(a["ProduceID"] == "id-123", "内容编号")
check(a["ContentPropagator"] == a["ContentProducer"], "首次写入传播者=生产者")
check(a["PropagateID"] == a["ProduceID"], "首次写入传播编号=内容编号")
check(a["ReservedCode1"] == "" and a["ReservedCode2"] == "", "预留字段存在且为空")
check(set(a) == {"Label", "ContentProducer", "ProduceID", "ReservedCode1",
                 "ContentPropagator", "PropagateID", "ReservedCode2"},
      "附录 E 七个字段齐全无多余")

# [2] 编号稳定
check(F.aigc_content_id("/x/run-A/E01_final.mp4") == F.aigc_content_id("/x/run-A/E01_final.mp4"),
      "同路径编号稳定（重导可复现）")
check(F.aigc_content_id("/x/run-A/E01_final.mp4") != F.aigc_content_id("/x/run-A/E02_final.mp4"),
      "异集编号不同")

# [3] metadata 参数
args = F.aigc_metadata_args(lab)
check(len(args) == 4 and args[0] == "-metadata" and args[2] == "-metadata", "两条 -metadata 参数")
check(args[1].startswith("comment={\"AIGC\":"), "comment 标准键含 AIGC JSON")
check(args[3].startswith("AIGC={\"AIGC\":"), "AIGC 自定义键含 AIGC JSON")
check(json.loads(args[1].split("=", 1)[1]) == json.loads(args[3].split("=", 1)[1]),
      "两个键的 JSON 值一致（同一条标识）")

# [4][5] 真实出片 / 关闭开关
base = ROOT / ".tmp" / "selftest_aigc"
shutil.rmtree(base, ignore_errors=True)
(base / "frames" / "episodes").mkdir(parents=True)
final = base / "final"
src = base / "frames" / "episodes" / "E01.mp4"
script = base / "script.json"
script.write_text(json.dumps({"episodes": [{"ep": 1, "dialogue": []}]}, ensure_ascii=False),
                  encoding="utf-8")


def _run_finalize(extra):
    cmd = [sys.executable, str(HERE / "finalize.py"),
           "--board", str(script), "--script", str(script),
           "--frames", str(base / "frames"), "--out", str(final), "--tts", "none"] + extra
    return subprocess.run(cmd, capture_output=True, text=True, timeout=180)


if subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=black:s=64x64:d=1",
                   "-c:v", "libx264", "-pix_fmt", "yuv420p", str(src)],
                  capture_output=True).returncode == 0:
    out = final / "E01_final.mp4"
    r = _run_finalize([])
    check(r.returncode == 0 and out.exists(), "默认出片成功")
    t = _ffprobe_tags(out)
    check("AIGC" in t and "comment" in t, "成片元数据含 AIGC + comment")
    if "AIGC" in t:
        payload = json.loads(t["AIGC"])
        check("AIGC" in payload, "AIGC 键的值是附录 E JSON")
        check(payload["AIGC"]["Label"] == "1" and payload["AIGC"]["ProduceID"],
              "读回 Label / ProduceID 有效")
    check(json.loads(t.get("comment", "{}")) == json.loads(t.get("AIGC", "{}")),
          "comment 与 AIGC 读回一致")
    # 关闭开关
    if out.exists():
        out.unlink()
    shutil.rmtree(final, ignore_errors=True)
    final.mkdir()
    r = _run_finalize(["--no-aigc-label"])
    check(r.returncode == 0 and out.exists(), "--no-aigc-label 仍出片")
    t2 = _ffprobe_tags(out)
    check("AIGC" not in t2 and "comment" not in t2, "--no-aigc-label 元数据零副作用")
else:
    failed.append("ffmpeg 不可用，跳过真实出片组（环境限制，非功能失败）")
    print("  ! ffmpeg 不可用，跳过真实出片组")

# [6] 降级重试结构锁：finalize_episode 里 meta_args 失败会走 retry
fin_src = (HERE / "finalize.py").read_text(encoding="utf-8")
check("retry = subprocess.run(retry" in fin_src or "subprocess.run(retry" in fin_src,
      "带标识失败时降级重试成片优先")
check("+faststart+use_metadata_tags" in fin_src, "movflags 合并 use_metadata_tags")
check("--no-aigc-label" in fin_src and "--aigc-producer" in fin_src, "CLI 开关存在")

# [7] AST：pipeline_steps cfg 开关
ps_src = (ROOT / "webapp" / "pipeline_steps.py").read_text(encoding="utf-8")
check('cfg.get("skip_aigc_label")' in ps_src, "pipeline_steps 读 skip_aigc_label")
check('cfg.get("aigc_producer")' in ps_src, "pipeline_steps 读 aigc_producer")
ast.parse(fin_src)
ast.parse(ps_src)
check(True, "两个改动文件 AST 合法")

shutil.rmtree(base, ignore_errors=True)
if failed:
    print("\n失败 %d 项：" % len(failed))
    for f in failed:
        print("  ✗", f)
    raise SystemExit(1)
print("\n✓ %d 项 AIGC 隐式标识自测全部通过" % passed)
