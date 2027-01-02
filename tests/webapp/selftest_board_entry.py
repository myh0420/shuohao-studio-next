# -*- coding: utf-8 -*-
"""分镜看板（storyboard/board.html）入口回归自测。

背景（2026-12-18）：用户问「分镜看板没有入口」——board.html 一直被渲在 run 目录里，
界面上却没有任何按钮，只能去翻文件夹。本自测锁住四条链路：

  [1] 后端下发布尔标记：board_ready / board_json_ready / qc_ready
  [2] 列表卡片、详情弹窗、向导进度卡、交付页四处都有入口
  [3] 只有 board.json 的老 run 能按需补渲（POST /api/job/<id>/render-board）
  [4] 交付页导航只串真实存在的兄弟页面（缺文件不出现死链）

跑法：python tests/webapp/selftest_board_entry.py
"""
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, WEBAPP  # noqa: E402
from _src import JOBS_PARTS, src_of, src_path    # noqa: E402  P186/P190；P191 拆包后读碎片拼接
sys.path.insert(0, str(WEBAPP))

import delivery_page as dp  # noqa: E402

FAILS = []
OKS = []


def check(name, cond, detail=""):
    if cond:
        OKS.append(name)
        print("  ✓ %s" % name)
    else:
        FAILS.append(name)
        print("  ✗ %s%s" % (name, ("  —— " + detail) if detail else ""))


def _read(p):
    return Path(p).read_text(encoding="utf-8")


def main():
    server = _read(ROOT / "webapp" / "server.py")
    handlers = _read(src_path("handlers_jobs.py"))
    board = src_of("board.py")
    core = _read(WEBAPP / "static" / "core.js")
    jobs = _read(src_path("static/jobs.js"))

    print("\n[1] 后端标记与路由")
    check("_job_output_flags 下发 board_ready",
          'out["board_ready"] = (base / "storyboard" / "board.html").is_file()' in server)
    check("区分「没跑⑦」与「跑了没渲看板」", '"board_json_ready"' in server)
    check("QC 报告也有可用标记", '"qc_ready"' in server)
    check("注册 POST /render-board 路由",
          "'^/api/job/([^/]+)/render-board$', '_h_post_render_board'" in server)
    check("handler 存在且按需渲染", "def _h_post_render_board" in handlers
          and "render_board_html" in handlers)
    _board_fn = board.split("def render_board_html")[1].split("\ndef ")[0]
    check("render_board_html 只渲不重切（调 render 不调 check）",
          '"render"' in _board_fn and '"check"' not in _board_fn)
    check("缺 board.json 时明确拒绝", "⑦ 还没跑过" in board)

    print("\n[2] 四处前端入口")
    check("列表卡片有「看板」按钮",
          "'/storyboard/board.html', '🖼 看板'" in core and "j.board_ready" in core)
    check("卡片重绘签名含 board_ready", "j.board_ready ? 1 : 0" in core)
    check("详情弹窗有分镜看板按钮",
          "'/storyboard/board.html', '🖼 分镜看板'" in jobs)
    check("详情能就地补渲", "renderBoardFor(" in jobs and "/render-board" in jobs)
    check("⑦ 没跑过时按钮禁用并说明", "分镜看板（未生成）" in jobs)
    check("向导进度卡有看板入口", "🖼 分镜看板" in jobs and "job.board_ready" in jobs)

    print("\n[3] 按需补渲的安全边界")
    fn = board.split("def render_board_html")[1].split("\ndef ")[0]
    check("渲染走 run_checked（可被停止）", "run_checked(" in fn)
    check("有超时上限", "timeout=180" in fn)
    check("失败不抛异常而是回 ok=False", 'return {"ok": False' in fn)

    print("\n[4] 交付页导航")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "storyboard").mkdir()
        (root / "storyboard" / "board.html").write_text("<html></html>", encoding="utf-8")
        nav = dp._nav_html(root, root / "delivery.html")
        check("只串存在的页面", "board.html" in nav and "report.html" not in nav, nav[:120])
        check("相对路径可直接双击打开", 'href="storyboard/board.html"' in nav)
        (root / "report.html").write_text("<html></html>", encoding="utf-8")
        nav2 = dp._nav_html(root, root / "delivery.html")
        check("补齐后自动出现", "report.html" in nav2 and "board.html" in nav2)
        check("全都不存在时不出空 nav", dp._nav_html(Path(td) / "nope", root / "d.html") == "")
    tpl = dp.TEMPLATE
    check("模板留了 __NAV__ 占位", "__NAV__" in tpl)
    check("模板带导航样式", ".nav a{" in tpl)

    print("\n[5] JS 语法")
    node = None
    for cand in ("node", "node.exe"):
        try:
            subprocess.run([cand, "-v"], capture_output=True, timeout=20)
            node = cand
            break
        except Exception:
            continue
    if node:
        for f in ("core.js",) + JOBS_PARTS:
            r = subprocess.run([node, "--check", str(WEBAPP / "static" / f)],
                               capture_output=True, text=True, timeout=60)
            check("%s 语法通过" % f, r.returncode == 0, (r.stderr or "")[:200])
    else:
        print("  · 跳过：环境里没有 node")

    print("\n" + "=" * 62)
    if FAILS:
        print("✗ 失败 %d 项：%s" % (len(FAILS), "；".join(FAILS)))
        print("（通过 %d 项）" % len(OKS))
        return 1
    print("✓ 全部通过（%d 项）" % len(OKS))
    return 0


if __name__ == "__main__":
    sys.exit(main())
