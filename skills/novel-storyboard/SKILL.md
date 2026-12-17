---
name: novel-storyboard
version: 2.0.0
description: |
  给 AI 短剧出分镜：三层结构——段（一次视频生成，≤15 秒）→ 分镜（段内 2–5 秒的剪切，认领剧本节拍）
  → 分镜图（每切一张关键帧：主分镜图钉 0.00 秒，子分镜图钉各自切点）。
  每段自带一条 MiniMax H3 视频提示词（官方口径默认英文、逐镜换行，promptLang 可切中文）：对齐指令和
  [Shot k] 切点时刻由分镜结构推导、逐字对账，台词逐字进 <d> 块（写法规范已内化为
  references/h3-prompt.md，不依赖外部 skill）。
  产出 storyboard.json + Markdown + 单页评审报告（分镜节奏带 / 分集分镜表 / 生成批次单 /
  配音对齐单，含导出 JSON）。不出图——交付的是每格的画面提示词和它该挂哪些参考图。
  22 道质量门全部由脚本确定性检查（shot-recipe、char-refs 与点名制三门可选：分别挂上 shot-recipes 卡库 / 给 --char-refs / 给 --roll-call 才查，不挂就标 ⊘「未检」而不是 ✓ 通过）；
  export 一键导出 H3 投产包（每段提示词 + 按 Picture 序的分镜图清单）。零依赖、零 API key，用当前会话额度。
  Use when asked to 分镜、出分镜、镜头表、切镜、storyboard for AI short drama。
allowed-tools:
  - Read
  - Write
  - Bash
  - Task
  - Glob
triggers:
  - novel-storyboard
  - 分镜
  - 出分镜
  - 镜头表
  - 切镜
  - 首帧
  - storyboard
  - shot list
metadata:
  license: Apache-2.0
  requires:
    bins:
      - node          # >= 18，只用标准库，无 npm 依赖
  runtimes:
    - claude-code
    - codex
---

## novel-storyboard

给 AI 短剧出**分镜**——管线里第一个直接面对视频模型的层。**前提刻在骨子里：镜头是生成出来的，多切一镜的成本几乎为零**，所以这里不心疼镜头数量，上限只有一个：视频模型单段生成的时长（默认 15 秒）。

**核心机制：镜头认领节拍。** 每个镜头声明它覆盖剧本某场的哪几个连续节拍（`sceneIndex` + `beats: [起, 止]`），镜头不许跨场次——换景必换镜。这让分镜和剧本的关系变成可机械对账的：

| 交付 | 解决什么 |
| --- | --- |
| 节拍认领 | 每个节拍被恰好一个镜头认领、顺序不乱——剧本改了重跑 validate，失效的镜头当场点名 |
| 单镜头 ≤ 15 秒 | AI 视频单段生成上限，长对话在这里被强制拆镜（`params.maxShotSeconds` 按模型改） |
| 台词装得下 | 认领节拍的台词秒数 ≤ 镜头秒数——逐镜检查，不是拍脑袋 |
| 分镜图提示词 + 镜头正文 | 分镜图提示词（`frame`，中文，直呼角色名）给图像模型配合设定图出图；镜头正文（`shot`，中文，通用身份）写这几秒发生什么。景别是枚举，中文景别词必须写进分镜图提示词 |
| **H3 视频提示词（每段一条）** | MiniMax H3 的 I2VA 结构：固定对齐指令 + integrated_multimodal_description + overall_soundscape + non_diegetic_music。**认领节拍的台词逐字进 `<d>[Chinese] …</d>` 块**——对白、声景、配乐一段提示词全带上 |
| **Seedance 视频提示词（每段一条，程序拼）** | 跟 H3 并列。由脚本按官方结构拼：参考图声明、段级走位、逐镜量化字段、台词 `{}`、音效 `<>`、配乐 `（）`、编号约束。模型只写每切的 `shot`，不写秒数、编号和图片引用 |
| **Agnes 视频提示词（第三段线，程序拼）** | 本项目视频生成实际在用。webapp 在切镜落盘时把分镜段内联转成 `segment.agnesPrompt`（整段一段中文自然语言：`画风层 + 主体的位置状态 + 环境音效 + 背景音乐 + 量化字段`），视频生成直接读 `frames/<段号>/agnes-prompt.json`。内容源同 Seedance，分镜师不手写、validate 不查，见 `references/agnes-prompt.md` |
| 构图量化字段 | 每段 `blocking`（谁在左谁在右、间距），每镜焦距／机位／构图／视线落点／焦点／稳定性——不出分镜图时，它们就是构图的全部来源 |
| 生成批次单 | 同场景 + 同光照的镜头归一批，共用同一张环境参考图——AI 版的顺场表，脚本自动汇总 |
| 配音对齐单 | 每句台词对到镜号——TTS 音频贴到哪一段视频，脚本自动汇总 |

