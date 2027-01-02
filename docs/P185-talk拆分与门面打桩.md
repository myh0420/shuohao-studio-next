# P185：拆 `lanes/talk.py`，顺带修掉两个判据洞

## 一、结论先放这儿

`webapp/lanes/talk.py`（2284 行 / 64 个函数 / 29 个常量）已拆成子包 `webapp/lanes/talk/`，
十个文件，最大 417 行，对外 95 个符号一个不少。全量回归见第九节。

这一批真正的收获不是「又拆掉一个 2000 行文件」，而是**判据本身有两个洞**，两个洞在 P183/P184
就已经存在，只是 talk 的形状刚好把它们照出来：

1. **R9 不认 `from 包 import 模块 as 别名`**，于是 talk 被报成「0 处打桩、零风险」，
   实际是 18 处赋值打桩。而 R9 是**拆解排序的依据**，差一点把最脏的一批排在最前面拆。
2. **R10 的前提「打到门面必然无效」只对了一半**，把一类仍然有效的打桩也判成红。
   照它改，会把 `selftest_voice_engine` 改坏。

第三个坑是新的形态：**同目录资源文件的相对路径**（`Path(__file__).parent / "styles_talk.json"`），
进子包后一定找不到。P183 平铺、P184 子包都没有资源文件，所以没踩到。

## 二、前置清理：`_PROBE_CACHE` 被同名定义覆盖（真缺陷，非拆分副作用）

拆之前先扫了一遍 talk 的模块级赋值，发现两个名字各定义了两次：

| 位置 | 名字 | 值的形状 | 谁的缓存 |
|---|---|---|---|
| L375-377 | `_PROBE_CACHE` / `_PROBE_LOCK` / `_PROBE_CACHE_CAP` | `{key: (ts, 时长)}` 元组 | 视频时长探测（ffprobe 结果） |
| L958-960 | `_PROBE_CACHE` / `_PROBE_LOCK` | `{key: {"ok": bool, "at": ts}}` 字典 | HTML 探针（T4 的 `_html_probe_ok`） |

后一组把前一组整个顶掉：两个功能共用同一个 dict，但值的形状不同。后果有两条，
都在同进程里才触发：

- `_html_probe_ok` 的 LRU 裁剪会对元组取 `item["at"]` → `TypeError: tuple indices must be
  integers or slices, not str`。触发条件是同一进程里先跑过视频探测（写入元组），再让 HTML
  探针写满 8 条以上触发裁剪。
- 反过来，视频探测缓存超过 400 条时 `clear()` 会把 HTML 探针缓存一起清空，每个 T4 白重算一遍。

**已修**：L375 那组改名 `_VIDEO_PROBE_CACHE` / `_VIDEO_PROBE_LOCK` / `_VIDEO_PROBE_CACHE_CAP`，
7 处引用同改，并在注释里写明事故原委（指向本文第二节）。测试侧 `selftest_p169_batch.py` 3 处、
`selftest_p166_batch.py` 2 处 `_PROBE_CACHE.clear()` 同步改名。

**证据强度要分清**：缺陷机制是**独立复现**的——脚本 `.tmp/p185_probe_cache_conflict.py`
照原文件结构（同名两次定义 + 元组写入 + 字典裁剪）跑出 `TypeError: tuple indices must be
integers or slices, not str`。这是机制复现，**不是真机复现**：真机上要同进程内 HTML 探针
写满 8 条以上才会炸，本次没有构造出那个场景。所以结论是「代码路径确有缺陷、机制可复现」，
而不是「线上已经炸过」。

## 三、R9 的别名盲区：0/0 是假的，真值是 18/18

talk 的 24 处别名绑定里 **19 处写成 `from lanes import talk as tk`**。R9 的 `stub_points()`
只有一条 `_IMPORT_AS = ^\s*import\s+([\w.]+)(?:\s+as\s+(\w+))?`，抓不到这种写法，
于是摊平结果报 0，台账里也照抄成「另一个 0 风险，排第 3」。

实际是 **18 处赋值打桩**（`.tmp/p185_talk_stubs.py` 逐条列了文件与行）：

