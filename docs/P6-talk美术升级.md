# P6 talk 美术升级：HTML/Canvas 场景通道接入 T4/T5

> 目标：把 talk 的画面从「Pillow 一镜一张静帧」升级成「会呼吸的 HTML 场景」，
> 并且**不破坏**原有通道——两条路同一份 `shot_plan.json`，随时可切。
>
> 日期：2026-12-20　新增：`scripts/talk_render_html.py`、`tests/test_talk_render_html.py`
> 改动：`webapp/lanes/talk.py`（T4 分流 / T5 双输入）、`webapp/server.py`（白名单）、
> `webapp/lanes/registry.py`（默认值）、`webapp/static/lanes.{html,js}`（表单项）

## 1. 结论

| | PIL 静帧（原） | HTML 场景（新） |
|---|---|---|
| 画面 | 一镜一张，全片静态 | 每镜有入场动效，数据卡会数数，地点卡雷达扫描，时间轴会生长 |
| 竖屏 | 按宽度比例给字号，1080 宽下字偏小 | 独立一套比例（字号 ×1.55、主体下移到 0.36H） |
| 数据卡 | 巨号数字 + 一条装饰线 | 巨号数字（衬线）+ **百分比量表**（刻度 + 生长填充）+ 副行 |
| 镜间 | 硬切 | 硬切 + 0.22s 淡入 |
| 速度 | 8 张图，秒级 | 1113 帧 30fps，**横屏 ~92ms/帧（102s）、竖屏 ~95ms/帧（106s）** |
| 依赖 | Pillow | 系统 Chrome + 隔壁 VoiceStudio 里的 playwright 1.64.1（无需下载内核） |
| 成片 | 37.1s / 0.9MB | 37.1s / **1.4MB**，字幕覆盖率 100%、音画偏差 0.00s、−14.43 LUFS |

两条通道的成片质检口径完全一致（都走 T5 的 `build_ass` 字幕 + T6 的像素级自检），
所以「换美术」不影响交付判定。

## 2. 架构：一个开关，两条输入

```
T3 shot_plan.json ──┬── talk_render=pil  → frames/s0001.png… + frames.json(mode 缺省= pil)
                    │                       T5: concat demuxer（每帧带 duration）
                    └── talk_render=html → frames/html/00000.jpg… + frames.json(mode=html)
                                            T5: -framerate 30 -i frames/html/%05d.jpg
```

- **T4**（`webapp/lanes/talk.py::_t4_boards`）：按 `talk_render` 分流；
  续跑时不仅比 mtime，还比对 `frames.json` 里记录的 `mode`——**换通道必须重渲**，
  否则会把 PIL 的 8 张图当 html 序列用（这正是"改了参数没变化"那类黑盒坑）。
- **T5**（`_t5_assemble`）：`meta["mode"] == "html"` 时改走 image sequence 输入，
  并在缺帧时直接 fail 而不是静默出片。其余（真音轨、两遍 loudnorm、ASS 字幕、h264 参数）**一行未改**。
- **脚本侧**：`scripts/talk_render_html.py` 只负责「plan + voice + 样式 → 自包含 HTML → 调
  `scripts/scene_render_pw.js` 逐帧截图 → 写 frames.json」，渲染时序完全交给 playwright 通道。
- **表单**：`/lanes` 口播表单新增「图板渲染」下拉（静态图板 / 场景动画），选择会存 localStorage。

接口：
```jsonc
POST /api/run {"lane":"talk", "novel_text":"…", "talk_render":"html", "talk_shot":"jpg", …}
// 命令行单跑（调试用）
python scripts/talk_render_html.py --plan run/shot_plan.json --voice run/voice.json \
       --out run/frames --style-file webapp/lanes/styles_talk.json \
       --style mystery-dossier --ar 9:16 --fps 30 --shot jpg
```

## 3. 九类图板各自的动效

| board | 动效 | 备注 |
|---|---|---|
| hook-title / claim-board | 文字上浮 34px + 淡入，琥珀下划线自左生长 | 主体在视觉中心偏上 |
| chapter-card | 整体 0.965→1 缩放 + 居中对齐 | 章标题用衬线 |
| quote-card | 左侧强调条自上而下生长、正文淡入右移 18px、装饰引号浮现 | 引号只有 0.22 透明度，不抢字 |
| data-card | 数字 0→目标值数数（阿拉伯数字才数，中文数字直接淡入）+ 百分比量表生长 + 副行延迟出现在 **0.22s 之后** | 量表带 25/50/75 三道刻度 |
| compare-panel | 左面板从左滑入（填充）、右面板从右滑入（描边）+ 中间 VS | 见下条 |
| timeline-rail | 导轨自左延伸，6 个节点依次弹出 | 竖屏节点半径放大到 min(W,H)×0.013 |
| place-map | 三圈同心雷达 + 扇形扫描线持续旋转 + 中心点 | 扫描角随 t 连续变化 |
| person-card | 头像轮廓（肩+头剪影）+ 外环 | 只做剪影，不做脸 |

## 4. 竖屏不是横屏裁一刀

竖屏单独三个参数（`D.portrait`）：

- **字号 ×1.55**：横屏按 `W*0.062` 给 119px，竖屏同样的比例只有 67px，字在 1080 宽里没有存在感；
- **主体下移到 0.36H**（数据卡 0.30H）：1920 高的画面里 0.32H 偏高，视觉重心空；
- **雷达/头像放大到 min(W,H)*0.15**，并上移到 0.62–0.64H，避开底部 200px 字幕安全带。

## 5. 踩到的三个坑（都已修）

1. **数字溢出到画面外**：`fitText` 允许折行，"百分之四十七"被折成两行判为「放得下」，
   但画的时候是 `fillText` 单行 → 竖屏 167px 直接冲到右边框外。
   修法：新增 `fitSingleLine()`，数字强制单行再定字号。
