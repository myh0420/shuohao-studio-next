# webapp 目录规范（P181 起）

配套判据脚本：`scripts/check_layout.py`（可复跑）。配套台账：`docs/大文件拆分台账.md`。

---

## 0. 一句话

webapp 看起来乱，不是因为文件多，是因为 **66 个文件全摊在一层、看不出谁属于哪一层**，而且
里面混了一个 5882 行的备份和一个一次性修复脚本。规范要解决的不是"把文件数变少"，而是让两件事
各有唯一答案：**新代码该放哪**、**老代码该不该拆**。

---

## 1. 现状实测（`splitlines()` 口径）

| 指标 | P181（2027-01-01） | P183（2027-01-02） | 备注 |
|---|---|---|---|
| 仓库入库文件 | 2807 | 2817 | `git ls-files` |
| webapp 顶层入库文件 | 61 | **64** | 判据 R1b 只报数，因为拆解会让它变大 |
| webapp 顶层**族**数 | 56（按 P183 口径回算） | **55** | R1 判红用族数，上限 55 → **绿**（P183 改口径，见第 5 节） |
| 超 1200 行 | 16 个 | 16 个 | 少了 `creative.py` 3193，多了 `creative_script_trim.py` 1518 |
| 超 3000 行 | 6 个 | **5 个** | `lanes.js` 13803、`handlers_lanes.py` 10053、`server.py` 4300、`lanes/codev.py` 3457、`handlers_jobs.py` 3346 |
| 超 8000 行 | 2 个 | 2 个 | `lanes.js` 13803、`handlers_lanes.py` 10053；**R6 仍红**（硬上限 8000） |
| 备份/死代码残留 | 1 处 5882 行 | 0 | `handlers_lanes.py.bak_p124`，P181 已移出 |
| 一次性脚本残留 | 1 处 83 行 | 0 | `.fix_art_gate.py`，P181 已移出 |
| 独立 CLI 摊在顶层 | 1 个 `model-config.py` | 0 | P183 挪进 `webapp/tools/` |

**P192 收尾实测（这张表之后的最新现状）**：超 3000 行 **剩 1 个**（`webapp/server.py` 4300），
超 8000 行 **0 个** —— `lanes.js` 13803 已切成 12 片 13788 行，R6 从红转绿。R7 待拆队列 **剩 0**，
R8 / R9 队列成本随之为 0。红项 **0 / 12**。详见第 16 节。

一个容易被误判的点：本地 `webapp/.jobs`（530 文件）、`__pycache__`（40）、`.cache`（49）、
`_locktest`（1）看起来最乱，但它们 **本来就不入库**（`.gitignore` 已挡）。判据只评 git 跟踪的文件，
否则每次必红、失去指导意义。

**「族」是什么**：同目录里存在 `foo.py` 时，`foo_bar.py` 归入 `foo` 族，一族算 1 个顶层单位。
`creative.py` + `creative_core` + `creative_outline` + `creative_script` + `creative_script_trim`
+ `creative_art` + `creative_cast` + `creative_flow` 这 8 个文件算 **1 族**。它表达的是
「一个职责域占几个顶层位」，而不是「磁盘上有几个文件」——后者在正确拆分下必然变大。

---

## 2. 六层职责：文件该放哪

判断一个新文件属于哪层，只问一个问题："**它的失效方式是什么？**"

| 层 | 目录位置 | 现有代表 | 失效方式 | 是否走 HTTP |
|---|---|---|---|---|
| **L6 装配** | `webapp/server.py`、`pipeline.py` | 三张路由表、`class Handler`、mixin 注入、三个池、Runner | 起不来 / 路由 404 | — |
| **L5 入站** | `webapp/handlers_*.py` | `handlers_jobs`、`handlers_lanes`、`handlers_config`、`handlers_image_cb`、`handlers_studio` | 某接口 500 / 字段不生效 | 是 |
| **L4 领域** | `webapp/creative*.py`（P183 起内部按 core / outline / script / script_trim 四块，`creative.py` 只是门面）、`pipeline_steps.py`、`webapp/board/`（P186 起子包：core / plan / shots / episodes / checks / report / generate + 门面）、`board_video.py`、`prepare_plan.py`、`script_regen.py` | 11 步流水线、角色与美术、分镜与看板渲染 | 产物内容错 | 否 |
| **L3 契约/判据** | `anchor_spec`、`style_lock`、`change_set`、`delivery_spec`、`artifact_checks`、`run_manifest`、`lane_scope`、`qc_loop`、`qc_layers` | "某份产物该长什么样"的规则与指纹 | 该拦的没拦住 | 否 |
| **L2 基础设施** | `jobdb`、`runlock`、`job_runtime`、`app_state`、`creds`、`job_mirror`、`upstream_health`、`cfg_audit` | 持久化、锁、依赖注入、配置与凭据 | 进程级故障、数据丢 | 否 |
| **L1 表现** | `webapp/static/*.js` | `lanes.js`、`jobs.js` | 页面点不动 / 白屏 | 消费 HTTP |
| **横切工具** | `webapp/text_utils`、`run_params`、`run_warnings`、`thumbs`、`file_index`、`alive_index`、`detail_cache`、`list_view` | 纯函数与缓存 | 各处轻微不一致 | 否 |

---

## 3. 新文件落位决策树（按顺序问，命中即停）

1. **它有路由吗？** 有 → L5，新建 `handlers_xxx.py`。**不许往已有 mixin 里接着塞**——单个
   `handlers_*.py` 超过 800 行就必须单独成文件（这条比行数上限更严，因为 HTTP 层拆分零风险：
   server.py 注入列表加一行即可，`handlers_studio.py` 159 行就是照这个做的）。
2. **它是一次 run 里按顺序跑的一步吗？** 是 → 在 `pipeline_steps.py` 加一个 Step 类，**不新建文件**
   （16 个 Step 平铺本身就是设计，见台账第三节）。
3. **它规定"产物该长什么样"、要算指纹/落锁/对账吗？** 是 → L3，一个契约一个文件，
   命名 `xxx_spec.py` / `xxx_lock.py` / `xxx_check.py`。
4. **它管持久化、锁、依赖注入、凭据、健康探测吗？** 是 → L2。
5. **它是纯字符串/时间/数组/路径处理吗？** 是 → 横切工具，**先翻 `text_utils.py` 有没有现成的**，
   没有才新建；新建文件不超过 300 行，超了就说明它其实是 L3 或 L4。
6. **它是给人手动跑一次的命令行工具吗？** 是 → `webapp/tools/`，不要摊在顶层。
   `model-config.py` 已于 P183 挪进去（`python webapp/tools/model-config.py list`）。它内部用
   `Path(__file__)` 推配置路径，挪层后改成「在 `tools/` 下就退一层」的自适应写法——
   **再挪到更深的目录只需要改那一个判断**，别硬写 `parent.parent`。

---

## 4. 搬迁与归档规程

- **死代码不删，移到坟场**：`archive/<日期>_bak/<原相对路径>`。`.gitignore` 已挡 `/archive/`，
  本地留底、不入库。本批建的是 `archive/2027-01-01_bak/webapp/handlers_lanes.py.bak_p124`。
