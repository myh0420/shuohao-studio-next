# shuohao-studio-next 集成文档

> **本文的时间边界：2026-11-26。** 记录 Phase 1–6（十视图圣经卡 → 分镜集成、跨 run 资产复用、质量门、修复端、报告面板等）的设计与改动清单。
>
> **此后的一切改动不在这里**：日常怎么用看 [USAGE.md](USAGE.md)（含 `/lanes` 支路工作台整章）；每批改动「量到什么、改了什么、验到什么」看 [docs/README.md](docs/README.md) 索引的 `P*` 报告；要判「现在的代码到底是什么样」，以代码与 `docs/` 里最近的批次报告为准。
>
> 原文措辞保留，不追平现状——把它当「当时为什么这么设计」的档案读，不要当现行接口说明。

## 架构总览

```
character-refs (角色资产)          novel-storyboard (分镜编排)        character-qc (漂移检测)
        │                                  │                              │
   输入: 角色描述                    输入: 剧本 + 角色              输入: 分镜 + 生成帧
        ↓                                  ↓                              ↓
   asset.json + 十视图              storyboard.json                逐帧比对圣经卡
   (ten-view.v<N>.png)               (segments + cuts)              (VLM API / 本地)
        │                                  │                              │
        └──────────→ 参考图注入 ←─────────┘                              │
                    (--char-refs 路径)                                   │
                                         └──────────────────────────────┘
                                                   ↓
                                          报告: pass/warn/fail + 证据
```

## 改动清单

### Phase 1: 十视图圣经卡 + 分镜集成

**character-refs 技能** (`skills/character-refs/`)

| 文件 | 改动 |
|------|------|
| `references/ten-view-prompt.md` | **新增** — 十视图提示词规范（左脸特写 + 中三身站姿 + 右六格表情 + 底部元素拆解带） |
| `scripts/looks.mjs` | 补全 A~J 10 家族 47 个画风预设；NEG 分类；`mk()` 助手批量生成 |
| `scripts/core.mjs` | `RATIOS` 加 21:9/21:13/21:14；`VIEWS` 注册 `ten-view`（tier 5, bible 类型）；`buildPrompt` 加 ten-view 分支；gates 跳过 bible 卡的纯白校验 |
| `scripts/selftest.mjs` | 修 3 处过时断言（oil-painting 名冲突、QWEN_SIZES 尺寸、4:5 对齐校验） |

**novel-storyboard 技能** (`skills/novel-storyboard/`)

| 文件 | 改动 |
|------|------|
| `scripts/novel-storyboard.mjs` | 新增 `loadCharRefs(dir)` 扫描函数；`seedancePrompt` 加 `charRefs` 参数，检测到 tenview 时注入圣经卡；`exportPack` 透传 charRefs/charRefsRoot；`gateReport` 加第 19 道 `char-refs` 门；`renderHtml` 批次单加 `tvChips`；`loadCtx` 解析 `--char-refs` |
| `scripts/selftest.mjs` | 门数断言 18→19；徽章字符串 18/18→19/19（zh + en） |
| `SKILL.md` | 5 处同步：门数、Step 0/3 命令、质量门描述、第 19 门说明 |
| `references/storyboard-pass.md` | 新增"身份圣经卡"小节 |

### Phase 2: 漂移检测技能

**新建 `skills/character-qc/`**

| 文件 | 说明 |
|------|------|
| `SKILL.md` | 技能说明文档 |
| `scripts/core.mjs` | 八维度漂移模型 + 阈值逻辑 + 圣经卡加载器（复用 same pattern as storyboard） |
| `scripts/backends.mjs` | 双做后端：视觉 API（主力）+ OmniStudio 本地（兜底） |
| `scripts/character-qc.mjs` | CLI 入口：`dims` / `check` / `scan` / `report` |
| `scripts/selftest.mjs` | 30 项自测 |
| `references/drift-dimensions.md` | 八维度详细说明 |
| `config.local.json` | 后端配置（不进版本库） |

### Phase 3: 无限画布（独立新品）

**新建 `apps/canvas/`**

| 文件 | 说明 |
|------|------|
| `src/canvas-core.js` | 框架无关画布引擎（坐标变换、命中测试、图构建） |
| `src/main.js` | 浏览器版入口（左侧栏 + 画布 + 右侧检视器） |
| `src/sample-data.js` | 《尘镜归墟》演示数据 |
| `index.html` | 免构建浏览器入口 |
| `electrobun/app/window.tsx` | Electrobun + React 19 桌面壳（源码齐备，需 Bun 构建） |
| `electrobun/electrobun.config.json` | 桌面应用配置 |
| `selftest.mjs` | 画布引擎单测（坐标变换、命中测试、图构建） |
| `README.md` | 使用说明 |

### Phase 4: 故障转移（配置页可编排）+ 免 key 引擎进链

**背景**：`get_fallback_chain()`（webapp/server.py）早已支持按 `config/models.json` 的 `failover.<type>_order` 派生/显式故障转移链，但配置页只能写 `defaults.<type>_profile`（选主模型），无法开关或排序故障转移；且 `provider_gen.py` 的 key 池闸门会把 `comfyui_local` 这类真·无 key 引擎在 fallback 时跳过。Phase 4 把"开关 + 优先级排序"从代码暴露成配置页控件，并让免 key 引擎真正进链。

**后端** (`webapp/server.py`)

| 文件 | 改动 |
|------|------|
| `webapp/server.py` | `GET /api/models` 现额外返回 `failover` 当前配置（供前端渲染） |
| `webapp/server.py` | 新增 `POST /api/models/failover`：接收 `{ enabled, llm_order, image_order, video_order }`，写入 `config/models.json` 的 `failover` 块；写入时自动剔除不存在 / 不支持该类型的 profile 名 |

**前端** (`webapp/static/index.html`)

| 文件 | 改动 |
|------|------|
| `webapp/static/index.html` | 「模型选择」卡片下方新增「🔀 故障转移（主模型异常自动切换）」卡片：总开关（默认开）+ 对话/图片/视频三类可拖拽 ▲▼ 排序列表 + 恢复自动 + 保存按钮 |
| `webapp/static/index.html` | `loadModels` 现读取 `failover` 字段并渲染卡片；`switchModel` 旁新增 `renderFailover` / `saveFailover` / `moveFailover` / `removeFailover` / `addFailover` / `resetFailover` 函数 |

**出图/出视频引擎** (`scripts/provider_gen.py`)

| 文件 | 改动 |
|------|------|
| `scripts/provider_gen.py` | 新增模块级常量 `KEYLESS_PROVIDERS = ("media-gateway", "comfyui_local")` |
| `scripts/provider_gen.py` | 主 profile 闸门：原仅豁免 `media-gateway`，现改为 `_prov in KEYLESS_PROVIDERS`，无 key 时给占位池放行（空 credentials 也构建 adapter） |
| `scripts/provider_gen.py` | fallback 闸门：同理从"仅 media-gateway"扩到 `KEYLESS_PROVIDERS`，排在顺序里的 `comfyui_local` 不再被 `[fallback] 跳过（无可用 key）` |

**文档对齐**

| 文件 | 改动 |
|------|------|
| `USAGE.md` | 「多模型配置中心」新增「故障转移（配置页可编排）」小节 + 修正故障转移链注记（显式 order 可含免 key 引擎） |
| `scripts/README.md` | 修正 `comfyui_local` 视频能力 `✗→✓`；新增「免 key 引擎可直接进故障转移链」段落 |

### Phase 5: 看门狗「真终止」修复（卡死任务不再假死空转）

**背景**：早期看门狗（webapp/server.py 每 60s 巡检）发现"45 分钟无任何进度"时，只把任务 `status` 改成 `error` 就 `continue`，**不杀 worker 线程、也不杀它正在跑的 `subprocess`**。后果：任务列表显示"失败"，但底层 pipeline 子进程（如 `free-llm-gateway` / 本机 8787）仍在持续调用外部 API——典型案例 `680307e7` 被标 error 后，worker 仍反复请求 Free LLM 网关长达 40+ 分钟。

**修复** (`webapp/server.py`)

| 文件 | 改动 |
|------|------|
| `webapp/server.py` | `run()` 闭包：每步开头检查取消标志 `_cancel`；`subprocess.run` 改为 `subprocess.Popen`，把子进程句柄挂到 `job["_proc"]`（不落盘，避免 JSON 序列化报错）；超时分支 `proc.kill()` 回收 |
| `webapp/server.py` | 看门狗卡死分支：现设 `job["_cancel"]=True` 并 `terminate()`/`kill()` 当前卡住的子进程（即正在对外部 API 的调用），错误文案从"终止记录"改为"强制终止运行" |
| `webapp/server.py` | `run_job` 收尾护栏：已被看门狗判 `_stalled` 的任务保持 `error`，不会被 worker 收尾逻辑覆盖成 `done`/`cancelled` |

**文档对齐**

| 文件 | 改动 |
|------|------|
| `USAGE.md` | 「13.5 任务不再永久卡在『运行中』（看门狗）」章节：补充"强制终止运行中的子进程"，并新增「看门狗真终止修复」注记（含 `680307e7` 案例与三处修复点） |