2. **量表被副行压住**：量表 y 用 `y + size*1.16`，副行用 `by + bh*3.4`（bh=3px，实际只隔 10px），
   副行 50px 高的字直接盖在量表上。修法：间距改成像素口径（`max(30, W*0.042)`），量表加粗到 `max(5, W*0.005)`。
3. **交叉溶解咬字**：最初做 0.28s 前后镜双向溶解，两张大字在不同位置同时可见 →
   糊成一坨（实测帧 `00150.jpg` 能明显看到"二〇一六年冬天"叠着"听见背景里有…"）。
   修法：**只让新镜淡入**，不做上一镜的淡出；字幕仍在走，读起来是干净的硬切 + 淡入。

## 7. 第二版：九板一览 + 竖屏专用版式

新增 `scripts/scene_gallery.py`：一镜一类板、镜长固定 4s，渲完拼成 3×3 联系表。
**它不是玩具——用真稿子做回归一定会漏掉 timeline-rail**，因为 `classify_prop()` 的规则表里
根本没有时间轴规则（chapter / number / compare / quote / place / person 之后就是默认 claim），
所以这一类板只能手工指定 board 才有样本。

```bash
python scripts/scene_gallery.py --ar 9:16           # → output/_tests/gallery/gallery-9x16.png
python scripts/scene_gallery.py --ar 16:9 --frames  # 保留逐帧
```

看了联系表之后改的第二版：

| 板 | 问题（第一版） | 改法 |
|---|---|---|
| compare-panel | 竖屏左右并排各只剩 400px 宽，句子被挤成两三个词的碎行；右板只有一个 VS | **竖屏改上下叠**：A 压暗在填充板、B 落在描边板、中间 VS；并把「不是 A 而是 B」真拆开（`_compare_split`），A 用 dim、B 用 fg——对照板的价值就是"A 被否定、B 才是落点"，两侧都写同一句话等于没对照 |
| timeline-rail | 节点按 `W*0.0047` 算，竖屏只有 5px，整条导轨等于看不见 | 竖屏节点半径 `min(W,H)*0.013`（约 14px）、线宽 `W*0.004`、导轨下移到 0.58H |
| place-map | 雷达半径 0.15×短边=162px，在 1080×1920 里偏小、偏角落 | 竖屏 0.20×短边、中心上移到 0.62H、右移贴边距 |
| person-card | 同样偏小；剪影按 0.30R/0.52R 画，肩膀下沿到 cy+1.14R，**越出外环** | 竖屏 0.16×短边；剪影缩到 0.22R/0.42R，下沿 ≈ cy+0.88R，完整落在内环里 |
| 对照板（横屏） | 右板只有 VS，一半画面在浪费 | 横屏也改成 A（dim，填充）/ B（fg，描边），VS 只在拆不出 A/B 时当占位 |
| compare-panel 文字 | `panelBoxWords` 从面板顶边内边距起画，竖屏 400px 高的板里文字贴顶、下面空一大截 | 改成块居中：`y = box.y + max(pad, (box.h − 行数×字号×1.4)/2)` |
| data-card 量表 | 4px 高的轨 + 2px 刻度在 1080p 里像一根发丝，看不清"47% 不到一半" | 轨加粗到 `max(5, W*0.005)`、刻度 `max(2, W*0.002)`、alpha 0.55→0.8 |

抽不出 A/B 的句子（例如"相比同一个人，反而更像陌生人"）**不硬凑**：退回"论点板 + VS 空框"。

## 8. 补上 timeline 分类（九类板真正闭环）

`timeline` 之前是**死代码**：`BOARD_OF_PROP` 有映射、`PROP_LABEL` 有中文、渲染端有 `timeline-rail`、
`_default_effects` 有 `rail-draw`，唯独 `classify_prop()` 的规则表里没有它 —— 所以真实稿子永远选不到这一类板。
（这也是要做 `scene_gallery.py` 的根本原因：它不留神就漏掉一整类版式的回归。）

新规则插在 `chapter` 之后、`number` 之前，只收**带跨度或推进**的句子，三种句式：

| 句式 | 例 |
|---|---|
| 两个时段锚 + 到/直到/熬到/守到/拖到 | 晚上九点到凌晨四点，他一直守着那台机器 |
| 从 X 到 Y，且 X 侧含 年/月/号/日/点/时段 | 从二〇一六年到二〇一九年，他没换过声卡 |
| 先是/起初/起先/一开始 … 后来/再后来/接着/然后/最后才 | 先是自己加班，后来整组人轮班 |

刻意**不收**的东西（都是容易误伤的活口子）：

- **单点时刻**："凌晨四点。" 只是一个时间，画成 6 个节点的导轨等于凭空造跨度 → 仍归 `claim`。
- **空间路径**："从门口到楼下，他只用了半分钟。" 没有时间锚，`从…到` 不肯吃 → 仍归 `number`（"半分钟"）。
- **问句里的"到"**："他问：那天几点到的。" 锚点表里没有"那天"，`person` 不受影响。

生效证据（`plan_shots` 实跑，不进 Chrome 就能验）：

```
s0001 hook     -> hook-title    ['fade-in', 'cut']
s0002 timeline -> timeline-rail ['rail-draw']
s0003 claim    -> claim-board   ['cut']
```

同时核对了 demo 稿 9 句的分类**零变化**（hook/claim/place/person/number/claim/quote/claim/claim），
所以第二版成片不需要为这条规则重出。

线上服务也要核一遍（`talk_core` 改完必须重启 8799 才生效）：用一段含时间轴句式的四句稿走真实 T1–T6，
`GET /api/job/<id>/talk` 的 shots 为 `hook->hook-title / timeline->timeline-rail / claim->claim-board`，
`shot_plan.json` 里该镜带 `effects:["rail-draw"]`，**pil 与 html 两个通道都画得出时间轴板**（验证任务
`run-1797768894-4baca3e3`，15.3s，16:9）。

## 9. 验收