- **备份命名禁令**：`handlers_lanes.py.bak_p124` 这种写法连 `*.bak` 都挡不住（后缀是 `.bak_p124`），
  已在 `.gitignore` 补 `*.bak_*`。今后备份要么进 `archive/`，要么用 `.bak` 结尾。
- **一次性脚本**：`scripts/历史脚本/`（已挡）或 `webapp/tools/`。判断标准是"写死了某个具体 run 目录"，
  `.fix_art_gate.py` 就写死了 `output/run-1793875924/art/art.json`，属明确的一次性。
- **搬模块必须全查两处根路径推导**：`app_state.PROJECT_ROOT` 和 `Path(__file__).resolve().parent.parent`。
  前者搬目录后仍对，后者一换层级就断——这是本项目踩过的坑，搬完必须 grep 一遍。
- **搬完两道闸**：`python scripts/check_layout.py` 不许新增红项；`run_all.py` 全量回归的通过数
  必须与 P180 基线（287 项 / 276 通过 / 11 失败）对齐，任何编号由绿转红即视为本次搬迁失败。

---

## 5. 判据：十三条规则（R1–R12，其中 R1b 为补充口径）

| 规则 | 管什么 | 阈值 | 现状（P187） |
|---|---|---|---|
| R1 | webapp 顶层**族**数（P183 从「文件数」改口径） | ≤ 55 | **绿**（55） |
| R1b | webapp 顶层文件数（只报数，不判红） | — | 63 个 |
| R2 | 备份/残留文件不得入库（`.bak`/`.old`/`.orig`/`.rej`/`~`/`bak_`） | 0 | 绿 |
| R3 | webapp 顶层不得有 `.`/`_` 开头的一次性脚本 | 0 | 绿 |
| R4 | 被 import 但不可 import 的命名（连字符） | 0 | 绿 |
| R4b | 顶层独立命令行工具（提示挪 `webapp/tools/`） | 提示 | **0 个**（P183 挪走 `model-config.py`） |
| R5 | 超 3000 行文件必须在台账登记 | 0 未登记 | 绿（**4 个**全登记，codev / talk / board / board_video 已退出） |
| R6 | 最大单文件行数硬上限 | ≤ 8000 | **红**（13803，`lanes.js`） |
| R7 | 台账"待拆队列"还剩几个没拆（P184 改成按队列全量） | 不判红 | **5 个**（P187 拆掉 board_video） |
| R8 | 拆前成本：tests 里把文件位置当契约的断言数（P182 加，P184 改按队列全量） | 只报数 | lanes.js 99 / handlers_lanes 82 / handlers_jobs 23 / provider_gen 11 / jobs.js 8 |
| R9 | 拆前打桩清点：待拆文件里多少桩会被拆开打断（P184 加，P185 补别名写法，P186 补「同名多副本」） | 0 处风险 | **红 3/5**（provider_gen 13、handlers_jobs 15、handlers_lanes 6；lanes.js / jobs.js 为 0） |
| R10 | 拆后复核：赋值打桩打在门面副本上（P184 加，P185 分 hard / soft 两档） | 0 处必然失效 | 绿（0 处 hard，另 4 处 soft；反向注入一处即报红，见 P184 第六节） |
| R11 | 包内多副本复核：本包自己定义的符号里，被 ≥2 子模块裸名 LOAD，而测试只直打到一份（P187 加） | 0 处 | 绿（4 个包 0 处；反向注入一处即报红） |


**为什么 R1 从「文件数」改成「族数」**：拆大文件必然让文件数变多（`creative.py` 一刀 1 → 5），
拿文件数当闸门等于「拆得越对越红」，还会与本该奖励它的 R6 互相打架。族的定义见第 1 节。
改口径后 `creative` 8 个文件仍是 1 族，**拆解没有增加任何顶层单位**，这才是判据该看的。

**为什么 R7/R8 从「只扫 >3000 行」改成「按台账队列全量」**：P184 发现台账写着要拆
`provider_gen`（2678）、`board`（2031）、`talk`（2276），但判据只在 `big` 里筛，
**台账说要拆的东西判据不管**——等于没有闸门。改成解析台账表格行之后，`talk` 的 22 条、
`board` 的 7 条才第一次出现在 R8 里。

**R9 管什么**：拆前数两样东西——测试打了这个模块多少处桩，其中多少处会**在拆开后静默失效**。
两类：跨模块副本（`from llm import f` 后裸名调用的 `f`）与模块全局（`_DEADLINE` 这类被函数裸名
读写、又被别的模块 import 成值拷贝的名字）。桩失效不会报红，只会悄悄改成测真函数，
所以它必须是闸门而不是提示。消红办法见 P183 对 `llm` 的收敛。

**R10 管什么**：R9 只管"拆之前"，P184 拆完才发现还有一类 R9 算不出来的坑——
**赋值打桩打在门面上**。拆前 `codev._probe_dur = fake` 是打真身（单文件时门面就是真身），
拆后 `_probe_dur` 搬进 `codev/render.py`，门面上的那个只是 import 时的一份副本，
C6 在 `steps.py` 里调的是真身，桩静默失效：测试一路绿到 C6，然后
`FileNotFoundError: codev_report.json`（报告根本没写出来）。

R10 的判定不需要调用图：**门面自己不定义这个名字**（`facade_exports()` 已把门面 own 定义的
排掉），那么调用一定发生在子模块里，打到门面必然无效。门面清单在 `FACADES` 里，
新拆一个模块组就登记一行。

**R10 必须自证能抓**：空壳判据比没有判据更坏。P184 的做法是反向注入——把已修好的
`_cv_render._probe_dur` 临时改回 `codev._probe_dur`，R10 必须报出「真身在
`webapp/lanes/codev/render.py`」，改回来必须归零。这条自证脚本留在 `tests/` 之外的手工步骤里，
报告第六节记了结果。

**故意留红**：R6 这条是刻意不放宽的。它红在哪，下一批就该拆谁——目前指向 `static/lanes.js`
（13803 行 / 99 条文本断言 / 打桩 0 但文本断言最多），台账里排最后一个，风险最高。

---

## 6. 本批（P181）做了什么 / 没做什么

**做了**（全部为零行为改动）：

1. `webapp/handlers_lanes.py.bak_p124`（5882 行、294 KB）→ `archive/2027-01-01_bak/webapp/`，并从 git 取消跟踪。
2. `webapp/.fix_art_gate.py`（83 行）→ `scripts/历史脚本/`，并从 git 取消跟踪。
3. `.gitignore` 补三组：`/archive/`、`*.bak_*`、`/scripts/_*.py` + `/webapp/_*.py`。
4. 新增判据 `scripts/check_layout.py`（八条规则，可 `--strict` 当批次闸门）。
5. 新增本文件与 `docs/大文件拆分台账.md`。

**没做，且是有意不做**：一个模块都没搬、一个文件都没拆。原因很直接——先把"什么算乱"写成
可执行判据，再动结构，否则拆完下一批又会慢慢乱回去，而且没有一个东西能证明它变好了。

---

## 7. 下一批（P182）第一刀

`webapp/handlers_lanes.py` 10053 行 → 按子域拆成 4–5 个 mixin（列表 / 详情 / 成本 / 门禁 / 探针）。

