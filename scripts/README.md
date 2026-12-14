# 全链路流水线脚本

## 概述

这两个脚本把从小说原文到视频成品的完整流程串联成一条命令：

```
小说原文 → ①大纲 → ②角色 → ④美术 → ⑤剧本 → ⑥站位 → ③圣经卡 → ⑦分镜 → ⑧报告 → ⑨视频 → ⑩漂移检测
```

## 文件说明

| 文件 | 平台 | 说明 |
|------|------|------|
| `run-full-pipeline.ps1` | Windows PowerShell | Windows 版本 |
| `run-full-pipeline.sh` | Linux/macOS Bash | Unix 版本 |
| `convert-to-agnes.py` | Python 3.8+ | Seedance/H3 提示词转 Agnes 格式；`--genre/--look` 决定视频风格前缀 |
| `generate-video.py` | Python 3.8+ | Agnes AI 视频生成包装器 |

## 使用方法

### Windows (PowerShell)

```powershell
cd <repo-root>\scripts
.\run-full-pipeline.ps1 `
  -Novel "<你的小说目录>/尘镜归墟/novel.txt" `
  -Output "<你的小说目录>/尘镜归墟/短剧制作" `
  -Episodes 5 `
  -EpisodeSeconds 120 `
  -Genre "仙侠古风" `
  -Look xianxia-cinematic
```

### Linux/macOS (Bash)

```bash
cd /path/to/shuohao-studio-next/scripts
./run-full-pipeline.sh \
  --novel /path/to/novel.txt \
  --output /path/to/output \
  --episodes 5 \
  --episode-seconds 120 \
  --genre "仙侠古风" \
  --look xianxia-cinematic
```

## 参数说明

| 参数 | 必填 | 默认值 | 说明 |
|------|------|--------|------|
| `--novel` / `-Novel` | ✓ | | 小说原文路径（.txt 或 .docx） |
| `--output` / `-Output` | ✓ | | 输出目录 |
| `--episodes` / `-Episodes` | | 5 | 总集数 |
| `--episode-seconds` / `-EpisodeSeconds` | | 120 | 单集时长（**秒**）—— 全链路唯一口径，与 webapp 新建任务页一致 |
| `--duration` / `-Duration` | | 未指定 | 遗留兼容：单集时长（分钟）；给了就 ×60 换算成秒，建议改用上面的秒参数 |
| `--genre` / `-Genre` | | "仙侠古风" | 题材（决定爽点类型） |
| `--look` / `-Look` | | "xianxia-cinematic" | 画风（参见 `character-refs looks`） |
| `--prompt-lang` / `-PromptLang` | | "zh" | 提示词语言（zh/en） |
| `--skip-character-refs` | | | 跳过圣经卡生成（只出文本） |
| `--skip-scene-props` | | | 跳过场景/道具出图（只出提示词） |
| `--skip-video-generation` | | | 跳过视频生成 |
| `--skip-drift-qc` | | | 跳过漂移检测 |

## 输出结构

```
<output>/
├── input.txt              # 提取的小说文本
├── outline/
│   └── outline.json       # ① 改编大纲
├── characters/
│   └── cast.json          # ② 角色设定
├── art/
│   └── art.json           # ④ 美术设定
├── script/
│   └── script.json        # ⑤ 剧本
├── staging/
│   └── staging.json       # ⑤ 开场站位
├── cast/
│   ├── 沈砚/              # ⑥ 角色资产
│   │   ├── asset.json
│   │   └── default/
│   │       └── ten-view.v1.png  # 十视图圣经卡
│   └── 苏泠/...
├── storyboard/
│   ├── board.json         # ⑦ 分镜表
│   └── E01-01/            # 各段文件夹
├── frames/                # ⑨ 视频投产包
│   ├── seedance-manifest.json
│   ├── E01-01/
│   │   ├── seedance.md    # 原始 Seedance 提示词
│   │   ├── agnes-prompt.json  # 转换后的 Agnes 格式
│   │   └── E01-01.mp4     # 生成的视频
│   └── ...
├── qc-results.json        # ⑩ 漂移检测结果
├── qc-report.html
└── report.html            # ⑧ 合成报告
```

