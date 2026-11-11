# 十视图「直接生成」ZONE B 微距区 · 诊断清单

> **状态：已修（2026-11-11，用户选「保留六格 + 织物多角度/空白」退路）** —— 见文末 §8
> 范围：仅 `direct` 模式整卡 prompt 的 ZONE B 六细节区；`composite` 分格模式不在本次问题内、也不受修法影响
> 证据：直接调用 `build_zone_b(derive_spec(asset), asset)` 拿真实产出 + 对全部 15 个去重角色做量化统计
> 修法落点：只改 `skills/character-refs/scripts/studio_direct.py::build_zone_b`（+ direct 侧 helper）；
> **共享 `studio_tenview_spec.py` 与六格布局定稿一字未动 → composite 零扰动**。回归锁 `output/_tests/_zone_b_test/verify.py`（116 项）。

---

## 0. 一句话结论

喂给模型的 ZONE B 6 行里，**15/15 角色都有重复行、15/15 都带身体部位词、9/15 混进否定句/非物件描述**，且和同卡顶部 `STRICTLY NO ... NO neck, NO skin, NO legs, NO body parts` 的硬约束**直接自相矛盾**——模型画崩是必然，不是随机抖动。

---

## 1. 量化统计（15 个去重角色，每角色 6 行，共 90 行）

| 角色 | details 条数 | 真物件(real) | 重复行 | 带身体词行 | 否定/非物件行 |
|---|---:|---:|---:|---:|---:|
| 周成 | 3 | 2 | 2 | 4 | 0 |
| 如意 | 4 | 3 | 1 | 5 | 1 |
| 守衡大能·云岚 | 3 | 2 | 2 | 3 | 0 |
| 平安 | 4 | 3 | 1 | 6 | 4 |
| 执律长老 | 3 | 2 | 2 | 6 | 0 |
| 林玥 | 4 | 3 | 1 | 5 | 2 |
| 死士乙 | 3 | 2 | 2 | 3 | 3 |
| 死士甲 | 4 | 3 | 1 | 6 | 3 |
| 沈玉 | 4 | 3 | 1 | 4 | 1 |
| 玄衡叟 | 3 | 2 | 2 | 4 | 0 |
| 老吴 | 3 | 2 | 2 | 2 | 1 |
| 苏晓 | 4 | 3 | 1 | 5 | 1 |
| 赵凯 | 2 | 2 | 2 | 6 | 0 |
| 陆沉 | 4 | 3 | 1 | 6 | 4 |
| 陈敬山 | 2 | 1 | 3 | 1 | 0 |

**汇总**：有重复行 **15/15 角色**（合计 24 行重复）；带身体词 **15/15**（合计 66 行）；否定/非物件 **9/15**（合计 20 行）。

> 判定口径：`重复行` = 6 行里 `len(lines) - len(set(lines))`；`带身体词` = 命中 `skin/arm/forearm/leg/neck/hair/wrist/sleeve/shoulder/chest/torso/hand/finger/waist/hip/calf/knee`；`否定/非物件` = 命中 `no/none/without/remains/unadorned/no additional/not visible`。

---

## 2. 真正喂给模型的 6 行（真实产出，未加工）

### 陆沉
```
Detail 1: None; short practical hairstyle with naturally loose bangs, lying alone on grey background.
   ← 否定句 "None;" + 发型，根本不是物件
Detail 2: An identification badge hanging from a lanyard around the neck, resting against the
          chest over the shirt, lying alone on grey background.
   ← 工牌是真物件，但被 "around the neck / against the chest" 绑在身体上
Detail 3: Sleeves casually pushed up to the forearm; no additional sleeve accessories, ...
   ← 袖型/否定句，非物件，带 forearm
Detail 4: extreme macro of the fabric of ... blazer; sleeves rolled to mid-forearm; collar open ...
Detail 5: extreme macro of the fabric of ... trousers paired with black leather casual shoes ...
Detail 6: extreme macro of the fabric of ... blazer; sleeves rolled to mid-forearm; collar open ...
   ← 和 Detail 4 一字不差
```

### 周成（4/6 是复制粘贴）
```
Detail 1: A small antiquated jade pendant ... beneath the sweater neckline ...
Detail 2: Left sleeve occasionally pushed up to the mid-forearm when nervous, revealing
          slightly wrinkled skin and a thin silver wristwatch with a worn leather band ...
   ← forearm + skin + wristwatch，ZONE B 明令 NO skin/NO arm
Detail 3: extreme macro of the fabric of Deep teal crewneck knit sweater ...   ← pad
Detail 4: extreme macro ... trousers ... paired with oxford shoes and socks ...  ← pad
Detail 5: extreme macro of the fabric of Deep teal crewneck knit sweater ...   ← 和 3 重复
Detail 6: extreme macro ... trousers ... paired with oxford shoes and socks ...  ← 和 4 重复
```