> **P182 更正**：这个判断是错的，别再照着做。`handlers_lanes.py` 被 **82 条**测试拿"文件位置"当契约，
> 拆完会整片变红；`creative.py` 3193 行只有 **1 条**。拆解顺序必须按 R8 实测成本排，不按行数排。
> 现行方案：先做 `tests/_src.py` 垫层把文本断言的搜索范围收口，再从成本最低的 `creative.py` 开始。
> 详见 `docs/大文件拆分台账.md` 第二节与 `docs/P182-拆前算价与测试解耦垫层.md`。

<details><summary>P181 当时的理由（保留，用于对照）</summary>

选它是因为**这个项目的架构已经支持这么拆**：`server.py:4275` 起就是动态注入五个 mixin
（`Jobs_Mixin` / `Config_Mixin` / `ImageCallback_Mixin` / `Lanes_Mixin` / `Studio_Mixin`），
多一个 mixin 只改注入列表一行，路由路径和响应格式都不用动——那是能让 `run_all.py` 一眼比对
有没有回归的改法。`static/lanes.js`（13803 行）虽然是最大文件，但它排最后，
因为没有自动化覆盖，只能靠页面实测。

</details>

---

## 8. P183：真拆第一刀，以及判据口径的自我修正

**拆了什么**：`webapp/creative.py` 3193 行 / 39 个顶层函数 → `creative_core.py`（117，常量 +
`_episode_seconds`）、`creative_outline.py`（827，15 个函数）、`creative_script.py`（892，5 个函数）、
`creative_script_trim.py`（1518，18 个函数）、`creative.py`（103，只有 re-export 的门面）。
函数体逐字未改，下游 `from creative import xxx` 一行都没动。详见 `docs/P183-创作域拆分.md`。

**为什么这样分**：函数级依赖图 39 节点 / 42 条边 / **0 个强连通分量**。`core` 出度为 0，
`outline` / `script` / `trim` 三组互相零调用边 —— 分组不是按行数拍的，是按「谁依赖谁」算出来的。
所以四块之间不可能出现循环 import，这不是运气。

**搬迁规程新增一条**（第 4 节「全查两处根路径推导」的补充）：拆出来的每个新模块都要自带
`_WEBAPP_DIR` + `sys.path.insert` 那三行（原文件 L22–24）。不放的话，在某些启动路径下
`import creative_outline` 会因为找不到 `app_state` 而失败；更隐蔽的是门面里那行
`import creative_outline` 发生在门面自己的 sys.path 注入之后，本地能跑、换个 cwd 就断。
这条已写进四个模块的文件头注释。

**判据口径改了 R1**（第 5 节）。理由：拆解让文件数 61 → 64 是**正确方向**，把它判红等于与 R6 对打。
改成按族计数后 `creative` 8 个文件算 1 族，拆解不增加任何顶层单位。同时把 P181 就挂着的
`model-config.py` 挪进 `webapp/tools/`，族数 56 → 55，R1 转绿。

**现在的红项只剩一条**：R6 / `static/lanes.js` 13803 行。它是台账里排最后的那个，
99 条文本断言 + 打桩数未清点，下一批要么单独立项拆它，要么先补一类「按模块归属清点打桩」的判据。

> 追记（P192）：这一条已消解。`lanes.js` 切成 12 片全局平铺，R6 转绿，最大单文件变 `webapp/server.py` 4300 行。见第 16 节。

---

## 9. P184：第二刀拆的是「零打桩」的那个，R9 落地

**拆了什么**：`webapp/lanes/codev.py` 3457 行 / 68 个函数 → **子包** `webapp/lanes/codev/`：
`core.py` 145（常量 / `_cfg` / `_flag` / `_aborted` / gate 日志）、`gate.py` 319、`render.py` 359、
`steps.py` 1377（六步管线）、`edit.py` 597、`prev.py` 501、`cost.py` 302，加 `__init__.py` 192
做门面。详见 `docs/P184-codev拆分与打桩清点.md`。

**为什么进子包而不是平铺 `lanes/codev_*.py`**：`scripts/` 下已有 11 个 `codev_*.py`，
平铺出来的 `codev_render.py` 会把 `import codev_render` 从 scripts 那个劫持掉，
首版部署直接 `ImportError`。子包内一律 `from .render import …` 相对导入，互不干扰。
**这是新落位规则**：`webapp/` 与 `scripts/` 有同名前缀模块时，拆解必须进子目录，不能平铺。

**搬迁规程新增两条**（补在第 4 节）：

1. **子包让 `__file__` 深一层**。原来 `parent.parent.parent` 从 `webapp/lanes/codev.py` 到仓库根，
   进包后同样三层只到 `webapp/`，`SCRIPTS_DIR` 会指到 `webapp/lanes/scripts`。搬进子目录时
   必须重算根路径推导，并真机验一次（跑 `python -c "import ...; print(X)"` 看落点）。
2. **头部只截 import 区**。原文件 shebang + docstring 不能跟着 import 块进子模块，
   否则每个新文件两个 docstring、`from __future__` 不在首语句，直接 `SyntaxError`。

**判据口径改了两条、新增一条**（第 5 节）：

- R7 / R8 从「只扫 >3000 行」改成「按台账队列全量」——否则台账要拆的 2678 / 2031 / 2276 行文件
  判据看不见，等于没闸门。
- **R9 新增**：拆前打桩清点，两类风险（跨模块副本 + 模块全局）。首跑 5/8 红。

**顺序被 R9 推翻一次**：台账原按文本断言排，`provider_gen` 第 2；R9 显示它有 13 处风险，
而 `codev`（41 条文本断言）是 0 处。**先拆零打桩的**，文本断言只是机械替换。
这条判断已写回台账第二节。

**第一次全量回归爆了两条真红，已修**：`selftest_p90_batch`、`selftest_p91_batch` 都倒在
`FileNotFoundError: …/run/codev_report.json`。不是断言不对，是 C6 压根没写出报告：
两个测试都写 `lc._probe_dur = lambda …`（打门面副本），而 C6 在 `steps.py` 里调的真身在
`render.py`，探不到时长 → 判成半成品 → 删掉 mp4、不写报告。修法两头都动：

1. `steps.py` 把 `from .render import _probe_dur` 的裸名调用改成 `_render._probe_dur(mp4)`，
   以后桩打到 `render` 上就真生效（也顺手把「子模块之间裸名 import」这个坑收掉）。
2. 两个测试把桩改到 `from lanes.codev import render as _cv_render; _cv_render._probe_dur = …`，
   并各写一行注释说明为什么不能打门面。

修后单跑 `p90` 84 过 / 0 败、`p91` 101 过 / 0 败。**这就是 R10 的由来**——它是在修的时候
才想明白「R9 的拆前清单算不出拆后新出现的门面副本」，当场补的。

---

## 10. P186：第三刀按职责切，暴露「同名多副本」

P186 拆 `webapp/board.py`（2031 行）成子包 `webapp/board/`——七块按**职责**切，不是按连续块：

