# -*- coding: utf-8 -*-
"""读被测模块的源码，供「断言某段代码存在」这类静态检查用。

## 为什么要有这个模块

本项目有 300+ 处测试直接 `(ROOT / "webapp" / X).read_text()` 之后
`"某段字面代码" in src`。这类断言在文件被拆分后会**全部变红**——不是功能坏了，
而是它们把「文件位置」当成了契约。`docs/大文件拆分台账.md` 第三节把这种情况叫
「源码文本契约」，`docs/webapp目录规范.md` 第 5 节的判据 R8 会统计它的数量。

收敛到本模块后，将来拆一个文件只需要在 `FRAGMENTS` 里登记一行碎片清单，
几十个测试不用动。**这是拆大文件的前置工作**，本模块本身不改任何产品代码。

## 用法

    from _src import src_of
    src = src_of("handlers_lanes.py")        # webapp/ 下的 .py
    js  = src_of("static/lanes.js")          # webapp/static/ 下的前端
    pg  = src_of("scripts/provider_gen.py")  # scripts/ 下的一次性/子进程脚本

    # 拆成多文件后（示例，实际拆完才登记）：
    # FRAGMENTS["handlers_lanes.py"] = [
    #     "webapp/handlers_lanes.py",
    #     "webapp/handlers_lanes_list.py",
    #     "webapp/handlers_lanes_cost.py",
    # ]

## 口径

- 拼接顺序 = 列表顺序，**不要按字母序**：断言里常有「A 在 B 之前」这种隐含依赖。
- 拼接用 `"\n"` 连接，不是原样拼字节；有没有 BOM、行尾是什么都不影响 `in` 判断。
- 读不到文件直接抛异常，不要静默返回空串——静默空串会让 `"x" in ""` 恒 False，
  测试红得莫名其妙，还会被误判成产品回归。
"""

import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
WEBAPP = ROOT / "webapp"
SCRIPTS = ROOT / "scripts"