`{baseDir}` = 本文件所在目录。脚本 `{baseDir}/scripts/novel-storyboard.mjs`，零依赖，`node` 直接跑。

**边界（不做的事）**：不写戏不改台词（`novel-script` 的活）、不出场景/角色/道具设定图（`novel-art` / `novel-characters` 的活）、不做视频生成与剪辑合成。口型/唇形同步暂不管——那是生成管线的事。

---

### Step 0 — 定输入与范围

**script.json 是硬前提**——分镜离开剧本没有意义，validate/render 都必须给 `--script`。其余上游按有则用：

- `--outline` / `--cast`：提示词禁人名检查 + 报告里 C01 显示成人名
- `--art`：报告里 S01 显示成场景名 + 批次单嵌场景设定图
- `--shots <卡片目录>`：**可选**挂载 shot-recipes 的镜头配方卡库（指向 `shot-recipes/references/cards`，只接受目录不接受导出的 JSON），开 `shot-recipe` 门。没装 shot-recipes 就别给——本 skill 自包含，不依赖它。**本项目已装该卡库**：webapp 的 validate / render 会自动挂 `--shots`，门从「未检」变真检；⑦ 切镜还会按卡索引写 `recipe`、并在 validate 前跑 `fix-recipes` 幂等修补（见 Step 3）；手动跑 CLI 时仍要自己给
- `--char-refs <目录>`：**可选**接 character-refs 的十视图身份圣经卡（见 character-refs skill）。该目录是 character-refs 的工作根：`new` 出来的每个角色各占一个子目录，里面有 `asset.json` 与 `default/ten-view.v*.png` 圣经卡。开 `char-refs` 门（含人镜头的角色必须已出圣经卡），并在 Seedance 投产包里把圣经卡作为该角色主参考图自动注入。没接就别给——本 skill 不依赖它
- `--roll-call` / `--no-roll-call`：**点名制三门**（`no-vague-crowd` / `cast-roll-call` / `extras-counted`）。挂了才真检，没挂如实标「未检、不参与判定」；`checkup --fix` 或独立命令 `fix-roll-call <storyboard.json> [--cast cast.json]` 可幂等自愈。webapp ⑦ 的 validate 默认挂 `--roll-call`（`roll_call_assign=0` 关闭）。优先级：`--no-roll-call` > `--roll-call` / `--fix` > env `SHUOHAO_ROLL_CALL_ASSIGN` > **默认关**——手动 `checkup` 只读体检旧 run 时零扰动，不会把历史分镜判红；`--fix` 会自动打开三门以便自愈后复检。规则：动作描述禁「一群/许多/若干/众人」这类指向人的模糊量词（词表在 `scripts/vague-quantifiers.mjs`）；含人镜头写 `cut.rollCall`（谁 + 位置 + 朝向 + `人数：N 人`）；群演写明 `×N` 且每类至少 2 个变体。三门都带确定性修复端，不会只诊断修不好。

**一次切几集**：跟剧本的批次走（剧本写到哪就分到哪），默认一批 ≤ 3 集。

**先定画幅**：storyboard.json 顶层 `aspectRatio` 是分镜与下游出图共同遵守的正式合同，只接受 `16:9` 或 `9:16`。没有特别要求时使用 `16:9`；竖屏短剧明确写 `9:16`。

### Step 1 — seed 工作底稿

```bash
node {baseDir}/scripts/novel-storyboard.mjs seed <script.json> --eps 1-3 --aspect 16:9 > <workdir>/storyboard.json
```