| 模块 | 行数 | 职责 |
|---|---|---|
| `core.py` | 255 | 常量口径（机位/景别/禁令/视频族）+ recipe 索引 + roll-call 参数 |
| `plan.py` | 234 | 秒数分配、beat 分发、recipe 归一、镜头分段 |
| `shots.py` | 323 | 清洗、`_fix_cut`、H3 中文提示词、blocking 合并 |
| `episodes.py` | 410 | 分集装配、剧创提示词、剧本 beat 解析 |
| `checks.py` | 301 | board 校验、硬检查、交付锁、风格锁、变更集 |
| `report.py` | 258 | `board.html` 渲染与 ⑧ 运行报告 |
| `generate.py` | 544 | ⑦ Agnes 分镜、⑨ 关键帧 |
| `__init__.py` | 145 | 门面：显式 re-export 55 个符号 |

**新增一条识别规矩：一个名字在拆后可能有多份副本，打桩要打"所有裸名调用它的模块"。**
`_ep_cut_count` 定义在 `core`，却被 `episodes` 与 `generate` 各 import 一份；只打一处，
另一条路径照样用真身 → 测试红得莫名其妙。这是 R9 的「跨模块副本」在**子包内部**的第二次出现，
判据 R9 目前仍只看「测试 → 目标模块」一层，看不出子包内部的这一层，只能靠拆前用 AST 算一遍
（见台账第九节 9.3）。

**`__file__` 出现第四种形态**：`Path(__file__).parent.resolve()`，切分器里补 `FIX4`。
四条的匹配顺序是 FIX4 → FIX1 → FIX2 → FIX3（先具体后宽泛），`FIX3` 的负向前瞻
`(?!\s*\.resolve)` 保证它不会把 `.parent.resolve()` 也吃掉。

**判据不能因为拆分而变松**：`selftest_safe_delete_guard` 扫运行期模块裸 `.unlink()` 时写的是
`if not p.exists(): continue`——`board.py` 拆成包之后这条检查会静默跳过。已改成逐个子模块扫。
同类隐患（`creative.py`、`lanes/codev/`、`lanes/talk/` 都不在那张列表里）记在台账 9.5，本批没动。

---

## 11. P187：给被打桩的外部名字单开一层 `deps`，并补上 R11

这一批拆的是 `board_video.py`（1909 行 / 41 个顶层符号）。切法与 P186 的 board 一致
（按职责切、不按连续块切、组级 DAG 单向），但**多了一步前置动作**：

### 11.1 先收敛，再拆

`board_video` 的 29 处打桩全部打在**从别的模块 import 进来的名字**上（`time`、`_beat_job`、
`_check_cancelled`、`run_checked`、`_find_ffmpeg`、`_find_ffprobe`）。原来是
`board_video.time = 假时钟` 这种整体替换模块级全局，一次换完全场生效；一旦拆成 7 个模块，
同一个名字会在 4 个子模块各有一份副本，打门面等于没打。

所以这批先建 `board_video/deps.py`：**这六个名字只在这里 import 一次**，其余子模块一律
`from . import deps as _deps` 后用 `_deps.time` / `_deps._beat_job`。测试的打桩入口随之变成
`board_video.deps.time = 假时钟`，一处改、全场生效。

**这条写成规矩**：

> 被打桩的外部名字，只允许在包的 `deps.py` 里 import 一次。新增依赖加到 `deps.py`，
> 不要在子模块里另起一份——这一层的全部价值就是「只有一份」。

代价是多一层属性访问与一个 41 行的文件；换来的是打桩面**不随子模块数量扩散**。

### 11.2 新文件落位：`deps.py` 放包内，不放顶层

它属于这个包的实现细节（只有 `board_video/*` 用它），所以放 `webapp/board_video/deps.py`。
不要做成 `webapp/board_video_deps.py` —— 那会让顶层族数 +1 撞 R1 上限，也会被别的包误用。

### 11.3 R11：包内多副本复核

R10 抓「打在门面」，抓不到「打在某个子模块但别处还有副本」。P186 的 `_ep_cut_count`
就是后者（打 core，episodes 与 generate 各持一份），当时靠人肉发现。
R11 把这件事做成判据：

- 对每个已拆的包（`board` / `board_video` / `lanes.codev` / `lanes.talk`），算「**本包自己定义**的
  符号里，有哪些被 ≥2 个子模块裸名 LOAD」；
- 若测试对这些名字做了**直接赋值打桩**（`别名为某子模块.名字 = …`）且打到的子模块数少于
  有副本的子模块数 → **判红**；
- 间接写法（`setattr(m, name, v)` 走一张表，如 board 的 `_STUB_MODS`）不算漏 —— 那是已经
  收敛过的形态，比正则能看见的东西更严格。

首版 R11 把标准库名字（`Path` / `Exception` / `ValueError`）也算进多副本，`board` 包一次报 131 个，
其中 120 个是这类必然多份、也没人打桩的名字，判据被淹。现在只看本包自己定义的符号。

### 11.4 判据补齐后自己浮出来的 13 处裸删除

`safe_delete_guard` 的 `runtime_modules` 在 P183/P184/P185 三批拆分时都没跟着登记，
`creative` 的四块平铺碎片、`lanes/codev/`、`lanes/talk/` 从拆分那天起就没被扫过。
本批补上后**一次抓出 13 处运行期裸 `.unlink()`**（codev/prev 7、render 1、steps 1、
talk/finalcache 2、finalize 1、motion 1），外加本批拆出来的 `board_video/generate.py` 1 处。

统一改成 `app_state.safe_unlink()`：它 catch 的不止 `OSError`，还有 `SystemExit`——
WorkBuddy 的 sitecustomize 在删除计数撞阈值时用 `raise SystemExit(1)` 表达「需要确认」，
而 SystemExit 不是 Exception 的子类，`except Exception` 挡不住，穿透过去就是线程静默死亡
（与 `runlock._safe_unlink` 同因，那个只 catch OSError，本批没有合并两处，理由见报告第十节）。

**规矩**：运行期删除一律走 `app_state.safe_unlink()`；启动期/一次性的删除不受此限，
但一旦被 `safe_delete_guard` 扫到就是红。

## 12. P188：`scripts/` 下的胖子怎么拆，以及「可变全局」这一类的收敛

### 12.1 位置不同，规矩不变

`scripts/provider_gen.py`（2678 行）不在 `webapp/` 下，但它拆的是同一个东西：
**一个被 13 个测试、3 个技能脚本、1 个 webapp 模块 import 的单文件**。所以六层职责表照用，
只是「包放哪」这一条要换：

- 子包放 `scripts/provider_gen/`（原地起包），**不平铺到 `scripts/` 下**
  —— `scripts/` 已经平铺了 40+ 个文件，再摊 12 个碎片会把「`scripts/` 是一次性脚本区」
  这个直觉彻底打散；而且 `keypool_ledger` / `model_manifest` / `video_caps` 都在同目录，
  平铺后 `import video_caps` 这类写法会和包内同名模块打架。
- 门面必须把 `scripts/` 补进 `sys.path`（包内要 import 同目录的三个兄弟模块），
  这是 P187 `deps.py` 里那条「独立 import 本包时补 sys.path」的同款做法。

### 12.2 三类名字，三条收敛路径

P187 只处理了一类（**外部来源**的名字，靠 `deps.py` 收一份）。本批实测发现有三类，
各有各的收敛位置，混用会互相打架：

