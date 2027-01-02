# P190：`webapp/static/jobs.js` 1868 行切成 6 个全局脚本

**结论前置**：`webapp/static/jobs.js`（1868 行）已按职责切成 6 个文件（合计 1912 行），
切点全部落在原有分节注释之间的函数空隙，未动一行代码内容；`index.html` 一处 `<script>` 改成六行、
`core.js` 两处注释改指新文件、`tests/_src.py` 登记 `static/jobs.js` 六碎片并新增 `JOBS_PARTS` 常量、
16 个测试文件 19 处读法改造完、4 处 `node --check` 从单文件改成清单逐个。
判据复跑：**R7 待拆队列 3 → 2**（只剩 `handlers_lanes.py` 10053 / `lanes.js` 13803），
**R8 队列成本 99/82/8 → 99/82**（`jobs.js` 出队，残留 0 处），R6/R9/R12 与 P189 收尾同值，
红项仍是 2 个 / 13 条规则。受影响 13 个测试单跑全绿；全量回归见第三节。

## 一、为什么这一批是这个文件

台账第二版把 `jobs.js` 写成「随 `lanes.js` 一起拆（共享命名空间）」。P189 收尾重算三个数：

| 文件 | 行数 | R8 文本断言 | R9 打桩风险 |
|---|---|---|---|
| `webapp/static/jobs.js` | 1868 | 8 | 0 / 0 |
| `webapp/handlers_lanes.py` | 10053 | 82 | 6 / 16 |
| `webapp/static/lanes.js` | 13803 | 99 | 0 / 0 |

它是队列里唯一「零打桩、体量最轻」的一个。先拆它不是为了交差，是为了在动最贵的两个之前
**再验证一次「前端全局脚本也能被切」成不成立** —— 前七刀全是 python，切错了 python 会 `ImportError`，
JS 切错了什么都不会报。这个验证不先做，`lanes.js` 那一刀就没有参照。

## 二、做了什么

### 2.1 切分

`.tmp/p190_split.py` 机械切：`SRC` 指向 `archive/2027-01-02_p190/jobs.js.before_split`（幂等，
原文件覆盖前先备份），按 6 个 `(起行, 止行, 职责)` 切片、去首尾空行、统一加 8 行头注释。

| 新文件 | 原行号 | 行数 | 职责 |
|---|---|---|---|
| `jobs.js` | L1–188 | 195 | `_isStepJob` / 复用候选 / 提交任务 / ⑨ 投产清单 |
| `jobs-progress.js` | L189–564 | 383 | `pollJob` / 进度日志 / 步骤指示 / 质检进度 |
| `jobs-list-detail.js` | L565–1033 | 476 | 列表与勾选 / 详情步骤流 / 用量 / 上游健康 / 任务树 |
| `jobs-actions-modal.js` | L1034–1307 | 281 | 停止 / 重启续跑 / 详情模态 |
| `jobs-log.js` | L1308–1433 | 134 | 实时日志弹窗 |
| `jobs-params-misc.js` | L1434–1868 | 443 | 制作参数 / 支路提示 / 重试关键帧 / 旧 run 清理 |

六个文件 `node --check` 全部 rc=0。合计 1912 行，比原文件多 44 行，全部是六份头注释（每份 8 行，
其中一份因职责描述多一行）。

### 2.2 引用面

- `index.html` L696 一处 `<script src="/static/jobs.js">` → 六行，顺序 = 原文件顺序，仍在 `core.js` 之后。
- `core.js` 两处注释：`jobs.js::startDetailPolling` → `jobs-actions-modal.js::startDetailPolling`；
  `jobs.js:_plogRows` → `jobs-progress.js::_plogRows`。只改注释，无代码改动。
- 生产代码里没有其他地方引用 `jobs.js` 这个文件名（`grep` 过：只有 index.html 与 core.js 两处注释）。

### 2.3 测试侧

- `tests/_src.py`：`FRAGMENTS` 新增 `"static/jobs.js"` → 六个碎片路径，顺序 = 原文件行号顺序；
  新增模块级常量 `JOBS_PARTS`（六个文件名，顺序 = `<script>` 顺序）。
- 17 个测试文件 / 23 处引用 `jobs.js` 改完（13 个 `.py` 的 17 处走垫层 + 4 个 `.mjs` 的 6 处改加载清单与切片源）：
  `(WEBAPP/"static"/"jobs.js").read_text(...)` / `(ROOT/"webapp"/"static"/...)/.read_text(...)` /
  `(STATIC/"jobs.js").read_text(...)` → `src_of("static/jobs.js")`；
  `_read(WEBAPP/"static"/"jobs.js")` → `_read(src_path("static/jobs.js"))`；
  `JOBS = ROOT/.../"jobs.js"` → `JOBS = src_path("static/jobs.js")`。