确定性展开：每场的节拍清单（编号、动作/台词、每拍秒数、说话人）进 `seedScenes`，这就是切镜时的工作底稿；同时把 `--aspect` 写进顶层 `aspectRatio`，省略时默认 `16:9`。**每拍几秒是算出来的，不要让模型重新估。** shots 留空，切镜才是模型的活。

### Step 2 — 逐集分段切镜

每集一份任务，能并发就并发。每份任务拿到：

- `{baseDir}/references/storyboard-pass.md` 和 `{baseDir}/references/schema.md`（读它们，照着做）
- `{baseDir}/references/emotion-performance.md`（情绪表演写法，可选但推荐）
- `{baseDir}/references/carry-checklist.md`（承接自查：**可选、默认不阻断**，门之上的导演验收，管镜头之间接不接得上；出分镜图前、交付前对照一遍）
- 该集的 seedScenes 底稿 + 场景卡（art.json 的锚点与光照提示词）+ 角色卡（cast.json 的形象要点）

流程：**先按剧情单元分段**（每段 9–15 秒、不跨场），**段内切 2–5 秒的分镜**（对话正反打、关键动作插入特写、进场三件套——切镜语法都在 storyboard-pass.md），每切写一条分镜图提示词（中文，直呼角色名）、一段镜头正文 `shot`（中文，通用身份）和六个构图字段；每段写 `blocking`、`soundscape`，有配乐再写 `music`。全部分镜图与下游生成图必须保持顶层 `aspectRatio` 指定的同一画幅。

**每段的镜头正文照 `{baseDir}/references/shot-writing.md` 写**（协议无关：一切一个运镜、动作要做得完、台词逐字、声音分层、每切运动句必须独有防模板化、不写画风）。发给哪个视频服务，就再套哪份协议语法：MiniMax H3 见 `{baseDir}/references/h3-prompt.md`，Seedance 见 `{baseDir}/references/seedance-prompt.md`，Agnes（程序拼、不用手写）见 `{baseDir}/references/agnes-prompt.md`。三份协议共享的正文规则都在 shot-writing.md 一份里，不各自复述。
**情绪表演**：每个有人物的切，按 `{baseDir}/references/emotion-performance.md` 把情绪因果和可见微表演写进 `shot` 和 `h3Prompt` 的 `[Shot k]` 段落。不要用情绪标签（sad/angry/scared），用可见的生理细节和动作序列。

**表演前置层（结构化字段，可选但推荐）**：除写进 `shot` 的表演外，每个切可以另给两个字段——`acting`（≤60 字，按时间顺序只写身体可拍的细节：呼吸/眼神落点/手指/肩背/下颌/步伐/吞咽，禁情绪标签、禁角色名）和 `emotion`（≤40 字，写「因为什么、此刻想达成什么」，同样禁角色名）。`shot` 是画面总述（谁在哪做什么），这两个字段是给视频模型的表演指令，拼 Agnes / Seedance 提示词时固定插在运镜之后、画面正文之前；`h3Prompt` 目前不消费它们（H3 有首行对齐与 `<d>` 对账门，表演仍写进 `[Shot k]` 正文）。缺这两个字段只告警不拦，但「只有标签没有可拍细节」「含角色名」「超长」会被 `board.mjs` 的 `acting-emotion` 检查报错。

**每段写一条 `h3Prompt`**，照 `{baseDir}/references/h3-prompt.md` 写（官方方法论的内化版，**不依赖任何外部 skill**）。官方口径默认英文（`promptLang` 可切中文），**每个镜头独立一行**。要点：首行对齐指令和 `[Shot k]` 切点时刻**由分镜秒数推导，一个字符都不许漂**（validate 逐字对账）；认领台词**逐字**进 `<d>[Chinese] …</d>`；每切的运镜词写进自己那一行；声景与配乐分进后两个字段——**声景也是动作指令，画面改了声景一起改**。

**Seedance 提示词不用写**：`render` 报告的提示词面板和 `export --protocol seedance` 都会从上面这些字段现拼。视觉风格由调用方提交时附加，全局约束用 `--constraints <文件>` 给。

