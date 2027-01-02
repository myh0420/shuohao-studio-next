# P186：board.py 按职责切成七块，暴露「同名多副本」

> 批次：P186（承接 P183 creative / P184 lanes.codev / P185 lanes.talk 三刀）
> 对象：`webapp/board.py`，2031 行 / 44 个函数 / 11 个常量 / 55 个顶层符号
> 结果：子包 `webapp/board/` 七个模块 + 门面，最大单文件 544 行；对外契约 55 个符号一个不少

---

## 一、结论

`webapp/board.py` 已经不存在了，它现在是 `webapp/board/` 这个包：

| 模块 | 行数 | 职责 |
|---|---|---|
| `core.py` | 255 | 常量口径（机位 / 景别 / 禁令 / 视频族）+ recipe 索引 + roll-call 参数 + 几个纯函数 |
| `plan.py` | 234 | `_assign_seconds` / `_distribute_beats` / `_normalize_recipes` / `_group_segments` |
| `shots.py` | 323 | `_sanitize_*` / `_fix_cut` / `_build_h3_zh` / `_merge_staging_blocking` |
| `episodes.py` | 410 | `_assemble_episode` / `_creative_prompt` / `_parse_script_beats` / 站位刷新 |
| `checks.py` | 301 | `_validate_board` / `_board_hard_check` / 交付锁 / 风格锁 / 变更集 |
| `report.py` | 258 | `render_board_html` / `_render_run_reports` |
| `generate.py` | 544 | `_generate_storyboard_agnes`（300 行）/ `_generate_keyframes`（164 行） |
| `__init__.py` | 145 | 门面：引导 import + 显式 re-export |

三条硬指标：**55 个顶层符号门面缺 0 个**；**全仓 10 个引用文件里 23 个属性访问全部解析得到**；
**`core.py` 对兄弟的相对 import 0 条**。函数体与原文件逐字一致，只是搬了位置。

判据侧的变化：R7 队列 7 → **6 个**，R8 少了 board 的 7 处，R9 从 5/7 → **4/6**（board 出队），
R10 仍是 **0 处 hard**。红项总数没变（2 个：R6 的 `lanes.js` 与 R9 的四个待拆文件），
但待拆清单短了一格。

---

## 二、为什么这一刀是 board

台账里 board 排第四，前一版计划写着「与 board_video 一起动」。这版单独先拆它，理由是成本表：

| 文件 | 行数 | 文本断言 R8 | 打桩风险 R9 | 最大单函数 |
|---|---|---|---|---|
| `board.py` | 2031 | 7 | 6 / 16 | 300 行 |
| `board_video.py` | 1909 | 16 | **29 / 29** | **994 行** |

`board_video` 的 994 行巨函数 `generate_videos_for_board` 是硬骨头：它一个人占全文件一半，
拆包只能把它整体搬到某个模块里，最大文件仍在 1000 行以上，收益有限；而 29 处打桩全是
`time` / `_beat_job` / `_check_cancelled` 这类跨模块副本，得先收敛一轮才敢动。

board 相反：最大函数 300 行，44 个函数**互相之间没有环**，切完最大文件 544 行，一刀能砍掉
65% 的臃肿。按「先啃成本低的、先把判据的洞补完」的一贯顺序，board 应该先走。

---

## 三、七块怎么切

依赖图实测（函数级）：55 个节点、51 条边、**0 个多节点强连通分量**——这是能按职责切的硬前提。
只要有一个环，环上的两组就必须合并，或者把某个名字上提到底座。

按七组切开后 41 条跨组边**全部单向**：

```
core  ← plan / shots / checks / report
      ← episodes（还依赖 plan + shots）
      ← generate（还依赖 episodes + checks）
```

组级 DAG 无环，`python .tmp/p184_deps.py webapp/board.py .tmp/p186_board_groups.json` 直接验。
切分器按这张 DAG 生成 `from .xxx import (...)`，不手写 import。

**为什么不按连续块切**：board 的 core 里有 16 个小工具散布原文 L113~L2016（`_staging_has_manual_placements`
在 L113，`_render_roll_call_args` 在 L2016）。按连续块切会切出十几个「什么都有一点」的碎片，
每个碎片都同时碰常量、配置、提示词——那只是把一本书撕成几份，不是分层。