## 各步骤说明

### ①→⑤ 文本链路（全自动，无需干预）

这些步骤只产文本/JSON，用当前会话的模型额度，零 API key 依赖。

### ④b 场景/道具出图（可选）

- 调用 `agnes_sceneprops.py` 批量生成 PNG
- 需要 `AGNES_API_KEY` 环境变量
- 产出 `$OUTPUT/scene-props/S01.png`、`P01.png` 等
- 自动回填 `art.json` 的 `image.sheet` 字段
- 分镜报告可直接引用这些图
- 跳过：加 `--skip-scene-props`

### ③ 圣经卡生成（需要视觉 API）

- 调用 `character-refs` 的 `gen ten-view` 命令
- 需要配置视觉 API（OpenAI / agnes / ComfyUI）
- 产出十视图 PNG 卡，用于角色一致性

### ⑦ 分镜编排（全自动）

- 调用 `novel-storyboard seed`
- 自动注入 staging 走位句到 board.json 的 blocking 字段
- 自动注入 `--char-refs` 路径，让 gate 19 通过

### ⑧ 合成报告（全自动）

- 调用 `shuohao-report` 合并所有面板
- 如果检测到 `frames/qc-results.json`，自动加入漂移检测面板

### ⑨ 视频生成（Agnes AI）

**新能力**：现在支持自动视频生成。

流程：
1. 导出 Seedance 投产包（提示词 + 引用图）
2. 对每段调用 `convert-to-agnes.py` 转换提示词格式
3. 调用 `generate-video.py` 提交 Agnes API 生成视频
4. 下载生成的视频到 `frames/<segment>.mp4`

依赖：
- `AGNES_API_KEY` 环境变量
- `HTTPS_PROXY` 环境变量（本机代理走 127.0.0.1:61613）

### ⑩ 漂移检测（需要视觉 API）

- 调用 `character-qc scan` 批量检测生成帧
- 需要配置视觉 API 用于 VLM 比对

## 跳步选项

如果只想跑文本链路，不生成图片：

```powershell
.\run-full-pipeline.ps1 -Novel "novel.txt" -Output "output" --skip-character-refs --skip-video-generation
```

如果已经有视频帧，只想做漂移检测：

```powershell
.\run-full-pipeline.ps1 -Output "output" --skip-character-refs --skip-video-generation
```

## 故障排查

| 错误 | 原因 | 解决 |
|------|------|------|
| `outline 生成失败` | 小说文本太长超出模型上下文 | 分段处理或缩短文本 |
| `cast 生成失败` | cast.json 格式不对 | 检查 outline.json 是否有 `characters` 字段 |
| `圣经卡生成失败` | 没有配置视觉 API | 设置 `AGNES_API_KEY` 或编辑 `config.local.json` |
| `storyboard 生成失败` | staging.json 缺失 | 先跑 staging 步骤 |
| `report.html 未生成` | 某些环节失败 | 检查日志，确认各 JSON 文件存在 |
| `视频生成失败: HTTP 401` | AGNES_API_KEY 未设置或无效 | 检查环境变量 `echo $env:AGNES_API_KEY` |
| `视频生成失败: 429` | 限流 | 等一会儿重试，或降低并发 |
| `视频生成超时` | 队列拥堵 | 当前任务排队中，稍后查询 status |
| `上游视频队列已满 HTTP 503` | 网关队列满，**不是首帧入参不支持** | 等 30s 重试；现在只有限流/明确拒绝首帧入参才回落文生视频，503/429/超时**不丢首帧**（`provider_gen.py::is_ref_unsupported_error`） |

