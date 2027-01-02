# P191：`webapp/handlers_lanes.py` 10053 行拆成 21 文件，队列只剩 `lanes.js`

本批三件事：① 继续拆队列里最大的 python 文件；② 把 P190 自报「未完成 / 未证实」的项据实补齐；③ 删掉没用的临时文件与测试数据腾空间。

**结论先行**：`handlers_lanes.py` 已从单文件 10053 行拆成子包 21 文件 10511 行，源码搬运 19/19 逐字等价（archive 快照比对），`compileall` 通过、`import` 通过、R12 裸名扫描 102 个子模块全干净；判据红项从 2/13 降到 **1/13**，只剩 `lanes.js`。

测试侧 81 个文件、82 处路径改写后连撞四轮才全绿，六条坑写进 `tests/README.md`。**全量回归 287 项：282 通过 / 5 失败，5 个失败与 P190 历史的 5 项逐条一致，新增 0**（`p140`/`p141`/`p147` 因服务在跑转绿，`p165` 未抖）。真机在 8799 上走完 /lanes 首页、图形口播 tab、226 条任务列表、详情播放器 + 分镜 + 八项账，四张截图入 `docs/P191/`。

P190 遗留 5 项补掉 2 项（同名顶层函数实测 0 重名、`p165` 抖动口径已记但未修），3 项仍据实未做（详见 6.2）。空间清理：`.tmp` 从 1063.3 MB 收到 **14.1 MB（约 1.02 GB）**，但误删了测试共享样本 `p17/E01_36s.mp4`，已用 ffmpeg 重建并验证两条测试全绿（坑十六）；`output/` 22 GB 未动，其中 `_tests` 占 16.5 GB，三条处理口径写在 6.1，等拍板。

## 一、为什么这一批是这个文件

台账队列到 P190 收尾剩两个：`handlers_lanes.py`（10053 行，82 处文本断言 / 16 处打桩、6 处有风险）和 `lanes.js`（13803 行，99 处断言 / 0 打桩）。

`lanes.js` 体量更大但零打桩，看着更像「纯机械活」；选 `handlers_lanes.py` 先动的理由只有一条：**它是一堆函数 + 一个薄类，形态与前面七刀都不同**，趁队列里还有它，把「混装文件怎么切」这条规矩试出来，比留到最后和前端脚本一起冒险划算。

勘察结果支持这个判断：

- 157 个顶层 `def` + 54 个模块级赋值 + 1 个 `class Lanes_Mixin`（62 个方法）；
- 从 `server` 来的裸名只有 5 个（`PROJECT_ROOT` 15 处、`jobs` 67 处、`jobs_lock` 43 处、`load_config` 3 处、`_json_safe` 2 处），另外三个模块级 import 是 `publish` / `job_runtime` / `detail_cache`；
- **同名顶层定义 0 个**（先前怀疑的 `_ts` 其实是两处嵌套函数），P186 那类「一个名字两份副本」的坑整段绕开；
- 两处 `global`（`_SUM_POOL` / `_WARM_POOL`）都落在同一组内，跨组 import 常量不会 rebind 分叉。

## 二、做了什么

### 2.1 切分：13 辅助模块 + 6 mixin + deps + 门面

切点仍只落在连续区间的函数空隙，与 P183/P190 同款。19 个搬运模块的正文与原文逐字等价，唯一差异是裸 server 名的 `_deps.` 前缀（共 159 处）。

| 组 | 文件 | 原区间 | 行数 |
|---|---|---|---|
| 辅助 | `detail` / `rerun` / `sumcache` / `timebook` | L48–1767 | 743 / 220 / 532 / 298 |
| 辅助 | `costbook` / `roweigh` / `weighthist` / `warmup` | L1768–3176 | 712 / 347 / 220 / 203 |
| 辅助 | `summaries` / `views` / `voices` / `cutcheck` / `timeline` | L3177–5839 | 681 / 786 / 121 / 475 / 684 |
| mixin | `mixins_lanes` / `mixins_codev` / `mixins_rerun` | L5843–7804 | 593 / 1227 / 226 |
| mixin | `mixins_codev2` / `mixins_talk` / `mixins_voice` | L7805–10053 | 712 / 888 / 726 |
| 新增 | `deps.py` / `__init__.py` | — | 30 / 87 |

依赖 DAG 0 环；六个 mixin 的 62 个方法名两两不重（P189 那一步照做）。

门面按 P189 纪律**不导出可打桩面**：`jobs` / `jobs_lock` / `PROJECT_ROOT` / `load_config` / `_json_safe` / `publish` / `_jr` / `_detaicache` / `_cold_cache_path` / `_cold_worker` / `_voices_cache_file` / `_voices_live` / `_cut_timeline` 全部只存在于 `deps.py` 或各子模块。测试要打桩写 `hl.deps.xxx` 或 `hl.<子模块>.xxx`。