| 类别 | 例子 | 收敛到哪 | 子模块怎么写 | 测试怎么打 |
|---|---|---|---|---|
| 可变全局 | `_DEADLINE` / `_ASYNC_CFG` / `_ASYNC_ASSET` / `_P10_BASES` | `state.py` | `_st._DEADLINE` | `pg.state._DEADLINE = …` |
| 可替换 stdlib | `time` | `state.py`（全包唯一的 `import time`） | `_st.time.sleep(…)` | `pg.state.time = 假时钟` |
| 本包定义、跨模块共享且会被打桩的函数/常量 | `_http` / `_download` / `_budget_sleep` / `MAX_AGNES_*` | 各自的归属层（`httpc` / `httpc` / `errors` / `state`） | `_httpm._http(…)` / `_errm._budget_sleep(…)` / `_st.MAX_AGNES_*` | `pg.httpc._http = …` |

判据 R11（包内多副本复核）对这三类一视同仁：**只要某个名字在 ≥2 个子模块各有一份裸名绑定，
且测试只打了其中一处，就判红**。P188 之后 `scripts/provider_gen` 是第一个 0 副本的子包。

### 12.3 门面不导出这七个别名

`__init__.py` 只导出 94 个符号里的「函数 / 类 / 常量」，**七个可打桩面一律不导出**：
`_DEADLINE` / `_ASYNC_CFG` / `_ASYNC_ASSET` / `_P10_BASES` / `time` / `_http` /
两个 `MAX_AGNES_*`。

理由不是洁癖：`from .state import _DEADLINE` 拿到的是**值拷贝**。门面一旦导出，
`pg._DEADLINE = 900` 改的是门面命名空间里那个名字，子模块读的还是自己那份 → 桩静默失效，
而且**读**也会读到旧值（`check(pg._DEADLINE is None)` 会假绿）。这比「多副本」更难查，
因为看起来一切正常。判据 R10 抓「打在门面」，R11 抓「只打一份」，两条合起来才封住这个形态。

### 12.4 落位检查清单（拆 `scripts/` 下的文件时逐条过）

1. 备份移出仓库：`archive/<日期>_p<NNN>/xxx.py.before_split`（`.gitignore` 已忽略 `archive/`）。
2. 子包目录名与原子文件名一致（`provider_gen.py` → `provider_gen/`），`import provider_gen` 一行不用改。
3. `__main__.py`：原文件结尾的 `if __name__ == "__main__"` 拆完必须给它一个落点，
   并把「`python scripts/xxx.py`」的旧用法在文档与测试里统一换成「`python -m xxx`」。
4. `tests/_src.py` 的 `FRAGMENTS` 登记碎片清单（顺序 = 原文件首次出现行号）。
5. 子进程调用点：`[sys.executable, str(SCRIPTS/"xxx.py"), …]` → `[sys.executable, "-m", "xxx", …]`，
   并给子进程注入 `PYTHONPATH=<scripts>`（包要能被找到）。
6. 跑一遍静态未定义名体检（本批脚本在 `.tmp/p188_undefined.py`，可复用）。
7. `python scripts/check_layout.py`：R11 范围要把新包加进去，否则它是判据盲区。

## 13. P189：切的是「类」，不是「一堆函数」

前六刀的对象都是平级函数集合，门面 `from X import *` 就能拼回去。`webapp/handlers_jobs.py` 不是：3346 行里 **2801 行是一个 `Jobs_Mixin` 类、42 个 handler 方法**，方法要访问 `self`、要落在同一个类上，`server.py` 也是按 `from handlers_jobs import Jobs_Mixin` 取类的。

### 13.1 判据：先问「主体是不是一个类」

拆之前先看三件事，任一为真就不能按「函数级依赖图」切：

1. 主体是不是**一个类**（或几个类）的方法，而不是一堆模块级函数；
2. 这些方法是否互相调用（`self._h_xxx(...)`）—— 是则必须同类；
3. 外部是否按**类名**取（`from X import Xxx_Mixin`）—— 是则类名与 MRO 是契约。

`handlers_jobs` 三条全中，于是切法变成：**按 handler 职责把方法分到多个 mixin，门面用多重继承组合成同名类**。

### 13.2 落位：辅助模块在前、mixin 在后、门面垫底

| 层 | 放什么 | 本批实例 |
|---|---|---|
| 工具模块（无 `self`） | 纯函数、常量、缓存表 | `queue` `cache` `facts` `glossary` |
| 收敛层 | 外部活对象 / 本文件自产的可打桩名 | `deps`（5 个）、`facts`（2 个） |
| mixin | 一组 handler，只依赖 `self` 与工具模块 | `delete` `get` `char` `video` `run` `render` `doc` |
| 门面 | `class Xxx_Mixin(七个父类)` + 导出工具符号 | `__init__.py`（38 行） |

**别把工具函数也塞进 mixin 当静态方法**：它们被 `self` 之外的路径调用（其它模块 `import handlers_jobs` 后直接调 `_warm_list_views`），塞进类里会逼着调用方先有实例。

### 13.3 切类多做的一步：查方法名两两不同

MRO 是线性的，同名方法只会生效第一个 —— 两个 mixin 各有一个 `_h_get_job` 时，第二个**静默失效**，没有任何报错。切完必须算一遍「42 个方法名去重后还是 42」，这条已进 R12 同批的契约三查。

### 13.4 别名与原文撞名（P189 的教训）

给收敛层起别名时，别名不能是原文的常用局部变量名。本批 `_d` / `_f` 在原文里本来就是局部变量（`_d = _spans.get(...)`），改成模块级别名后该函数直接 `UnboundLocalError`。现在统一用 `_deps` / `_facts`。

**规程**：起别名前 `Select-String` 一遍正文，确认这两个名字在原文里 0 次出现；再用 `undef_scan.Scope` 的绑定集确认没有函数在同名 shadow。

### 13.5 判据 R12：子包内裸名未定义

分包最典型的静默故障是「某个符号只在特定分支用到，import 头漏了」—— 运行到那条分支才 `NameError`，,而那条分支往往是异常处理，平时不跑。

R12 的做法：AST 走每个 `.py`，维护带 `parent` 链的 `Scope`，任何 `Name` 节点读一个不在「自己 + 祖先链 + 内建」里的名字就报。三个必须补的洞：

- 模块级 `try` 块里漏 import（P188 的真 bug 形态）→ 模块作用域也要当成一个作用于检查；
- 内层函数读外层函数局部 → 是合法闭包捕获，要并进 `readable()`，否则一堆误报；
- 只看模块级表达式 → 函数体根本不查，等于没查。

扫描器在 `scripts/undef_scan.py`，自带 7 个正反自检用例（`--selftest`），R12 只是调用它。**判据本身也要被反例逼一遍**：本批三个洞全是自造反例逼出来的，读代码想不出来。

### 13.6 源码文本契约的第二次解耦

P182 的 `tests/_src.py` 解决「文件被拆了、读不到了」（`FRAGMENTS` 登记 + `src_of`）。P189 撞上第二种：**文件读到了，但名字被改了** —— 切分器把 `jobs` 换成 `_deps.jobs`，于是断言里写死的 `for j in jobs.values()` 对不上。

`src_norm()` 的做法是读源码后把 `\b(?:_deps|_facts)\.` 前缀剥掉再返回。**不要把测试改成 `_deps.` 开头** —— 那会把断言锁死在别名这个实现细节上，下次换别名又要改一遍，与「文本契约只锁行为」的初衷相反。

