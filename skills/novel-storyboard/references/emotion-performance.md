# 分镜情绪表演参考

> 来源：船长AI视界 `chuanzhang-fenjing-biaoqing` 的分镜情绪融合方法论
> 适配：novel-storyboard 的 cut 结构 + H3 视频提示词格式
> 用法：每切的 `frame`（分镜图提示词）和 `h3Prompt` 的 `[Shot k]` 段落中，融入情绪表演描述。

---

## 核心原则

### 1. 情绪不是标签，是因果链

不要写"sad""angry""scared"。每个有人物的镜头先确定：

```
触发 → 目标 → 阻碍 → 保护策略 → 潜台词
```

然后在提示词中体现**当前因果的当前可见阶段**。

### 2. 三轴控制

| 轴 | 范围 | 含义 |
|---|---|---|
| 内部情绪压力 | 1–5 | 角色内心感受到的强度 |
| 外显幅度 | 1–5 | 肉眼可见的表达程度 |
| 自我控制 | 1–5 | 角色克制情绪的程度 |

数字只作为控制说明，必须同时翻译成可见动作。

### 3. 错峰传播（不要整张脸同时达到最大幅度）

默认让眼神先变化，再依次错峰传到：

```
眼睑 / 眉 → 呼吸 → 嘴角 / 嘴唇 → 下颌 → 头部 → 肩膀 → 手 → 声音
```

整张脸同时绷紧是 AI 生成最常见的"僵硬脸"来源。

### 4. 保留余波

情绪顶点之后不要立刻复位。有一个缓慢消退的过程——呼吸才刚平复、眼角还有水光、手指还维持着刚才的力度。

---

## 在 cut 中的写法

### frame（分镜图提示词）中的情绪

分镜图是关键帧，写**当前瞬间**的可见状态：

```text
Cinematic, live-action, close-up of a woman's face, her eyes wide and glassy with unshed tears, lips parted as if holding back a sob, a single strand of hair clinging to her tear-damp cheek, soft diffused key light from the left, shallow depth of field with the background completely blurred, film still, 85mm lens, subtle film grain.
```

要点：
- 写**当前瞬间**，不写按秒变化的动态情绪时间线
- 用可见的生理细节（glassy eyes、parted lips、clinging hair）替代情绪标签
- 光线和景深本身也在传达情绪（soft diffused key light = 脆弱感）

### h3Prompt 的 [Shot k] 段落中的情绪

在 `integrated_multimodal_description` 的每个 `[Shot k]` 段落中融入：

```text
[Shot 1] Cinematic, live-action, close-up. She stares at the photograph on the table, her breath catching as she recognizes the handwriting. Her pupils dilate, eyelids flutter once, then freeze. A delayed sharp inhale through the nose, jaw tightens, throat works in a silent swallow. Eyes remain fixed on the photo, glassy with realization. Internal pressure 4/5, external expression rises from 1/5 to 3/5, self-control drops from 5/5 to 3/5. Camera holds on her face, no cut.
```

要点：
- 情绪因果写在动作描述中（recognize the handwriting → breath catching → pupils dilate）
- 三轴控制作为控制说明附在段落末尾
- 运镜由情绪触发（camera holds because the moment demands it）

---

## 完整情绪链（按需选择）

不是每个镜头都要写完整链条。根据镜头时长选择：

| 镜头类型 | 情绪链深度 |
|---|---|
| 1–3 秒闪现/插入 | 只写**当前阶段**（如：识别瞬间） |
| 4–8 秒简单动作 | **基线 → 识别 → 抵抗** |
| 5–10 秒无台词反应 | **基线 → 识别 → 抵抗 → 生理泄漏 → 顶点** |
| 8–15 秒完整情绪弧线 | **基线 → 识别 → 抵抗/社交面具 → 生理泄漏 → 顶点/决定 → 余波** |

---

## 空镜处理

镜头没有人物时，不要虚构面部动作。情绪通过以下方式体现：

- 门外停顿（角色在画外）
- 道具受力（手在门把手上收紧）
- 呼吸画外声
- 摄影机停止（原本运动的镜头突然静止 = 情绪冲击）

```text
[Shot 2] At 00:03.000, the camera cuts to an empty doorway. The camera is completely still — no pan, no tilt, no push. From off-screen, a sharp intake of breath, then silence. The door handle trembles slightly under unseen pressure. Wide shot, natural light, shallow depth of field focusing on the worn wood grain of the door.
```

---

## 示例

### 示例 1：3 秒闪现（只写当前阶段）

**差**：She is shocked and scared.

**好**：
```text
[Shot 1] Cinematic, live-action, extreme close-up on a single eye. The pupil is blown wide, reflecting the sudden flash of light from the doorway. Eyelid twitches once — a reflex, not a blink. Static shot, macro lens, shallow depth of field.
```

### 示例 2：8 秒情绪弧线（完整链条）

**差**：She feels sad and cries.

**好**：
```text
[Shot 1] Cinematic, live-action, medium close-up. She reads the letter, her eyes scanning the words left to right. At the signature, her breathing shallows — the recognition hits. Eyelids squeeze shut for half a second, a self-protective reflex; then open, glassy. Jaw tightens, throat works in a silent swallow. Tears pool but do not fall — she will not let them. Internal pressure 4/5, external expression 2/5, self-control 4/5. A single tear escapes, tracing a slow path down her cheek. Camera pushes in slowly on her face, stopping just before the tear reaches her lip. The push stops. The tear hangs.
```

### 示例 3：空镜（无人脸）

**差**：The room is empty and sad.

**好**：
```text
[Shot 2] At 00:04.000, cut to the abandoned dining table. A single teacup, still half-full, steam long gone. The chair opposite is pulled out — someone was there. From off-screen, a floorboard creaks once, then silence. The camera does not move. Wide shot, natural window light from the left, film still, 35mm lens, subtle grain.
```

---

## 与 H3 提示词的集成位置

情绪表演描述放在 `integrated_multimodal_description` 的每个 `[Shot k]` 段落中，不单独成段。结构不变：

```
对齐指令（由分镜结构推导）
integrated_multimodal_description:
  [Shot 1] ...（首格锚定 + 动作 + 运镜 + 情绪表演 + 对白）
  [Shot 2] At 00:0X.XXX, ...（切点时刻 + 动作 + 运镜 + 情绪表演 + 对白）
overall_soundscape: ...
non_diegetic_music: ...
```

`表情：` 的内容**翻译进** `[Shot k]` 段落，不另存为独立字段。

---

## 自检清单

- [ ] 有没有用情绪标签（sad/angry/scared/happy）替代可见表演？
- [ ] 有没有让整张脸同时达到最大幅度？
- [ ] 有没有保留情绪顶点后的余波？
- [ ] 空镜有没有虚构面部动作？
- [ ] 三轴控制是否同时有数字和可见动作翻译？
- [ ] 运镜是否由情绪触发、完成作用后停止？
- [ ] 人物身份/服装/空间/道具/左右关系是否与同场景其他镜头一致？