| 项 | 结果 |
|---|---|
| 端到端（9:16 / html，第二版） | `run-1797767833-4f71920d`：T1–T6 全 ok，1.53MB / 37.1s |
| 质检 | 字幕覆盖 100%（148 采样点）、音画偏差 0.00s、静音 27.5%（最长 1.217s）、−14.43 LUFS / TP −1.19 |
| 九板联系表 | `output/_tests/gallery/gallery-{9x16,16x9}.png`（3×3，每镜取 60% 处一帧） |
| 纯函数单测 | `tests/test_talk_render_html.py` **43 项** ALL PASS；`tests/test_talk_plan.py` **52 项** ALL PASS（含 timeline 5 例） |
| 回归 | `tests/smoke_talk_lane.py` ALL PASS（20 项，走默认 pil 通道）；`tests/run_all.py --only webapp,finalize` 53 项 0 失败 |
| 对照图 | `output/_tests/board-compare.png`（PIL 左 / HTML 右，四类板） |
| 成片 | `output/run-1797767833-4f71920d/final/E01.mp4`（9:16），`output/_tests/talk-html-full/`（16:9 帧序列） |

## 10. 阶段四：场景模板化（`scenes/`）

第三版之前，所有板的画法都挤在 `talk_render_html.py` 的一个 370 行字符串 `_PAGE` 里：
改一个板的描边要在一大段 JS 里找，想加一类板等于在这段字符串里再塞一个函数，还和 Python 的
`%` 格式化、f-string 打架。现在按「内核 / 板 / 启动」三层拆成真实文件：

```
scenes/
  core.js          画布尺寸、PAD/K/VY/XFADE 常量、clamp/easeOut/rgba/font/wrapText/fitText/
                   fitSingleLine/linesOut、bg()、SCENE 注册表（register/has/fn）、textBlock()、
                   panelBoxWords()、chrome()、shotIndexAt()、drawShot()、drawAt()
  boards/*.js      12 个板，每个文件一句 SCENE.register('id', fn)
  boot.js          window.drawAt = drawAt; drawAt(0); window.__ready = true;
  manifest.json    {version, note, core, boards:[{id,prop,label,file}]}，数组顺序即加载顺序
```

Python 侧对应三件事：

| 函数 | 作用 |
|---|---|
| `scene_manifest()` | 读 `manifest.json`，缺文件直接抛（不会静默少一块板） |
| `scene_files()` | 按 **内核 → manifest 各板 → boot** 拼加载顺序，boot 永远最后 |
| `_scene_js(stamp)` | `@lru_cache` 按各文件 mtime 生成指纹缓存，改板文件即自动失效 |

`build_html()` 只替换四个占位符：`__SCENE_JS__` / `__DATA__` / `__FONT_HEAD__` / `__FONT_SANS__`。

**踩坑（一次白屏）**：首帧渲染和 `window.drawAt` 原来写在 `core.js` 末尾。那个时刻各板还没
`register`，`drawAt(0)` 抛 `SCENE.fn(...) is not a function`；更糟的是一次异常让后面所有
`register` 全部不执行，整页纯黑。抽 `boot.js` 固定最后加载后彻底解决——所以「加载顺序」这件事
在这个项目里是有强约束的，`tests/test_talk_render_html.py` 专门断言了 boot 必须排在最后。

## 11. 阶段五：三类新板（9 → 12）

命题、板、提取器三件套一起加，缺一样就会「分类出来了但画不出」：

| 命题 | 板 | 触发规则（`classify_prop`） | 触发样例 |
|---|---|---|---|
| `flow` | `flow-steps` | `第X步`/`步骤一`/`流程是`/`顺序是`；或`先…再/然后/接着`；或`再/然后…最后` | 先倒带，再定位到第四分十二秒，然后放大波形。 |
| `route` | `route-map` | `从…空间锚(门口/楼/走廊/街/站/码头/房间/棚/小区/车厢/车库/巷)…到`；或`经过/路过/穿过…再到` | 从门口到走廊尽头，再到楼下的车库。 |
| `metrics` | `stat-grid` | **后置升级**：已命中 `number` 且数字 token ≥ 2 个 | 他花了三年，试了两百多次，最后才定下这台机器。 |

`metrics` 为什么用「升级」而不是独立规则：普通叙述里「三年」「两次」满地都是，直接判指标板会让
一半镜头变成数字卡。只有一句话里**至少两个**数字（`_NUM_TOKENS`，支持「两百多次」的 多/余/来）
才是真的"指标对比"。`talk_core._NUM_TOKENS` 与 `talk_render_html._NUM_TOKEN` 口径必须一致，
测试里两边都锁了。

三类新板的 `text` **不走 `headline()`**：headline 取最短分句，「先倒带，再定位到第四分十二秒，
然后放大波形」会被压成「然后放大波形」——流程只剩最后一步就没意义了。所以三类板取整句（去句末
标点、超 26 字截断加 …）。

竖屏版式的两处返工：

1. `flow-steps` 竖屏标题折两行会压住第一张卡 → 卡片区从 `headBottom + H*0.03` 起算，
   `rowH` 按 `bottom = 0.84H` 均分；
2. `route-map` 在 9:16 里三条线挤成一团 → 首点左上、中点右侧、末点左下，节点半径
   `min(W,H)*0.012`，标签按点的象限外推。

## 12. 这一轮修掉的三个真 bug

三个都不是"版式不好看"，而是**会静默产出坏片**的问题，值得单独记。

### 12.1 枚举型旋钮的值没人校验（`talk_engine="edge"`）

`_PIPELINE_CFG_KEYS` 只过滤**键**，不过滤**值**。外部调用把引擎写成 `edge`（真名
`edge-tts`）时白名单照收，一路传到 `voice_track.py` 的 argparse 才炸，于是 T2 fail →
T3 缺 `voice.json` → T4 缺 `shot_plan.json` → T5 缺 `frames.json`，**报错点离病因隔了四步**。