### Phase 6: ④ 质量门与运行态修复（webapp/server.py）+ 桌面启动健壮性（electron/main.js）

**背景（2026-11-05，实战踩坑）**：跑「⑤ 剧本」单步时接连暴露三类问题——① ⑤剧本校验只查了时长，把角色引用/爽点认领/场景对账整块静默跳过；② ④（及②/③）LLM 填充期间 UI 顶栏一直显示「启动中…」，其实 LLM 在反复调用；③ 改了 server.py 重启桌面后修复不生效——根因是 electron 复用已有 8765 服务但不持有其句柄，关窗时杀不掉它，下次启动又复用旧代码；且 `startServer()` 用 PATH 上的 Python 3.14（从未验证可起 server.py）。

**修复**

| 文件 | 改动 |
|------|------|
| `webapp/server.py` | `_script_validate()` 增 `outline_file=None, art_file=None`，文件存在时追加 `--outline`/`--art`；④时长闭环调用与最终 `run("⑤剧本校验")` 均补传，使角色引用 / 爽点逐集认领 / 场景·光照·道具对账真正执行（`strict=False`，非 0 退出记 warn △、不判失败） |
| `webapp/server.py` | ④/②/③ LLM 填充**调用前**先 `steps.append({"status":"running", ...})` 并 `_notify()`，完成后翻 `ok`/`warn`——修复填充期间顶栏误报「启动中…」（顺带重构一处把时间闭环误塞进 `else` 失败分支 + 重复 `else:` 的语法/逻辑错） |
| `webapp/electron/main.js` | 新增 `findListenerPid(port)`；复用分支 `reusedServerPid = await findListenerPid(PORT)` 记下被复用进程，`killServer()` 一并清理 `serverProc` 与 `reusedServerPid`（去重后逐一 `taskkill /T /F`）——关桌面真正释放 8765，重开拉全新代码 |
| `webapp/electron/main.js` | `startServer()` 优先用已验证的 `<本地 Python 3.13 解释器（路径因机而异，运行时从环境变量/本地配置读取）>`（`fs.existsSync` 判定），否则退回 PATH 的 `python`/`python3`——避免 3.14 起不来导致 40s 超时 |
| `webapp/electron/main.js` | 控制台日志加 `INSTANCE_TAG = 项目名@主进程PID#随机SID` + 角色频道 `[MAIN]/[SERVER]/[REUSE]/[RENDERER]`；server.py 子进程输出实时带 `[SERVER pid=xxx]` 标签；启动打印频道图例与日志文件路径 `<repo-root>/../.electron-logs\run-<ts>.log`；窗口标题改为 `Shuohao Studio · <项目名>` |
| `webapp/static/index.html` | 任务列表勾选状态独立保存到 `_selectedJobIds` Set、重绘时按任务 id 恢复；新增 `jobsListSignature()`，2s 轮询在列表数据未变化时跳过 `innerHTML` 重建——修复「点全选/单个复选框后秒变未选中、删除选中按钮随即被禁用」；再加 `_jobsInteractUntil` 交互保护（列表内 pointerdown/change 后 1.2s 冻结重绘，避免点击被 DOM 替换打断）与 `scrollTop` 保存/恢复；删除/清空成功后同步清理 Set |
| `webapp/static/index.html` | 任务页布局：`switchPage('jobs')` 给 `.content` 加 `.jobs-mode`（flex 列 + `overflow:hidden`），`#page-jobs.active` 撑满剩余高度；`#jobsToolbar` 常驻（sticky 兜底 + 底色/分隔线），`#jobsList` 独占剩余高度 `overflow-y:auto` + 暗色细滚动条——操作行不随列表滚动，滚到任意行都能点全选/删除/清空/刷新 |
| `webapp/static/index.html` | 常驻操作行补「🚀 新建任务」按钮（`switchPage('newjob')`）。考证会话记录：列表页工具栏最早（2026-10-22 20:49）只有「🔄 刷新」，10-24 加「全选/删除选中/清空」，**从未有过新建按钮**，并非被删除；原入口一直在左侧导航与概览页「快速开始」卡片。i18n 字典已含该文案，无需改动 |
| 单集时长改秒（全链路） | `index.html` 控件 `id=duration`（分钟）→ `id=episodeSeconds`（秒，默认 120），新增 `default_episode_seconds` 为唯一真相源并保留 `default_duration`（分钟）兼容字段；`server.py` 新增 `_episode_seconds()` 统一解析优先级、①大纲 prompt/`params` 写秒+分钟双字段、上传 outline 时写回 `params`、⑤剧本 `_target` 直接取秒（修复旧代码读根级 `minutesPerEpisode` 恒回退的 BUG）、白名单/config 默认值同步；`novel-script.mjs` seed 优先读 `secondsPerEpisode`；`i18n.js`、任务详情、脚本预览命令同步；`run-full-pipeline.ps1/.sh` 新增 `-EpisodeSeconds`/`--episode-seconds`（秒），旧 `-Duration`/`--duration`（分钟）自动 ×60 兼容，ps1 末尾耗时变量改名 `$Elapsed` 避免覆盖参数 |

**2026-11-06 续修：任务列表 / 报告入口**

| 文件 | 改动 |
|------|------|
| `webapp/server.py` | 新增模块级 `_job_output_flags(rel)`，检查 `report.html` / `storyboard/storyboard-report.html` / `frames/episodes.html` 是否真实存在，`/api/jobs` 与 `/api/job/<id>` 一并下发 `output_name` + 三个 `*_ready`；`/api/job/<id>` 补 `output` 别名（磁盘只有 `output_rel`）——此前详情弹窗的「产出目录」显示 `—`、报告/合集按钮整块不渲染 |
| `webapp/static/index.html` | 新增 `outRelClean/outputHref/outputLink`，把 Windows 反斜杠路径统一成正斜杠 + 逐段编码，列表/详情/向导/概览/完成卡片全部改走它；`*_ready=false` 显示禁用「（未生成）」而不是点开 404；列表卡片显示 `📁 run-xxx · 同目录第 N 次运行`，`#jobsHint` 汇总共用目录并解释「任务数 > 文件夹数」；轮询连续 2 次失败显示「8765 未响应」红字提示；顺带修 `regenEp` 把 `output\run-xxx` 塞进 JS 字符串导致 `\r` 转义的隐患 |
| `webapp/electron/main.js` | `routeWindowOpen()/openAuxWindow()/closeAuxWindows()`：站内 `target="_blank"` 不再一律 deny，改为开独立报告子窗口（子窗口外链仍走系统浏览器），关主窗口时一并关闭；日志新增 `[AUX]` 频道 |
| `README.md` / `USAGE.md` | 功能速览、故障排查（报告点不开 / 任务数≠文件夹数 / 详情无报告按钮）、六步向导「共用 run 目录」、桌面版「报告子窗口 + 服务掉线提示」同步 |

**2026-11-06 续修 2：主任务 / 子任务层级 + SQLite 镜像修复**

| 文件 | 改动 |
|------|------|
| `webapp/jobdb.py` | `jobs` 表加 `parent_id`/`run_kind`/`stage_plan` 三列 + 老库 `ALTER TABLE` 逐列补列；`upsert_job()` 同步写三列。**修两个真 bug**：① `idx_jobs_parent(parent_id)` 原先写在 `_SCHEMA` 里、早于补列执行，`executescript` 抛 `no such column: parent_id` 使 `JobDB.ok=False`、之后所有 SQLite 写入被静默吞掉 → 索引移到补列之后逐个容错创建；② `delete_job()` 对 `jobs` 表误用 `WHERE job_id=?`（主键是 `id`），删任务只删 JSON、SQLite 留残影 → 改用 `id=?` |
| `webapp/server.py` | 模块级 `_job_tree_meta/_looks_like_stage_run/_same_output/_resolve_parent/_reparent_children/_backfill_job_tree`；`/api/run` 新任务按产出目录判定父子，历史任务启动时幂等回填；`/api/jobs` 下发 `parent_id/run_kind/stage_plan/child_count`，`/api/job/<id>` 下发 `parent`/`children`；单删与批量删除都调用 `_reparent_children()` 并同步删 SQLite；`_load_jobs()` 末尾把 JSON 全量 upsert 进 SQLite 镜像（补回历史丢写的层级）。顺带修 `FALLBACK_COOLDOWN_SEC` 被上一行注释吞掉、看门狗引用时 `NameError` 的隐患 |
| `webapp/static/index.html` | 新增 `STAGE_LABEL/runKindLabel/stagePlanLabel/jobCardHtml/toggleJobChildren`，`renderJobs()` 改为主任务分组 + 子任务缩进 + 折叠（只切 display，保留 DOM 以免清掉勾选）；签名纳入层级字段；详情弹窗新增 `#detailTreeBox`（`jobTreeBlock()`，主/子徽标、父子跳转、共享报告说明），实时刷新同步更新；概览最近任务也加徽标；`#jobsHint` 改为主/子分组说明 |
| `README.md` / `USAGE.md` | 功能速览、故障排查（任务数≠文件夹数 / 报告详情相同 / SQLite 写入不生效）、六步向导、新增「主任务 / 子任务层级 与 任务存储」章节 |

