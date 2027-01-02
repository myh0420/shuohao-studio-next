#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P3-4.1 跨 run 资产复用自测。

锁住：
  [1] 只允许 output/ 下的来源，且不能复用当前目录；
  [2] 复制 cast/art/scene-props/characters/cast.json，目标是真实副本；
  [3] 已存在文件不覆盖；重复调用按 reuse.json 跳过；
  [4] 写 cast.lock.json / art.lock.json，②④ 有锁跳过；
  [5] 无来源证据的目录拒绝；
  [6] 前端/后端接线存在（reuse_from / 下拉 / 锁）。

用法：python tests/webapp/selftest_asset_reuse.py
"""
import json
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, WEBAPP  # noqa: E402
sys.path.insert(0, str(WEBAPP))

import asset_reuse as A  # noqa: E402
from _src import src_norm, src_of, src_path  # noqa: E402  P189：handlers_jobs 已拆子包

passed = 0
failed = []


def check(cond, msg, detail=""):
    global passed
    if cond:
        passed += 1
    else:
        failed.append("%s %s" % (msg, detail))


def _write(p, text="x"):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def main():
    with tempfile.TemporaryDirectory(prefix="selftest_asset_reuse_") as td:
        base = Path(td)
        A.PROJECT_ROOT = base
        A.OUTPUT_ROOT = base / "output"
        src = A.OUTPUT_ROOT / "run-src"
        _write(src / "characters" / "cast.json", '{"characters":[{"name":"阿昭"}]}')
        _write(src / "cast" / "阿昭" / "default" / "ten-view.v1.png", "png")
        _write(src / "cast" / "阿昭-intake.json", '{"name":"阿昭"}')
        _write(src / "art" / "art.json", '{"scenes":[{"id":"S01"}]}')
        _write(src / "art" / "S01.png", "art")
        _write(src / "scene-props" / "S01.png", "prop")
        _write(src / "frames" / "scenes" / "青云宗.png", "derived")

        target = A.OUTPUT_ROOT / "run-new"
        _write(target / "art" / "keep.txt", "manual")

        # 来源校验
        ok = True
        try:
            A.validate_reuse_source(str(src), target)
        except Exception as e:
            ok = False
            detail = str(e)
        check(ok, "合法来源通过", "" if ok else detail)
        bad = True
        try:
            A.validate_reuse_source(str(base / "outside"), target)
        except A.AssetReuseError:
            bad = False
        check(not bad, "output/ 外来源被拒")
        try:
            A.validate_reuse_source(str(target), target)
            same_rejected = False
        except A.AssetReuseError:
            same_rejected = True
        check(same_rejected, "不能复用当前 run 自己")

        # 首次导入
        rep = A.import_assets(target, {"reuse_from": str(src)})
        check(rep and rep.get("files", 0) >= 5, "导入回执有文件计数", str(rep))
        check((target / "characters" / "cast.json").is_file(), "复制 cast.json 元数据")
        check((target / "cast" / "阿昭" / "default" / "ten-view.v1.png").is_file(),
              "复制十视图")
        check((target / "art" / "art.json").is_file(), "复制 art.json")
        check((target / "scene-props" / "S01.png").is_file(), "复制 scene-props")
        check((target / "frames" / "scenes" / "青云宗.png").is_file(),
              "复制 frames/scenes 派生视图")
        check((target / "art" / "keep.txt").read_text(encoding="utf-8") == "manual",
              "已存在文件不被覆盖")
        check((target / "cast.lock.json").is_file(), "写 cast.lock.json")
        check((target / "art.lock.json").is_file(), "写 art.lock.json")
        lock = json.loads((target / "cast.lock.json").read_text(encoding="utf-8"))
        check(lock.get("schema") == A.CAST_LOCK_SCHEMA and lock.get("source_run"),
              "cast 锁包含来源", str(lock))
        check((target / "reuse.json").is_file(), "写 reuse.json 回执")

        # 幂等
        rep2 = A.import_assets(target, {"reuse_from": str(src)})
        check(bool(rep2 and rep2.get("already")), "重复导入直接跳过")
        check((target / "art" / "keep.txt").read_text(encoding="utf-8") == "manual",
              "重复导入仍不覆盖")

        # 来源被 gc/手工删掉后，本 run 的副本仍有效，续跑重启不能因来源丢失失败
        shutil.rmtree(src)
        rep3 = A.import_assets(target, {"reuse_from": str(src)})
        check(bool(rep3 and rep3.get("already")), "来源删除后仍按回执跳过（续跑安全）")

        # 无来源证据
        empty = A.OUTPUT_ROOT / "run-empty"
        empty.mkdir(parents=True)
        rejected = False
        try:
            A.validate_reuse_source(str(empty), target)
        except A.AssetReuseError:
            rejected = True
        check(rejected, "空资产目录被拒")

        check(A.import_assets(target, {}) is None, "未请求复用返回 None")

    # 接线检查：不跑真实流水线，只锁住入口没有被改回去。
    steps_src = (ROOT / "webapp" / "pipeline_steps.py").read_text(encoding="utf-8")
    check('"cast.lock.json"' in steps_src, "②读取 cast.lock.json")
    check('"art.lock.json"' in steps_src, "④读取 art.lock.json")
    check("_assets_reused" in steps_src, "③识别 cast.lock.json 跳过已复制角色")
    pipe_src = (ROOT / "webapp" / "pipeline.py").read_text(encoding="utf-8")
    check("import_assets" in pipe_src, "build_context 调用 import_assets")
    jobs_src = (src_path("handlers_jobs.py")).read_text(encoding="utf-8")
    check('"reuse_from"' in jobs_src, "/api/run 合并 reuse_from")
    server_src = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
    check('"cast_ready"' in server_src and '"art_ready"' in server_src,
          "任务列表下发资产可用标记")
    html = (ROOT / "webapp" / "static" / "index.html").read_text(encoding="utf-8")
    check('id="reuseFromRun"' in html, "新建任务页有复用下拉")
    core = (ROOT / "webapp" / "static" / "core.js").read_text(encoding="utf-8")
    check("reuse_from" in core, "collectRunParams 带 reuse_from")
    jobsjs = (ROOT / "webapp" / "static" / "jobs.js").read_text(encoding="utf-8")
    check("loadReuseCandidates" in jobsjs, "任务页加载复用候选")

    if failed:
        print("selftest_asset_reuse: %d passed, %d failed" % (passed, len(failed)))
        for f in failed:
            print("  ✗ " + f)
        return 1
    print("selftest_asset_reuse: %d passed, 0 failed" % passed)
    return 0


if __name__ == "__main__":
    sys.exit(main())