修法：`server._LANE_ENUM_CFG` + `_normalize_lane_enum()`，`_sanitize_cfg`（持久化）与
`_h_post_run` / `_h_post_prepare`（入站）三处共用同一份：先规范化别名（`edge`→`edge-tts`、
`Chrome`/`playwright`→`html`、`JPEG`→`jpg`），规范化后仍不合法就**丢键走 lane 默认值**，
不让脏值流进子进程。

### 12.2 edge-tts 偶发 `NoAudioReceived`，一次失败就丢整句

公共 WebSocket 会偶发返回 "No audio was received"（同一句话隔几秒再合成又正常，稳定复现不了）。
旧代码 `asyncio.run(save())` 一次失败就放弃，那句既不发声、也不参与拼接——**音轨被截短**。

修法两层：

1. `_synth_edge(tries=3)`：每次重建 `Communicate`（新连接）、失败退避 1.2s/2.4s 再试，
   成功且时长 > 0.05s 才返回；
2. 仍失败则用 ffmpeg 生成**等长静音**占位并计入拼接，时间轴长度不变；`voice.json` 里标
   `silent`，T2 步骤状态降为 `warn` 并写明「第 N 句未合成出声，已补静音占位」。

### 12.3 音轨变短会把镜头表"压塌"成 0 秒镜

12.2 的后果在 T3 放大：`plan_shots` 用 `voice.total_sec` 当末镜 `out`，一旦音轨短于句级时间轴，
末镜就出现 `in=12.279 > out=7.884`，`dur` 被 `max(0.0, …)` 夹成 0——**最后一句从片子里消失**，
还会多出一个 0 秒镜拖垮质检。

修法：

- `total` 取 `max(voice.total_sec, sents[-1].end)`：内容优先，宁可尾部留白也不许句子消失；
- 新增「退化镜收口」：`dur < 0.6s` 的镜头并进前一镜并重铺 `in/out`，**不产出碎镜**；
- `validate_plan` 保持严格（音轨真短了它照样报「总时长偏差」），这一步负责发现问题，
  12.2 负责修掉根因，两层各司其职。

回归用例写死在 `tests/test_talk_plan.py`（用事故现场的真实时间轴：0/4.13、4.31/7.55、
7.73/12.19、12.28/15.11 + `total_sec=7.884`）和 `tests/test_voice_track_fallback.py`
（打桩让第 2 句抛 `NoAudioReceived`，断言三句都在拼接里、音轨长度与时间轴一致）。

### 12.4 标题"末行孤儿"：`fitHead` + 宽度均分

`wrapText` 只按宽度**贪心**折行，「从门口到走廊尽头，再到楼下的车库」在 9:16 被断成
「…楼下的车 / 库」——末行只有一个字，看着像排版事故。`fitText` 也管不了：它的判据是
"行数 × 行高放得下"，两行永远合法。

新增 `core.js::fitHead(text, maxW, maxLines, start, min, serif, lh)`：

- 从 `start` 逐 4px 缩，直到「行数 ≤ maxLines」**且**「末行宽度 ≥ 最宽行 35%」；
- 缩到下限仍不达标，就用 `balancedLines()` 按**宽度均分**手动切两行（等宽），
  而不是继续放任贪心折行。

`route-map` / `flow-steps` / `stat-grid` 三块板改用它。顺带修了 `stat-grid` 的一个视觉问题：
单行（2 个数）按 `0.36H` 铺满会变成两块 700px 高、只写一行字的空框 → 一行时收到 `0.26H`，
数字在框内垂直居中，下面加一条同色短横线做"落地"锚点。

### 12.5 `talk_render` 默认改 `auto`（并修掉写死的 Chrome 路径）

之前的默认是 `pil`：所有人开箱只看到静态图板，三类新板还退化成大字板；改成默认 `html`
又会在没 Chrome / 没 playwright 的机器上直接失败。现在默认 `auto`：

1. `_html_probe_ok()` 跑一次 `node scene_render_pw.js --probe`——真起一次 Chrome 再关，
   而不是"看文件在不在"（playwright 可能装在别的项目里，Chrome 也可能只装了 Edge）；
2. 探针通过 → 走 html；不通过 → 回落 pil，并在任务 warnings 里写明原因（§12.6 之后
   pil 的 12 类板都齐全，只是没有镜头内的生长/数数动画）；
3. `--probe` 分支必须在解析 `--html/--out` 之前（probe 时它们本来就不传，否则
   `path.resolve(undefined)` 直接抛）。

同时把两处写死的 `<本机路径>\...\chrome.exe` 换成 `scene_render.find_chrome()`：
`SHUOHAO_CHROME` / `CHROME_PATH` → 常见安装位置（Win 的 Program Files / LOCALAPPDATA、
macOS 的 /Applications、Linux 的 /usr/bin）→ PATH。换机器不再需要改代码。

### 12.6 Pillow 通道补齐三类新板（`pil` 不再退化）

上一版 pil 通道对 `flow-steps` / `route-map` / `stat-grid` 走 `else`，退化成与 hook /
claim 共用的大字版式——板上写着"流程"却只是把整句放大，等于白给。这轮补真版式：

1. **元素拆解收进 `talk_core`**：`flow_steps` / `route_places` / `num_tokens` +
   `NUM_TOKEN_PATTERN`。原来 `talk_render_html` 里有一份、`talk_core._NUM_TOKENS` 又有一份，
   两份正则靠人工对齐；现在 HTML 侧只留别名（`_flow_steps = talk_core.flow_steps`），
   两个通道同一份口径，单测直接断言 `is` 同一对象。
2. **`flow-steps`**：竖排编号卡，圆环序号 + 步骤文字，末卡金描边收口；卡片高度封顶
   `0.19H` 后整块垂直居中（不封顶时 3 步卡各撑到 440px，像三个空抽屉）。
3. **`route-map`**：各点之字形排布，连线走**直角**（先横后竖）像地图路径，末段金色高亮；
   标签统一放点的右上方——正上方会被竖线穿、正右方会被横线穿。
