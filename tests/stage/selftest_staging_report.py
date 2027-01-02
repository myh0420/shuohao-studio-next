# -*- coding: utf-8 -*-
"""静态自检：站位报告「展示 + 可操作 + 写回」链路的四个关键断点。

背景：staging-report.html 本身功能完整（拖拽改位/改坐站朝向/实时质量门/导出 JSON），
但①前端没有任何入口指向它、②第⑤步跑完时它还没生成（要等第⑧报告步）、
③编辑只能导出下载、没有写回闭环。这些断点 py_compile/语法检查都发现不了，
必须静态锁住，防止以后重构又把入口/写回删掉。

不启动服务、不联网、不改任何文件。
"""
import ast
import re
from pathlib import Path

import sys
# 统一路径锚点：tests/_paths.py 按标志文件向根，测试挪到更深层级也不会断。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, SCRIPTS as HERE, WEBAPP  # noqa: E402
from _src import src_norm, src_of, src_path    # noqa: E402  P189：handlers_jobs 已拆子包；P191 拆包后读碎片拼接
SERVER = ROOT / "webapp" / "server.py"
PIPELINE = ROOT / "webapp" / "pipeline_steps.py"
STAGING = ROOT / "skills" / "novel-staging" / "scripts" / "novel-staging.mjs"
WIZARD = ROOT / "webapp" / "static" / "wizard.js"
JOBS = src_path("static/jobs.js")
CORE = ROOT / "webapp" / "static" / "core.js"
BUILD = ROOT / "webapp" / "static" / "app-build.json"

_fail = 0


def check(label, cond, detail=""):
    global _fail
    print(("PASS " if cond else "FAIL ") + label + (("  " + detail) if detail else ""))
    if not cond:
        _fail += 1
    return bool(cond)


def main():
    server = SERVER.read_text(encoding="utf-8")
    # handler 在 P7 拆分后落在 handlers_jobs.py；写回校验的 AST 断言要看那份源码。
    # 路由表仍在 server.py（所以上面的路由断言继续扫 server）。
    hj = src_path("handlers_jobs.py")
    server_handlers = hj.read_text(encoding="utf-8") if hj.exists() else server
    pipeline = PIPELINE.read_text(encoding="utf-8")
    staging = STAGING.read_text(encoding="utf-8")
    wizard = WIZARD.read_text(encoding="utf-8")
    jobs = JOBS.read_text(encoding="utf-8")
    core = CORE.read_text(encoding="utf-8")
    build = BUILD.read_text(encoding="utf-8")

    # ① 后端 flags 下发
    tree = ast.parse(server, filename=str(SERVER))
    flags_fn = next((n for n in ast.walk(tree)
                     if isinstance(n, ast.FunctionDef) and n.name == "_job_output_flags"), None)
    check("_job_output_flags 存在", flags_fn is not None)
    if flags_fn:
        seg = ast.get_source_segment(server, flags_fn) or ""
        check("flags 下发 staging_report_ready", '"staging_report_ready"' in seg)
        check("flags 检测 staging/staging-report.html",
              "staging" in seg and "staging-report.html" in seg)

    # ② 写回 API：路由 + handler + 安全校验
    check("POST 路由注册 /api/staging/save",
          re.search(r"\(\s*'exact'\s*,\s*'/api/staging/save'\s*,\s*'_h_post_staging_save'\s*\)", server) is not None)
    save_fn = next((n for n in ast.walk(ast.parse(server_handlers, filename=str(hj)))
                    if isinstance(n, ast.FunctionDef) and n.name == "_h_post_staging_save"), None)
    check("_h_post_staging_save handler 存在", save_fn is not None)
    if save_fn:
        seg = ast.get_source_segment(server_handlers, save_fn) or ""
        check("写回校验 .. 越权", ".." in seg and "非法路径" in seg)
        check("写回校验 _is_within", "_is_within" in seg)
        check("写回用 os.replace 原子替换（不先删）", "os.replace" in seg)
        check("写回后重渲染 staging-report.html",
              "render" in seg and "staging-report.html" in seg)
        check("写回捕获 SystemExit（safe-delete 守卫）", "SystemExit" in seg)
        check("写回校验 scenes 数组", '"scenes"' in seg)

    # ③ 第⑤步即时渲染
    check("pipeline 有静默渲染 helper", "_render_staging_report_quiet" in pipeline)
    s8 = ""
    s8_fn = next((n for n in ast.walk(ast.parse(pipeline, filename=str(PIPELINE)))
                  if isinstance(n, ast.FunctionDef) and n.name == "_S8_staging"), None)
    if s8_fn:
        s8 = ast.get_source_segment(pipeline, s8_fn) or ""
    check("第⑤步调用即时渲染", "_render_staging_report_quiet" in s8)
    check("即时渲染用 run_checked 不记告警 step",
          "run_checked" in (ast.get_source_segment(
              pipeline, next(n for n in ast.walk(ast.parse(pipeline, filename=str(PIPELINE)))
                             if isinstance(n, ast.FunctionDef) and n.name == "_render_staging_report_quiet")) or ""))

    # ④ 报告 HTML 的「保存到任务」按钮 + 路径判断
    check("报告 i18n 含 saveTask（zh/en 定义 + 注入引用）", staging.count("saveTask:") >= 3)
    check("报告含 savetask 按钮", 'class="savetask"' in staging)
    check("报告仅 /api/output/ 下显示保存按钮", "location.pathname" in staging and "/api/output/" in staging)
    check("报告 POST 到 /api/staging/save", "fetch('/api/staging/save'" in staging)
    check("报告反推 output_rel 并校验 ..", "outputRel" in staging and "outputRel.includes('..')" in staging)
    check("保存成功后迁移 localStorage 脏标记", "localStorage.removeItem(KEY)" in staging)
    check("ORIGINAL 改为可变（保存后前移基准）", "let ORIGINAL" in staging)

    # ⑤ 前端三处入口
    check("wizard⑥站位交付物含站位报告",
          "storyboard_pre" in wizard and "/staging/staging-report.html" in wizard)
    check("jobs 详情报告区含站位报告按钮",
          jobs.count("/staging/staging-report.html") >= 2)
    check("jobs 报告按钮带 staging_report_ready 禁用态", "staging_report_ready" in jobs)
    check("完成概览也下发 staging_report_ready（flags->job）", "staging_report_ready" in server)

    # ⑥ 构建号两处一致
    m = re.search(r"const APP_BUILD = '([^']+)'", core)
    check("core.js 有 APP_BUILD", m is not None)
    if m:
        import json
        b = json.loads(build).get("build")
        check("构建号两处一致", b == m.group(1), "core=%s build=%s" % (m.group(1), b))

    print()
    if _fail:
        print("FAILED %d 项" % _fail)
        sys.exit(1)
    print("ALL PASS")


if __name__ == "__main__":
    import sys
    main()
