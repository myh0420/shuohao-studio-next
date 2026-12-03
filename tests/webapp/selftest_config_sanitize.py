# -*- coding: utf-8 -*-
"""配置保存边界回归自测（P1-5）。

/api/config 收前端回传的整份 config，不能用严格白名单（会丢新字段）。
现在只剔除运行期私有键 + 钳制已知数值键。本自测锁住过滤与接线。

跑法：python tests/webapp/selftest_config_sanitize.py
"""
import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import WEBAPP  # noqa: E402
sys.path.insert(0, str(WEBAPP))

from handlers_config import sanitize_config_update  # noqa: E402

FAILS = []
OKS = []


def check(name, cond, detail=""):
    if cond:
        OKS.append(name)
        print("  ✓ %s" % name)
    else:
        FAILS.append(name)
        print("  ✗ %s%s" % (name, ("  —— " + detail) if detail else ""))


def main():
    print("=" * 62)
    print("配置保存边界自测")
    print("=" * 62)

    print("\n[1] 运行期私有键被剔除")
    src = {
        "stage_plan": ["project"], "regen_outline": True, "output_dir": "C:/x",
        "mode": "step", "job_id": "j1", "steps": [], "status": "done",
        "errors": [], "warnings": [], "result": {}, "episode": 3,
        "_thread": "x", "_cancel": True,
        "default_episodes": 5, "https_proxy": "http://127.0.0.1:7890",
    }
    out = sanitize_config_update(src)
    for k in ("stage_plan", "regen_outline", "output_dir", "mode", "job_id",
              "steps", "status", "errors", "warnings", "result", "episode",
              "_thread", "_cancel"):
        check("剔除 %s" % k, k not in out)
    check("保留合法配置键", out.get("default_episodes") == 5 and
          "https_proxy" in out, str(out))

    print("\n[2] 数值键钳制")
    cases = [
        ("llm_concurrency", 999, 32),
        ("keyframe_concurrency", 0, 1),
        ("tenview_concurrency", -5, 1),
        ("llm_concurrency", "128", 32),
        ("llm_tries", 100, 10),
        ("default_episodes", 9999, 200),
        ("fallback_max_restarts", 1000, 50),
        ("qc_regen_rounds", -3, 0),
    ]
    for key, val, want in cases:
        got = sanitize_config_update({key: val}).get(key)
        check("%s=%r 钳到 %s" % (key, val, want), got == want, "实际 %r" % got)

    print("\n[3] 非法值与边界")
    check("非法字符串不抛异常且原样保留",
          sanitize_config_update({"llm_concurrency": "abc"}).get("llm_concurrency") == "abc")
    check("布尔值不被当数字钳制",
          sanitize_config_update({"llm_concurrency": True}).get("llm_concurrency") is True)
    check("None 输入返回空字典", sanitize_config_update(None) == {})
    check("未知新键原样保留（前向兼容）",
          sanitize_config_update({"brand_new_option": {"a": 1}}).get("brand_new_option") == {"a": 1})

    print("\n[4] 接线：_h_post_config 不再裸 cfg.update(data)")
    tree = ast.parse((WEBAPP / "handlers_config.py").read_text(encoding="utf-8"))
    h = next((n for n in ast.walk(tree)
              if isinstance(n, ast.FunctionDef) and n.name == "_h_post_config"), None)
    check("找到 _h_post_config", h is not None)
    if h:
        src_seg = ast.dump(h)
        check("调用 sanitize_config_update", "sanitize_config_update" in src_seg)
        bare = any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                   and n.func.attr == "update"
                   and len(n.args) == 1 and isinstance(n.args[0], ast.Name)
                   and n.args[0].id == "data"
                   for n in ast.walk(h))
        check("无裸 cfg.update(data)", not bare)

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