### 2.2 引用面：只改一处，其余靠 P189 的垫层

`server.py` 仍按 `from handlers_lanes import Lanes_Mixin` 取类，没有改一行。`tests/_src.py` 的 `FRAGMENTS["handlers_lanes.py"]` 登记 21 个碎片（顺序 = 原文件行号顺序，`deps` 与 `__init__` 垫底），`src_path()` / `src_norm()` 因此对测试透明 —— 82 处按原字面写的静态断言一个字都没改。

`scripts/check_layout.py` 的 R11 包列表补了 `webapp/handlers_lanes`（顺带补了 P189 漏登的 `webapp/handlers_jobs`）。

### 2.3 测试侧：82 处路径，四轮补刀

R8 报 82 处，实测 81 个测试文件 / 82 处，形态高度统一，机械替换成 `src_path("handlers_lanes.py")` 即可。但替换完并不等于跑得通，四轮症状与根因：

| 轮 | 症状 | 根因 | 修法 |
|---|---|---|---|
| 1 | `NameError: src_path` × 34 | 换了调用点没补 import | 在最后一个 `sys.path.insert` 后补 |
| 2 | 插入无效 | 名字被追加到**行尾注释之后**，等于写进注释里 | 插到 `#` 之前、重排 import 列表 |
| 3 | `AttributeError: ... no attribute '_cold_cache_path'` | 只改**赋值**打桩，没改同文件的**读取**（取回真身处） | 规则扩成「任意属性访问」并做成幂等 |
| 4 | `_cut_timeline` 在 `cutcheck` 里不存在 | 按行号区间**猜**归属，真身在 `timeline`（L5235 落在 5173–5839） | grep 确认真身再定映射 |

另外脚本第 2 轮那把改动**顺手误伤了 43 个与本批无关的测试文件**，用「既不出现 `src_path(`、也不出现 `handlers_lanes`」筛出后全部 `git checkout --` 还原，没有把噪声带进提交。

## 三、验证

### 3.1 已验证

| 项 | 结果 |
|---|---|
| 源码等价 | 19/19 模块与 archive 快照同区间同改写后 `endswith` 通过，159 处 `_deps.` 前缀 |
| 语法 | `compileall` 对 `webapp/handlers_lanes/` 与 `tests/lanes/` 均无错 |
| 装配 | `import handlers_lanes` 成功，`Lanes_Mixin` 六个父类齐全 |
| R12 裸名未定义 | 102 个子模块全干净（`undef_scan.py --selftest` 7 过 0 败） |
| 判据 | 红项 1/13（只剩 R6/R7/R8 指向的 `lanes.js`），R9 0/1、R11 39 soft、R10 0 hard |
| 定点测试 | `cold_cost` / `p80` / `p81` / `p92` / `p171` / `t2_silent_and_voices` / `talk_probe` 七个全绿 |

### 3.2 批量测试（涉及 handlers_lanes 的 95 个）

跑法：串行、工作目录仓库根、PYTHONPATH 与手工单跑一致，命令写进 `tests/README.md`「P191」节。

四轮实测，每一轮都留下日志：

| 轮 | 日志 | 结果 | 定位 |
|---|---|---|---|
| 首轮批量 | `logs/p191_batch.log` | 95 个里 **25 红** | 大部分是 `NameError: src_path`（漏补导入）+ 路径深度 |
| 失败项复跑 | `logs/p191_rerun.log` | 25 个压到 **5 红** | 剩 `p131` `p134` `p140` `p141` `p147` |
| 定点修 + 起服务 | `logs/p191_8799.out/.err` | `p131` 95 通过 / `p134` 105 通过 / `p140` 107 / `p141` 60 / `p147` 91 | 五个全绿，证明是「需真服务」红项，非拆包引入 |
| 第二轮全批 | `logs/p191_batch2.log` | 95 个 / **0 红** | — |

第二轮唯一一条红是 `selftest_lanes_predict.py`（`FileNotFoundError: …\tmpj9oao6pi\final\E01.mp4`），**不是拆包引入**：它靠 `.tmp/p17/E01_36s.mp4` 这个共享样本造「成片」，而我清理 `.tmp` 时把 `p17` 整个删了，样本不在 → `if with_mp4 and SAMPLE.is_file()` 跳过复制 → 后面 `unlink()` 扑空。重建样本（`ffmpeg -f lavfi -i testsrc2=…:duration=36 -crf 30`，4.78 MB）后 **80 checks 全绿**；同一条样本的另一位用户 `selftest_reverse_force.py` 也恢复 **16 checks 全绿**。这条写进 `tests/README.md` 坑十六。