| 测试 | 打桩名字 | 处数 |
|---|---|---|
| `selftest_p166_batch.py` | `_probe_video_uncached` / `_final_ok_uncached` | 2 + 2 |
| `selftest_p169_batch.py` | `_FFPROBE_EXE` | 1 |
| `selftest_p171_batch.py` | `_final_ok` | 2 |
| `selftest_talk_force.py` | `_view_from_disk` | 1 |
| `selftest_talk_resume.py` | `_FFPROBE_EXE` | 2 |
| `selftest_voice_engine.py` | `voice_status` | 4 |
| `test_talk_motion.py` | `_PIL_PRESET` / `_PIL_TUNE` | 2 + 2 |

危害不是「数字不准」。R9 的产出直接决定拆解顺序，一个真有 18 处打桩的文件被当成干净文件
排在第 3 位，等于按一份错的成本表施工。修法是把 R10 已经在用的 `_FROM_IMPORT_AS`
复用到 `stub_points()` 里，`scripts/check_layout.py` 已改。

排序结论这次侥幸没错：那 18 处全在 P185 内部一起清掉了，没有留下静默失效的桩。

## 四、九组划分与组级 DAG

按函数级依赖图（0 个多节点强连通分量）切九块，另加门面：

| 组 | 文件 | 行数 | 符号数 | 依赖（组级） |
|---|---|---|---|---|
| core | `core.py` | 193 | 15 | — |
| view | `view.py` | 245 | 4 | core |
| beats | `beats.py` | 274 | 16 | core, view |
| probe | `probe.py` | 178 | 10 | — |
| finalcache | `finalcache.py` | 209 | 13 | probe |
| steps_text | `steps_text.py` | 353 | 7 | core, beats |
| steps_board | `steps_board.py` | 388 | 12 | core, beats |
| motion | `motion.py` | 310 | 13 | core, beats, probe |
| finalize | `finalize.py` | 417 | 3 | core, beats, finalcache, motion |
| 门面 | `__init__.py` | 216 | 2 | core, steps_text, steps_board, finalize |

组级 81 条跨组边，DAG 无环。首版排布曾出现 `beats ↔ view` 环（`_end`/`_skip` 调 `_snap_flush`，
而 `_snap_flush` 又用 `_force`；`step_marks` 又读 `_STEP_KEY`），解决方式是把
`_step_durs` / `_snap_flush` / `_SNAP_ROWS` / `_REQ_TEXT_MAX` 都归 `beats`，把 `_STEP_KEY` 上提 `core`，
让 `view` 只依赖 `core`。**这才是拆包时必须先算组级 DAG 的原因**：函数级无环不等于组级无环。

进子包而不是平铺 `talk_*.py`，是因为 `scripts/` 下已有 `talk_core.py` / `check_talk.py`
等 `talk_` 前缀模块，平铺的 `talk_core.py` 会把 `import talk_core` 劫持掉——P184 拆 codev 时
正是这么炸的，这次直接避开。

## 五、三处路径修正（第三类是本次新遇到的）

| 原写法 | 位置 | 改成 | 不改会怎样 |
|---|---|---|---|
| `Path(__file__).resolve().parent.parent.parent / "scripts"` | core 的 `SCRIPTS_DIR` | `parents[3]` | 指到 `webapp/lanes/scripts`，子进程脚本全找不到 |
| `Path(__file__).resolve().parents[2]` | finalcache 找仓库根 | `parents[3]` | 指到 `webapp`，验片缓存写到 `webapp/logs/` |
| `Path(__file__).parent / "styles_talk.json"` | steps_board 两处 `--style-file` | `Path(__file__).resolve().parents[1] / …` | 去 `talk/` 里找这个 json，T4 直接崩 |

切分器里用三条独立正则（`FIX1` / `FIX2` / `FIX3`）分开处理，**不能一刀切替换 `parent`**：
`__file__.parent` 与 `__file__.parent.parent.parent` 语义完全不同，混在一起改会把前者改错。
资源文件本身不搬家，留在 `webapp/lanes/`，只把路径退一层。

## 六、拆后契约核对