---

## 四、三个新坑

### 4.1 import 区中间夹着引导语句

`board.py` 的 import 区是 L9–L50，中间夹着三行非 import：

```python
_WEBAPP_DIR = Path(__file__).parent.resolve()      # L20
if str(_WEBAPP_DIR) not in sys.path:               # L21-22
    sys.path.insert(0, str(_WEBAPP_DIR))
if str(SCRIPTS_DIR) not in sys.path:               # L34-35
    sys.path.insert(0, str(SCRIPTS_DIR))
```

这段引导代码**必须整段复制进 7 个模块**（每个子模块单独 import 时都要把 `webapp/` 与 `scripts/`
塞进 `sys.path`，否则 `from app_state import ...` 立刻失败）。复制本身没问题，问题在**段收集**：

遍历 `tree.body` 时 `_WEBAPP_DIR` 是一个独立 `Assign` 节点，`end_lineno=20`，
而 `prev_end` 初始值是 `imports_end=50`。`lines[50:20]` 是反向切片，Python 返回空串，
同时 `prev_end` 被拉回 20——后面每个节点都从 20 开始切，全错位。

首版就是这个毛病：7 个文件里 5 个是空段，剩 2 个内容错乱。修法两行：

```python
start = max(prev_end, node.lineno - 1)
segs[g].append("".join(lines[start:node.end_lineno]))
prev_end = max(prev_end, node.end_lineno)
```

看起来像防御性写法，实际是必须——**前置条件（import 区连续）在 board 上不成立了**。

### 4.2 一个名字多份副本：打桩要打「所有裸名调用它的模块」

R9 原来数的是「测试打桩的名字是从别处 import 来的」（`time` / `run_checked` / `_find_ffprobe`）。
board 拆完暴露第二层：**同一个名字，拆后在子包内部会有多份副本**。

`selftest_board_retry` 有 12 处赋值桩，用来跑 `_generate_storyboard_agnes`。第一版按「定义在哪打在哪」
分配：`_ep_cut_count` 定义在 `core`，就打 `core`。结果两条断言红：

```
第 2 轮只应切 E01 [[], [], []]
E02 保留第 1 轮结果、未被第 2 轮重写
```

原因是 `_ep_cut_count` 被 `episodes`（`_assemble_episode` 体内）和 `generate` **各自 import 一份**。
打 `core` 只改了 core 那份，`_assemble_episode` 拿到的仍是真身 → 按真实剧本算出 0 个 cut →
假切镜变成空列表。看着像产品坏了，其实是桩只打到一半。

用 AST 一次算清「每个名字被哪些子模块裸名 LOAD」，得到这张表：

| 名字 | 定义在 | 裸名调用在 | 打桩必须打的模块 |
|---|---|---|---|
| `_shot_recipes_dir` | core | generate | generate |
| `_recipe_assign_enabled` | core | generate | generate |
| `_ep_cut_count` | core | episodes, generate | **episodes + generate** |
| `_script_line_beats` | episodes | generate | generate |
| `_parse_script_beats` | episodes | generate | generate |
| `_creative_prompt` | episodes | generate | generate |
| `_assemble_episode` | episodes | generate | generate |
| `_enrich_agnes_prompts` | episodes | generate | generate |
| `_merge_staging_blocking` | shots | generate | generate |
| `_validate_board` | checks | generate | generate |
| `_llm_chat` | （llm 副本） | generate | generate |
| `parallel_map` | （llm 副本） | generate | generate |

测试里落成一张表加一个小 helper，恢复逻辑走同一张表：

```python
_STUB_MODS = {"_ep_cut_count": (_bd_gen, _bd_eps), ...}

def _stub(name, value):
    for m in _STUB_MODS[name]:
        setattr(m, name, value)
```

改完 12 处全绿。

### 4.3 `__file__` 第四种形态

| 原写法 | 位置 | 进包后 | 不改会怎样 |
|---|---|---|---|
| `Path(__file__).parent.resolve()` | L20 的 `_WEBAPP_DIR` | `Path(__file__).resolve().parents[1]` | 指到 `webapp/board/`，`sys.path` 塞错一层，所有兄弟 import 崩 |