**2026-11-06 续修 3：单集重跑后台化 + 切镜长度 / 同框拆解修复**

背景：用户反馈 ① 任务详情里「▶ 第N集」单集重跑点击后无反应、也看不到执行进度；② 设定「每段10秒」时期望段内自动切成 2–5 秒的多镜，结果变成「每段10秒=1切」，质量门还提示「每个分镜 2–5 秒——E01-01#1 10 秒…」；③ 质量门「单个分镜同框 ≤ 3 人，超了必须带拆解说明」列出 4 处同框 4 人却没有任何拆解说明，质疑是疏漏。

| 文件 | 改动 |
|------|------|
| `webapp/server.py` | `_handle_regen_episode()` 由同步阻塞改为**后台线程任务**：先做同步预检（缺 board/staging/script/outline/cast/art/llm_spec → 400），随后建 job 记录（stage_plan=[⑦分镜,⑨视频,⑪合集]、按产出目录挂父任务），HTTP 立即返回 `{"ok":true,"id":jid}`，worker 线程实时把步骤写入 `job.steps` 并落库；前端轮询任务列表/详情即可看到进度。切镜长度修正：`_assemble_episode()` 单切锁定 `cut_target=max(2,min(int(seg_sec),5))`（此前把段长当单切长）、`_assign_seconds(...,hi=cut_target)`、`_group_segments(max_sec=min(int(seg_sec),15),max_cuts=5)`；`_fix_cut()` 回写 `note` 字段（此前丢弃）；`_creative_prompt()` 新增 `note` 字段要求（>3 人必填、否则空串）；`_assemble_episode()` 对 `characters>3` 且无 note 的 cut 自动合成「同框N人拆解：…」说明 |
| `webapp/static/index.html` | `regenEp(output,episode,btn,parentJid)` 改为 POST 带 `parent_jid`（按钮 onclick 传入 `job.id`），成功后不再卡「✓ 已完成」，改提示「已提交后台重跑，进度见任务列表」并 `refreshJobs()`；`toast` 类型 `ok` |
| `output/run-1793875924/storyboard/board.json` | 对 4 个历史同框 4 人 cut（E06-09#1 / E07-01#1 / E07-09#1 / E10-09#1）确定性补 `note`（备份 `board.json.bak-crowd-20261106105606`）；`storyboard-report.html` 与 `report.html` 用同命令重渲染同步 |
| `README.md` / `USAGE.md` | 本表 + 单集重跑、切镜长度语义、同框拆解说明同步 |

**2026-11-06 续修 4：⑤剧本校验 4 类违规 + dialogue-fit 通用化根因修复**

背景：用户点名的不是「盖掉当前一本小说的问题」，而是「未来任何小说导入都会复现」的根因——⑤剧本校验的 4 处违规（钩子具象前 3 拍 / 爽点逐集认领 / 角色引用对账 / 场景光照道具对账）以及分镜质量门「台词装不进分镜（dialogue-fit）」。过去只能手动调短台词或放宽阈值，治标不治本。本次改为**流水线确定性自愈 + 门限语义修正**，对一切小说通用。

| 文件 | 改动 |
|------|------|
| `webapp/server.py` | `_assign_seconds(n,T,dlg,hi=5,dialogue_ceiling=10)` 重写：带台词的 cut 秒数上限从硬卡 `hi=5` 改为「装得下」——`d≤hi` 守 5 秒、`d>hi` 放宽到 `min(dialogue_ceiling=10, ceil(d+0.3))`，纯画面 cut 仍守 2–5 秒。这是 dialogue-fit 100% 失败的真正根因（旧逻辑把长台词 cut 硬压进 5 秒，台词字数算出来 7–10 秒装不下）。 |
| `webapp/server.py` | `_fix_script_gates(script, outline_file, art_file)` 扩展为**跨文件对账自愈**（⑤剧本校验前自动跑）：**beats-claimed** 把 outline.beats 里该集要求的爽点 `type` 自动并入 `ep.beatsClaimed`；**refs-characters** scene.characters 只保留 outline 登记角色、未登记说话人改标 `VO`；**refs-scenes** 剧本用到的 `lighting` 状态补登进 `art.scenes[].lighting`（带英文 prompt）、未登记 `props` 从 scene 引用移除、`art.json` 改写落盘；**hook-open** 若 `pos>hookWindow` 把 `hookBeat` 拨回 `[1,1]`。返回修复说明列表供步进日志。两处调用点（~4726 / ~4761）传入 `outline_file`/`art_file`。 |
| `skills/novel-script/scripts/novel-script.mjs` | hook-open 文案纠错（162 / 234 行）：「全集第 N 拍」→「本集第 N 拍」，`hookBeat` 本就按**本集内**拍序算 `pos`，旧文案误导。 |
| `skills/novel-storyboard/scripts/novel-storyboard.mjs` | cut-length 门豁免长台词 cut（626–628 行，`DIALOGUE_CEILING=10`）：cut 的 beats 区间含 `line` 时把该 cut 上限从 `maxCutSeconds=5` 放宽到 `min(10, max(5, ceil(dlg+0.3)))`，纯画面 cut 仍守 2–5 秒。与 `_assign_seconds` 的放宽语义对齐。 |

验证：`py_compile server.py` 通过；`_fix_script_gates` 在临时副本（`_fixtest/`，不污染真实 run）实测 **58 条修复**（10 集爽点全补认领、所有用到光照补登 art.json、未登记道具清除、ep9/ep10 晚钩子拨回早拍），复测 `novel-script validate` 仅剩 2 项无关内容瑕疵；单测 `_assign_seconds` 用真实违规秒数 `[9.1,9.8,7.8,5.8,5.8,5.7]+[0]*14` → 长台词 cut 拿到 10/10/9/7/7/6 秒（装得下）、纯画面 cut 守 2–5 秒，dialogue-fit 与切镜门豁免全 OK；`node --check` 两个 mjs 均通过；8765 旧 listener（PID 20460）已停、新进程（PID 26736）已起并确认加载新代码（server.py mtime 13:19 < 进程 start 13:22）。

**2026-11-06 续修 5：道具生成链路补全 + 群演成员表（mob sheet，通用根因修复）**

背景：用户提出三类**通用**问题（非单任务）：①道具不生成；②群演无十视图是否要生成道具；③群演「一个模子刻出来」一眼假。根因确认：① ④a 美术填充步 `_fill_art_scenes` 只遍历 `scenes`、不处理 `props[].image.prompt` → ④b 遇空 prompt 静默跳过 → 道具 0 张（与续修 4 无关）；② 群演本就是群体（mob），不需要十视图，需要的是「成员表」而非道具；③ 群演资产只有 1 张 `front-full`，`agnes_keyframes.py::pick_char_ref` 对群演每次都返回同一张 → 同场群演脸全同。

| 文件 | 改动 |
|------|------|
| `webapp/server.py` | `_fill_art_scenes` 增加 **props 填充循环**：逐件补 `summary/scale/anchors/states/image.prompt`（纯英文 + 尺度短语 + 白底禁手），④b 才能出图。 |
| `webapp/server.py` | `_generate_outline_agnes` 大纲提示词加 `props[]` 段（id/name/function/beatIds/firstEp）+ `episodes.propIds` 引用要求 → 未来小说大纲自带道具，`novel-art seed` 预填骨架。 |
| `webapp/server.py` | `_fix_script_gates` refs-scenes：剧本引用未登记道具时**自动补登**进 `art.json`（同向光照对账），不再移除引用。 |
| `webapp/server.py` | 新增 `_gen_mob_members(cast_dir, char_name, asset_path, mjs, agnes_pool, env, run_fn, cfg, steps, notify)`：群体角色⑥步不画十视图，改生成 N 个（`config.mob_members` 默认 6）面貌各异、同款服制的成员定妆图 `member-01..N.v1.png`，登记进 `asset.json` 的 `views`；重启续跑已齐则跳过；缺失成员补跑。 |
| `skills/character-refs/scripts/agnes_keyframes.py` | `pick_char_ref(m, size, key=None)`：群演按镜头 `key` 哈希轮选不同 `member-*` 参考图（解决跨镜头同脸）；新增 `_is_mob(m)` 判定（有 `member-*` 视图或 `intake.group`）。 |
| `skills/character-refs/scripts/agnes_keyframes.py` | 逐 cut 循环：检测 `has_mob`，向出图提示词注入「背景人群由多名面貌/年龄/身材各异的群众组成，切勿多人共用同一张脸」避免同脸；`pick_char_ref` 传入 `key`。 |

验证：`py_compile` 两文件通过；本地逻辑单测（无 API）：① `pick_char_ref` 对 8 个不同镜头 key 返回 ≥2 种 member（变化生效）、非群演正确回退 `front-full`；② `_gen_mob_members` 用桩生成器注册 6 个 `member-*` 视图+png、重跑正确跳过。真实出图（⑥成员图 / ④b 道具图）复用既有 `gen` 路径，需联网 key，未在本轮实跑（用户已取消 8765 后台、E 盘近满）。