- 4 个 `.mjs` 的 6 处：
  `selftest_step_detail.mjs` / `selftest_detail_stop.mjs` / `selftest_webapp_incremental.mjs`
  的 `for (const f of [...])` 加载清单扩成 `core.js` + 六个 jobs 文件（顺序同 `<script>`）；
  `selftest_polling_guard.mjs` 三处 `slice(read('jobs.js'), 'function A', 'function B')`
  的源文件改成函数实际所在文件（`startDetailPolling` → `jobs-actions-modal.js`、
  `scheduleLogPoll` → `jobs-log.js`）。
- 4 处 `node --check`：`("core.js","jobs.js")` → `("core.js",) + JOBS_PARTS`；
  `("jobs.js","core.js","wizard.js","boot.js")` → `JOBS_PARTS + ("core.js","wizard.js","boot.js")`；
  `submission` 那处单文件 check 改成 `for _f in JOBS_PARTS` 逐个 check 并逐个 `check()`。

## 三、验证

### 3.1 已验证

| 项 | 做法 | 结果 |
|---|---|---|
| 六个文件语法 | `node --check` 逐个 | 6/6 rc=0 |
| 判据 | `python scripts\check_layout.py` | R7 3→2、R8 8→0、R6/R9/R12 不变、红项 2/13 |
| R12 自检 | `python scripts\undef_scan.py --selftest` | 7 过 / 0 败 |
| 受影响测试 | 13 个 `.py` 逐个单跑 + 4 个 `.mjs` 逐个单跑 | 17/17 rc=0（首轮 2 个 `NameError`，见 3.3 已修） |
| 全量回归（第 1 轮，修前状态） | `python tests\run_all.py` | 274 通过 / 13 失败 / 287 |
| 全量回归（第 2 轮，修后） | 同上 | **278 通过 / 9 失败 / 287**，新增 0，与 P189 基线逐条相同 |
| 接口测试（起 8799） | `p140` / `p141` / `p147` 单跑 | 107/0、60/0、91/0 全绿 → 折算 **281 通过 / 6 失败** |

### 3.1.1 全量回归的两轮与折算口径

第一轮跑的是**修 `.mjs` 之前**的状态，13 个失败里有 4 个是本批引入（`step_detail` /
`detail_stop` / `polling_guard` / `webapp_incremental`，全是 `.mjs`）。修完重跑第二轮：
9 个失败，其中 5 个是历史项（`outline_token_budget` / `model_manifest` / `p15_fallback` /
`selftest_api` / `canvas_writeback`）、3 个要真服务（`p140` / `p141` / `p147`）、
1 个时间抖动（`p165_batch`，`parts=1213 total=1884`）。**逐条与 P189 的 9 个完全相同，新增 0。**

按 P189 同口径：停掉 8765、起 8799 后单跑三个接口测试，107/60/91 全绿，
折算 **281 通过 / 6 失败 / 287**。剩下 6 个里 5 个是本会话之前就红的历史项、1 个是时间抖动断言，
本批一个都没碰。

**注**：8799 起不来时先看 `.jobs/server.lock` —— 服务是单实例的，8765 还在跑时新实例会直接退出
（日志写「已有一个 Web 服务实例在运行」）。这不是 bug，是防双写 `jobs.db` 的保护。

### 3.2 真机验证（起 8765，浏览器实际操作）

| 步骤 | 期望 | 实测 |
|---|---|---|
| 打开首页 | 概览四格 + 最近任务 + 六套皮肤 | ✓ |
| 六个 `<script>` 是否都取到 | 全 200、console 0 条 error | ✓（network 六条 all ok，dev.logs 空） |
| 点「📋 任务列表」 | 39 行任务、全选 / 删除选中 / 清空 / 刷新、每行兜底·重启·详情·日志·删除、开闸状态、口径账 | ✓ |
| 点某行「👁 详情」 | 模态打开：上游健康（指纹/同因/已拦）、任务树、制作参数（集数/时长/题材/画风/分辨率/画幅/分段/跳过项，带来源标签） | ✓ |
| Escape 关模态 | 模态消失、列表回原位 | ✓ |
| 点「📋 日志」 | 日志弹窗：标题「任务 · ✗ 失败 · 暂无日志」+ 重新加载 + 自动滚动 + 加载中 + 脱敏说明 | ✓ |
| 点「🧹 清理旧 run」 | 浮层：保留最新 5 / 只删超过 30 天 / 连被引用的也删 / 重新预览 / 取消 / 删除，扫描中 | ✓ |
| 点「🚀 新建任务」 | 小说原文 / 大纲文件（推荐）/ 复用已有资产 / 制作参数 | ✓ |

