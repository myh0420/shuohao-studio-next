# P187：`board_video` 拆成子包，并把打桩面收敛到 `deps` 一层

**一句话**：第五刀拆的是 `webapp/board_video.py`（1909 行 / 41 个顶层符号 / 一个 994 行的巨函数），
但这一批真正的动作是**先建 `deps` 收敛层再拆**——把 6 个被打桩的外部名字收成一份，
使 29 处打桩不必随子模块数量扩散成 70 多处；顺带补上判据 R11（包内多副本复核），
并把 P186 遗留的三件事（`safe_delete_guard` 漏检、两条长期红）一起做掉。

**结论前置**：

| 项 | 结果 |
|---|---|
| `board_video.py` 1909 行 | → 子包 9 文件，最大 1076 行（`generate`，含 994 行巨函数） |
| 契约三项 | 门面 40 个对外符号缺 0；引用面缺 0；`deps` 六个名字**只在 `deps.py` 一份** |
| 打桩面 | 29 处 / 6 个名字 → 改指 `board_video.deps.*`，一处生效 |
| 判据 | R11 新增并 0 hard；红项从 2 条规则（R6/R9）不变，但 R9 队列从 4/6 降到 3/5 |
| `safe_delete_guard` | 补 creative / codev / talk 漏检 → **抓出 13 处既有裸删除**，全改 `safe_unlink` |
| 既有红 | `video_theme_and_ref_fallback`、`writeback_impact`、`video_p1` 三条转绿 |

---

## 一、先量：这一批为什么不能照前四刀的路子走

P183 拆 `creative` 时 46 处打桩、P185 拆 `talk` 时 24 处、P186 拆 `board` 时 6 处，
三次都是「拆完再修桩」：拆开之后测试红了，再把打桩点一个个改到对应子模块。到 board 那次已经出现
最麻烦的形态——同一个名字被两个子模块各持一份，打一处另一处仍走真身。

`board_video` 的量出来是这样：

| 名字 | 来源 | 裸名调用它的函数数 | 拆成 7 块后会有几份副本 |
|---|---|---|---|
| `time` | 标准库 | 6 | **4** |
| `_check_cancelled` | `job_runtime` | 4 | **3** |
| `_beat_job` | `job_runtime` | 2 | 2 |
| `_find_ffmpeg` | `grade_concat` | 2 | 2 |
| `_find_ffprobe` | `grade_concat` | 1 | 1 |
| `run_checked` | `job_runtime` | 1 | 1 |

29 处打桩**全部**打在这六个名字上，而且全都是 `board_video.名字 = 假对象` 这种
「整体替换模块级全局」的写法——它在单文件时一次换完全场生效，拆包后门面那份没人调用。
照前四刀的路子，29 处要改成 70 多处，还得为每处算出「哪些子模块裸名引用了它」，
每改错一处就是「桩只打一半」的半失效状态，症状是别处仍跑真函数。

所以这批把顺序倒过来：**先让这六个名字只有一份，再拆。**

---

## 二、`deps` 收敛层：41 行，换掉 70 多处修改

新建 `webapp/board_video/deps.py`，它是**唯一 import 这六个名字的地方**：

```python
import time
from grade_concat import _find_ffmpeg, _find_ffprobe
from job_runtime import _beat_job, _check_cancelled, run_checked
```

其余 7 个子模块一律 `from . import deps as _deps`，函数体写 `_deps.time.sleep(0.2)`、
`_deps._beat_job(...)`。函数体内共 **42 处** `Name(Load)` 需要改写，用 AST 定位 `(行, 列)`
从右往左替换，不碰字符串与注释。替换前先验一条硬前提：**这六个名字在原文件里没有任何 `Store`**
（有则说明可能指向局部变量或 `global` 赋值，机械替换会改语义）。验过是 0 处，才开始改。

