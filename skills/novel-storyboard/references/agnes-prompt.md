# Agnes 视频提示词 · 写法规范（程序拼装版）

Agnes 是本项目视频生成实际在用的**第三条协议线**（`board.json` 每段带 `agnesPrompt`，报告提示词面板第三个页签，`frames/<段号>/agnes-prompt.json` 直接下单给视频模型）。**但分镜师不写它**——跟 Seedance 一样，它是程序从分镜字段现拼的；本文只讲它的拼装链路和独有形态，内容规则一律以 `shot-writing.md` 为准。

## 三条协议线对照（先看清分工）

| 协议 | 谁产出 | 落在哪 | 规范文档 |
| --- | --- | --- | --- |
| MiniMax H3 | **分镜师手写** `h3Prompt` | JSON 的 `segment.h3Prompt` | `h3-prompt.md` |
| Seedance | **程序从字段拼** | `render` 面板 / `export --protocol seedance` | `seedance-prompt.md` |
| Agnes | **程序从分镜段拼** | `segment.agnesPrompt`（webapp ⑦ 内联生成）/ `frames/*/agnes-prompt.json` | 本文 |

H3 与 Seedance 的完整写法见 `h3-prompt.md` / `seedance-prompt.md`。三者共享的**正文内容规则**（一切一个运镜、动作做得完、台词逐字、声音分层、**每切运动句必须独有防模板化**、不写画风）住在协议无关的 `shot-writing.md`，这里不重复。

## 拼装链路

```
分镜段（segment + cuts）
  → build_seedance_markdown(seg, scene)   # 先按 Seedance 结构拼
  → parse_seedance(md)                    # 再解析
  → to_agnes_prompt(parsed)               # 转成 Agnes 自然语言
  = segment.agnesPrompt
```

实现在 `scripts/convert-to-agnes.py::agnes_prompt_from_segment`，由 `webapp/board.py::_enrich_agnes_prompts` 在 ⑦ 切镜落盘时内联写入 board.json；`frames/<段号>/agnes-prompt.json` 优先复用这份内联结果（`{prompt, refs}` 结构），免去再单独跑转换脚本。

**结论：Agnes 的内容源头就是各切的 `shot`、构图量化字段、`blocking`、`soundscape`、`music` 和剧本台词——和 Seedance 完全同源。** 你只写分镜字段，不写 Agnes 提示词本身。

## 形态：整段一段自然语言，不逐镜换行

跟 H3（每 `[Shot k]` 独立一行）和 Seedance（逐镜量化字段表）不同，Agnes 拼出来是**整段一段中文自然语言**，官方公式的各项内联在一起：

```
真人电影感，古装仙侠，写实画质，电影级调色，16:9 横画幅，
<主体身份与位置状态：谁站在哪、面朝哪；其余座位空着，没有其他人>。
环境音效：<soundscape>
背景音乐：<music 或 无>
【景别】；<运镜>；<画面正文：主体动作与状态；焦距/机位/构图等量化字段>。
```

- 画风层（「真人电影感，古装仙侠，写实画质，电影级调色」）由调用方在提交时附加，不写进 `shot`
- 台词留在画面正文里；声音分三层（台词在正文、环境声进 `环境音效：`、配乐进 `背景音乐：`）——三层的分法见 `shot-writing.md`
- 画外音（说话人不在该镜画面角色里，含电话那头的角色 id）由拼装脚本在台词前自动加「以画外音说，画面人物唇形完全闭合、嘴部不动」——与 H3 / Seedance 同口径，不写时画面人物会替画外音张嘴，造成口型与配音错位。这是程序拼的，别手改 `agnesPrompt`
- 量化字段（焦距/机位/构图/视线落点/焦点/稳定性）内联进画面正文，不单列——字段本身怎么填见 `schema.md`
- **表演前置层**：切上写了 `acting`（可见微表演）与 `emotion`（情绪因果）时，拼装脚本在**运镜之后、画面正文之前**固定插入 `表演：…；情绪：…；`，无论首帧段还是运动段都在这一个槽位（首帧段里它是「第 0 秒的定格表演」，运动段里是「表演怎么走」）。没有这两个字段时槽位整体省略，旧分镜文本逐字不变

## C6 防模板化对 Agnes 同样成立

Agnes 提示词由 `shot` 拼出，所以 **C6 的源头规则（`shot-writing.md`「每切运动句必须独有」）已经覆盖它**：各切 `shot` 若复用同一句通用运动模板，拼出来的 Agnes 正文也会是同一句，视频模型照样生成几个几乎一样的画面。

- 验收兜底：`references/carry-checklist.md` 的 C6 条（H3 镜头行 / Seedance 画面行 / **Agnes 由 `shot` 拼出的画面正文**三处同理）。
- 修复端：改各切的 `shot` 正文（不是改 `agnesPrompt` 本身——那是程序拼的，改了下次 ⑦ 重跑会被覆盖）。改完重跑 22 道门 + 重生成 Agnes 提示词。

## 四条提示词铁律（2026-12-19，借 awesome-seedance / printfilm）

这四条都是**程序拼装时自动生效**的，分镜师不用手写，但必须知道它们的存在，否则会误判「为什么提示词里多了这一段」。