---

## 3. 三个根因（精确代码位置）

### 根因 A — 重复：`fabrics[fi % len(fabrics)]` 取模循环
- 位置：`skills/character-refs/scripts/studio_direct.py:426-437`（`build_zone_b` 的 pad 补位循环）
- 机制：`real` 只有 1~3 条（details 里能当独立物件的少），不足 6 格就靠 `while len(lines) < 6` 补。补位素材取自 `_wearings(asset)` 的 `[outer, top, bottom, skirt, cape]` 中非空项，多数角色只有 2 项（上衣 + 下装），却要补 3~4 格 → `fi % 2` 必然转回同款。
- 加重因素：pad 措辞模板完全固定（只有 `{base}` 不同），因此即使 base 不同也高度雷同；base 相同则一字不差。
- 极端：`陈敬山` real 仅 1 条 → 补 5 格 / 2 种 base → **3 行重复**。

### 根因 B — 胳膊腿/皮肤：护栏被 `split('.',1)[0]` 砍掉
- 位置：`studio_direct.py:423`
  ```python
  phrase = macro.split('ONE DETACHED costume prop:', 1)[-1].split('.', 1)[0].strip()
  ```
- 机制：`derive_spec()` 生成的 macro 串（`studio_tenview_spec.py:392-396`）本自带护栏：
  ```
  Studio product photography of ONE DETACHED costume prop: {de}. The object lies alone
  on a plain gray surface, entirely removed from the body ... Absolutely NO skin, hair,
  face, neck, fingers, arm or torso - the object alone fills the frame. {_ERA_LOCK}
  ```
  `build_zone_b` 先剥前缀、再按第一个句点截断，**只留下 `{de}` 那一句**，后面整段 `NO skin/hair/neck/arm/torso` 护栏全部丢失。而 `{de}` 就是 `details[].en` 原文，全是穿戴态（around the neck / pushed up to the forearm / resting against the chest / revealing skin）。
- 结果：ZONE B 头部（`studio_direct.py:105` `STRICTLY NO ... NO neck, NO skin, NO legs, NO body parts`）与 6 行内容**正面冲突**。

### 根因 C — 非物件混入：details 槽位本就不是「独立物件」
- 位置：`studio_direct.py:419-425`（筛选）+ `studio_tenview_spec.py:377-381`（只过滤鞋）
- 机制：`details` 是 hair / neck / sleeve / feet 四槽的**穿戴状态描述**，`inferred` 出来的大量是否定句或状态句。现有过滤 `_FOOT_SLOTS`/`_FOOT_RE` **只挡了鞋**，没挡：
  - hair 槽 → `None; short practical hairstyle...`（否定 + 发型）
  - neck 槽 → `No visible neckwear; shirt collar remains neat`（否定句）
  - sleeve 槽 → `Sleeves ... no additional sleeve accessories`（袖型 + 否定）
- 这些被当成「独立道具」喂进去。真正能当微距物件的（玉佩、工牌、发簪、腕表）反而裹在 `around the neck / beneath the sweater neckline` 的穿戴语境里没被剥离。
- 加重：pad 的 `base`（`studio_direct.py:433`）取的是**穿着态整句**（`sleeves rolled to mid-forearm`、`xing teng leg wraps bound for mobility`、`paired with oxford shoes`），和 `lying alone on grey background` 自相矛盾，还把已过滤的鞋/腿从后门带了回来。

---

## 4. 数据流向（护栏在哪一步丢）

```
asset.json  outfits[].details[]  (hair/neck/sleeve/feet 槽，穿戴态自然语言，含否定句)
      │
      ├─ derive_spec()  [studio_tenview_spec.py:373-408]  —— composite / direct 共享
      │    过滤鞋(slot/正则) → 每条包成
      │    "ONE DETACHED costume prop: {de}. ... Absolutely NO skin/hair/neck/arm/torso ..."
      │    → spec.macro[]（不足 6 条用 robe/trouser pad + _ERA_LOCK 循环补齐）
      │
      └─ build_zone_b()  [studio_direct.py:408-438]  —— 仅 direct
           • 只认含 "ONE DETACHED costume prop:" 的项（丢弃共享 pad 与 _ERA_LOCK）
           • split('.',1)[0]  ← ★ 护栏在这一步被砍掉（根因 B）
           • 不足 6 行 → fabrics[fi % len] 取模补位  ← ★ 重复（根因 A）
           • base 取穿着态整句  ← ★ 身体词从后门回来（根因 C）
                    │
                    ▼
        ZONE_B_HEAD（NO body parts）+ 6 行 Detail  →  拼进整卡 prompt（build_prompt:480）
                    │
                    ▼
                 出图模型：收到「禁止身体部位」+「6 行全在描述身体部位」→ 画崩
```