六个文件的职责在现场都有对应证据：列表与详情来自 `jobs-list-detail.js`、模态与停止重启来自
`jobs-actions-modal.js`、日志弹窗来自 `jobs-log.js`、制作参数与清理浮层来自 `jobs-params-misc.js`、
进度轮询在 `jobs-progress.js`、提交与投产清单在 `jobs.js`。**跨文件调用（core → jobs → 其余五个）
在现场是通的**，这是本批最重要的一条证据：它证明「顺序即契约」这个前提成立。

### 3.3 首轮红项与修法（据实记）

首轮单跑 13 个文件，11 绿 2 红，都是 `NameError: name 'src_of' is not defined`：

- `selftest_usage.py`：该文件自己有 `def _src(rel)` wrapper（内部才 `from _src import src_of`），
  批量替换把 `_src("webapp/static/jobs.js")` 改成了 `src_of(...)` → 恢复走本地 `_src()`。
- `selftest_script_regen.py`：只 import 了 `_paths.WEBAPP`，没有 `src_of` → 补一行
  `from _src import src_of`。

两处修完单跑 rc=0。

另外 4 个红**只有跑全量才出现**，全是 `node` 跑的 `.mjs`（`pytest` 收不到它们）：

| 文件 | 报错 | 原因 |
|---|---|---|
| `selftest_step_detail.mjs` | `TypeError: sandbox._plogRows is not a function` | vm 沙箱只加载了 `jobs.js`，而 `_plogRows` 搬去了 `jobs-progress.js` |
| `selftest_detail_stop.mjs` | 同上型 | `detailStopHtml` 搬去了 `jobs-list-detail.js` |
| `selftest_webapp_incremental.mjs` | 同上型 | 加载清单缺了五个文件 |
| `selftest_polling_guard.mjs` | 断言「非空」红 | `slice(read('jobs.js'), 'function A', 'function B')` 切出来是空段，因为函数已不在 `jobs.js` 里 |

改完单跑：38 / 58 / 72 / 23 项全绿、0 失败。

合起来说明：本批测试代价是 **23 处、六种写法**，R8 只报 8 处一种。前三处（两个 `NameError` + 一个
`typeerror`）在单跑阶段暴露，后三处靠全量才暴露 —— **「全量」的口径必须包含 `node` 跑的 `.mjs`**，
只跑 `.py` 会漏掉一整类。教训写进 `tests/README` 坑十一与台账 14.4。

### 3.4 未证实 / 本批没做

1. **同名函数静默覆盖**：JS 全局脚本没有对应 R12 的判据。本批靠「机械切不产生副本」这一前提，
   没有工具能证明六个文件里不存在同名顶层 `function`。登记为未证实项。
2. **拆前拆后的像素级对比**：没有做。真机截图只证明「功能在」，不证明「布局与拆前逐像素一致」。
   本批未改 CSS，风险低，但据实记为零。
3. **窄视口下的列表卡片**：1280×960 下卡片内多列文字有明显竖排换行。这是既有布局特性
   （本批未动 CSS，也未与拆前做对比），不是 P190 引入，但也**没有证据排除**，一并记在此。
4. **`board_video/generate.py::_grade_one`（628 行）**：仍登记为「函数级待拆」，本批未动。
   切它需要一份「已出好视频 + 对应判档账」的现成目录当回归样本，没有样本只能做静态等价、验不了判档不变。
5. **`p165_batch` 的时间抖动断言**（`parts=2945 total=4035`）：本批未处理。

## 四、四个可复用的结论

1. **前端全局脚本能切，但契约换了个形态**。python 侧契约是 import 表，前端侧是「加载顺序 + 全局名唯一」。
   顺序必须落成一个常量（`JOBS_PARTS`），否则 HTML 一处、测试四处、文档一处，改一处漏四处。
2. **R8 只能当相对刻度，不能当工作量清单**。这是连着第三批少算（P188 一次、P189 三倍、P190 一半多）。
   每次漏的都不同型：这次漏的是「文件名当循环项」和「先赋路径后 read_text」。真正的工作量只能靠
   改完立刻全量跑、用红项反推。
3. **`_read` / `_src` 这类文件自有 wrapper 不能无脑换**。批量替换的盲区永远在「同名不同义」上。
4. **验证要走界面，不要走隔离世界的 `typeof`**。前者看见的是用户看见的，后者看见的是另一个 `window`。

## 五、下一批

按现队列，剩两个：`handlers_lanes.py`（82 处断言 / 16 处打桩 6 处风险）与 `lanes.js`（99 处 / 0 打桩 / 13803 行）。
前者与 P189 同构（切类），成本在 82 处断言的机械替换与收敛层设计；后者是纯机械但体量最大，
且要先决定「`window.Lanes` 命名空间化」还是「继续全局平铺」。建议先做 `handlers_lanes` —— 它的收敛层
可以照搬 `handlers_jobs` 的 `deps` + `facts` 两层写法，风险已被验证过一次。