**Agnes 提示词也不用写**：webapp 在切镜落盘时把分镜段内联转成 `segment.agnesPrompt`（报告第三页签可见），视频生成读 `frames/<段号>/agnes-prompt.json`。它和 Seedance 内容同源，C6 防模板化靠共同层 `shot-writing.md` 的「每切运动句必须独有」从源头保证——改各切的 `shot`，别直接改拼出来的 Agnes 提示词（下次落盘会覆盖）。形态与拼装链见 `references/agnes-prompt.md`。

切完把 `seedScenes` 删掉。

### Step 3 — 校验 ⛔ 不能跳

```bash
node {baseDir}/scripts/novel-storyboard.mjs validate <storyboard.json> \
  --script <script.json> --outline <outline.json> --cast <cast.json> \
  [--shots </path/to/cards>] [--char-refs <十视图圣经卡根目录>]
```

22 道质量门全是代码：节拍全覆盖（分镜级，恰好一次、按顺序、连续）、段 0 < 总秒 ≤ 15、**每切 2–5 秒**、台词装得进分镜、每集总时长在剧本目标 ±15% 内、同框 ≤ 3 人（超了必须带拆解说明）、段号 E01-01 格式连号、中文景别词在分镜图提示词里、运镜用 H3 词表且在自己的 [Shot k] 段落里、**H3 对齐指令由分镜结构推导逐字对账 + 切点时刻逐个对**、**认领台词逐字进 `<d>` 块**、**提示词语言与 promptLang 一致**（双向查：中文写成英文、英文混进中文都拦）、分镜图提示词中文非空、**视频提示词不含角色名**（H3 正文不分语言、Seedance 镜头正文都查；分镜图提示词直呼其名放行）、**构图量化字段齐全**、**Seedance 镜头正文合规**（中文非空，不写时间、镜头编号、图片引用和协议符号）、场次/人物/道具对账剧本、**镜头配方对账**（可选门）、**十视图圣经卡对账**（可选门，见下）、**点名制三门**（可选挂载、默认关：动作描述不含指向人的模糊量词 / 含人镜头写 `cut.rollCall` / 群演写明 `×N` 且每类至少 2 个变体，见 Step 0）。

结构检查还会校验可选的 `aspectRatio`：只接受 `16:9` 或 `9:16`。它属于 storyboard.json 合同检查，不另算质量门。

**有违规逐条修，改完重跑，直到通过。**

**`shot-recipe`（可选挂载）**：给了 `--shots` 才查，不给就明说跳过。cut 上可以写一个可选的 `recipe`（配方卡 id，**cut 级不是 segment 级**，**多格配方靠连续同 id 的分镜表达**，不是数组），门查三条——id 在卡库里、卡片的每条必备短语出现在该切的 `frame` 里（两边小写化后 `includes`）、卡片 `cuts` 下限 ≥ 2 时连续同 id 的分镜数不得低于该下限。**必备短语按提示词语种查**：`must_phrases` 是英文、`must_phrases_zh` 是逐条对应的中文释义，英文原词或对应中文释义任一原样出现即算落地（中文分镜图提示词写「过肩取景、前景肩虚化」就过，不必硬塞英文），两者都没有才拦——避免中文 `frame` 被英文短语误拦。卡片的**建议景别与运镜不设门**，只在报告的「配方」列和 `checkup` 末尾提示偏离：配方是语汇不是法条，可选挂载的东西一旦变严就没人挂。

**让 cut 真的带上 `recipe`（可选生产端，两条新命令）**：

```bash
# 只给机器字段的紧凑索引（纯 JSON，只含 kind: recipe 的卡；技法卡不进来）
node {baseDir}/scripts/novel-storyboard.mjs recipe-index --shots <卡片目录>
# 幂等修补并原子写回：白名单 → 连排降级 → 中文必备短语补全；打印透明计数
node {baseDir}/scripts/novel-storyboard.mjs fix-recipes <storyboard.json> --shots <卡片目录>
```

