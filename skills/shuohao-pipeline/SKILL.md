---
name: shuohao-pipeline
version: 2.0.1
description: |
  一键全自动短剧流水线：小说原文 → ①大纲 → ②角色 → ④美术 → ⑤剧本 → ⑤开场站位 → ⑥角色圣经卡 → ⑦分镜 → ⑧合并报告（文本链路，全程无需干预）。
  用户只需给小说文件路径 + 集数/时长/题材/风格，中间无需任何干预。
  内部按顺序调用 novel-outline → novel-characters → novel-art → novel-script → novel-staging → character-refs → novel-storyboard → shuohao-report。
  出图/出片（场景道具图、分镜关键帧、视频生成）是 ⑧ 之后的独立可选环节，见文末「⑨ 出图（可选/独立）」。
  character-qc 漂移检测在视频生成后可选加入管线。
allowed-tools:
  - Read
  - Write
  - Bash
  - Glob
  - Skill
triggers:
  - 全自动
  - 一键出片
  - 跑完全流水线
  - 全流程
  - pipeline
  - 全自动短剧
metadata:
  license: Apache-2.0
  agent_created: true
---

# shuohao-pipeline — 全自动短剧流水线

一条命令跑完 ①→⑦ 全部七个环节，中间不提问、不等待、不拍板。

## 什么时候用

用户说「全自动跑」「一键出片」「全流程」，并给了小说文件路径 + 基本参数。

## 前置：用户必须一次给齐的参数

在触发前确认以下信息（缺一不可）：

| 参数 | 示例 | 说明 |
|------|------|------|
| 小说文件 | `<你的小说目录>/尘镜归墟/xxx.docx` | docx/txt 均可 |
| 项目目录 | `<你的小说目录>/尘镜归墟/短剧制作\` | 产出落这里 |
| 总集数 | 5 | |
| 单集时长 | 120 秒 | 统一按**秒**（= 2 分钟）。CLI 用 `-EpisodeSeconds` / `--episode-seconds`；旧 `-Duration` / `--duration` 是分钟兼容参数，内部 ×60 |
| 题材 | 仙侠古风 | 决定爽点类型 |
| 画风 | ink3d | 国风水墨 / ink3d / 写实 / 二次元 |
| 提示词语言 | en | en（MiniMax H3）或 zh |

如果用户没给全，先问齐再开工，不要猜。

## 产出目录约定

```
<项目目录>/
├── outline/        ① <剧名>-outline.json / .md / outline-report.html
├── characters/     ② <剧名>-cast.json / .md / cast-report.html
├── art/            ③ <剧名>-art.json / .md / art-report.html
├── script/         ④ <剧名>-script.json / .md / script-report.html
├── staging/        ⑤ staging-report.html（主交付）+ staging.json；Markdown 按需导出
├── storyboard/     ⑦ <剧名>-storyboard.json / .md + E01-01/ 等段文件夹
└── report.html     ⑧ 合成单页（与 storyboard 段文件夹同级）
```

## 执行流程（严格按顺序，不跳步）

### 准备：提取小说文本

把 docx 转成 txt，方便各环节读取：

```bash
python3 -c "
from docx import Document
doc = Document('<小说文件>')
text = '\n'.join(p.text for p in doc.paragraphs if p.text.strip())
with open('<项目目录>/<剧名>.txt', 'w', encoding='utf-8') as f:
    f.write(text)