**关键约束**：`derive_spec()` 是 `composite`/`direct` 共享的；历史修复（`b984ee9a`）已确立「共享 spec 一个字不动、`direct` 侧自扫门前雪」的原则。因此**建议所有修法都收敛到 `studio_direct.py` 的 `build_zone_b` + ZONE_B 常量**，不碰 `studio_tenview_spec.py` → composite 零扰动。

---

## 5. 顺带发现（非用户所问，但同区）

1. **prompt 长度浪费**：pad 的 `base` 是整句服装描述（几十个词，含袖/领/裤/鞋搭配），6 行里重复塞同一段，既涨 token 又强化重复。
2. **`_ERA_LOCK` 被误丢**：`build_zone_b` 剥前缀时把 `_ERA_LOCK`（禁现代皮靴/拉链/塑料）一起丢了。历史原因是它会把现代角色强画成古装（故当初故意丢）；但正确做法应是「保留中性 wardrobe 锁、只丢古装专属措辞」，而非整段丢——目前靠 `build_prompt` 的全局 `_WARDROBE_LOCK` 兜底，ZONE B 局部没有题材锁。（低优先级，全局锁已覆盖）
3. **`NO body parts` 硬约束本身合理**：不该删；该修的是下面 6 行，不是把约束放宽。

---

## 6. 建议修法（**未执行**，供决策；按「允许少于 6 格」方向）

### 6.1 三个根因对应改法（全部收敛到 `build_zone_b`）
| 根因 | 改法 |
|---|---|
| A 重复 | 若采用「允许少于 6 格」：**直接取消 pad 补位**，`real` 清洗后有几条输出几条（下限 1~2 条），不再取模凑 6。连带改 ZONE_B 头 `Exactly 6` → `3 to 6`（或 `up to 6`）、`ABSOLUTE_LAYOUT:83` 的 `six object-detail squares` → `up to six`。 |
| B 护栏丢失 | 不再 `split('.',1)[0]`；改为从 `{de}` 提取后**显式补回**独立物件约束句（如 `Fully detached from any body: NO skin, hair, face, neck, fingers, arm, leg or torso; the item alone fills the frame.`），让 6 行与 ZONE_B 头一致。 |
| C 非物件 | 加一层 `real` 清洗：① 命中否定/状态句（`None;` / `No visible` / `no additional` / `remains` / `never`）的整条丢弃（宁可少一格）；② 从 `{de}` 里剥掉穿戴语境介词短语（`around the neck` / `against the chest` / `resting against` / `pushed up to the forearm` / `beneath the ... neckline`），只留物件名词核心（玉佩/工牌/发簪/腕表）；③ pad 若保留，`base` 只取衣物名词 + 材质色，不取穿着态整句。 |

### 6.2 「允许少于 6 格」的实现要点与风险
- **下游影响**：`direct` 只产 `ten-view.v1.png` 整卡、**不产 `parts/`**，⑩漂移检测按整卡比对、分镜/关键帧按 `ten-view.v1.png` 整卡消费，**都不解析 ZONE B 格数** → 改格数对下游零影响。`composite` 分格固定 6 格不受影响（不动 `derive_spec`）。
- **风险 1（需真机冒烟）**：用户实测定稿是六格布局，改成 3~6 格会改变整卡视觉平衡；且图像模型对「up to six / 3 to 6」这类弹性数量的遵循度通常不如「exactly 6」，可能仍画 6 格（含空白格）或干脆少画。首次真用需出图确认。
- **风险 2**：清洗是启发式正则，边界 case（如「wristwatch」带 wrist 被身体词误杀）需白名单保护；建议配一组 mock 用例锁住「玉佩/工牌/发簪/腕表保留、`None;`/袖型/否定句丢弃」。
- **若不接受弹性数量**：退路是保留 6 格，但 pad 改成 6 种**不同角度**的同角色织物描述（纹理 / 内衬 / 走线 / 衣摆 / 纽扣 / 色卡），同样能消除「一字不差」的重复，且不动布局定稿。

