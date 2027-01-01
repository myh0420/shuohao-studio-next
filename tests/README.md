# tests/ —— 本项目全部测试的集中地

所有**项目级**测试都在这里，按流水线步骤分门别类。技能包自带的自测仍留在各技能内
（见下方「为什么不搬技能自测」），由本目录的统一入口一并调用。

## 一键跑

```bash
python tests/run_all.py                  # 全跑（80 项，约 1.6 分钟）
python tests/run_all.py --only webapp,finalize   # 改过后端/成片代码最常跑的两类（54 项）
python tests/run_all.py --only video     # 只跑一类（可逗号分隔：video,image）
python tests/run_all.py --list           # 只看清单
python tests/run_all.py --skip-skills    # 跳过 skills/ 内自测
python tests/run_all.py -q               # 安静模式（只打失败明细 + 汇总）
python tests/run_all.py --timeout 900    # 单个测试超时秒数（默认 600）
```

退出码：`0` 全通过；`1` 有失败。每个测试都是独立子进程，互不污染。

## 目录

| 目录 | 覆盖 | 对应流水线步骤 |
|---|---|---|
| `pipeline/` | 步骤顺序、前后端顺序一致性 | ①–⑫ 编排 |
| `script/` | 剧本告警、时长闭环、台词切分、未定义变量、坏 JSON 抢救 | ⑤剧本 / ⑦分镜 |
| `stage/` | 站位报告的展示 / 可操作 / 写回链路 | ⑥站位 |
| `image/` | 图片异步兜底、参考图预算、重出缓存、角色描述双路线、关键帧按内容跳过 | ③圣经卡 / ④美术 / ⑧关键帧 |
| `video/` | 视频异步回调、端到端、P1 三开关、协议族、冷却重试、走位连贯、H3 脱敏、只补缺失/单段重出纯函数、首帧未检/失败区分、空 prompt 留痕/交付完整 | ⑨视频 |
| `finalize/` | 成片 AIGC 隐式标识、音轨探测与静音成片告警、角色音色/分镜时间轴/字幕去 ID、Edge 线上音色校验 | ⑫成片 |
| `model/` | 模型 Manifest 合同、用量记账 | 配置中心 / 记账 |
| `webapp/` | handler AST 检查、续跑参数继承、安全删除守卫、前端增量刷新、单项资产重出、并发线程上下文继承、单集重跑 ⑧ 顺序、run.json 身份证、下游过期/交付完整度、runs gc 纯函数、Range/鉴权/body 上限/并发闸门、跨 run 资产复用、大纲/剧本编辑器、单集 ⑤ 剧本重生与 ⑦ 失败集定位、**口播枚举键（talk_engine/talk_render/talk_shot）规范化与非法值丢弃** | 服务端 / 前端 |
| `canvas/` | 画布 `canvas-core` 单测 + 只读服务 HTTP 测 | 画布 app |
| `skills/` | **只有 README**：说明技能内自测的位置与调用方式 | 技能包 |
| `legacy/` | **只有 README**：历史一次性脚本仍然放在 `output/_tests/`（已 gitignore） | — |

公共文件：

- `_paths.py` —— 统一路径锚点（`ROOT` / `SCRIPTS` / `WEBAPP` / `SKILLS` / `STATIC`）。
- `run_all.py` —— 统一入口。
- `known_failures.json` —— 已知失败白名单（照跑照报，不计入失败、不染红套件）。修好后请删条目；当前无条目。

## 支路（lane）测试

三条支路不走 `run_all`（它们要跑真 ffmpeg / edge-tts，耗时且依赖样本片），单独直接跑：