`recipe-index` 的输出可以直接拼进切镜 LLM 的 prompt（`id｜卡名｜格数｜中文必备短语`）。**只给机器字段，卡片正文一个字都别进 prompt**——正文带具体作品的人物、道具与示例帧，塞进去会污染生成结果。`fix-recipes` 只碰 `cut.recipe` 与 `cut.frame`，绝不动 `shot` / `h3Prompt`（那两个由分镜结构拼成，改了会连锁触发 h3 首行对齐门与台词 `<d>` 对账门）；修不动的引用一律降级清掉、不伪造镜头，且降级先于补全，frame 里不留补出来的残句。本项目 webapp 把这两步接在 ⑦ 切镜与 `validate` 之间，由配置页 `recipe_assign` 开关（默认开，关掉时行为与旧版逐字一致）控制。

**`char-refs`（可选挂载）**：给了 `--char-refs <目录>` 才查，不给就明说跳过。该目录是 character-refs 的工作根（`new` 出来的角色各占一个子目录，里面有 `asset.json` 与 `default/ten-view.v*.png` 十视图身份圣经卡）。门查：每个含人镜头（`characters` 里非 VO 的角色）对应的角色必须已生成十视图圣经卡，缺卡的镜头逐条点名。配合 character-refs 的 `gen <asset> ten-view` 出卡后，Seedance 投产包会自动把圣经卡作为该角色主参考图（`kind: tenview`）注入；H3 协议则在切镜时手动把圣经卡声明为首张参考图（见 storyboard-pass.md 的「身份圣经卡」一节）。

### Step 4 — 输出与汇报

```bash
cd <输出目录>
node {baseDir}/scripts/novel-storyboard.mjs render <剧名>-storyboard.json --md \
  --script <script.json> --outline <outline.json> --art <art.json> > <剧名>-storyboard.md
node {baseDir}/scripts/novel-storyboard.mjs render <剧名>-storyboard.json --html \
  --script <script.json> --outline <outline.json> --art <art.json> > storyboard-report.html
```

报告界面语言用 `--lang zh|en` 指定（优先级 `--lang` > JSON 顶层 `lang` 字段 > 默认中文）——只切界面标签，与 `promptLang`（H3 提示词语言）互相独立。主分镜图与子分镜条按顶层 `aspectRatio` 排版；旧数据的 `_meta.orientation` 与 frame 末尾画幅标签只作兼容。`render` 用 `--frames <目录>` 找分镜图（`<目录>/<段号>/f<切序>.png`，默认当前目录）、用 `--images <目录>` 找批次单的场景设定图（`<目录>/<场景 slug>-sheet.png`，默认 `./images`），两个都可以指到任意路径——**本 skill 不产生这些文件**，下游出完图重跑一次 render 就能嵌进报告。`export --frames <目录>` 会把找得到的分镜图拷进投产包，不用手动往包里放。报告含：KPI 带、分镜节奏带（粗分隔 = 段边界、片宽 = 分镜时长占比、颜色深浅 = 景别远近、点击跳段卡）、分集分镜表（主分镜图 + 子分镜条 + 逐切分镜行 + 分镜图/H3 提示词复制按钮）、生成批次单、配音对齐单、质量门、导出 JSON。Markdown 版每段附完整 H3 提示词，直接复制可用。

汇报一句话说清：几集几镜、总时长 vs 目标、几个生成批次、报告路径；没过的门明说。

**不要说「已出图」**——这一步不存在了，交付的是提示词和挂图清单。

### Step 5 — 硬校验与导演看板（`board.mjs`，零依赖）

22 道门查「分镜内容合不合规范」，这一步查**结构性错误**——出现一条，下游一定跑不对：

```bash
# 五类硬校验（重复镜号 / 缺失引用 / 时长合计 / 前后镜出入点 / 表演层写法），有错退出码 1
node {baseDir}/scripts/board.mjs check <剧名>-storyboard.json \
  --script <script.json> --cast <cast.json> --art <art.json> [--cast-dir <run/cast>] [--json]

# 五类校验 + 单文件离线看板（左列逐镜时间码，右列情绪曲线 / 首帧 / 运动 / 复制）
node {baseDir}/scripts/board.mjs render <剧名>-storyboard.json <输出目录>/board.html \
  --script <script.json> --cast <cast.json> --art <art.json> [--frames <run/frames>]
```

