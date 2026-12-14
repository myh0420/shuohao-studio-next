# shuohao-studio-next

从小说到短剧的本地一体化流水线：大纲 → 角色 → 圣经卡（十视图）→ 美术 → 剧本 → 站位 → 分镜 → 关键帧 → 视频 → 漂移检测 → 合集。（圣经卡只依赖角色的 cast.json + 世界观锚，故排在美术之前，早跑早暴露出图失败。）全程可浏览器操作，产物全部落本地磁盘。

![从小说到短剧管线图](docs/管线图_从小说到短剧.png)



## 30 秒启动

```bash
# 方式一：浏览器（推荐）
webapp\start-webapp.bat          # → http://127.0.0.1:8765

# 方式二：桌面窗口（Electron 壳，可选；8765 已有服务时自动复用，不会重复起 python）
webapp\start-desktop.bat
```

运行环境自检（ffmpeg / Node / Pillow 是否就绪）：

```bash
python scripts\runtime_deps.py check
```

Web 概览页的「🧩 运行环境」卡片是同一份数据（`GET /api/system/deps`），缺什么会直接给修复提示。

## 打包成安装程序（Windows / macOS）

已提供 electron-builder 配置 + 一键脚本，产物是真正可分发的安装包：

```bash
# Windows（在开发机执行）→ installer-output/Shuohao Studio Setup 1.0.0.exe
scripts\installer\build-win.bat

# macOS（必须在 Mac 上执行）→ installer-output/Shuohao Studio.dmg
bash scripts/installer/build-mac.sh
```

**原理**：安装包内自带 Python 3.13（含 Pillow / edge-tts / python-docx）、Node、ffmpeg，不依赖用户机器装过这些。首次启动时 Electron 把只读的 `resources/project/` 模板同步到系统用户数据目录（Win `%APPDATA%/shuohao-studio-desktop/project`，mac `~/Library/Application Support/shuohao-studio-desktop/project`），之后所有产物、任务库、配置和在线编辑的 SKILL.md 都写在这份可写副本里——所以即使装到 `/Applications` 或只读目录也能正常跑。升级时只覆盖非保护文件，用户数据不会丢。

**使用前注意**：
- 体积较大：解包约 600 MB，安装包约 160 MB（主要是 ffmpeg 和 Python）。
- Windows 未做代码签名，首次运行会触发 SmartScreen 提示，点「更多信息 → 仍要运行」即可；macOS 未签名/公证，需右键 → 打开（或 `xattr -d com.apple.quarantine`）。要做正式分发需购买代码签名证书 / Apple 开发者账号，并在 `webapp/electron/package.json` 的 `build.win` / `build.mac` 里配置 `certificate` 与签名后公证。
- Mac 脚本默认从 python-build-standalone / nodejs.org / evermeet.cx 下载运行时，可用 `PYTHON_STANDALONE_URL`、`NODE_VERSION`、`FFMPEG_SRC` 覆盖；Windows 脚本可用 `SHUOHAO_PYTHON_SRC`、`SHUOHAO_SITE_PACKAGES`、`SHUOHAO_NODE_SRC`、`SHUOHAO_FFMPEG_SRC` 指定本机已有二进制，避免重复下载。
- 构建中间产物 `webapp/electron/runtime/` 与 `installer-output/` 已在 `.gitignore`，不会入库。

## 文档索引

| 文档                                             | 内容                                                                                                                                  |
| ---------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------- |
| **[USAGE.md](USAGE.md)**                       | 完整使用说明：12 步管线、多模型配置中心、Web 控制台全部功能（画廊/兜底守护/重试失败镜头/模型能力/Skill 编辑/六步向导/i18n/桌面版/运行环境预检/Docker）、**config.json 配置开关速查表**、故障排查            |
| [INTEGRATION.md](INTEGRATION.md)               | Phase 1-6 改动清单（历史设计决策 + 近期 bug 修复）                                                                                                  |
| **[tests/README.md](tests/README.md)**         | 全部测试的集中地：按流水线步骤分类、一键 `python tests/run_all.py`、新增测试的写法约定                                                                            |
| [docker/README.md](docker/README.md)           | Docker 部署（可选。**本机未安装 Docker，纯定义文件**，仅在搬到服务器/NAS 时使用）                                                                                |
| [skills/\*/SKILL.md](skills/)                  | 各技能内部文档（novel-outline / characters / art / script / staging / storyboard / character-refs / character-qc / shuohao-report / canvas） |
| [apps/canvas/README.md](apps/canvas/README.md) | 无限画布（可视化编排）详细文档                                                                                                                     |

## 功能速览（Web 控制台）