| # | 规则 | 落地位置 | 为什么 |
| --- | --- | --- | --- |
| 1 | **参考图必须写「不继承」清单** | `webapp/board_video.py` 的 `_REF_IMAGE_HINT*` 三个常量 | 只写「继承什么」时，模型会把参考图的背景、姿势、光线一起搬进视频，人物换装/场景错位多半来自这里。第 1 张（关键帧）继承构图与起始姿态，其后的图只继承长相/发型/服装/道具/陈设 |
| 2 | **负向清单单独成块、固定放最后** | `scripts/convert-to-agnes.py::NEGATIVE_BLOCK` | 负向词混在正文中间只对那一句生效；单独成块且位于末尾才对本条提示词整体生效。整段/首帧/运动三段都由程序追加，各出现一次 |
| 3 | **时间轴首尾相接、合计占满本段时长** | `MOTION_TAIL` | 声明 8 秒却只描述到第 6 秒，模型会把最后一段动作拉长填满，导致节奏变形。运动说明里已写明「首尾相接、依次占满、不重叠、不留空」 |
| 4 | **禁用「编辑/延长/替换上一段」措辞** | `convert-to-agnes.py::FORBIDDEN_EDIT_WORDS` + `webapp/board.py` 告警 | 这类意图会被异步接口判成 video edit/extend 任务，随后 duration / ratio 报错，钱花了拿不到片。程序**只检测不改写**——源头在 `shot`，自动改写会丢掉分镜师本意 |

第 4 条命中时，⑦ 的 stderr 会出现：

```
[agnes] 段 E01-03 提示词含禁用措辞「延长视频」，可能被上游判成视频编辑/延长任务
```

看到这条就去改对应切的 `shot` 正文，不要改 `agnesPrompt`（它是程序拼的，下次 ⑦ 重跑会被覆盖）。

## validate 的范围

22 道门**不检查 `agnesPrompt`**：它不在 JSON 契约里被当作分镜师字段，validate 也不逐字对账它。门只管 H3 的对齐指令/切点时刻/台词 `<d>`，以及 Seedance 镜头正文合规。Agnes 的正确性由「`shot` 写对 + 拼装脚本正确」两点保证——这也是为什么 C6 源头规则放在共同层、而不是给 Agnes 单开一门。

## 双段提示词：首帧 / 运动（2026-12-17）

⑨ 分镜视频除了整段 `agnesPrompt`，还会多写两个字段（同一条拼装链，`to_agnes_prompts`）：

| 字段 | 内容 | 什么时候发 |
| --- | --- | --- |
| `agnesFirstFramePrompt` | 只描述第 0 秒：画风 + 走位 + 首镜景别/机位/焦距/构图/光影/首镜画面 + 定格说明（无运动模糊、无字幕） | 该段**没有**关键帧参考图时，和运动段一起发（= 整段提示词） |
| `agnesMotionPrompt` | 只描述怎么动：画风 + 走位 + 逐镜运镜/画面/台词 + 环境音效 + 配乐 + 运动说明 | 该段**有**关键帧作第 1 张参考图时，只发这一段（构图已由图锁住，避免文本复读首帧） |

- 三个字段都落进 `frames/<段>/agnes-prompt.json`（`prompt` / `first_frame_prompt` / `motion_prompt`），「文件 = 实发」照旧成立。
- 整段 `agnesPrompt` 逐字不变，老 CLI、老报告、旧 run 全部兼容。
- 拼装逻辑只有 `scripts/convert-to-agnes.py` 一份；改提示词改各切 `shot`，别手改这三个字段。

## 参考图预算与模型能力（`scripts/video_caps.py`）

agnes 的 `/v1/videos` 单次最多收 **5 张** `images`（第 6 张整请求 400），且 `mode=reference` 的 `images` 与 `mode=keyframe` 的 `first_frame`/`last_frame` **不能同请求**。这类事实现在只在 `scripts/video_caps.py` 的能力表里写一遍：

| 引擎族 | 多图参考 | 上限 | 首帧与参考图 | 双段提示词 |
| --- | --- | --- | --- | --- |
| agnes | 支持（`images`） | 5 | 互斥 | 支持 |
| minimax_h3 | 支持（`ref_field` → `<Picture k>`） | 5 | 可同请求 | 支持 |
| seedance / ark | 只吃首帧单图 | 1 | 仅首帧 | 不发 |
| media-gateway（8799） | 看 profile 的 `ref_images_field` | profile 或 5 | 未知 | 支持 |

- ⑨ 读表决定「要不要走 reference 模式」「上限几张」「`profile` 覆盖值」，配置 `video_ref_max` 只能往下调、不能越过表；⑨ 会先出一行「⑨参考图预算」写明本族上限与互斥约束，再开始提交。
- 组图优先级不变：人物定妆 + 场景先占预算，关键帧只在**还有空位**时插到第 1 张；`provider_gen._cap_video_refs` 仍保留一道兜底（超限丢队首关键帧，不砍人物与场景）。
- 换模型/接新网关时改这张表，不要在各处另写数字——`provider_gen.MAX_AGNES_VIDEO_IMAGES` 也是引用表里的值。

