[![中文](https://img.shields.io/badge/%E4%B8%AD%E6%96%87-8b1a1a?style=for-the-badge)](README.md)
[![English](https://img.shields.io/badge/English-f2e3e3?style=for-the-badge&labelColor=f2e3e3&color=b07070)](README.en.md)
[![关注作者 X](https://img.shields.io/badge/%E5%85%B3%E6%B3%A8%E4%BD%9C%E8%80%85-%40eternityspring-b07070?style=for-the-badge&labelColor=8b1a1a&logo=x&logoColor=f2e3e3)](https://x.com/eternityspring)

# novel-storyboard

给 AI 短剧出**分镜**：把 novel-script 的节拍流切成可以直接下单给视频模型的生成任务单。这是管线里第一个直接面对视频模型的层，前提刻在骨子里：**镜头是生成出来的，多切一刀的成本几乎为零**，短剧观众的注意力节奏是 3 秒左右一切。所以结构是三层：

```
段（segment）＝ 一次视频生成调用，≤ 15 秒，不跨场次
 ├─ 分镜（cut）× 3–5 ＝ 段内剪切，每切 2–5 秒（硬门），各自认领剧本节拍
 ├─ 分镜图 ＝ 每切一张关键帧（<段号>/f1..fN.png）：主图钉 0.00 秒，子图钉各自切点
 └─ H3 提示词 ＝ 一段一条，多图对齐指令 + [Shot k] 切点时刻逐字对账
```

- **两人对话的正反打在一段里一次生成**——全景、A 近景、B 近景各是一个 2–5 秒的分镜，每格构图由自己的分镜图控制，不靠文字赌
- **对齐指令是推导出来的，不是写出来的** — 多图对齐句式（`Picture 2 aligns with the 3.00-second mark…`）和 `[Shot k] At 00:0X.XXX` 切点时刻全部由分镜秒数推导，validate **逐字对账**：改了秒数忘改提示词，当场拦
- **提示词按官方口径默认英文、逐镜换行** — 每个镜头独立一行、切点时刻开头；台词/歌词/画面文字按官方规定保留原文（`<d>[Chinese] …</d>` 逐字）。`promptLang: 'zh'` 可切整条中文（对齐指令、字段名、镜头标记都有中文版）。写法规范已内化为 `references/h3-prompt.md`——**本 skill 自包含，不依赖任何外部 skill**
- **分镜图是资产合成，不是凭空画** — 每一格都带一份挂图清单：场景/角色/道具的设定图。novel-art 和 novel-characters 的图在这一步被消费。**本 skill 不出图**，交付的是提示词和这份清单

产出 `storyboard.json` + Markdown + 一个双击就能开的 `storyboard-report.html`：

![storyboard-report.html](assets/report.webp)

## 质量门：22 道，全是代码

与仓库里另外四个 skill 同一主张：**checklist 交给模型自觉是靠不住的**。

| 门 | 规则 |
| --- | --- |
| **节拍全覆盖** | 剧本每个节拍被恰好一个分镜认领、按顺序、连续、不跨场 |
| 段时长 | 0 < Σ分镜 ≤ 15 秒（一次生成的上限，`params.maxSegmentSeconds` 按模型改） |
| **分镜时长** | 每切 2–5 秒——3 秒左右的短剧节奏是**硬门**不是建议 |
| 台词装得下 | 认领节拍的台词秒数 ≤ 分镜秒数，逐切检查 |
| 每集总时长 | Σ段 落在剧本 `targetSeconds` ±15% 内 |
| 同框上限 | 单个分镜 ≤ 3 人，超了必须带拆解说明 |
| 段号纪律 | `E01-01` 格式、按顺序连号——段号就是素材文件名 |
| 景别词 | 「特写」这类中文景别词必须出现在分镜图提示词里 |
| 运镜词表 | 运镜直接用 H3 官方词表（`Push In` / `Pan Left` / `Tracking Shot`…），且必须出现在**自己的 [Shot k] 段落**里 |
| **H3 结构** | 首行对齐指令**由分镜结构按语言推导、逐字对账**；三字段按序；每个 `[Shot k]` 的切点时刻等于前面分镜秒数的累计 |
| **H3 台词逐字** | 认领的每句台词逐字出现在 `<d>` 块里，改一个标点都过不去 |
| **提示词语言一致** | 正文语言与 `promptLang` 双向对账：设定中文写成英文、设定英文混进中文，都拦 |
| 分镜图提示词卫生 | 中文非空（直呼角色名——名字指向挂上去的设定图） |
| 视频提示词不含角色名 | H3 正文（中英文模式都查）和 Seedance 镜头正文不许出现角色名与别名——H3 与 Seedance 官方规范的要求。给 `--outline` / `--cast` 才查，不给**明说跳过** |
| **构图量化字段** | 每段有 `blocking`；每镜焦距／机位／构图／视线落点／焦点／稳定性齐全，稳定性在枚举里 |
| **Seedance 镜头正文** | 每镜 `shot` 中文非空，不写秒数与时间码、镜头编号、图片引用、H3 标记和 `{}` `<>` `（）`——这些由程序按真实结构加 |
| 引用对账 | 场次/人物/道具全部对账剧本该场 |
| **镜头配方**（可选挂载） | 给了 `--shots <卡片目录>` 才查：cut 的 `recipe` id 在卡库里、卡片的每条必备短语出现在该切的分镜图提示词里（英文 `must_phrases` 或对应中文释义 `must_phrases_zh` 任一原样出现即算，中文提示词不会被英文原词误拦）、多格配方的连排格数够。不给 `--shots` **明说跳过**；给了但全篇没引用配方也明说 |
| **十视图圣经卡对账**（可选挂载） | 给了 `--char-refs <十视图圣经卡根目录>` 才查：每个含人镜头（`characters` 里非 VO 的角色）对应的角色必须已生成十视图圣经卡（`default/ten-view.v*.png`），缺卡的镜头逐条点名；配合 character-refs 的 `gen-studio <asset>`（推荐）/ `gen <asset> ten-view` 出卡后，Seedance 投产包自动把圣经卡作为该角色主参考图（`kind: tenview`）注入。**出卡引擎与 storyboard 无关**——character-refs 那边按 `config/models.json` 的 `image_profile` 走（默认 agnes，可切 ark / openai / comfyui_local），本 skill 只认文件名。不给 **明说跳过** |

**点名制三门（2026-11-15 新增，可选挂载、默认关）**：三门在门清单里位于第 14–16 位，只有 `--roll-call` 才真检，没挂如实标「未检、不参与判定」——手动 `checkup` 只读体检旧 run 时零扰动，不会把历史分镜判红。优先级 `--no-roll-call` > `--roll-call` / `--fix` > env `SHUOHAO_ROLL_CALL_ASSIGN` > **默认关**；`--fix` 会自动打开，保证自愈后真的复检三门。

| 门 | 规则 |
| --- | --- |
| `no-vague-crowd` | 动作描述不含指向人的模糊量词（一群 / 许多 / 若干 / 众人…；词表在 `scripts/vague-quantifiers.mjs`，只管人，不管「许多卷宗」这类物件） |
| `cast-roll-call` | 含人镜头写 `cut.rollCall`：谁 + 画面位置 + 朝向 + `人数：N 人` |
| `extras-counted` | 群演写明 `×N`，且每类至少 2 个不同变体（mob-sheet 下限由 `min_mob_variants` 控制，默认 2） |

三门都带确定性修复端：`node scripts/novel-storyboard.mjs fix-roll-call sb.json [--cast cast.json]` 幂等写回（已有合格的人工点名不覆盖，二次运行零变更）；webapp ⑦ 在 `validate` 之前常驻调用，`checkup --fix` 也可手动自愈。⑧ 关键帧把【人物】段与【出场点名】段分开，`frames/E*/manifest.json` 另存 `rollCall` 供 L3 预检。完整规则见 `SKILL.md` Step 0 与 `USAGE.md`「一致性工程」。

自测里每道门都有**击穿用例**——证明它真的会拦。

**让 cut 真的带上 `recipe`（可选生产端）**：`recipe-index` 输出只含机器字段的紧凑索引（纯 JSON，只挑 `kind: recipe` 的卡；技法卡也有 `must_phrases`，不能混进切镜 prompt），可以直接拼进切镜 LLM 的 prompt——**卡片正文一个字都别给**，正文带具体作品的人物／道具／示例帧。`fix-recipes` 是幂等修补：白名单 → 连排下限降级 → 中文必备短语补进 `frame` 末尾，只碰 `cut.recipe` 与 `cut.frame`，绝不动 `shot` / `h3Prompt`；修不动的引用一律清掉、不伪造镜头，并透明打印补/降级计数。本项目 webapp 已把这两步接在 ⑦ 切镜与 `validate` 之间，由配置页 `recipe_assign`（默认开）控制，关掉时行为与旧版逐字一致。

**镜头配方是可选挂载的语汇层**：cut 上可以写一个可选的 `recipe`（外部可选卡库中的卡片 id，**cut 级不是 segment 级**，**多格配方靠连续同 id 的分镜表达**，不是数组）。没装外部卡库照跑不误——本 skill 自包含，连解析卡片 frontmatter 的那 25 行都是自己写的，不跨目录 import。**本项目已装 shot-recipes**，webapp 的 validate / render 会自动挂 `--shots`，门从「未检」变真检。必备短语按提示词语种查：英文 `must_phrases` 或逐条对应的中文释义 `must_phrases_zh` 任一原样出现即算落地，中文 `frame` 不会被英文原词误拦。卡片的**建议景别与运镜刻意不设门**，只在报告的「配方」列加 `≠` 标记（悬停看建议值）、`checkup` 末尾出一段提示：配方是语汇不是法条，可选挂载的东西一旦变严就没人挂了，**误拦的门比没有门更糟**。

## 门失败会累积，`stats` 告诉你模型最常违反哪条规则

`validate` 与 `checkup` 每次都把门的结果追加到**当前目录**的 `.gates.jsonl`。积累几十次之后：

```bash
node scripts/novel-storyboard.mjs stats
```

它回答三个问题：

| 问题 | 说明什么 |
| --- | --- |
| **哪道门最常响** | 那条规则模型最常无视——**该改的是规则的措辞，不是再骂一遍模型** |
| **哪道门从没响过** | 可能是死门，也可能规则已经被模型内化了 |
| **失败详情长什么样** | 反复出现却没有对应门的那类问题，只能靠人看这些自由文本发现 |

这是从 SkillOpt「skill 文档是可训练状态」那套思路里拿的一条：**文档不是一次写好的说明书，是要按反馈迭代的东西**——但迭代要有依据，而不是靠印象。日志只累积证据，改不改、怎么改仍然是人的判断。

不想记就加 `--no-log`；写不进去会静默跳过，不影响校验本身。`.gates.jsonl` 已在 `.gitignore` 里。

## 报告长什么样

业内评审用的单页报告，页宽 1600：

- **KPI 带**：生成段数 / 分镜数与平均秒数 / 总时长 vs 目标 / 生成批次数 / 台词段数
- **分镜节奏带**（招牌图）：每集一行色带，**粗分隔 = 段边界（一次生成）**，片宽 = 分镜时长占比、颜色深浅 = 景别远近——深浅相间、长短相间就是好节奏；点一片跳到那张段卡
- **分集分镜表**：每段一张卡——**主分镜图**按顶层 `aspectRatio` 排版（默认 16:9，竖屏剧 9:16；旧数据的 `_meta.orientation` 与 frame 末尾标签只作兼容）（缺图显示提示词占位，**不装有**）、**子分镜条**缩略格、下方**五五分栏**：左列逐切分镜行（起点秒 · 秒数 · 景别 · 运镜 · 配方 · 画面摘要**从剧本认领的节拍自动带出**），右列 H3 提示词面板——逐镜换行直接可读，一键复制
- **生成批次单**：同场景 + 同光照的段归一批，共用同一张环境参考图——批次卡嵌场景设定图，列出需要的角色设定图和道具
- **配音对齐单**：每句台词对到**段号#切序**——TTS 音频贴到哪一段的第几切，全自动
- **质量门**面板 + 页眉徽章 + **导出 JSON**（下载的就是 `storyboard.json` 原样）
- **缩略图协议**：png 旁若存在 `<name>_thumb.webp`，frame/sheet 图自动 `src` 用缩略图、`data-full` 存原图（提示词面板里的路径保持原图不变）；缩略图由 webapp 的 `make-thumbs` 产出（400px webp q82），灯箱点击读 `data-full` 看 1080p 原图——报告页不再被几十张全尺寸图拖卡。`shuohao-report` 的 `rebaseAssets` 同步识别 `data-full` 属性
- 全部图形内联 CSS/SVG，零外部依赖，离线双击能开
- 报告界面默认中文，`render --lang en` 输出全英文界面（内置 zh / en 两套）——只切界面标签，与 `promptLang`（H3 提示词语言，默认英文）互相独立。英文界面下质量门标签同样翻译（阈值原样），门的失败详情与数据内容保持原文

## 五个 skill 的接力（管线到此闭环）

```
novel-outline    → outline.json    （什么：结构与分集）
novel-characters → cast.json       （谁：角色设定图）
novel-art        → art.json        （哪里：场景/道具设定图）
novel-script     → script.json     （戏：场次、节拍、台词）
novel-storyboard → storyboard.json （怎么拍：段、分镜、分镜图、H3 提示词）
```

- `seed <script.json> --eps 1-3 --aspect 16:9` 确定性展开每场的节拍清单（编号、每拍秒数、说话人）当切镜底稿，并把正式画幅写入顶层 `aspectRatio`；可选 `16:9` 或 `9:16`，省略时默认 `16:9`——**每拍几秒是算出来的，不让模型重新估**
- `seed` 加 `--staging staging.json` 自动把每场开场走位句写进骨架 `seedScenes[].blocking`（切镜时首段照抄）；站位表未摆人时按出场人物自动推导兜底句
- `render --frames <dir>` 按 `<seg.id>/f<N>.png` 找关键帧图，同时兼容 `gen_frames_v3` 的两层布局（`E01-01/f1.png` 也认 `E01/s01/f01.png`），图存在才挂、缺图显示占位不装作
- `validate --script` 是硬前提（分镜离开剧本没有意义）；`--outline` / `--cast` 查提示词人名，`--art` 让报告显示场景名并在批次单嵌设定图
- 每格交付画面提示词 + 挂图清单（场景/角色/道具设定图），出图在下游；H3 提示词 + 整套分镜图直接下单给 MiniMax H3

## 命令行直接用

```bash
node scripts/novel-storyboard.mjs seed script.json --eps 1 --aspect 16:9     # 切镜底稿
node scripts/novel-storyboard.mjs seed script.json --eps 1 --staging staging.json  # 带每场开场走位句
node scripts/novel-storyboard.mjs validate sb.json \
     --script script.json --outline outline.json --cast cast.json
node scripts/novel-storyboard.mjs checkup sb.json --script script.json
node scripts/novel-storyboard.mjs validate sb.json --script script.json \
     --shots /path/to/cards                                              # 可选：开镜头配方门
node scripts/novel-storyboard.mjs recipe-index --shots /path/to/cards      # 配方卡紧凑索引（纯 JSON，只含 recipe 卡）
node scripts/novel-storyboard.mjs fix-recipes sb.json --shots /path/to/cards  # 幂等修补配方引用并写回
node scripts/novel-storyboard.mjs validate sb.json --script script.json \
     --char-refs /path/to/character-refs-root                           # 可选：开十视图圣经卡对账门
node scripts/novel-storyboard.mjs validate sb.json --script script.json --roll-call     # 真检点名制三门
node scripts/novel-storyboard.mjs validate sb.json --script script.json --no-roll-call  # 显式关闭（手动 checkup 默认即关）
node scripts/novel-storyboard.mjs fix-roll-call sb.json --cast cast.json    # 幂等修补点名 / 去模糊量词 / 补数量与变体
node scripts/novel-storyboard.mjs checkup sb.json --script script.json --fix           # 自愈并自动打开三门复检
node scripts/novel-storyboard.mjs render sb.json --html \
     --script script.json --outline outline.json --art art.json > storyboard-report.html
node scripts/novel-storyboard.mjs render sb.json --html --lang en \
     --script script.json --outline outline.json --art art.json > storyboard-report.html   # 英文界面报告
node scripts/novel-storyboard.mjs export sb.json --script script.json   # H3 投产包
```

`export` 的投产结构固定：**每段一个文件夹** `E01-01/`——分镜图 `f1..fN.png` 和 `prompt.md` 同住（头部 Picture ↔ 文件对照表**明确 f1.png 是首帧**、各图钉在第几秒，分隔线以下是 h3Prompt 原样），根部 `manifest.json` 带 Picture 序图清单、切点时刻表、缺图标注。一个段文件夹 = 一次 H3 生成的全部材料。

## 边界

- 不写戏不改台词、不出设定图、不做视频生成与剪辑合成
- 口型/唇形同步暂不管——那是生成管线的事
- 秒数是**下给视频模型的生成时长**不是估算；段上限、分镜节奏区间都在 `params` 里按模型调
- 报告界面内置中英（`--lang`，默认中文）；提示词语言由 `promptLang` 单独控制（默认英文）
- 分镜图默认先出第一段的整套（3–5 张）看效果，确认画风和构图再往后补——一集约 30–40 格，方向错了整批重来

## 文件

```
SKILL.md                 给 agent 读的工作流
scripts/
  novel-storyboard.mjs   seed / validate / checkup / render / export / slug /
                         recipe-index / fix-recipes / fix-roll-call
  selftest.mjs           454 项断言，不调模型
  roll-call.mjs          点名制三门判定 + 确定性修复端 fixRollCall()
  vague-quantifiers.mjs  指向人的模糊量词词表（加一个词就多一条拦截）
references/
  schema.md              storyboard.json 结构 + 时长约束链
  h3-prompt.md           H3 提示词写法规范（官方方法论内化版）
  storyboard-pass.md     切镜：分段规则、导演运镜手感、常见病
  frame.md               分镜图的提示词与挂图合同
  report-style.md        报告的设计约定
examples/
  渡口-storyboard.json    《渡口》第 1 集完整分镜（10 段 34 切认领 35 拍），全部质量门通过，也是自测夹具
assets/
  report.webp            报告截图
```

## 自测

```bash
node scripts/selftest.mjs
```

自测断言覆盖节拍展开 / H3 骨架推导 / Seedance 拼装 / 统计与批次 / 质量门逐项击穿 / 配方卡库解析与挂载（含中文必备短语判定）/ seed / 渲染（含中英界面、图位画幅）/ H3 与 Seedance 导出。不调模型、不花额度、1 秒跑完；实时断言总数以 `node scripts/selftest.mjs` 的输出为准。改完脚本先跑这个。

**只在 macOS + Node 24 上实测过。** 代码没有平台相关调用，Linux 和更低版本 Node 理论上没问题，但**没验过**。