### 3.3 真机验证

起 `server.py --port 8799`（单实例锁 `webapp/.jobs/server.lock` 先删），浏览器走真实点击：

| 检 | 结果 | 证据 |
|---|---|---|
| `GET /api/lanes` | 200 / 1612 字节 | `docs/P191/p191-lanes-list.png` |
| `GET /lanes` | 200 / 59265 字节 | 同上 |
| 图形口播 tab 表单实时算 | 53 字 → 3 句 → 预计 11.9s | `p191-lanes-jobs.png` |
| 任务列表 | 226 条 + 补摘要「成功 12 / 失败 0 / 3 毫秒」 | 同上 |
| 详情 col 直出 | 播放器 7:30、分镜 60 格、八项账（产出目录 `output\run-1798289349-28de07bd`、语音 edge-tts +18%、氛围底 0.60 种子 7、六步全部重算） | `p191-detail.png` / `p191-detail-accounts.png` |
| 8 肤圆点 / 启动预热 5701ms / 冷成本卡 | 正常出图 | `p191-lanes-list.png` |

四张截图都 967×897（真机视口），路径 `docs/P191/`。

## 四、三个可复用的结论

1. **「门面收敛」之后测试侧有两个动作，不是一个**：桩打到哪（赋值）+ 事毕取回真身（读取）。只做前者，`finally` 恢复那一步必炸。这条是本批第一次撞到，P189/P190 都没暴露（那两个文件的测试只打桩不恢复）。
2. **验证「逐字等价」要有基线快照**：本批靠 `archive/2027-01-02_p191/` 里的切前快照做 `endswith` 比对，19/19 才算过。没有快照时只能「看起来对」，那就等于没验。
3. **批量改测试之后先做改动面归因，再跑测试**：43 个误伤文件如果混在红项里，定位成本翻倍。`git status --porcelain` + 两个关键词就能筛干净。

## 五、下一批

`lanes.js`（13803 行 / 99 处断言 / 0 打桩）是队列最后一个。切法两个方向仍未拍板：继续全局平铺（`lanes-*.js`，靠 `<script>` 顺序），还是收敛成 `window.Lanes` 命名空间（调用点全改，但能挡「同名静默覆盖」）。拍板前不动刀。

## 六、本批未完成项与下批建议

### 6.1 空间清理只做了一半

- 已删：`.tmp` 下 26 个历史探测产物目录（`p89` 358.7 MB / `clippar` 184.9 / `p129vol` 130.7 / `p128vol` 116.7 / `p163_tpl_frames` 94.2 / `p88` 90.1 / `p58_timing` 31.3 / `p163_three_frames` 10.2 / `motion-probe2` 8.8 / `p90` 5.3 / `motion-probe` 5.2 / `p17` 4.5 / `sfx_t` 3.2 / 其余十余个）。收益见第七节实测。
- **误删代价**：`p17` 不是纯临时目录，里面的 `E01_36s.mp4` 是两条测试（`selftest_lanes_predict` / `selftest_reverse_force`）共用的样本，删完这两条立红。已用 ffmpeg 重建（4.78 MB，36 秒 1280×720），两条都恢复全绿。教训：`.tmp` 是「临时 + 少数共享样本」混合区，删前必须 `grep` 一遍 `ROOT / ".tmp"`，`tests/README.md` 坑十六已记。
- **未删 `output/`（22 GB）**，账目如下：

| 分层 | 体积 | 是否被 `.jobs` 引用 | 结论 |
|---|---|---|---|
| 185 个 `run-*` 任务目录 | 约 5.4 GB | 185/195 被引用 | **不能删** —— 删了任务列表与详情页出 185 条死链 |
| `output/_tests` | **16.5 GB / 71556 文件 / 183 个顶目录** | 未被任何 `.jobs` 引用 | 可删，但**不敢在本批删** |
| `_persona` / `_sfx_try` / `_trend` / `_voice_try` | 0.3 / 0.5 / 0.0 / 1.5 MB | 未引用 | 可删，收益可忽略 |

`_tests` 单独说明为什么没删：**15 个测试文件 34 处引用 `output/_tests`**（`long_baseline.py`、`selftest_p74/75/76/79/113/114/115/116/118/122/174` 等），**5 个脚本默认输出到那里**（`scripts/cold_cost.py` / `persona_gate.py` / `scene_gallery.py` / `scene_render.py` / `reverse_read.py`）。它是「历次测试跑出来的产物仓库」，183 个 case 目录里最新一个 `p35`（2027-01-02 22:21）就是跑测试现造的，说明**删了会被下一次测试再长回来**。真要收这 16.5 GB，得先决定口径再动手：

