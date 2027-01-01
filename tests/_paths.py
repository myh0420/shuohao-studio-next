# -*- coding: utf-8 -*-
"""测试统一路径锚点。

所有测试都在 `tests/<分类>/` 下，层级可能再变，所以**不按固定层数取父目录**，
而是从本文件位置向上找「同时含 `webapp/server.py` 与 `scripts/`」的目录当项目根。
这样以后把测试挪到更深的子目录也不会再断路径。

用法（每个测试文件头部三行）：

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))   # tests/
    from _paths import ROOT, SCRIPTS, WEBAPP                       # noqa: E402

约定：
  ROOT     项目根（向上找到含 webapp/server.py 与 scripts/ 的那一层）
  SCRIPTS  ROOT/scripts      —— 被侧测试的生产脚本都在这里
  WEBAPP   ROOT/webapp       —— 后端服务与 handler
  SKILLS   ROOT/skills       —— 技能包（自测留在各自包里）
"""
from pathlib import Path


def find_root(start):
    """向上找项目根：必须有 webapp/server.py 和 scripts/ 目录。"""
    p = Path(start).resolve()
    for up in [p] + list(p.parents):
        if (up / "webapp" / "server.py").is_file() and (up / "scripts").is_dir():
            return up
    raise RuntimeError(
        "未找到项目根（需含 webapp/server.py 与 scripts/）：%s" % start)


ROOT = find_root(Path(__file__).parent)
SCRIPTS = ROOT / "scripts"
WEBAPP = ROOT / "webapp"
SKILLS = ROOT / "skills"
STATIC = WEBAPP / "static"

__all__ = ["ROOT", "SCRIPTS", "WEBAPP", "SKILLS", "STATIC", "find_root"]