"
```

### ① novel-outline

**输入**：小说 txt + 集数/时长/题材
**输出**：`outline/<剧名>-outline.json` + `.md` + `outline-report.html`

内部调用前，预先填好这些参数，不让 skill 再问：
- 总集数、单集时长（用户给的）
- 题材（用户给的）
- 改编幅度：抽核（默认）
- 已有偏好：无（默认）
- 阈值：默认（主角组 ≤5、配角 ≤10、爽点间隔 ≤3 集）

**注意**：novel-outline 中间会有一道「用户拍板」环节（砍哪条线、合哪些人、大爆点第几集）。全自动模式下，**接受默认推荐**，不等用户确认。具体做法：在调用时把「拍板」环节的推荐选项作为已确认输入传给 skill。

### ② novel-characters

**输入**：① 的 outline.json
**输出**：`characters/<剧名>-cast.json` + `.md` + `cast-report.html`

预先填好：
- 画风（用户给的）
- 出图：不需要（全自动模式跳过出图，只出文本设定）

### ③ novel-art

**输入**：① 的 outline.json
**输出**：`art/<剧名>-art.json` + `.md` + `art-report.html`

预先填好：
- 画风（用户给的）
- 出图：不需要（跳过）

### ④ novel-script

**输入**：①②③ 的产出
**输出**：`script/<剧名>-script.json` + `.md` + `script-report.html`

预先填好：
- 每集时长（用户给的）
- TTS：不需要（只出音色提示词文本）

### ⑤ novel-staging（2.x 新增）

**输入**：④ 的 script.json + ③ 的 art.json（美术设定，**无场景图片**）+ ① 的 outline.json
**输出**：`staging/staging-report.html` + `staging.json`；Markdown 按需导出

预先填好：
- 场景图片：无。③ novel-art 在流水线中标注「出图：不需要（跳过）」，art.json 只含美术设定文本，不附带真实场景图。因此本步按美术设定推算可站能坐的物件，结果一律标为「草稿」模式
- 若已单独跑通出图环节（见 ⑨）生成了真实场景图，可回填此处将站位升级为「精校」模式
- 开场走位句：自动写入每场第一段的 `blocking`（由 staging 脚本输出）

**流水线自动处理**：staging 完成后，走位句由 ⑦ 切镜时的 `seed --staging` 自动写入分镜骨架
`seedScenes[].blocking`，再由 webapp 的 `_merge_staging_blocking` 并入对应 segment（每场首段照抄，
其余段回落模板），无需单独 patch board.json。站位表未摆人时按出场人物自动推导兜底走位句。

**staging 不进合成报告**——上游 2.x report 只合 5 个面板（大纲/角色/美术/剧本/分镜），这个约定不变。

### ⑥ character-refs（十视图圣经卡生成）

**输入**：② `cast/cast.json`（角色清单）+ `--look <画风>`
**输出**：`cast/<角色名>/asset.json` + `cast/<角色名>/default/ten-view.v<N>.png`

这是全自动链路中**最关键的新增步骤**。ten-view 圣经卡是下游 storyboard `char-refs` 圣经卡对账门的硬性前提，也是视频模型角色一致性的唯一可信基准。

预先填好：
- `--look`：用户给的画风（如 `xianxia-cinematic` / `ink3d-guofeng` / `realistic`）
- 从 cast.json 自动转 intake：读取每个角色的 layers（identity/face/hair/build/skin）+ outfits，填充 intake.json 模板，然后调用 `new`

步骤拆解：
```bash
CAST_DIR=<项目目录>/cast
for char in $(jq -r '.characters[] | .id' <(项目目录)/characters/<剧名>-cast.json); do
  # 1. 从 cast.json 转 intake
  node <skill>/scripts/character-refs.mjs intake-template > $CAST_DIR/${char}-intake.json
  # 2. 填入 layers（从 cast.json 读取，或留空让模型默认补全）
  # 3. 建资产目录
  node <skill>/scripts/character-refs.mjs new $CAST_DIR/${char}-intake.json \
    --out $CAST_DIR --look <画风>
  # 4. 出十视图圣经卡（推荐 gen-studio 成功逻辑版：分格生成+代码拼贴+锚图驱动）
  #    --profile 跟随当前 image_profile（默认 agnes；可选 ark / openai / comfyui_local）
  node <skill>/scripts/character-refs.mjs gen-studio $CAST_DIR/$char/asset.json \
    --profile <image_profile>
  # 旧版备选（单图一次性生成，已不推荐）：
  # node <skill>/scripts/character-refs.mjs gen $CAST_DIR/$char/asset.json ten-view
done
```

> 两种生成方式的区别与产出文件名见 `character-refs/README.md`「十视图身份圣经卡」一节。
> 引擎默认 `agnes`，改 `config/models.json` 的 `defaults.image_profile` 或前端「模型配置」页即可整体切换。

**跳过条件**：如果用户明确说"只出文本设定，不出参考图"，这步可以跳过，但 storyboard 的 gate 19 会报缺失。

### ⑦ novel-storyboard

**输入**：①②③④⑤⑥ 的产出
**输出**：`storyboard/<剧名>-storyboard.json` + `.md` + E01-01/ 等段文件夹

预先填好：
- 提示词语言（用户给的）
- 出图：不需要（全自动模式跳过，只出文本设定）
- 情绪表演参考：已内置（emotion-performance.md）
- **`--char-refs`**：⑥ 生成的 cast 目录路径（必须给，否则圣经卡注入失效）
- **blocking**：⑤ 的走位句已在上一步自动注入

**流水线自动处理**：
```bash
node novel-storyboard.mjs seed <script.json> --staging <staging.json> \
  --aspect 16:9 --eps 1-<总集数> --char-refs <cast目录> \
  --outline <outline.json> --art <art.json> --cast <cast.json>