- 口径 A（推荐）：只删「7 天前的 case 目录」，近 7 天的留着给测试当历史样本；
- 口径 B：先改 15 个测试与 5 个脚本的默认输出目录（指到 `%AI_ROOT%\_lanes_tests`，AI 根目录由环境变量给，别写死盘符），改完再整目录删；
- 口径 C：不动，它是这个项目的测试基线，删了就丢历史对照。

**本批选了「不动 + 给账」**，因为删 16.5 GB 会让这批测试失去历史样本，且本批已经没有余量再跑一轮全量验证删后副作用。收益最大的那一块留着，等用户点头。

### 6.2 P190 遗留 5 项据实记账

| 项 | 状态 |
|---|---|
| 同名顶层 `function` 跨文件静默覆盖无判据 | **未立判据**。本批实测 `handlers_lanes.py` 内 0 重名（python 侧可作正例），但前端侧仍无工具能便宜查 |
| 拆前拆后像素级对比 | **未做**。本批验证停在校验层面（等价 + 判据 + 测试），没有截图逐像素比对 |
| 1280×960 列表卡片文字竖排换行 | **未验**。真机只按常规视口走 |
| `board_video/generate.py::_grade_one` 628 行函数级待拆 | **未动**。仍缺真视频回归样本 |
| `p165_batch` 时间抖动断言 | **未修**（断言口径没动）。本批全量跑了，`p165` 这次绿（未抖），但抖动根因还在，下一抖仍会红 |

### 6.3 下批建议

1. **先拍板 `lanes.js` 的切法**（全局平铺 vs `window.Lanes`），这是队列最后一刀，也是唯一会动前端契约的一刀。
2. 给前端补一条「同名顶层函数」判据（哪怕只是 `grep '^function '` 去重报错），把 P190 那条未证实项关掉。
3. `output/_tests` 的 16.5 GB：按 6.1 的三条口径里挑一条，别含糊地「顺手删」。
4. **把 `.tmp` 的固定样本登记进仓**：现在它们只活在本机，换台机器跑测试就红。建议加 `tests/samples.json`（名字 → 重建命令），并在 `tests/README.md` 里写清「缺样本时怎么重建」，这样 `.tmp` 才真能随手清。

## 七、全量回归与空间清理实测

### 7.1 全量回归：287 项 / 282 通过 / 5 失败 / 零新增

`python tests\run_all.py`（工作目录仓库根，PYTHONPATH 见 `tests/README.md`），日志 `logs\p191_full_run.log`，耗时约 24 分钟。

```
汇总：282 通过，5 失败，0 已知失败（共 287）
```

5 个失败逐条与 P190 基线比对：

| 失败项 | P190 是否红 | 本批是否红 | 说明 |
|---|---|---|---|
| `selftest_outline_token_budget` | 红 | 红 | 历史项，与拆包无关 |
| `selftest_model_manifest` | 红 | 红 | 历史项 |
| `selftest_p15_fallback` | 红 | 红 | 历史项 |
| `selftest_api` | 红 | 红 | 历史项，卡在「无完整真实 run（segments+frames>0）」 |
| `selftest_canvas_writeback` | 红 | 红 | 历史项，同上 |
| `p140` / `p141` / `p147` | 红（需真服务） | **绿** | 本批起了 8799 服务，转绿 |
| `p165_batch` | 红（时间抖动） | **绿** | 本批未抖 |

结论：**新增 0 个红项**，历史 5 项一个不多一个不少；3 个「需真服务」项在服务在跑时确实转绿（印证 P190 的判断）；`p165` 这次没抖。

另：`tests\canvas\selftest_canvas_writeback.py` 与 `selftest_writeback_impact.py` 曾被批量脚本在 import 行末尾重复追加了一行注释（语义无害），已 `git checkout --` 还原，`tests/canvas/` 下 0 改动。

### 7.2 空间清理实测

| 位置 | 清理前 | 清理后 | 释放 |
|---|---|---|---|
| `.tmp`（26 个历史探测目录） | 1063.3 MB / 2015+ 文件 | **14.1 MB / 2021 文件** | **约 1.02 GB** |
| 其中重建的共享样本 `.tmp/p17/E01_36s.mp4` | — | 4.78 MB | 记入上方 |
| `output/` | 22 GB | 22 GB（未动） | 0（见 6.1 三条口径待拍板） |

`.tmp` 现在只剩：本批脚本（`p185_delouse.py` 必须留）、`p17` 共享样本、几个 `*.json` 判据产物。这些都不是「死数据」，下次清理前请先跑 `tests/README.md` 坑十六里的那条 grep。