**2026-11-06 续修 6：群演成员表缩成单张 contact sheet（通用，参考图额度优化）**

背景：用户指出「传入的参考图数量是有限的，尽量减少参考图的数量，这个就缩到一张图里比较好」。查证硬上限：`skills/character-refs/scripts/models.mjs::qwenWorkflow` 只接 `image1..image3`（**最多 3 张**参考图）。续修 5 的方案虽只轮选 1 张喂给关键帧，但资产里登记了 N 个 `member-*` 视图、磁盘留 N 张分图，任何「遍历该角色全部视图」的下游都会撑爆额度。本次把群演资产真正收敛成 **1 张**，与十视图本来就是单张 `ten-view.vX.png` 的设计思路对齐。

| 文件 | 改动 |
|------|------|
| `webapp/server.py` | 新增 `_fit_contain(im,cw,ch)`、`_compose_mob_sheet(member_paths,sheet_path,n)`：用 PIL 把 N 张成员图等比 contain 贴到白底、按网格拼成一张带 1..N 编号条的 `mob-sheet.v1.png`（n>4 用 3 列、否则 2 列；6 人 1136×1022、4 人 762×1022）。两个 helper 各自 `from PIL import Image`（模块级无 Image，独立函数必须自导入）。 |
| `webapp/server.py` | `_gen_mob_members` 生成 N 张分图后**合成单张 → 删除全部分图 → 只登记 `mob-sheet` 一个视图 + `mob.sheetCount=N`**，并清掉历史 run 遗留的 `member-*` 视图（否则悬空引用且额度不降）。顺带修了 `if fn not in views` 拿文件名当视图 key 判断、导致重复登记的 bug。PIL 不可用则兜底退回旧 `member-*` 逻辑。 |
| `webapp/server.py` | 续跑判定改为「`mob-sheet` 存在 + 视图已登记 + `mob.sheetCount` 与当前 `config.mob_members` 一致」才跳过；只改人数配置会自动删旧表重拼（`sheetCount=0` 的历史 sheet 按当前配置信任）。 |
| `webapp/server.py` | ⑥ `is_group` 分支文案与注释同步：明确「参考图硬上限 3 张、群演只占 1 张」。 |
| `skills/character-refs/scripts/agnes_keyframes.py` | `_is_mob` 增加识别 `mob-sheet` 视图。 |
| `skills/character-refs/scripts/agnes_keyframes.py` | `pick_char_ref` 返回类型由 `路径` 改为 **`(路径, meta)`**：群演优先返回单张 `mob-sheet`，`meta={mob,focal,n}`，`focal=md5(key)%sheetCount`；保留 `member-*` 兼容分支（历史 run）与非群演原逻辑（`meta={}`）。全项目仅本文件 655 行一处调用，无外部 import 破坏。 |
| `skills/character-refs/scripts/agnes_keyframes.py` | 逐 cut 循环改为解包元组、收集 `focal_hints`，`has_mob` 提示词在「人群脸各异」之外追加「「XX」以参考图里的第 k 张面孔为主（共 N 张各异面孔，编号见参考图）」，用编号 + 哈希在**单张图内**实现跨镜头换脸。 |

验证：`py_compile` 两文件通过；端到端桩测试（无 API，从源码抽取 3 个函数执行、模拟 `gen front-full`）：
① 6 张分图 → 1 张 `mob-sheet`、分图全删、遗留 2 个 `member-*` 视图清空、尺寸 1136×1022、`sheetCount=6`；
② 重跑正确 `skip`；③ `mob_members` 由 6 改 4 自动删旧表重拼（762×1022、`sheetCount=4`）；
④ `pick_char_ref` 对 8 个镜头 key 只返回 **1 个路径**、focal 覆盖 0/1/2/3 多种，非群演返回空 meta 且正确回退 `front-full`。
真实出图（⑥成员图）仍复用既有 `gen` 路径、需联网 key，未在本轮实跑。

**2026-11-06 续修 7：④b 出图三层全挂根因修复 + 诊断透传（通用）**

背景：用户贴出 `✗ ④b场景道具` + `⊘ ④b场景道具(缺图) (跳过)` 日志。查 `run-1793967389` 的 `jobs.db` 拿到完整 stderr：`[1/3] MediaGatewayImageProvider → 429 所有图片上游均不可用`、`[2/3] AgnesImageProvider → 401`、`[3/3] (空模型名) ComfyUIImageProvider → 400`，`应出 10 张，实出 0 张`。三层全挂且告警把真实原因全埋了。

| 文件 | 改动 |
|------|------|
| `scripts/provider_gen.py` | 新增 `_comfy_ckpt(api_base)`：运行时从 `/object_info/CheckpointLoaderSimple` 探测真实 checkpoint 并缓存（20s 超时 + 3 次退避重试，应对 SDXL 推理期间 `/object_info` 超时）。`ComfyUIImageProvider` / `ComfyUIVideoProvider` 不再写死 `your_image_model.safetensors` / `your_video_model.safetensors` 占位符（必然 400）。实测本机真实 ckpt = `sd_xl_base_1.0.safetensors`，用它 POST `/prompt` 立刻 200。 |
| `scripts/provider_gen.py` | 修尺寸颠倒：图片 provider 原 `h, w = size.split("x")` 再 `height=h/width=w`，把 `1280x720` 出成 720×1280 竖版；改为 `w, h = ...` → `width=1280/height=720`。 |
| `scripts/provider_gen.py` | `_gen_with_fallback` 全挂时抛**汇总错误**（列出每个模型失败原因）而非只 `raise last`，429/401/400 不再被最后一个 400 吞掉；空 `model_id` 显示 `<无model_id:类名>`；`main()` 失败出口按 401/429/400 输出可操作排查提示。 |
| `scripts/provider_gen.py` | `gen_images_from_art` 由「全或无」改为**逐张容错**：单张失败继续出下一张、部分成功也回填 `image.sheet`、打印失败清单；连续 2 张全链失败判定整体不可用并提前止损（不空转 10×3 次）；全部失败才抛异常让 ④b 步骤 fail。 |
| `webapp/server.py` | 新增 `_diagnose_img_failure(err_text)`（模块级，AST 已断言 `Handler` 类体完整）：把 401/429/400/ComfyUI 不可达/空提示词翻译成「该配哪个 key、该起哪个服务、可单步重跑 ④b」的提示。 |
| `webapp/server.py` | ④b「缺图」告警透传子进程完整 stderr（截取 900 字）+ 拼接诊断提示，不再只写「出图接口失败或提示词为空」。 |

环境侧结论（非代码 bug，需用户处理）：`config/models.json` 的 `credentials.agnes` 为空 / `webapp/credentials.json` 的 agnes key 返回 401；8788 网关 `/v1/models` 虽列出 40+ 模型（含 flux/cogview/:free），但实测换名请求仍全 429，错误信息显示实际可用上游池只剩一个已挂的 `local-comfyui::stable-diffusion-v1-5::anon` —— 模型名只是路由表，不代表有可用上游。四个服务端口（8788/8188/8787/8765）实测均在监听。该任务最终被用户取消（`status=cancelled`）。

验证：`py_compile` 两文件通过；AST 断言 `_diagnose_img_failure` 在模块级、`Handler` 仍含 `do_GET`/`do_POST`（8 方法）；真实探测 `_comfy_ckpt("http://127.0.0.1:8188")` 返回 `sd_xl_base_1.0.safetensors`、缓存命中；桩测试 4 项全过（诊断分类含 401/429/8188/单步重跑、5/5 全成功回填 sheet、单张失败出 4/5、连续 2 张全挂止损在 2 次调用）；隔离网络后验证 ComfyUI provider 提交的 workflow = 真实 ckpt + `width=1280 height=720` + 无占位符。真实出 10 张图未实跑（当前 ComfyUI 队列有 SDXL 推理任务、且网关/agnes 仍需环境侧修复）。

**2026-11-06 续修 8：重启后任务列表看不到执行进度（通用前端根因）**

背景：用户反馈「最新任务点击重启后看不到执行进度」。排查确认**重启链路本身完全正常**：`POST /api/job/<id>/restart` 返回 200，SQLite 里 `status` 立刻变 `running`、`fallback_restarts` +1、`steps` 从 0 条逐步回传（实测 0→5→9→11 条），`last_update` 持续推进。问题在展示层。

根因：`webapp/static/index.html` 的任务卡片 `jobCardHtml` 用 `j.steps` 渲染「最新: <步骤名>」，列表签名 `jobsListSignature` 也依赖 `j.steps` 判断是否重绘；但列表页 / 概览页请求的都是 **不带参数的 `/api/jobs`**，而 `server.py` 只在 `with_steps=1` 时才返回 `steps`（该参数原本只给六步向导用）。于是 `j.steps` 永远 undefined：卡片只剩「⟳ 运行中...」，且轮询签名不随步骤变化 → 运行中列表根本不重绘。用户必须手动点「👁 详情」才看得到步骤，才会觉得「重启后没有进度」。

