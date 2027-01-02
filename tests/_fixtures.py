# -*- coding: utf-8 -*-
"""历史产物夹具的「有没有」检查 —— 缺就 SKIP，不当失败。

## 为什么需要这个

本项目有一类测试拿 `output/_tests/<旧批>/` 下的**真跑产物**当输入：样片、关键帧、
剪辑单 json、体检账。`output/` 在 `.gitignore` 里，所以这些文件：

- 换台机器 clone 下来就没有；
- 被 `output/_tests` 的定期清理按 mtime 删掉之后也没有（P192 就删掉了一批，
  当场打红 20 条测试，见 `docs/P192-lanes_js切成12片全局平铺.md` 第七节）。

这类测试红的含义是「输入不在」，不是「产品坏了」。把两者混在一个红色里，
久了就没人分得清哪条是真回归。

## 口径

**缺夹具 → 跳过，且跳过得能被看见**：

    from _fixtures import need
    need("output/_tests/p96/gate3_9x16", why="p112 拿 edit.json 校验剪辑单")

- 全部存在：什么都不做，测试照常跑；
- 缺任一条：打印 `__SKIP__ 缺夹具：<路径>（<why>）` 然后 `sys.exit(0)`。
  `sys.exit(0)` 是为了不把「没跑」报成「失败」；`__SKIP__` 标记是给
  `tests/run_all.py` 认的 —— 它会把这类测试计进「跳过」而不是「通过」，
  汇总里单独一行，别让跳过混进绿数里。

## 别用它掩盖真问题

这里只放「输入是历史产物」的路径。产品代码、模板、配置这些**必须在仓里**，
缺了是回归，该红就红。
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _do_skip(msg):
    print("__SKIP__ 缺夹具：%s" % msg)
    print("__SKIP__ output/ 不入库，历史产物缺失时这条测试跳过，不当失败。")
    sys.exit(0)


def need(*paths, why=""):
    """路径（相对仓库根，或绝对）全部存在就放行；缺任一条打印并 SKIP 退出。"""
    missing = []
    for p in paths:
        q = Path(p)
        if not q.is_absolute():
            q = ROOT / p
        if not q.exists():
            missing.append(p)
    if missing:
        for p in missing:
            print("__SKIP__ 缺夹具：%s%s" % (p, ("（%s）" % why) if why else ""))
        _do_skip(why or "见上")


def skip_if(cond, why=""):
    """给「不是某个固定路径、而是某类产物一个都没有」的情况用（如 glob 结果为空）。"""
    if cond:
        _do_skip(why or "产物缺失")
