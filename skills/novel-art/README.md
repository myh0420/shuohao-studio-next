[![中文](https://img.shields.io/badge/%E4%B8%AD%E6%96%87-8b1a1a?style=for-the-badge)](README.md)
[![English](https://img.shields.io/badge/English-f2e3e3?style=for-the-badge&labelColor=f2e3e3&color=b07070)](README.en.md)
[![关注作者 X](https://img.shields.io/badge/%E5%85%B3%E6%B3%A8%E4%BD%9C%E8%80%85-%40eternityspring-b07070?style=for-the-badge&labelColor=8b1a1a&logo=x&logoColor=f2e3e3)](https://x.com/eternityspring)

# novel-art

给 AI 短剧出**美术设定集**：场景 + 叙事道具。前提刻在骨子里：**这是 AI 生成，不是实拍**——没有堪景、搭景、置景采买，环境和道具都是要被生成几十次还得长一样的资产。交付物不是置景清单，是一致性方案。

**场景层**：

- **设计意图** — 这个空间为哪场戏存在，不是户型说明
- **一致性锚点**（每景 3–5 个） — 每次生成必现的可辨识特征（补丁船篷、断裂的第七块桥板）。观众靠它认场景，QC 靠它核对生成镜头有没有漂
- **光照时段变体** — AI 换时段是**重新生成不是重新打灯**，每个状态落成完整英文提示词
- **变体机制** — `variantOf` + `changes` 把衍生场景挂在母场景上，提示词里写明出图时要拿母场景成图当参考

**道具层**（只收**叙事道具**：有特写、跨集、承载剧情，通常 3–8 件）：

- **戏剧功能** — 皮箱是全剧悬念、旧砚是爆点实体——先说它在剧里干什么
- **状态变体** — 合上/打开、藏着/摊开：道具有状态弧，每个状态一张参考图
- **尺度参照** — 手持级/桌面级/家具级，英文短语写死进提示词——AI 把手持道具画成家具尺寸是高频事故
- **白底无手** — 道具图要被贴进各种镜头，必须纯白可抠；拿着道具的手是最常见污染

场景陈设归场景锚点、一次性手部道具镜头级提示词解决——都不单独建资产。

产出 `art.json` + Markdown + 一个双击就能开的 `art-report.html`。报告界面默认中文；render 加 `--lang en` 输出全英文界面（或在 art.json 顶层写 `"lang": "en"`，`--lang` 优先）： 英文界面下质量门标签同样翻译（阈值原样），门的失败详情与数据内容保持原文。

![art-report.html](assets/report.webp)

## 质量门：10 道，全是代码

与仓库里另外两个 skill 同一主张：**checklist 交给模型自觉是靠不住的**。

| 门 | 规则 |
| --- | --- |
| 一致性锚点 | 3–5 个（场景与道具同规） |
| 光照状态 | 每景 ≥1 且落成英文提示词 |
| **无人** | 反向提示词禁人（场景与道具都查） |
| 提示词语言 | 全部英文 |
| 提示词不含角色名 | `validate --cast cast.json` 才查；不给就**明说跳过** |
| 变体引用完整 | `variantOf` 指向存在的场景且带 `changes` |
| **道具状态** | ≥1 且落成英文提示词 |
| **道具尺度** | scale 枚举对应的英文短语必须出现在提示词里 |
| **道具无手** | 反向提示词禁 hands/fingers |
| **道具白底** | 设定图必须 pure white background |

自测里每道门都有**击穿用例**——证明它真的会拦。

### `fix-gates`：门没过就自动修，不是只报一遍

`checkup` 只诊断、`render` 只展示。以前报告里挂 4 项，点多少次「重跑本步」还是同样 4 项：
`seed` 每次从大纲重建 `art.json`，LLM 填充只补 `image.prompt`，从不补 `sheet`、中文残留、
尺度短语、禁人词。**checklist 是代码，修它也必须是代码。**

```bash
node scripts/novel-art.mjs fix-gates art.json --cast cast.json
```

确定性、幂等、不调模型，原子写回 `art.json` 并立刻复检 10 道门：

- 反向词补禁人（道具另补禁手）；机器字段里的中文先做词组替换再去残留
- `lighting` / `states` 的中文字符串规范成 `{state, 英文 prompt}`
- `scale` 归一成中文枚举；`handheld-scale` 之类连字符写法改成门认的 `handheld scale`
- **旧版出图脚本把图片路径写进 `image.sheet`** —— 迁移到 `image.sheetImage`，重建成
  含「pure white background / 尺度短语 / 禁人禁手」的英文版面指令（这是白底门和尺度门必挂的根因）
- 锚点补到 3–5 个 `{name, desc}`、光照/状态补英文兜底、失效变体声明移除、角色名从提示词摘掉

修补清单逐条打印；复检仍有未过项 `exit 1`（流水线据此硬阻断，不带着废资产进下一步）。
跑第二遍输出「无需修补」，文件内容逐字节不变。

## 跟另外两个 skill 的接力

```
novel-outline    → outline.json （什么：结构与分集）
novel-characters → cast.json    （谁：角色资产）
novel-art        → art.json     （哪里 + 手里拿的：美术资产）
```

- `seed <outline.json>` 确定性预填场景与道具两张清单，连出现集、承载爽点一起搬；大纲没有 `props` 时道具留空，模型按 `prop-pass.md` 从原文提取
- `validate --cast <cast.json>` 用角色表查提示词里有没有混进角色名

## 命令行直接用

```bash
node scripts/novel-art.mjs seed outline.json > art.json      # 从大纲预填场景骨架
node scripts/novel-art.mjs validate art.json --cast cast.json
node scripts/novel-art.mjs checkup art.json                  # 只跑质量门
node scripts/novel-art.mjs fix-gates art.json --cast cast.json  # 自动修补 10 道门并复检
node scripts/novel-art.mjs render art.json --html            # 出报告（界面默认中文）
node scripts/novel-art.mjs render art.json --html --lang en  # 英文界面报告
```

## 设定图的版面规格

**本 skill 不出图**，交付的是 `image.sheet`——一段给出图模型的完整版面指令。出图在下游，
那里要选模型、画风、画幅，这三件事在这一层一个都答不了。

场景和道具各一条，版面都是**主视角大图 + 底部和右侧的 L 形细节边框**：场景细节格放锚点特写，
道具细节格放锚点特写 + 其他状态 + 侧面。场景**无人**；道具另加**无手、纯白背景**。
变体场景的指令里写明要拿母场景成图当参考。完整规格见 `references/sheet.md`。

## 文件

```
SKILL.md                 给 agent 读的工作流
scripts/
  novel-art.mjs          seed / validate / checkup / fix-gates / render / slug
  selftest.mjs           180 项断言，不调模型
references/
  schema.md              art.json 结构 + 硬规则
  scene-pass.md          怎么填场景设定（AI 短剧的思路）
  prop-pass.md           怎么选、怎么填叙事道具
  sheet.md               设定图的版面规格
  report-style.md        报告的设计约定
examples/
  渡口-art.json           《渡口》三场景 + 两件道具样例，全部质量门通过
assets/
  report.webp            报告截图
```

## 自测

```bash
node scripts/selftest.mjs
```

180 项断言，覆盖 seed / 10 道门逐项击穿 / 渲染（中英界面）/ 导出。不调模型、不花额度、1 秒跑完。改完脚本先跑这个。

## 题材分流与占位重试（流水线侧，2026-11-26）

这两条是 `webapp/creative.py` 的流水线行为（改完需重启 8765），skill 本体的 10 道门不变：

- **填充提示词按题材分流**：先探测题材（`is_ancient_cn`，老数据从题材名兜底）。**古装/仙侠**——negativePrompt 禁现代元素（玻璃幕墙/电线杆/空调/汽车/霓虹），硬性写中式古建语汇；**都市现实**——反过来必须写现代室内陈设/办公家具/城市街景/玻璃隔断，**禁写飞檐斗拱青瓦等古建语汇**，negativePrompt 不禁现代元素。都市剧误套古建禁令、提示词自相矛盾的病根就在这。
- **占位/半截资产可重试**：`fix-gates` 塞的占位资产有三种形态（summary 占位串、`Anchor 1/2/3` 锚点、通用兜底提示词），④b′ 复修补要三种都认成「还没填」才重新出图；只认前两种会让 token 截断的半截资产永久留下通用提示词。

**只在 macOS + Node 24 上实测过。** 代码没有平台相关调用，Linux 和更低版本 Node 理论上没问题，但**没验过**。
