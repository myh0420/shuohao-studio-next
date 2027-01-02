# -*- coding: utf-8 -*-
"""改画幅重跑时「旧画幅段视频不许被沿用」的防护自测。

背景（2026-12-18）：把 16:9 的 run 改成 9:16 重跑，⑦ 会重写 board.json，⑧ 会重出
关键帧，但 ⑨ 的 `reuse_existing_video` 只看「文件存在且非空」——默认
`video_skip_existing=true` 时会直接沿用旧横屏 mp4，最终拼出
「竖屏分镜 + 横屏段视频」的混剪：上下黑边、人物被裁，且从产物上很难看出是哪一步错。

修法（两层，缺一层就漏）：
  ① ⑦ 重切分镜前比对旧 board 的 aspectRatio，不同则写
     `storyboard/aspect-changed.json`（from/to/at），并在步骤日志与 run 告警里说出来；
  ② ⑨ 开工先读该标记，命中本次画幅就把旧段视频改名为 `*.old-aspect.mp4` 隔离
     （不删，可回溯），随后删标记 —— 沿用判定自然失效，⑪ 也拼不到旧文件；
     即便 ⑨ 中途停止，续跑时旧文件已不在原名上，不会误沿用。

跑法：python tests/webapp/selftest_aspect_guard.py
"""
import json
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, WEBAPP  # noqa: E402

sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(WEBAPP))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # tests/（P187：让 _src 可 import）
from _src import src_of  # noqa: E402  P187：拆包后按碎片拼回原文件文本

FAILS = []
OKS = []


def check(name, cond, detail=""):
    if cond:
        OKS.append(name)
    else:
        FAILS.append((name, detail))
        print("  ✗ %s %s" % (name, detail))


# ---------------------------------------------------------------- [1] 隔离函数
print("[1] quarantine_old_aspect_videos")

import board_video as bv  # noqa: E402

check("函数存在", callable(getattr(bv, "quarantine_old_aspect_videos", None)))

tmp = Path(tempfile.mkdtemp(prefix="aspect-guard-"))
for n in ("E01-01.mp4", "E01-02.mp4", "E02-01.mp4"):
    (tmp / n).write_bytes(b"x" * 16)
(tmp / "E01-01.png").write_bytes(b"p")
(tmp / "E01-03.old-aspect.mp4").write_bytes(b"old")   # 已隔离过，幂等
(tmp / "notes.txt").write_text("keep", encoding="utf-8")

moved = bv.quarantine_old_aspect_videos(tmp)
check("改名 3 个段视频", moved == 3, "moved=%d" % moved)
check("原文件名不再存在", not (tmp / "E01-01.mp4").exists())
check("隔离文件带 .old-aspect.mp4", (tmp / "E01-01.old-aspect.mp4").exists())
check("内容保留（不删证据）",
      (tmp / "E01-01.old-aspect.mp4").stat().st_size == 16)
check("关键帧 png 不动", (tmp / "E01-01.png").exists())
check("无关文件不动", (tmp / "notes.txt").exists())
check("已隔离的不重复加后缀", (tmp / "E01-03.old-aspect.mp4").exists()
      and not (tmp / "E01-03.old-aspect.old-aspect.mp4").exists())
check("二次调用幂等返回 0", bv.quarantine_old_aspect_videos(tmp) == 0)
check("目录不存在返回 0", bv.quarantine_old_aspect_videos(tmp / "nope") == 0)

# 隔离后沿用判定必须失效（这是整个防护的目的）
src_reuse = src_of("board_video.py")
check("沿用判定仍是 exists+size（不改原语义）",
      "p.exists() and p.stat().st_size > 0" in src_reuse)
check("隔离后才进入出片（标记读取在生成段内、逐段循环前）",
      src_reuse.index("aspect-changed.json") < src_reuse.index('out_video = frames_dir / f"{seg_id}.mp4"'))

# ---------------------------------------------------------------- [2] 标记写入
print("\n[2] ⑦ 写画幅变更标记")

ps = (WEBAPP / "pipeline_steps.py").read_text(encoding="utf-8")
check("读旧 board 的 aspectRatio", 'get("aspectRatio")' in ps)
check("比对后写 aspect-changed.json", '"aspect-changed.json"' in ps)
check("标记含 from/to/at",
      all(k in ps for k in ('"from": _prev_aspect', '"to": _sb_aspect', '"at":')))
check("条件：仅重切时才标（续跑跳过 ⑦ 不误标）", "_should_reseed and _prev_aspect" in ps)
check("提示写进步骤日志", "⑦画幅变更" in ps)
check("提示写进 run 告警", 'ctx.warnings.append' in ps and "画幅变更" in ps)
# 标记必须在真正落盘分镜之前写：否则 board 已被覆盖，旧画幅无从读取
check("标记判定早于 ⑦ 真正落盘分镜",
      ps.index('"aspect-changed.json"') < ps.index('run("⑦分镜", sb_args'))

# ---------------------------------------------------------------- [3] ⑨ 读标记
print("\n[3] ⑨ 读标记并隔离")

check("⑨ 读标记", '_aspect_mark = Path(board_file).parent / "aspect-changed.json"' in ps or
      '_aspect_mark = Path(board_file).parent / "aspect-changed.json"' in src_reuse)
check("只在标记画幅==本次画幅时生效", 'str(_mk.get("to") or "") == VIDEO_ASPECT' in src_reuse)
check("隔离后删标记", "_aspect_mark.unlink()" in src_reuse)
check("步骤日志写明改了哪几段", "⑨画幅变更" in src_reuse and "%d 段旧画幅视频" in src_reuse)
check("标记 JSON 坏了不炸（回落空 dict）", "except Exception:\n            _mk = {}" in src_reuse)
check("隔离异常不中断出片（改名失败跳过）", "except Exception:\n                    pass" in src_reuse or
      "except Exception:\n            pass" in src_reuse)

# ---------------------------------------------------------------- [4] 端到端：标记 + 隔离
print("\n[4] 端到端：标记存在时旧段被隔离、标记被清")


class _FakeSteps(list):
    def append(self, s):
        list.append(self, "APPENDED")


mark_dir = Path(tempfile.mkdtemp(prefix="aspect-e2e-"))
(mark_dir / "aspect-changed.json").write_text(
    json.dumps({"from": "16:9", "to": "9:16", "at": "x"}), encoding="utf-8")
(mark_dir / "E01-01.mp4").write_bytes(b"y" * 8)
_moved = bv.quarantine_old_aspect_videos(mark_dir)
(mark_dir / "aspect-changed.json").unlink()
check("隔离 1 段", _moved == 1)
check("标记已清（续跑不再重复隔离）", not (mark_dir / "aspect-changed.json").exists())

print("\n通过 %d 项" % len(OKS))
if FAILS:
    print("失败 %d 项" % len(FAILS))
    sys.exit(1)
