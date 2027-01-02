# -*- coding: utf-8 -*-
"""任务详情「制作参数」真值解析回归自测。

背景（2026-12-18）：用户发现 10 集的任务点开详情弹窗变成「集数 5 / 单集时长 120」。
根因是详情直接渲染 job.config —— 分步任务的这份快照只是 config.json 的全局默认值
（index.html 里写死了 value="5" / value="120"），而这次 run 真正的参数在交付规格、
分镜与大纲里（10 集 × 90 秒）。更糟的是它还会被回填进表单，续跑就把任务改成 5×120。

本自测锁住：
  [1] 产物优先：交付规格 > 分镜 > 大纲 > run 快照 > 任务记录
  [2] 缺失如实标「未记录」，不用 False/默认值冒充用户设置
  [3] 与产物不符时给交叉校验告警
  [4] 文件变化后缓存失效
  [5] 前后端接线（GET /api/job 带 params、详情用 jobParamsBlock、表单回填吃 params）

跑法：python tests/webapp/selftest_run_params.py
"""
import ast
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, WEBAPP  # noqa: E402
sys.path.insert(0, str(WEBAPP))

import run_params as rp  # noqa: E402
from _src import src_norm, src_of, src_path  # noqa: E402  P189：handlers_jobs 已拆子包

FAILS = []
OKS = []


def check(name, cond, detail=""):
    if cond:
        OKS.append(name)
        print("  ✓ %s" % name)
    else:
        FAILS.append(name)
        print("  ✗ %s%s" % (name, ("  —— " + detail) if detail else ""))


def _write(p, obj):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def _make_run(base, episodes=10, per_episode=90.0, spec_eps=10, seg_each=11):
    """造一个最小 run 目录：run.json(5/120) + 大纲(10×90) + 分镜 + 交付规格。"""
    _write(base / "run.json", {
        "schema": 1,
        "config": {"default_episodes": 5, "default_episode_seconds": 120,
                   "default_genre": "仙侠古风", "default_look": "xianxia-cinematic",
                   "default_resolution": "720P", "video_grade": True},
    })
    _write(base / "outline" / "outline.json", {
        "params": {"episodes": episodes, "secondsPerEpisode": per_episode,
                   "genre": "原创极致反转玄幻修仙"},
        "episodes": [{"ep": i + 1} for i in range(episodes)],
    })
    cuts = [{"seconds": round(per_episode / seg_each, 3)}]
    _write(base / "storyboard" / "board.json", {
        "aspectRatio": "16:9",
        "episodes": [{"ep": i + 1,
                      "segments": [{"id": "E%02d-%02d" % (i + 1, j), "cuts": cuts}
                                   for j in range(1, seg_each + 1)]}
                     for i in range(episodes)],
    })
    _write(base / "storyboard" / "delivery-spec.json", {
        "episode_count": spec_eps,
        "segments": episodes * seg_each,
        "perEpisodeSeconds": {str(i + 1): per_episode for i in range(episodes)},
        "aspectRatio": "16:9", "resolution": "720P", "title": "测试剧",
    })
    _write(base / "storyboard" / "style-lock.json", {
        "genre": "原创极致反转玄幻修仙（抖音/红果爆款漫剧风格）",
        "look": "xianxia-cinematic", "aspectRatio": "16:9",
    })