# 输出 board.json，走位句已就位
```

### ⑧ shuohao-report

**输入**：①②③④⑦ 的报告（不含 ⑤ staging，不含 ⑥ character-refs）
**输出**：`report.html`（合成单页，左侧导航切换）

> **staging 不进合成报告**——上游 2.x report 只合 5 个面板（大纲/角色/美术/剧本/分镜）。这个约定不变。

### ⑨ 出图（可选 / 独立环节，不属于 ①–⑧ 自动化链）

> ①–⑧ 只产文本/结构（提示词 + JSON/HTML），不出任何图。真正的视觉资产在 ⑧ 之后另行生成。

**触发方式**：不进全自动主链，由用户显式要求「出图 / 出片」时单独跑（需确认锚点，破坏「无干预」语义，故独立成步）。

**引擎选择（不写死 Agnes）**：三个分支统一走**多模型配置中心** `config/models.json`，
由 `defaults.image_profile` / `defaults.video_profile` 决定用哪家（默认 `agnes`，与改动前完全一致）。
可用 profile：`agnes` / `openai` / `deepseek` / `seedance` / `ark`（火山方舟 豆包 Seedream + Seedance）/
`minimax_h3` / `comfyui_local`。出图/出视频的统一入口是 `scripts/provider_gen.py`，
十视图圣经卡的入口是 `character-refs` 的 `gen-studio <asset.json> --profile <profile>`。
前端在「模型配置」页选、命令行用 `python webapp/model-config.py set image ark` 切，两者等价。

**三个出图分支**：

1. **角色参考图** → 调 `character-refs` skill
   - 输入：② `cast/cast.json` 里的角色形象提示词
   - 产出：每个角色一组参考图（锚点全身 + 正脸/侧面/背面 + 细节）+ **十视图圣经卡**
   - 画风须与本项目一致（如本项目「仙侠古风电影感」）
   - 用途：分镜提示词注入 + 视频模型参考

2. **场景 / 道具图** → `python scripts/provider_gen.py image --art <art.json> --outdir <dir>`
   （旧写法 `agnes_sceneprops.py` 已并入 provider 层），喂 ③ `art.json` 的 frame 设定
   - 产出的场景图可回填 ⑤，将站位从「草稿」升级为「精校」

3. **分镜关键帧图 / 视频** → `python scripts/provider_gen.py image|video ...`，
   喂 ⑦ `storyboard.json` 里每镜的 `frame` / `h3` 提示词
   - 角色参考图（分支 1）在此作为一致性参考素材

> ⚠️ 各引擎的**参考图传参协议不同**，已由 `provider_gen.py` / `studio_tenview.py` 内部分流，调用方不用管：
> `agnes` 走 `extra_body.image`，`ark` / `openai` 走顶层 `image` 数组，`comfyui_local` 不支持参考图（降级为纯文生图，一致性会下降）。

**汇聚**：以上产物汇入「视频投产包」，进入实际拍摄/生成。

> ⚠️ 出图前确认本地磁盘配额（如本机 E 盘空间紧张），避免批量出图撑爆。

## 硬约定（违反会静默出错）

- 分镜段文件夹（`E01-01/`）必须与分镜报告 html **同级**，不能套 `segments/`
- ⑦ 依赖 ①②③ 的产出做参考设定（文本提示词）；跳段跑时缺哪段就少哪类参考
- **staging 的走位句由流水线自动注入 board.json blocking，无需人工复制**
- **staging 报告里手工拖好的摆位不会被全量重跑覆盖**（webapp ⑤ 检测到摆位即跳过重新生成；
  强制重建传 `force_restage`）；改完占位后用 `POST /api/regen-episode`（入参 `output_dir`/`episode`）
  只重切+重出该集视频，不碰其他集
- **character-refs 圣经卡必须先于 storyboard 出图，否则 gate 19 失败**
- 产出目录名用剧名，不用「demo」「test」

## 全自动模式的行为准则

1. **不提问**：所有参数都有默认值或用户已给
2. **不等拍板**：novel-outline 的「砍哪条线」环节，取脚本推荐的默认方案
3. **不等确认**：每步跑完直接进下一步，不问「继续吗」
4. **出错不中断**：某步失败时，打印错误并停止，报告已完成的步骤
5. **跑完汇报**：最终列出所有产出文件路径和各步质量门结果