- **重复镜号**：段号全局唯一；`cut` 若写了 `shotNo`（`no`/`shotNumber` 同义）必须整数、唯一、递增。
- **缺失引用**：`sceneIndex` 在 art.json 里找得到、`cut.sceneId` 与之一致；`characters`/`props` 的 id 在 cast.json / art.json 里存在；给 `--cast-dir` 时还要求该角色有 `front-full*.png` 定妆图（⑨ 真要取的那张）。
- **时长合计**：每镜 `seconds > 0`；段若写了显式 `seconds` 必须等于各镜之和；每集合计在剧本 `targetSeconds ±tolerance` 内。
- **前后镜出入点**：段起点接上一段出点、镜与镜入点接上一镜出点、出点不越段；`cut.in`/`cut.out` 若显式写了要与累计一致；同一段内不许跨 `sceneId`（换场必须换段）。
- **表演层写法**（`acting-emotion`）：`acting` >120 字、`emotion` >80 字、含角色真名、或只有情绪标签（「很悲伤/愤怒地看着」）而无身体载体 → 报错；两个字段都缺只记 warn。

看板是**单文件离线 HTML**：零外链、数据内嵌、双击即开；镜图有 `--frames` 时按 `frames/<集>/<段>-c<k>.png`（优先 `_thumb.webp`）内联引用，点开大图。本项目 webapp ⑦ 会在内容门全过后自动跑这两条（`webapp/board.py::_board_hard_check`），产出 `storyboard/board.html`；硬校验不过时步骤状态为 error，但保留本次结果供修。

**变更集（webapp ⑦ 顺手产出）**：每次 ⑦ 落盘 board 后，`webapp/change_set.py` 给每段算 12 位内容指纹（只覆盖会进出片提示词 / 参考图选择 / 时长的字段），与本轮开始前的指纹对比，写 `storyboard/segment-hashes.json` 与 `storyboard/change-set.json`（新增/改动/删除/未变）。配置 `video_only_changed: true` 时 ⑨ 只提交新增+改动的段，没有段变化就一段都不提交——重切一集后不必重烧其余集。默认关：指纹只覆盖 board 内容，⑧ 关键帧单独变了而 board 没变时它看不出来，所以默认仍是全量。

**画风锁（webapp ⑦ 顺手产出）**：`genre + look + aspectRatio` 三项目前决定画面长什么样。⑦ 落盘时算一个 12 位指纹存进 `storyboard/style-lock.json`；下次跑发现三项有变，就写 `storyboard/style-stale.json`（从什么变成什么、旧资产还剩多少关键帧/视频/定妆图）并出一条 warn——**只告警不删资产**（改一下 look 试一版是常态）。配置 `style_lock_enforce: true` 时，⑧ 会读这条失效记录并给关键帧脚本加 `--force`，绕过「帧内容没变就 skip」的复用；全部集成功后才把记录标成已处理，中途失败下次继续强制。默认关。


**交付规格锁（webapp ⑦ 上锁 / ⑫ 对账）**：集数、每集目标时长、画幅、分辨率档会被中途改（改配置续跑、单集重切、换画幅），成片出来才发现不符时返工最贵。⑦ 落盘时用 `webapp/delivery_spec.py` 把 `集号 / 段数 / 每集秒数 / aspectRatio / 分辨率档` 写进 `storyboard/delivery-spec.json`（`new` 出 ok，规格有变出 warn 并写明「A → B」）；⑫ 成片后 `verify` 拿实际文件对账：缺集列出来，有 ffprobe 就实测画幅（宽高比 1.6 判定）与每集时长（容差 `max(2s, 3%)`），差异只告警不阻断。交付页的规格行也会挂上「规格锁」并标出「与当前分镜不一致」。改规格不必解锁——重新跑 ⑦ 会自动改写锁并告警。

**成片交付页（webapp ⑫ 顺手产出）**：`webapp/delivery_page.py` 扫描 `storyboard/board.json` + `final/E##_final.mp4` + `frames/episodes/E##.mp4` + `frames/<段>.mp4`，在 run 根目录出 `delivery.html`：分集播放（成片优先，缺整集时按段折叠列出并可逐段下载）、规格核验（有 ffprobe 就实测分辨率/时长与声明对账，画幅不符或时长差 >2s 点名）、交付清单（成片/合集/分段/关键帧计数）。零外链、相对路径，整目录拷走不失效；这是给合作方看的「结果页」，制作台仍看 `report.html`。手动重出：`python webapp/delivery_page.py <run 目录>`。