4. **`stat-grid`**：竖屏单列 / 横屏两列，卡高 `0.26H`（≤2 行）或 `0.18H`，数字居中 + 金色短横线。
5. **标题不再压 kicker**：`_draw_title()` 起点改成 `max(H*0.105, pad + W*0.032 + H*0.02)`。
   横屏 `H*0.105` 只有 113px，会直接盖住 `ROUTE` 标签（实测）。
6. **标题末行孤儿在 pil 侧也要治**：`_rebalance()` 与 HTML 的 `balancedLines` 同判据
   （末行 ≥ 最宽行 35%），但**优先在标点后断**，避免把"第四分十二秒"劈成两半；
   均衡会改变两行宽度分配，所以回到字号循环里复验，放不下就降一号字。
   横屏额外优先单行（宽度富余时宁可小一号字，也不要"前长后短"的两行）。
7. **拆不出元素就退回大字版式**：`_draw_structured()` 返回 `False`（<2 步 / <2 处地点 /
   无数字）由调用方兜底——画一张空卡片比退化成大字板更糟。
8. `frames.json` 增 `mode: "pil"`，与 html 通道对齐；T4 的续跑比对不再依赖"缺键＝pil"的隐式约定。

### 12.7 Pillow 通道剩下七块板也补专属版式（12 类板两条通道全齐）

§12.6 只补了三个"结构化"板，其余七类（hook / claim / quote / compare / timeline / place /
person）在 pil 里还是共用一句大字。这轮把它们全部拆开，`render_one()` 的 if/elif 链改成
**逐板分派**，`_draw_big_text()` 只剩未知板兜底：

| 板 | pil 版式 | 与 HTML 侧的关系 |
|---|---|---|
| `hook-title` | 顶部 kicker + 左下大字 + 金色短横线 | 静帧，无生长动画 |
| `claim-board` | 大字整句 + 短横线（本来就只有字） | 同 |
| `quote-card` | 金竖条 + 22% 混色装饰引号 + 居中引文 | 引号用 `_mix` 模拟 alpha |
| `compare-panel` | 竖屏上下叠（A 填充 / VS / B 金描边），横屏左右分栏 | `compare_split()` 已收进 `talk_core`，两通道同源 |
| `timeline-rail` | 文字 + 6 节点导轨（竖屏 `0.58H` / 横屏 `0.56H`） | 无沿线生长，节点与线一次到位 |
| `place-map` | 三圈雷达 + 45° 扫描线 + 中心点 | 无扫描动画 |
| `person-card` | 双环 + 剪影（头 `0.22R` / 肩 `0.42R`） | 无呼吸环 |

配套的四个"PIL 没有的东西"，都得自己造：

1. **alpha**：`ImageDraw` 往 RGB 画布写字/画块没有透明度，装饰引号那种 22% 的白只能先用
   `_rgb()` 取底色调、再用 `_mix()` 在 RGB 上算出混色结果。
2. **字号**：所有字号都按 `W * ratio` 算，竖屏 1080 宽下同一 ratio 比 1920 宽的字明显小一圈
   （`core.js` 里靠 `K = portrait?1.55:1` 解决）。pil 侧补 `_K(W,H)`，hook / quote /
   `_text_top` / `_panel_text` 统一乘这个系数。
3. **格内居中**：`_panel_text()` 按 A/B 格的实际矩形算行高与起始位置（`start_ratio=0.105`），
   不再假设"字号 × 1.4 就是从格顶往下排"。
4. **结构化板的公共入口**：`_draw_structured()` 返回 `False` 表示"这句子拆不出元素"，
   调用方退回大字版式——宁可少一块板，也不要画一张空卡片。

**目检改掉的两处**：pil 竖屏字号整体偏小（`K=1.55` 放大 hook / quote / `_text_top` /
`_panel_text`）；对照板格内文字小到读不清（`start_ratio` 0.075 → 0.105）。

新增 `scripts/scene_gallery_pil.py`：复用 `scene_gallery.BOARDS` 的 12 条定义，每板只渲
**一张 PNG**（不渲 120 帧），再拼 3×4 联系表——9:16 与 16:9 各约 10s，改版式后的目检从
"两分钟一次"降到"十秒一次"。产物 `output/_tests/gallery-pil/gallery-pil-{9x16,16x9}.png`
（1752×4334 / 1932×1746），单板 PNG 落在 `output/_tests/gallery-pil/<tag>/NN-<board>.png`。

**测试从 31 项扩到 83 项**（`tests/test_talk_render_pil_boards.py`）：[6] 12 板全覆盖，
逐板断言"非纯底色"+"有图形结构"。这里踩了一个测试自身的坑：结构判据最初用"画面压成
12×12 灰度格看方差"，540 宽的图板缩到 12×12 后细线（导轨、雷达环、金竖条）全被平均掉，
`quote-card` 直接误报 FAIL。改成**取 0.55H–0.92H 带内"既不是底色 #0d0f13、也不是面板色
#161a21"的像素占比 > 0.2%**，纯文字板（claim / hook / chapter / data / quote）跳过这条，
引文板改为单独断言左侧金竖条存在。

端到端复核（`run-1797776366-742cfe53`，9:16、强制 `pil`、稿件含对照与时间轴两类句式）：
T1–T6 + 交付自检全 ok，`shot_plan` = `hook-title` / `compare-panel` / `timeline-rail`，
`frames.json` mode=`pil` 三帧，成片 306,733 B，两镜版式已目检。

### 12.8 结构化板的"两条底边"：卡片压页脚 / 节点压字幕

12.7 的版式一上真实画幅就露了两个"静默出坏片"级的排版错：内容区底边只按 `top_line`
（`H - pad - 0.05W`）算，而这条线在横竖屏下根本不是一回事——**横屏 `pad = 0.075W` 有 144px，
底边落在 0.78H，比竖屏的 0.93H 高得多**。于是：

- 横屏 `flow-steps` 三张卡直接盖住左下角的 `10 / 12` 页脚（16:9 实测）；
- 竖屏 `stat-grid` 两卡能伸到 0.93H，正好压在字幕带上；
- 竖屏 `route-map` 末点落在 0.86H、标签 0.85H，同样进字幕带。