- **新建任务跑全管线**（①~⑪），或用**六步向导**单步运行/回退（产物落同一 run 目录，弹窗内实时进度）
- **♻️ 跨 run 资产复用（2026-12-06）**：新建任务页可选一个已完成 run，把 `cast/`、`art/`、`scene-props/`、`characters/cast.json` 和 ④c 派生的 `frames/scenes/` 复制到新 run；copy-on-write，新 run 独占副本。②角色 / ④美术默认跳过，③十视图视为已完成，只补缺失；要重做资产时在向导里显式跑「资产」阶段，或删 run 根目录的 `cast.lock.json` / `art.lock.json`。导入回执写 `reuse.json` 并进 `run.log`
- **📝 大纲/剧本编辑器（2026-12-06）**：任务详情底部可打开 `outline/outline.json` / `script/script.json`；默认先跑该 skill 自带质量门，旧稿自动备份到同目录 `backups/`，原子写回后只打「下游可能过期」标记，不自动重跑。质检未过时可二次确认强制保存
- **♻️ 单集重跑按集省钱（2026-12-06）**：⑦ 校验不过不再整批重切，第 2/3 轮只重切校验点名的失败集，其它集 segments 不动；任务详情每集可「✍ 只重生本集剧本（⑤）」，有 board 时可勾选「同时重写本集剧本」走完整单集链路。只改目标集、旧稿先备份，生成失败整份回滚，绝不拿骨架覆盖旧剧本
- **任务列表 / 概览与报告**：按「主任务 → 子任务」缩进分组，六步向导单步重跑 / 重启续跑会挂在主任务下（共用同一 run 目录，可折叠），详情里可跳转父/子任务；概览「📋 最近任务」与列表共用同一套分组卡片（按组内最近活动显示 5 组、折叠状态互通、5s 自动刷新），不再平铺成互不相干的几条记录；报告 / 分镜 / 合集是产出目录级共享文件，入口按文件是否真实生成决定可点或显示「未生成」；服务掉线时列表顶部直接提示重启方式。桌面版点「📄 报告」会开独立报告窗口
- **重启与详情按任务粒度区分（2026-11-06）**：「🔄 重启」是原地重启当前这条记录（不新建子任务），分步子任务只重跑 `stage_plan` 点名阶段、主任务/续跑才是全量 ①~⑪ 断点续跑；详情「步骤」只属于当前任务本次执行，主/子层级按整棵子树缩进展示（多个子任务、子任务下又挂子任务都可见），报告 / 合集与六步向导完成度才是产出目录级共享/合并
- **单集重跑视频改为后台任务（2026-11-06 修复）**：任务详情底部「▶ 第N集」点击后立即返回任务 id，切镜/出视频/合集步骤实时写入任务列表与详情，不再卡死无反馈；切镜长度语义修正（`每段时长`=段长≤15s，单切锁 2–5 秒自动多切），>3 人同框自动补拆解说明
- **任务存储（2026-11-06 起，SQLite 唯一数据源）**：所有任务状态只写 `webapp/.jobs/jobs.db` 的 `jobs` 表；`webapp/.jobs/*.json` 降级为历史备份，只在首次切换时读一次用于收敛，之后以 DB 为准；运行中仍会把最新快照 mirror 到 `.jobs/<jid>.json` 作双保险（启动时不会被它覆盖 DB）。启动从 DB 加载，任务配置里的密钥入库前脱敏；26 条早期历史镜像标 `archived=1` 软归档（数据保留、列表不显示，可用 `GET /api/jobs/archived` 查看）。改动 DB 前的完整快照在 `webapp/.jobs/jobs.db.bak-pre-sqlite-only`
- **三组画廊**（关键帧/场景/道具）+ 缩略图体系，报告页秒开、点击看原图
- **多模型配置中心**：出图/出视频/十视图按 profile 切换（agnes / ark 豆包 / openai / seedance / comfyui…），支持 key 池；**故障转移可在配置页「🔀 故障转移」卡片里开关 + 拖拽编排对话/图片/视频优先级**（详见 [USAGE.md 多模型配置中心·故障转移](USAGE.md)）
- **🛡️ 兜底守护 + ✂ 重试失败镜头**：任务失败自动续跑；关键帧按镜头记账，只补跑失败的镜头不重跑全量
- **📝 Skill 编辑**：在线改提示词（SKILL.md），保存即生效，自动快照可回滚
- **界面中英切换**（右上角 🌐），默认中文
- **视频 prompt 风格跟本题材（2026-11-26）**：提示词前缀由 `input.txt` 题材自动决定（`--genre`/`--look` 可覆盖），都市现实剧不再被写死成「古装仙侠」；上游 503/限流/超时不再误判成「不支持首帧」而丢掉首帧参考
- **⑩漂移检测**：VLM 八维打分，流水线自动聚合帧→角色映射并按规模算超时；独立 `qc-report.html` 与总报告 QC 面板都挂**待检帧 vs 基准卡**缩略图，肉眼可直接核对
- **画布连边写回 + 受影响资产清单（2026-11-29）**：画布上拖锚点改镜头顺序 → 写回 8765 的 `storyboard/board.json`；落 `writeback-impact.json` 自动区分「需重拼合集」与「需重出关键帧/视频的段」，报告顶部常驻提示、画布一键重拼受影响集
- **第⑧步方位检视器静态产物（2026-11-29）**：自动生成 `<run>/staging/orientation-report.html`，单文件全内联、双击即看，不依赖画布服务
- **健壮性兜底**：LLM 故障转移链（主模型挂了自动切下一个）+ 总预算上限；出站代理自动探活（代理不通直接改直连，不卡超时）

## 硬性约定

- 产物只写项目内 `output/`；密钥走环境变量或 `webapp/credentials.json`（加密），**不进镜像不进 git**
- 测试统一放 `tests/<分类>/`（`python tests/run_all.py` 一键全跑）；技能包自带自测留在各技能 `scripts/` 内，由同一入口调用
- 依赖解析可移植：`FFMPEG_BIN` 环境变量 → `vendor/ffmpeg/` → `ffmpeg-static` → 系统 PATH

## 许可与署名

本项目内置的 `skills/` 技能包 fork 自开源的 [shuohao-skills](https://github.com/eternityspring/shuohao-skills)（大纲 / 角色 / 美术 / 剧本 / 分镜等），感谢原作者的开源工作。相关技能及本项目其余代码均按 **Apache License 2.0** 分发：

- 许可全文：[LICENSE](LICENSE)
- 原作者署名、示例说明与本项目对技能的改动声明：[NOTICE](NOTICE)

fork 后的技能在原作者版本基础上有修改（新增 character-qc / character-refs / novel-staging / shot-recipes，并改动质量门、修复端与报告面板等），所有改动仍适用 Apache 2.0，原始版权与署名保持不变。
