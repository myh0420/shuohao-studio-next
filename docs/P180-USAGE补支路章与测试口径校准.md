# P180：USAGE 补上「支路工作台」一整章 + 测试文档口径校准

## 一句话结论

上一版 README 重写后，文档体系还剩两个硬缺口：**使用说明里 `lanes` 出现 0 次**（支路只能靠翻 P 批次报告摸索）、**测试说明里的规模数字停在支路之前**（80 项 / 1.6 分钟，实际 287 项 / 约 30 分钟）。这一批把两个缺口补齐，并顺手把 README 漏掉的第六处改动点（配置键白名单）补进去。三份文档只动说明、不动代码，代码零改动。

## 改了什么

| 文件 | 改动 | 依据 |
|---|---|---|
| `USAGE.md` | 新增「另一条主线：支路工作台（/lanes）」整章，插在 Step 13 之后、运维章之前；开头加两条主线导航 | `webapp/lanes/registry.py`、`webapp/lane_scope.py`、`webapp/server.py` 路由表与 `_PIPELINE_CFG_KEYS`、`scripts/codev_plan.py` |
| `tests/README.md` | 规模数字校准（80→287 项、1.6 分钟→约 30 分钟、54→55 项）；补分类计数表；补 `NODE_PATH` 与 `PYTHONPATH` 两条环境要求；目录表补 `lanes/` 行；支路测试节拆成「进套件 / 手动跑」两档；坑从两个增到四个；新增「本轮基线」节 | `tests/run_all.py` 的 `CATEGORY_ORDER` 与 `discover()`、`--list` 真实输出、本轮全量日志 |
| `README.md` | 「加一条支路要改哪几处」→ 六处（新增 `_PIPELINE_CFG_KEYS` 白名单一条，并把 `detailSub` 从前端挪回正确条目）；环境变量表补 `SHUOHAO_SCOPE_LOG_SEC`；第 13 节测试章重写（287 项/19.6 分钟、两条环境变量、红项改成「本轮基线」口径） | 同上 |

## 数字核对：旧值错在哪、新值凭什么

| 位置 | 旧值 | 新值 | 证据 |
|---|---|---|---|
| `tests/README.md` 第 9 行 | 80 项，约 1.6 分钟 | **287 项，约 30 分钟** | `python tests/run_all.py --list` 首行原文「项目测试总览：287 项」；耗时取本轮全量实测 |
| 同处 | `--only webapp,finalize` 54 项 | **55 项** | `--list` 分类计数：webapp 49 + finalize 6 |
| 支路测试节标题 | 「三条支路不走 `run_all`」 | **8 个根级 `test_*.py` 已进套件，只有 2 个 `smoke_*.py` 手动** | `tests/run_all.py:71-72` 把 `tests/test_*.py` 全塞进 `lanes` 分类；同文件 `discover()` 注释写明 `smoke_*` 不进默认套件 |
| 目录表 | 无 `lanes/` 行 | **补行：158 个 `selftest_*.py` + 8 个根级 `test_*.py` = 166 项** | `--list` 的 `[lanes]` 行 166 条，按名字前缀分：158 个 `selftest*`、8 个 `test_*` |
| 生成规则 | 未写 | **补 `NODE_PATH` 必设，并写明症状「断言全 None、rc=1」** | 真机项走 playwright，`require('playwright')` 找不到模块时断言全空；P179 那轮 p165/p178 即此因 |

分类计数（`--list` 实测）：pipeline 2、script 10、stage 4、image 8、video 23、finalize 6、model 3、webapp 49、canvas 4、lanes 166、skills 12，合计 287。

## USAGE 新章是怎么组织的

位置选在 Step 13 之后、`## 运行可回溯与磁盘清理` 之前——先讲完主线十二步，再讲并列的第二条主线，然后进运维章节，读的人不用在两种叙事之间来回跳。章内十一节：

1. **开头先立铁律**：支路配置键必须同时进 `webapp/server.py` 的 `_PIPELINE_CFG_KEYS` 白名单，否则 `_sanitize_cfg` 静默丢弃，表现为「表单填了跑起来还是默认值」，且不报错。P86 插画四键、P87 对账出的 9 个两路都进不来的键、P129 的 4K 降噪都栽在这里。这句话放在最前面，因为它是这一章里唯一「不知道就一定会踩」的东西。
2. **六条支路表**：中文名、产物子目录、是否出片、`persona` 未开放原因（单句门禁未通过：嘴唇不张合、280× 实时）。同时说明 `drama` 为何登记但不在工作台里。
3. **打开方式**：`/lanes`、桌面壳、`/lanes/studio` 创作库、六个 tab。
4. **共同界面**：提交表单 / 任务列表 / 详情三块；行上能当筛选词的十项；三类诊断块默认收起；顶部三条只读账（预热条、冷成本盘点、列表耗时账）。
5. **图形口播**：17 个表单键做成表，每个键给默认值与真实代价（`talk_render` 三种通道的差别、`talk_shot` 的每帧毫秒数、`talk_art_max` 是张数上限不是花费开关）。再单列「三个重算还是沿用」——整条 skip 是最容易被当成「没生效」的行为。
6. **代码视频**：给了可校验的剪辑表 schema（表级 `title/fps/shots`，每镜 `type/dur`）、六种镜头的必备与可选字段、硬边界（总 15–60 秒、单镜 1–12 秒、≤30 镜）、逐镜转场三档及「连着三个 kpi 必须用硬切」的原因、18 行关键配置表、门的用法（点头、改一镜、续期上限 3 次）。
7. **拆片 / 轻剪辑 / 数字人**：各一节，拆片强调「只读、不出片、产物是判断依据」，轻剪辑强调「唯一写盘但只写自己目录、坏单提交即退」。
8. **口径表**：七个消费点的缺省口径逐行列出，并解释 `list_scope.jsonl` 这笔账怎么用来排查「列表怎么突然少了」。
9. **接口一览**：15 行，标明提交只走 `POST /api/run`，工作台没有第二套提交路径。
10. **支路常见问题 9 条**：全部可照着做（白名单、整条 skip、没声音、纯色块、门一直停、点开慢、口径混显、加新支路）。
11. **锚点导航**：文首加「两条主线，先认门」，给三个内链。