四种形态到这批齐了。切分器里四条正则独立处理，顺序 **FIX4 → FIX1 → FIX2 → FIX3**（先具体后宽泛）；
`FIX3` 的负向前瞻 `(?!\s*\.resolve)` 保证它不会把 `.parent.resolve()` 也一起吃掉，
否则会双改出 `Path(__file__).resolve().parents[1].resolve()` 这种荒唐写法。

---

## 五、文本契约：11 处断言、12 个文件

拆前 R8 报 board 有 7 处「把文件位置当契约」的断言。实际动手时搜出来 **11 处读 `board.py`**
（R8 只统计 `read_text()` + `"字面" in src` 那一类，漏了 AST 取函数体、`_fn_src` helper 两类）。
逐处看了断言意图，**全部换算读法、一个字不改断言**：

| 文件 | 原读法 | 换算后 |
|---|---|---|
| `selftest_writeback_impact` | `BOARD = WEBAPP/"board.py"` → `BOARD.read_text()` | `src_of("board.py")` |
| `selftest_keyframe_progress_steps` | `_fn_src(WEBAPP/"board.py", name)` | helper 支持 str 相对路径 → `src_of` |
| `selftest_storyboard_report_rollcall` | `(WEBAPP/"board.py").read_text()` | `src_of("board.py")` |
| `selftest_report_qc_pane` | 同上 | 同上 |
| `selftest_undefined_name` | 同上 | 同上 |
| `selftest_aspect` | 同上 | 同上 |
| `selftest_board_entry` | `_read(ROOT/"webapp"/"board.py")` | `src_of("board.py")` |
| `selftest_video_staging_continuity` | `(ROOT/"webapp"/"board.py").read_text()` | 同上 |
| `selftest_video_theme_and_ref_fallback` | 同上 | 同上 |
| `selftest_p73_batch` | 自带 `src(rel)`，`ROOT / rel` | helper 改成 `src_of(rel)` |
| `selftest_upstream_health` | `(ROOT/"webapp"/"board.py").read_text()` | `src_of("board.py")` |

`tests/_src.py` 登记 `FRAGMENTS["board.py"]` 八碎片。**这批的顺序不是原文顺序，是拓扑序**——
core 的 16 个小工具散布全文，任何单块顺序都还原不出原文。可以这么做的依据写在 `_src.py` 里：
实测 11 处断言里 2 处只看**函数体内**连续性（同文件内成立）、2 处 AST 取函数体（位置无关）、
7 处是 `"字面" in src`（顺序无关）。

顺带补了一个前缀互认：`src_of("board.py")` 与 `src_of("webapp/board.py")` 视为同一个键。
`selftest_p73_batch` 自己的 `src(rel)` helper 以仓库根为基准，传的是带前缀的路径，
不互认就会漏掉碎片、退化成读单文件再 `FileNotFoundError`。

---

## 六、打桩面：16 处全数处理

| 处 | 在哪 | 改法 |
|---|---|---|
| 12 处 | `selftest_board_retry`（`B._xxx = fake`） | 按 4.2 的表打到真身模块，含 `_ep_cut_count` 打两处 |
| 4 处 | `selftest_undefined_name`（`board.run_checked = …`） | 改 `board.checks.run_checked` —— `_validate_board` 的真身在 `checks`，`run_checked` 是那边的 import 副本 |

R9 报的「6 处跨模块副本」与本批实测的 16 处，差额来自判定口径：R9 只把「从别处 import 来的名字」
算风险，而 board 自己定义的 10 个函数**打完门面也会失效**（真身搬进子模块了）。这类 R9 不算、
R10 会抓——所以 R10 是这批的兜底判据，实测 **0 处 hard、0 处 soft（board 侧）**。

---

## 七、判据不能因为拆分而变松

`selftest_safe_delete_guard` 有一段扫运行期模块裸 `.unlink()`：

```python
runtime_modules = ["server.py", "runlock.py", "board.py", "creative.py", ...]
for fnm in runtime_modules:
    p = WEBAPP / fnm
    if not p.exists():
        continue
```

**「文件不存在就跳过」在单文件时代是宽容，在包时代是漏洞。** `board.py` 拆完不存在了，
这条检查就静默跳过，没人会发现少了 2000 行代码的 `unlink` 体检。已改成逐个子模块扫：

