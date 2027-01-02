# tests/ —— 本项目全部测试的集中地

所有**项目级**测试都在这里，按流水线步骤分门别类。技能包自带的自测仍留在各技能内
（见下方「为什么不搬技能自测」），由本目录的统一入口一并调用。

## 一键跑

```bash
python tests/run_all.py                          # 全跑：287 项，约 30 分钟
python tests/run_all.py --only webapp,finalize   # 改过后端/成片代码最常跑的两类（55 项）
python tests/run_all.py --only lanes             # 支路内核那 166 项（改 talk/codev/reverse/cut 必跑）
python tests/run_all.py --only video             # 只跑一类（可逗号分隔：video,image）
python tests/run_all.py --list                   # 只看清单（不跑，秒级）
python tests/run_all.py --skip-skills            # 跳过 skills/ 内自测（287 → 275 项）
python tests/run_all.py -q                       # 安静模式（只打失败明细 + 汇总）
python tests/run_all.py --timeout 900            # 单个测试超时秒数（默认 600）
```

**规模（2026-01-01 核对，以 `--list` 为准）**：287 项 / 约 30 分钟。

| 分类 | 项数 | 分类 | 项数 |
|---|---|---|---|
| `pipeline` | 2 | `model` | 3 |
| `script` | 10 | `webapp` | 49 |
| `stage` | 4 | `canvas` | 4 |
| `image` | 8 | `lanes` | 166 |
| `video` | 23 | `skills` | 12 |
| `finalize` | 6 | **合计** | **287** |

（旧版这里写的是「80 项，约 1.6 分钟」，那是支路之前的规模，早已过期。）

**两条环境要求，缺一条就出一批「假红」**：

1. **真机项要 `NODE_PATH`**，指向装着 playwright 的 `node_modules`：

```powershell
$env:NODE_PATH = '<装着 playwright 的 node_modules 目录>'
```

   不设的后果不是报错，而是那几个真机测试 `rc=1` 且断言全成 `None`——看着像代码坏了，其实是环境。
   （P179 那轮 p165/p178 就是这么红的；设上之后 50 项全过。）

2. **`import handlers_lanes` / `codev_*` 的测试要 `PYTHONPATH`**。`run_all.py` 起子进程时
   只补了 `SHUOHAO_SKILLS_DIR`，**没有注入 `webapp` / `scripts` 路径**，所以这类测试靠外部
   环境变量找模块；不设就 `ModuleNotFoundError`。

```powershell
$root = (Get-Location).Path
$env:LANES_ROOT = $root
$env:SHUOHAO_SKILLS_DIR = "$root\skills"
$env:PYTHONPATH = "$root\scripts;$root\webapp;$root\webapp\lanes;$root\tests\lanes;$root\tests;$root\canvas"
```

   实测：`selftest_p127_batch`（83 项）与 `selftest_p128_batch`（80 项）在缺 `PYTHONPATH` 时
   报 `No module named 'handlers_lanes' / 'codev_hi'`，补上后 **163 项全过**。这两个不是回归。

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
| `lanes/` | 支路内核的逐批自测（158 个 `selftest_*.py`，按 P 批次累积：提交白名单、口径守卫、列表首屏、时间轴、渲染通道…） | 支路 talk / codev / reverse / cut |
| `skills/` | **只有 README**：说明技能内自测的位置与调用方式 | 技能包 |
| `legacy/` | **只有 README**：历史一次性脚本仍然放在 `output/_tests/`（已 gitignore） | — |

公共文件：