| 文件 | 改动 |
|------|------|
| `webapp/static/index.html` | `refreshJobs()` / `pollJobsPage()` / 概览 `loadDashboard()` 三处统一改请求 `/api/jobs?with_steps=1`。服务端本就支持该参数，**无需改 server.py、无需重启 8765、不打断正在跑的任务**；静态页响应头是 `Cache-Control: no-store`，刷新浏览器即生效。 |
| `webapp/static/index.html` | 新增 `_jobProgressLine(j)`：卡片显示「正在执行 / 最新: <步骤> <图标> · 共 N 步」，running 步骤高亮；步骤为空时显示「⟳ 已重启，等待首个步骤回传…」（重启会清空 steps 重写，避免空窗期看起来像没在跑）。替换原来永远不渲染的 `j.steps` 行，并给步骤名加 `esc()`。 |
| `webapp/static/index.html` | `restartJob(jid, btn, opts={})`：成功后**自动打开详情弹窗**（实时步骤流立刻可见）+ toast 提示；保存/还原按钮原文案（旧版成功后按钮永远卡在「⟳ 重启中...」，向导面板不会被列表重绘覆盖）；六步向导 `_wizRestartStage` 传 `autoDetail:false`，保留向导自己的进度面板、不被弹窗盖住。 |

验证：`/api/jobs?with_steps=1` 实测返回 `status=running` + 9 条精简步骤；静态页 `no-store`；内联 JS（单块 100517 字符）`node --check` 通过；渲染桩测试 3 项全过（正在执行行含「共 2 步」、空步骤占位文案、签名随新步骤变化 → 轮询会重绘）。当前任务 `18f2488d` 已重新拉起并在正常推进（11 步）。

**2026-11-06 续修 9：进度改为增量静默 patch（不刷新页面、不重建 DOM）**

背景：用户要求「进度那块能不能不是刷新页面，增量静默形式」。续修 8 虽然让列表能看到步骤，但每 2s 轮询一旦步骤变化，`renderJobs` 就整块 `innerHTML` 重建、`refreshDetail` 也把步骤区整块重建 —— 会闪、丢滚动位置 / hover 的 title / 勾选状态。

| 文件 | 改动 |
|------|------|
| `webapp/static/index.html` | 抽出 `renderStepHtml(s)`；新增 `patchDetailSteps(steps)`：详情步骤流按**序号**逐条比对 HTML，未变节点完全不碰，只 `outerHTML` 替换状态变化的那一条、`insertAdjacentHTML` 追加新步骤；仅首次渲染 / 重启清空（条数变少）/ 换了弹窗 DOM 才整块重置。 |
| `webapp/static/index.html` | `refreshDetail` 的状态框 / 父子树 / 步骤计数改为「内容字符串缓存比对」，值不变就零 DOM 写入。 |
| `webapp/static/index.html` | `_jobProgressParts/_jobProgressStyle/_jobProgressLine` 把卡片进度行改成固定结构（`data-progress-for="<jid>"` + `jp-label/jp-name/jp-icon/jp-count` 四个稳定 span）；新增 `patchJobProgress(jobs)` 按 jid **只改 textContent**，列表页与概览页同一个选择器全命中。 |
| `webapp/static/index.html` | `jobsListSignature` 改为纯「结构签名」，**刻意移除 steps 字段**：步骤推进不再触发整块重绘，只有状态 / 按钮 / 层级 / 产物标记变化才重建卡片。 |
| `webapp/static/index.html` | 新增版本静默同步：常量 `APP_BUILD` + 新建 `webapp/static/app-build.json`；`checkAppBuild()` 30s 节流比对，版本不一致且页面空闲（无弹窗 / 无勾选 / 无输入焦点 / 无进行中交互）时自动 `location.reload()` 一次并恢复当前页签，`sessionStorage` 防循环。**★ 以后改 index.html 必须同时 bump 这两处版本号**，否则已打开的页面不会自动同步。 |

验证：内联 JS（单块 105349 字符）`node --check` 通过；服务端按 mtime 缓存已返回新版 HTML、`/static/app-build.json` 200 可解析（**无需重启 8765、不打断任务**）；DOM 桩测试全过：①相同数据 → 详情与卡片均零 DOM 写入 ②一条 running→ok → 恰好 1 次节点替换、0 次重置/追加 ③新增步骤 → 恰好 1 次 append ④重启清空 → 1 次重置 ⑤换新弹窗 DOM → 缓存重初始化 ⑥步骤从 1 增至 2 → 只更新 name/count、icon 不变 ⑦结构签名对步骤增长不变、对 status 变化才变。

验证：`py_compile` + AST 断言 `Handler` 仍含 `_handle_regen_episode` 且关键编辑在位；前端 `node --check` 通过；端到端 curl 实测 `POST /api/regen-episode` 0.245s 返回 `{"ok":true,"id":"b0b0ab6e"}`，新 job 正确挂父任务 `b6c2282f`、plan=[⑦,⑨,⑪]；本地 `novel-storyboard.mjs checkup` 复测：crowd 门转绿（✓），cut-length 门因历史 board 仍是 10 秒单切暂留（需重切才消除，已备 `scripts/recut_storyboard.py`）。

验证：`py_compile` + AST 断言 `Handler` 三个 do_* 仍在类体内、模块级 helper 齐全；服务端层级单测（回填/幂等/父级判定/删除提升/批量排除）、SQLite 补列+删除单测、`node --check` 内联 JS 与 `main.js`、前端分组渲染运行时断言；8765 实测 `/api/jobs` 返回 `main`+`stage`、SQLite 两条记录层级已写入、总报告与首页均 200。

**2026-11-07 续修 10：质检门假通过 + 关键帧 meta 覆盖回归 + 群演 / 十视图画面缺陷（通用根因）**

用户一轮提出 4 类问题：① 报告里「提示词不含角色名 / 未提供 cast.json，本门跳过（视为通过）」显示绿色 ✓；② ⑨关键帧 E01–E10 全 ⊘；③ `mob-sheet.v1.png` 六宫格全空、`front-full.v2.png` 同一个人复制多份；④ `macro4.png` 画出一只现代棕皮鞋、如意十视图变男且六格像六个人。全部按通用根因修，不给单个 run 打补丁。

| 根因（均为代码级） | 修复 |
|---|---|
| **⑨ 十集全挂是我上一轮引入的回归**：`fp, meta = pick_char_ref(...)` 把 `main()` 里 `load_char_meta()` 返回的「cid→角色资产」字典覆盖成 focal 信息 → 第 2 个 cut 起 `chars=[meta[c]...]` 抛 `KeyError: 'C02'`（实测 9499f21f 第一张出图成功后即崩） | `agnes_keyframes.py` 改名 `ref_meta`；补充 cids 的三处逻辑全部加 `cid in meta` 守卫，缺 `asset.json` 的角色（执法长老）跳过而非崩溃 |
| `report.mjs` 的 art 面板**本来就会按 needs 传 `--cast`**，但 `novel-art.mjs render` 分支从不解析它，`renderHtml` 固定 `gateReport(doc)` → 角色名门永远「跳过视为通过」的假 ✓ | `render` 支持 `--cast` 并传给 `renderHtml(doc, lang, castNames)`；`server.py` 独立 art 报告也补传；`gateReport` 加 `skipped` 标记，报告显示 `⊘ 未检`、不计入通过数与分母，徽章追加「· 未检 1」；`checkup` CLI 同步；selftest 断言更新 |
| `_gen_mob_members` 写死读 `tmp_root/default/front-full.v1.png`，但 `gen` 的 `recordVersion` 按 deepcopy 主资产已有版本递增，实际写 **v3/v4** → 12 次生图全白跑、0 张成员图 → `_compose_mob_sheet` 灰格兜底仍登记成功（7.9KB 假表），续跑见文件存在就 skip，坏表永远修不好 | 新增 `_mob_sheet_version_file()` 从 gen 回写的 asset 读真实文件名；`_mob_sheet_valid()` 按每格像素方差识别灰格表（**不按文件大小**，白底人像表也可能很小）→ 坏表自动作废重拼；只把真实拿到的成员图拼进 sheet、`mob.sheetCount=实际数`、0 张时清视图+明确 warn，杜绝假成功 |
| ⑥ 群演提示词写的是 `identically dressed ... same hairstyle`，等于主动要求模型把同一张脸复制 N 份 | 改为「服制统一、但脸型/年龄/发型/高矮胖瘦各异，严禁 cloned faces」；旧文案检测命中后强制重写，历史 intake 也能修 |
| 十视图 `derive_spec` 把 `details` 里 `slot:feet`「Black cloth soled shoes … leather construction」当成独立道具 → 模型画出一只现代棕色乐福鞋；排除后 details 不足 6 格、pad 只有 3 条会留空格 | 微距派生排除 feet/鞋靴/袜类 slot 与描述，所有格追加「符合角色时代、禁现代物品」约束；pad 循环取模补齐保证恰好 6 格 |
| 表情六格像六个人：`EXPR_LOCK` 虽锁脸，但没封死「束发↔散发 / 发饰增删」，且 `identity_face` 里 `hair_en` 含 `or` 二选一 | `EXPR_LOCK` 加「不得切换发型/发长/发饰、不得换演员、不得重画五官」；`EXPR_STYLE` 加 Negative 列表；`identity_face` 追加「同一人同一发型同发饰贯穿六格」 |
| **如意变男是 ②角色档案回归**：同一份 `input.txt`，旧 run `female`（evidence「女主/天才少女」），新 run `male`；大纲 `characters[].from: ["女主"]` 明明白白，却被 `_gen_intake_agnes` 的「中性称谓默认 male / 绝不允许默认女性」+ 示例 `"gender":"male"` + `given_gender` 强制照抄三层锁死 | 新增 `_infer_gender_from_source()`（结构化的女主/男主/少女/少年等线索，剔除「其他」里的「他」）与 `_fix_cast_gender()` 自愈门；②填充直接按大纲定性别并在 LLM 输出后覆盖、填充末尾二次自愈；⑥ 的 `given_gender` 与原文线索矛盾时以原文为准；模板示例改中性、规则③不再能覆盖明确原文线索；`_gender_noun` gender 缺失时按描述推断而非默认 man |
| ⑥ `_strip_cjk_from_en()` 把纯中文的 `outfit.bottom.en` 清成空串 → `new` 报「缺英文」不写 `asset.json` → 执法长老 gen/十视图/补跑 7 连 ENOENT | 清中文**之后**立刻调 `_ensure_en_text()` 补英文兜底（顺序不能反） |