改成两条线取更靠上的那条：

```python
safe_bot = min(top_line, int(H * (0.84 if H > W else 0.94)))
```

竖屏 0.84H 是"字幕顶边 0.86H 再留 2% 安全余量"，横屏 0.94H 只是兜底（真正生效的是
`top_line`＝页脚线）。

`route-map` 的标签还踩了两次坑，最后定的规矩是**按折线方向选标签方位**：

| 点 | 出线方向 | 标签位置 |
|---|---|---|
| 中间点 | 横线从脚下往右走 | **右下**（右上会顶到标题，横屏实测「门口」压住"从门口到…"） |
| 末点 | 竖线从上方落下来 | **右上**（下方就是页脚 / 字幕带） |

并且"右下方"那档的 y 是文字底边，必须再让开一整行高（`py + dr*1.6 + lf.size*1.05`），
否则横线会从字头穿过去；右边贴边（右侧那列点距版心只有 0.22W）就翻到左边。

竖屏 `route-map` 的末点再额外封到 **0.74H**（HTML 侧写的是 0.72H），比 `safe_bot` 更保守：
动线板的最后一段是金色竖线，落得越低越像"压着字幕走"。

两条通道还剩一处**有意的**不一致：`stat-grid` 竖屏两三个数时，HTML 侧是两列并排（卡高
0.26H），Pillow 侧是单列叠放——竖屏 1080 宽下两列每格只剩 470px，中文四字数字挤不下，
单列读起来更稳。要统一的话得连数字字号一起改，留作待办。

### 12.9 版心留 4%、章节板不吃句号

12 类板全覆盖那次验收片（13 句 / 13 镜 / 45s）一放出来，两个"静态图永远看不出、
成片才难受"的细节冒头：

1. **一行标题会顶到边线**：`_fit_font()` 的收敛条件是"刚好塞进 `W - 2*pad`"，
   于是一行的长标题左右两端的字正好压在版心边线上，看着像出血。新增 `_FIT_W = 0.96`，
   `_draw_title` / `_text_top` / `_draw_hook` / `chapter-card` / `data-card` 的巨号数字
   统一改成按 `(W - 2*pad) * 0.96` 收字。
2. **章节板把句号也画上去了**：`chapter-card` 是唯一拿整句当大字的板（其余板用
   `headline()` 只取核心短语），于是「第一章 背景里那声咳嗽。」的句号跟着进了画面。
   改成先 `_plain()` 去句末标点，起始字号也从 `0.075W` 收到 `0.062W`。

配套的验收片：`run-1797777992-b46a9049`，13 句覆盖 **12 类板各一次**（hook / chapter /
timeline / route / flow / stat / claim / data / compare / quote / place / person，claim 出现两次），
45.0s、1080×1920、1.23MB，T1–T6 全 ok，字幕覆盖 100%、音画偏差 0.0s、−14.5 LUFS。

用来凑齐 12 类板的演示稿（也是"分类器能不能被喂出全部板型"的回归样本）：

```
这卷磁带在证物柜里躺了十九年。            → hook（第 1 句强制）
第一章 背景里那声咳嗽。                  → chapter
晚上九点到凌晨四点，他一直守着那台机器。  → timeline
从门口到走廊尽头，再到楼下的车库。        → route
先把磁带倒回去，再定位到第四分十二秒，然后放大波形。 → flow
他花了三年，试了两百多次。                → stat-grid（≥2 个数才升级）
磁带一共倒回转了六次。                    → claim（"六次"不在数字口径里，别写成 data）
他把这卷带子连续听了三十四个小时。        → data-card（"三十四小时"是单个数字 token）
这不是配音演员的声音，而是另一个人补录的。 → compare
他在笔录里写：“声音像卡着一粒沙子”。      → quote
录音棚藏在城西那间地下室里。              → place
对方一直没抬头，只问了一句：几点开始的。  → person
没有第三个人在场。                        → claim
```

### 12.10 给 pil 每镜加 3% 缓慢推/拉（Ken Burns）＋超采样防条带

`pil` 通道原本是"一镜一张 PNG，concat 铺时长"：版式再准，画面也完全不动，
一放出来就是 PPT 卡点感。`html` 通道靠逐帧重渲解决这个问题，代价是
197ms/帧、一条 45s 片要两分钟。于是给 `pil` 补一层"便宜的动"：图板不动，
**镜头动**。

实现（`webapp/lanes/talk.py`）：

- `_pil_motion()`：每镜把静帧按 `dur` 铺成一条小片，`zoompan` 做 3% 线性推/拉，
  **偶数镜推进、奇数镜拉远**——否则整片会朝一个方向持续漂，观众会觉得画面在"爬"。
- `talk_motion` 旋钮：`kenburns`（默认）/ `still`。`server._LANE_ENUM_CFG` 收口
  （别名 `motion/kb/zoom/pan`→kenburns，`off/none/static/""`→still，非法值丢键走默认），
  registry 默认值、前端「镜头动效」下拉、`lanes.js` 提交与回填四处一起接了。
  只对 `pil` 生效；`html` 通道自己逐帧渲染，不掺和。
- T5 的输入源随之分叉：有片段就 concat 片段，`_pil_motion` 返回 `[]`（任一步失败、
  或配方不匹配被清空）就回落到原来的静帧清单，**绝不让动效把成片搞没**。

三个实测出来的坑：

1. **"13 输入 + 13 输出"的一条大 ffmpeg 反而更慢**：45s 片要 103s，因为 13 路
   zoompan 同时在跑，PNG 解码与缩放争内存带宽。改成逐镜一条命令后 13 镜共
   26.6s（1.5–3.5s/镜）。代价是任务面板多出 13 行 `T5 动效 NN/13` 步骤——
   换来更快、可取消、单镜失败不连坐。