- `_paths.py` —— 统一路径锚点（`ROOT` / `SCRIPTS` / `WEBAPP` / `SKILLS` / `STATIC`）。
- `_src.py` —— **读被测模块源码的统一入口**（P182 加）。凡是要断言「某段字面代码存在」的测试，
  都改成 `src_of("handlers_lanes.py")` / `has("static/lanes.js", "...")`，别再自己拼
  `(ROOT / "webapp" / X).read_text()`。原因：这种断言把**文件位置**当成了契约，源文件一被拆分就整片变红，
  而且红得莫名其妙。`_src.py` 里有一张 `FRAGMENTS` 表，拆完一个文件只需登记碎片清单，
  几十条断言一行都不用改。专项说明见 `../docs/P182-拆前算价与测试解耦垫层.md`。
  **已有第一行真实登记（P183）**：`FRAGMENTS["creative.py"]` = core → outline → script →
  script_trim → 门面 五段，顺序按原文件里代码的先后（不按字母序，因为有的断言隐含「A 在 B 之前」）。
  五个测试的源码形状断言靠这一行继续有效，其中 `selftest_script_flow_hygiene.py` 与
  `selftest_outline_digest.py` 原来直接读 `Path(mod.__file__)`，改成 `src_of("creative.py")` 各一行。
- `run_all.py` —— 统一入口。
- `known_failures.json` —— 已知失败白名单（照跑照报，不计入失败、不染红套件）。修好后请删条目；当前无条目。

## 支路（lane）测试：哪些进套件、哪些要手动跑

支路测试分两档，别再混着说：

**① 进套件的**——根级 `tests/test_*.py` 共 8 个，`run_all` 的 `discover()` 会把它们
自动收进 `lanes` 分类（166 项里的 8 项）。以前这些只能手动直跑，漏跑一次就没人知道，
所以 P89 那批把它们统一收进来了。

| 文件 | 覆盖 | 耗时 |
|---|---|---|
| `test_talk_plan.py` | talk 纯函数：切句、时长估算、板型分类（含 timeline 跨度句式、单点时刻反例、flow/route/metrics 三类新命题）、分镜、**音轨截短不塌成 0 秒镜**、碎镜并镜、基线折参数（63 项） | <1s |
| `test_reverse_baseline.py` | reverse 纯函数：切点合并/去重、镜表、分位数、每 10s 切点、ass/srt 语速、`advice` 夹取、闭环四项阈值；**触表抽帧**（默认快定位 `-ss` 在 `-i` 前、`fast_seek=False` 回退、4 路并发真的重叠、帧文件按镜号零填充保证行序、`REVERSE_SHEET_WORKERS=1` 退回顺序）（90 项） | <1s |
| `test_lane_baselines.py` | 基线模板库：slug/中文名哈希、重名 `-2`、坏 JSON 跳过、`tpl:` 与裸 id 解析、画幅元信息、`talk.baseline_file()` 五级优先级（37 项，模板目录指向临时目录） | <1s |
| `test_talk_render_pil_boards.py` | Pillow 通道 **12 类板全覆盖**：拆解口径与 HTML 侧同源（`is` 同一函数）、拆不出元素返回 False 走兜底、渲出来不是纯底色、标题落在 kicker 金线下方、末行不塌、12 板逐块"有内容 + 有图形结构"、引文板左侧金竖条（83 项，只用 PIL） | ~4s |
| `test_talk_render_html.py` | talk 的 HTML 场景通道纯函数：中文数字/百分比解析、`build_data` 字段映射与竖屏标记、对照板 A/B 拆分、`build_html` 自包含性与内联 JSON 可解析、`frames.json` 的 mode 约定与 T4/T5 接线、**`scenes/manifest.json` 覆盖 12 板且 boot 必须最后**、三类新板提取器、**标题不许末行孤儿（fitHead/balancedLines 已被三块板采用）**（61 项，不需要 Chrome） | <1s |
| `test_voice_track_fallback.py` | T2 语音轨兜底 + 并发：`_synth_edge` 重试、失败后补**等长静音**占位、音轨不被截短、`silent_count` 落盘；`_synth_parallel` 4 路并发比顺序快 1.6× 以上、真的落在多线程、**并发下时间轴仍按句序单调累加**、失败按句隔离（21 项，打桩不联网，要 ffmpeg） | ~6s |
| `test_lane_concurrency.py` | 批量并发闸门 + 排队 FIFO：Chrome 池名额数=池大小（第 3 个拿不到）、换池重建信号量、`0`/脏值→不限、配置事实（talk≥2 / drama=1 / chrome_pool≥1）、两个键在 `_PIPELINE_CFG_KEYS` 白名单里、提交处按支路取上限且满额走排队；**排队先来后到**（序号排序、无序号不插队、取消/在跑的不占位、心跳停摆不堵路、放行要求队首、前端位次、**点开在跑/排队的任务会亮出进度卡**、点开已完成任务收起进度卡、排队卡片标题回落 `queue_note`）；**片段编码池**（`_clip_sem` 名额=池大小、换池重建、0=不限）与 **`ctx.run` 并发不串味**（两条真命令两线程，各自拿到自己的 stdout）；**reverse 触表抽帧池**（`_sheet_workers` = `sheet_pool` ÷ 支路上限：4/2→2、上限 1→4、池 3→1、0 与脏值回落默认、`--sheet-workers` 接线、步骤回执印「触表 N 路」）（56 项，纯静态+单元+两次 python 子进程，不需要起服务） | <1s |
| `test_talk_motion.py` | T5 镜头动效（Ken Burns）：逐镜出片且时长≈plan、画幅正确、**推拉方向量化**（无板型信息时偶推奇拉）、**方向按板型定**（时间轴/动线恒推、地点/人物恒拉，9 项）、`.build` 配方指纹（含 `preset`/`tune`，改档位必重编）、档位事实（ultrafast + `-tune stillimage`）、源图缺失返回 `[]` 让上层回落静帧、**片段 3 路并发比顺序快**且步骤按镜号排好（41 项，要 ffmpeg，自造 270×480 小图板） | ~13s |