### 13.7 本批之后的队列

R7 待拆 **4 → 3**：`jobs.js` 1868 行（0 打桩、8 处文本断言，最容易）、`handlers_lanes.py` 10053 行（R9 仍有 6 处打桩风险，要先收敛）、`lanes.js` 13803 行（99 处文本断言，排最后）。R9 待拆风险 **2/4 → 1/3**。R12 新增，82 个子模块全干净。

---

## 14. P190：全局脚本按职责切（`static/jobs.js` 1868 行 → 6 个文件）

### 14.1 判据：先问「它有没有 import」

前面十二节讲的都是 python 侧的落位。前端全局脚本多一条前置判断：

- **有 IIFE 包裹 / 走到 `window.X` 命名空间下**（如 `lanes.js` 的 `window.Lanes`）→ 按命名空间成员切，
  每个新文件自己挂载，互不依赖顺序。
- **没有 IIFE、`function` 顶格声明**（本批的 `jobs.js`）→ 顶层符号全在同一个全局作用域里，
  拆开后唯一的契约就是 `<script>` 的加载顺序。这种切法要求两个条件同时成立：
  (a) 原来就是单份符号，不存在需要收敛的副本；(b) 切点落在函数之间，不切函数体。

### 14.2 落位：文件名带职责后缀，前缀保持原文件名

`jobs.js`（提交与投产清单）/ `jobs-progress.js`（轮询与进度）/ `jobs-list-detail.js`（列表与详情）/
`jobs-actions-modal.js`（动作与模态）/ `jobs-log.js`（日志弹窗）/ `jobs-params-misc.js`（参数与杂项）。

前缀一律 `jobs-`，好处是 `static/` 目录按名字排序时六个文件仍然挨在一起，
读目录的人一眼看出它们是同一条业务线的六段，而不是六个独立脚本。
后缀取**这一段的动词/名词职责**，不取序号（`jobs-1.js` 那种命名半年后没人知道谁是谁）。

### 14.3 每个新文件头部固定四句

来源与批次、依赖 `core.js` 必须先加载、顶层函数保持全局（HTML 内联 `onclick` 会直接调）、
禁止重跑切分器。第四条是 P189 的教训固化成规矩：`scripts/_split_handler_mixin.py` 被丢过一次，
`selftest_safe_delete_guard` 抓到了头部那句警告才没让它重新跑一遍覆盖新代码。

### 14.4 加载顺序是唯一契约，也要落成常量

`index.html` 里六行 `<script>` 的顺序 = `tests/_src.py` 里 `JOBS_PARTS` 元组的顺序 = 原文件的行号顺序。
三处同源，改一处必须改三处；把它们写成常量而不是四份字面，是为了下一刀只改一个地方。

### 14.5 JS 侧的「同态」检查用 `node --check`，没有更细的判据

python 有 R12（裸名未定义）查「拆完还有没有引用不到的名字」。JS 全局脚本没有对应工具能便宜做到
（要真解析作用域得引 eslint）。本批的替代是 `node --check` 逐文件语法 + 真机四步（列表 / 详情 / 日志 / 浮层）。
**登记为未证实项**：同名函数后加载覆盖前加载这类静默故障，本批没有判据。

---

## 15. P191：「辅助函数 + 一个薄 mixin」混装的大文件怎么落位（`handlers_lanes.py` 10053 行 → 21 文件）

### 15.1 判据：先看主体是「一个类」还是「一堆函数 + 薄类」

前面三刀的对象各不相同，落位规矩也不同：

| 原文件形态 | 判据 | 落位 | 先例 |
|---|---|---|---|
| 纯函数集合 | 顶层全是 `def` | 辅助模块按职责切，门面 re-export | `board.py` |
| **一个厚类** | 顶层只有一个 `class`，方法占绝大多数 | `deps` 收敛层 + 辅助模块 + mixin 分片，门面组装 | `handlers_jobs.py` |
| **一堆函数 + 一个薄类** | 函数几百行、类只有几百行且方法不读外部名 | 先按职责切函数，再把薄类的 `def` 按同样的区间切成 mixin，门面把六个 mixin 拼回一个类 | 本批 |

`handlers_lanes.py` 属于第三类：157 个顶层 `def` 是主体，`class Lanes_Mixin` 只有 62 个薄方法
（转发到上面那些函数），所以**不需要像 P189 那样为类方法单独设计 `facts` 层**，
只需一个 `deps.py` 收 8 个被打桩的外部名字。

### 15.2 落位：一个子包三层，顺序照抄原文件行号

`webapp/handlers_lanes/` 里 21 个文件的顺序 = 原文件首次出现行号顺序：

1. **13 个辅助模块**（`detail` / `rerun` / `sumcache` / `timebook` / `costbook` / `roweigh` /
   `weighthist` / `warmup` / `summaries` / `views` / `voices` / `cutcheck` / `timeline`）——
   每个模块头注释写明「原 Lx–Ly / 职责一句话 / 依赖哪个模块 / 禁止重跑切分器」。
2. **6 个 mixin**（`mixins_lanes` / `mixins_codev` / `mixins_rerun` / `mixins_codev2` / `mixins_talk` / `mixins_voice`）——
   与辅助模块**同一批区间**切下来，只是区间里恰好是类方法，所以单独成文件、保持原顺序。
3. **`deps.py`**（8 个可打桩面）+ **`__init__.py`**（门面 + `class Lanes_Mixin(六个 mixin)`）。

规矩：**辅助模块在前、mixin 在后、`deps` 与门面垫底**。这个顺序同时是 `tests/_src.py` 的
`FRAGMENTS["handlers_lanes.py"]` 顺序 —— 三处（目录、`FRAGMENTS`、原文件行号）同源，改一处要改三处。

### 15.3 搬运层只做一件事：把裸 server 名换成 `_deps.`，别的字符都不许动

「逐字等价」这句话要能验。本批的验法是：拿 archive 里的切前快照，对同一区间跑**同一套改写**，
再与新文件比 `endswith` —— 19/19 通过、只有 `_deps.` 前缀 159 处差异。

要守住的两条：
- **替换必须跳过 import 语句行**（用 `tokenize` 拿 `NAME`/`OP` token 而不是正则扫全文），
  否则 `from server import jobs as _J` 会被改成 `from server import _deps.jobs as _J`，直接 SyntaxError。
- **跨组共享的模块级变量用 `from .<home> import name` 引同一对象，不搬定义**。
  只有在该变量**同时**被多个组使用、且其中一处会 rebind 时才需要小心（本文件两处 `global` 都在同一组内，所以安全）。

### 15.3.1 铁律：`__file__` 的深度变了，路径解析必须同批改

**拆进子包 = 所有 `Path(__file__)` 的相对层级 +1**。这不是风格问题，是必然失效：

| 原位置 `webapp/handlers_lanes.py` | 拆后 `webapp/handlers_lanes/x.py` |
|---|---|
| `Path(__file__).resolve().parent` = `webapp/` | = `webapp/handlers_lanes/` |
| `Path(__file__).resolve().parent.parent` = 仓库根 | = `webapp/` |

