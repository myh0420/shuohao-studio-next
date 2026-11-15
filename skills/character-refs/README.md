[![中文](https://img.shields.io/badge/%E4%B8%AD%E6%96%87-8b1a1a?style=for-the-badge)](README.md)
[![English](https://img.shields.io/badge/English-f2e3e3?style=for-the-badge&labelColor=f2e3e3&color=b07070)](README.en.md)
[![关注作者 X](https://img.shields.io/badge/%E5%85%B3%E6%B3%A8%E4%BD%9C%E8%80%85-%40eternityspring-b07070?style=for-the-badge&labelColor=8b1a1a&logo=x&logoColor=f2e3e3)](https://x.com/eternityspring)

# character-refs

给任何故事里的角色**真出**参考图——小说改编、自己原创的故事、单独设计一个角色都行，不需要小说原文。一段话描述角色，出一组能直接挂进视频模型（H3 / Wan / Seedance）的参考图。

![角色参考图报告](assets/report.webp)

**一组图只有一个根**：正面全身锚点。只有它是文生图，大头照、侧面、背面、细节图都只参考这张锚点，
图与图之间不再互相参考——任何一张出坏了，单独重出这一张，不牵连别的。

## 分档，默认出到第二档

| 档位 | 内容 | 什么时候出 |
| --- | --- | --- |
| 1 | 正面全身（锚点） | 总是，第一张 |
| 2（默认） | 正脸大头照、90° 侧面、背面 | 默认就出齐 |
| 3 | 细节图：用户点名的、角色最能认出来的地方；没有就用默认的头发 / 发饰、领口、袖口、鞋 | 有配饰或服装局部的特写 |
| 4（默认不出） | 45° 大头照 | 明确要 |

依据是一次 H3 实测：只挂正面全身，服装和背影都对，但脸会走样；加一张大头照，脸最接近。所以默认出齐第二档，细节图和 45° 按需再加。

## 一次性输入

不用一项一项填。一段话：

> 阿禾，十六岁，1920 年代江南茶山上的采茶姑娘。个子小，常年在山上晒，脸是麦色的，眉眼弯弯，笑起来左边有个酒窝……

agent 拆进身份、脸、头发、身形、皮肤、上装、下装、细节各字段，缺的自己补，每项标来源（原话 / 推断 / 默认），
打印确认表给你看。只有年龄、性别、年代推不出来才会问。

## 十视图身份圣经卡（ten-view）

给视频分镜的「主参考图」：把角色全部身份信息压进一张横版卡（左大头照 / 中三身站姿 / 右六格表情 / 底部配饰微距），
Seedance 投产包里直接挂它当 `-i`，避开参考图数量上限与锚点稀释。两种生成方式：

| | 说明 |
| --- | --- |
| `gen <asset.json> ten-view`（单图版） | 模型一次画整张卡（21:13），配合 `--model` 与画风预设 |
| `gen-studio <asset.json>`（成功逻辑版，推荐） | **分格生成 + 代码拼贴 + 锚图驱动**：16 个区域各出一张简单单图，再由 PIL 按确定性格局拼成 1920×1080 卡。右区六格统一正面机位、只换表情（平静/微笑/严肃/愤怒/悲伤/思索）；背面图不镜像正面装饰；微距道具脱离人体。**引擎可切换**：默认 Agnes，可选火山 ark / OpenAI / ComfyUI |

```bash
node scripts/character-refs.mjs gen-studio 阿禾/asset.json [--force] [--concurrency N] [--only expr|mid|back] [--profile agnes|ark|openai|comfyui_local]
```

产出 `<角色>/<造型>/ten-view.v1.png`（下游 novel-storyboard 的 `loadCharRefs` 按此文件名读取，取版本号最大一张）+
`ten-view-studio.v1.png`（同源带标签副本）+ `parts-studio/`（各单格素材，可单独重出）。
旧版 `gen ten-view` / `compose` 仍可用，互不影响。规范见 `references/ten-view-prompt.md` 的「成功逻辑版」一节。

**出图引擎**：由 `config/models.json` 的 `defaults.image_profile` 决定（默认 `agnes`），`--profile` 可显式覆盖。
各引擎对参考图的协议不同，`studio_tenview.py` 自动分流（调用方无需关心）：

| 引擎 | 参考图传参 | 环境变量 | 说明 |
| --- | --- | --- | --- |
| `agnes` | `extra_body.image`（Agnes 私有） | `AGNES_API_KEY` | 默认，与旧版行为一致 |
| `ark` | 顶层 `image`（火山方舟官方） | `ARK_API_KEY` | 豆包 Seedream 4.5/4.0/5.0-lite，支持多图参考 |
| `openai` | 顶层 `image` | `OPENAI_API_KEY` | GPT Image，兼容 OpenAI 协议 |
| `comfyui_local` | 不支持（降级纯文生图） | 无需 key | ComfyUI 本地工作流，需界面预加载模型 |

## 模型

四种，第一次使用时选，之后一直沿用：

| | 说明 |
| --- | --- |
| `qwen` | Qwen Image 2.1，走自己的 ComfyUI。每张 25–50 秒，尺寸精确，不吃订阅额度 |
| `codex` | 本机 codex 内置出图（GPT）。不要 API key，但吃 ChatGPT 订阅额度（Plus 约 25 张触顶） |
| `openai` | OpenAI Images API，默认 gpt-image-2，按量计费 |
| `custom:<名字>` | 自己的出图命令，模板里填 `{prompt_file}` `{refs}` `{out}` `{width}` `{height}` |

**主图和派生图可以使用不同模型，重出单张也能换。**一致性来自同一张锚点，不来自同一个模型——
Qwen 锚点 + GPT 派生、GPT 锚点 + Qwen 派生、同一组里混用，实测都衔接得上。每张图记录自己的模型，混用只提醒。

## 画风

内置两个预设，名字中英文都认：

```bash
node scripts/character-refs.mjs new 阿禾-intake.json --out out/                 # 默认动漫；写实用 --look 写实
node scripts/character-refs.mjs looks                                            # 列出全部预设
```

| 预设 | 名字 | 实测 |
| --- | --- | --- |
| 动漫（默认） | `动漫` / `卡通` / `anime` | Qwen 四档全部通过 |
| 写实照片 | `写实` / `realistic` | Qwen 与 GPT 多个角色 |

要自己的画风：`look-template 动漫 > my-look.json`，改完 `--look my-look.json`。已有角色换画风用 `restyle`，
换完全组标过期、从锚点重出。画风和角色是分开的两层，角色描述里不许写画风词——同一个阿禾，换个预设就是另一种画法。

## 标识与重出

每张图都有标识 `角色/造型/视图/版本`（如 `阿禾/default/face-front/v2`），写在文件名、`asset.json` 和 PNG 元数据三处。

```bash
node scripts/character-refs.mjs gen 阿禾/asset.json detail-neck --model codex   # 单独重出一张，存成新版本
```

重出不覆盖旧版。冻结的只有三样：锚点文件、画风快照、文字描述。任何一样变了，依赖它的图标成过期：
重出锚点 → 其余全部过期；重出大头照 → 挂了它的头发 / 领口细节过期；改了描述 → 全部过期。只标记，不删除。

## 质量门

代码检查，`check` 不过就 exit 1：

| 门 | 规则 |
| --- | --- |
| 尺寸 | 单边 300–5760 像素 |
| 宽高比 | 0.4–2.5 |
| 比例 | 跟视图要求的一致（2:3 / 4:5 / 1:1） |
| 大小 | ≤ 20MB |
| 背景 | 全身图查四边够白；大头照只查上边和两侧上半段；细节图跳过并明说 |
| 过期 | 见上 |

前四道是 H3 / Wan / Seedance 参考图要求的交集。**门查不了长相、角度和取景**，那几项要自己看图。

## 报告

`render` 出一张双击就能开的 HTML：一档只有一张卡片；二档起是设定图版面（左大头照，右上正面 / 侧面 / 背面，右下细节条），
默认不显示细节图，页面上一键切换。过期的图标红框，页面顶部有图例，鼠标移上去能看到原因。界面内置中文、英文、日文（`render --lang en`），其他语言由 agent 现场翻一份文案；
角色描述保持原文，提示词永远英文。版面由代码排，不生成拼接大图——拼接图当参考图，模型会把人画小。

## 命令行直接使用

```bash
node scripts/character-refs.mjs config --model qwen --confirm-anchor yes --qwen-env-file ~/comfy.env
node scripts/character-refs.mjs intake-check examples/阿禾-intake.json
node scripts/character-refs.mjs new examples/阿禾-intake.json --out out/
node scripts/character-refs.mjs gen out/阿禾/asset.json          # 出锚点，停下等确认
node scripts/character-refs.mjs confirm out/阿禾/asset.json
node scripts/character-refs.mjs gen out/阿禾/asset.json          # 补齐第二档：大头照、侧面、背面
node scripts/character-refs.mjs gen out/阿禾/asset.json --tier 3 --reason "E03 有发饰特写"
node scripts/character-refs.mjs check out/阿禾/asset.json
node scripts/character-refs.mjs render out/阿禾/asset.json --out out/character-refs.html
```

## 文件

```
SKILL.md                    给 agent 读的工作流
scripts/
  character-refs.mjs  config / intake-check / new / gen / gen-studio / confirm / check / render / compose
  core.mjs                  视图、提示词、输入校验、版本与过期、检查门
  models.mjs                四个出图适配器
  looks.mjs                 画风预设表（写实、动漫）
  i18n.mjs                  报告与确认表的界面文案（中英日）
  png.mjs                   PNG 读写与元数据（零依赖）
  selftest.mjs              自测，不调模型
  studio_tenview.py         十视图「成功逻辑版」生成器（分格+拼贴+锚图，读 asset.json，按 profile 选择引擎，默认 agnes）
  studio_tenview_spec.py    成功逻辑版的规格（版式常量、六格表情提示词、asset.json→角色规格派生）
references/
  intake.md                 一段描述怎么拆成字段
  prompting.md              实测出来的提示词写法
  models.md                 四个模型的接法与实测
  schema.md                 asset.json 结构（含顶层中文身份锚点串字段）
  ten-view-prompt.md        十视图圣经卡规范（含「成功逻辑版」）
examples/
  阿禾-描述.txt              一句话描述
  阿禾-intake.json           拆好的输入
assets/
  report.webp               报告截图（阿禾，锚点 GPT、其余 Qwen）
```

## 自测

```bash
node scripts/selftest.mjs
```

233 项断言，不调模型、不花额度，Qwen 和 GPT Image 使用本地假服务器校验请求格式，完整流程使用自定义命令造的白底图跑通。

## 已知短板

- 实测过的画风只有写实和动漫；动漫版 45° 大头照同样转不够（Qwen 约 20–30°）
- 小疤痕容易画成新伤；双排扣这类大面积细节取景偏远
- Qwen 的领口细节会把粗布画得像丝绒，这一张换 codex 重出
- `openai` 只验过请求格式，没有使用真 key 跑过
- **只在 macOS + Node 24 上实测过**
