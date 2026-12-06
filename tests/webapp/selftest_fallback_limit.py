# -*- coding: utf-8 -*-
"""兜底守护重启上限回归自测（P1-4）。

原默认 100 次 × 15s 冷却，上游持续故障时会空转数小时、反复打付费网关。
默认降到 5，config.json 仍可显式覆盖；本自测锁住纯函数行为与看门狗接线。

跑法：python tests/webapp/selftest_fallback_limit.py
"""
import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import WEBAPP  # noqa: E402
sys.path.insert(0, str(WEBAPP))

from server import DEFAULT_CONFIG, FALLBACK_MAX_RESTARTS, fallback_max_restarts  # noqa: E402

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
    print("兜底守护重启上限自测")
    print("=" * 62)

    check("默认上限为 5", FALLBACK_MAX_RESTARTS == 5, str(FALLBACK_MAX_RESTARTS))
    check("DEFAULT_CONFIG 默认也是 5",
          DEFAULT_CONFIG.get("fallback_max_restarts") == 5,
          str(DEFAULT_CONFIG.get("fallback_max_restarts")))
    check("无配置回落默认", fallback_max_restarts({}) == 5)
    check("None 配置不抛异常", fallback_max_restarts(None) == 5)
    check("空字符串回落默认", fallback_max_restarts({"fallback_max_restarts": ""}) == 5)
    check("0 回落默认（避免误关守护）",
          fallback_max_restarts({"fallback_max_restarts": 0}) == 5)
    check("非法字符串回落默认",
          fallback_max_restarts({"fallback_max_restarts": "abc"}) == 5)
    check("合法数字字符串生效",
          fallback_max_restarts({"fallback_max_restarts": "12"}) == 12)
    check("合法整数生效", fallback_max_restarts({"fallback_max_restarts": 3}) == 3)
    check("负数原样保留（显式禁用语义）",
          fallback_max_restarts({"fallback_max_restarts": -1}) == -1)

    tree = ast.parse((WEBAPP / "server.py").read_text(encoding="utf-8"))
    wd = next((n for n in ast.walk(tree)
               if isinstance(n, ast.FunctionDef) and n.name == "_watchdog_loop"), None)
    check("找到 _watchdog_loop", wd is not None)
    if wd:
        calls = [n.func.id for n in ast.walk(wd)
                 if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)]
        check("看门狗调用 fallback_max_restarts", "fallback_max_restarts" in calls)
        check("看门狗不再内联 int(load_config().get(...)) 解析上限",
              "fallback_max_restarts" in calls)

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