```python
_bdir = WEBAPP / "board"
if _bdir.is_dir():
    _targets += [("board/" + q.name, q) for q in sorted(_bdir.glob("*.py"))]
```

这类「判据自己变松」比测试变红危险得多——红至少有人看见。

**同类隐患已记在台账 9.5，本批没动**：`creative.py`（P183 拆成 4 个平铺碎片）、`lanes/codev/`、
`lanes/talk/` 都不在那张列表里，也就是说这三处的裸 `unlink` 体检从拆的那天起就漏了。
补它需要单独一批，因为可能扫出真问题、会带出新的红项，混在拆分批次里会让归因不清。

---

## 八、契约三项核对

`python .tmp/p186_contract.py`：

```
1) 原顶层符号 55 个 → 门面缺 0 个 []
2) 扫描 10 个引用 board 的文件；属性访问 23 个不同名字 → 门面缺 0 个 []
3) core.py 里对兄弟的相对 import 0 条（应为 0）[]
```

第 2 组才是真契约：`server.py`、`handlers_jobs.py`、`pipeline_steps.py` 与七个测试都对 board
做属性访问，拆漏一个名字，调用方要到运行时才 `AttributeError`。

另外 `dis` 自检（未解析全局名）七个模块合计 **0 个**，说明每个模块的 `LOAD_GLOBAL` 都能在
自己的 import + 定义里解析到。

---

## 九、全量回归

`python tests\run_all.py` → `logs/p186_runall.log`：

```
汇总：277 通过，10 失败，0 已知失败（共 287）
```

与 P184b / P185b 基线（均 287 / 276 / 11）逐条比对：

- **新增 0 项**
- **消失 1 项**：`selftest_qc_timeout_resume`

十项失败名单：`outline_token_budget`、`grade_concat`、`video_p1`、`video_theme_and_ref_fallback`、
`model_manifest`、`p15_fallback`、`api`、`canvas_writeback`、`writeback_impact`、`p165_batch`。

消失的那一项是**负载敏感断言**（「无进展时按 idle 判超时」），P184b / P185b 两轮都红、这轮绿，
说明它随机器负载摇摆，与 board 拆分无关——本批没有碰 `qc_loop` 的任何一行。
所以「本批没有引入回归」这个结论能站住，但**不能**记成「修好了一条」：它下次可能还红，
先按已知的环境敏红处理，修法见第十节。

13 项受影响的单测在拆分后单跑过一轮：11 ✓ / 2 ✗，两条红的与全量里的 `writeback_impact`、
`video_theme_and_ref_fallback` 是同两条，且在 P184b / P185b 日志里早就红。

---

## 十、这批没做完的

1. **`board_video.py` 还没动**。994 行巨函数是它自己的问题（不是拆分手法的问题），
   要先把 29 处打桩收敛一轮（`time`×12、`_beat_job`×7、`_check_cancelled`×4、`run_checked`×2、
   `_find_ffprobe`×2），再决定是「巨函数留在单模块」还是「按段落切函数体」。
2. **判据 R9 仍看不到子包内部副本**。它只算「测试 → 目标模块」一层，算不出 4.2 那种
   「一个名字被两个子模块各持一份」。修法是给 R9 加一个「拆后复查」分支，代价是要建函数级调用图，
   建议并入下一批做 board_video 时一起做。
3. **`selftest_safe_delete_guard` 的同类漏洞（creative / codev / talk）** 见第七节。
4. **两条既有环境红**：`selftest_writeback_impact`（`output/` 下 190 个 run 目录里没有一个带
   `storyboard/board.json`，找真实 run 那一段必然失败）与 `selftest_video_theme_and_ref_fallback`
   （断言字面 `video_style_prefix(_genre, _look)` 在原文件里就不存在——原文是换行写法）。
   两条在 P184b / P185b 的日志里都是 ✗，不是本批引入。前者要造一个真 run 才能验，后者要重新
   对齐断言与实现，都属另一条线。
5. **架构图未重画**：`docs/流程图_代码架构.png` 里 L4 的 `creative` / `codev` / `talk` / `board`
   四格已全部与代码不符，仍标旧名与 8765 端口。从 P180 悬到现在。