## 视频生成详细说明

### 环境配置

```powershell
# Windows PowerShell
$env:AGNES_API_KEY = "你的API密钥"
$env:HTTPS_PROXY = "http://127.0.0.1:61613"
```

```bash
# Linux/macOS Bash
export AGNES_API_KEY="你的API密钥"
export HTTPS_PROXY="http://127.0.0.1:61613"
```

### 单独测试视频生成

```bash
# 测试 convert 脚本
python convert-to-agnes.py --seedance path/to/seedance.md --out prompt.json

# 带题材/画风（视频风格前缀跟本题材，不写死古装仙侠）
python convert-to-agnes.py --seedance path/to/seedance.md --genre "都市现实悬疑" --look cinematic --out prompt.json

# 测试 generate-video 脚本（dry-run 模式，不真正生成）
python generate-video.py --prompt-text "你的提示词" --out test.mp4 --duration 5 --dry-run

# 真实生成
python generate-video.py --prompt-text "你的提示词" --out output.mp4 --duration 5
```

`--genre` / `--look` 经 `video_style_prefix()` 转成 prompt 前缀，流水线侧由
`board.py::_enrich_agnes_prompts` 按本任务 `default_genre` / `default_look` 自动传入；
不填用中性前缀（**不再**默认写成古装仙侠，都市题材曾因此出成古装）。

### 提示词转换示例

输入（Seedance 格式）：
```
@[图片1] = S02
@[图片2] = 沈砚·身份圣经卡

【人物关系与构图逻辑】
沈砚立于浓雾栈桥，腰间石刀与火纹河石随呼吸轻晃

【镜头1】
焦距：35mm
机位：正面平视
构图：中心构图
运镜：固定镜头
景别：中景
画面：正面中景定格
台词：{}
视线落点：前方雾中
焦点：沈砚
稳定性：稳定

【镜头2】
焦距：50mm
机位：正面
构图：中心
运镜：推镜
景别：特写
画面：推近特写
台词：{}
视线落点：镜头
焦点：沈砚面部
稳定性：稳定

<木桨划水声、远处鸟鸣>
（古琴泛音）
```

输出（Agnes 格式）：
```json
{
  "prompt": "真人电影感，古装仙侠，写实画质，电影级调色，16:9 横画幅，沈砚立于浓雾栈桥，腰间石刀与火纹河石随呼吸轻晃。环境音效：木桨划水声、远处鸟鸣。背景音乐：古琴泛音。镜头【中景】；固定镜头；正面中景定格；焦距35mm、机位正面平视、构图中心构图。镜头【特写】；推镜；推近特写；焦距50mm、机位正面、构图中心。",
  "refs": {
    "declared": {
      "1": "S02",
      "2": "沈砚·身份圣经卡"
    }
  }
}
```

`refs` 的两种子键含义不同，不要混写：

- `declared`：seedance.md 里「@图片N = 某某」的**图注声明**（这张图代表谁/哪个场景）；
- `image` / `images`：⑨ 流水线**实际传给引擎**的参考图路径（相对 run 根，如
  `frames/E01/E01-01-c1.png`）。纯文生视频时 `refs` 为空对象 `{}`。

## 下一步

1. **跑完整链路**：`.\run-full-pipeline.ps1 -Novel "小说.txt" -Output "output"`
2. **检查 report.html**：确认大纲→角色→剧本→分镜逻辑连贯
3. **查看生成视频**：在 `frames/` 目录下找到 MP4 文件
4. **漂移检测**：如果生成了多帧视频，运行 `character-qc scan`

## 相关文件

- `convert-to-agnes.py` — 提示词格式转换器
- `generate-video.py` — 视频生成包装器
- `run-full-pipeline.ps1` — Windows 主脚本
- `run-full-pipeline.sh` — Linux/macOS 主脚本
- `USAGE.md` — 详细使用指南
- `INTEGRATION.md` — 架构文档

