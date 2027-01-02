#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P3-4.2 大纲/剧本编辑器自测（不调模型、不跑 Node 校验）。

锁住：
  [1] 只读写 script/script.json 与 outline/outline.json，路径固定；
  [2] JSON 结构护栏（episodes / ep / scenes / characters）；
  [3] force 保存：旧稿备份、原文件原子写回、save-impact.json、run-warnings.json；
  [4] 同一文件连续保存会生成不同备份；
  [5] 缺失文件 / 非法结构 / 非法 JSON 被拒绝；
  [6] 后端路由与前端入口接线存在。
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, WEBAPP  # noqa: E402
sys.path.insert(0, str(WEBAPP))

import doc_editor as D  # noqa: E402
from _src import src_norm, src_of, src_path  # noqa: E402  P189：handlers_jobs 已拆子包

passed = 0
failed = []


def check(cond, msg, detail=""):
    global passed
    if cond:
        passed += 1
    else:
        failed.append("%s %s" % (msg, detail))


def _write(p, text):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def _script(ep=1, extra=None):
    obj = {"source": "selftest", "params": {}, "episodes": [
        {"ep": ep, "targetSeconds": 90, "hook": "h", "cliff": "c",
         "scenes": [{"sceneId": "S1", "beats": [{"action": "动作"}]}]}
    ]}
    if extra:
        obj.update(extra)
    return json.dumps(obj, ensure_ascii=False, indent=2)


def _outline():
    return json.dumps({"source": "selftest", "characters": [], "scenes": [],
                       "beats": [], "episodes": [{"ep": 1, "title": "第一集"}]},
                      ensure_ascii=False, indent=2)


def main():
    tmp = Path(tempfile.mkdtemp(prefix="doc-editor-"))
    run = tmp / "run-test"
    _write(run / "script" / "script.json", _script())
    _write(run / "outline" / "outline.json", _outline())

    # 1. 读
    got = D.read_doc(run, "script")
    check(got["ok"] and '"episodes"' in got["content"], "读取 script.json")
    check(got["path"] == "script/script.json", "script 固定路径")
    check(D.read_doc(run, "outline")["path"] == "outline/outline.json", "outline 固定路径")

    # 2. 结构护栏
    for bad, why in [
        ("{not json", "非法 JSON"),
        (json.dumps({"episodes": "x"}), "episodes 非数组"),
        (json.dumps({"episodes": [{"scenes": []}]}), "episode 缺 ep"),
        (json.dumps({"episodes": [{"ep": 1, "scenes": "x"}]}), "scenes 非数组"),
    ]:
        try:
            D.parse_content("script", bad)
            check(False, why)
        except D.DocValidationError:
            check(True, why)

    try:
        D.save_doc(run, "script", json.dumps({"episodes": []}), force=True)
        check(True, "空 episodes 允许（由质量门决定）")
    except Exception as e:
        check(False, "空 episodes 允许", str(e))

    # 3. 保存 + 备份 + 过期标记
    before = (run / "script" / "script.json").read_text(encoding="utf-8")
    new_text = _script(ep=2)
    res = D.save_doc(run, "script", new_text, force=True)
    check(res["ok"] and (run / "script" / "script.json").read_text(encoding="utf-8")
          == json.dumps(json.loads(new_text), ensure_ascii=False, indent=2) + "\n",
          "写回内容规范化")
    bpath = run / res["backup"]
    check(bpath.is_file() and bpath.read_text(encoding="utf-8") == before,
          "旧稿备份原样")
    impact = json.loads((run / "script" / "save-impact.json").read_text(encoding="utf-8"))
    check(impact["kind"] == "script" and impact["note"].find("未自动重跑") >= 0,
          "save-impact.json")
    warn = json.loads((run / "run-warnings.json").read_text(encoding="utf-8"))
    names = [w.get("name") for w in warn.get("warnings", [])]
    check("剧本已手动修改" in names, "run-warnings 出现剧本修改")
    check(any("⑦/⑧/⑨" in str(x.get("detail")) for x in impact["stale"]),
          "下游过期提示")

    # 4. 第二次保存备份不同
    res2 = D.save_doc(run, "script", _script(ep=3), force=True)
    check(res2["backup"] != res["backup"], "连续保存备份不重名")
    check(len(list((run / "script" / "backups").glob("*.json"))) >= 2, "备份文件累积")

    # 5. outline 保存
    res3 = D.save_doc(run, "outline", _outline(), force=True)
    check(res3["ok"] and (run / "outline" / "save-impact.json").is_file(),
          "outline 保存 + 过期标记")
    warn2 = json.loads((run / "run-warnings.json").read_text(encoding="utf-8"))
    check("大纲已手动修改" in [w.get("name") for w in warn2.get("warnings", [])],
          "run-warnings 出现大纲修改")

    # 6. 缺失文件
    empty_run = tmp / "run-empty"
    empty_run.mkdir(parents=True, exist_ok=True)
    try:
        D.save_doc(empty_run, "outline", "{}", force=True)
    except D.DocError as e:
        check(e.status == 404, "缺失文件 404")
    else:
        check(False, "缺失文件 404")

    # 7. 接线
    srv = (WEBAPP / "server.py").read_text(encoding="utf-8")
    hjs = (src_path("handlers_jobs.py")).read_text(encoding="utf-8")
    editor_js = (WEBAPP / "static" / "editor.js").read_text(encoding="utf-8")
    idx = (WEBAPP / "static" / "index.html").read_text(encoding="utf-8")
    jobs = (WEBAPP / "static" / "jobs.js").read_text(encoding="utf-8")
    check("'/api/doc'" in srv and "'/api/doc/save'" in srv, "路由已注册")
    check("_h_get_doc" in hjs and "_h_post_doc_save" in hjs, "handler 已定义")
    check("openDocEditor" in editor_js and "saveDocEditor" in editor_js, "editor.js 入口")
    check("/static/editor.js" in idx, "index 引入 editor.js")
    check("编辑剧本" in jobs and "编辑大纲" in jobs, "任务详情按钮")

    print("\n%d 项通过" % passed)
    if failed:
        print("✗ %d 项失败：" % len(failed))
        for x in failed:
            print("  -", x)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())