最终落地：

```
<输出目录>/
├── <剧名>-storyboard.json
├── <剧名>-storyboard.md
├── storyboard-report.html         ← 双击就能开（22 道门 / 批次 / 配音对齐）
├── board.html                     ← 导演看板（逐镜时间码 + 首帧/运动提示词，board.mjs）
├── style-lock.json                ← 画风锁指纹（body: genre/look/aspectRatio）
├── delivery-spec.json             ← 交付规格锁（⑦ 上锁：集号/段数/每集秒数/画幅/分辨率档）
├── change-set.json                ← 变更集（新增/改动/删除/未变段号）
├── delivery.html                  ← 成片交付页（⑫ 后生成；分集播放 + 规格核验 + 下载）
├── manifest.json                  ← export 生成
└── E01-01/                        ← 一段一个文件夹 = 一次 H3 生成的全部材料
    ├── f1.png                     ← 主分镜图（下游出完放这儿）
    ├── f2.png …                   ← 子分镜图
    └── prompt.md                  ← H3 提示词（export 生成）
```

---

## 五个 skill 的接力（管线到此闭环）

```
novel-outline    → outline.json    （什么：结构与分集）
novel-characters → cast.json       （谁：角色设定图）
novel-art        → art.json        （哪里：场景/道具设定图）
novel-script     → script.json     （戏：场次、节拍、台词）
novel-storyboard → storyboard.json （怎么拍：镜头、首帧、批次）
```

分镜是消费端：seed 吃 script.json，分镜图出图（在下游）吃 art 和 characters 的设定图当参考，H3 提示词直接下单给视频模型，配音对齐单接 script 台词本的 TTS 产物。五份 JSON 各自的报告都带导出按钮，改完都能喂回各自的 render/validate。

## 边界

- 报告界面内置中英（`--lang`，默认中文）；提示词语言由 `promptLang` 单独控制（默认英文）
- 秒数是**下给视频模型的生成时长**不是估算——段上限按你的模型改 `params.maxSegmentSeconds`，切的节奏区间改 `min/maxCutSeconds`
- 口型/唇形同步暂不管——那是生成管线的事
- 分镜图不追求一次到位——它是给视频模型的构图锚，构图对、资产对就够，微调交给重生成
- **缩略图协议（2026-11-04）**：渲染时 png 旁若存在 `<name>_thumb.webp`，frame/sheet 图自动
  `src` 用缩略图、`data-full` 存原图（提示词面板的路径保持原图不变）；缩略图由
  `make-thumbs` 产出（400px webp q82），灯箱点击读 `data-full` 看 1080p 原图——报告页
  不再被几十张全尺寸图拖卡。`shuohao-report` 的 `rebaseAssets` 已同步识别 `data-full`。

## 门失败会累积

`validate` 与 `checkup` 每次都把门的结果追加到**当前目录**的 `.gates.jsonl`；跑 `stats` 汇总：

```bash
node {baseDir}/scripts/novel-storyboard.mjs stats
```

回答三件事：**哪道门最常响**（那条规则模型最常无视，该改的是措辞）、**哪道门从没响过**（可能是死门，也可能规则已被内化）、**失败详情长什么样**（反复出现却没有门的那类问题，只能靠人看）。

不想记加 `--no-log`；写不进去静默跳过，不影响校验。

## 自测

```bash
node {baseDir}/scripts/selftest.mjs
```

全套断言，不调模型、不花额度。22 道质量门每一道都有击穿用例（含「未检 ⊘」三态）。改完脚本先跑这个。

## 自带样例

`{baseDir}/examples/渡口-storyboard.json`：《渡口》第 1 集完整分镜——10 段 34 切认领剧本全部 35 拍，平均 3.5 秒一切，共 119 秒 / 目标 120 秒，2 个生成批次，每段带完整的 H3 视频提示词（多图对齐 + 切点时刻全部对账通过）。当质量基准，也是自测夹具。