三项全绿（脚本 `.tmp/p185_contract.py`）：

1. **原文件 95 个顶层符号 → 门面缺 0 个**。门面是显式列名 re-export，不用 `import *`：
   64 个函数里大部分下划线开头，`import *` 导不出来。
2. **全仓 25 个引用 talk 的文件、52 个不同属性名 → 门面缺 0 个**。这一项才是真契约：
   拆漏一个名字，调用方跑到那一步才 `AttributeError`。
3. **`core.py` 对兄弟的相对 import 0 条**，底座不绕圈。

另加 `dis` 自检（`.tmp/p184_lint.py`，逐层遍历 `LOAD_GLOBAL` 与「顶层定义 + import 名 + 内置」
比对）：十个文件**未解析全局名 0 个**。

## 七、22 处源码文本契约收敛到 `src_of`

talk 被 22 个测试当**文本**读（`(ROOT / "webapp" / "lanes" / "talk.py").read_text()` 一类）。
P182 建的 `tests/_src.py` 就是为这个准备的，本批登记：

```python
FRAGMENTS["lanes/talk.py"] = [
    core, beats, probe, finalcache, steps_text,
    steps_board, motion, finalize, view, __init__,
]
```

**顺序是原文出现顺序，不是拓扑序**：core L33 → beats L186 → probe L348 → finalcache L411 →
steps_text L657 → steps_board L966 → motion L1302 → finalize L1567 → view L1941 → 门面 L2226。
拓扑序（core → view → beats → …）只用于子模块之间的 import 生成，两回事，混了会让
「A 出现在 B 之前」这类隐含断言假红。

22 处改写分两种形态：18 处是 `(ROOT / … / "talk.py").read_text(...)`，直接换 `src_of("lanes/talk.py")`；
4 处写的是 `_src("webapp/lanes/talk.py")`（这几个文件自己有 `def _src(rel)`，别的调用点还在用），
只改调用点、不动 helper。改完残留 0 处。

`selftest_p103/p104_batch` 里那两行 `not any(x in body for x in ("E:\\","C:\\",...))` 是
**断言代码自己写的词表**，不是泄露，脱敏扫描时要排除——这一点 P184 已经记过，本批沿用。

## 八、18 处打桩怎么分的档

R10 拆完第一遍报 18 处，实际要动的是 14 处，4 处不该动。

**先要一个前提搞清楚**：拆包后三种调用方式，有效性完全不同——

| 调用方式 | 打门面属性 | 打真身 |
|---|---|---|
| 函数体内 `from lanes.talk import f`（handler 那侧） | **有效**：运行时取属性 | 也有效 |
| 包内子模块顶层 `from .core import f` 后裸名调用 | **无效**：调的是自己那份副本 | 有效 |
| 包内子模块 `from .core import core as _core` 后 `_core.f()` | 有效 | 有效 |

于是 R10 分两档：真身目录里**有别的子模块对同名做裸名引用** → hard，判红；
没有 → soft，只提示。P185 的实际分布：

- **hard 14 处**：`_PIL_PRESET`/`_PIL_TUNE`（4）、`_probe_video_uncached`/`_final_ok_uncached`（4）、
  `_FFPROBE_EXE`（3）、`_final_ok`（2）、`_view_from_disk`（1）→ 全部改打真身子模块。
- **soft 4 处**：`voice_status`（4 处都在 `selftest_voice_engine`）→ **不动**。
  因为 `handlers_lanes._precheck` 是在**函数体内** `from lanes.talk import voice_status`，
  每次调用重新取属性，替换门面属性是生效的；改打 `core` 反而会让那条路落空，
  两条断言直接红。

**还有两处必须先改产品代码**：`_final_ok` 定义在 finalcache、被 `finalize.py` 两处**裸名**调用；
`_view_from_disk` 定义在 view、被 `beats.py` 一处裸名调用。这时候光改桩点没用——调用点
自己有一份副本。改成模块引用，与 P184 的 `_render._probe_dur(mp4)` 完全同构：

