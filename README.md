# 木鱼工作室 · lanes

**从小说到短剧的本地一体化流水线，外加一套「一条片子一类活」的支路工作台。**

全程浏览器操作，产物只落本地磁盘，不依赖云服务；断网也能跑一半（口播、代码视频两条支路 0 次模型调用）。

| | |
|---|---|
| 形态 | 本地 Web 应用 + Electron 桌面壳 |
| 默认端口 | 8765 |
| 语言 | 界面中英双语（右上角切换） |
| 测试 | 287 项，约 30 分钟 |
| 许可 | Apache 2.0 |

---

## 目录

- [一、这是什么](#一这是什么)
- [二、装起来、跑起来](#二装起来跑起来)
- [三、界面地图](#三界面地图)
- [四、老管线：一次 Run 从小说到成片](#四老管线一次-run-从小说到成片)
- [五、五条支路：一条片子一类活](#五五条支路一条片子一类活)
- [六、多模型配置中心](#六多模型配置中心)
- [七、常见问题](#七常见问题)
- [八、打包成安装程序](#八打包成安装程序)
- [九、架构](#九架构)
- [十、目录地图](#十目录地图)
- [十一、数据与状态](#十一数据与状态)
- [十二、加一条支路要改哪六处](#十二加一条支路要改哪六处)
- [十三、测试](#十三测试)
- [十四、环境变量](#十四环境变量)
- [十五、脱敏与公开准备](#十五脱敏与公开准备)
- [十六、分支与提交约定](#十六分支与提交约定)
- [十七、文档](#十七文档)
- [十八、许可与署名](#十八许可与署名)
- [附录 A：术语表](#附录-a术语表)
- [附录 B：命令速查](#附录-b命令速查)

---

# 一、这是什么

两条主线，各管各的活：

| 主线 | 入口 | 一句话 |
|---|---|---|
| **老管线** | `/` | 小说 → 大纲 → 角色 → 圣经卡 → 美术 → 剧本 → 站位 → 分镜 → 关键帧 → 视频 → 漂移检测 → 合集。一条任务跑到底，也能六步向导单步跑/回退 |
| **支路工作台** | `/lanes` | 一类活一个提交表单 + 一份任务列表 + 一页详情。口播、代码视频、拆片分析、轻剪辑在这儿做，数字人待开放 |

八条能力，按「能不能量化」挑的：

1. **两条支路零模型调用**：`talk` 口播只调 TTS（可离线 edge-tts），画面是图板编排；`codev` 代码视频用 Canvas 逐帧画 + numpy 配乐。这两条断网也能出片。
2. **断点续跑**：主任务从任意失败步继续，分步子任务只重跑 `stage_plan` 点名的阶段。
3. **失败只补失败的镜头**：关键帧按镜头记账，⑧ 挂了不重烧全部，只补挂掉的那几个。
4. **三份报告**：`report.html`（总报告）、`qc-report.html`（漂移检测，带「待检帧 vs 基准卡」缩略图）、`staging-report.html`（站位，单文件内联）。
5. **人工就地改**：站位报告里拖锚点 → 写回 `staging.json`；画布上改镜头顺序 → 写回 `board.json` 并落 `writeback-impact.json`，自动区分「只需重拼合集」与「需重出关键帧/视频」。
6. **首屏先出画面再挂行为**：列表先画，补行与补摘要排到首帧之后；点开一条口播从最坏 7.8 s 降到划过再点 23 ms（P177–P179）。
7. **六套皮肤**，一份定义两页共用（P161–P162）。
8. **桌面壳**：同一套页面装进窗口，点「报告」开独立窗口。

---

# 二、装起来、跑起来

## 环境要求

| 依赖 | 版本/说明 |
|---|---|
| Python | **3.13**（3.14 起不来，桌面端可用 `SHUOHAO_PYTHON` 指定解释器） |
| Node | 18+（前端构建与 Chrome 逐帧渲染） |
| ffmpeg | 任意较新版本；按 `FFMPEG_BIN` → `vendor/ffmpeg/` → `ffmpeg-static` → 系统 PATH 顺序找 |
| Pillow | 图板与缩略图（`scripts/runtime_deps.py check` 会告诉你缺什么） |
| Chrome | 可选。`talk_render=html` 用它逐帧渲染（板会动），没有就自动回落 `pil` 静帧 |

## 启动

```bash
# 浏览器（推荐）
webapp\start-webapp.bat          # → http://localhost:8765

# 桌面窗口（Electron 壳；8765 已有服务时自动复用，不会重复起 python）
webapp\start-desktop.bat
```

自检：

```bash
python scripts\runtime_deps.py check
```

概览页的「🧩 运行环境」卡片是同一份数据（`GET /api/system/deps`），缺什么直接给修复提示。

## 首次配置三件事

1. **密钥**：走环境变量，或写 `webapp/credentials.json`（加密存储）。两者都**不进镜像、不进 git**。
2. **开关**：`webapp/config.json` 里几个常用键——

   | 键 | 默认 | 作用 |
   |---|---|---|
   | `qc_regen_rounds` | `1` | 未通过帧重出并只复检这些帧的轮数；`0` = 只出报告，上限 3 |
   | `qc_fail_action` | `report` | `report` 只记录；`block` 复检仍不过就跳过 ⑨视频与 ⑪合集 |
   | `qc_block_max_fails` | `0` | `block` 模式下容忍的未通过帧数（给 VLM 误报留余量） |
   | `video_first_frame` | `keyframe` | 首帧来源：`off` 文生视频 / `scene` 场景图 / `keyframe` 关键帧 / `qc_passed` 只取通过结论 |

3. **模型**：配置页选 profile（见第六节），填 key 后点「测试连接」。

## 概览页

![概览页](docs/readme/ui-console.png)

四格统计按支路口径分开（剧情短剧 39 / 完成 4 / 运行 0 / 失败 34），下面「最近任务」按「主任务 → 子任务」分组，按组内最近活动显示 5 组。报告 / 看板 / 动态预览三个入口按文件是否真实生成决定可点或显示「未生成」——不给你点了才发现没有。

---

# 三、界面地图

左侧七个入口：

| 入口 | 干什么 |
|---|---|
| **概览** | 统计 + 最近任务 + 快速清理旧 run |
| **新建任务** | 老管线提交表单：小说/题材、六步向导、跨 run 资产复用、模型与预算 |
| **任务列表** | 全部任务，可搜索、按支路/状态筛、批量删、点开详情 |
| **口播支路** | 进 `/lanes` 支路工作台（五条支路共用这一个页面，用顶部 tab 切） |
| **创作库** | 画廊：关键帧 / 场景 / 道具三组 + 缩略图，点开看原图 |
| **配置** | 多模型 profile、key 池、故障转移编排、预算、TTS 模型 |
| **Skill 编辑** | 在线改 `SKILL.md` 提示词，保存即生效，自动快照可回滚 |

右上角：语言切换（中/英）；左下角：六套皮肤。

---

# 四、老管线：一次 Run 从小说到成片

![从小说到短剧](docs/管线图_从小说到短剧.png)

## 十二步

| 步 | 做什么 | 关键产物 |
|---|---|---|
| ① 大纲 | 小说切章 → 分集大纲 | `outline/outline.json` |
| ② 角色 | 抽人物、建 cast | `characters/cast.json` |
| ③ 圣经卡 | 每角色十视图（正面/侧/背/表情…） | `cast/` |
| ④ 美术 | 场景、道具、氛围底 | `art/`、`scene-props/` |
| ⑤ 剧本 | 分集台词、旁白 | `script/script.json` |
| ⑥ 站位 | 每集人物位置与朝向 | `staging/staging.json` + `staging-report.html` |
| ⑦ 分镜 | 镜头拆分与时长 | `storyboard/board.json` |
| ⑧ 关键帧 | 逐镜出图 | `frames/E01-01.jpg` … |
| ⑨ 视频 | 逐段出视频（可异步） | `frames/E01-01.mp4` … |
| ⑩ 漂移检测 | VLM 八维打分，聚合帧→角色映射 | `qc-results.json` + `qc-report.html` |
| ⑪ 合集 | 每集拼一条完整 mp4 | `final/E01.mp4` |
| ⑫ 成片 | 音轨、字幕、封装 | `final/E01.mp4` + `.ass` |

**圣经卡排在美术之前**是有意的：它只依赖 `cast.json` + 世界观锚，早跑一步就能早暴露出图失败，而不是等美术铺完才发现角色画不出来。

## 一次 Run 的流转，和三条兜底

![一次 Run 的运行时流转](docs/流程图_运行流程.png)

顺利路径是主线；真正决定好不好用的是三个判定点与三条兜底：

- **模型挂了** → 故障转移链自动切下一个 profile；key 池轮询；总预算封顶。
- **单图 8–9 分钟超时** → 转异步兜底，回调用 HMAC-SHA256 验签，资产登记进账、不重复烧。
- **关键帧部分失败** → 按镜头记账，只补失败的那几个，不重跑全量。

## 产物长什么样

一次 run 全落在 `output/run-<时间戳>-<id>/`，同级全是同级证据，不藏东西：

```
run-.../
  run.json            这一跑的身份证（步数、状态、耗时）
  input.txt           原始输入
  outline/ script/ characters/ cast/ art/ scene-props/
  staging/ storyboard/ frames/ final/
  report.html         总报告
  qc-report.html      漂移检测视图
  staging-report.html 站位（单文件内联，双击即看）
  writeback-impact.json  画布改顺序后的影响范围
  run.log             日志
  .beat.jsonl         步骤心跳（P60：这一步跑到哪了）
```

## 断点续跑与重启的区别

- **「🔄 重启」**：原地重启当前这条记录，不新建子任务。
- **分步子任务**：只重跑 `stage_plan` 点名的阶段。
- **主任务 / 续跑**：全量 ①~⑫ 断点续跑。
- 任务详情里的「步骤」只属于本次执行；报告 / 合集与六步向导完成度是**产出目录级共享**。

---

# 五、五条支路：一条片子一类活

支路定义在 `webapp/lanes/registry.py`，中文名与顺序在 `webapp/lane_scope.py`。五条共用 `/lanes` 一个页面，顶部 tab 切。

| 支路 | 中文名 | 输入 → 产物 | 出片 | 状态 |
|---|---|---|---|---|
| `talk` | 图形口播 | 口播稿 → 语音轨 → 图形编排 → 图板 → 合成；`voice/ frames/ final/ boards/` | 是（**0 次 AI 视频调用**） | 开 |
| `codev` | 代码视频 | 剪辑表 → 场景 → 逐帧 → 接触表 → 配乐 → 合成 | 是（**0 次模型调用、0 份素材**） | 开 |
| `reverse` | 拆片分析 | 参考片 → 切镜 / 响度 / 语速画像 → `pace_baseline.json` | 否（只出画像，**只读**） | 开 |
| `cut` | 轻剪辑 | 源片 + 剪辑单 → 真切真拼 → `final/E01.mp4` + `bundle/edit.json` | 是（只写自己的 output_dir） | 开 |
| `persona` | 数字人出镜 | 口播稿 + AI 人物 + 口型同步 | 是 | **关**（2026-12-20 单句门禁未通过：嘴唇不张合、280× 实时，暂不立项） |

`drama`（剧情短剧）不走支路工作台，走上面那条老管线；`/api/lanes/jobs` 缺省不含它，混显要去主管线列表看。

![支路工作台](docs/readme/ui-lanes.png)

## 口播（talk）

- **填什么**：把口播稿粘进来，按句切分（一句一个图板，句子之间换行更清楚）。表单实时算字数 / 句数 / 预计时长 / 预计图板 / 批量篇数。
- **几个真会影响的参数**：
  - 音色：14 个中文音色（edge-tts），默认「云希·男声（沉稳）」。
  - 语速：`+18%` 是实测最顺的一档（`+0%` 只有 244 字/分，`+18%` ≈ 275 字/分）。
  - 画幅 16:9 / 9:16；美术风格八套（每套都标了安全区：几套超出安全线，页面会提示代价）。
  - 渲染通道：`auto`（能起 Chrome 就 html，否则 pil）/ `pil` 静帧（快、稳）/ `html` Chrome 逐帧（板会动，约 2 分钟一条 40 秒片）。
  - 镜头动效：只对 pil 生效，`kenburns` 每镜 3% 缓推/拉，`still` 纯静帧。
  - 插画上限：默认 6 张。覆盖率档会说「想画几张，这里再压一道」——`0` 就是不限。
- **产物**：`final/E01.mp4` + `voice/*.mp3` + `boards/` + `frames/*.jpg`。
- **详情页**会告诉你这次哪几步真跑了（P166 起的「本次 N 步全部重算」），以及目录里每一件是什么、多大、重算还是复用。

## 代码视频（codev）

- **填什么**：一张结构化剪辑表（JSON）。看不懂的表宁可拒，也不会渲出一条「默认片」——「一句话」与「简报」两档要先把话拆成镜头，那是上游的事。
- **风格**：`signal` / `archive` / `cold`。
- **配乐与接触表**默认都开（默认关的代价是让人自己发现「原来还能有声音」）。
- **确认门**：默认**关**。开了就在接触表上停一次等人确认（等 900 秒，超时判定人不在，把工作槽让出来）。
- **试片**：`codev_preview` 秒数为 0 表示渲整段；想先看一眼就填 3。

## 拆片分析（reverse）

只读。给一段参考片，切镜、量响度、算语速，出一份 `pace_baseline.json`。这份基线之后可以被口播支路的「参考基线」下拉直接套用——用它的镜长、语速、段落节奏，而不是凭感觉说「这条太快了」。

## 轻剪辑（cut）

源片 + 剪辑单（`0-3.2 / 0:03.2-0:07.8 / 20.4-end` 这种一行一条），真切真拼，统一重编码保证 copy 拼接不断。**只写自己的 output_dir**。

## 列表、筛选与批量

![支路列表与批量](docs/readme/ui-lanes-list.png)

- 搜索：id、标题、状态（跑/排队/完成）、原因、目录、画幅、体检，六个词可叠加；右侧「清空」。
- 批量：勾选（行首方块）→ 全选筛出的 N 条 / 删除选中；顶部有「诊断 N」把这次的问题收进浮层。
- 每行标：缩略图、状态、任务号、时间、画幅、时长/句数/图板数、TTS 与语速、校验结果、体检结论标签。

## 详情页

![详情页](docs/readme/ui-detail.png)

一条口播的详情页分三层：**上面播放器**（成片 61 MB 直接播）、**右边分镜**（60 格缩略图，点缩略图跳到对应镜）、**左边这一跑的账**（产出目录、语音、时长、画幅、氛围底、镜头、提案、规模、字幕校验、成片、校验时间）。

点开的耗时（P179 实测，1440×1000）：划过再点 **23 ms** 看见画面；8 秒内再点同一条 **零重拼**（详情 DOM 原地复用）。

---

# 六、多模型配置中心

出图 / 出视频 / 十视图 / TTS 按 profile 切换，每个 profile 可以配多个 key（key 池轮询）。

| profile | 用途 |
|---|---|
| `agnes` | 出图主力 |
| `ark`（豆包） | 文本与部分图 |
| `openai` | 兼容 OpenAI 协议的任意端点 |
| `seedance` | 视频 |
| `comfyui` | 本地 ComfyUI（可选） |

- **故障转移**：配置页「🔀 故障转移」卡片可开关 + 拖拽编排对话/图片/视频的优先级；主模型失败自动切下一个。
- **预算**：总预算上限，超了停手而不是继续烧。
- **TTS**：`tts-edge`（本地免费）或 `tts-gateway`（本机网关）。真正决定音频的是 engine，`model_id` 只作为请求体字段传给网关。

---

# 七、常见问题

**1. 端口被占**：`python webapp/server.py --port 8801`，浏览器跟着换端口。启动脚本里的 8765 只是默认值。

**2. 页面打开了但列表空的**：先看概览页「运行环境」卡片；再看 `webapp/.jobs/jobs.db` 是否存在（任务状态唯一数据源）。

**3. 测试跑起来全 None / rc=1**：真机项要 `NODE_PATH` 指向装着 playwright 的 `node_modules`，否则 `require('playwright')` 直接失败。

**4. 口播没声音**：⑫ 的 TTS 有两种 engine；`edge-tts` 要能联网（或本地包），网关模式要 8796 在跑。页面「整条轨没声音就算失败」——它不会给你一条静音片装成功。

**5. 图板是纯色块**：`talk_render` 落到了 `pil` 且没开动效（`kenburns`），或者插画上限被压到很低。渲染通道改成 `html` 会有动效，但要付出时间。

**6. 视频一段一段出、没有整集**：⑪ 合集只认 `board.json` 的顺序；`frames/episodes.json` 缺失就按目录拼。单集重跑只重拼该集。

**7. 磁盘涨得快**：`output/` 是全部产物（历史上到过 22 GB）。概览页「清理旧 run」按保留策略删；`--force` 类操作前先看 `run.json` 里这一跑做了什么。

**8. 画布改了顺序，报告没变**：改完要落 `writeback-impact.json`，报告顶部才会常驻提示「哪些集需重拼、哪些镜需重出」。画布服务（8080）要单独起。

**9. 桌面端启动慢**：P164–P165 做过一轮（骨架先出、直探活），仍受缓存与磁盘影响；Electron 缓存可用 `scripts/p164_clean_electron_cache.ps1` 清。

**10. 想看某一步到底花了多久**：任务详情有分段账（P39 起），支路列表有「近期中位耗时」。

---

# 八、打包成安装程序

```bash
# Windows（开发机执行）→ installer-output/Shuhao Studio Setup 1.0.0.exe
scripts\installer\build-win.bat

# macOS（必须在 Mac 上执行）→ installer-output/Shuhao Studio.dmg
bash scripts/installer/build-mac.sh
```

**原理**：安装包内自带 Python 3.13（含 Pillow / edge-tts / python-docx）、Node、ffmpeg。首次启动时 Electron 把只读的 `resources/project/` 同步到用户数据目录（Win `%APPDATA%/shuohao-studio-desktop/project`，mac `~/Library/Application Support/shuohao-studio-desktop/project`），之后产物、任务库、配置、在线编辑的 SKILL.md 都写在这份可写副本里，所以装到只读目录也能跑。升级只覆盖非保护文件。

**注意**（体积数字为 2026-12-14 实测，未复核）：

- 解包约 600 MB，安装包约 160 MB（主要是 ffmpeg 与 Python）。
- 未做代码签名：Windows 首次运行触发 SmartScreen，点「更多信息 → 仍要运行」；macOS 需右键 → 打开，或 `xattr -d com.apple.quarantine`。
- 构建中间产物 `webapp/electron/runtime/` 与 `installer-output/` 已进 `.gitignore`。
- Shell 脚本可用 `SHUOHAO_PYTHON_SRC`、`SHUOHAO_SITE_PACKAGES`、`SHUOHAO_NODE_SRC`、`SHUOHAO_FFMPEG_SRC` 指定本机已有二进制，避免重复下载。

---

# 九、架构

![分层架构](docs/流程图_代码架构.png)

> 这张图 P187 重画过：端口写的是本线在跑的 8799，领域层按当前十六步列全（旧图是当时的十二格），右下角补上了已经拆出来的五个子包。步数细节仍以第四节为准。

六个层次，自上而下单向调用：

| 层 | 职责 | 落点 |
|---|---|---|
| L1 表现 | Web 前端、Electron 壳、报告页 | `webapp/static/`、`webapp/electron/` |
| L2 接口 | 路由表（exact / prefix 两套）、十二步统一接口、静态产物出口 | `webapp/server.py` 路由总表 |
| L3 编排 | Run 编排、任务记账、预算与故障转移、异步回调接收 | `webapp/handlers_*.py` |
| L4 领域 | 每一步一个模块，能单独替换与单测 | `scripts/`、`skills/` |
| L5 适配 | 文本/图片/视频客户端、VLM 质检、ffmpeg 封装 | `scripts/media/` |
| L6 基础设施 | 配置与凭据、run 目录、画布写回、测试 | `webapp/config.json`、`output/`、`tests/` |

**为什么这么分**：重构前是一个 7871 行的 `server.py`、138 个平铺函数、48 个全局可变状态——加一步、改一步、测一步都得碰那个大函数。现在加一步只需新增一个领域模块 + 在路由表加一行，不动别处。

请求路径：浏览器 → 路由表 → handler → 领域模块 → 适配层 → 外部服务或 ffmpeg。

---

# 十、目录地图

```
webapp/                服务端与前端
  server.py            路由总表；/lanes 在 3039 行注册
  handlers_*.py        按域拆的 handler（jobs / lanes / …）
  lanes/               支路内核：registry（支路规格）、talk、codev、reverse、cut、persona
  lane_scope.py        支路口径表（谁能看到谁的任务）
  static/              lanes.html + lanes.js（支路工作台）、jobs.js（主管线列表）、index.html（控制台）
  electron/            桌面壳（package.json 里是 electron-builder 配置）
  config.json          开关（gitignored）
  credentials.json     密钥（加密，gitignored）
scripts/               各阶段脚本
  media/               媒体原语层（ffmpeg 封装、探测、拼装）
  installer/           打包脚本
  runtime_deps.py      环境自检
skills/                技能包（fork 自 shuohao-skills，见「许可」）
tests/                 287 项；python tests/run_all.py 一键跑
canvas/                无限画布服务端侧
baselines/             演算基线（pace_baseline 等）
docs/                  批次报告与证据；索引见 docs/README.md
output/                产物（忽略入库）
webapp/.jobs/          jobs.db（SQLite，唯一数据源）+ 历史 json 镜像（忽略入库）
```

---

# 十一、数据与状态

- **任务状态**：只写 `webapp/.jobs/jobs.db` 的 `jobs` 表。`webapp/.jobs/<前8位>.json` 降级为双保险镜像：运行中最新快照会 mirror 过去，启动时**不会**被它覆盖 DB。早期一批历史镜像标 `archived=1` 软归档（数据保留、列表不显示，`GET /api/jobs/archived` 可查）。
- **密钥**：环境变量优先；`credentials.json` 加密存储；任务配置里的密钥入库前脱敏。
- **run 目录**：`output/run-<时间戳>-<id>/`，见第四节的结构。支路 run 也一样，只是子目录按支路不同（口播有 `boards/`，代码视频有 `audio/`）。
- **支路口径**：`writes`/读取范围由 `lane_scope.py` 的 `ENDPOINTS` 表统一定义——支路之间默认互相看不见，`drama` 走老口径。

---

# 十二、加一条支路要改哪六处

以新增 `foo` 支路为例（依据 `lane_scope.py` 顶部注释、`server.py` 白名单与 `selftest_p80_batch.py` 的守卫）：

1. **`webapp/lanes/registry.py`**：往 `LANES` 加一项——`label`、`desc`、`enabled`、`steps`（指向 `<module>:PIPELINE`）、`dirs`、`checks`、`default_cfg`。
2. **`webapp/lane_scope.py`**：`LANE_ORDER` 加位置、`LANE_LABELS` 加中文名、`ENDPOINTS` 里每个消费点表态（这一行不写，守卫测试会失败）。
3. **`webapp/handlers_lanes.py`**：提交字段归一与详情分支（各支路一条 `GET /api/job/<jid>/<lane>`，不复用同一条），要进列表摘要就加 `_<lane>_summary`。
4. **`webapp/static/lanes.js`**：提交表单、行摘要、详情渲染三块（详情那块按 `detailSub` 分流）。
5. **`webapp/server.py` 的 `_PIPELINE_CFG_KEYS` 白名单**：新支路的每个配置键都要列进去。**不列 = 表单填了静默失效**，一句报错都没有（P86 / P87 / P129 反复踩）。这条最容易漏，因为它不在 `lanes/` 目录里。
6. **`tests/lanes/selftest_p80_batch.py`**：口径守卫会检查新入口是否在表里表过态。

顺序别倒过来：先 registry + lane_scope，再 handler，最后前端——中间任何一步缺了，页面会拿到 400 而不是默默渲染一个空壳。

---

# 十三、测试

```bash
python tests\run_all.py                 # 全跑
python tests\run_all.py --only lanes,webapp   # 只跑两类
python tests\run_all.py --list          # 只看清单（不跑，秒级）
python tests\run_all.py -q              # 只打失败明细 + 汇总
python tests\run_all.py --timeout 900   # 单个测试超时秒数（默认 600）
```

- 规模：**287 项，实测 1175 秒（19.6 分钟）**（2026-01-01 全量）。分类：pipeline / script / stage / image / video / finalize / model / webapp / canvas / lanes / skills。
- 根级 `tests/test_*.py`（8 个：talk 切句/动效、reverse 基线、并发闸门、模板库、两条渲染通道）**已进套件**，归 `lanes` 分类（166 项）；只有 `smoke_*.py` 两个是真起任务跑片的冒烟脚本，要手动跑。
- **两条环境变量缺一条就出一批假红**：

```powershell
$env:NODE_PATH   = '<装着 playwright 的 node_modules 目录>'   # 真机项；不设则断言全 None、rc=1
$root = (Get-Location).Path
$env:PYTHONPATH  = "$root\scripts;$root\webapp;$root\webapp\lanes;$root\tests\lanes;$root\tests;$root\canvas"
```

  第二条是因为 `run_all.py` 起子进程时只补了 `SHUOHAO_SKILLS_DIR`、**不注入 `webapp`/`scripts` 路径**。
  实测：`selftest_p127_batch` / `selftest_p128_batch` 缺它时 `No module named 'handlers_lanes' / 'codev_hi'`，
  补上后 163 项全过——那不是回归。

- **红项会浮动，别把清单当契约。** 本轮（两条变量都按上法）实测 276 过 / 11 败，其中 2 项是上面那条环境假红；
  真正红的 9 项：`selftest_outline_token_budget`、`selftest_video_p1`、`selftest_video_theme_and_ref_fallback`、
  `selftest_model_manifest`、`selftest_p15_fallback`、`canvas/selftest_api`、`selftest_canvas_writeback`、
  `selftest_writeback_impact`、`selftest_p165_batch`（分段账时序）。判断回归看「本轮比上轮多了谁」：
  P179 那轮红的 `selftest_qc_timeout_resume`、`selftest_grade_concat`、`selftest_video_async_e2e`、`selftest_p178_batch` 本轮已通过。

---

# 十四、环境变量

| 变量 | 作用 | 不设时 |
|---|---|---|
| `SHUOHAO_PYTHON` | 桌面端拉起 server 用的 Python 绝对路径 | 回退 `python` / `python3`（等价兜底：`webapp/electron/local-config.json` 的 `python` 字段） |
| `SHUOHAO_AI_ROOT` | 本机 AI 资产根（MuseTalk、lipsync-env、ffmpeg 便携版） | 按脚本位置上溯推导 |
| `SHUOHAO_SKILLS_DIR` | 技能目录 | `<项目根>/skills` |
| `LANES_ROOT` | 项目根（测试用） | 按测试文件位置上溯 |
| `FFMPEG_BIN` | ffmpeg 可执行文件 | `vendor/ffmpeg/` → `ffmpeg-static` → 系统 PATH |
| `ELECTRON_USERDATA` | 桌面壳数据目录（缓存清理脚本用） | 系统默认用户数据目录 |
| `TEN_VIEW_DIRECT_PRIORITY` | 十视图直出优先级 `img2img` / `txtonly` | `img2img`（非法值自动归一回默认，不会停摆） |
| `SHUOHAO_SCOPE_LOG_SEC` | 列表口径账 `list_scope.jsonl` 的节流秒数（`0` = 每行都写） | `30` |

---

# 十五、脱敏与公开准备

这个仓库将来可能给别人看，所以有两道硬闸：

1. **代码里不固化作者本机路径**：默认目录一律「环境变量优先 + 相对项目根推导」（`scripts/finalize.py`、`scripts/scene_render_pw.js`、`webapp/lanes/persona_lib.py` 都已按这个改）。
2. **报告过脱敏闸门才算完成**：正文 ≥1000 汉字；六类敏感串（作者用户名、Windows 用户目录、项目根旁的 AI 资产根、工作盘、本地回环地址、Electron 的 AppData 路径）命中数必须为 **0**。词表以项目内检查脚本为准（`tests/lanes/` 与 `tests/webapp/` 各有一份，改词表要几处一起改，别在报告里把词表本身抄一遍）。本地服务绑定回环地址属正常工程写法，报告里要单独说明口径。

---

# 十六、分支与提交约定

- 远端：`ssh://git@ssh.github.com:443/myh0420/shuohao-studio-next.git`
- **`main` = 只读基线**（`ea8e308`，对应「P154 之前」那个版本），一行都不改，留作对照。
- **`lanes` = 迭代线**，P155 之后的全部改动都在这里；日常 commit / push 走这条。
- 首次入库（`d60c7c0`）补了 `.gitignore`（`.deps/`、`logs/`、`cache/`、`.cache/`、`webapp/electron/build/`、`docs/**/*.mp4|mov`）并做全仓脱敏。
- 提交前至少跑 `node --check` + 改到的那几个单测；要动公共面（registry / lane_scope / 路由表）就整套跑。

---

# 十七、文档

| 文档 | 内容 | 最后更新 |
|---|---|---|
| **[docs/README.md](docs/README.md)** | 190+ 篇批次报告的分类索引（按「我要查什么」找，不按编号找） | 2027-01-01 |
| [USAGE.md](USAGE.md) | 老 12 步管线的完整使用说明、多模型配置中心、故障排查（**尚未覆盖 /lanes 支路**） | 2026-12-17 |
| [tests/README.md](tests/README.md) | 测试分类与写法约定（**项数与耗时已过期，以本文的 287 项/30 分钟为准**） | 2026-12-21 |
| [INTEGRATION.md](INTEGRATION.md) | Phase 1–6 历史设计决策（截至 2026-11-26，此后改动见 `docs/P*.md`） | 2026-11-26 |
| [docker/README.md](docker/README.md) | Docker 部署定义（本机未装 Docker，纯定义文件） | — |
| [skills/\*/SKILL.md](skills/) | 各技能内部文档 | — |

---

# 十八、许可与署名

内置的 `skills/` fork 自开源项目 [shuohao-skills](https://github.com/eternityspring/shuohao-skills)，感谢原作者。本仓库代码与技能改动均按 **Apache License 2.0** 分发：许可全文见 [LICENSE](LICENSE)，原作者署名与改动声明见 [NOTICE](NOTICE)。

fork 之后新增了 character-qc / character-refs / novel-staging / shot-recipes，并改动了质量门、修复端与报告面板，这些改动同样适用 Apache 2.0。

---

# 附录 A：术语表

| 词 | 意思 |
|---|---|
| **run** | 一次完整执行，落在 `output/run-<时间戳>-<id>/` 一个目录里 |
| **支路 / lane** | 一类活（口播、代码视频、拆片、轻剪辑、数字人），各有自己的管线与产物目录 |
| **圣经卡 / 十视图** | 每个角色的十个角度定妆图，供后续关键帧保持一致 |
| **图板 / board** | 口播支路的画面单元，一句一板；`boards/`、`frames/` 下是它 |
| **接触表 / contact sheet** | 把多镜几帧排成一张总览图，用来「先看一眼再决定烧不烧」 |
| **门 / gate** | 停在某步等人确认的开关（如代码视频的接触表确认门） |
| **判冻** | 判断进度条是不是真的在动（面积法），而不是靠「看起来在跑」 |
| **预热 / warm** | 提前把摘要、缩略图算好，滚动到时不再等 |
| **时间线 / timeline** | 一集内每镜的起止与拼接顺序，详情页「时间去哪了」就是它 |
| **骨架 / skeleton** | 数据还没回来时先画的占位结构，避免白屏 |
| **演算基线 / pace_baseline** | 拆片分析产出的镜长、语速、节奏画像，可套用到口播 |
| **漂移检测** | VLM 八维打分，检查成片画面是否偏离角色卡与场景设定 |
| **步骤心跳 / beat** | 每一步的运行痕迹（`.beat.jsonl`），用来判断卡住还是慢 |

---

# 附录 B：命令速查

```bash
# 起服务
webapp\start-webapp.bat                     # 8765
python webapp/server.py --port 8801         # 换端口

# 环境自检
python scripts\runtime_deps.py check

# 全量测试（约 30 分钟；真机项先设 NODE_PATH）
python tests\run_all.py
python tests\run_all.py --only lanes,webapp -q

# 单跑支路的纯函数测试（不出片，秒级）
python tests\test_talk_plan.py
python tests\test_reverse_baseline.py

# 画布（可选，8080）
cd canvas && python -m http.server 8080

# 打包
scripts\installer\build-win.bat
bash scripts/installer/build-mac.sh
```