门面（`__init__.py`）只做一件事：`from . import deps`，**不 re-export 那六个名字**。
一旦门面写了 `from .deps import time`，外部又能拿到第二条引用，打的不是同一只表——
「只有一份」这个性质就白买了。

测试侧的打桩入口随之从「按子模块逐个打」变成 `board_video.deps.time = 假时钟`。
19 个测试文件里 51 处打桩、16 处读源码、3 个自带的 `src(rel)` helper，全部换算，
换算后残留扫描 0 处。

**代价照实说**：多一层属性访问（`_deps.time.sleep` 比 `time.sleep` 长一点），
多一个 41 行文件。**收益**：打桩面从「随子模块数扩散」变成「恒定一处」，
下一批拆任何东西都不用重算这张表；且 R11 这类判据从此能机械检查。

规矩写进 `docs/webapp目录规范.md` 第 11 节：**被打桩的外部名字，只允许在包的 `deps.py` 里
import 一次；新增依赖加进 `deps.py`，不要在子模块里另起一份。**

---

## 三、切出来的九块

| 文件 | 行数 | 职责 |
|---|---|---|
| `deps.py` | 41 | 六个被打桩外部名字的唯一入口 |
| `budget.py` | 135 | 轮次上限、冷却、等待与轮询预算、`reuse_existing_video` |
| `probe.py` | 68 | `video_probe.json` sidecar 读写 |
| `refs.py` | 219 | 参考图拼装 / 合并 / 上限 / 三种提示词 / `project.json` 回写 |
| `progress.py` | 155 | 连续失败计数、冷却等待、步骤 stdout 合并 |
| `catalog.py` | 169 | board 段清单、集号映射、画幅隔离、复查段确认 |
| `asyncflow.py` | 391 | 场景表、尾帧、在飞排空、待恢复、异步结算、关键帧等待 |
| `generate.py` | 1076 | `generate_videos_for_board`（994 行，本模块只有它） |
| `__init__.py` | 97 | 门面：引导 + `from . import deps` + 七组 re-export |

切分口径与前两批一致：**按职责切，不按连续块切**；组级 DAG 单向（`generate` 依赖其余六组，
六组之间互不 import）；门面按原文件符号顺序 re-export，外部引用面一个不少。

`generate.py` 1076 行仍在台账 1200 行阈值以下，但它是全项目第二大的单文件，
且里面一个函数 994 行。**本批不动它**——切函数体属行为不变的结构重排，风险高于切包，
需要单独一批、单独一轮全量。

---

## 四、踩到的三个坑

### 4.1 门面裁剪把整块 import 吞了

首版生成门面时用 `skip = ")" not in line` 判定「这是多行 import 的续行」，意图是跳过被切走的
import 块。结果单行写法 `from grade_concat import _find_ffmpeg, _find_ffprobe` 里也没有 `)`，
被判成续行，紧接着把 `from . import deps` 和整块 `from .budget import (...)` 一起吞掉——
契约核对第 1 项直接报「门面缺 9 个符号」。

修法不是打补丁，而是**换来源**：让切分器直接产出一个干净的 `FACADE_BOOT` 常量
（只含引导语句、`from . import deps` 与七组 re-export），`deps` 脚本只做复核不做删除。
教训是「用一行文本里有没有某个字符来判断语法结构」这类启发式，永远会在某个真实写法上翻车，
能改成「让上游产出正确结果、下游只复核」就别在上游结果上做删减。

### 4.2 段收集跳过了节点之间的注释

P186 的切分器用 `start = max(prev_end, node.lineno - 1)` 收集「上一个节点结束到本节点开始」
之间的行（常量、注释、空行）。`max` 在 `prev_end > node.lineno - 1` 时会把这段吞掉：
原文件 L35 / L37 两段说明注释就这么没了。

改成 `start = prev_end if prev_end <= node.lineno - 1 else node.lineno - 1`：
正常情况下保留节点间隙（注释跟着它下面那个符号走），只有真的重叠时才退回到节点自身的上一行。

### 4.3 判据首版报出 131 个「多副本名字」