2. **直接放大 3% 会把 1px 网格线插成条带**：图板只有 1080 宽，`zoompan` 往上采样
   时细网格线变成 1–2px 不等宽，暗底上肉眼就是一片横条。第一版验收片
   （`run-1797781530-0afd4046`）抽帧到 3.35s 一眼可见；对照试过 `crf 18 +
   aq-mode=3` 与 `noise=alls=4`，前者没用（条带在中间片段里就有），后者能压住
   但中间片段从 0.8MB 涨到 20MB。最终解法是**先 lanczos 超采样到 2160×3840 再
   zoompan 缩回 1080×1920**：网格与字缘都是"缩下来"的，1.5s→2.3s/镜，整片多约 10s。
3. **只比 mtime 会复用旧片段**：调了 `_PIL_ZOOM`/超采样倍数，图板没变、片段也不变，
   成片就会"改了参数但没变样"。加了 `frames/clips/.build` 配方指纹
   （zoom / super / size / crf / 每镜时长与文件名 → md5），指纹不符就清空重编。

验收片 `run-1797781828-97b3eee2`（12 类板演示稿 13 句 / 13 镜 / 9:16）：45.0s、
**5.40MB**、T1–T6 全 ok，字幕覆盖 100%、音画偏差 0.0s、−14.5 LUFS / TP −1.4；
`final/chk_tail.png`（3.35s，第 1 镜尾＝推到位）与 `final/chk_mid.png` 已目检，
底纹均匀、无条带。首尾帧亮像素占比量化：第 1 镜 3.755%→3.919%（推），
第 2 镜 1.552%→1.487%（拉）。

体积要说清：同一份稿子静态版 1.23MB → 动效版 5.40MB。不是编码变差，而是
"每帧都在变"之后 x264 再没有可复用的静帧，CRF 把省下的码率全花回了细节。
1080×1920、45s、5.4MB ≈ 0.96 Mbps，对竖屏口播是可接受区间；在意体积就把
`talk_motion` 切 `still`。

### 12.11 动效方向按板型定：时间轴/动线/数字推近，地点/人物拉远

§12.10 里推拉是"偶数镜推、奇数镜拉"——纯按镜序，跟画的是什么毫无关系。于是
一镜「录音棚藏在城西那间地下室里」可能是推近，也可能是拉远，全看它排在第几位；
而「对方一直没抬头」这种要"把人放进画面"的镜，被推近就变成了往脸上怼。

改成由板型决定（`_MOTION_DIR`）：

| 板型 | 方向 | 理由 |
|---|---|---|
| `timeline-rail` / `flow-steps` / `route-map` | 推近 | 时间、步骤、动线都在"往前走"，镜头跟着收紧 |
| `data-card` / `stat-grid` | 推近 | 巨号数字推近压场 |
| `place-map` | 拉远 | 先给地点，再退开交代位置关系 |
| `person-card` | 拉远 | 从脸退到全身，观众才看清"这是谁" |
| 其余（`hook` / `chapter` / `claim` / `quote` / `compare`） | 奇偶交替 | 都是"一整块注意力"，推或拉都成立，交替让整片有呼吸 |

配方指纹里带上逐镜方向（`v:3`），所以只改这张表也会触发重编。

验收片 `run-1797782453-ad55b416`（同稿 13 镜 / 9:16）：45.0s、5.42MB、T1–T6 全 ok，
字幕 100%、偏差 0.0s、−14.5 LUFS。逐镜抽首尾帧量化方向，**13 镜全部与预期一致、
0 处不符**：

```
镜 1  hook-title     in   3.33%→3.52%     镜 8  data-card     in   0.80%→0.85%
镜 2  chapter-card   out  1.27%→1.22%     镜 9  compare-panel in   1.89%→1.94%
镜 3  timeline-rail  in   1.05%→1.13%     镜 10 quote-card    out  1.24%→1.19%
镜 4  route-map      in   1.54%→1.66%     镜 11 place-map     out  1.87%→1.76%
镜 5  flow-steps     in   3.52%→3.69%     镜 12 person-card   out  1.61%→1.52%
镜 6  stat-grid      in   2.35%→2.50%     镜 13 claim-board   in   1.01%→1.07%
镜 7  claim-board    in   1.25%→1.32%
```

（`person-card` 抽的是第 12 镜首帧：标题从左边距起、人物双环完整在框内，
3% 起始裁切没有啃到内容。见 `final/dir12-head.png`。）

## 13. 验收（第四版：12 板 × 两条通道）

