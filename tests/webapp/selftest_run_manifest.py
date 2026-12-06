#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""run.json 运行身份证自测（P1）。

锁住：
  [1] 首次写入包含 git/versions/config/artifacts/skills；
  [2] api_key 一类配置被脱敏，不落明文；
  [3] 续跑/重跑不覆盖第一次快照；
  [4] update_usage 能写回 usage 与 usage_by_step。

用法：python tests/webapp/selftest_run_manifest.py
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import WEBAPP  # noqa: E402
sys.path.insert(0, str(WEBAPP))

import run_manifest as M  # noqa: E402

passed = 0
failed = []


def check(cond, msg, detail=""):
    global passed
    if cond:
        passed += 1
    else:
        failed.append("%s %s" % (msg, detail))


def main():
    with tempfile.TemporaryDirectory(prefix="selftest_run_manifest_") as td:
        base = Path(td)
        (base / "outline").mkdir()
        (base / "input.txt").write_text("小说原文", encoding="utf-8")
        (base / "outline" / "outline.json").write_text('{"episodes": []}', encoding="utf-8")

        p = M.write_initial_manifest(base, cfg={
            "default_episodes": 5,
            "agnes_api_key": "sk-should-not-leak",
            "nested": {"token": "tok-should-not-leak"},
        }, job_id="jid-1", stage_plan=["project", "script"])
        check(p is not None and Path(p).is_file(), "写出 run.json", str(p))
        data = json.loads(Path(p).read_text(encoding="utf-8"))
        check(data.get("job_id") == "jid-1", "job_id 写入")
        check("git" in data and "versions" in data, "git/versions 存在")
        check("input.txt" in (data.get("artifacts") or {}), "input hash 存在")
        check(bool(data.get("skills")), "skills hash 存在")
        check(data.get("config", {}).get("agnes_api_key") == "***",
              "api_key 脱敏", str(data.get("config")))
        check(data.get("config", {}).get("nested", {}).get("token") == "***",
              "嵌套 token 脱敏", str(data.get("config")))

        # 续跑不覆盖
        data["sentinel"] = 1
        Path(p).write_text(json.dumps(data), encoding="utf-8")
        M.write_initial_manifest(base, cfg={"default_episodes": 9}, job_id="jid-2")
        data2 = json.loads(Path(p).read_text(encoding="utf-8"))
        check(data2.get("sentinel") == 1, "续跑不覆盖已有 run.json")
        check(data2.get("job_id") == "jid-1", "保留首次 job_id")

        # usage 回写
        M.update_usage(base, usage={"calls": 3, "total_tokens": 99},
                       usage_by_step={"⑤剧本": {"calls": 3, "total_tokens": 99}})
        data3 = json.loads(Path(p).read_text(encoding="utf-8"))
        check(data3.get("usage", {}).get("total_tokens") == 99, "usage 回写")
        check(data3.get("usage_by_step", {}).get("⑤剧本", {}).get("calls") == 3,
              "分步 usage 回写")

        M.update_artifacts(base)
        data4 = json.loads(Path(p).read_text(encoding="utf-8"))
        check("outline/outline.json" in (data4.get("artifacts") or {}),
              "收尾补 outline hash", str(list((data4.get("artifacts") or {}).keys())))

    if failed:
        print("selftest_run_manifest: %d passed, %d failed" % (passed, len(failed)))
        for f in failed:
            print("  ✗ " + f)
        return 1
    print("selftest_run_manifest: %d passed, 0 failed" % passed)
    return 0


if __name__ == "__main__":
    sys.exit(main())