```python
from . import finalcache as _finalcache     # finalize.py
_ok, _note = _finalcache._final_ok(out_mp4, _tot0)

from . import view as _view                 # beats.py
v = _view._view_from_disk(out)
```

**给下一批的规矩**：拆包前先算「每个被打桩的名字被哪些子模块裸名引用」，
不要只看它定义在哪。`.tmp/p185_stub_targets.py` 就是干这个的，输出直接给「打桩应打在：」哪个模块。

改后逐个单跑：`p166` 36/0（改前 4 条败）、`test_talk_motion` 42/0、`p169` 39/0、
`p171` 51/0、`talk_force` 25/0、`talk_resume` 20/0、`voice_engine` 26/0。

## 九、全量回归与判据状态

**两轮都跑了，第一轮的真红必须写清楚**：

| 轮次 | 日志 | 结果 | 与 P184 基线对比 |
|---|---|---|---|
| 第一轮 | `logs/p185_runall.log` | 287 项 / **276 通过 / 11 失败** | 新增 1 条 `selftest_media_bridge`，消失 1 条 `selftest_qc_timeout_resume` |
| 第二轮（修后） | `logs/p185b_runall.log` | 287 项 / **276 通过 / 11 失败** | **新增 0 条、消失 0 条**，与 `logs/p184b_runall.log` 逐条同名 |

第一轮那条 `selftest_media_bridge` 是真红，不是环境抖动。失败项是
「接线：只在 lanes 内（talk.py 唯一 import 点）」，判据写的是
`tsrc.count("from lanes import media_bridge") == 1`。拆包后切分器把原 import 块
**原样复制进每个子模块**，拼接源里这句话出现了九次——不是重复接线，是九份文件各带一行。

修法是**换算口径而不是放宽标准**，断言意图换成两条等价判据：子包内每个模块至多一行
（防真重复接线）、全仓除 talk 子包外无人 import 它（防散到 handlers 或其他支路）。
改后单跑 37 项全过。

第二轮 11 条与 P184 基线逐条同名：`outline_token_budget`、`grade_concat`、`video_p1`、
`video_theme_and_ref_fallback`、`model_manifest`、`p15_fallback`、`api`、`canvas_writeback`、
`writeback_impact`、`p165_batch`、`qc_timeout_resume`。最后一条是负载敏感的
「无进展时按 idle 判超时」（第一轮因负载轻反而过了），P184 时就已据实标注为本批之外。

**判据现状**（`scripts/check_layout.py` 实跑）：红项 **2 个 / 共 11 条规则**。

| 规则 | 状态 | 说明 |
|---|---|---|
| R1 / R1b / R2 / R3 / R4 / R4b / R5 | 绿 | R1 55 族顶格、R5 四个超 3000 行文件全登记 |
| R6 | **红** | 最大单文件 13803 行 `webapp/static/lanes.js`（硬上限 8000） |
| R7 | · | 台账待拆队列剩 **7 个**（talk 已出队） |
| R8 | · | 拆前文本断言：lanes.js 99 / handlers_lanes 82 / handlers_jobs 24 / board_video 16 / provider_gen 11 / jobs.js 8 / board 7 |
| R9 | **红 5/7** | provider_gen 13、board_video 29、board 6、handlers_jobs 15、handlers_lanes 6；lanes.js / jobs.js 为 0 |
| R10 | 绿 | 0 处必然失效，另 4 处 soft（`voice_status`） |


## 十、本批未做完 / 未验证的

- `selftest_grade_concat`（"独立 CLI：没有 job_runtime 时不用可取消执行器"）与
  `selftest_qc_timeout_resume`（"无进展时按 idle 判超时"）两条环境敏感断言仍在，属另一条线，
  修法是前者显式从 `sys.modules` 摘掉 `job_runtime`、后者换假时钟或放宽容差。
- `board.py`（2031）与 `board_video.py`（1909）仍需一起动，且 R9 合计 35 处风险要先收敛。
- 架构图 `docs/流程图_代码架构.png` 与 `docs/流程图_运行流程.png` 仍标旧名与旧端口，
  L4 领域层里 `creative`、`codev`、`talk` 三格都已与代码不符，重画的事还悬着。