## Web UI（浏览器界面）

提供了基于浏览器的可视化操作界面，零依赖（纯 Python stdlib）。

### 启动

```powershell
# Windows：双击启动
cd <repo-root>\webapp
.\start-webapp.bat

# 或命令行
python webapp/server.py --port 8765
```

```bash
# Linux/macOS
cd /path/to/shuohao-studio-next/webapp
./start-webapp.sh
# 或
python3 webapp/server.py --port 8765
```

### 界面功能

| 页面 | 功能 |
|------|------|
| **概览** | 任务统计、最近任务列表 |
| **新建任务** | 粘贴小说原文、配置参数（集数/题材/画风）、提交任务、实时进度 |
| **任务列表** | 查看所有任务状态、下载报告/视频 |
| **配置** | 🤖 **多模型选择**、🔑 API Key 管理、🌐 Proxy 设置 |

### 多模型配置

支持 5 个模型 Profile，可自由切换图片/视频生成默认模型：

| Profile | 图片 | 视频 | 说明 |
|---------|------|------|------|
| `agnes` | ✓ | ✓ | Agnes AI（默认） |
| `openai` | ✓ | ✗ | OpenAI GPT Image |
| `seedance` | ✗ | ✓ | ByteDance Seedance (fal.ai) |
| `minimax_h3` | ✗ | ✓ | MiniMax H3 |
| `comfyui_local` | ✓ | ✓ | ComfyUI 本地部署（无需 key） |

配置方式：
```bash
# 命令行设置默认模型
python webapp/model-config.py set image openai
python webapp/model-config.py set video seedance

# 查看当前配置
python webapp/model-config.py list

# 设置 API Key
python webapp/model-config.py credentials agnes sk-xxx

# 测试模型连接
python webapp/model-config.py test image
```

**免 key 引擎（ComfyUI / 本地网关）可直接进故障转移链**：`provider_gen.py` 把 `comfyui_local`、`media-gateway` 视为免 key 引擎——只要 profile 被设为主模型、或写进图片/视频的 `<type>_order`（经配置页「🔀 故障转移」卡片或 `server.py::get_fallback_chain` 派生），即使 `credentials` 为空、无环境变量，也会用占位池放行并真正调用本地/内网服务（其适配器本就不发送 Authorization 头）。因此 ComfyUI 这类本地工作流可排在 agnes/openai 之后做兜底出图/出视频，无需配置任何 key。

**ComfyUI 通道的两条约定**（`scripts/provider_gen.py` 公共层）：

- ⑥ / ⑧ 进链前先 `comfy_local_ready()` 探 8188 的 `/system_stats`；没起就跳过，不空转重试。`studio_tenview.py` 也复用同一份 checkpoint 探测 / 工作流构造 / 上传 / 轮询，不再各写一份。
- `profiles.comfyui_local.image.ipadapter` 是 **IP-Adapter 身份锁开关，默认 `false`**。关闭时 `build_comfy_workflow()` 产出与旧版逐字一致的 7 节点纯文生图工作流，参考图只写日志说明被忽略；开启时上传身份定妆图并追加 `20=LoadImage / 21=CLIPVisionLoader / 22=IPAdapterModelLoader / 24=IPAdapterApply`（FaceID 再加 `23=InsightFaceLoader`），把 `KSampler.model` 从 checkpoint 直连接改到 apply 输出。模型名、节点名都在 `models.json` 里，代码不写死权重文件名；开启但插件/模型未就绪会直接报错，不静默降级。启用前提与显存账见 `USAGE.md`「ComfyUI IP-Adapter」。

**三网关入站契约（2026-11-09 核对 `gateways/三网关API使用示例.md`）**：⑧ 关键帧走 8798 时参考图必须放**顶层 `image` dataURI 数组**（网关用 `pack_img2img()` 翻译成上游 `extra_body.image`），⑨ 视频首帧走 8799 时 `image` 必须是**字符串且不传 `mode`**；直连 agnes 才用 `extra_body.image` / `mode="reference"`，两套协议不可混用。详见 `USAGE.md`「⑧ 关键帧 / ⑨ 视频首帧的三网关协议」。