验证：`py_compile` 四个 py 文件 + `node --check` 两个 mjs 通过；AST 断言 9 个新模块级 helper 齐全、`Handler` 类体完整（8 方法含 `do_GET`/`do_POST`）、`agnes_keyframes.main()` 内 `meta` 只被赋值 1 次；`novel-art` selftest **156 项全过**（含新增「给了 cast 后角色名命中真判失败」）；CLI 实测 `render` 不带 `--cast` → `⊘ 未检 1 / 质量门 5/9`，带 `--cast` → `✓ / 质量门 6/10`；综合桩测试 6 组全过（真实 7943B 坏表判无效、6 人/4 人合成表判有效、v3 版本读取、性别线索与自愈把 `如意 male→female` 且平安保持 male、玄衡叟/如意微距均无鞋且恰好 6 格、执法长老 `bottom.en '' → 'a simple male lower garment'`）。两个 run 的 `art/art-report.html` 与 `report.html` 已带 `--cast` 重渲染并替换（门均为真检查的 ✓）。

**历史产物说明**：代码修复只对新跑生效，`run-1794013169` 已生成的如意十视图（男）、玄衡叟 macro4（皮鞋）、青阳宗弟子群 `front-full.v2.png` / 空白 `mob-sheet.v1.png` 不会自动变；重跑 ②→⑥ 即按新逻辑纠正（性别自愈、微距排除鞋、成员表读真实版本、群像差异提示词）。

### Phase 7：SQLite 唯一数据源 + 运行环境诊断（2026-11-06）

用户确认「把任务存储彻底改成 SQLite 唯一数据源」，Phase 6 的「JSON 全量 upsert 进 SQLite 镜像」随即被取代。

| 文件 | 改动 |
|------|------|
| `webapp/jobdb.py` | `jobs` 加 `archived` 列 + `meta` 表；所有 `_exec/_query` 加 `RLock`（HTTP/worker/看门狗共用一个连接）；新增 `row_to_job / list_active_jobs / active_job_count / get_meta / set_meta / consolidate_from_json / close`；老库补列扩到 4 列，索引仍在补列之后逐个创建 |
| `webapp/server.py` | 新增 `JobStore(MutableMapping)`：几十处 `jobs[...]` 用法原样保留，但 `__setitem__/__delitem__` 立即落库，`clear()` 覆写为「只清缓存」（否则启动重载会把库删空）；`_load_jobs()` 改从 `list_active_jobs()` 加载并直接回写 DB 清理僵尸 running；`_save_job()` 只 upsert、`_delete_job_record()` 只删 DB + 清遗留 JSON；`_persist_safe()` 保证 `api_key` 不入库；新增 `GET /api/jobs/archived` |
| `scripts/runtime_deps.py` | `_writable()` 返回 `(ok, 具体异常)`、探测文件带 pid/线程号；`collect()` 只探测一次、下发 `error`，hint 区分容器 / 裸机；`collect` 里 `_writable` 原先被调两次的浪费一并去掉 |
| `webapp/static/i18n.js` | 新输出目录 hint 的两条英译 |
| `README.md` / `USAGE.md` | 功能速览、故障排查（输出目录可写 / SQLite 写入）、「主任务/子任务层级 与 任务存储」章节改写为单源模型（含三层角色表、收敛与备份说明）、运行环境预检补充探测原理 |

**一次性收敛**：DB 28 条历史镜像 vs JSON 2 条 → 全部标 `archived=1`，再用 JSON 覆盖出 2 条 active；`meta.json_consolidated=1` 保证幂等，数据一条不删。改动前用 `sqlite3.Connection.backup()` 生成含 WAL 的完整快照 `webapp/.jobs/jobs.db.bak-pre-sqlite-only`。

验证：`py_compile` + AST（Handler 三个 do_* 仍在类体内）、老库补列/索引顺序单测、28→2 收敛与幂等单测、JobStore CRUD / config 脱敏 / 运行时对象不入库 / reload / 删除单测、**零 JSON 文件目录下仍能从 DB 加载且历史 JSON mtime 不变**；8765 实测 `/api/jobs` 2 条 active（main+stage）、`/api/jobs/archived` 26 条、`/api/system/deps` 全绿、总报告与首页 200。

**文档对齐**

| 文件 | 改动 |
|------|------|
| `USAGE.md` | 「桌面版（可选）」小节更新：复用进程现在关窗会一并清理、解释器锁 3.13.12、控制台带实例/角色标签；新增「⑤剧本校验现在跑全量质量门」注记 |
| `README.md` | 文档索引中 INTEGRATION.md 标注从「Phase 1-3」改为「Phase 1-6」 |

## 验证结果

| 测试套件 | 结果 |
|----------|------|
| `character-refs/scripts/selftest.mjs` | ✓ 234 项全部通过 |
| `novel-storyboard/scripts/selftest.mjs` | ✓ 336 项全部通过 |
| `character-qc/scripts/selftest.mjs` | ✓ 30 项全部通过 |
| `tests/canvas/selftestmjs` | ✓ 10 项全部通过 |
| 集成端到端（render + --char-refs） | ✓ 19/19 门中 char-refs 门通过，圣经卡 chips 正确渲染 |
| Phase 4 故障转移接口 + 免 key 引擎 | ✓ `GET /api/models` 返回 `failover` 字段；`POST /api/models/failover` 写入并过滤非法 profile；`get_fallback_chain` 默认/关闭/显式顺序/非法项四种情况仿真通过；`comfyui_local` 主用 + fallback 隔离测试均过 key 池闸门（连本地 8188）；`py_compile` 通过 |
| Phase 5 看门狗真终止 | ✓ 仿真 `run()` 三场景：正常 step→ok、设 `_cancel` 后新 step→cancelled（不启动子进程）、外部 `terminate` 卡住进程→`run()` 立即中断且后续 step 被拦截为 cancelled；正式 server 重启后任务 `680307e7` 保持 `error` 且 `fallback_enabled:False`（不续跑）；孤立 worker 进程树已 kill、8787 调用断开；`py_compile` 通过 |
| Phase 6 ④质量门/运行态 + 桌面启动健壮性 | ✓ `output/run-1793672304` 实测：旧命令只报 1 处（时长）+ 两行跳过警告，新命令无警告、报 3 处（时长 + 爽点逐集认领缺失 + 场景/光照/道具对账）；`server.py`/`main.js` 均 `py_compile`/`node --check` 通过；`main.js` `INSTANCE_TAG` 在 `logStep` 首调前定义（无 TDZ） |
| 任务列表勾选 + 固定操作行（2026-11-05） | ✓ 抽取渲染/勾选函数用 DOM 桩实跑两轮共 28 项行为测试全部通过（全选/单个复选框 → 2s 轮询 → 强制重绘 → 滚动位置保持 → 交互保护窗口 → 取消全选）；7 项布局静态检查通过；整页内联 JS `new Function` 语法检查通过；线上 8765 页面已含 `jobsToolbar` / `jobs-mode` / `_jobsInteractUntil` / `prevScroll`，响应头 `Cache-Control: no-store, no-cache, must-revalidate` |
| 单集时长改秒 · 全链路换算（2026-11-05） | ✓ `_episode_seconds()` 9 个优先级/兜底分支单测全过；真实调用 `_generate_outline_agnes`（LLM 打桩）确认 prompt 含「95 秒」且写出 `params.secondsPerEpisode=95`；`seedFromOutline` 非整分钟 95 秒 → `targetSeconds=95` 整数、老大纲 2 分钟 → 120 秒、`novel-script` 自带 154 项自测全通过；前端 DOM 桩 12 项（旧 id 清除 / 新字段贯通 / 预览命令 `-EpisodeSeconds 95` / 新旧任务详情展示）全过；`check_parity.py` 三端参数无漂移；`py_compile` / `node --check` / `bash -n` / PowerShell Parser 语法全过；AST 断言 ⑤剧本内 `_target = _episode_seconds(cfg, outline)` 且无残留 `_mpe * 60` |