新增的 R11 首版把**所有**被 ≥2 子模块裸名 LOAD 的名字都算多副本，`board` 包一次报 131 个：
`Exception`、`Path`、`ValueError`、`NODE`……这些是每个子模块各 import 一份的标准库/内建名字，
多份是必然的，也没人打它们的桩。判据被噪音淹掉就等于没有。

改成只看「**本包自己定义**的符号」（模块级 `def` / `class` / 赋值 / 注解赋值），
四个包合计报出来的都是真名字，且测试侧未见直打，0 hard。

---

## 五、判据 R11：从「打在门面」到「打在副本」

R10（P184 加、P185 分 hard / soft）管的是「赋值打桩打在门面上，包内没有子模块调用它」——
桩必然完全失效。但 P186 暴露的是另一半：**桩打在一个子模块上，另一个子模块还持有一份副本**，
桩只生效一半。这种半失效最难查：测试不报错，只是某条路径仍在跑真函数，症状是「结论对不上」。

R11 的判定：

1. 对每个已拆的包（`board` / `board_video` / `lanes.codev` / `lanes.talk`），
   算「本包自己定义的名字里，有哪些被 ≥2 个子模块裸名 LOAD」；
2. 若测试对这些名字做了**直接赋值打桩**（`别名为某子模块.名字 = …`），
   且打到的子模块数少于有副本的子模块数 → **判红**；
3. 间接写法（`setattr(m, name, v)` 走一张表，如 board 的 `_STUB_MODS`）不算漏——
   那是已经收敛过的形态，比正则能看见的东西更严格。

R10 与 R11 是一对：R10 抓「桩完全没人用」，R11 抓「桩只生效一半」。

---

## 六、`safe_delete_guard` 补漏：一次抓出 13 处既有裸删除

`selftest_safe_delete_guard` 的模块清单一直是**按文件名**列（`runtime_modules = ["server.py", "runlock.py", ...]`），
`creative` 的四块平铺碎片、`lanes/codev/`、`lanes/talk/` 从被拆那天起就不在表里，
`if not p.exists(): continue` 让这条检查静默跳过——两千行的裸 `unlink` 体检从此没人查。

本批把清单从「按文件名」改成「按拆分形态」：`creative_*.py` 平铺碎片用 glob，
`board` / `board_video` / `lanes/codev` / `lanes/talk` 四个子包逐模块扫。补完立刻抓出：

| 文件 | 处数 |
|---|---|
| `lanes/codev/prev.py` | 7 |
| `lanes/codev/render.py` | 1 |
| `lanes/codev/steps.py` | 1 |
| `lanes/talk/finalcache.py` | 2 |
| `lanes/talk/finalize.py` | 1 |
| `lanes/talk/motion.py` | 1 |
| `board_video/generate.py`（本批新拆出来的） | 1 |

全部改成 `app_state.safe_unlink()`。它 catch 的不止 `OSError`，还有 **`SystemExit`**：
站点定制脚本在删除计数撞阈值时用 `raise SystemExit(1)` 表达「需要人工确认」，
而 SystemExit 不是 Exception 的子类，`except Exception` 挡不住，穿透出去就是线程静默死亡。
这与 `runlock._safe_unlink` 同因，但那个只 catch `OSError`；**本批没有合并两处**——
`runlock` 是启动期的锁文件清理，语义上只要扛 `OSError` 就够，合并会让它多 catch 一个
不该出现的 SystemExit；两边职责不同，先各自正确。改完 69 项全绿。

---

## 七、三条既有红怎么修的（口径：换算判据，不放宽标准）

1. **`selftest_video_theme_and_ref_fallback`**：断言字面 `video_style_prefix(_genre, _look)`，
   而这个两参调用在实现里**从来没出现过**。真实形态是 `getattr` 探测能力、换行调用、
   第三个实参传画幅（`episodes.py` L204-212）。改成验真实形态两条：探测能力存在 +
   调用形态匹配（含换行），语义不变，比原来更严格（原来那条断言永远为假，等于这条检查不存在）。
