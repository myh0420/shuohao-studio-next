---
name: character-qc
description: |
  生成后角色漂移自动检测：把每一张生成帧 / 分镜图，和 character-refs 出的「十视图身份圣经卡」逐维度比对，
  用视觉大模型（VLM）打 0–5 分，自动标出脸型 / 五官 / 发型 / 服装 / 标志性配饰 / 肤色 / 年龄气质 / 身材体态 的漂移，
  产出 pass / warn / fail / undetermined 报告。专治视频生成里「角色认不出人」的老大难，与具体作品设定无关。
  双做后端：视觉 API 主力 + OmniStudio 本地视觉兜底（可插拔，离线也能跑）。
  只检测、不出图；出图与出圣经卡用 character-refs，分镜编排用 novel-storyboard。
  Use when asked to 查角色漂移、角色一致性检测、脸变了没有、配饰对不对、character drift check、QA 角色。
allowed-tools:
  - Read
  - Write
  - Bash
metadata:
  version: 1.0.0
  triggers:
    - character-qc
    - 角色漂移
    - 角色一致性
    - 查脸变没变
    - 配饰对不对
    - character drift
    - consistency check
  license: Apache-2.0
  requires:
    bins:
      - node          # >= 18，只用标准库，无 npm 依赖
  runtimes:
    - claude-code
    - codex
---

## character-qc

视频 / 短剧生成里最气的就是：第一镜还是那个人，第十镜变成路人甲，身上的标志性配饰也不见了。
这个 skill 不重新出图，只做**生成后质检**——拿成品帧去比对角色「身份圣经卡」，逐维度判断有没有漂。

`{baseDir}` = 本文件所在目录。脚本 `{baseDir}/scripts/character-qc.mjs`，零依赖，`node` 直接跑。

### 它在流程里的位置

```
character-refs（出十视图圣经卡）  ──┐
                                    ├─→  novel-storyboard（编排分镜、把圣经卡当每镜主参考 -i）
视频模型生成帧  ───────────────────┘            │
                                              ↓
                                   character-qc（逐帧比对圣经卡，打漂移分）
                                              │
                                       fail → 回去重出该镜 / 该角色圣经卡
```

### 核心规则（先读懂再动手）

- **比对基准只有一张：十视图身份圣经卡。**它把正脸、三身站姿、六格表情、底部配饰拆解带压进一张卡，单卡锁全貌。QC 拿它当「标准答案」，不拿别的帧当基准（帧之间互比会越比越漂）。
- **八维度逐维打分 0–5**，加分项在 `references/drift-dimensions.md`：
  脸型骨相 / 五官 / 发型发饰 / 服装 / **标志性配饰（权重最高）** / 肤色妆容 / 年龄气质 / 身材体态。
- **配饰是头号雷区，但只对「两图都看得见的同一配饰」严格**：确认增减 / 移位 / 换材质才 ≥3 分。
  **严禁写死任何具体作品/角色的专属物件或伤疤**——本剧配饰线索从 `asset.json` 的
  `outfits.default.details` 动态提取，只作参考、不是必备清单；两图都没出现不得扣分。
  两图都看不到可比对配饰时给 0 分并写「无可比对锚点」，判 `undetermined`（不判漂移）。
- **帧→角色只认画内实际在场角色**：流水线读 ⑧ manifest 的 `onScreenCharacters`
  （= 分镜 `cut.characters` / `@角色` 精确注入），不复用为出图注入参考图而补人的 `characters`。
- **双做后端**：默认 `auto` = 视觉 API 主力，失败自动回 OmniStudio 本地视觉兜底。两者都是 OpenAI 兼容的 vision chat completions，只差 baseUrl / key / model。无 key、无网也不崩——`--dry-run` 只构造请求不发送。

### 子命令

```
dims                                                      列出八维度
check <帧图> --char <角色名> --char-refs <cast目录> \
      [--backend auto|api|local] [--dry-run]             单帧单角色
scan  <帧图目录> --char-refs <cast目录> \
      [--manifest 映射.json] [--manifest-only] [--concurrency N] \
      [--backend ...] [--dry-run] [--out 结果.json] [--resume]  批量
pair-scan <pairs.json> --frames <帧图目录> \
      [--backend ...] [--concurrency N] [--dry-run] [--out 结果.json]   L3 相邻帧成对检查
report <结果.json> [--out 报告.html]                     出彩色报告
```

**L3 连续性成对检查**（2026-11-15）：`webapp/qc_layers.py` 先按同段相邻帧（c1-c2、c2-c3…）生成 `qc-l3-pairs.json`，`pair-scan` 一次请求并排喂两张图，只判「人数 / 伤势 / 污渍 / 天色 / 光源 / 道具损毁」六项；结果由 `python scripts/qc_layers_cli.py score <qc-results.json> --l3 <结果.json>` 回吃成四层分（L1 硬伤 30 / L2 一致性 30 / L3 连续性 20 / L4 情绪 20，60 分只是及格线）。`--dry-run` 不联网，只打印请求。默认不额外烧 VLM，webapp 由 `qc_l3_pair_scan=true` 显式开启。

