[![中文](https://img.shields.io/badge/%E4%B8%AD%E6%96%87-8b1a1a?style=for-the-badge)](README.md)
[![English](https://img.shields.io/badge/English-f2e3e3?style=for-the-badge&labelColor=f2e3e3&color=b07070)](README.en.md)
[![关注作者 X](https://img.shields.io/badge/%E5%85%B3%E6%B3%A8%E4%BD%9C%E8%80%85-%40eternityspring-b07070?style=for-the-badge&labelColor=8b1a1a&logo=x&logoColor=f2e3e3)](https://x.com/eternityspring)

# shuohao-pipeline — 全自动短剧流水线

一条命令跑完 ①→⑧ 全部环节，**中间不提问、不等待、不拍板**。

用户只需给小说文件路径 + 集数 / 时长 / 题材 / 画风，其余全自动。
内部按顺序调用 `novel-outline` → `novel-characters` → `novel-art` → `novel-script` → `novel-staging` →
`character-refs` → `novel-storyboard` → `shuohao-report`。

## 什么时候用

用户说「全自动跑」「一键出片」「全流程」，并给了小说文件路径 + 基本参数。

## 前置：用户必须一次给齐的参数

| 参数 | 示例 | 说明 |
| --- | --- | --- |
| 小说文件 | `E:\Work\小说\尘镜归墟\xxx.docx` | docx / txt 均可 |
| 项目目录 | `E:\Work\小说\尘镜归墟\短剧制作\` | 产出落这里 |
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

| 步 | skill | 输入 | 输出 |
| --- | --- | --- | --- |
| ① | novel-outline | 小说 txt + 集数 / 时长 / 题材 | `outline/<剧名>-outline.json` + `.md` + `outline-report.html` |
| ② | novel-characters | ① outline.json | `characters/<剧名>-cast.json` + `.md` + `cast-report.html` |
| ③ | novel-art | ① outline.json | `art/<剧名>-art.json` + `.md` + `art-report.html` |
| ④ | novel-script | ①②③ 产出 | `script/<剧名>-script.json` + `.md` + `script-report.html` |
| ⑤ | novel-staging | ④ script.json + ③ art.json + ① outline.json | `staging/staging-report.html` + `staging.json` |
| ⑥ | character-refs | ② cast.json + `--look` | `cast/<角色>/asset.json` + `default/ten-view.v<N>.png` |
| ⑦ | novel-storyboard | ①②③④⑤⑥ 产出 | `storyboard/<剧名>-storyboard.json` + `.md` + `E01-01/` |
| ⑧ | shuohao-report | ①②③④⑦ 报告 | `report.html` |

几个要点：

- ①②③ 在全自动模式下标注「出图：不需要」，只出文本设定；`art.json` 不含真实场景图，
  因此 ⑤ 的站位结果一律标为「草稿」模式，等 ⑨ 出图后再回填升级为「精校」。
- ① 中间有一道「用户拍板」环节（砍哪条线、合哪些人、大爆点第几集）。全自动模式下**接受默认推荐**，
  把推荐选项作为已确认输入传给 skill，不等用户确认。
- ⑤ 的走位句由流水线**自动注入** board.json 对应 segment 的 `blocking`，无需人工复制。
  站位表未摆人时按出场人物自动推导兜底走位句，全自动流水线无需先手工排位；
  在 staging 报告里手工拖好摆位后，全量重跑不会覆盖（⑤ 检测到摆位即跳过），
  webapp 任务详情可按集重跑视频（`POST /api/regen-episode`）。
- **staging 不进合成报告**——上游 2.x report 只合 5 个面板（大纲 / 角色 / 美术 / 剧本 / 分镜）。
- **⑥ 圣经卡必须先于 ⑦ 出图，否则 storyboard 的 gate 19 会失败。**

## ⑥ 出十视图圣经卡

```bash
CAST_DIR=<项目目录>/cast
# 1. 从 cast.json 转 intake
node <skill>/scripts/character-refs.mjs intake-template > $CAST_DIR/${char}-intake.json
# 2. 填入 layers（从 cast.json 读取，或留空让模型默认补全）
# 3. 建资产目录
node <skill>/scripts/character-refs.mjs new $CAST_DIR/${char}-intake.json \
  --out $CAST_DIR --look <画风>
# 4. 出十视图圣经卡（推荐 gen-studio 成功逻辑版）
#    --profile 跟随当前 image_profile（默认 agnes；可选 ark / openai / comfyui_local）
node <skill>/scripts/character-refs.mjs gen-studio $CAST_DIR/$char/asset.json \
  --profile <image_profile>
```

## ⑨ 出图（可选 / 独立环节）

> ①–⑧ 只产文本 / 结构（提示词 + JSON / HTML），不出任何图。真正的视觉资产在 ⑧ 之后另行生成。

**触发方式**：不进全自动主链，由用户显式要求「出图 / 出片」时单独跑。

### 引擎选择（不写死 Agnes）

三个分支统一走**多模型配置中心** `config/models.json`，由 `defaults.image_profile` /
`defaults.video_profile` 决定用哪家（默认 `agnes`，与改动前完全一致）。

| profile | 能力 | 模型 / key |
| --- | --- | --- |
| `agnes`（默认） | 图 + 视频 + LLM | `agnes-image-2.5-flash` / `agnes-video-2.5-flash`；`AGNES_API_KEY` |
| `ark` | 图 + 视频 | 豆包 `doubao-seedream-4-5-251128` / `doubao-seedance-2-0-250615`；`ARK_API_KEY` |
| `openai` | 图（+LLM） | `gpt-image-2`；`OPENAI_API_KEY` |
| `seedance` | 仅视频 | `seedance-2.5`（fal.ai） |
| `minimax_h3` | 仅视频 | `h3` |
| `comfyui_local` | 图 + 视频（本地工作流，无需 key） | 本地 ComfyUI |
| `deepseek` | 仅 LLM | `deepseek-chat` |

`image_profile` 只能选带 `image` 的 profile，`video_profile` 只能选带 `video` 的，`llm_profile` 只能选带
`llm` 的——选错该环节会自动降级报错。三者互不绑死，可以「图片走 ark + 视频走 seedance」混搭。

统一入口：
- 出图 → `python scripts/provider_gen.py image --profile <p> --art <art.json> --outdir <目录>`
  （旧写法 `agnes_sceneprops.py` 已并入 provider 层）
- 出视频 → `python scripts/provider_gen.py video --profile <p> --prompt "<提示词>" --out <文件.mp4>`
- 十视图圣经卡 → `node character-refs.mjs gen-studio <asset.json> --profile <p>`

前端在「模型配置」页选，命令行用 `python webapp/model-config.py set image ark` 切，两者等价。

### 三个分支

1. **角色参考图** → `character-refs` skill，产出锚点全身 + 正脸 / 侧面 / 背面 + 细节 + **十视图圣经卡**
2. **场景 / 道具图** → `provider_gen.py image --art <art.json> --outdir <目录>`，喂 ③ `art.json` 的 frame 设定；
   产出的场景图可回填 ⑤，把站位从「草稿」升级为「精校」
3. **分镜关键帧 / 视频** → `provider_gen.py image|video`，喂 ⑦ `storyboard.json` 每镜的 `frame` / `h3` 提示词；
   （批量关键帧另有 `scripts/gen_frames_v3.py`）角色参考图（分支 1）在此作为一致性参考素材

> ⚠️ 各引擎的**参考图传参协议不同**，已由 `provider_gen.py` / `studio_tenview.py` 内部分流，调用方不用管：
> `agnes` 走 `extra_body.image`，`ark` / `openai` 走顶层 `image` 数组，`comfyui_local` 不支持参考图
> （降级为纯文生图，一致性会下降）。

视频生成之后可**可选**接入 `character-qc` 做角色漂移检测。

## 硬约定（违反会静默出错）

- 分镜段文件夹（`E01-01/`）必须与分镜报告 html **同级**，不能套 `segments/`
- ⑦ 依赖 ①②③ 的产出做参考设定（文本提示词）；跳段跑时缺哪段就少哪类参考
- **staging 的走位句由流水线自动注入 board.json blocking，无需人工复制**
- **character-refs 圣经卡必须先于 storyboard 出图，否则 gate 19 失败**
- 产出目录名用剧名，不用「demo」「test」
- ⚠️ 出图前确认本地磁盘配额（如本机 E 盘空间紧张），避免批量出图撑爆

## 全自动模式的行为准则

1. **不提问**：所有参数都有默认值或用户已给
2. **不等拍板**：novel-outline 的「砍哪条线」环节，取脚本推荐的默认方案
3. **不等确认**：每步跑完直接进下一步，不问「继续吗」
4. **出错不中断**：某步失败时，打印错误并停止，报告已完成的步骤