def main():
    print("=" * 62)
    print("制作参数真值解析自测")
    print("=" * 62)

    job_cfg = {"default_episodes": 5, "default_episode_seconds": 120,
               "default_genre": "仙侠古风", "default_look": "xianxia-cinematic",
               "default_resolution": "720P", "video_grade": True,
               "video_first_frame": "keyframe", "video_ref_mode": "reference"}

    print("\n[1] 产物优先（任务记录是 5 集/120 秒，产物是 10 集/90 秒）")
    with tempfile.TemporaryDirectory() as td:
        base = Path(td) / "run-1"
        _make_run(base)
        got = rp.effective(str(base), job_cfg)
        by = {f["key"]: f for f in got["fields"]}
        check("集数=10", by.get("episodes", {}).get("value") == 10, str(by.get("episodes")))
        check("集数来源=交付规格锁", by.get("episodes", {}).get("source") == "spec",
              str(by.get("episodes", {}).get("source")))
        check("单集时长=90", by.get("episode_seconds", {}).get("value") == 90.0,
              str(by.get("episode_seconds")))
        check("单集时长来源=交付规格锁", by.get("episode_seconds", {}).get("source") == "spec")
        check("题材取画风锁", str(by.get("genre", {}).get("value", "")).startswith("原创极致反转"),
              str(by.get("genre", {}).get("value")))
        check("分辨率带画幅", by.get("resolution", {}).get("display") == "720P（16:9）",
              str(by.get("resolution", {}).get("display")))
        check("每段时长按分镜分布展示", "（均值" in str(by.get("segment_seconds", {}).get("display")),
              str(by.get("segment_seconds", {}).get("display")))
        check("段数=110", by.get("segments", {}).get("value") == 110,
              str(by.get("segments", {}).get("value")))
        check("题目取交付规格", got.get("title") == "测试剧", str(got.get("title")))
        check("交叉校验：集数不符要告警",
              any("实际是 10 集" in w for w in got["warnings"]), str(got["warnings"]))
        check("交叉校验：秒数不符要告警",
              any("90.0s" in w for w in got["warnings"]), str(got["warnings"]))
        check("effective_value 可用", rp.effective_value(str(base), job_cfg, "episodes") == 10)

    print("\n[2] 无产物：回落到 run 快照 / 任务记录，缺的标「未记录」")
    with tempfile.TemporaryDirectory() as td:
        base = Path(td) / "run-empty"
        base.mkdir(parents=True)
        got = rp.effective(str(base), {"default_episodes": 7})
        by = {f["key"]: f for f in got["fields"]}
        check("集数取任务记录", by.get("episodes", {}).get("value") == 7
              and by.get("episodes", {}).get("source") == "job", str(by.get("episodes")))
        check("缺少的旋钮标未记录", by.get("final_audio_source", {}).get("display") == "未记录",
              str(by.get("final_audio_source")))
        check("未记录不写成 False", by.get("skip_scene_props", {}).get("value") is None,
              str(by.get("skip_scene_props")))
        check("无产物要告警", any("还没有分镜" in w for w in got["warnings"]), str(got["warnings"]))
        check("未记录字段不带值", rp.effective_value(str(base), {}, "episode_seconds") is None)

    print("\n[3] 缓存按文件签名失效")
    with tempfile.TemporaryDirectory() as td:
        base = Path(td) / "run-2"
        _make_run(base)
        first = rp.effective_value(str(base), {}, "episodes")
        _make_run(base, episodes=10, spec_eps=9)
        second = rp.effective_value(str(base), {}, "episodes")
        check("首次读到 10 集", first == 10, str(first))
        check("交付规格改成 9 集后立刻生效", second == 9, str(second))

    print("\n[4] run.json 快照可作继承兜底（父任务不在内存时）")
    with tempfile.TemporaryDirectory() as td:
        base = Path(td) / "run-3"
        _make_run(base)
        snap = rp.snapshot(str(base))
        check("snapshot 带 run.json config", (snap.get("cfg") or {}).get("default_episodes") == 5,
              str((snap.get("cfg") or {}).get("default_episodes")))
        check("snapshot 带分镜 10 集", snap.get("board_episodes") == 10,
              str(snap.get("board_episodes")))

    print("\n[5] 前后端接线")
    hsrc = (src_path("handlers_jobs.py")).read_text(encoding="utf-8")
    check("GET /api/job 附 params", 'pub["params"] = _run_params.effective' in hsrc)
    check("/api/run 继承带 run.json 兜底", "fallback_cfg=_run_seed" in hsrc)
    ssrc = (WEBAPP / "server.py").read_text(encoding="utf-8")
    check("_inherit_run_params 支持兜底", "fallback_cfg=None" in ssrc
          and "pcfg = dict(fallback_cfg or {})" in ssrc)
    js = (WEBAPP / "static" / "jobs.js").read_text(encoding="utf-8")
    check("详情用 jobParamsBlock", "jobParamsBlock(job)" in js)
    check("回填传 params", "syncFormFromJobCfg(job.config, job.params)" in js)
    core = (WEBAPP / "static" / "core.js").read_text(encoding="utf-8")
    check("core.syncFormFromJobCfg 吃 params", "function syncFormFromJobCfg(cfg, params, opts)" in core)
    check("回填支持只要基线不动表单", "if (_o.noForm) return;" in core)
    check("回填会折算续跑基线", "_curJobCfg.default_episodes = byKey.episodes" in core)
    boot = (WEBAPP / "static" / "boot.js").read_text(encoding="utf-8")
    check("新建表单默认值取自 /api/config", "initFormDefaults" in boot
          and "cfg.default_episode_seconds" in boot)

    # JS 语法自查（node 存在时）：两个文件都不能有语法错
    import shutil
    import subprocess
    node = shutil.which("node")
    if node:
        for f in ("jobs.js", "core.js", "wizard.js", "boot.js"):
            p = WEBAPP / "static" / f
            r = subprocess.run([node, "--check", str(p)], capture_output=True, text=True)
            check("%s 语法通过" % f, r.returncode == 0, (r.stderr or "")[:200])
    else:
        check("本机无 node，跳过 JS 语法检查", True)

    print("\n" + "=" * 62)
    if FAILS:
        print("✗ 失败 %d 项 / 共 %d 项" % (len(FAILS), len(FAILS) + len(OKS)))
        for f in FAILS:
            print("   - %s" % f)
        return 1
    print("✓ 全部通过（%d 项）" % len(OKS))
    return 0


if __name__ == "__main__":
    sys.exit(main())
