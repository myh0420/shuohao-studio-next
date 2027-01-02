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

    # 拆成多文件后（P191 已登记，见下面 FRAGMENTS 最后一条）：
    # FRAGMENTS["handlers_lanes.py"] = [...20 个碎片...]

## 口径

- 拼接顺序 = 列表顺序，**不要按字母序**：断言里常有「A 在 B 之前」这种隐含依赖。
- 拼接用 `"\n"` 连接，不是原样拼字节；有没有 BOM、行尾是什么都不影响 `in` 判断。
- 读不到文件直接抛异常，不要静默返回空串——静默空串会让 `"x" in ""` 恒 False，
  测试红得莫名其妙，还会被误判成产品回归。
"""

import pathlib
import re
import hashlib
import tempfile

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
    # P189：handlers_jobs.py（3346 行 / 25 辅助函数 + 7 常量 + 一个 2801 行的 Jobs_Mixin
    # 42 方法）拆成子包 webapp/handlers_jobs/。
    # 这一批与前几批形态不同：不是「若干函数模块」，而是「4 个辅助模块 + 7 个 mixin 类 +
    # 门面把一个空壳类多重继承组合起来」——方法必须留在类里，所以切方法就是切类。
    # 顺序 = 原文件里**每个文件最早那段代码**的行号（queue L103 → facts L170 →
    # glossary L207 → cache L219 → delete L549 → char L602 → get L630 → run L1332 →
    # render L1594 → video L1744 → doc L3014），deps 与门面是新增的、垫在最后。
    "handlers_jobs.py": [
        "webapp/handlers_jobs/queue.py",
        "webapp/handlers_jobs/facts.py",
        "webapp/handlers_jobs/glossary.py",
        "webapp/handlers_jobs/cache.py",
        "webapp/handlers_jobs/mixins_delete.py",
        "webapp/handlers_jobs/mixins_char.py",
        "webapp/handlers_jobs/mixins_get.py",
        "webapp/handlers_jobs/mixins_run.py",
        "webapp/handlers_jobs/mixins_render.py",
        "webapp/handlers_jobs/mixins_video.py",
        "webapp/handlers_jobs/mixins_doc.py",
        "webapp/handlers_jobs/deps.py",
        "webapp/handlers_jobs/__init__.py",
    ],
    # P190：webapp/static/jobs.js（1868 行）按职责切成 6 个全局脚本。
    # 前端没有 import，靠 index.html 的 <script> 顺序串起来；这里登记的顺序
    # 就是原文件里的先后，也是 <script> 的顺序 —— 断言里若有「A 在 B 之前」的
    # 隐含依赖，靠的就是它。
    "static/jobs.js": [
        "webapp/static/jobs.js",
        "webapp/static/jobs-progress.js",
        "webapp/static/jobs-list-detail.js",
        "webapp/static/jobs-actions-modal.js",
        "webapp/static/jobs-log.js",
        "webapp/static/jobs-params-misc.js",
    ],
    # P191：handlers_lanes.py（10053 行 / 157 辅助函数 / 54 个模块级常量 / 一个 4213 行
    # 62 方法的 Lanes_Mixin）拆成子包 webapp/handlers_lanes/。
    # 形态与 P189 的 handlers_jobs 同构：13 个辅助模块 + 6 个 mixin 类 + deps 收敛层 + 门面。
    # 顺序 = 原文里每组**第一行**的先后（即连续切块顺序），不是拓扑序、也不是字母序：
    # index / 「A 在 B 之前」这类断言靠的就是它。deps 与门面是新增的，垫在最后（同 P189）。
    "handlers_lanes.py": [
        "webapp/handlers_lanes/detail.py",
        "webapp/handlers_lanes/rerun.py",
        "webapp/handlers_lanes/sumcache.py",
        "webapp/handlers_lanes/timebook.py",
        "webapp/handlers_lanes/costbook.py",
        "webapp/handlers_lanes/roweigh.py",
        "webapp/handlers_lanes/weighthist.py",
        "webapp/handlers_lanes/warmup.py",
        "webapp/handlers_lanes/summaries.py",
        "webapp/handlers_lanes/views.py",
        "webapp/handlers_lanes/voices.py",
        "webapp/handlers_lanes/cutcheck.py",
        "webapp/handlers_lanes/timeline.py",
        "webapp/handlers_lanes/mixins_lanes.py",
        "webapp/handlers_lanes/mixins_codev.py",
        "webapp/handlers_lanes/mixins_rerun.py",
        "webapp/handlers_lanes/mixins_codev2.py",
        "webapp/handlers_lanes/mixins_talk.py",
        "webapp/handlers_lanes/mixins_voice.py",
        "webapp/handlers_lanes/deps.py",
        "webapp/handlers_lanes/__init__.py",
    ],
    # P192：static/lanes.js（13803 行单 IIFE / 506 个顶层声明 / 361 个 function）按
    # 「全局平铺 + <script> 顺序」切成 12 片 —— 用户 2027-01-02 拍板，**不收敛到
    # window.Lanes 命名空间**（理由：这一刀不动调用点，代价最低）。
    # 顺序 = lanes.html 里 <script> 的顺序 = 原文件行号先后，不是拓扑序、不是字母序：
    # 断言里「A 在 B 之前」这类隐含依赖靠的就是它。
    # 这 12 片在浏览器里共享全局词法环境，片内没有 IIFE，`'use strict'` 每片自己声明。
    "static/lanes.js": [
        "webapp/static/lanes_01_boot.js",
        "webapp/static/lanes_02_submit_sfx.js",
        "webapp/static/lanes_03_cost.js",
        "webapp/static/lanes_04_ledger.js",
        "webapp/static/lanes_05_voice_batch.js",
        "webapp/static/lanes_06_list_bits.js",
        "webapp/static/lanes_07_listtime.js",
        "webapp/static/lanes_08_jobs_list.js",
        "webapp/static/lanes_09_detail.js",
        "webapp/static/lanes_10_codev_detail.js",
        "webapp/static/lanes_11_recall_probe.js",
        "webapp/static/lanes_12_init.js",
    ],
}

# 相对路径的兜底搜索目录，按优先级：相对 webapp/ 找，找不到再相对仓库根找。
_SEARCH = (WEBAPP, ROOT)

# 需要 node --check 的任务面板脚本清单（P190：jobs.js 1868 行已按职责切成 6 个）。
# 顺序 = index.html 里 <script> 的加载顺序；将来再拆只改这里，测试不用动。
JOBS_PARTS = (
    "jobs.js",
    "jobs-progress.js",
    "jobs-list-detail.js",
    "jobs-actions-modal.js",
    "jobs-log.js",
    "jobs-params-misc.js",
)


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


# P189：拆包时为了让 mixin 模块能拿到 server 的活对象，把 `jobs` / `JOBS_DIR` /
# `_save_job` 等换成了 `_deps.jobs` / `_deps.JOBS_DIR` 这类带别名前缀的写法。
# 于是「源码文本契约」里写死的原字面（`for j in jobs.values()`）就对不上了——
# 这不是掉功能，是改名。归一化把前缀剥掉再比，断言就不用知道别名叫什么。
_ALIAS = re.compile(r"\b(?:_deps|_facts)\.")


def src_norm(rel, encoding="utf-8"):
    """读源码并剥掉 `_deps.` / `_facts.` 别名前缀，供按原字面写的静态断言用。"""
    return _ALIAS.sub("", src_of(rel, encoding=encoding))


# P189：还有一大批测试不是 `src_of(x)` 这种「拿文本」的写法，而是
#   `(ROOT / "webapp" / "handlers_jobs.py").read_text(...)`
#   `_read(ROOT / "webapp" / "handlers_jobs.py")`
#   `("webapp/handlers_jobs.py", "_h_post_run", "…")` 这种元组第一项当路径
# 它们只吃「一个能 read_text 的 Path」。让它们每个都改成 src_of，等于改三十个文件、
# 三种 helper 签名，容易改错。这里反过来做：**造一个真实存在的路径**，内容就是碎片
# 拼接（并已归一化别名），于是这些测试的路径表达式原地换成 src_path(...) 就全兼容。
_FRAG_CACHE = pathlib.Path(tempfile.gettempdir()) / "shuohao_src_frag"


def src_path(rel):
    """返回一个可 `read_text()` 的真实路径；登记过碎片的，内容 = 归一化后的碎片拼接。"""
    key = pathlib.PurePath(rel).as_posix()
    frags = FRAGMENTS.get(key)
    if not frags and key.startswith("webapp/"):
        frags = FRAGMENTS.get(key[len("webapp/"):])
    if not frags:
        p = _resolve(rel)
        if not p.exists():
            raise FileNotFoundError(f"_src.src_path: 找不到 {rel}")
        return p
    text = _ALIAS.sub("", src_of(rel))
    _FRAG_CACHE.mkdir(parents=True, exist_ok=True)
    # 不同 rel 可能同名，用路径哈希前缀隔离，避免互相覆盖
    tag = hashlib.sha1(key.encode("utf-8")).hexdigest()[:8]
    out = _FRAG_CACHE / ("%s_%s" % (tag, pathlib.PurePath(key).name))
    if not out.exists() or out.read_text(encoding="utf-8") != text:
        out.write_text(text, encoding="utf-8")
    return out