| 项 | 结果 |
|---|---|
| 12 板一览（9:16） | `output/_tests/gallery/gallery-9x16.png`（1752×4334，3×4，1440 帧 / 128s） |
| 12 板一览（16:9） | `output/_tests/gallery/gallery-16x9.png`（1932×1746，3×4，1440 帧 / 101s） |
| Pillow 三块板 | `output/_tests/pil-boards/{9x16,16x9}-{flow-steps,route-map,stat-grid}.png` 六张已目检 |
| 端到端（9:16 / **auto→html** / 三类新板） | `run-1797773838-d29878a9`：T1–T6 + 交付自检**全 ok**，15.6s / 0.71MB，`frames.json` mode=`html` 468 帧，`s0002→route-map`、`s0003→stat-grid` |
| 端到端（9:16 / **强制 pil**） | `run-1797775369-290c9604`：T1–T6 全 ok，3.42s / 4.64s 两镜真走 `route-map` / `stat-grid` 版式 |
| 音画质检 | 字幕覆盖 100%、偏差 0.016s、4/4 句真合成、−14 LUFS 链 |
| 枚举收口 + 通道探针 | `tests/webapp/selftest_lane_enum.py` **20 项** PASS（别名规范化、非法值丢键、auto 回落、probe） |
| 语音兜底 | `tests/test_voice_track_fallback.py` 14 项 PASS（重试 + 静音占位 + 音轨不被截短） |
| 计划回归 | `tests/test_talk_plan.py` **63 项** PASS（新增塌方/碎镜 7 例） |
| 渲染单测 | `tests/test_talk_render_html.py` **61 项** PASS（+6：`fitHead`/`balancedLines`/三块板不许再 `slice(0,2)`） |
| **Pillow 板单测** | `tests/test_talk_render_pil_boards.py` **83 项** PASS（口径同源 7 + 兜底 4 + 三块板落盘 12 + 标题不压 kicker 6 + 末行不塌 2 + `compare_split` 同源 2 + **12 板×(有内容+有结构) 48** + 引文竖条 2） |
| **pil 12 板一览（静态）** | `output/_tests/gallery-pil/gallery-pil-9x16.png`、`gallery-pil-16x9.png`（每板一张 PNG 拼 3×4，约 10s/张，已目检） |
| **端到端（9:16 / pil / 对照+时间轴）** | `run-1797776366-742cfe53`：T1–T6 全 ok，0.31MB，`frames.json` mode=`pil` 三帧，`s0002→compare-panel`、`s0003→timeline-rail` 已目检 |
| **端到端（9:16 / pil / 路线板）** | `run-1797776898-275c2d8e`：T1–T6 全 ok，0.18MB，`hook-title` + `route-map`；末点 0.74H、标签 0.68H、字幕顶 0.855H（`final/chk_route.png`） |
| **端到端（9:16 / pil / 指标板）** | `run-1797776674-46f1ec82`：T1–T6 全 ok，0.17MB，两卡底边 0.79H，字幕 0.885H（`final/chk_stat.png`） |
| **端到端（9:16 / pil / 12 类板全覆盖 13 镜）** | `run-1797777992-b46a9049`：45.0s / 1.23MB，`frames.json` mode=`pil`，13 镜依次 hook→chapter→timeline→route→flow→stat-grid→claim→data→compare→quote→place→person→claim；字幕 100%、偏差 0.0s、−14.5 LUFS（§12.9） |
| 项目中文名 | 改「木鱼工作室」：`lanes.html` 品牌块 + `<title>`、`lanes.js` 两处 `document.title`、`index.html` 侧栏 logo + `<title>`（英文包名 `shuohao-studio-*` / productName 未动）；页面实测 `🎬 木鱼工作室`、标签页 `木鱼工作室 · 拆片分析` |
| **端到端（9:16 / pil / 每镜缓慢推拉）** | `run-1797781828-97b3eee2`：45.0s / **5.40MB** / 13 镜 / 13 条动效片段，T1–T6 全 ok，字幕 100%、偏差 0.0s、−14.5 LUFS；`final/chk_tail.png`（推到位）与 `chk_mid.png` 目检无条带 |
| **端到端（9:16 / pil / 方向按板型）** | `run-1797782453-ad55b416`：45.0s / 5.42MB，13 镜方向全部符合预期（0 处不符），`final/dir12-head.png` 起始裁切未啃内容（§12.11） |
| **动效回归** | `tests/test_talk_motion.py` **32 项** PASS（出片/时长/画幅、奇偶方向、按板型方向 9 项 + 出片方向量化、指纹复用与失效重编、缺图回落 `[]`） |
| 套件 | `tests/run_all.py --only webapp,finalize` **54 项 0 失败** |

## 14. 待办

- [x] ~~compare-panel / person-card 竖屏专用版式~~（第二版已改：上下叠 + A/B 拆分 + 放大）
- [x] ~~`classify_prop()` 补 timeline 规则~~（见 §8；单点时刻仍归论点，不算跨度）
- [x] ~~场景模板化：把 9 类板扩到 12–16 类~~（`scenes/` 三层 + 12 板，见 §10/§11）
- [x] ~~`route-map` 竖屏标题折「…楼下的车 / 库」~~（§12.4 `fitHead` + 宽度均分）
- [x] ~~`talk_render` 默认值两难（pil 退化 / html 有依赖）~~（§12.5 `auto` + probe + `find_chrome()`）
- [x] ~~Pillow 通道对三类新板退化为大字板~~（§12.6：三块真版式 + 口径同源 + 兜底）
- [x] ~~pil 剩余七块板（hook/claim/quote/compare/timeline/place/person）共用大字版式~~（§12.7：逐板分派 + `_K`/`_mix`/`_panel_text` + `scene_gallery_pil.py` 十秒目检 + 83 项单测）
- [ ] `--shot png` 只在需要"零压缩痕迹"的封面帧上用（约 3 倍耗时）
- [x] ~~pil 一镜一张静帧＝画面完全不动（PPT 卡点感）~~（§12.10：`talk_motion=kenburns` + 超采样 + 配方指纹 + 19 项回归）
- [x] ~~动效方向要不要按板型定~~（§12.11：`_MOTION_DIR` 时间轴/流程/动线/数字推近、地点/人物拉远、其余奇偶；13 镜实抽 0 处不符）
- [ ] 动效**幅度**仍写死 3%（`_PIL_ZOOM`）：想更冲一点会啃到 `_FIT_W` 留的 2% 版心，要加档位得先放宽版心或改按板型定幅度
- [ ] 动效版体积是静态版的 4.4 倍（1.23MB → 5.40MB）；若上量分发，考虑给 `talk_motion` 配一档 `kenburns-lite`（crf 更高 / 幅度 2%）
- [ ] `stat-grid` 竖屏：HTML 两列并排 / Pillow 单列叠放，要不要统一（见 §12.8 末段）
- [ ] 一条 60s 片子约 4–5 分钟渲染，若要跑批量，需要一道「多片并行 + Chrome 实例池」的闸门
      → 已在 P7 落地：`docs/P7-批量并发与Chrome池.md`（talk 2 条并行 + 满额排队 + `chrome_pool=2`；
      html 吞吐 2.08×、pil 1.35×）
      → P7.1 继续：`docs/P7.1-排队FIFO与T2并发.md`（排队按提交顺序、T2 四路并发 36.1s→16.6s、
      中间片段 ultrafast/c18+still；单条 pil 片 102s → 59–61s）