## 使用方法

### 1. 出角色圣经卡
```bash
cd skills/character-refs/scripts
node character-refs.mjs new ../examples/尘镜归墟-沈砚-intake.json \
  --out ../../examples/尘镜归墟/cast --look xianxia-cinematic
node character-refs.mjs gen ../../examples/尘镜归墟/cast/沈砚/asset.json ten-view
```

### 2. 生成分镜报告（带圣经卡引用）
```bash
cd skills/novel-storyboard/scripts
node novel-storyboard.mjs render <board.json> \
  --script <script.json> \
  --char-refs <cast目录> \
  --html > report.html
```

### 3. 漂移检测
```bash
cd skills/character-qc/scripts
# 单帧检测
node character-qc.mjs check <帧图> --char 沈砚 --char-refs <cast目录> --dry-run
# 批量扫描
node character-qc mjs scan <帧目录> --char-refs <cast目录> --out results.json
# 生成报告
node character-qc.mjs report results.json --out report.html
```

### 4. 画布（浏览器）
```bash
cd apps/canvas
python -m http.server 8080
# 打开 http://localhost:8080
```

### 5. 画布（Electrobun 桌面，需 Bun 环境）
```bash
cd apps/canvas/electrobun
bun x electrobun dev
```

## 注意事项

1. **`--char-refs` 路径必须是目录**，不能是文件。脚本会扫描目录下各角色的 `asset.json` + `default/ten-view.v<N>.png`。
2. **圣经卡必须先于分镜生成**。如果角色没有 ten-view 卡，gate 19 会报缺失，分镜中该角色回退到普通 sheet 引用。
3. **漂移检测需要视觉 API key**。webapp 内置的 ⑩ 漂移检测现在由配置中心 `vision_profile` 驱动（默认 `agnes`，可在「模型选择」卡片单独指定到任意 OpenAI 兼容视觉模型，如 `openai`/`gpt-4o`），不再硬绑 agnes；单任务还可用 `drift_qc_api_base`/`drift_qc_model` 覆盖。命令行单独跑 `character-qc.mjs` 时则用 `config.local.json` 或 `CQ_API_*` 环境变量（详见 `skills/character-qc/README.md`）。无 key 时可跑 `--dry-run` 验证管线。
   配置页「故障转移」卡片第 4 列「🔍 漂移检测视觉模型（⑩）」可编排 `vision_order`；流水线把整条链写进 `CQ_BACKENDS`（JSON 数组）后，主视觉后端失败会按该顺序自动切换。显式 `--backend api|local` 仍优先于注入链，因此单独跑 CLI 的行为不变。
4. **Electrobun 桌面版**需要 Bun 运行时。本机无 Bun，但源码完整，可在有 Bun 的机器上构建分发。

## 续修 11：多任务并发隔离与系统自检（2026-11-07）

用户要求「几个不同任务同时跑也不能互相干涉」，因此做了一次全链路自检（调度 / SQLite / 子进程 / 前端）并补齐隔离层。

### 自检发现的根因
内存态（job dict、进度、状态）由 `jobs_lock` 保护得相对完整，**文件系统完全无锁**；而三条路径让「两个任务写同一目录」成为常态：`/api/run` 用秒级时间戳命名目录、六步向导/重启/单集重跑按设计复用同一 `output_dir`、第二个 server 进程在 bind 端口前就执行 `_load_jobs()` 把主服务 running 任务标 error。

### 改动清单
- 新增 `webapp/runlock.py`：`atomic_write_text/json`（同目录临时文件 + `os.replace`）、`ExclusiveLock`（Windows `msvcrt.locking` / POSIX `flock`，句柄级、进程退出自动释放）、`try_singleton_lock`。
- `webapp/server.py`
  - 新增目录占用表 `_run_owners` + `acquire_run/release_run/run_owner/_run_conflicts`，进程内 `_run_guard_lock` + 跨进程 `<run>/.run.lock`；同一 jid 引用计数重入，不同 jid 拒绝并返回 409。
  - `/api/run` 目录名带 jid；`jid` 唯一性检查；日志改每任务独立；`_th` 在锁内登记；worker `finally` 释放占用。
  - `_do_restart` 按 jid 串行化（手动 vs 看门狗 fallback），旧 worker 仍活着直接拒绝而非 `join(8)` 后放行；状态复位移进锁内。
  - `_handle_regen_episode` / `retry-failed-shots` 同样登记占用与 `_thread`；后者补齐 master key / 代理 / Agnes key 注入。
  - 全局配置读写加 `_config_lock` + 原子写；代理探测缓存、HTML 缓存加锁；`/api/jobs` 磁盘 stat 移出锁；`steps` 回调深拷贝。
  - `run_checked` 统一注入 `SHUOHAO_GATE_LOG_DIR`；`_reseed_tmp` / `_mob_tmp` 改为 job_id + 随机后缀。
  - `main()` 前（模块导入时）取 `server.lock` 单实例锁。
- `webapp/jobdb.py`：`busy_timeout=15000` + `connect(timeout=15)`；`delete_job` 单事务；`upsert_task` 的 SELECT→INSERT 在同一把锁内原子完成。
- `webapp/cast_anchor.py`：别名表 read-modify-write 加进程内锁 + 跨进程重试锁 + 原子写（修复 30 线程只留 1 条映射）。
- `skills/novel-storyboard/scripts/novel-storyboard.mjs`：新增 `gateLogPath()`，`GATE_LOG` 常量保持不变（自测断言兼容），日志按 `SHUOHAO_GATE_LOG_DIR` 分目录。
- `webapp/static/index.html`：`checkAppBuild()` 有 running 任务时推迟静默重载；`APP_BUILD` 与 `app-build.json` 同步 bump 到 `20261107-1`。

### 验证结果
- `py_compile` 4 个 .py；AST 断言模块级 helper 齐全、`Handler` 类体完整（do_GET/do_POST/do_DELETE 都在类内）、4 个 worker 均有 `finally`。
- `node --check` + 分镜 selftest **336 项全过**、美术 selftest **156 项全过**、前端内嵌 JS 语法检查通过。
- 并发隔离桩测试 **31 项全过**：20 线程原子写、同/跨进程独占锁、单实例锁、12 任务抢同一目录只有 1 个成功、6 个不同目录同时成功、同 jid 重入计数、80 线程 upsert 无丢行、24 线程抢同一 shot_key 只 1 行、30 线程记别名零丢失。
- 真实 HTTP 冒烟 **14 项全过**（随机端口、不占用 8765、不出图）：`GET /` 与 `/api/jobs?with_steps=1` 200、同目录第二任务 409 且带占用者 id、3 个不同目录并行 200、自动目录名带 jid、任务结束后占用全部释放并可再次占用。冒烟桩任务与临时产物均已清理，`jobs.db` 保持原有 6 条 active 记录，线上 8765 未受干扰。

### 自检顺带修掉的历史错位（与并发无关，但会让「自检」一直红）
- **`character-refs.mjs` 裁剪参考图登记成不存在的伪视图**：gen 生成 hair/neck/waist/hands 细节图时，把 `refs` 整体替换成 `{view:'hair-cropped', v:0}` 交给 `recordVersion`；`staleCodes` 之后找不到这个视图 → `ref-missing` → 细节图**刚出完就判「已过期」**，`check` 永远全红。现在只替换「传给模型的文件」（`modelRefFiles`），版本引用仍记真实的 `front-full`，锚点换版时照样能正确判过期。
- **ComfyUI 参考图上传同名覆盖**：`models.mjs` 的 `/upload/image` 用 `basename(f)` + `overwrite=true`，各任务都有 `ten-view.v1.png` / `mob-sheet.v1.png`，A 的 workflow 会读到 B 刚传的图 → 串脸。改用 `sha256(内容)[:12]_<原名>` 前缀，不同内容必定不同名。
- **`character-refs/scripts/selftest.mjs` 有 9 处过时期望**：2026-10-24 起 detail 一律不挂 `face-front`（微距会长人脸）、`part=body/feet` 完全不挂参考、`ten-view` 版式提示词刻意含中文分区指令，但断言仍按旧设计写。全部按现行实现更新，并补了「单独构造过期 asset」的英文过期文案/红框覆盖。`node selftest.mjs` 现为 **242 项全过**。

### 注意
- 改动需重启 8765 才生效；重启前确认无 running 任务。
- 若以后要支持「多个 server 实例」，必须给每个实例独立的 `JOBS_DIR` 与产出根目录，直接共享 `jobs.db` 会被单实例锁拒绝（这是刻意的，防止丢写与误标）。

### Phase 9：存储双保险 + 目录复用加固（2026-11-07 续）

用户在 Phase 8 并发隔离基础上追加两点要求：①复用已结束任务的产出目录时不能误覆盖旧成果；②JobStore 写库失败静默吞掉不行，要加回原来的 JSON 存储做双保险 + 数据同步。