所以拆完必须：
1. 全包 grep `__file__`，把 `parent.parent` 改成 `parents[2]`、单级 `parent` 改成 `parents[1]`；
2. 每个命中的行都要确认**目标目录真实存在**（`logs/` / `output/` / `.cache/` / `static/` 在仓库根还是 `webapp/` 下）；
3. 这类错误**不会**在 import 时报，只会表现为「账读不到 / 文件不存在」，所以拆完必须立刻跑带真实数据路径的测试。
   本批还用它揪出 P189 的 `handlers_jobs/glossary.py` 一处同类漏改。


### 15.4 门面不导出可打桩面（P189 纪律，继续沿用）

`jobs` / `jobs_lock` / `PROJECT_ROOT` / `load_config` / `_json_safe` / `publish` / `_jr` / `_detaicache` /
`_cold_cache_path` / `_cold_worker` / `_voices_cache_file` / `_voices_live` / `_cut_timeline`
**一律不挂在 `handlers_lanes` 门面上**。测试要打桩写 `hl.deps.xxx` 或 `hl.<子模块>.xxx`。

### 15.5 测试侧规程：批量改完必须做「四轮补刀」和「改动面归因」

这是本批最贵的一课。换完 82 处路径之后，测试依然连炸四轮，每一轮都长在同一个盲区上：

| 轮 | 症状 | 根因 |
|---|---|---|
| 1 | `NameError: src_path` | 换了调用点、没补 import |
| 2 | 插入无效 / SyntaxError | 名字被追加到**行尾注释之后**，等于写进注释里 |
| 3 | `AttributeError: ... has no attribute '_cold_cache_path'` | 只改**赋值**打桩，没改同文件的**读取**（取回真身处） |
| 4 | 属性不存在（如在 `cutcheck` 里找 `_cut_timeline`） | 按行号区间**猜**归属，猜错组 |

固化成规程：

1. **改打桩时，「写」和「读」一起改** —— 打桩面收敛后，测试侧有两个动作：
   桩打到哪（赋值）+ 事毕取回真身（读取）。只做前者，`finally` 恢复那一步必炸。
2. **补 import 要看行尾有没有注释**，有注释就插到 `#` 之前，别重排成 `from x import a, b# comment, c`。
3. **映射表里的「名字 → 归属模块」必须 grep 确认真身行号落在哪个区间**，不靠印象。
4. **批量改完先做改动面归因**：`git status --porcelain` 筛出「既不出现新 helper 调用、也不出现被拆文件名」的文件，
   `git checkout --` 还原 —— 本批有 43 个无关测试被误伤，靠这一步才没把噪声带进提交。

### 15.6 本批之后的队列

R7 待拆 **2 → 1**，只剩 `static/lanes.js`（13803 行 / 99 处文本断言 / 0 打桩）；R9 待拆风险 **1/2 → 0/1**；
R12 覆盖子模块 **82 → 102**；判据红项 **2 → 1**。`lanes.js` 的切法（全局平铺 vs `window.Lanes` 命名空间）
尚未拍板，拍板前不动刀。

---

## 16. P192：IIFE 包着 506 个声明的超大脚本，平铺切成 12 片（`static/lanes.js` 13803 行 → 12 文件）

### 16.1 判据：先问「外壳是谁的」

第 14 节写了「没有 IIFE 的 `jobs.js` 怎么切」。本批这个恰好相反：`lanes.js` **就是一个 IIFE**，
L10 `(function () {` 到 L13801 `})();`，里面 506 个顶层声明、177 个注释分节、全部 2 空格缩进。

外壳是 IIFE 时，直觉答案是按命名空间成员切（`window.Lanes.foo`），但那要求把 13803 行里每一处内部互调都改掉，
而 `lanes.html` 里 `onclick="switchLane(...)"` 这类内联调用还得额外挂桥。**本批用户拍板不走这条**，
原话：「继续全局平铺（靠 `<script>` 顺序）」。

于是切法定成：**拆掉外壳、按声明边界切成 12 段连续区间、每片顶格平铺**。函数一行不改，
运行时序列与原 IIFE 内部完全一致，唯一的新契约是 `<script>` 顺序。

### 16.2 平铺方案的三个前提，缺一个就得出事

| 前提 | 本批实测 | 怎么验 |
|---|---|---|
| 同一个全局作用域里没有第二份同名定义 | 506 个声明，跨片重名 **0** | J3 |
| `<script>` 顺序 = 原行号顺序（三处同源） | `lanes.html` 12 行 = `FRAGMENTS` 12 条 = 原行号 | J4 |
| 切点只落在声明之间，段内不动 | 12 片拼回 13788 行，与快照**逐字相等** | J5 |

前提一还要多看一眼：`static/core.js` 与 lanes 撞了 `API` / `esc` 两个顶层名字，但 `lanes.html` 不加载 `core.js`
（只有 `index.html` 加载），两个页面不同时出现，所以不构成冲突。**这条判断不能凭「名字不同」猜，要看 HTML 的加载清单。**

### 16.3 命名与片头：`lanes_NN_职责.js`

与第 14 节 `jobs-*.js` 的纯职责后缀不同，本批带两位序号 `01`–`12`：因为片与片之间有**严格先后**，
序号本身就是「顺序契约」的可见化，人读目录排序就是加载顺序。职责后缀仍取动词/名词（`boot` / `submit_sfx` /
`cost` / `ledger` / `voice_batch` / `list_bits` / `listtime` / `jobs_list` / `detail` / `codev_detail` /
`recall_probe` / `init`）。

每片片头固定四句：来源与批次、依赖 `<script>` 顺序、顶层函数保持全局、**禁止重跑切分器**
（第四句是 P189 的教训：切分器丢过一次，靠文件头警告才没二次覆盖新代码）。
另外每片都补了 `'use strict';`（J7 判），原 IIFE 只有一层严格模式，平铺后要逐片补。

### 16.4 判据 `scripts/check_js_parts.py`：J1–J7

平铺没有 python 侧 R12 那种「裸名未定义」兜底，所以把能机械判的全做成判据：片数/最大片（J1）、
逐片 `node --check`（J2）、跨片重名（J3）、HTML 顺序（J4）、拼回逐字等价（J5）、
无 IIFE 回退包裹（J6）、逐片严格模式（J7）。全绿，红项 0/7。

**J5 与 J6 自己先红过一次**，写在这里当口径：J5 首版把片头注释 + `'use strict'` + 分隔空行当正文一起剥，
吃掉了片 01 的首行空行，差 1 行；J6 首版正则把片内合法的局部 `(function(){})()` 误判成整片包裹。
结论：**判据自己也要有「它红了是不是误报」这一步**，否则会为了迁就判据去改正确的代码。

### 16.5 测试侧：缩进从 2 变 0，两个坑同一个根因

99 处直读换成 `src_of("static/lanes.js")` 只是机械活。真正的坑在 `tests/lanes/_js.py`：

- `func_of(src, name, indent=2)` 把缩进写死成 2 —— 原 IIFE 内函数收尾是 `\n  }`，平铺后是 `\n}`，一个函数都抽不出来。
  改默认 `indent=None` → 走 `module_indent(src)`。
- 改完还报同样错，因为 `module_indent` 下游的 `_DEF_ANY` 正则写的是 `^( +)`（只认 1 个空格以上），
  平铺文件的模块级是 **0 缩进**，于是它取到函数体内的第一层、仍算 2。改成 `^( *)`。

