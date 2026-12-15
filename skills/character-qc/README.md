[![中文](https://img.shields.io/badge/%E4%B8%AD%E6%96%87-8b1a1a?style=for-the-badge)](README.md)
[![English](https://img.shields.io/badge/English-f2e3e3?style=for-the-badge&labelColor=f2e3e3&color=b07070)](README.en.md)
[![关注作者 X](https://img.shields.io/badge/%E5%85%B3%E6%B3%A8%E4%BD%9C%E8%80%85-%40eternityspring-b07070?style=for-the-badge&labelColor=8b1a1a&logo=x&logoColor=f2e3e3)](https://x.com/eternityspring)

# character-qc

专治「第一镜还是那个人，第十镜变成路人甲」。

这个 skill **不重新出图**，只做**生成后质检**——拿已经生成好的帧或分镜图，去比对 character-refs 出的
「十视图身份圣经卡」，用视觉大模型（VLM）逐维度打 0–5 分，标出哪里漂了，产出 pass / warn / fail 报告。

## 它在流程里的位置

```
character-refs（出十视图圣经卡）  ──┐
                                    ├─→  novel-storyboard（编排分镜、把圣经卡当每镜主参考 -i）
视频模型生成帧  ───────────────────┘            │
                                              ↓
                                   character-qc（逐帧比对圣经卡，打漂移分）
                                              │
                                       fail → 回去重出该镜 / 该角色圣经卡
```

上游出图用什么引擎与本 skill **无关**：character-refs / storyboard 那侧按 `config/models.json` 的
`defaults.image_profile` 走（默认 `agnes`，可切 `ark` / `openai` / `comfyui_local` 等），
character-qc 只认 `default/ten-view.v<N>.png` 这个文件名，不关心它是哪家模型画的。

## 核心规则（先读懂再动手）

- **比对基准只有一张：十视图身份圣经卡。** 单卡锁全貌（正脸 / 三身站姿 / 六格表情 / 底部配饰拆解带）。
  QC 拿它当「标准答案」，**不拿别的帧当基准**——帧之间互比会越比越漂。
- **八维度逐维打分 0–5**，加分项见 `references/drift-dimensions.md`：
  脸型骨相 / 五官 / 发型发饰 / 服装 / **标志性配饰（权重最高）** / 肤色妆容 / 年龄气质 / 身材体态。
- **配饰是头号雷区，但只对「两图都看得见的同一配饰」严格**：确认增减 / 移位 / 换材质才 ≥3 分。
  **严禁写死任何具体作品/角色的专属物件或伤疤**：本剧配饰线索从 `asset.json` 的
  `outfits.default.details` 动态提取，只作参考、不是必备清单；两图都没出现不得扣分。
  两图都看不到可比对配饰时给 0 分并写「无可比对锚点」，判 `undetermined`（不判漂移）。
- **帧→角色只认画内实际在场角色**：⑩ 读 ⑧ manifest 的 `onScreenCharacters`
  （= 分镜 `cut.characters` / `@角色` 精确注入），不复用为出图注入参考图而「补人」的 `characters`。
  实测地点名「林玥公寓玄关」被当成角色补进只有男主的画面，导致整批八维 5/5 假 fail。
- **双做后端**：默认 `auto` = 视觉 API 主力，失败自动回 OmniStudio 本地视觉兜底。
  两者都是 OpenAI 兼容的 vision chat completions，只差 baseUrl / key / model。
  无 key、无网也不崩——`--dry-run` 只构造请求不发送。

## 子命令

```
dims                                                      列出八维度
check <帧图> --char <角色名> --char-refs <cast目录> \
      [--backend auto|api|local] [--dry-run]             单帧单角色
scan  <帧图目录> --char-refs <cast目录> \
      [--manifest 映射.json] [--manifest-only] [--concurrency N] \
      [--backend ...] [--dry-run] [--out 结果.json] [--resume]  批量
pair-scan <pairs.json> --frames <帧图目录> \
      [--backend ...] [--concurrency N] [--dry-run] \
      [--out 结果.json]                                   L3 相邻帧成对检查
report <结果.json> [--out 报告.html]                     出彩色报告
```

**2026-11-15 新增两层能力**（详见 `SKILL.md`）：

- `pair-scan` 一次请求并排喂同段相邻两帧，只判 L3 连续性的「人数 / 伤势 / 污渍 / 天色 / 光源 / 道具损毁」六项；配对计划来自 `webapp/qc_layers.py` 生成的 `qc-l3-pairs.json`，结果由 `python scripts/qc_layers_cli.py score <qc-results.json> --l3 <结果.json>` 回吃成四层分（L1 硬伤 30 / L2 一致性 30 / L3 连续性 20 / L4 情绪 20，**60 分只是及格线**）。默认不跑，webapp 由 `qc_l3_pair_scan=true` 显式开启。
- `check` / `scan` 会自动读取角色 `asset.json` 顶层 `anchorSlots.face` 的三处面部特征，加进 VLM 提示词作为 **L2 重点比对线索**；旧资产没有该字段时提示词逐字不变。中文锚点串不进出图提示词（英文 `en` 字段仍是出图唯一来源）。

- `--char-refs` 指向 character-refs 的 cast 根：`<根>/<角色名>/asset.json` + `<根>/<角色名>/default/ten-view.v<N>.png`。
- `--manifest`（可选）：`{ "帧文件名": ["角色A","角色B"] }`，只比对框定的角色；不给则每帧对全部角色（自行筛误报）。
  - **注意**：`seedance-manifest.json` 是段级附件清单（列表）不是这个格式；webapp / `scripts/qc_loop_cli.py` 会自动聚合 `frames/E*/manifest.json` 生成 `frames/qc-manifest.json` 再喂进来。⑩ 已前移到 ⑧关键帧之后、⑨视频之前，检测的是静态关键帧而非视频文件。
- `--manifest-only`：有 manifest 时只检 manifest 里列出的帧（场景图、`*_thumb.webp` 缩略图自动跳过，不浪费 API）。
- `--concurrency N`：并发比对（默认 1=串行，兼容旧行为）。vision 单次 5~20s，60 帧批扫建议 `--concurrency 3`。
- `--resume`：从已有 `--out` 结果跳过已完成组；每完成一组就原子落盘，整步跑完写 `<结果>.complete`。被看门狗中断后重跑带此参数即可续检，不会重烧已完成的组。
- `--dry-run`：打印将要发给 VLM 的 baseUrl / model / 图片路径 / 消息数，**不联网**，用来在没配 key 时验证管线。

## 阈值与结论

| 结论 | 条件 |
| --- | --- |
| ✅ pass | 所有维度 ≤1 |
| ⚠️ warn | 最高 2，但无维度达 fail 线 |
| ❌ fail | 任一维度 ≥4，**或** 配饰维度 ≥3 |
| ⊘ undetermined | 无真实 fail 依据，但存在「无可比对锚点」维度；不阻断、不触发重出 |

`note` 含「无可比对锚点 / 两图均未见 / 证据不足」等字样的维度不参与判定，结果里单列 `undetermined`，
报告标灰。报告里每帧每角色给八维度色块（绿→红）和逐条证据。`fail` 的帧回 novel-storyboard 重出，
或回 character-refs 重出该角色圣经卡（尤其配饰画歪了就重出圣经卡，单张坏了单独重出、不连锁）。

`report` 产出的独立 `qc-report.html` **带图**（2026-11-29）：每条记录挂待检帧（`frames/E*/…`）与
角色基准卡（`cast/<角色>/default/ten-view.v*.png`，角色名取 `asset.json` 的 `name`）缩略图，
相对 run 根解析、缺图降级纯文字。总报告合成器 `shuohao-report --qc` 复用同一套资产扫描逻辑。

## 配置（可选，不落盘）

`{baseDir}/config.local.json`：

```json
{ "backends": {
    "api":   { "baseUrl": "https://your-vision-api/v1", "model": "gpt-4o",        "key": "env:YOUR_KEY" },
    "local": { "baseUrl": "http://localhost:8797/v1",     "model": "glm-4v-flash", "key": "" }
} }
```

key 不写进文件——用环境变量覆盖最稳：`CQ_API_KEY`（或 `OPENAI_API_KEY`，或 `AGNES_API_KEY`——agnes 端点 OpenAI 兼容，流水线注入的图片 key 就是这个名字）；`CQ_API_BASE` / `CQ_API_MODEL` 选端点和模型（例如 agnes vision：`CQ_API_BASE=https://apihub.agnes-ai.com/v1`、`CQ_API_MODEL=agnes-2.5-flash`）；本地兜底后端用 `CQ_LOCAL_BASE` / `CQ_LOCAL_MODEL` / `CQ_LOCAL_KEY`；`CQ_HTTP_TIMEOUT`（秒，默认 120）/ `CQ_HTTP_RETRIES`（默认 2）控制单次请求超时与重试（抗服务端 SSL 偶发抖动）。没配置也能跑 dry-run。

> 注意：这里的 `api` 后端是**质检用的 VLM**，与出图侧的 `image_profile` 是两套独立配置，
> 切换出图引擎不会影响 QC 打分所用的模型。

> **模型必须真能看图（2026-11-15 实测）**：本 skill 的每次请求都是
> `content=[text, image_url(dataURI), text, image_url(dataURI)]` 的**双图** vision chat
> （外加 `response_format: json_object`），纯文本 LLM 若收不到图像信息会按护栏给全 0
> 「无可比对锚点」，等于把漂移帧全放过。配置页「漂移检测视觉模型」下拉现在只列
> `llm.vision !== false` 的 profile，👁=已显式标注、?=老配置未标注（建议先实测）。
>
> - 例里的 `omnistudio-vision` 是**不存在的模型名**：8797 网关实测会以
>   `enhanced_route.reason=unknown_model` 把它改路由到别的模型，已换成真实存在且
>   双图实测稳定的 `glm-4v-flash`。改 `CQ_LOCAL_MODEL` / `CQ_API_MODEL` 前请先看
>   `GET /v1/models`，并尽量选**不会被 `upstream_fallback` 改路由**的模型；
>   带 `:free` 后缀的模型实测时而读图、时而返回空正文，不宜作 ⑩ 主后端。
> - 当前流水线默认 `vision_profile=free-llm-gateway`（`agnes-2.5-flash`）：三轮实测
>   （单图 / 真实 `runQC` / 双图 JSON 严格对照）均稳定看图且未被改路由，语义判定最细，故默认不改；
>   `glm-4v-flash` 作为可选专用 VLM 放在 `free-vision-gateway` profile。
> - `backends.mjs::chatVisionOnce` 会兜底 `message.reasoning_content`：推理型上游在短
>   `max_tokens` 下把答案全写进 reasoning、`content` 为空时，旧版会误判「后端不可用」整批跳过 ⑩。

**流水线注入的多后端链**：webapp 的 ⑩ 步骤会按配置页「故障转移 → 漂移检测」的顺序设置
`CQ_BACKENDS`（JSON 数组，每项 `{"label","baseUrl","model","key"}`，key 走 env 不落盘）。
`backends.mjs` 读到后生成 `chain0` / `chain1` / … 后端并按顺序尝试，主后端失败自动切下一个，
结果里的 `backend` 字段显示 `label`（即 profile 名）。未设置、数组为空或 JSON 非法时
**完全退回原来的 `api → local` 行为**；命令行显式 `--backend api` / `--backend local`
始终优先于注入链，单独跑 CLI 不受影响。

## 文件结构

```
character-qc/
  SKILL.md                     技能定义与触发词
  README.md / README.en.md     本文档（中 / 英）
  scripts/character-qc.mjs     主脚本（零依赖，node >= 18）
  references/
    drift-dimensions.md        八维度打分细则
```