**② 手动跑的**——`smoke_*.py` 真起一条任务把片子跑出来（十几秒到几分钟，依赖样本片），
**不进默认套件**。改到提交链、续跑、取消语义时跑它：

| 文件 | 覆盖 | 耗时 |
|---|---|---|
| `smoke_talk_lane.py` | talk 端到端：全链 / 续跑 / 取消（stub 引擎，20 项） | ~40s |
| `smoke_reverse_lane.py` | reverse 端到端：全链 / 续跑 / 取消 / 坏输入（真 ffmpeg，33 项） | ~60s |

```bash
python tests/test_reverse_baseline.py         # 也可直跑，秒级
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

## 六个常踩的坑

- **`--only` 分类名拼错**：`--only webap` 不会报错，它会挑出 0 项然后打印「全通过」。
  拼之前先 `--list` 看分类名（`pipeline / script / stage / image / video / finalize / model / webapp / canvas / lanes / skills`）。
- **真机项没设 `NODE_PATH`**：断言全成 `None`、`rc=1`，像代码坏了（见上面「一键跑」）。
- **行尾**：Python 的 `Path.write_text()` / 某些编辑器会把 LF 文件写成 CRLF，
  导致整文件 diff。脚本里写文件后统一 `read_bytes().replace(b'\r\n', b'\n')` 还原。
- **变量先用后定义**：`pyflakes` 能抓（`tests/script/selftest_undefined_name.py` 已覆盖
  `webapp/*.py`）。这类错误会被流水线的 `except Exception` 吞成「步骤失败」，很难现场定位。
- **模块拆成子包之后，打桩入口变了**（P187 起）：`board_video` 被拆成 `webapp/board_video/` 后，
  六个被打桩的外部名字（`time` / `_beat_job` / `_check_cancelled` / `run_checked` /
  `_find_ffmpeg` / `_find_ffprobe`）**只在 `webapp/board_video/deps.py` 里 import 一次**。
  打桩写 `board_video.deps.time = 假时钟`，不要再写 `board_video.time = …`（那是门面上的属性，
  没有任何子模块会用到它，桩静默失效、测试改成跑真函数，症状是"跑得慢但全过"）。
  同理 `board` / `lanes.codev` / `lanes.talk` / `scripts/provider_gen` 各自有子包，
  按名字打桩前先用 `scripts/check_layout.py` 的 R10 / R11 两条看有没有打在副本上。
- **拆完子包，测试里"读源码"和"跑单文件"都要换入口**（P188 起）：`scripts/provider_gen.py`
  拆成 `scripts/provider_gen/` 之后，两类写法会一起红，而它们红的样子完全不像同一件事 ——
  ① `(ROOT / "scripts" / "provider_gen.py").read_text()` → `FileNotFoundError`，
  一律改成 `from _src import src_of; src_of("scripts/provider_gen.py")`
  （`tests/_src.py` 的 `FRAGMENTS` 里登记了 12 个碎片，顺序按原文件首次出现行号）；
  ② `[sys.executable, str(SCRIPTS / "provider_gen.py"), "image", …]` → 子进程必须改成
  `[sys.executable, "-m", "provider_gen", "image", …]` **并给子进程注入 `PYTHONPATH=<scripts>`**
  （包在 `scripts/` 下，不给路径就 `No module named provider_gen`）。
  还有一类更阴的：测试里写 `pg._DEADLINE` / `pg.time` / `pg._http` —— 拆包后这些名字
  各只有一份，分别在 `provider_gen.state` 与 `provider_gen.httpc`，**门面故意不导出**
  （导出只会造值拷贝），所以要么打 `/state` `/httpc`，要么会静默失效。


## 本轮基线（2027-01-02 实测，供对照）

`NODE_PATH` 设好、`PYTHONPATH` 没设的那一轮：**287 项 / 1175 秒（19.6 分钟）/ 276 通过 / 11 失败**。

P187（`logs/p187_runall.log`）实测 **287 项 / 280 通过 / 7 失败**，
与 P186 逐条比对为**新增 0 / 消失 3**。

P188 的基线写在 `docs/P188-provider_gen拆分与三层收敛.md` 第九节（本 README 不再抄第二份数字）。

P186（`logs/p186_runall.log`）实测 **287 项 / 277 通过 / 10 失败**，
与 P184b / P185b（均 276 / 11）逐条比对为**新增 0 / 消失 1**（`selftest_qc_timeout_resume` 转绿）。

**P187（`logs/p187_runall.log`）实测 287 项 / 280 通过 / 7 失败**，汇总行原文：
「汇总：280 通过，7 失败，0 已知失败（共 287）」。对照 P186 为**新增 0 / 消失 3**
（`selftest_video_p1`、`selftest_video_theme_and_ref_fallback`、`selftest_writeback_impact`
三条长期红，P187 改成按真实形态断言后转绿）。

P186 那一轮的 11 项里有 2 项是上面「环境要求」第 2 条的假红（`selftest_p127_batch`、
`selftest_p128_batch`，补 `PYTHONPATH` 后 163 项全过）。真正红的一直是下面这一族：

| 分类 | 项 |
|---|---|
| script | `selftest_outline_token_budget` |
| video | `selftest_grade_concat`（「独立 CLI：没有 job_runtime 时不用可取消执行器」） |
| model | `selftest_model_manifest`、`selftest_p15_fallback` |
| canvas | `selftest_api`、`selftest_canvas_writeback` |
| lanes | `selftest_p165_batch`（分段账时序：`parts=1249 total=1770`） |

**这 7 项随机器状态浮动，别把清单当契约。** 判断有没有回归，看「本轮比上轮多了谁」，
而不是「总共红了几个」：上一轮（P179）红的 `selftest_qc_timeout_resume`、
`selftest_video_async_e2e`、`selftest_p178_batch` 后来都已通过；
`selftest_qc_timeout_resume` 会在负载重的时候红、负载轻的时候绿（P186 收尾那轮转绿），
所以它红不红只能当参考。