2. **`selftest_writeback_impact`**：只认 `output/run-*`，但本机 190 个 run 目录里
   **一个 `storyboard/board.json` 都没有**，于是三条「换序后影响面」的断言全部被静默跳过——
   跳过等于放宽。改成 `_pick_swapable()`：在 `output` 下用**固定深度 glob**
   （`*/storyboard/board.json` 与 `_tests/*/*/storyboard/board.json`）挑选，
   **不能用 `rglob`**（实测一次两分钟以上，会变成恒超时），并且只挑**同集 ≥2 段**的样本
   （否则那三条换序断言依旧会被跳过）。命中 P78 自测真实产出 `output/_tests/p78/{recheck_fail,recheck_pass}`。
3. **`selftest_video_p1`**：三条「handlers_jobs 的请求合并白名单包含 video_tail_frame /
   submit_mode / max_inflight」——这三个键实际在 `server.py` 的 `_PIPELINE_CFG_KEYS` 里，
   `handlers_jobs` 只 import 后循环使用。改成验「入站与持久化两处都循环 `_PIPELINE_CFG_KEYS`」
   （`hj.count("for k in _PIPELINE_CFG_KEYS") >= 2`）：比验三个字面更有意义——它防的正是
   「手抄一份表、抄漏一个键」（注释里记着当年漏过 `aspect_ratio`）。

三条都改了实现无关的断言，没有一条是通过放宽容差或改断言数量变绿的。

---

## 八、验证

| 项 | 怎么验 | 结果 |
|---|---|---|
| 契约：门面符号 | AST 取原文件 41 个顶层符号，逐个查门面导出 | 40 / 40 不缺（1 个是 `__file__` 派生常量） |
| 契约：外部引用面 | 扫 407 个文件对 `board_video` 的属性访问，去噪后 33 个名字 | 缺 0 |
| 契约：`deps` 唯一性 | 扫全仓，六个名字在 `board_video` 包内的 import 点 | 6 / 6 **只在 `deps.py` 一份** |
| 受影响单测 | 22 项单跑（`board_video` 直接相关 19 + 3 条既有红） | 首次 19 ✓ / 3 ✗，修完 **22 项全绿** |
| 判据 | `scripts/check_layout.py` | R1 ✓55/55、R2–R5 ✓、R6 ✗（lanes.js 13803）、R7 队列 **5**、R8 **5**、R9 ✗**3/5**、R10 ✓0 hard + 4 soft、**R11 ✓0 hard** |
| 删除体检 | `selftest_safe_delete_guard` | 69 项全绿 |
| 全量回归 | `tests/run_all.py` | 287 项 / **280 通过 / 7 失败**（见下） |
| 两张流程图 | 重画后逐字核对端口、步号、子包名 | 端口 8799、16 个 Step、五个子包（见第十一节） |

#### 全量回归对照

| 轮次 | 项数 | 通过 | 失败 |
|---|---|---|---|
| P183 | 287 | 277 | 10 |
| P184b / P185b | 287 | 276 | 11 |
| P186 | 287 | 277 | 10 |
| **P187（本批）** | **287** | **280** | **7** |

本批实测 **287 项 / 280 通过 / 7 失败**（`logs/p187_runall.log`，末尾汇总行「汇总：280 通过，7 失败，
0 已知失败（共 287）」）。对照 P186（277 / 10）：

- **新增 0**：没有任何一项从绿变红。
- **消失 3**：`selftest_video_p1`、`selftest_video_theme_and_ref_fallback`、`selftest_writeback_impact`，
  就是第七节修的那三条。

剩下 7 项是 `outline_token_budget`、`grade_concat`、`model_manifest`、`p15_fallback`、`api`、
`canvas_writeback`、`p165_batch`（`parts=1249 total=1770`），都是**机器状态 / 外部服务相关**的历史项，
与 `board_video` 拆分、`deps` 收敛、判据补漏三件事无关：判断回归看「本轮比上轮多了谁」，
不是看总数。