**教训：一处判据修了还在报同样的错，说明病在它下游，别在那儿反复加打印。**

### 16.6 本批之后的现状

| 规则 | P191 收尾 | P192 收尾 |
|---|---|---|
| R5 超 3000 行 | 2 个 | **1 个**（`webapp/server.py` 4300） |
| R6 最大单文件 | ✗ `lanes.js` 13803 | ✓ **`server.py` 4300**（上限 8000） |
| R7 待拆队列 | 1 个 | **0** |
| R8 / R9 队列成本 | 99 / 0-1 | **0 / 0** |
| 红项 / 规则总数 | 1 / 13 | **0 / 13**（另有 JS 侧 J1–J7 全绿） |

新出现的最大文件是 `webapp/server.py` 4300 行。它没进过台账队列（R7 只判登记过的待拆文件），
但 R6 现在指着它 —— 下批要不要拆、按什么成本拆，得先做一次 R8/R9 清点。它的形态是
「路由装饰器 + handler 混装」，装饰器与函数不可分离，切法只能是「按路由族分块 + 一个注册表回收」，
与前九刀都不同。

## 17. P193：三种新文件该放哪（状态探测接口 / 判据基线 / 状态机测试）

这一批不拆文件，但新造了三类东西，落位值得写下来，免得下次各放一处。

### 17.1 单格状态探测接口

`GET /api/lanes/warmup` 这种东西的落位是死的：

| 部分 | 放哪 | 规矩 |
|---|---|---|
| handler 本体 | `webapp/handlers_lanes/mixins_lanes.py` 里 `Lanes_Mixin` 的一个方法 | 紧跟它"同族"的那个列表接口之后，比如 `_h_get_lanes_warmup` 就在 `_h_get_lanes` 下一格 |
| 路由登记 | `webapp/server.py` 的 `_GET_ROUTES` 表 | 与主接口相邻一行，注释写清"给谁用、为什么单开一条" |
| 前端消费 | 对应那一片 `static/lanes_*.js`（本批是 `lanes_12_init.js`） | 不要塞进 `core.js`，那是全站共用层 |

三条硬要求，本批都写进了测试：

1. **不读盘**：handler 里不许出现 `open(` / `read_text(` / `glob(`。单格接口存在的意义就是"便宜到可以 1.5 秒问一次"。
2. **不夹列表**：只回那一格状态，别顺手把 `items` 带上（本批实测响应 64 字节）。
3. **进 `_QUIET_EXEMPT`**：见 17.2。

### 17.2 「自动探测」与「人操作」必须分开记账

`server.py` 的 `_note_page_hit(path)` 记的是"刚有人在用页面"，P168 的预热门（安静满 3 秒才动手）
靠它。**自动轮询类请求不能记**：本批那条 1.5 秒探测就把门顶死了，预热被推到 90 秒上限。

所以规矩是：新增任何**前端自动发起、无人操作**的接口，同时把路径登记进 `_QUIET_EXEMPT`；
人工点出来的（列表、明细、提交、删除）一律不豁免。判断标准只有一句：
**没有这条请求，用户会觉得自己操作没反应吗？** 不会 → 豁免。

### 17.3 判据的"基线文件"要入库，快照不入库

`scripts/lanes_parts_baseline.json`（4 行 JSON：`lines` / `sha256` / `at` / `about`）是 J5 的比对基准。

- **入库**：换机器、换 CI 才有得比，否则判据退化成 `skip`；
- **和它配套的"物证"（`archive/*/lanes.js.before_split` 那 792 KB）不入库**：只在本机留，
  它是"当初切分是纯搬运"的一次性证据，不是每次都要读的东西；
- **刷新基线必须是一个显式动作**（`--refresh`），且输出要打印新旧指纹，让人看一眼再确认。

### 17.4 状态类测试放 `tests/lanes/`，名字照旧 `selftest_p<批>_<主题>.py`

本批是 `selftest_p193_warmup_poll.py`。这类测试和"拆文件"类测试的区别：它要断言的是**状态机**
（谁该追、谁该停、追多久），不是某个字符串存不存在 —— 详见 `../tests/README.md` 坑二十三。

## 18. P194：版本戳放服务端、通用轮询放哪一片、开关怎么放

### 18.1 页面级「资源指纹」属于 handler 层，不属于 HTML

`static/` 下资源的 `?v=` 现在由 handler 算（`handlers_lanes/detail.py` 的 `stamp_static_urls()` /
`lanes_page_text()`），HTML 里不再手写版本号。

规矩：**凡是"随文件内容/时间变化的值"，一律在服务端算完再吐给浏览器**，不要在 HTML 或前端里手写。
手写的东西漏改一次，就是一次"改了看不到"的排障。
`skin.js` 上原本那个手工 `?v=163` 是本批清掉的最后一个 —— 它存在了很久，谁都以为别人会改。

### 18.2 通用轮询放「最下层的那一片」，不放 `core.js`

`pollUntil()` 落在 `webapp/static/lanes_12_init.js`，理由有两条：

1. `core.js` 是全站共用层（老的 `/` 管线也加载它），把一个当前只有 lanes 用的函数放上去，
   等于让老管线替 lanes 背这份维护成本；
2. `lanes_12_init.js` 是片序**最后**的一片，启动收尾逻辑都在这，`pollUntil` 放在 warm 段之前，
   读代码时先看到工具函数、再看到谁用它。

**什么时候上提到 `core.js`**：出现第二个调用方（比如老管线的列表也要追终态）时再提，
提的时候把两边的 `ms` / `maxMs` 默认值对齐再写测试。

### 18.3 新增「自动探测路径」只改常量，不改函数

`server.py` 现在三个名字各管一件事：`_AUTO_PROBE`（精确匹配的自动探测）、
`_AUTO_PROBE_PREFIX`（前缀匹配，给以后按 run 分的轮询留口）、`_QUIET_EXEMPT`（旧名，等于 `_AUTO_PROBE`，保留是因为
P193 的测试与注释还在读它）。判定在 `_is_auto_probe(path)`。

**加一条新的自动探测只有三步**：① 路径写进 `_AUTO_PROBE`（或前缀进 `_AUTO_PROBE_PREFIX`）；
② 单测里补一条"这条请求不记账"；③ 别顺手把它加进人工操作那条分支。
不要再去改 `_note_page_hit()` 的函数体 —— P193 就是这么干的，加一条要动函数。

### 18.4 故障注入开关放 `boot.py`，靠环境变量开、默认关

`LANES_WARM_FAULT` 读在 `start_warmup` 内 `_run()` 的 `delay` 之后，命中就 `raise`。
三条规矩：

1. **默认不设 = 零影响**：不许靠它改变正常路径的时序或返回值；
2. **文案要自曝身份**：抛的异常里写明"故障注入：`LANES_WARM_FAULT` 已开（只为验证页面 fail 分支）"，
   免得日后有人看到日志以为真有 bug；
3. **验完立刻恢复**：本批是"带 fault 起一次 → 看到 fail 文案 → 停掉 → 不带 fault 重起"，
   不把注入状态留在正在用的实例上。

这类开关的定位是**测试缝（test seam）**，不是配置项：它不进 `config.json`、不进界面、不给用户开。


