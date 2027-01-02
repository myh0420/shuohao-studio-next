# -*- coding: utf-8 -*-
"""分镜报告的点名制三门必须真检，不再显示「未提供 --roll-call，未检」。

背景：⑦ 生成链 `_validate_board` 默认挂 `--roll-call`，且 validate 前常驻跑
fix-roll-call 写回 cut.rollCall；但 ⑧ 报告渲染 `_render_run_reports` 漏传这个开关，
导致 storyboard-report.html 和根 report.html 里三门永远标 ⊘ 未检（实测 200 镜
全有 rollCall，带 --roll-call 复检三门全绿）。报告与生成链必须用同一开关。

纯函数 + 源码形状断言，不启动服务、不联网、不改文件。
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, WEBAPP  # noqa: E402
from _src import src_of  # noqa: E402  P186：board 拆子包后源码走 src_of 拼接
sys.path.insert(0, str(WEBAPP))
import board  # noqa: E402

_fail = 0


def check(label, cond, detail=""):
    global _fail
    print(("PASS " if cond else "FAIL ") + label + (("  " + detail) if detail else ""))
    if not cond:
        _fail += 1
    return bool(cond)


def main():
    # [1] 纯函数：与 _roll_call_assign_enabled 同一优先级（cfg > env > 默认开）
    old = os.environ.pop("SHUOHAO_ROLL_CALL_ASSIGN", None)
    try:
        check("默认开 → --roll-call", board._render_roll_call_args({}) == ["--roll-call"])
        check("cfg=0 关 → --no-roll-call",
              board._render_roll_call_args({"roll_call_assign": 0}) == ["--no-roll-call"])
        check("cfg=False 关 → --no-roll-call",
              board._render_roll_call_args({"roll_call_assign": False}) == ["--no-roll-call"])
        check("cfg=1 显式开 → --roll-call",
              board._render_roll_call_args({"roll_call_assign": 1}) == ["--roll-call"])
        os.environ["SHUOHAO_ROLL_CALL_ASSIGN"] = "0"
        check("env=0 且 cfg 未设 → --no-roll-call",
              board._render_roll_call_args({}) == ["--no-roll-call"])
        check("cfg 优先于 env", board._render_roll_call_args(
            {"roll_call_assign": 1}) == ["--roll-call"])
    finally:
        os.environ.pop("SHUOHAO_ROLL_CALL_ASSIGN", None)
        if old is not None:
            os.environ["SHUOHAO_ROLL_CALL_ASSIGN"] = old

    # [2] 源码形状：报告渲染真把开关接到 storyboard render 命令上
    src = src_of("board.py")
    start = src.index("def _render_run_reports(")
    seg = src[start:start + 2000]
    end = seg.find("\n    # ② 角色")
    if end > 0:
        seg = seg[:end]
    check("分镜报告渲染命令在本段内", '"render", str(board)' in seg)
    check("渲染命令接上点名制开关", "_render_roll_call_args()" in seg,
          "漏传的话三门会继续标未检")
    check("关闭时显式 --no-roll-call（不靠 env 默认值偷开）",
          '"--no-roll-call"' in src and '"--roll-call" if _roll_call_assign_enabled(cfg)' in src)

    print("FAILED %d 项" % _fail if _fail else "ALL PASS")
    if _fail:
        sys.exit(1)


if __name__ == "__main__":
    main()