| 文件 | 覆盖 | 耗时 |
|---|---|---|
| `test_talk_plan.py` | talk 纯函数：切句、时长估算、板型分类（含 timeline 跨度句式、单点时刻反例、flow/route/metrics 三类新命题）、分镜、**音轨截短不塌成 0 秒镜**、碎镜并镜、基线折参数（63 项） | <1s |
| `test_reverse_baseline.py` | reverse 纯函数：切点合并/去重、镜表、分位数、每 10s 切点、ass/srt 语速、`advice` 夹取、闭环四项阈值；**触表抽帧**（默认快定位 `-ss` 在 `-i` 前、`fast_seek=False` 回退、4 路并发真的重叠、帧文件按镜号零填充保证行序、`REVERSE_SHEET_WORKERS=1` 退回顺序）（90 项） | <1s |
| `smoke_talk_lane.py` | talk 端到端：全链 / 续跑 / 取消（stub 引擎，20 项） | ~40s |
| `smoke_reverse_lane.py` | reverse 端到端：全链 / 续跑 / 取消 / 坏输入（真 ffmpeg，33 项） | ~60s |
| `test_lane_baselines.py` | 基线模板库：slug/中文名哈希、重名 `-2`、坏 JSON 跳过、`tpl:` 与裸 id 解析、画幅元信息、`talk.baseline_file()` 五级优先级（37 项，模板目录指向临时目录） | <1s |
| `test_talk_render_pil_boards.py` | Pillow 通道 **12 类板全覆盖**：拆解口径与 HTML 侧同源（`is` 同一函数）、拆不出元素返回 False 走兜底、渲出来不是纯底色、标题落在 kicker 金线下方、末行不塌、12 板逐块"有内容 + 有图形结构"、引文板左侧金竖条（83 项，只用 PIL） | ~4s |
| `test_talk_render_html.py` | talk 的 HTML 场景通道纯函数：中文数字/百分比解析、`build_data` 字段映射与竖屏标记、对照板 A/B 拆分、`build_html` 自包含性与内联 JSON 可解析、`frames.json` 的 mode 约定与 T4/T5 接线、**`scenes/manifest.json` 覆盖 12 板且 boot 必须最后**、三类新板提取器、**标题不许末行孤儿（fitHead/balancedLines 已被三块板采用）**（61 项，不需要 Chrome） | <1s |
| `test_voice_track_fallback.py` | T2 语音轨兜底 + 并发：`_synth_edge` 重试、失败后补**等长静音**占位、音轨不被截短、`silent_count` 落盘；`_synth_parallel` 4 路并发比顺序快 1.6× 以上、真的落在多线程、**并发下时间轴仍按句序单调累加**、失败按句隔离（21 项，打桩不联网，要 ffmpeg） | ~6s |
| `test_lane_concurrency.py` | 批量并发闸门 + 排队 FIFO：Chrome 池名额数=池大小（第 3 个拿不到）、换池重建信号量、`0`/脏值→不限、配置事实（talk≥2 / drama=1 / chrome_pool≥1）、两个键在 `_PIPELINE_CFG_KEYS` 白名单里、提交处按支路取上限且满额走排队；**排队先来后到**（序号排序、无序号不插队、取消/在跑的不占位、心跳停摆不堵路、放行要求队首、前端位次、**点开在跑/排队的任务会亮出进度卡**、点开已完成任务收起进度卡、排队卡片标题回落 `queue_note`）；**片段编码池**（`_clip_sem` 名额=池大小、换池重建、0=不限）与 **`ctx.run` 并发不串味**（两条真命令两线程，各自拿到自己的 stdout）；**reverse 触表抽帧池**（`_sheet_workers` = `sheet_pool` ÷ 支路上限：4/2→2、上限 1→4、池 3→1、0 与脏值回落默认、`--sheet-workers` 接线、步骤回执印「触表 N 路」，12 项）（56 项，纯静态+单元+两次 python 子进程，不需要起服务） | <1s |
| `test_talk_motion.py` | T5 镜头动效（Ken Burns）：逐镜出片且时长≈plan、画幅正确、**推拉方向量化**（无板型信息时偶推奇拉）、**方向按板型定**（时间轴/动线恒推、地点/人物恒拉，9 项）、`.build` 配方指纹（含 `preset`/`tune`，改档位必重编）、档位事实（ultrafast + `-tune stillimage`）、源图缺失返回 `[]` 让上层回落静帧、**片段 3 路并发比顺序快**且步骤按镜号排好（41 项，要 ffmpeg，自造 270×480 小图板） | ~13s |

```bash
python tests/test_reverse_baseline.py
python tests/test_lane_baselines.py           # 不碰项目里的 baselines/，跑完即弃
python tests/smoke_reverse_lane.py            # 可传参考片路径，默认用 16:9 演示成片
```


## 新增一个测试

1. 放到对应分类目录，命名 `selftest_<主题>.py` 或 `selftest<主题>.mjs`（`run_all` 按前缀发现）。
2. 头部用统一锚点，**不要写死父目录层数**：

```python
import sys
from pathlib import Path

# 统一路径锚点：tests/_paths.py 按标志文件向根，测试挪到更深层级也不会断。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, SCRIPTS as HERE, WEBAPP  # noqa: E402
```

   Node 测试同理，用相对路径回指被侧模块，例如
   `path.resolve(__dirname, '..', '..', 'webapp', 'static')`。

3. 自测必须是**独立可执行**的：直接 `python tests/<类>/selftest_x.py` 就能跑，失败 `sys.exit(1)`。
4. 不联网、不写 C 盘；临时产物落仓库 `.tmp/` 或 `tempfile`。
5. 只读真实 run 时，用 `ROOT / "output"` 下最新目录，缺失要能跳过而不是崩。

## 为什么不搬技能自测

`skills/<pkg>/scripts/selftest.mjs` 是**技能包的一部分**：技能会被单独安装/分发，
自测跟着包走才能保证「装到别处也能自检」。搬出来会让技能包失去自洽性，
且各技能 `SKILL.md` 里写的都是包内相对路径。所以只把「项目级」测试集中到这里，
`run_all.py` 用子进程就地调用它们（会自动设置 `SHUOHAO_SKILLS_DIR`）。

## 两个常踩的坑

- **行尾**：Python 的 `Path.write_text()` / 某些编辑器会把 LF 文件写成 CRLF，
  导致整文件 diff。脚本里写文件后统一 `read_bytes().replace(b'\r\n', b'\n')` 还原。
- **变量先用后定义**：`pyflakes` 能抓（`tests/script/selftest_undefined_name.py` 已覆盖
  `webapp/*.py`）。这类错误会被流水线的 `except Exception` 吞成「步骤失败」，很难现场定位。