---

## 九、没做的

1. **`generate.py` 的 994 行巨函数没切**。切函数体属行为不变的结构重排，风险高于切包，需单独一批。
2. **R6 / R9 两条红仍在**。R6 是 `static/lanes.js` 13803 行（排最后，99 条文本断言）；
   R9 是 provider_gen 13 处、handlers_jobs 15 处、handlers_lanes 6 处裸名打桩——
   这三个都要先做一次「收敛再拆」，`deps` 层的写法可直接复用。
3. **`runlock._safe_unlink` 与 `app_state.safe_unlink` 没有合并**（理由见第六节），
   留在台账里，等下一批处理 runlock 时一并评估。
4. **`selftest_grade_concat`**（「独立 CLI：没有 job_runtime 时不用可取消执行器」）与
   **`selftest_qc_timeout_resume`**（「无进展按 idle 判超时」，负载敏感）两条环境敏感断言仍未修：
   前者要显式从 `sys.modules` 摘掉 `job_runtime`，后者要换假时钟或放宽容差，属另一条线。
5. **`USAGE.md` 里的端口口径没动**：它通篇仍写 8765（那是老项目基线的端口），
   与本线在跑的 8799 不一致。改口径涉及几十处正文与示例命令，属文档批的活，
   不该混在拆包批里改一半。

## 十、下批建议

1. **先做 `provider_gen` 的收敛**（13 处跨模块副本 + 本模块全局 `_DEADLINE`×8 / `_ASYNC_CFG`×3），
   照 `deps` 的写法把 `_DEADLINE` / `_ASYNC_CFG` 收进一个模块，再按 provider 拆子包。
   它是队列里唯一「有全局状态要收敛」的文件，风险最高，趁 `deps` 这套手法还热着做。
2. **`handlers_jobs`（3346 行）**：15 处打桩风险集中在 `jobs×6` / `JOBS_DIR×5`，
   与 `handlers_lanes` 共享 `jobs` 模块——两件要一起做，否则先做的那个会给后做的制造新副本。
3. **`generate.py` 的巨函数**：先出「按阶段切 5 段、段间只通过参数与返回值通信」的方案，
   不直接改代码，等确认后再动。
4. **`USAGE.md` 端口统一（8765 → 8799）与步数口径（十二步 → 十六步归并成十二步）**：
   一次性把用户文档对到当前实现，另外单独说明「代码 16 个 Step / 文档 12 步」的归并关系。

## 十一、两张流程图重画（本批实际做了，不属于「没做」）

`docs/流程图_代码架构.png` 与 `docs/流程图_运行流程.png` 从 P180 起挂着没动，本批一并重画：

| 图 | 旧图的问题 | 新图 |
|---|---|---|
| 代码架构 | 标旧项目名、端口 8765、领域层十一格（与代码的十六步对不上） | 名称与外框重写，端口 **8799**，领域层按 `pipeline_steps.py` 的 16 个 Step 列全并注明「文档按 12 步归并讲述」，右下角补上已拆的五个子包（含 `deps` 收敛层） |
| 运行流程 | 标旧项目名、端口 8765、「十二步顺序执行」 | 端口改 8799，第三步改成十六步链路并在第五步标明「站位那步跑完即可渲染 staging-report」，第八步的「回到视频 / 合集两步」与当前步号对齐 |

两张图都用 PIL 直绘（不交给生成式模型），原因是**图里的每个字都要能对着代码核**：
生成模型会改写数字与项目名，正是旧图过期的成因。绘制脚本留在 `.tmp/`（不入库），
确需重画时按报告里的口径改文案即可。

底注都写了「层名与职责按 `docs/webapp目录规范.md` 整理，具体以仓库实测为准」，
避免图本身又变成一份会过期的第二事实源。