### 6.3 建议回归锁
- 新增 `output/_tests/_zone_b_test/verify.py`：对全部真实 `asset.json` 断言「无重复行 / 无身体词行 / 无否定句行 / 真物件至少保留 N 条」；对 15 角色全量跑，防启发式清洗误杀。
- 保留一条「真缺物件时宁可少格也不脑补」的断言，避免回到 pad 硬凑。

---

## 7. 决策记录（2026-11-11）
- 第一轮：用户选 **「先只给诊断清单」** → 只出本文档，未改代码。
- 第二轮：用户放弃「允许少于 6 格」既定方向（因 6.2 风险 1：图像模型对弹性格数遵循度差、且会动实测定稿六格布局），改选 **6.2 退路**：「保留六格，但 pad 不够的剩余空位换织物不同角度或空白背景无物体」→ 本次据此执行，见 §8。

---

## 8. 修复记录（2026-11-11，退路方案已落地）

### 8.1 量化前后对比（15 个去重角色，每角色 6 行，共 90 行）
| 指标 | 修复前 | 修复后 |
|---|---:|---:|
| 有重复行的角色 | 15/15（合计 24 行重复） | **0/15** |
| 带身体部位/鞋的角色 | 15/15（合计 66 行） | **0/15** |
| 混进否定句/非物件的角色 | 9/15（合计 20 行） | **0/15** |
| ZONE B 行数 | 恒 6 | 恒 6（六格布局定稿未动） |

### 8.2 三根因对应修法（全部收敛 `studio_direct.py`）
- **A 重复** → 删掉 `fabrics[fi%len]` 取模循环。pad 改为同角色织物「**6 种角度**（woven texture / inner lining / stitching / finished edge / buttons / color-card swatch）× 衣物名词」正交组合，角度序号保证 6 行措辞各不相同——即便角色只有 1 件上衣也不会一字不差。`_fabric_base()` 从整条服装描述里取干净的第一件衣物名（逗号/穿套动词/鞋处截断，保留 `cross-collar` / `straight-leg` / `knee-length` 等合法版型修饰）、剔除鞋、剥掉穿套态。
- **B 护栏丢失** → 不再 `split('.',1)[0]`；真物件行显式补回 `entirely removed from the body, NO skin, hair, face, neck, fingers, arm, leg or torso`，与 ZONE_B 头一致。
- **C 非物件** → 新增物件白名单（`_PROP_WHITELIST`：玉佩/发簪/发冠/工牌/卡包/腕表/眼镜/钢笔/丝绦/发夹等）+ `_prop_core_from_detail()`：白名单未命中（纯发型/袖型/否定句）整条丢弃；命中则向前吞 ≤6 修饰词、向后遇 `_CUT_WORD`（身体部位 + 穿戴动词 + 介词从句 + 虚词）截断，剥掉 `around the neck` / `to the forearm` / `revealing skin` 后只留物件核心。`hair` 作 `hair tie/clip/pin` 等发饰时豁免、作裸身体时拦。
- **织物也不足** → `_BLANK_PANELS` 6 个「空白背景无物体」变体（措辞各异，避免重复填充撞车），与 `NO body parts` 一致、不脑补新物件。
- **兜底**：末尾再做一次去重总保障（真撞车改空白变体）；`t10`（gold crown 保留 / leather bracer 的 arm 不泄漏）、`t11`（不加古装 era 锁）行为不变。

### 8.3 边界与生效
- **composite 零扰动**：共享 `studio_tenview_spec.py`（`derive_spec`）本次逐字未改，回归锁用 `git show HEAD` 断言一致；默认 composite 分格模式的微距链不受影响。
- **六格定稿不动**：`ABSOLUTE_LAYOUT` 的 `six object-detail squares` 与 `ZONE_B_HEAD` 的 `Exactly 6` 一字未改（回归锁静态断言）。
- **生效**：`studio_direct.py` 是子进程现读，下次新跑 direct 十视图即生效；**本轮未烧真实出图请求**，首次真用建议出图冒烟确认微距区视觉质量（当前仅有 prompt 层量化 + 语句核对）。
- **回归**：`_zone_b_test/verify.py` 116/0、`_direct_mode_test/verify.py` 959/0、全量 node 0 失败；python 全量仅 2 个既有报错（`_gateway_contract_test` / `_kf_concurrency_test`，依赖仓库外脚本与测试自建文件，与本次无关）。