**L2 锚点线索**：角色 `asset.json` 顶层带 `anchorSlots.face`（锚点串三处面部特征）时，`check` / `scan` 的 VLM 提示词会自动加一段「L2 重点比对」线索；旧资产没有该字段时提示词逐字保持旧版，零扰动。锚点串本身是中文权威身份文本，**不进出图提示词**（英文 `en` 字段仍是出图唯一来源）。

- `--char-refs` 指向 character-refs 的 cast 根：`<根>/<角色名>/asset.json` + `<根>/<角色名>/default/ten-view.v<N>.png`。
- `--manifest`（可选）：`{ "帧文件名": ["角色A","角色B"] }`，只比对框定的角色；不给则每帧对全部角色（自行筛误报）。
  - **注意**：`seedance-manifest.json` 是 ⑨ export 的段级附件清单（列表）不是这个格式，别当角色映射用（会退化成每帧×全角色）。webapp / `scripts/qc_loop_cli.py` 会自动聚合 `frames/E*/manifest.json` 生成 `frames/qc-manifest.json`。2026-11-09 起 ⑩ 已前移到 ⑧关键帧之后、⑨视频之前，不再依赖 ⑨ 的任何产物；未通过帧会由闭环自动重出并用只含这些帧的临时 manifest 复检。2026-11-11 起聚合时优先取各帧的 `onScreenCharacters`（分镜声明的画内在场角色），只有旧 run 无此字段才回退 `characters`。
- `--manifest-only`：有 manifest 时只检 manifest 里列出的帧（场景图、`*_thumb.webp` 缩略图自动跳过，不浪费 API）。不带则退化为全角色比对（旧行为）。
- `--concurrency N`：并发比对（默认 1=串行）。vision 单次 5~20s，60 帧批扫建议 `--concurrency 3`。
- `--resume`：从已有 `--out` 结果跳过已完成组；结果逐组原子落盘，整步跑完才写 `<结果>.complete`，被中断后重跑可续检。
- `--dry-run`：打印将要发给 VLM 的 baseUrl / model / 图片路径 / 消息数，**不联网**，用来在没配 key 时验证管线。

### 阈值与结论

| 结论 | 条件 |
| --- | --- |
| ✅ pass | 所有维度 ≤1 |
| ⚠️ warn | 最高 2，但无维度达 fail 线 |
| ❌ fail | 任一维度 ≥4，**或** 配饰维度 ≥3 |
| ⊘ undetermined | 无真实 fail 依据，但存在「无可比对锚点」维度；不阻断、不触发重出 |

报告里每帧每角色给八维度色块（绿→红）和逐条证据，证据不足的维度单列标灰。`fail` 的帧回 novel-storyboard 重出，或回 character-refs 重出该角色圣经卡（尤其配饰画歪了就重出圣经卡，单张坏了单独重出、不连锁）。

**`report` 产出带图**（2026-11-29）：独立 `qc-report.html` 里每条记录挂**待检帧 vs 角色基准卡**缩略图，
方便直接肉眼核对 VLM 结论。待检帧从 `frames/E*/…` 扫，基准卡从 `cast/<角色>/default/ten-view.v*.png` 扫
（真角色名取 `asset.json` 的 `name`，不是目录名）；图片相对 run 根解析，缺图降级为纯文字、不报错。
总报告合成器 `shuohao-report` 的 `--qc` 面板也复用同一套资产扫描逻辑。

### 配置（可选，不落盘）

`{baseDir}/config.local.json`：
```json
{ "backends": {
    "api":   { "baseUrl": "https://your-vision-api/v1", "model": "gpt-4o",        "key": "env:YOUR_KEY" },
    "local": { "baseUrl": "http://localhost:8797/v1",     "model": "glm-4v-flash", "key": "" }
} }
```
key 不写进文件——用环境变量覆盖最稳：`CQ_API_KEY`（或 `OPENAI_API_KEY`，或 `AGNES_API_KEY`——agnes 端点 OpenAI 兼容，流水线注入的图片 key 就是这个名字）；`CQ_API_BASE` / `CQ_API_MODEL` 选端点和模型；本地兜底后端用 `CQ_LOCAL_BASE` / `CQ_LOCAL_MODEL` / `CQ_LOCAL_KEY`；`CQ_HTTP_TIMEOUT`（秒，默认 120）/ `CQ_HTTP_RETRIES`（默认 2）控制单次请求超时与重试（抗服务端 SSL 偶发抖动）。没配置也能跑 dry-run。

> **模型必须真能看图**：每次请求都是双图 `image_url` vision chat + `response_format: json_object`。
> 2026-11-15 实测：`omnistudio-vision` 不在 8797 `/v1/models` 里，会被 `route=unknown_model` 改路由，
> 示例已换成真实存在且双图稳定的 `glm-4v-flash`；`:free` 后缀模型与被 `upstream_fallback` 改路由的
> 模型表现不稳定。配置页「漂移检测视觉模型」以 👁/? 标注能力，`get_fallback_chain("vision")` 会剔除
> `llm.vision=false` 的纯文本模型。`chatVisionOnce` 已兜底 `reasoning_content`，避免推理型上游空
> `content` 导致整批误判「后端不可用」。详见 `README.md`「模型必须真能看图」。