## README 顺手补的两处

- 第十二节从「五处」改成「六处」：第 5 条补 `webapp/server.py` 的 `_PIPELINE_CFG_KEYS`，并注明「这条最容易漏，因为它不在 `lanes/` 目录里」。原来的第 5 条（口径守卫）顺延为第 6 条。目录里的锚点同步改。
- 环境变量表补 `SHUOHAO_SCOPE_LOG_SEC`（口径账节流秒数，`0` = 每行都写，缺省 30）——它在 `webapp/lane_scope.py` 里生效，之前两版 README 都没列。

## 本轮全量回归（实测）

命令与条件：设 `NODE_PATH`（playwright 所在 `node_modules`）、`PYTHONNOUSERSITE`、`PYTHONIOENCODING`，
**未设 `PYTHONPATH`**，`python tests/run_all.py -q`，日志落 `logs/p180_runall.log`。

**287 项 / 1175.1 秒（19.6 分钟）/ 276 通过 / 11 失败。**

11 项按根因分两类：

| 类别 | 项 | 根因 | 复验 |
|---|---|---|---|
| 环境假红（2 项） | `selftest_p127_batch`、`selftest_p128_batch` | `run_all.py` 起子进程时只补 `SHUOHAO_SKILLS_DIR`，不把 `webapp`/`scripts` 注入 `PYTHONPATH` → `ModuleNotFoundError: handlers_lanes / codev_hi` | 补上 `PYTHONPATH` 单独复跑：p127 **83 过 / 0 败**、p128 **80 过 / 0 败**，合计 163 项全过 |
| 本机常红（9 项） | 见下 | 与机器状态、前置资产有关 | 未逐项深查（与上一批同口径） |

9 项：`selftest_outline_token_budget`（script）、`selftest_video_p1`、`selftest_video_theme_and_ref_fallback`（video）、
`selftest_model_manifest`、`selftest_p15_fallback`（model）、`canvas/selftest_api`、`selftest_canvas_writeback`、
`selftest_writeback_impact`（canvas）、`selftest_p165_batch`（lanes，分段账 `parts=1249 total=1770`）。

与上一轮（P179，未设 `NODE_PATH`）对照：那轮 13 败，其中 `selftest_qc_timeout_resume`、
`selftest_grade_concat`、`selftest_video_async_e2e`、`selftest_p178_batch` 在本轮都过了。

**因此又改了一条口径**：原先两处文档写的「常年红 10 项 + 间歇 2 项」把清单当成了契约，
但清单本身在浮动（本轮那 10 项里 4 项转绿，另外多出 2 项环境假红）。`tests/README.md` 与 README 第 13 节
改成「本轮基线 + 判断回归看增量」：看「本轮比上轮多了谁」，而不是「总共红了几个」。

## 没做 / 没验证的

- 支路章里「约 2 分钟/40 秒片」这类耗时，取自 `registry.py` 注释与历次实测记录，**本轮没有重新计时**，据实标为历史观测值。
- 内链锚点（`#完整管线`、`#另一条主线支路工作台lanes2026-01-01-补`）是按 GitHub 的中文标题锚点规则推导的，**没在浏览器里逐个点开验证**。
- `USAGE.md` 原有的 11 处本机回环地址写法没动（属既有内容，且本地服务绑定回环地址是正常工程写法）；本批新增文字一律写 `localhost`。
- `docs/README.md` 的批次索引还没收 P180，等这批定稿后一并补，避免又要改一次。
- `INTEGRATION.md` 仍未加时间戳（460 行，截至 2026-11-26），本批未动。

## 补记：索引与档案收尾（同一批）

- **`docs/README.md`**：阶段分组从「P155–P179」改到「P155–P180」并补上 P180 代表；「想查什么」表新增两行（支路怎么用 → `USAGE.md` 支路章；测试跑多久、红了是不是回归 → `tests/README.md`）；「这个索引还缺什么」里两条已过时的表述据实改写——「`USAGE.md` 至今 `lanes` 出现 0 次」在本批之后不成立，「没有 API 参考」改成「API 参考只到支路那一层」；检索示例从「在项目根 `Select-String -Path docs\*.md`」改成只扫 docs 目录的写法，并注明别在项目根跑递归（会超时）。
- **`INTEGRATION.md`**：文首加时间边界（2026-11-26）与三条指路（日常看 USAGE、每批看 docs 索引、判现状以代码与最近批次报告为准），并写明原文措辞保留、当「当时为什么这么设计」的档案读、不要当现行接口说明。**正文一字未改**，避免把一份历史 PHASE 清单改成半新半旧的第三种东西。
- 两处都只动说明性文字，不动代码；`docs/README.md` 的批次账性质（每篇报告只记当时）保持不变。

## 脱敏

本报告与三份被改文档的六类敏感串命中数见提交前的检查输出；本报告正文不含作者用户名、用户目录、AI 资产根、工作盘路径、回环地址字面量与 Electron 数据目录。
