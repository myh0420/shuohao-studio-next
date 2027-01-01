# webapp 目录规范（P181 起）

配套判据脚本：`scripts/check_layout.py`（可复跑）。配套台账：`docs/大文件拆分台账.md`。

---

## 0. 一句话

webapp 看起来乱，不是因为文件多，是因为 **66 个文件全摊在一层、看不出谁属于哪一层**，而且
里面混了一个 5882 行的备份和一个一次性修复脚本。规范要解决的不是"把文件数变少"，而是让两件事
各有唯一答案：**新代码该放哪**、**老代码该不该拆**。

---

## 1. 现状实测（2027-01-01，`splitlines()` 口径）

| 指标 | 数值 | 备注 |
|---|---|---|
| 仓库入库文件 | 2807 | `git ls-files` |
| webapp 顶层入库文件 | **61** | 上限 55，判据 R1 红 |
| webapp 顶层（含本机配置） | 66 个文件 / 49894 行 | `config.json`、`credentials.json`、`master_key.json` 三个不入库 |
| 超 1200 行 | 16 个 | |
| 超 3000 行 | 6 个 | `lanes.js` 13803、`handlers_lanes.py` 10053、`server.py` 4300、`lanes/codev.py` 3457、`handlers_jobs.py` 3346、`creative.py` 3193 |
| 超 8000 行 | 2 个 | 判据 R6 红 |
| 备份/死代码残留 | 1 处 5882 行 | `handlers_lanes.py.bak_p124`，**P181 已移出** |
| 一次性脚本残留 | 1 处 83 行 | `.fix_art_gate.py`，**P181 已移出** |

一个容易被误判的点：本地 `webapp/.jobs`（530 文件）、`__pycache__`（40）、`.cache`（49）、
`_locktest`（1）看起来最乱，但它们 **本来就不入库**（`.gitignore` 已挡）。判据只评 git 跟踪的文件，
否则每次必红、失去指导意义。

---

## 2. 六层职责：文件该放哪

判断一个新文件属于哪层，只问一个问题："**它的失效方式是什么？**"

| 层 | 目录位置 | 现有代表 | 失效方式 | 是否走 HTTP |
|---|---|---|---|---|
| **L6 装配** | `webapp/server.py`、`pipeline.py` | 三张路由表、`class Handler`、mixin 注入、三个池、Runner | 起不来 / 路由 404 | — |
| **L5 入站** | `webapp/handlers_*.py` | `handlers_jobs`、`handlers_lanes`、`handlers_config`、`handlers_image_cb`、`handlers_studio` | 某接口 500 / 字段不生效 | 是 |
| **L4 领域** | `webapp/creative*.py`、`pipeline_steps.py`、`board*.py`、`prepare_plan.py`、`script_regen.py` | 11 步流水线、角色与美术、看板渲染 | 产物内容错 | 否 |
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
6. **它是给人手动跑一次的命令行工具吗？** 是 → `webapp/tools/`（新建），不要摊在顶层。
   `model-config.py` 是现有唯一一个（判据 R4b 会点名），保留在顶层不影响运行，**挪动排在 P182 一并做**。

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

## 5. 判据：八条规则

| 规则 | 管什么 | 阈值 | 现状 |
|---|---|---|---|
| R1 | webapp 顶层入库文件数 | ≤ 55 | **红**（61） |
| R2 | 备份/残留文件不得入库（`.bak`/`.old`/`.orig`/`.rej`/`~`/`bak_`） | 0 | 绿（本批清掉 1 个） |
| R3 | webapp 顶层不得有 `.`/`_` 开头的一次性脚本 | 0 | 绿（本批清掉 1 个） |
| R4 | 被 import 但不可 import 的命名（连字符） | 0 | 绿 |
| R4b | 顶层独立命令行工具（提示挪 `webapp/tools/`） | 提示 | 1 个：`model-config.py` |
| R5 | 超 3000 行文件必须在台账登记 | 0 未登记 | 绿（6 个全登记） |
| R6 | 最大单文件行数硬上限 | ≤ 8000 | **红**（13803，`lanes.js`） |
| R7 | 台账"待拆队列"里仍超阈值的文件（进度看板） | 不判红 | 5 个 |
| R8 | 拆前成本：tests 里把文件位置当契约的断言数（P182 加） | 只报数 | lanes.js 99 / handlers_lanes 82 / server 81 / codev 41 / handlers_jobs 24 / board 29 / creative 1 |

**故意留红**：R6 这条是刻意不放宽的。它红在哪，下一批就该拆谁——目前指向 `static/lanes.js`。
R1 的红则是"顶层还要继续往外分"的持续提醒，消它的办法不是删文件，是按第 3 节把
`model-config.py` 挪 `tools/`、把 L3 契约模块收进 `webapp/contracts/`（P182 起）。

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