# 模块 → 碎片相对路径清单。未登记的按"单文件"处理，即 <webapp>/<rel>。
# 拆完一个文件就把它的碎片登记在这里，是拆解流程的一部分（见台账第三节四道闸）。
FRAGMENTS = {
    # P183：creative.py（3200 行 / 39 个函数）按函数级依赖图拆成 core/outline/script/
    # script_trim 四块 + 一个只管 re-export 的门面。顺序 = 原文件里代码的先后：
    # 常量与 _episode_seconds 在最前，大纲在剧本之前，裁剪在剧本之后，门面垫在最后。
    # 断言里若有「A 出现在 B 之前」这种隐含依赖，靠的就是这个顺序。
    "creative.py": [
        "webapp/creative_core.py",
        "webapp/creative_outline.py",
        "webapp/creative_script.py",
        "webapp/creative_script_trim.py",
        "webapp/creative.py",
    ],
    # P184：lanes/codev.py（3457 行 / 68 个函数）按函数级依赖图拆成子包 lanes/codev/
    # （core / gate / render / steps / edit / prev / cost + __init__ 门面）。
    # 进子包而不平铺，是因为 scripts/ 下已有 11 个 codev_*.py，平铺的 codev_render.py
    # 会把 `import codev_render` 从 scripts 那个劫持掉。
    # 顺序 = 原文件里代码出现的先后（core 常量 L32 → gate L146 → render L251 →
    # steps L606 → edit L1229 → prev L2123 → cost L2445 → 门面 L3394），不是字母序：
    # 有些断言带「A 出现在 B 之前」的隐含依赖，靠的就是拼接顺序。
    "lanes/codev.py": [
        "webapp/lanes/codev/core.py",
        "webapp/lanes/codev/gate.py",
        "webapp/lanes/codev/render.py",
        "webapp/lanes/codev/steps.py",
        "webapp/lanes/codev/edit.py",
        "webapp/lanes/codev/prev.py",
        "webapp/lanes/codev/cost.py",
        "webapp/lanes/codev/__init__.py",
    ],
    # P185：lanes/talk.py（2284 行 / 64 个函数）按函数级依赖图拆成子包 lanes/talk/
    # （core / beats / probe / finalcache / steps_text / steps_board / motion /
    #  finalize / view + __init__ 门面）。
    # 顺序 = 原文件里代码出现的先后（core L33 → beats L186 → probe L348 →
    # finalcache L411 → steps_text L657 → steps_board L966 → motion L1302 →
    # finalize L1567 → view L1941 → 门面 L2226），不是拓扑序、更不是字母序。
    # 拓扑序（core → view → beats → …）只用于子模块之间的 import 生成，
    # 这里要的是「原文件里的先后」，两回事，别混。
    "lanes/talk.py": [
        "webapp/lanes/talk/core.py",
        "webapp/lanes/talk/beats.py",
        "webapp/lanes/talk/probe.py",
        "webapp/lanes/talk/finalcache.py",
        "webapp/lanes/talk/steps_text.py",
        "webapp/lanes/talk/steps_board.py",
        "webapp/lanes/talk/motion.py",
        "webapp/lanes/talk/finalize.py",
        "webapp/lanes/talk/view.py",
        "webapp/lanes/talk/__init__.py",
    ],
    # P186：board.py（2031 行 / 44 个函数 / 11 个常量）拆成子包 webapp/board/
    # （core / plan / shots / episodes / checks / report / generate + __init__ 门面）。
    # 顺序用**拓扑序**（core ← plan/shots/checks/report ← episodes ← generate），
    # 不是原文件顺序 —— 与前面两个不同，原因写清楚：
    #   ① board 是按「职责」切的，core 里的 16 个小工具散布原文 L113~L2016，任何单块顺序
    #      都还原不出原文；而 talk/codev 是按「连续块」切的，原文顺序恰好成立。
    #   ② 实测 11 处读 board 源码的断言都不依赖跨函数先后：
    #      两处 `src.index("def _render_run_reports(")` 只看**函数体内**连续性（同文件内成立），
    #      两处 AST 取函数体（位置无关），其余 7 处是 `"某段字面" in src`（顺序无关）。
    # 若将来新增「A 出现在 B 之前」的断言跨了不同模块，这条顺序假设就会失效，届时按需调整。
    "board.py": [
        "webapp/board/core.py",
        "webapp/board/plan.py",
        "webapp/board/shots.py",
        "webapp/board/episodes.py",
        "webapp/board/checks.py",
        "webapp/board/report.py",
        "webapp/board/generate.py",
        "webapp/board/__init__.py",
    ],
    # P187：board_video.py（1909 行 / 41 个符号）拆成子包 webapp/board_video/
    # （budget / probe / refs / progress / catalog / asyncflow / generate + deps + 门面）。
    # 顺序 = 各组在原文件里**首次出现**的行号（deps 最前，因为它承接原文 L9-34 的 import 区）：
    #   deps（原 L9-34 的 import）→ progress L39 → probe L43 → refs L70 → budget L86 →
    #   catalog L439 → generate L564 → asyncflow L1560。
    # 为什么不是纯原文顺序：budget 的常量（L86/L89/L136/L137）与 progress/probe/refs 的
    # 定义在原文里是交织的，任何组顺序都还原不出原文，只能取「最接近」的排列。
    # 实测这批断言不依赖跨模块先后：`selftest_aspect_guard` 那处唯一的 index 比较
    # （aspect-changed.json 在 out_video 之前）两个串都在 reuse_existing_video 函数体内，
    # 同属 budget.py，局部成立；其余都是 `"某段字面" in src` 或 AST 取函数体。
    "board_video.py": [
        "webapp/board_video/deps.py",
        "webapp/board_video/progress.py",
        "webapp/board_video/probe.py",
        "webapp/board_video/refs.py",
        "webapp/board_video/budget.py",
        "webapp/board_video/catalog.py",
        "webapp/board_video/generate.py",
        "webapp/board_video/asyncflow.py",
        "webapp/board_video/__init__.py",
    ],
    # P188：scripts/provider_gen.py（2678 行 / 94 个顶层符号 / 69 个函数）拆成子包
    # scripts/provider_gen/（state / errors / asyncflow / keypool / httpc / imageprov /
    # comfy / videoprov / factory / artgen / cli + __init__ 门面）。
    # 顺序 = 各组在原文件里**首次出现**的行号（实测）：state L44 → errors L94 →
    # keypool L141 → asyncflow L440 → httpc L730 → imageprov L999 → comfy L1310 →
    # videoprov L1651 → factory L2153 → artgen L2243 → cli L2362。
    # 与拓扑序不同（拓扑是 state → asyncflow → errors → keypool → httpc → …）：
    # 这里要的是「原文里谁先出现」，拓扑序只用于生成子模块之间的 import。
    # 现有断言（tests/model/selftest_usage.py [7] 段）都是「某段字面在源码里」的形态，
    # 不依赖跨模块先后；若将来出现跨模块的 index 比较，这条顺序假设要复核。
    "scripts/provider_gen.py": [
        "scripts/provider_gen/state.py",
        "scripts/provider_gen/errors.py",
        "scripts/provider_gen/keypool.py",
        "scripts/provider_gen/asyncflow.py",
        "scripts/provider_gen/httpc.py",
        "scripts/provider_gen/imageprov.py",
        "scripts/provider_gen/comfy.py",
        "scripts/provider_gen/videoprov.py",
        "scripts/provider_gen/factory.py",
        "scripts/provider_gen/artgen.py",
        "scripts/provider_gen/cli.py",
        "scripts/provider_gen/__init__.py",
    ],
}

# 相对路径的兜底搜索目录，按优先级：相对 webapp/ 找，找不到再相对仓库根找。
_SEARCH = (WEBAPP, ROOT)


def _resolve(rel):
    p = pathlib.Path(rel)
    if p.is_absolute():
        return p
    for base in _SEARCH:
        cand = base / rel
        if cand.exists():
            return cand
    return WEBAPP / rel


def src_of(rel, encoding="utf-8"):
    """按相对路径读源码；登记过碎片的拼接后返回。"""
    key = pathlib.PurePath(rel).as_posix()
    frags = FRAGMENTS.get(key)
    # P186：登记键统一用相对 webapp 的写法（"board.py"），但有的测试习惯传
    # "webapp/board.py"（它自己的 helper 以仓库根为基准）。两种写法互认，
    # 否则同一个模块会因为前缀不同而漏掉碎片、退化成读单文件再报 FileNotFoundError。
    if not frags and key.startswith("webapp/"):
        frags = FRAGMENTS.get(key[len("webapp/"):])
    if not frags:
        p = _resolve(rel)
        if not p.exists():
            raise FileNotFoundError(f"_src.src_of: 找不到 {rel}")
        return p.read_text(encoding=encoding, errors="replace")
    parts = []
    for f in frags:
        p = _resolve(f)
        if not p.exists():
            raise FileNotFoundError(f"_src.src_of: 登记的碎片不存在 {f}（来自 {key}）")
        parts.append(p.read_text(encoding=encoding, errors="replace"))
    return "\n".join(parts)


def has(rel, needle, encoding="utf-8"):
    """`needle in src_of(rel)` 的简写，省得每个测试都写三行。"""
    return needle in src_of(rel, encoding=encoding)