**① 目录复用加固**
- `acquire_run()` 占用成功时写 `<run>/.jobid`（当前 jid）；新增 `_dir_job_owner()` 读取该归属标记。
- `/api/run` 主流程在用户**显式传入**一个已存在且归属**别的 jid** 的目录、且**非续跑/阶段运行**（`reuse` / `resume` / `stage_plan` 均未声明）时，**自动加 `-<新jid>` 后缀另起目录**，杜绝误覆盖旧任务成果；续跑/六步向导经 `resume` / `stage_plan` 豁免（设计上复用旧目录），同 jid 自续跑也不加重用原目录。
- 并发占用（不同 jid 同时占同一目录）仍由 `_run_conflicts` + `_run_owners` + `.run.lock` 返回 409 挡死，与 Phase 8 一致。

**② 存储双保险（SQLite 主 + JSON 镜像）**
- 新增 `_mirror_job_json()`：原子写 `webapp/.jobs/<jid>.json`（临时文件 + `os.replace`），剔除 `_thread/_cancel/_proc` 等运行时字段并按白名单脱敏。
- `_save_job()` 与 `JobStore.__setitem__` 改为 **SQLite + JSON 镜像双写**，任一成功即不丢；SQLite 写失败打印告警并回退 JSON 镜像，**不再静默 `except pass` 吞掉写库异常**（这是「JobStore 写库失败静默丢状态」的旧坑根因）。
- `_load_jobs()` 启动双保险：SQLite 可用 → `jobs.reload()` 后调 `_sync_job_mirrors()` **双向对账**（JSON 比 SQLite 新→补回 SQLite；SQLite 新→修齐 JSON）；`JOBDB.ok=False`（如 schema 初始化失败）→ `_load_from_json_mirrors()` 全量从 JSON 恢复内存，**绝不空库启动**。

**验证（隔离白盒，20 项全过）**：双写落盘、SQLite 失败回退 JSON、对账补回静默丢失记录、SQLite 挂从 JSON 恢复、`.jobid` 读写与 `_dir_job_owner`、并发占用拒绝、复用旧目录自动加后缀、续跑/resume/阶段运行/同 jid 豁免。`py_compile` + AST 断言（Handler 类体完整、4 worker 均有 finally、acquire 写 .jobid、`_save_job` 调 `_mirror_job_json`、主流程含加后缀逻辑）通过。冒烟桩与临时副本已清理，未动真实 `jobs.db`。

### Phase 10：两种运行模式并存（一键成片 / 步进手动）+ ⑫ 有声成片（2026-11-07）

用户要求两种节奏同时存在：A 一键成片（喂素材→直接出成品短片）；B 步进手动（每跑完一步暂停、展示成果、用户审过/改过再点「继续下一步」逐步推进到成片）。同时补齐"有声成片"缺口（原 ⑪ 合集只做无声拼接）。

**后端（`webapp/server.py` + `webapp/jobdb.py`）**
- `/api/run` 新增 `mode` 字段（`auto`/`step`），仅作任务元数据；步进由前端逐段 `stage_plan` 驱动，后端逻辑不依赖它（天然兼容全量）。`job` 字典新增 `"mode": mode`，`jobs` 表新增 `mode TEXT` 列（走既有 `ALTER TABLE` 自动迁移），`_persist_safe` / `_job_tree_meta` / `row_to_job` / `upsert_job` 全链路带上 `mode`，`/api/jobs` 列表与 `/api/job/<id>` 详情均返回该字段。
- 子门控重构：原 `assets`（含 ②+③）拆成 `characters` + `art` 独立门（`_WIZARD_ALIASES` 改为细粒度：`project/script/assets/characters/art/assets_chars/storyboard_pre/storyboard/keyframes/videos/qc/concat/finalize`，空 `stage_plan` 仍=全部门开）。
- 新增 ⑫ `finalize` 门：仅在已有 `frames/episodes/*.mp4` 时调用 `scripts/finalize.py` 烧录字幕 + 混流配音，产出 `<run>/final/E0x_final.mp4` 与播放页 `final/episodes.html`；缺产物则记 `skip`。

**`scripts/finalize.py`（新建，可插拔 TTS 成片）**
- 从 `script.json` 抽取对白 → 按引擎合成配音：`edge-tts`（默认，免费免密钥）/ `gateway`（本机 8796 网关）/ `none`（仅字幕）；字幕按集时长均分生成 ASS。任意环节失败均优雅降级，不废整片。Agnes 无 TTS 端点，旧 `agnes` 分支已停用并明确告警跳过。
- CLI：`--board --script --frames --out --tts(默认edge-tts) --voice --tts-key --tts-model --gateway-base --no-audio`。`--tts-model` 由配置页「模型选择 → TTS 配音模型」（`config/models.json` 的 `defaults.tts_profile`）自动注入，进 TTS 请求体的 `model` 字段；TTS 网关是独立的 **8796**（不是 LLM 网关 8797）。任务 `config.json` 显式写的 `tts_engine` / `tts_voice` / `tts_key` 优先级高于配置中心。注意 `model` **不参与网关的引擎选择**（8796 按 `bosonai → edge-tts → kokoro` 固定链取首个成功者，2026-11-15 实测落在 bosonai，其 `model_override=higgs-tts-v3` 覆盖 model、`omit_voice=true` 忽略 voice），本地 edge-tts 则完全忽略 model、由 `voice` 决定音色。

**前端（`webapp/static/index.html`）**
- 起始面板新增「一键成片 / 步进手动」互斥单选（`getMode()`）；提交时 `mode==='step'` 走 `submitStepJob()`（建目录 + ①大纲，置 `_stepMode`，渲染步进器并轮询）。
- 细粒度 12 节点步进器 `STEP_NODES`：`renderStepStepper()` 逐节点展示 ▶ 单跑按钮、`stepOutputLinks()` 按节点返回成果链接；完成后底部三动作：✅ 确认继续下一步 / ✏️ 重跑本步 / ⏩ 从此步起转全自动（`runStepFullFromHere` 发 `resume:true` 跑完剩余）。
- `renderWizard(job)` 从 `job.mode==='step'` 反推 `_stepMode`（兼容刷新/轮询后重新渲染），不依赖内存标记。

**验证**
- `py_compile` 三文件全过；`node --check` 内嵌 JS 通过（修掉一处正则误写 `/\\/+$/`→`/\/+$/`，否则整段脚本语法报错）。
- AST 静态断言：`_WIZARD_ALIASES` 含 6 粗分组、所有叶阶段（characters/art/finalize 等）可达、`_stage_on("characters"|"art"|"finalize")` 均在、`mode` 捕获与落库字段存在 → PASS。
- 随机端口真实 HTTP 冒烟：server 启动 200、`GET /` 返回含 `modeStep` 的两模式 UI；`POST /api/run {mode:"step", stage_plan:["project"]}` 异步收 `running` 且不 500；`/api/jobs` 与 `/api/job/<id>` 均回 `mode='step'`（修复前列表接口漏带 `mode`）。`jobdb` 直连单测：step/auto 两种 mode 落库与回读一致。
- 冒烟桩任务与临时产物已清理；当前 8765 因用户此前取消重启而停服，本次改动需重启 8765 才生效。

## 续修 12：dialogue-fit 分配层根因 — 台词感知的拍号切分（2026-11-18）

背景：用户报告 `E06-07#1 台词 10.6 秒装不进 10 秒`（dialogue-fit 门）。续修 4 只修了「秒数分配层」（`_assign_seconds` 放宽 ceiling 到 10），但没修「拍号分配层」：`_distribute_beats(B,n)` 按拍号把 1..B 均分成 n 个 cut，不看台词密度。真实 E06 scene1 把 beat16(3.3s,C02) + beat17(7.3s,C03，单句 33 字) 均进同一镜 = 10.6s，超 ceiling 10 → 门失败；而该场 31 拍本就分了 20 镜，两名不同说话人的两句台词完全可以各自成镜。

**修法（通用，零门限改动、零额度）**：
- `webapp/board.py::_distribute_beats(B, n, beat_secs=None, dialogue_ceiling=10)` 加可选台词秒数。当且仅当原均分存在「某段台词累计 > ceiling」的超载段时，用 DP 在**固定 n 段**内重划分边界，最小化最大段台词负载（每段至少 1 拍、连号不漏不重叠）。无超载 / 没传 secs / 单句本身就超 ceiling（那是台词真长，交回 line-length 门）时一律维持原均分——最小侵入，实测 18 场只改了那 1 个超载场。
- 调用点（board.py seed）：`beat_secs` 取每拍 `seconds`（line 拍），与门判据同源。
- 新自测 `tests/script/selftest_dialogue_fit.py`：兼容原均分、无超载不重排、超载消除、单句超 ceiling 放弃、n≥B 边界、真实 E06 数据回归（10.6→无超载、beat17 单独成镜、段数 20 不变）。

验证：dialogue_fit 自测全过；novel-storyboard selftest 454 项、站位报告自测全绿；`_assign_seconds` 对新分段复算 dialogue-fit / cut-length 零违规、总秒数 100 对齐；`py_compile`、`diff --check`、脱敏扫描 0 命中。**未改旧 run**（按要求不动历史产物）；board.py 改动需重启 8765 才生效，重跑⑦分镜即按新切分产出。
