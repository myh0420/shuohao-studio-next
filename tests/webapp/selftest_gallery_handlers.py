# -*- coding: utf-8 -*-
"""静态自检：server.py 里所有 _h_get_job_* handler 在使用 m.group 前必须绑定 m。

背景：_h_get_job_characters 曾漏写 `m = ctx.m`（其他三个画廊 handler 都有），
角色画廊请求抛 NameError → 连接被切断 → 前端报 `加载失败: Failed to fetch`。
该 bug 不会触发 py_compile 报错，必须用 AST 锁住。
"""
import ast
import sys
from pathlib import Path

# 统一路径锚点：tests/_paths.py 按标志文件向根，测试挪到更深层级也不会断。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, SCRIPTS as HERE, WEBAPP  # noqa: E402
# handler 已按 P7 拆到 handlers_*.py，只扫 server.py 会「全都不存在」而假红。
# 扫整个 webapp 目录，既覆盖原位置也覆盖拆分后的位置。
GALLERY = (
    "_h_get_job_keyframes",
    "_h_get_job_characters",
    "_h_get_job_scenes",
    "_h_get_job_props",
)

_fail = 0


def check(label, cond, detail=""):
    global _fail
    print(("PASS " if cond else "FAIL ") + label + (("  " + detail) if detail else ""))
    if not cond:
        _fail += 1
    return bool(cond)


def _names(node, ctx_type):
    return {n.id for n in ast.walk(node)
            if isinstance(n, ast.Name) and isinstance(n.ctx, ctx_type)}


def main():
    handlers = {}
    src_by_name = {}
    # P189：handler 已从顶层 handlers_jobs.py 拆进 webapp/handlers_jobs/ 子包，
    # glob("*.py") 扫不到子目录 → 会「全都不存在」而假红。改成递归扫，
    # 只跳过明显不含 handler 的重目录（electron 里有几万个前端文件）。
    skip = {"electron", "static", "node_modules", "__pycache__", ".git"}
    pyfiles = [q for q in sorted(WEBAPP.rglob("*.py"))
               if not (set(q.relative_to(WEBAPP).parts[:-1]) & skip)]
    for py in pyfiles:
        src = py.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(py))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
                    node.name.startswith("_h_get_job_") or node.name == "_h_get_char_description"):
                handlers[node.name] = node
                src_by_name[node.name] = src

    for name in GALLERY:
        check(f"{name} 存在", name in handlers)

    for name, fn in sorted(handlers.items()):
        bound = False
        bad = False
        uses_m = False
        for stmt in fn.body:
            stores = _names(stmt, ast.Store)
            loads = _names(stmt, ast.Load)
            if "m" in loads:
                uses_m = True
                if "m" not in stores and not bound:
                    bad = True  # 使用 m，但此前语句没解包过
            if "m" in stores:
                bound = True
        if uses_m:
            check(f"{name}: 使用 m 前已绑定 ctx.m", not bad,
                  "漏 m = ctx.m → NameError → Failed to fetch" if bad else "")

    ch = handlers.get("_h_get_job_characters")
    if ch:
        seg = ast.get_source_segment(src_by_name["_h_get_job_characters"], ch) or ""
        check("_h_get_job_characters 显式含 ctx.m", "ctx.m" in seg)

    # 角色名含中文，前端 encodeURIComponent 后放进 URL path；description handler
    # 必须 unquote 才能匹配 asset.json。曾漏解码 → 404 → 前端静默跳过改描述弹窗。
    desc = handlers.get("_h_get_char_description")
    if desc:
        seg = ast.get_source_segment(src_by_name["_h_get_char_description"], desc) or ""
        check("_h_get_char_description 对路径参数 unquote", "unquote" in seg,
              "漏 unquote → 中文角色名 404 → 改描述弹窗弹不出")
    else:
        check("_h_get_char_description 存在", False)

    # 2026-12-03：mixin 注入白名单漏掉内部 helper（_spawn_video_seg_job 等）
    # → handler 里 self.<helper> 抛 AttributeError → 连接切断 → Failed to fetch。
    # 锁住注入循环：必须按「非 dunder 全注入」，不能退回 _h_/_icb_ 白名单。
    server_src = (WEBAPP / "server.py").read_text(encoding="utf-8")
    inject_seg = ""
    tree = ast.parse(server_src, filename="server.py")
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_inject_handler_mixins":
            inject_seg = ast.get_source_segment(server_src, node) or ""
            break
    check("_inject_handler_mixins 用 dunder 排除而非白名单",
          "startswith('__')" in inject_seg and "endswith('__')" in inject_seg
          and "setattr(Handler" in inject_seg,
          "退回 _h_/_icb_ 白名单 → 新增 helper 漏注入 → Failed to fetch")
    # 动态验证：新 helper 与三个视频 handler 都在注入集合里
    sys.path.insert(0, str(WEBAPP))
    import server as _srv  # noqa: E402
    from handlers_jobs import Jobs_Mixin as _JM  # noqa: E402
    for _name in ("_spawn_video_seg_job", "_h_post_regen_missing_videos",
                  "_h_post_regen_video_seg", "_h_get_job_videos"):
        check(f"Jobs_Mixin 含 {_name}", callable(getattr(_JM, _name, None)))

    print(f"\n{'ALL PASS' if _fail == 0 else f'{_fail} FAILURE(S)'}")
    return 0 if _fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
