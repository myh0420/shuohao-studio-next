# -*- coding: utf-8 -*-
"""⑨ 视频「只补未生成 / 单段重出」纯函数守卫（2026-12-03）。

三个前端按钮（只补缺失 / 视频画廊单段重出 / 画廊内滚动）背后的判定逻辑
必须是可直测的纯函数，否则内联在 handler 里无法断言：
  [1] list_board_seg_ids：按 episode 顺序列段 id、去重、容错
  [2] plan_missing_video_segs：mp4 不存在/空文件算缺失、非空算已生成
  [3] seg_ids_to_eps：段 id 提取集号（去重保序、非法忽略）
  [4] 结构锁：generate_videos_for_board 有 only_segs 参数且优先于 only_eps；
      allowed 过滤用 only_segs；路由 + 前端按钮/CSS 都在

用法：python tests/video/selftest_video_regen.py
"""
import ast
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, WEBAPP, STATIC  # noqa: E402
sys.path.insert(0, str(WEBAPP))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # tests/（P187：让 _src 可 import）
from _src import src_of, src_path# noqa: E402  P187：拆包后按碎片拼回原文件文本
import board_video as board  # noqa: E402

passed = 0
failures = []


def check(cond, label, detail=""):
    global passed
    if cond:
        passed += 1
        print("  ✓ " + label)
    else:
        failures.append(label)
        print("  ✗ " + label + (("  ← " + detail) if detail else ""))


def _write_board(tmp, episodes):
    import json
    p = Path(tmp) / "board.json"
    p.write_text(json.dumps({"episodes": episodes}, ensure_ascii=False), encoding="utf-8")
    return str(p)


# ── [1] list_board_seg_ids ────────────────────────────────────────
print("[1] list_board_seg_ids")
tmp = tempfile.mkdtemp(prefix="vregen-")
bp = _write_board(tmp, [
    {"ep": 1, "segments": [{"id": "E01-01"}, {"id": "E01-02"}, {"id": "E01-02"}]},
    {"ep": 2, "segments": [{"id": "E02-01"}, {"id": ""}, {"id": None}]},
])
ids = board.list_board_seg_ids(bp)
check(ids == ["E01-01", "E01-02", "E02-01"], "按集顺序、去重、跳过空 id", str(ids))
check(board.list_board_seg_ids(str(Path(tmp) / "none.json")) == [], "board 不存在返回 []")
bad = Path(tmp) / "bad.json"
bad.write_text("{ not json", encoding="utf-8")
check(board.list_board_seg_ids(str(bad)) == [], "坏 JSON 返回 [] 不抛")

# ── [2] plan_missing_video_segs ───────────────────────────────────
print("[2] plan_missing_video_segs")
frames = Path(tmp) / "frames"
frames.mkdir()
(frames / "E01-01.mp4").write_bytes(b"x" * 1024)      # 正常
(frames / "E01-02.mp4").write_bytes(b"")              # 空文件
# E02-01.mp4 完全不存在
missing, existing = board.plan_missing_video_segs(bp, str(frames))
check(missing == ["E01-02", "E02-01"], "空文件+不存在 → 缺失", str(missing))
check(existing == ["E01-01"], "非空 → 已生成", str(existing))
# min_bytes 可调
m2, e2 = board.plan_missing_video_segs(bp, str(frames), min_bytes=2048)
check(m2 == ["E01-01", "E01-02", "E02-01"] and e2 == [], "min_bytes 提高后 1KB 也算缺失", str(m2))
# frames 目录不存在：全缺失，不抛
m3, e3 = board.plan_missing_video_segs(bp, str(Path(tmp) / "nofolder"))
check(len(m3) == 3 and e3 == [], "frames 不存在 → 全缺失不抛", str(m3))

# ── [3] seg_ids_to_eps ────────────────────────────────────────────
print("[3] seg_ids_to_eps")
eps = board.seg_ids_to_eps(["E01-01", "E01-02", "E03-01", "E01-03", "bad", "E12-02", None])
check(eps == [1, 3, 12], "集号提取、去重保序、非法忽略", str(eps))
check(board.seg_ids_to_eps([]) == [] and board.seg_ids_to_eps(None) == [], "空输入返回 []")

# ── [4] 结构锁 ───────────────────────────────────────────────────
print("[4] 结构锁")
src = src_of("board_video.py")
tree = ast.parse(src)
fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
          and n.name == "generate_videos_for_board")
args = [a.arg for a in fn.args.args]
check("only_segs" in args, "generate_videos_for_board 有 only_segs 参数")
check(args.index("only_segs") > args.index("only_eps"), "only_segs 在 only_eps 之后（兼容旧位置调用）")
check("if only_segs:" in src and "allowed = set(str(x) for x in only_segs)" in src,
      "only_segs 优先构造 allowed")

server = (WEBAPP / "server.py").read_text(encoding="utf-8")
check("regen-missing-videos" in server and "regen-video-seg" in server
      and "/videos$'" in server and "_h_get_job_videos" in server,
      "三个新路由已注册")
handlers = (src_path("handlers_jobs.py")).read_text(encoding="utf-8")
for name in ("_spawn_video_seg_job", "_h_post_regen_missing_videos",
             "_h_post_regen_video_seg", "_h_get_job_videos"):
    check(("def " + name) in handlers, "handler 存在: " + name)
check("keep_other_manifest=True" in handlers, "重拼受影响集时保留其它集清单")

jobs_js = (STATIC / "jobs.js").read_text(encoding="utf-8")
gal_js = (STATIC / "gallery.js").read_text(encoding="utf-8")
css = (STATIC / "app.css").read_text(encoding="utf-8")
check("regenMissingVideos" in jobs_js and "只补缺失视频" in jobs_js, "详情弹窗有「只补缺失视频」按钮")
check("loadVideoGallery" in jobs_js and "视频画廊" in jobs_js, "详情弹窗有「视频画廊」按钮")
check("async function loadVideoGallery" in gal_js and "regenVideoSeg" in gal_js,
      "视频画廊 + 单段重出函数已实现")
check("rp-gallery-scroll" in gal_js and "rp-gallery-scroll" in css, "画廊滚动 class 前后端一致")
check("max-height: 360px" in css and "overflow-y: auto" in css, "画廊容器固定高度+内部滚动")

# 构建号两处一致
import json as _json
core = (STATIC / "core.js").read_text(encoding="utf-8")
build_json = _json.loads((STATIC / "app-build.json").read_text(encoding="utf-8"))
import re as _re
m = _re.search(r"const APP_BUILD = '([^']+)'", core)
check(bool(m) and m.group(1) == build_json.get("build"), "APP_BUILD 与 app-build.json 构建号一致")

print("\n通过 %d 项，失败 %d 项" % (passed, len(failures)))
if failures:
    print("失败项：\n  - " + "\n  - ".join(failures))
    sys.exit(1)