其余几个易踩点：`_extract_image_bytes()` 对 `b64_json` / `data[].url` / `saved[].local_url` / `saved[].local_path` 逐项兜底（网关拼的本地 URL 依赖 `CFG['host']`，不能只试一次就抛）；`is_reachable()` 对纯 host 优先探 `/healthz`、带具体路径则原样探；`finalize.py --tts gateway` 现在指向**独立的 enhanced-tts-gateway（8796）**：合成前先 GET 探测一次 `/v1/audio/speech`，404 才跳过配音并告警；2026-11-15 实测该端点 200、真实合成出 MP3（网关日志显示实际 `engine=bosonai`，请求体 model 被 `model_override=higgs-tts-v3` 覆盖、voice 被忽略）。旧结论「探 8797 得到 404」已作废——8797 是 LLM 网关，本来就不提供 TTS 端点。默认 `edge-tts` 不受影响；配置页「模型选择 → TTS 配音模型」可切 `tts-edge` / `tts-gateway`（Agnes 平台无 TTS 端点，不列入）。

Web UI 配置页面也支持可视化切换和 Key 管理。

### API 端点

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/` | 前端页面 |
| GET | `/api/config` | 读取基础配置 |
| POST | `/api/config` | 保存基础配置 |
| GET | `/api/models` | 读取模型配置（profiles + defaults） |
| POST | `/api/models/default` | 切换默认模型 `{type, profile}` |
| POST | `/api/models/credentials` | 设置 API Key `{profile, key}` |
| POST | `/api/models/test` | 测试模型连接 `{type, profile}` |
| POST | `/api/storyboard/save` | 画布写回：校验段数/镜头 id 不变且无任务在跑后原子写 `board.json`，落影响清单、重渲染报告（仅本机 Origin） |
| POST | `/api/reconcat` | 按 `storyboard/writeback-impact.json` 只重拼受影响集（保留其他集清单，重渲染报告） |
| POST | `/api/run` | 提交任务 |
| GET | `/api/job/<id>` | 查询任务状态（轮询） |
| GET | `/api/jobs` | 列出所有任务 |
| GET | `/api/output/<path>` | 下载产出文件 |

## 一致性诊断 CLI（2026-11-15）

`scripts/qc_layers_cli.py` 是 ⑩ 漂移检测的四层验收离线入口：只读 `qc-results.json` 与帧目录，不重出帧、不改原有 fail/pass 结论，只另写诊断产物。

```bash
python scripts/qc_layers_cli.py score <qc-results.json> --frames <帧目录> \
    [--manifest qc-manifest.json] [--l3 qc-l3-pairs.result.json] [--board board.json] \
    [--out qc-layers.json] [--pairs-out qc-l3-pairs.json]
python scripts/qc_layers_cli.py pairs <帧目录> --out qc-l3-pairs.json     # 同段相邻帧成对计划
python scripts/qc_layers_cli.py budget <board.json>                        # 抽卡预算
python scripts/qc_layers_cli.py diagnose <attempts.json> [--board board.json]  # 三类崩点诊断
python scripts/qc_layers_cli.py selftest                                    # 20 项断言
```

配套入口：`webapp/anchor_spec.py`（中文身份锚点串 `check` / `fix` / `selftest`）、`skills/character-qc/scripts/character-qc.mjs pair-scan`（L3 相邻帧成对 VLM 检查）、`skills/novel-storyboard/scripts/novel-storyboard.mjs fix-roll-call`（点名制幂等修补）。四层权重 30 / 30 / 20 / 20、60 分及格线与四个配置旋钮见 `USAGE.md`「一致性工程」。
